/* Upstream license:
MIT License

Copyright (c) 2026 cyberdaddy

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

*/

/* CEO Agent adaptation of Cyber Daddy v2.0.0; see LICENSE.upstream and UPSTREAM.md. */
const CEO_LIVE = true;
const CEO_EMPTY = {state:'loading',project:'',checked:null,agents:[],tasks:[],events:[],counts:null,usage:null};
let CEO_DATA = CEO_EMPTY;
const CEO_SUBSCRIBERS = [];
const CEO_MOTION_SUBSCRIBERS = [];
let ceoMotionPaused = true;
function ceoSetMotionPaused(paused){
  ceoMotionPaused=paused;
  CEO_MOTION_SUBSCRIBERS.forEach(fn=>fn(paused));
}
function ceoReceiptTracker(motions){
  let cursor=null;
  const seen=new Set(), pending=new Map();
  return (snapshot, enabled)=>{
    if(snapshot.state!=='fresh'){
      cursor=null;seen.clear();pending.clear();return [];
    }
    const ordered=snapshot.events.filter(e=>Number.isSafeInteger(e.cursor)&&e.cursor>0).sort((a,b)=>a.cursor-b.cursor);
    const observed=new Map(ordered.map(e=>[e.id,e.cursor]));
    const previous=cursor;
    cursor=Math.max(previous??0,Number.isSafeInteger(snapshot.latestCursor)?snapshot.latestCursor:0,ordered.at(-1)?.cursor??0);
    for(const [id,prior] of pending)if(!enabled||observed.get(id)!==prior)pending.delete(id);
    const ready=[];
    for(const ev of ordered){
      const arrived=previous!==null&&ev.cursor>previous&&!seen.has(ev.id);
      if(enabled&&(arrived||pending.get(ev.id)===ev.cursor)){
        if(Object.hasOwn(motions,ev.motion)){
          ready.push(ev);pending.delete(ev.id);
        }else if(arrived){
          // The event may arrive before its board or attempt update. Only
          // reconsider this exact receipt while it remains in the live window.
          pending.set(ev.id,ev.cursor);
        }
      }
      seen.add(ev.id);
    }
    while(seen.size>500)seen.delete(seen.values().next().value);
    return ready;
  };
}
const ceoTxt = (el,v) => { if(el) el.textContent = String(v ?? '—'); };
const ceoEl = (tag, text, cls) => { const e=document.createElement(tag); if(cls)e.className=cls; if(text!=null)ceoTxt(e,text); return e; };
const ceoFmt = v => typeof v==='number' && Number.isFinite(v) ? v.toLocaleString() : '—';
const ceoFresh = () => CEO_DATA.state==='fresh' && CEO_DATA.counts;
const ceoValue = v => ceoFresh()?ceoFmt(v):'—';
const ceoStamp = () => CEO_DATA.checked ? new Date(CEO_DATA.checked).toLocaleTimeString() : '—';
const ceoStatus = () => CEO_DATA.state==='fresh' ? '项目记录已更新 · '+ceoStamp()
  : CEO_DATA.state==='stale' ? '暂时无法更新项目记录' : CEO_DATA.state==='denied' ? '项目不可访问'
  : CEO_DATA.state==='cancelled' ? '项目已取消' : CEO_DATA.state==='empty' ? '暂无项目' : '正在读取项目记录…';
function ceoSelect(kind,id){ if (CEO_LIVE && ceoFresh() && id) parent.postMessage({type:'ceo-display-select',kind,id},'*'); }
function ceoClick(el,kind,id){ if(!id)return; el.tabIndex=0; el.setAttribute('role','button'); el.onclick=()=>ceoSelect(kind,id); el.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();ceoSelect(kind,id);}}; }
if(CEO_LIVE) {
  addEventListener('message',e=>{
    // A sandboxed srcdoc has an opaque origin. Trust only the actual embedding window,
    // never another frame, and never read credentials or call a Kernel endpoint here.
    if (e.source!==parent) return;
    if (e.data?.type==='ceo-display-motion' && typeof e.data.paused==='boolean') {
      ceoSetMotionPaused(e.data.paused);
      return;
    }
    if (e.data?.type!=='ceo-display-snapshot') return;
    const x=e.data.snapshot;
    if(!x || !['fresh','stale','denied','cancelled','empty','loading'].includes(x.state) ||
       !Array.isArray(x.agents)||!Array.isArray(x.tasks)||!Array.isArray(x.events)) return;
    CEO_DATA=x;
    CEO_SUBSCRIBERS.forEach(fn=>fn());
  });
}

function mountSpider(host, SR){
'use strict';

/* ================= 0. 工具 ================= */
const $ = s => SR.querySelector(s);
const TAU = Math.PI * 2;
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
const MONO = '"JetBrains Mono","Noto Sans SC","PingFang SC",ui-monospace,Menlo,monospace';
const DISP = '"Archivo","Noto Sans SC",system-ui,sans-serif';
const rnd = (a, b) => a + Math.random() * (b - a);
const pick = a => a[(Math.random() * a.length) | 0];
const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
const lerp = (a, b, t) => a + (b - a) * t;
const pad = (n, w = 2) => String(n).padStart(w, '0');
const fmt = n => Math.round(n).toLocaleString('en-US');
const ease = t => t < .5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
const wrapPI = a => ((a + Math.PI) % TAU + TAU) % TAU - Math.PI;
const hn = n => { const s = Math.sin(n * 127.1 + 311.7) * 43758.5453; return s - Math.floor(s); };
const hms = d => `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
function rr(c, x, y, w, h, r){ r = Math.min(r, w / 2, h / 2); c.beginPath(); c.moveTo(x + r, y); c.arcTo(x + w, y, x + w, y + h, r); c.arcTo(x + w, y + h, x, y + h, r); c.arcTo(x, y + h, x, y, r); c.arcTo(x, y, x + w, y, r); c.closePath(); }
function hexA(hex, a){ const n = parseInt(hex.slice(1), 16); return `rgba(${n >> 16 & 255},${n >> 8 & 255},${n & 255},${a})`; }
function shade(hex, k){ const n = parseInt(hex.slice(1), 16); let r = n >> 16 & 255, g = n >> 8 & 255, b = n & 255; if (k < 0) { r *= 1 + k; g *= 1 + k; b *= 1 + k; } else { r += (255 - r) * k; g += (255 - g) * k; b += (255 - b) * k; } return `rgb(${r | 0},${g | 0},${b | 0})`; }
const lum = hex => { const n = parseInt(hex.slice(1), 16); return (0.299 * (n >> 16 & 255) + 0.587 * (n >> 8 & 255) + 0.114 * (n & 255)) / 255; };
const CSS = getComputedStyle(host), tok = n => CSS.getPropertyValue(n).trim();
const C = {};
['frame','ink','ink-2','mute','dim','line','line-2','panel','panel-2','bg','cyan','joint','good','bad','warn','sticky','stage','wall','wall-2','floor','desk','desk-front','metal','screen','frame-ink']
  .forEach(n => C[n.replace(/-(\w)/g, (_, ch) => ch.toUpperCase())] = tok('--' + n));

/* ================= 1. 配置：智能体 / 工作流（换成你自己的即可） ================= */
const AG = [
  {k:'CHIEF',  zh:'总调度', role:'只拆不干，盯全局',   tag:'LLM',  col:'#F6EDD4', shape:'robot',   sp:1,
   ph:['一个任务一个负责人','今天目标两万件','先排队，别抢活','PROOF 那边别堵']},
  {k:'SCOUT',  zh:'检索',   role:'读全网，找资料',     tag:'TOOL', col:'#FFC923', shape:'blob',    sp:.9, mon:'line',
   ph:['先把 20 篇竞品读完','这个数据源不靠谱，换','找到 3 份行业报告','引用都标好出处了']},
  {k:'SPLIT',  zh:'拆解',   role:'把需求切成小块',     tag:'LLM',  col:'#709DFF', shape:'diamond', sp:.8, mon:'code',
   ph:['拆成 5 步，每步一个人','这块太大，再切一刀','验收标准写清楚了','依赖关系理顺了']},
  {k:'COPY',   zh:'文案',   role:'脚本 · 话术 · 标书', tag:'LLM',  col:'#FF5C47', shape:'square',  sp:.7, mon:'bars',
   ph:['开头 5 秒先给结果','标题直戳痛点','第三版比第二版顺','再口语一点']},
  {k:'DESIGN', zh:'设计',   role:'封面 · 海报 · 页面', tag:'LLM',  col:'#F7ECD4', shape:'tri',     sp:.9, mon:'grid',
   ph:['封面焦点放左上','出了 6 版，挑 2 版','主色压一压','字号再大一号']},
  {k:'CODE',   zh:'代码',   role:'页面 · 接口 · 脚本', tag:'LLM',  col:'#6694FF', shape:'circle',  sp:1,  mon:'code',
   ph:['接口先 mock 掉','这段重构一下','本地跑通了','加一层缓存']},
  {k:'TEST',   zh:'测试',   role:'跑用例，卡发版',     tag:'RULE', col:'#FFC923', shape:'pill',    sp:.7, mon:'grid',
   ph:['32 条用例全过','有条边界没覆盖','回归跑完了','卡住，等修复']},
  {k:'PROOF',  zh:'审校',   role:'不过不发，打回重写', tag:'RULE', col:'#FF5946', shape:'hex',     sp:.45, mon:'code',
   ph:['事实核验一遍','这句有夸大，改','合规词扫完了','不过不发']},
  {k:'DATA',   zh:'数据',   role:'拉数 · 报表 · 归因', tag:'TOOL', col:'#FFD34E', shape:'octa',    sp:.8, mon:'line',
   ph:['拉本周数据','完成率 87%','异常值剔掉了','图表出好了']},
  {k:'CUT',    zh:'剪辑',   role:'切片 · 字幕 · 节奏', tag:'TOOL', col:'#FF6653', shape:'ghost',   sp:.9, mon:'bars',
   ph:['高光切 6 段','节奏再快一点','字幕对齐了','封面帧选好了']},
  {k:'ADS',    zh:'投放',   role:'小预算跑 AB',        tag:'TOOL', col:'#F5EAD4', shape:'tridown', sp:.8, mon:'line',
   ph:['小预算先跑 AB','B 组点击率高','放量到 2000','停掉低效计划']},
  {k:'CARE',   zh:'客服',   role:'评论 · 私信 · 回访', tag:'LLM',  col:'#78A3FF', shape:'drop',    sp:.8, mon:'bars',
   ph:['47 条评论归好类','高频问题 Top5','回访话术更新','差评先安抚']},
  {k:'VAULT',  zh:'归档',   role:'打标签，进知识库',   tag:'RULE', col:'#FCF4D9', shape:'box',     sp:.55, mon:'grid',
   ph:['素材打好标签','归进知识库','版本留底','索引重建完']},
  {k:'CRAWLER',zh:'巡检蛛', role:'先读再派，满屏巡逻', tag:'PATROL', col:'#FFC928', shape:'spider'}
];
const PROOF = 7, CRAWLER = 13;
const WF = [
  {id:'W01', zh:'短视频',   ch:0, path:[1,3,9,7,10],  names:['口播短视频','产品种草短视频','教程短视频']},
  {id:'W02', zh:'落地页',   ch:2, path:[2,4,5,6,7],   names:['落地页改版','活动页上线','官网首页']},
  {id:'W03', zh:'投标文件', ch:1, path:[1,2,3,7,12],  names:['投标文件生成','技术方案标书','资质材料整理']},
  {id:'W04', zh:'周报',     ch:1, path:[8,3,7,12],    names:['周报数据汇总','月度经营复盘','客户报表']},
  {id:'W05', zh:'广告素材', ch:4, path:[4,10,8],      names:['广告素材测试','信息流素材','投放 AB 组']},
  {id:'W06', zh:'私域话术', ch:3, path:[11,3,7],      names:['私域话术更新','社群活动文案','回访话术']},
  {id:'W07', zh:'发版',     ch:2, path:[5,6,12],      names:['发版检查','接口联调','热修复']},
  {id:'W08', zh:'用户反馈', ch:5, path:[11,8,2],      names:['用户反馈聚类','差评归因','需求池整理']},
  {id:'W09', zh:'直播切片', ch:0, path:[9,7,10],      names:['直播切片','直播高光','回放剪辑']},
  {id:'W10', zh:'知识库',   ch:5, path:[1,12],        names:['知识库更新','竞品资料检索','行业报告收集']},
  {id:'W11', zh:'封面图',   ch:1, path:[4,7],         names:['封面图六版','海报设计','详情页主图']}
];
const CH = [{zh:'视频', col:'#FF5C47'}, {zh:'图文', col:'#FFD34E'}, {zh:'官网', col:'#6694FF'}, {zh:'私域', col:'#FFC923'}, {zh:'广告', col:'#F7ECD4'}, {zh:'知识', col:'#FCF4D9'}];
const CHECKS = [
  {n:'需求覆盖',   ok: t => `${t.req}/${t.req}`,            bad: t => `${t.req - 2}/${t.req}`},
  {n:'事实核验',   ok: () => '0 处存疑',                     bad: () => '2 处存疑'},
  {n:'品牌口径',   ok: t => t.tone.toFixed(2),               bad: () => '0.61'},
  {n:'合规敏感词', ok: () => '0 命中',                       bad: () => '1 命中'},
  {n:'重复率',     ok: t => (t.dup * 100).toFixed(1) + '%',  bad: () => '14.2%'},
  {n:'交付时限',   ok: t => Math.round(simT - t.born) + 's', bad: t => Math.round(simT - t.born) + 's'}
];
const DAY_TARGET = 20000, PER_MIN = 14;
const CODESETS = [
  {file:'dispatch.py', agent:0, start:7, lines:["# 每日调度：拆任务、派给智能体","tasks = load_queue('今日')","plan = split(tasks, by='skill')","for step in plan:","    agent = dispatch(step.skill)","    out = agent.run(step)","    if review(out) < 0.8:","        out = agent.revise(out)","    board.attach(step.id, out)"]},
  {file:'retrieve.py', agent:1, start:18, lines:["# 竞品资料检索","def retrieve(topic, k=20):","    hits = search.web(topic, top=k)","    docs = [fetch(h.url) for h in hits]","    docs = dedupe(docs, by='title')","    notes = summarize(docs, lang='zh')","    kb.save(topic, notes)","    return notes"]},
  {file:'script.py', agent:3, start:31, lines:["# 短视频脚本：钩子 + 正文 + 互动","def write_script(topic, pains):","    hook = pick_hook(pains, max_s=5)","    body = outline(topic, beats=4)","    cta = ask_for_comment(topic)","    draft = llm.write(hook, body, cta)","    return polish(draft, tone='口语')"]},
  {file:'cover.py', agent:4, start:42, lines:["# 封面图六版，挑最佳","specs = brief.cover_specs()","imgs = []","for i in range(6):","    imgs.append(img.gen(specs, seed=i))","scores = [rate(x, specs) for x in imgs]","best = imgs[argmax(scores)]","export(best, size='1080x1440')"]},
  {file:'tender.py', agent:7, start:56, lines:["# 投标文件：按甲方要求逐条响应","reqs = parse_tender('招标文件.pdf')","doc = Template('投标模板.docx')","for r in reqs:","    ans = draft_response(r, kb)","    doc.fill(r.id, ans)","missing = doc.check_required(reqs)","assert not missing, missing","doc.save('投标文件_v3.docx')"]},
  {file:'weekly.py', agent:8, start:64, lines:["# 周报数据汇总","rows = db.query('tasks', week=42)","done = [r for r in rows if r.done]","rate = len(done) / len(rows)","chart = plot.bar(group(done, 'agent'))","report.add('完成率', f'{rate:.0%}')","report.add_chart(chart)","report.send(to='周报群')"]},
  {file:'preflight.py', agent:6, start:77, lines:["# 发版前检查","def preflight(build):","    tests = run_tests(build, fast=True)","    if tests.failed:","        return block(tests.failed)","    diff = compare(build, last_release)","    if diff.risk > 0.3:","        return ask_review(diff)","    return approve(build)"]},
  {file:'ads_ab.py', agent:10, start:88, lines:["# 广告素材测试：小预算跑 AB","variants = load_creatives('第3批')","for v in variants:","    ads.launch(v, budget=200)","wait(hours=24)","stats = ads.report(variants)","win = max(stats, key=lambda s: s.ctr)","ads.scale(win, budget=2000)"]},
  {file:'archive.py', agent:12, start:95, lines:["# 素材归档与知识库更新","files = scan('素材/本周')","for f in files:","    tags = vision.tag(f)","    kb.index(f, tags=tags)","    move(f, to=f'归档/{tags[0]}')","log.info(f'归档 {len(files)} 个文件')"]}
];

/* ================= 2. 作战室几何（舞台坐标 1340×562） ================= */
const SW = 1340, SH = 562;
const COLS = [276, 420, 564, 708, 852, 996], ROWS = [276, 412];
const AISLE = [212, 342, 478], GAPS = [190, 348, 492, 636, 780, 924, 1073];
const COUCH = [588, 624, 660, 696].map(x => ({x, y: 508, who: -1}));
const SPOTS = [{x:636, y:212, say:'看一眼大屏'}, {x:96, y:358, say:'翻翻知识库'}, {x:150, y:500, say:'倒废稿'}, {x:1082, y:500, say:'看需求雷达'}];
const CHIEF_PT = {x: 1196, y: 204};
const chPt = i => ({x: 1100 + i * 40, y: 30});
const aisleOf = p => p.y <= 240 ? 0 : p.y <= 380 ? 1 : 2;
function route(f, t){
  const aF = aisleOf(f), aT = aisleOf(t), pts = [];
  const add = (x, y) => { const l = pts.length ? pts[pts.length - 1] : f; if (Math.abs(l.x - x) > .5 || Math.abs(l.y - y) > .5) pts.push({x, y}); };
  add(f.x, AISLE[aF]);
  if (aF !== aT) { const mid = (f.x + t.x) / 2; let g = GAPS[0]; for (const x of GAPS) if (Math.abs(x - mid) < Math.abs(g - mid)) g = x; add(g, AISLE[aF]); add(g, AISLE[aT]); }
  add(t.x, AISLE[aT]); add(t.x, t.y);
  return pts;
}

/* ================= 3. 状态 ================= */
let simT = 0, animT = 0, speed = 1, paused = false;
let tid = 40, chiefT = 1.2, passN = 388, failN = 30, maxReworkSeen = 1, lastDispatch = 'T-040';
const tasks = [], packets = [], papers = [], rings = [], feed = [], reviews = [], scores = [];
const cycles = Array.from({length: 30}, () => rnd(38, 72));
let flowIdx = 3, flowT = 0;
const nowMin = () => Math.floor(Date.now() / 60000);
let binMin = nowMin();
const bins = Array.from({length: 60}, () => ({d: Math.max(4, Math.round(PER_MIN + (Math.random() - .5) * 10)), r: Math.random() < .35 ? 1 : 0}));
bins.forEach((b, i) => { b.tok = b.d * (4100 - i * 6 + 220 * Math.sin(i / 7) + rnd(-90, 90)); });   // 单件 token 缓慢下降：越跑越省
const midnight = () => { const d = new Date(); d.setHours(0, 0, 0, 0); return d.getTime(); };
let total = Math.max(bins.reduce((s, b) => s + b.d, 0) + 200, Math.round((Date.now() - midnight()) / 60000 * PER_MIN));
const crawl = {pages: 1954, read: 1836, bugs: 3, patrols: 6};

AG.forEach((a, i) => Object.assign(a, {i, x: 0, y: 0, path: [], after: null, inbox: [], cur: null, prog: 0, dur: 1, outs: 0, at: 'seat', idleT: 0, carry: null, bub: null, say: '', look: 1, couch: -1, blinkT: rnd(1, 4)}));
const workers = AG.slice(1, 13);
workers.forEach((a, d) => {
  a.desk = {x: COLS[d % 6], y: ROWS[(d / 6) | 0]};
  a.seat = {x: a.desk.x, y: a.desk.y + 32};
  a.visit = {x: a.seat.x + 34, y: a.seat.y + 4};
  a.x = a.seat.x; a.y = a.seat.y; a.outs = 20 + ((Math.random() * 40) | 0);
});
AG[0].x = CHIEF_PT.x; AG[0].y = CHIEF_PT.y; AG[0].seat = CHIEF_PT;

/* --- Token 账本：在干活的智能体按各自速率烧 token（单价是示例） --- */
const PRICE = {inMiss: 2, inHit: .5, out: 8};                                    // ¥ / 百万 token
const TOKR = [25, 140, 90, 150, 110, 160, 30, 80, 60, 50, 40, 90, 25];          // 干活时每秒 token，按 AG 顺序
const INR  = [.8, .92, .7, .55, .6, .62, .75, .88, .8, .7, .75, .7, .85];       // 其中输入 token 占比
const BUDGET = 72000, SLOT = 2.5, NSLOT = 40;                                   // 预算线 token/min；每格秒数；格数
const fmtTok = n => n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : String(Math.round(n));
let tokDay = Math.round((Date.now() - midnight()) / 60000 * 52000) + 4e5;
let tokIn = tokDay * .7, tokOut = tokDay - tokIn, cacheHit = .62, slotAcc = 0;
const slotCur = new Array(13).fill(0);
const slots = Array.from({length: NSLOT}, () => ({sec: SLOT, a: TOKR.map((r, i) => (i === 0 || Math.random() < .8) ? r * SLOT * rnd(.55, 1.45) : 0)}));
const sumTOKR = TOKR.reduce((p, v) => p + v, 0);
AG.slice(0, 13).forEach((a, i) => { a.tok = tokDay * TOKR[i] / sumTOKR * rnd(.85, 1.15); });
const costDay = () => (tokIn * (1 - cacheHit) * PRICE.inMiss + tokIn * cacheHit * PRICE.inHit + tokOut * PRICE.out) / 1e6;
const slotRate = q => q.a.reduce((p, v) => p + v, 0) / q.sec * 60;
const curRate = () => slotRate(slots[slots.length - 1]);
function tokenStep(dt){
  const ph = Math.floor(simT * 2);
  for (let i = 0; i < 13; i++) {
    const a = AG[i], on = i === 0 || (a.cur && a.at === 'seat' && !a.path.length);
    if (!on) continue;
    const amt = TOKR[i] * dt * (.55 + .9 * hn(i * 31 + ph));
    slotCur[i] += amt; a.tok += amt; tokDay += amt; tokIn += amt * INR[i]; tokOut += amt * (1 - INR[i]);
    bins[bins.length - 1].tok += amt;
    if (a.cur) a.cur.tok = (a.cur.tok || 0) + amt;
  }
  cacheHit = clamp(cacheHit + (Math.random() - .5) * .01 * dt, .55, .7);
  slotAcc += dt;
  if (slotAcc >= SLOT) { slots.push({sec: slotAcc, a: slotCur.slice()}); slotCur.fill(0); slotAcc = 0; if (slots.length > NSLOT) slots.shift(); }
}

function newTask(wi){
  const w = WF[wi];
  const t = {id: 'T-' + pad(++tid, 3), wf: wi, name: pick(w.names), stage: 0, rework: 0, ver: 1, born: simT,
    req: 8 + ((Math.random() * 8) | 0), cites: 4 + ((Math.random() * 16) | 0), words: 600 + ((Math.random() * 1800) | 0),
    tone: rnd(.78, .95), dup: rnd(.01, .06), fail: false, failIdx: 0, score: .9, last: -1};
  tasks.push(t);
  return t;
}
const nameOf = i => AG[i].k;
function log(ai, verb, text, kind){
  feed.unshift({t: hms(new Date()), a: ai, verb, text, kind: kind || '', fresh: true});
  if (feed.length > 40) feed.pop();
  feedDirty = true;
}
function say(a, text){ a.bub = {text, born: animT, until: animT + 2.8}; a.say = text; }
function flowHit(i){ flowIdx = i; flowT = animT; }

/* --- 搬运动画：任务包沿弧线飞向下一个智能体 --- */
function packet(p, q, col, done){
  const d = Math.hypot(q.x - p.x, q.y - p.y);
  packets.push({x1: p.x, y1: p.y - 14, x2: q.x, y2: q.y - 14, cx: (p.x + q.x) / 2, cy: Math.min(p.y, q.y) - 30 - Math.min(150, d * .32), t: 0, dur: clamp(d / 430, .7, 1.7), col, done});
}
function bez(k, u){ const v = 1 - u; return [v * v * k.x1 + 2 * v * u * k.cx + u * u * k.x2, v * v * k.y1 + 2 * v * u * k.cy + u * u * k.y2]; }

/* --- 走动 --- */
function freeCouch(a){ if (a.couch >= 0) { COUCH[a.couch].who = -1; a.couch = -1; } }
function goSeat(a){
  freeCouch(a); a.at = 'away';
  a.path = route(a, a.seat);
  a.after = () => { a.at = 'seat'; };
}
function goLounge(a){
  const free = COUCH.findIndex(s => s.who < 0);
  a.at = 'away';
  if (free >= 0 && Math.random() < .65) {
    COUCH[free].who = a.i; a.couch = free;
    a.path = route(a, COUCH[free]);
    a.after = () => { a.at = 'couch'; say(a, pick(['沙发上等活','喝口水，等派单','手上清空了'])); };
  } else {
    const s = pick(SPOTS);
    a.path = route(a, {x: s.x + rnd(-12, 12), y: s.y});
    a.after = () => { a.at = 'spot'; say(a, s.say); };
  }
}
const walkers = () => workers.filter(a => a.path.length || a.carry).length;

/* --- 工作流转 --- */
function startWork(a){
  const t = a.inbox.shift();
  a.cur = t; a.prog = 0; a.idleT = 0; a.dur = rnd(8, 14) * a.sp;
  if (a.i === PROOF) {
    t.fail = Math.random() < .12 && t.rework < 2;
    t.failIdx = (Math.random() * 5) | 0;
    t.score = t.fail ? rnd(.58, .76) : rnd(.82, .97);
    rv.cur = t; rv.by = t.last >= 0 ? t.last : WF[t.wf].path[Math.max(0, t.stage - 1)];
    flowHit(4);
  } else flowHit(a.i === 2 ? 1 : 3);
  say(a, pick(a.ph));
  log(a.i, '接手', `${t.id} ${t.name}`);
}
function finishStage(a){
  const t = a.cur, path = WF[t.wf].path;
  a.cur = null; a.prog = 0; a.idleT = 0; t.last = a.i;
  if (a.i === PROOF) recordReview(t);
  if (a.i === PROOF && t.fail) {
    t.rework++; t.ver++; t.stage--; t.fail = false; failN++; bins[bins.length - 1].r++;
    maxReworkSeen = Math.max(maxReworkSeen, t.rework);
    const b = AG[path[t.stage]], item = CHECKS[t.failIdx].n;
    say(a, `打回 · ${item}不过`);
    log(a.i, '打回', `${t.id} ${item} → ${b.k} 重写`, 'bad');
    packet(a.seat, b.seat, C.bad, () => { b.inbox.push(t); say(b, '收到，马上改'); });
    shred(); flyRework();
    crawl.bugs++;
    spiderGo({kind: 'rework', rect: () => deskRect(b), text: `打回 ${t.id} · ${item}`, lock: true, dur: 2.4, card: -1}, true);
    spiderGo({kind: 'rework', rect: () => R.chk, text: `${item} DROP → ${b.k} 重写`, dur: 1.6, card: -1});
    return;
  }
  if (a.i === PROOF) passN++;
  if (t.stage < path.length - 1) {
    t.stage++;
    const b = AG[path[t.stage]];
    log(a.i, '交接', `${t.id} ${t.name} → ${b.k}`);
    if (walkers() < 3 && Math.random() < .45 && b !== a) {
      a.at = 'away'; a.carry = t;
      say(a, `交给 ${b.k} · ${t.name}`);
      a.path = route(a, b.visit);
      a.after = () => { b.inbox.push(t); say(b, '收到 · ' + t.id); a.carry = null; ring(b.seat, a.col); goSeat(a); };
    } else {
      say(a, pick([`好了，交给 ${b.k}`, `${b.k} 接一下`, `${t.id} 我这步完了`]));
      packet(a.seat, b.seat, C.cyan, () => b.inbox.push(t));
    }
  } else deliver(a, t);
}
function deliver(a, t){
  const w = WF[t.wf], cyc = simT - t.born;
  total++; a.outs++; bins[bins.length - 1].d++;
  cycles.push(cyc); if (cycles.length > 40) cycles.shift();
  tasks.splice(tasks.indexOf(t), 1);
  say(a, `交付 ${t.id} ✓`);
  log(a.i, '交付', `${t.id} ${t.name} → ${CH[w.ch].zh}`, 'ship');
  packet(a.seat, chPt(w.ch), C.good, () => ring(chPt(w.ch), C.good));
  flowHit(5); flyDeliver(a, t);
  if (Math.random() < .3) spiderGo({kind: 'ship', rect: () => R.flyHud, text: `交付 ${t.id} · +1`, dur: 1.3, card: -1});
}
function dispatch(){
  // CHIEF 看谁闲：优先派给路径里空闲智能体最多的工作流
  const free = a => !a.cur && !a.inbox.length;
  const score = WF.map((w, i) => ({i, s: w.path.reduce((n, ai, k) => n + (free(AG[ai]) ? (k === 0 ? 2 : 1) : 0), 0) + Math.random() * .8}));
  score.sort((p, q) => q.s - p.s);
  const wi = Math.random() < .85 ? score[0].i : (Math.random() * WF.length) | 0;
  const t = newTask(wi), b = AG[WF[wi].path[0]];
  lastDispatch = t.id;
  say(AG[0], `${t.id} 拆好了，${b.k} 先上`);
  log(0, '派单', `${t.id} ${t.name} → ${b.k}`);
  packet(CHIEF_PT, b.seat, C.joint, () => b.inbox.push(t));
  flowHit(2); flyDispatch(wi);
  if (Math.random() < .35 && SP.q.length === 0) spiderGo({kind: 'dispatch', rect: () => R.cards[b.i], text: `派单 ${t.id} → ${b.k}`, dur: 1.3, card: b.i});
}

/* --- 质检记录 --- */
const rv = {cur: null, by: 3, last: null};
function recordReview(t){
  scores.push({v: t.score, col: AG[rv.by] ? AG[rv.by].col : C.ink, bad: t.fail});
  if (scores.length > 30) scores.shift();
  reviews.unshift({n: 4100 + passN + failN, id: t.id, name: t.name, ok: !t.fail, item: t.fail ? CHECKS[t.failIdx].n : '全部通过', dur: Math.round(simT - t.born)});
  if (reviews.length > 3) reviews.pop();
  rv.last = {t: Object.assign({}, t), fail: t.fail, failIdx: t.failIdx, next: t.fail ? nameOf(WF[t.wf].path[t.stage - 1]) : (t.stage < WF[t.wf].path.length - 1 ? nameOf(WF[t.wf].path[t.stage + 1]) : CH[WF[t.wf].ch].zh)};
  rv.cur = null;
}

/* --- 小特效 --- */
function shred(){ for (let k = 0; k < 16; k++) papers.push({x: 70 + rnd(-16, 16), y: 450, vx: rnd(-50, 50), vy: rnd(-150, -50), r: rnd(0, TAU), vr: rnd(-6, 6), life: rnd(.9, 1.5)}); }
function ring(p, col){ rings.push({x: p.x, y: p.y - 6, born: animT, col}); }

/* ================= 4. 初始状态：开屏就是忙碌的 ================= */
if (!CEO_LIVE) (function seed(){
  const lounge = [11, 12];
  for (const a of workers) {
    if (lounge.includes(a.i)) continue;
    const wis = WF.map((w, i) => i).filter(i => WF[i].path.includes(a.i));
    const wi = pick(wis), t = newTask(wi);
    t.stage = WF[wi].path.indexOf(a.i); t.born = -rnd(10, 60); t.last = t.stage > 0 ? WF[wi].path[t.stage - 1] : -1;
    a.cur = t; a.prog = rnd(.1, .85); a.dur = rnd(8, 14) * a.sp; a.say = pick(a.ph);
    if (a.i === PROOF) { t.fail = false; t.failIdx = 2; t.score = rnd(.84, .95); rv.cur = t; rv.by = t.last >= 0 ? t.last : 3; }
  }
  [[PROOF, 0], [3, 1], [12, 3]].forEach(([ai, k]) => {
    const wis = WF.map((w, i) => i).filter(i => WF[i].path.includes(ai)), wi = wis[k % wis.length], t = newTask(wi);
    t.stage = WF[wi].path.indexOf(ai); t.born = -rnd(5, 30); AG[ai].inbox.push(t);
  });
  lounge.forEach((ai, k) => { const a = AG[ai]; a.at = 'couch'; a.couch = k + 1; COUCH[k + 1].who = ai; a.x = COUCH[k + 1].x; a.y = COUCH[k + 1].y; a.say = '沙发上等活'; });
  say(AG[3], '开头 5 秒先给结果'); say(AG[9], '高光切 6 段'); say(AG[0], 'T-040 拆好了，SCOUT 先上');
  for (let k = 0; k < 24; k++) scores.push({v: Math.random() < .1 ? rnd(.6, .76) : rnd(.82, .97), col: pick(workers).col, bad: false});
  scores.forEach(s => { if (s.v < .8) s.bad = true; });
  const verbs = ['接手', '交接', '交付', '派单'];
  let back = Date.now();
  for (let k = 0; k < 22; k++) {
    back -= rnd(900, 2600);
    const a = pick(AG.slice(0, 13)), w = pick(WF), v = a.i === 0 ? '派单' : pick(verbs.slice(0, 3));
    const text = v === '派单' ? `T-0${pad(39 - k)} ${pick(w.names)} → ${nameOf(w.path[0])}` : v === '交付' ? `T-0${pad(30 - k)} ${pick(w.names)} → ${CH[w.ch].zh}` : `T-0${pad(35 - k)} ${pick(w.names)}`;
    feed.push({t: hms(new Date(back)), a: a.i, verb: v, text, kind: v === '交付' ? 'ship' : ''});
  }
  reviews.push({n: 4517, id: 'T-037', name: '落地页改版', ok: true, item: '全部通过', dur: 44}, {n: 4516, id: 'T-035', name: '社群活动文案', ok: false, item: '合规敏感词', dur: 39}, {n: 4515, id: 'T-033', name: '周报数据汇总', ok: true, item: '全部通过', dur: 51});
  packet(CHIEF_PT, AG[1].seat, C.joint, () => AG[1].inbox.push(newTask(9)));
})();

/* ================= 5. 每帧推进 ================= */
function simStep(dt){
  chiefT -= dt;
  if (chiefT <= 0) { chiefT = rnd(1.5, 2.8); if (tasks.length < 22) dispatch(); }
  for (const a of workers) {
    if (a.path.length) {
      const p = a.path[0], dx = p.x - a.x, dy = p.y - a.y, d = Math.hypot(dx, dy), st = 165 * dt;
      if (Math.abs(dx) > .5) a.look = Math.sign(dx);
      if (d <= st) { a.x = p.x; a.y = p.y; a.path.shift(); if (!a.path.length && a.after) { const f = a.after; a.after = null; f(); } }
      else { a.x += dx / d * st; a.y += dy / d * st; }
      continue;
    }
    if (a.carry) continue;
    if (!a.cur) {
      if (a.inbox.length) { if (a.at !== 'seat') goSeat(a); else startWork(a); }
      else if (a.at === 'seat') { a.idleT += dt; if (a.idleT > 7 && Math.random() < dt * .25) goLounge(a); }
    } else if (a.at === 'seat') {
      a.prog += dt / a.dur;
      if (a.prog >= 1) finishStage(a);
    }
  }
  for (let i = packets.length - 1; i >= 0; i--) { const k = packets[i]; k.t += dt / k.dur; if (k.t >= 1) { packets.splice(i, 1); k.done && k.done(); } }
  for (let i = papers.length - 1; i >= 0; i--) { const p = papers[i]; p.vy += 260 * dt; p.x += p.vx * dt; p.y += p.vy * dt; p.r += p.vr * dt; p.life -= dt; if (p.life <= 0) papers.splice(i, 1); }
  crawl.pages += Math.random() < dt * 3 ? 1 : 0;
  crawl.read += Math.random() < dt * 2.4 ? 1 : 0;
  const m = nowMin();
  if (m !== binMin) { binMin = m; bins.shift(); bins.push({d: 0, r: 0, tok: 0}); }
  tokenStep(dt);
}

/* ================= 6. 作战室绘制 ================= */
const stageEl = $('#stage'), sc = $('#sc'), sctx = sc.getContext('2d');
let SK = 1, layer = null;

function drawMark(c, x, y, s, col){
  const k = s / 32;
  c.save(); c.translate(x - 16 * k, y - 16 * k); c.scale(k, k);
  c.strokeStyle = col; c.lineWidth = 2; c.lineCap = 'round'; c.lineJoin = 'round';
  const L = [[13,13,8,7,5,2],[12,15,5,12,1,13],[12,17,5,19,1,23],[13,19,9,25,6,30]];
  c.beginPath();
  for (const [a, b, p, q, u, v] of L) { c.moveTo(a, b); c.lineTo(p, q); c.lineTo(u, v); c.moveTo(32 - a, b); c.lineTo(32 - p, q); c.lineTo(32 - u, v); }
  c.stroke();
  c.fillStyle = col; c.beginPath(); c.ellipse(16, 16, 4.6, 6, 0, 0, TAU); c.fill();
  c.restore();
}
function poly(c, pts){ c.moveTo(pts[0][0], pts[0][1]); for (let i = 1; i < pts.length; i++) c.lineTo(pts[i][0], pts[i][1]); c.closePath(); }
const ngon = (n, R, rot) => Array.from({length: n}, (_, i) => [Math.cos(rot + i * TAU / n) * R, Math.sin(rot + i * TAU / n) * R]);
function shapePath(c, s, r){
  c.beginPath();
  switch (s) {
    case 'square': rr(c, -r, -r, 2 * r, 2 * r, r * .32); break;
    case 'box': rr(c, -r * 1.05, -r * .92, 2.1 * r, 1.84 * r, r * .16); break;
    case 'tri': poly(c, [[0, -r * 1.25], [r * 1.15, r * .8], [-r * 1.15, r * .8]]); break;
    case 'tridown': poly(c, [[-r * 1.15, -r * .85], [r * 1.15, -r * .85], [0, r * 1.2]]); break;
    case 'diamond': poly(c, [[0, -r * 1.28], [r * 1.12, 0], [0, r * 1.28], [-r * 1.12, 0]]); break;
    case 'hex': poly(c, ngon(6, r * 1.1, Math.PI / 6)); break;
    case 'octa': poly(c, ngon(8, r * 1.06, Math.PI / 8)); break;
    case 'blob': c.ellipse(0, r * .08, r * 1.22, r * .9, 0, 0, TAU); break;
    case 'pill': rr(c, -r * 1.28, -r * .82, r * 2.56, r * 1.64, r * .82); break;
    case 'ghost': c.arc(0, -r * .1, r, Math.PI, 0); c.lineTo(r, r * .95); for (let k = 0; k < 3; k++) { c.lineTo(r - (k + .5) * 2 * r / 3, r * .62); c.lineTo(r - (k + 1) * 2 * r / 3, r * .95); } c.closePath(); break;
    case 'drop': c.arc(0, r * .22, r * .96, -.42, Math.PI + .42); c.lineTo(0, -r * 1.3); c.closePath(); break;
    default: c.arc(0, 0, r, 0, TAU);
  }
}
function drawBody(c, a, x, y, r, opt){
  opt = opt || {};
  c.save(); c.translate(x, y);
  shapePath(c, a.shape, r);
  c.fillStyle = a.col; c.fill();
  c.lineWidth = 1; c.strokeStyle = 'rgba(0,0,0,.35)'; c.stroke();
  if (a.shape === 'robot') {
    c.strokeStyle = '#2a2928'; c.lineWidth = 3; c.beginPath(); c.arc(0, -1, r + 2.5, Math.PI * 1.08, Math.PI * 1.92); c.stroke();
    c.fillStyle = '#2a2928'; rr(c, -r - 5, -5, 6, 11, 2); c.fill(); rr(c, r - 1, -5, 6, 11, 2); c.fill();
    c.fillStyle = C.joint; c.beginPath(); c.arc(-r - 2, 0, 1.6, 0, TAU); c.fill(); c.beginPath(); c.arc(r + 2, 0, 1.6, 0, TAU); c.fill();
  }
  const light = lum(a.col) > .8, ex = r * .38, ey = -r * .12, er = r * .3, bl = opt.blink ? .15 : 1, lx = (opt.look || 0) * er * .45;
  if (light) {
    c.fillStyle = '#1f1f1f';
    c.beginPath(); c.ellipse(-ex + lx * .6, ey, er * .55, er * .95 * bl, 0, 0, TAU); c.fill();
    c.beginPath(); c.ellipse(ex + lx * .6, ey, er * .55, er * .95 * bl, 0, 0, TAU); c.fill();
  } else {
    c.fillStyle = '#f8f3e6';
    c.beginPath(); c.ellipse(-ex, ey, er, er * bl, 0, 0, TAU); c.fill();
    c.beginPath(); c.ellipse(ex, ey, er, er * bl, 0, 0, TAU); c.fill();
    if (bl > .5) { c.fillStyle = '#171717'; c.beginPath(); c.arc(-ex + lx, ey + 1, er * .5, 0, TAU); c.fill(); c.beginPath(); c.arc(ex + lx, ey + 1, er * .5, 0, TAU); c.fill(); }
  }
  c.restore();
}
function drawSpiderIcon(c, x, y, s){
  c.save(); c.translate(x, y); c.scale(s / 28, s / 28);
  c.strokeStyle = C.cyan; c.lineWidth = 1.6; c.lineCap = 'round';
  const legs = [[-5,-4,-11,-10,-14,-4],[-5,-1,-12,-3,-15,3],[-5,2,-12,5,-14,11],[-4,4,-8,10,-6,14]];
  c.beginPath();
  for (const [a, b, p, q, u, v] of legs) { c.moveTo(a, b); c.lineTo(p, q); c.lineTo(u, v); c.moveTo(-a, b); c.lineTo(-p, q); c.lineTo(-u, v); }
  c.stroke();
  c.fillStyle = C.joint;
  for (const [, , p, q] of legs) { c.beginPath(); c.arc(p, q, 1.8, 0, TAU); c.fill(); c.beginPath(); c.arc(-p, q, 1.8, 0, TAU); c.fill(); }
  rr(c, -5, -6, 10, 12, 2); c.fillStyle = '#1b1b1b'; c.fill(); c.strokeStyle = C.cyan; c.lineWidth = 1.6; c.stroke();
  c.fillStyle = C.joint; c.beginPath(); c.arc(0, 0, 2, 0, TAU); c.fill();
  c.restore();
}
function plant(c, x, y, s){
  s = s || 1;
  c.save(); c.translate(x, y); c.scale(s, s);
  const leaves = [[-.9, 18], [-.45, 22], [0, 24], [.45, 22], [.9, 18], [-1.3, 14], [1.3, 14]];
  for (const [a, l] of leaves) { c.save(); c.rotate(a * .55); c.fillStyle = a === 0 ? '#FFC928' : '#FFC928'; c.beginPath(); c.ellipse(0, -l * .55 - 4, 4.2, l * .55, 0, 0, TAU); c.fill(); c.restore(); }
  c.fillStyle = '#2e2d2c'; c.beginPath(); c.moveTo(-9, -4); c.lineTo(9, -4); c.lineTo(7, 10); c.lineTo(-7, 10); c.closePath(); c.fill();
  c.fillStyle = '#3e3c39'; c.fillRect(-10, -6, 20, 3);
  c.restore();
}
function banner(c, x, y){
  c.fillStyle = '#1d1d1d'; c.strokeStyle = '#3a3937'; c.lineWidth = 1;
  c.beginPath(); c.moveTo(x, y); c.lineTo(x + 38, y); c.lineTo(x + 38, y + 104); c.lineTo(x + 19, y + 90); c.lineTo(x, y + 104); c.closePath(); c.fill(); c.stroke();
  c.strokeStyle = '#514f4a'; c.beginPath(); c.moveTo(x - 4, y); c.lineTo(x + 42, y); c.stroke();
  drawMark(c, x + 19, y + 46, 26, '#f3eee1');
}
function deskStatic(c, x, y){
  c.fillStyle = C.metal; c.fillRect(x - 3, y - 12, 6, 8);
  rr(c, x - 38, y - 52, 76, 42, 3); c.fillStyle = '#2d2c2b'; c.fill(); c.strokeStyle = '#41403c'; c.lineWidth = 1; c.stroke();
  c.beginPath(); c.moveTo(x - 54, y - 6); c.lineTo(x + 54, y - 6); c.lineTo(x + 60, y + 8); c.lineTo(x - 60, y + 8); c.closePath(); c.fillStyle = C.desk; c.fill();
  c.strokeStyle = 'rgba(255,255,255,.07)'; c.beginPath(); c.moveTo(x - 54, y - 6); c.lineTo(x + 54, y - 6); c.stroke();
  c.fillStyle = C.deskFront; c.fillRect(x - 60, y + 8, 120, 7);
  c.fillStyle = '#212020'; c.fillRect(x - 58, y + 15, 4, 22); c.fillRect(x + 54, y + 15, 4, 22);
  rr(c, x - 18, y - 2, 36, 6, 1.5); c.fillStyle = '#53514c'; c.fill();
  c.beginPath(); c.ellipse(x + 28, y + 1, 3, 4, 0, 0, TAU); c.fill();
  rr(c, x - 12, y + 18, 24, 18, 4); c.fillStyle = '#232222'; c.fill(); c.strokeStyle = '#3e3c3a'; c.stroke();
  c.beginPath(); c.ellipse(x, y + 39, 14, 4, 0, 0, TAU); c.fillStyle = '#2b2a29'; c.fill();
  c.strokeStyle = '#3e3c3a'; c.beginPath(); c.moveTo(x, y + 43); c.lineTo(x, y + 48); c.moveTo(x - 9, y + 50); c.lineTo(x + 9, y + 50); c.stroke();
}

function buildLayer(){
  const cv = document.createElement('canvas');
  cv.width = Math.round(SW * SK); cv.height = Math.round(SH * SK);
  const c = cv.getContext('2d'); c.setTransform(SK, 0, 0, SK, 0, 0);
  c.fillStyle = C.floor; c.fillRect(0, 0, SW, SH);
  // 后墙 + 左墙
  c.fillStyle = C.wall; c.fillRect(150, 0, SW - 150, 168);
  c.strokeStyle = 'rgba(255,255,255,.025)'; c.lineWidth = 1;
  for (let x = 190; x < SW; x += 76) { c.beginPath(); c.moveTo(x, 0); c.lineTo(x, 168); c.stroke(); }
  c.beginPath(); c.moveTo(0, 0); c.lineTo(150, 0); c.lineTo(150, 168); c.lineTo(0, 252); c.closePath(); c.fillStyle = C.wall2; c.fill();
  const g = c.createLinearGradient(0, 168, 0, SH); g.addColorStop(0, '#1d1c1d'); g.addColorStop(1, '#141415');
  c.beginPath(); c.moveTo(0, 252); c.lineTo(150, 168); c.lineTo(SW, 168); c.lineTo(SW, SH); c.lineTo(0, SH); c.closePath(); c.fillStyle = g; c.fill();
  c.strokeStyle = 'rgba(255,255,255,.022)';
  for (let k = -8; k <= 16; k++) { c.beginPath(); c.moveTo(638 + k * 30, 168); c.lineTo(638 + k * 150, SH); c.stroke(); }
  for (const y of [214, 270, 340, 420, 510]) { c.beginPath(); c.moveTo(0, y); c.lineTo(SW, y); c.stroke(); }
  c.strokeStyle = '#31302f'; c.lineWidth = 2; c.beginPath(); c.moveTo(0, 252); c.lineTo(150, 168); c.lineTo(SW, 168); c.stroke();
  // 大屏外框
  rr(c, 404, 26, 468, 156, 4); c.fillStyle = '#2d2c2b'; c.fill(); c.strokeStyle = '#474541'; c.lineWidth = 1.5; c.stroke();
  c.fillStyle = C.screen; c.fillRect(410, 32, 456, 144);
  banner(c, 318, 22); banner(c, 920, 22);
  // 左墙屏框（斜）
  c.save(); c.transform(1, -22 / 114, 0, 1, 14, 62);
  rr(c, -4, -4, 122, 122, 3); c.fillStyle = '#2d2c2b'; c.fill(); c.fillStyle = C.screen; c.fillRect(0, 0, 114, 114);
  c.restore();
  // 柜子 + 手办
  c.fillStyle = '#292928'; c.beginPath(); c.moveTo(34, 290); c.lineTo(144, 290); c.lineTo(138, 298); c.lineTo(28, 298); c.closePath(); c.fill();
  c.fillStyle = '#212020'; c.fillRect(28, 298, 110, 44); c.strokeStyle = '#393836'; c.lineWidth = 1; c.strokeRect(28.5, 298.5, 109, 43);
  rr(c, 72, 304, 40, 32, 3); c.fillStyle = '#2c2b2a'; c.fill(); c.strokeStyle = '#474541'; c.stroke();
  drawMark(c, 92, 320, 18, '#e4e0d4');
  c.fillStyle = C.mute; c.font = `700 7px ${MONO}`; c.fillText(CEO_LIVE ? '资料柜' : 'KB · 知识库', 34, 336);
  if (!CEO_LIVE) [[4, 46], [9, 66], [10, 120]].forEach(([ai, x]) => drawBody(c, AG[ai], x, 281, 6, {look: 0}));
  // 碎纸机
  c.fillStyle = '#2b2a29'; c.fillRect(34, 456, 72, 66); c.strokeStyle = '#41403c'; c.strokeRect(34.5, 456.5, 71, 65);
  c.fillStyle = '#393836'; c.beginPath(); c.moveTo(38, 448); c.lineTo(102, 448); c.lineTo(106, 456); c.lineTo(34, 456); c.closePath(); c.fill();
  c.fillStyle = '#f1ede0';
  for (let k = 0; k < 9; k++) { const x = 44 + k * 6; c.beginPath(); c.moveTo(x, 448); c.lineTo(x + 2, 438 - (k % 3) * 3); c.lineTo(x + 4, 448); c.closePath(); c.fill(); }
  c.fillStyle = '#f1ede0'; c.fillRect(38, 494, 64, 14); c.fillStyle = '#212020'; c.font = `800 6.5px ${MONO}`; c.textAlign = 'center'; c.fillText(CEO_LIVE ? '废稿机' : 'REJECTS 废稿机', 70, 504); c.textAlign = 'left';
  // 沙发
  rr(c, 548, 492, 180, 24, 7); c.fillStyle = '#242323'; c.fill(); c.strokeStyle = '#3a3936'; c.lineWidth = 1; c.stroke();
  for (let k = 0; k < 3; k++) { rr(c, 552 + k * 58, 512, 56, 20, 4); c.fillStyle = '#2c2b2a'; c.fill(); c.strokeStyle = '#3e3c39'; c.stroke(); }
  rr(c, 538, 498, 16, 40, 5); c.fillStyle = '#242323'; c.fill(); c.stroke(); rr(c, 722, 498, 16, 40, 5); c.fill(); c.stroke();
  rr(c, 596, 540, 84, 14, 3); c.fillStyle = '#202020'; c.fill(); c.strokeStyle = '#393835'; c.stroke(); drawMark(c, 638, 547, 12, '#dcd7cc');
  // 工位
  if (!CEO_LIVE) for (const a of workers) deskStatic(c, a.desk.x, a.desk.y);
  // 总调度台
  rr(c, 1104, 196, 46, 28, 2); c.fillStyle = '#2d2c2b'; c.fill(); c.strokeStyle = '#41403c'; c.stroke(); c.fillStyle = C.screen; c.fillRect(1107, 199, 40, 22);
  c.beginPath(); c.moveTo(1092, 226); c.lineTo(1300, 226); c.lineTo(1308, 240); c.lineTo(1084, 240); c.closePath(); c.fillStyle = C.desk; c.fill();
  c.fillStyle = C.deskFront; c.fillRect(1084, 240, 224, 24); c.strokeStyle = '#3a3937'; c.strokeRect(1084.5, 240.5, 223, 23);
  drawMark(c, 1196, 252, 16, '#e4e0d4');
  c.fillStyle = '#44433f'; rr(c, 1238, 216, 20, 9, 2); c.fill(); c.fillStyle = '#615f5a'; c.fillRect(1241, 213, 14, 3);
  c.fillStyle = '#e4e0d4'; c.fillRect(1268, 214, 22, 11); c.fillStyle = '#aeaaa1'; for (let k = 0; k < 3; k++) c.fillRect(1271, 216 + k * 3, 16, 1);
  c.fillStyle = C.sticky; c.font = `700 7.5px ${MONO}`; c.textAlign = 'center'; c.fillText(CEO_LIVE ? '总调度台' : 'HEAD OF THE FLOOR · 总调度台', 1196, 276); c.textAlign = 'left';
  // 火箭（今日 MVP）
  c.fillStyle = '#31302f'; c.beginPath(); c.moveTo(1118, 388); c.lineTo(1182, 388); c.lineTo(1188, 396); c.lineTo(1112, 396); c.closePath(); c.fill();
  c.fillStyle = '#242323'; c.fillRect(1112, 396, 76, 30); c.strokeStyle = '#3e3c39'; c.strokeRect(1112.5, 396.5, 75, 29);
  c.fillStyle = '#f0ebde'; c.beginPath(); c.moveTo(1150, 304); c.quadraticCurveTo(1166, 328, 1162, 378); c.lineTo(1138, 378); c.quadraticCurveTo(1134, 328, 1150, 304); c.fill();
  c.fillStyle = '#bbb7ad'; c.beginPath(); c.moveTo(1138, 360); c.lineTo(1128, 384); c.lineTo(1140, 378); c.closePath(); c.fill(); c.beginPath(); c.moveTo(1162, 360); c.lineTo(1172, 384); c.lineTo(1160, 378); c.closePath(); c.fill();
  c.fillStyle = '#31302f'; c.beginPath(); c.arc(1150, 336, 5, 0, TAU); c.fill(); c.strokeStyle = '#9d9a91'; c.lineWidth = 1.5; c.stroke();
  c.fillStyle = '#191819'; c.fillRect(1118, 404, 64, 13); c.strokeStyle = '#514f4a'; c.lineWidth = 1; c.strokeRect(1118.5, 404.5, 63, 12);
  c.fillStyle = '#f3eee1'; c.font = `800 7.5px ${MONO}`; c.textAlign = 'center'; c.fillText(CEO_LIVE ? '交付' : 'TOP AGENT', 1150, 413); c.textAlign = 'left';
  // 雷达
  c.fillStyle = '#31302f'; c.beginPath(); c.moveTo(1116, 516); c.lineTo(1184, 516); c.lineTo(1190, 524); c.lineTo(1110, 524); c.closePath(); c.fill();
  c.fillStyle = '#242323'; c.fillRect(1110, 524, 80, 28); c.strokeStyle = '#3e3c39'; c.strokeRect(1110.5, 524.5, 79, 27);
  c.strokeStyle = '#807d76'; c.lineWidth = 3; c.beginPath(); c.moveTo(1150, 516); c.lineTo(1150, 494); c.stroke();
  c.save(); c.translate(1150, 482); c.rotate(-.55);
  c.fillStyle = '#dcd7cc'; c.beginPath(); c.ellipse(0, 0, 28, 19, 0, 0, TAU); c.fill();
  c.strokeStyle = '#9e9b92'; c.lineWidth = 1; for (let k = 1; k < 4; k++) { c.beginPath(); c.ellipse(0, 0, 28 * k / 4, 19 * k / 4, 0, 0, TAU); c.stroke(); }
  c.beginPath(); c.moveTo(-28, 0); c.lineTo(28, 0); c.moveTo(0, -19); c.lineTo(0, 19); c.stroke();
  c.strokeStyle = '#615f5a'; c.lineWidth = 2; c.beginPath(); c.moveTo(0, 0); c.lineTo(10, -24); c.stroke(); c.fillStyle = '#3e3c39'; c.beginPath(); c.arc(10, -24, 3, 0, TAU); c.fill();
  c.restore();
  c.fillStyle = '#191819'; c.fillRect(1116, 532, 68, 12); c.strokeStyle = '#514f4a'; c.strokeRect(1116.5, 532.5, 67, 11);
  c.fillStyle = '#f3eee1'; c.font = `800 7px ${MONO}`; c.textAlign = 'center'; c.fillText(CEO_LIVE ? '任务雷达' : 'INTAKE RADAR', 1150, 541); c.textAlign = 'left';
  // 机柜
  c.fillStyle = '#31302f'; c.beginPath(); c.moveTo(1244, 292); c.lineTo(1314, 292); c.lineTo(1318, 298); c.lineTo(1240, 298); c.closePath(); c.fill();
  c.fillStyle = '#1f1f1f'; c.fillRect(1240, 298, 78, 252); c.strokeStyle = '#393835'; c.strokeRect(1240.5, 298.5, 77, 251);
  for (let k = 0; k < 14; k++) { c.fillStyle = '#272626'; c.fillRect(1246, 306 + k * 17, 66, 13); }
  c.fillStyle = C.mute; c.font = `700 7px ${MONO}`; c.fillText('GPU ×8', 1250, 545);
  // 军令板
  c.fillStyle = '#1d1d1d'; c.fillRect(1188, 62, 142, 106); c.strokeStyle = '#3e3c3a'; c.strokeRect(1188.5, 62.5, 141, 105);
  c.fillStyle = '#f3eee1'; c.font = `800 7.5px ${MONO}`; c.fillText('DAY 11 MANDATE · 今日军令', 1194, 75);
  c.fillStyle = '#b8f5cf'; c.font = `500 7.5px ${MONO}`;
  ['· CHIEF 只拆不干', '· 一个任务一个负责人', '· 审校不过不发', '· CRAWLER 先读再派', '· 废稿进碎纸机', '· 交付即归档'].forEach((s, k) => c.fillText(s, 1194, 90 + k * 12));
  c.fillStyle = C.sticky; [[1296, 128, -.1], [1310, 140, .12], [1294, 146, .05], [1312, 116, -.06]].forEach(([x, y, r]) => { c.save(); c.translate(x, y); c.rotate(r); c.fillRect(-6, -6, 12, 12); c.restore(); });
  // 时钟框
  c.fillStyle = '#06120c'; c.fillRect(1092, 66, 80, 34); c.strokeStyle = '#1f3a2a'; c.strokeRect(1092.5, 66.5, 79, 33);
  c.fillStyle = '#191819'; c.fillRect(1092, 106, 80, 14); c.strokeStyle = '#514f4a'; c.strokeRect(1092.5, 106.5, 79, 13);
  c.fillStyle = '#f3eee1'; c.font = `800 7px ${MONO}`; c.textAlign = 'center'; c.fillText(CEO_LIVE ? '本地时间' : 'LOCAL TIME', 1132, 116); c.textAlign = 'left';
  // 渠道头像
  if (!CEO_LIVE) CH.forEach((h, i) => { const p = chPt(i); c.beginPath(); c.arc(p.x, p.y, 16, 0, TAU); c.fillStyle = h.col; c.fill(); c.lineWidth = 2.5; c.strokeStyle = '#f8f3e6'; c.stroke();
    c.fillStyle = lum(h.col) > .6 ? '#232222' : '#f8f3e6'; c.font = `900 9.5px ${MONO}`; c.textAlign = 'center'; c.fillText(h.zh, p.x, p.y + 3.5); c.textAlign = 'left'; });
  // 植物
  [[196, 196, 1], [1068, 200, .9], [524, 538, 1.05], [752, 538, 1.05], [196, 548, 1]].forEach(([x, y, s]) => plant(c, x, y, s));
  layer = cv;
}

const queueDepth = () => workers.reduce((s, a) => s + a.inbox.length, 0) + packets.length;
const liveN = () => workers.filter(a => a.cur).length;
const passRate = () => passN / Math.max(1, passN + failN);
const avgCycle = () => cycles.reduce((s, v) => s + v, 0) / cycles.length;

function drawBigScreen(c){
  const x0 = 410, y0 = 32, w = 456, rate = curRate(), over = rate > BUDGET;
  c.save(); c.beginPath(); c.rect(x0, y0, w, 144); c.clip();
  c.fillStyle = C.screen; c.fillRect(x0, y0, w, 144);
  c.fillStyle = '#f3eee1'; c.font = `800 8px ${MONO}`; c.fillText('TOKEN BURN · 消耗速率 / min', x0 + 10, y0 + 14);
  c.fillStyle = C.mute; c.font = `500 7px ${MONO}`; c.fillText('按智能体堆叠 · 每格 2.5s · 粉线 = 预算', x0 + 10, y0 + 24);
  const chips = [['TOKENS', fmtTok(tokDay)], ['INPUT', fmtTok(tokIn)], ['OUTPUT', fmtTok(tokOut)], ['CACHE HIT', Math.round(cacheHit * 100) + '%'], ['COST', '¥' + costDay().toFixed(0)]];
  chips.forEach(([k, v], i) => { const cx = x0 + 168 + i * 56; c.strokeStyle = '#373634'; c.lineWidth = 1; c.strokeRect(cx + .5, y0 + 6.5, 52, 20); c.fillStyle = C.mute; c.font = `500 6px ${MONO}`; c.fillText(k, cx + 4, y0 + 13); c.fillStyle = i === 0 ? C.cyan : i === 4 ? C.sticky : '#f3eee1'; c.font = `700 8px ${MONO}`; c.fillText(String(v), cx + 4, y0 + 23); });
  const top = y0 + 34, bot = y0 + 120, cw = w - 46;
  const all = slots.concat([{sec: Math.max(.4, slotAcc), a: slotCur, live: true}]);
  let mx = BUDGET * 1.25; for (const q of all) mx = Math.max(mx, slotRate(q) * 1.05);
  const Y = v => bot - v / mx * (bot - top), step = (cw - 10) / all.length;
  c.font = `500 6.5px ${MONO}`;
  [0, .5, 1].forEach(k => { const v = mx * k, y = Y(v); c.strokeStyle = 'rgba(255,255,255,.05)'; c.beginPath(); c.moveTo(x0 + 8, y + .5); c.lineTo(x0 + cw, y + .5); c.stroke(); c.fillStyle = C.mute; c.fillText(fmtTok(v), x0 + cw + 6, y + 3); });
  all.forEach((q, i) => {
    const x = x0 + 10 + i * step, bw = Math.max(2, step * .68); let yb = bot;
    c.globalAlpha = q.live ? .55 + .3 * Math.sin(animT * 6) : .92;
    for (let j = 0; j < 13; j++) { const v = q.a[j] / q.sec * 60; if (v <= 0) continue; const hh = v / mx * (bot - top); c.fillStyle = AG[j].col; c.fillRect(x, yb - hh, bw, Math.max(.6, hh - .7)); yb -= hh; }
  });
  c.globalAlpha = 1;
  const by = Y(BUDGET);
  c.setLineDash([3, 3]); c.strokeStyle = C.joint; c.lineWidth = 1; c.beginPath(); c.moveTo(x0 + 8, by); c.lineTo(x0 + cw, by); c.stroke(); c.setLineDash([]);
  c.fillStyle = C.joint; c.font = `700 6.5px ${MONO}`; c.fillText('BUDGET ' + fmtTok(BUDGET) + '/min', x0 + 12, by - 3);
  const ry = Y(rate);
  c.fillStyle = over ? C.bad : C.cyan; c.fillRect(x0 + cw + 2, ry - 6, 42, 12); c.fillStyle = '#1b1b1b'; c.font = `800 7px ${MONO}`; c.fillText(fmtTok(rate), x0 + cw + 5, ry + 3);
  const share = new Array(13).fill(0); let tot = 0;
  for (const q of slots) for (let j = 0; j < 13; j++) { share[j] += q.a[j]; tot += q.a[j]; }
  const tops = share.map((v, j) => [j, v]).sort((p, q) => q[1] - p[1]).slice(0, 4);
  c.font = `700 7px ${MONO}`; let lx = x0 + 10;
  c.fillStyle = C.mute; c.fillText('TOP BURN', lx, y0 + 137); lx += 46;
  tops.forEach(([j, v]) => { const t = `${AG[j].k} ${Math.round(v / Math.max(1, tot) * 100)}%`; c.fillStyle = AG[j].col; c.fillRect(lx, y0 + 131, 7, 7); c.fillStyle = '#f3eee1'; c.fillText(t, lx + 10, y0 + 137); lx += c.measureText(t).width + 22; });
  c.restore();
  c.fillStyle = C.good; c.font = `700 9.5px ${MONO}`; c.textAlign = 'center';
  c.fillText(`TOKENS ${fmtTok(tokDay)} · 成本 ¥${costDay().toFixed(2)} · 单件 ${fmtTok(tokDay / total)} tok · LIVE ${liveN()}/12`, 638, 198);
  c.textAlign = 'left';
}
function drawTicker(c){
  const s = `· CRAWLER READS, CHIEF SPLITS, AGENTS SHIP · DONE ${fmt(total)} · TOKENS ${fmtTok(tokDay)} · ${fmtTok(curRate())}/min · ¥${costDay().toFixed(0)} · LIVE ${liveN()} · QUEUE ${queueDepth()} · PASS ${(passRate() * 100).toFixed(1)}% · LAST DISPATCH ${lastDispatch} · DAY 11 `;
  c.save(); c.beginPath(); c.rect(156, 3, 914, 16); c.clip();
  c.font = `700 8.5px ${MONO}`; c.fillStyle = C.good;
  const tw = c.measureText(s).width, off = (animT * 38) % tw;
  c.fillText(s + s, 156 - off, 14);
  c.restore();
}
function drawLeftScreen(c){
  c.save(); c.transform(1, -22 / 114, 0, 1, 14, 62);
  c.fillStyle = C.mute; c.font = `700 7px ${MONO}`; c.fillText('LOAD · 12 席负载', 6, 11);
  workers.forEach((a, i) => { const on = a.cur && a.at === 'seat'; const v = on ? .2 + a.prog * .8 : .05; c.fillStyle = on ? a.col : '#302f2d'; c.fillRect(6 + i * 8.7, 54 - v * 38, 6, v * 38); });
  const f = Math.floor(animT * 2);
  for (let r = 0; r < 4; r++) for (let q = 0; q < 8; q++) { const busy = workers[(r * 8 + q) % 12].cur; c.fillStyle = hn(r * 8 + q + f * .7) > .55 ? (busy ? C.good : C.bad) : '#252423'; c.globalAlpha = .85; c.fillRect(8 + q * 12.5, 62 + r * 12, 10, 9); }
  c.globalAlpha = 1;
  c.restore();
}
function drawClock(c){ const d = new Date(); c.fillStyle = '#FFC928'; c.font = `800 18px ${MONO}`; c.textAlign = 'center'; c.fillText(`${pad(d.getHours())}:${pad(d.getMinutes())}`, 1132, 90); c.textAlign = 'left'; }
function drawRack(c){ for (let k = 0; k < 14; k++) for (let j = 0; j < 5; j++) { const on = hn(k * 5 + j + Math.floor(animT * (3 + j))) > .45; c.fillStyle = on ? (j === 4 ? C.joint : C.good) : '#31302e'; c.fillRect(1252 + j * 6, 311 + k * 17, 3, 3); } }
function drawRadar(c){ for (let k = 0; k < 3; k++) { const ph = (animT * .7 + k / 3) % 1; c.strokeStyle = hexA(C.good, (1 - ph) * .9); c.lineWidth = 2; c.beginPath(); c.arc(1162, 456, 8 + ph * 26, -1.3, -.2); c.stroke(); } }
function drawMVP(c){
  let best = workers[0]; for (const a of workers) if (a.outs > best.outs) best = a;
  c.fillStyle = best.col; c.font = `800 8px ${MONO}`; c.textAlign = 'center'; c.fillText(`MVP · ${best.k} ${best.outs} 件`, 1150, 440); c.textAlign = 'left';
  const g = .5 + .5 * Math.sin(animT * 3); c.fillStyle = hexA(C.joint, .12 + g * .12); c.beginPath(); c.ellipse(1150, 386, 26, 5, 0, 0, TAU); c.fill();
}
function drawMonitor(c, a){
  const x0 = a.desk.x - 35, y0 = a.desk.y - 49, w = 70, h = 36, on = !!a.cur && a.at === 'seat', t = animT, col = a.col;
  c.save(); c.beginPath(); c.rect(x0, y0, w, h); c.clip();
  c.fillStyle = C.screen; c.fillRect(x0, y0, w, h);
  c.globalAlpha = on ? 1 : .35;
  c.fillStyle = col; c.font = `700 5.5px ${MONO}`; c.fillText(a.k, x0 + 3, y0 + 7);
  if (on) { c.textAlign = 'right'; c.fillStyle = '#f3eee1'; c.fillText(Math.round(a.prog * 100) + '%', x0 + w - 3, y0 + 7); c.textAlign = 'left'; }
  const sp = on ? 1 : 0, f = Math.floor(t * 6) * sp;
  if (a.mon === 'line') {
    c.beginPath();
    for (let i = 0; i <= 22; i++) { const x = x0 + 3 + i * 3, y = y0 + 23 - Math.sin(i * .55 + t * 2.2 * sp + a.i) * 5 - hn(i + f + a.i * 40) * 4; i ? c.lineTo(x, y) : c.moveTo(x, y); }
    c.strokeStyle = col; c.lineWidth = 1; c.stroke();
    c.lineTo(x0 + 69, y0 + 34); c.lineTo(x0 + 3, y0 + 34); c.closePath(); c.fillStyle = hexA(col, .18); c.fill();
  } else if (a.mon === 'bars') {
    for (let i = 0; i < 13; i++) { const v = .2 + hn(i * 3 + f + a.i * 17) * .8; c.fillStyle = col; c.fillRect(x0 + 4 + i * 5, y0 + 33 - v * 22, 3.2, v * 22); }
  } else if (a.mon === 'grid') {
    for (let r = 0; r < 4; r++) for (let q = 0; q < 10; q++) { c.fillStyle = hn(r * 10 + q + f * .5 + a.i * 9) > .5 ? col : '#272625'; c.fillRect(x0 + 4 + q * 6.3, y0 + 11 + r * 5.6, 5, 4.4); }
  } else {
    const n = on ? 1 + Math.floor(a.prog * 18) % 6 : 5;
    for (let i = 0; i < n; i++) { const wv = 18 + hn(i * 13 + Math.floor(a.prog * 18 / 6) + a.i) * 40; c.fillStyle = i === n - 1 && on ? col : hexA(col, .55); c.fillRect(x0 + 4 + (i % 3 === 1 ? 6 : 0), y0 + 12 + i * 4, wv, 2); }
  }
  if (!on) { c.globalAlpha = 1; c.fillStyle = C.dim; c.font = `700 7px ${MONO}`; c.textAlign = 'center'; c.fillText(a.at === 'seat' ? 'IDLE' : 'AWAY', a.desk.x, y0 + 24); c.textAlign = 'left'; }
  c.restore(); c.globalAlpha = 1;
}
function drawChar(c, a){
  const moving = a.path.length > 0, r = a.i === 0 ? 13 : 11, working = !!a.cur && a.at === 'seat' && !moving;
  const bob = moving ? Math.sin(animT * 14 + a.i) * 1.2 : working ? Math.sin(animT * 6 + a.i) * .6 : Math.sin(animT * 2 + a.i) * .8;
  const x = a.x, y = a.y + bob;
  c.fillStyle = 'rgba(0,0,0,.45)'; c.beginPath(); c.ellipse(x, a.y + r + 5, r * .95, 3, 0, 0, TAU); c.fill();
  if (moving) {
    rr(c, x - 15, a.y + r + 1, 30, 4, 2); c.fillStyle = '#e8c547'; c.fill();
    c.fillStyle = '#2a2928'; c.beginPath(); c.arc(x - 9, a.y + r + 6, 2.2, 0, TAU); c.fill(); c.beginPath(); c.arc(x + 9, a.y + r + 6, 2.2, 0, TAU); c.fill();
  }
  const arm = working ? Math.sin(animT * 20 + a.i) * 2.2 : moving ? Math.sin(animT * 10) * 1.4 : 0;
  c.fillStyle = a.col;
  c.beginPath(); c.arc(x - r - 4, y + 3 + arm, 2.6, 0, TAU); c.fill();
  c.beginPath(); c.arc(x + r + 4, y + 3 - arm, 2.6, 0, TAU); c.fill();
  if (!CEO_LIVE || !paused) a.blinkT -= 1 / 60;
  const blink = a.blinkT < 0; if (a.blinkT < -.12) a.blinkT = rnd(2, 5);
  drawBody(c, a, x, y, r, {blink, look: moving ? a.look : working ? 0 : Math.sin(animT * .7 + a.i) * .8});
  if (a.carry) { c.fillStyle = '#f8f3e6'; c.fillRect(x + r + 1, y - 9, 10, 13); c.fillStyle = a.col; for (let k = 0; k < 3; k++) c.fillRect(x + r + 3, y - 6 + k * 3, 6, 1); }
  c.fillStyle = a.col; c.font = `800 8px ${MONO}`; c.textAlign = 'center'; c.fillText(a.k, x, y - r - 6); c.textAlign = 'left';
  if (hoverAg === a.i) { c.strokeStyle = C.cyan; c.lineWidth = 1.2; c.beginPath(); c.arc(x, y, r + 9, 0, TAU); c.stroke(); }
}
function drawBubbles(c){
  const list = AG.slice(0, 13).filter(a => a.bub && a.bub.until > animT).sort((p, q) => q.bub.born - p.bub.born).slice(0, 4);
  c.font = `500 9.5px ${MONO}`;
  for (const a of list) {
    const r = a.i === 0 ? 13 : 11, tw = Math.min(200, c.measureText(a.bub.text).width), w = tw + 14, h = 17;
    const k = clamp((animT - a.bub.born) / .2, 0, 1) * clamp((a.bub.until - animT) / .3, 0, 1);
    let bx = clamp(a.x - w / 2, 6, SW - w - 6), by = Math.max(4, a.y - r - 34);
    c.globalAlpha = k;
    rr(c, bx, by, w, h, 3); c.fillStyle = 'rgba(8,10,16,.94)'; c.fill(); c.strokeStyle = hexA(a.col.length === 7 ? a.col : '#f8f3e6', .7); c.lineWidth = 1; c.stroke();
    c.fillStyle = '#f7f2e5'; c.fillText(a.bub.text, bx + 7, by + 12, 200);
    c.globalAlpha = 1;
  }
}
function drawPackets(c){
  for (const k of packets) {
    c.setLineDash([3, 4]); c.strokeStyle = hexA(k.col, .22); c.lineWidth = 1;
    c.beginPath(); c.moveTo(k.x1, k.y1); c.quadraticCurveTo(k.cx, k.cy, k.x2, k.y2); c.stroke(); c.setLineDash([]);
    const u = ease(clamp(k.t, 0, 1)), [hx, hy] = bez(k, u);
    c.beginPath(); for (let j = 0; j <= 8; j++) { const [x, y] = bez(k, Math.max(0, u - .16 * (1 - j / 8))); j ? c.lineTo(x, y) : c.moveTo(x, y); }
    c.globalCompositeOperation = 'lighter'; c.strokeStyle = hexA(k.col, .25); c.lineWidth = 6; c.stroke(); c.strokeStyle = k.col; c.lineWidth = 2; c.stroke();
    c.fillStyle = k.col; c.beginPath(); c.arc(hx, hy, 3.6, 0, TAU); c.fill(); c.globalCompositeOperation = 'source-over';
    c.fillStyle = '#fff'; c.beginPath(); c.arc(hx, hy, 1.4, 0, TAU); c.fill();
  }
}
function drawFx(c){
  for (let i = rings.length - 1; i >= 0; i--) { const g = rings[i], e = animT - g.born; if (e > .8) { rings.splice(i, 1); continue; } c.strokeStyle = hexA(g.col, 1 - e / .8); c.lineWidth = 2; c.beginPath(); c.arc(g.x, g.y, 8 + e * 50, 0, TAU); c.stroke(); }
  c.fillStyle = '#f7f2e5'; for (const p of papers) { c.save(); c.translate(p.x, p.y); c.rotate(p.r); c.globalAlpha = clamp(p.life, 0, 1); c.fillRect(-3, -1.5, 6, 3); c.restore(); } c.globalAlpha = 1;
}
function drawStage(){
  const c = sctx;
  c.setTransform(1, 0, 0, 1, 0, 0); c.globalAlpha = 1; c.globalCompositeOperation = 'source-over';
  if (layer) c.drawImage(layer, 0, 0);
  c.setTransform(SK, 0, 0, SK, 0, 0);
  drawTicker(c); drawLeftScreen(c); drawBigScreen(c); drawClock(c); drawRack(c); drawRadar(c); drawMVP(c);
  for (const a of workers) drawMonitor(c, a);
  drawFx(c); drawPackets(c);
  AG.slice(0, 13).slice().sort((p, q) => p.y - q.y).forEach(a => drawChar(c, a));
  drawBubbles(c);
}

/* --- 悬停提示 --- */
const tip = $('#tip');
let hoverAg = -1;
function stagePt(e){ const r = sc.getBoundingClientRect(); return {x: (e.clientX - r.left) / r.width * SW, y: (e.clientY - r.top) / r.height * SH}; }
function showTip(){
  const a = AG[hoverAg]; if (!a) { tip.hidden = true; return; }
  const st = a.i === 0 ? `队列 ${tasks.length} · 最近派单 ${lastDispatch}` : a.cur ? `${a.cur.id} ${a.cur.name} · ${Math.round(a.prog * 100)}%` : a.path.length ? '在路上' : a.at === 'couch' ? '沙发上等活' : '空闲';
  tip.innerHTML = `<b style="color:${a.col}">${a.k}</b>${a.zh} · ${a.role}<span>${st}</span><span>排队 ${a.inbox.length} · 今日交付 ${a.outs} 件 · token ${fmtTok(a.tok)}</span>`;
  tip.hidden = false;
  const r = stageEl.getBoundingClientRect(), sx = r.width / SW;
  const tw = tip.offsetWidth, th = tip.offsetHeight;
  tip.style.left = clamp(a.x + 20, 8, SW - tw - 8) + 'px';
  tip.style.top = clamp(a.y - th / 2, 8, SH - th - 8) + 'px';
  void sx;
}
sc.addEventListener('pointermove', e => { if(CEO_LIVE)return; const p = stagePt(e); let h = -1, best = 26; AG.slice(0, 13).forEach(a => { const d = Math.hypot(a.x - p.x, a.y - p.y); if (d < best) { best = d; h = a.i; } }); hoverAg = h; showTip(); });
sc.addEventListener('pointerleave', () => { hoverAg = -1; tip.hidden = true; });

/* ================= 7. 巡检蛛（整块屏幕的叠加层） ================= */
const spc = $('#spider'), spx = spc.getContext('2d');
let SK2 = 1;
const R = {cards: [], chk: null, out: null, outEnd: null, rules: [], feed: null, stage: {x: 0, y: 0}, screen: null, code: null};
const board = $('#board'), fitEl = $('#fit');
const boardHeight = () => board.offsetHeight || 1080;
let S = .5;
function bRect(el){ const b = board.getBoundingClientRect(), r = el.getBoundingClientRect(); return {x: (r.left - b.left) / S, y: (r.top - b.top) / S, w: r.width / S, h: r.height / S}; }
function deskRect(a){ return {x: R.stage.x + a.desk.x - 62, y: R.stage.y + a.desk.y - 58, w: 124, h: 108}; }
function measure(){
  R.cards = cardEls.map(c => c ? bRect(c.el) : null);
  R.chk = bRect($('#chk')); R.fly = bRect($('#flyCv')); R.flyHud = bRect($('#fhud')); R.feed = bRect($('#feed')); R.code = bRect($('#code'));
  R.rules = [...SR.querySelectorAll('#rules .row')].map(bRect);
  const st = bRect(stageEl); R.stage = {x: st.x, y: st.y};
  R.screen = {x: st.x + 404, y: st.y + 26, w: 468, h: 156};
}

const LEG_A = [.42, 1.05, 1.85, 2.55], LEG_D = [150, 128, 122, 142], FOOT = ['dot', 'box', 'dot', 'bar'];
const SP = {x: 300, y: 150, vx: 0, vy: 0, ang: .3, legs: [], tgt: null, q: [], mode: 'walk', hold: 0, anchor: null, tag: null, rect: null, lock: false, webs: [], card: -1};
for (const s of [-1, 1]) for (let j = 0; j < 4; j++) { const d = LEG_D[j]; SP.legs.push({a: s * LEG_A[j], d, L1: d * .8, L2: d * .86, side: s, j, front: j < 2, fx: 0, fy: 0, sx: 0, sy: 0, tx: 0, ty: 0, t: -1, grab: false, foot: FOOT[(j + (s > 0 ? 2 : 0)) % 4], bx: 0, by: 0}); }
function plantLegs(){ for (const L of SP.legs) { const a = SP.ang + L.a; L.bx = SP.x + Math.cos(a) * 9; L.by = SP.y + Math.sin(a) * 9; L.fx = SP.x + Math.cos(a) * L.d; L.fy = SP.y + Math.sin(a) * L.d; L.t = -1; } }
function spiderGo(t, urgent){
  if (urgent) SP.q.unshift(t); else SP.q.push(t);
  if (SP.q.length > 4) SP.q.length = 4;
  if (urgent && SP.tgt && SP.tgt.kind !== 'rework') { if (SP.mode === 'hold') release(); SP.tgt = null; }
}
function patrol(){
  const r = Math.random();
  if (r < .4) { const a = pick(workers.filter(w => w.cur).concat(workers)); return {kind: 'patrol', rect: () => deskRect(a), text: a.cur ? `巡检 ${a.k} · ${a.cur.id} ${Math.round(a.prog * 100)}%` : `巡检 ${a.k} · 空闲`, web: true, dur: 2.2, card: -1}; }
  if (r < .58) { const i = (Math.random() * Math.max(1, R.rules.length)) | 0; return {kind: 'patrol', rect: () => R.rules[i], text: '规则核对 ✓', dur: 1.6, card: -1, rule: i}; }
  if (r < .72) return {kind: 'patrol', rect: () => R.screen, text: `token ${fmtTok(curRate())}/min · ${curRate() <= BUDGET ? '预算内 ✓' : '超预算 !'}`, dur: 1.8, card: -1};
  if (r < .86) { const a = pick(workers); return {kind: 'patrol', rect: () => R.cards[a.i], text: `读取 ${a.k} · 排队 ${a.inbox.length}`, dur: 1.5, card: a.i}; }
  if (r < .92 || !hubs.length) return {kind: 'patrol', rect: () => ({x: R.feed.x, y: R.feed.y, w: R.feed.w, h: 46}), text: `读完 ${feed.length} 条日志`, dur: 1.5, card: -1};
  const k = (Math.random() * hubs.length) | 0;
  return {kind: 'patrol', rect: () => hubs[k] && R.fly ? {x: R.fly.x + hubs[k].x - 46, y: R.fly.y + hubs[k].y - 24, w: 64, h: 48} : null, text: `飞轮汇流 · ${WF[hubWf[k]].id} ${WF[hubWf[k]].zh}`, dur: 1.8, card: -1};
}
function nextTarget(){ SP.tgt = SP.q.length ? SP.q.shift() : CEO_LIVE ? null : patrol(); SP.mode = 'walk'; }
function tgtPoint(T){ const r = T.rect(); if (!r) return {x: SP.x, y: SP.y}; return {x: clamp(r.x + r.w / 2, 40, 1880), y: clamp(r.y + r.h / 2, 40, boardHeight()-40)}; }
function arrive(){
  const T = SP.tgt, r = T.rect();
  SP.mode = 'hold'; SP.hold = T.dur; SP.rect = r; SP.lock = !!T.lock; if(!CEO_LIVE)crawl.patrols++;
  SP.tag = {text: T.kind === 'patrol' && T.text.startsWith('巡检') && T.rect ? T.text : T.text, born: animT};
  if (T.card >= 0 && cardEls[T.card]) cardEls[T.card].el.classList.add('hit');
  if (T.rule != null) ruleHit = T.rule;
  if (r) {
    const corners = [[r.x, r.y], [r.x + r.w, r.y], [r.x + r.w, r.y + r.h], [r.x, r.y + r.h]], used = new Set();
    for (const [cx, cy] of corners) {
      let best = null, bd = Infinity;
      for (const L of SP.legs) { if (used.has(L)) continue; const d = Math.hypot(L.fx - cx, L.fy - cy); if (d < bd) { bd = d; best = L; } }
      if (!best) continue; used.add(best);
      let tx = cx, ty = cy; const dx = tx - SP.x, dy = ty - SP.y, D = Math.hypot(dx, dy), lim = (best.L1 + best.L2) * .95;
      if (D > lim) { tx = SP.x + dx / D * lim; ty = SP.y + dy / D * lim; }
      best.grab = true; best.sx = best.fx; best.sy = best.fy; best.tx = tx; best.ty = ty; best.t = 0;
    }
  }
  if (T.web) makeWeb(SP.x, SP.y);
}
function release(){
  SP.legs.forEach(L => { L.grab = false; });
  cardEls.forEach(c => c && c.el.classList.remove('hit'));
  SP.anchor = {x: SP.x, y: SP.y, born: animT};
  SP.mode = 'walk'; SP.tgt = null; SP.tag = null; SP.rect = null; SP.lock = false; ruleHit = -1;
}
function makeWeb(x, y){
  const pts = [{x, y}];
  for (let k = 0; k < 12; k++) { const a = k / 12 * TAU + rnd(-.2, .2), d = rnd(50, 120); pts.push({x: x + Math.cos(a) * d, y: y + Math.sin(a) * d * .8}); }
  const edges = [];
  for (let i = 1; i < pts.length; i++) {
    edges.push([0, i]);
    const ds = pts.map((p, j) => [j, Math.hypot(p.x - pts[i].x, p.y - pts[i].y)]).filter(([j]) => j !== i && j !== 0).sort((p, q) => p[1] - q[1]);
    edges.push([i, ds[0][0]], [i, ds[1][0]]);
  }
  SP.webs.push({pts, edges, born: animT, life: 2.8});
}
function spiderStep(dt){
  if (!SP.tgt) nextTarget();
  const T = SP.tgt;
  if (!T) return;
  if (SP.mode === 'walk') {
    const p = tgtPoint(T), dx = p.x - SP.x, dy = p.y - SP.y, d = Math.hypot(dx, dy);
    if (d < 10) arrive();
    else { const sp = 520 * clamp(d / 240, .2, 1), k = Math.min(1, dt * 5); SP.vx += (dx / d * sp - SP.vx) * k; SP.vy += (dy / d * sp - SP.vy) * k; }
  } else {
    const k = Math.pow(.002, dt); SP.vx *= k; SP.vy *= k;
    SP.hold -= dt; if (SP.hold <= 0) release();
  }
  SP.x += SP.vx * dt; SP.y += SP.vy * dt;
  SP.x = clamp(SP.x, 20, 1900); SP.y = clamp(SP.y, 20, boardHeight()-20);
  const spd = Math.hypot(SP.vx, SP.vy);
  if (spd > 25) SP.ang += wrapPI(Math.atan2(SP.vy, SP.vx) - SP.ang) * Math.min(1, dt * 6);
  let stepping = SP.legs.filter(L => L.t >= 0).length;
  SP.legs.forEach((L, i) => {
    const ba = SP.ang + L.a; L.bx = SP.x + Math.cos(ba) * 9; L.by = SP.y + Math.sin(ba) * 9;
    if (L.t >= 0) { L.t += dt / .15; const k = ease(Math.min(1, L.t)); L.fx = lerp(L.sx, L.tx, k); L.fy = lerp(L.sy, L.ty, k); if (L.t >= 1) { L.t = -1; stepping--; } return; }
    if (L.grab) return;
    const rx = SP.x + Math.cos(ba) * L.d + SP.vx * .2, ry = SP.y + Math.sin(ba) * L.d + SP.vy * .2;
    const off = Math.hypot(L.fx - rx, L.fy - ry);
    if (off > L.d * .42 && stepping < 3) {
      const nb = SP.legs.filter((M, j) => j !== i && ((M.side === L.side && Math.abs(M.j - L.j) === 1) || (M.side !== L.side && M.j === L.j)));
      if (nb.some(M => M.t >= 0)) return;
      L.sx = L.fx; L.sy = L.fy; L.tx = rx + SP.vx * .08 + rnd(-8, 8); L.ty = ry + SP.vy * .08 + rnd(-8, 8); L.t = 0; stepping++;
    }
  });
}
function knee(L){
  const dx = L.fx - L.bx, dy = L.fy - L.by, D0 = Math.hypot(dx, dy) || 1, Rm = L.L1 + L.L2;
  if (D0 >= Rm * .999) return [L.bx + dx / D0 * L.L1, L.by + dy / D0 * L.L1];
  const a = (L.L1 * L.L1 - L.L2 * L.L2 + D0 * D0) / (2 * D0), h = Math.sqrt(Math.max(0, L.L1 * L.L1 - a * a));
  const px = L.bx + dx * a / D0, py = L.by + dy * a / D0, nx = -dy / D0, ny = dx / D0;
  const fx = Math.cos(SP.ang), fy = Math.sin(SP.ang), sgn = L.front ? 1 : -1;
  return (nx * fx + ny * fy) * sgn > 0 ? [px + nx * h, py + ny * h] : [px - nx * h, py - ny * h];
}
function drawSpider(){
  const c = spx;
  c.setTransform(1, 0, 0, 1, 0, 0); c.clearRect(0, 0, spc.width, spc.height);
  c.setTransform(SK2, 0, 0, SK2, 0, 0);
  // 蛛网
  for (let i = SP.webs.length - 1; i >= 0; i--) {
    const W = SP.webs[i], e = animT - W.born; if (e > W.life) { SP.webs.splice(i, 1); continue; }
    const grow = clamp(e / .6, 0, 1), fade = clamp((W.life - e) / .6, 0, 1);
    c.strokeStyle = `rgba(230,232,240,${.5 * fade})`; c.lineWidth = 1;
    c.beginPath();
    for (const [p, q] of W.edges) { const A = W.pts[p], B = W.pts[q]; c.moveTo(A.x, A.y); c.lineTo(lerp(A.x, B.x, grow), lerp(A.y, B.y, grow)); }
    c.stroke();
    c.fillStyle = hexA(C.joint, fade); for (const p of W.pts) { c.beginPath(); c.arc(p.x, p.y, 2.4, 0, TAU); c.fill(); }
  }
  // 拖丝
  if (SP.anchor && SP.mode === 'walk') {
    const e = animT - SP.anchor.born, a = clamp(1 - e / 2.5, 0, 1);
    if (a > 0) { c.setLineDash([3, 5]); c.strokeStyle = hexA(C.cyan, .35 * a); c.lineWidth = 1; c.beginPath(); c.moveTo(SP.anchor.x, SP.anchor.y); c.lineTo(SP.x, SP.y); c.stroke(); c.setLineDash([]); }
  }
  // 锁定框
  if (SP.rect) {
    const r = SP.rect, pul = .6 + .4 * Math.sin(animT * 8), col = SP.lock ? C.joint : C.cyan, L = 12;
    c.fillStyle = hexA(col, .06 * pul); c.fillRect(r.x, r.y, r.w, r.h);
    c.strokeStyle = col; c.lineWidth = 2; c.beginPath();
    c.moveTo(r.x, r.y + L); c.lineTo(r.x, r.y); c.lineTo(r.x + L, r.y);
    c.moveTo(r.x + r.w - L, r.y); c.lineTo(r.x + r.w, r.y); c.lineTo(r.x + r.w, r.y + L);
    c.moveTo(r.x + r.w, r.y + r.h - L); c.lineTo(r.x + r.w, r.y + r.h); c.lineTo(r.x + r.w - L, r.y + r.h);
    c.moveTo(r.x + L, r.y + r.h); c.lineTo(r.x, r.y + r.h); c.lineTo(r.x, r.y + r.h - L);
    c.stroke();
    c.strokeStyle = hexA(col, .35 * pul); c.lineWidth = 1; c.strokeRect(r.x + .5, r.y + .5, r.w - 1, r.h - 1);
    if (SP.lock) {
      const lx = Math.min(1880, r.x + r.w + 8), ly = Math.max(10, r.y - 4);
      rr(c, lx, ly, 34, 34, 6); c.fillStyle = 'rgba(8,20,12,.9)'; c.fill(); c.strokeStyle = C.good; c.lineWidth = 2; c.stroke();
      c.beginPath(); c.arc(lx + 17, ly + 14, 6, Math.PI, 0); c.stroke(); c.fillStyle = C.good; c.fillRect(lx + 9, ly + 14, 16, 12);
      c.fillStyle = C.joint; c.font = `800 10px ${MONO}`; c.fillText(CEO_LIVE ? '退回修改' : 'REWORK LOCKED', lx - 10, ly + 48);
    }
  }
  // 腿
  const P = new Path2D(), knees = [];
  for (const L of SP.legs) { const [kx, ky] = knee(L); knees.push([kx, ky]); P.moveTo(L.bx, L.by); P.lineTo(kx, ky); P.lineTo(L.fx, L.fy); }
  c.lineCap = 'round'; c.lineJoin = 'round';
  c.globalCompositeOperation = 'lighter'; c.strokeStyle = hexA(C.cyan, .16); c.lineWidth = 7; c.stroke(P);
  c.globalCompositeOperation = 'source-over'; c.strokeStyle = C.cyan; c.lineWidth = 2; c.stroke(P);
  SP.legs.forEach((L, i) => {
    if (L.foot === 'box') { c.strokeStyle = C.cyan; c.lineWidth = 1.6; c.strokeRect(L.fx - 30, L.fy - 8, 60, 16); }
    else if (L.foot === 'bar') { c.fillStyle = C.cyan; c.fillRect(L.fx - 16, L.fy - 3, 32, 6); }
    c.fillStyle = C.joint; c.beginPath(); c.arc(L.fx, L.fy, 4, 0, TAU); c.fill();
    c.beginPath(); c.arc(knees[i][0], knees[i][1], 4.4, 0, TAU); c.fill();
    c.fillStyle = '#ffd0e2'; c.beginPath(); c.arc(knees[i][0], knees[i][1], 1.4, 0, TAU); c.fill();
  });
  // 身体
  c.save(); c.translate(SP.x, SP.y); c.rotate(SP.ang);
  c.shadowColor = C.cyan; c.shadowBlur = 14;
  rr(c, -20, -9, 40, 18, 2); c.fillStyle = 'rgba(5,16,24,.95)'; c.fill(); c.strokeStyle = C.cyan; c.lineWidth = 2.2; c.stroke();
  c.shadowBlur = 0;
  c.strokeStyle = hexA(C.cyan, .55); c.lineWidth = 1; c.strokeRect(-14, -4.5, 16, 9);
  c.fillStyle = C.joint; c.beginPath(); c.arc(7, 0, 3.6, 0, TAU); c.fill();
  c.beginPath(); c.arc(25, 0, 5.5, 0, TAU); c.fillStyle = 'rgba(5,16,24,.95)'; c.fill(); c.strokeStyle = C.cyan; c.lineWidth = 1.8; c.stroke();
  c.fillStyle = C.cyan; c.beginPath(); c.arc(27, -2.2, 1.3, 0, TAU); c.fill(); c.beginPath(); c.arc(27, 2.2, 1.3, 0, TAU); c.fill();
  c.restore();
  // 标签
  if (SP.tag) {
    const k = clamp((animT - SP.tag.born) / .22, 0, 1);
    c.font = `800 13px ${MONO}`;
    const tw = c.measureText(SP.tag.text).width, w = tw + 26, h = 26;
    const r = SP.rect;
    let tx = r ? r.x + 6 : SP.x + 24, ty = r ? r.y - h - 10 : SP.y - 64;
    if (ty < 6) ty = r ? r.y + r.h + 10 : SP.y + 40;
    tx = clamp(tx, 6, 1914 - w); ty = clamp(ty, 6, boardHeight()-6-h);
    c.globalAlpha = k;
    c.strokeStyle = hexA(C.cyan, .7); c.lineWidth = 1; c.beginPath(); c.moveTo(SP.x, SP.y); c.lineTo(tx + 10, ty + h / 2); c.stroke();
    rr(c, tx, ty, w, h, 3); c.fillStyle = 'rgba(4,14,20,.95)'; c.fill(); c.strokeStyle = SP.lock ? C.joint : C.cyan; c.lineWidth = 1.6; c.stroke();
    c.fillStyle = SP.lock ? C.joint : C.cyan; c.fillRect(tx + 8, ty + 9, 7, 8);
    c.fillStyle = '#F8F3E6'; c.fillText(SP.tag.text, tx + 20, ty + 17.5);
    c.globalAlpha = 1;
  }
}

/* ================= 8. DOM 面板 ================= */
const cardsEl = $('#cards');
const cardEls = [];
function avatarURL(a){
  const cv = document.createElement('canvas'); cv.width = 56; cv.height = 56;
  const c = cv.getContext('2d'); c.scale(2, 2);
  if (a.shape === 'spider') drawSpiderIcon(c, 14, 14, 28);
  else drawBody(c, a, 14, 15, a.i === 0 ? 9.5 : 9.5, {look: 0});
  return cv.toDataURL();
}
const CARD_ORDER = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13];
function buildCards(){
  cardsEl.innerHTML = '';
  CARD_ORDER.forEach(i => {
    const a = AG[i], el = document.createElement('article');
    el.className = 'card' + (i === CRAWLER ? ' crawl' : '');
    el.style.setProperty('--c', a.col);
    const head = `<div class="c1"><img class="av" alt="" src="${avatarURL(a)}"><div class="nm"><b>${a.k}</b><span>${a.zh} · ${a.role}</span></div><em class="tg">${a.tag}</em></div>`;
    if (i === CRAWLER) el.innerHTML = head + `<div class="cs"><span>巡检</span><b data-f="pages"></b><span>读文档</span><b data-f="read"></b><span>抓 bug</span><b data-f="bugs"></b><span>打回</span><b data-f="fails"></b></div><div class="c4"><span class="q"></span><span class="st"></span></div>`;
    else el.innerHTML = head + `<div class="c3"><span class="k"></span><span class="v"></span></div><div class="bar"><i></i></div><div class="c4"><span class="q"></span><span class="st"></span></div>`;
    cardsEl.appendChild(el);
    cardEls[i] = {el, k: el.querySelector('.k'), v: el.querySelector('.v'), bar: el.querySelector('.bar i'), q: el.querySelector('.q'), st: el.querySelector('.st'), cs: el.querySelector('.cs'), cache: {}};
  });
}
function setT(ref, key, el, val){ if (!el) return; if (ref.cache[key] !== val) { ref.cache[key] = val; el.textContent = val; } }
function renderCards(){
  for (let i = 0; i < AG.length; i++) {
    const a = AG[i], E = cardEls[i]; if (!E) continue;
    if (i === CRAWLER) {
      E.cs.querySelector('[data-f="pages"]').textContent = fmt(crawl.pages);
      E.cs.querySelector('[data-f="read"]').textContent = fmt(crawl.read);
      E.cs.querySelector('[data-f="bugs"]').textContent = crawl.bugs;
      E.cs.querySelector('[data-f="fails"]').textContent = failN;
      setT(E, 'q', E.q, SP.mode === 'hold' && SP.tag ? '◉ ' + SP.tag.text : '◉ on the move · 巡逻中');
      setT(E, 'st', E.st, `TAPS ${crawl.patrols % 12 || 12}/12`);
      continue;
    }
    if (i === 0) {
      setT(E, 'k', E.k, `队列 ${tasks.length} · 在跑 ${liveN()}`);
      setT(E, 'v', E.v, lastDispatch);
      E.bar.style.width = clamp(tasks.length / 18, 0, 1) * 100 + '%';
      setT(E, 'q', E.q, `“${a.say || a.ph[0]}”`);
      setT(E, 'st', E.st, a.bub && a.bub.until > animT ? 'speaking' : 'watching');
      E.el.className = 'card work';
      continue;
    }
    const moving = a.path.length > 0 || a.carry, cls = moving ? 'move' : a.cur && a.at === 'seat' ? 'work' : 'idle';
    if (E.cache.cls !== cls) { E.cache.cls = cls; E.el.className = 'card ' + cls + (E.el.classList.contains('hit') ? ' hit' : ''); }
    if (a.cur) { setT(E, 'k', E.k, `${a.cur.id} · ${a.cur.name}`); setT(E, 'v', E.v, Math.round(a.prog * 100) + '%'); E.bar.style.width = a.prog * 100 + '%'; }
    else { setT(E, 'k', E.k, a.inbox.length ? `排队 ${a.inbox.length} 件` : '没有在手的活'); setT(E, 'v', E.v, `${a.outs}件`); E.bar.style.width = '0%'; }
    const q = a.carry ? `→ 送 ${a.carry.id} 给下一棒` : moving ? (a.cur ? '回工位' : a.inbox.length ? '回工位接活' : '走动中') : a.cur ? `“${a.say}”` : a.at === 'couch' ? '沙发上等活' : '等派单';
    setT(E, 'q', E.q, q);
    setT(E, 'st', E.st, cls === 'work' ? 'typing ▍' : cls === 'move' ? 'moving' : 'idle');
  }
}

const feedEl = $('#feed');
let feedDirty = true;
function renderFeed(){
  if (!feedDirty) return; feedDirty = false;
  feedEl.innerHTML = feed.slice(0, 17).map(e => `<li class="${e.kind}${e.fresh ? ' new' : ''}"><time>${e.t}</time><b style="color:${AG[e.a].col}">${AG[e.a].k}</b><em>${e.verb}</em><span>${e.text}</span></li>`).join('');
  feed.forEach(e => e.fresh = false);
}

const statsEl = $('#rvStats'), chkEl = $('#chk'), verdictEl = $('#verdict'), rtabEl = $('#rtab');
statsEl.innerHTML = ['阶段', '用时', '版本', '引用', '字数', '打回'].map(k => `<div><span>${k}</span><b>—</b></div>`).join('');
chkEl.innerHTML = CHECKS.map(k => `<li><span class="n">${k.n}</span><span class="vl">—</span><span class="s wait">···</span></li>`).join('');
function renderReview(){
  const P = AG[PROOF], live = rv.cur && P.cur === rv.cur, src = live ? {t: rv.cur, fail: rv.cur.fail, failIdx: rv.cur.failIdx} : rv.last;
  $('#revMeta').textContent = `REVIEWED ${fmt(passN + failN)} · PASS ${(passRate() * 100).toFixed(1)}%`;
  if (!src) return;
  const t = src.t, w = WF[t.wf];
  $('#rvId').textContent = t.id; $('#rvName').textContent = t.name; $('#rvWf').textContent = `${w.id} ${w.zh}`;
  const by = live ? rv.by : t.last >= 0 ? t.last : 3; const byEl = $('#rvBy'); byEl.textContent = `by ${nameOf(WF[t.wf].path[Math.max(0, (live ? t.stage : t.stage) - 1)] ?? by)}`;
  const vals = [`${(live ? t.stage : t.stage) + 1}/${w.path.length}`, Math.round(simT - t.born) + 's', 'v' + t.ver, t.cites, fmt(t.words), t.rework];
  [...statsEl.querySelectorAll('b')].forEach((b, i) => { const v = String(vals[i]); if (b.textContent !== v) b.textContent = v; });
  const prog = live ? P.prog : 1, n = CHECKS.length;
  [...chkEl.children].forEach((li, j) => {
    const vl = li.children[1], s = li.children[2], at = (j + 1) / (n + .4), done = prog >= at, running = !done && prog >= j / (n + .4);
    const bad = src.fail && j === src.failIdx;
    const txt = done ? (bad ? CHECKS[j].bad(t) : CHECKS[j].ok(t)) : running ? '检查中' : '—';
    if (vl.textContent !== txt) vl.textContent = txt;
    const st = done ? (bad ? 'DROP' : 'PASS') : running ? '···' : '···', cl = 's ' + (done ? (bad ? 'drop' : 'pass') : running ? 'run' : 'wait');
    if (s.textContent !== st) s.textContent = st; if (s.className !== cl) s.className = cl;
  });
  const vd = live ? (prog < .97 ? ['run', 'CHECKING ▍', `${Math.round(prog * 100)}%`] : ['run', 'SIGNING', '']) : src.fail ? ['drop', 'DROP · 打回', `→ ${rv.last.next}`] : ['pass', 'PASS · 放行', `→ ${rv.last.next}`];
  verdictEl.className = 'verdict ' + vd[0]; verdictEl.children[0].textContent = vd[1]; verdictEl.children[1].textContent = vd[2];
  const html = reviews.map(r => `<tr><td>${r.n}</td><td>${r.id}</td><td>${r.name}</td><td style="color:${r.ok ? 'var(--good)' : 'var(--bad)'}">${r.ok ? 'PASS' : 'DROP'}</td><td>${r.item}</td><td>${r.dur}s</td></tr>`).join('');
  if (rtabEl.innerHTML !== html) rtabEl.innerHTML = html;
}

const rulesEl = $('#rules');
let ruleHit = -1;
const HARD = [
  ['max_tokens_per_min', '72k', () => fmtTok(curRate()), () => curRate() <= BUDGET],
  ['max_queue_depth', '24', () => String(queueDepth()), () => queueDepth() <= 24],
  ['min_pass_rate', '0.80', () => passRate().toFixed(3), () => passRate() >= .8],
  ['max_cycle_sec', '180', () => Math.round(avgCycle()) + 's', () => avgCycle() <= 180],
  ['max_rework_per_task', '2', () => String(maxReworkSeen), () => maxReworkSeen <= 2]
];
const SOFT = [
  ['tokens_per_item', 'max 6k', t => fmtTok(t.tok || 0), 0, t => (t.tok || 0) > 6000],
  ['brand_tone_match', 'min 0.70', t => t.tone.toFixed(2), 2, t => t.tone < .7],
  ['fact_check_coverage', 'min 0.90', t => (t.fail && t.failIdx === 1 ? .82 : .96).toFixed(2), 1, t => t.fail && t.failIdx === 1],
  ['dup_rate', 'max 0.10', t => (t.fail && t.failIdx === 4 ? .142 : t.dup).toFixed(3), 4, t => t.fail && t.failIdx === 4]
];
function buildRules(){
  const row = (cls, k) => `<div class="row ${cls}"><span class="k">${k}</span><span></span><span></span><span></span></div>`;
  rulesEl.innerHTML = `<div class="hd">HARD = { <i># 算术判断，零成本，先跑</i></div>` + HARD.map(r => row('h', r[0])).join('') +
    `<div class="hd">SOFT = { <i># 套在 CHIEF 的拆解和 PROOF 的结论上</i></div>` + SOFT.map(r => row('s', r[0])).join('');
}
function renderRules(){
  const rows = [...rulesEl.querySelectorAll('.row')];
  HARD.forEach((r, i) => { const el = rows[i], ok = r[3](); el.children[1].textContent = r[1]; el.children[2].textContent = r[2](); el.children[3].textContent = ok ? '✓' : '✗'; el.children[3].className = ok ? 'ok' : 'no'; el.classList.toggle('cur', ruleHit === i); });
  const P = AG[PROOF], live = rv.cur && P.cur === rv.cur, t = live ? rv.cur : rv.last ? rv.last.t : null;
  SOFT.forEach((r, i) => {
    const el = rows[HARD.length + i]; el.children[1].textContent = r[1];
    const ready = t && (!live || P.prog >= (r[3] + 1) / (CHECKS.length + .4));
    if (!ready) { el.children[2].textContent = '...'; el.children[3].textContent = ''; el.children[3].className = 'pd'; }
    else { const v = r[2](t), bad = !!r[4](t); el.children[2].textContent = v; el.children[3].textContent = bad ? '✗' : '✓'; el.children[3].className = bad ? 'no' : 'ok'; }
    el.classList.toggle('cur', ruleHit === HARD.length + i);
  });
}
const FLOW = ['intake', 'split', 'route', 'work', 'proof', 'ship'];
const chipsEl = $('#chips');
chipsEl.innerHTML = FLOW.map((f, i) => (i ? '<i>→</i>' : '') + `<span>${f}</span>`).join('');
function renderFlow(){ const live = animT - flowT < 1.4 ? flowIdx : Math.floor(animT / 1.1) % FLOW.length; [...chipsEl.querySelectorAll('span')].forEach((s, i) => s.classList.toggle('on', i === live)); }

/* --- 画布尺寸 --- */
function fitCv(cv, ctx){ const r = cv.getBoundingClientRect(), d = Math.min(2, Math.max(1, (window.devicePixelRatio || 1) * S)); const w = Math.max(1, r.width / S), h = Math.max(1, r.height / S); cv.width = Math.round(w * d); cv.height = Math.round(h * d); ctx.setTransform(d, 0, 0, d, 0, 0); return [w, h]; }

/* --- 质检得分曲线 --- */
const qCv = $('#qCv'), qctx = qCv.getContext('2d');
let QW = 1, QH = 1;
function drawQ(){
  const c = qctx, w = QW, h = QH; c.clearRect(0, 0, w, h);
  const P = AG[PROOF], live = rv.cur && P.cur === rv.cur;
  const arr = scores.slice(); if (live) arr.push({v: lerp(.62, rv.cur.score, Math.min(1, P.prog * 1.1)), col: C.warn, live: true, bad: rv.cur.fail && P.prog > .6});
  const lo = .55, hi = 1, X = i => 28 + i / Math.max(1, 30) * (w - 40), Y = v => h - 14 - (v - lo) / (hi - lo) * (h - 24);
  c.font = `500 8px ${MONO}`; c.fillStyle = C.dim;
  [.6, .8, 1].forEach(v => { c.fillText(v.toFixed(1), 2, Y(v) + 3); c.strokeStyle = 'rgba(255,255,255,.05)'; c.beginPath(); c.moveTo(28, Y(v) + .5); c.lineTo(w - 6, Y(v) + .5); c.stroke(); });
  c.setLineDash([4, 4]); c.strokeStyle = hexA(C.joint, .7); c.beginPath(); c.moveTo(28, Y(.8)); c.lineTo(w - 6, Y(.8)); c.stroke(); c.setLineDash([]);
  c.fillStyle = C.joint; c.fillText('PASS LINE 0.80', w - 86, Y(.8) - 4);
  c.beginPath(); arr.forEach((s, i) => i ? c.lineTo(X(i), Y(s.v)) : c.moveTo(X(i), Y(s.v))); c.strokeStyle = hexA(C.ink, .35); c.lineWidth = 1; c.stroke();
  arr.forEach((s, i) => {
    const x = X(i), y = Y(s.v);
    if (s.bad) { c.strokeStyle = C.bad; c.lineWidth = 2; c.beginPath(); c.moveTo(x - 4, y - 4); c.lineTo(x + 4, y + 4); c.moveTo(x + 4, y - 4); c.lineTo(x - 4, y + 4); c.stroke(); }
    else { c.fillStyle = s.col; c.beginPath(); c.arc(x, y, s.live ? 4 + Math.sin(animT * 8) : 3.2, 0, TAU); c.fill(); }
  });
}

/* --- 执行代码 --- */
const codeEl = $('#code');
const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const hl = s => s.trim().startsWith('#') ? `<span class="cm">${esc(s)}</span>` : esc(s).replace(/('[^']*'?)/g, '<span class="str">$1</span>').replace(/\b(for|in|if|def|return|not|assert|lambda)\b/g, '<span class="kw">$1</span>');
let codeOrder = [], codeIdx = -1, cset = null, cl = 0, cc = 0, hold = 0, linePause = 0;
function nextCodeSet(){
  if (!codeOrder.length) { codeOrder = CODESETS.map((_, i) => i).filter(i => i !== codeIdx); for (let i = codeOrder.length - 1; i > 0; i--) { const j = (Math.random() * (i + 1)) | 0; [codeOrder[i], codeOrder[j]] = [codeOrder[j], codeOrder[i]]; } }
  codeIdx = codeOrder.shift(); cset = CODESETS[codeIdx]; cl = 0; cc = 0; hold = 0; linePause = 0;
  const a = AG[cset.agent]; const m = $('#codeMeta'); m.textContent = `${cset.file} · ${a.k} ${a.zh}`; m.style.color = a.col;
}
function renderCode(){
  const fit = Math.max(4, Math.floor(codeEl.clientHeight / 14));
  let html = '';
  for (let i = Math.max(0, cl - fit + 1); i <= cl; i++) { const txt = i < cl ? cset.lines[i] : cset.lines[i].slice(0, cc); html += `<span class="row${i === cl ? ' cur' : ''}"><span class="ln">${String(i + cset.start).padStart(3, '0')}</span>${hl(txt)}${i === cl ? '<span class="caret"></span>' : ''}</span>`; }
  codeEl.innerHTML = html;
}
function typeTick(){
  if (hold > 0) { if (--hold === 0) nextCodeSet(); renderCode(); return; }
  if (linePause > 0) { linePause--; return; }
  cc += Math.random() < .3 ? 2 : 1;
  if (cc >= cset.lines[cl].length) { cc = cset.lines[cl].length; if (cl < cset.lines.length - 1) { renderCode(); cl++; cc = 0; linePause = 5; } else hold = 60; }
  renderCode();
}

/* --- 标题轨 --- */
const MON = ['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
function renderHeader(){
  const p = total / DAY_TARGET;
  $('#goalTxt').textContent = `${fmt(total)} / ${fmt(DAY_TARGET)}`;
  $('#goalBar').style.width = clamp(p, 0, 1) * 100 + '%';
  $('#goalPct').textContent = (p * 100).toFixed(1) + '%';
  $('#feedMeta').textContent = `${tasks.length} tasks · ${liveN()} live · queue ${queueDepth()}`;
}
function clockTick(){ const d = new Date(); $('#clock').textContent = hms(d); $('#dayTxt').textContent = `DAY 11 · ${MON[d.getMonth()]} ${pad(d.getDate())}`; }

/* ================= 8b. 交付飞轮（右栏）：每交付一件推一把，转速跟着产出走 ================= */
const flyCv = $('#flyCv'), fctx = flyCv.getContext('2d'), flyTip = $('#flyTip');
const FT = {bg: C.panel, band: '#151619', line: C.cyan, hi: '#F8F3E6', hot: C.joint, text: '#DDDACE', dim: '#B9B7B0'};
function mulberry32(a){ return function(){ a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
const rpick = (rr, a) => a[(rr() * a.length) | 0];
let FW = 1, FH = 1, FK = 1, G = null, layThreads = null, layRing = null;
let hubs = [], pulses = [], blocks = [], streaks = [], shots = [];
let wheelRot = 0, spinVel = .2, hoverHub = -1, hubTurn = 0, hubT = 0, flyGlitchAt = 6, flyGlitchUntil = 0;
const hubWf = [0, 1, 2], hubCh = [-10, -10, -10];
const kicks = Array.from({length: PER_MIN}, (_, i) => -i * 4);
const BLK_FS = 7.6, BLK_LH = 10.4, GLYPH = '01#%&*+=/<>▚▞▙▟░▒';
const FLYBITS = ['route(task, skill)', 'queue.push(task)', 'out = agent.run(step)', 'score = review(out)', 'board.attach(id, out)', 'tok += usage.total', 'if score < .8: rework()', 'cache.hit(prompt)', 'ship(out, channel)', 'kb.index(out)', 'split(goal, max=5)', 'budget.check(72k)'];
const ax = (Rr, y) => G.cx + Math.sqrt(Math.max(0, Rr * Rr - (y - G.cy) * (y - G.cy)));
const visAng = (Rr, p) => Math.asin(Math.min(1, (Math.max(G.cy, FH - G.cy) + p) / Rr));
function mkLayer(){ const cv = document.createElement('canvas'); cv.width = Math.round(FW * FK); cv.height = Math.round(FH * FK); const c = cv.getContext('2d'); c.setTransform(FK, 0, 0, FK, 0, 0); return [cv, c]; }
function bloom(cv, c, amount){
  if (typeof c.filter !== 'string') return;
  const g = document.createElement('canvas'); g.width = cv.width; g.height = cv.height;
  const gc = g.getContext('2d'); gc.filter = `blur(${3 * FK}px)`; gc.drawImage(cv, 0, 0);
  c.save(); c.setTransform(1, 0, 0, 1, 0, 0); c.globalCompositeOperation = 'lighter'; c.globalAlpha = amount; c.drawImage(g, 0, 0); c.restore();
}
function qd(c, q){ c.beginPath(); c.moveTo(q.x1, q.y1); c.quadraticCurveTo(q.cx, q.cy, q.x2, q.y2); c.stroke(); }
function newPulse(rand, h){ const hb = h || hubs[(Math.random() * hubs.length) | 0]; return {q: hb.curves[(Math.random() * hb.curves.length) | 0], u: rand ? Math.random() : 0, v: .16 + Math.random() * .34}; }

function layoutFly(){
  const r = flyCv.getBoundingClientRect();
  FW = Math.max(1, r.width / S); FH = Math.max(1, r.height / S);
  FK = clamp((window.devicePixelRatio || 1) * S, 1, 2);
  flyCv.width = Math.round(FW * FK); flyCv.height = Math.round(FH * FK);
  const R1 = Math.max(FH * .72, FW * .3);
  G = {cx: FW * .4 - R1, cy: FH * .5 + 18, R1, R2: R1 + FW * .22};
  buildStreaks(); buildThreads(); buildRing(); buildBlocks();
}
/* 外射谱线：整圈生成，跟着飞轮转，每帧只画看得见的那一段 */
function buildStreaks(){
  const rr = mulberry32(5), thVis = visAng(G.R2, 30), density = 640 / (2 * thVis);
  streaks = [];
  const mk = (th, Lc, hot) => {
    const st = {th: ((th % TAU) + TAU) % TAU, off: 20 + rr() * 4, f: Lc * (.7 + rr() * .42), b: (rr() * 4) | 0, hot, d: []};
    const nd = rr() < .42 ? 1 + ((rr() * 2) | 0) : 0;
    for (let i = 0; i < nd; i++) st.d.push({p: rr() * .92, len: 4 + rr() * 26, v: 0});
    if (rr() < .3) st.d.push({p: rr(), len: 5 + rr() * 16, v: .05 + rr() * .22});
    streaks.push(st);
  };
  let a = 0;
  while (a < TAU) { const spread = .008 + rr() * .045, n = Math.round(spread * 2 * density * (.6 + rr() * .9)), Lc = .28 + rr() * .72, hot = rr() < .14; for (let j = 0; j < n; j++) mk(a + (rr() * 2 - 1) * spread, Lc, hot); a += spread * 2 + rr() * .05; }
  const nl = Math.round(density * .25 * TAU); for (let j = 0; j < nl; j++) mk(rr() * TAU, .15 + rr() * .85, false);
}
/* 左侧静态层：任务线汇入三个工作流节点 */
function buildThreads(){
  const [cv, c] = mkLayer(), rr = mulberry32(99), {cx, cy, R1} = G, cols = workers.map(a => a.col);
  const inner = y => ax(R1, y);
  const rp = (padR = 8) => { const y = rr() * FH; return [rr() * Math.max(10, inner(y) - padR), y]; };
  c.save(); c.beginPath(); c.arc(cx, cy, R1 - 1, 0, TAU); c.clip();
  c.lineCap = 'round';
  for (let i = 0; i < 230; i++) {
    const [x1, y1] = rp(), [x2, y2] = rp();
    c.strokeStyle = rr() < .12 ? rpick(rr, cols) : FT.line;
    c.globalAlpha = Math.min(1, (.05 + rr() * .2) * 1.3); c.lineWidth = .45 + rr() * .5;
    c.beginPath(); c.moveTo(x1, y1); c.quadraticCurveTo((x1 + x2) / 2 + (rr() - .5) * 90, (y1 + y2) / 2 + (rr() - .5) * 90, x2, y2); c.stroke();
  }
  c.strokeStyle = FT.line;
  for (let i = 0; i < 16; i++) { const rad = 150 + rr() * 600, a0 = rr() * TAU; c.globalAlpha = (.08 + rr() * .16) * 1.3; c.lineWidth = .6; c.beginPath(); c.arc(rr() * FW * .4 - rad * .3, rr() * FH, rad, a0, a0 + .3 + rr() * .8); c.stroke(); }
  hubs = [];
  [-.31, .01, .32].forEach(off => {
    const y = cy + FH * off, x = inner(y) - 3, hub = {x, y, curves: []};
    const n = Math.round(60 + rr() * 26);
    for (let i = 0; i < n; i++) {
      const sy = y + (rr() - .5) * FH * 1.1, sx = rr() * Math.max(20, x - 50);
      const q = {x1: sx, y1: sy, cx: x - (x - sx) * (.18 + rr() * .25), cy: y + (sy - y) * (.02 + rr() * .18), x2: x, y2: y + (rr() - .5) * 3};
      hub.curves.push(q);
      const pr = rr(); c.strokeStyle = pr < .22 ? FT.hi : pr < .32 ? rpick(rr, cols) : FT.line;
      c.globalAlpha = Math.min(1, (.14 + rr() * .5) * 1.3); c.lineWidth = .45 + rr() * .7; qd(c, q);
    }
    c.strokeStyle = FT.hi; c.globalAlpha = 1; c.lineWidth = 3.2; c.beginPath(); c.moveTo(x - 16, y); c.lineTo(x + 1, y); c.stroke();
    hubs.push(hub);
  });
  c.lineWidth = .8;
  for (let i = 0; i < 22; i++) { const [x, y] = rp(20), z = 3 + rr() * 3; c.strokeStyle = rr() < .3 ? FT.hot : FT.line; c.globalAlpha = .8; c.strokeRect(x - z / 2, y - z / 2, z, z); }
  for (let i = 0; i < 10; i++) { const [x, y] = rp(20); c.strokeStyle = FT.line; c.globalAlpha = .65; c.beginPath(); c.arc(x, y, 2.5 + rr() * 6, 0, TAU); c.stroke(); }
  for (let i = 0; i < 14; i++) { const [x, y] = rp(20); c.fillStyle = rr() < .5 ? FT.hot : FT.hi; c.globalAlpha = .9; c.beginPath(); c.arc(x, y, 1.4 + rr() * 1.6, 0, TAU); c.fill(); }
  c.lineWidth = 1.6; c.strokeStyle = FT.line;
  for (let i = 0; i < 20; i++) { const [x, y] = rp(20), a = rr() * TAU, l = 5 + rr() * 9; c.globalAlpha = .8; c.beginPath(); c.moveTo(x, y); c.lineTo(x + Math.cos(a) * l, y + Math.sin(a) * l); c.stroke(); }
  c.restore(); c.globalAlpha = 1;
  bloom(cv, c, .55);
  layThreads = cv;
  if (!CEO_LIVE) pulses = Array.from({length: 24}, () => newPulse(true));
}
function buildRing(){
  const [cv, c] = mkLayer(), {cx, cy, R1, R2} = G, half = Math.PI / 2;
  c.beginPath(); c.arc(cx, cy, R2, 0, TAU); c.arc(cx, cy, R1, 0, TAU, true); c.fillStyle = FT.band; c.fill();
  c.strokeStyle = FT.line;
  c.globalAlpha = .18; c.lineWidth = 5; c.beginPath(); c.arc(cx, cy, R2, -half, half); c.stroke(); c.beginPath(); c.arc(cx, cy, R1, -half, half); c.stroke();
  c.globalAlpha = .95; c.lineWidth = 1.1; c.beginPath(); c.arc(cx, cy, R1, -half, half); c.stroke(); c.beginPath(); c.arc(cx, cy, R2, -half, half); c.stroke();
  c.globalAlpha = .3; c.lineWidth = .7; c.beginPath(); c.arc(cx, cy, R2 - 7, -half, half); c.stroke();
  c.globalAlpha = 1; layRing = cv;
}
/* 环带数据块：任务流水 / token 账 / 调度代码，转到背面时换成最新内容 */
function blockLines(type, n, rr){
  rr = rr || Math.random;
  if (type === 'feed') { const src = feed.slice(0, 30); return Array.from({length: n}, (_, i) => { const e = src[(i + ((rr() * 20) | 0)) % Math.max(1, src.length)]; return e ? `${e.t.slice(3)} ${AG[e.a].k} ${e.verb}` : '--:-- ----'; }); }
  if (type === 'tok') return Array.from({length: n}, () => { const a = rpick(rr, workers); return `${a.k.padEnd(6)} ${fmtTok(a.tok).padStart(6)} ${rr() < .85 ? 'ok ' : 'chk'}`; });
  if (type === 'code') { const l = ['// ' + rpick(rr, ['dispatch / route', 'review / revise', 'ship / archive', 'token / budget'])]; for (let i = 1; i < n; i++) l.push(rpick(rr, FLYBITS)); return l; }
  if (type === 'bars') return Array(n).fill('');
  const w = rpick(rr, WF); return [`${w.id} — ${w.zh}`];
}
function buildBlocks(){
  blocks = [];
  const rr = mulberry32(11), types = ['feed', 'tok', 'code', 'bars', 'feed', 'tag', 'code'];
  let th = rr() * .05;
  while (th < TAU - .06) {
    const type = rpick(rr, types), n = type === 'tag' ? 1 : type === 'bars' ? 4 + ((rr() * 3) | 0) : 4 + ((rr() * 5) | 0);
    const lines = blockLines(type, n, rr), h = lines.length * BLK_LH + 4, dth = h / G.R1;
    if (th + dth > TAU - .03) break;
    blocks.push({type, lines, h, th: th + dth / 2, ind: rr(), seed: (rr() * 100000) | 0, seen: false});
    th += dth + (10 + rr() * 18) / G.R1;
  }
}
function drawBlocks(c){
  const {cx, cy, R1, R2} = G, band = R2 - R1, thVis = visAng(R1, 50);
  c.font = `500 ${BLK_FS}px ${MONO}`; c.textBaseline = 'top';
  for (const b of blocks) {
    const th = wrapPI(b.th + wheelRot);
    if (th > thVis || th < -thVis) { if (b.seen) { b.seen = false; if (b.type !== 'bars') b.lines = blockLines(b.type, b.lines.length); b.seed = (Math.random() * 1e5) | 0; } continue; }
    b.seen = true;
    const x0 = R1 + 14 + b.ind * band * .05, maxW = Math.max(12, band - 34 - b.ind * band * .05), y = -b.h / 2;
    c.save(); c.translate(cx, cy); c.rotate(th);
    if (b.type === 'bars') {
      const rr = mulberry32(b.seed); c.globalAlpha = .9;
      for (let i = 0; i < b.lines.length; i++) { let x = x0; const lim = x0 + Math.min(maxW, 60); while (x < lim) { const w = 2 + rr() * 9; if (rr() < .62) { c.fillStyle = rr() < .15 ? FT.hot : FT.text; c.fillRect(x, y + 2 + i * BLK_LH, Math.min(w, lim - x), BLK_LH * .55); } x += w + 1.5; } }
    } else {
      const hi = b.type === 'code' || b.type === 'feed' ? 1 + (((animT * .6) | 0) + b.seed) % Math.max(1, b.lines.length - 1) : -1;
      for (let i = 0; i < b.lines.length; i++) {
        const ly = y + 2 + i * BLK_LH;
        if (i === hi) { const tw = Math.min(maxW, c.measureText(b.lines[i]).width) + 4; c.globalAlpha = 1; c.fillStyle = b.type === 'feed' ? FT.hot : FT.text; c.fillRect(x0 - 2, ly - 1, tw, BLK_LH); c.fillStyle = FT.band; }
        else { c.fillStyle = b.type === 'tag' ? FT.hi : FT.text; c.globalAlpha = i === 0 && b.type === 'code' ? 1 : b.type === 'tok' ? .62 : .82; }
        c.fillText(b.lines[i], x0, ly, maxW);
      }
    }
    c.restore();
  }
  c.globalAlpha = 1; c.textBaseline = 'alphabetic';
}
function drawWheelMarks(c){
  const {cx, cy, R1, R2} = G, rot = wheelRot;
  const p = new Path2D(), s1 = 6 / R1, t1 = visAng(R1, 12);
  for (let k = Math.ceil((-t1 - rot) / s1), e = Math.floor((t1 - rot) / s1); k <= e; k++) { const a = k * s1 + rot, l = k % 5 === 0 ? 9 : 4, ca = Math.cos(a), sa = Math.sin(a); p.moveTo(cx + ca * (R1 + 2), cy + sa * (R1 + 2)); p.lineTo(cx + ca * (R1 + 2 + l), cy + sa * (R1 + 2 + l)); }
  c.strokeStyle = FT.line; c.globalAlpha = .7; c.lineWidth = .8; c.stroke(p);
  const q = new Path2D(), s2 = 3.2 / R2, t2 = visAng(R2, 12);
  for (let k = Math.ceil((-t2 - rot) / s2), e = Math.floor((t2 - rot) / s2); k <= e; k++) { const a = k * s2 + rot, l = k % 10 === 0 ? 8 : 3, ca = Math.cos(a), sa = Math.sin(a); q.moveTo(cx + ca * (R2 - 1), cy + sa * (R2 - 1)); q.lineTo(cx + ca * (R2 - 1 - l), cy + sa * (R2 - 1 - l)); }
  c.globalAlpha = .55; c.lineWidth = .7; c.stroke(q);
  c.globalAlpha = 1;
}
const BA = [.09, .17, .27, .4];
function drawWheelStreaks(c, dt){
  const {cx, cy, R2} = G, rot = wheelRot, thVis = visAng(R2, 30);
  const base = [new Path2D(), new Path2D(), new Path2D(), new Path2D()], hotP = new Path2D(), dashP = new Path2D(), hotD = new Path2D();
  for (const st of streaks) {
    const th = wrapPI(st.th + rot);
    if (th > thVis || th < -thVis) continue;
    const cp = Math.cos(th), sp = Math.sin(th), r0 = R2 + st.off, x0 = cx + cp * r0, y0 = cy + sp * r0;
    const reach = Math.max(40, (FW + 20 - x0) / Math.max(.2, cp)), L = Math.min(reach, st.f * reach);
    (st.hot ? hotP : base[st.b]).moveTo(x0, y0); (st.hot ? hotP : base[st.b]).lineTo(x0 + cp * L, y0 + sp * L);
    const q = st.hot ? hotD : dashP;
    for (const d of st.d) { if (d.v) d.p = (d.p + d.v * dt) % 1; const a0 = d.p * L, a1 = Math.min(L, a0 + d.len); q.moveTo(x0 + cp * a0, y0 + sp * a0); q.lineTo(x0 + cp * a1, y0 + sp * a1); }
  }
  c.lineCap = 'butt'; c.strokeStyle = FT.line; c.lineWidth = .7;
  base.forEach((p, i) => { c.globalAlpha = Math.min(.9, BA[i] * 1.3); c.stroke(p); });
  c.globalCompositeOperation = 'lighter';
  c.strokeStyle = FT.hot; c.globalAlpha = .12; c.lineWidth = 4.5; c.stroke(hotP);
  c.globalAlpha = .65; c.lineWidth = .9; c.stroke(hotP);
  c.globalAlpha = .12; c.strokeStyle = FT.hi; c.lineWidth = 5; c.stroke(dashP);
  c.globalAlpha = .9; c.lineWidth = 1.5; c.stroke(dashP);
  c.strokeStyle = FT.hot; c.globalAlpha = .3; c.lineWidth = 7; c.stroke(hotD);
  c.strokeStyle = FT.hi; c.globalAlpha = 1; c.lineWidth = 2; c.stroke(hotD);
  c.globalCompositeOperation = 'source-over'; c.globalAlpha = 1;
}
/* 交付光束：每交付一件，从飞轮外缘射出一道 */
function drawShots(c, dt){
  const {cx, cy, R2} = G;
  c.globalCompositeOperation = 'lighter'; c.lineCap = 'round';
  for (let i = shots.length - 1; i >= 0; i--) {
    const sh = shots[i]; sh.p += dt * sh.v; if (sh.p > 1.15) { shots.splice(i, 1); continue; }
    const cp = Math.cos(sh.th), sp = Math.sin(sh.th), r0 = R2 + 22, reach = Math.max(40, (FW + 20 - (cx + cp * r0)) / Math.max(.2, cp));
    const a0 = Math.min(reach, sh.p * reach), a1 = Math.max(0, a0 - sh.len);
    c.beginPath(); c.moveTo(cx + cp * (r0 + a1), cy + sp * (r0 + a1)); c.lineTo(cx + cp * (r0 + a0), cy + sp * (r0 + a0));
    c.strokeStyle = hexA(sh.col, .3); c.lineWidth = 8; c.stroke(); c.strokeStyle = sh.col; c.lineWidth = 2.2; c.stroke();
    c.fillStyle = '#f8f3e6'; c.beginPath(); c.arc(cx + cp * (r0 + a0), cy + sp * (r0 + a0), 2, 0, TAU); c.fill();
  }
  c.globalCompositeOperation = 'source-over';
}
function drawPulses(c, dt){
  const p = new Path2D();
  for (let i = 0; i < pulses.length; i++) {
    const m = pulses[i]; m.u += m.v * dt;
    if (m.u > 1) { pulses[i] = newPulse(false); continue; }
    const u0 = Math.max(0, m.u - .07);
    for (let k = 0; k <= 6; k++) { const [x, y] = bez(m.q, u0 + (m.u - u0) * k / 6); k ? p.lineTo(x, y) : p.moveTo(x, y); }
  }
  c.lineCap = 'round'; c.globalCompositeOperation = 'lighter';
  c.strokeStyle = FT.hi; c.globalAlpha = .12; c.lineWidth = 4.5; c.stroke(p); c.globalAlpha = .9; c.lineWidth = 1.4; c.stroke(p);
  c.globalCompositeOperation = 'source-over'; c.globalAlpha = 1;
}
function drawHubMarks(c){
  hubs.forEach((h, i) => {
    const on = i === hoverHub, r = on ? 15 : 9 + 2 * Math.sin(animT * 2 + i);
    c.strokeStyle = FT.hi; c.globalAlpha = on ? 1 : .55; c.lineWidth = on ? 1.2 : .8;
    c.beginPath(); c.arc(h.x - 6, h.y, r, 0, TAU); c.stroke();
    if (on) { c.beginPath(); c.moveTo(h.x - 30, h.y); c.lineTo(h.x - 22, h.y); c.moveTo(h.x - 6, h.y - 24); c.lineTo(h.x - 6, h.y - 16); c.moveTo(h.x - 6, h.y + 16); c.lineTo(h.x - 6, h.y + 24); c.stroke(); }
  });
  c.globalAlpha = 1;
}
function drawBeam(c){
  const {cx, cy, R1} = G, a = wrapPI(animT * .85), w = .24, tv = visAng(R1, 40);
  if (a < -tv || a - w > tv) return;
  const far = FW * 2, col = FT.line;
  c.save();
  c.beginPath(); c.moveTo(cx + Math.cos(a - w) * R1, cy + Math.sin(a - w) * R1); c.arc(cx, cy, far, a - w, a); c.arc(cx, cy, R1, a, a - w, true); c.closePath();
  if (c.createConicGradient) { const g = c.createConicGradient(a - w, cx, cy), f = w / TAU; g.addColorStop(0, hexA(col, 0)); g.addColorStop(f * .97, hexA(col, .2)); g.addColorStop(f, hexA(col, 0)); g.addColorStop(1, hexA(col, 0)); c.fillStyle = g; }
  else c.fillStyle = hexA(col, .08);
  c.globalCompositeOperation = 'lighter'; c.fill();
  c.beginPath(); c.moveTo(cx + Math.cos(a) * R1, cy + Math.sin(a) * R1); c.lineTo(cx + Math.cos(a) * far, cy + Math.sin(a) * far);
  c.strokeStyle = col; c.globalAlpha = .55; c.lineWidth = 1; c.stroke();
  c.restore();
}
function drawGears(c){
  const {cx, cy, R1, R2} = G;
  const ro = -wheelRot * 2.6, r0 = R2 + 5, r1 = R2 + 12, n = Math.round(TAU * R2 / 9), st = TAU / n, tv = visAng(R2, 30);
  const p = new Path2D();
  for (let k = Math.ceil((-tv - ro) / st), e = Math.floor((tv - ro) / st); k <= e; k++) {
    const m = ((k % 7) + 7) % 7; if (m === 3 || m === 6) continue;
    const a = k * st + ro, a2 = a + st * (m === 0 ? .85 : .45);
    p.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0); p.arc(cx, cy, r0, a, a2); p.arc(cx, cy, r1, a2, a, true); p.closePath();
  }
  const ri = R1 - 9, si = TAU / Math.round(TAU * R1 / 7), ti = visAng(R1, 30), roi = -wheelRot * 1.6;
  const q = new Path2D();
  for (let k = Math.ceil((-ti - roi) / si), e = Math.floor((ti - roi) / si); k <= e; k++) { if (((k % 9) + 9) % 9 > 5) continue; const a = k * si + roi; q.moveTo(cx + Math.cos(a) * ri, cy + Math.sin(a) * ri); q.arc(cx, cy, ri, a, a + si * .55); }
  c.globalCompositeOperation = 'lighter';
  c.fillStyle = FT.hot; c.globalAlpha = .85; c.fill(p);
  c.strokeStyle = FT.hot; c.globalAlpha = .2; c.lineWidth = 6; c.stroke(p);
  c.globalCompositeOperation = 'source-over';
  c.strokeStyle = FT.line; c.globalAlpha = .8; c.lineWidth = 2; c.stroke(q);
  c.globalAlpha = 1;
}
/* 三个汇聚节点：轮流显示在途最多的工作流，切换时乱码跳动 */
function switchHub(){
  const i = hubTurn++ % hubWf.length;
  const cnt = WF.map((w, k) => tasks.filter(t => t.wf === k).length);
  const pool = WF.map((w, k) => k).filter(k => !hubWf.includes(k)).sort((p, q) => cnt[q] - cnt[p]).slice(0, 4);
  hubWf[i] = pool.length ? pick(pool) : hubWf[i]; hubCh[i] = animT;
  const h = hubs[i];
  if (h) for (let k = 0; k < 10; k++) pulses[(Math.random() * pulses.length) | 0] = {q: h.curves[(Math.random() * h.curves.length) | 0], u: Math.random() * .3, v: .5 + Math.random() * .45};
  if (hoverHub === i) showFlyTip();
}
function drawHubLabels(c){
  const fs = 8.5;
  c.textAlign = 'right'; c.textBaseline = 'middle';
  hubs.forEach((h, i) => {
    const w = WF[hubWf[i]], full = `${w.id} — ${w.zh}`, e = animT - hubCh[i];
    let s = full;
    if (e >= 0 && e < .6) { const n = Math.floor(e / .6 * full.length); s = full.slice(0, n) + Array.from(full.slice(n), ch => ch === ' ' ? ' ' : GLYPH[(Math.random() * GLYPH.length) | 0]).join(''); }
    const fresh = e >= 0 && e < 1.1, jump = e >= 0 && e < .4 ? -6 * Math.sin(e / .4 * Math.PI) : 0;
    const x = h.x - 30, y = h.y - 16 + jump;
    c.font = `700 ${fs}px ${MONO}`;
    const tw = c.measureText(s).width;
    c.globalAlpha = 1; c.fillStyle = fresh ? FT.line : FT.bg; c.fillRect(x - tw - 6, y - fs * .8, tw + 12, fs * 1.6);
    if (!fresh) { c.strokeStyle = FT.hot; c.globalAlpha = .75; c.lineWidth = .8; c.strokeRect(x - tw - 6 + .5, y - fs * .8 + .5, tw + 11, fs * 1.6 - 1); c.globalAlpha = 1; }
    c.fillStyle = fresh ? '#1b1b1b' : FT.hi; c.fillText(s, x, y);
    const cnt = tasks.filter(t => t.wf === hubWf[i]).length;
    const sub = `${cnt} 件在途 · ${w.path.length} 步 → ${CH[w.ch].zh}`;
    c.font = `500 ${fs - 1.5}px ${MONO}`;
    const sw = c.measureText(sub).width;
    c.fillStyle = FT.bg; c.fillRect(x - sw - 4, y + fs * .85, sw + 8, fs * 1.25);
    c.fillStyle = FT.dim; c.fillText(sub, x, y + fs * 1.45);
    if (e >= 0 && e < .7) { const k = e / .7; c.strokeStyle = FT.hot; c.globalAlpha = 1 - k; c.lineWidth = 1.4; c.beginPath(); c.arc(h.x - 6, h.y, 10 + k * 70, 0, TAU); c.stroke(); c.globalAlpha = 1; }
  });
  c.textAlign = 'left'; c.textBaseline = 'alphabetic';
}
/* 事件：交付推一把、派单点亮汇流线、打回减速并射出红光 */
function flyDeliver(a){
  kicks.push(simT); spinVel = Math.min(.6, spinVel + .035);
  if (G) { const tv = visAng(G.R2, 0) * .85; shots.push({th: rnd(-tv, tv), p: 0, v: rnd(1.1, 1.7), len: rnd(40, 90), col: Math.random() < .5 ? C.good : a.col}); }
}
function flyDispatch(wi){
  if (!hubs.length) return;
  const k = hubWf.indexOf(wi), h = hubs[k >= 0 ? k : (Math.random() * hubs.length) | 0];
  for (let j = 0; j < 6; j++) pulses[(Math.random() * pulses.length) | 0] = newPulse(false, h);
}
function flyRework(){ spinVel = Math.max(.08, spinVel - .03); if (G) shots.push({th: rnd(-.3, .3), p: 0, v: 1.3, len: 70, col: C.bad}); }
function drawFly(dt){
  if (!G || !layThreads) return;
  if (dt > 0) {
    while (kicks.length && kicks[0] < simT - 60) kicks.shift();
    const target = .1 + .1 * clamp(kicks.length / PER_MIN, .2, 2.4);
    spinVel += (target - spinVel) * Math.min(1, dt * .8);
    wheelRot += spinVel * dt;
    hubT += dt; if (hubT > 2.6) { hubT = 0; switchHub(); }
  }
  const c = fctx;
  c.setTransform(1, 0, 0, 1, 0, 0); c.globalAlpha = 1; c.globalCompositeOperation = 'source-over';
  c.fillStyle = FT.bg; c.fillRect(0, 0, flyCv.width, flyCv.height);
  c.drawImage(layThreads, 0, 0); c.drawImage(layRing, 0, 0);
  c.setTransform(FK, 0, 0, FK, 0, 0);
  drawWheelStreaks(c, dt); drawShots(c, dt); drawBeam(c); drawGears(c); drawWheelMarks(c); drawPulses(c, dt); drawBlocks(c); drawHubMarks(c); drawHubLabels(c);
  if (!reduce && dt > 0) {
    if (animT > flyGlitchAt) { flyGlitchUntil = animT + .1; flyGlitchAt = animT + 5 + Math.random() * 5; }
    if (animT < flyGlitchUntil) { c.setTransform(1, 0, 0, 1, 0, 0); for (let k = 0; k < 3; k++) { const y = Math.random() * flyCv.height, h = (4 + Math.random() * 20) * FK, dx = (Math.random() - .5) * 30 * FK; c.drawImage(flyCv, 0, y, flyCv.width, h, dx, y, flyCv.width, h); } }
  }
}
function renderFlyHud(){
  $('#outBig').textContent = fmt(total);
  $('#kTok').textContent = fmtTok(tokDay);
  $('#kCost').textContent = '¥' + costDay().toFixed(2);
  $('#kPer').textContent = `${fmtTok(tokDay / total)} tok · ¥${(costDay() / total).toFixed(3)}`;
  $('#flyRpm').textContent = `转速 ${(spinVel / TAU * 60).toFixed(2)} rpm · 近 1 分钟交付 ${kicks.length} 件`;
}
function showFlyTip(){
  const h = hubs[hoverHub]; if (!h) { flyTip.hidden = true; return; }
  const wi = hubWf[hoverHub], w = WF[wi], inflight = tasks.filter(t => t.wf === wi), live = inflight.filter(t => AG[t.owner] && AG[t.owner].cur === t).length;
  flyTip.innerHTML = `<b>${w.id}</b>${w.zh} → ${CH[w.ch].zh}<span>${w.path.map(nameOf).join(' → ')}</span><span>在途 ${inflight.length} 件 · 正在做 ${live} 件 · 汇入 ${h.curves.length} 条线</span>`;
  flyTip.hidden = false;
  const tw = flyTip.offsetWidth, th = flyTip.offsetHeight;
  flyTip.style.left = clamp(h.x + 14, 8, FW - tw - 8) + 'px';
  flyTip.style.top = clamp(h.y + 16, 8, FH - th - 8) + 'px';
}
flyCv.addEventListener('pointermove', e => { if(CEO_LIVE)return;
  if (!G) return;
  const r = flyCv.getBoundingClientRect(), x = (e.clientX - r.left) / r.width * FW, y = (e.clientY - r.top) / r.height * FH;
  let h = -1; hubs.forEach((hb, i) => { if (Math.hypot(x - (hb.x - 6), y - hb.y) < 34) h = i; });
  hoverHub = h; if (h >= 0) showFlyTip(); else flyTip.hidden = true;
});
flyCv.addEventListener('pointerleave', () => { hoverHub = -1; flyTip.hidden = true; });

/* ================= 9. 尺寸 / 主循环 / 控制 ================= */
function layout(){
  const fw = fitEl.clientWidth, fh = fitEl.clientHeight;
  if (fw < 2 || fh < 2) return;   // 主题被隐藏时不重排
  S = Math.max(.1, Math.min(fw / 1920, fh / boardHeight()));
  board.style.setProperty('--s', S);
  const dpr = window.devicePixelRatio || 1;
  SK = clamp(S * dpr, 1, 2);
  sc.width = Math.round(SW * SK); sc.height = Math.round(SH * SK);
  SK2 = clamp(S * dpr, .6, 1.5);
  spc.width = Math.round(1920 * SK2); spc.height = Math.round(boardHeight() * SK2);
  buildLayer();
  [QW, QH] = fitCv(qCv, qctx);
  layoutFly();
  measure();
  if (!CEO_LIVE) { drawQ(); renderFlyHud(); }
  needs = true;
}
let last = performance.now(), domAcc = 0, outAcc = 0, needs = true, lastTotal = -1;
function frame(now){
  requestAnimationFrame(frame);
  if (host.hidden) { last = now; return; }
  const real = Math.min(.05, (now - last) / 1000); last = now;
  const dt = paused ? 0 : real * speed;
  if (!paused) animT += real;
  if (dt > 0) {
    simT += dt;
    try { simStep(dt); } catch (e) { console.error(e); }
  }
  if (!paused) spiderStep(real * Math.min(speed, 2));
  if (dt > 0 || needs) {
    try { drawStage(); drawFly(dt); drawSpider(); } catch (e) { console.error(e); }
    needs = false;
  }
  domAcc += real; outAcc += real;
  if (domAcc > .12 || needs) {
    domAcc = 0;
    try { renderCards(); renderFeed(); renderReview(); renderRules(); renderFlow(); renderHeader(); } catch (e) { console.error(e); }
  }
  if (outAcc > .25) { outAcc = 0; try { drawQ(); renderFlyHud(); } catch (e) { console.error(e); } }
}
const btnPause = $('#btnPause'), btnSpeed = $('#btnSpeed'), btnFull = $('#btnFull');
function setPaused(p){ paused = p; ceoTxt(btnPause,p ? '继续' : '暂停'); btnPause?.setAttribute('aria-pressed', String(p)); needs = true; }
function togglePause(){ if(CEO_LIVE)parent.postMessage({type:'ceo-display-toggle-motion'},'*');else setPaused(!paused); }
btnPause?.addEventListener('click', togglePause);
btnSpeed?.addEventListener('click', () => { speed = speed === 1 ? 3 : 1; btnSpeed.textContent = '×' + speed; btnSpeed.setAttribute('aria-pressed', String(speed > 1)); });
btnFull?.addEventListener('click', () => {
  const el = document.documentElement;
  try {
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else if (el.requestFullscreen) el.requestFullscreen().catch(() => { btnFull.textContent = '不支持'; setTimeout(() => btnFull.textContent = '全屏', 1500); });
  } catch (e) { /* 部分窗口不允许全屏 */ }
});
document.addEventListener('fullscreenchange', () => { ceoTxt(btnFull,document.fullscreenElement ? '退出全屏' : '全屏'); });
document.addEventListener('keydown', e => {
  if (host.hidden) return;
  if (e.key === 'Escape') parent.postMessage({type:'ceo-display-escape'},'*');
  if (e.code === 'Space' && e.target === document.body) { e.preventDefault(); togglePause(); }
});

if (CEO_LIVE) {
  const motions={
    dispatch:{label:'分派',color:C.joint}, claim:{label:'接单',color:C.cyan},
    start:{label:'开工',color:C.cyan}, handoff:{label:'交接',color:C.cyan},
    review:{label:'复核',color:C.warn}, return:{label:'退回',color:C.bad},
    deliver:{label:'交付',color:C.good},
  };
  const pageSize=12, cardsById=new Map(), steps=new Map(), flyInputs=[], receiptQueue=[];
  const trackReceipts=ceoReceiptTracker(motions);
  let shown=[], flyLabels=[], page=0, wheelKick=0, motionUntil=0;
  const next=ceoEl('button',null,'btn card ceo-seat-next');
  next.type='button';
  next.addEventListener('click',()=>{page=(page+1)%Math.max(1,Math.ceil(CEO_DATA.agents.length/pageSize));realSpider();});
  const crawler=ceoEl('article',null,'card ceo-crawler');
  const crawlerAvatar=ceoEl('img',null,'av');
  crawlerAvatar.src=avatarURL(AG[CRAWLER]);crawlerAvatar.alt='';
  const crawlerLabel=ceoEl('b','巡检蛛');
  crawler.append(crawlerAvatar,crawlerLabel,ceoEl('span','查看工作动态'));
  for (const [key,{label}] of Object.entries(motions)) steps.set(key,ceoEl('span',label));

  function showPhase(phase){
    for(const [key,el] of steps)el.classList.toggle('on',key===phase);
    if(phase)board.dataset.motion=phase;else delete board.dataset.motion;
  }

  function clearMotion(){
    packets.length=0;rings.length=0;papers.length=0;shots.length=0;flyInputs.length=0;
    SP.q.length=0;SP.webs.length=0;release();SP.anchor=null;
    SP.x=R.stage.x+SW*.53;SP.y=R.stage.y+SH*.5;SP.vx=0;SP.vy=0;plantLegs();
    wheelRot=0;wheelKick=0;motionUntil=0;showPhase();
  }

  function playReceipt(ev){
    const {color,label}=motions[ev.motion];
    if(SP.tgt?.kind==='patrol')release();
    const target=shown.find(s=>s.a.id===ev.node)?.slot;
    const source=shown.find(s=>s.a.id===ev.fromNode)?.slot;
    if(source&&target&&source!==target)packet(source,target,color,()=>ring(target,color));
    else if(target)ring(target,color);
    if(ev.recipients)for(const {a,slot} of shown)if(ev.recipients.includes(a.id))ring(slot,color);
    const desk=target?()=>target.desk?deskRect(target):{x:R.stage.x+target.x-112,y:R.stage.y+target.y-25,w:224,h:85}:null;
    const rect=ev.motion==='deliver'?()=>R.flyHud:ev.motion==='review'?()=>R.chk:ev.recipients?()=>R.screen
      :desk||(ev.motion==='return'?()=>R.chk:null);
    if(rect?.())spiderGo({kind:ev.motion==='return'?'rework':ev.motion,rect,
      text:label+' · '+(ev.title||ev.type),lock:ev.motion==='return',web:ev.motion==='handoff',dur:1.2,card:-1},ev.motion==='return');
    if(ev.motion==='deliver'||ev.motion==='return'){
      const delivered=ev.motion==='deliver';
      wheelKick=delivered?Math.min(1,wheelKick+.38):Math.max(0,wheelKick-.18);
      shots.push({th:delivered ? .16 : -.16,p:0,v:1.35,len:74,col:color});
      if(!delivered)shred();
    }else if(ev.motion==='dispatch'||ev.motion==='handoff'){
      flyInputs.push({progress:0,color});
    }
    showPhase(ev.motion);motionUntil=animT+1.5;
  }

  function nextReceipt(){
    if(receiptQueue.length)playReceipt(receiptQueue.shift());
    else showPhase();
  }

  // The wall is a time series of verified, cumulative input readings in this view.
  // No interpolation, per-worker attribution, token rates or cost estimates.
  const usageSamples=[];
  function sampleUsage(d){
    if(!ceoFresh()||!d.usage){usageSamples.length=0;return;}
    if(usageSamples.at(-1)?.checked===d.checked)return;
    usageSamples.push({checked:d.checked,value:d.usage.input});
    if(usageSamples.length>40)usageSamples.shift();
  }

  function drawLiveTokenWall(c,usage){
    c.fillStyle=C.ink;c.font='800 12px '+MONO;
    c.fillText('模型输入用量',424,54);
    c.fillStyle=C.cyan;c.font='800 11px '+MONO;
    c.fillText(usage?'累计 '+ceoFmt(usage.input)+'   已统计 '+usage.coverage+' 次调用':'暂无已核实的用量',625,54,222);
    c.fillStyle=C.line;
    for(let i=0;i<5;i++)c.fillRect(424,68+i*17,426,1);
    const max=Math.max(1,...usageSamples.map(s=>s.value));
    usageSamples.forEach(({value},i)=>{
      const h=66*value/max;
      c.fillStyle=i===usageSamples.length-1?C.cyan:C.joint;
      c.fillRect(426+i*10.6,136-h,7,h);
    });
    c.fillStyle=C.mute;c.font='700 9px '+MONO;
    if(usageSamples.length)c.fillText('最近 '+usageSamples.length+' 次记录',424,154);
    c.fillText('时间 →',810,154);
  }

  function drawTeamWall(c){
    const co=ceoFresh();
    if(!co)return;
    c.save();c.transform(1,-22/114,0,1,14,62);
    c.fillStyle=C.ink;c.font='700 8px '+MONO;c.fillText('本页成员分到的工单',6,13);
    const max=Math.max(1,...shown.map(({a})=>a.tasks.length));
    shown.forEach(({a,slot},i)=>{
      const h=a.tasks.length*52/max;
      c.fillStyle=slot.col;c.fillRect(6+i*8.6,72-h,6,h);
      c.fillStyle=a.active?C.cyan:C.line;c.fillRect(6+i*8.6,79,6,4);
    });
    c.fillStyle=C.mute;c.fillText('本页当前接单  '+shown.filter(({a})=>a.active).length+' 人',6,103);c.restore();
    c.font='700 9px '+MONO;
    c.fillStyle=C.cyan;c.fillText('工单 '+co.total+'   当前接单 '+co.active,1194,114);c.fillText('复核通过 '+co.accepted+'   成员 '+co.nodes,1194,130);
    c.fillStyle=C.ink;c.fillText('最近动态',1246,311);
    CEO_DATA.events.slice(0,13).forEach((e,i)=>{
      const y=323+i*16;
      c.fillStyle=motions[e.motion]?.color||C.mute;c.fillRect(1246,y,4,4);
      c.fillText(e.time,1256,y+5,46);
    });
  }
  function realRoom(){
    if(host.hidden||!layer)return;
    const c=sctx;
    c.setTransform(1,0,0,1,0,0);c.globalAlpha=1;c.drawImage(layer,0,0);c.setTransform(SK,0,0,SK,0,0);
    c.fillStyle=C.screen;c.fillRect(1188,62,142,106);c.fillRect(1220,299,100,252);
    c.fillStyle=C.mute;c.font='700 8px '+MONO;c.fillText('项目进度',1194,76);
    c.fillText('总调度台',1194,94);
    drawLiveTokenWall(c,ceoFresh()?CEO_DATA.usage:null);
    drawClock(c);drawTeamWall(c);
    for(const {slot} of shown)if(slot.desk)deskStatic(c,slot.desk.x,slot.desk.y);
    for(const {a,slot} of shown){
      const upstream=shown.find(other=>other.a.id===a.parent)?.slot;
      if(!upstream)continue;
      c.save();c.strokeStyle=slot.col;c.globalAlpha=a.active?.7:.35;c.lineWidth=a.active?2:1;
      c.setLineDash([4,4]);c.beginPath();c.moveTo(upstream.x,upstream.y-7);
      c.quadraticCurveTo((upstream.x+slot.x)/2,Math.min(upstream.y,slot.y)-40,slot.x,slot.y-7);
      c.stroke();c.restore();
    }
    drawFx(c);drawPackets(c);
    shown.forEach(({a,slot})=>{
      if(slot.desk){
        c.fillStyle=C.screen;c.fillRect(slot.desk.x-35,slot.desk.y-49,70,36);
        c.fillStyle=slot.col;c.font='700 8px '+MONO;c.fillText(a.status,slot.desk.x-31,slot.desk.y-35,62);
        const sizes=a.tasks.slice(0,10);
        sizes.forEach((task,i)=>{
          c.fillStyle=task.accepted?C.good:task.active?C.cyan:C.line2;
          c.fillRect(slot.desk.x-30+i*6,slot.desk.y-26,5,6);
        });
        if(hoverAg===slot.i){c.strokeStyle=C.cyan;c.lineWidth=1.5;c.strokeRect(slot.desk.x-44,slot.desk.y-54,88,100);}
      }
      drawChar(c,slot);
    });
    if(!shown.length){
      c.fillStyle=C.mute;c.font='800 13px '+MONO;
      c.fillText(ceoFresh()?'项目还没有登记成员':ceoStatus(),516,350);
    }
  }

  function liveFlywheel(dt=0){
    if(!G||!layRing||host.hidden)return;
    const c=fctx;
    c.setTransform(1,0,0,1,0,0);c.globalAlpha=1;c.fillStyle=FT.bg;c.fillRect(0,0,flyCv.width,flyCv.height);
    // Retain the original engraved wheel and threads. Only events drive light pulses.
    c.drawImage(layThreads,0,0);c.drawImage(layRing,0,0);c.setTransform(FK,0,0,FK,0,0);
    drawWheelStreaks(c,wheelKick?dt:0);
    drawGears(c);drawWheelMarks(c);flyLabels=[];
    if(!ceoFresh())return;
    drawShots(c,dt);
    const co=CEO_DATA.counts,groups=[['当前接单',co.active,C.cyan],['其他工单',co.waiting,C.warn],['复核通过',co.accepted,C.good]];
    groups.forEach(([label,count,col],i)=>{
      const {x,y}=hubs[i];
      c.strokeStyle=col;c.globalAlpha=count?1:.3;c.lineWidth=count?2:1;
      c.beginPath();c.moveTo(5,y+14);c.quadraticCurveTo(x*.6,y+14,x,y);c.stroke();
      c.beginPath();c.arc(x,y,5,0,TAU);c.stroke();c.globalAlpha=1;
      c.fillStyle=FT.bg;c.fillRect(5,y-19,90,22);c.fillStyle=FT.hi;c.font='700 11px '+MONO;c.fillText(label+' '+count,8,y-4);
      flyLabels.push({x,y,label,count});
    });
    const arrival=flyLabels[0];
    for(let i=flyInputs.length-1;i>=0;i--){
      const pulse=flyInputs[i];pulse.progress+=dt*1.4;
      if(pulse.progress>=1){flyInputs.splice(i,1);continue;}
      const point={x1:5,y1:arrival.y+14,cx:arrival.x*.6,cy:arrival.y+14,x2:arrival.x,y2:arrival.y};
      const [x,y]=bez(point,pulse.progress);
      c.fillStyle=hexA(pulse.color,.25);c.beginPath();c.arc(x,y,8,0,TAU);c.fill();
      c.fillStyle=pulse.color;c.beginPath();c.arc(x,y,3,0,TAU);c.fill();
    }
  }

  function drawReviewTotals(){
    qctx.clearRect(0,0,QW,QH);
    const reviewed=ceoFresh()?CEO_DATA.tasks.filter(t=>t.review):[];
    const accepted=reviewed.filter(t=>t.accepted).length;
    qctx.fillStyle=C.mute;qctx.font='700 10px '+MONO;
    const label=reviewed.length?'有复核记录 '+reviewed.length+' 件，复核通过 '+accepted+' 件'
      :ceoFresh()?'暂时没有工单复核记录':ceoStatus();
    qctx.fillText(label,7,16);
    qCv.setAttribute('aria-label',label);
    if(reviewed.length){
      qctx.fillStyle=C.line;qctx.fillRect(7,24,Math.max(0,QW-14),5);
      qctx.fillStyle=C.good;qctx.fillRect(7,24,Math.max(0,QW-14)*accepted/reviewed.length,5);
    }
  }

  function renderLivePanels(d,fresh){
    const co=d.counts||{},usage=fresh?d.usage:null;
    const reviewed=fresh?d.tasks.filter(t=>t.review):[];
    const lastReview=fresh?d.events.find(e=>e.motion==='review'||e.motion==='return'):undefined;
    ceoTxt($('.tagline'),'查看项目进度');
    ceoTxt($('#goalTxt'),fresh?co.accepted+' / '+co.total:'—');
    ceoTxt($('#goalPct'),fresh&&co.total?Math.round(co.accepted/co.total*100)+'%':'—');
    $('#goalBar').style.width=fresh&&co.total?co.accepted/co.total*100+'%':'0';
    ceoTxt($('.goal .gl')?.firstChild,'复核通过 ');
    ceoTxt($('#dayTxt'),ceoStatus());
    ceoTxt($('#feedMeta'),fresh?d.events.length+' 条记录':'—');
    feedEl.replaceChildren();
    if(fresh)d.events.slice(0,17).forEach(ev=>{
      const li=ceoEl('li');
      li.append(ceoEl('time',ev.time),ceoEl('b',ev.type),ceoEl('span',ev.title===ev.type?'':ev.title));
      ceoClick(li,'event',ev.id);feedEl.append(li);
    });
    if(!fresh||!d.events.length)feedEl.append(ceoEl('li',fresh?'项目暂时没有动态':ceoStatus()));

    ceoTxt($('#revMeta'),fresh?reviewed.length+' 份复核记录':'—');
    ceoTxt($('#rvId'),lastReview?lastReview.type:'最近复核');
    ceoTxt($('#rvName'),lastReview?.title||reviewed[0]?.title||'—');
    ceoTxt($('#rvWf'),fresh?co.accepted+' 复核通过':'—');
    ceoTxt($('#rvBy'),lastReview?.time||'—');
    statsEl.replaceChildren();chkEl.replaceChildren();rtabEl.replaceChildren();
    for(const [label,value] of [['工单',co.total],['当前接单',co.active],['复核通过',co.accepted],['输入用量',usage?.input],['已统计',usage?.coverage]]){
      const row=ceoEl('div');row.append(ceoEl('span',label),ceoEl('b',fresh?(typeof value==='string'?value:ceoFmt(value)):'—'));statsEl.append(row);
    }
    ceoTxt(verdictEl.children[0],lastReview?.motion==='return'?'最近复核已退回':reviewed.length?'有复核记录':'—');
    ceoTxt(verdictEl.children[1],'');
    reviewed.slice(0,3).forEach(t=>{
      const row=ceoEl('tr');
      for(const value of [t.title,t.review,t.status===t.review?'查看工单':t.status])row.append(ceoEl('td',value));
      ceoClick(row,'task',t.id);rtabEl.append(row);
    });
    chkEl.append(ceoEl('li',lastReview?lastReview.type:reviewed.length?'点选工单查看复核情况':'暂时没有可查看的复核结果'));
    rulesEl.replaceChildren();
    function line(title,state,count,color){
      const row=ceoEl('div',null,'row');
      row.append(ceoEl('span',title,'k'),ceoEl('span',state),ceoEl('span',count),ceoEl('span','▪',color));
      rulesEl.append(row);
    }
    rulesEl.append(ceoEl('div','工单状态','hd'));
    line('当前接单','工单数',fresh?co.active:'—','ok');
    line('已确认开工','工单数',fresh?d.tasks.filter(t=>t.workPhase==='RUNNING').length:'—','ok');
    line('有复核记录','工单数',fresh?reviewed.length:'—','ok');
    line('复核通过','工单数',fresh?co.accepted:'—','ok');
    rulesEl.append(ceoEl('div','项目记录','hd'));
    line('项目成员','人数',fresh?co.nodes:'—','ok');
    line('已统计用量','调用次数',usage?.coverage||'—',usage?'ok':'pd');
    line('权限设置','点击标题','查看','pd');
    line('最后更新时间','本机时间',fresh?ceoStamp():'—','pd');
    if(!chipsEl.contains(steps.values().next().value))chipsEl.replaceChildren(...steps.values());
    ceoTxt($('#codeMeta'),fresh?d.tasks.length+' 件工单':'—');
    codeEl.replaceChildren();
    if(fresh)d.tasks.forEach((t,i)=>{
      const row=ceoEl('span',null,'row');
      row.append(ceoEl('span',pad(i+1),'ln'),ceoEl('span',t.title,'str'),ceoEl('span',' · '+t.status,'cm'));
      ceoClick(row,'task',t.id);codeEl.append(row);
    });
    if(!fresh||!d.tasks.length)codeEl.append(ceoEl('span',fresh?'项目暂时没有工单':ceoStatus(),'row'));
    ceoTxt($('#outBig'),fresh?co.accepted:'—');
    ceoTxt($('#kTok'),usage?ceoFmt(usage.input):'—');
    ceoTxt($('.fnote'),usage?'已统计 '+usage.coverage+' 次调用':'暂无已核实的用量');
    ceoTxt($('#kCost'),'—');ceoTxt($('#kPer'),'—');ceoTxt($('#flyRpm'),'交付与退回动态');
    ceoTxt($('.hint'),'横屏查看完整作战室。点选成员、工单或动态可查看详情。');
  }

  function assignSeats(agents){
    // Keep desk geometry. Center one row for small teams and balance the two original rows.
    const chief=CEO_DATA.agents.filter(a=>a.dispatchLead);
    const dispatcher=chief.length===1&&agents.includes(chief[0])?chief[0]:null;
    const count=agents.length-Number(Boolean(dispatcher)), firstRow=Math.ceil(count/2);
    let index=0;
    return agents.map(a=>{
      if(a===dispatcher)return {a,slot:{...AG[0],k:a.title.slice(0,15),cur:a.workPhase==='RUNNING'}};
      const row=count>6&&index>=firstRow?1:0;
      const rowSize=count<=6?count:row===0?firstRow:count-firstRow;
      const column=row===0?index:index-firstRow;
      const x=636+(column-(rowSize-1)/2)*144, y=count<=6?344:ROWS[row];
      const shape=AG[++index];
      return {a,slot:{...shape,k:a.title.slice(0,15),cur:a.workPhase==='RUNNING',x,y:y+32,desk:{x,y}}};
    });
  }

  function highlightSeat(id){
    const slot=shown.find(({a})=>a.id===id)?.slot;
    const nextIndex=slot?.i??-1;
    if(nextIndex===hoverAg)return;
    hoverAg=nextIndex;
    for(const [key,el] of cardsById)el.toggleAttribute('data-seat-highlight',key===id);
    realRoom();
  }

  function renderSeats(total,fresh){
    const focused=SR.activeElement, focusedId=focused?.dataset.seat;
    // The outer frame also uses the full team size. Paging must not move the room.
    board.classList.toggle('compact',total<=7);
    const people=ceoEl('div',null,'ceo-people');
    cardsEl.replaceChildren(people);cardsById.clear();
    const columns=shown.length<=7?shown.length:Math.ceil(shown.length/2);
    for(const [i,{a,slot}] of shown.entries()){
      if(i%columns===0)people.append(ceoEl('div'));
      const el=ceoEl('article',null,'card '+(a.active?'work':'idle'));
      el.dataset.seat=a.id;
      el.style.setProperty('--c',slot.col);
      const head=ceoEl('div',null,'c1'),av=ceoEl('img',null,'av'),name=ceoEl('div',null,'nm');
      av.src=avatarURL(slot);av.alt='';name.append(ceoEl('b',a.title));
      if(a.role!==a.title)name.append(ceoEl('span',a.role));
      head.append(av,name,ceoEl('em',a.tasks.length+' 件工单','tg'));
      const row=ceoEl('div',null,'c3');
      row.append(ceoEl('span',a.status,'k'));
      const tail=ceoEl('div',null,'c4');
      if(a.tasks[0]&&!a.tasks[0].accepted)tail.append(ceoEl('span',a.tasks[0].title,'q'));
      const bar=ceoEl('div',null,'bar'),mark=ceoEl('i');
      mark.style.width=(a.tasks.length?100*a.tasks.filter(t=>t.accepted).length/a.tasks.length:0)+'%';bar.append(mark);
      el.append(head,row,bar,tail);ceoClick(el,'agent',a.id);
      el.onpointerenter=el.onfocus=()=>highlightSeat(a.id);
      el.onpointerleave=el.onblur=()=>highlightSeat();
      el.toggleAttribute('data-seat-highlight',hoverAg===slot.i);
      cardsById.set(a.id,el);people.lastElementChild.append(el);
    }
    if(!shown.length)people.append(ceoEl('article',fresh?'项目还没有登记成员':ceoStatus(),'card'));
    const pages=Math.ceil(total/pageSize);
    if(fresh){
      const tools=ceoEl('div',null,'ceo-team-tools');
      tools.append(crawler);
      if(pages>1){
        const pageLabel=total+' 人 · 第 '+(page+1)+' / '+pages+' 页';
        ceoTxt(next,pageLabel+' · 下一页');next.setAttribute('aria-label',pageLabel+'，下一页');
        tools.append(next);
      }else if(total){
        tools.append(ceoEl('span',total+' 位成员','card ceo-seat-total'));
      }
      cardsEl.append(tools);
    }
    if(focused===next&&cardsEl.contains(next))next.focus({preventScroll:true});
    if(focusedId)cardsById.get(focusedId)?.focus({preventScroll:true});
  }

  function paintLive(dt=0){
    realRoom();liveFlywheel(dt);
    if(ceoFresh()&&!host.hidden)drawSpider();
    else {spx.setTransform(1,0,0,1,0,0);spx.clearRect(0,0,spc.width,spc.height);}
  }

  function realSpider(){
    tip.hidden=true;flyTip.hidden=true;
    const d=CEO_DATA,fresh=Boolean(ceoFresh());
    const total=fresh?d.agents.length:0;
    page=Math.min(page,Math.max(0,Math.ceil(total/pageSize)-1));
    const oldSeats=shown.map(({a})=>a.id);
    shown=assignSeats(fresh?d.agents.slice(page*pageSize,(page+1)*pageSize):[]);
    const seatsChanged=oldSeats.length!==shown.length||shown.some(({a},i)=>a.id!==oldSeats[i]);
    if(seatsChanged)hoverAg=-1;
    sampleUsage(d);renderSeats(total,fresh);renderLivePanels(d,fresh);
    layout();drawReviewTotals();
    // A paused project still has readable records, but no live handoffs.
    // Changing the seat page alone only invalidates the old coordinates.
    const live=fresh&&!d.projectPaused;
    if(!live)receiptQueue.length=0;
    if(!live||seatsChanged)clearMotion();
    const playing=live&&!paused&&!host.hidden;
    receiptQueue.push(...trackReceipts(d,playing));
    if(receiptQueue.length>100)receiptQueue.splice(0,receiptQueue.length-100);
    if(playing&&!motionUntil&&receiptQueue.length)nextReceipt();
    paintLive();
  }

  function seatAt(e){
    const {x,y}=stagePt(e);
    return shown.find(({slot})=>slot.desk
      ? Math.abs(slot.desk.x-x)<62&&y>slot.desk.y-58&&y<slot.desk.y+54
      : Math.abs(slot.x-x)<112&&y>slot.y-25&&y<slot.y+60);
  }
  sc.setAttribute('aria-label','项目成员的工位。选择工位或用键盘打开成员卡片，查看工作详情。');
  flyCv.setAttribute('aria-label','交付飞轮。确认交付或退回后会出现光效。');
  sc.addEventListener('pointermove',e=>{
    const hit=seatAt(e);
    highlightSeat(hit?.a.id);tip.hidden=!hit;
    if(hit){
      ceoTxt(tip,hit.a.title+' · '+hit.a.status);
      tip.style.left=Math.max(0,hit.slot.x-90)+'px';tip.style.top=Math.max(0,hit.slot.y-40)+'px';
    }
  });
  sc.addEventListener('pointerleave',()=>{tip.hidden=true;highlightSeat();});
  sc.addEventListener('click',e=>{const hit=seatAt(e);if(hit)ceoSelect('agent',hit.a.id);});
  flyCv.addEventListener('pointermove',e=>{
    const r=flyCv.getBoundingClientRect(),x=(e.clientX-r.left)*FW/r.width,y=(e.clientY-r.top)*FH/r.height;
    const p=flyLabels.find(a=>Math.hypot(a.x-x,a.y-y)<25);
    flyTip.hidden=!p;
    if(p){ceoTxt(flyTip,p.label+' / '+p.count);flyTip.style.left=Math.max(0,p.x-60)+'px';flyTip.style.top=Math.max(0,p.y-30)+'px';}
  });
  flyCv.addEventListener('pointerleave',()=>{flyTip.hidden=true;});
  new ResizeObserver(()=>{layout();drawReviewTotals();paintLive();}).observe(fitEl);
  CEO_MOTION_SUBSCRIBERS.push(setPaused);setPaused(ceoMotionPaused);
  addEventListener('message',e=>{
    if(e.source===parent&&e.data?.type==='ceo-display-speed'&&[1,3].includes(e.data.speed))speed=e.data.speed;
  });
  CEO_SUBSCRIBERS.push(realSpider);realSpider();
  let prev=performance.now(),clockAt=0,nextPatrol=0,patrolIndex=0;
  // Idle inspection labels a real station without manufacturing events or touching counters.
  function inspectSeat(now){
    if(now<nextPatrol||!shown.length||SP.tgt||SP.q.length)return;
    const {slot,a}=shown[patrolIndex++%shown.length];
    const rect=()=>slot.desk?deskRect(slot):{x:R.stage.x+slot.x-112,y:R.stage.y+slot.y-25,w:224,h:85};
    spiderGo({kind:'patrol',rect,text:'巡视 · '+a.title.slice(0,18),web:true,dur:1.8,card:-1});
    nextPatrol=now+8000;
  }
  function liveFrame(now){
    requestAnimationFrame(liveFrame);
    const dt=Math.min(.05,(now-prev)/1000)*speed;prev=now;
    if(host.hidden||paused||!ceoFresh()||CEO_DATA.projectPaused)return;
    inspectSeat(now);
    if(!(SP.tgt||SP.q.length||SP.webs.length||SP.anchor||packets.length||papers.length||rings.length||shots.length||flyInputs.length||wheelKick||motionUntil)){
      if(now-clockAt>=1000){clockAt=now;realRoom();}
      return;
    }
    animT+=dt;
    if(motionUntil&&animT>=motionUntil){motionUntil=0;nextReceipt();}
    spiderStep(dt);
    if(SP.anchor&&animT-SP.anchor.born>2.5)SP.anchor=null;
    for(let i=packets.length-1;i>=0;i--){
      const p=packets[i];p.t+=dt/p.dur;
      if(p.t>=1){packets.splice(i,1);p.done?.();}
    }
    for(let i=papers.length-1;i>=0;i--){
      const p=papers[i];p.vy+=260*dt;p.x+=p.vx*dt;p.y+=p.vy*dt;p.r+=p.vr*dt;p.life-=dt;
      if(p.life<=0)papers.splice(i,1);
    }
    wheelRot+=wheelKick*dt;wheelKick=Math.max(0,wheelKick-dt*.28);
    paintLive(dt);
  }
  requestAnimationFrame(liveFrame);return;
}
buildCards(); buildRules();
new ResizeObserver(() => layout()).observe(fitEl);
if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { buildLayer(); CARD_ORDER.forEach(i => { const img = cardEls[i] && cardEls[i].el.querySelector('.av'); if (img) img.src = avatarURL(AG[i]); }); measure(); needs = true; });
layout();
// 巡检蛛开场：抓住 SCOUT 的卡
{ const r0 = deskRect(AG[3]); SP.x = r0.x + r0.w / 2; SP.y = r0.y + r0.h / 2; }
plantLegs();
SP.tgt = {kind: 'patrol', rect: () => deskRect(AG[3]), text: `巡检 COPY · ${AG[3].cur ? AG[3].cur.id : ''} 先读再派`, web: true, dur: 3, card: -1};
arrive();
nextCodeSet(); renderCode();
clockTick(); setInterval(clockTick, 1000);
setInterval(() => { if (!paused && !host.hidden) typeTick(); }, 34);
renderCards(); renderFeed(); renderReview(); renderRules(); renderFlow(); renderHeader();
setPaused(reduce);
requestAnimationFrame(frame);
}

// Mount only the paper-white SPIDER scene. The host owns all controls.
(() => {
  'use strict';
  function installNavigation(sr){
    const map=[['.hdr .brand','projects'],['.goal','briefing'],['.fh h2','delivery'],['#feed','briefing'],['#rtab','delivery'],['#rules','permissions'],['#code','briefing']];
    // Only stable section labels (never data nodes) navigate; individual rows retain verified detail clicks.
    for(const [selector,route] of map){
      const node=sr.querySelector(selector);
      if(!node)continue;
      const heading=node.closest('article')?.querySelector('h2')||node;
      if(!heading||heading.dataset.ceoRoute)continue;
      heading.dataset.ceoRoute=route;
      heading.setAttribute('role','button');heading.tabIndex=0;
      const enabled=()=>route==='projects'||!!ceoFresh();
      const update=()=>{heading.setAttribute('aria-disabled',String(!enabled()));heading.title=enabled()?'打开对应项目页面':'请重新核实项目记录，或打开项目目录';};
      CEO_SUBSCRIBERS.push(update);update();
      const go=()=>{if(enabled())parent.postMessage({type:'ceo-warroom-route',route},'*');};
      heading.addEventListener('click',go);
      heading.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();go();}});
    }
    const style=document.createElement('style');
    style.textContent='[data-ceo-route]{cursor:pointer;pointer-events:auto}[data-ceo-route]::after{content:" ↗";font-size:.72em;opacity:.7}[data-ceo-route][aria-disabled=true]{cursor:not-allowed;opacity:.65}[data-ceo-route]:hover{text-decoration:underline;text-underline-offset:4px}[data-ceo-route]:focus-visible{outline:2px solid currentColor;outline-offset:3px}';
    sr.append(style);
  }

  const host=document.getElementById('host-spider');
  const shadow=host.attachShadow({mode:'open'});
  shadow.appendChild(document.getElementById('tpl-spider').content.cloneNode(true));
  mountSpider(host,shadow);
  installNavigation(shadow);
  parent.postMessage({type:'ceo-display-ready'},'*');
})();
