"""Offline Chrome regression for independent performance tests and legacy reports."""
from contextlib import contextmanager
import json
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.tests.test_versioned_baselines import console, submit


@contextmanager
def _perf_page(console, post_task):
    client, _, obj = console
    errors = []

    def intercept(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver':
            errors.append(url.netloc)
            return route.abort()
        if req.method == 'POST' and url.path == '/api/environment/readiness':
            return route.fulfill(json={'environment': True, 'data': True})
        if req.method == 'POST' and url.path == '/api/tasks':
            return post_task(route, req.post_data_json)
        # No independent run may require a baseline probe or a model request.
        if req.method != 'GET':
            errors.append((req.method, url.path))
            return route.abort()
        res = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        route.fulfill(status=res.status_code, body=res.content, content_type=res.headers['content-type'])

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*', intercept)
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('dialog', lambda d: (errors.append(d.message), d.dismiss()))
        page.goto('http://testserver/')
        page.click('.th-stages [data-stage="2"]')
        page.click('[data-mode="perf"]')
        page.click('#th-test-object-btn')
        page.click(f'#th-test-object-menu [data-dropdown-value="{obj}"]')
        try:
            yield page
        finally:
            browser.close()
    assert not errors, errors


def test_independent_perf_skips_coverage_and_keeps_legacy_report(console):
    client, _, _ = console
    task = submit(console, mode='perf')
    source = client.post('/api/baselines/import', json={
        'kind': 'vendor_test', 'task_id': task, 'standard_model': 'glm-5.4',
    })
    assert source.status_code == 200, source.text
    series = source.json()['series']
    measured_task = submit(console, mode='perf', baseline='perf_measured', baseline_model=series)
    submitted = []

    def reject(route, body):
        submitted.append(body)
        route.fulfill(status=409, json={'detail': '已拦截测试请求'})

    with _perf_page(console, reject) as page:
        page.fill('#th-model', 'glm-5.4')
        page.click('#th-perf-command-btn')
        page.click('[data-dropdown-value="bench-all"]')
        page.fill('#th-buckets', '32k 32k')
        page.fill('#th-ladder', '1 8')
        expect(page.locator('#pf-coverage, #reference-picker')).to_have_count(0)
        expect(page.locator('#th-selection-summary')).to_contain_text('共 2 个阶段')
        page.click('#web-start')
        expect(page.locator('#web-error')).to_contain_text('已拦截测试请求')
        assert len(submitted) == 1 and submitted[0]['independent']
        assert 'baseline' not in submitted[0]
        page.click('[data-mode="eval"]')
        expect(page.locator('#reference-picker')).to_have_count(0)
        page.click('.th-stages [data-stage="3"]')
        page.click('[data-history-tab="perf"]')
        page.click(f'[data-view-task="{measured_task}"]')
        results = page.locator('#web-task-results')
        expect(results).to_contain_text('供应商实测')
        expect(results).to_contain_text('同档位、同并发')
        expect(results).not_to_contain_text('原厂基准')
        page.click('[data-task-tab="reports"]')
        expect(page.locator('#web-artifacts')).to_contain_text('框架准入表')
        page.click('.th-stages [data-stage="3"]')
        page.click(f'[data-replay-task="{measured_task}"]')
        page.fill('#th-parallel', '1')
        expect(page.locator('#pf-coverage, #reference-picker')).to_have_count(0)


def test_independent_perf_tokenizer_memory_and_measurements(console):
    client, store, _ = console
    submitted = []

    def create(route, body):
        submitted.append(body)
        if len(submitted) == 1:
            return route.fulfill(status=409, json={'detail': '模拟提交失败'})
        # The console fixture disables workers. Attach local results to the real
        # newly created task so its next GET exercises the full report path.
        response = client.post('/api/tasks', json=body)
        assert response.status_code == 201, response.text
        tid = response.json()['id']
        folder = store.directory / 'tasks' / tid / 'artifacts/perf/perf-32k-20261217-1200/model/parallel_1_number_4'
        folder.mkdir(parents=True)
        (folder / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests': 4, 'Success Requests': 3, 'Concurrency': 1,
            'TTFT (ms)': 620, 'TPOT (ms)': 21, 'Output Throughput (tok/s)': 145,
        }))
        (folder / 'benchmark_stream_stats.json').write_text(json.dumps({
            'total': 4, 'success': 3, 'rate_mean': 52.1, 'ttft_p95': 1.6,
        }))
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))
        route.fulfill(status=201, json=response.json())

    with _perf_page(console, create) as page:
        model = page.locator('#th-model')
        standard = page.locator('#th-standard-model')
        tokenizer = page.locator('#th-tokenizer')
        model.fill('endpoint-alpha')
        standard.fill('example-a')
        page.click('#th-bucket-btn')
        page.click('#th-bucket-menu [data-dropdown-value="32k"]')
        page.fill('#th-number', '4')
        page.fill('#th-parallel', '1')
        expect(tokenizer).to_be_visible()
        expect(page.locator('#th-tokenizer-rule')).to_contain_text('手动指定')
        page.click('#web-start')
        expect(page.locator('#web-error')).to_contain_text('指定 Tokenizer')
        assert not submitted

        tokenizer.fill('fixture/rejected')
        page.click('#web-start')
        expect(page.locator('#web-error')).to_contain_text('模拟提交失败')
        standard.fill('example-b')
        standard.fill('example-a')
        expect(tokenizer).to_have_value('')
        tokenizer.fill('fixture/accepted')
        page.click('#web-start')
        results = page.locator('#web-task-results')
        measured = results.locator('#task-measurement')
        expect(measured).to_be_visible()
        assert len(submitted) == 2 and submitted[-1]['independent']
        assert submitted[-1]['standard_model'] == 'example-a'
        assert submitted[-1]['options']['tokenizer'] == 'fixture/accepted'
        expect(measured.get_by_role('button', name='平均值')).to_have_attribute('aria-pressed', 'true')
        expect(measured).to_contain_text('620.00')
        expect(measured).to_contain_text('52.10')
        expect(measured.get_by_role('table', name='请求统计').locator('tbody td')).to_have_text(
            ['4', '4', '3', '75.00%'])
        measured.get_by_role('button', name='P95').click()
        expect(measured).to_contain_text('1600.00')
        expect(measured).to_contain_text('145.00')
        for term in ('准入', '判定', '原厂基准', '建议复测'):
            expect(results).not_to_contain_text(term)
        page.click('[data-task-tab="config"]')
        expect(page.locator('#web-task-config')).to_contain_text('fixture/accepted')

        # Re-open the form after a reload and change the request alias. Only
        # the standard model determines which manual tokenizer is restored.
        page.reload()
        page.click('.th-stages [data-stage="2"]')
        page.click('[data-mode="perf"]')
        model.fill('endpoint-beta')
        standard.fill('example-b')
        expect(tokenizer).to_have_value('')
        standard.fill('example-a')
        expect(tokenizer).to_have_value('fixture/accepted')
        standard.fill('glm-5.4')
        expect(tokenizer).to_have_value('')
        expect(page.locator('#th-tokenizer-rule')).to_contain_text('zai-org/GLM-4.6')
