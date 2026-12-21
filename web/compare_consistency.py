"""Read-only interface matrix. No task creation, archive repair or model calls."""
from dataclasses import dataclass
from pathlib import Path
import re

from tvv.consistency import VERSION
from tvv.consistency.catalog import PROFILES, PROTOCOLS
from tvv.consistency.checks import compare

from . import interface_archives as archives
from .baselines import digest


def _model(row):
    return (row.get('standard_model') or row.get('model') or '').strip()


def _provider(row):
    name = row.get('provider_name')
    if not name or name == 'unknown':
        name = row.get('object_name') or row.get('name') or '未知供应商'
    return name


@dataclass
class _Snapshot:
    row: dict
    path: Path
    index: dict
    valid: set
    key: str
    label: str
    created: str
    superseded: str


def _fingerprint(row, path, index):
    # Two versions can have identical index entries but different wire data.
    # Archive writes replace files atomically, including version checkouts.
    stamps = []
    if (path / 'cases').is_symlink():
        raise ValueError('存档路径无效')
    for cid in sorted(index):
        if not archives._CASE_ID_RE.fullmatch(cid):
            raise ValueError('用例标识无效')
        file = path / 'cases' / f'{cid}.json'
        if file.is_symlink():
            raise ValueError('用例路径无效')
        if not file.is_file():
            stamps.append(None)
            continue
        stat = file.stat()
        stamps.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
    return digest([VERSION, row['id'], row['profile'], _model(row), row['source_kind'],
                   [row[k] for k in archives.versions.BINDINGS], path.name, index, stamps])[:32]


def _versions(store, row):
    root = store.directory / 'interface-archives' / row['id']
    if root.is_symlink() or root.parent.is_symlink():
        return
    yield root, row, '当前版', ''
    if (root / 'versions').is_symlink():
        return
    for meta_file in sorted((root / 'versions').glob('*/version.json')):
        path = meta_file.parent
        if not re.fullmatch('[a-f0-9]{32}', path.name) or path.is_symlink() or meta_file.is_symlink():
            continue
        meta = archives._read_json(meta_file) or {}
        if (meta.get('id') != path.name or not meta.get('count') or (path / 'pending').exists()
                or not isinstance(meta.get('binding'), dict) or not archives._parse_iso(meta.get('created'))
                or not all(isinstance(meta['binding'].get(k), str) for k in archives.versions.BINDINGS)):
            continue
        binding = {k: meta['binding'][k] for k in archives.versions.BINDINGS}
        yield path, {**row, **binding}, '历史版 ' + path.name[:6], meta['created']


def _snapshots(store):
    records = store.rows("SELECT * FROM interface_archives WHERE source_kind IN ('vendor','official') "
                         "ORDER BY updated DESC")
    result = []
    for record in records:
        if not archives._ID_RE.fullmatch(record['id']) or record['profile'] not in PROFILES:
            continue
        items = archives._catalog_by_id(record['profile'])
        for path, row, version, superseded in _versions(store, record):
            # Require a saved index here, even if a partial one could be reconstructed.
            if (path / 'index.json').is_symlink():
                continue
            index = (archives._read_json(path / 'index.json') or {}).get('cases')
            if not _model(row) or not isinstance(index, dict):
                continue
            try:
                if any(archives.source_differences(row, entry.get('source') or {}) for entry in index.values()):
                    continue
                valid = {cid for cid, entry in index.items() if cid in items and archives._entry_is_complete(entry)
                         and archives._entry_sig_matches(entry, row['profile'], items[cid])}
                if not valid:
                    continue
                key = _fingerprint(row, path, index)
                created = max(index[cid].get('captured_at') or '' for cid in valid) or row['updated']
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            if not archives._parse_iso(created):
                continue
            label = f"{row['name']} · {version} · {created[:10]}"
            result.append(_Snapshot(row, path, index, valid, key, label, created, superseded))
    return sorted(result, key=lambda s: (not s.superseded, s.superseded, s.created), reverse=True)


def _base(reference):
    return dict(model=_model(reference.row), group=reference.key, group_label=reference.label,
                _reference=reference)


def _archive_item(ref, vendor):
    if (vendor.row['profile'] != ref.row['profile'] or _model(ref.row).casefold() != _model(vendor.row).casefold()
            or not ref.valid.intersection(vendor.valid)):
        return None
    return dict(**_base(ref), id=f'archive:{vendor.key}:{ref.key}', task_id='', kind='archive',
                created=vendor.created, provider=_provider(vendor.row), channel=vendor.row['channel'],
                summary=f'{vendor.label} · {len(vendor.valid)} 个有效用例', _vendor=vendor)


def _live_target(task, report, target):
    """Resolve B from frozen data only. An archive ID can be reclassified later."""
    opts = task['spec']['options']
    recorded = report['spec']['options']
    if any(opts.get(k) != recorded.get(k) for k in opts.keys() | recorded.keys() if k.startswith('sync-archive-')):
        raise ValueError('平台 B 的存档配置与原报告不一致')
    archive_id = opts.get('sync-archive-id')
    kind = opts.get('sync-archive-source-kind')
    model = opts.get('sync-archive-standard-model')
    if 'archive_classification' in task:
        frozen = task['archive_classification']
        if (not archive_id or frozen.get('id') != archive_id
                or (kind is not None and kind != frozen.get('source_kind'))
                or (model is not None and model != frozen.get('standard_model'))):
            raise ValueError('平台 B 的同步目标与存档归类快照不一致')
        kind, model = frozen.get('source_kind'), frozen.get('standard_model')
    if kind == 'official' or opts.get('sync-archive-tag') == 'official':
        raise ValueError('平台 B 是原厂 API，不能作为供应商实测参与对比')
    if archive_id or opts.get('sync-archive-name'):
        # Old tasks may only have an ID and a timestamp. Neither identifies
        # the original source kind or a possible standard model override.
        if kind != 'vendor' or (archive_id and not isinstance(model, str)):
            raise ValueError('原报告未保存平台 B 的完整供应商归类，请选择已归类的供应商实测存档')
    live = task['spec'].get('target_b') or task['spec']
    if (task.get('target_b') or task.get('object') or {}).get('is_official'):
        raise ValueError('平台 B 是原厂 API，不能作为供应商实测参与对比')
    return {**target, 'standard_model': model or live.get('standard_model') or target.get('standard_model')}


def _report_item(store, task, refs):
    spec, tid = task['spec'], task['id']
    opts = spec['options']
    op, profile = opts['operation'], opts['profile']
    if op == 'record':
        raise ValueError('单侧采集没有一致性结论，请在按供应商选择中使用已归类的存档')
    if task['status'] != 'succeeded':
        raise ValueError('仅已完成的接口对比报告可用')
    if op not in ('direct', 'compare', 'offline_compare') or not archives._ID_RE.fullmatch(tid):
        raise ValueError('历史任务类型不支持对比')
    folder = store.directory / 'tasks' / tid
    results = archives._task_results_dir(folder)
    if (folder.is_symlink() or not results.resolve().is_relative_to(folder.resolve())
            or (results / 'summary.json').is_symlink() or (results / 'reference.json').is_symlink()
            or (folder / 'reference.json').is_symlink()):
        raise ValueError('接口报告路径无效')
    report = archives._read_json(results / 'summary.json') or {}
    if (not report.get('cases') or report.get('operation') != op or report.get('status') != 'completed'
            or report['spec']['options']['profile'] != profile):
        raise ValueError('没有可用的接口对比报告')
    version = report.get('rules_version')
    if version != spec.get('rules_version') or version not in (VERSION, '7'):
        raise ValueError('历史报告的判定规则与当前版本不同')
    cases = {c['id']: c for c in report['cases']}
    if len(cases) != len(report['cases']):
        raise ValueError('报告中有重复用例')
    if op == 'compare':
        a = report.get('reference') or {}
        b = dict(model=spec['model'], provider_name=opts['provider-name'], channel=opts.get('channel'),
                 name=task['object']['name'])
    else:
        a, b = report['targets']['a'], report['targets']['b']
    if op in ('compare', 'direct'):
        b = _live_target(task, report, b)
    if (a.get('mixed') or b.get('mixed') or a.get('source_kind') == 'vendor'
            or b.get('source_kind') == 'official'):
        raise ValueError('需要同一原厂对照与来源明确的供应商实测')
    archive_id = a.get('archive_id')
    origin = tid if op == 'direct' else a.get('task_id')
    # A single changed request must not disqualify the rest of a v7 batch.
    # Only compatible IDs participate in selecting a frozen reference, then
    # exact timestamps and original evidence are still mandatory for each.
    compatible = set(cases)
    if version != VERSION:
        definitions = archives._catalog_by_id(profile)
        compatible = {cid for cid, c in cases.items() if cid in definitions and
                      archives._entry_sig_matches(c if op == 'compare' else c.get('platform_b') or {},
                                                  profile, definitions[cid])}
        if not compatible:
            raise ValueError('用例请求条件已变化，请补采后再对比')
    candidates = [r for r in refs if r.row['profile'] == profile and compatible <= r.valid
                  and (r.row['id'] == archive_id if archive_id else origin and all(
                      (r.index[cid].get('source') or {}).get('task_id') == origin for cid in compatible))]
    if not candidates:
        raise ValueError('未找到同一原厂存档版本，无法横向对比')
    # Live comparisons pin their A side in reference.json. Offline reports and
    # direct runs put compact A observations in the summary. Matching by archive
    # name or model alone would silently move a report to a newer reference.
    if op == 'compare':
        _, frozen = archives._task_reference(folder, results)
    else:
        frozen = {cid: c.get('platform_a') or {} for cid, c in cases.items()}
    refs = [r for r in candidates if all(
        frozen.get(cid, {}).get('captured_at') and frozen[cid]['captured_at'] == r.index[cid].get('captured_at')
        for cid in compatible)]
    if not refs:
        raise ValueError('原厂证据不匹配或快照缺失')
    # If unrelated cases changed, prefer the historical version that was
    # current at execution. The wire data is compared again when opening.
    before = [r for r in refs if r.superseded and r.superseded >= task['created']]
    ref = min(before, key=lambda r: r.superseded) if before else refs[0]
    model = _model(ref.row).casefold()
    if (_model(b).casefold() != model or (_model(a).casefold() != model and archive_id)):
        raise ValueError('供应商与原厂的标准模型不同')
    label = '历史报告' if version == VERSION else f'按当前规则离线复核 {len(compatible)} 项'
    return dict(**_base(ref), id=f'{tid}:{ref.key}', task_id=tid, kind='task',
                created=task['created'], provider=_provider(b), channel=b.get('channel') or '',
                summary=f'{label} · {len(cases)} 个用例', _task=task, _revision=digest(report),
                _compatible=compatible)


@archives._locked
def catalog(store, tasks):
    snapshots = _snapshots(store)
    refs = [r for r in snapshots if r.row['source_kind'] == 'official']
    vendors = [r for r in snapshots if r.row['source_kind'] == 'vendor']
    items = [item for ref in refs for vendor in vendors if (item := _archive_item(ref, vendor))]
    for task in tasks:
        try:
            items.append(_report_item(store, task, refs))
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) else '报告信息不完整'
            items.append(dict(id=task['id'], task_id=task['id'], kind='task', model=task['spec'].get('model', ''),
                              provider='', channel='', summary='', group='', group_label='',
                              created=task.get('created', ''), disabled=reason))
    return items


def _read_cases(store, snapshot):
    # Recheck version and identity under the archive lock. A stale selection
    # must fail closed, even if its archive has since been renamed/reclassified.
    row = archives._get_row(store, snapshot.row['id'])
    if snapshot.path.is_symlink() or (snapshot.path / 'index.json').is_symlink():
        raise ValueError('存档路径无效')
    index = (archives._read_json(snapshot.path / 'index.json') or {}).get('cases')
    if (row['updated'] != snapshot.row['updated'] or not isinstance(index, dict)
            or _fingerprint(snapshot.row, snapshot.path, index) != snapshot.key):
        raise ValueError('存档已变化，请重新选择对比批次')
    result = {}
    for cid in index:
        raw = archives._read_json(archives._case_path(snapshot.path, cid)) or {}
        if (not isinstance(raw.get('source', {}), dict)
                or archives.source_differences(snapshot.row, raw.get('source') or {})):
            raise ValueError('存档混合了不同来源，无法对比')
        result[cid] = raw
    return result


def _detail(comparison):
    # Explicit public projection. Wire data, endpoints, headers and observed
    # user content belong in the original report, not in the comparison API.
    status = comparison.get('status')
    if status not in ('consistent', 'different', 'inconclusive', 'not_run'):
        return dict(status='inconclusive', reason='历史结论不完整')
    diffs = [{k: d[k] for k in ('name', 'severity', 'diagnosis') if isinstance(d.get(k), str)}
             for d in comparison.get('differences') or [] if isinstance(d, dict)]
    notes = [{k: d[k] for k in ('name', 'diagnosis') if isinstance(d.get(k), str)}
             for d in comparison.get('observations') or [] if isinstance(d, dict)]
    reason = comparison.get('reason')
    severity = comparison.get('severity')
    return dict(status=status, reason=reason if isinstance(reason, str) else '',
                severity=severity if severity in ('A', 'B', 'C') else None, differences=diffs,
                observations=notes, is_default=comparison.get('is_default') is True)


def _wire_records(case):
    """A re-parsed snapshot can have newer derived observations than its source."""
    evidence = case.get('evidence')
    if not isinstance(evidence, list) or not all(isinstance(ev, dict) for ev in evidence):
        return []
    return [{k: v for k, v in ev.items() if k != 'observed'} for ev in evidence]


def _historical(store, item, reference, definitions):
    task = item['_task']
    folder = store.directory / 'tasks' / task['id']
    results = archives._task_results_dir(folder)
    report = archives._read_json(results / 'summary.json') or {}
    if digest(report) != item['_revision']:
        raise ValueError('原报告已变化，请重新选择对比批次')
    live = report['operation'] == 'compare'
    frozen = archives._task_reference(folder, results)[1] if live else {}
    cells = {}
    for case in report['cases']:
        cid = case['id']
        if cid not in item['_compatible']:
            cells[cid] = dict(status='inconclusive', reason='请求条件已变化，需补采')
            continue
        expected = reference[cid]
        source = results / f'{cid}.a.json'
        if not live and source.is_symlink():
            raise ValueError('历史证据文件路径无效')
        left = frozen.get(cid, {}) if live else archives._read_json(source) or {}
        original = _wire_records(expected)
        if (not original or _wire_records(left) != original
                or left.get('captured_at') != expected.get('captured_at')):
            raise ValueError('历史报告与选定原厂版本的证据不一致，请重新选择')
        right = case if live else case.get('platform_b') or {}
        profile = item['_reference'].row['profile']
        if not all(archives._entry_sig_matches(row, profile, definitions[cid]) for row in (expected, left, right)):
            cells[cid] = dict(status='inconclusive', reason='请求规则不一致，无法验证')
        elif report.get('rules_version') != VERSION:
            # Never mix persisted, answer-based v7 verdicts with v8 results.
            # Rebuild both sides in memory and leave the original task intact.
            path = results / (cid + ('.json' if live else '.b.json'))
            if path.is_symlink():
                raise ValueError('历史证据文件路径无效')
            candidate = archives._read_json(path) or {}
            try:
                if not right.get('captured_at') or candidate.get('captured_at') != right['captured_at']:
                    raise ValueError('供应商证据不匹配')
                a, b = [archives.checked_case(profile, definitions[cid], {'id': cid, **row})
                        for row in (left, candidate)]
                cells[cid] = _detail(compare(b, a))
            except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
                cells[cid] = dict(status='inconclusive', reason='原始证据不完整或不可复核，需补采')
        else:
            cells[cid] = _detail(case.get('comparison') or {})
    for cid in task['spec'].get('case_ids', []):
        cells.setdefault(cid, dict(status='not_run', reason='已选择该用例，但任务未执行到此处'))
    # A report may have been created from a subset of the reference archive.
    # Keep reference-only rows visible even if every selected report skipped them.
    for cid in item['_reference'].valid:
        cells.setdefault(cid, dict(status='unmeasured', reason='该批次未选择此用例'))
    return cells


@archives._locked
def load(store, item):
    if item.get('disabled'):
        raise ValueError(item['disabled'])
    snapshot = item['_reference']
    profile = snapshot.row['profile']
    definitions = archives._catalog_by_id(profile)
    reference = _read_cases(store, snapshot)
    if item['kind'] == 'task':
        cells = _historical(store, item, reference, definitions)
    else:
        candidate = _read_cases(store, item['_vendor'])
        cells = {}
        for cid in definitions.keys() & (reference.keys() | candidate.keys()):
            if cid not in reference:
                cells[cid] = dict(status='inconclusive', reason='原厂存档未覆盖该用例')
            elif cid not in candidate:
                cells[cid] = dict(status='unmeasured', reason='供应商存档未测该用例')
            else:
                try:
                    a, b = [archives.checked_case(profile, definitions[cid], side[cid])
                            for side in (reference, candidate)]
                    cells[cid] = _detail(compare(b, a))
                except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
                    cells[cid] = dict(status='inconclusive', reason='证据缺失、不完整或用例规则已变化')
    cases = [dict(id=cid, name=d['name'].removeprefix('[' + PROTOCOLS[d['protocol']] + '] '),
                  protocol=d['protocol'], **cells[cid]) for cid, d in definitions.items() if cid in cells]
    return dict(profile=profile, cases=cases)
