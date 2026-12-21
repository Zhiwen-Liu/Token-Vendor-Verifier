"""Keep a performance retest tied to its exact (bucket, concurrency, count) rows."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from . import engine, perf_measurements


def _positive(value):
    if type(value) not in (int, str) or not str(value).isdecimal() or int(value) < 1:
        raise ValueError('压测阶段的并发数和计划请求数必须为正整数')
    return int(value)


def _validated(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError('请至少选择一个性能场景')
    seen, result = set(), []
    for row in rows:
        if not isinstance(row, dict) or row.get('bucket') not in engine.BUCKETS:
            raise ValueError('压测场景的输入档位无效')
        bucket, p = row['bucket'], _positive(row.get('parallel'))
        if (bucket, p) in seen:
            raise ValueError('压测场景重复，无法确定原始参数')
        seen.add((bucket, p))
        result.append(dict(bucket=bucket, parallel=p, number=_positive(row.get('number'))))
    return result


def _number(options, bucket, p):
    # Mirror parallel_number() in tvv/perf/run.sh only for older tasks without plans.
    if options.get('perf-command', 'bench') == 'bench':
        return options.get('number', 500)
    default = {1: 20, 4: 40, 8: 60, 16: 80, 32: 120, 64: 200, 128: 400}.get(p, max(100, p))
    return options.get('n-' + bucket, default)


def scenes(task):
    """Prefer the original driver's plan, including threshold-skipped stages.

    Neither a partial summary's actual count nor the successful request count
    represents the intended load. Recreate defaults only when no plan was saved.
    """
    if task.get('retest_scenes') is not None:
        return _validated(task['retest_scenes'])
    opts = task['spec']['options']
    rows = []
    if task.get('perf_stages'):
        for event in task['perf_stages']:
            if not isinstance(event, dict) or event.get('bucket') not in engine.BUCKETS:
                raise ValueError('原任务的压测阶段记录无效')
            bucket, p = event['bucket'], _positive(event.get('parallel'))
            number = event.get('planned')
            if number is None:
                number = _number(opts, bucket, p)
            rows.append(dict(bucket=bucket, parallel=p, number=number))
    else:
        for bucket, p in perf_measurements.stage_plan(opts):
            rows.append(dict(bucket=bucket, parallel=p, number=_number(opts, bucket, p)))
    return _validated(rows)


def restrict(spec, selected):
    """Scope environment/data checks to selected buckets. The exact rows travel
    separately in the server-created task, never as editable native CLI flags.
    """
    selected = _validated(selected)
    opts = dict(spec['options'])
    buckets = list(dict.fromkeys(s['bucket'] for s in selected))
    for b in engine.BUCKETS:
        if b not in buckets:
            opts.pop('n-' + b, None)
    if opts.get('perf-command', 'bench') == 'bench' and len(selected) == 1:
        item = selected[0]
        opts.pop('buckets', None)
        opts.pop('ladder', None)
        opts.update(bucket=item['bucket'], parallel=str(item['parallel']), number=str(item['number']))
    else:
        if any(s['parallel'] > 999999 for s in selected):
            raise ValueError('并发数超出压测框架支持的梯度')
        opts['perf-command'] = 'bench-all'
        for key in ('bucket', 'number', 'parallel'):
            opts.pop(key, None)
        opts['buckets'] = ' '.join(buckets)
        opts['ladder'] = ' '.join(map(str, sorted({s['parallel'] for s in selected})))
    return dict(spec, options=opts)


def configure_driver(workspace: Path, selected, env):
    """Specialize only this job's private driver copy.

    Native bench-all normally forms buckets × ladder. Supply one ladder per
    bucket and a frozen count per pair, preserving native cooldown, warmup,
    early stop, stages.jsonl and the single grouped HTML / Excel report. No
    user-supplied strings are interpolated into shell code. Fail closed if an
    upstream change removes or duplicates a hook.
    """
    plan = defaultdict(list)
    for item in _validated(selected):
        bucket, p = item['bucket'], item['parallel']
        plan[bucket].append(p)
        env[f'TVV_COUNT_{bucket}_{p}'] = str(item['number'])
    for bucket, parallels in plan.items():
        env[f'TVV_LADDER_{bucket}'] = ' '.join(map(str, sorted(parallels)))
    driver = workspace / 'perf' / 'run.sh'
    text = driver.read_text()
    hooks = {
        'for p in "${conc_arr[@]}"; do':
            'local tvv_ladder="TVV_LADDER_${label}"\n        for p in ${!tvv_ladder}; do',
        'local plan_var="N_${label}"': 'local plan_var="TVV_COUNT_${label}_${p}"',
        'local n_var="N_${label}"': 'local n_var="TVV_COUNT_${label}_${p}"',
    }
    for original, replacement in hooks.items():
        if text.count(original) != 1:
            raise ValueError('当前压测脚本无法按所选场景复测，已停止执行')
        text = text.replace(original, replacement)
    driver.write_text(text)
