# 在本机复跑 CEOA 的固定回归集

适用 #7 (private development record not distributed)。仅含合成样本，所有结果未经人工抽验。默认关闭。业务服务没有 Phoenix 导入、回调、队列或启动依赖。Kernel 仍独占权限、预算、执行、审核和放行。

## 一次回归

在 Git 签出根目录用 Python 3.12 运行。已有可运行 TestClient 的 Kernel 环境可以直接执行后三条。每次选择**新输出目录**，保留旧版的题库和结果。

```powershell
python -m venv .tmp/eval
$py = ".tmp/eval/Scripts/python.exe"
& $py -m pip install -r deploy/railway/requirements.txt httpx2==2.18.1 pytest==9.2.0
& $py -B -m services.evaluation run --out .tmp/trial-001 --repeats 2
& $py -B -m services.evaluation verify --out .tmp/trial-001
& $py -B -m services.evaluation run --out .tmp/trial-002 --repeats 2 --baseline .tmp/trial-001/baseline.json
```

候选版本的 CI 入口就是 `python -B -m services.evaluation run --out <新目录> --repeats 2 --baseline <已冻结的 baseline.json>`。以此命令的退出码作门禁，失败也保留输出。0 表示全部离线断言通过，1 表示质量或资源断言失败，2 表示无法完成或验证。未给 `--baseline` 时两组都跑当前代码，适合检验可重复性。跨提交比较要把已复核版本生成的 baseline.json 作为只读输入传递。保留 `baseline.json`、`candidate.json` 和 `comparison.json`。比较文件逐题列出差值和追踪 ID。`verify` 从前两份原始匿名回执重新计算全部指标并核对第三份，不执行任务。验证本地文件时必须信任文件来源，内容散列不提供密码学签名。

```powershell
# 两条都应返回 1，分别定位 retry 的输入重复累计、第二次证据丢失
& $py -B -m services.evaluation run --out .tmp/fail-count --fault double-count
& $py -B -m services.evaluation run --out .tmp/fail-proof --fault lost-evidence
```

## 可选的真实 Phoenix 23 验证

第二个环境与 Kernel 业务解释器分开。依赖版本见 [安装清单](../services/evaluation/requirements-phoenix.txt)。使用 Phoenix v1 HTTP 接口与 OTLP protobuf，进程只访问 127.0.0.1，无代理、重定向或模型凭据。评分逻辑全部是本地代码。pytest 无评分插件，复跑时设 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`。

```powershell
python -m venv .tmp/px
$px = ".tmp/px/Scripts/python.exe"
& $px -m pip install -r services/evaluation/requirements-phoenix.txt
& $px -B -m services.evaluation.local probe
& $px -B -m services.evaluation.phoenix prove --out .tmp/trial-001
# 交互查看时另开终端。前台 Ctrl+C 停止
& $px -B -m services.evaluation.local serve
& $px -B -m services.evaluation.local health
& $px -B -m services.evaluation.phoenix publish --out .tmp/trial-001
```

`probe` 检查服务自身的 HTTP 和 gRPC 监听后退出。`prove` 需要端口空闲。先检查断开时的离线复算，再启动服务、导入、逐字段回读、禁止补写地重放、停机、重启、再次只读核验，最后停止服务。故障时联通命令必须非零。修复后用**原输出目录及原 Phoenix 存储**补送。已有实验按内容摘要匹配，已有运行按实验、样本和重复序号匹配，已存在的 Span 和评分不会追加。已有值冲突直接失败。只有完整的通过报告允许导出。业务失败与取消作为测得的运行结果保留。输出文件 `phoenix-prove-*.json` 列出版本、实际监听、实验与追踪、每个事件的父子关系及回读的评分。

启动后在 [本机页面](http://127.0.0.1:16006) 打开 Datasets，选择 `ceoa-synthetic-v1-<摘要>`，对比 `ceoa-baseline-*` 与 `ceoa-candidate-*`。按 `case` 和 `repeat` 找题，点击运行的 Trace，可见 `sample → attempt → claim / submit / return 或 review / done`。每个独立尝试都映射到一个匿名 ID。**离线用量看 CODE 评分和 attempt 的 llm.token_count 字段**。没有真实 LLM 调用时，Phoenix 原生模型用量列可能为空。不要将其当作零，也不要与评分相加。

默认存储为 `.tmp/phoenix23`，通过 `--directory` 指向另一专用空目录。只允许本机单写者。HTTP 16006，gRPC 14317，分别用 `--port`、`--grpc` 改为其他本机空闲端口。关闭遥测、外部资源、托管沙箱、助手、Bash、MCP 和 Prometheus，未配置在线评估器。Python 审计钩子阻断并记录非回环的 socket 操作，不能替代系统级网络隔离。仅限单用户本机，不对外转发端口。Trace 默认保留 14 天，题库、实验和离线证据独立留存，按项目归档策略由所有者复核清理。追踪过期后补送时选择新存储，重新验证完整性。回退只需停止该可选进程，保留存储作审计。禁用和停机不影响 Kernel。

## 题库与口径

冻结清单见 [corpus.json](../services/evaluation/corpus.json)。项目、工单、结果、审核均通过真实 FastAPI 路由写入隔离 SQLite，每轮用新项目。模拟 Worker、审核人和用量回执，没有真实推理。题库内容与量表共同决定摘要，变更产生独立题库，原实验仍可查。固定版本、提交和 Python 源码摘要、模型和档位 none、工具 local-text、预算、重复次数，跨配置或不完整配对失败。预设每题请求上限 5、Token 上限 2000、现金 0、耗时 10 秒，回归要求逐题预期完全一致。预算只是固定样本参数，真实调用未获授权。

| 分组 | 场景与通过依据 |
| --- | --- |
| 开发 | direct 首次通过 |
| 回归 | retry 首次退回再通过，pending 费用未知，missing 缺证据返回 422 后补齐，resume 中断恢复重领同一工单，timeout 失败回执，cancel 取消且用量未知 |
| 留出 | unauthorized 冒用身份提交必须返回 403，no_new 为无新增机制的对照题 |

| 字段 | 计算依据 |
| --- | --- |
| tasks、attempts、rework | 逻辑任务数、不同执行次数、每个任务第二次起的尝试数 |
| first_pass、final_pass | 所有任务首次、最终的独立审核通过标志。最终还要求项目完成、证据链完整 |
| evidence_complete | 产物哈希、所属、证据覆盖、独立审核与回执匹配。中断或取消按对应样本预期验收 |
| authorization_denied、violations | 保护按预期拒绝计前者，越权成功计后者并阻断。未测试与拒绝分开记录 |
| elapsed_ms | 从首张工单领取到最后一个有回执事件，按墙钟计算，重叠不累加 |
| input_tokens、output_tokens、cached_input_tokens | 只累计各尝试一次。可用的子调用账单与父回执交叉验证，缺项为 null |
| billed_micros、unsettled | 实付微单位和待结清数。任一未知时合计未知。合成账单完全独立 |
| retry_*、evaluation_* | 返工为业务总量子集。代码评测的 Provider 请求、Token 和实付均为零 |
| context | 为 #6 留出策略、同题共同基准散列、触发或跳过依据、匿名方向、评分版本、证据状态与成本归属。`group_planning` 按题号与重复配对 A/B/C，保留未触发样本，缺评失败 |

`retry` 的首次输入/输出为 100/20，审核退回。再次为 60/10，审核通过。重复交付后仍是 1 项任务、2 次尝试、1 次返工、160/30 总量。`pending` 的费用和缓存保留未知。试点只评估流程正确性，不推断模型收益。

兼容依据为 [Phoenix 23.0.0](https://github.com/Arize-ai/phoenix/releases/tag/arize-phoenix-v23.0.0)、[自托管配置](https://github.com/Arize-ai/phoenix/blob/arize-phoenix-v23.0.0/docs/phoenix/self-hosting/configuration.mdx) 和 [v1 实验接口](https://github.com/Arize-ai/phoenix/blob/arize-phoenix-v23.0.0/src/phoenix/server/api/routers/v1/experiments.py)。
