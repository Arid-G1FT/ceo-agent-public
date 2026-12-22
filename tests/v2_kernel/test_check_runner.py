import subprocess
import os
import sys
import uuid
from pathlib import Path


def test_startup_failure_is_retained_in_original_evidence():
    root = Path(__file__).resolve().parents[2]
    name = 'runner-missing-'+uuid.uuid4().hex
    result = subprocess.run([sys.executable, 'scripts/v2_check.py', name, '--',
                             'ceo-v2-nonexistent-test-command'], cwd=root, capture_output=True, text=True)
    log = (root / 'evidence/v2/kernel' / (name+'.txt')).read_text(encoding='utf-8')
    assert result.returncode == 127
    assert 'START_FAILED' in log and 'FileNotFoundError' in log and 'EXIT_CODE=127' in log


def test_unicode_output_does_not_turn_success_into_runner_failure():
    root = Path(__file__).resolve().parents[2]
    name = 'runner-utf8-'+uuid.uuid4().hex
    result = subprocess.run([sys.executable, 'scripts/v2_check.py', name, '--',
                             sys.executable, '-c', "print(chr(0x2714))"], cwd=root,
                            env={**os.environ, 'PYTHONIOENCODING': 'gbk'}, capture_output=True)
    log = (root / 'evidence/v2/kernel' / (name+'.txt')).read_text(encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert '✔' in log and 'EXIT_CODE=0' in log
