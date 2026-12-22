"""Exercise the real Kernel and one fixed offline DeerFlow container on synthetic data."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import site
import sys
from time import monotonic, sleep, time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SITE_PACKAGES = ROOT / ".venv/Lib/site-packages"
RELEASE_EVIDENCE = ROOT / "evidence/v2/kernel/deerflow-l2-release-metadata-20261124-a3.json"

sys.path.insert(0, str(ROOT))

from adapters.executors.deerflow.container_watchdog import HOST_PYTHON
from scripts.master_deerflow_container_probe import (
    FILES, IMAGE_ID, MODEL, image_profile, ready, require, save_json, sha256, verify_absence,
)
from scripts.master_deerflow_run import kernel_api


_SCHEMA_PAYLOAD = br"""from base64 import b64encode
from contextlib import closing
import json
import sqlite3
import sys
from time import monotonic

limit = 256 * 1024
deadline = monotonic() + 5
used = 0

def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

def account(value):
    global used
    used += len(encoded(value))
    if used > limit or monotonic() >= deadline:
        raise ValueError("Startup metadata exceeds the collection budget")

objects = []
startup_rows = {}
with closing(sqlite3.connect("file:/work/db/deerflow.db?mode=ro", uri=True, timeout=0.25)) as db:
    if hasattr(db, "enable_load_extension"):
        db.enable_load_extension(False)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, limit)
    db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 65536)
    db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    for kind, name, table, sql in db.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_schema ORDER BY type,name,tbl_name LIMIT 257"
    ):
        if len(objects) >= 256:
            raise ValueError("Too many SQLite schema objects")
        obj = {"type": kind, "name": name, "tbl_name": table, "sql": sql}
        account(obj)
        objects.append(obj)
    for obj in objects:
        if obj["type"] != "table":
            continue
        name = obj["name"]
        if not obj["sql"].lstrip().upper().startswith("CREATE TABLE "):
            raise ValueError("Expected a static SQLite table")
        quoted = '"' + name.replace('"', '""') + '"'
        rows = startup_rows[name] = []
        # These tables must be empty in the fresh, synthetic fixture.
        if name in ("threads_meta", "runs") or any(key in name.lower() for key in ("oauth", "credential", "token", "cookie")):
            if db.execute("SELECT 1 FROM main." + quoted + " LIMIT 1").fetchone():
                raise ValueError("Expected an unused synthetic database")
            continue
        for row in db.execute("SELECT * FROM main." + quoted + " LIMIT 129"):
            if len(rows) >= 128:
                raise ValueError("Too many SQLite startup rows")
            values = [{"base64": b64encode(v).decode("ascii")} if isinstance(v, bytes) else v for v in row]
            account(values)
            rows.append(values)
raw = encoded({"sqlite_version": sqlite3.sqlite_version, "objects": objects, "startup_rows": startup_rows})
if len(raw) > limit or monotonic() >= deadline:
    raise ValueError("Startup metadata exceeds the collection budget")
sys.stdout.buffer.write(raw)
"""


def collect_checkpoint_schema(runtime, directory):
    """Capture only the fixed image's pre-dispatch, synthetic bootstrap metadata."""
    from base64 import b64decode, b64encode
    from math import isfinite
    from scripts.deerflow_container_entry import _reject_constant, _unique_fields

    container_id = runtime.start()
    require(isinstance(container_id, str) and re.fullmatch(r"[0-9a-f]{64}", container_id)
            and runtime.profile.image_id == IMAGE_ID, "Unexpected schema collection container")
    baseline = None

    def validate(result):
        nonlocal baseline
        require(result.returncode == 0 and result.error is None and not result.stderr
                and 0 < len(result.stdout) <= 256 * 1024, "Schema collection failed or exceeded its budget")
        body = json.loads(result.stdout.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
        require(isinstance(body, dict) and set(body) == {"sqlite_version", "objects", "startup_rows"}
                and isinstance(body["sqlite_version"], str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", body["sqlite_version"])
                and isinstance(body["objects"], list) and 0 < len(body["objects"]) <= 256
                and isinstance(body["startup_rows"], dict), "Invalid SQLite bootstrap document")
        order = []
        tables = set()
        names = set()
        for obj in body["objects"]:
            require(isinstance(obj, dict) and set(obj) == {"type", "name", "tbl_name", "sql"}, "Invalid SQLite object")
            kind, name, table, sql = (obj[key] for key in ("type", "name", "tbl_name", "sql"))
            require(kind in ("table", "view", "index", "trigger")
                    and all(isinstance(v, str) and v and "\x00" not in v for v in (name, table))
                    and name not in names and (kind not in ("table", "view") or name == table)
                    and ((isinstance(sql, str) and sql.strip())
                         or (sql is None and kind == "index" and name.startswith("sqlite_autoindex_"))),
                    "Invalid or duplicate SQLite schema object")
            names.add(name)
            order.append((kind, name, table))
            if kind == "table":
                tables.add(name)
        require(order == sorted(order) and set(body["startup_rows"]) == tables,
                "SQLite object ordering or startup table coverage is invalid")
        for rows in body["startup_rows"].values():
            require(isinstance(rows, list) and len(rows) <= 128, "Invalid SQLite startup rows")
            for row in rows:
                require(isinstance(row, list) and row, "Invalid SQLite startup row")
                for value in row:
                    if isinstance(value, dict):
                        require(set(value) == {"base64"} and isinstance(value["base64"], str)
                                and b64encode(b64decode(value["base64"], validate=True)).decode("ascii") == value["base64"],
                                "Invalid SQLite BLOB encoding")
                    else:
                        require(value is None or type(value) in (str, int) or (type(value) is float and isfinite(value)),
                                "Invalid SQLite startup cell")
        baseline = body

    result = runtime.cli.run(
        ("exec", "-i", container_id, "/opt/backend/.venv/bin/python", "-I", "-B", "-"),
        input_data=_SCHEMA_PAYLOAD, deadline=min(runtime.deadline, monotonic() + 5),
        validate_output=validate, retain_payload=False,
    )
    require(result.returncode == 0 and result.error is None and baseline is not None,
            "Could not verify clean SQLite bootstrap metadata")
    save_json(directory, "checkpoint-schema-baseline.json", {
        "status": "VERIFIED", "scope": "clean_bootstrap_metadata", "container_id": container_id,
        "image_id": IMAGE_ID, "payload_sha256": sha256(_SCHEMA_PAYLOAD), "review_note": "未经人工抽验", **baseline,
    })


def kernel_json(kernel, method, path, body=None):
    response = kernel.request(method, path, json=body, follow_redirects=False)
    if response.status_code not in (200, 201):
        raise RuntimeError(f"Kernel {method} {path} returned HTTP {response.status_code}: {response.text[:400]}")
    return response.json()


def register_actor(kernel, identity, tools, execution_manifest=None):
    declaration = {
        "identity": identity, "model": MODEL, "tools": tools, "sessions": "UNVERIFIED",
        "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNVERIFIED",
        "events": "PARTIAL", "workspace": "isolated synthetic container fixture",
        "permission_coverage": "PARTIAL", "permission_gaps": ["Synthetic offline acceptance run."],
        "source_refs": ["scripts/master_deerflow_container_kernel_probe.py"],
    }
    if execution_manifest is not None:
        declaration["execution_manifest"] = execution_manifest
    return kernel_json(kernel, "POST", "/api/v2/host/capabilities", declaration)


def claim_and_approve(kernel, prompt, execution_manifest):
    from packages.contracts.deerflow_context import digest
    from packages.contracts.v2 import WorkOrder

    identity = {"harness": "workflow_worker", "agent_id": "offline-container-executor",
                "provider_session_id": str(uuid4())}
    cap = register_actor(kernel, identity, ["write_approved_file", "present_files", "deerflow.dedicated_linux_container"],
                         execution_manifest)
    project = kernel_json(kernel, "POST", "/api/v1/projects", {
        "title": "Synthetic container delivery", "goal": "Verify two offline regional sales artifacts.",
    })
    project_id = project["project_id"]
    limits = {name: item["max_bytes"] for name, item in FILES.items()}
    task, = kernel_json(kernel, "POST", f"/api/v1/projects/{project_id}/plan", {"tasks": [{
        "title": "Deliver synthetic regional files", "description": prompt, "permissions": ["deerflow"],
        "deerflow_context": "work-order/v1", "deerflow_output_files": list(FILES), "deerflow_output_limits": limits,
    }]})["tasks"]
    task_id = task["task_id"]
    order = WorkOrder.model_validate(kernel_json(kernel, "POST", f"/api/v2/host/tasks/{task_id}/claim", {
        "identity": identity, "capability_id": cap["capability_id"], "idempotency_key": "synthetic-container-claim",
    }))
    manifest = order.task_input["deerflow_context"]
    release = order.task_input["deerflow_execution_manifest"]
    require(release["snapshot"] == execution_manifest
            and manifest["snapshot"]["execution_manifest_sha256"] == release["sha256"],
            "Kernel did not freeze the verified execution manifest")
    action = {"capability": "deerflow", "actions": ["run"], "resource_path": f"deerflow/{task_id}", "environment": "local",
              "params": {"model_name": MODEL, "prompt_sha256": digest(prompt), "deerflow_output_files": list(FILES),
                         "deerflow_output_limits": limits, "deerflow_context_version": "work-order/v1",
                         "deerflow_context_sha256": manifest["sha256"],
                         "deerflow_execution_manifest_sha256": release["sha256"]}}
    decision_id = kernel_json(kernel, "POST", "/api/v1/decisions", {
        "project_id": project_id, "requested_action": action, "reason": "Approve fixed synthetic offline fixture.",
    })["decision_id"]
    kernel_json(kernel, "POST", f"/api/v1/decisions/{decision_id}/approve", {"approved_action": action})
    grant_id = kernel_json(kernel, "POST", "/api/v1/permissions/grants", {
        "node_id": order.node_id, "decision_id": decision_id,
    })["grant_id"]
    return order, manifest, release, decision_id, grant_id


def verify_artifacts(directory, order, run_id, receipt, expected, input_sha256, grant_id):
    from services.control_plane.store import Store

    db = Store()
    attempt = db.get("attempts", order.attempt_id)
    require(attempt["trace_id"] == run_id and attempt["deerflow_terminal_event_seen"]
            and attempt["deerflow_gateway_status"] == "success", "Missing owned terminal journal observation")
    require(db.get("tasks", order.task_id)["status"] == "UNVERIFIED", "Result advanced before review")
    artifacts = [db.get("artifacts", item) for item in receipt["artifact_ids"]]
    require([item["name"] for item in artifacts] == ["deerflow-run.json", *expected],
            "Unexpected Kernel artifact list")
    evidence = [db.get("evidence", item) for item in receipt["evidence_ids"]]
    require({item["artifact_id"] for item in evidence} == set(receipt["artifact_ids"])
            and all(item["attempt_id"] == order.attempt_id for item in evidence),
            "Kernel evidence did not cover owned artifacts")
    verified = {}
    for artifact in artifacts:
        name = artifact["name"]
        path = Path(artifact["storage_path"]).resolve()
        require(path.is_relative_to(directory / "artifacts") and artifact["attempt_id"] == order.attempt_id,
                "Kernel artifact is outside the isolated Attempt")
        raw = path.read_bytes()
        require(sha256(raw) == artifact["sha256"], "Kernel artifact digest mismatch")
        if name == "deerflow-run.json":
            run = json.loads(raw)
            require(artifact["content_type"] == "application/json" and run["run_id"] == run_id
                    and run["thread_id"] == order.attempt_id and run["status"] == "success"
                    and run["context_sha256"] == order.task_input["deerflow_context"]["sha256"]
                    and run["input_sha256"] == input_sha256 and run["dispatch_grant_id"] == grant_id,
                    "Kernel Run artifact does not match the approved binding")
        else:
            require(raw == expected[name] and artifact["content_type"] == FILES[name]["content_type"],
                    "Kernel output differs from the expected synthetic file")
        verified[name] = {"artifact_id": artifact["artifact_id"], "sha256": artifact["sha256"],
                          "bytes": len(raw), "content_type": artifact["content_type"], "path": str(path)}
    return verified


def verify_review_protocol(kernel, order, run_id, receipt):
    path = f"/api/v2/host/attempts/{order.attempt_id}/review"
    review = {"evidence_refs": receipt["evidence_ids"], "conclusion": "PASSED", "trace_id": run_id,
              "review_note": "未经人工抽验"}
    self_review = kernel_json(kernel, "POST", path, {**review, "identity": order.identity.model_dump(),
                                                    "idempotency_key": "synthetic-self-review"})
    task_path = f"/api/v1/tasks/{order.task_id}"
    require(self_review["reviewer_type"] == "AGENT_SELF_REVIEW" and self_review["conclusion"] == "UNVERIFIED"
            and kernel_json(kernel, "GET", task_path)["status"] == "UNVERIFIED",
            "Self-review bypassed the Kernel review gate")
    fixture = {"harness": "workflow_worker", "agent_id": "synthetic-review-protocol-fixture",
               "provider_session_id": str(uuid4())}
    register_actor(kernel, fixture, [])
    accepted = kernel_json(kernel, "POST", path, {**review, "identity": fixture,
                           "idempotency_key": "synthetic-distinct-review", "findings": [{
                               "severity": "info", "message": "Automated fixture for the distinct-identity protocol only.",
                           }]})
    require(accepted["reviewer_type"] == "HOST_INDEPENDENT" and accepted["conclusion"] == "PASSED"
            and kernel_json(kernel, "GET", task_path)["status"] == "DONE",
            "Distinct fixture identity did not move the synthetic task to DONE")
    return {"self_review": self_review, "distinct_fixture_identity": accepted, "independent_review_performed": False}


class RemovedGateway:
    def __getattr__(self, name):
        raise AssertionError(f"Saved receipt replay attempted Gateway {name} after verified removal")


def verified_release():
    from packages.contracts.v2 import DeerFlowExecutionManifest

    with RELEASE_EVIDENCE.open("rb") as source:
        raw = source.read(256 * 1024 + 1)
    require(len(raw) <= 256 * 1024, "Fixed release evidence exceeds its input envelope")
    evidence = json.loads(raw)
    require(isinstance(evidence, dict) and evidence.get("status") == "VERIFIED",
            "Fixed a3 release metadata has no verified image readback")
    manifest = DeerFlowExecutionManifest.model_validate(evidence.get("execution_manifest")).model_dump(mode="json")
    require(manifest["image_id"] == IMAGE_ID, "Release evidence belongs to a different image")
    return manifest


def exercise(kernel, directory, region, units, deadline, summary):
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, DockerCLI
    from adapters.executors.deerflow.container_threads import ContainerThreads
    from adapters.executors.deerflow.worker import DeerFlowWorker
    from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
    from services.control_plane.store import Store

    prompt = f"REGION={region}; UNITS={units}. Create and present the regional brief and CSV."
    expected = {"brief.md": f"# {region} sales\n\n{region} delivered {units} units.\n".encode("utf8"),
                "sales.csv": f"region,units\r\n{region},{units}\r\n".encode("utf8")}
    runtime = registered = container_id = result = worker = order = None
    create_sent = False
    phase = "release-evidence"
    try:
        release_manifest = verified_release()
        phase = "claim-and-approve"
        order, manifest, release, decision_id, grant_id = claim_and_approve(kernel, prompt, release_manifest)
        attempt_id, instance_id = order.attempt_id, str(uuid4())
        prefix = f"/api/v1/attempts/{attempt_id}/deerflow-container"
        fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
        summary.update(attempt_id=attempt_id, task_id=order.task_id, project_id=order.project_id,
                       instance_id=instance_id, grant_id=grant_id, decision_id=decision_id)

        phase = "prepare"
        dispatch_path = f"/api/v2/host/attempts/{attempt_id}/deerflow-dispatch"
        prepared = kernel_json(kernel, "POST", dispatch_path, {**fence, "model_name": MODEL, "phase": "prepare"})
        input_sha256 = digest(dispatch_prompt(order.task_input, grant_id))
        require(prepared["decision"] == "ALLOW" and prepared["grant_id"] == grant_id
                and prepared["input_sha256"] == input_sha256, "Prepared dispatch differs from the approved input")
        require(manifest["snapshot"]["output_policy"] == FILES, "Pinned output policy differs from the fixture")
        cli = DockerCLI(directory, timeout=10)
        profile = image_profile(cli, attempt_id, instance_id, deadline)
        template_sha256 = profile.template_sha256()
        require(template_sha256 == release_manifest["profile_template_sha256"], "Docker profile template differs from the verified release")
        frozen = {"image_id": IMAGE_ID, "create_args": profile.create_args(), "image_env": sorted(profile.image_env)}
        profile_sha256 = digest(canonical(frozen))
        save_json(directory, "frozen-profile.json", {**frozen, "sha256": profile_sha256})
        save_json(directory, "work-order-context-manifest.json", manifest)
        save_json(directory, "frozen-execution-manifest.json", release)

        phase = "container-registration"
        milliseconds = int((deadline - monotonic()) * 1000)
        require(milliseconds >= 100, "Absolute probe deadline reached before container registration")
        identity = {"instance_id": instance_id, "image_id": IMAGE_ID, "profile_sha256": profile_sha256}
        registered = kernel_json(kernel, "POST", prefix, {**fence, **identity,
                                 "context_manifest_sha256": manifest["sha256"], "limit_ms": milliseconds,
                                 "execution_manifest_sha256": release["sha256"], "profile_template_sha256": template_sha256})
        require(registered["state"] == "REGISTERED" and registered["grant_id"] == grant_id
                and registered["context_manifest_sha256"] == manifest["sha256"]
                and registered["execution_manifest_sha256"] == release["sha256"]
                and registered["profile_template_sha256"] == template_sha256,
                "Kernel did not freeze the expected container binding")
        save_json(directory, "kernel-container-registration.json", registered)
        summary.update(profile_sha256=profile_sha256, context_manifest_sha256=manifest["sha256"],
                       execution_manifest_sha256=release["sha256"], profile_template_sha256=template_sha256,
                       release_metadata_source=str(RELEASE_EVIDENCE), deadline_at=registered["deadline_at"])
        remaining = datetime.fromisoformat(registered["deadline_at"]).timestamp() - time()
        deadline = min(deadline, monotonic() + remaining)
        runtime = ContainerRuntime(profile, directory, cli, deadline=deadline,
                                   deadline_utc=datetime.fromisoformat(registered["deadline_at"]).timestamp())
        summary["container_cleanup"] = "UNAVAILABLE"

        phase = "container-start"
        create_sent = True
        container_id = runtime.create()
        summary["container_id"] = container_id
        observation = {**fence, **identity, "container_id": container_id}
        kernel_json(kernel, "POST", prefix + "/observe", {**observation, "state": "created"})
        require(runtime.start() == container_id, "Start returned a different container ID")
        runtime.install({"attempt_id": attempt_id, "instance_id": instance_id, "container_id": container_id,
                         "grant_id": grant_id, "prompt_sha256": input_sha256, "files": FILES,
                         "mode": "regional-sales-fixture"})
        health_runtime = ContainerRuntime(profile, directory, cli, deadline=min(deadline, monotonic() + 30))
        save_json(directory, "readiness.json", ready(health_runtime))
        observed = kernel_json(kernel, "POST", prefix + "/observe", {**observation, "state": "running"})
        require(observed["state"] == "RUNNING" and observed["container_id"] == container_id
                and observed["deadline_at"] == registered["deadline_at"], "Wrong running container observation")
        save_json(directory, "kernel-container-observation.json", observed)

        phase = "checkpoint-schema-baseline"
        collect_checkpoint_schema(runtime, directory)

        phase = "worker-dispatch"
        worker = DeerFlowWorker(kernel, ContainerThreads(runtime), MODEL)
        run_id = worker.start(order)["run_id"]
        summary["run_id"] = run_id
        while monotonic() < deadline:
            run = worker.poll(order, run_id)
            if run["status"] == "success":
                break
            require(run["status"] in ("pending", "running"), "Synthetic Run did not succeed")
            sleep(min(0.25, max(0, deadline - monotonic())))
        else:
            raise TimeoutError("Absolute probe deadline reached while polling the Run")
        phase = "worker-receipt"
        result = worker.submit_receipt(order, run_id)
        require(result["status"] == "SUBMITTED", "Kernel did not persist the synthetic result")
        save_json(directory, "kernel-result.json", result)
        summary["artifacts"] = verify_artifacts(directory, order, run_id, result, expected, input_sha256, grant_id)

        phase = "review-protocol"
        require(monotonic() < deadline, "Absolute probe deadline reached before the review protocol")
        reviews = verify_review_protocol(kernel, order, run_id, result)
        save_json(directory, "kernel-review-protocol.json", reviews)
        summary["review_protocol"] = "DISTINCT_SYNTHETIC_IDENTITY_VERIFIED"
    except Exception as error:
        summary["error"] = {"phase": phase, "type": type(error).__name__, "message": str(error)}
    finally:
        if registered is not None:
            if create_sent:
                try:
                    runtime.cleanup()
                except Exception as error:
                    summary["cleanup_error"] = {"type": type(error).__name__, "message": str(error)}
            try:
                id_file = directory / "container-id.json"
                if create_sent and container_id is None and id_file.is_file():
                    saved_id = json.loads(id_file.read_bytes())["id"]
                    require(isinstance(saved_id, str) and re.fullmatch(r"[a-f0-9]{64}", saved_id),
                            "Invalid recovered full container ID")
                    container_id = saved_id
                    summary["container_id"] = container_id
                verify_absence(cli, container_id or profile.name)
                summary["independent_absence"] = "FULL_ID_VERIFIED" if container_id else "NAME_VERIFIED"
            except Exception as error:
                summary["absence_error"] = {"type": type(error).__name__, "message": str(error)}
            try:
                require("cleanup_error" not in summary and "absence_error" not in summary,
                        "Container removal needs successful cleanup and independent absence")
                if create_sent:
                    require(container_id is not None, "Creation outcome lacks a recorded full container ID")
                    summary["container_cleanup"] = "REMOVAL_VERIFIED"
                    attempt = Store().get("attempts", order.attempt_id)
                    reason = "success" if attempt["status"] == "SUBMITTED" else "cancel"
                    if reason == "cancel" and attempt["status"] != "CANCELLED":
                        kernel_json(kernel, "POST", f"/api/v2/host/attempts/{order.attempt_id}/cancel", {})
                    closure = kernel_json(kernel, "POST", prefix + "/cleanup", {
                        **fence, "instance_id": instance_id, "container_id": container_id, "reason": reason,
                        "container_absent": True, "observed_image_id": IMAGE_ID, "observed_profile_sha256": profile_sha256,
                    })
                else:
                    closure = kernel_json(kernel, "POST", prefix + "/abandon", {
                        **fence, "instance_id": instance_id, "creation_outcome": "NOT_SENT", "name_absent": True,
                    })
                save_json(directory, "kernel-container-closure.json", closure)
                require(closure["kernel_lease"] == "CLOSED" and closure["grant_status"].get(grant_id) == "REVOKED",
                        "Kernel lease or exact grant closure is missing")
                summary["kernel_cleanup"] = closure
            except Exception as error:
                summary.setdefault("cleanup_error", {"type": type(error).__name__, "message": str(error)})

    if "error" not in summary and "cleanup_error" not in summary:
        try:
            worker.gateway = RemovedGateway()
            replay = worker.submit_receipt(order, summary["run_id"])
            require(replay == result, "Stored result changed after verified container removal")
            save_json(directory, "kernel-result-after-removal.json", replay)
            require(len(Store().list("host_results")) == 1 and len(Store().list("attempts")) == 1,
                    "Kernel replay duplicated an Attempt or result")
            summary.update(status="PASSED", post_removal_replay="IDENTICAL_WITHOUT_GATEWAY")
        except Exception as error:
            summary["error"] = {"phase": "post-removal-replay", "type": type(error).__name__, "message": str(error)}


def run_probe(name, region="North"):
    require(sys.version_info[:3] == (3, 12, 14) and Path(sys.executable).resolve() == HOST_PYTHON.resolve(),
            "Use the verified direct Python 3.12.14 base interpreter")
    require(SITE_PACKAGES.is_dir(), "Project site-packages are unavailable")
    site.addsitedir(str(SITE_PACKAGES))
    require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,79}", name), "Invalid new evidence directory name")
    evidence = ROOT / "evidence/v2/kernel"
    require(evidence.is_dir() and evidence.resolve() == evidence, "Evidence root must stay inside the project")
    units = {"North": 3, "South": 17}.get(region)
    require(units is not None, "Expected a fixed North or South synthetic case")
    directory = evidence / name
    directory.mkdir(mode=0o700, exist_ok=False)
    os.environ.update(CEO_AGENT_DB_BACKEND="sqlite", CEO_AGENT_AUTH_REQUIRED="0", CEO_AGENT_SCHEDULER_INTERVAL="180",
                      CEO_AGENT_LEDGER=str(directory / "provider-ledger.json"), CEO_AGENT_MAX_REQUESTS="0",
                      CEO_AGENT_MAX_TOKENS="0", PYTHON_DOTENV_DISABLED="1")
    summary = {"status": "FAILED", "review_note": "未经人工抽验", "image_id": IMAGE_ID, "region": region, "units": units,
               "external_provider_requests": 0, "container_cleanup": "NOT_STARTED", "independent_absence": "UNVERIFIED",
               "independent_review_performed": False}
    deadline = monotonic() + 180
    try:
        with kernel_api(directory) as kernel:
            exercise(kernel, directory, region, units, deadline, summary)
    except Exception as error:
        summary["status"] = "FAILED"
        summary.setdefault("error", {"phase": "isolated-kernel", "type": type(error).__name__, "message": str(error)})
    save_json(directory, "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=True), flush=True)
    return 0 if summary["status"] == "PASSED" else 1


if __name__ == "__main__":
    try:
        require(len(sys.argv) in (2, 3), "Expected new evidence directory name and optional North or South")
        result = run_probe(*sys.argv[1:])
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        result = 1
    raise SystemExit(result)
