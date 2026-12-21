"""Own-session workers, stale restart records and harmless adjacent processes."""
import json
import os
import select
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

from web import job_process as job


# The worker deliberately keeps the output pipe open after its parent exits.
_LEADER = """
import pathlib, subprocess, sys, time
worker = '''
import signal,time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print("ready",flush=True)
time.sleep(15)
'''
subprocess.Popen([sys.executable, '-c', worker])
while not pathlib.Path('done').is_file():
    time.sleep(.01)
"""


@pytest.fixture
def spawn(tmp_path, monkeypatch):
    monkeypatch.setattr(job, '_GRACE', .25)
    launched = []

    def create(program, folder=None):
        folder = folder or tmp_path
        work = folder / 'work'
        work.mkdir(parents=True, exist_ok=True)
        env = {'API_KEY': 'fixture-not-for-process-record'}
        job.prepare(folder, env)
        proc = subprocess.Popen([sys.executable, '-c', program], env=env, cwd=work,
                                stdout=subprocess.PIPE, start_new_session=True)
        launched.append(proc)
        job.remember(folder, proc)
        return proc

    yield create
    for proc in launched:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=3)
        proc.stdout.close()


@pytest.mark.parametrize('explicit_stop', [True, False])
def test_leader_exit_cannot_strand_term_ignoring_descendant(spawn, tmp_path, explicit_stop):
    proc = spawn(_LEADER)
    assert select.select([proc.stdout], [], [], 4)[0]
    assert proc.stdout.readline().strip() == b'ready'
    if explicit_stop:
        job.terminate(proc)
        job.terminate(proc)
    else:
        (tmp_path / 'work/done').touch()
    proc.wait(timeout=3)
    # Runner reads until EOF before it calls ensure_exited. An unreaped child
    # would otherwise keep this open even though the leader has already exited.
    assert select.select([proc.stdout], [], [], 4)[0]
    assert proc.stdout.read() == b''
    job.ensure_exited(proc)
    assert not job._live(proc.pid, proc._tvv_identity)


def test_restart_stops_only_the_verified_paused_group(spawn, tmp_path):
    proc = spawn('import time;time.sleep(15)')
    sibling = spawn('import time;time.sleep(15)', tmp_path / 'other')
    record = (tmp_path / 'process.json').read_text()
    assert 'API_KEY' not in record and 'fixture-not-for-process-record' not in record
    assert json.loads(record)['identity']
    os.killpg(proc.pid, signal.SIGSTOP)
    job.recover(tmp_path)
    assert not (tmp_path / 'process.json').exists()
    assert proc.wait(timeout=3) != 0
    assert sibling.poll() is None


def test_completed_process_and_test_doubles_do_not_wait_or_signal(spawn, monkeypatch):
    proc = spawn('pass')
    assert proc.wait(timeout=3) == 0
    monkeypatch.setattr(job, '_signal', lambda *_: pytest.fail('empty process group'))
    job.ensure_exited(proc)
    fake = SimpleNamespace()
    job.remember(None, fake)
    job.terminate(fake, True)
    job.ensure_exited(fake)


def test_never_trust_a_recycled_pid_or_unrelated_working_directory(tmp_path, monkeypatch):
    pgid = os.getpgrp() + 10
    monkeypatch.setattr(job, '_start_identity', lambda _: 'different-boot-and-ticks')
    monkeypatch.setattr(job, '_finish', lambda *a, **kw: pytest.fail('unrelated session'))
    monkeypatch.setattr(job, '_marked_groups', lambda *_: pytest.fail('stale PID must not match'))
    (tmp_path / 'work').mkdir()
    job.recover(tmp_path)
    job._save(tmp_path, {'pgid': pgid, 'identity': 'old'})
    job.recover(tmp_path)
    assert not (tmp_path / 'process.json').exists()


def test_recovery_rejects_redirected_workspace(tmp_path, monkeypatch):
    job.prepare(tmp_path, {})
    (tmp_path / 'work').symlink_to(tmp_path.parent, target_is_directory=True)
    monkeypatch.setattr(job, '_finish', lambda *a, **kw: pytest.fail('unexpected signal'))
    with pytest.raises(RuntimeError, match='路径无效'):
        job.recover(tmp_path)


def test_recovery_rejects_foreign_process_record(tmp_path, monkeypatch):
    job._save(tmp_path, {'task_id': 'another-task', 'pgid': os.getpgrp() + 10})
    monkeypatch.setattr(job, '_finish', lambda *a, **kw: pytest.fail('foreign group'))
    with pytest.raises(RuntimeError, match='不匹配'):
        job.recover(tmp_path)


@pytest.mark.parametrize('recorded', [False, True])
def test_linux_recovery_needs_task_marker_even_if_cwd_matches(tmp_path, monkeypatch, recorded):
    root = tmp_path / 'proc'
    (root / 'self').mkdir(parents=True)
    (root / 'self/stat').touch()
    (tmp_path / 'work').mkdir()
    monkeypatch.setattr(job, '_PROC', root)
    monkeypatch.setattr(job, '_start_identity', lambda _: '')
    stopped = []
    monkeypatch.setattr(job, '_finish', lambda group, identity, paused: stopped.append(group))
    env = {}
    job.prepare(tmp_path, env)
    pgid = os.getpgrp() + 10
    marker = env[job._TOKEN]
    if recorded:
        job._save(tmp_path, dict(pgid=pgid, identity='original', instance=marker))
    for i in range(4):
        group = pgid + i * 2
        worker = root / str(group + 1)
        worker.mkdir()
        (worker / 'stat').write_text(f'{group + 1} (child) S 1 {group} {group}')
        (worker / 'cwd').symlink_to(tmp_path / 'work' if i < 3 else tmp_path.parent)
        token = marker if i in (0, 3) else 'wrong'
        (worker / 'environ').write_bytes(f'X=other\0{job._TOKEN}={token}\0'.encode())
    job.recover(tmp_path)
    assert stopped == [pgid]
