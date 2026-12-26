"""Opt-in Chrome checks for shared test controls and offline archive state."""
import json
from contextlib import contextmanager
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.interface_archives import get_archive_case
from web.tests.perf_browser import seed_performance
from web.tests.test_review_regressions import BASIC, STREAM, record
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


def test_report_and_baseline_requests_follow_visible_tabs(console):
    task, _ = record(console[:2], 'sample')
    with browser_page(console[0]) as page:
        paths = []
        page.on('request', lambda req: paths.append(urlsplit(req.url).path))
        page.goto(f'http://testserver/#/tasks/{task["id"]}/config')
        expect(page.locator('#web-task-config')).to_be_visible()
        paths.clear()
        page.reload()
        expect(page.locator('#web-task-config')).to_be_visible()
        path = f'/api/tasks/{task["id"]}'
        assert paths.count(path) == 1
        assert '/api/official-baselines' not in paths
        assert '/api/interface/plan' not in paths
        assert path + '/interface-report' not in paths
        page.click('[data-task-tab=results]')
        expect(page.frame_locator('#interface-report-frame').locator('#wire-overview')).to_be_visible()
        page.click('[data-task-tab=config]')
        page.click('[data-task-tab=results]')
        assert paths.count(path + '/interface-report') == 1
        page.click('.th-stages [data-stage="6"]')
        page.click('[data-bl-tab=eval]')
        expect(page.locator('#ev-models')).to_be_visible()
        page.click('[data-bl-tab=perf]')
        expect(page.locator('#pf-band')).to_be_visible()
        assert paths.count('/api/official-baselines') == 1


def test_report_case_switch_retry_and_response_cache(console):
    client, _, _ = console
    task, _ = record(console[:2], 'sample', cases=(BASIC, STREAM))
    with browser_page(client) as page:
        requests, delayed = [], []

        def details(route):
            requests.append(route.request.url)
            if len(requests) == 1:
                delayed.append(route)
            elif len(requests) == 2:
                route.fulfill(status=503, json={'detail': '稍后重试'})
            else:
                route.fallback()

        page.route('**/interface-details?*', details)
        page.click('.th-stages [data-stage="3"]')
        page.click(f'[data-view-task="{task["id"]}"]')
        frame = page.frame_locator('#interface-report-frame')
        entries = frame.locator('.wire-entries [data-wire-jump]')
        expect(frame.locator('#case-001 .wire-step').first).to_be_visible()
        expect(frame.locator('#case-002 .wire-step')).to_have_count(0)
        assert requests == []
        with page.expect_request('**/interface-details?*'):
            entries.last.click()
        expect(frame.locator('#case-002 .wire-wait')).to_be_visible()
        entries.first.click()
        url = urlsplit(requests[0])
        delayed[0].fulfill(json=client.get(url.path, params=url.query).json())
        expect(frame.locator('#case-002 .wire-step').first).to_be_attached()
        expect(frame.locator('#case-001')).to_be_visible()
        entries.last.click()
        frame.locator('#case-002 .wire-step > summary').first.click()
        raw = frame.locator('#case-002 .wire-raw').filter(has_text='完整响应').first
        assert len(requests) == 1
        raw.locator('summary').click()
        expect(raw).to_contain_text('稍后重试')
        raw.get_by_role('button', name='重试').click()
        expect(raw.locator('pre')).to_be_visible()
        assert len(requests) == 3 and 'response=1' in requests[2]
        raw.locator('summary').click()
        raw.locator('summary').click()
        expect(raw.locator('pre')).to_be_visible()
        assert len(requests) == 3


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
