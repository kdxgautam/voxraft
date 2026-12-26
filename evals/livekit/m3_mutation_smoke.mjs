// Approved M3 only: one disposable project, browser-owned scene, real Cloud RPC.
import {createRequire} from 'node:module';
import {readFileSync} from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {
  buildProjectPersistenceUrl,
  extractProjectId,
  matchTurnReceipt,
  validateFiveTurnAttribution,
  validatePersistedScene,
} from './m3_smoke_helpers.mjs';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const require=createRequire(path.join(process.env.PLAYWRIGHT_CORE_DIR,'noop.js'));
const {chromium}=require('playwright-core');
const base=process.argv[2];
const clips=['rec-0007','rec-0004','rec-0010','rec-0014','rec-0022'];
const waves=Object.fromEntries(clips.map(id=>[id,readFileSync(path.join(root,'evals/audio-corpus/audio',`${id}.wav`)).toString('base64')]));
const references={
  'rec-0007':'add redis','rec-0004':'connect frontend to auth service',
  'rec-0010':'Move the API Gateway above the database',
  'rec-0014':'make this blue','rec-0022':'No, use Redis instead'
};
const browser=await chromium.launch({headless:true,args:['--autoplay-policy=no-user-gesture-required']});
const context=await browser.newContext({permissions:['microphone'],viewport:{width:1440,height:900}});
const page=await context.newPage();
const events=[],errors=[],steps=[];
let ticket=null,capFired=false,capTimer=null,plannerMockCalls=0,projectId=null;
const emit=(event,extra={})=>process.stdout.write(JSON.stringify({event,at:Date.now(),...extra})+'\n');
page.on('console',async message=>{
  if(message.type()==='error')errors.push(message.text().slice(0,180));
  if(message.type()!=='info')return;
  for(const arg of message.args()){
    try{const value=await arg.jsonValue();if(value?.component?.startsWith('voice.'))events.push(value);}catch{}
  }
});
page.on('pageerror',error=>errors.push(`pageerror:${String(error.message).slice(0,180)}`));
page.on('response',async response=>{
  if(!response.url().endsWith('/api/voice/sessions')||response.request().method()!=='POST'||!response.ok())return;
  try{ticket=await response.json();capTimer=setTimeout(()=>{capFired=true;void page.getByRole('button',{name:'Disconnect'}).last().click().catch(()=>{});},80000);}catch{}
});
await page.addInitScript(()=>{
  window.__m3AudioContext=null;window.__m3Destination=null;window.__m3TrackSupplied=false;
  const original=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  navigator.mediaDevices.getUserMedia=async constraints=>{
    if(!constraints?.audio)return original(constraints);
    const audioContext=window.__m3AudioContext??new AudioContext();
    const destination=window.__m3Destination??audioContext.createMediaStreamDestination();
    window.__m3AudioContext=audioContext;window.__m3Destination=destination;
    window.__m3TrackSupplied=true;
    return destination.stream;
  };
});
const scene=()=>page.evaluate(()=>{
  const key=Object.keys(localStorage).find(item=>item.startsWith('bolcanvas.scene.v1.'));
  const revisionKey=Object.keys(localStorage).find(item=>item.startsWith('bolcanvas.revision.v1.'));
  if(!key)return null;
  const value=JSON.parse(localStorage.getItem(key));
  return {revision:Number(localStorage.getItem(revisionKey)||0),nodes:value.nodes.map(n=>({id:n.id,label:n.label,x:n.x,y:n.y,color:n.color})),
    edges:value.edges.map(e=>({id:e.id,sourceId:e.sourceId,targetId:e.targetId})),past:value.past.length};
});
const sendTyped=async text=>{
  await page.waitForSelector('#command:not([disabled])',{timeout:10000});
  const before=(await scene())?.revision??0;
  await page.fill('#command',text);await page.press('#command','Enter');
  await page.waitForFunction(revision=>{
    const key=Object.keys(localStorage).find(item=>item.startsWith('bolcanvas.revision.v1.'));
    return Number(localStorage.getItem(key)||0)>revision;
  },before,{timeout:10000});
  steps.push({kind:'typed',text,scene:await scene()});
};
const play=async id=>{
  if(capFired)throw new Error('room cap reached');
  const turnsBefore=events.filter(item=>item.component==='voice.turn').length;
  await page.evaluate(async data=>{
    const ctx=window.__m3AudioContext,dest=window.__m3Destination;
    if(!ctx||!dest||!window.__m3TrackSupplied||dest.stream.getAudioTracks()[0].readyState!=='live')throw new Error('microphone injection missing');
    await ctx.resume();
    const bytes=Uint8Array.from(atob(data),c=>c.charCodeAt(0));
    const buffer=await ctx.decodeAudioData(bytes.buffer);
    const source=ctx.createBufferSource();source.buffer=buffer;source.connect(dest);
    await new Promise((resolve,reject)=>{source.onended=resolve;try{source.start();}catch(error){reject(error);}});
  },waves[id]);
  const deadline=Date.now()+12000;
  while(Date.now()<deadline&&!capFired&&events.filter(item=>item.component==='voice.turn').length<=turnsBefore)
    await page.waitForTimeout(100);
  const turns=events.filter(item=>item.component==='voice.turn');
  if(turns.length<=turnsBefore)throw new Error(`missing completed turn for ${id}`);
  const turn=turns[turnsBefore];
  const commandId=`voice:${turn.turnId}`;
  while(Date.now()<deadline&&!capFired&&!matchTurnReceipt(events,turn))
    await page.waitForTimeout(100);
  const receipt=matchTurnReceipt(events,turn);
  steps.push({kind:'speech',slot:id,reference:references[id],turn,receipt,scene:await scene()});
  if(!receipt)throw new Error(`missing RPC receipt for ${id} (${commandId})`);
};
try{
  await page.route('**/api/plan',async route=>{
    if(route.request().method()==='POST'){
      let body;try{body=JSON.parse(route.request().postData()||'{}');}catch{}
      if(body?.revision_of&&/use redis instead/i.test(body.text||'')){
        if(plannerMockCalls>=1)return route.fulfill({status:429,contentType:'application/json',body:JSON.stringify({detail:'Smoke planner cap reached'})});
        plannerMockCalls++;
        return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({actions:[{type:'ADD_NODE',label:'Redis'}],mode:'llm'})});
      }
    }
    await route.continue();
  });
  await page.goto(base+'/sign-up');
  const tag=Date.now();
  await page.fill('#auth-email',`m3-smoke-${tag}@example.test`);
  await page.fill('#auth-password','m3-smoke-password-2026');
  await page.fill('#auth-confirm','m3-smoke-password-2026');
  await page.click('button.site-submit');
  await page.getByRole('button',{name:/Create your first canvas|New diagram|Create/i}).first().click();
  await page.waitForSelector('#command:not([disabled])',{timeout:15000});
  projectId=extractProjectId(page.url());
  const persistenceUrl=buildProjectPersistenceUrl(base,projectId);
  for(const text of ['Use architecture','Add Frontend','Add API Gateway','Add Database','Add Auth Service'])await sendTyped(text);
  await page.getByRole('button',{name:'Connect mic'}).first().click();
  await page.getByText('Worker ready',{exact:true}).waitFor({timeout:45000});
  emit('ready',{projectId,sessionId:ticket?.sessionId,scene:await scene()});
  await play('rec-0007');
  if(steps.at(-1)?.receipt?.outcome==='clarification_required'){
    await sendTyped('Redis');
  }
  await play('rec-0004');
  if(steps.at(-1)?.receipt?.outcome==='clarification_required'){
    await sendTyped('yes');
  }
  await play('rec-0010');
  if(steps.at(-1)?.receipt?.outcome==='clarification_required'){
    await sendTyped('yes');
  }
  await play('rec-0014');
  if(steps.at(-1)?.receipt?.outcome==='clarification_required'){
    await sendTyped('Frontend');
  }
  await sendTyped('Add Kafka');
  await play('rec-0022');
  if(steps.at(-1)?.receipt?.outcome==='clarification_required'){
    await sendTyped('Redis');
  }
  await sendTyped('Undo');
  const finalScene=await scene();
  await page.waitForFunction(async ({revision,url})=>{
    const response=await fetch(url);
    return response.ok&&(await response.json()).project?.sceneRevision>=revision;
  },{revision:finalScene.revision,url:persistenceUrl},{timeout:6000,polling:200});
  const stored=await page.evaluate(async url=>{
    const response=await fetch(url);
    if(!response.ok)return {status:response.status};
    const value=(await response.json()).project;
    return {status:response.status,revision:value.sceneRevision,nodes:value.scene?.nodes?.length,edges:value.scene?.edges?.length};
  },persistenceUrl);
  const attribution=validateFiveTurnAttribution(clips,steps);
  if(!attribution.ok)throw new Error(`incomplete or mismatched five-turn RPC coverage: ${attribution.reason}`);
  const persistence=validatePersistedScene(stored,finalScene);
  if(!persistence.ok)throw new Error(`final scene was not persisted before disconnect: ${persistence.reason}`);
  await page.getByRole('button',{name:'Disconnect'}).last().click();
  await page.getByRole('button',{name:'Connect mic'}).first().waitFor({timeout:12000});
  emit('complete',{projectId,sessionId:ticket?.sessionId,steps,events,finalScene,stored,
    plannerMockCalls,errors,capFired});
}catch(error){
  try{await page.getByRole('button',{name:'Disconnect'}).last().click({timeout:2000});}catch{}
  const disconnectDeadline=Date.now()+3000;
  while(Date.now()<disconnectDeadline){
    if(events.some(item=>item?.event==='DISCONNECTING'))break;
    const reconnected=await page.getByRole('button',{name:'Connect mic'}).first().isVisible().catch(()=>false);
    if(reconnected)break;
    await page.waitForTimeout(100);
  }
  let stored=null;
  if(projectId){
    try{
      const url=buildProjectPersistenceUrl(base,projectId);
      stored=await page.evaluate(async target=>{
        const response=await fetch(target);
        if(!response.ok)return {status:response.status};
        const value=(await response.json()).project;
        return {status:response.status,revision:value.sceneRevision,nodes:value.scene?.nodes?.length,edges:value.scene?.edges?.length};
      },url);
    }catch{}
  }
  emit('failed',{projectId,sessionId:ticket?.sessionId,error:String(error.message||error).split('\n')[0],
    steps,events,stored,plannerMockCalls,errors,capFired,finalScene:await scene().catch(()=>null)});
  process.exitCode=1;
}finally{
  clearTimeout(capTimer);
  try{await page.getByRole('button',{name:'Disconnect'}).last().click({timeout:2000});}catch{}
  await context.close();await browser.close();
}
