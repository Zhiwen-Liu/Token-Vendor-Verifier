"""Top-level console routing, shared task links and independent tabs, offline."""
from contextlib import contextmanager
from socket import socket
from threading import Thread
from time import monotonic, sleep

from uvicorn import Config, Server
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.tests.auth_helpers import PASSWORD
from web.tests.navigation_browser import console, screen
from web.tests.test_assessment_logic import _run, _score
from web.tests.test_compare_eval import _publish


def test_reload_never_selects_a_placeholder_page(screen):
    p = screen.page
    # Observe both the initial HTML and the first render, before the API replies.
    screen.blocked.update(['/app.js', '/api/meta'])
    with p.expect_request('**/app.js'):
        p.reload(wait_until='commit')
    p.wait_for_selector('#route-loading', state='attached')
    current = p.locator('.th-stages [aria-current="page"]')
    visible = p.locator('[data-stage-panel]:visible')
    assert current.count() == 0
    expect(visible).to_have_count(0)
    expect(p.locator('#route-loading')).to_be_visible()
    with p.expect_request('**/api/meta'):
        screen.release('/app.js')
    assert current.count() == 0
    expect(visible).to_have_count(0)
    screen.release('/api/meta')
    expect(visible).to_have_attribute('data-stage-panel', '3')
    expect(current).to_have_attribute('data-stage', '3')
    expect(p.locator('[data-history-tab=eval]')).to_have_attribute('aria-pressed', 'true')
    expect(p.locator('#route-loading')).to_be_hidden()


def test_report_link_history_search_and_tabs_survive_reload(screen):
    p, tid = screen.page, screen.a
    search = p.locator('#web-history-search')
    search.fill('Vendor A')
    expect(p.locator(f'[data-view-task="{screen.b}"]')).to_have_count(0)
    assert 'Vendor' not in p.url
    p.reload()
    expect(search).to_be_visible()
    expect(search).to_have_value('Vendor A')
    p.click(f'[data-view-task="{tid}"]')
    expect(p.locator('#task-measurement')).to_contain_text('75.00%')
    p.click('[data-task-tab="config"]')
    url = f'http://testserver/#/tasks/{tid}/config'
    expect(p).to_have_url(url)
    p.evaluate("""Object.defineProperty(navigator, 'clipboard', {configurable:true,
                  value:{writeText:async value=>{window.shared=value;}}})""")
    p.click('#copy-task-link')
    assert p.evaluate('window.shared') == url
    p.reload()
    expect(p.locator('#web-task-config')).to_be_visible()
    expect(p.locator('#web-task-meta')).to_contain_text(tid[:8])
    p.click('[data-task-tab="reports"]')
    p.go_back()
    expect(p.locator('#web-task-config')).to_be_visible()
    p.go_back()
    expect(p.locator('#task-measurement')).to_contain_text('75.00%')
    p.go_back()
    expect(search).to_be_visible()
    expect(search).to_have_value('Vendor A')
    expect(p.locator('[data-history-tab=eval]')).to_have_attribute('aria-pressed','true')
    p.go_forward()
    expect(p.locator('#task-measurement')).to_contain_text('75.00%')


def test_stages_and_browser_navigation_do_not_save_or_start_tasks(screen):
    p = screen.page
    for stage, path in ((1,'objects'),(5,'monitor')):
        p.click(f'.th-stages [data-stage="{stage}"]')
        p.reload()
        expect(p.locator(f'[data-stage-panel="{stage}"]')).to_be_visible()
        expect(p).to_have_url(f'http://testserver/#/{path}')
    p.go_back()
    expect(p.locator('[data-stage-panel="1"]')).to_be_visible()
    p.go_forward()
    expect(p.locator('[data-stage-panel="5"]')).to_be_visible()
    p.click('.th-stages [data-stage="2"]')
    p.click('[data-interface-op="offline_compare"]')
    p.click('[data-mode="perf"]')
    p.go_back()
    expect(p.locator('[data-interface-op="offline_compare"]')).to_have_attribute('aria-pressed','true')
    expect(p.locator('#interface-archive-b-card')).to_be_visible()
    p.go_forward()
    expect(p.locator('#th-perf-panel')).to_be_visible()
    expect(p.locator('#interface-archive-b-card')).to_be_hidden()
    p.reload()
    expect(p.locator('#th-perf-panel')).to_be_visible()


def test_missing_task_and_invalid_hash_fall_back(screen):
    p = screen.page
    missing = '0'*32
    p.goto(f'http://testserver/#/tasks/{missing}/results')
    expect(p.locator('#web-history-rows')).to_be_visible()
    expect(p.locator('#web-feedback')).to_contain_text('移除')
    assert missing not in p.url
    p.goto('http://testserver/#/tasks/../../stop')
    expect(p.locator('[data-stage-panel="1"]')).to_be_visible()
    expect(p).to_have_url('http://testserver/#/objects')
    assert not any(path.endswith('/stop') for path in screen.counts)


@contextmanager
def loopback(app):
    # Chrome needs the actual HTTP redirect to carry the fragment to /login.
    # The console fixture owns the application lifespan and disables job dispatch.
    server = Server(Config(app, lifespan='off', ws='none', log_level='error'))
    with socket() as listener:
        listener.bind(('127.0.0.1', 0))
        thread = Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic()+5
            while not server.started:
                assert thread.is_alive() and monotonic()<deadline
                sleep(.02)
            yield 'http://127.0.0.1:'+str(listener.getsockname()[1])
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def test_open_report_after_login_and_keep_two_tabs_separate(console):
    client, store, _ = console
    tid = _run(console, provider='Vendor A')
    _publish(store, tid, _score(.75))
    errors = []

    def serve(route):
        request = route.request
        if request.url.startswith(origin+'/') and (request.method=='GET' or
                urlsplit(request.url).path in ('/api/auth/login','/api/interface/plan')):
            return route.continue_()
        errors.append((request.method,request.url))
        return route.abort()

    with loopback(client.app) as origin, sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome',headless=True,args=['--disable-background-networking'])
        ctx = browser.new_context(service_workers='block')
        ctx.set_default_timeout(5000)
        ctx.route('**/*',serve)
        ctx.on('page',lambda tab:tab.on('pageerror',lambda e:errors.append(str(e))))
        first = ctx.new_page()
        link=f'{origin}/#/tasks/{tid}/results'
        first.goto(link)
        first.fill('#username','admin')
        first.fill('#password',PASSWORD)
        first.click('#login-submit')
        expect(first.locator('#task-measurement')).to_contain_text('75.00%')
        expect(first).to_have_url(link)
        second=ctx.new_page()
        second.goto(origin+'/')
        expect(second.locator('[data-stage-panel="1"]')).to_be_visible()
        expect(second.locator('.th-stages [aria-current="page"]')).to_have_text('测试对象')
        expect(second).to_have_url(origin+'/#/objects')
        second.click('.th-stages [data-stage="2"]')
        expect(second.locator('#web-start')).to_be_enabled()
        expect(second.locator('[data-stage-panel="2"]')).to_be_visible()
        second.click('[data-mode="perf"]')
        second.fill('#th-model','glm-5.4')
        second.locator('#th-model').blur()
        first.reload()
        expect(first.locator('#task-measurement')).to_contain_text('75.00%')
        first.click('.th-stages [data-stage="2"]')
        first.click('[data-mode="eval"]')
        first.fill('#th-model','another-model')
        first.locator('#th-model').blur()
        second.reload()
        expect(second.locator('#th-perf-panel')).to_be_visible()
        expect(second.locator('#th-model')).to_have_value('glm-5.4')
        assert 'glm-5.4' not in second.url
        browser.close()
    assert not errors,errors
