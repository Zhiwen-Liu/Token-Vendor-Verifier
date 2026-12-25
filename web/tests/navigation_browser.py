"""Offline regressions for slow responses, return paths and polling in Chrome."""
from collections import Counter
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from web.tests.test_assessment_logic import _run, _score
from web.tests.test_compare_eval import _publish
from web.tests.test_retest_assessment import _retest
from web.tests.test_versioned_baselines import console


@pytest.fixture
def screen(console):
    client, store, _ = console
    ids = []
    for provider, score in [('Original', .8), ('Vendor A', .75), ('Vendor B', .6)]:
        tid = _run(console, official=not ids, provider=provider)
        _publish(store, tid, _score(score))
        ids.append(tid)
    _run(console, mode='perf', provider='Vendor A')
    blocked, pending, counts, errors = set(), {}, Counter(), []
    sample = {'timestamp': 1000}

    def route_request(route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if url.netloc != 'testserver' or (request.method != 'GET' and
                not path.startswith('/api/comparisons') and path != '/api/interface/plan'):
            errors.append((request.method, path))
            return route.abort()
        counts[path] += 1
        if path == '/api/system/stats':
            return route.fulfill(json={
                **sample, 'system': {}, 'uptime': 10, 'cpu': {'total_percent': 40, 'cores': []},
                'memory': {'used': 2, 'total': 10}, 'load': {}, 'network': {'interfaces': [
                    dict(name='eth0', rx_bytes=sample['timestamp'] * 2048, tx_bytes=0)]},
            })
        response = client.request(request.method, path, params=url.query, json=request.post_data_json)
        result = dict(body=response.content, status=response.status_code,
                      content_type=response.headers['content-type'])
        if path in blocked:
            assert path not in pending
            pending[path] = lambda: route.fulfill(**result)
        else:
            route.fulfill(**result)

    def release(path):
        blocked.discard(path)
        pending.pop(path)()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*', route_request)
        page.on('pageerror', lambda error: errors.append(str(error)))
        # Drive the two pollers independently, without relying on wall-clock delays.
        page.add_init_script("""window.pollers={};
            const originalTimer=window.setInterval;
            window.setInterval=(cb,ms,...args)=>{
                if (ms!==1000 && ms!==2000) return originalTimer(cb,ms,...args);
                window.pollers[ms]=cb;
                return ms;
            };""")
        with page.expect_response('**/api/environment'):
            page.goto('http://testserver/')
        page.click('.th-stages [data-stage="3"]')
        page.click('[data-history-tab=eval]')
        yield SimpleNamespace(page=page, a=ids[1], b=ids[2], blocked=blocked, release=release,
                              counts=counts, sample=sample)
        browser.close()
    assert not errors, errors


def test_change_task_before_detail_or_logs_arrive(screen):
    p, a, b = screen.page, screen.a, screen.b
    path = '/api/tasks/' + b
    p.click(f'[data-view-task="{a}"]')
    expect(p.locator('#task-measurement')).to_contain_text('75.00%')
    p.click('#qa-return')
    screen.blocked.update([path, path+'/logs'])
    with p.expect_request('**'+path):
        p.click(f'[data-view-task="{b}"]')
    expect(p.locator('#web-task-meta')).to_be_empty()
    expect(p.locator('#web-task-results')).to_be_empty()
    expect(p.locator('#web-task-actions')).to_be_empty()
    expect(p.locator('#web-task-config')).to_be_empty()
    expect(p.locator('[data-task-tab=config]')).to_be_disabled()
    with p.expect_request('**'+path+'/logs'):
        screen.release(path)
    expect(p.locator('#task-measurement')).to_contain_text('60.00%')
    p.click('#web-task-results [data-retest]')
    expect(p.locator('#rt-dialog')).to_contain_text(b[:8])
    assert not screen.counts[f'/api/tasks/{a}/retest']
    p.keyboard.press('Escape')
    p.click('#qa-return')
    p.click('[data-history-tab=perf]')
    screen.release(path+'/logs')
    # Leave another report before its detail responds. Its response must not
    # overwrite the user's new history tab, either.
    p.click('[data-history-tab=eval]')
    screen.blocked.add(path)
    with p.expect_request('**'+path):
        p.click(f'[data-view-task="{b}"]')
    p.click('#qa-return')
    p.click('[data-history-tab=perf]')
    screen.release(path)
    with p.expect_response('**/api/tasks'):
        p.evaluate('window.pollers[2000]()')
    expect(p.locator('[data-history-tab=perf]')).to_have_attribute('aria-pressed', 'true')
    assert screen.counts[path+'/logs'] == 1


def test_reopening_same_task_ignores_older_detail(console, screen):
    _, store, _ = console
    p, a = screen.page, screen.a
    path = '/api/tasks/' + a
    screen.blocked.add(path)
    with p.expect_request('**'+path):
        p.click(f'[data-view-task="{a}"]')
    p.click('#qa-return')
    screen.blocked.remove(path)
    _publish(store, a, _score(.83))
    p.click(f'[data-view-task="{a}"]')
    expect(p.locator('#task-measurement')).to_contain_text('83.00%')
    with p.expect_response('**'+path):
        screen.release(path)
    p.click('[data-task-tab=config]')
    p.click('[data-task-tab=results]')
    expect(p.locator('#task-measurement')).to_contain_text('83.00%')
    assert screen.counts[path+'/logs'] == 1


def test_inspecting_comparison_keeps_assessment_selection(screen):
    p = screen.page
    p.click('[data-history-view=models]')
    p.locator('#qa-models tr', has_text='Vendor A').locator('button').click()
    reference = p.locator('[data-qa-reference=eval]')
    reference.select_option('none')
    p.click(f'[data-inspect="{screen.a}"]')
    p.click('#cmp-task')
    p.locator('#web-comparison .cmp-heading button').first.click()
    expect(p.locator('#qa-return')).to_have_text('返回质量评估')
    p.click('#qa-return')
    expect(reference).to_be_visible()
    expect(reference).to_have_value('none')
    expect(p.locator(f'[data-inspect="{screen.a}"]')).to_be_focused()


def test_poll_retest_without_reloading_completed_report(console, screen):
    p, a, b = screen.page, screen.a, screen.b
    select = p.locator(f'[data-compare-task="{a}"]')
    other = p.locator(f'[data-view-task="{b}"]')
    select.check()
    p.click('#cmp-clear')
    expect(select).not_to_be_checked()
    select.check()
    other.focus()
    previous = other.element_handle()
    with p.expect_response('**/api/tasks'):
        p.evaluate('window.pollers[2000]()')
    expect(other).to_be_focused()
    assert previous.evaluate('el=>el.isConnected')
    expect(select).to_be_checked()
    p.click(f'[data-view-task="{a}"]')
    expect(p.locator('#task-measurement')).to_contain_text('75.00%')
    report = p.locator('#task-measurement').element_handle()
    records = p.locator('#web-task-results .rt-records')
    expect(records).to_have_count(0)
    child = _retest(console, a, 'arxivmath')
    p.evaluate('window.pollers[2000]()')
    expect(records).to_contain_text(child[:8])
    records.locator('summary').click()
    link = records.locator(f'[data-view-task="{child}"]')
    link.focus()
    second = _retest(console, a, 'arxivmath', status='failed')
    p.evaluate('window.pollers[2000]()')
    expect(records).to_contain_text(second[:8])
    expect(link).to_be_focused()
    assert report.evaluate('el=>el.isConnected')
    assert screen.counts[f'/api/tasks/{a}'] == screen.counts[f'/api/tasks/{a}/logs'] == 1
    p.click('#qa-return')
    expect(select).to_be_checked()


def test_monitor_uses_server_time_and_breaks_gaps(screen):
    p = screen.page
    # Observe the actual CPU curve drawn on the canvas, including discontinuities.
    p.evaluate("""() => {
      const ctx = document.getElementById('web-chart-cpu').getContext('2d');
      window.graph = {frames:0,segments:[],labels:[]};
      for (const k of ['clearRect','fillText','beginPath','lineTo','stroke']){
        const original=ctx[k].bind(ctx);
        ctx[k]=(...args)=>{
          if(k==='clearRect'){graph.frames++;graph.segments=[];graph.labels=[];}
          if(k==='fillText')graph.labels.push(args[0]);
          if(k==='beginPath')graph.points=[];
          if(k==='lineTo')graph.points.push(args[0]);
          if(k==='stroke' && ctx.lineWidth===2)graph.segments.push([...graph.points]);
          return original(...args);
        };
      }
    }""")
    p.click('[data-stage="5"]')
    p.wait_for_function('graph.frames===1')
    assert '90 秒前' in p.evaluate('graph.labels')
    for t in (1000, 1002, 1180):
        screen.sample['timestamp'] = t
        with p.expect_response('**/api/system/stats'):
            p.evaluate('window.pollers[1000]()')
    p.wait_for_function('graph.frames>=3')
    assert p.evaluate('graph.frames') == 3
    first, last = p.evaluate('graph.segments')
    assert len(first) == 2 and len(last) == 1
    assert (first[1] - first[0]) / (last[0] - first[0]) == pytest.approx(2/180)
    expect(p.locator('#web-sys-net-detail')).to_contain_text('↓—')
    screen.sample['timestamp'] = 1183
    p.evaluate('window.pollers[1000]()')
    p.wait_for_function('graph.frames===4')
    assert [len(row) for row in p.evaluate('graph.segments')] == [2]
    expect(p.locator('#web-sys-net-detail')).to_contain_text('↓2 KB/s')
