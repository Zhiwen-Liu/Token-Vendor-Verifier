"""Performance comparison reads only the selected tests' published stage data."""
import json
import shutil

import pytest

from web import assessment, compare_perf
from tvv.perf.scripts.gen_perf_dashboard import compute_stats
from web.tests.test_perf_measurements import _import, _stage
from web.tests.test_perf_recovery import artifacts, SAVED
from web.tests.test_versioned_baselines import console, submit


def _catalog(store):
    return compare_perf.catalog(store, store.all_tasks())


def _load(store):
    item, = _catalog(store)
    stage, = compare_perf.load(store, item)['stages']
    return stage


def test_distributions_units_and_stage_metrics_are_separate(console):
    _, store, _ = console
    tid = submit(console, 'perf')
    stage = _stage(store, tid, 1, success=3)
    (stage / 'benchmark_summary.json').write_text(json.dumps({
        'Total Requests': 4, 'Success Requests': 3, 'Concurrency': 1,
        'Output Throughput (tok/s)': 80, 'Total Throughput (tok/s)': 345, 'Input Throughput (tok/s)': 123,
        'Req Throughput (req/s)': 0.155, 'TPOT (ms)': 999, 'ITL (ms)': 888,
        'TTFT (ms)': 777, 'Avg Latency (s)': 6, 'secret': 'ignored-payload'}))
    (stage / 'benchmark_stream_stats.json').write_text(json.dumps(dict(
        total=4, success=3, rate_p50=100, rate_p95=125, rate_p99=140, ttft_p95=1.2345,
        latency_p95=7, itl_p95=.008, output_tps=50, input_tps=12, tpot_mean=5, tpot_p95=.02, tpot_p99=.03)))
    (stage / 'benchmark_percentile.json').write_text(json.dumps([
        {'Percentiles': '95%', 'TTFT (ms)': 1654, 'TPOT (ms)': 12.3,
         'ITL (ms)': 9, 'Latency (s)': 8, 'Output (tok/s)': 22, 'Decode (tok/s)': 23},
        {'Percentiles': '90%', 'TTFT (ms)': 1200, 'TPOT (ms)': 11.5,
         'ITL (ms)': 6, 'Latency (s)': 4, 'Output (tok/s)': 66, 'Decode (tok/s)': 67},
        {'Percentiles': 'max', 'TPOT (ms)': 15.8},
    ]))
    row = _load(store)
    assert (row['bucket'], row['parallel']) == ('32k', 1)
    assert row['ttft'] == dict(平均值=.777, P50=None, P90=None, P95=1.2345, P99=None)
    assert row['tps'] == dict(平均值=None, P50=100, P90=None, P95=125, P99=140)
    assert row['tpot'] == dict(平均值=999, P50=None, P90=11.5, P95=12.3, P99=None)
    assert row['itl'] == dict(平均值=888, P50=None, P90=None, P95=8, P99=None)
    assert row['latency'] == dict(平均值=6, P50=None, P90=None, P95=7, P99=None)
    assert [row[m] for m in ('input', 'output', 'total', 'requests', 'success')] == [265, 80, 345, .155, 75]
    assert 'ignored-payload' not in json.dumps(row, allow_nan=False)


def test_evalscope_percentiles_can_only_supply_tpot_without_tvv_stats(console):
    _, store, _ = console
    stage = _stage(store, submit(console, 'perf'), 1)
    (stage / 'benchmark_stream_stats.json').unlink()
    (stage / 'benchmark_percentile.json').write_text(json.dumps([
        {'Percentiles': '50%', 'TTFT (ms)': 1500, 'ITL (ms)': 4, 'Latency (s)': 1.75,
         'TPOT (ms)': 5, 'Output (tok/s)': 90, 'Decode (tok/s)': 105, 'Rate (t/s)': 98}]))
    row = _load(store)
    assert row['tpot']['P50'] == 5
    assert row['tpot']['平均值'] is None
    assert row['itl']['平均值'] == 12
    assert all(row[m]['P50'] is None for m in ('ttft', 'itl', 'latency', 'tps'))
    assert row['output'] is None


def test_native_stream_interpolation_differs_from_evalscope_order_statistic(console):
    _, store, _ = console
    stage = _stage(store, submit(console, 'perf'), 1)
    stats = compute_stats([
        dict(success=1, first_chunk_latency=x, latency=x + 1, completion_tokens=10 * x,
             inter_token_latencies=[x / 1000], time_per_output_token=.01 * x)
        for x in (1, 2, 3, 4)])
    (stage / 'benchmark_stream_stats.json').write_text(json.dumps(stats))
    (stage / 'benchmark_percentile.json').write_text(json.dumps([
        {'Percentiles': '50%', 'TTFT (ms)': 3000, 'ITL (ms)': 3, 'Latency (s)': 4, 'TPOT (ms)': 30}]))
    row = _load(store)
    assert [row[m]['P50'] for m in ('ttft', 'itl', 'latency', 'tps', 'tpot')] == [2.5, 2.5, 3.5, 25, 30]
    assert row['tpot']['P95'] is None


def test_mean_uses_native_stream_averages_without_substituting_medians_or_throughput(console):
    _, store, _ = console
    stage = _stage(store, submit(console, 'perf'), 1)
    summary = {'Total Requests':4, 'Success Requests':3, 'Concurrency':1, 'Output Throughput (tok/s)':99}
    (stage / 'benchmark_summary.json').write_text(json.dumps(summary))
    stats = compute_stats([
        dict(success=1, first_chunk_latency=x, latency=x+1, completion_tokens=x*10,
             inter_token_latencies=[x/1000], time_per_output_token=x/100)
        for x in (1, 2, 9)] + [dict(success=0, latency=100, completion_tokens=500)])
    path = stage / 'benchmark_stream_stats.json'
    path.write_text(json.dumps(stats))
    row = _load(store)
    keys = ('ttft', 'tpot', 'itl', 'latency', 'tps')
    assert [row[m]['平均值'] for m in keys] == pytest.approx([4, 40, 4, 5, 40])
    assert row['ttft']['P50'] == 2 and row['tps']['P50'] == 20 and row['output'] == 99
    for mismatch in ({'success':4}, {'total':5}):
        path.write_text(json.dumps({**stats, **mismatch}))
        row = _load(store)
        assert all(row[m]['平均值'] is None for m in keys)


def test_invalid_means_are_not_inferred_from_stage_or_percentile_fields(console):
    _, store, _ = console
    stage = _stage(store, submit(console, 'perf'), 1)
    (stage / 'benchmark_summary.json').write_text(json.dumps({
        'Total Requests':4,'Success Requests':4,'Concurrency':1,'TTFT (ms)':-1, 'TPOT (ms)':False,
        'ITL (ms)':float('inf'), 'Avg Latency (s)':float('nan'), 'Output Throughput (tok/s)':100}))
    (stage / 'benchmark_stream_stats.json').write_text(json.dumps(
        dict(total=4, success=4, rate_mean=-1, rate_p50=95, ttft_p95=1.5, itl_mean=True, tpot_mean='nan')))
    row = _load(store)
    assert all(row[m]['平均值'] is None for m in ('ttft', 'tpot', 'itl', 'latency', 'tps'))
    assert row['tps']['P50'] == 95 and row['ttft']['P95'] == 1.5 and row['output'] == 100


def test_single_task_averages_require_success_and_validate_raw_stream_stats():
    summary = {'Total Requests':4, 'Success Requests':3, 'TTFT (ms)':1250}
    stats = dict(total=4, success=3, failed=1, rate_mean=75, latency_mean=3.1)
    assert compare_perf.averages(summary, stats) == dict(
        ttft=1.25, tpot=None, itl=None, latency=3.1, tps=75)
    for altered in (None, [], {}, dict(stats, success=4), dict(stats, total=3), dict(stats, failed=0)):
        values = compare_perf.averages(summary, altered)
        assert values['ttft'] == 1.25 and values['latency'] is values['tps'] is None
    for success in (None, 0, False, 6):
        values = compare_perf.averages({**summary, 'Success Requests':success}, stats)
        assert all(v is None for v in values.values())


@pytest.mark.parametrize('success,expected', [(3, [None, None, None]), (4, [12, 50, 62])])
def test_stream_throughput_requires_identical_wall_clock(console, success, expected):
    _, store, _ = console
    stage = _stage(store, submit(console, 'perf'), 1, success=success)
    (stage / 'benchmark_stream_stats.json').write_text(json.dumps(
        dict(total=4, success=success, input_tps=12, output_tps=50, rate_p95=100)))
    row = _load(store)
    assert [row[m] for m in ('input', 'output', 'total')] == expected
    assert row['tps']['P95'] == 100


def test_invalid_optional_files_do_not_make_up_percentiles(console, tmp_path):
    _, store, _ = console
    tid = submit(console, 'perf')
    stage = _stage(store, tid, 1)
    stats, pcts = stage / 'benchmark_stream_stats.json', stage / 'benchmark_percentile.json'
    stats.write_text(json.dumps(dict(total=99, rate_p95=111)))
    pcts.write_text(json.dumps([
        {'Percentiles': '95%', 'TPOT (ms)': float('nan'), 'Latency (s)': float('inf')},
        {'Percentiles': '90%', 'TPOT (ms)': 11},
        {'Percentiles': '90%', 'TPOT (ms)': 12},
        {'Percentiles': '50%', 'TPOT (ms)': -1, 'TTFT (ms)': True}]))
    row = _load(store)
    assert all(v is None for m in ('tps', 'latency', 'ttft', 'tpot') for v in row[m].values())
    stats.write_text('not-json')
    pcts.unlink()
    foreign = tmp_path / 'outside.json'
    foreign.write_text('[{"Percentiles":"95%","TPOT (ms)":123.0}]')
    pcts.symlink_to(foreign)
    assert _load(store)['tpot']['P95'] is None


@pytest.mark.parametrize('status', ['partial', 'early_stopped'])
def test_partial_tasks_only_offer_completed_successful_scenarios(console, status):
    _, store, _ = console
    tid = submit(console, 'perf')
    _stage(store, tid, 1, bucket='1k', rate=68)
    _stage(store, tid, 8)
    _stage(store, tid, 32, success=0)
    store.execute('UPDATE tasks SET status=? WHERE id=?', (status, tid))
    store.task_update(tid, perf_stages=[
        dict(bucket='32k', parallel=1, state='completed', success=4),
        dict(bucket='1k', parallel=1, state='completed', success=4),
        dict(bucket='32k', parallel=8, state='failed', success=1),
        dict(bucket='32k', parallel=32, state='completed', success=0)])
    batch, = _catalog(store)
    assert batch['summary'] == '2 个场景'
    stages = compare_perf.load(store, batch)['stages']
    assert {(r['bucket'], r['parallel'], r['tps']['P50']) for r in stages} == {
        ('1k', 1, 68), ('32k', 1, 90)}
    store.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
    assert _catalog(store) == []


def test_independent_live_measurements_use_work_only_while_running(console, monkeypatch):
    client, store, _ = console
    tid = submit(console, 'perf')
    root = store.directory / 'tasks' / tid
    live = root / 'work/perf/results/perf-32k-20261217-1200/model/parallel_1_number_4'
    live.mkdir(parents=True)
    (live / 'benchmark_summary.json').write_text(json.dumps({
        'Total Requests': 4, 'Success Requests': 4, 'Concurrency': 1, 'debug': 'ignored-payload'}))
    store.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
    (live / 'benchmark_data.db').touch()
    monkeypatch.setattr('tvv.perf.scripts.gen_perf_dashboard.load_rows', lambda _: [
        dict(success=1, first_chunk_latency=x, latency=x + 1, completion_tokens=10 * x,
             inter_token_latencies=[x / 1000], time_per_output_token=.01 * x)
        for x in (1, 2, 3, 4)])
    url = '/api/tasks/' + tid
    row, = client.get(url).json()['measurement']['stages']
    assert (row['planned'], row['sent'], row['success_count']) == (4, 4, 4)
    assert row['ttft']['平均值'] == row['ttft']['P50'] == 2.5
    assert row['ttft']['P95'] == 3.85 and row['tps']['平均值'] == row['tps']['P50'] == 25
    assert row['tps']['P5'] == 11.5
    assert 'ignored-payload' not in json.dumps(row)
    # A cached item from another scene or a previous request count is not evidence.
    task = store.task(tid)
    cached, = client.get(url).json()['perf_results']
    for patch in ({'Concurrency': 8}, {'bucket': '1k'}, {'Success Requests': 3}, {'Total Requests': 5}):
        task['perf_results'] = [{**cached, **patch}]
        row, = compare_perf.single(root, task)['stages']
        assert row['tps']['平均值'] is row['ttft']['P95'] is None
        assert 'P5' not in row['tps']
    (live / 'benchmark_stream_stats.json').write_text(json.dumps(dict(total=4, success=4, rate_p50=52)))
    row, = client.get(url).json()['measurement']['stages']
    assert row['tps']['P50'] == 52 and row['ttft']['P95'] is None
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))
    row, = client.get(url).json()['measurement']['stages']
    assert row['tps']['P50'] == 90  # published artifacts, never stale work
    assert row['tps']['P5'] == _load(store)['tps']['P5'] == 65


@pytest.mark.parametrize('link', ['work', 'work/perf', 'work/perf/results'])
def test_live_stage_root_rejects_links(console, tmp_path, link):
    client, store, _ = console
    tid = submit(console, 'perf')
    root = store.directory / 'tasks' / tid
    path = root / link
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(tmp_path / 'outside')
    external = root / 'work/perf/results/perf-32k-20261217-1200/model/parallel_1_number_4'
    (tmp_path / 'outside').mkdir()
    external.mkdir(parents=True)
    (external / 'benchmark_summary.json').write_text(json.dumps({
        'Total Requests': 4, 'Success Requests': 4, 'Concurrency': 1, 'TTFT (ms)': 7351}))
    store.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
    assert compare_perf.result_root(root, store.task(tid)) is None
    detail = client.get('/api/tasks/' + tid).json()
    assert detail['perf_results'] == []
    assert all(s['sent'] is None and s['ttft']['平均值'] is None for s in detail['measurement']['stages'])


def test_event_path_and_frozen_counts_match_across_reports_and_saved_measurements(console):
    client, store, _ = console
    tid = submit(console, 'perf')
    plan = [dict(bucket='32k', parallel=1, number=500), dict(bucket='64k', parallel=8, number=60)]
    store.task_update(tid, execution=dict(stages=plan))
    assert _load(store)['planned'] == 4  # stage path wins over old saved options
    raw, missing = assessment.raw(store, store.task(tid))['data']['stages']
    assert (raw['planned'], raw['total'], raw['success_count']) == (4, 4, 4)
    assert (missing['bucket'], missing['parallel'], missing['state']) == ('64k', 8, 'not_run')
    assert (missing['planned'], missing['total'], missing['success_count']) == (60, None, None)
    assert all(m['value'] is None for m in missing['metrics'])
    stage = _stage(store, tid, 1, success=3)
    stage = stage.rename(stage.with_name('legacy_stage'))
    assert _load(store)['planned'] == 500
    event = dict(bucket='32k', parallel=1, planned=4, actual=4, success=3, state='completed')
    store.task_update(tid, perf_stages=[event])
    _import(client, tid)
    for published in (True, False):
        if not published:
            (stage / 'benchmark_summary.json').unlink()
        row = _load(store)
        assert (row['planned'], row['sent'], row['success_count'], row['success']) == (4, 4, 3, 75)
    assert client.delete('/api/tasks/' + tid).status_code == 200
    row = _load(store)
    assert row['planned'] is row['sent'] is row['success_count'] is row['success'] is None
    assert row['tps']['P50'] == 100  # archived percentiles are still usable
    assert row['tps']['P5'] == 50


def test_zero_success_retains_counts_but_no_placeholder_metrics(console):
    client, store, _ = console
    tid = submit(console, 'perf')
    stage = _stage(store, tid, 1, success=0)
    (stage / 'benchmark_summary.json').write_text(json.dumps({
        'Concurrency': 1, 'Total Requests': 4, 'Success Requests': 0, 'TTFT (ms)': 0,
        'Output Throughput (tok/s)': 0, 'Total Throughput (tok/s)': 0, 'Req Throughput (req/s)': 0}))
    (stage / 'benchmark_percentile.json').write_text('[{"Percentiles":"95%","TPOT (ms)":0}]')
    raw, = assessment.raw(store, store.task(tid))['data']['stages']
    assert not raw['eligible']
    assert [(m['id'], m['value']) for m in raw['metrics'] if m['value'] is not None] == [('success', 0)]
    row, = client.get('/api/tasks/' + tid).json()['measurement']['stages']
    assert row['success'] == row['success_count'] == 0 and row['sent'] == 4
    assert all(row[k] is None for k in ('input', 'output', 'total', 'requests'))
    assert row['ttft']['平均值'] is row['tpot']['P95'] is row['tps']['P50'] is None


def test_retest_keeps_selected_scenes_and_rejects_conflicting_counts(console):
    _, store, _ = console
    tid = submit(console, 'perf')
    _stage(store, tid, 8)  # not part of this retest
    store.task_update(tid, retest_of='parent', retest_ids=['32k:1'])
    assert _load(store)['parallel'] == 1
    event = dict(bucket='32k', parallel=1, planned=4, state='completed')
    store.task_update(tid, perf_stages=[event])
    assert _load(store)['success_count'] == 4  # legacy event without final counts
    store.task_update(tid, perf_stages=[dict(event, planned=60, actual=6, success=2)])
    raw, = assessment.raw(store, store.task(tid))['data']['stages']
    assert (raw['planned'], raw['total'], raw['success_count']) == (60, 6, 2)
    assert raw['state'] == 'incomplete' and not raw['eligible']


def test_ambiguous_and_empty_tasks_cannot_be_selected(console):
    _, store, _ = console
    tid = submit(console, 'perf')
    stage = _stage(store, tid, 1)
    alternate = stage.with_name('parallel_1_number_6')
    alternate.mkdir()
    (alternate / 'benchmark_summary.json').write_text((stage / 'benchmark_summary.json').read_text())
    item, = _catalog(store)
    assert '多份' in item['disabled']
    with pytest.raises(ValueError, match='多份'):
        compare_perf.load(store, item)
    (stage / 'benchmark_summary.json').write_text('[]')
    (alternate / 'benchmark_summary.json').write_text(json.dumps({
        'Concurrency': 1, 'Total Requests': 4, 'Success Requests': 0}))
    item, = _catalog(store)
    assert item['disabled']


def test_baselines_deduplicate_source_and_never_pool_different_runs(console):
    client, store, _ = console
    tid = submit(console, 'perf', model='endpoint-alias')
    _stage(store, tid, 8, rate=105)
    _import(client, tid, standard_model='GLM_5.4', kind='official_test')
    batch, = _catalog(store)
    assert batch['id'] == batch['task_id'] == tid
    assert batch['kind'] == 'official_test' and batch['model'] == 'glm-5.4'
    assert len(compare_perf.load(store, batch)['stages']) == 2
    # Importing a newer measurement for just concurrency 1 leaves the old
    # measurement for concurrency 8 in the same series, but not in the same test.
    newer = submit(console, 'perf', model='endpoint-alias')
    _stage(store, newer, 1, rate=115)
    _import(client, newer, standard_model='glm-5.4', kind='official_test')
    assert client.delete('/api/tasks/' + tid).status_code == 200
    assert client.delete('/api/tasks/' + newer).status_code == 200
    snapshots = store.rows('SELECT * FROM baseline_snapshots')
    batches = _catalog(store)
    assert len({b['id'] for b in batches}) == 2
    assert all(b['id'].startswith('baseline:') and not b['task_id'] for b in batches)
    stages = [compare_perf.load(store, b)['stages'] for b in batches]
    assert all(len(s) == 1 for s in stages)
    assert {(s[0]['parallel'], s[0]['tps']['P50']) for s in stages} == {(1, 115), (8, 105)}
    assert all(s[0]['tpot']['P95'] is None and s[0]['tps']['P95'] is None for s in stages)
    assert snapshots == store.rows('SELECT * FROM baseline_snapshots')


def test_revision_detects_percentile_edits_and_source_files_disappearing(console):
    client, store, _ = console
    tid = submit(console, 'perf')
    stage = _stage(store, tid, 1)
    _import(client, tid)
    first, = _catalog(store)
    (stage / 'benchmark_percentile.json').write_text('[{"Percentiles":"95%","TPOT (ms)":4.5}]')
    with pytest.raises(ValueError, match='已变化'):
        compare_perf.load(store, first)
    changed, = _catalog(store)
    assert first['_revision'] != changed['_revision']
    assert compare_perf.load(store, changed)['stages'][0]['tpot']['P95'] == 4.5
    (stage / 'benchmark_summary.json').unlink()
    archived, = _catalog(store)
    assert archived['_revision'] != changed['_revision']
    assert archived['task_id'] == tid and '已存基线' in archived['summary']
    row, = compare_perf.load(store, archived)['stages']
    assert row['tps']['P50'] == 100 and row['tpot']['P95'] is None
    assert row['itl']['平均值'] == 12 and row['tps']['平均值'] is None
    _stage(store, tid, 8)
    assert _load(store)['parallel'] == 8  # no supplement from saved concurrency 1


def test_unknown_provider_and_model_alias_use_the_task_metadata(console):
    _, store, _ = console
    tid = submit(console, 'perf', model='alias')
    spec = store.task(tid)['spec']
    spec['options'].update({'provider-name': 'unknown', 'admission-model': 'GLM_5.4', 'channel': '08'})
    store.task_update(tid, spec=spec)
    row, = _catalog(store)
    assert (row['model'], row['provider'], row['channel']) == ('glm-5.4', 'vendor', '08')


def test_legacy_percentile_requires_confirmed_measurement_and_original_evidence(console, artifacts):
    client, store, _ = console
    tid = submit(console, 'perf')
    root = store.directory / 'tasks' / tid / 'artifacts' / 'perf'
    shutil.rmtree(root)
    run = artifacts[1].parent
    shutil.copytree(run, root / run.name)
    for metric, value in SAVED.items():
        store.execute("INSERT INTO perf_baselines VALUES('legacy','1k · 并发 8',?,?,?,'old')",
                      (metric, value, 'task:' + tid))
    assert _load(store)['tps']['P50'] is None
    measurement, = client.get('/api/perf-baselines').json()['measurements']
    url = '/api/perf-baselines/recover'
    token = client.post(url, json={'id': measurement['id']}).json()['token']
    response = client.post(url, json=dict(id=measurement['id'], token=token,
                                          standard_model='glm-5.4', kind='official_test'))
    assert response.status_code == 200, response.text
    stage = _load(store)
    assert stage['tps']['P50'] == 102.24 and stage['ttft']['P95'] == 2.3454
    assert stage['tps']['P95'] is None
    (root / run.name / artifacts[2].name).write_text('invalid')
    assert _load(store)['tps']['P50'] is None


def test_authenticated_comparison_is_read_only_pinned_and_stage_local(console):
    client, store, _ = console
    one, two = submit(console, 'perf'), submit(console, 'perf')
    first = _stage(store, one, 1, rate=115)
    _stage(store, two, 8, rate=130)
    summary = first / 'benchmark_summary.json'
    summary.write_text(json.dumps({**json.loads(summary.read_text()), 'debug': 'private debug data'}))
    _import(client, one, kind='official_test')
    api = '/api/comparisons/perf'
    before = store.all_tasks(), store.rows('SELECT * FROM perf_baselines')
    catalog = client.get(api)
    assert catalog.status_code == 200, catalog.text
    items = catalog.json()['items']
    assert len(items) == 2
    revisions = {item['id']: item['revision'] for item in items}
    selection = dict(ids=[two, one], revisions=revisions)
    response = client.post(api, json=selection)
    assert response.status_code == 200, response.text
    rows = response.json()['rows']
    assert [r['id'] for r in rows] == [two, one]
    assert rows[1]['kind'] == 'official_test'
    assert {s['parallel']: s['tps']['P50'] for s in rows[0]['data']['stages']} == {1: 90, 8: 130}
    assert [(s['parallel'], s['tps']['P50']) for s in rows[1]['data']['stages']] == [(1, 115)]
    assert all(key not in response.text + catalog.text for key in (
        'private debug data', str(store.directory), 'benchmark_summary', 'fixture.example', '_stages', 'baseline_ref'))
    assert (store.all_tasks(), store.rows('SELECT * FROM perf_baselines')) == before
    (first / 'benchmark_percentile.json').write_text('[{"Percentiles":"95%","TPOT (ms)":12.5}]')
    assert client.post(api, json=selection).status_code == 409
    newest = submit(console, 'perf', model='another-model')
    catalog = client.get(api).json()['items']
    revisions = {i['id']: i['revision'] for i in catalog}
    assert client.post(api, json=dict(ids=[one, newest], revisions=revisions)).status_code == 422
