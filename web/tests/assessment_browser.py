"""Offline browser regression with real console API, isolated SQLite and mock results."""
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.tests.test_assessment_logic import _run, _score
from web.tests.test_assessment_exports import _add_means
from web.tests.test_compare_eval import _publish
from web.tests.test_compare_consistency import inputs, pair
from web.tests.test_versioned_baselines import console


def test_model_report_and_task_exports(console):
    client, store, _ = console
    _publish(store, _run(console, official=True), _score(.80))
    old = _run(console, provider='供应商 A', channel='12')
    _publish(store, old, _score(.76, passed_count=76))
    latest = _run(console, provider='供应商 A', channel='12')
    _publish(store, latest, _score(.83))
    _add_means(store, _run(console, 'perf', provider='供应商 A', channel='12'))
    _add_means(store, _run(console, 'perf', official=True))
    pair(store, *inputs((client,store)))
    errors = []

    def intercept(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver' or (req.method != 'GET' and url.path != '/api/eval-tolerances'):
            errors.append((req.method, req.url))
            return route.abort()
        response = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        if response.status_code >= 400:
            errors.append((url.path, response.status_code, response.text[:200]))
        headers = {k:v for k,v in response.headers.items() if k in
                   ('content-type', 'content-disposition', 'content-security-policy')}
        route.fulfill(status=response.status_code, body=response.content, headers=headers)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(6000)
        page.route('**/*',intercept)
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        page.goto('http://testserver/')
        page.click('[data-stage="3"]')
        page.click('[data-history-view=models]')
        host = page.locator('#qa-models')
        page.select_option('#qa-model', label='glm-5.4')
        vendor = host.locator('tr', has_text='供应商 A')
        expect(vendor).to_contain_text('渠道 12')
        vendor.locator('button').click()
        expect(host.locator('#qa-eval')).to_contain_text('异常偏高')
        expect(host.locator('#qa-rank')).to_have_value('平均值')
        expect(host.locator('#qa-metrics')).to_contain_text('1123.45')
        expect(host.locator('#qa-metrics')).to_contain_text('52.1')
        page.select_option('#qa-rank','P95')
        expect(host.locator('#qa-metrics')).to_contain_text('3000')
        expect(host.locator('#qa-metrics')).to_contain_text('145')
        page.select_option('#qa-rank','P50')
        expect(host.locator('#qa-metrics')).to_contain_text('1600')
        expect(host.locator('#qa-metrics')).to_contain_text('阶段值')
        page.select_option('[data-qa-batch=eval]',old)
        expect(host.locator('#qa-eval')).to_contain_text('低于原厂')
        for width in (1366,390,320):
            page.set_viewport_size(dict(width=width,height=930))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert host.evaluate('el=>el.scrollWidth<=el.clientWidth'),width
        page.set_viewport_size(dict(width=1366,height=930))
        with page.expect_download() as download:
            page.select_option('#qa-export','html')
        assert download.value.suggested_filename.endswith('.html')
        body = download.value.path().read_text()
        assert old[:8] in body and latest[:8] not in body
        assert 'P95' in body and 'P50' in body and '低于原厂' in body
        page.click('#qa-eval [data-inspect]')
        expect(page.locator('#qa-return')).to_have_text('返回质量评估')
        with page.expect_download() as download:
            page.select_option('#qa-task-export','xlsx')
        assert download.value.suggested_filename.endswith('.xlsx')
        page.click('#qa-return')
        expect(host.locator('[data-qa-batch=eval]')).to_have_value(old)
        expect(host.locator('#qa-rank')).to_have_value('P50')
        page.click('[data-list]')
        page.select_option('#qa-model',index=0)
        host.locator('[data-assess]').first.click()
        expect(host.locator('#qa-consistency')).to_contain_text('不一致')
        expect(host.locator('[data-qa-filter=different]')).to_have_attribute('aria-pressed','true')
        host.locator('[data-qa-filter=all]').click()
        host.locator('[data-qa-filter=different]').click()
        target = host.locator('[data-qa-case]').first
        case_id = target.get_attribute('data-qa-case')
        target.click()
        frame = page.frame_locator('#interface-report-frame')
        issue = frame.locator('[data-wire-case].wire-located')
        expect(issue).to_have_attribute('data-wire-case',case_id)
        expect(issue).to_be_in_viewport()
        issue.locator('a[href="#wire-overview"]').first.click()
        expect(frame.locator('#wire-overview')).to_be_in_viewport()
        page.click('#qa-return')
        expect(host.locator('[data-qa-filter=different]')).to_have_attribute('aria-pressed','true')
        expect(target).to_be_focused()
        page.click('[data-history-view=tasks]')
        expect(page.locator('#qa-task-export')).to_be_hidden()
        page.click('[data-history-tab="eval"]')
        page.click('[data-view-task="'+old+'"]')
        expect(page.locator('#qa-return')).to_have_text('返回历史任务')
        expect(page.locator('#qa-task-export')).to_be_visible()
        page.click('[data-stage="6"]')
        page.click('[data-bl-tab="eval"]')
        page.click('#ev-tolerances')
        page.select_option('[data-tolerance=arxivmath]','4')
        page.click('#ev-ok')
        expect(page.locator('#ev-dialog')).to_be_hidden()
        page.click('[data-stage="3"]')
        page.click('[data-history-view=models]')
        page.select_option('#qa-model',label='glm-5.4')
        vendor.locator('button').click()
        expect(host.locator('#qa-eval')).to_contain_text('持平原厂')
        assert not errors
        browser.close()
