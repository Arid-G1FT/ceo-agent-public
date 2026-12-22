"""Compact first-party receipt for selected submissions awaiting independent review."""
from fastapi import HTTPException

from . import governance
from .host_common import fingerprint


def stamp(task, attempt, assets, evidence, result_id, result_ref):
    return {"schema": 1, "project": task["project_id"], "task": task["task_id"],
            "attempt": attempt["attempt_id"], "result_id": result_id, "result": result_ref,
            "artifacts": [[r["artifact_id"], governance.artifact_stamp(r)] for r in assets],
            "evidence": [[r["evidence_id"], fingerprint(r)] for r in evidence]}


def check(db, task, attempt, order, assets, evidence, budget):
    """Local workbench only. Budget both the primary submission record and its files; never grant a review."""
    saved = order.get("submission_originals")
    if not isinstance(saved, dict) or not attempt.get("submission_originals_ref"):
        return "UNVERIFIED", "SUBMISSION_STAMPS_UNAVAILABLE"
    try:
        if (not saved.get("result") or fingerprint(saved) != attempt["submission_originals_ref"] or
                saved != stamp(task, attempt, assets, evidence, saved["result_id"], saved["result"])):
            return "CONFLICT", "SUBMISSION_STAMPS_CHANGED"
        # Primary-key lookup, not an unbounded list of host_results or raw file bodies.
        if db.backend != "sqlite":
            return "UNVERIFIED", "SUBMISSION_RECEIPT_UNAVAILABLE"
        with db.connect() as conn:
            size = conn.execute("SELECT length(CAST(data AS BLOB)) AS n FROM host_results WHERE id=?",
                                (saved["result_id"],)).fetchone()
        if size is None:
            return "UNVERIFIED", "SUBMISSION_RECEIPT_UNAVAILABLE"
        if size["n"] > budget["bytes"]:
            return "UNVERIFIED", "VERIFICATION_BUDGET"
        budget["bytes"] -= size["n"]
        source = db.get("host_results", saved["result_id"])
        result, reply = source["result"], source["response"]
        if not (source["fingerprint"] == saved["result"] == fingerprint(result)
                and reply["attempt_id"] == result["attempt_id"] == attempt["attempt_id"]
                and reply["status"] == result["status"] == "SUBMITTED"
                and reply["artifact_ids"] == attempt["artifact_ids"] and reply["evidence_ids"] == attempt["evidence_ids"]):
            return "CONFLICT", "SUBMISSION_RECEIPT_CHANGED"
        del source, result, reply
        for asset in assets:
            if budget["files"] < 1 or budget["bytes"] < 1:
                return "UNVERIFIED", "VERIFICATION_BUDGET"
            budget["files"] -= 1
            data = governance.host_artifact_bytes(asset, attempt, task, max_bytes=budget["bytes"])
            budget["bytes"] -= len(data)
            del data
        return "RECORDED", "CURRENT_SUBMITTED_ORIGINALS"
    except HTTPException as exc:
        budget["bytes"] = 0  # a failed read may have consumed the entire allowance
        if exc.status_code == 413:
            return "UNVERIFIED", "VERIFICATION_BUDGET"
        return "CONFLICT", "ORIGINAL_CHANGED_OR_UNAVAILABLE"
    except (OSError, ValueError, KeyError, TypeError):
        budget["bytes"] = 0
        return "UNVERIFIED", "ORIGINAL_CHANGED_OR_UNAVAILABLE"
