"""Self-contained HTML for offline review and printing of an assessment."""
from __future__ import annotations

from html import escape
from pathlib import Path

from .assessment_exports import TITLES
from .task_report import _fmt_time


def _e(value):
    return '—' if value is None or value == '' else escape(str(value))


def _num(value, *, signed=False, points=False):
    if value is None:
        return '—'
    if not isinstance(value, (float, int)):
        return _e(value)
    digits = f'{abs(value):.2f}' if points else f'{abs(value):.6f}'.rstrip('0').rstrip('.')
    return ('−' if value < 0 else '+' if signed and value > 0 else '') + digits


def _badge(label):
    tone = {'持平原厂': 'ok', '正常范围': 'ok', '一致': 'ok', '低于原厂': 'bad',
            '异常偏高': 'warn', '建议复测': 'warn', '不一致': 'warn'}.get(label, '')
    return f'<span class="qr-badge {tone}">{_e(label)}</span>'


def _table(labels, rows):
    return ('<div class="qr-wrap"><table class="qr-table"><thead><tr>' +
            ''.join(f'<th scope="col">{_e(k)}</th>' for k in labels) + '</tr></thead><tbody>' +
            ''.join('<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in rows)
            + '</tbody></table></div>')


def _properties(fields):
    return '<dl class="qr-fields">' + ''.join(
        f'<div><dt>{_e(k)}</dt><dd>{_e(v)}</dd></div>' for k, v in fields.items() if v not in (None, '')
    ) + '</dl>'


def _source(row):
    text = ''
    if row.get('source_task_id'):
        text += f'<small>复测 #{_e(row["source_task_id"])} · {_e(_fmt_time(row["source_created"]))}</small>'
    if row.get('failed_retest_id'):
        text += (f'<small>最近复测 #{_e(row["failed_retest_id"])} · '
                 f'{_e(_fmt_time(row["failed_retest_created"]))} 无有效结果，保留上次实测</small>')
    return text


def _results(scores, model_report):
    columns = ['数据集', '原厂', '实测', '通过 / 样本', '跳过', '差值', '容差', '判定'] if model_report else [
        '数据集', '指标', '实测', '样本', '通过', '跳过', '状态']
    rows = []
    for s in scores:
        ratio = s['unit'] == '%'
        value = _num(s['score'], points=ratio)
        if s['score'] is not None:
            value += _e(s['unit'])
        if not model_report:
            rows.append([_e(s['name']), _e(s.get('metric')), value, _e(s.get('samples')), _e(s.get('passed')),
                         _e(s.get('skipped')), _e(s.get('problem') or '完成')])
            continue
        ref = _num(s.get('reference'), points=ratio)
        if s.get('reference') is not None:
            ref += _e(s['unit'])
        source = ' · '.join(filter(None, [s.get('reference_name'), (s.get('reference_id') or '')[:8],
                                          _fmt_time(s['reference_created']) if s.get('reference_created') else '']))
        delta, tol = s.get('delta'), s.get('tolerance')
        result = _badge(s.get('status'))
        if delta is not None and tol is not None and abs(delta) > tol:
            result += f'<small>超出容差 {_num(abs(delta)-tol, points=True)} 个百分点</small>'
        if note := s.get('reason') or s.get('problem'):
            result += f'<small>{_e(note)}</small>'
        rows.append([
            _e(s['name']) + f'<small>{_e(s.get("metric"))}</small>', ref + (f'<small>{_e(source)}</small>' if source else ''),
            f'<b>{value}</b>' + _source(s), f'{_e(s.get("passed"))} / {_e(s.get("samples"))}', _e(s.get('skipped')),
            _num(delta, signed=True, points=True), '±'+_num(tol) if tol is not None else '—', result])
    return _table(columns, rows)


def _performance(stage, model_report):
    distributions, totals = {}, []
    ranks = []
    for m in stage['metrics']:
        if m['rank'] == '阶段值':
            totals.append(m)
        else:
            if m['rank'] not in ranks:
                ranks.append(m['rank'])
            distributions.setdefault((m['name'], m['unit']), {})[m['rank']] = m
    ranks.sort(key=lambda k: -1 if k == '平均值' else int(k[1:]))
    label = f'{stage["bucket"].upper()} · 并发 {stage["parallel"]}'
    state = {'completed':'完成', 'incomplete':'未完成', 'failed':'失败', 'unknown':'未知'}
    yield (f'<h3 class="qr-scene">{_e(label)}</h3><p class="qr-note">计划请求 {_e(stage.get("planned"))}'
           f' · 成功 / 实际请求 {_e(stage.get("success_count"))} / {_e(stage.get("total"))}'
           f' · 阶段状态 {_e(state.get(stage.get("state"), stage.get("state")))}{_source(stage)}</p>')

    def metric(m):
        if not m:
            return '—'
        parts = [f'<b>{_num(m.get("value"))}</b>']
        if model_report:
            if m.get('reference') is not None:
                parts.append(f'<small>原厂 {"≤" if m["lower"] else "≥"} {_num(m["reference"])}'
                             f' · {m["count"]} 批</small><small>差值 {_num(m.get("delta"), signed=True)}</small>')
            parts.append(_badge(m.get('status')))
        return ''.join(parts)

    if distributions:
        yield _table(['指标', *ranks], [
            [_e(name) + '<small>' + _e(unit) + '</small>', *(metric(group.get(k)) for k in ranks)]
            for (name, unit), group in distributions.items()])
    if totals:
        yield _table(['阶段值', *(m['name'] for m in totals)],
                     [['整阶段', *(metric(m)+'<small>'+_e(m['unit'])+'</small>' for m in totals)]])
    if model_report:
        reasons = dict.fromkeys(m['reason'] for m in stage['metrics'] if m.get('reason'))
        if reasons:
            yield f'<p class="qr-note">{_e(" · ".join(reasons))}</p>'
        sources = sorted({tid for m in stage['metrics'] for tid in m.get('reference_ids', [])})
        if sources:
            yield '<details><summary>查看原厂对照批次</summary><p>' + _e('、'.join(sources)) + '</p></details>'


def _samples(sample_rows):
    any_rows = False
    for row in sample_rows:
        if not any_rows:
            any_rows = True
            yield ('<details class="qr-samples"><summary>逐题明细</summary>'
                   '<p class="qr-note">按实测任务留存。框架发布时每条请求和回答最多各保留 20,000 个字符。</p>')
        yield (f'<details><summary>{_e(row["数据集"])} · #{_e(row["题号"])} · 得分 {_e(row["得分"])}</summary>'
               f'<h4>请求</h4><pre>{_e(row["请求原文"])}</pre><h4>模型回答</h4><pre>{_e(row["模型回答"])}</pre>')
        yield _properties({k: v for k, v in list(row.items())[5:] if v})
        yield '</details>'
    yield '</details>' if any_rows else '<p class="qr-note">逐题记录未留存</p>'


def render(sections, target, sample_rows):
    first = next(iter(sections.values()))
    task = first['task']
    model = (target or task).get('model') or task.get('request_model') or '未识别模型'
    heading = '质量评估' if target else TITLES[next(iter(sections))]+' · 任务报告'
    label = (target or task)
    subtitle = [label.get('provider'), label.get('object_name')]
    if label.get('channel'):
        subtitle.append('渠道 '+str(label['channel']))
    if label.get('is_official'):
        subtitle.append('模型原厂')
    title = f'{_e(model)} · {heading}'
    css = Path(__file__).with_name('static').joinpath('assessment-print.css').read_text(encoding='utf-8')
    yield ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<title>{title}</title><style>{css}</style></head><body><main id="qr-report">'
           '<div class="qr-tools"><button type="button" id="qr-print">打印 / 保存为 PDF</button></div>'
           f'<h1>{title}</h1><p class="qr-sub">{" · ".join(map(_e, dict.fromkeys(filter(None, subtitle))))}</p>')
    if target:
        batches = {s['task']['id']: s['task']['created'] for s in sections.values()}
        for section in sections.values():
            for key in ('scores', 'stages'):
                for row in section['data'].get(key, []):
                    if row.get('source_task_id'):
                        batches[row['source_task_id']] = row['source_created']
        dates = sorted(_fmt_time(created)[:10] for created in batches.values())
        period = dates[0] if dates[0] == dates[-1] else f'{dates[0]} — {dates[-1]}'
        yield f'<p class="qr-note">{_e(period)} · {len(batches)} 个批次</p>'
        if len(sections) > 1:
            yield '<nav class="qr-links" aria-label="跳到报告章节">' + ''.join(
                f'<a href="#qr-{mode}">{TITLES[mode]}</a>' for mode in sections) + '</nav>'
    for mode, item in sections.items():
        batch, data = item['task'], item['data']
        yield f'<section class="qr-block" id="qr-{mode}"><div class="qr-head"><h2>{TITLES[mode]}</h2>'
        prefix = '原任务 ' if item.get('has_retest') else ''
        yield f'<span>{prefix}{_e(_fmt_time(batch["created"]))} · #{_e(batch["id"][:8])}</span></div>'
        omit = {'任务 ID', '测试类型', '测试时间', '标准模型', '供应商', '渠道', '测试对象'}
        if target:
            omit.update(('原任务 ID', '原任务时间'))
        yield _properties({k:v for k,v in item['info'].items() if k not in omit})
        for heading, rows in item.get('comparisons', []):
            if rows:
                yield f'<h3>{_e(heading)}</h3>'
                yield _table(rows[0], [[_num(v) for v in row.values()] for row in rows])
        if mode == 'consistency':
            from .interface_evidence import html_fragment
            if data.get('reference_name'):
                kind = '原厂' if data.get('reference_official') else '对照'
                yield f'<p class="qr-note">{kind} · {_e(data["reference_name"])}</p>'
            yield html_fragment(item['folder'], item['source'])
        elif mode == 'eval':
            if target:
                yield '<p class="qr-note">差值 = 实测 − 原厂。百分制分数的差值及容差单位为百分点。</p>'
            yield _results(data['scores'], target is not None)
            if any(r.get('samples') and r.get('passed') is None for r in data['scores']):
                yield '<p class="qr-note">未留存通过题数时显示横线，不根据四舍五入的得分反推。</p>'
            yield from _samples(sample_rows(item))
        else:
            if target:
                yield '<p class="qr-note">同条件原厂实测中，延迟取上限，速率和吞吐取下限。差值 = 实测 − 原厂边界。</p>'
            if not data['stages']:
                yield '<p class="qr-note">未留存性能阶段结果。</p>'
            for stage in data['stages']:
                yield from _performance(stage, target is not None)
        if rows := item.get('frozen'):
            yield '<details><summary>当次参考值</summary>'
            if mode == 'perf':
                yield '<p class="qr-note">速率比值为实测除以参考，延迟比值为参考除以实测。阶段准入还要求请求全部成功。</p>'
            yield _table(rows[0], [[_e(v) for v in row.values()] for row in rows])
            yield '</details>'
        yield '</section>'
    yield """</main><script>
    let folded = [];
    document.getElementById('qr-print').addEventListener('click', async () => {
      await window.tvvWireReady;
      window.print();
    });
    window.addEventListener('beforeprint', () => {
      folded = [...document.querySelectorAll('details:not([open])')];
      for (const node of folded) node.open = true;
    });
    window.addEventListener('afterprint', () => {
      for (const node of folded) node.open = false;
      folded = [];
    });
    </script></body></html>"""
