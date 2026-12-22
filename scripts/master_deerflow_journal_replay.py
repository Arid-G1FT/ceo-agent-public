"""Replay the reviewed synthetic tool Run's frozen journal into a disposable local Kernel."""
from contextlib import closing
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.worker import DeerFlowWorker
from packages.contracts.v2 import WorkOrder
from scripts.master_deerflow_run import kernel_api
from services.control_plane.store import Store


class FrozenGateway(DeerFlowThreads):
    """Expose exactly one recorded Run with the pinned SQLite event store's wire projection."""

    def __init__(self, db, attempt, run_id):
        self.db = db
        self.ids = (attempt, run_id)
        self.path = f"/api/threads/{attempt}/runs/{run_id}"

    def _request(self, method, path):
        url = urlsplit(path)
        assert method == "GET"
        if url.path == self.path:
            row = self.db.execute("""SELECT thread_id, run_id, status, llm_call_count, total_input_tokens,
                total_output_tokens,total_tokens,json_extract(metadata_json,'$.ceo_agent_attempt_id') owner
                FROM runs WHERE thread_id=? AND run_id=?""", self.ids).fetchone()
            result = dict(row)
            result["metadata"] = {"ceo_agent_attempt_id": result.pop("owner")}
            return result
        assert url.path in (self.path + "/events", self.path + "/messages")
        args = parse_qs(url.query)
        limit = int(args["limit"][0])
        after = int(args.get("after_seq", ["0"])[0])
        records = []
        for row in self.db.execute("""SELECT thread_id, run_id, seq, category, event_type, content,
            content_sha256, created_at, json_extract(event_metadata,'$.caller') caller,
            json_extract(event_metadata,'$.content_is_json') is_json FROM run_events
            WHERE thread_id=? AND run_id=? AND seq>? AND (? OR category='message') ORDER BY seq LIMIT ?""",
            (*self.ids, after, url.path == self.path + "/events", limit)):
            record = dict(row)
            caller = record.pop("caller")
            record["metadata"] = {"caller": caller} if caller else {}
            if record.pop("is_json"):
                record["content"] = json.loads(record["content"])
            record["created_at"] = datetime.fromisoformat(record["created_at"]).replace(tzinfo=UTC).isoformat()
            records.append(record)
        return records if url.path.endswith("/events") else {"data": records}


def main():
    source = ROOT / ".tools/deerflow-kernel-xsx3zq4d"
    review = json.loads((ROOT / "evidence/master-preflight/deerflow-tool-independent-review.json").read_text("utf-8"))
    attempt = review["attempt_id"]
    run_id = review["run_id"]
    fresh = Path(tempfile.mkdtemp(prefix="deerflow-frozen-journal-", dir=ROOT / ".tools"))
    with closing(sqlite3.connect((source / "db/deerflow.db").as_uri() + "?mode=ro", uri=True)) as gateway_db, \
         closing(sqlite3.connect((source / "kernel.sqlite3").as_uri() + "?mode=ro", uri=True)) as old, \
         kernel_api(fresh) as kernel:
        gateway_db.row_factory = sqlite3.Row
        db = Store()
        # Import only this synthetic claim and its pre-upgrade result; leave the authoritative archive untouched.
        scope = [("tasks", review["task_id"]), ("attempts", attempt), ("host_work_orders", attempt)]
        scope.extend(("evidence", item["evidence_id"]) for item in review["evidence"])
        scope.append(("reviews", review["kernel_review"]["review_id"]))
        for table, key in scope:
            row = old.execute(f"SELECT data FROM {table} WHERE id=?", (key,)).fetchone()
            db.insert(table, json.loads(row[0]))
        dedupe = f"{attempt}:deerflow-run-{run_id}"
        prior = json.loads(old.execute("SELECT data FROM host_results WHERE json_extract(data,'$.dedupe_key')=?",
                                       (dedupe,)).fetchone()[0])
        db.insert("host_results", prior)
        order = WorkOrder.model_validate(db.get("host_work_orders", attempt)["order"])
        worker = DeerFlowWorker(kernel, FrozenGateway(gateway_db, attempt, run_id), db.get("attempts", attempt)["model"])
        assert worker.poll(order, run_id)["status"] == "success"
        assert worker.poll(order, run_id)["status"] == "success"
        marker = next(artifact["content"] for artifact in prior["result"]["artifacts"] if artifact["name"] == "deerflow-output.txt")
        assert worker.submit_receipt(order, run_id, expected_marker=marker) == prior["response"]
        assert db.list("host_results", "dedupe_key", dedupe)[0]["fingerprint"] == prior["fingerprint"]
        observed = [e["payload"] for e in db.events(order.project_id)["items"] if e["event_type"] == "DEERFLOW_RUN_EVENT"]
        slim = [{"seq": row["seq"], "event_type": row["event_type"], "verified_content_sha256": row["content_sha256"]}
                for row in observed]
        assert slim == review["events"]
        assert all((row["run_id"], row["attempt_id"]) == (run_id, attempt) for row in observed)
        print(json.dumps({"scope": "read-only replay of one archived DeepSeek tool Run into a disposable Kernel",
            "new_provider_requests": 0, "attempt_id": attempt, "run_id": run_id, "events": slim,
            "replayed_result_fingerprint": prior["fingerprint"], "matched_historical_receipt": True,
            "review_note": "未经人工抽验"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
