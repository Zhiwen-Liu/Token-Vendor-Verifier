"""Regression coverage for task control, cache readiness and baseline operations."""
import json
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from web import engine
from web.environment import Environment, WorkerContext, dependency_requirements
from web.runtime_probe import load_native
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app
from web.tests.test_preflight import wait_job

SPEC = {'object_id': 'fixture', 'mode': 'eval', 'model': 'fixture', 'protocol': 'openai',
        'datasets': ['arxivmath'], 'all': False, 'options': {}}


def add_task(store, name, status='queued'):
    payload = {'spec': SPEC, 'object': {'id': 'fixture', 'name': 'fixture', 'url': 'http://127.0.0.1:1/v1'}}
    store.execute('INSERT INTO tasks(id,payload,secrets,status,created) VALUES(?,?,?,?,?)',
                  (name, json.dumps(payload), store.encrypt({}), status, '2026-11-30'))
    return store.task(name, private=True)


def test_cancelled_or_deleted_queue_entries_never_launch(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS):
        runner, store = app.state.runner, app.state.store
        add_task(store, 'cancelled')
        add_task(store, 'deleted')
        assert runner.cancel_queued('cancelled')['cancelled']
        store.execute('DELETE FROM tasks WHERE id=?', ('deleted',))
        monkeypatch.setattr(engine, 'prepare_run', lambda *a: pytest.fail('cancelled work must not start'))
        runner.dispatch()
        assert not runner.running and not store.all_tasks()


def test_resume_preserves_predictions_and_uses_native_cache_argument(tmp_path, monkeypatch):
    app = create_app(tmp_path / 'state', run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS):
        store, runner = app.state.store, app.state.runner
        task = add_task(store, 'resume', 'interrupted')
        work = store.directory / 'tasks/resume/work'
        engine.prepare_run(task, work, {})
        run_dir = work / 'eval/results/original-run'
        prediction = run_dir / 'arxivmath/predictions/fixture/arxivmath_default.jsonl'
        prediction.parent.mkdir(parents=True)
        prediction.write_text('{"cached":true}\n')
        seen = []
        class Process:
            pid = 999999
            stdout = iter(['fixture completion\n'])
            def __init__(self, cmd, **kwargs):
                seen.append(cmd)
                assert prediction.read_text() == '{"cached":true}\n'
                (run_dir / 'all_eval_summary.json').write_text('{"results":[]}')
            def wait(self): return 0
        monkeypatch.setattr('web.app.subprocess.Popen', Process)
        monkeypatch.setattr(runner, 'preflight', lambda *args: None)
        assert runner.resume_interrupted('resume')
        runner.run('resume')
        assert store.task('resume')['status'] == 'succeeded'
        assert seen[0][seen[0].index('--use_cache') + 1] == str(run_dir)
        assert (store.directory / 'tasks/resume/artifacts/eval/original-run/arxivmath/predictions/fixture/arxivmath_default.jsonl').is_file()
        assert not work.exists()


def test_continue_reuses_start_gate_and_preflight(tmp_path, monkeypatch):
    app = create_app(tmp_path, run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        store, env = app.state.store, app.state.environment
        add_task(store, 'resume', 'interrupted')
        (store.directory / 'tasks/resume/work').mkdir(parents=True)
        add_task(store, 'active', 'running')
        monkeypatch.setattr(engine, 'readiness', lambda: {'ready': True})
        assert client.post('/api/tasks/resume/continue').status_code == 200
        assert client.post('/api/tasks/resume/cancel').json()['restored']
        assert store.task('resume')['status'] == 'interrupted'
        store.execute("UPDATE tasks SET status='succeeded' WHERE id='active'")
        monkeypatch.setattr(env, 'busy', lambda: True)
        assert client.post('/api/tasks/resume/continue').status_code == 409
        monkeypatch.setattr(env, 'busy', lambda: False)
        monkeypatch.setattr(env, 'validated', lambda spec: False)
        assert client.post('/api/tasks/resume/continue').status_code == 409
        monkeypatch.setattr(env, 'validated', lambda spec: True)
        monkeypatch.setattr('web.connectivity.check', lambda *a: {'ready': True})
        assert client.post('/api/tasks/resume/continue').status_code == 200
        assert client.post('/api/tasks/resume/continue').status_code == 409
        assert [t['id'] for t in app.state.runner._pending()] == ['resume']


def test_baseline_special_names_batch_undo_and_empty_restart(tmp_path):
    app = create_app(tmp_path, run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        special = {'model': 'org/model', 'scenario': '1k / 并发1', 'metric': 'Output Throughput (tok/s)', 'value': 5}
        assert client.post('/api/perf-baselines', json=special).status_code == 201
        assert client.delete('/api/perf-baselines', params={k:v for k,v in special.items() if k!='value'}).status_code == 200
        assert client.get('/api/perf-baselines').json()['rows'] == []
        for model in ('A', 'B'):
            client.post('/api/baselines', json={'model': model, 'dataset': 'review/dataset', 'score': 50})
        before = len(client.get('/api/baselines/snapshots').json()['snapshots'])
        assert client.delete('/api/baselines/rows', params={'dataset':'review/dataset'}).status_code == 200
        assert len(client.get('/api/baselines/snapshots').json()['snapshots']) == before + 1
        client.post('/api/baselines/rollback', json={'target':'previous'})
        restored = next(d for d in client.get('/api/baselines').json()['datasets'] if d['dataset_id']=='review/dataset')
        assert {e['model'] for e in restored['entries']} == {'A','B'}
        for ds in client.get('/api/baselines').json()['datasets']:
            client.delete('/api/baselines/rows', params={'dataset':ds['dataset_id']})
        assert client.get('/api/baselines').json()['datasets'] == []
    with AuthenticatedClient(create_app(tmp_path, run_jobs=False), headers=HEADERS) as restarted:
        assert restarted.get('/api/baselines').json()['datasets'] == []


def test_snapshot_and_mutation_rollback_together(tmp_path):
    app = create_app(tmp_path, run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS):
        store = app.state.store
        before = store.rows('SELECT * FROM baselines')
        count = len(store.rows('SELECT * FROM baseline_snapshots'))
        with pytest.raises(RuntimeError):
            with store.baseline_change('failure fixture') as db:
                db.execute('DELETE FROM baselines')
                raise RuntimeError('fixture')
        assert store.rows('SELECT * FROM baselines') == before
        assert len(store.rows('SELECT * FROM baseline_snapshots')) == count


def test_expired_ready_data_is_rechecked_and_missing_cache_repaired(tmp_path, monkeypatch):
    env = Environment(tmp_path, threading.RLock(), lambda: False)
    env.groups['data'] = {'status':'completed','ready':True,'stamp':'obsolete','fingerprint':'obsolete','finished':0,
                          'items':[{'id':'data:arxivmath','state':'ready','detail':'old'}]}
    monkeypatch.setattr(engine, 'readiness', lambda: {'ready':True})
    calls = []
    def probe(self, kind, name, options, prepare=False):
        calls.append(prepare)
        return {'ready':prepare, 'detail':'prepared' if prepare else 'missing'}
    monkeypatch.setattr(WorkerContext, 'probe', probe)
    env.start(SPEC, prepare=True, scope='data')
    result = wait_job(env)
    assert calls == [False, True] and result['ready']
    assert result['items'][0]['disposition'] == 'prepared'


@pytest.mark.parametrize('dataset', ['msr_vtt', 'tvbench', 'arxivmath'])
def test_check_blocks_network_for_all_dataset_kinds(tmp_path, dataset):
    output = tmp_path / 'result.json'
    code = '''import sys, socket
from web import runtime_probe as p
p.load_data=lambda *a,**k: socket.create_connection(('127.0.0.1',1))
sys.argv=['probe','check-data',sys.argv[1],sys.argv[2],'{}']
p.main()
'''
    subprocess.run([sys.executable,'-c',code,dataset,str(output)],cwd=engine.ROOT,check=True,capture_output=True)
    result=json.loads(output.read_text())
    assert result['error_code']=='missing_cache' and not result['ready']


def test_native_timeout_defaults_override_and_dataset_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(sys,'path',list(sys.path))
    native=load_native()
    argv=['run_eval.py','--model_name','fixture','--base_url','http://127.0.0.1:1/v1','--datasets','arxivmath']
    monkeypatch.setattr(sys,'argv',argv)
    default=native.parse_args()
    cmd,_=native.build_eval_command(default,'arxivmath')
    config=json.loads(cmd[cmd.index('--generation-config')+1])
    assert 'timeout' not in config
    cache=tmp_path/'run'/'arxivmath'/'predictions'
    cache.mkdir(parents=True)
    monkeypatch.setattr(sys,'argv',argv+['--request_timeout','42','--use_cache',str(cache.parent.parent)])
    args=native.parse_args()
    cmd,output=native.build_eval_command(args,'arxivmath')
    assert json.loads(cmd[cmd.index('--generation-config')+1])['timeout']==42
    assert cmd[cmd.index('--use-cache')+1]==str(cache.parent)==output
    fresh_cmd,_=native.build_eval_command(args,'mmlu_pro')
    assert '--use-cache' not in fresh_cmd
    with pytest.raises(ValueError):
        engine.normalize_spec({**SPEC,'options':{'timeout':'0'}})
    assert engine.normalize_spec({**SPEC,'options':{'timeout':'42'}})['options']['timeout']=='42'


def test_tvbench_never_silently_upgrades_and_explicit_policy_persists(tmp_path, monkeypatch):
    app=create_app(tmp_path,run_jobs=False)
    env=app.state.environment
    monkeypatch.setattr(env,'core_ready',lambda:True)
    monkeypatch.setattr(env,'_get_evalscope_installed',lambda:env.version_policy())
    monkeypatch.setattr(env,'command',lambda cmd,**kw: True if 'check' in cmd else pytest.fail('must not install'))
    spec={**SPEC,'datasets':['tvbench']}
    with AuthenticatedClient(app,headers=HEADERS) as client:
        env.start(spec,prepare=True)
        assert not wait_job(env)['ready'] and env.version_policy()=='1.9.0'
        assert dependency_requirements(spec)>dependency_requirements(SPEC)
        body={'mode':'eval','datasets':['tvbench'],'scope':'environment','version':'1.9.1'}
        assert client.post('/api/environment/evalscope',json=body).status_code==202
        assert wait_job(env)['ready'] and env.version_policy()=='1.9.1'
        requirements=Path(env.engine_requirements()).read_text()
        assert 'evalscope[perf]==1.9.1' in requirements and 'litellm==1.90.0' in requirements
        env.start(SPEC,prepare=True)
        assert wait_job(env)['ready'] and env.version_policy()=='1.9.1'
        assert client.get('/api/meta').json()['evalscope_policy']=='1.9.1'
        assert client.post('/api/environment/evalscope',json={**body,'version':'2.0.0'}).status_code==422
    assert Environment(tmp_path,threading.RLock(),lambda:False).version_policy()=='1.9.1'
