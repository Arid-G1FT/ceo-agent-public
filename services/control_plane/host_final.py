"""One current, reviewed text for the originating ordinary DSH chat."""
from uuid import UUID

from fastapi import HTTPException
from pydantic import Field

from packages.contracts.v2 import Contract, HostIdentity
from services.control_plane import governance, host_dispatch, windows_consent
from services.control_plane.host_common import fingerprint, get, locked
from services.control_plane.host_dispatch import need
from services.control_plane.store import Store


class ShowInChat(Contract):
    proof: str = Field(pattern=r"^[0-9a-f]{64}$")
    code: str = Field(pattern=r"^[0-9A-F]{8}$")


class ChatFinal(Contract):
    identity: HostIdentity
    task_id: UUID
    artifact_id: UUID
    version: str = Field(pattern=r"^[1-9][0-9]{0,9}$")
    show: ShowInChat | None = None


def _selection(db, pid, body):
    bound, cap = host_dispatch._root(db, pid, body.identity)
    _, contracts, tasks = host_dispatch._current(db, pid, bound, allow_completed=True)
    need("text" in cap["tools"] and any(c["node_id"] == bound["root_node_id"]
         and "text" in c["permissions"] for c in contracts), "root lacks text permission", 403)
    task = next((t for t in tasks if t["task_id"] == str(body.task_id)), None)
    need(task and task["status"] == "DONE" and task["attempt_ids"], "需要指定已完成任务的已复核定稿")
    attempt = get(db, "attempts", task["attempt_ids"][-1])
    aid = str(body.artifact_id)
    need(attempt["task_id"] == task["task_id"] and attempt["status"] == "SUBMITTED"
         and aid in attempt["artifact_ids"] and attempt.get("review_id"), "当前任务没有这份定稿")
    item = get(db, "artifacts", aid)
    need(item.get("project_id") == pid and item["attempt_id"] == attempt["attempt_id"]
         and item["version"] == body.version and item["content_type"] in ("text/plain", "text/markdown"),
         "请重新选择当前版本的文字定稿")
    governance._release_not_reworked(db, task, item)
    family = item.get("logical_artifact_id", aid)
    need(not any(other.get("supersedes") == aid or int(other["version"]) > int(item["version"])
                 for other in db.list("artifacts", "logical_artifact_id", family)), "这份定稿已有后续版本")
    receipt = get(db, "host_reviews", attempt["review_id"])
    need(receipt.get("artifact_stamps", {}).get(aid) == governance.artifact_stamp(item)
         and receipt.get("evidence_stamps"), "缺少本版本的独立复核凭据")
    # This also verifies the original bytes locally. Never send them in an offer.
    _, _, data = governance.reviewed(db, aid, pid, max_bytes=host_dispatch.MAX_REVIEW_BYTES)
    labels = {"project": get(db, "projects", pid)["title"], "task": task["title"], "name": item["name"]}
    need(all(0 < len(s) <= 256 and s.isprintable() for s in labels.values()), "标题或文件名无法安全展示")
    proof = fingerprint([pid, bound, cap, labels, task["task_id"], attempt["attempt_id"], receipt,
                         item["content_type"], governance.artifact_stamp(item)])
    return {**labels, "version": item["version"], "proof": proof}, data


def deliver(pid, body, consent_sha):
    need(consent_sha, "请先启用本机已核验的 Windows Hello 确认程序", 403)
    db = Store()
    need(db.backend == "sqlite", "仅支持本机项目", 403)
    with db.transaction(read_snapshot=True):
        offer, _ = _selection(db, pid, body)
    if body.show is None:
        return offer
    need(body.show.proof == offer["proof"], "定稿已变化，请重新选择")
    # Never hold a database lock while waiting for an interactive decision.
    title = f"CEO Agent · 核对码 {body.show.code} · 在当前聊天交付这份已复核定稿的全文"
    details = "\r\n".join([
        title, f"请核对原负责人聊天卡片中的本次核对码 {body.show.code}。不一致请取消。",
        f"项目　{offer['project']}", f"任务　{offer['task']}",
        f"定稿　{offer['name']}（第 {offer['version']} 版）", f"原件编号　{body.artifact_id}",
        "仅确认本次显示。不签收、不发布、不重新开工。"
    ])
    windows_consent._confirm(db.path, consent_sha, title, details)
    with db.transaction():
        locked(db)
        fresh, data = _selection(db, pid, body)
        need(fresh == offer, "核对期间定稿已变化，请重新选择")
        try:
            return {"proof": fresh["proof"], "content": data.decode("utf-8")}
        except UnicodeDecodeError:
            raise HTTPException(409, "原件不是有效的 UTF-8 文字") from None
