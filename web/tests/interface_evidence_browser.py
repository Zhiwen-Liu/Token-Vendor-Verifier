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
            'url': f'https://{side}.invalid/chat/completions?signature=private-query',
            'request_headers': {'Authorization': 'Bearer private-key', 'Content-Type': 'application/json'},
            'response_headers': {'X-Request-ID': f'id-{side}', 'Set-Cookie': 'private-cookie'},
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
    perf = {**item, 'data': {'stages': []}}
    paired.write_text(''.join(combined({'consistency': item, 'perf': perf}, task, None)))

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
        expect(ctx.locator('.wire-step-tabs')).to_have_count(0)
        expect(ctx.locator('#wire-appendix')).to_have_count(0)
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
            page.fill('#search', 'no-such-case')
            expect(page.locator('[data-wire-case]')).to_be_hidden()
            page.evaluate("""() => window.addEventListener('beforeprint',()=>{
               const appendix = document.querySelector('#wire-appendix');
               const raw = [...appendix.querySelectorAll('pre')].map(pre => pre.textContent);
               const body = document.querySelector('[data-wire-case]');
               window.printing = {
                 folded: document.querySelectorAll('details:not([open])').length,
                 visible: body.offsetWidth > 0,
                 summaryCount: body.querySelectorAll('.wire-card').length,
                 inBody: body.querySelectorAll('.wire-code').length,
                 panels: [...appendix.querySelectorAll('.wire-panel')].filter(p=>p.offsetWidth>0).length,
                 overflow: [...appendix.querySelectorAll('pre')].some(p=>p.scrollWidth>p.clientWidth+1),
                 afterReport: !!((document.querySelector('#qr-perf') || body)
                    .compareDocumentPosition(appendix) & Node.DOCUMENT_POSITION_FOLLOWING),
                 raw
               };
            }, {once:true})""")
            page.emulate_media(media='print')
            assert len(page.pdf(format='A4')) > 10000
            result = page.evaluate('window.printing')
            blocks = result.pop('raw')
            assert result == dict(folded=0, visible=True, summaryCount=2, inBody=0, panels=2,
                                  overflow=False, afterReport=True)
            assert 'application/json' in ''.join(blocks)
            assert 'private-' not in ''.join(blocks)
            for side in ('a', 'b'):
                data = case['platform_' + side]['evidence'][0]
                assert f'https://{side}.invalid/chat/completions' in blocks
                assert json.dumps(data['request'], indent=2, ensure_ascii=False) in blocks
                assert data['raw'] in blocks
                assert f'id-{side}' in ''.join(blocks)
            page.emulate_media(media='screen')
            expect(page.locator('#wire-appendix')).to_have_count(0)
            expect(page.locator('#search')).to_have_value('no-such-case')
            expect(page.locator('[data-wire-case]')).to_be_hidden()
            page.fill('#search', '')
            expect(page.locator('.wire-step[open]')).to_have_count(1)
            expect(page.locator('.wire-raw[open]')).to_have_count(1)
            expect(page.locator('.wire-panel:visible')).to_have_count(1)
            expect(page.locator('[data-wire-select="0"]')).to_have_attribute('aria-pressed', 'true')
            page.locator('[data-wire-select="1"]').click()
            page.locator('.wire-panel:visible [data-wire-copy]').click()
            assert json.loads(page.evaluate('window.copied')) == case['platform_b']['evidence'][0]['request']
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


def test_record_print_restores_selected_step_and_links_fallback(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    folder.mkdir(parents=True)

    def exchange(raw):
        return dict(status=200, url='https://mock.invalid/v1/messages',
                    request={'model': 'mock', 'messages': [{'role': 'user', 'content': 'test'}]},
                    raw=raw, observed={'text': raw})

    # One side, two steps and a fallback that must not be mistaken for step 2.
    step1 = exchange('first')
    step1['fallback_attempt'] = exchange('fallback')
    step2 = exchange('data: hello\r\n\r\ndata: [DONE]\r\n\r\n')
    step2['stream'] = True
    cases = [dict(id='anthropic__two', name='多步用例', capture_status='complete', evidence=[step1, step2]),
             dict(id='anthropic__one', name='未完整采集', capture_status='partial', evidence=[exchange('partial')])]
    summary = dict(operation='record', cases=cases, spec=dict(case_ids=[c['id'] for c in cases]))
    (folder / 'summary.json').write_text(json.dumps(summary))
    offline = tmp_path / 'record.html'
    offline.write_text(render(folder, TASK))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True, args=['--disable-background-networking'])
        page = browser.new_page(offline=True)
        page.set_default_timeout(4000)
        page.goto(offline.as_uri())
        page.locator('[data-wire-filter=complete]').click()
        current = page.locator('.wire-step:visible')
        expect(current).to_have_count(1)
        tabs = page.locator('.wire-step-tabs [data-wire-step-select]')
        expect(tabs).to_have_count(3)
        tabs.nth(1).click()
        expect(current).to_contain_text('fallback')
        tabs.last.click()
        expect(current).to_have_attribute('data-wire-step-label', '步骤 2')
        current.locator('summary').first.click()
        expect(current.locator('.wire-raw[open]')).to_have_count(0)
        page.emulate_media(media='print')
        for _ in range(2):
            page.evaluate('window.dispatchEvent(new Event("beforeprint"))')
        expect(page.locator('#wire-appendix')).to_have_count(1)
        expect(current).to_have_count(4)
        expect(page.locator('.wire-step-tabs:visible')).to_have_count(0)
        links = page.locator('.wire-appendix-ref')
        expect(links).to_have_count(4)
        for index, ev in enumerate((step1, step1['fallback_attempt'], step2, cases[1]['evidence'][0])):
            target = page.locator(links.nth(index).get_attribute('href'))
            expect(target).to_be_visible()
            expect(target.locator('h4')).to_contain_text('#01' if index < 3 else '#02')
            assert target.locator('.wire-raw pre').text_content() == ev['raw']
        expect(page.locator('.wire-appendix-step h4').nth(1)).to_contain_text('回退')
        page.evaluate('window.dispatchEvent(new Event("afterprint"))')
        page.emulate_media(media='screen')
        expect(links).to_have_count(0)
        expect(current).to_have_attribute('data-wire-step-label', '步骤 2')
        expect(tabs.last).to_have_attribute('aria-pressed', 'true')
        expect(page.locator('.wire-step[open]')).to_have_count(1)
        expect(page.locator('.wire-raw[open]')).to_have_count(0)
        expect(page.locator('.wire-directory a[data-wire-jump]:visible')).to_have_count(1)
        # Saving the offline page again must keep every SSE line ending and bind the tabs once.
        saved = tmp_path / 'saved-again.html'
        with page.expect_download() as download:
            page.locator('#export-html').click()
        download.value.save_as(saved)
        page.goto(saved.as_uri())
        expect(tabs).to_have_count(3)
        assert page.locator('[data-wire-step-label="步骤 2"] .wire-raw pre').text_content() == step2['raw']
        browser.close()


def test_problem_index_filters_jumps_and_print_all(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    folder.mkdir(parents=True)
    issues = {3:'different',4:'inconclusive',19:'different'}
    cases = [{'id':f'openai__sample_{n}', 'protocol':'openai', 'name':f'用例 {n}',
              'group': 'special' if n == 19 else 'common',
              'comparison':{'status':issues.get(n,'consistent'),'severity':{3:'C',19:'A'}.get(n),
                            'differences':[], 'is_default': n == 19,
                            'observations': [{'name':'观察'}] if n in (1, 19) else []}} for n in range(1,31)]
    summary = {'operation':'direct', 'cases':cases, 'spec':{'case_ids':[c['id'] for c in cases]}}
    (folder / 'summary.json').write_text(json.dumps(summary))
    task = {**TASK, 'model':'model', 'created':'2026-12-01T00:00:00Z'}
    article = {'task':task, 'source':task, 'data':{}, 'info':{}, 'folder':tmp_path}
    standalone, downloaded, exported = tmp_path/'task.html', tmp_path/'downloaded.html', tmp_path/'export.html'
    standalone.write_text(render(folder, task))
    downloaded.write_text(''.join(combined({'consistency':article}, None, None)))
    exported.write_text(''.join(combined({'consistency':article}, task, None)))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome',headless=True,args=['--disable-background-networking'])
        page = browser.new_page(service_workers='block')
        page.set_default_timeout(4000)
        errors = []
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        directory = page.locator('.wire-directory a[data-wire-jump]:visible')
        details = page.locator('[data-wire-case]:visible')

        def selected(number):
            expect(details).to_have_count(1)
            expect(details).to_have_id(f'case-{number:03}')
            expect(page.locator('.wire-directory a[aria-current=true]:visible')).to_have_attribute(
                'href', f'#case-{number:03}')

        for doc in (standalone, downloaded, exported):
            page.goto(doc.as_uri())
            selected(19)
            expect(directory).to_have_count(30)
            expect(directory.first).to_have_attribute('href','#case-019')
            expect(page.locator('.wire-index')).to_be_hidden()
            page.evaluate('location.hash="case=openai__sample_19"')
            expect(page.locator('#case-019')).to_be_focused()
            expect(page.locator('#case-019')).to_be_in_viewport()
            page.locator('#case-019 a[href="#wire-overview"]').click()
            expect(page.locator('#wire-overview')).to_be_in_viewport()
            for width in [1280, 390, 320]:
                page.set_viewport_size(dict(width=width,height=900))
                assert page.locator('#wire-overview').evaluate('el=>el.scrollWidth<=el.clientWidth'), width
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
                if width <= 390:
                    picker = page.locator('select.wire-mobile-case')
                    expect(picker).to_be_visible()
                    picker.select_option('case-004')
                    expect(details).to_have_id('case-004')
                    picker.select_option('case-019')
                    expect(details).to_have_id('case-019')
            page.set_viewport_size(dict(width=1280,height=900))
            selected(19)
            expect(page.get_by_role('link', name='定位首个不一致')).to_have_attribute('href','#case-019')
            for query in ('#19', '默认行为', 'openai__sample_19'):
                page.fill('#search', query)
                expect(directory).to_have_count(1)
                selected(19)
            for key, count in [('observation', 2), ('default', 1), ('A', 1), ('inconclusive', 1)]:
                page.locator('[data-wire-filter='+key+']').click()
                expect(directory).to_have_count(count)
                expect(details).to_have_count(1)
            page.fill('#search','no-match')
            expect(directory).to_have_count(0)
            expect(details).to_have_count(0)
            expect(page.locator('#empty')).to_be_visible()
            page.locator('[data-wire-filter=different]').click()
            expect(directory).to_have_count(2)
            expect(page.locator('#search')).to_have_value('')
            expect(page.locator('#status')).to_have_value('different')
            directory.first.click()
            expect(page.locator('#case-019')).to_be_focused()
            page.locator('#case-019').get_by_role('link', name='下一项不一致').click()
            expect(page.locator('#case-003')).to_be_focused()
            page.locator('#case-003').get_by_role('link', name='上一项不一致').click()
            expect(page.locator('#case-019')).to_be_in_viewport()
            page.locator('.wire-directory [data-wire-move=next]').click()
            selected(3)
            page.emulate_media(media='print')
            page.evaluate('window.dispatchEvent(new Event("beforeprint"))')
            expect(details).to_have_count(30)
            expect(directory).to_have_count(0)
            expect(page.locator('.wire-issue-link:visible')).to_have_count(3)
            page.evaluate('window.dispatchEvent(new Event("afterprint"))')
            page.emulate_media(media='screen')
            expect(directory).to_have_count(2)
            selected(3)
            expect(page.locator('#status')).to_have_value('different')
            page.locator('.wire-directory [data-wire-move=prev]').click()
            selected(19)
            page.evaluate('location.hash="case=openai__sample_4"')
            expect(page.locator('#case-004')).to_be_focused()
            selected(4)
            expect(directory).to_have_count(30)
            page.locator('[data-wire-filter=inconclusive]').click()
            expect(directory).to_have_count(1)
            page.locator('[data-wire-filter=""]').click()
            expect(directory).to_have_count(30)
            page.fill('#search', '#03')
            expect(directory).to_have_count(1)
            selected(3)
            page.fill('#search', '')
            page.select_option('#group', 'special')
            expect(directory).to_have_count(1)
            selected(19)
            page.select_option('#group', '')
            page.select_option('#status', 'A')
            expect(directory).to_have_count(1)
            selected(19)
        assert not errors
        browser.close()
