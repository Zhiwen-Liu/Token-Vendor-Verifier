"""Run the comparison UI against a fixture-only TestClient; never contact a provider."""
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tvv.consistency.runner import execute
from web import interface_archives
from web.tests.retest_browser import _complete_interface
from web.tests.test_assessment_logic import _run
from web.tests.test_compare_consistency import inputs, pair
from web.tests.test_compare_eval import _publish
from web.tests.test_interface import transport
from web.tests.test_perf_measurements import _stage
from web.tests.test_retest_interface import _pair as direct_pair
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
            rate_p5=43+idx*2, rate_p95=112, rate_p99=122, itl_p99=.021)))
        (folder / 'benchmark_percentile.json').write_text(json.dumps([
            {'Percentiles':'95%', 'TPOT (ms)':12}, {'Percentiles':'99%', 'TPOT (ms)':14}]))
        if not idx:
            _stage(store,tid,8)
    return batches


def _vendor_record(console, model):
    client, store, obj = console
    response = client.post('/api/tasks', json=dict(
        mode='consistency', object_id=obj, model=model, case_ids=[BASIC],
        options={'operation': 'record', 'profile': 'zhipu', 'provider-name': '供应商乙',
                 'archive-name': '供应商乙 ' + model, 'archive-source-kind': 'vendor'}))
    assert response.status_code == 201, response.text
    task = response.json()
    dest = store.directory / 'tasks' / task['id'] / 'artifacts/consistency'
    mock = transport(mutate=lambda d: d['choices'][0]['message'].pop('role'))
    asyncio.run(execute(task['spec'], task['object']['url'], '', dest, transport=mock))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task['id'],))
    interface_archives.sync_from_task_if_configured(store, store.task(task['id']))
    return task['id']


def _seed_interface(console):
    client, store, _ = console
    ref, vendor = inputs(console[:2])
    offline = pair(store, ref, vendor)
    direct = direct_pair(console[:2])
    endpoint = f"/api/tasks/{direct['id']}/retest"
    preview = client.get(endpoint).json()
    response = client.post(endpoint, json=dict(ids=[BASIC], revision=preview['revision']))
    assert response.status_code == 201, response.text
    child = response.json()
    _complete_interface(store, child)
    official, _ = record(console[:2], 'alpha', '流式原厂', (STREAM,))
    return dict(direct=direct['id'], child=child['id'], official=official['id'], offline=offline['id'],
                vendor=_vendor_record(console, 'alpha'), other=_vendor_record(console, 'gamma'))


def _check_interface(page, layout, *, direct, child, official, offline, vendor, other):
    loc = page.locator
    host = loc('#web-comparison')
    history = loc('#web-history-rows')
    selected = loc('#cmp-selected')
    def pick(tid):
        return history.locator(f'[data-compare-task="{tid}"]')

    page.click('[data-history-tab="consistency"]')
    expect(pick(direct)).to_be_enabled()
    expect(loc('#cmp-by-provider')).to_be_hidden()
    for tid in (official, offline):
        expect(history.locator(f'[data-view-task="{tid}"]')).to_be_visible()
        expect(pick(tid)).to_have_count(0)
    expect(pick(other)).to_be_enabled()
    pick(direct).check()
    expect(pick(other)).to_be_disabled()
    expect(selected).to_be_disabled()
    loc('#web-history-search').fill(vendor)
    expect(pick(direct)).to_have_count(0)
    expect(loc('#cmp-hint')).to_contain_text('1 批未在当前列表显示')
    pick(vendor).check()
    expect(selected).to_be_enabled()
    loc('#web-history-search').clear()
    expect(pick(direct)).to_be_checked()
    page.click(f'[data-rt-toggle="{direct}"]')
    pick(child).check()
    selected.click()

    summary = host.get_by_role('table', name='对比总览')
    def batch(tid):
        return summary.locator(f'tr[data-batch-id="{tid}"]')

    table = host.get_by_role('table', name='接口差异矩阵')
    basic = table.locator(f'tr[data-case-id="{BASIC}"]')
    stream = table.locator(f'tr[data-case-id="{STREAM}"]')
    scope = host.get_by_label('展示范围')
    reference = host.get_by_label('原厂对照', exact=True)
    expect(summary.locator('tbody tr')).to_have_count(3)
    expect(batch(direct).locator('td')).to_have_text(['2 / 2', '1', '0', '1', '0'])
    expect(batch(child).locator('td')).to_have_text(['1 / 1', '1', '0', '0', '0'])
    expect(batch(child)).to_contain_text('复测')
    expect(batch(vendor).locator('td')).to_have_text(['1 / 1', '0', '1', '0', '0'])
    expect(reference.locator('option:checked')).to_contain_text('可比合计 4 项')
    expect(scope).to_have_value('diff')
    expect(table.locator('thead th')).to_have_count(4)
    expect(stream).to_have_count(0)
    for level in ('A', 'B', 'consistent'):
        expect(basic.locator(f'button[data-verdict="{level}"]')).to_have_count(1)
    layout('consistency-overview')

    # A summary count filters one run, keeping the other columns aligned.
    batch(vendor).locator('[data-summary="A"]').click()
    expect(scope).to_have_value('A')
    expect(basic.locator('td')).to_have_count(3)
    batch(direct).locator('[data-summary="B"]').click()
    expect(host.locator('[data-focus="api-remove"]')).to_contain_text('一般差异')
    basic.locator('button[data-verdict="B"]').click()
    detail = table.locator('.cmp-info')
    expect(detail).to_contain_text('本用例的字段差异')
    expect(detail.locator('details[open]')).to_have_count(0)
    detail.locator('summary', has_text='核对字段证据').click()
    expect(detail.locator('details[open]')).to_contain_text('prompt_tokens')
    layout('consistency')
    detail.get_by_role('button', name='查看原任务').click()
    expect(loc('#interface-report-frame')).to_have_attribute('data-task-id', direct)
    page.click('#cmp-resume')
    expect(detail.locator('details[open]')).to_be_visible()
    host.locator('[data-focus="api-remove"]').click()
    scope.select_option('all')
    expect(stream.get_by_text('未测', exact=True)).to_have_count(2)
    expect(stream.locator('button[data-verdict="consistent"]')).to_have_count(1)
    host.get_by_label('接口协议筛选').select_option('openai')
    search = host.get_by_label('搜索用例或字段')
    search.fill('响应角色')
    expect(basic).to_contain_text('Chat Completions')
    expect(stream).to_have_count(0)
    search.clear()
    scope.select_option('diff')

    # A narrower official snapshot leaves BASIC unverifiable, never a pass.
    narrow = reference.locator('option', has_text='流式原厂').first.get_attribute('value')
    previous = reference.input_value()
    pending = []
    page.route('**/api/comparisons/consistency', lambda route: pending.append(route), times=1)
    reference.select_option(narrow)
    expect(host.locator('.cmp-content')).to_have_attribute('aria-busy', 'true')
    expect(reference).to_have_value(previous)
    expect(batch(direct).locator('td')).to_have_text(['2 / 2', '1', '0', '1', '0'])
    expect(host.locator('[data-focus="adjust"]')).to_be_disabled()
    pending.pop().fallback()
    expect(batch(direct).locator('td')).to_have_text(['1 / 2', '1', '0', '0', '1'])
    expect(reference).to_have_value(narrow)
    expect(host.locator('[data-focus="adjust"]')).to_be_enabled()
    expect(batch(child).locator('td')).to_have_text(['0 / 1', '0', '0', '0', '1'])
    expect(table).to_have_count(0)
    host.get_by_role('button', name='查看全部用例').click()
    expect(basic.locator('button[data-verdict="inconclusive"]')).to_have_count(3)
    batch(child).locator('[data-summary="inconclusive"]').click()
    expect(scope).to_have_value('inconclusive')
    expect(stream).to_have_count(0)
    host.locator('[data-focus="api-remove"]').click()
    host.locator('[data-focus="adjust"]').click()
    expect(host.locator('[data-batch^="archive:"]')).to_have_count(0)
    expect(host.locator(f'[data-batch="{other}"]')).to_have_count(0)
    host.locator('#cmp-batch-search').fill(vendor)
    expect(host.locator(f'[data-batch="{child}"]')).to_be_hidden()
    host.locator(f'[data-batch="{vendor}"]').uncheck()
    host.locator('[data-focus="start"]').click()
    expect(summary.locator('tbody tr')).to_have_count(2)
    expect(reference).to_have_value(narrow)
    host.get_by_role('button', name='恢复自动推荐').click()
    expect(reference.locator('option:checked')).to_contain_text('可比合计 3 项')
    expect(batch(direct).locator('[data-summary="B"]')).to_have_text('1')
    expect(batch(child).locator('td')).to_have_text(['1 / 1', '1', '0', '0', '0'])
    host.get_by_text('返回历史', exact=False).click()
    expect(pick(vendor)).not_to_be_checked()
    expect(pick(direct)).to_be_checked()
    page.click('#cmp-clear')
    expect(pick(other)).to_be_enabled()
    expect(selected).to_be_disabled()

    # Starting from an individual report pins just that run.
    history.locator(f'[data-view-task="{direct}"]').click()
    page.click('#cmp-task')
    pinned = host.locator(f'[data-batch="{direct}"]')
    expect(pinned).to_be_checked()
    expect(pinned).to_be_disabled()
    expect(host.locator('[data-focus="start"]')).to_be_disabled()
    host.locator(f'[data-batch="{vendor}"]').check()
    host.locator('[data-focus="start"]').click()
    expect(summary.locator('tbody tr')).to_have_count(2)
    host.get_by_text('返回原报告', exact=False).click()
    expect(loc('#interface-report-frame')).to_have_attribute('data-task-id', direct)
    page.click('[data-stage="3"]')
    page.click('[data-history-tab="perf"]')
    expect(loc('#cmp-by-provider')).to_be_visible()


def test_comparison_workspace(console):
    client, store, _ = console
    original, earliest, old, other, second, latest = seed(console)
    # Two isolated single-scene runs can still show differences in settings
    # and values even when concurrency, sample count and warm-up change.
    extra = []
    for official, n, ok, parallel, ttft in ((False, 60, 59, 8, 620), (True, 500, 500, 1, 500)):
        tid = _run(console, 'perf', official=official, provider='原厂对照' if official else '供应商 C')
        extra.append(tid)
        folder = next((store.directory / 'tasks' / tid / 'artifacts').rglob('benchmark_summary.json')).parent
        (folder / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests': n, 'Success Requests': ok, 'Concurrency': parallel, 'TTFT (ms)': ttft}))
        folder.rename(folder.with_name(f'parallel_{parallel}_number_{n}'))
        execution = store.task(tid)['execution']
        execution['buckets']['32k']['warmup'] = 8 if official else 4
        store.task_update(tid, execution=execution)
    interface = _seed_interface(console)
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
                    assert len(bounds) == 6 and all(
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
        host.get_by_label('差值对照',exact=True).select_option(original)
        layout('selection')
        host.get_by_text('开始对比').click()
        expect(table.locator('tbody tr')).to_have_count(4)
        expect(table).to_contain_text('+0.35')
        expect(table).to_contain_text('−1.10')
        expect(host.locator('.cmp-config')).to_contain_text('裁判模型')
        expect(host.locator('.cmp-config')).to_contain_text('judge-2')
        expect(table).to_contain_text('0.00 个百分点')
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
        host.get_by_label('差值对照',exact=True).select_option(old)
        expect(table).to_contain_text('+1.45')
        host.get_by_label('差值对照',exact=True).select_option('')
        expect(table.locator('.cmp-reference')).to_have_count(0)
        host.get_by_text('选择数据集',exact=False).first.click()
        host.get_by_label('HLE',exact=True).uncheck()
        expect(table.locator('thead th')).to_have_count(2)
        page.keyboard.press('Escape')
        expect(host.locator('.cmp-options')).to_have_count(0)
        upstream = host.locator('option[value^="upstream:"]').get_attribute('value')
        host.get_by_label('差值对照',exact=True).select_option(upstream)
        expect(table).to_contain_text('腾讯上游参考')
        expect(table.locator('thead th')).to_have_count(2)
        host.get_by_text('返回历史',exact=False).click()

        loc('[data-view-task="'+old+'"]').click()
        page.click('#cmp-task')
        expect(checkbox(old)).to_be_disabled()
        checkbox(latest).check()
        host.get_by_label('差值对照',exact=True).select_option(original)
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
        for tid in extra:
            loc(f'[data-compare-task="{tid}"]').check()
        page.click('#cmp-selected')
        expect(host.get_by_label('差值对照',exact=True)).to_have_value(extra[1])
        expect(host.get_by_role('button', name='P5', exact=True)).to_have_count(0)
        expect(table).to_contain_text('+24.00%')
        expect(table).to_contain_text('并发 8')
        expect(table).to_contain_text('并发 1')
        expect(host.locator('.cmp-config')).to_contain_text('预热请求数')
        expect(host.locator('.cmp-config')).to_contain_text('计划请求数')
        expect(host.locator('[aria-label="请求统计"] tbody tr',has_text='供应商 C').locator('td')).to_have_text(
            ['60', '60', '59', '98.33%'])
        host.get_by_text('选择指标',exact=False).first.click()
        host.get_by_label('成功率',exact=True).check()
        expect(table).to_contain_text('−1.67 个百分点')
        host.get_by_text('返回历史',exact=False).click()
        page.click('#cmp-clear')
        for row in loc('#web-history-rows [data-compare-task]').all():
            if row.get_attribute('data-compare-task') not in extra:
                row.check()
        page.click('#cmp-selected')
        levels = host.get_by_role('group',name='统计口径')
        expect(levels.get_by_role('button',name='平均值')).to_have_attribute('aria-pressed','true')
        a = table.locator('tbody tr',has_text='供应商 A').locator('td')
        b = table.locator('tbody tr',has_text='供应商 B').locator('td')
        host.get_by_label('差值对照',exact=True).select_option(
            host.locator('option',has_text='供应商 A').first.get_attribute('value'))
        expect(table.locator('.cmp-reference')).to_contain_text('供应商 A')
        expect(b.last).to_contain_text('−1.22%')
        levels.get_by_role('button', name='P5', exact=True).click()
        expect(b.nth(2)).to_contain_text('+4.65%')
        levels.get_by_role('button',name='平均值').click()
        expect(host.locator('[aria-label="请求统计"]')).to_contain_text('成功请求')
        host.get_by_label('差值对照',exact=True).select_option('')
        expect(a).to_have_text(['2350.00','10.50','105.75','82.00'])
        expect(b).to_have_text(['2350.00','10.50','未留存','81.00'])
        levels.get_by_role('button',name='P95').click()
        expect(b).to_have_text(['4000.00','12.00','112.00','81.00'])
        levels.get_by_role('button',name='P99').click()
        expect(a).to_have_text(['5000.00','14.00','122.00','82.00'])
        host.get_by_text('选择指标',exact=False).first.click()
        host.get_by_label('ITL',exact=True).check()
        host.get_by_label('端到端延迟',exact=True).check()
        host.get_by_label('成功率',exact=True).check()
        expect(table).to_contain_text('21.00')
        levels.get_by_role('button',name='平均值').click()
        expect(a).to_have_text(['2350.00','10.50','105.75','82.00','18.50','8.75','100.00%'])
        layout('perf')
        levels.get_by_role('button',name='P99').click()
        expect(a).to_have_text(['5000.00','14.00','122.00','82.00','21.00','未留存','100.00%'])
        host.get_by_label('压测场景').select_option('32k:8')
        expect(table).to_contain_text('未测')
        expect(table).to_contain_text('P99')
        expect(table).to_contain_text('ITL')
        host.get_by_text('返回历史',exact=False).click()

        _check_interface(page, layout, **interface)
        assert page.evaluate("localStorage.getItem('tvv-test-form')") is None
        browser.close()
    assert not errors
    assert len(conflicts) == 1
    assert before == store.db.total_changes
