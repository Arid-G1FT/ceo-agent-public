"""Run the fixed non-production Railway validation job with a read-only CLI profile."""
import json
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROJECT = "00000000-0000-4000-8000-000000000006"
ENV = "00000000-0000-4000-8000-000000000002"
SERVICE = "00000000-0000-4000-8000-000000000016"
TARGET = ["--project", PROJECT, "--environment", ENV, "--service", SERVICE]
LINUX_ROOT = f"/mnt/host/{ROOT.drive[0].lower()}{ROOT.as_posix()[2:]}"
BOOT = """
set -eu
profile="$1/.tools/railway-docker-home"
cli="$1/.tools/railway-linux-bin/railway"
cd "$1/deploy/cloud-validation"
shift
mount -n --bind "$profile" "$profile"
mount -n -o remount,bind,ro "$profile"
findmnt -n -o VFS-OPTIONS -T "$profile" | tr ',' '\\n' | grep -qx ro
exec env HOME="$profile" CI=true NO_COLOR=1 "$cli" "$@"
"""


def cli(*args):
    print("railway", *args, flush=True)
    command = ["wsl.exe", "-d", "docker-desktop", "--exec", "/usr/bin/unshare", "--mount",
               "--propagation", "private", "/bin/sh", "-c", BOOT, "sh", LINUX_ROOT, *args]
    p = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=120)
    if p.returncode:
        diagnostic = p.stderr.decode("utf-8", errors="ignore").replace("\x00", "")
        # Emit only known CLI diagnostics, without arbitrary API bodies or URLs.
        phrases = ("failed to upload", "failed to fetch", "failed to link", "failed to query",
                   "failed to sign", "failed to refresh", "failed to get", "not authorized",
                   "please login", "unauthorized", "project token", "read-only file system",
                   "environment not found", "account verification", "upgrade", "request failed")
        print("CLI diagnostic:", ", ".join(s for s in phrases if s in diagnostic.lower()))
        categories = ("unauthorized", "not linked", "not found", "trial", "network", "billing", "restricted",
                      "failed to", "read-only", "permission denied", "invalid", "not allowed", "unknown")
        reasons = [s for s in categories if s in diagnostic.lower()]
        raise RuntimeError(f"Railway exited {p.returncode} ({', '.join(reasons) or 'unclassified'})")
    return p.stdout.decode("utf-8")


def deployments():
    rows = json.loads(cli("deployment", "list", *TARGET, "--limit", "5", "--json"))
    result = [{k: row[k] for k in ("id", "status", "createdAt") if k in row} for row in rows]
    print(json.dumps(result))
    return result


def main(action):
    services = json.loads(cli("service", "list", "--project", PROJECT, "--environment", ENV, "--json"))
    if not any(row.get("id") == SERVICE and row.get("name") == "ceo-example-service" for row in services):
        raise RuntimeError("dedicated service missing in validation environment")
    print(json.dumps({"service": SERVICE, "environment": ENV, "environment_service_count": len(services)}))
    rows = deployments()
    if action == "upload":
        if rows:
            raise RuntimeError("existing deployment: inspect before submitting another job")
        bundle = ROOT / "deploy/cloud-validation"
        if {p.name for p in bundle.iterdir()} != {"railway.toml", "Dockerfile", "probe.sh"} or any(
                p.is_symlink() or not p.is_file() or p.stat().st_size > 10000 for p in bundle.iterdir()):
            raise RuntimeError("unexpected upload contents")
        cli("up", ".", "--path-as-root", "--detach", *TARGET, "--message", "CEO isolated PostgreSQL and sealed variable test")
        print("validation directory uploaded")
    elif action == "repeat-volume-check":
        if len(sys.argv) != 3 or not rows or rows[0]["id"] != sys.argv[2]:
            raise RuntimeError("current deployment differs from verified first writer")
        cli("redeploy", *TARGET, "--yes", "--json")
        print("submitted a second instance of the same validation job")
    elif action == "logs" and rows:
        output = cli("logs", rows[0]["id"], *TARGET, "--json", "--lines", "100", "--filter", "CEO_PREFLIGHT")
        messages = [json.loads(line).get("message", "").strip() for line in output.splitlines() if line.strip()]
        canary = "CEO_PREFLIGHT sealed_canary=matched" in messages
        success = next((m for m in messages if re.fullmatch(
            r"CEO_PREFLIGHT postgres_server_version_num=\d+ commit_replay_restart_read=passed listen=loopback persistence=(container|volume)", m)), None)
        origin = next((m for m in messages if re.fullmatch(
            r"CEO_PREFLIGHT first_writer=[a-f0-9-]{36} current_deployment=[a-f0-9-]{36}", m)), None)
        print(json.dumps({"sealed_canary_matched": canary, "postgres_receipt": success, "origin_receipt": origin}))
        if not (canary and success):
            raise RuntimeError("deployment has not emitted both required receipts")
    elif action != "status":
        raise ValueError("expected status, upload, repeat-volume-check, or logs")


if __name__ == "__main__":
    main(sys.argv[1])
