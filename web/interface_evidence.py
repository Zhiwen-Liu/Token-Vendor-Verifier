"""Project a task's saved interface exchanges into the model HTML and Excel reports."""
from pathlib import Path

from tvv.consistency import evidence, report
from tvv.consistency.evidence import MISSING, dump, safe_text
from tvv.consistency.report import esc
from .interface_archives import _task_results_dir


def _load(folder, task):
    folder = Path(folder)
    results = _task_results_dir(folder)
    # A task may contain metadata and credentials outside the published reports.
    if folder.is_symlink() or results.resolve() != folder.resolve() / results.relative_to(folder):
        raise ValueError('接口报告路径无效')
    return report.load_report(results, task, task_folder=folder)


def _identity(case, a, paired):
    comparison = case.get('comparison') or {}
    status = report.case_status(case, a, paired)
    proto = case.get('protocol') or case['id'].split('__')[0]
    fields = {
        '用例 ID': case['id'],
        '协议': report.PROTOCOLS.get(proto, proto),
        '用例': (case.get('name') or case['id']).split('] ', 1)[-1],
        '结果': report.LABELS.get(status, status),
        '差异等级': report.SEVERITY_SHORT.get(comparison.get('severity'), ''),
        '默认行为': '是' if (comparison if paired else a).get('is_default') else '',
        '观察记录数': str(len(report.observation_rows(case, a, paired))),
    }
    return status, {k: safe_text(v) for k, v in fields.items()}


def html_fragment(folder: Path, task: dict) -> str:
    """The outer report supplies target metadata and controls printing all details."""
    summary, targets, rows = _load(folder, task)
    if not rows:
        return '<p>未留存接口用例明细。</p>'
    paired = summary.get('operation') != 'record'
    overview, nav = report.case_overview(rows, paired)
    parts = ['<div data-wire-report>']
    addresses = []
    for role, side in zip(evidence.roles(paired), ('a', 'b')):
        url = evidence.public_url((targets.get(side) or {}).get('url'))
        if url:
            addresses.append(f'<div><dt>{role} 地址</dt><dd>{esc(url)}</dd></div>')
    if addresses:
        parts.append('<dl class="qr-fields">' + ''.join(addresses) + '</dl>')
    parts.extend((overview, report.case_browser(rows, paired)))
    for number, (case, a, b) in enumerate(rows, 1):
        status, fields = _identity(case, a, paired)
        explanation, findings = report.case_explanation(case, a, b, paired)
        meta = ' · '.join(filter(None, [fields['协议'], fields['差异等级'] or fields['结果'],
                                       '默认行为' if fields['默认行为'] else '', case['id']]))
        attrs = report.case_attrs(number, case, a, paired, explanation, findings)
        parts.append(f'<article class="wire-case" id="case-{number:03}" tabindex="-1" {attrs}>'
                     f'<h4>{number:02}　{esc(fields["用例"])}</h4>'
                     f'<p class="wire-meta">{esc(meta)}</p>{next(nav)}')
        parts.append(report.case_purpose(case, a, b))
        parts.append(f'<p class="wire-reason">{esc(report.conclusion_text(case, explanation))}</p>')
        parts.append(report.behavior_table(case, a, paired, b))
        parts.append(evidence.render_steps(a, b, paired, status=status, findings=findings,
                                           show_differences=not (case.get('comparison') or {}).get('behaviors')))
        if a.get('checks') or b.get('checks'):
            parts.append('<details class="wire-checks"><summary>查看全部检查项与字段明细</summary>')
            parts.append(report.checks_table(a, b, case.get('comparison') or {}, paired) + '</details>')
        parts.append('</article>')
    return ''.join(parts) + report.CASE_BROWSER_END + '</div>' + evidence.assets()


def _record_key(fields, step, attempt, role, target, side, ev):
    source = side.get('source') or {}
    return {
        **fields, '步骤': step, '记录': attempt, '对象': role,
        '供应商': safe_text(source.get('provider_name') or target.get('provider_name') or MISSING),
        '调用模型': safe_text((ev.get('request') or {}).get('model') or source.get('model') or target.get('model') or MISSING),
        '指定渠道': safe_text(source.get('channel') or target.get('channel') or ''),
        '复用用例': safe_text(side.get('reused_from') or ''),
        '状态': '已留存' if ev else MISSING,
    }


def _actual_fields(side):
    # Internal diagnostics can be 'fail' even for a complete reference recording.
    checks = side.get('checks') or []
    return dump([{k: c.get(k) for k in ('id', 'name', 'actual')} for c in checks]) if checks else MISSING


def excel_sheets(folder: Path, task: dict) -> dict[str, list[dict]]:
    """One row per case and one per attempt/side in each detail sheet. The workbook splits long cells."""
    summary, targets, rows = _load(folder, task)
    paired = summary.get('operation') != 'record'
    cases, requests, responses = [], [], []
    for case, a, b in rows:
        _, fields = _identity(case, a, paired)
        explanation, _ = report.case_explanation(case, a, b, paired)
        comparison = case.get('comparison') or {}
        cases.append({
            **fields, '测试内容': safe_text(case.get('purpose') or MISSING),
            '说明': safe_text(explanation), '差异明细': dump(comparison.get('differences', [])),
            '行为对比': dump(comparison.get('behaviors', [])),
            '验证依据缺口': dump(comparison.get('evidence_gaps', [])),
            '观察记录': dump(report.observation_rows(case, a, paired)),
            **{role + '检查项': _actual_fields(side)
               for role, side in zip(evidence.roles(paired), (a, b))},
        })
        for step, attempt, exchanges in evidence.records(a, b, paired):
            for role, side, key, ev in zip(evidence.roles(paired), (a, b), ('a', 'b'), exchanges):
                common = _record_key(fields, step, attempt, role, targets.get(key) or {}, side, ev)
                requests.append({
                    **common, '请求方法': 'POST' if ev else MISSING,
                    '请求 URL': evidence.public_url(ev.get('url')) or MISSING,
                    '请求头': evidence.headers(ev, True), '请求体': evidence.request_body(ev) or MISSING,
                })
                focus, value = evidence.response_focus(ev)
                raw = evidence.raw_body(ev)
                obs = ev.get('observed') or {}
                responses.append({
                    **common, 'HTTP 状态码': ev.get('status') or MISSING,
                    '耗时（ms）': ev.get('elapsed_ms', MISSING),
                    '流式事件时序（ms）': dump(ev['stream_timing']) if ev.get('stream_timing') else MISSING,
                    '流式异常': dump(obs.get('stream_issues') or []),
                    '响应摘要': f'{focus} · {value}' if ev else MISSING,
                    '工具名称': ' / '.join(safe_text(c.get('name') or MISSING) for c in obs.get('calls') or []),
                    '结束原因': safe_text(obs.get('finish') or MISSING),
                    '用量': dump(obs['usage']) if obs.get('usage') is not None else MISSING,
                    '响应头': evidence.headers(ev, False), '响应类型': evidence.raw_label(ev) if raw is not None else MISSING,
                    '响应体': raw if raw is not None else MISSING, '采集错误': safe_text(ev.get('error') or ''),
                })
    return {name: items or [{'状态': MISSING}] for name, items in (
        ('接口一致性', cases), ('接口请求明细', requests), ('接口响应明细', responses)
    )}
