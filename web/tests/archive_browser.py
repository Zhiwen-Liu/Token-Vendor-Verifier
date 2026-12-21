"""Opt-in browser regression. Run pytest web/tests/archive_browser.py with Playwright and Chrome."""
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.tests.test_review_regressions import BASE, console, record


def test_archive_workspace(console):
    client, _ = console
    catalog = client.get('/api/interface/catalog').json()['catalogs']['zhipu']
    chat = [c['id'] for c in catalog if c['protocol'] == 'openai']
    messages = {c['id'] for c in catalog if c['protocol'] == 'anthropic'}
    probes = [cid for cid in chat if '__prefix_cache_' in cid]
    model = 'glm-5.3-flashx'
    _, result = record(console, model, '智谱原厂', [cid for cid in chat if cid not in probes])
    aid = result['archive']['id']
    task, _ = record(console, model, cases=probes)
    assert client.post(BASE + '/from-task', json={'task_id': task['id'], 'archive_id': aid}).status_code == 201
    history = client.get(f'{BASE}/{aid}/versions').json()
    assert len(history) == 1
    plans, errors = [], []

    # Route the real UI to an authenticated in-process test instance. No live tasks or external network.
    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        allowed = request.method == 'GET' or (request.method == 'POST' and url.path == '/api/interface/plan')
        if url.netloc != 'testserver' or not allowed:
            errors.append((request.method, request.url))
            return route.abort()
        if request.method == 'POST':
            plans.append(request.post_data_json)
        response = client.request(request.method, url.path, json=request.post_data_json)
        route.fulfill(status=response.status_code, body=response.content, content_type=response.headers['content-type'])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page()
        page.route('**/*', serve)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto('http://testserver/')
        page.click('[data-stage="6"]')
        page.click(f'[data-arc-card="{aid}"]')
        expect(page.locator('#arc-view')).to_contain_text('直接复用')
        expect(page.locator('#arc-view')).to_contain_text('可离线复核')
        page.click('button[data-arc-protocol="openai"]')
        expect(page.locator('[data-arc-view-case]')).to_have_count(len(chat))
        expect(page.locator('#arc-view')).not_to_contain_text('单侧通过')
        expect(page.locator('#arc-view')).not_to_contain_text('单侧未通过')
        page.click(f'[data-arc-view-case][data-case-id="{probes[0]}"]')
        expect(page.locator('.th-evidence-pre').first).to_be_visible()
        page.click('[data-arc-back-list]')
        page.click('nav [data-arc-tab="versions"]')
        page.click('[data-arc-diff]')
        expect(page.locator('#arc-view')).to_contain_text(f'新增 {len(probes)}')
        page.click('nav [data-arc-tab="plan"]')
        for mode, protocol, chosen, skip in [('fill', 'anthropic', messages, '1'), ('refresh', 'openai', set(chat), '0')]:
            page.click(f'[data-arc-plan="{mode}"]')
            expect(page.locator('[data-arc-go]')).to_be_disabled()
            if mode == 'fill':
                expect(page.locator('input[data-arc-protocol="openai"]')).to_have_count(0)
            choice = page.locator(f'input[data-arc-protocol="{protocol}"]')
            choice.check()
            with page.expect_response('**/api/interface/plan') as response:
                page.click('[data-arc-go]')
            assert response.value.ok, response.value.text()
            assert set(response.value.json()['record_plan']['run_ids']) == chosen
            assert set(plans[-1]['case_ids']) == chosen
            assert plans[-1]['options']['archive-id'] == aid
            assert plans[-1]['options']['skip-existing'] == skip
            page.click('#interface-back-to-plan')
            expect(choice).to_be_checked()
        browser.close()
    assert not errors
    assert client.get(f'{BASE}/{aid}/versions').json() == history
