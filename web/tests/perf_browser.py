"""Opt-in Chrome regression. Run pytest web/tests/perf_browser.py with Playwright installed."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.tests.test_versioned_baselines import console


def seed_performance(console):
    """Create synthetic task artifacts in the isolated console, without running a benchmark."""
    client, store, _ = console
    targets = {}
    for index, name in enumerate(('智谱原厂', '供应商 A', '供应商 B')):
        obj = client.post('/api/objects', json=dict(
            name=name, url=f'https://target-{index}.example/v1', api_key='mock-key-only'))
        assert obj.status_code == 201, obj.text
        targets[name] = obj.json()['id']

    def task(name, scores, *, channel='', model='glm-5.4', bucket='1k', parallel=1, save=True):
        spec = dict(object_id=targets[name], model='vendor/' + model if channel else model,
                    mode='perf', options=dict(bucket=bucket, parallel=str(parallel), channel=channel))
        result = client.post('/api/tasks', json=spec)
        assert result.status_code == 201, result.text
        tid = result.json()['id']
        folder = (store.directory / 'tasks' / tid / 'artifacts' / 'perf' /
                  f'perf-{bucket}-20261217-1200' / 'model' / f'parallel_{parallel}_number_20')
        folder.mkdir(parents=True)
        (folder / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests': 20, 'Success Requests': 20, 'Concurrency': parallel, 'TTFT (ms)': 350}))
        if scores:
            (folder / 'benchmark_stream_stats.json').write_text(json.dumps(dict(
                total=20, rate_p50=scores[0], rate_p5=scores[1], ttft_p50=scores[2], ttft_p95=scores[3])))
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))
        if save:
            kind = 'official_test' if name == '智谱原厂' else 'vendor_test'
            imported = client.post('/api/baselines/import', json=dict(
                task_id=tid, kind=kind, standard_model=model))
            assert imported.status_code == 200, imported.text
        return tid

    task('智谱原厂', (100, 60, 1.5, 5))
    task('供应商 A', (90, 63, 1.2, 5.5), channel='11')
    task('供应商 A', (78.5, 42.16, 2.19, 6.82), channel='22')
    task('供应商 B', None, channel='33')
    task('供应商 B', (53.7, 30.1, 2.2, 8), model='kimi-k3')
    task('供应商 A', (81.4, 54.1, 1.82, 5.63), channel='11', parallel=8)
    task('供应商 A', (74.8, 45.2, 2.28, 6.15), channel='11', bucket='32k')
    return task('供应商 B', (95.2, 56.8, 1.97, 5.03), channel='44', save=False)


def test_performance_workspace(console):
    client, store, _ = console
    pending = seed_performance(console)
    original_tasks = store.rows('SELECT * FROM tasks ORDER BY id')
    original_eval = client.get('/api/baselines').json()
    original_measurements = client.get('/api/perf-baselines').json()['measurements']
    errors = []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        allowed = req.method == 'GET' or (req.method == 'POST' and url.path in {
            '/api/baselines/import', '/api/baselines/restore', '/api/perf-baselines/coverage'})
        if url.netloc != 'testserver' or not allowed:
            errors.append((req.method, req.url))
            return route.abort()
        response = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        if response.status_code >= 400:
            errors.append((url.path, response.status_code, response.text[:300]))
        route.fulfill(status=response.status_code, body=response.content, content_type=response.headers['content-type'])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*', serve)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        loc = page.locator
        rows = loc('#pf-grid tbody tr')

        def layout(name):
            page.mouse.move(0, 0)
            for width in (1366, 390, 320):
                page.set_viewport_size(dict(width=width, height=1150 if width == 320 else 900))
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                assert loc('#web-bl-perf-panel').evaluate('p => p.scrollWidth <= p.clientWidth')
                assert loc('#pf-grid').evaluate('g => g.scrollWidth <= g.clientWidth')
                if directory := os.environ.get('TVV_PERF_SCREENSHOTS'):
                    loc('#web-bl-perf-panel').screenshot(path=Path(directory) / f'{name}-{width}.png')
            page.set_viewport_size(dict(width=1366, height=900))

        page.goto('http://testserver/')
        page.click('[data-stage="6"]')
        page.click('[data-bl-tab="perf"]')
        page.click('[data-pf-source="official"]')
        expect(rows).to_have_count(11)
        expect(loc('#pf-grid [data-pf-sort]')).to_have_count(4)
        page.select_option('#pf-band', '128_200k')
        glm = rows.filter(has_text='glm-5.4')
        expect(glm).to_contain_text('104.3')
        layout('official')
        page.click('#pf-models')
        page.click('#pf-none')
        page.check('#pf-picks [value="glm-5.4"]')
        page.check('#pf-picks [value="kimi-k3"]')
        page.click('#pf-save')
        expect(rows).to_have_count(2)
        expect(glm).to_be_visible()
        page.click('#pf-models')
        page.click('#pf-all')
        page.click('#pf-save')
        expect(rows).to_have_count(11)
        page.select_option('#pf-version', '2026-12-01')
        expect(glm).to_contain_text('94.6')
        expect(rows).to_have_count(7)
        page.select_option('#pf-version', '2026-12-16')
        page.check('#pf-diff')
        expect(glm).to_contain_text('+9.7')
        expect(rows).to_have_count(9)
        expect(rows.filter(has_text='deepseek-flash')).to_contain_text('新增')
        page.uncheck('#pf-diff')
        header = loc('[data-pf-sort="0"]')
        header.press('Enter')
        expect(rows.first).to_contain_text('250.2')
        expect(header).to_be_focused()
        header.press('Enter')
        expect(rows.first).to_contain_text('60.6')
        header.press('Enter')

        page.click('[data-pf-source="measured"]')
        page.select_option('#pf-model', 'kimi-k3')
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text('53.7')
        expect(loc('#pf-compare')).to_be_disabled()
        page.select_option('#pf-model', 'glm-5.4')
        page.select_option('#pf-bucket', '32k')
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text('74.8')
        page.select_option('#pf-bucket', '1k')
        page.select_option('#pf-parallel', '8')
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text('81.4')
        expect(loc('#pf-compare')).to_be_disabled()
        page.select_option('#pf-parallel', '1')
        expect(rows).to_have_count(4)
        page.select_option('#pf-compare', index=1)
        channel = rows.filter(has_text='渠道 11')
        expect(channel).to_contain_text('-10.0%')
        expect(channel.locator('td .pf-up')).to_have_text(['+5.0%', '-20.0%'])
        expect(channel.locator('td .pf-down')).to_have_text(['-10.0%', '+10.0%'])
        expect(rows.filter(has_text='渠道 22')).to_contain_text('78.5')
        expect(rows.filter(has_text='渠道 33')).to_contain_text('核对缺项')
        layout('measured')
        channel.locator('[data-pf-details]').click()
        expect(loc('#pf-dialog')).to_contain_text('vendor/glm-5.4')
        page.click('#pf-close')
        rows.filter(has_text='渠道 33').locator('[data-pf-details]').click()
        expect(loc('#pf-verify')).to_be_visible()
        expect(loc('#pf-body .ev-callout')).to_contain_text('缺失')
        page.click('#pf-close')

        page.click('#pf-import')
        page.select_option('#pf-task', pending)
        page.fill('#pf-standard', 'glm-5.4')
        page.select_option('#pf-kind', 'vendor_test')
        with page.expect_response('**/api/baselines/import') as response:
            page.click('#pf-save')
        assert response.value.ok, response.value.text()
        expect(rows).to_have_count(5)
        expect(rows.filter(has_text='渠道 44')).to_contain_text('95.2')

        # A legacy performance write must not appear in or be undone by a measured-only restore.
        manual = dict(model='glm-5.4', scenario='1k·并发1', metric='P50 Rate (t/s)', value=999)
        assert client.post('/api/perf-baselines', json=manual).status_code == 201
        page.click('#pf-history')
        page.locator('[data-ev-snapshot]').first.click()
        expect(loc('#ev-dialog')).to_contain_text('所有模型')
        page.locator('#ev-buttons button[type="submit"]').click()
        expect(rows).to_have_count(4)
        expect(rows.filter(has_text='渠道 44')).to_have_count(0)
        browser.close()
    assert not errors
    assert original_tasks == store.rows('SELECT * FROM tasks ORDER BY id')
    assert original_eval == client.get('/api/baselines').json()
    data = client.get('/api/perf-baselines').json()
    assert original_measurements == data['measurements']
    assert [r['value'] for r in data['rows'] if r['source'] == 'manual'] == [999]
