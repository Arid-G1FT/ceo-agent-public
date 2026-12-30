"""An unverified approval on the project board must not change who can stop it."""

from copy import deepcopy

import pytest

from services.control_plane import workbench_owner
from tests.addendum.test_reviewed_dispatch import BUILD, pilot
from tests.addendum.test_role_workbench import team


@pytest.mark.parametrize("timestamp", [None, "", " \t"])
def test_unverified_time_preserves_only_the_original_stop_reference(team, timestamp):
    p = team
    state = p.db.get("planning_cases", p.pid)
    args = p.db, state, BUILD, p.instance
    original = workbench_owner.implementation(*args)
    assert original["status"] == "ACTIVE"
    state["engineering"]["receipt"]["verified_at"] = timestamp
    unchanged = deepcopy(state)

    # The stop request and continuation still use the original, unredacted record.
    current = workbench_owner.implementation(*args)
    assert current["status"] == "ACTIVE"
    assert current["verified_at"] == timestamp
    assert current["revoke_digest"] != original["revoke_digest"]
    expected = {"status": "UNVERIFIED", "revoke_digest": current["revoke_digest"]}
    assert workbench_owner.implementation_readback(*args) == expected
    assert workbench_owner.implementation_readback(*args) == expected
    assert state == unchanged


@pytest.mark.parametrize("case", ["missing", "revoked", "completed", "expired", "other_scope"])
def test_unverified_time_never_creates_a_stop_reference(team, case):
    p = team
    state = p.db.get("planning_cases", p.pid)
    args = p.db, state, BUILD, p.instance
    assert workbench_owner.implementation_readback(*args) == workbench_owner.implementation(*args)
    receipt = state["engineering"]["receipt"]
    receipt["verified_at"] = None
    if case == "missing":
        del receipt["verified_at"]
    elif case == "revoked":
        state["revoked"] = True
    elif case == "completed":
        p.db.update("projects", p.pid, {"status": "COMPLETED"})
    elif case == "expired":
        receipt["expires_at"] = "2000-01-01T00:00:00+00:00"
    elif case == "other_scope":
        receipt["scope"] = "Different scope"
    assert workbench_owner.implementation_readback(*args) == {"status": "UNVERIFIED"}
