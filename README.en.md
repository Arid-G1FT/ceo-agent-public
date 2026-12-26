# CEO Agent Kernel

**Give a team of agents one goal. Follow the work orders to the evidence.** Agents pick up tasks when their inputs are ready, submit artifacts and evidence, and hand the originals to a separate reviewer.

[Follow a task](#follow-a-task) · [Run locally](#run-locally) · [Host permissions](docs/v2-capability-matrix.md) · [中文首页](README.md)

![The local simulator completed a run and attached one artifact and one evidence record. The task is still unverified.](docs/assets/first-review-en.png)

## Follow a task

Ask for a one-page release risk brief. Login has been retested. Export is still pending. Use fictional tickets only, with no publication or messages.

One agent checks goals and limits, another compares risks, and a third assembles the brief from their work. The first simulated run produces one artifact and one evidence record. Its status is still **unverified**. The [V2 workflow](docs/how-it-works.md) requires an independent review of the original work.

[![A separate five-task local run. The final check needs the font self-test results and a priority order for drawing missing characters.](docs/assets/task-dependencies.png)](docs/assets/task-dependencies.png)

Open **团队 → 工单顺序** to trace dependencies. This [workbench view](https://github.com/Arid-G1FT/ceo-agent-public/pull/41) shows an isolated local run with synthetic inputs. All five tasks passed the scripted checks. User acceptance is a separate step.

## Run locally

Use a new Windows PowerShell checkout with Git, Python 3.11+ and Node.js 24+. Downloads require a network connection. The simulator needs no model key. Start in a clean shell without inherited database or `CEO_AGENT_*` settings and use a disposable local database. Startup may migrate the connected database, recover unfinished tasks and check due schedules.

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

Open [New project](http://127.0.0.1:7100/projects/new). Ask for a one-page release risk brief based on two fictional tickets. Mark login as retested and export as pending. Prohibit publication and messaging.

1. Choose **创建项目** and **生成多角色计划**. The plan contains two research tasks and a brief that depends on both.
2. In **工单**, select the first task and choose **模拟执行** once. Wait for **第 1 次执行** to show **执行已结束**. If no record appears, refresh before taking any further action.
3. Choose **校验并附证据**. Look for one artifact and one evidence record. The task remains unverified. Stop here and press Ctrl+C in the terminal.

After confirmation, parallel execution, Kimi execution and Kimi review can send task and file contents to the provider and incur charges. Stick to the simulator for this example.

<details>
<summary>Optional offline scoring example</summary>

```powershell
.\.venv\Scripts\python.exe -m services.control_plane.learning_bridge score examples/learning/public-work-triage-v1.json
```

Both policies score 3/4 on the public synthetic holdout, so the candidate is `NOT_PROMOTED`. [How scoring works](docs/typed-learning-evaluation.md)

</details>

## What counts as done?

An attempt can finish before a task passes review. In V2, `SUBMITTED` is the status of an attempt whose result has been submitted. The task remains `UNVERIFIED`. `DONE` is the task status after the kernel accepts an independent review. The owner still decides whether to accept the work and authorize any release.

Host-native tools may operate outside kernel enforcement. Missing usage stays unknown. See [known limits](docs/known-limits.md), [receipts](docs/round-receipts.md), [public release scope](docs/public-release.md) and [Windows setup](docs/windows-workbench.md).

[Contribute](CONTRIBUTING.md) · [Report a reproducible issue](https://github.com/Arid-G1FT/ceo-agent-public/issues/new/choose) · [MIT](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
