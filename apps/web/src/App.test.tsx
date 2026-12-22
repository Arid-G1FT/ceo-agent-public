// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import App from './App';

class EventSourceStub {
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  close() {}
}

vi.stubGlobal('EventSource', EventSourceStub);
vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
  const url = String(input);
  let body: unknown = [];
  if (url === '/api/v1/projects') body = [];
  if (url === '/api/v1/provider/status') body = { provider: 'kimi-code', mode: 'real' };
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }));
}));

function renderApp(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></QueryClientProvider>);
}

afterEach(cleanup);

describe('four console entries', () => {
  it.each([
    ['/chat', '从目标开始。'],
    ['/briefing', '先从一个目标开始'],
    ['/decisions', '待我决策'],
    ['/delivery', '可信交付'],
  ])('renders %s without static business records', async (path, heading) => {
    renderApp(path);
    expect(await screen.findByRole('heading', { name: heading, level: 1 })).toBeTruthy();
  });
});
