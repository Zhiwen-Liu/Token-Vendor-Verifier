"""Opt-in deletion flows against an isolated store, without external requests."""
from contextlib import contextmanager
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from web.tests.test_review_regressions import BASIC, BASE, STREAM, record
from web.tests.test_versioned_baselines import console, submit


@contextmanager
def browser(client):
    errors, writes = [], []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver':
            errors.append(url.netloc)
            return route.abort()
        if req.method == 'DELETE' or (req.method == 'POST' and '/versions/' in url.path):
            writes.append(url.path)
        response = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        route.fulfill(status=response.status_code, body=response.content, content_type=response.headers['content-type'])

    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel='chrome', headless=True)
        page = chrome.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*', serve)
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto('http://testserver/')
        yield page, writes
        chrome.close()
        assert not errors


def test_object_and_task_confirmations(console):
    client, _, oid = console
    tid = submit(console)
    path = '/api/objects/' + oid
    other = client.post('/api/objects', json=dict(name='other', url='https://fixture.example/v1')).json()
    with browser(client) as (page, writes):
        dialog = page.locator('#th-delete-dialog')
        cancel = page.locator('#th-delete-cancel')
        first = page.locator(f'[data-delete-object="{oid}"]')
        second = page.locator(f'[data-delete-object="{other["id"]}"]')
        for width in (1280, 390):
            page.set_viewport_size(dict(width=width, height=740))
            first.click()
            expect(dialog).to_contain_text('vendor')
            expect(dialog).to_contain_text('https://fixture.example/v1')
            expect(cancel).to_be_focused()
            assert dialog.evaluate('d => d.matches(":modal") && d.scrollWidth <= d.clientWidth')
            box = dialog.bounding_box()
            assert abs(box['x'] * 2 + box['width'] - width) <= 1
            assert abs(box['y'] * 2 + box['height'] - 740) <= 1
            page.keyboard.press('Escape')
            expect(first).to_be_focused()
            second.click()
            expect(dialog).to_contain_text('other')
            page.mouse.click(4, 9)
            expect(dialog).to_be_hidden()
        assert not writes
        first.click()
        client.patch(path, json=dict(name='changed', url='https://changed.example/v1'))
        page.click('#th-delete-submit')
        expect(page.locator('#th-delete-error')).to_contain_text('已被修改')
        expect(cancel).to_be_focused()
        cancel.click()
        assert writes == [path]
        second.click()
        page.locator('#th-delete-submit').evaluate('(b) => { b.click(); b.click() }')
        expect(second).to_have_count(0)
        assert writes == [path, '/api/objects/' + other['id']]
        expect(first).to_be_visible()
        page.click('[data-stage="3"]')
        page.click('[data-history-tab="eval"]')
        button = page.locator(f'[data-delete-task="{tid}"]')
        button.click()
        expect(dialog).to_contain_text(tid[:8])
        expect(dialog).to_contain_text('glm-5.4')
        cancel.click()
        button.click()
        page.click('#th-delete-submit')
        expect(button).to_have_count(0)
        assert writes[2:] == ['/api/tasks/' + tid]


def test_archive_confirmations(console):
    client, _, _ = console
    _, result = record(console[:2], 'model', '样例原厂', [BASIC])
    aid = result['archive']['id']
    task, _ = record(console[:2], 'model', cases=[STREAM])
    client.post(BASE + '/from-task', json={'task_id': task['id'], 'archive_id': aid}).raise_for_status()
    path = f'{BASE}/{aid}'
    version, = client.get(path + '/versions').json()
    with browser(client) as (page, writes):
        dialog = page.locator('#th-delete-dialog')
        page.click('[data-stage="6"]')
        page.click(f'[data-arc-card="{aid}"]')
        page.click('nav [data-arc-tab="versions"]')
        page.get_by_text('管理版本', exact=True).click()
        delete = page.locator('[data-arc-version][data-action="delete"]')
        delete.click()
        expect(dialog).to_contain_text(version['id'][:8])
        page.click('#th-delete-submit')
        expect(delete).to_have_count(0)
        page.click('nav [data-arc-tab="cases"]')
        page.click('button[data-arc-protocol="openai"]')
        case = page.locator(f'[data-arc-del-case][data-case-id="{BASIC}"]')
        case.click()
        expect(dialog).to_contain_text(BASIC)
        expect(dialog).to_contain_text('样例原厂')
        page.click('#th-delete-submit')
        expect(case).to_have_count(0)
        expect(page.locator(f'[data-arc-del-case][data-case-id="{STREAM}"]')).to_be_visible()
        page.click('[data-arc-more]')
        page.click('[data-arc-delete]')
        expect(dialog).to_contain_text('整份接口存档')
        expect(dialog).to_contain_text('样例原厂')
        page.click('#th-delete-submit')
        expect(page.locator('[data-arc-card]')).to_have_count(0)
        assert writes == [path + '/versions/' + version['id'], path + '/cases/' + BASIC, path]
        assert client.get('/api/tasks/' + task['id']).status_code == 200


def test_local_measurement_confirmations(console):
    client, _, _ = console
    for mode in ('eval', 'perf'):
        tid = submit(console, mode)
        res = client.post('/api/baselines/import', json=dict(task_id=tid, kind='vendor_test', model='sample-local'))
        assert res.status_code == 200, res.text
    with browser(client) as (page, writes):
        page.click('[data-stage="6"]')
        for mode, prefix, cell in [('eval', 'ev', '[data-eval-score]'), ('perf', 'pf', '[data-pf-details]')]:
            page.click(f'[data-bl-tab="{mode}"]')
            source = 'eval' if mode == 'eval' else 'pf'
            page.click(f'[data-{source}-source="measured"]')
            page.locator(cell).first.click()
            page.click(f'#{prefix}-remove')
            expect(page.locator('#th-delete-dialog')).to_contain_text('自动保存快照')
            page.keyboard.press('Escape')
            expect(page.locator(f'#{prefix}-dialog')).to_be_visible()
            page.click(f'#{prefix}-remove')
            page.click('#th-delete-submit')
            expect(page.locator(f'#{prefix}-dialog')).to_be_hidden()
            expect(page.locator(cell)).to_have_count(0)
        assert len(writes) == 2 and writes[0] == '/api/baselines'
        assert writes[1].startswith('/api/perf-baselines/measurements/')
