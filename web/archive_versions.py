"""Immutable pre-change versions. Unmodified evidence files share inodes.

All callers hold the archive lock. Evidence is always replaced, never edited in
place. A pending marker allows interrupted multi-file writes to roll back.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import uuid

from tvv.consistency.runner import save


BINDINGS = ('object_id', 'object_name', 'url', 'anthropic_url', 'model', 'provider_name', 'channel')


def bind(store, archive_id, row):
    cols = ', '.join(f'{key}=?' for key in BINDINGS)
    store.execute(f'UPDATE interface_archives SET {cols}, updated=? WHERE id=?',
                  (*(row[key] for key in BINDINGS), datetime.now(timezone.utc).isoformat(), archive_id))


def get(root, version_id):
    if not re.fullmatch('[a-f0-9]{32}', version_id):
        raise ValueError('无效的存档版本')
    path = root / 'versions' / version_id
    if not (path / 'version.json').is_file():
        raise ValueError('存档版本不存在')
    return path, json.loads((path / 'version.json').read_text())


def _version_files(root):
    return (p for p in (root / 'versions').glob('*/version.json') if not (p.parent / 'pending').exists())


def versions(root):
    return sorted((json.loads(p.read_text()) for p in _version_files(root)), key=lambda r: r['created'], reverse=True)


def version_count(root, current_index):
    """Count the current and saved evidence sets, excluding empty pre-write snapshots."""
    count = int(bool(current_index))
    for path in _version_files(root):
        try:
            meta = json.loads(path.read_text())
        except (OSError, ValueError):
            # A damaged old version must not hide the whole archive list.
            continue
        if isinstance(meta, dict) and isinstance(meta.get('count'), int) and meta['count'] > 0:
            count += 1
    return count


def _copy(src, dst):
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def checkout(store, root, snapshot, meta):
    # Replace files one at a time. If interrupted, recovery repeats this operation.
    cases = root / 'cases'
    cases.mkdir(exist_ok=True)
    for src in (snapshot / 'cases').glob('*.json'):
        temp = cases / (src.name + '.restore')
        temp.unlink(missing_ok=True)
        if (cases / src.name).exists() and src.samefile(cases / src.name):
            continue
        _copy(src, temp)
        temp.replace(cases / src.name)
    for cur in cases.glob('*.json'):
        if not (snapshot / 'cases' / cur.name).exists():
            cur.unlink()
    save(root / 'index.json', json.loads((snapshot / 'index.json').read_text()))
    bind(store, root.name, meta['binding'])


def recover(store):
    base = store.directory / 'interface-archives'
    for marker in base.glob('*/versions/*/pending'):
        path = marker.parent
        checkout(store, path.parents[1], path, json.loads((path / 'version.json').read_text()))
        shutil.rmtree(path)


@contextmanager
def before_change(store, root: Path, row, index, changed, action):
    vid = uuid.uuid4().hex
    path = root / 'versions' / vid
    meta = dict(id=vid, created=datetime.now(timezone.utc).isoformat(), action=action,
                changed=sorted(changed), count=len(index), binding={k: row[k] for k in BINDINGS})
    try:
        shutil.copytree(root / 'cases', path / 'cases', copy_function=_copy)
        save(path / 'index.json', {'cases': index})
        save(path / 'version.json', meta)
        (path / 'pending').touch()
    except Exception:
        shutil.rmtree(path, ignore_errors=True)
        raise
    try:
        yield
        (path / 'pending').unlink()
    except Exception:
        checkout(store, root, path, meta)
        shutil.rmtree(path)
        raise
