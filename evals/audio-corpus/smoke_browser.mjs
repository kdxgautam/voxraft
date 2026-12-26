// Approved-only browser arm. WebAudio publishes the paired WAV once as a LiveKit microphone.
import {createRequire} from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
const require=createRequire(path.join(process.env.PLAYWRIGHT_CORE_DIR,'noop.js'));
const {chromium}=require('playwright-core');
const [base,wav,sdkAsset]=process.argv.slice(2);
const audio=fs.readFileSync(wav).toString('base64');
const browser=await chromium.launch({headless:true,args:['--autoplay-policy=no-user-gesture-required']});
const context=await browser.newContext();
const page=await context.newPage();
try{
  await page.goto(base+'/sign-up');
  await page.fill('#auth-email',`m2-smoke-${Date.now()}@example.test`);
  await page.fill('#auth-password','m2-smoke-password-2026');
  await page.fill('#auth-confirm','m2-smoke-password-2026');
  await page.click('button.site-submit');
  await page.getByRole('button',{name:/Create your first canvas|New diagram|Create/i}).first().click();
  await page.waitForURL(/\/app\/[^/]+$/,{timeout:15000});
  const projectId=new URL(page.url()).pathname.split('/').filter(Boolean).at(-1);
  const result=await page.evaluate(async({audio,asset,projectId})=>{
    const {Room,RoomEvent,Track}=await import(`/assets/${asset}`);
    const response=await fetch('/api/voice/sessions',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({projectId,requestId:crypto.randomUUID()})});
    if(!response.ok)throw new Error(`session_${response.status}`);
    const ticket=await response.json();
    const events=[];
    const room=new Room();
    let playbackStartMs=null;
    let audioContext;
    let cleanupRequestStatus=null;
    let hardStop;
    let heartbeatTimer;
    let hardStopFired=false;
    let heartbeatFailed=false;
    let disconnectedEarly=false;
    let workerLeft=false;
    let intentionalDisconnect=false;
    let roomConnectedAtMs=null;
    const heartbeatTimesMs=[];
    try{
      room.on(RoomEvent.Disconnected,()=>{if(!intentionalDisconnect)disconnectedEarly=true;});
      room.on(RoomEvent.ParticipantDisconnected,peer=>{
        if(peer.identity===ticket.agentIdentity)workerLeft=true;
      });
      room.on(RoomEvent.DataReceived,(payload,participant,_kind,topic)=>{
        if(participant?.identity!==ticket.agentIdentity||topic!=='voxraft.transcript.v1'||payload.byteLength>8192)return;
        try{const value=JSON.parse(new TextDecoder().decode(payload));
          if(value.version===1&&value.sessionId===ticket.sessionId&&value.projectId===projectId)
            events.push({atMs:performance.now(),...value});
        }catch{}
      });
      await room.connect(ticket.url,ticket.token,{autoSubscribe:false});
      roomConnectedAtMs=performance.now();
      hardStop=setTimeout(()=>{hardStopFired=true;void room.disconnect();},90000);
      if(room.name!==ticket.room||room.localParticipant.identity!==ticket.identity)throw new Error('room_binding');
      const heartbeat=async()=>{
        try{const status=await fetch(`/api/voice/sessions/${ticket.sessionId}`);
          if(!status.ok||(await status.json()).status!=='active')heartbeatFailed=true;
          else heartbeatTimesMs.push(performance.now());
        }catch{heartbeatFailed=true;}
      };
      await heartbeat();
      if(heartbeatFailed)throw new Error('session_heartbeat_failed');
      heartbeatTimer=setInterval(()=>{void heartbeat();},10000);
      const readyDeadline=performance.now()+20000;
      while(performance.now()<readyDeadline){
        if(heartbeatFailed||disconnectedEarly)throw new Error('session_lost_before_worker_ready');
        const peer=room.remoteParticipants.get(ticket.agentIdentity);
        if(peer?.attributes['voxraft.ready']===ticket.sessionId)break;
        await new Promise(resolve=>setTimeout(resolve,100));
      }
      if(room.remoteParticipants.get(ticket.agentIdentity)?.attributes['voxraft.ready']!==ticket.sessionId)
        throw new Error('worker_readiness_timeout');
      const bytes=Uint8Array.from(atob(audio),c=>c.charCodeAt(0));
      audioContext=new AudioContext();
      const decoded=await audioContext.decodeAudioData(bytes.buffer);
      const source=audioContext.createBufferSource();
      source.buffer=decoded;
      const destination=audioContext.createMediaStreamDestination();
      source.connect(destination);
      await room.localParticipant.publishTrack(destination.stream.getAudioTracks()[0],
        {source:Track.Source.Microphone});
      await audioContext.resume();
      // Publishing immediately before playback avoids sending readiness-wait silence.
      // The WAV still begins with six measured silent seconds for STT subscription.
      playbackStartMs=performance.now();
      source.start();
      await new Promise((resolve,reject)=>{
        const watchdog=setInterval(()=>{
          if(heartbeatFailed||disconnectedEarly||workerLeft||hardStopFired){
            clearInterval(watchdog);
            reject(new Error(hardStopFired?'room_cap_exceeded':'session_lost_during_playback'));
            try{source.stop();}catch{}
          }
        },100);
        source.onended=()=>{clearInterval(watchdog);resolve();};
      });
      const tailDeadline=performance.now()+4000;
      while(performance.now()<tailDeadline&&events.filter(item=>item.kind==='turn').length<5){
        if(heartbeatFailed||disconnectedEarly||workerLeft)throw new Error('session_lost_during_playback');
        await new Promise(resolve=>setTimeout(resolve,100));
      }
      if(hardStopFired)throw new Error('room_cap_exceeded');
      if(heartbeatFailed||disconnectedEarly||workerLeft)throw new Error('session_lost_during_playback');
      return {status:'complete',sessionId:ticket.sessionId,projectId,playbackStartMs,roomConnectedAtMs,events,
        decodedAudioSeconds:decoded.duration,playbackCompleted:true,connectedThroughPlayback:true,
        heartbeatTimesMs};
    }finally{
      clearTimeout(hardStop);
      clearInterval(heartbeatTimer);
      intentionalDisconnect=true;
      await room.disconnect().catch(()=>{});
      window.__smokeRoomDisconnectedAtMs=performance.now();
      if(audioContext)await audioContext.close().catch(()=>{});
      try{const ended=await fetch(`/api/voice/sessions/${ticket.sessionId}`,{method:'DELETE'});
        cleanupRequestStatus=ended.status;}catch{}
      window.__smokeCleanupStatus=cleanupRequestStatus;
    }
  },{audio,asset:sdkAsset,projectId});
  result.cleanupRequestStatus=await page.evaluate(()=>window.__smokeCleanupStatus);
  result.roomDisconnectedAtMs=await page.evaluate(()=>window.__smokeRoomDisconnectedAtMs);
  process.stdout.write(JSON.stringify(result)+'\n');
}catch(error){
  process.stdout.write(JSON.stringify({status:'failed',errorType:error?.name||'Error'})+'\n');
  process.exitCode=1;
}finally{await context.close();await browser.close();}
