"""Service-internal single-user Alpha composition, never a write-capable HTTP/MCP plugin.

The business initiator may be Dot. Only actual DSH project lead, worker and
reviewer seats are given DSH host declarations. Model IDs and operator-supplied
transcripts/receipt dictionaries are never accepted as a private seat.
"""
import asyncio
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
import json
import threading
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from uuid import UUID

from fastapi import HTTPException
from packages.contracts.v2 import CapabilityDeclaration
from .codex_session import Reply, TurnNotStarted
from .dsh_private_seat import DshTextSeat, SeatNotDispatched
from .dsh_sdk_pipe import DshUnavailable, WindowsMinimalProbe
from .dsh_sdk_profile import closed_profile
from .host_common import fingerprint
from .planning import require
from .planning.contracts import ImportedUsage


@dataclass(frozen=True)
class DshReply(Reply):
    native_usage_steps: tuple = ()
    reported_token_steps: tuple = ()


class ClosedDshSeat(DshTextSeat):
    @classmethod
    async def open_checked(cls, install, *, directory, store, env, credential_home, selected_model, key_env, effort, sdk_output_tokens):
        require(type(install) is WindowsMinimalProbe, "pinned installed SDK required", 403)
        paths = [Path(p) for p in (directory, store, install.home, credential_home)]
        require(len(set(paths)) == 4 and all(x.is_absolute() and x.resolve(strict=True) == x for x in paths)
                and not any(a.is_relative_to(b) for a in paths for b in paths if a != b),
                "isolated private seat home, workspace and native store required", 403)
        require(type(sdk_output_tokens) is int and 16 <= sdk_output_tokens <= 120000, "unsupported SDK output bound", 403)
        expected = closed_profile(model=selected_model, key_env=key_env,
                                  credential_home=paths[-1], work=paths[0], store=paths[1]).encode("utf-8")
        require(install.overlay.read_bytes() == expected
                and hashlib.sha256(expected).hexdigest() == install.overlay_sha and selected_model["reasoningEfforts"].get(effort) == effort,
                "only the exact checked personal Alpha profile can supply engineering seats", 403)
        seat = await super().open(install, directory=directory, env=env, provider="openai-direct",
                                  model=selected_model["id"], effort=effort, sdk_output_tokens=sdk_output_tokens)
        seat.private_paths = tuple(paths[:3])
        seat.install_pins = (install.program_sha, install.archive_sha, install.overlay_sha)
        return seat


def _bootstrap_packet():
    return dict(purpose="PRIVATE_SEAT_ATTESTATION",
                response='Return {"ready":true} only. No tools, no file or project work.')


class DshProjectClient:
    """Single-project live bank. The owner feeds it only pre-funded, privately connected seats."""
    def __init__(self, pid, seats, loop):
        self.pid = str(UUID(pid))
        # A process-local private seat object, not a generic DTO/RPC registration.
        require(len(seats) >= 3 and all(type(s) is ClosedDshSeat and s._pipe.live() for s in seats),
                "distinct closed-profile private processes required, not a caller-supplied session id", 403)
        require(len({s.session_id for s in seats}) == len(seats)
                and len({s._pipe._proc.pid for s in seats}) == len(seats)
                and len({path for s in seats for path in s.private_paths}) == 3 * len(seats)
                and len({s.install_pins[:2] for s in seats}) == 1,
                "separate private native processes and stores required", 403)
        self._seats = MappingProxyType({s.session_id: s for s in seats})
        self.threads = MappingProxyType({s.session_id: s._model for s in seats})
        self.loop = loop
        self.account_failure = self.last_turn_failure = None
        self.actors = {}
        self._closed = False
        self._probe_lock = threading.Lock()
        self._probe_started = set()
        self._probe_receipts = {}
        self._latest_usage = {}  # At most one completed, content-free proof per enrolled seat.

    def startup_evidence(self,sid):
        require(sid in self._seats and self.live(), "private proposed seat no longer exists", 403)
        seat = self._seats[sid]
        return dict(sid=sid, startup_receipt=seat.startup_receipt,
                    executable=seat.install_pins[0], archive=seat.install_pins[1],
                    overlay=seat.install_pins[2], api_origin="https://api.openai.com", provider=seat._provider,
                    model=seat._model, effort=seat._effort, sdk_output_tokens=seat.sdk_output_tokens)

    def declare(self, db, role_by_seat):
        from .host import register_capabilities_in
        require(self.confirmed() and not self.actors and set(role_by_seat) == set(self._seats),
                "cannot change a running DSH roster", 403)
        for sid, seat in self._seats.items():
            role = role_by_seat[sid]
            require(role in {"lead", "manager", "worker", "reviewer", "expert"}, "invalid DSH seat role", 422)
            cap = CapabilityDeclaration(identity={"harness":"dsh", "provider_session_id":sid, "agent_id":sid},
                model=seat._model, tools=["text","files"] if role == "worker" else ["text"], sessions="SUPPORTED",
                subagents="UNAVAILABLE", cancel="UNVERIFIED", resume="UNAVAILABLE", events="PARTIAL",
                workspace="service-owned DSH stdio; no model-accessible filesystem", permission_coverage="PARTIAL",
                permission_gaps=["Model-facing controls, not a hostile same-OS-user sandbox; provider RPC is allowed."],
                source_refs=["dsh:session:"+sid])
            self.actors[sid] = register_capabilities_in(db,cap)["capability_id"]
        return dict(self.actors)

    def live(self):
        return not self._closed and all(s._pipe.live() for s in self._seats.values()) and self.loop.is_running()

    def confirmed(self):
        return self.live() and all(s.confirmed() for s in self._seats.values())

    def matches(self, team, declarations):
        return (team.pid == self.pid and team.client is self and team.root in self._seats
                and len(declarations) == len(self._seats)
                and declarations[0]["identity"]["provider_session_id"] == team.root
                and len(team.actors) == len(declarations)
                and len({p["identity"]["provider_session_id"] for p in declarations}) == len(declarations)
                and all((sid := p["identity"]["provider_session_id"]) in self.threads
                        and p["identity"] == {"harness":"dsh", "provider_session_id":sid, "agent_id":sid}
                        and p["model"] == self.threads[sid] and self.actors.get(sid) == actor
                        for p, actor in zip(declarations, team.actors, strict=True)))

    def interrupted_call(self, sid, packet, hook):
        """No side effects. The exact old callback ties a failed call to its funding row."""
        seat = self._seats.get(sid)
        item = seat._last_interruption if seat is not None else None
        if (not item or item[0] is None or item[0] is not getattr(hook, "observation_token", None)
                or item[1]["packet_ref"] != fingerprint(packet)):
            return None
        return dict(item[1])

    def recovery_fence(self, sid, packet_hash):
        """Local process fencing only; never proves cancellation or permits replacement."""
        seat = self._seats.get(sid)
        item = seat._last_interruption if seat is not None else None
        if (not item or item[1]["packet_ref"] != packet_hash or not seat._pipe._dead
                or seat._pipe._proc.returncode is None or item[1]["fence"] != "PROCESS_REAPED"
                or item[1]["startup_ref"] != seat.startup_receipt):
            return None
        obs = item[1]
        return dict(schema="DSH_REAPED_SEAT_V1", session_ref=obs["session_ref"], packet_ref=packet_hash,
                    startup_ref=seat.startup_receipt, observation_ref=fingerprint(obs), process_reaped=True)

    def control_evidence(self, sid):
        require(sid in self._seats and self.confirmed(), "private DSH seat disconnected", 403)
        seat = self._seats[sid]
        return dict(schema="dsh-private-file-controls/v1", model=seat._model, provider=seat._provider,
                    effort=seat._effort, api_origin="https://api.openai.com", seat=sid, project=self.pid, executable=seat.install_pins[0],
                    archive=seat.install_pins[1], overlay=seat.install_pins[2], model_tools=[],
                    message=seat._last_mid, turn=seat._last_turn,
                    boundary="TRUSTED_SINGLE_USER_OS_KERNEL_FILE_GATEWAY_ONLY")

    def funding_route(self, sid):
        seat = self._seats[sid]
        return seat._provider, seat._model, seat._effort

    def sdk_output_limit(self, sid):
        return self._seats[sid].sdk_output_tokens

    def preflight_turn(self, sid):
        require(sid in self.actors and self.confirmed(),
                "verified native DSH roster and external call gate required", 403)

    def turn(self, sid, packet):
        raise HTTPException(403, "paid DSH turn needs an original metered Kernel reservation")

    def turn_metered(self, sid, packet, *, sdk_output_tokens, before_send):
        try:
            self.preflight_turn(sid)
        except HTTPException:
            raise TurnNotStarted("CONNECTION_UNAVAILABLE") from None
        try:
            reply = self._send(sid, packet, sdk_output_tokens=sdk_output_tokens, before_send=before_send)
            bound = getattr(before_send, "booking_ref", None)
            seat = self._seats[sid]
            if bound and type(reply) is DshReply and seat._last_mid == reply.turn:
                from . import native_admission, native_direct_meter
                steps = native_direct_meter.observed_steps(native_admission.DSH, sid, reply)
                self._latest_usage[sid] = (bound, fingerprint(packet), seat.startup_receipt, fingerprint(reply.turn),
                                           reply.usage.input_tokens, reply.usage.output_tokens, len(steps))
            return reply
        except SeatNotDispatched:
            # Meter must separately verify its CAS is still QUEUED before releasing.
            raise TurnNotStarted("CONNECTION_UNAVAILABLE") from None

    def probe_metered(self,sid,*,sdk_output_tokens,before_send):
        require(sid in self._seats and self.live() and not self.actors and not self._seats[sid].confirmed(),
                "only a new, service-controlled unpaid seat may be proposed", 403)
        with self._probe_lock:
            require(sid not in self._probe_started,"startup probe is single-use; no silent retry",409)
            self._probe_started.add(sid)
        reply = self._send(sid,_bootstrap_packet(),sdk_output_tokens=sdk_output_tokens,before_send=before_send)
        # Never trust the reply to authenticate itself. All provenance, route, tool and usage controls
        # were checked by _send on this still-live SDK pipe before semantic 'ready' can count.
        if type(reply.answer) is dict and set(reply.answer) == {"ready"} and reply.answer["ready"] is True:
            self._probe_receipts[sid] = self._seats[sid]._last_mid
        return reply   # even a semantic refusal can have a real paid usage record

    def probe_verified(self,sid,message_id):
        return (isinstance(message_id,str) and sid in self._seats and self.live()
                and self._seats[sid].confirmed() and self._probe_receipts.get(sid) == message_id)

    def _send(self, sid, packet, *, sdk_output_tokens, before_send):
        require(callable(before_send) and type(sdk_output_tokens) is int and sdk_output_tokens >= 16
                and self._seats[sid].sdk_output_tokens == sdk_output_tokens,
                "original externally funded request with matching SDK output bound required", 403)
        # Must be on the synchronous Kernel dispatcher, not the private event loop itself.
        try:
            same = asyncio.get_running_loop() is self.loop
        except RuntimeError:
            same = False
        require(not same, "cannot call the SDK dispatcher from its own event loop", 409)
        # Trusted service hook must take the exact outstanding external call reservation,
        # not an owner name, 'approved' flag, or a receipt invented by a model.
        value = asyncio.run_coroutine_threadsafe(self._seats[sid].propose(packet, before_send=before_send), self.loop).result()
        require(value.session == sid, "wrong native DSH seat", 403)
        usage = ImportedUsage(ref="dsh:"+value.message, source_ref=f"dsh:{sid}:{value.message}",
                              status="OBSERVED", input_tokens=value.input_tokens, output_tokens=value.output_tokens)
        return DshReply(value.message, value.answer, usage, native_usage_steps=value.native_usage_steps,
                        reported_token_steps=value.reported_token_steps)

    def close(self):
        self._closed = True  # invalidate immediately, including racing preflight calls
        if not self.loop.is_running():
            return
        async def stop():
            await asyncio.gather(*(s.close() for s in self._seats.values()),return_exceptions=True)
        try:
            same = asyncio.get_running_loop() is self.loop
        except RuntimeError:
            same = False
        if same:
            self.loop.create_task(stop())
        else:
            asyncio.run_coroutine_threadsafe(stop(), self.loop).result(timeout=20)


class DshPrivateVerifier:
    harness = "dsh"

    def matches_roster(self, team, declarations):
        return type(getattr(team, "client", None)) is DshProjectClient and team.client.matches(team, declarations)

    def confirmed(self, team):
        return (type(getattr(team, "client", None)) is DshProjectClient and team.client.pid == team.pid
                and bool(team.live()) and team.client.confirmed())


def bind_private_team(db, *, pid, build, instance, bank, ordered_sessions, role_by_seat, baseline=None):
    """Private service composition for a previously registered scoped role plan."""
    return _bind(db, pid=pid, build=build, instance=instance, bank=bank, ordered_sessions=ordered_sessions,
                 role_by_seat=role_by_seat, baseline=baseline, initial_brief=None)


def bind_unenrolled(db, *, pid, build, instance, bank, ordered_sessions, role_by_seat, brief_template, baseline=None):
    """Construct the initial private team, without granting scope, task, write access or role succession.

    'brief_template' is an operator/installed-service supplied plan, never supplied through this API
    by an HTTP caller or a model. Project role IDs are computed from the actual bound DSH seats.
    """
    require(isinstance(brief_template, dict), "trusted initial brief template required", 403)
    return _bind(db, pid=pid, build=build, instance=instance, bank=bank, ordered_sessions=ordered_sessions,
                 role_by_seat=role_by_seat, baseline=baseline, initial_brief=brief_template)


def _bind(db, *, pid, build, instance, bank, ordered_sessions, role_by_seat, baseline, initial_brief):
    from . import native_team, native_admission
    from .host_common import get
    from .local_workbench import INSTANCE, RUNNING_BUILD

    class DshEngineeringController(native_team.Controller):
        seat_verifier = native_admission.DSH

        def bootstrap_manifest(self):
            require(self.mode=="INITIAL" and self.client.live(), "no live proposed DSH seats", 403)
            return json.loads(self._bootstrap_json)

        def finish_bootstrap(self):
            require(self.mode=="INITIAL" and self.client.confirmed() and
                    all(self.client.probe_verified(s,self.client._probe_receipts.get(s)) for s in ordered_sessions),
                    "fresh genuine metered probe evidence required for every seat",403)
            if not self.client.actors:
                self.client.declare(db, role_by_seat)
            require(self.actors==[self.client.actors.get(s) for s in ordered_sessions],
                    "provider roster claims changed since preview",403)
            return tuple(self.actors)

        def account_view(self):
            return {"source":"DSH_HOST_CONFIGURED_ROUTE","status":"ROUTE_OBSERVED" if self.client.confirmed() else "CONFIGURED_NOT_OBSERVED",
                    "identity_verified":False, "external_cash_status":"PENDING"}

        def view(self, db):
            if self.mode == "INITIAL" and get(db, "planning_cases", self.pid)["stage"] == "SCOPING":
                from . import native_initial
                return native_initial.workbench_view(db,self)
            return super().view(db)

        def act(self, db, command, consent_sha, *, window=None, on_verified=None):
            require(command.action == "succeed", "no DSH account takeover, replacement or impersonation", 409)
            if self.mode == "INITIAL":
                from . import native_initial
                with native_team.serialized(self):
                    return native_initial.workbench_act(db,self,digest=command.digest,consent_sha=consent_sha,on_verified=on_verified)
            return super().act(db, command, consent_sha, window=window, on_verified=on_verified)

    ordered_sessions,role_by_seat=tuple(ordered_sessions),MappingProxyType(dict(role_by_seat))
    require(type(bank) is DshProjectClient and bank.pid == pid and bank.live()
            and build == RUNNING_BUILD and get(db, "settings", INSTANCE)["instance"] == instance
            and len(ordered_sessions) == len(set(ordered_sessions)) == len(role_by_seat)
            and set(ordered_sessions) == set(bank.threads)
            and role_by_seat[ordered_sessions[0]] == "lead", "invalid private DSH project roster", 403)
    state = get(db, "planning_cases", pid)
    draft = state["engineering"]
    require(not state["revoked"] and state["stage"] == "SCOPING" and draft["scope"]
            and not native_admission.original_binding(draft)
            and not state.get("authorization") and not state["calls"],
            "an unchanged scoped engineering draft is required", 403)
    request = get(db, "projects", pid)["metadata"]["engineering"]["request"]
    initial = initial_brief is not None
    if initial:
        require(set(request) == {"key", "goal"} and not draft.get("source"), "not a new registered project", 403)
        spec = initial_brief
    else:
        require(bool(draft.get("source")), "no imported registration to succeed", 403)
        spec = request.get("spec")
    require(spec and len(ordered_sessions) == len(native_team.role_names(spec)), "missing scoped role plan", 403)
    from .planning.staffing import solo
    n = len(spec["executors"])
    kinds = (["lead","worker","reviewer"] if solo(spec) else
             ["lead","manager", *(["worker"] * (n-1)), "reviewer"]) + ["expert"] * len(spec.get("experts", []))
    require([role_by_seat[s] for s in ordered_sessions] == kinds, "wrong independent native role assignment", 403)
    actors = [fingerprint({"harness":"dsh","agent_id":sid,"provider_session_id":sid}) for sid in ordered_sessions]
    prepared = native_team.rebound(spec,actors)
    if not initial:
        roles = bank.declare(db, role_by_seat)
        require(actors == [roles[s] for s in ordered_sessions], "native DSH capability ids changed", 403)
    else:
        require(not bank.actors and not bank._probe_started and not any(s.confirmed() for s in bank._seats.values()),
                "new project must bind fresh proposed seats before any first paid prompt",403)
    team = DshEngineeringController(SimpleNamespace(sha="dsh-"+bank._seats[ordered_sessions[0]].install_pins[1]),
                                    pid,build,instance,ordered_sessions[0],baseline)
    team.client, team.actors = bank, actors
    team.mode = "INITIAL" if initial else "SUCCESSION"
    team.direct_external_project_id = pid
    team.business_initiator = request.get("dot")  # attribution only; never a simulated native caller
    if initial:
        now = datetime.now(timezone.utc)
        deadline = prepared.get("search_until")
        if isinstance(deadline,str):
            deadline = datetime.fromisoformat(deadline.replace("Z","+00:00"))
        require(isinstance(deadline,datetime) and deadline.tzinfo and deadline > now,
                "a future timezone-aware planning deadline is required",422)
        team.bootstrap_expires_at = min(now + timedelta(minutes=60),deadline).astimezone(timezone.utc).isoformat()
        team._bootstrap_json = json.dumps(dict(project_id=pid,instance=instance,build=build,launch_ref=team.launch_ref,
            revision=state["version"],roles=[dict(role=role_by_seat[s],**bank.startup_evidence(s)) for s in ordered_sessions]),
            sort_keys=True, ensure_ascii=False, separators=(",",":"))
        team.initial_brief_json = json.dumps(prepared, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return team
