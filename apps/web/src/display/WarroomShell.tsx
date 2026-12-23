import { createContext, useContext, useState, type ReactNode } from 'react';
import { NavLink, useLocation } from 'react-router-dom';
import './warroom.css';
import type { Draft } from '../Engineering';
import { available, href, token, validBoard } from '../directory/model';

export const displayPath='/workspace/display';
export const officePath='/workspace/office';
export const destinations={
  display:displayPath, projects:'/workspace/directory', briefing:'/briefing', conversation:'/chat',
  decisions:'/decisions', delivery:'/delivery', team:'/workspace/organization',
  collaboration:'/workspace/collaboration', permissions:'/workspace/permissions', office:officePath,
} as const;
export function destination(key:unknown, project:string):string|null {
  if(typeof key!=='string'||!Object.prototype.hasOwnProperty.call(destinations,key))return null;
  const path=destinations[key as keyof typeof destinations];
  return path+(project&&key!=='projects'?'?'+new URLSearchParams({project}):'');
}
// A project manager is not the global chief-of-staff. Only a unique explicit
// current engineering manager role may link to the existing guarded role entry.
export function managerDestination(draft:Draft|undefined,project:string):string|null {
  if(!draft||!validBoard(draft,project)||draft.revoked)return null;
  const candidates=Object.entries(draft.board!.roles).filter(([id,name])=>id!=='OWNER'&&name==='负责人');
  if(candidates.length!==1)return null;
  const id=candidates[0][0],round=token(draft);
  return available(draft,{kind:'role',project,id,round})?href(project,'role',id,round):null;
}
export type WarroomTheme='spider'|'ops'|'ops-dark';
export function isTheme(value:unknown):value is WarroomTheme{return value==='spider'||value==='ops'||value==='ops-dark';}
const Theme=createContext<{theme:WarroomTheme;choose:(v:WarroomTheme)=>void}>({theme:'spider',choose:()=>{}});
export function useWarroomTheme(){return useContext(Theme);}
export function WarroomShell({children}:{children:ReactNode}){
  const [theme,setTheme]=useState<WarroomTheme>(()=>{try{const saved=sessionStorage.getItem('ceo-warroom-theme');if(isTheme(saved))return saved;}catch{}return 'spider';});
  function choose(value:WarroomTheme){setTheme(value);try{sessionStorage.setItem('ceo-warroom-theme',value);}catch{}}
  return <Theme.Provider value={{theme,choose}}><div className="warroom-shell" data-warroom-theme={theme}>{children}</div></Theme.Provider>;
}
export function WarroomBrand({project=''}:{project?:string}){
  return <NavLink to={destination('display',project)!} className="warroom-brand" aria-label="CEO Agent 控制台首页">
    <span className="warroom-logo" aria-hidden="true"><svg viewBox="0 0 32 32"><g fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M13 13 8 7 5 2M12 15 5 12 1 13M12 17 5 19 1 23M13 19 9 25 6 30M19 13l5-6 3-5M20 15l7-3 4 1M20 17l7 2 4 4M19 19l4 6 3 5"/></g><ellipse cx="16" cy="16" rx="4.6" ry="6" fill="currentColor"/></svg></span>
    <span><strong>AGENT OPS<em>+</em> <small>CEO / AGENT</small></strong><span>CHIEF · LEADS · WORKERS / 数字战术工作台</span></span>
  </NavLink>;
}
const pages=[
  ['display','作战大屏','TACTICAL','◎'],['projects','项目目录','DIRECTORY','⊞'],['conversation','对话','CHAT','↗'],
  ['briefing','简报','PROJECT FILE','≡'],['decisions','待我决策','DECISIONS','◇'],['delivery','可信交付','DELIVERY','▣'],
  ['team','工作台','TEAM','⌘'],['office','办公室','OFFICE','▤'],
] as const;
export function WarroomNavigation({project='',pending=0,open=true}:{project?:string;pending?:number;open?:boolean}){
  const location=useLocation();
  return <nav className={'warroom-navigation'+(!open?' warroom-nav-collapsed':'')} aria-label="主导航">
    {pages.map(([id,label,en,icon])=>{
      const path=destinations[id];
      const active=location.pathname===path||(id==='team'&&location.pathname.startsWith('/workspace/')&&![displayPath,officePath,destinations.projects].includes(location.pathname as never));
      return <NavLink key={id} to={destination(id,project)!} className={'warroom-nav-button'+(active?' active':'')} end aria-current={active?'page':undefined}>
        <span aria-hidden="true">{icon}</span><span>{label}<small>{en}</small></span>{id==='decisions'&&pending>0&&<b aria-label={pending+' 条待决策'}>{pending}</b>}
      </NavLink>;
    })}
  </nav>;
}
export function ThemeSelect(){
  const {theme,choose}=useWarroomTheme();
  return <label className="warroom-theme">主题 <select aria-label="工作台主题" value={theme} onChange={e=>{if(isTheme(e.target.value))choose(e.target.value);}}>
    <option value="spider">SPIDER 蛛网战术</option><option value="ops">OPS 纸面工程</option><option value="ops-dark">OPS 夜间荧光</option>
  </select></label>;
}
