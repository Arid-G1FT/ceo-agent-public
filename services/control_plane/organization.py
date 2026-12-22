"""Local operator commands. No network listener, shell dispatch or model-facing approval."""
import argparse
from datetime import datetime
from getpass import getpass
import json
import os
import sys

from fastapi import HTTPException

from services.control_plane import governance, host_common, planning, routing
from services.control_plane.store import Store
from services.coordinator import relay

COMMANDS = {
    **planning.COMMANDS,
    "secretary-bind": relay.bind,
    "secretary-transfer": relay.transfer,
    "secretary-revoke": relay.revoke,
    "secretary-reconcile": relay.reconcile,
    "secretary-export": relay.export_state,
    "secretary-restore": relay.restore_state,
    "charter-amend": governance.amend,
    "host-attest": governance.attest,
    "host-withdraw": governance.withdraw,
    "release-request": governance.release_request,
    "release": governance.release,
    "routes-authorize": routing.authorize,
    "routes-revoke": routing.revoke,
    "routes-reconcile": routing.reconcile,
}
WORKFLOW_OWNER_COMMANDS = {"workflow-defer-test", "workflow-request-implementation",
                           "workflow-approve-implementation", "workflow-confirm-candidate-test"}
NATIVE = ("native-claim", "native-status", "native-execute", "native-replay", "native-recover", "native-reconcile")


def native(db, action, data):
    from adapters.executors.native import bridge
    if action == "native-claim":
        work = bridge.claim(**data)
        return relay.pick(work, "task_id", "attempt_id", "identity", "charter")
    if action == "native-recover":
        return bridge.recover(db, **data)
    if action == "native-reconcile":
        return bridge.reconcile(db, **data)
    aid = data.pop("attempt_id")
    record = host_common.get(db, "host_work_orders", aid)
    if not record["order"]["task_input"].get("native_booking"):
        raise HTTPException(409, "native booking required")
    if action == "native-status":
        return {"attempt_id": aid, "runs": record.get("native_runs", []), "active": record.get("native_active", False)}
    if action == "native-execute":
        return bridge.execute(record["order"], **data)
    return bridge.apply_reply(record["order"], **data)


def run(action, request):
    if action not in COMMANDS and action not in NATIVE or not isinstance(request, dict):
        raise ValueError("unknown operator command or input")
    data = dict(request)
    if "credential" in data or "sender" in data:
        raise ValueError("do not supply authentication fields")
    if action in planning.COMMANDS and os.environ.get("CEO_AGENT_DB_BACKEND", "sqlite") != "sqlite":
        raise HTTPException(409, "planning pilot requires local SQLite")
    if action in WORKFLOW_OWNER_COMMANDS:
        from services.control_plane.owner_return import ExistingOwnerStore, _authenticated_path
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise HTTPException(403, "interactive Windows owner confirmation required")
        path = _authenticated_path()
        focus = data.get("digest") or data.get("objection") or data.get("expected_version")
        print(json.dumps({"action": action, "project_id": data.get("pid"), "target": focus},
                         ensure_ascii=False))
        if input("Type CONFIRM to apply this owner action: ").strip() != "CONFIRM":
            raise HTTPException(403, "owner confirmation not supplied")
        if _authenticated_path() != path:
            raise HTTPException(409, "owner database changed")
        return COMMANDS[action](ExistingOwnerStore(path, writable=True), **data)
    db = Store()
    if action in NATIVE:
        return native(db, action, data)
    if action == "secretary-bind":
        data["credential"] = getpass("New private relay credential (hidden) ")
    if action == "charter-amend":
        data["spec"] = governance.Charter.model_validate(data["spec"])
    if action in ("host-attest", "routes-authorize"):
        data["expires"] = datetime.fromisoformat(data["expires"])
    return COMMANDS[action](db, **data)


def main():
    parser = argparse.ArgumentParser(description="Local owner only. Supply non-secret JSON on stdin.")
    parser.add_argument("action", choices=[*COMMANDS, *NATIVE])
    action = parser.parse_args().action
    try:
        request = json.loads(sys.stdin.readline() if sys.stdin.isatty() else sys.stdin.read())
        if action == "secretary-bind" and not sys.stdin.isatty():
            raise ValueError("interactive credential entry required")
        result = run(action, request)
    except HTTPException as exc:
        print(f"Command refused ({exc.status_code}): {exc.detail}", file=sys.stderr)
        return 1
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, EOFError):
        print("Invalid command or local prerequisite unavailable. Check the owner receipt before retry.", file=sys.stderr)
        return 1
    print(json.dumps(result if result is not None else {"ok": True}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
