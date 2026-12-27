# Personal Agent 用户指南

2026-11-18；本地候选版，未经人工抽验。

## 从哪里开始

在已安装CEO Agent插件的Codex或DSH直接说明目标。当前宿主模型承担对话、判断和执行；同一个逻辑`chief-of-staff`保存用户偏好、项目索引和必要上下文。它不等于永远运行的模型，也不把所有聊天都转换成项目。

**开工前先看模型和用量。** 工作台可以在本机运行，模型由当前宿主选择。使用远程模型时，你发来的内容和团队处理任务所需的材料可能会发到模型服务。讨论方案就可能消耗额度，执行和独立复核还会产生各自的用量。工单禁止联网约束的是执行工具，不能据此判断模型离线。遇到未核实的模型或费用，请先查看当前宿主的设置。

本地工作台启动入口为`/workspace/display`（Codex 右侧配对面板可附已核实的项目号）；明确点击对话后进入`/chat`，提供对话历史、新对话、跨项目简报、记忆与偏好及高级项目创建。“连接成功”表示API可用；“Web Provider未配置”表示网页尚不能独立生成模型回复，这两个状态可以同时出现。此时输入消息仍保存，但不会伪造助手回复。Codex/DSH仍可用各自模型正常响应。

可以直接说：

- “记住我希望简报先结论后证据，并说明来源。”
- “查询我刚才的偏好；这次不要创建项目。”
- “将偏好纠正为三条要点，保留旧版本与纠正关系。”
- “汇总所有项目的进展、异常和待我决定的事项。”
- “把这个复杂目标建立为责任计划；由当前宿主团队完成并独立评审。”

记忆分为用户明确陈述和模型推断。用户纠正生成新记录、`corrects_id`指向旧记录，旧记录保留；版本冲突会拒绝写入，不能覆盖。项目记忆不会自动全局化，账号凭据不能保存为偏好。

## 一项复杂任务怎样完成

Kernel校验责任树、任务DAG、权限子集、输入与验收要求。执行者领取带租约、fencing和固定上游Artifact的WorkOrder；模型处理业务后提交结果，Kernel受控写入Artifact及SHA-256，再绑定Evidence。

独立Reviewer读取真实产物与Evidence。相同会话或相同Agent属于自评，只能记`AGENT_SELF_REVIEW`，不能据此DONE。有阻断发现或未验证项则保留`UNVERIFIED`；后续修复使用新Attempt，旧结果和Review不覆盖。`SUBMITTED`表示执行者已交付，`DONE`表示Kernel已接受独立Review，二者都不等于用户最终人工验收。

宿主原生工具可能不经过Kernel，界面与回执必须披露`PARTIAL / NATIVE_UNGOVERNED`。逐Attempt用量不可得时写`UNAVAILABLE/null`，不能拿Kimi账本数字推定Codex或DSH没有费用。取消保证迟到结果被拒绝；进程停止、资源清理须另行观察。

## Routine和跟进

默认主动模式`observe`。没有消息或有效触发时不持续调用模型；Schedule、Manual和Message触发统一去重。宿主领取待处理Trigger后阅读必要上下文，提交SILENT、REPORT或DECISION；REPORT写应用内汇报，DECISION只创建待决策项，不自动批准。

项目Routine支持标准五字段Cron及IANA时区。漏跑策略：`skip`丢弃过期实例，`run_once`只处理最近一次，`replay_all`按获准上限处理并审计丢弃部分。UTC时间用于实例去重。发送结果不明时Outbox进入UNKNOWN，不能无限重发。当前只保证服务运行期间调度，不保证关机后云端执行或手机收到。

## V3学习与恢复

只有`Project.metadata.playbook_asset_key=customer-cleaning`显式选择的项目才绑定清洗Playbook；普通项目不会被注入。候选需要至少两个不同Attempt的同项目真实证据和独立Review，经过固定Suite及代码维护的guard cases后发布。领取WorkOrder时固定id/version/hash/steps，发布和回滚只影响未来Attempt。

当前学习步骤限已有名单清洗领域：去name两端空白、拒绝缺失name、按完整记录保序去重。真实使用链证明版本确实被使用，不代表长期质量提升。退化观察需要真实独立review_id，不能由调用者随意传`passed=false`触发回滚。

本地备份包含数据库、实际Artifact和独立预算账本快照；恢复到新目录并核对内容与引用，恢复副本默认暂停执行及通知。缺少账本显示`BLOCKED_MISSING_LEDGER`，有账本也必须对账，不能新造零预算。操作步骤见[运维文档](v2-operations.md)。

## Kimi是否能作为Web Provider

可以作为已实现的可选独立Provider：服务启动环境同时设置`CEO_AGENT_WEB_PROVIDER=kimi`和`CEO_AGENT_WEB_KIMI_ENABLED=1`才启用；当前验收保持未配置，未验证网页真实Kimi回答。不要在UI或命令中粘贴密钥，不要把全访问权限当作调用/费用授权。宿主Codex/DSH路径禁止隐式回退Kimi。

这套本地模式不包含云部署、关机Routine、完整手机PWA推送、DeerFlow L2、异地加密备份或长期学习收益。最终人工验收独立保留。
