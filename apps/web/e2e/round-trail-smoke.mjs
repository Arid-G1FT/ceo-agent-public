// Runs in a disposable browser against the compiled, real local workbench.
import assert from 'node:assert/strict';
import { chromium } from '@playwright/test';
const url=new URL(process.argv[2]);
assert.equal(url.protocol,'http:'); assert.equal(url.hostname,'127.0.0.1');
const browser=await chromium.launch({headless:true});
try {
  const page=await browser.newPage();
  const writes=[], errors=[];
  page.on('request',r=>{if (!['GET','HEAD','OPTIONS'].includes(r.method())) writes.push(r.method());});
  page.on('pageerror',e=>errors.push(e.name));
  await page.goto(url.toString());
  const open=page.getByText('从目标到验收：本轮回执',{exact:true});
  try { await open.click({timeout:10000}); } catch (err) {
    console.error('UI did not expose the trail:', (await page.locator('main').allTextContents()).join(' ').slice(0,1600), errors);
    throw err;
  }
  await page.getByText('第一处待核对：实际开工',{exact:true}).waitFor();
  await page.getByText('第一处待核对：实际开工',{exact:true}).locator('..').getByText(/没有明确开工回执/).waitFor();
  assert.ok(await page.getByText(/没有用户验收凭据/).isVisible());
  assert.deepEqual(writes,[]); assert.deepEqual(errors,[]);
} finally { await browser.close(); }
