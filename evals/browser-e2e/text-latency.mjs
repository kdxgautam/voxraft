#!/usr/bin/env node
// Voxraft browser end-to-end baseline: TYPED commands, local parser only, no provider credentials.
//
// Category: BROWSER_E2E (headless Chromium + real FastAPI process on loopback + real Excalidraw canvas).
// This is NOT a voice measurement and NOT production latency: no microphone, no STT, no network, no LLM.
//
// What it measures, all on the page's own monotonic clock (performance.now()):
//   plan   ms  /api/plan round trip as logged by the app (App.tsx commitPlanned)
//   scene  ms  resolvePlannedActions + execute (not separable today)
//   view   ms  commit to the second animation frame (App.tsx; capped by a 300 ms fallback timer)
//   submit-to-log ms  form submit event to the moment the Command Activity entry appears (observer in this harness)
// It also verifies final scene correctness from the autosaved scene in localStorage.
//
// Requirements: Node 20+, playwright-core (NOT a repo dependency), and a Chromium build Playwright can find.
//   npm install --prefix /tmp/pw playwright-core
//   PLAYWRIGHT_CORE_DIR=/tmp/pw node evals/browser-e2e/text-latency.mjs --runs 1
// The harness starts and stops its own backend with a scrubbed environment. It never reads backend/.env.
import {spawn,execFileSync} from 'node:child_process';
import {createRequire} from 'node:module';
import {mkdtempSync,mkdirSync,writeFileSync,existsSync} from 'node:fs';
import {createServer} from 'node:net';
import {tmpdir,cpus,platform,release} from 'node:os';
import {randomBytes} from 'node:crypto';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const args=process.argv.slice(2);
const option=(name,fallback)=>{const index=args.indexOf(`--${name}`);return index>=0?args[index+1]:fallback;};
const runs=Number(option('runs','1'));
const timeoutMs=Number(option('timeout-ms','8000'));
const coreDir=process.env.PLAYWRIGHT_CORE_DIR||'/tmp/pw';
let chromium;
try{({chromium}=createRequire(path.join(coreDir,'noop.js'))('playwright-core'));}
catch{console.error(`playwright-core not found in ${coreDir}. Run: npm install --prefix ${coreDir} playwright-core`);process.exit(2);}
if(!existsSync(path.join(root,'dist','index.html'))){console.error('dist/ is missing. Run `npm run build` first.');process.exit(2);}

const freePort=()=>new Promise((resolve,reject)=>{const server=createServer();server.listen(0,'127.0.0.1',()=>{const {port}=server.address();server.close(()=>resolve(port));});server.on('error',reject);});
const percentile=(values,fraction)=>{const sorted=[...values].sort((a,b)=>a-b);return sorted[Math.max(0,Math.ceil(fraction*sorted.length)-1)];};
const stats=(values,failures=0)=>values.length?{n:values.length,failures,p50:percentile(values,.5),p95:percentile(values,.95),min:Math.min(...values),max:Math.max(...values)}:{n:0,failures,p50:null,p95:null,min:null,max:null};

const components=['Frontend','API Gateway','Auth Service','Order Service','Payment Service','Inventory Service','Notification Service','Search Service','Cache Layer','Message Queue','Worker','Analytics Service','Billing Service','Email Service','Report Service','Audit Service'];
const connections=[['Frontend','API Gateway'],['API Gateway','Auth Service'],['API Gateway','Order Service'],['API Gateway','Payment Service'],['Order Service','Inventory Service'],['Order Service','Message Queue'],['Message Queue','Worker'],['Worker','Email Service'],['Payment Service','Billing Service'],['API Gateway','Search Service']];
const logPattern=/^(.*) · (local parser|AI planner) · plan (\d+) ms · scene (\d+) ms · view ~(\d+) ms$/;

async function main(){
  const dataDir=mkdtempSync(path.join(tmpdir(),'voxraft-e2e-'));
  const port=await freePort();
  const env={VOXRAFT_ENV:'development',PATH:process.env.PATH,HOME:dataDir,STATIC_DIR:path.join(root,'dist'),AUTH_SECRET_KEY:randomBytes(32).toString('hex'),BOLCANVAS_DB_PATH:path.join(dataDir,'e2e.sqlite3')};
  const leaked=Object.keys(env).filter(name=>/KEY|TOKEN|SECRET|URL/.test(name)&&name!=='AUTH_SECRET_KEY');
  if(leaked.length)throw new Error(`refusing to start with provider-looking variables: ${leaked.join(',')}`);
  const server=spawn(path.join(root,'backend','.venv','bin','uvicorn'),['main:app','--host','127.0.0.1','--port',String(port),'--no-server-header'],{cwd:path.join(root,'backend'),env,stdio:['ignore','pipe','pipe']});
  let serverLog='';server.stdout.on('data',chunk=>{serverLog+=chunk;});server.stderr.on('data',chunk=>{serverLog+=chunk;});
  const base=`http://127.0.0.1:${port}`;
  const stop=()=>{if(!server.killed)server.kill('SIGTERM');};
  process.on('exit',stop);
  for(let attempt=0;;attempt++){
    try{if((await fetch(`${base}/api/health`)).ok)break;}catch{}
    if(attempt>50)throw new Error(`backend did not start:\n${serverLog}`);
    await new Promise(resolve=>setTimeout(resolve,200));
  }
  const browser=await chromium.launch({headless:true});
  const results=[];
  try{
    for(let run=0;run<runs;run++)results.push(await scenario(browser,base,run));
  }finally{await browser.close();stop();}
  const commands=results.flatMap(result=>result.commands);
  const ok=commands.filter(item=>item.ok);
  const stage=(rows,key)=>{
    const values=rows.map(i=>i[key]).filter(Number.isFinite);
    return stats(values,rows.length-values.length);
  };
  const group=(filter)=>{const rows=commands.filter(filter);const good=rows.filter(item=>item.ok);return {route:stage(rows,'route'),submitToDraw:stage(rows,'submitToDraw'),plan:stats(good.map(i=>i.plan),rows.length-good.length),scene:stats(good.map(i=>i.scene),rows.length-good.length),view:stats(good.map(i=>i.view),rows.length-good.length),submitToLog:stats(good.map(i=>i.submitToLog),rows.length-good.length)};};
  const git=(...gitArgs)=>{try{return execFileSync('git',gitArgs,{cwd:root}).toString().trim();}catch{return null;}};
  const report={
    category:'BROWSER_E2E',
    label:'typed commands, local parser only, headless Chromium, loopback backend, no provider credentials. NOT voice and NOT production latency.',
    generatedAt:new Date().toISOString(),
    commit:git('rev-parse','HEAD'),workingTreeDirty:!!git('status','--porcelain'),
    environment:{node:process.version,platform:`${platform()} ${release()}`,cpu:cpus()[0]?.model,cores:cpus().length,browser:`chromium ${results[0]?.browserVersion}`},
    runs,
    commandsTotal:commands.length,commandsOk:ok.length,
    byKind:{add:group(i=>i.kind==='add'),connect:group(i=>i.kind==='connect'),setup:group(i=>i.kind==='setup')},
    all:group(()=>true),
    aiPlannerLogged:commands.filter(i=>i.mode==='AI planner').length,
    scenes:results.map(result=>result.scene),
    consoleErrors:results.reduce((sum,result)=>sum+result.consoleErrors,0),
    pageErrors:results.reduce((sum,result)=>sum+result.pageErrors,0),
    errorSamples:results.flatMap(result=>result.errorSamples),
    failures:commands.filter(i=>!i.ok).map(i=>({command:i.command,reason:i.reason})),
    commands
  };
  const outDir=path.join(root,'evals','results');mkdirSync(outDir,{recursive:true});
  const outFile=path.join(outDir,`browser-e2e-${report.generatedAt.replace(/[:.]/g,'-')}.json`);
  writeFileSync(outFile,JSON.stringify(report,null,2));
  const row=(name,s)=>`${name.padEnd(28)} n=${String(s.n).padStart(3)} fail=${s.failures} p50=${s.p50} p95=${s.p95} min=${s.min} max=${s.max}`;
  console.log(`BROWSER_E2E (${report.label})`);
  for(const kind of ['setup','add','connect'])for(const metric of ['route','plan','scene','view','submitToLog','submitToDraw'])console.log(row(`${kind}.${metric} (ms)`,report.byKind[kind][metric]));
  console.log(row('all.view (ms)',report.all.view));console.log(row('all.submitToLog (ms)',report.all.submitToLog));
  console.log(`commands ok ${ok.length}/${commands.length}; logged as AI planner: ${report.aiPlannerLogged}; console errors: ${report.consoleErrors}; page errors: ${report.pageErrors}`);
  for(const sample of report.errorSamples)console.log(`console/page error sample: ${sample}`);
  for(const scene of report.scenes)console.log(`final scene: ${JSON.stringify(scene)}`);
  console.log(`report: ${path.relative(root,outFile)} (git-ignored)`);
  const bad=report.aiPlannerLogged>0||report.pageErrors>0||commands.some(i=>!i.ok)||results.some(result=>!result.scene.correct);
  process.exitCode=bad?1:0;
}

async function scenario(browser,base,run){
  const context=await browser.newContext({viewport:{width:1440,height:900}});
  const page=await context.newPage();
  let consoleErrors=0,pageErrors=0;
  const errorSamples=[];
  page.on('console',message=>{if(message.type()==='error'){consoleErrors++;if(errorSamples.length<5)errorSamples.push(`${message.text().slice(0,200)} @ ${message.location().url}`);}});
  page.on('pageerror',error=>{pageErrors++;if(errorSamples.length<5)errorSamples.push(`pageerror: ${String(error.message).slice(0,200)}`);});
  await page.addInitScript(()=>{
    window.__submits=[];window.__logs=[];let last='';
    // Observe only the isolated benchmark page. First visible canvas draw after
    // scene persistence is a rendering proxy, not GPU presentation time.
    let sample;
    document.addEventListener('submit',()=>{
      sample={at:performance.now()};
      window.__submits.push(sample);
    },true);
    const fetchOriginal=window.fetch;
    window.fetch=function(url,...args){
      if(sample && url==='/api/plan')sample.route??=performance.now()-sample.at;
      return fetchOriginal.call(this,url,...args);
    };
    const save=Storage.prototype.setItem;
    Storage.prototype.setItem=function(key,...args){
      save.call(this,key,...args);
      if(sample && key.startsWith('bolcanvas.scene.v1.'))sample.saved=true;
    };
    const draw=CanvasRenderingContext2D.prototype.drawImage;
    CanvasRenderingContext2D.prototype.drawImage=function(...args){
      draw.apply(this,args);
      if(sample?.saved && sample.submitToDraw===undefined && this.canvas.isConnected && this.canvas.clientWidth)
        sample.submitToDraw=performance.now()-sample.at;
    };
    new MutationObserver(()=>{const first=document.querySelector('.log-list .log.command span:nth-child(2)');const text=first?.textContent||'';if(text&&text!==last){last=text;window.__logs.push({text,at:performance.now()});}}).observe(document,{subtree:true,childList:true,characterData:true});
  });
  await page.goto(`${base}/sign-up`);
  const email=`e2e-${run}-${Date.now()}@example.com`,password='correct-horse-battery';
  await page.fill('#auth-email',email);await page.fill('#auth-password',password);await page.fill('#auth-confirm',password);
  await page.click('button.site-submit');
  await page.getByRole('button',{name:/Create your first canvas|New diagram|Create/i}).first().click();
  await page.waitForSelector('#command:not([disabled])',{timeout:timeoutMs});
  const commands=[];
  const send=async(command,kind)=>{
    const submitsBefore=await page.evaluate(()=>window.__submits.length),logsBefore=await page.evaluate(()=>window.__logs.length);
    await page.waitForSelector('#command:not([disabled])',{timeout:timeoutMs});
    await page.fill('#command',command);await page.press('#command','Enter');
    try{
      await page.waitForFunction(count=>window.__logs.length>count,logsBefore,{timeout:timeoutMs,polling:10});
      const {entry,submit}=await page.evaluate(([logCount,submitCount])=>({entry:window.__logs[logCount],submit:window.__submits[submitCount]}),[logsBefore,submitsBefore]);
      const match=logPattern.exec(entry.text);
      if(!match||match[1]!==command)return commands.push({command,kind,ok:false,reason:`unexpected activity entry: ${entry.text}`});
      commands.push({command,kind,ok:true,route:submit.route,submitToDraw:submit.submitToDraw,mode:match[2],plan:+match[3],scene:+match[4],view:+match[5],submitToLog:Math.round((entry.at-submit.at)*10)/10});
    }catch(error){commands.push({command,kind,ok:false,reason:String(error.message).split('\n')[0]});}
  };
  await send('Use architecture','setup');
  for(const name of components)await send(`Add ${name}`,'add');
  for(const [from,to] of connections)await send(`Connect ${from} to ${to}`,'connect');
  const read=()=>page.evaluate(()=>{for(let i=0;i<localStorage.length;i++){const key=localStorage.key(i);if(key?.startsWith('bolcanvas.scene.v1')){const scene=JSON.parse(localStorage.getItem(key));return {nodes:scene.nodes.length,edges:scene.edges.length,past:scene.past.length,future:scene.future.length,type:scene.context.type,labels:scene.nodes.map(n=>n.label)};}}return null;});
  await page.waitForTimeout(400);
  const built=await read();
  const clickHistory=async(label)=>{await page.click(`button[aria-label="${label}"]`);await page.waitForTimeout(150);};
  for(let i=0;i<3;i++)await clickHistory('Undo');
  const undone=await read();
  for(let i=0;i<3;i++)await clickHistory('Redo');
  const redone=await read();
  const browserVersion=browser.version();
  await context.close();
  const correct=!!built&&!!undone&&!!redone&&built.type==='architecture'&&built.nodes===components.length&&built.edges===connections.length
    &&components.every(name=>built.labels.includes(name))&&undone.edges===connections.length-3&&undone.nodes===components.length&&redone.edges===connections.length&&redone.future===0;
  return {browserVersion,commands,consoleErrors,pageErrors,errorSamples,scene:{correct,built:built&&{nodes:built.nodes,edges:built.edges,type:built.type},afterUndo3:undone&&{nodes:undone.nodes,edges:undone.edges},afterRedo3:redone&&{nodes:redone.nodes,edges:redone.edges}}};
}

main().catch(error=>{console.error(error);process.exit(1);});
