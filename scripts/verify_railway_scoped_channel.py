"""Run as the trusted operator in the target Railway console, before enabling a domain."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from uuid import uuid4


def run():
    if (os.getuid() != 0 or not Path("/data").is_mount()
            or os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") != "/data"
            or os.environ.get("RAILWAY_ENVIRONMENT_ID") != "00000000-0000-4000-8000-000000000003"
            or os.environ.get("RAILWAY_SERVICE_ID") != "00000000-0000-4000-8000-000000000013"):
        raise RuntimeError("unexpected target")
    import railway_scope
    from packages.contracts.deerflow_channel import handshake, response_body

    deployment, release = railway_scope.release_binding(os.environ)
    nonce = uuid4().hex
    scope_id = str(uuid4())
    task_id, project_id = str(uuid4()), str(uuid4())
    scopes = Path("/data/operator-scopes")
    scopes.mkdir(mode=0o700, exist_ok=True)
    location = scopes.lstat()
    if not stat.S_ISDIR(location.st_mode) or location.st_uid or stat.S_IMODE(location.st_mode) != 0o700:
        raise RuntimeError("unexpected operator directory")
    record = {"schema_version": "deerflow-operator-scope/v1", "scope_id": scope_id,
              "release_sha256": release, "deployment_id": deployment,
              "scope": {"project_id": project_id, "task_id": task_id,
                        "identity": {"agent_id": "cloud-probe", "provider_session_id": scope_id, "harness": "operator"},
                        "role": "worker", "claim_key": "readiness-only", "max_requests": 2,
                        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=100)).isoformat()}}
    argv = [sys.executable, "-I", "-B", "/app/deerflow_stdio.py", scope_id, nonce]
    missing = subprocess.run(argv, input=b"", capture_output=True, timeout=15)
    assert missing.returncode != 0 and not missing.stdout
    raw = json.dumps(record).encode()
    with os.fdopen(os.open(scopes / (scope_id + ".json"), os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        try:
            hello = json.loads(child.stdout.readline())
            assert hello == handshake(nonce, release, sha256(raw).hexdigest())
            def get(path, sequence):
                frame = {"method": "GET", "path": path, "seq": sequence, "body_base64": None}
                child.stdin.write(json.dumps(frame).encode() + b"\n")
                child.stdin.flush()
                result = json.loads(child.stdout.readline())
                return result["status"], json.loads(response_body(result, sequence))
            status, value = get("/api/v1/system/status", 1)
            assert status == 200 and value == {"execution_enabled": False}
            denied, _ = get("/api/v1/tasks/" + str(uuid4()), 2)
            assert denied == 403
            child.stdin.close()
            assert child.wait(timeout=10) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    replay = subprocess.run(argv, input=b"", capture_output=True, timeout=15)
    assert replay.returncode != 0 and not replay.stdout
    for label, path, headers, expected in [
        ("health", "/health", {}, 200), ("anonymous", "/api/v1/projects", {}, 401),
        ("wrong_bearer", "/api/v1/projects", {"Authorization": "Bearer invalid-synthetic-probe"}, 401),
    ]:
        conn = http.client.HTTPConnection("127.0.0.1", int(os.getenv("PORT", "8000")), timeout=4)
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        assert response.status == expected
        print("CLOUD01_SCOPED", label, response.status)
        conn.close()
    print("CLOUD01_SCOPED", "deployment", deployment)
    print("CLOUD01_SCOPED", "revision", os.environ["RAILWAY_GIT_COMMIT_SHA"])
    print("CLOUD01_SCOPED", "missing_scope", missing.returncode, "scoped_status", status,
          "cross_task", denied, "replayed_scope", replay.returncode)
    print("CLOUD01_SCOPED", "CHECK" + "END")


if __name__ == "__main__":
    run()
