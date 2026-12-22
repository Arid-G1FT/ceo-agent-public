from datetime import timedelta, timezone

import pytest

from packages.contracts.schemas import now
from services.coordinator import core
from services.coordinator.api import run_due_triggers
from tests.v2_personal.test_trigger_assessment import (
    BASE, assessment_body, claim, claim_body, routine, submit,
)


def fresh_schedule(r, due_at):
    return r['store'].insert('coordinator_schedules', {'owner_id': 'local-user', 'title': '一次性提醒',
        'due_at': due_at.isoformat(), 'status': 'ACTIVE', 'timezone': 'Asia/Shanghai'})


def event_body(schedule, key='event-key', **changes):
    return {'kind': 'schedule', 'source_id': schedule['schedule_id'], 'due_at': schedule['due_at'],
            'dedupe_key': key, 'fingerprint': 'caller-fingerprint', **changes}


def post_event(r, body):
    response = r['client'].post(BASE+'/triggers', json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_observe_event_is_reevaluated_in_assist_with_same_id_and_audit(routine):
    r = routine; c = r['client']
    c.patch(BASE+'/profile', json={'proactive_mode': 'observe'})
    schedule = fresh_schedule(r, now()-timedelta(seconds=1)); body = event_body(schedule)
    observed = post_event(r, body); assert observed['gate'] == 'OBSERVE'
    c.patch(BASE+'/profile', json={'proactive_mode': 'assist'})
    eligible = post_event(r, body)
    assert eligible['trigger_id'] == observed['trigger_id']
    assert eligible['gate'] == 'PASS'
    assert eligible['semantic_status'] == 'HOST_ASSESSMENT_REQUIRED'
    events = [row.get('event', {}) for row in r['store'].list('coordinator_commands')]
    assert any(e.get('type') == 'coordinator.trigger.regated' and e['payload']['previous_gate'] == 'OBSERVE' for e in events)


def test_not_due_event_becomes_eligible_without_creating_a_second_event(routine, monkeypatch):
    r = routine; due = now()+timedelta(seconds=30)
    schedule = fresh_schedule(r, due); body = event_body(schedule)
    future = post_event(r, body); assert future['gate'] == 'NOT_DUE'
    monkeypatch.setattr(core, 'now', lambda: due+timedelta(seconds=1))
    current = post_event(r, body)
    assert current['trigger_id'] == future['trigger_id'] and current['gate'] == 'PASS'
    assert len(r['store'].list('coordinator_triggers', 'source_id', schedule['schedule_id'])) == 1


@pytest.mark.parametrize('outcome,state', [('SILENT', 'SILENT'), ('REPORT', 'REPORTED'), ('DECISION', 'DECISION_PENDING')])
def test_consumed_event_is_never_revived_or_reported_twice_by_alias_key(routine, outcome, state):
    r = routine; order = claim(r)
    extra = {'decision': {'project_id': 'p1', 'reason': '待确认', 'requested_action': {'type': 'plan_review'}}} if outcome == 'DECISION' else {}
    result = submit(r, assessment_body(r, order, outcome=outcome, **extra))
    assert result.status_code == 200, result.text
    r['client'].patch(BASE+'/profile', json={'proactive_mode': 'observe'})
    r['client'].patch(BASE+'/profile', json={'proactive_mode': 'assist'})
    alias = post_event(r, event_body(r['schedule'], key='different-client-key', fingerprint='different-client-fingerprint'))
    assert alias['trigger_id'] == r['trigger']['trigger_id']
    assert alias['canonical_trigger_id'] == r['trigger']['trigger_id']
    assert alias['gate'] == 'NO_CHANGE' and alias['canonical_gate'] == 'PASS' and alias['duplicate'] is True
    assert alias['semantic_status'] == state
    persisted = r['store'].get('coordinator_triggers', r['trigger']['trigger_id'])
    assert persisted['gate'] == 'PASS' and persisted['semantic_status'] == state
    assert r['client'].post(BASE+'/triggers/claim', json=claim_body(r, key='must-not-run-again')).status_code == 409
    assert len(r['store'].list('coordinator_triggers', 'source_id', r['schedule']['schedule_id'])) == 1
    assert len(r['store'].list('coordinator_messages')) == (1 if outcome == 'REPORT' else 0)


def test_schedule_event_uses_canonical_utc_time_and_alias_keys_keep_command_conflicts(routine):
    r = routine
    equivalent = core.utc(r['schedule']['due_at']).astimezone(timezone(timedelta(hours=8))).isoformat()
    body = event_body(r['schedule'], key='same-instant-new-key', due_at=equivalent)
    alias = post_event(r, body)
    assert alias['canonical_trigger_id'] == r['trigger']['trigger_id'] and alias['duplicate'] is True
    assert r['client'].post(BASE+'/triggers', json={**body, 'fingerprint': 'changed-same-command'}).status_code == 409


def test_schedule_source_and_occurrence_must_be_real_and_match(routine):
    r = routine
    assert r['client'].post(BASE+'/triggers', json=event_body(r['schedule'], source_id='not-a-real-schedule')).status_code == 404
    assert r['client'].post(BASE+'/triggers', json=event_body(r['schedule'], due_at=(now()-timedelta(days=1)).isoformat())).status_code == 422
    foreign = r['store'].insert('coordinator_schedules', {'owner_id': 'another-owner', 'title': '不可访问', 'due_at': now().isoformat(), 'status': 'ACTIVE'})
    assert r['client'].post(BASE+'/triggers', json=event_body(foreign)).status_code == 404


def test_manual_force_is_explicit_and_default_no_change_semantics_remain(routine):
    r = routine
    body = {'kind': 'manual', 'source_id': 'manual-inspection', 'fingerprint': 'unchanged-snapshot', 'dedupe_key': 'manual-1'}
    assert post_event(r, body)['gate'] == 'PASS'
    assert post_event(r, {**body, 'dedupe_key': 'manual-2'})['gate'] == 'NO_CHANGE'
    forced = post_event(r, {**body, 'dedupe_key': 'manual-3', 'force': True})
    assert forced['gate'] == 'PASS'
    assert post_event(r, {**body, 'dedupe_key': 'manual-3', 'force': True}) == forced
    assert r['client'].post(BASE+'/triggers', json=event_body(r['schedule'], force=True)).status_code == 422
    assert r['client'].post(BASE+'/triggers', json={**body, 'dedupe_key': 'typed-force', 'force': 'true'}).status_code == 422


def test_default_force_false_preserves_idempotency_for_existing_inputs(routine):
    r = routine
    body = {'kind': 'manual', 'source_id': 'compatibility', 'fingerprint': 'snapshot', 'dedupe_key': 'old-shape'}
    first = post_event(r, body)
    assert post_event(r, {**body, 'force': False}) == first


def test_respond_created_schedule_preserves_origin_thread(routine):
    r = routine; c = r['client']
    message = c.post(BASE+'/messages', json={'session_id': r['session'], 'thread_id': r['thread'], 'content': '稍后提醒我', 'dedupe_key': 'origin-message'}).json()['detail']['message_id']
    response = c.post(BASE+'/messages/'+message+'/respond', json={'session_id': r['session'], 'content': '已记录明确提醒', 'dedupe_key': 'origin-response',
        'proposal': {'route': 'schedule', 'reason': '用户明确要求', 'payload': {'title': '指定对话的提醒', 'due_at': (now()-timedelta(seconds=1)).isoformat()}}})
    assert response.status_code == 200, response.text
    schedule = r['store'].get('coordinator_schedules', response.json()['effect']['schedule_id'])
    assert schedule['origin_thread_id'] == r['thread']


def test_legacy_schedule_first_claim_pins_thread_and_cross_host_reclaim_keeps_it(routine, monkeypatch):
    r = routine; c = r['client']; old = claim(r)
    assert r['store'].get('coordinator_schedules', r['schedule']['schedule_id'])['origin_thread_id'] == r['thread']
    other_session = c.post(BASE+'/sessions', json={'harness': 'dsh', 'provider_session_id': 'cross-host'}).json()['session_id']
    other_thread = c.post(BASE+'/threads', json={'session_id': other_session, 'title': '另一对话'}).json()['thread_id']
    later = now()+timedelta(seconds=60); monkeypatch.setattr(core, 'now', lambda: later)
    wrong = c.post(BASE+'/triggers/claim', json=claim_body(r, key='wrong-target', session_id=other_session, thread_id=other_thread))
    assert wrong.status_code == 409
    new = claim(r, key='cross-host-same-thread', session_id=other_session)
    assert new['thread_id'] == old['thread_id'] == r['thread']
    assert submit(r, assessment_body(r, old)).status_code == 409


def test_same_owner_can_refresh_stale_context_immediately_but_competitor_cannot(routine):
    r = routine; c = r['client']; old = claim(r)
    c.patch(BASE+'/profile', json={'timezone': 'UTC'})
    assert submit(r, assessment_body(r, old)).status_code == 409
    competitor = c.post(BASE+'/sessions', json={'harness': 'dsh', 'provider_session_id': 'competing-owner'}).json()['session_id']
    assert c.post(BASE+'/triggers/claim', json=claim_body(r, key='competitor', session_id=competitor)).status_code == 409
    refreshed = claim(r, key='refresh-current-owner')
    assert refreshed['fencing_token'] != old['fencing_token']
    assert refreshed['context']['profile']['timezone'] == 'UTC'
    assert submit(r, assessment_body(r, old)).status_code == 409
    assert submit(r, assessment_body(r, refreshed)).status_code == 200


def test_same_owner_cannot_refresh_unchanged_unexpired_claim(routine):
    r = routine; claim(r)
    assert r['client'].post(BASE+'/triggers/claim', json=claim_body(r, key='unchanged-new-key')).status_code == 409
