import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { chromium, devices } from '@playwright/test';

// The driver supplies only a disposable fixture. Keep its invitation out of argv and output.
const { url, code, title, screenshot, reportSha256 } = JSON.parse(readFileSync(0, 'utf8'));
const browser = await chromium.launch();
let stage = 'starting';
try {
  const context = await browser.newContext({ ...devices['Pixel 7'], locale: 'zh-CN' });
  const page = await context.newPage();
  stage = 'opening the production page';
  await page.goto(url + '/briefing');
  assert.equal(page.url(), url + '/mobile');
  stage = 'pairing';
  await page.getByLabel('配对码').fill(code);
  await page.getByRole('button', { name: '配对此设备' }).click();
  stage = 'reading assigned task';
  await page.getByRole('heading', { name: title }).waitFor();
  stage = 'acknowledging';
  await page.getByRole('button', { name: '确认已阅' }).click();
  await page.getByRole('heading', { name: '已确认阅读' }).waitFor();
  const receipt = await page.locator('dd').last().textContent();
  assert.match(receipt, /^[0-9a-f-]{36}$/);
  stage = 'reading persisted receipt after reload';
  await page.reload();
  await page.getByText(receipt, { exact: true }).waitFor();
  stage = 'checking the scheduled report against the database artifact';
  await page.getByRole('button', { name: '查看云端简报' }).click();
  await page.getByRole('heading', { name: '云端简报' }).waitFor();
  await page.getByText('核对报告', { exact: true }).click();
  await page.getByText(reportSha256, { exact: true }).waitFor();
  await page.evaluate(() => navigator.serviceWorker.ready);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
  assert.equal(overflow, false);
  await page.screenshot({ path: screenshot });
  console.log(JSON.stringify({ browser: browser.version(), viewport: page.viewportSize(), receipt,
    paired: true, acknowledged: true, recovered_after_reload: true, report_sha256: reportSha256, horizontal_overflow: overflow }));
} catch {
  // A Playwright call log can include the text passed into fill().
  console.error('Mobile viewport validation failed while ' + stage);
  process.exitCode = 1;
} finally {
  await browser.close();
}
