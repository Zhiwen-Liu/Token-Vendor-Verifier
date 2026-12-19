"""Assemble one selected task or an exact set of resolved model batches."""
from __future__ import annotations

import csv
import re
from tempfile import SpooledTemporaryFile

from tvv.consistency.evidence import scrub
from tvv.consistency.wire import public_url
from .assessment import _task_dir
from . import baselines
from .task_report import _fmt_time, _OPT_LABELS

TITLES = {'consistency': '接口一致性', 'eval': '效果评估', 'perf': '性能评估'}
SAMPLE = {'dataset': '数据集', 'sample_id': '题号', 'score': '得分', 'request': '请求原文',
          'response': '模型回答', 'cache_calls': '缓存调用数', 'prompt_tokens': '输入令牌',
          'cached_tokens': '缓存令牌', 'cache_hit_rate': '缓存命中率',
          'cache_hit_calls': '缓存命中次数', 'cache_non_compliant_calls': '缓存异常次数'}
_SAFE_FIELDS = ('limit', 'repeats', 'batch', 'judge-model', 'timeout', 'bucket', 'buckets',
                'number', 'parallel', 'ladder', 'warmup', 'warmup-max-tokens', 'success',
                'cooldown', 'admission-ratio', 'admission-model', 'tokenizer', 'profile', 'operation')
_OPTION_NAMES = {**_OPT_LABELS, 'operation': '测试方式', 'profile': '用例范围'}
_STATUS = {'succeeded': '已完成', 'failed': '失败', 'interrupted': '已中断',
           'partial': '部分完成', 'early_stopped': '提前停止', 'cancelled': '已取消'}
_SECRET = re.compile(
    r'''(?i)(["']?\b(?:authorization|proxy-authorization|x-api-key|api[-_]?key|access_token|cookie|set-cookie)\b["']?\s*[:=]\s*["']?)(?:bearer\s+)?[^"'\r\n,&}]+''')


def _sample_rows(folder):
    """Read only published per-question records, never the private workspace."""
    root = folder / 'artifacts'
    if root.is_symlink() or folder.is_symlink():
        return
    for path in sorted(root.rglob('per_sample_details.csv')):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
            continue
        try:
            with path.open(encoding='utf-8-sig', newline='') as stream:
                rows = csv.DictReader(stream, strict=True)
                if not {'sample_id', 'score'}.issubset(rows.fieldnames or ()):
                    raise ValueError('逐题明细缺少题号或得分字段')
                for row in rows:
                    yield {title: _SECRET.sub(r'\1[已移除]', scrub(row.get(key) or ''))
                           for key, title in SAMPLE.items()}
        except (OSError, UnicodeError, csv.Error) as exc:
            raise ValueError('逐题明细读取失败，请核对该任务的结果文件') from exc


def _metadata(task, batch):
    options = task['spec'].get('options', {})
    details = {'标准模型': batch.get('model'), '请求模型': batch.get('request_model'),
               '测试对象': batch.get('object_name'), '供应商': batch.get('provider')}
    if batch.get('channel'):
        details['渠道'] = batch['channel']
    details.update({'任务 ID': task['id'], '测试类型': TITLES[task['spec']['mode']],
                    '测试时间': _fmt_time(task['created']), '协议': batch.get('protocol'),
                    '请求 URL': public_url(batch.get('url')) or '未留存',
                    '任务状态': _STATUS.get(task['status'], task['status'])})
    provenance = task.get('provenance') or {}
    for key, label in (('evalscope', 'EvalScope'), ('rules', '评测规则版本')):
        if provenance.get(key):
            details[label] = provenance[key]
    if batch.get('url_source') == 'derived':
        details['地址来源'] = '按当次配置推算'
    if task['spec']['mode'] == 'consistency':
        details.pop('请求 URL')
        if options.get('operation') in ('direct', 'offline_compare'):
            details['对照对象'] = (task.get('object') or {}).get('name') or '未留存'
            details['对照请求模型'] = task['spec'].get('model')
    details.update({_OPTION_NAMES.get(k, k): options[k] for k in _SAFE_FIELDS if options.get(k) not in (None, '')
                    and not (k == 'admission-model' and options[k] == details['标准模型'])})
    return details


def _frozen(store, task, data):
    """Preserve only the reference used at run time. Never replace it with today's data."""
    try:
        ref = baselines.frozen(store, task)
    except (ValueError, OSError, KeyError):
        return '当次基线快照损坏或缺失', []
    if not ref:
        return '未留存', []
    entries = []
    selected_model = ref.get('model_key') or ref.get('model') or ''
    if task['spec']['mode'] == 'eval':
        scores = {s['id']: s for s in data['scores']}
        for row in ref.get('rows', ()):
            ds = row.get('dataset_id')
            if ds not in scores:
                continue
            for model, value in (row.get('scores') or {}).items():
                exact = model.strip().casefold() == selected_model.strip().casefold()
                score = scores[ds]
                gap = (round(score['score'] - value, 2) if exact and score['unit'] == '%'
                       and score['score'] is not None and isinstance(value, (float, int)) else '')
                entries.append({'数据集': ds, '参考模型': model, '分数': value,
                                '匹配当次模型': '是' if exact else '否', '差值（百分点）': gap})
    else:
        for stage in data['stages']:
            scene = {'bucket': stage['bucket'], 'Concurrency': stage['parallel']}
            key = baselines.scenario(scene)
            bound = baselines.admission(ref, scene)
            if not bound:
                continue
            stats = {}
            for metric in stage['metrics']:
                if metric['value'] is None:
                    continue
                rank = metric['rank'].lower()
                if metric['id'] == 'ttft':
                    stats['ttft_' + rank] = metric['value'] / 1000
                elif metric['id'] == 'tps':
                    stats['rate_' + rank] = metric['value']
            for m in baselines.admission_metrics(stats, bound, ref['ratio']):
                entries.append({'场景': key, '参考模型': selected_model,
                                '匹配范围': '同档位、同并发' if key in ref['perf'] else bound['band_label'],
                                '指标': m['name'], '当次参考': m['baseline'], '实测': m['measured'],
                                '比值': m['ratio'], '准入比例': ref['ratio'],
                                '单项判定': '未测得' if m['ratio'] is None else '达标' if m['pass'] else '未达标'})
    return ref.get('label') or '未留存', entries


def _columns(rows):
    return list(dict.fromkeys(k for row in rows for k in row))


def _sample_sheet(folder):
    found = False
    for row in _sample_rows(folder):
        found = True
        yield row
    if not found:
        yield {'数据集': '未留存逐题明细'}


def _score_rows(data, assessed):
    for score in data['scores']:
        row = {'数据集': score['name'], '标识': score['id'], '实测': score['score'],
               '单位': score['unit'], '指标': score.get('metric'), '样本数': score.get('samples'),
               '通过题数': score.get('passed'), '跳过题数': score.get('skipped'),
               '裁判模型': score.get('judge'), '重复次数': score.get('repeats'),
               '异常': score.get('problem')}
        if assessed:
            row.update({'原厂': score.get('reference'), '差值（百分点）': score.get('delta'),
                        '容差（百分点）': score.get('tolerance'), '判定': score.get('status'),
                        '依据': score.get('reason'), '原厂来源': score.get('reference_name'),
                        '对照批次': score.get('reference_id'), '原厂实测时间': score.get('reference_created')})
        yield row


def _metric_rows(data, assessed):
    for stage in data['stages']:
        metrics = list(stage['metrics'])
        if not assessed:
            for field, value in stage.get('means', {}).items():
                name, unit = field.rsplit(' (', 1)
                metrics.append(dict(name=name, rank='平均值', unit=unit.rstrip(')'), value=value))
        for metric in metrics:
            row = {'场景': stage['bucket'], '并发': stage['parallel'], '阶段状态': stage.get('state'),
                   '计划请求数': stage.get('planned'), '实际请求数': stage.get('total'),
                   '成功请求数': stage.get('success_count'), '指标': metric['name'],
                   '统计口径': metric['rank'], '实测': metric['value'], '单位': metric['unit']}
            if assessed:
                row.update({'方向': '越低越好' if metric['lower'] else '越高越好',
                            '原厂边界': metric.get('reference'), '差值': metric.get('delta'),
                            '判定': metric.get('status'), '依据': metric.get('reason'),
                            '原厂批次数': metric.get('count'), '对照批次': metric.get('reference_ids')})
            yield row


def _sheets(sections, single):
    for mode, item in sections.items():
        data, info = item['data'], item['info']
        if single:
            yield '测试信息', ['字段', '内容'], ({'字段': k, '内容': v} for k, v in info.items())

        def sheet(name, rows, columns=None):
            fields = columns or _columns(rows)
            if single:
                return name, fields, rows
            # Keep measurements visible first. Preserve provenance at the right
            # so a worksheet copied out of the workbook remains attributable.
            common = {k if k not in fields else '当次'+k: v for k,v in info.items()}
            return name, [*fields, *common], ({**row, **common} for row in rows)

        if mode == 'consistency':
            from .interface_evidence import excel_sheets
            for name, rows in excel_sheets(item['folder'], item['source']).items():
                yield sheet(name, rows)
        elif mode == 'eval':
            yield sheet('效果评估' if not single else '效果测试', list(_score_rows(data, not single)))
            yield sheet('效果测试明细', _sample_sheet(item['folder']), list(SAMPLE.values()))
        elif mode == 'perf':
            if not single:
                yield sheet('性能评估', list(_metric_rows(data, True)))
            yield sheet('性能测试明细', list(_metric_rows(data, False)))
        if item.get('frozen'):
            yield sheet('当次基线', item['frozen'])


def _prepare(store, data, task):
    single = task is not None
    sections = {task['spec']['mode']: data} if single else data['sections']
    for mode, item in sections.items():
        batch = item['task']
        source = task if single else store.task(batch['id'])
        folder = _task_dir(store, source)
        item.update(folder=folder, source=source, info=_metadata(source, batch))
        if single and mode != 'consistency':
            label, item['frozen'] = _frozen(store, source, item['data'])
            item['info']['当次参考基线'] = label
    return sections


def generate(store, data, task, fmt):
    # Spill long reports to disk without keeping a second complete in-memory copy.
    sections = _prepare(store, data, task)
    output = SpooledTemporaryFile(max_size=2**21, mode='w+b')
    try:
        if fmt == 'xlsx':
            from .assessment_workbook import write_workbook
            write_workbook(output, _sheets(sections, task is not None))
        else:
            from .assessment_html import render
            for fragment in render(sections, None if task else data['target'], _sample_rows):
                output.write(fragment.encode('utf-8'))
        return output
    except Exception:
        output.close()
        raise
