"""User-path acceptance: compiled UI and real loopback Kernel/SQLite; only the
OS owner prompt is replaced with a fixture. No provider or production service."""
import copy
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

import pytest

from tests.addendum import test_reviewed_dispatch as dispatch_fixture
from tests.addendum.test_reviewed_dispatch import approve, pilot, reviewed, view
from tests.addendum.test_role_workbench import review, run, send_result, team
from tests.v2_kernel.test_host_native_dispatch import declare
from tests.v2_kernel.test_task_excerpts import plan, register


@pytest.fixture(autouse=True)
def directory_build(monkeypatch):
    # Exercise the same CI build produced by the release job, not an alternate frontend.
    build = os.environ.get("VITE_KERNEL_BUILD") or dispatch_fixture.BUILD
    monkeypatch.setattr(dispatch_fixture, "BUILD", build)
    return build


def ordinary_l1(lab, name):
    pid, _ = register(lab.client, suffix="directory-" + name)
    proposal = plan(lab.client)
    proposal["root_capability_id"] = declare(lab.client, "directory-lead-" + name, ("text",))
    manager_title = "值班负责人 " + name
    proposal["nodes"][0].update(title=manager_title, profile="project_manager")
    created = lab.post(f"/api/v2/host/projects/{pid}/plan", proposal, 201)
    manager, = (node for node in created["nodes"] if node["runtime_profile"] == "project_manager")
    waiting, closed = created["tasks"]
    lab.post(f"/api/v1/tasks/{closed['task_id']}/cancel", {}, 200)
    project = lab.db.get("projects", pid)
    return {"project": pid, "manager": manager["node_id"], "managerTitle": manager_title,
            "task": waiting["task_id"], "title": waiting["title"], "closedTitle": closed["title"],
            "revision": project["metadata"]["kickoff_report"]["revision"]}


@pytest.mark.skipif(os.getenv("CEO_DIRECTORY_BROWSER_TEST") != "1", reason="explicit local Chromium acceptance")
def test_directory_two_projects(team, monkeypatch, directory_build):
    import uvicorn
    from services.control_plane import local_workbench, windows_consent
    from services.control_plane.main import create_app
    from services.control_plane.planning import engineering

    p = team
    q = copy.copy(p)
    q.pid = engineering.register(q.db, key="other-fixture", goal="Directory project B")["project_id"]
    engineering.revise(q.db, q.pid, 1, "Offline second project")
    reviewed(q)
    approve(q, view(q))
    q.first, q.last = [t["task_id"] for t in q.db.get("planning_cases", q.pid)["activation"]["tasks"]]
    q.claims = {}
    # Third engineering case: the IDs and historical pass survive, but the evidence has changed.
    r = copy.copy(p)
    r.pid = engineering.register(r.db, key="stale-fixture", goal="Directory stale evidence")["project_id"]
    engineering.revise(r.db, r.pid, 1, "Offline evidence calibration")
    reviewed(r)
    approve(r, view(r))
    r.first, r.last = [t["task_id"] for t in r.db.get("planning_cases", r.pid)["activation"]["tasks"]]
    r.claims = {}
    run(r, "developer", "claim", key="fixture-review")
    run(r, "developer", "start")
    signed = send_result(r)
    review(r)
    r.db.update("evidence",signed["evidence_ids"][0],{"statement":"Synthetic change after the review"})
    stale_receipt = r.db.get("planning_cases",r.pid)["engineering"]["receipt"]["digest"]
    run(p, "developer", "claim", key="fixture-claim")
    run(p, "developer", "start")
    submission = send_result(p)
    a = run(p, "developer", "ask", key="first-inbox", target="OWNER", text="First private question")
    b = run(q, "developer", "ask", key="second-inbox", target="OWNER", text="Other private question")
    def normal(title):
        pid = p.lab.post("/api/v1/projects", {"title": title, "goal": "Synthetic decision"})["project_id"]
        refusal = p.lab.post("/api/v1/decisions", {"project_id": pid,"requested_action": {"title":"Local choice"}})
        return pid, refusal["decision_id"]
    ordinary = p.lab.project(dict(key="ordinary-evidence"))
    host = p.lab.cap("directory-ordinary-worker")
    claimed = p.lab.claim(ordinary.tasks["ordinary-evidence"],host)
    ordinary_asset = p.lab.submit(claimed, name="ordinary-record.md")["artifact_ids"][0]
    x, dx = normal("Decision project A")
    y, dy = normal("Decision project B")
    native_a, native_b = (ordinary_l1(p.lab, name) for name in ("A", "B"))
    native_records = {entry["project"]: p.db.list("tasks", "project_id", entry["project"]) for entry in (native_a, native_b)}
    app = create_app()
    root = Path(__file__).resolve().parents[2] / "apps" / "web"
    assert (root / "dist/index.html").is_file()
    monkeypatch.setattr(windows_consent, "available", lambda *args: True)
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: None)
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: None)
    local_workbench.install(app, root / "dist", directory_build, p.instance)
    before_tasks = len(p.db.list("tasks"))
    originals = [p.db.get("planning_cases", z.pid)["authorization"] for z in (p,q)]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app,log_level="error",lifespan="off"))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            until = time.monotonic()+10
            while not server.started and time.monotonic()<until:
                time.sleep(.025)
            assert server.started
            env = {k:os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP","LOCALAPPDATA","USERPROFILE","PLAYWRIGHT_BROWSERS_PATH") if k in os.environ}
            import json
            env.update(DIRECTORY_FIXTURE=json.dumps(dict(url=f"http://127.0.0.1:{port}",a=p.pid,b=q.pid,stale=r.pid,old=signed["artifact_ids"][0],stale_receipt=stale_receipt,ma=a["id"],mb=b["id"],asset=submission["artifact_ids"][0],order=p.first,manager=p.ids["developer"],ordinary=ordinary.id,ordinary_asset=ordinary_asset,x=x,dx=dx,y=y,dy=dy,nativeA=native_a,nativeB=native_b)))
            subprocess.run(["node","e2e/directory-browser.mjs"],cwd=root,env=env,timeout=120,check=True)
        finally:
            server.should_exit=True
            thread.join(timeout=10)
    def messages(pid):
        return p.db.get("planning_cases",pid)["engineering"]["messages"]
    assert messages(p.pid)[a["id"]]["status"] == "ANSWERED"
    assert messages(q.pid)[b["id"]]["status"] == "RECORDED"
    assert messages(p.pid)[a["id"]]["answer"] == "Bound answer"
    assert all(m.get("text")!="Question for B only" for m in messages(p.pid).values())
    assert len([m for m in messages(q.pid).values() if m.get("text")=="Question for B only" and m["target"]==p.ids["developer"]]) == 1
    assert p.db.get("decisions",dx)["status"] == "REJECTED"
    assert p.db.get("decisions",dy)["status"] == "PENDING"
    assert originals[0] == p.db.get("planning_cases",p.pid)["authorization"]
    assert p.db.get("planning_cases",q.pid)["revoked"]
    assert p.db.get("planning_cases",q.pid)["engineering"]["requests"][q.first]["status"] == "CLAIM_REQUESTED"
    assert not p.db.get("tasks",q.first)["attempt_ids"]
    assert len(p.db.list("tasks")) == before_tasks
    for entry in (native_a, native_b):
        assert p.db.get("responsibility_nodes", entry["manager"])["title"] == entry["managerTitle"]
        assert p.db.list("tasks", "project_id", entry["project"]) == native_records[entry["project"]]
    case=p.db.get("planning_cases",p.pid)
    assert case["engineering"]["returns"][submission["attempt_id"]]["text"]=="Isolated correction"
