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
  const phase=process.argv[3];
  if (phase==='missing' || phase==='changed') {
    const section=page.getByText('第一处待核对：提交实物',{exact:true}).locator('..');
    const label=phase==='missing' ? '未核实：原件已不在登记位置，不能核实当前内容' : '记录不一致：当前原件内容与提交时不同';
    await section.getByText('提交实物：'+label,{exact:true}).waitFor();
    await section.getByText('独立评审：'+label,{exact:true}).waitFor();
    await section.getByText(/历史独审回执/).waitFor();
  } else {
    await page.getByText('第一处待核对：实际开工',{exact:true}).waitFor();
    await page.getByText('第一处待核对：实际开工',{exact:true}).locator('..').getByText(/没有明确开工回执/).waitFor();
  }
  assert.ok(await page.getByText(/没有用户验收凭据/).isVisible());
  assert.deepEqual(writes,[]); assert.deepEqual(errors,[]);
} finally { await browser.close(); }
