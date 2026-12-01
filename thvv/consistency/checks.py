"""Small fixed assertions; functional outcomes and reference comparison stay separate."""
import json

from .wire import MARKER, RESULTS, json_value

MISSING = object()

def at(value, path):
    for key in path:
        try: value = value[key]
        except (KeyError, IndexError, TypeError): return MISSING
    return value


def typename(value):
    if value is MISSING: return 'missing'
    return {str: 'string', bool: 'boolean', int: 'integer', float: 'number', dict: 'object', list: 'array', type(None): 'null'}.get(type(value), 'invalid')


def evaluate(protocol, item, evidence):
    if item['kind']=='report':
        from .suite import evaluate as evaluate_suite
        return evaluate_suite(item,evidence)
    checks, facts = [], {}
    def check(id, name, expected, actual, passed, *, fact=None):
        if actual is MISSING:
            actual = '（字段缺失）'
            fact = {'type': 'missing'}
        checks.append(dict(id=id, name=name, expected=expected, actual=actual, status='pass' if passed else 'fail'))
        facts[id] = {'observed': actual if fact is None else fact, 'valid': bool(passed)}

    if not evidence:
        return dict(checks=[], facts={}, verdict='unknown', reference_usable=False, reason='尚未执行')
    for index, ev in enumerate(evidence):
        prefix = f'step{index + 1}.'
        status = ev['status']
        check(prefix+'http', 'HTTP 状态', '记录实际状态，对照两侧响应', status, status is not None)
        if not ev['complete']:
            check(prefix+'complete', '响应完整且可解析', True, ev.get('error') or False, False)
            return dict(checks=checks, facts=facts, verdict='fail' if ev['wire_complete'] and not ev['stream'] else 'unknown',
                        reference_usable=False, reason=ev['error'] or '记录不完整')
        observed = ev['observed']
        accepted = bool(status is not None and 200 <= status < 300 and not observed.get('error'))
        negative = item['kind'] in {'invalid_limit', 'missing_input'}
        check(prefix+'handling', '请求处理', '拒绝异常参数' if negative else '接受请求',
              'accepted' if accepted else 'rejected', (not accepted and status is not None and 400 <= status < 500) if negative else accepted)
        if status in (401, 403, 429) or status is None or status >= 500:
            return dict(checks=checks, facts=facts, verdict='unknown', reference_usable=False, reason='鉴权、限流或服务异常，不能作为有效参考')
        if not accepted:
            error = observed.get('error')
            shape = {str(k): typename(v) for k, v in error.items()} if isinstance(error, dict) else typename(error)
            check(prefix+'error', '错误结构', '可读取错误信息', shape, bool(error), fact=shape)
            if isinstance(error, dict):
                for field in ('type', 'code', 'param'):
                    if field in error:
                        check(prefix+'error.'+field, '错误字段 '+field, '记录实际类型与取值', error[field], True,
                              fact={'type': typename(error[field]), 'value': error[field]})
            # A completed rejection is evidence of rejection, never feature support.
            continue
        native = observed['native']
        check(prefix+'format', '返回模式', 'stream' if ev['request'].get('stream') is True else 'json',
              'stream' if ev['stream'] else 'json', ev['stream'] == (ev['request'].get('stream') is True))
        paths = [('id',), ('model',)]
        if not ev['stream']:
            paths += [('choices',)] if protocol == 'openai' else [('content',)] if protocol == 'anthropic' else [('output',)]
        for path in paths:
            expected = 'array' if path[0] in {'choices', 'content', 'output'} else 'string'
            value = at(native, path)
            check(prefix+'.'.join(path), '字段 '+'.'.join(path), expected, typename(value), typename(value) == expected)
        if not ev['stream']:
            role_path = ['choices', 0, 'message', 'role'] if protocol == 'openai' else ['role'] if protocol == 'anthropic' else None
            if role_path:
                role = at(native, role_path)
                check(prefix+'role', '响应角色', 'assistant', role, role == 'assistant')
            if protocol == 'openai':
                index_value = at(native, ['choices', 0, 'index'])
                check(prefix+'index', '首个结果索引', 0, index_value, type(index_value) is int and index_value == 0)
                content = at(native, ['choices', 0, 'message', 'content'])
                allowed = ('string', 'missing', 'null') if observed['calls'] else ('string',)
                check(prefix+'content_type', '正文类型', '/'.join(allowed), typename(content), typename(content) in allowed)
        wants_tools = index == 0 and item['kind'] in {'tools', 'tools_stream', 'tools_roundtrip', 'parallel_tools', 'parallel_stream'}
        allowed_finish = (['tool_calls'] if wants_tools else ['stop']) if protocol == 'openai' else (
            ['tool_use'] if wants_tools else ['end_turn', 'stop_sequence']) if protocol == 'anthropic' else ['completed']
        check(prefix+'finish', '结束状态', allowed_finish, observed['finish'], observed['finish'] in allowed_finish)
        usage_keys = ('prompt_tokens', 'completion_tokens', 'total_tokens') if protocol == 'openai' else ('input_tokens', 'output_tokens')
        for key in usage_keys:
            value = at(observed['usage'], [key])
            check(prefix+'usage.'+key, '用量 '+key, '非负整数', '（字段缺失）' if value is MISSING else value,
                  type(value) is int and value >= 0,
                  fact={'type': typename(value), 'non_negative': type(value) in (int, float) and value >= 0})
        kind = item['kind']
        if index > 0:
            expected = '|'.join(RESULTS[s] for s in (['north', 'south'] if kind == 'parallel_tools' else ['north']))
            check(prefix+'result', '工具结果回传', expected, observed['text'].strip(), observed['text'].strip() == expected)
        elif kind in {'tools', 'tools_stream', 'tools_roundtrip', 'parallel_tools', 'parallel_stream'}:
            calls = observed['calls']
            wanted = ['north', 'south'] if kind in {'parallel_tools', 'parallel_stream'} else ['north']
            normalized = sorted([{'name': c.get('name'), 'arguments': c.get('arguments')} for c in calls], key=lambda c: json.dumps(c, sort_keys=True))
            expected = [{'name': 'read_slot', 'arguments': {'slot': s}} for s in wanted]
            check(prefix+'tools', '工具名称与参数', expected, normalized, normalized == expected)
            ids = [c.get('id') for c in calls]
            valid = bool(ids) and all(isinstance(v, str) and v for v in ids) and len(set(ids)) == len(ids)
            check(prefix+'tool_ids', '本侧工具 ID 完整且不重复', True, valid, valid)
        elif kind == 'json':
            raw = observed['text'].strip()
            try: value = json_value(raw); parsed = True
            except (ValueError, TypeError): value = None; parsed = False
            valid = isinstance(value, dict) and set(value) == {'ok'} and value['ok'] is True
            check(prefix+'json', '固定 JSON 键与类型', {'ok': True}, value if parsed else raw, valid,
                  fact={'parsed': parsed, 'value': value} if parsed else {'parsed': False, 'text': raw})
        else:
            expected = MARKER if kind == 'stream' else 'AX739516|BY624810' if kind == 'history' else 'OK'
            text = observed['text'].strip()
            check(prefix+'text', '正文标记' if expected else '非空正文', expected or '非空字符串', text if expected else bool(text), text == expected if expected else bool(text))
        for path in item.get('rules', {}).get('fields', []):
            value = at(native, path)
            check(prefix+'.'.join(path), '专属字段 '+'.'.join(path), '非负整数', typename(value), type(value) is int and value >= 0,
                  fact={'type': typename(value), 'non_negative': type(value) in (int, float) and value >= 0})
        if item.get('rules', {}).get('reasoning') == 'absent':
            check(prefix+'visible_reasoning', '关闭后的可见思考内容', False, observed['reasoning_visible'], not observed['reasoning_visible'])
        usage_mode = item.get('rules', {}).get('usage_mode')
        if usage_mode:
            count, with_usage = observed['content_chunks'], observed['usage_chunks']
            mode = 'chunks' if count and with_usage == count else 'final' if count and not with_usage and observed['final_usage'] else 'other'
            check(prefix+'usage_position', '流式用量出现位置', usage_mode, mode, mode == usage_mode)
    expected_steps = item['steps']
    if expected_steps > 1:
        # Reaching a response that cannot continue is itself observed behavior.
        # Cancellation never reaches evaluate(); partial responses return above.
        check('steps', '多步骤已完成', expected_steps, len(evidence), len(evidence) == expected_steps)
    passed = all(c['status'] == 'pass' for c in checks)
    failures = [c['name'] for c in checks if c['status'] != 'pass']
    return dict(checks=checks, facts=facts, verdict='pass' if passed else 'fail', evidence_complete=True,
                reference_usable=True, reason='已通过本用例声明的检查项' if passed else '未满足：' + '、'.join(failures))


def compare(result, reference):
    def conclusion(status, reason, differences=None):
        return dict(status=status, reason=reason, differences=differences or [], basis='platform_a')
    if not reference or reference.get('signature') != result['signature']:
        return conclusion('inconclusive', '缺少相同请求条件及规则版本的 A 平台基准')
    if not reference.get('evidence_complete', reference.get('reference_usable')) or not result.get('evidence_complete', result.get('reference_usable')):
        return conclusion('inconclusive', '至少一侧响应未完整采集，或发生鉴权、限流、服务异常，无法完成本次对比')
    differences = []
    labels = {c['id']: c['name'] for c in reference['checks'] + result['checks']}
    for key in sorted(reference['facts']):
        left, right = reference['facts'].get(key), result['facts'].get(key)
        if right is None and _is_optional_error_fact(key, reference['facts']):
            continue
        same = right is not None and _facts_match(key, left, right)
        if not same:
            differences.append(dict(id=key, name=labels.get(key, key), reference=left, candidate=right))
    reason = ('B 与 A 在 ' + str(len(differences)) + ' 项已比较行为上不一致') if differences else 'B 与 A 的已比较行为一致；预设用例检查仅作辅助说明'
    if not differences and reference['facts'].get('step1.handling', {}).get('observed') == 'rejected':
        reason = 'B 与 A 均拒绝本次请求，已比较的拒绝行为一致'
    return conclusion('different' if differences else 'consistent', reason, differences)


def _is_optional_error_fact(key, facts):
    """Error sub-fields (type/code/param) vary across vendors; skip when B lacks them."""
    parts = key.rsplit('.', 1)
    if len(parts) == 2 and parts[1] in ('type', 'code', 'param'):
        handling_key = parts[0].rsplit('.', 1)[0] + '.handling'
        handling = facts.get(handling_key, {}).get('observed')
        if handling == 'rejected':
            return True
    return False


def _facts_match(key, left, right):
    """Compare two fact observations with relaxed rules for error shapes."""
    left_obs, right_obs = left['observed'], right['observed']
    if '.error' in key and not key.endswith(('.type', '.code', '.param')):
        if isinstance(left_obs, dict) and isinstance(right_obs, dict):
            return True
    if key.endswith(('.error.type', '.error.code', '.error.param')):
        if isinstance(left_obs, dict) and isinstance(right_obs, dict):
            return left_obs.get('type') == right_obs.get('type')
        if isinstance(left_obs, str) and isinstance(right_obs, str):
            return True
    if '.report' in key and key.endswith(('.text', '.text_mode')):
        if isinstance(left_obs, str) and isinstance(right_obs, str):
            return _norm_text(left_obs) == _norm_text(right_obs)
    return json.dumps(left_obs, sort_keys=True) == json.dumps(right_obs, sort_keys=True)


def _norm_text(value):
    """Normalize free-form answer text: trim whitespace, fold case, drop trailing punctuation."""
    return ' '.join(value.split()).casefold().rstrip('。.!！?？')
