import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SECRET = re.compile(r"(?i)(bearer\s+\S+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*\S+)")


def project_home():
    configured = os.environ.get("CEO_AGENT_HOME")
    if not configured:
        configured = PLUGIN_ROOT / json.loads((PLUGIN_ROOT / "project.json").read_text(encoding="utf-8"))["root"]
    root = Path(configured).resolve()
    if not (root / "package.json").is_file() or not (root / "services" / "control_plane" / "main.py").is_file():
        raise ValueError("CEO_AGENT_HOME must point to the ceo-agent-v1 project root")
    return root


def api_base(value=None):
    base = (value or os.environ.get("CEO_AGENT_BASE_URL") or "http://127.0.0.1:8000").rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("CEO Agent API must use a local loopback HTTP address")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("CEO Agent API URL must not contain credentials, query or fragment")
    return base


def request(method, path, body=None):
    if not path.startswith("/"):
        raise ValueError("API path must be absolute")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    call = urllib.request.Request(
        api_base() + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(call, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"CEO Agent API HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError("CEO Agent 尚未启动或本机 API 不可达") from error


def save_feedback(home, project_id, message):
    text = SECRET.sub("[REDACTED]", message.strip())
    if not text:
        raise ValueError("feedback message is required")
    directory = home / "data" / "feedback"
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc)
    path = directory / f"{timestamp:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}.json"
    record = {
        "schema_version": "ceo-agent-feedback/v1",
        "project_id": project_id or None,
        "message": text,
        "status": "OPEN",
        "source": "dsh-plugin",
        "created_at": timestamp.isoformat(),
        "review_note": "未经人工抽验",
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return {"status": "RECORDED", "feedback_path": str(path), "review_note": "未经人工抽验"}


def comma_list(value):
    return [item.strip() for item in value.split(",") if item.strip()]


def build_parser():
    parser = argparse.ArgumentParser(description="DSH local CEO Agent helper")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("home")
    commands.add_parser("status")
    commands.add_parser("projects")
    create = commands.add_parser("create")
    create.add_argument("--title", required=True)
    create.add_argument("--goal", required=True)
    create.add_argument("--constraints", default="")
    create.add_argument("--deliverables", default="")
    plan = commands.add_parser("plan")
    plan.add_argument("project_id")
    plan.add_argument("--complex", action="store_true")
    run = commands.add_parser("run")
    run.add_argument("task_id")
    run.add_argument("--provider", choices=("fake", "kimi"), default="fake")
    decisions = commands.add_parser("decisions")
    decisions.add_argument("--project-id")
    artifacts = commands.add_parser("artifacts")
    artifacts.add_argument("project_id")
    feedback = commands.add_parser("feedback")
    feedback.add_argument("--project-id", default="")
    feedback.add_argument("--message", required=True)
    return parser


def execute(args):
    if args.command == "home":
        return {"project_root": str(project_home())}
    if args.command == "status":
        return {
            "health": request("GET", "/health"),
            "system": request("GET", "/api/v1/system/status"),
            "provider": request("GET", "/api/v1/provider/status"),
        }
    if args.command == "projects":
        return request("GET", "/api/v1/projects")
    if args.command == "create":
        return request("POST", "/api/v1/projects", {
            "title": args.title, "goal": args.goal,
            "constraints": comma_list(args.constraints),
            "expected_deliverables": comma_list(args.deliverables),
        })
    if args.command == "plan":
        return request("POST", f"/api/v1/projects/{args.project_id}/plan", {"complex": args.complex})
    if args.command == "run":
        return request("POST", f"/api/v1/tasks/{args.task_id}/attempts", {"provider": args.provider})
    if args.command == "decisions":
        query = "?project_id=" + urllib.parse.quote(args.project_id) if args.project_id else ""
        return request("GET", "/api/v1/decisions" + query)
    if args.command == "artifacts":
        return request("GET", f"/api/v1/projects/{args.project_id}/artifacts")
    if args.command == "feedback":
        return save_feedback(project_home(), args.project_id, args.message)
    raise ValueError("unsupported command")


def main():
    args = build_parser().parse_args()
    try:
        print(json.dumps(execute(args), ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError, OSError, KeyError) as error:
        print(json.dumps({"status": "ERROR", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
