"""WP2-00/07: retain raw commands, exit codes and output inside this project."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

ROOT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("name")
parser.add_argument("--cwd", default=".")
parser.add_argument("command", nargs=argparse.REMAINDER)
args = parser.parse_args()
command = args.command[1:] if args.command[:1] == ["--"] else args.command
directory = ROOT / "evidence/v2/kernel"
directory.mkdir(parents=True, exist_ok=True)
log = directory / f"{args.name}.txt"
if log.exists():
    raise SystemExit(f"Evidence already exists: {log}")
env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
temporary = directory / f"tmp-{args.name}"
temporary.mkdir(exist_ok=False)
env.pop("CEO_AGENT_DB_EXISTING_ONLY", None)
env.pop("CEO_AGENT_OWNER_RETURN_RECEIPTS", None)
env.update(TEMP=str(temporary), TMP=str(temporary), TMPDIR=str(temporary))
env.update(CEO_AGENT_DB_BACKEND="sqlite",
           CEO_AGENT_DB=str(temporary / "test-default.sqlite3"),
           CEO_AGENT_ARTIFACTS=str(temporary / "test-artifacts"),
           CEO_AGENT_LEDGER=str(temporary / "test-ledger.json"),
           CEO_AGENT_BACKUPS=str(temporary / "test-backups"),
           CEO_AGENT_WORKSPACES=str(temporary / "test-workspaces"))
with log.open("w", encoding="utf-8") as output:
    output.write(json.dumps({"argv": command, "cwd": str(ROOT / args.cwd),
                             "started_at": datetime.now(timezone.utc).isoformat(),
                             "review_note": "未经人工抽验"}, ensure_ascii=False) + "\n")
    output.flush()
    try:
        result = subprocess.run(command, cwd=ROOT / args.cwd, env=env,
                                stdout=output, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        code = result.returncode
    except OSError:
        output.write('\nSTART_FAILED\n'+traceback.format_exc())
        code = 127
    except KeyboardInterrupt:
        output.write('\nINTERRUPTED_BY_OPERATOR\n')
        code = 130
    output.write(f"\nEXIT_CODE={code}\n")
print(log)
print(log.read_text(encoding="utf-8")[-6000:])
sys.exit(code)
