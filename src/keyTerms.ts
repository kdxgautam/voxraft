import type { Scene } from './scene';

const common=['Frontend','API Gateway','FastAPI','PostgreSQL','Redis','Authentication Service','Order Service'];

export const TECHNICAL_KEYTERMS=[
  'Redis','Kafka','PostgreSQL','MongoDB','MySQL','RabbitMQ','Nginx','GraphQL','gRPC',
  'REST API','WebSocket','Kubernetes','Docker','FastAPI','Frontend','Backend',
  'API Gateway','Auth Service','Authentication Service','Order Service','Payment Service',
  'Load Balancer','Database','Cache','Queue','Worker','CDN',
  'blue','green','red','orange','purple','yellow','rectangle','diamond','cylinder','ellipse',
];

function sanitizeTerm(term:string):string|null{
  const cleaned=term.replace(/<\||\|>/g,'').trim();
  return cleaned.length>1&&cleaned.length<=64?cleaned:null;
}

export function keyTerms(scene:Scene):string[]{
  return [...new Set([...scene.nodes.map(node=>node.label),...(scene.groups||[]).map(group=>group.name),...(scene.containers||[]).map(container=>container.name),...common].map(term=>term.trim()).filter(term=>term.length>1&&term.length<=64))].slice(0,40);
}

export function livekitKeyTerms(scene:Scene):string[]{
  const seen=new Set<string>();
  const result:string[]=[];
  const candidates=[
    ...scene.nodes.map(node=>node.label),
    ...(scene.groups||[]).map(group=>group.name),
    ...(scene.containers||[]).map(container=>container.name),
    ...TECHNICAL_KEYTERMS,
  ];
  for(const raw of candidates){
    const term=sanitizeTerm(raw);
    if(!term)continue;
    const key=term.toLowerCase();
    if(seen.has(key))continue;
    seen.add(key);
    result.push(term);
    if(result.length>=64)break;
  }
  return result;
}
