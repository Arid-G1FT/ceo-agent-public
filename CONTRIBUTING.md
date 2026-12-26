# 参与 CEO Agent Kernel

一份好报告能让别人复现「哪一步的状态与证据不一致」。例如，已出现完成事件，页面还显示零次执行。请给出角色、操作顺序、预期状态和实际状态。用合成项目替代个人数据。

- 先查[现有问题](https://github.com/Arid-G1FT/ceo-agent-public/issues)，再提交最小复现。注明操作系统、宿主、版本和运行模式。模拟执行、真实模型和人工验收请明确区分。
- 遵循[贡献约定](AGENTS.md)。使用新检出和临时数据库，不要让测试连接已有工作库。请勿提交账号配置、会话、真实回执、费用账本或数据库。如果仓库启用了私密漏洞报告，可从 Security 入口报告安全问题。
- 修改行为时先写回归用例。涉及派发和重试时，同时检查过期工作单、重复提交、权限变化和独立评审。保留失败与跳过的记录。
- 在独立分支提交 PR，说明影响范围、运行命令、结果和未测环境。变更第三方素材时核对[许可与署名](THIRD_PARTY_NOTICES.md)。

## 可复跑的检查

按[首页](README.md)准备 Windows 虚拟环境。在仓库根目录用 PowerShell 运行。CI 使用 Python 3.12，依赖版本见[工作流](.github/workflows/kernel.yml)。

```powershell
.\.venv\Scripts\python.exe -m pip install pytest==9.2.0 httpx2==2.16.0 psutil==7.2.2
.\.venv\Scripts\python.exe -m pytest -q tests/v2_kernel/test_host_native_dispatch.py tests/test_railway_lease_fence.py
$report = Join-Path $env:TEMP ("kernel-dev-" + [guid]::NewGuid() + ".json")
.\.venv\Scripts\python.exe -m evaluation.kernel_acceptance.run --out $report
```

报告路径必须是新文件。阅读 `status`、所选用例和未运行的项目。浏览器观察、真实宿主和人工测试有额外条件，详见[开发验收协议](evaluation/kernel_acceptance/README.md)。

若改到前端，安装首页列出的工作台依赖后再运行以下命令。Node 26 运行 Vitest 时可在当前终端先设置 `$env:NODE_OPTIONS="--no-experimental-webstorage"`。

```powershell
npm --prefix apps/web test
npm --prefix apps/web run build
```

PostgreSQL 集成另需 [tests/requirements-postgres.txt](tests/requirements-postgres.txt)。需要 Docker、DeerFlow 运行时、真机或云身份的检查须单独列明。

## Contributing in English

Use a clean checkout and a disposable database. Include a synthetic example, the roles involved, expected and observed states, checks run and remaining gaps. Preserve evidence of failures and keep private artifacts outside the repository.

[首页](README.md) · [公开版范围](docs/public-release.md) · [MIT](LICENSE)
