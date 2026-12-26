"""Exercise live-target forms against a local test client, with all model calls intercepted."""
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.tests.test_versioned_baselines import console


def test_model_picker_across_objects_channels_and_modes(console):
    client, store, vendor = console
    official = client.post('/api/objects', json={
        'name': '直连', 'url': 'https://official.invalid/v1', 'is_official': True,
    }).json()['id']
    updated = client.patch('/api/objects/' + vendor, json={
        'name': '测试网关', 'url': 'https://gateway.invalid/v1', 'api_key': 'fixture',
    })
    first = client.post('/api/tasks', json={
        'mode': 'eval', 'model': 'alias', 'object_id': vendor, 'standard_model': 'glm-5.4',
        'options': {'channel': '12', 'provider-name': '供应商 A'}, 'datasets': ['arxivmath'],
    })
    assert first.status_code == 201, first.text
    store.execute("UPDATE tasks SET status='succeeded'")
    errors, fetched = [], []

    def intercept(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver':
            errors.append(url.netloc)
            return route.abort()
        if req.method == 'POST' and url.path.endswith('/models'):
            fetched.append((url.path, req.post_data_json))
            return route.fulfill(json={'models': ['other-id', 'zhipu/GLM-5.4-thinking']})
        if req.method != 'GET' and url.path not in ('/api/interface/plan', '/api/perf-baselines/coverage'):
            errors.append((req.method, url.path))
            return route.abort()
        res = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        route.fulfill(status=res.status_code, body=res.content, content_type=res.headers['content-type'])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*', intercept)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto('http://testserver/')
        assert errors == []
        page.click('[data-stage="1"]')
        expect(page.locator('#th-object-rows')).to_contain_text('模型原厂')
        page.click('[data-configure-object="' + vendor + '"]')
        expect(page.locator('#th-provider-name')).to_have_value('测试网关')
        page.fill('#th-channel', '12')
        expect(page.locator('#th-provider-name')).to_have_value('供应商 A')
        page.click('#request-a .tvv-recent button')
        expect(page.locator('#th-model')).to_have_value('alias')
        expect(page.locator('#th-standard-model')).to_have_value('glm-5.4')
        page.click('#request-a .tvv-expand')
        expect(page.locator('#choices-a')).to_be_visible()
        page.keyboard.press('Escape')
        expect(page.locator('#choices-a')).to_be_hidden()
        expect(page.locator('#th-model')).to_be_focused()
        assert not fetched
        page.click('#request-a .tvv-discover')
        expect(page.locator('#choices-a')).to_be_visible()
        expect(page.locator('#th-model')).to_have_value('alias')
        assert fetched == [(f'/api/objects/{vendor}/models', {'channel': '12', 'object_updated': updated.json()['updated']})]
        page.fill('#choices-a input', 'other')
        page.click('#choices-a .tvv-choice-rows button')
        expect(page.locator('#th-standard-model')).to_have_value('')
        page.fill('#th-standard-model', '独立映射')
        page.click('[data-interface-op="direct"]')
        # The expanded suite must not send unrelated probes when a shortcut is used.
        panel = page.locator('#interface-cases-openai')
        marked = panel.locator('[data-interface-case]:checked')
        defaults = panel.locator('[data-interface-cat-toggle="默认行为"]')
        defaults.click()
        expect(marked).to_have_count(8)
        expect(panel.locator('[data-interface-case="openai__sampling_default"]')).to_be_checked()
        expect(panel.locator('[data-interface-case="openai__param_max_tokens"]')).not_to_be_checked()
        expect(panel.locator('label:has([data-interface-case="openai__param_max_tokens"])')).to_contain_text('16 → 128')
        defaults.click()
        panel.locator('[data-interface-cat-toggle="工具调用"]').click()
        expect(panel.locator('[data-interface-case="openai__tool_choice_auto"]')).to_be_checked()
        for other in ['error_invalid_role', 'sampling_temperature_1', 'param_max_default']:
            expect(panel.locator(f'[data-interface-case="openai__{other}"]')).not_to_be_checked()
        page.click('#interface-clear-all')
        panel.locator('[data-interface-cat-toggle="错误处理"]').click()
        expect(panel.locator('[data-interface-case="openai__error_invalid_role"]')).to_be_checked()
        page.click('#interface-clear-all')
        page.click('#interface-target-b-btn')
        page.click(f'#interface-target-b-menu [data-dropdown-value="{official}"]')
        expect(page.locator('#interface-provider-b')).to_have_value('直连')
        expect(page.locator('#interface-target-b-card #interface-sync-b-tag')).to_have_value('official')
        page.fill('#interface-model-b', 'zhipu/GLM-5.4-thinking')
        expect(page.locator('#interface-standard-b')).to_have_value('glm-5.4')
        for mode in ('eval', 'perf', 'consistency'):
            page.click(f'[data-mode="{mode}"]')
            expect(page.locator('#th-standard-model')).to_have_value('独立映射')
            expect(page.locator('#th-provider-name')).to_be_visible()
        page.fill('#th-channel', '')
        expect(page.locator('#th-model')).to_have_value('')
        expect(page.locator('#th-provider-name')).to_have_value('测试网关')
        expect(page.locator('#request-a .tvv-recent')).to_be_hidden()
        for width in (1366, 390):
            page.set_viewport_size(dict(width=width, height=850))
            assert page.locator('#th-target-panel').evaluate('e => e.scrollWidth <= e.clientWidth + 1')
            for side in ('a', 'b'):
                row = page.locator(f'#request-{side} .tvv-request-row')
                field = row.locator('input').bounding_box()
                arrow = row.locator('.tvv-expand').bounding_box()
                assert abs(arrow['x'] + arrow['width'] - field['x'] - field['width']) <= 1
                assert abs(arrow['y'] - field['y']) <= 1
                assert arrow['width'] >= 32
        assert errors == []
        browser.close()
