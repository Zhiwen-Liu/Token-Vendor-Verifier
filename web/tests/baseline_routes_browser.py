"""Read-only Chrome checks for baseline routes, including page-local selections."""
from playwright.sync_api import expect

from web.tests.interface_state_browser import browser_page
from web.tests.perf_browser import seed_performance
from web.tests.test_review_regressions import BASE, BASIC, STREAM, record
from web.tests.test_versioned_baselines import console


def test_baseline_source_filters_and_history(console):
    client, _, _ = console
    seed_performance(console)
    with browser_page(client) as page:
        page.click('[data-stage="6"]')
        page.click('[data-bl-tab="eval"]')
        page.click('#ev-models')
        page.click('.tvv-eval-picker [name="clear"]')
        page.locator('.tvv-eval-picker input[type="checkbox"]').first.check()
        page.click('.tvv-eval-picker [type="submit"]')
        page.reload()
        expect(page.locator('#ev-models')).to_have_text('已选模型 (1)')

        page.click('[data-eval-source="measured"]')
        page.select_option('#ev-origin', 'vendor_test')
        page.reload()
        expect(page.locator('#ev-origin')).to_have_value('vendor_test')
        expect(page.locator('#ev-origin')).to_be_visible()
        assert page.url.endswith('#/baselines/eval/measured')
        page.click('[data-bl-tab="perf"]')
        page.select_option('#pf-band', '128_200k')
        page.click('[data-pf-source="measured"]')
        page.select_option('#pf-model', 'glm-5.4')
        page.select_option('#pf-bucket', '32k')
        assert page.url.endswith('#/baselines/perf/measured')
        page.reload()
        expect(page.locator('#pf-bucket')).to_have_value('32k')
        expect(page.locator('#pf-grid')).to_contain_text('74.8')
        page.go_back()
        expect(page.locator('#pf-band')).to_be_visible()
        expect(page.locator('#pf-band')).to_have_value('128_200k')
        page.go_back()
        expect(page.locator('#ev-origin')).to_be_visible()
        expect(page.locator('#ev-origin')).to_have_value('vendor_test')
        page.go_forward()
        expect(page.locator('#pf-band')).to_be_visible()
        expect(page.locator('#pf-band')).to_have_value('128_200k')


def test_archive_evidence_versions_and_plan_restore_without_writes(console):
    client, store, _ = console
    _, saved = record((client, store), 'model-a', 'Archive A')
    aid = saved['archive']['id']
    task, _ = record((client, store), 'model-a', cases=[STREAM])
    response = client.post(BASE + '/from-task', json={'task_id':task['id'], 'archive_id':aid})
    assert response.status_code == 201
    record((client, store), 'model-b', 'Archive B')
    with browser_page(client) as page:
        page.click('[data-stage="6"]')
        page.select_option('#web-arc-model', 'model-a')
        page.click('button[data-arc-protocol="openai"]')
        page.click(f'[data-arc-view-case][data-case-id="{BASIC}"]')
        evidence = page.locator('.th-evidence-pre').first
        expect(evidence).to_be_visible()
        assert page.url.endswith('#/baselines/interface/cases')
        page.reload()
        expect(evidence).to_be_visible()
        expect(page.locator('#web-arc-model')).to_have_value('model-a')
        page.go_back()
        expect(page.locator('[data-arc-view-case]')).to_have_count(2)
        page.go_forward()
        expect(evidence).to_be_visible()
        page.click('[data-arc-back-list]')
        expect(page.locator('[data-arc-view-case]')).to_have_count(2)
        page.click('nav [data-arc-tab="versions"]')
        page.click('[data-arc-diff]')
        expect(page.locator('#arc-view')).to_contain_text('新增 1')
        page.reload()
        expect(page.locator('#arc-view')).to_contain_text('新增 1')
        page.click('nav [data-arc-tab="plan"]')
        page.click('[data-arc-plan="refresh"]')
        scope = page.locator('input[data-arc-protocol="openai"]')
        scope.check()
        page.reload()
        expect(scope).to_be_checked()
        expect(page.locator('[data-arc-count]')).to_contain_text('已选 2 项')
        assert page.url.endswith('#/baselines/interface/plan')
