"""Opt-in, one-way OTLP + Phoenix v1 REST client. Never imports the Phoenix server."""
import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
from pathlib import Path
from urllib.parse import quote, urlencode

from services.control_plane.host_common import fingerprint
from services.evaluation.kernel import opaque
from services.evaluation.local import GRPC, PORT, request, server
from services.evaluation.suite import NOTICE, corpus, read, save


def iso(us):
    return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=us)).isoformat()


def projection(row):
    return {"case": row.case, "repeat": row.repeat, "project": row.sample.project,
            "context": row.context.model_dump(), "scores": row.scores}


def spans(exp, row, key=None):
    """One root. Execution uses attempts, planning uses direct model receipts."""
    result = []
    key = key or exp.key

    def add(name, start, end, parent="", *, kind="CHAIN", error=False, **fields):
        sid = opaque(row.trace_id, len(result), name)[:16]
        attrs = {"openinference.span.kind": kind, "ceoa.project": row.sample.project,
                 "ceoa.experiment": key, "ceoa.sample": row.case, "ceoa.repeat": row.repeat,
                 **{k: v for k, v in fields.items() if v is not None}}
        result.append({"id": sid, "parent": parent, "name": name, "attributes": attrs,
                       "start": start, "end": end, "error": error})
        return sid

    root = add("sample", row.sample.start_us, row.sample.end_us, error=not row.scores["final_pass"],
               **{"ceoa.strategy": row.context.strategy, "ceoa.dataset": exp.dataset_hash,
                  "ceoa.baseline": row.context.common_baseline, "ceoa.reason": row.context.reason})
    if row.context.cost_owner == "PLANNING":
        # The baseline and blinded panel of judges are shared, never triplicate their tokens.
        for call in row.sample.calls:
            add(call.op, call.start_us, call.end_us, root, kind="LLM", **{
                "llm.model_name": exp.model, "llm.token_count.prompt": call.input_tokens,
                "llm.token_count.completion": call.output_tokens,
                "llm.token_count.total": call.input_tokens + call.output_tokens,
                "ceoa.receipt": opaque(call.ref), "ceoa.billed_micros": call.cash_micros})
        return result
    for a in row.sample.attempts:
        fields = {"ceoa.task": a.task, "ceoa.attempt": a.attempt, "ceoa.ordinal": a.ordinal,
                  "ceoa.status": a.status, "ceoa.original_trace": a.trace,
                  "ceoa.original_review_trace": a.review_trace, "ceoa.billed_micros": a.billed_micros,
                  "ceoa.unsettled": a.unsettled}
        if a.input_tokens is not None:
            fields.update({"llm.token_count.prompt": a.input_tokens, "llm.token_count.completion": a.output_tokens,
                           "llm.token_count.total": a.input_tokens + a.output_tokens})
        parent = add("attempt", a.start_us, a.end_us, root, error=not a.accepted, **fields)
        for step in a.steps:
            add(step.kind, step.at_us, step.at_us, parent, error=step.kind in ("return", "timeout", "cancel"),
                kind={"tool": "TOOL", "model": "LLM"}.get(step.kind, "CHAIN"),
                **{"ceoa.event": step.ref, "ceoa.attempt": a.attempt})
    return result


def otlp(project, traces):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

    packet = ExportTraceServiceRequest()
    resource = packet.resource_spans.add()
    resource.resource.attributes.add(key="openinference.project.name").value.string_value = project
    scope = resource.scope_spans.add()
    scope.scope.name = "ceoa.synthetic"
    for trace, items in traces.items():
        for item in items:
            span = scope.spans.add(trace_id=bytes.fromhex(trace), span_id=bytes.fromhex(item["id"]),
                                   parent_span_id=bytes.fromhex(item["parent"]), name=item["name"],
                                   kind=Span.SPAN_KIND_INTERNAL, start_time_unix_nano=item["start"] * 1000,
                                   end_time_unix_nano=item["end"] * 1000)
            span.status.code = Status.STATUS_CODE_ERROR if item["error"] else Status.STATUS_CODE_OK
            for key, value in item["attributes"].items():
                attr = span.attributes.add(key=key)
                if type(value) is int:
                    attr.value.int_value = value
                else:
                    attr.value.string_value = value
    return packet.SerializeToString()


def _match(condition, name):
    if not condition:
        raise ValueError(f"Phoenix mismatch: {name}")


def _unique(items, key):
    indexed = {key(v): v for v in items}
    _match(len(indexed) == len(items), "duplicate records")
    return indexed


def _pages(api, path):
    cursor = None
    while True:
        result = api(path + "?" + urlencode({"limit": 100, **({"cursor": cursor} if cursor else {})}))
        yield from result["data"]
        cursor = result.get("next_cursor")
        if not cursor:
            break


def _dataset(api):
    suite = corpus()
    digest = fingerprint(suite.model_dump())
    name = f"{suite.version}-{digest[:16]}"
    inputs = [{"case": case.id, "input_hash": fingerprint(case.model_dump())} for case in suite.cases]
    existing = api("/datasets?name=" + name)["data"]
    _match(len(existing) <= 1, "duplicate dataset")
    if existing:
        dataset = existing[0]["id"]
    else:
        dataset = api("/datasets/upload?sync=true", {
            "name": name, "inputs": inputs, "description": NOTICE,
            "metadata": [{"split": case.split, "dataset_hash": digest} for case in suite.cases],
            "splits": [[case.split] for case in suite.cases],
        })["data"]["dataset_id"]
    packet = api(f"/datasets/{dataset}/examples")["data"]
    examples = _unique(packet["examples"], lambda e: e["input"]["case"])
    _match(len(examples) == len(inputs) and all(examples[x["case"]]["input"] == x for x in inputs),
           "dataset contents")
    return dataset, packet["version_id"], {k: v["node_id"] for k, v in examples.items()}


def _experiment(api, exp, dataset, version_id):
    path = f"/datasets/{dataset}/experiments"
    name = f"ceoa-{exp.arm}-{exp.key[:16]}"
    metadata = exp.model_dump(exclude={"rows"})
    items = [item for item in _pages(api, path) if item["name"] == name]
    _match(len(items) <= 1, "duplicate experiment")
    item = items[0] if items else api(path, {"name": name, "metadata": metadata,
                                             "version_id": version_id, "repetitions": exp.repeats})["data"]
    _match(item["metadata"] == metadata and item["dataset_version_id"] == version_id, "experiment configuration")
    return item["id"], item["project_name"]


def verify_span(step, observed):
    _match(observed["status_code"] == ("ERROR" if step["error"] else "OK"), "span status")
    for key in ("start", "end"):
        _match(datetime.fromisoformat(observed[key + "_time"]) == datetime.fromisoformat(iso(step[key])),
               "span time")
    attrs = observed["attributes"]
    tokens = {k for k in attrs if k.startswith("llm.token_count.")}
    tokens.update("llm.token_count." + k for k in attrs.get("llm", {}).get("token_count", {}))
    _match(tokens == {k for k in step["attributes"] if k.startswith("llm.token_count.")}, "token coverage")
    for name, value in step["attributes"].items():
        if name == "openinference.span.kind":
            actual = observed["span_kind"]
        elif name in attrs:
            actual = attrs[name]
        else:
            actual = attrs
            for key in name.split("."):
                actual = actual.get(key) if isinstance(actual, dict) else None
        _match(actual == value, "trace attribute " + name)


def _traces(api, project, exp):
    path = f"/projects/{quote(project, safe='')}/spans?limit=1000"
    key = exp.key
    expected = {row.trace_id: spans(exp, row, key) for row in exp.rows}
    details = {}

    def received():
        result, cursor = [], None
        while True:
            page = api(path + ("&" + urlencode({"cursor": cursor}) if cursor else ""))
            result.extend(page["data"])
            cursor = page.get("next_cursor")
            if not cursor:
                return _unique(result, lambda s: s["context"]["span_id"])

    before = received()
    missing = {trace: [s for s in items if s["id"] not in before] for trace, items in expected.items()}
    if any(missing.values()):
        api("/traces", otlp(project, missing), content_type="application/x-protobuf", raw=True)
    count = sum(map(len, expected.values()))
    deadline = time.monotonic() + 25
    actual = before
    while len(actual) < count and time.monotonic() < deadline:
        time.sleep(0.3)
        actual = received()
    _match(len(actual) == count, "trace count")
    for trace, items in expected.items():
        details[trace] = []
        for step in items:
            obs = actual[step["id"]]
            _match(obs["context"]["trace_id"] == trace and obs["name"] == step["name"]
                   and (obs["parent_id"] or "") == step["parent"], "trace structure")
            verify_span(step, obs)
            details[trace].append({"span": obs["context"]["span_id"], "parent": obs["parent_id"],
                                   "name": obs["name"], "start": obs["start_time"], "end": obs["end_time"],
                                   "counts": {k.split(".")[-1]: v for k, v in obs["attributes"].items()
                                              if k.startswith("llm.token_count.")}})
    return details


def _scores(api, exp, eid, examples, details):
    path = f"/experiments/{eid}"
    by_key = _unique(list(_pages(api, path + "/runs")),
                     lambda r: (r["dataset_example_id"], r["repetition_number"]))
    # Phoenix 23 returns 404 when an experiment exists but has no runs yet.
    previous = _unique(api(path + "/json"), lambda r: r["trace_id"]) if by_key else {}
    for row in exp.rows:
        start, end = iso(row.sample.start_us), iso(row.sample.end_us)
        key = (examples[row.case], row.repeat)
        if key in by_key:
            run = by_key[key]
            _match(run["trace_id"] == row.trace_id and run["output"] == projection(row), "run conflict")
            run_id = run["id"]
        else:
            run_id = api(path + "/runs", {"dataset_example_id": key[0], "repetition_number": key[1],
                                          "trace_id": row.trace_id, "output": projection(row),
                                          "start_time": start, "end_time": end})["data"]["id"]
        existing = {item["name"] for item in previous.get(row.trace_id, {}).get("annotations", [])}
        for name, score in row.scores.items():
            if name in existing:
                continue
            result = {"score": score} if score is not None else {"label": "UNKNOWN"}
            stamp = datetime.now(timezone.utc).isoformat()
            api("/experiment_evaluations", {"experiment_run_id": run_id, "name": name, "annotator_kind": "CODE",
                                            "start_time": stamp, "end_time": stamp, "result": result})
    received = _unique(api(path + "/json"), lambda r: r["trace_id"])
    _match(set(received) == set(details), "experiment-trace link")
    runs = []
    for row in exp.rows:
        obs = received[row.trace_id]
        scores = _unique(obs["annotations"], lambda a: a["name"])
        _match(obs["example_id"] == examples[row.case] and obs["repetition_number"] == row.repeat and
               obs["output"] == projection(row) and not obs["error"], "sample pairing")
        _match(scores.keys() == row.scores.keys(), "missing score")
        for name, value in row.scores.items():
            a = scores[name]
            _match(a["score"] == value and a["annotator_kind"] == "CODE" and not a["error"]
                   and (value is not None or a["label"] == "UNKNOWN"), "annotation")
        runs.append({"case": row.case, "repeat": row.repeat, "trace": obs["trace_id"],
                     "scores": {k: v["score"] for k, v in scores.items()}, "spans": details[row.trace_id],
                     "phoenix_input": obs["prompt_token_count"], "phoenix_output": obs["completion_token_count"]})
    return runs


def _checked(out, study):
    if study:
        from services.evaluation.study import read as read_trial
        return read_trial(out)[0]
    base, candidate, result = read(out)
    _match(result["passed"], "offline proof")
    return [base, candidate]


def publish(out, port, *, read_only=False, study=False):
    experiments = _checked(out, study)

    def api(path, *args, **kwargs):
        if read_only and args:
            raise ValueError("replay needed a write")
        response = request(port, "/v1" + path, *args, **kwargs)
        if "SYNTHETIC_PRIVATE_MARKER" in str(response):
            raise ValueError("privacy sentinel detected")
        return response

    request(port, "/healthz", raw=True)
    dataset, version_id, examples = _dataset(api)
    receipt = {"dataset": dataset, "version_id": version_id, "notice": experiments[0].notice, "experiments": []}
    for exp in experiments:
        eid, project = _experiment(api, exp, dataset, version_id)
        details = _traces(api, project, exp)
        runs = _scores(api, exp, eid, examples, details)
        receipt["experiments"].append({"arm": exp.arm, "id": eid, "project": project,
                                       "key": exp.key, "runs": runs})
    return receipt


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["publish", "prove"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--study", action="store_true", help="Use the anonymized local A/B/C receipts")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--grpc", type=int, default=GRPC)
    parser.add_argument("--directory", type=Path, default=Path(".tmp/phoenix23"))
    args = parser.parse_args()
    out, port = args.out.resolve(), args.port
    if args.action == "prove":
        try:
            request(port, "/healthz", raw=True)
        except ConnectionRefusedError:
            _checked(out, args.study)
            print("disconnected, offline proof retained", flush=True)
        else:
            raise ValueError("prove requires an unused port")
        with server(args.directory, port, args.grpc) as health:
            proof = publish(out, port, study=args.study)
            _match(proof == publish(out, port, read_only=True, study=args.study), "duplicate replay")
        with server(args.directory, port, args.grpc) as restarted:
            _match(proof == publish(out, port, read_only=True, study=args.study), "recovery")
        proof.update(health=health, restarted=restarted, replay="identical", disconnected="verified")
    else:
        proof = publish(out, port, study=args.study)
    proof["packages"] = {p: version(p) for p in (
        "arize-phoenix", "arize-phoenix-client", "arize-phoenix-otel", "opentelemetry-proto",
        "opentelemetry-exporter-otlp-proto-http", "protobuf", "pytest", "psutil")}
    target = out / f"phoenix-{args.action}-{time.time_ns()}.json"
    save(target, proof)
    print(json.dumps({"proof": target.name, "runs": [len(x["runs"]) for x in proof["experiments"]],
                      "notice": proof["notice"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
