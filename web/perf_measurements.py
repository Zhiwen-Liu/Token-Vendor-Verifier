"""Task-backed performance references, isolated by target and exact test stage."""
from collections import defaultdict
import json
import math
import re

from tvv.perf.scripts import sla_eval
from . import baselines, engine
from .baseline_restore import source_scope


KINDS = {'official_test': '原厂 API 实测', 'vendor_test': '供应商实测', 'task': '待确认来源'}
SCENARIO = re.compile(r'([0-9]+[km])\s*·\s*并发\s*([1-9][0-9]*)', re.I)


def standard_model(name):
    name = name.strip()
    if not name or len(name) > 300 or any(ord(c) < 32 for c in name):
        raise ValueError('请填写有效的标准模型名称')
    return sla_eval.admission_model_key(name) or name


def identity(task, standard=''):
    spec, obj = task['spec'], task.get('object') or {}
    opts = spec.get('options', {})
    requested = spec['model']
    model = standard_model(standard or opts.get('admission-model') or spec.get('standard_model') or requested)
    provider = opts.get('provider-name', '')
    return dict(model=model, request_model=requested, object_name=obj.get('name') or '未知对象',
                provider_name=provider if provider != 'unknown' else '',
                object_id=obj.get('id') or spec.get('object_id') or task['id'],
                channel=opts.get('channel', ''), created=task.get('created', ''))


def _series(meta, kind):
    return baselines.digest([meta['model'].casefold(), kind, meta['object_id'], meta['channel']])


def label(meta, kind):
    parts = [meta['model'], KINDS[kind], meta.get('provider_name') or meta['object_name']]
    if meta['channel']:
        parts.append('渠道 ' + meta['channel'])
    return ' · '.join(parts)


def _legacy(store, tid, fallback):
    rows = store.rows('SELECT payload,created FROM tasks WHERE id=?', (tid,))
    if rows:
        task = json.loads(rows[0]['payload'])
        if task.get('spec', {}).get('mode') == 'perf':
            return identity(dict(task, id=tid, created=rows[0]['created']))
    return dict(model=fallback, request_model='', object_name='来源任务不可用',
                object_id=tid or fallback, channel='', created='')


def missing(values):
    return [m for m in baselines.METRICS if not (isinstance(values.get(m), (float, int))
            and math.isfinite(values[m]) and values[m] > 0)]


def measurements(store, rows=None):
    """Never assemble four percentiles using several tasks or a manual override."""
    if rows is None:
        rows = store.rows('SELECT * FROM perf_baselines ORDER BY model,scenario,metric')
    groups, cache = defaultdict(dict), {}
    for r in rows:
        if source_scope(r['source']) == 'measured':
            groups[r['model'], r['scenario'], r['source']][r['metric']] = r
    result = []
    for (key, scenario, src), metrics in groups.items():
        kind, _, origin = src.partition(':')
        tid, _, metadata = origin.partition(':')
        # Appending the immutable identity to source keeps existing DBs, backup
        # formats and task snapshots readable, even after deletion of the task.
        if (key, src) not in cache:
            cache[key, src] = json.loads(metadata) if metadata else _legacy(store, tid, key)
        meta = cache[key, src]
        match = SCENARIO.fullmatch(scenario.strip())
        bucket, parallel = (match[1].lower(), int(match[2])) if match else (scenario, None)
        values = {name: m['value'] for name, m in metrics.items()}
        absent = missing(values)
        series = _series(meta, kind)
        ready = bool(not absent and kind != 'task' and bucket in engine.BUCKETS and parallel)
        result.append(dict(**meta, key=key, series=series, kind=kind, task_id=tid, bucket=bucket, source=src,
                           id=baselines.digest([key, scenario, src, sorted(metrics.items())]),
                           parallel=parallel, scenario=scenario, label=label(meta, kind),
                           metrics=values, values=[values.get(k) for k in baselines.METRICS],
                           missing=absent, ready=ready, updated=max(r['updated'] for r in metrics.values())))
    return result


def remove(db, row):
    db.execute('DELETE FROM perf_baselines WHERE model=? AND scenario=? AND source=?',
               (row['key'], row['scenario'], row['source']))


def store_stages(db, store, task, standard, kind, stages, now, replace=None):
    """Replace whole stages atomically. Retain all untouched stages and pre-change snapshots."""
    meta = identity(task, standard)
    series = _series(meta, kind)
    key = label(meta, kind)[:165] + ' #' + series[:20]
    source = kind + ':' + task['id'] + ':' + json.dumps(meta, ensure_ascii=False, separators=(',', ':'))
    prior = measurements(store)
    if replace and not any(r['id'] == replace['id'] for r in prior):
        raise ValueError('记录已变化，请重新核对')
    for r in prior:
        stage = f"{r['bucket']}·并发{r['parallel']}"
        if (replace and r['id'] == replace['id']) or (r['series'] == series and stage in stages):
            if replace and r['id'] != replace['id']:
                raise ValueError('同一对象和渠道已有该场景的实测记录，不能用旧报告覆盖')
            if not replace and r['ready'] and missing(stages[stage]):
                raise ValueError('本次缺少准入指标，不能覆盖已完整的实测场景')
            remove(db, r)
    entries = [(key, sc, metric, v, source, now) for sc, result in stages.items() for metric, v in result.items()]
    for sc in stages:
        if db.execute('SELECT 1 FROM perf_baselines WHERE model=? AND scenario=?', (key, sc)).fetchone():
            raise ValueError('同名场景已有其他来源的数据，已取消导入')
    db.executemany('INSERT INTO perf_baselines VALUES(?,?,?,?,?,?)', entries)
    return dict(model=meta['model'], series=series, imported=0, perf_imported=len(entries))


def select(store, spec, series):
    if spec['mode'] != 'perf':
        raise ValueError('仅性能测试可使用本地性能实测')
    rows = [r for r in measurements(store) if r['series'] == series]
    if not any(r['ready'] for r in rows):
        raise ValueError('未找到可用的本地性能实测，请先核对来源和四项准入指标')
    latest = max(rows, key=lambda r: r['updated'])
    requested = spec['options'].get('admission-model') or spec.get('standard_model') or spec['model']
    allowed = {latest['model'].casefold()}
    if not (spec['options'].get('admission-model') or spec.get('standard_model')):
        allowed.update(r['request_model'].casefold() for r in rows)
    if standard_model(requested).casefold() not in allowed:
        raise ValueError('参考模型与当前请求不一致。使用别名时请将准入判定模型填写为 ' + latest['model'])
    perf = {}
    for row in rows:
        stage = f"{row['bucket']}·并发{row['parallel']}"
        if stage in perf:
            raise ValueError('同一场景存在多次旧导入，请重新从任务导入该场景')
        perf[stage] = row['metrics']
    return dict(label='本地实测 · ' + latest['label'], model_key=latest['model'], rows=[],
                perf=perf, origin=rows)


def stage_plan(options):
    if options.get('perf-command') != 'bench-all':
        return [(options['bucket'], int(options.get('parallel', 10)))]
    buckets = options['buckets'].split() if options.get('buckets') else engine.BUCKETS[:-1]
    custom = sorted({int(v) for v in options.get('ladder', '').split()})
    caps = {'64k': 64, '128k': 32, '200k': 16, '512k': 8, '1m': 8}
    plan = []
    for bucket in buckets:
        defaults = (1, 8, 16) if bucket == '200k' else (1, 8, 32, 64, 128)
        plan.extend((bucket, n) for n in custom or defaults if custom or n <= caps.get(bucket, 128))
    return plan


def coverage(doc, options):
    stages = []
    for bucket, parallel in stage_plan(options):
        stage = f'{bucket}·并发{parallel}'
        values = doc['perf'].get(stage, doc['perf'].get(doc['bands'].get(bucket)))
        absent = missing(values or {})
        if values is None:
            reason = '未匹配标准模型或输入分桶' if doc.get('version') else '无相同输入长度和并发的记录'
        else:
            reason = '缺少有效的单流分位数' if absent else ''
        stages.append(dict(bucket=bucket, parallel=parallel, ready=not absent,
                           missing=absent if values else [], reason=reason))
    return dict(label=doc['label'], stages=stages)


def _completed(task):
    return {f"{r['bucket']}·并发{r['parallel']}" for r in task.get('perf_stages', [])
            if r['state'] == 'completed' and r.get('success', 0) > 0}


def importable(task, results, metrics):
    """Use exactly the same stage and completeness rules for preview and write."""
    limited = task['status'] in ('partial', 'early_stopped')
    if task['spec']['mode'] != 'perf' or not (limited or task['status'] == 'succeeded'):
        raise ValueError('只能导入有可用结果的已结束压测任务')
    allowed = _completed(task)
    stages = {}
    for item in results:
        if (item.get('Success Requests') or 0) <= 0 or item.get('bucket') not in engine.BUCKETS:
            continue
        scenario = baselines.scenario(item)
        if (limited and scenario not in allowed) or not SCENARIO.fullmatch(scenario):
            continue
        if scenario in stages:
            raise ValueError(f'{scenario} 有多份结果，无法唯一确定来源')
        scores = {}
        for metric in metrics:
            value = (item.get('stream_percentiles') or {}).get(metric, item.get(metric))
            if isinstance(value, bool):
                continue
            try:
                value = float(value)
            except (ValueError, TypeError, OverflowError):
                continue
            if math.isfinite(value) and value >= 0:
                scores[metric] = round(value, 4)
        if scores:
            stages[scenario] = scores
    return stages


def find(store, row_id):
    row = next((r for r in measurements(store) if r['id'] == row_id), None)
    if row is None:
        raise ValueError('该记录已经变化，请刷新页面后重试')
    return row


def versions(store, row_id):
    with store.lock:
        row = find(store, row_id)
        seen, history = {row_id}, []
        for snap in store.rows('SELECT perf_data FROM baseline_snapshots ORDER BY id DESC'):
            for prior in measurements(store, json.loads(snap['perf_data'])):
                if (prior['series'], prior['bucket'], prior['parallel']) != (
                        row['series'], row['bucket'], row['parallel']) or prior['id'] in seen:
                    continue
                seen.add(prior['id'])
                history.append(prior)
        return history


def verify_legacy(store, row):
    from .perf_recovery import recover
    tid = row['task_id']
    if not re.fullmatch('[a-zA-Z0-9_-]+', tid) or not row['parallel'] or row['bucket'] not in engine.BUCKETS:
        raise ValueError('无法定位原任务或测试场景')
    task = store.task(tid)
    if task['spec']['mode'] != 'perf' or task['status'] not in ('succeeded', 'early_stopped', 'partial'):
        raise ValueError('原性能任务不可用')
    if task['status'] != 'succeeded' and f"{row['bucket']}·并发{row['parallel']}" not in _completed(task):
        raise ValueError('只能补齐已完成且有成功请求的实测阶段')
    values = dict(row['metrics'])
    if row['missing']:
        values.update(recover(store.directory / 'tasks' / tid, row['scenario'], values))
    return task, values, baselines.digest([row['id'], values])
