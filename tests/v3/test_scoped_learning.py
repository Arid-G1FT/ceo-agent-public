import copy
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from services.control_plane.store import Store
from services.control_plane.domain import DomainError
from tests.test_wp06_wp09_domains import client, project, plan, reviewed_attempt, evaluation_suite
from tests.v2_kernel.test_host import capability, identity, result


STEPS=['trim_names','require_name','dedupe']


def sources(client,pid):
    tasks=Store().list('tasks','project_id',pid) or plan(client,pid,6)['tasks']
    for task in tasks[:2]:
        if not task['attempt_ids']:reviewed_attempt(client,task['task_id'])
    return [{'type':'review','id':item['review_id']} for item in Store().list('reviews')
            if Store().get('tasks',Store().get('attempts',item['attempt_id'])['task_id'])['project_id']==pid]


def selected_project(client):
    p=project(client)
    return Store().update('projects',p['project_id'],{'metadata':{'playbook_asset_key':'customer-cleaning'}})


def candidate(client,pid,refs=None,**extra):
    response=client.post('/api/v1/learning/candidates',json={
        'project_id':pid,'title':'scoped cleaner','source_refs':refs or sources(client,pid),
        'proposed_steps':STEPS,**extra})
    assert response.status_code==201,response.text
    return response.json()


def publish(client,item):
    suite=evaluation_suite(client,item['project_id'])
    response=client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/evaluate",json={'suite_id':suite['suite_id']})
    assert response.status_code==201,response.text
    response=client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/publish",json={})
    assert response.status_code==200,response.text
    return response.json()


@pytest.mark.parametrize('kind',['invented','duplicate','foreign','owner'])
def test_learning_requires_distinct_same_scope_real_sources(client,kind):
    p=project(client)
    refs=sources(client,p['project_id'])
    extra={}
    if kind=='invented':refs=[{'type':'review','id':'r1'},{'type':'review','id':'r2'}]
    if kind=='duplicate':refs=[refs[0],refs[0]]
    if kind=='foreign':refs=sources(client,project(client,'foreign')['project_id'])
    if kind=='owner':extra['owner_id']='someone-else'
    response=client.post('/api/v1/learning/candidates',json={'project_id':p['project_id'],'title':'bad sources',
        'source_refs':refs,'proposed_steps':STEPS,**extra})
    assert response.status_code in (403,409,422),response.text


def test_fixed_evaluation_playbook_and_claim_scope(client):
    p=selected_project(client)
    refs=sources(client,p['project_id'])
    cap=capability(client)
    tasks=Store().list('tasks','project_id',p['project_id'])[2:]
    def claim(task,key):
        r=client.post(f"/api/v2/host/tasks/{task['task_id']}/claim",json={
            'identity':identity(),'capability_id':cap['capability_id'],'idempotency_key':key})
        assert r.status_code==201,r.text
        return r.json()
    # READY siblings allow us to compare pre-publication and post-publication work orders.
    old=claim(tasks[0],'old')
    before=copy.deepcopy(old)
    learned=publish(client,candidate(client,p['project_id'],refs=refs))
    new=claim(tasks[1],'new')
    assert old['playbook']['playbook_id'] is None
    assert new['playbook']['playbook_id']==learned['playbook_id']
    assert new['playbook']['sha256'] and new['playbook']['steps']==STEPS
    assert Store().get('host_work_orders',old['attempt_id'])['order']==before
    context=client.post(f"/api/v1/attempts/{old['attempt_id']}/context",json={}).json()
    assert context['playbook']==before['playbook']
    foreign=project(client,'other scope')
    task=plan(client,foreign['project_id'])['tasks'][0]
    assert claim(task,'foreign')['playbook']['playbook_id'] is None
    book=Store().get('playbooks',learned['playbook_id'])
    assert book['evaluation_hash'] and book['scope']['project_id']==p['project_id']
    with pytest.raises(DomainError):Store().update('playbooks',book['playbook_id'],{'steps':['drop_names']})


def test_concurrent_publish_is_idempotent_and_evaluation_is_pinned(client):
    p=project(client)
    item=candidate(client,p['project_id'])
    suite=evaluation_suite(client,p['project_id'])
    run=client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/evaluate",json={'suite_id':suite['suite_id']}).json()
    assert run['suite_hash']==suite['sha256']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/publish",json={}),range(2)))
    assert [r.status_code for r in results]==[200,200]
    assert results[0].json()['playbook_id']==results[1].json()['playbook_id']
    assert len(Store().list('playbooks'))==1


def test_observe_requires_actual_failure_review_and_rolls_back_future_only(client):
    p=selected_project(client)
    item=publish(client,candidate(client,p['project_id']))
    response=client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/observe",json={'passed':False})
    assert response.status_code==422,response.text
    cap=capability(client)
    task=Store().list('tasks','project_id',p['project_id'])[2]
    order=client.post(f"/api/v2/host/tasks/{task['task_id']}/claim",json={
        'identity':identity(),'capability_id':cap['capability_id'],'idempotency_key':'regression'}).json()
    saved=client.post('/api/v2/host/results',json=result(order)).json()
    capability(client,'reviewer')
    review=client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review",json={
        'identity':identity('reviewer'),'evidence_refs':saved['evidence_ids'],'conclusion':'UNVERIFIED',
        'findings':[{'severity':'high','message':'regression observed'}],'trace_id':'review','idempotency_key':'review'}).json()
    response=client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/observe",json={'review_id':review['review_id']})
    assert response.status_code==200,response.text
    assert response.json()['rollback'] is True
    assert Store().get('host_work_orders',order['attempt_id'])['order']['playbook']['playbook_id']==item['playbook_id']
    task2=Store().list('tasks','project_id',p['project_id'])[3]
    future=client.post(f"/api/v2/host/tasks/{task2['task_id']}/claim",json={
        'identity':identity(),'capability_id':cap['capability_id'],'idempotency_key':'future'}).json()
    assert future['playbook']['playbook_id'] is None


def test_identical_cas_cannot_mutate_immutable_version(client):
    p=selected_project(client)
    item=publish(client,candidate(client,p['project_id']))
    book=Store().get('playbooks',item['playbook_id'])
    try:
        Store().put('playbooks',book,expected_version=book['version'])
    except DomainError:pass
    assert Store().get('playbooks',book['playbook_id'])==book


def test_owner_change_blocks_publication_before_new_artifact_reads(client,monkeypatch):
    p=project(client)
    item=candidate(client,p['project_id'])
    suite=evaluation_suite(client,p['project_id'])
    client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/evaluate",json={'suite_id':suite['suite_id']})
    Store().update('projects',p['project_id'],{'metadata':{'owner_id':'other-owner'}})
    r=client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/publish",json={})
    assert r.status_code==403,r.text
    assert not Store().list('playbooks')


def test_rejected_candidate_cannot_switch_to_weaker_suite(client):
    p=project(client)
    item=candidate(client,p['project_id'],proposed_steps=['drop_names'])
    suite=evaluation_suite(client,p['project_id'])
    assert client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/evaluate",json={'suite_id':suite['suite_id']}).json()['status']=='FAILED'
    weak=client.post('/api/v1/evaluation-suites',json={'project_id':p['project_id'],'name':'weakened',
        'cases':[{'kind':kind,'input':[],'expected':[]} for kind in ['typical','failure','boundary','security','missing']]})
    if weak.status_code==201:
        r=client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/evaluate",json={'suite_id':weak.json()['suite_id']})
        assert r.status_code==409,r.text
    else:assert weak.status_code==422
    assert client.post(f"/api/v1/learning/candidates/{item['candidate_id']}/publish",json={}).status_code==409


def test_evaluation_race_does_not_revert_published_state(client,monkeypatch):
    from services.control_plane import learning
    p=project(client)
    item=candidate(client,p['project_id'])
    suite=evaluation_suite(client,p['project_id'])
    url=f"/api/v1/learning/candidates/{item['candidate_id']}"
    assert client.post(url+'/evaluate',json={'suite_id':suite['suite_id']}).status_code==201
    started,release=threading.Event(),threading.Event()
    original=learning.evaluate_steps
    once=[]
    def gated(*args):
        if not once:
            once.append(True)
            started.set()
            assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(learning,'evaluate_steps',gated)
    with ThreadPoolExecutor(2) as pool:
        evaluating=pool.submit(client.post,url+'/evaluate',json={'suite_id':suite['suite_id']})
        assert started.wait(5)
        publishing=pool.submit(client.post,url+'/publish',json={})
        try:
            # Old implementation publishes while E has read APPROVED and is still computing.
            try:publishing.result(timeout=0.2)
            except TimeoutError:pass
        finally:release.set()
        assert publishing.result().status_code==200
        assert evaluating.result().status_code in (201,409)
    assert Store().get('learning_candidates',item['candidate_id'])['status']=='PUBLISHED'
