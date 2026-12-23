"""Synthetic rc.5-shaped anonymous stdin/stdout child for offline failure classification."""
import json
import sys
import time

case = sys.argv[1]
mid="b82df7cb-f342-41f3-8771-23bc25d42886"
def out(**fields):
    print(json.dumps({"jsonrpc":"2.0",**fields}),flush=True)
def event(n,k,data):
    out(method="session.event",params={"sessionId":sid,"event":{"seq":n,"type":k,"data":data}})

for line in sys.stdin:
    f=json.loads(line); sid=f["params"]["sessionId"]
    if f["method"] == "session/prompt":
        if case=="before-ack-eof":
            break
        out(id=f["id"],result={"messageId":mid})
    elif f["method"]=="session/wait":
        out(method="session.status",params={"sessionId":sid,"status":"running"})
        event(29,"agent/inbox/spliced",{})
        event(30,"turn/start",{"turn":3})
        event(31,"agent/inbox/spliced",{})
        event(32,"step/start",{"turn":3,"step":1})
        event(33,"user/message",{"role":"user","source":{"kind":"user"},"id":mid,"content":"PRIVATE_TEST_CONTENT"})
        if case=="happy":
            event(34,"assistant/message",{"turn":3,"step":1,"usage":{"inputTokens":22,"outputTokens":7},
                "message":{"role":"assistant","content":[{"type":"text","text":'{"sample":"PRIVATE_TEST_CONTENT"}'}]}})
            event(35,"turn/end",{"turn":3,"reason":{"kind":"completed"}})
            out(method="session.status",params={"sessionId":sid,"status":"idle"})
            out(id=f["id"],result={})
            continue
        if case=="eof":
            break
        if case=="wait-error":
            out(id=f["id"],error={"code":-32000,"message":"PRIVATE_TEST_CONTENT"}); continue
        if case=="provider-reported-error":
            event(34,"turn/end",{"turn":3,"reason":{"kind":"error","error":{"message":"PRIVATE_TEST_CONTENT"}}}); continue
        if case=="deadline":
            time.sleep(5); break
        if case=="correlation":
            out(id=f["id"]+1,result={}); continue
        if case=="wrong-seat":
            sid="other";event(34,"step/end",{});continue
        if case=="frame":
            print("PRIVATE_TEST_CONTENT-no-json",flush=True);continue
        if case=="seq-gap":
            event(35,"step/end",{});continue
        raise RuntimeError("unexpected fixture")
