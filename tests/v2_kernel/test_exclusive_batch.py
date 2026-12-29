"""An ordinary dependency cannot choose between same-name exclusive originals."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_recipient_scope import ordinary_peer
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_conditions import NOTICE, READY, review, review_request, setup_plan


@pytest.mark.parametrize("recipient", ["撰稿组", "未登记组", None])
def test_only_an_active_exclusive_handoff_rejects_duplicate_originals(client, tmp_path, recipient):
    instruction = f"请把 report.txt 只交给{recipient}。" if recipient else ""
    pid, _, body = setup_plan(client, named=False, conditional=False, handoff=instruction)
    ordinary_peer(body)
    body["tasks"][0]["description"] = "核对场地。"
    tasks = start(client, pid, body)
    order = take(client, pid, tmp_path, "source")
    items = [{"name": "report.txt", "content": "初稿待核。"},
             {"name": "other.txt", "content": "另附日期。"},
             {"name": "report.txt", "content": READY}]

    def submit():
        evidence = [{"artifact_index": i, "statement": f"核对第{i + 1}份"} for i in range(len(items))]
        return client.post("/api/v2/host/results", json=dict(result(order), artifacts=items, evidence=evidence))

    if recipient == "撰稿组":
        rejected = submit()
        assert rejected.status_code == 422 and "artifact_index 2" in rejected.json()["detail"]
        db = Store()
        assert not db.list("artifacts") and not db.list("host_results")
        assert db.get("attempts", order["attempt_id"])["status"] == "RUNNING"
        items.pop(0)  # The producer explicitly chooses the final version.

    saved = submit()
    assert saved.status_code == 201 and submit().json() == saved.json()
    seat = take(client, pid, tmp_path, "verify", "reviewer")
    review(client, seat, review_request(seat, saved.json()))
    for i in range(2):
        job = take(client, pid, tmp_path, f"work-{i}")
        writer = job["task_id"] == tasks[NOTICE]["task_id"]
        expected = []
        for aid, item in zip(saved.json()["artifact_ids"], items, strict=True):
            response = read(client, job, aid)
            if item["name"] == "other.txt" or recipient is None or (recipient == "撰稿组" and writer):
                assert response.json()["content"] == item["content"]
                expected.append(aid)
            else:
                assert response.status_code == 403
        assert [ref["artifact_id"] for ref in job["upstream_artifacts"]] == expected
