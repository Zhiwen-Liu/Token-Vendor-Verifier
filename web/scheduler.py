"""Persistent FIFO dispatch for a single console, with per-run signal ownership."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import os
import shutil
import signal
import threading
import time

from fastapi import HTTPException

from . import job_process
from .scheduler_resources import ProcessSampler, ResourceGuard


log = logging.getLogger(__name__)


def _now():
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Run:
    mode: str
    cancel: threading.Event = field(default_factory=threading.Event)
    process: object = None
    thread: threading.Thread | None = None
    paused: bool = False
    starting: bool = True
    usage: dict | None = None


class Scheduler:
    # SQLite tasks are the queue. The event below is only a wakeup hint.
    max_parallel = 3
    interval = 30
    sample_interval = 5

    def __init__(self, store, gate=None):
        self.store = store
        self.gate = gate or threading.RLock()
        self.capacity = threading.Condition(self.gate)
        self.running: dict[str, Run] = {}
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.guard = ResourceGuard(store.directory)
        self.sampler = ProcessSampler()
        self.pressure = ''
        self.next_launch = 0.
        self.probes = 0
        self.busy = lambda: False
        self.preflight = None

    def _pending(self):
        entries = self.store.rows("SELECT id,created,payload FROM tasks WHERE status='queued' ORDER BY rowid")
        for entry in entries:
            data = json.loads(entry.pop('payload'))
            entry['mode'] = data['spec']['mode']
            entry['queued_at'] = data.get('queued_at') or entry['created']
        # Ties keep rowid order. Resuming an old task puts it at the tail.
        return sorted(entries, key=lambda t: t['queued_at'])

    def _reason(self, head):
        if self.stopping.is_set():
            return '服务正在关闭，重启后自动恢复排队'
        if any(run.mode == 'perf' for run in self.running.values()):
            return '性能测试正在独占运行'
        if head['mode'] == 'perf' and (self.running or self.probes):
            return '等待其他任务结束后独占运行'
        if head['id'] in self.running:
            return '等待上次执行结束'
        if len(self.running) >= self.max_parallel:
            return '并行任务已达上限（含暂停任务）'
        if self.pressure:
            return self.pressure
        if self.busy() or self.probes:
            return '等待环境操作完成'
        if any(run.starting for run in self.running.values()):
            return '等待上一任务完成启动检查'
        wait = self.next_launch - time.monotonic()
        if wait > 0:
            return f'等待启动间隔，约 {int(wait) + 1} 秒'
        return ''

    def annotate(self, tasks):
        with self.gate:
            pending = self._pending() if any(t['status'] == 'queued' for t in tasks) else []
            positions = {t['id']: i for i, t in enumerate(pending, 1)}
            reason = self._reason(pending[0]) if pending else ''
            for task in tasks:
                run = self.running.get(task['id'])
                if task['status'] != 'running':
                    run = None
                task.update(paused=bool(run and run.paused), starting=bool(run and run.starting),
                            resources=run.usage if run else None)
                if run and run.starting and self.pressure:
                    task['startup_wait'] = self.pressure
                pos = positions.get(task['id'])
                if pos and task['status'] == 'queued':
                    stamp = task['queued_at'] = pending[pos-1]['queued_at']
                    queued = datetime.fromisoformat(stamp)
                    if queued.tzinfo is None:
                        queued = queued.replace(tzinfo=timezone.utc)
                    seconds = max(0, int(time.time() - queued.timestamp()))
                    message = (f'等待前方 {pos-1} 个任务启动' if pos > 1 else reason or '等待调度')
                    task.update(queue_position=pos, queue_reason=message, waiting_seconds=seconds)

    @contextmanager
    def manual_probe(self, *, environment=False):
        """Prevent a check from straddling the start of an exclusive benchmark."""
        with self.gate:
            if any(run.mode == 'perf' for run in self.running.values()):
                raise HTTPException(409, '性能测试正在独占运行，请稍后检查')
            if environment and any(run.starting for run in self.running.values()):
                raise HTTPException(409, '正在执行任务启动检查，请稍后重试')
            self.probes += 1
        try:
            yield
        finally:
            with self.gate:
                self.probes -= 1
                self.wake.set()

    def active_pids(self):
        with self.gate:
            return {tid: run.process.pid for tid, run in self.running.items()
                    if run.process and run.process.poll() is None}

    def sample(self):
        try:
            pressure = self.guard.sample()
        except Exception:
            log.exception('系统资源采样失败')
            pressure = '等待系统资源检查恢复'
        try:
            usage = self.sampler.sample(self.active_pids())
        except Exception:
            log.exception('任务进程采样失败')
            usage = {}
        with self.gate:
            self.pressure = pressure
            self.capacity.notify_all()
            for tid, run in self.running.items():
                run.usage = usage.get(tid)

    def wait_for_capacity(self, cancel):
        # Long dataset checks can finish under different pressure than when
        # we claimed the head. Retain that slot until safe or cancelled.
        with self.capacity:
            self.capacity.wait_for(lambda: not self.pressure or cancel.is_set() or self.stopping.is_set())
            if cancel.is_set() or self.stopping.is_set():
                raise ValueError('任务已取消')

    def start(self):
        # A server crash can leave the native process group alive. Recover its
        # files only after checking ownership and stopping the old group.
        for row in self.store.rows("SELECT id FROM tasks WHERE status='running'"):
            tid = row['id']
            folder = self.store.directory / 'tasks' / tid
            job_process.recover(folder)
            self.recover_artifacts(tid, folder)
            self.store.execute("UPDATE tasks SET status='interrupted',finished=?,error=? WHERE id=?",
                               (_now(), '服务重启，原任务已中断，已采集证据保留，请在历史任务查看可用的恢复操作', tid))
        self.thread = threading.Thread(target=self.work, name='tvv-scheduler', daemon=True)
        self.thread.start()

    def work(self):
        sample_at = 0.
        while not self.stopping.is_set():
            self.wake.clear()
            try:
                if time.monotonic() >= sample_at:
                    self.sample()
                    sample_at = time.monotonic() + self.sample_interval
                self.dispatch()
            except Exception:
                log.exception('任务调度异常，稍后重试')
            self.wake.wait(max(0.01, sample_at - time.monotonic()))

    def dispatch(self):
        with self.gate:
            pending = self._pending()
            if not pending or self._reason(pending[0]):
                return
            tid = pending[0]['id']
            run = self._claim(tid)
            if run:
                run.thread = threading.Thread(target=self._drive, args=(tid, run), name='tvv-'+tid[:8], daemon=True)
                try:
                    run.thread.start()
                except Exception:
                    self.running.pop(tid, None)
                    self._failed(tid)
                    raise

    def _claim(self, tid):
        changed = self.store.execute("""UPDATE tasks SET status='running',started=?,finished=NULL,
                                      error='',exit_code=NULL WHERE id=? AND status='queued'""", (_now(), tid))
        if not changed.rowcount:
            return None
        task = self.store.task(tid)
        if task.get('queued_resume'):
            self.store.task_update(tid, queued_resume=False, startup_failed=False)
        run = self.running[tid] = Run(task['spec']['mode'])
        return run

    def run(self, tid):
        """Synchronous execution in an isolated runner without a dispatcher."""
        with self.gate:
            if hasattr(self, 'thread'):
                raise RuntimeError('调度器已启动')
            run = self._claim(tid)
        if run:
            self._drive(tid, run)

    def _failed(self, tid):
        self.store.task_update(tid, startup_failed=True)
        self.store.execute("UPDATE tasks SET status='failed',finished=?,error=? WHERE id=? AND status='running'",
                           (_now(), '启动失败，请检查任务凭据和本地工作目录', tid))

    def _drive(self, tid, run):
        try:
            self.execute_task(tid, run)
        except Exception:
            # Even unreadable credentials or a workspace error must release
            # this slot. Do not expose raw exceptions from credential handling.
            self._failed(tid)
        finally:
            with self.gate:
                if self.running.get(tid) is run:
                    self.running.pop(tid)
                self.wake.set()

    def launched(self, run, process):
        # Called under gate. Delay measured from real launch, not queue claim.
        run.process, run.starting = process, False
        self.next_launch = time.monotonic() + self.interval
        self.wake.set()

    def resume_interrupted(self, tid):
        with self.gate:
            task = self.store.task(tid)
            if task['status'] != 'interrupted' or not (self.store.directory / 'tasks' / tid / 'work').is_dir():
                return False
            # Keep the original timestamps and evidence until dispatch wins.
            with self.store.lock, self.store.db:
                row = self.store.db.execute('SELECT payload FROM tasks WHERE id=?', (tid,)).fetchone()
                payload = dict(json.loads(row['payload']), queued_resume=True, queued_at=_now())
                self.store.db.execute("UPDATE tasks SET status='queued',payload=? WHERE id=?",
                                      (json.dumps(payload), tid))
            self.wake.set()
            return True

    def cancel_queued(self, tid):
        with self.gate:
            task = self.store.task(tid)
            if task['status'] != 'queued':
                raise HTTPException(409, '任务已开始或已结束，请刷新后查看')
            if task.get('queued_resume'):
                with self.store.lock, self.store.db:
                    row = self.store.db.execute('SELECT payload FROM tasks WHERE id=?', (tid,)).fetchone()
                    payload = json.loads(row['payload'])
                    payload.pop('queued_resume', None)
                    payload.pop('queued_at', None)
                    self.store.db.execute("UPDATE tasks SET status='interrupted',payload=? WHERE id=?",
                                          (json.dumps(payload), tid))
                restored = True
            else:
                folder = self.store.directory / 'tasks' / tid
                if folder.exists():
                    shutil.rmtree(folder)
                self.store.execute("DELETE FROM tasks WHERE id=? AND status='queued'", (tid,))
                restored = False
            self.wake.set()
            return {'cancelled': True, 'restored': restored}

    def stop_task(self, tid):
        with self.gate:
            run = self.running.get(tid)
            if not run or self.store.task(tid)['status'] != 'running':
                return False
            if run.cancel.is_set():
                return True
            run.cancel.set()
            self.capacity.notify_all()
            if run.process:
                job_process.terminate(run.process, run.paused)
            run.paused = False
            return True

    def set_paused(self, tid, paused):
        with self.gate:
            run = self.running.get(tid)
            if not run or run.mode == 'consistency' or run.cancel.is_set() or not run.process or run.process.poll() is not None:
                return False
            if run.paused == paused:
                return True
            try:
                os.killpg(run.process.pid, signal.SIGSTOP if paused else signal.SIGCONT)
            except OSError:
                return False
            run.paused = paused
            return True

    def close(self):
        self.stopping.set()
        self.wake.set()
        with self.gate:
            self.capacity.notify_all()
            threads = [run.thread for run in self.running.values()]
            for tid in list(self.running):
                self.stop_task(tid)
        self.thread.join()
        for thread in threads:
            if thread:
                thread.join()
