"""Rebuild single-side observations from recorded wire responses, without I/O."""
import json
import math

from tvv.consistency import wire
from tvv.consistency.checks import evaluate


def _timing(ev, content_flags):
    """Keep only plausible relative event times. Old summaries have none."""
    timing = ev.get('stream_timing')
    if not ev['stream'] or not isinstance(timing, dict):
        return None
    result = {}
    for key in ('event_ms', 'content_ms'):
        values = timing.get(key)
        if (not isinstance(values, list) or
                any(type(v) not in (int, float) or v < 0 or (type(v) is float and not math.isfinite(v)) for v in values)
                or any(a > b for a, b in zip(values, values[1:]))):
            return None
        result[key] = values
    events = result['event_ms']
    if (len(events) != len(content_flags)
            or [t for t, has_text in zip(events, content_flags) if has_text] != result['content_ms']):
        return None
    return result


def rebuild(item, case):
    evidence = case.get('evidence')
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= item['steps']:
        raise ValueError('缺少原始响应或步骤不完整')
    protocol = item['protocol']
    steps = []
    for ev in evidence:
        if not isinstance(ev, dict) or ev.get('wire_complete') is not True or ev.get('complete') is not True:
            raise ValueError('原始响应不完整')
        status = ev.get('status')
        raw = ev.get('raw')
        if (type(status) is not int or not 200 <= status <= 599 or not isinstance(raw, str)
                or not isinstance(ev.get('request'), dict) or type(ev.get('stream')) is not bool):
            raise ValueError('原始证据格式无效')
        if status == 408 or 300 <= status < 400:
            raise ValueError('请求超时或未完成重定向')
        request = ev['request']
        if not steps:
            nonce = wire.request_nonce(item, request)
            expected = wire.request_body({'model': request.get('model')}, item, nonce=nonce)
        else:
            prev = steps[-1]
            if prev['status'] >= 400 or prev['observed'].get('error'):
                raise ValueError('异常响应后不应出现后续请求')
            try:
                expected = wire.continuation(protocol, prev['request'], prev['observed'], kind=item['kind'])
            except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
                raise ValueError('无法重建后续请求') from exc
        # Python dictionaries treat True and 1 as equal. JSON parameter types
        # are part of the wire contract, including in negative tests.
        if (not isinstance(request.get('model'), str) or not request['model']
                or json.dumps(request, sort_keys=True) != json.dumps(expected, sort_keys=True)):
            raise ValueError('请求内容与当前用例规则不一致')
        try:
            content_flags = []
            observed = wire.parse_response(protocol, raw, ev['stream'], status, content_flags=content_flags)
            if ev['stream'] and not wire.stream_can_compare(observed):
                raise ValueError('流式响应缺少终止事件')
        except (TypeError, KeyError, AttributeError, IndexError, ValueError) as exc:
            raise ValueError('无法解析原始响应') from exc
        step = {**ev, 'observed': observed}
        if 'stream_timing' in step:
            timing = _timing(step, content_flags)
            if timing is None:
                step.pop('stream_timing')
            else:
                step['stream_timing'] = timing
        steps.append(step)
    if len(steps) < item['steps'] and steps[-1]['status'] < 400 and not steps[-1]['observed'].get('error'):
        # The runner can legitimately stop when the prerequisite (e.g. a tool call)
        # was absent. A truncated successful sequence must not be treated as complete.
        try:
            wire.continuation(protocol, steps[-1]['request'], steps[-1]['observed'], kind=item['kind'])
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            pass
        else:
            raise ValueError('缺少后续请求证据')
    try:
        outcome = evaluate(protocol, item, steps)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, ArithmeticError) as exc:
        raise ValueError('无法重建比较字段') from exc
    if not outcome.get('reference_usable') or not outcome.get('facts'):
        raise ValueError('证据无法作为有效参考')
    return {**case, **outcome, 'evidence': steps}
