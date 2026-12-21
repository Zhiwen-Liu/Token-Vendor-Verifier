"""Project a complete published performance run and evaluate matching stages."""
from collections import defaultdict
from pathlib import Path

from . import compare_perf, engine, perf_recovery


# Keep the estimators from the historical comparison view. Convert TTFT to
# milliseconds once, before calculating differences or displaying boundaries.
_DISTRIBUTIONS = (
    ('ttft', 'TTFT', 'ms', True),
    ('tpot', 'TPOT', 'ms', True),
    ('tps', '单流 TPS', 'tok/s', False),
    ('itl', 'ITL', 'ms', True),
    ('latency', '端到端延迟', 's', True),
)
_TOTALS = (
    ('output', '输出吞吐', 'tok/s', False),
    ('input', '输入吞吐', 'tok/s', False),
    ('total', '总吞吐', 'tok/s', False),
    ('requests', '请求吞吐', 'req/s', False),
    ('success', '成功率', '%', False),
)


def _count(value):
    if compare_perf._number(value) == 0:
        return 0
    return compare_perf._count(value)


def _stage_key(path, root, doc, options):
    parts = path.relative_to(root).parts
    bucket = next((m[1].lower() for s in parts if (m := compare_perf._BUCKET.match(s))),
                  options.get('bucket'))
    match = compare_perf._PARALLEL.fullmatch(path.parent.name)
    parallel = compare_perf._count(doc.get('Concurrency', match[1] if match else None))
    if bucket in engine.BUCKETS and parallel and (not match or parallel == _count(match[1])):
        return bucket, parallel


def stages(directory: Path, task: dict):
    """Include failed and zero-success stages in exports, never in boundaries.

    Entries contain the public stage header, plus private source data used only
    when a batch is opened. The picker need not read every percentile file.
    """
    root = directory / 'artifacts'
    if directory.is_symlink() or root.is_symlink():
        return []
    events = {(event['bucket'], compare_perf._count(event['parallel'])): event
              for event in task.get('perf_stages') or [] if isinstance(event, dict)
              and event.get('bucket') in engine.BUCKETS and compare_perf._count(event.get('parallel'))}
    results = {}
    for path in root.rglob('benchmark_summary.json'):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            continue
        doc = compare_perf._read(path, dict)
        key = _stage_key(path, root, doc, task['spec'].get('options') or {})
        if not doc or not key:
            continue
        if key in results:
            raise ValueError(f'{key[0]} 并发 {key[1]} 有多份结果，无法区分')
        results[key] = (path.parent, doc)
    entries = []
    for bucket, parallel in sorted(results.keys() | events.keys(),
                                   key=lambda k: (engine.BUCKETS.index(k[0]), k[1])):
        folder, doc = results.get((bucket, parallel), (None, {}))
        event = events.get((bucket, parallel), {})
        state = event.get('state') or ('completed' if not events and task['status'] == 'succeeded' else 'unknown')
        total = _count(doc.get('Total Requests', event.get('actual')))
        success = _count(doc.get('Success Requests', event.get('success')))
        path_count = None
        if folder and compare_perf._PARALLEL.fullmatch(folder.name):
            path_count = _count(folder.name.rsplit('_', 1)[-1])
        planned = _count(event.get('planned', path_count))
        if success is not None and total is not None and success > total:
            success = None
        if state == 'completed' and (
                not doc or not total or (planned is not None and planned != total)
                or (path_count is not None and path_count != total)
                or ('actual' in event and _count(event['actual']) != total)
                or ('success' in event and _count(event['success']) != success)):
            state = 'incomplete'
        valid = bool(state == 'completed' and success and total)
        row = dict(bucket=bucket, parallel=parallel, state=state, planned=planned,
                   total=total, success_count=success, eligible=valid)
        entries.append((row, folder, doc))
    return entries


def _metrics(data):
    result = []
    for key, name, unit, lower in _DISTRIBUTIONS + _TOTALS:
        values = data[key] if isinstance(data[key], dict) else {'阶段值': data[key]}
        for rank, v in values.items():
            value = compare_perf._number(v, 1000 if key == 'ttft' else 1)
            result.append(dict(id=key, name=name, unit=unit, lower=lower, rank=rank,
                               value=round(value, 9) if value is not None else None))
    return result


def _stage_data(task_dir, entry, measured):
    row, folder, doc = entry
    total, success = row['total'], row['success_count']
    verified = {}
    if folder and not (folder / 'benchmark_stream_stats.json').exists():
        # Legacy metrics require the same revalidation as cross-task comparisons.
        for saved in measured:
            if (saved['bucket'], saved['parallel']) != (row['bucket'], row['parallel']) or not saved['ready']:
                continue
            try:
                verified = perf_recovery.recover(task_dir, saved['scenario'], saved['metrics'])
                break
            except ValueError:
                continue
    # A failed run can still have a percentile file full of placeholder zeros.
    data = compare_perf._stage(folder if success else None, doc, verified if success else {}, include_p5=True)
    if total and success is not None:
        data['success'] = success * 100 / total
    return dict(row, metrics=_metrics(data))


def load(directory, entries, measured=()):
    return {'stages': [_stage_data(directory, entry, measured) for entry in entries]}


def _signature(task):
    spec = task['spec']
    options = spec.get('options') or {}
    version = task.get('provenance') or {}
    return (spec.get('protocol', 'openai'), options.get('tokenizer'),
            options.get('warmup'), options.get('warmup-max-tokens'),
            version.get('dataset_tree'), version.get('evalscope'), version.get('rules'))


def _compare(metric, boundary, reference_ids):
    delta = round(metric['value'] - boundary, 9)
    ok = delta <= 0 if metric['lower'] else delta >= 0
    metric.update(count=len(reference_ids), reference_ids=list(reference_ids), reference=boundary,
                  delta=delta, status='正常范围' if ok else '建议复测', reason='')


def assess(record, originals, archived):
    """Each metric uses all observed same-condition original runs exactly once.

    The slowest original latency (lowest throughput) defines the boundary.
    A stage aggregate has no percentile and is never duplicated across ranks.
    """
    conditions = _signature(record.task)
    pool = defaultdict(dict)
    for ref in originals:
        if _signature(ref.task) != conditions:
            continue
        for row in ref.data['stages']:
            if not row['eligible']:
                continue
            stage = row['bucket'], row['parallel'], row['total']
            for metric in row['metrics']:
                if metric['value'] is not None:
                    pool[stage, metric['id'], metric['rank']][ref.batch['id']] = metric['value']
    for row in record.data['stages']:
        stage = row['bucket'], row['parallel'], row['total']
        for metric in row['metrics']:
            value = metric['value']
            observed = pool.get((stage, metric['id'], metric['rank']), {})
            metric.update(count=0, reference_ids=[], reference=None, delta=None, reason='')
            if not row['eligible']:
                metric.update(status='不可比', reason='阶段未完整结束或没有成功请求')
            elif value is None:
                metric.update(status='未测得', reason='未留存该指标')
            elif record.batch['is_official']:
                metric.update(status='原厂实测')
            elif not observed and stage[:2] in archived:
                metric.update(status='不可比', reason='原厂实测存档缺少可核对的请求数和测试配置')
            elif not observed:
                metric.update(status='缺少基线', reason='缺少同条件下该指标的原厂实测值')
            else:
                boundary = (max if metric['lower'] else min)(observed.values())
                _compare(metric, boundary, observed)


def apply_retest_references(stages, frozen, *, same_scope):
    """Reuse the frozen boundary of *each* metric/statistic, never today's pool."""
    prior = {(s['bucket'], s['parallel']): s for s in frozen}
    for stage in stages:
        old = prior.get((stage['bucket'], stage['parallel']), {})
        metrics = {(m['id'], m['rank']): m for m in old.get('metrics', [])}
        for metric in stage['metrics']:
            ref = metrics.get((metric['id'], metric['rank']), {})
            metric.update(count=0, reference_ids=[], reference=None, delta=None, reason='')
            if not stage['eligible']:
                metric.update(status='不可比', reason='阶段未完整结束或没有成功请求')
            elif metric['value'] is None:
                metric.update(status='未测得', reason='未留存该指标')
            elif not same_scope:
                metric.update(status='不可比', reason='复测口径与原任务不一致')
            elif old.get('eligible') and old['total'] != stage['total']:
                metric.update(status='不可比', reason='复测请求数与原任务不一致')
            elif ref.get('reference') is None:
                metric.update(status='不可比' if ref.get('status') == '不可比' else '缺少基线',
                              reason=ref.get('reason') or '原任务未留存可用对照')
            else:
                _compare(metric, ref['reference'], ref['reference_ids'])
