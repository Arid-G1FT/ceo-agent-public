"""Windows release checks use fresh stores and the real HTTP routes."""
import pytest
from fastapi.testclient import TestClient

from services.control_plane.main import create_app
from services.control_plane.store import Store


def test_read_only_chat_boot(lab):
    client = TestClient(create_app())
    pid = lab.post('/api/v1/projects', {'goal': 'Read only', 'title': 'Project'})['project_id']
    r = client.get('/api/v2/coordinator/briefing', headers={'X-Workbench-View': 'read'})
    assert r.json()['projects'][0]['project_id'] == pid
    for table in ('coordinator_project_index', 'coordinator_sessions', 'coordinator_threads'):
        assert not lab.db.list(table)


def test_workbench_routing_and_instance(lab, tmp_path):
    from services.control_plane.local_workbench import install, identify
    build = 'a' * 40
    iid = identify(lab.db)
    assert iid == identify(lab.db)
    dist = tmp_path / 'dist'
    (dist / 'assets').mkdir(parents=True)
    (dist / 'index.html').write_text('<!doctype html><head></head>')
    (dist / 'assets/app.js').write_text('app()')
    app = create_app()
    install(app, dist, build, iid)
    client = TestClient(app, base_url='http://127.0.0.1:7100')
    pid = lab.post('/api/v1/projects', {'goal': 'Data', 'title': 'Sample'})['project_id']
    assert iid in client.get('/chat?project=' + pid).text
    assert iid in client.get('/workspace/display?project=' + pid).text
    assert client.get('/assets/app.js').text == 'app()'
    for route in ('/api/missing', '/api/v1/projects/absent', '/health/oops'):
        r = client.get(route)
        assert r.status_code == 404 and r.headers['content-type'].startswith('application/json')
    ready = client.get('/api/v1/workbench/ready').json()
    assert (ready['instance'], ready['build']) == (iid, build)
    assert client.get('/api/v1/projects').json()[0]['project_id'] == pid
    assert client.get('/health').json()['status'] == 'ok'
    assert client.get('/api/v1/workbench/ready', headers={'Host':'example.org'}).status_code == 403
    assert client.post('/api/v1/projects', json={}, headers={'Origin':'https://foreign.test'}).status_code == 403
    request = {'goal': '开发前只规划', 'key': 'new-project'}
    route = '/api/v1/workbench/projects'
    assert client.post(route, json=request).status_code == 403
    headers = {'Origin': 'http://127.0.0.1:7100'}
    draft = client.post(route, json=request, headers=headers).json()
    assert draft['stage'] == 'SCOPING' and draft['version'] == 1
    assert client.post(route, json=request, headers=headers).json() == draft
    url = route + '/' + draft['project_id']
    assert client.get(url).json()['scope'] == ''
    update = {'version': 1, 'scope': 'offline local'}
    assert client.put(url + '/scope', json=update, headers=headers).json()['version'] == 2
    assert client.put(url + '/scope', json=update, headers=headers).status_code == 409
    assert not lab.db.list('tasks')
    with pytest.raises(RuntimeError, match='instance'):
        install(create_app(), dist, build, 'other')


def test_engineering_is_protected_even_before_planning(lab):
    pid = lab.post('/api/v1/projects', {'title':'Engineering', 'goal':'Registered only'})['project_id']
    lab.db.update('projects', pid, {'metadata': {'engineering': {'request': {'key': 'sample'}}}})
    lab.post(f'/api/v1/projects/{pid}/plan', {}, 409)
    assert not Store().list('tasks')

def test_release_matches_clean_backend_and_the_loaded_asset(tmp_path):
    import subprocess
    from scripts.local_kernel import verify_release

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    (tmp_path / ".gitignore").write_text("dist/\n")
    git("add", ".gitignore")
    git("-c", "user.name=Test", "-c", "user.email=test@localhost.invalid", "commit", "-qm", "release")
    sha = git("rev-parse", "HEAD")
    dist = tmp_path / "apps/web/dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<script type="module" crossorigin src="/assets/index-live.js"></script>')
    (dist / "assets/index-old.js").write_text(sha)
    entry = dist / "assets/index-live.js"
    entry.write_text("old")
    with pytest.raises(RuntimeError, match="rebuild"):
        verify_release(tmp_path, sha)
    entry.write_text(sha)
    assert verify_release(tmp_path, sha) == dist
    with pytest.raises(RuntimeError, match="backend"):
        verify_release(tmp_path, "0" * 40)
    (tmp_path / "module.py").write_text("changed")
    with pytest.raises(RuntimeError, match="backend"):
        verify_release(tmp_path, sha)
