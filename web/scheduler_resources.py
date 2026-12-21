"""Lightweight admission checks and per-task process-group accounting.

Sample from the scheduler thread, never the HTTP request path. No subprocess
is required on Linux, and no sample can change a running task's parameters.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from . import system_stats


_GIB = 1024 ** 3
_PROC = Path('/proc')
_CGROUP = Path('/sys/fs/cgroup')


def _cgroups():
    """Walk visible cgroup v2 ancestors; systemd may limit a parent slice."""
    if not sys.platform.startswith('linux'):
        return
    for line in system_stats._read(_PROC / 'self/cgroup').splitlines():
        if line.startswith('0::'):
            yield _CGROUP
            group = _CGROUP
            path = Path(line[3:])
            if not path.is_absolute() or '..' in path.parts:
                return
            for part in path.parts[1:]:
                group /= part
                yield group
            return


def _field(path, name):
    for line in system_stats._read(path).splitlines():
        key, _, value = line.partition(' ')
        if key == name and value.isdigit():
            return int(value)
    return None


def _limits(groups):
    """Return (usage counters, RAM pressure) from finite controller limits."""
    cpu, memory = {}, []
    for path in groups:
        maximum = system_stats._read(path / 'memory.max').strip()
        if maximum.isdigit() and int(maximum):
            current = system_stats._read(path / 'memory.current').strip()
            if current.isdigit():
                # Drop reclaimable file cache, as in the container working set.
                inactive = _field(path / 'memory.stat', 'inactive_file') or 0
                memory.append(max(0, int(current) - inactive) * 100 / int(maximum))
        quota = system_stats._read(path / 'cpu.max').split()
        if len(quota) == 2 and all(v.isdigit() and int(v) for v in quota):
            used = _field(path / 'cpu.stat', 'usage_usec')
            if used is not None:
                cpu[(path, *quota)] = used, int(quota[0]) / int(quota[1])
    return cpu, memory


class ResourceGuard:
    """Latch each pressure source separately until it reaches its low watermark."""

    def __init__(self, data_dir):
        self.directory = Path(data_dir)
        self.groups = tuple(_cgroups())
        self._last_ticks = None
        self._last_usage = {}
        self._last_time = None
        self._hot_since = None
        self._blocked = {}

    def _measure(self, now):
        usage, memory = _limits(self.groups)
        cpu = []
        try:
            ticks = system_stats._parse_stat().get('cpu')
        except (OSError, ValueError, IndexError):
            ticks = None
        if ticks and self._last_ticks:
            idle = ticks[0] - self._last_ticks[0]
            total = ticks[1] - self._last_ticks[1]
            if total > 0 and 0 <= idle <= total:
                cpu.append((total - idle) * 100 / total)
        self._last_ticks = ticks
        if self._last_time is not None and now > self._last_time:
            elapsed_us = (now - self._last_time) * 1_000_000
            for key, (used, cores) in usage.items():
                if key in self._last_usage:
                    delta = used - self._last_usage[key][0]
                    if delta >= 0:
                        cpu.append(delta * 100 / (cores * elapsed_us))
        self._last_time, self._last_usage = now, usage
        try:
            ram = system_stats.memory_info()
            total = ram['total']
            if total > 0 and 0 <= ram['available'] <= total:
                memory.append((total - ram['available']) * 100 / total)
        except (OSError, ValueError, KeyError):
            pass
        try:
            tasks = self.directory / 'tasks'
            free = shutil.disk_usage(tasks if tasks.is_dir() else self.directory).free / _GIB
        except OSError:
            free = None
        return max(cpu, default=None), max(memory, default=None), free

    def sample(self) -> str:
        """Return an empty string when the head of the queue may start."""
        now = time.monotonic()
        interval_start = self._last_time
        cpu, memory, free = self._measure(now)
        if cpu is None or cpu < 85:
            self._hot_since = None
        elif self._hot_since is None:
            # The first high reading already covers the preceding sample
            # interval. Count it before considering the next 30-second launch.
            self._hot_since = interval_start if interval_start is not None else now
        if cpu is not None and cpu <= 70:
            self._blocked.pop('cpu', None)
        elif self._hot_since is not None and now - self._hot_since >= 30:
            self._blocked['cpu'] = 'CPU 持续高负载，降至 70% 后恢复'
        if memory is not None:
            if memory >= 85:
                self._blocked['memory'] = '内存使用率过高，降至 75% 后恢复'
            elif memory <= 75:
                self._blocked.pop('memory', None)
        if free is not None:
            if free <= 20:
                self._blocked['disk'] = '任务磁盘空间不足，剩余 30 GiB 后恢复'
            elif free >= 30:
                self._blocked.pop('disk', None)
        return '，'.join(self._blocked.values())


def _linux_processes(groups):
    """Read only stat counters, never command lines or process environments."""
    hz, page = os.sysconf('SC_CLK_TCK'), os.sysconf('SC_PAGE_SIZE')
    for path in _PROC.iterdir():
        if not path.name.isdigit():
            continue
        try:
            # comm may contain spaces, parentheses or non-UTF8 bytes.
            fields = (path / 'stat').read_bytes().rsplit(b')', 1)[1].split()
            pgid = int(fields[2])
            if pgid in groups:
                key = (pgid, path.name, fields[19])  # include birth time for PID reuse
                seconds = (int(fields[11]) + int(fields[12])) / hz
                yield key, seconds, max(0, int(fields[21])) * page
        except (OSError, ValueError, IndexError):
            continue  # exited during the scan


def _darwin_processes(groups):
    result = subprocess.run(['/bin/ps', '-axo', 'pgid=,pcpu=,rss='], capture_output=True,
                            text=True, timeout=2, env={'LC_ALL': 'C'})
    for line in result.stdout.splitlines():
        try:
            pgid, cpu, rss = line.split()
            if int(pgid) in groups:
                yield int(pgid), float(cpu), int(rss) * 1024
        except ValueError:
            continue


class ProcessSampler:
    """Measure RSS and CPU (one fully occupied core = 100%) per process group."""

    def __init__(self):
        self._last = {}
        self._time = None

    def _linux(self, groups, now):
        elapsed = now - self._time if self._time is not None else 0
        counters = {}
        for key, seconds, rss in _linux_processes(groups):
            counters[key] = seconds
            delta = seconds - self._last.get(key, seconds)
            yield key[0], max(0, delta) * 100 / elapsed if elapsed > 0 else 0.0, rss
        self._last, self._time = counters, now

    def sample(self, tasks: dict[str, int]) -> dict:
        if not tasks:
            self._last, self._time = {}, None
            return {}
        groups = {pgid: task_id for task_id, pgid in tasks.items() if pgid and pgid > 0}
        result = {}
        try:
            rows = (_darwin_processes(groups) if sys.platform == 'darwin'
                    else self._linux(groups, time.monotonic()))
            for pgid, cpu, rss in rows:
                row = result.setdefault(groups[pgid], {'cpu_percent': 0.0, 'rss_bytes': 0})
                row['cpu_percent'] += cpu
                row['rss_bytes'] += rss
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return {}
        for row in result.values():
            row['cpu_percent'] = round(row['cpu_percent'], 1)
        return result
