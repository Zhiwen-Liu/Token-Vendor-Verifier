"""Run the comparison UI against a fixture-only TestClient; never contact a provider."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web import interface_archives
from web.tests.test_compare_consistency import inputs, pair
from web.tests.test_compare_eval import _publish
from web.tests.test_perf_measurements import _stage
from web.tests.test_review_regressions import BASIC, STREAM, record
from web.tests.test_versioned_baselines import console, submit


def seed(console):
    client, store, _ = console
    batches = []
    for idx, (provider, channel, score) in enumerate([
        ('智谱原厂', '', .8820), ('供应商 A', '01', .8615),
        ('供应商 A', '01', .8710), ('供应商 B', '02', .8670),
        ('供应商 A', '02', .8785), ('供应商 A', '01', .8855),
    ]):
        tid = submit(console)
        batches.append(tid)
        task = store.task(tid)
        spec = dict(task['spec'], datasets=['mmlu_pro', 'hle'],
                    options={'provider-name': provider, 'channel': channel,
                             'judge-model': 'judge-2' if provider.endswith('B') else 'judge-1'})
        store.task_update(tid, spec=spec)
        store.execute("UPDATE tasks SET created=? WHERE id=?", (f'2026-12-{13+idx}T08:24:00+00:00', tid))
        _publish(store, tid,
                 dict(dataset='mmlu_pro', score=score, num_samples=100, skipped_count=0, success=True),
                 dict(dataset='hle', score=.43, num_samples=100, skipped_count=0, success=True))
        if idx == 0:
            result = client.post('/api/baselines/import', json={'task_id':tid, 'kind':'official_test',
                                                                'model':'glm-5.4 · 智谱原厂'})
            assert result.status_code == 200, result.text

    for idx, name in enumerate(('供应商 A','供应商 B')):
        tid = submit(console, mode='perf')
        spec = store.task(tid)['spec']
        spec['options']['provider-name'] = name
        store.task_update(tid, spec=spec)
        folder = _stage(store,tid,1)
        (folder / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests':4,'Success Requests':4,'Concurrency':1,
            'TTFT (ms)':2350,'TPOT (ms)':10.5,'ITL (ms)':18.5,'Avg Latency (s)':8.75,
            'Output Throughput (tok/s)':82-idx,'Total Throughput (tok/s)':356}))
        (folder / 'benchmark_stream_stats.json').write_text(json.dumps(dict(
            total=4, success=4, ttft_p95=4, ttft_p99=5, rate_mean=105.75 if not idx else None,
            rate_p95=112, rate_p99=122, itl_p99=.021)))
        (folder / 'benchmark_percentile.json').write_text(json.dumps([
            {'Percentiles':'95%', 'TPOT (ms)':12}, {'Percentiles':'99%', 'TPOT (ms)':14}]))
        if not idx:
            _stage(store,tid,8)
    ref, vendor = inputs(console[:2])
    pair(store,ref,vendor)
    full, _ = record(console[:2], 'gamma', cases=(BASIC, STREAM))
    other = interface_archives.import_from_task(
        store, full['id'], name='全量供应商', source_kind='vendor', standard_model='alpha')['archive']
    pair(store,ref,other)
    return batches


def test_comparison_workspace(console):
    client, store, _ = console
    original, earliest, old, other, second, latest = seed(console)
    before = store.db.total_changes
    errors = []
    conflicts = []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver' or not (req.method == 'GET' or (
                req.method == 'POST' and url.path.startswith('/api/comparisons/'))):
            errors.append((req.method, req.url))
            return route.abort()
        response = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        if response.status_code == 409 and url.path == '/api/comparisons/eval':
            conflicts.append(req.post_data_json['ids'])
        elif response.status_code >= 400:
            errors.append((url.path, response.status_code, response.text[:200]))
        route.fulfill(status=response.status_code, body=response.content, content_type=response.headers['content-type'])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*',serve)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        loc = page.locator
        host = loc('#web-comparison')
        table = host.locator('.cmp-table')
        checkbox = lambda tid: host.locator('[data-batch="'+tid+'"]')

        def layout(name):
            for width in (1366, 390, 320):
                page.set_viewport_size(dict(width=width, height=950))
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                assert host.evaluate('n=>n.scrollWidth<=n.clientWidth'), (name,width)
                assert host.locator('select').first.evaluate('n => n.clientWidth > 116')
                if name == 'perf':
                    bounds = host.locator('.cmp-segments button').evaluate_all(
                        'els => els.map(b => [b.offsetTop, b.scrollWidth, b.clientWidth])')
                    assert len(bounds) == 5 and all(
                        y == bounds[0][0] and w <= available for y,w,available in bounds), (width,bounds)
                if dest := os.environ.get('TVV_CMP_SCREENSHOTS'):
                    host.screenshot(path=Path(dest) / f'{name}-{width}.png')
            page.set_viewport_size(dict(width=1366,height=950))

        page.goto('http://testserver/')
        page.click('[data-stage="3"]')
        page.click('[data-history-tab="eval"]')
        assert page.evaluate("localStorage.getItem('tvv-test-form')") is None
        page.click('#cmp-by-provider')
        expect(checkbox(latest)).to_be_visible()
        expect(checkbox(second)).to_be_visible()
        expect(checkbox(old)).to_have_count(0)
        fold = host.get_by_role('button',name='另 2 批', exact=False)
        fold.click()
        checkbox(old).check()
        host.get_by_text('收起未选', exact=False).click()
        expect(checkbox(earliest)).to_have_count(0)
        expect(checkbox(old)).to_be_checked()
        expect(checkbox(latest)).not_to_be_checked()
        checkbox(latest).check()
        checkbox(other).check()
        layout('selection')
        host.get_by_text('开始对比').click()
        expect(table.locator('tbody tr')).to_have_count(4)
        expect(table).to_contain_text('+0.35')
        expect(table).to_contain_text('−1.10')
        expect(table).to_contain_text('裁判不同')
        layout('eval')
        table.get_by_text('88.55%').click()
        expect(host.locator('.cmp-info')).to_be_visible()
        table.locator('[data-focus="report-'+old+'"]').click()
        expect(loc('#cmp-resume')).to_be_visible()
        page.click('#cmp-resume')
        expect(host.locator('.cmp-info')).to_be_visible()
        host.get_by_text('调整批次').click()
        expect(checkbox(old)).to_be_checked()
        checkbox(old).click()  # removing the only pinned row also removes its checkbox
        expect(checkbox(old)).to_have_count(0)
        host.get_by_text('取消调整',exact=False).click()
        expect(table.locator('tbody tr')).to_have_count(4)
        host.get_by_label('对照',exact=True).select_option(old)
        expect(table).to_contain_text('+1.45')
        host.get_by_label('对照',exact=True).select_option('')
        expect(table.locator('.cmp-reference')).to_have_count(0)
        host.get_by_text('选择数据集',exact=False).first.click()
        host.get_by_label('HLE',exact=True).uncheck()
        expect(table.locator('thead th')).to_have_count(2)
        page.keyboard.press('Escape')
        expect(host.locator('.cmp-options')).to_have_count(0)
        upstream = host.locator('option[value^="upstream:"]').get_attribute('value')
        host.get_by_label('对照',exact=True).select_option(upstream)
        expect(table).to_contain_text('腾讯上游参考')
        expect(table.locator('thead th')).to_have_count(2)
        host.get_by_text('返回历史',exact=False).click()

        loc('[data-view-task="'+old+'"]').click()
        page.click('#cmp-task')
        expect(checkbox(old)).to_be_disabled()
        checkbox(latest).check()
        # Simulate an artifact changing in another session. A retry must
        # explicitly reload the catalog and never submit a replacement on its own.
        _publish(store, latest, dict(dataset='mmlu_pro', score=.899, num_samples=100,
                                     skipped_count=0, success=True))
        host.get_by_text('开始对比').click()
        expect(host.get_by_role('alert')).to_contain_text('已变化')
        assert conflicts == [[original, old, latest]]
        host.get_by_text('重新加载并选择').click()
        expect(checkbox(old)).to_be_disabled()
        expect(checkbox(latest)).not_to_be_checked()
        checkbox(latest).check()
        host.get_by_text('开始对比').click()
        expect(table).to_contain_text('89.90%')
        host.get_by_text('返回原报告',exact=False).click()
        expect(loc('#web-task-meta')).to_contain_text(old[:8])
        page.click('[data-stage="3"]')
        page.click('[data-history-tab="perf"]')
        for row in loc('#web-history-rows [data-compare-task]').all():
            row.check()
        page.click('#cmp-selected')
        levels = host.get_by_role('group',name='统计口径')
        expect(levels.get_by_role('button',name='平均值')).to_have_attribute('aria-pressed','true')
        a = table.locator('tbody tr',has_text='供应商 A').locator('td')
        b = table.locator('tbody tr',has_text='供应商 B').locator('td')
        expect(a).to_have_text(['2.35','10.50','105.75','82.00'])
        expect(b).to_have_text(['2.35','10.50','未记录','81.00'])
        levels.get_by_role('button',name='P95').click()
        expect(b).to_have_text(['4.00','12.00','112.00','81.00'])
        levels.get_by_role('button',name='P99').click()
        expect(a).to_have_text(['5.00','14.00','122.00','82.00'])
        host.get_by_text('选择指标',exact=False).first.click()
        host.get_by_label('ITL',exact=True).check()
        host.get_by_label('端到端延迟',exact=True).check()
        host.get_by_label('成功率',exact=True).check()
        expect(table).to_contain_text('21.00')
        levels.get_by_role('button',name='平均值').click()
        expect(a).to_have_text(['2.35','10.50','105.75','82.00','18.50','8.75','100.00%'])
        layout('perf')
        levels.get_by_role('button',name='P99').click()
        expect(a).to_have_text(['5.00','14.00','122.00','82.00','21.00','未记录','100.00%'])
        host.get_by_label('压测场景').select_option('32k:8')
        expect(table).to_contain_text('未测')
        expect(table).to_contain_text('P99')
        expect(table).to_contain_text('ITL')
        host.get_by_text('返回历史',exact=False).click()

        page.click('[data-history-tab="consistency"]')
        for row in loc('#web-history-rows [data-compare-task]').all():
            row.check()
        page.click('#cmp-selected')
        expect(table.locator('thead th')).to_have_count(3)
        expect(table).to_contain_text('未测')
        table.locator('[data-verdict="A"]').first.click()
        expect(table.locator('.cmp-info')).to_be_visible()
        layout('consistency')
        host.get_by_label('仅看差异').uncheck()
        expect(table.locator('th[scope=row]')).to_have_count(2)
        host.get_by_label('接口协议筛选').select_option('openai')
        expect(table).to_contain_text('Chat Completions')
        host.get_by_text('返回历史',exact=False).click()
        page.click('#cmp-clear')
        loc('#web-history-rows [data-compare-task]').first.check()
        page.click('#cmp-selected')
        expect(host).to_contain_text('均与原厂一致')
        host.get_by_label('仅看差异').uncheck()
        expect(table.locator('th[scope=row]')).to_have_count(2)
        host.get_by_text('返回历史',exact=False).click()
        page.click('#cmp-clear')
        page.click('#cmp-by-provider')
        vendor = host.get_by_role('group',name='beta',exact=True)
        expect(host).not_to_contain_text('默认渠道')
        vendor.locator('.cmp-fold').click()
        vendor.locator('[data-batch^="archive:"]').check()
        host.get_by_text('开始对比').click()
        expect(table.locator('thead')).to_contain_text('供应商 · 当前版')
        table.locator('[data-verdict="A"]').first.click()
        expect(host.locator('.cmp-info')).to_contain_text('供应商 · 当前版')
        assert page.evaluate("localStorage.getItem('tvv-test-form')") is None
        browser.close()
    assert not errors
    assert len(conflicts) == 1
    assert before == store.db.total_changes
