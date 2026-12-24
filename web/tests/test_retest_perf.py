"""Use a local fake EvalScope CLI to exercise the actual private retest driver."""
import subprocess
import threading

import pytest

from web import connectivity, engine, environment, progress, retest_perf
from web.tests.test_perf_measurements import _stage
from web.tests.test_versioned_baselines import console, submit


def spec(**opts):
    return engine.normalize_spec(dict(object_id='supplier', mode='perf', model='sample',
                                      protocol='openai', options=opts))


def scene(bucket, p, n):
    return dict(bucket=bucket, parallel=p, number=n)


def test_perf_original_defaults_and_custom_plan():
    assert retest_perf.scenes(dict(spec=spec(bucket='32k'))) == [scene('32k', 10, 500)]
    multi = spec(**{'perf-command': 'bench-all'})
    rows = retest_perf.scenes(dict(spec=multi))
    assert set(r['bucket'] for r in rows) == set(engine.BUCKETS[:-1])
    assert [r for r in rows if r['bucket'] == '200k'] == [
        scene('200k', 1, 20), scene('200k', 8, 60), scene('200k', 16, 80)]
    assert [r for r in rows if r['bucket'] == '512k'] == [
        scene('512k', 1, 20), scene('512k', 8, 60)]
    custom = spec(**{'perf-command': 'bench-all', 'buckets': '512k 1m', 'n-1m': '250',
                     'ladder': '32 4 32 12 220'})
    assert retest_perf.scenes(dict(spec=custom)) == [
        scene('512k', 4, 40), scene('512k', 12, 100), scene('512k', 32, 120), scene('512k', 220, 220),
        *(scene('1m', p, 250) for p in (4, 12, 32, 220))]


def test_perf_saved_plan_counts_override_defaults_and_actual_counts(tmp_path):
    original = spec(bucket='32k', parallel='10', number='500', channel='12')
    task = dict(spec=original, object={'url': 'https://supplier.example/v1'},
                perf_stages=[dict(bucket='32k', parallel=1, planned=24, actual=4, success=3)])
    selected = retest_perf.scenes(task)
    assert selected == [scene('32k', 1, 24)]
    task.update(retest_of='source', retest_scenes=selected)
    cmd, env = engine.prepare_run(task, tmp_path, {'api_key': 'fixture'})
    assert cmd[-4:] == ['bench', '32k', '24', '1']
    assert env['API_KEY'] == 'fixture-12'
    assert original['options']['parallel'] == '10' and original['options']['number'] == '500'


@pytest.mark.parametrize('selected', [
    None, [], [scene('unknown', 1, 5)], [scene('1k', True, 5)], [scene('1k', 1, 0)],
    [scene('1k', 8, 20), scene('1k', 8, 60)], [scene('32k', '1; echo 1', 1)],
])
def test_perf_invalid_selection_never_falls_back_to_full_ladder(selected):
    with pytest.raises(ValueError):
        retest_perf.restrict(spec(**{'perf-command': 'bench-all'}), selected)


def test_perf_retest_guard_when_upstream_changes(tmp_path):
    driver = tmp_path / 'perf/run.sh'
    driver.parent.mkdir()
    driver.write_text('unexpected driver')
    with pytest.raises(ValueError, match='压测脚本'):
        retest_perf.configure_driver(tmp_path, [scene('1k', 1, 10)], {})


def test_legacy_perf_retest_uses_saved_summary_plan_before_defaults(console):
    client, store, _ = console
    tid = submit(console, 'perf')
    path = f'/api/tasks/{tid}/retest'
    plan = client.get(path).json()
    assert [r['scene'] for r in plan['options']] == [scene('32k', 1, 4)]
    body = dict(ids=['32k:1'], revision=plan['revision'])
    created = client.post(path, json=body)
    assert created.status_code == 201, created.text
    assert created.json()['spec']['options'] == {'bucket': '32k', 'parallel': '1', 'number': '4'}


def test_perf_retest_api_only_validates_and_submits_selected_scenes(console, monkeypatch, tmp_path):
    client, store, _ = console
    obj = client.post('/api/objects', json=dict(name='supplier', url='https://supplier.example/v1',
                                               api_key='fixture-key')).json()
    options = {'perf-command': 'bench-all', 'buckets': '1k 32k 200k', 'ladder': '1 8',
               'n-1k': '4', 'n-32k': '4', 'n-200k': '4', 'cooldown': '0', 'channel': '12',
               'warmup': '3', 'tokenizer': 'sample-tokenizer', 'success': '99'}
    original = dict(object_id=obj['id'], model='sample', mode='perf', options=options)
    started = client.post('/api/tasks', json=original)
    assert started.status_code == 201, started.text
    tid = started.json()['id']
    events = []
    for bucket in ('1k', '32k', '200k'):
        for parallel in (1, 8):
            success = 3 if (bucket, parallel) == ('1k', 8) else 4
            _stage(store, tid, parallel, bucket=bucket, success=success)
            events.append(dict(bucket=bucket, parallel=parallel, planned=4, actual=4,
                               success=success, state='completed'))
    store.task_update(tid, perf_stages=events)
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))
    path = f'/api/tasks/{tid}/retest'
    calls = []
    monkeypatch.setattr(connectivity, 'check', lambda *args: calls.append(args) or {'ready': True})
    plan = client.get(path)
    assert plan.status_code == 200, plan.text
    assert 'fixture-key' not in plan.text
    details = plan.json()
    assert not any(r['selected'] for r in details['options'])
    assert next(r for r in details['options'] if r['id'] == '1k:8')['status'].startswith('成功 ')
    assert details['channel'] == '12' and len(details['options']) == 6
    body = dict(revision=details['revision'], ids=['1k:8', '32k:1'])
    for ids in (['1k:8', '1k:8'], ['1k:32']):
        assert client.post(path, json=dict(body, ids=ids)).status_code == 422
    check = client.post(path + '/environment', json=body)
    assert check.status_code == 200, check.text
    assert check.json() == dict(mode='perf', model='sample', datasets=[],
                                options={'perf-command': 'bench-all', 'buckets': '1k 32k',
                                         'tokenizer': 'sample-tokenizer'})
    assert not calls
    # Confirm the launch preflight runs against the exact environment returned above.
    monkeypatch.setattr(client.app.state.environment, 'validated',
                        lambda s: environment.fingerprint(s) == environment.fingerprint(check.json()))
    monkeypatch.setattr(engine, 'missing_perf_data',
                        lambda s: [] if environment.selected_buckets(s) == ['1k', '32k'] else ['200k'])
    created = client.post(path, json=body)
    assert created.status_code == 201, created.text
    child = created.json()
    assert 'fixture-key' not in created.text
    assert child['status'] == 'queued' and not calls
    client.app.state.runner.preflight(store.task(child['id'], private=True), threading.Event())
    assert calls == [('https://supplier.example/v1', 'sample', 'openai', 'fixture-key-12')]
    assert child['retest_of'] == tid and child['retest_ids'] == body['ids']
    assert child['retest_scenes'] == [scene('1k', 8, 4), scene('32k', 1, 4)]
    assert store.task(tid)['spec']['options'] == options
    secret = store.task(child['id'], private=True)['secrets']
    _, env = engine.prepare_run(child, tmp_path / 'for-check', secret)
    assert env['TVV_LADDER_1k'] == '8' and env['TVV_LADDER_32k'] == '1'
    assert env['WARMUP_NUM'] == '3' and env['TOKENIZER'] == 'sample-tokenizer'
    assert env['TVV_COUNT_1k_8'] == env['TVV_COUNT_32k_1'] == '4'
    assert not any(k.startswith(('TVV_COUNT_200k', 'N_200k', 'TVV_LADDER_200k')) for k in env)
    _stage(store, child['id'], 8, bucket='1k')
    _stage(store, child['id'], 1, bucket='32k')
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (child['id'],))
    child_path = '/api/tasks/' + child['id']
    result = client.get(child_path).json()
    assert [r['id'] for r in result['retest_comparison']['rows']] == body['ids']
    assert client.get(child_path + '/retest').status_code == 422
    assert client.post(child_path + '/replay', json=original).status_code == 422


def test_sparse_retest_runs_only_selected_pairs_and_keeps_early_stop(tmp_path):
    original = spec(**{'perf-command': 'bench-all', 'buckets': '1k 32k 200k 512k',
                       'n-512k': '82', 'channel': '12', 'provider-name': 'sample',
                       'cooldown': '0', 'success': '98', 'warmup': '2'})
    selected = [scene('1k', 1, 3), scene('1k', 8, 18), scene('1k', 32, 89),
                scene('32k', 32, 50), scene('200k', 8, 60)]
    child = retest_perf.restrict(original, selected)
    assert environment.selected_buckets(child) == ['1k', '32k', '200k']
    assert 'n-512k' not in child['options'] and 'n-512k' in original['options']
    task = dict(spec=child, object={'url': 'https://supplier.example/v1'},
                retest_scenes=selected, retest_of='source')
    assert retest_perf.scenes(task) == selected
    cmd, env = engine.prepare_run(task, tmp_path / 'work', {'api_key': 'fixture'})
    assert env['PROVIDER'] == 'sample' and env['API_KEY'] == 'fixture-12'
    assert env['SUCCESS_RATE_MIN'] == '98' and env['BUCKET_COOLDOWN'] == '0'

    def stub(name, script):
        path = tmp_path / name
        path.write_text('#!/bin/bash\n' + script)
        path.chmod(0o700)

    for b in environment.selected_buckets(child):
        (tmp_path / f'perf_zh_{b}.jsonl').write_text('[]\n')
    env.update(PATH=f'{tmp_path}:/usr/bin:/bin', DATASET_DIR=str(tmp_path))
    stub('sleep', '/bin/sleep 0.02')
    stub('python3', """
case "$1" in
  */setup_tokenizer.py) echo fixture ;;
  -c) if [[ "$3" == */parallel_8_number_18/* ]]; then echo 50; else echo 100; fi ;;
  -m) exit 1 ;;
  scripts/gen_*)
    while [[ $# -gt 0 ]]; do
      if [[ "$1" == --out ]]; then touch "$2"; break; fi
      shift
    done ;;
esac
""")
    stub('evalscope', """
if [[ "$1" == --version ]]; then exit 0; fi
while [[ $# -gt 0 ]]; do
  case "$1" in
    --parallel) p="$2" ;;
    --number) n="$2" ;;
    --warmup-num) warmup="$2" ;;
    --dataset-path) ds="$2" ;;
    --outputs-dir) out="$2" ;;
  esac
  shift
done
echo "$(basename "$ds") $p $n $warmup" >> "$DATASET_DIR/calls"
folder="$out/provider/parallel_${p}_number_${n}"
mkdir -p "$folder"
ok="$n"
if [[ "$n" == 18 ]]; then ok=9; fi
printf '{"Total Requests": %s, "Success Requests": %s}' "$n" "$ok" > "$folder/benchmark_summary.json"
""")
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / 'calls').read_text().splitlines() == [
        'perf_zh_1k.jsonl 1 3 2', 'perf_zh_1k.jsonl 8 18 2',
        'perf_zh_32k.jsonl 32 50 2', 'perf_zh_200k.jsonl 8 60 2']
    results = tmp_path / 'work/perf/results'
    assert len(list(results.glob('_group_*/stages.jsonl'))) == 1
    assert len(list(results.glob('_group_*/*.html'))) == 1
    assert len(list(results.glob('_group_*/*.xlsx'))) == 1
    stages = progress.perf_stages(results)
    assert retest_perf.scenes(dict(spec=child, perf_stages=stages)) == selected
    assert stages[2]['state'] == 'early_stopped'
    assert progress.perf_outcome(stages, result.returncode)[0] == 'early_stopped'
    # A subsequent ordinary task must keep the shared driver and original ladder.
    normal = tmp_path / 'normal'
    _, normal_env = engine.prepare_run(dict(spec=original, object=task['object']), normal, {'api_key': 'fixture'})
    assert (normal / 'perf/run.sh').read_bytes() == (engine.ROOT / 'tvv/perf/run.sh').read_bytes()
    assert 'CONCURRENCY_LADDER' not in normal_env
