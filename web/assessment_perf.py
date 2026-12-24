"""Project a complete published performance run and evaluate matching stages."""
from math import isfinite
from pathlib import Path

from . import compare_perf, engine, perf_recovery


# Keep the estimators from the historical comparison view. Convert TTFT to
# milliseconds once, before displaying values or calculating differences.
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


def stages(directory: Path, task: dict):
    """Preserve incomplete and zero-success stages without assuming usable metrics.

    Entries contain the public stage header, plus private source data used only
    when a batch is opened. The picker need not read every percentile file.
    """
    events = compare_perf.stage_map(task.get('perf_stages'))
    plan = compare_perf.saved_plan(task)
    results = {}
    for key, folder, doc in compare_perf.stage_summaries(directory, task):
        if key in results:
            raise ValueError(f'{key[0]} 并发 {key[1]} 有多份结果，无法区分')
        results[key] = (folder, doc)
    keys = results.keys() | events.keys()
    # The driver emits the plan one bucket at a time. Later buckets can be
    # absent after interruption. A single-stage run with an observed scene
    # already has its only scene, even if old saved settings disagree.
    if not keys or len(plan) > 1:
        keys.update(plan)
    if task.get('retest_of'):
        ids = set(task.get('retest_ids') or [])
        keys = {key for key in keys if f'{key[0]}:{key[1]}' in ids}
    entries = []
    for key in sorted(keys, key=lambda k: (engine.BUCKETS.index(k[0]), k[1])):
        bucket, parallel = key
        folder, doc = results.get(key, (None, {}))
        event = events.get(key, {})
        state = event.get('state') or ('not_run' if not doc else
                                      'completed' if not events and task['status'] == 'succeeded' else 'unknown')
        counts, conflict = compare_perf.stage_counts(task, key, folder, doc, event, plan.get(key, {}))
        planned, total, success = counts['planned'], counts['sent'], counts['success_count']
        if state == 'completed' and (conflict or not doc or not total or success is None
                                     or (planned is not None and planned != total)):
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
    data = compare_perf._stage(folder, doc if success else {}, verified, include_p5=True)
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


def same_execution(parent, child, bucket):
    """The child can cover a subset of buckets, each with its own actual warmup."""
    original = parent.get('execution') or {}
    if not original:
        return True  # Legacy runs only have the original _signature.
    current = child.get('execution') or {}
    return (original.get('buckets', {}).get(bucket) == current.get('buckets', {}).get(bucket)
            and all(original.get(k) == current.get(k) for k in ('temperature', 'warmup_max_tokens')))


def _compare(metric, value, reference_ids):
    """Relative change in percent, except for percentage-point success gaps."""
    metric.update(count=len(reference_ids), reference_ids=list(reference_ids), reference=value)
    if metric['id'] != 'success' and not value:
        metric.update(status='实测', reason='原厂值为零，无法计算相对差值')
        return
    change = metric['value'] - value
    if metric['id'] != 'success':
        change = change / value * 100
    metric.update(delta=round(change, 2) if isfinite(change) else None, status='实测',
                  reason='' if isfinite(change) else '相对差值超出范围')


def _reset(metric):
    metric.update(count=0, reference_ids=[], reference=None, delta=None, reason='',
                  delta_unit='个百分点' if metric['id'] == 'success' else '%')


def _key(stage):
    return stage['bucket'], stage['parallel']


def _evaluate_stage(stage, source, ref, official):
    """Keep missing ranks visible on both sides, including an optional P5."""
    stage['reference_stage'] = ref
    metrics = {(m['id'], m['rank']): m for m in stage['metrics']}
    observed = {(m['id'], m['rank']): m for m in ref['metrics']} if ref else {}
    for key, value in observed.items():
        if key not in metrics:
            stage['metrics'].append(dict(value, value=None))
    for metric in stage['metrics']:
        _reset(metric)
        other = observed.get((metric['id'], metric['rank']))
        ref_value = other.get('value') if other else None
        if ref_value is not None:
            metric.update(reference=ref_value, reference_ids=[source.batch['id']], count=1)
        if stage.get('reference_only'):
            metric.update(status='未测得', reason='供应商未测此场景')
        elif metric['value'] is None:
            metric.update(status='未测得', reason='未留存该指标')
        elif official:
            metric.update(status='原厂实测')
        elif not stage['eligible']:
            metric.update(status='不可比', reason='阶段未完整结束或没有成功请求')
        elif ref is None:
            metric.update(status='缺少基线', reason='原厂未测此场景' if source else '未选原厂对照')
        elif not ref['eligible']:
            metric.update(status='不可比', reason='原厂阶段未完整结束或没有成功请求')
        elif ref_value is None:
            metric.update(status='缺少基线', reason='原厂未留存该指标')
        elif other['unit'] != metric['unit']:
            metric.update(status='不可比', reason='指标单位不同')
        else:
            _compare(metric, ref_value, metric['reference_ids'])


def assess(record, source, *, include_unmatched=True):
    """Use only the selected run, with no fallback for missing scenes or metrics."""
    stages = record.data['stages']
    others = {_key(row): row for row in source.data['stages']} if source else {}
    # With one scene on each side the pairing is unambiguous even if the
    # conditions differ. Multiple scenes are aligned only by bucket + concurrency.
    pair = len(stages) == len(others) == 1
    for row in stages:
        key = next(iter(others)) if pair else _key(row)
        _evaluate_stage(row, source, others.pop(key, None), record.batch['is_official'])
    if include_unmatched:
        for ref in others.values():
            missing = dict(bucket=ref['bucket'], parallel=ref['parallel'], reference_only=True,
                           state='not_run', planned=None, total=None, success_count=None,
                           eligible=False, metrics=[])
            _evaluate_stage(missing, source, ref, False)
            stages.append(missing)


def apply_retest_references(stages, frozen, *, same_scope):
    """Reuse the original evidence saved at retest time, including legacy snapshots."""
    prior = {(s['bucket'], s['parallel']): s for s in frozen}
    for stage in stages:
        old = prior.get((stage['bucket'], stage['parallel']), {})
        metrics = {(m['id'], m['rank']): m for m in old.get('metrics', [])}
        for metric in stage['metrics']:
            ref = metrics.get((metric['id'], metric['rank']), {})
            _reset(metric)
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
