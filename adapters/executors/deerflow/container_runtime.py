"""Run one synthetic DeerFlow Attempt through the fixed local Docker engine."""

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Thread
from time import monotonic, time
from uuid import uuid4

from .container_broker import (
    MailboxError, _REPORT_BINDING, _report_request, _response_body, _tool_observation_path, _uuid,
    _validate_report_tool_receipt, decode_envelope, make_request,
)
from .container_profile import ContainerProfile


_DOCKER = r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"
_HOST = "npipe:////./pipe/dockerDesktopLinuxEngine"
_ENTRY = ("/opt/backend/.venv/bin/python", "-B", "/opt/ceo/scripts/deerflow_container_entry.py")
_MAILBOX_MODES = ("provider-pull", "provider-push", "report-pull", "report-push", "report-tool")
_CHECKPOINT_MODES = ("checkpoint-quiesce", "checkpoint-status", "checkpoint-native-proof", "snapshot-export",
                     "restore-begin", "restore-chunk", "restore-finish", "restore-report", "continuation-permit")
_OWNERSHIP_FORMAT = (
    '{"Id":{{json .Id}},"Image":{{json .Image}},"Name":{{json .Name}},'
    '"Config":{"Image":{{json .Config.Image}},"Labels":{'
    '"ceo-agent.attempt":{{with .Config.Labels}}{{json (index . "ceo-agent.attempt")}}{{else}}null{{end}},'
    '"ceo-agent.instance":{{with .Config.Labels}}{{json (index . "ceo-agent.instance")}}{{else}}null{{end}},'
    '"ceo-agent.profile":{{with .Config.Labels}}{{json (index . "ceo-agent.profile")}}{{else}}null{{end}}}},'
    '"State":{"Status":{{json .State.Status}},"Running":{{json .State.Running}}}}'
)
_FULL_ID = re.compile(r"[a-f0-9]{64}")
_MAX_INPUT = 256 * 1024  # Container entry's JSON input limit.
_TOTAL_INPUT = 8 * 1024 * 1024
_MAX_RESPONSE = 16 * 1024 * 1024
_MAX_OUTPUT = 24 * 1024 * 1024
_TOTAL_OUTPUT = 32 * 1024 * 1024
_CLEANUP_OUTPUT = 64 * 1024
_TOTAL_CLEANUP_OUTPUT = 512 * 1024


class ContainerRuntimeError(RuntimeError):
    """The container action could not be verified or completed."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int | None
    stdout: bytes
    stderr: bytes
    error: str | None = None


def _write_new(path, value):
    record = NamedTemporaryFile(dir=path.parent, prefix=".pending-", mode="w", encoding="utf-8", delete=False)
    staged = Path(record.name)
    try:
        with record:
            json.dump(value, record, separators=(",", ":"), allow_nan=False)
            record.flush()
            os.fsync(record.fileno())
        os.link(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _read_object(path, message):
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        raise ContainerRuntimeError(message) from None
    if not isinstance(value, dict):
        raise ContainerRuntimeError(message)
    return value


@contextmanager
def _quota_lock(path):
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ContainerRuntimeError("Docker output budget ledger is busy") from None
        yield


class DockerCLI:
    """Execute fixed Docker argv, retaining bounded evidence for synthetic inputs."""

    def __init__(self, directory: Path, *, timeout=30,
                 per_call_output_limit=_MAX_OUTPUT, total_output_limit=_TOTAL_OUTPUT):
        if not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise ValueError("Expected a Docker CLI timeout between 0 and 30 seconds")
        if (type(per_call_output_limit) is not int or type(total_output_limit) is not int
                or not 0 < per_call_output_limit <= _MAX_OUTPUT
                or not 0 < total_output_limit <= _TOTAL_OUTPUT):
            raise ValueError("Expected bounded Docker CLI output limits")
        self.directory = Path(directory).resolve() / "docker-cli"
        self.directory.mkdir(exist_ok=True)
        self.timeout = timeout
        self.per_call_output_limit = per_call_output_limit
        self.total_output_limit = total_output_limit
        self.total_input_limit = _TOTAL_INPUT
        budget_file = self.directory / "budget.json"
        budget = {
            "per_call_output_bytes": per_call_output_limit,
            "total_output_bytes": total_output_limit,
            "total_input_bytes": _TOTAL_INPUT,
        }
        message = "Docker budget configuration differs from its initial limits"
        try:
            _write_new(budget_file, budget)
        except FileExistsError:
            if _read_object(budget_file, message) != budget:
                raise ContainerRuntimeError(message) from None
        self._set_env()

    def _set_env(self):
        self._env = {
            "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
            "DOCKER_CONFIG": str(self.directory / ("empty-config-" + uuid4().hex)),
        }

    @classmethod
    def reopen(cls, directory, *, timeout=5):
        """Open the original ledger without creating or resetting any budget file."""
        if type(timeout) not in (float, int) or not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise ContainerRuntimeError("Invalid Docker reopen timeout")
        directory = Path(directory) / "docker-cli"
        message = "Missing or invalid original Docker budget"
        if directory.is_symlink() or not directory.is_dir():
            raise ContainerRuntimeError(message)
        path = directory / "budget.json"
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024:
            raise ContainerRuntimeError(message)
        budget = _read_object(path, message)
        limits = {"per_call_output_bytes": _MAX_OUTPUT, "total_output_bytes": _TOTAL_OUTPUT,
                  "total_input_bytes": _TOTAL_INPUT}
        if set(budget) != set(limits) or any(type(budget[key]) is not int or not 0 < budget[key] <= cap
                                            for key, cap in limits.items()):
            raise ContainerRuntimeError(message)
        instance = cls.__new__(cls)
        instance.directory, instance.timeout = directory.resolve(), timeout
        instance.per_call_output_limit = budget["per_call_output_bytes"]
        instance.total_output_limit = budget["total_output_bytes"]
        instance.total_input_limit = budget["total_input_bytes"]
        instance._set_env()
        return instance

    def _remaining_budget(self, cleanup):
        cap = _TOTAL_CLEANUP_OUTPUT if cleanup else self.total_output_limit
        call_cap = _CLEANUP_OUTPUT if cleanup else self.per_call_output_limit
        stdin_remaining = self.total_input_limit
        kind = "cleanup" if cleanup else "business"
        for suffix in ("usage", "result"):
            for settled in self.directory.glob(f"{kind}-*.{suffix}.json"):
                base = settled.name.removesuffix(f".{suffix}.json")
                if not (self.directory / f"{base}.reserved.json").is_file():
                    raise ContainerRuntimeError("Docker settlement is missing its original reservation")
        for reservation in self.directory.glob(f"{kind}-*.reserved.json"):
            entry = _read_object(reservation, "Invalid Docker output reservation")
            reserved = entry.get("output_bytes")
            charged_input = entry.get("input_bytes")
            if (type(reserved) is not int or not 0 < reserved <= call_cap
                    or type(charged_input) is not int or not 0 <= charged_input <= _MAX_INPUT
                    or (cleanup and charged_input)):
                raise ContainerRuntimeError("Invalid Docker budget reservation")
            stdin_remaining -= charged_input
            base = reservation.name.removesuffix(".reserved.json")
            settled = self.directory / f"{base}.usage.json"
            used = reserved
            if settled.exists():
                # An interrupted settlement retains the full pre-launch reservation.
                try:
                    entry = _read_object(settled, "Invalid Docker output settlement")
                    actual = entry.get("output_bytes")
                    if type(actual) is int and 0 <= actual <= reserved:
                        used = actual
                except ContainerRuntimeError:
                    pass
            cap -= used
        return cap, stdin_remaining

    def require_cleanup_capacity(self):
        # Five cleanup calls plus one independent full-ID absence verification.
        with _quota_lock(self.directory / "cleanup.lock"):
            remaining, _ = self._remaining_budget(True)
            if remaining < 6 * _CLEANUP_OUTPUT:
                raise ContainerRuntimeError("Insufficient original Docker cleanup budget for replacement")

    def _reserve(self, cleanup, input_bytes):
        kind = "cleanup" if cleanup else "business"
        call_cap = _CLEANUP_OUTPUT if cleanup else self.per_call_output_limit
        with _quota_lock(self.directory / f"{kind}.lock"):
            cap, stdin_remaining = self._remaining_budget(cleanup)
            if input_bytes > stdin_remaining:
                raise ContainerRuntimeError("Docker cumulative input limit exhausted")
            limit = min(call_cap, cap)
            if limit <= 0:
                raise ContainerRuntimeError("Docker output limit exhausted")
            base = self.directory / f"{kind}-{uuid4().hex}"
            # Charge stdin at reservation time even if dispatch or acknowledgment fails.
            _write_new(base.with_suffix(".reserved.json"), {"output_bytes": limit, "input_bytes": input_bytes})
        return base, limit

    def run(self, args, *, input_data=None, cleanup=False, deadline=None, validate_output=None, retain_payload=True):
        if input_data is not None and (type(input_data) is not bytes or len(input_data) > _MAX_INPUT):
            raise ContainerRuntimeError("Docker input limit exceeded")
        if cleanup and input_data is not None:
            raise ContainerRuntimeError("Docker cleanup cannot send input")
        if deadline is not None and monotonic() >= deadline:
            raise ContainerRuntimeError("Docker deadline expired")
        argv = [_DOCKER, "--host", _HOST, *args]
        base, limit = self._reserve(cleanup, len(input_data or b""))
        timeout = self.timeout
        if (cleanup and len(args) == 5 and tuple(args[:4]) == ("container", "stop", "--time", "5")
                and isinstance(args[4], str) and _FULL_ID.fullmatch(args[4])):
            # Docker's five-second grace needs time for its final response.
            timeout = max(timeout, 7)
        end = monotonic() + timeout
        if deadline is not None:
            end = min(end, deadline)
        result = self._invoke(argv, input_data, limit, end)
        stdout, stderr = result.stdout, result.stderr
        error = result.error
        if not retain_payload and error is None and result.returncode != 0:
            error = "command failed"
        retain_stdout = validate_output is None
        retain_stderr = validate_output is None
        if validate_output is not None and error is None:
            try:
                safe_stderr = validate_output(result)
                retain_stdout = True
                retain_stderr = not stderr or safe_stderr is True
            except Exception as exc:
                if retain_payload and not isinstance(exc, ContainerRuntimeError):
                    raise
                error = str(exc) if retain_payload else "output validation failed"
        if not retain_payload and error is not None:
            retain_stdout = retain_stderr = False
        _write_new(base.with_suffix(".result.json"), {
            "argv": argv,
            "returncode": result.returncode,
            "error": error,
            "stdin_bytes": len(input_data or b""),
            "stdin_sha256": sha256(input_data).hexdigest() if input_data is not None else None,
            "stdout_bytes": len(stdout),
            "stdout_sha256": sha256(stdout).hexdigest(),
            "stderr_bytes": len(stderr),
            "stderr_sha256": sha256(stderr).hexdigest(),
            **({"stdout_base64": b64encode(stdout).decode("ascii")} if retain_stdout and retain_payload else {}),
            **({"stderr_base64": b64encode(stderr).decode("ascii")} if retain_stderr and retain_payload else {}),
        })
        used = limit if result.error is not None else len(stdout) + len(stderr)
        _write_new(base.with_suffix(".usage.json"), {"output_bytes": used})
        return CommandResult(
            result.returncode, stdout if retain_stdout else b"", stderr if retain_stderr else b"", error,
        )

    def _invoke(self, argv, input_data, limit, end):
        if monotonic() >= end:
            return CommandResult(None, b"", b"", "timeout")
        try:
            process = subprocess.Popen(
                argv, shell=False, env=self._env, bufsize=0,
                stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except OSError:
            return CommandResult(None, b"", b"", "spawn failure")

        stdout, stderr = bytearray(), bytearray()
        guard, overflow, pipe_error = Lock(), Event(), Event()

        def kill():
            try:
                process.kill()
            except ProcessLookupError:
                pass

        def drain(pipe, target):
            try:
                with pipe:
                    while chunk := pipe.read(64 * 1024):
                        with guard:
                            remaining = limit - len(stdout) - len(stderr)
                            target.extend(chunk[:remaining])
                            if len(chunk) <= remaining:
                                continue
                            overflow.set()
                        kill()
                        return
            except OSError:
                pipe_error.set()
                kill()

        def write():
            try:
                with process.stdin as pipe:
                    pending = memoryview(input_data)
                    while pending:
                        written = pipe.write(pending)
                        if not written:
                            raise OSError("Docker stdin write was incomplete")
                        pending = pending[written:]
            except OSError:
                pipe_error.set()
                kill()

        workers = [
            Thread(target=drain, args=(process.stdout, stdout), daemon=True),
            Thread(target=drain, args=(process.stderr, stderr), daemon=True),
        ]
        if input_data is not None:
            workers.append(Thread(target=write, daemon=True))
        for worker in workers:
            worker.start()

        timed_out = False
        try:
            process.wait(timeout=max(0, end - monotonic()))
        except subprocess.TimeoutExpired:
            timed_out = True
        finally:
            if process.returncode is None:
                kill()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
        for worker in workers:
            worker.join(timeout=max(0, end - monotonic()))
        error = None
        if process.returncode is None:
            error = "CLI reap unconfirmed"
        elif any(worker.is_alive() for worker in workers):
            error = "pipe drain unconfirmed"
        elif overflow.is_set():
            error = "output limit"
        elif timed_out:
            error = "timeout"
        elif pipe_error.is_set():
            error = "pipe failure"
        with guard:
            return CommandResult(process.returncode, bytes(stdout), bytes(stderr), error)


class ContainerRuntime:
    """Use a persisted intent to address and verify a single owned container."""

    def __init__(self, profile: ContainerProfile, directory: Path, cli: DockerCLI, *, deadline: float,
                 deadline_utc: float | None = None):
        if not math.isfinite(deadline):
            raise ValueError("Expected an absolute monotonic deadline")
        self.profile = profile
        if Path(directory).is_symlink():
            raise ContainerRuntimeError("Docker generation directory cannot be a link")
        self.directory = Path(directory).resolve()
        if self.directory.name == "replacement":
            if not isinstance(cli, DockerCLI) or cli.directory != self.directory.parent / "docker-cli":
                raise ContainerRuntimeError("Docker ledger must be in the Attempt directory")
            replacement = self._replacement_binding(profile, self.directory)
            deadline = min(deadline, replacement["deadline_monotonic"])
            deadline_utc = (replacement["deadline_utc"] if deadline_utc is None
                            else min(deadline_utc, replacement["deadline_utc"]))
        elif isinstance(cli, DockerCLI) and cli.directory != self.directory / "docker-cli":
            raise ContainerRuntimeError("Docker ledger must be in the Attempt directory")
        self.cli = cli
        if deadline_utc is not None and (type(deadline_utc) not in (int, float) or not math.isfinite(deadline_utc)):
            raise ValueError("Expected a finite authoritative UTC deadline")
        utc, tick = time(), monotonic()
        self.deadline = (deadline if deadline_utc is None else
                         min(deadline, math.nextafter(tick + (deadline_utc - utc), -math.inf)))
        projected = utc + self.deadline - tick
        self._initial_deadline_utc = projected if deadline_utc is None else min(deadline_utc, projected)
        self._intent = self.directory / "creation-intent.json"
        self._id_file = self.directory / "container-id.json"
        self._bootstrap_file = self.directory / "entry-bootstrap.json"
        self._bootstrap_lock = self.directory / "entry-bootstrap.lock"
        self._identity = {
            "version": 1, "image_id": profile.image_id, "attempt_id": profile.attempt_id,
            "instance_id": profile.instance_id,
            "image_env_sha256": sha256(json.dumps(sorted(profile.image_env)).encode()).hexdigest(),
        }

    @staticmethod
    def _profile_digest(profile):
        value = {"image_id": profile.image_id, "create_args": profile.create_args(),
                 "image_env": sorted(profile.image_env)}
        return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False, allow_nan=False).encode()).hexdigest()

    @staticmethod
    def _source_records(directory):
        from .container_watchdog import validate_spec

        message = "Invalid original Docker generation binding"
        paths = [directory / name for name in ("watchdog-spec.json", "creation-intent.json", "container-id.json")]
        if any(path.is_symlink() or not path.is_file() or path.stat().st_size > 16384 for path in paths):
            raise ContainerRuntimeError(message)
        spec, intent, identity = (_read_object(path, message) for path in paths)
        try:
            profile = validate_spec(spec)
        except (TypeError, ValueError):
            raise ContainerRuntimeError(message) from None
        expected = {"version": 1, "image_id": profile.image_id, "attempt_id": profile.attempt_id,
                    "instance_id": profile.instance_id,
                    "image_env_sha256": sha256(json.dumps(sorted(profile.image_env)).encode()).hexdigest()}
        deadline = intent.get("deadline_utc")
        if (intent != {**expected, "deadline_utc": deadline}
                or type(deadline) not in (float, int) or not math.isfinite(deadline)
                or spec["deadline_utc"] > deadline or identity != {"id": spec["container_id"]}):
            raise ContainerRuntimeError(message)
        return profile, spec, intent

    @classmethod
    def _replacement_binding(cls, profile, directory):
        message = "Invalid Docker replacement binding"
        if directory.name != "replacement" or directory.is_symlink() or directory.parent.is_symlink():
            raise ContainerRuntimeError(message)
        record = _read_object(directory / "replacement-binding.json", message)
        source, spec, intent = cls._source_records(directory.parent)
        checkpoint = record.get("checkpoint")
        expected = {"source_intent_sha256", "source_watchdog_sha256", "source_container_id",
                    "target_profile_sha256", "checkpoint", "deadline_utc", "deadline_monotonic"}
        if (set(record) != expected or profile.attempt_id != source.attempt_id
                or profile.instance_id == source.instance_id or profile.template_sha256() != source.template_sha256()
                or record["source_intent_sha256"] != sha256((directory.parent / "creation-intent.json").read_bytes()).hexdigest()
                or record["source_watchdog_sha256"] != sha256((directory.parent / "watchdog-spec.json").read_bytes()).hexdigest()
                or record["source_container_id"] != spec["container_id"]
                or record["target_profile_sha256"] != cls._profile_digest(profile)
                or any(type(record[key]) not in (float, int) or not math.isfinite(record[key])
                       or record[key] > spec[key] for key in ("deadline_utc", "deadline_monotonic"))):
            raise ContainerRuntimeError(message)
        cls._validate_sealed(source, spec["container_id"], profile, checkpoint)
        return record

    @classmethod
    def _validate_sealed(cls, source, source_id, target, checkpoint):
        from .container_checkpoint import CheckpointIdentity

        message = "Invalid sealed Docker replacement target"
        if (not isinstance(checkpoint, dict) or checkpoint.get("state") != "SEALED"
                or checkpoint.get("source") != {"instance_id": source.instance_id, "container_id": source_id,
                                                "profile_sha256": cls._profile_digest(source)}
                or checkpoint.get("target_instance_id") != target.instance_id
                or checkpoint.get("target_profile_sha256") != cls._profile_digest(target)
                or checkpoint.get("gateway_shutdown") is not True
                or not isinstance(checkpoint.get("snapshot_sha256"), str)
                or _FULL_ID.fullmatch(checkpoint["snapshot_sha256"]) is None
                or type(checkpoint.get("snapshot_bytes")) is not int or not 0 < checkpoint["snapshot_bytes"] <= 4 * 1024 * 1024):
            raise ContainerRuntimeError(message)
        try:
            CheckpointIdentity(source.attempt_id, *(checkpoint[key] for key in (
                "parent_run_id", "checkpoint_id", "interrupt_id", "journal_high_water")))
        except (KeyError, TypeError, ValueError):
            raise ContainerRuntimeError(message) from None

    @classmethod
    def reopen(cls, profile, directory, *, deadline, deadline_utc=None):
        directory = Path(directory)
        if directory.is_symlink():
            raise ContainerRuntimeError("Docker generation directory cannot be a link")
        directory = directory.resolve()
        if directory.name == "replacement":
            record = cls._replacement_binding(profile, directory)
            root = directory.parent
        else:
            original, record, _ = cls._source_records(directory)
            if original != profile:
                raise ContainerRuntimeError("Docker reopen profile differs from original")
            root = directory
        deadline = min(deadline, record["deadline_monotonic"])
        deadline_utc = record["deadline_utc"] if deadline_utc is None else min(deadline_utc, record["deadline_utc"])
        runtime = cls(profile, directory, DockerCLI.reopen(root), deadline=deadline, deadline_utc=deadline_utc)
        runtime._require_intent(cleanup=True)
        return runtime

    def for_replacement(self, target_profile, sealed_checkpoint):
        """One fixed child generation shares the original ledger and absolute caps."""
        if (self.directory.name == "replacement" or self.cli.directory != self.directory / "docker-cli"
                or target_profile.attempt_id != self.profile.attempt_id
                or target_profile.instance_id == self.profile.instance_id
                or target_profile.template_sha256() != self.profile.template_sha256()):
            raise ContainerRuntimeError("Invalid Docker replacement profile or generation")
        source, spec, intent = self._source_records(self.directory)
        if source != self.profile:
            raise ContainerRuntimeError("Docker replacement source profile differs")
        self._validate_sealed(source, spec["container_id"], target_profile, sealed_checkpoint)
        bootstrap = self._installed_bootstrap()
        model = "report-broker" if sealed_checkpoint.get("report_source") else "checkpoint-sales-fixture"
        if (bootstrap is None or bootstrap["mode"] != model
                or (model == "report-broker" and not _FULL_ID.fullmatch(
                    sealed_checkpoint.get("report_source_seal_sha256") or ""))):
            raise ContainerRuntimeError("Docker replacement requires its matching sealed checkpoint mode")
        cli = DockerCLI.reopen(self.directory)
        cli.require_cleanup_capacity()
        if min(self.deadline, spec["deadline_monotonic"]) - monotonic() <= 40:
            raise ContainerRuntimeError("Insufficient original deadline for replacement watchdog and cleanup")
        directory = self.directory / "replacement"
        with _quota_lock(self.directory / "replacement.lock"):
            if directory.exists():
                record = self._replacement_binding(target_profile, directory)
                if record["checkpoint"] != sealed_checkpoint:
                    raise ContainerRuntimeError("A different Docker replacement already exists")
            else:
                # Full ID absence must be observed independently of a cleanup receipt.
                if self._ownership(spec["container_id"], spec["container_id"], cleanup=True) is not None:
                    raise ContainerRuntimeError("Source container must be absent before replacement")
                record = {"source_intent_sha256": sha256(self._intent.read_bytes()).hexdigest(),
                          "source_watchdog_sha256": sha256((self.directory / "watchdog-spec.json").read_bytes()).hexdigest(),
                          "source_container_id": spec["container_id"],
                          "target_profile_sha256": self._profile_digest(target_profile), "checkpoint": sealed_checkpoint,
                          "deadline_utc": min(intent["deadline_utc"], spec["deadline_utc"], self._initial_deadline_utc),
                          "deadline_monotonic": min(self.deadline, spec["deadline_monotonic"])}
                directory.mkdir()
                _write_new(directory / "replacement-binding.json", record)
        return ContainerRuntime(target_profile, directory, cli, deadline=min(self.deadline, record["deadline_monotonic"]),
                                deadline_utc=record["deadline_utc"])

    def _require_intent(self, *, cleanup=False):
        message = "Missing or invalid Docker creation intent"
        record = _read_object(self._intent, message)
        deadline = record.pop("deadline_utc", None)
        if (record != self._identity or type(deadline) not in (int, float)
                or not math.isfinite(deadline)):
            raise ContainerRuntimeError(message)
        self.deadline = min(self.deadline, math.nextafter(monotonic() + (deadline - time()), -math.inf))
        if (self.directory / "watchdog-spec.json").exists():
            original, spec, _ = self._source_records(self.directory)
            if original != self.profile:
                raise ContainerRuntimeError("Docker watchdog profile differs from original")
            self.deadline = min(self.deadline, spec["deadline_monotonic"],
                                math.nextafter(monotonic() + spec["deadline_utc"] - time(), -math.inf))
        if not cleanup:
            self._check_deadline()

    def _check_deadline(self):
        if monotonic() >= self.deadline:
            raise ContainerRuntimeError("Docker deadline expired")

    def _run(self, args, *, cleanup=False, input_data=None, validate_output=None, retain_payload=True):
        if not cleanup:
            self._check_deadline()
        return self.cli.run(
            args, cleanup=cleanup, input_data=input_data,
            deadline=None if cleanup else self.deadline, validate_output=validate_output,
            **({} if retain_payload else {"retain_payload": False}),
        )

    @staticmethod
    def _checked(result, operation):
        if result.error is not None or result.returncode != 0:
            detail = f" ({result.error})" if result.error else ""
            raise ContainerRuntimeError(f"Docker {operation} failed{detail}")
        return result.stdout

    def _known_id(self):
        try:
            with self._id_file.open("rb") as record:
                data = record.read(1024)
        except FileNotFoundError:
            return None
        document = self._document(data, "Invalid persisted Docker container identity")
        value = document.get("id")
        if not isinstance(value, str) or _FULL_ID.fullmatch(value) is None:
            raise ContainerRuntimeError("Invalid persisted Docker container identity")
        return value

    def _remember(self, container_id):
        try:
            _write_new(self._id_file, {"id": container_id})
        except FileExistsError:
            if self._known_id() != container_id:
                raise ContainerRuntimeError("Unexpected persisted Docker container identity") from None

    @staticmethod
    def _document(data, message):
        try:
            document = json.loads(data)
        except (ValueError, RecursionError):
            raise ContainerRuntimeError(message) from None
        if not isinstance(document, dict):
            raise ContainerRuntimeError(message)
        return document

    def _verify_identity(self, document, expected):
        container_id = document.get("Id")
        config = document.get("Config")
        if (not isinstance(container_id, str) or _FULL_ID.fullmatch(container_id) is None
                or (expected is not None and container_id != expected)
                or document.get("Image") != self.profile.image_id
                or document.get("Name") != "/" + self.profile.name
                or not isinstance(config, dict) or config.get("Image") != self.profile.image_id
                or config.get("Labels") != self.profile.labels):
            raise ContainerRuntimeError("Unexpected Docker container identity")
        return container_id

    def _ownership(self, selector, expected, *, cleanup=False):
        owned, absent = None, False

        def validate_output(result):
            nonlocal owned, absent
            if (result.returncode == 1 and not result.stdout.strip()
                    and result.stderr.strip() in (
                        f"Error: No such container: {selector}".encode(),
                        f"Error: No such object: {selector}".encode(),
                        f"Error response from daemon: No such container: {selector}".encode(),
                    )):
                absent = True
                return True  # This exact diagnostic proves absence of the inspected selector.
            data = self._checked(result, "ownership inspect")
            document = self._document(data, "Invalid Docker ownership inspection")
            container_id = self._verify_identity(document, expected)
            state = document.get("State")
            if not isinstance(state, dict) or type(state.get("Running")) is not bool:
                raise ContainerRuntimeError("Invalid Docker state in ownership inspection")
            owned = container_id, state["Running"]

        result = self._run(
            ("container", "inspect", selector, "--format", _OWNERSHIP_FORMAT),
            cleanup=cleanup, validate_output=validate_output,
        )
        if absent:
            return None
        self._checked(result, "ownership inspect")
        if owned is None:
            raise ContainerRuntimeError("Missing Docker ownership validation")
        return owned

    def _inspect(self, container_id):
        document = None

        def validate_output(result):
            nonlocal document
            data = self._checked(result, "profile inspect")
            document = self._document(data, "Invalid Docker profile inspection")
            self._verify_identity(document, container_id)
            try:
                self.profile.validate_inspect(document)
            except ValueError:
                raise ContainerRuntimeError("Docker profile verification failed") from None

        result = self._run(
            ("container", "inspect", container_id, "--format", "{{json .}}"),
            validate_output=validate_output,
        )
        self._checked(result, "profile inspect")
        if document is None:
            raise ContainerRuntimeError("Missing Docker profile validation")
        return document

    def _container(self, expected=None):
        expected = expected or self._known_id()
        owned = self._ownership(expected or self.profile.name, expected)
        if owned is None:
            raise ContainerRuntimeError("Docker creation outcome is unresolved")
        container_id, _ = owned
        self._remember(container_id)
        return container_id, self._inspect(container_id)

    def create(self):
        self._check_deadline()
        if self.directory.name == "replacement":
            self.cli.require_cleanup_capacity()
            if self.deadline - monotonic() <= 40:
                raise ContainerRuntimeError("Insufficient original deadline for replacement watchdog and cleanup")
        expected = None
        try:
            _write_new(self._intent, {**self._identity, "deadline_utc": self._initial_deadline_utc})
        except FileExistsError:
            self._require_intent()
        else:
            result = self._run(("create", *self.profile.create_args()))
            container_id = result.stdout.strip().decode("ascii", errors="replace")
            if result.returncode == 0 and result.error is None and _FULL_ID.fullmatch(container_id):
                expected = container_id
        container_id, _ = self._container(expected)
        return container_id

    def start(self):
        self._require_intent()
        container_id, document = self._container()
        if document["State"]["Status"] == "created":
            self._checked(self._run(("container", "start", container_id)), "start")
            document = self._inspect(container_id)
        if document["State"]["Status"] != "running":
            raise ContainerRuntimeError("Owned Docker container is not running")
        return container_id

    def _exec(self, mode, payload=None, *, expected_container_id=None, retain_payload=True, validate_output=None):
        if mode not in ("install", "request", "stop", *_MAILBOX_MODES, *_CHECKPOINT_MODES) or (
            mode in (*_MAILBOX_MODES, *_CHECKPOINT_MODES)
            and (expected_container_id is None or retain_payload or validate_output is None)
        ):
            raise ContainerRuntimeError("Invalid Docker entry operation")
        self._require_intent()
        if mode in _CHECKPOINT_MODES:
            bootstrap = self._installed_bootstrap()
            if mode.startswith("restore-"):
                if bootstrap is not None:
                    raise ContainerRuntimeError("Docker restore requires an uninstalled Gateway")
            elif bootstrap is None or bootstrap["mode"] not in ("checkpoint-sales-fixture", "report-broker"):
                raise ContainerRuntimeError("Docker checkpoint operation requires its dedicated mode")
        data = None
        if payload is not None:
            try:
                data = json.dumps(
                    payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
                ).encode("utf-8")
            except (TypeError, ValueError, RecursionError):
                raise ContainerRuntimeError("Invalid Docker exec input") from None
            if len(data) > _MAX_INPUT:
                raise ContainerRuntimeError("Docker input limit exceeded")
        container_id, document = self._container()
        if expected_container_id is not None and container_id != expected_container_id:
            raise ContainerRuntimeError("Unexpected Docker mailbox container identity")
        if document["State"]["Status"] != "running":
            raise ContainerRuntimeError("Owned Docker container is not running")
        if mode == "install":
            from scripts.deerflow_container_entry import _binding

            try:
                binding = _binding(json.loads(data))
            except (TypeError, ValueError, RecursionError):
                raise ContainerRuntimeError("Invalid Docker bootstrap binding") from None
            self._check_bootstrap_identity(binding, container_id)
            try:
                _write_new(self._bootstrap_file, binding)
            except FileExistsError:
                if self._installed_bootstrap() != binding:
                    raise ContainerRuntimeError("Docker bootstrap already has a different binding") from None
            except OSError:
                raise ContainerRuntimeError("Could not persist Docker bootstrap binding") from None
        args = ("exec", "-i") if data is not None else ("exec",)
        return self._checked(self._run((*args, container_id, *_ENTRY, mode), input_data=data,
                                       validate_output=validate_output, retain_payload=retain_payload), mode)

    def _check_bootstrap_identity(self, binding, container_id):
        if (binding["attempt_id"] != self.profile.attempt_id or binding["instance_id"] != self.profile.instance_id
                or binding["container_id"] != container_id):
            raise ContainerRuntimeError("Unexpected Docker bootstrap identity")

    def _installed_bootstrap(self):
        from scripts.deerflow_container_entry import _binding, _read_json

        try:
            with self._bootstrap_file.open("rb") as source:
                binding = _binding(_read_json(source))
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError, RecursionError):
            raise ContainerRuntimeError("Invalid persisted Docker bootstrap binding") from None
        self._check_bootstrap_identity(binding, self._known_id())
        return binding

    def install(self, bootstrap: dict):
        if not isinstance(bootstrap, dict):
            raise ContainerRuntimeError("Expected a Docker bootstrap object")
        with _quota_lock(self._bootstrap_lock):
            self._exec("install", bootstrap)

    def request(self, method: str, path: str, headers: dict, body):
        binding = self._installed_bootstrap()
        # If the mode is unknown, prevent installation from racing a request that retains evidence.
        with (_quota_lock(self._bootstrap_lock) if binding is None else nullcontext()):
            if binding is None:
                binding = self._installed_bootstrap()
            data = self._exec("request", {"method": method, "path": path, "headers": headers, "body": body},
                              retain_payload=binding is None or binding["mode"] == "regional-sales-fixture")
        message = "Invalid Docker request response"
        document = self._document(data, message)
        status, headers, body = document.get("status"), document.get("headers"), document.get("body_base64")
        if (set(document) != {"status", "headers", "body_base64"}
                or type(status) is not int or not 100 <= status <= 599
                or not isinstance(headers, dict)
                or any(not isinstance(value, str) for value in headers.values())
                or not isinstance(body, str) or len(body) > 4 * ((_MAX_RESPONSE + 2) // 3)):
            raise ContainerRuntimeError(message)
        try:
            if len(b64decode(body, validate=True)) > _MAX_RESPONSE:
                raise ContainerRuntimeError(message)
        except (Base64Error, ValueError):
            raise ContainerRuntimeError(message) from None
        return document

    def _mailbox_prompt(self, expected_container_id, *, mode="text-broker"):
        binding = self._installed_bootstrap()
        if binding is None or binding["mode"] != mode or binding["container_id"] != expected_container_id:
            raise ContainerRuntimeError("Unexpected Docker mailbox container identity or mode")
        return binding["prompt_sha256"]

    @staticmethod
    def _mailbox_document(result):
        if result.returncode != 0 or result.error is not None or result.stderr:
            raise ContainerRuntimeError("Invalid Docker mailbox result")
        try:
            return decode_envelope(result.stdout)
        except MailboxError:
            raise ContainerRuntimeError("Invalid Docker mailbox result") from None

    def pull_provider_request(self, expected_container_id: str) -> dict | None:
        prompt_sha256 = self._mailbox_prompt(expected_container_id)
        document = None

        def validate_output(result):
            nonlocal document
            value = self._mailbox_document(result)
            if set(value) != {"request"}:
                raise ContainerRuntimeError("Invalid Docker mailbox request receipt")
            request = value["request"]
            if request is not None:
                try:
                    if not isinstance(request, dict) or request != make_request(request.get("run_id"), prompt_sha256):
                        raise MailboxError("Unexpected request binding")
                except MailboxError:
                    raise ContainerRuntimeError("Invalid Docker mailbox request binding") from None
            document = value

        self._exec("provider-pull", expected_container_id=expected_container_id,
                   validate_output=validate_output, retain_payload=False)
        if document is None:
            raise ContainerRuntimeError("Missing Docker mailbox request validation")
        return document["request"]

    def push_provider_response(self, expected_container_id: str, response_envelope: dict) -> None:
        prompt_sha256 = self._mailbox_prompt(expected_container_id)
        if not isinstance(response_envelope, dict):
            raise ContainerRuntimeError("Invalid Docker mailbox response binding")
        try:
            request = make_request(response_envelope.get("run_id"), prompt_sha256)
            _response_body(response_envelope, request)
        except MailboxError:
            raise ContainerRuntimeError("Invalid Docker mailbox response binding") from None
        accepted = False

        def validate_output(result):
            nonlocal accepted
            if self._mailbox_document(result) != {"accepted": request["request_id"]}:
                raise ContainerRuntimeError("Invalid Docker mailbox response receipt")
            accepted = True

        self._exec("provider-push", response_envelope, expected_container_id=expected_container_id,
                   validate_output=validate_output, retain_payload=False)
        if not accepted:
            raise ContainerRuntimeError("Missing Docker mailbox response validation")

    def pull_report_provider_request(self, expected_container_id, run_id):
        prompt = self._mailbox_prompt(expected_container_id, mode="report-broker")
        if not _uuid(run_id):
            raise ContainerRuntimeError("Invalid report Run identity")
        document = None

        def verify(result):
            nonlocal document
            value = self._mailbox_document(result)
            if set(value) != {"request"}:
                raise ContainerRuntimeError("Invalid report mailbox receipt")
            if value["request"] is not None:
                try:
                    _report_request(value["request"], run_id, prompt)
                except MailboxError:
                    raise ContainerRuntimeError("Unexpected report mailbox request binding") from None
            document = value

        self._exec("report-pull", {"run_id": run_id}, expected_container_id=expected_container_id,
                   validate_output=verify, retain_payload=False)
        if document is None:
            raise ContainerRuntimeError("Missing report mailbox validation")
        return document["request"]

    def push_report_provider_response(self, expected_container_id, run_id, envelope):
        prompt = self._mailbox_prompt(expected_container_id, mode="report-broker")
        try:
            if type(envelope) is not dict:
                raise MailboxError("Invalid report mailbox response")
            request = _report_request({key: envelope.get(key) for key in _REPORT_BINDING}, run_id, prompt)
            if _response_body(envelope, request, fields=_REPORT_BINDING) is None:
                raise MailboxError("Missing report body")
        except MailboxError:
            raise ContainerRuntimeError("Unexpected report mailbox response binding") from None
        accepted = False

        def verify(result):
            nonlocal accepted
            if self._mailbox_document(result) != {"accepted": request["request_id"]}:
                raise ContainerRuntimeError("Unexpected report mailbox response receipt")
            accepted = True

        self._exec("report-push", envelope, expected_container_id=expected_container_id,
                   validate_output=verify, retain_payload=False)
        if not accepted:
            raise ContainerRuntimeError("Missing report mailbox receipt validation")

    def read_report_tool_receipt(self, expected_container_id, run_id, call_id):
        self._mailbox_prompt(expected_container_id, mode="report-broker")
        _tool_observation_path(self.directory, run_id, call_id)
        document = None

        def verify(result):
            nonlocal document
            value = self._mailbox_document(result)
            if set(value) != {"receipt"}:
                raise ContainerRuntimeError("Invalid report tool response")
            if value["receipt"] is not None:
                try:
                    _validate_report_tool_receipt(value["receipt"], self.profile.attempt_id, run_id, call_id)
                except MailboxError:
                    raise ContainerRuntimeError("Invalid report tool receipt binding") from None
            document = value

        self._exec("report-tool", {"run_id": run_id, "call_id": call_id}, expected_container_id=expected_container_id,
                   validate_output=verify, retain_payload=False)
        if document is None:
            raise ContainerRuntimeError("Missing report tool acknowledgment")
        return document["receipt"]

    def stop(self):
        self._exec("stop")

    def cleanup(self):
        self._require_intent(cleanup=True)
        expected = self._known_id()
        owned = self._ownership(expected or self.profile.name, expected, cleanup=True)
        if owned is None:
            if expected is None:
                raise ContainerRuntimeError("UNRESOLVED Docker creation outcome")
            return
        container_id, running = owned
        if expected is None:
            self._remember(container_id)
        if running:
            self._run(("container", "stop", "--time", "5", container_id), cleanup=True)
            owned = self._ownership(container_id, container_id, cleanup=True)
            if owned is None:
                return
            if owned[1]:
                raise ContainerRuntimeError("Owned Docker container remains running after stop")
        result = self._run(("container", "rm", container_id), cleanup=True)
        if self._ownership(container_id, container_id, cleanup=True) is not None:
            self._checked(result, "remove")
            raise ContainerRuntimeError("Docker removal is unconfirmed")
