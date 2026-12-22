"""Host-owned, ledger-backed sends for a pinned DeerFlow report."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
import stat
from time import monotonic
from uuid import uuid4

from adapters.executors.kimi_code import provider
from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
from packages.contracts.deerflow_report import (
    _PREFIX, _file_receipt, _files, _tool_message, build_report_request, parse_report_response, report_policy, report_policy_sha256,
    report_source_seal, report_turn_digest, verify_report_tools,
)

from .container_broker import make_report_request, make_report_response
from .container_runtime import _quota_lock
from .provider_broker import (
    BrokerError, BrokerNotReady, HostTextBroker, ProviderResponse, _DESTINATION, _HASH, _document,
    _read_cache, _safe_path, _settle, _usage, _uuid, _write_cache,
)


_CACHE_VERSION = "deerflow-report-cache/v2"
_UNSPECIFIED = object()
_SLOT_FIELDS = ("request_id", "run_id", "container_id", "instance_id", "body_sha256", "turn_digest",
                "slot", "purpose", "previous_delivery_sha256")


class HostReportBroker(HostTextBroker):
    """No container-authored history. The trusted Host supplies any tool observation."""
    def __init__(self, kernel, order, runtime, sender, *, observe_tool=None, read_restored_file=None):
        super().__init__(kernel, order, runtime, sender)
        if any(value is not None and not callable(value) for value in (observe_tool, read_restored_file)):
            raise BrokerError("Invalid Host report observer")
        self.observe_tool = observe_tool
        self.read_restored_file = read_restored_file

    def _request(self, owned, grant, run, request, slot, purpose, previous, prompt, files, turns):
        if not _uuid(request):
            raise BrokerError("Invalid report request identity")
        body = build_report_request(prompt, files, turns, purpose=purpose)
        body_hash = sha256(body).hexdigest()
        authority = dict(self.fence, run_id=run, request_id=request, container_id=owned["container_id"],
                         instance_id=owned["instance_id"], body_sha256=body_hash, slot=slot, purpose=purpose,
                         previous_delivery_sha256=previous,
                         turn_digest=report_turn_digest(self.order.attempt_id, run, slot, purpose, body_hash, previous))
        binding = digest(canonical({**owned, **authority, "egress_policy_sha256": report_policy_sha256()}))
        # The encoded bytes cover schemas, arguments and messages; allow fixed and per-message framing.
        bound = len(body) + 1024 + 64 * len(_document(body)["messages"]) + report_policy()["parameters"]["max_tokens"]
        expected = {key: authority[key] for key in _SLOT_FIELDS}
        expected.update(attempt_id=self.order.attempt_id, grant_id=grant, egress_policy_sha256=report_policy_sha256())
        return authority, binding, bound, body, expected

    def _authorize_report(self, authority, grant, phase, deadline, delivery=None, *, preflight=False):
        if monotonic() >= deadline:
            raise BrokerError("Report deadline elapsed")
        payload = {**authority, "phase": phase}
        if preflight:
            payload["preflight"] = True
        if delivery is not None:
            payload["delivery_sha256"] = delivery
        response = self.kernel.post(self.path + "/deerflow-container/inference-authorize",
                                    json=payload, follow_redirects=False)
        expected = {"decision": "CHECKED" if preflight else "ALLOW", **_DESTINATION,
                    "grant_id": grant, "attempt_id": self.order.attempt_id,
                    "egress_policy_sha256": report_policy_sha256(), "delivery_sha256": delivery,
                    **{key: authority[key] for key in ("run_id", "request_id", "slot", "purpose",
                                                       "previous_delivery_sha256")}}
        if response.status_code != 200 or response.json() != expected or monotonic() >= deadline:
            raise BrokerError("Report authority denied")

    def _read_receipt(self, cache, record, parse):
        if record is None or record["broker_send_state"] != "SEND_STARTED":
            raise BrokerError("Missing original report send receipt")
        return _read_cache(cache, record, version=_CACHE_VERSION, projector=parse)

    def _prior(self, directory, rows, owned, grant, run, prompt, files, *, source_proof=None, restored=None):
        turns, previous, summary = [], None, False
        checked = {"slots": [], "files": {}} if restored else None
        for index, row in enumerate(rows, 1):
            old = restored and index <= len(restored["report_source"]["slots"])
            actual_owned = {**owned, **restored["source"]} if old else owned
            actual_run = restored["parent_run_id"] if old else run
            actual_directory = directory.parent.parent / "report-broker" if old else directory
            if old:
                _safe_path(actual_directory, stat.S_ISDIR)
            proof = checked if old else source_proof
            purpose = row["purpose"]
            if summary and purpose == "summary":
                raise BrokerError("Report summary already completed")
            _, binding, bound, _, expected = self._request(
                actual_owned, grant, actual_run, row["request_id"], index, purpose, previous, prompt, files, turns)
            if row.keys() != expected.keys() | {"delivery_sha256"} or any(row[k] != v for k, v in expected.items()):
                raise BrokerError("Report source does not match this verified generation")
            record = self._record(row["request_id"], binding, bound)
            cache = actual_directory / (row["request_id"] + ".json")
            parser = self._projector(files, purpose, turns, bound)
            status, usage, http, body = self._read_receipt(cache, record, parser)
            if status != "SUCCEEDED" or body is None or sha256(body).hexdigest() != row["delivery_sha256"]:
                raise BrokerError("Missing matching report delivery")
            if proof is None:
                _settle(record, status, usage, http)
            else:
                settlement = {"status": "SUCCEEDED", "reconciliation_status": "SETTLED", "usage_status": "AUDITED",
                              "http_status": http, "tokens": usage["total_tokens"], "input_tokens": usage["prompt_tokens"],
                              "output_tokens": usage["completion_tokens"], "process_started": True,
                              "provider": _DESTINATION["provider"], "model": _DESTINATION["model"]}
                if not record.get("settled_at") or any(record.get(key) != value for key, value in settlement.items()):
                    raise BrokerError("Source report receipt is not already settled")
                witness = {"request_id": row["request_id"], "delivery_sha256": row["delivery_sha256"],
                           "host_receipt_sha256": digest(canonical(record)), "tool_observation_sha256": None}
                proof["slots"].append(witness)
            previous = row["delivery_sha256"]
            choice = _document(body)["choices"][0]
            if purpose == "summary":
                summary = True
            elif choice["finish_reason"] != "tool_calls":
                raise BrokerError("The report already finished")
            else:
                message = choice["message"]
                if old:
                    observations = self._observe_restored(message, files, restored["report_source"]["files"])
                elif self.observe_tool is not None:
                    # The observer cannot mutate the verified response or source metadata.
                    observations = self.observe_tool(dict(row), _document(body)["choices"][0]["message"])
                else:
                    raise BrokerError("Report continuation lacks independent tool observations")
                turn = verify_report_tools(message, files, observations)
                turns.append(turn)
                if proof is not None:
                    witness["tool_observation_sha256"] = turn["sha256"]
                    for name, raw in observations[0]["files"].items():
                        checksum = sha256(raw).hexdigest()
                        if proof["files"].setdefault(name, checksum) != checksum:
                            raise BrokerError("Source report file changed during observation")
        if restored and checked != restored["report_source"]:
            raise BrokerError("Restored report disagrees with sealed Host and native source evidence")
        return turns, previous, summary

    def _observe_restored(self, message, files, source_files):
        _, call_id, name, args = _tool_message(message, files)
        names = [args["name"]] if name == "write_approved_file" else sorted(files)
        if self.read_restored_file is None:
            raise BrokerError("Restored report lacks a bounded independent file reader")
        raw = {key: self.read_restored_file(key, files[key]["max_bytes"]) for key in names}
        receipts = [_file_receipt(key, raw[key], files) for key in names]
        if any(item["sha256"] != source_files.get(key) for key, item in zip(names, receipts)):
            raise BrokerError("Restored report artifact differs from the validated source")
        return [{"call_id": call_id, "name": name, "files": raw,
                 "result": receipts[0] if name == "write_approved_file" else {"files": receipts}}]

    def _restored_scope(self, attempt, owned, run, slot, directory, grant):
        value = attempt.get("deerflow_checkpoint") or {}
        if run == attempt["deerflow_run_id"] and value.get("state") != "RESTORED":
            return None
        lineage = attempt.get("deerflow_continuations") or []
        proof = value.get("report_source")
        source = value.get("source") or {}
        related = ("parent_run_id", "checkpoint_id", "interrupt_id")
        if (value.get("state") != "RESTORED" or directory.parent.name != "replacement" or not proof
                or set(source) != {"instance_id", "container_id", "profile_sha256"}
                or value.get("parent_run_id") != attempt["deerflow_run_id"] or len(lineage) != 1
                or run == value.get("parent_run_id") or lineage[0]["run_id"] != run
                or any(lineage[0][key] != value[key] for key in related)
                or value["target_instance_id"] != owned["instance_id"]
                or value["target_profile_sha256"] != owned["profile_sha256"]
                or value["replacement_proof"]["target_container_id"] != owned["container_id"]
                or slot <= len(proof["slots"])
                or value.get("report_source_seal_sha256") != report_source_seal(
                    self.order.attempt_id, grant, owned["deadline_at"], value)):
            raise BrokerError("Report Run has no matching sealed predecessor")
        for path in (directory.parent, directory.parent.parent):
            _safe_path(path, stat.S_ISDIR)
        return value

    def checkpoint_source(self, run_id, prompt_sha256):
        """Observe a complete live source prefix, without egress or ledger mutation."""
        try:
            directory = Path(self.runtime.directory) / "report-broker"
            _safe_path(directory, stat.S_ISDIR)
            with _quota_lock(directory / "writer.lock"):
                attempt, owned, grant, deadline = self._owned_context(
                    run_id, str(uuid4()), prompt_sha256, report_policy_sha256())
                if (attempt.get("deerflow_gateway_status") != "waiting_for_input"
                        or attempt.get("deerflow_terminal_event_seen") is not True):
                    raise BrokerError("Source report has no durable native pause")
                rows = attempt.get("deerflow_report_slots")
                if type(rows) is not list or not 1 <= len(rows) < report_policy()["max_turns"]:
                    raise BrokerError("Source report prefix is outside the continuation limit")
                task = self.order.task_input
                prompt = dispatch_prompt(task, grant)
                files = task["deerflow_context"]["snapshot"]["output_policy"]
                proof = {"slots": [], "files": {}}
                self._prior(directory, rows, owned, grant, run_id, prompt, files, source_proof=proof)
                if not proof["files"] or monotonic() >= deadline:
                    raise BrokerError("Source report has no live verified output")
                return proof
        except Exception:
            raise BrokerError("Report source has no complete recoverable evidence") from None

    def _record(self, request, binding, bound):
        record = provider.project_broker_record(request)
        if record is not None and (record["attempt_id"] != self.order.attempt_id
                or record["binding_sha256"] != binding or record["reserved_tokens"] != bound):
            raise BrokerError("Unmatched report ledger receipt")
        return record

    @staticmethod
    def _projector(files, purpose, turns, bound):
        def project(document, raw):
            clean, usage = parse_report_response(raw, files, purpose=purpose, completed_turns=turns,
                                                 reserved_tokens=bound)
            if _usage(document.get("usage")) != usage:
                raise BrokerError("Report usage did not reconcile")
            return clean
        return project

    def _send_report(self, body, deadline, cache, record, project):
        http = None
        usage = None
        try:
            if monotonic() >= deadline:
                raise BrokerError("Report Provider deadline elapsed")
            response = self.sender(body, deadline=deadline)
            if (not isinstance(response, ProviderResponse) or type(response.status_code) is not int
                    or not 100 <= response.status_code <= 599 or type(response.body) is not bytes
                    or len(response.body) > report_policy()["max_response_bytes"]):
                raise BrokerError("Invalid report transport response")
            http = response.status_code
            document = _document(response.body)
            usage = _usage(document.get("usage"))
            if usage is None:
                raise BrokerError("Report usage unavailable")
            clean = None
            if http == 200 and monotonic() < deadline:
                try:
                    clean = project(document, response.body)
                except (ValueError, BrokerError):
                    pass
            status = "SUCCEEDED" if clean is not None else "FAILED"
            _write_cache(cache, record, status, usage, http, clean, version=_CACHE_VERSION)
        except Exception:
            _settle(record, "FAILED", usage, http)
            raise BrokerError("Report Provider result unavailable") from None

    def _complete_report(self, run, request, prompt_hash, slot, purpose, *, previous_digest=_UNSPECIFIED):
        if (type(slot) is not int or not 1 <= slot <= report_policy()["max_turns"]
                or purpose not in ("lead", "summary") or not _uuid(request)):
            raise BrokerError("Invalid report slot")
        directory = Path(self.runtime.directory) / "report-broker"
        directory.mkdir(mode=0o700, exist_ok=True)
        _safe_path(directory, stat.S_ISDIR)
        with _quota_lock(directory / "writer.lock"):
            attempt, owned, grant, deadline = self._owned_context(run, request, prompt_hash, report_policy_sha256())
            rows = attempt.get("deerflow_report_slots", [])
            if (not isinstance(rows, list) or not slot - 1 <= len(rows) <= report_policy()["max_turns"]
                    or any(type(row) is not dict or type(row.get("slot")) is not int or row["slot"] != index
                           for index, row in enumerate(rows, 1))):
                raise BrokerError("Invalid report slot projection")
            task = self.order.task_input
            prompt = dispatch_prompt(task, grant)
            files = task["deerflow_context"]["snapshot"]["output_policy"]
            restored = self._restored_scope(attempt, owned, run, slot, directory, grant)
            turns, previous, summary = self._prior(directory, rows[:slot - 1], owned, grant, run, prompt, files,
                                                   restored=restored)
            if previous_digest is not _UNSPECIFIED and previous_digest != previous:
                raise BrokerError("Report mailbox previous delivery differs from host proof")
            if summary and purpose == "summary":
                raise BrokerError("Report summary budget exhausted")
            authority, binding, bound, body, expected = self._request(
                owned, grant, run, request, slot, purpose, previous, prompt, files, turns)
            existing = rows[slot - 1] if len(rows) >= slot else None
            if existing is not None and (existing.keys() != expected.keys() | {"delivery_sha256"}
                    or any(existing[k] != v for k, v in expected.items())):
                raise BrokerError("Report slot cannot be rebound")
            delivery = existing["delivery_sha256"] if existing is not None else None
            cache = directory / (request + ".json")
            project = self._projector(files, purpose, turns, bound)
            record = self._record(request, binding, bound)
            if existing is not None and record is None:
                raise BrokerError("Report slot lacks its original host receipt")
            if os.path.lexists(cache):
                if existing is None:
                    raise BrokerError("Host report cache has no Kernel send binding")
            elif delivery is not None:
                raise BrokerError("Delivered report has no original cache")
            elif record is not None and record["broker_send_state"] == "SEND_STARTED":
                if not record.get("reconciliation_status"):
                    _settle(record, "FAILED")
                raise BrokerError("Report send cannot be repeated")
            else:
                if record is not None and record.get("reconciliation_status"):
                    raise BrokerError("Report receipt is already closed")
                try:
                    self._authorize_report(authority, grant, "send", deadline, preflight=record is None)
                except Exception:
                    if record is not None:
                        _settle(record, "FAILED", started=False)
                    raise
                record = provider.reserve_broker(self.order.attempt_id, request, binding, bound)

                def authorize_send():
                    try:
                        self._authorize_report(authority, grant, "send", deadline)
                    except Exception:
                        _settle(record, "FAILED", started=False)
                        raise

                if not provider.begin_broker_send(record["receipt_id"], binding, authorize=authorize_send):
                    raise BrokerError("Report send cannot be repeated")
                record = self._record(request, binding, bound)
                if record is None or record["broker_send_state"] != "SEND_STARTED":
                    raise BrokerError("Report send receipt could not be verified")
                self._send_report(body, min(deadline, monotonic() + 25), cache, record, project)
            status, usage, http, clean = self._read_receipt(cache, record, project)
            if delivery is not None and (clean is None or sha256(clean).hexdigest() != delivery):
                raise BrokerError("Report cache disagrees with Kernel delivery")
            _settle(record, status, usage, http)
            if clean is None:
                raise BrokerError("Report response rejected")
            self._authorize_report(authority, grant, "deliver", deadline, sha256(clean).hexdigest())
            return clean

    def complete_report(self, run_id, request_id, prompt_sha256, *, slot, purpose):
        try:
            return self._complete_report(run_id, request_id, prompt_sha256, slot, purpose)
        except Exception:
            raise BrokerError("Host report Broker request failed or needs reconciliation") from None

    def pump_report_once(self, mailbox, *, run_id, prompt_sha256):
        """Move one request from an explicitly bound Host mailbox adapter."""
        try:
            request = mailbox.pull()
            if request is None:
                return False
            if type(request) is not dict or request != make_report_request(
                    run_id, prompt_sha256, slot=request.get("slot"), purpose=request.get("purpose"),
                    previous_delivery_sha256=request.get("previous_delivery_sha256")):
                raise BrokerError("Invalid report mailbox request")
            result = self._complete_report(
                run_id, request["request_id"], prompt_sha256, request["slot"], request["purpose"],
                previous_digest=request["previous_delivery_sha256"])
            mailbox.push(make_report_response(request, result))
            return True
        except BrokerNotReady:
            return False
        except Exception:
            raise BrokerError("Host report mailbox failed or needs reconciliation") from None


class ContainerReportMailbox:
    """Only move report data on a specific, owned generation and Run."""
    def __init__(self, runtime, container_id, run_id, files, *, threads=None):
        from .container_threads import ContainerThreads

        if not isinstance(container_id, str) or _HASH.fullmatch(container_id) is None or not _uuid(run_id):
            raise BrokerError("Invalid container report mailbox identity")
        self.runtime, self.container_id, self.run_id = runtime, container_id, run_id
        self.files = _files(deepcopy(files))
        self.threads = ContainerThreads(runtime) if threads is None else threads

    def pull(self):
        return self.runtime.pull_report_provider_request(self.container_id, self.run_id)

    def push(self, envelope):
        return self.runtime.push_report_provider_response(self.container_id, self.run_id, envelope)

    def observe(self, slot, assistant):
        attempt = self.runtime.profile.attempt_id
        _, call_id, name, args = _tool_message(assistant, self.files)
        if (slot.get("attempt_id") != attempt or slot.get("run_id") != self.run_id
                or slot.get("container_id") != self.container_id
                or slot.get("instance_id") != self.runtime.profile.instance_id):
            raise BrokerError("Report tool evidence is from a different generation")
        receipt = self.runtime.read_report_tool_receipt(self.container_id, self.run_id, call_id)
        expected = {"attempt_id": attempt, "run_id": self.run_id, "request_id": slot["request_id"],
                    "response_sha256": slot["delivery_sha256"], "call_id": call_id, "name": name}
        if (type(receipt) is not dict or set(receipt) != set(expected) | {"result"}
                or any(receipt[k] != v for k, v in expected.items())):
            raise BrokerError("Missing matching native report tool receipt")
        filenames = [args["name"]] if name == "write_approved_file" else args["filepaths"]
        files = {filename: self.read_file(filename, self.files[filename]["max_bytes"]) for filename in filenames}
        observed = [{"call_id": call_id, "name": name, "result": receipt["result"], "files": files}]
        verify_report_tools(assistant, self.files, observed)
        return observed

    def read_file(self, filename, maximum):
        if filename not in self.files or maximum != self.files[filename]["max_bytes"]:
            raise BrokerError("Report file is outside its output policy")
        return self.threads._request(
            "GET", f"/api/threads/{self.runtime.profile.attempt_id}/artifacts{_PREFIX}{filename}?download=true",
            byte_limit=maximum)
