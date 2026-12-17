"""History comparisons share the console's auth and accept only pinned batches."""
import pytest

from web.tests.test_compare_consistency import inputs
from web.tests.test_review_regressions import BASIC
from web.tests.test_versioned_baselines import console, submit


def test_selection_must_use_current_server_catalog(console):
    client, store, _ = console
    first, second = submit(console), submit(console)
    url = '/api/comparisons/eval'
    items = client.get(url).json()['items']
    revisions = {i['id']: i['revision'] for i in items}
    valid = dict(ids=[first, second], revisions=revisions)
    before = store.db.total_changes
    for change in (dict(ids=[]), dict(ids=[first]), dict(ids=[second, second]),
                   dict(reference='unknown'), dict(rows=[{'score': 123}])):
        assert client.post(url, json={**valid, **change}).status_code == 422
    assert client.post(url, json={**valid, 'revisions': {}}).status_code == 409
    assert client.get('/api/comparisons/other').status_code == 422
    assert client.post('/api/comparisons/perf', json=valid).status_code == 409
    assert client.post(url, json=valid, headers={'Origin': 'https://foreign.example'}).status_code == 403
    assert client.post(url, json=valid).status_code == 200
    assert store.db.total_changes == before
    client.cookies.clear()
    assert client.get(url).status_code == 401
    assert client.post(url, json=valid).status_code == 401


@pytest.mark.parametrize('operation', ['compare', 'direct'])
def test_existing_sync_target_identity_is_frozen_at_enqueue(console, operation):
    client, store, _ = console
    ref, vendor = inputs(console[:2])
    opts = {'profile': 'zhipu', 'operation': operation, 'sync-archive-id': vendor['id'],
            'provider-name': 'beta'}
    body = dict(mode='consistency', model='beta', object_id=vendor['object_id'], options=opts, case_ids=[BASIC])
    if operation == 'compare':
        opts['reference'] = 'archive:' + ref['id']
    else:
        opts['provider-name'] = 'alpha'
        body.update(model='alpha', object_id=ref['object_id'],
                    target_b=dict(model='beta', object_id=vendor['object_id'], provider_name='beta'))
    result = client.post('/api/tasks', json=body)
    assert result.status_code == 201, result.text
    task = store.task(result.json()['id'])
    assert task['archive_classification'] == dict(id=vendor['id'], standard_model='ALPHA', source_kind='vendor')
    assert 'sync-archive-source-kind' not in task['spec']['options']
