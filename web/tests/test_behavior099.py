"""v8 behavioral acceptance checks against synthetic live and replayed wire evidence."""
import asyncio
import json
from copy import deepcopy

import httpx
import pytest

from tvv.consistency import wire
from tvv.consistency.catalog import catalog
from tvv.consistency.checks import compare, evaluate
from tvv.consistency.runner import execute, execute_pair
from web.evidence import rebuild
from web.tests.test_interface import response, spec, sse, transport
from web.tests.test_interface_pair import A, B, pair_spec

CASES = {x['id']: x for x in catalog('deepseek')}
KIMI = {x['id']: x for x in catalog('kimi')}


def side(case, *responses, nonce='sample'):
    cid = case if '__' in case else 'openai__' + case
    item = CASES.get(cid) or KIMI[cid]
    protocol = item['protocol']
    request = wire.request_body({'model': 'fixture'}, item, nonce=nonce)
    evidence = []
    for i, record in enumerate(responses):
        status, payload = record if isinstance(record, tuple) else (200, record)
        stream = isinstance(payload, str)
        raw = payload if stream else json.dumps(payload)
        observed = wire.parse_response(protocol, raw, stream, status)
        evidence.append(dict(request=request, raw=raw, status=status, observed=observed,
                             stream=stream, complete=True, wire_complete=True))
        if i + 1 < len(responses):
            request = wire.continuation(protocol, request, observed, item['kind'])
    row = dict(evaluate(protocol, item, evidence), case_signature=item['case_signature'])
    if row['reference_usable']:
        replayed = rebuild(item, dict(evidence=evidence))
        for field in ('facts', 'checks', 'observations', 'capture_status'):
            assert replayed[field] == row[field]
    return row


def cache(protocol, values):
    def reply(n):
        data = response(protocol)
        usage = data['usage']
        if protocol == 'openai':
            usage.update(prompt_tokens=3000, total_tokens=3002)
            if n is not None:
                usage['prompt_tokens_details'] = {'cached_tokens': n}
        elif protocol == 'anthropic':
            usage.update(input_tokens=3000 - (n or 0))
            if n is not None:
                usage['cache_read_input_tokens'] = n
        else:
            usage.update(input_tokens=3000)
            if n is not None:
                usage['input_tokens_details'] = {'cached_tokens': n}
        return data
    return side(protocol+'__prefix_cache_3k', reply(0), *map(reply, values))


@pytest.mark.parametrize('protocol', ['openai', 'anthropic', 'responses'])
def test_missing_is_not_zero_and_peak_does_not_hide_loss(protocol):
    zero = cache(protocol, [0]*5)
    missing = cache(protocol, [None]*5)
    assert compare(missing, zero)['status'] == 'inconclusive'
    assert compare(zero, zero)['status'] == 'inconclusive'
    assert missing['facts']['prefix_cache_probe']['observed']['warm_reported'] == 0
    full = cache(protocol, [2816]*5)
    drop = cache(protocol, [2816,128,128,128,128])
    result = compare(drop, full)
    assert result['severity'] == 'A'
    assert len(result['differences']) == 1
    assert drop['facts']['prefix_cache_probe']['observed']['weighted_hit_ratio'] == pytest.approx(3328/15000)


@pytest.mark.parametrize('n,level', [(2800,None),(2400,None),(2399,'B'),(2100,'B'),(2099,'A'),(0,'A')])
def test_warm_cache_boundaries(n, level):
    ref = cache('openai', [2700]*5)
    result = compare(cache('openai', [n]*5), ref)
    assert result['severity'] == level
    assert result['status'] == ('different' if level else 'consistent')
    if n > 2700:
        assert any(o['id'] == 'prefix_cache_probe' for o in result['observations'])


def test_cache_counter_integrity():
    def sample(hit, miss):
        data = response()
        data['usage'].update(prompt_cache_hit_tokens=hit, prompt_cache_miss_tokens=miss)
        return side('deepseek_cache_usage', data)
    for bad in (sample(5000, 0), sample(1, 10), sample(2, -1)):
        assert compare(bad, sample(0,10))['severity'] == 'A'


@pytest.mark.parametrize('delta,level', [(980,None),(1020,None),(979,'B'),(950,'B'),(1050,'B'),(949,'A'),(1051,'A')])
def test_signed_input_slope(delta, level):
    def sample(n):
        data = response()
        data['usage'].update(prompt_tokens=10+n, total_tokens=12+n)
        return side('input_token_baseline_slope', response(), data)
    result = compare(sample(delta), sample(1000))
    assert result['severity'] == level
    if level:
        assert f'{delta-1000:+d}' in result['differences'][0]['diagnosis']


def test_max_completion_and_ordinary_early_end():
    def sample(n, finish):
        data = response(finish=finish)
        data['usage'].update(completion_tokens=n, total_tokens=n+10)
        return data
    ref = side('param_max_completion_tokens', sample(16,'length'), sample(128,'length'))
    overflow = side('param_max_completion_tokens', sample(17,'length'), sample(129,'length'))
    no_boundary = side('param_max_completion_tokens', sample(2,'stop'), sample(2,'stop'))
    assert compare(overflow, ref)['severity'] == 'A'
    assert compare(overflow, no_boundary)['severity'] == 'A'
    assert compare(no_boundary, ref)['status'] == 'inconclusive'


def test_body_values_are_not_protocol_contracts():
    def person(age):
        return side('param_json_schema', response(text=json.dumps(dict(name='Tom', age=age, status='active'))))
    assert compare(person(31), person(30))['status'] == 'consistent'
    assert compare(person(True), person(30))['severity'] == 'A'
    def thinking(answer, n):
        data = response(text=answer)
        data['choices'][0]['message']['reasoning_content'] = 'fixture'
        data['usage'].update(completion_tokens=n+2, total_tokens=n+12, completion_tokens_details={'reasoning_tokens':n})
        return side('thinking_default', data)
    result = compare(thinking('79',5), thinking('80',8))
    assert result['status'] == 'consistent' and result['is_default']
    assert [o['id'] for o in result['observations']] == ['step1.reasoning_count']
    result = compare(side('thinking_default', response()), thinking('80',8))
    assert result['is_default'] and result['severity'] == 'A'


def test_invalid_parameter_normalization_and_failed_precondition():
    def error(status=400, code='invalid_type', param='max_tokens', msg='value must be an integer'):
        return side('error_invalid_param', (status, {'error':dict(param=param,code=code,message=msg)}))
    ref = error()
    assert compare(error(msg='invalid type'),ref)['status'] == 'consistent'
    assert compare(error(422),ref)['severity'] == 'B'
    assert compare(error(param='temperature'),ref)['severity'] == 'A'
    assert compare(error(code='out_of_range',msg='out of range'),ref)['severity'] == 'A'
    missing = error(code='model_not_found', param='model',msg='Unknown model')
    assert not missing['reference_usable'] and missing['capture_status'] == 'failed'
    assert compare(missing, ref)['status'] == 'inconclusive'
    assert compare(side('error_invalid_param', response()),ref)['severity'] == 'A'
    assert compare(error(429),ref)['status'] == 'inconclusive'


def test_stop_requires_control_except_when_the_stop_marker_itself_escapes():
    def stopped(control, answer):
        return side('param_stop', response(text=control), response(text=answer))
    ref = stopped('ALPHA_123<CUT>BRAVO_456', 'ALPHA_123')
    assert compare(stopped('unrelated', 'ALPHA_123'), ref)['status'] == 'inconclusive'
    assert compare(stopped('unrelated', 'ALPHA_123<CUT>'), ref)['severity'] == 'A'


def test_error_field_paths_are_normalized_to_the_target():
    def error(field):
        return side('error_invalid_role', (400, {'error':dict(param=field, code='invalid_value')}))
    for path in ('messages[0].role', 'messages.0.role', 'role'):
        assert compare(error(path), error('role'))['status'] == 'consistent'
    assert compare(error('messages[0].content'), error('role'))['severity'] == 'A'


def test_same_images_online_and_in_vendor_retests_and_independent_cold_prefixes(tmp_path):
    images = 'openai__vlm_multi_image_order'
    ids = [images, 'openai__prefix_cache_3k', 'openai__input_token_context_fidelity']
    pair = asyncio.run(execute_pair(pair_spec(ids), A, B, ('',''), tmp_path / 'ab', (transport(), transport())))
    ref = {'cases': [dict(row['platform_a'], id=row['id']) for row in pair['cases']]}
    rerun = asyncio.run(execute(spec(ids, operation='compare', reference='fixture'),
                               B['url'], '', tmp_path / 'repeat', ref, transport()))
    assert rerun['counts'] == {'consistent': 3}
    for row in pair['cases']:
        candidate = json.loads((tmp_path / 'repeat' / (row['id'] + '.json')).read_text())
        starts = [side['evidence'][0]['request'] for side in (row['platform_a'], row['platform_b'], candidate)]
        if row['id'] == images:
            assert len({tuple(wire.image_colors(body)) for body in starts}) == 1
        elif row['id'].endswith('prefix_cache_3k'):
            assert len({wire.request_nonce(CASES[row['id']], body) for body in starts}) == 3
        else:
            assert len({tuple(wire.context_anchors(body)) for body in starts}) == 1
    a, b = [side(images, response(), response(), nonce=seed) for seed in ('pair-0', 'pair-3')]
    result = compare(b, a)
    assert result['status'] == 'inconclusive' and '图片' in result['reason']


def test_stream_without_terminator_distinguishes_clean_finish_from_transport_gap():
    key = 'openai__stream_basic'
    item = CASES[key]
    def stream(text, finish, done):
        frames = [('', dict(id='m', model='m', choices=[dict(index=0, delta=dict(content=text))]))]
        if finish:
            frames.append(('', dict(id='m', model='m', choices=[dict(index=0, delta={}, finish_reason='stop')])))
        if done:
            frames.append(('', '[DONE]'))
        raw = sse(frames)
        mock = httpx.MockTransport(lambda req: httpx.Response(200, content=raw, headers={'content-type':'text/event-stream'}))
        ev = asyncio.run(wire.capture('http://fixture', '', 'openai', wire.request_body({'model':'mock'},item), 2, mock))
        row = dict(evaluate('openai', item, [ev]), case_signature=item['case_signature'], evidence=[ev])
        if row['reference_usable']:
            assert rebuild(item, row)['facts'] == row['facts']
        return row
    ref = stream('A', True, True)
    assert compare(stream('B', True, True), ref)['status'] == 'consistent'
    assert compare(stream('', True, True), ref)['severity'] == 'A'
    assert compare(stream('A', True, False), ref)['severity'] == 'A'
    assert compare(stream('A', False, False), ref)['status'] == 'inconclusive'


def test_every_tool_call_must_conform_and_auto_content_is_optional():
    def orders(second):
        data = response(calls=['north','south'])
        for i, call in enumerate(data['choices'][0]['message']['tool_calls']):
            valid = {'customer': {'name':'Alice','tier':'vip'}, 'items':[]}
            call['function'].update(name='create_order', arguments=json.dumps(second if i else valid))
        return side('kimi_tool_schema_nested', data)
    result = compare(orders({}), orders({'customer': {'name':'A','tier':'vip'}, 'items':[]}))
    assert result['severity']=='A' and any('calls[1]' in e for e in
        next(d for d in result['differences'] if d['id']=='step1.tool_schema')['candidate']['observed']['errors'])
    ref = side('tool_choice_auto', response(calls=['north']))
    for other in (response(calls=['south']), response()):
        comp = compare(side('tool_choice_auto', other),ref)
        assert comp['status']=='consistent' and any(o['id']=='step1.tools' for o in comp['observations'])


def test_stream_order_and_suspected_buffering_are_independent():
    frames = [('',dict(id='m',model='m',choices=[{'index':0,'delta':{'content':str(i)}}])) for i in range(6)]
    frames.append(('',dict(id='m', model='m',choices=[{'index':0,'delta':{},'finish_reason':'stop'}])))
    done = [('', '[DONE]')]
    ok = side('stream_basic', sse(frames+done))
    late = side('stream_basic', sse(done+frames))
    assert compare(late,ok)['severity']=='A'
    raw = sse(frames+done)
    item = CASES['openai__stream_basic']
    ev = dict(request=wire.request_body({'model':'m'},item), raw=raw, status=200, complete=True,
              wire_complete=True, stream=True, elapsed_ms=2020,
              stream_timing=dict(event_ms=list(range(2000,2008)), content_ms=list(range(2000,2006))))
    burst = rebuild(item, dict(evidence=[ev],case_signature=ok['case_signature']))
    comparison = compare(burst,ok)
    assert comparison['status']=='consistent' and comparison['observations'][0]['id']=='step1.stream_timing'


def test_web_search_checks_actual_status_and_capture_is_not_a_verdict():
    def search(status):
        data = response('responses', 'https://example.com')
        data['output'].append({'type':'web_search_call', 'id':'s', 'status':status})
        return side('responses__web_search', data)
    assert compare(search('failed'),search('completed'))['severity'] == 'A'
    record = side('anthropic__basic_chat', response('anthropic',finish='max_tokens',
        extra={'content':[{'type':'thinking','thinking':'fixture'}], 'usage':dict(input_tokens=12,output_tokens=2048)}))
    assert record['capture_status']=='complete' and record['reference_usable']
    assert compare(record,deepcopy(record))['status']=='consistent'
