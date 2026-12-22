from pathlib import Path
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def test_fresh_release_starts_without_the_checkout(tmp_path):
    release = tmp_path / "release"
    subprocess.run([sys.executable, "-B", str(ROOT / "deploy/railway/package.py"), str(release)], check=True)
    files = {path.relative_to(release).as_posix() for path in release.rglob("*") if path.is_file()}
    channel_files = {"deerflow_stdio.py", "deerflow_channel.py", "deerflow_operator.py", "railway_scope.py"}
    assert channel_files <= files
    # Every planning module is runtime code; omission must fail before deployment.
    planning = ROOT / "services/control_plane/planning"
    assert {p.relative_to(ROOT).as_posix() for p in planning.glob("*.py")} <= files
    assert {"Dockerfile", "railway.toml", "requirements.txt", "start.py",
            "services/control_plane/kickoff_report.py", "services/control_plane/railway.py"} <= files
    ui = {name for name in files if name.startswith("web-dashboard/")}
    assert "web-dashboard/cloud-dashboard.html" in ui
    assert {Path(name).suffix for name in ui} == {".css", ".js", ".html"}
    assert all(name == "web-dashboard/cloud-dashboard.html" or name.startswith("web-dashboard/assets/") for name in ui)
    assert all(name.split("/")[0] in {"services", "adapters", "packages", "Dockerfile",
                                      "requirements.txt", "railway.toml", "start.py"} | channel_files for name in files - ui)
    assert all(name.endswith(".py") or "/" not in name for name in files - ui)
    env = {**os.environ, "CEO_AGENT_DB": str(tmp_path / "probe.sqlite3"),
           "CEO_AGENT_ADMIN_KEY_SHA256": "a" * 64}
    env.pop("PYTHONPATH", None)
    env.pop("RAILWAY_ENVIRONMENT_ID", None)
    subprocess.run([sys.executable, "-B", "-c",
                    "from services.control_plane.railway import create_cloud_app; "
                    "assert create_cloud_app().openapi()['paths']['/api/v2/coordinator/briefing']"],
                   cwd=release, env=env, check=True)
