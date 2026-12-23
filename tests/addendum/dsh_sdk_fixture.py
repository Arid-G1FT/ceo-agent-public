"""Synthetic stdio fixture. No vendor login, network calls, real model or production files."""
import json
import sys

seq = 0
sid = None
case = "happy"


def out(**k):
    print(json.dumps({"jsonrpc": "2.0", **k}), flush=True)


def event(kind, payload, who=None):
    global seq
    seq += 1
    out(method="session.event", params={"sessionId": who or sid, "event": {
        "seq": seq, "time": 0, "type": kind, "data": payload}})


for line in sys.stdin:
    frame = json.loads(line)
    ident, method, p = (frame[k] for k in ("id", "method", "params"))
    if method == "initialize":
        case = p["provider"]
        assert p["reasoningEffort"] == "max"
        result = {"serverInfo": {"name": "deepseek-harness-sdk-runtime", "version": "0.0.1"}}
    elif method == "session/working-directory/get":
        sid = p["sessionId"]
        result = {"cwd": "."}
    elif method == "session/query":
        for kind, item, val in [("permission/preset", "preset", "read-only"),
                                ("sandbox/mode", "mode", "read-only"), ("approval/policy", "policy", "ask")]:
            event(kind, {item: val})
        result = {"kind": "command", "execution": {}}
    elif method == "session/prompt":
        out(method="session.status", params={"sessionId": sid, "status": "running"})
        event("user/message", {"id": "other" if case == "wrong-message-id" else "host-message-id", "role": "user", "source": {"kind": "user"}})
        event("user/message", {"id": "internal", "role": "user", "source": {
            "kind": "runtime-context", "form": "snapshot", "sections": [{"name":"working-directory:current"}]}})
        event("turn/start", {"turn": 1})
        event("request/context", {"provider": case, "model": "other" if case == "wrong-model" else "model"})
        event("request/header", {"header": {"config": {"provider": case, "model": "model",
                         "reasoningEffort": "none" if case == "wrong-effort" else "max"}}})
        if case == "peer":
            event("request/context", {}, "unrelated-session")
        if case == "approval":
            out(id=101, method="approval/request", params={"sessionId": sid, "toolName": "test"})
        if case == "mode-change":
            event("sandbox/mode", {"mode": "workspace-write"})
        if case == "eof":
            break
        if case != "no-actual-message":
            event("assistant/message", {"turn": 1, "message": {"fake-role": "owner"},
                  "usage": None if case == "no-usage" else {"inputTokens": 4, "outputTokens": 2}})
        if case != "no-terminal":
            event("turn/end", {"turn": 2 if case == "wrong-turn" else 1, "reason": {"kind": "completed"}})
        out(method="session.status", params={"sessionId": sid, "status": "idle"})
        result = {"messageId": "host-message-id"}
    elif method == "session/wait":
        result = {}
    else:
        out(id=ident, error={"code": 1})
        continue
    out(id=ident, result=result)
