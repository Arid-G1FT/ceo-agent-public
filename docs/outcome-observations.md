# 验收后回访：完成工单不等于产生价值

独立评审通过，只表示特定版本满足交付要求。这个本地工作台入口记录的是另一件事：**谁根据什么来源观察到了什么，下一步准备怎么决定**。没有回访不是零收益，也不是已证明有收益。

1. 在同一项目已经本人核验的工作台窗口，取 `board.orders[].deliveries` 中的产物 ID。调用 `GET /api/v1/workbench/projects/{pid}/outcomes/targets/{artifact_id}` 取得确定版本、摘要、独审回执和证据 ID。
2. 在 `POST /api/v1/workbench/projects/{pid}/outcomes` 登记 `PLAN`：原样带回 `target`，说明具体目标、适用范围、带时区的观察起止时间及本次命令唯一 `key`。计划本身不算观察。
3. 同一入口登记 `OBSERVE`：`plan` 指向计划的 key，写实际观察时间、来源和去标识化的一句话结果。`OWNER_REPORT` 是机主报告，`OWNER_ESTIMATE` 是机主估计。`REFERENCED_MEASUREMENT` 须用 `source_record` 链接同项目另一份独审、不同内容的产物；它证明该来源版本存在，不证明用户对数据的解读正确。不能拿原交付作自身效果证明。
4. 可选 `human_minutes`（分钟）、`rework_count`（次）、`cost_minor_units`（货币最小单位，与三字母 `currency` 一起提供）。没量过时留空，不填零；估算值不要标成实测。`next_decision` 可为 PENDING、CONTINUE、ADJUST 或 STOP，只保存用户决定，不派单。不同指标若来源不同，分次记录。
5. `GET .../outcomes` 返回按登记顺序的记录和未撤正的观察数。填错时新增 `WITHDRAW`，指定原观察 key 和撤正理由，再补一条新观察。原件和独审结论都保留。没有有效观察时状态为 `UNKNOWN`；即使有观察也不自动评价成败、计算收益或启动下一轮任务。

读取时，`active_observation_count` 仅表示未撤正的历史条数。每行的 `current` 分别核验原交付和引用的实测资料，区分 VERIFIED/MISSING/UNVERIFIED/CONFLICT；机主报告或估计没有独立实测依据，`source_proof_status` 为 null。任一必要原件失效时，该行保留，但不计入 `currently_supported_observation_count` 或 `current_measurement_source_count`。若只剩这种记录则显示 `OBSERVATIONS_UNVERIFIED`，而不是有已验证的效果。每次读取最多核对 16 份不同回执，优先最新有效观察，超出部分不冒称已核实。恢复相符原件后读取即可恢复状态，不新增事件。

所有写入要求现有本人核验窗口、同源请求、当前项目范围；项目号、模型名或窗口标识本身都不是写权限。完全离线的本机 SQLite 保存有限摘要；不上传资料，不存原文、联系人或共享链接。不要在摘要中放个人数据。示例回环测试只使用合成资料，不代表真实用户效果或 Windows Hello 真机验收。
