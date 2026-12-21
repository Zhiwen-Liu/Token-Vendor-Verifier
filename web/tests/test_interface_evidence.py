"""Evidence is captured once and reused without changing saved verdicts."""
import asyncio
import base64
import gzip
import json
import re

import httpx
import pytest

from tvv.consistency import evidence, report, wire
from tvv.consistency.runner import execute_pair
from web.interface_evidence import excel_sheets, html_fragment
from web.tests.test_interface import response, sse
from web.tests.test_interface_pair import A, B, pair_spec


TASK = {'id': 'offline-report', 'object': A, 'target_b': B}


def test_pair_wire_and_exports_are_safe_complete_and_read_only(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    seen = {}

    def reply(request):
        side = request.url.host[:1]
        seen[side] = json.loads(request.content)
        assert request.headers['authorization'] == 'Bearer actual-key-' + side
        assert request.url.params['signature'] == 'private-url-param'
        return httpx.Response(200, json=response('openai', 'OK', extra={
            'echo': 'actual-key-' + side, 'content_for_test': '</pre><script>bad()</script>',
        }), headers={'X-Request-ID': 'request-' + side, 'Set-Cookie': 'private-cookie',
                     'X-API-Key': 'private-header', 'X-Trace-ID': 'Bearer private-trace'})

    targets = [{**obj, 'url': f'https://{name}.fixture/v1?signature=private-url-param#secret-fragment'}
               for obj, name in [(A, 'a'), (B, 'b')]]
    asyncio.run(execute_pair(pair_spec(), *targets, ('actual-key-a', 'actual-key-b'), folder,
                             (httpx.MockTransport(reply), httpx.MockTransport(reply))))
    before = {p.name: p.read_bytes() for p in folder.glob('*.json')}
    combined = html_fragment(tmp_path, TASK)
    standalone = report.render(folder, TASK)
    sheets = excel_sheets(tmp_path, TASK)
    for output in [combined, standalone, json.dumps(sheets), b'\n'.join(before.values()).decode()]:
        for hidden in ('private-url-param', 'secret-fragment', 'private-cookie', 'private-header',
                       'private-trace', 'actual-key-a', 'actual-key-b'):
            assert hidden not in output
    for html in (combined, standalone):
        assert 'https://a.fixture/v1/chat/completions' in html
        assert '请求头（已移除鉴权信息）' in html and '响应头（节选）' in html
        assert 'X-Request-ID' in html and 'request-a' in html and 'request-b' in html
        assert '对照响应摘要' in html and '实测响应摘要' in html
        assert '选择完整请求体' in html and html.count('复制完整 JSON') == 2
        assert html.count('<details class="wire-raw">') == 2
        assert html.index('对照响应摘要') < html.index('请求 URL · POST')
        assert '</pre><script>bad()' not in html and '&lt;script&gt;bad()' in html
    assert 'beforeprint' in standalone and 'afterprint' in standalone and 'beforeprint' not in combined
    assert '对照 A 地址</dt><dd>https://a.fixture/v1</dd>' in combined
    assert '实测 B 地址</dt><dd>https://b.fixture/v1</dd>' in combined
    assert list(sheets) == ['接口一致性', '接口请求明细', '接口响应明细']
    assert [json.loads(row['请求体']) for row in sheets['接口请求明细']] == [seen['a'], seen['b']]
    assert [json.loads(row['响应头'])['X-Request-ID'] for row in sheets['接口响应明细']] == ['request-a', 'request-b']
    assert all(json.loads(row['响应体'])['echo'] == '[REDACTED]' for row in sheets['接口响应明细'])
    assert before == {p.name: p.read_bytes() for p in folder.glob('*.json')}


def test_stream_empty_arguments_and_identical_body_without_hidden_secrets(tmp_path):
    folder = tmp_path / 'work/consistency/results'
    folder.mkdir(parents=True)

    def side(argument):
        chunk = {'index': 0, 'function': {'name': 'read_slot', 'arguments': argument}}
        raw = sse([('', {'choices': [{'delta': {'tool_calls': [chunk]}, 'finish_reason': 'tool_calls'}]}),
                   ('', '[DONE]')]).replace('\n', '\r\n')
        return {'evidence': [{
            'url': 'http://user:private-user@fixture:8080/v1/chat/completions?key=private-url',
            'request_headers': {'Content-Type': 'application/json', 'Authorization': 'hidden-request'},
            'response_headers': {'X-Request-ID': 'trace-1', 'Cookie': 'hidden-response'},
            'status': 200, 'stream': True, 'wire_complete': True, 'complete': True,
            'request': {'model': 'model', 'messages': [{'role': 'user', 'content': 'hi'}], 'stream': True},
            'raw': raw, 'observed': wire.stream_result('openai', raw),
        }]}

    a, b = side('{"slot":"north"}'), side('')
    case = {'id': 'openai__tool', 'name': '工具', 'platform_a': a, 'platform_b': b,
            'comparison': {'status': 'different', 'severity': 'A', 'differences': []}}
    (folder / 'summary.json').write_text(json.dumps({'operation': 'direct', 'cases': [case]}))
    html = html_fragment(tmp_path, TASK)
    sheets = excel_sheets(tmp_path, TASK)
    assert '两侧共用' in html and html.count('复制完整 JSON') == 1
    assert '选择完整请求体' not in html
    visible = html.split('<details class="wire-step', 1)[1].split('</summary>', 1)[0]
    assert '工具参数 · arguments' in visible and 'read_slot' in visible
    assert '{&quot;slot&quot;:&quot;north&quot;}' in visible and '&quot;&quot;' in visible
    assert '未返回有效参数' in visible and '已收到 [DONE]' in visible
    assert 'SSE 原文' in html and '&#13;\n' in html
    assert 'http://fixture:8080/v1/chat/completions' in html
    assert sheets['接口响应明细'][1]['响应体'] == b['evidence'][0]['raw']
    for private in ('private-user', 'private-url', 'hidden-request', 'hidden-response'):
        assert private not in html and private not in json.dumps(sheets)


def test_frozen_reference_partial_and_missing_steps(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    folder.mkdir(parents=True)
    case = {'id': 'openai__test', 'name': '历史多步用例', 'comparison': {'status': 'inconclusive'}}
    reference = {'cases': [{'id': case['id'], 'evidence': [{'request': {'step': step}, 'raw': 'ok'}
                                                            for step in (1, 2)]}]}
    (tmp_path / 'reference.json').write_text(json.dumps(reference))
    (folder / 'summary.json').write_text(json.dumps({'operation': 'compare', 'cases': [case]}))
    (folder / (case['id'] + '.json')).write_text(json.dumps({
        'evidence': [{'raw': 'partial', 'stream': True, 'complete': False, 'error': '流式响应缺少终止事件'}],
    }))
    html = html_fragment(tmp_path, TASK)
    assert '响应片段（采集未完成）' in html and '步骤 2' in html
    sheets = excel_sheets(tmp_path, TASK)
    assert sheets['接口一致性'][0]['结果'] == '无法验证'
    requests = sheets['接口请求明细']
    assert [(r['步骤'], r['对象']) for r in requests] == [(1, '对照 A'), (1, '实测 B'), (2, '对照 A'), (2, '实测 B')]
    assert requests[0]['请求头'] == '未留存' and requests[0]['请求 URL'] == '未留存'
    assert json.loads(requests[2]['请求体']) == {'step': 2}
    assert all(requests[-1][key] == '未留存' for key in ('请求体', '请求头', '状态'))
    assert sheets['接口响应明细'][1]['响应体'] == 'partial'
    assert sheets['接口响应明细'][-1]['响应体'] == '未留存'


def test_long_request_and_response_are_lossless():
    body = {'model': 'test', 'text': '大型文本\n</pre><script>bad()</script>' * 5000}
    raw = 'response-' * 8500 + 'response-end'
    html = evidence.render_steps({'evidence': [{'request': body, 'raw': raw}]}, {}, False)
    payload = re.search(r'data-wire-gzip="([^"]+)"', html).group(1)
    assert json.loads(gzip.decompress(base64.b64decode(payload))) == body
    assert raw in html


def test_404_fallback_records_both_requests_for_single_side(tmp_path):
    def reply(request):
        if request.url.path == '/v1/messages':
            return httpx.Response(404, json={'error': 'not found'})
        return httpx.Response(200, json=response('anthropic'))

    ev = asyncio.run(wire.capture('https://fixture/v1', 'hidden-token', 'anthropic', {'model': 'test'},
                                  5, httpx.MockTransport(reply)))
    assert ev['status'] == 200 and ev['fallback_attempt']['status'] == 404
    assert ev['request_headers']['Anthropic-Version'] == '2023-06-01'
    assert 'hidden-token' not in json.dumps(ev)
    folder = tmp_path / 'artifacts/consistency'
    folder.mkdir(parents=True)
    (folder / 'summary.json').write_text(json.dumps({'operation': 'record', 'cases': [
        {'id': 'anthropic__test', 'name': '单侧采集', 'evidence': [ev], 'verdict': 'pass'},
    ]}))
    sheets = excel_sheets(tmp_path, TASK)
    assert [r['HTTP 状态码'] for r in sheets['接口响应明细']] == [200, 404]
    assert [r['请求 URL'] for r in sheets['接口请求明细']] == [
        'https://fixture/anthropic/v1/messages', 'https://fixture/v1/messages',
    ]
    assert '实测响应摘要' not in html_fragment(tmp_path, TASK)


def test_absent_records_and_symlink_boundaries(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    assert all(rows == [{'状态': '未留存'}] for rows in excel_sheets(tmp_path, TASK).values())
    private = tmp_path / 'private'
    private.mkdir()
    (private / 'summary.json').write_text(json.dumps({'cases': [{'id': 'hidden'}]}))
    folder.parent.mkdir()
    folder.symlink_to(private)
    with pytest.raises(ValueError, match='路径无效'):
        html_fragment(tmp_path, TASK)
    (tmp_path / 'case.json').symlink_to(private / 'summary.json')
    assert not report.read(tmp_path, 'case.json')
    assert not report.read(private, '../private/summary.json')


def test_problem_index_keeps_original_numbers_and_ungraded_cases(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    folder.mkdir(parents=True)
    cases = [
        {'id':'openai__ok','name':'一致用例','comparison':{'status':'consistent'}},
        {'id':'openai__first','name':'元信息','comparison':{'status':'different','severity':'C'}},
        {'id':'openai__second','name':'<slow>','comparison':{'status':'inconclusive','reason':'请求超时'}},
        {'id':'openai__third','name':'工具调用','comparison':{'status':'different','severity':'A',
              'differences':[{'id':'step1.text','name':'content','diagnosis':'参数缺失 <test>'}]}},
        {'id':'openai__fourth','name':'旧报告无等级','comparison':{'status':'different'}},
    ]
    summary = {'operation':'direct','cases':cases,'spec':{'case_ids':[c['id'] for c in cases]+['openai__missing']}}
    (folder / 'summary.json').write_text(json.dumps(summary))
    for html in [report.render(folder,TASK), html_fragment(tmp_path,TASK)]:
        overview = html.split('<section id="wire-overview"',1)[1].split('</section>',1)[0]
        assert '只看不一致，3 项' in overview and '只看一致，1 项' in overview
        assert '只看无法验证，1 项' in overview and '只看未执行，1 项' in overview
        assert '查看全部用例，6 项' in overview and '参数缺失 &lt;test&gt;' in overview
        assert '请求超时' in overview and '<slow>' not in overview
        assert re.findall(r'class="wire-issue-link" data-wire-jump href="#case-(\d+)"', overview) == [
            '004','002','005','003','006']
        directory = html.split('<div class="wire-entries">', 1)[1].split('</div>', 1)[0]
        assert re.findall(r'data-wire-jump href="#case-(\d+)"', directory) == [
            '004','002','005','003','006','001']
        assert re.findall(r'<article [^>]*id="case-(\d+)"', html) == [
            '001','002','003','004','005','006']
        assert 'data-wire-title="&lt;slow&gt;"' in html and '<slow>' not in html
        assert 'data-group="common"' in html and html.count('id="search"') == 1
        assert 'data-wire-case="openai__missing"' in html
        assert '下一项不一致' in html and '上一项不一致' in html
        assert html.index('id="wire-overview"') < html.index('data-wire-case=')


def test_record_only_overview_does_not_infer_pair_consistency(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    folder.mkdir(parents=True)
    cases = [{'id':'openai__one','name':'单侧采集','verdict':'fail','reference_usable':True},
             {'id':'openai__two','name':'采集问题','verdict':'unknown','capture_status':'failed','reason':'无响应','checks':[
                 {'id':'step1.http','name':'响应状态','status':'fail','expected':200,'actual':400}]}]
    (folder / 'summary.json').write_text(json.dumps({'operation':'record','cases':cases,'spec':{}}))
    for html in [report.render(folder,TASK), html_fragment(tmp_path,TASK)]:
        overview = html.split('<section id="wire-overview"',1)[1].split('</section>',1)[0]
        assert '查看全部用例，2 项' in overview and '只看采集失败，1 项' in overview
        assert '只看已采集，1 项' in overview and '无响应' in overview and '#case-002' in overview
        assert '未通过' not in html and '准入结论' not in html
        assert '一致' not in overview
    result = excel_sheets(tmp_path, TASK)['接口一致性']
    assert [x['结果'] for x in result] == ['已采集', '采集失败']
    assert json.loads(result[1]['采集对象检查项']) == [{'id':'step1.http', 'name':'响应状态', 'actual':400}]


def test_behavior_summary_observations_defaults_and_sse_in_both_exports(tmp_path):
    folder = tmp_path / 'artifacts/consistency'
    folder.mkdir(parents=True)
    timing = {'event_ms': [50, 113, 204, 354], 'content_ms': [113, 204, 354]}
    side = {'evidence': [{'status': 200, 'stream': True, 'stream_timing': timing,
                          'observed': {'terminal': True, 'text': 'example'}}]}
    behavior = {'id': 'step1.thinking', 'name': '推理开关', 'reference': True,
                'candidate': False, 'severity': 'A', 'status': 'different'}
    note = {'id': 'step1.stream', 'name': '流式到达时间', 'diagnosis': '仅供观察 <sample>',
            'reference': {'observed': 12}, 'candidate': {'observed': 34}}
    cases = [{'id': 'openai__test', 'name': '默认推理开关', 'platform_a': side, 'platform_b': side,
              'comparison': {'status': 'different', 'severity': 'A', 'is_default': True,
                             'behaviors': [behavior], 'observations': [note]}},
             {'id': 'openai__test2', 'name': '显式开关',
              'comparison': {'status': 'consistent', 'observations': [note]}},
             {'id': 'openai__test3', 'name': '其他',
              'comparison': {'status': 'different', 'severity': 'B'}}]
    (folder / 'summary.json').write_text(json.dumps({'operation': 'direct', 'cases': cases, 'spec': {}}))
    for html in [report.render(folder, TASK), html_fragment(tmp_path, TASK)]:
        assert '准入结论' not in html and '预设' not in html
        for item in ['只看严重差异，1 项', '只看一般差异，1 项', '只看含观察记录的用例，2 项',
                     '只看一致，1 项', '只看默认行为差异，1 项', '只看不一致，2 项']:
            assert item in html
        assert '行为对比' in html and '推理开关' in html and '仅供观察 &lt;sample&gt;' in html
        assert '首片 113.0 ms' in html and '末片 354.0 ms' in html
        assert '正文分片到达分布' in html and '相邻间隔' in html
        assert 'data-default="1" data-observations="1"' in html
        assert '默认行为' in re.search(r'data-search="([^"]*)"', html).group(1)
        assert '推理开关 · ' in html
        assert '<details class="test-purpose">' in html and '<details class="wire-notes">' in html
        assert '<details class="wire-raw wire-times">' in html
    sheets = excel_sheets(tmp_path, TASK)
    row = sheets['接口一致性'][0]
    assert row['默认行为'] == '是' and row['差异等级'] == '严重差异'
    assert json.loads(row['观察记录']) == [note] and json.loads(row['行为对比']) == [behavior]
    assert json.loads(sheets['接口响应明细'][0]['流式事件时序（ms）']) == timing


def test_matrix_summarizes_observations_without_exposing_wire_data():
    from web.compare_consistency import _detail
    result = _detail({'status':'consistent', 'is_default':True, 'observations':[
        {'name':'选择工具', 'diagnosis':'不同工具', 'reference':{'observed':'PRIVATE'}}],
        'behaviors':[{'id':'step1.raw', 'candidate':'PRIVATE'}]})
    assert result['observations'] == [{'name':'选择工具', 'diagnosis':'不同工具'}]
    assert result['is_default'] is True and 'PRIVATE' not in str(result)
