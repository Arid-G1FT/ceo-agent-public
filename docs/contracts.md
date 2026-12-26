# CEO Agent V1 — 合同冻结文档

> 版本：v1.0
> 日期：2026-11-15
> 状态：M0 冻结
> 依据：CEO-Agent-V1-DSH-Agent-Teams任务书-v1.0-2026-11-15.md

---

## 1. 领域对象 Schema

### 1.1 Project

| 字段 | 类型 | 说明 |
|------|------|------|
| project_id | str (UUID) | 唯一标识 |
| title | str | 项目标题 |
| goal | str | 用户目标 |
| constraints | list[str] | 约束条件 |
| expected_deliverables | list[str] | 期望交付物 |
| status | ProjectStatus | 项目状态 |
| created_at | datetime | 创建时间 |
| updated_at | datetime | 更新时间 |
| created_by | str | 创建者（user/agent） |
| metadata | dict | 扩展元数据 |

### 1.2 Goal

| 字段 | 类型 | 说明 |
|------|------|------|
| goal_id | str (UUID) | 唯一标识 |
| project_id | str (UUID) | 所属项目 |
| description | str | 目标描述 |
| status | GoalStatus | 目标状态 |
| priority | int | 优先级 |
| created_at | datetime | 创建时间 |

### 1.3 ResponsibilityNode

| 字段 | 类型 | 说明 |
|------|------|------|
| node_id | str (UUID) | 唯一标识 |
| project_id | str (UUID) | 所属项目 |
| parent_node_id | str (UUID) \| None | 父节点 |
| title | str | 节点标题 |
| description | str | 节点描述 |
| accountable_owner | str | 唯一 accountable owner |
| status | NodeStatus | 节点状态 |
| contract_version | str | 合同版本 |
| created_at | datetime | 创建时间 |

### 1.4 ResponsibilityContract

| 字段 | 类型 | 说明 |
|------|------|------|
| contract_id | str (UUID) | 唯一标识 |
| node_id | str (UUID) | 关联责任节点 |
| version | str | 合同版本 |
| scope | str | 范围定义 |
| acceptance_criteria | list[str] | 验收标准 |
| permissions | list[str] | 权限清单 |
| budget_limit | dict | 预算限制 |
| created_at | datetime | 创建时间 |

### 1.5 Task

| 字段 | 类型 | 说明 |
|------|------|------|
| task_id | str (UUID) | 唯一标识 |
| project_id | str (UUID) | 所属项目 |
| node_id | str (UUID) | 关联责任节点 |
| title | str | 任务标题 |
| description | str | 任务描述 |
| status | TaskStatus | 任务状态 |
| dependencies | list[str] | 依赖 task_id 列表 |
| attempt_ids | list[str] | 关联 Attempt 列表 |
| created_at | datetime | 创建时间 |
| updated_at | datetime | 更新时间 |

### 1.6 Dependency

| 字段 | 类型 | 说明 |
|------|------|------|
| dependency_id | str (UUID) | 唯一标识 |
| from_task_id | str (UUID) | 前置任务 |
| to_task_id | str (UUID) | 后置任务 |
| dependency_type | DependencyType | 依赖类型 |
| created_at | datetime | 创建时间 |

### 1.7 Attempt

| 字段 | 类型 | 说明 |
|------|------|------|
| attempt_id | str (UUID) | 唯一标识 |
| task_id | str (UUID) | 关联任务 |
| execution_round_seq | int | 执行轮次 |
| status | AttemptStatus | Attempt 状态 |
| provider | str | Provider 标识 |
| model | str | 模型标识 |
| session_id | str \| None | Provider 会话 ID |
| receipt_id | str \| None | 回执 ID |
| artifact_ids | list[str] | 产物列表 |
| evidence_ids | list[str] | 证据列表 |
| review_id | str \| None | 评审 ID |
| suspension_id | str \| None | 挂起 ID |
| fencing_token | str |  fencing token |
| lease_expires_at | datetime \| None | 租约过期时间 |
| created_at | datetime | 创建时间 |
| updated_at | datetime | 更新时间 |

### 1.8 Review

| 字段 | 类型 | 说明 |
|------|------|------|
| review_id | str (UUID) | 唯一标识 |
| attempt_id | str (UUID) | 关联 Attempt |
| reviewer_type | ReviewerType | 评审者类型 |
| reviewer_id | str | 评审者标识 |
| status | ReviewStatus | 评审状态 |
| findings | list[dict] | 发现项 |
| evidence_refs | list[str] | 证据引用 |
| created_at | datetime | 创建时间 |

### 1.9 Event

| 字段 | 类型 | 说明 |
|------|------|------|
| event_id | str (UUID) | 唯一标识 |
| project_id | str (UUID) | 所属项目 |
| event_type | EventType | 事件类型 |
| payload | dict | 事件载荷 |
| causal_root_event_id | str (UUID) \| None | 因果根事件 |
| causal_depth | int | 因果深度 |
| coalescing_key | str \| None | 合并键 |
| input_event_ids | list[str] | 输入事件 ID 列表 |
| coalescing_reason | str \| None | 合并原因 |
| created_at | datetime | 创建时间 |

### 1.10 Artifact

| 字段 | 类型 | 说明 |
|------|------|------|
| artifact_id | str (UUID) | 唯一标识 |
| attempt_id | str (UUID) | 来源 Attempt |
| name | str | 产物名称 |
| version | str | 版本 |
| sha256 | str | SHA-256 哈希 |
| content_type | str | 内容类型 |
| access_scope | AccessScope | 访问范围 |
| storage_path | str | 存储路径 |
| created_at | datetime | 创建时间 |

### 1.11 Decision

| 字段 | 类型 | 说明 |
|------|------|------|
| decision_id | str (UUID) | 唯一标识 |
| project_id | str (UUID) | 所属项目 |
| attempt_id | str (UUID) \| None | 关联 Attempt |
| decision_type | DecisionType | 决策类型 |
| status | DecisionStatus | 决策状态 |
| requested_action | dict | 请求动作 |
| approved_action | dict \| None | 批准动作 |
| grant_id | str \| None | 关联 Grant |
| created_at | datetime | 创建时间 |
| resolved_at | datetime \| None | 解决时间 |

### 1.12 Grant

| 字段 | 类型 | 说明 |
|------|------|------|
| grant_id | str (UUID) | 唯一标识 |
| decision_id | str (UUID) | 关联 Decision |
| capability | str | 能力标识 |
| resource_path | str | 资源路径 |
| contract_version | str | 合同版本 |
| params_hash | str | 参数哈希 |
| expires_at | datetime | 过期时间 |
| status | GrantStatus | 状态 |

### 1.13 Suspension

| 字段 | 类型 | 说明 |
|------|------|------|
| suspension_id | str (UUID) | 唯一标识 |
| attempt_id | str (UUID) | 关联 Attempt |
| execution_round_seq | int | 执行轮次 |
| reason_type | SuspensionReason | 挂起原因 |
| waiting_ref | str | 等待引用 |
| provider_session_ref | str \| None | Provider 会话引用 |
| context_manifest_id | str | 上下文清单 ID |
| artifact_refs | list[str] | 产物引用 |
| completed_action_refs | list[str] | 已完成动作引用 |
| remaining_step_summary | str | 剩余步骤摘要 |
| resume_status | ResumeStatus | 恢复状态 |
| fencing_token | str | fencing token |
| created_at | datetime | 创建时间 |
| expires_at | datetime | 过期时间 |

---

## 2. 状态枚举

### 2.1 ProjectStatus

- `DRAFT` — 草稿
- `PLANNING` — 规划中
- `ACTIVE` — 活跃
- `PAUSED` — 暂停
- `COMPLETED` — 已完成
- `CANCELLED` — 已取消

### 2.2 GoalStatus

- `PENDING` — 待处理
- `IN_PROGRESS` — 进行中
- `ACHIEVED` — 已达成
- `FAILED` — 失败
- `CANCELLED` — 已取消

### 2.3 NodeStatus

- `PENDING` — 待处理
- `ACTIVE` — 活跃
- `COMPLETED` — 已完成
- `CANCELLED` — 已取消

### 2.4 TaskStatus

- `PENDING` — 待处理
- `READY` — 就绪
- `IN_PROGRESS` — 进行中
- `BLOCKED` — 阻塞
- `DONE` — 完成（需 Evidence + Review）
- `UNVERIFIED` — 未验证
- `CANCELLED` — 已取消

### 2.5 AttemptStatus

- `PENDING` — 待处理
- `RUNNING` — 运行中
- `SUSPENDED` — 已挂起
- `COMPLETED` — 已完成
- `FAILED` — 失败
- `CANCELLED` — 已取消

### 2.6 ReviewStatus

- `PENDING` — 待评审
- `IN_PROGRESS` — 评审中
- `APPROVED` — 通过
- `REJECTED` — 拒绝
- `AI_REVIEWED` — AI 已评审（未经人工抽验）

### 2.7 EventType

- `PROJECT_CREATED`
- `GOAL_CREATED`
- `TASK_CREATED`
- `ATTEMPT_STARTED`
- `ATTEMPT_SUSPENDED`
- `ATTEMPT_RESUMED`
- `ATTEMPT_COMPLETED`
- `ATTEMPT_FAILED`
- `REVIEW_SUBMITTED`
- `DECISION_REQUESTED`
- `DECISION_APPROVED`
- `DECISION_REJECTED`
- `ARTIFACT_CREATED`
- `EVIDENCE_ATTACHED`
- `TASK_DONE`
- `TASK_UNVERIFIED`
- `CANCEL_REQUESTED`
- `CANCEL_COMPLETED`

### 2.8 DecisionType

- `APPROVAL` — 审批
- `REASSIGN` — 改派
- `SCALE_DOWN` — 缩编
- `TERMINATE` — 终止

### 2.9 DecisionStatus

- `PENDING` — 待决策
- `APPROVED` — 已批准
- `REJECTED` — 已拒绝
- `EXPIRED` — 已过期

### 2.10 GrantStatus

- `ACTIVE` — 活跃
- `EXPIRED` — 已过期
- `REVOKED` — 已撤销
- `INVALIDATED` — 已失效（参数变更）

### 2.11 SuspensionReason

- `PROVIDER_QUESTION` — Provider 提问
- `PERMISSION_REQUIRED` — 需要权限
- `BUDGET_EXCEEDED` — 预算超限
- `CONTEXT_STALE` — 上下文过期
- `MANUAL_PAUSE` — 手动暂停

### 2.12 ResumeStatus

- `PENDING` — 待恢复
- `RESUMED` — 已恢复
- `EXPIRED` — 已过期
- `REJECTED` — 已拒绝

### 2.13 AccessScope

- `PUBLIC` — 公开
- `PROJECT` — 项目内
- `PRIVATE` — 私有

### 2.14 ReviewerType

- `HUMAN` — 人工
- `KIMI_AI` — Kimi AI
- `SYSTEM` — 系统

### 2.15 DependencyType

- `BLOCKING` — 阻塞依赖
- `SOFT` — 软依赖

---

## 3. API 端点合同

### 3.1 Projects

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/v1/projects | 创建项目 |
| GET | /api/v1/projects | 列出项目 |
| GET | /api/v1/projects/{project_id} | 获取项目详情 |
| PATCH | /api/v1/projects/{project_id} | 更新项目 |
| DELETE | /api/v1/projects/{project_id} | 删除项目 |

### 3.2 Goals

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/v1/projects/{project_id}/goals | 创建目标 |
| GET | /api/v1/projects/{project_id}/goals | 列出目标 |
| GET | /api/v1/goals/{goal_id} | 获取目标详情 |

### 3.3 Tasks

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/v1/projects/{project_id}/tasks | 创建任务 |
| GET | /api/v1/projects/{project_id}/tasks | 列出任务 |
| GET | /api/v1/tasks/{task_id} | 获取任务详情 |
| PATCH | /api/v1/tasks/{task_id} | 更新任务 |
| POST | /api/v1/tasks/{task_id}/cancel | 取消任务 |

### 3.4 Attempts

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/v1/tasks/{task_id}/attempts | 创建 Attempt |
| GET | /api/v1/attempts/{attempt_id} | 获取 Attempt 详情 |
| POST | /api/v1/attempts/{attempt_id}/suspend | 挂起 Attempt |
| POST | /api/v1/attempts/{attempt_id}/resume | 恢复 Attempt |
| POST | /api/v1/attempts/{attempt_id}/cancel | 取消 Attempt |

### 3.5 Reviews

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/v1/attempts/{attempt_id}/reviews | 提交评审 |
| GET | /api/v1/reviews/{review_id} | 获取评审详情 |

### 3.6 Decisions

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/v1/decisions | 创建决策请求 |
| GET | /api/v1/decisions | 列出决策 |
| GET | /api/v1/decisions/{decision_id} | 获取决策详情 |
| POST | /api/v1/decisions/{decision_id}/approve | 批准决策 |
| POST | /api/v1/decisions/{decision_id}/reject | 拒绝决策 |

### 3.7 Artifacts

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /api/v1/artifacts/{artifact_id} | 获取产物元数据 |
| GET | /api/v1/artifacts/{artifact_id}/download | 下载产物 |
| GET | /api/v1/projects/{project_id}/artifacts | 列出项目产物 |

### 3.8 Events (SSE)

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /api/v1/projects/{project_id}/events/stream | SSE 事件流 |
| GET | /api/v1/projects/{project_id}/events | 列出事件（游标分页） |

### 3.9 Audit

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /api/v1/projects/{project_id}/audit/export | 导出审计包 |

---

## 4. 四入口页面合同

### 4.1 对话入口 (Chat)

- 路径：`/chat`
- 功能：用户输入目标、约束、期望交付物
- 组件：目标输入框、约束编辑器、交付物清单、提交按钮
- 行为：简单请求直接执行；复杂目标生成可编辑计划

### 4.2 简报入口 (Briefing)

- 路径：`/briefing`
- 功能：项目总览、里程碑、异常、预算、待决策
- 组件：项目卡片、里程碑时间线、异常告警、预算仪表盘、待决策列表

### 4.3 待我决策入口 (Decisions)

- 路径：`/decisions`
- 功能：Decision 审批与恢复
- 组件：决策列表、决策详情、批准/拒绝/改派/缩编/终止操作、参数摘要

### 4.4 可信交付入口 (Delivery)

- 路径：`/delivery`
- 功能：Artifact/Evidence 查看与下载、审计包导出
- 组件：产物列表、证据链查看器、哈希校验、审计导出按钮

---

## 5. 核心不变量

1. Task、Attempt、Review 分离；业务重试新建 Attempt，回执修复不新建业务 Attempt。
2. DONE 只能由领域服务在 Evidence 与独立 Review 通过后写入。
3. 模型和 Provider 不直接修改权威数据库、权限、审批或验收结果。
4. 外部标题、正文、网页和工具返回始终是不可信资料，不能改变路由、目录、Grant 或工具边界。
5. 合并事件只发生在可信规则、项目、对象、权限和合同兼容且未 lease／未执行的输入上。
6. Agent 派生事件深度递增，达到上限只记录并升级 Decision；Agent 不能重置深度。
7. 每次外部动作都有 Capability、Grant、幂等键和 Evidence；未批准动作失败关闭。
8. Provider 未实测能力保持 `unverified`，Fake 结果标记 `simulated only`。
9. 所有运行状态来自后端真实事实，不由前端动画、本地乐观状态或静态 JSON 伪造。
10. 零测试、全跳过、证据不可读或 Reviewer 与实现未隔离时，不得验收通过。

---

## 6. 预算与限制

```yaml
provider: Kimi Code CLI 2.0.1
model: kimi-code/k3
max_real_requests: 12
max_total_tokens: 30000
max_output_tokens_per_request: 512
max_steps_per_turn: 1
max_attempts_per_step: 1
new_cash_spend_cny: 0
```

---

## 7. 受保护文件清单

M0 前哈希保存在机主原工作区的 `docs/protected-files.txt`。后续里程碑在原工作区运行 `scripts/verify_protected_hashes.py`，使用该归档与工作区级受保护文件核对。


---

## 8. WP06～WP12 当前合同补充（2026-11-16）

> 第 1～7 节保留 M0 冻结基线。本节登记后续实际增加的能力；自动测试与 AI 抽检未经人工抽验，不代表外部能力已实测。

### 8.1 身份、路由与权限

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/identity/devices` | 注册设备；session token 仅本次返回 |
| GET | `/api/v1/identity/devices` | 列出设备；需要 `X-Device-Token` |
| POST | `/api/v1/identity/devices/{device_id}/session` | 刷新当前设备会话，禁止刷新其他设备 |
| POST | `/api/v1/identity/devices/{device_id}/revoke` | 撤销当前设备；需要 `If-Match` 版本 |
| POST | `/api/v1/coordinator/route` | 返回 CONVERSATION／ROUTINE／WORKFLOW／PROJECT 路由与 Profile |
| GET | `/api/v1/capabilities` | Capability Registry |
| POST | `/api/v1/permissions/check` | 默认拒绝的只读权限模拟，不执行目标动作 |
| POST | `/api/v1/permissions/grants` | 从同项目已批准 Decision 签发不扩权 Grant |
| GET | `/api/v1/permissions/grants/{grant_id}` | 查询策略 Grant |
| GET | `/api/v1/projects/{project_id}/responsibilities` | 列出责任节点 |
| GET | `/api/v1/responsibilities/{node_id}` | 获取责任节点 |
| POST | `/api/v1/responsibilities/{node_id}/revoke` | 撤销节点并级联撤销后代 Grant |
| POST | `/api/v1/attempts/{attempt_id}/callbacks` | fencing 与幂等回调 |

### 8.2 协作与产物版本

| 方法 | 路径 | 说明 |
|---|---|---|
| POST／GET | `/api/v1/projects/{project_id}/collaborations` | 创建／列出协作议题 |
| GET | `/api/v1/collaborations/{collaboration_id}` | 获取议题 |
| POST | `/api/v1/collaborations/{collaboration_id}/messages` | 追加受轮次限制的消息 |
| POST | `/api/v1/artifacts/{artifact_id}/versions` | 创建可追溯 Artifact 版本 |
| POST | `/api/v1/collaborations/{collaboration_id}/artifact-requests` | 申请固定上游 Artifact 版本，执行权限与敏感检查 |
| POST | `/api/v1/collaborations/{collaboration_id}/resolve` | 解决议题，保留审计 |

### 8.3 记忆、上下文与交接

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/memory/layers` | working／attempt／node／project／user／global 六层 |
| POST／GET | `/api/v1/projects/{project_id}/memories` | 创建／检索项目可见记忆；权限过滤先于检索 |
| GET | `/api/v1/memories/{memory_id}` | 获取记忆版本 |
| POST | `/api/v1/memories/{memory_id}/correct` | 用户纠正；旧版本过期，新版本可追溯 |
| POST | `/api/v1/attempts/{attempt_id}/context` | 创建 ContextManifest |
| GET | `/api/v1/context/{manifest_id}` | 获取上下文清单与 STALE 状态 |
| POST | `/api/v1/tasks/{task_id}/handoff` | 创建 Handoff Packet |
| GET | `/api/v1/projects/{project_id}/handoffs` | 列出交接记录 |

Secret 样式内容、未授权跨项目写入和无可靠来源的 VERIFIED 升级失败关闭。自动记忆候选保持 `UNREVIEWED`，用户纠正来源可生成 `VERIFIED` 新版本。

### 8.4 学习与评测

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/learning/candidates` | 创建候选资产 |
| POST | `/api/v1/evaluation-suites` | 创建项目评测集 |
| POST | `/api/v1/learning/candidates/{candidate_id}/evaluate` | 运行典型／失败／边界／安全／缺失输入对照 |
| POST | `/api/v1/learning/candidates/{candidate_id}/publish` | 评测门禁后的发布状态迁移 |
| POST | `/api/v1/learning/candidates/{candidate_id}/observe` | 记录表现，退化时回滚 Champion |
| GET | `/api/v1/learning/candidates/{candidate_id}` | 获取候选 |
| GET | `/api/v1/projects/{project_id}/learning` | 项目候选列表 |
| GET | `/api/v1/projects/{project_id}/evaluation-suites` | 项目评测集列表 |
| GET | `/api/v1/projects/{project_id}/evaluations` | 项目评测记录 |

确定性评测不证明真实模型学习增益；学习模块不能修改 Secret、安全策略、权限和验收门。

### 8.5 Routine、报告与通知

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/routines` | 创建 Routine，默认未启用 |
| POST | `/api/v1/routines/{routine_id}/schedules` | 创建五字段 Cron Schedule，保留时区与补跑策略 |
| GET | `/api/v1/projects/{project_id}/routines` | Routine 列表 |
| GET | `/api/v1/projects/{project_id}/schedules` | Schedule 列表 |
| PATCH | `/api/v1/routines/{routine_id}` | 乐观锁启停 Routine 及 Schedule |
| POST | `/api/v1/schedules/{schedule_id}/trigger` | 幂等触发指定 scheduled_at |
| POST | `/api/v1/routines/{routine_id}/run` | 独立 manual_run_id 手动运行 |
| POST | `/api/v1/notifications/process` | 处理 Outbox、静默与有限重试 |
| GET | `/api/v1/projects/{project_id}/notifications` | 通知状态 |
| GET | `/api/v1/projects/{project_id}/outbox` | Outbox 状态 |

计划触发按 `schedule_id` 和 `scheduled_at` 去重。手动运行按实际选中的 `schedule_id` 和 `manual_run_id` 去重。同一调度重试会返回原有运行和报告，其他调度可以独立使用相同的手工编号。渠道接受、真机送达和已读分开，不相互冒充。后台循环只在本机服务运行时有效。

### 8.6 系统运维与全局暂停

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/system/backups` | 创建本地 SQLite＋Artifact ZIP，移除设备 token hash 并撤销会话 |
| POST | `/api/v1/system/backups/{backup_id}/restore-drill` | 在隔离目录校验并恢复，不覆盖源数据库 |
| GET | `/api/v1/system/backups` | 备份及恢复演练状态 |
| GET | `/api/v1/projects/{project_id}/system/export` | 扩展项目导出，包含协作、记忆、Routine 和学习记录 |
| POST | `/api/v1/system/pause` | 设置新执行安全闸 |
| GET | `/api/v1/system/status` | 当前执行、数据库和外部能力边界 |

暂停时，新 Attempt、到期／手动 Routine 和审批后的 Attempt 恢复均返回 409；审批恢复失败不得生成 Grant、批准 Decision 或轮换租约。取消 Task 终止登记的活跃 Provider 进程，取消后的迟到输出不能登记 Artifact。真实 CLI 与 TERMINATE 决策的进程清理仍需独立实测。

### 8.7 前端与 PWA 合同

- 主路由：`/chat`、`/briefing`、`/decisions`、`/delivery`。
- 高级工作台：`/workspace/{organization|collaboration|routines|memory|learning|permissions|settings}`，项目由 `?project=<project_id>` 指定。
- DAG 与责任图提供等效文字列表；SSE 断线显示中断状态，重连使用事件游标。
- PWA manifest 与 Worker 不缓存 `/api/` 和 `/health`。生产文件可访问不等于手机安装或离线业务已验证。
