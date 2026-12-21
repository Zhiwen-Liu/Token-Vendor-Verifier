"""The matrix is a read-only projection over one frozen reference version."""
import asyncio
import json
import shutil

import pytest

from tvv.consistency.catalog import legacy_catalog
from tvv.consistency.runner import execute, execute_pair
from web import compare_consistency as matrix, interface_archives as archives
from web.tests.test_interface import transport
from web.tests.test_review_regressions import BASIC, STREAM, console, record


URL = '/api/comparisons/consistency'


def inputs(console):
    _, sync = record(console, 'alpha', '原厂', (BASIC, STREAM))
    tid, _ = record(console, 'beta', cases=(BASIC,), drop_usage=True)
    vendor = archives.import_from_task(console[1], tid['id'], name='供应商', source_kind='vendor',
                                       standard_model='ALPHA')['archive']
    return sync['archive'], vendor


def pair(store, ref, vendor):
    return archives.run_offline_compare(store, source_a=dict(type='archive', id=ref['id']),
                                        source_b=dict(type='archive', id=vendor['id']), official_pair=True)


def selection(rows):
    return dict(ids=[r['id'] for r in rows], revisions={r['id']: r['revision'] for r in rows})


def test_offline_matrix_no_writes_or_exposed_wire_data(console):
    client, store = console
    ref, vendor = inputs(console)
    task, _ = record(console, 'gamma', cases=(BASIC, STREAM))
    archives.import_from_task(store, task['id'], name='gamma', source_kind='vendor', standard_model='alpha')
    files = {p: p.stat().st_mtime_ns for p in store.directory.rglob('*.json')}
    count = store.db.total_changes
    items = client.get(URL).json()['items']
    assert all(t.get('disabled') for t in items if t['task_id'])  # single-side recording
    selectable = [row for row in items if not row.get('disabled')]
    assert len(selectable) == 2 and len({row['group'] for row in selectable}) == 1
    response = client.post(URL, json=selection(selectable))
    assert response.status_code == 200, response.text
    batches = {r['provider']: r['data']['cases'] for r in response.json()['rows']}
    assert [r['status'] for r in batches['beta']] == ['different', 'unmeasured']
    assert batches['beta'][0]['severity'] in ('A', 'B')
    assert batches['beta'][0]['differences'][0]['name']
    assert [r['status'] for r in batches['gamma']] == ['consistent', 'consistent']
    assert not any(k in response.text for k in ('"evidence"', '"raw"', '"request"', '.example/', '"observed"'))
    assert {p: p.stat().st_mtime_ns for p in store.directory.rglob('*.json')} == files
    assert store.db.total_changes == count


def test_report_pinned_to_old_version_after_recapture(console):
    client, store = console
    ref, vendor = inputs(console)
    old = pair(store, ref, vendor)
    old_row = next(r for r in client.get(URL).json()['items'] if r['task_id'] == old['id'])
    assert not old_row['disabled']
    new_task, _ = record(console, 'alpha', drop_usage=True)
    archives.import_from_task(store, new_task['id'], archive_id=ref['id'], merge_mode='safe_overwrite')
    assert client.post(URL, json=selection([old_row])).status_code == 409
    latest = pair(store, ref, vendor)
    rows = client.get(URL).json()['items']
    previous = next(r for r in rows if r['task_id'] == old['id'])
    current = next(r for r in rows if r['task_id'] == latest['id'])
    assert '历史版' in previous['group_label'] and '当前版' in current['group_label']
    assert current['group'] != previous['group']
    assert client.post(URL, json=selection([previous, current])).status_code == 422
    for row, expected in [(previous, 'different'), (current, 'consistent')]:
        response = client.post(URL, json=selection([row]))
        assert response.status_code == 200, response.text
        assert response.json()['rows'][0]['data']['cases'][0]['status'] == expected
        assert response.json()['rows'][0]['data']['cases'][1]['status'] == 'unmeasured'


def test_no_automatic_repair_or_cross_source_fallback(console):
    _, store = console
    ref, vendor = inputs(console)
    path = store.directory / 'interface-archives' / vendor['id']
    batch = matrix.catalog(store, [])[0]
    raw = path / 'cases' / (BASIC + '.json')
    doc = json.loads(raw.read_text())
    doc['source']['channel'] = 'changed'
    raw.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match='存档已变化'):
        matrix.load(store, batch)
    with pytest.raises(ValueError, match='混合'):
        matrix.load(store, matrix.catalog(store, [])[0])
    (path / 'index.json').unlink()
    assert not matrix.catalog(store, [])
    assert not (path / 'index.json').exists()


def test_bad_evidence_is_not_a_pass_and_does_not_hide_missing_cases(console):
    client, store = console
    ref, vendor = inputs(console)
    path = store.directory / 'interface-archives' / vendor['id'] / 'cases' / (BASIC + '.json')
    case = json.loads(path.read_text())
    case['evidence'][0]['wire_complete'] = False
    path.write_text(json.dumps(case))
    rows = matrix.load(store, matrix.catalog(store, [])[0])['cases']
    assert [c['status'] for c in rows] == ['inconclusive', 'unmeasured']
    client.patch('/api/interface/archives/' + vendor['id'], json={'standard_model': 'unrelated'})
    assert not matrix.catalog(store, [])


def live_report(console, sync, model='alpha'):
    client, store = console
    _, result = record(console, 'alpha', '原厂', (BASIC, STREAM))
    ref = result['archive']
    task = client.post('/api/tasks', json=dict(
        mode='consistency', object_id=ref['object_id'], model=model, case_ids=[BASIC],
        options={'operation': 'compare', 'profile': 'zhipu', 'provider-name': 'live',
                 'reference': 'archive:' + ref['id'], **sync})).json()
    folder = store.directory / 'tasks' / task['id']
    dest = folder / 'artifacts/consistency'
    reference = json.loads((folder / 'reference.json').read_text())
    asyncio.run(execute(task['spec'], 'https://alpha.example/v1', '', dest,
                        reference=reference, transport=transport('openai')))
    shutil.copyfile(folder / 'reference.json', dest / 'reference.json')
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task['id'],))
    return store.task(task['id'])


def test_live_report_uses_its_frozen_reference(console):
    _, store = console
    task = live_report(console, {})
    dest = store.directory / 'tasks' / task['id'] / 'artifacts/consistency'
    reference = json.loads((dest / 'reference.json').read_text())
    batch = next(r for r in matrix.catalog(store, [task]) if r['task_id'])
    assert matrix.load(store, batch)['cases'][0]['status'] == 'consistent'
    reference['cases'][0]['evidence'][0]['observed']['stream_issues'] = []
    (dest / 'reference.json').write_text(json.dumps(reference))
    assert matrix.load(store, batch)['cases'][0]['status'] == 'consistent'
    reference['cases'][0]['evidence'][0]['raw'] = 'altered'
    (dest / 'reference.json').write_text(json.dumps(reference))
    with pytest.raises(ValueError, match='证据不一致'):
        matrix.load(store, batch)


def direct_report(console, sync, model='alpha'):
    client, store = console
    a, b = [client.post('/api/objects', json={'name': n, 'url': f'https://{n}.example/v1'}).json()
            for n in ('a', 'b')]
    task = client.post('/api/tasks', json=dict(
        mode='consistency', object_id=a['id'], model='alpha', case_ids=[BASIC],
        target_b=dict(object_id=b['id'], model=model, provider_name='vendor'),
        options={'operation': 'direct', 'profile': 'zhipu', 'provider-name': 'alpha', **sync})).json()
    output = store.directory / 'tasks' / task['id'] / 'artifacts/consistency'
    asyncio.run(execute_pair(task['spec'], a, b, ('', ''), output,
                            transports=(transport('openai'), transport('openai'))))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task['id'],))
    return store.task(task['id'])


def test_direct_report_requires_confirmed_archive_and_matching_rules(console):
    _, store = console
    task = direct_report(console, {})
    assert matrix.catalog(store, [task])[0]['disabled']
    archives.import_from_task(store, task['id'], side='a', name='official', source_kind='official')
    batch = matrix.catalog(store, [task])[0]
    assert matrix.load(store, batch)['cases'][0]['status'] == 'consistent'
    task['spec']['rules_version'] = 'outdated'
    assert matrix.catalog(store, [task])[0]['disabled']


def synced_report(console, make_task, sync, model='alpha'):
    _, store = console
    task = make_task(console, sync, model)
    if make_task is direct_report:
        archives.import_from_task(store, task['id'], side='a', name='official', source_kind='official')
    archives.sync_from_task_if_configured(store, task)
    return task


def report_batch(store, task):
    return next(row for row in matrix.catalog(store, [task]) if row['task_id'] == task['id'])


@pytest.mark.parametrize('make_task', [live_report, direct_report])
def test_v7_matrix_rebuilds_only_compatible_cases_without_rewriting_report(console, make_task):
    _, store = console
    task = make_task(console, {})
    if make_task is direct_report:
        archives.import_from_task(store, task['id'], side='a', name='official', source_kind='official')
    folder = store.directory / 'tasks' / task['id'] / 'artifacts/consistency'
    path = folder / 'summary.json'
    summary = json.loads(path.read_text())
    task['spec']['rules_version'] = summary['rules_version'] = summary['spec']['rules_version'] = '7'
    summary['cases'][0]['comparison'] = dict(status='different', severity='A', reason='旧规则')
    stale = next(c for c in legacy_catalog('zhipu') if c['id'] == 'openai__prefix_cache_3k')
    summary['cases'].append(dict(id=stale['id'], case_signature=stale['case_signature'],
                                 platform_b={'case_signature': stale['case_signature']}))
    path.write_text(json.dumps(summary))
    original = path.read_bytes()
    batch = report_batch(store, task)
    assert '离线复核 1 项' in batch['summary']
    rows = {c['id']: c for c in matrix.load(store, batch)['cases']}
    assert rows[BASIC]['status'] == 'consistent'
    assert rows[stale['id']]['status'] == 'inconclusive'
    assert '补采' in rows[stale['id']]['reason']

    # Missing original B evidence must not fall back to the saved v7 verdict.
    (folder / (BASIC + ('.json' if make_task is live_report else '.b.json'))).unlink()
    assert matrix.load(store, batch)['cases'][0]['status'] == 'inconclusive'
    assert path.read_bytes() == original


@pytest.mark.parametrize('make_task', [live_report, direct_report])
@pytest.mark.parametrize('sync, expected', [
    ({'sync-archive-source-kind': 'official'}, '原厂 API'),
    ({'sync-archive-tag': 'official'}, '原厂 API'),
    ({'sync-archive-tag': 'platform'}, '供应商归类'),
    ({'sync-archive-source-kind': 'vendor'}, ''),
])
def test_new_sync_classification_even_when_models_match(console, make_task, sync, expected):
    _, store = console
    task = synced_report(console, make_task, {'sync-archive-name': '平台 B', **sync})
    batch = report_batch(store, task)
    if expected:
        assert expected in batch['disabled']
    else:
        assert matrix.load(store, batch)['cases'][0]['status'] == 'consistent'


@pytest.mark.parametrize('make_task', [live_report, direct_report])
@pytest.mark.parametrize('kind', ['official', 'vendor'])
def test_existing_sync_uses_only_frozen_classification(console, make_task, kind):
    _, store = console
    arc = archives.create_archive(store, profile='zhipu', name='B', source_kind=kind, standard_model='alpha')
    task = synced_report(console, make_task, {'sync-archive-id': arc['id']},
                         model='alias' if kind == 'vendor' else 'alpha')
    frozen = {key: arc[key] for key in ('id', 'source_kind', 'standard_model')}
    assert task['archive_classification'] == frozen
    archives.update_archive(store, arc['id'], source_kind='vendor' if kind == 'official' else 'official')
    batch = report_batch(store, task)
    if kind == 'official':
        assert '原厂 API' in batch['disabled']
    else:
        assert matrix.load(store, batch)['cases'][0]['status'] == 'consistent'
        task['archive_classification'] = {**frozen, 'standard_model': 'unrelated'}
        assert '标准模型不同' in report_batch(store, task)['disabled']
    task['archive_classification'] = {**frozen, 'id': 'different-id'}
    assert '归类快照不一致' in report_batch(store, task)['disabled']
    del task['archive_classification']
    assert '供应商归类' in report_batch(store, task)['disabled']


@pytest.mark.parametrize('model_opts', [{}, {'sync-archive-standard-model': ''}])
def test_old_existing_sync_requires_explicit_vendor_and_model(console, model_opts):
    _, store = console
    arc = archives.create_archive(store, profile='zhipu', name='B', source_kind='vendor')
    task = synced_report(console, live_report, {'sync-archive-id': arc['id'],
                                               'sync-archive-source-kind': 'vendor', **model_opts})
    del task['archive_classification']
    batch = report_batch(store, task)
    if model_opts:
        assert matrix.load(store, batch)['cases'][0]['status'] == 'consistent'
    else:
        assert '供应商归类' in batch['disabled']
    task['archive_classification'] = dict(id=arc['id'], source_kind='official', standard_model='')
    assert '归类快照不一致' in report_batch(store, task)['disabled']
    task['spec']['options']['sync-archive-source-kind'] = 'official'
    assert '存档配置与原报告不一致' in report_batch(store, task)['disabled']
