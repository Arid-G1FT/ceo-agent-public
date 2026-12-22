"""Deterministic local Kernel commands, sharing the Coordinator transaction.

No Provider invocation, HTTP loopback recursion, notification, or approval here.
"""
from fastapi import HTTPException
from pydantic import ValidationError

from packages.contracts.schemas import Decision, Goal, Project, new_id
from packages.contracts.v2 import RouteProposal
from services.control_plane.host import PlanProposal, apply_plan, get, locked
from services.control_plane.planning import require_legacy_decision
from services.coordinator.core import digest, guard, primary, require_local, utc
from services.coordinator.schemas import validate_route


def convert_plan(plan, goal):
    """Validate the frozen V1 plan input before atomically writing a host plan."""
    if set(plan) - {'complex', 'scale_down_no_benefit', 'tasks'}:
        raise HTTPException(422, 'Unknown plan field')
    specs = plan.get('tasks') or [{'title': '完成目标', 'description': goal}]
    if plan.get('complex') and not plan.get('tasks'):
        raise HTTPException(422, 'Complex host plan requires explicit model-proposed tasks')
    nodes, tasks = [], []
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict) or set(spec) - {'title', 'description', 'dependencies', 'parent_index', 'runtime_profile', 'permissions', 'non_goals'}:
            raise HTTPException(422, 'Invalid plan task')
        parent = spec.get('parent_index')
        dependencies = spec.get('dependencies', [])
        if (parent is not None and (type(parent) is not int or not 0 <= parent < i)) or not isinstance(dependencies, list) or any(type(x) is not int or not 0 <= x < i for x in dependencies):
            raise HTTPException(422, 'Plan references must point to earlier tasks')
        nodes.append({'key': str(i), 'parent': str(parent) if parent is not None else None,
                      'title': spec.get('title', ''), 'profile': spec.get('runtime_profile', 'workflow_worker'),
                      'mission': spec.get('description') or spec.get('title', ''), 'reason': 'Explicit host plan proposal',
                      'permissions': spec.get('permissions', []), 'non_goals': spec.get('non_goals', [])})
        tasks.append({'key': str(i), 'node': str(i), 'title': spec.get('title', ''),
                      'description': spec.get('description') or spec.get('title', ''), 'dependencies': [str(x) for x in dependencies]})
    if plan.get('scale_down_no_benefit'):
        nodes = [{**nodes[0], 'mission': '\n'.join(n['mission'] for n in nodes), 'reason': 'Explicit no-benefit scale down'}]
        tasks = [{**tasks[0], 'description': nodes[0]['mission']}]
    return PlanProposal(nodes=nodes, tasks=tasks)


class KernelGateway:
    def __init__(self, store):
        self.store = store

    def snapshot(self):
        db = self.store
        projects = db.list('projects')
        attempts = db.list('attempts')
        artifacts = []
        for artifact in db.list('artifacts'):
            attempt = next((a for a in attempts if a['attempt_id'] == artifact['attempt_id']), None)
            review = get(db, 'reviews', attempt['review_id']) if attempt and attempt.get('review_id') else None
            trusted = review and review.get('reviewer_type') != 'AGENT_SELF_REVIEW' and review.get('status') == 'AI_REVIEWED' and review.get('conclusion', 'PASSED') == 'PASSED' and not review.get('unverified') and not any(str(f.get('severity', '')).lower() in ('high', 'blocker', 'critical', 'major') for f in review.get('findings', []))
            artifacts.append({**{k: v for k, v in artifact.items() if k != 'storage_path'},
                              'review_status': 'AI_REVIEWED' if trusted else 'UNVERIFIED'})
        reports = [a for a in artifacts if a.get('kind') == 'report' or a.get('content_type') == 'text/markdown']
        return {'projects': projects, 'decisions': db.list('decisions'), 'routines': db.list('routines'),
                'artifacts': artifacts, 'reports': reports, 'attempts': attempts}

    def call(self, action, payload, command_id, *, connection=None):
        guard(payload)
        if not command_id:
            raise HTTPException(422, 'command_id required')
        if action == 'snapshot':
            if payload:
                raise HTTPException(422, 'snapshot takes no arguments')
            return self.snapshot()
        if action not in ('project', 'tool_call', 'schedule', 'decision'):
            raise HTTPException(422, 'Unknown Kernel command')
        try:
            data = validate_route(RouteProposal(route=action, reason='Kernel validation', payload=payload))
            plan = convert_plan(data['plan'], data['goal']) if action == 'project' and data.get('plan') is not None else None
        except (ValidationError, TypeError, KeyError, IndexError):
            raise HTTPException(422, 'Invalid Kernel proposal') from None
        if action == 'tool_call':
            snapshot = self.snapshot()
            pid = data.get('project_id')
            if pid:
                get(self.store, 'projects', pid)
                snapshot = {key: [row for row in rows if row.get('project_id') == pid] for key, rows in snapshot.items()}
            return {'items': snapshot['artifacts']} if data['tool'] == 'artifacts' else snapshot
        db = self.store
        key = 'kernel:'+command_id
        fingerprint = digest({'action': action, 'payload': data})
        with db.transaction():
            locked(db)
            if action in ('decision', 'schedule') and data.get('project_id'):
                if connection is None:
                    require_local(db, data['project_id'])
                else:
                    current = primary(db, data['project_id'])
                    if (current.get('connection_id'), current['epoch']) != connection:
                        raise HTTPException(403, 'Secretary dispatch authority changed')
            prior = db.list('coordinator_commands', 'command_id', key)
            if prior:
                if prior[0]['input_hash'] != fingerprint:
                    raise HTTPException(409, 'Kernel idempotency content conflict')
                return prior[0]['result']
            if action == 'project':
                project = db.insert('projects', Project(**{k: v for k, v in data.items() if k != 'plan'},
                    metadata={'execution_mode': 'host', 'coordinator_command': command_id}))
                pid = project['project_id']
                db.insert('goals', Goal(project_id=pid, description=data['goal']))
                if plan:
                    apply_plan(db, pid, plan)
                result = db.get('projects', pid)
                kind = 'PROJECT_CREATED'
            else:
                pid = data.get('project_id')
                if not pid:
                    raise HTTPException(422, 'Kernel schedule/decision requires project_id')
                project = get(db, 'projects', pid)
                if action == 'decision':
                    require_legacy_decision(project)
                    result = db.insert('decisions', Decision(**data, decision_type='APPROVAL'))
                    kind = 'DECISION_REQUESTED'
                else:
                    nodes = db.list('responsibility_nodes', 'project_id', pid)
                    if not nodes:
                        raise HTTPException(409, 'Project Routine needs an accountable node')
                    utc(data['due_at'])
                    routine = db.insert('routines', {'project_id': pid, 'owner_node_id': nodes[0]['node_id'],
                        'name': data['title'], 'enabled': True, 'status': 'ACTIVE', 'execution_mode': 'host_gate'})
                    result = db.insert('coordinator_schedules', {**data, 'routine_id': routine['routine_id'],
                        'owner_id': 'local-user', 'status': 'ACTIVE', 'timezone': 'Asia/Shanghai'})
                    kind = 'ROUTINE_CREATED'
            db.event(pid, kind, {'source': 'chief-of-staff', 'command_id': command_id}, new_id())
            db.insert('coordinator_commands', {'command_id': key, 'input_hash': fingerprint, 'result': result})
            return result
