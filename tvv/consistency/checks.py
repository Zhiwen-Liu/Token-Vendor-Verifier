"""Build replayable observations. Only compare() may judge against the reference."""
import json
import re

from . import wire
from .comparison import classify_difference as classify_difference
from .comparison import compare as compare
from .metering import cache_summary, effective_input_tokens, extract_cache_usage

MISSING = object()
TOKEN_PROBES = {'input_token_repeat', 'input_token_baseline_slope', 'input_token_tool_overhead',
                'input_token_image_cost', 'input_token_history_overhead', 'prefix_cache_probe'}
AUTO_TOOLS = {'tools_roundtrip', 'thinking_tools_roundtrip', 'tools_stream', 'tool_call_stream_finish_chunk',
              'parallel_tools', 'parallel_stream', 'parallel_default', 'parallel_disabled',
              'tool_choice_auto', 'tool_choice_default'}
THINKING = {'thinking_disabled', 'thinking_default', 'thinking_enabled', 'thinking_clear_history',
            'thinking_clear_true', 'thinking_tools_roundtrip', 'responses_reasoning'}


def at(value, path):
    for key in path:
        try:
            value = value[key]
        except (KeyError, IndexError, TypeError):
            return MISSING
    return value


def typename(value):
    if value is MISSING:
        return 'missing'
    return {str: 'string', bool: 'boolean', int: 'integer', float: 'number', dict: 'object', list: 'array', type(None): 'null'}.get(type(value), 'invalid')


def schema_errors(value, schema, path='$'):
    """Validate basic JSON Schema constraints: type, enum, required, properties, additionalProperties, items."""
    errors = []
    expected_type = schema.get('type')
    actual = typename(value)
    if expected_type and not (actual == expected_type or (expected_type == 'number' and actual == 'integer')):
        return [f'{path}: 应为 {expected_type}，实际 {actual}']
    if 'enum' in schema and json.dumps(value, sort_keys=True) not in [json.dumps(v, sort_keys=True) for v in schema['enum']]:
        errors.append(f'{path}: 不在枚举范围')
    if isinstance(value, dict):
        for key in schema.get('required', []):
            if key not in value:
                errors.append(f'{path}.{key}: 缺少必填字段')
        properties = schema.get('properties', {})
        for key, v in value.items():
            if key in properties:
                errors.extend(schema_errors(v, properties[key], f'{path}.{key}'))
            elif schema.get('additionalProperties') is False:
                errors.append(f'{path}.{key}: 多余字段')
    if isinstance(value, list) and isinstance(schema.get('items'), dict):
        for i, v in enumerate(value):
            errors.extend(schema_errors(v, schema['items'], f'{path}[{i}]'))
    return errors


class Observations:
    def __init__(self):
        self.facts = {}
        self.checks = []
        self.notes = []
        self.prefix = ''

    def add(self, field, name, value, valid=True, *, expected=None, actual=MISSING,
            mode='compare', note='', uncertain='', severity=None):
        key = self.prefix + field
        fact = dict(observed=value, valid=valid)
        if mode != 'compare':
            fact['mode'] = mode
        if severity:
            fact['severity'] = severity
        if uncertain:
            fact['uncertain'] = uncertain
        if note:
            self.notes.append(dict(id=key, name=name, observed=value, diagnosis=note))
            fact['note'] = note
        self.facts[key] = fact
        self.checks.append(dict(id=key, name=name, expected=expected if expected is not None else '记录实际行为',
                                actual=value if actual is MISSING else actual,
                                status='pass' if valid else 'fail'))

    def finish(self, item, state, reason, usable):
        # Legacy verdict is internal protocol diagnostics. The UI and counters use capture_status.
        invalid = any(not v['valid'] for v in self.facts.values() if v.get('mode') != 'observe')
        return dict(checks=self.checks, facts=self.facts, observations=self.notes, capture_status=state,
                    verdict=('fail' if invalid else 'pass') if usable else 'unknown',
                    evidence_complete=usable, reference_usable=usable, reason=reason,
                    is_default=bool(item.get('rules', {}).get('default_behavior')),
                    behavior_kind=item['kind'])


def _rejection(rec, error, item, request):
    data = error if isinstance(error, dict) else {}
    text = ' '.join(str(data.get(k) or '') for k in ('type', 'code', 'message', 'detail')) if data else str(error or '')
    text = text.lower()
    field = data.get('param') or data.get('parameter') or data.get('field')
    target = item.get('rules', {}).get('error_param')
    if item['kind'] == 'invalid_limit':
        target = 'max_output_tokens' if 'max_output_tokens' in request else 'max_tokens'
    if item['kind'] == 'missing_input':
        target = 'input' if item.get('protocol') == 'responses' else 'messages'
    # Providers may give a dotted or indexed path for the same rejected field.
    if isinstance(field, str) and target:
        path = re.sub(r'\[\d+\]|(?<=\.)\d+\.', '', field.lower())
        if re.search(r'(?:^|\.)' + re.escape(target) + r'(?:\.|$)', path):
            field = target
    if not field:
        for name in (target, 'max_tokens', 'max_completion_tokens', 'max_output_tokens', 'tool_choice',
                     'tools', 'messages', 'previous_response_id', 'response_format', 'temperature', 'top_p', 'input'):
            if name and re.search(r'(?<![a-z_])' + re.escape(name) + r'(?![a-z_])', text):
                field = name
                break
    reason = None
    for label, pattern in [
        ('模型不可用', r'model[_ -]?(?:not[_ -]?found|does not exist|unavailable)|unknown model|model .{1,120} does not exist|模型不存在'),
        ('长度超限', r'context_length|maximum context|context window|上下文.*超'),
        ('类型错误', r'invalid[_ -]?(?:param(?:eter)?[_ -]?)?type|must be (?:an? )?(?:int|string|array|number)|expected (?:an? )?(?:integer|string)|类型'),
        ('缺少必填项', r'missing|required field|is required|必填|缺少'),
        ('数值越界', r'out.of.range|greater than|less than|at (least|most)|between|范围|越界'),
        ('不支持', r'unsupported|not supported|not.implemented|unknown parameter|不支持'),
        ('参数冲突', r'mutually exclusive|cannot.*together|conflict|互斥'),
        ('参数错误', r'invalid[_ -]?(?:parameter|argument|value|schema)|参数错误|参数无效'),
    ]:
        if re.search(pattern, text):
            reason = label
            break
    rec.add('error', '拒绝对象与原因', dict(field=field, reason=reason, target=target))
    rec.add('error.shape', '错误结构', {k: typename(v) for k, v in data.items()} if data else typename(error), severity='B')
    for key in ('code', 'type'):
        rec.add('error.' + key, '错误字段 ' + key, data.get(key), severity='B')
    return reason


def _structure(rec, protocol, kind, ev, obs):
    req = ev['request']
    native = obs['native']
    stream = ev['stream']
    rec.add('format', '返回模式', 'stream' if stream else 'json', stream == bool(req.get('stream')))
    for field in ('id', 'model'):
        value = native.get(field)
        rec.add(field, '字段 ' + field, typename(at(native, [field])), isinstance(value, str) and bool(value), severity='B')
    if stream:
        issues = obs.get('stream_issues') or []
        rec.add('stream_order', '流式事件顺序与结束', issues or '正常结束', not issues)
        timing = ev.get('stream_timing') or {}
        times = timing.get('content_ms') or []
        if not times:
            desc = '无正文时间记录' if not timing else '无正文数据块'
        elif len(times) < 5:
            desc = '样本过短'
        else:
            # Only flag a near-simultaneous burst after a substantial wait. No TTFT gate here.
            duration = times[-1] - times[0]
            desc = '疑似集中返回' if times[0] >= 1000 and duration <= min(200, times[0] * .05) else '已记录'
        rec.add('stream_timing', '正文到达分布', desc, mode='observe',
                note='正文在长时间等待后集中到达，可能存在缓冲' if desc == '疑似集中返回' else '')
    else:
        field = dict(openai='choices', anthropic='content', responses='output')[protocol]
        rec.add(field, '字段 ' + field, typename(at(native, [field])), isinstance(native.get(field), list))
        if protocol == 'openai':
            rec.add('object', '响应对象类型', native.get('object'), native.get('object') == 'chat.completion', severity='B')
            rec.add('created', '创建时间类型', typename(at(native, ['created'])), type(native.get('created')) is int, severity='B')
            index = at(native, ['choices', 0, 'index'])
            rec.add('index', '首个结果索引', None if index is MISSING else index, type(index) is int and index == 0)
            content = at(native, ['choices', 0, 'message', 'content'])
            typ = typename(content)
            if typ in ('missing', 'null', 'string') and (obs['calls']
                    or kind in AUTO_TOOLS | TOKEN_PROBES | {'stop_sequence', 'max_tokens_limit', 'stop_not_in_reasoning'}):
                typ = '兼容正文'
            rec.add('content_type', '正文类型', typ, typ in ('string', '兼容正文'))
        if protocol != 'responses':
            role = at(native, ['choices', 0, 'message', 'role']) if protocol == 'openai' else native.get('role')
            rec.add('role', '响应角色', None if role is MISSING else role, role == 'assistant')
    end = obs['finish']
    valid = end in {'openai': ('tool_calls', 'stop', 'length'), 'anthropic': ('tool_use', 'end_turn', 'max_tokens', 'stop_sequence'),
                    'responses': ('completed', 'incomplete')}[protocol]
    flexible = kind in TOKEN_PROBES | AUTO_TOOLS or kind in ('max_tokens_limit', 'stop_sequence')
    rec.add('finish', '结束状态', end, valid, mode='variant' if flexible else 'compare')
    usage = obs.get('usage')
    keys = ('prompt_tokens', 'completion_tokens', 'total_tokens') if protocol == 'openai' else ('input_tokens', 'output_tokens')
    for key in keys:
        v = at(usage, [key])
        valid = type(v) is int and v >= 0
        optional = stream and protocol == 'openai' and not (req.get('stream_options') or {}).get('include_usage')
        rec.add('usage.' + key, '用量 ' + key, dict(type=typename(v), non_negative=valid),
                valid or (optional and v is MISSING), severity='B' if v is MISSING or valid else 'A')


def _thinking(rec, protocol, obs, body, budget_probe):
    usage = obs.get('usage') or {}
    path = ['completion_tokens_details' if protocol == 'openai' else 'output_tokens_details', 'reasoning_tokens']
    count = at(usage, path)
    if count is MISSING:
        count = at(usage, ['reasoning_tokens'])
    visible = obs.get('reasoning_visible', False)
    items = obs['native'].get('output' if protocol == 'responses' else 'content') or []
    reasoning_item = any(isinstance(x, dict) and x.get('type') in ('reasoning', 'thinking', 'redacted_thinking') for x in items)
    positive = type(count) is int and count > 0
    valid = type(count) is int and count >= 0
    disabled = ((body.get('thinking') or {}).get('type') == 'disabled' or body.get('reasoning_effort') == 'none'
                or (body.get('reasoning') or {}).get('effort') == 'none')
    rec.add('reasoning_signal', '推理活动', '有推理信号' if positive or visible or reasoning_item else '未观察到推理信号')
    rec.add('visible_reasoning', '思考内容透传', bool(visible))
    rec.add('reasoning_item', '结构化推理块', reasoning_item, severity='B')
    rec.add('reasoning_tokens', '推理用量字段', typename(count), valid or count is MISSING, severity='B')
    if valid:
        rec.add('reasoning_count', '推理 Token 数', count, mode='observe')
    if disabled and (visible or positive):
        rec.add('reasoning_off', '关闭思考后的信号', True, note='关闭思考后仍有推理信号', mode='observe')
    budget = (body.get('thinking') or {}).get('budget_tokens')
    if type(budget) is int:
        rec.add('reasoning_budget', '推理预算', '未上报推理用量' if not valid else '预算内' if count <= budget else '超出预算',
                not valid or count <= budget, uncertain='未上报推理用量，无法核验预算' if budget_probe and not valid else '')


def _tool_checks(rec, kind, body, obs):
    calls = obs['calls']
    tools = body.get('tools') or next((v.get('tools') for v in body.get('messages', []) if v.get('tools')), [])
    definitions = {}
    for tool in tools:
        tool = tool.get('function') or tool
        definitions[tool.get('name')] = tool.get('parameters') or tool.get('input_schema') or {}
    choice = body.get('tool_choice')
    forced = choice if isinstance(choice, str) else (choice or {}).get('type')
    named = ((choice.get('function') or choice).get('name') if isinstance(choice, dict) else None)
    names = [c.get('name') for c in calls]
    ids = [c.get('id') for c in calls]
    ids_ok = all(isinstance(v, str) and v.strip() for v in ids) and len(set(ids)) == len(ids)
    valid_names = all(isinstance(name, str) and name in definitions for name in names)
    if forced == 'none' or kind == 'tool_choice_none':
        rec.add('no_tool_calls', '禁止工具调用', not calls, not calls)
    elif named:
        match = bool(calls) and all(name == named for name in names)
        rec.add('tool_choice_named', '指定函数 ' + named, match, match)
    elif forced in ('required', 'any') or kind in ('tool_name_128','dynamic_tools_system','tool_choice_required'):
        rec.add('required', '强制调用', bool(calls), bool(calls))
    if kind == 'tool_name_128':
        rec.add('tool_name_128', '工具名完整回传', bool(calls) and valid_names, bool(calls) and valid_names)
    if kind == 'parallel_disabled':
        rec.add('parallel', '禁止单轮多调用', len(calls) <= 1, len(calls) <= 1)
    elif kind in ('parallel_tools', 'parallel_stream', 'parallel_default'):
        rec.add('parallel', '单轮多调用', len(calls) > 1, mode='observe')
    rec.add('tool_ids', '本侧调用 ID 完整且不重复', ids_ok, ids_ok)
    rec.add('tool_names', '声明的工具名称', valid_names, valid_names)
    errors = []
    detail = []
    for index, call in enumerate(calls):
        args, name = call.get('arguments'), call.get('name')
        schema = definitions.get(name, {}) if isinstance(name, str) else {}
        if isinstance(args, dict):
            errors.extend(schema_errors(args, schema, f'calls[{index}]'))
        else:
            errors.append(f'calls[{index}] 的参数不是 JSON 对象')
        detail.append({'name': name, 'arguments': args})
    rec.add('tool_schema', '逐次调用参数约束', dict(valid=not errors, errors=errors), not errors)
    rec.add('tools', '自主选择与实际参数', detail, mode='observe')
    if kind == 'tool_call_stream_finish_chunk':
        chunk = obs.get('tool_finish_chunk') or {}
        rec.add('tool_finish_chunk', '工具结束块附带参数', bool(chunk.get('has_function_content')),
                not chunk.get('has_function_content'), severity='B')
    if kind == 'thinking_tools_roundtrip':
        blocks = obs['native'].get('content') or []
        signatures = any(x.get('signature') or (x.get('type') == 'redacted_thinking' and x.get('data')) for x in blocks)
        rec.add('thinking_signature', '思考块签名或遮蔽数据', signatures, severity='B')


def _format(rec, kind, body, text):
    try:
        value = wire.json_value(text)
        parsed = True
    except (ValueError, TypeError, RecursionError):
        value, parsed = None, False
    obj = isinstance(value, dict)
    rec.add('json', '完整 JSON 对象', dict(parsed=parsed, is_object=obj), obj or kind == 'json_default')
    config = (body.get('response_format') or {}).get('json_schema') or (body.get('text') or {}).get('format') or {}
    schema = config.get('schema')
    if schema:
        errors = schema_errors(value, schema) if parsed else ['未返回合法 JSON']
        rec.add('schema', 'JSON Schema 约束', dict(valid=not errors, errors=sorted(errors)),
                not errors, expected='类型、必填、枚举及额外键', actual=errors or '符合 Schema',
                mode='observe' if config.get('strict') is False else 'compare')


def _search(rec, native):
    output = native.get('output') or []
    calls = [it for it in output if isinstance(it, dict) and it.get('type') == 'web_search_call']
    states = [it.get('status', '未上报') for it in calls]
    cited = any(ann.get('type') == 'url_citation' and ann.get('url')
                for it in output if isinstance(it, dict) and it.get('type') == 'message'
                for part in it.get('content') or [] if isinstance(part, dict)
                for ann in part.get('annotations') or [] if isinstance(ann, dict))
    rec.add('web_search_trace', '搜索调用', dict(has_trace=bool(calls)), mode='observe',
            uncertain='' if calls else '自动选择未触发搜索，无法验证执行能力')
    if calls:
        rec.add('web_search_status', '搜索执行状态', sorted(set(map(str, states))),
                uncertain='未上报搜索状态' if '未上报' in states else '')
        rec.add('web_search_links', '结构化来源引用', bool(cited), severity='B')


def _limit(rec, kind, ev, obs, protocol):
    req = ev['request']
    key = 'completion_tokens' if protocol == 'openai' else 'output_tokens'
    count = at(obs['usage'], [key])
    cap = next((req[k] for k in ('max_tokens', 'max_completion_tokens', 'max_output_tokens') if k in req), None)
    finish = obs['finish']
    details = obs['native'].get('incomplete_details')
    why = details.get('reason') if isinstance(details, dict) else None
    truncated = finish in ('length', 'max_tokens') or (finish == 'incomplete' and why == 'max_output_tokens')
    if kind == 'max_tokens_default':
        rec.add('default_tokens', '未指定上限的输出量', count if type(count) is int else None, mode='observe')
        return
    measured = type(count) is int and count >= 0 and type(cap) is int
    exceeded = measured and count > cap
    reached = measured and count == cap and truncated
    uncertain = ''
    if not measured:
        uncertain = '缺少有效的输出用量'
    elif not reached and not exceeded and not truncated:
        uncertain = '未观察到指定上限触发，结束原因不足以确认截断'
    label = ('超过上限' if exceeded else '达到上限' if reached else
             '低于上限提前截断' if truncated and measured else '未验证')
    rec.add('max_tokens_cap', f'输出上限 {cap} Token', label, not exceeded,
            mode='boundary' if measured else 'compare',
            actual=dict(tokens=count if measured else None, limit=cap, finish=finish, reason=why),
            uncertain=uncertain, note='报告的输出量超过实发上限' if exceeded else '')
    rec.add('output_tokens', '实际输出 Token', count if measured else None, mode='detail')


def _stop(rec, item, index, text, obs, evidence):
    rules = item['rules']
    prefix = rules.get('stop_prefix', rules.get('expected_content'))
    marker = rules.get('stop_marker', rules.get('stop_token'))
    suffix = rules.get('stop_after', '')
    if not index and item['steps'] > 1:
        triggered = prefix + marker + suffix in text
        rec.add('stop_control', '无限制对照跨过停止位置', triggered, mode='detail')
        return
    control = item['steps'] == 1 or prefix + marker + suffix in evidence[0]['observed']['text']
    tail = suffix.split('<')[0]
    leaked = marker in text or bool(tail and tail in text)
    matched = text.rstrip() == prefix.rstrip()
    if not text and obs.get('reasoning_text'):
        rec.add('stop_reasoning', '停止词与推理阶段', '有思考但正文为空', mode='observe',
                note='需核对思考阶段是否提前截断')
    uncertain = '' if leaked or (control and matched) else '未观察到可验证的停止边界'
    rec.add('stop_match', '停止词边界与后续泄漏', '泄漏停止词或后续内容' if leaked else '正确截断' if matched else '未观察到边界',
            not leaked, uncertain=uncertain, note='输出包含停止词或后续内容' if leaked else '')


def _content_signals(rec, item, ev, evidence, text):
    kind, rules = item['kind'], item.get('rules') or {}
    if kind == 'history':
        pos = text.find('AX739516')
        rec.add('history', '历史标记按序召回', pos >= 0 and text.find('BY624810') > pos, mode='observe')
    elif kind in ('thinking_clear_true', 'thinking_clear_history', 'previous_response_id'):
        marker = wire.memory_marker(evidence[0]['request']) or rules.get('expected_substring')
        if marker:
            rec.add('memory', '历史口令召回', marker in text, mode='observe',
                    note='' if marker in text else '本轮未召回口令，无法据此认定历史丢失')
    elif kind.startswith('vlm_'):
        colors = wire.image_colors(ev['request']) or wire.image_colors(evidence[0]['request'])
        words = re.findall(r'\b(?:red|green|blue)\b', text.lower())
        correct = words == colors
        rec.add('image_order' if len(colors) > 1 else 'image_color', '图像识别与附件顺序', correct, mode='observe',
                note='' if correct else '识别结果偏离附件，未据此判定传输失败')
    elif kind.startswith('think_tag_literal'):
        if text == rules.get('expected_literal', 'A<think>B</think>C'):
            mode = 'preserved'
        elif text == 'AC' and ev['observed'].get('reasoning_visible'):
            mode = 'hijacked_to_reasoning'
        elif text == 'C':
            mode = 'swallowed_before_close_tag'
        elif '<think>' not in text or '</think>' not in text:
            mode = 'tags_stripped'
        else:
            mode = 'mismatch'
        rec.add('think_tag_literal', '字面思考标签透传', dict(behavior=mode), mode='observe',
                note='' if mode == 'preserved' else '未完整观察到标签回显，请结合原始正文与思考字段核对')
    elif kind in ('basic_chat', 'stream'):
        rec.add('response_form', '返回内容形态', '正文' if text else '仅思考' if ev['observed'].get('reasoning_visible') else '无正文')


def _aggregate(rec, kind, inputs, samples, rules):
    if kind == 'prefix_cache_probe':
        summary = cache_summary(samples, rules['cache_tier'])
        rec.add('prefix_cache_probe', '热请求缓存命中能力及加权命中率', summary, not summary['invalid_steps'], mode='meter')
        return
    if kind not in TOKEN_PROBES and kind != 'thinking_clear_true':
        return
    if any(x is None for x in inputs):
        rec.add('missing_input_usage', '输入计量', '缺少读数', uncertain='缺少同口径输入计量')
        return
    if kind == 'input_token_repeat':
        spread = max(inputs) - min(inputs)
        rec.add('input_token_stability', '相同请求输入计量稳定性', dict(kind=kind, stable=spread == 0,
                spread=spread, values=inputs), spread == 0, mode='meter')
        return
    t0, t1 = inputs
    delta = t1 - t0
    if kind == 'thinking_clear_true':
        cleared = abs(delta) <= 30
        rec.add('clear_thinking_effect', '历史思考输入增量', dict(kind='clear_thinking_effect', plain=t0,
                with_reasoning=t1, delta=delta, cleared=cleared), cleared, mode='meter')
    elif kind == 'input_token_baseline_slope':
        rec.add('input_token_slope', '短文本基线与长文输入增量',
                dict(kind='tolerance_slope', t0=t0, t1=t1, delta=delta), delta > 0, mode='meter')
    else:
        label, absolute, relative = {
            'input_token_tool_overhead': ('工具定义', 25, .15),
            'input_token_image_cost': ('256×256 图片输入', 20, .15),
            'input_token_history_overhead': ('多轮历史', 15, .05),
        }[kind]
        rec.add(kind, label + '计量增量', dict(kind='tolerance_delta', feature=label, base=t0, with_feature=t1,
                delta=delta, abs_tol=absolute, rel_tol=relative), mode='meter')


def evaluate(protocol, item, evidence):
    rec = Observations()
    if not evidence:
        return rec.finish(item, 'failed', '尚无可用响应', False)
    rules, kind = item.get('rules') or {}, item['kind']
    inputs, samples = [], []
    for index, ev in enumerate(evidence):
        rec.prefix = f'step{index + 1}.'
        status = ev['status']
        rec.add('http', 'HTTP 状态', status, severity='B')
        if (status is None or status in (401, 403, 408, 429) or 300 <= status < 400
                or (status >= 500 and status != 501)):
            return rec.finish(item, 'partial' if index else 'failed', '鉴权、限流、重定向、超时或服务异常，无法作为有效参考', False)
        if not ev.get('complete'):
            return rec.finish(item, 'partial' if index or ev.get('raw') else 'failed',
                              ev.get('error') or '响应不完整或无法解析', False)
        obs, body = ev['observed'], ev['request']
        if not index and rules.get('swap_images'):
            rec.add('image_inputs', '图片及顺序', wire.image_colors(body), mode='detail')
        accepted = 200 <= status < 300 and not obs.get('error')
        rec.add('handling', '请求处理', 'accepted' if accepted else 'rejected')
        if not accepted:
            reason = _rejection(rec, obs.get('error') or obs.get('native'), item, body)
            if reason == '模型不可用':
                return rec.finish(item, 'partial' if index else 'failed', '模型不可用，无法验证目标请求', False)
            break
        _structure(rec, protocol, kind, ev, obs)
        text = obs['text'].strip()
        usage = obs.get('usage')
        inputs.append(effective_input_tokens(protocol, usage))
        cu = extract_cache_usage(protocol, usage)
        if cu['issues']:
            rec.add('cache_invalid', '缓存计量矛盾', cu['issues'], False, note='缓存计量异常')
        if kind == 'prefix_cache_probe':
            samples.append(dict(cu, elapsed_ms=ev.get('elapsed_ms')))
        if kind == 'anthropic_system_cache' or rules.get('fields'):
            fields = rules.get('fields') or [['usage', k] for k in ('cache_creation_input_tokens','cache_read_input_tokens')]
            for path in fields:
                val = at(obs['native'], path)
                rec.add('.'.join(path), '缓存字段 ' + path[-1], typename(val), type(val) is int and val >= 0, severity='B')
        if not index and kind in ('prefix_cache_probe', 'input_token_context_fidelity'):
            anchors = wire.context_anchors(body) or rules.get('anchors', [])
            if anchors:
                hits = [a in text for a in anchors]
                rec.add('anchors', '头、中、尾标记召回', hits, mode='observe',
                        note='' if all(hits) else '部分位置未召回，请结合计量核实')
            rec.add('long_input_tokens', '长文本输入 Token', dict(kind='tolerance_value', value=inputs[-1]), mode='meter')
        if kind in THINKING or (kind == 'sampling' and 'reasoning_effort' in body):
            _thinking(rec, protocol, obs, body, 'thinking_budget' in item.get('id', ''))
        if kind in ('max_tokens_limit', 'max_tokens_default'):
            _limit(rec, kind, ev, obs, protocol)
        elif kind in ('stop_sequence', 'stop_not_in_reasoning'):
            _stop(rec, item, index, text, obs, evidence)
        elif kind in ('json', 'json_default', 'json_schema', 'json_schema_nonstrict', 'json_schema_default'):
            _format(rec, kind, body, text)
        elif kind == 'web_search':
            _search(rec, obs['native'])
        elif kind == 'request_id':
            value = obs['native'].get('request_id')
            rec.add('request_id', '自定义标识回显', dict(type=typename(value), matched=value == body.get('request_id')))
        elif kind == 'stream_usage':
            count, n = obs['content_chunks'], obs['usage_chunks']
            if not count:
                count, n = obs.get('non_final_chunks', 0), obs.get('non_final_usage_chunks', 0)
            mode = 'chunks' if n and n == count else 'final' if not n and obs['final_usage'] else 'other'
            rec.add('usage_position', '流式用量位置', mode, mode == rules.get('usage_mode', mode), severity='B')
            if rules.get('require_final_usage'):
                rec.add('final_usage', '末尾用量块', bool(obs['final_usage']), bool(obs['final_usage']), severity='B')
        elif kind in ('tools_roundtrip', 'thinking_tools_roundtrip', 'parallel_tools') and index:
            rec.add('result', '本侧 ID 回填后结果复述', any(v in text for v in wire.RESULTS.values()), mode='observe')
        elif kind in AUTO_TOOLS or kind in ('tools', 'tool_choice_none', 'tool_choice_required', 'tool_name_128',
                                          'dynamic_tools_system', 'tool_schema_nested', 'tool_schema_nested_stream'):
            _tool_checks(rec, kind, body, obs)
        elif kind == 'previous_response_id' and not index:
            response_id = obs['native'].get('id')
            rec.add('response_id', '有效续接 ID', isinstance(response_id, str) and bool(response_id))
        else:
            _content_signals(rec, item, ev, evidence, text)
    rec.prefix = ''
    complete = len(evidence) == item['steps']
    if complete and len(inputs) == len(evidence):
        _aggregate(rec, kind, inputs, samples, rules)
    if not complete:
        reason = '前序请求被拒绝' if not accepted else '未触发后续步骤所需行为'
        rec.add('steps', '后续步骤', '未执行', mode='detail',
                uncertain='未触发后续请求，无法核验回填或续接' if accepted else '')
        return rec.finish(item, 'partial', reason + '，保留前序证据', True)
    return rec.finish(item, 'complete', '已完整采集', True)
