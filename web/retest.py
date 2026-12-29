"""Build a supplier-only task from immutable parent inputs and a subset of IDs."""
import json

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import assessment, assessment_api, baselines, engine, eval_options, retest_interface, retest_perf


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    reference_id: str = Field(default='', max_length=100)
    ids: list[str] = Field(min_length=1, max_length=4096)
    revision: str = Field(pattern=r'^[0-9a-f]{64}$')


def _stage_id(stage):
    return f"{stage['bucket']}:{stage['parallel']}"


def _stage_status(stage):
    if not stage or stage.get('state') in ('not_run', 'early_stopped'):
        return '未执行'
    if stage.get('total') and stage.get('success_count') is not None:
        return f"成功 {stage['success_count']} / {stage['total']}"
    return '未测得'


def _eval_options(task, data):
    supported = engine.registry()[0]
    scores = {r['id']: r for r in data['scores']}
    for ds in task['spec']['datasets']:
        row = scores.get(ds, {})
        status = row.get('status', '未测得')
        detail = row.get('reason') or ''
        if row.get('delta') is not None:
            detail = (f"{row['delta']:+g} 个百分点 · 容差 ±{row['tolerance']:g}"
                      if row.get('tolerance') is not None else f"{row['delta']:+g} 原始分")
        if row.get('reference_id'):
            detail += ' · 对照 #' + row['reference_id'][:8]
        yield dict(id=ds, label=row.get('name') or ds, status=status, detail=detail,
                   selected=status in ('低于原厂', '异常偏高'),
                   disabled_reason='' if ds in supported else '当前版本已不支持此数据集')


def _perf_options(task, data):
    stages = {_stage_id(r): r for r in data['stages']}
    plan = data['stages'] or task.get('perf_stages')
    for scene in retest_perf.scenes(dict(task, perf_stages=plan)):
        key = _stage_id(scene)
        stage = stages.get(key, {})
        status = _stage_status(stage)
        detail = f"计划 {scene['number']} 次请求"
        yield dict(id=key, label=f"{scene['bucket'].upper()} × 并发 {scene['parallel']}",
                   status=status, detail=detail, selected=False,
                   disabled_reason='', scene=scene)


def _config(spec, batch):
    opts = spec['options']
    fields = {'请求模型': batch['request_model'], '测试对象': batch['object_name'],
              '接口协议': '、'.join(spec.get('protocols') or [spec.get('protocol') or 'openai'])}
    if batch.get('url'):
        fields['接口地址'] = batch['url']
    labels = {'timeout': '超时（秒）', 'output-tokens': '输出 Token 上限', 'profile': '套件',
              'judge-model': '裁判模型', 'limit': '每数据集题数上限', 'repeats': '重复次数',
              'batch': '评测批量', 'tokenizer': 'Tokenizer', 'warmup': '预热请求',
              'warmup-max-tokens': '预热输出上限', 'success': '成功率早停阈值', 'cooldown': '档间冷却'}
    fields.update({label: opts[key] for key, label in labels.items() if key in opts})
    if spec['mode'] == 'eval':
        fields.setdefault('每数据集题数上限', '全部样本')
    return fields


def plan(store, task, reference_id=''):
    if task.get('retest_of'):
        raise ValueError('复测任务不能再次复测，请打开原始任务')
    if task['status'] in ('queued', 'running'):
        raise ValueError('任务结束后才能复测')
    spec = task['spec']
    mode = spec['mode']
    supplier = task.get('target_b') if spec['options'].get('operation') == 'direct' else task['object']
    if (supplier or {}).get('is_official'):
        raise ValueError('仅支持复测供应商，不能复测模型原厂')
    if mode == 'consistency':
        options, digest = retest_interface.review(store, task)
        batch = assessment._batch(task)
        source = {'task': batch, 'reference_digest': digest}
        if spec['rules_version'] != retest_interface.VERSION:
            source['rejudged'] = True
        ref = task.get('reference_identity') or {}
        reference = (task['object']['name'] if spec['options']['operation'] == 'direct' else
                     ref.get('archive_name') or ref.get('provider_name') or '原任务对照快照')
    else:
        source = assessment_api.retest_source(store, task, reference_id)
        batch = source['task']
        options = list((_eval_options if mode == 'eval' else _perf_options)(task, source['data']))
        ref = source.get('reference_task')
        reference = '与原任务对比' + (f" · 原厂实测 #{ref['id'][:8]}" if ref else '')
    if batch.get('is_official'):
        raise ValueError('该批次已标记为原厂实测，不能作为供应商复测')
    if not options:
        raise ValueError('没有可复测的原任务项目')
    data = dict(task_id=task['id'], mode=mode, model=batch['model'], provider=batch['provider'], reference_id=reference_id,
                channel=batch.get('channel') or '', config=_config(spec, batch), reference=reference,
                options=options)
    if mode in ('eval', 'perf'):
        data['config'].update(source['data'].get('config', {}))
    if source.get('rejudged'):
        data['rejudged'] = True
    data['revision'] = baselines.digest([data, source, spec, task.get('baseline_ref')])
    return data, source


def prepare(store, task, selection):
    data, source = plan(store, task, selection.reference_id)
    if data['revision'] != selection.revision:
        raise HTTPException(409, '原任务、对照或判定规则已变更，请重新打开发起复测')
    requested = set(selection.ids)
    rows = [r for r in data['options'] if r['id'] in requested]
    if len(requested) != len(selection.ids) or len(rows) != len(requested) or any(r.get('disabled_reason') for r in rows):
        raise ValueError('复测范围无效，请从原任务可用项目中选择，不能重复选择')
    ids = [r['id'] for r in rows]
    extra = dict(retest_of=task['id'], retest_ids=ids)
    mode = data['mode']
    if mode == 'consistency':
        run = retest_interface.prepare(store, task, ids)
    else:
        spec = task['spec']
        if mode == 'perf':
            extra['retest_scenes'] = [r['scene'] for r in rows]
            spec = retest_perf.restrict(spec, extra['retest_scenes'])
        else:
            spec = dict(spec, datasets=ids, all=False, options=eval_options.restrict(spec['options'], ids))
        normalized = engine.normalize_spec(spec)
        if normalized['options'] != spec['options'] or (mode == 'eval' and normalized['datasets'] != ids):
            raise ValueError('原任务参数不再兼容，请新建测试')
        run = dict(spec=spec, object=task['object'], secrets=store.task(task['id'], private=True)['secrets'])
        if task.get('execution'):
            execution = dict(task['execution'])
            if mode == 'eval':
                execution['datasets'] = {key: v for key, v in execution['datasets'].items() if key in ids}
            else:
                execution['stages'] = extra['retest_scenes']
                buckets = {s['bucket'] for s in execution['stages']}
                execution['buckets'] = {b: v for b, v in execution['buckets'].items() if b in buckets}
            extra['execution'] = execution
        elif task.get('baseline_ref'):
            run['baseline'] = baselines.frozen(store, task)
    source['selection'] = rows
    extra['retest_digest'] = baselines.digest(source)
    return run, extra, source


def snapshot(folder, source):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'retest-source.json').write_text(json.dumps(source, ensure_ascii=False, allow_nan=False))


def _change(before, after, normal):
    unknown = ('未执行', '未测得', '无法判定', '无法验证', '执行失败', '缺少基线', '不可比')
    if after in unknown:
        return after
    if normal == '一致' and after == normal:
        return {'一致': '保持一致', '无法判定': '已确认一致', '无法验证': '已确认一致', '未执行': '首次通过'}.get(before, '已恢复')
    if before in unknown:
        return '已确认' + after if after == normal else after
    if after == normal:
        return '保持正常' if before == normal else '已恢复'
    return '新增异常' if before == normal else '仍异常'


def _metric_diff(original, current):
    before = {(m['id'], m['rank']): m for m in original.get('metrics', [])}
    after = {(m['id'], m['rank']): m for m in current.get('metrics', [])}
    for key in dict.fromkeys([*before, *after]):
        meta = before.get(key) or after[key]
        a = before.get(key, {}).get('value')
        b = after.get(key, {}).get('value')
        change = '—'
        if (a is not None and b is not None and current.get('eligible') and original.get('eligible')
                and after[key].get('status') != '不可比'):
            if key[0] == 'success':
                change = f'{b-a:+.2f} 个百分点'
            elif a:
                change = f'{(b-a)/a*100:+.2f}%'
        yield dict(name=meta['name'], rank=meta['rank'], unit=meta['unit'], reference=meta.get('reference'),
                   before=a, after=b, change=change)


def _score(value, unit):
    return '—' if value is None else f'{value:g}{unit}'


def load_snapshot(store, child):
    path = store.directory / 'tasks' / child['id'] / 'retest-source.json'
    if path.is_symlink() or not path.is_file():
        raise ValueError('原任务复测快照缺失')
    source = json.loads(path.read_text())
    if baselines.digest(source) != child['retest_digest']:
        raise ValueError('原任务复测快照校验失败')
    return source


def comparison(store, child):
    """Compare only to the pinned parent, never to an earlier retest."""
    source = load_snapshot(store, child)
    mode = child['spec']['mode']
    if mode == 'consistency':
        fresh = {row['id']: row for row in retest_interface.outcomes(store, child)}
    else:
        new = assessment.retest_result(store, child, source)['data']
        field, key = ('stages', _stage_id) if mode == 'perf' else ('scores', lambda r: r['id'])
        initial = {key(row): row for row in source['data'][field]}
        fresh = {key(row): row for row in new[field]}
    rows = []
    for item in source['selection']:
        ident = item['id']
        current = fresh.get(ident, {})
        before = item['status']
        after = current.get('status') or '未执行'
        row = dict(id=ident, label=item['label'], before=before, detail=current.get('detail') or '')
        if mode == 'eval':
            original = initial.get(ident, {})
            a, b = original.get('score'), current.get('score')
            unit = original.get('unit', '')
            if b is None:
                after = '执行失败'
            row['before'] = _score(a, unit) + ' · ' + before
            row['detail'] = current.get('reason') or current.get('problem') or ''
            if a is not None and b is not None and after != '不可比':
                delta = f'{b-a:+.2f}' + (' pp' if unit == '%' else '')
                row['delta'] = delta
                row['detail'] = ' · '.join(filter(None, (delta, row['detail'])))
            if original.get('reference') is not None:
                row['reference'] = _score(original['reference'], unit)
            row['after'] = _score(b, unit) + ' · ' + after
            row['current_status'] = after
            row['original_score'] = _score(a, unit)
            row['current_score'] = _score(b, unit)
            row['reason'] = current.get('reason') or current.get('problem') or ''
        elif mode == 'perf':
            after = _stage_status(current)
            prior = initial.get(ident, {})
            row['metrics'] = list(_metric_diff(prior, current))
            row['before'] = _stage_status(prior)
            row['after'] = after if current else '未执行'
            row['change'] = next((m['change'] for m in row['metrics'] if m['name'] == '成功率'), '—')
            rows.append(row)
            continue
        row.setdefault('after', after)
        normal = {'eval': '持平原厂', 'consistency': '一致'}[mode]
        row['change'] = row.get('delta', '—') if after == '原始分' else _change(before, after, normal)
        rows.append(row)
    result = dict(parent_id=child['retest_of'], mode=mode, rows=rows)
    if source.get('reference_task'):
        result['reference_task'] = source['reference_task']
    if source.get('rejudged'):
        result['rejudged'] = True
    return result
