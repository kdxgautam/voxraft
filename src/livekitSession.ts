import type {LocalAudioTrack, Room} from 'livekit-client';
import {voiceCommandReceiptSchema,voiceCommandRequestSchema,voiceSnapshotRequestSchema,voiceSnapshotResponseSchema,type VoiceRpcHandlers} from './voiceRpc';

type Ticket = {
  sessionId:string; room:string; identity:string; agentIdentity:string;
  url:string; token:string; expiresAt:number;
  mutationEnabled?:boolean;
};
type Phase = 'IDLE'|'CONNECTING'|'CONNECTED'|'WORKER_READY'|'LISTENING'|'USER_SPEAKING'|'AWAITING_CONTINUATION'|'FINALIZING_TURN'|'COMMAND_TRANSCRIPT_READY'|'RECONNECTING'|'DISCONNECTING'|'DISCONNECTED'|'FAILED';
export type RoomStatus = {mode:'livekit'; phase:Phase; active:boolean; detail:string};
export type SpeechMode='connection'|'gnani';
export type TurnEvent={version:1;kind:'turn';sessionId:string;projectId:string;sequence:number;turnId:string;text:string;segmentIds:string[];startMs:number;endMs:number;recognitionMs:number;reason:string};
export type StartupTiming={
  sessionCreateMs?:number;
  sdkImportMs?:number;
  roomConnectMs?:number;
  micCreateMs?:number;
  micPublishMs?:number;
  workerReadyMs?:number;
  listeningMs?:number;
  workerPipelineTiming?:{micSubscribeMs?:number;sttInitMs?:number;firstProviderEventMs?:number};
};

const endpoint='/api/voice/sessions';
const labels:Record<Phase,string>={
  IDLE:'Idle', CONNECTING:'Connecting…', CONNECTED:'Connected', WORKER_READY:'Worker ready',
  LISTENING:'Listening', USER_SPEAKING:'Hearing you…', AWAITING_CONTINUATION:'Waiting for more…',
  FINALIZING_TURN:'Finishing transcript…', COMMAND_TRANSCRIPT_READY:'Command transcript ready',
  RECONNECTING:'Reconnecting…', DISCONNECTING:'Disconnecting…', DISCONNECTED:'Disconnected', FAILED:'Connection failed'
};
export function roomLabel(phase:Phase){return labels[phase];}

// Each instance owns exactly one join attempt. The optional RPC handlers keep scene ownership in App.
export class LiveKitSession {
  private ticket?:Ticket;
  private room?:Room;
  private mic?:LocalAudioTrack;
  private poll?:number;
  private deadline?:number;
  private timeout?:number;
  private pipelineWatchdog?:number;
  private started?:number;
  private startupTiming:StartupTiming={};
  private ended=false;
  private phase:Phase='IDLE';
  private statusDetail='';
  private published=false;
  private muted=false;
  private pipelineReady=false;
  private workerReady=false;
  private lastSequence=-1;
  private seenTurns=new Set<string>();
  private checking=false;
  private failures=0;
  private rpcRegistered=false;
  private visibilityListener?:()=>void;
  private readonly snapshotCache=new Map<string,{payload:string;response:string}>();
  private readonly snapshotInFlight=new Map<string,{payload:string;promise:Promise<string>}>();

  constructor(private projectId:string,private notify:(status:RoomStatus)=>void,
    private speechMode:SpeechMode='connection',private onTurn?:(turn:TurnEvent)=>void,
    private onInterim?:(text:string)=>void,private rpc?:VoiceRpcHandlers,
    private loadSdk:()=>Promise<typeof import('livekit-client')>=()=>import('livekit-client')){}

  getStartupTiming():StartupTiming{return {...this.startupTiming};}
  getSessionId():string|undefined{return this.ticket?.sessionId;}
  isActiveSession(sessionId:string){return !this.ended&&this.ticket?.sessionId===sessionId;}

  private async authorizedRpc(identity:string){
    if(this.ended||!this.ticket?.mutationEnabled||!this.rpc?.isCurrentProject()
      ||identity!==this.ticket.agentIdentity||this.room?.localParticipant.identity!==this.ticket.identity
      ||this.phase==='RECONNECTING'||this.phase==='DISCONNECTING'||this.phase==='FAILED')throw new Error('RPC not authorized');
    const response=await fetch(this.sessionPath(),{cache:'no-store',signal:AbortSignal.timeout(4500)});
    if(!response.ok||(await response.json()).status!=='active'||this.ended)throw new Error('Session inactive');
  }

  private registerRpc(room:Room){
    if(!this.ticket?.mutationEnabled||!this.rpc)return;
    const ticket=this.ticket,handlers=this.rpc;
    room.registerRpcMethod('vx.scene.snapshot.v1',async invocation=>{
      if(new TextEncoder().encode(invocation.payload).byteLength>8192)throw new Error('RPC too large');
      await this.authorizedRpc(invocation.callerIdentity);
      const request=voiceSnapshotRequestSchema.parse(JSON.parse(invocation.payload));
      if(request.sessionId!==ticket.sessionId||request.projectId!==this.projectId)throw new Error('RPC binding mismatch');
      const cached=this.snapshotCache.get(request.commandId);
      if(cached){if(cached.payload!==invocation.payload)throw new Error('RPC command ID conflict');return cached.response;}
      const running=this.snapshotInFlight.get(request.commandId);
      if(running){if(running.payload!==invocation.payload)throw new Error('RPC command ID conflict');return running.promise;}
      const promise=(async()=>{
        const response=voiceSnapshotResponseSchema.parse(await handlers.snapshot(request));
        if(response.commandId!==request.commandId||response.turnId!==request.turnId||response.sequence!==request.sequence||response.sessionId!==request.sessionId||response.projectId!==request.projectId)throw new Error('RPC response mismatch');
        const encoded=JSON.stringify(response);
        this.snapshotCache.set(request.commandId,{payload:invocation.payload,response:encoded});
        if(this.snapshotCache.size>256)this.snapshotCache.delete(this.snapshotCache.keys().next().value!);
        return encoded;
      })();
      this.snapshotInFlight.set(request.commandId,{payload:invocation.payload,promise});
      try{return await promise;}finally{this.snapshotInFlight.delete(request.commandId);}
    });
    room.registerRpcMethod('vx.command.submit.v1',async invocation=>{
      if(new TextEncoder().encode(invocation.payload).byteLength>8192)throw new Error('RPC too large');
      await this.authorizedRpc(invocation.callerIdentity);
      const request=voiceCommandRequestSchema.parse(JSON.parse(invocation.payload));
      if(request.sessionId!==ticket.sessionId||request.projectId!==this.projectId)throw new Error('RPC binding mismatch');
      const response=voiceCommandReceiptSchema.parse(await handlers.execute(request));
      if(response.commandId!==request.commandId||response.turnId!==request.turnId||response.sequence!==request.sequence||response.sessionId!==request.sessionId||response.projectId!==request.projectId)throw new Error('RPC response mismatch');
      return JSON.stringify(response);
    });
    this.rpcRegistered=true;
  }

  private event(event:string){
    console.info({component:'voice.livekit',event,sessionId:this.ticket?.sessionId,
      elapsedMs:Math.round(performance.now()-(this.started??performance.now()))});
  }

  private status(phase:Phase,detail=''){
    if(this.phase===phase&&this.statusDetail===detail)return;
    this.phase=phase;
    this.statusDetail=detail;
    this.event(phase);
    this.notify({phase,mode:'livekit',active:phase!=='DISCONNECTED'&&phase!=='FAILED',detail});
  }

  private checkWorker=()=>{
    if(this.ended||!this.published||!this.ticket||this.phase==='RECONNECTING')return;
    const peer=this.room?.remoteParticipants.get(this.ticket.agentIdentity);
    if(peer?.isAgent && peer.attributes['voxraft.ready']===this.ticket.sessionId){
      window.clearTimeout(this.timeout);
      this.workerReady=true;
      if(this.startupTiming.workerReadyMs===undefined&&this.started!==undefined){
        this.startupTiming.workerReadyMs=Math.round(performance.now()-this.started);
      }
      this.status('WORKER_READY',this.speechMode==='gnani'?'Starting transcription…':'Microphone on · Transcription off');
      this.checkPipeline();
    }else if(this.workerReady){
      this.workerReady=false;
      void this.finish('Worker unavailable. Retry the connection.');
    }
  };

  private checkPipeline(){
    if(this.speechMode==='gnani'&&this.workerReady&&this.published&&this.pipelineReady&&(this.phase==='WORKER_READY'||this.phase==='RECONNECTING')){
      window.clearTimeout(this.pipelineWatchdog);
      if(this.startupTiming.listeningMs===undefined&&this.started!==undefined){
        this.startupTiming.listeningMs=Math.round(performance.now()-this.started);
        console.info({component:'voice.livekit',event:'startup_timing',sessionId:this.ticket?.sessionId,...this.startupTiming});
      }
      this.status('LISTENING',this.ticket?.mutationEnabled?'Voice commands enabled':'Transcript preview only · Diagram unchanged');
    }
  }

  private handleData(payload:Uint8Array,identity:string|undefined,topic:string|undefined){
    if(this.ended||this.speechMode!=='gnani'||!this.ticket||topic!=='voxraft.transcript.v1'
      ||identity!==this.ticket.agentIdentity||payload.byteLength>8192)return;
    let event:Record<string,unknown>;
    try{event=JSON.parse(new TextDecoder().decode(payload));}catch{return;}
    if(event.version!==1||event.sessionId!==this.ticket.sessionId||event.projectId!==this.projectId
      ||typeof event.sequence!=='number'||!Number.isSafeInteger(event.sequence)
      ||event.sequence<=this.lastSequence)return;
    this.lastSequence=event.sequence;
    if(event.kind==='pipeline_failed'){
      void this.finish('Speech recognition unavailable. Retry the connection.');return;
    }
    if(event.kind==='pipeline_reconnecting'){
      this.pipelineReady=false;
      this.status('RECONNECTING','Reconnecting speech stream…');
      window.clearTimeout(this.pipelineWatchdog);
      this.pipelineWatchdog=window.setTimeout(()=>void this.finish('Speech stream reconnect timed out. Retry the connection.'),15000);
      return;
    }
    if(event.kind==='pipeline_ready'){
      this.pipelineReady=true;
      const timing:NonNullable<StartupTiming['workerPipelineTiming']>={};
      if(typeof event.micSubscribeMs==='number')timing.micSubscribeMs=event.micSubscribeMs;
      if(typeof event.sttInitMs==='number')timing.sttInitMs=event.sttInitMs;
      if(typeof event.firstProviderEventMs==='number')timing.firstProviderEventMs=event.firstProviderEventMs;
      if(Object.keys(timing).length)this.startupTiming.workerPipelineTiming=timing;
      this.checkPipeline();return;
    }
    if(!this.pipelineReady||!this.workerReady||!this.published)return;
    if(event.kind==='user_speaking'){
      this.status('USER_SPEAKING','Speech detected');
    }else if(event.kind==='awaiting_continuation'){
      this.status('AWAITING_CONTINUATION','Waiting for complete instruction');
    }else if(event.kind==='turn_dropped'){
      this.onInterim?.('');this.status('LISTENING',this.ticket.mutationEnabled?'Voice commands enabled':'Transcript preview only · Diagram unchanged');
    }else if(event.kind==='interim'&&typeof event.text==='string'){
      this.onInterim?.(event.text.slice(0,500));this.status('USER_SPEAKING','Interim transcript');
    }else if(event.kind==='final_segment'){
      console.info({component:'voice.segment',atMs:performance.now(),sequence:event.sequence,segmentId:event.segmentId,text:event.text});
      this.status('AWAITING_CONTINUATION','Waiting for complete instruction');
    }else if(event.kind==='turn'&&typeof event.turnId==='string'&&typeof event.text==='string'
      &&Array.isArray(event.segmentIds)&&typeof event.startMs==='number'&&typeof event.endMs==='number'
      &&typeof event.recognitionMs==='number'&&typeof event.reason==='string'){
      if(this.seenTurns.has(event.turnId))return;
      this.seenTurns.add(event.turnId);
      if(this.seenTurns.size>256)this.seenTurns.delete(this.seenTurns.values().next().value!);
      this.status('FINALIZING_TURN');
      this.onTurn?.(event as TurnEvent);
      this.status('COMMAND_TRANSCRIPT_READY');
      this.status('LISTENING',this.ticket.mutationEnabled?'Voice commands enabled':'Transcript preview only · Diagram unchanged');
      this.onInterim?.('');
    }
  }

  private checkSession=async()=>{
    if(this.checking||this.ended||!this.ticket)return;
    this.checking=true;
    try{
      const res=await fetch(this.sessionPath(),{cache:'no-store',signal:AbortSignal.timeout(4500)});
      if(this.ended)return;
      if(res.status>=500)throw new Error();
      const active=res.ok&&(await res.json()).status==='active';
      if(!active)void this.finish('Session ended. Sign in again or retry.');
      this.failures=0;
    }catch{
      if(++this.failures>=3)void this.finish('Unable to verify your session. Retry the connection.');
    }finally{this.checking=false;}
  };

  private sessionPath(){return endpoint+'/'+encodeURIComponent(this.ticket!.sessionId);}

  async start(){
    if(this.started!==undefined||this.ended)return;
    this.started=performance.now();
    this.status('CONNECTING','Transcription off');
    this.timeout=window.setTimeout(()=>void this.finish('Connection timed out. Retry the connection.'),30000);
    let error='Unable to start a room. Retry the connection.';
    try{
      // Load the LiveKit SDK in parallel with session creation to cut startup latency.
      const sdkImportStarted=performance.now();
      const sdkPromise=this.loadSdk().then(mod=>{
        this.startupTiming.sdkImportMs=Math.round(performance.now()-sdkImportStarted);
        return mod;
      });
      sdkPromise.catch(()=>{});
      // Keep creation alive across unmount so its receipt can still be released.
      const res=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({projectId:this.projectId,requestId:crypto.randomUUID()}),signal:AbortSignal.timeout(20000)});
      if(!res.ok){
        if(res.status===429)error='Voice limit reached. Please try again later.';
        if(res.status===409)error='A session is already starting. Please retry shortly.';
        if(res.status===401)error='Sign in again to start a session.';
        throw new Error();
      }
      const ticket:Ticket=await res.json();
      if(ticket.mutationEnabled&&!this.rpc)throw new Error('Mutation handlers unavailable');
      this.ticket=ticket;
      if(this.ended){await this.release();return;}
      this.startupTiming.sessionCreateMs=Math.round(performance.now()-this.started);
      this.event('session_created');
      const remaining=ticket.expiresAt*1000-Date.now();
      if(!Number.isFinite(remaining)||remaining<=0)throw new Error();
      this.deadline=window.setTimeout(()=>void this.finish('Session expired. Start a new session.'),remaining);
      this.poll=window.setInterval(this.checkSession,5000);
      if(typeof document!=='undefined'&&typeof document.addEventListener==='function'){
        this.visibilityListener=()=>{if(document.visibilityState==='visible')void this.checkSession();};
        document.addEventListener('visibilitychange',this.visibilityListener);
      }
      const {Room,RoomEvent,createLocalAudioTrack}=await sdkPromise;
      if(this.ended)return;
      const room=this.room=new Room();
      const reconnecting=()=>{
        if(this.ended||this.phase==='RECONNECTING')return;
        this.pipelineReady=false;
        this.workerReady=false;
        window.clearTimeout(this.pipelineWatchdog);
        this.status('RECONNECTING','Transcription off');
        window.clearTimeout(this.timeout);
        this.timeout=window.setTimeout(()=>void this.finish('Reconnect timed out. Retry the connection.'),20000);
      };
      room.on(RoomEvent.ParticipantConnected,this.checkWorker);
      room.on(RoomEvent.ParticipantAttributesChanged,this.checkWorker);
      room.on(RoomEvent.DataReceived,(payload,participant,_kind,topic)=>
        this.handleData(payload,participant?.identity,topic));
      room.on(RoomEvent.ParticipantDisconnected,peer=>{
        if(peer.identity===ticket.agentIdentity&&this.phase!=='RECONNECTING')void this.finish('Worker disconnected. Retry the connection.');
      });
      room.on(RoomEvent.SignalReconnecting,reconnecting);
      room.on(RoomEvent.Reconnecting,reconnecting);
      room.on(RoomEvent.Reconnected,()=>{
        if(this.ended)return;
        this.pipelineReady=false;
        this.workerReady=false;
        this.status('CONNECTED','Waiting for worker');
        window.clearTimeout(this.pipelineWatchdog);
        if(this.speechMode==='gnani'){
          this.pipelineWatchdog=window.setTimeout(()=>void this.finish('Speech stream reconnect timed out. Retry the connection.'),15000);
        }
        void this.checkSession();
        this.checkWorker();
      });
      room.on(RoomEvent.Disconnected,()=>void this.finish('Room disconnected. Retry the connection.'));
      const connectStarted=performance.now();
      await room.connect(ticket.url,ticket.token,{autoSubscribe:false});
      this.startupTiming.roomConnectMs=Math.round(performance.now()-connectStarted);
      if(this.ended){await room.disconnect();return;}
      if(room.name!==ticket.room||room.localParticipant.identity!==ticket.identity)throw new Error();
      this.registerRpc(room);
      this.status('CONNECTED','Waiting for microphone');
      error='Microphone unavailable. Check permissions and retry.';
      const micStarted=performance.now();
      const mic=await createLocalAudioTrack();
      this.startupTiming.micCreateMs=Math.round(performance.now()-micStarted);
      if(this.ended){mic.stop();return;}
      this.mic=mic;
      mic.mediaStreamTrack.addEventListener('ended',()=>void this.finish('Microphone disconnected. Check your device and retry.'),{once:true});
      mic.mediaStreamTrack.addEventListener('mute',()=>{
        if(this.ended||!this.published)return;
        this.muted=true;
        this.published=false;
        this.status(this.workerReady?'WORKER_READY':'CONNECTED','Microphone muted');
      });
      mic.mediaStreamTrack.addEventListener('unmute',()=>{
        if(this.ended||!this.muted)return;
        this.muted=false;
        this.published=true;
        this.status(this.workerReady?'WORKER_READY':'CONNECTED',this.pipelineReady?'Microphone resumed':'Waiting for transcription…');
        this.checkWorker();
      });
      const publishStarted=performance.now();
      await room.localParticipant.publishTrack(mic);
      this.startupTiming.micPublishMs=Math.round(performance.now()-publishStarted);
      if(this.ended)return;
      this.published=true;
      this.event('microphone_published');
      this.checkWorker();
    }catch{
      await this.finish(error);
    }
  }

  private async release(){
    try{
      const result=await fetch(this.sessionPath(),{method:'DELETE',keepalive:true,signal:AbortSignal.timeout(5000)});
      this.event(result.ok?'cleanup_requested':'cleanup_pending');
    }catch{this.event('cleanup_pending');}
  }

  stop(){return this.finish();}

  private async finish(error?:string){
    if(this.ended)return;
    this.ended=true;
    window.clearTimeout(this.timeout);
    window.clearTimeout(this.deadline);
    window.clearTimeout(this.pipelineWatchdog);
    window.clearInterval(this.poll);
    if(this.visibilityListener&&typeof document!=='undefined'&&typeof document.removeEventListener==='function'){
      document.removeEventListener('visibilitychange',this.visibilityListener);
      this.visibilityListener=undefined;
    }
    this.status('DISCONNECTING');
    if(this.rpcRegistered){
      this.room?.unregisterRpcMethod('vx.scene.snapshot.v1');
      this.room?.unregisterRpcMethod('vx.command.submit.v1');
      this.rpcRegistered=false;
    }
    this.snapshotCache.clear();
    this.snapshotInFlight.clear();
    this.mic?.stop();
    const results=await Promise.allSettled([this.room?.disconnect(),this.ticket&&this.release()]);
    if(results[0].status==='rejected')error='Room cleanup interrupted. Retry the connection.';
    this.status(error?'FAILED':'DISCONNECTED',error);
  }
}
