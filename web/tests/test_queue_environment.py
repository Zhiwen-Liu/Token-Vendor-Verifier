"""Offline dispatch preflight must not replace a user's current environment job."""
from concurrent.futures import ThreadPoolExecutor
import sys
import threading
import time

import pytest

from web import engine, environment
from web.environment import Environment, WorkerContext, fingerprint


SPEC = dict(mode='eval', model='deployment', datasets=['arxivmath'],
            options={'limit': '5', 'judge-url': 'https://judge.example/v1', 'provider-name': 'vendor'})


@pytest.fixture
def checked(tmp_path, monkeypatch):
    monkeypatch.setattr(environment, 'dependency_stamp', lambda: 'v1')
    monkeypatch.setattr(engine, 'readiness', lambda: {'ready': True})
    env = Environment(tmp_path, threading.RLock(), lambda: True)
    env.groups['environment'] = dict(status='completed', ready=True, requirements=['core'], stamp='v1')
    env.current = env.groups['data'] = dict(status='completed', scope='data', ready=True, stamp='v1',
                                           finished=time.time(), fingerprint=fingerprint(SPEC), log='user-log')
    return env


def test_dispatch_reuses_fresh_readiness_and_no_eval_checks_for_interface(checked, monkeypatch):
    monkeypatch.setattr(Environment, 'work', lambda *a, **kw: pytest.fail('unexpected data load'))
    checked.validate_for_run(SPEC)
    monkeypatch.setattr(checked, 'validated', lambda spec: pytest.fail('interface does not use EvalScope'))
    checked.validate_for_run({'mode': 'consistency'})


@pytest.mark.parametrize('expired', [True, False])
def test_dispatch_rechecks_expired_or_switched_data_after_restart(checked, monkeypatch, expired):
    if expired:
        checked.current['finished'] = time.time() - 301
    else:
        checked.current['fingerprint'] = fingerprint(dict(SPEC, datasets=['gpqa_diamond']))
    checked.persist()
    status = checked.directory / 'status.json'
    before = status.read_bytes()
    env = Environment(checked.directory.parent, checked.gate, checked.tasks_active)
    assert not env.validated(SPEC)
    calls = []

    def probe(self, kind, name, options, prepare=False):
        calls.append((kind, name, options, prepare, self.env.directory))
        return dict(ready=True, detail='ok')

    monkeypatch.setattr(Environment, 'core_ready', lambda self: pytest.fail('valid dependencies should be reused'))
    monkeypatch.setattr(WorkerContext, 'probe', probe)
    env.validate_for_run(SPEC)
    kind, name, options, prepare, scratch = calls[0]
    assert len(calls) == 1 and (kind, name, options, prepare) == ('data', 'arxivmath', {'limit': '5'}, False)
    assert scratch.parent == env.directory.parent and scratch != env.directory and not scratch.exists()
    assert status.read_bytes() == before
    assert env.snapshot() == checked.snapshot()
    assert not env.validated(SPEC)


def test_dispatch_rechecks_dependencies_and_honors_version_without_preparing(checked, monkeypatch):
    checked.groups = {'environment': None, 'data': None}
    policy = checked.directory / 'evalscope-version.json'
    policy.write_text('{"version":"1.9.1"}')
    reports, commands, probes = [], [], []
    monkeypatch.setattr(Environment, 'dependency_report',
                        lambda self, *args: reports.append(args) or dict(ready=True))
    monkeypatch.setattr(Environment, 'command', lambda self, args, **kw: commands.append(args) or True)
    monkeypatch.setattr(WorkerContext, 'probe', lambda self, *args: probes.append(args) or dict(ready=True, detail='ok'))
    checked.validate_for_run(SPEC)
    assert reports == [('core', '1.9.1')]
    assert commands == [[str(engine.engine_python()), '-m', 'pip', 'check']]
    assert probes == [('data', 'arxivmath', {'limit': '5'})]
    assert policy.read_text() == '{"version":"1.9.1"}'
    assert checked.groups == {'environment': None, 'data': None}


def test_dispatch_missing_dependency_fails_before_data_and_never_installs(checked, monkeypatch):
    checked.groups['environment'] = None
    checked.groups['data'] = None
    monkeypatch.setattr(Environment, 'core_ready', lambda self: False)
    monkeypatch.setattr(Environment, 'command', lambda *a, **kw: pytest.fail('unexpected installation'))
    monkeypatch.setattr(WorkerContext, 'probe', lambda *a, **kw: pytest.fail('should fail before data check'))
    with pytest.raises(ValueError, match='运行环境检查失败.*核心依赖'):
        checked.validate_for_run(SPEC)


def test_dispatch_missing_tokenizer_fails_without_download_or_log_leak(checked, monkeypatch):
    spec = dict(mode='perf', model='service', options={'bucket': '32k', 'tokenizer': 'offline'})
    checked.groups['environment']['requirements'].append('git_lfs')
    calls = []
    monkeypatch.setattr(engine, 'missing_perf_data', lambda s: [])
    monkeypatch.setattr(Environment, 'command', lambda *a, **kw: pytest.fail('unexpected git lfs pull'))

    def missing(self, kind, name, options, prepare=False):
        calls.append((kind, name, prepare))
        return dict(ready=False, detail='本地缓存缺失', error_details='private-diagnostic')

    monkeypatch.setattr(WorkerContext, 'probe', missing)
    with pytest.raises(ValueError, match='Tokenizer.*本地缓存缺失') as err:
        checked.validate_for_run(spec)
    assert calls == [('tokenizer', 'offline', False)]
    assert 'private-diagnostic' not in str(err.value)


def test_dispatch_cancellation_only_affects_its_own_probes_and_holds_no_gate(checked, monkeypatch):
    checked.current['finished'] = 0
    started = threading.Event()
    cancel = threading.Event()
    scratch = set()

    def probe(self, kind, name, options, prepare=False):
        scratch.add(self.env.directory)
        if name == 'arxivmath':
            started.set()
            assert self.env.stopping.wait(4)
        return dict(ready=True, detail='ok')

    monkeypatch.setattr(WorkerContext, 'probe', probe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(checked.validate_for_run, SPEC, cancel)
        try:
            assert started.wait(3)
            with checked.gate:
                with pytest.raises(ValueError, match='等待测试'):
                    checked.preview_cleanup('data', SPEC)
            second = pool.submit(checked.validate_for_run, dict(SPEC, datasets=['gpqa_diamond']))
            second.result(timeout=3)
        finally:
            cancel.set()
        with pytest.raises(ValueError, match='取消'):
            first.result(timeout=3)
    assert len(scratch) == 2 and all(not p.exists() for p in scratch)
    assert not checked.stopping.is_set() and not checked.workers
    assert checked.current['log'] == 'user-log'


def test_dispatch_rejects_dependency_replacement_during_load(checked, monkeypatch):
    checked.current['finished'] = 0

    def probe(self, *args):
        monkeypatch.setattr(environment, 'dependency_stamp', lambda: 'v2')
        return dict(ready=True, detail='ok')

    monkeypatch.setattr(WorkerContext, 'probe', probe)
    with pytest.raises(ValueError, match='运行环境在启动检查期间发生变化'):
        checked.validate_for_run(SPEC)


def test_cancel_dispatch_reaps_local_probe_and_removes_scratch(checked, monkeypatch, tmp_path):
    checked.current['finished'] = 0
    cancel = threading.Event()
    launched = threading.Event()
    processes = []
    launch = environment._launch_probe

    def observe(args, env, output):
        process = launch(args, env, output)
        processes.append(process)
        launched.set()
        return process

    def probe(worker, *args):
        worker.command([sys.executable, '-c', 'import time; time.sleep(15)'], timeout=5)
        return dict(ready=False, detail='cancelled')

    monkeypatch.setattr(environment, '_launch_probe', observe)
    monkeypatch.setattr(WorkerContext, 'probe', probe)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(checked.validate_for_run, SPEC, cancel)
        try:
            assert launched.wait(3)
        finally:
            cancel.set()
        with pytest.raises(ValueError, match='取消'):
            future.result(timeout=5)
    assert len(processes) == 1 and processes[0].returncode is not None
    assert not list(tmp_path.glob('queue-check-*'))
    assert not checked.stopping.is_set()
