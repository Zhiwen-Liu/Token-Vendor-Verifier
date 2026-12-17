"""Optional Chrome regression for baseline matching. Uses the in-process test client only."""
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.tests.test_versioned_baselines import console, submit


def test_perf_coverage_before_spending_tokens(console):
    client, _, obj = console
    task = submit(console, mode='perf')
    source = client.post('/api/baselines/import', json={
        'kind': 'vendor_test', 'task_id': task, 'standard_model': 'glm-5.4',
    })
    assert source.status_code == 200, source.text
    series = source.json()['series']
    measured_task = submit(console, mode='perf', baseline='perf_measured', baseline_model=series)
    errors, checks, submitted, warnings = [], [], [], []

    def intercept(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver':
            errors.append(url.netloc)
            return route.abort()
        if req.method == 'POST' and url.path == '/api/environment/readiness':
            return route.fulfill(json={'environment': True, 'data': True})
        if req.method == 'POST' and url.path == '/api/tasks':
            submitted.append(req.post_data_json)
            return route.fulfill(status=409, json={'detail': '已拦截测试请求'})
        if req.method == 'POST' and url.path == '/api/perf-baselines/coverage':
            checks.append(req.post_data_json)
        elif req.method != 'GET':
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
        page.on('dialog', lambda d: (warnings.append(d.message), d.dismiss()))
        page.goto('http://testserver/')
        page.click('[data-mode="perf"]')
        page.click('#th-test-object-btn')
        page.click(f'#th-test-object-menu [data-dropdown-value="{obj}"]')
        page.fill('#th-model', 'glm-5.4')
        page.click('#th-perf-command-btn')
        page.click('[data-dropdown-value="bench-all"]')
        page.fill('#th-buckets', '32k 32k')
        page.fill('#th-ladder', '1 8')
        coverage = page.locator('#pf-coverage')
        expect(coverage).to_contain_text('2 / 2')
        expect(page.locator('#th-selection-summary')).to_contain_text('共 2 个阶段')
        page.select_option('#reference-picker', 'perf_measured')
        page.select_option('#reference-custom', series)
        expect(coverage).to_contain_text('1 / 2')
        coverage.locator('summary').click()
        expect(coverage).to_contain_text('32k · 并发 8')
        assert checks[-1]['baseline_model'] == series
        page.click('#web-start')
        expect(page.locator('#web-start')).to_be_enabled()
        assert len(warnings) == 1 and '不会自动切换参考' in warnings[0]
        assert not submitted
        count = len(checks)
        page.select_option('#reference-picker', 'none')
        expect(coverage).to_contain_text('不判定准入')
        page.click('#web-start')
        expect(page.locator('#web-error')).to_contain_text('已拦截测试请求')
        assert len(checks) == count and len(warnings) == 1
        assert len(submitted) == 1 and submitted[0]['baseline'] == 'none'
        page.click('[data-mode="eval"]')
        expect(coverage).to_be_hidden()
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
        expect(coverage).to_contain_text('1 / 1')
        assert checks[-1]['baseline'] == 'pinned' and checks[-1]['replay_id'] == measured_task
        browser.close()
    assert not errors
