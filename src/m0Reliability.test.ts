// M0 reliability characterization tests.
// Each test pins CURRENT behavior that the LiveKit migration depends on (see docs/livekit/reliability-audit.md).
// Tests marked "gap" assert today's behavior so a later milestone cannot change it by accident;
// when a milestone intentionally fixes the gap, update the test and the audit entry together.
import {describe,expect,it} from 'vitest';
import {UtteranceQueue} from './voiceLogic';
import {emptyScene,execute,replaceLastEdit,syncCanvas,type CanvasElement,type Scene} from './scene';

const settle=()=>new Promise(resolve=>setTimeout(resolve,5));
const twoNodes=():Scene=>execute(emptyScene(),[{type:'ADD_NODE',label:'Frontend',id:'frontend'},{type:'ADD_NODE',label:'API Gateway',id:'api'}]);

describe('M0 transcript deduplication (voiceLogic.UtteranceQueue)',()=>{
  it('drops a replayed segment ID for the whole session, so a relay replay after reconnect cannot run twice',async()=>{
    const done:string[]=[];
    const queue=new UtteranceQueue(async text=>{done.push(text);},()=>{},()=>{});
    expect(queue.push({id:'s-1-seg1',text:'Add Redis'})).toBe(true);
    await settle();
    for(let index=0;index<500;index++)queue.push({id:`other-${index}`,text:`Add node ${index}`});
    expect(queue.push({id:'s-1-seg1',text:'Add Redis'})).toBe(false);
    await settle();
    expect(done.filter(text=>text==='Add Redis')).toHaveLength(1);
  });
  it('lets the segment ID win over the text window: same ID with different text is dropped',async()=>{
    const done:string[]=[];
    const queue=new UtteranceQueue(async text=>{done.push(text);},()=>{},()=>{});
    expect(queue.push({id:'a',text:'Add Redis'})).toBe(true);
    expect(queue.push({id:'a',text:'Add Kafka'})).toBe(false);
    await settle();
    expect(done).toEqual(['Add Redis']);
  });
  it('gap: an ID-less identical transcript is dropped inside 2 s and accepted after it, so a new spoken repeat inside 2 s is lost',async()=>{
    let now=10_000;
    const done:string[]=[];
    const queue=new UtteranceQueue(async text=>{done.push(text);},()=>{},()=>{},()=>now);
    expect(queue.push({id:'',text:'Add Redis'})).toBe(true);
    now+=1999;
    expect(queue.push({id:'',text:'Add Redis'})).toBe(false);
    now+=2;
    expect(queue.push({id:'',text:'Add Redis'})).toBe(true);
    await settle();
    expect(done).toEqual(['Add Redis','Add Redis']);
  });
  it('gap: a queue is single-use; after stop() it silently rejects everything',()=>{
    const queue=new UtteranceQueue(async()=>{},()=>{},()=>{});
    queue.stop();
    expect(queue.push({id:'fresh',text:'Add Redis'})).toBe(false);
  });
  it('aborts the running command signal and drops queued commands on stop()',async()=>{
    const signals:AbortSignal[]=[];
    const queue=new UtteranceQueue(async(_text,signal)=>{signals.push(signal);await new Promise(resolve=>setTimeout(resolve,20));},()=>{},()=>{});
    queue.push({id:'1',text:'Add A'});queue.push({id:'2',text:'Add B'});
    await settle();
    queue.stop();
    expect(signals).toHaveLength(1);
    expect(signals[0].aborted).toBe(true);
  });
});

describe('M0 duplicate action application (scene.execute)',()=>{
  it('rejects a replayed ADD_NODE that carries the same explicit ID and leaves the scene untouched',()=>{
    const scene=twoNodes();
    expect(()=>execute(scene,[{type:'ADD_NODE',label:'Frontend',id:'frontend'}])).toThrow(/Duplicate node ID/);
    expect(scene.nodes).toHaveLength(2);
  });
  it('gap: replaying an ADD_NODE without an ID creates a second block with the same label',()=>{
    const once=execute(emptyScene(),[{type:'ADD_NODE',label:'Redis'}]);
    const twice=execute(once,[{type:'ADD_NODE',label:'Redis'}]);
    expect(twice.nodes.filter(node=>node.label==='Redis')).toHaveLength(2);
  });
  it('is idempotent for a replayed ADD_EDGE between the same blocks, but still records an undo step',()=>{
    const base=twoNodes();
    const once=execute(base,[{type:'ADD_EDGE',source:'frontend',target:'api'}]);
    const twice=execute(once,[{type:'ADD_EDGE',source:'frontend',target:'api'}]);
    expect(twice.edges).toHaveLength(1);
    expect(twice).not.toBe(once);
    expect(twice.past).toHaveLength(once.past.length+1);
  });
  it('is atomic: a failing action in a batch leaves the original scene unchanged',()=>{
    const scene=twoNodes();
    expect(()=>execute(scene,[{type:'ADD_NODE',label:'Cache',id:'cache'},{type:'DELETE_NODE',target:'Missing'}])).toThrow();
    expect(scene.nodes.map(node=>node.id)).toEqual(['frontend','api']);
  });
});

describe('M0 scene identity and staleness (scene object identity is the only version)',()=>{
  const shape=(node:Scene['nodes'][number]):CanvasElement=>({id:node.id,type:node.shape,x:node.x,y:node.y,width:node.width,height:node.height,strokeColor:node.color});
  const label=(node:Scene['nodes'][number]):CanvasElement=>({id:`${node.id}:label`,type:'text',x:node.x,y:node.y,width:100,height:20,strokeColor:'#000',text:node.label});
  it('keeps the same scene object when the canvas matches, so no spurious staleness',()=>{
    const scene=twoNodes();
    const elements=scene.nodes.flatMap(node=>[shape(node),label(node)]);
    expect(syncCanvas(scene,elements)).toBe(scene);
  });
  it('creates a new scene object and one undo step for a manual move, which invalidates in-flight proposals',()=>{
    const scene=twoNodes();
    const moved=syncCanvas(scene,scene.nodes.flatMap(node=>[node.id==='api'?{...shape(node),x:node.x+400}:shape(node),label(node)]));
    expect(moved).not.toBe(scene);
    expect(moved.past).toHaveLength(scene.past.length+1);
    expect(execute(moved,[{type:'UNDO'}]).nodes.find(node=>node.id==='api')!.x).toBe(scene.nodes.find(node=>node.id==='api')!.x);
  });
  it('refuses to replace the last edit once the scene object has changed',()=>{
    const before=twoNodes();
    const after=execute(before,[{type:'ADD_NODE',label:'Cache',id:'cache'}]);
    const manual=syncCanvas(after,after.nodes.flatMap(node=>[node.id==='cache'?{...shape(node),x:node.x+400}:shape(node),label(node)]));
    expect(()=>replaceLastEdit(manual,before,after,[{type:'ADD_NODE',label:'Queue',id:'queue'}])).toThrow(/changed after that command/);
  });
  it('gap: a no-op ADD_EDGE still produces a new scene object, which would invalidate pending proposals',()=>{
    const connected=execute(twoNodes(),[{type:'ADD_EDGE',source:'frontend',target:'api'}]);
    expect(execute(connected,[{type:'ADD_EDGE',source:'frontend',target:'api'}])).not.toBe(connected);
  });
  it('gap: the scene carries no revision field a remote caller could compare',()=>{
    const scene=twoNodes();
    for(const forbidden of ['revision','version','rev','sceneId','etag'])expect(forbidden in scene).toBe(false);
  });
});
