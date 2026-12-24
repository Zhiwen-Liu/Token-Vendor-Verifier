"""Real independent process groups with offline fixtures and accelerated scheduler ticks."""

import sys
import threading
import time

import pytest

from web import connectivity, engine
from web.scheduler import Scheduler
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app


def until(fn, timeout=9):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(0.025)
    raise AssertionError(f'timeout waiting for {fn}')


def native(task, workspace, secrets):
    workspace.mkdir(parents=True, exist_ok=True)
    return [
        sys.executable,
        '-c',
        """
import os,time
from pathlib import Path
print(os.environ['MODEL'],os.environ['KEY'],flush=True)
Path('ready').touch()
while not Path('release').exists():
    time.sleep(.02)
folder=Path('eval/results/run')
folder.mkdir(parents=True, exist_ok=True)
(folder/'all_eval_summary.json').write_text('{"results":[]}')
""",
    ], {'MODEL': task['spec']['model'], 'KEY': secrets['api_key']}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    probes = []
    state = {'reason': ''}

    def check(url, model, protocol, key):
        probes.append((model, url, key))
        if model == 'denied':
            return {'ready': False, 'message': 'HTTP 401 ' + key}
        return {'ready': True}

    monkeypatch.setattr(engine, 'readiness', lambda: {'ready': True})
    monkeypatch.setattr(engine, 'missing_perf_data', lambda spec: [])
    monkeypatch.setattr(engine, 'prepare_run', native)
    monkeypatch.setattr(connectivity, 'check', check)

    def build(run_jobs=True):
        app = create_app(tmp_path, run_jobs=run_jobs)
        monkeypatch.setattr(app.state.environment, 'validated', lambda spec: True)
        runner = app.state.runner
        monkeypatch.setattr(runner.guard, 'sample', lambda: state['reason'])
        monkeypatch.setattr(runner, 'interval', 0.06)
        monkeypatch.setattr(runner, 'sample_interval', 0.03)
        return app

    return build, state, probes


def add(client):
    return client.post(
        '/api/objects',
        json=dict(name='demo', url='https://vendor.example/v1', api_key='test-only-credential'),
    ).json()['id']


def submit(client, obj, model, mode='eval', **kwargs):
    body = dict(object_id=obj, model=model, mode=mode, **kwargs)
    if mode == 'eval':
        body['datasets'] = ['arxivmath']
    elif mode == 'perf':
        body['options'] = {'bucket': '32k'}
    else:
        body['case_ids'] = ['openai__basic_chat']
        body['options'] = {'operation': 'record', 'provider-name': 'demo'}
    res = client.post('/api/tasks', json=body)
    assert res.status_code == 201, res.text
    return res.json()['id']


def path(tid):
    return '/api/tasks/' + tid


def wait_ready(store, tid):
    until(lambda: (store.directory / 'tasks' / tid / 'work/ready').exists())


def release(store, tid):
    (store.directory / 'tasks' / tid / 'work/release').touch()


def test_exclusive_perf_fifo_and_paused_slots(setup):
    build, state, probes = setup
    app = build()
    runner, store = app.state.runner, app.state.store
    with AuthenticatedClient(app, headers=HEADERS) as c:
        oid = add(c)
        active = [submit(c, oid, 'model' + str(i)) for i in range(3)]
        for tid in active:
            wait_ready(store, tid)
        pids = runner.active_pids()
        assert len(set(pids.values())) == 3
        assert c.post(path(active[0]) + '/pause').status_code == 200
        assert c.get(path(active[0])).json()['paused']
        blocked = submit(c, oid, 'blocked')
        assert '上限' in c.get(path(blocked)).json()['queue_reason']
        assert len(probes) == 3
        assert c.post(path(blocked) + '/cancel').status_code == 200
        perf = submit(c, oid, 'perf', 'perf')
        later = submit(c, oid, 'later')
        assert c.get(path(later)).json()['queue_position'] == 2
        assert c.post(path(active[1]) + '/stop').status_code == 200
        release(store, active[2])
        until(lambda: store.task(active[1])['status'] == 'interrupted')
        until(lambda: store.task(active[2])['status'] == 'succeeded')
        assert not c.get(path(active[2])).json()['paused']
        assert '独占' in c.get(path(perf)).json()['queue_reason']
        assert len(probes) == 3 and runner.active_pids() == {active[0]: pids[active[0]]}
        assert c.post(path(active[0]) + '/resume').status_code == 200
        release(store, active[0])
        wait_ready(store, perf)
        assert c.post(path(perf) + '/pause').status_code == 200
        assert c.post(path(perf) + '/cancel').status_code == 409
        assert '独占' in c.get(path(later)).json()['queue_reason']
        assert (
            c.post(
                '/api/connectivity', json={'object_id': oid, 'model': 'other', 'protocol': 'openai'}
            ).status_code
            == 409
        )
        assert c.post('/api/objects/' + oid + '/models', json={}).status_code == 409
        assert len(probes) == 4 and list(runner.active_pids()) == [perf]
        assert c.post(path(perf) + '/stop').status_code == 200
        wait_ready(store, later)
        assert len(probes) == 5
        assert 'test-only-credential' not in c.get(path(later) + '/logs').text
        assert 'model1' not in c.get(path(later) + '/logs').text
        release(store, later)
        until(lambda: store.task(later)['status'] == 'succeeded')


def test_pressure_cancel_frozen_inputs_and_skip_failed_preflight(setup):
    build, state, probes = setup
    state['reason'] = '内存等待'
    app = build()
    store = app.state.store
    with AuthenticatedClient(app, headers=HEADERS) as c:
        oid = add(c)
        gone, bad, good = [submit(c, oid, name) for name in ('cancel', 'denied', 'good')]
        assert not probes
        assert c.get(path(gone)).json()['queue_reason'] == '内存等待'
        c.patch(
            '/api/objects/' + oid,
            json={'name': 'new', 'url': 'https://new.example/v1', 'api_key': 'new-secret'},
        )
        assert c.post(path(gone) + '/cancel').status_code == 200
        assert c.get(path(gone)).status_code == 404
        assert not (store.directory / 'tasks' / gone).exists()
        assert c.get(path(good)).json()['queue_position'] == 2
        state['reason'] = ''
        wait_ready(store, good)
        detail = c.get(path(bad)).json()
        assert detail['status'] == 'failed' and detail['startup_failed'] and '401' in detail['error']
        assert 'test-only-credential' not in str(detail)
        assert probes == [
            (m, 'https://vendor.example/v1', 'test-only-credential') for m in ['denied', 'good']
        ]
        assert c.post(path(good) + '/cancel').status_code == 409
        assert store.task(good)['status'] == 'running'


def test_restart_recovers_waiters_only_and_rejects_damaged_snapshot(setup):
    build, state, probes = setup
    app = build()
    store = app.state.store
    with AuthenticatedClient(app, headers=HEADERS) as c:
        oid = add(c)
        perf = submit(c, oid, 'running', 'perf')
        wait_ready(store, perf)
        bad = submit(c, oid, 'broken', baseline='latest')
        (store.directory / 'tasks' / bad / 'baseline.json').write_text('{}')
        first = submit(c, oid, 'next')
        second = submit(c, oid, 'last')
    app = build()
    store = app.state.store
    with AuthenticatedClient(app, headers=HEADERS):
        wait_ready(store, first)
        wait_ready(store, second)
        assert store.task(perf)['status'] == 'interrupted'
        assert store.task(bad)['startup_failed']
        assert [t[0] for t in probes] == ['running', 'next', 'last']


def test_resume_at_tail_cancel_keeps_original_work(setup):
    build, _, probes = setup
    app = build(False)
    store = app.state.store
    with AuthenticatedClient(app, headers=HEADERS) as c:
        oid = add(c)
        old = submit(c, oid, 'old')
        cache = store.directory / 'tasks' / old / 'work' / 'eval'
        cache.mkdir(parents=True)
        store.execute("UPDATE tasks SET status='interrupted', error='old error' WHERE id=?", (old,))
        original = store.task(old)
        newer = submit(c, oid, 'new')
        assert c.post(path(old) + '/continue').status_code == 200
        detail = c.get(path(old)).json()
        assert detail['queue_position'] == 2 and detail['queued_resume']
        assert c.post(path(old) + '/cancel').json()['restored']
        assert store.task(old) == original and cache.exists()
        assert not probes and c.get(path(newer)).json()['queue_position'] == 1


def test_queue_claim_wins_cleanly_against_cancel(setup, monkeypatch):
    build, _, probes = setup
    app = build(False)
    runner = app.state.runner
    started, finish = threading.Event(), threading.Event()

    def wait(task, cancel):
        started.set()
        assert finish.wait(4)

    monkeypatch.setattr(runner, 'preflight', wait)
    with AuthenticatedClient(app, headers=HEADERS) as c:
        tid = submit(c, add(c), 'claim')
        runner.dispatch()
        assert started.wait(3)
        assert c.post(path(tid) + '/cancel').status_code == 409
        assert c.post(path(tid) + '/stop').status_code == 200
        finish.set()
        until(lambda: not runner.running)
        assert app.state.store.task(tid)['status'] == 'interrupted' and not probes


def test_default_policy_and_launch_spacing(setup, monkeypatch):
    assert (Scheduler.max_parallel, Scheduler.interval, Scheduler.sample_interval) == (3, 30, 5)
    build, _, probes = setup
    app = build()
    runner, store = app.state.runner, app.state.store
    monkeypatch.setattr(runner, 'interval', 30)
    with AuthenticatedClient(app, headers=HEADERS) as c:
        oid = add(c)
        first = submit(c, oid, 'first')
        wait_ready(store, first)
        later = submit(c, oid, 'second')
        assert '启动间隔' in c.get(path(later)).json()['queue_reason'] and len(probes) == 1
        runner.next_launch = 0
        runner.wake.set()
        wait_ready(store, later)
        assert len(probes) == 2


def test_pressure_during_slow_environment_probe_keeps_head_and_delays_network(setup, monkeypatch):
    build, state, probes = setup
    app = build()
    store = app.state.store
    checking, finish = threading.Event(), threading.Event()

    def validate(spec, cancel):
        checking.set()
        assert finish.wait(4)

    monkeypatch.setattr(app.state.environment, 'validate_for_run', validate)
    with AuthenticatedClient(app, headers=HEADERS) as c:
        oid = add(c)
        first = submit(c, oid, 'slow')
        assert checking.wait(3)
        later = submit(c, oid, 'second')
        state['reason'] = '内存使用率过高'
        until(lambda: app.state.runner.pressure)
        finish.set()
        assert c.get(path(first)).json()['startup_wait'] == state['reason']
        assert store.task(later)['status'] == 'queued' and not probes
        assert c.post(path(first) + '/stop').status_code == 200
        until(lambda: store.task(first)['status'] == 'interrupted')
        state['reason'] = ''
        wait_ready(store, later)
        assert [p[0] for p in probes] == ['second']


def test_unexpected_restart_never_replays_running_or_paused_work(setup):
    build, _, probes = setup
    app = build(False)
    with AuthenticatedClient(app, headers=HEADERS) as c:
        store = app.state.store
        oid = add(c)
        interrupted = submit(c, oid, 'lost')
        store.execute("UPDATE tasks SET status='running' WHERE id=?", (interrupted,))
        first = submit(c, oid, 'waiting')
        folder = store.directory / 'tasks' / interrupted / 'work/eval/results/original'
        folder.mkdir(parents=True)
        (folder / 'eval_summary.json').write_text('{"results":[]}')
    app = build()
    with AuthenticatedClient(app, headers=HEADERS) as c:
        wait_ready(app.state.store, first)
        data = c.get(path(interrupted)).json()
        assert data['status'] == 'interrupted' and data['can_continue']
        assert [p[0] for p in probes] == ['waiting']
        assert (folder.parents[3] / 'artifacts/eval/original/eval_summary.json').is_file()


def test_queue_does_not_probe_supplier_while_other_tasks_own_a_manual_check(setup):
    build, _, probes = setup
    app = build()
    runner, store = app.state.runner, app.state.store
    with AuthenticatedClient(app, headers=HEADERS) as c:
        with runner.manual_probe():
            perf = submit(c, add(c), 'exclusive', 'perf')
            assert '独占' in c.get(path(perf)).json()['queue_reason']
            assert not probes
        wait_ready(store, perf)
        assert len(probes) == 1
