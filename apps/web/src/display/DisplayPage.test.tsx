// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import DisplayPage from './DisplayPage';
import { WarroomNavigation, WarroomShell } from './WarroomShell';

vi.mock('../office/records',()=>({readProjects:async()=>[],inaccessible:()=>false}));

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
  const frame=screen.getByTitle('Cyber Daddy v2 Kernel read-only display') as HTMLIFrameElement;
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
