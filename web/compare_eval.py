"""Read-only comparison of completed evaluation runs and published scores."""
from collections import defaultdict
import json
import math
import re

from . import baselines, compare_origin, engine, eval_options
from .baseline_restore import source_scope
from .task_report import _DATASET_LABELS


def _generation(ds, effective):
    values = {}
    for k, label in eval_options.LABELS.items():
        key = k.replace('-', '_')
        if key not in effective or key in ('temperature', 'max_tokens', 'thinking'):
            continue
        value = effective[key]
        if key == 'stream':
            value = '开启' if value else '关闭'
        values[label] = '不传' if value == 'omit' else str(value)
    if 'dataset_args' in effective and (scope := eval_options.scope(ds, effective)):
        values['配置范围'] = scope
    return values


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _count(value):
    number = _number(value)
    return int(number) if number is not None and number.is_integer() and number < 2**53 else None


def _score(dataset, value, *, stored=False):
    # MSR-VTT uses a caption metric (CIDEr). A value below one isn't a fraction
    # of correct answers. Existing DB rows have already been scaled on import.
    raw = dataset == 'msr_vtt'
    score = _number(value)
    if score is not None and not raw:
        if not stored and score <= 1:
            score *= 100
        if score > 100:
            score = None
    return dict(id=dataset, name=_DATASET_LABELS.get(dataset, dataset),
                score=round(score, 4 if raw else 2) if score is not None else None,
                unit=('存档分' if stored else '原始分') if raw else '%')


def _entries(store, tid):
    # A task may have the individual summaries but no aggregate. Never mix the
    # two layouts as that duplicates results in normal EvalScope publications.
    if not re.fullmatch(r'[A-Za-z0-9_-]+', tid):
        return
    root = store.directory / 'tasks' / tid / 'artifacts'
    if root.parent.is_symlink() or root.is_symlink():
        return
    summaries = sorted(root.rglob('all_eval_summary.json'))
    for path in summaries or root.rglob('eval_summary.json'):
        try:
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
                continue
            doc = json.loads(path.read_text(encoding='utf-8'), parse_constant=lambda _: None)
        except (ValueError, OSError, RecursionError):
            continue
        if not isinstance(doc, dict):
            continue
        entries = doc.get('results') if summaries else [doc]
        if isinstance(entries, list):
            yield from (r for r in entries if isinstance(r, dict) and _text(r.get('dataset')))


def _primary_metric(entry):
    """Only the first metric defines the headline score and sample count."""
    report = entry.get('metrics')
    metrics = report.get('metrics') if isinstance(report, dict) else None
    if not isinstance(metrics, list) or not metrics or not isinstance(metrics[0], dict):
        return '', []
    metric = metrics[0]
    counts = set()
    categories = metric.get('categories')
    for category in categories if isinstance(categories, list) else []:
        subsets = category.get('subsets') if isinstance(category, dict) else None
        for part in subsets if isinstance(subsets, list) else []:
            if isinstance(part, dict) and not part.get('is_aggregate') and _text(part.get('name')):
                counts.add((_text(part['name']), _count(part.get('num'))))
    return _text(metric.get('name')), sorted(counts, key=lambda x: (x[0], str(x[1])))


def _task_scores(store, task):
    spec = task['spec']
    opts = spec.get('options', {})
    provenance = task.get('provenance') or {}
    execution = task.get('execution') or {}
    frozen_judge = execution.get('judge') or {}
    registry, _ = engine.registry()
    scores = {}
    records = list(_entries(store, task['id']))
    present = {r['dataset'].strip() for r in records}
    # A stopped run can be missing a dataset entirely. Its frozen parameters
    # still belong in the report, but it has no measurement or sample count.
    for ds in execution.get('datasets', {}):
        if ds not in present and ds in spec.get('datasets', []):
            records.append({'dataset': ds})
    for record in records:
        ds = record['dataset'].strip()
        if ds in scores:
            # More than one result is ambiguous, even under a single task ID.
            scores[ds].update(score=None, problem='重复记录')
            continue
        config = (provenance.get('datasets') or {}).get(ds) or registry.get(ds, {})
        needs_judge = config.get('requires_judge_model') or ds in ('hle', 'simple_qa')
        effective = execution.get('datasets', {}).get(ds, {})
        judge = (_text(opts.get('judge-model')) or frozen_judge.get('model') or '框架默认裁判') if needs_judge else ''
        address = opts.get('judge-url') or frozen_judge.get('url') or ''
        metric, subsets = _primary_metric(record)
        samples = _count(record.get('num_samples'))
        score = _score(ds, record.get('score'))
        score.update(
            samples=samples, skipped=_count(record.get('skipped_count')),
            limit=_count(opts.get('limit')), repeats=_count(opts.get('repeats', effective.get('repeats', config.get('default_repeats')))),
            batch=_count(opts.get('batch', effective.get('batch', config.get('default_eval_batch_size')))),
            temperature='不传' if effective.get('temperature') == 'omit' else effective.get('temperature'),
            max_tokens='不传' if effective.get('max_tokens') == 'omit' else effective.get('max_tokens'),
            thinking='不传' if effective.get('thinking') in ('omit', '关闭') else effective.get('thinking'),
            default_repeats=_count(config.get('default_repeats')),
            metric=metric, subsets=[name for name, _ in subsets], scope=baselines.digest(subsets),
            judge=judge, judge_key=baselines.digest([judge, address]) if judge else '',
            judge_service=('服务 ' + baselines.digest(address)[:8] if address else '未留存') if judge else '',
        )
        if extra := _generation(ds, effective):
            score['advanced'] = extra
        if ds not in present:
            score.update(score=None, problem='未留存评测结果')
        elif record.get('success') is not True:
            score.update(score=None, problem='评测失败')
        elif score['score'] is None or samples == 0:
            score.update(score=None, problem='无有效分数')
        scores[ds] = score
    params = {'接口协议': spec.get('protocol', 'openai'), '题数上限': opts.get('limit', '全部样本'),
              '请求超时（秒）': opts.get('timeout', '框架默认')}
    for key, label in [('batch', '评测并发'), ('repeats', '重复次数'), ('temperature', '温度'),
                       ('max_tokens', '输出上限'), ('thinking', '思考模式'), ('judge', '裁判模型'),
                       ('judge_service', '裁判服务')]:
        values = {r['name']: str(r[key]) for r in scores.values() if r.get(key) not in (None, '')}
        if values:
            params[label] = (next(iter(values.values())) if len(set(values.values())) == 1
                             else '、'.join(f'{name} {v}' for name, v in values.items()))
    for label in dict.fromkeys(k for r in scores.values() for k in r.get('advanced', {})):
        values = {r['name']: r['advanced'][label] for r in scores.values() if label in r.get('advanced', {})}
        params[label] = (next(iter(values.values())) if label != '配置范围' and len(set(values.values())) == 1
                         else '、'.join(f'{name} {v}' for name, v in values.items()))
    return dict(scores=list(scores.values()), config=params, rules=_text(provenance.get('rules')),
                evalscope=_text(provenance.get('evalscope')))


def _origin(saved):
    return compare_origin.imported_identity((r['source'].partition(':')[0], '') for r in saved)[0]


def _stored(tid, records):
    # A custom baseline name can span multiple historical runs. Group by source
    # task first; never fill missing cells from another batch under that name.
    newest = max(records, key=lambda r: r['updated'])
    name = newest['model']
    model, _, provider = name.partition(' · ')
    values = {}
    for r in records:
        ds = r['dataset']
        score = _score(ds, r['score'], stored=not (ds == 'msr_vtt' and r['source'].endswith(':raw')))
        if ds in values and (values[ds]['score'], values[ds]['unit']) != (score['score'], score['unit']):
            score.update(score=None, problem='存档分数冲突')
        values[ds] = score
    count = sum(value['score'] is not None for value in values.values())
    item = dict(id='baseline:eval:' + baselines.digest(tid), task_id='', model=model.strip(),
                provider=provider or name, channel='', created=newest['updated'], kind=_origin(records) or 'task',
                summary=f'{count} 个数据集 · 按导入时间',
                _data=dict(scores=list(values.values()), archived=True, source=tid, label=name))
    if not count:
        item['disabled'] = '没有可用的实测成绩'
    return item


def catalog(store, tasks):
    saved = defaultdict(list)
    for row in store.rows('SELECT * FROM baselines ORDER BY model,dataset'):
        if source_scope(row['source']) == 'measured':
            tid = row['source'].partition(':')[2].removesuffix(':raw')
            if tid and _number(row['score']) is not None:
                saved[tid].append(row)

    items = []
    for task in tasks:
        spec = task['spec']
        if task['status'] != 'succeeded' or spec['mode'] != 'eval':
            continue
        tid = task['id']
        opts = spec.get('options', {})
        provider = _text(opts.get('provider-name'))
        if not provider or provider == 'unknown':
            provider = (task.get('object') or {}).get('name') or '未知对象'
        data = _task_scores(store, task)
        count = sum(r['score'] is not None for r in data['scores'])
        measured = saved.pop(tid, [])
        if not count and measured:
            data = _stored(tid, measured)['_data']
            count = sum(r['score'] is not None for r in data['scores'])
        origin = _origin(measured)
        item = dict(id=tid, task_id=tid, model=(spec.get('standard_model') or spec['model']).strip(), provider=provider,
                    channel=opts.get('channel', ''), created=task['created'], kind=origin or 'task',
                    summary=f'{count} 个数据集', _data=data)
        item['is_official'] = compare_origin.is_official(task.get('object'), origin)
        if not count:
            item['disabled'] = '未找到成功的评测成绩'
        items.append(item)
    items.extend(_stored(tid, rows) for tid, rows in saved.items())

    # Use the configured default, even after an operator has reverted to an
    # earlier release. The local catalog never performs an upstream check.
    versions, active = store.updates['eval'].catalog()
    doc = versions[active]
    models = {m.casefold(): m for m in doc['models']}
    for item in items:
        item['model'] = models.get(item['model'].casefold(), item['model'])
    present = {item['model'] for item in items if not item.get('disabled')}
    for model in doc['models']:
        if model not in present:
            continue
        scores = []
        for row in doc['rows']:
            if model in row['scores']:
                entry = _score(row['dataset_id'], row['scores'][model], stored=True)
                entry['name'] = row['dataset']
                scores.append(entry)
        items.append(dict(id='upstream:' + baselines.digest([active, model]), task_id='', model=model,
                          provider='腾讯上游参考 · ' + active, channel='', created=active[:10],
                          kind='upstream', summary=f'{len(scores)} 个数据集',
                          _data=dict(scores=scores, version=active)))
    for item in items:
        item['_revision'] = baselines.digest(item['_data'])
    return items


def load(store, item):
    """Return only the whitelisted scores from the catalog read, never raw reports."""
    return item['_data']
