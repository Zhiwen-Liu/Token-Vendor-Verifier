"""A live object must still match the version the operator saw at submission."""
from web.tests.test_versioned_baselines import console


def test_delete_requires_the_displayed_object_version_when_provided(console):
    client, _, oid = console
    original, = client.get('/api/objects').json()
    path = '/api/objects/' + oid
    new = client.patch(path, json={'name': 'new', 'url': 'https://changed.invalid/v1'}).json()
    assert client.delete(path, params={'updated': original['updated']}).status_code == 409
    assert client.get('/api/objects').json() == [new]
    assert client.delete(path, params={'updated': new['updated']}).status_code == 200
    assert client.get('/api/objects').json() == []


def test_stale_object_cannot_be_probed_or_queued_but_replay_uses_its_snapshot(console):
    client, store, oid = console
    original, = client.get('/api/objects').json()
    task = dict(mode='eval', object_id=oid, model='glm-5.4', datasets=['arxivmath'],
                object_updated=original['updated'])
    saved = client.post('/api/tasks', json=task)
    assert saved.status_code == 201, saved.text
    tid = saved.json()['id']
    store.execute("UPDATE tasks SET status='succeeded'")
    new = client.patch('/api/objects/'+oid, json=dict(name='factory', url='https://new.invalid/v1',
                                                     is_official=True)).json()
    stale = {'object_updated': original['updated']}
    for path, data in [('/tasks', task), ('/connectivity', dict(stale, object_id=oid, model='glm-5.4')),
                       (f'/objects/{oid}/models', stale)]:
        response = client.post('/api'+path, json=data)
        assert response.status_code == 409 and '重新选择' in response.text
    assert len(store.rows('SELECT id FROM tasks')) == 1
    replay = client.post(f'/api/tasks/{tid}/replay', json=task)
    assert replay.status_code == 201 and replay.json()['object']['url'] == original['url']
    current = client.post('/api/tasks', json=dict(task, object_updated=new['updated']))
    assert current.status_code == 201 and current.json()['object']['is_official']
    assert 'object_updated' not in current.json()['spec']


def test_reject_stale_second_live_object_even_if_only_the_saved_key_changed(console):
    client, store, oid = console
    first, = client.get('/api/objects').json()
    other = dict(name='B', url='https://second.invalid/v1')
    b = client.post('/api/objects', json=other).json()
    data = dict(mode='consistency', object_id=oid, model='glm-5.4', case_ids=['openai__basic_chat'],
                options={'operation': 'direct', 'profile': 'zhipu', 'provider-name': 'A'},
                target_b=dict(object_id=b['id'], model='glm-5.4', provider_name='B'),
                object_updated=first['updated'], target_b_updated=b['updated'])
    updated = client.patch('/api/objects/'+b['id'], json=dict(other, api_key='fixture')).json()
    response = client.post('/api/tasks', json=data)
    assert response.status_code == 409 and not store.rows('SELECT id FROM tasks')
    accepted = client.post('/api/tasks', json=dict(data, target_b_updated=updated['updated']))
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()['target_b']['url'] == other['url']
