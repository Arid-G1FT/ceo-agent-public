"""CLI for isolated, manual or CI-triggered regression. No startup hook."""
import argparse
import json
import sys
from pathlib import Path

from services.evaluation.suite import NOTICE, compare, execute, read, save


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--repeats", type=int, default=1)
    run.add_argument("--baseline", type=Path)
    run.add_argument("--fault", choices=["double-count", "lost-evidence"])
    for sub in (run, commands.add_parser("verify")):
        sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    if args.command == "run":
        out.mkdir(parents=True, exist_ok=False)
        base, candidate = execute(out, args.repeats, args.baseline)
        if args.fault:
            row = next(r for r in candidate.rows if r.case == "retry")
            if args.fault == "double-count":
                row.scores["input_tokens"] *= 2
            else:
                row.sample.attempts[1].evidence = False
        result = compare(base, candidate)
        for experiment in (base, candidate):
            save(out / f"{experiment.arm}.json", experiment.model_dump())
        save(out / "comparison.json", result)
    else:
        _, _, result = read(out)
    print(json.dumps({**{k: result[k] for k in ("notice", "passed", "failures", "comparable")},
                      "pairs": len(result["pairs"])}, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"{NOTICE} | {type(exc).__name__} | evaluation incomplete", file=sys.stderr)
        sys.exit(2)
