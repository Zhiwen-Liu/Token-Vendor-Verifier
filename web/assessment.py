"""Read-only model assessments. Task exports always use the task's own results."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from . import assessment_perf, baselines, compare_consistency, compare_eval, engine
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
    official = (kind == 'official' if kind else
                obj.get('is_official') is True or origin == 'official_test')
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


def _mismatch(score, data, ref, other):
    if score['unit'] != '%' or ref['unit'] != '%':
        return '非百分制指标'
    if score.get('skipped') or ref.get('skipped'):
        return '存在跳题'
    for field, label in (('samples', '有效样本量'), ('repeats', '重复次数'), ('skipped', '跳题记录'),
                         ('limit', '题量限制'), ('scope', '评测子集'), ('metric', '评分指标'),
                         ('judge_key', '裁判模型')):
        if field in ('samples', 'repeats', 'skipped') and (score.get(field) is None or ref.get(field) is None):
            return f'{label}未知'
        if score.get(field) != ref.get(field):
            return f'{label}不同'
    if (data['rules'], data['evalscope']) != (other['rules'], other['evalscope']):
        return '评测版本不同'
    return ''


def _judge_score(row):
    delta = round(row['score'] - row['reference'], 2)
    tolerance = row['tolerance']
    status = '异常偏高' if delta > tolerance else '低于原厂' if delta < -tolerance else '持平原厂'
    row.update(delta=delta, status=status, reason='')


def _evaluate(record, originals, tolerances, archived):
    # A newer incompatible run must not obscure an older comparable run.
    candidates = defaultdict(list)
    for source in originals:
        for row in source.data['scores']:
            if row['score'] is not None:
                candidates[row['id']].append((source, row))
    for row in record.data['scores']:
        tolerance = tolerances.get(row['id'], 2)
        row.update(reference=None, reference_id='', reference_name='', reference_created='',
                   delta=None, tolerance=tolerance if row['unit'] == '%' else None, reason='')
        if row['score'] is None:
            row.update(status='未测得', reason=row.get('problem', '无有效分数'))
        elif record.batch['is_official']:
            row.update(status='原厂实测')
        elif row['unit'] != '%':
            row.update(status='不可比', reason='非百分制指标不适用百分点容差')
        elif not candidates[row['id']] and row['id'] in archived:
            source, score = archived[row['id']]
            row.update(status='不可比', reference=score, reference_id=source['_data']['source'],
                       reference_name=source['provider'] + '（仅存档）',
                       reason='原厂实测仅保留分数，无法核对评测口径')
        elif not candidates[row['id']]:
            row.update(status='缺少基线', reason='没有同数据集的原厂实测')
        else:
            for source, ref in candidates[row['id']]:
                problem = _mismatch(row, record.data, ref, source.data)
                if problem and row['reference'] is not None:
                    continue
                row.update(reference=ref['score'], reference_id=source.batch['id'],
                           reference_name=source.batch['provider'], reference_created=source.batch['created'])
                if problem:
                    row.update(status='不可比', reason=problem)
                    continue
                _judge_score(row)
                break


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
        kind, _, tid = row['source'].partition(':')
        if kind in ('official_test', 'vendor_test') and tid:
            origins[tid].add((kind, ''))
            scores[tid].append(row)
    for row in perf_measurements.measurements(store):
        if row['kind'] in ('official_test', 'vendor_test') and row['task_id']:
            origins[row['task_id']].add((row['kind'], row['model']))
            measurements[row['task_id']].append(row)
    return {tid: next(iter(values)) for tid, values in origins.items() if len(values) == 1}, measurements, scores


def _saved_scores(scores, records, model):
    """An orphaned baseline is informative but cannot establish comparability."""
    result = {}
    for tid, rows in scores.items():
        if tid in records or any(r['source'] != 'official_test:' + tid for r in rows):
            continue
        if any(r['model'].partition(' · ')[0].strip().casefold() != model.casefold() for r in rows):
            continue
        saved = compare_eval._stored(tid, rows)
        for row in saved['_data']['scores']:
            if row['score'] is not None:
                result.setdefault(row['id'], (saved, row['score']))
    return result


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
    """An explicitly marked object covers its run. An import covers only selected rows."""
    for source in records.values():
        b = source.batch
        if not b['is_official'] or source is selected or any(
                b[k] != selected.batch[k] for k in ('mode', 'model', 'protocol')):
            continue
        if not (source.task.get('object') or {}).get('is_official'):
            tid = b['id']
            if b['mode'] == 'eval':
                included = {r['dataset'] for r in scores.get(tid, ())}
                source.data['scores'] = [s for s in source.data['scores'] if s['id'] in included]
            elif b['mode'] == 'perf':
                included = {(r['bucket'], r['parallel']) for r in measured.get(tid, ())
                            if r['model'].casefold() == b['model'].casefold()}
                source.data['sources'] = [entry for entry in source.data['sources']
                                          if (entry[0]['bucket'], entry[0]['parallel']) in included]
        yield source


def _assess(store, selected, records, measured, scores, tolerances):
    mode = selected.batch['mode']
    if mode == 'eval':
        originals = _originals(records, selected, measured, scores)
        _evaluate(selected, originals, tolerances, _saved_scores(scores, records, selected.batch['model']))
    elif mode == 'perf':
        originals = list(_originals(records, selected, measured, scores))
        for original in originals:
            _expand(store, original, measured)
        archived = {(r['bucket'], r['parallel']) for tid, rows in measured.items() if tid not in records
                    for r in rows if r['kind'] == 'official_test' and r['ready']
                    and r['model'].casefold() == selected.batch['model'].casefold()}
        assessment_perf.assess(selected, originals, archived)


def _score_scope(row):
    # Keep the judge endpoint and per-subset counts out of the public snapshot.
    return baselines.digest([row.get(k) for k in (
        'samples', 'metric', 'scope', 'unit', 'judge_key', 'limit', 'repeats')])


def retest_source(store, task, tolerances):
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
    _assess(store, selected, records, measured, scores, tolerances)
    if selected.batch['mode'] == 'eval':
        selected.data['scope_hashes'] = {r['id']: _score_scope(r) for r in selected.data['scores']}
    elif selected.batch['mode'] == 'perf':
        selected.data['scope_hash'] = baselines.digest(assessment_perf._signature(task))
    return _public(selected)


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
    """Only use reported rows from the locked supplier and test configuration."""
    if task['spec']['mode'] != parent.batch['mode']:
        return {}
    child = _retest_data(store, task, parent.batch)
    rows = {_row_key(row): row for row in child.data[field]}
    if field == 'scores':
        if any(child.data[k] != parent.data[k] for k in ('rules', 'evalscope')):
            return {}
        return {ds: row for ds, row in rows.items()
                if ds in task['spec']['datasets'] and row['score'] is not None
                and row.get('samples') and row.get('skipped') == 0}
    if assessment_perf._signature(task) != assessment_perf._signature(parent.task):
        return {}
    return {key: row for key, row in rows.items() if row['eligible']}


def _merge_retests(store, parent, tasks):
    """Newest valid measurement per item. Never change the stored parent or splice metrics."""
    field = 'scores' if parent.batch['mode'] == 'eval' else 'stages'
    rows = {_row_key(r): r for r in parent.data[field]}
    # Store.all_tasks orders by newest creation first. A later failed attempt
    # leaves its marker even if we fall back to an earlier valid measurement.
    for task in tasks:
        if task.get('retest_of') != parent.task['id'] or task['status'] in ('queued', 'running'):
            continue
        wanted = [key for key in task.get('retest_ids', []) if key in rows and 'source_task_id' not in rows[key]]
        if not wanted:
            continue
        try:
            candidates = _retest_rows(store, task, parent, field)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            candidates = {}
        for key in wanted:
            original, fresh = rows[key], candidates.get(key)
            if fresh and field == 'scores' and original['score'] is not None and not original.get('skipped'):
                if _score_scope(original) != _score_scope(fresh):
                    fresh = None
            if fresh and field == 'stages':
                expected = original['planned'] or (original['total'] if original['eligible'] else None)
                if expected is not None and fresh['total'] != expected:
                    fresh = None
            if fresh:
                original.update(fresh, source_task_id=task['id'], source_created=task['created'])
                original.pop('problem', None)
            elif 'failed_retest_id' not in original:
                original.update(failed_retest_id=task['id'], failed_retest_created=task['created'])


def report(store, target_id, picks, tolerances):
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
        if not batches:
            continue
        selected = records[picks.get(mode, batches[0]['id'])]
        _expand(store, selected, measured)
        if mode in ('eval', 'perf') and not selected.batch['is_official']:
            _merge_retests(store, selected, tasks)
        _assess(store, selected, records, measured, scores, tolerances)
        sections[mode] = _public(selected)
    return dict(target=target, sections=sections)
