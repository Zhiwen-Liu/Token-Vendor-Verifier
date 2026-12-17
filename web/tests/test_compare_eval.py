"""Evaluation comparisons use immutable batches and do not edit historical data."""
import json

from web import compare_eval
from web.tests.test_versioned_baselines import console, submit


def _publish(store, tid, *entries):
    path = store.directory / 'tasks' / tid / 'artifacts' / 'all_eval_summary.json'
    path.write_text(json.dumps({'results': entries}))
    return path


def _catalog(store):
    return compare_eval.catalog(store, store.all_tasks())


def _scores(data):
    return {s['id']: s for s in data['scores']}


def test_compare_eval_identity_conditions_and_read_only_api(console):
    client, store, _ = console
    first = submit(console, model='GLM-5.4')
    second = submit(console)
    path = _publish(store, first,
        dict(dataset='mmlu_pro', score=.8855, success=True, num_samples=100, skipped_count=0),
        dict(dataset='hle', score=43.7, success=True, num_samples=30, skipped_count=1,
             output_dir='hidden-sentinel', metrics={'prompt_template': 'hidden-sentinel'}),
        dict(dataset='gpqa_diamond', score=0, success=True, num_samples=10, skipped_count=0))
    task = store.task(first)
    spec = dict(task['spec'], datasets=['mmlu_pro', 'hle', 'gpqa_diamond'],
                options={'judge-model': 'reviewer', 'judge-url': 'https://hidden-sentinel.example',
                         'provider-name': '测试供应商', 'channel': '01', 'limit': '100'})
    store.task_update(first, spec=spec)
    for alias in ('原厂', '原厂同名批次'):
        result = client.post('/api/baselines/import', json={'model': alias, 'kind': 'official_test', 'task_id': first})
        assert result.status_code == 200

    path_before = path.read_bytes()
    db_before = store.db.total_changes
    url = '/api/comparisons/eval'
    items = client.get(url).json()['items']
    assert len(items) == 3
    assert all(i['model'] == 'glm-5.4' for i in items)
    meta = next(i for i in items if i['id'] == first)
    assert (meta['kind'], meta['provider'], meta['channel']) == ('official_test', '测试供应商', '01')
    assert meta['summary'] == '3 个数据集'
    assert '_data' not in meta
    revisions = {i['id']: i['revision'] for i in items}
    selection = dict(ids=[first, second], revisions=revisions, reference=first)
    result = client.post(url, json=selection)
    assert result.status_code == 200, result.text
    assert 'hidden-sentinel' not in result.text
    rows = result.json()['rows']
    scores = _scores(rows[0]['data'])
    assert scores['mmlu_pro']['score'] == 88.55
    assert scores['mmlu_pro']['limit'] == 100 and scores['mmlu_pro']['judge'] == ''
    assert scores['hle']['judge'] == 'reviewer'
    assert (scores['hle']['score'], scores['hle']['samples'], scores['hle']['skipped']) == (43.7, 30, 1)
    assert scores['gpqa_diamond']['repeats'] == 3 and scores['gpqa_diamond']['score'] == 0
    assert set(_scores(rows[1]['data'])) == {'arxivmath'}
    assert store.db.total_changes == db_before
    assert path.read_bytes() == path_before
    # Keep the same dataset count while changing a score.
    path.write_text(path.read_text().replace('0.8855', '0.8055'))
    assert client.post(url, json=selection).status_code == 409


def test_compare_eval_uses_selected_upstream_version_only_as_reference(console):
    client, store, _ = console
    tid = submit(console)
    store.execute("UPDATE upstream_state SET active_version='2026-12-01' WHERE mode='eval'")
    url = '/api/comparisons/eval'
    items = client.get(url).json()['items']
    ref, = [i for i in items if i['kind'] == 'upstream']
    assert '2026-12-01' in ref['provider']
    selection = dict(ids=[tid, ref['id']], revisions={i['id']: i['revision'] for i in items})
    assert client.post(url, json=selection).status_code == 422
    data = client.post(url, json=dict(selection, reference=ref['id'])).json()['rows'][1]['data']
    assert data['version'] == '2026-12-01'
    assert _scores(data)['arxivmath']['score'] == 45.54


def test_compare_eval_deleted_tasks_keep_distinct_sources_under_same_name(console):
    client, store, _ = console
    for dataset, score in [('hle', .005), ('simple_qa', 31.2)]:
        tid = submit(console)
        _publish(store, tid, dict(dataset=dataset, score=score, success=True))
        result = client.post('/api/baselines/import', json=dict(
            task_id=tid, model='glm-5.4 · 厂商', kind='vendor_test'))
        assert result.status_code == 200
        assert client.delete('/api/tasks/' + tid).status_code == 200
    store.execute("INSERT INTO baselines VALUES('glm-5.4', 'x', 50, 'manual', 'today')")
    records = [i for i in _catalog(store) if i['kind'] != 'upstream']
    assert len(records) == 2
    assert all(not r['task_id'] and r['provider'] == '厂商' and r['kind'] == 'vendor_test' for r in records)
    scores = [compare_eval.load(store, item)['scores'] for item in records]
    assert all(len(s) == 1 for s in scores)
    assert {s[0]['id']: s[0]['score'] for s in scores} == {'hle': 0.5, 'simple_qa': 31.2}


def test_compare_eval_malformed_scores_and_subset_scope(console, tmp_path):
    _, store, _ = console
    tid = submit(console, model='custom')
    metric = dict(name='mean_acc', categories=[dict(subsets=[dict(name='short', num=20),
                  dict(name='overall', is_aggregate=True)])])
    path = _publish(store, tid,
        dict(dataset='longbench_v2', score=.50, success=True, metrics={'metrics': [metric]}),
        dict(dataset='msr_vtt', score=.625, success=True),
        dict(dataset='gpqa_diamond', score=80, success=False),
        dict(dataset='arxivmath', score=1, success=True),
        dict(dataset='arxivmath', score=.8, success=True),
        dict(dataset='hle', score=float('nan'), success=True),
        dict(dataset='simple_qa', score=True, success=True),
        dict(dataset='mmlu_pro', score=1234, success=True))
    batch, = _catalog(store)
    assert batch['summary'] == '2 个数据集'
    scores = _scores(compare_eval.load(store, batch))
    assert scores['longbench_v2']['subsets'] == ['short']
    assert scores['longbench_v2']['metric'] == 'mean_acc'
    assert scores['msr_vtt']['score'] == .625 and scores['msr_vtt']['unit'] != '%'
    assert scores['gpqa_diamond']['problem'] == '评测失败'
    assert scores['arxivmath']['problem'] == '重复记录'
    assert all(scores[name]['score'] is None for name in ['hle', 'simple_qa', 'mmlu_pro'])
    other = tmp_path / 'unpublished.json'
    path.rename(other)
    path.symlink_to(other)
    assert _catalog(store)[0]['disabled']
    store.execute("UPDATE tasks SET status='failed' WHERE id=?", (tid,))
    assert not _catalog(store)
