"""Manual upstream checks. Keep confirmed versions, defaults and pending changes independent by module."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import time

import httpx

from . import baselines, upstream_eval, upstream_excel, upstream_perf


_REPO = 'Tencent/TokenHub-Vendor-Verifier'
_API = f'https://api.github.com/repos/{_REPO}'
_HEAD = f'{_API}/commits?sha=main&per_page=1'
_CN = timezone(timedelta(hours=8))
# The bundled versions predate time-of-day versioning. These are their git committer times.
_BUNDLED_TIMES = {
    '1e12ea1f70a591bdeda130b58bb40ed5d3f0a3c2': '2026-12-01T14:44:04+08:00',
    '2f6f484324af01b4908ab937b9b6d0f245821b2d': '2026-12-16T13:03:02+08:00',
}


class _NotFound(ValueError):
    pass


def _get(client, url, limit, deadline, *, file=False):
    if time.monotonic() > deadline:
        raise ValueError('访问腾讯上游超时，请稍后重试')
    headers = {'Accept': 'application/vnd.github.raw+json'} if file else {}
    with client.stream('GET', url, headers=headers) as response:
        if response.status_code == 429 or (response.status_code == 403 and
                                            response.headers.get('X-RateLimit-Remaining') == '0'):
            raise ValueError('GitHub 接口访问次数已达上限，请稍后手动重试')
        if response.status_code == 404:
            raise _NotFound('腾讯上游文件不存在，请核对仓库结构')
        if response.status_code != 200:
            raise ValueError(f'访问腾讯上游失败（HTTP {response.status_code}）')
        if response.headers.get('Content-Encoding', 'identity') != 'identity':
            raise ValueError('上游响应使用了不支持的编码')
        raw = bytearray()
        for chunk in response.iter_bytes():
            if len(raw) + len(chunk) > limit or time.monotonic() > deadline:
                raise ValueError('上游响应过大或请求超时')
            raw.extend(chunk)
        return bytes(raw)


def _head(text):
    try:
        commits = json.loads(text.decode('utf-8-sig'))
        sha = commits[0]['sha']
        date = datetime.fromisoformat(commits[0]['commit']['committer']['date'])
        if len(commits) != 1 or not re.fullmatch('[a-f0-9]{40}', sha) or date.tzinfo is None:
            raise ValueError
        return sha, date.astimezone(_CN)
    except (KeyError, IndexError, TypeError, ValueError, RecursionError, OverflowError, AttributeError):
        raise ValueError('无法校验上游提交和时间') from None


def _newer(sha, date, current):
    if sha == current['upstream']:
        return False
    published = current.get('committed_at') or _BUNDLED_TIMES.get(current['upstream'])
    if published:
        if date > datetime.fromisoformat(published):
            return True
    elif date.date().isoformat() > current['version'][:10]:
        # A date-only release cannot establish the order of commits on the same day.
        return True
    raise ValueError('上游提交早于当前版本或时间冲突，已保留当前基线')


def _content(client, sha, path, limit, deadline):
    # Stay on the same verified GitHub API host as the commit lookup.
    return _get(client, f'{_API}/contents/{path}?ref={sha}', limit, deadline, file=True)


def _read_file(client, sha, path, limit, deadline):
    # Tencent shipped both package names. Never mix commits or retry a malformed file.
    for root in ('thvv', 'tvv'):
        try:
            return _content(client, sha, f'{root}/{path}', limit, deadline), f'{root}/{path}'
        except _NotFound:
            if root == 'tvv':
                raise


def _primary(client, mode, sha, deadline):
    if mode == 'eval':
        readme = _content(client, sha, 'README.md', 1024 * 1024, deadline)
        models, rows = upstream_eval.parse_table(readme.decode('utf-8-sig'))
        return dict(models=models, rows=rows)
    raw, _ = _read_file(client, sha, 'perf/scripts/sla_eval.py', 256 * 1024, deadline)
    return dict(admission=upstream_perf.parse_table(raw.decode('utf-8-sig')))


def _audit(client, mode, sha, doc, deadline):
    path = 'eval/效果验收标准.xlsx' if mode == 'eval' else 'perf/性能验收标准.xlsx'
    try:
        raw, path = _read_file(client, sha, path, 1024 * 1024, deadline)
    except (httpx.HTTPError, OSError, ValueError):
        return dict(summary='Excel 下载失败，未完成辅助核验。可手动重新检查。', differences=[])
    try:
        audit = upstream_excel.audit(mode, raw, doc)
    except ValueError as exc:
        audit = dict(summary=str(exc), differences=[])
    return dict(audit, path=path, sha256=hashlib.sha256(raw).hexdigest())


def _fetch(mode, newest):
    deadline = time.monotonic() + 22
    with httpx.Client(timeout=httpx.Timeout(7, connect=5), trust_env=False, follow_redirects=False,
                      headers={'Accept-Encoding': 'identity'}) as client:
        sha, date = _head(_get(client, _HEAD, 256 * 1024, deadline))
        candidate = None
        if _newer(sha, date, newest):
            try:
                data = _primary(client, mode, sha, deadline)
            except upstream_perf.ExternalTable as exc:
                return sha, None, _audit(client, mode, sha, None, deadline), str(exc)
            field = 'rows' if mode == 'eval' else 'admission'
            if data[field] != newest[field]:
                candidate = dict(version=date.strftime('%Y-%m-%d_%H%M%S_') + sha[:8],
                                 committed_at=date.isoformat(), upstream=sha, **data)
        # Even a workbook-only change deserves a review, never a new baseline.
        return sha, candidate, _audit(client, mode, sha, candidate or newest, deadline), ''


def _candidate(raw, digest, newest):
    try:
        doc = json.loads(raw)
        if (baselines.digest(doc) == digest
                and _newer(doc['upstream'], datetime.fromisoformat(doc['committed_at']), newest)):
            return doc
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    return None


class OfficialUpdates:
    """The original eval tables remain readable. Only explicitly activated releases change defaults."""

    def __init__(self, directory: Path, mode: str):
        if mode not in ('eval', 'perf'):
            raise ValueError('无效的基线类型')
        self.mode = mode
        self._path = Path(directory) / 'state.sqlite'
        self._checking = threading.Lock()
        self._docs = f'{mode}_upstream_docs'
        self._status = f'{mode}_upstream_status'
        with closing(sqlite3.connect(self._path)) as db:
            db.executescript(f'''
                CREATE TABLE IF NOT EXISTS {self._docs}(
                    version TEXT PRIMARY KEY, sha TEXT UNIQUE NOT NULL, doc TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS {self._status}(
                    id INTEGER PRIMARY KEY CHECK (id=1), last_checked TEXT NOT NULL,
                    error TEXT NOT NULL, candidate TEXT, digest TEXT);
                CREATE TABLE IF NOT EXISTS upstream_state(
                    mode TEXT PRIMARY KEY, active_version TEXT, checked_sha TEXT,
                    excel TEXT, excel_digest TEXT, notice TEXT);
            ''')
            with db:
                db.execute('INSERT OR IGNORE INTO upstream_state(mode) VALUES (?)', (mode,))

    def _newest(self, db):
        row = db.execute(f'SELECT version, doc FROM {self._docs} ORDER BY version DESC LIMIT 1').fetchone()
        if row and row[0] > baselines.LATEST:
            return json.loads(row[1])
        return baselines.RELEASES[baselines.LATEST]

    def _active(self, db, newest):
        return db.execute('SELECT active_version FROM upstream_state WHERE mode=?',
                          (self.mode,)).fetchone()[0] or newest

    def _releases(self, db):
        rows = db.execute(f'SELECT version, doc FROM {self._docs} ORDER BY version DESC')
        return {v: json.loads(doc) for v, doc in rows}

    def catalog(self):
        with closing(sqlite3.connect(self._path)) as db:
            db.execute('BEGIN')
            docs = {**self._releases(db), **baselines.RELEASES}
            ordered = {v: docs[v] for v in sorted(docs, reverse=True)}
            current = self._active(db, next(iter(ordered)))
            if current not in ordered:
                raise ValueError('默认参考版本缺失，请核对上游版本记录')
            return ordered, current

    def status(self):
        with closing(sqlite3.connect(self._path)) as db:
            db.execute('BEGIN')
            newest = self._newest(db)
            row = db.execute(f'SELECT last_checked, error, candidate, digest FROM {self._status}').fetchone()
            checked, error, raw, digest = row or (None, '', None, None)
            sha, excel, notice = db.execute('SELECT checked_sha, excel, notice FROM upstream_state WHERE mode=?',
                                    (self.mode,)).fetchone()
            candidate = _candidate(raw, digest, newest) if raw else None
            if raw and not candidate:
                error = '上游候选版本已失效，请重新检查'
            return dict(last_checked=checked, error=error, candidate=candidate, checking=self._checking.locked(),
                        checked_sha=sha, excel=json.loads(excel) if excel else None, notice=notice or '',
                        current=self._active(db, newest['version']))

    def check(self):
        if not self._checking.acquire(blocking=False):
            return self.status()
        try:
            with closing(sqlite3.connect(self._path)) as db:
                newest = self._newest(db)
                error = notice = ''
                sha = candidate = excel = None
                try:
                    sha, candidate, excel, notice = _fetch(self.mode, newest)
                except httpx.TimeoutException:
                    error = '访问腾讯上游超时，请稍后重试'
                except (httpx.HTTPError, OSError, UnicodeError):
                    error = '无法读取腾讯上游，请检查网络后重试'
                except ValueError as exc:
                    error = str(exc)
                # No SQLite transaction during network or parsing.
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    if self._newest(db)['upstream'] == newest['upstream']:
                        last = db.execute('SELECT excel_digest FROM upstream_state WHERE mode=?',
                                          (self.mode,)).fetchone()[0]
                        digest = excel.get('sha256') if excel else None
                        if excel:
                            excel['changed'] = digest != last if digest and last else None
                        db.execute(f'INSERT OR REPLACE INTO {self._status} VALUES (1,?,?,?,?)',
                                   (datetime.now(timezone.utc).isoformat(), error,
                                    json.dumps(candidate) if candidate else None,
                                    baselines.digest(candidate) if candidate else None))
                        db.execute('UPDATE upstream_state SET checked_sha=?, excel=?, excel_digest=?, notice=? WHERE mode=?',
                                   (sha, json.dumps(excel) if excel else None, digest or last, notice, self.mode))
        finally:
            self._checking.release()
        return self.status()

    def activate(self, version, current):
        return self._enable(current, version=version)

    def confirm(self, sha, current=None):
        return self._enable(current, sha=sha)

    def _enable(self, current, *, sha=None, version=None):
        if not self._checking.acquire(blocking=False):
            raise ValueError('正在检查上游，请稍后重试')
        try:
            with closing(sqlite3.connect(self._path)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                newest = self._newest(db)
                if current is not None and current != self._active(db, newest['version']):
                    raise ValueError('默认版本已更改，请刷新后重新确认')
                if sha:
                    row = db.execute(f'SELECT candidate, digest FROM {self._status}').fetchone()
                    doc = _candidate(*row, newest) if row and row[0] else None
                    if not doc or doc['upstream'] != sha:
                        raise ValueError('候选版本已变化或不存在，请重新检查上游')
                    db.execute(f'INSERT INTO {self._docs} VALUES(?,?,?)', (doc['version'], sha, row[0]))
                    db.execute(f'UPDATE {self._status} SET candidate=NULL, digest=NULL')
                else:
                    doc = baselines.release(version, {**self._releases(db), **baselines.RELEASES})
                db.execute('UPDATE upstream_state SET active_version=? WHERE mode=?', (doc['version'], self.mode))
                return doc
        finally:
            self._checking.release()
