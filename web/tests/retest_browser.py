"""Offline retest workflows in Chrome, with real task APIs and mock model responses."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tvv.consistency.runner import execute
from web.tests.test_assessment_exports import _add_means, _workbook
from web.tests.test_assessment_logic import _run, _score
from web.tests.test_compare_eval import _publish
from web.tests.test_interface import transport
from web.tests.test_perf_measurements import _stage
from web.tests.test_retest_assessment import _retest
from web.tests.test_retest_interface import BASIC, STREAM, _pair, _results
from web.tests.test_versioned_baselines import console


def _complete_interface(store, child):
    folder = store.directory / 'tasks' / child['id']
    reference = json.loads((folder / 'reference.json').read_text())
    out = _results(store, child)
    seen = []
    # Playwright drives an event loop in the route callback. Run the mock worker separately.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, execute(child['spec'], child['object']['url'], '', out,
                                        reference=reference, transport=transport(seen=seen))).result()
    assert [r['model'] for r in seen] == ['alpha-deployment']
    (out / 'reference.json').write_text(json.dumps(reference))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (child['id'],))


def _check_eval_perf(page, eval_id, perf_id, perf_child):
    dialog = page.locator('#rt-dialog')
    page.click('[data-history-view=models]')
    page.select_option('#qa-model', label='glm-5.4')
    page.locator('#qa-models tr', has_text='供应商 A').locator('[data-assess]').click()
    for task_id in (eval_id, perf_id):
        if task_id == perf_id:
            page.click('[data-qa-mode="perf"]')
            expect(page.locator('[data-qa-retests=perf]')).to_be_checked()
            page.uncheck('[data-qa-retests=perf]')
            expect(page.locator(f'#qa-perf [data-inspect="{perf_child}"]')).to_have_count(0)
        button = page.locator(f'#qa-models [data-retest="{task_id}"]')
        button.click()
        expect(dialog.locator('#rt-start')).to_be_visible()
        expect(dialog).to_contain_text(task_id[:8])
        if task_id == perf_id:
            expect(dialog.locator('input[type=checkbox]:checked')).to_have_count(0)
            expect(dialog).not_to_contain_text('建议复测')
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
    page.click('[data-history-view=tasks]')
    for mode, task_id, key in [('eval', eval_id, 'arxivmath'), ('perf', perf_id, '32k:1')]:
        page.click(f'[data-history-tab="{mode}"]')
        page.click(f'#web-history-rows [data-view-task="{task_id}"]')
        page.click(f'#web-task-results [data-retest="{task_id}"]')
        option = dialog.locator(f'input[type="checkbox"][value="{key}"]')
        expect(option).to_be_enabled()
        if mode == 'eval':
            expect(option).to_be_checked()
            expect(dialog).to_contain_text('低于原厂')
        dialog.locator('[data-rt-cancel]').first.click()
        expect(dialog).to_be_hidden()
        page.click('#qa-return')
    page.click(f'[data-rt-toggle="{perf_id}"]')
    page.click(f'#web-history-rows [data-view-task="{perf_child}"]')
    panel = page.locator('.rt-comparison')
    expect(panel.locator('#rt-rank')).to_have_value('平均值')
    panel.locator('.rt-result summary').click()
    expect(panel.locator('[data-rt-metric="平均值"]').first).to_be_visible()
    expect(panel.locator('[data-rt-metric="P95"]').first).to_be_hidden()
    panel.locator('#rt-rank').select_option('P95')
    expect(panel.locator('[data-rt-metric="平均值"]').first).to_be_hidden()
    expect(panel.locator('[data-rt-metric="P95"]').first).to_be_visible()
    expect(panel.locator('[data-rt-metric="阶段值"]').first).to_be_visible()
    page.click('#qa-return')


def _check_interface(page, parent, endpoint):
    page.click('[data-history-tab="consistency"]')
    page.click(f'#web-history-rows [data-view-task="{parent}"]')
    frame = page.frame_locator('#interface-report-frame')
    frame.locator('#retest-task').click()
    dialog = page.locator('#rt-dialog')
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text('不一致')
    basic = dialog.locator(f'input[type="checkbox"][value="{BASIC}"]')
    stream = dialog.locator(f'input[type="checkbox"][value="{STREAM}"]')
    start = dialog.locator('#rt-start')
    expect(basic).to_be_checked()
    expect(stream).not_to_be_checked()
    for width in (390, 1366):
        page.set_viewport_size(dict(width=width, height=900))
        assert dialog.evaluate('el => el.scrollWidth <= el.clientWidth'), width
        expect(start).to_be_visible()
    dialog.locator('[data-rt-pick="none"]').click()
    expect(start).to_be_disabled()
    expect(basic).not_to_be_checked()
    dialog.locator('[data-rt-pick="all"]').click()
    expect(basic).to_be_checked()
    expect(stream).to_be_checked()
    dialog.locator('[data-rt-pick="issues"]').click()
    expect(basic).to_be_checked()
    expect(stream).not_to_be_checked()
    with page.expect_response(lambda r: r.request.method == 'POST' and urlsplit(r.url).path == endpoint) as result:
        start.click()
    assert result.value.status == 201
    child = result.value.json()
    assert child['retest_of'] == parent and child['spec']['case_ids'] == [BASIC]
    expect(dialog).to_be_hidden()
    expect(page.locator('#interface-report-frame')).to_have_attribute('data-task-id', child['id'])
    expect(page.locator('.rt-comparison')).to_contain_text('不一致')
    expect(frame.locator('#retest-task')).to_be_hidden()
    page.click('#qa-return')
    group = page.locator(f'[data-rt-toggle="{parent}"]')
    nested = page.locator(f'#web-history-rows [data-view-task="{child["id"]}"]')
    expect(group).to_be_visible()
    expect(nested).to_be_hidden()
    group.click()
    expect(nested).to_be_visible()
    group.click()
    expect(nested).to_be_hidden()


def _check_eval_update(page, parent, endpoint):
    page.click('[data-history-view=models]')
    page.select_option('#qa-model', label='glm-5.4')
    page.locator('#qa-models tr', has_text='供应商 A').locator('[data-assess]').click()
    page.click(f'#qa-eval [data-retest="{parent}"]')
    dialog = page.locator('#rt-dialog')
    dialog.locator('summary').click()
    expect(dialog.locator('dl')).to_contain_text('请求模型')
    with page.expect_response(lambda r: r.request.method == 'POST' and urlsplit(r.url).path == endpoint) as result:
        dialog.locator('#rt-start').click()
    assert result.value.status == 201
    child = result.value.json()['id']
    panel = page.locator('.rt-comparison')
    expect(panel).to_contain_text('已恢复')
    expect(panel).to_contain_text('75%')
    expect(panel).to_contain_text('81%')
    expect(page.locator('#qa-return')).to_have_text('返回质量评估')
    page.click('#qa-return')
    expect(page.locator('#qa-eval [data-qa-batch]')).to_have_value(parent)
    expect(page.locator(f'#qa-eval [data-inspect="{child}"]')).to_be_visible()
    expect(page.locator('#qa-eval')).to_contain_text('81.00%')
    expect(page.locator('#qa-eval')).to_contain_text('持平原厂')
    adopted = page.locator('[data-qa-retests=eval]')
    expect(adopted).to_be_checked()
    with page.expect_download() as downloading:
        page.select_option('#qa-export', 'html')
    html = downloading.value.path().read_text()
    assert child in html and '持平原厂' in html
    adopted.uncheck()
    expect(page.locator('#qa-eval')).to_contain_text('75.00%')
    expect(page.locator('#qa-eval')).to_contain_text('低于原厂')
    expect(page.locator('#qa-models [href*="/export?"]')).to_have_attribute('href', re.compile('eval_retests=false'))
    with page.expect_download() as downloading:
        page.select_option('#qa-export', 'xlsx')
    book = str(_workbook(downloading.value.path().read_bytes()))
    assert child not in book and parent in book and '低于原厂' in book
    page.click('[data-qa-mode="perf"]')
    expect(page.locator('[data-qa-retests=perf]')).to_be_checked()
    page.click('[data-qa-mode="eval"]')
    expect(adopted).not_to_be_checked()
    page.click(f'#qa-eval [data-inspect="{parent}"]')
    expect(page.locator('#web-task-results')).to_contain_text('75')
    expect(page.locator('#web-task-results .rt-records')).to_be_visible()
    page.click('#qa-return')
    expect(adopted).not_to_be_checked()


def test_supplier_retest(console, monkeypatch):
    client, store, _ = console
    parent = _pair((client, store))['id']
    endpoint = f'/api/tasks/{parent}/retest'
    _publish(store, _run(console, official=True), _score(.8))
    eval_id = _run(console, provider='供应商 A')
    eval_endpoint = f'/api/tasks/{eval_id}/retest'
    allowed_posts = (endpoint, eval_endpoint, eval_endpoint+'/environment', '/api/environment/readiness')
    monkeypatch.setattr(client.app.state.environment, 'readiness', lambda spec: {'environment': True, 'data': True})
    _publish(store, eval_id, _score(.75))
    perf_id = _run(console, mode='perf', provider='供应商 A')
    _add_means(store, perf_id)
    _add_means(store, _run(console, mode='perf', official=True))
    perf_child = _retest(console, perf_id, '32k:1')
    _stage(store, perf_child, 1)
    _add_means(store, perf_child)
    errors, submissions = [], []

    def intercept(route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != 'testserver' or (request.method != 'GET' and
                                           (request.method != 'POST' or url.path not in allowed_posts)):
            errors.append((request.method, request.url))
            return route.abort()
        response = client.request(request.method, url.path, params=url.query, json=request.post_data_json)
        if response.status_code >= 400:
            errors.append((url.path, response.status_code, response.text[:200]))
        elif request.method == 'POST' and url.path == endpoint:
            submissions.append(request.post_data_json)
            _complete_interface(store, response.json())
        elif request.method == 'POST' and url.path == eval_endpoint:
            child = response.json()['id']
            (store.directory / 'tasks' / child / 'artifacts').mkdir(exist_ok=True)
            _publish(store, child, _score(.81))
            store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (child,))
        headers = {k: v for k, v in response.headers.items()
                   if k in ('content-type', 'content-disposition', 'content-security-policy')}
        route.fulfill(status=response.status_code, body=response.content, headers=headers)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(6500)
        page.route('**/*', intercept)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto('http://testserver/')
        page.click('[data-stage="3"]')
        _check_eval_perf(page, eval_id, perf_id, perf_child)
        _check_interface(page, parent, endpoint)
        _check_eval_update(page, eval_id, eval_endpoint)
        browser.close()
    assert not errors, errors
    selection, = submissions
    assert set(selection) == {'revision', 'ids'} and selection['ids'] == [BASIC]
