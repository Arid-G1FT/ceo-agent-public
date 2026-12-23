"""Disposable API/transport fixtures; none provides a real commercial host session."""
from copy import copy, deepcopy
import importlib.util
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from services.control_plane import native_admission
from services.control_plane.native_planning import bound_roster, command
from services.control_plane.planning import engineering, participant
from tests.addendum.test_native_execution import ready, state
from tests.addendum.test_reviewed_dispatch import pilot
from tests.addendum.test_native_team import registration


def test_both_host_helpers_read_same_static_catalog(lab, monkeypatch):
    root = Path(__file__).resolve().parents[2] / "dsh-plugin" / "ceo-agent" / "scripts"
    monkeypatch.syspath_prepend(str(root))
    spec = importlib.util.spec_from_file_location("seat_diagnostics", root / "ceo_agent.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    calls = []
    def read(method, path):
        calls.append((method, path))
        r = lab.client.request(method, path)
        r.raise_for_status()
        return r.json()
    monkeypatch.setattr(script, "request", read)
    for source in ("codex-plugin", "dsh-plugin"):
        monkeypatch.setenv("CEO_AGENT_PLUGIN_SOURCE", source)
        args = script.build_parser().parse_args(["host", "engineering-seat-providers", "--payload", "{}"])
        result = script.execute(args)
        rows = {r["harness"]: r for r in result["providers"]}
        assert result["write_authority"] == "NONE" and result["session_verified"] is False
        assert rows["codex"]["admission"] == "REQUIRES_LIVE_BOUND_ROSTER_AND_OWNER_SCOPE"
        assert rows["dsh"]["identity_source"] == "TOOL_RUN_CONTEXT_AGENT_ID_LOCAL_OBSERVATION"
        assert rows["dot"]["admission"] == "NO_INDEPENDENT_PRIVATE_SEAT_VERIFIER"
        assert rows["dsh"]["admission"] == "REQUIRES_PINNED_PRIVATE_SDK_ROSTER_OWNER_SCOPE_AND_EXTERNAL_GRANT"
        with pytest.raises(ValueError, match="takes no identity"):
            script.v2_request("host", "engineering-seat-providers", {"identity": "codex"})
    assert calls == [("GET", "/api/v2/host/engineering-seat-providers")] * 2
    assert not any(lab.db.list(k) for k in ("projects", "grants", "host_capabilities", "attempts", "reviews"))


@pytest.mark.parametrize(("harness", "reason"), [("dot", "DOT_NO_KERNEL_VERIFIABLE_PER_SEAT_CALLER"),
    ("dsh", "DSH_RUNTIME_OBSERVATION_NOT_PRIVATE_SEAT_PROOF"), ("custom", "NO_PRIVATE_ENGINEERING_ADAPTER")])
def test_declared_host_is_not_engineering_authority(pilot, harness, reason):
    p = pilot
    spec = deepcopy(p.spec)
    keys = ("lead", *spec["executors"], "judge")
    ids = [p.lab.cap(k + "-declared", harness=harness)["capability_id"] for k in keys]
    spec.update(lead=ids[0], executors=ids[1:-1], reviewer=ids[-1])
    original = state(p)
    with pytest.raises(HTTPException) as exc:
        engineering.begin(p.db, p.pid, ids[0], original["version"], spec)
    assert (exc.value.status_code, exc.value.detail) == (403, reason)
    assert state(p) == original and not p.db.list("tasks") and not p.db.list("attempts")


@pytest.mark.parametrize("harness", ["codex", "dsh", "dot"])
def test_claim_requires_private_channel_not_account_label(ready, harness):
    p = ready
    receiver = state(p)["bindings"][p.first]["handoff"]["receiver"]
    person = participant(p.db, receiver)
    cap = ({"capability_id": receiver, "declaration": person} if harness == "codex" else
           p.lab.cap("new-" + harness, harness=harness))
    result = p.lab.claim(p.first, cap, "claim", status=403)
    assert result["detail"] == "live workbench channel required"
    assert not p.db.get("tasks", p.first)["attempt_ids"]


def test_roster_requires_installed_driver_and_actual_bound_participants(ready):
    p = ready
    assert bound_roster(p.db, p.team)["project_id"] == p.pid
    people = [participant(p.db, a) for a in p.team.actors]
    assert native_admission.CODEX.matches_roster(p.team, people)
    for broken in ("agent", "session", "model", "root", "host"):
        rows = deepcopy(people)
        if broken == "agent":
            rows[-1]["identity"]["agent_id"] = rows[1]["identity"]["agent_id"]
        elif broken == "session":
            rows[-1]["identity"]["provider_session_id"] = rows[1]["identity"]["provider_session_id"]
        elif broken == "model":
            rows[1]["model"] += "-changed"
        elif broken == "root":
            rows[0]["identity"]["provider_session_id"] = "not-the-bound-root"
        else:
            rows[1]["identity"]["harness"] = "dsh"
        assert not native_admission.CODEX.matches_roster(p.team, rows)
    before = state(p)
    other = copy(p.team)
    for unsupported in (None, "codex", SimpleNamespace(harness="codex")):
        other.seat_verifier = unsupported
        with pytest.raises(HTTPException, match="no supported private"):
            command(other, {"op": "next"})
    # Structural reconnection can inspect an offline channel but can never act on it.
    other.seat_verifier = native_admission.CODEX
    other.live = lambda: False
    assert bound_roster(p.db, other) == before
    with pytest.raises(HTTPException, match="native roster unavailable"):
        command(other, {"op": "next"})
    assert state(p) == before and not p.db.list("attempts")


def test_nonconfirming_reference_driver_can_preview_not_approve(registration, lab, monkeypatch):
    """Only this test process installs a structural reference driver; it cannot verify a live seat."""
    from types import MappingProxyType
    from uuid import uuid4
    from services.control_plane import native_team, native_seat_history, windows_consent
    from services.control_plane.host_common import fingerprint
    from tests.addendum.test_native_team import BUILD
    class PreviewOnly:
        harness = "fixture-preview"
        def matches_roster(self, team, declarations):
            return bool(declarations and all(p["identity"]["harness"] == self.harness for p in declarations)
                        and team.root == declarations[0]["identity"]["provider_session_id"]
                        and team.client.threads == {p["identity"]["provider_session_id"]: p["model"]
                                                   for p in declarations[1:]})
        def confirmed(self, team):
            return False
    driver = PreviewOnly()
    monkeypatch.setattr(native_admission, "_DRIVERS", MappingProxyType({"codex": native_admission.CODEX,
                                                                       driver.harness: driver}))
    db, pid, instance, _, codex = registration
    def fixture_seats(prefix):
        rows = [db.insert("host_capabilities", lab.cap(prefix + str(index), harness=driver.harness))
                for index in range(len(codex))]
        return [r["capability_id"] for r in rows], [r["declaration"] for r in rows]
    current, declarations = fixture_seats("old")
    replacement, _ = fixture_seats("new")
    team = native_team.Controller(None, pid, BUILD, instance, str(uuid4()))
    team.seat_verifier = driver
    team.actors, team.root = current, declarations[0]["identity"]["provider_session_id"]
    team.client = SimpleNamespace(live=lambda: True, threads={
        p["identity"]["provider_session_id"]: p["model"] for p in declarations[1:]})
    before = db.get("planning_cases", pid)
    offer = team.view(db)
    assert offer["status"] == "READY" and native_admission.recorded_driver(offer) is driver
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: None)
    with pytest.raises(HTTPException, match="native seats unavailable"):
        team.act(db, native_team.Command(action="succeed", digest=offer["digest"]), None)
    from services.control_plane import native_controls
    with pytest.raises(HTTPException, match="no native file controls verifier"):
        native_controls.report({"engineering": {"succession": {}},
                                "spec": {"executors": [], "staffing": None}}, "unused", declarations[0], [], team)
    previous = dict(actors=current, roles=[dict(actor=k, declaration=fingerprint(p), role=str(i))
                        for i, (k, p) in enumerate(zip(current, declarations))])
    projected = native_seat_history.roles(db, previous, replacement, driver=driver)
    assert [r["actor"] for r in projected] == replacement
    # Old unmarked history stays in its Codex namespace; it cannot be replayed as the fixture.
    assert native_admission.recorded_driver({}) is native_admission.CODEX
    with pytest.raises(HTTPException):
        native_seat_history.roles(db, previous, replacement)
    with pytest.raises(HTTPException):
        native_seat_history.roles(db, previous, codex, driver=driver)
    with pytest.raises(HTTPException):
        native_admission.recorded_driver({"seat_source_v1": "not installed"})
    assert db.get("planning_cases", pid) == before and not db.list("tasks") and not db.list("attempts")
