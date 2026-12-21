"""Controlled request pairs, replayable evidence and native SSE event boundaries."""

import asyncio
import json
from copy import deepcopy

import httpx
import pytest

from tvv.consistency import wire
from tvv.consistency.catalog import (
    PROFILES,
    PROTOCOLS,
    case_signature,
    catalog,
    legacy_catalog,
    matches_task_signature,
    normalize,
    plan,
    same_request_template,
)
from tvv.consistency.runner import execute
from tvv.consistency.stream_signals import EventClock
from web.evidence import rebuild
from web.tests.test_interface import response, sse

SPEC = {'model': 'fixture'}


def by_id(protocol='openai', profile='deepseek', *, legacy=False):
    rows = (legacy_catalog if legacy else catalog)(profile, protocol)
    return {row['id'].split('__')[1]: row for row in rows}


@pytest.mark.parametrize('profile', PROFILES)
def test_all_templates_resolve_nonce_and_signature(profile):
    for row in catalog(profile):
        first = wire.request_body(SPEC, row, nonce='0123abc')
        assert wire.request_body(SPEC, row, nonce=wire.request_nonce(row, first)) == first
        assert row['case_signature'] == case_signature(row)
        if row['kind'] == 'prefix_cache_probe':
            assert len(wire.context_anchors(first)) == 3
            assert row['steps'] == (6 if row['rules']['cache_tier'] == '3k' else 4)
    assert len({row['id'] for row in catalog(profile)}) == len(catalog(profile))


@pytest.mark.parametrize('protocol', PROTOCOLS)
def test_length_control_pairs_and_required_defaults(protocol):
    items = by_id(protocol)
    keys = ['param_max_tokens']
    if protocol == 'openai':
        keys.append('param_max_completion_tokens')
    for name in keys:
        item = items[name]
        first = wire.request_body(SPEC, item)
        last = wire.continuation(protocol, first, {}, kind=item['kind'])
        limit = item['output_limit']['field']
        assert first[limit] == 16 and last == {**first, limit: 128}
        if protocol != 'anthropic':
            default = wire.request_body(SPEC, items['param_max_default'])
            assert default == {k: v for k, v in first.items() if k != limit}
        else:
            assert 'param_max_default' not in items
    default = wire.request_body(SPEC, items['sampling_default'])
    required = {'model', 'input' if protocol == 'responses' else 'messages'}
    if protocol == 'anthropic':
        required.add('max_tokens')
    assert set(default) == required
    for field in ('temperature', 'top_p'):
        for n in (1, 2):
            body = wire.request_body(SPEC, items[f'sampling_{field}_{n}'])
            assert body == {**default, field: body[field]}


@pytest.mark.parametrize('protocol', ['openai', 'anthropic'])
def test_all_four_stop_pairs_change_only_the_stop_field(protocol):
    items = by_id(protocol)
    field = 'stop' if protocol == 'openai' else 'stop_sequences'
    for key in ('param_stop', 'param_stop_multi', 'param_stop_zh', 'param_stop_stream'):
        item = items[key]
        first = wire.request_body(SPEC, item)
        last = wire.continuation(protocol, first, {}, kind=item['kind'])
        assert field not in first and {**first, field: last[field]} == last
        assert first['stream'] == key.endswith('_stream')
        prompt = first['messages'][0]['content']
        assert min(last[field], key=prompt.index) == item['rules']['stop_marker']
        if key.endswith('_multi'):
            assert last[field][0] != item['rules']['stop_marker']


@pytest.mark.parametrize('protocol', ['openai', 'responses'])
def test_format_uses_conflicting_prompt_and_omits_strict(protocol):
    items = by_id(protocol)
    key = 'response_format' if protocol == 'openai' else 'text'
    basic = wire.request_body(SPEC, items['param_json_default'])
    assert key not in basic
    for name, flag in [('param_json_schema', True), ('param_json_schema_default', None), ('param_json_schema_nonstrict', False)]:
        body = wire.request_body(SPEC, items[name])
        assert {k: v for k, v in body.items() if k != key} == basic
        conf = body[key]['json_schema' if protocol == 'openai' else 'format']
        assert ('strict' in conf) == (flag is not None) and conf.get('strict') == flag
        assert 'extra note' in str(body) and conf['schema']['additionalProperties'] is False
    assert wire.request_body(SPEC, items['param_json_schema_stream'])['stream']
    assert 'items' in str(wire.request_body(SPEC, items['param_json_schema_nested']))


@pytest.mark.parametrize('protocol', PROTOCOLS)
def test_policy_changes_only_the_tool_choice(protocol):
    items = by_id(protocol)
    default = wire.request_body(SPEC, items['tool_choice_default'])
    assert 'tool_choice' not in default and len(default['tools']) == 2
    for mode in ('auto', 'required', 'none', 'named'):
        first = wire.request_body(SPEC, items['tool_choice_' + mode])
        assert first == {**default, 'tool_choice': first['tool_choice']}
        if mode == 'named':
            second = wire.continuation(protocol, first, {}, kind='tools')
            assert second == {**first, 'tool_choice': second['tool_choice']}
            assert 'read_slot' in str(first['tool_choice']) and 'inspect_slot' in str(second['tool_choice'])


@pytest.mark.parametrize('profile', PROFILES)
def test_thinking_and_parallel_controls_only_change_the_selected_setting(profile):
    fields = {'thinking', 'reasoning', 'reasoning_effort', 'reasoning_split', 'output_config'}
    for protocol in PROTOCOLS:
        items = by_id(protocol, profile)
        default = wire.request_body(SPEC, items['thinking_default'])
        assert fields.isdisjoint(default)
        for key, item in items.items():
            if item['kind'] not in ('thinking_disabled', 'thinking_enabled', 'responses_reasoning'):
                continue
            body = wire.request_body(SPEC, item)
            assert len(fields.intersection(body)) == 1
            expected = dict(default, stream=key == 'thinking_stream')
            if key.startswith('thinking_budget'):
                expected['max_tokens'] = 4096
                assert body['thinking']['budget_tokens'] == (1024 if key.endswith('_low') else 2048)
            assert {k: v for k, v in body.items() if k not in fields} == expected
        plain = wire.request_body(SPEC, items['parallel_default'])
        for key in ('tool_call_parallel', 'parallel_disabled'):
            body = wire.request_body(SPEC, items[key])
            if protocol == 'anthropic':
                assert body['tool_choice'].pop('disable_parallel_tool_use') is (key == 'parallel_disabled')
            else:
                assert body.pop('parallel_tool_calls') is (key == 'tool_call_parallel')
            assert body == plain


@pytest.mark.parametrize('protocol', PROTOCOLS)
def test_order_reversal_and_cache_replay_reject_modified_requests(protocol):
    items = by_id(protocol)
    for cid in ('vlm_multi_image_order', 'prefix_cache_3k', 'input_token_history_overhead'):
        item = items[cid]
        body = wire.request_body(SPEC, item, nonce='random-x')
        raw = json.dumps(response(protocol))
        evidence = []
        for step in range(item['steps']):
            if step:
                body = wire.continuation(protocol, body, {}, kind=item['kind'])
            evidence.append(
                {'wire_complete': True, 'complete': True, 'status': 200, 'stream': False, 'request': body, 'raw': raw}
            )
        assert rebuild(item, {'evidence': evidence})['reference_usable']
        if cid == 'vlm_multi_image_order':
            assert wire.image_colors(body) == list(reversed(wire.image_colors(evidence[0]['request'])))
            assert 'red|blue' not in str(body)
            assert len(set(wire.image_colors(body))) == 2
            assert 'https://' not in str(body) and 'http://' not in str(body)
        forged = deepcopy(evidence)
        forged[-1]['request']['temperature'] = 0.01
        with pytest.raises(ValueError):
            rebuild(item, {'evidence': forged})


def test_v7_signatures_unmodified_and_request_compatibility():
    old = by_id(legacy=True)
    new = by_id()
    assert len(old) == 36
    assert new['basic_chat']['case_signature'] == old['basic_chat']['case_signature']
    assert same_request_template(old['tool_call_stream_finish_chunk'], new['tool_call_stream_finish_chunk'])
    for key in ('param_stop', 'param_max_tokens', 'prefix_cache_3k', 'tool_choice_named'):
        assert not same_request_template(old[key], new[key])
    assert matches_task_signature(
        {'options': {'profile': 'deepseek'}},
        new['basic_chat'],
        'f023768187be5298ffb22ee9eed5f479d9f42c1c5cd5fb610a90c66a7b0143d0',
    )
    assert not matches_task_signature(
        {'options': {'profile': 'deepseek'}},
        new['prefix_cache_3k'],
        'a7e63f14829733bfbd655804cd88b1de02535bbb440b37bfc47ef13c3e819ca2',
    )


def test_reuse_identical_requests_but_preserve_all_checks(tmp_path):
    cfg = normalize(
        {
            'model': 'fixture',
            'case_ids': ['openai__basic_chat', 'openai__deepseek_cache_usage'],
            'options': {'profile': 'deepseek', 'operation': 'record'},
        }
    )
    assert plan(cfg)['requests_max'] == 1
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=response())

    rep = asyncio.run(execute(cfg, 'https://fixture.invalid/v1', '', tmp_path, transport=httpx.MockTransport(handler)))
    assert len(seen) == 1 and rep['cases'][1]['reused_from'] == 'openai__basic_chat'
    assert 'step1.usage.prompt_cache_hit_tokens' in rep['cases'][1]['facts']


@pytest.mark.parametrize('newline', [b'\r', b'\r\n', b'\n'])
def test_sse_clock_split_crlf_and_coalesced_frames(newline):
    clock = EventClock()
    for part in (b':ping', newline, newline, b'da', b'ta: ', b'{}', newline, newline[:1]):
        clock.feed(part, 12)
    clock.feed(newline[1:] + b'data: {}' + newline * 2 + b'data: [DONE]' + newline * 2, 37)
    assert clock.timing([False, True, False]) == {'event_ms': [12, 37, 37], 'content_ms': [37]}


def test_clock_records_content_events_not_http_reads():
    text_evt = {'choices': [{'index': 0, 'delta': {'content': '绿色'}}]}
    data = sse(
        [('', text_evt), ('', text_evt), ('', {'choices': [{'index': 0, 'finish_reason': 'stop'}]}), ('', '[DONE]')]
    ).encode()

    class Fragments(httpx.AsyncByteStream):
        async def __aiter__(self):
            split = data.index('绿'.encode()) + 1
            yield data[:split]
            yield data[split:]

    def handler(request):
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Fragments())

    ev = asyncio.run(wire.capture('https://fixture.invalid/v1', '', 'openai', {'stream': True}, 10, httpx.MockTransport(handler)))
    assert ev['complete'] and ev['observed']['text'] == '绿色绿色' and not ev['observed']['stream_issues']
    timing = ev['stream_timing']
    assert len(timing['event_ms']) == 4
    assert timing['content_ms'] == timing['event_ms'][:2]


@pytest.mark.parametrize(
    'protocol,end,late',
    [
        ('openai', ('', '[DONE]'), ('', {'choices': [{'delta': {'content': 'late'}}]})),
        (
            'anthropic',
            ('message_stop', {}),
            ('content_block_start', {'index': 0, 'content_block': {'type': 'text', 'text': 'late'}}),
        ),
        (
            'responses',
            ('response.completed', {'response': response('responses')}),
            ('response.output_text.delta', {'delta': 'late'}),
        ),
    ],
)
def test_stream_marks_data_after_finish(protocol, end, late):
    observed = wire.stream_result(protocol, sse([end, late]))
    assert '终止事件后仍有数据' in observed['stream_issues']


def test_responses_mismatched_tool_arguments_detected():
    chunks = [
        ('response.created', {'response': response('responses')}),
        (
            'response.output_item.added',
            {'output_index': 0, 'item': {'type': 'function_call', 'name': 'read_slot', 'call_id': 'call-north'}},
        ),
        ('response.function_call_arguments.delta', {'output_index': 0, 'delta': '{"slot":"south"}'}),
        ('response.function_call_arguments.done', {'output_index': 0, 'arguments': '{"slot":"north"}'}),
        ('response.completed', {'response': response('responses', calls=['north'])}),
    ]
    assert wire.stream_result('responses', sse(chunks))['stream_issues']
