"""One bound driver on the private desktop pipe. A stored mode alone cannot start a turn."""
from datetime import datetime
import sqlite3
from threading import Lock
from typing import Literal

from fastapi import HTTPException

from packages.contracts.schemas import now
from . import native_dispatch, native_execution, native_planning, native_receipt, native_reconnect, planning
from .host_common import fingerprint, get, locked
from .planning import require
from .planning.contracts import Cap, Form


class Control(Form):
    action: Literal["pause", "resume"]
    control: Cap


def _scope(state, team):
    work = state["engineering"]
    return fingerprint([team.pid, team.build, team.instance, team.launch_ref, team.actors,
                        state["authorization"], work["receipt"], native_reconnect.current(state)["digest"]])


def _control(record):
    return fingerprint([record["id"], record["revision"], record["mode"]])


def _pending(state):
    return any(native_execution._pending(t) for t in state["engineering"].get("execution", []))


def _reconcile(db, state):
    require(not _pending(state), "outstanding execution requires reconciliation")
    native_dispatch.verify_approval(db, state)
    if state["engineering"].get("execution"):
        native_receipt.history(db, state, checkpoint=True)


def view(state, team):
    work = state["engineering"]
    record = work.get("autonomy")
    if not record:
        return None
    driver = getattr(team, "driver", None)
    attached = bool(driver and driver.attached(record))
    status = driver.status if attached else "DETACHED"
    if state["revoked"]:
        status = "REVOKED"
    elif now() >= datetime.fromisoformat(state["spec"]["expires_at"]):
        status = "EXPIRED"
    elif _pending(state) and not (attached and driver.in_turn):
        from .native_parallel import held
        if not (attached and driver.status in ("RUNNING", "WAITING") and held(state)):
            status = "RECONCILE"
    elif record["mode"] == "PAUSED":
        status = "PAUSED"
    ledger = work.get("execution", [])
    return {"id": record["id"], "status": status, "control": _control(record),
            "waiting": driver.waiting if attached and status == "WAITING" else [],
            "attached": attached, "in_flight": bool(attached and driver.in_turn and ledger and ledger[-1]["status"] == "RESERVED"),
            "pending_orders": [t.get("task") for t in ledger if native_execution._pending(t)],
            "calls": len(ledger) - record["start_index"]}


def _store(db, state, record, source):
    state["engineering"]["autonomy"] = record
    planning.persist(db, state, "WORKBENCH_UPDATED", operation="dispatch_control",
                     source=source, mode=record["mode"], receipt=fingerprint(record))


def start(db, state, team, key):
    driver = getattr(team, "driver", None)
    require(driver and key, "managed private desktop and current ticket required", 403)
    native_dispatch.active(db, state)
    scope = _scope(state, team)
    run_id = fingerprint([scope, key])
    work = state["engineering"]
    if prior := work.get("autonomy"):
        if prior["id"] == run_id:
            return view(state, team)
        require(prior["scope"] != scope and prior["mode"] != "PAUSED", "already managed")
    require(key == native_dispatch.ticket(state), "stale dispatch request")
    _reconcile(db, state)
    record = dict(id=run_id, scope=scope, revision=0, mode="RUNNING", started_at=now().isoformat(),
                  start_index=len(work.get("execution", [])))
    with db.transaction():
        locked(db)
        require(get(db, "planning_cases", team.pid)["version"] == state["version"], "order changed")
        native_dispatch.active(db, state)
        _store(db, state, record, "ROOT")
    driver.bind(db, record)
    return view(state, team)


def control(db, team, action, key, *, owner=None):
    """Pause may race a turn. Resume requires the caller to hold the native command guard."""
    driver = getattr(team, "driver", None)
    require(driver and key and action in ("pause", "resume"), "managed desktop required", 403)
    source = "OWNER" if owner else "ROOT"
    if action == "resume":
        verified = native_planning.verify(db, team)
        _reconcile(db, verified)
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", team.pid)
        if owner:
            require(owner(state), "verify the project window", 403)
        record = state["engineering"].get("autonomy")
        require(record and driver.attached(record) and record["scope"] == _scope(state, team),
                "original dispatcher required", 403)
        if record.get("last") == [action, key, source]:
            return view(state, team)
        require(key == _control(record), "stale dispatch control")
        if action == "resume":
            require(record["mode"] == "PAUSED" and (owner or record["last"][2] != "OWNER"),
                    "owner pause requires owner resume", 403)
            require(state["version"] == verified["version"], "order changed")
            native_dispatch.active(db, state)
            record["resume_index"] = len(state["engineering"].get("execution", []))
        else:
            require(record["mode"] == "RUNNING", "already paused")
        record.update(mode="PAUSED" if action == "pause" else "RUNNING",
                      revision=record["revision"] + 1, last=[action, key, source])
        _store(db, state, record, source)
    driver.status = record["mode"]
    driver.waiting = []
    return view(state, team)


class Driver:
    """Ticks run serially on the serving thread, never on an HTTP read or a detached worker."""

    def __init__(self, team):
        self.team = team
        self.boundary = Lock()
        self.db = self.scope = self.client = self.run_id = self.last_tick = self.wait_version = None
        self.status = "DETACHED"
        self.in_turn = False
        self.waiting = []

    def bind(self, db, record):
        self.db, self.scope = db, record["scope"]
        self.run_id = record["id"]
        self.client = self.team.client
        self.status = record["mode"]
        self.last_tick = self.wait_version = None
        self.waiting = []

    def after_reconcile(self, state, ticket):
        # Only a successful original-request settlement may wake this run. This is
        # an in-memory scheduling hint, not a model call, re-claim, scope grant or resume.
        record = state["engineering"].get("autonomy")
        dispatch = ticket.get("dispatch", {})
        if (self.status != "RECONCILE" or not record or record["mode"] != "RUNNING"
                or not self.attached(record) or record["scope"] != _scope(state, self.team)
                or dispatch.get("run") != record["id"] or dispatch.get("approval") != state["engineering"]["receipt"]["digest"]
                or planning.denial(self.db,state)):
            return
        from .native_parallel import held
        pending = held(state)
        if pending is None or (pending and not callable(getattr(self.client, "turn_many", None))):
            return
        self.last_tick = self.wait_version = None   # Full verification before the next native turn.
        self.status = "RUNNING"

    def restore(self, db):
        # Called only after native_checkpoint.restore proves the same live transport and exact state.
        state = get(db, "planning_cases", self.team.pid)
        record = state["engineering"].get("autonomy")
        if record and record["scope"] == _scope(state, self.team):
            self.bind(db, record)

    def attached(self, record):
        return bool(self.run_id == record["id"] and self.scope == record["scope"] and not self.team.closed
                    and self.client is self.team.client and self.client)

    @property
    def delay(self):
        return 0.35 if self.status == "RUNNING" else 2.0

    def tick(self):
        from .native_team import serialized
        if not self.run_id or self.status in ("PAUSED", "RECONCILE", "COMPLETED", "DETACHED", "NEEDS_ATTENTION",
                                               "REVOKED", "EXPIRED", "SUPERSEDED"):
            return
        if not self.boundary.acquire(blocking=False):
            return
        entered = False
        try:
            with serialized(self.team):
                entered = True
                self._step(self.db)
        except (OSError, sqlite3.Error):
            self.status = "WAITING_ENVIRONMENT"
        except (HTTPException, ValueError, KeyError, TypeError):
            if entered:
                self.status = "NEEDS_ATTENTION"
        finally:
            self.in_turn = False
            self.boundary.release()

    def _step(self, db):
        team = self.team
        state = get(db, "planning_cases", team.pid)
        record = state["engineering"].get("autonomy")
        if not record or not self.attached(record) or record["scope"] != _scope(state, team):
            self.status = "DETACHED"
            return
        if record["mode"] == "PAUSED":
            self.status = "PAUSED"
            return
        from . import native_parallel
        held = native_parallel.held(state)
        if held is None or (held and not callable(getattr(team.client,"turn_many",None))):
            self.status = "RECONCILE"
            return
        if get(db, "projects", team.pid)["status"] == "COMPLETED":
            self.status = "COMPLETED"
            return
        if reason := planning.denial(db, state):
            self.status = reason
            return
        if not team.live():
            self.status = "WAITING_ENVIRONMENT"
            return
        current = now()
        gap = (current - self.last_tick).total_seconds() if self.last_tick else None
        recover = gap is None or not 0 <= gap < 30 or self.status not in ("RUNNING", "WAITING")
        self.last_tick = current
        if not recover and self.status == "WAITING" and self.wait_version == state["version"]:
            return
        verified = native_planning.verify(db, team)
        require(verified["version"] == state["version"], "dispatch changed during verification")
        if recover:
            if held:
                native_dispatch.verify_approval(db, verified)
                native_receipt.history(db, verified)
            else:
                _reconcile(db, verified)
        self.status = "RUNNING"
        self.in_turn = True
        result = native_dispatch.advance(db, verified, team, native_dispatch.ticket(verified), run=self.run_id)
        self.last_tick = now()
        if result["status"] == "WAITING":
            self.status, self.waiting = "WAITING", result["waiting"]
            self.wait_version = state["version"]
        elif result["status"] == "NOT_STARTED":
            self.status = "NEEDS_ATTENTION"
        elif native_execution._pending(result):
            current = get(db, "planning_cases", team.pid)
            # Re-evaluate independent original orders on the next tick. Never retry the held seat.
            self.status = "RUNNING" if native_parallel.held(current) else "RECONCILE"
