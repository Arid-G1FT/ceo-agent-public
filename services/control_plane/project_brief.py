"""Read-only, bounded-to-this-round projection. No DB query, provider call or raw payload."""
from collections import Counter, defaultdict
from datetime import datetime


def instant(value):
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return d.timestamp() if d.utcoffset() is not None else None
    except (AttributeError, OverflowError, OSError, ValueError):
        return None


def activity(spans):
    """Count DISTINCT workers active over half-open intervals, not reservations waiting."""
    changes = defaultdict(Counter)
    for start, end, actor in spans:
        changes[start][actor] += 1
        changes[end][actor] -= 1
    peak, union, integral, previous = 0, 0., 0., None
    active = Counter()
    for at, delta in sorted(changes.items()):
        if previous is not None and active:
            dt = at - previous
            union += dt
            integral += dt * len(active)
            peak = max(peak, len(active))
        active += delta
        previous = at
    return {"worker_peak": peak or None, "worker_union_seconds": round(union, 6) if union else None,
            "worker_mean_active": round(integral / union, 6) if union else None}


def quantity(value):
    return type(value) is int and value >= 0


def measure(ledger, orders):
    """Only receipts explicitly bound to orders in this board may be attributed.

    Reservation-to-settlement is host call occupancy, never pure model inference.
    Missing ends and unknown metering stay unknown. No data is opened or re-bound.
    """
    by_id = {o["task_id"]: o for o in orders}
    detail = {k: {"calls": 0, "known_input": None, "known_output": None, "unknown_calls": 0,
                  "unknown_reserve": 0, "reserve_unreported": 0, "untimed": 0,
                  "rejected": 0, "first": None, "last": None} for k in by_id}
    seen, conflicts, slots = {}, set(), []
    unbound = bad = 0
    for entry in ledger:
        key = entry.get("key")
        if not isinstance(key, str) or not key:
            bad += 1
        elif key not in seen:
            seen[key] = entry
        elif seen[key] != entry:
            conflicts.add(key)
    for key, entry in seen.items():
        if key in conflicts:
            continue
        tid = entry.get("task")
        if tid not in by_id:
            unbound += 1
            continue
        row = detail[tid]
        order = by_id[tid]
        row["calls"] += 1
        row["rejected"] += entry.get("status") == "REJECTED"
        source = entry.get("usage") or {}
        if (entry.get("conflict") or source.get("status") != "OBSERVED" or
                not quantity(source.get("input_tokens")) or not quantity(source.get("output_tokens"))):
            row["unknown_calls"] += 1
            if quantity(entry.get("reserved")):
                row["unknown_reserve"] += entry["reserved"]
            else:
                row["reserve_unreported"] += 1
        else:
            row["known_input"] = (row["known_input"] or 0) + source["input_tokens"]
            row["known_output"] = (row["known_output"] or 0) + source["output_tokens"]
        begin, end = instant(entry.get("at")), instant(entry.get("settled_at"))
        if begin is None or end is None or end <= begin:
            row["untimed"] += 1
        else:
            row["first"] = begin if row["first"] is None else min(begin, row["first"])
            row["last"] = end if row["last"] is None else max(end, row["last"])
            if order.get("kind") == "worker" and order.get("receiver") == entry.get("actor") and entry.get("actor"):
                slots.append((begin, end, entry["actor"]))
    return {"orders": detail, "unbound_calls": unbound, "unidentified": bad, "conflicts": len(conflicts),
            **activity(slots)}
