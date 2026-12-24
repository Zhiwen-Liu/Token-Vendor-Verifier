"""Supplier retests preserve original reports and contribute per item."""
import asyncio
import json

from tvv.consistency.runner import execute
from web import assessment, assessment_api
from web.tests.test_assessment_exports import _download, _model, _records
from web.tests.test_assessment_logic import _metric, _run, _score, _scores, _stats, _target
from web.tests.test_compare_consistency import direct_report
from web.tests.test_compare_eval import _publish
from web.tests.test_interface import transport
from web.tests.test_perf_measurements import _stage
from web.tests.test_review_regressions import BASIC
from web.tests.test_versioned_baselines import console


def _retest(console, parent, *ids, status='succeeded'):
    client, store, _ = console
    url = f'/api/tasks/{parent}/retest'
    plan = client.get(url)
    assert plan.status_code == 200, plan.text
    res = client.post(url, json={'ids': ids, 'revision': plan.json()['revision']})
    assert res.status_code == 201, res.text
    tid = res.json()['id']
    (store.directory / 'tasks' / tid / 'artifacts').mkdir(exist_ok=True)
    store.execute('UPDATE tasks SET status=? WHERE id=?', (status, tid))
    return tid


def _eval_pair(console, **fields):
    _, store, _ = console
    tid = _run(console, **fields)
    spec = store.task(tid)['spec']
    store.task_update(tid, spec=dict(spec, datasets=['arxivmath', 'gpqa_diamond']))
    _publish(store, tid, _score(.8), _score(.6, 'gpqa_diamond'))
    return tid


def _samples(store, tid, data):
    path = store.directory / 'tasks' / tid / 'artifacts' / 'per_sample_details.csv'
    path.write_text('dataset,sample_id,score,request,response\n' + data)
    return path


def test_per_dataset_retests_keep_prior_valid_and_export_correct_samples(console):
    client, store, _ = console
    _eval_pair(console, official=True)
    parent = _eval_pair(console)
    _samples(store, parent, 'arxivmath_x,1,0,old-a,a\ngpqa_diamond_test,2,1,keep-b,b\n')
    child = _retest(console, parent, 'arxivmath')
    _publish(store, child, _score(.74, passed_count=74))
    path = _samples(store, child, 'arxivmath_x,1,1,fresh-a,a\ngpqa_diamond_test,2,0,unrelated,b\n')
    failed = _retest(console, parent, 'arxivmath', status='failed')
    _publish(store, failed, _score(0, success=False))
    target = _target(store, is_official=False)
    assert [b['id'] for b in target['batches']['eval']] == [parent]
    url, params, data = _model(client, target)
    a, b = data['sections']['eval']['data']['scores']
    assert (a['score'], a['passed'], a['status'], a['source_task_id']) == (74, 74, '低于原厂', child)
    assert a['source_created'] == store.task(child)['created'] and a['failed_retest_id'] == failed
    assert b['score'] == 60 and 'source_task_id' not in b
    html = _download(client, url, params, 'html')
    book = _download(client, url, params, 'xlsx')
    for text in (html, str(book)):
        assert a['failed_retest_reason'] == '评测失败' and a['failed_retest_reason'] in text
        assert 'fresh-a' in text and 'keep-b' in text
        assert 'old-a' not in text and 'unrelated' not in text
        assert child in text and failed in text
    columns, *samples = book['效果测试明细']
    assert {r[columns.index('请求原文')]:r[columns.index('实测任务 ID')] for r in samples} == {
        'fresh-a':child, 'keep-b':parent}
    raw = _download(client, f'/api/tasks/{parent}/export', {}, 'html')
    assert 'old-a' in raw and 'fresh-a' not in raw and child not in raw
    _, original_params, original = _model(client, target, eval=parent, eval_retests=False)
    assert original['sections']['eval']['retest_count'] == 1
    for fmt in ('html', 'xlsx'):
        report = str(_download(client, url, original_params, fmt))
        assert 'old-a' in report and 'keep-b' in report and 'fresh-a' not in report
        assert child not in report and failed not in report
    assert client.get(url, params=dict(params, eval_retests=False)).status_code == 409
    path.write_text('dataset,sample_id,score\narxivmath,1,0\n')
    assert client.get(url, params=params).status_code == 409
    assert client.get(url, params=original_params).status_code == 200


def test_latest_valid_can_be_worse_and_ignores_unselected_or_incompatible_rows(console):
    _, store, _ = console
    parent = _eval_pair(console)
    first = _retest(console, parent, 'arxivmath')
    _publish(store, first, _score(.95))
    latest = _retest(console, parent, 'arxivmath', 'gpqa_diamond', status='failed')
    _publish(store, latest, _score(.75), _score(0, 'gpqa_diamond', success=False))
    mismatch = _retest(console, parent, 'arxivmath')
    _publish(store, mismatch, _score(.9, num_samples=90), _score(.88, 'gpqa_diamond'))
    rows = _scores(store, _target(store, is_official=False))
    a, b = rows['arxivmath'], rows['gpqa_diamond']
    assert a['score'] == 75 and a['source_task_id'] == latest and a['failed_retest_id'] == mismatch
    assert b['score'] == 60 and b['failed_retest_id'] == latest
    assert a['status'] == b['status'] == '缺少基线'
    orig = assessment_api.retest_source(store, store.task(parent))
    assert orig['data']['scores'][0]['score'] == 80


def test_task_comparison_uses_frozen_tolerance_and_reference_and_degrades_gracefully(console):
    client, store, _ = console
    ref = _run(console, official=True)
    _publish(store, ref, _score(.8))
    parent = _run(console)
    _publish(store, parent, _score(.8))
    tid = _retest(console, parent, 'arxivmath')
    _publish(store, tid, _score(.77))
    _publish(store, _run(console, official=True), _score(.77))
    client.put('/api/eval-tolerances', json={'values':{'arxivmath':4}})
    row = _scores(store, _target(store, is_official=False))['arxivmath']
    assert row['reference'] == 77 and row['status'] == '持平原厂'
    path = f'/api/tasks/{tid}/export'
    for fmt in ('html', 'xlsx'):
        doc = str(_download(client, path, {}, fmt))
        assert '复测对比' in doc and parent in doc and ref in doc and '80%' in doc and '低于原厂' in doc
    (store.directory / 'tasks' / tid / 'retest-source.json').write_text('{}')
    doc = _download(client, path, {}, 'html')
    assert '无法核验原任务快照' in doc and '77.00%' in doc


def test_partial_parent_without_results_keeps_plan(console):
    _, store, _ = console
    parent = _run(console)
    store.execute("UPDATE tasks SET status='failed' WHERE id=?", (parent,))
    _publish(store, parent)
    tid = _retest(console, parent, 'arxivmath')
    _publish(store, tid, _score(.7))
    source = assessment_api.retest_source(store, store.task(parent))
    row, = assessment.retest_result(store, store.task(tid), source)['data']['scores']
    assert row['score'] == 70 and row['status'] == '缺少基线'


def test_unknown_or_partial_sample_coverage_cannot_replace_complete_scores(console):
    _, store, _ = console
    parent = _eval_pair(console)
    tid = _retest(console, parent, 'arxivmath', 'gpqa_diamond')
    _publish(store, tid, _score(.9, skipped_count=None), _score(.95, 'gpqa_diamond', skipped_count=2))
    rows = _scores(store, _target(store, is_official=False))
    assert [r['score'] for r in rows.values()] == [80, 60]
    assert all(r['failed_retest_id'] == tid and 'source_task_id' not in r for r in rows.values())


def test_failed_task_with_stale_complete_results_cannot_confirm_recovery(console):
    client, store, _ = console
    _publish(store, _run(console, official=True), _score(.8))
    parent = _run(console)
    _publish(store, parent, _score(.6))
    for status in ('failed', 'interrupted'):
        tid = _retest(console, parent, 'arxivmath', status=status)
        _publish(store, tid, _score(.8))
        row, = client.get(f'/api/tasks/{tid}').json()['retest_comparison']['rows']
        assert row['change'] == '执行失败'
        merged = _scores(store, _target(store, is_official=False))['arxivmath']
        assert merged['score'] == 60 and merged['failed_retest_id'] == tid


def test_performance_replaces_whole_selected_stage_and_pins_child_report(console):
    client, store, _ = console
    ref = _run(console, 'perf', official=True)
    _stats(store, ref, 1.0, 80)
    parent = _run(console, 'perf')
    _stats(store, parent, 2.0, 65)
    _stage(store, parent, 8, rate=200, bucket='1k')
    tid = _retest(console, parent, '32k:1')
    _stage(store, tid, 1)
    _stats(store, tid, .9, 60)
    _stage(store, tid, 8, rate=300, bucket='1k')
    invalid = _retest(console, parent, '32k:1')
    _stage(store, invalid, 1, success=0)
    _stats(store, _run(console, 'perf', official=True), 1.2, 55)
    target = _target(store, is_official=False)
    assert [b['id'] for b in target['batches']['perf']] == [parent]
    url, params, data = _model(client, target)
    untouched, updated = data['sections']['perf']['data']['stages']
    assert _metric(untouched, 'tps')['value'] == 200 and 'source_task_id' not in untouched
    assert updated['source_task_id'] == tid and updated['failed_retest_id'] == invalid
    assert _metric(updated, 'ttft')['value'] == 900 and _metric(updated, 'tps')['value'] == 60
    assert _metric(updated, 'tps')['reference'] == 55
    sheets = _download(client, url, params, 'xlsx')
    for name in ('性能测试明细', '性能评估'):
        assert tid in str(sheets[name]) and invalid in str(sheets[name])
    _, unmerged, _ = _model(client, target, perf=parent, perf_retests=False)
    for fmt in ('html', 'xlsx'):
        contents = _download(client, url, unmerged, fmt)
        assert tid not in str(contents) and invalid not in str(contents)
        if fmt == 'xlsx':
            for sheet_name in ('性能测试明细', '性能评估'):
                values = {r['指标']: float(r['实测']) for r in _records(contents, sheet_name)
                          if r['场景'] == '32k' and r['统计口径'] == 'P50' and r['指标'] in ('TTFT', '单流 TPS')}
                assert values == {'TTFT': 2000, '单流 TPS': 65}
    task = f'/api/tasks/{tid}/export'
    html = _download(client, task, {}, 'html')
    assert '复测场景' in html and '32K × 并发 1' in html and '1K × 并发 8' not in html
    assert '成功率变化' in html and ref in html
    sheet = _download(client, task, {}, 'xlsx')['复测指标']
    rows = [dict(zip(sheet[0], r)) for r in sheet[1:]]
    metric, = (r for r in rows if r['指标'] == '单流 TPS' and r['统计口径'] == 'P50')
    assert [float(metric[k]) for k in ('当时原厂', '原任务', '本次复测')] == [80, 65, 60]
    assert not any(label in html or label in str(sheet) for label in ('原厂边界', '建议复测', '已恢复'))
    source = json.loads((store.directory / 'tasks' / tid / 'retest-source.json').read_text())
    stage, = assessment.retest_result(store, store.task(tid), source)['data']['stages']
    assert _metric(stage, 'tps')['status'] == '实测'
    assert _metric(stage, 'tps')['delta'] == -25


def test_interface_model_preserves_original_evidence_and_child_export_has_comparison(console):
    client, store, _ = console
    original = direct_report((client, store), {})
    target = _target(store, provider='vendor')
    url, params, data = _model(client, target)
    tid = _retest(console, original['id'], BASIC)
    child = store.task(tid)
    directory = store.directory / 'tasks' / tid
    reference = json.loads((directory / 'reference.json').read_text())
    asyncio.run(execute(child['spec'], child['object']['url'], '', directory / 'artifacts/consistency',
                        reference=reference, transport=transport(mutate=lambda d: d.pop('usage', None))))
    _, _, now = _model(client, _target(store, provider='vendor'))
    assert data == now
    assert '复测对比' not in _download(client, url, params, 'html')
    path = f'/api/tasks/{tid}/export'
    html = _download(client, path, {}, 'html')
    assert '复测对比' in html and '新增异常' in html and '请求体' in html
    book = _download(client, path, {}, 'xlsx')
    assert '新增异常' in str(book['复测对比']) and '接口请求明细' in book
