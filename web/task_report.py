"""Self-contained offline HTML report builders for perf and eval tasks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape
import json
from pathlib import Path
import re


_CST = timezone(timedelta(hours=8))

_BASE_CSS = """
*{box-sizing:border-box}
:root{--bg:#f4f6f9;--card:#fff;--line:#e2e8f0;--text:#0f172a;--muted:#64748b;--accent:#1d4ed8;--ok:#15803d;--ok-bg:#dcfce7;--bad:#b91c1c;--bad-bg:#fee2e2;--warn:#b45309;--warn-bg:#fef3c7}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:1180px;margin:0 auto;padding:24px 20px 72px}
.hero{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px 22px;margin-bottom:18px;box-shadow:0 1px 2px rgba(15,23,42,.04)}
.hero-top{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap}
.hero-title h1{margin:0;font-size:22px;line-height:1.25}
.run-meta{display:inline-block;margin-top:4px;font-size:12px;color:var(--muted)}
.hero-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.pill{display:inline-flex;align-items:center;padding:5px 12px;border-radius:999px;font-size:13px;font-weight:600}
.pill.pass{background:var(--ok-bg);color:var(--ok)}
.pill.warn{background:var(--warn-bg);color:var(--warn)}
.pill.fail{background:var(--bad-bg);color:var(--bad)}
.meta-bar{display:flex;flex-wrap:wrap;gap:10px 22px;margin-top:14px;padding-top:12px;border-top:1px solid var(--line);font-size:13px}
.meta-bar div{display:flex;gap:6px;align-items:baseline}
.meta-bar span{color:var(--muted)}
.meta-bar code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;background:#f1f5f9;padding:1px 6px;border-radius:4px}
.kpi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:12px;margin-top:16px}
.kpi{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.kpi .lbl{font-size:12px;color:var(--muted)}
.kpi .val{font-size:22px;font-weight:700;margin-top:3px;font-variant-numeric:tabular-nums}
.kpi .sub{font-size:11px;color:var(--muted);margin-top:2px}
.kpi.ok .val{color:var(--ok)}
.kpi.bad .val{color:var(--bad)}
.kpi.accent .val{color:var(--accent)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:16px}
.card h2{margin:0 0 12px;font-size:16px;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
.card h3{margin:0 0 10px;font-size:15px}
.table-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:9px 10px;border-bottom:1px solid var(--line);text-align:right;font-variant-numeric:tabular-nums;vertical-align:top}
th:first-child,td:first-child{text-align:left}
thead th{background:#f8fafc;color:#334155;font-weight:600;white-space:nowrap}
tbody tr:hover td{background:#fafcff}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600}
.badge.ok{background:var(--ok-bg);color:var(--ok)}
.badge.bad{background:var(--bad-bg);color:var(--bad)}
.badge.warn{background:var(--warn-bg);color:var(--warn)}
.delta-pos{color:var(--ok);font-weight:600}
.delta-neg{color:var(--bad);font-weight:600}
.muted{color:var(--muted)}
details.ref-details{margin-top:4px;font-size:12px;text-align:left}
details.ref-details summary{cursor:pointer;color:var(--accent);user-select:none}
details.ref-details table{margin-top:6px;font-size:12px;border:1px solid var(--line);border-radius:6px}
details.ref-details td{padding:4px 8px}
.kv-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px 18px}
.kv-item dt{font-size:12px;color:var(--muted)}
.kv-item dd{margin:2px 0 0;font-size:13px;word-break:break-all}
.metric-cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin-top:12px}
.metric-box{background:#f8fafc;border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.metric-box h4{margin:0 0 6px;font-size:13px}
.metric-row{display:flex;justify-content:space-between;gap:8px;padding:4px 0;font-size:12px;border-bottom:1px solid #e9eef5}
.metric-row:last-child{border-bottom:0}
footer{margin-top:24px;text-align:center;font-size:12px;color:var(--muted)}
.back-top{position:fixed;right:20px;bottom:22px;width:40px;height:40px;border-radius:50%;border:1px solid var(--line);background:var(--card);color:var(--text);font-size:18px;cursor:pointer;box-shadow:0 4px 12px rgba(15,23,42,.12)}
.back-top[hidden]{display:none}
@media print{.back-top{display:none!important}body{background:#fff}main{padding:0}}
"""

_BASE_JS = """
(()=>{
 const topBtn=document.getElementById('back-to-top');
 if(topBtn){
   const toggle=()=>{topBtn.hidden=window.scrollY<=300;};
   window.addEventListener('scroll',toggle,{passive:true});
   topBtn.addEventListener('click',()=>window.scrollTo({top:0,behavior:'smooth'}));
   toggle();
 }
})();
"""

_DATASET_LABELS = {
    'aime25': 'AIME25', 'aime26': 'AIME2026', 'arxivmath': 'ArXiv-Math',
    'gpqa_diamond': 'GPQA-Diamond', 'hle': 'HLE', 'tau2_bench': 'tau2-bench',
    'mmlu_pro': 'MMLU-Pro', 'simple_qa': 'SimpleQA', 'longbench_v2': 'LongBench V2',
    'live_code_bench': 'LiveCodeBench', 'swe_bench_verified_mini_agentic': 'SWE-Bench Verified Mini Agentic',
    'swe_bench_pro': 'SWE-Bench Pro', 'msr_vtt': 'MSR-VTT', 'mvbench': 'MVBench',
    'tvbench': 'TVBench', 'math_vision': 'MathVision', 'hallusion_bench': 'HallusionBench',
    'videomme_v2': 'Video-MME-v2',
}

_OPT_LABELS = {
    'perf-command': '执行方式', 'bucket': '输入长度', 'number': '请求数', 'parallel': '并发数',
    'buckets': '输入长度列表', 'ladder': '并发梯度', 'cooldown': '档间冷却（秒）',
    'success': '成功率早停阈值（%）', 'warmup': '预热请求数', 'warmup-max-tokens': '预热 max_tokens',
    'admission-model': '准入判定模型', 'admission-ratio': '分桶准入比例', 'tokenizer': 'Tokenizer',
    'limit': '每数据集题数上限', 'repeats': '重复次数', 'batch': '同时评测题数',
    'provider-name': '供应商名称', 'channel': '指定渠道', 'judge-model': '裁判模型', 'judge-url': '裁判基础地址',
    'sandbox': 'Sandbox 配置', 'timeout': '超时（秒）',
}


def _esc(val) -> str:
    return escape(str(val), quote=True)


def _fmt_time(iso_str: str | None) -> str:
    if not iso_str:
        return '—'
    try:
        dt = datetime.fromisoformat(iso_str.replace('Z', '+00:00'))
        return dt.astimezone(_CST).strftime('%Y-%m-%d %H:%M:%S') + ' 北京时间'
    except (ValueError, TypeError):
        return str(iso_str)


def _fmt_num(val, digits: int = 2, suffix: str = '', reject_neg: bool = False) -> str:
    if val is None:
        return '—'
    if isinstance(val, bool):
        return _esc(str(val))
    if isinstance(val, (int, float)):
        if reject_neg and val < 0:
            return '—'
        text = f'{val:,}' if isinstance(val, int) else f'{val:.{digits}f}'
        return _esc(f'{text} {suffix}'.strip())
    return _esc(str(val))


def _config_section(task: dict) -> str:
    spec = task.get('spec') or {}
    obj = task.get('object') or {}
    opts = spec.get('options') or {}
    items = [
        ('测试对象', obj.get('name') or '—'),
        ('接口地址', obj.get('url') or '—'),
        ('模型名称', spec.get('model') or '—'),
        ('接口协议', spec.get('protocol') or 'openai'),
        ('框架版本', task.get('framework_commit') or '—'),
        ('EvalScope', (task.get('provenance') or {}).get('evalscope') or '未知'),
        ('参考基线', task.get('baseline_label') or '未知'),
    ]
    if task.get('finished'):
        items.append(('完成时间', _fmt_time(task.get('finished'))))
    for k, v in opts.items():
        lbl = _OPT_LABELS.get(k, (k[2:] + ' 档请求数') if k.startswith('n-') else k)
        items.append((lbl, str(v)))
    html_items = ''.join(f'<div class="kv-item"><dt>{_esc(k)}</dt><dd>{_esc(v)}</dd></div>' for k, v in items)
    return f'<section class="card"><h2>当次测试配置</h2><dl class="kv-grid">{html_items}</dl></section>'


def find_native_perf_html(artifacts_root: Path) -> Path | None:
    """Prefer aggregated _group_*/性能测试报告.html, then single-bucket 性能测试报告.html.

    Do NOT pick EvalScope's per-step perf_report.html (single concurrency only & requires external Plotly CDN).
    """
    perf_root = artifacts_root / 'perf'
    if not perf_root.is_dir():
        return None
    for pattern in ('_group_*/性能测试报告.html', 'perf-*/性能测试报告.html', '**/性能测试报告.html'):
        matches = sorted(p for p in perf_root.glob(pattern) if p.is_file())
        if matches:
            return matches[-1]
    return None


def find_native_perf_xlsx(artifacts_root: Path) -> Path | None:
    perf_root = artifacts_root / 'perf'
    if not perf_root.is_dir():
        return None
    for pattern in ('_group_*/*.xlsx', 'perf-*/*.xlsx', '**/*.xlsx'):
        matches = sorted(p for p in perf_root.glob(pattern) if p.is_file())
        if matches:
            return matches[-1]
    return None


def render_eval_report(task: dict, eval_results: list[dict], baseline_rows: list[dict]) -> str:
    """Render a standalone self-contained HTML accuracy (eval) test report."""
    spec = task.get('spec') or {}
    obj = task.get('object') or {}
    model = spec.get('model') or 'unknown'
    model_key = (spec.get('standard_model') or model).lower().strip()
    provider = (spec.get('options') or {}).get('provider-name') or obj.get('name') or ''
    tid_short = (task.get('id') or '')[:8]

    bl_by_ds = {row['dataset_id']: row.get('scores') or {} for row in (baseline_rows or [])}

    total_ds = len(eval_results)
    ok_ds = sum(1 for r in eval_results if r.get('success'))
    total_samples = sum(int(r.get('num_samples') or 0) for r in eval_results)
    total_skipped = sum(int(r.get('skipped_count') or 0) for r in eval_results)

    norm_scores = []
    gaps = []
    rows_html = []
    for r in eval_results:
        ds_id = r.get('dataset') or ''
        ds_name = _DATASET_LABELS.get(ds_id, ds_id)
        raw_score = r.get('score')
        sc = None
        if raw_score is not None:
            try:
                sc = float(raw_score)
                if 0 <= sc <= 1:
                    sc *= 100.0
            except (TypeError, ValueError):
                sc = None
        if sc is not None and r.get('success'):
            norm_scores.append(sc)

        scores_map = bl_by_ds.get(ds_id) or {}
        exact_model = next((m for m in scores_map if m.lower().strip() == model_key), None)
        exact_cell = '<span class="muted">暂无同名基线</span>'
        if exact_model is not None and sc is not None:
            base_val = float(scores_map[exact_model])
            gap = sc - base_val
            gaps.append(gap)
            cls = 'delta-pos' if gap >= 0 else 'delta-neg'
            exact_cell = f'{base_val:.2f} <span class="{cls}">({gap:+.2f})</span>'
        elif exact_model is not None:
            exact_cell = f'{float(scores_map[exact_model]):.2f}'

        if scores_map:
            vals = [float(v) for v in scores_map.values()]
            range_txt = f'{min(vals):.2f} ~ {max(vals):.2f}'
            detail_rows = ''.join(
                f'<tr><td>{_esc(m)}</td><td>{float(v):.2f}</td></tr>'
                for m, v in sorted(scores_map.items(), key=lambda kv: kv[0].lower())
            )
            ref_cell = (
                f'<div><strong>{range_txt}</strong></div>'
                f'<details class="ref-details"><summary>{len(scores_map)} 个模型基线</summary>'
                f'<table><tbody>{detail_rows}</tbody></table></details>'
            )
        else:
            ref_cell = '<span class="muted">—</span>'

        status_badge = '<span class="badge ok">完成</span>' if r.get('success') else '<span class="badge bad">失败</span>'
        score_str = f'<strong>{sc:.2f}</strong>' if sc is not None else '<span class="muted">—</span>'
        rows_html.append(
            f'<tr>'
            f'<td><strong>{_esc(ds_name)}</strong><div class="muted" style="font-size:11px">{_esc(ds_id)}</div></td>'
            f'<td>{score_str}</td>'
            f'<td>{exact_cell}</td>'
            f'<td>{ref_cell}</td>'
            f'<td>{_fmt_num(r.get("num_samples"), digits=0)}</td>'
            f'<td>{_fmt_num(r.get("skipped_count", 0), digits=0)}</td>'
            f'<td>{status_badge}</td>'
            f'</tr>'
        )

    avg_score = sum(norm_scores) / len(norm_scores) if norm_scores else None
    avg_gap = sum(gaps) / len(gaps) if gaps else None
    all_ok = total_ds > 0 and ok_ds == total_ds and total_skipped == 0
    pill_cls = 'pass' if all_ok else ('warn' if ok_ds > 0 else 'fail')
    pill_txt = f'全部完成（{ok_ds}/{total_ds}）' if ok_ds == total_ds and total_ds > 0 else f'部分完成（{ok_ds}/{total_ds}）'
    if avg_score is not None:
        pill_txt += f' · 均分 {avg_score:.2f}'

    kpis = [
        ('数据集完成', f'{ok_ds} / {total_ds}', '全部通过' if ok_ds == total_ds else f'{total_ds - ok_ds} 个失败', 'ok' if ok_ds == total_ds else 'bad'),
        ('平均得分', f'{avg_score:.2f}' if avg_score is not None else '—', '百分制（仅计完成项）', 'accent'),
        ('同名基线均差', (f'{avg_gap:+.2f} 分' if avg_gap is not None else '—'), f'命中 {len(gaps)}/{total_ds} 个同名基线', 'ok' if (avg_gap is not None and avg_gap >= -2.0) else ('bad' if avg_gap is not None else '')),
        ('样本 / 跳过', f'{total_samples:,} / {total_skipped:,}', '跳过样本可点击“补跑失败样本”重测' if total_skipped else '无跳过样本', 'bad' if total_skipped else 'ok'),
    ]
    kpi_html = ''.join(
        f'<div class="kpi {cls}"><div class="lbl">{_esc(lbl)}</div><div class="val">{_esc(val)}</div><div class="sub">{_esc(sub)}</div></div>'
        for lbl, val, sub, cls in kpis
    )

    doc_title = f'精度评测报告_{model}_{tid_short}'.replace('/', '-')
    return (
        f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{_esc(doc_title)}</title><style>{_BASE_CSS}</style></head><body><main>'
        f'<header class="hero">'
        f'<div class="hero-top"><div class="hero-title"><h1>精度（效果）评测报告</h1>'
        f'<span class="run-meta">任务 {_esc(tid_short)} · 创建于 {_esc(_fmt_time(task.get("created")))}</span></div>'
        f'<div class="hero-actions"><span class="pill {pill_cls}">{_esc(pill_txt)}</span></div></div>'
        f'<div class="meta-bar">'
        f'<div><span>模型</span><strong>{_esc(model)}</strong></div>'
        f'<div><span>测试对象</span><strong>{_esc(obj.get("name") or provider or "—")}</strong></div>'
        + (f'<div><span>指定渠道</span><code>{_esc((spec.get("options") or {}).get("channel"))}</code></div>' if (spec.get('options') or {}).get('channel') else '') +
        f'<div><span>接口地址</span><code>{_esc(obj.get("url") or "—")}</code></div>'
        f'</div>'
        f'<div class="kpi-grid">{kpi_html}</div>'
        f'</header>'
        f'<section class="card"><h2>数据集评测明细</h2>'
        f'<div class="table-wrap"><table><thead><tr>'
        f'<th>数据集</th><th>实测得分</th><th>同名模型基线（差值）</th><th>参考基线范围</th><th>样本数</th><th>跳过</th><th>状态</th>'
        f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div>'
        f'<p class="muted" style="margin:10px 0 0;font-size:12px">本次参考 · {_esc(task.get("baseline_label") or "历史基线未知")}。差值按实测分数减去参考分数计算。</p>'
        f'</section>'
        f'{_config_section(task)}'
        f'<footer>由 Token-Vendor-Verifier 生成 · 离线自包含 HTML 报告，可在任意浏览器直接打开查看。</footer>'
        f'</main><button type="button" id="back-to-top" class="back-top" hidden title="返回顶部">↑</button>'
        f'<script>{_BASE_JS}</script></body></html>'
    )


def render_perf_report(task: dict, perf_results: list[dict]) -> str:
    """Render the Web comparison using the task snapshot or the requested recalculation."""
    spec = task.get('spec') or {}
    obj = task.get('object') or {}
    model = spec.get('model') or 'unknown'
    tid_short = (task.get('id') or '')[:8]

    reference = task.get('perf_reference') or {}
    reference_label = task.get('baseline_label') or reference.get('label') or '历史基线未知'
    no_comparison = reference.get('choice') == 'none'
    total_runs = len(perf_results)
    total_reqs = sum(int(r.get('Total Requests') or 0) for r in perf_results)
    ok_reqs = sum(int(r.get('Success Requests') or 0) for r in perf_results)
    overall_sr = (100.0 * ok_reqs / total_reqs) if total_reqs > 0 else 0.0

    adm_checked = [r.get('admission') for r in perf_results if (r.get('admission') or {}).get('matched')]
    adm_passed = sum(1 for a in adm_checked if a.get('pass') is True)
    adm_failed = sum(1 for a in adm_checked if a.get('pass') is False)
    adm_pending = sum(1 for a in adm_checked if a.get('pass') is None)
    all_success = total_reqs > 0 and ok_reqs == total_reqs

    incomplete = {'partial': '部分完成', 'early_stopped': '成功率阈值早停', 'failed': '执行失败',
                  'interrupted': '已中断', 'running': '执行中', 'queued': '尚未开始'}
    if task.get('status') in incomplete:
        pill_cls, pill_txt = 'warn', incomplete[task['status']] + ' · 仅展示已获取的结果'
    elif adm_failed > 0 or not all_success:
        pill_cls, pill_txt = 'fail', f'未完全达标（成功率 {overall_sr:.1f}%）'
    elif adm_checked and len(adm_checked) < total_runs:
        pill_cls, pill_txt = 'warn', '部分阶段缺少匹配参考值'
    elif adm_checked and adm_pending > 0:
        pill_cls, pill_txt = 'warn', f'待核对分位（已达标 {adm_passed}/{len(adm_checked)} 项）'
    elif adm_checked:
        pill_cls, pill_txt = 'pass', f'准入达标（{adm_passed}/{len(adm_checked)} 项）'
    else:
        pill_cls, pill_txt = 'pass', f'压测完成（成功率 {overall_sr:.1f}%）'

    summary_rows = []
    detail_cards = []
    for idx, r in enumerate(perf_results, 1):
        r = {**r, **(r.get('averages') or {})}
        bucket = r.get('bucket') or '—'
        conc = r.get('Concurrency', '—')
        tot = int(r.get('Total Requests') or 0)
        ok = int(r.get('Success Requests') or 0)
        sr = (100.0 * ok / tot) if tot > 0 else 0.0
        adm = r.get('admission') or {}
        sp = r.get('stream_percentiles') or {}

        if adm.get('matched'):
            adm_badge = '<span class="badge ok">达标</span>' if adm.get('pass') is True else ('<span class="badge bad">不达标</span>' if adm.get('pass') is False else '<span class="badge warn">待核对</span>')
        elif adm.get('success_pass') is False:
            adm_badge = '<span class="badge bad">成功率 &lt; 100%</span>'
        else:
            adm_badge = '<span class="muted">' + ('不比较' if no_comparison else '未匹配') + '</span>'

        summary_rows.append(
            f'<tr>'
            f'<td><strong>{_esc(bucket)}</strong></td>'
            f'<td>{_esc(conc)}</td>'
            f'<td>{ok}/{tot} ({sr:.1f}%)</td>'
            f'<td>{_fmt_num(r.get("TTFT (ms)"), 2, "ms", reject_neg=True)}</td>'
            f'<td>{_fmt_num(r.get("TPOT (ms)"), 2, "ms", reject_neg=True)}</td>'
            f'<td>{_fmt_num(r.get("单流 TPS (tok/s)"), 2, "tok/s", reject_neg=True)}</td>'
            f'<td>{_fmt_num(r.get("Output Throughput (tok/s)"), 2, "tok/s", reject_neg=True)}</td>'
            f'<td>{_fmt_num(sp.get("P50 Rate (t/s)"), 1, "t/s")}</td>'
            f'<td>{_fmt_num(sp.get("P5 Rate (t/s)"), 1, "t/s")}</td>'
            f'<td>{_fmt_num(sp.get("P50 TTFT (s)"), 2, "s")}</td>'
            f'<td>{_fmt_num(sp.get("P95 TTFT (s)"), 2, "s")}</td>'
            f'<td>{adm_badge}</td>'
            f'</tr>'
        )

        adm_html = ''
        if adm.get('matched') and adm.get('metrics'):
            m_row_parts = []
            for m in adm['metrics']:
                ratio = m.get('ratio')
                ratio_txt = f'{ratio * 100:.1f}%' if ratio is not None else '—'
                pass_badge = '<span class="badge ok">达标</span>' if m.get('pass') else '<span class="badge bad">不达标</span>'
                m_row_parts.append(
                    f'<tr><td>{_esc(m.get("name"))}</td>'
                    f'<td>{_fmt_num(m.get("measured"), 2 if m.get("unit") == "s" else 1, m.get("unit", ""))}</td>'
                    f'<td>{_fmt_num(m.get("baseline"), 2 if m.get("unit") == "s" else 1, m.get("unit", ""))}</td>'
                    f'<td>{ratio_txt}</td>'
                    f'<td>{pass_badge}</td></tr>'
                )
            m_rows = ''.join(m_row_parts)
            exact_stage = f'{bucket}·并发{conc}' in reference.get('perf', {})
            scope = '同档位、同并发' if exact_stage else ' · '.join(
                str(v) for v in (adm.get('model_key'), adm.get('band_label')) if v)
            adm_html = (
                f'<div class="table-wrap" style="margin-top:10px"><table>'
                f'<thead><tr><th>准入指标（{_esc(scope)}）</th><th>实测值</th><th>参考值</th><th>达标比</th><th>结论</th></tr></thead>'
                f'<tbody>{m_rows}</tbody></table></div>'
            )

        metric_groups = [
            ('平均值', ['TTFT (ms)', 'TPOT (ms)', '单流 TPS (tok/s)', 'ITL (ms)', 'Avg Latency (s)', 'First-Turn TTFT (ms)']),
            ('吞吐指标', ['Req Throughput (req/s)', 'Output Throughput (tok/s)', 'Input Throughput (tok/s)', 'Total Throughput (tok/s)']),
            ('请求与 Token', ['Total Requests', 'Success Requests', 'Failed Requests', 'Avg Input Tokens', 'Avg Output Tokens', 'KV Cache Hit Rate (%)']),
        ]
        boxes = []
        for gtitle, keys in metric_groups:
            entries = [k for k in keys if r.get(k) is not None]
            if not entries:
                continue
            rows_m = ''.join(
                f'<div class="metric-row"><span class="muted">{_esc(k)}</span><strong>{_fmt_num(r.get(k), 4, reject_neg=k not in {"KV Cache Hit Rate (%)"})}</strong></div>'
                for k in entries
            )
            boxes.append(f'<div class="metric-box"><h4>{_esc(gtitle)}</h4>{rows_m}</div>')

        detail_cards.append(
            f'<section class="card"><h3>压测 #{idx} · {_esc(bucket)} · 并发 {_esc(conc)} {adm_badge}</h3>'
            f'{adm_html}<div class="metric-cols">{"".join(boxes)}</div></section>'
        )

    admission_kpi = ('准入对照', '不比较' if no_comparison else '未匹配',
                     '仅记录实测结果' if no_comparison else '缺少匹配的四项参考值', '')
    if adm_checked:
        admission_kpi = ('准入对照', f'{adm_passed} / {len(adm_checked)}',
                         f'共 {total_runs} 个阶段，已匹配 {len(adm_checked)} 个，显示达标数 / 匹配数',
                         'bad' if adm_failed else ('ok' if adm_passed == total_runs else ''))
    kpis = [
        ('压测档位/并发点', f'{total_runs} 组', '已采集完整摘要', 'accent'),
        ('总体成功率', f'{overall_sr:.2f}%', f'{ok_reqs:,} / {total_reqs:,} 请求成功', 'ok' if all_success else 'bad'),
        admission_kpi,
    ]
    kpi_html = ''.join(
        f'<div class="kpi {cls}"><div class="lbl">{_esc(lbl)}</div><div class="val">{_esc(val)}</div><div class="sub">{_esc(sub)}</div></div>'
        for lbl, val, sub, cls in kpis
    )

    stage_labels = {'completed':'完成','early_stopped':'早停未运行','not_run':'未运行',
                    'failed':'失败','running':'未结束','incomplete':'请求不足'}
    stage_info = ''.join(
        f'<li>{_esc(s["bucket"])} · 并发 {_esc(s["parallel"])} · {_esc(stage_labels.get(s["state"], s["state"]))}'
        f' · 计划 {_esc(s["planned"])} / 实际 {_esc(s.get("actual", "—"))} / 成功 {_esc(s.get("success", "—"))}</li>'
        for s in task.get('perf_stages', []))
    if stage_info:
        stage_info = '<section class="card"><h3>压测阶段</h3><ul>' + stage_info + '</ul></section>'
    doc_title = f'性能测试报告_{model}_{tid_short}'.replace('/', '-')
    return (
        f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{_esc(doc_title)}</title><style>{_BASE_CSS}</style></head><body><main>'
        f'<header class="hero">'
        f'<div class="hero-top"><div class="hero-title"><h1>性能测试报告</h1>'
        f'<span class="run-meta">任务 {_esc(tid_short)} · 创建于 {_esc(_fmt_time(task.get("created")))}</span></div>'
        f'<div class="hero-actions"><span class="pill {pill_cls}">{_esc(pill_txt)}</span></div></div>'
        f'<div class="meta-bar">'
        f'<div><span>模型</span><strong>{_esc(model)}</strong></div>'
        f'<div><span>测试对象</span><strong>{_esc(obj.get("name") or "—")}</strong></div>'
        + (f'<div><span>指定渠道</span><code>{_esc((spec.get("options") or {}).get("channel"))}</code></div>' if (spec.get('options') or {}).get('channel') else '') +
        f'<div><span>接口地址</span><code>{_esc(obj.get("url") or "—")}</code></div>'
        f'</div>'
        f'<div class="meta-bar"><div><span>Web 参考基线</span><strong>{_esc(reference_label)}</strong></div></div>'
        f'<span class="run-meta">原始 Excel 和压测附件沿用框架当时的准入表，结论可能与本报告不同。</span>'
        f'<div class="kpi-grid">{kpi_html}</div>'
        f'</header>{stage_info}'
        f'<section class="card"><h2>并发梯度汇总</h2>'
        f'<div class="table-wrap"><table><thead><tr>'
        f'<th>档位</th><th>并发</th><th>成功率</th><th>平均 TTFT</th><th>平均 TPOT</th><th>平均单流 TPS</th><th>输出吞吐</th>'
        f'<th>P50 Rate</th><th>P5 Rate</th><th>P50 TTFT</th><th>P95 TTFT</th><th>准入</th>'
        f'</tr></thead><tbody>{"".join(summary_rows)}</tbody></table></div></section>'
        f'{"".join(detail_cards)}'
        f'{_config_section(task)}'
        f'<footer>由 Token-Vendor-Verifier 生成 · 离线自包含 HTML 报告。</footer>'
        f'</main><button type="button" id="back-to-top" class="back-top" hidden title="返回顶部">↑</button>'
        f'<script>{_BASE_JS}</script></body></html>'
    )
