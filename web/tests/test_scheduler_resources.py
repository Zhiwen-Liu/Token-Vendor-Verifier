"""Deterministic scheduler pressure and per-task accounting tests."""
from types import SimpleNamespace

from web import scheduler_resources as resources, system_stats


def _clock(monkeypatch):
    clock = SimpleNamespace(now=0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(resources, 'time', clock)
    return clock


def _platform(monkeypatch, name):
    for module in (resources, system_stats):
        monkeypatch.setattr(module, 'sys', SimpleNamespace(platform=name))


def test_cpu_requires_sustained_pressure_and_recovery(tmp_path, monkeypatch):
    guard = resources.ResourceGuard(tmp_path)
    clock = _clock(monkeypatch)

    def check(at, cpu):
        clock.now = at
        monkeypatch.setattr(guard, '_measure', lambda now: (cpu, None, None))
        return guard.sample()

    assert not check(0, 85)
    assert not check(29, 100)
    assert not check(30, 84)
    assert not check(35, 85)
    assert not check(64, 90)
    assert 'CPU' in check(65, 85)
    assert 'CPU' in check(70, 71)
    assert 'CPU' in check(75, None)
    assert not check(80, 70)
    assert not check(85, 88)


def test_memory_and_disk_independent_hysteresis(tmp_path, monkeypatch):
    tasks = tmp_path / 'tasks'
    tasks.mkdir()
    guard = resources.ResourceGuard(tmp_path)
    guard.groups = ()
    ram = {'total': 1000, 'available': 151, 'used': 999}
    disk = SimpleNamespace(free=21 * 1024**3)

    def usage(path):
        assert path == tasks
        return disk

    monkeypatch.setattr(resources.shutil, 'disk_usage', usage)
    monkeypatch.setattr(system_stats, 'memory_info', lambda: ram)
    monkeypatch.setattr(system_stats, '_parse_stat', lambda: {})
    assert not guard.sample()
    ram['available'] = 150
    disk.free = 20 * 1024**3
    message = guard.sample()
    assert '内存' in message and '磁盘' in message
    ram['available'] = 249
    disk.free = 30 * 1024**3 - 1
    assert guard.sample() == message
    ram['available'] = 250
    message = guard.sample()
    assert '内存' not in message and '磁盘' in message
    disk.free = 30 * 1024**3
    assert not guard.sample()


def test_missing_or_malformed_host_metrics_do_not_prevent_start(tmp_path, monkeypatch):
    _platform(monkeypatch, 'linux')
    monkeypatch.setattr(system_stats, '_read', lambda path: 'cpu 0\n' if str(path) == '/proc/stat' else '')
    guard = resources.ResourceGuard(tmp_path / 'absent')
    assert not guard.sample()
    assert not guard.sample()


def test_quota_and_reclaimable_cache_in_systemd_parent_slice(tmp_path, monkeypatch):
    _platform(monkeypatch, 'linux')
    clock = _clock(monkeypatch)
    proc = tmp_path / 'proc'
    proc.joinpath('self').mkdir(parents=True)
    proc.joinpath('self/cgroup').write_text('0::/user.slice/tvv.service\n')
    hierarchy = tmp_path / 'cgroup'
    parent = hierarchy / 'user.slice'
    service = parent / 'tvv.service'
    service.mkdir(parents=True)
    monkeypatch.setattr(resources, '_PROC', proc)
    monkeypatch.setattr(resources, '_CGROUP', hierarchy)
    monkeypatch.setattr(resources.shutil, 'disk_usage', lambda _: SimpleNamespace(free=40 * 1024**3))
    monkeypatch.setattr(system_stats, 'memory_info', lambda: {'total': 1000, 'available': 900})
    # 10% host CPU, but the parent slice has half a CPU of time.
    monkeypatch.setattr(system_stats, '_parse_stat', lambda: {'cpu': (9 * clock.now, 10 * clock.now)})
    (parent / 'cpu.max').write_text('50000 100000\n')
    (parent / 'memory.max').write_text('1000\n')
    (parent / 'memory.current').write_text('900\n')
    (parent / 'memory.stat').write_text('inactive_file 200\n')
    (service / 'memory.max').write_text('max\n')
    (service / 'cpu.max').write_text('max 100000\n')
    guard = resources.ResourceGuard(tmp_path)
    for t in range(0, 30, 5):
        clock.now = t
        (parent / 'cpu.stat').write_text(f'usage_usec {t * 425000}\n')
        assert not guard.sample()
    clock.now = 30
    (parent / 'cpu.stat').write_text('usage_usec 12750000\n')
    (parent / 'memory.stat').write_text('inactive_file 50\n')
    message = guard.sample()
    assert 'CPU' in message and '内存' in message
    clock.now = 35
    (parent / 'cpu.stat').write_text('usage_usec 14500000\n')
    (parent / 'memory.stat').write_text('inactive_file 150\n')
    assert not guard.sample()


def test_host_cpu_and_memavailable_from_proc(tmp_path, monkeypatch):
    _platform(monkeypatch, 'linux')
    details = {'/proc/stat': 'cpu 25 0 15 50 10 0 0 0\n',
               '/proc/meminfo': 'MemTotal: 1000 kB\nMemFree: 50 kB\nMemAvailable: 400 kB\n'}
    monkeypatch.setattr(system_stats, '_read', lambda path: details.get(str(path), ''))
    guard = resources.ResourceGuard(tmp_path)
    assert guard._measure(0)[:2] == (None, 60)
    details['/proc/stat'] = 'cpu 85 0 40 60 15 0 0 0\n'
    assert guard._measure(5)[:2] == (85, 60)
    # Counter reset must not be interpreted as CPU overload.
    details['/proc/stat'] = 'cpu 10 0 0 5 0 0 0 0\n'
    assert guard._measure(10)[:2] == (None, 60)


def test_linux_task_metrics_keep_process_groups_and_pid_reuse_separate(tmp_path, monkeypatch):
    _platform(monkeypatch, 'linux')
    clock = _clock(monkeypatch)
    monkeypatch.setattr(resources, '_PROC', tmp_path)
    hz = resources.os.sysconf('SC_CLK_TCK')
    page = resources.os.sysconf('SC_PAGE_SIZE')

    def process(pid, group, ticks, pages, birth=1):
        folder = tmp_path / str(pid)
        folder.mkdir(exist_ok=True)
        stat = [0] * 22
        stat[0], stat[2], stat[11], stat[12], stat[19], stat[21] = 'S', group, ticks, hz, birth, pages
        (folder / 'stat').write_text(f'{pid} (name with ) spaces) ' + ' '.join(map(str, stat)))

    (tmp_path / '98').mkdir()
    (tmp_path / '99').mkdir()
    (tmp_path / '99/stat').write_text('incomplete')
    process(100, 100, 0, 10)
    process(101, 100, 0, 20)
    process(200, 200, hz, 40)
    process(300, 300, 0, 10000)
    groups = {'a': 100, 'b': 200, 'absent': 400}
    sampler = resources.ProcessSampler()
    first = sampler.sample(groups)
    assert first == {'a': {'cpu_percent': 0.0, 'rss_bytes': 30 * page},
                     'b': {'cpu_percent': 0.0, 'rss_bytes': 40 * page}}
    clock.now += 5
    process(100, 100, 5 * hz, 11)
    process(101, 100, 3 * hz, 20)
    process(200, 200, 2 * hz, 41)
    assert sampler.sample(groups) == {'a': {'cpu_percent': 160.0, 'rss_bytes': 31 * page},
                                      'b': {'cpu_percent': 20.0, 'rss_bytes': 41 * page}}
    clock.now += 5
    process(100, 100, 99 * hz, 40, birth=2)
    (tmp_path / '101/stat').unlink()
    assert sampler.sample({'c': 100}) == {'c': {'cpu_percent': 0.0, 'rss_bytes': 40 * page}}
    assert sampler.sample({}) == {}
    assert not sampler._last


def test_darwin_metrics_use_mach_and_one_ps_sample(monkeypatch):
    _platform(monkeypatch, 'darwin')
    ticks = {2: [10, 20, 30, 40], 3: [20, 10, 60, 10]}
    monkeypatch.setattr(system_stats, '_mach_stats', ticks.get)
    monkeypatch.setattr(system_stats.os, 'sysconf', {'SC_PAGE_SIZE': 4096, 'SC_PHYS_PAGES': 100}.get)
    assert system_stats._parse_stat() == {'cpu': (60, 100)}
    assert system_stats.memory_info()['available'] == 40 * 4096
    invocations = []

    def ps(cmd, **kwargs):
        invocations.append(cmd)
        assert 'pgid=,pcpu=,rss=' in cmd
        return SimpleNamespace(stdout='  12   0.0   100\n 12  35.2  20\nheader\n 15  85.0  30\n')

    monkeypatch.setattr(resources.subprocess, 'run', ps)
    sampler = resources.ProcessSampler()
    assert sampler.sample({'a': 12, 'b': 15}) == {
        'a': {'cpu_percent': 35.2, 'rss_bytes': 120 * 1024},
        'b': {'cpu_percent': 85.0, 'rss_bytes': 30 * 1024}}
    assert len(invocations) == 1
