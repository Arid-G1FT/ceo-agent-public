# CEO Agent V1 使用与架构指南

> 更新：2026-11-16
> 范围：本地可用候选版
> 结论属性：自动整理；未经人工抽验

## 1. 启动、停止与数据

本机工程已包含 `.venv` 和前端依赖，在工程根目录运行：

```bash
npm run dev
```

- 控制台：`http://127.0.0.1:7100/`
- 后端健康检查：`http://127.0.0.1:8000/health`
- `npm run dev -- --port 7100` 可显式指定端口；host 仅允许 `127.0.0.1` 或 `localhost`。
- 在启动终端按 `Ctrl+C`，脚本会同时停止前后端。不要遗留独立 npm、Node、Vite 或 Uvicorn 进程。

默认数据位于 `data/`。隔离验收或演练时，在启动前设置以下环境变量，避免接触正式本地数据：

```bash
CEO_AGENT_DB=data/isolated.sqlite3 \
CEO_AGENT_ARTIFACTS=data/isolated-artifacts \
CEO_AGENT_BACKUPS=data/isolated-backups \
CEO_AGENT_LEDGER=data/isolated-ledger.json \
CEO_AGENT_NTFY_TOPIC= \
npm run dev
```

`CEO_AGENT_SCHEDULER_INTERVAL` 控制后台到期 Routine 检查间隔，默认 30 秒。`CEO_AGENT_AUTH_REQUIRED=1` 可启用设备 token 鉴权；默认本地模式不启用，不应把服务暴露到共享网络或公网。

## 2. 系统架构

### 2.1 控制面

FastAPI 负责 Project、Goal、ResponsibilityNode／Contract、Task、Attempt、Artifact、Evidence、Review、Decision、Grant、Suspension，以及 Collaboration、Memory、Learning、Routine、Device 和 Backup。SQLite 保存领域对象、版本和事件；Artifact 正文以本地文件保存并记录 SHA-256。

### 2.2 执行与验收

- Fake Provider 生成明确标记的模拟结果，不调用真实模型。
- Kimi Provider 通过受管 CLI 子进程执行本地文本任务，要求 `execution-result/v1` 回执。
- 无效回执最多进行两轮只读修复，不重复业务动作。
- 独立评审使用新的 Kimi session，与执行 session 分离。
- Artifact 通过哈希校验后绑定 Evidence；Review 必须引用同 Attempt 的 Evidence。
- high／critical 发现使任务保持 `UNVERIFIED`；无阻塞发现时才进入 `DONE`。
- 全局安全闸阻止新 Attempt、到期／手动 Routine 和审批后的 Attempt 恢复；暂停不会把既有 Decision 擅自批准。

### 2.3 审批恢复与取消

挂起保存 Attempt、执行轮次、session、fencing token 和待恢复状态。批准时核对请求参数、挂起有效期和 fencing token，生成 Grant，轮换租约并恢复同一 Attempt／session。重复批准和篡改参数返回冲突。

取消 Task 会终止登记的活跃 Provider 进程并取消历史 Attempt；已取消 Attempt 的迟到输出不能保存 Artifact。当前实测使用受控假进程，真实 CLI 和 TERMINATE 决策的进程清理仍需独立实测。

### 2.4 控制台与事件

四个主入口为“对话、简报、待我决策、可信交付”；高级工作台包含“组织、协作、Routine、记忆、学习、权限、设置”。SSE 历史事件与实时增量共用游标；断线时显示提示，缓存数据不冒充实时状态。

## 3. 安全边界

- 业务服务仅绑定 `127.0.0.1`，未完成正式公网业务部署。
- 不读取、打印或复制 OAuth、Token、Cookie 和其他真实会话。
- Provider 诊断只保存脱敏 stdout／stderr；密钥通过子进程环境继承，不进入命令行。
- 历史真实调用执行请求前预留、请求后实际对账；既有上限为 12 请求、30000 Token、新增现金 ¥0，已用完请求额度。
- 支付、签约、公开发布、生产变更、永久删除、真实资金和凭据修改默认禁止。
- Secret 样式内容不能进入 Memory；通知只包含最小披露信息。
- 设备 session token 只在注册／刷新响应显示一次，浏览器仅保存在当前标签页的 `sessionStorage`；数据库保存哈希。
- 本地备份未加密，不包含可复用设备会话，只用于本地隔离恢复。

## 4. 用户操作指南

### 4.1 创建、执行与交付

1. 在“对话”填写目标，可选项目名称、约束和期望交付物。
2. 在“简报”生成最小计划。简单请求路由可不创建项目；复杂 DAG 由后端建立责任节点与依赖。
3. 选择“模拟执行”或“Kimi 真实执行”。Fake 仅用于流程演示；真实按钮受既有预算台账限制。
4. 有效回执使用“校验并附证据”，再发起独立 Kimi 验收。回执无效时最多进行两轮只读修复。
5. 在“可信交付”核对 Attempt 来源、SHA-256、Evidence、Review，下载交付物或审计包。

`AI_REVIEWED` 不等于人工验收，所有自动结论均保留“未经人工抽验”。评审可以拒绝通过；不得覆盖 high／critical 发现。

### 4.2 挂起、审批与暂停

“挂起并请求审批”生成 Decision。在“待我决策”核对 capability、resource_path 和 params 后批准或拒绝。已处理决策只读，重复操作不会再次执行。

在“工作台 → 设置”使用“暂停新执行”可关闭新 Attempt、Routine 和审批恢复入口；确认安全后再恢复。暂停不等于永久删除，也不替代取消活跃进程。

### 4.3 组织、协作和权限

- “组织”展示真实责任节点、上下级关系和局部任务 DAG 等效列表。
- “协作”展示服务端议题、参与者和状态，不生成模拟发言。
- “权限”只模拟检查，不执行动作、不签发 Grant。`ALLOW` 只对当前精确参数有效；路径逃逸、未委派能力和环境／参数不匹配会被拒绝或要求审批。

### 4.4 Routine 与通知

“Routine”可启停已保存的 Schedule 或手动运行。创建 Routine／Schedule 通过后端合同完成：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/routines \
  -H 'Content-Type: application/json' \
  -d '{"project_id":"<项目ID>","owner_node_id":"<责任节点ID>","name":"每日简报"}'

curl -X POST http://127.0.0.1:8000/api/v1/routines/<RoutineID>/schedules \
  -H 'Content-Type: application/json' \
  -d '{"cron":"17 8 * * *","timezone":"Asia/Shanghai","enabled":false,"catch_up_policy":"run_once"}'
```

启用后，本机后台循环执行到期 Schedule，生成唯一 ScheduleRun、报告 Artifact、Notification 和事务 Outbox。重复触发返回既有 Run；静默时段延迟非紧急通知；失败按上限重试并留下可见状态。

定时只在本机服务运行时有效；电脑关机后的云端执行未验证。配置 `CEO_AGENT_NTFY_TOPIC` 后可处理 ntfy Outbox；主题不要写入代码或文档。渠道接受不等于手机送达或已读。

### 4.5 记忆、学习与交接

- “记忆”按项目读取六层 Memory 中可显示的记录。用户纠正生成新版本，旧版本保留并标记过期；Secret、跨项目越权和未核实升级会被拒绝。
- ContextManifest 保存权限过滤后的上下文；目标、合同或关键上游变化会标记 STALE。Handoff 记录合同、状态、产物、失败、评审、剩余预算和权限边界。
- “学习”对 Candidate 运行典型、历史失败、边界、安全和缺失输入五类确定性评测。通过后才允许后续发布状态；退化观察可回滚到 Champion。
- 确定性评测只证明规则行为，不证明真实模型学习增益；候选和评测均未经人工抽验。

### 4.6 设备、备份与导出

在“设置”注册当前浏览器、刷新或撤销当前设备。撤销后当前标签页会话被移除，再使用需重新注册。

“创建本地备份”生成包含 SQLite 与 Artifact 的 ZIP；“隔离恢复演练”只在新目录校验并读取恢复副本，不覆盖源数据库。备份状态只有演练后才变为 `RESTORE_VERIFIED`。

“可信交付”导出项目审计包；`/api/v1/projects/{project_id}/system/export` 还包含 Memory、Collaboration、Routine、Schedule 和学习记录。导出不含 Secret；迁移到生产数据库或云端未验证。

## 5. 故障处理

| 现象 | 处理方式 |
|---|---|
| 回执 INVALID | 查看脱敏诊断，最多两轮只读修复；不要自动重跑业务动作 |
| Attempt 卡住或需停止 | 使用 Task 取消；核对 Attempt 终态、cleanup_status 和 CANCEL_COMPLETED 事件 |
| 审批返回 409 | 检查参数是否变化、是否重复回答、挂起是否过期、fencing 是否过期及系统是否暂停 |
| SSE 断线 | 等待自动重连；不要把中断期间的缓存数据当成实时完成状态 |
| 通知失败 | 查看 Notification／Outbox 状态和重试次数；渠道接受后仍需真机确认送达 |
| 设备 401／403 | 当前会话无效、已撤销或操作了其他设备；重新注册当前浏览器 |
| 备份演练失败 | 不覆盖源数据；检查 ZIP、manifest、文件存在性和 SHA-256 |
| 需要立即停止新工作 | 在“设置”暂停新执行，再单独取消活跃 Task |

## 6. 测试与验收

```bash
.venv/Scripts/python -m pytest -q
cd apps/web
npm test
npm run build
cd ../..
node scripts/verify-ui.mjs
```

浏览器脚本需要前后端已启动，建议使用隔离数据环境。结果写入 `evidence/ui-verification.json`、`evidence/ui/` 和 `evidence/downloads/`。PWA Worker 只在生产构建注册，开发模式不据此宣称安装或离线成功。

## 7. 能力矩阵与限制

| 能力 | 当前状态 | 验证边界 |
|---|---|---|
| 项目、责任树、DAG、Attempt、证据与评审 | 本地可用 | 自动测试与 Fake 闭环 |
| Kimi 真实文本执行、独立 Review、同 session 恢复 | 已联通但未全通过 | 历史真实记录含 INVALID／UNVERIFIED |
| 受管进程取消 | 合同测试通过 | 受控假进程，不冒充真实 CLI 全链实测 |
| 多级权限、改派／缩编／终止 | 领域链通过 | TERMINATE 真实进程清理未单独实测 |
| Routine、报告、Outbox、重试与静默 | 本机可用 | 云端定时和最新真机日报未验证 |
| 协作、六层记忆、交接、学习回滚 | 确定性链路可用 | 真实模型质量与长期增益未验证 |
| 响应式、键盘、SSE 重连、下载与导出 | 浏览器自动通过 | 30 组页面／宽度组合 |
| 设备注册／撤销、本地备份与隔离恢复 | 本地自动通过 | 备份未加密；云 RPO／RTO 未验证 |
| PWA | 文件与构建可用 | 手机安装和离线业务未验证 |
| 正式业务云部署、多用户生产安全 | 未完成 | Railway 仅隔离健康检查 |
| 会话丢失重建、工具调用、子 Agent | 不支持 | 受控 Provider 禁用 |

同名 Artifact 可能对应原始回执、修复回执或恢复后的不同内容；应依据 Attempt、创建时间和 SHA-256 区分，不要只看文件名。完整差距见 `docs/final-requirements-traceability.md`。

## 8. 文件清单

| 路径 | 用途 |
|---|---|
| `services/control_plane/main.py` | 核心 API、执行、评审、审批、暂停与事件 |
| `services/control_plane/foundation.py` | 身份、路由、责任、权限和回调 |
| `services/control_plane/{collaboration,memory,learning,routines,system_ops}.py` | 协作、记忆、学习、定时和系统运维 |
| `services/control_plane/store.py` | SQLite、版本、恢复、事件与审计导出 |
| `packages/contracts/schemas.py` | 领域 Schema 和状态 |
| `adapters/executors/kimi_code/provider.py` | 受管进程、预算、脱敏、回执校验 |
| `adapters/executors/fake/provider.py` | 模拟执行 |
| `apps/web/src/App.tsx` | 四入口与项目交互 |
| `apps/web/src/WorkspacePage.tsx` | 高级工作台 |
| `apps/web/public/` | PWA manifest、Worker 与图标 |
| `scripts/dev.mjs` | 本地前后端启动与停止 |
| `scripts/verify-ui.mjs` | 隔离项目浏览器自动验收 |
| `tests/` | 后端、领域、可靠性与恢复测试 |
| `evidence/` | 原始测试、真实联调、截图、下载和恢复记录 |
