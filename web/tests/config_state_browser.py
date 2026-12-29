"""Offline checks for drafts, active fields and live target changes."""
from time import time
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from web.tests.test_versioned_baselines import console


@pytest.fixture
def config_page(console):
    client, _, _ = console
    errors, pending, environment = [], [], {}

    def route_request(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver':
            errors.append(url.netloc)
            return route.abort()
        data = req.post_data_json
        if url.path == '/api/environment/check':
            job = dict(id='checked', ready=True, status='completed', action='check', scope='data',
                       started=time()-1, finished=time(), items=[], message='已就绪')
            environment.update(job, groups=dict(data=job))
            return route.fulfill(json=environment)
        if url.path == '/api/environment' and environment:
            return route.fulfill(json=environment)
        if url.path == '/api/environment/readiness':
            ready = not environment or data['options'].get('bucket') == '512k'
            return route.fulfill(json=dict(environment=True, data=ready))
        if req.method == 'POST' and url.path.startswith('/api/tasks'):
            pending.append((url.path, data))
            return route.fulfill(status=422, json={'detail': '已拦截任务'})
        if req.method != 'GET' and url.path != '/api/interface/plan':
            errors.append((req.method, url.path))
            return route.abort()
        response = client.request(req.method, url.path, params=url.query, json=data)
        route.fulfill(status=response.status_code, body=response.content,
                      content_type=response.headers['content-type'])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        context = browser.new_context(service_workers='block')
        page = context.new_page()
        page.set_default_timeout(5000)
        page.route('**/*', route_request)
        page.on('pageerror', lambda e: errors.append(str(e)))
        with page.expect_response('**/api/environment'):
            page.goto('http://testserver/')
        page.click('.th-stages [data-stage="2"]')
        yield page, pending
        browser.close()
    assert not errors


def dropdown(page, name, value):
    page.click(f'#th-{name}-btn')
    page.click(f'#th-{name}-menu [data-dropdown-value="{value}"]')


def test_dropdown_fits_the_viewport_and_keeps_keyboard_focus(config_page):
    page, _ = config_page
    page.set_viewport_size({'width': 390, 'height': 630})
    page.click('[data-mode="perf"]')
    trigger = page.locator('#th-bucket-btn')
    menu = page.locator('#th-bucket-menu')
    for align, above in [('end', True), ('start', False)]:
        trigger.evaluate('(el,block) => el.scrollIntoView({block})', align)
        trigger.press('ArrowDown')
        expect(menu).to_be_visible()
        assert menu.evaluate("el => el.hasAttribute('data-above')") == above
        page.keyboard.press('End')
        assert menu.evaluate("""el=>{
            const box=el.getBoundingClientRect(), item=document.activeElement.getBoundingClientRect();
            return box.top>=0 && box.bottom<=innerHeight && el.contains(document.activeElement)
              && item.top>=box.top && item.bottom<=box.bottom;
        }""")
        page.keyboard.press('Escape')
        expect(menu).to_be_hidden()
        expect(trigger).to_be_focused()


def test_replay_is_tab_scoped_and_restored_before_submit(console, config_page):
    client, store, oid = console
    page, requests = config_page
    task = client.post('/api/tasks', json=dict(
        object_id=oid, model='alias', standard_model='example-a', mode='perf',
        options={'bucket': '32k', 'provider-name': 'Primary', 'tokenizer': 'manual/original'})).json()
    store.execute("UPDATE tasks SET status='succeeded'")
    client.patch('/api/objects/'+oid, json=dict(name='NEW', url='https://changed.invalid/v1'))
    page.click('[data-stage="3"]')
    page.click('[data-history-tab="perf"]')
    page.click('[data-replay-task="'+task['id']+'"]')
    page.fill('#th-number', '20')
    page.locator('#th-number').blur()
    assert 'fixture.example' not in page.evaluate("sessionStorage.getItem('tvv-replay-form')")
    with page.expect_response('**/api/environment'):
        page.reload()
    expect(page.locator('#th-current-object-detail')).to_contain_text('https://fixture.example/v1')
    expect(page.locator('#th-number')).to_have_value('20')
    expect(page.locator('#th-tokenizer')).to_have_value('manual/original')
    page.fill('#th-standard-model', 'glm-5.4')
    expect(page.locator('#th-tokenizer')).to_have_value('')
    page.click('#web-start')
    expect(page.locator('#web-error')).to_contain_text('已拦截任务')
    (path, body), = requests
    assert path == '/api/tasks/'+task['id']+'/replay'
    assert 'tokenizer' not in body['options'] and body['options']['number'] == '20'
    assert 'object_updated' not in body
    store.execute('DELETE FROM tasks WHERE id=?', (task['id'],))
    with page.expect_response('**/api/environment'):
        page.reload()
    expect(page.locator('#web-error')).to_contain_text('无法恢复重放草稿')
    expect(page.locator('#th-test-object')).to_have_value('')


def test_live_object_change_requires_reselection(console, config_page):
    client, _, oid = console
    page, requests = config_page
    page.click('[data-mode="eval"]')
    dropdown(page, 'test-object', oid)
    page.fill('#th-model', 'glm-5.4')
    page.check('[data-dataset="arxivmath"]')
    new = client.patch('/api/objects/'+oid, json=dict(name='New', url='https://new.invalid/v1',
                                                      is_official=True)).json()
    # Both events fire on returning to a tab. Delay the target preferences so
    # the second objects request finishes while the first is still rendering.
    pending = []
    page.route('**/api/targets', lambda route: pending.append(route))
    with page.expect_request('**/api/targets'):
        page.evaluate("window.dispatchEvent(new Event('focus'))")
    with page.expect_response('**/api/objects') as update:
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    update.value.finished()
    pending.pop().fulfill(json=client.get('/api/targets').json())
    page.unroute('**/api/targets')
    expect(page.locator('#web-error')).to_contain_text('重新选择')
    expect(page.locator('#th-test-object')).to_have_value('')
    assert not requests
    dropdown(page, 'test-object', oid)
    expect(page.locator('#th-test-object-btn')).to_contain_text('模型原厂')
    expect(page.locator('#th-current-object-detail')).to_contain_text(new['url'])
    page.fill('#th-model', 'glm-5.4')
    page.click('#web-start')
    expect(page.locator('#web-error')).to_contain_text('已拦截任务')
    assert requests[-1][1]['object_updated'] == new['updated']


def test_only_active_eval_fields_are_sent(console, config_page):
    _, _, oid = console
    page, requests = config_page
    page.click('[data-mode="eval"]')
    dropdown(page, 'test-object', oid)
    page.fill('#th-model', 'glm-5.4')
    expect(page.locator('#th-protocol-menu [data-dropdown-value="anthropic"]')).to_be_disabled()
    page.check('[data-dataset="hle"]')
    page.fill('#th-judge-url', 'bad-url')
    page.fill('#web-judge-key', 'dummy')
    page.uncheck('[data-dataset="hle"]')
    page.check('[data-dataset="arxivmath"]')
    page.click('#web-start')
    expect(page.locator('#web-error')).to_contain_text('已拦截任务')
    _, body = requests[-1]
    assert 'judge-url' not in body['options'] and 'judge_api_key' not in body
    assert body['datasets'] == ['arxivmath']
    page.check('[data-dataset="hle"]')
    expect(page.locator('#th-judge-url')).to_have_value('bad-url')


def test_eval_advanced_draft_reset_and_selected_scopes(console, config_page):
    _, _, oid = console
    page, requests = config_page
    page.click('[data-mode="eval"]')
    dropdown(page, 'test-object', oid)
    page.fill('#th-model', 'alias')
    page.fill('#th-standard-model', 'glm-5.3-flashx')
    page.check('[data-dataset="mvbench"]')
    page.check('[data-dataset="hle"]')
    summary = page.locator('#eval-advanced summary')
    expect(page.locator('#eval-generation')).to_be_hidden()
    summary.click()
    expect(page.locator('#ea-tvbench-subset')).to_be_hidden()
    page.select_option('#ea-include-multi-modal', 'true')
    page.select_option('#ea-mvbench-subset', 'custom')
    page.check('#eval-scopes input[value=object_shuffle]:visible')
    page.select_option('#ea-temperature', 'manual')
    page.fill('#ea-temperature-value', '0')
    page.select_option('#ea-thinking', 'omit')
    page.select_option('#ea-reasoning-effort', 'max')
    page.fill('#th-limit', '3')
    expect(summary).to_contain_text('已覆盖 6 项')
    page.uncheck('[data-dataset="hle"]')
    expect(summary).to_contain_text('已覆盖 5 项')
    summary.click()
    page.reload()
    expect(summary).to_contain_text('已覆盖 5 项')
    with page.expect_request('**/api/environment/readiness') as req:
        page.click('#web-start')
        expect(page.locator('#web-error')).to_contain_text('已拦截任务')
    assert req.value.post_data_json['options'] == {'limit': '3', 'mvbench-subset': 'object_shuffle'}
    opts = requests[-1][1]['options']
    assert opts['temperature'] == '0' and opts['thinking'] == 'omit' and opts['reasoning-effort'] == 'max'
    assert opts['mvbench-subset'] == 'object_shuffle' and 'include-multi-modal' not in opts
    summary.click()
    page.set_viewport_size({'width': 390, 'height': 790})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click('#eval-advanced-reset')
    expect(summary).to_contain_text('使用框架默认参数')
    page.check('[data-dataset="hle"]')
    expect(page.locator('#ea-include-multi-modal')).to_have_value('')
    page.uncheck('[data-dataset="hle"]')
    page.select_option('#ea-mvbench-subset', 'custom')
    page.click('#web-start')
    expect(page.locator('#web-error')).to_contain_text('至少选择一个子集')
    assert len(requests) == 1


def test_object_edit_in_another_tab_notifies_the_open_form(console, config_page):
    client, _, oid = console
    page, requests = config_page
    page.click('[data-mode="eval"]')
    dropdown(page, 'test-object', oid)
    page.fill('#th-model', 'glm-5.4')
    page.check('[data-dataset="arxivmath"]')

    def serve(route):
        req, url = route.request, urlsplit(route.request.url)
        if url.netloc != 'testserver' or (req.method != 'GET' and url.path != '/api/objects/'+oid):
            return route.abort()
        res = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        route.fulfill(status=res.status_code, body=res.content, content_type=res.headers['content-type'])

    other = page.context.new_page()
    other.route('**/*', serve)
    with other.expect_response('**/api/environment'):
        other.goto('http://testserver/')
    other.click('[data-stage="1"]')
    other.click(f'[data-edit-object="{oid}"]')
    other.fill('#th-api-url', 'https://updated.invalid/v1')
    other.check('#th-is-official')
    other.click('#th-save-connection')
    # No focus event is required. The first tab must already be safe.
    expect(page.locator('#th-test-object')).to_have_value('')
    expect(page.locator('#web-error')).to_contain_text('重新选择')
    other.close()
    assert not requests
    dropdown(page, 'test-object', oid)
    expect(page.locator('#th-current-object-detail')).to_contain_text('updated.invalid')


def test_length_normalization_warmup_and_data_readiness_after_reload(console, config_page):
    _, _, oid = console
    page, _ = config_page
    page.click('[data-mode="perf"]')
    dropdown(page, 'test-object', oid)
    page.fill('#th-model', 'glm-5.4')
    dropdown(page, 'bucket', '512k')
    expect(page.locator('#th-selection-detail')).to_contain_text('预热 4')
    page.click('#web-check-data')
    status = page.locator('#web-data-status')
    expect(status).to_contain_text('已就绪')
    dropdown(page, 'bucket', '9k')
    expect(status).to_contain_text('配置已变更')
    with page.expect_response('**/api/environment/readiness'):
        page.reload()
    expect(status).to_contain_text('请重新检查')
    expect(status).not_to_contain_text('已就绪')
    dropdown(page, 'bucket', '512k')
    expect(status).to_contain_text('已就绪')
    page.fill('#th-model', 'other')
    page.fill('#th-standard-model', 'other')
    dropdown(page, 'perf-command', 'bench-all')
    for value in ['512k档', '512k,', '512k;1m']:
        page.fill('#th-buckets', value)
        expect(page.locator('#th-tokenizer-rule')).to_contain_text('zai-org/GLM-4.6')
        assert not page.locator('#th-tokenizer').evaluate('field=>field.required')
