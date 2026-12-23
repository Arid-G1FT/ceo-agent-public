import { describe, expect, it } from 'vitest';
import { destination, isTheme } from './WarroomShell';
describe('warroom safe navigation protocol',()=>{
  it('only permits fixed existing UI routes and encodes a project',()=>{
    expect(destination('decisions','id&x=1')).toBe('/decisions?project=id%26x%3D1');
    expect(destination('projects','selected')).toBe('/workspace/directory');
    for(const key of ['https://example.com','//example.com','__proto__','constructor','/api/v1/projects','approve',null,{},['team']])expect(destination(key,'p')).toBeNull();
  });
  it('theme is a finite visual preference, not an authority',()=>{
    for(const x of ['spider','ops','ops-dark'])expect(isTheme(x)).toBe(true);
    for(const x of ['dark','https://example.com',{},null])expect(isTheme(x)).toBe(false);
  });
});
