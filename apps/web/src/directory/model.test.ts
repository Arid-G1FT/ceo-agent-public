import { describe,it,expect } from 'vitest';
import type { Draft } from '../Engineering';
import {available,readFocus,href,token,validBoard} from './model';
const d={project_id:'a',version:4,revoked:false,receipt:{digest:'grant'},iteration:{id:'round-one'},board:{
  project_status:'ACTIVE',roles:{OWNER:'Owner',m:'Manager'},orders:[{task_id:'ord',receiver:'m',phase:'SUBMITTED',attempt_id:'a1',deliveries:['artifact']}],
  receipt_trail:{schema:1,project_id:'a',iteration_id:'round-one',approval:{status:'RECORDED'},orders:[{task_id:'ord',attempt_id:'a1',steps:{
    dispatch:{status:'RECORDED',ref:'ord'},claim:{status:'RECORDED',ref:'a1'},submission:{status:'RECORDED',ref:'artifact'},
    independent_review:{status:'MISSING'}}}]},
  messages:[{id:'ask',sender:'m',target:'OWNER',status:'DELIVERED'}],requests:[]}} as unknown as Draft;
describe('directory identity and receipts',()=>{
  it('does not accept changed grant, previous round, foreign actor/project or closed question',()=>{
    const f=readFocus(new URL(href('a','message','ask',token(d)),'http://localhost').searchParams)!;
    expect(available(d,f)).toBe(true);
    expect(available({...d,revoked:true},f)).toBe(false);
    expect(available({...d,iteration:{...d.iteration!,id:'two'}},f)).toBe(false);
    expect(available({...d,receipt:{...d.receipt!,digest:'next'}},f)).toBe(false);
    expect(available(d,{...f,project:'b'})).toBe(false);
    expect(available({...d,board:{...d.board!,messages:[{...d.board!.messages[0],status:'CLOSED'}]}},f)).toBe(false);
    expect(available(d,{...f,kind:'role',id:'constructor'})).toBe(false);
    expect(available(d,{...f,kind:'asset',id:'artifact'})).toBe(true);
    expect(available(d,{...f,kind:'asset',id:'retired'})).toBe(false);
  });
  it('does not offer an artifact on a stale, conflicting or missing current proof',()=>{
    const f=readFocus(new URL(href('a','asset','artifact',token(d)),'http://localhost').searchParams)!;
    for (const status of ['MISSING','UNVERIFIED','CONFLICT']) {
      const b=d.board!, trail=b.receipt_trail!, orig=trail.orders[0];
      const bad={...orig,historical_review_ref:'prior',steps:{...orig.steps,submission:{status,reason:'RECHECK'}}};
      expect(available({...d,board:{...b,receipt_trail:{...trail,orders:[bad]}}},f)).toBe(false);
    }
    expect(available({...d,board:{...d.board!,receipt_trail:undefined}},f)).toBe(false);
  });
  it('rejects ambiguous links or inconsistent A receipt-trail binding',()=>{
    const dup=readFocus(new URLSearchParams('focus=role&project=a&project=b&id=m'))!;
    expect(available(d,dup)).toBe(false);
    for(const [schema,project_id,iteration_id,want] of [[1,'a','round-one',true],[2,'a','round-one',false],[1,'b','round-one',false],[1,'a','old',false]]) {
      const merged={...d,board:{...d.board!,receipt_trail:{schema,project_id,iteration_id}}};
      expect(validBoard(merged as unknown as Draft,'a')).toBe(want);
    }
  });
});
