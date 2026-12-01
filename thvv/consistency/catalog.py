"""Built-in scenarios. Model-specific values are data, not executor branches."""
from copy import deepcopy
import hashlib
import json
import re

from . import VERSION
from . import suite

PROTOCOLS = {'openai': 'Chat Completions', 'anthropic': 'Messages', 'responses': 'Responses'}
DEFAULTS = {'timeout': 300, 'repeats': 1, 'parallel': 1, 'retries': 0}
PROFILES = {
    'generic': {'name': '通用协议规则', 'basis': '汇总两份报告的通用条目，保留请求参数不同的变体；模型特殊能力请选对应模型规则。相同请求合并采集，逐项比较。'},
    'deepseek_flash': {'name': 'DeepSeek V4.1 Flash', 'basis': '完整纳入所提供报告的 357 个条目，并保留原有用例；A 的本次实际返回是比较基准。'},
    'glm_flash': {'name': 'GLM 5.3 Flash', 'basis': '完整纳入所提供报告的 322 个条目，并保留原有用例；参数接受与功能效果分别检查。'},
}


def case(id, name, purpose, kind, *, steps=1, **extra):
    return dict(id=id, name=name, purpose=purpose, kind=kind, steps=steps,
                group='common', protocols=list(PROTOCOLS), **extra)


CASES = [
    # Messages requires max_tokens. Budgets belong to each scenario, not the runner.
    case('text', '基础响应与字段', '一次请求检查响应结构、字段类型、正文、结束状态和用量。', 'text',
         protocol_overrides={'anthropic': {'max_tokens': 2048}}),
    case('stream', '流式文本与完整结束', '检查 SSE、结束标记和中文、重音字母、日文是否完整保留。', 'stream',
         protocol_overrides={'anthropic': {'max_tokens': 2048}}),
    case('history', '多轮历史信息', '从两个历史回合读取固定标记，检查消息是否保留。', 'history',
         protocol_overrides={'anthropic': {'max_tokens': 1024}}),
    case('json', 'JSON 对象输出', '要求 JSON 对象并校验固定键与类型；不提供任意 JSON Schema 验证。', 'json',
         protocol_overrides={'anthropic': {'max_tokens': 1024}}),
    case('tools', '工具调用结构', '检查固定工具名称、参数对象和本侧调用 ID。', 'tools',
         protocol_overrides={'anthropic': {'max_tokens': 600}}),
    case('tools_stream', '流式工具参数', '按调用索引或 ID 拼接工具参数，校验完整 JSON。', 'tools_stream',
         protocol_overrides={'anthropic': {'max_tokens': 1024}}),
    case('tools_roundtrip', '真实工具 ID 回传', '取得本次真实调用 ID，回传固定结果，再检查返回标记。', 'tools_roundtrip', steps=2,
         protocol_overrides={'anthropic': {'max_tokens': 2048}}),
    case('parallel_tools', '并行工具与结果对应', '两个工具调用分别回传不同标记，检查 ID 对应和结果。', 'parallel_tools', steps=2,
         protocol_overrides={'anthropic': {'max_tokens': 2048}}),
    case('parallel_stream', '流式并行工具不混串', '按各自调用索引拼接两个工具调用，检查参数不会混串。', 'parallel_stream',
         protocol_overrides={'anthropic': {'max_tokens': 2048}}),
    case('invalid_limit', '输出上限类型错误', '发送字符串形式的非法输出上限，记录原厂与候选的拒绝行为。', 'invalid_limit'),
    case('missing_input', '缺少输入字段', '省略 messages 或 input，记录 HTTP 状态及错误结构。', 'missing_input',
         protocol_overrides={'anthropic': {'max_tokens': 1024}}),
]

SPECIAL = {
    'deepseek_flash': [
        dict(id='ds_cache', name='原厂缓存用量字段', purpose='检查缓存计数字段是否存在且为非负整数，不据此声称缓存命中。', kind='text',
             protocols=['openai'], overrides={'max_tokens': 2048}, rules={'fields': [['usage', 'prompt_cache_hit_tokens'], ['usage', 'prompt_cache_miss_tokens']]}),
        dict(id='ds_thinking_off', name='关闭思考的可见表现', purpose='记录 thinking.type=disabled 的接受情况和可见思考字段，不推断内部思考机制。', kind='text',
             protocols=['openai', 'anthropic'], overrides={'max_tokens': 200, 'thinking': {'type': 'disabled'}}, rules={'reasoning': 'absent'}),
    ],
    'glm_flash': [
        dict(id='glm_usage_chunks', name='每个内容分片的 usage', purpose='检查开启 chunk_include_usage 后，各内容分片是否带有效用量。', kind='stream',
             protocols=['openai'], overrides={'max_tokens': 1024, 'stream_options': {'chunk_include_usage': True}, 'reasoning_effort': 'low'}, rules={'usage_mode': 'chunks'}),
        dict(id='glm_usage_final', name='仅末尾分片的 usage', purpose='检查关闭 chunk_include_usage 后，中间内容分片不带 usage，末尾有用量。', kind='stream',
             protocols=['openai'], overrides={'max_tokens': 1024, 'stream_options': {'chunk_include_usage': False}, 'reasoning_effort': 'low'}, rules={'usage_mode': 'final'}),
        dict(id='glm_clear_thinking', name='clear_thinking 请求接受情况', purpose='只检查携带 clear_thinking 的多轮请求能否处理，不据此证明历史思考已清理。', kind='history',
             protocols=['openai'], overrides={'max_tokens': 1024, 'thinking': {'type': 'enabled', 'clear_thinking': False}, 'reasoning_effort': 'low'}),
    ],
}


def catalog(profile='generic', protocol=None):
    from .wire import request_body

    if profile not in PROFILES or (protocol is not None and protocol not in PROTOCOLS):
        raise ValueError('请选择支持的原厂模型规则和接口协议')
    templates = [*CASES, *(dict(steps=1, group='special', **c) for c in SPECIAL.get(profile, []))]
    rows = []
    for current in ([protocol] if protocol else PROTOCOLS):
        for template in templates:
            if current not in template['protocols']:
                continue
            item = deepcopy(template)
            item.pop('protocols')
            item['id'] = current + '__' + item['id']
            item['protocol'] = current
            item['name'] = '[' + PROTOCOLS[current] + '] ' + item['name']
            item['overrides'] = {**item.get('overrides', {}), **item.pop('protocol_overrides', {}).get(current, {})}
            body = request_body({'model': 'preview'}, item)
            field = 'max_output_tokens' if current == 'responses' else 'max_tokens'
            item['output_limit'] = {'field': field, 'sent': field in body}
            if field in body:
                item['output_limit']['value'] = body[field]
            rows.append(item)
    for item in suite.rows(profile):
        if protocol is not None and item['protocol'] != protocol: continue
        item['name'] = '['+PROTOCOLS[item['protocol']]+'] '+item['name']
        rows.append(item)
    return rows


def selected_ids(data):
    # Old drafts and replay requests used a task-wide protocol and unqualified IDs.
    legacy_protocol = data.get('protocol', 'openai')
    return list(dict.fromkeys(id if '__' in id else legacy_protocol + '__' + id
                             for id in data.get('case_ids', [])))


def normalize(data):
    options = data.get('options', {})
    if 'output-tokens' in options:
        raise ValueError('输出上限已由各用例定义，请移除全局 output-tokens 参数')
    if set(options) - {'operation', 'profile', 'reference', 'timeout', 'provider-name'}:
        raise ValueError('包含未支持的接口测试参数')
    operation = options.get('operation', 'direct')
    profile = options.get('profile', 'generic')
    if operation not in {'direct', 'record', 'compare'}:
        raise ValueError('请选择支持的接口测试方式')
    available = {c['id']: c for c in catalog(profile)}
    ids = selected_ids(data)
    if not ids or set(ids) - available.keys():
        raise ValueError('请选择当前模型规则支持的测试用例')
    normalized = dict(operation=operation, profile=profile, reference=options.get('reference', ''))
    provider = options.get('provider-name', '').strip() or 'unknown'
    if not re.fullmatch(r'[\w.-]+', provider):
        raise ValueError('供应商名称仅支持文字、数字、点、连字符和下划线')
    normalized['provider-name'] = provider
    for key, default, high in [('timeout', DEFAULTS['timeout'], 900)]:
        raw = str(options.get(key, default))
        if not raw.isdigit() or not 1 <= int(raw) <= high:
            raise ValueError(f'{key} 应为 1–{high} 的整数')
        normalized[key] = str(int(raw))
    if operation == 'compare' and not normalized['reference']:
        raise ValueError('请选择已经采集的原厂参考任务')
    if operation == 'direct':
        normalized.pop('reference')
    model = data.get('model', '').strip()
    if not model or any(ord(c) < 32 for c in model):
        raise ValueError('请填写有效模型名称')
    target_b = None
    if operation == 'direct':
        second = data.get('target_b') or {}
        second_model = second.get('model', '').strip()
        if not second.get('object_id') or not second_model or any(ord(c) < 32 for c in second_model):
            raise ValueError('请选择平台 B 的测试对象并填写模型名称')
        second_provider = second.get('provider_name', '').strip() or 'unknown'
        if not re.fullmatch(r'[\w.-]+', second_provider):
            raise ValueError('平台 B 供应商名称仅支持文字、数字、点、连字符和下划线')
        target_b = dict(object_id=second['object_id'], model=second_model, provider_name=second_provider)
    protocols = [p for p in PROTOCOLS if any(available[id]['protocol'] == p for id in ids)]
    result = dict(mode='consistency', object_id=data.get('object_id', ''), model=model, protocols=protocols,
                  datasets=[], all=False, case_ids=ids, options=normalized, rules_version=VERSION)
    if target_b is not None: result['target_b'] = target_b
    return result


def signature(spec, item):
    from .wire import request_body

    # Endpoints, credentials and deployment aliases differ between the two sides.
    body = {'request_key':item['request_key']} if item['kind']=='report' else request_body({'model': 'deployment-alias'}, item)
    raw = [VERSION, item['protocol'], spec['options']['profile'], item, body]
    return hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def plan(spec):
    ids = selected_ids(spec)
    selected = [c for c in catalog(spec['options']['profile']) if c['id'] in ids]
    executions={suite.execution_key(c):c['steps'] for c in selected}
    return dict(cases=selected, requests_max=sum(executions.values()) * (2 if spec['options']['operation'] == 'direct' else 1), request_groups=len(executions), defaults=DEFAULTS,
                protocols=[p for p in PROTOCOLS if any(c['protocol'] == p for c in selected)],
                rules_version=VERSION, profile=PROFILES[spec['options']['profile']])
