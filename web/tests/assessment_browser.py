"""Offline browser regression with real console API, isolated SQLite and mock results."""
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web import interface_archives
from web.tests.test_assessment_logic import _run, _score
from web.tests.test_assessment_exports import _add_means
from web.tests.test_compare_eval import _publish
from web.tests.test_compare_consistency import inputs, pair
from web.tests.test_review_regressions import BASIC, STREAM, record
from web.tests.test_versioned_baselines import console


def _download_task(page, menu, task_id, fmt):
    expect(menu).to_be_enabled()
    with page.expect_download() as download, page.expect_response(
        f'http://testserver/api/tasks/{task_id}/export?format={fmt}'
    ) as response:
        menu.select_option(fmt)
    assert response.value.ok
    assert download.value.suggested_filename.endswith(f'.{fmt}')
    assert download.value.path().stat().st_size > 0
    expect(menu).to_have_value('')
    expect(menu).to_be_enabled()
    return download.value


def _check_heading(page, heading, *controls):
    for width in (320, 390, 1366):
        page.set_viewport_size(dict(width=width, height=930))
        if len(controls) > 1:
            # The sandboxed frame can paint a resize after its parent. Wait for
            # its viewport to catch up before measuring this breakpoint.
            target = page.locator('#interface-report-frame').evaluate('el => el.clientWidth')
            frame = heading.element_handle().owner_frame()
            frame.wait_for_function('width => innerWidth === width', arg=target)
        for control in controls:
            expect(control).to_be_visible()
        assert heading.evaluate('el => el.scrollWidth <= el.clientWidth'), width
        if len(controls) > 1:
            # Keep the archive and export actions together even when the verdict wraps.
            offsets = heading.evaluate("el => ['save-archive','qa-task-export'].map(id => el.querySelector('#'+id).offsetTop)")
            assert len(set(offsets)) == 1, width


def _check_interface_actions(page, frame, task_id, destination):
    results = page.locator('#web-task-results')
    expect(results.get_by_text('在新窗口查看完整报告')).to_have_count(0)
    expect(results.get_by_text('存入接口存档', exact=True)).to_have_count(0)
    expect(page.locator('#qa-task-export:visible')).to_have_count(0)
    top = frame.locator('.hero-top')
    save = top.locator('button#save-archive')
    menu = top.locator('select#qa-task-export')
    expect(save).to_have_text('存入接口存档')
    expect(frame.locator('#export-html')).to_be_hidden()
    expect(frame.locator('#print-report')).to_be_hidden()
    panel = page.locator('#task-save-archive-panel')
    save.scroll_into_view_if_needed()
    expect(save).to_be_in_viewport()
    save.click()
    expect(panel).to_be_in_viewport()
    expect(panel.locator('[data-task-arc-submit]')).to_have_attribute('data-task-arc-submit', task_id)
    panel.locator('[data-task-arc-cancel]').click()
    expect(panel).to_be_hidden()
    # The exported HTML and spreadsheet are always complete, even if the frame is filtered.
    frame.locator('[data-wire-filter=different]').click()
    expect(frame.locator('.wire-directory a[data-wire-jump]:visible')).to_have_count(1)
    # Keep native print inside the report frame, without exporting the parent dashboard.
    menu.evaluate("""el => {
      const nativePrint = window.print;
      window.print = () => {
        window.print = nativePrint;
        window.dispatchEvent(new Event('beforeprint'));
        el.dataset.printed = document.querySelectorAll('#wire-appendix .wire-appendix-case').length;
        // Some Chrome print paths return without dispatching afterprint.
      };
    }""")
    menu.select_option('print')
    expect(menu).to_have_attribute('data-printed', '2')
    expect(frame.locator('#wire-appendix')).to_have_count(0)
    expect(menu).to_have_value('')
    expect(menu).to_be_enabled()
    expect(frame.locator('.wire-directory a[data-wire-jump]:visible')).to_have_count(1)
    _download_task(page, menu, task_id, 'html').save_as(destination)
    _download_task(page, menu, task_id, 'xlsx')
    _check_heading(page, top, save, menu)


def test_model_report_and_task_exports(console, tmp_path):
    client, store, _ = console
    alternative = _run(console, official=True)
    _publish(store, alternative, _score(.84))
    official = _run(console, official=True)
    _publish(store, official, _score(.80))
    old = _run(console, provider='供应商 A', channel='12')
    _publish(store, old, _score(.76, passed_count=76))
    latest = _run(console, provider='供应商 A', channel='12')
    _publish(store, latest, _score(.83))
    perf = _run(console, 'perf', provider='供应商 A', channel='12')
    _add_means(store, perf)
    execution = store.task(perf)['execution']
    execution['stages'] = [dict(bucket=bucket, parallel=1, number=4) for bucket in ('1k', '32k')]
    store.task_update(perf, execution=execution)
    perf_ref = _run(console, 'perf', official=True)
    _add_means(store, perf_ref)
    original, supplier = inputs((client, store))
    stream, _ = record((client, store), 'beta', cases=(STREAM,))
    interface_archives.import_from_task(store, stream['id'], archive_id=supplier['id'])
    interface = pair(store, original, supplier)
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

        def check_layout(name):
            for width in (1366, 390, 320):
                page.set_viewport_size(dict(width=width, height=930))
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                assert host.evaluate('el=>el.scrollWidth<=el.clientWidth'), (name, width)
                if dest := os.environ.get('TVV_CMP_SCREENSHOTS'):
                    host.screenshot(path=Path(dest) / f'{name}-{width}.png')
            page.set_viewport_size(dict(width=1366, height=930))

        check_layout('model-eval')
        expect(host.locator('[data-qa-reference=eval]')).to_have_value(official)
        host.locator('[data-qa-reference=eval]').select_option(alternative)
        expect(host.locator('#qa-eval')).to_contain_text('持平原厂')
        host.locator('[data-qa-reference=eval]').select_option('none')
        expect(host.locator('#qa-eval')).not_to_contain_text('持平原厂')
        host.locator('[data-qa-reference=eval]').select_option(official)
        expect(host.locator('#qa-eval')).to_contain_text('异常偏高')
        host.locator('[data-qa-mode=perf]').click()
        expect(host.locator('[data-qa-reference=perf]')).to_have_value(perf_ref)
        rank = host.locator('#qa-rank [aria-pressed=true]')
        expect(rank).to_have_text('平均值')
        expect(host.locator('#qa-metrics')).to_contain_text('1123.45')
        expect(host.locator('#qa-metrics')).to_contain_text('52.1')
        expect(host.locator('#qa-stage')).to_have_value('32k:1')
        host.locator('#qa-rank').get_by_text('P5', exact=True).click()
        expect(host.locator('#qa-metrics')).to_contain_text('65.00')
        host.locator('#qa-stage').select_option('1k:1')
        expect(host.locator('#qa-stage')).to_have_value('1k:1')
        host.locator('#qa-stage').select_option('32k:1')
        check_layout('model-perf')
        host.locator('#qa-rank').get_by_text('P95').click()
        expect(host.locator('#qa-metrics')).to_contain_text('3000')
        expect(host.locator('#qa-metrics')).to_contain_text('145')
        host.locator('#qa-rank').get_by_text('P50').click()
        host.locator('#qa-metrics').get_by_text('选择指标', exact=False).click()
        host.get_by_label('ITL',exact=True).check()
        page.keyboard.press('Escape')
        expect(host.locator('#qa-metrics .cmp-options')).to_have_count(0)
        expect(host.locator('#qa-metrics')).to_contain_text('1600')
        expect(host.locator('#qa-metrics')).to_contain_text('阶段值')
        expect(host.locator('#qa-metrics')).not_to_contain_text('建议复测')
        host.locator('[data-qa-mode=eval]').click()
        page.select_option('[data-qa-batch=eval]',old)
        expect(host.locator('#qa-eval')).to_contain_text('低于原厂')
        check_layout('model-eval-older')
        with page.expect_download() as download:
            page.select_option('#qa-export','html')
        assert download.value.suggested_filename.endswith('.html')
        body = download.value.path().read_text()
        assert old[:8] in body and latest[:8] not in body
        assert 'P95' in body and 'P50' in body and '低于原厂' in body
        expect(page.locator('[data-stage-panel="4"] .cmp-toolbar select')).to_have_count(0)
        heading = page.locator('#web-task-results .qa-task-heading')
        menu = heading.locator('#qa-task-export')
        for mode, task_id, fmt in [('eval', old, 'xlsx'), ('perf', perf, 'html'), ('perf', perf_ref, 'xlsx')]:
            page.click(f'[data-qa-mode="{mode}"]')
            page.click(f'#qa-{mode} [data-inspect="{task_id}"]')
            expect(page.locator('#qa-return')).to_have_text('返回质量评估')
            expect(page.locator('#qa-task-export:visible')).to_have_count(1)
            if mode == 'perf':
                measured = page.locator('#task-measurement')
                expect(measured).to_contain_text('1123.45')
                expect(measured).not_to_contain_text('准入')
                measured.get_by_role('button', name='P5', exact=True).click()
                expect(measured).to_contain_text('65.00')
                measured.get_by_role('button', name='P95', exact=True).click()
                expect(measured).to_contain_text('3000')
                measured.get_by_text('选择指标',exact=False).click()
                measured.get_by_label('ITL', exact=True).check()
                expect(measured).to_contain_text('阶段值')
                page.keyboard.press('Escape')
                expect(measured.locator('.cmp-options')).to_have_count(0)
            _check_heading(page, heading, menu)
            _download_task(page, menu, task_id, fmt)
            page.click('[data-task-tab="config"]')
            expect(menu).to_be_hidden()
            page.click('[data-task-tab="reports"]')
            expect(menu).to_be_hidden()
            expect(page.locator(f'#web-artifacts a[href="/api/tasks/{task_id}/report"]')).to_be_visible()
            page.click('[data-task-tab="results"]')
            expect(menu).to_be_visible()
            page.click('#qa-return')
            expect(host.locator(f'[data-qa-mode="{mode}"]')).to_have_attribute('aria-pressed','true')
            if mode == 'eval':
                expect(host.locator('[data-qa-batch=eval]')).to_have_value(old)
                expect(host.locator('[data-qa-reference=eval]')).to_have_value(official)
            else:
                expect(rank).to_have_text('P50')
                expect(host.locator('#qa-metrics')).to_contain_text('ITL')
                expect(host.locator('[data-qa-reference=perf]')).to_have_value(perf_ref)
        page.click('[data-list]')
        page.select_option('#qa-model',index=0)
        host.locator('[data-assess]').first.click()
        expect(host.locator('#qa-consistency')).to_contain_text('不一致')
        expect(host.locator('[data-qa-filter=different]')).to_have_attribute('aria-pressed','true')
        host.locator('[data-qa-filter=all]').click()
        host.locator('[data-qa-filter=different]').click()
        model_html, task_html = tmp_path / 'model.html', tmp_path / 'task.html'
        with page.expect_download() as download:
            page.select_option('#qa-export', 'html')
        download.value.save_as(model_html)
        target = host.locator('[data-qa-case]').first
        case_id = target.get_attribute('data-qa-case')
        target.click()
        frame = page.frame_locator('#interface-report-frame')
        issue = frame.locator('[data-wire-case].wire-located')
        expect(issue).to_have_attribute('data-wire-case',case_id)
        expect(issue).to_be_in_viewport()
        issue.locator('a[href="#wire-overview"]').first.click()
        expect(frame.locator('#wire-overview')).to_be_in_viewport()
        catalog = frame.locator('.wire-directory a[data-wire-jump]:visible')
        expect(catalog).to_have_count(2)
        catalog.last.click()
        expect(frame.locator('[data-wire-case]:visible')).to_have_attribute('data-wire-case', STREAM)
        _check_interface_actions(page, frame, interface['id'], task_html)
        page.click('#qa-return')
        expect(host.locator('[data-qa-filter=different]')).to_have_attribute('aria-pressed','true')
        expect(target).to_be_focused()
        page.click('[data-history-view=tasks]')
        expect(page.locator('#qa-task-export')).to_be_hidden()
        page.click('[data-history-tab="eval"]')
        page.click('[data-view-task="'+old+'"]')
        expect(page.locator('#qa-return')).to_have_text('返回历史任务')
        expect(menu).to_be_visible()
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
        standalone = tmp_path / 'interface.html'
        standalone.write_bytes(client.get(f'/api/tasks/{interface["id"]}/interface-report?download=1').content)
        offline = browser.new_page(offline=True)
        offline.on('pageerror', lambda exc: errors.append(str(exc)))
        offline.goto(standalone.as_uri())
        expect(offline.locator('#print-report')).to_be_visible()
        expect(offline.locator('#export-html')).to_be_visible()
        expect(offline.locator('#save-archive:visible, #qa-task-export:visible')).to_have_count(0)
        for report in (standalone, task_html, model_html):
            offline.goto(report.as_uri())
            rows = offline.locator('.wire-directory a[data-wire-jump]:visible')
            expect(rows).to_have_count(2)
            details = offline.locator('[data-wire-case]:visible')
            expect(details).to_have_attribute('data-wire-case', BASIC)
            rows.last.click()
            expect(details).to_have_attribute('data-wire-case', STREAM)
            expect(details.locator('.wire-card:visible')).to_have_count(2)
            expect(details.locator('.wire-raw[open]')).to_have_count(0)
            offline.locator('[data-wire-filter=different]').click()
            expect(rows).to_have_count(1)
            expect(details).to_have_attribute('data-wire-case', BASIC)
            offline.emulate_media(media='print')
            offline.evaluate('window.dispatchEvent(new Event("beforeprint"))')
            expect(details).to_have_count(2)
            expect(offline.locator('#wire-appendix .wire-appendix-case')).to_have_count(2)
            raw = offline.locator('#wire-appendix .wire-raw:not(.wire-times) pre:visible')
            expect(raw).to_have_count(4)
            expect(raw.filter(has_text='[DONE]')).to_have_count(2)
            expect(offline.locator('#wire-appendix :is(.all-checks,.wire-checks) table:visible')).to_have_count(2)
            offline.evaluate('window.dispatchEvent(new Event("afterprint"))')
            offline.emulate_media(media='screen')
            expect(rows).to_have_count(1)
            expect(details).to_have_attribute('data-wire-case', BASIC)
            expect(offline.locator('#wire-appendix')).to_have_count(0)
        assert not errors
        browser.close()
