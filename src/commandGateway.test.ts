import {describe,expect,it,vi} from 'vitest';
import {CommandGateway,type CommandGatewayOptions,type CommandRequest} from './commandGateway';

const base:CommandRequest={version:1,commandId:'typed:a',source:'typed',projectId:'p',
  expectedRevision:0,contextEpoch:0,transcript:'Add Redis',selection:{nodeId:null,nodeIds:[],edgeId:null}};
function fixture(overrides:Partial<CommandGatewayOptions>={}){
  let revision=0,epoch=0,active=true,calls=0;
  const data=new Map<string,string>();
  const storage={getItem:(key:string)=>data.get(key)??null,setItem:(key:string,value:string)=>{data.set(key,value);}};
  const options:CommandGatewayOptions={snapshot:()=>({revision,contextEpoch:epoch}),
    isRequestActive:request=>active&&request.projectId==='p',storage,
    execute:async(_request,context)=>{calls++;context.commit(()=>++revision);return {outcome:'applied'};},...overrides};
  const gateway=new CommandGateway(options);
  return {gateway,options,data,storage,get calls(){return calls;},get revision(){return revision;},
    setRevision:(value:number)=>{revision=value;},setEpoch:(value:number)=>{epoch=value;},setActive:(value:boolean)=>{active=value;}};
}

describe('command gateway',()=>{
  it('shares concurrent same-ID work and returns a receipt for lost acknowledgements',async()=>{
    let release!:()=>void;
    const gate=new Promise<void>(resolve=>{release=resolve;});
    const f=fixture({execute:async(_request,context)=>{await gate;context.commit(()=>{f.setRevision(1);return 1;});return {outcome:'applied'};}});
    const first=f.gateway.submit(base),second=f.gateway.submit({...base});
    expect(first).toBe(second);
    release();
    const receipt=await first;
    expect(receipt.outcome).toBe('applied');
    expect(receipt.committedRevision).toBe(1);
    expect((await f.gateway.submit(base))).toEqual({...receipt,replayed:true});
  });

  it('rejects conflicting payloads under a command ID',async()=>{
    const f=fixture();
    await f.gateway.submit(base);
    const receipt=await f.gateway.submit({...base,transcript:'Add Kafka'});
    expect(receipt).toMatchObject({outcome:'rejected',reason:'command_id_conflict'});
    expect(f.revision).toBe(1);
  });

  it('serializes typed and voice commands and rejects an old revision',async()=>{
    const f=fixture();
    const voice:CommandRequest={...base,commandId:'voice:b',source:'livekit',sessionId:'s',turnId:'b',sequence:1};
    const [typed,spoken]=await Promise.all([f.gateway.submit(base),f.gateway.submit(voice)]);
    expect(typed.outcome).toBe('applied');
    expect(spoken.outcome).toBe('stale_revision');
    expect(f.revision).toBe(1);
  });

  it('rejects manual scene and selection changes during planning',async()=>{
    let release!:()=>void;const gate=new Promise<void>(resolve=>{release=resolve;});
    const f=fixture({execute:async(_request,context)=>{await gate;context.commit(()=>2);return {outcome:'applied'};}});
    const pending=f.gateway.submit(base);
    await Promise.resolve();f.setRevision(1);release();
    expect((await pending).outcome).toBe('stale_revision');
    const next={...base,commandId:'typed:selection',expectedRevision:1};
    let release2!:()=>void;const gate2=new Promise<void>(resolve=>{release2=resolve;});
    const g=fixture({execute:async(_request,context)=>{await gate2;context.commit(()=>2);return {outcome:'applied'};}});
    g.setRevision(1);
    const pending2=g.gateway.submit(next);
    await Promise.resolve();g.setEpoch(1);release2();
    expect((await pending2).outcome).toBe('stale_revision');
  });

  it('cancels before commit and preserves a completed commit after cancellation',async()=>{
    let release!:()=>void;const gate=new Promise<void>(resolve=>{release=resolve;});
    const f=fixture({execute:async(_request,context)=>{await gate;context.commit(()=>1);return {outcome:'applied'};}});
    const pending=f.gateway.submit(base);await Promise.resolve();f.gateway.cancel(base.commandId);release();
    expect((await pending).outcome).toBe('cancelled');
    const other={...base,commandId:'typed:after'};
    const g=fixture({execute:async(_request,context)=>{context.commit(()=>{g.setRevision(1);return 1;});g.gateway.cancel(other.commandId);return {outcome:'applied'};}});
    expect((await g.gateway.submit(other)).outcome).toBe('applied');
  });

  it('fails closed after reload and after receipt expiry',async()=>{
    let now=0;
    const f=fixture({now:()=>now,receiptTtlMs:10,journalTtlMs:100});
    const request={...base,commandId:'voice:reload',source:'livekit' as const,sessionId:'s',turnId:'reload',sequence:1};
    await f.gateway.submit(request);
    const reloaded=new CommandGateway({...f.options,storage:f.storage});
    expect((await reloaded.submit(request)).outcome).toBe('outcome_unknown');
    now=11;
    expect((await f.gateway.submit(request)).outcome).toBe('outcome_unknown');
    now=101;
    expect((await f.gateway.submit(request)).outcome).toBe('stale_revision');
  });

  it('rejects inactive sessions and unavailable journal without execution',async()=>{
    const f=fixture();f.setActive(false);
    expect((await f.gateway.submit(base)).outcome).toBe('rejected');
    expect(f.calls).toBe(0);
    const bad=fixture({storage:{getItem:()=>null,setItem:()=>{throw new Error('quota');}}});
    expect((await bad.gateway.submit({...base,commandId:'voice:storage',source:'livekit',sessionId:'s',turnId:'storage',sequence:1})).reason).toBe('receipt_journal_unavailable');
  });

  it('keeps intentional identical utterances separate when turn IDs differ',async()=>{
    const f=fixture();
    const one={...base,commandId:'voice:first',source:'livekit' as const,sessionId:'s',turnId:'first',sequence:1};
    const two={...one,commandId:'voice:second',turnId:'second',sequence:2,expectedRevision:1};
    expect((await f.gateway.submit(one)).outcome).toBe('applied');
    expect((await f.gateway.submit(two)).outcome).toBe('applied');
    expect(f.revision).toBe(2);
  });

  it('tracks persistence separately from scene commit',async()=>{
    const f=fixture();const receipt=await f.gateway.submit(base);
    expect(receipt.persistence).toBe('pending');
    f.gateway.markPersistence(base.commandId,'saved');
    expect((await f.gateway.submit(base)).persistence).toBe('saved');
    vi.restoreAllMocks();
  });

  it('preserves structured failed execution reasons without leaking generic ApiError',async()=>{
    const f=fixture({
      execute:async()=>({outcome:'failed',reason:'planner_unavailable: Corrections require a configured AI planner.'})
    });
    const receipt=await f.gateway.submit(base);
    expect(receipt).toMatchObject({
      outcome:'failed',
      persistence:'not_required',
      reason:'planner_unavailable: Corrections require a configured AI planner.'
    });
  });

  it('reports separate local queue and execution times for an offline sample',async()=>{
    const f=fixture();const timings:{queueMs:number;executionMs:number;totalMs:number}[]=[];
    for(let i=0;i<100;i++){
      const receipt=await f.gateway.submit({...base,commandId:`typed:bench:${i}`,expectedRevision:i});
      expect(receipt.outcome).toBe('applied');
      timings.push(receipt.timing!);
    }
    const percentile=(values:number[],fraction:number)=>{
      const ordered=[...values].sort((a,b)=>a-b);
      return ordered[Math.ceil(ordered.length*fraction)-1];
    };
    const metric=(key:'queueMs'|'executionMs'|'totalMs')=>({p50:percentile(timings.map(row=>row[key]),.5),
      p95:percentile(timings.map(row=>row[key]),.95)});
    console.info('M3_GATEWAY_OFFLINE',JSON.stringify({n:timings.length,queue:metric('queueMs'),execution:metric('executionMs'),total:metric('totalMs')}));
  });
});
