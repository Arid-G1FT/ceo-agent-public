# Railway 隔离业务验证

在项目根目录生成一个全新的发布目录。打包器的文件清单在 `package.py` 中，包含项目、规划、任务查询所需源码和固定版本的运行依赖。

```sh
python deploy/cloud-business/package.py .tools/cloud-business-source
cd .tools/cloud-business-source
```

构建该目录的 Dockerfile，或在 Railway 验证服务上的 `python:3.12-slim-bookworm` 中执行下列命令。源码和安装目录应允许降权后的进程读取。

```sh
python -m pip install --no-cache-dir -r requirements.txt
python volume_server.py
```

入口核对 Railway 的项目、环境、服务和卷名，并从 Linux mountinfo 检查实际挂载。它只管理 `/var/lib/ceo-validation/business-v1`。初次启动时创建模式为 0700 的子目录，切换到无特权用户后启动 PostgreSQL 和 HTTP 服务。PostgreSQL 使用专属 Unix socket，HTTP 只监听回环地址。生产环境和其他卷无法通过入口校验。

首次启动后，验证程序通过设备认证调用项目创建、规划和任务回读接口，将原项目和任务 ID 保存在验证卷。再次启动时读取这份回执，核对两个 ID、业务字段和原始部署 ID。成功的运行日志以 `CEO_BUSINESS ` 开头。跨部署持续性需要两个不同的 `deployment_id` 值，并且第二次的 `first_deployment_id`、`project_id`、`task_id` 与第一次相符。

已有独立 PostgreSQL 实例时，可设置 `CEO_AGENT_DB_BACKEND=postgres` 并使用 libpq 环境绑定启动打包目录中的 `python business_server.py`。配套 `verify_business.py write|read --receipt <path>` 只接受名为 `ceo_validation_business` 的专用合成数据库。验证设备凭据在本次查询期间有效，完成后撤销。该服务提供合成业务验证，手机入口、云端调度与业务生产验收需单独取得证据。

## 单次云端报告

在验证服务设置 `CEO_AGENT_OFFLINE_WINDOW_UTC` 指定未来的 UTC 整秒，例如 `2030-01-02T03:04:05Z`。在到期前部署并检查 `CEO_WINDOW` 的 `registered_or_restored` 回执。到期后，`fired` 回执记录计划时间、实际完成时间、运行 ID、报告文件 ID 和 SHA-256。投递状态固定为 `suppressed`。如果已登记的窗口在服务停止期间到期，恢复后执行一次，并记录 `catch_up`。

在同一验证卷上重新部署后，用 `recovered` 回执比对原始时间、运行 ID、报告文件 ID、SHA-256 和首次执行的部署 ID。上一窗口完成后才可指定下一窗口。在电脑在线时执行此流程仅能验证云端计时与报告持久化。关机验收还需实际关机时段及启动后的核对记录。

机主确定关机时间、云端返回预约回执后，由机主关闭电脑。复电后在工程根目录运行以下核对命令，将参数替换为此次窗口及两个验证部署的真实值。脚本比较云端原始与恢复回执，并仅从 Windows 系统日志读取这段时间内 Kernel-General 关机（13）和启动（12）的 UTC 时间。系统事件缺失、电脑提前启动或定时器在复电后才完成时，命令返回失败。另附机主实际关机确认。云端与机器记录均未经人工抽验。

```powershell
python -B scripts/verify_shutdown_window.py <预约UTC时间> <首次执行部署UUID> <读回部署UUID>
```
