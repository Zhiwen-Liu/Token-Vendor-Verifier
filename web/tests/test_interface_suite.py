"""Behavioral tests for all 13 cases in the redesigned Zhipu basic suite."""
import asyncio
import json

import httpx

from thvv.consistency.catalog import DEFAULT_PROFILE, catalog, normalize, plan
from thvv.consistency.runner import execute_pair
from thvv.consistency.wire import RED_PNG_DATA_URL, request_body
from web import interface
from web.tests.test_interface import response, sse, transport
from web.tests.test_interface_pair import A, B


def all_vendor_protocol_spec(profile=DEFAULT_PROFILE, protocol='openai'):
    ids = [c['id'] for c in catalog(profile, protocol)]
    return normalize(dict(mode='consistency', object_id='a', model='model-a',
                          target_b=dict(object_id='b', model='model-b', provider_name='候选'),
                          case_ids=ids, options={'profile': profile, 'provider-name': '官方'}))


def test_all_four_vendor_suites_pass_across_all_protocols(tmp_path):
    assert interface.readiness()['ready']
    matrix = [
        ('zhipu', 'openai', 40, 59),
        ('zhipu', 'anthropic', 25, 43),
        ('zhipu', 'responses', 25, 42),
        ('deepseek', 'openai', 36, 54),
        ('deepseek', 'anthropic', 25, 43),
        ('deepseek', 'responses', 25, 42),
        ('kimi', 'openai', 49, 67),
        ('kimi', 'anthropic', 25, 43),
        ('kimi', 'responses', 25, 42),
        ('minimax', 'openai', 35, 53),
        ('minimax', 'anthropic', 26, 44),
        ('minimax', 'responses', 25, 42),
    ]
    for profile, protocol, expected_cases, expected_requests in matrix:
        s = all_vendor_protocol_spec(profile, protocol)
        assert len(s['case_ids']) == expected_cases
        assert s['protocols'] == [protocol]
        assert plan(s)['requests_max'] == expected_requests * 2
        seen_a, seen_b = [], []
        report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / f'{profile}_{protocol}',
                                          (transport(protocol, seen=seen_a), transport(protocol, seen=seen_b))))
        assert report['status'] == 'completed'
        assert report['counts'] == {'consistent': expected_cases}, (profile, protocol, report['cases'])
        assert len(seen_a) == len(seen_b) == expected_requests
        for row in report['cases']:
            assert row['platform_a']['verdict'] == 'pass', (profile, protocol, row)
            assert row['platform_b']['verdict'] == 'pass', (profile, protocol, row)


def test_tool_call_stream_finish_chunk_rejects_function_payload_on_finish_chunk(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['openai__tool_call_stream_finish_chunk'], options={'profile': DEFAULT_PROFILE}))
    usage = {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14}
    clean_raw = sse([
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'c1', 'type': 'function', 'function': {'name': 'read_slot', 'arguments': '{"slot":"north"}'}}]}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}], 'usage': usage}),
        ('', '[DONE]'),
    ])
    dirty_raw = sse([
        ('', {'id': '2', 'model': 'm', 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'c2', 'type': 'function', 'function': {'name': 'read_slot', 'arguments': '{"slot":'}}]}}]}),
        ('', {'id': '2', 'model': 'm', 'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '"north"}'}}]}, 'finish_reason': 'tool_calls'}], 'usage': usage}),
        ('', '[DONE]'),
    ])
    ta = httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=clean_raw))
    tb = httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=dirty_raw))
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (ta, tb)))
    assert report['counts'] == {'different': 1}
    assert report['cases'][0]['platform_a']['verdict'] == 'pass'
    assert report['cases'][0]['platform_b']['verdict'] == 'fail'


def test_anthropic_thinking_tool_roundtrip_preserves_signature_and_system_cache_blocks(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['anthropic__thinking_tool_roundtrip', 'anthropic__system_blocks_cache_control'],
                       options={'profile': 'zhipu'}))
    seen = {'a': [], 'b': []}
    def make_side(side):
        def handle(req):
            body = json.loads(req.content)
            seen[side].append(body)
            if body.get('tools'):
                if any(m.get('role') == 'user' and isinstance(m.get('content'), list) and m['content'][0].get('type') == 'tool_result' for m in body['messages']):
                    asst = body['messages'][1]
                    assert asst['content'][0] == {'type': 'thinking', 'thinking': 'plan-' + side, 'signature': 'sig-' + side}
                    assert asst['content'][1]['id'] == 'call-' + side
                    return httpx.Response(200, json=response('anthropic', 'cobalt-4e61'))
                data = response('anthropic', '', calls=['north'])
                data['content'][0]['id'] = 'call-' + side
                data['content'].insert(0, {'type': 'thinking', 'thinking': 'plan-' + side, 'signature': 'sig-' + side})
                return httpx.Response(200, json=data)
            assert isinstance(body['system'], list) and body['system'][0]['cache_control'] == {'type': 'ephemeral'}
            data = response('anthropic', 'OK')
            data['usage']['cache_creation_input_tokens'] = 24
            data['usage']['cache_read_input_tokens'] = 0
            return httpx.Response(200, json=data)
        return httpx.MockTransport(handle)
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (make_side('a'), make_side('b'))))
    assert report['counts'] == {'consistent': 2}
    assert all(row['platform_a']['verdict'] == 'pass' and row['platform_b']['verdict'] == 'pass' for row in report['cases'])


def test_responses_json_schema_and_openai_stream_include_usage_validation(tmp_path):
    s_schema = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                              target_b=dict(object_id='b', model='glm-5.4-b'),
                              case_ids=['responses__param_json_schema'], options={'profile': 'zhipu'}))
    ok = httpx.MockTransport(lambda r: httpx.Response(200, json=response('responses', '{"name":"Tom","age":30,"status":"active"}')))
    bad = httpx.MockTransport(lambda r: httpx.Response(200, json=response('responses', '{"name":"Tom","age":"30","status":"active","extra":1}')))
    rep = asyncio.run(execute_pair(s_schema, A, B, ('', ''), tmp_path / 'schema', (ok, bad)))
    assert rep['counts'] == {'different': 1}
    assert rep['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep['cases'][0]['platform_b']['verdict'] == 'fail'
    assert any(c['id'] == 'step1.schema' and c['status'] == 'fail' for c in rep['cases'][0]['platform_b']['checks'])

    s_usage = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                             target_b=dict(object_id='b', model='glm-5.4-b'),
                             case_ids=['openai__stream_include_usage'], options={'profile': 'zhipu'}))
    raw_no_usage = sse([
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': '1, 2, 3'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}),
        ('', '[DONE]'),
    ])
    rep_u = asyncio.run(execute_pair(s_usage, A, B, ('', ''), tmp_path / 'usage',
                                     (transport('openai'), httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw_no_usage)))))
    assert rep_u['counts'] == {'different': 1}
    assert rep_u['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_u['cases'][0]['platform_b']['verdict'] == 'fail'
    assert any(d['id'] == 'step1.final_usage' for d in rep_u['cases'][0]['comparison']['differences'])


def test_input_token_repeat_stability_catches_fluctuation_and_handles_anthropic_cache_split(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['openai__input_token_repeat_stability'], options={'profile': 'zhipu'}))
    def make_seq(seq, protocol='openai'):
        idx = [0]
        def handle(req):
            val = seq[idx[0]]
            idx[0] += 1
            data = response(protocol, 'OK')
            if protocol == 'openai':
                data['usage']['prompt_tokens'] = val
                data['usage']['total_tokens'] = val + 2
            elif isinstance(val, dict):
                data['usage'].update(val)
            else:
                data['usage']['input_tokens'] = val
            return httpx.Response(200, json=data)
        return httpx.MockTransport(handle)

    # Identical stable endpoints with small 4-token template difference compare consistent.
    same = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'same', (make_seq([120, 120, 120]), make_seq([124, 124, 124]))))
    assert same['counts'] == {'consistent': 1} and same['requests_sent'] == 6

    # Fluctuating B endpoint fails stability and reports difference.
    drift = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'drift', (make_seq([120, 120, 120]), make_seq([120, 148, 120]))))
    assert drift['counts'] == {'different': 1}
    assert drift['cases'][0]['platform_a']['verdict'] == 'pass'
    assert drift['cases'][0]['platform_b']['verdict'] == 'fail'
    diff = next(d for d in drift['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_stability')
    assert '波动' in diff['diagnosis']

    # Anthropic implicit cache split keeps effective_input_tokens constant across 3 calls.
    s_anth = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                            target_b=dict(object_id='b', model='glm-5.4-b'),
                            case_ids=['anthropic__input_token_repeat_stability'], options={'profile': 'zhipu'}))
    a_seq = [120, 120, 120]
    b_seq = [
        {'input_tokens': 10, 'cache_creation_input_tokens': 110, 'cache_read_input_tokens': 0},
        {'input_tokens': 10, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 110},
        {'input_tokens': 10, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 110},
    ]
    anth_rep = asyncio.run(execute_pair(s_anth, A, B, ('', ''), tmp_path / 'anth',
                                        (make_seq(a_seq, 'anthropic'), make_seq(b_seq, 'anthropic'))))
    assert anth_rep['counts'] == {'consistent': 1}
    assert anth_rep['cases'][0]['platform_b']['verdict'] == 'pass'


def test_input_token_baseline_slope_distinguishes_injection_vs_multiplier_vs_template(tmp_path):
    from thvv.consistency.report import render
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['openai__input_token_baseline_slope'], options={'profile': 'zhipu'}))
    def make_pair(t0, t1, finish='stop'):
        step = [0]
        def handle(req):
            val = t0 if step[0] == 0 else t1
            step[0] += 1
            data = response('openai', '' if finish == 'length' else 'OK', finish=finish)
            data['usage']['prompt_tokens'] = val
            data['usage']['total_tokens'] = val + 2
            return httpx.Response(200, json=data)
        return httpx.MockTransport(handle)

    # Small template offset (+6) and different stop/length finish on thinking model still compares consistent.
    ok = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'ok', (make_pair(12, 712, 'stop'), make_pair(18, 718, 'length'))))
    assert ok['counts'] == {'consistent': 1}

    # Fixed hidden prompt injection (+180 intercept, slope k=1.00).
    inj_dir = tmp_path / 'inj'
    inj = asyncio.run(execute_pair(s, A, B, ('', ''), inj_dir, (make_pair(12, 712), make_pair(192, 892))))
    assert inj['counts'] == {'different': 1}
    diff_inj = next(d for d in inj['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_slope')
    assert '隐藏' in diff_inj['diagnosis'] and '+180' in diff_inj['diagnosis']
    html = render(inj_dir, {'id': 'task-12345678'})
    assert '疑似隐藏 Prompt/模板注入' in html

    # Billing multiplier / tokenizer mismatch (+2 intercept, slope k=1.20).
    mult = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'mult', (make_pair(12, 712), make_pair(14, 854))))
    assert mult['counts'] == {'different': 1}
    diff_mult = next(d for d in mult['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_slope')
    assert '斜率' in diff_mult['diagnosis'] and '倍率' in diff_mult['diagnosis']


def test_input_token_tool_overhead_image_cost_and_context_fidelity_diagnostics(tmp_path):
    # 1. Tool overhead: bloated prompt-based tool wrapping (+75 vs +350).
    s_tool = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                            target_b=dict(object_id='b', model='glm-5.4-b'),
                            case_ids=['openai__input_token_tool_overhead'], options={'profile': 'zhipu'}))
    def make_delta(base, extra):
        step = [0]
        def handle(req):
            val = base if step[0] == 0 else base + extra
            step[0] += 1
            data = response('openai', 'OK')
            data['usage']['prompt_tokens'] = val
            data['usage']['total_tokens'] = val + 2
            return httpx.Response(200, json=data)
        return httpx.MockTransport(handle)
    rep_tool = asyncio.run(execute_pair(s_tool, A, B, ('', ''), tmp_path / 'tool', (make_delta(20, 75), make_delta(20, 350))))
    assert rep_tool['counts'] == {'different': 1}
    diff_tool = next(d for d in rep_tool['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_tool_overhead')
    assert '模板改写' in diff_tool['diagnosis']

    # 2. VLM image cost: patch count vs huge fixed/base64 accounting (+64 vs +1024).
    s_img = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                           target_b=dict(object_id='b', model='glm-5.4-b'),
                           case_ids=['openai__input_token_image_cost'], options={'profile': 'zhipu'}))
    rep_img = asyncio.run(execute_pair(s_img, A, B, ('', ''), tmp_path / 'img', (make_delta(20, 64), make_delta(20, 1024))))
    assert rep_img['counts'] == {'different': 1}
    diff_img = next(d for d in rep_img['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_image_cost')
    assert '256×256 图片输入' in diff_img['diagnosis']

    # 3. Context fidelity: silent middle truncation loses ANCHOR-MID-482 and drops input tokens.
    s_fid = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                           target_b=dict(object_id='b', model='glm-5.4-b'),
                           case_ids=['openai__input_token_context_fidelity'], options={'profile': 'zhipu'}))
    def make_fid(text, in_tok):
        data = response('openai', text)
        data['usage']['prompt_tokens'] = in_tok
        data['usage']['total_tokens'] = in_tok + 10
        return httpx.MockTransport(lambda r: httpx.Response(200, json=data))
    rep_fid = asyncio.run(execute_pair(s_fid, A, B, ('', ''), tmp_path / 'fid',
                                       (make_fid('ANCHOR-HEAD-719|ANCHOR-MID-482|ANCHOR-TAIL-905', 2600),
                                        make_fid('ANCHOR-HEAD-719|ANCHOR-TAIL-905', 1400))))
    assert rep_fid['counts'] == {'different': 1}
    assert rep_fid['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_fid['cases'][0]['platform_b']['verdict'] == 'fail'
    diff_ids = {d['id'] for d in rep_fid['cases'][0]['comparison']['differences']}
    assert {'step1.anchors', 'step1.long_input_tokens'} <= diff_ids


def test_think_tag_literal_detects_hijacked_swallowed_and_streaming_corruption(tmp_path):
    # 1. Anthropic non-streaming: exact user curl payload; genuine model thinking still passes when text is preserved.
    s_anth = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                            target_b=dict(object_id='b', model='glm-5.3-flash'),
                            case_ids=['anthropic__think_tag_literal'], options={'profile': 'zhipu'}))
    good_a = response('anthropic', 'A<think>B</think>C')
    good_a['content'].insert(0, {'type': 'thinking', 'thinking': 'Output the literal text exactly.'})
    hijacked_b = response('anthropic', 'AC')
    hijacked_b['content'].insert(0, {'type': 'thinking', 'thinking': 'B'})
    rep = asyncio.run(execute_pair(s_anth, A, B, ('', ''), tmp_path / 'anth_hijack',
                                   (httpx.MockTransport(lambda r: httpx.Response(200, json=good_a)),
                                    httpx.MockTransport(lambda r: httpx.Response(200, json=hijacked_b)))))
    assert rep['counts'] == {'different': 1}
    assert rep['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep['cases'][0]['platform_b']['verdict'] == 'fail'
    b_check = next(c for c in rep['cases'][0]['platform_b']['checks'] if c['id'] == 'step1.think_tag_literal')
    assert b_check['actual']['behavior'] == 'hijacked_to_reasoning'

    # Swallowed before </think> (only "C" remains).
    swallowed = response('anthropic', 'C')
    rep_sw = asyncio.run(execute_pair(s_anth, A, B, ('', ''), tmp_path / 'anth_swallow',
                                      (httpx.MockTransport(lambda r: httpx.Response(200, json=good_a)),
                                       httpx.MockTransport(lambda r: httpx.Response(200, json=swallowed)))))
    b_sw = next(c for c in rep_sw['cases'][0]['platform_b']['checks'] if c['id'] == 'step1.think_tag_literal')
    assert b_sw['actual']['behavior'] == 'swallowed_before_close_tag'

    # 2. OpenAI streaming: stateful parser splits <think>B</think> into reasoning_content leaving "AC".
    s_stream = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                              target_b=dict(object_id='b', model='glm-5.3-flash'),
                              case_ids=['openai__think_tag_literal_stream'], options={'profile': 'zhipu'}))
    usage = {'prompt_tokens': 20, 'completion_tokens': 8, 'total_tokens': 28}
    raw_bad = sse([
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'A'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'reasoning_content': 'B'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': 'C'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}], 'usage': usage}),
        ('', '[DONE]'),
    ])
    rep_st = asyncio.run(execute_pair(s_stream, A, B, ('', ''), tmp_path / 'stream_hijack',
                                      (transport('openai'),
                                       httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw_bad)))))
    assert rep_st['counts'] == {'different': 1}
    assert rep_st['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_st['cases'][0]['platform_b']['verdict'] == 'fail'
    b_st = next(c for c in rep_st['cases'][0]['platform_b']['checks'] if c['id'] == 'step1.think_tag_literal')
    assert b_st['actual']['behavior'] == 'hijacked_to_reasoning'
    assert any(d['id'] == 'step1.tool_finish_chunk' for d in report['cases'][0]['comparison']['differences'])


def test_responses_previous_response_id_501_is_comparable_not_inconclusive(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['responses__previous_response_id'], options={'profile': 'zhipu'}))
    def make_501():
        calls = [0]
        def handle(req):
            calls[0] += 1
            if calls[0] == 1:
                return httpx.Response(200, json=response('responses', 'OK', extra={'id': 'resp-b'}))
            return httpx.Response(501, json={'error': {'type': 'not_implemented', 'code': '501', 'message': 'previous_response_id not supported'}})
        return httpx.MockTransport(handle)
    diff = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'diff', (transport('responses'), make_501())))
    assert diff['counts'] == {'different': 1}
    assert diff['cases'][0]['platform_b']['evidence_complete'] is True
    assert diff['cases'][0]['platform_b']['verdict'] == 'fail'

    same = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'same', (make_501(), make_501())))
    assert same['counts'] == {'consistent': 1}


def test_responses_web_search_sends_exact_payload_and_ignores_live_wording(tmp_path):
    item = next(c for c in catalog('deepseek', 'responses') if c['id'] == 'responses__web_search')
    body = request_body({'model': 'deepseek-v4.1-flash'}, item)
    assert body['tools'] == [{'type': 'web_search'}]
    assert body['max_output_tokens'] == 8192
    assert body['input'][0]['content'][0]['type'] == 'input_text'
    assert 'DeepSeek' in body['input'][0]['content'][0]['text']

    s = normalize(dict(mode='consistency', object_id='a', model='deepseek-v4.1-flash',
                       target_b=dict(object_id='b', model='deepseek-v4.1-flash'),
                       case_ids=['responses__web_search'], options={'profile': 'deepseek'}))
    def make_search(text):
        data = response('responses', text)
        data['output'] = [
            {'type': 'web_search_call', 'id': 'ws-1', 'status': 'completed'},
            {'type': 'message', 'id': 'm1', 'role': 'assistant', 'content': [
                {'type': 'output_text', 'text': text, 'annotations': [{'type': 'url_citation', 'url': 'https://news.example.com', 'title': 'News'}]}
            ]},
        ]
        return httpx.MockTransport(lambda r: httpx.Response(200, json=data))
    # Different live news wording between A and B still compares consistent when both execute web_search + return links.
    rep = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'both_ok',
                                   (make_search('新闻A https://a.example.com'), make_search('新闻B https://b.example.com'))))
    assert rep['counts'] == {'consistent': 1}

    # Echoed request `tools: [{"type": "web_search"}]` without a search item in `output` must NOT count as a trace.
    def make_echoed_tools_no_search():
        data = response('responses', '没有搜索 https://fake.example.com')
        data['tools'] = [{'type': 'web_search'}]
        return httpx.MockTransport(lambda r: httpx.Response(200, json=data))
    rep_echo = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'echo',
                                        (make_search('新闻A https://a.example.com'), make_echoed_tools_no_search())))
    assert rep_echo['counts'] == {'different': 1}
    assert rep_echo['cases'][0]['platform_b']['facts']['step1.web_search_trace']['observed']['has_trace'] is False
    assert rep_echo['cases'][0]['comparison']['severity'] == 'A'


def test_vlm_multi_image_order_and_previous_response_id_binding(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['openai__vlm_multi_image_order'], options={'profile': DEFAULT_PROFILE}))
    ta = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', 'red|blue')))
    tb_swapped = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', 'blue|red')))
    assert asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'vlm', (ta, tb_swapped)))['counts'] == {'different': 1}

    s_resp = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                            target_b=dict(object_id='b', model='glm-5.4-b'),
                            case_ids=['responses__previous_response_id'], options={'profile': 'zhipu'}))
    def make_resp_side(side):
        count = [0]
        def handle(req):
            body = json.loads(req.content)
            count[0] += 1
            assert body['store'] is True
            if count[0] == 1:
                return httpx.Response(200, json=response('responses', 'OK', extra={'id': 'resp-' + side}))
            assert body['previous_response_id'] == 'resp-' + side
            return httpx.Response(200, json=response('responses', 'MK9421', extra={'id': 'resp2-' + side}))
        return httpx.MockTransport(handle)
    rep = asyncio.run(execute_pair(s_resp, A, B, ('', ''), tmp_path / 'prev', (make_resp_side('a'), make_resp_side('b'))))
    assert rep['counts'] == {'consistent': 1} and rep['requests_sent'] == 4


def test_thinking_clear_history_replays_each_sides_own_reasoning_and_strips_refusal(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__thinking_clear_history'], options={'profile': DEFAULT_PROFILE}))
    seen = {'a': [], 'b': []}
    def make_side(side):
        def handle(req):
            body = json.loads(req.content)
            seen[side].append(body)
            if len(seen[side]) == 1:
                data = response('openai', 'OK')
                data['choices'][0]['message']['reasoning_content'] = 'thought-' + side
                if side == 'b':
                    data['choices'][0]['message']['refusal'] = None
                return httpx.Response(200, json=data)
            assistant_msg = body['messages'][1]
            assert assistant_msg['reasoning_content'] == 'thought-' + side
            assert 'refusal' not in assistant_msg
            return httpx.Response(200, json=response('openai', 'MK9421'))
        return httpx.MockTransport(handle)
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (make_side('a'), make_side('b'))))
    assert report['counts'] == {'consistent': 1}
    assert report['requests_sent'] == 4


def test_tool_roundtrip_binds_own_ids_uses_auto_and_treats_empty_content_equivalent(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__tool_call_single'], options={'profile': DEFAULT_PROFILE}))
    seen = {'a': [], 'b': []}
    def make_side(side):
        def handle(req):
            body = json.loads(req.content)
            seen[side].append(body)
            if len(seen[side]) == 1:
                data = response('openai', '' if side == 'a' else None, calls=['north'])
                data['choices'][0]['message']['tool_calls'][0]['id'] = 'id-' + side
                return httpx.Response(200, json=data)
            assert body['tool_choice'] == 'auto'
            tool_msg = next(m for m in body['messages'] if m.get('role') == 'tool')
            assert tool_msg['tool_call_id'] == 'id-' + side
            assert tool_msg['content'] == 'cobalt-4e61'
            return httpx.Response(200, json=response('openai', 'cobalt-4e61'))
        return httpx.MockTransport(handle)
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (make_side('a'), make_side('b'))))
    assert report['counts'] == {'consistent': 1}
    assert report['cases'][0]['platform_a']['verdict'] == 'pass'
    assert report['cases'][0]['platform_b']['verdict'] == 'pass'


def test_json_schema_checks_types_required_enum_and_extra_keys(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__param_json_schema'], options={'profile': DEFAULT_PROFILE}))
    ok = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', '{"name":"Tom","age":30,"status":"active"}')))
    bad = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', '{"name":"Tom","age":"30","status":"unknown","extra":1}')))
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'diff', (ok, bad)))
    assert report['counts'] == {'different': 1}
    assert report['cases'][0]['platform_a']['verdict'] == 'pass'
    assert report['cases'][0]['platform_b']['verdict'] == 'fail'
    schema_check = next(c for c in report['cases'][0]['platform_b']['checks'] if c['id'] == 'step1.schema')
    assert schema_check['status'] == 'fail' and len(schema_check['actual']) == 3

    reject = httpx.MockTransport(lambda r: httpx.Response(400, json={'error': {'type': 'invalid_request', 'code': '1214', 'message': 'unsupported response_format'}}))
    both_reject = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'reject', (reject, reject)))
    assert both_reject['counts'] == {'consistent': 1}


def test_vlm_image_case_sends_embedded_red_png_and_normalizes_case(tmp_path):
    item = next(c for c in catalog(DEFAULT_PROFILE) if c['id'] == 'openai__vlm_image_basic')
    body = request_body({'model': 'glm-5.3-flash'}, item)
    parts = body['messages'][0]['content']
    assert parts[1]['type'] == 'image_url'
    assert parts[1]['image_url']['url'] == RED_PNG_DATA_URL
    assert RED_PNG_DATA_URL.startswith('data:image/png;base64,')

    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__vlm_image_basic'], options={'profile': DEFAULT_PROFILE}))
    ta = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', 'red')))
    tb = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', 'Red.')))
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (ta, tb)))
    assert report['counts'] == {'consistent': 1}


def test_max_tokens_truncation_supports_thinking_model_and_treats_empty_string_and_null_equivalent(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__param_max_tokens'], options={'profile': DEFAULT_PROFILE}))
    def make_resp(comp_tokens, content):
        data = response('openai', content, finish='length')
        data['choices'][0]['message']['reasoning_content'] = '思考过程...'
        data['usage']['completion_tokens'] = comp_tokens
        data['usage']['total_tokens'] = 10 + comp_tokens
        return httpx.MockTransport(lambda r: httpx.Response(200, json=data))
    # Empty string "" (e.g. Volcengine) vs null (e.g. vLLM/SGLang) on reasoning truncation are treated as equivalent.
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (make_resp(14, ''), make_resp(16, None))))
    assert report['counts'] == {'consistent': 1}
    assert report['cases'][0]['platform_a']['verdict'] == 'pass'
    assert report['cases'][0]['platform_b']['verdict'] == 'pass'

    # Exceeding cap (20 > 16) is caught as both fail and different from A.
    diff = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'diff', (make_resp(14, ''), make_resp(20, None))))
    assert diff['counts'] == {'different': 1}


def test_stop_sequence_ignores_trailing_whitespace_and_detects_missing_stop(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__param_stop'], options={'profile': DEFAULT_PROFILE}))
    ta = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, ')))
    tb = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14')))
    assert asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'same', (ta, tb)))['counts'] == {'consistent': 1}

    tb_bad = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20')))
    assert asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'bad', (ta, tb_bad)))['counts'] == {'different': 1}


def test_single_content_chunk_with_finish_reason_is_classified_as_final_usage(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__zhipu_stream_usage_final'], options={'profile': DEFAULT_PROFILE}))
    usage = {'prompt_tokens': 23, 'completion_tokens': 30, 'total_tokens': 53}
    raw_split = sse([
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'reasoning_content': 'think'}}], 'usage': None}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': '1, 2, 3'}}], 'usage': None}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': ''}, 'finish_reason': 'stop'}], 'usage': usage}),
        ('', '[DONE]'),
    ])
    raw_packed_final = sse([
        ('', {'id': '2', 'model': 'm', 'choices': [{'index': 0, 'delta': {'reasoning_content': 'think'}, 'finish_reason': None}]}),
        ('', {'id': '2', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': '1, 2, 3'}, 'finish_reason': 'stop'}], 'usage': usage}),
        ('', '[DONE]'),
    ])
    ta = httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw_split))
    tb = httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw_packed_final))
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (ta, tb)))
    assert report['counts'] == {'consistent': 1}
    assert report['cases'][0]['platform_a']['verdict'] == 'pass'
    assert report['cases'][0]['platform_b']['verdict'] == 'pass'


def test_zhipu_request_id_echo_vs_random_generation(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__zhipu_request_id'], options={'profile': DEFAULT_PROFILE}))
    ta = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', 'OK', extra={'request_id': 'tvv-zhipu-req-001'})))
    tb_echo = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', 'OK', extra={'request_id': 'tvv-zhipu-req-001'})))
    tb_rand = httpx.MockTransport(lambda r: httpx.Response(200, json=response('openai', 'OK', extra={'request_id': 'generated-random-id'})))
    assert asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'same', (ta, tb_echo)))['counts'] == {'consistent': 1}
    assert asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'diff', (ta, tb_rand)))['counts'] == {'different': 1}


def test_zhipu_stream_usage_chunks_vs_final_detects_mismatch(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['openai__zhipu_stream_usage_chunks'], options={'profile': DEFAULT_PROFILE}))
    usage = {'prompt_tokens': 10, 'completion_tokens': 2, 'total_tokens': 12}
    raw_chunks = sse([
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': 'OK'}}], 'usage': usage}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}], 'usage': usage}),
        ('', '[DONE]'),
    ])
    raw_final = sse([
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': 'OK'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}], 'usage': usage}),
        ('', '[DONE]'),
    ])
    ta = httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw_chunks))
    tb = httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw_final))
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (ta, tb)))
    assert report['counts'] == {'different': 1}
    assert report['cases'][0]['platform_a']['verdict'] == 'pass'
    assert report['cases'][0]['platform_b']['verdict'] == 'fail'


def test_anthropic_thinking_tool_roundtrip_preserves_signature_and_system_cache_blocks(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['anthropic__thinking_tool_roundtrip', 'anthropic__system_blocks_cache_control'],
                       options={'profile': 'zhipu'}))
    seen = {'a': [], 'b': []}
    def make_side(side):
        def handle(req):
            body = json.loads(req.content)
            seen[side].append(body)
            if body.get('tools'):
                if any(m.get('role') == 'user' and isinstance(m.get('content'), list) and m['content'][0].get('type') == 'tool_result' for m in body['messages']):
                    asst = body['messages'][1]
                    assert asst['content'][0] == {'type': 'thinking', 'thinking': 'plan-' + side, 'signature': 'sig-' + side}
                    assert asst['content'][1]['id'] == 'call-' + side
                    return httpx.Response(200, json=response('anthropic', 'cobalt-4e61'))
                data = response('anthropic', '', calls=['north'])
                data['content'][0]['id'] = 'call-' + side
                data['content'].insert(0, {'type': 'thinking', 'thinking': 'plan-' + side, 'signature': 'sig-' + side})
                return httpx.Response(200, json=data)
            assert isinstance(body['system'], list) and body['system'][0]['cache_control'] == {'type': 'ephemeral'}
            data = response('anthropic', 'OK')
            data['usage']['cache_creation_input_tokens'] = 24
            data['usage']['cache_read_input_tokens'] = 0
            return httpx.Response(200, json=data)
        return httpx.MockTransport(handle)
    report = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (make_side('a'), make_side('b'))))
    assert report['counts'] == {'consistent': 2}
    assert all(row['platform_a']['verdict'] == 'pass' and row['platform_b']['verdict'] == 'pass' for row in report['cases'])


def test_responses_json_schema_and_openai_stream_include_usage_validation(tmp_path):
    s_schema = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                              target_b=dict(object_id='b', model='glm-5.4-b'),
                              case_ids=['responses__param_json_schema'], options={'profile': 'zhipu'}))
    ok = httpx.MockTransport(lambda r: httpx.Response(200, json=response('responses', '{"name":"Tom","age":30,"status":"active"}')))
    bad = httpx.MockTransport(lambda r: httpx.Response(200, json=response('responses', '{"name":"Tom","age":"30","status":"active","extra":1}')))
    rep = asyncio.run(execute_pair(s_schema, A, B, ('', ''), tmp_path / 'schema', (ok, bad)))
    assert rep['counts'] == {'different': 1}
    assert rep['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep['cases'][0]['platform_b']['verdict'] == 'fail'
    assert any(c['id'] == 'step1.schema' and c['status'] == 'fail' for c in rep['cases'][0]['platform_b']['checks'])

    s_usage = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                             target_b=dict(object_id='b', model='glm-5.4-b'),
                             case_ids=['openai__stream_include_usage'], options={'profile': 'zhipu'}))
    raw_no_usage = sse([
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': '1, 2, 3'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}),
        ('', '[DONE]'),
    ])
    rep_u = asyncio.run(execute_pair(s_usage, A, B, ('', ''), tmp_path / 'usage',
                                     (transport('openai'), httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw_no_usage)))))
    assert rep_u['counts'] == {'different': 1}
    assert rep_u['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_u['cases'][0]['platform_b']['verdict'] == 'fail'
    assert any(d['id'] == 'step1.final_usage' for d in rep_u['cases'][0]['comparison']['differences'])


def test_input_token_repeat_stability_catches_fluctuation_and_handles_anthropic_cache_split(tmp_path):
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['openai__input_token_repeat_stability'], options={'profile': 'zhipu'}))
    def make_seq(seq, protocol='openai'):
        idx = [0]
        def handle(req):
            val = seq[idx[0]]
            idx[0] += 1
            data = response(protocol, 'OK')
            if protocol == 'openai':
                data['usage']['prompt_tokens'] = val
                data['usage']['total_tokens'] = val + 2
            elif isinstance(val, dict):
                data['usage'].update(val)
            else:
                data['usage']['input_tokens'] = val
            return httpx.Response(200, json=data)
        return httpx.MockTransport(handle)

    # Identical stable endpoints with small 4-token template difference compare consistent.
    same = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'same', (make_seq([120, 120, 120]), make_seq([124, 124, 124]))))
    assert same['counts'] == {'consistent': 1} and same['requests_sent'] == 6

    # Fluctuating B endpoint fails stability and reports difference.
    drift = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'drift', (make_seq([120, 120, 120]), make_seq([120, 148, 120]))))
    assert drift['counts'] == {'different': 1}
    assert drift['cases'][0]['platform_a']['verdict'] == 'pass'
    assert drift['cases'][0]['platform_b']['verdict'] == 'fail'
    diff = next(d for d in drift['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_stability')
    assert '波动' in diff['diagnosis']

    # Anthropic implicit cache split keeps effective_input_tokens constant across 3 calls.
    s_anth = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                            target_b=dict(object_id='b', model='glm-5.4-b'),
                            case_ids=['anthropic__input_token_repeat_stability'], options={'profile': 'zhipu'}))
    a_seq = [120, 120, 120]
    b_seq = [
        {'input_tokens': 10, 'cache_creation_input_tokens': 110, 'cache_read_input_tokens': 0},
        {'input_tokens': 10, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 110},
        {'input_tokens': 10, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 110},
    ]
    anth_rep = asyncio.run(execute_pair(s_anth, A, B, ('', ''), tmp_path / 'anth',
                                        (make_seq(a_seq, 'anthropic'), make_seq(b_seq, 'anthropic'))))
    assert anth_rep['counts'] == {'consistent': 1}
    assert anth_rep['cases'][0]['platform_b']['verdict'] == 'pass'


def test_input_token_baseline_slope_distinguishes_injection_vs_multiplier_vs_template(tmp_path):
    from thvv.consistency.report import render
    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4-b'),
                       case_ids=['openai__input_token_baseline_slope'], options={'profile': 'zhipu'}))
    def make_pair(t0, t1, finish='stop'):
        step = [0]
        def handle(req):
            val = t0 if step[0] == 0 else t1
            step[0] += 1
            data = response('openai', '' if finish == 'length' else 'OK', finish=finish)
            data['usage']['prompt_tokens'] = val
            data['usage']['total_tokens'] = val + 2
            return httpx.Response(200, json=data)
        return httpx.MockTransport(handle)

    # Small template offset (+6) and different stop/length finish on thinking model still compares consistent.
    ok = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'ok', (make_pair(12, 712, 'stop'), make_pair(18, 718, 'length'))))
    assert ok['counts'] == {'consistent': 1}

    # Fixed hidden prompt injection (+180 intercept, slope k=1.00).
    inj_dir = tmp_path / 'inj'
    inj = asyncio.run(execute_pair(s, A, B, ('', ''), inj_dir, (make_pair(12, 712), make_pair(192, 892))))
    assert inj['counts'] == {'different': 1}
    diff_inj = next(d for d in inj['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_slope')
    assert '隐藏' in diff_inj['diagnosis'] and '+180' in diff_inj['diagnosis']
    html = render(inj_dir, {'id': 'task-12345678'})
    assert '疑似隐藏 Prompt/模板注入' in html

    # Billing multiplier / tokenizer mismatch (+2 intercept, slope k=1.20).
    mult = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'mult', (make_pair(12, 712), make_pair(14, 854))))
    assert mult['counts'] == {'different': 1}
    diff_mult = next(d for d in mult['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_slope')
    assert '斜率' in diff_mult['diagnosis'] and '倍率' in diff_mult['diagnosis']


def test_input_token_tool_overhead_image_cost_and_context_fidelity_diagnostics(tmp_path):
    # 1. Tool overhead: bloated prompt-based tool wrapping (+75 vs +350).
    s_tool = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                            target_b=dict(object_id='b', model='glm-5.4-b'),
                            case_ids=['openai__input_token_tool_overhead'], options={'profile': 'zhipu'}))
    def make_delta(base, extra):
        step = [0]
        def handle(req):
            val = base if step[0] == 0 else base + extra
            step[0] += 1
            data = response('openai', 'OK')
            data['usage']['prompt_tokens'] = val
            data['usage']['total_tokens'] = val + 2
            return httpx.Response(200, json=data)
        return httpx.MockTransport(handle)
    rep_tool = asyncio.run(execute_pair(s_tool, A, B, ('', ''), tmp_path / 'tool', (make_delta(20, 75), make_delta(20, 350))))
    assert rep_tool['counts'] == {'different': 1}
    diff_tool = next(d for d in rep_tool['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_tool_overhead')
    assert '模板改写' in diff_tool['diagnosis']

    # 2. VLM image cost: patch count vs huge fixed/base64 accounting (+64 vs +1024).
    s_img = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                           target_b=dict(object_id='b', model='glm-5.4-b'),
                           case_ids=['openai__input_token_image_cost'], options={'profile': 'zhipu'}))
    rep_img = asyncio.run(execute_pair(s_img, A, B, ('', ''), tmp_path / 'img', (make_delta(20, 64), make_delta(20, 1024))))
    assert rep_img['counts'] == {'different': 1}
    diff_img = next(d for d in rep_img['cases'][0]['comparison']['differences'] if d['id'] == 'input_token_image_cost')
    assert '256×256 图片输入' in diff_img['diagnosis']

    # 3. Context fidelity: silent middle truncation loses ANCHOR-MID-482 and drops input tokens.
    s_fid = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                           target_b=dict(object_id='b', model='glm-5.4-b'),
                           case_ids=['openai__input_token_context_fidelity'], options={'profile': 'zhipu'}))
    def make_fid(text, in_tok):
        data = response('openai', text)
        data['usage']['prompt_tokens'] = in_tok
        data['usage']['total_tokens'] = in_tok + 10
        return httpx.MockTransport(lambda r: httpx.Response(200, json=data))
    rep_fid = asyncio.run(execute_pair(s_fid, A, B, ('', ''), tmp_path / 'fid',
                                       (make_fid('ANCHOR-HEAD-719|ANCHOR-MID-482|ANCHOR-TAIL-905', 2600),
                                        make_fid('ANCHOR-HEAD-719|ANCHOR-TAIL-905', 1400))))
    assert rep_fid['counts'] == {'different': 1}
    assert rep_fid['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_fid['cases'][0]['platform_b']['verdict'] == 'fail'
    diff_ids = {d['id'] for d in rep_fid['cases'][0]['comparison']['differences']}
    assert {'step1.anchors', 'step1.long_input_tokens'} <= diff_ids


def test_think_tag_literal_detects_hijacked_swallowed_and_streaming_corruption(tmp_path):
    # 1. Anthropic non-streaming: exact user curl payload; genuine model thinking still passes when text is preserved.
    s_anth = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                            target_b=dict(object_id='b', model='glm-5.3-flash'),
                            case_ids=['anthropic__think_tag_literal'], options={'profile': 'zhipu'}))
    good_a = response('anthropic', 'A<think>B</think>C')
    good_a['content'].insert(0, {'type': 'thinking', 'thinking': 'Output the literal text exactly.'})
    hijacked_b = response('anthropic', 'AC')
    hijacked_b['content'].insert(0, {'type': 'thinking', 'thinking': 'B'})
    rep = asyncio.run(execute_pair(s_anth, A, B, ('', ''), tmp_path / 'anth_hijack',
                                   (httpx.MockTransport(lambda r: httpx.Response(200, json=good_a)),
                                    httpx.MockTransport(lambda r: httpx.Response(200, json=hijacked_b)))))
    assert rep['counts'] == {'different': 1}
    assert rep['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep['cases'][0]['platform_b']['verdict'] == 'fail'
    b_check = next(c for c in rep['cases'][0]['platform_b']['checks'] if c['id'] == 'step1.think_tag_literal')
    assert b_check['actual']['behavior'] == 'hijacked_to_reasoning'

    # Swallowed before </think> (only "C" remains).
    swallowed = response('anthropic', 'C')
    rep_sw = asyncio.run(execute_pair(s_anth, A, B, ('', ''), tmp_path / 'anth_swallow',
                                      (httpx.MockTransport(lambda r: httpx.Response(200, json=good_a)),
                                       httpx.MockTransport(lambda r: httpx.Response(200, json=swallowed)))))
    b_sw = next(c for c in rep_sw['cases'][0]['platform_b']['checks'] if c['id'] == 'step1.think_tag_literal')
    assert b_sw['actual']['behavior'] == 'swallowed_before_close_tag'

    # 2. OpenAI streaming: stateful parser splits <think>B</think> into reasoning_content leaving "AC".
    s_stream = normalize(dict(mode='consistency', object_id='a', model='glm-5.3-flash',
                              target_b=dict(object_id='b', model='glm-5.3-flash'),
                              case_ids=['openai__think_tag_literal_stream'], options={'profile': 'zhipu'}))
    usage = {'prompt_tokens': 20, 'completion_tokens': 8, 'total_tokens': 28}
    raw_bad = sse([
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'A'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'reasoning_content': 'B'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': 'C'}}]}),
        ('', {'id': '1', 'model': 'm', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}], 'usage': usage}),
        ('', '[DONE]'),
    ])
    rep_st = asyncio.run(execute_pair(s_stream, A, B, ('', ''), tmp_path / 'stream_hijack',
                                      (transport('openai'),
                                       httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw_bad)))))
    assert rep_st['counts'] == {'different': 1}
    assert rep_st['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_st['cases'][0]['platform_b']['verdict'] == 'fail'
    b_st = next(c for c in rep_st['cases'][0]['platform_b']['checks'] if c['id'] == 'step1.think_tag_literal')
    assert b_st['actual']['behavior'] == 'hijacked_to_reasoning'


def test_stop_sequence_in_reasoning_png_size_and_anthropic_thinking_budget(tmp_path):
    import base64
    import struct
    from thvv.consistency.wire import RED_PNG_B64, GREEN_PNG_B64, BLUE_PNG_B64

    # 1. Built-in VLM PNGs are 256x256 (large enough for ViT patches) and compact.
    for b64 in (RED_PNG_B64, GREEN_PNG_B64, BLUE_PNG_B64):
        raw = base64.b64decode(b64)
        assert raw[:8] == b'\x89PNG\r\n\x1a\n'
        width, height = struct.unpack('>II', raw[16:24])
        assert (width, height) == (256, 256)
        assert len(raw) < 1024

    # 2. Anthropic thinking cases carry standard budget_tokens < max_tokens.
    anth_cases = {c['id']: c for c in catalog('zhipu', 'anthropic')}
    for cid in ('anthropic__thinking_enabled', 'anthropic__thinking_tool_roundtrip'):
        ov = anth_cases[cid]['overrides']
        assert ov['thinking'] == {'type': 'enabled', 'budget_tokens': 1024}
        assert ov['max_tokens'] > ov['thinking']['budget_tokens']

    # 3. Anthropic stop_sequence truncated mid-thinking is treated as effective and consistent with text truncation.
    s_anth = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                            target_b=dict(object_id='b', model='glm-5.4'),
                            case_ids=['anthropic__param_stop'], options={'profile': 'zhipu'}))
    a_text_stop = {
        'id': 'msg_a', 'type': 'message', 'role': 'assistant', 'model': 'glm-5.4', 'stop_reason': 'end_turn',
        'content': [
            {'type': 'thinking', 'thinking': 'List 1 to 20 separated by commas.'},
            {'type': 'text', 'text': '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, '},
        ],
        'usage': {'input_tokens': 38, 'output_tokens': 72},
    }
    b_think_stop = {
        'id': 'msg_b', 'type': 'message', 'role': 'assistant', 'model': 'glm-5.4', 'stop_reason': 'end_turn',
        'content': [
            {'type': 'thinking', 'thinking': 'I will output: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, '},
        ],
        'usage': {'input_tokens': 38, 'output_tokens': 112},
    }
    rep = asyncio.run(execute_pair(s_anth, A, B, ('', ''), tmp_path / 'anth_stop_think',
                                   (httpx.MockTransport(lambda r: httpx.Response(200, json=a_text_stop)),
                                    httpx.MockTransport(lambda r: httpx.Response(200, json=b_think_stop)))))
    assert rep['counts'] == {'consistent': 1}
    assert rep['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep['cases'][0]['platform_b']['verdict'] == 'pass'
    b_chk = next(c for c in rep['cases'][0]['platform_b']['checks'] if c['id'] == 'step1.stop_match')
    assert b_chk['status'] == 'pass' and '思考阶段触发截断' in b_chk['actual']

    # 4. If stop_sequence failed (15/20 leaked inside thinking), it still fails.
    b_think_leaked = {
        'id': 'msg_bad', 'type': 'message', 'role': 'assistant', 'model': 'glm-5.4', 'stop_reason': 'end_turn',
        'content': [
            {'type': 'thinking', 'thinking': 'Draft: 1, 2, ..., 10, 11, 12, 13, 14, 15, 16, 20'},
        ],
        'usage': {'input_tokens': 38, 'output_tokens': 120},
    }
    rep_bad = asyncio.run(execute_pair(s_anth, A, B, ('', ''), tmp_path / 'anth_stop_leak',
                                       (httpx.MockTransport(lambda r: httpx.Response(200, json=a_text_stop)),
                                        httpx.MockTransport(lambda r: httpx.Response(200, json=b_think_leaked)))))
    assert rep_bad['counts'] == {'different': 1}
    assert rep_bad['cases'][0]['platform_b']['verdict'] == 'fail'

    # 5. OpenAI stop_sequence truncated mid-reasoning with content=None also passes both content_type and stop_match.
    s_oai = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                           target_b=dict(object_id='b', model='glm-5.4'),
                           case_ids=['openai__param_stop'], options={'profile': 'zhipu'}))
    oai_a = response('openai', '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, ')
    oai_b = {
        'id': 'chatcmpl_b', 'object': 'chat.completion', 'created': 1, 'model': 'glm-5.4',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {
            'role': 'assistant', 'content': None,
            'reasoning_content': 'Draft: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, ',
        }}],
        'usage': {'prompt_tokens': 30, 'completion_tokens': 50, 'total_tokens': 80},
    }
    rep_oai = asyncio.run(execute_pair(s_oai, A, B, ('', ''), tmp_path / 'oai_stop_think',
                                       (httpx.MockTransport(lambda r: httpx.Response(200, json=oai_a)),
                                        httpx.MockTransport(lambda r: httpx.Response(200, json=oai_b)))))
    assert rep_oai['counts'] == {'consistent': 1}
    assert rep_oai['cases'][0]['platform_b']['verdict'] == 'pass'


def test_kimi_k3_preflight_cases_verify_stop_isolation_dynamic_tools_and_128_name(tmp_path):
    from thvv.consistency.wire import LONG_TOOL_NAME_128

    # 1. stop_not_in_reasoning: detects B prematurely stopping inside reasoning_content as A-level failure.
    s_stop = normalize(dict(mode='consistency', object_id='a', model='kimi-k3',
                            target_b=dict(object_id='b', model='kimi-k3-vendor'),
                            case_ids=['openai__kimi_stop_not_in_reasoning'], options={'profile': 'kimi'}))
    b_truncated_in_reasoning = {
        'id': 'chat-b', 'object': 'chat.completion', 'created': 1, 'model': 'kimi-k3-vendor',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {
            'role': 'assistant', 'content': '',
            'reasoning_content': 'The user wants <block>no',
        }}],
        'usage': {'prompt_tokens': 20, 'completion_tokens': 12, 'total_tokens': 32},
    }
    rep_stop = asyncio.run(execute_pair(s_stop, A, B, ('', ''), tmp_path / 'k3_stop',
                                        (transport('openai'),
                                         httpx.MockTransport(lambda r: httpx.Response(200, json=b_truncated_in_reasoning)))))
    assert rep_stop['counts'] == {'different': 1}
    assert rep_stop['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_stop['cases'][0]['platform_b']['verdict'] == 'fail'
    assert rep_stop['cases'][0]['comparison']['severity'] == 'A'

    # 2. 128-char tool name: detects silent truncation to 64 chars on B.
    s_128 = normalize(dict(mode='consistency', object_id='a', model='kimi-k3',
                           target_b=dict(object_id='b', model='kimi-k3-vendor'),
                           case_ids=['openai__kimi_tool_name_128'], options={'profile': 'kimi'}))
    seen_128 = []
    def trunc_128(data):
        for tc in data['choices'][0]['message'].get('tool_calls', []):
            tc['function']['name'] = tc['function']['name'][:64]
    rep_128 = asyncio.run(execute_pair(s_128, A, B, ('', ''), tmp_path / 'k3_128',
                                       (transport('openai', seen=seen_128), transport('openai', mutate=trunc_128))))
    assert len(seen_128[0]['tools'][0]['function']['name']) == 128
    assert seen_128[0]['tools'][0]['function']['name'] == LONG_TOOL_NAME_128
    assert rep_128['counts'] == {'different': 1}
    assert rep_128['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_128['cases'][0]['platform_b']['verdict'] == 'fail'

    # 3. Dynamic tools in system message: no top-level tools, tools declared inside messages[0].
    s_dyn = normalize(dict(mode='consistency', object_id='a', model='kimi-k3',
                           target_b=dict(object_id='b', model='kimi-k3-vendor'),
                           case_ids=['openai__kimi_dynamic_tools_system'], options={'profile': 'kimi'}))
    seen_dyn = []
    rep_dyn = asyncio.run(execute_pair(s_dyn, A, B, ('', ''), tmp_path / 'k3_dyn',
                                       (transport('openai', seen=seen_dyn), transport('openai'))))
    assert 'tools' not in seen_dyn[0]
    assert seen_dyn[0]['messages'][0]['role'] == 'system' and seen_dyn[0]['messages'][0]['tools']
    assert rep_dyn['counts'] == {'consistent': 1}
    assert rep_dyn['cases'][0]['platform_a']['verdict'] == 'pass'

    # 4. Negative cases: required without tools & malformed tool_calls missing function.name must reject with 4xx.
    s_neg = normalize(dict(mode='consistency', object_id='a', model='kimi-k3',
                           target_b=dict(object_id='b', model='kimi-k3-vendor'),
                           case_ids=['openai__kimi_tool_choice_required_no_tools', 'openai__kimi_toolcall_reject_malformed'],
                           options={'profile': 'kimi'}))
    rep_neg = asyncio.run(execute_pair(s_neg, A, B, ('', ''), tmp_path / 'k3_neg',
                                       (transport('openai'), transport('openai'))))
    assert rep_neg['counts'] == {'consistent': 2}
    assert all(c['platform_a']['verdict'] == 'pass' and c['platform_b']['verdict'] == 'pass' for c in rep_neg['cases'])

    # 5. K3.1 Pro uses reasoning_effort="high" instead of legacy thinking object on openai__thinking_enabled.
    kimi_thinking = next(c for c in catalog('kimi', 'openai') if c['id'] == 'openai__thinking_enabled')
    assert kimi_thinking['overrides'].get('reasoning_effort') == 'high'
    assert 'thinking' not in kimi_thinking['overrides']

    # 6. Nested Tool Call JSON Schema (non-stream + stream) detects invalid enum / missing required field.
    s_schema = normalize(dict(mode='consistency', object_id='a', model='kimi-k3.1-pro',
                              target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
                              case_ids=['openai__kimi_tool_schema_nested'], options={'profile': 'kimi'}))
    def break_schema(data):
        for tc in data['choices'][0]['message'].get('tool_calls', []):
            tc['function']['arguments'] = json.dumps({'customer': {'name': 'Alice', 'tier': 'gold'}, 'items': []})
    rep_schema = asyncio.run(execute_pair(s_schema, A, B, ('', ''), tmp_path / 'k31_schema',
                                          (transport('openai'), transport('openai', mutate=break_schema))))
    assert rep_schema['counts'] == {'different': 1}
    assert rep_schema['cases'][0]['platform_a']['verdict'] == 'pass'
    assert rep_schema['cases'][0]['platform_b']['verdict'] == 'fail'
    assert rep_schema['cases'][0]['comparison']['severity'] == 'A'

    # 7. Recursive schema + invalid response_format rejected with 4xx; non-strict json_schema accepted.
    s_rf = normalize(dict(mode='consistency', object_id='a', model='kimi-k3.1-pro',
                          target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
                          case_ids=['openai__kimi_tool_schema_recursive_reject',
                                    'openai__kimi_response_format_nonstrict',
                                    'openai__kimi_response_format_invalid_reject'],
                          options={'profile': 'kimi'}))
    rep_rf = asyncio.run(execute_pair(s_rf, A, B, ('', ''), tmp_path / 'k31_rf',
                                      (transport('openai'), transport('openai'))))
    assert rep_rf['counts'] == {'consistent': 3}
    assert all(c['platform_a']['verdict'] == 'pass' and c['platform_b']['verdict'] == 'pass' for c in rep_rf['cases'])


def test_anthropic_url_normalization_404_fallback_and_explicit_override(tmp_path):
    from web import engine

    assert engine.endpoint('https://api.example.com/anthropic', 'anthropic') == 'https://api.example.com/anthropic/v1/messages'
    assert engine.endpoint('https://api.example.com/anthropic/v1', 'anthropic') == 'https://api.example.com/anthropic/v1/messages'
    assert engine.endpoint('https://api.example.com/anthropic/v1/messages', 'anthropic') == 'https://api.example.com/anthropic/v1/messages'
    assert engine.anthropic_fallback_url('https://api.example.com/v1/messages') == 'https://api.example.com/anthropic/v1/messages'
    assert engine.anthropic_fallback_url('https://api.example.com/messages') == 'https://api.example.com/anthropic/v1/messages'
    assert engine.anthropic_fallback_url('https://api.example.com/anthropic/v1/messages') is None

    # 1. Auto-fallback from /v1/messages (404) -> /anthropic/v1/messages (200), cached for subsequent cases.
    b_paths = []
    def b_handler(req):
        b_paths.append(req.url.path)
        if req.url.path == '/v1/messages':
            return httpx.Response(404, json={'error': {'type': 'not_found', 'message': 'use /anthropic/v1/messages'}})
        assert req.url.path == '/anthropic/v1/messages'
        body = json.loads(req.content)
        serialized = json.dumps(body, ensure_ascii=False)
        text = 'AX739516|BY624810' if 'AX739516' in serialized else 'OK'
        return httpx.Response(200, json=response('anthropic', text))

    s = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                       target_b=dict(object_id='b', model='glm-5.4'),
                       case_ids=['anthropic__basic_chat', 'anthropic__basic_multi_turn'],
                       options={'profile': 'zhipu'}))
    rep = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path / 'anth_fb',
                                   (transport('anthropic'), httpx.MockTransport(b_handler))))
    assert rep['counts'] == {'consistent': 2}
    # Case 1 probes /v1/messages -> 404 -> falls back to /anthropic/v1/messages; Case 2 hits /anthropic/v1/messages directly.
    assert b_paths == ['/v1/messages', '/anthropic/v1/messages', '/anthropic/v1/messages']

    # 2. Explicit anthropic_url on target bypasses /v1/messages completely (e.g. Zhipu /api/paas/v4 vs /api/anthropic/v1).
    c_paths = []
    def c_handler(req):
        c_paths.append(req.url.path)
        return httpx.Response(200, json=response('anthropic', 'OK'))
    target_custom = {**B, 'url': 'https://vendor.example/api/paas/v4', 'anthropic_url': 'https://vendor.example/api/anthropic'}
    s_one = normalize(dict(mode='consistency', object_id='a', model='glm-5.4',
                           target_b=dict(object_id='b', model='glm-5.4'),
                           case_ids=['anthropic__basic_chat'], options={'profile': 'zhipu'}))
    rep_custom = asyncio.run(execute_pair(s_one, A, target_custom, ('', ''), tmp_path / 'anth_custom',
                                          (transport('anthropic'), httpx.MockTransport(c_handler))))
    assert rep_custom['counts'] == {'consistent': 1}
    assert c_paths == ['/api/anthropic/v1/messages']


def test_openai_stream_choices_nested_usage_matches_top_level_usage(tmp_path):
    """Kimi official SSE emits usage under choices[0].usage; it must parse identically to top-level chunk.usage."""
    from thvv.consistency.wire import MARKER
    s = normalize(dict(mode='consistency', object_id='a', model='kimi-k3.1-pro',
                       target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
                       case_ids=['openai__stream_basic', 'openai__stream_include_usage'],
                       options={'profile': 'kimi'}))
    def make_sse(nested_usage: bool):
        def handle(req):
            chunks = [
                {'id': 'cmpl-1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'kimi-k3.1-pro',
                 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': MARKER}, 'finish_reason': None}]},
            ]
            usage = {'prompt_tokens': 12, 'completion_tokens': 5, 'total_tokens': 17}
            if nested_usage:
                chunks.append({
                    'id': 'cmpl-1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'kimi-k3.1-pro',
                    'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop', 'usage': usage}],
                })
            else:
                chunks.append({
                    'id': 'cmpl-1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'kimi-k3.1-pro',
                    'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}],
                })
                chunks.append({
                    'id': 'cmpl-1', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'kimi-k3.1-pro',
                    'choices': [], 'usage': usage,
                })
            body = ''.join(f'data: {json.dumps(c, ensure_ascii=False)}\n\n' for c in chunks) + 'data: [DONE]\n\n'
            return httpx.Response(200, content=body.encode(), headers={'content-type': 'text/event-stream'})
        return httpx.MockTransport(handle)

    rep = asyncio.run(execute_pair(s, A, B, ('', ''), tmp_path, (make_sse(True), make_sse(False))))
    assert rep['counts'] == {'consistent': 2}
    assert all(c['platform_a']['verdict'] == 'pass' and c['platform_b']['verdict'] == 'pass' for c in rep['cases'])


def test_tolerant_ok_history_anthropic_null_delta_usage_and_openai_reasoning_alias(tmp_path):
    """Verify OK/history punctuation tolerance, Anthropic null delta usage merge, and OpenAI reasoning alias."""
    from thvv.consistency.wire import normalize as wire_normalize, stream_result

    # 1. OK. vs OK and spaced history markers compare consistent & pass; wrong text still fails as A.
    s_txt = normalize(dict(
        mode='consistency', object_id='a', model='kimi-k3.1-pro',
        target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
        case_ids=['openai__basic_chat', 'openai__basic_multi_turn'],
        options={'profile': 'kimi'},
    ))
    def b_punct(req):
        body = json.loads(req.content)
        serialized = json.dumps(body, ensure_ascii=False)
        text = 'AX739516 | BY624810.' if 'AX739516' in serialized else 'OK.'
        return httpx.Response(200, json=response('openai', text))
    rep_txt = asyncio.run(execute_pair(
        s_txt, A, B, ('', ''), tmp_path / 'tolerant_txt',
        (transport('openai'), httpx.MockTransport(b_punct)),
    ))
    assert rep_txt['counts'] == {'consistent': 2}
    assert all(c['platform_b']['verdict'] == 'pass' for c in rep_txt['cases'])

    # 2. Anthropic message_delta with input_tokens=null must NOT clobber message_start input_tokens.
    anth_sse = (
        'event: message_start\n'
        'data: {"type":"message_start","message":{"id":"msg_1","type":"message","role":"assistant","model":"m","content":[],"usage":{"input_tokens":25,"output_tokens":1}}}\n\n'
        'event: content_block_delta\n'
        'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"OK"}}\n\n'
        'event: message_delta\n'
        'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"input_tokens":null,"output_tokens":12}}\n\n'
        'event: message_stop\n'
        'data: {"type":"message_stop"}\n\n'
    )
    obs_anth = stream_result('anthropic', anth_sse)
    assert obs_anth['usage']['input_tokens'] == 25
    assert obs_anth['usage']['output_tokens'] == 12

    # 3. OpenAI reasoning alias works in both non-stream normalize() and stream_result().
    obs_nonstream = wire_normalize('openai', {
        'id': 'c1', 'object': 'chat.completion', 'created': 1, 'model': 'm',
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': '80', 'reasoning': 'step by step'}, 'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': 5, 'completion_tokens': 3, 'total_tokens': 8},
    })
    assert obs_nonstream['reasoning_visible'] is True and obs_nonstream['reasoning_text'] == 'step by step'

    oai_sse = (
        'data: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"m","choices":[{"index":0,"delta":{"reasoning":"thinking..."},"finish_reason":null}]}\n\n'
        'data: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"m","choices":[{"index":0,"delta":{"content":"80"},"finish_reason":"stop"}]}\n\n'
        'data: [DONE]\n\n'
    )
    obs_stream = stream_result('openai', oai_sse)
    assert obs_stream['reasoning_visible'] is True and obs_stream['reasoning_text'] == 'thinking...'
