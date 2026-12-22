// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import App from './App';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
it('makes the persistent coordinator the chat entry while keeping advanced project creation', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify([]), { status: 200 })));
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter initialEntries={['/chat']}><App /></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText('chief-of-staff')).toBeTruthy();
  expect(screen.getByLabelText('发送消息')).toBeTruthy();
  expect(screen.queryByLabelText(/目标 必填/)).toBeNull();
  expect(screen.getByRole('link', { name: '高级项目创建' }).getAttribute('href')).toBe('/projects/new');
});
