"""Target setup never needs a real model server or key."""
from contextlib import contextmanager

import httpx
import pytest

from web import targets
from web.tests.test_versioned_baselines import console, submit


def save(client, obj, **changes):
    result = client.patch('/api/objects/' + obj, json=dict(
        name='供应商 A', url='https://fixture.example/prefix/v1/chat/completions', **changes))
    assert result.status_code == 200, result.text
    return result.json()


def test_saved_object_discovery_never_leaks_key_or_changes_choices(console, monkeypatch):
    client, _, obj = console
    save(client, obj, api_key='secret-123', is_official=True)
    assert save(client, obj)['is_official'] is True
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append((method, url, kwargs))
        data = [{'id': 'a'}, {'id': 'b', 'owner': 'secret-123'}, {'id': 'a'}, {'id': 'secret-123-12'},
                {}, None, {'id': '\ninvalid'}, {'id': 'x' * 301}]
        yield httpx.Response(200, json={'data': data}, request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, 'stream', stream)
    path = '/api/objects/' + obj + '/models'
    assert client.post(path, json={'url': 'https://other.invalid'}).status_code == 422
    assert client.post(path, json={'channel': 'invalid/channel'}).status_code == 422
    for channel, suffix in [('', ''), ('-12', '-12')]:
        result = client.post(path, json={'channel': channel})
        assert result.json() == {'models': ['a', 'b']}
        method, url, config = calls[-1]
        assert method == 'GET' and url == 'https://fixture.example/prefix/v1/models'
        assert config['headers']['Authorization'] == 'Bearer secret-123' + suffix
        assert not config['follow_redirects']
    assert len(calls) == 2
    assert client.get('/api/targets').json()['routes'] == []


@pytest.mark.parametrize('status', [200, 302, 401, 500])
def test_failed_list_never_echoes_upstream(console, monkeypatch, status):
    client, _, obj = console
    save(client, obj, api_key='do-not-send')

    @contextmanager
    def stream(method, url, **kwargs):
        yield httpx.Response(status, text='do-not-send', request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, 'stream', stream)
    result = client.post(f'/api/objects/{obj}/models', json={})
    assert result.status_code == 422 and 'do-not-send' not in result.text and '直接输入' in result.text


def test_target_first_success_is_scoped_and_frozen(console):
    client, store, obj = console
    save(client, obj, is_official=True, api_key='sk-fake')
    payload = dict(mode='consistency', object_id=obj, model='endpoint-id', standard_model='GLM-5.4',
                   provider_name='供应商 A', options={'operation': 'direct'},
                   target_b=dict(object_id=obj, model='endpoint-id', provider_name='供应商 B',
                                 channel='-12', standard_model='自定义型号'), case_ids=['openai__basic_chat'])
    denied = client.post('/api/tasks', json={**payload, 'provider_name': '<invalid>'})
    assert denied.status_code == 422 and not client.get('/api/targets').json()['routes']
    result = client.post('/api/tasks', json=payload)
    assert result.status_code == 201, result.text
    task = result.json()
    assert task['object']['is_official'] and task['target_b']['is_official']
    assert task['spec']['model'] == 'endpoint-id'
    assert task['spec']['standard_model'] == 'glm-5.4'
    assert 'channel' not in task['spec']['options']
    assert task['spec']['target_b']['standard_model'] == '自定义型号'
    assert task['spec']['target_b']['channel'] == '12'
    assert 'sk-fake' not in result.text
    save(client, obj, is_official=False)
    store.execute("UPDATE tasks SET status='succeeded'")
    current = client.get('/api/targets').json()
    assert '自定义型号' in current['standards']
    routes = {r['channel']: r for r in current['routes']}
    assert routes['']['models'] == [dict(model='endpoint-id', standard_model='glm-5.4')]
    assert routes['12']['provider_name'] == '供应商 B'
    assert routes['12']['models'] == [dict(model='endpoint-id', standard_model='自定义型号')]
    followup = store.task(submit(console, mode='eval', model='endpoint-id'))
    assert followup['spec']['standard_model'] == 'glm-5.4' and not followup['object']['is_official']
    assert store.task(task['id'])['object']['is_official']
    client.delete('/api/objects/' + obj)
    assert client.get('/api/targets').json()['routes'] == []
    replay = client.post('/api/tasks/' + task['id'] + '/replay', json=payload)
    assert replay.status_code == 201 and replay.json()['object']['is_official']
    assert client.get('/api/targets').json()['routes'] == []


def test_standard_alias_used_for_baseline_without_rewriting_request(console):
    client, store, _ = console
    alias = 'zhipu/GLM-5.4-thinking-20261201'
    assert targets.recognize('other/GLM-5.4', targets.standards(store)) == ''
    assert targets.recognize('glm-5.4-flash', ['glm-5.4']) == ''
    for mode in ('perf', 'eval'):
        task = store.task(submit(console, mode=mode, model=alias, baseline='latest'))
        assert task['spec']['model'] == alias and task['spec']['standard_model'] == 'glm-5.4'
        assert client.get('/api/tasks/' + task['id'] + '/baseline').json()['reference']['model'] == 'glm-5.4'
