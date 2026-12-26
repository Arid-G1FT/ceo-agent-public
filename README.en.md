![CEO Agent Kernel](docs/assets/cover.jpg)

# CEO Agent Kernel

**Give a team of agents one goal, then inspect the work behind their answer.** The coordinator breaks the goal into tasks. The kernel tracks dependencies, scope and execution attempts. Workers submit artifacts and evidence. A separate reviewer checks the original work before the kernel accepts it.

[中文首页](README.md) · [Architecture](docs/how-it-works.md) · [Host capabilities](docs/v2-capability-matrix.md) · [Development checks](evaluation/kernel_acceptance/README.md)

## Try the offline example

In a fresh Windows checkout, use PowerShell and Python 3.11 or later. The example needs no model key or running service.

```powershell
git clone https://github.com/Arid-G1FT/ceo-agent-public.git
cd ceo-agent-public
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r deploy/railway/requirements.txt
.\.venv\Scripts\python.exe -m services.control_plane.learning_bridge score examples/learning/public-work-triage-v1.json
```

Look for `NOT_PROMOTED`. Both the baseline and candidate get three of four public holdout examples right. There is no improvement to justify adoption. This demonstrates [offline scoring](docs/typed-learning-evaluation.md). Production impact is unknown.

## Run a simulated project

Use Node.js 24+ in a clean terminal with no inherited `CEO_AGENT_*` settings. **Use a new checkout and a disposable database.** Startup may migrate an existing database, recover work and check due schedules.

```powershell
Push-Location apps/web
npx --yes pnpm@11.25.0 install --config.node-linker=hoisted --frozen-lockfile --ignore-scripts
Pop-Location
npm run dev
```

Open [New project](http://127.0.0.1:7100/projects/new). Ask for a one-page release risk brief based on two fictional tickets. Mark login as retested and export as pending. Prohibit publication and messaging.

1. Choose **创建项目** and **生成多角色计划**. The plan contains two research tasks and a brief that depends on both.
2. Select the first task and choose **模拟执行** once. If the timeline still shows zero attempts after `ATTEMPT_COMPLETED`, refresh the page before taking any further action.
3. Choose **校验并附证据**. Look for one artifact and one evidence record. The task remains unverified. Stop here and press Ctrl+C in the terminal.

[View the synthetic run](docs/assets/briefing.png). The parallel execution and Kimi execution or review controls may incur charges. The simulator illustrates the local task flow. Verification of native host dispatch and independent review is a separate exercise.

## What counts as done?

An attempt can finish before a task passes review. In V2, `SUBMITTED` is the status of an attempt whose result has been submitted. The task remains `UNVERIFIED`. `DONE` is the task status after the kernel accepts an independent review. The owner still decides whether to accept the work and authorize any release.

Host-native tools may operate outside kernel enforcement. Missing usage stays unknown. See [known limits](docs/known-limits.md), [receipts](docs/round-receipts.md), [public release scope](docs/public-release.md) and [Windows setup](docs/windows-workbench.md).

[Contribute](CONTRIBUTING.md) · [Report a reproducible issue](https://github.com/Arid-G1FT/ceo-agent-public/issues/new/choose) · [MIT](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
