# 智能组织增补指南

规划试点见[创新探索和专家会诊](planning.md)，固定回归集和断线复测见[Phoenix 评测](phoenix-evaluation.md)。两项均需显式启用。

公开复验方法、计量方式和证据边界见[隔离环境复验说明](organization-field-verification.md)。实际操作仍需符合对应项目的授权。

This guide describes coordination and organization interfaces. Private development records are not distributed.

## 使用边界

以下命令在源码根目录、单机机主账户及专用测试库中运行。控制面和私有秘书入口必须指向同一个获准数据库。机主能直接操作数据库，普通模型只能拿到被分配的接口。不要开放机主 API、控制台、原始宿主租约或主密钥给秘书连接。不要把不受信任的宿主进程放到机主进程权限域中。宿主的本地身份映射不能证明网络对端身份。

先按 [README](../README.md) 准备依赖。在接入其他应用前，运行下列命令查看机主动作。

~~~powershell
python -m services.control_plane.organization --help
~~~

每次调用只执行一个动作，参数从标准输入读取一个 JSON 对象。用交互终端执行 `secretary-bind` 时，先输入一行非敏感参数，再按提示隐藏输入独立的临时凭证。凭证与连接一一对应，至少 32 个 ASCII 字符。禁止通过命令行参数、模型、聊天、配置示例或版本库传递原文。保留机主回执中的项目、连接、版本和时间。下表的字段名对应 [机主命令](../services/control_plane/organization.py)。

| 动作 | 输入 | 操作效果 |
|---|---|---|
| `charter-amend` | task_id、expected_version、spec | 比较版本后更新下一次领单的规则 |
| `host-attest` / `host-withdraw` | capability_id，登记时另给 verified、expires、build | 按宿主声明登记或撤回经机主核对的逐项实测摘要。expires 必须有时区 |
| `release-request` / `release` | artifact_id，投递另给 grant_id | 前者创建待审批，机主在原审批入口批准并授予对应节点后，后者投递到隔离信箱 |
| `secretary-bind` | pid、kind、scopes、memory_ids、artifact_ids、lifetime | 选择可共享的偏好和已审产物，最长 86400 秒 |
| `secretary-transfer` / `secretary-revoke` | pid、connection_id，转交另给 expected_epoch | 转交主责或撤销绑定。撤销主责时暂停主动派工 |
| `secretary-export` / `secretary-restore` | 导出用 pid、memory_ids，恢复用 pid、state、expected_hash | 迁移选定偏好和项目游标。恢复摘要须独立核对 |
| `secretary-reconcile` | pid、delivery_id、outcome、receipt | 凭接收端证据确认 DELIVERED 或允许 RETRY_AUTHORIZED |
| `routes-authorize` / `routes-revoke` | pid，授权另给 routes、requests、tokens、expires、meter | 启用或撤销项目模型清单。原有用量累计保留 |
| `routes-reconcile` / `native-reconcile` | attempt_id、call_id 或 run_id、usage、billed_micros、receipt | 默认账本只接收零现金且可核对的用量。隔离计量窗口另按实际票据核销 |

## G · 工单和宿主

用既有 `POST /api/v2/host/projects/{project_id}/plan` 提交任务。每个节点的 permissions 是上界。按需给任务添加下面的 charter，示例允许对隔离项目中的一个目录进行读写。

~~~json
{"charter":{"tools":["files"],"read":["ui"],"write":["ui"],"network":"deny","require":[]}}
~~~

工单记录规则版本、SHA-256、来源合同、工具、预算、实际写者、停止条件和能力证据。普通更新对下一份工单生效。任务暂停、节点撤销、租约过期、能力证明撤回或路由授权失效会阻断相应操作。复用旧工单时需保留原有租约。对同一范围重复领单或使用旧代提交时，应先核对原 Attempt 和事件。

| 控制 | Kernel | 宿主执行及边界 |
|---|---|---|
| 工作区 | `workspace` 校验项目、读写根、工具、重叠路径、链接和单一写者 | Docker 探针验证双工作区、只读挂载、根只读和网络隔离。该证明仅覆盖实测镜像与参数 |
| 工具及网络 | 受管文件接口按冻结后权限执行，DeerFlow 授权与显式工具裁减同时生效 | DSH、Codex、Claude Code、Antigravity 的原生能力默认未认证。沙箱参数和提示词本身无法证明禁止其他工具和外发 |
| 预算 | DSH 逐调用核准并记账，受管原生调用使用同一项目预算门 | 默认使用零现金账本。隔离外部账户须另获机主授权并能强制逐次限流，无法限制内部多次请求的宿主禁止实调 |
| 取消 | 拒绝失效执行者的回传，限制接续次数 | Windows Job 观察本地进程树和临时目录。Linux 进程组及厂商远端资源终态需另测 |
| 验收与投递 | 独立审核覆盖每份产物和证据，发布另核对机主审批、版本、哈希、节点、目标和有效期 | 隔离信箱为本地持久记录，无外部通知或生产发布 |

`require` 可以指定 native_files、native_tools、native_network、native_cleanup。机主以 `verified` 把每个能力关联至真实实测报告的 SHA-256。Kernel 比较已登记证明、身份和有效期，机主负责核对报告、环境和构建，升级后撤回旧证明并重测。声明不能自行成为证明。生产场景还需要独立的身份隔离和生产放行。

## S · 更换秘书

1. 在隔离环境分别为 self、dot、muse 绑定入口。查询只给 read。需要主责时给 read、dispatch、remind 三项。各自使用独立凭证及项目 ID。变更时按最新 epoch 转交，切回自研也执行一次转交。
2. 机主在受控网络内运行 `python -m uvicorn services.coordinator.relay:app --host 127.0.0.1 --port 8787 --no-access-log`。此应用只提供 `POST /v1/projects/{pid}/call`。网络入口如需跨机器访问，另行核准私有通道和 TLS。
3. 在受信任的接入进程配置 CEO_RELAY_ORIGIN、CEO_RELAY_PROJECT、CEO_RELAY_ENTRY，秘密由本地凭证设施注入 CEO_RELAY_CREDENTIAL。安装 `plugins/ceo-agent` 的锁定依赖后，stdio 命令为 `node plugins/ceo-agent/server/relay.js`。对不支持自定义连接的产品，保留原入口。只支持查询时只开读取权限。
4. 先用 snapshot 读取有效偏好、任务、下一次提醒、最新游标和待决策，再用 artifact 取已授权版本。处理后用 cursor 提交该项目实际事件位置。复杂指令经 intent 形成机主待决策，同项目重发沿用 request_id。连接器不能替机主审批。
5. 只有 take 首次返回 payload 时才允许投递。取得接收回执后用 ack 确认。丢包、断连或切换后如为 UNKNOWN，先由机主核对接收端记录。投递已经完成时保留原投递 ID，只有确认未投递时才授权重试。观察模式、执行暂停和失效绑定均不可新领提醒。

迁移时，原项目事实和证据继续由 Kernel 保存。只在已有同一项目、身份和事件检查点的未绑定目标上恢复选定偏好及游标。原入口私聊、邮箱登录态和供应商密钥不进入交接。SQLite 脱机备份副本撤销连接、宿主证明和路由授权。恢复后重核环境并重新绑定。产品可用性以实际入口回执为准，可查阅 [dot](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot) 和 [Muse](https://www.meta.com/help/superintelligence/1331373868832401/) 的产品资料。

## M · DSH 分会话路由

任务的 `routing_policy` 由 routes 和 max_call_tokens 组成。routes 的每一项含 provider 和 model。责任节点 budget 需同时设置正数 requests、tokens。机主允许清单和父会话策略共同限制子会话。先绑定短时项目授权，再创建执行子会话。

这是可选的程序化宿主集成。部署者为受信的本机 DSH 进程注入 CEO_AGENT_DSH_HOST_PROOF，至少 32 字符的随机值。Kernel 只接收其 UTF-8 字节的 64 位十六进制 SHA-256，环境变量名为 CEO_AGENT_DSH_HOST_SHA256。CEO_AGENT_BASE_URL 指向同一台机器的回环地址。通用 Python 工具无权预留或结算调用。不要给模型继承该环境的任意命令工具。

在 DSH 的受信插件初始化中调用插件的 apply，传入 `managedRoutes: true` 及 `managedAdapters`。每个登记项提供 providers 数组和实际的 LlmAdapter 实例。使用专用路由名，避免抢占既有适配器。纯静态配置无法生成适配器实例。实际接入示例见 [DSH 离线探针](../tests/addendum/dsh-runtime.mjs)。测试夹具在路由授权和插件的对应适配器上均设置布尔值 `offline=true`。真实路由要求 METERED 授权。两者不匹配时在领单前拒绝。

真实预留默认互斥。仅当机主为核验过的受限供应商显式设置布尔值 `parallel=true` 时，同项目同一授权下仍在执行的 DSH 兄弟工单可共享剩余容量。所有预留一直占用令牌额度。Kernel 在原账本锁内复核持有者、回执 ID、调用标签和预留量。其他项目占用、已撤回的工单、历史账本占用、未知或已返回未对账的记录均阻止新预留。非 DSH 路径继续使用原互斥规则。

| 宿主动作 | 使用方式 |
|---|---|
| branch-start | 父会话传 task_id、route，核对原生子会话 ID |
| branch-order | 子会话读取自己的租约、任务、宪章和初始路由 |
| branch-status | 父会话用 child_id 读逐次调用、预留及费用状态 |
| branch-select | 父会话传 child_id、route，只影响未准备的下一步。禁止未授权回退 |
| branch-reattach | 原父会话以 child_id、task_id、initial_route 恢复原工单。更换执行者时领取新工单 |

路由回执区分请求和 DSH 适配器实际分派。缺少执行观察标为 UNVERIFIED，缺用量标为 UNAVAILABLE。两者都不能推断实际费用。供应商内层转发仍需对照供应商侧回执。[DSH 子会话选模说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/subagent/subagent/README.md)

## E · 跨厂商的原生执行与协作

受监督的文本任务指定 charter.harness 为 codex、claude-code 或 antigravity，开启 require_native_receipt，显式设置 network 为 host_policy，tools 和节点权限包含 text。每次只接受一次受控调用，使用临时 HOME 和有上限的独立作业。切勿在同一权限域中运行来源不明的程序。

- native-claim 接收 task_id、harness、version、model、key。返回工单标识。预订 ID 和供应商原生会话 ID 分开保存。
- native-execute 需要 attempt_id、可执行程序的绝对路径 executable、唯一调用 key、approved 为 true、meter 证明和可选的 timeout 秒数。Codex 和 Claude Code 使用各自 CLI，Antigravity 使用安装了 SDK 的独立 Python。机主预先在受管子进程环境注入相应的供应商凭证。受控调用依赖独立限额与凭证环境，未随仓库分发。
- native-status 查询 attempt_id。断连后先查回执，已有成功结果时用 native-replay 传 attempt_id、run_id 重放业务动作。native-recover 仅允许对已取消、确认进程和目录都已回收的最后一次尝试，按同一个 key 安排一次接续。
- 原生回复可以提交单件文本、发消息、确认、取件或结案。需要继续的步骤须重新获准调用。宿主网络失败、超限、无回执时不能生成成功结果。供应商原生上下文不自动迁移。

### 只给执行者当前能用的规则

由任务负责人定义交付物、可读输入和可独立核验的业务条件。执行者自行选择分析方法。权限、预算、版本与状态转换由宿主和 Kernel 校验。每个尝试固定宪章摘要，普通修改留给下次领单，撤权即时生效。

| 时点 | 交给模型 | 由程序检查 |
| --- | --- | --- |
| 只交一份 JSON 数据 | 显式设置 `charter.native_json_file`，给出文件语义、字段与必要示例 | 限受监督的原生工单和单一文件名。只接收一个 JSON 对象，拒绝动作字段、重复键、非有限数及额外正文。宿主绑定原文、运行号与证据。退修后重新验证整份文件 |
| 需要协作 | 给出可达责任、已审输入和当前议题。每轮只执行一项动作 | 跳过只交文件、专用 DeerFlow 任务和依赖未完成的任务。Codex 可保留有明确阶段的普通进度文字。多个候选动作拒收，保留用量 |
| 议题未结 | 按当前状态确认、回复、取件或结案 | 双方成功提交和通过审核前检查 OPEN。到达轮数上限或对方无法继续时，转 ESCALATED 并留一项待决策。升级不算采纳，待决期间项目不能完成 |
| 采纳与复用 | 纯文字答复用简短说明。引用附件时给出 `adoption={"message_id":"…","artifact_id":"…"}`。明确弃用附件可给出 `adoption={"decline_attachments":"理由"}` | 仅发起责任可结案。核对议题、接收任务、已读记录与本次尝试的取件凭据。接管后保留原已读人并重新取件。历史文字结案可原样重放，不补造附件采纳证据 |
| 审核后交接 | 仅提供该任务获准使用的原件和来源 | 宿主来源需核对项目、任务、执行者、独立审核、证据归属、文件位置及实际字节。新审核另存版本和证据摘要。历史回执缺少摘要时不能证明历史正文从未改变 |
| 修订已审原件 | 保持文件名，在 submit 头的独立字段 `supersedes` 填入原件的 `artifact_id` | 仅在证据文字中写旧编号会产生独立新文件。审核时核对版本、父文件与实际内容。修订关系不从正文推断 |

即使语法和交接链均有效，业务结论仍须独立核验。对账类任务可要求执行者提交可运行计算逻辑，由审核人用留出样本、边界值和独立真值复算。正式发布另查机主授权。自动结论标记“未经人工抽验”。

默认路径要求机主核验 meter 的 evidence_sha256、single_request 为 true、cash_limit_cny 为 0、max_tokens 为已核定的正数。已有主账和历史账本先预留后对账，默认累计上限 60 次、120000 token，已有更低限额时从严。缺账本、费用或请求上界未经核定时保留原执行器。Kernel 不核验外部票据的真实性。

### 隔离项目的计量与恢复

只有具备数据库权限的受信机主进程能调用下列 Python 入口。仓库没有为模型或网页开放这些权限。使用隔离库前要有单独的付费授权、旧台账摘要及占用清单，实际出口须能强制每次预留最多发送一个请求。

1. [meter.open_window](../services/control_plane/meter.py) 绑定项目、路由、有效期、总请求数、总令牌数及单次上限。在同一库只能开一次。中转需由外部预付账户强制禁止透支和充值，Anthropic 与 Google 共用一笔额度。OpenAI 直连单列。代码本身无法验证外部钱包或账户余额。
2. 原生任务依次用 [bridge.prepare、finish、apply_reply](../adapters/executors/native/bridge.py)。带付费窗口的证明不能直接传给 execute。受信网关负责外发前精简数据、校验实际模型、限制单次调用，并以原预留号登记回执。无对应网关时拒绝付费执行。DSH 按获准路由接入，兄弟会话并行仍须独立授权。同一预付池不允许同时外发。
3. 收到截断或被拒的回复时，核对预留号、模型、响应摘要和实测用量后再用 record_partial 登记。收到回复与取得账单分开记录。成本仍为 PENDING 时保留窗口账本，待机主凭账单对账。断连先按原调用号重放结果，禁止以重开窗口清空历史。
4. 换模前先等在途调用结束。原生作业清退状态为 UNAVAILABLE 时，即使已核销费用，仍拒绝换模、同一资金来源的新预留和要求串行的 DSH 派工。机主用 replace_model 在同一供应商内替换一个已准型号，变更证据绑定上一次授权。新证明沿用原窗口、期限、历史和上限。旧证明失效，DSH 的关联许可需要重新核准。原生任务在新执行尝试中登记新型号。收尾时用 close_window 关闭，并撤销不再使用的 DSH 路由。关闭后仍可凭票据核账。
5. 受管 DSH 取消后，只有在核对本机 Windows 作业、子进程、目录清退、会话归属和所有调用对账后，机主才可使用 [routing.recover_managed](../services/control_plane/routing.py) 绑定一次接管。此接口信任机主观察，无法证明厂商系统已停止执行。

#### 责任节点与外部账本

- 责任节点汇总受管 DSH、原生运行及本版新增的 DeerFlow Broker 请求预留。切换入口或新建执行尝试不重置该节点的额度。对有上限的节点，首次发送授权要能容纳整笔预留。相同请求的二次授权和投递重放不新增次数。既有 Broker 文件账和操作窗口各自保留，独立检查资金来源。无供应商调用的本地图运行不预留推理费用。
- 配套 Broker 对新请求先用 `phase=send, preflight=true` 预检。`CHECKED` 只说明当时满足条件，不绑定报告轮次、扣减节点额度或授权发送。外层文件账预留后，在实际发送前再次核验，只有 `ALLOW` 可发送。机主须保证 Broker 和 Kernel 版本配套，可信 Broker 负责核验原文件账。外账明确拒绝或原账仍为 `RESERVED` 且绑定一致时，可按原请求号继续。若 Kernel 已绑定而原预留丢失，或已开始发送却没有可核对的回执，保留占用并禁止自动重发。不要把独立恢复的过期账本当作当前发送状态。
- 文本推理和报告首轮按已重建请求计上界。后续报告由宿主保管历史，Kernel 按请求字节和消息数上界预留。持有原始主账和历史账的本地机主可在外层账本完成核销后调用 `meter.reconcile_deerflow(db, attempt_id, request_id)`，按同一尝试及请求的已结回执更新节点占用。先读账再进入 Kernel 事务。不凭交付成功推断费用。缺回执仍占预留。升级前无节点预留的历史请求需单独核对。
- 关闭窗口或撤销路由后，新调用和新提交失效。仍持有原身份与有效栅栏的受信 DSH 适配器可为原窗口的在途预留补记用量，不恢复交付权。已取消的尝试由机主另行对账。用量未知时保留同一资金通道的占用。原提交精确重放返回冻结回执，事后核账不改写原交付。

退修时可以在新工单的 prepare 调用中显式指定 repair_id。限同任务、同宿主类型、上一轮被独立退回且有证据覆盖的项目内产物。未通过的草稿仍禁止跨任务交接。补丁须绑定原文件名和 SHA-256，按原稿行号处理闭区间替换，范围不能重叠。原件保持不变，只有新版本通过独立审核才可复用。

复用 `ceo_agent_host` 的宿主动作。用 peers 按责任查找任务，通过 send 发送定向议题，收到 inbox 后以 ack 确认，consume 按已批准的 artifact_id 取件。发起方在 resolve 记录采用位置。议题达到上限时升级到机主。版本更替在新提交上引用 supersedes，必须通过同一项目的授权交接。消费者首次取件后锁定该逻辑产物的版本。独立审核者必须覆盖所有证据，退修保留旧稿、审核记录和新旧 Attempt 关系。真实澄清统计只计实际业务问题，行政调度另计。

接口依据包括 [Codex 非交互执行](https://developers.openai.com/codex/noninteractive/)、[Claude Code 程序化运行](https://code.claude.com/docs/en/headless)、[Antigravity 会话](https://antigravity.google/docs/sdk/sessions/)和[模型配置](https://antigravity.google/docs/sdk/models/)。厂商程序版本、工具策略及调用限制均须在现场核对。
