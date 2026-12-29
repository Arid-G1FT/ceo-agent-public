import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent, Ref } from 'react';
import { openOrdinaryRole, openOrdinaryTask } from './directory/model';
import { taskState } from './recordLabels';
import './responsibility-map.css';

export type NodeRecord = {
  node_id: string;
  title?: string;
  role?: string;
  description?: string;
  status: string;
  parent_node_id?: string | null;
  version: number;
};

export type TaskRecord = {
  task_id: string;
  title: string;
  description?: string;
  status: string;
  node_id?: string | null;
  dependencies?: string[];
};

type View = 'organization' | 'tasks';
type Card = { id: string; title: string; status: string; caption?: string };
type Link = { from: string; to: string };
type Point = { x: number; y: number; width?: number };
type Graph = { cards: Card[]; links: Link[]; hasMissingReferences: boolean };

const views = [
  { id: 'organization', title: '分工图', help: '选择一个角色，查看汇报关系和负责的工单。' },
  { id: 'tasks', title: '工单顺序', help: '选择一张工单，查看它要等哪些工作，以及哪些工单需要它先完成。' },
] as const;

const cardWidth = 222;
const cardHeight = 96;
const columnGap = 68;
const rowGap = 16;
const padding = 24;

export function responsibilityTitle(node: NodeRecord) {
  return node.title?.trim() || node.role?.trim() || '未命名角色';
}

function taskTitle(task: TaskRecord) {
  return task.title?.trim() || '未命名工单';
}

function dependencyIds(task: TaskRecord) {
  return [...new Set(task.dependencies ?? [])];
}

function groupBy<T>(items: readonly T[], keyOf: (item: T) => string) {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const key = keyOf(item);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)?.push(item);
  }
  return groups;
}

// A team with a single supervisor, or many checks feeding one report,
// has one shared connection. Route it outside each column of peers.
function placeParallel(columns: string[][], width: number) {
  const joining = columns[1].length === 1;
  const hub = columns[joining ? 1 : 0][0];
  const peers = columns[joining ? 0 : 1];
  const margin = 16;
  const gutter = 32;
  const usable = width - margin * 2;
  const capacity = Math.max(1, Math.floor(usable / (164 + gutter)));
  const rows = Math.ceil(peers.length / capacity);
  const count = Math.ceil(peers.length / rows);
  const stride = Math.min(usable / count, cardWidth + gutter);
  const left = (width - stride * count) / 2;
  const height = margin * 2 + (rows + 1) * cardHeight + (rows - 1) * rowGap + 48;
  const hubWidth = Math.min(usable, cardWidth + 42);
  const points = new Map<string, Point>();
  points.set(hub, { x: (width - hubWidth) / 2, y: joining ? height - cardHeight - margin : margin, width: hubWidth });
  peers.forEach((id, index) => {
    const row = Math.floor(index / count);
    points.set(id, {
      x: left + gutter / 2 + (index % count) * stride,
      y: margin + (joining ? 0 : cardHeight + 48) + row * (cardHeight + rowGap),
      width: stride - gutter,
    });
  });
  return { points, height, width, joining, ids: columns.flat(), unresolved: new Set<string>() };
}

function parallelPath(from: Point, to: Point, joining: boolean) {
  if (joining) {
    const x = from.x + from.width!;
    return `M${x} ${from.y + cardHeight / 2} H${x + 16} V${to.y - 24} H${to.x + to.width! / 2} V${to.y - 2}`;
  }
  const y = from.y + cardHeight;
  return `M${from.x + from.width! / 2} ${y} V${y + 24} H${to.x - 16} V${to.y + cardHeight / 2} H${to.x - 2}`;
}

function placeCards(cards: Card[], links: Link[], width: number) {
  const incoming = groupBy(links, link => link.to);
  const outgoing = groupBy(links, link => link.from);
  const remaining = new Map(cards.map(card => [card.id, incoming.get(card.id)?.length ?? 0]));
  const columns: string[][] = [];
  let column = cards.filter(card => remaining.get(card.id) === 0).map(card => card.id);

  while (column.length) {
    columns.push(column);
    const next: string[] = [];
    for (const id of column) {
      remaining.delete(id);
      for (const { to } of outgoing.get(id) ?? []) {
        const count = (remaining.get(to) ?? 0) - 1;
        remaining.set(to, count);
        if (count === 0) next.push(to);
      }
    }
    column = next;
  }

  if (width >= 208 && !remaining.size && cards.length >= 6 && links.length === cards.length - 1 &&
      columns.length === 2 && columns.some(column => column.length === 1)) {
    return placeParallel(columns, width);
  }

  // Keep cycles and their downstream nodes together without implying a hierarchy inside the column.
  if (remaining.size) columns.push([...remaining.keys()]);
  const points = new Map<string, Point>();
  // Leave room above the cards for links that skip a column.
  const top = 36;
  columns.forEach((ids, x) => ids.forEach((id, y) => {
    points.set(id, { x: padding + x * (cardWidth + columnGap), y: top + y * (cardHeight + rowGap) });
  }));
  const rows = columns.reduce((max, ids) => Math.max(max, ids.length), 1);
  return {
    ids: columns.flat(), points, unresolved: new Set(remaining.keys()), joining: undefined,
    width: padding * 2 + columns.length * cardWidth + Math.max(0, columns.length - 1) * columnGap + 12,
    height: top + rows * cardHeight + (rows - 1) * rowGap + padding,
  };
}

function linkPath(from: Point, to: Point, offset: number) {
  const x = from.x + cardWidth;
  const y = from.y + cardHeight / 2;
  const endY = to.y + cardHeight / 2;
  if (to.x === from.x) {
    const rail = x + 13 + offset;
    // Distinct attachment points also make a self-reference visible.
    return `M${x} ${y - 12} H${rail} V${endY + 12} H${x + 2}`;
  }
  if (to.x - x > columnGap) {
    const rail = 9 + offset;
    return `M${x} ${y} H${x + 15 + offset} V${rail} H${to.x - 15 - offset} V${endY} H${to.x - 2}`;
  }
  const middle = (x + to.x) / 2;
  return `M${x} ${y} C${middle} ${y} ${middle} ${endY} ${to.x - 2} ${endY}`;
}

function roleStatus(status: string) {
  return status === 'ACTIVE' ? '已启用' : status;
}

function Status({ value }: { value: string }) {
  const tone = ['FAILED', 'REJECTED', 'BLOCKED'].includes(value) ? 'danger'
    : ['PENDING', 'PAUSED', 'SUSPENDED', 'NEEDS_CHANGES', 'UNVERIFIED'].includes(value) ? 'warning' : undefined;
  const label = taskState(value);
  return <span className="responsibility-map__status" data-tone={tone}>{!label || (label === value && /^[A-Z_]+$/.test(value)) ? '状态待核对' : label}</span>;
}

function Diagram({ cards, links, hasMissingReferences, available, view, selected, selectedButton, onSelect }: Graph & {
  available: boolean;
  view: View;
  selected: string | undefined;
  selectedButton: Ref<HTMLButtonElement>;
  onSelect: (id: string) => void;
}) {
  const marker = useId();
  const viewport = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const canWrap = !hasMissingReferences && cards.length >= 6 && links.length === cards.length - 1;
  useLayoutEffect(() => {
    const element = viewport.current;
    if (!element || !canWrap) return;
    const measure = () => setWidth(element.clientWidth);
    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [canWrap]);
  const layout = useMemo(() => links.length ? placeCards(cards, links, canWrap ? width : 0) : undefined,
    [cards, links, canWrap, width]);
  const indexed = new Map(cards.map(card => [card.id, card]));
  const ids = layout?.ids ?? cards.map(card => card.id);
  const edges = links.map((link, index) => ({ ...link, offset: index % 5 * 4 }));
  const isHighlighted = (link: Link) => link.from === selected || link.to === selected;

  if (!cards.length) {
    const label = view === 'organization' ? '团队角色' : '工单';
    return <p className="responsibility-map__empty">{available ? `尚未生成${label}。` : `${label}暂不可用。`}</p>;
  }

  const parallel = layout?.joining !== undefined;
  let legend = view === 'organization' ? '上级指向下属' : '从先做的工单指向后做的工单';
  if (parallel) {
    if (view === 'organization') legend = `${links.length} 位成员向同一位负责人汇报`;
    else legend = layout.joining ? `先完成 ${links.length} 张工单，再开始最后一张`
      : `先完成第一张工单，再开始其余 ${links.length} 张`;
  }

  const peers = !layout && view === 'organization' && ids.length > 1;
  const summary = view === 'organization' ? `${cards.length} 个角色` : `${cards.length} 张工单`;
  return <>
    <div className="responsibility-map__diagram-meta">
      <strong>{summary}</strong>
      {layout && <span className="responsibility-map__legend">
        {!parallel && <i aria-hidden="true" />}{legend}
      </span>}
      {hasMissingReferences ? <span>{view === 'organization' ? '有上级记录缺失' : '有前置工单记录缺失'}</span>
        : !layout && <span>{view === 'organization' ? '这些角色同属本项目，未记录上下级' : '没有工单需要等其他工单完成'}</span>}
      {Boolean(layout?.unresolved.size) && <span className="responsibility-map__cycle">检测到循环关系</span>}
    </div>
    <div ref={viewport} className="responsibility-map__viewport" data-scroll={layout || cards.length > 12 ? true : undefined}>
      <div className="responsibility-map__canvas" data-peers={peers || undefined} data-parallel={parallel || undefined} data-connected={Boolean(layout)} style={layout && { width: layout.width, height: layout.height }}>
        {peers && <div className="responsibility-map__team">
          <svg aria-hidden="true" width="24" height="20" viewBox="0 0 24 20" fill="currentColor">
            <circle cx="12" cy="5" r="4" /><path d="M5 19v-2a7 7 0 0 1 14 0v2z" />
            <circle cx="3" cy="8" r="2.6" /><circle cx="21" cy="8" r="2.6" />
            <path d="M0 17v-2a4 4 0 0 1 5-3L3 17zM24 17v-2a4 4 0 0 0-5-3l2 5z" />
          </svg>
          项目团队
        </div>}
        {layout && <svg aria-hidden="true" className="responsibility-map__wires" width={layout.width} height={layout.height}>
          <defs>{[false, true].map(active => <marker key={String(active)} id={`${marker}-${active}`} markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
            <path className="responsibility-map__arrow" data-selected={active} d="M0 0 L7 3.5 L0 7 Z" />
          </marker>)}</defs>
          {[...edges.filter(link => !isHighlighted(link)), ...edges.filter(isHighlighted)].map(link => {
            const from = layout.points.get(link.from);
            const to = layout.points.get(link.to);
            if (!from || !to) return null;
            const highlighted = isHighlighted(link);
            return <path key={JSON.stringify([link.from, link.to])} className="responsibility-map__wire"
              data-from={link.from} data-to={link.to} data-selected={highlighted}
              d={layout.joining === undefined ? linkPath(from, to, link.offset) : parallelPath(from, to, layout.joining)} markerEnd={`url(#${marker}-${highlighted})`} />;
          })}
        </svg>}
        <ul className="responsibility-map__cards" aria-label={view === 'organization' ? '团队角色列表' : '工单列表'} role="list">
          {ids.map((id, index) => {
            const card = indexed.get(id);
            if (!card) return null;
            const point = layout?.points.get(id);
            const active = id === selected;
            const nameId = `${marker}-name-${index}`;
            const captionId = `${marker}-caption-${index}`;
            return <li key={id} style={point && { left: point.x, top: point.y, width: point.width ?? cardWidth, height: cardHeight }}>
              <button ref={active ? selectedButton : undefined} className="responsibility-map__card" type="button"
                aria-pressed={active} aria-labelledby={nameId} aria-describedby={captionId} onClick={() => onSelect(id)} title={card.title}>
                <strong id={nameId}>{card.title}</strong>
                <span className="responsibility-map__card-meta" id={captionId}>
                  <Status value={view === 'organization' ? roleStatus(card.status) : card.status} />
                  {card.caption && <small>{card.caption}</small>}
                </span>
              </button>
            </li>;
          })}
        </ul>
      </div>
    </div>
  </>;
}

function Related({ name, status, onClick }: { name: string; status?: string; onClick?: () => void }) {
  if (!onClick && status) return <span>{name} <Status value={status} /></span>;
  return onClick ? <button className="responsibility-map__relation" type="button" onClick={onClick}>
    <span>{name}</span>{status && <Status value={status} />}<i aria-hidden="true">↗</i>
  </button> : <span className="responsibility-map__unavailable">{name}</span>;
}

function Details({ id, node, task, nodeById, taskById, childrenByParent, tasksByOwner, tasksByDependency, nodesAvailable, tasksAvailable, open, focused }: {
  id: string;
  node?: NodeRecord;
  task?: TaskRecord;
  nodeById: Map<string, NodeRecord>;
  taskById: Map<string, TaskRecord>;
  childrenByParent: Map<string, NodeRecord[]>;
  tasksByOwner: Map<string, TaskRecord[]>;
  tasksByDependency: Map<string, TaskRecord[]>;
  nodesAvailable: boolean;
  tasksAvailable: boolean;
  open?: (view: View, target: string) => void;
  focused?: boolean;
}) {
  const nodeReference = (reference: string, missing: string) => {
    const item = nodeById.get(reference);
    return item ? <Related name={responsibilityTitle(item)} status={roleStatus(item.status)} onClick={open && (() => open('organization', reference))} />
      : <Related name={nodesAvailable ? missing : '负责角色暂不可用'} />;
  };
  const taskReference = (reference: string) => {
    const item = taskById.get(reference);
    return item ? <Related name={taskTitle(item)} status={item.status} onClick={open && (() => open('tasks', reference))} />
      : <Related name="前置工单记录缺失" />;
  };

  if (node) {
    const children = childrenByParent.get(node.node_id) ?? [];
    const orders = tasksByOwner.get(node.node_id) ?? [];
    const currentChildren = focused ? children.filter(openOrdinaryRole) : children;
    const currentOrders = focused ? orders.filter(openOrdinaryTask) : orders;
    const pastChildren = focused ? children.filter(child => !openOrdinaryRole(child)) : [];
    const pastOrders = focused ? orders.filter(order => !openOrdinaryTask(order)) : [];
    return <section className="responsibility-map__details" aria-labelledby={id}>
      <h2 id={id}>{`角色详情 · ${responsibilityTitle(node)}`}</h2>
      {node.description?.trim() && <p className="responsibility-map__description">{node.description}</p>}
      <div className="responsibility-map__detail-grid">
        <div>
          <h3>汇报关系</h3>
          {node.parent_node_id ? nodeReference(node.parent_node_id, '上级记录缺失') : <p>未登记上级</p>}
          {currentChildren.length > 0 && <><h3>直接下属</h3><ul>{currentChildren.map(child => <li key={child.node_id}>{nodeReference(child.node_id, '下属记录缺失')}</li>)}</ul></>}
        </div>
        <div>
          <h3>负责工单</h3>
          {currentOrders.length ? <ul>{currentOrders.map(item => <li key={item.task_id}>{taskReference(item.task_id)}</li>)}</ul>
            : <p>{tasksAvailable ? '暂无负责工单' : '负责工单暂不可用'}</p>}
        </div>
      </div>
      {(pastChildren.length > 0 || pastOrders.length > 0) && <details className="responsibility-map__technical">
        <summary>历史关联记录（只读）</summary>
        <ul>
          {pastChildren.map(child => <li key={'role-' + child.node_id}>
            <Related name={responsibilityTitle(child)} status={roleStatus(child.status)} /> <code>{child.node_id}</code>
          </li>)}
          {pastOrders.map(order => <li key={'order-' + order.task_id}>
            <Related name={taskTitle(order)} status={order.status} /> <code>{order.task_id}</code>
          </li>)}
        </ul>
      </details>}
      <details className="responsibility-map__technical">
        <summary>技术详情</summary>
        <dl>
          <dt>角色编号</dt><dd><code>{node.node_id}</code></dd>
          {node.role && <><dt>角色代码</dt><dd><code>{node.role}</code></dd></>}
          {node.parent_node_id && <><dt>上级角色编号</dt><dd><code>{node.parent_node_id}</code></dd></>}
          <dt>角色状态</dt><dd><code>{node.status}</code></dd>
          {node.version != null && <><dt>记录版本</dt><dd><code>{node.version}</code></dd></>}
        </dl>
      </details>
    </section>;
  }

  if (task) {
    const inputs = dependencyIds(task);
    const outputs = tasksByDependency.get(task.task_id) ?? [];
    return <section className="responsibility-map__details" aria-labelledby={id}>
      <h2 id={id}>{`工单详情 · ${taskTitle(task)}`}</h2>
      {task.description?.trim() && <p className="responsibility-map__description">{task.description}</p>}
      <div className="responsibility-map__detail-grid">
        <div>
          <h3>谁负责</h3>
          {task.node_id ? nodeReference(task.node_id, '负责角色记录缺失') : <p>未指定负责角色</p>}
        </div>
        <div>
          <h3>需要先完成的工单</h3>
          {inputs.length ? <ul>{inputs.map(input => <li key={input}>{taskReference(input)}</li>)}</ul> : <p>无需等待其他工单</p>}
          {outputs.length > 0 && <><h3>等这项工作完成的工单</h3><ul>{outputs.map(output => <li key={output.task_id}>{taskReference(output.task_id)}</li>)}</ul></>}
        </div>
      </div>
      <details className="responsibility-map__technical">
        <summary>技术详情</summary>
        <dl>
          <dt>工单编号</dt><dd><code>{task.task_id}</code></dd>
          {task.node_id && <><dt>负责角色编号</dt><dd><code>{task.node_id}</code></dd></>}
          {inputs.length > 0 && <><dt>前置工单编号</dt><dd>{inputs.map(input => <code key={input}>{input}</code>)}</dd></>}
          <dt>工单状态</dt><dd><code>{task.status}</code></dd>
        </dl>
      </details>
    </section>;
  }

  return null;
}

export default function ResponsibilityMap({ nodes, tasks, focusRole }: {
  nodes: NodeRecord[] | undefined; tasks: TaskRecord[] | undefined; focusRole?: string;
}) {
  const id = useId();
  const [view, setView] = useState<View>(() => nodes?.length || tasks === undefined ? 'organization' : 'tasks');
  const [selection, setSelection] = useState<Partial<Record<View, string>>>({});
  const selectedButton = useRef<HTMLButtonElement>(null);
  const focusCard = useRef(false);
  const records = useMemo(() => {
    const nodeById = new Map(nodes?.map(node => [node.node_id, node]));
    const taskById = new Map(tasks?.map(task => [task.task_id, task]));
    const childrenByParent = groupBy((nodes ?? []).filter(node => node.parent_node_id), node => node.parent_node_id!);
    const tasksByOwner = groupBy((tasks ?? []).filter(task => task.node_id), task => task.node_id!);
    const tasksByDependency = new Map<string, TaskRecord[]>();
    const organization: Graph = { cards: [], links: [], hasMissingReferences: false };
    const work: Graph = { cards: [], links: [], hasMissingReferences: false };

    for (const node of nodeById.values()) {
      const count = tasksByOwner.get(node.node_id)?.length ?? 0;
      organization.cards.push({ id: node.node_id, title: responsibilityTitle(node), status: node.status, caption: tasks && `${count} 张工单` });
      if (!node.parent_node_id) continue;
      if (nodeById.has(node.parent_node_id)) {
        organization.links.push({ from: node.parent_node_id, to: node.node_id });
      } else {
        organization.hasMissingReferences = true;
      }
    }
    for (const task of taskById.values()) {
      const owner = task.node_id ? nodeById.get(task.node_id) : undefined;
      work.cards.push({ id: task.task_id, title: taskTitle(task), status: task.status, caption: owner ? responsibilityTitle(owner) : undefined });
      for (const from of dependencyIds(task)) {
        if (!taskById.has(from)) {
          work.hasMissingReferences = true;
          continue;
        }
        work.links.push({ from, to: task.task_id });
        if (!tasksByDependency.has(from)) tasksByDependency.set(from, []);
        tasksByDependency.get(from)?.push(task);
      }
    }
    return { nodeById, taskById, childrenByParent, tasksByOwner, tasksByDependency, organization, tasks: work };
  }, [nodes, tasks]);
  const { cards, links } = records[view];
  const current = selection[view];
  const destinations = new Set(links.map(link => link.to));
  const selected = cards.find(card => card.id === current)?.id
    ?? cards.find(card => !destinations.has(card.id))?.id ?? cards[0]?.id;

  useLayoutEffect(() => {
    if (!focusCard.current) return;
    focusCard.current = false;
    selectedButton.current?.focus();
  }, [view, selected]);

  if (focusRole) return <Details {...records} focused id={`${id}-details`} node={records.nodeById.get(focusRole)}
    nodesAvailable={nodes !== undefined} tasksAvailable={tasks !== undefined} />;

  const select = (next: View, target: string) => setSelection(previous => ({ ...previous, [next]: target }));
  const open = (next: View, target: string) => {
    if (next === view && target === selected) {
      selectedButton.current?.focus();
      return;
    }
    focusCard.current = true;
    select(next, target);
    setView(next);
  };

  function handleTabKey(event: KeyboardEvent<HTMLButtonElement>) {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' || (event.key !== 'End' && view === 'tasks') ? 'organization' : 'tasks';
    setView(next);
    event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`[data-view="${next}"]`)?.focus();
  }

  return <section className="responsibility-map" aria-label="团队分工与工单关系">
    <div className="responsibility-map__tabs" role="tablist" aria-label="关系图视图">
      {views.map(({ id: name, title }) => <button key={name} className="responsibility-map__tab" type="button" role="tab"
        id={`${id}-${name}-tab`} data-view={name} aria-selected={view === name} aria-controls={`${id}-${name}-panel`}
        tabIndex={view === name ? 0 : -1} onClick={() => setView(name)} onKeyDown={handleTabKey}>{title}</button>)}
    </div>
    {views.map(({ id: name, help }) => <div key={name} role="tabpanel" id={`${id}-${name}-panel`}
      aria-labelledby={`${id}-${name}-tab`} hidden={view !== name}>
      {view === name && <>
        <p className="responsibility-map__help">{help}</p>
        <Diagram {...records[view]} view={view} available={view === 'organization' ? nodes !== undefined : tasks !== undefined}
          selected={selected} selectedButton={selectedButton} onSelect={target => select(view, target)} />
        <Details {...records} key={selected} id={`${id}-details`} node={view === 'organization' && selected ? records.nodeById.get(selected) : undefined}
          task={view === 'tasks' && selected ? records.taskById.get(selected) : undefined}
          nodesAvailable={nodes !== undefined} tasksAvailable={tasks !== undefined} open={open} />
      </>}
    </div>)}
  </section>;
}
