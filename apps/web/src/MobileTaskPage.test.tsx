// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import MobileTaskPage from './MobileTaskPage';

afterEach(() => { cleanup(); vi.restoreAllMocks(); sessionStorage.clear(); vi.unstubAllGlobals(); });

it('shows a recoverable message instead of a blank page when the browser blocks session storage', () => {
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new DOMException('blocked', 'SecurityError'); });
  const request = vi.fn();
  vi.stubGlobal('fetch', request);
  expect(() => render(<MobileTaskPage />)).not.toThrow();
  expect(screen.getByRole('alert').textContent).toContain('会话存储');
  expect(screen.getByRole('link', { name: '重新加载' })).toBeTruthy();
  expect(screen.queryByLabelText('配对码')).toBeNull();
  expect(request).not.toHaveBeenCalled();
});

it('pairs, reads the scoped task, confirms the displayed version and recovers its receipt', async () => {
  const token = 'synthetic-local-session';
  const task = { task_id: 'test-task', title: '核对测试任务', status: 'READY', description: '指定任务的说明' };
  const etag = '"abc"';
  let confirmed = false;
  const receipt = { receipt_id: 'saved-receipt', confirmed_at: '2026-11-18T03:00:00Z', task_id: task.task_id, etag };
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const headers = new Headers(init?.headers);
    if (path === '/api/mobile/pair') {
      expect(JSON.parse(String(init?.body))).toEqual({ code: 'one-use-code' });
      return Promise.resolve(Response.json({ token, device_id: 'test-device' }));
    }
    expect(headers.get('X-Device-Token')).toBe(token);
    if (path === '/api/mobile/task/confirm') {
      expect(headers.get('If-Match')).toBe(etag);
      expect(headers.get('Idempotency-Key')).toMatch(/^[a-f0-9-]{36}$/);
      confirmed = true;
      return Promise.resolve(Response.json(receipt));
    }
    expect(path).toBe('/api/mobile/task');
    return Promise.resolve(Response.json({ task, etag, confirmation: confirmed ? receipt : null }));
  });
  vi.stubGlobal('fetch', fetchMock);
  sessionStorage.setItem('ceo-agent-device-token', 'separate-console-session');
  const view = render(<MobileTaskPage />);
  fireEvent.change(screen.getByLabelText('配对码'), { target: { value: 'one-use-code' } });
  fireEvent.click(screen.getByRole('button', { name: '配对此设备' }));
  expect(await screen.findByRole('heading', { name: task.title })).toBeTruthy();
  expect(screen.getByText(task.description)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '确认已阅' }));
  expect(await screen.findByText(receipt.receipt_id)).toBeTruthy();
  view.unmount();
  render(<MobileTaskPage />);
  expect(await screen.findByText(receipt.receipt_id)).toBeTruthy();
  expect(screen.queryByRole('button', { name: '确认已阅' })).toBeNull();
  expect(sessionStorage.getItem('ceo-agent-device-token')).toBe('separate-console-session');
  expect(document.body.textContent).not.toContain(token);
});

it('discards an expired mobile session and returns to pairing', async () => {
  sessionStorage.setItem('ceo-agent-mobile-token', 'expired');
  vi.stubGlobal('fetch', () => Promise.resolve(Response.json({ detail: 'expired' }, { status: 401 })));
  render(<MobileTaskPage />);
  await screen.findByLabelText('配对码');
  await waitFor(() => expect(sessionStorage.getItem('ceo-agent-mobile-token')).toBeNull());
});

it('opens the paired cloud report and clears it when changing device pairing', async () => {
  sessionStorage.setItem('ceo-agent-mobile-token', 'test-phone');
  const report = { run_id: 'run-1', artifact_id: 'report-1', sha256: 'a'.repeat(64),
    data_cutoff: '2026-11-18T12:00:00Z', tasks: 12, trusted_deliveries: 4, in_progress: 5,
    blocked: 3, pending_decisions: 2, review_note: '未经人工抽验' };
  vi.stubGlobal('fetch', (path: string, options: RequestInit) => {
    expect(new Headers(options.headers).get('X-Device-Token')).toBe('test-phone');
    return Promise.resolve(Response.json(path === '/api/mobile/task/report' ? report : {
      task: { title: '研究任务', task_id: 't', status: 'READY', description: '' }, etag: '"abc"',
      confirmation: null, report_available: true,
    }));
  });
  render(<MobileTaskPage />);
  fireEvent.click(await screen.findByRole('button', { name: '查看云端简报' }));
  expect(await screen.findByText(report.sha256)).toBeTruthy();
  expect(screen.getByText('未经人工抽验')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: '重新配对' }));
  expect(screen.queryByText(report.sha256)).toBeNull();
  expect(await screen.findByLabelText('配对码')).toBeTruthy();
});
