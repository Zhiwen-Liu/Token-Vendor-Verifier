"""Report wording must explain saved evidence without silently regrading it."""
import asyncio
from copy import deepcopy
import json

from thvv.consistency.report import case_explanation, finding_rows, render
from thvv.consistency.runner import execute_pair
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
    assert '输入 Token：10' in card and '输入 Token：未返回该字段' in card
    assert 'B 的实际返回与 A 基准不同' in card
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


def test_severity_levels_a_b_c_classification_and_report_rendering(tmp_path):
    s = pair_spec(['openai__basic_chat', 'openai__zhipu_request_id', 'openai__param_json_object'])
    def mutate_b(data):
        content = data['choices'][0]['message']['content']
        if content == 'OK' and 'request_id' in data:
            # B-level: request_id not echoed (main chat works fine)
            data['request_id'] = 'random-id-not-echoed'
        elif content == 'OK':
            # C-level: pure metadata object string differs
            data['object'] = 'chat.completion.alt'
        elif content == '{"ok":true}':
            # A-level: invalid JSON breaks structured output
            data['choices'][0]['message']['content'] = 'not-json'
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (transport('openai'), transport('openai', mutate=mutate_b))))
    by_id = {c['id']: c['comparison'] for c in report['cases']}
    assert by_id['openai__param_json_object']['severity'] == 'A'
    assert by_id['openai__zhipu_request_id']['severity'] == 'B'
    assert by_id['openai__basic_chat']['severity'] == 'C'
    assert report['severity_counts'] == {'A': 1, 'B': 1, 'C': 1}
    html = render(tmp_path, {'id': 'sev-task', 'object': A, 'target_b': B})
    assert 'severity-strip' in html
    assert 'id="severity"' in html
    assert 'A 级 · 严重（影响使用）' in html
    assert 'B 级 · 建议对齐' in html
    assert 'C 级 · 可忽略' in html
    # Blockers are stratified by action priority: A (must fix) -> B (align) -> C (ignorable, collapsed)
    pos_a = html.index('必须修复（A 级 · 阻断准入）')
    pos_b = html.index('建议对齐（B 级 · 非阻断）')
    pos_c = html.index('可忽略（C 级 · 不影响使用）')
    assert pos_a < pos_b < pos_c
    assert '<details class="blocker-tier tier-c">' in html
    assert 'verdict-pill fail' in html and '准入结论：不准入' in html
    assert 'id="export-html"' in html and '导出 HTML' in html


def test_positive_superset_downgraded_to_c_and_negative_violation_stays_a(tmp_path):
    """When official A fails/unsupported while third-party B passes, classify as C (not A); negative violations stay A."""
    import httpx
    from web.tests.test_interface import response
    from thvv.consistency.catalog import normalize

    # 1. A rejects responses__param_json_object with 400 (unsupported), B accepts 200 and returns valid JSON -> C-level (准入).
    #    A strips </think> on responses__think_tag_literal, B preserves A<think>B</think>C -> C-level (准入).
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
    assert by_id['responses__param_json_object']['severity'] == 'C'
    assert by_id['responses__think_tag_literal']['severity'] == 'C'
    assert rep_c['severity_counts'] == {'A': 0, 'B': 0, 'C': 2}
    assert any('正向兼容' in (d.get('diagnosis') or '') for d in by_id['responses__param_json_object']['differences'])
    html_c = render(tmp_path / 'superset_ok', {'id': 'superset-ok', 'object': A, 'target_b': B})
    assert 'verdict-pill pass' in html_c and '准入结论：准入' in html_c

    # 2. If A rejects with 400 and B silently accepts 200 BUT fails the JSON check -> B-level (建议对齐, neither A nor C).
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
    assert rep_b['cases'][0]['comparison']['severity'] == 'B'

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


def test_both_valid_variants_telemetry_supersets_and_optional_stream_usage(tmp_path):
    """Audit fixes: both-valid variants -> C, richer B telemetry -> C (poorer -> B), optional stream usage -> B."""
    from thvv.consistency.checks import classify_difference

    # 1. Both-valid web_search_trace / tool_choice_required / tool_name_128 -> C-level (never A).
    assert classify_difference(
        'step1.web_search_trace',
        {'observed': {'has_trace': True, 'trace_types': ['search', 'web_search_call']}, 'valid': True},
        {'observed': {'has_trace': True, 'trace_types': ['annotations', 'web_search_call']}, 'valid': True},
    ) == 'C'
    assert classify_difference(
        'step1.web_search_trace',
        {'observed': {'has_trace': True, 'trace_types': ['web_search_call']}, 'valid': True},
        {'observed': {'has_trace': False, 'trace_types': []}, 'valid': False},
    ) == 'A'
    assert classify_difference(
        'step1.tools',
        {'observed': {'called': True, 'count': 1}, 'valid': True},
        {'observed': {'called': True, 'count': 2}, 'valid': True},
    ) == 'C'
    assert classify_difference(
        'step1.tool_name_128',
        {'observed': {'matched': True, 'lengths': [128]}, 'valid': True},
        {'observed': {'matched': True, 'lengths': [128, 128]}, 'valid': True},
    ) == 'C'

    # 2. Both-valid telemetry superset: richer B -> C, poorer B -> B.
    assert classify_difference(
        'step1.thinking_signature',
        {'observed': {'has_thinking': True, 'has_signature': False}, 'valid': True},
        {'observed': {'has_thinking': True, 'has_signature': True}, 'valid': True},
    ) == 'C'
    assert classify_difference(
        'step1.thinking_signature',
        {'observed': {'has_thinking': True, 'has_signature': True}, 'valid': True},
        {'observed': {'has_thinking': True, 'has_signature': False}, 'valid': True},
    ) == 'B'
    assert classify_difference(
        'step1.reasoning_item',
        {'observed': {'has_reasoning_item': True, 'reasoning_visible': False}, 'valid': True},
        {'observed': {'has_reasoning_item': True, 'reasoning_visible': True}, 'valid': True},
    ) == 'C'
    assert classify_difference(
        'step1.cache_fields',
        {'observed': {'cache_creation_input_tokens': 'missing', 'cache_read_input_tokens': 'missing'}, 'valid': True},
        {'observed': {'cache_creation_input_tokens': 'integer', 'cache_read_input_tokens': 'integer'}, 'valid': True},
    ) == 'C'
    assert classify_difference(
        'step1.cache_fields',
        {'observed': {'cache_creation_input_tokens': 'integer', 'cache_read_input_tokens': 'integer'}, 'valid': True},
        {'observed': {'cache_creation_input_tokens': 'missing', 'cache_read_input_tokens': 'integer'}, 'valid': True},
    ) == 'B'

    # 3. OpenAI plain stream (no include_usage) missing usage on B -> B-level, while stream_include_usage stays A-level.
    import httpx
    from thvv.consistency.catalog import normalize
    from thvv.consistency.wire import MARKER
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
    assert by_id['openai__stream_include_usage']['severity'] == 'A'
