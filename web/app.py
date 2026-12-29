from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
import copy
from datetime import datetime, timedelta, timezone
import fcntl
import html
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tarfile
import threading
import uuid
import zipfile

from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from typing import Literal

from . import compare_eval, compare_perf, comparisons, connectivity, engine, interface, interface_archives, interface_view, measurements
from .auth import Auth, COOKIE, SESSION_SECONDS
from .environment import Environment
from .progress import format_log, task_progress, perf_stages, perf_outcome
from . import archive_versions, baseline_restore, baselines, perf_measurements, __version__
from .upstream import OfficialUpdates
from . import eval_options, job_process, retest, targets
from .scheduler import Scheduler


PERF_METRICS = ['TTFT (ms)', 'TPOT (ms)', 'ITL (ms)', 'Output Throughput (tok/s)',
                'Total Throughput (tok/s)', 'Req Throughput (req/s)', 'Avg Latency (s)',
                'P50 Rate (t/s)', 'P5 Rate (t/s)', 'P50 TTFT (s)', 'P95 TTFT (s)']

_BUCKET_DIR_RE = re.compile(r'^perf-([0-9a-zA-Z]+)-\d{8}-\d{4}$')
_PERF_ENRICH_CACHE: dict[tuple, dict] = {}
_PERF_ENRICH_CACHE_LOCK = threading.Lock()


class ConsoleCompression(GZipMiddleware):
    """Compress large page resources without changing downloads or range responses."""
    pages = re.compile(
        r'/(?:[\w-]+\.(?:html|css|js)|api/(?:interface/(?:catalog|archives)|official-baselines|'
        r'tasks(?:/[a-f0-9]{32}(?:/interface-(?:report|details))?)?|assessments(?:/[a-f0-9]+)?|'
        r'comparisons/(?:consistency|eval|perf)))?'
    )

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and self.pages.fullmatch(scope['path']):
            headers = Headers(scope=scope)
            # Only opt in for clients explicitly accepting gzip at the default weight.
            if ('range' not in headers and b'download=' not in scope['query_string']
                    and 'gzip' in (v.strip() for v in headers.get('accept-encoding', '').split(','))):
                return await super().__call__(scope, receive, send)
        await self.app(scope, receive, send)


def _iter_perf_summaries(root: Path) -> list[Path]:
    if not root.exists() or root.is_symlink():
        return []
    candidates = sorted(
        root.glob('**/benchmark_summary.json'),
        key=lambda p: (any(part.startswith('_group_') for part in p.parts), str(p)),
    )
    seen: set[Path] = set()
    unique: list[Path] = []
    for p in candidates:
        try:
            resolved = p.resolve()
        except (OSError, RuntimeError):
            continue
        if not resolved.is_relative_to(root.resolve()) or p.is_symlink() or resolved in seen:
            continue
        seen.add(resolved)
        unique.append(p)
    return unique


def _perf_bucket(summary_path: Path, root: Path, task: dict) -> str:
    try:
        parts = summary_path.relative_to(root).parts
    except ValueError:
        parts = summary_path.parts
    for part in parts:
        m = _BUCKET_DIR_RE.match(part)
        if m:
            return m.group(1).lower()
    for part in parts:
        if part.startswith('perf-') and not part.startswith('perf-report'):
            seg = part.split('-')
            if len(seg) > 1 and seg[1]:
                return seg[1].lower()
    return (task.get('spec', {}).get('options', {}).get('bucket') or '').strip().lower()


def _enrich_perf_result(summary_path: Path, root: Path, perf: dict, task: dict) -> dict:
    item = dict(perf)
    bucket = _perf_bucket(summary_path, root, task)
    if bucket:
        item['bucket'] = bucket
    match = re.fullmatch(r'parallel_(\d+)_number_\d+', summary_path.parent.name)
    if match and not item.get('Concurrency'):
        item['Concurrency'] = int(match[1])

    stats = None
    stats_path = summary_path.parent / 'benchmark_stream_stats.json'
    if not stats_path.is_symlink() and stats_path.is_file():
        try:
            loaded = json.loads(stats_path.read_text(encoding='utf-8'), parse_constant=lambda _: None)
            if isinstance(loaded, dict) and loaded.get('total', 0) > 0:
                stats = loaded
        except (ValueError, OSError):
            stats = None
    if stats is None:
        db_path = summary_path.parent / 'benchmark_data.db'
        if not db_path.is_symlink() and db_path.is_file():
            try:
                from tvv.perf.scripts import gen_perf_dashboard
                rows = gen_perf_dashboard.load_rows(str(db_path))
                if rows:
                    stats = gen_perf_dashboard.compute_stats(rows)
            except Exception:
                stats = None

    if task.get('independent'):
        stats = compare_perf._aligned_stats(stats, compare_perf._count(perf.get('Success Requests')),
                                            compare_perf._count(perf.get('Total Requests'))) or None
    has_db = stats is not None
    # Keep the native stage fields intact for baseline imports and SLA checks.
    means = compare_perf.averages(perf, stats)
    item['averages'] = {
        'TTFT (ms)': round(means['ttft'] * 1000, 9) if means['ttft'] is not None else None,
        'TPOT (ms)': means['tpot'], 'ITL (ms)': means['itl'],
        'Avg Latency (s)': means['latency'], '单流 TPS (tok/s)': means['tps'],
    }
    if stats:
        sp = {}
        if stats.get('rate_p50') is not None:
            sp['P50 Rate (t/s)'] = round(float(stats['rate_p50']), 2)
        if stats.get('rate_p5') is not None:
            sp['P5 Rate (t/s)'] = round(float(stats['rate_p5']), 2)
        if stats.get('ttft_p50') is not None:
            sp['P50 TTFT (s)'] = round(float(stats['ttft_p50']), 4)
        if stats.get('ttft_p95') is not None:
            sp['P95 TTFT (s)'] = round(float(stats['ttft_p95']), 4)
        if sp:
            item['stream_percentiles'] = sp

    if task.get('independent') and not task.get('perf_reference'):
        return item

    try:
        from tvv.perf.scripts import sla_eval
    except Exception:
        return item

    opts = task.get('spec', {}).get('options', {})
    adm_model = (opts.get('admission-model') or task.get('spec', {}).get('model') or '').strip()
    ratio_min = sla_eval.parse_admission_ratio(opts.get('admission-ratio')) or sla_eval.DEFAULT_ADMISSION_RATIO
    band = sla_eval.admission_band(bucket) if bucket else None
    band_label = sla_eval._band_label(band) if band else ''
    kv_design = sla_eval.kv_design_pct(bucket) if bucket else None

    total_req = item.get('Total Requests')
    ok_req = item.get('Success Requests')
    if isinstance(total_req, (int, float)) and total_req > 0 and isinstance(ok_req, (int, float)):
        success_rate = float(ok_req) / float(total_req)
    elif stats and stats.get('success_rate') is not None:
        success_rate = float(stats['success_rate'])
    else:
        success_rate = None
    success_pass = True if success_rate is None else (success_rate + 1e-12 >= 1.0)

    reference = task.get('perf_reference')
    if reference is not None:
        base = baselines.admission(reference, item)
        ratio_min = reference['ratio']
    else:
        base = sla_eval.admission_baseline(adm_model, bucket) if (adm_model and bucket) else None
    if base is None:
        item['admission'] = {
            'matched': False,
            'has_db': has_db,
            'model': adm_model,
            'model_key': sla_eval.admission_model_key(adm_model) if adm_model else None,
            'bucket': bucket,
            'band': band,
            'band_label': band_label,
            'ratio_min': ratio_min,
            'success_rate': round(success_rate, 6) if success_rate is not None else None,
            'success_pass': success_pass,
            'pass': None,
            'metrics': [],
            'kv_design_pct': kv_design,
        }
        return item

    metrics = []
    overall_pass = None
    if stats is not None:
        metrics = baselines.admission_metrics(stats, base, ratio_min)
        overall_pass = bool(success_pass and all(m['pass'] for m in metrics))

    item['admission'] = {
        'matched': True,
        'has_db': has_db,
        'model': adm_model,
        'model_key': base['model_key'],
        'bucket': bucket,
        'band': base['band'],
        'band_label': base['band_label'],
        'ratio_min': ratio_min,
        'success_rate': round(success_rate, 6) if success_rate is not None else None,
        'success_pass': success_pass,
        'pass': overall_pass,
        'metrics': metrics,
        'kv_design_pct': base.get('kv_pct'),
    }
    return item


def _perf_sort_key(item: dict) -> tuple[int, int]:
    bucket = (item.get('bucket') or '').strip().lower()
    m = re.fullmatch(r'(\d+)([km])', bucket)
    b_tok = int(m.group(1)) * (1024 if m.group(2) == 'k' else 1024 * 1024) if m else (1 << 60)
    try:
        conc = int(float(item.get('Concurrency') or 0))
    except (TypeError, ValueError):
        conc = 0
    return (b_tok, conc)


def _load_perf_results(folder: Path, task: dict) -> list[dict]:
    """Load perf stage results from published artifacts, or live from work/perf/results while running."""
    scan_root = compare_perf.result_root(folder, task)
    if scan_root is None:
        return []
    summary_paths = _iter_perf_summaries(scan_root)

    opts = task.get('spec', {}).get('options', {})
    adm_sig = (
        task.get('independent', False),
        baselines.digest(task['perf_reference']) if 'perf_reference' in task else None,
        (opts.get('admission-model') or task.get('spec', {}).get('model') or '').strip(),
        str(opts.get('admission-ratio') or ''),
        (opts.get('bucket') or '').strip().lower(),
    )
    results = []
    for p in summary_paths:
        try:
            resolved = p.resolve()
            s_stat = resolved.stat()
            stats_path = resolved.parent / 'benchmark_stream_stats.json'
            db_path = resolved.parent / 'benchmark_data.db'
            aux_stat = (
                stats_path.stat().st_mtime_ns if stats_path.is_file() else 0,
                db_path.stat().st_mtime_ns if db_path.is_file() else 0,
            )
            cache_key = (str(resolved), s_stat.st_mtime_ns, s_stat.st_size, aux_stat, adm_sig)
        except OSError:
            continue
        with _PERF_ENRICH_CACHE_LOCK:
            cached = _PERF_ENRICH_CACHE.get(cache_key)
        if cached is not None:
            results.append(copy.deepcopy(cached))
            continue
        try:
            perf = json.loads(resolved.read_text(encoding='utf-8'), parse_constant=lambda _: None)
        except (ValueError, OSError):
            continue
        if not isinstance(perf, dict):
            continue
        enriched = _enrich_perf_result(p, scan_root, perf, task)
        # Do not pin transient DB-read failures (has_db=False while benchmark_data.db exists) in cache.
        transient_db_miss = db_path.is_file() and not (enriched.get('admission') or {}).get('has_db') and not enriched.get('stream_percentiles')
        if not transient_db_miss:
            with _PERF_ENRICH_CACHE_LOCK:
                if len(_PERF_ENRICH_CACHE) >= 512:
                    _PERF_ENRICH_CACHE.clear()
                _PERF_ENRICH_CACHE[cache_key] = copy.deepcopy(enriched)
        results.append(enriched)
    results.sort(key=_perf_sort_key)
    return results


def now():
    return datetime.now(timezone.utc).isoformat()


class LoginInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=1024)


class ModelsInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    channel: str = Field(default='', max_length=256)
    object_updated: str | None = None


class ObjectInput(BaseModel):
    is_official: bool | None = None
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2000)
    anthropic_url: str = Field(default='', max_length=2000)
    api_key: str | None = Field(default=None, max_length=8192)


class ComparisonTargetInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    object_id: str = ''
    model: str = Field(min_length=1, max_length=300)
    provider_name: str = Field(default='', max_length=200)
    standard_model: str = Field(default='', max_length=300)
    channel: str = Field(default='', max_length=256)


class TaskInput(BaseModel):
    independent: bool = False
    # Optional for older API clients. The UI pins the displayed live object versions.
    object_updated: str | None = None
    target_b_updated: str | None = None
    standard_model: str = Field(default='', max_length=300)
    provider_name: str = Field(default='', max_length=200)
    model_config = ConfigDict(extra='forbid')
    object_id: str = ''
    model: str = Field(min_length=1, max_length=300)
    mode: Literal['perf', 'eval', 'consistency']
    protocol: Literal['openai', 'anthropic', 'responses'] = 'openai'
    case_ids: list[str] = []
    datasets: list[str] = []
    all: bool = False
    options: dict[str, str] = {}
    judge_api_key: str | None = Field(default=None, max_length=8192)
    target_b: ComparisonTargetInput | None = None
    latest_reference: bool = False
    baseline: str = Field(default='', max_length=100)
    baseline_model: str = Field(default='', max_length=200)


class ConnectionCheckInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    object_id: str = ''
    object_updated: str | None = None
    replay_id: str | None = None
    model: str = Field(min_length=1, max_length=300)
    protocol: Literal['openai', 'anthropic', 'responses'] = 'openai'
    side: Literal['a', 'b'] = 'a'
    channel: str = Field(default='', max_length=256)


class InterfacePlanInput(TaskInput):
    replay_id: str | None = None


class JudgeCheckInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: str = Field(default='', max_length=300)
    url: str = Field(default='', max_length=2000)
    api_key: str | None = Field(default=None, max_length=8192)
    replay_id: str | None = None


class EnvironmentInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['perf', 'eval']
    model: str = Field(default='', max_length=300)
    datasets: list[str] = []
    all: bool = False
    options: dict[str, str] = {}
    scope: Literal['environment', 'data'] = 'environment'


class EngineVersionInput(EnvironmentInput):
    version: Literal['1.9.0', '1.9.1']


class CleanupInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    plan_id: str


class BaselineEntry(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=200)
    dataset: str = Field(min_length=1, max_length=200)
    score: float = Field(ge=0, le=100, allow_inf_nan=False)


class PerfBaselineEntry(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=200)
    scenario: str = Field(min_length=1, max_length=200)
    metric: str = Field(min_length=1, max_length=200)
    value: float = Field(allow_inf_nan=False)


class OfficialCopy(BaseModel):
    mode: Literal['eval', 'perf']
    version: str
    model: str
    name: str = Field(min_length=1, max_length=200)


class BaselineImport(BaseModel):
    standard_model: str = Field(default='', max_length=300)
    kind: Literal['official_test', 'vendor_test'] = 'vendor_test'
    stages: list[str] | None = None
    model_config = ConfigDict(extra='forbid')
    task_id: str = Field(min_length=1)
    model: str = Field(default='', max_length=200)


class PerformanceCoverage(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: str = Field(min_length=1, max_length=300)
    options: dict[str, str] = {}
    baseline: str = Field(max_length=100)
    baseline_model: str = Field(default='', max_length=200)
    replay_id: str | None = None


class PerformanceRecovery(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[0-9a-f]{64}$')
    kind: Literal['official_test', 'vendor_test'] | None = None
    standard_model: str = Field(default='', max_length=300)
    token: str | None = None


class StopItemInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    item_id: str = Field(min_length=1)


BaselineMode = Literal['eval', 'perf']


class ActivateOfficialVersion(BaseModel):
    model_config = ConfigDict(extra='forbid')
    version: str = Field(min_length=1, max_length=80)
    current: str = Field(min_length=1, max_length=80)


class ConfirmOfficialUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    upstream: str = Field(pattern=r'^[0-9a-f]{40}$')
    current: str | None = Field(default=None, min_length=1, max_length=80)


RestoreScope = Literal['measured', 'other', 'perf', 'perf_measured']


class RestoreBaseline(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: RestoreScope
    snapshot_id: int = Field(gt=0)
    token: str = Field(pattern=r'^[0-9a-f]{64}$')


class BaselineRollback(BaseModel):
    model_config = ConfigDict(extra='forbid')
    target: str = Field(min_length=1, max_length=200)


class ArchiveClassificationInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    standard_model: str | None = Field(default=None, max_length=300)
    source_kind: Literal['official', 'vendor', ''] | None = None


class ArchiveCreateInput(ArchiveClassificationInput):
    name: str = Field(min_length=1, max_length=120)
    profile: str = Field(default='zhipu', max_length=64)
    tag: str = Field(default='platform', max_length=32)
    notes: str = Field(default='', max_length=500)
    object_id: str = Field(default='', max_length=128)
    model: str = Field(default='', max_length=300)
    provider_name: str = Field(default='', max_length=128)
    channel: str = Field(default='', max_length=256)


class ArchiveUpdateInput(ArchiveClassificationInput):
    name: str | None = Field(default=None, max_length=120)
    tag: str | None = Field(default=None, max_length=32)
    notes: str | None = Field(default=None, max_length=500)


class ArchiveCloneInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=120)
    tag: str = Field(default='snapshot', max_length=32)
    notes: str | None = Field(default=None, max_length=500)


class ArchiveFromTaskInput(ArchiveClassificationInput):
    task_id: str = Field(min_length=1, max_length=128)
    side: Literal['a', 'b'] = 'a'
    archive_id: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=120)
    tag: str = Field(default='platform', max_length=32)
    notes: str = Field(default='', max_length=500)
    case_ids: list[str] | None = None
    merge_mode: Literal['safe_overwrite', 'only_missing', 'keep_newer'] = 'only_missing'
    allow_mixed: bool = False
    preview: bool = False
    expected_updated: str | None = None


class ArchiveVersionAction(BaseModel):
    action: Literal['restore', 'delete', 'clone']
    name: str | None = None


class ArchiveRecaptureCaseInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    case_id: str = Field(min_length=1, max_length=128)
    object_id: str | None = Field(default=None, max_length=128)
    model: str | None = Field(default=None, max_length=300)
    provider_name: str | None = Field(default=None, max_length=128)
    channel: str | None = Field(default=None, max_length=256)
    timeout: str | None = Field(default=None, max_length=16)


class OfflineCompareSideInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['archive', 'task']
    id: str = Field(min_length=1, max_length=128)
    side: Literal['a', 'b'] = 'a'
    expected_updated: str | None = Field(default=None, max_length=64)


class OfflineCompareInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_a: OfflineCompareSideInput
    source_b: OfflineCompareSideInput
    case_ids: list[str] | None = None
    official_pair: bool = Field(default=False, strict=True)


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.directory, 0o700)
        key_path = self.directory / 'encryption.key'
        if not key_path.exists():
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(Fernet.generate_key())
        self.cipher = Fernet(key_path.read_bytes())
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.directory / 'state.sqlite', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        PRAGMA busy_timeout=5000;
        CREATE TABLE IF NOT EXISTS console_settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS objects(id TEXT PRIMARY KEY,name TEXT UNIQUE NOT NULL,url TEXT NOT NULL,secret TEXT NOT NULL,updated TEXT NOT NULL,anthropic_url TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,payload TEXT NOT NULL,secrets TEXT NOT NULL,status TEXT NOT NULL,created TEXT NOT NULL,started TEXT,finished TEXT,error TEXT,exit_code INTEGER);
        CREATE TABLE IF NOT EXISTS baselines(model TEXT NOT NULL,dataset TEXT NOT NULL,score REAL NOT NULL,source TEXT NOT NULL DEFAULT 'manual',updated TEXT NOT NULL,PRIMARY KEY(model,dataset));
        CREATE TABLE IF NOT EXISTS perf_baselines(model TEXT NOT NULL,scenario TEXT NOT NULL,metric TEXT NOT NULL,value REAL NOT NULL,source TEXT NOT NULL DEFAULT 'manual',updated TEXT NOT NULL,PRIMARY KEY(model,scenario,metric));
        CREATE TABLE IF NOT EXISTS baseline_snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT,created_at TEXT NOT NULL,label TEXT NOT NULL,eval_data TEXT NOT NULL DEFAULT '[]',perf_data TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS interface_archives(id TEXT PRIMARY KEY,name TEXT UNIQUE NOT NULL,profile TEXT NOT NULL,tag TEXT NOT NULL DEFAULT 'platform',notes TEXT NOT NULL DEFAULT '',object_id TEXT NOT NULL DEFAULT '',object_name TEXT NOT NULL DEFAULT '',url TEXT NOT NULL DEFAULT '',anthropic_url TEXT NOT NULL DEFAULT '',model TEXT NOT NULL DEFAULT '',provider_name TEXT NOT NULL DEFAULT 'unknown',channel TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,updated TEXT NOT NULL);
        ''')
        # Migrate once, including legacy official tags. Unclassified rows must stay
        # unclassified on subsequent restarts, even if their old tag is retained.
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            archive_cols = {r['name'] for r in self.db.execute('PRAGMA table_info(interface_archives)')}
            if 'standard_model' not in archive_cols:
                self.db.execute("ALTER TABLE interface_archives ADD COLUMN standard_model TEXT NOT NULL DEFAULT ''")
            if 'source_kind' not in archive_cols:
                self.db.execute("ALTER TABLE interface_archives ADD COLUMN source_kind TEXT NOT NULL DEFAULT ''")
                self.db.execute("UPDATE interface_archives SET source_kind='official' WHERE tag='official'")
        obj_cols = {r['name'] for r in self.db.execute('PRAGMA table_info(objects)').fetchall()}
        if 'anthropic_url' not in obj_cols:
            self.db.execute("ALTER TABLE objects ADD COLUMN anthropic_url TEXT NOT NULL DEFAULT ''")
            self.db.commit()
        targets.install(self.db)
        os.chmod(self.directory / 'state.sqlite', 0o600)

    def execute(self, sql, params=()):
        with self.lock, self.db:
            return self.db.execute(sql, params)

    def rows(self, sql, params=()):
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, params).fetchall()]

    def encrypt(self, obj):
        return self.cipher.encrypt(json.dumps(obj).encode()).decode()

    def decrypt(self, value):
        return json.loads(self.cipher.decrypt(value.encode()))

    def task(self, task_id, private=False):
        rows = self.rows('SELECT * FROM tasks WHERE id=?', (task_id,))
        if not rows:
            raise HTTPException(404, '任务不存在')
        row = rows[0]
        row.update(json.loads(row.pop('payload')))
        secret = row.pop('secrets')
        if private:
            row['secrets'] = self.decrypt(secret)
        return row

    def task_update(self, task_id, **updates):
        with self.lock, self.db:
            row = self.db.execute('SELECT payload FROM tasks WHERE id=?', (task_id,)).fetchone()
            data = {**json.loads(row['payload']), **updates}
            self.db.execute('UPDATE tasks SET payload=? WHERE id=?', (json.dumps(data), task_id))

    def all_tasks(self):
        result = []
        for row in self.rows('SELECT * FROM tasks ORDER BY created DESC'):
            row.update(json.loads(row.pop('payload')))
            row.pop('secrets', None)
            result.append(row)
        return result

    def _snapshot_baselines(self, label):
        eval_data = json.dumps([dict(r) for r in self.db.execute('SELECT * FROM baselines')])
        perf_data = json.dumps([dict(r) for r in self.db.execute('SELECT * FROM perf_baselines')])
        self.db.execute('INSERT INTO baseline_snapshots(created_at,label,eval_data,perf_data) VALUES(?,?,?,?)',
                        (now(), label, eval_data, perf_data))

    @contextmanager
    def baseline_change(self, label):
        # The snapshot and the whole user operation commit or roll back together.
        with self.lock, self.db:
            self._snapshot_baselines(label)
            yield self.db

    def snapshot_baselines(self, label):
        with self.baseline_change(label):
            pass

    def initialize_baselines(self, seed_path):
        with self.lock, self.db:
            if self.db.execute("SELECT 1 FROM console_settings WHERE key='baseline_initialized'").fetchone():
                return
            # Existing rows/snapshots indicate an older installation, including a
            # deliberate empty state after deletion or rollback.
            existing = self.db.execute('SELECT 1 FROM baselines LIMIT 1').fetchone()
            history = self.db.execute('SELECT 1 FROM baseline_snapshots LIMIT 1').fetchone()
            if not existing and not history and seed_path.is_file():
                for row in json.loads(seed_path.read_text()).get('rows', []):
                    for model, score in row.get('scores', {}).items():
                        self.db.execute('INSERT OR IGNORE INTO baselines VALUES(?,?,?,?,?)',
                                        (model, row['dataset_id'], score, 'seed', now()))
            self.db.execute("INSERT INTO console_settings VALUES('baseline_initialized','1')")


def _redact_secrets(task):
    secrets = dict(task.get('secrets') or {})
    spec = task.get('spec') or {}
    ch_a = (spec.get('options') or {}).get('channel')
    if ch_a and secrets.get('api_key'):
        try:
            secrets['api_key_effective'] = engine.apply_channel(secrets['api_key'], ch_a)
        except ValueError:
            pass
    ch_b = (spec.get('target_b') or {}).get('channel')
    if ch_b and secrets.get('api_key_b'):
        try:
            secrets['api_key_b_effective'] = engine.apply_channel(secrets['api_key_b'], ch_b)
        except ValueError:
            pass
    return secrets


def redact(text, secrets):
    text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', text)
    text = re.sub(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)', '', text)
    for value in sorted((s for s in secrets.values() if s and len(s) >= 6), key=len, reverse=True):
        for representation in (value, json.dumps(value)[1:-1], html.escape(value, quote=True)):
            text = text.replace(representation, '[REDACTED]')
    return text


def publish_artifacts(workspace, target, secrets):
    final = target
    target = target.with_name(target.name + '.building')
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(exist_ok=True)
    for mode in ('perf', 'eval', 'consistency'):
        source = workspace / mode / 'results'
        if not source.exists():
            continue
        for path in source.rglob('*'):
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(source.resolve()):
                continue
            suffix = path.suffix.lower()
            if mode == 'perf' and path.name == 'benchmark_data.db':
                try:
                    from tvv.perf.scripts import gen_perf_dashboard
                    rows = gen_perf_dashboard.load_rows(str(path))
                    if rows:
                        stats = gen_perf_dashboard.compute_stats(rows)
                        dest = (target / mode / path.relative_to(source)).with_name('benchmark_stream_stats.json')
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding='utf-8')
                except Exception as exc:
                    import sys
                    print(f'[warn] publish_artifacts stream stats failed for {path}: {exc}', file=sys.stderr, flush=True)
                continue
            if suffix not in {'.html', '.json', '.jsonl', '.csv', '.log', '.yaml', '.yml', '.txt', '.xlsx'}:
                continue
            dest = target / mode / path.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if suffix == '.xlsx':
                try:
                    with zipfile.ZipFile(path) as src, zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as out:
                        for name in src.namelist():
                            data = src.read(name)
                            if name.endswith(('.xml', '.rels')):
                                data = redact(data.decode('utf-8', errors='replace'), secrets).encode('utf-8')
                            out.writestr(name, data)
                except (zipfile.BadZipFile, OSError):
                    dest.unlink(missing_ok=True)
                    continue
            else:
                dest.write_text(redact(path.read_text(errors='replace'), secrets), encoding='utf-8')
    files = [p for p in target.rglob('*') if p.is_file()]
    if files:
        with tarfile.open(target / 'results.tar.gz', 'w:gz') as archive:
            for path in files:
                archive.add(path, arcname=path.relative_to(target))
    backup = final.with_name(final.name + '.old')
    shutil.rmtree(backup, ignore_errors=True)
    if final.exists():
        final.replace(backup)
    try:
        target.replace(final)
    except Exception:
        if backup.exists() and not final.exists():
            backup.replace(final)
        raise
    finally:
        shutil.rmtree(backup, ignore_errors=True)


class Runner(Scheduler):
    def sync_archive(self, task, secrets):
        try:
            result = interface_archives.sync_from_task_if_configured(self.store, task, list(secrets.values()))
        except Exception as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            self.store.task_update(task['id'], archive_error=redact(str(detail), secrets)[:400] or '存档写入失败')
            return
        if result:
            info = {k: result[k] for k in ('merged', 'skipped', 'invalid_skipped', 'added', 'overwritten')}
            info.update(id=result['archive']['id'], name=result['archive']['name'])
            self.store.task_update(task['id'], archive_result=info,
                                   archive_error='部分证据不可用，请检查后重新转存' if info['invalid_skipped'] else '')

    def recover_artifacts(self, task_id, folder):
        if (folder / 'work').exists():
            try:
                task = self.store.task(task_id, private=True)
                redacted = _redact_secrets(task)
                publish_artifacts(folder / 'work', folder / 'artifacts', redacted)
                self.sync_archive(task, redacted)
            except Exception:
                self.store.task_update(task_id, recovery_error='中断任务的结果未完整恢复，请检查任务目录')

    def execute_task(self, task_id, run):
        task = self.store.task(task_id, private=True)
        folder = self.store.directory / 'tasks' / task_id
        workspace = folder / 'work'
        is_resume = workspace.exists() and (workspace / 'eval').exists()
        folder.mkdir(parents=True, exist_ok=True)
        status, error, code = 'failed', '', None
        redact_secrets = _redact_secrets(task)
        try:
            if self.preflight:
                resolved_url = self.preflight(task, run.cancel)
                if resolved_url:
                    task['resolved_url'] = resolved_url
                    self.store.task_update(task_id, resolved_url=resolved_url)
            if run.cancel.is_set():
                return
            cmd, env = engine.prepare_run(task, workspace, task['secrets'])
            if is_resume and task['spec']['mode'] == 'eval':
                result_root = workspace / 'eval' / 'results'
                runs = [p for p in result_root.iterdir() if p.is_dir()] if result_root.is_dir() else []
                if len(runs) > 1:
                    raise ValueError('存在多个结果目录，无法确认续跑缓存，请重放任务')
                if runs:
                    cmd.extend(['--use_cache', str(runs[0])])
            retry_of = task.get('retry_of')
            if retry_of and not is_resume:
                src_eval = self.store.directory / 'tasks' / retry_of / 'artifacts' / 'eval'
                cache_root = workspace / 'eval' / 'results' / '_retry_cache'
                target_datasets = set(task['spec'].get('datasets') or [])
                if src_eval.is_dir():
                    for run_dir in src_eval.iterdir():
                        if not run_dir.is_dir():
                            continue
                        for ds_dir in run_dir.iterdir():
                            if not ds_dir.is_dir() or (target_datasets and ds_dir.name not in target_datasets):
                                continue
                            pred_src = ds_dir / 'predictions'
                            if pred_src.is_dir():
                                # Copy only predictions (excluding stale skipped_samples.jsonl) so old errors/logs don't pollute retry.
                                shutil.copytree(
                                    pred_src,
                                    cache_root / ds_dir.name / 'predictions',
                                    ignore=shutil.ignore_patterns('skipped_samples.jsonl'),
                                    dirs_exist_ok=True,
                                )
                if cache_root.is_dir() and any(cache_root.iterdir()):
                    cmd.extend(['--use_cache', str(cache_root)])
            from tvv.prepare_linux import runtime_env
            env = runtime_env(env, self.store.directory)
            with (folder / 'run.log').open('a' if is_resume else 'w') as log:
                if is_resume:
                    log.write('\n\n--- 续跑恢复 ---\n\n')
                with self.gate:
                    self.wait_for_capacity(run.cancel)
                    if run.cancel.is_set() or self.stopping.is_set():
                        return
                    job_process.prepare(folder, env)
                    proc = subprocess.Popen(cmd, cwd=workspace, env=env, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, text=True, errors='replace',
                                            start_new_session=True)
                    self.launched(run, proc)
                    job_process.remember(folder, proc)
                for line in proc.stdout:
                    log.write(redact(line, redact_secrets))
                    log.flush()
                code = proc.wait()
                job_process.ensure_exited(proc)
            publish_artifacts(workspace, folder / 'artifacts', redact_secrets)
            if task['spec']['mode'] == 'consistency':
                self.sync_archive(task, redact_secrets)
            status = 'succeeded' if code == 0 else 'failed'
            artifacts_dir = folder / 'artifacts'
            task_mode = task['spec']['mode']
            if task_mode == 'perf':
                has_summary = any(artifacts_dir.glob('**/benchmark_summary.json'))
                stages = perf_stages(artifacts_dir / 'perf')
                if stages:
                    status, error = perf_outcome(stages, code)
                    self.store.task_update(task_id, perf_stages=stages)
            elif task_mode == 'eval':
                has_summary = any(artifacts_dir.glob('**/all_eval_summary.json')) or any(artifacts_dir.glob('**/eval_summary.json'))
            else:
                has_summary = (artifacts_dir / 'consistency/summary.json').is_file()
            if not has_summary:
                status, error = 'failed', '框架未生成结果摘要，请查看运行日志'
            if status == 'failed' and not error:
                error = '框架执行失败，请查看运行日志'
        except Exception as exc:
            status = 'failed'
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            error = redact(str(detail), redact_secrets)[:1000] or '执行失败，请检查环境与配置'
            if run.process:
                if run.process.poll() is None:
                    job_process.terminate(run.process, run.paused)
                run.process.wait()
                job_process.ensure_exited(run.process)
        finally:
            (folder / 'process.json').unlink(missing_ok=True)
            if self.stopping.is_set():
                status, error = 'interrupted', '服务关闭导致任务中断'
            elif run.cancel.is_set():
                status, error = 'interrupted', '任务已被用户终止'
            elif run.starting:
                error = '启动失败，' + error
                self.store.task_update(task_id, startup_failed=True)
            if status == 'succeeded' or (task['spec']['mode'] != 'eval' and (folder / 'artifacts').exists()):
                shutil.rmtree(workspace, ignore_errors=True)
            with self.gate:
                self.store.execute('UPDATE tasks SET status=?,finished=?,error=?,exit_code=? WHERE id=?',
                                   (status, now(), error, code, task_id))


def create_app(data_dir=None, run_jobs=True):
    store = Store(data_dir or os.environ.get('TVV_WEB_DATA', engine.ROOT / '.tvv-web'))
    try:
        auth = Auth(store)
    except Exception:
        store.db.close()
        raise
    operation_gate = threading.RLock()
    runner = Runner(store, operation_gate)
    environment = Environment(store.directory, operation_gate, lambda: bool(store.rows("SELECT id FROM tasks WHERE status IN ('queued','running') LIMIT 1")))

    runner.busy = environment.busy
    store.initialize_baselines(Path(__file__).parent / 'static' / 'baseline.json')
    store.updates = {mode: OfficialUpdates(store.directory, mode) for mode in ('eval', 'perf')}

    @asynccontextmanager
    async def lifespan(app):
        lease = (store.directory / 'server.lock').open('a')
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            archive_versions.recover(store)
            if run_jobs:
                runner.start()
            yield
        finally:
            if run_jobs and hasattr(runner, 'thread'):
                runner.close()
            environment.close()
            lease.close()
            store.db.close()

    app = FastAPI(lifespan=lifespan)
    comparisons.register(app, store)
    from . import assessment_api
    assessment_api.register(app, store)
    app.state.store, app.state.runner = store, runner
    app.state.environment = environment
    app.state.auth = auth
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['*'])
    app.add_middleware(ConsoleCompression, minimum_size=4096, compresslevel=3)

    @app.middleware('http')
    async def local_mutation_guard(request: Request, call_next):
        public = (request.method in ('GET', 'HEAD') and request.url.path in ('/login', '/login.js', '/login.css')) or (request.method == 'POST' and request.url.path == '/api/auth/login')
        if not public and not auth.authenticated(request.cookies.get(COOKIE)):
            response = JSONResponse({'detail': '请先登录'}, 401) if request.url.path.startswith('/api/') else RedirectResponse('/login', 303)
        elif request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and (
            request.headers.get('x-tvv-request') != '1' or
            (request.headers.get('origin') is not None and request.headers['origin'] != str(request.base_url).rstrip('/'))
        ):
            response = JSONResponse({'detail': '请通过本地测试页面操作'}, 403)
        else:
            response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Cache-Control'] = 'no-store'
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers['Referrer-Policy'] = 'same-origin'
        return response

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail': str(exc)}, 422)

    @app.exception_handler(RequestValidationError)
    async def invalid_fields(request, exc):
        # Pydantic's default errors include the input, which may be an API key.
        return JSONResponse({'detail': '参数格式不正确，请检查表单字段'}, 422)

    @app.get('/controls.css', include_in_schema=False)
    def shared_controls():
        # The same stylesheet is embedded into self-contained interface reports.
        from tvv.consistency import evidence
        return Response(evidence.controls_css(), media_type='text/css')

    @app.get('/login', include_in_schema=False)
    def login_page(request: Request):
        if auth.authenticated(request.cookies.get(COOKIE)):
            return RedirectResponse('/', 303)
        return FileResponse(Path(__file__).parent / 'static' / 'login.html', headers={
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})

    @app.post('/api/auth/login')
    def login(data: LoginInput, request: Request):
        token = auth.login(data.username, data.password, request.cookies.get(COOKIE))
        response = JSONResponse({'username': 'admin'})
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=request.url.scheme == 'https', samesite='strict', path='/')
        return response

    @app.post('/api/auth/logout')
    def logout(request: Request):
        auth.logout(request.cookies.get(COOKIE))
        response = JSONResponse({'logged_out': True})
        response.delete_cookie(COOKIE, httponly=True, secure=request.url.scheme == 'https', samesite='strict', path='/')
        return response

    @app.get('/api/meta')
    def meta():
        datasets, excluded = engine.registry()
        return {'version': __version__, 'datasets': datasets, 'all_excluded': excluded, 'engine': engine.readiness(),
                'eval_options': {'subsets': eval_options.choices(), 'keys': eval_options.DATASET_KEYS,
                                 'labels': eval_options.LABELS, 'choices': eval_options.CHOICES},
                'framework_commit': baselines.git_revision(), 'default_protocol': 'openai',
                'judge_defaults': engine.judge_defaults(), 'perf_metrics': PERF_METRICS, 'evalscope_policy': environment.version_policy()}

    @app.get('/api/interface/catalog')
    def interface_catalog():
        return interface.metadata()

    @app.get('/api/interface/references')
    def interface_references():
        return interface.references(store)

    @app.get('/api/interface/readiness')
    def interface_readiness():
        return interface.readiness()

    def normalize_task(data):
        raw = data.model_dump(exclude={'object_updated', 'target_b_updated'})
        if data.provider_name.strip():
            raw['options']['provider-name'] = data.provider_name.strip()
        return engine.normalize_spec(raw)

    @app.post('/api/interface/plan')
    def interface_plan(data: InterfacePlanInput):
        if data.mode != 'consistency': raise ValueError('请选择接口一致性测试')
        spec = normalize_task(data)
        result = interface.plan(spec)
        result['reference_error'] = None
        result['archive_check'] = None
        result['record_plan'] = None
        op = spec['options']['operation']
        ref_val = spec['options'].get('reference', '')
        if op == 'compare' and data.replay_id and not data.latest_reference:
            try:
                snapshot = interface.reference_snapshot(store, spec, data.replay_id)
                result['reference'] = snapshot['identity']
                result['pinned'] = store.task(data.replay_id)['spec']['options'].get('reference') == ref_val
            except (ValueError, HTTPException) as exc:
                result['reference_error'] = getattr(exc, 'detail', str(exc))
        elif op == 'compare' and ref_val.startswith('archive:'):
            try:
                arc_id = ref_val.split(':', 1)[1]
                chk = interface_archives.inspect_selection(store, arc_id, spec['options']['profile'], spec['case_ids'])
                result['archive_check'] = chk
                if not chk['ready']:
                    result['reference_error'] = chk['error']
                else:
                    result['reference'] = {
                        'archive_id': arc_id,
                        'archive_name': chk['archive_name'],
                        'model': chk['model'],
                        'provider_name': chk['provider_name'],
                        'captured_at': chk['oldest_captured_at'],
                        'max_age_days': chk['max_age_days'],
                    }
            except (ValueError, HTTPException) as exc:
                result['reference_error'] = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        elif op == 'compare':
            try:
                snapshot = interface.reference_snapshot(store, spec, None if data.latest_reference else data.replay_id)
                result['reference'] = snapshot.get('identity') if snapshot else None
            except (ValueError, HTTPException) as exc:
                result['reference_error'] = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        elif op == 'record' and spec['options'].get('archive-id'):
            try:
                arc_id = spec['options']['archive-id']
                skip_ex = spec['options'].get('skip-existing', '1') != '0'
                result['record_plan'] = interface_archives.plan_record_skip(
                    store, arc_id, spec['options']['profile'], spec['case_ids'], skip_existing=skip_ex
                )
            except (ValueError, HTTPException) as exc:
                result['reference_error'] = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        return result

    @app.get('/api/interface/archives')
    def list_interface_archives():
        return {'archives': interface_archives.list_archives(store)}

    @app.get('/api/interface/archives/{archive_id}')
    def get_interface_archive(archive_id: str):
        return interface_archives.get_archive(store, archive_id)

    @app.get('/api/interface/archives/{archive_id}/cases/{case_id}')
    def get_interface_archive_case(archive_id: str, case_id: str):
        return interface_archives.get_archive_case(store, archive_id, case_id)

    @app.post('/api/interface/archives', status_code=201)
    def create_interface_archive(data: ArchiveCreateInput):
        obj_name = ''
        obj_url = ''
        anth_url = ''
        if data.object_id:
            rows = store.rows('SELECT * FROM objects WHERE id=?', (data.object_id,))
            if rows:
                obj_name = rows[0]['name']
                obj_url = rows[0]['url']
                anth_url = rows[0]['anthropic_url']
        ch = engine.normalize_channel(data.channel) if data.channel else ''
        return interface_archives.create_archive(
            store, name=data.name, profile=data.profile, tag=data.tag, notes=data.notes,
            standard_model=data.standard_model, source_kind=data.source_kind,
            object_id=data.object_id, object_name=obj_name, url=obj_url, anthropic_url=anth_url,
            model=data.model, provider_name=data.provider_name or 'unknown', channel=ch,
        )

    @app.patch('/api/interface/archives/{archive_id}')
    def update_interface_archive(archive_id: str, data: ArchiveUpdateInput):
        return interface_archives.update_archive(store, archive_id, **data.model_dump(exclude_none=True))

    @app.delete('/api/interface/archives/{archive_id}')
    def delete_interface_archive(archive_id: str):
        return interface_archives.delete_archive(store, archive_id)

    @app.delete('/api/interface/archives/{archive_id}/cases/{case_id}')
    def delete_interface_archive_case(archive_id: str, case_id: str):
        return interface_archives.delete_archive_case(store, archive_id, case_id)

    @app.post('/api/interface/archives/{archive_id}/clone', status_code=201)
    def clone_interface_archive(archive_id: str, data: ArchiveCloneInput):
        return interface_archives.clone_archive(store, archive_id, name=data.name, tag=data.tag, notes=data.notes)

    @app.post('/api/interface/archives/from-task', status_code=201)
    def import_archive_from_task(data: ArchiveFromTaskInput):
        task = store.task(data.task_id, private=True)
        redact_vals = list(_redact_secrets(task).values())
        return interface_archives.import_from_task(
            store, data.task_id, side=data.side, archive_id=data.archive_id, name=data.name,
            standard_model=data.standard_model, source_kind=data.source_kind,
            tag=data.tag, notes=data.notes, case_ids=data.case_ids, merge_mode=data.merge_mode,
            secrets=redact_vals, preview=data.preview, allow_mixed=data.allow_mixed, expected_updated=data.expected_updated,
        )

    @app.get('/api/interface/archives/{archive_id}/versions')
    def archive_versions_list(archive_id: str):
        return interface_archives.archive_history(store, archive_id)

    @app.get('/api/interface/archives/{archive_id}/versions/{version_id}/diff')
    def archive_version_diff(archive_id: str, version_id: str):
        return interface_archives.archive_version_diff(store, archive_id, version_id)

    @app.post('/api/interface/archives/{archive_id}/versions/{version_id}')
    def archive_version_action(archive_id: str, version_id: str, data: ArchiveVersionAction):
        return interface_archives.archive_history(store, archive_id, version_id, data.action, data.name)

    @app.get('/api/interface/archives/{archive_id}/export')
    def export_interface_archive(archive_id: str):
        from urllib.parse import quote
        filename, payload = interface_archives.export_archive_bytes(store, archive_id)
        return Response(
            payload,
            media_type='application/gzip',
            headers={'Content-Disposition': f'attachment; filename="{filename}"; filename*=UTF-8\'\'{quote(filename)}'},
        )

    @app.post('/api/interface/archives/import', status_code=201)
    async def import_interface_archive(
        request: Request,
        target_archive_id: str | None = None,
        name: str | None = None,
        tag: str | None = None,
        merge_mode: str = 'only_missing',
        allow_mixed: bool = False, preview: bool = False, expected_updated: str | None = None,
    ):
        from starlette.concurrency import run_in_threadpool
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 80 * 1024 * 1024:
                raise HTTPException(413, '存档文件超过 80 MB 限制')
            raw.extend(chunk)
        return await run_in_threadpool(
            interface_archives.import_archive_bundle, store, bytes(raw),
            preview=preview, allow_mixed=allow_mixed, expected_updated=expected_updated, target_archive_id=target_archive_id or None, name=name or None,
            tag=tag or None, merge_mode=merge_mode,
        )

    @app.post('/api/interface/archives/{archive_id}/recapture-case', status_code=201)
    def recapture_interface_archive_case(archive_id: str, data: ArchiveRecaptureCaseInput):
        arc = interface_archives.get_archive(store, archive_id)
        obj_id = (data.object_id or arc.get('object_id') or '').strip()
        model = (data.model or arc.get('model') or '').strip()
        provider = (data.provider_name or arc.get('provider_name') or 'unknown').strip() or 'unknown'
        channel = data.channel if data.channel is not None else (arc.get('channel') or '')
        if not obj_id or not store.rows('SELECT 1 FROM objects WHERE id=?', (obj_id,)):
            raise HTTPException(422, '该存档未绑定有效测试对象（可能已删除），请前往「采集 / 重测存档」重选对象后再采集')
        if not model:
            raise HTTPException(422, '该存档未绑定模型名称，请前往「采集 / 重测存档」填写模型后再采集')
        opts = {
            'operation': 'record',
            'profile': arc['profile'],
            'provider-name': provider,
            'archive-id': archive_id,
            'skip-existing': '0',
            'timeout': (data.timeout or str(interface.DEFAULTS['timeout'])),
        }
        if channel:
            opts['channel'] = channel
        task_input = TaskInput(
            object_id=obj_id,
            model=model,
            mode='consistency',
            case_ids=[data.case_id],
            options=opts,
        )
        return enqueue(task_input)

    @app.post('/api/interface/offline-compare', status_code=201)
    def offline_compare_interface(data: OfflineCompareInput):
        return interface_archives.run_offline_compare(
            store,
            source_a=data.source_a.model_dump(exclude_none=True),
            source_b=data.source_b.model_dump(exclude_none=True),
            case_ids=data.case_ids,
            official_pair=data.official_pair,
        )

    @app.get('/api/targets')
    def target_preferences():
        return targets.preferences(store)

    @app.post('/api/objects/{object_id}/models')
    def discover_models(object_id: str, data: ModelsInput):
        obj, secrets = resolve_object(object_id, expected=data.object_updated)
        with runner.manual_probe():
            return {'models': targets.discover(obj['url'], secrets.get('api_key', ''), data.channel)}

    @app.get('/api/objects')
    def objects():
        return [{**{k: row[k] for k in ('id', 'name', 'url', 'anthropic_url', 'updated')}, 'is_official': bool(row['is_official']), 'has_api_key': bool(store.decrypt(row['secret']).get('api_key'))} for row in store.rows('SELECT * FROM objects ORDER BY updated DESC')]

    def put_object(data, object_id=None):
        name = data.name.strip()
        if not name:
            raise ValueError('请填写对象名称')
        url = engine.base_url(data.url)
        anthropic_url = engine.base_url(data.anthropic_url) if data.anthropic_url and data.anthropic_url.strip() else ''
        old = store.rows('SELECT * FROM objects WHERE id=?', (object_id,)) if object_id else []
        if object_id and not old:
            raise HTTPException(404, '测试对象不存在')
        key = data.api_key if data.api_key is not None else store.decrypt(old[0]['secret']).get('api_key', '') if old else ''
        if any(ord(c) < 32 for c in key):
            raise ValueError('密钥不能包含换行或控制字符')
        object_id = object_id or uuid.uuid4().hex
        ts = now()
        official = data.is_official if data.is_official is not None else bool(old and old[0]['is_official'])
        try:
            store.execute('INSERT INTO objects(id,name,url,secret,updated,anthropic_url,is_official) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,url=excluded.url,secret=excluded.secret,updated=excluded.updated,anthropic_url=excluded.anthropic_url,is_official=excluded.is_official', (object_id, name, url, store.encrypt({'api_key': key}), ts, anthropic_url, official))
        except sqlite3.IntegrityError:
            raise HTTPException(409, '对象名称已存在') from None
        return {'id': object_id, 'name': name, 'url': url, 'anthropic_url': anthropic_url,
                'updated': ts, 'is_official': official, 'has_api_key': bool(key)}

    @app.post('/api/objects', status_code=201)
    def add_object(data: ObjectInput):
        return put_object(data)

    @app.patch('/api/objects/{object_id}')
    def edit_object(object_id: str, data: ObjectInput):
        return put_object(data, object_id)

    @app.delete('/api/objects/{object_id}')
    def delete_object(object_id: str, updated: str | None = None):
        with store.lock, store.db:
            if updated is not None and not store.db.execute(
                'SELECT 1 FROM objects WHERE id=? AND updated=?', (object_id, updated)
            ).fetchone():
                raise HTTPException(409, '该测试对象已被修改或删除，请取消并刷新列表后重新确认。')
            store.db.execute('DELETE FROM target_models WHERE object_id=?', (object_id,))
            store.db.execute('DELETE FROM target_routes WHERE object_id=?', (object_id,))
            store.db.execute('DELETE FROM objects WHERE id=?', (object_id,))
        return {'deleted': True}

    def resolve_object(object_id, source=None, side='a', expected=None):
        if source:
            original = store.task(source, private=True)
            if side == 'a':
                return original['object'], original['secrets']
            if original.get('target_b'):
                return original['target_b'], {'api_key': original['secrets'].get('api_key_b', '')}
        rows = store.rows('SELECT * FROM objects WHERE id=?', (object_id,))
        if expected is not None and (not rows or rows[0]['updated'] != expected):
            raise HTTPException(409, '测试对象已修改或删除，请重新选择并核对地址、原厂标记后再试')
        if not rows:
            raise ValueError('请选择已保存的测试对象')
        row = rows[0]
        obj = {'id': row['id'], 'name': row['name'], 'url': row['url'], 'is_official': bool(row['is_official'])}
        if row['anthropic_url']:
            obj['anthropic_url'] = row['anthropic_url']
        return obj, store.decrypt(row['secret'])

    @app.post('/api/connectivity')
    def check_connection(data: ConnectionCheckInput):
        model = data.model.strip()
        if not model or any(ord(c) < 32 for c in model):
            raise ValueError('请填写有效模型名称')
        obj, secrets = resolve_object(data.object_id, data.replay_id, data.side, data.object_updated)
        raw_key = secrets.get('api_key', '')
        effective_key = engine.apply_channel(raw_key, data.channel)
        with runner.manual_probe():
            res = connectivity.check(engine.protocol_base_url(obj, data.protocol), model, data.protocol, effective_key)
        if res.get('message'):
            res['message'] = redact(res['message'], {'api_key': raw_key, 'effective': effective_key})
        return res

    def judge_check(options, key):
        if not key or not key.strip():
            raise ValueError('请填写裁判模型 API 密钥；重放时可留空沿用原任务密钥')
        if any(ord(c) < 32 for c in key):
            raise ValueError('裁判模型密钥不能包含控制字符')
        config = engine.judge_config(options)
        return connectivity.check(config['url'], config['model'], 'openai', key)

    @app.post('/api/judge-connectivity')
    def check_judge_connection(data: JudgeCheckInput):
        key = data.api_key
        if key is None and data.replay_id:
            key = store.task(data.replay_id, private=True)['secrets'].get('judge_api_key', '')
        with runner.manual_probe():
            return judge_check({'judge-model': data.model, 'judge-url': data.url}, key)

    def environment_spec(data):
        raw = data.model_dump()
        scope = raw.pop('scope')
        if scope == 'environment':
            registry, excluded = engine.registry()
            chosen = [d for d in registry if d not in excluded] if raw['all'] else raw['datasets']
            if set(chosen) - registry.keys():
                raise ValueError('请选择框架支持的数据集')
            return {'mode': raw['mode'], 'model': raw['model'], 'datasets': chosen if raw['mode'] == 'eval' else [], 'options': {}}
        raw.update(object_id='', model=raw['model'].strip() or 'environment-check', protocol='openai')
        # Sandbox connectivity is separate; data loading never starts a sandbox or a model.
        if 'swe_bench_pro' in raw['datasets'] and not raw['options'].get('sandbox'):
            raw['options']['sandbox'] = '{}'
        return engine.normalize_spec(raw)

    @app.post('/api/environment/check', status_code=202)
    def check_environment(data: EnvironmentInput):
        with runner.manual_probe(environment=True):
            return environment.start(environment_spec(data), scope=data.scope)

    @app.post('/api/environment/prepare', status_code=202)
    def prepare_environment(data: EnvironmentInput):
        return environment.start(environment_spec(data), prepare=True, scope=data.scope)

    @app.post('/api/environment/evalscope', status_code=202)
    def prepare_evalscope(data: EngineVersionInput):
        if data.scope != 'environment':
            raise HTTPException(422, '版本准备属于运行环境')
        spec = environment_spec(EnvironmentInput(**data.model_dump(exclude={'version'})))
        return environment.start(spec, prepare=True, scope='environment', evalscope_version=data.version)

    @app.post('/api/environment/stop')
    def stop_environment():
        return environment.stop()

    @app.post('/api/environment/stop-item')
    def stop_environment_item(data: StopItemInput):
        return environment.stop_item(data.item_id)

    @app.post('/api/environment/readiness')
    def environment_readiness(data: EnvironmentInput):
        return environment.readiness(environment_spec(data.model_copy(update={'scope': 'data'})))

    @app.post('/api/environment/cleanup-preview')
    def cleanup_preview(data: EnvironmentInput):
        selected = data.all or data.datasets if data.mode == 'eval' else data.options.get('bucket') or data.options.get('perf-command') == 'bench-all'
        spec = environment_spec(data if selected else data.model_copy(update={'scope': 'environment'}))
        return environment.preview_cleanup(data.scope, spec)

    @app.post('/api/environment/cleanup', status_code=202)
    def cleanup_environment(data: CleanupInput):
        return environment.clean(data.plan_id)

    @app.get('/api/environment')
    def environment_status():
        return environment.snapshot()

    @app.get('/api/system/stats')
    def system_stats(light: bool = False):
        from .system_stats import collect_all, collect_light
        if light:
            return collect_light()
        pids = [(pid, '测试任务 #' + tid[:8]) for tid, pid in runner.active_pids().items()]
        if environment.process and hasattr(environment.process, 'pid'):
            try:
                if environment.process.poll() is None:
                    pids.append((environment.process.pid, '环境准备'))
            except (OSError, AttributeError):
                pass
        with environment.workers_lock:
            for key, worker in list(environment.workers.items()):
                wproc = worker.process
                if wproc is not None:
                    try:
                        if wproc.poll() is None:
                            pids.append((wproc.pid, key))
                    except (OSError, AttributeError):
                        pass
        return collect_all(active_pids=pids)

    def validate_start(spec, obj, secrets, target_b=None, *, cancel=None):
        # Submission is offline. The scheduler owns the slot before any model request.
        def check_stop():
            if cancel is not None:
                runner.wait_for_capacity(cancel)

        check_stop()
        if cancel is None and environment.busy():
            raise HTTPException(409, '环境操作正在进行，请结束后再开始测试')
        raw_key_a = secrets.get('api_key', '')
        effective_key_a = engine.apply_channel(raw_key_a, spec.get('options', {}).get('channel'))
        if spec['mode'] == 'consistency':
            if not interface.readiness()['ready']:
                raise HTTPException(409, '接口模块依赖版本不符，请按 web/requirements.txt 准备网页环境')
            op_now = spec.get('options', {}).get('operation', 'direct')
            label_a = '待测平台 B' if op_now == 'compare' else ('采集平台' if op_now == 'record' else '平台 A')
            targets = [(label_a, obj, spec['model'], effective_key_a, raw_key_a)]
            if target_b is not None:
                raw_key_b = secrets.get('api_key_b', '')
                effective_key_b = engine.apply_channel(raw_key_b, (spec.get('target_b') or {}).get('channel'))
                targets.append(('平台 B', target_b, spec['target_b']['model'], effective_key_b, raw_key_b))
            if cancel is None:
                return
            for label, target, model, key, raw_key in targets:
                for protocol in interface.plan(spec)['protocols']:
                    check_stop()
                    connection = connectivity.check(engine.protocol_base_url(target, protocol), model, protocol, key)
                    if not connection['ready']:
                        safe_msg = redact(connection.get('message', ''), {'raw': raw_key, 'eff': key})
                        raise HTTPException(409, '开始前连通性检查失败（' + label + ' · ' + interface.PROTOCOLS[protocol] + '）：' + safe_msg)
            return
        needs_judge = engine.requires_judge(spec)
        if needs_judge and not secrets.get('judge_api_key', '').strip():
            raise ValueError('所选数据集需要裁判模型 API 密钥')
        if not engine.readiness()['ready']:
            raise HTTPException(409, '评测依赖尚未安装，请运行 web/install-engine.sh 后重试')
        missing = engine.missing_perf_data(spec)
        if missing:
            raise HTTPException(409, '压测数据尚未下载：' + '、'.join(missing) + '。请按 WEB_README.md 下载对应 Git LFS 数据')
        if cancel is None:
            active = store.rows("SELECT 1 FROM tasks WHERE status IN ('queued','running') LIMIT 1")
            if not active and not environment.validated(spec):
                raise HTTPException(409, '请先完成运行环境和当前数据的检查，依赖变更后重查环境，数据检查超过 5 分钟后重查数据')
            return
        environment.validate_for_run(spec, cancel)
        check_stop()
        connection = connectivity.check(engine.protocol_base_url(obj, spec['protocol']), spec['model'], spec['protocol'], effective_key_a)
        if not connection['ready']:
            safe_msg = redact(connection.get('message', ''), {'raw': raw_key_a, 'eff': effective_key_a})
            raise HTTPException(409, '开始前连通性检查失败：' + safe_msg)
        if needs_judge:
            check_stop()
            judge = judge_check(spec['options'], secrets['judge_api_key'])
            if not judge['ready']:
                raise HTTPException(409, '裁判模型连通性检查失败，任务未启动：' + judge['message'])
        return connection.get('url')

    def enqueue(data, source=None, retry_of=None):
        # Do not let environment maintenance start while saving an incoming task.
        with operation_gate:
            return enqueue_checked(data, source, retry_of=retry_of)

    def validate_queued(task, cancel):
        # Use only private copies saved on submission, even after a restart.
        folder = store.directory / 'tasks' / task['id']
        if task.get('baseline_ref'):
            baselines.frozen(store, task)
        if task.get('retest_of'):
            retest.load_snapshot(store, task)
        if task.get('reference_identity') or task.get('reference_digest'):
            path = folder / 'reference.json'
            if not path.is_file() or path.is_symlink():
                raise ValueError('接口对照快照缺失')
            reference = json.loads(path.read_text())
            if (reference.get('identity') != task.get('reference_identity')
                    or task.get('reference_digest') and baselines.digest(reference) != task['reference_digest']):
                raise ValueError('接口对照快照校验失败')
        spec = task['spec']
        judge = (task.get('execution') or {}).get('judge')
        if judge:
            spec = dict(spec, options={**spec['options'], 'judge-model': judge['model'], 'judge-url': judge['url']})
        return validate_start(spec, task['object'], task['secrets'], task.get('target_b'), cancel=cancel)

    runner.preflight = validate_queued

    def enqueue_checked(data, source=None, retry_of=None):
        if source and store.task(source).get('retest_of'):
            raise ValueError('复测仅保留所选范围，请从原始任务重放或复测')
        spec = normalize_task(data)
        obj, secrets = resolve_object(spec['object_id'], source, expected=data.object_updated)
        targets.bind(store, spec, data, store.task(source)['spec'] if source else None)
        target_b = None
        if spec['mode'] == 'consistency' and spec['options']['operation'] == 'direct':
            target_b, second_secrets = resolve_object(spec['target_b']['object_id'], source, 'b', data.target_b_updated)
            secrets['api_key_b'] = second_secrets.get('api_key', '')
        if data.judge_api_key is not None:
            secrets['judge_api_key'] = data.judge_api_key
        if any(any(ord(c) < 32 for c in v) for v in secrets.values()):
            raise ValueError('密钥不能包含控制字符')
        skipped_from_archive = []
        archive_updated = None
        archive_classification = None
        if spec['mode'] == 'consistency':
            opts = spec['options']
            op = opts['operation']
            if op == 'offline_compare':
                raise ValueError('离线对比请使用 /api/interface/offline-compare 接口')
            if op == 'record' and opts.get('archive-id'):
                rec_plan = interface_archives.plan_record_skip(
                    store, opts['archive-id'], opts['profile'], spec['case_ids'],
                    skip_existing=(opts.get('skip-existing', '1') != '0'),
                )
                if not rec_plan['run_ids']:
                    raise ValueError(f"所选 {len(spec['case_ids'])} 项用例在存档「{rec_plan['archive_name']}」中均已有有效记录，无需重复采集。如需重测，请取消勾选「跳过已有有效用例」。")
                skipped_from_archive = rec_plan['skip_ids']
                spec['case_ids'] = rec_plan['run_ids']
                spec['protocols'] = rec_plan['run_protocols']
            target_id = opts.get('archive-id' if op == 'record' else 'sync-archive-id')
            target_name = opts.get('archive-name' if op == 'record' else 'sync-archive-name')
            if target_name and not target_id:
                interface_archives.ensure_new_name(store, target_name)
            if target_id:
                if opts.get('reference') == 'archive:' + target_id:
                    raise ValueError('平台 B 的结果不能同步到本次参考存档')
                arc = interface_archives.get_archive(store, target_id)
                if arc['profile'] != opts['profile']:
                    raise ValueError('同步写入的目标存档与当前厂商套件不一致')
                prefix = 'archive' if op == 'record' else 'sync-archive'
                interface_archives.check_target_classification(
                    arc, opts.get(prefix + '-standard-model'), opts.get(prefix + '-source-kind'))
                archive_updated = arc['updated']
                # Keep the measurement's identity even if its destination is later reclassified.
                archive_classification = dict(id=target_id, standard_model=arc.get('standard_model') or '',
                                              source_kind=arc['source_kind'])
                origin = spec.get('target_b') or dict(model=spec['model'], provider_name=opts.get('provider-name'))
                binding = {**(target_b or obj), **origin, 'channel': (origin if target_b else opts).get('channel', '')}
                conflicts = interface_archives.source_differences(arc, binding)
                if conflicts and opts.get('allow-mixed') != '1':
                    raise HTTPException(409, '存档来源不一致，请确认后合并：' + '、'.join(conflicts))
        ref_source = None if data.latest_reference else source
        reference = interface.reference_snapshot(store, spec, ref_source) if spec['mode'] == 'consistency' else None
        baseline = None
        if spec['mode'] != 'consistency' and not data.independent:
            # Older clients may still explicitly request a reference or replay
            # an existing snapshot. A missing selection no longer means "latest".
            if source and not data.latest_reference and not data.baseline:
                prior = store.task(source)
                if prior['spec']['mode'] != spec['mode']:
                    raise ValueError('不能跨模块复用基线快照')
                baseline = baselines.frozen(store, prior)
            if data.baseline or data.latest_reference:
                baseline = baselines.select(store, spec, data.baseline or ('latest' if data.latest_reference else ''),
                                            data.baseline_model, _load_perf_results)
        if spec['mode'] == 'perf' and baseline is None and data.independent:
            measurements.validate_tokenizer(spec)
        extra = {}
        if retry_of and (execution := store.task(retry_of).get('execution')):
            extra['execution'] = dict(execution, datasets={ds: execution['datasets'][ds] for ds in spec['datasets']})
        if archive_updated:
            extra['archive_updated'] = archive_updated
        if archive_classification:
            extra['archive_classification'] = archive_classification
        if skipped_from_archive:
            extra['skipped_from_archive'] = skipped_from_archive
        return submit_locked(spec, obj, secrets, extra, source=source, retry_of=retry_of, target_b=target_b,
                             reference=reference, baseline=baseline)

    def submit_locked(spec, obj, secrets, extra, *, source=None, retry_of=None, target_b=None,
                      reference=None, baseline=None, frozen_retest=None):
        """Persist the full input before making the task visible to the dispatcher."""
        validate_start(spec, obj, secrets, target_b)
        task_id = uuid.uuid4().hex
        provenance = baselines.provenance(spec)
        payload = {**extra, 'spec': spec, 'object': obj, 'replay_of': source if not retry_of else None,
                   'retry_of': retry_of, 'framework_commit': provenance['commit'], 'provenance': provenance}
        if spec['mode'] in ('eval', 'perf') and baseline is None:
            payload['independent'] = True
            if 'execution' not in payload:
                payload['execution'] = measurements.freeze(spec, provenance)
            (store.directory / 'tasks' / task_id).mkdir(parents=True, exist_ok=True)
        if frozen_retest is not None:
            retest.snapshot(store.directory / 'tasks' / task_id, frozen_retest)
        if baseline is not None:
            if spec['mode'] == 'eval' and eval_options.KEYS.intersection(spec['options']) and 'execution' not in payload:
                payload['execution'] = measurements.freeze(spec, provenance)
            baselines.save_snapshot(store.directory / 'tasks' / task_id, payload, baseline)
        if reference is not None and reference.get('identity'):
            payload['reference_identity'] = reference['identity']
        if target_b is not None:
            payload['target_b'] = target_b
        if reference is not None:
            folder = store.directory / 'tasks' / task_id
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'reference.json').write_text(json.dumps(reference, ensure_ascii=False))
            payload['reference_digest'] = baselines.digest(reference)
        created = now()
        with store.lock, store.db:
            store.db.execute('INSERT INTO tasks(id,payload,secrets,status,created) VALUES(?,?,?,?,?)',
                             (task_id, json.dumps(payload), store.encrypt(secrets), 'queued', created))
            if not source and frozen_retest is None:
                targets.remember(store.db, spec, created)
        task = store.task(task_id)
        runner.annotate([task])
        runner.wake.set()
        return task

    @app.post('/api/tasks', status_code=201)
    def start_task(data: TaskInput):
        return enqueue(data)

    @app.post('/api/tasks/{task_id}/replay', status_code=201)
    def replay(task_id: str, data: TaskInput):
        return enqueue(data, task_id)

    @app.get('/api/tasks/{task_id}/retest')
    def retest_plan(task_id: str, reference_id: str = ''):
        return retest.plan(store, store.task(task_id), reference_id)[0]

    @app.post('/api/tasks/{task_id}/retest/environment')
    def retest_environment(task_id: str, data: retest.Selection):
        from .environment import runtime_spec
        run, _, _ = retest.prepare(store, store.task(task_id), data)
        if run['spec']['mode'] == 'consistency':
            raise ValueError('接口复测无需检查评测数据')
        return runtime_spec(run['spec'])

    @app.post('/api/tasks/{task_id}/retest', status_code=201)
    def start_retest(task_id: str, data: retest.Selection):
        with operation_gate:
            run, extra, frozen = retest.prepare(store, store.task(task_id), data)
            return submit_locked(run['spec'], run['object'], run['secrets'], extra,
                                 baseline=run.get('baseline'), reference=run.get('reference'), frozen_retest=frozen)

    retryable_cache: dict[str, tuple] = {}
    retryable_cache_lock = threading.Lock()

    def _eval_dir_sig(eval_dir: Path):
        try:
            st = eval_dir.stat()
            children = []
            with os.scandir(eval_dir) as it:
                for entry in it:
                    try:
                        est = entry.stat(follow_symlinks=False)
                        children.append((entry.name, est.st_ino, est.st_mtime_ns))
                    except OSError:
                        continue
            children.sort()
            return (st.st_ino, st.st_mtime_ns, tuple(children))
        except OSError:
            return None

    def retryable_failed_datasets(task, folder):
        """Return list of dataset keys in a succeeded eval task that have skipped samples AND retained predictions."""
        if task['status'] != 'succeeded' or task.get('spec', {}).get('mode') != 'eval':
            return []
        eval_dir = folder / 'artifacts' / 'eval'
        if not eval_dir.is_dir():
            return []
        cache_key = str(eval_dir)
        dir_sig = _eval_dir_sig(eval_dir)
        if dir_sig is not None:
            with retryable_cache_lock:
                cached = retryable_cache.get(cache_key)
            if cached is not None and cached[0] == dir_sig:
                _, files_sig, cached_ds = cached
                still_valid = True
                for sp_str, sp_mtime, sp_size, pred_sig in files_sig:
                    try:
                        sst = os.stat(sp_str)
                        if sst.st_mtime_ns != sp_mtime or sst.st_size != sp_size:
                            still_valid = False
                            break
                        if any(os.path.isdir(pd) != existed for pd, existed in pred_sig):
                            still_valid = False
                            break
                    except OSError:
                        still_valid = False
                        break
                if still_valid:
                    return list(cached_ds)
        failed_ds = []
        files_sig = []
        for summary_path in eval_dir.glob('**/all_eval_summary.json'):
            run_dir = summary_path.parent
            try:
                sst = summary_path.stat()
                summary = json.loads(summary_path.read_text(), parse_constant=lambda _: None)
            except (ValueError, OSError):
                continue
            pred_checks = []
            for r in summary.get('results', []):
                ds = r.get('dataset')
                if ds and (r.get('skipped_count') or 0) > 0:
                    pred_dir = run_dir / ds / 'predictions'
                    existed = pred_dir.is_dir()
                    pred_checks.append((str(pred_dir), existed))
                    if existed and ds not in failed_ds:
                        failed_ds.append(ds)
            files_sig.append((str(summary_path), sst.st_mtime_ns, sst.st_size, tuple(pred_checks)))
        if dir_sig is not None:
            with retryable_cache_lock:
                if len(retryable_cache) >= 512:
                    retryable_cache.clear()
                retryable_cache[cache_key] = (dir_sig, tuple(files_sig), tuple(failed_ds))
        return failed_ds

    def retryable_failed(task, folder):
        return bool(retryable_failed_datasets(task, folder))

    @app.post('/api/tasks/{task_id}/retry-failed', status_code=201)
    def retry_failed(task_id: str):
        source = store.task(task_id)
        failed_datasets = retryable_failed_datasets(source, store.directory / 'tasks' / task_id)
        if not failed_datasets:
            raise HTTPException(409, '仅支持有失败样本且预测结果仍保留的已完成评测')
        data = TaskInput(object_id=source['spec']['object_id'], model=source['spec']['model'],
                         mode=source['spec']['mode'], protocol=source['spec']['protocol'],
                         datasets=failed_datasets, all=False,
                         options=eval_options.restrict(source['spec']['options'], failed_datasets))
        return enqueue(data, task_id, retry_of=task_id)

    @app.get('/api/tasks')
    def tasks():
        with operation_gate:
            result = store.all_tasks()
            runner.annotate(result)
        for task in result:
            folder = store.directory / 'tasks' / task['id']
            if task['status'] in ('queued', 'running'):
                task['progress'] = task_progress(task, folder)
            task['can_continue'] = task['status'] == 'interrupted' and task.get('spec', {}).get('mode') == 'eval' and (folder / 'work').exists()
            task['can_retry_failed'] = not task.get('retest_of') and retryable_failed(task, folder)
        return result

    def task_folder(task_id):
        store.task(task_id)
        return store.directory / 'tasks' / task_id

    def apply_reference(task, latest=False, *, allow_missing=False):
        spec = task['spec']
        if spec['mode'] == 'consistency' or (task.get('independent') and not latest):
            return
        if latest:
            ref = baselines.select(store, spec, 'latest', '', _load_perf_results, newest=True)
            task['baseline_label'] = '离线重算 · ' + ref['label']
        else:
            try:
                ref = baselines.frozen(store, task)
            except ValueError:
                if not allow_missing:
                    raise
                ref = {'rows': [], 'perf': {}, 'bands': {}, 'ratio': 0.6, 'label':'快照损坏或缺失 · 暂停比较，请按最新基线离线重算'}
            task['baseline_label'] = ref['label'] if ref else '历史基线未知 · 仅展示当前参考值'
        if spec['mode'] == 'eval':
            task['baseline_rows'] = ref['rows'] if ref else baseline_lookup()['rows']
        elif ref:
            task['perf_reference'] = ref

    @app.get('/api/tasks/{task_id}/baseline')
    def task_baseline(task_id: str):
        task = store.task(task_id)
        return {'reference': baselines.frozen(store, task), 'provenance': task.get('provenance'),
                'config': task['spec']}

    @app.get('/api/tasks/{task_id}')
    def task_detail(task_id: str):
        with operation_gate:
            task = store.task(task_id)
            runner.annotate([task])
        folder = task_folder(task_id)
        task['progress'] = task_progress(task, folder)
        task['can_continue'] = task['status'] == 'interrupted' and task.get('spec', {}).get('mode') == 'eval' and (folder / 'work').exists()
        task['can_retry_failed'] = not task.get('retest_of') and retryable_failed(task, folder)
        if task.get('retest_of') and task['status'] not in ('queued', 'running'):
            try:
                task['retest_comparison'] = retest.comparison(store, task)
            except (OSError, ValueError, KeyError, TypeError):
                task['retest_error'] = '无法核对原任务快照或复测结果，请检查留存文件。'
        root = folder / 'artifacts'
        task['artifacts'] = [{'path': str(p.relative_to(root)), 'size': p.stat().st_size} for p in sorted(root.rglob('*')) if p.is_file()]
        summaries = []
        for p in root.glob('**/all_eval_summary.json'):
            try:
                summaries.extend(json.loads(p.read_text(), parse_constant=lambda _: None).get('results', []))
            except (ValueError, OSError):
                continue
        apply_reference(task, allow_missing=True)
        task['eval_results'] = summaries
        if task['spec']['mode'] == 'perf' and task['status'] == 'running':
            live = compare_perf.result_root(folder, task)
            task['perf_stages'] = perf_stages(live) if live else []
        task['perf_results'] = _load_perf_results(folder, task)
        if task.get('independent'):
            if task['spec']['mode'] == 'eval':
                from . import assessment
                task['measurement'] = (compare_eval._task_scores(store, task)
                                       if task['status'] in ('queued', 'running') else assessment.raw(store, task)['data'])
            else:
                task['measurement'] = compare_perf.single(folder, task)
        if task['spec']['mode'] == 'consistency':
            results = interface.summary(store, task_id)
            if isinstance(results, dict) and task['spec'].get('options', {}).get('operation') == 'compare':
                results['reference_cases'] = interface_archives.reference_case_summaries(folder, results)
            task['interface_results'] = results
        return task

    @app.get('/api/tasks/{task_id}/logs')
    def logs(task_id: str):
        path = task_folder(task_id) / 'run.log'
        text = ''
        if path.exists():
            size = path.stat().st_size
            offset = max(0, size - 400_000)
            with path.open('rb') as f:
                f.seek(offset)
                raw = f.read().decode(errors='replace')
            if offset > 0 and '\n' in raw[:-1]:
                raw = raw.split('\n', 1)[1]
            text = format_log(raw)
            if len(text) > 100_000:
                tail = text[-100_000:]
                text = tail.split('\n', 1)[1] if '\n' in tail[:-1] else tail
        return {'text': text}

    report_views = interface_view.ReportViews()

    def interface_source(task_id):
        task = store.task(task_id)
        if task['spec']['mode'] != 'consistency': raise HTTPException(404, '此任务没有接口一致性报告')
        folder = store.directory / 'tasks' / task_id
        directory = interface_archives._task_results_dir(folder)
        if folder.is_symlink() or directory.resolve() != folder.resolve() / directory.relative_to(folder):
            raise HTTPException(409, '接口报告路径无效')
        return task, directory

    @app.get('/api/tasks/{task_id}/interface-details')
    def interface_details(task_id: str, version: str, number: int, response: int = 0):
        task, directory = interface_source(task_id)
        if task['status'] in ('queued', 'running'):
            raise HTTPException(409, '任务正在执行，请等待完成')
        try:
            return JSONResponse(interface_view.details(directory, task, version, number, response))
        except (ValueError, KeyError, OSError, TypeError):
            raise HTTPException(409, '无法读取已保存的接口明细')

    @app.get('/api/tasks/{task_id}/interface-report')
    def interface_report(task_id: str, download: int = 0, embedded: bool = False):
        from urllib.parse import quote
        from tvv.consistency.report import render
        task, report_dir = interface_source(task_id)
        try:
            if embedded and not download and task['status'] not in ('queued', 'running'):
                html = report_views.page(report_dir, task)
            else:
                html = render(report_dir, task)
        except (ValueError, KeyError, OSError, TypeError):
            raise HTTPException(409, '报告数据损坏或不完整，无法生成页面')
        if download:
            model_tag = re.sub(r'[^0-9A-Za-z._-]+', '-', str(task.get('spec', {}).get('model') or 'report')).strip('-') or 'report'
            ascii_name = f'interface-report-{model_tag}-{task_id[:8]}.html'
            utf8_name = quote(f'接口一致性报告_{model_tag}_{task_id[:8]}.html')
            return Response(
                html.encode('utf-8'),
                media_type='text/html; charset=utf-8',
                headers={'Content-Disposition': f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_name}'},
            )
        return Response(html, media_type='text/html', headers={'X-Frame-Options': 'SAMEORIGIN', 'Content-Security-Policy': "sandbox allow-scripts allow-downloads allow-modals; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none'; frame-ancestors 'self'"})

    @app.get('/api/tasks/{task_id}/report')
    def task_report_endpoint(task_id: str, download: int = 0, latest: bool = False):
        task = store.task(task_id)
        mode = task['spec']['mode']
        if mode == 'consistency':
            return interface_report(task_id, download=download)
        if task.get('independent') and not latest and task['status'] not in ('queued', 'running'):
            from . import assessment
            return assessment_api._response(store, assessment.raw(store, task), 'html', not download, task=task)
        from urllib.parse import quote
        from . import task_report as tr
        apply_reference(task, latest)
        folder = task_folder(task_id)
        root = folder / 'artifacts'
        model_tag = re.sub(r'[^0-9A-Za-z._-]+', '-', str(task.get('spec', {}).get('model') or 'report')).strip('-') or 'report'
        if mode == 'perf':
            # Original engine dashboards use their built-in threshold table only.
            # Keep them downloadable as artifacts even when the selected reference differs.
            native_html = None
            if not latest and not task.get('baseline_ref') and task['status'] not in ('queued', 'running'):
                native_html = tr.find_native_perf_html(root)
            if native_html is not None:
                html_text = native_html.read_text(encoding='utf-8', errors='replace')
            else:
                perf_results = _load_perf_results(folder, task)
                if not perf_results:
                    raise HTTPException(404, '尚无性能测试结果，无法导出报告')
                html_text = tr.render_perf_report(task, perf_results)
            ascii_name = f'perf-report-{model_tag}-{task_id[:8]}.html'
            utf8_name = quote(f'性能测试报告_{model_tag}_{task_id[:8]}.html')
        elif mode == 'eval':
            summaries = []
            for p in root.glob('**/all_eval_summary.json'):
                try:
                    summaries.extend(json.loads(p.read_text(), parse_constant=lambda _: None).get('results', []))
                except (ValueError, OSError):
                    continue
            if not summaries:
                raise HTTPException(404, '尚无精度评测结果，无法导出报告')
            bl_rows = task.get('baseline_rows', [])
            html_text = tr.render_eval_report(task, summaries, bl_rows)
            ascii_name = f'eval-report-{model_tag}-{task_id[:8]}.html'
            utf8_name = quote(f'精度评测报告_{model_tag}_{task_id[:8]}.html')
        else:
            raise HTTPException(404, '不支持该任务类型的报告导出')
        if download:
            return Response(
                html_text.encode('utf-8'),
                media_type='text/html; charset=utf-8',
                headers={'Content-Disposition': f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_name}'},
            )
        return Response(
            html_text.encode('utf-8'),
            media_type='text/html; charset=utf-8',
            headers={'X-Frame-Options': 'SAMEORIGIN', 'Content-Security-Policy': "sandbox allow-scripts allow-downloads allow-modals; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; frame-ancestors 'self'"},
        )

    @app.get('/api/tasks/{task_id}/artifacts/{name:path}')
    def artifact(task_id: str, name: str, download: int = 0):
        root = (task_folder(task_id) / 'artifacts').resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(404, '文件不存在')
        if path.suffix.lower() == '.html':
            if download:
                from urllib.parse import quote
                stem_ascii = re.sub(r'[^0-9A-Za-z._-]+', '-', path.stem).strip('-.') or 'report'
                ascii_name = f'{stem_ascii}.html'
                return Response(
                    path.read_bytes(),
                    media_type='text/html; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(path.name)}'},
                )
            return Response(path.read_bytes(), media_type='text/html; charset=utf-8', headers={'Content-Security-Policy': "sandbox allow-scripts allow-downloads allow-modals; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; form-action 'none'"})
        return FileResponse(path, filename=path.name)

    @app.delete('/api/tasks/{task_id}')
    def delete_task(task_id: str):
        with operation_gate:
            task = store.task(task_id)
            if task['status'] in ('queued', 'running'):
                raise HTTPException(409, '任务仍在运行，结束后可删除')
            history = store.all_tasks()
            if any(t.get('retry_of') == task_id and t['status'] in ('queued','running') for t in history):
                raise HTTPException(409, '补跑任务仍需读取当前结果，请先结束补跑')
            if any(t.get('retest_of') == task_id for t in history):
                raise HTTPException(409, '该任务有关联的复测报告，请先单独删除复测任务')
            folder = task_folder(task_id)
            if folder.exists():
                shutil.rmtree(folder, ignore_errors=False)
            with retryable_cache_lock:
                retryable_cache.pop(str(folder / 'artifacts' / 'eval'), None)
            store.execute('DELETE FROM tasks WHERE id=?', (task_id,))
            return {'deleted': True}


    @app.post('/api/tasks/{task_id}/cancel')
    def cancel_queued_task(task_id: str):
        return runner.cancel_queued(task_id)

    @app.post('/api/tasks/{task_id}/stop')
    def stop_task(task_id: str):
        task = store.task(task_id)
        if task['status'] == 'queued':
            # Older clients use stop for queued jobs. Never stop a job that
            # already won the race with a queue cancellation.
            return runner.cancel_queued(task_id)
        if task['status'] != 'running':
            raise HTTPException(409, '任务不在运行状态')
        if runner.stop_task(task_id):
            return {'stopped': True}
        raise HTTPException(409, '未能终止任务')

    @app.post('/api/tasks/{task_id}/pause')
    def pause_task(task_id: str):
        task = store.task(task_id)
        if task['status'] != 'running':
            raise HTTPException(409, '任务不在运行状态')
        if runner.set_paused(task_id, True):
            return {'paused': True}
        raise HTTPException(409, '未能暂停任务')

    @app.post('/api/tasks/{task_id}/resume')
    def resume_task(task_id: str):
        task = store.task(task_id)
        if task['status'] != 'running':
            raise HTTPException(409, '任务不在运行状态')
        if runner.set_paused(task_id, False):
            return {'resumed': True}
        raise HTTPException(409, '未能恢复任务')

    @app.post('/api/tasks/{task_id}/continue')
    def continue_task(task_id: str):
        with operation_gate:
            task = store.task(task_id, private=True)
            if task['status'] != 'interrupted':
                raise HTTPException(409, '只有已中断的任务可以继续')
            if task['spec']['mode'] != 'eval':
                raise HTTPException(409, '框架性能压测不支持缓存续跑，请使用重放')
            folder = store.directory / 'tasks' / task_id / 'work'
            if not folder.exists():
                raise HTTPException(409, '任务工作目录已被清理，无法续跑，请使用重放')
            spec = engine.normalize_spec(task['spec'])
            validate_start(spec, task['object'], task['secrets'])
            if runner.resume_interrupted(task_id):
                return {'continued': True}
            raise HTTPException(409, '未能恢复任务')

    @app.get('/api/official-baselines')
    def official_baselines():
        versions, default = store.updates['eval'].catalog()
        perf, perf_default = store.updates['perf'].catalog()
        return dict(latest=default, versions=list(versions.values()), bands=baselines.BANDS,
                    perf_latest=perf_default, perf_versions=list(perf.values()))

    @app.get('/api/official-baselines/updates')
    def official_update_status(mode: BaselineMode = 'eval'):
        return store.updates[mode].status()

    @app.post('/api/official-baselines/check')
    def check_official_updates(mode: BaselineMode = 'eval'):
        return store.updates[mode].check()

    @app.post('/api/official-baselines/confirm')
    def confirm_official_update(data: ConfirmOfficialUpdate, mode: BaselineMode = 'eval'):
        return store.updates[mode].confirm(data.upstream, data.current)

    @app.post('/api/official-baselines/activate')
    def activate_official_version(data: ActivateOfficialVersion, mode: BaselineMode = 'eval'):
        return store.updates[mode].activate(data.version, data.current)

    @app.post('/api/official-baselines/copy', status_code=201)
    def copy_official(data: OfficialCopy):
        return baselines.copy_to_custom(store, **data.model_dump())

    @app.get('/api/baselines')
    def list_baselines():
        rows = store.rows('SELECT model,dataset,score,source,updated FROM baselines ORDER BY dataset,model')
        by_dataset = {}
        for r in rows:
            r['scope'] = baseline_restore.source_scope(r['source'])
            by_dataset.setdefault(r['dataset'], []).append(r)
        datasets = []
        for ds_id, entries in by_dataset.items():
            datasets.append({
                'dataset_id': ds_id,
                'entries': sorted(entries, key=lambda e: -e['score']),
                'updated': max(e['updated'] for e in entries),
            })
        models = sorted(set(r['model'] for r in rows))
        return {'datasets': datasets, 'models': models}

    @app.get('/api/baselines/lookup')
    def baseline_lookup():
        rows = store.rows('SELECT dataset,model,score FROM baselines')
        by_dataset = {}
        for r in rows:
            by_dataset.setdefault(r['dataset'], {})[r['model']] = r['score']
        return {'rows': [{'dataset_id': ds, 'scores': scores}
                         for ds, scores in by_dataset.items()]}

    @app.post('/api/baselines', status_code=201)
    def upsert_baseline(data: BaselineEntry):
        with store.baseline_change('手动录入') as db:
            existing = db.execute('SELECT source FROM baselines WHERE model=? COLLATE NOCASE',
                                  (data.model,)).fetchall()
            if any(baseline_restore.source_scope(r[0]) == 'measured' for r in existing):
                raise HTTPException(409, '该名称已用于本地实测基线，请另取名称')
            db.execute('INSERT OR REPLACE INTO baselines VALUES(?,?,?,?,?)',
                       (data.model.strip(), data.dataset.strip(), data.score, 'manual', now()))
        return {'ok': True}

    @app.post('/api/perf-baselines/coverage')
    def performance_coverage(data: PerformanceCoverage):
        spec = engine.normalize_spec(dict(mode='perf', object_id='', model=data.model,
                                          protocol='openai', options=data.options))
        if data.baseline == 'pinned':
            prior = store.task(data.replay_id or '')
            if prior['spec']['mode'] != 'perf':
                raise ValueError('请选择性能任务的基线快照')
            doc = baselines.frozen(store, prior)
            if not doc:
                raise ValueError('原任务未记录参考快照')
        else:
            doc = baselines.select(store, spec, data.baseline, data.baseline_model, _load_perf_results)
        return perf_measurements.coverage(doc, spec['options'])

    @app.get('/api/perf-baselines/measurements/{row_id}/versions')
    def performance_versions(row_id: str):
        return {'versions': perf_measurements.versions(store, row_id)}

    @app.delete('/api/perf-baselines/measurements/{row_id}')
    def remove_measurement(row_id: str):
        with store.baseline_change('删除本地性能实测场景') as db:
            row = perf_measurements.find(store, row_id)
            perf_measurements.remove(db, row)
        return {'ok': True}

    @app.post('/api/perf-baselines/recover')
    def verify_performance(data: PerformanceRecovery):
        row = perf_measurements.find(store, data.id)
        if row['ready']:
            raise ValueError('该记录的来源和准入指标已完整，无需补齐')
        task, values, token = perf_measurements.verify_legacy(store, row)
        if data.token is None:
            return {'token': token, 'values': [values[k] for k in baselines.METRICS]}
        if token != data.token or not data.kind or not data.standard_model.strip():
            raise ValueError('请重新核对原报告并确认标准模型与来源')
        stage = f"{row['bucket']}·并发{row['parallel']}"
        with store.baseline_change('核对历史性能实测 · ' + task['id'][:8]) as db:
            return perf_measurements.store_stages(db, store, task, data.standard_model, data.kind,
                                                  {stage: values}, now(), replace=row)

    def performance_candidates(task):
        if task['spec']['mode'] != 'perf':
            raise ValueError('请使用性能压测任务')
        results = _load_perf_results(store.directory / 'tasks' / task['id'], task)
        return perf_measurements.importable(task, results, PERF_METRICS)

    @app.get('/api/perf-baselines/tasks/{task_id}/stages')
    def performance_stages(task_id: str):
        task = store.task(task_id)
        candidates = performance_candidates(task)
        return dict(**perf_measurements.identity(task),
                    stages=[dict(scenario=sc, missing=perf_measurements.missing(scores))
                            for sc, scores in candidates.items()])

    @app.post('/api/baselines/import')
    def import_baseline(data: BaselineImport):
        task = store.task(data.task_id)
        if task['spec']['mode'] == 'perf':
            stages = performance_candidates(task)
            if data.stages is None and task['status'] != 'succeeded':
                raise HTTPException(409, '请只勾选已完成且有成功请求的压测阶段')
            if data.stages is not None:
                if not data.stages or not set(data.stages) <= stages.keys():
                    raise HTTPException(409, '请只勾选已完成且有成功请求的压测阶段')
                stages = {sc: stages[sc] for sc in data.stages}
            if not stages:
                raise HTTPException(409, '该任务无可导入的实测阶段')
            with store.baseline_change('性能任务导入 · ' + task['id'][:8]) as db:
                return perf_measurements.store_stages(db, store, task, data.standard_model or data.model,
                                                      data.kind, stages, now())
        if task['status'] != 'succeeded' or task['spec']['mode'] != 'eval':
            raise HTTPException(409, '只能从已成功的评测任务导入基线')
        model_name = data.model.strip() or task['spec'].get('standard_model') or task['spec']['model']
        updated = now()
        source = f'{data.kind}:{data.task_id}'
        eval_entries = []
        for row in compare_eval._task_scores(store, task)['scores']:
            if row['score'] is None:
                continue
            # Older CIDEr imports may be scaled. Keep the unit with the row
            # through backups/restores without rewriting existing baselines.
            origin = source + ':raw' if row['unit'] == '原始分' else source
            eval_entries.append((model_name, row['id'], row['score'], origin, updated))
        if not eval_entries:
            raise HTTPException(409, '该任务无可导入的结果')
        with store.baseline_change(f'任务导入: {data.task_id[:8]}') as db:
            prior = db.execute('SELECT DISTINCT source FROM baselines WHERE model=? COLLATE NOCASE',
                               (model_name,)).fetchall()
            if any(r['source'].split(':')[0] != data.kind for r in prior):
                raise HTTPException(409, '同名模型已有其他来源的数据，请使用不同的自定义模型名称')
            db.executemany('INSERT OR REPLACE INTO baselines VALUES(?,?,?,?,?)', eval_entries)
        return {'imported': len(eval_entries), 'perf_imported': 0, 'model': model_name}

    @app.delete('/api/baselines')
    def delete_baseline(model: str, dataset: str, scope: Literal['measured', 'other'] | None = None,
                        updated: str | None = None):
        with store.baseline_change('删除基线') as db:
            row = db.execute('SELECT source,updated FROM baselines WHERE model=? AND dataset=?',
                             (model, dataset)).fetchone()
            if (scope is not None or updated is not None) and (
                    not row or baseline_restore.source_scope(row[0]) != scope or row[1] != updated):
                raise HTTPException(409, '参考值已变化，请刷新后重试')
            db.execute('DELETE FROM baselines WHERE model=? AND dataset=?', (model, dataset))
        return {'ok': True}

    @app.delete('/api/baselines/rows')
    def delete_baseline_row(dataset: str):
        with store.baseline_change('删除效果基线整行') as db:
            sources = db.execute('SELECT source FROM baselines WHERE dataset=?', (dataset,))
            if len({baseline_restore.source_scope(r[0]) for r in sources}) > 1:
                raise HTTPException(409, '该数据集含多类参考值，请在对应页面逐条删除')
            db.execute('DELETE FROM baselines WHERE dataset=?', (dataset,))
        return {'ok': True}

    def _perf_admission_table():
        try:
            from tvv.perf.scripts import sla_eval
        except Exception:
            return None
        bands = [{'key': k, 'label': lbl} for k, lbl in sla_eval._ADMISSION_BANDS]
        models = []
        versions, default = store.updates['perf'].catalog()
        for key, table in versions[default]['admission'].items():
            entries = {}
            for bk, _ in sla_eval._ADMISSION_BANDS:
                vals = table.get(bk)
                if vals:
                    entries[bk] = {'tps_p50': vals[0], 'tps_p5': vals[1], 'ttft_p50_s': vals[2], 'ttft_p95_s': vals[3]}
            models.append({'model': key, 'bands': entries})
        return {'version': default, 'default_ratio': sla_eval.DEFAULT_ADMISSION_RATIO, 'bands': bands, 'models': models}

    @app.get('/api/perf-baselines')
    def list_perf_baselines():
        rows = store.rows('SELECT model,scenario,metric,value,source,updated FROM perf_baselines ORDER BY scenario,model,metric')
        scenarios = sorted(set(r['scenario'] for r in rows))
        models = sorted(set(r['model'] for r in rows))
        metrics = sorted(set(r['metric'] for r in rows))
        return {'rows': rows, 'measurements': perf_measurements.measurements(store, rows),
                'scenarios': scenarios, 'models': models, 'metrics': metrics, 'admission_table': _perf_admission_table()}

    @app.post('/api/perf-baselines', status_code=201)
    def upsert_perf_baseline(data: PerfBaselineEntry):
        with store.baseline_change('手动录入性能基线') as db:
            if any(baseline_restore.source_scope(r[0]) == 'measured' for r in
                   db.execute('SELECT source FROM perf_baselines WHERE model=? COLLATE NOCASE', (data.model,))):
                raise HTTPException(409, '手动录入不能覆盖本地性能实测')
            db.execute('INSERT OR REPLACE INTO perf_baselines VALUES(?,?,?,?,?,?)',
                       (data.model.strip(), data.scenario.strip(), data.metric.strip(), data.value, 'manual', now()))
        return {'ok': True}

    def protect_measurements(db, model, scenario):
        sources = db.execute('SELECT DISTINCT source FROM perf_baselines WHERE model=? AND scenario=?',
                             (model, scenario))
        if any(baseline_restore.source_scope(r[0]) == 'measured' for r in sources):
            raise HTTPException(409, '该场景含实测数据，请在实测详情确认后移除')

    @app.delete('/api/perf-baselines')
    def delete_perf_baseline(model: str, scenario: str, metric: str):
        with store.baseline_change('删除性能基线') as db:
            protect_measurements(db, model, scenario)
            db.execute('DELETE FROM perf_baselines WHERE model=? AND scenario=? AND metric=?', (model, scenario, metric))
        return {'ok': True}

    @app.delete('/api/perf-baselines/rows')
    def delete_perf_baseline_row(model: str, scenario: str):
        with store.baseline_change('删除性能基线整行') as db:
            protect_measurements(db, model, scenario)
            db.execute('DELETE FROM perf_baselines WHERE model=? AND scenario=?', (model, scenario))
        return {'ok': True}

    @app.get('/api/baselines/snapshots')
    def list_snapshots(scope: RestoreScope | None = None):
        if scope:
            return {'snapshots': baseline_restore.list_scoped(store, scope)}
        rows = store.rows('SELECT id,created_at,label,eval_data,perf_data FROM baseline_snapshots ORDER BY id DESC LIMIT 50')
        return {'snapshots': rows}

    @app.get('/api/baselines/snapshots/{snapshot_id}/preview')
    def preview_baseline_restore(snapshot_id: int, scope: RestoreScope):
        return baseline_restore.preview(store, scope, snapshot_id)

    @app.post('/api/baselines/restore')
    def restore_baseline(data: RestoreBaseline):
        return baseline_restore.restore(store, **data.model_dump())

    @app.post('/api/baselines/rollback')
    def rollback(data: BaselineRollback):
        target = data.target
        if target == 'previous':
            snap = store.rows('SELECT id,created_at,label FROM baseline_snapshots ORDER BY id DESC LIMIT 1')
            if not snap:
                raise HTTPException(409, '没有可回退的快照')
            snap_id = snap[0]['id']
        elif target.startswith('snapshot:'):
            try:
                snap_id = int(target.split(':', 1)[1])
            except (ValueError, IndexError):
                raise HTTPException(422, '无效的快照 ID')
        elif target in ('1day', '7days'):
            days = 1 if target == '1day' else 7
            cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
            snap = store.rows(
                'SELECT id,created_at,label FROM baseline_snapshots WHERE created_at<=? ORDER BY id DESC LIMIT 1',
                (cutoff,))
            if not snap:
                raise HTTPException(409, f'没有 {days} 天前的快照可回退')
            snap_id = snap[0]['id']
        else:
            raise HTTPException(422, '无效的回退目标')
        # Old clients have no scope. Never silently restore multiple groups.
        with store.lock:
            plans = [baseline_restore.preview(store, scope, snap_id)
                     for scope in ('measured', 'other', 'perf')]
            affected = [plan for plan in plans if plan['changes']]
            if len(affected) != 1:
                raise HTTPException(409, '请刷新页面，从对应的快照历史中查看影响并恢复')
            plan = affected[0]
            return baseline_restore.restore(store, plan['scope'], snap_id, plan['token'])

    app.mount('/', StaticFiles(directory=Path(__file__).parent / 'static', html=True), name='web')
    return app
