"""Direct comparison: independent sides, truthful outcomes, preserved evidence."""
import asyncio
import json
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from tvv.consistency.catalog import DEFAULT_PROFILE, normalize, plan
from tvv.consistency.report import render
from tvv.consistency.runner import execute_pair
from web import connectivity, engine
from web.app import publish_artifacts
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app
from web.tests.test_interface import response, transport

A = {'id': 'a', 'name': '智谱原厂', 'url': 'https://open.bigmodel.cn/api/paas/v4'}
B = {'id': 'b', 'name': '候选供应商', 'url': 'http://b.fixture/v1'}


def pair_spec(cases=None):
    return normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                          target_b=dict(object_id='b', model='glm-5.3-flash-b', provider_name='供应商B'),
                          case_ids=cases or ['openai__basic_chat'],
                          options={'profile': DEFAULT_PROFILE, 'provider-name': '供应商A'}))


def test_pair_defaults_and_missing_second_target():
    s = pair_spec(['openai__basic_chat', 'openai__vlm_image_basic'])
    assert s['options']['operation'] == 'direct'
    assert s['options']['timeout'] == '300'
    assert plan(s)['requests_max'] == 4
    for b in [None, {}, {'object_id': 'b', 'model': ' '}]:
        with pytest.raises(ValueError, match='平台 B'):
            normalize(dict(model='a', case_ids=['openai__basic_chat'], target_b=b))


def test_two_sides_start_concurrently_with_own_credentials_and_models(tmp_path):
    async def run():
        arrived, release, seen = set(), asyncio.Event(), {'a': [], 'b': []}
        def fixture(side):
            async def handle(req):
                body = json.loads(req.content)
                seen[side].append(body)
                assert body['model'] == ('glm-5.3-flash' if side == 'a' else 'glm-5.3-flash-b')
                assert req.headers['authorization'] == 'Bearer key-' + side
                arrived.add(side)
                if len(arrived) == 2:
                    release.set()
                await asyncio.wait_for(release.wait(), .5)
                return httpx.Response(200, json=response('openai', 'OK'))
            return httpx.MockTransport(handle)
        result = await execute_pair(pair_spec(), A, B, ('key-a', 'key-b'), tmp_path, (fixture('a'), fixture('b')))
        assert result['counts'] == {'consistent': 1}
        assert result['requests_sent'] == result['planned_requests'] == 2
        assert all(len(rows) == 1 for rows in seen.values())
    asyncio.run(run())


@pytest.mark.parametrize('change,expected', [
    ('usage_count', 'consistent'),
    ('created_ts', 'consistent'),
    ('finish', 'different'),
    ('missing_role', 'different'),
    ('both_fail', 'consistent'),
    ('error_code', 'different'),
])
def test_comparison_uses_a_observed_behavior_instead_of_preset_pass(change, expected, tmp_path):
    cases = ['openai__error_invalid_param'] if change == 'error_code' else None
    s = pair_spec(cases)
    def modify(data):
        if change == 'usage_count':
            data['usage'].update(prompt_tokens=42, total_tokens=44, prompt_cache_miss_tokens=42)
        elif change == 'created_ts':
            data['created'] = 1799999999
        elif change == 'finish':
            data['choices'][0]['finish_reason'] = 'length'
        elif change == 'missing_role':
            data['choices'][0]['message'].pop('role')
        elif change == 'both_fail':
            data['choices'][0]['message']['content'] = 'wrong'
    ta = transport('openai', mutate=modify if change == 'both_fail' else None)
    tb = transport('openai', mutate=modify)
    if change == 'error_code':
        def error(code):
            return httpx.MockTransport(lambda r: httpx.Response(400, json={'error': {'type': 'invalid_request', 'code': code, 'param':'max_tokens', 'message':'max_tokens must be an integer'}}))
        ta, tb = error('1214'), error('9999')
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (ta, tb)))
    assert report['counts'] == {expected: 1}
    row = report['cases'][0]
    if change == 'both_fail':
        assert row['platform_a']['capture_status'] == row['platform_b']['capture_status'] == 'complete'
    if change == 'error_code':
        assert row['comparison']['severity'] == 'B'
    assert json.loads((tmp_path / 'summary.json').read_text())['status'] == 'completed'


def test_pair_cancellation_keeps_one_side_evidence(tmp_path):
    async def run():
        entered = asyncio.Event()
        async def slow(req):
            entered.set()
            await asyncio.sleep(10)
        task = asyncio.create_task(execute_pair(pair_spec(), A, B, ('', ''), tmp_path, (transport('openai'), httpx.MockTransport(slow))))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    report = json.loads((tmp_path / 'summary.json').read_text())
    row = json.loads((tmp_path / 'openai__basic_chat.json').read_text())
    assert report['status'] == 'interrupted' and report['counts'] == {'inconclusive': 1}
    assert len(row['platform_a']['evidence']) == 1 and not row['platform_b']['evidence']
    assert json.loads((tmp_path / 'progress.json').read_text())['completed'] == 0


def test_pair_secrets_redacted_and_report_escapes_evidence(tmp_path):
    def modify(data):
        data['choices'][0]['message']['content'] = '<script>alert(1)</script> secret-A secret-B'
    s = pair_spec()
    asyncio.run(execute_pair(s, A, B, ('secret-A', 'secret-B'), tmp_path, (transport('openai'), transport('openai', mutate=modify))))
    before = {p.name: p.read_bytes() for p in tmp_path.glob('*.json')}
    html = render(tmp_path, {'id': 'fixture-task', 'spec': s, 'object': A, 'target_b': B})
    assert '供应商A' in html and '供应商B' in html
    assert '平台 A 实际' in html and '平台 B 实际' in html and '实际请求' in html
    assert '<script>alert(1)' not in html and '&lt;script&gt;alert(1)' in html
    assert '[REDACTED]' in html and 'secret-A' not in html and 'secret-B' not in html
    assert before == {p.name: p.read_bytes() for p in tmp_path.glob('*.json')}
    assert all(b'secret-A' not in data and b'secret-B' not in data for data in before.values())


def test_pair_web_connectivity_replay_and_report(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(connectivity, 'check', lambda *args: (calls.append(args) or {'ready': True}))
    app = create_app(tmp_path / 'store', run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        a = client.post('/api/objects', json={**{k: A[k] for k in ('name', 'url')}, 'api_key': 'secret-A'}).json()
        b = client.post('/api/objects', json={**{k: B[k] for k in ('name', 'url')}, 'api_key': 'secret-B'}).json()
        payload = {'mode': 'consistency', 'object_id': a['id'], 'model': 'glm-5.3-flash',
                   'target_b': {'object_id': b['id'], 'model': 'glm-5.3-flash-b', 'provider_name': '供应商B'},
                   'case_ids': ['openai__basic_chat', 'openai__vlm_image_basic', 'openai__param_json_object'],
                   'options': {'profile': DEFAULT_PROFILE}}
        created = client.post('/api/tasks', json=payload)
        assert created.status_code == 201, created.text
        task = created.json()
        folder = app.state.store.directory / 'tasks' / task['id']
        assert task['status'] == 'queued' and not calls
        private = app.state.store.task(task['id'], private=True)
        app.state.runner.preflight(private, threading.Event())
        expected = [
            (a['url'], 'glm-5.3-flash', 'openai', 'secret-A'),
            (b['url'], 'glm-5.3-flash-b', 'openai', 'secret-B'),
        ]
        assert calls == expected
        assert 'secret-' not in created.text
        command, env = engine.prepare_run(task, folder / 'work', private['secrets'])
        assert env['TVV_INTERFACE_KEY'] == 'secret-A' and env['TVV_INTERFACE_KEY_B'] == 'secret-B'
        assert 'secret-' not in (folder / 'work/consistency/input.json').read_text()
        report = asyncio.run(execute_pair(task['spec'], a, b, ('secret-A', 'secret-B'), folder / 'work/consistency/results', (transport('openai'), transport('openai'))))
        assert report['counts'] == {'consistent': 3}
        publish_artifacts(folder / 'work', folder / 'artifacts', private['secrets'])
        app.state.store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task['id'],))
        page = client.get('/api/tasks/' + task['id'] + '/interface-report')
        assert page.status_code == 200 and 'sandbox allow-scripts' in page.headers['content-security-policy']
        dl = client.get('/api/tasks/' + task['id'] + '/interface-report?download=1')
        assert dl.status_code == 200 and 'attachment;' in dl.headers['content-disposition'] and '.html' in dl.headers['content-disposition']
        assert '<!doctype html>' in dl.text and 'secret-' not in dl.text
        assert page.headers['x-frame-options'] == 'SAMEORIGIN'
        assert client.get('/').headers['x-frame-options'] == 'DENY'
        assert '平台 B 实际' in page.text and '官方依据' in page.text and 'secret-' not in page.text
        client.delete('/api/objects/' + a['id'])
        client.delete('/api/objects/' + b['id'])
        calls.clear()
        check = client.post('/api/connectivity', json={'object_id': b['id'], 'model': 'glm-5.3-flash-b', 'protocol': 'openai', 'side': 'b', 'replay_id': task['id']})
        assert check.status_code == 200 and calls == [(b['url'], 'glm-5.3-flash-b', 'openai', 'secret-B')]
        calls.clear()
        replay = client.post('/api/tasks/' + task['id'] + '/replay', json=payload)
        assert replay.status_code == 201, replay.text
        assert replay.json()['target_b'] == task['target_b']
        replay_task = app.state.store.task(replay.json()['id'], private=True)
        assert replay_task['secrets']['api_key_b'] == 'secret-B' and not calls
        app.state.runner.preflight(replay_task, threading.Event())
        assert calls == expected
    with TestClient(app) as guest:
        assert guest.get('/api/tasks/' + task['id'] + '/interface-report').status_code == 401
