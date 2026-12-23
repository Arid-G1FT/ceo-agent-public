"""Local desktop role succession. Original registration and decision history stay immutable."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
import json
import subprocess
from threading import Lock, Thread
from typing import Literal
from uuid import UUID

from fastapi import HTTPException

from packages.contracts.schemas import new_id, now
from packages.contracts.v2 import CapabilityDeclaration, SessionInput
from services.control_plane.codex_account import (
    AccountBinding, AccountCheckFailure, AccountStatus, HOST_LOGIN_UNSUPPORTED,
)
from services.control_plane.codex_session import BrowserLogin, Client
from services.control_plane import native_reconnect, native_renewal, planning, windows_consent
from services.control_plane.host_common import fingerprint, get, locked
from services.control_plane.local_workbench import INSTANCE
from . import native_admission
from services.control_plane.planning import participant, require
from services.control_plane.planning.contracts import Brief, Cap, Form
from services.coordinator.core import Coordinator, require_local


ACCOUNT_REASONS = {
    "ACCOUNT_CHANGED": "独立 Codex 账户已变更，请核对后再连接。",
    "ACCOUNT_UNVERIFIABLE": "无法核对独立 Codex 账户，请检查本机 Codex。",
    "OTHER_AUTH": "独立 Codex 配置使用了其他认证方式，请核对该配置。",
    "SIGN_IN_REQUIRED": "独立 Codex 尚未登录，请从此工作台重新连接。",
    "STATUS_UNAVAILABLE": "无法读取独立 Codex 的登录状态，请检查本机连接后重试。",
    "CONNECTION_UNAVAILABLE": "无法连接本机 Codex，请检查本机通道后重试。",
}
PROFILE_FAILURES = {AccountStatus.NOT_SIGNED_IN: "SIGN_IN_REQUIRED", AccountStatus.OTHER_AUTH: "OTHER_AUTH",
                    AccountStatus.UNAVAILABLE: "STATUS_UNAVAILABLE"}


class Command(Form):
    action: Literal["connect", "succeed", "resume_unlimited", "resume_orders", "resume_orders_temporary", "stop_temporary"]
    digest: Cap


def role_names(spec):
    from .planning.staffing import solo
    if solo(spec):
        return ["根协调者", "执行者 1", "独立复核", *(e["role"] for e in spec.get("experts", []))]
    return ["根协调者", "负责人", *[f"执行者 {n}" for n in range(1, len(spec["executors"]))],
            "独立复核", *(e["role"] for e in spec.get("experts", []))]


def rebound(spec, actors):
    # Replacing people cannot replace source grants, budgets, deadlines or the offline boundary.
    spec = deepcopy(spec)
    n = len(spec["executors"])
    spec["lead"], spec["executors"], spec["reviewer"] = actors[0], actors[1:n + 1], actors[n + 1]
    for expert, key in zip(spec.get("experts", []), actors[n + 2:], strict=True):
        expert["actor"] = key
    return Brief.model_validate(spec).model_dump(mode="json")


def handover(db, pid, build, instance, actors, launch_ref=None, *, driver=native_admission.CODEX):
    driver = native_admission.installed(driver)
    require_local(db, pid)
    require(planning._enabled(), "planning disabled", 403)
    state = get(db, "planning_cases", pid)
    project = get(db, "projects", pid)
    draft = state.get("engineering", {})
    require(get(db, "settings", INSTANCE)["instance"] == instance and state["stage"] == "SCOPING"
            and draft.get("source") and draft["scope"] and not state["revoked"] and not state["calls"]
            and not state["authorization"] and project["status"] == "DRAFT"
            and state["input"] == planning.project_input(project), "not an unchanged planning draft")
    entry = project["metadata"]["engineering"]
    request = entry["request"]
    spec = request["spec"]
    previous = [spec["lead"], *spec["executors"], spec["reviewer"], *(e["actor"] for e in spec.get("experts", []))]
    original = {k: participant(db, k) for k in previous}
    from .planning.staffing import solo
    require(fingerprint(original) == entry["actors"] and (len(spec["executors"]) >= 2 or solo(spec))
            and len(actors) == len(previous) and not set(previous).intersection(actors)
            and len(set(actors)) == len(actors), "invalid incoming roster", 403)
    people = [participant(db, k) for k in actors]
    old = {p["identity"]["provider_session_id"] for p in original.values()}
    sessions = {p["identity"]["provider_session_id"] for p in people}
    require(not sessions & old and len(sessions) == len(actors)
            and all(p["identity"]["harness"] == driver.harness for p in people)
            and len({p["identity"]["agent_id"] for p in people}) == len(actors),
            "distinct native sessions required", 403)
    config = Brief.model_validate(rebound(spec, actors))
    require(config.search_until > now(), "planning window expired", 403)
    details = {
        "project_id": pid, "instance": instance, "build": build, "version": state["version"],
        "launch_ref": launch_ref,
        "previous_root": request.get("dot") or spec["lead"], "new_root": actors[0],
        "project": state["input"], "source": draft["source"], "scope": draft["scope"],
        "original": fingerprint(entry), "replacement": fingerprint(config.model_dump(mode="json")),
        "peer_policy": "ENUM_V1" if config.panel_policy == "EVIDENCE_V2" and len(config.experts) > 1 else None,
        "planning_limit": spec["budget"], "expires_at": spec["expires_at"], "notice": planning.NOTICE,
        "roles": [{"role": role, "agent": p["identity"]["agent_id"], "model": p["model"],
                   "declaration": fingerprint(p), "actor": key, "previous": before}
                  for role, key, p, before in zip(role_names(spec), actors, people, previous, strict=True)]}
    details.update(native_admission.source_stamp(driver))
    return {**details, "digest": fingerprint(details)}


def accept(db, pid, build, instance, actors, digest, consent_sha, *, connected, confirm_seats=None,
           launch_ref=None, on_verified=None, driver=native_admission.CODEX):
    driver = native_admission.installed(driver)
    state = get(db, "planning_cases", pid)
    saved = state["engineering"].get("succession")
    if saved:
        require(native_admission.recorded_driver(saved) is driver and "launch_ref" in saved and saved["launch_ref"] == launch_ref and not state["revoked"]
                and (saved["digest"], saved["build"], saved["instance"], saved["actors"])
                == (digest, build, instance, actors) and get(db, "settings", INSTANCE)["instance"] == instance,
                "role change no longer current")
        return saved
    shown = handover(db, pid, build, instance, actors, launch_ref, driver=driver)
    require(shown["digest"] == digest, "refresh the current roster")
    title = f"CEO Agent · 接续规划角色 · {pid} · v{shown['version']} · {digest[:12]}"
    details = [title + windows_consent.notice(on_verified), f"请在发起对话核对本轮标识 {launch_ref}，不一致请取消。",
               "将原指定 Dot 的会诊和提案决策改由本次主对话亲自作答。保留原登记，禁止代签。",
               "仅授权规划。材料、预算、期限不变。启用 ENUM_V1 时只向相邻专家共享领域、方法、验收指标选项。",
               "不得复制基线、派工或执行。以下是待核对的资料。",
               json.dumps(shown, ensure_ascii=False, indent=2)]
    windows_consent._confirm(db.path, consent_sha, title, "\r\n".join(details))
    require(connected() and (not confirm_seats or confirm_seats()), "native seats unavailable", 403)
    with db.transaction():
        locked(db)
        require(connected() and handover(db, pid, build, instance, actors, launch_ref, driver=driver) == shown, "roster changed during verification")
        original = get(db, "projects", pid)["metadata"]["engineering"]["request"]["spec"]
        draft = get(db, "planning_cases", pid)["engineering"]
        receipt = {**{k: shown[k] for k in ("project_id", "build", "instance", "version", "digest", "previous_root",
                                             "new_root", "original", "replacement", "roles", "peer_policy", "launch_ref")},
                   **native_admission.source_stamp(driver),
                   "actors": actors, "verified_at": now().isoformat(), "method": "WINDOWS_HELLO"}
        draft.update(succession=receipt, scope_version=shown["version"])
        planning._open(db, pid, rebound(original, actors), draft)
        if on_verified:
            on_verified()
        return receipt


def declare(session, model, *, root=False, worker=False):
    from services.control_plane.host import register_capabilities
    who = {"harness": "codex", "agent_id": "codex-" + session, "provider_session_id": session}
    declaration = CapabilityDeclaration(
        identity=who, model=model, tools=["text", "files"] if worker else ["text"],
        sessions="SUPPORTED", subagents="UNVERIFIED" if root else "UNAVAILABLE",
        cancel="COOPERATIVE", resume="UNVERIFIED" if root else "UNAVAILABLE", events="PARTIAL",
        workspace="desktop coordinator" if root else "isolated native workbench",
        permission_coverage="PARTIAL", permission_gaps=["No independent host authority from registration"],
        source_refs=["codex:thread:" + session])
    return register_capabilities(declaration)["capability_id"]


@contextmanager
def serialized(native):
    if not native:
        yield
        return
    # A managed dashboard poll may be verifying an entire dispatch tree. Let one
    # action wait for that read, never for another action, model call or prompt.
    command = getattr(native, "command_guard", None) if getattr(native, "broker", None) else None
    if command:
        require(command.acquire(blocking=False), "another native request is pending")
    try:
        require(native.guard.acquire(timeout=2 if command else 0), "another native operation is in progress")
        try:
            yield
        finally:
            native.guard.release()
    finally:
        if command:
            command.release()


def display(native, db):
    """Observation cannot queue behind a model call while holding a workbench transaction."""
    if not getattr(native, "broker", None):
        return native.view(db)
    command = getattr(native, "command_guard", None)
    if (command and command.locked()) or not native.guard.acquire(blocking=False):
        return {"status": "BUSY", "launch_ref": native.launch_ref}
    try:
        return native.view(db)
    finally:
        native.guard.release()


class Controller:
    """Bound to one boot, one installed client, one project and the launching desktop thread."""

    seat_verifier = native_admission.CODEX  # Bound by the installed launcher, not by a host declaration.

    def __init__(self, desktop, pid, build, instance, root, baseline=None):
        self.desktop, self.pid, self.build, self.instance = desktop, pid, build, instance
        self.baseline = baseline  # A lexical pin only. Never stat or resolve a source at startup.
        self.root = str(UUID(root))
        self.launch_ref = fingerprint([new_id(), build, instance, pid, self.root])[:16]
        self.client = self.login = self.broker = None
        self.iteration_login = None
        self._login_window = None
        self.actors = []
        self.guard = Lock()
        self.command_guard = Lock()
        self.status = "SIGN_IN"
        self.reason = None
        self.closed = False
        self.account_binding = AccountBinding()
        self.account_status = "UNCHECKED"
        self.account_failure = None

    def view(self, db):
        view = {"can_connect": False, **self._view(db), "account": self.account_view()}
        if failure := getattr(self.client, "last_turn_failure", None):
            view["turn_failure"] = failure
        return view

    def _bound_roster(self, db):
        declarations = [participant(db, key) for key in self.actors]
        return native_admission.controller_driver(self).matches_roster(self, declarations)

    def account_view(self):
        return {"source": "INDEPENDENT_PROFILE", "host_reuse": HOST_LOGIN_UNSUPPORTED,
                "status": self.account_status,
                "failure": getattr(self.client, "account_failure", None) or self.account_failure}

    def _profile_status(self):
        try:
            return AccountStatus(self.desktop.account_status())
        except (HTTPException, OSError, subprocess.TimeoutExpired, TimeoutError, ValueError):
            return AccountStatus.UNAVAILABLE

    def _account_failed(self, failure, reason=None):
        self.account_failure = failure
        self.reason = reason or ACCOUNT_REASONS[failure]
        self.status = "SIGN_IN_FAILED"
        return {"status": self.status, "reason": self.reason, "account": self.account_view()}

    def _login_only(self, db, state):
        from . import local_workbench
        return bool(self.iteration_login and self.iteration_login == fingerprint(state)
                    and not state["revoked"] and state["stage"] == "ACTIVE"
                    and self.build == local_workbench.RUNNING_BUILD
                    and get(db, "projects", self.pid)["status"] == "COMPLETED"
                    and datetime.fromisoformat(state["spec"]["expires_at"]) > now()
                    and planning.participant(db, state["spec"]["lead"])["identity"]["provider_session_id"] == self.root)

    def _view(self, db):
        state = get(db, "planning_cases", self.pid)
        if self.closed:
            return {"status": "BLOCKED", "reason": "主对话的连接已关闭，禁止代为接续"}
        if not planning._enabled():
            return {"status": "BLOCKED", "reason": "本机未启用规划"}
        login_only = self._login_only(db, state)
        receipt = None if login_only else native_reconnect.current(state)
        orders = state["stage"] == "ACTIVE"
        resuming = bool(receipt and receipt.get("launch_ref") != self.launch_ref and
                        (state["stage"] == "REVIEW_PLAN" or orders))
        if resuming:
            try:
                if orders:
                    if self.live():
                        offer, _ = native_reconnect.offer(db, self, state)
                        if offer.get("correction"):
                            from .native_seats import option
                            if extra := option(self, state, offer):
                                offer["temporary_option"] = extra
                        return {"status": "ORDERS_READY", "resuming": True, "orders_pending": True, **offer}
                    native_reconnect.checkpoint(db, self, state)
                elif self.live():
                    return {"status": "RESUME_READY", "resuming": True, **native_renewal.offer(db, self, state)}
                else:
                    native_renewal.checkpoint(db, self, state)
            except (HTTPException, ValueError, KeyError, TypeError, IndexError, AttributeError):
                if orders:
                    return {"status": "BLOCKED", "reason": "原单未处于可接续的负责人退改点，或版本、权限、用量未通过核对。"}
                return {"status": "BLOCKED", "reason": "原规划、版本、发起对话或用量记录未通过核对。"}
        elif receipt:
            online = (self.live() and receipt["actors"] == self.actors and receipt["build"] == self.build
                      and receipt.get("launch_ref") == self.launch_ref)
            planning_only = receipt.get("method") == "PRIVATE_ROOT_PLANNING_ONLY" and not state["engineering"].get("receipt")
            extra = {}
            if state["engineering"].get("execution_link", {}).get("temporary"):
                from .native_seats import status
                extra["temporary_seats"] = status(db, self, state)
            return {**extra, "status": "CONNECTED" if online else "DISCONNECTED", "digest": receipt["digest"],
                    "roles": receipt["roles"], "launch_ref": receipt.get("launch_ref"), "verified_at": receipt.get("verified_at"),
                    "metering": receipt.get("metering"), **({"planning_only": True} if planning_only else {})}
        if not login_only and self.live():
            if resuming:
                # The login thread published its client during the checkpoint read.
                # Poll the existing handover again, never issue a fresh planning offer.
                return {"status": "BUSY", "launch_ref": self.launch_ref}
            if not state["engineering"]["scope"]:
                return {"status": "NEEDS_SCOPE"}
            try:
                return {"status": "READY", **handover(db, self.pid, self.build, self.instance, self.actors, self.launch_ref,
                                                     driver=native_admission.controller_driver(self))}
            except HTTPException as error:
                return {"status": "BLOCKED", "reason": error.detail}
        shown = {"project": self.pid, "instance": self.instance, "build": self.build, "status": self.status,
                 "launch_ref": self.launch_ref, "desktop": self.desktop.sha, "root": self.root}
        if login_only:
            shown.update(iteration_login=True, checkpoint=self.iteration_login)
        if resuming:
            shown.update(resuming=True, checkpoint=fingerprint(state))
            if orders:
                shown["orders_pending"] = True
        if login := self.login:
            shown["attempt"] = login.attempt
        if self.status == "SIGN_IN_FAILED":
            shown["reason"] = self.reason
        shown["can_connect"] = (self.status in ("SIGN_IN", "SIGN_IN_FAILED", "DISCONNECTED")
                                and (state["stage"] == "SCOPING" or resuming or login_only) and not state["revoked"]
                                and (login_only or bool(state["engineering"].get("source")))
                                and get(db, "settings", INSTANCE)["instance"] == self.instance)
        return {**shown, "digest": fingerprint(shown)}

    def live(self):
        return bool(not self.closed and self.client and self.client.live())

    def connect_iteration(self, db, managers, workers):
        # Only the verified private coordinator can reach this point after checking a completed original.
        require(not self.closed and not self.login and self.status not in ("SIGN_IN_BROWSER", "CONNECTING")
                and get(db, "settings", INSTANCE)["instance"] == self.instance,
                "current signed-in desktop required", 403)
        try:
            self._require_profile()
        except AccountCheckFailure as error:
            self.iteration_login = fingerprint(get(db, "planning_cases", self.pid))
            self._account_failed(error.reason)
            raise
        self.iteration_login = None
        try:
            self._create_seats(db, managers + workers, managers, managers + workers + 1)
        except AccountCheckFailure as error:
            # account/read can deny a cached CLI login. Only an explicit sign-in request
            # may offer browser recovery, never a change of account or a transport error.
            if error.reason == "SIGN_IN_REQUIRED":
                self.iteration_login = fingerprint(get(db, "planning_cases", self.pid))
            self._account_failed(error.reason)
            raise

    def _require_profile(self):
        self.account_status = self._profile_status()
        if self.account_status != AccountStatus.CACHED_CHATGPT:
            raise AccountCheckFailure(PROFILE_FAILURES[self.account_status])

    def _open(self, db):
        self._require_profile()
        require(not self.closed and get(db, "settings", INSTANCE)["instance"] == self.instance,
                "wrong native session")
        state = get(db, "planning_cases", self.pid)
        if state["stage"] == "ACTIVE" and state["engineering"].get("iteration"):
            native_reconnect.checkpoint(db, self, state)
            managers = len(state["engineering"]["iteration"]["branches"])
            n = len(state["spec"]["executors"])
            self._create_seats(db, n, managers, n + 1)
            return
        request = get(db, "projects", self.pid)["metadata"]["engineering"]["request"]
        spec = request["spec"]
        n = len(spec["executors"])
        from .planning.staffing import solo
        if profile := spec.get("staffing"):
            self._create_seats(db, n, 0 if solo(spec) else 1, len(role_names(spec)) - 1,
                               worker_model=profile["model_version"])
        else:
            self._create_seats(db, n, 1, len(role_names(spec)) - 1)

    def _create_seats(self, db, n, managers, total, *, worker_model=None):
        client = self.broker.open() if self.broker else Client(self.desktop)
        try:
            if not self.broker:
                client.bind_account(self.account_binding)
            seats = []
            for i in range(total):
                model = "gpt-6.3-astra" if i == n else "gpt-6.2-sol"
                if worker_model and managers <= i < n:
                    model = worker_model
                seats.append((client.seat(model), model))
            require(not self.closed and self.root not in client.threads and client.confirmed(), "invalid native seats")
            Coordinator(db, None).session(SessionInput(harness="codex", provider_session_id=self.root))
            actors = [declare(self.root, "Codex Desktop (model unreported)", root=True)]
            actors.extend(declare(key, model, worker=managers <= i < n) for i, (key, model) in enumerate(seats))
            require(not self.closed and client.live(), "native client not connected")
        except Exception as error:
            client.close()
            if not isinstance(error, AccountCheckFailure) and client.account_failure:
                raise AccountCheckFailure(client.account_failure) from None
            raise
        if self.client:
            self.client.close()
        self.actors = actors
        self.client = client
        self.account_failure = None
        self.status = "DISCONNECTED"

    def _wait(self, db, login):
        iteration_login = self.iteration_login
        reason = "官方登录未完成，请重新连接。" if login else "本机原生角色未能就绪，请检查 Codex 连接。"
        failure = "LOGIN_FAILED" if login else "CONNECTION_UNAVAILABLE"
        try:
            if login:
                try:
                    login.complete()
                except TimeoutError:
                    reason = "官方登录已超时，请重新连接并在 5 分钟内完成。"
                    failure = "LOGIN_TIMEOUT"
                    raise
                finally:
                    self.status = "CONNECTING"
                    self.login = None
                    self._login_window = None
                    login.close()
                reason = "官方登录已返回，本机原生角色未能就绪，请重新连接。"
                failure = "CONNECTION_UNAVAILABLE"
            if iteration_login:
                require(iteration_login == self.iteration_login and self._login_only(db, get(db, "planning_cases", self.pid)),
                        "old iteration changed", 403)
                self._require_profile()
                self.status = "PROFILE_READY"
                return
            self._open(db)
        except AccountCheckFailure as error:
            self._account_failed(error.reason, ACCOUNT_REASONS.get(error.reason, reason))
        except Exception:
            # Never send raw CLI diagnostics, identity details or login URLs to the project API.
            self._account_failed(failure, reason)

    def login_target(self, db, handle, window):
        with serialized(self):
            state = get(db, "planning_cases", self.pid)
            require_local(db, self.pid)
            login = self.login
            if state["stage"] == "REVIEW_PLAN":
                native_renewal.checkpoint(db, self, state)
            if state["stage"] == "ACTIVE" and not self._login_only(db, state):
                native_reconnect.checkpoint(db, self, state)
            require(not self.closed and self.status == "SIGN_IN_BROWSER" and login
                    and window is not None and window == self._login_window
                    and state["stage"] in ("SCOPING", "REVIEW_PLAN", "ACTIVE") and not state["revoked"]
                    and get(db, "settings", INSTANCE)["instance"] == self.instance,
                    "登录入口已失效。", 403)
            target = login.target(handle)
            self._login_window = None
            return target

    def close(self):
        if self.closed:
            return
        self.closed = True
        if login := self.login:
            login.close()
        if self.client:
            self.client.close()

    def act(self, db, command, consent_sha, *, window=None, on_verified=None):
        from services.control_plane.workbench_owner import _PROMPT
        with serialized(self):
            require(_PROMPT.acquire(blocking=False), "owner confirmation already pending")
            try:
                state = get(db, "planning_cases", self.pid)
                require_local(db, self.pid)
                login_only = command.action == "connect" and self._login_only(db, state)
                require(planning._enabled() and not state["revoked"] and (state["engineering"].get("source") or login_only)
                        and get(db, "settings", INSTANCE)["instance"] == self.instance,
                        "not an active local registration", 403)
                if command.action == "stop_temporary":
                    from .native_seats import stop
                    return stop(db, self, command.digest, consent_sha)
                if command.action in ("resume_orders", "resume_orders_temporary"):
                    require(self.live() and state["stage"] == "ACTIVE", "no returned order", 403)
                    return native_reconnect.accept(db, self, command.digest, consent_sha,
                                                   temporary=command.action == "resume_orders_temporary",
                                                   on_verified=on_verified)
                if command.action == "resume_unlimited":
                    require(self.live() and state["engineering"].get("succession"), "no planning checkpoint", 403)
                    return native_renewal.accept(db, self, command.digest, consent_sha, on_verified=on_verified)
                if command.action == "succeed":
                    require(self.live() and self._bound_roster(db), "no connected native channel", 403)
                    return accept(db, self.pid, self.build, self.instance, self.actors, command.digest, consent_sha,
                                  connected=lambda: self.live() and self._bound_roster(db),
                                  confirm_seats=lambda: native_admission.confirmed(self), launch_ref=self.launch_ref,
                                  on_verified=on_verified, driver=native_admission.controller_driver(self))
                shown = self.view(db)
                require(shown["can_connect"] and command.digest == shown["digest"], "refresh the native connection")
                require(window is not None, "请从发起连接的本机工作台继续。", 403)
                status = self._profile_status()
                require(self.view(db) == shown, "connection changed during status check")
                if self.client:
                    self.client.close()
                    self.client = None
                resuming_iteration = shown.get("orders_pending") and state["engineering"].get("iteration")
                stale = ((login_only or resuming_iteration) and self.account_status == AccountStatus.CACHED_CHATGPT
                         and self.account_failure == "SIGN_IN_REQUIRED")
                self.account_status = status
                if status in (AccountStatus.OTHER_AUTH, AccountStatus.UNAVAILABLE):
                    return self._account_failed(PROFILE_FAILURES[status])
                self.account_failure = None
                if status == AccountStatus.NOT_SIGNED_IN or stale:
                    self.login = BrowserLogin(self.desktop)
                    self._login_window = window
                self.status = "SIGN_IN_BROWSER" if self.login else "CONNECTING"
                response = {"status": self.status, "account": self.account_view()}
                if self.login:
                    response["open"] = self.login.window
                    response["attempt"] = self.login.attempt
                Thread(target=self._wait, args=(db, self.login), daemon=True).start()
                return response
            except (OSError, subprocess.TimeoutExpired, TimeoutError):
                raise HTTPException(503, "official Codex connection unavailable") from None
            finally:
                _PROMPT.release()
