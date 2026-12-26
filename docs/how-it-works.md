# CEO Agent Kernel 如何组织协作

[首页](../README.md) · [用户指南](v2-guide.md) · [能力矩阵](v2-capability-matrix.md)

一个人可以同时给几个 Agent 派活。真正难核对的是，写简报的人拿到了哪个版本的风险清单，评审者读到了哪一版原件，返工后旧的通过记录还算不算数。Kernel 把这些关系留在工作单、交付物和评审记录里。

## 一条任务的路径

```mermaid
flowchart TD
  U["用户给出目标、约束和验收条件"] --> C["秘书与协调者"]
  C --> P["Kernel 校验角色、依赖和授权范围"]
  P --> A["研究目标与约束"]
  P --> B["研究方案与风险"]
  A --> RA["独立评审通过，任务 DONE"]
  B --> RB["独立评审通过，任务 DONE"]
  RA --> S["领取上游产物的固定版本"]
  RB --> S
  S --> W["综合简报并提交产物与证据"]
  W --> R{"独立评审原件"}
  R -->|需要返工| N["保留旧记录，发起新一轮执行"]
  N --> S
  R -->|通过| D["Kernel 接受评审"]
  D --> O["用户决定是否验收与上线"]
```

图示借用了首页的简报任务来讲解 V2 的协作规则。首页用的是本地模拟执行器，只演示到绑定证据。要验证原生宿主派发和独立评审，需要另外准备对应环境。

## 如何读一份回执

| 看哪个对象 | 能回答什么 | 需要警惕什么 |
| --- | --- | --- |
| 工作单 WorkOrder | 谁能领取、能用哪些输入、允许哪些操作 | 到期的租约和被替换的执行者不能用旧身份继续提交 |
| 执行记录 Attempt | 本次尝试用了哪个工作单、交了什么 | 新一轮尝试保留旧记录，不能把不同轮次拼成一次成功 |
| 产物 Artifact 和证据 Evidence | 能否按来源和 SHA-256 复核原件 | 摘要一致只能说明内容匹配，质量仍需审阅 |
| 评审 Review | 谁读过交付、发现什么、是否可接受 | 同一 Agent 或同一会话只能自评，不能代替独立评审 |

[V2 协议](v2-contracts.md)区分 `SUBMITTED` 和 `DONE`。前者是执行记录的状态，表示已提交。此时任务仍为 `UNVERIFIED`。后者是任务的状态，表示 Kernel 已接受独立评审。用户签收、发布和生产授权分别处理。[回执指南](round-receipts.md)说明如何在简报页回查本轮记录。

## 怎样检查异常

- **执行者掉线**　查看当前工作单和租约，再决定是否重试。旧提交被拒绝和宿主进程确实停止是两项检查。[派发与重试测试](../tests/v2_kernel/test_host_native_dispatch.py)
- **两名研究者结论冲突**　把差异保留在简报里，列出需要用户决定的事项。独立评审者需要核对上游原件与本轮证据。
- **宿主用量缺失**　保留 `UNAVAILABLE` 或空值。原生工具可能绕过 Kernel。真实可观测范围见[能力矩阵](v2-capability-matrix.md)。
- **出现重复请求**　回读事件和原回执，核对上次有没有产生效果。对外发送结果未知时，不自动重发。[运行维护](v2-operations.md)

## 从哪里读代码

| 目录 | 具体内容 |
| --- | --- |
| [services/control_plane](../services/control_plane) · [services/coordinator](../services/coordinator) | 工程、工作单、事件、协调、授权与租约 |
| [packages/contracts](../packages/contracts) | 领域对象和协议 |
| [adapters/executors](../adapters/executors) | 模拟执行器、受控执行与外部适配器 |
| [plugins](../plugins) · [dsh-plugin](../dsh-plugin) · [plugin-sources](../plugin-sources) | 宿主插件、集成与测试 |
| [apps/web](../apps/web) | 本地控制台与工作台 |
| [evaluation](../evaluation) · [tests](../tests) | 验收协议、合成故障与自动回归 |
| [deploy](../deploy) · [scripts](../scripts) | 运行环境、发布构建和运维工具 |

## 后续验收

先复跑[公开开发协议](../evaluation/kernel_acceptance/README.md)，再记录选定宿主和版本的真实派发、回收、计量与恢复。真实项目需要单独的原件审阅、独立留出任务和用户验收。公开仓库只保留合成材料，原始证据由机主保存。

[贡献与复现](../CONTRIBUTING.md) · [许可与第三方说明](../THIRD_PARTY_NOTICES.md)
