"""Report wording must explain saved evidence without silently regrading it."""
import asyncio
from copy import deepcopy
import json

from tvv.consistency.report import case_explanation, finding_rows, render
from tvv.consistency.runner import execute_pair
from web.tests.test_interface import transport
from web.tests.test_interface_pair import A, B, pair_spec


def check(id, actual, status='pass', expected='string'):
    return dict(id=id, name=id, expected=expected, actual=actual, status=status)


def test_valid_format_difference_explains_both_values_without_claiming_failure():
    a = {'verdict': 'pass', 'checks': [check('step1.content_type', 'null')]}
    b = {'verdict': 'pass', 'checks': [check('step1.content_type', 'string')]}
    c = {'comparison': {'status': 'different', 'differences': [{'id': 'step1.content_type', 'name': '正文类型'}]}}
    text, rows = case_explanation(c, a, b, True)
    assert 'B 与 A 的已比较行为不一致' in text
    assert rows[0]['a'] == 'null（空值）' and rows[0]['b'] == '字符串'
    assert 'B 的实际返回与 A 基准不同' in rows[0]['meaning']


def test_matching_behavior_stays_consistent_despite_diagnostic_failures():
    a = {'verdict': 'fail', 'checks': [check('step1.text', 'wrong', 'fail', 'OK')]}
    c = {'comparison': {'status': 'consistent', 'differences': []}}
    text, rows = case_explanation(c, a, deepcopy(a), True)
    assert text == 'B 与 A 的已比较行为一致。'
    assert rows == []
    assert a['verdict'] == 'fail'


def test_usage_findings_group_per_step_and_preserve_numeric_values():
    a = {'checks': []}
    b = {'checks': []}
    diffs = []
    for step in (1, 2):
        for key, n in [('prompt_tokens', 10), ('completion_tokens', 2), ('total_tokens', 12)]:
            id = f'step{step}.usage.{key}'
            a['checks'].append(check(id, n, expected='非负整数'))
            b['checks'].append(check(id, '（字段缺失）', 'fail', '非负整数'))
            diffs.append({'id': id, 'name': key})
    rows = finding_rows(a, b, {'differences': diffs}, True)
    assert len(rows) == 2
    assert rows[0]['a'] == '输入 Token：10；输出 Token：2；总 Token：12'
    assert rows[0]['b'].count('未返回该字段') == 3
    assert '不要求两侧 Token 数相等' in rows[0]['meaning']


def test_new_report_title_and_findings_visible_without_opening_details(tmp_path):
    s = pair_spec()
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (transport('openai'), transport('openai', mutate=lambda d: d.pop('usage')))))
    before = {p.name: p.read_bytes() for p in tmp_path.glob('*.json')}
    html = render(tmp_path, {'id': 'fixture', 'object': A, 'target_b': B})
    assert '<h1>接口一致性测试报告</h1>' in html
    card = html.split('<article class="case"', 1)[1].split('<details class="all-checks"', 1)[0]
    assert '测了什么' in card and '官方依据' in card
    assert '行为对比' in card and '用量 prompt_tokens' in card
    assert '<td><code>10</code></td><td>未返回该字段</td>' in card and '一般差异' in card
    assert 'step1.usage' not in card
    assert before == {p.name: p.read_bytes() for p in tmp_path.glob('*.json')}
    assert report['counts'] == {'different': 1}


def test_incomplete_case_does_not_invent_a_success_or_observed_difference():
    a = {'verdict': 'pass', 'checks': []}
    b = {'verdict': 'unknown', 'reason': '请求超时', 'checks': []}
    c = {'comparison': {'status': 'inconclusive', 'reason': '平台 B 响应不完整', 'differences': []}}
    text, rows = case_explanation(c, a, b, True)
    assert text == '无法完成对比：平台 B 响应不完整' and rows == []


def test_legacy_saved_report_remains_readable_without_old_catalog(tmp_path):
    legacy_summary = {
        'schema': 'tvv-interface/v2',
        'rules_version': '6',
        'operation': 'direct',
        'created': '2026-11-30T10:00:00+00:00',
        'spec': {'case_ids': ['openai__report_glm_flash_legacy'], 'model': 'glm-5.3-flash', 'options': {'profile': 'glm_flash'}},
        'targets': {'a': {**A, 'model': 'glm-5.3-flash', 'provider_name': '原厂'}, 'b': {**B, 'model': 'glm-5.3-flash', 'provider_name': '候选'}},
        'cases': [{
            'id': 'openai__report_glm_flash_legacy',
            'name': '[Chat Completions] 旧版历史用例',
            'purpose': '历史报告用例',
            'group': 'common',
            'protocol': 'openai',
            'source_row': 1,
            'source_profile': 'glm_flash',
            'category': '协议行为',
            'platform_a': {'verdict': 'pass', 'checks': [check('step1.http', 200)]},
            'platform_b': {'verdict': 'pass', 'checks': [check('step1.http', 200)]},
            'comparison': {'status': 'consistent', 'reason': 'B 与 A 的已比较行为一致', 'differences': []},
        }],
    }
    (tmp_path / 'summary.json').write_text(json.dumps(legacy_summary, ensure_ascii=False))
    html = render(tmp_path, {'id': 'legacy-task', 'object': A, 'target_b': B})
    assert '旧版历史用例' in html and 'GLM 报告第 1 项' in html and '与 A 一致' in html


def test_formal_levels_and_report_rendering(tmp_path):
    s = pair_spec(['openai__basic_chat', 'openai__zhipu_request_id', 'openai__param_json_object'])
    def mutate_b(data):
        content = data['choices'][0]['message']['content']
        if content == 'OK' and 'request_id' in data:
            # An explicit contract: request_id not echoed (main chat works fine)
            data['request_id'] = 'random-id-not-echoed'
        elif content == 'OK':
            # Metadata object string differs
            data['object'] = 'chat.completion.alt'
        elif content == '{"ok":true}':
            # A-level: invalid JSON breaks structured output
            data['choices'][0]['message']['content'] = 'not-json'
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (transport('openai'), transport('openai', mutate=mutate_b))))
    by_id = {c['id']: c['comparison'] for c in report['cases']}
    assert by_id['openai__param_json_object']['severity'] == 'A'
    assert by_id['openai__zhipu_request_id']['severity'] == 'A'
    assert by_id['openai__basic_chat']['severity'] == 'B'
    assert report['severity_counts'] == {'A': 2, 'B': 1}
    html = render(tmp_path, {'id': 'sev-task', 'object': A, 'target_b': B})
    assert '只看严重差异，2 项' in html and '只看一般差异，1 项' in html
    assert '历史 C 级' not in html and '准入结论' not in html
    assert html.index('class="blocker-tier tier-a"') < html.index('class="blocker-tier tier-b"')
    assert 'id="export-html"' in html and '导出 HTML' in html


def test_request_acceptance_and_literal_tag_observation_are_independent(tmp_path):
    import httpx
    from web.tests.test_interface import response
    from tvv.consistency.catalog import normalize

    # Explicit request acceptance is compared. A literal tag is only an observation.
    s_superset = normalize(dict(
        mode='consistency', object_id='a', model='kimi-k3.1-pro',
        target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
        case_ids=['responses__param_json_object', 'responses__think_tag_literal'],
        options={'profile': 'kimi'},
    ))
    def a_limited(req):
        body = json.loads(req.content)
        fmt = ((body.get('text') or {}).get('format') or {}).get('type')
        if fmt == 'json_object':
            return httpx.Response(400, json={'error': {'type': 'invalid_request_error', 'message': 'unsupported type "json_object"'}})
        return httpx.Response(200, json=response('responses', 'A<think>BC'))
    def b_capable(req):
        body = json.loads(req.content)
        fmt = ((body.get('text') or {}).get('format') or {}).get('type')
        if fmt == 'json_object':
            return httpx.Response(200, json=response('responses', '{"ok":true}'))
        return httpx.Response(200, json=response('responses', 'A<think>B</think>C'))

    rep_c = asyncio.run(execute_pair(
        s_superset, A, B, ('', ''), tmp_path / 'superset_ok',
        (httpx.MockTransport(a_limited), httpx.MockTransport(b_capable)),
    ))
    by_id = {c['id']: c['comparison'] for c in rep_c['cases']}
    assert by_id['responses__param_json_object']['severity'] == 'A'
    tags = by_id['responses__think_tag_literal']
    assert tags['status'] == 'consistent' and tags['severity'] is None
    assert tags['observations'] and not tags['differences']
    assert rep_c['severity_counts'] == {'A': 1, 'B': 0}
    html_c = render(tmp_path / 'superset_ok', {'id': 'superset-ok', 'object': A, 'target_b': B})
    assert '观察记录' in html_c and '准入结论' not in html_c

    def b_silent_fail(req):
        return httpx.Response(200, json=response('responses', 'not-valid-json'))
    s_json = normalize(dict(
        mode='consistency', object_id='a', model='kimi-k3.1-pro',
        target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
        case_ids=['responses__param_json_object'],
        options={'profile': 'kimi'},
    ))
    rep_b = asyncio.run(execute_pair(
        s_json, A, B, ('', ''), tmp_path / 'superset_silent_fail',
        (httpx.MockTransport(a_limited), httpx.MockTransport(b_silent_fail)),
    ))
    assert rep_b['cases'][0]['comparison']['severity'] == 'A'

    # 3. Negative test (malformed tool_calls): A properly rejects 400 (valid=True), B wrongly accepts 200 (valid=False) -> stays A!
    s_neg = normalize(dict(
        mode='consistency', object_id='a', model='kimi-k3.1-pro',
        target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
        case_ids=['openai__kimi_toolcall_reject_malformed'],
        options={'profile': 'kimi'},
    ))
    def b_accepts_malformed(req):
        return httpx.Response(200, json=response('openai', 'OK'))
    rep_neg = asyncio.run(execute_pair(
        s_neg, A, B, ('', ''), tmp_path / 'neg_violation',
        (transport('openai'), httpx.MockTransport(b_accepts_malformed)),
    ))
    assert rep_neg['cases'][0]['comparison']['severity'] == 'A'


def test_valid_variants_are_observations_and_missing_telemetry_is_a_difference():
    from tvv.consistency.checks import compare

    def check(key, a, b, mode, expected):
        def side(value):
            return {'case_signature':'same', 'evidence_complete': True,
                    'facts':{'step1.handling':{'observed':'accepted', 'valid':True},
                             key:{'observed':value, 'valid':True, 'mode':mode, 'severity':'B'}}}
        c = compare(side(b), side(a))
        if expected == 'observation':
            assert c['status'] == 'consistent' and c['severity'] is None
            assert c['observations'][0]['id'] == key and not c['differences']
        else:
            assert c['severity'] == expected and c['differences'][0]['id'] == key

    check('step1.tools', ['a'], ['b'], 'observe', 'observation')
    check('step1.finish', 'length', 'stop', 'variant', 'observation')
    check('step1.thinking_signature', True, False, 'compare', 'B')
    check('step1.reasoning_item', False, True, 'compare', 'B')
    check('step1.usage.cache_read_input_tokens', 'integer', 'missing', 'compare', 'B')


def test_report_distinguishes_stream_usage_omissions(tmp_path):
    import httpx
    from tvv.consistency.catalog import normalize
    from tvv.consistency.wire import MARKER
    s_stream = normalize(dict(
        mode='consistency', object_id='a', model='kimi-k3.1-pro',
        target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
        case_ids=['openai__stream_basic', 'openai__stream_include_usage'],
        options={'profile': 'kimi'},
    ))
    def make_sse(with_usage: bool):
        def handle(req):
            body = json.loads(req.content)
            text = '1,2,3' if (body.get('stream_options') or {}).get('include_usage') else MARKER
            chunks = [
                {'id': 'c1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'kimi-k3.1-pro',
                 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': text}, 'finish_reason': None}]},
                {'id': 'c1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'kimi-k3.1-pro',
                 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]},
            ]
            if with_usage:
                chunks.append({'id': 'c1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'kimi-k3.1-pro',
                               'choices': [], 'usage': {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14}})
            raw = ''.join(f'data: {json.dumps(c, ensure_ascii=False)}\n\n' for c in chunks) + 'data: [DONE]\n\n'
            return httpx.Response(200, content=raw.encode(), headers={'content-type': 'text/event-stream'})
        return httpx.MockTransport(handle)
    rep_stream = asyncio.run(execute_pair(
        s_stream, A, B, ('', ''), tmp_path / 'opt_stream_usage',
        (make_sse(True), make_sse(False)),
    ))
    by_id = {c['id']: c['comparison'] for c in rep_stream['cases']}
    assert by_id['openai__stream_basic']['severity'] == 'B'
    assert by_id['openai__stream_include_usage']['severity'] == 'B'
    assert any(d['id'] == 'step1.final_usage' for d in by_id['openai__stream_include_usage']['differences'])
