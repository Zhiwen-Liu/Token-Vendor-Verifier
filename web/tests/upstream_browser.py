"""Optional Chrome regression. All application and upstream requests stay in the test process."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import expect, sync_playwright

from web.tests.test_upstream_eval import upstream
from web.tests.test_versioned_baselines import console


def test_manual_upstream_review(console, upstream):
    client, _, _ = console
    errors, posts = [], []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.netloc != 'testserver' or (req.method != 'GET' and not (
                req.method == 'POST' and url.path.startswith('/api/official-baselines/'))):
            errors.append((req.method, req.url))
            return route.abort()
        if req.method == 'POST':
            posts.append(url.path)
        res = client.request(req.method, url.path, params=url.query, json=req.post_data_json)
        if res.status_code >= 400:
            errors.append((req.method, req.url, res.status_code))
        route.fulfill(status=res.status_code, body=res.content, content_type=res.headers['content-type'])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*', serve)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto('http://testserver/')
        page.click('[data-stage="6"]')
        for mode, key, save, name in [('eval', 'ev', 'ok', 'README.md'), ('perf', 'pf', 'save', 'sla_eval.py')]:
            source = 'eval' if mode == 'eval' else 'pf'

            def el(field):
                return page.locator(f'#{key}-{field}')

            before = len(upstream['requests'])
            page.click(f'[data-bl-tab="{mode}"]')
            page.click(f'[data-{source}-source="official"]')
            expect(el('update')).to_be_visible()
            expect(el('status')).to_contain_text('尚无检查记录')
            assert len(upstream['requests']) == before
            el('update').click()
            dialog = el('dialog')
            expect(dialog).to_contain_text(name)
            expect(dialog).to_contain_text('更新 1')
            expect(el('version')).to_have_value('2026-12-16')
            assert len(upstream['requests']) == before + 3
            for width in (1366, 390, 320):
                page.set_viewport_size(dict(width=width, height=900))
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                assert dialog.evaluate('x => x.scrollWidth <= x.clientWidth')
                if directory := os.environ.get('TVV_UPSTREAM_SCREENSHOTS'):
                    dialog.screenshot(path=Path(directory) / f'{mode}-{width}.png')
            page.set_viewport_size(dict(width=1366, height=900))
            if mode == 'eval':
                dialog.locator('.up-excel summary').click()
                expect(dialog.locator('.up-excel')).to_contain_text('glm-5.3')
            else:
                expect(dialog.locator('.up-excel')).to_contain_text('不可直接比较')
            el('close').click()
            expect(el('review')).to_contain_text('查看更新')
            el('review').click()
            el(save).click()
            expect(dialog).to_be_hidden()
            expect(el('version')).to_have_value('2026-12-16_140000_aaaaaaaa')
            el('version').select_option('2026-12-01')
            el('activate').click()
            expect(dialog).to_contain_text('切换默认')
            el('cancel').click()
            expect(el('status')).to_contain_text('aaaaaaaa')
            el('activate').click()
            el(save).click()
            expect(dialog).to_be_hidden()
            expect(el('status')).to_contain_text('默认版 2026-12-01')
            assert len(upstream['requests']) == before + 3
            el('update').click()
            expect(dialog).to_contain_text('最新已收录版')
            expect(el(save)).to_have_count(0)
            el('close').click()
            page.click(f'[data-{source}-source="measured"]')
            expect(el('update')).to_be_hidden()
            expect(el('message')).to_be_hidden()
        assert len(posts) == 8

        # Reproduce the externally loaded table in Tencent's December 17 release.
        upstream.update(sha='5abb35d5482c30b8ca203990752cc822684a8ed6', date='2026-12-17T13:42:56Z',
                        perf='_ADMISSION_TABLES: dict = {}\n_ADMISSION_TABLES = _load_admission_tables()')
        page.click('[data-pf-source="official"]')
        page.click('#pf-update')
        dialog = page.locator('#pf-dialog')
        expect(dialog).to_contain_text('上游未公开性能基准')
        expect(dialog).to_contain_text('不可直接比较')
        expect(page.locator('#pf-save')).to_have_count(0)
        if directory := os.environ.get('TVV_UPSTREAM_SCREENSHOTS'):
            dialog.screenshot(path=Path(directory) / 'perf-external.png')
        page.click('#pf-close')
        expect(page.locator('#pf-status')).to_contain_text('上游未公开性能基准')
        upstream.update(failure=lambda _: httpx.Response(503))
        page.click('#pf-update')
        expect(dialog).to_contain_text('检查失败')
        expect(dialog).to_contain_text('503')
        expect(page.locator('#pf-save')).to_have_count(0)
        expect(page.locator('#pf-version')).to_have_value('2026-12-01')
        assert not errors
        browser.close()
