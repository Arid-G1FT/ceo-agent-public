![CEO Agent: one person can lead an AI team. The panel shows a design example: a user asks to try picking cups, adding to cart and placing a test order, with no real payment and no launch. Each agreed outcome states how it will be checked, and work moves through staffing, delivery, review and acceptance, with the user making the final call.](docs/assets/ceo-agent-hero-en.png)

# CEO Agent Kernel

**One person can lead an AI team.** CEO Agent is a multi-agent workbench for one-person companies and AI-native teams. You say what you want done; CEO staffs the work and explains progress. Agents pick up tasks when their inputs are ready, submit artifacts and evidence, and hand the originals to a separate reviewer. You decide whether to accept the result.

[Follow a task](#follow-a-task) · [Run locally](#run-locally) · [What works today](#what-works-today) · [Host permissions](docs/v2-capability-matrix.md) · [中文首页](README.md)

## Who does what

| You | CEO |
| --- | --- |
| **Define the result.** Who it is for and what they should be able to do | **Organize the work.** Look for better options first; bring in experts only when it helps |
| **Make the calls.** Only on direction, cost, permissions or acceptance | **Explain progress.** Translate dependencies, runs and reviews into business terms |
| **Check it yourself.** Try the page, the feature or the file against what you agreed | **Keep what's useful.** Link your words, approvals and delivered versions. Results stay portable |

The system handles IDs and checksums; people judge the project, the change, its cost and consequences. Work-order numbers can be hidden. Anything that would change your decision, such as real charges or going live, cannot.

## Follow a task

![The local simulator completed a run and attached one artifact and one evidence record. The task is still unverified.](docs/assets/first-review-en.png)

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

## What works today

The first release is in beta preparation. Each of the original ten acceptance items has a passing example, but the examples come from different versions and scenarios and **do not translate into a success rate for new users**.

| Acceptance items | What the evidence shows | Where it stops |
| --- | --- | --- |
| Dynamic team · dependencies | Work split by task; early claims blocked while inputs are missing | Business preconditions still need their own check after review |
| Late/duplicate rejection · rework | Late, duplicate and revoked submissions are compared; a reopened task never treats the old draft as current | Old versions are kept but cannot sign off a new one |
| Delivery versions · first install | Same-name and revised drafts are told apart; an isolated host can create a project and dispatch the first task | A Windows source package and guide exist; dependencies still need installing |
| Autonomous staffing · native team delivery | A model proposed the split and a real worker claimed the task after simulated approval; separate records show execution and independent review of originals | The two records are separate. A first claim only shows someone picked it up |
| Real interruption recovery · trustworthy workbench | Work resumed after a host restart; the workbench locates tasks and review evidence separately | Recovery has limits. Visible evidence can still confuse a newcomer |

This section refers to public snapshot `0f1e9eea`: the 19-step main check passed and the 820-file source package was verified.

## Design direction

From design spec v05, illustrated with a fictional tea shop. **Not implemented**, and it does not change the beta scope.

- **Ask first, then offer options you hadn't considered.** Pick a level from examples: a static page, a clickable mock or a local test shop. Extra ideas sit next to the plan and are not staffed unless you accept them.
- **Progress counts agreed outcomes.** With three agreed outcomes, two verified means 2/3. Splitting, retrying or adding agents adds nothing; missing evidence shows as pending.
- **Point at the result.** You picked two cups and the cart shows one. The note goes back with that version; after the fix you retry the same steps in the same place. Accepting a version does not authorize release or charges.
- **Take results with you.** Source, editable assets, run steps and known limits per delivered version. A next-day bug becomes a repair task linked to the original delivery.
- **Shift checks left.** After a lost quantity in multi-item checkout, similar work checks that the quantity survives from selection to order while it is being built.

The first step to build: find the right result from the main board, try it yourself, request changes, and re-check in the same place.

[Contribute](CONTRIBUTING.md) · [Report a reproducible issue](https://github.com/Arid-G1FT/ceo-agent-public/issues/new/choose) · [MIT](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
