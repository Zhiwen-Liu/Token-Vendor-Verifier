"""Model assessments use selected, attributable results and surface differences."""
import json

import pytest

from web import assessment
from web.tests.test_compare_consistency import inputs, pair, live_report, direct_report
from web.tests.test_compare_eval import _publish
from web.tests.test_perf_measurements import _stage
from web.tests.test_versioned_baselines import console, submit


def _run(console, mode='eval', *, official=False, provider='', channel='', model='glm-5.4'):
    client, store, oid = console
    if official:
        rows = store.rows('SELECT id FROM objects WHERE name=?', ('origin',))
        oid = rows[0]['id'] if rows else client.post('/api/objects', json=dict(
            name='origin', url='https://origin.example/v1', is_official=True)).json()['id']
    tid = submit((client, store, oid), mode, model=model, standard_model='glm-5.4')
    spec = store.task(tid)['spec']
    if channel:
        spec['options']['channel'] = channel
    if provider:
        spec['options']['provider-name'] = provider
    store.task_update(tid, spec=spec)
    return tid


def _target(store, **where):
    target, = [t for t in assessment.catalog(store)['targets']
               if all(t[k] == v for k, v in where.items())]
    return target


def _score(value, dataset='arxivmath', **extra):
    return {**dict(dataset=dataset, score=value, success=True, num_samples=100,
                   skipped_count=0), **extra}


def _scores(store, target, tolerances=None, picks=None, reference_id=''):
    report = assessment.report(store, target['id'], picks or {}, tolerances or {},
                               references={'eval': reference_id})
    return {row['id']: row for row in report['sections']['eval']['data']['scores']}


def test_target_picker_exact_identity_latest_usable_per_mode_and_raw(console):
    _, store, _ = console
    old = _run(console, provider='A', channel='12', model='ep-112')
    other = _run(console, provider='A', channel='13')
    _run(console, provider='B', channel='12')
    _run(console, provider='A')
    latest = _run(console, provider='A', channel='12')
    perf = _run(console, mode='perf', provider='A', channel='12')
    bad = _run(console, provider='A', channel='12')
    _publish(store, bad, _score(0, success=False))
    store.task_update(latest, resolved_url='https://provider.example/v1/chat/completions?key=hidden#hidden')
    before = store.db.total_changes
    assert len(assessment.catalog(store)['targets']) == 4
    target = _target(store, provider='A', channel='12')
    assert [b['id'] for b in target['batches']['eval']] == [latest, old]
    assert target['batches']['eval'][1]['request_model'] == 'ep-112'
    sections = assessment.report(store, target['id'], {}, {})['sections']
    assert sections['eval']['task']['url'] == 'https://provider.example/v1/chat/completions'
    assert sections['eval']['task']['url_source'] == 'recorded'
    assert sections['perf']['task']['id'] == perf
    assert sections['perf']['task']['url_source'] == 'derived'
    assert 'hidden' not in json.dumps(sections)
    assert assessment.report(store, target['id'], {'eval':old}, {})['sections']['eval']['task']['id'] == old
    for invalid in ({'eval':other}, {'perf':old}, {'eval':bad}, {'x':old}):
        with pytest.raises(ValueError):
            assessment.report(store, target['id'], invalid, {})
    raw, = assessment.raw(store, store.task(bad))['data']['scores']
    assert raw['score'] is None and raw['problem'] == '评测失败' and 'status' not in raw
    assert store.db.total_changes == before


def test_effect_tolerance_points_boundary_and_independent_reference(console):
    _, store, _ = console
    original = _run(console, official=True)
    incompatible = _run(console, official=True)
    vendor = _run(console)
    _publish(store, original, _score(.5), _score(.6, 'gpqa_diamond'), _score(.5, 'hle'), _score(.71, 'msr_vtt'))
    _publish(store, incompatible, _score(.8, num_samples=200), _score(.6, 'hle', skipped_count=3))
    _publish(store, vendor, _score(.48, passed_count=48), _score(.64, 'gpqa_diamond'),
             _score(.54, 'hle'), _score(.1, 'simple_qa'), _score(.65, 'msr_vtt'))
    target = _target(store, is_official=False)
    scores = _scores(store, target)
    # The latest batch is suggested as a whole. Different sample counts and
    # skips remain visible and the absent GPQA score is not backfilled.
    assert scores['arxivmath']['reference_id'] == incompatible
    assert scores['arxivmath']['delta'] == -32
    assert scores['hle']['delta'] == -6
    assert scores['gpqa_diamond']['reference'] is None
    scores = _scores(store, target, reference_id=original)
    row = scores['arxivmath']
    assert row['reference_id'] == original
    assert (row['score'], row['passed'], row['reference'], row['delta'], row['status']) == (
        48, 48, 50, -2, '持平原厂')
    assert scores['hle']['reference_id'] == original
    assert scores['gpqa_diamond']['status'] == '异常偏高'
    assert scores['gpqa_diamond']['passed'] is None
    assert scores['simple_qa']['status'] == '缺少基线'
    raw = scores['msr_vtt']
    assert (raw['status'], raw['tolerance'], raw['score'], raw['delta']) == ('原始分', None, .65, -.06)
    scores = _scores(store, target, {'gpqa_diamond': 4}, reference_id=original)
    assert scores['gpqa_diamond']['status'] == '持平原厂'
    assert scores['hle']['status'] == '异常偏高'
    _publish(store, vendor, _score(.4799))
    assert _scores(store, target)['arxivmath']['status'] == '低于原厂'
    _publish(store, vendor, _score(0, skipped_count=None))
    row = _scores(store, target, reference_id=original)['arxivmath']
    assert row['score'] == 0 and row['delta'] == -50 and row['status'] == '低于原厂'
    row = _scores(store, _target(store, is_official=True))['arxivmath']
    assert row['status'] == '原厂实测' and row['reference'] is None


def _stats(store, tid, ttft, rate, *, total=4, success=4):
    folder = next((store.directory / 'tasks' / tid / 'artifacts').rglob('benchmark_summary.json')).parent
    (folder / 'benchmark_summary.json').write_text(json.dumps({
        'Total Requests':total, 'Success Requests':success, 'Concurrency':1,
        'Output Throughput (tok/s)': 150, 'Total Throughput (tok/s)': 200}))
    (folder / 'benchmark_stream_stats.json').write_text(json.dumps(dict(
        total=total, success=success, rate_p50=rate, rate_p5=rate/2, ttft_p50=ttft, itl_p50=.002)))
    (folder / 'benchmark_percentile.json').write_text(json.dumps([{'Percentiles':'95%', 'TPOT (ms)':20}]))


def _metric(stage, name, rank='P50'):
    return next(m for m in stage['metrics'] if (m['id'], m['rank']) == (name, rank))


def test_performance_average_comparison_uses_one_batch_and_preserves_units(console):
    _, store, _ = console
    original = _run(console, 'perf', official=True)
    percentiles_only = _run(console, 'perf', official=True)
    _stats(store, percentiles_only, 5, 2)
    vendor = _run(console, 'perf')
    for tid, ttft_ms, rate in ((original, 1250, 90), (vendor, 1500, 92)):
        folder = next((store.directory / 'tasks' / tid / 'artifacts').rglob('benchmark_summary.json')).parent
        (folder / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests':4, 'Success Requests':4, 'Concurrency':1, 'TTFT (ms)':ttft_ms,
            'TPOT (ms)':11.2, 'ITL (ms)':10, 'Avg Latency (s)':6, 'Output Throughput (tok/s)':210}))
        (folder / 'benchmark_stream_stats.json').write_text(json.dumps(
            dict(total=4, success=4, rate_mean=rate, ttft_p50=.5, rate_p50=120, rate_p5=75)))
    target = _target(store, is_official=False)
    stage, = assessment.report(store, target['id'], {}, {})['sections']['perf']['data']['stages']
    assert _metric(stage, 'ttft')['reference'] == 5000
    assert _metric(stage, 'ttft', '平均值')['reference'] is None
    assert _metric(stage, 'tps', '平均值')['delta'] is None
    stage, = assessment.report(store, target['id'], {}, {}, references={'perf': original})[
        'sections']['perf']['data']['stages']
    means = {m['id']: m for m in stage['metrics'] if m['rank'] == '平均值'}
    assert {k: (m['value'], m['unit']) for k, m in means.items()} == {
        'ttft':(1500,'ms'), 'tpot':(11.2,'ms'), 'itl':(10,'ms'), 'latency':(6,'s'), 'tps':(92,'tok/s')}
    assert all(m['reference_ids'] == [original] for m in means.values())
    ttft, tps = means['ttft'], means['tps']
    assert (ttft['reference'], ttft['delta'], ttft['status']) == (1250, 20, '实测')
    assert (tps['reference'], tps['delta'], tps['status']) == (90, 2.22, '实测')
    assert _metric(stage, 'ttft')['reference'] == 500 and _metric(stage, 'tps', 'P5')['value'] == 75
    assert [m['rank'] for m in stage['metrics'] if m['id'] == 'tps'] == [
        '平均值', 'P5', 'P50', 'P90', 'P95', 'P99']
    assert [m['rank'] for m in stage['metrics'] if m['id'] == 'output'] == ['阶段值']
    raw, = assessment.raw(store, store.task(vendor))['data']['stages']
    assert 'means' not in raw
    assert len([m for m in raw['metrics'] if m['rank'] == '平均值']) == 5
    assert 'reference' not in _metric(raw, 'tps', '平均值')


def test_performance_selected_run_and_failed_stages_raw(console):
    _, store, _ = console
    a, b, c, d = [_run(console, 'perf', official=True) for _ in range(4)]
    _stats(store, a, 1.4, 70)
    _stats(store, b, 1.5, 80)
    _stats(store, c, 99, 10, total=10)
    _stats(store, d, 99, 10)
    spec = store.task(d)['spec']
    spec['protocol'] = 'anthropic'
    store.task_update(d, spec=spec)
    vendor = _run(console, 'perf')
    _stats(store, vendor, 1.6, 75)
    store.task_update(vendor, perf_stages=[
        dict(bucket='32k', parallel=1, planned=4, state='completed'),
        dict(bucket='32k', parallel=2, planned=4, state='failed', actual=2, success=0)])
    target = _target(store, is_official=False)
    report = assessment.report(store, target['id'], {}, {})
    stage, failed = report['sections']['perf']['data']['stages']
    ttft, tps = _metric(stage, 'ttft'), _metric(stage, 'tps')
    assert (ttft['value'], ttft['reference'], ttft['delta'], ttft['status']) == (1600, 1500, 6.67, '实测')
    assert (tps['value'], tps['reference'], tps['delta'], tps['status']) == (75, 80, -6.25, '实测')
    assert ttft['reference_ids'] == tps['reference_ids'] == [b] and ttft['count'] == 1
    assert _metric(stage, 'ttft', 'P99')['status'] == '未测得'
    assert _metric(stage, 'tps', 'P5')['value'] == 37.5
    assert _metric(stage, 'tpot', 'P95')['value'] == 20
    assert _metric(stage, 'itl')['value'] == 2
    assert _metric(stage, 'input', '阶段值')['value'] == 50
    assert _metric(failed, 'success', '阶段值')['status'] == '不可比'
    assert _metric(failed, 'success', '阶段值')['value'] == 0
    _stats(store, vendor, 1.6, 75, success=0)
    assert all(t['is_official'] for t in assessment.catalog(store)['targets'])
    raw = assessment.raw(store, store.task(vendor))['data']['stages'][0]
    assert raw['success_count'] == 0 and not raw['eligible']
    assert 'status' not in _metric(raw, 'ttft')
    assert all(m['value'] is None for m in raw['metrics'] if m['rank'] == '平均值')


def test_interface_preserves_original_verdict_and_excludes_record_only(console):
    client, store, _ = console
    ref, vendor = inputs((client, store))
    assert assessment.catalog(store)['targets'] == []
    original = pair(store, ref, vendor)
    target = _target(store, provider='beta')
    section = assessment.report(store, target['id'], {}, {})['sections']['consistency']
    assert section['task']['id'] == original['id'] and section['data']['reference_official']
    assert section['data']['cases'][0]['status'] == 'different'
    assert 'evidence' not in json.dumps(section)
    assert target['object_id'] == vendor['object_id']


def test_interface_live_result(console):
    client, store, _ = console
    live = live_report((client, store), {})
    target = _target(store, provider='live')
    section = assessment.report(store, target['id'], {}, {})['sections']['consistency']
    assert section['task']['id'] == live['id']
    assert section['data']['cases'][0]['status'] == 'consistent'
    assert section['data']['reference_official']


def test_direct_pair_is_measured_on_side_b_without_assuming_a_is_official(console):
    client, store, _ = console
    task = direct_report((client, store), {})
    target = _target(store, provider='vendor')
    assert target['object_id'] == task['target_b']['id']
    section = assessment.report(store, target['id'], {}, {})['sections']['consistency']
    assert not section['data']['reference_official']
    assert section['data']['reference_name'] == 'a'


def test_old_offline_pair_matches_only_unique_frozen_object(console):
    client, store, _ = console
    ref, vendor = inputs((client, store))
    task = pair(store, ref, vendor)
    summary = store.directory / 'tasks' / task['id'] / 'artifacts/consistency/summary.json'
    doc = json.loads(summary.read_text())
    del doc['targets']['b']['object_id']
    summary.write_text(json.dumps(doc))
    tid = submit((client, store, vendor['object_id']), model='beta', standard_model='alpha')
    target = _target(store, provider='beta')
    assert target['batches']['consistency'][0]['id'] == task['id']
    assert target['batches']['eval'][0]['id'] == tid
    obj = store.task(tid)['object']
    store.task_update(tid, object=dict(obj, url='https://other.example/v1'))
    assert len(assessment.catalog(store)['targets']) == 2
    store.task_update(tid, object=dict(obj, id='new-owner'))
    assert len(assessment.catalog(store)['targets']) == 2


def test_explicit_measured_origins_and_orphaned_baselines(console):
    client, store, _ = console
    original = _run(console, provider='legacy-origin')
    _publish(store, original, _score(.72))
    vendor = _run(console)
    _publish(store, vendor, _score(.73))
    target = _target(store, provider='vendor')
    assert _scores(store, target)['arxivmath']['status'] == '缺少基线'
    for mode, tid in [('eval', original), ('perf', _run(console, 'perf', provider='legacy-origin'))]:
        result = client.post('/api/baselines/import', json=dict(
            task_id=tid, model='glm-5.4 · 原厂' if mode == 'eval' else 'glm-5.4', kind='official_test'))
        assert result.status_code == 200, result.text
        if mode == 'eval':
            assert _scores(store, target)['arxivmath']['status'] == '持平原厂'
            assert 'status' not in assessment.raw(store, store.task(vendor))['data']['scores'][0]
        else:
            _run(console, 'perf')
            report = assessment.report(store, target['id'], {}, {})
            assert _metric(report['sections']['perf']['data']['stages'][0], 'ttft')['count'] == 1
        assert client.delete('/api/tasks/' + tid).status_code == 200
    row = _scores(store, target)['arxivmath']
    # The archive is preserved, but no task can be pinned after deletion.
    assert store.rows("SELECT score FROM baselines WHERE source=?", ('official_test:' + original,))[0]['score'] == 72
    assert row['status'] == '缺少基线' and row['reference'] is None and row['delta'] is None
    report = assessment.report(store, target['id'], {}, {})
    metric = _metric(report['sections']['perf']['data']['stages'][0], 'ttft')
    assert metric['status'] == '缺少基线' and metric['reference'] is None


def test_ambiguous_import_does_not_supply_a_reference(console):
    client, store, _ = console
    original = _run(console, provider='legacy-origin')
    _publish(store, original, _score(.72))
    _publish(store, _run(console), _score(.73))
    for kind in ('vendor_test', 'official_test'):
        result = client.post('/api/baselines/import', json=dict(task_id=original, model=kind, kind=kind))
        assert result.status_code == 200
    assert _scores(store, _target(store, provider='vendor'))['arxivmath']['status'] == '缺少基线'


@pytest.mark.parametrize('mode', ['eval', 'perf'])
def test_imported_vendor_overrides_official_role_for_both_views_but_not_raw_task(console, mode):
    client, store, _ = console
    tid = _run(console, mode, official=True, provider='reclassified')
    _run(console, mode, provider='vendor')
    if mode == 'eval':
        store.execute("INSERT INTO baselines VALUES('legacy','arxivmath',70,?,'t0')", ('task:' + tid,))
    items = client.get('/api/comparisons/' + mode).json()['items']
    assert next(i for i in items if i['task_id'] == tid)['is_official']
    assert _target(store, provider='reclassified')['is_official']
    for kind in ('vendor_test', 'official_test'):
        result = client.post('/api/baselines/import', json=dict(
            task_id=tid, kind=kind, model='glm-5.4 · ' + kind if mode == 'eval' else 'glm-5.4'))
        assert result.status_code == 200, result.text
        # A vendor designation and a subsequent conflicting import both exclude
        # this batch from automatic original selection, even for an official object.
        items = client.get('/api/comparisons/' + mode).json()['items']
        assert not next(i for i in items if i['task_id'] == tid)['is_official']
        assert not _target(store, provider='reclassified')['is_official']
        target = _target(store, provider='vendor')
        section = assessment.report(store, target['id'], {}, {})['sections'][mode]
        assert section['reference_id'] == 'none' and not section['references']
        assert assessment.raw(store, store.task(tid))['task']['is_official']


def test_suggestion_skips_failed_supplier_datasets_but_allows_manual_reference(console):
    _, store, _ = console
    match = _run(console, official=True)
    other = _run(console, official=True)
    vendor = _run(console)
    _publish(store, match, _score(.80))
    _publish(store, other, _score(.77, 'mmlu_pro'))
    _publish(store, vendor, _score(.75), _score(None, 'mmlu_pro', success=False))
    target = _target(store, is_official=False)
    row = _scores(store, target)['arxivmath']
    assert (row['reference_id'], row['delta']) == (match, -5)
    rows = _scores(store, target, reference_id=other)
    assert rows['arxivmath']['delta'] is None and rows['mmlu_pro']['reference_id'] == other
    _publish(store, match, _score(None, success=False))
    assert assessment.report(store, target['id'], {}, {})['sections']['eval']['reference_id'] == 'none'


def test_suggestion_excludes_planned_supplier_stages_and_keeps_manual_choice(console):
    _, store, _ = console
    match = _run(console, 'perf', official=True)
    other = _run(console, 'perf', official=True)
    vendor = _run(console, 'perf')
    _stats(store, match, .5, 86)
    _stats(store, vendor, .52, 90)
    # Only the newer reference ran concurrency 8.
    folder = _stage(store, other, 1)
    folder.rename(folder.with_name('parallel_8_number_4'))
    _stage(store, other, 8)
    execution = store.task(vendor)['execution']
    execution['stages'] = [dict(bucket='32k', parallel=p, number=4) for p in (1, 8)]
    store.task_update(vendor, execution=execution)
    target = _target(store, is_official=False)
    auto = assessment.report(store, target['id'], {}, {})['sections']['perf']
    assert auto['reference_id'] == match
    measured, missing = auto['data']['stages']
    assert missing['state'] == 'not_run'
    assert _metric(measured, 'ttft')['delta'] == 4
    assert _metric(measured, 'tps', 'P5')['delta'] == 4.65
    manual = assessment.report(store, target['id'], {}, {}, references={'perf': other})['sections']['perf']
    assert manual['reference_id'] == other
    assert _metric(manual['data']['stages'][0], 'ttft')['delta'] is None


def test_partial_official_import_only_provides_selected_stages(console):
    client, store, _ = console
    original = _run(console, 'perf', provider='legacy-origin')
    vendor = _run(console, 'perf')
    for tid in (original, vendor):
        _stage(store, tid, 8)
    response = client.post('/api/baselines/import', json=dict(
        task_id=original, kind='official_test', stages=['32k·并发1']))
    assert response.status_code == 200, response.text
    target = _target(store, provider='vendor')
    stages = assessment.report(store, target['id'], {}, {})['sections']['perf']['data']['stages']
    assert _metric(stages[0], 'ttft')['reference_ids'] == [original]
    assert _metric(stages[1], 'ttft')['status'] == '缺少基线'


def test_missing_results_and_late_interruption_are_raw_only(console):
    _, store, _ = console
    tid = _run(console)
    _publish(store, tid)
    row, = assessment.raw(store, store.task(tid))['data']['scores']
    assert row['score'] is None and row['samples'] is None and 'status' not in row
    tid = _run(console, 'perf')
    _stats(store, tid, 2.0, 50, total=3, success=3)
    assert not assessment.catalog(store)['targets']
    row, = assessment.raw(store, store.task(tid))['data']['stages']
    assert row['state'] == 'incomplete' and row['planned'] == 4 and row['total'] == 3
