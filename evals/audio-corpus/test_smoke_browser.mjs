// Local browser contract test for heartbeat continuity and immediate disconnect failure.
// The HTTP server and LiveKit module are fakes; this script makes no provider call.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';

const here=path.dirname(new URL(import.meta.url).pathname);
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'voxraft-smoke-browser-test-'));
const wav=path.join(temp,'twelve-seconds.wav');
const frames=12*16000,bytes=Buffer.alloc(44+frames*2);
bytes.write('RIFF',0);bytes.writeUInt32LE(bytes.length-8,4);bytes.write('WAVEfmt ',8);
bytes.writeUInt32LE(16,16);bytes.writeUInt16LE(1,20);bytes.writeUInt16LE(1,22);
bytes.writeUInt32LE(16000,24);bytes.writeUInt32LE(32000,28);bytes.writeUInt16LE(2,32);
bytes.writeUInt16LE(16,34);bytes.write('data',36);bytes.writeUInt32LE(frames*2,40);
fs.writeFileSync(wav,bytes);

function sdk(mode){return `
export const RoomEvent={Disconnected:'disconnected',ParticipantDisconnected:'participant_disconnected',DataReceived:'data_received'};
export const Track={Source:{Microphone:'microphone'}};
export class Room{
  constructor(){this.listeners=new Map();this.name='vx-s1';
    this.localParticipant={identity:'u-s1',publishTrack:async()=>{}};
    this.remoteParticipants=new Map([['a-s1',{identity:'a-s1',attributes:{'voxraft.ready':'s1'}}]]);}
  on(name,fn){this.listeners.set(name,fn);}
  emit(name,value){this.listeners.get(name)?.(value);}
  async connect(){if('${mode}'==='room')setTimeout(()=>this.emit(RoomEvent.Disconnected),1000);
    if('${mode}'==='worker')setTimeout(()=>this.emit(RoomEvent.ParticipantDisconnected,{identity:'a-s1'}),1000);}
  async disconnect(){this.emit(RoomEvent.Disconnected);}
}`;}

async function run(mode){
  const heartbeatTimes=[];
  const server=http.createServer((request,response)=>{
    const route=new URL(request.url,'http://127.0.0.1').pathname;
    const send=(status,body,type='text/html')=>{response.writeHead(status,{'Content-Type':type});response.end(body);};
    if(route==='/sign-up')return send(200,`<form onsubmit="event.preventDefault();location.href='/dashboard'">
      <input id="auth-email"><input id="auth-password"><input id="auth-confirm">
      <button class="site-submit">Create account</button></form>`);
    if(route==='/dashboard')return send(200,`<button onclick="location.href='/app/project-1'">Create your first canvas</button>`);
    if(route==='/app/project-1')return send(200,'<p>Local mock editor</p>');
    if(route==='/assets/mock-livekit.js')return send(200,sdk(mode),'text/javascript');
    if(route==='/api/voice/sessions'&&request.method==='POST')return send(200,JSON.stringify({
      sessionId:'s1',room:'vx-s1',identity:'u-s1',agentIdentity:'a-s1',url:'wss://example.invalid',token:'local-only'}),'application/json');
    if(route==='/api/voice/sessions/s1'&&request.method==='GET'){
      heartbeatTimes.push(performance.now());return send(200,JSON.stringify({status:'active'}),'application/json');}
    if(route==='/api/voice/sessions/s1'&&request.method==='DELETE')return send(200,JSON.stringify({status:'ended'}),'application/json');
    send(404,'missing');
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base=`http://127.0.0.1:${server.address().port}`;
  try{
    const started=performance.now();
    const child=spawn('node',[path.join(here,'smoke_browser.mjs'),base,wav,'mock-livekit.js'],{
      env:process.env,stdio:['ignore','pipe','pipe']});
    let out='',err='';child.stdout.on('data',part=>out+=part);child.stderr.on('data',part=>err+=part);
    const exit=await new Promise(resolve=>child.on('close',resolve));
    const elapsed=(performance.now()-started)/1000;
    const result=JSON.parse(out.trim().split('\n').at(-1));
    if(mode==='continuous'){
      assert.equal(exit,0,err);assert.equal(result.status,'complete');
      assert.ok(heartbeatTimes.length>=2,'lease must renew during 12-second playback');
      for(let i=1;i<heartbeatTimes.length;i++)assert.ok(heartbeatTimes[i]-heartbeatTimes[i-1]<11000);
      assert.ok(elapsed>=12);
    }else{
      assert.notEqual(exit,0);assert.equal(result.status,'failed');
      assert.ok(elapsed<8,`${mode} disconnect took ${elapsed.toFixed(2)} seconds to stop`);
    }
    return {mode,elapsedSeconds:Math.round(elapsed*100)/100,heartbeatRequests:heartbeatTimes.length};
  }finally{await new Promise(resolve=>server.close(resolve));}
}

try{for(const mode of ['continuous','room','worker'])console.log(await run(mode));}
finally{fs.rmSync(temp,{recursive:true,force:true});}
