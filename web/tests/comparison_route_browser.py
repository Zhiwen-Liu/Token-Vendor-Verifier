"""A comparison survives tab-local history traversal, never a document reload."""
from playwright.sync_api import expect

from web.tests.navigation_browser import screen
from web.tests.test_versioned_baselines import console


def test_back_forward_keeps_comparison_but_reload_clears_batches(screen):
    page, a, b = screen.page, screen.a, screen.b
    for tid in (a, b):
        page.check(f'[data-compare-task="{tid}"]')
    page.click('#cmp-selected')
    host = page.locator('#web-comparison')
    table = host.get_by_role('table', name='效果评测批次对比')
    table.get_by_text('75.00%').click()
    expect(host.locator('#cmp-eval-detail')).to_be_visible()
    assert page.url.endswith('#/history/compare/eval')
    # Keep transient task IDs out of the URL and browser history state.
    assert not any(tid in page.evaluate('JSON.stringify(history.state)') for tid in (a, b))
    reads = screen.counts['/api/comparisons/eval']
    table.locator(f'[data-focus="report-{a}"]').click()
    expect(page.locator('#cmp-resume')).to_be_visible()
    page.go_back()
    expect(host.locator('#cmp-eval-detail')).to_be_visible()
    page.go_forward()
    expect(page.locator('#cmp-resume')).to_be_visible()
    page.click('[data-stage="5"]')
    page.go_back()
    expect(page.locator('#cmp-resume')).to_be_visible()
    page.go_back()
    page.go_back()
    expect(page.locator('[data-history-tab=eval]')).to_have_attribute('aria-pressed', 'true')
    expect(page.locator('#web-history-rows')).to_be_visible()
    page.go_forward()
    expect(host.locator('#cmp-eval-detail')).to_be_visible()
    assert screen.counts['/api/comparisons/eval'] == reads
    page.reload()
    expect(page.locator('#web-history-rows')).to_be_visible()
    expect(page.locator(f'[data-compare-task="{a}"]')).not_to_be_checked()
    expect(page.locator('#cmp-selected')).to_be_disabled()
    assert screen.counts['/api/comparisons/eval'] == reads


def test_back_forward_keeps_picker_and_refresh_returns_to_origin(screen):
    page, a, b = screen.page, screen.a, screen.b
    page.click(f'[data-view-task="{a}"]')
    page.click('[data-task-tab=config]')
    page.click('#cmp-task')
    second = page.locator(f'#web-comparison [data-batch="{b}"]')
    second.check()
    page.go_back()
    expect(page.locator('#web-task-config')).to_be_visible()
    page.go_forward()
    expect(second).to_be_checked()
    page.reload()
    expect(page.locator('#web-task-config')).to_be_visible()
    expect(page.locator('#cmp-resume')).to_be_hidden()
    assert page.url.endswith(f'#/tasks/{a}/config')


def test_late_comparison_cannot_replace_revisited_picker(screen):
    page = screen.page
    page.click('#cmp-by-provider')
    for tid in (screen.a, screen.b):
        page.check(f'#web-comparison [data-batch="{tid}"]')
    path = '/api/comparisons/eval'
    screen.blocked.add(path)
    with page.expect_request('**'+path):
        page.click('#web-comparison [data-focus=start]')
    page.go_back()
    page.go_forward()
    second = page.locator(f'#web-comparison [data-batch="{screen.b}"]')
    second.uncheck()
    with page.expect_response('**'+path):
        screen.release(path)
    expect(second).not_to_be_checked()
    expect(page.locator('#web-comparison [data-focus=start]')).to_be_disabled()
