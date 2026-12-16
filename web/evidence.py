"""Rebuild single-side observations from recorded wire responses, without I/O."""
from tvv.consistency import wire
from tvv.consistency.checks import evaluate


def rebuild(item, case):
    evidence = case.get('evidence')
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= item['steps']:
        raise ValueError('缺少原始响应或步骤不完整')
    protocol = item['protocol']
    steps = []
    for ev in evidence:
        if not isinstance(ev, dict) or not ev.get('wire_complete') or not ev.get('complete'):
            raise ValueError('原始响应不完整')
        status = ev.get('status')
        raw = ev.get('raw')
        if (type(status) is not int or not 200 <= status <= 599 or not isinstance(raw, str)
                or not isinstance(ev.get('request'), dict) or type(ev.get('stream')) is not bool):
            raise ValueError('原始证据格式无效')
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
        except (ValueError, TypeError, KeyError, AttributeError):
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
