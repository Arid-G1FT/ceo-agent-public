# 在 CEOA Kernel 试用创新探索和专家会诊

工作单 #6 (private development record not distributed) · [评测试验](innovation-trial.md) · [Phoenix 基线](phoenix-evaluation.md) · 自动输出未经人工抽验。

## 通过个人 Dot 在已连接电脑上发起项目

机主直接对自己的 Dot 提出项目需求。Dot 是根协调者，本地 Codex 任务负责转交和执行，Kernel 保存项目、分配工单并检查权限。Dot 可以使用已连接电脑上的本地任务，见 [OpenAI 的 Dot 使用说明](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot)。本机插件不会自动接管任何云端聊天。

第一次可对 Dot 说「用已连接电脑上的 ceo-agent 技能检查我的根协调者入口，不建项」。收到正确的 Dot 名称和两项决策步骤后，可以说「请启动一个项目，为展会预约编写本地分析草案。每小时最多容纳十人，怎样同时安排候补和无障碍留位。」真实数据只在明确授权后使用。

| 阶段 | 负责方 | 验证信号 |
|---|---|---|
| 入口 | 机主、Dot | 本机 `draft-info` 显示预期名称及 LOCAL_DRAFT。无匹配委托不启动 |
| 预审、探索 | 已连接电脑上的 Codex 任务 | 原文只登记一次，按票生成基准及候选。审核前无执行工单 |
| 判断是否会诊 | Dot | TRIAGE 原答绑定当前委托、阶段和票号。无增量可跳过，缺信息才邀请，专家规模不决定执行团队规模 |
| 独立首稿、交叉质询、去重复评 | 受邀专家和本地任务 | 首轮仅见共享及本人摘录，质询针对指定匿名方案。未决异议暂停派工 |
| 确定方案 | Dot | PROPOSE 只分配基准或已选方向。退回的提案必须重新回传 |
| 审核和执行 | 独立审案者、Kernel、执行者 | 只在授权内自动生成文本工单。独立验收所有交付及证据后才显示 COMPLETED |

### 本地草案入口的判定和暂停提示

例如「背景已说明。请发起展台方案设计，仅限本地设计草案，不外发。」机主可以在说明背景后发起专家会诊、方案设计或研究分析，无需特意写“项目”。请在同一条消息中明确任务和本地文字范围。原有项目指令仍可使用。`PREVIEW` 只表示收到原文并通过预审，不建项目、不派工。

入口按分句识别明确的禁止动作。「不外发」只限制外发，后文若又要求「发给客户」仍会暂停。问句、示例中的指令、待批条件和暂缓要求不能授权启动。该判断只用于机主原话，标题、提案和工单仍单独检查。

`draft-intake` 和 `draft-start` 暂停时读取 `reason` 中的具体建议。新记录还提供 `reason_code`。同一请求重试会重放首次暂停结果，旧记录可能没有原因码。

| 原因码 | 处理方式 |
|---|---|
| `START_UNCLEAR`、`TASK_UNCLEAR`、`SCOPE_UNCLEAR` | 由机主补充当前启动意图、任务或本地范围，保留原文 |
| `NOT_DIRECTIVE`、`ON_HOLD` | 等待明确的新指令，不将提问或待批事项当作授权 |
| `RISK_ACTION`、`RISK_TITLE` | 核对任务或标题涉及的实际操作，不擅自删去限制 |
| `EXPIRED`、`SUPERSEDED` | 核对两小时有效期与后续消息，已失效的委托不能复用 |

部署在机主信任的电脑。使用单独的 SQLite 和产物目录，服务只监听 `127.0.0.1`，关闭转发头信任。由机主明确启用进程变量 `CEO_AGENT_PLANNING=1` 和 `CEO_AGENT_LOCAL_DRAFTS=1`，再用 `CEO_AGENT_DOT_ROOT` 指定显示名。未设置显示名时是直接 Codex 模式。关掉任一开关会拦截新工作，已经领取的票只可按原始用量结算。和外部秘书 relay 的项目主权切换相互独立，已切给外部的项目不能在这里继续派单。

本地声明和原任务回执用于核对来源，没有平台签名保证。只有可信的本机进程可以共用该环境。实名生产验收需要比对 Dot 实际答复、本机委托、两次根决策回执、审批决议、工单与产物证据。仅显示名称、模拟身份或桌面插件测试不足以验证 Dot 已接手。不带历史对话，不把真实需求写进代码库或评测集。

只授权生成本地分析、文稿及代码草案。运营动作、外发、交易、部署和写入业务文件一律停下确认。产品不能恢复原任务时保留项目号和待结票，禁止换身份重建。完整调用方式见 [Codex 插件指引](../plugins/ceo-agent/skills/ceo-agent/SKILL.md)。以下是另行使用的机主命令行流程。

### 机主明确要求会诊

机主也可以说「请正式启动展台设计的专家会诊，只做本地设计草案」。这样的委托不必包含“项目”二字。已明确启动项目时，也可单独写「必须召开专家会诊」或「专家会诊不能跳过」。入口只做预审。遇到会诊意图不明、多处提及会诊、问句、暂缓、待确认或超出本地文字权限的操作，会暂停确认。一般项目继续由 Dot 判断是否会诊。

明确要求的会诊需要至少两位独立专家和各自的材料摘录。Dot 仍须亲自提交 TRIAGE 和 PROPOSE，不能选 SKIP。专家缺席时须先解决阻塞，独立审案通过后才能派单。原先已暂停的请求不会自动恢复。机主明确要求修复后续接时，由 Dot 在原任务中原样提交本次获准的需求，给新委托一个稳定编号。重试同一委托时复用该编号。

### 会诊被异议阻断时

根协调者从 `draft-status.objections` 读取编号、异议类型、具体分歧和复验条件。未解决时不得派工。只允许可信的本机操作员通过已有的 `planning-resolve` 命令处理，模型和插件没有这个操作。FACT 要有获准事实，CEO 需要机主决定。

直接委托最初只有需求原文。对于 TEST，机主核对实际实验记录后，可以在本地命令中额外附上 `experiment`。它包含全新 id、固定的 kind 值 EXPERIMENT、描述复现条件及实测值的 summary 和版本 version。用工程中 `host_common.fingerprint([pid, objection, id, summary])` 计算版本，evidence 必须引用这个 id，method 必须是 EXPERIMENT。摘要只允许放机主核准公开给根协调者及审案者的证据。版本核对只能防止误用，实验的来源和真实性由操作员负责。此步骤保留原决议范围，解除最后一项阻断后须重新取票提案、独立审案。

如果本地草案因权限、措辞或独立审核意见被暂停，`draft-status` 中的 `returnable_proposal` 是允许退回的当前提案摘要。只有机主可用已有的 `planning-return`，将这一摘要作为 decision 并提供 reason。该操作仅否决旧稿，要求根协调者用新票重写，保留原始记录，不增加权限。已撤回的请求、过期版本或还在处理的票不能借此恢复。Kernel 按校验后的计划和分工比对所有被机主退回的工单，换票或只改收益说明仍会暂停。提案者和独立审案者都能看到历次机主退回意见，并须核对实质修改。新稿仍须通过全部检查和独立审案。


Windows 机主可双击 [Return-Local-Draft.cmd](../scripts/Return-Local-Draft.cmd)，无需打开原启动终端。若 Codex 负责启动本机 Kernel，在该实例**启动时**使用 \`npm run dev -- --owner-return\`（等效于在已有本机启动环境中设置 \`CEO_AGENT_OWNER_RETURN_RECEIPTS=1\`），并沿用显式配置的已有绝对 \`CEO_AGENT_DB\` 路径、规划/本地草案开关及可选 Dot 映射。这个开关不会打开网页或 HTTP 审批入口。

启用后，新启动的本机 Windows SQLite 实例向同一 Windows 用户的私有 LocalAppData 目录原子发布运行回执，并用 Windows DPAPI 封存；只包含数据库位置和文件身份、实例编号/PID/进程创建时间、时效、两个草案开关和可选 Dot 名称，不写凭据。窗口可脱离启动终端找到项目所属的唯一有效实例；旧回执、另一个用户、实例已退出、数据库换文件、匹配多个实例一律不作为授权。尚未启用回执的实例只能使用原来继承相同显式配置的受信任机主启动方式，不猜测运行库；应用了源码修复也不会自动改到已在运行的实例。

输入项目 UUID 后，核对完整提案版本、项目和数据库，再填实际原因并手动输入显示的确认文字。程序在写入前重新校验数据库归当前 Windows 交互用户所有、同一实例仍有效及提案版本仍匹配；旧稿退回留下审计记录，新稿仍须独立审核。默认本机网页未验证机主身份，因此没有开放退回接口。此控件不提供 HTTP、MCP 或自动确认入口。


## 使用前先确定谁有权做什么

本次会诊试点仅支持本机隔离 SQLite 库。会诊表随本地 SQLite 初始化建立，旧版 SQLite 备份可按原格式读取。现有 PostgreSQL 项目继续使用原表和原异地备份清单。选择 PostgreSQL 时，机主规划命令会在连接前拒绝。此版本未提供云端会诊或执行云库迁移。

只有可信的本机操作员可以为**空白草稿**开启试点。普通项目走现有入口。以下命令在独立测试库执行，不能将机主终端或数据库权限交给模型。当前支持 `OFFLINE`，由已授权的宿主提供结构化回执。Kernel 不主动联网、调用模型、常驻拉起专家或激活业务。宿主声明的身份无法替代平台身份认证。真实模型试验另用合成题和隔离推理进程，需单独授权。

| 角色 | 可以做的事 | 限制 |
|---|---|---|
| CEO 或可信操作员 | 确认目标和材料、预留和结算、审批绑定的决议、撤权 | 不把审批能力放进普通模型或秘书接口 |
| 根协调者 | 预审、逐条找方案、质询、提出人选、说明取舍及编制 | 只拿当前规划包，不能批准自己的方案 |
| 专家 | 按邀请独立提交和质询，必要时参与复议 | 无执行权限，只见获准材料，不能自行增加成员 |
| 独立审案者 | 核对提案、原件、反例、权限和预算 | 不得兼任起草人、专家或执行者 |
| 承接人 | 批准并激活后领取正式工单 | 按授权版本及责任书执行。需要长期协调的专家可兼任，必须明确交接 |
| 业务终审者 | 按现有 Host 合同查看产物及全部证据 | 禁止自审。否决一条路线的实证报告也可成为合格交付 |

## 从需求到审批

在同一个受控环境里用 V1 创建空白草稿，通过 `POST /api/v2/host/capabilities` 注册各宿主，保留项目 ID 和每个 `capability_id`。先确认每人身份及会话唯一，专家和执行名单可以有交集。机主命令从标准输入读取一个非敏感 JSON，对应 [organization.run](../services/control_plane/organization.py) 的第一个参数和第二个参数。以下示意假定测试库和合成角色已就绪。

```powershell
$env:CEO_AGENT_PLANNING = "1"
@{pid=$pidValue; spec=$approvedBrief} | ConvertTo-Json -Depth 20 |
    python -B -m services.control_plane.organization planning-open
@{pid=$pidValue} | ConvertTo-Json |
    python -B -m services.control_plane.organization planning-view
```

`$approvedBrief` 对应 [Brief](../services/control_plane/planning/contracts.py)。[完整合成样例](../tests/addendum/plan_case.py) 包含声明、基准、候选、评分、主张、独立审核和批准。示例数值只用于合成测试。试点首次打开时冻结下列内容。

- 项目标题、目标、约束、交付物、主责 `lead`、独立审核 `reviewer`、`executors` 和可邀 `experts`。专家分别指定角色、身份及允许查看的材料 ID。材料有 ID、版本、摘要和种类 `FACT` 或 `EXPERIMENT`。
- `quality`、`execution_tools`、`execution_budget` 给正式计划设上限。规划期只有读材料和提交本轮回执两项权利。正式工单必须显式限制工具及网络，禁止在会诊交接中暗带收费路由或原生作业。
- `budget` 含请求数、总 Token、单次最大 Token，现金上限为零。`search_until` 和 `expires_at` 必须携带时区。`target`、`max_paths`、`duplicate_limit` 和 `roundtable` 在启动后不能悄悄改写。
- 同一草稿重复打开只接受同一授权。普通 V1/V2 规划、追加任务及直接编辑不能绕过绑定。Host 工单只走原有 Host 执行通道，V1 通用决策不可挂起或恢复这些尝试。

每次只取 `planning-view.next` 所指的一步。`next` 为 null 时检查阶段、未结预留、阻断和授权。受信任的宿主只把当前包交给匹配的身份，并另行核对使用的工具和实际用量。

```python
from services.control_plane.organization import run

state = run("planning-view", {"pid": pid})
if state["next"]:
    packet = run("planning-reserve", {"pid": pid, **state["next"]})
    # 先按 ticket 查宿主回执。仅在能证明尚未执行时提交新工作。
    # answer 符合 packet["reply_schema"]，usage 来自实际宿主。
    settlement = run("planning-settle", {
        "pid": pid, "actor": packet["actor"], "ticket": packet["ticket"],
        "usage": usage, "answer": answer, "failed": False,
    })
```

`usage` 必须带 `ref`、`input_tokens`、`output_tokens`、`cash_micros`。预留时立即扣一个请求并锁定单次上限。缺账时暂停，禁止推测用量、重新发起或抹账。宿主明确失败时送 `failed=true` 和可核对的用量。撤权、超时、无效答卷也要结算，超额将撤权。相同 key 重取原包或原收据，相同提交重复结算只计一次。崩溃重启后先按原 ticket 核实，重取规划包本身不能证明外部操作尚未发生。

| 当前阶段 | 提交者及动作 | 进入下一步的条件 |
|---|---|---|
| BASELINE | 主责独立列出现有最佳方案、机制、依据和风险 | 有效原稿锁定后才能探索 |
| EXPLORE、ASSESS | 主责每次提交一条因果机制及最低成本实验，逐项打分并对比全部相关旧卡 | 六维均达 3/5，非同机制，无未解严重反例。零新增也可结束 |
| REPAIR、REFINE、BLIND | 修补一项临界缺陷，或精炼同一机制并交换匿名卡顺序复评 | 每方向至多两次追加，修补至多一次。新意退化、顺序偏好或平局保留更好的合格旧稿 |
| TRIAGE | 主责给出未决问题、证据、每位专家的新信息 | 无增量时 SKIP。缺证据、跨领域冲突、方向集中可按需邀请。`roundtable=false` 只允许跳过 |
| FIRST、DEBATE | 每位专家先独立交稿，再看相关匿名卡质询、组合或转向 | 封存期间不得读取他人首稿。组合需两张不同的父卡。新增卡须复评 |
| PROPOSE、REVIEW_PLAN | 主责按现有 PlanProposal 提交责任、依赖、预算、权限和验收，再由独立审案者核对 | 负面证据不能用多数票覆盖。退回重新起草，批准前无业务工单 |
| AWAITING_APPROVAL、APPROVED | 机主核对 `planning-view.summary`，按 `decision` 批准并激活 | 同版只能激活一次，换版重审。会诊人数与执行人数独立 |

`planning-card` 接收 `pid,direction`，direction 是 `view.cards` 中的卡片键。可查原稿、作者、机制方向、父项、版本、去留理由、复议条件、评分和本卡所引材料。`planning-view` 可传 `status` 过滤 SELECTED、NEEDS_REPAIR、REPLACED、DUPLICATE、RESERVE、REJECTED 等状态。摘要区分新增选择、基准同机制变体、修订、异议、预期收益、实验、风险和待拍板项。基准变体仍待验证，不能作为新增方向派工。模型生成的文案、收益和评分均未经人工抽验。

## 证据分工与反例复核

新建规划时，机主可在 `Brief` 中设置 `roundtable=true` 和 `panel_policy="EVIDENCE_V2"`。这项设置随授权冻结。未指定策略的历史会诊仍按原协议回放，`SKIP` 继续单人探索。会诊不改变执行人数、权限、总候选上限或默认启用状态。

1. 主责在 `TRIAGE` 中只把公共信息放进问题与共享证据。每个邀请指定一项专家获准查看的独立来源。不同 ID 下相同的规范化摘要不能重复占位。摘要相异不能证明信息独立，仍需主责核查。
2. `FIRST` 只发公共材料和本席来源。专家须引用本席来源，能看到的已覆盖机制名称也受当前材料范围限制。可以只提反例。所有首稿封存后才恢复各自完整授权。两轮专家包均省略原始项目输入与质量要求。需要共享的约束应写入公共材料。宿主不得另行附加原始题面、机主摘要或他人未授权的材料。
3. `DEBATE` 的 `target` 是指定的匿名质询对象，只有自己可见时做自查。将该标识作为唯一的 `targets` 项，提交 `condition`、`challenge`、`expected`、`test`。用 `COUNTER` 保留己方首稿，用 `PIVOT` 和 `idea` 替换自己的席位。修订稿只在全部回应或缺席记录齐备后生效。旧稿留档，未额外占用候选位。
4. 主责在 `ASSESS` 中对照原稿的反例复核最终卡片。提交 `verdict` 和 `explanation`。已证伪用 `REFUTED` 拒绝。未决用 `UNRESOLVED`，即使填写了 `counterexample` 也会保留原文，重复机制仍判重，其余进入 `RESERVE` 待查，不参与提案。反例不成立用 `SURVIVES`，仍须通过原评分和判重，另有严重反例时仍会拒绝。无对应质询的卡不能入选。阻断项仍按原裁决权限单独解决。机主通过 `planning-card` 核对首稿、质询、终稿与判定。已结算的旧票重试只返回原回执。

合成题评测显式使用 `pilot.run_pair(..., panel_policy="EVIDENCE_V2")`。只在实际会诊时改变最后两席的首稿、质询与复核。匿名评分仍覆盖所有终稿。判读时单列内核入选数与实际执行达标数。模型结论未经人工抽验。

## 机主裁决和正式交接

所有命令都带 `pid`。不要把整个状态或机主回执转发给专家。

| 命令 | 额外字段 | 结果 |
|---|---|---|
| `planning-unavailable` | actor、reason | 当前受邀者不可用，保留降级记录。关键缺席形成阻断 |
| `planning-resolve` | objection、method、evidence、rationale | FACT 用 EVIDENCE，TEST 用 EXPERIMENT 且需实验材料，CEO 由机主处理。授权范围变动不能凭文字扩大 |
| `planning-return` | decision、reason | 撤回尚未激活的版本，原批准失效 |
| `planning-approve` | decision | 仅批准指定摘要和版本 |
| `planning-activate` | decision | 原子提交已有 Host 计划，附责任书、依赖、批准版本及承接人。后续沿用 [V2 交付合同](v2-contracts.md) |
| `planning-revoke` | reason | 停止规划和受控工单的继续领取及提交，未结工作仍须据实结算 |
| `planning-archive` | reason | 只对未激活、无未结预留的草稿解除规划占用，保留档案。再次走试点请创建新草稿 |

日常跨团队问题沿用[同项目定向沟通](organization.md)，适用于有权限且可交互的工单。冻结任务不能成为新收件人。发生实质变化时才复议。

1. `planning-feedback` 的 `event` 记录事件 ID、任务、触发原因、条件、效果、证据及 PASSED、FAILED 或 UNMEASURED。已测结果必须引用本项目本任务经独立验收的原始产物。重复事件幂等。不自动写入通用记忆。
2. 已完成或已取消项目的新增反馈只留档。进行中项目的 CLARIFY 走横向澄清，OUTCOME 留档。出现 COUNTEREXAMPLE、NEW_EVIDENCE、UPSTREAM_CHANGED 或两次独立返工的 REWORK 时，机主可执行 `planning-reopen`，提供 `event_id, actors`。只冻结相关任务和依赖它们的下游，无关分支继续原版本。
   - 受邀者只见自己相关的受影响任务。普通承接人默认可见该任务的方向引用材料，未绑定方向时可见基准引用材料。专家沿用原批准资料范围。
   - 机主可按人指定 `share`，例如 `{"actor_id":["rule"]}`。只允许指定该事件引用的证据，专家仍受原范围限制。未获准查看全部事件证据时隐藏事件条件，答卷也不能引用未获准材料。
3. 安全可修订时通过原预留和结算动作依次完成 CHANGE_ADVICE、CHANGE_DRAFT、REVIEW_CHANGE。用 `planning-view.change.decision` 执行 `planning-reapprove`。新版只更新受影响任务，权限必须在原许可包络内，保留旧尝试、证据和上版决定。交给参会专家时，初次指派与改派均须在对应任务上明确 `continuing=true` 表示确需持续协调。`summary.current_handoffs` 展示变更后的承接。
4. 运行中、已完成、未结算等不适合替换的情况进入 BLOCKED_CHANGE 并保留待决策。通用审批不能解冻。若证据证实无需变更，机主可用 `planning-keep` 提交 `decision_id, evidence, reason`，再次核验影响范围和旧授权后只保留原任务，不创建任何新授权、租约、重试或改派。仍需变更时保持冻结，另行审批处理。

关闭试点时将 `CEO_AGENT_PLANNING` 取消或置为 `0`。停止后能查看记录并结算既有预留。已正式激活的任务仍按原版权限、有效期和冻结状态运行，需撤回时显式撤权。停用 Phoenix 不影响 Kernel 的规划和执行。试验限制及公开复验方法见[验证记录](verification/consultation/README.md)。
