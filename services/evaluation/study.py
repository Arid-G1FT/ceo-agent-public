"""Run the pre-registered local trial, replay every step without inference or recompute public receipts."""
import argparse
import json
import os
import tempfile
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

from services.control_plane.host_common import fingerprint
from services.evaluation.innovation import consistency
from services.evaluation.kernel import opaque
from services.evaluation.llama import BUNDLE, MODEL, WEIGHTS, Journal, local_model
from services.evaluation.pilot import corpus, design, run_pair
from services.evaluation.suite import save, source
from services.evaluation.synthetic import TestClient, create_app, isolate
from services.evaluation.trial import (NOTICE, Experiment, Pair, anonymize, collect, require, summarize,
                                       verify_journal)


def opening(requests, tokens):
    require(all(type(x) is int and x >= 0 for x in (requests, tokens)), "reconciled history required")
    return dict(requests=requests, tokens=tokens, reserved=0, cash_micros=0)


def manifest(commit, source_hash):
    return dict(commit=commit, source_hash=source_hash, dataset_hash=fingerprint(corpus().model_dump()),
                protocol=fingerprint(design()), model=MODEL, weights=WEIGHTS, runtime=BUNDLE)


def replay(raw, rebuilt):
    def stable(pair):
        return {**pair, "arms": {k: {n: v for n, v in row.items()
                                      if n not in ("project", "start_us", "end_us", "elapsed_us")}
                                 for k, row in pair["arms"].items()}}
    require(stable(raw) == stable(rebuilt), "blind scores or planning replay changed")


def _persist(path, data):
    if path.exists():
        require(json.loads(path.read_bytes()) == data, "run conflict, refusing to overwrite evidence")
    else:
        save(path, data)


def identifiers(raw):
    return {f"{p['case']}.{p['repeat']}": {
        code: opaque(p["case"], p["repeat"], card) for arm in p["arms"].values()
        for code, card in zip(arm["codes"], arm["cards"], strict=True)} for p in raw}


def diagnostics(pairs, ids):
    """Post-hoc sensitivity, deliberately separate from the registered headline results."""
    require(set(ids) == {f"{p.case}.{p.repeat}" for p in pairs} and pairs, "missing controls")
    samples = []
    groups = {}
    for p in pairs:
        key = f"{p.case}.{p.repeat}"
        require(all(len(v) == 32 and set(v) <= set("0123456789abcdef") for v in ids[key].values()),
                "unmasked control")
        result = consistency(p.grades, p.graph, ids[key], {k: r.codes for k, r in p.arms.items()})
        samples.append(result)
        group = groups.setdefault(p.arms["C"].panel, {"n": 0, "C-B": 0, "same_cards": 0})
        group["n"] += 1
        group["C-B"] += result["observed"]["C"] - result["observed"]["B"]
        group["same_cards"] += int(all(ids[key][b] == ids[key][c] for b, c in
                                       zip(p.arms["B"].codes, p.arms["C"].codes, strict=True)))
    return {"subgroups": groups,
            **{k: sum(r[k] for r in samples) for k in ("identical", "flagged_different", "eligibility_disagreement")},
            **{k: {a: sum(r[k][a] for r in samples) for a in "ABC"} for k in ("observed", "unanimous", "any_pass")}}


def controls(out):
    pairs = [Pair.model_validate(p) for p in json.loads((out / "results.json").read_bytes())["pairs"]]
    stored = json.loads((out / "controls.json").read_bytes())
    report = diagnostics(pairs, stored["ids"])
    require(stored["report"] == report and stored["notice"] == NOTICE, "altered controls")
    return report


def export(out, pairs, info):
    _, report = summarize(pairs)
    out.mkdir(exist_ok=True)
    _persist(out / "results.json", {"info": info, "pairs": [p.model_dump() for p in pairs], "notice": NOTICE})
    _persist(out / "summary.json", report)
    return read(out)


def read(out):
    data = json.loads((out / "results.json").read_bytes())
    info = data["info"]
    require(info == manifest(info["commit"], info["source_hash"]) and data["notice"] == NOTICE,
            "wrong model or protocol")
    rows, report = summarize([Pair.model_validate(p) for p in data["pairs"]])
    require(report == json.loads((out / "summary.json").read_bytes()), "altered report")
    metadata = {k: info[k] for k in ("commit", "source_hash", "dataset_hash", "protocol")}
    return [Experiment(arm=k, rows=rows[k], **metadata) for k in "ABC"], report


def proof(out):
    """Reconcile the saved Phoenix readback without a server, model or private inputs."""
    from services.evaluation.phoenix import iso, spans
    arms, report = read(out)
    diagnostic = controls(out)
    packet = json.loads((out / "phoenix-proof.json").read_bytes())
    require(packet["disconnected"] == "verified" and packet["replay"] == "identical"
            and all(packet[k]["version"] == "23.0.0" and packet[k]["health"] == "ok"
                    and {ip for ip, _ in packet[k]["listeners"]} == {"127.0.0.1"}
                    for k in ("health", "restarted")), "incomplete Phoenix proof")
    runs = scores = 0
    seen = set()
    for arm, response in zip(arms, packet["experiments"], strict=True):
        require(response["key"] == arm.key and response["arm"] == arm.arm, "wrong experiment")
        for row, run in zip(arm.rows, response["runs"], strict=True):
            require((row.case, row.repeat, row.trace_id, row.scores) ==
                    (run["case"], run["repeat"], run["trace"], run["scores"]), "wrong measurements")
            runs += 1
            scores += len(row.scores)
            for step, actual in zip(spans(arm, row), run["spans"], strict=True):
                counts = {k.split(".")[-1]: v for k, v in step["attributes"].items()
                          if k.startswith("llm.token_count.")}
                require(actual["span"] == step["id"] and actual["span"] not in seen and
                        (step["parent"] or None) == actual["parent"] and actual["name"] == step["name"]
                        and actual["counts"] == counts and all(
                            datetime.fromisoformat(actual[t]) == datetime.fromisoformat(iso(step[t]))
                            for t in ("start", "end")), "invalid saved span")
                seen.add(actual["span"])
    return {"runs": runs, "spans": len(seen), "scores": scores, "usage": report["usage"],
            "post_hoc": diagnostic, "notice": NOTICE}


def execute(root, history, assets=None):
    root = root.resolve()
    assets = assets.resolve() if assets else None
    run = assets is not None
    if run:
        root.mkdir(parents=True, exist_ok=True)
    registration = root / "registration.json"
    if not registration.exists():
        require(run and not any(root.iterdir()), "empty dedicated output directory required")
        save(registration, {"info": manifest(*source()), "opening": history, "protocol": design()})
    config = json.loads(registration.read_bytes())
    info = config["info"]
    require(config["opening"] == history and config["protocol"] == design()
            and info == manifest(info["commit"], info["source_hash"]), "different registration")
    if run:
        require(info == manifest(*source()), "source changed after registration")
    else:
        require((root / "journal.sqlite").is_file(), "missing model journal")
    book = Journal(root / "journal.sqlite", {**design()["limits"], "protocol": info["protocol"]}, history=history)
    require(not book.totals()["reserved"], "outstanding reservation")
    raw = []
    prev = Path.cwd()
    with tempfile.TemporaryDirectory(dir=root) as directory:
        isolate(directory)
        os.environ["CEO_AGENT_PLANNING"] = "1"
        try:
            with TestClient(create_app()) as client:
                with (local_model(assets, root) if run else nullcontext()) as send:
                    for repeat in range(1, design()["repeats"] + 1):
                        for case in corpus().cases:
                            result = collect(client, root, book, send, case, repeat)
                            require(result["case"] == case.id and result["repeat"] == repeat, "wrong raw result")
                            raw.append(result)
                            print("recorded", case.id, repeat, book.totals(), flush=True)
                verify_journal(book, raw)
                for result in raw:
                    case = next(c for c in corpus().cases if c.id == result["case"])
                    replay(result, run_pair(client, book, None, case, result["repeat"]))
        finally:
            os.chdir(prev)
    pairs = [anonymize(p) for p in raw]
    _, report = export(root / "public", pairs, info)
    ids = identifiers(raw)
    _persist(root / "public" / "controls.json", {"ids": ids, "report": diagnostics(pairs, ids), "notice": NOTICE})
    print("post-hoc controls", controls(root / "public"), flush=True)
    usage, totals = report["usage"], book.totals()
    require(totals == opening(history["requests"] + usage["requests"],
                              history["tokens"] + usage["input_tokens"] + usage["output_tokens"]),
            "reconciliation failed")
    print("recomputed", len(raw), "triplets", totals, NOTICE, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["run-local", "replay", "report", "controls", "proof"])
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--opening-requests", type=int)
    parser.add_argument("--opening-tokens", type=int)
    parser.add_argument("--assets", type=Path)
    args = parser.parse_args()
    if args.action == "proof":
        print(json.dumps(proof(args.directory), ensure_ascii=False))
        return
    if args.action in ("report", "controls"):
        _, report = read(args.directory)
        if args.action == "controls":
            report = {"post_hoc": controls(args.directory), "notice": NOTICE}
        print(json.dumps(report, ensure_ascii=False))
        return
    require((args.action == "run-local") == bool(args.assets), "local model assets only for run-local")
    execute(args.directory, opening(args.opening_requests, args.opening_tokens), args.assets)


if __name__ == "__main__":
    main()
