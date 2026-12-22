"""Correlate a recovered Railway timer report with Windows shutdown/start timestamps for that window."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID


def match_shutdown(registered, due, finished, events):
    if not registered < due <= finished:
        raise ValueError("cloud timer timestamps are inconsistent")
    ordered = sorted((datetime.fromisoformat(e["utc"]), e["id"]) for e in events)
    before = [(time, event) for time, event in ordered if registered <= time < due]
    after = [(time, event) for time, event in ordered if time >= due]
    if not before or before[-1][1] != 13 or not after or after[0][1] != 12 or after[0][0] <= finished:
        raise ValueError("no uninterrupted OS shutdown/start interval covers this cloud occurrence")
    return {"shutdown_utc": before[-1][0].isoformat(), "boot_utc": after[0][0].isoformat()}


def windows_events(start, end):
    # Get only Kernel-General startup/shutdown times. No event message text or user account data.
    command = """
$ErrorActionPreference = 'Stop'
$query = @{LogName='System'; ProviderName='Microsoft-Windows-Kernel-General'; Id=@(12,13);
           StartTime=[DateTimeOffset]::Parse($env:CEO_WINDOW_FROM).LocalDateTime;
           EndTime=[DateTimeOffset]::Parse($env:CEO_WINDOW_TO).LocalDateTime}
try { $events = @(Get-WinEvent -FilterHashtable $query) }
catch { if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') { $events = @() } else { exit 2 } }
$rows = @($events | ForEach-Object { @{id=$_.Id;utc=$_.TimeCreated.ToUniversalTime().ToString('o')} })
ConvertTo-Json -InputObject $rows -Compress
"""
    child = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                           capture_output=True, check=True, text=True, timeout=30,
                           env={**os.environ, "CEO_WINDOW_FROM": start.isoformat(), "CEO_WINDOW_TO": end.isoformat()})
    return json.loads(child.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("due_utc", type=datetime.fromisoformat)
    parser.add_argument("fired_deployment", type=UUID)
    parser.add_argument("recovered_deployment", type=UUID)
    args = parser.parse_args()
    if args.due_utc.utcoffset() != timezone.utc.utcoffset(None) or args.due_utc >= datetime.now(timezone.utc):
        parser.error("expected a completed UTC timer window")
    source = Path(__file__).resolve().parents[1] / "evidence/master-preflight/cloud-schedule-browser/window_receipts.py"
    command = [sys.executable, "-B", "-X", "utf8", str(source), args.due_utc.isoformat(),
               str(args.fired_deployment), "fired", str(args.recovered_deployment)]
    result = subprocess.run(command, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    print(result.stdout, end="")
    result.check_returncode()
    rows = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    fired, = [row for row in rows if row.get("state") == "fired"]
    registered = datetime.fromisoformat(fired["registered_at"])
    observed = windows_events(registered, datetime.now(timezone.utc))
    power = match_shutdown(registered, args.due_utc, datetime.fromisoformat(fired["finished_at"]), observed)
    print(json.dumps({**power, "evidence": "Windows Kernel-General 13 and 12", "run_id": fired["run_id"],
                      "report_sha256": fired["report_sha256"], "review_note": "未经人工抽验"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
