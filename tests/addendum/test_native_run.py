"""Isolated managed service. The simulated transport cannot serve as production acceptance."""
from types import SimpleNamespace
from threading import Lock
import json

from fastapi import HTTPException
import pytest

from scripts import desktop_service
from services.control_plane import native_receipt, workbench_roles
from services.control_plane.codex_session import Reply
from services.control_plane.native_planning import command
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_development_recovery import bound, checkpoint, ready, returned
from tests.addendum.test_native_dispatch import CLAIM, approved, board, finished, pilot, split, state, ticket
from tests.addendum.test_native_execution import submit


@pytest.fixture
def managed(finished, monkeypatch):
    p = finished
    approved(p, monkeypatch)
    p.team.guard = Lock()
    p.team.closed = False
    p.team.login = None
    p.team.close = lambda: setattr(p.team, "closed", True)
    p.queue, p.seen = [], []

    def respond(sid, packet):
        actor, answer = p.queue.pop(0)
        expected = p.db.get("host_capabilities", p.ids[f"seat-{actor}"])["declaration"]["identity"]["provider_session_id"]
        assert sid == expected
        p.seen.append(packet)
        idx = "run-" + str(len(p.seen))
        value = answer() if callable(answer) else answer
        return Reply(idx, value, ImportedUsage(ref="codex:" + idx, status="OBSERVED", input_tokens=37,
                                              output_tokens=3, source_ref=f"codex:{sid}:{idx}"))

    p.team.client.turn = respond
    return p


class Frames:
    """First private line starts the run. No further coordinator messages before EOF."""
    def __init__(self, start, slots):
        self.line = json.dumps(json.dumps(start)).encode()
        self.slots, self.sent = slots, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def send_bytes(self, value):
        self.sent.append(json.loads(value))

    def recv_bytes(self, _):
        if not self.line:
            raise EOFError
        value, self.line = self.line, None
        return value

    def poll(self, delay):
        assert delay > 0
        self.slots -= 1
        return self.slots < 0


def run(p):
    from services.control_plane.native_run import Driver

    p.team.driver = Driver(p.team)
    req = {"op": "run", "ticket": ticket(p)}
    response = command(p.team, req)
    assert response["status"] == "RUNNING"
    before = state(p)
    assert command(p.team, req)["id"] == response["id"] and state(p) == before
    return p.team.driver


def test_silent_managed_desktop_drives_an_independent_order_through_real_kernel_events(managed, tmp_path):
    p = managed
    path = "rounds/second/web/lessons/a.js"
    p.queue.extend([
        (0, CLAIM), (0, dict(action="ask", target="机主", text="May this lane add a new private input?")),
        (1, CLAIM), (1, dict(action="submit", summary="Web", split=split())),
        (12, dict(action="review", conclusion="PASSED", reason="valid split")),
        (2, CLAIM), (2, dict(action="ask", target="根协调者", text="Resolve this cross-lane conflict")),
        (7, CLAIM), (7, dict(action="files", write=[dict(path=path, content="independent")])),
        (7, submit("web example")), (12, dict(action="review", conclusion="PASSED", reason="verified example")),
    ])
    count = len(p.queue)
    channel = Frames({"op": "run", "ticket": ticket(p)}, count)
    server = SimpleNamespace(started=True, should_exit=False)
    desktop_service.coordinate(p.team, (channel, channel, None), server, lambda: True)
    assert channel.sent[0] == {"ready": True} and len(channel.sent) == 2
    assert channel.sent[1]["result"]["status"] == "RUNNING"
    assert p.team.closed and not p.queue
    s = state(p)
    work = s["engineering"]
    assert len(work["execution"]) == count and all(t["status"] == "APPLIED" for t in work["execution"])
    assert all(t["dispatch"]["run"] == channel.sent[1]["result"]["id"] for t in work["execution"])
    assert [m["status"] for m in work["messages"].values()] == ["RECORDED", "RECORDED"]
    assert (tmp_path / "workspaces" / p.pid / path).read_text() == "independent"
    tid = work["execution"][-1]["task"]
    assert p.db.get("tasks", tid)["status"] == "DONE"
    assert work["execution"][-1]["actor"] != work["execution"][-2]["actor"]
    assert sum(t["charged"] for t in work["execution"]) == count * 40
    native_receipt.history(p.db, s, checkpoint=True)


def test_wait_resume_once_does_not_grant_requested_increment(managed):
    p = managed
    driver = run(p)
    for actor in range(3):
        p.queue.extend([(actor, CLAIM), (actor, dict(action="ask", target="机主", text="Allow new input?"))])
    for _ in range(7):
        driver.tick()
    before = state(p)
    for _ in range(3):
        driver.tick()
    assert before == state(p) and len(p.seen) == 6
    view = board(p)["dispatch"]
    assert view["status"] == "WAITING" and len(view["waiting"]) == 3
    m = next(iter(before["engineering"]["messages"].values()))
    action = workbench_roles.Message(action="answer", task_id=m["task_id"], message_id=m["id"],
                                    text="Decline. Keep original scope.")
    for _ in range(2):
        workbench_roles.message(p.db, p.pid, "OWNER", action)
    p.queue.extend([(0, {"action": "close"}), (0, dict(action="files", write=[dict(path="outside", content="x")]))])
    for _ in range(2):
        driver.tick()
    after = state(p)
    assert after["authorization"] == before["authorization"] and after["bindings"] == before["bindings"]
    assert after["engineering"]["execution"][-1]["status"] == "REJECTED"
    assert [t.get("action") for t in after["engineering"]["execution"]].count("close") == 1
    assert sum(m["status"] == "RECORDED" for m in after["engineering"]["messages"].values()) == 2


def test_pause_replay_and_temporary_disconnect_do_not_dispatch(managed, monkeypatch):
    p = managed
    driver = run(p)
    p.queue.append((0, CLAIM))
    pause = {"op": "pause_run", "ticket": board(p)["dispatch"]["control"]}
    paused = command(p.team, pause)
    assert paused["status"] == "PAUSED"
    before = state(p)
    assert command(p.team, pause)["status"] == "PAUSED"
    with pytest.raises(HTTPException):
        command(p.team, {"op": "next"})
    with pytest.raises(HTTPException):
        command(p.team, {"op": "next_ready", "ticket": ticket(p)})
    driver.tick()
    assert not p.seen and state(p) == before
    assert command(p.team, {"op": "resume_run", "ticket": paused["control"]})["status"] == "RUNNING"
    with pytest.raises(HTTPException):
        command(p.team, pause)
    with monkeypatch.context() as cut:
        cut.setattr(p.team, "live", lambda: False)
        driver.tick()
        assert not p.seen
    driver.tick()
    assert not p.queue
    p.db.update("planning_cases", p.pid, {"revoked": True})
    driver.tick()
    assert len(p.seen) == 1


def test_repeated_rejections_park_one_task_and_unknown_result_is_not_retried(managed):
    p = managed
    driver = run(p)
    invalid = {"action": "claim", "target": "impersonated"}
    p.queue.extend([(0, invalid), (0, invalid), (1, CLAIM)])
    for _ in range(3):
        driver.tick()
    assert not p.queue
    rows = board(p)["orders"]
    assert not rows[0]["attempt_id"] and rows[1]["phase"] == "RUNNING"

    def interrupted():
        raise OSError("channel closed before settlement")

    p.queue.append((1, interrupted))
    driver.tick()
    before = state(p)
    pending = before["engineering"]["execution"][-1]
    assert pending["status"] == "RESERVED" and pending["reserved"] > 0
    driver.tick()
    assert state(p) == before and len(p.seen) == 4
    assert board(p)["dispatch"]["status"] == "RECONCILE"


def test_restart_recovers_only_after_live_checkpoint_and_reconciles_after_sleep(managed, monkeypatch):
    from datetime import timedelta
    from services.control_plane import native_checkpoint
    from services.control_plane.native_run import Driver

    p = managed
    start_key = ticket(p)
    run(p)
    snap = native_checkpoint.capture(p.db, p.team)
    # An inert DB image, even with a replayed start request, must not adopt the run.
    p.team.driver = Driver(p.team)
    assert command(p.team, {"op": "run", "ticket": start_key})["status"] == "DETACHED"
    p.team.driver.tick()
    assert not p.seen
    native_checkpoint.restore(p.db, p.team, p.team.client, snap)
    p.team.driver.restore(p.db)
    p.queue.append((0, CLAIM))
    p.team.driver.tick()
    assert not p.queue
    saved = state(p)
    p.team.driver.last_tick -= timedelta(minutes=5)
    history = native_receipt.history
    checks = []

    def reconcile(*args, **kwargs):
        checks.append(kwargs.get("checkpoint"))
        return history(*args, **kwargs)

    monkeypatch.setattr(native_receipt, "history", reconcile)
    saved["engineering"]["execution"][0]["charged"] += 1
    p.db.put("planning_cases", saved, expected_version=saved["version"])
    p.team.driver.tick()
    assert checks == [True] and len(p.seen) == 1 and board(p)["dispatch"]["status"] == "NEEDS_ATTENTION"


def test_run_requires_original_approved_decision_and_managed_transport(managed):
    from services.control_plane.native_run import Driver

    p = managed
    before = state(p)
    with pytest.raises(HTTPException):
        command(p.team, {"op": "run", "ticket": ticket(p)})
    p.team.driver = Driver(p.team)
    for extra in ({"ticket": "stale"}, {"ticket": ticket(p), "answer": CLAIM}):
        with pytest.raises(HTTPException):
            command(p.team, {"op": "run", **extra})
    assert state(p) == before
    before["engineering"]["receipt"]["digest"] = "b" * 64
    p.db.put("planning_cases", before, expected_version=before["version"])
    with pytest.raises(HTTPException, match="approval event"):
        command(p.team, {"op": "run", "ticket": ticket(p)})
    assert not state(p)["engineering"].get("autonomy") and not p.seen


def test_serialized_recovery_does_not_change_seat_or_lose_pause(managed):
    from services.control_plane import native_checkpoint
    from services.control_plane.native_run import Driver

    p = managed
    driver = run(p)
    with p.team.guard:
        driver.tick()
    paused = command(p.team, {"op": "pause_run", "ticket": board(p)["dispatch"]["control"]})
    snap = native_checkpoint.capture(p.db, p.team)
    native_checkpoint.restore(p.db, p.team, p.team.client, snap)
    p.team.driver = Driver(p.team)
    p.team.driver.restore(p.db)
    p.team.driver.tick()
    assert not p.seen and board(p)["dispatch"]["status"] == "PAUSED"
    command(p.team, {"op": "resume_run", "ticket": paused["control"]})
    p.team.client = SimpleNamespace(**vars(p.team.client))
    p.team.driver.tick()
    assert not p.seen and board(p)["dispatch"]["status"] == "DETACHED"


def test_no_automatic_dispatch_after_eof_or_unverified_port_pair(managed):
    p = managed
    before = state(p)
    channel = Frames({"op": "run", "ticket": ticket(p)}, 0)
    server = SimpleNamespace(started=True, should_exit=False)
    desktop_service.coordinate(p.team, (channel, channel, None), server, lambda: False)
    assert channel.sent == [{"ready": False}, desktop_service.UNAVAILABLE]
    assert p.team.closed and not p.seen and state(p) == before
    p.team.closed = False
    second = Frames({"op": "run", "ticket": ticket(p)}, 0)
    desktop_service.coordinate(p.team, (second, second, None), server, lambda: True)
    assert second.sent[1]["result"]["status"] == "RUNNING"
    assert p.team.closed
    p.team.driver.tick()
    assert not p.seen and not state(p)["engineering"].get("execution")


def test_verified_workbench_may_pause_during_a_turn_and_only_owner_resumes_it(managed, monkeypatch, tmp_path):
    from services.control_plane import windows_consent
    from tests.addendum.test_owner_session import install, tab

    p = managed
    p.team.broker = object()
    p.team.command_guard = Lock()
    p.team.view = lambda db: {"status": "CONNECTED" if p.team.live() else "DISCONNECTED"}
    driver = run(p)
    api = install(tmp_path, p.instance, p.team)
    url = "/api/v1/workbench/projects/" + p.pid
    owner, other = tab(), tab()
    prompts = []
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: prompts.append(True))
    before = state(p)
    public = api.get(url, headers=other).json()
    assert public["dispatch"]["status"] == "RUNNING" and "control" not in public["dispatch"]
    assert "dispatch_ticket" not in public["board"] and before == state(p)
    assert api.post(url + "/unlock", headers=owner).status_code == 200

    def post(body, headers=owner):
        return api.post(url + "/dispatch", json=body, headers=headers)

    current = api.get(url, headers=owner).json()["dispatch"]
    pause = dict(action="pause", control=current["control"])
    assert post(pause, other).status_code == 403
    for invalid in (dict(pause, action="run"), dict(pause, actor="OWNER"), dict(pause, answer=CLAIM)):
        assert post(invalid).status_code == 422
    assert before == state(p)

    def during():
        response = api.get(url, headers=owner).json()
        assert response["native"]["status"] == "BUSY" and response["dispatch"]["in_flight"]
        assert post(pause).json()["status"] == "PAUSED"
        return CLAIM

    p.queue.append((0, during))
    driver.tick()
    paused = state(p)
    turn = paused["engineering"]["execution"][-1]
    assert turn["status"] == "REJECTED" and turn["charged"] == 40
    assert not board(p)["orders"][0]["attempt_id"]
    retry = post(pause).json()
    assert retry["status"] == "PAUSED" and state(p) == paused
    with pytest.raises(HTTPException):
        command(p.team, {"op": "resume_run", "ticket": retry["control"]})
    resume = dict(action="resume", control=retry["control"])
    assert post(resume, other).status_code == 403
    driver.tick()
    assert state(p) == paused
    assert post(resume).json()["status"] == "RUNNING"
    restored = state(p)
    assert post(resume).json()["status"] == "RUNNING" and state(p) == restored
    assert post(pause).status_code == 409
    p.queue.append((0, CLAIM))
    driver.tick()
    assert board(p)["orders"][0]["phase"] == "RUNNING" and prompts == [True]
    assert before["authorization"] == state(p)["authorization"]
    assert before["engineering"]["receipt"] == state(p)["engineering"]["receipt"]
    native_receipt.history(p.db, state(p), checkpoint=True)
    assert api.post(url + "/lock", headers=owner).status_code == 200
    assert post(pause).status_code == 403


def test_owner_can_return_while_an_unrelated_dispatch_is_using_the_channel(managed, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from services.control_plane import windows_consent
    from tests.addendum.test_owner_session import install, tab

    p = managed
    driver = run(p)
    p.team.broker = object()
    p.team.command_guard = Lock()
    p.team.view = lambda db: {"status": "CONNECTED"}
    api = install(tmp_path, p.instance, p.team)
    url = "/api/v1/workbench/projects/" + p.pid
    owner, prompts = tab(), []
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: prompts.append(True))
    p.queue.extend([(0, CLAIM), (0, dict(action="ask", target="机主", text="New scope?"))])
    driver.tick()
    driver.tick()
    m = next(iter(state(p)["engineering"]["messages"].values()))
    body = dict(action="answer", task_id=m["task_id"], message_id=m["id"], text="No change.")
    for endpoint, data, value in (("/unlock", {}, CLAIM), ("/messages", body, dict(
            action="ask", target="根协调者", text="Cross-group issue"))):
        entered, settle = Event(), Event()

        def busy():
            entered.set()
            assert settle.wait(8)
            return value

        p.queue.append((1, busy))
        with ThreadPoolExecutor(2) as pool:
            turn = pool.submit(driver.tick)
            assert entered.wait(8)
            try:
                reply = pool.submit(api.post, url + endpoint, headers=owner, json=data)
                # A busy model must neither run a second private operation nor discard this request.
                with pytest.raises(TimeoutError):
                    reply.result(timeout=0.3)
            finally:
                settle.set()
            turn.result(timeout=8)
            assert reply.result(timeout=8).status_code == 200
    after = state(p)["engineering"]
    assert prompts == [True] and after["messages"][m["id"]]["status"] == "ANSWERED"
    assert len(after["execution"]) == 4 and all(t["status"] == "APPLIED" for t in after["execution"])
    assert not p.queue


@pytest.mark.parametrize("ready", ["uncapped"], indirect=True)
def test_ambiguous_metering_stops_before_any_automatic_reissue(managed):
    from services.control_plane.codex_session import TurnFailure

    p = managed
    driver = run(p)

    def ambiguous():
        raise TurnFailure(ImportedUsage(ref="codex:ambiguous"), "USAGE_AMBIGUOUS")

    p.queue.extend([(0, ambiguous), (0, CLAIM)])
    driver.tick()
    saved = state(p)
    entry = saved["engineering"]["execution"][-1]
    assert entry["failure"] == "USAGE_AMBIGUOUS" and entry["charged"] == entry["reserved"] > 0
    driver.tick()
    assert len(p.seen) == 1 and state(p) == saved
    assert board(p)["dispatch"]["status"] == "RECONCILE" and board(p)["execution"]["blocked"]
    assert not board(p)["orders"][0]["attempt_id"]
    with pytest.raises(HTTPException):
        command(p.team, {"op": "resume_run", "ticket": board(p)["dispatch"]["control"]})
    native_receipt.history(p.db, state(p), checkpoint=True)


@pytest.mark.parametrize("ready", ["uncapped"], indirect=True)
def test_normal_completed_claim_without_meter_readings_keeps_its_reserved_charge(managed):
    p = managed
    driver = run(p)
    respond = p.team.client.turn

    def missing(sid, packet):
        return Reply("unmeasured", CLAIM, ImportedUsage(ref="codex:unmeasured"))

    p.team.client.turn = missing
    driver.tick()
    p.team.client.turn = respond
    p.queue.append((0, dict(action="ask", target="机主", text="Do we need a change?")))
    driver.tick()
    first, second = state(p)["engineering"]["execution"]
    assert first["charged"] == first["reserved"] and first["status"] == second["status"] == "APPLIED"
    assert not p.queue and second["action"] == "ask"
    native_receipt.history(p.db, state(p), checkpoint=True)


def test_exhausting_only_the_first_specialty_does_not_report_a_project_budget_stop(managed):
    p = managed
    driver = run(p)
    respond = p.team.client.turn

    def exact(sid, packet):
        assert packet["tokens_left"] == 40000
        usage = ImportedUsage(ref="codex:full", source_ref=f"codex:{sid}:full", status="OBSERVED",
                              input_tokens=39999, output_tokens=1)
        return Reply("full", CLAIM, usage)

    p.team.client.turn = exact
    driver.tick()
    p.team.client.turn = respond
    assert not board(p)["execution"]["blocked"]
    p.queue.append((1, CLAIM))
    driver.tick()
    assert not p.queue and board(p)["orders"][1]["phase"] == "RUNNING"


def test_board_polling_cannot_starve_private_dispatch_or_run_past_eof(managed, monkeypatch):
    p = managed
    clock = [0.0]
    monkeypatch.setattr(desktop_service, "monotonic", lambda: clock[0], raising=False)

    class Dashboard(Frames):
        def poll(self, delay):
            if clock[0] >= 0.81:
                return True  # EOF has priority over another call.
            if delay < 0.1:
                clock[0] += max(0, delay)
                return False
            clock[0] += 0.1
            self.line = json.dumps(json.dumps({"op": "board"})).encode()
            return True

    pipe = Dashboard({"op": "run", "ticket": ticket(p)}, 0)
    server = SimpleNamespace(started=True, should_exit=False)
    p.queue.extend([(0, CLAIM), (0, dict(action="ask", target="机主", text="Dependency?"))])
    desktop_service.coordinate(p.team, (pipe, pipe, None), server, lambda: True)
    assert len(pipe.sent) >= 8 and not p.queue and p.team.closed
    assert [e["action"] for e in state(p)["engineering"]["execution"]] == ["claim", "ask"]
