# 新迭代的专业设计会诊

适用于已经核验原生席位和本轮材料的主对话。旧规划保留原有规则。新迭代指定会诊时，`iteration.id` 必填，`iteration.peer_policy` 为 `DESIGN_V1`，规划规格须有 `roundtable=true`、`panel_policy=EVIDENCE_V2` 和至少两个独立专业。各席 `sources` 集合必须相同。既有枚举摘要授权不能用于分享设计正文。

## 主对话私有管道

在启动该项目的 Codex 对话中，经已有桌面控制器逐行收发 UTF-8 JSON。每次等上一条返回，先核对项目号和运行版本。以下为管道消息格式。示例尖括号内容须来自当次返回，不能复用历史票号。

```jsonl
{"op":"binding"}
{"op":"next"}
{"op":"reply","ticket":"<BASELINE 票号>","answer":{"summary":"离线保存按版本对照","mechanisms":["版本快照"],"rationale":"离线编辑可能冲突","evidence":["brief"],"risks":["并发修改丢失"]}}
{"op":"next"}
{"op":"reply","ticket":"<TRIAGE 票号>","answer":{"reason":"CONFLICT","question":"离线编辑如何保留冲突双方的内容？","rationale":"界面和存储须约定同一冲突处理方式","evidence":["brief"],"invites":[{"actor":"<pool 中界面席的 actor>","need":"设计差异查看与恢复交互","source":"brief"},{"actor":"<pool 中存储席的 actor>","need":"设计版本留存与幂等写入","source":"brief"}]}}
```

示例假定只有两席且都获准引用 `brief`。实际以 `result.context.pool` 全部专业及各自的材料编号为准。根协调者只回答自己的票。反复发送 `{"op":"next"}` 时，内核会依次调用原生专业席，返回结算结果。不要提交别人的回答、身份或用量。

1. `FIRST` 各席独立密封首稿。必填 `evidence` 数组并引用 `context.source`。`design` 包含 `solution`、`contract`、`tradeoff`、`basis`、`dependency`、`risk`、`mitigation`、`validation`。另填 `alternative` 或 `no_alternative_reason` 其中一项。
2. `DEBATE` 的 `CHALLENGE` 阶段在全席交稿后开放匿名方案、契约、依赖、风险和应对。各席针对指定 `target` 交 `challenge`、`condition`、`expected`、`test` 和 `evidence`。阻塞时填 `blocking=true`、`issue` 和 `reopen`。未解决的阻塞仍会阻止提案。
3. `DEBATE` 的 `REVISE` 阶段由原作者用 `question` 回传本轮 `question_id`，并交 `response`、完整修订后 `design` 和 `evidence`。至少一处实际方案、契约、依赖、应对或取舍须有变化。
4. `ASSESS` 由根协调者对 `context.designs` 的每个当前修订票号给出 `ADOPT` 或 `RETURN` 和具体理由。退回时仅原作者重交。下一轮按新的完整编号集重新评估。

```jsonl
{"op":"reply","ticket":"<ASSESS 票号>","answer":{"decisions":{"<界面修订票号>":{"action":"ADOPT","reason":"逐条对照能保留冲突双方的草稿"},"<存储修订票号>":{"action":"RETURN","reason":"补充重放同一事件时的唯一约束和失败恢复"}},"evidence":["brief"]}}
{"op":"next"}
```

全部采纳后，`PROPOSE` 的 `context.designs` 给出最终设计、角色、依据、质询、回应和取舍。按返回的 `reply_schema` 填写 `plan`、`assignments`、`decisions`、`expected_gain`、`experiment`、`risks`、`ask`、`evidence`。此时 `decisions` 的值为说明文字，键为最终设计编号。相应任务的 `assignments[任务键].directions` 引用这些编号。独立审核席在 `REVIEW_PLAN` 检查设计原件及承接关系。会诊不授予执行权。

## 复核与边界

- `planning.design.adopted(db, state)` 按最终修订票号返回 `actor`、`role`、`design`、`evidence`、`question`、`response`、`reason`。首稿、质询、修订及历次取舍均保留在规划记录中。
- `INVALID` 会结算用量并保留当前步骤，纠正后取新票。已有悬挂调用需先核对，不得重发不明结果。缺席、材料授权不符或已撤销时不得跳过该席。
- 私有信息不得写入共享文本。内核校验已知身份、未共享材料原文、结构、明显占位和重复。语义上的改写泄漏、设计可行性和实际优劣仍须审核。自动结论未经人工抽验。
