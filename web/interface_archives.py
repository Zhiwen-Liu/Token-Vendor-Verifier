"""First-class persistent Interface Archives (official & vendor baselines) + 0-token offline comparison."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import gzip
import io
from contextlib import nullcontext
from functools import lru_cache, wraps
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tarfile
import threading
import uuid

from fastapi import HTTPException

from . import archive_versions as versions, baselines
from .evidence import rebuild

from tvv.consistency import VERSION
from tvv.consistency.catalog import (
    ARCHIVE_TAGS,
    DEFAULT_PROFILE,
    PROFILES,
    PROTOCOLS,
    archive_classification,
    case_signature,
    catalog,
    legacy_catalog,
    matches_task_signature,
    same_request_template,
)
from tvv.consistency.checks import compare
from tvv.consistency.runner import save as safe_save_json

EXPIRY_DAYS = 30
BUNDLE_SCHEMA = 'tvv-interface-archive/v1'

_ARCHIVE_LOCK = threading.RLock()
_ID_RE = re.compile(r'^[0-9A-Za-z_-]{1,64}$')
_CASE_ID_RE = re.compile(r'^[0-9A-Za-z_.-]{1,128}$')


def _locked(fn):
    @wraps(fn)
    def invoke(*args, **kwargs):
        with _ARCHIVE_LOCK:
            return fn(*args, **kwargs)
    return invoke


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _age_days(ts: str | None) -> int | None:
    dt = _parse_iso(ts)
    if dt is None:
        return None
    delta = datetime.now(timezone.utc) - dt
    return max(0, int(delta.total_seconds() // 86400))


def _archives_root(store) -> Path:
    root = store.directory / 'interface-archives'
    root.mkdir(parents=True, exist_ok=True)
    return root


def _archive_dir(store, archive_id: str) -> Path:
    if not _ID_RE.fullmatch(str(archive_id or '')):
        raise ValueError('接口存档 ID 格式无效')
    root = _archives_root(store).resolve()
    target = (root / archive_id).resolve()
    if not target.is_relative_to(root):
        raise ValueError('接口存档路径无效')
    return target


def _case_path(archive_dir: Path, case_id: str) -> Path:
    if not _CASE_ID_RE.fullmatch(str(case_id or '')):
        raise ValueError('测试用例 ID 格式无效')
    cases_dir = (archive_dir / 'cases').resolve()
    target = (cases_dir / f'{case_id}.json').resolve()
    if not target.is_relative_to(cases_dir):
        raise ValueError('测试用例路径无效')
    return target


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else None
    except (ValueError, OSError):
        return None


def _write_json(path: Path, data: dict, secrets=()) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_save_json(path, data, list(secrets) if secrets else '')


def _extract_tokens(evidence: list[dict]) -> dict:
    prompt = 0
    completion = 0
    for ev in evidence or []:
        if not isinstance(ev, dict):
            continue
        obs = ev.get('observed') or {}
        usage = obs.get('usage') or {}
        if not isinstance(usage, dict):
            continue
        pt = usage.get('prompt_tokens')
        if pt is None:
            pt = usage.get('input_tokens')
        ct = usage.get('completion_tokens')
        if ct is None:
            ct = usage.get('output_tokens')
        if isinstance(pt, (int, float)) and not isinstance(pt, bool) and pt > 0:
            prompt += int(pt)
        if isinstance(ct, (int, float)) and not isinstance(ct, bool) and ct > 0:
            completion += int(ct)
    return {'prompt': prompt, 'completion': completion, 'total': prompt + completion}


def _catalog_by_id(profile: str) -> dict[str, dict]:
    if profile not in PROFILES:
        return {}
    return {c['id']: c for c in catalog(profile)}


def _expected_case_sig(item: dict) -> str:
    return item.get('case_signature') or case_signature(item)


def _legacy_spec_for_sig(profile: str) -> dict:
    return {'options': {'profile': profile}}


@lru_cache(maxsize=len(PROFILES))
def _legacy_by_id(profile):
    return {item['id']: item for item in legacy_catalog(profile)}


def _entry_is_complete(entry: dict) -> bool:
    return (entry.get('evidence_complete', entry.get('reference_usable')) is True
            and bool(entry.get('evidence') or (type(entry.get('evidence_count')) is int and entry['evidence_count'] > 0)))


def _entry_sig_matches(entry: dict, profile: str, item: dict) -> bool:
    recorded = entry.get('case_signature')
    if not recorded:
        return matches_task_signature(_legacy_spec_for_sig(profile), item, entry.get('signature'))
    if recorded == _expected_case_sig(item):
        return True
    # Rule-only changes may alter the digest. Accept only an exact historical
    # digest whose request and step count still match. checked_case then
    # validates every actual request, including any follow-up body.
    previous = _legacy_by_id(profile).get(item['id'])
    return bool(previous and recorded == previous['case_signature']
                and same_request_template(previous, item))


def _index_entry_from_case(case_data: dict) -> dict:
    evidence = case_data.get('evidence') or []
    return {
        'id': case_data['id'],
        'name': case_data.get('name') or case_data['id'],
        'purpose': case_data.get('purpose') or '',
        'group': case_data.get('group') or 'common',
        'protocol': case_data.get('protocol') or (case_data['id'].split('__', 1)[0] if '__' in case_data['id'] else 'openai'),
        'signature': case_data.get('signature') or '',
        'case_signature': case_data.get('case_signature') or '',
        'rules_version': case_data.get('rules_version'),
        'capture_status': case_data.get('capture_status'),
        'missing_timing': any(isinstance(ev, dict) and ev.get('stream') and not ev.get('stream_timing')
                              for ev in evidence),
        'verdict': case_data.get('verdict') or 'unknown',
        'evidence_complete': bool(case_data.get('evidence_complete', case_data.get('reference_usable'))),
        'reference_usable': bool(case_data.get('reference_usable')),
        'reason': case_data.get('reason') or '',
        'captured_at': case_data.get('captured_at') or '',
        'evidence_count': len(evidence),
        'tokens': case_data.get('tokens') or _extract_tokens(evidence),
        'source': case_data.get('source') or {},
    }


def _load_index(store, archive_id: str) -> dict[str, dict]:
    adir = _archive_dir(store, archive_id)
    idx_path = adir / 'index.json'
    idx = _read_json(idx_path)
    if idx is not None and isinstance(idx.get('cases'), dict):
        return idx['cases']
    # Rebuild only in memory. Browsing or comparing an archive must never
    # change historical files. The next explicit update writes the index.
    cases_dir = adir / 'cases'
    rebuilt: dict[str, dict] = {}
    if cases_dir.is_dir():
        for p in sorted(cases_dir.glob('*.json')):
            c = _read_json(p)
            if c and c.get('id'):
                rebuilt[c['id']] = _index_entry_from_case(c)
    return rebuilt


def _save_index(store, archive_id: str, index_cases: dict[str, dict]) -> None:
    adir = _archive_dir(store, archive_id)
    _write_json(adir / 'index.json', {'cases': index_cases})


def _get_row(store, archive_id: str) -> dict:
    if not _ID_RE.fullmatch(str(archive_id or '')):
        raise HTTPException(404, '接口存档不存在')
    rows = store.rows('SELECT * FROM interface_archives WHERE id=?', (archive_id,))
    if not rows:
        raise HTTPException(404, '接口存档不存在')
    return rows[0]


def _summarize_archive(store, row: dict, *, include_case_list: bool = False) -> dict:
    profile = row['profile']
    cat_map = _catalog_by_id(profile)
    idx_cases = _load_index(store, row['id'])
    proto_totals = {p: 0 for p in PROTOCOLS}
    for item in cat_map.values():
        proto_totals[item['protocol']] = proto_totals.get(item['protocol'], 0) + 1

    proto_cov = {
        p: {'total': proto_totals[p], 'valid': 0, 'stale': 0, 'incomplete': 0, 'expired': 0}
        for p in PROTOCOLS
    }
    case_statuses: dict[str, dict] = {}
    case_list: list[dict] = []
    valid_count = 0
    stale_count = 0
    incomplete_count = 0
    expired_count = 0
    last_captured = ''
    oldest_valid = ''
    total_tokens = 0
    replay_count = 0
    new_count = 0
    previous = _legacy_by_id(profile) if profile in PROFILES else {}

    for cid, item in cat_map.items():
        entry = idx_cases.get(cid)
        if not entry:
            if cid not in previous:
                new_count += 1
            continue
        proto = item['protocol']
        complete = _entry_is_complete(entry)
        sig_ok = _entry_sig_matches(entry, profile, item)
        captured_at = entry.get('captured_at') or row['updated']
        age = _age_days(captured_at)
        expired = age is not None and age >= EXPIRY_DAYS
        if not complete:
            st = 'incomplete'
            incomplete_count += 1
            proto_cov[proto]['incomplete'] += 1
        elif not sig_ok:
            st = 'stale'
            stale_count += 1
            proto_cov[proto]['stale'] += 1
        else:
            st = 'valid'
            valid_count += 1
            if entry.get('rules_version') != VERSION:
                replay_count += 1
            proto_cov[proto]['valid'] += 1
            if expired:
                expired_count += 1
                proto_cov[proto]['expired'] += 1
            if captured_at and (not oldest_valid or captured_at < oldest_valid):
                oldest_valid = captured_at
        if captured_at and captured_at > last_captured:
            last_captured = captured_at
        toks = entry.get('tokens') or {'prompt': 0, 'completion': 0, 'total': 0}
        total_tokens += int(toks.get('total') or 0)
        status_obj = {
            'status': st,
            'reuse': ('recapture' if st != 'valid' else
                      'replay' if entry.get('rules_version') != VERSION else 'current'),
            'capture_status': entry.get('capture_status') or ('complete' if complete else 'partial'),
            'required_steps': item['steps'],
            'missing_timing': entry.get('missing_timing', bool((item.get('overrides') or {}).get('stream'))),
            'expired': expired,
            'age_days': age,
            'captured_at': captured_at,
            'verdict': entry.get('verdict', 'unknown'),
            'reason': entry.get('reason', ''),
            'tokens': toks,
            'evidence_count': entry.get('evidence_count', 0),
        }
        case_statuses[cid] = status_obj
        if include_case_list:
            case_list.append({
                'id': cid,
                'name': item['name'],
                'protocol': proto,
                'group': item.get('group', 'common'),
                'category': item.get('category', ''),
                'high_cost': bool(item.get('high_cost')),
                'source': entry.get('source') or {},
                **status_obj,
            })

    out = {
        **row,
        'tag_label': ARCHIVE_TAGS.get(row.get('tag', 'platform'), '常用平台'),
        'profile_name': PROFILES.get(profile, {}).get('name', profile),
        'mixed': any(source_differences(row, case.get('source') or {}) for case in idx_cases.values()),
        'version_count': versions.version_count(_archive_dir(store, row['id']), idx_cases),
        'total_catalog': len(cat_map),
        'valid_count': valid_count,
        'replay_count': replay_count,
        'recapture_count': stale_count + incomplete_count,
        'missing_count': len(cat_map) - len(case_statuses),
        'new_count': new_count,
        'stale_count': stale_count,
        'incomplete_count': incomplete_count,
        'expired_count': expired_count,
        'total_tokens': total_tokens,
        'last_captured_at': last_captured or row['updated'],
        'oldest_valid_at': oldest_valid,
        'max_age_days': _age_days(oldest_valid) if oldest_valid else None,
        'protocol_coverage': proto_cov,
        'case_statuses': case_statuses,
    }
    if include_case_list:
        out['cases'] = case_list
    return out


@_locked
def list_archives(store) -> list[dict]:
    rows = store.rows('SELECT * FROM interface_archives ORDER BY updated DESC, created DESC')
    return [_summarize_archive(store, r, include_case_list=False) for r in rows]


@_locked
def get_archive(store, archive_id: str) -> dict:
    row = _get_row(store, archive_id)
    return _summarize_archive(store, row, include_case_list=True)


@_locked
def get_archive_case(store, archive_id: str, case_id: str) -> dict:
    _get_row(store, archive_id)
    adir = _archive_dir(store, archive_id)
    data = _read_json(_case_path(adir, case_id))
    if data is None:
        raise HTTPException(404, '存档中不存在该用例记录')
    return data


def _validate_archive_fields(name: str, profile: str, tag: str, notes: str = '') -> tuple[str, str, str, str]:
    clean_name = (name or '').strip()
    if not clean_name or len(clean_name) > 120 or any(ord(c) < 32 for c in clean_name):
        raise ValueError('请填写有效的存档名称（1–120 字，不能含控制字符）')
    if profile not in PROFILES:
        raise ValueError('请选择支持的厂商测试套件')
    clean_tag = (tag or 'platform').strip() or 'platform'
    if clean_tag not in ARCHIVE_TAGS:
        raise ValueError('存档标签仅支持：官方参考、常用平台、版本快照')
    clean_notes = (notes or '').strip()
    if len(clean_notes) > 500:
        raise ValueError('备注最多 500 字')
    return clean_name, profile, clean_tag, clean_notes


def _legacy_tag(tag, source_kind):
    if source_kind is None or tag == 'snapshot':
        return tag
    return 'official' if source_kind == 'official' else 'platform'


def check_target_classification(row, standard_model, source_kind):
    """A write to an existing ID cannot silently move it to another group."""
    standard, kind = archive_classification(standard_model, source_kind)
    if ((standard_model is not None and standard != row['standard_model'])
            or (kind is not None and kind != row['source_kind'])):
        raise HTTPException(409, '目标存档的标准模型或来源与提交信息不一致，请重新选择存档')


@_locked
def create_archive(
    store,
    *,
    name: str,
    profile: str = DEFAULT_PROFILE,
    tag: str = 'platform',
    notes: str = '',
    standard_model: str | None = None,
    source_kind: str | None = None,
    object_id: str = '',
    object_name: str = '',
    url: str = '',
    anthropic_url: str = '',
    model: str = '',
    provider_name: str = 'unknown',
    channel: str = '',
) -> dict:
    clean_name, profile, clean_tag, clean_notes = _validate_archive_fields(name, profile, tag, notes)
    standard_model, source_kind = archive_classification(standard_model, source_kind)
    if source_kind is None:
        source_kind = 'official' if clean_tag == 'official' else ''
    clean_tag = _legacy_tag(clean_tag, source_kind)
    archive_id = uuid.uuid4().hex[:16]
    ts = _now_iso()
    with _ARCHIVE_LOCK:
        try:
            store.execute(
                '''INSERT INTO interface_archives(
                    id,name,profile,tag,notes,object_id,object_name,url,anthropic_url,model,provider_name,channel,created,updated,
                    standard_model,source_kind
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    archive_id, clean_name, profile, clean_tag, clean_notes,
                    (object_id or '').strip(), (object_name or '').strip(), (url or '').strip(),
                    (anthropic_url or '').strip(), (model or '').strip(),
                    (provider_name or 'unknown').strip() or 'unknown', (channel or '').strip(),
                    ts, ts, standard_model, source_kind,
                ),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, '存档名称已存在，请换一个名称') from None
        adir = _archive_dir(store, archive_id)
        (adir / 'cases').mkdir(parents=True, exist_ok=True)
        _save_index(store, archive_id, {})
    return get_archive(store, archive_id)


@_locked
def update_archive(store, archive_id: str, *, name: str | None = None, tag: str | None = None,
                   notes: str | None = None, standard_model: str | None = None, source_kind: str | None = None) -> dict:
    row = _get_row(store, archive_id)
    new_name = row['name'] if name is None else name
    new_tag = row['tag'] if tag is None else tag
    new_notes = row['notes'] if notes is None else notes
    clean_name, _, clean_tag, clean_notes = _validate_archive_fields(new_name, row['profile'], new_tag, new_notes)
    standard, kind = archive_classification(standard_model, source_kind)
    clean_tag = _legacy_tag(clean_tag, kind)
    with _ARCHIVE_LOCK:
        try:
            store.execute(
                'UPDATE interface_archives SET name=?,tag=?,notes=?,standard_model=?,source_kind=?,updated=? WHERE id=?',
                (clean_name, clean_tag, clean_notes, row['standard_model'] if standard_model is None else standard,
                 row['source_kind'] if kind is None else kind, _now_iso(), archive_id),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, '存档名称已存在，请换一个名称') from None
    return get_archive(store, archive_id)


@_locked
def delete_archive(store, archive_id: str) -> dict:
    _get_row(store, archive_id)
    with _ARCHIVE_LOCK:
        adir = _archive_dir(store, archive_id)
        if adir.exists():
            shutil.rmtree(adir, ignore_errors=False)
        store.execute('DELETE FROM interface_archives WHERE id=?', (archive_id,))
    return {'deleted': True}


@_locked
def delete_archive_case(store, archive_id: str, case_id: str) -> dict:
    _get_row(store, archive_id)
    with _ARCHIVE_LOCK:
        adir = _archive_dir(store, archive_id)
        cpath = _case_path(adir, case_id)
        existed = cpath.is_file()
        idx = _load_index(store, archive_id)
        if existed or case_id in idx:
            with versions.before_change(store, adir, _get_row(store, archive_id), idx, [case_id], '删除前'):
                cpath.unlink(missing_ok=True)
                idx.pop(case_id, None)
                _save_index(store, archive_id, idx)
                store.execute('UPDATE interface_archives SET updated=? WHERE id=?', (_now_iso(), archive_id))
    return {'deleted': existed, 'archive': get_archive(store, archive_id)}


@_locked
def clone_archive(store, archive_id: str, *, name: str, tag: str = 'snapshot', notes: str | None = None) -> dict:
    src = _get_row(store, archive_id)
    created = create_archive(
        store,
        name=name,
        profile=src['profile'],
        tag=tag or 'snapshot',
        standard_model=src['standard_model'],
        source_kind=src['source_kind'],
        notes=src['notes'] if notes is None else notes,
        object_id=src['object_id'],
        object_name=src['object_name'],
        url=src['url'],
        anthropic_url=src['anthropic_url'],
        model=src['model'],
        provider_name=src['provider_name'],
        channel=src['channel'],
    )
    with _ARCHIVE_LOCK:
        src_dir = _archive_dir(store, archive_id)
        dst_dir = _archive_dir(store, created['id'])
        if (src_dir / 'cases').is_dir():
            shutil.copytree(src_dir / 'cases', dst_dir / 'cases', dirs_exist_ok=True)
        if (src_dir / 'index.json').is_file():
            shutil.copy2(src_dir / 'index.json', dst_dir / 'index.json')
    return get_archive(store, created['id'])


def source_differences(row, meta):
    """A renamed object or refreshed API key does not change its identity."""
    fields = {'model': '模型', 'provider_name': '供应商', 'channel': '渠道',
              'url': '主地址', 'anthropic_url': 'Messages 地址'}
    changes = []
    for key, label in fields.items():
        old, new = row.get(key) or '', meta.get(key) or ''
        if key == 'channel':
            if key not in meta:
                continue
        elif not old or not new or (key == 'provider_name' and 'unknown' in (old, new)):
            continue
        if key in {'url', 'anthropic_url'}:
            old, new = old.rstrip('/'), new.rstrip('/')
        if old != new:
            changes.append(f'{label} {old or "默认"} → {new or "默认"}')
    return changes


def _has_binding(row):
    return (any(row.get(k) for k in ('model', 'url', 'anthropic_url', 'channel', 'object_id'))
            or row.get('provider_name') not in ('', 'unknown', None))


def _usable_existing(store, archive_id, profile, item, entry):
    if not _entry_is_complete(entry) or not _entry_sig_matches(entry, profile, item):
        return False
    data = _read_json(_case_path(_archive_dir(store, archive_id), item['id']))
    if not isinstance(data, dict) or data.get('id') != item['id']:
        return False
    try:
        checked_case(profile, item, data)
    except (ValueError, TypeError, OverflowError):
        return False
    return True


def checked_case(profile, item, raw):
    if not _entry_sig_matches(raw, profile, item):
        raise ValueError('用例签名缺失或请求条件已变化，' + ('需整组重采' if item['steps'] > 1 else '需重新采集'))
    if not _entry_is_complete(raw):
        raise ValueError('未完整采集')
    if raw.get('id') != item['id']:
        raise ValueError('证据与用例 ID 不一致')
    checked = rebuild(item, raw)
    # A verified legacy case can now be compared with current captures. Preserve
    # its original task signature and leave the historical evidence untouched.
    checked['case_signature'] = _expected_case_sig(item)
    checked['rules_version'] = VERSION
    return checked


@_locked
def upsert_cases(store, archive_id, cases, *, source_meta=None, merge_mode='only_missing',
                 secrets=(), allow_mixed=False, preview=False, new_archive=None, expected_updated=None,
                 standard_model=None, source_kind=None):
    """Validate the entire write plan first. Only explicit IDs permit merging."""
    if merge_mode not in {'safe_overwrite', 'only_missing', 'keep_newer'}:
        raise ValueError('无效的存档合并策略')
    meta = source_meta or {}
    if new_archive:
        name, profile, tag, notes = _validate_archive_fields(**new_archive)
        standard_model, source_kind = archive_classification(standard_model, source_kind)
        ensure_new_name(store, name)
        row = {**meta, 'profile': profile}
        idx = {}
    else:
        row = _get_row(store, archive_id)
        check_target_classification(row, standard_model, source_kind)
        if expected_updated and row['updated'] != expected_updated:
            raise HTTPException(409, '存档在预览后已更新，请刷新后重新确认')
        profile = row['profile']
        idx = _load_index(store, archive_id)
    catalog_map = _catalog_by_id(profile)
    planned, reasons, conflicts = {}, [], set()
    check_source = bool(idx or new_archive or _has_binding(row))
    skipped = 0
    for raw in cases:
        if not isinstance(raw, dict) or not isinstance(raw.get('id'), str):
            raise ValueError('存档用例格式无效')
        cid = raw['id']
        item = catalog_map.get(cid)
        existing = idx.get(cid)
        if cid in planned:
            raise ValueError('重复的用例 ID')
        if not item:
            reasons.append({'id': cid, 'reason': '不属于当前套件'})
            continue
        try:
            raw = checked_case(profile, item, raw)
            captured = _parse_iso(raw.get('captured_at') or meta.get('captured_at'))
            if not captured:
                raise ValueError('缺少有效采集时间')
            tokens = _extract_tokens(raw['evidence'])
        except (ValueError, TypeError, OverflowError) as exc:
            reasons.append({'id': cid, 'reason': str(exc)})
            continue
        if existing and _usable_existing(store, archive_id, profile, item, existing):
            previous = _parse_iso(existing.get('captured_at'))
            if merge_mode == 'only_missing' or (merge_mode == 'keep_newer' and previous and previous >= captured):
                skipped += 1
                continue
        origin = raw.get('source') or {}
        fields = ('task_id', 'side', 'model', 'provider_name', 'object_name', 'url', 'anthropic_url', 'channel')
        if not isinstance(origin, dict) or any(not isinstance(origin.get(k, ''), str) for k in fields):
            raise ValueError('存档来源格式无效')
        source = {k: origin.get(k, meta.get(k, row.get(k, ''))) for k in fields}
        if check_source:
            conflicts.update(source_differences(row, source))
        planned[cid] = {
            'id': cid, 'name': item['name'], 'purpose': item.get('purpose', ''),
            'group': item.get('group', 'common'), 'protocol': item['protocol'],
            'signature': raw.get('signature', ''), 'case_signature': raw['case_signature'],
            **{k: raw[k] for k in ('verdict', 'checks', 'facts', 'reason', 'evidence')},
            **{k: raw[k] for k in ('capture_status', 'observations', 'rules_version', 'reused_from',
                                   'is_default', 'behavior_kind') if k in raw},
            'evidence_complete': True, 'reference_usable': True,
            'captured_at': captured.astimezone(timezone.utc).isoformat(),
            'tokens': tokens, 'source': source,
        }
    overwritten = len(planned.keys() & idx.keys())
    plan = dict(merged=len(planned), added=len(planned)-overwritten, overwritten=overwritten,
                skipped=skipped, invalid_skipped=len(reasons), rejected=reasons,
                conflicts=sorted(conflicts), updated=row.get('updated'))
    if preview:
        return plan
    if conflicts and not allow_mixed:
        raise HTTPException(409, '存档来源不一致，请确认后合并：' + '、'.join(sorted(conflicts)))
    if not planned:
        if new_archive:
            raise ValueError('没有可写入的有效证据，请检查签名和采集结果')
        return {**plan, 'archive': get_archive(store, archive_id)}
    if new_archive:
        created = create_archive(store, name=name, profile=profile, tag=tag, notes=notes,
                                 standard_model=standard_model, source_kind=source_kind,
                                 **{k: meta[k] for k in versions.BINDINGS if k in meta})
        archive_id = created['id']
        row = _get_row(store, archive_id)
    adir = _archive_dir(store, archive_id)
    try:
        action = '补采前' if idx and merge_mode == 'only_missing' else '写入前'
        with versions.before_change(store, adir, row, idx, planned, action) if not new_archive else nullcontext():
            if not idx and not conflicts:
                # On first capture, fill unbound fields without replacing an
                # explicitly chosen origin, even on an approved mixed merge.
                row.update({k: meta[k] for k in versions.BINDINGS if meta.get(k) and
                            (not row.get(k) or (k == 'provider_name' and row[k] == 'unknown'))})
            for cid, record in planned.items():
                path = _case_path(adir, cid)
                _write_json(path, record, secrets=secrets)
                idx[cid] = _index_entry_from_case(_read_json(path))
            _save_index(store, archive_id, idx)
            versions.bind(store, archive_id, row)
    except Exception:
        if new_archive:
            delete_archive(store, archive_id)
        raise
    return {**plan, 'archive': get_archive(store, archive_id)}


def ensure_new_name(store, name):
    if store.rows('SELECT 1 FROM interface_archives WHERE name=?', (name.strip(),)):
        raise HTTPException(409, '存档名称已存在，请更换名称或明确选择合并目标')


def _version_case_ids(folder: Path) -> set[str]:
    # A missing file must never be interpreted as an intentional deletion.
    index = (_read_json(folder / 'index.json') or {}).get('cases')
    cases = folder / 'cases'
    files = list(cases.glob('*.json'))
    if (not isinstance(index, dict) or not cases.is_dir() or cases.is_symlink()
            or (folder / 'index.json').is_symlink()
            or any(p.is_symlink() for p in files) or index.keys() != {p.stem for p in files}):
        raise HTTPException(409, '存档索引或用例文件不完整')
    return set(index)


def _version_case(folder: Path, cid: str) -> dict:
    case = _read_json(_case_path(folder, cid))
    if not case or case.get('id') != cid:
        raise HTTPException(409, '存档用例文件损坏')
    return case


def _saved_version(root, version_id):
    """Verify snapshot completeness without applying today's rules to older evidence."""
    try:
        snapshot, info = versions.get(root, version_id)
    except (OSError, json.JSONDecodeError, UnicodeError):
        raise HTTPException(409, '存档版本信息损坏') from None
    if (snapshot / 'pending').exists():
        raise HTTPException(409, '存档版本尚未保存完成，请稍后再试')
    before = _version_case_ids(snapshot)
    if (not isinstance(info, dict) or info.get('id') != version_id
            or not _parse_iso(info.get('created')) or info.get('count') != len(before)
            or not isinstance(info.get('binding'), dict)
            or any(not isinstance(info['binding'].get(k), str) for k in versions.BINDINGS)):
        raise HTTPException(409, '存档版本信息不完整')
    return snapshot, info, before


@_locked
def archive_version_diff(store, archive_id: str, version_id: str) -> dict:
    """Compare saved evidence to current evidence without exposing either payload."""
    _get_row(store, archive_id)
    root = _archive_dir(store, archive_id)
    snapshot, info, before = _saved_version(root, version_id)
    after = _version_case_ids(root)

    # The snapshot's "changed" only describes the next write. Even identical
    # index entries can refer to different wire evidence, so compare whole
    # records one pair at a time, including cases retired from today's catalog.
    changed = []
    for cid in sorted(before | after):
        old = _version_case(snapshot, cid) if cid in before else None
        new = _version_case(root, cid) if cid in after else None
        if old and new and old != new:
            changed.append(cid)
    return dict(created=info['created'], previous_count=len(before), current_count=len(after),
                added=sorted(after - before), removed=sorted(before - after), changed=changed,
                unchanged_count=len(before & after) - len(changed))


@_locked
def archive_history(store, archive_id, version_id=None, action=None, name=None):
    row = _get_row(store, archive_id)
    root = _archive_dir(store, archive_id)
    if not version_id:
        return versions.versions(root)
    if action == 'delete':
        path, _ = versions.get(root, version_id)
        if (path / 'pending').exists():
            raise HTTPException(409, '存档版本尚未保存完成，请稍后再试')
        shutil.rmtree(path)
        return {'deleted': True}
    path, info, previous = _saved_version(root, version_id)
    # Checkout removes files absent in the source. Validate every saved case
    # first, so a damaged version cannot silently delete evidence on restore.
    for cid in previous:
        _version_case(path, cid)
    if action == 'clone':
        dest = create_archive(store, name=name, profile=row['profile'], tag='snapshot', **info['binding'],
                              standard_model=row['standard_model'], source_kind=row['source_kind'])
        try:
            versions.checkout(store, _archive_dir(store, dest['id']), path, info)
        except Exception:
            delete_archive(store, dest['id'])
            raise
        return get_archive(store, dest['id'])
    if action != 'restore':
        raise ValueError('版本操作无效')
    idx = _load_index(store, archive_id)
    old = _read_json(path / 'index.json')['cases']
    changed = [cid for cid in idx.keys() | old.keys() if idx.get(cid) != old.get(cid)]
    with versions.before_change(store, root, row, idx, changed, '回退前'):
        versions.checkout(store, root, path, info)
    return get_archive(store, archive_id)


def _task_results_dir(folder: Path) -> Path:
    published = folder / 'artifacts/consistency'
    work = folder / 'work/consistency/results'
    if not (published / 'summary.json').is_file() and (work / 'summary.json').is_file():
        return work
    return published


def _task_reference(folder: Path, results: Path):
    snapshot = _read_json(results / 'reference.json') or _read_json(folder / 'reference.json') or {}
    cases = snapshot.get('cases')
    if not isinstance(cases, list):
        return snapshot, {}
    return snapshot, {c['id']: c for c in cases if isinstance(c, dict) and isinstance(c.get('id'), str)}


def reference_case_summaries(folder: Path, summary: dict) -> dict:
    """Project only public A-side metadata from this comparison's frozen snapshot."""
    cases = summary.get('cases')
    if not isinstance(cases, list) or not cases:
        return {}
    _, reference = _task_reference(folder, _task_results_dir(folder))
    result = {}
    for case in cases:
        cid = case.get('id') if isinstance(case, dict) else None
        row = reference.get(cid) if isinstance(cid, str) else None
        if not row:
            continue
        verdict = row.get('verdict')
        captured = _parse_iso(row.get('captured_at'))
        try:
            captured_at = captured.astimezone(timezone.utc).isoformat() if captured else ''
        except OverflowError:
            captured_at = ''
        evidence = row.get('evidence')
        complete = isinstance(evidence, list) and bool(evidence) and _entry_is_complete(row)
        state = row.get('capture_status')
        if not complete and state not in ('failed', 'partial'):
            state = 'partial' if evidence else 'failed'
        elif state not in ('complete', 'partial', 'failed'):
            state = 'complete'
        result[cid] = {
            'verdict': verdict if verdict in ('pass', 'fail') else 'unknown',
            'captured_at': captured_at,
            'capture_status': state,
            'evidence_complete': complete,
        }
    return result


def _extract_cases_from_task(store, task_id: str, side: str = 'a', case_ids: list[str] | None = None) -> tuple[str, dict, list[dict]]:
    """Extract normalized single-side case records + source metadata from any consistency task."""
    task = store.task(task_id)
    spec = task.get('spec') or {}
    if spec.get('mode') != 'consistency':
        raise ValueError('仅支持从接口一致性任务提取存档')
    op = (spec.get('options') or {}).get('operation', 'direct')
    profile = (spec.get('options') or {}).get('profile', DEFAULT_PROFILE)
    folder = store.directory / 'tasks' / task_id
    res_dir = _task_results_dir(folder)
    summary = _read_json(res_dir / 'summary.json')
    if not summary:
        raise ValueError('该任务暂无可导入的接口测试结果')

    side = (side or 'a').lower()
    if side not in {'a', 'b'}:
        raise ValueError('侧别仅支持 a 或 b')
    if op == 'record' and side != 'a':
        raise ValueError('单平台采集任务仅包含平台 A 的结果')

    ref_doc, ref_cases = _task_reference(folder, res_dir)

    # Build source identity metadata for the requested side.
    targets = summary.get('targets') or {}
    if op in {'direct', 'offline_compare'}:
        t_info = targets.get(side) or (task.get('object') if side == 'a' else task.get('target_b')) or {}
        opt_obj = (task.get('object') if side == 'a' else task.get('target_b')) or {}
        if side == 'a':
            model = t_info.get('model') or spec.get('model', '')
            provider_name = t_info.get('provider_name') or (spec.get('options') or {}).get('provider-name', 'unknown')
            channel = t_info.get('channel') or (spec.get('options') or {}).get('channel', '')
        else:
            model = t_info.get('model') or (spec.get('target_b') or {}).get('model', '')
            provider_name = t_info.get('provider_name') or (spec.get('target_b') or {}).get('provider_name', 'unknown')
            channel = t_info.get('channel') or (spec.get('target_b') or {}).get('channel', '')
        source_meta = {
            'task_id': task_id,
            'side': side,
            'object_id': opt_obj.get('id', ''),
            'object_name': t_info.get('name') or t_info.get('object_name') or opt_obj.get('name', ''),
            'url': t_info.get('url') or opt_obj.get('url', ''),
            'anthropic_url': opt_obj.get('anthropic_url', ''),
            'model': model,
            'provider_name': provider_name,
            'channel': channel,
            'captured_at': task.get('finished') or summary.get('created') or task.get('created') or _now_iso(),
        }
    elif op == 'compare' and side == 'a':
        ident = summary.get('reference') or ref_doc.get('identity') or {}
        source_meta = {
            'task_id': ident.get('task_id') or task_id,
            'side': 'a',
            'object_id': ident.get('object_id', ''),
            'object_name': ident.get('object_name') or ident.get('name') or ident.get('archive_name', ''),
            'url': ident.get('url', ''),
            'anthropic_url': '',
            'model': ident.get('model', ''),
            'provider_name': ident.get('provider_name', 'unknown'),
            'channel': ident.get('channel', ''),
            'captured_at': ident.get('captured_at') or ident.get('created') or summary.get('created') or _now_iso(),
        }
    else:
        # record (side a) OR compare (side b = the live candidate tested in this task)
        obj = task.get('object') or {}
        source_meta = {
            'task_id': task_id,
            'side': side,
            'object_id': obj.get('id', ''),
            'object_name': obj.get('name', ''),
            'url': obj.get('url', ''),
            'anthropic_url': obj.get('anthropic_url', ''),
            'model': spec.get('model', ''),
            'provider_name': (spec.get('options') or {}).get('provider-name', 'unknown'),
            'channel': (spec.get('options') or {}).get('channel', ''),
            'captured_at': task.get('finished') or summary.get('created') or task.get('created') or _now_iso(),
        }

    if case_ids is not None:
        if len(case_ids) == 0:
            raise ValueError('请至少勾选 1 个测试用例后再存入存档')
        want = set(case_ids)
    else:
        want = None
    extracted: list[dict] = []
    for entry in summary.get('cases', []):
        cid = entry.get('id')
        if not cid or (want is not None and cid not in want):
            continue
        if op in {'direct', 'offline_compare'}:
            side_file = _read_json(res_dir / f'{cid}.{side}.json')
            combined = _read_json(res_dir / f'{cid}.json') or entry
            base = (combined.get(f'platform_{side}') or {}) if isinstance(combined, dict) else {}
            merged_side = {**base, **(side_file or {})}
            merged_side['id'] = cid
            for k in ('name', 'purpose', 'group', 'protocol'):
                if k in entry and k not in merged_side:
                    merged_side[k] = entry[k]
            extracted.append(merged_side)
        elif op == 'compare' and side == 'a':
            rc = ref_cases.get(cid)
            if rc:
                extracted.append(dict(rc))
        else:
            case_file = _read_json(res_dir / f'{cid}.json')
            if case_file:
                extracted.append(case_file)

    return profile, source_meta, extracted


def import_from_task(
    store,
    task_id: str,
    *,
    side: str = 'a',
    archive_id: str | None = None,
    name: str | None = None,
    tag: str = 'platform',
    notes: str = '',
    standard_model: str | None = None,
    source_kind: str | None = None,
    case_ids: list[str] | None = None,
    merge_mode: str = 'only_missing',
    secrets=(), allow_mixed=False, preview=False, expected_updated=None,
) -> dict:
    profile, meta, cases = _extract_cases_from_task(store, task_id, side=side, case_ids=case_ids)
    new = None
    if archive_id:
        if _get_row(store, archive_id)['profile'] != profile:
            raise ValueError('目标存档的厂商套件与该任务不一致')
    else:
        default = f"{meta['provider_name']} · {meta['model']}" + ('-' + meta['channel'] if meta['channel'] else '')
        new = dict(name=(name or '').strip() or default, profile=profile, tag=tag, notes=notes)
    return upsert_cases(store, archive_id, cases, source_meta=meta, merge_mode=merge_mode, secrets=secrets,
                        standard_model=standard_model, source_kind=source_kind,
                        new_archive=new, allow_mixed=allow_mixed, preview=preview, expected_updated=expected_updated)


def sync_from_task_if_configured(store, task: dict, secrets=()) -> dict | None:
    """Auto-sync completed valid cases to target archive on finish/interrupt when configured."""
    spec = task.get('spec') or {}
    if spec.get('mode') != 'consistency':
        return None
    opts = spec.get('options') or {}
    op = opts.get('operation', 'direct')

    target_id = None
    create_name = None
    create_tag = 'platform'
    create_notes = ''
    side = 'a'

    if op == 'record':
        target_id = opts.get('archive-id') or None
        create_name = opts.get('archive-name') or None
        create_tag = opts.get('archive-tag') or 'platform'
        create_notes = opts.get('archive-notes') or ''
        side = 'a'
        merge_mode = 'safe_overwrite' if opts.get('skip-existing') == '0' else 'only_missing'
    elif op in {'compare', 'direct'}:
        target_id = opts.get('sync-archive-id') or None
        create_name = opts.get('sync-archive-name') or None
        create_tag = opts.get('sync-archive-tag') or 'platform'
        side = 'b'
        merge_mode = opts.get('sync-mode', 'only_missing')
    else:
        return None

    if not target_id and not create_name:
        return None

    prefix = 'archive' if op == 'record' else 'sync-archive'
    return import_from_task(
        store, task['id'], side=side, archive_id=target_id, name=create_name, tag=create_tag,
        standard_model=opts.get(prefix + '-standard-model'), source_kind=opts.get(prefix + '-source-kind'),
        notes=create_notes, merge_mode=merge_mode, secrets=secrets,
        allow_mixed=opts.get('allow-mixed') == '1', expected_updated=task.get('archive_updated'),
    )


@_locked
def inspect_selection(store, archive_id: str, profile: str, case_ids: list[str]) -> dict:
    """Analyze how well an archive covers a selected set of case_ids (Option A support)."""
    row = _get_row(store, archive_id)
    if row['profile'] != profile:
        raise ValueError(f"存档「{row['name']}」属于 {PROFILES.get(row['profile'], {}).get('name', row['profile'])} 套件，与当前所选套件不同")
    cat_map = _catalog_by_id(profile)
    idx = _load_index(store, archive_id)

    valid_ids, missing_ids, stale_ids, incomplete_ids, expired_ids = [], [], [], [], []
    oldest_captured = ''
    for cid in case_ids:
        item = cat_map.get(cid)
        if item is None:
            continue
        entry = idx.get(cid)
        if not entry:
            missing_ids.append(cid)
            continue
        if not _entry_is_complete(entry):
            incomplete_ids.append(cid)
            continue
        if not _entry_sig_matches(entry, profile, item):
            stale_ids.append(cid)
            continue
        if not _usable_existing(store, archive_id, profile, item, entry):
            incomplete_ids.append(cid)
            continue
        valid_ids.append(cid)
        cap = entry.get('captured_at') or row['updated']
        if cap and (not oldest_captured or cap < oldest_captured):
            oldest_captured = cap
        age = _age_days(cap)
        if age is not None and age >= EXPIRY_DAYS:
            expired_ids.append(cid)

    blocking = missing_ids + stale_ids + incomplete_ids
    error_parts = []
    if missing_ids:
        names = [cat_map[c]['name'] for c in missing_ids[:3]]
        error_parts.append(f"存档缺失 {len(missing_ids)} 项（{'、'.join(names)}{' 等' if len(missing_ids) > 3 else ''}）")
    if stale_ids:
        names = [cat_map[c]['name'] for c in stale_ids[:3]]
        error_parts.append(f"请求条件已变更需重采 {len(stale_ids)} 项（{'、'.join(names)}{' 等' if len(stale_ids) > 3 else ''}）")
    if incomplete_ids:
        names = [cat_map[c]['name'] for c in incomplete_ids[:3]]
        error_parts.append(f"存档不完整 {len(incomplete_ids)} 项（{'、'.join(names)}{' 等' if len(incomplete_ids) > 3 else ''}）")

    return {
        'archive_id': archive_id,
        'archive_name': row['name'],
        'archive_tag': row['tag'],
        'archive_tag_label': ARCHIVE_TAGS.get(row['tag'], '常用平台'),
        'model': row['model'],
        'provider_name': row['provider_name'],
        'valid_ids': valid_ids,
        'replay_ids': [cid for cid in valid_ids if idx[cid].get('rules_version') != VERSION],
        'recapture_ids': stale_ids + incomplete_ids,
        'missing_ids': missing_ids,
        'stale_ids': stale_ids,
        'incomplete_ids': incomplete_ids,
        'expired_ids': expired_ids,
        'oldest_captured_at': oldest_captured,
        'max_age_days': _age_days(oldest_captured) if oldest_captured else None,
        'ready': len(blocking) == 0,
        'error': ('；'.join(error_parts) + '。请先补采这些项或取消勾选后再对比。') if error_parts else None,
    }


def plan_record_skip(store, archive_id: str, profile: str, case_ids: list[str], skip_existing: bool = True) -> dict:
    """Compute which cases will be skipped vs actually executed when recording into an existing archive."""
    check = inspect_selection(store, archive_id, profile, case_ids)
    cat_map = _catalog_by_id(profile)
    skip_ids = list(check['valid_ids']) if skip_existing else []
    skip_set = set(skip_ids)
    run_ids = [cid for cid in case_ids if cid not in skip_set]
    run_items = [cat_map[cid] for cid in run_ids if cid in cat_map]
    executions = {c.get('request_key', c['id']): c['steps'] for c in run_items}
    est_tokens = sum({c.get('request_key', c['id']): c.get('est_input_tokens', 200 * c['steps']) for c in run_items}.values())
    return {
        'archive_id': archive_id,
        'archive_name': check['archive_name'],
        'skip_ids': skip_ids,
        'run_ids': run_ids,
        'run_requests_max': sum(executions.values()),
        'run_est_input_tokens': est_tokens,
        'run_protocols': [p for p in PROTOCOLS if any(c['protocol'] == p for c in run_items)],
    }


@_locked
def build_reference_snapshot(store, archive_id: str, spec: dict) -> dict:
    """Build an immutable reference.json snapshot from a first-class archive (strict Option A)."""
    profile = spec['options']['profile']
    case_ids = list(spec.get('case_ids') or [])
    check = inspect_selection(store, archive_id, profile, case_ids)
    if not check['ready']:
        raise ValueError(check['error'] or '接口存档未完整覆盖所选用例')

    row = _get_row(store, archive_id)
    adir = _archive_dir(store, archive_id)
    selected_cases = []
    items = _catalog_by_id(profile)
    for cid in case_ids:
        data = _read_json(_case_path(adir, cid))
        if not data or not data.get('evidence'):
            raise ValueError(f'存档原始证据缺失，请重新采集：{cid}')
        selected_cases.append(checked_case(profile, items[cid], data))

    return {
        'schema': 'tvv-interface/v1',
        'rules_version': VERSION,
        'source_type': 'archive',
        'archive_id': archive_id,
        'spec': {'options': {'profile': profile}},
        'identity': {
            'source_type': 'archive',
            'archive_id': archive_id,
            'archive_name': row['name'],
            'standard_model': row['standard_model'],
            'source_kind': row['source_kind'],
            'mixed': any(source_differences(row, case.get('source') or {}) for case in selected_cases),
            'archive_tag': row['tag'],
            'archive_tag_label': ARCHIVE_TAGS.get(row['tag'], '常用平台'),
            'model': row['model'],
            'object_name': row['object_name'] or row['name'],
            'provider_name': row['provider_name'] or row['name'],
            'url': row['url'],
            'created': row['created'],
            'captured_at': check['oldest_captured_at'] or row['updated'],
            'max_age_days': check['max_age_days'],
            **({'channel': row['channel']} if row['channel'] else {}),
        },
        'cases': selected_cases,
    }


@_locked
def export_archive_bytes(store, archive_id: str) -> tuple[str, bytes]:
    """Export a portable, secret-free gzipped JSON archive bundle."""
    row = _get_row(store, archive_id)
    adir = _archive_dir(store, archive_id)
    idx = _load_index(store, archive_id)
    cases = []
    for cid in sorted(idx.keys()):
        data = _read_json(_case_path(adir, cid))
        if data:
            cases.append(data)
    bundle = {
        'schema': BUNDLE_SCHEMA,
        'exported_at': _now_iso(),
        'rules_version': VERSION,
        'archive': {
            'name': row['name'],
            'profile': row['profile'],
            'tag': row['tag'],
            'notes': row['notes'],
            'model': row['model'],
            'provider_name': row['provider_name'],
            'object_name': row['object_name'],
            'url': row['url'],
            'anthropic_url': row['anthropic_url'],
            'channel': row['channel'],
            'created': row['created'],
            'updated': row['updated'],
        },
        'cases': cases,
    }
    raw = json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
    gz = gzip.compress(raw, compresslevel=6)
    safe_name = re.sub(r'[^0-9A-Za-z._-]+', '-', row['name']).strip('-.') or archive_id
    return f'interface-archive-{safe_name}.json.gz', gz


def import_archive_bundle(
    store,
    raw_bytes: bytes,
    *,
    target_archive_id: str | None = None,
    name: str | None = None,
    tag: str | None = None,
    notes: str | None = None,
    merge_mode: str = 'only_missing', allow_mixed=False, preview=False, expected_updated=None,
) -> dict:
    if not raw_bytes:
        raise ValueError('上传的存档文件为空')
    if len(raw_bytes) > 80 * 1024 * 1024:
        raise ValueError('存档文件超过 80 MB 限制')
    try:
        payload_bytes = raw_bytes
        if raw_bytes.startswith(b'\x1f\x8b'):
            with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes)) as gz:
                payload_bytes = gz.read(256 * 1024 * 1024 + 1)
            if len(payload_bytes) > 256 * 1024 * 1024:
                raise ValueError('解压后的存档超过限制')
        bundle = json.loads(payload_bytes.decode('utf-8'))
    except Exception:
        raise ValueError('无法解析存档文件，请上传有效的 .json 或 .json.gz 接口存档包')
    if not isinstance(bundle, dict) or bundle.get('schema') != BUNDLE_SCHEMA:
        raise ValueError('存档包格式不受支持（缺少 tvv-interface-archive/v1 标识）')
    meta = bundle.get('archive') or {}
    cases = bundle.get('cases')
    if not isinstance(meta, dict) or not isinstance(cases, list):
        raise ValueError('存档包结构损坏')
    if any(not isinstance(meta.get(k, ''), str) for k in (*versions.BINDINGS, 'name', 'tag', 'notes', 'profile')):
        raise ValueError('存档包来源信息无效')
    profile = meta.get('profile')
    if profile not in PROFILES:
        raise ValueError('存档包缺少有效的厂商套件')
    new = None
    if target_archive_id:
        if _get_row(store, target_archive_id)['profile'] != profile:
            raise ValueError('目标存档与导入包的厂商套件不一致')
    else:
        new = dict(name=name or meta.get('name') or '导入接口存档', profile=profile,
                   tag=tag or meta.get('tag') or 'platform', notes=meta.get('notes', '') if notes is None else notes)
    # Portable archives must not bind to an arbitrary local object ID.
    source = {k: meta.get(k, '') for k in versions.BINDINGS if k != 'object_id'}
    return upsert_cases(store, target_archive_id, cases, source_meta=source, merge_mode=merge_mode,
                        new_archive=new, allow_mixed=allow_mixed, preview=preview, expected_updated=expected_updated)


def _load_offline_side(store, source: dict, required_kind=None) -> tuple[str, dict, dict[str, dict]]:
    """Load (profile, target_identity, cases_by_id) for either an archive or a historical task side."""
    src_type = (source or {}).get('type')
    src_id = str((source or {}).get('id') or '').strip()
    if required_kind and src_type != 'archive':
        raise ValueError('原厂与供应商对比仅支持已保存的接口存档')
    if src_type == 'archive':
        row = _get_row(store, src_id)
        if source.get('expected_updated') is not None and source['expected_updated'] != row['updated']:
            raise HTTPException(409, f'存档「{row["name"]}」已更新，请刷新后重新确认对比内容')
        if required_kind and row['source_kind'] != required_kind:
            raise ValueError('请选择原厂 API 存档作为 A，供应商实测存档作为 B')
        if required_kind and not (row['standard_model'].strip() or row['model'].strip()):
            raise ValueError('请先为两侧存档指定标准模型')
        profile = row['profile']
        adir = _archive_dir(store, src_id)
        idx = _load_index(store, src_id)
        cases_by_id = {}
        for cid in idx:
            data = _read_json(_case_path(adir, cid))
            if data:
                cases_by_id[cid] = data
        mixed = any(source_differences(row, case.get('source') or {})
                    for cases in (idx, cases_by_id) for case in cases.values())
        if required_kind and mixed:
            raise ValueError('混合来源存档不能用于原厂与供应商对比')
        ident = {
            'source_type': 'archive',
            'archive_id': src_id,
            'archive_name': row['name'],
            'standard_model': row['standard_model'],
            'source_kind': row['source_kind'],
            'mixed': mixed,
            'archive_tag': row['tag'],
            'archive_tag_label': ARCHIVE_TAGS.get(row['tag'], '常用平台'),
            'name': row['name'],
            'object_id': row['object_id'],
            'object_name': row['object_name'] or row['name'],
            'provider_name': row['provider_name'] or row['name'],
            'model': row['model'] or row['name'],
            'url': row['url'],
            'captured_at': row['updated'],
            **({'channel': row['channel']} if row['channel'] else {}),
        }
        return profile, ident, cases_by_id
    if src_type == 'task':
        side = (source.get('side') or 'a').lower()
        profile, meta, extracted = _extract_cases_from_task(store, src_id, side=side)
        cases_by_id = {c['id']: c for c in extracted if c.get('id')}
        ident = {
            'source_type': 'task',
            'task_id': src_id,
            'side': side,
            'name': f"{meta.get('object_name') or meta.get('provider_name') or '历史任务'} (#{src_id[:8]})",
            'object_id': meta.get('object_id', ''),
            'object_name': meta.get('object_name', ''),
            'provider_name': meta.get('provider_name', 'unknown'),
            'model': meta.get('model', ''),
            'url': meta.get('url', ''),
            'captured_at': meta.get('captured_at', ''),
            **({'channel': meta['channel']} if meta.get('channel') else {}),
        }
        return profile, ident, cases_by_id
    raise ValueError('离线对比来源仅支持接口存档（archive）或历史任务（task）')


def run_offline_compare(store, *, source_a: dict, source_b: dict, case_ids: list[str] | None = None,
                        official_pair: bool = False) -> dict:
    """Zero-token offline comparison between any two archived sides, persisted as a full task + report."""
    # Read and validate both origins under a single lock. A stale selection
    # must never silently compare a reclassified or newly mixed archive.
    with _ARCHIVE_LOCK:
        if official_pair and source_a['id'].strip() == source_b['id'].strip():
            raise ValueError('原厂与供应商对比需要两个不同的存档')
        profile_a, ident_a, cases_a = _load_offline_side(store, source_a, 'official' if official_pair else None)
        profile_b, ident_b, cases_b = _load_offline_side(store, source_b, 'vendor' if official_pair else None)
        if official_pair:
            a, b = [(ident['standard_model'].strip() or ident['model'].strip()).casefold() for ident in (ident_a, ident_b)]
            if a != b:
                raise ValueError('两侧存档的标准模型不一致，无法进行原厂与供应商对比')
    if profile_a != profile_b:
        raise ValueError('两侧所属厂商测试套件不同，无法进行离线对比')
    profile = profile_a
    cat_list = catalog(profile)
    cat_map = {c['id']: c for c in cat_list}

    def side_valid(cases_map: dict[str, dict], cid: str) -> bool:
        entry = cases_map.get(cid)
        item = cat_map.get(cid)
        if not entry or not item:
            return False
        try:
            cases_map[cid] = checked_case(profile, item, entry)
        except ValueError:
            return False
        return True

    if case_ids:
        chosen = list(dict.fromkeys(case_ids))
        missing_a = [cid for cid in chosen if not side_valid(cases_a, cid)]
        missing_b = [cid for cid in chosen if not side_valid(cases_b, cid)]
        errs = []
        if missing_a:
            errs.append(f'平台 A 缺失或需刷新 {len(missing_a)} 项')
        if missing_b:
            errs.append(f'平台 B 缺失或需刷新 {len(missing_b)} 项')
        if errs:
            raise ValueError('离线对比失败：' + '；'.join(errs) + '。请勾选双方共同有效覆盖的用例。')
    else:
        chosen = [c['id'] for c in cat_list if side_valid(cases_a, c['id']) and side_valid(cases_b, c['id'])]
        if not chosen:
            raise ValueError('两侧没有共同的有效存档用例，无法进行离线对比')

    # Compute oldest captured date per side for accurate soft expiry warnings.
    for ident, cases_map in ((ident_a, cases_a), (ident_b, cases_b)):
        dates = [cases_map[cid].get('captured_at') for cid in chosen if cases_map[cid].get('captured_at')]
        if dates:
            ident['captured_at'] = min(dates)
            ident['max_age_days'] = _age_days(ident['captured_at'])

    task_id = uuid.uuid4().hex
    ts = _now_iso()
    protocols = [p for p in PROTOCOLS if any(cat_map[cid]['protocol'] == p for cid in chosen)]
    spec = {
        'mode': 'consistency',
        'object_id': '',
        'model': ident_a.get('model') or ident_a.get('name', ''),
        'protocols': protocols,
        'datasets': [],
        'all': False,
        'case_ids': chosen,
        'options': {
            'operation': 'offline_compare',
            'profile': profile,
            'timeout': '300',
            'provider-name': ident_a.get('provider_name') or 'unknown',
            **({'channel': ident_a['channel']} if ident_a.get('channel') else {}),
        },
        'target_b': {
            'object_id': '',
            'model': ident_b.get('model') or ident_b.get('name', ''),
            'provider_name': ident_b.get('provider_name') or 'unknown',
            **({'channel': ident_b['channel']} if ident_b.get('channel') else {}),
        },
        'offline_sources': {'a': source_a, 'b': source_b},
        'rules_version': VERSION,
    }
    folder = store.directory / 'tasks' / task_id
    out_dir = folder / 'artifacts/consistency'
    out_dir.mkdir(parents=True, exist_ok=True)

    report_cases = []
    for cid in chosen:
        item = cat_map[cid]
        ca = dict(cases_a[cid])
        cb = dict(cases_b[cid])
        comp = compare(cb, ca)
        row = {
            **{k: item[k] for k in ('id', 'name', 'purpose', 'group', 'protocol')},
            'platform_a': ca,
            'platform_b': cb,
            'finished': True,
            'comparison': comp,
        }
        for field in ('notes', 'category', 'doc_ref'):
            if field in item:
                row[field] = item[field]
        _write_json(out_dir / f'{cid}.a.json', ca)
        _write_json(out_dir / f'{cid}.b.json', cb)
        _write_json(out_dir / f'{cid}.json', row)
        compact = {
            **row,
            'platform_a': {k: v for k, v in ca.items() if k != 'evidence'},
            'platform_b': {k: v for k, v in cb.items() if k != 'evidence'},
        }
        report_cases.append(compact)

    summary_doc = {
        'schema': 'tvv-interface/v2',
        'rules_version': VERSION,
        'spec': spec,
        'created': ts,
        'operation': 'offline_compare',
        'profile': PROFILES[profile],
        'targets': {'a': ident_a, 'b': ident_b},
        'cases': report_cases,
        'requests_sent': 0,
        'planned_requests': 0,
        'status': 'completed',
        'counts': dict(Counter(c['comparison']['status'] for c in report_cases)),
        'severity_counts': {
            lvl: sum(1 for c in report_cases if c.get('comparison', {}).get('severity') == lvl)
            for lvl in ('A', 'B')
        },
    }
    _write_json(out_dir / 'summary.json', summary_doc)
    _write_json(out_dir / 'progress.json', {
        'completed': len(report_cases), 'total': len(chosen),
        'requests_sent': 0, 'planned_requests': 0, 'stage': '离线对比完成（0 请求）',
    })

    # Package results.tar.gz just like publish_artifacts does.
    art_root = folder / 'artifacts'
    files = [p for p in art_root.rglob('*') if p.is_file()]
    if files:
        with tarfile.open(art_root / 'results.tar.gz', 'w:gz') as archive:
            for p in files:
                archive.add(p, arcname=p.relative_to(art_root))

    (folder / 'run.log').write_text(
        f'离线接口一致性对比（0 请求）\n'
        f'平台 A：{ident_a.get("name")}（模型：{ident_a.get("model")}，采于 {ident_a.get("captured_at", "")}）\n'
        f'平台 B：{ident_b.get("name")}（模型：{ident_b.get("model")}，采于 {ident_b.get("captured_at", "")}）\n'
        f'共离线对比 {len(chosen)} 个用例，一致 {summary_doc["counts"].get("consistent", 0)}，'
        f'一般差异 {summary_doc["severity_counts"]["B"]}，严重差异 {summary_doc["severity_counts"]["A"]}，'
        f'无法验证 {summary_doc["counts"].get("inconclusive", 0)}。\n',
        encoding='utf-8',
    )

    provenance = baselines.provenance(spec)
    payload = {
        'spec': spec,
        'object': {'id': '', 'name': ident_a.get('name', '存档 A'), 'url': ident_a.get('url', '')},
        'target_b': {'id': '', 'name': ident_b.get('name', '存档 B'), 'url': ident_b.get('url', '')},
        'replay_of': None,
        'retry_of': None,
        'framework_commit': provenance['commit'], 'provenance': provenance,
    }
    store.execute(
        'INSERT INTO tasks(id,payload,secrets,status,created,started,finished,error,exit_code) VALUES(?,?,?,?,?,?,?,?,?)',
        (task_id, json.dumps(payload), store.encrypt({}), 'succeeded', ts, ts, ts, '', 0),
    )
    return store.task(task_id)
