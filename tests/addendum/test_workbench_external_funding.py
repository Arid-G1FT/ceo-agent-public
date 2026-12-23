"""Workbench integration with isolated SQLite, mock native seats and a mock OS prompt; no real provider."""
from datetime import timedelta
from threading import Lock
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from packages.contracts.schemas import now
from services.control_plane import local_workbench, native_admission, workbench_external_funding as ui, workbench_owner
from services.control_plane.host_common import fingerprint
from services.control_plane.main import create_app
from tests.addendum.test_dsh_external_window import kit


@pytest.fixture
def panel(kit, tmp_path, monkeypatch):
    db, team, _, prompts, _ = kit
    monkeypatch.setattr(native_admission, "DSH", team.seat_verifier)
    monkeypatch.setenv("CEO_AGENT_DB", str(db.path))
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")
    monkeypatch.setattr(ui.external.windows_consent, "available", lambda *args: True)
    team.mode = "INITIAL"
    team.guard = Lock()
    team.instance = local_workbench.identify(db)
    team.build = "a" * 40
    stamp = now().isoformat()
    manifest = dict(project_id=team.pid, instance=team.instance, build=team.build,
                    launch_ref=team.launch_ref, roles=[dict(sdk_output_tokens=512) for _ in team.actors])
    team.bootstrap_manifest = lambda: manifest.copy()
    state = db.get("planning_cases", team.pid)
    state.update(stage="BASELINE", revoked=False)
    state["spec"].update(budget={"requests":20}, execution_budget={"requests":100})
    state["engineering"]["initial_roster"] = dict(digest="a"*64, kind="INITIAL", method="WINDOWS_HELLO_INITIAL",
        seat_source_v1="dsh", verified_at=stamp, owner_bootstrap_digest="b"*64, manifest_digest=fingerprint(manifest))
    db.put("planning_cases", state, expected_version=state["version"])
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, root, team.build, team.instance, consent_sha="fixture", native=team)
    origin = "http://127.0.0.1:17120"
    client = TestClient(app, base_url=origin)
    headers = {"Origin":origin, "Sec-Fetch-Site":"same-origin", "Sec-Fetch-Mode":"cors", "X-Workbench-Window":str(uuid4())}
    return db, team, prompts, client, headers


def view(panel):
    db, team = panel[:2]
    return ui.view(db, team, db.get("planning_cases", team.pid))


def post(panel, *, data=None, drop=None, pid=None):
    db, team, _, client, headers = panel
    data = dict(data if data is not None else {"digest":view(panel)["digest"]})
    data.setdefault("choice_id", str(uuid4()))
    return client.post("/api/v1/workbench/projects/" + (pid or team.pid) + "/external-funding", json=data,
                       headers={a:b for a,b in headers.items() if a != drop})


def test_offer_is_immutable_nonspending_then_one_owner_and_replay(panel):
    db, team, prompts, *_ = panel
    before = view(panel)
    assert before == view(panel) and before["status"] == "NEEDS_CONFIRMATION" and not prompts
    assert before["limits"] == {"logical_turns":96, "sdk_requested_output_max":512,
        "expires_at":db.get("planning_cases",team.pid)["spec"]["expires_at"]}
    assert post(panel).status_code == post(panel).status_code == 200
    assert len(prompts) == 1 and view(panel)["status"] == "APPROVED"
    assert db.get("planning_cases",team.pid)["stage"]=="BASELINE" and not db.list("tasks","project_id",team.pid)
    assert not db.list("settings","direct_window",before["digest"])
    db.insert("settings", dict(setting_id="fixture-uncertain", direct_window=before["digest"], phase="STARTED"))
    assert view(panel)["status"] == "UNSETTLED"


@pytest.mark.parametrize("reason", ["unknown_window","foreign_site","foreign_project","different_review","caller_terms","busy"])
def test_no_owner_dialog_when_request_invalid_or_other_owner_active(panel, reason):
    db, team, prompts, *_ = panel
    if reason=="busy":
        assert workbench_owner._PROMPT.acquire(False)
        try: response=post(panel)
        finally: workbench_owner._PROMPT.release()
    elif reason=="unknown_window": response=post(panel, drop="X-Workbench-Window")
    elif reason=="foreign_site": response=post(panel, drop="Sec-Fetch-Site")
    elif reason=="foreign_project": response=post(panel, pid="not-the-registered-project")
    elif reason=="different_review": response=post(panel, data={"digest":"0"*64})
    else: response=post(panel, data={"digest":view(panel)["digest"],"logical_turns":999})
    assert response.status_code in {403, 409, 422} and not prompts


def test_cancel_retry_and_changed_source_never_issue_broader_grant(panel, monkeypatch):
    db, team, prompts, *_ = panel
    old=view(panel)["digest"]
    confirm=ui.external.windows_consent._confirm
    def cancelled(*args):
        raise HTTPException(403,"declined")
    monkeypatch.setattr(ui.external.windows_consent,"_confirm",cancelled)
    original_click={"digest":old, "choice_id":str(uuid4())}
    assert post(panel, data=original_click).status_code==403 and view(panel)["status"]=="NEEDS_CONFIRMATION"
    assert post(panel, data=original_click).status_code==409
    monkeypatch.setattr(ui.external.windows_consent,"_confirm",confirm)
    assert post(panel).status_code==200 and len(prompts)==1
    team.bootstrap_manifest=lambda: {"project_id":team.pid,"instance":team.instance,"build":team.build,
      "launch_ref":team.launch_ref,"roles":[{"sdk_output_tokens":1024} for _ in team.actors]}
    assert view(panel) == {"status":"UNAVAILABLE"}
    assert post(panel,data={"digest":old}).status_code==403 and len(prompts)==1


def test_expired_original_or_wrong_source_no_new_window(panel):
    db,team,prompts,*_ = panel
    original=view(panel)["digest"]
    state=db.get("planning_cases",team.pid)
    state["engineering"]["initial_roster"]["verified_at"]=(now()-timedelta(hours=9)).isoformat()
    db.put("planning_cases",state,expected_version=state["version"])
    assert view(panel)=={"status":"UNAVAILABLE"} and post(panel,data={"digest":original}).status_code==403
    team.mode="SUCCESSION"
    assert view(panel) is None and post(panel,data={"digest":original}).status_code==403 and not prompts

def test_interrupted_presenter_fences_old_and_new_clicks_across_store_reopen(panel):
    from services.control_plane.store import Store
    db,t,prompts,*_=panel
    d=view(panel)["digest"]; request=str(uuid4()); key="workbench:external-click:"+fingerprint(request)
    w=("127.0.0.1:17120", t.pid, panel[-1]["X-Workbench-Window"])
    ui._present(db,t,key,fingerprint([t.pid,t.build,t.instance,d,w]))
    # Simulate a hard stop after recording intent but before completing the native prompt.
    recovered=Store(db.path)
    assert ui.view(recovered,t,recovered.get("planning_cases",t.pid))["status"]=="CONFIRMING"
    before=len(prompts)
    assert post(panel,data={"digest":d,"choice_id":request}).status_code==409
    assert post(panel,data={"digest":d,"choice_id":str(uuid4())}).status_code==409
    assert len(prompts)==before and not db.list("settings","setting_id",ui.external._OWNER+t.pid)


def test_approved_click_is_idempotent_and_cannot_change_workbench_window(panel):
    db,t,prompts,*_=panel
    choice={"digest":view(panel)["digest"],"choice_id":str(uuid4())}
    assert post(panel,data=choice).status_code==post(panel,data=choice).status_code==200
    panel[-1]["X-Workbench-Window"]=str(uuid4())
    assert post(panel,data=choice).status_code==403 and len(prompts)==1
