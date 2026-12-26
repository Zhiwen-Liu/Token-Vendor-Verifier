"""Offline browser checks of the live task list, FIFO changes and task controls."""
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.scheduler import Run
from web.tests.test_versioned_baselines import console, submit


def _enqueue(page):
    expect(page.locator('#web-start')).to_be_enabled()
    with page.expect_response(lambda r: r.request.method == 'POST' and urlsplit(r.url).path == '/api/tasks') as reply:
        page.click('#web-start')
    assert reply.value.status == 201
    task = reply.value.json()
    expect(page.locator('#web-task-meta')).to_contain_text(task['id'][:8])
    expect(page.locator('#web-task-status')).to_contain_text('排队中 #'+str(task['queue_position']))
    expect(page.locator('#web-task-progress')).to_contain_text('已等待')
    expect(page.locator('#web-task-stop')).to_have_count(0)
    expect(page.locator('#web-task-cancel')).to_be_visible()
    expect(page.locator('#web-task-config')).to_be_visible()
    return task['id']


def _check_queued(page, obj, perf):
    active = page.locator('#web-active-task')
    expect(active).to_contain_text(perf[:8])
    page.click('[data-mode=eval]')
    expect(page.locator('#web-check-environment')).to_be_disabled()
    expect(page.locator('#web-check-connection')).to_be_disabled()
    expect(page.locator('#web-prepare-data')).to_be_disabled()
    page.click('#th-test-object-btn')
    page.click(f'#th-test-object-menu [data-dropdown-value="{obj}"]')
    expect(page.locator('#request-a .tvv-discover')).to_be_disabled()
    page.fill('#th-model', 'glm-5.4')
    page.check('[data-dataset="arxivmath"]')
    expect(page.locator('#reference-picker')).to_have_count(0)
    first = _enqueue(page)
    expect(page.locator('#web-task-progress')).to_contain_text('独占')
    page.click('[data-stage="2"]')
    expect(active).to_contain_text('1 个排队中')
    second = _enqueue(page)
    expect(page.locator('#web-task-progress')).to_contain_text('前方 1 个任务')
    page.click('#qa-return')
    rows = page.locator('#web-history-rows')
    expect(rows.locator(f'[data-cancel-task="{first}"]')).to_be_visible()
    rows.locator(f'[data-cancel-task="{first}"]').click()
    expect(rows.locator(f'[data-view-task="{first}"]')).to_have_count(0)
    expect(rows).to_contain_text('排队中 #1')
    page.click('[data-stage="5"]')
    monitor = page.locator('#web-sys-tasks')
    expect(monitor).to_contain_text('215.5%')
    expect(monitor).to_contain_text('480M')
    expect(monitor).to_contain_text('独占')
    monitor.locator(f'[data-live-task="{second}"]').click()
    for width in (390, 1366):
        page.set_viewport_size(dict(width=width, height=900))
        expect(page.locator('#web-task-cancel')).to_be_visible()
        assert page.locator('#web-task-progress').evaluate('el => el.scrollWidth <= el.clientWidth')
    page.click('#web-task-cancel')
    expect(rows).to_be_visible()
    expect(rows.locator(f'[data-view-task="{second}"]')).to_have_count(0)


def _check_resume(page, store, original):
    rows = page.locator('#web-history-rows')
    rows.locator(f'[data-continue-task="{original}"]').click()
    expect(page.locator('#web-task-progress')).to_contain_text('先前的中断记录')
    page.click('#web-task-cancel')
    expect(rows.locator(f'[data-continue-task="{original}"]')).to_be_visible()
    assert store.task(original)['status'] == 'interrupted'


def _check_retest(page, parent):
    rows = page.locator('#web-history-rows')
    rows.locator(f'[data-view-task="{parent}"]').click()
    page.click(f'#web-task-results [data-retest="{parent}"]')
    page.click('#rt-dialog [data-rt-pick=all]')
    page.click('#rt-start')
    expect(page.locator('#web-task-status')).to_contain_text('排队中 #1')
    expect(page.locator('#web-task-title')).to_contain_text('复测')
    page.click('#qa-return')
    # A queued child must remain accessible even under a collapsed original task.
    cancel = rows.locator('[data-cancel-task]')
    expect(cancel).to_be_visible()
    cancel.click()
    expect(cancel).to_have_count(0)
    expect(rows.locator(f'[data-view-task="{parent}"]')).to_be_visible()


def _check_transition(page, store, runner, perf):
    page.click('[data-stage="2"]')
    tid = _enqueue(page)
    # Simulate worker state transitions only. No external services or worker processes.
    runner.running.pop(perf)
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (perf,))
    store.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
    run = runner.running[tid] = Run('eval')
    expect(page.locator('#web-task-status')).to_contain_text('启动中')
    expect(page.locator('#web-task-cancel')).to_have_count(0)
    expect(page.locator('#web-task-pause')).to_have_count(0)
    runner.pressure = '等待内存占用回落'
    expect(page.locator('#web-task-status')).to_contain_text('等待资源')
    expect(page.locator('#web-task-progress')).to_contain_text(runner.pressure)
    runner.pressure = ''
    run.starting = False
    expect(page.locator('#web-task-status')).to_contain_text('运行中')
    expect(page.locator('#web-task-stop')).to_be_visible()
    expect(page.locator('#web-task-pause')).to_have_text('暂停')
    expect(page.locator('#web-task-results')).to_be_visible()
    run.paused = True
    expect(page.locator('#web-task-status')).to_contain_text('已暂停')
    expect(page.locator('#web-task-pause')).to_have_text('恢复')
    page.click('[data-stage="2"]')
    expect(page.locator('#web-check-environment')).to_be_enabled()
    expect(page.locator('#web-prepare-data')).to_be_disabled()
    expect(page.locator('#web-start')).to_be_enabled()
    expect(page.locator('#request-a .tvv-discover')).to_be_enabled()
    failed = _enqueue(page)
    store.task_update(failed, startup_failed=True)
    store.execute("UPDATE tasks SET status='failed',error='测试环境缺失' WHERE id=?", (failed,))
    expect(page.locator('#web-task-status')).to_have_text('启动失败')
    expect(page.locator('#web-task-error')).to_contain_text('测试环境缺失')
    expect(page.locator('#web-task-cancel')).to_have_count(0)


def test_queue_controls(console):
    client, store, obj = console
    runner = client.app.state.runner
    parent = submit(console)
    original = submit(console)
    (store.directory / 'tasks' / original / 'work' / 'eval').mkdir(parents=True)
    store.execute("UPDATE tasks SET status='interrupted' WHERE id=?", (original,))
    perf = submit(console, mode='perf')
    store.execute("UPDATE tasks SET status='running' WHERE id=?", (perf,))
    runner.running[perf] = Run('perf', starting=False, usage={'cpu_percent': 215.5, 'rss_bytes': 480*1024**2})
    errors = []

    def intercept(route):
        req = route.request
        url = urlsplit(req.url)
        # Submitting during a performance run must not trigger automatic probes.
        allowed_post = url.path == '/api/tasks' or url.path.endswith(('/cancel', '/continue', '/retest'))
        if url.netloc != 'testserver' or (req.method != 'GET' and not (req.method == 'POST' and allowed_post)):
            errors.append((req.method, req.url))
            return route.abort()
        res = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        if res.status_code >= 400:
            errors.append((req.url, res.status_code, res.text[:140]))
        route.fulfill(status=res.status_code, body=res.content, content_type=res.headers['content-type'])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(6500)
        page.route('**/*', intercept)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto('http://testserver/')
        page.click('.th-stages [data-stage="2"]')
        _check_queued(page, obj, perf)
        _check_resume(page, store, original)
        _check_retest(page, parent)
        _check_transition(page, store, runner, perf)
        browser.close()
    assert not errors, errors
