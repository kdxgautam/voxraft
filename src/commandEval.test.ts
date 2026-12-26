import {afterAll,describe,expect,it} from 'vitest';
import {loadDataset,runCase,sha256,summaryTable,type CaseResult} from './evalHarness';

// Offline command-evaluation runner (dataset: evals/command-eval/v1). No network, no provider.
// Select cases with VOXRAFT_EVAL_SPLIT=dev|heldout|all (default dev). Held-out results are for final evaluation only:
// never use them to tune parsers or prompts. Details: evals/command-eval/v1/README.md.
type Env={process?:{env?:Record<string,string|undefined>}};
const requested=((globalThis as unknown as Env).process?.env?.VOXRAFT_EVAL_SPLIT||'dev').toLowerCase();
const split=(['dev','heldout','all'] as const).find(item=>item===requested);
if(!split)throw new Error(`VOXRAFT_EVAL_SPLIT must be dev, heldout or all (got ${requested})`);

const dataset=loadDataset();
const selected=dataset.cases.filter(testCase=>split==='all'||testCase.split===split);
const results:CaseResult[]=[];

describe('command eval dataset integrity',()=>{
  it('has at least 60 cases with unique, well-formed ids and all required fields',()=>{
    expect(dataset.cases.length).toBeGreaterThanOrEqual(60);
    const ids=dataset.cases.map(testCase=>testCase.id);
    expect(new Set(ids).size).toBe(ids.length);
    const required=['id','category','difficulty','split','description','source','channel','initialScene','steps','expectedExecutionPath','requiresExternalProvider','offlineExecutable','executableIn','knownGap'] as const;
    for(const testCase of dataset.cases){
      expect(testCase.id).toMatch(/^cmd-[a-z_]+-\d{3}$/);
      expect(testCase.id.startsWith(`cmd-${testCase.category}-`)).toBe(true);
      for(const field of required)expect(testCase,`${testCase.id}.${field}`).toHaveProperty(field);
      expect(['dev','heldout']).toContain(testCase.split);
      const fixture=testCase.initialScene.fixture;
      if(fixture)expect(dataset.fixtures[fixture],`${testCase.id} fixture ${fixture}`).toBeDefined();
      else expect(testCase.initialScene.inline,`${testCase.id} inline scene`).toBeDefined();
      if(testCase.knownGap)expect(testCase.knownGapNote,`${testCase.id} knownGapNote`).toBeTruthy();
    }
  });
  it('matches the frozen manifest (sha256 per file, counts, split assignment)',async()=>{
    const manifest=dataset.manifest as {frozen:boolean;datasetVersion:string;files:Record<string,{sha256:string}>;counts:{total:number;bySplit:Record<string,number>};splitAssignment:{dev:string[];heldout:string[]}};
    expect(manifest.frozen).toBe(true);
    expect(manifest.datasetVersion).toBe('1.0.0');
    for(const [name,entry] of Object.entries(manifest.files)){
      if(name==='schema.json')continue; // schema is hashed by the Python integrity check; it is not bundled into the Vite graph
      expect(dataset.files[name],`${name} not loaded`).toBeDefined();
      expect(await sha256(dataset.files[name]),`sha256 of ${name}`).toBe(entry.sha256);
    }
    expect(manifest.counts.total).toBe(dataset.cases.length);
    expect(dataset.cases.filter(testCase=>testCase.split==='dev').map(testCase=>testCase.id).sort()).toEqual(manifest.splitAssignment.dev);
    expect(dataset.cases.filter(testCase=>testCase.split==='heldout').map(testCase=>testCase.id).sort()).toEqual(manifest.splitAssignment.heldout);
  });
});

describe('harness negative controls (a deliberately wrong expectation must fail)',()=>{
  const byId=(id:string)=>structuredClone(dataset.cases.find(testCase=>testCase.id===id&&testCase.split==='dev')!);
  const verdict=async(testCase:ReturnType<typeof byId>)=>(await runCase(testCase,dataset.fixtures)).status;
  it('baseline clones pass unchanged',async()=>{
    for(const id of ['cmd-creation_simple-001','cmd-selection_reference-002','cmd-fragment-001','cmd-undo_redo-003'])expect(await verdict(byId(id))).toBe('pass');
  });
  it('detects a wrong scene invariant',async()=>{
    const testCase=byId('cmd-creation_simple-001');testCase.expectedSceneInvariants=[{op:'nodeCount',value:2}];
    expect(await verdict(testCase)).toBe('fail');
  });
  it('detects a wrong execution path',async()=>{
    const testCase=byId('cmd-creation_simple-001');testCase.expectedExecutionPath='planner';
    expect(await verdict(testCase)).toBe('fail');
  });
  it('detects wrong resolved actions',async()=>{
    const testCase=byId('cmd-selection_reference-001');testCase.expectedResolvedActions=[{type:'UPDATE_NODE',target:'Frontend',color:'blue'}];
    expect(await verdict(testCase)).toBe('fail');
  });
  it('detects a missing or unexpected clarification',async()=>{
    const asked=byId('cmd-selection_reference-002');asked.expectedClarification={required:false};
    expect(await verdict(asked)).toBe('fail');
    const wrongCandidates=byId('cmd-ambiguous_reference-004');wrongCandidates.expectedClarification={required:true,kind:'node',candidateLabels:['Primary Database']};
    expect(await verdict(wrongCandidates)).toBe('fail');
  });
  it('detects wrong voice behaviour',async()=>{
    const testCase=byId('cmd-fragment-001');testCase.expectedVoice={appliedTexts:['Move the'],errorsContain:[]};
    expect(await verdict(testCase)).toBe('fail');
  });
  it('detects a wrong rejection layer and unknown invariant ops',async()=>{
    const testCase=byId('cmd-undo_redo-003');testCase.expectedRejection={layer:'backend'};
    expect(await verdict(testCase)).toBe('fail');
    const unknown=byId('cmd-creation_simple-001');unknown.expectedSceneInvariants=[{op:'noSuchOp'}];
    expect(await verdict(unknown)).toBe('fail');
  });
  it('reports a known gap as fixed once every expectation is met',async()=>{
    const testCase=byId('cmd-creation_simple-001');testCase.knownGap=true;
    expect(await verdict(testCase)).toBe('knownGapFixed');
  });
});

describe(`command eval cases (split=${split})`,()=>{
  for(const testCase of selected){
    it(`${testCase.id} [${testCase.split}${testCase.knownGap?', knownGap':''}] ${testCase.description.slice(0,80)}`,async()=>{
      const result=await runCase(testCase,dataset.fixtures);
      results.push(result);
      if(result.status==='fail')throw new Error(`${testCase.id} failed:\n  - ${result.mismatches.join('\n  - ')}`);
    });
  }
  afterAll(()=>{
    const known=results.filter(result=>result.status==='knownGap'||result.status==='knownGapFixed');
    const lines=[
      '',
      `COMMAND EVAL SUMMARY  dataset=${String(dataset.manifest.datasetVersion)}  split=${split}  mode=OFFLINE (no provider, no network; backend responses are recorded or authored mocks)`,
      summaryTable(results),
      '',
      ...known.map(result=>`  [${result.status}] ${result.id}: ${result.mismatches.length?result.mismatches.slice(0,3).join(' | '):'all expectations now met; update the dataset version'}`),
    ];
    console.log(lines.join('\n'));
  });
});
