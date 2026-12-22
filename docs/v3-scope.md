# V3 本地实施范围与总规划差异

Public implementation scope. Historical private development evidence is intentionally not distributed; independently repeat the synthetic test suite and the deployment-specific acceptance needed for your environment.

## 保留与增加

保留 V2 的持久 chief-of-staff、统一宿主合同、独立评审、原始数据与台账。先落实三个可验证的本地改进：

1. **Routine 调度正确性**：标准五字段 Cron 的周日与日/周组合语义；skip 不补跑、run_once 只补最近一次、replay_all 按获准上限处理并保留丢弃审计。实例按 Schedule＋UTC 时间唯一，规则与时区可追溯。发送中断必须保留未知送达状态，不能直接无限重发。
2. **可移植恢复**：备份清单与数据库来自同一快照；恢复到新目录后实际落盘全部 Artifact，重新映射恢复副本的路径并核验哈希与引用；源库不改。预算台账单独保存来源与哈希，恢复不得把缺失台账当零预算。设备凭据继续撤销。
3. **作用域学习与执行绑定**：项目/所有者/资产作用域、真实证据引用、固定评测版本、不可变 Playbook、唯一当前版本；WorkOrder 领取时固定版本与哈希。发布或回滚只影响后续 Attempt，保留既有记录。以实际只读任务检验使用链路，不把固定测试夹具当作长期学习成效。

Historical verification details are omitted from the public edition. No real-world acceptance is inferred.

## 停用的错误行为与保留的边界

- 停止把“有 catch_up_policy 字段”视为三种策略已实现；修正实际执行顺序。
- 停止把仅提取数据库、仅从 ZIP 校验 Artifact 称为完整可移植恢复。
- 停止使用全库最后一个 champion、浮动字符串版本和调用者 passed 布尔冒充经过证据确认的学习闭环；保留旧记录与兼容读取。
- 不增加无实际用途的云适配器或通用学习框架。

## 验收

- 每项先保留可重现的失败测试，再保留修复后原命令、完整输出与退出码。
- Routine：固定时钟覆盖三种补跑、重复 tick、并发/故障对账、UTC/上海跨日、周日0/7、DOM/DOW、起点步长与闰日。
- 恢复：旧 Artifact 路径不可用时，从新目录实际读取全链路；缺文件、哈希/整包篡改、逃逸路径、重复 entry、悬空引用和未知 schema 均不得通过。源库及台账哈希不变。
- 学习：两项目隔离、虚假/重复/越权证据拒绝、固定评测、并发发布、旧 WorkOrder 不变、新 Attempt 用新版、真实失败证据触发回滚；宿主未知用量继续 UNAVAILABLE。

## 不可凭本夜机制测试宣称完成的总规划门槛

云部署、异地加密备份与真实 RPO/RTO、关机后 Routine、真机手机推送、DeerFlow L2、长期学习/团队质量增益，仍需对应环境和观测证据。账户、费用、外发和部署权限不得从“完全访问”或总规划预算推定。最终人工验收独立保留。

Historical verification details are omitted from the public edition. No real-world acceptance is inferred.

Historical verification details are omitted from the public edition. No real-world acceptance is inferred.

最终加载代码入口为Web5174/API8002，使用已完成V3快照副本；API8001保留学习/恢复原现场，V2宿主仍在8000，各库不盲目合并。详情及测试/证据清单见[v2-verification.md](v2-verification.md)。

学习切片明确选择 `Project.metadata.playbook_asset_key=customer-cleaning` 的项目才注入固定Playbook；普通项目不注入。单用户owner固定local-user，每次评测/发布/观察重查授权。评测包含由代码审核维护的固定guard cases，候选第一次评测绑定Suite版本/哈希；发布比较实际当前baseline，旧WorkOrder保持原值。只证明机制和实际使用链，不证明长期学习收益。
