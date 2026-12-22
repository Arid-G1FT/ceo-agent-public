from concurrent.futures import ThreadPoolExecutor

from scripts.master_ntfy_handset_probe import send_once


def test_unconfigured_channel_leaves_no_claim(tmp_path, monkeypatch):
    monkeypatch.delenv("CEO_AGENT_NTFY_TOPIC", raising=False)
    assert send_once(tmp_path, lambda *_: 1 / 0)["status"] == "UNCONFIGURED"
    assert not list(tmp_path.iterdir())


def test_overlapping_jobs_publish_at_most_once(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_NTFY_TOPIC", "synthetic-test-only")
    calls = []

    def accepted(title, content):
        calls.append((title, content))
        return {"status": "sent", "id": "TestMessage01"}

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: send_once(tmp_path, accepted), range(2)))
    assert len(calls) == 1 and "CEO-1118-01" in calls[0][1]
    receipt = send_once(tmp_path, accepted)
    assert receipt == {"status": "CHANNEL_ACCEPTED", "message_id": "TestMessage01",
                       "handset": "AWAITING_CONFIRMATION", "test_code": "CEO-1118-01"}
    assert receipt in results


def test_ambiguous_delivery_stays_claimed(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_NTFY_TOPIC", "synthetic-test-only")

    def unknown(*_):
        raise TimeoutError("synthetic private detail")

    assert send_once(tmp_path, unknown)["status"] == "UNKNOWN"
    assert send_once(tmp_path, lambda *_: 1 / 0)["status"] == "UNKNOWN"
    assert all("private detail" not in p.read_text() for p in tmp_path.iterdir())
