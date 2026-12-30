"""A damaged current round remains readable through the local project API."""
from copy import deepcopy
from threading import Lock

import pytest

from tests.addendum.conftest import lab
from services.control_plane import local_workbench
from tests.addendum.test_engineering_iteration import command, finished, pilot, request
from tests.addendum.test_native_delegation import decide, ready
from tests.addendum.test_outcome_observations import live


@pytest.fixture
def team(finished):
    # The loopback fixture serves the completed first round and its successor.
    return finished


def snapshot(p):
    with p.db.connect() as conn:
        return tuple(conn.iterdump())


def read(client, url, headers):
    response = client.get(url, headers=headers)
    assert response.status_code == 200
    data = response.json()
    data.pop("snapshot_read_at")
    return data


def test_missing_round_number_keeps_project_readable(live):
    p, client, url, headers = live
    previous = read(client, url, headers)
    assert previous["board"]["project_status"] == "COMPLETED"
    assert previous["board"]["orders"] and any(row["deliveries"] for row in previous["board"]["orders"])
    assert previous["board"]["receipt_trail"]["approval"]["status"] == "RECORDED"

    opened = command(p.team, request())
    stable = snapshot(p)
    assert command(p.team, request()) == opened
    normal = read(client, url, headers)
    assert read(client, url, headers) == normal and snapshot(p) == stable
    assert normal["iteration"]["id"] == "second"
    assert normal["iteration"]["workspace"] == "rounds/second"
    assert [row["key"] for row in normal["iteration"]["branches"]] == ["cards", "web", "storage"]
    assert set(normal["iteration"]["sources"]) == {"site/index.html"}
    assert normal["stage"] == "BASELINE" and normal["board"]["project_status"] == "DRAFT"
    assert normal["board"]["receipt_trail"]["intent"]["ref"] == "second"
    assert normal["iteration"]["history"][0]["status"] == "COMPLETED"

    original = p.db.get("planning_cases", p.pid)
    damaged = deepcopy(original)
    del damaged["engineering"]["iteration"]["id"]
    p.db.put("planning_cases", damaged)
    try:
        stable = snapshot(p)
        actual = read(client, url, headers)
        assert read(client, url, headers) == actual and snapshot(p) == stable
        assert actual["iteration"] == dict(normal["iteration"], id=None)
        assert actual["project_id"] == p.pid and actual["scope"] == normal["scope"]
        assert actual["stage"] == normal["stage"] and actual["board"]["project_status"] == "DRAFT"
        assert actual["board"]["roles"] == normal["board"]["roles"]
        assert actual["board"]["orders"] == actual["board"]["receipt_trail"]["orders"] == []
        assert all(key not in actual for key in ("approval", "receipt", "implementation"))
        trail = actual["board"]["receipt_trail"]
        assert trail["iteration_id"] is None and trail["approval"]["ref"] is None
        assert p.db.get("planning_cases", p.pid) == damaged
    finally:
        p.db.put("planning_cases", original)
    assert read(client, url, headers) == normal


@pytest.fixture(params=[False, True], ids=["disconnected", "connected"])
def connected_round(team, request, monkeypatch):
    if request.param:
        # Keep approval preview and its checks real. Only the transport is synthetic.
        install = local_workbench.install
        team.team.guard = Lock()
        team.team.view = lambda db: {"status": "CONNECTED"}
        monkeypatch.setattr(local_workbench, "install",
                            lambda *args, **kwargs: install(*args, native=team.team, **kwargs))
    return request.param


def test_unattributable_designs_and_approval_preview_are_omitted(connected_round, live):
    p, client, url, headers = live
    decide(p)
    baseline = snapshot(p)
    normal = read(client, url, headers)
    assert snapshot(p) == baseline
    assert normal["stage"] == "AWAITING_APPROVAL" and normal["iteration"]["id"] == "second"
    assert len(normal["iteration"]["designs"]) == 3 and len(normal["iteration"]["plan_reviews"]) == 1
    assert normal["board"]["receipt_trail"]["intent"]["ref"] == "second"
    if connected_round:
        assert normal["native"]["status"] == "CONNECTED"
        assert normal["approval"]["iteration"]["id"] == "second" and normal["approval"]["digest"]
    else:
        assert normal["native"]["status"] == "DISCONNECTED" and "approval" not in normal

    original = p.db.get("planning_cases", p.pid)
    for identity in ({}, {"id": None}, {"id": " "}):
        damaged = deepcopy(original)
        del damaged["engineering"]["iteration"]["id"]
        damaged["engineering"]["iteration"].update(identity)
        p.db.put("planning_cases", damaged)
        try:
            stable = snapshot(p)
            actual = read(client, url, headers)
            assert snapshot(p) == stable
            assert read(client, url, headers) == actual and snapshot(p) == stable
            assert actual["iteration"] == dict(normal["iteration"], id=None, designs={}, plan_reviews=[])
            assert actual["stage"] == normal["stage"] and actual["scope"] == normal["scope"]
            assert all(key not in actual for key in ("approval", "receipt", "implementation"))
            board = actual["board"]
            assert board["project_status"] == normal["board"]["project_status"] == "DRAFT"
            assert board["roles"] == normal["board"]["roles"] and board["orders"] == []
            trail = board["receipt_trail"]
            assert trail["iteration_id"] is None
            assert trail["intent"] == {"status": "UNVERIFIED", "reason": "ROUND_ID_UNAVAILABLE", "ref": None}
            assert trail["approval"] == {"status": "MISSING", "reason": "NO_SCOPE_RECEIPT", "ref": None}
        finally:
            p.db.put("planning_cases", original)

    mismatched = deepcopy(original)
    mismatched["engineering"]["iteration"]["id"] = "different"
    p.db.put("planning_cases", mismatched)
    try:
        stable = snapshot(p)
        assert client.get(url, headers=headers).status_code == 403
        assert snapshot(p) == stable
    finally:
        p.db.put("planning_cases", original)
    assert read(client, url, headers) == normal
