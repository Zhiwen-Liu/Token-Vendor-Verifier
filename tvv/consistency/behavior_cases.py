"""Request templates for the behavior-based interface checks."""

from copy import deepcopy

# The order in multi_stop differs from the prompt order on purpose.
STOPS = {
    'param_stop': ('单停止词', 'ALPHA_123', ['<CUT>'], '<CUT>', 'BRAVO_456'),
    'param_stop_multi': ('多停止词', 'FIRST_123', ['<LATE>', '<EARLY>'], '<EARLY>', 'SECOND_456<LATE>END'),
    'param_stop_zh': ('中文停止词', '第一段甲', ['到此为止'], '到此为止', '第二段乙'),
    'param_stop_stream': ('流式停止词', 'STREAM_123', ['<STREAM_BOUNDARY>'], '<STREAM_BOUNDARY>', 'STREAM_456'),
}


# Historical request payloads can remain compatible even when the thing we
# measure changes. Only the live catalogue uses these descriptions.
_PURPOSES = {
    'stream_include_usage': '开启 stream_options.include_usage，观察流中用量的位置和计量字段。',
    'zhipu_stream_usage_final': '设置 stream_options.chunk_include_usage=false，对比中间分片和末尾分片中的用量。',
    'zhipu_stream_usage_chunks': '设置 stream_options.chunk_include_usage=true，观察各内容分片中用量的分布和格式。',
    'error_missing_messages': '省略 messages，对比接受行为、状态码及拒绝原因。',
    'error_missing_input': '省略 input，对比接受行为、状态码及拒绝原因。',
    'error_invalid_param': '输出上限传入字符串，对比处理方式和错误是否指向该字段。',
    'system_blocks_cache_control': '使用含 ephemeral 缓存声明的分块 system，记录请求处理与缓存字段类型。实际复用见前缀缓存用例。',
    'thinking_clear_history': '第二步带回本侧首轮响应与可用的思考字段，检查历史请求处理。口令召回仅作观察。',
    'thinking_clear_true': '两步仅改变历史消息中的 reasoning_content，对照输入量变化和当轮推理信号。',
    'tool_call_single': '观察工具选择，触发后使用本侧真实 ID 回填。工具结果的复述仅作观察。',
    'tool_call_parallel': '同轮请求两个槽位，核对每个调用的标识与参数，按本侧 ID 分别回填结果。',
    'tool_call_stream_finish_chunk': '记录工具结束块是否同时携带参数增量，与原厂的事件结构对照。',
    'vlm_image_basic': '发送内置的 256×256 纯色 PNG，检查图文输入处理。颜色识别仅作观察。',
    'input_token_repeat_stability': '对完全相同的请求连续取三次输入 Token 读数，比较基准与波动。',
    'input_token_baseline_slope': '先发送短文本，再附加固定的中英双语文档，分别比较固定开销与输入量增幅。',
    'input_token_tool_overhead': '比较附加同一工具定义和选择策略前后的输入量增幅。',
    'input_token_image_cost': '比较附加内置 256×256 PNG 前后的输入量增幅。',
    'think_tag_literal': '观察正文中的字面标签与思考字段，记录标签保留或缺失现象。',
    'think_tag_literal_stream': '从增量拼接正文，记录字面标签保留或缺失现象。',
    'kimi_temperature': '同一请求发送 temperature=1.0 和 top_p=0.95，仅核对参数接受行为。',
    'kimi_tool_name_128': '声明一个 128 字符的工具名，指定调用后对比工具名是否被截断。',
    'kimi_dynamic_tools_system': '仅在 system 消息内声明 tools，观察接受情况和工具选择。',
    'kimi_tool_schema_nested': '传入含嵌套对象、枚举与对象数组的工具定义，检查返回参数的结构。',
    'kimi_tool_schema_nested_stream': '传入嵌套工具定义，拼接流式参数后核对参数结构。',
    'kimi_response_format_nonstrict': '传入 response_format.json_schema 并设置 strict=false，观察 JSON 格式与结构约束。',
    'kimi_tool_choice_required_no_tools': '仅传 required 且不声明工具，核对请求处理和错误原因。',
    'kimi_tool_schema_recursive_reject': '发送递归且无有限实例的工具定义，核对请求处理和错误原因。',
    'kimi_toolcall_reject_malformed': '在历史调用中省略 function.name，核对请求处理和错误原因。',
    'kimi_response_format_invalid_reject': '提交无效的 response_format.type，核对请求处理和错误原因。',
    'kimi_stop_not_in_reasoning': '观察正文、思考片段和停止原因，记录是否在目标位置截断。',
}

_NAMES = {
    'zhipu_stream_usage_final': '流式用量（chunk_include_usage=false）',
    'zhipu_stream_usage_chunks': '流式用量（chunk_include_usage=true）',
    'thinking_clear_true': '历史思考处理 · clear_thinking=true',
    'tool_call_stream_finish_chunk': '流式工具结束块结构',
    'system_blocks_cache_control': '分块 system 与 cache_control',
    'input_token_image_cost': '图片输入 Token 增量',
    'input_token_context_fidelity': '长上下文 · 头、中、尾标记与输入量',
    'kimi_temperature': '组合采样参数（temperature=1.0, top_p=0.95）',
    'kimi_tool_name_128': '128 字符工具名调用',
    'kimi_stop_not_in_reasoning': '正文停止词与思考阶段',
    'kimi_tool_choice_required_no_tools': '强制工具调用但未声明工具',
    'kimi_tool_schema_recursive_reject': '不可终结的递归工具定义',
    'kimi_toolcall_reject_malformed': '历史工具调用缺失 function.name',
    'kimi_response_format_invalid_reject': '非法 response_format',
    'previous_response_id': '上一响应 ID 续接',
}


def behavior_suite(profile, templates, protocols):
    """Keep request-compatible cases byte-for-byte unchanged, including their rule signatures."""
    result = []
    for protocol, label in protocols.items():
        base = {c['id']: deepcopy(c) for c in templates if c['protocol'] == protocol}
        for key, item in base.items():
            item['name'] = _NAMES.get(key, item['name']).removeprefix('K3.1 Pro ')
            item['purpose'] = _PURPOSES.get(key, item['purpose'])
            item['doc_ref'] = item['doc_ref'].replace('4xx 参数', '参数')
            if item['category'] == 'Kimi K3.1 Pro 准入':
                item['category'] = 'Kimi 参数'
            if profile == 'kimi':
                item['doc_ref'] = item['doc_ref'].replace('K3.1 Pro', 'Kimi')
        result.extend(_group(profile, protocol, label, base))
    return result


def _group(profile, protocol, label, base):
    limit = 'max_output_tokens' if protocol == 'responses' else 'max_tokens'
    anth = protocol == 'anthropic'
    chat = protocol == 'openai'

    def add(key, name, kind, category, purpose, *, steps=1, default=False, rules=None, options=None, group='advanced'):
        entry = {
            'id': key,
            'protocol': protocol,
            'name': name,
            'category': category,
            'kind': kind,
            'purpose': purpose,
            'steps': steps,
            'doc_ref': f'{label} · {name}',
            'group': group,
            'overrides': deepcopy(options or {}),
            'rules': dict(rules or {}),
        }
        if default:
            entry['rules']['default_behavior'] = True
        base[key] = entry

    def negative(key, name, param, **options):
        add(
            'error_' + key,
            name,
            'negative_reject',
            '错误处理',
            f'对比请求接受情况、状态码和错误指向。目标字段为 {param}。',
            rules={'error_param': param, 'invalid_probe': key},
            options={limit: 256, **options},
        )

    # Do not advertise answer checks from legacy templates as acceptance criteria.
    base['basic_chat']['purpose'] = '观察响应结构、结束状态和用量。保留正文供排查，不要求固定答案。'
    base['basic_multi_turn']['purpose'] = '发送多轮消息并记录口令召回情况，回复内容仅供观察。'
    base['stream_basic']['purpose'] = '检查流式格式、事件顺序、UTF-8 解码、终止与正文传输时间分布。'
    if chat:
        add(
            'stream_usage_default',
            '流式用量 · 默认',
            'stream_usage',
            '流式传输',
            '省略 stream_options，观察用量在流中的返回位置。',
            default=True,
            options={'stream': True, limit: 2048},
        )

    # All explicit limit probes use the same long prompt as the default.
    if not anth:
        add(
            'param_max_default',
            '输出上限 · 默认',
            'max_tokens_default',
            '生成参数',
            '省略输出上限，记录长任务的实际输出量及结束原因。',
            default=True,
        )
    for key in ('param_max_tokens', 'param_max_completion_tokens'):
        if key not in base:
            continue
        field = 'max_completion_tokens' if key == 'param_max_completion_tokens' else limit
        add(
            key,
            f'{field} 双档截断',
            'max_tokens_limit',
            '生成参数',
            '对同一长任务分别限制输出为 16 和 128 Token，核对用量与结束原因。',
            steps=2,
            options={field: 16},
            rules={'limits': [16, 128]},
            group='common',
        )
    if 'param_stop' in base:
        for key, (name, prefix, stops, marker, tail) in STOPS.items():
            add(
                key,
                name + ' · 无限制与截断对照',
                'stop_sequence',
                '生成参数',
                '先观察不传停止词时能否越过目标位置，再检查截断边界和后续内容泄漏。',
                steps=2,
                options={'stream': key.endswith('_stream'), limit: 2048},
                rules={'stop_prefix': prefix, 'stop_marker': marker, 'stop_after': tail, 'stop_values': stops},
                group='common',
            )
    if not anth:
        schema = base['param_json_schema']['overrides']
        add(
            'param_json_default',
            '结构化输出 · 默认',
            'json_default',
            '生成参数',
            '省略格式参数，记录提示词要求附加说明时的默认输出。',
            default=True,
            options={'stream': False, limit: 2048},
            rules={'format_probe': True},
        )
        for key, name, kind, strict in (
            ('param_json_object', 'JSON 对象', 'json', None),
            ('param_json_object_stream', 'JSON 对象 · 流式', 'json', None),
            ('param_json_schema', '严格 JSON Schema', 'json_schema', True),
            ('param_json_schema_default', 'JSON Schema · 默认 strict', 'json_schema_default', None),
            ('param_json_schema_nonstrict', '非严格 JSON Schema', 'json_schema_nonstrict', False),
            ('param_json_schema_stream', '严格 JSON Schema · 流式', 'json_schema', True),
            ('param_json_schema_nested', '嵌套 JSON Schema · 对象数组', 'json_schema', True),
        ):
            if kind == 'json':
                opts = deepcopy(base['param_json_object']['overrides'])
            else:
                opts = deepcopy(schema)
                fmt = opts['response_format']['json_schema'] if chat else opts['text']['format']
                if strict is None:
                    fmt.pop('strict')
                else:
                    fmt['strict'] = strict
                if key.endswith('_nested'):
                    fmt['schema'] = {
                        'type': 'object',
                        'properties': {'people': {'type': 'array', 'items': fmt['schema']}},
                        'required': ['people'],
                        'additionalProperties': False,
                    }
            opts['stream'] = key.endswith('_stream')
            add(
                key,
                name,
                kind,
                '生成参数',
                '用包含额外文字与字段的提示测试格式约束。仅核验结构，不以具体提取值判定。',
                default=kind == 'json_schema_default',
                rules={'format_probe': True},
                options=opts,
                group='common',
            )
        malformed = deepcopy(schema)
        fmt = malformed['response_format']['json_schema'] if chat else malformed['text']['format']
        fmt['schema']['properties']['age']['type'] = 'invalid_type'
        negative('invalid_schema', '无效 JSON Schema 类型', 'response_format' if chat else 'text.format', **malformed)

    # Keep independent tests separate: one rejection must not skip a later valid probe.
    negative('negative_limit', '输出上限为负数', limit, **{limit: -1})
    negative('invalid_role', '无效消息角色', 'role')
    negative('invalid_content', '无效消息正文类型', 'content')
    negative('invalid_tool', '工具定义缺少名称', 'tools')
    negative('tool_result_id', '工具结果 ID 不匹配', 'tool_use_id' if anth else 'tool_call_id' if chat else 'call_id')
    negative('unknown_parameter', '未知参数处理', 'tvv_unknown_parameter', tvv_unknown_parameter=True)
    if chat:
        negative('conflicting_limits', '同时声明两种输出上限', 'max_completion_tokens', max_completion_tokens=128)
    elif anth:
        negative(
            'conflicting_thinking',
            '思考预算超过输出上限',
            'thinking.budget_tokens',
            thinking={'type': 'enabled', 'budget_tokens': 1024},
        )
    else:
        negative(
            'invalid_previous_response_id',
            '无效上一响应 ID',
            'previous_response_id',
            previous_response_id='resp_tvv_missing_fixture',
        )
        base['previous_response_id']['purpose'] = '以本侧首轮真实 ID 续接，分别观察接受情况和记忆信号。'
        base['web_search']['purpose'] = '分别观测工具声明、搜索调用、执行状态、来源引用。自动选择未调用时保留为未触发。'

    # Short replies only. Sampling compatibility does not require repeated inference.
    fields = {'temperature': (0, 1, -1), 'top_p': (0.1, 1, 1.2)}
    if anth:
        fields['top_k'] = (1, 8, -1)
    elif chat:
        fields['seed'] = (0, 42, 'bad-seed')
        if profile == 'zhipu':
            fields['do_sample'] = (True, False, 'invalid')
    required = {limit: 128} if anth else {}
    add(
        'sampling_default',
        '采样参数 · 默认',
        'sampling',
        '生成参数',
        '仅传模型、输入与协议必填字段，记录默认接受行为。',
        default=True,
        options=required,
    )
    for param, (first, second, invalid) in fields.items():
        for i, value in enumerate((first, second), 1):
            add(
                f'sampling_{param}_{i}',
                f'采样参数 {param}={str(value).lower()}',
                'sampling',
                '生成参数',
                '单独传入该参数，比较请求接受行为。单次输出不用于判断采样分布。',
                group='special' if param == 'do_sample' else 'advanced',
                options={**required, param: value},
            )
        negative('invalid_' + param, f'{param} 无效值', param, **{param: invalid})
        if param == 'do_sample':
            base['error_invalid_do_sample']['group'] = 'special'

    # One task for all thinking controls. The same arithmetic prompt is kept for
    # compatibility with earlier enabled probes. Its numerical answer is irrelevant.
    controls = {'stream': False, limit: 2048}
    add(
        'thinking_default',
        '思考模式 · 默认',
        'thinking_default',
        '深度思考',
        '省略思考相关参数，对比可见思考、推理活动和用量字段。',
        default=True,
        options=controls,
    )
    enabled = base['reasoning_effort' if protocol == 'responses' else 'thinking_enabled']
    enabled['purpose'] = '观察参数接受、推理活动、思考输出与推理用量，忽略算术答案。'
    add(
        'thinking_stream',
        '流式思考',
        enabled['kind'],
        '深度思考',
        '检查流式思考与正文事件是否独立，记录推理活动和用量。',
        options={**enabled['overrides'], 'stream': True},
    )
    if anth:
        add(
            'thinking_disabled',
            '显式关闭思考',
            'thinking_disabled',
            '深度思考',
            '同题关闭思考，核对思考输出和计量。',
            options={**controls, 'thinking': {'type': 'disabled'}},
        )
        add(
            'thinking_budget',
            '思考预算 · 2048',
            'thinking_enabled',
            '深度思考',
            '对照 1024 和 2048 的预算，在同一输出上限下观察推理信号和用量。',
            options={'max_tokens': 4096, 'stream': False, 'thinking': {'type': 'enabled', 'budget_tokens': 2048}},
        )
        add(
            'thinking_budget_low',
            '思考预算 · 1024',
            'thinking_enabled',
            '深度思考',
            '固定输出上限 4096，传入 1024 的思考预算。',
            options={'max_tokens': 4096, 'stream': False, 'thinking': {'type': 'enabled', 'budget_tokens': 1024}},
        )
    elif not chat:
        for effort in ('none', 'medium', 'high'):
            add(
                'reasoning_effort_' + effort,
                'reasoning.effort=' + effort,
                'thinking_disabled' if effort == 'none' else 'responses_reasoning',
                '深度思考',
                '固定提示与输出上限，比较不同推理强度的接受情况、思考项和用量。',
                options={**controls, 'reasoning': {'effort': effort}},
            )
    elif profile == 'minimax':
        add(
            'thinking_disabled',
            '显式关闭思考',
            'thinking_disabled',
            '深度思考',
            '与开启用例对照可见推理与用量。',
            options={**controls, 'thinking': {'type': 'disabled'}},
            group='special',
        )
    for key in (
        'thinking_disabled',
        'deepseek_thinking_off',
        'kimi_reasoning_effort_none',
        'kimi_reasoning_effort',
        'kimi_reasoning_effort_max',
        'minimax_reasoning_split',
        'minimax_output_effort',
    ):
        if key not in base:
            continue
        probe = base[key]
        if probe['kind'] == 'basic_chat':
            probe['kind'] = 'thinking_enabled'
        probe['overrides'][limit] = 2048
        probe['purpose'] = '以同一问题核对思考能力的可见信号、输出位置和用量。'
    if 'kimi_temperature' in base:
        base['kimi_temperature']['kind'] = 'sampling'
    if 'zhipu_sampling' in base:
        base['zhipu_sampling']['kind'] = 'sampling'

    # Exercise each routing policy on the exact same prompt and two declared tools.
    for kind, title in (
        ('tool_choice_default', '默认策略'),
        ('tool_choice_auto', '自主选择'),
        ('tool_choice_required', '强制调用'),
        ('tool_choice_none', '禁止调用'),
        ('tools', '分别指定两个工具'),
    ):
        key = 'tool_choice_named' if kind == 'tools' else kind
        if kind == 'tool_choice_required' and 'kimi_tool_choice_required' in base:
            # Preserve the vendor case identity as well as the common protocol control.
            base['kimi_tool_choice_required']['purpose'] = '以厂商原始单工具请求检查 required 调用及参数结构。'
        add(
            key,
            '工具选择 · ' + title,
            kind,
            '工具调用',
            '声明两个候选工具，仅改变选择策略，核验本侧调用 ID 和参数结构。自主决策作为观察项。',
            default=kind == 'tool_choice_default',
            steps=2 if kind == 'tools' else 1,
            rules={'choice_probe': True},
            options=controls,
        )
    for kind, title in (('parallel_default', '默认并行策略'), ('parallel_disabled', '关闭并行工具调用')):
        add(
            kind,
            title,
            kind,
            '工具调用',
            '在同一轮请求两个槽位，对比并行开关与工具集合。',
            default=kind == 'parallel_default',
            options=controls,
        )
    if protocol == 'responses':
        add(
            'tool_call_parallel',
            '并行函数调用与结果回填',
            'parallel_tools',
            '工具调用',
            '观察单轮多调用，按本侧 ID 分别回填。',
            steps=2,
            options={**controls, 'parallel_tool_calls': True},
        )
    if not chat:
        add(
            'tool_call_parallel_stream',
            '流式并行多工具',
            'parallel_stream',
            '工具调用',
            '观察每组增量参数与本侧调用 ID 的对应关系。',
            options={**controls, 'stream': True, **({} if anth else {'parallel_tool_calls': True})},
        )
    if anth:
        for key in ('tool_call_parallel', 'tool_call_parallel_stream'):
            base[key]['overrides']['tool_choice'] = {'type': 'auto', 'disable_parallel_tool_use': False}
    add(
        'input_token_history_overhead',
        '多轮历史输入用量增量',
        'input_token_history_overhead',
        '输入计费与加工',
        '使用同一末问，第二步仅增加固定的一轮历史，核对输入计量增量。',
        steps=2,
        options={limit: 64},
    )
    base['input_token_context_fidelity']['purpose'] = '将随机口令分别放在文档头、中、尾。联合输入用量与召回线索观察截断。'
    base['input_token_context_fidelity']['rules'] = {'dynamic_anchors': True}
    for item in base.values():
        if item['kind'] != 'prefix_cache_probe':
            continue
        tier = item['rules']['cache_tier']
        warm = 5 if tier == '3k' else 3
        item.update(
            steps=warm + 1,
            name=f'前缀缓存 · {tier.upper()}（首发 + {warm} 次热请求）',
            doc_ref=f'{label} · {tier.upper()} 前缀缓存与长上下文',
            purpose='首发核对输入量及头中尾口令，保持本侧前缀不变并替换末问。分别核对缓存字段、命中能力及加权命中率。',
        )
        item['rules']['dynamic_anchors'] = True

    add(
        'vlm_multi_image_order',
        '多图顺序 · 交换对照',
        'vlm_multi_image',
        '多模态 VLM',
        '从本地纯色图选取两张，交换传入顺序复测。颜色识别仅作为观察项。',
        steps=2,
        rules={'swap_images': True},
        options=controls,
    )
    add(
        'vlm_interleaved',
        '图文交替输入',
        'vlm_interleaved',
        '多模态 VLM',
        '将文本和图片交替传入同一条消息，观察内容块处理情况。',
        options=controls,
    )
    add(
        'vlm_image_stream',
        '图文流式输出',
        'vlm_image_stream',
        '多模态 VLM',
        '检查传入图片后的流式接收与结束行为。',
        options={**controls, 'stream': True},
        rules={'expected_color': 'green'},
    )
    add(
        'vlm_image_multi_turn',
        '含图片的历史消息回放',
        'vlm_image_multi_turn',
        '多模态 VLM',
        '复制包含首轮图像和回答的历史，再发送文本追问。仅检验含图历史处理。',
        steps=2,
        options=controls,
        rules={'expected_color': 'blue'},
    )
    negative('invalid_image', '图片 Base64 数据损坏', 'image')

    for item in base.values():
        if item['kind'] == 'thinking_disabled':
            item.setdefault('rules', {})['same_prompt'] = True
    return base.values()
