"""Exercise independent submissions, native command construction and historical units offline."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from web import assessment, baselines, compare_eval, engine, environment
from web.tests.test_compare_eval import _publish
from web.tests.test_versioned_baselines import console, submit


@pytest.mark.parametrize('mode', ['eval', 'perf'])
def test_omitted_reference_is_independent_and_read_only(console, monkeypatch, mode):
    client, store, _ = console
    monkeypatch.setattr(baselines, 'select', lambda *a: pytest.fail('unexpected reference selection'))
    tid = submit(console, mode=mode)
    folder = store.directory / 'tasks' / tid
    task = store.task(tid)
    assert task['independent'] and task['execution'] and 'baseline_ref' not in task
    assert not (folder / 'baseline.json').exists()
    before = store.db.total_changes
    detail = client.get('/api/tasks/' + tid).json()
    assert 'baseline_label' not in detail and 'perf_reference' not in detail
    assert detail['measurement']['config']
    if mode == 'perf':
        assert 'admission' not in detail['perf_results'][0]
    report = client.get(f'/api/tasks/{tid}/report')
    assert report.status_code == 200
    assert '准入判定' not in report.text and '建议复测' not in report.text
    assert store.db.total_changes == before


def test_cider_import_preserves_raw_unit_and_historical_ambiguity(console):
    client, store, _ = console
    tid = submit(console)
    _publish(store, tid, dict(dataset='msr_vtt', score=.6501, success=True),
             dict(dataset='arxivmath', score=.75, success=True))
    response = client.post('/api/baselines/import', json=dict(kind='official_test', task_id=tid, model='original'))
    assert response.status_code == 200 and response.json()['imported'] == 2, response.text
    rows = store.rows("SELECT * FROM baselines WHERE model='original' ORDER BY dataset")
    assert [(r['dataset'], r['score']) for r in rows] == [('arxivmath', 75), ('msr_vtt', .6501)]
    assert assessment._imports(store)[0][tid] == ('official_test', '')
    batch, = [i for i in compare_eval.catalog(store, []) if i['kind'] != 'upstream']
    assert batch['_data']['source'] == tid
    percent, raw = batch['_data']['scores']
    assert percent['unit'] == '%' and raw['unit'] == '原始分' and raw['score'] == .6501
    legacy = dict(rows[1], source='vendor_test:older', score=65)
    retained, = compare_eval._stored('older', [legacy])['_data']['scores']
    assert retained['unit'] == '存档分' and retained['score'] == 65


def test_standard_model_determines_tokenizer_and_temperature_not_request_id(console, tmp_path):
    client, store, obj = console
    payload = dict(object_id=obj, mode='perf', independent=True, model='alias-for-ep',
                   standard_model='Kimi-K2', options={'perf-command': 'bench-all', 'buckets': '32k 512k',
                                                       'ladder': '8', 'warmup': '20'})
    response = client.post('/api/tasks', json=payload)
    assert response.status_code == 201, response.text
    task = store.task(response.json()['id'])
    spec, frozen = task['spec'], task['execution']
    assert environment.runtime_spec(spec)['model'].casefold() == 'kimi-k2'
    assert [s['number'] for s in frozen['stages']] == [60, 60]
    cmd, env = engine.prepare_run(task, tmp_path / 'work', {})
    assert cmd[-1] == 'bench-all' and env['MODEL_NAME'] == payload['model']
    assert float(env['TEMPERATURE']) == 1 and env['TOKENIZER'] == 'moonshotai/Kimi-K2-Thinking'
    assert env['DATASET_TOKENIZER'] == 'zai-org/GLM-4.6'
    assert [v['warmup'] for v in frozen['buckets'].values()] == [20, 4]
    assert env['TVV_COUNT_512k_8'] == '60'
    assert set(environment.tokenizers(spec)) == {env['TOKENIZER'], env['DATASET_TOKENIZER']}


def test_manual_tokenizer_is_required_only_when_not_known(console):
    client, store, obj = console
    payload = dict(object_id=obj, mode='perf', independent=True, model='alias', standard_model='new-family',
                   options={'bucket': '32k'})
    res = client.post('/api/tasks', json=payload)
    assert res.status_code in (400, 422) and 'Tokenizer' in res.text
    assert not store.all_tasks()
    for options, expected in [({'bucket': '32k', 'tokenizer': 'test/tokenizer'}, 'test/tokenizer'),
                              ({'bucket': '1m'}, 'zai-org/GLM-4.6')]:
        res = client.post('/api/tasks', json=dict(payload, options=options))
        assert res.status_code == 201, res.text
        assert store.task(res.json()['id'])['execution']['buckets'][options['bucket']]['tokenizer'] == expected


def test_frozen_eval_options_reach_native_commands_for_text_and_video(console, tmp_path):
    client, store, obj = console
    payload = dict(object_id=obj, mode='eval', independent=True, model='alias', standard_model='Kimi-K2',
                   datasets=['aime25', 'msr_vtt'], options={'provider-name': 'minimax'})
    response = client.post('/api/tasks', json=payload)
    assert response.status_code == 201, response.text
    tid = response.json()['id']
    task = store.task(tid)
    folder = store.directory / 'tasks' / tid / 'artifacts'
    folder.mkdir()
    _publish(store, tid, dict(dataset='aime25', success=True, num_samples=20, score=.70))
    store.execute("UPDATE tasks SET status='interrupted' WHERE id=?", (tid,))
    measured = client.get('/api/tasks/' + tid).json()['measurement']
    a, b = measured['scores']
    assert a['score'] == 70 and b['score'] is None and b['samples'] is None
    assert '未留存' in b['problem'] and b['max_tokens'] == 8192
    assert all(s in measured['config']['输出上限'] for s in ('98304', '8192'))
    cmd, env = engine.prepare_run(task, tmp_path / 'work', {'api_key': 'fixture'})
    # Run only the command builder. Simulate different defaults after the task
    # was submitted and verify the arguments the EvalScope subprocess would see.
    probe = """
import json, os, run_eval, measurement_eval
run_eval.SUPPORTED_DATASETS['aime25'].update(default_repeats=99, default_eval_batch_size=99)
settings = json.loads(os.environ['TVV_EVAL_SETTINGS'])
measurement_eval.configure(run_eval, settings)
args = run_eval.parse_args()
for ds in settings:
    cmd, _ = run_eval.build_eval_command(args, ds)
    print(json.dumps(cmd))
"""
    proc = subprocess.run([sys.executable, '-c', probe, *cmd[2:], '--output_dir', str(tmp_path / 'out')],
                          cwd=Path(cmd[1]).parent, env=env, capture_output=True, text=True, check=True)
    text, video = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith('["')]
    assert text[text.index('--model') + 1] == video[video.index('--model') + 1] == 'alias'
    assert text[text.index('--repeats') + 1] == '16' and text[text.index('--eval-batch-size') + 1] == '30'
    config = json.loads(text[text.index('--generation-config') + 1])
    assert config['max_tokens'] == 98304 and config['extra_body']['thinking']['type'] == 'enabled'
    video_config = json.loads(video[video.index('--generation-config') + 1])
    assert video_config['max_tokens'] == 8192 and 'extra_body' not in video_config
