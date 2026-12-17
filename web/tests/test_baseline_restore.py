"""Scoped restores on real joint snapshots, without contacting any providers."""
import sqlite3

import pytest

from web.app import Store
from web.baseline_restore import list_scoped, preview, restore
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app
from web.tests.test_versioned_baselines import console, submit


@pytest.fixture
def store(tmp_path):
    db = Store(tmp_path)
    with db.db:
        db.db.executemany('INSERT INTO baselines VALUES(?,?,?,?,?)', [
            ('mine', 'a', 0, 'task:legacy', 't1'),
            ('mine', 'b', 61, 'official_test:old', 't1'),
            ('vendor', 'b', 42, 'vendor_test:v', 't2'),
            ('hand', 'a', 50, 'manual', 't2'),
            ('init', 'a', 54, 'seed', 't2'),
            ('copy', 'c', 70, 'official:v1:model', 't2'),
        ])
        db.db.execute("INSERT INTO perf_baselines VALUES('m/1','1k · 并发1','TPS',5,'task:p','t1')")
    try:
        yield db
    finally:
        db.db.close()


def state(store):
    return (store.rows('SELECT * FROM baselines ORDER BY model, dataset'),
            store.rows('SELECT * FROM perf_baselines ORDER BY model, scenario, metric'),
            store.rows('SELECT * FROM baseline_snapshots ORDER BY id'))


def test_history_uses_actual_changes_even_for_old_or_mixed_labels(store):
    with store.baseline_change('任务导入') as db:
        db.execute("UPDATE perf_baselines SET value=10")
    with store.baseline_change('任务导入') as db:
        db.execute("UPDATE baselines SET source='official_test:new' WHERE model='mine' AND dataset='b'")
    with store.baseline_change('旧版联合回退') as db:
        db.execute('DELETE FROM baselines')
        db.execute('DELETE FROM perf_baselines')
    store.snapshot_baselines('没有改动')
    assert [r['id'] for r in list_scoped(store, 'measured')] == [3, 2]
    assert [r['id'] for r in list_scoped(store, 'other')] == [3]
    assert [r['id'] for r in list_scoped(store, 'perf')] == [3, 1]
    assert list_scoped(store, 'measured')[0]['count'] == 3
    assert set(list_scoped(store, 'other')[0]) == {'id', 'scope', 'created_at', 'label', 'count'}
    for scope in ('measured', 'perf', 'other'):
        plan = preview(store, scope, 3)
        assert plan['before_count'] == 0
        assert plan['after_count'] == (1 if scope == 'perf' else 3)
        assert all(c['before'] is None for c in plan['changes'])
        restore(store, scope, 3, plan['token'])
    assert len(state(store)[0]) == 6
    assert len(state(store)[1]) == 1


def test_measured_preview_metadata_zero_and_reversible_transaction(store):
    with store.baseline_change('调整实测') as db:
        db.execute("DELETE FROM baselines WHERE model='mine' AND dataset='a'")
        db.execute("UPDATE baselines SET source='official_test:new',updated='t3' WHERE model='mine'")
        db.execute("INSERT INTO baselines VALUES('extra','a',12,'vendor_test:extra','t4')")
    original = state(store)
    plan = preview(store, 'measured', 1)
    assert state(store) == original
    assert [(c['model'], c['dataset'], c['before'], c['after']) for c in plan['changes']] == [
        ('extra', 'a', 12, None), ('mine', 'a', None, 0), ('mine', 'b', 61, 61)]
    assert plan['changes'][2]['before_source'] == 'official_test:new'
    assert plan['changes'][2]['after_source'] == 'official_test:old'
    with store.baseline_change('其他改动') as db:
        db.execute("UPDATE baselines SET score=71 WHERE source='manual'")
        db.execute("UPDATE perf_baselines SET value=88")
    before, perf, history = state(store)
    result = restore(store, 'measured', 1, plan['token'])
    rows, after_perf, latest = state(store)
    assert result['ok'] and result['count'] == 3
    assert after_perf == perf and latest[:-1] == history
    assert next(r for r in rows if r['source'] == 'manual')['score'] == 71
    assert next(r for r in rows if r['model'] == 'mine' and r['dataset'] == 'b')['updated'] == 't1'
    backup = preview(store, 'measured', latest[-1]['id'])
    restore(store, 'measured', backup['id'], backup['token'])
    assert state(store)[:2] == (before, perf)


def test_perf_respects_exact_metric_key_and_preserves_all_eval_rows(store):
    with store.baseline_change('性能') as db:
        db.execute("UPDATE perf_baselines SET value=0")
        db.execute("INSERT INTO perf_baselines VALUES('m/1','1k','并发1 · TPS',123,'manual','t2')")
    with store.baseline_change('录入') as db:
        db.execute("UPDATE baselines SET score=30")
    before = state(store)[0]
    plan = preview(store, 'perf', 1)
    assert [(c['scenario'], c['metric'], c['before'], c['after']) for c in plan['changes']] == [
        ('1k', '并发1 · TPS', 123, None), ('1k · 并发1', 'TPS', 0, 5)]
    restore(store, 'perf', 1, plan['token'])
    assert state(store)[:2] == (before, [dict(model='m/1', scenario='1k · 并发1', metric='TPS',
                                            value=5, source='task:p', updated='t1')])


@pytest.mark.parametrize('scope,model,source', [
    ('measured', 'mine', 'manual'), ('other', 'hand', 'task:legacy')])
def test_reject_cross_scope_collision_even_after_preview(store, scope, model, source):
    with store.baseline_change('删除') as db:
        db.execute("DELETE FROM baselines WHERE model=? AND dataset='a'", (model,))
    plan = preview(store, scope, 1)
    with store.baseline_change('另一来源') as db:
        db.execute("INSERT INTO baselines VALUES(?,'a',100,?,'t4')", (model, source))
    before = state(store)
    with pytest.raises(ValueError, match='无法覆盖'):
        preview(store, scope, 1)
    with pytest.raises(ValueError, match='无法覆盖'):
        restore(store, scope, 1, plan['token'])
    assert state(store) == before


def test_stale_or_wrong_scope_confirmation_is_rejected(store):
    with store.baseline_change('录入') as db:
        db.execute('UPDATE baselines SET score=12')
    plan = preview(store, 'other', 1)
    with store.baseline_change('再录入') as db:
        db.execute("UPDATE baselines SET updated='t2b' WHERE model='copy'")
    before = state(store)
    for scope, sid in [('measured', 1), ('other', 2), ('other', 1)]:
        with pytest.raises(ValueError, match='预览已失效'):
            restore(store, scope, sid, plan['token'])
    assert state(store) == before


def test_failed_restore_rolls_back_changes_and_backup(store):
    with store.baseline_change('删除') as db:
        db.execute('DELETE FROM baselines')
    plan = preview(store, 'other', 1)
    before = state(store)
    store.execute("""CREATE TRIGGER fail BEFORE INSERT ON baselines WHEN NEW.model='init'
                     BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
    with pytest.raises(sqlite3.IntegrityError, match='fixture'):
        restore(store, 'other', 1, plan['token'])
    assert state(store) == before


def test_bad_snapshot_scope_or_id_cannot_clear_rows(store):
    store.snapshot_baselines('无变化')
    before = state(store)
    with pytest.raises(ValueError, match='无需恢复'):
        restore(store, 'other', 1, preview(store, 'other', 1)['token'])
    for scope, sid in [('all', 1), ('measured', 0), ('other', 99)]:
        with pytest.raises(ValueError):
            preview(store, scope, sid)
    assert state(store) == before
    for value in ('{}', 'not JSON', '[{"model": "m"}]'):
        store.execute('UPDATE baseline_snapshots SET eval_data=?', (value,))
        before = state(store)
        with pytest.raises(ValueError, match='快照'):
            restore(store, 'measured', 1, 'anything')
        assert state(store) == before


def test_scoped_http_restore_preserves_independent_writes_and_blocks_ambiguous_legacy_call(tmp_path):
    app = create_app(tmp_path, run_jobs=False)
    snapshots = '/api/baselines/snapshots'
    with AuthenticatedClient(app, headers=HEADERS) as client:
        store = app.state.store
        with store.baseline_change('任务导入') as db:
            db.execute("INSERT INTO baselines VALUES('vendor','a',75,'vendor_test:v','t2')")
        manual = dict(model='own', dataset='a', score=48)
        assert client.post('/api/baselines', json=manual).status_code == 201
        assert client.post('/api/baselines', json=dict(manual, model='vendor')).status_code == 409
        assert client.get(snapshots, params={'scope': 'unknown'}).status_code == 422
        assert client.get(snapshots, params={'scope': 'perf'}).json()['snapshots'] == []
        measured, = client.get(snapshots, params={'scope': 'measured'}).json()['snapshots']
        sid = measured['id']
        assert measured['count'] == 0 and 'eval_data' not in measured
        assert client.get(f'{snapshots}/{sid}/preview').status_code == 422
        plan = client.get(f'{snapshots}/{sid}/preview', params={'scope': 'measured'}).json()
        assert plan['before_count'] == 1 and plan['after_count'] == 0
        assert plan['changes'][0]['model'] == 'vendor'
        perf = dict(model='test', scenario='32k', metric='TPS', value=88)
        assert client.post('/api/perf-baselines', json=perf).status_code == 201
        before = state(store)
        assert client.post('/api/baselines/rollback', json={'target': f'snapshot:{sid}'}).status_code == 409
        payload = dict(scope='measured', snapshot_id=sid, token=plan['token'])
        for bad in (dict(payload, scope='other'), dict(payload, token='')):
            assert client.post('/api/baselines/restore', json=bad).status_code == 422
        assert state(store) == before
        result = client.post('/api/baselines/restore', json=payload)
        assert result.status_code == 200 and result.json()['scope'] == 'measured'
        after = state(store)
        assert after[0] == [row for row in before[0] if row['model'] != 'vendor']
        assert after[1] == before[1] and after[2][:-1] == before[2]
        assert client.post('/api/baselines/restore', json=payload).status_code == 422
        assert state(store) == after
        assert client.get(snapshots, params={'scope': 'other'}).json()['snapshots'][0]['label'] == '手动录入'


@pytest.fixture
def mixed(console):
    """Older installations can contain multiple source types under a single name."""
    client, store, _ = console
    with store.baseline_change('混合来源') as db:
        db.executemany("INSERT INTO baselines VALUES('Org/A',?,?,?,'t0')", [
            ('arxivmath', 0, 'task:legacy'), ('hle', 10, 'official_test:direct'),
            ('simple_qa', 20, 'vendor_test:reseller'), ('mmlu_pro', 31, 'manual'),
            ('gpqa_diamond', 32, 'seed'), ('live_code_bench', 33, 'official:v1:copy')])
    return {r['dataset']: r for d in client.get('/api/baselines').json()['datasets']
            for r in d['entries'] if r['model'] == 'Org/A'}


def test_mixed_reference_selection_freezes_only_the_chosen_source(console, mixed):
    client, store, _ = console
    by_scope = {'measured': {'arxivmath': 0, 'hle': 10, 'simple_qa': 20},
                'other': {'mmlu_pro': 31, 'gpqa_diamond': 32, 'live_code_bench': 33}}
    assert {k: r['scope'] for k, r in mixed.items()} == {
        k: scope for scope, row in by_scope.items() for k in row}
    for scope, expected in by_scope.items():
        tid = submit(console, baseline=scope, baseline_model='org/a')
        path = '/api/tasks/' + tid + '/baseline'
        ref = client.get(path).json()['reference']
        assert ref['choice'] == scope
        assert {r['dataset_id']: r['scores'] for r in ref['rows']} == {
            k: {'glm-5.4': v} for k, v in expected.items()}
        assert {r['source'] for r in ref['origin']} == {mixed[k]['source'] for k in expected}
        dataset = next(iter(expected))
        assert client.delete('/api/baselines', params=dict(
            model='Org/A', dataset=dataset, scope=scope, updated='t0')).status_code == 200
        assert client.get(path).json()['reference'] == ref
        assert store.task(submit(console, replay=tid))['baseline_ref'] == store.task(tid)['baseline_ref']


def test_scoped_reference_never_falls_back_to_wrong_source_or_mode(console):
    client, store, obj = console
    with store.baseline_change('实测') as db:
        db.execute("INSERT INTO baselines VALUES('local','arxivmath',75,'vendor_test:t','t2')")
    assert client.post('/api/baselines', json=dict(model='manual', dataset='hle', score=60)).status_code == 201
    for scope, missing, present in [('measured', 'manual', 'local'), ('other', 'local', 'manual')]:
        body = dict(object_id=obj, model='glm-5.4', baseline=scope)
        assert client.post('/api/tasks', json=dict(body, mode='eval', baseline_model=missing,
                                                   datasets=['arxivmath'])).status_code == 422
        assert client.post('/api/tasks', json=dict(body, mode='perf', baseline_model=present,
                                                   options={'bucket': '32k'})).status_code == 422
    assert not store.rows('SELECT id FROM tasks')


def test_manual_input_and_stale_deletes_leave_mixed_references_untouched(console, mixed):
    client, store, _ = console
    before = state(store)
    for model, dataset in [('Org/A', 'arxivmath'), ('org/a', 'new-dataset')]:
        assert client.post('/api/baselines', json=dict(
            model=model, dataset=dataset, score=77)).status_code == 409
    row = mixed['hle']
    params = {k: row[k] for k in ('model', 'dataset', 'scope', 'updated')}
    for stale in [dict(params, scope='other'), dict(params, updated='t1'),
                  {k: v for k, v in params.items() if k != 'updated'},
                  {k: v for k, v in params.items() if k != 'scope'}]:
        assert client.delete('/api/baselines', params=stale).status_code == 409
    assert state(store) == before
    assert client.delete('/api/baselines', params=params).status_code == 200
    after = state(store)
    assert after[0] == [r for r in before[0] if (r['model'], r['dataset']) != ('Org/A', 'hle')]
    assert after[2][:-1] == before[2]
    assert client.delete('/api/baselines', params=params).status_code == 409
    assert state(store) == after


def test_legacy_row_delete_cannot_combine_measurements_and_other_references(console):
    client, store, _ = console
    store.execute("INSERT INTO baselines VALUES('local sample','hle',89,'task:old','t1')")
    before = state(store)
    assert client.delete('/api/baselines/rows', params={'dataset':'hle'}).status_code == 409
    for score in (-1, 101):
        assert client.post('/api/baselines', json=dict(model='hand', dataset='hle', score=score)).status_code == 422
    assert state(store) == before
