import os
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

from scripts import verify_railway_lease_fence as probe
from services.control_plane import host
from services.control_plane.coordinator_gateway import KernelGateway
from services.control_plane.store import Store


@pytest.fixture
def synthetic(tmp_path, monkeypatch):
    db = Store(tmp_path / 'kernel.sqlite3')
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    db.insert('settings', {'setting_id': 'execution', 'enabled': False})
    project = KernelGateway(db).call('project', {'title': probe.PROJECT_TITLE, 'goal': ' synthetic C07 '},
                                     probe.COORDINATOR_COMMAND)
    monkeypatch.setattr(probe, 'PROJECT_ID', project['project_id'])
    return db


def test_same_task_gets_a_new_lease_and_stale_write_is_a_noop(synthetic, monkeypatch):
    other_connection = Store(synthetic.path)
    real_heartbeat = host.heartbeat
    observations = []

    def heartbeat(*args):
        observations.append(other_connection.get('settings', 'execution')['enabled'])
        return real_heartbeat(*args)

    monkeypatch.setattr(host, 'heartbeat', heartbeat)
    report = probe.run_once(synthetic)
    assert observations and observations == [False] * len(observations)
    assert report['old_owner_initial_heartbeat'] == 200
    assert report['old_owner_late_heartbeat'] == 409
    assert report['old_owner_late_result'] == 409
    assert report['current_owner_heartbeat'] == 200
    assert report['cancelled_current_heartbeat'] == 409
    assert report['store_fencing_check'] == 'stale fencing token'
    assert report['rejected_attempts_wrote_nothing'] is True
    assert report['execution_enabled_external_during_transaction'] is False
    assert report['execution_enabled_after_commit'] is False
    assert report['capability_registration'] == 'transient'
    assert report['main_capabilities_before'] == report['main_capabilities_after'] == 0
    assert synthetic.list('host_capabilities') == []
    old, current = (synthetic.get('attempts', report[name]) for name in ('old_attempt_id', 'current_attempt_id'))
    assert old['task_id'] == current['task_id'] == report['task_id']
    assert (old['execution_round_seq'], current['execution_round_seq']) == (1, 2)
    assert (old['status'], current['status']) == ('FAILED', 'CANCELLED')
    assert len(synthetic.list('host_results')) == 1
    assert synthetic.list('artifacts') == synthetic.list('evidence') == []
    assert other_connection.get('settings', 'execution')['enabled'] is False
    with pytest.raises(probe.ProbeError):
        probe.run_once(synthetic)


def test_refuses_if_another_active_project_can_claim(synthetic):
    outside = KernelGateway(synthetic).call('project', {'title': 'unrelated synthetic project', 'goal': 'test'},
                                            'test:unrelated')
    host.apply_plan(synthetic, outside['project_id'], host.PlanProposal(
        nodes=[{'key': 'owner', 'title': 'Worker', 'profile': 'workflow_worker', 'mission': 'Test', 'reason': 'Test'}],
        tasks=[{'key': 'task', 'node': 'owner', 'title': 'Ready', 'description': 'Test'}]))
    with pytest.raises(probe.ProbeError):
        probe.run_once(synthetic)
    assert synthetic.list('attempts') == []
    assert synthetic.get('settings', 'execution')['enabled'] is False


def test_refuses_changed_coordinator_binding(synthetic):
    project = synthetic.get('projects', probe.PROJECT_ID)
    synthetic.update('projects', probe.PROJECT_ID, {'metadata': {**project['metadata'], 'coordinator_command': 'other'}})
    with pytest.raises(probe.ProbeError):
        probe.run_once(synthetic)
    assert synthetic.list('tasks') == []
    assert synthetic.get('settings', 'execution')['enabled'] is False


def test_exception_rolls_back_first_real_claim_and_execution_gate(synthetic, monkeypatch):
    def disconnect(*args):
        raise OSError('synthetic connection lost after the first claim')

    monkeypatch.setattr(host, 'heartbeat', disconnect)
    with pytest.raises(OSError):
        probe.run_once(synthetic)
    assert synthetic.get('settings', 'execution')['enabled'] is False
    assert synthetic.list('host_capabilities') == synthetic.list('tasks') == synthetic.list('attempts') == []
    assert synthetic.get('projects', probe.PROJECT_ID)['status'] == 'DRAFT'


def test_abrupt_process_exit_can_never_commit_the_open_gate(synthetic):
    # A separate process releases all SQLite handles without running a Python finally.
    code = '''
import os, sys, tempfile
from scripts import verify_railway_lease_fence as probe
from services.control_plane import host
from services.control_plane.store import Store
probe.PROJECT_ID = sys.argv[2]
tempfile.tempdir = os.path.dirname(sys.argv[1])
host.heartbeat = lambda *args: os._exit(91)
probe.run_once(Store(sys.argv[1]))
'''
    proc = subprocess.run([sys.executable, '-B', '-c', code, str(synthetic.path), probe.PROJECT_ID],
                          cwd=Path(__file__).resolve().parents[1],
                          env={'SystemRoot': os.getenv('SystemRoot', r'C:\Windows')}, timeout=15, check=False)
    assert proc.returncode == 91
    assert synthetic.get('settings', 'execution')['enabled'] is False
    assert synthetic.list('host_capabilities') == synthetic.list('tasks') == synthetic.list('attempts') == []


def test_environment_guard_requires_every_exact_railway_binding():
    assert probe.expected_release(probe.RAILWAY_BINDING)
    for key in probe.RAILWAY_BINDING:
        assert not probe.expected_release({**probe.RAILWAY_BINDING, key: 'other'})
