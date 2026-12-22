from datetime import datetime, timedelta, timezone

import pytest

from scripts import verify_shutdown_window as verifier


def test_cloud_timer_must_fall_between_shutdown_and_next_boot():
    due = datetime(2026, 11, 18, 15, tzinfo=timezone.utc)
    registered, finished = due - timedelta(minutes=8), due + timedelta(seconds=1)
    evidence = [
        {"id": 13, "utc": (due - timedelta(minutes=4)).isoformat()},
        {"id": 12, "utc": (due + timedelta(hours=7)).isoformat()},
    ]
    result = verifier.match_shutdown(registered, due, finished, evidence)
    assert result["shutdown_utc"] == evidence[0]["utc"] and result["boot_utc"] == evidence[1]["utc"]
    for events in ([], evidence[:1], evidence[1:], [*evidence, {"id": 12, "utc": due.isoformat()}],
                   [*evidence, {"id": 13, "utc": finished.isoformat()}]):
        with pytest.raises(ValueError):
            verifier.match_shutdown(registered, due, finished, events)
    with pytest.raises(ValueError):
        verifier.match_shutdown(due - timedelta(minutes=1), due, finished, evidence)
