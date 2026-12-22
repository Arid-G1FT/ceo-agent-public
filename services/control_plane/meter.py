"""Trusted operator attestations and the existing single-user provider budget."""
from datetime import datetime

from fastapi import HTTPException
from pydantic import Field, ValidationError

from packages.contracts.schemas import new_id, now
from packages.contracts.v2 import Contract
from services.control_plane import host_common as host


class Meter(Contract):
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    single_request: bool = Field(strict=True)
    cash_limit_cny: int = Field(strict=True, ge=0, le=0)
    max_tokens: int = Field(strict=True, gt=0, le=120000)


def validate(value):
    try:
        kind = WindowProof if isinstance(value, dict) and "window_id" in value else Meter
        proof = kind.model_validate(value)
    except ValidationError:
        raise HTTPException(403, "bounded, no-charge provider evidence required") from None
    if not proof.single_request:
        raise HTTPException(403, "unbounded internal requests unsupported")
    return proof.model_dump()


def reserve(aid, label, tokens, *, active_siblings=None):
    from adapters.executors.kimi_code import provider
    try:
        return provider.reserve_managed(aid, label, tokens, active_siblings=active_siblings)
    except (provider.ProviderError, OSError, ValueError, KeyError):
        raise HTTPException(429, "shared ledger unavailable, pending or exhausted") from None


def reconcile(row, measured, billed_micros, receipt, *, db=None):
    if "window_id" in row:
        return settle_window(db, row, measured, billed_micros, receipt)
    from adapters.executors.kimi_code import provider
    if (type(billed_micros) is not int or billed_micros != 0 or measured.status != "OBSERVED"
            or not isinstance(receipt, str) or not receipt.strip()):
        raise HTTPException(409, "confirmed zero cost and observed usage required")
    host.reject_secret([measured.model_dump(), receipt])
    total = measured.input_tokens + measured.output_tokens
    if total > row["reserved_tokens"]:
        raise HTTPException(409, "usage exceeds reservation, retain hold for operator investigation")
    try:
        provider.settle(row["budget_receipt"], row["reserved_tokens"], tokens=total, usage_status="AUDITED",
                        status="SETTLED", provider_receipt=receipt, billed_micros=0)
    except (provider.ProviderError, StopIteration, KeyError, ValueError, OSError):
        raise HTTPException(409, "shared ledger receipt unavailable or inconsistent") from None


# An isolated project can use an owner-approved external wallet. This entry point is
# local to the operator. No model, host command or HTTP route can open a window.
_WINDOW = "operator:funding-window"
# A native run with no cleanup confirmation may still be active, even after invoicing.
_IN_FLIGHT = ("RESERVED", "UNAVAILABLE")


class WindowProof(Contract):
    window_id: str = Field(min_length=1)
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    single_request: bool = Field(strict=True)
    max_tokens: int = Field(strict=True, gt=0, le=120000)


class Baseline(Contract):
    requests: int = Field(strict=True, ge=0)
    tokens: int = Field(strict=True, ge=0)
    held: int = Field(strict=True, ge=0, le=0)
    books_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def open_window(db, pid, *, routes, expires, requests, tokens, max_tokens, evidence_sha256, prior, prepaid_limit_micros):
    """One campaign per isolated ledger. The relay must be prepaid, with no overdraft or top-up."""
    from services.control_plane.routing import Route
    try:
        baseline = Baseline.model_validate(prior).model_dump()
        approved = [Route.model_validate(r).model_dump() for r in routes]
        proof = WindowProof(window_id=new_id(), evidence_sha256=evidence_sha256, single_request=True,
                            max_tokens=max_tokens).model_dump()
    except ValidationError:
        raise HTTPException(403, "invalid funding evidence or unsettled history") from None
    if (not approved or any(r["provider"] not in ("openai", "anthropic", "google") for r in approved)
            or any(type(n) is not int or n <= 0 for n in (requests, tokens, prepaid_limit_micros))
            or tokens < max_tokens or expires.tzinfo is None or expires <= now()):
        raise HTTPException(403, "bounded, approved provider window required")
    host.reject_secret(approved)
    with db.transaction():
        host.locked(db)
        host.get(db, "projects", pid)
        if db.list("settings", "setting_id", _WINDOW):
            raise HTTPException(409, "existing campaign cannot be replaced or reset")
        record = dict(setting_id=_WINDOW, project_id=pid, expires_at=expires.isoformat(), enabled=True,
                      routes=approved, proof=proof, prior=baseline, requests=requests, tokens=tokens,
                      prepaid_limit_micros=prepaid_limit_micros, cash_reserved_micros=prepaid_limit_micros)
        db.insert("settings", record)
        host.emit(db, pid, "PROVIDER_WINDOW_OPENED", record)
    return proof


def window(db, pid, proof, routes):
    if "window_id" not in proof:
        return None
    rows = db.list("settings", "setting_id", _WINDOW)
    if (not rows or rows[0]["proof"] != proof or rows[0]["project_id"] != pid or not rows[0]["enabled"]
            or datetime.fromisoformat(rows[0]["expires_at"]) <= now()
            or not all(r in rows[0]["routes"] for r in routes)):
        raise HTTPException(403, "provider window expired, revoked or out of scope")
    return rows[0]


def replace_model(db, pid, proof, route, model, *, evidence_sha256):
    """Operator-only substitution within one funding source. Keep the ledger and all ceilings."""
    from services.control_plane.routing import Route
    current = validate(proof)
    if "window_id" not in current or not isinstance(model, str) or not model.strip() or model != model.strip():
        raise HTTPException(403, "explicit funded model change required")
    try:
        old = Route.model_validate(route).model_dump()
        new = Route(provider=old["provider"], model=model).model_dump()
        updated = WindowProof(**{**current, "evidence_sha256": evidence_sha256}).model_dump()
    except ValidationError:
        raise HTTPException(403, "invalid route change or evidence") from None
    host.reject_secret(new)
    with db.transaction():
        host.locked(db)
        grant = window(db, pid, current, [old])
        if (updated == current or new in grant["routes"] or grant["routes"].count(old) != 1
                or any(r["status"] in _IN_FLIGHT for r in charges(db, grant))):
            raise HTTPException(409, "distinct evidence, idle window and unique route required")
        routes = [new if r == old else r for r in grant["routes"]]
        # Bind the successor to its predecessor, even if the operator later returns to the original model.
        change = {"before": old, "after": new, "prior_proof": current, "approval_sha256": evidence_sha256}
        updated["evidence_sha256"] = host.fingerprint(change)
        db.update("settings", _WINDOW, {"proof": updated, "routes": routes})
        host.emit(db, pid, "PROVIDER_MODEL_REPLACED", {**change, "proof": updated})
    return updated


def close_window(db, proof):
    with db.transaction():
        host.locked(db)
        grant = host.get(db, "settings", _WINDOW)
        if grant["proof"] != proof:
            raise HTTPException(403, "wrong operator window")
        db.update("settings", _WINDOW, {"enabled": False})
        host.emit(db, grant["project_id"], "PROVIDER_WINDOW_CLOSED", proof)


def order_charges(work):
    return [*work.get("calls", []), *work.get("native_runs", []), *work.get("deerflow_calls", [])]


def tokens_used(row):
    return row.get("billable_tokens", row.get("tokens", row["reserved_tokens"]))


def reserve_deerflow(db, order, request_id, bound, *, preflight):
    """Check twice. Commit only with the first binding, after the Broker reserves its book."""
    from services.control_plane.routing import totals
    limits = order["responsibility"]["budget_limit"]
    used = totals(db, order)["node_usage"]
    for name, amount in (("requests", 1), ("tokens", bound)):
        if name in limits and (type(limits[name]) is not int or used[name] + amount > limits[name]):
            raise HTTPException(409, "DeerFlow exceeds remaining responsibility budget")
    if preflight:
        return
    aid = order["attempt_id"]
    prior = host.get(db, "host_work_orders", aid).get("deerflow_calls", [])
    entry = {"request_id": request_id, "reserved_tokens": bound}
    db.update("host_work_orders", aid, {"deerflow_calls": [*prior, entry]})


def reconcile_deerflow(db, attempt_id, request_id):
    """Trusted local reconciliation only. Never take the Broker file lock under the Kernel lock."""
    from adapters.executors.kimi_code import provider
    record = provider.project_broker_record(request_id)
    if (not record or record["attempt_id"] != attempt_id or record.get("reconciliation_status") != "SETTLED"
            or type(record.get("tokens")) is not int or record["tokens"] < 0):
        raise HTTPException(409, "confirmed Broker usage for this attempt required")
    with db.transaction():
        host.locked(db)
        rows = host.get(db, "host_work_orders", attempt_id).get("deerflow_calls", [])
        entry = next((r for r in rows if r["request_id"] == request_id), None)
        if (not entry or record["reserved_tokens"] > entry["reserved_tokens"]
                or entry.get("tokens", record["tokens"]) != record["tokens"]):
            raise HTTPException(409, "missing or conflicting DeerFlow node reservation")
        if "tokens" not in entry:
            entry.update(tokens=record["tokens"], receipt_id=record["receipt_id"])
            db.update("host_work_orders", attempt_id, {"deerflow_calls": rows})
        return entry


def charges(db, grant):
    return [r for work in db.list("host_work_orders", "order.project_id", grant["project_id"])
            for r in order_charges(work)
            if r.get("window_id") == grant["proof"]["window_id"]]


def balance(grant, items):
    return grant["prepaid_limit_micros"] - sum(r.get("billed_micros") or 0 for r in items
                                                 if r["funding"] == "PREPAID_CNY")


def reserve_order(db, order, label, row, proof, route, *, active_siblings=None):
    """Called inside the locked work-order transaction. The row itself is the durable reservation."""
    grant = window(db, order["project_id"], proof, [route])
    tokens = row["reserved_tokens"]
    if not grant:
        row["budget_receipt"] = reserve(order["attempt_id"], label, tokens, active_siblings=active_siblings)
        return
    items = charges(db, grant)
    used = sum(tokens_used(r) for r in items)
    if (len(items) >= grant["requests"] or used + tokens > grant["tokens"] or tokens > proof["max_tokens"]
            or any(r["status"] in ("OVER_LIMIT", "MISMATCH") for r in items)):
        raise HTTPException(429, "operator allowance held or exhausted")
    direct = route["provider"] == "openai"
    funding = "DIRECT_USD" if direct else "PREPAID_CNY"
    # A DSH parallel grant is independent of the currency of either call.
    serial_dsh = "call_id" in row and not order["task_input"]["routing_policy"].get("parallel")
    if any(r["status"] in _IN_FLIGHT and (serial_dsh or "call_id" in r
           and r["budget_receipt"] not in (active_siblings or {})) for r in items):
        raise HTTPException(429, "concurrent call not authorized")
    # This is one externally capped, non-replenishable pool reserved at window
    # opening. An invoice reduces its upper bound, never grants fresh credit.
    remaining = balance(grant, items)
    if ((not direct and (remaining <= 0 or grant.get("cash_reserved_micros") != grant["prepaid_limit_micros"])) or any(
            r["funding"] == funding
            and (r["cost_status"] == "PENDING" and r["status"] not in _IN_FLIGHT
                 and r.get("usage", {}).get("status") != "OBSERVED"
                 or r["status"] in _IN_FLIGHT and (not direct or r["budget_receipt"] not in (active_siblings or {})))
            for r in items)):
        raise HTTPException(429, "shared funding channel held or exhausted")
    row.update(window_id=proof["window_id"], funding=funding, budget_receipt=new_id().replace("-", ""))
    if not direct:
        row["prepaid_pool_id"] = proof["window_id"]


def settle_window(db, row, measured, billed_micros, receipt):
    grant = host.get(db, "settings", _WINDOW)
    items = charges(db, grant)
    if (grant["proof"]["window_id"] != row["window_id"] or type(billed_micros) is not int or billed_micros < 0
            or not isinstance(receipt, str) or not receipt or receipt != receipt.strip()
            or any(r.get("provider_receipt") == receipt for r in items)
            or row["funding"] == "PREPAID_CNY" and billed_micros > balance(grant, items)
            or measured.status != "OBSERVED" or measured.input_tokens + measured.output_tokens > row["reserved_tokens"]):
        raise HTTPException(409, "unverified or conflicting external receipt")
    host.reject_secret([measured.model_dump(), receipt])
