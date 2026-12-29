"""Read-only model assessments. Task exports always use the task's own results."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from . import assessment_perf, baselines, compare_consistency, compare_eval, compare_origin, compare_perf, engine
from . import interface_archives as archives
from . import perf_measurements


MODES = ('consistency', 'eval', 'perf')


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _model(value):
    return perf_measurements.standard_model(_text(value))


def _task_dir(store, task):
    if not archives._ID_RE.fullmatch(task['id']):
        raise ValueError('任务标识无效')
    root = store.directory / 'tasks'
    path = root / task['id']
    if root.is_symlink() or path.is_symlink() or (path / 'artifacts').is_symlink():
        raise ValueError('任务目录无效')
    return path


def _address(task):
    spec = task['spec']
    if spec['mode'] == 'consistency':
        # Each step has its own recorded protocol, endpoint and possible fallback.
        return '', ''
    protocol = spec.get('protocol') or 'openai'
    try:
        recorded = _text(task.get('resolved_url'))
        if recorded:
            parts = urlsplit(recorded)
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))
            engine.base_url(url)  # Reject embedded credentials and malformed hosts.
            return url, 'recorded'
        base = engine.protocol_base_url(task['object'], protocol)
        return engine.endpoint(base, protocol), 'derived'
    except (ValueError, KeyError, TypeError, AttributeError):
        return '', ''


def _batch(task, *, origin='', standard='', side=None):
    spec = task['spec']
    opts = spec.get('options') or {}
    paired = opts.get('operation') in ('direct', 'offline_compare')
    obj = task.get('target_b' if paired else 'object') or {}
    config = (spec.get('target_b') or {}) if paired else spec
    side = side or {}
    requested = _text(config.get('model')) or _text(side.get('model'))
    provider = _text(config.get('provider_name') if paired else opts.get('provider-name'))
    provider = provider or _text(side.get('provider_name'))
    name = _text(side.get('object_name')) or _text(obj.get('name')) or '未知对象'
    if not provider or provider == 'unknown':
        provider = name
    channel = _text((config if paired else opts).get('channel')) or _text(side.get('channel'))
    oid = obj.get('id') or config.get('object_id') or side.get('object_id') or ''
    classification = task.get('archive_classification') or {}
    kind = side.get('source_kind') or classification.get('source_kind') or opts.get('sync-archive-source-kind')
    official = kind == 'official' if kind else compare_origin.is_official(obj, origin)
    frozen = classification.get('standard_model') or opts.get('sync-archive-standard-model')
    model = _model(config.get('standard_model') or side.get('standard_model') or frozen
                   or standard or opts.get('admission-model') or requested)
    url, source = _address(task)
    protocol = spec.get('protocol') or ','.join(spec.get('protocols') or [])
    return dict(id=task['id'], mode=spec['mode'], created=task['created'], status=task['status'],
                model=model, request_model=requested, provider=provider, channel=channel, object_id=oid,
                object_name=name, is_official=official, protocol=protocol, url=url, url_source=source)


def _interface(directory, task):
    """Use the immutable verdict of the original run, never the current archive."""
    spec = task['spec']
    options = spec['options']
    op = options.get('operation')
    if op not in ('direct', 'compare', 'offline_compare'):
        return None
    path = archives._task_results_dir(directory) / 'summary.json'
    if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
        return None
    summary = archives._read_json(path) or {}
    if summary.get('operation') != op or summary.get('status') != 'completed':
        return None
    sides = summary.get('targets') or {}
    a = (summary.get('reference') or task.get('reference_identity') or {}) if op == 'compare' else sides.get('a') or {}
    b = sides.get('b') or {}
    if a.get('mixed') or b.get('mixed'):
        return None
    batch = _batch(task, side=b)
    ref_model = (a.get('standard_model') or (spec.get('standard_model') if op == 'direct' else '')
                 or a.get('model') or (spec.get('model') if op == 'direct' else ''))
    if ref_model and _model(ref_model).casefold() != batch['model'].casefold():
        return None
    official = (a.get('source_kind') == 'official' or a.get('archive_tag') == 'official'
                or (op == 'direct' and (task.get('object') or {}).get('is_official') is True))
    name = a.get('archive_name') or a.get('object_name') or a.get('name') or a.get('provider_name') or ''
    cases = {}
    for case in summary.get('cases') or ():
        cid = case['id']
        if cid in cases or not archives._CASE_ID_RE.fullmatch(cid):
            return None
        row = compare_consistency._detail(case.get('comparison') or {})
        row.setdefault('differences', [])
        row.setdefault('severity', None)
        cases[cid] = dict(row, id=cid, name=_text(case.get('name')) or cid,
                          protocol=_text(case.get('protocol')))
    if not cases:
        return None
    for cid in spec.get('case_ids') or []:
        cases.setdefault(cid, dict(id=cid, name=cid, protocol='', status='not_run', severity=None,
                                   reason='报告中无此用例', differences=[]))
    return batch, dict(cases=list(cases.values()), reference_name=_text(name), reference_official=official,
                       reference_created=_text(a.get('captured_at') or a.get('created')),
                       profile=_text(options.get('profile')))


def _counts(store, task, data):
    # Rounded accuracies and aggregate judge scores cannot recover a pass count.
    counts = {}
    for entry in compare_eval._entries(store, task['id']):
        count = next((compare_eval._count(entry[k]) for k in ('passed_count', 'correct_count',
                      'num_correct', 'passed') if k in entry), None)
        counts[entry['dataset'].strip()] = count
    present = set()
    for row in data['scores']:
        ds = row['id']
        present.add(ds)
        passed, samples = counts.get(ds), row.get('samples')
        row['passed'] = (passed if passed is not None and samples and passed <= samples
                         and row['score'] is not None else None)
    for ds in task['spec'].get('datasets') or []:
        if ds not in present:
            row = compare_eval._score(ds, None)
            row.update(samples=None, passed=None, skipped=None, metric='', judge='', problem='未留存评测结果')
            data['scores'].append(row)


def _judge_score(row):
    """Report differences in the original scale, tolerances only in points."""
    if row['unit'] != '%':
        row.update(delta=round(row['score'] - row['reference'], 4), tolerance=None,
                   status='原始分', reason='')
        return
    delta = round(row['score'] - row['reference'], 2)
    tolerance = row['tolerance']
    status = '异常偏高' if delta > tolerance else '低于原厂' if delta < -tolerance else '持平原厂'
    row.update(delta=delta, status=status, reason='')


def _evaluate(record, source, tolerances, *, include_unmatched=True):
    rows = record.data['scores']
    reference = {r['id']: r for r in source.data['scores']} if source else {}
    if include_unmatched:
        present = {row['id'] for row in rows}
        for ds in reference:
            if ds not in present:
                rows.append(dict(compare_eval._score(ds, None), reference_only=True,
                                 samples=None, passed=None, skipped=None, problem='供应商未测此数据集'))
    for row in rows:
        ref = reference.get(row['id'])
        tolerance = tolerances.get(row['id'], 2)
        row.update(reference=None, reference_id='', reference_name='', reference_created='',
                   delta=None, tolerance=tolerance if row['unit'] == '%' and source else None, reason='')
        if ref:
            row.update(reference=ref['score'], reference_id=source.batch['id'],
                       reference_name=source.batch['provider'], reference_created=source.batch['created'])
        if row['score'] is None:
            row.update(status='未测得', reason=row.get('problem', '无有效分数'))
        elif record.batch['is_official']:
            row.update(status='原厂实测')
        elif not source:
            row.update(status='缺少基线', reason='未选原厂对照')
        elif not ref or ref['score'] is None:
            reason = '原厂' + ref['problem'] if ref and ref.get('problem') else '原厂未测此数据集'
            row.update(status='缺少基线', reason=reason)
        elif ref['unit'] != row['unit']:
            row.update(status='不可比', reason='分数单位不同')
        else:
            _judge_score(row)


@dataclass
class _Record:
    task: dict
    batch: dict
    data: dict


def _imports(store):
    # A given task may have been imported repeatedly, including under conflicting
    # classifications. Never infer an original from its display name or URL.
    origins = defaultdict(set)
    measurements = defaultdict(list)
    scores = defaultdict(list)
    for row in store.rows('SELECT * FROM baselines ORDER BY updated DESC'):
        kind, _, tid = row['source'].removesuffix(':raw').partition(':')
        if kind in ('official_test', 'vendor_test') and tid and compare_eval._number(row['score']) is not None:
            origins[tid].add((kind, ''))
            scores[tid].append(row)
    for row in perf_measurements.measurements(store):
        if (row['kind'] in ('official_test', 'vendor_test') and row['task_id']
                and row['bucket'] in engine.BUCKETS and row['parallel']):
            origins[row['task_id']].add((row['kind'], row['model']))
            measurements[row['task_id']].append(row)
    return {tid: compare_origin.imported_identity(values) for tid, values in origins.items()}, measurements, scores


def _read(store, task, imported, *, all_results=False):
    directory = _task_dir(store, task)
    mode, tid = task['spec']['mode'], task['id']
    if not all_results and task['status'] != 'succeeded' and not (
            mode == 'perf' and task['status'] in ('partial', 'early_stopped')):
        return None
    if mode == 'consistency':
        info = _interface(directory, task)
        if not info and all_results:
            # Record-only and incomplete tasks can be exported without being assessed.
            return _Record(task, _batch(task), {})
        return _Record(task, *info) if info else None
    origin, standard = imported.get(tid, ('', ''))
    batch = _batch(task, origin=origin, standard=standard)
    if mode == 'eval':
        data = compare_eval._task_scores(store, task)
        if not all_results and not any(r['score'] is not None for r in data['scores']):
            return None
    elif mode == 'perf':
        sources = assessment_perf.stages(directory, task)
        if not all_results and not any(row['eligible'] for row, _, _ in sources):
            return None
        data = {'sources': sources}
    else:
        return None
    return _Record(task, batch, data)


def _historical_objects(tasks):
    """Old offline reports have a frozen name and URL but no object ID."""
    seen = defaultdict(set)
    for task in tasks:
        for obj in (task.get('object'), task.get('target_b')):
            if isinstance(obj, dict) and all(_text(obj.get(k)) for k in ('name', 'url', 'id')):
                seen[obj['name'], obj['url']].add(obj['id'])
    return {k: next(iter(ids)) for k, ids in seen.items() if len(ids) == 1}


def _collect(store, tasks=None):
    imported, measured, scores = _imports(store)
    if tasks is None:
        tasks = store.all_tasks()
    # A supplier retest is never a new primary batch or an original reference,
    # even if someone subsequently imported it under an official label.
    for task in tasks:
        if task.get('retest_of'):
            measured.pop(task['id'], None)
            scores.pop(task['id'], None)
    tasks = [task for task in tasks if not task.get('retest_of')]
    historical = _historical_objects(tasks)
    records = {}
    targets = {}
    models = {}
    for task in tasks:
        try:
            record = _read(store, task, imported)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            # Bad legacy artifacts must not prevent viewing other targets. The
            # original task remains accessible from the unfiltered history list.
            continue
        if not record:
            continue
        b = record.batch
        records[b['id']] = record
        b['model'] = models.setdefault(b['model'].casefold(), b['model'])
        paired = (task['spec'].get('options') or {}).get('operation') in ('direct', 'offline_compare')
        url = _text((task.get('target_b' if paired else 'object') or {}).get('url'))
        if not b['object_id']:
            b['object_id'] = historical.get((b['object_name'], url), '')
        props = {k: b[k] for k in ('model', 'provider', 'object_id', 'object_name', 'channel', 'is_official')}
        # An object can be edited after a test. Never join two different
        # endpoints or unidentifiable offline sources on display names alone.
        target_id = baselines.digest([dict(props, model=b['model'].casefold()), url,
                                      '' if b['object_id'] else b['id']])
        if target_id not in targets:
            targets[target_id] = dict(props, id=target_id, batches={m: [] for m in MODES})
        targets[target_id]['batches'][b['mode']].append(b)
    return records, targets, measured, scores


def catalog(store):
    _, targets, _, _ = _collect(store)
    return dict(models=sorted({t['model'] for t in targets.values()}, key=str.casefold), targets=list(targets.values()))


def _expand(store, record, measured):
    if record.batch['mode'] == 'eval':
        _counts(store, record.task, record.data)
    elif record.batch['mode'] == 'perf':
        tid = record.batch['id']
        record.data = assessment_perf.load(_task_dir(store, record.task), record.data['sources'], measured.get(tid, []))
        record.data['config'] = compare_perf.config(record.task)
    if record.task.get('retest_of') and record.batch['mode'] in ('eval', 'perf'):
        field = 'scores' if record.batch['mode'] == 'eval' else 'stages'
        ids = set(record.task.get('retest_ids') or [])
        record.data[field] = [row for row in record.data[field] if _row_key(row) in ids]


def _public(record):
    if record.batch['mode'] == 'eval':
        for row in record.data['scores']:
            row.pop('judge_key', None)
            row.pop('scope', None)
    return {'task': record.batch, 'data': record.data}


def raw(store, task):
    """A task-level report cannot inherit a later assessment's source or rules."""
    record = _read(store, task, {}, all_results=True)
    if not record:
        raise ValueError('未找到可导出的报告')
    _expand(store, record, {})
    return _public(record)


def _originals(records, selected, measured, scores):
    """Only original tasks of this model. Imported designations apply to selected rows."""
    if selected.batch['is_official']:
        return
    for source in records.values():
        b = source.batch
        if not b['is_official'] or source is selected or any(
                b[k] != selected.batch[k] for k in ('mode', 'model')):
            continue
        if not (source.task.get('object') or {}).get('is_official'):
            tid = b['id']
            if b['mode'] == 'eval':
                included = {r['dataset'] for r in scores.get(tid, ())}
                source.data['scores'] = [s for s in source.data['scores'] if s['id'] in included]
                if not any(s['score'] is not None for s in source.data['scores']):
                    continue
            else:
                included = {(r['bucket'], r['parallel']) for r in measured.get(tid, ())
                            if r['model'].casefold() == b['model'].casefold()}
                source.data['sources'] = [entry for entry in source.data['sources']
                                          if (entry[0]['bucket'], entry[0]['parallel']) in included]
                if not any(row['eligible'] for row, _, _ in source.data['sources']):
                    continue
        yield source


def _suggested(record, candidate):
    """Filters for an initial suggestion never restrict an explicit choice."""
    if record.batch['protocol'] != candidate.batch['protocol']:
        return False
    if record.batch['mode'] == 'eval':
        wanted = {row['id'] for row in record.data['scores'] if row['score'] is not None}
        return any(row['id'] in wanted and row['score'] is not None and not row.get('skipped')
                   for row in candidate.data['scores'])
    scenes = {_row_key(row) for row in record.data['stages'] if row['eligible']}
    stages = [row for row, _, _ in candidate.data['sources']]
    return (all(row['eligible'] and row['success_count'] == row['total'] for row in stages)
            and any(_row_key(row) in scenes for row in stages))


def _differences(record, source):
    """Only expose whitelisted public settings and measurements, never raw spec options."""
    if not source:
        return []
    differences = []

    def add(label, left, right):
        def show(value):
            return str(value) if value not in (None, '') else '未留存'
        a, b = show(left), show(right)
        if a != b:
            differences.append(dict(name=label, supplier=a, reference=b))

    left, right = record.data.get('config', {}), source.data.get('config', {})
    for name in dict.fromkeys([*left, *right]):
        add(name, left.get(name), right.get(name))
    if record.batch['mode'] == 'eval':
        other = {r['id']: r for r in source.data['scores']}
        for row in record.data['scores']:
            ref = other.get(row['id'])
            if not ref or row.get('reference_only'):
                continue
            for key, name in (('samples', '有效样本量'), ('skipped', '跳题数'),
                              ('metric', '评分指标'), ('subsets', '评测子集')):
                add(row['name'] + ' · ' + name, row.get(key), ref.get(key))
        for key, name in (('rules', '评测规则版本'), ('evalscope', 'EvalScope')):
            if name not in left:
                add(name, record.data.get(key), source.data.get(key))
    else:
        def label(stage):
            return f"{stage['bucket'].upper()} · 并发 {stage['parallel']}"
        for stage in record.data['stages']:
            ref = stage.get('reference_stage')
            if ref and not stage.get('reference_only'):
                add('压测场景', label(stage), label(ref))
                prefix = label(stage) + ' · ' if len(record.data['stages']) > 1 else ''
                add(prefix + '计划请求数', stage['planned'], ref['planned'])
    return differences


def _assess(store, selected, records, measured, scores, tolerances, reference_id='', *, include_unmatched=True):
    mode = selected.batch['mode']
    originals = list(_originals(records, selected, measured, scores))
    if reference_id == 'none':
        source = None
    elif reference_id:
        source = next((r for r in originals if r.batch['id'] == reference_id), None)
        if source is None:
            raise ValueError('原厂批次不可用或不属于所选模型和测试类型，请重新选择')
    else:
        source = next((r for r in originals if _suggested(selected, r)), None)
    if source:
        _expand(store, source, measured)
        if mode == 'eval' and not (source.task.get('object') or {}).get('is_official'):
            # _counts adds placeholders for missing results in the original task.
            # The imported designation must still apply only to included datasets.
            included = {r['dataset'] for r in scores[source.batch['id']]}
            source.data['scores'] = [r for r in source.data['scores'] if r['id'] in included]
    if mode == 'eval':
        _evaluate(selected, source, tolerances, include_unmatched=include_unmatched)
    else:
        assessment_perf.assess(selected, source, include_unmatched=include_unmatched)
    return dict(references=[r.batch for r in originals], reference_id=source.batch['id'] if source else 'none',
                reference_task=source.batch if source else None, differences=_differences(selected, source),
                reference_data=_public(source)['data'] if source else None)


def _score_scope(row):
    # Keep old snapshots readable. Runs with frozen generation settings can
    # additionally verify the effective parameters for this particular dataset.
    fields = ['samples', 'metric', 'scope', 'unit', 'judge_key', 'limit', 'repeats']
    if row.get('temperature') is not None:
        fields.extend(('batch', 'temperature', 'max_tokens', 'thinking'))
    values = [row.get(k) for k in fields]
    if row.get('advanced'):
        values.append(row['advanced'])
    elif row.get('thinking') == '不传' and 'thinking' in fields:
        # Pre-override multimodal snapshots used the label 关闭 for an omitted field.
        values[fields.index('thinking')] = '关闭'
    return baselines.digest(values)


def retest_source(store, task, tolerances, reference_id=''):
    """Capture original measurements and their matched references before starting a retest."""
    if task.get('retest_of'):
        raise ValueError('请从原始任务发起复测')
    records, _, measured, scores = _collect(store)
    selected = records.get(task['id'])
    if not selected:
        # Partial runs with no valid scores need a plan too, without promoting
        # them into the model picker as independent usable batches.
        selected = _read(store, task, _imports(store)[0], all_results=True)
        if not selected:
            raise ValueError('原任务没有可用的复测结果')
    _expand(store, selected, measured)
    options = _assess(store, selected, records, measured, scores, tolerances,
                      reference_id, include_unmatched=False)
    if selected.batch['mode'] == 'eval':
        selected.data['scope_hashes'] = {r['id']: _score_scope(r) for r in selected.data['scores']}
    elif selected.batch['mode'] == 'perf':
        selected.data['scope_hash'] = baselines.digest(assessment_perf._signature(task))
    return {**_public(selected), 'reference_task': options['reference_task']}


def _row_key(row):
    return row['id'] if 'id' in row else f"{row['bucket']}:{row['parallel']}"


def _retest_data(store, task, parent):
    """Use the same batch checks for task comparison and model aggregation."""
    child = _read(store, task, {}, all_results=True)
    _expand(store, child, {})
    field = 'scores' if parent['mode'] == 'eval' else 'stages'
    identity = ('protocol', 'object_id', 'request_model', 'provider', 'channel', 'url')
    supplier = (not child.batch['is_official'] and child.batch['model'].casefold() == parent['model'].casefold()
                and all(child.batch[k] == parent[k] for k in identity))
    complete = task['status'] in ('succeeded', 'partial', 'early_stopped')
    if field == 'scores' and task['status'] == 'failed':
        # EvalScope exits nonzero when *any* selected dataset failed. Keep
        # other complete datasets, but reject a failed job with stale artifacts.
        complete = any(row['score'] is None for row in child.data[field])
    if not complete or not supplier:
        child.data[field] = []
    return child


def retest_result(store, child, source):
    """Compare only the requested child rows with the frozen task assessment."""
    if (not child.get('retest_of') or child['retest_of'] != source['task']['id']
            or child['spec']['mode'] != source['task']['mode']):
        raise ValueError('复测任务和原任务快照不匹配')
    mode = child['spec']['mode']
    if mode == 'consistency':
        return raw(store, child)
    current = _retest_data(store, child, source['task'])
    section = 'scores' if mode == 'eval' else 'stages'
    rows = current.data[section]
    frozen = source['data']
    if mode == 'perf':
        same_scope = frozen.get('scope_hash') == baselines.digest(assessment_perf._signature(child))
        assessment_perf.apply_retest_references(rows, frozen['stages'], same_scope=same_scope)
    else:
        original = {r['id']: r for r in frozen['scores']}
        for row in rows:
            old = original.get(row['id'], {})
            for key in ('reference', 'reference_id', 'reference_name', 'reference_created', 'tolerance'):
                row[key] = old.get(key)
            row.update(delta=None, reason='')
            if row['score'] is None:
                row.update(status='未测得', reason=row.get('problem', '无有效分数'))
            elif row.get('skipped') != 0:
                row.update(status='不可比', reason='存在跳题' if row.get('skipped') else '跳题记录未知')
            elif old.get('delta') is None:
                row.update(status='不可比' if old.get('status') == '不可比' else '缺少基线',
                           reason=old.get('reason') or '原任务未留存可用对照')
            elif (frozen.get('scope_hashes', {}).get(row['id']) != _score_scope(row)
                  or any(current.data[k] != frozen[k] for k in ('rules', 'evalscope'))):
                row.update(status='不可比', reason='复测口径与原任务不一致')
            else:
                _judge_score(row)
    return _public(current)


def _retest_rows(store, task, parent, field):
    """Explain rejected results using known states, without exposing logs or secrets."""
    if task['spec']['mode'] != parent.batch['mode']:
        return {}, {}, '测试类型不一致'
    child = _retest_data(store, task, parent.batch)
    default = {'failed': '复测执行失败', 'interrupted': '复测中断', 'cancelled': '复测取消'}.get(
        task['status'], '未留存可核对的复测结果')
    if field == 'scores':
        if any(child.data[k] != parent.data[k] for k in ('rules', 'evalscope')):
            return {}, {}, '评测规则或框架版本变化'
    elif assessment_perf._signature(task) != assessment_perf._signature(parent.task):
        return {}, {}, '压测配置或框架版本变化'
    valid, reasons = {}, {}
    for row in child.data[field]:
        key = _row_key(row)
        if field == 'scores':
            if key not in task['spec']['datasets'] or row['score'] is None:
                reasons[key] = row.get('problem') or default
            elif not row.get('samples'):
                reasons[key] = '缺少有效样本量'
            elif row.get('skipped') != 0:
                reasons[key] = '存在跳题' if row.get('skipped') else '跳题记录未知'
            else:
                valid[key] = row
        elif not row['eligible']:
            reasons[key] = '没有成功请求' if row['success_count'] == 0 else '阶段未完整结束'
        elif not assessment_perf.same_execution(parent.task, task, row['bucket']):
            reasons[key] = '压测参数与原任务不同'
        else:
            valid[key] = row
    return valid, reasons, default


def _merge_retests(store, parent, tasks, *, apply=True):
    """Newest valid measurement per item. Never change the stored parent or splice metrics."""
    field = 'scores' if parent.batch['mode'] == 'eval' else 'stages'
    rows = {_row_key(r): r for r in parent.data[field]}
    available = set()
    # Store.all_tasks orders by newest creation first. A later failed attempt
    # leaves its marker even if we fall back to an earlier valid measurement.
    for task in tasks:
        if task.get('retest_of') != parent.task['id'] or task['status'] in ('queued', 'running'):
            continue
        wanted = [key for key in task.get('retest_ids', []) if key in rows and key not in available]
        if not wanted:
            continue
        try:
            candidates, reasons, default = _retest_rows(store, task, parent, field)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            candidates, reasons, default = {}, {}, '无法核对复测证据'
        for key in wanted:
            original, fresh = rows[key], candidates.get(key)
            if fresh and field == 'scores' and original['score'] is not None and not original.get('skipped'):
                if _score_scope(original) != _score_scope(fresh):
                    reasons[key] = '评测参数或样本范围与原任务不同'
                    fresh = None
            if fresh and field == 'stages':
                expected = original['planned'] or (original['total'] if original['eligible'] else None)
                if expected is not None and fresh['total'] != expected:
                    reasons[key] = '实发请求数与原计划不同'
                    fresh = None
            if fresh:
                available.add(key)
                if apply:
                    original.update(fresh, source_task_id=task['id'], source_created=task['created'])
                    original.pop('problem', None)
            elif apply and 'failed_retest_id' not in original:
                original.update(failed_retest_id=task['id'], failed_retest_created=task['created'],
                                failed_retest_reason=reasons.get(key, default))
    return len(available)


def report(store, target_id, picks, tolerances, *, references=None, use_retests=None):
    """Resolve selections server-side. Reject a stale ID instead of substituting latest."""
    tasks = store.all_tasks()
    records, targets, measured, scores = _collect(store, tasks)
    target = targets.get(target_id)
    if not target or set(picks) - set(MODES):
        raise ValueError('测试对象或批次不存在，请刷新测试历史')
    sections = {}
    for mode, batches in target['batches'].items():
        if mode in picks and not any(row['id'] == picks[mode] for row in batches):
            raise ValueError('批次不属于所选模型、供应商或渠道，请重新选择')
        reference_id = (references or {}).get(mode, '')
        if not batches:
            if reference_id and reference_id != 'none':
                raise ValueError('所选测试类型下无对应的供应商任务')
            continue
        selected = records[picks.get(mode, batches[0]['id'])]
        _expand(store, selected, measured)
        options = {}
        if mode in ('eval', 'perf'):
            adopt = (use_retests or {}).get(mode, True)
            count = 0
            if not selected.batch['is_official']:
                count = _merge_retests(store, selected, tasks, apply=adopt)
            options = _assess(store, selected, records, measured, scores, tolerances, reference_id)
            options.update(retest_count=count, use_retests=adopt)
        sections[mode] = {**_public(selected), **options}
    return dict(target=target, sections=sections)
