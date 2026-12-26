import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

// These helpers create records through the real local HTTP API, never through fixtures.
async function createProject(request: import('@playwright/test').APIRequestContext, title: string) {
  const response = await request.post('http://127.0.0.1:8000/api/v1/projects', { data: { title, goal: '验证控制台真实业务闭环', expected_deliverables: ['可审计交付物'] } });
  expect(response.status()).toBe(201);
  return (await response.json()).project_id as string;
}

async function createAttempt(request: import('@playwright/test').APIRequestContext, projectId: string) {
  const plan = await request.post(`http://127.0.0.1:8000/api/v1/projects/${projectId}/plan`, { data: {} });
  expect(plan.status()).toBe(201);
  const task = (await plan.json()).tasks[0];
  const response = await request.post(`http://127.0.0.1:8000/api/v1/tasks/${task.task_id}/attempts`, { data: { provider: 'fake' } });
  expect(response.status()).toBe(201);
  return { task, attempt: await response.json() };
}

async function openProject(page: Page, path: string, projectId: string) {
  await page.goto(`${path}?project=${projectId}`);
  await expect(page.getByLabel('当前项目')).toHaveValue(projectId);
}

// Run against the real local control plane. No route interception or fixture data.
test('four entries render real API states', async ({ page }) => {
  const failures: string[] = [];
  page.on('response', (response) => {
    if (response.url().includes('/api/') && response.status() >= 500) failures.push(`${response.status()} ${response.url()}`);
  });
  for (const [path, heading] of [['/chat', '从目标开始。'], ['/briefing', /项目简报|先从一个目标开始|M5/], ['/decisions', '待我决定'], ['/delivery', '可信交付']] as const) {
    await page.goto(path);
    await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible();
  }
  expect(failures).toEqual([]);
});

for (const width of [375, 768, 1024, 1440]) {
  test(`no horizontal overflow at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    for (const path of ['/chat', '/briefing', '/decisions', '/delivery']) {
      await page.goto(path);
      await page.waitForLoadState('networkidle');
      const dimensions = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }));
      expect(dimensions.scroll, `${path} at ${width}px`).toBeLessThanOrEqual(dimensions.client);
      await page.screenshot({ path: `evidence/${path.slice(1)}-${width}.png`, fullPage: true });
    }
  });
}

test('keyboard navigation and reduced motion', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto('/chat');
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: '跳到主要内容' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('#main-content')).toBeFocused();
  const animation = await page.locator('.loader').count() ? await page.locator('.loader').first().evaluate((el) => getComputedStyle(el).animationDuration) : '0.00001s';
  expect(['0s', '0.00001s', '1e-05s']).toContain(animation);
});

test('real project, task, attempt and artifact render through the API', async ({ page, request }) => {
  const projectId = await createProject(request, 'M5 真实业务闭环');
  const { task, attempt } = await createAttempt(request, projectId);
  await openProject(page, '/briefing', projectId);
  await expect(page.getByRole('heading', { name: 'M5 真实业务闭环', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: /Deliver goal/ })).toBeVisible();
  await expect(page.getByText('第 1 次执行', { exact: true })).toBeVisible();
  await expect(page.getByText(attempt.attempt_id, { exact: true }).first()).toBeHidden();
  await page.getByRole('button', { name: '校验并附证据' }).click();
  await expect(page.getByRole('button', { name: '请 Kimi 复核' })).toBeEnabled();
  await openProject(page, '/delivery', projectId);
  await expect(page.getByRole('heading', { name: task.title, level: 2, exact: true })).toBeVisible();
  await expect(page.locator('.hash-block code')).toBeHidden();
  const filename = page.getByText(task.title + '.fake.txt', { exact: true });
  await expect(filename).toBeHidden();
  await page.getByText('查看核对记录', { exact: true }).click();
  await expect(filename).toBeVisible();
  await expect(page.locator('.hash-block code')).toHaveText(/^[a-f0-9]{64}$/);
  await expect(page.getByText(attempt.attempt_id, { exact: true })).toBeVisible();
  await page.screenshot({ path: 'evidence/real-delivery.png', fullPage: true });
});

test('decision approval and duplicate conflict use real server state', async ({ page, request }) => {
  const projectId = await createProject(request, 'M5 审批冲突');
  const { attempt } = await createAttempt(request, projectId);
  const created = await request.post('http://127.0.0.1:8000/api/v1/decisions', { data: {
    project_id: projectId, attempt_id: attempt.attempt_id,
    requested_action: { title: '恢复本地模拟任务', reason: '验证审批与冲突', capability: 'provider.resume', resource_path: `project/${projectId}`, contract_version: '1.0', params: { answer: 'continue' } },
  } });
  expect(created.status()).toBe(201);
  const decision = await created.json();
  await openProject(page, '/decisions', projectId);
  await expect(page.getByRole('heading', { name: '恢复本地模拟任务', exact: true })).toBeVisible();
  await page.getByRole('button', { name: '批准并恢复' }).click();
  await expect(page.getByText('此决策已处理（已批准），当前为只读状态。')).toBeVisible();
  const duplicate = await request.post(`http://127.0.0.1:8000/api/v1/decisions/${decision.decision_id}/approve`, { data: {} });
  expect(duplicate.status()).toBe(409);
  await page.reload();
  await expect(page.getByRole('button', { name: '批准并恢复' })).toHaveCount(0);
  await page.screenshot({ path: 'evidence/real-decision-approved.png', fullPage: true });
});

test('loading state is visible while the real API request is pending', async ({ page, request }) => {
  const projectId = await createProject(request, 'M5 加载状态');
  await page.goto(`/decisions?project=${projectId}`);
  await expect(page.getByRole('status').filter({ hasText: '正在读取本地服务' })).toBeVisible();
  await expect(page.getByText('没有待处理决策', { exact: true })).toBeVisible();
});

test('real 404 error, retry, and SSE reconnect recover without fixtures', async ({ page, request }) => {
  const projectId = await createProject(request, 'M5 断线恢复');
  await createAttempt(request, projectId);
  await openProject(page, '/briefing', projectId);
  await expect(page.getByText('实时更新已连接', { exact: false })).toBeVisible();
  await page.context().setOffline(true);
  await expect(page.getByRole('status').filter({ hasText: '实时事件连接已中断' })).toBeVisible({ timeout: 15000 });
  await page.context().setOffline(false);
  await expect(page.getByText('实时更新已连接', { exact: false })).toBeVisible({ timeout: 15000 });
  const missing = await request.get('http://127.0.0.1:8000/api/v1/projects/not-a-project');
  expect(missing.status()).toBe(404);
  await page.goto('/briefing?project=not-a-project');
  await expect(page.getByRole('alert').filter({ hasText: '数据未能载入' }).first()).toBeVisible();
  await page.getByRole('button', { name: '重新连接' }).first().click();
  await expect(page.getByRole('alert').filter({ hasText: '数据未能载入' }).first()).toBeVisible();
});

test('interactive controls meet the 44px touch target', async ({ page, request }) => {
  const projectId = await createProject(request, 'M5 触控目标');
  await createAttempt(request, projectId);
  await page.setViewportSize({ width: 375, height: 900 });
  await openProject(page, '/briefing', projectId);
  const controls = page.locator('button:visible, a.button:visible, select:visible');
  const count = await controls.count();
  expect(count).toBeGreaterThan(0);
  for (let index = 0; index < count; index += 1) {
    const box = await controls.nth(index).boundingBox();
    expect(box?.height, await controls.nth(index).innerText()).toBeGreaterThanOrEqual(44);
  }
});
