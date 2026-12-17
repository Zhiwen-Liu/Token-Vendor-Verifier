"""Web reports must name the selected reference, including historical and skipped ones."""
from web.task_report import render_perf_report


def stage(*, matched=True):
    admission = {'matched': matched, 'pass': True if matched else None,
                 'model_key': 'glm-5.4', 'band_label': '≤128K',
                 'metrics': [{'name': 'P50 Rate (t/s)', 'measured': 101, 'unit': 't/s',
                              'baseline': 100, 'ratio': 1.01, 'pass': True}] if matched else []}
    return {'bucket': '1k', 'Concurrency': 1 if matched else 8, 'Total Requests': 10,
            'Success Requests': 10, 'admission': admission}


def test_perf_report_identifies_exact_stage_and_partial_coverage():
    task = {'baseline_label': '供应商实测 · A <test> · 渠道 2',
            'perf_reference': {'choice': 'perf_measured', 'perf': {'1k·并发1': {'P50 Rate (t/s)': 100}}}}
    html = render_perf_report(task, [stage(), stage(matched=False)])
    assert 'Web 参考基线' in html and '供应商实测 · A &lt;test&gt; · 渠道 2' in html
    assert '<test>' not in html and '原厂基准' not in html
    assert '同档位、同并发' in html and '≤128K' not in html
    assert '部分阶段缺少匹配参考值' in html and '未匹配' in html
    assert '原始 Excel 和压测附件' in html


def test_perf_report_distinguishes_upstream_recalculation_and_opt_out():
    task = {'baseline_label': '离线重算 · 腾讯上游参考 · 2026-12-16',
            'baseline_ref': {'choice': 'none'}, 'perf_reference': {'choice': 'latest'}}
    html = render_perf_report(task, [stage()])
    assert '离线重算 · 腾讯上游参考' in html and 'glm-5.4 · ≤128K' in html
    assert '同档位、同并发' not in html and '不比较' not in html
    html = render_perf_report({'perf_reference': {'choice': 'none', 'label': '不比较'}},
                              [stage(matched=False)])
    assert '不比较' in html and '仅记录实测结果' in html and '未匹配' not in html
