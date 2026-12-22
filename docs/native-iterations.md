# 同号工程迭代

## 前提

此流程在 Windows 本机已完成且未撤销的工程下开启一轮新工作。原项目仍须有可核对的在期授权、原生角色、独立复核、已结算的账本与实际交付清单。旧轮只有已经核验的项目用量口径可以在原期限内延续。新一轮没有实施权。普通小团队仍使用既有流程。

按 [Windows 部署说明](windows-workbench.md) 核对干净的发布提交、前端版本、数据库实例、安装程序和回滚备份。同号升级复用已分阶段导入的正式库，禁止再次执行首装导入。由发起 Codex 对话的桌面入口沿用固定的程序摘要、库和工作目录，额外为 `scripts.local_kernel desktop` 指定 `--supervised`。工作台和插件继续使用同一个仅本机可达的服务。用户只需在工作台审核方案和范围。

## 根协调者与负责人

1. 根对话通过已有的私有输入管道提交 `op=iteration`。参数 `answer` 包含新的 `id`、`scope`、`sources` 和 `branches`。每组只提供 `key`、专业名 `title`、目标和约束 `brief`、允许的人数范围 `minimum` 至 `maximum`。第一组负责人还承担跨组集成报告。不要预置下级工单。引用的历史文件必须逐个来自上一轮独审清单。工作目录 `rounds/<id>` 必须全新。
2. 同轮同参重试返回原登记结果。通过 `binding` 核对发起标识，`next` 获得根协调者应答的票据或驱动下一次真实席位调用。根只向自己的票据提交 `reply`。已指定的所有专业先独立首稿，再匿名质询、由原作者回应并修订。根逐个注明采纳或退回理由，引用定稿编号提交每组一张负责人任务。独立复核检查原件、风险、接口、权限与预算。工作台可对照首稿、修订稿、质询、采纳理由和方案复核。
3. 仅在机主 Windows Hello 通过并复核当前摘要后，激活本轮负责人任务。范围同时列明 Worker 人数、全部历史只读来源、本轮共读产物、各组可写子目录、禁网与工具限制。角色、期限或权限不符时拒绝执行。登录、问答和批准各有独立权限。工作台刚完成的本人核验可供当前项目同窗口沟通使用，最长 30 分钟。重放、普通答复和 Codex 登录均不能签发本人回执。
4. 负责人本人领单开工。其私有提交包含 `action=submit`、`summary` 与 `split`。每项含席号、名称、具体工作、验收、互斥文件和可选前置席号。Kernel 校验拆单原件与作者、独立复核和批准边界，原子生成下级任务。Worker 本人领单并开工后才能操作分给自己的明确文件。每人交付和独审各自留痕。当前轮只有在册已写入且内容匹配的文件可读。新开发不改变原轮。
5. `board` 查看真实状态。私有 `next` 可用 `ticket` 指向一张可执行的本轮工单，让其他组在等待答复或返工期间继续。它不能指定人员或提交替代答案。项目级问题、该单问答、依赖和授权检查仍有效。实际收件人答复，发件人确认闭环。机主可以直接答复新问题，收悉与答复分别记录、同时提交。仅身份无法确认时选择「恢复本人身份」，不产生实施授权。机主可随时选择「结束本窗口沟通」。已登记原生团队的未完工项目必须接通原通道才能写入沟通记录，规划阶段也一样。无控制器时本人核验后可以查阅留档。已完工项目仅能继续处理原有的项目级问答。退回提案不派单，退回已提交的具体工单由独立复核人处理。新一轮尝试必须有真实更改。
6. 各组提交专业验收，集成负责人向根协调者获取本轮真测结果并闭环。集成提交与最终独审都重新核对各 Worker 的实物与原件清单。工单通过与用户对产品的验收分开记录。所有自动结论均未经人工抽验。

## 专业验收发现已签收件需要纠错

本次只支持一个明确的接续位置。旧团队已核对并隔离两笔独审和一笔问答，全部开发单已签收，只有一个专业验收和总集成还没领取。其他专业的已审文字报告指出该组一件文件的问题。目标开发单没有被其他开发单用作依赖。不得有未结算请求、未闭环的新问题或其他在途工作。条件不符时保留现场。

本机启动器可在该次进程的 `CEO_AGENT_CORRECTION` 环境中提供一份 JSON 对象作为待核对提名。只接受以下八个非空字符串，不能保存在全局环境、常驻配置或日志中。提名本身没有执行权限。

| 字段 | 核对来源 |
| --- | --- |
| `project_id`、`approval` | 原项目号和当前实施批准完整摘要 |
| `task`、`path`、`sha256` | 已签收原单号、原写区中的单一完整相对路径及文件摘要 |
| `report`、`review` | 不同专业的报告工单号和该报告独立通过的复核号 |
| `finding` | 包含文件名的报告原文摘录，最多 2000 字符 |

机主在工作台核对工单、文件、版本、新席位和摘要，在本机 Windows Hello 窗口核对报告摘录和独审意见。取消、切换或摘要变化都不生效。接受后原签收仍可查，原件按字节留档。仅同岗新席位可以重领原号、读全本单继承文件并修订指定文件，复交时保留未改件署名。其余开发单保持签收。专业验收和集成等待新件独审通过。再次接续不得借用这份提名。

新版核对页与本人验证窗会列明接收纠错文本的集成工单。只有这张工单的负责人已领单开工、从根协调者取得本轮实测并完成问答闭环后，Kernel 才会直接发送指定文件重审通过的文本。分页和提交均核对当前签名、工单、文件摘要及专业验收，送达记录随报告交给独审。没有文件工具，也不能选择其他文件。历史回执未指定集成工单时不发送。

## 本轮同岗接续

普通接续只核对当次席位。临时选项默认关闭，仅在本次受管启动的 `CEO_AGENT_TEMPORARY_SEATS` 与本机 `fingerprint([项目号, 实例号, 实施批准完整摘要, 纠错工单号])` 一致，且上述原件纠错通过预检时提供。两项环境变量只用于本进程的提名，均不产生权限。禁止放进全局设置、其他项目或下轮启动脚本。没有匹配的纠错、原登录监管进程或有效期就不提供此选项。

机主可以选择「核对纠错并允许本轮同岗自动接续」，另有独立的合并核对摘要。Windows Hello 一次核对当前纠错和临时权限。拒绝、过期、换项目、换提名或核对期间状态变化均不生效。工作台显示有效期和已接续次数。「停用本轮自动接续」由本人核对，保留当前已授予的执行权限，仅禁止后续换席。撤销实施、项目完成或批准到期时自动失效。

仅原私有协调管道可提交 `{"op":"renew_seats","ticket":"当前接续完整摘要"}`，不能指定人选、提交答案或通过网页请求调度。监管进程保留同一内存账户绑定，独立核对原用户与工作区、当前版本、原角色、模型、工具、文件范围和隔离证据。没有原生请求在途或新增用量不明，且问答、租约、提交全部结算后，才可换成同岗席位。未领原单仍须本人领单。已签收单沿用实际作者。新连接未通过核对时不提交换席。

换席返回 `RECONNECTED` 和新摘要。以紧邻的旧摘要重试只返回已有结果，不再开新席位。原通道离线时，符合条件的 `next` 也仅返回接续结果。核对绑定和工单后才能继续，不能无条件重发上次调用。机器接续单独记录 `DELEGATED_SAME_ROLE`、授权依据、前后身份、执行边界和原工单分配。它不会产生新的实施批准或机主签名。

## 重启与退出

只在已批准的迭代、无进行中领取、待审结果、待答问题、冻结或未结算回合时，通过当前私有管道提交 `{"op":"restart"}`。监督进程保留双端口和已验证的临时原生连接，先结束旧服务再启动新服务。新服务重新核对发布版本、数据库、授权、账户、控制证据与原任务，开始监听后才返回前后进程号。用 `probe` 检查两个端口，重连事件流，核对批准摘要、任务编号、尝试和用量未变。已结束的旧租约不可再次写入。

关闭桌面或监督进程、账户变更、提交版本变化或系统关机均会失去在线身份。仅原生通道丢失时，也要先核对上文临时授权的全部条件。无法核对时停止，不使用已保存的席号冒充连接，不自动重发悬而未决的请求，不用旧数据库覆盖新活动。保留版本、工作区和账本以核对实际进展。登录兼容路径和限制见 [Codex 账户说明](codex-account.md)。

## 专业工单自动选择

原桌面协调通道用 `board` 查看本轮的 `dispatch_ticket`，以 `op=next_ready` 和该 `ticket` 只推进一次。调用方不能指定人员、工单或答案。票据绑定已批准范围和当前版本，原请求再次到达时只返回已记账的调用编号与状态。版本过时须重读。原有 `next` 和指定工单的操作保留。

Kernel 按已审拆单和依赖，优先处理问答、独审、已领任务、退改与新单。专业技术问题先交本组负责人。项目级待决策阻塞全局，单张工单等待本人或根协调者时，其他无依赖的工单可以继续。若没有可运行工单，返回等待对象和原因。发问、答复和闭环仍由相应角色完成，调度不代表批准。

### 受管桌面持续调度

仅在当前生效的多专业迭代内，由发起对话的受管桌面通过原私有管道发送一次 `op=run`，`ticket` 取最新的 `board.dispatch_ticket`。工作台读取和打开页面都不会启动调度。Kernel 核对原生团队、机主本轮批准事件、独立方案复核和执行账本。重复启动返回同一调度记录。运行或暂停期间，手动 `next` 和 `next_ready` 都不能插入调用。

- 桌面通道保持连接且两端口服务已通过启动检查时，主对话静默或关闭工作台标签不影响推进。受管线程每次只预留并结算一个原生调用，发起者和被询问者自己答复。组内负责人安排人员、顺序、依赖和返工。跨组冲突及集成需根协调者处理，权限增量仍须机主核对。普通答复不会改变工单权限。
- 机主可在已核验的本项目窗口暂停或恢复已启动的调度，其他窗口需要先恢复本人身份。根协调者可用 `op=pause_run` 或 `op=resume_run`，`ticket` 取 `board.dispatch.control`。只有机主能恢复本人发出的暂停。重复请求不重放，旧控制摘要失效。暂停会阻止后续预留，已在提交中的动作可能先完成，已发生的调用仍对账。撤销实施授权后不可恢复。
- 问答等待期间不循环调用模型。某单连续两次请求被拒，或连续两次返回相同文件操作或续期时，先停该单并保留其他可执行单。检查原因后通过暂停再恢复重新评估。租约过期、用量不明或需要核对的写入不会自动重试。工作台按工单显示等待对象和调度记录，实际进展以执行和独审回执为准。
- 原桌面连接丢失时停止新调用。休眠、断电或服务中断期间没有执行保证，离线页面无法判明具体原因。原通道暂时不可用或调度间隔达到 30 秒时，恢复后先核验授权及账本。仅同构建、原监督进程保有真实连接且满足上文重启条件时，才可从已校验的现场恢复。单独还原数据库不会启动调度。未结算调用保留预留量，先核对再处置。

以上自动检查未经人工抽验。隔离通道测试不能代替本机正式三组实测。

### Bounded native Worker waves (#48)

Only the managed driver with a batch-capable private broker may group orders; a
manual/single step, manager, reviewer, question, baseline copy or non-text/file
local operation remains serial. A wave contains at most three already-approved
Worker orders, with distinct native seats, independent dependencies, and no
overlap of file/ancestor write paths. Planning, review and authority stay with
the original project and participants. No extra Worker is created to fill a wave.

The kernel books every request and reserves its available budget in one short
transaction before contacting the broker. The native calls can overlap; file
operations and database effects are checked and applied individually, with the
original approval, ticket, seat and lease. An unknown result, duplicate native
receipt or uncertain database commit is not a reason to repeat the call.
Historical events are correlated by authorization and unique ticket key; old
serial history retains its original validation. A checkpoint cannot certify
an incomplete wave. Only positively known unsent requests cancel reservations.

The ledger's optional native_turn_timing comes from Codex turn/completed.
It describes provider-reported **turn bounds**, not the instant that GPU
inference began or the duration of internal provider queues. Missing fields
stay missing. A simulated transport, timing overlap alone, claim alone, or
green CI is not production acceptance: retain three distinct native receipts,
independent actual outputs and signed submissions, with verified intervals
for the same genuine task wave. No such production run is performed by tests.
