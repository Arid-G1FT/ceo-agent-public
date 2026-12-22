# CEO Agent Kernel · Codex 本地插件

把 CEO Agent Kernel 与持久 Personal Agent 接入 Codex。V2 通过本地 stdio MCP 提供旧十四项工具、coordinator/host 两项入口和五项工作台工具，并附带原生执行工作流 Skill。

## V2 当前流程

`ceo_agent_open_dashboard` 接收项目 UUID，返回 120 秒内有效的云工作台链接。机主在浏览器认证。`ceo_agent_subscribe_events` 可用 `next_cursor` 接着读本机项目事件。`ceo_agent_get_handoff`、`ceo_agent_pause_project`、`ceo_agent_resume_project` 也默认使用本机 Kernel，结果标明 `authority` 和 `location`。为云端项目选择 `target: cloud`。第一次读取时点击返回的原工作台链接，核对项目、动作、宿主和 8 位核对码，再确认最长 15 分钟的项目读取授权。暂停和恢复每次均由机主分别确认。随后用同一工具、项目、游标和 `request_id` 获取结果。只有 `OK` 表示结果可用。

先用coordinator映射真实宿主会话并恢复chief-of-staff上下文；简单请求直接回复，复杂目标进入Kernel责任计划。当前Codex模型/原生Agent分别claim、实际完成业务并submit；独立Reviewer读取真实Artifact/Evidence后review。不得把Fake、独立Kimi或同会话自评当作V2宿主验收。逐Attempt用量不可得UNAVAILABLE，权限PARTIAL/NATIVE_UNGOVERNED。

本机Codex R01持久偏好、R02单任务、R03真实责任团队及独立Join评审、R06迟到写拒绝、R08Routine汇报均有真实证据，见`../../docs/v2-verification.md`。当前16工具已加载；stdio7项测试通过，`../../evidence/v2/kernel/wp04-v2-stdio-serial.txt`。真实团队业务不代表完整L2；所有结论未经人工抽验。安装、升级和回滚见`../../docs/v2-operations.md`。

## V1历史兼容说明

> 下文十四工具、默认Fake与旧验收数量仅为V1历史兼容路径，不是V2默认操作。历史证据：`../../evidence/2026-11-17-codex-real-host-acceptance.json`。

## 能力边界

- 项目创建、最小／复杂计划、任务与 READY 调度。
- 单个任务执行、Attempt 查询、Artifact 列表、Evidence 附加和 Review 收口。
- 默认 `Fake`，不消耗真实模型额度；只有用户明确要求时才允许 `kimi` 执行或独立评审。
- Decision 只读，不代替用户批准；反馈保持 OPEN 并脱敏。
- 仅允许 `127.0.0.1`／`localhost`／`::1` HTTP API，不开放公网或局域网。
- `AI_REVIEWED` 与自动结论均保留“未经人工抽验”。

## 目录

```text
ceo-agent-v1/
├── .agents/plugins/marketplace.json   # 本地市场
└── plugins/ceo-agent/
    ├── plugin.json                    # 便携 Agent Plugins 清单
    ├── mcp.json                       # 便携 stdio MCP 配置
    ├── .codex-plugin/plugin.json      # Codex 兼容清单
    ├── .mcp.json                      # Codex 兼容 MCP 配置
    ├── project.json                   # 相对插件目录的工程根路径
    ├── server/                        # MCP 与 Python helper 适配
    ├── skills/ceo-agent/SKILL.md      # Codex 工作流
    └── test/                          # 清单、MCP、取消与路径测试
```

从源码树运行时，插件根据自身位置定位工程根。安装到宿主目录或其他仓外位置时，在启动 Codex 前设置 `CEO_AGENT_HOME` 指向完整工程根。可用 `CEO_AGENT_PYTHON` 指定 Python 解释器。

## 在 Codex 安装

### Codex CLI

在源码仓根目录安装锁定的 Node 依赖，再登记本地插件市场。

```bash
npm --prefix plugins/ceo-agent ci
codex plugin marketplace add .
codex plugin add ceo-agent@ceo-agent-local
codex plugin list
codex mcp list
```

期望看到 `ceo-agent@ceo-agent-local` 为 `installed, enabled`，MCP `ceo-agent` 为 `enabled`。本地 MCP 的 Auth 显示 `Unsupported` 不影响无账号的回环服务。

### Codex 桌面端

打开本工程，在插件目录选择 **CEO Agent 本地插件**，安装并启用 **CEO Agent Kernel**。桌面端是否可用仍以实际安装结果为准；隔离 CLI 通过不代替桌面 UI 验收。

## 启动与使用

先在工程根目录启动既有服务：

```bash
npm run dev
```

随后在 Codex 中用自然语言提出请求，例如：

- “用 CEO Agent 查看当前项目和 Provider 状态。”
- “把这个目标创建成项目，只生成最小计划，不要执行。”
- “用 Fake 执行当前 READY 任务，附证据后由你评审并检查项目是否收口。”
- “读取这个 Attempt 的证据和最终评审，不要把 AI 评审当成人工通过。”

插件不会自动启动服务，不会自行批准 Decision，也不会默认调用真实 Kimi。

## 验证

```bash
cd plugins/ceo-agent
npm ci
npm test
```

当前自动验收：

- `npm test` 5 项：Windows 逻辑路径启动、调用中断、便携与兼容清单、本地市场合同、真实 MCP stdio 十四工具管线。
- 十四工具管线覆盖中文、列表对象包装、默认 Fake、Evidence／Review 和脱敏反馈。
- 独立真实后端验收：Fake 项目 Task DONE、Project COMPLETED，真实请求和 Token 不变。

关键证据：

- `../../evidence/2026-11-17-codex-plugin-green.txt`
- `../../evidence/2026-11-17-codex-live-acceptance.json`
- `../../evidence/2026-11-17-codex-official-schema-validation.json`
- `../../evidence/2026-11-17-codex-plugin-install.txt`
- `../../evidence/2026-11-17-codex-installed-mcp-list.txt`
- `../../evidence/2026-11-17-codex-installed-mcp-tools.txt`
- `../../evidence/2026-11-17-codex-prompt-input.json`
- `../../evidence/2026-11-17-codex-logical-entrypoint-red.txt`

共享改动只有 DSH Python helper 的反馈来源可通过 `CEO_AGENT_PLUGIN_SOURCE` 标记；默认仍为 `dsh-plugin`。共享后端／助手回归 114 项和 DSH 原生 13 项均通过。

## 本地更新

修改源目录后，在隔离或目标 Codex 环境重新添加同一插件，使缓存副本刷新。不要直接编辑 Codex 缓存中的安装副本。

```bash
codex plugin remove ceo-agent@ceo-agent-local
codex plugin add ceo-agent@ceo-agent-local
```

这只是本地桌面插件，不包含公开发布、云部署、生产变更或对外通知授权。
