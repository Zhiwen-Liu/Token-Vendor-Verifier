"""Opt-in Chrome checks for shared test controls and offline archive state."""
import json
from contextlib import contextmanager
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.interface_archives import get_archive_case
from web.tests.perf_browser import seed_performance
from web.tests.test_review_regressions import record
from web.tests.test_versioned_baselines import console


@contextmanager
def browser_page(client):
    errors = []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver' or (req.method != 'GET' and url.path not in (
                '/api/interface/plan', '/api/environment/readiness')):
            errors.append((req.method, url.path))
            return route.abort()
        result = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        route.fulfill(status=result.status_code, body=result.content, content_type=result.headers['content-type'])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*', serve)
        page.on('pageerror', lambda e: errors.append(str(e)))
        with page.expect_response('**/api/environment'):
            page.goto('http://testserver/')
        yield page
        browser.close()
        assert not errors


def test_archive_summary_stays_with_its_picker(console):
    record(console[:2], 'glm-5.3', '智谱原厂 GLM-5.3')
    with browser_page(console[0]) as page:
        page.click('.th-stages [data-stage="2"]')
        page.click('[data-interface-op="compare"]')
        summary = page.locator('#interface-archive-a-summary')
        expect(summary).to_contain_text('智谱原厂 GLM-5.3')
        expect(summary.locator('.th-arc-coverage dt')).to_contain_text(['Chat Completions', 'Messages', 'Responses'])
        for width in (1366, 761, 390, 320):
            page.set_viewport_size(dict(width=width, height=900))
            picker = page.locator('#interface-archive-a-btn').bounding_box()
            card = page.locator('#interface-archive-a-card').bounding_box()
            box = summary.bounding_box()
            assert 0 < box['y'] - (picker['y'] + picker['height']) <= 24
            assert 0 < (card['y'] + card['height']) - (box['y'] + box['height']) <= 24
            assert page.locator('#th-target-grid').evaluate('g => g.scrollWidth <= g.clientWidth + 1')


def test_shared_target_survives_reloading_all_non_interface_forms(console):
    with browser_page(console[0]) as page:
        page.click('.th-stages [data-stage="2"]')
        for op in ('direct', 'compare', 'record', 'offline_compare'):
            for mode in ('eval', 'perf'):
                page.click('[data-mode="consistency"]')
                page.click(f'[data-interface-op="{op}"]')
                page.click(f'[data-mode="{mode}"]')
                with page.expect_response('**/api/environment'):
                    page.reload()
                expect(page.locator(f'[data-mode="{mode}"]')).to_have_attribute('aria-pressed', 'true')
                expect(page.locator('#th-model')).to_be_visible()
                expect(page.locator('#th-test-object-btn')).to_be_visible()
                expect(page.locator('#th-connection-check-row')).to_be_visible()
                for card in ('target-b-card', 'archive-a-card', 'archive-b-card', 'record-target-card', 'sync-b-box'):
                    expect(page.locator('#interface-' + card)).to_be_hidden()
                expect(page.locator('#th-selection-summary')).not_to_contain_text('离线互比')


def test_restore_offline_sources_and_ignore_superseded_plan(console):
    client, store, _ = console
    _, archive = record((client, store), 'glm-alpha', '存档甲')
    record((client, store), 'glm-beta', '存档乙')
    a, _ = record((client, store), 'glm-gamma')
    b, _ = record((client, store), 'glm-delta')
    values = {'a': f"task:{a['id']}:a", 'b': f"task:{b['id']}:a"}
    with browser_page(client) as page:
        page.click('.th-stages [data-stage="2"]')
        def check_sources():
            for side, value in values.items():
                expect(page.locator('#interface-archive-' + side)).to_have_value(value)
                expect(page.locator('#interface-archive-' + side + '-btn')).to_contain_text('历史采集')

        page.click('[data-interface-op="offline_compare"]')
        for side, value in values.items():
            page.click(f'#interface-archive-{side}-btn')
            page.click(f'#interface-archive-{side}-menu [data-dropdown-value="{value}"]')
        check_sources()
        with page.expect_response('**/api/environment'):
            page.reload()
        check_sources()
        expect(page.locator('#interface-plan')).to_contain_text('已就绪')

        # Keep the plan request in flight until the user explicitly switches to offline.
        delayed = []
        page.route('**/api/interface/plan', lambda route: delayed.append(route))
        page.click('[data-stage="6"]')
        page.select_option('#web-arc-model', 'glm-alpha')
        page.click('[data-arc-more]')
        with page.expect_request('**/api/interface/plan'):
            page.click('[data-arc-use-compare]')
        expect(page.locator('#interface-execution-note')).to_contain_text('仅请求待测平台 B')
        page.click('[data-interface-op="offline_compare"]')
        with page.expect_response('**/api/interface/plan') as response:
            delayed.pop().fulfill(json={'cases': [{}], 'requests_max': 1})
        response.value.finished()
        check_sources()
        expect(page.locator('#interface-execution-note')).to_contain_text('不发起模型请求')
        expect(page.locator('#interface-plan')).to_contain_text('0 Token')

        # An unavailable saved task must not silently turn into a different archive.
        remaining = [row for row in client.get('/api/tasks').json() if row['id'] != b['id']]
        page.route('**/api/tasks', lambda route: route.fulfill(json=remaining))
        with page.expect_response('**/api/environment'):
            page.reload()
        expect(page.locator('#interface-archive-a')).to_have_value(values['a'])
        expect(page.locator('#interface-archive-b')).to_have_value('')
        expect(page.locator('#interface-plan')).to_contain_text('来源 B 已不可用')

        page.click('[data-stage="6"]')
        page.select_option('#web-arc-model', 'glm-alpha')
        if not page.locator('[data-arc-offline]').is_visible():
            page.click('[data-arc-more]')
        page.click('[data-arc-offline]')
        expect(page.locator('#interface-archive-a')).to_have_value('archive:' + archive['archive']['id'])
        expect(page.locator('#interface-archive-b')).to_have_value('')
        expect(page.locator('#interface-plan')).not_to_contain_text('已就绪')


def test_copy_long_archived_evidence_and_performance_readiness(console):
    client, store, _ = console
    case_id = 'openai__prefix_cache_16k'
    _, result = record((client, store), 'glm-alpha', '长输入', cases=[case_id])
    seed_performance(console)
    evidence = get_archive_case(store, result['archive']['id'], case_id)['evidence'][0]
    with browser_page(client) as page:
        page.click('[data-stage="6"]')
        page.click('button[data-arc-protocol="openai"]')
        page.locator('[data-arc-view-case]').first.click()
        request = page.locator('.th-evidence-pre').first
        expect(request).to_be_visible()
        assert len(request.text_content()) > 12000
        assert json.loads(request.text_content()) == evidence['request']
        expand = page.locator('[data-arc-expand]').first
        expect(expand).to_have_attribute('aria-expanded', 'false')
        for fallback in (False, True):
            # Exercise both HTTP and secure-context copy paths without touching the real clipboard.
            page.evaluate("""fallback => {
              Object.defineProperty(navigator, 'clipboard', {configurable:true, value: fallback ? undefined : {
                writeText: async text => { window.copied = text; }
              }});
              document.execCommand = action => {
                window.copied = window.getSelection().toString();
                return action === 'copy';
              };
            }""", fallback)
            page.locator('[data-arc-copy]').nth(0).click()
            assert json.loads(page.evaluate('window.copied')) == evidence['request']
            page.locator('[data-arc-copy]').nth(1).click()
            assert page.evaluate('window.copied') == evidence['raw']
        expand.click()
        expect(expand).to_have_attribute('aria-expanded', 'true')
        page.click('[data-bl-tab="perf"]')
        page.click('[data-pf-source="measured"]')
        expect(page.locator('#pf-ref')).to_contain_text('数据已就绪')
        expect(page.locator('#pf-ref')).not_to_contain_text('准入')
