import os
import sys

from scripts import master_railway_business as launcher


def test_backup_worker_restarts_when_it_exits_and_shuts_down_with_business(tmp_path):
    # Use real short-lived processes with no external connections or account configuration.
    stage = tmp_path / "ready"
    worker = tmp_path / "backup.py"
    service = tmp_path / "service.py"
    worker.write_text("import os,sys,time\nfrom pathlib import Path\n"
                      "assert os.environ.get('DESTINATION_TEST') == 'ok'\n"
                      "p=Path(sys.argv[1]); n=int(p.read_text()) if p.exists() else 0\n"
                      "p.write_text(str(n+1))\nif n: time.sleep(60)\n")
    service.write_text("import os,sys,time\nfrom pathlib import Path\n"
                       "assert 'DESTINATION_TEST' not in os.environ\n"
                       "p=Path(sys.argv[1]); end=time.monotonic()+8\n"
                       "while (not p.exists() or p.read_text() != '2') and time.monotonic()<end: time.sleep(.02)\n"
                       "sys.exit(0 if p.exists() and p.read_text() == '2' else 17)\n")
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH") if key in os.environ}
    result = launcher.supervise([sys.executable, str(service), str(stage)], env,
                                [sys.executable, str(worker), str(stage)], {**env, "DESTINATION_TEST": "ok"},
                                interval=.02, restart_delay=.05)
    assert result == 0 and stage.read_text() == "2"
