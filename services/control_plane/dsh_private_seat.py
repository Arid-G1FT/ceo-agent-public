"""Single-owner DSH model seat. Output is a proposal, never a management command.

This module has no HTTP/MCP entry and cannot issue orders or change a project.
The owning Kernel must separately reserve an approved route before EVERY call
and accept the response only while its own project/actor/order lease remains live.
"""
import asyncio
from dataclasses import dataclass
import json
import hashlib
from pathlib import Path
from uuid import UUID

from .dsh_sdk_pipe import DshUnavailable, PrivateDshPipe, WindowsMinimalProbe, _ProbeEvents, _pairs

class SeatNotDispatched(DshUnavailable):
    """Local preflight refused before the funding hook or SDK prompt."""


@dataclass(frozen=True)
class NativeProposal:
    session: str
    message: str
    turn: int
    answer: dict
    input_tokens: int
    output_tokens: int
    native_usage_steps: tuple
    reported_token_steps: tuple = ()
    provider_cost: None = None   # Token evidence is NOT a cash invoice.


class _SeatEvents(_ProbeEvents):
    def __init__(self, *args):
        super().__init__(*args)
        self.text = None
        self.steps = []
        self.continuous = False
        self.expected_sdk_output_tokens = None

    def observe(self, method, params):
        if method == "session.event" and self.continuous:
            kind = params.get("event", {}).get("type", "")
            if any(kind.startswith(prefix) for prefix in (
                    "model/", "provider/", "config/", "plugin/", "permission/", "sandbox/",
                    "approval/", "subagent/", "tool/")):
                raise DshUnavailable("native configuration changed on retained seat")
        super().observe(method, params)
        if method != "session.event" or not self.armed:
            return
        event = params["event"]
        if event["type"] == "request/header" and self.expected_sdk_output_tokens is not None:
            announced = event["data"]["header"]["config"].get("maxTokens")
            if type(announced) is not int or announced != self.expected_sdk_output_tokens:
                raise DshUnavailable("native header does not confirm configured SDK output limit")
        if event["type"] != "assistant/message":
            return
        data, msg = event["data"], event["data"].get("message")
        step = data.get("step")
        if (not isinstance(msg, dict) or msg.get("role") != "assistant" or type(step) is not int
                or step in self.steps or step < 0 or not isinstance(msg.get("content"), list)):
            raise DshUnavailable("unbound or duplicate assistant step")
        self.steps.append(step)
        parts = msg["content"]
        if not all(isinstance(x, dict) and x.get("type") in {"text", "reasoning", "thinking"} for x in parts):
            raise DshUnavailable("unexpected content on zero-tool DSH seat")
        text = "".join(x["text"] for x in parts if x["type"] == "text" and isinstance(x.get("text"), str))
        if len(text.encode("utf-8")) > 250000:
            raise DshUnavailable("oversized native proposal")
        # Inference metadata is not stored or returned; never treat its content as an instruction.
        self.text = text

    def proposal(self, mid, *, version):
        self.receipt(version, mid)
        if not self.header_seen or self.nonempty_tool_table:
            raise DshUnavailable("no confirmed zero-tool model request")
        if not all(counts for _, counts in self.messages):
            raise DshUnavailable("incomplete host usage; original reservation pending")
        try:
            if str(UUID(mid)) != mid.lower():
                raise ValueError
            result = json.loads(self.text or "", object_pairs_hook=_pairs, parse_constant=lambda x: _invalid_json())
            if not isinstance(result, dict):
                raise ValueError
        except (ValueError, RecursionError, AttributeError):
            raise DshUnavailable("native reply is not one bounded JSON proposal") from None
        from .dsh_reported_tokens import detail
        return NativeProposal(self.sid, mid, self.end_turn, result,
                              sum(x["input_tokens"] for _, x in self.messages),
                              sum(x["output_tokens"] for _, x in self.messages),
                              tuple((f"{self.sid}:{self.end_turn}:{i}", row["input_tokens"], row["output_tokens"])
                                    for i, (_, row) in zip(self.steps, self.messages, strict=True)),
                              reported_token_steps=tuple(detail(f"{self.sid}:{self.end_turn}:{i}", row)
                                   for i,(_,row) in zip(self.steps,self.messages,strict=True)))


def _invalid_json():
    raise ValueError("nonfinite JSON")


class DshTextSeat:
    def __init__(self, pipe, *, provider, model, effort, server_version):
        self._pipe, self._provider, self._model = pipe, provider, model
        self._effort, self._version = effort, server_version
        self._last_seq, self._last_turn, self._last_mid = None, None, None
        self._busy = asyncio.Lock()
        self._confirmed = False
        self._last_interruption = None

    @classmethod
    async def open(cls, install, *, directory, env, provider, model, effort, sdk_output_tokens=None, timeout=30):
        if not isinstance(install, WindowsMinimalProbe):
            raise DshUnavailable("pinned tool-free service installation required")
        if sdk_output_tokens is not None and (type(sdk_output_tokens) is not int or not 16 <= sdk_output_tokens <= 120000):
            raise DshUnavailable("positive SDK output bound required")
        pipe = await PrivateDshPipe.start(install, directory=directory, env=env)
        seat = cls(pipe, provider=provider, model=model, effort=effort, server_version=install.version)
        seat.sdk_output_tokens = sdk_output_tokens
        early = _SeatEvents(pipe.session_id, provider, model, effort)
        deadline = asyncio.get_running_loop().time() + timeout
        try:
            server = await pipe._request("initialize", dict(cwd=str(directory), provider=provider, model=model,
                                         reasoningEffort=effort, approvalRequests=True,
                                         **({"maxTokens": sdk_output_tokens} if sdk_output_tokens is not None else {})),
                                         notify=early.observe, deadline=deadline)
            if server.get("serverInfo") != {"name": "deepseek-harness-sdk-runtime", "version": install.version}:
                raise DshUnavailable("unrecognized runtime")
            cwd_ack = await pipe._request("session/working-directory/get", {"sessionId": pipe.session_id},
                                          notify=early.observe, deadline=deadline)
            if (not isinstance(cwd_ack,dict) or set(cwd_ack)!={"cwd"} or not isinstance(cwd_ack["cwd"],str)
                    or not Path(cwd_ack["cwd"]).is_absolute() or Path(cwd_ack["cwd"]).resolve(strict=True)!=Path(directory)):
                raise DshUnavailable("native startup workspace differs from the isolated declared directory")
            # Structural process startup only, not remote identity, permission or paid route evidence.
            # These acknowledgements came from the exact two requests on the service-owned pipe.
            # Retain only the digest: never put local paths or arbitrary host content on the board.
            startup = ["DSH_PRIVATE_STARTUP_V1", pipe._proc.pid, pipe.session_id, server["serverInfo"],
                       cwd_ack, install.program_sha, install.archive_sha, install.overlay_sha]
            seat.startup_receipt = hashlib.sha256(json.dumps(startup, sort_keys=True, ensure_ascii=False,
                        allow_nan=False, separators=(",",":")).encode("utf-8")).hexdigest()
            seat._last_seq = early.last_seq
            return seat
        except BaseException:
            await pipe.close()
            raise

    @property
    def session_id(self):
        return self._pipe.session_id

    def confirmed(self):
        return self._confirmed and self._pipe.live()

    async def close(self):
        self._confirmed = False
        await self._pipe.close()

    async def propose(self, packet, *, timeout=120, before_send=None):
        if self._busy.locked() or not self._pipe.live():
            raise SeatNotDispatched("seat unavailable before dispatch")
        if not isinstance(packet, dict):
            raise ValueError("expected a bounded Kernel packet")
        body = json.dumps(packet, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(body.encode()) > 250000:
            raise ValueError("oversized Kernel packet")
        async with self._busy:
            obs = _SeatEvents(self.session_id, self._provider, self._model, self._effort)
            obs.expected_sdk_output_tokens = self.sdk_output_tokens
            obs.last_seq = self._last_seq
            # rc.5 emits header/route only on change. Only this very same live pipe
            # and session can retain already observed settings across a contiguous stream.
            # Never reuse a prior request id, turn, receiver, answer, usage or terminal.
            if self._confirmed:
                obs.continuous = True
                obs.header_seen = obs.route = True
            obs.armed = True
            end = asyncio.get_running_loop().time() + timeout
            phase, mid, dispatched = "BEFORE_DISPATCH", None, False
            first_seq = obs.last_seq
            previously_confirmed = self.confirmed()
            try:
                prompt = [{"type": "text", "text": "Reply only with the requested JSON object. "
                           "No tools or side effects; the Kernel checks proposals. Task data:\n" + body}]
                if before_send is not None:
                    before_send()  # Original Kernel reservation consumed before the first possible paid turn.
                dispatched, phase = True, "PROMPT_RPC"
                ack = await self._pipe._request("session/prompt", {"sessionId": self.session_id, "contentBlocks": prompt},
                                                notify=obs.observe, deadline=end)
                raw_mid = ack.get("messageId") if isinstance(ack, dict) else None
                try:
                    if not isinstance(raw_mid, str) or str(UUID(raw_mid)) != raw_mid.lower():
                        raise ValueError
                except ValueError:
                    raise DshUnavailable("missing native prompt correlation", code="RESPONSE_CORRELATION") from None
                mid = raw_mid
                phase = "ACK_CHECKPOINT"
                if checkpoint := getattr(before_send, "on_prompt_ack", None):
                    checkpoint(self.session_id, mid)
                phase = "WAIT_RPC"
                await self._pipe._request("session/wait", {"sessionId": self.session_id}, notify=obs.observe, deadline=end)
                phase = "VALIDATE_RETURN"
                out = obs.proposal(mid, version=self._version)
                if (self._last_turn is not None and out.turn <= self._last_turn) or out.message == self._last_mid:
                    raise DshUnavailable("stale native turn")
                self._last_seq, self._last_turn, self._last_mid = obs.last_seq, out.turn, out.message
                self._confirmed = True
                return out
            except BaseException as exc:
                # Record only host observations, never provider error text or model content.
                # Local process exit is not proof the upstream request was cancelled.
                from .native_dsh_interruption import observation
                self._confirmed = False
                prior_exit = getattr(exc, "exited_before_local_close", None)
                if prior_exit is None and not self._pipe._dead:
                    prior_exit = self._pipe._proc.returncode is not None
                try:
                    await self.close()
                finally:
                    if dispatched:
                        self._last_interruption = (getattr(before_send,"observation_token",None), observation(
                            self, packet, exc, phase, mid, first_seq, obs,
                            previously_confirmed=previously_confirmed, prior_exit=prior_exit))
                if dispatched and phase == "ACK_CHECKPOINT" and isinstance(exc, Exception):
                    raise DshUnavailable("native acknowledgement checkpoint failed; keep original hold",
                                         code="ACK_CHECKPOINT_FAILED") from None
                raise
