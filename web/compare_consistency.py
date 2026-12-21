"""Read-only interface matrix. No task creation, archive repair or model calls."""
from datetime import timedelta, timezone
import re

from fastapi import HTTPException

from tvv.consistency import VERSION
from tvv.consistency.catalog import PROFILES, PROTOCOLS
from tvv.consistency.checks import compare

from . import interface_archives as archives
from .baselines import digest
from .interface_history import _read, _report, frozen_reference, measurement_identity


def _model(row):
    return (row.get('standard_model') or row.get('model') or '').strip()


def _provider(row):
    name = row.get('provider_name')
    if not name or name == 'unknown':
        name = row.get('object_name') or row.get('name') or '未知供应商'
    return name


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


_INVALID = (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError, OverflowError)


def _stamp(path):
    if path.is_symlink():
        raise ValueError('历史证据文件路径无效')
    if not path.is_file():
        return None
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def _measurement(store, task, catalogs):
    spec = task['spec']
    opts = spec['options']
    op, profile = opts['operation'], opts['profile']
    if op == 'offline_compare':
        raise ValueError('离线对比没有新增实测，请选择原始供应商任务')
    if op not in ('direct', 'record', 'compare') or task['status'] != 'succeeded':
        raise ValueError('仅支持已完成的接口实测任务')
    folder, results, report, cases = _report(store, task)
    recorded = report.get('spec') or {}
    saved = recorded.get('options') or {}
    if profile not in PROFILES:
        raise ValueError('旧版套件已停用，原报告仍可查看。请用当前套件重新采集后对比')
    if (not cases or report.get('status') != 'completed' or report.get('operation') != op
            or saved.get('profile') != profile or saved.get('operation') != op):
        raise ValueError('没有可用的接口实测报告')
    version = report.get('rules_version')
    if version != spec.get('rules_version') or version not in (VERSION, '7'):
        raise ValueError('历史报告的判定规则与当前版本不兼容')
    if any(opts.get(k) != saved.get(k) for k in opts.keys() | saved.keys()
           if k.startswith(('sync-archive-', 'archive-'))):
        raise ValueError('存档配置与原报告不一致')
    if (any(recorded.get(k) != spec.get(k) for k in ('object_id', 'model', 'standard_model', 'target_b'))
            or any(opts.get(k) != saved.get(k) for k in ('provider-name', 'channel'))):
        raise ValueError('实测对象与原报告不一致')
    if op == 'direct':
        for side, obj, live in [('a', task['object'], spec), ('b', task['target_b'], spec['target_b'])]:
            target = report['targets'][side]
            if target['id'] != obj['id'] or target['model'] != live['model']:
                raise ValueError('实测对象与原报告不一致')
    target = measurement_identity(task)
    if profile not in catalogs:
        catalogs[profile] = archives._catalog_by_id(profile)
    definitions = catalogs[profile]
    suffix = '.b.json' if op == 'direct' else '.json'
    stamps = {cid: _stamp(results / (cid + suffix)) for cid in cases}
    entries = {cid: (row.get('platform_b') or {}) if op == 'direct' else row for cid, row in cases.items()}
    compatible = {cid for cid, entry in entries.items() if cid in definitions and stamps[cid]
                  and archives._entry_sig_matches(entry, profile, definitions[cid])}
    disabled = ''
    if target['source_kind'] == 'official':
        disabled = '原厂 API 仅用于对照，请选择供应商实测批次'
    elif target['source_kind'] != 'vendor':
        disabled = '原报告未保存完整的供应商归类，请选择其他实测任务'
    elif not compatible:
        disabled = '实测证据缺失或请求条件已变化，请补采后再对比'
    elif not any(entries[c].get('evidence_complete', entries[c].get('reference_usable')) for c in compatible):
        disabled = '没有完整的供应商响应证据，请补采后再对比'
    label = '供应商复测' if task.get('retest_of') else {
        'record': '单侧采集', 'compare': '对比存档', 'direct': '双侧直比'}[op]
    return dict(model=_model(target), provider=_provider(target), channel=target['channel'],
                group=profile, group_label=PROFILES[profile]['name'], disabled=disabled,
                summary=f'{label} · {len(cases)} 个用例', _task=task, _target=target,
                _folder=folder, _results=results, _reference=report.get('reference'),
                _revision=digest([VERSION, report, stamps]), _stamps=stamps,
                _captures={cid: row.get('captured_at') for cid, row in entries.items()},
                _left={cid: (row.get('platform_a') or {}).get('captured_at') for cid, row in cases.items()}
                if op == 'direct' else {}, _compatible=compatible)


def catalog(store, tasks):
    # One row per historical measurement. Do not read response bodies on every
    # visit to history, or expand each task into one row per matching archive.
    catalogs, items = {}, []
    for task in tasks:
        spec = task['spec']
        item = dict(id=task['id'], task_id=task['id'], kind='task', created=task.get('created', ''),
                    model=spec.get('model', ''), operation=spec.get('options', {}).get('operation', ''),
                    retest=bool(task.get('retest_of')))
        try:
            item.update(_measurement(store, task, catalogs))
        except _INVALID as exc:
            item['disabled'] = str(exc) if isinstance(exc, ValueError) else '报告信息不完整'
        items.append(item)
    return items


def _checked(profile, definition, raw, model, captured):
    """Re-parse the actual exchange. Retain only what the behavioral judge needs."""
    if not archives._parse_iso(captured) or raw.get('captured_at') != captured:
        raise ValueError('证据采集时间不一致')
    case = archives.checked_case(profile, definition, raw)
    if case['evidence'][0]['request']['model'] != model:
        raise ValueError('证据模型与任务不一致')
    return {k: case[k] for k in ('case_signature', 'checks', 'facts', 'is_default', 'evidence_complete')}


def _supplier(item, definitions):
    folder = item['_results']
    suffix = '.b.json' if item['operation'] == 'direct' else '.json'
    cells = {}
    for cid in item['_task']['spec']['case_ids']:
        if cid not in item['_captures']:
            cells[cid] = dict(status='not_run', reason='本批次已选该用例，但未执行')
            continue
        path = folder / (cid + suffix)
        if _stamp(path) != item['_stamps'][cid]:
            raise HTTPException(409, '实测证据已变化，请重新选择')
        try:
            if cid not in item['_compatible']:
                raise ValueError
            raw = _read(path)
            if item['operation'] == 'direct':
                raw = {'id': cid, **raw}
            cells[cid] = _checked(item['group'], definitions[cid], raw, item['_target']['model'],
                                  item['_captures'][cid])
        except _INVALID:
            cells[cid] = dict(status='inconclusive', reason='供应商证据缺失、不完整或请求条件已变化，请补采')
    return cells


def _task_source(item, index):
    """An A-side title, or being chosen as A in the past, proves no provenance."""
    task, op = item['_task'], item['operation']
    spec, results = task['spec'], item['_results']
    if op == 'compare':
        snapshot, cases = frozen_reference(task, item['_folder'], results, {'reference': item['_reference']})
        revision = digest(snapshot)
        if task.get('reference_digest') and task['reference_digest'] != revision:
            return
        identity = snapshot['identity']
        if identity.get('mixed') or snapshot.get('rules_version') not in ('7', VERSION):
            return
        if any(archives.source_differences(identity, case.get('source') or {}) for case in cases.values()):
            return
        if not identity.get('source_kind'):
            # Only a retained, explicitly classified acquisition can attest a legacy snapshot.
            origin = index.get(identity.get('task_id'))
            if not origin or origin[0]['operation'] != 'record' or origin[0]['group'] != item['group']:
                return
            target = origin[0]['_target']
            if target['model'] != identity['model'] or target['source_kind'] != 'official':
                return
            identity = target
        if identity.get('source_kind') != 'official':
            return
        return identity, '原厂快照', cases, lambda cid: cases[cid], revision
    if op == 'direct':
        if not task['object'].get('is_official'):
            return
        identity = spec
        suffix, entries = '.a.json', item['_left']
    else:
        identity = item['_target']
        if identity['source_kind'] != 'official':
            return
        suffix, entries = '.json', item['_captures']
    revision = digest([entries, {cid: _stamp(results / (cid + suffix)) for cid in entries}])
    def read(cid):
        raw = _read(results / (cid + suffix))
        return {'id': cid, **raw} if op == 'direct' else raw

    return identity, '原厂实测', {cid: {'captured_at': ts} for cid, ts in entries.items()}, read, revision


def _reference(key, kind, label, target, entries, read, profile, definitions, wanted, revision):
    checked, fingerprints, times = {}, {}, []
    for cid in wanted.intersection(entries, definitions):
        try:
            raw = read(cid)
            if kind == 'archive' and archives.source_differences(target, raw.get('source') or {}):
                return
            captured = entries[cid]['captured_at']
            case = _checked(profile, definitions[cid], raw, target['model'], captured)
            # An archive, its source task and many later retests can all point
            # to exactly the same wire exchanges. Show that capture only once.
            exchanges = [{k: v for k, v in ev.items() if k != 'observed'} for ev in raw['evidence']]
            fingerprints[cid] = digest([captured, exchanges])
            times.append(archives._parse_iso(captured))
            checked[cid] = case
        except _INVALID:
            continue
    if not checked:
        return
    latest = max(times)
    date = latest.astimezone(timezone(timedelta(hours=8))).strftime('%Y/%m/%d %H:%M')
    public = dict(id=key, kind=kind, label=f'{label} · {date}', created=latest.isoformat(),
                  revision=digest([VERSION, key, label, _model(target), revision]))
    return public, checked, frozenset(fingerprints.items())


def _references(store, index, profile, model, definitions, wanted):
    records = store.rows("SELECT * FROM interface_archives WHERE source_kind='official' AND profile=? "
                         "ORDER BY updated DESC", (profile,))
    for record in records:
        if not archives._ID_RE.fullmatch(record['id']):
            continue
        for path, target, version, superseded in _versions(store, record):
            if _model(target).casefold() != model:
                continue
            try:
                with archives._ARCHIVE_LOCK:
                    if not store.rows('SELECT 1 FROM interface_archives WHERE id=? AND updated=?',
                                      (record['id'], record['updated'])):
                        break
                    if (path / 'cases').is_symlink() or path.is_symlink():
                        continue
                    entries = _read(path / 'index.json').get('cases')
                    if not isinstance(entries, dict) or not wanted.intersection(entries):
                        continue
                    if any(archives.source_differences(target, e.get('source') or {}) for e in entries.values()):
                        continue
                    entries = {cid: e for cid, e in entries.items() if cid in definitions
                               and archives._entry_is_complete(e)
                               and archives._entry_sig_matches(e, profile, definitions[cid])}
                    key = 'archive:' + target['id'] + ':' + (path.name if superseded else 'current')
                    revision = digest([entries, {cid: _stamp(path / 'cases' / (cid + '.json')) for cid in entries}])
                    result = _reference(key, 'archive', target['name'] + ' · ' + version, target, entries,
                                        lambda cid: _read(path / 'cases' / (cid + '.json')),
                                        profile, definitions, wanted, revision)
                if result:
                    yield *result, False
            except _INVALID:
                continue
    # Prefer the original task over a comparison that reused its evidence.
    def preference(pair):
        item, _ = pair
        return item['operation'] == 'compare', -len(item.get('_captures', {}))

    for item, _ in sorted(index.values(), key=preference):
        if item.get('group') != profile:
            continue
        if item['operation'] == 'compare' and not wanted.intersection(item['_captures']):
            continue
        try:
            source = _task_source(item, index)
            if not source:
                continue
            target, name, entries, read, revision = source
            if _model(target).casefold() != model or not wanted.intersection(entries):
                continue
            tid = item['task_id']
            result = _reference('task:' + tid, 'task', name + ' · #' + tid[:8], target, entries, read,
                                profile, definitions, wanted, revision)
            if result:
                yield *result, item['operation'] == 'compare'
        except _INVALID:
            continue


def _value(key, value):
    # Only expose categories computed by the checker and known protocol values.
    # In particular, error fields, schema paths and tools may include user text.
    if value is None:
        return '未记录'
    if type(value) is bool:
        return '是' if value else '否'
    if type(value) in (float, int) and key not in ('error.type', 'error.code', 'role', 'finish'):
        return str(value)
    if key == 'handling':
        return '接受' if value == 'accepted' else '拒绝'
    if key == 'error' and isinstance(value, dict):
        param = value.get('field')
        field = param if param and param == value.get('target') else '其他字段' if param else '字段未知'
        return field + ' · ' + (value.get('reason') or '原因未知')
    if isinstance(value, dict):
        if key == 'prefix_cache_probe':
            rate = value['weighted_hit_ratio']
            ratio = f'{rate:.1%}' if rate is not None else '读数不全'
            return f"热请求命中 {value['warm_hits']}/{value['warm_total']} · {ratio}"
        if key.startswith('usage.') and 'non_negative' in value:
            return '非负整数' if value['non_negative'] else '缺失' if value['type'] == 'missing' else '格式异常'
        if key == 'json':
            return 'JSON 对象' if value['is_object'] else '非对象' if value['parsed'] else '解析失败'
        if key == 'schema':
            return '符合约束' if value['valid'] else '不符合约束'
        if key == 'request_id':
            return '匹配' if value['matched'] else '未匹配'
        if value.get('kind') in ('tolerance_value', 'tolerance_delta', 'tolerance_slope',
                                 'input_token_repeat', 'clear_thinking_effect'):
            return ' · '.join(f'{k} {v}' for k, v in value.items() if type(v) in (float, int)) or '缺少读数'
    if isinstance(value, str):
        if key in ('response_form', 'reasoning_signal', 'max_tokens_cap', 'stop_match', 'format', 'stream_timing'):
            return value
        if value in ('assistant', 'tool_calls', 'stop', 'length', 'tool_use', 'end_turn', 'max_tokens',
                     'stop_sequence', 'completed', 'incomplete', 'string', 'missing', 'integer', 'boolean',
                     'number', 'object', 'array', 'null', '正常结束'):
            return value
    return '已记录，详见原任务'


def _fields(result):
    priority = ('max_tokens_cap', 'output_tokens', 'stop_match', 'prefix_cache_probe', 'error', 'reasoning_signal',
                'json', 'schema', 'handling', 'http', 'role', 'finish', 'response_form', 'format')
    def order(field):
        key = field['id'].partition('.')[2]
        level = {'A': 0, 'B': 1}.get(field['severity'], 2 if field['status'] == 'inconclusive' else 3)
        return level, priority.index(key) if key in priority else len(priority)
    fields = []
    for field in sorted(result['behaviors'], key=order):
        key = field['id'].partition('.')[2]
        if len(fields) >= 10 and field['status'] != 'different':
            break
        fields.append({k: _value(key, v) if k in ('reference', 'candidate') else v
                       for k, v in field.items() if k != 'mode'})
    return fields


def _judge(suppliers, reference):
    count, batches = 0, []
    for cells in suppliers:
        decisions = {}
        for cid, candidate in cells.items():
            if 'status' in candidate:
                decisions[cid] = candidate
            elif cid not in reference:
                decisions[cid] = dict(status='inconclusive', reason='所选原厂对照缺少该项的有效证据')
            else:
                result = compare(candidate, reference[cid])
                count += result['status'] in ('consistent', 'different')
                decisions[cid] = result
        batches.append(decisions)
    return count, batches


def _cases(definitions, wanted, decisions):
    for cid, definition in definitions.items():
        if cid not in wanted:
            continue
        protocol = definition['protocol']
        name = definition['name'].removeprefix('[' + PROTOCOLS[protocol] + '] ')
        decision = decisions.get(cid)
        if not decision:
            cell = dict(status='unmeasured', reason='该批次未选择此用例')
        elif 'behaviors' in decision:
            cell = dict(**_detail(decision), fields=_fields(decision))
        else:
            cell = decision
        yield dict(id=cid, name=name, protocol=protocol, **cell)


def matrix(store, items, index, manual, revisions):
    profile = items[0][1]['group']
    model = items[0][1]['model'].casefold()
    definitions = archives._catalog_by_id(profile)
    suppliers = [_supplier(item, definitions) for item, _ in items]
    wanted = set().union(*suppliers)
    references, seen = [], set()
    selected, best = None, None
    for ref, cases, fingerprint, snapshot in _references(store, index, profile, model, definitions, wanted):
        if fingerprint in seen or (snapshot and any(fingerprint <= previous for previous in seen)):
            continue
        seen.add(fingerprint)
        ref['coverage'], batches = _judge(suppliers, cases)
        references.append(ref)
        score = ref['coverage'], archives._parse_iso(ref['created'])
        if best is None or score > best:
            best, recommended = score, ref['id']
            if not manual:
                selected = batches
        if manual == ref['id'] and revisions.get(manual) == ref['revision']:
            selected = batches
    if manual and selected is None:
        raise HTTPException(409, '所选原厂对照已变化或不再适用，请重新选择')
    if not references:
        raise ValueError('没有覆盖所选用例的有效原厂对照，请先为同一标准模型和厂商套件采集原厂证据')
    references.sort(key=lambda r: (r['coverage'], archives._parse_iso(r['created'])), reverse=True)
    rows = [dict(public, data=dict(profile=profile, cases=list(_cases(definitions, wanted, decisions))))
            for (_, public), decisions in zip(items, selected)]
    return dict(rows=rows, references=references, recommended=recommended, reference=manual or recommended)
