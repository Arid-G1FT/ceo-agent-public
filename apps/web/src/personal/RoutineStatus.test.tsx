// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { PersonalAgentPage } from './PersonalAgentPage';

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input).replace('/api/v2/coordinator', '');
    let result: unknown = {};
    if (url === '/status') result = { provider_status: 'UNCONFIGURED' };
    if (url === '/sessions') result = { session_id: 'web-local' };
    if (url === '/profile') result = { timezone: 'Asia/Shanghai', proactive_mode: 'assist' };
    if (url === '/threads?session_id=web-local') result = { items: [{ thread_id: 'thread-live', title: '持续对话' }] };
    if (url === '/threads/thread-live') result = { messages: [] };
    if (url === '/briefing') result = {
      projects: [], open_items: [], decisions: [], routines: [], deliveries: [], reports: [], review_note: '未经人工抽验',
      pending_triggers: [{ trigger_id: 'trigger-waiting', source_id: 'schedule-real', kind: 'schedule', gate: 'PASS', semantic_status: 'HOST_ASSESSMENT_REQUIRED', waiting_status: 'WAITING_HOST' }],
      routine_reports: [{ message_id: 'report-real', role: 'assistant', content: '来自宿主的实际应用内报告', source_trigger_id: 'trigger-reported', source_session_id: 'host-source-real', source_refs: [{ type: 'kernel_project', project_id: 'p-real' }] }],
    };
    return new Response(JSON.stringify(result), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }));
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('distinguishes waiting host assessment from a completed real report and its sources', async () => {
  render(<PersonalAgentPage />);
  expect(await screen.findByText('等待应用处理')).toBeTruthy();
  expect(screen.getByText('已汇报')).toBeTruthy();
  expect(screen.getByText('来自宿主的实际应用内报告')).toBeTruthy();
  expect(screen.getByText(/host-source-real/).closest('details')?.open).toBe(false);
  expect(screen.getByText(/trigger-waiting/).closest('details')?.open).toBe(false);
  expect(screen.getByText(/trigger-reported/)).toBeTruthy();
  expect(screen.getByText(/p-real/)).toBeTruthy();
  expect(screen.queryByRole('button', { name: /发送提醒|自动处理/ })).toBeNull();
});
