"""Terminate only the process group belonging to a particular TVV workspace."""
import json
import os
from pathlib import Path
import secrets
import signal
from subprocess import Popen
import sys
import tempfile
import threading
import time


_TOKEN = 'TVV_TASK_INSTANCE'
_PROC = Path('/proc')
_GRACE = 8
_LOCK = threading.Lock()


def _save(folder, data):
    stream = tempfile.NamedTemporaryFile(mode='w', dir=folder, delete=False)
    try:
        with stream:
            json.dump(data, stream)
        Path(stream.name).replace(folder / 'process.json')
    finally:
        Path(stream.name).unlink(missing_ok=True)


def _check_folder(folder):
    if folder.parent.is_symlink() or folder.is_symlink() or (folder / 'work').is_symlink():
        raise RuntimeError('任务工作目录路径无效')


def prepare(folder, env):
    """Persist a marker before Popen, including the crash window before remember()."""
    _check_folder(folder)
    env[_TOKEN] = secrets.token_hex(24)
    _save(folder, {'instance': env[_TOKEN], 'task_id': folder.name})


def _start_identity(pid):
    """Use OS birth time, never a recycled PID by itself."""
    try:
        if sys.platform == 'darwin':
            import ctypes
            # PROC_PIDTBSDINFO ends with the launch timestamp in seconds and
            # microseconds. Do not rely on ps' second-resolution lstart field.
            lib = ctypes.CDLL('/usr/lib/libproc.dylib')
            info = (ctypes.c_uint64 * 17)()
            size = ctypes.sizeof(info)
            if lib.proc_pidinfo(pid, 3, 0, info, size) != size:
                return ''
            return f'{info[-2]}:{info[-1]}'
        boot = (_PROC / 'sys/kernel/random/boot_id').read_text().strip()
        fields = (_PROC / str(pid) / 'stat').read_bytes().rsplit(b')', 1)[1].split()
        if boot and fields[0] != b'Z':
            return f'{boot}:{int(fields[19])}'
    except (OSError, IndexError, ValueError, AttributeError):
        pass
    return ''


def _valid(pgid):
    return type(pgid) is int and 1 < pgid < 2**31 and pgid != os.getpgrp()


def _group_exists(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _members(pgid=None):
    """Only live processes in their own session's main group qualify."""
    for entry in _PROC.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / 'stat').read_bytes().rsplit(b')', 1)[1].split()
            group = int(fields[2])
            if (pgid is None or pgid == group) and fields[0] != b'Z' and group == int(fields[3]) and _valid(group):
                yield entry, group
        except (OSError, ValueError, IndexError):
            continue


def _marked_groups(folder, doc):
    """Prove ownership of orphaned Linux workers from the inherited marker.

    A matching working directory alone could also belong to an unrelated
    interactive shell. Never use it as permission to signal that process.
    """
    marker = doc.get('instance')
    if ('pgid' in doc and not _valid(doc['pgid'])) or not (_PROC / 'self/stat').exists():
        return set()
    if not isinstance(marker, str) or len(marker) != 48:
        return set()
    needle = f'{_TOKEN}={marker}'.encode()
    work = (folder / 'work').resolve()
    groups = set()
    for entry, group in _members(doc.get('pgid')):
        try:
            # If the crash preceded remember(), narrow the search to the
            # workspace. With a saved PGID, children may have changed cwd.
            if 'pgid' not in doc and not (entry / 'cwd').readlink().is_relative_to(work):
                continue
            if needle in (entry / 'environ').read_bytes().split(b'\0'):
                groups.add(group)
        except OSError:
            continue
    return groups


def _live(pgid, identity):
    """Once verified, follow the group past leader exit but never PID reuse."""
    if not _group_exists(pgid):
        return False
    try:
        if os.getpgid(pgid) != pgid or os.getsid(pgid) != pgid:
            return False
        current = _start_identity(pgid)
        if current:
            return current == identity
    except ProcessLookupError:
        pass
    # killpg(0) may still see an unreaped zombie. It cannot run or hold pipes.
    if (_PROC / 'self/stat').exists():
        return next(_members(pgid), None) is not None
    return True


def _signal(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass


def _finish(pgid, identity, paused):
    for sig, timeout in ((signal.SIGTERM, _GRACE), (signal.SIGKILL, 2)):
        if not _live(pgid, identity):
            return
        if sig == signal.SIGTERM and paused:
            _signal(pgid, signal.SIGCONT)
        _signal(pgid, sig)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not _live(pgid, identity):
                return
            time.sleep(.05)
    if _live(pgid, identity):
        raise RuntimeError('原测试进程仍在运行，无法安全恢复调度')


def remember(folder, proc):
    pid = getattr(proc, 'pid', None)
    if not _valid(pid):
        return
    try:
        if os.getpgid(pid) != pid or os.getsid(pid) != pid:
            return
    except ProcessLookupError:
        pass  # Fast leader exit can leave a worker holding stdout.
    proc._tvv_identity = _start_identity(pid)
    path = folder / 'process.json'
    data = json.loads(path.read_text()) if path.is_file() else {}
    _save(folder, dict(data, pgid=pid, identity=proc._tvv_identity))

    def reap():
        # Reading proc.stdout in the task thread can block before proc.wait()
        # if a descendant inherited the pipe. Reap the leader independently.
        proc.wait()
        if _group_exists(pid):
            terminate(proc)

    threading.Thread(target=reap, name='tvv-reap', daemon=True).start()


def terminate(proc, paused=False):
    """Start one asynchronous shutdown per group, also when the leader exited."""
    pid = getattr(proc, 'pid', None)
    if not _valid(pid) or not isinstance(proc, Popen):
        return
    with _LOCK:
        if hasattr(proc, '_tvv_cleanup'):
            return
        identity = getattr(proc, '_tvv_identity', '')
        if not identity and proc.poll() is None:
            identity = _start_identity(pid)

        def stop():
            try:
                _finish(pid, identity, paused)
            except Exception as exc:
                proc._tvv_error = exc

        proc._tvv_cleanup = threading.Thread(target=stop, name='tvv-terminate', daemon=True)
        proc._tvv_cleanup.start()


def ensure_exited(proc):
    """Called after wait(). The normal, empty-group path returns immediately."""
    pid = getattr(proc, 'pid', None)
    if not _valid(pid) or not isinstance(proc, Popen):
        return
    if _group_exists(pid):
        terminate(proc)
    with _LOCK:
        thread = getattr(proc, '_tvv_cleanup', None)
    if thread:
        thread.join()
        if hasattr(proc, '_tvv_error'):
            raise proc._tvv_error


def recover(folder):
    path = folder / 'process.json'
    if not path.exists():
        return
    _check_folder(folder)
    if path.is_symlink():
        raise RuntimeError('原任务进程记录路径无效')
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict) or doc.get('task_id', folder.name) != folder.name:
        raise RuntimeError('原任务进程记录与任务不匹配')
    pgid, identity = doc.get('pgid'), doc.get('identity')
    current = _start_identity(pgid) if _valid(pgid) else ''
    if current and current == identity:
        groups = {pgid}
    elif current and identity:
        groups = set()  # A new session has reused the old leader's PID.
    else:
        groups = _marked_groups(folder, doc)
    for group in groups:
        _finish(group, identity or _start_identity(group), paused=True)
    path.unlink(missing_ok=True)
