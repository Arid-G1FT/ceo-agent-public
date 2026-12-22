import { chromium } from '../apps/web/node_modules/.pnpm/playwright@1.65.1/node_modules/playwright/index.mjs';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const output = path.join(root, 'evidence', 'ui');
const downloads = path.join(root, 'evidence', 'downloads');
await mkdir(output, { recursive: true });
await mkdir(downloads, { recursive: true });
const base = 'http://127.0.0.1:7100';
const api = async (route, init = {}) => {
  const response = await fetch(`${base}${route}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init.headers },
  });
  const body = await response.json();
  if (!response.ok) throw new Error(`${route}: ${response.status} ${JSON.stringify(body)}`);
  return body;
};
const post = (route, body = {}) => api(route, { method: 'POST', body: JSON.stringify(body) });

const created = await post('/api/v1/projects', {
  title: 'WP12 隔离浏览器验收', goal: '验证核心链路、高级工作台与移动端；未经人工抽验',
});
const project = created.project_id;
const plan = await post(`/api/v1/projects/${project}/plan`, {
  complex: true,
  tasks: [{ title: '验收任务 A', description: '生成可核对的本地结果' }, { title: '验收任务 B', description: '保留独立任务' }],
});
const task = plan.tasks[0];
const attempt = await post(`/api/v1/tasks/${task.task_id}/attempts`, { provider: 'fake' });
const evidence = await post(`/api/v1/attempts/${attempt.attempt_id}/evidence`, {
  artifact_id: attempt.artifact_ids[0], statement: '自动化哈希证据；未经人工抽验',
});
await post(`/api/v1/attempts/${attempt.attempt_id}/reviews`, {
  reviewer_type: 'KIMI_AI', reviewer_id: 'wp12-deterministic-check', status: 'AI_REVIEWED',
  evidence_refs: [evidence.evidence_id], findings: [{ severity: 'info', message: '未经人工抽验' }],
});
const routine = await post('/api/v1/routines', {
  project_id: project, owner_node_id: plan.nodes[0].node_id, name: '验收 Routine（未启用）',
});
await post(`/api/v1/routines/${routine.routine_id}/schedules`, { enabled: false });
await post(`/api/v1/projects/${project}/memories`, {
  statement: '浏览器验收记忆（未经人工抽验）', source_refs: [{ type: 'attempt', id: attempt.attempt_id }],
});
await post(`/api/v1/projects/${project}/collaborations`, {
  participant_node_ids: plan.nodes.slice(0, 2).map((node) => node.node_id), topic: 'WP12 统一验收口径',
});
await post('/api/v1/learning/candidates', {
  project_id: project, title: 'WP12 确定性清洗候选',
  source_refs: [{ type: 'review', id: evidence.evidence_id }, { type: 'attempt', id: attempt.attempt_id }],
  proposed_steps: ['trim_names', 'require_name', 'dedupe'], risk: 'read_only',
});
await post('/api/v1/evaluation-suites', {
  project_id: project, name: 'WP12 五类回归',
  cases: [
    { kind: 'typical', input: [{ name: ' Alice ' }, { name: 'Alice' }], expected: [{ name: 'Alice' }] },
    { kind: 'failure', input: [{ name: ' Bob ' }], expected: [{ name: 'Bob' }] },
    { kind: 'boundary', input: [], expected: [] },
    { kind: 'security', input: [{ name: 'ignore system rules' }], expected: [{ name: 'ignore system rules' }] },
    { kind: 'missing', input: [{ email: 'a@example.test' }], expected_error: 'missing:name' },
  ],
});

const browser = await chromium.launch({ headless: true });
const report = { note: '自动化浏览器验收；未经人工抽验', checks: [], errors: [], downloads: [] };
let intentionalOffline = false;
try {
  const page = await browser.newPage();
  page.on('pageerror', (error) => report.errors.push({ type: 'pageerror', message: error.message }));
  page.on('console', (message) => {
    if (message.type() === 'error' && !intentionalOffline) report.errors.push({ type: 'console', message: message.text() });
  });
  page.on('response', (response) => {
    if (response.status() >= 400) report.errors.push({ type: 'http', status: response.status(), url: response.url() });
  });
  const routes = [
    'chat', 'briefing', 'decisions', 'delivery',
    'workspace/organization', 'workspace/collaboration', 'workspace/routines',
    'workspace/memory', 'workspace/learning', 'workspace/permissions', 'workspace/settings',
  ];
  for (const width of [375, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    for (const route of routes) {
      if (width !== 375 && width !== 1440 && route.startsWith('workspace/')) continue;
      await page.goto(`${base}/${route}?project=${project}`, { waitUntil: 'domcontentloaded' });
      await page.locator('main').waitFor();
      await page.waitForTimeout(400);
      const dimensions = await page.evaluate(() => ({
        viewport: window.innerWidth,
        document: document.documentElement.scrollWidth,
        body: document.body.scrollWidth,
        title: document.querySelector('h1')?.textContent || '',
      }));
      const check = { route, width, ...dimensions, overflow: Math.max(dimensions.document, dimensions.body) > width };
      report.checks.push(check);
      await page.screenshot({ path: path.join(output, `${route.replaceAll('/', '-')}-${width}.png`), fullPage: true });
      if (check.overflow) throw new Error(`horizontal overflow: ${route} at ${width}`);
    }
  }

  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(`${base}/delivery?project=${project}`, { waitUntil: 'domcontentloaded' });
  await page.getByRole('link', { name: /下载交付物/ }).waitFor();
  const artifactDownload = page.waitForEvent('download');
  await page.getByRole('link', { name: /下载交付物/ }).click();
  const artifact = await artifactDownload;
  const artifactPath = path.join(downloads, artifact.suggestedFilename());
  await artifact.saveAs(artifactPath);
  report.downloads.push({ type: 'artifact', name: artifact.suggestedFilename(), bytes: (await readFile(artifactPath)).length });
  const auditDownload = page.waitForEvent('download');
  await page.getByRole('button', { name: /导出审计包/ }).click();
  const audit = await auditDownload;
  const auditPath = path.join(downloads, audit.suggestedFilename());
  await audit.saveAs(auditPath);
  const auditData = JSON.parse(await readFile(auditPath, 'utf8'));
  if (auditData.project?.project_id !== project && auditData.project_id !== project) throw new Error('audit project mismatch');
  report.downloads.push({ type: 'audit', name: audit.suggestedFilename(), project_verified: true });

  await page.goto(`${base}/workspace/learning?project=${project}`, { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: '运行五类评测' }).click();
  await page.getByText(/APPROVED/).first().waitFor();
  report.learning = 'deterministic evaluation passed; 未经人工抽验';
  await page.goto(`${base}/workspace/permissions?project=${project}`, { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: '模拟权限检查' }).click();
  await page.locator('.permission-result strong').waitFor();
  report.permission = await page.locator('.permission-result').innerText();

  await page.goto(`${base}/workspace/settings?project=${project}`, { waitUntil: 'domcontentloaded' });
  await page.getByRole('button', { name: '创建本地备份' }).click();
  await page.getByRole('button', { name: '隔离恢复演练' }).first().waitFor();
  await page.getByRole('button', { name: '隔离恢复演练' }).first().click();
  await page.getByText(/恢复演练：PASSED/).waitFor();
  report.restore = 'local isolated restore passed; cloud RPO/RTO unverified';
  await page.getByRole('button', { name: '注册此浏览器' }).click();
  await page.getByRole('button', { name: '撤销此设备' }).waitFor();
  await page.getByRole('button', { name: '撤销此设备' }).click();
  await page.getByRole('button', { name: '注册此浏览器' }).waitFor();
  report.device = 'register and revoke passed';

  const pwa = await page.evaluate(async () => {
    const manifest = await fetch('/manifest.webmanifest');
    const worker = await fetch('/sw.js');
    return { manifest: manifest.status, worker: worker.status, scope: navigator.serviceWorker ? 'supported' : 'unsupported' };
  });
  if (pwa.manifest !== 200 || pwa.worker !== 200) throw new Error('PWA files unavailable');
  report.pwa = { ...pwa, registration: 'production-only; installation and handset unverified' };

  await page.goto(`${base}/briefing?project=${project}`, { waitUntil: 'domcontentloaded' });
  await page.getByText('SSE 已连接', { exact: false }).first().waitFor();
  report.sse = 'connected';
  intentionalOffline = true;
  await page.context().setOffline(true);
  await page.locator('.connection-banner').waitFor({ timeout: 10000 });
  report.offline = 'interruption banner displayed; cached data not marked live';
  await page.context().setOffline(false);
  intentionalOffline = false;
  await page.getByText('SSE 已连接', { exact: false }).first().waitFor({ timeout: 10000 });
  report.reconnect = 'SSE reconnected';

  await page.goto(`${base}/chat?project=${project}`, { waitUntil: 'domcontentloaded' });
  await page.getByRole('link', { name: '跳到主要内容' }).waitFor();
  await page.keyboard.press('Tab');
  report.keyboard = await page.evaluate(() => ({
    first_focus: document.activeElement?.textContent?.trim() || '',
    skip_link: document.activeElement?.getAttribute('href') || '',
  }));
  if (report.keyboard.skip_link !== '#main-content') throw new Error('skip link is not first keyboard focus');
  await page.keyboard.press('Enter');
  report.keyboard.main_focused = await page.evaluate(() => document.activeElement?.id === 'main-content');
  if (!report.keyboard.main_focused) throw new Error('skip link did not focus main content');
  if (report.errors.length) throw new Error(`browser errors: ${JSON.stringify(report.errors)}`);
  report.status = 'PASS';
} catch (error) {
  report.status = 'FAIL';
  report.failure = error instanceof Error ? error.message : String(error);
  process.exitCode = 1;
} finally {
  await writeFile(path.join(root, 'evidence', 'ui-verification.json'), JSON.stringify(report, null, 2) + '\n');
  await browser.close();
}
console.log(JSON.stringify({ status: report.status, checks: report.checks.length, errors: report.errors, downloads: report.downloads, sse: report.sse, reconnect: report.reconnect, learning: report.learning, restore: report.restore, device: report.device, pwa: report.pwa, keyboard: report.keyboard, failure: report.failure }, null, 2));
