"""C07-F one-shot acceptance. Stream this file via the owner's pinned Railway SSH.

Remote command: python -I -B - --cloud01-c07-f
The private admin process calls the actual Kernel handlers on one SQLite writer.
No HTTP route, worker listener, provider, or container is started.
"""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


PROJECT_ID = '00000000-0000-4000-8000-000000000010'
PROJECT_TITLE = 'Cloud01 消息路由验收'
COORDINATOR_COMMAND = 'coordinator:00000000-0000-4000-8000-000000000012'
RAILWAY_BINDING = {
    'RAILWAY_PROJECT_ID': '00000000-0000-4000-8000-000000000006',
    'RAILWAY_ENVIRONMENT_ID': '00000000-0000-4000-8000-000000000003',
    'RAILWAY_SERVICE_ID': '00000000-0000-4000-8000-000000000013',
    'RAILWAY_DEPLOYMENT_ID': '00000000-0000-4000-8000-000000000017',
    'RAILWAY_GIT_COMMIT_SHA': 'd' * 40,  # Synthetic release fixture; no private deployment hash.
    'RAILWAY_VOLUME_MOUNT_PATH': '/data',
    'CEO_AGENT_DB_BACKEND': 'sqlite',
    'CEO_AGENT_DB': '/data/kernel/kernel.sqlite3',
    'CEO_AGENT_MAX_REQUESTS': '0',
    'CEO_AGENT_MAX_TOKENS': '0',
}


class ProbeError(RuntimeError):
    pass


def require(condition, detail):
    if not condition:
        raise ProbeError(detail)


def expected_release(environment):
    return all(environment.get(name) == expected for name, expected in RAILWAY_BINDING.items())


def _preflight(db):
    require(db.get('settings', 'execution').get('enabled') is False, 'Execution gate baseline is not closed')
    project = db.get('projects', PROJECT_ID)
    command = db.get('coordinator_commands', 'kernel:' + COORDINATOR_COMMAND)
    origin = [event for event in db.events(PROJECT_ID)['items']
              if event['event_type'] == 'PROJECT_CREATED'
              and event['payload'].get('command_id') == COORDINATOR_COMMAND]
    require(project['title'] == PROJECT_TITLE and project['status'] == 'DRAFT'
            and project['metadata'].get('coordinator_command') == COORDINATOR_COMMAND
            and command['result']['project_id'] == PROJECT_ID and len(origin) == 1
            and not db.list('tasks', 'project_id', PROJECT_ID),
            'Project provenance differs or this one-shot exercise is already retained')
    with db.connect() as connection:
        runnable, in_flight = connection.execute('''
            SELECT EXISTS (
                SELECT 1 FROM tasks t JOIN projects p ON p.id = json_extract(t.data, '$.project_id')
                WHERE json_extract(p.data, '$.status') = 'ACTIVE'
                  AND json_extract(t.data, '$.status') IN ('READY', 'UNVERIFIED', 'IN_PROGRESS')
            ), EXISTS (
                SELECT 1 FROM attempts
                WHERE json_extract(data, '$.status') IN ('PENDING', 'RUNNING', 'SUSPENDED')
            )
        ''').fetchone()
    require(not runnable and not in_flight, 'Another task or execution owner remains active')


@contextmanager
def _scratch_artifacts():
    previous = os.environ.get('CEO_AGENT_ARTIFACTS')
    with TemporaryDirectory(prefix='ceo-c07-f-') as directory:
        os.environ['CEO_AGENT_ARTIFACTS'] = directory
        try:
            yield
            require(not any(Path(directory).iterdir()), 'An unexpected artifact was written')
        finally:
            if previous is None:
                os.environ.pop('CEO_AGENT_ARTIFACTS', None)
            else:
                os.environ['CEO_AGENT_ARTIFACTS'] = previous


def _claim(task_id, suffix):
    from packages.contracts.v2 import CapabilityDeclaration
    from services.control_plane import host

    identity = {'harness': 'railway-ssh-acceptance', 'agent_id': 'c07-f-' + suffix,
                'provider_session_id': PROJECT_ID + '-' + suffix}
    capability = host.register_capabilities(CapabilityDeclaration(
        identity=identity, model='No model (C07-F synthetic heartbeat)', sessions='UNAVAILABLE',
        subagents='UNAVAILABLE', cancel='COOPERATIVE', resume='UNAVAILABLE', events='PARTIAL',
        workspace=PROJECT_ID, permission_coverage='NONE',
        permission_gaps=['Acceptance host only exercises Kernel lease and heartbeat handlers'],
        source_refs=[COORDINATOR_COMMAND]))
    return host.claim(task_id, host.ClaimInput(identity=identity, capability_id=capability['capability_id'],
                                              idempotency_key='c07-f-' + suffix, lease_seconds=60))


def _authorization(order):
    return {field: order[field] for field in ('identity', 'lease_id', 'fencing_token')}


def _snapshot(db, task_id, attempts):
    return (db.get('tasks', task_id), db.events(PROJECT_ID)['latest_cursor'],
            [db.get('attempts', attempt_id) for attempt_id in attempts],
            [db.get('host_work_orders', attempt_id) for attempt_id in attempts],
            [db.list('host_results', 'result.attempt_id', attempt_id) for attempt_id in attempts],
            [db.list('artifacts', 'attempt_id', attempt_id) for attempt_id in attempts],
            [db.list('evidence', 'attempt_id', attempt_id) for attempt_id in attempts])


def _reject_inactive(handler, expected, *arguments):
    from fastapi import HTTPException

    try:
        handler(*arguments)
    except HTTPException as error:
        require((error.status_code, error.detail) == (409, expected), 'Late write was rejected for an unexpected reason')
        return error.status_code
    raise ProbeError('Expired owner write unexpectedly succeeded')


def _verify_cancelled_fence(db, task_id, attempts, order, heartbeat):
    from services.control_plane import host
    from services.control_plane.domain import DomainError

    attempt_id = order['attempt_id']
    before = _snapshot(db, task_id, attempts)
    late_status = _reject_inactive(host.heartbeat, 'cancelled; late result rejected', attempt_id, heartbeat)
    # The host route checks cancellation first. The Store's read-only check tests
    # the original, genuinely signed-out authority against its own rotated Attempt.
    try:
        db.check_fencing(attempt_id, order['fencing_token'])
    except DomainError as error:
        require(str(error) == 'stale fencing token', 'The fence check rejected for an unexpected reason')
    else:
        raise ProbeError('Cancelled Attempt still accepts its original fencing token')
    require(before == _snapshot(db, task_id, attempts), 'Cancelled Attempt mutation was not a no-op')
    return late_status


def _exercise(db):
    from packages.contracts.v2 import ExecutionResult
    from services.control_plane import host

    plan = host.host_plan(PROJECT_ID, host.PlanProposal(
        nodes=[{'key': 'acceptance', 'title': 'C07-F lease acceptance', 'profile': 'workflow_worker',
                'mission': 'Exercise one synthetic task handoff and reject a late write',
                'reason': 'Verify genuine Kernel leases', 'permissions': [],
                'acceptance': ['Only the current owner can write a heartbeat']}],
        tasks=[{'key': 'handoff', 'node': 'acceptance', 'title': 'C07-F synthetic handoff',
                'description': 'No model, tools, artifacts or external actions'}]))
    task_id = plan['tasks'][0]['task_id']
    old = _claim(task_id, 'a')
    old_attempt = old['attempt_id']
    old_beat = host.HeartbeatInput(**_authorization(old), source_ref='c07-f-owner-a')
    observed_old = host.heartbeat(old_attempt, old_beat)
    require(observed_old['attempt_id'] == old_attempt, 'Initial lease heartbeat did not bind its Attempt')
    ended = ExecutionResult(**_authorization(old), attempt_id=old_attempt, idempotency_key='c07-f-release-a',
                            status='FAILED', summary='Synthetic worker released this task for handoff',
                            trace_id='c07-f-handoff', cleanup_status='CLEANED')
    require(host.submit_result(ended)['status'] == 'FAILED', 'Old owner did not end its attempt')

    current = _claim(task_id, 'b')
    current_attempt = current['attempt_id']
    attempts = (old_attempt, current_attempt)
    changed_authority = all(old[field] != current[field]
                            for field in ('attempt_id', 'lease_id', 'fencing_token', 'identity'))
    require(changed_authority and old['task_id'] == current['task_id'] == task_id
            and db.get('attempts', current_attempt)['execution_round_seq'] == 2,
            'Handoff did not issue a second genuine authority for the same task')
    before = _snapshot(db, task_id, attempts)
    late_beat_status = _reject_inactive(host.heartbeat, 'Expired or inactive attempt cannot renew its lease',
                                       old_attempt, old_beat)
    # A new result key tests a new late write. The legitimate release's key stays idempotent.
    late_result = ended.model_copy(update={'idempotency_key': 'c07-f-a-late-write'})
    late_result_status = _reject_inactive(host.submit_result, 'attempt not active or lease expired', late_result)
    require(before == _snapshot(db, task_id, attempts), 'A rejected write changed protected project state')

    current_beat = host.HeartbeatInput(**_authorization(current), source_ref='c07-f-owner-b')
    observed_current = host.heartbeat(current_attempt, current_beat)
    require(observed_current['attempt_id'] == current_attempt
            and db.get('attempts', current_attempt).get('heartbeat_source') == 'c07-f-owner-b'
            and db.events(PROJECT_ID)['latest_cursor'] == before[1] + 1,
            'Current owner did not persist exactly one heartbeat event')
    require(host.cancel(current_attempt, {})['status'] == 'CANCELLED'
            and db.get('tasks', task_id)['status'] == 'CANCELLED', 'Synthetic task did not close')
    cancelled_heartbeat_status = _verify_cancelled_fence(db, task_id, attempts, current, current_beat)
    return {'project_id': PROJECT_ID, 'coordinator_command': COORDINATOR_COMMAND, 'task_id': task_id,
            'old_attempt_id': old_attempt, 'current_attempt_id': current_attempt,
            'old_owner_initial_heartbeat': 200, 'old_owner_late_heartbeat': late_beat_status,
            'old_owner_late_result': late_result_status, 'current_owner_heartbeat': 200,
            'rejected_attempts_wrote_nothing': True, 'handoff_changed_authority': changed_authority,
            'cleanup_current_attempt': 'CANCELLED', 'cancelled_current_heartbeat': cancelled_heartbeat_status,
            'store_fencing_check': 'stale fencing token', 'review_note': '未经人工抽验'}


def _main_capability_count(db):
    with db.connect() as connection:
        return connection.execute('SELECT count(*) FROM main.host_capabilities').fetchone()[0]


def _verify_external_gate(db):
    url = Path(db.path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(url, uri=True, timeout=2)) as connection:
        row = connection.execute("SELECT json_extract(data, '$.enabled') FROM settings WHERE id = 'execution'").fetchone()
    require(row == (0,), 'The execution gate is not closed on an independent SQLite connection')


def run_once(db):
    from services.control_plane import host, system_ops

    require(db.backend == 'sqlite', 'This one-shot probe requires SQLite')
    # The handlers normally construct independent Stores. In this private process,
    # share the transaction-local connection, so nested Store writes never commit early.
    with db.transaction(), _scratch_artifacts():
        host.locked(db)
        _preflight(db)
        main_capabilities = _main_capability_count(db)
        # Normal registration and claim see this transient table through the shared
        # connection. Other connections and the production registry are untouched.
        with db.connect() as connection:
            connection.execute('CREATE TEMP TABLE host_capabilities (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
        with patch.object(host, 'Store', return_value=db), patch.object(system_ops, 'Store', return_value=db):
            require(system_ops.pause_system({'enabled': True})['enabled'] is True,
                    'Could not open execution in the private transaction')
            try:
                _verify_external_gate(db)
                report = _exercise(db)
            finally:
                require(system_ops.pause_system({'enabled': False})['enabled'] is False,
                        'Could not re-close execution in the private transaction')
        require(len(db.list('host_capabilities')) == 2, 'Expected exactly two temporary declarations')
        require(_main_capability_count(db) == main_capabilities, 'The main capability registry changed')
    # This read opens an independent connection after the only possible commit.
    _verify_external_gate(db)
    return {**report, 'execution_enabled_external_during_transaction': False,
            'execution_enabled_after_commit': False, 'capability_registration': 'transient',
            'main_capabilities_before': main_capabilities, 'main_capabilities_after': _main_capability_count(db)}


def _open_railway():
    import pwd
    import signal

    require(sys.flags.isolated and sys.dont_write_bytecode and sys.argv == ['-', '--cloud01-c07-f'],
            'Use pinned owner SSH with python -I -B - --cloud01-c07-f')
    require(os.getuid() == os.geteuid() == 0 and expected_release(os.environ)
            and Path('/data').is_mount(), 'Unexpected Railway identity, privileges, mount, or Provider limits')
    release = Path('/app').lstat()
    require(stat.S_ISDIR(release.st_mode) and release.st_uid == 0 and not release.st_mode & 0o022,
            'The Railway release directory is not trusted')
    sys.path.insert(0, '/app')
    from deerflow_stdio import _check_database, _directory, _drop_privileges

    account = pwd.getpwnam('nobody')
    with _directory('/data', uid=0) as volume:
        require(not os.fstat(volume).st_mode & 0o022, 'Insecure Railway volume root')
        with _directory('kernel', parent=volume, uid=account.pw_uid, mode=0o700) as data:
            info = os.stat('kernel.sqlite3', dir_fd=data, follow_symlinks=False)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == account.pw_uid and info.st_nlink == 1,
                    'Unexpected Kernel SQLite file')
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(15)
    os.umask(0o077)
    _drop_privileges(account.pw_uid, account.pw_gid)
    _check_database()
    from services.control_plane.store import Store

    return Store()


if __name__ == '__main__':
    try:
        print(json.dumps(run_once(_open_railway()), ensure_ascii=False), flush=True)
    except ProbeError as error:
        print(f'CLOUD01_C07_F_REFUSED {error}', file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    except Exception:
        print('CLOUD01_C07_F_FAILED. Read execution_enabled and the synthetic project before any retry.',
              file=sys.stderr, flush=True)
        raise SystemExit(2) from None
