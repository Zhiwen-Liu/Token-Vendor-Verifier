"""Check the public settings all the way to the native command. No model calls."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from web import engine, environment, eval_options, measurement_eval
from web.tests.test_assessment_exports import _download, _model, _records
from web.tests.test_assessment_logic import _score, _target
from web.tests.test_compare_eval import _publish
from web.tests.test_retest_assessment import _retest
from web.tests.test_versioned_baselines import console


def _create(console, datasets, options):
    client, store, oid = console
    res = client.post('/api/tasks', json=dict(object_id=oid, model='alias', standard_model='glm-5.3-flashx',
                                             independent=True, mode='eval', datasets=datasets,
                                             options=options, judge_api_key='fixture'))
    assert res.status_code == 201, res.text
    return store.task(res.json()['id'])


def _commands(task, tmp_path):
    cmd, env = engine.prepare_run(task, tmp_path / 'workspace', {'api_key': 'fixture'})
    script = """
import json, os, run_eval, measurement_eval
settings = json.loads(os.environ['TVV_EVAL_SETTINGS'])
measurement_eval.configure(run_eval, settings)
args = run_eval.parse_args()
for ds in settings:
    cmd, _ = run_eval.build_eval_command(args, ds, use_cached_tau2=False)
    print(json.dumps([ds, cmd]))
"""
    proc = subprocess.run([sys.executable, '-B', '-c', script, *cmd[2:], '--output_dir', str(tmp_path)],
                          cwd=Path(cmd[1]).parent, env=env, capture_output=True, text=True, check=True)
    return dict(json.loads(line) for line in proc.stdout.splitlines() if line.startswith('["'))


def _get(cmd, name):
    return json.loads(cmd[cmd.index(name) + 1])


def test_frozen_command_matches_selected_ranges_and_zero_values(console, tmp_path):
    datasets = [*eval_options.SUBSET_KEYS, 'hle']
    opts = {'temperature': '0', 'top-p': '0', 'top-k': '20', 'seed': '0', 'max-tokens': '1000',
            'frequency-penalty': '-1.2', 'presence-penalty': '0', 'stream': 'false',
            'thinking': 'enabled', 'reasoning-effort': 'xhigh',
            'mmlu-pro-subset': 'math,computer science', 'longbench-v2-subset': 'long,short',
            'tau2-bench-subset': 'retail', 'include-multi-modal': 'true', 'mvbench-subset': 'all',
            'tvbench-subset': 'all', 'videomme-v2-subset': 'level_1,logic',
            'live-code-bench-subset': 'release_v2', 'live-code-bench-start-date': '2024-01-01',
            'live-code-bench-end-date': '2024-06-01'}
    task = _create(console, datasets, opts)
    spec = task['spec']
    assert spec['options']['mmlu-pro-subset'] == 'computer science,math'
    preflight = environment.runtime_spec(spec)
    assert set(preflight['options']) == set(eval_options.DATASET_KEYS)
    assert environment.fingerprint(spec) != environment.fingerprint(dict(spec, options={}))
    commands = _commands(task, tmp_path)
    for ds in datasets:
        cmd = commands[ds]
        assert '--stream' not in cmd
        cfg = _get(cmd, '--generation-config')
        assert cfg == dict(max_tokens=1000, temperature=0, stream=False, seed=0,
                           frequency_penalty=-1.2, presence_penalty=0, top_k=20, top_p=0,
                           extra_body=dict(thinking=dict(type='enabled'), reasoning_effort='xhigh'))
        args = _get(cmd, '--dataset-args')[ds]
        for key, expected in eval_options.dataset_args(ds, preflight['options']).items():
            assert args[key] == expected
    def params(ds):
        return _get(commands[ds], '--dataset-args')[ds]
    assert len(params('mvbench')['subset_list']) == 20 and len(params('tvbench')['subset_list']) == 10
    assert params('tau2_bench')['extra_params']['user_model'] == 'alias'
    assert params('videomme_v2')['extra_params']['video_source'] == 'archive'
    assert params('hle')['extra_params']['include_multi_modal'] is True
    assert params('live_code_bench')['extra_params'] == dict(start_date='2024-01-01', end_date='2024-06-01')


def test_omit_differs_from_disabled_and_keeps_old_tasks_readable(console, tmp_path):
    opts = dict(temperature='omit', thinking='omit', **{'max-tokens': 'omit', 'reasoning-effort': 'omit'})
    task = _create(console, ['arxivmath', 'math_vision'], opts)
    for cmd in _commands(task, tmp_path).values():
        assert '--stream' in cmd
        assert _get(cmd, '--generation-config') == {'stream': True}
    cmd = ['--generation-config', '{}']
    measurement_eval.apply_generation(cmd, {'thinking': 'disabled'})
    assert _get(cmd, '--generation-config')['extra_body'] == {'thinking': {'type': 'disabled'}}
    task['execution']['datasets'] = {'math_vision': dict(thinking='关闭', max_tokens=8192, temperature=1.0,
                                                        repeats=1, batch=10)}
    task['spec'].update(datasets=['math_vision'], options={})
    cmd = _commands(task, tmp_path)['math_vision']
    assert _get(cmd, '--generation-config') == dict(temperature=1, max_tokens=8192)


def test_retest_and_exports_preserve_only_applicable_overrides(console):
    client, store, _ = console
    opts = {'temperature': '0', 'seed': '0', 'stream': 'false', 'thinking': 'omit',
            'reasoning-effort': 'max', 'mmlu-pro-subset': 'math', 'longbench-v2-subset': 'long'}
    task = _create(console, ['mmlu_pro', 'longbench_v2'], opts)
    tid = task['id']
    (store.directory / 'tasks' / tid / 'artifacts').mkdir(exist_ok=True)
    _publish(store, tid, _score(.74, 'mmlu_pro'), _score(.79, 'longbench_v2'))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))
    config = client.get('/api/tasks/' + tid).json()['measurement']['config']
    assert config['推理强度'] == 'max' and config['思考模式'] == '不传' and config['Seed'] == '0'
    url, params, _ = _model(client, _target(store, is_official=False), eval=tid)
    for path, query, sheet in [(f'/api/tasks/{tid}/export', {}, '效果测试'), (url, params, '效果评估')]:
        html = _download(client, path, query, 'html')
        assert '推理强度' in html and '配置范围' in html
        xlsx = _records(_download(client, path, query, 'xlsx'), sheet)
        assert {r['配置范围'] for r in xlsx} == {'math', 'long'}
        assert all(r['推理强度'] == 'max' and r['流式输出'] == '关闭' for r in xlsx)
    child = store.task(_retest(console, tid, 'mmlu_pro'))
    assert 'longbench-v2-subset' not in child['spec']['options']
    assert child['execution']['datasets'] == {'mmlu_pro': task['execution']['datasets']['mmlu_pro']}


@pytest.mark.parametrize('options', [
    {'stream': 'sometimes'}, {'thinking': 'false'}, {'reasoning-effort': 'auto'},
    {'temperature': 'NaN'}, {'temperature': '2.1'}, {'top-p': '-1'}, {'top-k': '1.1'},
    {'max-tokens': '0'}, {'seed': '1e6'}, {'presence-penalty': 'Infinity'}, {'frequency-penalty': '-3'},
    {'mmlu-pro-subset': 'all'}, {'mvbench-subset': 'action_count,all'}, {'include-multi-modal': 'true'},
    {'live-code-bench-end-date': '2025-02-29'},
    {'live-code-bench-end-date': '2023-01-01', 'live-code-bench-start-date': '2024-01-01'},
])
def test_invalid_options_never_start_a_task(options):
    with pytest.raises(ValueError):
        engine.normalize_spec(dict(object_id='fixture', model='alias', mode='eval', protocol='openai',
                                   datasets=['mvbench', 'mmlu_pro', 'live_code_bench'], options=options))
