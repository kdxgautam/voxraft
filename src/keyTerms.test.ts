import {expect,it} from 'vitest';
import {keyTerms,livekitKeyTerms} from './keyTerms';
import {emptyScene,execute} from './scene';

it('includes current node names once and keeps keyword input bounded',()=>{
  const scene=execute(emptyScene(),[{type:'ADD_NODE',label:'Payments API'},{type:'ADD_NODE',label:'Redis'},{type:'CREATE_GROUP',name:'backend services',targets:['Payments API','Redis']},{type:'CREATE_CONTAINER',name:'Application tier',targets:['Payments API','Redis']}]);
  const terms=keyTerms(scene);
  expect(terms[0]).toBe('Payments API');
  expect(terms.filter(term=>term==='Redis')).toHaveLength(1);
  expect(terms).toContain('backend services');
  expect(terms).toContain('Application tier');
  expect(terms.length).toBeLessThanOrEqual(40);
});

it('builds sanitized livekit keyterms with canvas labels and core technical vocabulary',()=>{
  const scene=execute(emptyScene(),[
    {type:'ADD_NODE',label:'Payments API'},
    {type:'ADD_NODE',label:'Bad<|term|>'},
    {type:'ADD_NODE',label:'x'},
  ]);
  const terms=livekitKeyTerms(scene);
  expect(terms[0]).toBe('Payments API');
  expect(terms).toContain('Redis');
  expect(terms).toContain('Kafka');
  expect(terms).toContain('Auth Service');
  expect(terms).toContain('Badterm');
  expect(terms.some(term=>term.includes('<|')||term.includes('|>'))).toBe(false);
  expect(terms.some(term=>term==='x')).toBe(false);
  expect(terms.length).toBeLessThanOrEqual(64);
});
