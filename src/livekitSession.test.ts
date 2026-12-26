import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest';
import {LiveKitSession,type RoomStatus} from './livekitSession';
import type {VoiceRpcHandlers} from './voiceRpc';

const sdk=vi.hoisted(()=>({track:vi.fn(),create:vi.fn()}));
const mockSdk=vi.hoisted(()=>({
  Room:class {constructor(){return sdk.create();}},
  RoomEvent:{ParticipantConnected:'participant',ParticipantAttributesChanged:'attributes',
    ParticipantDisconnected:'left',Reconnecting:'retry',SignalReconnecting:'signal',
    Reconnected:'resumed',Disconnected:'closed',DataReceived:'data'},
  createLocalAudioTrack:sdk.track
}));
vi.mock('livekit-client',()=>mockSdk);

const ticket={sessionId:'s',identity:'browser',agentIdentity:'agent',room:'room',
  url:'wss://cloud.invalid',token:'test-ticket',expiresAt:Math.floor(Date.now()/1000)+180};
function fixture(speechMode:'connection'|'gnani'='connection',onTurn?:(turn:any)=>void,rpc?:VoiceRpcHandlers){
  const peer={identity:'agent',isAgent:true,attributes:{'voxraft.ready':'s'}};
  const mic={stop:vi.fn(),mediaStreamTrack:new EventTarget()};
  const listeners=new Map<string,(...args:any[])=>void>();
  const emit=(event:string)=>listeners.get(event)?.(peer);
  const emitData=(value:unknown,source=peer.identity,topic='voxraft.transcript.v1')=>
    listeners.get('data')?.(new TextEncoder().encode(JSON.stringify(value)),{identity:source},undefined,topic);
  const room={
    name:'room',localParticipant:{identity:'browser',publishTrack:vi.fn()},
    remoteParticipants:new Map<string,typeof peer>(),
    registerRpcMethod:vi.fn(),unregisterRpcMethod:vi.fn(),
    on:(name:string,handler:()=>void)=>listeners.set(name,handler),
    connect:vi.fn().mockResolvedValue(undefined),
    disconnect:vi.fn(async()=>emit('closed'))
  };
  sdk.create.mockReturnValue(room);
  sdk.track.mockResolvedValue(mic);
  const states:RoomStatus[]=[];
  const session=new LiveKitSession('p',state=>states.push(state),speechMode,onTurn,undefined,rpc,
    async()=>mockSdk as unknown as typeof import('livekit-client'));
  const phase=()=>states.at(-1)?.phase;
  return {session,room,peer,mic,states,phase,emit,emitData};
}

const request=vi.fn();
const ok=(value:unknown)=>({ok:true,json:async()=>value});
const deleted=()=>request.mock.calls.filter(([,init])=>init.method==='DELETE');

beforeEach(()=>{
  vi.useFakeTimers();
  vi.stubGlobal('window',globalThis);
  vi.spyOn(console,'info').mockImplementation(()=>{});
  request.mockResolvedValue(ok(ticket));
  vi.stubGlobal('fetch',request);
});
afterEach(()=>{
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('connection-only voice transport',()=>{
  it('registers scoped mutation RPC only with an opted-in ticket and rejects other callers',async()=>{
    const sid='11111111-1111-4111-8111-111111111111',turnId='22222222-2222-4222-8222-222222222222';
    const handlers:VoiceRpcHandlers={isCurrentProject:()=>true,
      snapshot:vi.fn(async request=>({version:1 as const,commandId:request.commandId,turnId,sessionId:sid,projectId:'p',sequence:request.sequence,sceneRevision:4,contextEpoch:2,selection:{nodeId:null,nodeIds:[],edgeId:null}})),
      execute:vi.fn(async request=>({version:1 as const,commandId:request.commandId,turnId,sessionId:sid,projectId:'p',sequence:request.sequence,outcome:'no_change' as const,committedRevision:4,persistence:'not_required' as const,replayed:false}))};
    request.mockImplementation(async(_path,init)=>init?.method==='DELETE'?ok({status:'ended'}):init?.method==='POST'?ok({...ticket,sessionId:sid,mutationEnabled:true}):ok({status:'active'}));
    const {session,room}=fixture('gnani',undefined,handlers);
    await session.start();
    expect(room.registerRpcMethod).toHaveBeenCalledTimes(2);
    const registered=Object.fromEntries(room.registerRpcMethod.mock.calls);
    const base={version:1,commandId:`voice:${turnId}`,source:'livekit',turnId,sessionId:sid,projectId:'p',sequence:1,transcript:'Add Redis'};
    await expect(registered['vx.scene.snapshot.v1']({callerIdentity:'intruder',payload:JSON.stringify(base)})).rejects.toThrow();
    expect(handlers.snapshot).not.toHaveBeenCalled();
    const snapshot=JSON.parse(await registered['vx.scene.snapshot.v1']({callerIdentity:'agent',payload:JSON.stringify(base)}));
    expect(snapshot.sceneRevision).toBe(4);
    expect(JSON.parse(await registered['vx.scene.snapshot.v1']({callerIdentity:'agent',payload:JSON.stringify(base)}))).toEqual(snapshot);
    expect(handlers.snapshot).toHaveBeenCalledTimes(1);
    await expect(registered['vx.scene.snapshot.v1']({callerIdentity:'agent',payload:JSON.stringify({...base,transcript:'Add Kafka'})})).rejects.toThrow();
    const receipt=JSON.parse(await registered['vx.command.submit.v1']({callerIdentity:'agent',payload:JSON.stringify({...base,expectedRevision:4,contextEpoch:2,selection:snapshot.selection})}));
    expect(receipt.outcome).toBe('no_change');
    await session.stop();
    expect(room.unregisterRpcMethod).toHaveBeenCalledTimes(2);
  });
  it('accepts scoped speech events only after worker, microphone and pipeline readiness',async()=>{
    const turns:any[]=[];
    const {session,room,peer,emitData,phase,emit}=fixture('gnani',turn=>turns.push(turn));
    await session.start();
    const base={version:1,sessionId:'s',projectId:'p'};
    emitData({...base,sequence:1,kind:'pipeline_ready'});
    expect(turns).toHaveLength(0);
    room.remoteParticipants.set('agent',peer);
    emit('attributes');
    expect(phase()).toBe('LISTENING');
    const turn={...base,sequence:2,kind:'turn',turnId:'t1',text:'Add Redis',segmentIds:['a'],startMs:1,endMs:2,recognitionMs:3,reason:'silence'};
    emitData(turn,'wrong');emitData({...turn,projectId:'other'});
    expect(turns).toHaveLength(0);
    emitData(turn);
    expect(turns).toHaveLength(1);
    emitData({...turn,sequence:3});
    expect(turns).toHaveLength(1);
    await session.stop();
  });
  it('waits for fresh provider readiness after a room reconnect',async()=>{
    const {session,room,peer,emitData,emit,phase}=fixture('gnani');
    await session.start();
    room.remoteParticipants.set('agent',peer);
    emit('attributes');
    emitData({version:1,sessionId:'s',projectId:'p',sequence:1,kind:'pipeline_ready'});
    expect(phase()).toBe('LISTENING');
    emit('retry');
    expect(phase()).toBe('RECONNECTING');
    emit('resumed');
    expect(phase()).toBe('WORKER_READY');
    emitData({version:1,sessionId:'s',projectId:'p',sequence:2,kind:'pipeline_ready'});
    expect(phase()).toBe('LISTENING');
    await session.stop();
  });
  it('leaves Listening while the microphone track is muted',async()=>{
    const {session,room,peer,mic,emitData,emit,phase}=fixture('gnani');
    await session.start();
    room.remoteParticipants.set('agent',peer);
    emit('attributes');
    emitData({version:1,sessionId:'s',projectId:'p',sequence:1,kind:'pipeline_ready'});
    expect(phase()).toBe('LISTENING');
    mic.mediaStreamTrack.dispatchEvent(new Event('mute'));
    expect(phase()).toBe('WORKER_READY');
    mic.mediaStreamTrack.dispatchEvent(new Event('unmute'));
    expect(phase()).toBe('LISTENING');
    await session.stop();
  });
  it('requires the matching agent, session attribute and microphone before ready',async()=>{
    const {session,room,peer,emit,phase,states}=fixture();
    await Promise.all([session.start(),session.start()]);
    expect(request).toHaveBeenCalledTimes(1);
    expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({projectId:'p',requestId:expect.any(String)});
    expect(phase()).toBe('CONNECTED');
    room.remoteParticipants.set('agent',{...peer,isAgent:false});
    emit('participant');
    expect(phase()).toBe('CONNECTED');
    room.remoteParticipants.set('agent',{...peer,attributes:{'voxraft.ready':'other'}});
    emit('attributes');
    expect(phase()).toBe('CONNECTED');
    room.remoteParticipants.set('agent',peer);
    emit('attributes');
    expect(phase()).toBe('WORKER_READY');
    emit('signal');
    emit('retry');
    expect(phase()).toBe('RECONNECTING');
    request.mockResolvedValue(ok({status:'active'}));
    emit('resumed');
    expect(phase()).toBe('WORKER_READY');
    expect(room.localParticipant.publishTrack).toHaveBeenCalledTimes(1);
    expect(states.map(s=>s.phase)).not.toContain('LISTENING');
    await session.stop();
    expect(JSON.stringify(vi.mocked(console.info).mock.calls)).not.toContain(ticket.token);
  });

  it('releases the late server receipt after project switch',async()=>{
    const {session,room}=fixture();
    await Promise.all([session.start(),session.stop()]);
    expect(room.connect).not.toHaveBeenCalled();
    expect(deleted()).toHaveLength(1);
  });

  it('stops a late microphone grant after unmount',async()=>{
    const {session,room,mic}=fixture();
    sdk.track.mockImplementationOnce(()=>{
      void session.stop();
      return Promise.resolve(mic);
    });
    await session.start();
    expect(mic.stop).toHaveBeenCalledOnce();
    expect(room.localParticipant.publishTrack).not.toHaveBeenCalled();
    expect(deleted()).toHaveLength(1);
  });

  it.each(['connect','identity','mic','publish','expiry'])('cleans up failure at %s',async(stage)=>{
    const {session,room,phase,mic}=fixture();
    if(stage==='connect')room.connect.mockRejectedValue(new Error(ticket.token));
    if(stage==='identity')room.localParticipant.identity='unexpected';
    if(stage==='mic')sdk.track.mockRejectedValueOnce(new Error('denied'));
    if(stage==='publish')room.localParticipant.publishTrack.mockRejectedValue(new Error());
    if(stage==='expiry')request.mockResolvedValueOnce(ok({...ticket,expiresAt:1}));
    await session.start();
    expect(phase()).toBe('FAILED');
    expect(deleted()).toHaveLength(1);
    expect(mic.stop).toHaveBeenCalledTimes(stage==='publish'?1:0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each(['left','closed','logout','deadline'])('terminates on %s',async(reason)=>{
    const {session,phase,emit,mic}=fixture();
    await session.start();
    request.mockResolvedValue(reason==='logout'?{status:401,ok:false}:ok({status:'active'}));
    emit(reason);
    await vi.advanceTimersByTimeAsync(reason==='deadline'?30000:5000);
    expect(phase()).toBe('FAILED');
    expect(mic.stop).toHaveBeenCalledOnce();
    expect(deleted()).toHaveLength(1);
  });

  it('releases the room, timers and mic across 50 repeated join and leave cycles',async()=>{
    for(let i=0;i<50;i++){
      const {session,mic,room,phase}=fixture();
      await session.start();
      await Promise.all([session.stop(),session.stop()]);
      expect(mic.stop).toHaveBeenCalledOnce();
      expect(room.disconnect).toHaveBeenCalledOnce();
      expect(phase()).toBe('DISCONNECTED');
      expect(vi.getTimerCount()).toBe(0);
    }
    expect(deleted()).toHaveLength(50);
  });
});
