# DSH CEO Agent

## V2 原生模式

DSH每个执行者/Reviewer先调用 `ceo_agent_host` 的 `action=identity,payload={}`。插件从当前 `ToolRunContext.agent.id` 返回原生会话标识；不要用 `lead` 等短名代替。各Agent自己declare/claim/submit/review；插件拒绝冒用其他Agent身份，主Agent不能代Reviewer传输Review。独立调用没有Agent上下文时明确返回UNAVAILABLE，不生成假UUID。身份观测不等于跨进程密码学认证。

默认注册原有 9 项和下述 5 项工作台工具。原有 9 项包括 `ceo_agent_coordinator`、`ceo_agent_host`、状态、项目、任务、执行记录、审批记录、产物和反馈。`coordinator` 和 `host` 接收 action 与 payload（JSON 对象字符串）。旧的 `v2: true` 配置仍兼容，已无需设置。V2 失败直接报告错误，不回退到 Fake 或 Kimi。

`ceo_agent_open_dashboard` 接收项目 UUID，在浏览器打开 120 秒内有效的云工作台链接。链接仍需机主在网页认证，插件不接收管理密钥。`ceo_agent_subscribe_events` 返回本机项目事件增量，用 `next_cursor` 继续。`ceo_agent_get_handoff`、`ceo_agent_pause_project` 和 `ceo_agent_resume_project` 分别读取现有交接、请求暂停和恢复。四个项目工具默认使用本机 Kernel，结果中标明 `authority` 和 `location`。云端项目选择 `target: cloud`。请在 DSH 的当前原生 Agent 会话发起请求。首次读取事件或交接时，机主在原工作台核对请求码、宿主、项目和动作，确认后同一项目的两种读取权限最长可复用 15 分钟。暂停和恢复每次分别确认。在原会话用同一工具、项目、游标和返回的 `request_id` 取回结果。只有 `OK` 附带完成结果。

V2 由当前 DSH 模型担任 chief-of-staff，通过 `ceo_agent_coordinator` 保存对话。调用时将下列字段序列化到 `payload`。

1. 复用当前真实会话映射和线程。首次映射时由 `ceo_agent_host` 的 `identity` 取得身份，再用 `session {harness, provider_session_id}`。`threads {session_id}` 列出现有线程，`thread-read {thread_id}` 读取对话。需要新线程时才用 `thread {session_id, title?}`。需要恢复用户偏好或记忆时，可使用 `profile` 和 `memories`。
2. `send {session_id, thread_id, content, dedupe_key}` 保存用户原话和换行。收到 `SAVED_AWAITING_REPLY` 表示本机已保存这条消息，仍需当前宿主回复。保留回执中的 `message_id`，无需重发。底层 API 状态为 `UNCONFIGURED`。需要核对原话时用 `thread-read`。使用 `respond {message_id, session_id, content, dedupe_key, proposal}` 记录回复，`proposal` 包含 `route`、`reason`、`payload`。同一请求重试沿用原 `dedupe_key`。不同消息分别用不同的键。
3. 普通回答用 `proposal.route=direct_answer` 和空的 `proposal.payload={}`。用 `ceo_agent_projects` 查找并复用已有项目。用户明确需要新项目时，用 `proposal.route=project`，在 `proposal.payload` 中提供 `title`、`goal`，可选 `constraints`、`expected_deliverables`。原需求仍待回复时，登记项目要用原需求的 `message_id`，不要改用后来同意开工那句话的编号。如果原消息已经回复过，不能再次回复它。遇到新消息明确要求按之前的条件建项目，核对原要求，再回复这条新消息。指代不清时先问清楚。项目目标要留住影响交付的业务条件。所有执行者领取任务都能看到 `constraints`。逐项保留读、写、工具联网和对外发送等共同限制。内部交接的具体内容只写进需要它的任务描述，共享字段只说明哪些内容不能对外。交付清单只列用户要的成果，团队内部的核对步骤另记。此步骤登记一份空草稿，省略 `plan`。需要原生分工时再通过 `ceo_agent_host` 的 `plan` 核对并绑定已获批准的范围。

**一次确认如何开工。** 先展示分工和权限。用户仅同意原方案时，确认记录留在宿主对话。只为原需求调用一次 `send`，已保存就复用回执，用对应的 `message_id` 登记草稿。不要再为一句“同意”创建另一条待办。如果用户同时修改了条件，需核对并确认变化后的范围。

**确认每位执行者能看到什么。** 子任务不会自动收到原聊天。把各自需要的事实、适用条件和交付要求放进相应任务的 `description`，不要转发整段对话或无关材料。派发前按同一版开工报告逐项核对。如果用户要求两份不同受众的文稿，请分别写明哪些内容只能出现在内部稿。

原生 Agent Teams 物化节点，Worker 自行 declare、claim、执行、submit，独立的只读 Reviewer 自行 declare、review。`AGENT_SELF_REVIEW` 不能作为 V2 独立验收。

可选本地 L1 诊断：机主通过 DSH 的插件配置设置 `nativeObservations: true` 后，从新建原生会话调用 `ceo_agent_host` 的 `action=l1-native-events,payload={}`。仅观察当前存活 Session 对象的连续提交事件，返回同一会话上一个已结束轮次的事件配对计数（包括失败或未派发的调用，并非实际执行次数）。仅复用宿主公开 `@deepseek-ai/dsh-token-meter/client` 的 `deriveTurnTokenUsage`，将必要的生命周期和用量字段交给其计算，缺少导出、重试不完整、事件矛盾或用量未知时不估算。计量是本机未认证观察；不保存原文、提供方名、模型名或上传历史。未知、断序、未观察到创建、错误来源或当前工具回调无法配对时返回 `UNAVAILABLE`。原生事件并非真实提供方或持久化证明，统计不能用于计费、派工、领取、提交、复核；没有可信席位，正式写入回执明确不可用。旧插件运行和审批链路保持不变。

`ceo_agent_status` 的 `provider` 仅反映旧版 Kimi Code CLI 的账本。请在 DSH 中核对当前模型额度和费用。当前会话和各 Worker 的模型由 DSH 决定，Kernel 不选模型。`identity` 只观测原生 Agent 身份，不证明实际模型；有 DSH 运行回执才可确认，若不可得则标未验证。

合同见工程 `docs/v2-contracts.md` 和 `packages/contracts/v2.py`。Codex插件Skill的V2流程同样适用于DSH，但填写实际harness=dsh及原生session/agent回执；不可编造、不可用Codex模型替代DSH产物。权限PARTIAL/NATIVE_UNGOVERNED；用量不可得UNAVAILABLE。本机消息接口在 `503 UNCONFIGURED` 中给出匹配的线程与消息编号时，DSH 才将其显示为已保存、待回复。其他错误仍按原样报告。当前宿主负责 `respond`，不自动改用独立 Kimi。

从源码树运行时，插件根据自身位置定位工程根。安装到宿主目录或其他仓外位置时，在启动 DSH 前设置 `CEO_AGENT_HOME` 指向完整工程根。可用 `CEO_AGENT_PYTHON` 指定 Python 解释器。

在插件目录运行 `npm ci` 安装锁定的开发依赖，再运行 `npm test` 执行 Node 测试。

刷新仅用宿主官方插件机制。工程源变更后须新会话核对V2工具。Cordis Native传输测试与真实DSH模型/团队验收分开记录。所有自动结论未经人工抽验。

## V1 兼容流程（不作为V2宿主验收）

只有显式设置 `config.legacy: true`（布尔值）才额外注册旧的项目创建、计划、执行和评审工具。不要在正常 DSH 会话启用。兼容模式不会替换 V2 入口，也不会为 V2 自动回退。

运行前启动本机 CEO Agent 服务。默认 API 为 `http://127.0.0.1:8000`，仅允许回环地址。

### V1 兼容模式的任务闭环

1. 创建项目并生成计划。
2. 用 `ceo_agent_run_task` 执行单个任务，或用 `ceo_agent_run_ready` 并发执行当前 READY 且依赖已满足的任务。
3. 用 `ceo_agent_artifacts` 查询交付物，再通过 `ceo_agent_add_evidence` 把交付物附加为执行证据。
4. 用 `ceo_agent_submit_review` 提交不调用模型的 `AGENT_SELF_REVIEW`；没有阻塞性发现时，任务转为 `DONE`，下游 join barrier 随即解除。
5. 用 `ceo_agent_tasks` 和 `ceo_agent_attempt` 自查任务状态、证据与评审详情。全部任务完成且无待审批决策后，项目转为 `COMPLETED` 并记录一次 `PROJECT_COMPLETED` 事件。

执行工具默认使用 Fake，不消耗模型额度；只有显式选择 `kimi` 才进行真实执行。`ceo_agent_auto_review` 会真实调用 Kimi 独立评审并消耗模型额度，调用前必须已有证据且尚未最终评审。每个 attempt 只能最终评审一次；阻塞后必须重新执行新 attempt，不能覆盖旧评审。重复附加同一交付物会返回已有证据；没有 READY 任务时返回空集。所有 AI 结论均附加“未经人工抽验”，不提供人工批准入口。业务审批仍须在 CEO Agent 控制台完成。

## Ordinary L1 native activation (opt-in per new project)

**先看本次使用的模型。** 普通 L1 使用 DSH 当前选择的模型。沟通分工就可能消耗额度，开工后起草与复核还可能分别计费。工单禁止联网约束的是执行工具。选用远程模型时，任务所需的内容仍可能发往模型服务。无法核实模型或费用时请明确说明，并在 DSH 中核对。`identity` 只能核对会话身份。上面的 Fake 模式仅适用于 V1 兼容工具。

先在对话中列出岗位、依赖、独立复核、使用的宿主与模型、工作目录、读写范围和可能消耗的额度。在这次分工核对中，对有条件的后项逐前件列明开工条件原句、谁独审、接收角色及后项任务，以及接收哪一份原件或只传开工信号。没有额外条件的前件写明等前项完成。

有条件的工单默认只传开工信号。原话同时明确接收角色和具体原件，且原件能对应到单一前件时，按原话交该件。比如「请把 report.txt 交给撰稿组。」若文件出自唯一前件且撰稿组能唯一对应接收角色及任务，只交这一份。没点名、否定交接、含糊或互相冲突时只传开工信号。

用户明确写出的开工前提必须在普通文字后项登记为 `start_conditions`，以直接前件对应完整原句，并在前件与后项的描述中引用整句。有条件时，仅对原话明确授权的交接填写 `reviewed_inputs`。普通无条件工单未限定原件时，后项可读取前件全部原件。需要本人批准的事项仍由用户决定。

用户说「请把 report.txt 只交给撰稿组。」时，其他组即使依赖同一前件，也不能直接领取这份原件或通过附件接收。该前件的其他文件仍按各自的分工交接。若分工中的接收人和原话不符，先更正分工，保留原有审批。用户说「不用等核验完成后再写」时，不要把这句登记成开工条件。

仅同意制定方案时，保留草稿并等待答复。用户明确批准开工范围后，才可提交 `plan`。这会冻结分工并启用项目。

For an approved text-only project, reuse a verified tool receipt for this same live DSH root and current model if it declares only `text` and supports subagents. For a first declaration, call `ceo_agent_host` with action `declare-text-root` and payload `{}` from the live ordinary DSH root. It observes the session, model selection and delegation service, declares only `text`, and returns a `capability_id`. Use it as `root_capability_id`. Omit `dispatch_workspace` and keep the charter's read and write lists empty with network set to `deny`. The scope applies to Kernel work orders. Existing tools in the host conversation stay available. This declaration neither approves a plan nor starts a worker. On HTTP 409, keep the draft and explain the conflict. Never change the identity or expand permissions to force a retry. If a later project needs files, confirm the new scope with the user and use a separate live root with the full `declare` contract. The text-only registration stays unchanged.

At the existing local kickoff, declare the real coordinator root first, then the owner-approved ordinary host plan can include its `root_capability_id` and, for native file work, the exact canonical absolute `dispatch_workspace`. These fields do not replace protected engineering planning or native admission. They express the ordinary local single-user operator's project binding, not a cryptographic owner receipt.

Before binding, check the actual scope with the operator. The root declaration, worker and reviewer permissions, and any explicit worker tool list need `text`. For file work the root and worker also need `files`. Choose only approved workspace-relative paths in `charter.read` and `charter.write`. Check that each authorized destination directory already exists before kickoff. For example, writing `deliveries/summary.txt` requires an existing `deliveries` directory. If the directory is missing, pause and explain what needs to be prepared. Listing host API names or labels such as `read:materials` does not grant file access.

Assign work to non-root workers. Starting at the worker’s parent, walk up to the first group with active `independent_reviewer` roles. Count those roles before checking permissions. Stay within that group and choose a read-only reviewer with `text` permission. The Kernel selects a sole reviewer automatically. With multiple reviewers, show who will check each task before asking for approval, even when only one has suitable permissions. Set each task's `reviewer` to the approved node key, for example `"reviewer": "proofreader-a"`. For a plan with explicit kickoff conditions, verify the actual assignments against the `plan` receipt as described below. Ask for clarification if any pairing is unclear. The coordinator and the independent reviewer do not take standalone tasks. If validation rejects the plan, correct it in the same project draft before kickoff. Keep permissions within the previously authorized limits.

For independent text drafts with different readers, show which original facts each writer and reviewer may receive as part of the kickoff conversation. The coordinator must have registered the project from the user's original request. In the plan, use a short deliverable name taken verbatim from that request as the task title. Replace the free-form description with selected passages, for example `"description": {"excerpts": ["The west entrance opens at 9."]}`. Choose a title and passages that each occur once in the original. The Kernel checks the source and combines overlapping passages in their original order. Check the resulting instructions in the `plan` receipt. This option is for tasks without file access or upstream inputs.

Check each selection, role description and shared constraint before dispatch. A source match establishes where the text came from. The person approving the plan decides who may see it. Keep facts for other audiences out of examples and shared fields. Ordinary string descriptions continue to work without this source check.

In that same live native root, call `ceo_agent_host` with `action=dispatch-next,payload={"project_id":"..."}`. The Kernel selects an eligible worker task or an independent review, reserves one activation, and the plugin uses the stock spawn API. The returned native child must be observed before its own declaration/claim or review. Repeated calls cannot recreate the same reservation; incomplete observation stays held for reconciliation. Call again on native completion to advance eligible work.

The child uses the existing work-order lease and charter; native file tools are constrained to the bound workspace and permitted paths, and the independent reviewer cannot write. This is model-facing ordinary L1 control, not verified OS/network isolation or a private SDK seat. Other existing projects are unchanged. Unsupported managed routes, stronger native proof requirements, ambiguous reviewer assignment, or changed project scope receive no automatic creation.

独审须有直接证据，且整份报告为 `PASSED`、没有未核实项和阻断性发现，才可附 `confirmed_conditions`。退回报告、证据不足或有阻断性发现时，省略该字段并照实提交评审结论、发现和未核实项。

### 暂停、核对与补证

新协议下，`STARTED` 说明内核已记录子会话的启动。若 `model_step` 为 `PAUSED`，负责人立即收到回执，原子会话暂不请求模型。待用户明确恢复且项目和系统均可执行，适配器用原项目、派发、子会话和消息编号核对同一次启动。`READY` 只反映观察时的状态。取消等待、根或子会话失效、回执不明时，不放行。不要自动恢复、重派或轮询派工。

请将本机插件与内核一起更新。每次消费模型流之前，适配器以原派发和消息编号登记一次发送，收到匹配的代次和编号才能进入。登记不证明已发请求。项目或系统先暂停成功时，原子会话保留等待。若发送登记先成功，暂停返回 HTTP 409，暂停尚未生效。收到下游首个事件或流已关闭后，适配器结束本次登记。请重新请求暂停并核对结果。

若关闭回执丢失，适配器只重试同一条关闭。仍未确认时，由原根会话用原项目和派发编号调用一次 `dispatch-next {project_id,reconcile_dispatch_id}`。`SEND_CLOSED` 只说明这次登记已关闭，不会重发。Windows 本机 SQLite 模式下，同一内核进程也可在下次请求暂停时核对登记时的宿主进程和创建时间，确认该宿主已退出后解除占用。若内核已重启、宿主身份无法核实或平台不支持核对，登记可能继续阻止暂停。保留派发编号与原宿主日志，由运维核实原进程和发送结果，核对同一次登记的关闭回执。不得以等待超时认定未发送，也不要删除记录或替换工单。

若预检前根会话重载，保留 `START_CHECK_UNCONFIRMED` 中的 `dispatch_id`。仅由同一项目当前活跃的原根会话使用新调用编号单独请求 `dispatch-next {project_id,reconcile_dispatch_id}`，填入原派发编号。该请求只核对，不开工。失效的根会话不代报。启动结果不明时不得重派。

补证和撤回只针对指定报告。按原授权在原会话、原线程用 `send` 登记用户完整原话，带上 `inspection_for={project_id,task_id,attempt_id,review_id}`。上一轮仍在执行或待独审时，保留登记，告知用户正在等待，不立即发 `recheck`。该轮结束或发生版本冲突时，重新核对最近通过独审的报告。报告未变、补证仍为最新且未使用、原授权仍有效时，使用原 `message_id` 和完整原文申请重验。报告换版后禁止改绑旧消息、替换编号或自动重发。若仍需核验，说明原因并请用户针对新报告重新补证。仅在授权覆盖时，按新报告身份和新 `dedupe_key` 定向登记新原话，用新 `message_id` 申请重验。

回执的 `follow_up` 中若有 `UNANSWERED`，按 `collaboration_id` 避免重复提醒。负责人可向用户说明哪两项任务之间的问题暂未回答，并跟进处理。不要自动采纳、转交子会话或重复提问。保留原有审批要求，不另加本人审批。

## Versioned kickoff report (V2)

After planning, call `ceo_agent_host` with action `kickoff-report` and
payload `{"project_id":"<id>"}`. It returns report metadata and a local URL.
Present the URL and revision before dispatch. The call is read-only.
Use the V2 host path for native DSH work; do not substitute Fake or Kimi.

先核对 `plan` 回执的 `kickoff_report.revision` 与 `kickoff-report` 回执的 `revision` 是否一致。对有开工条件的计划，用 `plan` 回执的 `tasks[]` 逐前件核对开工条件登记和原句、接收任务、指定原件或仅传信号。用后项的 `node_id` 和前件的 `reviewer_node_id`，在 `nodes[]` 按 `node_id` 查接收角色和实际独审，包括内核自动选出的独审。逐项对照已经确认的分工。条件未登记、所需明细缺失、版本或分工不一致、无法核实或原批准覆盖不全时，停止派工并说明差异。原批准仍有效且覆盖该版本的完整范围时，无需重复询问。

## 在当前聊天查看一份已复核定稿

在原负责人所在的 DSH 桌面聊天里，明确指定要看的稿件，例如「请在当前聊天给我《出发提醒》的定稿全文」。同名时先按任务和原件编号确认要哪一份。只有摘要或卡片时，正文还没有交付。

1. 核对卡片上的项目、任务、文件名和版本。展开「原件编号」可看到完整编号。
2. 点击「在当前聊天查看这份定稿全文」。对照本机 CEO Agent 确认窗口中的原件编号、版本和本次核对码。一致后再用 Windows Hello 验证。凡是未主动请求、信息不一致或无法核实，都请取消。
3. 正文仅在当前卡片临时显示。离开聊天后如需再次查看，请重新请求。查看不会签收、发布或启动下一轮。

此功能需要已绑定的普通 L1 项目、具有文字权限的原负责人、支持定稿卡片的桌面宿主和已配置本人确认程序的本机 Windows 服务。每张卡片只对应一份当前独立复核通过的 UTF-8 文字原件。即使任务可以编辑文件，卡片也只取回已提交的指定原件，不读取工作区文件。五分钟未打开、取消、改版或失去连接后，请重新核实版本并请求新卡片。没有通过核验时，不用旧稿或摘要代替。

原负责人仅在用户明确提出上述要求后使用 `ceo_agent_host` 的 `chat-final` 动作，传入 `project_id`、`task_id`、`artifact_id` 和字符串 `version`。返回的 `AWAITING_OWNER` 表示等待用户选择。此动作不会把正文写进模型的工具结果或聊天历史。
