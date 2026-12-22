// Read-only, fresh Chromium. Resolve exactly the frontend's lockfile-installed test package.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const requireWeb = createRequire(new URL('../../apps/web/package.json', import.meta.url));
const { chromium, expect } = requireWeb('@playwright/test');
const [origin, project, task, phase] = process.argv.slice(2);
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
const labels = {CLAIMED:'已领，待开始', RUNNING:'执行中', SUBMITTED:'已交，独审未确认',
  DONE:'已签收'};
assert.ok(Object.hasOwn(labels, phase));
const browser = await chromium.launch({headless:true});
try {
  const ctx = await browser.newContext({serviceWorkers:'block'});
  const errors = [];
  await ctx.route('**/*', r => {
    const req = r.request(), url = new URL(req.url());
    if (url.origin !== origin || (url.pathname.startsWith('/api/') && req.method() !== 'GET')) {
      errors.push('nonlocal or mutating request'); return r.abort();
    }
    return r.continue();
  });
  const page = await ctx.newPage();
  page.on('pageerror', () => errors.push('page error'));
  const api = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/workbench/projects/'+project);
  await page.goto(origin+'/briefing?project='+encodeURIComponent(project));
  const response = await api;
  assert.ok(response.ok());
  const rows = (await response.json()).board.orders.filter(o => o.task_id === task);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].phase, phase);
  const section = page.getByRole('region',{name:'项目简报'});
  const details = section.locator('details').filter({has:page.getByText('工单、用量与可追溯事件',{exact:true})});
  await details.locator('summary').click();
  const line = details.locator('p').filter({hasText:task});
  await expect(line).toHaveCount(1);
  await expect(line).toContainText(labels[phase]);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({phase, matched_task:task, url_path:'/briefing', matched_label:labels[phase]}));
} finally { await browser.close(); }
