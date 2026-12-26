// Run only from the capped, approved M1 Cloud smoke orchestrator.
import {createRequire} from 'node:module';
import path from 'node:path';
import readline from 'node:readline';

const coreDir=process.env.PLAYWRIGHT_CORE_DIR;
const {chromium}=createRequire(path.join(coreDir,'noop.js'))('playwright-core');
const base=process.argv[2];
const browser=await chromium.launch({headless:true,args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']});
const context=await browser.newContext({permissions:['microphone'],viewport:{width:1440,height:900}});
const page=await context.newPage();
const events=[];
const errors=[];
page.on('console',async message=>{
  if(message.type()==='error')errors.push(message.text().slice(0,180));
  if(message.text().includes('voice.livekit')){
    for(const arg of message.args()){
      try{const value=await arg.jsonValue();if(value?.component==='voice.livekit')events.push(value);}catch{}
    }
  }
});
page.on('pageerror',error=>errors.push(String(error.message).slice(0,180)));
const emit=(event,extra={})=>process.stdout.write(JSON.stringify({event,at:Date.now(),...extra})+'\n');
try{
  await page.goto(base+'/sign-up');
  const tag=Date.now();
  await page.fill('#auth-email',`m1-smoke-${tag}@example.test`);
  await page.fill('#auth-password','m1-smoke-password-2026');
  await page.fill('#auth-confirm','m1-smoke-password-2026');
  await page.click('button.site-submit');
  await page.getByRole('button',{name:/Create your first canvas|New diagram|Create/i}).first().click();
  await page.getByRole('button',{name:'Connect mic'}).first().click();
  await page.getByText('Worker ready',{exact:true}).waitFor({timeout:60000});
  emit('ready',{events});
  await new Promise(resolve=>readline.createInterface({input:process.stdin}).once('line',resolve));
  await page.getByRole('button',{name:'Disconnect'}).last().click();
  await page.getByRole('button',{name:'Connect mic'}).first().waitFor({timeout:15000});
  emit('disconnected',{events,errors});
}catch(error){
  emit('failed',{error:String(error).split('\n')[0],events,errors});
  process.exitCode=1;
}finally{
  await context.close();
  await browser.close();
}
