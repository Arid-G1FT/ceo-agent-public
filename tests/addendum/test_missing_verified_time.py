"""Exercise project readback with incomplete historical approval evidence."""

from copy import deepcopy

import pytest

from services.control_plane import workbench_owner
from tests.addendum.test_outcome_observations import live
from tests.addendum.test_reviewed_dispatch import BUILD
from tests.addendum.test_role_workbench import pilot, team


@pytest.mark.parametrize("case", ["missing", "null", "blank"])
def test_incomplete_approval_time_keeps_project_readable(live, case):
    p, client, url, headers = live
    original = p.db.get("planning_cases", p.pid)
    digest = original["engineering"]["receipt"]["digest"]
    cursor = p.db.events(p.pid)["latest_cursor"]
    grants = p.db.list("grants")

    def read():
        response = client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        result.pop("snapshot_read_at")
        return result

    before = read()
    trail = before["board"]["receipt_trail"]
    assert before["receipt"]["verified_at"] == before["implementation"]["verified_at"]
    assert before["implementation"]["status"] == "ACTIVE"
    assert before["implementation"]["revoke_digest"]
    assert trail["approval"] == {"status": "RECORDED", "reason": "SCOPE_RECEIPT", "ref": digest}
    assert trail["orders"]

    changed = deepcopy(original)
    receipt = changed["engineering"]["receipt"]
    expected_implementation = {"status": "UNVERIFIED"}
    if case == "missing":
        del receipt["verified_at"]
    else:
        receipt["verified_at"] = None if case == "null" else " "
        existing = workbench_owner.implementation(p.db, changed, BUILD, p.instance)
        expected_implementation["revoke_digest"] = existing["revoke_digest"]
    p.db.put("planning_cases", changed)
    try:
        result = read()
        assert result["board"]["orders"] == before["board"]["orders"]
        assert result["board"]["project_status"] == before["board"]["project_status"]
        assert result["unlocked"] == before["unlocked"]
        assert result["board"]["receipt_trail"] == {
            **trail,
            "approval": {"status": "UNVERIFIED", "reason": "APPROVAL_TIME_UNAVAILABLE", "ref": None},
        }
        assert result["implementation"] == expected_implementation
        assert "receipt" not in result
        assert read() == result
        assert p.db.get("planning_cases", p.pid) == changed
    finally:
        p.db.put("planning_cases", original)
    assert read() == before
    assert p.db.events(p.pid)["latest_cursor"] == cursor
    assert p.db.list("grants") == grants
