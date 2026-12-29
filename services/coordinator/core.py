"""Persistent local chief-of-staff; Kernel remains the business-state writer."""
import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

from packages.contracts.schemas import new_id, now
from packages.contracts.v2 import EventEnvelope, ResponseInput
from packages.contracts.secrets import contains_secret


OWNER = 'local-user'
COORDINATOR = 'chief-of-staff'
# ponytail: serialize local coordinator commands; use per-owner locks if multi-user arrives.
LOCK = threading.RLock()


def guard(value):
    if contains_secret(value):
        raise HTTPException(422, 'Secret-like content rejected; content not retained')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def utc(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else value
    if dt.tzinfo is None:
        raise HTTPException(422, 'Timezone-aware timestamp required')
    return dt.astimezone(timezone.utc)


def reject_unknown_query(request, allowed=()):
    if set(request.query_params) - set(allowed):
        raise HTTPException(422, 'Unknown query parameter')


def primary(store, project_id):
    rows = store.list('settings', 'setting_id', 'secretary-primary:' + project_id)
    return rows[0] if rows else {'epoch': 0, 'kind': 'self', 'cursor': 0}


def require_local(store, project_id):
    if project_id and primary(store, project_id)['kind'] != 'self':
        raise HTTPException(403, 'Active dispatch belongs to another secretary connection')


class Coordinator:
    def __init__(self, store, kernel, model=None):
        self.store, self.kernel, self.model = store, kernel, model
        with LOCK, store.transaction():
            if not store.list('coordinators'):
                store.insert('coordinators', {'coordinator_id': COORDINATOR, 'owner_id': OWNER, 'role': 'root_coordinator'})
            if not store.list('coordinator_profiles', 'owner_id', OWNER):
                store.insert('coordinator_profiles', {'owner_id': OWNER, 'timezone': 'Asia/Shanghai', 'proactive_mode': 'observe', 'preferences': {}})

    def get(self, table, key):
        try:
            item = self.store.get(table, key)
        except KeyError:
            raise HTTPException(404, 'Not found') from None
        if item.get('owner_id') != OWNER:
            raise HTTPException(404, 'Not found')
        return item

    def owned(self, table):
        return self.store.list(table, 'owner_id', OWNER)

    def insert(self, table, data):
        return self.store.insert(table, {'owner_id': OWNER, **data})

    def audit(self, event_type, entity, payload):
        event = EventEnvelope(event_id=new_id(), type=event_type, entity_id=entity, payload=payload).model_dump(mode='json')
        self.insert('coordinator_commands', {'command_id': event['event_id'], 'event': event})

    def session(self, body):
        guard(body.model_dump())
        with LOCK, self.store.transaction():
            for item in self.owned('coordinator_sessions'):
                if item['harness'] == body.harness and item['provider_session_id'] == body.provider_session_id:
                    return item
            item = self.insert('coordinator_sessions', {**body.model_dump(), 'coordinator_id': COORDINATOR, 'identity_assurance': 'LOCAL_MAPPING_NOT_AUTHENTICATED'})
            self.audit('coordinator.session.mapped', item['session_id'], {'harness': body.harness})
            return item

    def history(self, tid):
        item = self.get('coordinator_threads', tid)
        return {**item, 'messages': [m for m in self.owned('coordinator_messages') if m['thread_id'] == tid]}

    def profile(self):
        return self.get('coordinator_profiles', OWNER)

    def patch_profile(self, changes):
        guard(changes)
        # Windows deployments may lack tzdata; these fixed-offset defaults need none.
        if 'timezone' in changes and changes['timezone'] not in ('UTC', 'Asia/Shanghai'):
            try:
                ZoneInfo(changes['timezone'])
            except (ZoneInfoNotFoundError, ValueError):
                raise HTTPException(422, 'Unknown timezone') from None
        with LOCK:
            current = self.profile()
            return self.store.update('coordinator_profiles', OWNER, changes, current['version'])

    def memories(self, query='', sensitivities=('public', 'internal', 'confidential')):
        guard(query)
        # Authorization and validity filtering happen before any matching or model context.
        permitted = [m for m in self.owned('coordinator_memories') if m.get('status') == 'ACTIVE'
                     and m.get('sensitivity') in sensitivities
                     and (not m.get('valid_until') or utc(m['valid_until']) > now())]
        return [m for m in permitted if query.casefold() in (m['statement']+' '+m['normalized_key']).casefold()]

    def add_memory(self, candidate):
        data = candidate.model_dump(mode='json'); guard(data)
        if candidate.origin == 'user_correction':
            raise HTTPException(422, 'Use the versioned correction endpoint')
        with LOCK, self.store.transaction():
            old = next((m for m in self.memories() if m['normalized_key'] == candidate.normalized_key), None)
            if old:
                if old['statement'] == candidate.statement:
                    return old
                conflict = self.insert('coordinator_conflicts', {'existing_id': old['memory_id'], 'candidate': data, 'status': 'UNRESOLVED'})
                self.audit('coordinator.memory.conflict', conflict['conflict_id'], {'existing_id': old['memory_id']})
            else:
                result = self.insert('coordinator_memories', {**data, 'status': 'ACTIVE', 'verification_status': 'USER_STATED' if candidate.origin == 'user' else 'UNVERIFIED', 'review_note': '未经人工抽验'})
                self.audit('coordinator.memory.created', result['memory_id'], {'source_refs': data['source_refs']})
                return result
        # Commit the conflict record before reporting it.
        raise HTTPException(409, {'status': 'CONFLICT', 'conflict_id': conflict['conflict_id']})

    def correct_memory(self, mid, body):
        data = body.model_dump(mode='json'); guard(data)
        with LOCK, self.store.transaction():
            old = self.get('coordinator_memories', mid)
            if old['status'] != 'ACTIVE' or old['version'] != body.expected_version:
                raise HTTPException(409, 'Memory version conflict')
            self.store.update('coordinator_memories', mid, {'status': 'SUPERSEDED'}, old['version'])
            corrected = self.insert('coordinator_memories', {**{k: old.get(k) for k in ('normalized_key', 'sensitivity', 'valid_until')}, 'statement': body.statement, 'origin': 'user_correction', 'source_refs': data['source_refs'], 'corrects_id': mid, 'version': old['version']+1, 'status': 'ACTIVE', 'verification_status': 'USER_STATED', 'review_note': '未经人工抽验'})
            for conflict in self.owned('coordinator_conflicts'):
                if conflict['existing_id'] == mid and conflict['status'] == 'UNRESOLVED':
                    self.store.update('coordinator_conflicts', conflict['conflict_id'], {'status': 'RESOLVED_BY_USER', 'correction_id': corrected['memory_id']})
            self.audit('coordinator.memory.corrected', corrected['memory_id'], {'corrects_id': mid, 'source_refs': data['source_refs']})
            return corrected

    def message(self, body):
        # Keep retries from invoking the synchronous provider twice concurrently.
        with LOCK:
            return self._message(body)

    def _message(self, body):
        data = body.model_dump(mode='json'); guard(data)
        with LOCK, self.store.transaction():
            self.get('coordinator_sessions', body.session_id); self.get('coordinator_threads', body.thread_id)
            key = 'message:'+body.dedupe_key
            previous = next((m for m in self.owned('coordinator_messages') if m.get('dedupe_key') == key), None)
            fingerprint = digest(data)
            if previous:
                if previous['input_hash'] != fingerprint:
                    raise HTTPException(409, 'Idempotency content conflict')
                item = previous
            else:
                item = self.insert('coordinator_messages', {**data, 'dedupe_key': key, 'role': 'user', 'source_session_id': body.session_id, 'input_hash': fingerprint, 'status': 'PENDING'})
                if data.get('inspection_for'):
                    from services.control_plane.start_conditions import record_note
                    record_note(self.store, item)
                self.audit('coordinator.message.received', item['message_id'], {'thread_id': body.thread_id})
            if item.get('response'):
                return item['response']
        from services.coordinator.schemas import TriggerInput
        self.trigger(TriggerInput(kind='message', dedupe_key=item['message_id'], source_id=body.thread_id, fingerprint=fingerprint))
        if self.model is None or self.get('coordinator_sessions', body.session_id)['harness'].lower() != 'web':
            raise HTTPException(503, {'status': 'UNCONFIGURED', 'message_id': item['message_id'], 'thread_id': body.thread_id, 'message': 'Web Provider 未配置；消息已保存。宿主请通过 respond 提交实际回复。'})
        context = {'coordinator_id': COORDINATOR, 'profile': self.profile(), 'messages': self.history(body.thread_id)['messages'][-40:], 'memories': self.memories(), 'context_policy': 'necessary_authorized_snapshot_only'}
        try:
            output = self.model(context)
            guard(output)
            response = ResponseInput.model_validate({**output, 'session_id': body.session_id, 'dedupe_key': 'model:'+item['message_id']})
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, {'status': 'PROVIDER_ERROR', 'message_id': item['message_id'], 'thread_id': body.thread_id}) from None
        return self.respond(item['message_id'], response, provider=True)

    def respond(self, mid, body, provider=False, *, draft=False, draft_project_id=None):
        from services.coordinator.schemas import validate_route
        data = body.model_dump(mode='json'); guard(data)
        payload = validate_route(body.proposal)
        with LOCK, self.store.transaction():
            source = self.get('coordinator_sessions', body.session_id)
            original = self.get('coordinator_messages', mid)
            if 'dot' in original and not draft:
                raise HTTPException(409, 'Use the original draft workflow')
            if original['role'] != 'user':
                raise HTTPException(409, 'Only user messages accept responses')
            if source['harness'].lower() == 'web' and not provider:
                raise HTTPException(403, 'Web replies require the configured Provider')
            key = 'response:'+body.dedupe_key
            fingerprint = digest({'message_id': mid, **data})
            previous = next((m for m in self.owned('coordinator_messages') if m.get('dedupe_key') == key), None)
            if previous:
                if previous['input_hash'] != fingerprint:
                    raise HTTPException(409, 'Idempotency content conflict')
                return previous['response']
            if original.get('response'):
                raise HTTPException(409, 'Message already answered')
            route = body.proposal.route
            if original.get('inspection_for') and (route != 'direct_answer' or body.session_id != original['session_id']):
                raise HTTPException(409, 'A scoped inspection note cannot authorize another action')
            if draft_project_id is not None:
                if not draft or route != 'project' or 'plan' in payload:
                    raise HTTPException(409, 'Registration cannot authorize execution')
                effect = self.get_draft_registration(draft_project_id, mid, payload)
            elif route == 'memory_query':
                effect = {'items': self.memories(payload.get('query', ''))}
            elif route == 'direct_answer':
                effect = {'project_created': False}
            elif route == 'schedule' and not payload.get('project_id'):
                effect = self.insert('coordinator_schedules', {**payload, 'status': 'ACTIVE', 'timezone': self.profile()['timezone'], 'origin_thread_id': original['thread_id']})
            else:
                effect = self.kernel.call(route, payload, 'coordinator:'+mid)
                if route == 'schedule' and effect.get('schedule_id'):
                    schedule = self.get('coordinator_schedules', effect['schedule_id'])
                    if not schedule.get('origin_thread_id'):
                        effect = self.store.update('coordinator_schedules', schedule['schedule_id'], {'origin_thread_id': original['thread_id']}, schedule['version'])
            guard(effect)
            assistant_id = new_id()
            result = {'message_id': mid, 'assistant_message_id': assistant_id, 'thread_id': original['thread_id'], 'route': route, 'content': body.content, 'effect': effect, 'status': 'RESPONDED', 'review_note': '未经人工抽验'}
            self.insert('coordinator_messages', {'message_id': assistant_id, 'thread_id': original['thread_id'], 'role': 'assistant', 'source_session_id': body.session_id, 'in_reply_to': mid, 'content': body.content, 'proposal': data['proposal'], 'usage': data['usage'], 'dedupe_key': key, 'input_hash': fingerprint, 'response': result, 'review_note': '未经人工抽验'})
            self.store.update('coordinator_messages', mid, {'status': 'RESPONDED', 'response': result})
            for trigger in self.owned('coordinator_triggers'):
                if trigger['kind'] == 'message' and trigger['dedupe_key'] == 'trigger:'+mid:
                    self.store.update('coordinator_triggers', trigger['trigger_id'], {'semantic_status': 'RESPONDED', 'assistant_message_id': assistant_id})
            self.audit('coordinator.response.recorded', assistant_id, {'route': route, 'source_session_id': body.session_id})
            return result

    def get_draft_registration(self, project_id, message_id, payload):
        from services.control_plane.host_common import get
        project = get(self.store, 'projects', project_id)
        if (project.get('metadata', {}).get('draft_registration') != message_id
                or project['status'] != 'DRAFT'):
            raise HTTPException(409, 'Registration does not belong to this message')
        return self.store.update('projects', project_id, payload)

    def briefing(self, *, update_index=True):
        snapshot = self.kernel.call('snapshot', {}, 'snapshot:'+new_id()); guard(snapshot)
        with LOCK, self.store.transaction():
            for project in snapshot.get('projects', []) if update_index else ():
                pid = project['project_id']; index_id = 'project:'+pid
                row = {'index_id': index_id, 'owner_id': OWNER, 'project': project, 'source_ref': {'type': 'kernel_project', 'project_id': pid}}
                if any(x['index_id'] == index_id for x in self.owned('coordinator_project_index')):
                    self.store.update('coordinator_project_index', index_id, row)
                else:
                    self.insert('coordinator_project_index', row)
        return {'coordinator_id': COORDINATOR, 'projects': snapshot.get('projects', []), 'open_items': self.owned('coordinator_open_items'), 'decisions': [d for d in snapshot.get('decisions', []) if d.get('status') == 'PENDING'], 'routines': snapshot.get('routines', []) + self.owned('coordinator_schedules'), 'deliveries': [a for a in snapshot.get('artifacts', []) if a.get('review_status') in ('PASSED', 'AI_REVIEWED')], 'reports': snapshot.get('reports', []), 'pending_triggers': [t for t in self.trigger_summaries() if t['kind'] != 'message' and t['gate'] == 'PASS' and t['semantic_status'] in ('HOST_ASSESSMENT_REQUIRED', 'CLAIMED')], 'routine_reports': [m for m in self.owned('coordinator_messages') if m.get('source_trigger_id')], 'review_note': '未经人工抽验'}

    def trigger_summaries(self):
        result = []
        for trigger in self.owned('coordinator_triggers'):
            summary = {key: trigger[key] for key in ('trigger_id', 'kind', 'source_id', 'gate', 'semantic_status', 'created_at', 'lease_expires_at', 'version') if key in trigger}
            summary['waiting_status'] = 'HOST_PROCESSING' if trigger['semantic_status'] == 'CLAIMED' and utc(trigger['lease_expires_at']) > now() else 'WAITING_HOST'
            result.append(summary)
        return result

    def _trigger_context(self, trigger):
        profile = self.profile()
        if profile['proactive_mode'] != 'assist':
            raise HTTPException(403, 'Routine assessment requires assist mode')
        settings = self.store.list('settings', 'setting_id', 'execution')
        if settings and not settings[-1]['enabled']:
            raise HTTPException(403, 'New routine assessment is paused')
        source_refs = [{'type': 'coordinator_trigger', 'trigger_id': trigger['trigger_id']}]
        schedule = None
        if trigger['kind'] == 'schedule':
            schedule = self.get('coordinator_schedules', trigger['source_id'])
            if schedule['status'] != 'ACTIVE' or utc(schedule['due_at']) > now():
                raise HTTPException(409, 'Schedule is paused or no longer due')
            source_refs.append({'type': 'coordinator_schedule', 'schedule_id': schedule['schedule_id'], 'version': schedule['version']})
        snapshot = self.kernel.call('snapshot', {}, 'routine-context:'+trigger['trigger_id']); guard(snapshot)
        fields = {'projects': ('project_id', 'title', 'goal', 'status', 'version'),
                  'decisions': ('decision_id', 'project_id', 'status', 'reason'),
                  'routines': ('routine_id', 'project_id', 'name', 'status', 'enabled', 'version'),
                  'artifacts': ('artifact_id', 'project_id', 'name', 'sha256', 'review_status', 'version'),
                  'reports': ('report_id', 'artifact_id', 'project_id', 'name', 'sha256', 'version'),
                  'attempts': ('attempt_id', 'task_id', 'project_id', 'status', 'reconciliation_status')}
        project_id = schedule.get('project_id') if schedule else None
        context = {name: [{key: row[key] for key in keys if key in row} for row in snapshot.get(name, [])
                          if not project_id or row.get('project_id') == project_id] for name, keys in fields.items()}
        for project in context['projects']:
            source_refs.append({'type': 'kernel_project', 'project_id': project['project_id'], 'version': project.get('version', 1)})
        for artifact in context['artifacts']:
            source_refs.append({'type': 'kernel_artifact', 'artifact_id': artifact['artifact_id'], 'sha256': artifact.get('sha256')})
        context.update(coordinator_id=COORDINATOR, profile={key: profile[key] for key in ('timezone', 'proactive_mode', 'preferences', 'version')},
                       memories=self.memories(), schedule=schedule, trigger={key: trigger[key] for key in ('trigger_id', 'kind', 'source_id', 'fingerprint')})
        guard(context)
        return context, source_refs

    def claim_trigger(self, body):
        from services.control_plane.host import locked
        data = body.model_dump(mode='json'); guard(data)
        with LOCK, self.store.transaction():
            locked(self.store)
            session = self.get('coordinator_sessions', body.session_id)
            if session['harness'].lower() == 'web':
                raise HTTPException(403, 'Routine requires an actual host assessor')
            self.get('coordinator_threads', body.thread_id)
            trigger = self.get('coordinator_triggers', body.trigger_id)
            if trigger['kind'] == 'message' or trigger['gate'] != 'PASS':
                raise HTTPException(409, 'Trigger is not eligible for routine assessment')
            if trigger['semantic_status'] not in ('HOST_ASSESSMENT_REQUIRED', 'CLAIMED'):
                raise HTTPException(409, 'Trigger already consumed')
            schedule = self.get('coordinator_schedules', trigger['source_id']) if trigger['kind'] == 'schedule' else None
            if schedule:
                require_local(self.store, schedule.get('project_id'))
            origin = (schedule or {}).get('origin_thread_id') or trigger.get('origin_thread_id') or trigger.get('thread_id') or body.thread_id
            if body.thread_id != origin:
                raise HTTPException(409, 'Routine reports must remain in the originating thread')
            if schedule and not schedule.get('origin_thread_id'):
                self.store.update('coordinator_schedules', schedule['schedule_id'], {'origin_thread_id': origin}, schedule['version'])
            context, source_refs = self._trigger_context(trigger)
            key = 'routine-claim:'+body.dedupe_key
            prior = next((c for c in self.owned('coordinator_commands') if c['command_id'] == key), None)
            if prior:
                if prior['input_hash'] != digest(data):
                    raise HTTPException(409, 'Claim idempotency conflict')
                order = prior['result']
                if trigger['semantic_status'] != 'CLAIMED' or trigger.get('fencing_token') != order['fencing_token'] or utc(trigger['lease_expires_at']) <= now():
                    raise HTTPException(409, 'Claim is no longer active')
                if digest(context) != order['context_hash']:
                    raise HTTPException(409, 'Routine context changed')
                return order
            if trigger['semantic_status'] == 'CLAIMED' and utc(trigger['lease_expires_at']) > now():
                if trigger.get('session_id') != body.session_id or trigger['context_hash'] == digest(context):
                    raise HTTPException(409, 'Trigger is already owned')
            order = {'trigger_id': body.trigger_id, 'session_id': body.session_id, 'thread_id': body.thread_id,
                     'lease_id': new_id(), 'fencing_token': new_id(), 'lease_expires_at': (now()+timedelta(seconds=body.lease_seconds)).isoformat(),
                     'expected_version': trigger['version']+1, 'context_hash': digest(context), 'context': context,
                     'source_refs': source_refs, 'review_note': '未经人工抽验'}
            self.store.update('coordinator_triggers', body.trigger_id, {key: order[key] for key in ('session_id', 'thread_id', 'lease_id', 'fencing_token', 'lease_expires_at', 'context_hash', 'source_refs')} | {'semantic_status': 'CLAIMED', 'origin_thread_id': origin}, trigger['version'])
            self.insert('coordinator_commands', {'command_id': key, 'input_hash': digest(data), 'result': order})
            self.audit('coordinator.trigger.claimed', body.trigger_id, {'session_id': body.session_id, 'lease_id': order['lease_id']})
            return order

    def assess_trigger(self, trigger_id, body):
        from services.control_plane.host import locked
        from packages.contracts.v2 import RouteProposal
        from services.coordinator.schemas import validate_route
        data = body.model_dump(mode='json'); guard(data)
        with LOCK, self.store.transaction():
            locked(self.store)
            self.get('coordinator_sessions', body.session_id)
            trigger = self.get('coordinator_triggers', trigger_id)
            if trigger['kind'] == 'schedule':
                require_local(self.store, self.get('coordinator_schedules', trigger['source_id']).get('project_id'))
            key = 'routine-assessment:'+body.dedupe_key
            fingerprint = digest({'trigger_id': trigger_id, **data})
            prior = next((c for c in self.owned('coordinator_commands') if c['command_id'] == key), None)
            if prior:
                if prior['input_hash'] != fingerprint:
                    raise HTTPException(409, 'Assessment idempotency conflict')
                return prior['result']
            if trigger['semantic_status'] != 'CLAIMED' or trigger.get('session_id') != body.session_id:
                raise HTTPException(409, 'Trigger is not claimed by this session')
            if trigger['lease_id'] != body.lease_id or trigger['fencing_token'] != body.fencing_token or trigger['version'] != body.expected_version or utc(trigger['lease_expires_at']) <= now():
                raise HTTPException(409, 'Routine lease expired or stale fencing/version')
            context, _ = self._trigger_context(trigger)
            if digest(context) != trigger['context_hash']:
                raise HTTPException(409, 'Routine context changed; reclaim with current context')
            allowed = {digest(ref) for ref in trigger['source_refs']}
            if any(digest(ref) not in allowed for ref in body.source_refs):
                raise HTTPException(422, 'Assessment references unauthorized context')
            result = {'trigger_id': trigger_id, 'semantic_status': {'SILENT': 'SILENT', 'REPORT': 'REPORTED', 'DECISION': 'DECISION_PENDING'}[body.outcome],
                      'external_delivery_status': 'NOT_REQUESTED', 'review_note': '未经人工抽验'}
            if body.outcome == 'REPORT':
                message = self.insert('coordinator_messages', {'thread_id': trigger['thread_id'], 'role': 'assistant', 'content': body.content,
                    'source_trigger_id': trigger_id, 'source_session_id': body.session_id, 'source_refs': data['source_refs'],
                    'usage': data['usage'], 'trace_id': body.trace_id, 'dedupe_key': 'routine-report:'+trigger_id, 'review_note': '未经人工抽验'})
                result['assistant_message_id'] = message['message_id']
            elif body.outcome == 'DECISION':
                payload = validate_route(RouteProposal(route='decision', reason=body.reason, payload=body.decision.model_dump()))
                if payload['project_id'] not in {project['project_id'] for project in context['projects']}:
                    raise HTTPException(403, 'Decision project is outside routine context')
                effect = self.kernel.call('decision', payload, 'routine-decision:'+trigger_id); guard(effect)
                result['effect'] = effect
            self.store.update('coordinator_triggers', trigger_id, {'semantic_status': result['semantic_status'], 'assessment': data,
                'assessment_result': result, 'notify': False, 'consumed_at': now().isoformat()}, trigger['version'])
            self.insert('coordinator_commands', {'command_id': key, 'input_hash': fingerprint, 'result': result})
            self.audit('coordinator.trigger.assessed', trigger_id, {'outcome': body.outcome, 'session_id': body.session_id, 'trace_id': body.trace_id})
            return result

    def trigger(self, body):
        from services.control_plane.host import locked
        data = body.model_dump(mode='json'); guard(data)
        if not body.force:
            data.pop('force')  # Preserve fingerprints of pre-force API inputs.
        with LOCK, self.store.transaction():
            locked(self.store)
            key = 'trigger:'+body.dedupe_key
            command_key = 'trigger-input:'+body.dedupe_key
            input_hash = digest(data)
            command = next((c for c in self.owned('coordinator_commands') if c['command_id'] == command_key), None)
            if command and command['input_hash'] != input_hash:
                raise HTTPException(409, 'Trigger idempotency conflict')
            old = next((t for t in self.owned('coordinator_triggers') if t['dedupe_key'] == key), None)
            if old and old['input_hash'] != input_hash:
                raise HTTPException(409, 'Trigger idempotency conflict')
            if command:
                old = self.get('coordinator_triggers', command['trigger_id'])
            schedule, event_key = None, None
            fingerprint, occurrence = body.fingerprint, data['due_at']
            if body.kind == 'schedule':
                schedule = self.get('coordinator_schedules', body.source_id)
                require_local(self.store, schedule.get('project_id'))
                if not body.due_at or utc(body.due_at) != utc(schedule['due_at']):
                    raise HTTPException(422, 'Trigger due_at must match its real Schedule occurrence')
                occurrence = utc(schedule['due_at']).isoformat()
                event_key = 'schedule:'+body.source_id+':'+occurrence
                fingerprint = digest({'schedule_id': body.source_id, 'scheduled_at': occurrence})
                canonical = next((t for t in self.owned('coordinator_triggers') if t['kind'] == 'schedule' and t['source_id'] == body.source_id
                                  and t.get('due_at') and utc(t['due_at']) == utc(occurrence)), None)
                if old and canonical and old['trigger_id'] != canonical['trigger_id']:
                    raise HTTPException(409, 'Trigger idempotency conflict')
                old = canonical or old

            def gate():
                prior = [t for t in self.owned('coordinator_triggers') if t['source_id'] == body.source_id and t['kind'] == body.kind
                         and t['gate'] == 'PASS' and (not old or t['trigger_id'] != old['trigger_id'])]
                if occurrence and utc(occurrence) > now():
                    return 'NOT_DUE'
                if not body.force and prior and prior[-1]['fingerprint'] == fingerprint:
                    return 'NO_CHANGE'
                if body.kind != 'message' and self.profile()['proactive_mode'] == 'observe':
                    return 'OBSERVE'
                return 'PASS'

            if old:
                if old['semantic_status'] == 'NOT_REQUESTED' and old['gate'] in ('OBSERVE', 'NOT_DUE'):
                    if schedule and schedule['status'] != 'ACTIVE':
                        raise HTTPException(409, 'Schedule is paused')
                    current_gate = gate()
                    if current_gate != old['gate']:
                        previous_gate = old['gate']
                        old = self.store.update('coordinator_triggers', old['trigger_id'], {'gate': current_gate,
                            'fingerprint': fingerprint, 'semantic_status': 'HOST_ASSESSMENT_REQUIRED' if current_gate == 'PASS' else 'NOT_REQUESTED'}, old['version'])
                        self.audit('coordinator.trigger.regated', old['trigger_id'], {'previous_gate': previous_gate, 'gate': current_gate})
                if not command:
                    self.insert('coordinator_commands', {'command_id': command_key, 'input_hash': input_hash, 'trigger_id': old['trigger_id']})
                if old['dedupe_key'] != key:
                    return {**old, 'canonical_trigger_id': old['trigger_id'], 'canonical_gate': old['gate'], 'gate': 'NO_CHANGE', 'duplicate': True}
                return old
            if schedule and schedule['status'] != 'ACTIVE':
                raise HTTPException(409, 'Schedule is paused')
            current_gate = gate()
            trigger = self.insert('coordinator_triggers', {**data, 'due_at': occurrence, 'fingerprint': fingerprint,
                **({'event_key': event_key} if event_key else {}), 'dedupe_key': key, 'input_hash': input_hash,
                'gate': current_gate, 'notify': False, 'semantic_status': 'HOST_ASSESSMENT_REQUIRED' if current_gate == 'PASS' else 'NOT_REQUESTED'})
            self.insert('coordinator_commands', {'command_id': command_key, 'input_hash': input_hash, 'trigger_id': trigger['trigger_id']})
            self.audit('coordinator.trigger.gated', trigger['trigger_id'], {'gate': current_gate, 'kind': body.kind})
            return trigger

    def watchdog(self, stale_seconds):
        snapshot = self.kernel.call('snapshot', {}, 'watchdog:'+new_id())
        items = []
        for attempt in snapshot.get('attempts', []):
            if attempt.get('status') not in ('RUNNING', 'LEASED', 'BLOCKED'):
                continue
            heartbeat = attempt.get('heartbeat_at') or attempt.get('updated_at') or attempt.get('created_at')
            reason = 'RECOVERY_ERROR' if attempt.get('recovery_error') else 'HEARTBEAT_UNAVAILABLE' if not heartbeat else 'STALLED' if utc(heartbeat) < now()-timedelta(seconds=stale_seconds) else None
            if reason:
                item_id = 'watchdog:'+attempt['attempt_id']+':'+reason
                with LOCK:
                    known = next((i for i in self.owned('coordinator_open_items') if i['item_id'] == item_id), None)
                    item = known or self.insert('coordinator_open_items', {'item_id': item_id, 'attempt_id': attempt['attempt_id'], 'project_id': attempt.get('project_id'), 'reason': reason, 'status': 'OPEN', 'source_ref': {'type': 'kernel_attempt', 'attempt_id': attempt['attempt_id']}, 'review_note': '未经人工抽验'})
                items.append(item)
        return {'items': items, 'authority_changed': False, 'review_note': '未经人工抽验'}
