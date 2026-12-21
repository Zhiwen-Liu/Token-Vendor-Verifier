"""Compare real supplier measurements with one independently selected original."""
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
        assert not batch['disabled'] and batch['model'] == 'alpha'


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
        assert not batch['disabled'] and batch['model'] == 'alpha'
        task['archive_classification'] = {**frozen, 'standard_model': 'unrelated'}
        assert report_batch(store, task)['model'] == 'unrelated'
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
        assert not batch['disabled'] and batch['model'] == 'alpha'
    else:
        assert '供应商归类' in batch['disabled']
    task['archive_classification'] = dict(id=arc['id'], source_kind='official', standard_model='')
    assert '归类快照不一致' in report_batch(store, task)['disabled']
    task['spec']['options']['sync-archive-source-kind'] = 'official'
    assert '存档配置与原报告不一致' in report_batch(store, task)['disabled']


def _results(store, task):
    return store.directory / 'tasks' / task['id'] / 'artifacts/consistency'


def _select(client, *tasks):
    items = {r['id']: r for r in client.get(URL).json()['items']}
    return selection([items[t['id']] for t in tasks])


def _manual(body, ref):
    return {**body, 'reference': ref['id'], 'revisions': {**body['revisions'], ref['id']: ref['revision']}}


def _compare(client, body):
    response = client.post(URL, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _statuses(data):
    return [[c['status'] for c in row['data']['cases']] for row in data['rows']]


def test_measurements_only_no_writes_or_exposed_wire_data(console):
    client, store = console
    ref, vendor = inputs(console)
    offline = pair(store, ref, vendor)
    first, _ = record(console, 'alpha', drop_usage=True)
    second, _ = record(console, 'alpha', cases=(BASIC, STREAM))
    direct = direct_report(console, {})
    files = {p: p.stat().st_mtime_ns for p in store.directory.rglob('*.json')}
    count = store.db.total_changes
    items = {row['id']: row for row in client.get(URL).json()['items']}
    assert len(items) == 6 and all(r['kind'] == 'task' for r in items.values())
    assert '离线' in items[offline['id']]['disabled']
    assert sum('原厂 API' in r['disabled'] for r in items.values()) == 1
    body = _select(client, first, second, direct)
    data = _compare(client, body)
    assert _statuses(data) == [['different', 'unmeasured'], ['consistent'] * 2, ['consistent', 'unmeasured']]
    assert len(data['references']) == 1 and data['references'][0]['coverage'] == 4
    cell = data['rows'][0]['data']['cases'][0]
    assert cell['severity'] == 'B' and cell['differences'][0]['name']
    field = next(f for f in cell['fields'] if f['id'].endswith('usage.prompt_tokens'))
    assert (field['reference'], field['candidate']) == ('非负整数', '缺失')
    assert not any(k in json.dumps([items, data]) for k in
                   ('"evidence"', '"raw"', '"request"', '.example/', '"observed"', '"facts"', 'headers'))
    assert {p: p.stat().st_mtime_ns for p in store.directory.rglob('*.json')} == files
    assert store.db.total_changes == count


def test_compare_unrelated_sources_recommend_per_batch_and_switch(console):
    client, store = console
    live = live_report(console, {})
    a, _ = record(console, 'alpha', cases=(STREAM,))
    b, _ = record(console, 'alpha')
    _, narrow = record(console, 'alpha', '只测基础', drop_usage=True)
    body = _select(client, live, a, b)
    data = _compare(client, body)
    refs = data['references']
    assert data['recommended'] == data['reference'] == refs[0]['id']
    assert [r['coverage'] for r in refs] == [3, 2]
    assert _statuses(data) == [['consistent', 'unmeasured'], ['unmeasured', 'consistent'],
                               ['consistent', 'unmeasured']]
    manual = _manual(body, next(r for r in refs if '只测基础' in r['label']))
    changed = _compare(client, manual)
    assert changed['reference'] == manual['reference'] != changed['recommended']
    assert _statuses(changed) == [['different', 'unmeasured'], ['unmeasured', 'inconclusive'],
                                  ['different', 'unmeasured']]
    assert client.post(URL, json={**body, 'reference': manual['reference']}).status_code == 409
    archives.update_archive(store, narrow['archive']['id'], source_kind='vendor')
    assert client.post(URL, json=manual).status_code == 409
    assert _compare(client, body)['reference'] == data['recommended']


def test_new_version_does_not_mutate_measurement_or_silently_replace_manual(console):
    client, store = console
    _, sync = record(console, 'alpha', '原厂')
    a, _ = record(console, 'alpha')
    b, _ = record(console, 'alpha', drop_usage=True)
    body = _select(client, a, b)
    old = _compare(client, body)['references'][0]
    archives.import_from_task(store, b['id'], archive_id=sync['archive']['id'], merge_mode='safe_overwrite')
    assert client.post(URL, json=_manual(body, old)).status_code == 409
    data = _compare(client, body)
    assert len(data['references']) == 2 and '当前版' in data['references'][0]['label']
    assert _statuses(data) == [['different'], ['consistent']]
    previous = data['references'][1]
    assert '历史版' in previous['label']
    assert _statuses(_compare(client, _manual(body, previous))) == [['consistent'], ['different']]


def test_requires_two_real_batches_same_standard_and_verified_original(console):
    client, store = console
    direct = direct_report(console, {})
    second, _ = record(console, 'alpha')
    other, _ = record(console, 'beta')
    for bad in [(direct,), (direct, direct), (direct, other)]:
        assert client.post(URL, json=_select(client, *bad)).status_code == 422
    body = _select(client, direct, second)
    missing = client.post(URL, json=body)
    assert missing.status_code == 422 and '原厂对照' in missing.text
    # A supplier's name, or simply occupying position A, is never proof.
    store.task_update(direct['id'], object={**direct['object'], 'is_official': True})
    assert _statuses(_compare(client, body)) == [['consistent'], ['consistent']]


def test_retired_suite_has_a_clear_reason_without_hiding_original_task(console):
    _, store = console
    task = direct_report(console, {})
    task['spec']['options']['profile'] = 'zhipu_basic'
    row = report_batch(store, task)
    assert '旧版套件已停用' in row['disabled']
    assert row['task_id'] == task['id'] and (_results(store, task) / 'summary.json').exists()


@pytest.mark.parametrize('factory', [live_report, direct_report])
@pytest.mark.parametrize('version', ['7', '8'])
def test_rejudge_compatible_evidence_never_saved_verdict(console, factory, version):
    client, store = console
    task = factory(console, {})
    if factory is direct_report:
        archives.import_from_task(store, task['id'], side='a', name='原厂', source_kind='official')
    second, _ = record(console, 'alpha')
    folder = _results(store, task)
    path = folder / 'summary.json'
    summary = json.loads(path.read_text())
    summary['rules_version'] = summary['spec']['rules_version'] = version
    summary['cases'][0]['comparison'] = dict(status='different', severity='A', reason='过期结论')
    stale = next(c for c in legacy_catalog('zhipu') if c['id'] == 'openai__prefix_cache_3k')
    summary['cases'].append(dict(id=stale['id'], case_signature=stale['case_signature'],
                                 platform_b={'case_signature': stale['case_signature']}))
    summary['spec']['case_ids'].extend([stale['id'], STREAM])
    store.task_update(task['id'], spec=summary['spec'])
    path.write_text(json.dumps(summary))
    original = path.read_bytes()
    body = _select(client, task, second)
    data = _compare(client, body)
    cells = {c['id']: c for c in data['rows'][0]['data']['cases']}
    assert cells[BASIC]['status'] == 'consistent'
    assert cells[stale['id']]['status'] == 'inconclusive' and '补采' in cells[stale['id']]['reason']
    assert cells[STREAM]['status'] == 'not_run'
    assert data['references'][0]['coverage'] == 2
    evidence = folder / (BASIC + ('.json' if factory is live_report else '.b.json'))
    raw = json.loads(evidence.read_text())
    raw['evidence'][0]['wire_complete'] = False
    evidence.write_text(json.dumps(raw))
    assert client.post(URL, json=body).status_code == 409
    assert _statuses(_compare(client, _select(client, task, second)))[0][0] == 'inconclusive'
    assert path.read_bytes() == original


def test_snapshot_is_only_a_fallback_for_the_same_acquisition(console):
    client, store = console
    live = live_report(console, {})
    second, _ = record(console, 'alpha', cases=(BASIC, STREAM))
    body = _select(client, live, second)
    assert [r['coverage'] for r in _compare(client, body)['references']] == [3]
    # Lose access to the archive and original task without removing the comparison's frozen A.
    store.execute("UPDATE tasks SET status='failed' WHERE id NOT IN (?,?)", (live['id'], second['id']))
    aid = live['reference_identity']['archive_id']
    index = store.directory / 'interface-archives' / aid / 'index.json'
    index.unlink()
    data = _compare(client, body)
    assert _statuses(data) == [['consistent', 'unmeasured'], ['consistent', 'inconclusive']]
    assert data['references'][0]['kind'] == 'task' and data['references'][0]['coverage'] == 2
    assert not index.exists()
    path = _results(store, live) / 'reference.json'
    snapshot = json.loads(path.read_text())
    snapshot['cases'][0]['evidence'][0]['raw'] += ' '
    path.write_text(json.dumps(snapshot))
    assert client.post(URL, json=_manual(body, data['references'][0])).status_code == 409
    assert client.post(URL, json=body).status_code == 422
    assert not index.exists()


def test_mixed_archive_or_symlink_cannot_be_used_as_evidence(console):
    client, store = console
    original, sync = record(console, 'alpha', '原厂')
    a, _ = record(console, 'alpha')
    b, _ = record(console, 'alpha')
    store.execute("UPDATE tasks SET status='failed' WHERE id=?", (original['id'],))
    body = _select(client, a, b)
    ref = _compare(client, body)['references'][0]
    path = store.directory / 'interface-archives' / sync['archive']['id'] / 'cases' / (BASIC + '.json')
    raw = json.loads(path.read_text())
    raw['source']['channel'] = '12'
    path.write_text(json.dumps(raw))
    assert client.post(URL, json=_manual(body, ref)).status_code == 409
    assert client.post(URL, json=body).status_code == 422
    path.unlink()
    path.symlink_to(_results(store, original) / (BASIC + '.json'))
    assert client.post(URL, json=body).status_code == 422
    source = _results(store, b) / (BASIC + '.json')
    source.unlink()
    source.symlink_to(_results(store, a) / (BASIC + '.json'))
    assert client.post(URL, json=body).status_code == 409
    assert '路径无效' in report_batch(store, store.task(b['id']))['disabled']


def test_record_into_existing_archive_freezes_identity_and_manual_model(console):
    client, store = console
    obj = client.post('/api/objects', json=dict(name='gateway', url='https://gateway.example/v1')).json()
    arc = archives.create_archive(store, profile='zhipu', name='回归', source_kind='vendor', standard_model='alpha')
    res = client.post('/api/tasks', json=dict(
        mode='consistency', object_id=obj['id'], model='alias', case_ids=[BASIC],
        options={'operation': 'record', 'provider-name': 'seller', 'profile': 'zhipu', 'archive-id': arc['id']}))
    assert res.status_code == 201, res.text
    task = store.task(res.json()['id'])
    assert task['archive_classification']['source_kind'] == 'vendor'
    asyncio.run(execute(task['spec'], obj['url'], '', _results(store, task), transport=transport()))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task['id'],))
    archives.update_archive(store, arc['id'], source_kind='official')
    batch = report_batch(store, store.task(task['id']))
    assert not batch['disabled'] and batch['model'] == 'alpha'


def test_recommendation_ignores_unselected_recaptures_and_manual_pin_survives_filter(console, monkeypatch):
    client, store = console
    _, sync = record(console, 'alpha', '较早', (BASIC, STREAM))
    record(console, 'alpha', '较新', (BASIC,))
    latest, _ = record(console, 'alpha', cases=(STREAM,))
    archives.import_from_task(store, latest['id'], archive_id=sync['archive']['id'], merge_mode='safe_overwrite')
    a, _ = record(console, 'alpha')
    b, _ = record(console, 'alpha')
    body = _select(client, a, b)
    use = []
    checked = archives.checked_case
    def track(profile, item, raw):
        use.append(item['id'])
        return checked(profile, item, raw)
    monkeypatch.setattr(archives, 'checked_case', track)
    data = _compare(client, body)
    assert set(use) == {BASIC}
    assert '较新' in data['references'][0]['label']
    wider = next(r for r in data['references'] if '较早' in r['label'] and '当前版' in r['label'])
    expanded = _compare(client, _manual(_select(client, b, latest), wider))
    assert expanded['reference'] == wider['id']
    assert _statuses(expanded) == [['consistent', 'unmeasured'], ['unmeasured', 'consistent']]
