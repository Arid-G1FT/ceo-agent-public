"""Rebind an unapproved proposal after a desktop restart. Never transfer an execution grant."""
import json

from packages.contracts.schemas import now
from services.control_plane import local_workbench, planning, windows_consent
from services.control_plane.host_common import fingerprint, get, locked
from services.control_plane.planning import participant, require
from services.control_plane.planning.contracts import Brief
from services.coordinator.core import require_local


def _previous_digest(state, old, registration):
    # First-generation receipts omitted the project text already in the grant.
    shown = {k: v for k, v in old.items() if k not in ("actors", "method", "verified_at", "digest")}
    if "metering" not in old:
        shown.update(project=state["input"], source=state["engineering"]["source"], scope=state["engineering"]["scope"],
                     planning_limit=registration["budget"], expires_at=registration["expires_at"], notice=planning.NOTICE)
    return fingerprint(shown)


def _retiring(state):
    replaced = set(state["engineering"]["succession"]["actors"][1:])
    return [key for key, m in state["engineering"].get("messages", {}).items()
            if m["sender"] in replaced or m["target"] in replaced]


def checkpoint(db, team, state):
    from .native_team import rebound
    pid = team.pid
    require_local(db, pid)
    planning.live(db, state)
    old = state["engineering"]["succession"]
    project = get(db, "projects", pid)
    entry = project["metadata"]["engineering"]
    require(old.get("launch_ref") and team.launch_ref != old["launch_ref"] and old["method"] == "WINDOWS_HELLO"
            and old["project_id"] == state["project_id"] == pid and team.build == local_workbench.RUNNING_BUILD
            and team.instance == old["instance"] == get(db, "settings", local_workbench.INSTANCE)["instance"]
            and old["original"] == fingerprint(entry) and project["status"] == "DRAFT"
            and state["stage"] == "REVIEW_PLAN" and not state["pending"] and not state["bindings"]
            and not any(k in state for k in ("review", "decision", "activation"))
            and not any(k in state["engineering"] for k in ("receipt", "execution", "snapshot"))
            and not db.list("tasks", "project_id", pid) and not db.list("responsibility_nodes", "project_id", pid),
            "no renewable planning checkpoint", 403)
    spec = state["spec"]
    # The original grant omits an unset panel policy, the role receipt includes its null default.
    normalized = Brief.model_validate(spec).model_dump(mode="json")
    require(old["digest"] == _previous_digest(state, old, entry["request"]["spec"])
            and old["actors"] == [r["actor"] for r in old["roles"]]
            and old["new_root"] == old["actors"][0] == spec["lead"]
            and participant(db, spec["lead"])["identity"]["provider_session_id"] == team.root
            and all(fingerprint(participant(db, r["actor"])) == r["declaration"] for r in old["roles"])
            and normalized == rebound(entry["request"]["spec"], old["actors"])
            and fingerprint(normalized) == old["replacement"] and state["authorization"] == planning.engineering_grant(state),
            "planning grant or coordinator changed", 403)
    calls, used = state["calls"], state["budget"]
    require(calls and calls[-1]["ticket"] == state["proposal_id"] and calls[-1]["kind"] == "PROPOSE"
            and used["requests"] == len(calls) and not used["reserved"] and not used["cash_micros"]
            and all(c.get("receipt") and c.get("usage") and c["usage"].get("cash_micros") == 0
                    and c["usage"].get("ref") for c in calls)
            and len({c["usage"]["ref"] for c in calls}) == len(calls)
            and used["tokens"] == sum((c["usage"].get("input_tokens") or 0) + (c["usage"].get("output_tokens") or 0)
                                      for c in calls)
            and used.get("unmeasured_reserved", 0) == sum(c["reserved_tokens"] for c in calls
                                                          if c["usage"].get("input_tokens") is None),
            "unsettled planning usage", 403)
    planning.delivery.checked(db, state)
    return old


def fresh_seats(db, team, old):
    actors = team.actors
    require(team.live() and len(actors) == len(old["actors"]) == len(set(actors))
            and actors[0] == old["actors"][0] and not set(actors[1:]).intersection(old["actors"]),
            "fresh independent seats required", 403)
    people = [participant(db, actor) for actor in actors]
    ids = [p["identity"] for p in people]
    require(all(w["harness"] == "codex" for w in ids)
            and all(len(set(w[k] for w in ids)) == len(ids) for k in ("agent_id", "provider_session_id"))
            and team.client.threads == {p["identity"]["provider_session_id"]: p["model"] for p in people[1:]},
            "invalid replacement sessions", 403)
    return list(actors), people


def offer(db, team, state):
    from .native_team import rebound, role_names
    old = checkpoint(db, team, state)
    actors, people = fresh_seats(db, team, old)
    spec = state["spec"]
    shown = dict(project_id=team.pid, instance=team.instance, build=team.build, launch_ref=team.launch_ref,
                 desktop=team.desktop.sha, version=state["version"], checkpoint=fingerprint(state),
                 scope=state["engineering"]["scope"], records=len(state["calls"]), previous=old["digest"],
                 retiring_messages=len(_retiring(state)),
                 previous_limit=spec["budget"], previous_execution=spec["execution_budget"], usage=state["budget"],
                 metering="UNCAPPED", cash_micros=0, expires_at=spec["expires_at"], original=old["original"],
                 new_root=actors[0], previous_root=old["new_root"], peer_policy=old["peer_policy"],
                 replacement=fingerprint(rebound(spec, actors)), notice=planning.NOTICE,
                 roles=[dict(role=role, agent=p["identity"]["agent_id"], model=p["model"],
                             declaration=fingerprint(p), actor=key, previous=before)
                        for role, key, p, before in zip(role_names(spec), actors, people, old["actors"], strict=True)])
    return {**shown, "digest": fingerprint(shown)}


def accept(db, team, digest, consent_sha, *, on_verified=None):
    from .native_team import rebound
    state = get(db, "planning_cases", team.pid)
    old = state["engineering"]["succession"]
    if old.get("metering") == "UNCAPPED" and digest == old["digest"]:
        from .native_planning import verify
        verify(db, team)
        return old
    shown = offer(db, team, state)
    require(digest == shown["digest"] and team.client.confirmed(), "refresh the current planning checkpoint", 403)
    title = f"CEO Agent · 接续规划及变更用量上限 · {team.pid} · v{state['version']} · {digest[:12]}"
    summary = [title + windows_consent.notice(on_verified), "请核对发起对话的本轮标识 " + team.launch_ref + " 和新名单。主对话不变。",
               "仅本项目的规划和执行请求次数、单次及总 tokens 不设上限。继续预留和对账，现金为零。",
               f"原席位的 {shown['retiring_messages']} 条问答只读留档，不会转交。未解决的问题请重新提问。",
               "保留原始记录与已用额度，重新提案并独立复核。不批准实施，不派单。材料、期限、网络和文件权限不变。",
               "以下为待核对资料。未经人工抽验。", json.dumps(shown, ensure_ascii=False, indent=2)]
    windows_consent._confirm(db.path, consent_sha, title, "\r\n".join(summary))
    require(team.client.confirmed(), "native seats unavailable", 403)
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", team.pid)
        require(offer(db, team, state) == shown, "planning checkpoint changed during verification")
        draft = state["engineering"]
        history = {k: state.pop(k) for k in ("proposal", "proposal_id")}
        history.update(succession=draft["succession"], spec=state["spec"], authorization=state["authorization"])
        # Preserve the original state and deduplication keys. No actor inherits another's inbox.
        history["messages"] = [draft["messages"].pop(key) for key in _retiring(state)]
        draft.setdefault("previous_planning", []).append(history)
        receipt = {**shown, "method": "WINDOWS_HELLO", "actors": team.actors, "verified_at": now().isoformat()}
        draft["succession"] = receipt
        state.update(spec=rebound(state["spec"], team.actors), stage="PROPOSE",
                     return_reason="已核实原号新角色和用量变更。请重新提案，各节点预算 requests 和 tokens 均填 null。")
        state["authorization"] = planning.engineering_grant(state)
        planning.persist(db, state, "WORKBENCH_UPDATED", operation="renew_planning", previous=old["digest"],
                         digest=digest, previous_proposal=history["proposal"], metering=shown["metering"])
        if on_verified:
            on_verified()
        return receipt
