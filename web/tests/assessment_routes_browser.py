"""The model view restores only choices, never cached scores or a different batch."""
from playwright.sync_api import expect

from web.tests.navigation_browser import screen
from web.tests.test_assessment_logic import _run, _score
from web.tests.test_compare_eval import _publish
from web.tests.test_retest_assessment import _retest
from web.tests.test_versioned_baselines import console


def test_restore_assessment_filters_and_report_history(console, screen):
    _, store, _ = console
    p = screen.page
    # Make the selected model non-default and the selected batch non-latest.
    other = _run(console, provider='Other')
    store.task_update(other, spec=dict(store.task(other)['spec'], standard_model='aaa'))
    _publish(store, other, _score(.4))
    newer = _run(console, provider='Vendor A')
    _publish(store, newer, _score(.64))
    _publish(store, _retest(console, screen.a, 'arxivmath'), _score(.70))
    p.click('[data-history-view=models]')
    p.select_option('#qa-model', 'glm-5.4')
    p.reload()
    expect(p.locator('#qa-model')).to_have_value('glm-5.4')
    p.locator('#qa-models tr', has_text='Vendor A').locator('button').click()
    p.select_option('#qa-supplier-eval', screen.a)
    expect(p.locator('[data-qa-retests=eval]')).to_be_checked()
    p.select_option('#qa-reference-eval', 'none')
    expect(p.locator('#qa-eval .qa-grades')).not_to_contain_text('原厂实测')
    p.uncheck('[data-qa-retests=eval]')
    expect(p.locator('#qa-eval')).to_contain_text('75.00%')
    p.click('[data-qa-mode=perf]')
    p.click('#qa-rank [data-focus=perf-P50]')
    p.click('#qa-metrics [data-focus=columns]')
    p.get_by_label('ITL', exact=True).check()
    p.keyboard.press('Escape')
    assert 'Vendor' not in p.url and 'glm-5.4' not in p.url
    assert 'fixture.example' not in p.evaluate('JSON.stringify(history.state)')
    p.reload()
    expect(p.locator('#qa-rank [aria-pressed=true]')).to_have_text('P50')
    expect(p.locator('#qa-metrics')).to_contain_text('ITL')
    p.click('[data-qa-mode=eval]')
    expect(p.locator('#qa-supplier-eval')).to_have_value(screen.a)
    expect(p.locator('#qa-reference-eval')).to_have_value('none')
    expect(p.locator('[data-qa-retests=eval]')).not_to_be_checked()
    p.click(f'[data-inspect="{screen.a}"]')
    expect(p.locator('#task-measurement')).to_contain_text('75.00%')
    p.go_back()
    expect(p.locator('#qa-eval')).to_be_visible()
    expect(p.locator('#qa-reference-eval')).to_have_value('none')
    p.go_forward()
    expect(p.locator('#task-measurement')).to_be_visible()
    p.reload()
    expect(p.locator('#qa-return')).to_have_text('返回质量评估')
    p.click('#qa-return')
    expect(p.locator('#qa-supplier-eval')).to_have_value(screen.a)
    expect(p.locator('#qa-reference-eval')).to_have_value('none')
    expect(p.locator('[data-qa-retests=eval]')).not_to_be_checked()


def test_missing_assessment_does_not_switch_target(console, screen):
    _, store, _ = console
    p = screen.page
    p.click('[data-history-view=models]')
    p.locator('#qa-models tr', has_text='Vendor B').locator('button').click()
    expect(p.locator('#qa-supplier-eval')).to_have_value(screen.b)
    store.execute('DELETE FROM tasks WHERE id=?', (screen.b,))
    p.reload()
    expect(p.locator('#qa-model')).to_be_visible()
    expect(p.locator('#web-error')).to_contain_text('已不可用')
    expect(p.locator('#qa-supplier-eval')).to_have_count(0)


def test_delayed_assessment_does_not_navigate_after_back(screen):
    p = screen.page
    p.click('[data-history-view=models]')
    button = p.locator('#qa-models tr', has_text='Vendor A').locator('button')
    path = '/api/assessments/' + button.get_attribute('data-assess')
    screen.blocked.add(path)
    with p.expect_request('**'+path+'*'):
        button.click()
    p.go_back()
    expect(p.locator('#qa-tasks')).to_be_visible()
    url = p.url
    with p.expect_response('**'+path+'*') as response:
        screen.release(path)
    response.value.finished()
    expect(p.locator('#qa-tasks')).to_be_visible()
    assert p.url == url
