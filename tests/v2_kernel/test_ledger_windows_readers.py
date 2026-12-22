"""Windows ledger replacement must wait for an in-process open reader."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading

from adapters.executors.kimi_code import provider


def test_settlement_does_not_replace_ledger_while_reader_is_open(tmp_path, monkeypatch):
    ledger_path = tmp_path / 'ledger.json'
    monkeypatch.setenv('CEO_AGENT_LEDGER', str(ledger_path))
    receipt_id, reserved = provider.reserve('reader-race', 'mock', required_tokens=100)
    reading, release, replacing = threading.Event(), threading.Event(), threading.Event()
    original_read, original_replace = Path.read_text, Path.replace

    def held_read(path, *args, **kwargs):
        if path == ledger_path and threading.current_thread().name.startswith('held-reader'):
            reading.set()
            assert release.wait(3), 'test failed to release reader'
        return original_read(path, *args, **kwargs)

    def observed_replace(path, target):
        if target == ledger_path:
            replacing.set()
        return original_replace(path, target)

    monkeypatch.setattr(Path, 'read_text', held_read)
    monkeypatch.setattr(Path, 'replace', observed_replace)
    with ThreadPoolExecutor(1, thread_name_prefix='held-reader') as readers, ThreadPoolExecutor(1) as writers:
        reader = readers.submit(provider.load_ledger)
        assert reading.wait(1)
        writer = writers.submit(provider.settle, receipt_id, reserved, tokens=12, usage_status='AUDITED')
        try:
            assert not replacing.wait(.2), 'ledger replaced while another thread holds its reader'
        finally:
            release.set()
        assert reader.result(timeout=2)['reserved_tokens'] == 100
        assert writer.result(timeout=2)['tokens'] == 12
    assert provider.load_ledger()['total_tokens'] == 12
