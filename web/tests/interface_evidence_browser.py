"""Exercise the same self-contained evidence assets in a downloaded report and a sandboxed frame."""
import json

from playwright.sync_api import expect, sync_playwright

from tvv.consistency.report import render
from web.assessment_html import render as combined
from web.tests.test_interface_evidence import TASK


def test_wire_report_clipboard_reload_and_print(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    folder.mkdir(parents=True)
    large = '请求正文' + 'x' * 65000 + '结尾'
    case = {'id': 'openai__fixture', 'name': '双侧摘要', 'protocol': 'openai',
            'comparison': {'status': 'consistent', 'differences': []}}
    for side in ('a', 'b'):
        case['platform_' + side] = {'evidence': [{
            'url': f'https://{side}.invalid/chat/completions',
            'request': {'model': side, 'messages': [{'role': 'user', 'content': large}]},
            'raw': '{"value":"raw-' + side + '"}', 'status': 200, 'observed': {'text': 'answer-' + side},
        }]}
    summary = {'operation': 'direct', 'cases': [case], 'spec': {'model': 'model', 'case_ids': [case['id']]}}
    (folder / 'summary.json').write_text(json.dumps(summary))
    html = render(folder, TASK)
    offline = tmp_path / 'report.html'
    offline.write_text(html)
    paired = tmp_path / 'combined.html'
    task = {**TASK, 'model': 'model', 'created': '2026-12-01T00:00:00Z'}
    item = {'task': task, 'source': task, 'data': {}, 'info': {}, 'folder': tmp_path}
    paired.write_text(''.join(combined({'consistency': item}, task, None)))

    errors = []

    def intercept(route):
        url = route.request.url
        if url == 'http://testserver/':
            return route.fulfill(content_type='text/html', body='<iframe src="/report" width="950" height="800"></iframe>')
        if url == 'http://testserver/report':
            csp = ("sandbox allow-scripts allow-downloads allow-modals; default-src 'none'; "
                   "script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none'; frame-ancestors 'self'")
            return route.fulfill(content_type='text/html; charset=utf-8', body=html,
                                 headers={'Content-Security-Policy': csp})
        if url.startswith('file:'):
            return route.continue_()
        errors.append(url)
        return route.abort()

    def exercise(ctx, sandbox=False):
        ctx.evaluate('() => window.tvvWireReady')
        expect(ctx.locator('.wire-step')).to_have_count(1)
        expect(ctx.locator('.wire-card').first).to_contain_text('answer-a')
        expect(ctx.locator('.wire-card').last).to_contain_text('answer-b')
        expect(ctx.locator('.wire-raw')).to_have_count(2)
        expect(ctx.locator('.wire-panel:visible')).to_have_count(0)
        ctx.locator('.wire-step>summary').click()
        expect(ctx.locator('.wire-raw[open]')).to_have_count(0)
        expect(ctx.locator('.wire-panel:visible')).to_have_count(1)
        # Keep the user's real clipboard untouched. Exercise both clipboard paths in the page.
        ctx.evaluate("""fallback => {
          Object.defineProperty(navigator, 'clipboard', {value: fallback ? undefined : {
            writeText: text => {window.copied = text;return Promise.resolve();}
          }});
          document.execCommand = cmd => {window.copied = window.getSelection().toString();return cmd === 'copy';};
        }""", sandbox)
        for side, index in [('b', 1), ('a', 0)]:
            ctx.locator(f'button[data-wire-select="{index}"]').click()
            ctx.locator('.wire-panel:visible [data-wire-copy]').click()
            body = json.loads(ctx.evaluate('window.copied'))
            assert body['model'] == side and body['messages'][0]['content'] == large
        ctx.locator('.wire-raw>summary').first.click()
        ctx.locator('.wire-raw[open] button').click()
        assert ctx.evaluate('window.copied') == '{"value":"raw-a"}'

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(5000)
        page.route('**/*', intercept)
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        for file in (offline, paired):
            page.goto(file.as_uri())
            page.reload()
            exercise(page)
            if file == offline:
                page.fill('#search', 'no-such-case')
                expect(page.locator('.case')).to_be_hidden()
            page.evaluate("""() => window.addEventListener('beforeprint',()=>{
               window.printing = {
                 folded: document.querySelectorAll('details:not([open])').length,
                 hidden: document.querySelectorAll('.case[hidden]').length,
                 panels: [...document.querySelectorAll('.wire-panel')].filter(p=>p.offsetWidth>0).length
               };
            })""")
            page.emulate_media(media='print')
            assert len(page.pdf(format='A4')) > 10000
            assert page.evaluate('window.printing') == {'folded': 0, 'hidden': 0, 'panels': 2}
            page.emulate_media(media='screen')
            if file == offline:
                expect(page.locator('.case')).to_be_hidden()
                page.fill('#search', '')
            expect(page.locator('.wire-step[open]')).to_have_count(1)
            expect(page.locator('.wire-raw[open]')).to_have_count(1)
            expect(page.locator('.wire-panel:visible')).to_have_count(1)
        page.goto('http://testserver/')
        page.reload()
        frame = page.frames[1]
        exercise(frame, sandbox=True)
        frame.evaluate('document.execCommand = () => false')
        frame.locator('.wire-raw[open] button').click()
        expect(frame.locator('.wire-raw[open] [role=status]')).to_contain_text('已选中，请手动复制')
        assert frame.evaluate('window.getSelection().toString()') == '{"value":"raw-a"}'
        assert not errors
        browser.close()
