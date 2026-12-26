import { describe, expect, it } from 'vitest';
import type { Draft } from '../Engineering';
import { destination, managerDestination } from './WarroomShell';
describe('warroom safe navigation protocol',()=>{
  it('only permits fixed existing UI routes and encodes a project',()=>{
    expect(destination('decisions','id&x=1')).toBe('/decisions?project=id%26x%3D1');
    expect(destination('projects','selected')).toBe('/workspace/directory');
    for(const key of ['https://example.com','//example.com','__proto__','constructor','/api/v1/projects','approve',null,{},['team']])expect(destination(key,'p')).toBeNull();
  });
  it('links only a verified unique current manager instead of the global coordinator',()=>{
    const draft={project_id:'p',version:7,revoked:false,board:{project_status:'ACTIVE',roles:{OWNER:'机主',root:'根协调者',manager:'负责人'},orders:[],messages:[],requests:[]}} as unknown as Draft;
    const params=new URL(managerDestination(draft,'p')!,'http://localhost').searchParams;
    expect(params.get('project')).toBe('p');expect(params.get('focus')).toBe('role');expect(params.get('id')).toBe('manager');
    expect(managerDestination(undefined,'p')).toBeNull();expect(managerDestination(draft,'other')).toBeNull();
    expect(managerDestination({...draft,revoked:true},'p')).toBeNull();
    expect(managerDestination({...draft,board:{...draft.board!,project_status:'COMPLETED'}},'p')).toBeNull();
    expect(managerDestination({...draft,board:{...draft.board!,roles:{...draft.board!.roles,other:'负责人'}}},'p')).toBeNull();
    expect(managerDestination({...draft,board:{...draft.board!,roles:{root:'根协调者'}}},'p')).toBeNull();
  });
  it('rejects the retired office and theme commands and preserves the team project',()=>{
    for(const x of ['office','ops','ops-dark','theme'])expect(destination(x,'p')).toBeNull();
    expect(destination('team','p')).toBe('/workspace/organization?project=p');
  });
});
