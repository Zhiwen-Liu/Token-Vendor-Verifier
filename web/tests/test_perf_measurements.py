"""Exercise the performance baseline workflow through the authenticated Web API."""
import json
import shutil

import pytest

from web.baselines import METRICS
from web.tests.test_perf_recovery import EXPECTED, SAVED, artifacts
from web.tests.test_versioned_baselines import console, submit


PERF = '/api/perf-baselines'
IMPORT = '/api/baselines/import'
SNAPSHOTS = '/api/baselines/snapshots'
LOCAL = 'perf_measured'
MODEL = 'glm-5.4'


def _rows(client):
    return client.get(PERF).json()['measurements']


def _import(client, task, **fields):
    res = client.post(IMPORT, json=dict(task_id=task, **fields))
    assert res.status_code == 200, res.text
    return res.json()['series']


def _stage(store, task, parallel, *, rate=100, success=4, bucket='32k'):
    stage = (store.directory / 'tasks' / task / 'artifacts' / 'perf' /
             f'perf-{bucket}-20261217-1200/model/parallel_{parallel}_number_4')
    stage.mkdir(parents=True, exist_ok=True)
    (stage / 'benchmark_summary.json').write_text(json.dumps(
        {'Total Requests': 4, 'Success Requests': success, 'Concurrency': parallel, 'ITL (ms)': 12}))
    (stage / 'benchmark_stream_stats.json').write_text(json.dumps(
        dict(total=4, rate_p50=rate, rate_p5=50, ttft_p50=1.8, ttft_p95=4)))
    return stage


def _coverage(client, baseline, options, *, model=MODEL, **fields):
    result = client.post(PERF + '/coverage', json=dict(
        model=model, baseline=baseline, options=options, **fields))
    assert result.status_code == 200, result.text
    return result.json()['stages']


def test_channel_vendor_and_source_identity_survive_task_deletion(console):
    client, store, _ = console
    objects = [client.post('/api/objects', json=dict(
        name=name, url='https://example.com/v1', api_key='test-private-only')).json()['id']
        for name in ('供应商甲', '供应商乙')]
    expected = {(objects[0], '8', 'official_test'), (objects[0], '8', 'vendor_test'),
                (objects[0], '9', 'vendor_test'), (objects[1], '8', 'vendor_test')}
    for obj, channel, kind in sorted(expected):
        res = client.post('/api/tasks', json=dict(object_id=obj, mode='perf', model='alias/glm-5.4',
                           options={'bucket': '32k', 'channel': '-' + channel, 'parallel': '8'}))
        assert res.status_code == 201, res.text
        tid = res.json()['id']
        _stage(store, tid, 8)
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))
        _import(client, tid, kind=kind, standard_model='GLM_5.4')
        assert client.delete('/api/tasks/' + tid).status_code == 200
    rows = _rows(client)
    assert {(r['object_id'], r['channel'], r['kind']) for r in rows} == expected
    assert len({r['series'] for r in rows}) == len(rows) == 4
    assert all(r['model'] == MODEL and r['request_model'] == 'alias/glm-5.4' and r['ready'] for r in rows)
    assert all('渠道 ' + r['channel'] in r['label'] for r in rows)
    assert 'test-private-only' not in json.dumps(rows)


def test_selected_stage_uses_frozen_values_across_update_and_removal(console):
    client, store, _ = console
    first = submit(console, 'perf', model='ep-123')
    series = _import(client, first, standard_model=MODEL)
    old, = _rows(client)
    single = dict(bucket='32k', parallel='1')
    assert _coverage(client, LOCAL, single, model='ep-123', baseline_model=series)[0]['ready']
    bad = dict(model='kimi-k3', baseline=LOCAL, baseline_model=series, options=single)
    assert client.post(PERF + '/coverage', json=bad).status_code == 422
    assert _coverage(client, LOCAL, {**single, 'admission-model': MODEL}, model='ep-456',
                     baseline_model=series)[0]['ready']
    tid = submit(console, 'perf', baseline=LOCAL, baseline_model=series)
    url = '/api/tasks/' + tid
    original = client.get(url + '/baseline').json()['reference']
    assert original['model'] == MODEL
    assert original['origin'][0]['task_id'] == first
    assert original['perf']['32k·并发1'][METRICS[0]] == 90
    second = submit(console, 'perf')
    _stage(store, second, 1, rate=110)
    assert _import(client, second) == series
    new, = _rows(client)
    assert new['values'][0] == 110
    assert client.get(f"{PERF}/measurements/{new['id']}/versions").json()['versions'] == [old]
    assert client.delete(f"{PERF}/measurements/{old['id']}").status_code == 422
    assert _rows(client) == [new]
    assert client.delete(f"{PERF}/measurements/{new['id']}").status_code == 200
    assert not _rows(client)
    assert _coverage(client, 'pinned', single, replay_id=tid)[0]['ready']
    assert client.get(url + '/baseline').json()['reference'] == original
    assert client.get(url).json()['perf_results'][0]['admission']['metrics'][0]['baseline'] == 90
    report = client.get(url + '/report').text
    assert '供应商实测' in report and '同档位、同并发' in report and '原厂基准' not in report
    replay = submit(console, 'perf', replay=tid)
    assert store.task(replay)['baseline_ref'] == store.task(tid)['baseline_ref']


def test_coverage_never_falls_back_to_official_or_another_stage(console):
    client, store, _ = console
    task = submit(console, 'perf')
    _stage(store, task, 8, rate=None)
    series = _import(client, task)
    plan = {'perf-command': 'bench-all', 'buckets': '32k 200k', 'ladder': '08,1,8'}
    local = _coverage(client, LOCAL, plan, baseline_model=series)
    assert [(r['bucket'], r['parallel'], r['ready']) for r in local] == [
        ('32k', 1, True), ('32k', 8, False), ('200k', 1, False), ('200k', 8, False)]
    assert local[1]['missing'] == [METRICS[0]]
    assert local[2]['reason'] and local[2]['missing'] == []
    assert all(r['ready'] for r in _coverage(client, 'latest', plan))
    assert not any(r['ready'] for r in _coverage(client, 'latest', plan, model='unknown'))
    defaults = _coverage(client, 'latest', {'perf-command': 'bench-all', 'buckets': '200k 512k'})
    assert [r['parallel'] for r in defaults] == [1, 8, 16, 1, 8]
    assert not _coverage(client, 'official:2026-12-01', {'bucket': '1k'},
                         model='deepseek-flash')[0]['ready']


@pytest.mark.parametrize('status', ['partial', 'early_stopped'])
def test_preview_and_import_allow_only_explicitly_selected_completed_stages(console, status):
    client, store, _ = console
    task = submit(console, 'perf')
    _stage(store, task, 8, success=0)
    _stage(store, task, 32)
    store.execute('UPDATE tasks SET status=? WHERE id=?', (status, task))
    store.task_update(task, perf_stages=[
        dict(bucket='32k', parallel=1, state='completed', success=4),
        dict(bucket='32k', parallel=8, state='completed', success=0),
        dict(bucket='32k', parallel=32, state='failed', success=1)])
    preview = client.get(f'{PERF}/tasks/{task}/stages').json()
    assert preview['stages'] == [dict(scenario='32k·并发1', missing=[])]
    for invalid in (None, [], ['32k·并发1', '32k·并发8'], ['32k·并发32']):
        assert client.post(IMPORT, json=dict(task_id=task, stages=invalid)).status_code == 409
    assert not _rows(client)
    _import(client, task, stages=['32k·并发1'])
    assert [r['parallel'] for r in _rows(client)] == [1]


def test_missing_metrics_cannot_overwrite_or_borrow_from_complete_rows(console):
    client, store, _ = console
    tid = submit(console, 'perf')
    _stage(store, tid, 8)
    _import(client, tid)
    before = _rows(client)
    first, = [r for r in before if r['parallel'] == 1]
    manual = dict(model=' ' + first['key'] + ' ', scenario=first['scenario'], metric=METRICS[0], value=1)
    assert client.post(PERF, json=manual).status_code == 409
    fields = dict(model=first['key'], scenario=first['scenario'])
    assert client.delete(PERF, params=dict(**fields, metric=METRICS[0])).status_code == 409
    assert client.delete(PERF + '/rows', params=fields).status_code == 409
    other = submit(console, 'perf')
    _stage(store, other, 1, rate=200)
    _stage(store, other, 8, rate=0)
    assert client.post(IMPORT, json=dict(task_id=other)).status_code == 422
    assert _rows(client) == before
    assert len(store.rows('SELECT id FROM baseline_snapshots')) == 1
    _import(client, other, stages=['32k·并发1'])
    assert {r['parallel']: r['task_id'] for r in _rows(client)} == {1: other, 8: tid}


def test_duplicate_stage_files_rejected_in_preview_and_import(console):
    client, store, _ = console
    tid = submit(console, 'perf')
    stage = _stage(store, tid, 8)
    shutil.copytree(stage, stage.with_name('parallel_8_number_5'))
    assert client.get(f'{PERF}/tasks/{tid}/stages').status_code == 422
    assert client.post(IMPORT, json=dict(task_id=tid)).status_code == 422
    assert not _rows(client) and not store.rows('SELECT id FROM baseline_snapshots')


def test_unfinished_legacy_stage_cannot_be_approved(console):
    client, store, _ = console
    tid = submit(console, 'perf')
    store.execute("UPDATE tasks SET status='partial' WHERE id=?", (tid,))
    store.task_update(tid, perf_stages=[dict(bucket='32k', parallel=1, state='failed', success=1)])
    for metric, value in EXPECTED.items():
        store.execute("INSERT INTO perf_baselines VALUES('legacy','32k·并发1',?,?,?,'old')",
                      (metric, value, 'task:' + tid))
    old, = _rows(client)
    response = client.post(PERF + '/recover', json={'id': old['id']})
    assert response.status_code == 422 and '已完成' in response.json()['detail']
    assert _rows(client) == [old] and not store.rows('SELECT id FROM baseline_snapshots')


def test_mixed_historical_rows_never_supply_a_combined_reference(console):
    client, store, _ = console
    first, second = submit(console, 'perf'), submit(console, 'perf')
    sources = ('vendor_test:' + first, 'vendor_test:' + second, 'manual', 'official:2026-12-01:glm-5.4')
    for name, source in zip(METRICS, sources):
        store.execute("INSERT INTO perf_baselines VALUES('old','32k·并发1',?,10,?,'old')", (name, source))
    rows = _rows(client)
    assert len(rows) == 2 and all(not r['ready'] and len(r['missing']) == 3 for r in rows)
    query = dict(model=MODEL, baseline=LOCAL, baseline_model=rows[0]['series'], options={'bucket': '32k'})
    assert client.post(PERF + '/coverage', json=query).status_code == 422
    assert client.delete(f"{PERF}/measurements/{rows[0]['id']}").status_code == 200
    assert _rows(client) == [rows[1]]
    assert len(store.rows('SELECT source FROM perf_baselines')) == 3


def test_legacy_confirmation_cannot_displace_an_existing_channel(console):
    client, store, _ = console
    task = submit(console, 'perf')
    for label, source in [('pending', 'task:'), ('current', 'vendor_test:')]:
        for name, value in EXPECTED.items():
            store.execute("INSERT INTO perf_baselines VALUES(?,'32k · 并发 1',?,?,?,'old')",
                          (label, name, value, source + task))
    before = _rows(client)
    old, = [r for r in before if r['kind'] == 'task']
    assert not old['ready'] and not old['missing']
    token = client.post(PERF + '/recover', json={'id': old['id']}).json()['token']
    confirm = dict(id=old['id'], token=token, kind='vendor_test', standard_model=MODEL)
    assert client.post(PERF + '/recover', json=confirm).status_code == 422
    assert _rows(client) == before and not store.rows('SELECT id FROM baseline_snapshots')


def test_recover_preview_bound_to_record_and_restore_only_measured(console, artifacts):
    client, store, _ = console
    tid = submit(console, 'perf')
    run = artifacts[1].parent
    shutil.copytree(run, store.directory / 'tasks' / tid / 'artifacts' / 'perf' / run.name)
    for metric, value in SAVED.items():
        store.execute("INSERT INTO perf_baselines VALUES('legacy','1k · 并发 8',?,?,?,'old')",
                      (metric, value, 'task:' + tid))
    old, = _rows(client)
    assert old['kind'] == 'task' and not old['ready'] and old['missing'] == list(METRICS)
    recovery = PERF + '/recover'
    candidate = client.post(recovery, json={'id': old['id']}).json()
    assert candidate['values'] == [EXPECTED[k] for k in METRICS]
    assert _rows(client) == [old] and not store.rows('SELECT id FROM baseline_snapshots')
    confirm = dict(id=old['id'], token=candidate['token'], kind='official_test', standard_model=MODEL)
    assert client.post(recovery, json={**confirm, 'token': 'obsolete'}).status_code == 422
    assert client.post(recovery, json={**confirm, 'kind': None}).status_code == 422
    store.execute("UPDATE perf_baselines SET updated='edit'")
    assert client.post(recovery, json=confirm).status_code == 422
    edited, = _rows(client)
    checked = client.post(recovery, json={'id': edited['id']}).json()
    assert checked['token'] != candidate['token']
    assert client.post(recovery, json={**confirm, 'id': edited['id'], 'token': checked['token']}).status_code == 200
    ready, = _rows(client)
    assert ready['metrics'] == {**SAVED, **EXPECTED}
    assert ready['ready'] and ready['kind'] == 'official_test'
    assert client.post(recovery, json={'id': ready['id']}).status_code == 422
    snap, = client.get(SNAPSHOTS, params={'scope': LOCAL}).json()['snapshots']
    plan = client.get(f"{SNAPSHOTS}/{snap['id']}/preview", params={'scope': LOCAL}).json()
    assert (plan['before_count'], plan['after_count']) == (11, 7)
    manual = dict(model='hand', scenario='1k·并发8', metric=METRICS[0], value=10)
    assert client.post(PERF, json=manual).status_code == 201
    assert client.post('/api/baselines', json=dict(model='new', dataset='hle', score=40)).status_code == 201
    restore = dict(scope=LOCAL, snapshot_id=snap['id'], token=plan['token'])
    assert client.post('/api/baselines/restore', json=restore).status_code == 200
    assert _rows(client) == [edited]
    assert store.rows("SELECT value FROM perf_baselines WHERE model='hand'") == [{'value': 10}]
    assert store.rows("SELECT score FROM baselines WHERE model='new'") == [{'score': 40}]
