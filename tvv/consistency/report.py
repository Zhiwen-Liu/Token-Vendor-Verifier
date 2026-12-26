"""Offline HTML report from saved evidence. No requests or grading are performed here."""
from collections import Counter
from html import escape
import json
from pathlib import Path

from . import evidence

PROTOCOLS = {'openai': 'Chat Completions', 'anthropic': 'Messages', 'responses': 'Responses'}
LABELS = {'consistent': '一致', 'different': '不一致', 'inconclusive': '无法验证', 'not_run': '未执行',
          'complete': '已采集', 'partial': '部分采集', 'failed': '采集失败', 'observation': '观察项'}
COMPARISON_LABELS = {'consistent': '与 A 一致', 'different': '与 A 不一致', 'inconclusive': '无法验证', 'not_run': '未执行'}
SEVERITY_LABELS = {'A': '严重差异', 'B': '一般差异', 'C': '历史 C 级差异'}
SEVERITY_SHORT = SEVERITY_LABELS
SEVERITY_RANK = {'A': 0, 'B': 1, 'C': 2}
TYPES = {'string': '字符串', 'integer': '整数', 'number': '数值', 'boolean': '布尔值', 'array': '数组',
         'object': '对象', 'missing': '字段缺失', 'null': 'null（空值）', 'missing/null': '缺失或 null',
         'accepted': '接受请求', 'rejected': '拒绝请求', 'json': 'JSON', 'stream': '流式'}


def esc(value): return escape(evidence.scrub(str(value)), quote=True)


def value(value):
    if value is None: return '<span class="muted">null</span>'
    if isinstance(value, str): return esc(TYPES.get(value, value)) or '<span class="muted">空字符串</span>'
    return '<code>'+esc(json.dumps(value, ensure_ascii=False))+'</code>'


def badge(status, labels=LABELS): return '<span class="badge '+esc(status)+'">'+esc(labels.get(status, status))+'</span>'


def severity_badge(sev, *, short=False):
    if sev not in SEVERITY_LABELS:
        return ''
    return '<span class="badge sev-'+sev.lower()+'">'+esc(SEVERITY_SHORT[sev] if short else SEVERITY_LABELS[sev])+'</span>'


def read(directory, name):
    path = Path(directory) / name
    if path.name != name or path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding='utf-8'))
    return value if isinstance(value, dict) else {}


def checks_table(a, b, comparison, paired):
    """Show the raw field values independently of the behavior-level decision."""
    left = {c['id']: c for c in a.get('checks', [])}
    right = {c['id']: c for c in b.get('checks', [])}
    labels = ['字段', *evidence.roles(paired)]
    rows = []
    for key in dict.fromkeys([*left, *right]):
        x, y = left.get(key), right.get(key)
        current = x or y
        cells = [esc(current.get('name') or key) + '<small>' + esc(key) + '</small>']
        for check in [x, y] if paired else [x]:
            cells.append(value(check.get('actual')) if check else '<span class="muted">未采集</span>')
        rows.append('<tr>' + ''.join('<td>' + cell + '</td>' for cell in cells) + '</tr>')
    if not rows:
        return '<p class="muted">尚无字段记录。</p>'
    return ('<div class="table-scroll"><table><thead><tr>' + ''.join('<th>' + h + '</th>' for h in labels)
            + '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table></div>')


def observation_rows(case, a, paired):
    origin = (case.get('comparison') or {}) if paired else a
    return origin.get('observations') or []


def filter_attrs(case, a, paired):
    cmp = case.get('comparison') or {}
    level = cmp.get('severity') if paired and cmp.get('status') == 'different' else ''
    default = (cmp if paired else a).get('is_default')
    return (f'data-severity="{esc(level or "")}" data-default="{int(bool(default))}" '
            f'data-observations="{len(observation_rows(case, a, paired))}"')


def _observed_value(data):
    if isinstance(data, dict) and 'observed' in data:
        return data['observed']
    return data


def _caption(row, *, show_step=True):
    step = row.get('id', '').split('.')[0]
    prefix = '第 ' + step[4:] + ' 步 · ' if show_step and step.startswith('step') and step[4:].isdigit() else ''
    return prefix + (row.get('name') or row.get('id', ''))


def _percent(ratio):
    return f'{ratio:.1%}' if type(ratio) in (int, float) else '未上报'


def _cache_text(raw):
    hits = raw.get('hit_ratios') or []
    warm = hits[1:]
    ratio = raw.get('weighted_hit_ratio')
    weighted = _percent(ratio) if ratio is not None else '无法计算'
    summary = [f'热请求加权命中率 {weighted}',
               f'上报 {raw.get("warm_reported", 0)}/{raw.get("warm_total", len(warm))} 次',
               f'最低 {_percent(raw.get("min_hit_ratio"))}，最高 {_percent(raw.get("max_hit_ratio"))}']
    invalid = raw.get('invalid_steps') or []
    if hits:
        percentages = ['异常' if num in invalid else _percent(item) for num, item in enumerate(hits, 1)]
        summary.append('首次 ' + percentages[0] + '，热请求 ' + ' → '.join(percentages[1:]))
    return ' · '.join(summary)


def _wire_value(raw, key=''):
    if type(raw) is bool:
        return '是' if raw else '否'
    if raw is None:
        return '—'
    if isinstance(raw, dict):
        if 'weighted_hit_ratio' in raw:
            return esc(_cache_text(raw))
        if 'non_negative' in raw and 'type' in raw:
            return ('非负整数' if raw.get('non_negative') else
                    '未返回该字段' if raw['type'] == 'missing' else '计量值无效')
        if 'parsed' in raw and 'is_object' in raw:
            return '合法 JSON 对象' if raw['is_object'] else '非对象' if raw['parsed'] else '解析失败'
        if 'valid' in raw and 'errors' in raw:
            return '符合约束' if raw['valid'] else esc('、'.join(map(str, raw.get('errors') or [])) or '不符合约束')
        if raw.get('kind') == 'tolerance_value':
            return esc(raw['value']) if raw.get('value') is not None else '未上报'
        if all(k in raw for k in ('base', 'with_feature', 'delta')):
            return esc(f"{raw['base']} → {raw['with_feature']}，增量 {raw['delta']}")
        if 'has_trace' in raw:
            return '已触发' if raw['has_trace'] else '未触发'
        if all(k in raw for k in ('field', 'reason', 'target')):
            return esc(f"{raw['field'] or '未指明字段'} · {raw['reason'] or '原因未知'}")
        if key == 'request_id' and 'matched' in raw:
            return '原样回显' if raw['matched'] else '未原样回显'
        if key in ('input_token_slope', 'input_token_stability', 'clear_thinking_effect'):
            return esc(actual_text({'id': key, 'actual': raw}))
    if key == 'anchors' and isinstance(raw, list):
        return '、'.join(('头', '中', '尾')[i] + ('部命中' if v else '部缺失') for i, v in enumerate(raw[:3]))
    if key in ('finish', 'usage_position') and isinstance(raw, str):
        return esc(actual_text({'id': key, 'actual': raw}))
    return value(raw)


def _key_behaviors(behaviors):
    # Keep transport boilerplate in the expandable table, except for discrepancies.
    boilerplate = {'http', 'format', 'id', 'object', 'created', 'model', 'choices', 'content', 'output',
                   'role', 'index', 'content_type', 'complete', 'steps'}
    for row in behaviors:
        key = field_id(row.get('id') or '')
        if row.get('status') == 'observation':
            continue
        if row.get('status') != 'consistent' or (key not in boilerplate and (not key.startswith('usage.') or 'cache' in key)):
            yield row


def _capture_fields(a):
    if not a.get('capture_status'):
        return
    facts = a.get('facts') or {}
    for check in a.get('checks') or []:
        key = check['id']
        fact = facts.get(key, {})
        yield dict(id=key, name=check['name'], reference=fact.get('observed', check.get('actual')),
                   status='consistent', diagnosis=fact.get('uncertain'))


def behavior_table(case, a, paired, b=None):
    """The standalone report and model export use the exact same saved observations."""
    comparison = case.get('comparison') or {}
    behaviors = list(_key_behaviors((comparison.get('behaviors') or []) if paired else _capture_fields(a)))
    multi_step = (any(len((side or {}).get('evidence') or []) > 1 for side in (a, b))
                  or any(row.get('id', '').startswith('step') and not row['id'].startswith('step1.')
                         for row in behaviors))
    parts = []
    if behaviors:
        title = '行为对比' if paired else '采集到的行为'
        headings = ('检查项', '对照 A', '实测 B', '判定') if paired else ('检查项', '实际返回')
        parts.append(f'<section class="wire-behaviors"><h4>{title}</h4><table><thead><tr>')
        parts.extend('<th>' + h + '</th>' for h in headings)
        parts.append('</tr></thead><tbody>')
        for row in behaviors:
            name = esc(_caption(row, show_step=multi_step))
            if row.get('diagnosis'):
                name += '<small>' + esc(row['diagnosis']) + '</small>'
            parts.append(f'<tr><th scope="row">{name}</th>')
            key = field_id(row.get('id') or '')
            sides = [('reference', a), ('candidate', b)] if paired else [('reference', a)]
            for side, record in sides:
                rendered = _wire_value(row.get(side), key)
                if record and key.startswith('usage.'):
                    step = row['id'].split('.')[0][4:]
                    evidence_steps = record.get('evidence') or []
                    if step.isdigit() and 1 <= int(step) <= len(evidence_steps):
                        usage = (evidence_steps[int(step)-1].get('observed') or {}).get('usage')
                        if isinstance(usage, dict) and key[6:] in usage:
                            rendered = value(usage[key[6:]])
                parts.append(f'<td>{rendered}</td>')
            if paired:
                status = row.get('status')
                level = row.get('severity') if status == 'different' else None
                if status == 'consistent' and row.get('mode') in ('observe', 'detail'):
                    status = 'detail'
                label = '仅记录' if status == 'detail' else SEVERITY_LABELS.get(level) or LABELS.get(status, '无法验证')
                parts.append(f'<td data-kind="{esc(level or status)}">{esc(label)}</td>')
            parts.append('</tr>')
        parts.append('</tbody></table></section>')
    if paired and comparison.get('evidence_gaps'):
        explained = {row.get('diagnosis') for row in behaviors}
        gaps = [esc(gap) for gap in comparison['evidence_gaps'] if gap not in explained]
        if gaps:
            parts.append('<p class="wire-reason">缺少验证依据 · ' + '、'.join(gaps) + '</p>')
    observations = observation_rows(case, a, paired)
    if observations:
        parts.append(f'<details class="wire-notes"><summary>观察记录 · {len(observations)} 条</summary><ul>')
        for note in observations:
            parts.append('<li><strong>' + esc(_caption(note)) + '</strong>')
            if note.get('diagnosis'):
                parts.append('　' + esc(note['diagnosis']))
            keys = ['reference', 'candidate'] if paired else ['observed']
            values = [role + '　' + _wire_value(_observed_value(note[k]), field_id(note.get('id') or ''))
                      for role, k in zip(evidence.roles(paired), keys) if k in note]
            if values:
                parts.append('<div>' + '　·　'.join(values) + '</div>')
            parts.append('</li>')
        parts.append('</ul></details>')
    return ''.join(parts)


# Presentation only: describe the saved checks; never run current rules on old evidence.
SCENARIOS = {
    # 智谱基础套件（v7）
    'basic_chat': '发送含 system 与 user 的最小非流式请求，检查响应结构（id/object/created/model/choices）、角色、正文、finish_reason 与 Token 用量。',
    'basic_multi_turn': '在 3 轮 user/assistant/user 消息中放入两个固定标记，检查多轮历史是否按序透传与保留。',
    'stream_basic': '开启 stream=true（不附带额外流式参数），检查 SSE 分块解析、中文/重音字母/日文完整性、finish_reason 与 [DONE] 终止标记。',
    'stream_include_usage': '传入 OpenAI 标准 stream_options={"include_usage":true}，检查流式末尾是否返回有效 usage 用量统计。',
    'param_max_tokens': '设置极小 max_tokens=16 并请求长文本输出，检查 finish_reason 是否为 length 且输出 Token 不超上限（兼容思考模型）。',
    'param_max_completion_tokens': '按新版 OpenAI SDK 规范传 max_completion_tokens=2048（不传 max_tokens），验证参数接受与基础响应兼容。',
    'param_stop': '要求输出 1 到 20 并传入 stop=["15"]（停止词不出现在题干中，避免思考阶段提前触发），检查输出在 15 之前截断。',
    'param_json_object': '声明 response_format={"type":"json_object"}，检查返回正文为严格合法的 JSON 对象且符合预设键与布尔类型。',
    'param_json_schema': '声明 response_format / text.format 为 json_schema（strict=true），检查平台接受情况及必填字段、类型、枚举与 additionalProperties=false 约束。',
    'vlm_image_basic': '通过标准 image_url Data URI 发送内置 256×256 纯红色 PNG，验证 GLM-5.3-Flash / GLM-5.4 等 VLM 的图文输入链路与基础识色。',
    'error_missing_messages': '故意省略必填字段 messages，检查接口是否返回 4xx 拒绝及错误结构，并对照两侧拒绝行为是否一致。',
    'error_invalid_param': '故意传入字符串形式的 max_tokens / max_output_tokens="invalid-integer"，检查接口是否返回 4xx 拒绝及错误结构，并对照两侧拒绝行为。',
    'system_blocks_cache_control': '按 Claude Code 格式发送数组形态 system 块并携带 cache_control={"type":"ephemeral"}，验证兼容并观测缓存用量字段。',
    'thinking_tool_roundtrip': '开启 thinking 并触发 tool_use，第 2 步原样回传含 signature 的 thinking 块、tool_use 与 tool_result，验证 Agent 闭环。',
    'reasoning_effort': '传入 Responses 原生 reasoning={"effort":"low"}，检查参数接受、output 中 reasoning 项观测及最终答案 80。',
    'input_token_repeat_stability': '连续发送 3 次完全相同的请求，检验输入 Token 是否完全恒定（波动为 0），排查多后端混池、动态注入或缓存口径抖动。',
    'input_token_baseline_slope': '分两步发送极短无 system 基线与固定 ~700 token 中英文本，拆解固定截距差与增量斜率，区分隐藏注入、分词器差异与计费倍率放大。',
    'input_token_tool_overhead': '分两步对比无 tools 与带固定 read_slot schema 的输入 Token 增量，识别将 tools 改写为冗长 Prompt 模板或静默丢弃 tools 的行为。',
    'input_token_context_fidelity': '发送含头/中/尾 3 个唯一锚点的 ~3000 token 固定文档，联合检验输入 Token 规模与三段锚点召回，区分静默截断与计费虚报。',
    'prefix_cache_3k': '发送带随机标识的 ~3K token 固定前缀（Anthropic 自动带 cache_control），执行 1 冷写 + 4 热读，验证起缓门槛、字段透传与多副本前缀亲和稳定性。',
    'prefix_cache_16k': '发送带随机标识的 ~16K token 固定前缀，执行 1 冷写 + 2 热读，验证常规多轮与中等 Agent 上下文的缓存命中与路由亲和。',
    'prefix_cache_60k': '发送带随机标识的 ~58K token 固定前缀（64K 安全余量），执行 1 冷写 + 2 热读，验证长上下文 KV 缓存是否稳定命中或发生容量驱逐。',
    'prefix_cache_115k': '发送带随机标识的 ~112K token 固定前缀（128K 安全余量），执行 1 冷写 + 2 热读，探测超长上下文分级 KV 缓存卸载与命中能力。',
    'prefix_cache_probe': '发送带本次随机标识的固定长前缀，连续执行冷写 + 多次不同尾问热读，初步探测前缀缓存命中率、字段上报与多副本路由稳定性。',
    'input_token_image_cost': '分两步对比纯文本与附加内置 256×256 PNG 的输入 Token 增量，识别图片计费口径差异或误将 Base64 当文本计费。',
    'think_tag_literal': '发送要求原样输出 A<think>B</think>C 的非流式请求，检查正文是否完整保留字面量，排查网关/解析器误劫持或剥离 <think> 标签。',
    'think_tag_literal_stream': '以 stream=true 要求原样输出 A<think>B</think>C，排查流式状态机误将正文中的 <think>B</think> 拆入思考流或吞掉前置文本。',
    'zhipu_request_id': '请求体携带智谱官方 request_id 参数，检查接口接受情况，并对比响应体是否回传该 request_id。',
    'zhipu_sampling': '按智谱官方文档传入 do_sample=true 与 temperature=0.2（不与 top_p 同时设置），验证采样控制参数兼容。',
    'zhipu_stream_usage_final': '设置 stream_options.chunk_include_usage=false，检查中间内容分片不带用量、末尾分片带有有效用量。',
    'zhipu_stream_usage_chunks': '设置 stream_options.chunk_include_usage=true，检查各内容分片是否携带有效用量并对照 A/B 行为。',
    'thinking_enabled': '显式传 thinking={"type":"enabled"}，检查 reasoning_content 可见思考、reasoning_tokens 用量字段与最终答案。',
    'thinking_disabled': '显式传 thinking={"type":"disabled"}，检查接口接受/拒绝行为及可见 reasoning_content 是否关闭。',
    'thinking_clear_history': '第 1 步采集本侧真实 reasoning_content，第 2 步以 clear_thinking=false 原样回传 assistant 消息并验证多轮记忆。',
    'thinking_clear_true': '显式传 thinking={"type":"enabled","clear_thinking":true}（GLM-5.3-Flash 默认模式），对比历史 assistant 无/有 ~350 token reasoning_content 时的多轮记忆、当轮思考保留与输入 Token 增量，验证清除式思考是否真正生效。',
    'tool_call_single': '按智谱文档以 tool_choice=auto 触发 read_slot，第 2 步回传本侧真实 tool_call_id 与模拟结果，验证两步闭环。',
    'tool_call_stream': '开启 stream=true 与 tool_stream=true，检查 SSE delta.tool_calls 按 index 拼接出完整函数名、JSON 参数与 ID。',
    'tool_call_stream_finish_chunk': '检查流式工具调用中 finish_reason=tool_calls 所在的 SSE chunk，确认其 delta 不夹带 tool_calls / function 内容。',
    'tool_call_parallel': '要求单轮并行返回 2 个不同 ID 的工具调用，第 2 步分别回传结果并验证准确对应。',
    'tool_call_parallel_stream': '同时开启 stream=true 与 parallel_tool_calls=true，按各自 index 拼接两个工具调用的参数与 ID，验证不混串。',
    'tool_choice_named': '传入 tool_choice={"type":"function","function":{"name":"read_slot"}}，验证强制指定函数调用策略的兼容与执行。',
    'tool_choice_none': '声明 tools 但传 tool_choice="none"，检查接受/拒绝行为及是否确保不触发任何工具调用。',
    'vlm_multi_image_order': '单请求传入纯红与纯蓝两张内置 PNG，检查 VLM 是否按传入顺序识别两张图片。',
    'vlm_image_stream': '以 stream=true 发送内置 256×256 纯绿 PNG，检查多模态流式输出与基础识色。',
    'vlm_image_multi_turn': '第 1 轮发送纯蓝 PNG 识色，第 2 轮不重传图片追问首轮图片颜色，检查多轮带图历史透传。',
    'previous_response_id': '第 1 步显式传 store=true 取得本侧真实 response.id，第 2 步传入合法 previous_response_id 续接上下文，校验 HTTP 200 与记忆（若返回 4xx/501 直接记录为不支持并参与对比）。',
    'web_search': '通过 Responses API 传入 tools=[{"type":"web_search"}] 发起实时新闻检索，检查结构化搜索调用/引用证据与来源链接（不比较实时新闻措辞）。',
    'error_missing_input': '故意省略必填字段 input，检查接口是否返回 4xx 拒绝及错误结构。',
    'deepseek_cache_usage': '检查 DeepSeek 响应 usage 中的 prompt_cache_hit_tokens 与 prompt_cache_miss_tokens 字段是否存在且为非负整数。',
    'deepseek_thinking_off': '显式传 thinking={"type":"disabled"}，检查接口接受情况与可见 reasoning_content 是否关闭。',
    'kimi_temperature': '按 Kimi K3.1 Pro 官方推荐传入 temperature=1.0 与 top_p=0.95，验证参数接受与基础响应正常。',
    'kimi_reasoning_effort': '传入 reasoning_effort="low"，验证 K3.1 Pro 低强度思考参数接受与基础响应正常。',
    'kimi_reasoning_effort_max': '按 Kimi K3.1 Pro 评测默认传 reasoning_effort="max"，检查返回可见思考内容、reasoning_tokens 与正确结论 80。',
    'kimi_reasoning_effort_none': '按 K3.1 Pro 协议传 reasoning_effort="none"，验证关闭思考且不返回可见思考内容。',
    'kimi_stop_not_in_reasoning': '源自 KVV test_stop.py：要求输出 <block>no</block> 并设 stop=["</block>"]，验证停止词仅截断正文为 <block>no，不在思考阶段提前截断。',
    'kimi_tool_choice_required': '源自 KVV test_tool_choice.py：声明 tools 并设 tool_choice="required"，验证强制触发工具调用。',
    'kimi_tool_choice_required_no_tools': '源自 KVV test_tool_choice.py：仅传 tool_choice="required" 而不传 tools，验证返回 HTTP 4xx 拒绝。',
    'kimi_tool_name_128': '源自 KVV test_params.py：传入恰好 128 字符工具名并强制调用，验证网关接受且完整回传工具名。',
    'kimi_dynamic_tools_system': '源自 KVV test_dynamic_tools.py：在 system 消息内通过 messages[].tools 动态声明工具并触发调用。',
    'kimi_tool_schema_nested': '源自 KVV tool_call_json_schema：非流式传入含嵌套对象、枚举与数组的严格工具 Schema，校验 function.arguments 完全合规。',
    'kimi_tool_schema_nested_stream': '源自 KVV tool_call_json_schema：流式 SSE 传入嵌套工具 Schema，校验分片重组后的 function.arguments 严格合规。',
    'kimi_tool_schema_recursive_reject': '源自 KVV go_validator_cases：传入无有限实例的递归 $ref 工具 Schema，验证返回 HTTP 4xx 拒绝。',
    'kimi_toolcall_reject_malformed': '源自 KVV toolcall_reject_cases：历史 assistant.tool_calls 缺失必填 function.name，验证返回 HTTP 4xx 拒绝。',
    'kimi_response_format_nonstrict': '源自 KVV test_response_format.py：传入 response_format.json_schema（strict=false），验证返回合法 JSON 对象。',
    'kimi_response_format_invalid_reject': '源自 KVV test_response_format.py：传入非法 response_format={"type":"invalid_format"}，验证返回 HTTP 4xx 拒绝。',
    'minimax_reasoning_split': '传入 MiniMax OpenAI 兼容参数 reasoning_split=true，验证参数接受与正文输出。',
    'minimax_output_effort': '按 MiniMax Anthropic 兼容文档传入 output_config={"effort":"low"}，验证参数接受与基础响应。',
    # 历史版本兼容说明（仅用于只读展示历史报告）
    'text': '发送简短提示，检查模型的正文、响应字段、结束状态和 Token 用量。',
    'stream': '要求模型流式返回包含中文、重音字母和日文的固定文本，检查文字是否完整、流是否正常结束。',
    'history': '在两轮历史消息中放入不同标记，再要求模型按顺序返回，检查历史消息是否保留。',
    'json': '要求模型返回只有 ok 字段且值为 true 的 JSON 对象，检查是否为合法 JSON、键和值的类型是否正确。',
    'tools': '要求模型调用 read_slot 工具读取 north，检查工具名称、参数和调用 ID。此项不回传工具结果。',
    'tools_stream': '要求模型以流式方式生成 read_slot 的调用参数，检查分片拼接后是否得到正确的 JSON 参数。',
    'tools_roundtrip': '第 1 步取得 read_slot 的真实调用 ID；第 2 步用本侧 ID 回传固定工具结果，检查模型能否正确返回该结果。',
    'parallel_tools': '要求模型用 north、south 两个不同参数分别调用 read_slot，再用各自的调用 ID 回传不同结果，检查是否混淆或遗漏。',
    'parallel_stream': '要求模型流式生成两个工具调用，检查分片归属、参数拼接和调用 ID，确认两个调用没有混串。',
    'invalid_limit': '故意把输出 Token 上限传成字符串，检查接口是否拒绝错误参数，以及两侧的错误返回是否相同。',
    'missing_input': '故意省略 messages 或 input 输入字段，检查接口是否拒绝请求，以及两侧的错误返回是否相同。',
    'ds_cache': '检查响应中的缓存命中与未命中用量字段是否存在、是否为非负整数；此项不判断是否真的命中缓存。',
    'ds_thinking_off': '请求关闭思考，检查接口是否接受，以及响应是否仍包含可见的思考内容。',
    'glm_usage_chunks': '开启分片用量选项，检查每个内容分片是否带有 Token 用量。',
    'glm_usage_final': '关闭分片用量选项，检查中间内容分片不带用量、末尾分片带有用量。',
    'glm_clear_thinking': '携带 clear_thinking 参数发送多轮历史请求，检查是否接受、能否返回历史标记；此项不判断内部思考是否真的被清理。',
}
CHECK_NAMES = {
    'http': 'HTTP 状态', 'handling': '是否接受请求', 'format': '普通 / 流式返回',
    'id': '响应 ID 字段', 'object': '响应类型 object', 'created': '时间戳 created',
    'model': '模型名称字段', 'choices': '结果列表', 'content': '内容列表', 'output': '输出列表',
    'role': '响应角色', 'index': '结果索引', 'content_type': '正文类型',
    'finish': '结束原因', 'tools': '工具名称与参数', 'tool_ids': '工具调用 ID', 'json': 'JSON 输出', 'schema': 'JSON Schema 约束',
    'text': '返回正文', 'result': '工具结果回传', 'visible_reasoning': '可见思考内容',
    'reasoning_tokens': '思考用量 reasoning_tokens', 'no_tool_calls': '禁止触发工具调用',
    'tool_finish_chunk': '流式工具结束块规范', 'web_search_trace': '内置搜索调用 / 引用证据', 'web_search_links': '联网搜索来源链接',
    'final_usage': '流式末尾用量块', 'cache_fields': '缓存用量字段（观测）', 'thinking_signature': '思考块与 signature', 'reasoning_item': '思考输出项（reasoning）',
    'input_token_stability': '重复请求输入 Token 稳定性', 'input_token_slope': '输入 Token 基线与增量斜率',
    'input_token_tool_overhead': '工具定义输入 Token 增量', 'input_token_image_cost': 'VLM 图片输入 Token 增量',
    'prefix_cache_probe': '前缀缓存命中探测', 'clear_thinking_effect': '历史思考清除生效探测',
    'anchors': '长上下文头/中/尾锚点召回', 'long_input_tokens': '长上下文有效输入 Token',
    'think_tag_literal': '特殊标签 <think> 字面透传',
    'usage_position': '流式用量出现位置', 'max_tokens_cap': '输出 Token 上限约束',
    'stop_match': '停止词截断效果', 'stop_content': '停止词仅截断正文（不误截断思考）',
    'tool_name_128': '128 字符超长工具名完整回传', 'tool_schema': '嵌套工具参数 JSON Schema 合规',
    'image_color': '图片主色识别', 'image_order': '多图顺序识别', 'request_id': '请求标识 request_id',
    'steps': '执行步骤', 'complete': '响应完整性', 'error': '错误结构',
    'error.type': '错误类型', 'error.code': '错误码', 'error.param': '错误参数名',
}
TOKEN_NAMES = {'prompt_tokens':'输入 Token', 'input_tokens':'输入 Token', 'completion_tokens':'输出 Token',
               'output_tokens':'输出 Token', 'total_tokens':'总 Token', 'prompt_cache_hit_tokens':'缓存命中 Token',
               'prompt_cache_miss_tokens':'缓存未命中 Token'}


def field_id(id):
    return id.split('.', 1)[1] if id.startswith('step') and '.' in id else id


def check_name(check):
    field = field_id(check['id'])
    if field.startswith('usage.'):
        return TOKEN_NAMES.get(field[6:], field[6:]) + ' 用量'
    return CHECK_NAMES.get(field, check.get('name', field))


def short(text, limit=180):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + '…（完整内容见原始证据）'


def actual_text(check):
    if check is None: return '未采集到此检查项'
    actual, field = check.get('actual'), field_id(check['id'])
    if isinstance(actual,dict) and 'matches' in actual and 'values' in actual:
        if not actual['matches']: return '未返回该字段'
        return '；'.join(json.dumps(v,ensure_ascii=False) if not isinstance(v,str) else v for v in actual['values']) or '空值'
    if isinstance(actual,dict) and 'is_object' in actual:
        return '合法 JSON 对象' if actual['is_object'] else '非对象' if actual.get('parsed') else '解析失败'
    if isinstance(actual,dict) and 'parsed' in actual:
        return json.dumps(actual.get('value'),ensure_ascii=False) if actual['parsed'] else '不是有效 JSON：'+str(actual.get('text',''))
    if isinstance(actual, dict) and 'weighted_hit_ratio' in actual:
        return _cache_text(actual)
    if field == 'text' and type(actual) is bool:
        return '有正文（旧记录仅检查非空）' if actual else '没有正文'
    if actual == '（字段缺失）' or actual == 'missing': return '未返回该字段'
    if actual is None: return 'null（空值）'
    if actual == '': return '空字符串，没有正文' if field in {'text','result'} else '空字符串'
    if field == 'finish':
        return {'stop':'正常结束（stop）','length':'达到输出上限（length）','tool_calls':'请求调用工具（tool_calls）',
                'tool_use':'请求调用工具（tool_use）','end_turn':'本轮结束（end_turn）','stop_sequence':'遇到停止标记（stop_sequence）',
                'completed':'已完成（completed）','string':'字符串（旧记录未比较具体结束原因）'}.get(str(actual), str(actual))
    if field == 'usage_position':
        return {'chunks':'每个内容分片都有用量','final':'仅末尾有用量','other':'未满足要求的分片用量分布'}.get(str(actual), str(actual))
    if field == 'visible_reasoning' and type(actual) is bool: return '仍有可见思考内容' if actual else '未见可见思考内容'
    if field == 'tool_ids' and type(actual) is bool: return 'ID 完整且不重复' if actual else 'ID 缺失或重复'
    if field.startswith('usage.') and actual in ('integer','number','missing/null','null'):
        return {'integer':'已返回整数（旧记录未保存具体数值）','number':'已返回数值（旧记录未保存具体数值）',
                'missing/null':'未返回有效用量（缺失或 null）','null':'null（空值）'}[actual]
    if field == 'tools' and isinstance(actual, list) and all(isinstance(c, dict) for c in actual):
        return '；'.join(str(c.get('name'))+'('+json.dumps(c.get('arguments'),ensure_ascii=False)+')' for c in actual) or '没有工具调用'
    if field == 'input_token_stability' and isinstance(actual, dict) and 'values' in actual:
        return f"{actual['values']}（{'稳定，波动 0' if actual.get('stable') else '波动 ' + str(actual.get('spread'))}）"
    if field == 'input_token_slope' and isinstance(actual, dict) and 't0' in actual:
        return f"基线 {actual['t0']} → 长文本 {actual['t1']}（增量 +{actual['delta']}）"
    if field == 'input_token_tool_overhead' and isinstance(actual, dict) and 'base' in actual:
        with_t = actual.get('with_tools', actual.get('with_feature'))
        delta = actual.get('delta')
        delta_s = f'{delta:+d}' if isinstance(delta, int) else str(delta)
        return f"无 tools {actual['base']} → 带 tools {with_t}（增量 {delta_s}）"
    if field == 'input_token_image_cost' and isinstance(actual, dict) and ('text_only' in actual or 'base' in actual):
        base_v = actual.get('text_only', actual.get('base'))
        with_i = actual.get('with_image', actual.get('with_feature'))
        delta = actual.get('delta')
        delta_s = f'{delta:+d}' if isinstance(delta, int) else str(delta)
        return f"纯文本 {base_v} → 带图 {with_i}（增量 {delta_s}）"
    if field == 'clear_thinking_effect' and isinstance(actual, dict) and 'plain' in actual:
        delta = actual.get('delta')
        delta_s = f'{delta:+d}' if isinstance(delta, int) else str(delta)
        state = '已清除' if actual.get('cleared') else '疑似未清除'
        return f"无历史思考 {actual['plain']} → 带历史思考 {actual.get('with_reasoning')}（增量 {delta_s}，{state}）"
    if field == 'prefix_cache_probe' and isinstance(actual, dict):
        reported = bool(actual.get('reported'))
        warm_hits = int(actual.get('warm_hits') or 0)
        warm_total = int(actual.get('warm_total') or 2)
        lats = actual.get('latencies_ms') or []
        lat_str = '→'.join(f'{v}ms' for v in lats if v is not None)
        if not reported:
            base = '未上报缓存字段（不代表底层未缓存，可结合性能压测 TTFT 确认）'
            return f'{base} · 耗时 {lat_str}' if lat_str else base
        reads = actual.get('cached_tokens') or []
        writes = actual.get('cache_write_tokens') or []
        ins = actual.get('input_tokens') or []
        in_ref = next((v for v in ins[1:] if isinstance(v, int)), ins[0] if ins else None)
        parts = []
        if warm_hits > 0:
            max_c = int(actual.get('max_cached') or 0)
            max_r = actual.get('max_hit_ratio')
            pct = f'（{max_r * 100:.1f}%）' if isinstance(max_r, (int, float)) else ''
            denom = f' / {in_ref}' if isinstance(in_ref, int) else ''
            parts.append(f'命中 {warm_hits}/{warm_total} · 最高 {max_c}{denom}{pct}')
        else:
            parts.append(f'未命中 0/{warm_total}')
        if writes and isinstance(writes[0], int) and writes[0] > 0:
            parts.append(f'冷写 {writes[0]}')
        if actual.get('field'):
            parts.append(f"字段 {actual['field']}")
        parts.append('各步命中 ' + str(['—' if r is None else r for r in reads]))
        if lat_str:
            parts.append(f'耗时 {lat_str}')
        return ' · '.join(parts)
    if field == 'anchors' and isinstance(actual, dict) and 'hits' in actual:
        hits = actual['hits']
        return '；'.join(f"{k}:{'命中' if v else '缺失'}" for k, v in hits.items())
    if field == 'think_tag_literal' and isinstance(actual, dict) and 'detail' in actual:
        return actual['detail']
    if isinstance(actual, str): return TYPES.get(actual, actual)
    return json.dumps(actual, ensure_ascii=False)


def finding_rows(a, b, comparison, paired):
    if not paired:
        return []
    left = {c['id']: c for c in a.get('checks', [])}
    right = {c['id']: c for c in b.get('checks', [])}
    differences = {d['id']: d for d in comparison.get('differences', [])}
    groups = {}
    for id in differences:
        group = id.split('.usage.')[0]+'.usage' if '.usage.' in id else id
        groups.setdefault(group, []).append(id)
    result=[]
    for group, ids in groups.items():
        usage=group.endswith('.usage')
        def side_text(checks, side):
            values=[]
            for id in ids:
                c=checks.get(id)
                # Preserve the original comparison facts when a legacy check is unavailable.
                if c is None and id in differences:
                    fact=differences[id].get(side)
                    if fact is not None: c={'id':id,'actual':fact.get('observed') if isinstance(fact,dict) and 'observed' in fact else fact}
                val=actual_text(c)
                values.append((TOKEN_NAMES.get(field_id(id)[6:],field_id(id)[6:])+'：' if usage else '')+val)
            return '；'.join(values)
        diag = next((differences[id]['diagnosis'] for id in ids if differences[id].get('diagnosis')), None)
        meaning = diag or 'B 的实际返回与 A 基准不同。'
        if usage and not diag: meaning+=' 用量检查关注字段是否有效，不要求两侧 Token 数相等。'
        first=left.get(ids[0]) or right.get(ids[0]) or differences[ids[0]]
        label='Token 用量统计' if usage else check_name(first)
        step=group.split('.')[0]
        if step.startswith('step') and step[4:].isdigit(): label='第 '+step[4:]+' 步 · '+label
        a_text,b_text=side_text(left,'reference'),side_text(right,'candidate')
        summary = label + '：' + (diag or ('A 为' + short(a_text, 100) + '，B 为' + short(b_text, 100))) + '。'
        sevs=[differences[id].get('severity') for id in ids if id in differences and differences[id].get('severity') in SEVERITY_RANK]
        sev=next((lvl for lvl in ('A','B','C') if lvl in sevs), '')
        result.append(dict(label=label,a=a_text,b=b_text,meaning=meaning,summary=summary,
                           kind='different',ids=ids,severity=sev))
    result.sort(key=lambda r: SEVERITY_RANK.get(r['severity'], 9))
    return result


def side_summary(side):
    captured = len(side.get('evidence') or [])
    result = LABELS[case_status({}, side, False)]
    details = side.get('reason') if side.get('capture_status') in ('failed', 'partial') else ''
    return ' · '.join(filter(None, (result, f'留存 {captured} 次请求', details)))


def observation(side):
    checks=side.get('checks',[])
    primary=[c for c in checks if field_id(c['id']) in {'think_tag_literal','clear_thinking_effect','prefix_cache_probe','input_token_stability','input_token_slope','input_token_tool_overhead','input_token_image_cost','anchors','long_input_tokens','result','json','schema','tool_schema','text','tools','tool_name_128','tool_finish_chunk','thinking_signature','reasoning_item','final_usage','cache_fields','web_search_trace','web_search_links','no_tool_calls','visible_reasoning','max_tokens_cap','stop_match','stop_content','image_color','image_order','request_id','usage_position'}]
    if primary:
        c=primary[-1]
        return check_name(c)+'：'+short(actual_text(c))
    declared=[c for c in checks if '.report' in c['id']]
    if declared:
        return '；'.join(check_name(c)+'：'+short(actual_text(c),180) for c in declared[:2])
    evidence=side.get('evidence',[])
    if evidence:
        ev=evidence[-1]; status=ev.get('status')
        return '最后一次请求：HTTP '+str(status) if status is not None else '未收到 HTTP 响应'
    return '尚无已保存的响应。'


def case_explanation(c, a, b, paired):
    comparison=c.get('comparison',{}); status=comparison.get('status')
    findings=finding_rows(a,b,comparison,paired) if paired else []
    details=''.join(f['summary'] for f in findings[:2])+('另有 '+str(len(findings)-2)+' 项，见下方。' if len(findings)>2 else '')
    if not paired: text='任务未执行到此项' if status=='not_run' else side_summary(a)
    elif status=='not_run': text='本次任务尚未执行到这个用例。'
    elif status=='inconclusive': text='无法完成对比：'+comparison.get('reason','至少一侧没有完整结果。')
    elif status=='consistent': text=(comparison.get('reason') if comparison.get('behaviors') else '') or 'B 与 A 的已比较行为一致。'
    elif status=='different':
        sev=comparison.get('severity')
        prefix='B 与 A 的已比较行为不一致（'+SEVERITY_LABELS[sev]+'）。' if sev in SEVERITY_LABELS else 'B 与 A 的已比较行为不一致。'
        text=(comparison.get('reason') or prefix) if comparison.get('behaviors') else prefix+details
    elif findings: text=details
    else: text=comparison.get('reason') or '尚无完整对比结果。'
    return text, findings


def capability(c,a):
    name=(c.get('name') or c['id']).split('] ',1)[-1]
    req=((a.get('evidence') or [{}])[0].get('request') or {})
    ids=[d['id'] for d in c.get('comparison',{}).get('differences',[])]
    if any('.error' in i for i in ids): return '错误响应'
    if any(isinstance(m, dict) and 'tools' in m for m in (req.get('messages') or [])): return '动态工具（messages[].tools）'
    if 'reasoning_effort' in req: return '推理强度（reasoning_effort）'
    if 'thinking' in req:
        t=req.get('thinking')
        return '关闭思考（thinking）' if isinstance(t,dict) and t.get('type')=='disabled' else '开启思考（thinking）'
    for key,label in (('stream_options','流式用量（stream_options）'),('logprobs','logprobs 输出'),('tools','工具调用')):
        if key in req: return label
    if 'usage' in name: return 'usage 字段结构'
    if 'choices' in name: return '响应结构字段'
    return name


def root_causes(rows):
    groups={}
    for number,(c,a,b) in enumerate(rows,1):
        comparison=c.get('comparison',{})
        if comparison.get('status')!='different': continue
        findings=finding_rows(a,b,comparison,True)
        if not findings: continue
        cap=capability(c,a)
        case_sev=comparison.get('severity')
        if case_sev not in SEVERITY_RANK:
            case_sev=next((f['severity'] for f in findings if f.get('severity') in SEVERITY_RANK), 'A')
        group=groups.setdefault(cap,dict(label=cap,fields='',numbers=[],case_sevs=[],sev_counts={'A':0,'B':0,'C':0},severity=case_sev,a=findings[0]['a'],b=findings[0]['b'],_fields=[],summaries=[]))
        group['numbers'].append(number)
        group['case_sevs'].append((number, case_sev))
        group['sev_counts'][case_sev]=group['sev_counts'].get(case_sev,0)+1
        if SEVERITY_RANK.get(case_sev,9) < SEVERITY_RANK.get(group['severity'],9):
            group['severity']=case_sev
            group['a'],group['b']=findings[0]['a'],findings[0]['b']
        group['_fields'].extend(i.split('.',1)[-1] for f in findings for i in f['ids'])
        group['summaries'].extend(f['summary'] for f in findings[:2])
    for g in groups.values():
        g['fields']='、'.join(dict.fromkeys(g.pop('_fields')))
        g['overview']=' '.join(dict.fromkeys(s for s in g.pop('summaries') if s))[:220]
    return sorted(groups.values(),key=lambda g:(SEVERITY_RANK.get(g['severity'],9),-len(g['numbers']),g['label']))


def _saved_targets(report, task, reference):
    if report.get('targets'):
        return report['targets']
    spec = report.get('spec') or {}
    options = spec.get('options') or {}
    live = {**(task.get('object') or {}), 'model': spec.get('model', ''),
            'provider_name': options.get('provider-name', 'unknown'), 'channel': options.get('channel')}
    if report.get('operation') == 'compare':
        baseline = report.get('reference') or reference.get('identity') or {}
        return {'a': baseline, 'b': live}
    return {'a': live, 'b': {**(task.get('target_b') or {}), **(spec.get('target_b') or {})}}


def load_report(directory, task, *, task_folder=None, number=0):
    """Read saved rows only. Historical tasks can also have a task-level reference snapshot."""
    report=read(directory,'summary.json')
    if not report: return {}, {}, []
    spec=report.get('spec') or {}; operation=report.get('operation')
    reference=read(directory,'reference.json')
    if not reference and task_folder is not None and operation == 'compare':
        reference=read(task_folder,'reference.json')
    reference_rows={c['id']:c for c in reference.get('cases',[])}
    targets=_saved_targets(report, task, reference)
    rows=[]
    entries = report.get('cases', [])
    for position, entry in enumerate(entries, 1):
        if number and position != number:
            continue
        stored=read(directory,entry['id']+'.json') or entry
        if operation in {'direct','offline_compare'}:
            a={**(stored.get('platform_a') or {}), **read(directory,entry['id']+'.a.json')}
            b={**(stored.get('platform_b') or {}), **read(directory,entry['id']+'.b.json')}
        else:
            a=stored if operation=='record' else reference_rows.get(entry['id'],{})
            b={} if operation=='record' else stored
        rows.append((entry,a,b))
    existing={entry['id'] for entry in entries}
    position = len(entries)
    for id in spec.get('case_ids',[]):
        if id in existing: continue
        position += 1
        if number and position != number:
            continue
        # A stopped task may have saved an exchange before its case reached the summary.
        a, b = {}, {}
        if operation in {'direct','offline_compare'}:
            a, b = read(directory,id+'.a.json'), read(directory,id+'.b.json')
        elif operation == 'record':
            a = read(directory,id+'.json')
        elif operation == 'compare':
            a, b = reference_rows.get(id,{}), read(directory,id+'.json')
        decision = {'status':'not_run','reason':'任务未执行到此用例','differences':[]}
        if b.get('evidence') or (operation != 'compare' and a.get('evidence')):
            decision.update(status='unknown' if operation == 'record' else 'inconclusive',
                            reason='采集已开始，任务未保存完整判定')
        rows.append(({'id':id,'name':id,'group':'common','protocol':id.split('__')[0] if '__' in id else spec.get('protocol','openai'),
                      'comparison':decision}, a, b))
    return report, targets, rows


def case_status(case, a, paired):
    """A single side's pass/fail verdict is never a verdict on the pair."""
    saved = (case.get('comparison') or {}).get('status')
    if paired:
        return saved if saved in COMPARISON_LABELS else 'inconclusive'
    if saved == 'not_run':
        return saved
    status = a.get('capture_status') or case.get('capture_status')
    if status in ('complete', 'partial', 'failed'):
        return status
    # Older captures store a preset verdict separate from usable evidence.
    if a.get('evidence_complete', a.get('reference_usable', False)):
        return 'complete'
    if any(ev.get('complete') for ev in a.get('evidence') or []):
        return 'partial'
    return 'failed'


def _issue_text(case, a, status):
    comparison = case.get('comparison') or {}
    if status == 'different':
        diffs = comparison.get('differences') or []
        if diffs:
            first = diffs[0]
            label = first.get('diagnosis') or first.get('name') or first.get('id')
            if label:
                return short(label, 80) + (f' 等 {len(diffs)} 项' if len(diffs) > 1 else '')
    if status in ('failed', 'partial'):
        return short(side_summary(a), 80)
    return short(comparison.get('reason') or a.get('reason') or '', 80)


def _case_priority(status, level):
    if status in ('different', 'failed'):
        return SEVERITY_RANK.get(level, 3)
    if status in ('inconclusive', 'partial'):
        return 4
    return 5 if status == 'not_run' else 6


def conclusion_text(case, explanation):
    """Name the affected fields alongside the saved counts. Never re-grade the report."""
    comparison = case.get('comparison') or {}
    if comparison.get('status') != 'different' or not comparison.get('behaviors'):
        return explanation
    changed = sorted((r for r in comparison['behaviors'] if r.get('status') == 'different'),
                     key=lambda r: SEVERITY_RANK.get(r.get('severity'), 3))
    names = list(dict.fromkeys(row['name'] for row in changed if row.get('name')))
    if not names:
        return explanation
    focus = '、'.join(names[:3]) + (f' 等 {len(names)} 个检查项' if len(names) > 3 else '')
    return focus + ' · ' + explanation


def case_browser(rows, paired):
    """Screen navigation only. Keep the actual articles in their original order."""
    items = []
    for number, (case, a, _) in enumerate(rows, 1):
        status = case_status(case, a, paired)
        level = (case.get('comparison') or {}).get('severity') if status == 'different' else None
        name = (case.get('name') or case['id']).split('] ', 1)[-1]
        proto = case.get('protocol') or case['id'].split('__')[0]
        result = SEVERITY_LABELS.get(level) or LABELS[status]
        items.append((_case_priority(status, level), number, name, PROTOCOLS.get(proto, proto),
                      level or status, result))
    items.sort()
    parts = ['<section class="wire-toolbar wire-screen">'
             '<input id="search" type="search" placeholder="搜索编号、用例、行为或差异" aria-label="搜索用例">'
             '<select id="status" aria-label="按结果筛选"><option value="">全部结果</option>']
    choices = ['consistent', 'different', 'A', 'B', 'inconclusive', 'default'] if paired else ['complete', 'partial', 'failed']
    choices.extend(key for key in ('C', 'not_run') if any(row[4] == key for row in items))
    choices.append('observation')
    labels = {**LABELS, **SEVERITY_LABELS, 'default':'默认行为差异', 'observation':'含观察记录'}
    for option in choices:
        parts.append(f'<option value="{option}">{labels[option]}</option>')
    parts.append('</select><select id="group" aria-label="按能力筛选"><option value="">全部能力</option>'
                 '<option value="common">基础能力</option><option value="special">厂商专属</option>'
                 '<option value="advanced">进阶能力</option></select><span id="visible-count" aria-live="polite"></span>'
                 '</section><div class="wire-layout"><nav class="wire-directory wire-screen" aria-label="用例目录">'
                 '<div class="wire-directory-head"><strong>用例目录</strong>'
                 '<button type="button" data-wire-move="prev">上一项</button>'
                 '<button type="button" data-wire-move="next">下一项</button></div>'
                 '<select class="wire-mobile-case" aria-label="选择用例"></select><div class="wire-entries">')
    for _, number, name, protocol, kind, result in items:
        parts.append(f'<a data-wire-jump href="#case-{number:03}" data-wire-kind="{esc(kind)}">'
                     f'<span class="wire-idx">#{number:02}</span><strong>{esc(name)}</strong>'
                     f'<span class="wire-entry-meta">{esc(protocol)}<b>{esc(result)}</b></span></a>')
    parts.append('</div></nav><section class="case-list">')
    return ''.join(parts)


CASE_BROWSER_END = '</section></div><p id="empty" hidden class="empty">没有匹配的用例。</p>'


def case_attrs(number, case, a, paired, explanation, findings):
    status = case_status(case, a, paired)
    name = (case.get('name') or case['id']).split('] ', 1)[-1]
    comparison = case.get('comparison') or {}
    proto = case.get('protocol') or case['id'].split('__')[0]
    group = case.get('group') or 'common'
    behaviors = (comparison.get('behaviors') if paired else a.get('checks')) or []
    keywords = ' '.join([
        f'#{number:02}', case['id'], name, _purpose(case), PROTOCOLS.get(proto, proto),
        {'special':'厂商专属', 'advanced':'进阶能力'}.get(group, '基础能力'),
        '默认行为' if (comparison if paired else a).get('is_default') else '',
        LABELS[status], SEVERITY_LABELS.get(comparison.get('severity'), ''), explanation,
        *(_caption(n) for n in observation_rows(case, a, paired)), *(_caption(n) for n in behaviors),
        *(str(n['diagnosis']) for n in behaviors if n.get('diagnosis')),
        _issue_text(case, a, status) if status == 'different' else '',
        *(f['label']+' '+f['a']+' '+f['b'] for f in findings)
    ]).lower()
    return (f'data-wire-case="{esc(case["id"])}" data-wire-title="{esc(name)}" '
            f'data-status="{esc(status)}" {filter_attrs(case, a, paired)} '
            f'data-group="{esc(group)}" data-search="{esc(keywords)}"')


def _purpose(case):
    return case.get('purpose') or SCENARIOS.get(case['id'].split('__')[-1], '按当次用例要求检查响应。')


def case_purpose(c, a, b):
    parts = ['<details class="test-purpose"><summary>测了什么</summary><p>' + esc(_purpose(c)) + '</p>']
    if c.get('doc_ref'):
        parts.append('<p class="scope">'+esc((c.get('category','')+' · ' if c.get('category') else '')+'官方依据：'+c['doc_ref'])+'</p>')
    elif c.get('source_row'):
        source='DeepSeek 报告' if c.get('source_profile')=='deepseek_flash' else 'GLM 报告'
        parts.append('<p class="scope">'+source+'第 '+esc(c['source_row'])+' 项 · '+esc(c.get('category',''))+'</p>')
    for note in c.get('notes',[]): parts.append('<p class="scope">'+esc(note)+'</p>')
    for side, case in (('A', a), ('B', b)):
        origin = case.get('source') or {}
        details = ' · '.join(evidence.public_url(origin[k]) if k == 'url' else str(origin[k]) for k in ('provider_name','model','channel','url','task_id') if origin.get(k))
        if details:
            parts.append('<p class="scope">' + side + ' 原始来源 · ' + esc(details) + '</p>')
    return ''.join(parts) + '</details>'


def case_overview(rows, paired):
    """Index saved issues by severity while keeping the original case numbers."""
    good, bad, unknown = ('consistent', 'different', 'inconclusive') if paired else ('complete', 'failed', 'partial')
    labels = LABELS
    counts = Counter()
    issues = []
    first = {}
    for number, (case, a, _) in enumerate(rows, 1):
        status = case_status(case, a, paired)
        counts[status] += 1
        first.setdefault(status, number)
        notes = observation_rows(case, a, paired)
        if notes:
            counts['observation'] += 1
            counts['records'] += len(notes)
            first.setdefault('observation', number)
        if status == good:
            continue
        comparison = case.get('comparison') or {}
        severity = comparison.get('severity') if status == 'different' else None
        if severity in SEVERITY_LABELS:
            counts[severity] += 1
            first.setdefault(severity, number)
        if status == 'different' and comparison.get('is_default'):
            counts['default'] += 1
            first.setdefault('default', number)
        priority = _case_priority(status, severity)
        name = (case.get('name') or case['id']).split('] ', 1)[-1]
        protocol = case.get('protocol') or case['id'].split('__')[0]
        reason = _issue_text(case, a, status)
        result = SEVERITY_LABELS.get(severity) or labels.get(status, status)
        link = (f'<a class="wire-issue-link" data-wire-jump href="#case-{number:03}" data-wire-kind="{esc(severity or status)}">'
                f'<span class="wire-idx">#{number:02}</span><span class="wire-index-name">{esc(name)}'
                f'<small>{esc(PROTOCOLS.get(protocol, protocol))}</small></span>'
                f'<span class="wire-index-result">{esc(result)}</span>'
                f'<span class="wire-index-reason">{esc(reason)}</span><span class="wire-go">查看 ↗</span></a>')
        issues.append((priority, number, status, link))

    issues.sort()
    # Follow the index order, including when the first critical issue was run last.
    attention = [n for _, n, status, _ in issues if status == bad]
    parts = ['<section id="wire-overview" tabindex="-1" aria-label="用例总览">',
             '<div class="wire-nav-heading"><strong>用例总览</strong>'
             '<span class="wire-screen">点击统计项筛选明细</span>']
    if attention:
        first[bad] = attention[0]
        parts.append(f'<a class="wire-screen" data-wire-jump href="#case-{first[bad]:03}">定位首个{labels[bad]} ↓</a>')
    parts.append('</div><div class="wire-counts">')

    def counter(key, label):
        count = counts[key] if key else len(rows)
        body = f'<span>{label}</span><strong>{count}</strong>'
        if not count:
            return f'<span class="wire-count wire-zero">{body}</span>'
        action = '查看全部用例' if not key else '只看' + label
        return (f'<a class="wire-count" data-wire-filter="{key}" href="#case-{first.get(key, 1):03}" '
                f'aria-label="{action}，{count} 项" aria-current="{str(not key).lower()}">{body}</a>')

    states = ['', good, 'A', 'B', unknown] if paired else ['', good, unknown, bad]
    for key in states:
        parts.append(counter(key, SEVERITY_LABELS.get(key) or labels.get(key, '全部用例')))
    parts.append('</div><div class="wire-quick">')
    if paired:
        parts.append(counter('different', '不一致'))
        if counts['C']:
            parts.append(counter('C', SEVERITY_LABELS['C']))
        parts.append(counter('default', '默认行为差异'))
    if counts['not_run']:
        parts.append(counter('not_run', labels['not_run']))
    if counts['observation']:
        parts.append(counter('observation', '含观察记录的用例'))
        parts.append(f'<span class="wire-legend">共 {counts["records"]} 条观察记录，单独统计</span>')
    parts.append('</div>')
    if issues:
        parts.append('<div class="wire-index" role="region" aria-label="待核对用例，点击跳转明细">')
        parts.extend(link for _, _, _, link in issues)
        parts.append('</div>')
    parts.append('</section>')
    return ''.join(parts), _case_navigation(len(rows), attention, labels[bad])


def _case_navigation(total, numbers, label):
    """Produce stable links for both the task report and the embedded export."""
    previous = dict(zip(numbers[1:], numbers))
    following = dict(zip(numbers, numbers[1:]))
    for i in range(1, total + 1):
        links = ['<a data-wire-jump href="#wire-overview">↑ 返回总览</a>']
        if i in previous:
            links.append(f'<a data-wire-jump href="#case-{previous[i]:03}">上一项{label}</a>')
        if i in following:
            links.append(f'<a data-wire-jump href="#case-{following[i]:03}">下一项{label}</a>')
        yield '<nav class="wire-nav wire-screen">' + ''.join(links) + '</nav>'


def case_body(c, a, b, paired, explanation, findings, *, defer_raw=False):
    s = case_status(c, a, paired)
    bad = s != ('consistent' if paired else 'complete')
    comparison = c.get('comparison', {})
    sev = comparison.get('severity') if paired and s == 'different' and comparison.get('severity') in SEVERITY_RANK else ''
    parts = []
    parts.append(case_purpose(c, a, b))
    concl_cls='case-conclusion'+(' has-issues' if bad else '')+(' sev-'+sev.lower() if sev else '')
    parts.append('<div class="'+concl_cls+'"><span class="section-label">'+('对比结论' if paired else '采集状态')+'</span><p>'+esc(conclusion_text(c, explanation))+'</p></div>')
    parts.append(behavior_table(c, a, paired, b))
    if findings and not comparison.get('behaviors'):
        parts.append('<div class="findings"><h4>B 与 A 的具体差异</h4>')
        for f in findings:
            f_sev=f.get('severity') or ''
            parts.append('<section class="finding-row'+(' sev-'+f_sev.lower() if f_sev else '')+'"><h5 class="finding-title"><span>'+esc(f['label'])+'</span>'+(severity_badge(f_sev, short=True) if paired and f_sev else '')+'</h5><div class="finding-values"><div><span>平台 A 实际</span><p>'+esc(short(f['a'],400))+'</p></div>')
            if paired: parts.append('<div><span>平台 B 实际</span><p>'+esc(short(f['b'],400))+'</p></div>')
            parts.append('</div><p class="finding-meaning">'+esc(f['meaning'])+'</p></section>')
        parts.append('</div>')
    parts.append(evidence.render_steps(a,b,paired,status=s,findings=findings,show_differences=False, defer_raw=defer_raw))
    check_count=len(set(check['id'] for side in (a,b) for check in side.get('checks',[])))
    parts.append('<details class="all-checks"><summary>查看全部 '+str(check_count)+' 项字段明细</summary>')
    parts.append('<div class="side-results">')
    for side,label,letter in [(a,'平台 A','a')]+([(b,'平台 B','b')] if paired else []):
        parts.append('<section class="side-result"><div class="side-result-heading"><span class="letter '+letter+'">'+letter.upper()+'</span><strong>'+label+' 实际结果</strong>'+'</div><p>'+esc(observation(side))+'</p>')
        detail=('与相同请求的其他检查项共用本次采集结果。' if side.get('reused_from') else '已保存 '+str(len(side.get('evidence',[])))+' 次请求的响应。') if paired else side_summary(side)
        if side.get('continuation_note'): detail+=' '+side['continuation_note']
        parts.append('<p class="observation">'+esc(detail)+'</p></section>')
    parts.append('</div>'+checks_table(a,b,comparison,paired)+'</details>')
    return ''.join(parts)


def render(directory, task, *, online=''):
    report, targets, rows = load_report(directory, task)
    if not report: return '<!doctype html><meta charset="utf-8"><p>报告尚未生成。</p>'
    spec=report.get('spec') or {}; operation=report.get('operation'); paired=operation!='record'
    counts = Counter(case_status(c, a, paired) for c, a, _ in rows)
    title='接口一致性离线对比报告' if operation=='offline_compare' else ('接口一致性测试报告' if paired else '接口存档采集报告')
    causes=root_causes(rows) if paired else []
    a_name=(targets.get('a') or {}).get('provider_name') or (targets.get('a') or {}).get('name') or ''
    b_name=(targets.get('b') or {}).get('provider_name') or (targets.get('b') or {}).get('name') or ''
    model_tag=(targets.get('a') or {}).get('model') or spec.get('model') or ''
    doc_title='_'.join(p for p in [title, model_tag, (a_name+'_vs_'+b_name) if paired and a_name and b_name else a_name, task['id'][:8]] if p).replace('/', '-').replace(' ', '')
    version = f' data-wire-version="{esc(online)}"' if online else ''
    parts=['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(doc_title)+'</title><style>',Path(__file__).with_name('report.css').read_text(),'</style></head><body><main id="report" data-wire-report'+version+'>']
    op_pill = ''
    if operation == 'offline_compare':
        op_pill = ' · 离线对比（0 请求）'
    elif operation == 'compare':
        op_pill = ' · 对比存档基准'
    elif operation == 'record':
        op_pill = ' · 存档采集'
    parts.append('<header class="hero compact"><div class="hero-top"><div class="hero-title"><h1>'+title+'</h1><span class="run-meta">任务 '+esc(task['id'][:8])+' · <time>'+esc(report.get('created',''))+'</time>'+esc(op_pill)+'</span></div><div class="hero-actions">'+
                 '<button type="button" id="retest-task" hidden class="export-html-btn">发起复测</button>'
                 '<button type="button" id="save-archive" hidden class="export-html-btn">存入接口存档</button>'
                 '<select id="qa-task-export" hidden class="export-html-btn" aria-label="导出本任务">'
                 '<option disabled selected value="">导出本任务</option>'
                 '<option value="html">HTML 完整报告</option><option value="xlsx">Excel 完整数据</option>'
                 '<option value="print">打印全部 / 保存为 PDF</option></select>'
                 '<button type="button" id="print-report" hidden class="export-html-btn">打印全部 / 保存为 PDF</button>'
                 '<button type="button" id="export-html" class="export-html-btn">导出 HTML</button></div></div>')
    parts.append('<div class="targets-compact">')
    for side,label in [('a','基准'),('b','对比')] if paired else [('a','采集对象')]:
        t=targets.get(side,{})
        obj_name=t.get('name') or t.get('object_name') or ''
        if operation == 'compare':
            ch = t.get('channel') or ((spec.get('options') or {}).get('channel') if side == 'b' else '') or ''
        else:
            ch = t.get('channel') or ((spec.get('options') or {}).get('channel') if side == 'a' else (spec.get('target_b') or {}).get('channel')) or ''
        ch_tag=('<span class="target-role">渠道 '+esc(ch)+'</span>') if ch else ''
        src_tag=''
        cap_raw = t.get('captured_at') or t.get('created') or ''
        cap_date = cap_raw[:10] if isinstance(cap_raw, str) and len(cap_raw) >= 10 else ''
        if (operation == 'compare' and side == 'a') or operation == 'offline_compare':
            arc_name = t.get('archive_name') or ''
            src_text = ('存档 ' + arc_name if arc_name else '存档基准') + (' · ' + cap_date if cap_date else '')
            src_tag = '<span class="target-role">' + esc(src_text) + '</span>'
            age_d = t.get('max_age_days')
            if isinstance(age_d, int) and age_d >= 30:
                src_tag += '<span class="target-role" style="background:#fff3df;color:#805718">采于 '+str(age_d)+' 天前</span>'
        elif operation == 'compare' and side == 'b':
            src_tag = '<span class="target-role">本次实时实测</span>'
        parts.append('<div class="target-compact"><span class="letter '+side+'">'+side.upper()+'</span><div class="target-info"><div class="target-main"><strong>'+esc(t.get('provider_name') or 'unknown')+'</strong><span class="target-model">'+esc(t.get('model',''))+'</span>'+ch_tag+src_tag+'<span class="target-role">'+label+'</span></div><div class="target-sub">'+(esc(obj_name)+' · ' if obj_name else '')+'<span class="endpoint">'+esc(evidence.public_url(t.get('url')))+'</span></div></div></div>')
    parts.append('</div>')
    parts.append('</header>')
    overview, nav = case_overview(rows, paired)
    parts.append(overview)
    if causes:
        tier_meta = [
            ('A', '严重差异', '严重差异', '影响接口能力、参数控制或计量可信度', False),
            ('B', '一般差异', '一般差异', '处理细节、字段或计量存在差异', False),
            ('C', '历史 C 级差异', '历史 C 级', '保留任务执行时的判定', True),
        ]
        by_tier={'A':[],'B':[],'C':[]}
        for g in causes:
            by_tier.setdefault(g.get('severity','A'),[]).append(g)
        parts.append('<details class="report-summary" id="blockers"><summary class="blockers-head"><strong>查看按能力归并的差异</strong><span class="scope">共 '+str(counts['different'])+' 个不一致用例 · '+str(len(causes))+' 项能力 · 点击编号跳转用例</span></summary>')
        card_idx=0
        for lvl,tier_title,badge_text,tier_desc,collapsed in tier_meta:
            items=by_tier.get(lvl) or []
            if not items: continue
            tier_cases=sum(len(g['numbers']) for g in items)
            cards_html=[]
            for g in items:
                case_links=' '.join('<a class="blocker-case sev-'+csev.lower()+'" href="#case-'+str(n).zfill(3)+'">#'+str(n).zfill(2)+'</a>' for n,csev in g['case_sevs'])
                cards_html.append('<div class="blocker-card sev-'+lvl.lower()+'" data-blocker="'+str(card_idx)+'" data-severity="'+lvl+'">'
                    +'<div class="blocker-heading"><div class="blocker-title"><strong>'+esc(g['label'])+'</strong><span class="badge sev-'+lvl.lower()+'">'+badge_text+'</span></div><span class="blocker-count">'+str(len(g['numbers']))+' 个用例</span></div>'
                    +'<p class="blocker-overview">'+esc(g['overview'])+'</p>'
                    +'<div class="blocker-ab"><div><span class="letter a">A</span> '+esc(short(g['a'],120))+'</div><div><span class="letter b">B</span> '+esc(short(g['b'],120))+'</div></div>'
                    +'<div class="blocker-cases">'+case_links+'</div>'
                    +'</div>')
                card_idx+=1
            if collapsed:
                parts.append('<details class="blocker-tier tier-c"><summary class="tier-head sev-c"><strong>'+tier_title+'</strong><span class="tier-count">'+str(len(items))+' 项能力 · '+str(tier_cases)+' 个用例</span><span class="tier-desc">'+tier_desc+'（点击展开）</span></summary><div class="blocker-list">'+''.join(cards_html)+'</div></details>')
            else:
                parts.append('<div class="blocker-tier tier-'+lvl.lower()+'"><div class="tier-head sev-'+lvl.lower()+'"><strong>'+tier_title+'</strong><span class="tier-count">'+str(len(items))+' 项能力 · '+str(tier_cases)+' 个用例</span><span class="tier-desc">'+tier_desc+'</span></div><div class="blocker-list">'+''.join(cards_html)+'</div></div>')
        parts.append('</details>')
    if operation == 'offline_compare':
        parts.append('<p class="notice">本次为 0 请求离线对比：直接基于两侧已存档证据按当前对比规则生成结论，不向模型发起任何网络请求。</p>')
    elif operation == 'compare':
        ref_ident = report.get('reference') or targets.get('a') or {}
        ref_label = ref_ident.get('archive_name') or ref_ident.get('provider_name') or '基准存档'
        ref_date = str(ref_ident.get('captured_at') or ref_ident.get('created') or '')[:10]
        parts.append('<p class="notice">本次以接口存档「'+esc(ref_label)+'」'+(('（采集于 '+esc(ref_date)+'）') if ref_date else '')+'为基准 A，仅实时请求平台 B，已固化当次基准快照以确保历史报告可复现。</p>')
    elif operation == 'record':
        parts.append('<p class="notice">本次为单平台接口存档采集，用于记录该平台各用例的真实行为与原始证据，可供后续对比存档与离线互比复用。</p>')
    parts.append(case_browser(rows, paired))
    for number,(c,a,b) in enumerate(rows,1):
        s=case_status(c,a,paired)
        comparison=c.get('comparison',{}); proto=c.get('protocol') or spec.get('protocol','openai')
        sev=comparison.get('severity') if (paired and s=='different' and comparison.get('severity') in SEVERITY_RANK) else ''
        name=(c.get('name') or c['id']).split('] ',1)[-1]; group={'special':'厂商专属','advanced':'进阶能力'}.get(c.get('group'),'基础能力')
        explanation,findings=case_explanation(c,a,b,paired)
        notes = observation_rows(c, a, paired)
        result_badge = severity_badge(sev) if sev else badge(s, COMPARISON_LABELS if paired else LABELS)
        additional = f'<span class="badge observation">观察 {len(notes)} 条</span>' if notes else ''
        outcome_badge = '<div class="case-badges">' + result_badge + additional + '</div>'
        if (comparison if paired else a).get('is_default'):
            group += ' · 默认行为'
        attrs = case_attrs(number, c, a, paired, explanation, findings)
        parts.append(f'<article class="case" id="case-{number:03}" tabindex="-1" {attrs}><header class="case-header"><div class="case-heading"><div class="case-tags">'+esc(group)+' · '+esc(PROTOCOLS.get(proto,proto))+'</div><h3><span class="case-number">'+str(number).zfill(2)+'</span>'+esc(name)+'</h3></div>'+outcome_badge+'</header>'+next(nav)+'<div class="case-body">')
        if online and number != 1:
            parts.append('<p class="wire-wait" role="status">正在加载用例详情…</p>')
        else:
            parts.append(case_body(c, a, b, paired, explanation, findings, defer_raw=bool(online)))
        parts.append('</div></article>')
    if online:
        parts.append('<script>' + Path(__file__).with_name('online.js').read_text() + '</script>')
    parts.append(CASE_BROWSER_END + '<footer>仅说明本次用例覆盖的行为。单次测试不代表全部能力或长期稳定性。报告根据已保存的检查和证据生成，查看不会调用模型，也不会修改历史结果。</footer></main><button type="button" id="back-to-top" class="back-top" hidden title="返回顶部" aria-label="返回顶部">↑</button>'+evidence.assets()+evidence.print_assets()+'<script>'+Path(__file__).with_name('report.js').read_text()+'</script></body></html>')
    return ''.join(parts)
