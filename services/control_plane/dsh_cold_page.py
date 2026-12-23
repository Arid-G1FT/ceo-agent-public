"""Local bundled decision page: one explicit native confirmation, never a browser-only grant."""
HTML='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CEO 工作台 · 原项目恢复</title><style>
:root{font:16px/1.55 system-ui;color-scheme:light dark}body{max-width:44rem;margin:3rem auto;padding:0 1rem}h1{font-size:1.65rem}article{border:1px solid #8794a6;border-radius:14px;padding:1rem;margin:1rem 0}button,label,#next{min-height:44px;display:inline-flex;align-items:center}button{padding:0 1rem}#meta{white-space:pre-line}[hidden]{display:none!important}button:focus-visible,input:focus-visible,a:focus-visible{outline:3px solid #4990da}</style>
<h1>接续原项目的只读规划</h1><p>保留已验收结果。旧请求不重发，未核实的费用不记为零。</p><article><strong id="goal">正在核对真实项目…</strong><p id="meta"></p><p id="terms"></p></article>
<label id="reviewrow" hidden><input id="review" type="checkbox">额外允许一次独立规划复核</label><br><button id="go" disabled>在 Windows Hello 核对这项授权</button>
<p id="status" role="status"></p><a id="next" href="#ordinary-workbench" hidden>进入原项目工作台</a><p id="handoff" role="status"></p><script>
const id=s=>document.getElementById(s), key=location.hash.slice(1)||sessionStorage.getItem('ceo-cold-view')||'';
if(location.hash.length>1)sessionStorage.setItem('ceo-cold-view',key);
history.replaceState(null,'','/');let choices=[],sent=false,previewProject='';
function render(p){if(!p)return;previewProject=p.project;
 id('goal').textContent=p.goal;id('meta').textContent='原项目：'+p.project+' / 已接受：'+p.accepted_steps.join('、')+
 '\\n范围：'+p.scope+'\\n最多 '+(5+p.extra_independent_review)+' 个逻辑调用。模型：'+p.route+' / '+p.model+
 '；四席的 SDK 请求输出上限：'+p.output_limits.join('、')+'。\\n期限：'+p.expires_at;
 id('terms').textContent=p.notice;}
function pick(){render(choices[Number(id('review').checked)]);id('go').disabled=sent;}
const stages={WAITING_FOR_NATIVE_OWNER:'请由本人在 Windows 安全窗口核对。',PROBES:'正在核验新席位。',ORIGINAL_PROPOSAL:'负责人正在做新提案。',INDEPENDENT_REVIEW:'独立审阅人正在核对原件。',CLOSED_PLANNING_ONLY:'规划已交还普通工作台；未授权实施。',STOPPED_NO_REPLAY:'已停止，没有重试。请查看原库的只读诊断。'};
async function poll(){try{const r=await fetch('/decision',{headers:{'X-Owner-View':key}});if(!r.ok)throw Error();const q=await r.json();
 if(q.stage==='AWAITING_OWNER'){choices=q.choices;id('reviewrow').hidden=choices.length!==2;pick();id('status').textContent='尚未请求 Windows Hello，尚未调用模型。';return;}
 sent=true;render(q.selected);id('go').disabled=true;id('review').checked=!!q.extra_independent_review;id('reviewrow').hidden=!q.extra_independent_review;id('review').disabled=true;id('status').textContent=(stages[q.stage]||q.stage)+' 已完成逻辑调用：'+(q.completed||0)+(q.result?'，规划状态：'+q.result:'')+(q.proposal_receipt?'；提案回执 '+q.proposal_receipt:'')+(q.review_receipt?'；复核回执 '+q.review_receipt:'');
 const states={STARTING:'正在核对普通工作台、项目和规划回执。',READY:'普通工作台已核对。打开页面不会批准实施，也不会调用模型。',UNAVAILABLE:'普通工作台未通过核对或本项决定已变化。保留规划回执，不重发请求。'};
 id('handoff').textContent=states[q.ordinary_return]||'';id('next').hidden=q.ordinary_return!=='READY';
 if(q.ordinary_return==='STARTING'){setTimeout(poll,500);return;}
 if(q.stage!=='STOPPED_NO_REPLAY'&&q.stage!=='CLOSED_PLANNING_ONLY')setTimeout(poll,1400);
 }catch{sent=true;id('go').disabled=true;id('status').textContent='无法核对当前窗口；不重提授权。';}}
id('next').onclick=async(e)=>{e.preventDefault();if(id('next').hidden)return;
 try{const r=await fetch('/decision/continue',{headers:{'X-Owner-View':key}});if(!r.ok)throw Error();const u=new URL((await r.json()).destination);
 if(u.protocol!=='http:'||u.hostname!=='127.0.0.1'||Number(u.port)<1024||u.username||u.password||u.hash||u.pathname!=='/decisions'||u.search!=='?project='+previewProject)throw Error();location.assign(u.href);
 }catch{id('next').hidden=true;id('handoff').textContent='普通工作台无法核对；未重新授权或调用模型。';}};
id('review').onchange=pick;id('go').onclick=async()=>{if(sent)return;sent=true;id('go').disabled=true;const p=choices[Number(id('review').checked)];
 try{await fetch('/decision',{method:'POST',headers:{'X-Owner-View':key,'Content-Type':'application/json'},body:JSON.stringify({digest:p.digest,independent_review:id('review').checked})});}finally{poll();}};poll();</script></html>'''
