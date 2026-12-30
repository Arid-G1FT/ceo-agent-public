"""Approval time is evidence only when it contains a valid date and time."""

from copy import deepcopy

import pytest

from tests.addendum.test_outcome_observations import live
from tests.addendum.test_role_workbench import pilot, team


@pytest.mark.parametrize(("case", "timestamp", "recorded"), [
    ("generated", None, True),
    ("utc-z", "2025-09-03T09:41:07Z", True),
    ("offset-fraction", "2025-09-03T09:41:07.123456-04:00", True),
    ("legacy-local", "2025-09-03 09:41:07", True),
    ("not-a-time", "verified earlier", False),
    ("impossible-date", "2025-02-29T09:41:07Z", False),
    ("date-only", "2025-09-03", False),
    ("blank", "  ", False),
    ("null", None, False),
    ("missing", None, False),
    ("numeric", 1756892467, False),
], ids=lambda value: value if isinstance(value, str) else None)
def test_approval_time_readback_is_validated_without_mutation(live, case, timestamp, recorded):
    p, client, url, headers = live
    original = p.db.get("planning_cases", p.pid)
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
    assert before["unlocked"]
    assert trail["orders"]
    assert trail["approval"]["status"] == "RECORDED"

    changed = deepcopy(original)
    receipt = changed["engineering"]["receipt"]
    if case == "missing":
        del receipt["verified_at"]
    elif case != "generated":
        receipt["verified_at"] = timestamp
    p.db.put("planning_cases", changed)

    result = read()
    assert result["unlocked"] == before["unlocked"]
    assert result["board"]["project_status"] == before["board"]["project_status"]
    assert result["board"]["orders"] == before["board"]["orders"]
    expected = trail["approval"] if recorded else {
        "status": "UNVERIFIED", "reason": "APPROVAL_TIME_UNAVAILABLE", "ref": None,
    }
    assert result["board"]["receipt_trail"] == {**trail, "approval": expected}
    if recorded:
        assert result["implementation"]["status"] == before["implementation"]["status"]
        assert result["implementation"]["verified_at"] == receipt["verified_at"]
        assert result["receipt"]["verified_at"] == receipt["verified_at"]
    else:
        assert result["implementation"]["status"] == "UNVERIFIED"
        assert "receipt" not in result

    assert read() == result
    assert p.db.get("planning_cases", p.pid) == changed
    assert p.db.events(p.pid)["latest_cursor"] == cursor
    assert p.db.list("grants") == grants
