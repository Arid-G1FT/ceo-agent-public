# CEO Agent

CEO Agent 把用户交给秘书的复杂目标组织为项目。协调者拆解任务，Kernel 保存授权、执行状态和事件。执行会话交回产物与证据，独立审核者按验收条件给出结论。

This public release preserves the open-source code and synthetic checks. Private deployment records, accounts and raw experimental evidence are intentionally excluded. See [public release notes](docs/public-release.md).

## 在 Windows 启动

从仓库根目录运行以下 PowerShell 命令。需要 Python 3.11 或更高版本、Node.js 24 或更高版本，以及 pnpm（本仓 CI 验证版本为 11.25.0）。

首次试用请在没有其他工程 `CEO_AGENT_*` 配置的终端中启动。默认数据库位于当前工程的 `data/`；若终端已配置其他数据库，服务会对配置指向的库执行迁移、恢复未完成任务并检查到期计划。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r deploy/railway/requirements.txt pytest httpx
pnpm --dir apps/web install --frozen-lockfile
npm run dev
~~~

在浏览器打开 `http://127.0.0.1:7100/`。API 健康检查位于 `http://127.0.0.1:8000/health`。本地开发启动器将两个服务绑定到回环地址，按 Ctrl+C 结束。第一次启动使用本机数据目录。这是 Windows **开发预览**，不会自动配置生产服务或发放实施权限。需要配对的编译版工作台、机主确认或回滚时，请使用[本机发布说明](docs/windows-workbench.md)；全新项目按「First local instance」从真实目标建号，不需要旧库；迁移已有项目才需要原登记和备份。两条路径都不会代替机主确认或自动授予执行权限。

## 目录

| 路径 | 内容 |
| --- | --- |
| `services/control_plane/`、`services/coordinator/` | Kernel、项目状态、事件、租约、持久秘书会话与协调 |
| `packages/contracts/` | 领域对象和协议定义 |
| `adapters/executors/` | 执行适配器、DeerFlow 生命周期和受控执行 |
| `plugins/`、`dsh-plugin/`、`plugin-sources/` | Codex、DSH 与 Personal Agent 插件源代码和测试 |
| `apps/web/` | 本地控制台和云工作台，包括 V09 指挥首页、V04 项目赛道 |
| `deploy/`、`scripts/` | 发行构建、隔离环境与机主运维工具 |
| `tests/`、`docs/` | 后端回归、协议、操作指南和已知限制 |

## 验证

下面的回归可以在本机使用合成数据运行。Node 26 运行 Vitest 时，请为该进程设置 `NODE_OPTIONS=--no-experimental-webstorage`。

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_railway_lease_fence.py
npm --prefix apps/web test
npm --prefix apps/web run build
~~~

不同宿主插件的依赖和测试命令见相应目录的 README。PostgreSQL 集成测试所需的额外依赖列在 `tests/requirements-postgres.txt`。指定 DeerFlow 源码和运行时、Docker、真机及云端身份的验收需要另外准备对应环境。

操作指南中的历史证据路径指向机主归档。本源码仓只携带测试所需的合成样本。数据库、账号配置、密钥、真实会话、用量账本、备份和原始验收回执由机主单独保管。

## License

Original project source in this edition is MIT licensed; dependencies and independently licensed components retain their own licenses. See [LICENSE](LICENSE) and [third-party notes](THIRD_PARTY_NOTICES.md).
