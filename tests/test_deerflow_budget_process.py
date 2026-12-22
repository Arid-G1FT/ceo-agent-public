"""Use independent interpreters and synthetic ledgers. No provider network is involved."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
MAIN = "real-usage-ledger.json"
HISTORY = "real-parallel-usage-ledger.json"


def new_book(path, requests=0, total=0):
    path.write_text(json.dumps({"request_count": requests, "total_tokens": total, "reserved_tokens": 0,
                               "cash_cost_cny": 0, "records": []}), encoding="utf-8")


def race(directory, actions, requests, tokens):
    processes = []
    gate = directory / uuid4().hex
    gate.mkdir()
    try:
        for index, (action, book, arg) in enumerate(actions):
            interpreter = sys.executable
            if action == "meter":
                venv = ROOT / ".tools/deerflow-ec3f3d4/backend/.venv"
                interpreter = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            env = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if name in os.environ}
            env.update(HOME=str(directory), USERPROFILE=str(directory), TEMP=str(directory), TMP=str(directory), PYTHONUTF8="1",
                       PYTHON_DOTENV_DISABLED="1", HF_HUB_OFFLINE="1", LANGSMITH_TRACING="false",
                       CEO_AGENT_LEDGER=str(directory / "data" / book),
                       CEO_AGENT_MAX_REQUESTS=str(requests), CEO_AGENT_MAX_TOKENS=str(tokens),
                       CEO_DEERFLOW_ATTEMPT_ID=str(uuid4()), CEO_DEERFLOW_DEEPSEEK_LIVE="1")
            processes.append(subprocess.Popen([str(interpreter), "-B", str(Path(__file__).resolve()),
                                               str(directory), str(gate), str(index), action, str(arg)],
                                              cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8"))
        deadline = time.monotonic() + 45
        while not all((gate / f"ready-{i}").exists() for i in range(len(processes))):
            if time.monotonic() >= deadline or any(p.poll() is not None for p in processes):
                raise RuntimeError("Budget worker failed before reaching the race.")
            time.sleep(0.02)
        (gate / "go").touch(exist_ok=False)
        outcomes = []
        for process in processes:
            output, errors = process.communicate(timeout=30)
            assert process.returncode == 0, errors
            outcomes.append(output.strip())
        return sorted(outcomes)
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


def worker(directory, gate, index, action, arg):
    sys.path.insert(0, str(ROOT))
    from adapters.executors.kimi_code import provider
    provider.ROOT = directory
    if action == "meter":
        import httpx
        from adapters.executors.deerflow.metered_deepseek import _account, MODEL, BASE
        request = httpx.Request("POST", BASE + "/chat/completions",
                                json={"model": MODEL, "messages": [{"role": "user", "content": "Synthetic."}], "max_tokens": 8})
    # Widen the read/modify/write interval on the real implementation.
    original = Path.read_text
    def slow_read(path, *args, **kwargs):
        value = original(path, *args, **kwargs)
        if path.parent == directory / "data":
            time.sleep(0.15)
        return value
    Path.read_text = slow_read
    if action == "crash_after_reserve":
        original_replace = Path.replace
        def die_after_replace(source, target):
            original_replace(source, target)
            os._exit(0)
        Path.replace = die_after_replace
    (gate / f"ready-{index}").touch(exist_ok=False)
    deadline = time.monotonic() + 40
    while not (gate / "go").exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("Budget race did not start.")
        time.sleep(0.005)
    try:
        if action == "meter":
            with _account(request) as usage:
                usage.update(tokens=2, usage_status="AUDITED", status="SUCCEEDED")
        elif action == "settle":
            provider.settle(arg, 10, tokens=3, usage_status="AUDITED", status="SUCCEEDED")
        else:
            provider.reserve(f"process-{index}", "synthetic", int(arg))
    except provider.ProviderError as error:
        if error.status_code != 429:
            raise
        print("denied")
    else:
        print("admitted")


def test_two_processes_compete_for_last_request_or_last_tokens(tmp_path):
    for case, limits in (("request", (1, 1000)), ("tokens", (10, 10))):
        directory = tmp_path / case
        data = directory / "data"
        data.mkdir(parents=True)
        new_book(data / MAIN)
        new_book(data / HISTORY)
        assert race(directory, [("reserve", MAIN, 10)] * 2, *limits) == ["admitted", "denied"]
        book = json.loads((data / MAIN).read_text(encoding="utf-8"))
        assert (book["request_count"], book["reserved_tokens"], len(book["records"])) == (1, 10, 1)


def test_model_transport_and_legacy_writer_share_project_ceiling(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    new_book(data / MAIN)
    new_book(data / HISTORY, requests=1)
    assert race(tmp_path, [("meter", MAIN, 0), ("reserve", HISTORY, 10)], 2, 120000) == ["admitted", "denied"]
    assert sum(json.loads(p.read_text(encoding="utf-8"))["request_count"] for p in (data / MAIN, data / HISTORY)) == 2


def test_two_settlements_are_both_retained(tmp_path, monkeypatch):
    from adapters.executors.kimi_code import provider
    data = tmp_path / "data"
    data.mkdir()
    new_book(data / MAIN)
    new_book(data / HISTORY)
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(data / MAIN))
    receipts = [provider.reserve(str(i), "synthetic", 10)[0] for i in range(2)]
    assert race(tmp_path, [("settle", MAIN, key) for key in receipts], 60, 120000) == ["admitted", "admitted"]
    book = provider.load_ledger()
    assert (book["total_tokens"], book["reserved_tokens"]) == (6, 0)
    assert all(row["reconciliation_status"] == "SETTLED" for row in book["records"])


def test_unknown_usage_blocks_both_project_ledgers(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    new_book(data / MAIN)
    new_book(data / HISTORY, requests=1)
    history = json.loads((data / HISTORY).read_text(encoding="utf-8"))
    history.update(reserved_tokens=8, records=[{"reconciliation_status": "PENDING", "reserved_tokens": 8}])
    (data / HISTORY).write_text(json.dumps(history), encoding="utf-8")
    assert race(tmp_path, [("reserve", MAIN, 10), ("meter", MAIN, 0)], 80, 120000) == ["denied", "denied"]
    assert json.loads((data / MAIN).read_text(encoding="utf-8"))["request_count"] == 0


def test_owner_exit_releases_lock_and_preserves_reservation(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    new_book(data / MAIN)
    new_book(data / HISTORY)
    assert race(tmp_path, [("crash_after_reserve", MAIN, 10)], 1, 1000) == [""]
    book = json.loads((data / MAIN).read_text(encoding="utf-8"))
    assert (book["request_count"], book["reserved_tokens"]) == (1, 10)
    assert race(tmp_path, [("reserve", MAIN, 10)], 1, 1000) == ["denied"]
    assert race(tmp_path, [("settle", MAIN, book["records"][0]["receipt_id"])], 1, 1000) == ["admitted"]
    assert json.loads((data / MAIN).read_text(encoding="utf-8"))["reserved_tokens"] == 0


def test_meter_rejects_wrong_ledger_path_before_reading_it(tmp_path, monkeypatch):
    import pytest
    from adapters.executors.kimi_code import provider
    monkeypatch.setattr(provider, "ROOT", tmp_path)
    wrong = tmp_path / "not-the-project-ledger.json"
    wrong.write_text("Not a ledger", encoding="utf-8")
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(wrong))
    with pytest.raises(ValueError, match="existing project ledger"):
        provider.reserve("synthetic", "test", 10, require_project_books=True)
    assert not wrong.with_name(wrong.name + ".lock").exists()


if __name__ == "__main__":
    worker(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:])
