# CEO Agent Kernel

**把目标交给团队，沿着工单查到每一份交付。** 这个多智能体协同工作系统让多个 Agent 按依赖接手任务，提交成果和证据，再由独立评审核对原件。

[看一次交付](#看一次交付)　·　[启动本地工作台](#启动本地工作台)　·　[了解权限边界](docs/v2-capability-matrix.md)　·　[English](README.en.md)

![本地模拟记录示意。第一张工单已执行，返回一个交付物和一份证据。工单仍显示未验证，等待独立复核。](docs/assets/first-review.png)

## 看一次交付

> 登录超时已经复测，导出失败还没有。请整理一页风险清单，列出需要我决定的事项。只用模拟数据，不发布、不发消息。

项目会拆成三张工单。前两张可以各自开始，最后一张要等两份研究结果。

| 任务 | 输入 | 要交什么 |
| --- | --- | --- |
| 目标与约束研究 | 用户目标与限制 | 列出已知事实、不能做的动作和未知项 |
| 方案与风险研究 | 同一份故障单 | 比较处理方案，指出未复测的风险 |
| 综合决策简报 | 前两项的交付物 | 把事实、假设和待决定事项分开 |

在本地模拟中，第一项会显示「执行已结束」。附上证据后，页面有 **1 份交付文件、1 条文件校验记录**，工单仍是「未验证」。此时可以打开原件检查。V2 流程还要求独立评审，是否上线由有权限的人决定。[怎样读一份回执](docs/round-receipts.md)

### 两条任务线怎样汇合

下图来自另一个实际运行的本地项目。左边核对输入版本，中间分别检查缺字和运行自测。选中最右侧的交付核对，就能看到它等的是哪两份结果。

[![工作台的工单依赖图。最终核对需要合成字版自测和补字顺序两项工单，点开可查看责任人和前置工单。](docs/assets/task-dependencies.png)](docs/assets/task-dependencies.png)

打开「团队」里的「工单顺序」查看依赖图。画面采自隔离项目，使用合成输入和自动复核。图中五张工单的完成状态只覆盖约定的脚本检查。[查看工作台改动 #41](https://github.com/Arid-G1FT/ceo-agent-public/pull/41)

## 启动本地工作台

使用 Windows PowerShell、Git、Python 3.11+ 和 Node.js 24+。首次安装需要联网。模拟体验无需模型密钥。请使用全新目录、独立终端和空白本地数据库，确认没有继承其他项目的 `CEO_AGENT_*` 或数据库连接配置。服务启动时会迁移所连接的库、恢复工作并检查到期计划。

```powershell
git clone https://github.com/Arid-G1FT/ceo-agent-public.git
cd ceo-agent-public
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r deploy/railway/requirements.txt
```

```powershell
Push-Location apps/web
npx --yes pnpm@11.25.0 install --config.node-linker=hoisted --frozen-lockfile --ignore-scripts
Pop-Location
npm run dev
```

1. 打开 [本地新建项目页](http://127.0.0.1:7100/projects/new)，填入上面的合成目标，选择「创建项目」和「生成多角色计划」。
2. 在「工单」选中「目标与约束研究」，点一次 **模拟执行**。等到「第 1 次执行」显示「执行已结束」。如果没有看到新记录，请先刷新页面核对，避免重复执行。
3. 选择 **校验并附证据**。此时应看到 1 份交付文件、1 条文件校验记录和「未验证」。模拟体验到此结束。用 Ctrl+C 停止服务。

> [!IMPORTANT]
> 「并行执行就绪任务」「Kimi 真实执行」「请 Kimi 复核」确认后会调用真实服务并可能产生费用。工单和相关文件内容可能发给该服务。首次体验只选模拟执行。开发服务绑定本机回环地址，[API 健康检查](http://127.0.0.1:8000/health)可单独访问。

<details>
<summary>只想看离线评分？装完 Python 依赖后运行这一条</summary>

```powershell
.\.venv\Scripts\python.exe -m services.control_plane.learning_bridge score examples/learning/public-work-triage-v1.json
```

这条命令不启动工作台，也不需要外部模型。查看 `holdout` 和 `status`。在[公开合成样本](examples/learning/public-work-triage-v1.json)上，两套规则都答对 4 题中的 3 题。候选规则没有提高得分，结果是 `NOT_PROMOTED`。[评分说明](docs/typed-learning-evaluation.md)

</details>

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

[![Kernel CI](https://github.com/Arid-G1FT/ceo-agent-public/actions/workflows/kernel.yml/badge.svg?branch=main)](https://github.com/Arid-G1FT/ceo-agent-public/actions/workflows/kernel.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-385642)](LICENSE)
