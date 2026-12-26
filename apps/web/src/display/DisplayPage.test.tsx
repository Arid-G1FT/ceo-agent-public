// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import DisplayPage from './DisplayPage';
import { WarroomNavigation, WarroomShell } from './WarroomShell';
import { readFile, readProjects, type FileData } from '../office/records';

vi.mock('../office/records',async(importOriginal)=>({
  ...await importOriginal<typeof import('../office/records')>(),
  readProjects:vi.fn(async()=>[]),
  readFile:vi.fn(),
}));

it('names the pending count for keyboard and screen reader navigation',()=>{
  const view=render(<MemoryRouter><WarroomNavigation pending={3}/></MemoryRouter>);
  const decision=screen.getByRole('link',{name:/待我决策/});
  const label=decision.getAttribute('aria-label');
  view.unmount();
  expect(label).toContain('3 条待决策');
});

it('uses one command bar and one live drawing surface, with local motion controls',async()=>{
  sessionStorage.setItem('ceo-warroom-theme','ops-dark');
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  const frame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
  expect(screen.queryByRole('button',{name:/DEMO/})).toBeNull();
  expect(frame.getAttribute('sandbox')).toBe('allow-scripts');
  expect(screen.queryByLabelText('工作台主题')).toBeNull();
  expect(screen.queryByRole('link',{name:/办公室/})).toBeNull();
  expect(screen.getByRole('link',{name:/组织与责任/})).toBeTruthy();
  expect(frame.closest('.warroom-shell')?.getAttribute('data-warroom-theme')).toBe('spider');
  expect(frame.srcdoc).not.toMatch(/host-ops|tpl-ops|data-series-pick|id="picker"/);
  sessionStorage.removeItem('ceo-warroom-theme');
  expect(frame.srcdoc).toContain('data-mode="kernel"');
  expect(screen.getByRole('navigation',{name:'主导航'}).closest('header')).toBeTruthy();
  expect(screen.getByText('CEO Agent')).toBeTruthy();
  const send=vi.spyOn(frame.contentWindow!,'postMessage');
  fireEvent.click(screen.getByRole('button',{name:'暂停动画'}));
  await waitFor(()=>expect(send).toHaveBeenCalledWith({type:'ceo-display-motion',paused:true},'*'));
  expect(screen.getByRole('button',{name:'继续动画'}).getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByRole('button',{name:'全部记录'}).hasAttribute('disabled')).toBe(true);
  await waitFor(()=>expect(screen.getByRole('status').textContent).toBe('暂无项目'));
  fireEvent.click(screen.getByRole('button',{name:'全屏'}));
  await screen.findByRole('button',{name:'退出全屏'});
  const exit={type:'ceo-display-escape'};
  fireEvent(window,new MessageEvent('message',{source:window,origin:'null',data:exit}));
  expect(screen.getByRole('button',{name:'退出全屏'})).toBeTruthy();
  fireEvent(window,new MessageEvent('message',{source:frame.contentWindow,origin:'null',data:exit}));
  expect(screen.getByRole('button',{name:'全屏'})).toBeTruthy();
  view.unmount();
  client.clear();
});

it('keeps decorative wheel marks free of generated usage figures',async()=>{
  const wheel=(await import('./cyberdaddy-v2.js?raw')).default;
  expect(wheel.includes('labelVal(')).toBe(false);
});

it('puts a member’s responsibilities and current work before optional technical records',async()=>{
  const checked='2026-12-22T11:00:00Z';
  const file={
    project:{project_id:'p1',title:'示例项目',status:'ACTIVE'}, checked,
    nodes:[{node_id:'n1',title:'林工',runtime_profile:'workflow_worker'}],
    tasks:[{task_id:'t1',project_id:'p1',node_id:'n1',title:'更新项目说明',status:'BLOCKED',
      wait_reason:'private-wait-reason',archived:false,verifiedAcceptance:false,runs:[]}],
    events:[{event_id:'e1',project_id:'p1',event_type:'UNRECOGNIZED_EVENT',created_at:checked,
      payload:{secret:'private-event-data'}}],
    decisions:[],earlierNodes:[],artifacts:[],
  } as unknown as FileData;
  vi.mocked(readProjects).mockResolvedValue([file.project]);
  vi.mocked(readFile).mockResolvedValue(file);
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display?project=p1']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  try {
    const dialog=view.container.querySelector('dialog')!;
    Object.defineProperties(dialog,{
      showModal:{value:()=>dialog.setAttribute('open','')},
      close:{value:()=>dialog.removeAttribute('open')},
    });
    const frame=screen.getByTitle('项目作战室画布') as HTMLIFrameElement;
    const select=(kind:string,id:string)=>fireEvent(window,new MessageEvent('message',{
      source:frame.contentWindow,origin:'null',data:{type:'ceo-display-select',kind,id},
    }));
    await waitFor(()=>expect(screen.getByRole('status').textContent).toContain('项目记录已更新'));
    select('agent','n1');
    const record=within(await screen.findByRole('dialog',{name:'项目记录'}));
    expect(record.getAllByRole('heading').map(el=>el.textContent)).toEqual(['林工','负责什么','工单进展','卡在哪一步','接下来可以查看']);
    expect(record.getByText(/负责完成分到自己的工单/)).toBeTruthy();
    expect(record.getByText('分到 1 件，已验收 0 件')).toBeTruthy();
    expect(record.getByText('工单遇到阻碍，可以在工单中查看原因。')).toBeTruthy();
    const technical=()=>dialog.querySelector<HTMLDetailsElement>('.display-record-technical')!;
    expect(technical().open).toBe(false);
    expect(within(technical()).getByText('workflow_worker')).toBeTruthy();
    expect(dialog.textContent).not.toContain('private-wait-reason');
    technical().open=true;
    fireEvent.click(record.getByRole('button',{name:/更新项目说明.*遇到阻碍/}));
    expect(record.getByRole('heading',{name:'更新项目说明'})).toBeTruthy();
    expect(record.getByText('暂无已核实的验收结果')).toBeTruthy();
    expect(record.getByRole('link',{name:'打开完整工单'}).getAttribute('href')).toBe('/briefing?project=p1&task=t1');
    expect(record.getByRole('link',{name:'待我决策'}).getAttribute('href')).toBe('/decisions?project=p1');
    expect(technical().open).toBe(false);
    expect(within(technical()).getByText('t1')).toBeTruthy();
    select('event','e1');
    expect(record.getByRole('heading',{name:'项目动态更新'})).toBeTruthy();
    expect(technical().open).toBe(false);
    expect(within(technical()).getByText('UNRECOGNIZED_EVENT')).toBeTruthy();
    expect(dialog.textContent).not.toContain('private-event-data');
  } finally {
    view.unmount();
    client.clear();
    vi.mocked(readProjects).mockResolvedValue([]);
    vi.mocked(readFile).mockReset();
  }
});
