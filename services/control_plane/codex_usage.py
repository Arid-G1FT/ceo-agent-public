"""Check Codex thread counters without treating a repeated snapshot as another model call."""
from services.control_plane.planning.contracts import ImportedUsage


def _pair(data):
    inputs, outputs, total = (data[k] for k in ("inputTokens", "outputTokens", "totalTokens"))
    if not all(type(v) is int and v >= 0 for v in (inputs, outputs, total)) or inputs + outputs != total:
        raise ValueError("invalid usage counters")
    return inputs, outputs


class TurnUsage:
    """Serial, in-memory snapshots per native thread. Only finish on a matching terminal notification."""

    def __init__(self, previous):
        self.snapshot = previous
        self.seen = self.counted = self.invalid = False
        self.inputs = self.outputs = 0

    def update(self, report):
        try:
            last = _pair(report["last"])
            total = _pair(report["total"]) if "total" in report else None
            if not any(last):
                raise ValueError("no new usage")
            if total is not None:
                if any(v < d for v, d in zip(total, last)):
                    raise ValueError("invalid thread total")
                if self.snapshot == (total, last):
                    self.seen = True
                    return
            if self.snapshot:
                previous, _ = self.snapshot
                if total is None or total == previous or any(v < p for v, p in zip(total, previous)):
                    raise ValueError("missing, conflicting or stale counter")
                if tuple(v - p for v, p in zip(total, previous)) != last:
                    # Keep this newer watermark, but the gap cannot be charged to this turn.
                    self.invalid = True
            elif self.seen:
                # A lone legacy 'last' is not enough to authenticate multiple reports.
                self.invalid = True
            self.snapshot = (total, last) if total is not None else None
            self.inputs += last[0]
            self.outputs += last[1]
            self.counted = True
        except (KeyError, TypeError, ValueError):
            self.invalid = True
        self.seen = True

    def finish(self, snapshots, seat, turn):
        if self.seen and not self.counted:
            self.invalid = True
        # Missing or stale updates never clear the last known thread counters.
        if self.snapshot:
            snapshots[seat] = self.snapshot
        ref = f"codex:{turn}"
        if self.invalid or not self.counted:
            return ImportedUsage(ref=ref)
        return ImportedUsage(ref=ref, status="OBSERVED", input_tokens=self.inputs, output_tokens=self.outputs,
                             source_ref=f"codex:{seat}:{turn}")
