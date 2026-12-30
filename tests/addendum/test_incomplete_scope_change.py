"""A historical scope change must not obscure other approval evidence."""
from copy import deepcopy

import pytest

from services.control_plane import workbench_owner
from tests.addendum.test_missing_round_identity import read, snapshot
from tests.addendum.test_outcome_observations import live
from tests.addendum.test_reviewed_dispatch import BUILD
from tests.addendum.test_role_workbench import pilot, team


@pytest.mark.parametrize(("times", "pending"), [
    (["2026-02-01T01:00:00Z"], []),
    ([...], [1]),
    (["2026-02-01T01:00:00Z", ..., "2026-02-02 09:00:00"], [2]),
    ([None, "2026-02-01T01:00:00+08:00", " ", "bad", 17, "2026-02-30T00:00:00Z"], [1, 3, 4, 5, 6]),
], ids=["complete", "missing", "mixed", "invalid"])
def test_increment_times_are_checked_individually(live, times, pending):
    p, client, url, headers = live
    original = p.db.get("planning_cases", p.pid)
    state = deepcopy(original)
    changes = state.setdefault("changes", {})
    # Neither a proposal nor a receipt without a scope delta occupies a history slot.
    changes["a"] = {"receipt": {"delta": {}}}
    changes["b"] = {"result": {"decision": "synthetic"}, "receipt": {"digest": "b" * 64}}
    valid = []
    for index, timestamp in enumerate(times, 1):
        entry = {"digest": str(index) * 64, "delta": {p.last: {"tools": ["text"]}}}
        if timestamp is not ...:
            entry["verified_at"] = timestamp
        changes[f"change-{index}"] = {"result": {"decision": "synthetic"}, "receipt": entry}
        if index not in pending:
            valid.append(entry)
    # Establish the same applied decisions and digests before varying only time.
    complete = deepcopy(state)
    for index in pending:
        complete["changes"][f"change-{index}"]["receipt"]["verified_at"] = "2026-02-01T01:00:00Z"
    p.db.put("planning_cases", complete)
    try:
        before = read(client, url, headers)
        assert before["board"]["receipt_trail"]["approval"]["status"] == "RECORDED"
        assert before["implementation"]["status"] == "ACTIVE"
        assert before["implementation"] == workbench_owner.implementation(p.db, complete, BUILD, p.instance)
        p.db.put("planning_cases", state)
        stable = snapshot(p)
        data = read(client, url, headers)
        assert read(client, url, headers) == data
        assert snapshot(p) == stable
        assert data == {**before, "implementation": data["implementation"]}
        expected = {**before["implementation"], "increments": valid}
        if ... in times:
            # The original stop path could not identify a target without this key.
            expected.pop("revoke_digest")
        else:
            raw = workbench_owner.implementation(p.db, state, BUILD, p.instance)
            expected["revoke_digest"] = raw["revoke_digest"]
        if pending:
            expected["unverified_increments"] = [
                {"position": i, "status": "UNVERIFIED", "reason": "APPROVAL_TIME_UNAVAILABLE"}
                for i in pending
            ]
        assert data["implementation"] == expected
        p.db.put("planning_cases", complete)
        assert read(client, url, headers) == before
    finally:
        p.db.put("planning_cases", original)
