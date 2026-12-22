from datetime import timedelta
from hashlib import sha256

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now
from services.control_plane.host import fingerprint


def test_charter_is_pinned_and_authority_is_live(lab):
    from services.control_plane.governance import amend, Charter
    p = lab.project({"key": "a", "charter": {"write": ["src/a"], "tools": ["files"]}}, {"key": "b"})
    actor = lab.cap("author")
    first = lab.claim(p.tasks["a"], actor)
    signed = first["charter"]
    assert signed["sha256"] == fingerprint(signed["rules"])
    assert signed["rules"]["version"] == 1
    assert signed["rules"]["budget"]["tokens"] == 2000
    assert signed["rules"]["writer"] == first["identity"]
    assert signed["rules"]["enforcement"]["native_tools"] == "UNSUPPORTED"
    amend(lab.db, p.tasks["a"], 1, Charter(write=["src/b"], tools=["files"]))
    assert lab.claim(p.tasks["a"], actor)["charter"] == signed
    lab.review(lab.submit(first), verdict="CHANGES_REQUESTED")
    second = lab.claim(p.tasks["a"], actor, key="next")
    assert second["charter"]["rules"]["version"] == 2
    assert second["charter"]["rules"]["write"] == ["src/b"]
    lab.post(f"/api/v1/responsibilities/{p.nodes['a']}/revoke", {})
    lab.command(second, "workspace", 409, operation="write", path="src/b/res", content="late")
    lab.submit(second, status=409)
    assert not (lab.tmp / "workspaces").exists()


def test_legacy_claim_gets_explicit_gaps_without_requiring_new_registration(lab):
    p = lab.project({"key": "old"})
    order = lab.claim(p.tasks["old"], lab.cap("legacy"))
    assert order["charter"]["rules"]["write"] == []
    assert order["charter"]["rules"]["stop_conditions"] == order["stop_conditions"]
    assert order["permission_gaps"]


def test_required_native_protection_cannot_be_self_declared(lab):
    p = lab.project({"key": "unsafe", "charter": {"require": ["native_tools"]}})
    actor = lab.cap("declared", tools=["text", "sandbox", "isolated"])
    lab.claim(p.tasks["unsafe"], actor, status=403)
    assert not lab.db.list("attempts")


def test_exclusive_roots_and_closed_tools(lab):
    charter = {"tools": ["files"], "write": ["A"], "read": ["A"]}
    p = lab.project({"key": "a", "charter": charter},
                    {"key": "other", "charter": {**charter, "read": ["B"], "write": ["B"]}},
                    {"key": "conflict", "charter": {**charter, "write": ["a/sub"]}})
    a = lab.claim(p.tasks["a"], lab.cap("a"))
    b = lab.claim(p.tasks["other"], lab.cap("b"))
    lab.claim(p.tasks["conflict"], lab.cap("c"), status=409)
    for order, root, other in [(a, "A", "B"), (b, "B", "A")]:
        result = lab.command(order, "workspace", operation="write", path=root + "/x", content=root)
        assert result["sha256"] == sha256(root.encode()).hexdigest()
        for target in [other + "/x", "protected", root + "/../" + other, root + "/.git/config",
                       "C:/test", root + "/con.txt", root + "/x."]:
            lab.command(order, "workspace", 403, operation="write", path=target, content="forbidden")
        lab.command(order, "workspace", 403, operation="read", path=other + "/x")
        lab.command(order, "workspace", 403, operation="push", path=root + "/x")
    for order, root in [(a, "A"), (b, "B")]:
        assert lab.command(order, "workspace", operation="read", path=root + "/x")["content"] == root
    assert not (lab.tmp / "workspaces" / p.id / "protected").exists()


def test_release_requires_exact_owner_grant_even_after_review(lab):
    from services.control_plane.governance import release_request, release
    p = lab.project({"key": "write"}, {"key": "other"})
    order = lab.claim(p.tasks["write"], lab.cap("worker"))
    res = lab.submit(order)
    aid = res["artifact_ids"][0]
    lab.review(res, "worker")
    with pytest.raises(HTTPException):
        release_request(lab.db, aid)
    lab.review(res)
    decision = release_request(lab.db, aid)
    with pytest.raises(HTTPException):
        release(lab.db, aid, "unapproved")
    assert not lab.db.list("settings", "kind", "isolated_release")
    lab.post(f"/api/v1/decisions/{decision['decision_id']}/approve", {})
    gid = lab.post("/api/v1/permissions/grants", {"decision_id": decision["decision_id"],
                   "node_id": order["node_id"]})["grant_id"]
    assert release(lab.db, aid, gid)["sha256"] == lab.db.get("artifacts", aid)["sha256"]
    assert len(lab.db.list("settings", "kind", "isolated_release")) == 1
    next_res = lab.submit(lab.claim(p.tasks["other"], lab.cap("other")), content="new")
    lab.review(next_res)
    with pytest.raises(HTTPException):
        release(lab.db, next_res["artifact_ids"][0], gid)
    for change in ({"expires_at": (now() - timedelta(seconds=2)).isoformat()},
                   {"status": "REVOKED", "expires_at": (now() + timedelta(hours=1)).isoformat()}):
        lab.db.update("policy_grants", gid, change)
        with pytest.raises(HTTPException):
            release(lab.db, aid, gid)


def test_frozen_tool_reduction_precedes_deerflow_grant(lab, monkeypatch):
    from services.control_plane import host
    monkeypatch.setattr(host, "evaluate_permission", lambda *a, **kw: {"decision": "ALLOW", "grant_id": "allowed"})
    p = lab.project({"key": "limited", "charter": {"tools": ["text"]}})
    order = lab.claim(p.tasks["limited"], lab.cap("deerflow", tools=["text", "deerflow"]))
    lab.command(order, "deerflow-dispatch", 403, model_name="test-model", phase="prepare")
    assert not lab.db.get("attempts", order["attempt_id"]).get("deerflow_grant_id")
    lab.db.insert("settings", {"setting_id": "execution", "enabled": False})
    lab.submit(order, status=409)
