"""Task-scoped transport projection for a native reviewer, separate from the full signed original."""
from .host_common import fingerprint
from .planning import require


def retry_reason(last, order, message):
    # Question text and rejection explanations can be private to a particular order.
    if (not message and order and last.get("status") == "REJECTED"
            and last.get("task") == order["task_id"] and last.get("attempt") == order["attempt_id"]):
        return last.get("reason")


def apply_retry(packet, history, actor, order, message):
    """Apply the same scoped correction to a live dispatch and its historical reconstruction."""
    last = next((turn for turn in reversed(history) if turn["actor"] == actor), {})
    if reason := retry_reason(last, order, message):
        packet["correction"] = reason


def original_version(record):
    receipt = record["native_receipt"]
    index = [{k: item[k] for k in ("id", "name", "sha256")} for item in record["artifacts"]]
    return fingerprint([receipt["project_id"], receipt["task_id"], receipt["attempt_id"],
                        receipt["approval"], receipt["assignment_version"], receipt["binding"],
                        receipt["channel_receipt"], index, record["evidence"]])


def previous_read(state, actor, tid, aid):
    return next((r["result"] for r in reversed(state["engineering"]["execution"])
                 if r.get("actor") == actor and r.get("status") == "APPLIED"
                 and r.get("action") == "more" and r.get("task") == tid and r.get("attempt") == aid), None)


def changed_original(state, actor, tid, aid, record):
    if record.get("page", 1) == 1 or "native_receipt" not in record:
        return False
    previous = previous_read(state, actor, tid, aid)
    require(previous, "missing previous review page", 403)
    stamp = previous.get("review_page")
    return stamp is not None and (stamp["page"] != record["page"] - 1
                                  or stamp["original"] != original_version(record))


def project(state, actor, order, packet):
    record = packet["record"]
    receipt = record.get("native_receipt")
    if not receipt:  # Legacy/manual review can never supply a reusable native acknowledgement.
        return
    tid, aid = order["task_id"], order["attempt_id"]
    require(receipt["task_id"] == tid and receipt["attempt_id"] == aid
            and receipt["project_id"] == state["project_id"] and actor != receipt["receiver"],
            "reviewer delivery must match independent work order", 403)
    page = record.get("page", 1)
    immutable = {k: packet[k] for k in ("order", "approved_brief", "continuation", "design_ids", "designs",
                 "interfaces", "shared", "scope", "return_reason", "review_policy") if k in packet}
    index = [{k: item[k] for k in ("id", "name", "sha256")} for item in record["artifacts"]]
    version = original_version(record)
    context = fingerprint([state["authorization"], actor, version, immutable])
    packet["review_context"] = {"id": context, "page": page, "original": version,
                                "source": "Kernel original; digest identifies full record"}
    # history() has verified the original per-turn event, actor, source and outcome before this projection.
    # No model-supplied digest, cross-order cache or claim that a human read the material is trusted.
    if page == 1:
        return
    read = previous_read(state, actor, tid, aid)
    require(read, "missing previous review page", 403)
    if "review_page" not in read:
        return  # An older build did not bind the static packet. Send the full originals again.
    expected = {"page": page - 1, "context": context, "original": version}
    if record.get("review_restart") or read["review_page"] != expected:
        packet["review_context"]["restart_required"] = True
        packet["action"] = "Review material changed. action=reread to start the current version at page one."
        return
    require(read.get("read"), "missing previous original digest", 403)
    # A prior full canonical record has been authenticated. Preserve the index, full new page and
    # evidence references; do not resend immutable bodies on every page. A later compaction starts
    # at page one. Supplements, which can arrive between pages, are always delivered in full.
    packet["review_context"].update(previous_digest=read["read"], reused=sorted(immutable),
                                    reread="action=reread restores full originals from page one")
    packet["review_context"]["evidence_digest"] = fingerprint(record["evidence"])
    packet["record"] = {**record, "artifacts": index,
                        "evidence": [{"evidence_id": item["evidence_id"], "artifact_id": item["artifact_id"]}
                                     for item in record["evidence"]]}
    for k in immutable:
        if k != "order":
            packet.pop(k)
    packet["order"] = {"title": packet["order"]["title"]}
