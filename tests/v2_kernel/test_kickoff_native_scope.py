"""A local kickoff report must identify the scope the operator is asked to review."""
from services.control_plane import kickoff_report
from services.control_plane.store import Store
from tests.v2_kernel.test_host import client
from tests.v2_kernel.test_host_native_dispatch import declare


def _plan(client, root, workspace, read="materials", write="deliveries", *, text_only=False):
    project = client.post("/api/v1/projects", json={"title": "Reading day", "goal": "Prepare a summary"}).json()
    pid = project["project_id"]
    tools = ["text"] if text_only else ["text", "files"]
    lead = {"key": "lead", "profile": "router", "title": "Lead", "mission": "Coordinate",
            "reason": "Plan", "permissions": [*tools, "review"]}
    worker = {**lead, "key": "write", "parent": "lead", "profile": "workflow_worker",
              "title": "Author", "permissions": tools}
    review = {**lead, "key": "check", "parent": "lead", "profile": "independent_reviewer",
              "title": "Proof", "permissions": ["text", "review"]}
    task = {"key": "note", "node": "write", "title": "Note", "description": "Summarize"}
    if not text_only:
        task["charter"] = {"read": [read], "write": [write], "network": "deny", "tools": ["text", "files"]}
    body = {"nodes": [lead, worker, review], "tasks": [task]}
    if root:
        body["root_capability_id"] = root
    if workspace:
        body["dispatch_workspace"] = str(workspace.resolve())
    planned = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert planned.status_code == 201, planned.text
    info = planned.json()["kickoff_report"]
    response = client.get(info["url"])
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert client.get(info["url"] + "?view=metadata").json()["revision"] == info["revision"]
    return pid, info, response.text


def test_kickoff_revision_covers_executable_scope_and_binding(client, tmp_path):
    root = declare(client, "first")
    first, second = [tmp_path / parent / "team" for parent in ("private-parent", "other-parent")]
    for path in (first, second):
        path.mkdir(parents=True)
    _, base, html = _plan(client, root, first)
    _, duplicate, _ = _plan(client, root, first)
    assert duplicate["revision"] == base["revision"]
    revisions = {
        base["revision"],
        _plan(client, root, first, read="incoming")[1]["revision"],
        _plan(client, root, first, write="other-output")[1]["revision"],
        _plan(client, root, second)[1]["revision"],
        _plan(client, declare(client, "another"), first)[1]["revision"],
    }
    assert len(revisions) == 5
    assert "private-parent" not in html and root not in html


def test_kickoff_shows_distinct_read_write_limits_at_approval_and_keeps_them_frozen(client, tmp_path):
    folder = tmp_path / "arts & crafts"
    folder.mkdir()
    pid, info, page = _plan(client, declare(client, "first"), folder, "source & notes", "reports/Friday")
    for label in ("arts &amp; crafts", "可读取", "source &amp; notes", "可写入", "reports/Friday",
                  "工单不允许联网", "模型额度", "不代表已批准"):
        assert label in page
    assert "模型服务" in page and "远程" in page
    assert "source & notes" not in page
    assert client.patch(f"/api/v1/projects/{pid}", json={"goal": "Revised"}).status_code == 200
    assert client.get(info["url"]).text == page
    assert not any(Store().list(table) for table in ("attempts", "decisions", "grants", "host_work_orders"))


def test_text_only_has_no_paths_and_older_snapshots_do_not_infer_permission(client):
    _, _, page = _plan(client, declare(client, "text-root", ["text"]), None, text_only=True)
    assert "仅处理文本" in page and "工单不允许联网" in page
    assert "工单的联网限制" in page and "远程模型" in page and "可能计费" in page
    old = {"template": "kickoff-v2", "title": "Old", "goal": "Plan", "constraints": [], "deliverables": [],
           "nodes": [], "tasks": []}
    page = kickoff_report.render(old, "old-version")
    assert "仅处理文本" not in page and "可写入" not in page and "old-version" in page
    assert "工单的联网限制" not in page
