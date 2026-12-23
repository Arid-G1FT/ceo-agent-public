"""Internal DSH SDK transport. Never exposes a listener or resolves executables from an RPC.

A dedicated service-started process owns exactly one new seat. The anonymous
stdio is evidence of transport, NOT of OS isolation, work-order authority,
account ownership or the independent validity of a model's answer.
"""
import asyncio
from dataclasses import dataclass
import json
import hashlib
import re
from pathlib import Path
from uuid import uuid4


class DshUnavailable(RuntimeError):
    """Invalid, unavailable, or disputed transport. Do not automatically replay a turn."""
    def __init__(self, message, *, code="EVIDENCE_REJECTED"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SdkInstall:
    # Installed service configuration, not from work orders, HTTP or model output.
    program: Path
    entrypoint: Path
    version: str

    def command(self):
        for file in (self.program, self.entrypoint):
            if not file.is_absolute() or not file.is_file():
                raise DshUnavailable("installed DSH runtime required")
        return [str(self.program), str(self.entrypoint), "--profile", "sdk"]


@dataclass(frozen=True)
class WindowsMinimalProbe:
    """Operator-supplied pins for a disposable, no-tool DSH Alpha probe.

    Digests catch drift, not hostile same-user writes or race-free OS isolation.
    Never use this object as an admission verifier.
    """
    program: Path
    program_sha: str
    archive_sha: str
    overlay: Path
    overlay_sha: str
    home: Path
    version: str = "0.0.1"

    def command(self):
        archive = self.program.parent / "resources" / "app.asar"
        for path, digest in ((self.program, self.program_sha), (archive, self.archive_sha),
                             (self.overlay, self.overlay_sha)):
            if not path.is_absolute() or path.is_symlink() or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise DshUnavailable("invalid SDK install pin")
            with path.open("rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                    raise DshUnavailable("installed SDK files changed")
        entry = archive / "dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
        return [str(self.program), "--expose-internals", str(entry), "--profile", "sdk-minimal",
                "--patch", str(self.overlay)]


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate RPC field")
        result[key] = value
    return result


class PrivateDshPipe:
    """One recipient per process. All protocol errors permanently fence this pipe."""
    def __init__(self, proc, install, directory):
        self._proc, self._install, self._directory = proc, install, str(directory)
        self._seq = 0
        self._used = False
        self._dead = False
        self._call_lock = asyncio.Lock()
        self.session_id = str(uuid4())  # Requested ID alone never counts as host proof.

    @classmethod
    async def start(cls, install, *, directory, env):
        if not Path(directory).is_absolute() or not Path(directory).is_dir():
            raise DshUnavailable("private seat directory required")
        if isinstance(install, WindowsMinimalProbe):
            if not install.home.is_absolute() or not install.home.is_dir() or any(install.home.iterdir()):
                raise DshUnavailable("require a new isolated DSH home")
            # Retain only baseline operating-system variables; the installed host's credential
            # plugin, not this module or the model, resolves the authorized route.
            allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "PROGRAMFILES",
                       "PROGRAMDATA", "LOCALAPPDATA", "APPDATA", "PATH", "TEMP", "TMP"}
            env = {k: v for k, v in env.items() if k.upper() in allowed}
            env.update(ELECTRON_RUN_AS_NODE="1", DSH_HOME=str(install.home),
                       DSH_PRIMARY_RUNTIME="", DSH_PERMISSION_MODE="read-only",
                       DSH_MAX_TOKENS_AS_SUCCESS="false")
        proc = await asyncio.create_subprocess_exec(
            *install.command(), cwd=directory, env=env, close_fds=True,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=2 << 20)
        return cls(proc, install, directory)

    def live(self):
        return not self._dead and self._proc.returncode is None

    async def close(self):
        self._dead = True
        # No management method is sent after a disputed frame, no later turn is reused.
        if self._proc.returncode is None:
            try:
                self._proc.terminate()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(self._proc.wait(), timeout=3)
        except TimeoutError:
            try:
                self._proc.kill()
            except ProcessLookupError:
                pass
            await self._proc.wait()

    async def _request(self, method, params, *, notify, deadline):
        async with self._call_lock:
            if not self.live():
                raise DshUnavailable("private DSH transport unavailable", code="PIPE_CLOSED")
            self._seq += 1
            ident = self._seq
            try:
                async with asyncio.timeout_at(deadline):
                    self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method,
                                                       "params": params}, allow_nan=False).encode() + b"\n")
                    await self._proc.stdin.drain()
                    for _ in range(8192):
                        try:
                            line = await self._proc.stdout.readline()
                        except (ValueError, asyncio.LimitOverrunError):
                            raise DshUnavailable("native SDK frame exceeded stream limit", code="FRAME_LIMIT") from None
                        if not line:
                            raise DshUnavailable("native SDK stdout ended", code="STDOUT_EOF")
                        try:
                            frame = json.loads(line.decode("utf-8"), object_pairs_hook=_pairs)
                        except (ValueError, RecursionError):
                            raise DshUnavailable("invalid SDK frame encoding", code="FRAME_DECODING") from None
                        if not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0":
                            raise DshUnavailable("invalid native SDK envelope")
                        if "method" in frame:
                            if "id" in frame:
                                # This seat has no authority to approve tools. Do not forward
                                # approval prompts (or their payload) to a model or another seat.
                                raise DshUnavailable("unexpected native SDK request")
                            notify(frame["method"], frame.get("params", {}))
                            continue
                        if type(frame.get("id")) is not int or frame["id"] != ident:
                            raise DshUnavailable("invalid SDK response correlation", code="RESPONSE_CORRELATION")
                        if isinstance(frame.get("error"), dict) and "result" not in frame:
                            raise DshUnavailable("SDK reported RPC error", code="SDK_RPC_ERROR")
                        if "error" in frame or "result" not in frame:
                            raise DshUnavailable("invalid SDK response envelope", code="FRAME_SCHEMA")
                        return frame["result"]
                    raise DshUnavailable("excessive native SDK notifications", code="NOTIFICATION_LIMIT")
            except BaseException as exc:
                exited_before_close = self._proc.returncode is not None
                await self.close()
                if isinstance(exc, DshUnavailable):
                    exc.exited_before_local_close = exited_before_close
                    raise
                if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                    raise
                code = ("LOCAL_DEADLINE" if isinstance(exc, TimeoutError) else
                        "PIPE_IO" if isinstance(exc, OSError) else
                        "FRAME_SCHEMA" if isinstance(exc, (KeyError, TypeError, AttributeError)) else "UNKNOWN")
                failure = DshUnavailable("private DSH exchange interrupted; outcome unknown", code=code)
                failure.exited_before_local_close = exited_before_close
                raise failure from None

    async def probe(self, *, provider, model, reasoning_effort, timeout=60):
        """One isolated, content-free native call. Returns metadata only, no business mutation.

        This call spends one host model request; do not call to discover a version.
        Model text is not identity, permission evidence or usage. The process is
        disposed even on success; production resumption is deliberately not exposed.
        """
        if self._used:
            raise DshUnavailable("native probe is single-use")
        self._used = True
        sid = self.session_id
        state = _ProbeEvents(sid, provider, model, reasoning_effort)
        end = asyncio.get_running_loop().time() + timeout

        async def rpc(method, params):
            return await self._request(method, params, notify=state.observe, deadline=end)

        try:
            result = await rpc("initialize", dict(cwd=self._directory, provider=provider,
                                                  model=model, reasoningEffort=reasoning_effort, approvalRequests=True))
            server = result["serverInfo"]
            if (server["name"] != "deepseek-harness-sdk-runtime" or server["version"] != self._install.version):
                raise DshUnavailable("unexpected native runtime")
            await rpc("session/working-directory/get", {"sessionId": sid})
            if not isinstance(self._install, WindowsMinimalProbe):
                mode = await rpc("session/query", {"sessionId": sid, "contentBlocks": [
                    {"type": "text", "text": "/permission read-only"}]})
                if mode.get("kind") != "command" or state.permissions != {
                        "permission/preset": "read-only", "sandbox/mode": "read-only", "approval/policy": "ask"}:
                    raise DshUnavailable("native read-only preset not observed")
            state.armed = True
            prompt = await rpc("session/prompt", {"sessionId": sid, "contentBlocks": [
                {"type": "text", "text": "Reply with the word ready. No tools, files, links, or actions."}]})
            mid = prompt.get("messageId")
            if not isinstance(mid, str) or not mid or len(mid) > 160:
                raise DshUnavailable("missing native prompt receipt")
            await rpc("session/wait", {"sessionId": sid})
            receipt = state.receipt(server["version"], mid)
            if isinstance(self._install, WindowsMinimalProbe):
                if not state.header_seen or state.nonempty_tool_table:
                    raise DshUnavailable("no native evidence of a tool-free outbound request")
                receipt.update(profile="sdk-minimal", tools_on_model_request=[], reasoning_effort=reasoning_effort,
                               overlay_sha256=self._install.overlay_sha)
            return receipt
        except (KeyError, TypeError, AttributeError):
            raise DshUnavailable("invalid native receipt shape") from None
        finally:
            await self.close()


class _ProbeEvents:
    def __init__(self, sid, provider, model, effort):
        self.sid, self.provider, self.model, self.effort = sid, provider, model, effort
        self.armed = False
        self.permissions = {}
        self.statuses = []
        self.route = False
        self.last_seq = None
        self.user_message_id = self.start_turn = self.end_turn = None
        self.messages = []
        self.header_seen = self.nonempty_tool_table = False


    def observe(self, method, params):
        # Events are runtime-wide, and a process must only hold a single seat.
        # Discard nothing from peer sessions silently: fence this batch.
        if (not isinstance(params, dict) or params.get("sessionId") != self.sid
                or method not in {"session.event", "session.status"}):
            raise DshUnavailable("unexpected native peer or management notification")
        if method == "session.status":
            if self.armed:
                self.statuses.append(params["status"])
            return
        event = params["event"]
        seq, kind, data = event["seq"], event["type"], event["data"]
        # The SDK's Session log assigns consecutive offsets, while separate
        # session.status notifications do not consume any. Missing even an
        # unknown frame could hide provider usage or a control change.
        if (type(seq) is not int or (self.last_seq is not None and seq != self.last_seq + 1)
                or not isinstance(data, dict)):
            raise DshUnavailable("ambiguous native event order")
        self.last_seq = seq
        permission = {"permission/preset": "preset", "sandbox/mode": "mode", "approval/policy": "policy"}
        if kind in permission:
            value = data[permission[kind]]
            if self.armed and value != self.permissions.get(kind):
                raise DshUnavailable("native preset changed during probe")
            self.permissions[kind] = value
        if not self.armed:
            return
        if kind == "request/context":
            if data.get("provider") != self.provider or data.get("model") != self.model:
                raise DshUnavailable("actual host model or provider differs")
            self.route = True
        elif kind == "request/header":
            header = data.get("header")
            if not isinstance(header, dict) or not isinstance(header.get("config"), dict):
                raise DshUnavailable("invalid native request header")
            actual = header["config"]
            if (actual.get("provider") != self.provider or actual.get("model") != self.model
                    or actual.get("reasoningEffort") != self.effort):
                raise DshUnavailable("actual host request route or reasoning effort differs")
            self.header_seen = True
            if header.get("tools", []) != []:
                self.nonempty_tool_table = True
        elif kind in {"tool/call", "tool/result"}:
            raise DshUnavailable("unexpected tool use in a tool-free probe")
        elif kind == "user/message":
            source = data.get("source")
            if data.get("role") != "user" or not isinstance(source, dict):
                raise DshUnavailable("unknown native user message source")
            # DSH emits its own scoped workspace-context snapshot as role=user.
            # It is NEVER owner input. Do not retain or forward its contents.
            if (source.get("kind") == "runtime-context" and source.get("form") == "snapshot"
                    and isinstance(source.get("sections"), list) and source["sections"]
                    and all(isinstance(x, dict) and x.get("name") == "working-directory:current"
                            for x in source["sections"])):
                return
            if source != {"kind": "user"} or self.user_message_id is not None or not isinstance(data.get("id"), str):
                raise DshUnavailable("ambiguous native user message")
            self.user_message_id = data["id"]
        elif kind == "turn/start":
            if self.start_turn is not None or type(data.get("turn")) is not int or data["turn"] < 0:
                raise DshUnavailable("ambiguous native turn start")
            self.start_turn = data["turn"]
        elif kind == "assistant/message":
            # Never inspect, return, or log the semantic content of the model's message.
            self.messages.append((data.get("turn"), _tokens(data.get("usage"))))
        elif kind == "turn/end":
            if self.end_turn is not None or type(data.get("turn")) is not int or data["turn"] != self.start_turn:
                raise DshUnavailable("native turn did not complete uniquely")
            reason = data.get("reason")
            if not isinstance(reason, dict) or reason.get("kind") != "completed":
                # A native error event is evidence the SDK reported failure, not an
                # invoice, a proven network fault, or proof no provider call happened.
                terminal_codes = {"error":"HOST_REPORTED_ERROR","aborted":"HOST_ABORTED","blocked":"HOST_BLOCKED",
                                  "max-tokens":"HOST_OUTPUT_LIMIT","interrupted":"HOST_INTERRUPTED","forked":"HOST_FORKED"}
                kind = reason.get("kind") if isinstance(reason,dict) else None
                code = terminal_codes.get(kind,"EVIDENCE_REJECTED") if isinstance(kind,str) else "EVIDENCE_REJECTED"
                raise DshUnavailable("native turn did not complete uniquely", code=code)
            self.end_turn = data.get("turn")

    def receipt(self, version, mid):
        if (not self.route or self.statuses != ["running", "idle"] or self.end_turn is None or mid != self.user_message_id
                or not self.messages or any(turn != self.end_turn for turn, _ in self.messages)):
            raise DshUnavailable("complete single-seat turn not observed")
        counts = self.messages[0][1] if len(self.messages) == 1 else None
        return {"schema": "dsh-private-probe/v1", "runtime_version": version,
                "session_id": self.sid, "message_id": mid, "turn": self.end_turn,
                "configured_and_observed_route": {"provider": self.provider, "model": self.model},
                "host_preset": dict(self.permissions), "status": "COMPLETED",
                "usage": counts or {"status": "UNAVAILABLE"}, "provider_cost": None,
                "write_authority": "NONE", "admitted": False}


def _tokens(raw):
    if not isinstance(raw, dict):
        return None
    keys = ("inputTokens", "outputTokens")
    if not all(type(raw.get(k)) is int and raw[k] >= 0 for k in keys):
        return None
    return {"status": "OBSERVED", "input_tokens": raw[keys[0]], "output_tokens": raw[keys[1]]}
