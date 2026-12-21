"""Protocol evidence, comparisons, and integration with existing task lifecycle."""
import asyncio
from copy import deepcopy
import json
import shutil
import threading

import httpx
import pytest

from tvv.consistency import VERSION
from tvv.consistency.catalog import DEFAULT_PROFILE, catalog, normalize, signature
from tvv.consistency.checks import evaluate
from tvv.consistency.runner import execute, save
from tvv.consistency.wire import MARKER, capture, request_body, stream_result
from web import connectivity, engine, interface
from web.app import publish_artifacts
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app


def spec(cases=None, **options):
    options.setdefault('operation', 'record')
    options.setdefault('profile', DEFAULT_PROFILE)
    return normalize(dict(mode='consistency', model='glm-5.3-flash', protocol='openai',
                          case_ids=cases or ['openai__basic_chat'], options=options))


def response(protocol='openai', text='OK', *, finish=None, calls=None, extra=None):
    if protocol == 'openai':
        message = {'role': 'assistant', 'content': text}
        if calls:
            message['tool_calls'] = [{'id': 'call-' + s, 'type': 'function', 'function': {'name': 'read_slot', 'arguments': json.dumps({'slot': s})}} for s in calls]
        data = dict(id='chat-id', model='glm-5.3-flash', object='chat.completion', created=1710000000,
                    choices=[{'index': 0, 'message': message, 'finish_reason': finish or ('tool_calls' if calls else 'stop')}],
                    usage=dict(prompt_tokens=10, completion_tokens=2, total_tokens=12))
        if extra:
            data.update(extra)
        return data
    if protocol == 'anthropic':
        content = [{'type': 'tool_use', 'id': 'call-' + s, 'name': 'read_slot', 'input': {'slot': s}} for s in calls] if calls else [{'type': 'text', 'text': text}]
        data = dict(id='msg-id', model='glm-5.3-flash', type='message', role='assistant', content=content,
                    stop_reason=finish or ('tool_use' if calls else 'end_turn'), usage={'input_tokens': 10, 'output_tokens': 2})
        if extra:
            data.update(extra)
        return data
    output = [{'type': 'function_call', 'id': 'item-' + s, 'call_id': 'call-' + s, 'name': 'read_slot', 'arguments': json.dumps({'slot': s})} for s in calls] if calls else [
        {'type': 'message', 'id': 'item-text', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}]
    data = dict(id='resp-id', object='response', model='glm-5.3-flash', status=finish or 'completed', output=output, usage={'input_tokens': 10, 'output_tokens': 2})
    if extra:
        data.update(extra)
    return data


def sse(rows):
    return ''.join(('event: ' + event + '\n' if event else '') + 'data: ' + (json.dumps(data, ensure_ascii=False) if isinstance(data, dict) else data) + '\n\n' for event, data in rows)


def transport(protocol='openai', *, mutate=None, seen=None):
    def handler(request):
        body = json.loads(request.content)
        if seen is not None:
            seen.append(body)
        limit = body.get('max_tokens', body.get('max_output_tokens'))
        has_dynamic_tools = any(isinstance(m, dict) and m.get('tools') for m in (body.get('messages') or []))
        has_malformed_tc = any(
            isinstance(m, dict) and any(isinstance(tc, dict) and isinstance(tc.get('function'), dict) and not tc['function'].get('name') for tc in (m.get('tool_calls') or []))
            for m in (body.get('messages') or [])
        )
        has_recursive_schema = any(
            isinstance(t, dict) and isinstance(t.get('function'), dict) and '$defs' in (t['function'].get('parameters') or {})
            for t in (body.get('tools') or [])
        )
        bad_resp_fmt = isinstance(body.get('response_format'), dict) and body['response_format'].get('type') == 'invalid_format'
        if (limit == 'invalid-integer'
                or not ('input' in body or 'messages' in body)
                or has_malformed_tc
                or has_recursive_schema
                or bad_resp_fmt
                or (body.get('tool_choice') == 'required' and not body.get('tools') and not has_dynamic_tools)):
            return httpx.Response(400, json={'error': {'type': 'invalid_request', 'code': '1214', 'message': 'bad input'}})
        serialized = json.dumps(body, ensure_ascii=False)
        if body.get('stream') is True:
            if protocol == 'anthropic':
                if body.get('tools'):
                    rows = [
                        ('message_start', {'message': response('anthropic')}),
                        ('content_block_start', {'index': 0, 'content_block': {'type': 'tool_use', 'id': 'call-north', 'name': 'read_slot', 'input': {}}}),
                        ('content_block_delta', {'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{"slot":"north"}'}}),
                        ('message_delta', {'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 4}}),
                        ('message_stop', {}),
                    ]
                else:
                    text = 'A<think>B</think>C' if 'A<think>B</think>C' in serialized else (MARKER if MARKER in serialized else 'OK')
                    rows = [
                        ('message_start', {'message': response('anthropic')}),
                        ('content_block_start', {'index': 0, 'content_block': {'type': 'text', 'text': ''}}),
                        ('content_block_delta', {'index': 0, 'delta': {'type': 'text_delta', 'text': text}}),
                        ('message_delta', {'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 4}}),
                        ('message_stop', {}),
                    ]
                return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=sse(rows))
            if protocol == 'responses':
                if body.get('tools'):
                    rows = [
                        ('response.created', {'response': response('responses')}),
                        ('response.output_item.added', {'output_index': 0, 'item': {'type': 'function_call', 'call_id': 'call-north', 'name': 'read_slot', 'arguments': ''}}),
                        ('response.function_call_arguments.delta', {'output_index': 0, 'delta': '{"slot":"north"}'}),
                        ('response.completed', {'response': response('responses', '', calls=['north'])}),
                    ]
                else:
                    text = 'A<think>B</think>C' if 'A<think>B</think>C' in serialized else (MARKER if MARKER in serialized else 'OK')
                    rows = [
                        ('response.created', {'response': response('responses')}),
                        ('response.output_text.delta', {'delta': text}),
                        ('response.completed', {'response': response('responses', text)}),
                    ]
                return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=sse(rows))
            usage = {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14}
            if body.get('tools'):
                if body.get('parallel_tool_calls'):
                    raw = sse([
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [
                            {'index': 0, 'id': 'call-north', 'type': 'function', 'function': {'name': 'read_slot', 'arguments': '{"slot":'}},
                            {'index': 1, 'id': 'call-south', 'type': 'function', 'function': {'name': 'read_slot', 'arguments': '{"slot":'}},
                        ]}}]}),
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {'tool_calls': [
                            {'index': 1, 'function': {'arguments': '"south"}'}},
                            {'index': 0, 'function': {'arguments': '"north"}'}},
                        ]}}]}),
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}], 'usage': usage}),
                        ('', '[DONE]'),
                    ])
                elif body['tools'][0].get('function', {}).get('name') == 'create_order':
                    order_args = json.dumps({'customer': {'name': 'Alice', 'tier': 'vip'}, 'items': [{'sku': 'SKU-100', 'qty': 2}]})
                    mid = len(order_args) // 2
                    raw = sse([
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'call-order', 'type': 'function', 'function': {'name': 'create_order', 'arguments': order_args[:mid]}}]}}]}),
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': order_args[mid:]}}]}}]}),
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}], 'usage': usage}),
                        ('', '[DONE]'),
                    ])
                else:
                    raw = sse([
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'call-north', 'type': 'function', 'function': {'name': 'read_slot', 'arguments': '{"slot":'}}]}}]}),
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '"north"}'}}]}}]}),
                        ('', {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}], 'usage': usage}),
                        ('', '[DONE]'),
                    ])
                return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw)
            stream_opts = body.get('stream_options') or {}
            text = ('A<think>B</think>C' if 'A<think>B</think>C' in serialized
                    else 'green' if 'image_url' in serialized
                    else MARKER if MARKER in serialized
                    else '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15')
            chunk1 = {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': text}}]}
            if stream_opts.get('chunk_include_usage') is True:
                chunk1['usage'] = usage
            chunk2 = {'id': 'chat-id', 'model': body['model'], 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}], 'usage': usage}
            raw = sse([('', chunk1), ('', chunk2), ('', '[DONE]')])
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=raw)
        has_tool_reply = ('"role": "tool"' in serialized or '"type": "tool_result"' in serialized or '"type": "function_call_output"' in serialized)
        if has_tool_reply:
            text = 'cobalt-4e61|maple-993b' if 'maple-993b' in serialized else 'cobalt-4e61'
            data = response(protocol, text)
        elif body.get('tools') == [{'type': 'web_search'}]:
            data = response(protocol, '1. DeepSeek 新闻一 https://example.com/1\n2. DeepSeek 新闻二 https://example.com/2')
            data['output'] = [
                {'type': 'web_search_call', 'id': 'ws-1', 'status': 'completed'},
                {'type': 'message', 'id': 'msg-ws', 'role': 'assistant', 'content': [{
                    'type': 'output_text',
                    'text': '1. DeepSeek 新闻一 https://example.com/1\n2. DeepSeek 新闻二 https://example.com/2',
                    'annotations': [{'type': 'url_citation', 'url': 'https://example.com/1', 'title': '新闻一'}],
                }]},
            ]
        elif (body.get('tools') or has_dynamic_tools) and body.get('tool_choice') not in ('none', {'type': 'none'}):
            slots = ['north', 'south'] if (body.get('parallel_tool_calls') or 'twice in parallel' in serialized) else ['north']
            data = response(protocol, '', calls=slots)
            if protocol == 'openai' and body.get('tools') and isinstance(body['tools'][0], dict):
                fn_name = (body['tools'][0].get('function') or {}).get('name')
                if fn_name == 'create_order':
                    for tc in data['choices'][0]['message'].get('tool_calls', []):
                        tc['function']['name'] = 'create_order'
                        tc['function']['arguments'] = json.dumps({'customer': {'name': 'Alice', 'tier': 'vip'}, 'items': [{'sku': 'SKU-100', 'qty': 2}]})
                elif fn_name and fn_name != 'read_slot':
                    for tc in data['choices'][0]['message'].get('tool_calls', []):
                        tc['function']['name'] = fn_name
            if protocol == 'anthropic' and (body.get('thinking') or {}).get('type') == 'enabled':
                data['content'].insert(0, {'type': 'thinking', 'thinking': 'Need to call read_slot', 'signature': 'sig-test-1'})
        elif limit == 16:
            fin = 'length' if protocol == 'openai' else 'max_tokens' if protocol == 'anthropic' else 'incomplete'
            data = response(protocol, '太阳系有八大行星', finish=fin)
            if protocol == 'openai':
                data['usage']['completion_tokens'] = 16
                data['usage']['total_tokens'] = 26
            else:
                data['usage']['output_tokens'] = 16
        elif body.get('stop') == ['</block>']:
            data = response(protocol, '<block>no', finish='stop')
            if protocol == 'openai':
                data['choices'][0]['message']['reasoning_content'] = 'The user wants <block>no</block>.'
        elif body.get('stop') == ['15'] or body.get('stop_sequences') == ['15']:
            fin = 'stop_sequence' if protocol == 'anthropic' else 'stop'
            data = response(protocol, '1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, ', finish=fin)
        elif 'AX739516' in serialized:
            data = response(protocol, 'AX739516|BY624810')
        elif 'What was the code' in serialized:
            data = response(protocol, 'MK9421')
            if protocol == 'openai' and (body.get('thinking') or {}).get('type') == 'enabled':
                data['choices'][0]['message']['reasoning_content'] = 'Recalling MK9421.'
        elif 'MK9421' in serialized:
            data = response(protocol, 'OK')
            if protocol == 'openai':
                data['choices'][0]['message']['reasoning_content'] = 'Remembering MK9421.'
        elif (body.get('thinking') or {}).get('type') == 'enabled' or body.get('reasoning_effort') in ('high', 'max'):
            data = response(protocol, '80')
            if protocol == 'openai':
                data['choices'][0]['message']['reasoning_content'] = '120 / 1.5 = 80'
                data['usage']['completion_tokens_details'] = {'reasoning_tokens': 8}
            elif protocol == 'anthropic':
                data['content'].insert(0, {'type': 'thinking', 'thinking': '120 / 1.5 = 80'})
        elif body.get('reasoning') and protocol == 'responses':
            data = response(protocol, '80')
            data['output'].insert(0, {'type': 'reasoning', 'id': 'rs-1', 'summary': [{'type': 'summary_text', 'text': '120 / 1.5 = 80'}]})
        elif (body.get('response_format') or {}).get('type') == 'json_object' or ((body.get('text') or {}).get('format') or {}).get('type') == 'json_object':
            data = response(protocol, '{"ok":true}')
        elif (body.get('response_format') or {}).get('type') == 'json_schema' or ((body.get('text') or {}).get('format') or {}).get('type') == 'json_schema':
            js = (body.get('response_format') or {}).get('json_schema') or {}
            data = response(protocol, '{"city":"Beijing"}' if js.get('strict') is False else '{"name":"Tom","age":30,"status":"active"}')
        elif 'ANCHOR-HEAD-719' in serialized:
            data = response(protocol, 'ANCHOR-HEAD-719|ANCHOR-MID-482|ANCHOR-TAIL-905')
        elif 'A<think>B</think>C' in serialized:
            data = response(protocol, 'A<think>B</think>C')
        elif 'two images in order' in serialized:
            data = response(protocol, 'red|blue')
        elif 'primary color of the image from the previous turn' in serialized:
            data = response(protocol, 'blue')
        elif 'image_url' in serialized or '"type": "image"' in serialized:
            from tvv.consistency.wire import BLUE_PNG_B64, GREEN_PNG_B64
            color = 'blue' if BLUE_PNG_B64 in serialized else 'green' if GREEN_PNG_B64 in serialized else 'red'
            data = response(protocol, color)
        else:
            extra = {'request_id': body['request_id']} if 'request_id' in body else None
            data = response(protocol, 'OK', extra=extra)
            if protocol == 'openai':
                data['usage']['prompt_cache_hit_tokens'] = 0
                data['usage']['prompt_cache_miss_tokens'] = 10
            elif protocol == 'anthropic' and isinstance(body.get('system'), list):
                data['usage']['cache_creation_input_tokens'] = 12
                data['usage']['cache_read_input_tokens'] = 0
        if 'ANCHOR-HEAD-719' in serialized:
            in_tokens = 2600
        elif 'Paragraph 01:' in serialized:
            in_tokens = 720
        elif 'Token accounting repeatability check.' in serialized:
            in_tokens = 120
        else:
            in_tokens = 10
            if body.get('tools'):
                in_tokens += 75
            if 'image_url' in serialized or '"type": "image"' in serialized:
                in_tokens += 64
        if protocol == 'openai':
            data['usage']['prompt_tokens'] = in_tokens
            data['usage']['total_tokens'] = in_tokens + data['usage']['completion_tokens']
        else:
            data['usage']['input_tokens'] = in_tokens
        if mutate:
            mutate(data)
        return httpx.Response(200, json=data)
    return httpx.MockTransport(handler)


def test_record_compare_and_changed_field(tmp_path):
    cases = [
        'openai__basic_chat',
        'openai__basic_multi_turn',
        'openai__param_json_object',
        'openai__error_missing_messages',
        'openai__error_invalid_param',
    ]
    s = spec(cases)
    official = asyncio.run(execute(s, 'http://fixture/v1', '', tmp_path / 'official', transport=transport('openai')))
    assert all(c['verdict'] == 'pass' and c['reference_usable'] for c in official['cases'])
    s['options'].update(operation='compare', reference='official')
    candidate = asyncio.run(execute(s, 'http://fixture/v1', '', tmp_path / 'candidate', official, transport=transport('openai')))
    assert candidate['counts'] == {'consistent': 5}
    different = asyncio.run(execute(s, 'http://fixture/v1', '', tmp_path / 'different', official,
                                    transport=transport('openai', mutate=lambda d: d.pop('usage'))))
    assert different['counts']['different'] == 3
    assert different['status'] == 'completed'


def test_interleaved_stream_tools_keep_arguments_separate():
    def chunk(calls): return ('', {'choices': [{'index': 0, 'delta': {'tool_calls': calls}}]})
    raw = sse([chunk([{'index': 0, 'id': 'a', 'function': {'name': 'read_slot', 'arguments': '{"slot":'}},
                      {'index': 1, 'id': 'b', 'function': {'name': 'read_slot', 'arguments': '{"slot":'}}]),
               chunk([{'index': 1, 'function': {'arguments': '"south"}'}}, {'index': 0, 'function': {'arguments': '"north"}'}}]),
               ('', {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]}), ('', '[DONE]')])
    result = stream_result('openai', raw)
    assert result['terminal']
    assert [c['arguments'] for c in result['calls']] == [{'slot': 'north'}, {'slot': 'south'}]
    assert not stream_result('openai', raw.replace('data: [DONE]\n\n', ''))['terminal']
    assert not stream_result('openai', raw.rstrip())['terminal']


@pytest.mark.parametrize('protocol', ['anthropic', 'responses'])
def test_native_stream_tool_events(protocol):
    if protocol == 'anthropic':
        rows = [('message_start', {'message': response(protocol)}),
                ('content_block_start', {'index': 0, 'content_block': {'type': 'tool_use', 'id': 'a', 'name': 'read_slot', 'input': {}}}),
                ('content_block_delta', {'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{"slot":"north"}'}}),
                ('message_delta', {'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 4}}), ('message_stop', {})]
    else:
        rows = [('response.created', {'response': response(protocol)}),
                ('response.output_item.added', {'output_index': 0, 'item': {'type': 'function_call', 'call_id': 'a', 'name': 'read_slot', 'arguments': ''}}),
                ('response.function_call_arguments.delta', {'output_index': 0, 'delta': '{"slot":"north"}'}),
                ('response.completed', {'response': response(protocol, '', calls=['north'])})]
    result = stream_result(protocol, sse(rows))
    assert result['terminal'] and result['calls'][0]['arguments'] == {'slot': 'north'}


def test_deadline_is_total_and_never_retries():
    count = []
    async def handler(request):
        count.append(1)
        await asyncio.sleep(.1)
        return httpx.Response(200, json=response('openai'))
    result = asyncio.run(capture('http://fixture', '', 'openai', {}, .01, httpx.MockTransport(handler)))
    assert not result['complete'] and '超时' in result['error'] and count == [1]


@pytest.mark.parametrize('status', [401, 403, 429, 500])
def test_service_error_never_becomes_valid_reference(status):
    ev = asyncio.run(capture('http://fixture', '', 'openai', {}, 1, httpx.MockTransport(lambda r: httpx.Response(status, json={'error': {'message': 'unavailable'}}))))
    result = evaluate('openai', catalog()[0], [ev])
    assert result['verdict'] == 'unknown' and not result['reference_usable']


def test_secrets_redacted_without_corrupting_json(tmp_path):
    file = tmp_path / 'evidence.json'
    save(file, {'ok': True, 'text': 'key=true', 'nested': ['true']}, 'true')
    data = json.loads(file.read_text())
    assert data == {'ok': True, 'text': 'key=[REDACTED]', 'nested': ['[REDACTED]']}


def test_vendor_catalogs_are_grouped_by_protocol_and_preserve_signatures():
    assert list(interface.metadata()['profiles']) == ['zhipu', 'deepseek', 'kimi', 'minimax']
    assert len(catalog('zhipu', 'openai')) == 41
    assert len(catalog('zhipu', 'anthropic')) == 25
    assert len(catalog('zhipu', 'responses')) == 25
    assert len(catalog('deepseek', 'openai')) == 36
    assert len(catalog('deepseek', 'anthropic')) == 25
    assert len(catalog('deepseek', 'responses')) == 25
    assert len(catalog('kimi', 'openai')) == 49
    assert len(catalog('kimi', 'anthropic')) == 25
    assert len(catalog('kimi', 'responses')) == 25
    assert len(catalog('minimax', 'openai')) == 35
    assert len(catalog('minimax', 'anthropic')) == 26
    assert len(catalog('minimax', 'responses')) == 25
    # Verify all 4 vendors share the exact same unified non-special base IDs across all 3 protocols.
    base_ids = {c['id'] for c in catalog('zhipu') if c['group'] != 'special'}
    assert len(base_ids) == 84
    for vendor in ('deepseek', 'kimi', 'minimax'):
        assert {c['id'] for c in catalog(vendor) if c['group'] != 'special'} == base_ids
    rows = catalog('zhipu')
    assert len(rows) == 91
    assert {c['protocol'] for c in rows} == {'openai', 'anthropic', 'responses'}
    assert all(c['doc_ref'] and c['category'] and c['id'].startswith(c['protocol'] + '__') for c in rows)

    a = spec()
    b = spec()
    b['model'] = 'different-deployment-alias'
    assert signature(a, rows[0]) == signature(b, rows[0])
    b['options']['timeout'] = '120'
    b['options']['provider-name'] = '候选供应商'
    assert signature(a, rows[0]) == signature(b, rows[0])
    assert request_body(a, rows[0]) == request_body({**b, 'model': a['model']}, rows[0])
    changed = deepcopy(rows[0])
    changed['overrides']['max_tokens'] = 16
    assert signature(a, rows[0]) != signature(a, changed)


def test_case_limits_and_output_tokens_rejection():
    s = spec()
    for item in catalog('zhipu'):
        body = request_body(s, item)
        field = ('max_output_tokens' if item['protocol'] == 'responses'
                 else 'max_completion_tokens' if 'max_completion_tokens' in body
                 else 'max_tokens')
        display = item['output_limit']
        assert display['field'] == field and display['sent'] == (field in body)
        if field in body:
            assert display['value'] == body[field]
    assert 'output_tokens' not in interface.metadata()['defaults']
    with pytest.raises(ValueError, match='输出上限已由各用例定义'):
        spec(**{'output-tokens': '512'})


def test_signature_includes_effective_request_template(monkeypatch):
    from tvv.consistency import wire
    item = catalog()[0]
    s = spec()
    before = signature(s, item)
    original = wire.request_body
    def changed_request(spec, item):
        body = original(spec, item)
        body['messages'][0]['content'] = 'A changed request'
        return body
    monkeypatch.setattr(wire, 'request_body', changed_request)
    assert signature(s, item) != before


def test_console_reference_snapshot_survives_deletion_and_checks_conditions(tmp_path, monkeypatch):
    monkeypatch.setattr(connectivity, 'check', lambda *args: {'ready': True})
    monkeypatch.setattr(engine, 'readiness', lambda: pytest.fail('must not require EvalScope'))
    app = create_app(tmp_path / 'store', run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        store = app.state.store
        obj = client.post('/api/objects', json={'name': 'fixture', 'url': 'http://fixture/v1', 'api_key': 'fixture-secret'}).json()
        body = dict(mode='consistency', object_id=obj['id'], model='glm-5.3-flash', protocol='openai',
                    case_ids=['openai__basic_chat'], options={'operation': 'record', 'provider-name': '智谱原厂'})
        created = client.post('/api/tasks', json=body)
        assert created.status_code == 201, created.text
        record = created.json()
        folder = store.directory / 'tasks' / record['id']
        asyncio.run(execute(record['spec'], obj['url'], '', folder / 'work/consistency/results', transport=transport('openai')))
        publish_artifacts(folder / 'work', folder / 'artifacts', {})
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (record['id'],))
        assert client.get('/api/interface/references').json()[0]['case_ids'] == ['openai__basic_chat']
        assert client.get('/api/interface/references').json()[0]['provider_name'] == '智谱原厂'
        body['options'] = {'operation': 'compare', 'reference': record['id'], 'provider-name': '候选-B'}
        candidate = client.post('/api/tasks', json=body)
        assert candidate.status_code == 201, candidate.text
        task = candidate.json()
        dest = store.directory / 'tasks' / task['id']
        snapshot = json.loads((dest / 'reference.json').read_text())
        assert snapshot['identity']['provider_name'] == '智谱原厂'
        assert task['spec']['options']['provider-name'] == '候选-B'
        second = client.post('/api/tasks', json=body)
        assert second.status_code == 201 and second.json()['queue_position'] == 2
        assert client.post('/api/tasks/' + second.json()['id'] + '/cancel').json()['cancelled']
        artifacts = dest / 'artifacts/consistency'
        artifacts.mkdir(parents=True)
        shutil.copy2(dest / 'reference.json', artifacts / 'reference.json')
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task['id'],))
        assert client.delete('/api/tasks/' + record['id']).status_code == 200
        replay = client.post('/api/tasks/' + task['id'] + '/replay', json=body)
        assert replay.status_code == 201, replay.text
        app.state.runner.preflight(store.task(replay.json()['id'], private=True), threading.Event())
        store.execute("UPDATE tasks SET status='interrupted' WHERE id=?", (replay.json()['id'],))
        body['options']['output-tokens'] = '1024'
        rejected = client.post('/api/tasks/' + task['id'] + '/replay', json=body)
        assert rejected.status_code == 422 and '输出上限已由各用例定义' in rejected.text
        del body['options']['output-tokens']
        reference_file = artifacts / 'reference.json'
        snapshot['rules_version'] = '2'
        reference_file.write_text(json.dumps(snapshot))
        rejected = client.post('/api/tasks/' + task['id'] + '/replay', json=body)
        assert rejected.status_code == 422 and '请重新采集原厂参考' in rejected.text
        assert client.get('/api/tasks/' + task['id']).status_code == 200
        snapshot['rules_version'] = VERSION
        snapshot['cases'][0]['signature'] = 'changed-request'
        reference_file.write_text(json.dumps(snapshot))
        rejected = client.post('/api/tasks/' + task['id'] + '/replay', json=body)
        assert rejected.status_code == 422 and '条件已变化' in rejected.text


def test_protocol_endpoints_and_parameter_validation():
    assert engine.endpoint('https://open.bigmodel.cn/api/paas/v4', 'openai') == 'https://open.bigmodel.cn/api/paas/v4/chat/completions'
    with pytest.raises(ValueError):
        normalize(dict(model='x', case_ids=['openai__nonexistent'], options={'profile': DEFAULT_PROFILE}))
    with pytest.raises(ValueError):
        spec(timeout='0')
    assert spec()['options']['provider-name'] == 'unknown'
    assert spec(**{'provider-name': '  '})['options']['provider-name'] == 'unknown'
    assert spec(**{'provider-name': ' 智谱-A_1.0 '})['options']['provider-name'] == '智谱-A_1.0'
    with pytest.raises(ValueError, match='供应商名称'):
        spec(**{'provider-name': '<b>vendor</b>'})


def test_stream_utf8_split_over_network_chunks():
    raw = sse([('', {'id': 'a', 'model': 'm', 'choices': [{'index': 0, 'delta': {'content': MARKER}}]}),
               ('', {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}), ('', '[DONE]')]).encode()
    class Bytes(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(0, len(raw), 2):
                yield raw[i:i + 2]
    ev = asyncio.run(capture('http://fixture', '', 'openai', {'stream': True}, 1,
                             httpx.MockTransport(lambda r: httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Bytes()))))
    assert ev['complete'] and ev['observed']['text'] == MARKER


def test_duplicate_json_keys_and_truncated_stream_are_not_reference():
    for raw, content_type in [('data: {"choices":[]}\n\n', 'text/event-stream'), ('{"id":"a","id":"b"}', 'application/json')]:
        ev = asyncio.run(capture('http://fixture', '', 'openai', {}, 1, httpx.MockTransport(
            lambda r: httpx.Response(200, headers={'content-type': content_type}, content=raw))))
        result = evaluate('openai', catalog()[0], [ev])
        assert not result['reference_usable']


def test_usage_values_ignored_but_invalid_counts_differ(tmp_path):
    s = spec()
    ref = asyncio.run(execute(s, 'http://fixture', '', tmp_path / 'ref', transport=transport('openai')))
    s['options'].update(operation='compare', reference='ref')
    for count, expected in [(42, 'consistent'), (-1, 'different')]:
        result = asyncio.run(execute(s, 'http://fixture', '', tmp_path / str(count), ref,
                             transport('openai', mutate=lambda d: d['usage'].update(prompt_tokens=count))))
        assert result['cases'][0]['comparison']['status'] == expected


def test_boolean_and_integer_never_compare_as_same_json_value(tmp_path):
    s = spec(cases=['openai__param_json_object'])
    ref = asyncio.run(execute(s, 'http://fixture', '', tmp_path / 'ref', transport=transport('openai')))
    s['options'].update(operation='compare', reference='ref')
    def wrong_type(data):
        data['choices'][0]['message']['content'] = '{"ok":1}'
    result = asyncio.run(execute(s, 'http://fixture', '', tmp_path / 'result', ref, transport('openai', mutate=wrong_type)))
    assert result['cases'][0]['verdict'] == 'fail'
    assert result['cases'][0]['comparison']['status'] == 'different'


def test_existing_connectivity_is_reused_once_per_protocol(tmp_path, monkeypatch):
    calls = []
    def check(url, model, protocol, key):
        calls.append(protocol)
        return {'ready': True, 'message': 'fixture connectivity', 'elapsed_ms': 1}
    monkeypatch.setattr(connectivity, 'check', check)
    app = create_app(tmp_path, run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        obj = client.post('/api/objects', json={'name': 'fixture', 'url': 'http://fixture/v1'}).json()
        payload = {'mode': 'consistency', 'object_id': obj['id'], 'model': 'glm-5.3-flash',
                   'case_ids': ['openai__basic_chat', 'openai__stream_basic'], 'options': {'operation': 'record'}}
        result = client.post('/api/tasks', json=payload)
        assert result.status_code == 201, result.text
        assert result.json()['status'] == 'queued' and not calls
        app.state.runner.preflight(app.state.store.task(result.json()['id'], private=True), threading.Event())
        assert calls == ['openai']
        assert result.json()['spec']['protocols'] == ['openai']


def test_prefix_cache_probe_wire_and_grading(tmp_path):
    """4-tier prefix cache probes (3k/5-step, 16k/60k/115k 3-step) build calibrated payloads across all 3 protocols and grade hits accurately."""
    from tvv.consistency.report import render as render_consistency_report
    from tvv.consistency.runner import execute_pair
    from tvv.consistency.wire import PREFIX_CACHE_TURNS, continuation, request_body

    def est_tokens(text):
        en = sum(1 for ch in text if ord(ch) < 128)
        return round(en / 4 + (len(text) - en) * 0.75)

    # 1. Verify 4-tier catalog, calibrated token scaling, and byte-identical multi-step continuation across all 3 protocols.
    tier_expect = [
        ('prefix_cache_3k', 5, 2200, 3800),
        ('prefix_cache_16k', 3, 13000, 19000),
        ('prefix_cache_60k', 3, 48000, 63000),
        ('prefix_cache_115k', 3, 95000, 123000),
    ]
    for proto in ('openai', 'anthropic', 'responses'):
        prev_len = 0
        for suffix, exp_steps, min_tok, max_tok in tier_expect:
            item = next(c for c in catalog('zhipu', proto) if c['id'] == f'{proto}__{suffix}')
            assert item['steps'] == exp_steps and item['category'] == '缓存命中探测' and item['group'] == 'advanced'
            b1 = request_body({'model': 'test-model'}, item, nonce='run-nonce-aaa')
            b1_other = request_body({'model': 'test-model'}, item, nonce='run-nonce-bbb')
            assert request_body({'model': 'test-model'}, item) == request_body({'model': 'test-model'}, item)
            bodies = [b1]
            for _ in range(exp_steps - 1):
                bodies.append(continuation(proto, bodies[-1], {}, kind='prefix_cache_probe'))
            if proto == 'anthropic':
                assert isinstance(b1['system'], list) and b1['system'][0]['cache_control'] == {'type': 'ephemeral'}
                prefix_text = b1['system'][0]['text']
                assert prefix_text != b1_other['system'][0]['text']
                assert all(b['system'] == b1['system'] for b in bodies)
                assert [b['messages'][-1]['content'] for b in bodies] == list(PREFIX_CACHE_TURNS[:exp_steps])
            elif proto == 'responses':
                prefix_text = b1['instructions']
                assert prefix_text != b1_other['instructions']
                assert all(b['instructions'] == b1['instructions'] for b in bodies)
                assert [b['input'][-1]['content'][0]['text'] for b in bodies] == list(PREFIX_CACHE_TURNS[:exp_steps])
            else:
                assert b1['messages'][0]['role'] == 'system'
                prefix_text = b1['messages'][0]['content']
                assert prefix_text != b1_other['messages'][0]['content']
                assert all(b['messages'][0] == b1['messages'][0] for b in bodies)
                assert [b['messages'][-1]['content'] for b in bodies] == list(PREFIX_CACHE_TURNS[:exp_steps])
            tok = est_tokens(prefix_text)
            assert min_tok <= tok <= max_tok, (proto, suffix, tok)
            assert len(prefix_text) > prev_len
            prev_len = len(prefix_text)

    def make_openai_transport(usages):
        idx = {'i': 0}
        def handler(req):
            u = usages[idx['i']]
            idx['i'] += 1
            return httpx.Response(200, json={
                'id': f'chatcmpl-{idx["i"]}', 'object': 'chat.completion', 'created': 1700000000, 'model': 'm',
                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': f'A{idx["i"]}'}, 'finish_reason': 'stop'}],
                'usage': u,
            })
        return httpx.MockTransport(handler)

    def make_responses_transport(usages):
        idx = {'i': 0}
        def handler(req):
            u = usages[idx['i']]
            idx['i'] += 1
            return httpx.Response(200, json={
                'id': f'resp-{idx["i"]}', 'object': 'response', 'status': 'completed', 'model': 'm',
                'output': [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': f'A{idx["i"]}'}]}],
                'usage': u,
            })
        return httpx.MockTransport(handler)

    def make_anthropic_transport(usages):
        idx = {'i': 0}
        def handler(req):
            u = usages[idx['i']]
            idx['i'] += 1
            return httpx.Response(200, json={
                'id': f'msg-{idx["i"]}', 'type': 'message', 'role': 'assistant', 'model': 'm',
                'content': [{'type': 'text', 'text': f'A{idx["i"]}'}], 'stop_reason': 'end_turn',
                'usage': u,
            })
        return httpx.MockTransport(handler)

    def run_pair(case_id, ta, tb, out):
        s = {
            'mode': 'consistency', 'model': 'm', 'protocol': case_id.split('__')[0], 'protocols': [case_id.split('__')[0]],
            'case_ids': [case_id], 'rules_version': 'test',
            'options': {'operation': 'direct', 'profile': 'zhipu', 'timeout': '30', 'provider-name': 'A'},
            'target_b': {'object_id': 'b', 'model': 'm', 'provider_name': 'B'},
        }
        return asyncio.run(execute_pair(
            s, {'id': 'a', 'name': 'A', 'url': 'http://a.fixture/v1'}, {'id': 'b', 'name': 'B', 'url': 'http://b.fixture/v1'},
            ('', ''), out, transports=(ta, tb),
        ))

    # 2. 3K short tier (5 steps: 1 cold + 4 warm): both hit 4/4 across different field names -> consistent.
    r_both = run_pair(
        'openai__prefix_cache_3k',
        make_openai_transport([
            {'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 0}},
            *[{'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 2816}} for _ in range(4)],
        ]),
        make_openai_transport([
            {'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_cache_hit_tokens': 0},
            *[{'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_cache_hit_tokens': 2752} for _ in range(4)],
        ]),
        tmp_path / 'both_hit_3k',
    )
    assert r_both['cases'][0]['comparison']['status'] == 'consistent'

    # 3. 3K 5-step routing jitter: A hits 4/4, B hits 2/4 (round-robin) -> C-level observation.
    r_jitter_3k = run_pair(
        'openai__prefix_cache_3k',
        make_openai_transport([
            {'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 0}},
            *[{'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 2816}} for _ in range(4)],
        ]),
        make_openai_transport([
            {'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 0}},
            {'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 2816}},
            {'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 0}},
            {'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 2816}},
            {'prompt_tokens': 3000, 'completion_tokens': 2, 'total_tokens': 3002, 'prompt_tokens_details': {'cached_tokens': 0}},
        ]),
        tmp_path / 'jitter_3k',
    )
    cmp_j = r_jitter_3k['cases'][0]['comparison']
    assert cmp_j['status'] == 'different' and cmp_j['severity'] == 'C'
    assert '命中 4/4' in cmp_j['differences'][0]['diagnosis'] and '命中 2/4' in cmp_j['differences'][0]['diagnosis']

    # 4. 60K long tier (3 steps): A hits 2/2, B reports 0 -> B-level & report compacts huge prefix safely.
    r_b_miss_60k = run_pair(
        'openai__prefix_cache_60k',
        make_openai_transport([
            {'prompt_tokens': 58000, 'completion_tokens': 2, 'total_tokens': 58002, 'prompt_tokens_details': {'cached_tokens': 0}},
            {'prompt_tokens': 58000, 'completion_tokens': 2, 'total_tokens': 58002, 'prompt_tokens_details': {'cached_tokens': 56000}},
            {'prompt_tokens': 58000, 'completion_tokens': 2, 'total_tokens': 58002, 'prompt_tokens_details': {'cached_tokens': 56000}},
        ]),
        make_openai_transport([
            {'prompt_tokens': 58000, 'completion_tokens': 2, 'total_tokens': 58002, 'prompt_tokens_details': {'cached_tokens': 0}},
            {'prompt_tokens': 58000, 'completion_tokens': 2, 'total_tokens': 58002, 'prompt_tokens_details': {'cached_tokens': 0}},
            {'prompt_tokens': 58000, 'completion_tokens': 2, 'total_tokens': 58002, 'prompt_tokens_details': {'cached_tokens': 0}},
        ]),
        tmp_path / 'b_miss_60k',
    )
    cmp_bm = r_b_miss_60k['cases'][0]['comparison']
    assert cmp_bm['status'] == 'different' and cmp_bm['severity'] == 'B'
    assert '缓存命中均为 0' in cmp_bm['differences'][0]['diagnosis']
    html_bm = render_consistency_report(tmp_path / 'b_miss_60k', {
        'id': 'cacheprobe001', 'status': 'succeeded', 'created': '2026-12-09T00:00:00Z',
        'object': {'name': 'A', 'url': 'http://a.fixture/v1'}, 'target_b': {'name': 'B', 'url': 'http://b.fixture/v1'},
        'spec': r_b_miss_60k['spec'],
    })
    assert '命中 2/2' in html_bm and '未命中 0/2' in html_bm and '已折叠中间' in html_bm
    assert len(html_bm) < 120000

    # 5. Responses 16K tier: A hits, B omits cache field -> B-level with non-conclusive backend caveat.
    r_resp_unrep = run_pair(
        'responses__prefix_cache_16k',
        make_responses_transport([
            {'input_tokens': 16000, 'output_tokens': 2, 'input_tokens_details': {'cached_tokens': 0}},
            {'input_tokens': 16000, 'output_tokens': 2, 'input_tokens_details': {'cached_tokens': 15200}},
            {'input_tokens': 16000, 'output_tokens': 2, 'input_tokens_details': {'cached_tokens': 15200}},
        ]),
        make_responses_transport([
            {'input_tokens': 16000, 'output_tokens': 2},
            {'input_tokens': 16000, 'output_tokens': 2},
            {'input_tokens': 16000, 'output_tokens': 2},
        ]),
        tmp_path / 'resp_unrep',
    )
    cmp_ru = r_resp_unrep['cases'][0]['comparison']
    assert cmp_ru['status'] == 'different' and cmp_ru['severity'] == 'B'
    assert '未上报任何缓存用量字段' in cmp_ru['differences'][0]['diagnosis']

    # 6. Anthropic 115K tier: A misses, B hits (with Step 1 cache_creation) -> C-level positive superset.
    r_anth_sup = run_pair(
        'anthropic__prefix_cache_115k',
        make_anthropic_transport([
            {'input_tokens': 112000, 'output_tokens': 2, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0},
            {'input_tokens': 112000, 'output_tokens': 2, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0},
            {'input_tokens': 112000, 'output_tokens': 2, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0},
        ]),
        make_anthropic_transport([
            {'input_tokens': 200, 'output_tokens': 2, 'cache_creation_input_tokens': 111800, 'cache_read_input_tokens': 0},
            {'input_tokens': 200, 'output_tokens': 2, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 111800},
            {'input_tokens': 200, 'output_tokens': 2, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 111800},
        ]),
        tmp_path / 'anth_sup_115k',
    )
    cmp_as = r_anth_sup['cases'][0]['comparison']
    assert cmp_as['status'] == 'different' and cmp_as['severity'] == 'C'
    assert '正向兼容' in cmp_as['differences'][0]['diagnosis']

    # 7. Neither reports cache fields -> consistent (no false alarm).
    r_none = run_pair(
        'openai__prefix_cache_16k',
        make_openai_transport([
            {'prompt_tokens': 16000, 'completion_tokens': 2, 'total_tokens': 16002},
            {'prompt_tokens': 16000, 'completion_tokens': 2, 'total_tokens': 16002},
            {'prompt_tokens': 16000, 'completion_tokens': 2, 'total_tokens': 16002},
        ]),
        make_openai_transport([
            {'prompt_tokens': 16000, 'completion_tokens': 2, 'total_tokens': 16002},
            {'prompt_tokens': 16000, 'completion_tokens': 2, 'total_tokens': 16002},
            {'prompt_tokens': 16000, 'completion_tokens': 2, 'total_tokens': 16002},
        ]),
        tmp_path / 'neither',
    )
    assert r_none['cases'][0]['comparison']['status'] == 'consistent'


def test_thinking_clear_true_detects_clearing_and_retention(tmp_path):
    """thinking_clear_true verifies clear_thinking=true acceptance, current-turn thinking, and historical reasoning_content stripping."""
    from tvv.consistency.report import render as render_consistency_report
    from tvv.consistency.runner import execute_pair
    from tvv.consistency.wire import CLEAR_THINKING_PROBE_RC, continuation, request_body

    item = next(c for c in catalog('zhipu', 'openai') if c['id'] == 'openai__thinking_clear_true')
    assert item['steps'] == 2 and item['group'] == 'special'
    b1 = request_body({'model': 'glm-5.3-flash'}, item)
    assert b1['thinking'] == {'type': 'enabled', 'clear_thinking': True}
    assert 'reasoning_content' not in b1['messages'][1]
    b2 = continuation('openai', b1, {}, kind='thinking_clear_true')
    assert b2['thinking'] == {'type': 'enabled', 'clear_thinking': True}
    assert b2['messages'][1]['reasoning_content'] == CLEAR_THINKING_PROBE_RC

    def make_transport(prompt_tokens_pair, *, thinking_enabled=True):
        idx = {'i': 0}
        def handler(req):
            pt = prompt_tokens_pair[idx['i']]
            idx['i'] += 1
            msg = {'role': 'assistant', 'content': 'MK9421'}
            if thinking_enabled:
                msg['reasoning_content'] = 'Recalling MK9421 from previous user turn.'
            return httpx.Response(200, json={
                'id': f'chatcmpl-ct-{idx["i"]}', 'object': 'chat.completion', 'created': 1700000000, 'model': 'glm-5.3-flash',
                'choices': [{'index': 0, 'message': msg, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': pt, 'completion_tokens': 8, 'total_tokens': pt + 8},
            })
        return httpx.MockTransport(handler)

    def run_pair(ta, tb, out):
        s = {
            'mode': 'consistency', 'model': 'glm-5.3-flash', 'protocol': 'openai', 'protocols': ['openai'],
            'case_ids': ['openai__thinking_clear_true'], 'rules_version': 'test',
            'options': {'operation': 'direct', 'profile': 'zhipu', 'timeout': '30', 'provider-name': '官方'},
            'target_b': {'object_id': 'b', 'model': 'glm-5.3-flash', 'provider_name': '候选'},
        }
        return asyncio.run(execute_pair(
            s, {'id': 'a', 'name': '官方', 'url': 'http://a.fixture/v1'}, {'id': 'b', 'name': '候选', 'url': 'http://b.fixture/v1'},
            ('', ''), out, transports=(ta, tb),
        ))

    # 1. Both clear historical reasoning_content -> consistent & both pass.
    r_ok = run_pair(make_transport((42, 42)), make_transport((44, 46)), tmp_path / 'both_clear')
    assert r_ok['cases'][0]['comparison']['status'] == 'consistent'
    assert r_ok['cases'][0]['platform_a']['verdict'] == 'pass'
    assert r_ok['cases'][0]['platform_b']['verdict'] == 'pass'

    # 2. A clears (42->42) while B retains historical reasoning_content (42->398) -> B-level difference.
    r_retain = run_pair(make_transport((42, 42)), make_transport((42, 398)), tmp_path / 'b_retains')
    cmp_ret = r_retain['cases'][0]['comparison']
    assert cmp_ret['status'] == 'different' and cmp_ret['severity'] == 'B'
    assert '平台 B 未清除' in cmp_ret['differences'][0]['diagnosis']
    html_ret = render_consistency_report(tmp_path / 'b_retains', {
        'id': 'ctprobe01', 'status': 'succeeded', 'created': '2026-12-10T00:00:00Z',
        'object': {'name': '官方', 'url': 'http://a.fixture/v1'}, 'target_b': {'name': '候选', 'url': 'http://b.fixture/v1'},
        'spec': r_retain['spec'],
    })
    assert '已清除' in html_ret and '疑似未清除' in html_ret

    # 3. A does not clear (42->398) while B clears (42->42) -> C-level positive superset.
    r_sup = run_pair(make_transport((42, 398)), make_transport((42, 42)), tmp_path / 'b_superset')
    cmp_sup = r_sup['cases'][0]['comparison']
    assert cmp_sup['status'] == 'different' and cmp_sup['severity'] == 'C'
    assert '正向兼容' in cmp_sup['differences'][0]['diagnosis']

    # 4. B confuses clear_thinking=true with thinking=disabled -> B-level on step1.visible_reasoning.
    r_no_rc = run_pair(make_transport((42, 42)), make_transport((42, 42), thinking_enabled=False), tmp_path / 'b_disabled')
    cmp_nr = r_no_rc['cases'][0]['comparison']
    assert cmp_nr['status'] == 'different' and cmp_nr['severity'] == 'B'
    assert any(d['id'] == 'step1.visible_reasoning' for d in cmp_nr['differences'])
