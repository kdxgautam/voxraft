/// <reference types="vite/client" />
// Offline harness for the command-evaluation dataset (evals/command-eval/v1).
// It drives REAL frontend code (scene engine, target resolver, control commands, voice session/queue)
// and a small model of the App.tsx `applyCommand` ordering. It never performs network I/O: backend
// responses come from the dataset (`backendResponses`), which the Python runner verifies separately.
import {vi} from 'vitest';
import {VoiceSession} from './voiceSession';
import {historyCommand,proposalCommand} from './controlCommands';
import {
  bindSelection,clarifyActions,emptyScene,execute,moveFromCanvas,nodeColor,replaceLastEdit,selectedEdgeId,selectedNodeId,selectedNodeIds,
  SceneError,type Action,type Container,type Edge,type Node,type Scene,type DiagramContext,
} from './scene';
import {resolvePlannedActions} from './targetResolver';
import {nodeDimensions} from './shapeGeometry';
import appSource from './App.tsx?raw';

// ---------------------------------------------------------------- dataset types
export type Path='local_parser'|'planner'|'frontend_local'|'review_agent'|'layout_agent'|'visual_agent'|'clarification'|'rejected'|'dedup_dropped'|'fragment_wait'|'proposal_stale';
export type BackendResponse={provenance:string;mode?:'fallback'|'llm';actions?:Record<string,unknown>[];served?:Record<string,unknown>[];question?:string|null;error?:{status:number;detail:string};plannerContents?:string[]};
export type NodeSpec={id:string;label:string;x:number;y:number;shape?:Node['shape'];color?:string};
export type EdgeSpec={id:string;source:string;target:string;label?:string;relation?:Edge['relation']};
export type SceneSpec={name?:string;description?:string;context?:{type?:DiagramContext['type'];purpose?:string;rootId?:string};nodes?:NodeSpec[];edges?:EdgeSpec[];containers?:{id:string;name:string;nodeIds:string[];parentId?:string}[];recentIds?:string[];recentEdgeId?:string|null;history?:Action[][];undone?:number};
export type ManualEdit={kind:'move';node:string;x:number;y:number}|{kind:'execute';actions:Action[]};
export type Step={say?:string;segmentId?:string;waitMs?:number;manualEdit?:ManualEdit;manualEditDuringPlanning?:ManualEdit;select?:{nodes?:string[];edge?:string|null};proposal?:'design'|'layout'|'review'};
export type Invariant={op:string;[key:string]:unknown};
export type Case={
  id:string;category:string;difficulty:'easy'|'medium'|'hard';split:'dev'|'heldout';description:string;source:string|null;channel:'text'|'voice';
  initialScene:{fixture?:string;inline?:SceneSpec};selection?:{nodes?:string[];edge?:string|null};steps:Step[];
  backendResponses?:Record<string,BackendResponse>;expectedExecutionPath:Path;
  expectedActions?:Record<string,unknown>[];expectedResolvedActions?:Record<string,unknown>[];actionMatch?:'ordered'|'unordered';
  expectedSceneInvariants?:Invariant[];expectedClarification?:{required:boolean;kind?:'node'|'question';candidateLabels?:string[];questionContains?:string};
  expectedRejection?:{layer:'backend'|'frontend';messageContains?:string};expectedVoice?:{appliedTexts?:string[];errorsContain?:string[]};
  requiresExternalProvider:boolean;offlineExecutable:boolean;executableIn:('frontend'|'backend')[];knownGap:boolean;knownGapIn?:('frontend'|'backend')[];knownGapNote?:string|null;notes?:string;
};
export type Dataset={cases:Case[];fixtures:Record<string,SceneSpec>;manifest:Record<string,unknown>;files:Record<string,string>};

// ---------------------------------------------------------------- dataset loading
const caseFiles=import.meta.glob('../evals/command-eval/v1/cases/*.json',{eager:true,query:'?raw',import:'default'}) as Record<string,string>;
const fixtureFiles=import.meta.glob('../evals/command-eval/v1/fixtures/*.json',{eager:true,query:'?raw',import:'default'}) as Record<string,string>;
const manifestFiles=import.meta.glob('../evals/command-eval/v1/manifest.json',{eager:true,query:'?raw',import:'default'}) as Record<string,string>;
const base=(path:string)=>path.split('/').slice(-2).join('/');

export function loadDataset():Dataset{
  const files:Record<string,string>={};
  const cases:Case[]=[];
  for(const [path,raw] of Object.entries(caseFiles).sort(([a],[b])=>a.localeCompare(b))){
    files[base(path)]=raw;
    cases.push(...(JSON.parse(raw) as {cases:Case[]}).cases);
  }
  const fixtures:Record<string,SceneSpec>={};
  for(const [path,raw] of Object.entries(fixtureFiles)){files[base(path)]=raw;const spec=JSON.parse(raw) as SceneSpec;fixtures[spec.name||base(path)]=spec;}
  const manifest=JSON.parse(Object.values(manifestFiles)[0]||'{}') as Record<string,unknown>;
  return {cases,fixtures,manifest,files};
}

export async function sha256(text:string):Promise<string>{
  const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map(byte=>byte.toString(16).padStart(2,'0')).join('');
}

// ---------------------------------------------------------------- scene construction
export function buildScene(spec:SceneSpec):Scene{
  const nodes:Node[]=(spec.nodes||[]).map(item=>{
    const shape=item.shape||'rectangle';
    const {width,height}=nodeDimensions(item.label,shape);
    return {id:item.id,label:item.label,shape,x:item.x,y:item.y,width,height,color:nodeColor(item.color)};
  });
  const type=spec.context?.type??null;
  const edges:Edge[]=(spec.edges||[]).map(item=>{
    const relation=item.relation||(type==='mindmap'?'branch':type==='hierarchy'?'parent_child':type==='flowchart'?'sequence':type==='architecture'?'connection':'association');
    return {id:item.id,sourceId:item.source,targetId:item.target,label:item.label||'',relation,relationSource:'intent',endArrowhead:relation==='connection'||relation==='sequence'?'arrow':null,arrowheadSource:'intent'};
  });
  const containers:Container[]|undefined=spec.containers?.map(item=>({id:item.id,name:item.name,nodeIds:[...item.nodeIds],...(item.parentId?{parentId:item.parentId}:{})}));
  let scene:Scene={...emptyScene(),nodes,edges,recentIds:spec.recentIds||[],recentEdgeId:spec.recentEdgeId??null,context:{type,purpose:spec.context?.purpose||'',...(spec.context?.rootId?{rootId:spec.context.rootId}:{})},...(containers?{containers}:{})};
  for(const batch of spec.history||[])scene=execute(scene,batch);
  for(let index=0;index<(spec.undone||0);index++)scene=execute(scene,[{type:'UNDO'}]);
  return scene;
}

// ---------------------------------------------------------------- App.tsx predicates (extracted from the real source)
function extractPredicate(name:string):(text:string)=>unknown{
  const line=appSource.split('\n').find(candidate=>candidate.startsWith(`const ${name}=`));
  if(!line)throw new Error(`Could not find ${name} in src/App.tsx; update src/evalHarness.ts`);
  const expression=line.slice(`const ${name}=`.length).replace(/;\s*$/,'').replace(/\(text:string\)=>/,'(text)=>');
  return new Function(`return ${expression}`)() as (text:string)=>unknown;
}
export const appPredicates={
  isCorrection:extractPredicate('isCorrection'),correctedPurpose:extractPredicate('correctedPurpose'),
  isReview:extractPredicate('isReviewUtterance'),isLayout:extractPredicate('isLayoutUtterance'),
  isVisual:extractPredicate('isVisualUtterance'),isShape:extractPredicate('isShapeUtterance'),isReconsider:extractPredicate('isShapeReconsideration'),
};

// ---------------------------------------------------------------- canonical forms and matching
export const norm=(value:string)=>value.toLowerCase().replace(/\bfront[\s-]?end\b/g,'frontend').replace(/^(?:the|a|an)\s+/,'').replace(/\s+/g,' ').replace(/[.,!?]+$/,'').trim();
const refFields=['target','source','relativeTo','parent','container','edge'];
const labelFields=['label','name'];

export class Canon{
  private labels=new Map<string,string>();
  private counts=new Map<string,number>();
  constructor(...scenes:Scene[]){
    for(const scene of scenes)for(const node of scene.nodes){this.labels.set(node.id,node.label);}
    const unique=new Map<string,string>();
    for(const scene of scenes)for(const node of scene.nodes)unique.set(node.id,node.label);
    for(const label of unique.values())this.counts.set(norm(label),(this.counts.get(norm(label))||0)+1);
    const edgeIds=new Set(scenes.flatMap(scene=>scene.edges.map(edge=>edge.id)));
    for(const id of edgeIds)this.labels.set(id,`edge:${id}`);
  }
  ref(value:string):string{
    const label=this.labels.get(value);
    if(label===undefined)return norm(value);
    if(label.startsWith('edge:'))return label;
    return (this.counts.get(norm(label))||0)>1?`#${value}`:norm(label);
  }
  label(value:string):string{return norm(value);}
}
export function canonicalAction(action:Record<string,unknown>,canon:Canon):Record<string,unknown>{
  const result:Record<string,unknown>={};
  for(const [key,value] of Object.entries(action)){
    if(value===undefined||value===null)continue;
    if(key==='id')continue;
    if(typeof value==='string'&&refFields.includes(key))result[key]=canon.ref(value);
    else if(typeof value==='string'&&labelFields.includes(key))result[key]=canon.label(value);
    else if(Array.isArray(value)&&value.every(item=>typeof item==='string')&&(key==='targets'||key==='childContainers'))result[key]=(value as string[]).map(item=>canon.ref(item));
    else if(typeof value==='string'&&(key==='color'||key==='direction'||key==='shape'||key==='role'||key==='relation'))result[key]=value.toLowerCase();
    else result[key]=value;
  }
  return result;
}
export function matchActions(actual:Record<string,unknown>[],expected:Record<string,unknown>[],canonActual:Canon,canonExpected:Canon,mode:'ordered'|'unordered'='ordered'):string[]{
  const errors:string[]=[];
  if(actual.length!==expected.length)errors.push(`action count: expected ${expected.length}, got ${actual.length} (${actual.map(action=>String(action.type)).join(', ')||'none'})`);
  const wanted=expected.map(action=>canonicalAction(action,canonExpected));
  const got=actual.map(action=>canonicalAction(action,canonActual));
  const subset=(want:Record<string,unknown>,have:Record<string,unknown>)=>Object.entries(want).every(([key,value])=>
    Array.isArray(value)?JSON.stringify([...value].sort())===JSON.stringify([...((have[key] as unknown[])||[])].sort()):have[key]===value);
  if(mode==='unordered'){
    const pool=[...got];
    for(const want of wanted){const index=pool.findIndex(have=>subset(want,have));if(index<0)errors.push(`missing action ${JSON.stringify(want)}`);else pool.splice(index,1);}
    return errors;
  }
  wanted.forEach((want,index)=>{
    const have=got[index];
    if(!have){return;}
    for(const [key,value] of Object.entries(want)){
      const ok=Array.isArray(value)?JSON.stringify([...value].sort())===JSON.stringify([...((have[key] as unknown[])||[])].sort()):have[key]===value;
      if(!ok)errors.push(`action ${index+1} ${key}: expected ${JSON.stringify(value)}, got ${JSON.stringify(have[key]??null)}`);
    }
  });
  return errors;
}

// ---------------------------------------------------------------- scene invariants
const centre=(node:Node)=>({x:node.x+node.width/2,y:node.y+node.height/2});
const snapshotKey=(scene:Scene)=>JSON.stringify({nodes:scene.nodes,edges:scene.edges,containers:scene.containers||[],context:scene.context});
export function findNode(scene:Scene,ref:string):Node{
  const byId=scene.nodes.find(node=>node.id===ref);
  if(byId)return byId;
  const matches=scene.nodes.filter(node=>norm(node.label)===norm(ref));
  if(matches.length!==1)throw new Error(`invariant reference “${ref}” matches ${matches.length} nodes; use a node id`);
  return matches[0];
}
export function checkInvariants(scene:Scene,initial:Scene,invariants:Invariant[]):string[]{
  const errors:string[]=[];
  for(const rule of invariants){
    const text=JSON.stringify(rule);
    try{
      switch(rule.op){
        case 'nodeCount':if(scene.nodes.length!==rule.value)errors.push(`${text}: got ${scene.nodes.length}`);break;
        case 'edgeCount':if(scene.edges.length!==rule.value)errors.push(`${text}: got ${scene.edges.length}`);break;
        case 'hasNode':if(!scene.nodes.some(node=>norm(node.label)===norm(String(rule.label))))errors.push(`${text}: not found`);break;
        case 'noNode':if(scene.nodes.some(node=>norm(node.label)===norm(String(rule.label))))errors.push(`${text}: still present`);break;
        case 'nodeLabels':{
          const got=scene.nodes.map(node=>norm(node.label)).sort(),want=(rule.labels as string[]).map(norm).sort();
          if(JSON.stringify(got)!==JSON.stringify(want))errors.push(`${text}: got ${JSON.stringify(scene.nodes.map(node=>node.label))}`);break;
        }
        case 'hasEdge':case 'noEdge':{
          const from=findNode(scene,String(rule.from)),to=findNode(scene,String(rule.to));
          const present=scene.edges.some(edge=>edge.sourceId===from.id&&edge.targetId===to.id);
          if(rule.op==='hasEdge'&&!present)errors.push(`${text}: edge missing`);
          if(rule.op==='noEdge'&&present)errors.push(`${text}: edge present`);
          break;
        }
        case 'relative':{
          const a=centre(findNode(scene,String(rule.a))),b=centre(findNode(scene,String(rule.b)));
          const ok=rule.rel==='left_of'?a.x<b.x:rule.rel==='right_of'?a.x>b.x:rule.rel==='above'?a.y<b.y:a.y>b.y;
          if(!ok)errors.push(`${text}: a=(${a.x},${a.y}) b=(${b.x},${b.y})`);
          break;
        }
        case 'noOverlap':{
          for(let i=0;i<scene.nodes.length;i++)for(let j=i+1;j<scene.nodes.length;j++){
            const p=scene.nodes[i],q=scene.nodes[j];
            if(p.x<q.x+q.width&&q.x<p.x+p.width&&p.y<q.y+q.height&&q.y<p.y+p.height)errors.push(`${text}: ${p.label} overlaps ${q.label}`);
          }
          break;
        }
        case 'nodeProp':{
          const node=findNode(scene,String(rule.node));
          const value=rule.prop==='color'?node.color:(node as unknown as Record<string,unknown>)[String(rule.prop)];
          const wanted=rule.prop==='color'?nodeColor(String(rule.value)):rule.value;
          if(rule.prop==='label'?norm(String(value))!==norm(String(wanted)):value!==wanted)errors.push(`${text}: got ${JSON.stringify(value)}`);
          break;
        }
        case 'positionUnchanged':{
          const before=findNode(initial,String(rule.node)),after=findNode(scene,before.id);
          if(before.x!==after.x||before.y!==after.y)errors.push(`${text}: moved from (${before.x},${before.y}) to (${after.x},${after.y})`);
          break;
        }
        case 'delta':{
          const before=findNode(initial,String(rule.node)),after=findNode(scene,before.id);
          if(after.x-before.x!==rule.dx||after.y-before.y!==rule.dy)errors.push(`${text}: moved by (${after.x-before.x},${after.y-before.y})`);
          break;
        }
        case 'position':{
          const node=findNode(scene,String(rule.node));
          if(node.x!==rule.x||node.y!==rule.y)errors.push(`${text}: at (${node.x},${node.y})`);
          break;
        }
        case 'unchanged':if(snapshotKey(scene)!==snapshotKey(initial))errors.push(`${text}: scene changed`);break;
        case 'canUndo':if((scene.past.length>0)!==rule.value)errors.push(`${text}: past depth ${scene.past.length}`);break;
        case 'canRedo':if((scene.future.length>0)!==rule.value)errors.push(`${text}: future depth ${scene.future.length}`);break;
        case 'pastDepthDelta':if(scene.past.length-initial.past.length!==rule.value)errors.push(`${text}: got ${scene.past.length-initial.past.length}`);break;
        case 'containerMembers':{
          const container=scene.containers?.find(item=>norm(item.name)===norm(String(rule.name)));
          if(!container){errors.push(`${text}: container not found`);break;}
          const got=container.nodeIds.map(id=>norm(scene.nodes.find(node=>node.id===id)?.label||id)).sort(),want=(rule.labels as string[]).map(norm).sort();
          if(JSON.stringify(got)!==JSON.stringify(want))errors.push(`${text}: got ${JSON.stringify(got)}`);
          break;
        }
        case 'containerParent':{
          const container=scene.containers?.find(item=>norm(item.name)===norm(String(rule.name)));
          if(!container){errors.push(`${text}: container not found`);break;}
          const parent=scene.containers?.find(item=>item.id===container.parentId);
          const got=parent?norm(parent.name):null,want=rule.parent===null?null:norm(String(rule.parent));
          if(got!==want)errors.push(`${text}: parent is ${JSON.stringify(got)}`);
          break;
        }
        case 'noContainer':if(scene.containers?.some(item=>norm(item.name)===norm(String(rule.name))))errors.push(`${text}: container exists`);break;
        case 'contextPurpose':if(scene.context.purpose!==rule.value)errors.push(`${text}: got ${JSON.stringify(scene.context.purpose)}`);break;
        default:errors.push(`unknown invariant op ${String(rule.op)}`);
      }
    }catch(error){errors.push(`${text}: ${error instanceof Error?error.message:String(error)}`);}
  }
  return errors;
}

// ---------------------------------------------------------------- pipeline model of App.applyCommand
export type Outcome={path:Path;changed:boolean;resolved?:Action[];rawActions?:Record<string,unknown>[];backendMode?:'fallback'|'llm';
  clarification?:{kind:'node'|'question';candidateLabels:string[];message:string};rejection?:{layer:'backend'|'frontend';message:string}};
type Pending={kind:'node';actions:Action[];reference:string;candidateIds:string[];question:string;command:string;mode:'fallback'|'llm';revision?:boolean}|{kind:'question';question:string;command:string;turns:number;revision?:boolean};

// Capture the monotonic clock before VoiceSession tests install virtual timers.
const now=performance.now.bind(performance);
type Sample={stage:'resolve'|'apply';ms:number;threw:boolean};
export class Pipeline{
  samples:Sample[]=[];
  private timed<T>(stage:Sample['stage'],run:()=>T):T{
    const start=now();
    let threw=true;
    try{const value=run();threw=false;return value;}
    finally{this.samples.push({stage,ms:now()-start,threw});}
  }
  scene:Scene;
  private lastApplied:{before:Scene;after:Scene;command:string;actions:Action[]}|null=null;
  private pending:Pending|null=null;
  private proposals:Partial<Record<'design'|'layout'|'review',Scene>>={};
  selection:{nodes:string[];edge:string|null};
  constructor(scene:Scene,selection:{nodes?:string[];edge?:string|null}|undefined,private backends:Record<string,BackendResponse>){
    this.scene=scene;this.selection={nodes:selection?.nodes||[],edge:selection?.edge??null};
  }
  setProposal(kind:'design'|'layout'|'review'){this.proposals[kind]=this.scene;}
  applyManualEdit(edit:ManualEdit){
    if(edit.kind==='move'){this.scene=moveFromCanvas(this.scene,{[edit.node]:{x:edit.x,y:edit.y}});}
    else this.scene=execute(this.scene,edit.actions);
    this.lastApplied=null;
  }
  private readSelection(scene:Scene){
    const record=Object.fromEntries([...this.selection.nodes,...(this.selection.edge?[this.selection.edge]:[])].map(id=>[id,true]));
    return {nodeId:selectedNodeId(scene,record),nodeIds:selectedNodeIds(scene,record),edgeId:selectedEdgeId(scene,record)};
  }
  private labels(scene:Scene,ids:string[]){return ids.map(id=>scene.nodes.find(node=>node.id===id)?.label||id);}
  private reject(layer:'backend'|'frontend',message:string,path:Path='rejected'):Outcome{return {path,changed:false,rejection:{layer,message}};}
  async apply(text:string,planningEdit?:ManualEdit):Promise<Outcome>{
    const value=text.trim();
    const p=appPredicates;
    if(p.isReview(value))return {path:'review_agent',changed:false};
    if(p.isLayout(value))return {path:'layout_agent',changed:false};
    if(p.isVisual(value)||p.isShape(value)||p.isReconsider(value))return {path:'visual_agent',changed:false};
    const history=historyCommand(value);
    if(history){
      try{const next=execute(this.scene,[{type:history.type,steps:history.steps}]);this.pending=null;this.scene=next;this.lastApplied=null;return {path:'frontend_local',changed:true,resolved:[history]};}
      catch(error){return this.reject('frontend',error instanceof Error?error.message:String(error));}
    }
    const proposal=proposalCommand(value);
    if(proposal){
      this.pending=null;
      const kinds=proposal.target==='current'?(['design','layout','review'] as const):[proposal.target];
      const live=kinds.filter(kind=>this.proposals[kind]===this.scene);
      const stale=kinds.some(kind=>this.proposals[kind]&&this.proposals[kind]!==this.scene);
      if(live.length!==1)return this.reject('frontend',live.length>1?'Say “apply design”, “apply layout”, or “apply review” to choose a suggestion.':`No ${proposal.target==='current'?'suggestion':proposal.target+' proposal'} is waiting to ${proposal.verb}.`,stale&&!live.length?'proposal_stale':'rejected');
      return {path:'frontend_local',changed:false};
    }
    const current=this.scene;
    const purposeFix=p.correctedPurpose(value) as string|undefined;
    if(purposeFix){const next=execute(current,[{type:'SET_PURPOSE',purpose:purposeFix}]);this.scene=next;this.lastApplied={before:current,after:next,command:value,actions:[{type:'SET_PURPOSE',purpose:purposeFix}]};return {path:'frontend_local',changed:true};}
    let pending=this.pending;
    if(pending&&/^(cancel|never mind|nevermind|skip)$/i.test(value.replace(/[.!?]+$/,''))){this.pending=null;return {path:'frontend_local',changed:false};}
    const revision=!!pending&&!!pending.revision||!pending&&!!p.isCorrection(value);
    const previous=revision?this.lastApplied:null;
    if(revision&&(!previous||previous.after!==current))return this.reject('frontend','There is no unchanged recent command to correct. Please give the full command.');
    const baseScene=previous?.before||current;
    const selected=this.readSelection(baseScene);
    const selectedNode=selected.nodeId&&baseScene.nodes.some(node=>node.id===selected.nodeId)?selected.nodeId:null;
    const selectedNodes=selected.nodeIds.filter(id=>baseScene.nodes.some(node=>node.id===id));
    const selectedArrow=selected.edgeId&&baseScene.edges.some(edge=>edge.id===selected.edgeId)?selected.edgeId:null;
    let actions:Action[],command=value,mode:'fallback'|'llm'='fallback';
    if(pending?.kind==='node'){
      try{actions=clarifyActions(baseScene,pending.actions,pending.reference,pending.candidateIds,value,selectedNode);}
      catch(error){return {path:'clarification',changed:false,clarification:{kind:'node',candidateLabels:this.labels(baseScene,pending.candidateIds),message:`${error instanceof Error?error.message:String(error)} ${pending.question}`}};}
      command=pending.command;mode=pending.mode;
    }else{
      const response=this.backends[value];
      if(!response)throw new Error(`dataset has no backendResponses entry for ${JSON.stringify(value)}`);
      if(planningEdit)this.applyManualEdit(planningEdit);
      if(this.scene!==current)return this.reject('frontend','The canvas changed while I was planning. Please repeat the command.','proposal_stale');
      if(response.error)return this.reject('backend',response.error.detail);
      mode=response.mode||'fallback';
      if(response.question){
        const turns=(pending?.kind==='question'?pending.turns:0)+1;
        this.pending={kind:'question',question:response.question,command:pending?.command||value,turns,revision};
        return {path:'clarification',changed:false,backendMode:mode,clarification:{kind:'question',candidateLabels:[],message:response.question}};
      }
      try{actions=bindSelection(response.served||response.actions||[],null);}
      catch(error){return this.reject('frontend',error instanceof Error?error.message:String(error));}
      if(pending?.kind==='question')command=pending.command;
    }
    let next:Scene;
    try{
      if(pending?.kind!=='node')actions=this.timed('resolve',()=>resolvePlannedActions(baseScene,actions,command,selectedNode,selectedNodes,selectedArrow));
      next=this.timed('apply',()=>revision?replaceLastEdit(current,baseScene,previous!.after,actions):execute(baseScene,actions));
    }catch(error){
      if(error instanceof SceneError&&error.clarification&&error.reference){
        this.pending={kind:'node',actions:error.actions||actions!,reference:error.reference,candidateIds:error.candidateIds,question:error.message,command,mode,revision};
        return {path:'clarification',changed:false,backendMode:mode,rawActions:recordedActions(this.backends[value]),clarification:{kind:'node',candidateLabels:this.labels(baseScene,error.candidateIds),message:error.message}};
      }
      return this.reject('frontend',error instanceof Error?error.message:String(error));
    }
    this.pending=null;this.scene=next;
    this.lastApplied=actions.some(action=>action.type==='UNDO'||action.type==='REDO')?null:{before:baseScene,after:next,command:revision?previous!.command:command,actions};
    return {path:mode==='llm'?'planner':'local_parser',changed:next!==current,resolved:actions,rawActions:recordedActions(this.backends[value]),backendMode:mode};
  }
}
const recordedActions=(response:BackendResponse|undefined)=>response?.served||response?.actions;

// ---------------------------------------------------------------- voice driver (real VoiceSession + UtteranceQueue)
function fakeBrowser(){
  const sockets:FakeSocket[]=[];
  class FakeSocket{
    static OPEN=1;readyState=1;bufferedAmount=0;
    onopen:(()=>void)|null=null;onmessage:((event:{data:string})=>void)|null=null;onclose:(()=>void)|null=null;onerror:(()=>void)|null=null;
    constructor(_url:string){sockets.push(this);}
    send(_data:unknown){}
    close(){this.readyState=3;this.onclose?.();}
    receive(data:object){this.onmessage?.({data:JSON.stringify(data)});}
  }
  const port:{onmessage:((event:{data:unknown})=>void)|null}={onmessage:null};
  class FakeWorklet{port=port;connect(){}disconnect(){}constructor(_context:unknown,_name:string){}}
  class FakeContext{audioWorklet={addModule:async()=>{}};destination={};createMediaStreamSource(){return {connect(){},disconnect(){}};}async resume(){}async close(){}}
  vi.stubGlobal('window',globalThis);
  vi.stubGlobal('navigator',{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[{stop(){}}]})}});
  vi.stubGlobal('AudioContext',FakeContext);
  vi.stubGlobal('AudioWorkletNode',FakeWorklet);
  vi.stubGlobal('WebSocket',FakeSocket);
  vi.stubGlobal('location',{protocol:'http:',host:'localhost:5173'});
  return {sockets};
}

export type VoiceRun={applied:string[];errors:string[];outcomes:Outcome[];lastSay:'accepted'|'held'|'dropped'|null};
export async function runVoice(steps:Step[],pipeline:Pipeline):Promise<VoiceRun>{
  vi.useFakeTimers();
  const fake=fakeBrowser();
  const run:VoiceRun={applied:[],errors:[],outcomes:[],lastSay:null};
  const transcripts:string[]=[];let partial='';
  const session=new VoiceSession({
    onStatus:()=>{},onTranscript:text=>transcripts.push(text),onPartialTranscript:text=>{partial=text;},
    onExecute:async text=>{run.applied.push(text);run.outcomes.push(await pipeline.apply(text));},
    onError:message=>run.errors.push(message),
  });
  try{
    await session.start();
    const socket=fake.sockets[0];socket.receive({type:'ready'});
    for(const step of steps){
      if(step.waitMs)await vi.advanceTimersByTimeAsync(step.waitMs);
      if(step.manualEdit)pipeline.applyManualEdit(step.manualEdit);
      if(step.select)pipeline.selection={nodes:step.select.nodes||[],edge:step.select.edge??null};
      if(step.say!==undefined){
        const before=transcripts.length;
        socket.receive({type:'completed',id:step.segmentId??'',text:step.say});
        await vi.advanceTimersByTimeAsync(0);
        run.lastSay=transcripts.length>before?'accepted':partial.trim()&&partial.trim()===step.say.trim()?'held':'dropped';
      }
    }
    await vi.advanceTimersByTimeAsync(0);
  }finally{session.stop();vi.useRealTimers();vi.unstubAllGlobals();}
  return run;
}

// ---------------------------------------------------------------- case runner
export type Status='pass'|'fail'|'knownGap'|'knownGapFixed'|'skipped';
export type CaseResult={id:string;category:string;split:string;status:Status;mismatches:string[];actualPath?:Path;reason?:string;
  evidence?:'mock'|'deterministic';samples?:Sample[];checks?:Record<string,boolean>};

export function sceneFor(testCase:Case,fixtures:Record<string,SceneSpec>):{spec:SceneSpec;scene:Scene}{
  const spec=testCase.initialScene.inline||fixtures[testCase.initialScene.fixture||''];
  if(!spec)throw new Error(`unknown fixture ${testCase.initialScene.fixture}`);
  return {spec,scene:buildScene(spec)};
}

export async function runCase(testCase:Case,fixtures:Record<string,SceneSpec>):Promise<CaseResult>{
  const base:CaseResult={id:testCase.id,category:testCase.category,split:testCase.split,status:'pass',mismatches:[]};
  if(!testCase.offlineExecutable)return {...base,status:'skipped',reason:'offlineExecutable=false'};
  if(!testCase.executableIn.includes('frontend'))return {...base,status:'skipped',reason:'not executable in frontend'};
  const {scene:initial}=sceneFor(testCase,fixtures);
  const pipeline=new Pipeline(initial,testCase.selection,testCase.backendResponses||{});
  base.samples=pipeline.samples;
  base.evidence=Object.values(testCase.backendResponses||{}).some(r=>r.provenance==='authored_planner_mock')?'mock':'deterministic';
  const checks:Record<string,boolean>={};
  base.checks=checks;
  const mismatches:string[]=[];
  let outcome:Outcome|undefined;
  let path:Path|undefined;
  let voice:VoiceRun|undefined;
  try{
    if(testCase.channel==='voice'){
      voice=await runVoice(testCase.steps,pipeline);
      outcome=voice.outcomes.at(-1);
      path=voice.lastSay==='held'?'fragment_wait':voice.lastSay==='dropped'?'dedup_dropped':outcome?.path;
    }else{
      for(const step of testCase.steps){
        if(step.manualEdit)pipeline.applyManualEdit(step.manualEdit);
        if(step.select)pipeline.selection={nodes:step.select.nodes||[],edge:step.select.edge??null};
        if(step.proposal)pipeline.setProposal(step.proposal);
        if(step.say!==undefined)outcome=await pipeline.apply(step.say,step.manualEditDuringPlanning);
      }
      path=outcome?.path;
    }
  }catch(error){mismatches.push(`harness error: ${error instanceof Error?error.message:String(error)}`);}
  if(!mismatches.length){
    if(path!==testCase.expectedExecutionPath)mismatches.push(`path: expected ${testCase.expectedExecutionPath}, got ${path}`);
    const final=pipeline.scene;
    let before=mismatches.length;
    if(testCase.expectedResolvedActions){
      if(!outcome?.resolved)mismatches.push('resolved actions: none were produced');
      else mismatches.push(...matchActions(outcome.resolved as unknown as Record<string,unknown>[],testCase.expectedResolvedActions,new Canon(initial,final),new Canon(initial,final),testCase.actionMatch).map(error=>`resolved ${error}`));
      checks.actions=mismatches.length===before;
    }
    if(testCase.expectedSceneInvariants?.length){
      const errors=checkInvariants(final,initial,testCase.expectedSceneInvariants);
      checks.scene=!errors.length;
      mismatches.push(...errors);
    }
    if(testCase.category==='duplicate_delivery'&&testCase.expectedExecutionPath==='dedup_dropped'&&voice&&testCase.expectedVoice?.appliedTexts?.length){
      checks.noExtraMutation=voice.outcomes.filter(o=>o.changed).length===testCase.expectedVoice.appliedTexts.length;
      if(!checks.noExtraMutation)mismatches.push('unexpected mutation count on redelivery');
    }
    const clar=testCase.expectedClarification;
    if(clar){
      before=mismatches.length;
      const actual=outcome?.clarification;
      if(clar.required&&!actual)mismatches.push('clarification: expected one, none asked');
      if(!clar.required&&actual)mismatches.push(`clarification: unexpected question “${actual.message}”`);
      if(clar.required&&actual){
        if(clar.kind&&clar.kind!==actual.kind)mismatches.push(`clarification kind: expected ${clar.kind}, got ${actual.kind}`);
        if(clar.candidateLabels&&JSON.stringify(clar.candidateLabels.map(norm).sort())!==JSON.stringify(actual.candidateLabels.map(norm).sort()))mismatches.push(`clarification candidates: expected ${JSON.stringify(clar.candidateLabels)}, got ${JSON.stringify(actual.candidateLabels)}`);
        if(clar.questionContains&&!actual.message.toLowerCase().includes(clar.questionContains.toLowerCase()))mismatches.push(`clarification text lacks “${clar.questionContains}”: ${actual.message}`);
      }
      checks[clar.required?'questionRequired':'noQuestion']=mismatches.length===before;
    }
    const rejection=testCase.expectedRejection;
    if(rejection){
      const actual=outcome?.rejection;
      if(!actual)mismatches.push('rejection: expected one, none happened');
      else{
        if(actual.layer!==rejection.layer)mismatches.push(`rejection layer: expected ${rejection.layer}, got ${actual.layer}`);
        if(rejection.messageContains&&!actual.message.toLowerCase().includes(rejection.messageContains.toLowerCase()))mismatches.push(`rejection message lacks “${rejection.messageContains}”: ${actual.message}`);
      }
    }
    if(testCase.expectedVoice){
      if(!voice)mismatches.push('expectedVoice requires channel=voice');
      else{
        if(testCase.expectedVoice.appliedTexts&&JSON.stringify(voice.applied)!==JSON.stringify(testCase.expectedVoice.appliedTexts))mismatches.push(`voice applied: expected ${JSON.stringify(testCase.expectedVoice.appliedTexts)}, got ${JSON.stringify(voice.applied)}`);
        for(const fragment of testCase.expectedVoice.errorsContain||[])if(!voice.errors.some(error=>error.includes(fragment)))mismatches.push(`voice errors lack “${fragment}”: ${JSON.stringify(voice.errors)}`);
      }
    }
  }
  if(!mismatches.some(m=>m.startsWith('harness error:'))&&testCase.knownGap&&(!testCase.knownGapIn||testCase.knownGapIn.includes('frontend')))return {...base,actualPath:path,mismatches,status:mismatches.length?'knownGap':'knownGapFixed'};
  return {...base,actualPath:path,mismatches,status:mismatches.length?'fail':'pass'};
}

// ---------------------------------------------------------------- reporting
export function summaryTable(results:CaseResult[]):string{
  const columns:Status[]=['pass','fail','knownGap','knownGapFixed','skipped'];
  const rows:string[]=[];
  const header=['category','split',...columns,'total'];
  const keys=[...new Set(results.map(result=>`${result.category}|${result.split}`))].sort();
  const line=(cells:(string|number)[])=>cells.map((cell,index)=>String(cell).padEnd(index===0?22:index===1?9:14)).join('').trimEnd();
  rows.push(line(header),line(header.map(()=>'-----')));
  const total:Record<string,number>={};
  for(const key of keys){
    const [category,split]=key.split('|');
    const subset=results.filter(result=>result.category===category&&result.split===split);
    rows.push(line([category,split,...columns.map(status=>subset.filter(result=>result.status===status).length),subset.length]));
  }
  for(const split of ['dev','heldout']){
    const subset=results.filter(result=>result.split===split);
    if(!subset.length)continue;
    for(const status of columns)total[`${split}:${status}`]=subset.filter(result=>result.status===status).length;
    rows.push(line(['TOTAL',split,...columns.map(status=>total[`${split}:${status}`]),subset.length]));
  }
  for(const split of ['dev','heldout'])for(const evidence of ['deterministic','mock']){
    const batch=results.filter(r=>r.split===split&&r.evidence===evidence);
    if(!batch.length)continue;
    const scores=[...new Set(batch.flatMap(r=>Object.keys(r.checks||{})))].map(name=>{
      const rated=batch.filter(r=>r.checks?.[name]!==undefined);
      return name+'='+rated.filter(r=>r.checks?.[name]).length+'/'+rated.length;
    });
    const passed=batch.filter(r=>r.status==='pass'||r.status==='knownGapFixed').length;
    rows.push([split,evidence,'allChecks='+passed+'/'+batch.length,...scores].join(' '));
    for(const stage of ['resolve','apply']){
      const samples=batch.flatMap(r=>r.samples||[]).filter(s=>s.stage===stage);
      const values=samples.map(s=>s.ms).sort((a,b)=>a-b);
      const n=values.length;
      if(!n)continue;
      const median=(values[Math.floor((n-1)/2)]+values[Math.floor(n/2)])/2;
      rows.push([stage,'n='+n,'p50_ms='+median.toFixed(4),'p95_ms='+values[Math.ceil(.95*n)-1].toFixed(4),'throws='+samples.filter(s=>s.threw).length].join(' '));
    }
  }
  return rows.join('\n');
}
