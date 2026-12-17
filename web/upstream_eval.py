"""Check Tencent's public score table and stage immutable, opt-in eval releases."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
import time

import httpx

from . import baselines


_REPO = 'Tencent/TokenHub-Vendor-Verifier'
_HEAD = f'https://api.github.com/repos/{_REPO}/commits?sha=main&per_page=1'
_RAW = f'https://raw.githubusercontent.com/{_REPO}'
_CN = timezone(timedelta(hours=8))
# The bundled versions predate time-of-day versioning. These are their git committer times.
_BUNDLED_TIMES = {
    '1e12ea1f70a591bdeda130b58bb40ed5d3f0a3c2': '2026-12-01T14:44:04+08:00',
    '2f6f484324af01b4908ab937b9b6d0f245821b2d': '2026-12-16T13:03:02+08:00',
}


def _get(client, url, limit, deadline):
    with client.stream('GET', url) as response:
        if response.status_code != 200:
            raise ValueError(f'访问腾讯上游失败（HTTP {response.status_code}）')
        if response.headers.get('Content-Encoding', 'identity') != 'identity':
            raise ValueError('上游响应使用了不支持的编码')
        raw = bytearray()
        for chunk in response.iter_bytes():
            if len(raw) + len(chunk) > limit or time.monotonic() > deadline:
                raise ValueError('上游响应过大或请求超时')
            raw.extend(chunk)
        return raw.decode('utf-8-sig')


def _head(text):
    try:
        commits = json.loads(text)
        sha = commits[0]['sha']
        date = datetime.fromisoformat(commits[0]['commit']['committer']['date'])
        if len(commits) != 1 or not re.fullmatch('[a-f0-9]{40}', sha) or date.tzinfo is None:
            raise ValueError
        return sha, date.astimezone(_CN)
    except (KeyError, IndexError, TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError('无法校验上游提交和时间') from None


def _parse_table(readme):
    """Only map labels with known benchmark semantics. Never infer IDs by position."""
    sections = re.split(r'(?m)^##[ \t]+效果验收标准[ \t]*$', readme.replace('\r\n', '\n'))
    if len(sections) != 2:
        raise ValueError('找不到唯一的效果验收标准章节')
    section = re.split(r'(?m)^#{1,2}[ \t]', sections[1], maxsplit=1)[0]
    lines = [line.strip() for line in section.splitlines() if line.strip().startswith('|')]
    known = {r['dataset']: r['dataset_id'] for r in baselines.RELEASES[baselines.LATEST]['rows']}
    if len(lines) != len(known) + 2 or not all(line.endswith('|') for line in lines):
        raise ValueError('效果基线表不完整或数据集已变更，请核对上游格式')
    header, separator, *rows = [[s.strip() for s in line[1:-1].split('|')] for line in lines]
    models = header[1:]
    if (not 1 <= len(models) <= 128 or header[0] != '数据集' or len(separator) != len(header)
            or not all(re.fullmatch(':?-{3,}:?', s) for s in separator)
            or len({m.casefold() for m in models}) != len(models)
            or not all(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_./+-]{0,127}', m) for m in models)):
        raise ValueError('效果基线表头无效或含有重复模型')
    by_dataset = {}
    for name, *cells in rows:
        if name not in known or name in by_dataset or len(cells) != len(models):
            raise ValueError('上游数据集名称、列数或唯一性校验失败')
        scores = {}
        for model, cell in zip(models, cells):
            if cell == '-':
                continue
            if not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,6})?', cell) or float(cell) > 100:
                raise ValueError('上游成绩超出 0 至 100 范围或格式异常')
            scores[model] = float(cell)
        if not scores:
            raise ValueError('上游存在没有成绩的数据集')
        by_dataset[name] = dict(dataset=name, dataset_id=known[name], scores=scores)
    if {m for r in by_dataset.values() for m in r['scores']} != set(models):
        raise ValueError('上游存在没有成绩的模型')
    return models, [by_dataset[name] for name in known]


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


def _fetch(current):
    deadline = time.monotonic() + 18
    with httpx.Client(timeout=httpx.Timeout(7, connect=5), trust_env=False, follow_redirects=False,
                      headers={'Accept-Encoding': 'identity'}) as client:
        sha, date = _head(_get(client, _HEAD, 256 * 1024, deadline))
        if not _newer(sha, date, current):
            return None
        readme = _get(client, f'{_RAW}/{sha}/README.md', 1024 * 1024, deadline)
    models, rows = _parse_table(readme)
    if rows == current['rows']:
        return None
    return dict(version=date.strftime('%Y-%m-%d_%H%M%S_') + sha[:8], committed_at=date.isoformat(),
                upstream=sha, models=models, rows=rows)


def _candidate(raw, digest, current):
    try:
        doc = json.loads(raw)
        if (baselines.digest(doc) == digest
                and _newer(doc['upstream'], datetime.fromisoformat(doc['committed_at']), current)):
            return doc
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    return None


class EvalUpdates:
    """Use the same SQLite backup boundary as the console, outside user baseline rollbacks."""

    def __init__(self, directory: Path):
        self._path = Path(directory) / 'state.sqlite'
        self._checking = threading.Lock()
        with closing(sqlite3.connect(self._path)) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS eval_upstream_docs(
                    version TEXT PRIMARY KEY, sha TEXT UNIQUE NOT NULL, doc TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS eval_upstream_status(
                    id INTEGER PRIMARY KEY CHECK (id=1), last_checked TEXT NOT NULL,
                    error TEXT NOT NULL, candidate TEXT, digest TEXT);
            ''')

    def releases(self):
        with closing(sqlite3.connect(self._path)) as db:
            rows = db.execute('SELECT version, doc FROM eval_upstream_docs ORDER BY version DESC')
            return {v: json.loads(doc) for v, doc in rows}

    @staticmethod
    def _current(db):
        row = db.execute('SELECT version, doc FROM eval_upstream_docs ORDER BY version DESC LIMIT 1').fetchone()
        if row and row[0] > baselines.LATEST:
            return json.loads(row[1])
        return baselines.RELEASES[baselines.LATEST]

    def status(self):
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute('SELECT last_checked, error, candidate, digest FROM eval_upstream_status').fetchone()
            checked, error, raw, digest = row or (None, '', None, None)
            candidate = _candidate(raw, digest, self._current(db)) if raw else None
            if raw and not candidate:
                error = '上游候选版本已失效，请重新检查'
            return dict(last_checked=checked, error=error, candidate=candidate, checking=self._checking.locked())

    def due(self):
        status = self.status()
        checked = status['last_checked']
        cutoff = datetime.now(timezone.utc) - timedelta(days=1)
        return not status['checking'] and (not checked or datetime.fromisoformat(checked) <= cutoff)

    def check(self):
        if not self._checking.acquire(blocking=False):
            return self.status()
        try:
            with closing(sqlite3.connect(self._path)) as db:
                current = self._current(db)
                error, candidate = '', None
                try:
                    candidate = _fetch(current)
                except httpx.TimeoutException:
                    error = '访问腾讯上游超时，请稍后重试'
                except (httpx.HTTPError, OSError, UnicodeError):
                    error = '无法读取腾讯上游，请检查网络后重试'
                except ValueError as exc:
                    error = str(exc)
                # No SQLite write lock is held during the network calls.
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    if self._current(db)['upstream'] == current['upstream']:
                        db.execute('INSERT OR REPLACE INTO eval_upstream_status VALUES (1,?,?,?,?)',
                                   (datetime.now(timezone.utc).isoformat(), error,
                                    json.dumps(candidate) if candidate else None,
                                    baselines.digest(candidate) if candidate else None))
        finally:
            self._checking.release()
        return self.status()

    def confirm(self, sha):
        if not self._checking.acquire(blocking=False):
            raise ValueError('正在检查上游，请稍后重试')
        try:
            with closing(sqlite3.connect(self._path)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT candidate, digest FROM eval_upstream_status').fetchone()
                doc = _candidate(*row, self._current(db)) if row and row[0] else None
                if not doc or doc['upstream'] != sha:
                    raise ValueError('候选版本已变化或不存在，请重新检查上游')
                db.execute('INSERT INTO eval_upstream_docs VALUES(?,?,?)', (doc['version'], sha, row[0]))
                db.execute('UPDATE eval_upstream_status SET candidate=NULL, digest=NULL')
                return doc
        finally:
            self._checking.release()
