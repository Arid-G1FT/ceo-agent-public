import { useState } from 'react';
import { emptyReason, seatIndex, useDesk, vacantLabel } from './desk';
import { accepted, assignment, claimOf, isWorker, lead, managers, number, owner, pending, registration, reviewerOf, scopePending, ticketStage } from './records';
import type { FileData, Seat } from './records';
import { Icon } from './Icon';
import { Portrait, Room, Studio } from './Pixels';
import { RoleRecords, SeatIndex } from './RosterFacts';
import { Brief, Deliverables, Events, Inspector, Links, ProjectPicker, ScopeLink, SeatPortrait, TaskLabel, TicketList, Todo } from './Panels';
import './office.css';

function Workstation({ team, node, slot }: { team: FileData; node?: Seat; slot: number }) {
  const { pick, file, stale, selection } = useDesk();
  const root = slot < 0;
  const leader = slot === 0;
  const task = node && !leader && !root ? assignment(team, node) : undefined;
  const role = root ? '根协调者' : leader ? '项目负责人' : 'Worker';
  const claimed = task && claimOf(team, task.currentRun) && owner(team, task);
  const name = claimed && !claimed.includes('…') ? claimed : node?.title || vacantLabel(team, root);
  const label = root || leader ? name : name.replace(/^.*?\bWorker\s+(\d+)\s*[：:]\s*(?=\S)/i, '$1 · ');
  const key = node?.node_id ?? (root ? 'root' : 'lead');
  const selected = file === team && selection.seat === key && !!selection.panel;
  const state = task && ticketStage(team, task, stale);
  if (!node && !leader && !root) return null;
  return <button key={node?.node_id} className={'workstation slot-' + (root ? 'root' : slot)}
    aria-label={role + ' · ' + name + ' · ' + team.project.title}
    aria-pressed={selected} title={role + ' · ' + name + ' · ' + (task ? state?.label : team.project.title)}
    onClick={() => pick(team.project.project_id, {
      seat: key, panel: task ? 'ticket' : 'person', task: task?.task_id,
    })}>
    <Portrait index={root ? 0 : seatIndex(team, node)} desk/>
    <span className="name-plate">
      {leader || root ? <span className="seat-tag">{root ? '总协调' : '负责人'}</span> :
        <i className={state?.tone || 'idle'}/>}
      <b>{label}</b>
    </span>
    {leader && scopePending(team) && <span className="desk-ping" aria-hidden="true">!</span>}
  </button>;
}

function Floor({ manager }: { manager?: Seat }) {
  const { file, projects, pick, stale, focus, visit } = useDesk();
  const root = file.nodes.find(n => n.runtime_profile === 'router');
  const index = projects.findIndex(p => p.project_id === file.project.project_id);
  const rooms = projects.length <= 3 ? projects : [projects[(index + projects.length - 1) % projects.length],
    projects[index], projects[(index + 1) % projects.length]];
  return <div className="office-floor">
    <div className="studio">
      <Studio/>
      <Workstation team={file} node={root} slot={-1}/>
      <button className="bulletin" onClick={() => focus({ panel: 'queue' })}><Icon name="inbox"/>待办板</button>
    </div>
    <div className={'office-rooms rooms-' + rooms.length}>
      {rooms.map((project, i) => {
        const id = project.project_id;
        const team = file.project.project_id === id ? file : undefined;
        if (!team) return <section className={'office-room unselected zone-' + i} key={id}>
          <Room color={i}/>
          <button className="open-room" aria-label={'进入项目区 · ' + project.title} onClick={() => pick(id)}>
            <Icon name="office"/><strong>{project.title}</strong><span>进入项目区 <Icon name="next"/></span>
          </button>
        </section>;
        const multiple = managers(team).length > 1;
        const workers = team.nodes.filter(n => isWorker(n) && (!manager ||
          n.parent_node_id === manager.node_id || (!multiple && !n.parent_node_id)));
        return <section aria-label={team.project.title + '项目区'} key={id}
          className={'office-room current zone-' + i + (workers.length >= 3 ? ' three-seats' : '')}>
          <Room color={i}/>
          <button className="zone-name" aria-pressed="true" onClick={() => visit('project')}>
            <span>{number(projects.findIndex(p => p.project_id === id))}</span>
            <strong>{team.project.title}</strong><Icon name="next"/>
          </button>
          <Workstation team={team} node={manager} slot={0}/>
          {workers.slice(0, 3).map((worker, j) => <Workstation key={worker.node_id} team={team} node={worker} slot={j + 1}/>)}
          {!workers.length && !stale && multiple ? <button className="no-workers" onClick={() => visit('team')}>
            查看项目名录<Icon name="next"/></button> : !workers.length && (!stale && registration(team) ?
            <button className="no-workers" onClick={() => visit('team')}>查看登记团队<Icon name="next"/></button> :
            <span className="no-workers">{stale ? '席位待核实' : '尚无工程席位'}</span>)}
          {workers.length > 3 && <button className="all-seats" onClick={() => visit('team')}>另有 {workers.length - 3} 席</button>}
        </section>;
      })}
    </div>
    {rooms.length > 1 && <div className="room-jump">{rooms.map(p =>
      <button key={p.project_id} aria-pressed={p.project_id === file.project.project_id} onClick={() => pick(p.project_id)}>{p.title}</button>)}</div>}
  </div>;
}

function Roster({ team }: { team: FileData }) {
  const { pick, file, stale, visit, page } = useDesk();
  const leads = managers(team);
  const root = team.nodes.find(n => n.runtime_profile === 'router');
  const workers = team.nodes.filter(isWorker);
  const ungrouped = team.nodes.filter(n => n !== root && !leads.includes(n) &&
    !(isWorker(n) && leads.some(m => m.node_id === n.parent_node_id)));
  const seat = (node: Seat | undefined, kind: 'root' | 'lead' | 'worker') => {
    const task = node && assignment(team, node);
    const label = kind === 'root' ? '根协调者' :
      kind === 'lead' ? '项目负责人' :
      node?.runtime_profile === 'independent_reviewer' ? '独立复核' : 'Worker';
    const key = node?.node_id ?? kind;
    const manager = kind !== 'worker';
    const taken = task && claimOf(team, task.currentRun);
    const claimant = taken && task && owner(team, task);
    return <div className={'roster-seat ' + kind} key={key}>
      <button onClick={() => pick(team.project.project_id, { seat: key, panel: 'person', task: task?.task_id })}>
        <SeatPortrait team={team} node={node} role={kind}/>
        <span><strong>{node?.title || label}</strong>
          <small>{label}{claimant && ' · 领取回执 · ' + claimant}</small></span>
        <Icon name="chat"/>
      </button>
      {task ? <button className="assigned-ticket" onClick={() => pick(team.project.project_id, { seat: key, panel: 'ticket', task: task.task_id })}>
        <Icon name="ticket"/><span>{task.title}</span>
        <small>{ticketStage(team, task, stale && file === team).label}</small>
        <Icon name="next"/></button> : !manager && <small>暂无工单</small>}
    </div>;
  };
  return <section className="roster">
    <header><button onClick={() => visit('project')}>{team.project.title}<Icon name="next"/></button>
      <small>{team.project.project_id}</small></header>
    <p>{stale ? '席位未核实 · 以下为上次记录' : team.nodes.some(n => n.proposedActor) ?
      '拟任角色 · 尚未建立正式责任席位' : team.nodes.length ? '正式责任席位与工单回执' : '当前项目尚无正式责任席位'}</p>
    {!stale && !!team.draft?.iteration && <h3>本轮 · {leads.length} 个负责人 · {workers.length} 个 Worker</h3>}
    <ScopeLink/>
    {root && seat(root, 'root')}
    {leads.map(manager => <section className="office-team" key={manager.node_id} aria-label={manager.title + '团队'}>
      {seat(manager, 'lead')}
      {workers.filter(n => n.parent_node_id === manager.node_id).map(n => seat(n, 'worker'))}
    </section>)}
    {ungrouped.map(n => seat(n, 'worker'))}
    {!!team.earlierNodes.length && <details>
      <summary>上轮及更早 · {team.earlierNodes.length} 个席位</summary>
      <p>{team.earlierNodes.map(n => n.title).join(' · ')}</p>
      <TicketList rows={team.tasks.filter(t => t.archived)}/>
    </details>}
    {team.tasks.some(t => t.runs.some(r => reviewerOf(team, r))) && <details>
      <summary>独立复核记录</summary>
      {team.tasks.flatMap(t => t.runs.map(run => {
        const reviewer = reviewerOf(team, run);
        return reviewer && <div className="roster-seat" key={run.attempt_id}>
          <button onClick={() => pick(team.project.project_id, { task: t.task_id, panel: 'proof', proof: run.review?.review_id })}>
            <Icon name="file"/><span><strong>{reviewer}</strong><small>独立复核 · 评审回执 · {t.title}</small></span>
            <Icon name="next"/>
          </button>
        </div>;
      }))}
    </details>}
    {page === 'team' ? <RoleRecords/> :
      <button className="ds-quiet" onClick={() => visit('team')}>查看角色与回执<Icon name="next"/></button>}
  </section>;
}

function Compact() {
  const { file, visit, focus } = useDesk();
  const [search, setSearch] = useState('');
  const found = file.tasks.filter(t => [t.title, t.task_id, owner(file, t)].join(' ').toLowerCase().includes(search.toLowerCase().trim()));
  return <div className="office-compact">
    <div className="ds-buttons">
      <label className="ds-search"><Icon name="search"/><input type="search" value={search} placeholder="搜索工单、编号或领取人"
        aria-label="搜索工单" onChange={e => setSearch(e.target.value)}/></label>
      <button className="ds-quiet" onClick={() => visit('project')}><Icon name="plan"/>查看项目</button>
        <button className="ds-quiet" onClick={() => managers(file).length > 1 ? visit('team') :
          focus({ seat: lead(file)?.node_id || 'lead', panel: 'person' })}><Icon name="people"/>负责人</button>
    </div>
    {search && !found.length ? <p>没有匹配的工单。</p> : <TicketList rows={found}/>}
    <div className="rosters"><Roster team={file}/></div>
  </div>;
}

function Summary({ manager }: { manager?: Seat }) {
  const { file, task, visit, focus, stale } = useDesk();
  const current = file.tasks.filter(t => !t.archived);
  const first = Math.max(0, current.findIndex(t => t === task) - 1);
  const claimed = !stale && !manager && task && claimOf(file, task.currentRun);
  const count = current.filter(accepted).length;
  return <>
    <header className="rail-title"><h2>项目速览</h2>
      <button onClick={() => visit('project')}>查看详情<Icon name="next"/></button></header>
    <div className="rail-content">
      {claimed && task ? <button className="leader-strip" onClick={() => focus({task: task.task_id, panel: 'ticket'})}>
        <Portrait index={seatIndex(file, file.nodes.find(n => n.node_id === task.node_id))}/>
        <span><small>工单领取者</small><strong>{owner(file, task)}</strong></span>
        <b><Icon name="ticket"/>工单</b>
      </button> : <button className="leader-strip" onClick={() => focus({ seat: manager?.node_id ?? 'lead', panel: 'person' })}>
        <Portrait index={seatIndex(file, manager)}/>
        <span><small>项目负责人</small><strong>{manager?.title || vacantLabel(file)}</strong></span>
        <b><Icon name="chat"/>详情</b>
      </button>}
      <p>{file.project.goal}</p>
      {!stale && !!current.length && <div className="ds-count">
        <span>{file.draft?.iteration && '本轮'}已验收工单</span><b>{count} <small>/ {current.length}</small></b>
        <div>{current.map(t => <i key={t.task_id} className={accepted(t) ? 'pass' : ''}/>)}</div>
      </div>}
      <ScopeLink/>
      {!stale && !!pending(file).length && <button className="ds-quiet" onClick={() => focus({ panel: 'queue' })}>
        <Icon name="inbox"/>核对项目待办<Icon name="next"/></button>}
      {task ? <>
        <div className="rail-title"><h3>{stale ? '上次核实的工单' : '项目工单'}</h3>
          <button onClick={() => visit('project')}>全部 {file.tasks.length}<Icon name="next"/></button></div>
        <TicketList rows={current.slice(first, first + 4)}/>
      </> : <p>{stale ? '工单状态未核实。' : emptyReason(file)}</p>}
      <div className="rail-title"><h3>项目动态</h3>
        <button onClick={() => focus({ panel: 'history' })}>历史<Icon name="next"/></button></div>
      <Events limit={2}/>
    </div>
    <small className="disclaimer">本机 Kernel · 只读 · 未经人工抽验</small>
  </>;
}

export function Office({ docked }: { docked: boolean }) {
  const { visit, focus, file } = useDesk();
  const [list, setList] = useState(false);
  const [selected, setSelected] = useState<string>();
  const leads = managers(file);
  const manager = leads.find(n => n.node_id === selected) ?? leads[0];
  return <div className="office-layout">
    <section className="office-area" aria-label="项目办公室">
      <div className="office-toolbar">
        <ProjectPicker/>
        <div className="ds-segments">
          <button aria-pressed={!list} onClick={() => setList(false)}><Icon name="map"/>工位</button>
          <button aria-pressed={list} onClick={() => setList(true)}><Icon name="list"/>紧凑列表</button>
        </div>
      </div>
      {!list && leads.length > 1 && <nav className="office-groups" aria-label="项目负责人分组">
        {leads.map(n => <button key={n.node_id} aria-pressed={n === manager} aria-label={'切换负责人 · ' + n.title}
          onClick={() => { setSelected(n.node_id); focus({}); }}>
          <Portrait index={seatIndex(file, n)}/><span>{n.title}</span>
        </button>)}
      </nav>}
      {list ? <Compact/> : <div className="floor-space"><Floor manager={manager}/></div>}
      <footer className="office-foot">
        <button onClick={() => focus({ panel: 'brief' })}><Icon name="file"/>项目简报</button>
        <button onClick={() => visit('project')}><Icon name="ticket"/>工单与交付</button>
        <button onClick={() => focus({ panel: 'history' })}><Icon name="clock"/>事件记录</button>
        <small>点工位查看员工或工单</small>
      </footer>
    </section>
    <aside aria-label="当前项目侧栏" className="office-rail">{docked ? <Inspector docked/> : <Summary manager={manager}/>}</aside>
  </div>;
}

export function Directory() {
  const { file } = useDesk();
  return <section className="ds-subpage directory">
    <header><h1>员工名录</h1><ProjectPicker/></header>
    <p>正式席位按 Kernel 责任节点统计。建项登记、规划角色和复核回执单独列出。未经人工抽验。</p>
    <div className="seat-layout"><SeatIndex/><Roster team={file}/></div>
  </section>;
}

export function ProjectPage() {
  const { file, task, focus, visit } = useDesk();
  const [tab, setTab] = useState('工单');
  const reviews = file.tasks.flatMap(t => t.runs.filter(r => r.review).map(r => ({ t, r })));
  return <section className="ds-subpage project-page">
    <header><h1>项目详情</h1><ProjectPicker/><button className="ds-quiet" onClick={() => managers(file).length > 1 ? visit('team') :
      focus({ seat: lead(file)?.node_id || 'lead', panel: 'person' })}>
      <Icon name="people"/>负责人详情</button></header>
    <div className="project-columns">
      <section><header className="ds-tabs">
        {['规划', '工单', '评审', '交付'].map(label => <button key={label} aria-pressed={tab === label} onClick={() => setTab(label)}>{label}</button>)}
      </header>
        {tab === '规划' && <Brief/>}
        {tab === '工单' && <><TicketList/><ScopeLink/></>}
        {tab === '评审' && (reviews.length ? reviews.map(({ t, r }) => <div key={r.attempt_id} className="deliverable">
          <h4>{t.title}</h4><Links task={t} run={r} review/></div>) : <p>暂无工单评审。方案复核与交付验收分别记录。</p>)}
        {tab === '交付' && <Deliverables/>}
      </section>
      <aside><h3>待我处理</h3><Todo/>
        {task && <><h4>已选工单</h4>
          <button className="ds-row" onClick={() => focus({ panel: 'ticket' })}><span>{task.title}</span><TaskLabel task={task}/><Icon name="next"/></button>
          <Links task={task} run={task.currentRun}/></>}
        <p>本机 Kernel · 只读 · 未经人工抽验</p>
      </aside>
    </div>
  </section>;
}
