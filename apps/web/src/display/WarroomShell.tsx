import { type ReactNode } from 'react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import './warroom.css';
import type { Draft } from '../Engineering';
import { available, href, token, validBoard } from '../directory/model';

export const displayPath='/workspace/display';
export const destinations={
  display:displayPath, projects:'/workspace/directory', briefing:'/briefing', conversation:'/chat',
  decisions:'/decisions', delivery:'/delivery', team:'/workspace/organization',
  collaboration:'/workspace/collaboration', permissions:'/workspace/permissions',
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
export function WarroomShell({children}:{children:ReactNode}){
  return <div className="warroom-shell" data-warroom-theme="spider">{children}</div>;
}
export function WarroomBrand({project=''}:{project?:string}){
  return <NavLink to={destination('display',project)!} className="warroom-brand" aria-label="CEO Agent 控制台首页">
    <span className="warroom-logo" aria-hidden="true"><svg viewBox="0 0 32 32"><g fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M13 13 8 7 5 2M12 15 5 12 1 13M12 17 5 19 1 23M13 19 9 25 6 30M19 13l5-6 3-5M20 15l7-3 4 1M20 17l7 2 4 4M19 19l4 6 3 5"/></g><ellipse cx="16" cy="16" rx="4.6" ry="6" fill="currentColor"/></svg></span>
    <strong>CEO Agent</strong>
  </NavLink>;
}
const pages=[
  ['display','作战室','作战大屏','M2 3h6v6H2zM12 3h6v6h-6zM2 13h6v4H2zM12 13h6v4h-6z'],
  ['team','团队','组织与责任','M7 2h6v5H7zM2 13h5v5H2zM13 13h5v5h-5zM10 7v3M4.5 13v-3h11v3'],
  ['briefing','工单','项目简报','M3 2h14v16H3zM6 7h8M6 11h8M6 15h4'],
  ['decisions','待我决定','待我决策','M10 1 19 10 10 19 1 10zM6 10l3 3 5-6'],
  ['delivery','交付','可信交付','M2 6h6l2 2h8v10H2zM3 3h6l2 2h6M7 13l2 2 4-4'],
  ['conversation','对话','对话','M2 3h16v11H9l-5 4v-4H2zM6 7h8M6 10h5'],
  ['projects','项目目录','项目目录','M3 3h5v5H3zM3 12h5v5H3zM11 5.5h6M11 14.5h6'],
] as const;
export function WarroomNavigation({id,project='',pending=0,open=true}:{id?:string;project?:string;pending?:number;open?:boolean}){
  const location=useLocation();
  return <nav id={id} className={'warroom-navigation'+(!open?' warroom-nav-collapsed':'')} aria-label="主导航">
    {pages.map(([id,label,description,icon])=>{
      const path=destinations[id];
      const active=location.pathname===path||(id==='team'&&location.pathname.startsWith('/workspace/')&&![displayPath,destinations.projects].includes(location.pathname as never));
      const title=label===description?label:label+' · '+description;
      return <Link key={id} data-section={id} aria-label={id==='decisions'&&pending>0?title+'，'+pending+' 条待决策':title} to={destination(id,project)!} className={'warroom-nav-button'+(active?' active':'')} aria-current={active?'page':undefined}>
        <svg aria-hidden="true" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinejoin="round"><path d={icon}/></svg>
        {label}{id==='decisions'&&pending>0&&<b aria-hidden="true">{pending}</b>}
      </Link>;
    })}
  </nav>;
}
