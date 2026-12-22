"""Specialty assignments arrive only through the manager's independently reviewed native result."""
import json
from pathlib import PureWindowsPath
from typing import Annotated

from pydantic import Field, TypeAdapter

from services.control_plane import governance, native_reconnect
from packages.contracts.schemas import new_id
from services.control_plane.host_common import fingerprint, get, reject_secret
from . import case_for, persist, require
from .contracts import Form, Text


Slot = Annotated[int, Field(strict=True, ge=1, le=48)]


class Work(Form):
    slot: Slot
    title: Text
    mission: Text
    acceptance: Text
    files: list[Text] = Field(min_length=1, max_length=32)
    after: list[Slot] = Field(default_factory=list, max_length=47)


def branches(state):
    work = state.get("engineering", {})
    original = work.get("iteration", {}).get("branches", [])
    link = native_reconnect.current(state) or {}
    if not original or not link.get("mission_recovery"):
        return original
    seats = dict(zip(work["succession"]["actors"], link["actors"], strict=True))
    return [dict(b, manager=seats[b["manager"]], workers=[seats[k] for k in b["workers"]]) for b in original]


def names(state):
    result = {}
    for branch in branches(state):
        title = branch["title"]
        result[branch["manager"]] = title + "负责人"
        for i, actor in enumerate(branch["workers"], 1):
            result[actor] = f"{title} Worker {i}"
    return result


def handoff(state, nodes, tasks, assignments):
    """The root may propose only specialty missions. It cannot pre-author a single Worker order."""
    roots = [n for n in nodes.values() if n.parent is None]
    # The reviewed plan always names the original authors, even after a new execution channel.
    lanes = state["engineering"]["iteration"]["branches"]
    ids = {l["key"] for l in lanes}
    require(lanes and len(roots) == 1 and roots[0].profile == "router" and len(ids) == len(lanes)
            and nodes.keys() == ids | {roots[0].key} and tasks.keys() == assignments.keys() == ids,
            "one approved mission per specialty required")
    for lane in lanes:
        key = lane["key"]
        n, t, a = nodes[key], tasks[key], assignments[key]
        require(n.profile == "project_manager" and n.parent == roots[0].key and "files" in n.permissions
                and t.node == key and not t.dependencies and a["receiver"] == lane["manager"]
                and a["continuing"] and a["directions"] and t.charter and t.charter.tools == ["text"]
                and not t.charter.read and not t.charter.write and not t.charter.require
                and t.charter.harness == "codex" and t.charter.network == "deny",
                "specialty lead must own a text-only mission with an adopted design", 403)


def charter(read, write):
    return governance.Charter(read=read, write=write, tools=["text", "files"], harness="codex",
                             network="deny", require=list(governance.NATIVE[:3])).model_dump()


def children(state, author, split):
    lane = next((l for l in branches(state) if l["manager"] == author), None)
    require(lane, "only the assigned lead may delegate", 403)
    reject_secret(split)
    work = TypeAdapter(list[Work]).validate_python(split)
    require(lane["minimum"] <= len(work) <= len(lane["workers"]), "outside approved staffing range", 403)
    iteration = state["engineering"]["iteration"]
    base = iteration["workspace"]
    prefix = f"{base}/{lane['key']}/"
    result, seen, writers = [], set(), set()
    for item in work:
        require(item.slot <= len(lane["workers"]) and item.slot not in seen
                and len(set(item.after)) == len(item.after) and set(item.after) <= seen,
                "use distinct approved slots and only earlier dependencies")
        seen.add(item.slot)
        files = []
        for path in item.files:
            parts = governance.safe_parts(path)
            require(len(prefix + path) <= 500 and not any(
                p.startswith(".") or "~" in p or len(p.encode("utf-16-le")) > 510 for p in parts),
                "unsupported output path", 403)
            target = PureWindowsPath(prefix + path)
            require(not any(target.is_relative_to(p) or p.is_relative_to(target) for p in writers),
                    "overlapping output paths", 403)
            writers.add(target)
            files.append(prefix + path)
        result.append({**item.model_dump(), "charter": charter([base, *iteration["sources"]], files),
                       "receiver": lane["workers"][item.slot - 1]})
    return result


def assignment(state, tid):
    if not branches(state):
        return {}
    branch = state["engineering"].get("delegated", {}).get(tid)
    if branch:
        return branch
    return {"kind": "mission", "manager": state["bindings"][tid]["handoff"]["receiver"]}


def mission_result(state, actor, answer):
    require(answer.keys() == {"action", "summary", "split"} and answer["action"] == "submit",
            "submit the specialty split, not a checklist")
    children(state, actor, answer["split"])
    return [{"name": "assignment.json", "statement": "负责人本人提交的拆单与文件分工，未经人工抽验",
             "content": json.dumps(answer["split"], ensure_ascii=False, separators=(",", ":"))}]


def split_history(work):
    history = work.get("development_history") or {}
    return work.get("dispatch_history") or history.get("prior_stage", {}).get("development_history") or history


def _split(db, state, tid, author):
    """Verify the private channel, accepted original and the ordered slots before issuing work."""
    task = get(db, "tasks", tid)
    aid = task["attempt_ids"][-1]
    final = get(db, "attempts", aid)
    current = author
    work = state["engineering"]
    if history := split_history(work):
        # Read the sealed original as its actual author. Only future duties moved to new seats.
        original = history["link"] or work["succession"]
        author = original["actors"][native_reconnect.current(state)["actors"].index(current)]
        require(state["bindings"][tid] == history["bindings"][tid], "accepted assignment changed", 403)
    require(task["status"] == "DONE" and final["capability_id"] == author and len(final["artifact_ids"]) == 1,
            "missing manager acceptance", 403)
    source, item, data = governance.reviewed(db, final["artifact_ids"][0], state["project_id"])
    require(source["task_id"] == tid and item["name"] == "assignment.json", "missing original split", 403)
    split = json.loads(data)
    turns = [t for t in state["engineering"]["execution"] if t["attempt"] == aid and
             t.get("action") == "submit" and t["status"] == "APPLIED"]
    require(len(turns) == 1 and turns[0]["actor"] == author and turns[0]["task"] == tid,
            "unattributed specialty split", 403)
    turn = turns[0]
    stored = db.list("host_results", "dedupe_key", f"{aid}:{turn['key']}")
    require(len(stored) == 1 and turn["reply"] == fingerprint(dict(action="submit", split=split,
            summary=stored[0]["result"]["summary"])), "split does not match native submission", 403)
    return children(state, current, split), item["artifact_id"]


def _expand(db, state, mission, lane, manager):
    from services.control_plane import host
    from . import delivery

    pid, tid = state["project_id"], mission["task_id"]
    items, artifact = _split(db, state, tid, manager)
    scope = state["bindings"][tid]["handoff"]
    budget = db.list("responsibility_contracts", "node_id", mission["node_id"])[-1]["budget_limit"]
    root = host.NodeProposal(key="manager", profile="project_manager", title=lane["title"],
                             mission=lane["brief"], reason="approved specialty", permissions=["text", "files"])
    nodes, orders, recipients, metadata = [root], [], {}, {}
    for item in items:
        key = str(item["slot"])
        node = host.NodeProposal(key=key, parent=root.key, title=item["title"], profile="workflow_worker",
                                 mission=item["mission"], reason="split " + artifact,
                                 permissions=["text", "files"], budget=budget, acceptance=[item["acceptance"]])
        nodes.append(node)
        orders.append(host.TaskProposal(key=key, node=key, title=node.title, description=node.mission,
                      charter=item["charter"], dependencies=[str(n) for n in item["after"]]))
        recipients[key] = item["receiver"]
        metadata[key] = dict(kind="worker", slot=item["slot"])
    text = governance.Charter(tools=["text"], harness="codex")
    orders.append(host.TaskProposal(key="accept", node=root.key, title=lane["title"] + "专业验收",
                  description="读取本组全部已独审工单的交付、测试与原件，核对定稿、跨专业接口和未覆盖项后汇报。",
                  dependencies=list(recipients), charter=text))
    recipients["accept"] = manager
    metadata["accept"] = dict(kind="acceptance")
    graph = host.PlanProposal(nodes=nodes, tasks=orders)
    definitions, _ = host.validate_plan(graph)
    ids = {root.key: mission["node_id"], **{n.key: new_id() for n in nodes[1:]}}
    keys = {t.key: new_id() for t in orders}
    # Add the pre-existing, independently accepted parent only after checking the inner DAG.
    keys["mission"] = tid
    for order in orders[:-1]:
        order.dependencies.insert(0, "mission")
    new_nodes, contracts, tasks = host._materialize(db, pid, nodes[1:], orders, definitions, ids, keys)
    activation = state["activation"]
    activation["nodes"].extend(new_nodes)
    activation["contracts"].extend(contracts)
    work = state["engineering"]
    for task, order in zip(tasks, orders, strict=True):
        actor = recipients[order.key]
        info = dict(**metadata[order.key], manager=manager, parent_task=tid, artifact=artifact,
                    branch=lane["key"])
        delegated = dict(receiver=actor, directions=scope["directions"], handoff=order.description,
                         continuing=actor == manager, delegation=info)
        bound = delivery.bind(db, state, task, delegated, state["decision"], 1)
        activation["tasks"].append(bound)
        work.setdefault("delegated", {})[bound["task_id"]] = info
    return keys["accept"]


def _join(db, state, leads):
    """The nominated integration lead submits a final report, still subject to independent review."""
    from services.control_plane import host
    from . import delivery
    lane = branches(state)[0]
    manager = lane["manager"]
    pid = state["project_id"]
    parent = next(t for t in state["activation"]["tasks"] if assignment(state, t["task_id"])["kind"] == "mission"
                  and state["bindings"][t["task_id"]]["handoff"]["receiver"] == manager)
    task = host.TaskProposal(key="join", node="lead", title="跨专业集成验收",
        description="按各组验收原件与根协调者的本轮联调实测记录核对成果、未覆盖项和剩余风险，提交集成报告。",
        dependencies=[b["key"] for b in branches(state)], charter=governance.Charter(tools=["text"], harness="codex"))
    approved = host.PlanProposal.model_validate(delivery.checked(db, state)["plan"])
    lead = next(n for n in approved.nodes if n.key == lane["key"])
    _, _, tasks = host._materialize(db, pid, [], [task], {"lead": lead}, {"lead": parent["node_id"]},
                                    {**leads, "join": new_id()})
    info = dict(kind="integration", manager=manager, parent_task=parent["task_id"])
    handoff = dict(receiver=manager, directions=list(delivery.checked(db, state)["decisions"]),
                   handoff=task.description, continuing=True, delegation=info)
    bound = delivery.bind(db, state, tasks[0], handoff, state["decision"], 1)
    state["activation"]["tasks"].append(bound)
    state["engineering"]["delegated"][bound["task_id"]] = info


def _sealed(db, state, task, name):
    aid = task["attempt_ids"][-1]
    attempt = get(db, "attempts", aid)
    items = [k for k in attempt["artifact_ids"] if get(db, "artifacts", k)["name"] == name]
    require(len(items) == 1, "one delivery manifest required", 403)
    original, item, data = governance.reviewed(db, items[0], state["project_id"])
    require(original["task_id"] == task["task_id"] and item["attempt_id"] == aid,
            "foreign delivery manifest", 403)
    return item["artifact_id"], json.loads(data)


def retained(work, tid):
    return (tid in work.get("development_history", {}).get("frozen", []) and tid != work.get("development_return")
            and tid != work.get("execution_link", {}).get("correction", {}).get("task"))


def inventory(db, state):
    """Re-check every original Worker delivery at submission and inside the final review transaction."""
    from fastapi import HTTPException
    from services.control_plane.native_files import verify_files
    from . import delivery
    work = state["engineering"]
    records = {}
    gates = work.get("acceptance_orders", {})
    require(set(gates) == {b["key"] for b in branches(state)}, "missing specialty acceptance", 403)
    for branch in branches(state):
        gate = get(db, "tasks", gates[branch["key"]])
        manager = branch["manager"]
        parent = assignment(state, gate["task_id"])["parent_task"]
        split, _ = _split(db, state, parent, manager)
        workers = {s["receiver"] for s in split}
        require(gate["status"] == "DONE" and len(gate["dependencies"]) == len(workers),
                "specialty acceptance incomplete", 403)
        for tid in gate["dependencies"]:
            info = assignment(state, tid)
            worker = state["bindings"][tid]["handoff"]["receiver"]
            slot, lead = worker, info["manager"]
            if retained(work, tid) or work.get("seat_links"):
                from services.control_plane.native_receipt import execution_channel
                original = execution_channel(work, tid)
                seats = dict(zip(original["actors"], native_reconnect.current(state)["actors"], strict=True))
                slot, lead = seats[worker], seats[lead]
            require(info["kind"] == "worker" and lead == manager and info["parent_task"] == parent
                    and slot in workers and tid not in records, "unaccounted worker", 403)
            workers.remove(slot)
            task = get(db, "tasks", tid)
            delivery.authority(db, task, worker)
            try:
                artifact, expected = _sealed(db, state, task, "kernel-files.json")
                files, _ = verify_files(db, state, tid, task["attempt_ids"][-1])
                require(files == expected and set(files) == set(task["charter_spec"]["write"]),
                        "incomplete original manifest", 403)
            except (HTTPException, OSError, ValueError):
                raise HTTPException(409, f"delivery changed or missing on {branch['key']} order {tid}") from None
            records[tid] = dict(branch=branch["key"], worker=worker, artifact=artifact, files=len(files),
                                digest=fingerprint(files))
    return records


def on_accepted(db, task, attempt, review):
    """Called inside the review transaction, before the project completion check."""
    state = case_for(db, task["project_id"])
    if not state or not branches(state):
        return
    tid = task["task_id"]
    info = assignment(state, tid)
    if info["kind"] == "integration":
        _, accepted = _sealed(db, state, task, "kernel-deliveries.json")
        require(inventory(db, state) == accepted, "integrated delivery has changed", 403)
    if info["kind"] != "mission":
        return
    manager = info["manager"]
    lane = next(l for l in branches(state) if l["manager"] == manager)
    work = state["engineering"]
    gates = work.setdefault("acceptance_orders", {})
    require(lane["key"] not in gates and review["conclusion"] == "PASSED" and
            review["reviewer_id"] == native_reconnect.roles(state)["reviewer"] and attempt["capability_id"] == manager,
            "unverified or repeated delegation", 403)
    gates[lane["key"]] = _expand(db, state, task, lane, manager)
    if len(gates) == len(branches(state)):
        _join(db, state, gates)
    persist(db, state, "WORKBENCH_UPDATED", operation="delegate", parent_task=tid,
            manager=manager, review=review["review_id"], orders=[
                t for t, child in work["delegated"].items() if child["parent_task"] == tid])


def verify(db, state, task):
    """Child authorities must narrow the accepted manager's scope and exact write set."""
    tid, pid = task["task_id"], state["project_id"]
    if state["engineering"].get("seat_links"):
        from services.control_plane.native_seat_history import as_assigned
        state = as_assigned(state, tid)
    link = state["engineering"].get("execution_link", {})
    if link.get("correction") and tid in link["frozen"]:
        from services.control_plane.native_development_recovery import former
        state = former(state, "correction_history")
    while retained(state["engineering"], tid):
        history = state["engineering"]["development_history"]
        from services.control_plane.native_development_recovery import former
        require(state["bindings"][tid] == history["bindings"][tid], "changed frozen receiver", 403)
        state = former(state, "development_history")
    info = assignment(state, tid)
    binding = state["bindings"][tid]["handoff"]
    work = state["engineering"]
    require(work["receipt"]["iteration"] == work["iteration"] and binding["version"] == 1
            and work["receipt"]["expires_at"] == state["spec"]["expires_at"]
            and work["receipt"]["proposal"] == state["proposal"], "changed delegation scope", 403)
    if info["kind"] == "mission":
        require("delegation" not in binding and not task["charter_spec"]["write"], "invalid manager assignment")
        return
    require(binding.get("delegation") == info and task["project_id"] == pid, "missing delegation stamp", 403)
    if info["kind"] == "integration":
        require(binding["receiver"] == branches(state)[0]["manager"] and not task["charter_spec"]["write"]
                and set(task["dependencies"]) == set(work["acceptance_orders"].values()),
                "changed integration order", 403)
        return
    manager, parent = info["manager"], info["parent_task"]
    items, artifact = _split(db, state, parent, manager)
    require(artifact == info["artifact"], "wrong split artifact", 403)
    if info["kind"] == "worker":
        item = next((x for x in items if x["slot"] == info["slot"]), None)
        require(item and item["receiver"] == binding["receiver"] and item["charter"] == task["charter_spec"]
                and item["mission"] == task["description"] and parent in task["dependencies"],
                "child exceeds original split", 403)
    else:
        require(info["kind"] == "acceptance" and binding["receiver"] == manager
                and not task["charter_spec"]["write"], "wrong professional acceptance", 403)


def approved_brief(state, tid):
    """Only the selected specialty's owner-approved source, never the roster or other lanes."""
    work = state["engineering"]
    info = assignment(state, tid)
    receipt = work["receipt"]
    require(info.get("kind") == "worker" and receipt.get("iteration") == work["iteration"],
            "missing approved specialty brief", 403)
    lane = next(b for b in receipt["iteration"]["branches"] if b["key"] == info["branch"])
    return {"approval": receipt["digest"], "key": lane["key"], "text": lane["brief"],
            "source": "机主批准记录 iteration.branches 中本专业的 brief 原文。资料不扩大工单写入范围。"}


def describe(db, state, row, packet, *, review=False):
    from . import design
    info = assignment(state, row["task_id"])
    iteration = state["engineering"]["iteration"]
    if retained(state["engineering"], row["task_id"]):
        lane = next(l for l in branches(state) if l["key"] == info["branch"])
    else:
        lane = next(l for l in branches(state) if l["manager"] == info["manager"])
    packet.update(responsibility=info["kind"], branch=lane["title"], iteration=iteration["id"])
    if info["kind"] == "worker":
        from services.control_plane.native_development_recovery import continuation
        packet["approved_brief"] = approved_brief(state, row["task_id"])
        if record := continuation(db, state, row["task_id"]):
            packet["continuation"] = record
            if not review and "only_write" in record:
                packet["paths"]["write"] = [record["only_write"]]
    if review or row["phase"] in ("DISPATCHED", "RETURNED") or info["kind"] == "mission":
        designs = design.adopted(db, state)
        chosen = set(row["directions"]) if review else set(designs)
        packet["designs"] = {d["role"]: d["design"] for rid, d in designs.items() if rid in chosen}
        if review:
            # The full signed designs for this work order plus the cross-specialty contracts,
            # not unrelated teams' complete source/design history.
            packet["interfaces"] = {d["role"]: {k: d["design"][k] for k in ("contract", "dependency")}
                                    for rid, d in designs.items() if rid not in chosen}
        packet["shared"] = {"read_only": list(iteration["sources"]), "workspace": iteration["workspace"],
                            "teams": [l["key"] for l in branches(state)]}
    if review:
        packet.update(scope=state["engineering"]["scope"], design_ids=row["directions"],
            review_policy="核对专业设计、接口、职责和提交原件。拆单须落实实现、文件责任及验收，不能只列验证清单。"
                          "开发须有实际变更，专业验收须核对下游原件，集成须引用根协调者本轮实测。不得代签。")
        return
    if info["kind"] == "mission":
        packet["delegation"] = {
            "brief": lane["brief"], "minimum": lane["minimum"], "maximum": len(lane["workers"]),
            "write_prefix": iteration["workspace"] + "/" + lane["key"] + "/",
            "policy": "本人负责设计任务边界、人员数量、文件、依赖、验证和接口。可先问其他负责人对齐接口。"
                      "下游仅在独立复核通过后派发，文件名单互斥，每人列出的文件都必须交付。"}
        if row["phase"] == "RUNNING":
            packet["action"] = (
                "提交本人拟定的待审文字分工方案，禁止直接派单。独审通过后仅由 Kernel 自动派单。"
                "顶层仅 action=submit、summary 字符串、split 数组。每项 {slot:从1开始的整数席号,"
                "title:标题,mission:清晰的实现目标及接口,acceptance:验收要求字符串,files:相对 write_prefix 的文件名数组,"
                "after:依赖的已列出席号整数数组}。每席一单，人数自定须在范围内。不得直接做下级实现。")
    elif info["kind"] == "worker":
        packet["constraints"] = (
            "你本人通过工单 JSON 请求领取、开工、读写和交付，Kernel 逐项验权并执行。"
            "只能写 paths.write 逐个明确列出的文件，须实际写入全部。依赖交接见 previous。"
            "禁止直接调用系统工具。文件请求最多 32 项，单段读取 length 为 1 至 12000 字符。可分轮提交文件请求。")
    elif info["kind"] == "integration":
        packet["integration"] = "先问根协调者本轮实际运行证据，再与上游和设计核对。有缺陷说明缺口，禁止虚构测试。"
