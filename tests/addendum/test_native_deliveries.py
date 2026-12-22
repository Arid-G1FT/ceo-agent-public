"""Originals delivered on the authorized acceptance turn. Isolated transport, no account."""
import pytest
from fastapi import HTTPException

from services.control_plane import native_execution, workbench_roles
from tests.addendum.test_delegation import split
from tests.addendum.test_native_delegation import approved, finished, pilot, ready, review
from tests.addendum.test_native_execution import board, state, submit, take


@pytest.fixture
def gate(finished, monkeypatch, tmp_path):
    p = finished
    approved(p, monkeypatch)
    for i in range(3):
        who = f"seat-{i}"
        assert take(p, who, dict(action="claim", start=True))["phase"] == "RUNNING"
        assert take(p, who, dict(action="submit", summary=who, split=split()))["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    root = "rounds/second/cards/"
    p.originals = {root + "lessons/a.js": "乙" * 11, root + "index.js": "const a = 1"}
    for who, (path, text) in zip(("seat-4", "seat-3"), p.originals.items(), strict=True):
        assert take(p, who, dict(action="claim", start=True))["phase"] == "RUNNING"
        assert take(p, who, dict(action="files", write=[dict(path=path, content=text)]))["status"] == "APPLIED"
        assert take(p, who, submit(who))["phase"] == "SUBMITTED"
        assert review(p)["phase"] == "DONE"
    assert take(p, "seat-0", dict(action="claim", start=True))["phase"] == "RUNNING"
    p.row = next(r for r in board(p)["orders"] if r["phase"] == "RUNNING")
    p.source = tmp_path / "workspaces" / p.pid / next(iter(p.originals))
    return p


def packet(p, actor="seat-0", row=None):
    return native_execution._packet(p.db, state(p), p.team, p.ids[actor], row or p.row, None)


def test_acceptance_receives_only_its_reviewed_files_without_chat_or_file_tools(gate):
    p = gate
    assert p.row["kind"] == "acceptance" and "originals" not in p.called[-1]
    prompt = packet(p)
    original = prompt["originals"]
    assert original["page"] == 1 and not original["more"]
    assert {r["path"]: r["text"] for r in original["parts"]} == p.originals
    assert all(len(r["sha256"]) == 64 and r["offset"] == 0 for r in original["parts"])
    gate_order = p.db.get("tasks", p.row["task_id"])
    assert {r["task_id"] for r in original["parts"]} == set(gate_order["dependencies"])
    for part in original["parts"]:
        manifest = p.db.get("artifacts", part["manifest"])
        assert manifest["name"] == "kernel-files.json"
        assert p.db.get("attempts", manifest["attempt_id"])["task_id"] == part["task_id"]
    assert "paths" not in prompt and "originals" not in str(board(p)["orders"])
    assert not state(p)["engineering"].get("messages")
    assert take(p, "seat-0", dict(action="delivery_next"))["status"] == "REJECTED"
    fake = submit("false proof")
    fake["artifacts"][0]["name"] = "kernel-originals.json"
    assert take(p, "seat-0", fake)["status"] == "REJECTED"
    assert take(p, "seat-0", submit("checked"))["phase"] == "SUBMITTED"
    source = p.source.read_bytes()
    p.source.write_text("post-submit drift", encoding="utf-8")
    with pytest.raises(HTTPException):
        review(p)
    p.source.write_bytes(source)
    assert review(p)["phase"] == "DONE"
    artifacts = p.called[-1]["record"]["artifacts"]
    assert [v["name"] for v in artifacts] == ["report.md"]
    receipt = p.called[-1]["record"]["native_receipt"]["delivered_originals"]
    assert receipt == {"digest": original["digest"], "pages": 1}
    assert "乙乙" not in str(artifacts)


def test_original_pages_bound_to_file_version_actor_and_attempt(gate, monkeypatch):
    from services.control_plane import native_deliveries

    p = gate
    monkeypatch.setattr(native_deliveries, "PAGE_CHARS", 13)
    first = packet(p)["originals"]
    assert first["page"] == 1 and first["more"] and sum(len(r["text"]) for r in first["parts"]) == 13
    assert take(p, "seat-0", submit("early"))["status"] == "REJECTED"
    assert take(p, "seat-0", dict(action="delivery_next", path="other"))["status"] == "REJECTED"
    assert take(p, "seat-0", dict(action="delivery_next"))["status"] == "APPLIED"
    latest = packet(p)["originals"]
    assert latest["page"] == 2 and not latest["more"] and latest["digest"] == first["digest"]
    assert latest["parts"][0]["offset"] == 2
    assert "".join(r["text"] for page in [first, latest] for r in page["parts"]) == "".join(p.originals.values())
    assert not workbench_roles.board(p.db, p.pid, p.ids["seat-1"])["messages"]
    with pytest.raises(HTTPException):
        packet(p, "seat-1")
    with pytest.raises(HTTPException):
        packet(p, row=dict(p.row, attempt_id=state(p)["engineering"]["execution"][0]["attempt"]))
    original = p.source.read_bytes()
    p.source.write_text("changed", encoding="utf-8")
    with pytest.raises(HTTPException):
        packet(p)
    p.source.write_bytes(original)
    out = take(p, "seat-0", submit("changed during turn"), during=lambda _: p.source.write_text("drift"))
    assert out["status"] == "REJECTED" and p.db.get("tasks", p.row["task_id"])["status"] != "DONE"
    p.source.write_bytes(original)
    assert take(p, "seat-0", submit("checked"))["phase"] == "SUBMITTED"
    assert review(p)["phase"] == "DONE"


def test_delivery_continuation_is_explicit_but_has_no_host_tools():
    from services.control_plane.codex_session import thread_request

    policy = thread_request("empty", "sol")
    assert "delivery_next" in policy["developerInstructions"]
    assert not policy["dynamicTools"] and not policy["runtimeWorkspaceRoots"]
    assert policy["permissions"] == "ceo_isolated"


def test_compaction_resets_only_current_reader_and_retries_do_not_skip():
    from services.control_plane.host_common import fingerprint
    from services.control_plane.native_deliveries import _position

    turn = dict(actor="lead", task="gate", attempt="a", action="delivery_next", status="APPLIED",
                reply=fingerprint({"action": "delivery_next"}), result=dict(page=1, digest="version"))
    ledger = [turn, dict(turn, status="REJECTED"), dict(turn, actor="other", compacted=True)]
    work = {"execution": ledger}
    assert _position(work, "lead", "gate", "a") == ["version"]
    ledger.append(dict(actor="lead", task="other", attempt=None, status="REJECTED", compacted=True))
    assert not _position(work, "lead", "gate", "a")
    ledger.append(dict(turn, result=dict(page=2, digest="version")))
    with pytest.raises(HTTPException):
        _position(work, "lead", "gate", "a")
    ledger[-1] = turn
    ledger.extend([dict(turn, action="submit"), dict(turn, status="REJECTED", compacted=True)])
    assert _position(work, "lead", "gate", "a") == ["version"]
