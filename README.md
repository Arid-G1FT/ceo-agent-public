![CEO Agent Kernel · 多智能体协同工作系统](docs/assets/cover.jpg)

# CEO Agent Kernel

**把一个目标交给多个 Agent，最后由谁来判断它做完了？**

CEO Agent Kernel 是一个多智能体协同工作系统。你说明目标和限制，协调者拆出有依赖关系的任务。执行者交回产物和证据，独立评审者检查原件。你可以在工作台里查看哪一步卡住、谁在处理，以及哪些决定还需要你来做。

**A multi-agent work system for assigning dependent tasks, tracking evidence and reviewing the original deliverables.**

[![Kernel CI](https://github.com/Arid-G1FT/ceo-agent-public/actions/workflows/kernel.yml/badge.svg?branch=main)](https://github.com/Arid-G1FT/ceo-agent-public/actions/workflows/kernel.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-385642)](LICENSE)
[English](README.en.md) · [上手指南](docs/v2-guide.md) · [架构与示例](docs/how-it-works.md) · [验收协议](evaluation/kernel_acceptance/README.md) · [贡献指南](CONTRIBUTING.md)

## 一份上线风险简报

> 登录超时已经复测，导出失败还没有。请整理一页风险清单，列出需要我决定的事项。只用模拟数据，不发布、不发消息。

在本地工作台选择「生成多角色计划」，会得到三项任务。

| 任务 | 输入 | 要交什么 |
| --- | --- | --- |
| 目标与约束研究 | 用户目标与限制 | 列出已知事实、不能做的动作和未知项 |
| 方案与风险研究 | 同一份故障单 | 比较处理方案，指出未复测的风险 |
| 综合决策简报 | 前两项的交付物 | 把事实、假设和待决定事项分开 |

**怎样读结果**　单次执行显示「已完成」时，任务仍可处于「未验证」。附上证据后，仍然要独立审阅。即使 Kernel 已接受评审，是否上线也由有权限的人决定。

<details>
<summary>查看本地工作台实拍 · 合成项目，使用模拟执行器</summary>

![本地简报页。首项模拟执行已有一次交付，任务仍为未验证，其余两项待调度。](docs/assets/briefing.png)

页面上可以看到真实执行入口。本例只使用 `fake-v1`，没有调用 Kimi。这里展示的是开发版简报页，V2 的宿主原生评审流程见[架构导览](docs/how-it-works.md)。

</details>

## 本地试用

### 只看一个评测结果

使用 Python 3.11+，CI 使用 3.12。下面是 Windows PowerShell 命令。新检出后在仓库根目录运行。这个离线样例无需启动数据库、配置模型或提供账号。

```powershell
git clone https://github.com/Arid-G1FT/ceo-agent-public.git
cd ceo-agent-public
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r deploy/railway/requirements.txt
.\.venv\Scripts\python.exe -m services.control_plane.learning_bridge score examples/learning/public-work-triage-v1.json
```

查看输出中的 `holdout` 和 `status`。这份[合成样本](examples/learning/public-work-triage-v1.json)中，原规则和候选规则都答对 4 题中的 3 题。候选没有改善结果，因此返回 `NOT_PROMOTED`。这是一次离线评分，生产效果仍未知。[评分规则](docs/typed-learning-evaluation.md)

### 打开工作台跑一个模拟任务

继续使用上面的新检出和虚拟环境。需要 Node.js 24+。请使用没有其他项目 `CEO_AGENT_*` 配置的独立终端。默认数据库在本项目的 `data/`，启动时会迁移所连接的库、恢复未完成任务并检查到期计划。

```powershell
Push-Location apps/web
npx --yes pnpm@11.25.0 install --config.node-linker=hoisted --frozen-lockfile --ignore-scripts
Pop-Location
npm run dev
```

1. 打开 [本地新建项目页](http://127.0.0.1:7100/projects/new)，填入上面的合成目标，选择「创建项目」和「生成多角色计划」。
2. 选中「目标与约束研究」，点一次 **模拟执行**。看到模拟结果落盘后，查看「Attempt 时间线」。如果出现 `ATTEMPT_COMPLETED` 而时间线仍显示 0 次，刷新简报页再看，避免重复执行。
3. 选择 **校验并附证据**。此时应看到 1 个交付物、1 份证据和「未验证」。模拟体验到此结束。用 Ctrl+C 停止服务。

> [!IMPORTANT]
> 「并行执行就绪任务」「Kimi 真实执行」「独立 Kimi 验收」走真实提供方，可能产生费用。首次体验只选模拟执行。开发服务绑定本机回环地址，[API 健康检查](http://127.0.0.1:8000/health)可单独访问。

## 系统如何协同

| 你会遇到的问题 | Kernel 怎样处理 | 深入阅读 |
| --- | --- | --- |
| 任务交给谁，什么时候可以开工 | 校验角色、权限范围和任务依赖，领取工作单时固定上游产物版本 | [责任与协议](docs/v2-contracts.md) |
| 执行者掉线，旧结果又迟到了 | 用租约和执行代次拒绝失效提交，重试保留旧记录 | [派发回归](tests/v2_kernel/test_host_native_dispatch.py) |
| 谁检查了哪个版本 | 记录产物摘要、来源、证据和评审身份。自评单独记录 | [回执阅读指南](docs/round-receipts.md) |
| 宿主工具都受控吗 | 披露原生操作的可见范围，无法观测的用量保持未知 | [宿主能力矩阵](docs/v2-capability-matrix.md) |

[查看系统架构图、任务状态和源码目录 →](docs/how-it-works.md)

## 验证与项目进度

本仓提供源码、Windows 本地开发预览和合成测试。以下几类结果分别记录。

- **可复跑**　[开发验收协议](evaluation/kernel_acceptance/README.md)覆盖人工构造的任务、独立角色、过期租约、重复请求与本机 HTTP 交互。[运行回归](CONTRIBUTING.md)
- **需单独核验**　真实宿主层级派发、跨宿主恢复、使用成本、独立留出任务和用户最终验收。开发测试通过不能证明公测已完成。[已知限制](docs/known-limits.md)
- **使用与运维**　[Codex 与 DSH](docs/v2-guide.md) · [本机工作台与回滚](docs/windows-workbench.md) · [运行维护](docs/v2-operations.md) · [公开版范围](docs/public-release.md)

## 贡献与许可

[反馈问题](https://github.com/Arid-G1FT/ceo-agent-public/issues/new/choose) · [贡献流程](CONTRIBUTING.md) · [MIT 许可证](LICENSE) · [第三方组件与署名](THIRD_PARTY_NOTICES.md)

请使用合成项目复现问题。真实会话、数据库、账号配置、费用账本、备份和原始验收回执由机主单独保管。原项目源码采用 MIT，第三方组件遵循各自许可。
