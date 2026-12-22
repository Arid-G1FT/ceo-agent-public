"""Pinned, allow-listed inputs for an explicitly selected DeerFlow work order."""
import hashlib
import json
from typing import Literal

from packages.contracts.secrets import contains_secret
from packages.contracts.deerflow import writer_files
from packages.contracts.v2 import DeerFlowExecutionManifest

ContextVersion = Literal["work-order/v1"]
LINUX_CONTAINER_TOOL = "deerflow.dedicated_linux_container"
WINDOWS_JOB_TOOL = "deerflow.dedicated_windows_job"
OUTPUTS = "/mnt/user-data/outputs/"
CONTEXT_HEADER = "\nCEO Agent work-order context (JSON):\n"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def freeze_execution_manifest(manifest):
    snapshot = DeerFlowExecutionManifest.model_validate(manifest).model_dump(mode="json")
    return {"snapshot": snapshot, "sha256": digest(canonical(snapshot))}


def execution_binding(task_input, declaration):
    """Resolve the immutable container registration fields from the declared release and claim."""
    pin = freeze_execution_manifest(declaration.get("execution_manifest"))
    if task_input.get("deerflow_execution_manifest") != pin:
        raise ValueError("Frozen DeerFlow execution manifest differs from its capability declaration")
    context = task_input.get("deerflow_context")
    if context is not None:
        snapshot = context.get("snapshot") if isinstance(context, dict) else None
        if (not isinstance(snapshot, dict) or context.get("sha256") != digest(canonical(snapshot))
                or snapshot.get("execution_manifest_sha256") != pin["sha256"]):
            raise ValueError("Frozen DeerFlow work-order context differs from its execution manifest")
    return {
        "image_id": pin["snapshot"]["image_id"],
        "profile_template_sha256": pin["snapshot"]["profile_template_sha256"],
        "execution_manifest_sha256": pin["sha256"],
        "context_manifest_sha256": context["sha256"] if context is not None else None,
    }


def freeze_context(order, capability, upstream):
    contract = order["responsibility"]
    task = order["task_input"]
    snapshot = {"version": "work-order/v1",
                **{key: order[key] for key in ("attempt_id", "project_id", "task_id", "node_id", "output_schema", "stop_conditions")},
                "task_title": task["title"], "description_sha256": digest(task["description"]),
                "constraints": task["constraints"], "output_files": task.get("deerflow_output_files", []),
                "responsibility": {key: contract[key] for key in ("contract_id", "version", "scope", "non_goals",
                                                                    "acceptance_criteria", "permissions")},
                "authority": {"capability": "deerflow", "action": "run", "environment": "local",
                              "resource": "deerflow/" + order["task_id"], "model_name": capability["model"]},
                "declared_tools": capability["tools"], "permission_gaps": capability["permission_gaps"],
                "upstream": upstream}
    if "deerflow_execution_manifest" in task:
        snapshot["execution_manifest_sha256"] = task["deerflow_execution_manifest"]["sha256"]
    if task.get("deerflow_output_limits"):
        snapshot["output_policy"] = writer_files(snapshot["output_files"], task["deerflow_output_limits"], snapshot["version"])
    encoded = canonical(snapshot)
    if contains_secret(snapshot) or len(encoded.encode("utf8")) > 65536:
        raise ValueError("DeerFlow work-order context contains restricted data or exceeds 64 KiB")
    return {"snapshot": snapshot, "sha256": digest(encoded)}


def dispatch_prompt(task, grant_id):
    prompt = task["description"]
    names = task.get("deerflow_output_files", [])
    if names:
        prompt += "\nCreate and present each approved output file:\n" + "\n".join(OUTPUTS + name for name in names)
    frozen = task.get("deerflow_context")
    if frozen:
        if (frozen["sha256"] != digest(canonical(frozen["snapshot"]))
                or frozen["snapshot"]["description_sha256"] != digest(task["description"])):
            raise ValueError("Pinned DeerFlow work-order context digest mismatch")
        prompt += CONTEXT_HEADER + canonical({**frozen, "dispatch_grant_id": grant_id})
    return prompt
