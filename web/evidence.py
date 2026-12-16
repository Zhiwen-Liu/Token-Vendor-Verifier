"""Rebuild single-side observations from recorded wire responses, without I/O."""
import re

from tvv.consistency import wire
from tvv.consistency.checks import evaluate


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
            nonce = None
            if item['kind'] == 'prefix_cache_probe':
                found = re.search(r'Session Nonce: ([\w-]+), Target Tier:', str(request))
                if not found:
                    raise ValueError('缺少前缀缓存请求标记')
                nonce = found[1]
            expected = wire.request_body({'model': request.get('model')}, item, nonce=nonce)
        else:
            prev = steps[-1]
            if prev['status'] >= 400 or prev['observed'].get('error'):
                raise ValueError('异常响应后不应出现后续请求')
            try:
                expected = wire.continuation(protocol, prev['request'], prev['observed'], kind=item['kind'])
            except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
                raise ValueError('无法重建后续请求') from exc
        if not isinstance(request.get('model'), str) or not request['model'] or request != expected:
            raise ValueError('请求内容与当前用例规则不一致')
        try:
            observed = wire.parse_response(protocol, raw, ev['stream'], status)
            if ev['stream'] and not observed.get('terminal'):
                raise ValueError('流式响应缺少终止事件')
        except (TypeError, KeyError, AttributeError, IndexError, ValueError) as exc:
            raise ValueError('无法解析原始响应') from exc
        steps.append({**ev, 'observed': observed})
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
