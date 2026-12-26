// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import DisplayPage from './DisplayPage';
import { WarroomShell } from './WarroomShell';

vi.mock('../office/records',()=>({readProjects:async()=>[],inaccessible:()=>false}));

it('uses one command bar and one live drawing surface, with local motion controls',async()=>{
  const client=new QueryClient();
  const view=render(<MemoryRouter initialEntries={['/workspace/display']}>
    <QueryClientProvider client={client}><WarroomShell><DisplayPage/></WarroomShell></QueryClientProvider>
  </MemoryRouter>);
  const frame=screen.getByTitle('Cyber Daddy v2 Kernel read-only display') as HTMLIFrameElement;
  expect(screen.queryByRole('button',{name:/DEMO/})).toBeNull();
  expect(frame.getAttribute('sandbox')).toBe('allow-scripts');
  expect(frame.srcdoc).toContain('data-mode="kernel"');
  expect(screen.getByRole('navigation',{name:'主导航'}).closest('header')).toBeTruthy();
  expect(screen.getByText('CEO Agent')).toBeTruthy();
  const send=vi.spyOn(frame.contentWindow!,'postMessage');
  fireEvent.click(screen.getByRole('button',{name:'暂停动画'}));
  await waitFor(()=>expect(send).toHaveBeenCalledWith({type:'ceo-display-motion',paused:true},'*'));
  expect(screen.getByRole('button',{name:'继续动画'}).getAttribute('aria-pressed')).toBe('true');
  expect(screen.getByRole('button',{name:'全部记录'}).hasAttribute('disabled')).toBe(true);
  await waitFor(()=>expect(screen.getByRole('status').textContent).toBe('暂无项目'));
  view.unmount();
  client.clear();
});
