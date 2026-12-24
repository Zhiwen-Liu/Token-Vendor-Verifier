"""Independent supplier, original and retest choices in read-only model reports."""
import json

from web import assessment, assessment_api
from web.tests.test_assessment_exports import _download, _model
from web.tests.test_assessment_logic import _metric, _run, _score, _stats, _target
from web.tests.test_compare_eval import _publish
from web.tests.test_perf_measurements import _stage
from web.tests.test_retest_assessment import _eval_pair, _retest, _samples
from web.tests.test_versioned_baselines import console


def _options(store, tid, **values):
    spec = store.task(tid)['spec']
    spec['options'].update(values)
    store.task_update(tid, spec=spec)


def test_eval_pin_includes_only_selected_evidence_and_displays_config_differences(console):
    client, store, _ = console
    vendor = _run(console)
    _publish(store, vendor, _score(.75), _score(.50, 'hle'))
    target = _target(store, is_official=False)
    url, params, first = _model(client, target, eval=vendor)
    assert first['sections']['eval']['reference_id'] == 'none'
    origin = _run(console, official=True)
    _publish(store, origin, _score(.80), _score(.51, 'hle', num_samples=50), _score(.40, 'simple_qa'))
    _options(store, origin, **{'judge-url': 'https://example.invalid/v1?token=private', 'limit': '50'})
    _options(store, vendor, **{'judge-url': 'https://private.invalid/v1', 'limit': '100'})
    picks = dict(eval=vendor, eval_ref=origin)
    url, params, pinned = _model(client, target, **picks)
    section = pinned['sections']['eval']
    assert section['reference_id'] == section['reference_task']['id'] == origin
    assert {'题数上限', '裁判服务'} <= {row['name'] for row in section['differences']}
    assert 'private' not in json.dumps(section) and 'judge_key' not in json.dumps(section)
    math, hle, simple = section['data']['scores']
    assert math['delta'] == -5 and hle['delta'] == -1
    assert simple['reference_only'] and simple['score'] is None and simple['reference'] == 40
    assert simple['delta'] is None
    assert len(assessment.raw(store, store.task(vendor))['data']['scores']) == 2
    later = _run(console, official=True)
    _publish(store, later, _score(.41))
    before = store.db.total_changes
    assert _model(client, target, **picks)[2]['revision'] == pinned['revision']
    assert client.get(url, params=params).status_code == 200
    assert client.get(url, params=dict(params, eval_ref=later)).status_code == 409
    unpaired = _model(client, target, eval=vendor, eval_ref='none')[2]['sections']['eval']
    assert not unpaired['reference_task'] and not unpaired['reference_data']
    assert all(row['delta'] is None for row in unpaired['data']['scores'])
    assert store.db.total_changes == before
    _publish(store, origin, _score(.81))
    assert client.get(url, params=params).status_code == 409


def test_reject_wrong_reference_ids_and_keep_retest_plan_bound_to_explicit_choice(console):
    client, store, _ = console
    origin = _run(console, official=True)
    _publish(store, origin, _score(.72))
    _publish(store, _run(console, official=True), _score(.81))
    vendor = _run(console)
    foreign = _run(console, official=True)
    store.task_update(foreign, spec=dict(store.task(foreign)['spec'], standard_model='unrelated'))
    wrong_mode = _run(console, 'perf', official=True)
    target = _target(store, is_official=False)
    for invalid in (vendor, foreign, wrong_mode, '../invalid', 'deleted'):
        response = client.get('/api/assessments/' + target['id'], params={'eval_ref': invalid})
        assert response.status_code == 422
    source = assessment_api.retest_source(store, store.task(vendor), origin)
    assert source['data']['scores'][0]['reference'] == 72
    assert source['reference_task']['id'] == origin
    source = assessment_api.retest_source(store, store.task(vendor), 'none')
    assert source['data']['scores'][0]['reference'] is None
    assert source['reference_task'] is None


def test_perf_single_pair_changes_as_a_whole_without_admission_or_config_gates(console):
    client, store, _ = console
    vendor = _run(console, 'perf')
    _stats(store, vendor, .62, 62, success=3)
    _options(store, vendor, warmup='4')
    execution = store.task(vendor)['execution']
    execution['buckets']['32k']['warmup'] = 4
    store.task_update(vendor, execution=execution)
    origin = _run(console, 'perf', official=True)
    _stats(store, origin, .50, 45)
    later = _run(console, 'perf', official=True)
    _stats(store, later, .69, 95)
    incomplete = _run(console, 'perf', official=True)
    _stats(store, incomplete, 1, 80, success=2)
    _stage(store, incomplete, 8)
    target = _target(store, is_official=False)
    default = _model(client, target)[2]['sections']['perf']
    assert default['reference_id'] == later
    assert {r['id'] for r in default['references']} == {origin, later, incomplete}
    stage, = default['data']['stages']
    assert _metric(stage, 'ttft')['delta'] == -10.14
    assert _metric(stage, 'tps')['reference'] == 95
    assert not any(text in json.dumps(default, ensure_ascii=False) for text in ('准入', '建议复测', '正常范围'))
    # Different request volumes and warmups stay visible, while the difference
    # remains relative to the explicitly selected original (never a pooled run).
    _options(store, origin, warmup='8')
    _stats(store, origin, .50, 45, total=500, success=500)
    path = next((store.directory / 'tasks' / origin / 'artifacts').rglob('benchmark_summary.json'))
    path.parent.rename(path.parent.with_name('parallel_1_number_500'))
    section = _model(client, target, perf_ref=origin)[2]['sections']['perf']
    stage, = section['data']['stages']
    assert {d['name'] for d in section['differences']} >= {'预热请求数', '计划请求数'}
    assert (stage['planned'], stage['total'], stage['success_count']) == (4, 4, 3)
    assert (stage['reference_stage']['planned'], stage['reference_stage']['total']) == (500, 500)
    assert _metric(stage, 'ttft')['delta'] == 24 and _metric(stage, 'tps')['reference'] == 45
    success = _metric(stage, 'success', '阶段值')
    assert (success['delta'], success['delta_unit']) == (-25, '个百分点')
    manual = _model(client, target, perf_ref=incomplete)[2]['sections']['perf']
    comparable, extra = manual['data']['stages']
    assert _metric(comparable, 'success', '阶段值')['delta'] == 25
    assert extra['reference_only'] and extra['total'] is None and extra['reference_stage']['parallel'] == 8
    assert _metric(extra, 'tps')['value'] is None and _metric(extra, 'tps')['reference'] == 100


def test_multi_scenes_never_zip_unrelated_stages_or_divide_by_zero(console):
    client, store, _ = console
    vendor = _run(console, 'perf')
    other = _run(console, 'perf', official=True)
    _stats(store, other, 0, 73)
    folder = next((store.directory / 'tasks' / other / 'artifacts').rglob('benchmark_summary.json')).parent
    summary = folder / 'benchmark_summary.json'
    summary.write_text(json.dumps(dict(json.loads(summary.read_text()), Concurrency=8)))
    folder.rename(folder.with_name('parallel_8_number_4'))
    target = _target(store, is_official=False)
    assert _model(client, target)[2]['sections']['perf']['reference_id'] == 'none'
    manual = _model(client, target, perf_ref=other)[2]['sections']['perf']
    stage, = manual['data']['stages']
    assert stage['parallel'] == 1 and stage['reference_stage']['parallel'] == 8
    assert any(d['name'] == '压测场景' for d in manual['differences'])
    assert _metric(stage, 'ttft')['delta'] is None and _metric(stage, 'ttft')['reference'] == 0
    assert _metric(stage, 'tps')['delta'] == 23.29
    _stage(store, vendor, 2)
    stages = _model(client, target, perf_ref=other)[2]['sections']['perf']['data']['stages']
    assert [stage['parallel'] for stage in stages] == [1, 2, 8]
    assert all(_metric(stage, 'tps')['delta'] is None for stage in stages)


def test_independent_retest_toggles_count_items_and_pin_export_content(console):
    client, store, _ = console
    ev_ref = _eval_pair(console, official=True)
    ev = _eval_pair(console)
    _samples(store, ev, 'arxivmath_x,1,0,first-data,a\ngpqa_diamond_x,2,1,kept-data,b\n')
    previous = _retest(console, ev, 'arxivmath')
    _publish(store, previous, _score(.81))
    current = _retest(console, ev, 'arxivmath')
    _publish(store, current, _score(.76))
    _samples(store, current, 'arxivmath_x,1,1,retested-data,a\n')
    pf_ref = _run(console, 'perf', official=True)
    pf = _run(console, 'perf')
    _stats(store, pf, .6, 50)
    pf_child = _retest(console, pf, '32k:1')
    _stage(store, pf_child, 1)
    _stats(store, pf_child, .7, 77, success=3)
    target = _target(store, is_official=False)
    picks = dict(eval=ev, perf=pf, eval_ref=ev_ref, perf_ref=pf_ref)
    before = store.db.total_changes
    for apply_eval, apply_perf in ((True, False), (False, True)):
        path, params, result = _model(client, target, **picks, eval_retests=apply_eval, perf_retests=apply_perf)
        e, p = result['sections']['eval'], result['sections']['perf']
        assert e['reference_id'] == ev_ref and p['reference_id'] == pf_ref
        assert e['retest_count'] == p['retest_count'] == 1
        assert e['use_retests'] == apply_eval and p['use_retests'] == apply_perf
        score, untouched = e['data']['scores']
        assert score['score'] == (76 if apply_eval else 80)
        assert untouched['score'] == 60 and 'source_task_id' not in untouched
        stage, = p['data']['stages']
        assert (_metric(stage, 'tps')['value'], _metric(stage, 'ttft')['value'], stage['success_count']) == (
            (77, 700, 3) if apply_perf else (50, 600, 4))
        assert client.get(path, params=dict(params, eval_retests=not apply_eval)).status_code == 409
        for fmt in ('html', 'xlsx'):
            report = str(_download(client, path, params, fmt))
            assert 'kept-data' in report
            assert ('retested-data' in report) == apply_eval
            assert ('first-data' in report) != apply_eval
            assert (pf_child in report) == apply_perf
            assert (current in report) == apply_eval
            assert previous not in report
    assert store.db.total_changes == before


def test_only_affected_dataset_changes_and_unselected_retests_do_not_invalidate_export(console):
    client, store, _ = console
    datasets = ['mmlu_pro', 'gpqa_diamond', 'hle', 'simple_qa']
    origin = _run(console, official=True)
    parent = _run(console)
    settings = store.task(parent)['execution']['datasets']['arxivmath']
    for tid, result in [(origin, .32), (parent, .37)]:
        store.task_update(tid, spec=dict(store.task(tid)['spec'], datasets=datasets),
                          execution={'datasets': {ds: settings for ds in datasets}})
        _publish(store, tid, *(_score(result if ds == 'hle' else .8, ds) for ds in datasets))
    target = _target(store, is_official=False)
    picks = dict(eval=parent, eval_ref=origin)
    _, original_params, _ = _model(client, target, **picks, eval_retests=False)
    _, active_params, _ = _model(client, target, **picks)
    child = _run(console)
    store.task_update(child, spec=dict(store.task(child)['spec'], datasets=['hle']),
                      execution={'datasets': {'hle': settings}}, retest_of=parent, retest_ids=['hle'])
    _publish(store, child, _score(.33, 'hle'))
    path, _, first = _model(client, target, **picks, eval_retests=False)
    _, _, latest = _model(client, target, **picks)
    raw = first['sections']['eval']['data']['scores']
    adopted = latest['sections']['eval']['data']['scores']
    assert len(adopted) == len(raw) == 4
    assert [(a['id'], a['score'], a['delta'], a['status']) for a in adopted if a['id'] == 'hle'] == [
        ('hle', 33, 1, '持平原厂')]
    assert (raw[2]['score'], raw[2]['delta'], raw[2]['status']) == (37, 5, '异常偏高')
    assert [i for i, (a, b) in enumerate(zip(adopted, raw)) if a != b] == [2]
    assert client.get(path, params=active_params).status_code == 409
    assert client.get(path, params=original_params).status_code == 200


def test_retest_cannot_replace_results_when_actual_settings_do_not_match(console):
    client, store, _ = console
    parent = _run(console)
    _publish(store, parent, _score(.60))
    child = _retest(console, parent, 'arxivmath')
    _publish(store, child, _score(.88))
    execution = store.task(child)['execution']
    execution['datasets']['arxivmath']['max_tokens'] = 7
    store.task_update(child, execution=execution)
    perf = _run(console, 'perf')
    _stats(store, perf, 1, 50)
    attempt = _retest(console, perf, '32k:1')
    _stage(store, attempt, 1)
    _stats(store, attempt, .1, 100)
    execution = store.task(attempt)['execution']
    execution['buckets']['32k']['warmup'] = 7
    store.task_update(attempt, execution=execution)
    target = _target(store, is_official=False)
    sections = _model(client, target)[2]['sections']
    assert sections['eval']['retest_count'] == sections['perf']['retest_count'] == 0
    row, = sections['eval']['data']['scores']
    stage, = sections['perf']['data']['stages']
    assert row['score'] == 60 and row['failed_retest_id'] == child
    assert _metric(stage, 'tps')['value'] == 50 and stage['failed_retest_id'] == attempt
