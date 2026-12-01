"""Three native wire formats; no SDK conversion and no executable tool calls."""
import asyncio
from copy import deepcopy
import json
import time

import httpx

PATHS = {'openai': '/chat/completions', 'anthropic': '/messages', 'responses': '/responses'}
MARKER = '青山|café|東京'
RESULTS = {'north': 'cobalt-4e61', 'south': 'maple-993b'}


def tool(protocol):
    schema = {'type': 'object', 'properties': {'slot': {'type': 'string', 'enum': ['north', 'south']}},
              'required': ['slot'], 'additionalProperties': False}
    if protocol == 'anthropic':
        return {'name': 'read_slot', 'description': 'Read a fixed slot.', 'input_schema': schema}
    if protocol == 'responses':
        return {'type': 'function', 'name': 'read_slot', 'description': 'Read a fixed slot.', 'parameters': schema}
    return {'type': 'function', 'function': {'name': 'read_slot', 'description': 'Read a fixed slot.', 'parameters': schema}}


def request_body(spec, item):
    if item['kind']=='report':
        from .suite import request
        return request(spec,item)
    protocol, kind = item['protocol'], item['kind']
    text = 'Reply with the single word OK.'
    stream = kind in {'stream', 'tools_stream', 'parallel_stream'}
    if kind == 'stream':
        text = f'Return this exact text without quotes, markdown or explanation: {MARKER}'
    if kind == 'json':
        text = 'Return exactly one JSON object with the single key ok and boolean value true. No markdown.'
    if 'tools' in kind or kind in {'parallel_tools', 'parallel_stream'}:
        text = ('Call read_slot twice, once for north and once for south. Do not guess the results.'
                if kind in {'parallel_tools', 'parallel_stream'} else 'Call read_slot for slot north. Do not guess the result.')
    messages = [{'role': 'user', 'content': text}]
    if kind == 'history':
        messages = [{'role': 'user', 'content': 'Remember first code AX739516.'},
                    {'role': 'assistant', 'content': 'Recorded.'},
                    {'role': 'user', 'content': 'Second code is BY624810. Return both codes in that order separated by | only.'}]
    limit = 'max_output_tokens' if protocol == 'responses' else 'max_tokens'
    body = {'model': spec['model']}
    body['input' if protocol == 'responses' else 'messages'] = messages
    if stream:
        body['stream'] = True
        if protocol == 'openai':
            body['stream_options'] = {'include_usage': True}
    if kind == 'json' and protocol != 'anthropic':
        body.update({'text': {'format': {'type': 'json_object'}}} if protocol == 'responses'
                    else {'response_format': {'type': 'json_object'}})
    if 'tools' in kind or kind in {'parallel_tools', 'parallel_stream'}:
        body['tools'] = [tool(protocol)]
        body['tool_choice'] = {'type': 'any'} if protocol == 'anthropic' else 'required'
    if kind == 'invalid_limit':
        body[limit] = 'invalid-integer'
    if kind == 'missing_input':
        body.pop('input' if protocol == 'responses' else 'messages')
    body.update(deepcopy(item.get('overrides', {})))
    body.update(deepcopy(item.get('protocol_overrides', {}).get(protocol, {})))
    return body


def continuation(protocol, body, observed):
    calls = observed['calls']
    if not calls or any(not isinstance(c.get('id'), str) or not c['id'] or c.get('name') != 'read_slot'
                        or not isinstance(c.get('arguments'), dict) or c['arguments'].get('slot') not in RESULTS for c in calls):
        raise ValueError('缺少有效工具 ID 或参数，无法构造工具结果回传')
    if len({c['id'] for c in calls}) != len(calls):
        raise ValueError('工具调用 ID 重复，无法回传结果')
    result = deepcopy(body)
    result.pop('stream_options', None)
    result['stream'] = False
    result['tool_choice'] = {'type': 'none'} if protocol == 'anthropic' else 'none'
    instruction = 'Return only the tool result values in north then south order, joined by |. No explanation.'
    if protocol == 'openai':
        result['messages'].append(deepcopy(observed['native']['choices'][0]['message']))
        result['messages'].extend({'role': 'tool', 'tool_call_id': c['id'], 'content': RESULTS[c['arguments']['slot']]} for c in calls)
        result['messages'].append({'role': 'user', 'content': instruction})
    elif protocol == 'anthropic':
        result['messages'].append({'role': 'assistant', 'content': deepcopy(observed['native']['content'])})
        content = [{'type': 'tool_result', 'tool_use_id': c['id'], 'content': RESULTS[c['arguments']['slot']]} for c in calls]
        result['messages'].append({'role': 'user', 'content': content + [{'type': 'text', 'text': instruction}]})
    else:
        result['input'].extend(deepcopy(observed['native']['output']))
        result['input'].extend({'type': 'function_call_output', 'call_id': c['id'], 'output': RESULTS[c['arguments']['slot']]} for c in calls)
        result['input'].append({'role': 'user', 'content': instruction})
    return result


def json_value(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('响应包含重复 JSON 键')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda value: (_ for _ in ()).throw(ValueError('非标准 JSON 数值')))


def argument(value):
    if isinstance(value, str):
        try:
            value = json_value(value)
        except (ValueError, TypeError):
            return None
    return value if isinstance(value, dict) else None


def events(raw):
    # SSE fields can span multiple data lines; TCP chunks are not event boundaries.
    result = []
    for block in raw.replace('\r\n', '\n').replace('\r', '\n').split('\n\n')[:-1]:
        lines, event = [], ''
        for line in block.split('\n'):
            if line.startswith('data:'):
                lines.append(line[5:].removeprefix(' '))
            elif line.startswith('event:'):
                event = line[6:].strip()
        if not lines:
            continue
        payload = '\n'.join(lines)
        if payload == '[DONE]':
            result.append(('done', {}))
        else:
            data = json_value(payload)
            if not isinstance(data, dict):
                raise ValueError('SSE 数据不是 JSON 对象')
            result.append((event or data.get('type', ''), data))
    return result


def normalize(protocol, native):
    if not isinstance(native, dict):
        raise ValueError('响应不是 JSON 对象')
    text, calls, reasoning, finish = '', [], '', None
    if protocol == 'openai':
        choice = (native.get('choices') or [{}])[0]
        message = choice.get('message') or {}
        text, reasoning = message.get('content') or '', message.get('reasoning_content') or ''
        finish = choice.get('finish_reason')
        for c in message.get('tool_calls') or []:
            f = c.get('function') or {}
            calls.append({'id': c.get('id'), 'name': f.get('name'), 'arguments': argument(f.get('arguments'))})
    elif protocol == 'anthropic':
        for c in native.get('content') or []:
            if c.get('type') == 'text': text += c.get('text', '')
            elif c.get('type') == 'thinking': reasoning += c.get('thinking', '')
            elif c.get('type') == 'tool_use': calls.append({'id': c.get('id'), 'name': c.get('name'), 'arguments': argument(c.get('input'))})
        finish = native.get('stop_reason')
    else:
        for c in native.get('output') or []:
            if c.get('type') == 'message':
                for content in c.get('content') or []:
                    if content.get('type') == 'output_text': text += content.get('text', '')
            elif c.get('type') == 'reasoning':
                reasoning += ''.join(s.get('text', '') for s in c.get('summary') or [])
            elif c.get('type') == 'function_call': calls.append({'id': c.get('call_id'), 'name': c.get('name'), 'arguments': argument(c.get('arguments'))})
        finish = native.get('status')
    if not isinstance(text, str) or not isinstance(reasoning, str):
        raise ValueError('正文或思考字段类型异常')
    return dict(native=native, text=text, calls=calls, reasoning_visible=bool(reasoning), finish=finish,
                usage=native.get('usage'), error=native.get('error'), content_chunks=0, usage_chunks=0, final_usage=False)


def stream_result(protocol, raw):
    rows = events(raw)
    terminal, text, reasoning, finish, error = False, '', '', None, None
    calls, usage, native = {}, None, {}
    content_chunks = usage_chunks = 0
    final_usage = False
    for event, d in rows:
        if d.get('error') or event == 'error': error = d.get('error') or d
        if protocol == 'openai':
            terminal |= event == 'done'
            for key in ('id', 'model', 'created', 'object'):
                if key in d: native[key] = d[key]
            choices = d.get('choices') or []
            for choice in choices:
                if choice.get('index', 0) != 0: continue
                delta = choice.get('delta') or {}
                chunk = delta.get('content') or ''
                text += chunk
                reasoning += delta.get('reasoning_content') or ''
                if chunk:
                    content_chunks += 1
                    usage_chunks += int(isinstance(d.get('usage'), dict) and bool(d['usage']))
                finish = choice.get('finish_reason') or finish
                for c in delta.get('tool_calls') or []:
                    index = c.get('index')
                    if type(index) is not int: raise ValueError('流式工具调用缺少有效索引')
                    entry = calls.setdefault(index, {'id': '', 'name': '', 'arguments': ''})
                    if c.get('id'):
                        if entry['id'] and entry['id'] != c['id']: raise ValueError('同一工具索引出现不同 ID')
                        entry['id'] = c['id']
                    f = c.get('function') or {}
                    entry['name'] += f.get('name') or ''
                    entry['arguments'] += f.get('arguments') or ''
            if isinstance(d.get('usage'), dict):
                usage = d['usage']
                if not choices or any(c.get('finish_reason') for c in choices): final_usage = True
        elif protocol == 'anthropic':
            terminal |= event == 'message_stop'
            if event == 'message_start':
                native = d.get('message') or {}
                usage = deepcopy(native.get('usage') or {})
            if event == 'content_block_start':
                b = d.get('content_block') or {}
                if b.get('type') == 'tool_use':
                    calls[d['index']] = {'id': b.get('id'), 'name': b.get('name'), 'arguments': '', 'initial': b.get('input')}
                elif b.get('type') == 'text': text += b.get('text', '')
                elif b.get('type') == 'thinking': reasoning += b.get('thinking', '')
            if event == 'content_block_delta':
                delta = d.get('delta') or {}
                text += delta.get('text', '')
                reasoning += delta.get('thinking', '')
                if delta.get('type') == 'input_json_delta':
                    if d.get('index') not in calls: raise ValueError('工具参数片段缺少起始事件')
                    calls[d['index']]['arguments'] += delta.get('partial_json', '')
            if event == 'message_delta':
                finish = (d.get('delta') or {}).get('stop_reason') or finish
                if isinstance(d.get('usage'), dict):
                    usage = {**(usage or {}), **d['usage']}; final_usage = True
        else:
            if event in {'response.created', 'response.completed', 'response.incomplete', 'response.failed'}:
                native = d.get('response') or {}
            if event in {'response.completed', 'response.incomplete', 'response.failed'}:
                terminal = True
                finish, usage, error = native.get('status'), native.get('usage'), native.get('error') or error
                final_usage = isinstance(usage, dict)
            if event == 'response.output_text.delta': text += d.get('delta', '')
            if event == 'response.reasoning_summary_text.delta': reasoning += d.get('delta', '')
            if event == 'response.output_item.added' and (d.get('item') or {}).get('type') == 'function_call':
                item = d['item']; calls[d['output_index']] = {'id': item.get('call_id'), 'name': item.get('name'), 'arguments': item.get('arguments') or ''}
            if event == 'response.function_call_arguments.delta':
                if d.get('output_index') not in calls: raise ValueError('工具参数片段缺少起始事件')
                calls[d['output_index']]['arguments'] += d.get('delta', '')
    for c in calls.values():
        c['arguments'] = argument(c['arguments'] or c.get('initial'))
        c.pop('initial', None)
    return dict(native=native, text=text, calls=list(calls.values()), reasoning_visible=bool(reasoning),
                finish=finish, usage=usage, error=error, terminal=terminal,
                content_chunks=content_chunks, usage_chunks=usage_chunks, final_usage=final_usage)


async def capture(url, key, protocol, body, timeout, transport=None):
    started = time.monotonic()
    headers = {'Content-Type': 'application/json', 'Accept': 'text/event-stream' if body.get('stream') is True else 'application/json'}
    if protocol == 'anthropic': headers['anthropic-version'] = '2023-06-01'
    if key: headers['x-api-key' if protocol == 'anthropic' else 'Authorization'] = key if protocol == 'anthropic' else 'Bearer ' + key
    result = dict(request=body, url=url.rstrip('/') + PATHS[protocol], status=None, complete=False,
                  wire_complete=False, stream=False, raw='', observed=None, error='')
    raw = bytearray()
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False, transport=transport) as client:
                async with client.stream('POST', result['url'], headers=headers, json=body) as response:
                    result['status'] = response.status_code
                    result['stream'] = response.headers.get('content-type', '').split(';')[0].strip().lower() == 'text/event-stream'
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > 4 * 1024 * 1024:
                            raise ValueError('响应超过 4 MiB，本次记录不完整')
                        raw.extend(chunk)
                    result['wire_complete'] = True
        result['raw'] = raw.decode('utf-8')
        observed = stream_result(protocol, result['raw']) if result['stream'] else normalize(protocol, json_value(result['raw']))
        result['observed'] = observed
        result['complete'] = not result['stream'] or observed['terminal']
        if not result['complete']: result['error'] = '流式响应缺少终止事件'
    except (TimeoutError, httpx.TimeoutException):
        result['error'] = '请求超过总超时，记录不完整'
    except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        result['error'] = str(exc) or type(exc).__name__
    if not result['raw']: result['raw'] = bytes(raw).decode('utf-8', errors='replace')
    result['elapsed_ms'] = round((time.monotonic() - started) * 1000)
    return result
