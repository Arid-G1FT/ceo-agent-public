# V2.1 Coordinator / Executor 合同与写权冻结

> WP2-01，2026-11-17。自动合同测试未经人工抽验。Schema 单一来源：`packages/contracts/v2.py`。兼容 V1，新增 API 使用 `/api/v2`。变更必须提交 CR，不得并行静默改合同。

## 数据所有权与迁移

Kernel：Project/Task/Attempt/Review/Grant、宿主能力/WorkOrder/Result、Artifact Writer。Coordinator：chief-of-staff、会话、消息、Profile、用户记忆、触发、项目索引、未决事项。共用 SQLite 模块化单体，使用 Store；新增表与主键见 `services/control_plane/v2_migration.py`。Store 构造执行幂等 CREATE；旧 JSON 记录不变。用户记忆存 `coordinator_memories`，不依赖 project_id。旧 memories 的 user 行保留项目作用域，未经授权不自动变为全局记忆。所有自动结论保留“未经人工抽验”。

迁移前备份：`evidence/v2/kernel/baseline/`。真实数据库只能在双线汇合后由主会话迁移。回滚使用停服后的备份恢复到新文件并切换 CEO_AGENT_DB；不得覆盖/删除原库。设备会话不恢复凭据。Artifact 与台账分别按 manifest SHA-256 校验。

## Coordinator 接口（交给 Personal Agent 写者）

提供 `services/coordinator/api.py:build_router(kernel, model=None)` 返回 APIRouter。`kernel` 为只含 `call(action: str, payload: dict, command_id: str) -> dict` 的显式依赖。model 可选同步 callable，输入消息/必要上下文，返回 ResponseInput 所需 content/proposal；默认 None，必须显示 UNCONFIGURED，不制造回答。主会话负责把 router 与真实 KernelGateway 加入 create_app。Coordinator 不直接写 Kernel 表。

单用户本地身份为 `local-user`，逻辑协调者固定 chief-of-staff；不得接受调用方任意 owner_id 获取他人记忆。宿主 SessionInput 仅作为持久映射，不能被描述为经过密码学认证的身份。

约定路径：

- POST `/api/v2/coordinator/sessions` SessionInput；返回 session_id/coordinator_id。
- POST `/api/v2/coordinator/threads` `{session_id,title}`；GET 同路径 `?session_id=` 返回 `{items}`。
- GET `/api/v2/coordinator/threads/{thread_id}` 返回 Thread 与 `{messages:[...]}`。
- POST `/api/v2/coordinator/messages` MessageInput，保存用户消息；无 Web model 返回明确未配置状态。宿主自己产出内容后调用下一接口。
- POST `/api/v2/coordinator/messages/{message_id}/respond` ResponseInput；六类路由结构化校验，保存回答和路由效果，幂等拒绝同 key 不同内容。
- GET/PATCH `/api/v2/coordinator/profile`，时区默认 Asia/Shanghai，主动模式默认 observe。
- GET/POST `/api/v2/coordinator/memories`；POST `/api/v2/coordinator/memories/{memory_id}/correct`。创建基于 MemoryCandidate + source_refs，纠正带 statement/expected_version/source_refs；不以模型自报当用户纠正。
- GET `/api/v2/coordinator/briefing` 跨项目索引/未决事项/待决策/可信交付/Routine。
- POST `/api/v2/coordinator/triggers` 统一 message/schedule/manual 去重与 Gate；POST `/api/v2/coordinator/watchdog` 只读检查并记录提醒，不改 Attempt 状态。

Coordinator 独立提醒可用 coordinator_schedules，避免创建假项目；调度过程由主会话汇聚，默认无变化不调用模型、不通知。附加端点允许在上述模块内增加，但必须在回执说明，不能改变既有合同。

Kernel call 动作：

| action | payload / 返回 |
|---|---|
| snapshot | `{}` → `{projects,decisions,routines,artifacts,reports,attempts}`，仅当前本地用户范围 |
| project | `{title,goal,constraints?,expected_deliverables?,plan?}`；plan 复用 V1 PlanInput；返回 project_id/status，Kernel 校验后创建 |
| tool_call | `{tool:'status'或'briefing'或'artifacts',project_id?}`，只读白名单 |
| schedule | 已有 project_id 时复用 Routine API；无 project_id 由 Coordinator 处理本地提醒，不自动建项目 |
| decision | `{project_id,reason,requested_action}`，仅创建 PENDING，不批准 |

接口边界拒绝未知动作/参数、Secret、高风险与越权。错误：422 非法 Schema/Secret，404 不存在，403 权限拒绝，409 版本/幂等/状态冲突，503 Provider 未配置。列表使用对象包装。事件使用 EventEnvelope，时间 UTC，保留用户时区。

## 宿主合同

CapabilityDeclaration → TeamManifest → WorkOrder → ExecutionResult → ReviewSubmission。HostIdentity={harness,provider_session_id,agent_id}，字段不硬编码供应商。WorkOrder 含 Attempt、Lease、Fencing、固定上游、责任书、最小上下文、Grant、权限缺口、停止条件。执行状态仅 SUBMITTED/BLOCKED/FAILED/CANCELLED。用量不可得必须 UNAVAILABLE/null；OBSERVED 必须来源。独立 Review 比较宿主会话/Agent 与执行所有者；自评不写 DONE。Artifact/Evidence 由 Kernel 校验并写入，取消或旧租约拒绝迟到结果。

## Mock 与验收

集成补充CR-ROOT-002：新增 host POST `/attempts/{attempt_id}/heartbeat`（identity/lease_id/fencing_token/source_ref/lease_seconds），只有当前同一有效租约所有者可续期并记录观察来源。过期、取消、暂停/撤销上下文均拒绝；不会伪造宿主进程恢复。服务重启保留原WorkOrder，需宿主主动提供观察后才从PENDING变RECONCILED。原生身份仍为本地声明，真实回执另行核对。

CR-ROOT-001：Coordinator router改为请求时初始化，与KernelGateway共享Store原子事务，避免模块import触碰真实库。保留原build_router(kernel,model=None)调用，kernel可省略时使用生产Gateway；默认无Web model。V1 plan提案被严格转换为原生Host plan，复杂目标必须提供实际模型提案；无模型不能伪造复杂计划。Review findings未知/缺失severity拒绝；原生宿主不能自报全KERNEL_GATEWAY覆盖。合同字段不破坏性删除。

`packages/contracts/v2_mock.py` 的 MockKernel / MockCoordinator 仅用于合同测试，不是 Provider。`tests/v2_kernel/test_contracts.py` 红绿记录在 evidence/v2/kernel/wp01-contract-{red,green}.txt。Mock 必须与生产接口采用同一 Schema；不得用 mock 代替真实宿主验收。

## 双线写权

- Coordinator: services/coordinator/, apps/web/src/personal/, tests/v2_personal/.
- 主会话：共享 Schema、Store、Kernel、plugins/、dsh-plugin/、主路由/App.tsx/api.ts/全局样式、依赖、总报告、evidence/v2/kernel/。
- 子 Agent 禁止派生新 Agent；完成回执后停止写入。
- 子 Agent 临时 DB/Artifact/Temp 位于 evidence/v2/personal/，测试端口 8122；主会话 8121；不得访问真实 data/ 数据。
- Windows 当前沙箱初始化 Node/_ssl 失败。运行测试用 require_escalated，TEMP/TMP 使用自己的证据目录；不改系统 DLL、权限或凭据。
- 上条为合同冻结时的历史环境说明。2026-11-18当前会话已为danger-full-access/approval never，不再传sandbox_permissions；Python/Node已实际恢复。
- UI 组件导出 `PersonalAgentPage`，独立 CSS 与类型在 personal/；通过组件内部相对 fetch 请求上述真实 API，不改共享 api.ts、App.tsx、全局样式或依赖。主会话集成路由。375px/键盘/空态/错误态需组件测试。

CR 格式：编号、合同版本、原因、精确共享路径、建议 diff、兼容影响、验证命令。主会话批准并实施后通知同一子 Agent。

## CR-DSH-003：原生身份观测与代提交拒绝

2026-11-18真实DSH验收发现模型只能从list_agents看到lead等短名，把它当provider_session_id会跨会话碰撞。DSH官方已安装包 `@deepseek-ai/dsh-tools/lib/types/contracts.d.ts` 定义ToolRunContext.agent；`@deepseek-ai/dsh-agent/lib/types/types.d.ts` 定义Agent.id为Session-backed identity。

本项目DSH插件新增host action=identity（payload={}），仅读取当前调用者exec.agent.id，返回identity与OBSERVED；独立服务调用缺Agent时返回UNAVAILABLE/null。它不读取会话内容、凭据或其他Agent，也不生成UUID。Worker/Reviewer分别自己取得该回执，再declare/claim/submit/review；插件拒绝有原生Agent上下文时冒用其他identity。Kernel身份仍是本地映射，不能当作跨进程密码学认证。

兼容原14工具及V2传输接口，identity动作只在DSH插件本地处理。红测3失败，修复后原生传输及旧插件回归11通过，见 `wp05-native-identity-{red,green}.txt`。真实刷新与最终业务复验已另存`host-dsh-native-identity-live.json`、`host-dsh-cleaning-final-audit.json`，不把传输测试视为业务证据。

## CR-V3-004：固定Playbook与可移植恢复

2026-11-18，用户授权的V3切片在既有合同上增加 WorkOrder.playbook（默认空对象，兼容旧调用）。只有项目metadata显式选择playbook_asset_key才绑定该owner/project/asset的固定id/version/sha256/steps；Attempt保存同值，ContextManifest不再用浮动champion。旧Attempt不补造版本，标LEGACY_UNPINNED。发布/回滚只修改settings中的当前指针，Playbook、EvaluationSuite、EvaluationRun不可原地改写。共享路径：packages/contracts/v2.py、services/control_plane/{host,memory,learning,store}.py。

学习候选source_refs只接受可读取、同项目、有独立评审的真实Review/Evidence链，至少两个不同Attempt。Suite内容及固定guard cases有哈希，首次评测后不能更换Suite，发布时再次验证来源、候选、Suite及baseline。observe需要真实review_id及该Attempt确实固定的版本；调用者passed布尔不构成回滚依据。单用户本地owner约束不宣称多租户身份认证。

备份新格式ceo-backup/v2，保留v1读取兼容；恢复先验整包及文件哈希、路径、重复entry、数据库schema和核心引用，再在唯一新目录实际恢复Artifact并改副本路径。设备会话撤销；预算台账独立快照，明确非跨文件事务，缺失时BLOCKED_MISSING_LEDGER；恢复默认execution=false，同时阻止旧Outbox发送。来源库/台账不覆盖。local restore通过不等于云端加密异地备份或生产RPO/RTO。

验证命令与原结果见 evidence/v2/kernel/v3-s{1,2,3}-*.txt；这些为机制测试，真实宿主验收单独登记。自动结论未经人工抽验。

## CR-V3-005：Routine事务与未知送达

五字段Cron遵循DOM/DOW及IANA DST物理时刻语义；Schedule+UTC实例去重。skip仅保留当前分钟实例，run_once保留最近一次，replay_all保留从旧到新的获准上限并记录discarded。扫描在写锁外，提交前复查暂停/版本；单Schedule批次共享事务，捕获异常时仅清理本次创建文件，保留已存在的幂等实例与原异常。数据库提交与文件系统不是断电原子事务，不承诺硬杀或清理失败时自动无孤儿。

Outbox在短锁内领取SENDING，锁外发送；结果不明为UNKNOWN，不直接重复发。超时后迟到receipt记审计，不覆盖UNKNOWN；渠道接受不等于手机送达。当前恢复副本execution=false同样阻止旧Outbox。原始红绿与最后310全回归见验证报告；本轮没有对外发送。

### 开工审批报告（kickoff-v2）

V2 Host plan（包括 Coordinator 创建带计划的项目）默认从已校验的计划生成并冻结开工审批报告。
Host plan 响应的 `kickoff_report` 和项目 `metadata.kickoff_report` 给出 `template`、`revision` 和 `url`。
`GET /api/v2/host/projects/{project_id}/kickoff-report` 返回可读 HTML；规划前或未生成过报告的项目返回 404。
主持方应把该版报告交给用户审批后再派发，展示时保留 revision。报告、读取和生成都不会建立批准、Grant 或 Attempt，也不改变现有审批权限机制。

固定五部分：目标与开工审批、团队分工树、任务依赖链与并发、执行/交接/恢复、最终交付与所有者验收。
树只展示实际计划岗位（一级协调、二级工作线或独立评审、三级实际设置的执行岗），不凭空补层。
同批节点是并行候选，不能代替真实依赖、资源及权限条件。报告版本冻结后不随任务状态、评审或项目描述更新。

普通本机 DSH 绑定计划会在任务卡上列出相对读取和写入范围以及联网约定。审批时应在宿主中核对完整工作目录和真实会话，并确认模型用量边界。报告只展示目录名，可展开比对会话与工作区标记。同名目录、不同根会话或不同任务范围都有各自的快照版本。读取旧版报告不会为它推断新的权限。实际派发、文件访问和独立复核仍按当前权限检查。

## Railway 工作台与四项宿主工具

DSH 和 Codex 的 `ceo_agent_open_dashboard` 返回项目工作台的有期入口。以下四个 `ceo_agent_` 工具接受 `target: cloud` 和项目 UUID；默认目标为本机。宿主调用 `POST /dashboard/api/host/request`，提交项目、动作、请求 UUID 和宿主标识。项目持有证明由插件在内存中生成。DSH 使用当前原生 Agent 标识，Codex 使用 MCP 提供的会话标识；若宿主未提供，授权范围为当前 MCP 客户端进程及项目。

| 动作 | 机主授权 | 成功回执的 `result` |
| --- | --- | --- |
| `subscribe_events` | 与交接读取共享同一项目、宿主及持有证明的短时读授权 | `items` 为带游标的事件摘要，另有 `next_cursor` 和 `latest_cursor` |
| `get_handoff` | 同上，最长 15 分钟，随项目工作台会话到期 | `items` 为经字段筛选的项目交接记录 |
| `pause_project` | 在原工作台单独确认本次暂停 | `project_id` 和 `status: PAUSED` |
| `resume_project` | 在原工作台单独确认本次恢复 | `project_id` 和 `status: ACTIVE` |

`AWAITING_OWNER` 附本次请求的 120 秒确认链接。机主在原工作台核对项目、动作及请求编号的前八位。工作台按项目及具名请求验证会话，再经过同源机主鉴权处理确认或拒绝。只有 `OK` 附实际结果。`DENIED` 表示机主拒绝或 Kernel 明确拒绝操作。`EXPIRED_OR_UNKNOWN` 表示请求已失效、绑定不符、记录已丢失或写入结果未能判定。

连接或响应中断时，插件可返回 `OUTCOME_UNKNOWN` 和原请求编号。用原宿主进程、项目、动作、游标及 `request_id` 回查。首次省略游标的请求，回查也省略。服务端对回查只读取原回执；终态不明时先核对项目现状及事件，再由机主决定后续操作。全局执行开关独立于项目暂停和恢复。[访问控制](access-control.md) · [验收记录](verification-cloud.md)

## 本地正式研发席位：声明、预览、准入是三件事

`ceo_agent_host` 的 `engineering-seat-providers` 动作不带参数，Codex 与 DSH 均可读；
HTTP 对应 `GET /api/v2/host/engineering-seat-providers`。这是**本版本适配能力**，
不是在线状态或签发的权限（`session_verified=false`、`write_authority=NONE`）。
`continuation-preview` 可查看同一个项目与原单，不会把原租约交给新宿主。
这些限制针对**本机工作台的正式研发**，不改变一般 V2 工单或 DeerFlow 等其他执行路径。

| 来源 | 当前能核实什么 | 能否直接领取会话中原项目的研发单 |
| --- | --- | --- |
| 注册一个 V2 声明 | 宿主描述的能力、模型与身份字段 | 不能 |
| DSH 插件 | 由工具运行上下文观察本地 Agent ID | 不能，这不是 Kernel 独立核验的私有席位 |
| Dot 协调者 | 能协调自己的子任务，Kernel 无可验证的逐席调用来源 | 不能 |
| 已安装的 Codex 私有适配器 | 在发起项目的私有通道核对根、子席位、模型及账户 | 仍需有效的原项目、批准范围、分工和当前租约；作者不能独审 |

**接其他宿主的扩展点**是服务端的 `native_admission.PrivateSeatVerifier`，由本机启动器选择，
不是插件发个宿主名就能注册。结构核对用于只读核账，实时核对才允许进入既有正式处理流程。
换席仍核对旧租约、工作区、范围和新旧名单，必须重新领取；历史原件、作者、评审与用量仍由原适配器解释。
如接入新的可写宿主，还要提供可信的逐席调用来源、私有请求/回复、隔离控制证据、原始回执与恢复核对，
并通过真实宿主验收。单独的外部代理签名只证明该代理所见；除非核验到宿主本身，不能称为该宿主已认证。
初次名单与同岗替换均使用启动器选定的适配器，并核对原声明与新声明的宿主一致。旧版未标注
来源的正式席位记录仍只按 Codex 回放；后续非 Codex 的来源须进入该次记录的摘要。席位识别
不等于文件、工具和网络隔离，当前正式文件控制只认原有 Codex 控制报告。
