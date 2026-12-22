import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from adapters.executors.deerflow.dedicated_gateway import single_attempt_app
from scripts.master_deerflow_run import gateway_config


def test_rbac_denies_external_servers_as_well_as_direct_tools(tmp_path):
    for role in gateway_config(tmp_path)["authorization"]["provider"]["config"]["roles"].values():
        assert role.get("mcp_servers") == {"allow": []}


def test_dedicated_file_gateway_exposes_only_approved_downloads_and_manifest():
    app = FastAPI()
    @app.get("/{path:path}")
    def reached(path):
        return path
    aid, run = str(uuid4()), str(uuid4())
    client = TestClient(single_attempt_app(app, aid, "model", "a" * 64, ["获准.md"]))
    base = f"/api/threads/{aid}"
    outputs = base + "/artifacts/mnt/user-data/outputs/"
    assert client.get(outputs + "获准.md?download=true").status_code == 200
    assert client.get(outputs + "获准.md").status_code == 403
    assert client.get(outputs + "extra.md?download=true").status_code == 403
    assert client.get(base + f"/runs/{run}/workspace-changes?include_diff=false").status_code == 200
    assert client.get(base + f"/runs/{run}/workspace-changes?include_diff=true").status_code == 403


def test_official_policy_and_actual_model_bindings_in_shared_and_dedicated_gateways():
    script = Path(__file__).resolve().parents[1] / "scripts/master_deerflow_tool_policy_probe.py"
    result = subprocess.run([sys.executable, "-B", str(script)], cwd=script.parents[1], timeout=160,
                            capture_output=True, encoding="utf8")
    print(result.stdout)
    assert result.returncode == 0, result.stderr
    rows = json.loads(result.stdout.strip().splitlines()[-1])["observations"]
    assert [r["entry"] for r in rows] == (["shared", "dedicated"] if os.name == "nt" else ["shared"])
    for row in rows:
        assert row["model_bound"] == ["present_files", "write_weekly_sales_fixture"]
        assert row["submitted"] == ["deerflow-run.json", "brief.md", "sales.csv"]
        for role in ("admin", "user"):
            policy = row["roles"][role]
            assert policy["enumerated"] == row["model_bound"]
            assert all(policy["decisions"][target] == "rbac:deny" for target in
                       ("tool:bash", "tool:read_file", "tool:write_file", "tool:browser_navigate", "tool:send_email", "tool:undeclared_fixture",
                        "sandbox:local", "plugin_action:send_message", "mcp_server:external"))
