/** Browser-owned command serialization and in-tab idempotency. Scene commits stay in App. */
export type CommandSource = 'typed'|'legacy'|'livekit';
export type CommandOutcome = 'applied'|'no_change'|'clarification_required'|'stale_revision'|'rejected'|'failed'|'cancelled'|'outcome_unknown';
export type PersistenceState = 'pending'|'saved'|'failed'|'not_required';
export type CommandSelection = {nodeId:string|null;nodeIds:string[];edgeId:string|null};
export type CommandRequest = {
  version:1;commandId:string;source:CommandSource;projectId:string;
  sessionId?:string;turnId?:string;sequence?:number;expectedRevision:number;contextEpoch:number;
  transcript:string;selection:CommandSelection;
};
export type ExecutionReceipt = {
  version:1;commandId:string;turnId?:string;projectId:string;outcome:CommandOutcome;
  committedRevision:number;persistence:PersistenceState;replayed:boolean;reason?:string;
  timing?:{queueMs:number;executionMs:number;totalMs:number};
};
export type ExecutionResult = {outcome:'applied'|'no_change'|'clarification_required'|'rejected'|'failed';persistence?:PersistenceState;reason?:string};
export type CommandExecutionContext = {
  signal:AbortSignal;
  assertCurrent:()=>void;
  /** Validate revision/context and commit synchronously. Return the new revision. */
  commit:(mutate:()=>number)=>number;
};
type StorageLike = Pick<Storage,'getItem'|'setItem'>;
type JournalEntry = {commandId:string;fingerprint:string;at:number};
export type CommandGatewayOptions = {
  snapshot:()=>{revision:number;contextEpoch:number};
  isRequestActive:(request:CommandRequest)=>boolean;
  execute:(request:CommandRequest,context:CommandExecutionContext)=>Promise<ExecutionResult>;
  storage?:StorageLike|null;storageKey?:string;now?:()=>number;
  maxReceipts?:number;receiptTtlMs?:number;maxJournal?:number;journalTtlMs?:number;
  maxQueueDepth?:number;
  onStateChange?:(state:{active:boolean;queued:number})=>void;
};

const validOutcomes=new Set<ExecutionResult['outcome']>(['applied','no_change','clarification_required','rejected','failed']);
function stable(value:unknown):string {
  if(Array.isArray(value))return '['+value.map(stable).join(',')+']';
  if(value&&typeof value==='object')return '{'+Object.entries(value).sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>JSON.stringify(k)+':'+stable(v)).join(',')+'}';
  return JSON.stringify(value);
}
function valid(request:CommandRequest):boolean {
  const selection=request?.selection;
  return request?.version===1&&['typed','legacy','livekit'].includes(request.source)
    &&typeof request.commandId==='string'&&request.commandId.length>0&&request.commandId.length<=128
    &&typeof request.projectId==='string'&&request.projectId.length>0&&request.projectId.length<=128
    &&Number.isSafeInteger(request.expectedRevision)&&request.expectedRevision>=0
    &&Number.isSafeInteger(request.contextEpoch)&&request.contextEpoch>=0
    &&typeof request.transcript==='string'&&request.transcript.trim().length>0&&request.transcript.length<=4000
    &&selection&&typeof selection==='object'
    &&(selection.nodeId===null||typeof selection.nodeId==='string')
    &&(selection.edgeId===null||typeof selection.edgeId==='string')
    &&Array.isArray(selection.nodeIds)&&selection.nodeIds.length<=100&&selection.nodeIds.every(id=>typeof id==='string')
    &&(request.source!=='livekit'||typeof request.sessionId==='string'&&!!request.sessionId
      &&typeof request.turnId==='string'&&!!request.turnId
      &&Number.isSafeInteger(request.sequence)&&request.sequence!>=0);
}

export class CommandGateway {
  private readonly snapshot:CommandGatewayOptions['snapshot'];
  private readonly active:CommandGatewayOptions['isRequestActive'];
  private readonly execute:CommandGatewayOptions['execute'];
  private readonly storage:StorageLike|null;
  private readonly storageKey:string;
  private readonly now:()=>number;
  private readonly maxReceipts:number;
  private readonly receiptTtlMs:number;
  private readonly maxJournal:number;
  private readonly journalTtlMs:number;
  private readonly maxQueueDepth:number;
  private readonly onStateChange?:(state:{active:boolean;queued:number})=>void;
  private journal:JournalEntry[]=[];
  private journalHealthy=true;
  private readonly receipts=new Map<string,{fingerprint:string;receipt:ExecutionReceipt;at:number}>();
  private readonly persistenceUpdates=new Map<string,'saved'|'failed'>();
  private readonly inflight=new Map<string,{fingerprint:string;sessionId?:string;promise:Promise<ExecutionReceipt>;controller:AbortController}>();
  private tail:Promise<unknown>=Promise.resolve();
  private closed=false;

  constructor(options:CommandGatewayOptions){
    this.snapshot=options.snapshot;this.active=options.isRequestActive;this.execute=options.execute;
    this.storage=options.storage===undefined?(typeof localStorage==='undefined'?null:localStorage):options.storage;
    this.storageKey=options.storageKey||'voxraft.command-journal.v1';this.now=options.now||Date.now;
    this.maxReceipts=options.maxReceipts??256;this.receiptTtlMs=options.receiptTtlMs??300_000;
    this.maxJournal=options.maxJournal??256;this.journalTtlMs=options.journalTtlMs??86_400_000;
    this.maxQueueDepth=options.maxQueueDepth??8;
    this.onStateChange=options.onStateChange;
    try{
      if(this.storage){const raw=this.storage.getItem(this.storageKey);
        if(raw){const parsed:unknown=JSON.parse(raw);
          if(!Array.isArray(parsed)||!parsed.every(entry=>entry&&typeof entry.commandId==='string'
            &&typeof entry.fingerprint==='string'&&typeof entry.at==='number'))throw new Error('invalid journal');
          this.journal=parsed as JournalEntry[];}}
    }catch{this.journalHealthy=false;}
  }

  private receipt(request:CommandRequest,outcome:CommandOutcome,reason?:string,revision=this.snapshot().revision):ExecutionReceipt{
    return {version:1,commandId:request.commandId,turnId:request.turnId,projectId:request.projectId,
      outcome,committedRevision:revision,persistence:outcome==='applied'?'pending':'not_required',replayed:false,reason};
  }
  private prune(){
    const now=this.now();
    for(const [id,entry] of this.receipts)if(now-entry.at>this.receiptTtlMs)this.receipts.delete(id);
    this.journal=this.journal.filter(entry=>now-entry.at<=this.journalTtlMs);
  }
  private remember(request:CommandRequest,fingerprint:string):boolean{
    if(request.source!=='livekit')return true;
    if(!this.storage||!this.journalHealthy)return false;
    this.prune();
    if(this.journal.length>=this.maxJournal)return false;
    const next=[...this.journal,{commandId:request.commandId,fingerprint,at:this.now()}];
    try{this.storage.setItem(this.storageKey,JSON.stringify(next));this.journal=next;return true;}
    catch{this.journalHealthy=false;return false;}
  }
  submit(request:CommandRequest):Promise<ExecutionReceipt>{
    if(!valid(request))return Promise.resolve(this.receipt(request,'rejected','invalid_request'));
    if(this.closed||!this.active(request))return Promise.resolve(this.receipt(request,'rejected','inactive_session_or_project'));
    this.prune();
    const fingerprint=stable(request);
    const running=this.inflight.get(request.commandId);
    if(running)return running.fingerprint===fingerprint?running.promise:Promise.resolve(this.receipt(request,'rejected','command_id_conflict'));
    const cached=this.receipts.get(request.commandId);
    if(cached)return Promise.resolve(cached.fingerprint===fingerprint?{...cached.receipt,replayed:true}:this.receipt(request,'rejected','command_id_conflict'));
    const prior=this.journal.find(entry=>entry.commandId===request.commandId);
    if(prior)return Promise.resolve(prior.fingerprint===fingerprint?this.receipt(request,'outcome_unknown','reconcile_after_reload'):
      this.receipt(request,'rejected','command_id_conflict'));
    if(this.inflight.size>=this.maxQueueDepth)
      return Promise.resolve(this.receipt(request,'rejected','queue_busy: Too many commands are queued. Wait a moment and try again.'));
    if(!this.remember(request,fingerprint))return Promise.resolve(this.receipt(request,'rejected','receipt_journal_unavailable'));
    const controller=new AbortController();
    const queuedAt=performance.now();
    const promise=this.tail.then(()=>this.perform(request,controller,queuedAt));
    this.tail=promise.catch(()=>{});
    this.inflight.set(request.commandId,{fingerprint,sessionId:request.sessionId,promise,controller});
    this.emitState();
    void promise.then(receipt=>{
      this.inflight.delete(request.commandId);
      const persistence=this.persistenceUpdates.get(request.commandId);
      if(persistence&&receipt.outcome==='applied')receipt={...receipt,persistence};
      this.persistenceUpdates.delete(request.commandId);
      this.receipts.set(request.commandId,{fingerprint,receipt,at:this.now()});
      while(this.receipts.size>this.maxReceipts)this.receipts.delete(this.receipts.keys().next().value!);
      this.emitState();
    });
    return promise;
  }
  private emitState(){
    const count=this.inflight.size;
    this.onStateChange?.({active:count>0,queued:count});
  }
  getQueueDepth(){return this.inflight.size;}
  cancelBySession(sessionId:string):number{
    let cancelled=0;
    for(const item of this.inflight.values()){
      if(item.sessionId===sessionId){item.controller.abort();cancelled++;}
    }
    return cancelled;
  }
  private async perform(request:CommandRequest,controller:AbortController,queuedAt:number):Promise<ExecutionReceipt>{
    const started=performance.now();
    const receipt=await this.performCore(request,controller);
    const finished=performance.now();
    return {...receipt,timing:{queueMs:started-queuedAt,executionMs:finished-started,totalMs:finished-queuedAt}};
  }
  private async performCore(request:CommandRequest,controller:AbortController):Promise<ExecutionReceipt>{
    let committedRevision:number|null=null;
    const assertCurrent=()=>{
      if(this.closed||controller.signal.aborted)throw new DOMException('Command cancelled','AbortError');
      if(!this.active(request))throw new DOMException('Session or project inactive','AbortError');
      const current=this.snapshot();
      if(current.revision!==request.expectedRevision||current.contextEpoch!==request.contextEpoch)
        throw new Error('stale_revision');
    };
    const context:CommandExecutionContext={signal:controller.signal,assertCurrent,
      commit:mutate=>{assertCurrent();const next=mutate();
        if(!Number.isSafeInteger(next)||next<=request.expectedRevision)throw new Error('invalid_commit_revision');
        committedRevision=next;return next;}};
    try{
      assertCurrent();
      const result=await this.execute(request,context);
      if(!validOutcomes.has(result.outcome))throw new Error('invalid_execution_outcome');
      if(committedRevision!==null){
        if(result.outcome!=='applied')throw new Error('commit_outcome_mismatch');
        return {...this.receipt(request,'applied',result.reason,committedRevision),persistence:result.persistence||'pending'};
      }
      if(result.outcome==='applied')throw new Error('applied_without_commit');
      assertCurrent();
      return {...this.receipt(request,result.outcome,result.reason),persistence:result.persistence||'not_required'};
    }catch(error){
      if(committedRevision!==null)return this.receipt(request,'outcome_unknown','commit_completed_but_receipt_uncertain',committedRevision);
      if(error instanceof Error&&error.message==='stale_revision')return this.receipt(request,'stale_revision');
      if(controller.signal.aborted||this.closed||error instanceof DOMException&&error.name==='AbortError')
        return this.receipt(request,'cancelled');
      return this.receipt(request,'failed',error instanceof Error?error.name:'unknown_error');
    }
  }
  cancel(commandId:string){this.inflight.get(commandId)?.controller.abort();}
  close(){this.closed=true;for(const item of this.inflight.values())item.controller.abort();}
  markPersistence(commandId:string,state:'saved'|'failed'){
    const entry=this.receipts.get(commandId);
    if(entry&&entry.receipt.outcome==='applied')entry.receipt={...entry.receipt,persistence:state};
    else if(this.inflight.has(commandId))this.persistenceUpdates.set(commandId,state);
  }
}
