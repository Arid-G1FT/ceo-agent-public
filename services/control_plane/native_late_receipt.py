"""Volatile receipt metadata on the original private broker. No prompts, answer text or provider calls."""
from dataclasses import dataclass
import re
from threading import Lock

from .codex_session import Reply
from .host_common import fingerprint
from .planning import require
from .planning.contracts import ImportedUsage


@dataclass(frozen=True)
class LateTerminal:
    turn: str
    action: str | None
    answer_digest: str
    usage: ImportedUsage


def subject(pid, authorization, sid, ticket):
    """No account identifier or user text in lookup keys; immutable booking binds both."""
    d = ticket["dispatch"]
    return {"seq":d["version"], "request":ticket["key"], "prompt":ticket["prompt"],
            "scope":fingerprint(["native-bank-receipt/1",pid,authorization,d["approval"],d["run"],
                                 d["batch"],d["original_broker"],sid,ticket["actor"],ticket["task"],ticket["attempt"],ticket["key"]])}


def valid_subject(x):
    return (type(x) is dict and x.keys() == {"seq","request","prompt","scope"} and
            type(x["seq"]) is int and x["seq"] >= 0 and type(x["request"]) is str and 0 < len(x["request"]) <= 160
            and all(type(x[f]) is str and re.fullmatch("[0-9a-f]{64}", x[f]) for f in ("prompt","scope")))


class Originals:
    """Bound to ONE original native client reference. At most one short envelope per declared seat."""
    def __init__(self):
        self.latest = {}
        self.lock = Lock()

    def begin(self, calls, subjects):
        require(type(subjects) in (list,tuple) and len(subjects)==len(calls), "invalid receipt bindings", 422)
        with self.lock:
            for (sid,packet), sub in zip(calls,subjects,strict=True):
                require(valid_subject(sub) and sub["prompt"] == fingerprint(packet) and
                        sub["seq"] > self.latest.get(sid,{}).get("subject",{}).get("seq",-1),
                        "duplicate, stale or misbound private request", 409)
            for (sid,_), sub in zip(calls,subjects,strict=True):
                self.latest[sid] = {"subject": dict(sub), "terminal": None}

    def finish(self, validated, subjects):
        from .native_turn_recovery import ACTIONS
        with self.lock:
            for (sid, result), expected in zip(validated, subjects, strict=True):
                slot = self.latest.get(sid)
                # A late completion for a superseded slot never belongs to the newer request.
                if not slot or slot["subject"] != expected or not isinstance(result, Reply):
                    continue
                action = result.answer.get("action") if type(result.answer) is dict else None
                slot["terminal"] = dict(turn=result.turn, usage=result.usage.model_dump(mode="json"),
                    action=action if type(action) is str and action in ACTIONS else None,
                    answer_digest=fingerprint(result.answer))

    def peek(self, sid, sub):
        require(valid_subject(sub), "invalid private request identity", 422)
        with self.lock:
            saved = self.latest.get(sid)
            if not saved or saved["subject"] != sub or saved["terminal"] is None:
                return None
            return {"subject":dict(sub), "seat":sid, "terminal":saved["terminal"]}


def decode(sid, sub, row):
    if row is None:
        return None
    from .native_turn_recovery import ACTIONS
    try:
        require(type(row) is dict and row.keys() == {"subject","seat","terminal"} and
                row["subject"]==sub and row["seat"]==sid, "invalid original broker receipt", 403)
        data = row["terminal"]
        require(type(data) is dict and data.keys()=={"turn","usage","action","answer_digest"} and
                (data["action"] is None or type(data["action"]) is str and data["action"] in ACTIONS) and
                type(data["answer_digest"]) is str and re.fullmatch("[0-9a-f]{64}",data["answer_digest"]) and
                type(data["turn"]) is str and data["turn"], "invalid terminal metadata", 403)
        usage = ImportedUsage.model_validate(data["usage"],strict=True)
        require(usage.ref == "codex:"+data["turn"] and usage.from_dot is None and
                usage.source_ref == (f"codex:{sid}:{data['turn']}" if usage.status=="OBSERVED" else None),
                "wrong native receipt source", 403)
        return LateTerminal(data["turn"],data["action"],data["answer_digest"],usage)
    except (KeyError, TypeError, ValueError):
        raise OSError("malformed original broker receipt") from None
