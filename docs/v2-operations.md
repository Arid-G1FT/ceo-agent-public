# V2 / V3 本地运维与恢复

Use only your own project-specific isolated databases and authorized plugin environment. The public source contains no prior runtime databases or private acceptance logs.

## Runtime and data isolation

Local API and frontend default to loopback. Use a unique database and artifact directory for each validation instance. Existing snapshots must remain independent; do not copy new data over an existing production database.

## Startup configuration

Run node scripts/dev.mjs from the project root. Default frontend port is 7100, API is 8000, both loopback. Do not launch a second instance if ports are occupied.

服务环境：

- `CEO_AGENT_DB`：明确指向目标SQLite。
- `CEO_AGENT_ARTIFACTS`：对应产物目录。
- `CEO_AGENT_LEDGER`：已有预算账本；不得指向新空文件逃避历史预算。
- `CEO_AGENT_BACKUPS`：工程内备份目录。
- `CEO_AGENT_WEB_PROVIDER`：默认空；Kimi需另加`CEO_AGENT_WEB_KIMI_ENABLED=1`。
- `PYTHONUTF8=1`与`PYTHONIOENCODING=utf-8`：Windows中文日志。

## 迁移与回滚

`scripts/v2_preserve_and_migrate.py --database <工程内数据库> --label <新唯一名称>`创建备份、逐件核Artifact哈希、复制预算账本并撤销备份内设备会话。追加`--migrate`执行幂等增量迁移，逐表核对旧行摘要、重复迁移及integrity_check。不要重复使用同一label，脚本拒绝覆盖证据。


回滚先停止对应服务并保留当前库及Artifact，再从选定备份复制到**新目录**，核对manifest中的数据库和Artifact哈希，设置新`CEO_AGENT_DB/CEO_AGENT_ARTIFACTS`；不得覆盖或删除原库。主库迁移备份的Artifact路径已映射到备份文件。设备会话不会恢复旧凭据，预算账本不能恢复成更低用量；预算必须与当前实际账本对账。回滚旧代码时保留新增表和历史备份，不做破坏性降级迁移。

## 可移植恢复演练

对目标API调用POST `/api/v1/system/backups`，再POST `/api/v1/system/backups/{backup_id}/restore-drill`。使用返回的新`database_path`实际读取所有Artifact并核哈希，不只看ZIP中的字节。恢复副本设置`execution.enabled=false`，旧Outbox也不得发送。

v2格式检查整包及逐文件hash、重复entry、路径逃逸、symlink、1GiB展开限制、schema和核心业务引用。引用校验覆盖Project/Node/Task/Attempt/Artifact/Evidence/Review/Routine/Schedule；不宣称穷尽V2全部内部字段。预算快照与SQLite不是跨文件原子事务；缺账本为BLOCKED_MISSING_LEDGER，有账本为RECONCILIATION_REQUIRED。本地备份未加密，不能替代云RPO/RTO。



## 插件安装、刷新与验收

Codex：在工程根用官方`codex plugin marketplace add .`、`codex plugin add ceo-agent@ceo-agent-local`，再`codex plugin list`和`codex mcp list`核对。缓存刷新重新添加本项目插件，不手工编辑缓存或读取账号配置。工程迁移时只更新本项目`project.json`或`CEO_AGENT_HOME`，不携带凭据。

DSH：使用官方项目插件界面挂载`dsh-plugin/ceo-agent`，`cordis.patch.yml`启用v2；必要时官方停用/启用刷新。`ceo_agent_host action=identity,payload={}`必须返回当前实际ToolRunContext.agent.id；不要用lead短名冒充session。Worker和Reviewer各自取身份、自行提交，不由lead代传Review。

加载后核对16工具及V2 Skill：coordinator映射session并回读偏好；host declare→plan→claim→submit；独立Agent读取Artifact/Evidence后review；最后tasks/attempt回读。真实路径禁Fake/Kimi，用量未知标UNAVAILABLE，权限PARTIAL。列表查询、传输测试通过不等于团队业务或L2。

## 日志与故障

正式测试限定`tests/`；使用`scripts/v2_check.py <唯一日志名> -- <命令>`保存argv、cwd、完整输出和退出码。该runner会设置隔离数据环境，不能用它默认环境误启动真实主库；需要启动时在脚本中明确目标环境。

预算台账有PENDING预留时，先核对真实Provider回执；不得清空PENDING或重置台账。宿主RUNNING租约过期不会自动转移所有权，不能假造新fencing或直接写DONE；当前安全取消会拒绝迟到写入，但宿主进程清理可能UNAVAILABLE。备份文件、原始错误和失败Review均保留。
