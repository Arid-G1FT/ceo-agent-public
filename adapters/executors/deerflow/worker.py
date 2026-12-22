"""Run an explicitly authorized Kernel work order on a dedicated local DeerFlow gateway."""

import hashlib
import json
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

from adapters.executors.deerflow.threads import DeerFlowThreads
from adapters.executors.deerflow.artifacts import collect_outputs
from packages.contracts.deerflow import EVENT_PAGE_SIZE, current_deerflow_run
from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
from packages.contracts.deerflow_report import retained_report_outputs
from packages.contracts.secrets import contains_secret
from packages.contracts.v2 import ExecutionResult, Usage, WorkOrder


JOURNAL_SETTLE_SECONDS = 10


def _uuid(value):
    if str(UUID(value)) != value:
        raise ValueError("expected canonical Kernel UUID")
    return value


def _checked(response):
    if response.status_code not in (200, 201):
        raise RuntimeError(f"Kernel HTTP {response.status_code}")
    return response.json()


def _match_tool_result(row, last_lead, finished_calls):
    """RunJournal stores tool results without caller metadata; the lead call binds them."""
    result = row.get("content")
    if (not last_lead or last_lead.get("event_type") != "llm.ai.response" or not isinstance(result, dict)
            or result.get("type") != "tool" or result.get("status") != "success"):
        raise ValueError("unattributed DeerFlow tool result")
    owner = last_lead.get("content")
    call_id, name = result.get("tool_call_id"), result.get("name")
    if (not isinstance(owner, dict) or owner.get("type") != "ai" or not isinstance(owner.get("tool_calls"), list)
            or not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name
            or call_id in finished_calls):
        raise ValueError("invalid or repeated DeerFlow tool result")
    calls = [call for call in owner["tool_calls"] if isinstance(call, dict) and call.get("id") == call_id]
    if len(calls) != 1 or calls[0].get("name") != name:
        raise ValueError("DeerFlow tool result does not match the lead call")
    finished_calls.add(call_id)


def _synthetic_output(gateway, run, expected_marker):
    if not isinstance(expected_marker, str) or not re.fullmatch(r"DF_SAMPLE_[0-9]{1,12}", expected_marker):
        raise ValueError("expected a synthetic DeerFlow acceptance marker")
    if run["status"] != "success":
        raise ValueError("synthetic output requires a successful Run")
    path = f"/api/threads/{run['thread_id']}/runs/{run['run_id']}/messages?limit=16"
    page = gateway._request("GET", path)
    if not isinstance(page, dict) or not isinstance(page.get("data"), list) or len(page["data"]) > 16:
        raise ValueError("invalid DeerFlow Run message page")
    seq = 0
    last_lead = None
    finished_calls = set()
    for row in page["data"]:
        if (not isinstance(row, dict) or row.get("thread_id") != run["thread_id"] or row.get("run_id") != run["run_id"]
                or row.get("category") != "message" or type(row.get("seq")) is not int or row["seq"] <= seq
                or not isinstance(row.get("metadata"), dict)):
            raise ValueError("DeerFlow message ownership or order could not be verified")
        seq = row["seq"]
        caller = row["metadata"].get("caller")
        if caller == "lead_agent":
            last_lead = row
            finished_calls.clear()
        elif "caller" not in row["metadata"] and row.get("event_type") == "llm.tool.result":
            _match_tool_result(row, last_lead, finished_calls)
        elif not isinstance(caller, str) or not caller.startswith(("subagent:", "middleware:")):
            raise ValueError("unknown DeerFlow message caller")
    if not last_lead or last_lead.get("event_type") != "llm.ai.response":
        raise ValueError("missing final lead-agent response")
    message = last_lead.get("content")
    if (not isinstance(message, dict) or message.get("type") != "ai" or message.get("tool_calls")
            or message.get("invalid_tool_calls") or not isinstance(message.get("additional_kwargs"), dict)
            or message["additional_kwargs"].get("hide_from_ui") or message["additional_kwargs"].get("deerflow_error_fallback")
            or message.get("content") != expected_marker):
        raise ValueError("final DeerFlow output does not match the synthetic marker")
    return {"seq": last_lead["seq"], "text": message["content"]}


def read_synthetic_output(gateway, attempt_id, run_id, expected_marker):
    """Read the exact acceptance output from the latest page of this owned successful Run."""
    run = gateway.get_run(_uuid(attempt_id), _uuid(run_id))
    return _synthetic_output(gateway, run, expected_marker)


class DeerFlowWorker:
    """The caller owns the local clients, credential configuration and gateway lifecycle."""

    def __init__(self, kernel_client, gateway: DeerFlowThreads, model_name: str):
        url = urlsplit(str(kernel_client.base_url))
        if url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password or url.query or url.fragment:
            raise ValueError("expected loopback Kernel client")
        if not model_name.strip():
            raise ValueError("expected DeerFlow model profile")
        self.kernel = kernel_client
        self.gateway = gateway
        self.model_name = model_name

    def _post(self, path, body):
        return _checked(self.kernel.post(path, json=body, follow_redirects=False))

    def claim(self, task_id, claim_body) -> WorkOrder:
        result = self._post(f"/api/v2/host/tasks/{_uuid(task_id)}/claim", claim_body)
        return WorkOrder.model_validate(result)

    def recover(self, task_id, claim_identity):
        """Reattach to the persisted Run from the original claim, without resubmitting it."""
        recovery = self._post(f"/api/v2/host/tasks/{_uuid(task_id)}/deerflow-recovery",
                              {**claim_identity, "model_name": self.model_name})
        order = WorkOrder.model_validate(recovery["order"])
        run = self.poll(order, _uuid(recovery["run_id"]))
        if recovery["needs_heartbeat"]:
            fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
            current = self._post(f"/api/v2/host/attempts/{order.attempt_id}/heartbeat",
                                 {**fence, "source_ref": "deerflow:bound-run-recovery"})
            order = WorkOrder.model_validate(current)
        return order, run

    def resume_checkpoint(self, order, parent_run, checkpoint, interrupt_id, reply):
        """Continue a named informational interrupt under an exact, separate Kernel grant."""
        from adapters.executors.deerflow.container_threads import ContainerThreads

        order = WorkOrder.model_validate(order)
        if not isinstance(reply, str) or not reply.strip() or len(reply) > 2048 or contains_secret(reply):
            raise ValueError("Expected a bounded, non-secret text reply")
        owner = self._run_owner(order, parent_run)
        attempt_path = f"/api/v1/attempts/{order.attempt_id}"
        current = _checked(self.kernel.get(attempt_path, follow_redirects=False))
        container_owner = self._continuation_container(order, current)
        if isinstance(self.gateway, ContainerThreads) and not container_owner:
            raise PermissionError("Continuation requires a Kernel-bound container")
        owner.update(container_owner)
        path = f"/api/v2/host/attempts/{_uuid(order.attempt_id)}/deerflow-resume"
        request = {**owner, "checkpoint_id": _uuid(checkpoint), "interrupt_id": interrupt_id,
                   "reply_sha256": hashlib.sha256(reply.encode()).hexdigest(), "model_name": self.model_name}
        step = self._post(path, {**request, "phase": "check"})
        if step["status"] == "bound":
            return self.gateway.get_run(order.attempt_id, step["run_id"])
        if container_owner and (current.get("deerflow_checkpoint") or {}).get("state") != "RESTORED":
            raise PermissionError("Container continuation requires a restored checkpoint")
        if step["status"] == "unreserved":
            if self.gateway.pending_input(order.attempt_id) != (checkpoint, interrupt_id):
                raise ValueError("Gateway checkpoint changed")
            attempt_id, live_owner, binding = self._bind_existing(order, parent_run)
            observed = self.gateway.get_run(attempt_id, parent_run)
            if observed["status"] != "waiting_for_input":
                raise ValueError("Gateway checkpoint no longer waiting for input")
            self._sync_events(attempt_id, live_owner, binding, observed["status"], require_terminal=True)
            step = self._post(path, {**request, "phase": "reserve"})
        if step["status"] == "bound":
            return self.gateway.get_run(order.attempt_id, step["run_id"])
        if container_owner:
            if step["status"] != "reserved":
                raise PermissionError("Container continuation requires a reserved Kernel response")
            current = _checked(self.kernel.get(attempt_path, follow_redirects=False))
            container = current.get("deerflow_container") or {}
            if any(container.get(field) != value for field, value in container_owner.items()):
                raise PermissionError("Kernel continuation container changed after reservation")
            candidate = {"attempt_id": order.attempt_id, "parent_run_id": owner["run_id"], "key": _uuid(step["key"]),
                         **{field: request[field] for field in ("checkpoint_id", "interrupt_id", "reply_sha256", "model_name")}}
            run = self.gateway.submit_restored_resume(order, current, candidate, reply)
        else:
            run = self.gateway.submit_resume(order.attempt_id, parent_run, checkpoint, interrupt_id, reply,
                                             self.model_name, step["key"])
        binding = self._post(path + "-binding", {**owner, "key": step["key"], "child_run_id": run["run_id"]})
        if binding["status"] == "CANCELLED":
            return self.poll(order, run["run_id"])
        return run

    def start(self, order) -> dict:
        order = WorkOrder.model_validate(order)
        attempt_id = _uuid(order.attempt_id)
        status = _checked(self.kernel.get("/api/v1/system/status", follow_redirects=False))
        if status.get("execution_enabled") is not True:
            raise PermissionError("Kernel execution paused")
        fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
        # Even on replay use the Kernel's current order, not the caller's cached prompt.
        current = WorkOrder.model_validate(self._post(f"/api/v2/host/attempts/{attempt_id}/heartbeat",
                                                      {**fence, "source_ref": "deerflow:pre-dispatch"}))
        if current.attempt_id != attempt_id:
            raise ValueError("unexpected Kernel attempt")
        response = self.kernel.post(f"/api/v2/host/attempts/{attempt_id}/deerflow-dispatch",
            json={**fence, "model_name": self.model_name}, follow_redirects=False)
        if response.status_code == 403:
            raise PermissionError("DeerFlow run requires an active matching Kernel grant")
        grant = _checked(response)
        if grant.get("decision") != "ALLOW" or not grant.get("grant_id"):
            raise PermissionError("DeerFlow run requires an active matching Kernel grant")
        prompt = dispatch_prompt(current.task_input, grant["grant_id"])
        if current.task_input.get("deerflow_context") and grant.get("input_sha256") != digest(prompt):
            raise ValueError("Kernel and Worker disagree on the pinned model input")
        attempt = _checked(self.kernel.get(f"/api/v1/attempts/{attempt_id}", follow_redirects=False))
        container = attempt.get("deerflow_container")
        resource = None
        if container is not None:
            from adapters.executors.deerflow.container_threads import ContainerThreads

            if (not isinstance(self.gateway, ContainerThreads) or not isinstance(container, dict)
                    or attempt.get("deerflow_job") or container.get("scope") != "dedicated_linux_gateway_container"
                    or container.get("state") != "RUNNING" or container.get("attempt_id") != attempt_id
                    or container.get("grant_id") != grant["grant_id"]):
                raise PermissionError("An owned running dedicated container is required for dispatch")
            instance_id, container_id = container.get("instance_id"), container.get("container_id")
            if (not isinstance(instance_id, str) or not isinstance(container_id, str)
                    or re.fullmatch(r"[a-f0-9]{64}", container_id) is None):
                raise PermissionError("Invalid dedicated container identity")
            try:
                _uuid(instance_id)
            except ValueError:
                raise PermissionError("Invalid dedicated container identity") from None
            fields = ("attempt_id", "instance_id", "container_id", "image_id", "profile_sha256")
            if self.gateway.owned_container() != {key: container.get(key) for key in fields}:
                raise PermissionError("The dedicated container runtime differs from the Kernel registration")
            resource = {"instance_id": instance_id, "container_id": container_id}
        if current.task_input.get("deerflow_output_limits"):
            if resource is None:
                job = attempt.get("deerflow_job", {})
                if job.get("scope") != "dedicated_windows_gateway_process_tree" or job.get("grant_id") != grant["grant_id"]:
                    raise PermissionError("A registered dedicated gateway is required for approved file writes")
                resource = {"job_id": job["job_id"]}
            files = current.task_input["deerflow_context"]["snapshot"]["output_policy"]
            expected = {"attempt_id": attempt_id, "grant_id": grant["grant_id"], **resource,
                        "files_sha256": digest(canonical(files)), "input_sha256": grant["input_sha256"]}
            if self.gateway.writer_binding(attempt_id) != expected:
                raise PermissionError("Wrong dedicated gateway output binding")
        self.gateway.create(attempt_id)
        run = self.gateway.submit_run(attempt_id, prompt, self.model_name)
        owner = self._run_owner(current, run["run_id"])
        binding = self._post(f"/api/v2/host/attempts/{attempt_id}/deerflow-run", owner)
        if binding["status"] == "CANCELLED":
            return self._observe_stop(attempt_id, owner, binding)
        return run

    @staticmethod
    def _run_owner(order, run_id):
        order = WorkOrder.model_validate(order)
        return {**order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"}),
                "run_id": _uuid(run_id)}

    def _continuation_container(self, order, current):
        container = current.get("deerflow_container")
        if not container:
            return {}
        from adapters.executors.deerflow.container_threads import ContainerThreads

        fields = ("attempt_id", "instance_id", "container_id", "image_id", "profile_sha256")
        if (not isinstance(self.gateway, ContainerThreads) or container.get("attempt_id") != order.attempt_id
                or (container.get("state") != "RUNNING" and current.get("status") != "CANCELLED")
                or self.gateway.owned_container() != {field: container.get(field) for field in fields}):
            raise PermissionError("Continuation requires the current owned container runtime")
        return {field: container[field] for field in ("instance_id", "container_id")}

    def _bind_existing(self, order, run_id, current=None):
        order = WorkOrder.model_validate(order)
        attempt_id = _uuid(order.attempt_id)
        owner = self._run_owner(order, run_id)
        if current is None:
            current = _checked(self.kernel.get(f"/api/v1/attempts/{attempt_id}", follow_redirects=False))
        self._continuation_container(order, current)
        if current.get("host_identity") != owner["identity"] or current.get("lease_id") != owner["lease_id"]:
            raise PermissionError("DeerFlow Run belongs to a different work order")
        if (current_deerflow_run(current) == run_id and current["status"] != "CANCELLED"
                and current.get("fencing_token") == owner["fencing_token"]):
            return attempt_id, owner, current
        if not current.get("deerflow_run_id"):
            # Historical dispatches may predate persistent Run binding. Never submit
            # a new Run to recover one; the gateway verifies the existing owner here.
            self.gateway.get_run(attempt_id, run_id)
        state = self._post(f"/api/v2/host/attempts/{attempt_id}/deerflow-run", owner)
        return attempt_id, owner, state

    def _observe_stop(self, attempt_id, owner, binding):
        run_id = owner["run_id"]
        run = self.gateway.get_run(attempt_id, run_id)
        active = ("running", "pending", "waiting_for_input")
        observation = dict(owner)
        if run["status"] in active:
            try:
                observation["cancel_http"] = self.gateway.cancel_run(attempt_id, run_id)
            except RuntimeError:
                # Completion can race the cancel endpoint's status check.
                run = self.gateway.get_run(attempt_id, run_id)
                if run["status"] in active:
                    raise
            else:
                run = self.gateway.get_run(attempt_id, run_id)
        self._post(f"/api/v2/host/attempts/{attempt_id}/deerflow-stop-observation",
                   {**observation, "gateway_status": run["status"]})
        self._sync_events(attempt_id, owner, binding, run["status"])
        return run

    def _sync_events(self, attempt_id, owner, binding, status, *, require_terminal=False):
        cursor = binding.get("deerflow_event_cursor", 0)
        state_changed = status != binding.get("deerflow_gateway_status")
        terminal_seen = binding.get("deerflow_terminal_event_seen", False)
        deadline = time.monotonic() + JOURNAL_SETTLE_SECONDS
        while True:
            events = self.gateway.event_page(attempt_id, owner["run_id"], cursor)
            accepted = True
            # Short active Runs may still have the entire RunJournal in an upstream buffer.
            if events or state_changed:
                receipt = self._post(f"/api/v2/host/attempts/{attempt_id}/deerflow-events",
                                     {**owner, "after_seq": cursor, "events": events, "gateway_status": status})
                cursor = receipt["cursor"]
                terminal_seen = receipt["terminal_seen"]
                accepted = receipt["accepted"]
                if accepted:
                    state_changed = False
            if accepted and len(events) < EVENT_PAGE_SIZE:
                if not require_terminal or terminal_seen:
                    return
            if time.monotonic() >= deadline:
                raise TimeoutError("DeerFlow journal sync pending; retry the same Run receipt")
            if accepted and len(events) < EVENT_PAGE_SIZE:
                time.sleep(0.2)

    def cancel(self, order, run_id):
        """Revoke result writes first, then interrupt the owned Run and observe its state."""
        order = WorkOrder.model_validate(order)
        attempt_id = _uuid(order.attempt_id)
        owner = self._run_owner(order, run_id)
        self._post(f"/api/v2/host/attempts/{attempt_id}/cancel", owner)
        _, _, binding = self._bind_existing(order, run_id)
        return self._observe_stop(attempt_id, owner, binding)

    def poll(self, order, run_id):
        """Deliver cancellation requested through the Kernel, including after worker restart."""
        attempt_id, owner, binding = self._bind_existing(order, run_id)
        if binding["status"] == "CANCELLED":
            return self._observe_stop(attempt_id, owner, binding)
        run = self.gateway.get_run(attempt_id, run_id)
        self._sync_events(attempt_id, owner, binding, run["status"])
        return run

    def record_process_cleanup(self, order, run_id, observation):
        """Record a supervisor's observed process exit without asserting whole-run cleanup."""
        attempt_id, owner, binding = self._bind_existing(order, run_id)
        if binding["status"] != "CANCELLED":
            raise ValueError("Process cleanup requires a locally cancelled work order")
        run = self.gateway.get_run(attempt_id, run_id)
        return self._post(f"/api/v2/host/attempts/{attempt_id}/deerflow-stop-observation",
                          {**owner, "gateway_status": run["status"], "process_exit": observation})

    def submit_receipt(self, order, run_id, *, expected_marker=None) -> dict:
        order = WorkOrder.model_validate(order)
        attempt_id = _uuid(order.attempt_id)
        attempt = _checked(self.kernel.get(f"/api/v1/attempts/{attempt_id}", follow_redirects=False))
        if (attempt.get("host_identity") != order.identity.model_dump() or attempt.get("lease_id") != order.lease_id
                or attempt.get("fencing_token") != order.fencing_token or attempt.get("status") not in
                ("RUNNING", "SUBMITTED", "FAILED")):
            raise PermissionError("DeerFlow receipt requires the owning Kernel fence")
        owner = self._run_owner(order, run_id)
        closed_container = attempt.get("deerflow_container", {})
        if attempt.get("execution_lease_closed") and closed_container.get("lifecycle_receipt"):
            marker = hashlib.sha256(expected_marker.encode()).hexdigest() if expected_marker is not None else None
            return self._post(f"/api/v1/attempts/{attempt_id}/deerflow-container/result",
                              {**owner, "instance_id": closed_container["instance_id"],
                               "container_id": closed_container["container_id"], "marker_sha256": marker})
        closed_job = attempt.get("deerflow_job", {})
        if attempt.get("execution_lease_closed") and closed_job.get("lifecycle_receipt"):
            marker = hashlib.sha256(expected_marker.encode()).hexdigest() if expected_marker is not None else None
            return self._post(f"/api/v1/attempts/{attempt_id}/deerflow-job/result",
                              {**owner, "job_id": closed_job["job_id"], "marker_sha256": marker})
        output_plan = None
        if attempt.get("deerflow_output_files"):
            output_plan = self._post(f"/api/v2/host/attempts/{attempt_id}/deerflow-outputs", owner)
            if "prior_receipt" in output_plan:
                return output_plan["prior_receipt"]
            if expected_marker is not None:
                raise ValueError("A files work order requires its approved business outputs")
        attempt_id, owner, binding = self._bind_existing(order, _uuid(run_id), attempt)
        run = self.gateway.get_run(attempt_id, run_id)
        if run["status"] not in ("success", "error", "timeout", "interrupted"):
            raise ValueError("DeerFlow run has no terminal receipt yet")
        # Current dispatches use the pinned DB journal. Wait for its durable final event
        # before reading the final answer or closing the claim; retain replay of older results.
        self._sync_events(attempt_id, owner, binding, run["status"],
                          require_terminal=bool(attempt.get("deerflow_grant_id")) and attempt["status"] == "RUNNING")
        usage = Usage()
        lineage = attempt.get("deerflow_continuations", [])
        prior_runs = [self.gateway.get_run(attempt_id, step["parent_run_id"]) for step in lineage]
        segments = [*prior_runs, run]
        if all(item["llm_call_count"] > 0 and item["total_input_tokens"] > 0
               and item["total_input_tokens"] + item["total_output_tokens"] == item["total_tokens"] for item in segments):
            source = f"deerflow:thread:{attempt_id}:run-lineage" if prior_runs else f"deerflow:run:{run_id}"
            usage = Usage(status="OBSERVED", input_tokens=sum(item["total_input_tokens"] for item in segments),
                          output_tokens=sum(item["total_output_tokens"] for item in segments), source_ref=source)
        successful = run["status"] == "success"
        artifacts, evidence = [], []
        if successful:
            record = {**run, "review_note": "未经人工抽验"}
            if attempt.get("deerflow_context_sha256"):
                record.update(context_sha256=attempt["deerflow_context_sha256"], input_sha256=attempt["deerflow_input_sha256"],
                              dispatch_grant_id=attempt["deerflow_grant_id"])
            if prior_runs:
                record.update(prior_runs=prior_runs, continuation_chain=lineage)
            raw = json.dumps(record, ensure_ascii=False, sort_keys=True)
            artifacts.append({"name": "deerflow-run.json", "content_type": "application/json", "content": raw})
            evidence.append({"artifact_index": 0, "statement": "DeerFlow 网关报告该 Attempt 的 Run 成功，未经人工抽验。"})
            if output_plan:
                retained = retained_report_outputs(order.task_input, attempt, run_id)
                for item, file_digest in collect_outputs(self.gateway, run, output_plan["files"], output_plan.get("output_policy"),
                                                         retained=retained):
                    if item["name"] in retained:
                        source_run = attempt["deerflow_checkpoint"]["parent_run_id"]
                        evidence.append({"artifact_index": len(artifacts), "statement":
                            f"Source Run {source_run} retained {item['name']} in Run {run_id}. "
                            f"SHA-256 {file_digest}; approval {output_plan['grant_id']}; not manually audited."})
                        artifacts.append(item)
                        continue
                    evidence.append({"artifact_index": len(artifacts), "statement":
                        f"Run {run_id} 已呈现 {item['name']}；变更清单及取回文件的 SHA-256 {file_digest} 相符，"
                        f"派发授权 {output_plan['grant_id']}。未经人工抽验。"})
                    artifacts.append(item)
            if expected_marker is not None:
                output = _synthetic_output(self.gateway, run, expected_marker)
                artifacts.append({"name": "deerflow-output.txt", "content": output["text"]})
                evidence.append({"artifact_index": 1, "statement":
                    f"合成输出来自 DeerFlow Run {run_id} 的主模型终答 seq={output['seq']}，未经人工抽验。"})
        result = ExecutionResult(attempt_id=attempt_id, identity=order.identity, lease_id=order.lease_id,
            fencing_token=order.fencing_token, idempotency_key=f"deerflow-run-{run_id}", trace_id=run_id,
            status="SUBMITTED" if successful else "FAILED", summary=f"DeerFlow Run {run['status']}；未经人工抽验",
            usage=usage, cleanup_status="UNAVAILABLE", artifacts=artifacts, evidence=evidence)
        return self._post("/api/v2/host/results", result.model_dump(mode="json"))
