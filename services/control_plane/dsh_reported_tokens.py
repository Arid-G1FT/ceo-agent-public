"""Additional host-reported fields are optional. They are not a provider invoice."""
from .host_common import fingerprint
from .planning import require

OPTIONAL={"totalTokens":"reported_total","cacheReadTokens":"cache_read","cacheWriteTokens":"cache_write"}


def host_counts(raw):
    if not isinstance(raw,dict) or any(type(raw.get(k)) is not int or raw[k]<0 for k in ("inputTokens","outputTokens")):
        return None
    if any(k in raw and (type(raw[k]) is not int or raw[k]<0) for k in OPTIONAL):
        return None
    return {"status":"OBSERVED","input_tokens":raw["inputTokens"],"output_tokens":raw["outputTokens"],
            **{v:raw[k] for k,v in OPTIONAL.items() if k in raw}}


def detail(key,counts):
    return (key,counts["input_tokens"],counts["output_tokens"],*(counts.get(k) for k in OPTIONAL.values()))


def ledger(steps,details):
    if not details:
        return {"schema":"dsh-assistant-message-usage/v1","coverage":"NOT_COLLECTED","reported_total":None}
    require(type(details) is tuple and len(details)==len(steps),"unbound reported native steps",409)
    out=[]
    for s,d in zip(steps,details,strict=True):
        require(type(d) is tuple and len(d)==6 and d[:3]==s and
                all(x is None or (type(x) is int and x>=0) for x in d[3:]),"wrong reported step or count",409)
        out.append(dict(step=fingerprint(s[0]),input=s[1],output=s[2],**dict(zip(OPTIONAL.values(),d[3:],strict=True))))
    totals=[e["reported_total"] for e in out if e["reported_total"] is not None]
    return dict(schema="dsh-assistant-message-usage/v1",coverage="COMPLETE" if len(totals)==len(out) else "PARTIAL" if totals else "NOT_REPORTED",
                reported_total=sum(totals) if len(totals)==len(out) else None,steps=out)
