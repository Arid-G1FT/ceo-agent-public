"""QA verification script for M1 - run by 白砚 independently."""
import json
import hashlib
import urllib.request
from pathlib import Path


def verify_artifacts():
    """Verify Artifact SHA-256 consistency from QA rerun demos."""
    with open('docs/evidence/m1-qa-rerun-demos.json', 'r', encoding='utf-8') as f:
        data = json.load(f)

    results = []
    for demo in data['demos']:
        demo_result = {
            'demo': demo['demo'],
            'real_kimi_requests': demo['real_kimi_requests'],
            'simulated_only': demo['simulated_only'],
            'final_task_statuses': demo['final_task_statuses'],
            'artifacts': [],
        }
        for artifact in demo['artifact_sha256_verified']:
            path = Path(artifact['storage_path'])
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            match = actual == artifact['sha256']
            demo_result['artifacts'].append({
                'artifact_id': artifact['artifact_id'],
                'sha256_match': match,
            })
        results.append(demo_result)
    return results


def verify_sse():
    """Verify SSE endpoint works."""
    req = urllib.request.Request(
        'http://127.0.0.1:8000/api/v1/projects',
        data=json.dumps({'title': 'QA SSE test', 'goal': 'test SSE'}).encode(),
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    with urllib.request.urlopen(req) as resp:
        project = json.loads(resp.read())
        pid = project['project_id']

    req = urllib.request.Request(
        f'http://127.0.0.1:8000/api/v1/projects/{pid}/events/stream',
        headers={'Accept': 'text/event-stream'},
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        lines = []
        for i, line in enumerate(resp):
            decoded = line.decode().strip()
            lines.append(decoded)
            if i >= 5:
                break
        return {
            'status': resp.status,
            'content_type': resp.headers.get('content-type', ''),
            'first_lines': lines,
        }


def verify_identity_binding():
    """Verify cross-attempt evidence/review rejection."""
    base = 'http://127.0.0.1:8000'

    def call(method, path, body=None):
        data = json.dumps(body).encode() if body else None
        req = urllib.request.Request(
            base + path, data=data, method=method,
            headers={'Content-Type': 'application/json'},
        )
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    # Create project and plan
    status, project = call('POST', '/api/v1/projects', {'title': 'QA identity test', 'goal': 'test'})
    status, plan = call('POST', f'/api/v1/projects/{project["project_id"]}/plan', {'complex': False, 'tasks': []})
    if 'tasks' not in plan:
        # plan might be an error response
        return {'error': f'plan creation failed: status={status}, body={plan}'}
    task_id = plan['tasks'][0]['task_id']

    # Create two attempts
    status, first = call('POST', f'/api/v1/tasks/{task_id}/attempts', {'provider': 'fake'})
    status, second = call('POST', f'/api/v1/tasks/{task_id}/attempts', {'provider': 'fake'})

    # Try cross-attempt evidence (should fail)
    status, _ = call('POST', f'/api/v1/attempts/{second["attempt_id"]}/evidence', {
        'artifact_id': first['artifact_ids'][0],
        'statement': 'wrong attempt',
    })
    cross_evidence_rejected = (status == 409)

    # Attach evidence to first attempt
    status, evidence = call('POST', f'/api/v1/attempts/{first["attempt_id"]}/evidence', {
        'artifact_id': first['artifact_ids'][0],
        'statement': 'right attempt',
    })

    # Try cross-attempt review (should fail)
    status, _ = call('POST', f'/api/v1/attempts/{second["attempt_id"]}/reviews', {
        'reviewer_type': 'KIMI_AI',
        'reviewer_id': 'independent',
        'status': 'AI_REVIEWED',
        'evidence_refs': [evidence['evidence_id']],
        'findings': [],
    })
    cross_review_rejected = (status == 409)

    # Try direct DONE patch (should fail)
    status, _ = call('PATCH', f'/api/v1/tasks/{task_id}', {'status': 'DONE'})
    direct_done_rejected = (status == 409)

    return {
        'cross_attempt_evidence_rejected': cross_evidence_rejected,
        'cross_attempt_review_rejected': cross_review_rejected,
        'direct_done_patch_rejected': direct_done_rejected,
    }


if __name__ == '__main__':
    print('=== Artifact SHA-256 Verification ===')
    for r in verify_artifacts():
        print(f"  {r['demo']}: real_kimi={r['real_kimi_requests']}, simulated={r['simulated_only']}, statuses={r['final_task_statuses']}")
        for a in r['artifacts']:
            print(f"    Artifact {a['artifact_id'][:8]}...: SHA256 match={a['sha256_match']}")

    print('\n=== SSE Verification ===')
    sse = verify_sse()
    print(f"  Status: {sse['status']}, Content-Type: {sse['content_type']}")
    for l in sse['first_lines']:
        print(f"    {l}")

    print('\n=== Identity Binding Verification ===')
    binding = verify_identity_binding()
    for k, v in binding.items():
        print(f"  {k}: {v}")
