"""Vendor-organized, protocol-grouped interface test suites backed by official API docs."""
from copy import deepcopy
import hashlib
import json
import re
import threading

from . import VERSION
from .behavior_cases import behavior_suite

PROTOCOLS = {'openai': 'Chat Completions', 'anthropic': 'Messages', 'responses': 'Responses'}
DEFAULTS = {'timeout': 300, 'repeats': 1, 'parallel': 1, 'retries': 0}
DEFAULT_PROFILE = 'zhipu'

PROFILES = {
    'zhipu': {
        'name': '智谱（GLM）',
        'basis': '按协议对照默认行为、显式参数与原厂实测。智谱专属 request_id、采样控制、分块用量、历史思考清理和流式工具参数。',
        'protocol_hints': {
            'openai': '官方基址：https://open.bigmodel.cn/api/paas/v4',
            'anthropic': '官方基址：https://open.bigmodel.cn/api/anthropic/v1',
            'responses': '官方基址：https://open.bigmodel.cn/api/v1',
        },
    },
    'deepseek': {
        'name': 'DeepSeek',
        'basis': '按协议对照默认行为、显式参数与原厂实测。DeepSeek 专属缓存命中与未命中字段、思考开关。',
        'protocol_hints': {
            'openai': '官方基址：https://api.deepseek.com/v1',
            'anthropic': '官方基址：https://api.deepseek.com/anthropic/v1',
            'responses': '官方基址：https://api.deepseek.com/v1',
        },
    },
    'kimi': {
        'name': 'Kimi（Moonshot）',
        'basis': '按协议对照默认行为、显式参数与原厂实测。Kimi 专属 reasoning_effort、停止词隔离、动态工具、复杂工具 Schema 和格式参数。',
        'protocol_hints': {
            'openai': '官方基址：https://api.moonshot.cn/v1 或 https://api.moonshot.ai/v1',
            'anthropic': '官方基址：https://api.moonshot.ai/anthropic/v1',
            'responses': '聚合网关或兼容 Responses 端点时勾选',
        },
    },
    'minimax': {
        'name': 'MiniMax',
        'basis': '按协议对照默认行为、显式参数与原厂实测。MiniMax 专属 reasoning_split、output_config.effort。',
        'protocol_hints': {
            'openai': '官方基址：https://api.minimaxi.com/v1',
            'anthropic': '官方基址：https://api.minimaxi.com/anthropic/v1',
            'responses': '聚合网关或兼容 Responses 端点时勾选',
        },
    },
}


def case(id, name, purpose, kind, *, category, doc_ref, group='common', protocol='openai', steps=1, **extra):
    return dict(id=id, name=name, purpose=purpose, kind=kind, category=category, doc_ref=doc_ref,
                group=group, protocol=protocol, steps=steps, **extra)


def _openai_base(*, doc_prefix='OpenAI Chat Completions'):
    return [
        case(
            'basic_chat', '非流式基础对话',
            '发送含 system/user 的最小非流式请求，校验响应结构、角色、正文、finish_reason 与 usage 字段。',
            'basic_chat', category='基础对话',
            doc_ref=f'{doc_prefix} · 基础请求与响应',
            overrides={'stream': False, 'max_tokens': 2048},
        ),
        case(
            'basic_multi_turn', '多轮上下文记忆',
            '发送 3 轮 user/assistant/user 消息，验证多轮历史顺序透传与上下文保留。',
            'history', category='基础对话',
            doc_ref=f'{doc_prefix} · messages 多轮对话历史',
            overrides={'stream': False, 'max_tokens': 2048},
        ),
        case(
            'stream_basic', '标准流式输出与 UTF-8 完整性',
            '开启 stream=true（不附加额外流式选项），检查 SSE 解析、中英日字符完整性与 [DONE] 结束标记。',
            'stream', category='流式传输',
            doc_ref=f'{doc_prefix} · stream 流式传输',
            overrides={'stream': True, 'max_tokens': 2048},
        ),
        case(
            'stream_include_usage', '标准流式用量开关（stream_options.include_usage=true）',
            '传入 OpenAI 标准 stream_options={"include_usage":true}，校验流式末尾返回有效 usage 统计。',
            'stream_usage', category='流式传输',
            doc_ref='OpenAI Chat Completions · stream_options.include_usage=true',
            overrides={'stream': True, 'max_tokens': 2048, 'stream_options': {'include_usage': True}},
            rules={'require_final_usage': True},
        ),
        case(
            'param_max_tokens', 'max_tokens 截断行为',
            '设置极小 max_tokens=16 并要求长文本输出，检查 finish_reason=length 与输出 Token 不超上限（兼容思考模型）。',
            'max_tokens_limit', category='生成参数',
            doc_ref=f'{doc_prefix} · max_tokens 与 finish_reason=length',
            overrides={'stream': False, 'max_tokens': 16},
            rules={'max_tokens_cap': 16},
        ),
        case(
            'param_max_completion_tokens', '新版输出上限参数（max_completion_tokens）',
            '按新版 OpenAI SDK 规范传 max_completion_tokens=2048（不传 max_tokens），验证参数接受与基础响应兼容。',
            'basic_chat', category='生成参数',
            doc_ref='OpenAI Chat Completions · max_completion_tokens 参数兼容',
            overrides={'stream': False, 'max_completion_tokens': 2048},
        ),
        case(
            'param_stop', 'stop 停止词截断',
            '要求输出 1 到 20 并传入 stop=["15"]（停止词不出现在题干中，避免思考阶段提前触发），检查输出在 15 之前截断。',
            'stop_sequence', category='生成参数',
            doc_ref=f'{doc_prefix} · stop 停止词参数',
            overrides={'stream': False, 'max_tokens': 2048, 'stop': ['15']},
            rules={'stop_prefix': '10', 'stop_marker': '15', 'stop_after': '20'},
        ),
        case(
            'param_json_object', 'JSON 模式（response_format: json_object）',
            '声明 response_format={"type":"json_object"}，校验返回正文为合法 JSON 对象且符合预设键类型。',
            'json', category='生成参数',
            doc_ref=f'{doc_prefix} · response_format=json_object',
            overrides={'stream': False, 'max_tokens': 2048, 'response_format': {'type': 'json_object'}},
        ),
        case(
            'param_json_schema', 'JSON Schema 模式（response_format: json_schema）',
            '声明 response_format={"type":"json_schema","json_schema":{...,"strict":true}}，校验接受情况及必填字段、类型、枚举与 additionalProperties 约束。',
            'json_schema', category='生成参数',
            doc_ref='OpenAI Chat Completions · response_format=json_schema',
            overrides={
                'stream': False,
                'max_tokens': 2048,
                'response_format': {
                    'type': 'json_schema',
                    'json_schema': {
                        'name': 'person_info',
                        'strict': True,
                        'schema': {
                            'type': 'object',
                            'properties': {
                                'name': {'type': 'string'},
                                'age': {'type': 'integer'},
                                'status': {'type': 'string', 'enum': ['active', 'inactive']},
                            },
                            'required': ['name', 'age', 'status'],
                            'additionalProperties': False,
                        },
                    },
                },
            },
            rules={'expected_json': {'name': 'Tom', 'age': 30, 'status': 'active'}},
        ),
        case(
            'error_missing_messages', '缺少必填字段 messages',
            '故意省略必填的 messages 字段，验证 4xx 拒绝行为及错误体结构。',
            'missing_input', category='错误处理',
            doc_ref=f'{doc_prefix} · 4xx 参数校验错误',
        ),
        case(
            'error_invalid_param', '非法参数类型（max_tokens 为字符串）',
            '故意传入字符串形式的 max_tokens="invalid-integer"，验证 4xx 拒绝行为与错误体结构。',
            'invalid_limit', category='错误处理',
            doc_ref=f'{doc_prefix} · 4xx 参数类型错误',
            overrides={'max_tokens': 'invalid-integer'},
        ),
    ]


def _openai_tools(*, tool_stream=False, doc_prefix='OpenAI Chat Completions'):
    stream_overrides = {'stream': True, 'max_tokens': 2048, 'tool_choice': 'auto'}
    stream_name = '流式工具调用（delta.tool_calls）'
    stream_purpose = '开启 stream=true，检查 SSE delta.tool_calls 按 index 拼接出完整工具名、参数 JSON 与 ID。'
    if tool_stream:
        stream_overrides['tool_stream'] = True
        stream_name = '流式工具调用（tool_stream=true）'
        stream_purpose = '开启 stream=true 与智谱官方 tool_stream=true，检查 SSE delta.tool_calls 按 index 拼接出完整工具名、参数 JSON 与 ID。'
    return [
        case(
            'tool_call_single', '单工具调用与真实 ID 两步回传',
            '以 tool_choice=auto 触发 read_slot，第 2 步用本侧真实 tool_call_id 回传模拟结果并校验最终输出。',
            'tools_roundtrip', category='工具调用', group='advanced', steps=2,
            doc_ref=f'{doc_prefix} · Function Calling（tools + role=tool）',
            overrides={'stream': False, 'max_tokens': 2048, 'tool_choice': 'auto'},
        ),
        case(
            'tool_call_stream', stream_name, stream_purpose,
            'tools_stream', category='工具调用', group='advanced',
            doc_ref=f'{doc_prefix} · stream=true' + (' + tool_stream=true' if tool_stream else ' 流式工具调用'),
            overrides=stream_overrides,
        ),
        case(
            'tool_call_stream_finish_chunk', 'Tool Call 流式结束块 chunk 规范判断',
            '检查流式工具调用中 finish_reason=tool_calls 所在的 SSE chunk，确认其 delta 不能夹带 tool_calls / function 内容。',
            'tool_call_stream_finish_chunk', category='工具调用', group='advanced',
            doc_ref='OpenAI Chat Completions Streaming · finish_reason=tool_calls 结束块规范',
            overrides={'stream': True, 'max_tokens': 2048, 'tool_choice': 'auto'},
        ),
        case(
            'tool_call_parallel', '并行多工具调用与结果对应（两步）',
            '开启 parallel_tool_calls=true，检查单轮返回 2 个不同 ID 的工具调用，第 2 步分别回传后结果准确对应。',
            'parallel_tools', category='工具调用', group='advanced', steps=2,
            doc_ref=f'{doc_prefix} · parallel_tool_calls=true',
            overrides={'stream': False, 'max_tokens': 2048, 'tool_choice': 'auto', 'parallel_tool_calls': True},
        ),
        case(
            'tool_call_parallel_stream', '流式并行多工具不混串（stream + parallel_tool_calls）',
            '同时开启 stream=true 与 parallel_tool_calls=true，按各自 index 拼接两个工具调用的参数与 ID，验证不混串。',
            'parallel_stream', category='工具调用', group='advanced',
            doc_ref='OpenAI Chat Completions Streaming · 并行工具分片拼接',
            overrides={'stream': True, 'max_tokens': 2048, 'tool_choice': 'auto', 'parallel_tool_calls': True},
        ),
        case(
            'tool_choice_named', '强制指定函数调用（tool_choice 指定函数名）',
            '传入 tool_choice={"type":"function","function":{"name":"read_slot"}}，验证强制指定函数策略的兼容与执行。',
            'tools', category='工具调用', group='advanced',
            doc_ref='OpenAI Chat Completions · tool_choice 指定具体函数',
            overrides={'stream': False, 'max_tokens': 2048, 'tool_choice': {'type': 'function', 'function': {'name': 'read_slot'}}},
        ),
        case(
            'tool_choice_none', '禁止工具调用策略（tool_choice=none）',
            '声明 tools 但设置 tool_choice="none"，检查平台接受/拒绝行为及是否确保不触发任何工具调用。',
            'tool_choice_none', category='工具调用', group='advanced',
            doc_ref=f'{doc_prefix} · tool_choice=none 策略兼容',
            overrides={'stream': False, 'max_tokens': 2048, 'tool_choice': 'none'},
        ),
    ]


def _openai_vlm(*, doc_prefix='OpenAI Chat Completions'):
    return [
        case(
            'vlm_image_basic', '基础图片输入（VLM · Base64 PNG）',
            '通过 image_url Data URI 发送内置 256×256 纯红 PNG，验证 VLM 图文输入链路与基础识色。',
            'vlm_image', category='多模态 VLM', group='advanced',
            doc_ref=f'{doc_prefix} · 多模态图片输入（image_url）',
            overrides={'stream': False, 'max_tokens': 2048},
        ),
        case(
            'vlm_multi_image_order', '多图输入与顺序校验（红 + 蓝 PNG）',
            '单请求传入内置 256×256 纯红与纯蓝两张 PNG，验证 VLM 按传入顺序识别两张图片且顺序不颠倒。',
            'vlm_multi_image', category='多模态 VLM', group='advanced',
            doc_ref=f'{doc_prefix} · 多图数组输入（image_url）',
            overrides={'stream': False, 'max_tokens': 2048},
            rules={'expected_colors': ['red', 'blue']},
        ),
        case(
            'vlm_image_stream', '图文流式输出（VLM + SSE）',
            '以 stream=true 发送内置 256×256 纯绿 PNG，验证多模态输入配合流式 SSE 输出与识色。',
            'vlm_image_stream', category='多模态 VLM', group='advanced',
            doc_ref=f'{doc_prefix} · 多模态图片 + stream=true',
            overrides={'stream': True, 'max_tokens': 2048},
            rules={'expected_color': 'green'},
        ),
        case(
            'vlm_image_multi_turn', '多轮图文上下文记忆（两步）',
            '第 1 轮发送纯蓝 PNG 识色，第 2 轮不重传图片追问首轮图片颜色，验证多轮带图 messages 历史透传。',
            'vlm_image_multi_turn', category='多模态 VLM', group='advanced', steps=2,
            doc_ref=f'{doc_prefix} · 多轮多模态 messages 历史',
            overrides={'stream': False, 'max_tokens': 2048},
            rules={'expected_color': 'blue'},
        ),
    ]


def _openai_suite(extras=(), *, tool_stream=False, doc_prefix='OpenAI Chat Completions', thinking_overrides=None, thinking_purpose=None, thinking_doc=None):
    return [
        *_openai_base(doc_prefix=doc_prefix),
        *extras,
        case(
            'thinking_enabled', '开启深度思考（reasoning_content 与 reasoning_tokens）',
            thinking_purpose or '显式传 thinking={"type":"enabled"}，检查 reasoning_content 可见思考输出、reasoning_tokens 用量字段与最终答案。',
            'thinking_enabled', category='深度思考', group='advanced',
            doc_ref=thinking_doc or f'{doc_prefix} · thinking.type=enabled',
            overrides=thinking_overrides or {'stream': False, 'max_tokens': 2048, 'thinking': {'type': 'enabled'}},
            rules={'expected_substring': '80'},
        ),
        *_openai_tools(tool_stream=tool_stream, doc_prefix=doc_prefix),
        *_openai_vlm(doc_prefix=doc_prefix),
        *_input_token_probes('openai', doc_prefix=doc_prefix),
    ]


def _input_token_probes(protocol, *, doc_prefix=''):
    limit_key = 'max_output_tokens' if protocol == 'responses' else 'max_tokens'
    label = doc_prefix or PROTOCOLS[protocol]
    return [
        case(
            'input_token_repeat_stability', '同一请求多次调用输入 Token 稳定性（3 次）',
            '连续发送 3 次完全相同的请求，检验本侧 input_tokens / prompt_tokens 是否恒定（波动为 0），排查多后端混池、动态注入或缓存口径抖动。',
            'input_token_repeat', category='输入计费与加工', group='advanced', protocol=protocol, steps=3,
            doc_ref=f'{label} · 重复请求输入 Token 稳定性',
            overrides={'stream': False, limit_key: 64},
        ),
        case(
            'input_token_baseline_slope', '输入 Token 基线偏移与增量斜率探测（2 步差分）',
            '第 1 步发极短无 system 基线，第 2 步附加固定 ~700 token 中英文本；拆解固定截距差与增量斜率，区分隐藏注入、分词器差异与倍率放大。',
            'input_token_baseline_slope', category='输入计费与加工', group='advanced', protocol=protocol, steps=2,
            doc_ref=f'{label} · 输入 Token 基线与增量斜率差分',
            overrides={'stream': False, limit_key: 64},
        ),
        case(
            'input_token_tool_overhead', '工具定义（Tools）输入 Token 加工开销探测（2 步）',
            '对比无 tools 与带固定 read_slot schema 的输入 Token 增量，识别将 tools 改写成冗长 Prompt 模板或静默丢弃 tools 的行为。',
            'input_token_tool_overhead', category='输入计费与加工', group='advanced', protocol=protocol, steps=2,
            doc_ref=f'{label} · tools 定义输入 Token 增量',
            overrides={'stream': False, limit_key: 64},
        ),
        case(
            'input_token_context_fidelity', '长上下文保真与防静默截断探测（头/中/尾锚点）',
            '发送含头/中/尾 3 个唯一锚点的 ~3000 token 固定文档，联合检验输入 Token 规模与三段锚点召回，区分静默截断与计费虚报。',
            'input_token_context_fidelity', category='输入计费与加工', group='advanced', protocol=protocol, steps=1,
            doc_ref=f'{label} · 长上下文保真与输入 Token 对照',
            overrides={'stream': False, limit_key: 2048},
            rules={'anchors': ['ANCHOR-HEAD-719', 'ANCHOR-MID-482', 'ANCHOR-TAIL-905']},
        ),
        case(
            'prefix_cache_3k', '前缀缓存命中探测 · 3K 短档（1 冷写 + 4 热读）',
            '发送带随机标识的 ~3K token 固定前缀（Anthropic 自动带 cache_control），执行 1 次冷写 + 4 次不同尾问热读，验证起缓门槛、缓存字段透传及多副本前缀亲和稳定性。',
            'prefix_cache_probe', category='缓存命中探测', group='advanced', protocol=protocol, steps=5,
            doc_ref=f'{label} · Prompt / KV 前缀缓存（3K 短档 · 5 步）',
            overrides={'stream': False, limit_key: 64},
            rules={'cache_tier': '3k', 'target_tokens': 3000},
        ),
        case(
            'prefix_cache_16k', '前缀缓存命中探测 · 16K 中档（1 冷写 + 2 热读）',
            '发送带随机标识的 ~16K token 固定前缀，执行 1 次冷写 + 2 次不同尾问热读，验证常规多轮与中等 Agent 上下文的缓存命中率及路由亲和。',
            'prefix_cache_probe', category='缓存命中探测', group='advanced', protocol=protocol, steps=3,
            doc_ref=f'{label} · Prompt / KV 前缀缓存（16K 中档 · 3 步）',
            overrides={'stream': False, limit_key: 64},
            rules={'cache_tier': '16k', 'target_tokens': 16000},
        ),
        case(
            'prefix_cache_60k', '前缀缓存命中探测 · 60K 长档（1 冷写 + 2 热读）',
            '发送带随机标识的 ~58K token 固定前缀（为 64K 窗口预留安全余量），执行 1 次冷写 + 2 次热读，验证长上下文 KV 缓存是否稳定命中或发生容量驱逐。',
            'prefix_cache_probe', category='缓存命中探测', group='advanced', protocol=protocol, steps=3,
            doc_ref=f'{label} · Prompt / KV 前缀缓存（60K 长档 · 3 步）',
            overrides={'stream': False, limit_key: 64},
            rules={'cache_tier': '60k', 'target_tokens': 58000},
        ),
        case(
            'prefix_cache_115k', '前缀缓存命中探测 · 115K 超长档（1 冷写 + 2 热读）',
            '发送带随机标识的 ~112K token 固定前缀（为 128K 窗口预留安全余量），执行 1 次冷写 + 2 次热读，探测超长上下文分级 KV 缓存卸载与命中能力。',
            'prefix_cache_probe', category='缓存命中探测', group='advanced', protocol=protocol, steps=3,
            doc_ref=f'{label} · Prompt / KV 前缀缓存（115K 超长档 · 3 步）',
            overrides={'stream': False, limit_key: 64},
            rules={'cache_tier': '115k', 'target_tokens': 112000},
        ),
        case(
            'input_token_image_cost', 'VLM 图片输入 Token 计费口径探测（2 步）',
            '对比纯文本与附加内置 256×256 PNG 的输入 Token 增量，识别图片分块计费口径差异或误将 Base64 按文本计费。',
            'input_token_image_cost', category='多模态 VLM', group='advanced', protocol=protocol, steps=2,
            doc_ref=f'{label} · VLM 图片输入 Token 增量',
            overrides={'stream': False, limit_key: 64},
        ),
        case(
            'think_tag_literal', '特殊标签字面透传（<think> 非流式）',
            '要求原样输出 A<think>B</think>C，检验正文是否完整保留字面量，排查网关/解析器误将 <think> 内容劫持进思考字段或静默剥离。',
            'think_tag_literal', category='特殊标记解析', group='advanced', protocol=protocol,
            doc_ref=f'{label} · <think> 特殊标签字面透传（非流式）',
            overrides={'stream': False, limit_key: 2048},
            rules={'expected_literal': 'A<think>B</think>C'},
        ),
        case(
            'think_tag_literal_stream', '特殊标签字面透传（<think> 流式 SSE）',
            '以 stream=true 要求原样输出 A<think>B</think>C，排查流式状态机误将正文中的 <think>B</think> 拆入思考流或吞掉前置字符。',
            'think_tag_literal_stream', category='特殊标记解析', group='advanced', protocol=protocol,
            doc_ref=f'{label} · <think> 特殊标签字面透传（流式）',
            overrides={'stream': True, limit_key: 2048},
            rules={'expected_literal': 'A<think>B</think>C'},
        ),
    ]


def _anthropic_suite(extras=(), *, doc_prefix='Anthropic Messages'):
    return [
        case(
            'basic_chat', '非流式基础对话（system + messages）',
            '发送 Anthropic 原生顶层 system 与 messages，校验 id/model/content/role/stop_reason/usage 与正文 OK。',
            'basic_chat', category='基础对话', protocol='anthropic',
            doc_ref=f'{doc_prefix} · /v1/messages 基础调用',
            overrides={'stream': False, 'max_tokens': 2048},
        ),
        case(
            'system_blocks_cache_control', '数组 system + cache_control（Claude Code 兼容）',
            '按 Claude Code 格式发送数组形态 system 块并携带 cache_control={"type":"ephemeral"}，验证兼容并观测缓存用量字段。',
            'anthropic_system_cache', category='基础对话', protocol='anthropic',
            doc_ref='Anthropic Messages · system 内容块数组与 Prompt Caching',
            overrides={'stream': False, 'max_tokens': 2048},
        ),
        case(
            'basic_multi_turn', '多轮上下文记忆',
            '发送 3 轮 user/assistant/user 消息，验证 Anthropic 协议多轮历史透传与上下文保留。',
            'history', category='基础对话', protocol='anthropic',
            doc_ref=f'{doc_prefix} · messages 多轮历史',
            overrides={'stream': False, 'max_tokens': 2048},
        ),
        case(
            'stream_basic', '标准流式 SSE 与 UTF-8 完整性',
            '开启 stream=true，检查 message_start / content_block_delta / message_delta / message_stop 及中英日字符完整性。',
            'stream', category='流式传输', protocol='anthropic',
            doc_ref=f'{doc_prefix} · stream=true SSE',
            overrides={'stream': True, 'max_tokens': 2048},
        ),
        case(
            'param_max_tokens', 'max_tokens 截断行为',
            '设置极小 max_tokens=16 并要求长文本，检查 stop_reason=max_tokens 与 output_tokens 不超上限。',
            'max_tokens_limit', category='生成参数', protocol='anthropic',
            doc_ref=f'{doc_prefix} · max_tokens 与 stop_reason',
            overrides={'stream': False, 'max_tokens': 16},
            rules={'max_tokens_cap': 16},
        ),
        case(
            'param_stop', 'stop_sequences 停止词截断',
            '要求输出 1 到 20 并传 stop_sequences=["15"]，检查输出在 15 之前截断。',
            'stop_sequence', category='生成参数', protocol='anthropic',
            doc_ref=f'{doc_prefix} · stop_sequences',
            overrides={'stream': False, 'max_tokens': 2048, 'stop_sequences': ['15']},
            rules={'stop_prefix': '10', 'stop_marker': '15', 'stop_after': '20'},
        ),
        case(
            'error_missing_messages', '缺少必填字段 messages',
            '故意省略必填的 messages 字段，验证 4xx 拒绝行为及错误体结构。',
            'missing_input', category='错误处理', protocol='anthropic',
            doc_ref=f'{doc_prefix} · 4xx 参数校验错误',
            overrides={'max_tokens': 1024},
        ),
        case(
            'error_invalid_param', '非法参数类型（max_tokens 为字符串）',
            '故意传入字符串形式的 max_tokens="invalid-integer"，验证 4xx 拒绝行为及错误体结构。',
            'invalid_limit', category='错误处理', protocol='anthropic',
            doc_ref=f'{doc_prefix} · 4xx 参数类型错误',
            overrides={'max_tokens': 'invalid-integer'},
        ),
        *extras,
        case(
            'thinking_enabled', '开启深度思考（thinking 块）',
            '显式传 thinking={"type":"enabled","budget_tokens":1024}，检查是否返回 type=thinking 块及最终答案 80。',
            'thinking_enabled', category='深度思考', group='advanced', protocol='anthropic',
            doc_ref=f'{doc_prefix} · thinking.type=enabled',
            overrides={'stream': False, 'max_tokens': 2048, 'thinking': {'type': 'enabled', 'budget_tokens': 1024}},
            rules={'expected_substring': '80'},
        ),
        case(
            'thinking_tool_roundtrip', 'Thinking + Tool Use 两步回传（含 signature）',
            '开启 thinking（含 budget_tokens=1024）并触发 tool_use，第 2 步原样回传含 signature 的 thinking 块、tool_use 与 tool_result，验证 Agent 闭环。',
            'thinking_tools_roundtrip', category='思考与工具', group='advanced', protocol='anthropic', steps=2,
            doc_ref='Anthropic Messages · Interleaved Thinking + Tool Use 签名回传',
            overrides={'stream': False, 'max_tokens': 2048, 'thinking': {'type': 'enabled', 'budget_tokens': 1024}},
        ),
        case(
            'tool_call_single', '单工具调用与 tool_result 两步回传',
            '触发 Anthropic tool_use，第 2 步回传本侧真实 tool_use_id 的 tool_result 并验证最终输出。',
            'tools_roundtrip', category='工具调用', group='advanced', protocol='anthropic', steps=2,
            doc_ref=f'{doc_prefix} · tool_use / tool_result',
            overrides={'stream': False, 'max_tokens': 2048},
        ),
        case(
            'tool_call_parallel', '并行多工具调用与 tool_result 对应（两步）',
            '检查单轮返回 2 个不同 ID 的 tool_use，第 2 步分别回传 tool_result 后结果准确对应。',
            'parallel_tools', category='工具调用', group='advanced', protocol='anthropic', steps=2,
            doc_ref=f'{doc_prefix} · 并行 tool_use / tool_result',
            overrides={'stream': False, 'max_tokens': 2048},
        ),
        case(
            'tool_call_stream', '流式工具调用（input_json_delta）',
            '开启 stream=true，验证 content_block_start(tool_use) + input_json_delta 拼接完整 JSON 参数。',
            'tools_stream', category='工具调用', group='advanced', protocol='anthropic',
            doc_ref=f'{doc_prefix} · 流式工具调用',
            overrides={'stream': True, 'max_tokens': 2048},
        ),
        case(
            'vlm_image_basic', '原生图片输入（Base64 image 块）',
            '使用 Anthropic 原生 type=image (source.base64) 发送内置 256×256 纯红 PNG，验证 VLM 图文输入与识色。',
            'vlm_image', category='多模态 VLM', group='advanced', protocol='anthropic',
            doc_ref=f'{doc_prefix} · image base64 输入',
            overrides={'stream': False, 'max_tokens': 2048},
            rules={'expected_color': 'red'},
        ),
        *_input_token_probes('anthropic', doc_prefix=doc_prefix),
    ]


def _responses_suite(extras=(), *, doc_prefix='Response API'):
    return [
        case(
            'basic_chat', '非流式基础响应（instructions + input）',
            '发送 Responses 原生 instructions 与 input，校验 id/model/output/status=completed/usage 与正文 OK。',
            'basic_chat', category='基础对话', protocol='responses',
            doc_ref=f'{doc_prefix} · /responses 基础调用',
            overrides={'stream': False, 'max_output_tokens': 2048},
        ),
        case(
            'basic_multi_turn', '多轮数组 input 记忆',
            '在 input 数组中发送 3 轮 user/assistant/user 消息，验证多轮上下文保留。',
            'history', category='基础对话', protocol='responses',
            doc_ref=f'{doc_prefix} · input 多轮数组',
            overrides={'stream': False, 'max_output_tokens': 2048},
        ),
        case(
            'stream_basic', '标准流式 SSE 与 UTF-8 完整性',
            '开启 stream=true，检查 response.output_text.delta、response.completed 结束事件及中英日字符完整性。',
            'stream', category='流式传输', protocol='responses',
            doc_ref=f'{doc_prefix} · stream=true SSE',
            overrides={'stream': True, 'max_output_tokens': 2048},
        ),
        case(
            'param_max_tokens', 'max_output_tokens 截断行为',
            '设置极小 max_output_tokens=16 并要求长文本，检查 status=incomplete 与 output_tokens 不超上限。',
            'max_tokens_limit', category='生成参数', protocol='responses',
            doc_ref=f'{doc_prefix} · max_output_tokens',
            overrides={'stream': False, 'max_output_tokens': 16},
            rules={'max_tokens_cap': 16},
        ),
        case(
            'param_json_object', 'JSON 模式（text.format: json_object）',
            '声明 text={"format":{"type":"json_object"}}，校验返回正文为合法 JSON 对象 {"ok":true}。',
            'json', category='生成参数', protocol='responses',
            doc_ref=f'{doc_prefix} · text.format=json_object',
            overrides={'stream': False, 'max_output_tokens': 2048},
        ),
        case(
            'param_json_schema', 'JSON Schema 模式（text.format: json_schema）',
            '声明 Responses 原生 text.format.type=json_schema（strict=true），校验接受情况及必填、类型、枚举与 additionalProperties 约束。',
            'json_schema', category='生成参数', protocol='responses',
            doc_ref='OpenAI Responses API · text.format=json_schema',
            overrides={
                'stream': False,
                'max_output_tokens': 2048,
                'text': {
                    'format': {
                        'type': 'json_schema',
                        'name': 'person_info',
                        'strict': True,
                        'schema': {
                            'type': 'object',
                            'properties': {
                                'name': {'type': 'string'},
                                'age': {'type': 'integer'},
                                'status': {'type': 'string', 'enum': ['active', 'inactive']},
                            },
                            'required': ['name', 'age', 'status'],
                            'additionalProperties': False,
                        },
                    },
                },
            },
            rules={'expected_json': {'name': 'Tom', 'age': 30, 'status': 'active'}},
        ),
        case(
            'error_missing_input', '缺少必填字段 input',
            '故意省略 input 字段，验证 4xx 拒绝行为及错误体结构。',
            'missing_input', category='错误处理', protocol='responses',
            doc_ref=f'{doc_prefix} · 4xx 参数校验错误',
        ),
        case(
            'error_invalid_param', '非法参数类型（max_output_tokens 为字符串）',
            '故意传入字符串形式的 max_output_tokens="invalid-integer"，验证 4xx 拒绝行为及错误体结构。',
            'invalid_limit', category='错误处理', protocol='responses',
            doc_ref=f'{doc_prefix} · 4xx 参数类型错误',
            overrides={'max_output_tokens': 'invalid-integer'},
        ),
        *extras,
        case(
            'reasoning_effort', '深度思考推理控制（reasoning.effort=low）',
            '传入 Responses 原生 reasoning={"effort":"low"}，检查接受情况、output 中 reasoning 项观测及最终答案 80。',
            'responses_reasoning', category='深度思考', group='advanced', protocol='responses',
            doc_ref='OpenAI Responses API / Codex · reasoning.effort',
            overrides={'stream': False, 'max_output_tokens': 2048, 'reasoning': {'effort': 'low'}},
            rules={'expected_substring': '80'},
        ),
        case(
            'previous_response_id', '有效 previous_response_id 多轮续接（valid previous_response_id）',
            '第 1 步显式传 store=true 取得本侧真实 response.id，第 2 步传入合法 previous_response_id 续接上下文，校验 HTTP 200 与记忆 MK9421（若返回 4xx/501 直接判不支持并对比）。',
            'previous_response_id', category='服务端状态', group='advanced', protocol='responses', steps=2,
            doc_ref=f'{doc_prefix} · valid previous_response_id',
            overrides={'stream': False, 'max_output_tokens': 2048, 'store': True},
            rules={'expected_substring': 'MK9421'},
        ),
        case(
            'tool_call_single', '单函数调用与 function_call_output 两步回传',
            '触发 Responses function_call，第 2 步以本侧真实 call_id 回传 function_call_output 并验证最终输出。',
            'tools_roundtrip', category='工具调用', group='advanced', protocol='responses', steps=2,
            doc_ref=f'{doc_prefix} · function_call / function_call_output',
            overrides={'stream': False, 'max_output_tokens': 2048},
        ),
        case(
            'tool_call_stream', '流式函数调用（function_call_arguments.delta）',
            '开启 stream=true，验证 response.output_item.added 与 arguments.delta 拼接完整 JSON 参数。',
            'tools_stream', category='工具调用', group='advanced', protocol='responses',
            doc_ref=f'{doc_prefix} · 流式函数调用',
            overrides={'stream': True, 'max_output_tokens': 2048},
        ),
        case(
            'web_search', '内置联网搜索（tools: web_search）',
            '通过 Responses API 传入 tools=[{"type":"web_search"}] 发起实时新闻检索，检查调用/引用证据与带来源链接的非空回答（不比较实时新闻措辞）。',
            'web_search', category='内置工具', group='advanced', protocol='responses',
            doc_ref=f'{doc_prefix} · tools=[{{"type":"web_search"}}]',
            overrides={'max_output_tokens': 8192, 'tools': [{'type': 'web_search'}]},
        ),
        case(
            'vlm_image_basic', '原生图片输入（input_image）',
            '使用 Responses 原生 input_text + input_image 发送内置 256×256 纯红 PNG，验证 VLM 图文输入与识色。',
            'vlm_image', category='多模态 VLM', group='advanced', protocol='responses',
            doc_ref=f'{doc_prefix} · input_image 多模态',
            overrides={'stream': False, 'max_output_tokens': 2048},
            rules={'expected_color': 'red'},
        ),
        *_input_token_probes('responses', doc_prefix=doc_prefix),
    ]


# Recordings made with rule set 7 must be checked against the original templates.
_V7_SUITES = {
    'zhipu': [
        *_openai_suite(
            extras=[
                case(
                    'zhipu_request_id', '自定义 request_id 参数与回传',
                    '请求体携带智谱官方 request_id 字段，验证参数接受情况并对比响应是否回传该标识。',
                    'request_id', category='智谱参数', group='special',
                    doc_ref='docs.bigmodel.cn · request_id 请求与响应字段',
                    overrides={'stream': False, 'max_tokens': 2048, 'request_id': 'tvv-zhipu-req-001'},
                    rules={'request_id': 'tvv-zhipu-req-001'},
                ),
                case(
                    'zhipu_sampling', '采样控制参数（do_sample + temperature）',
                    '按智谱文档传入 do_sample=true 与 temperature=0.2（不与 top_p 同时配置），验证采样参数兼容。',
                    'basic_chat', category='智谱参数', group='special',
                    doc_ref='docs.bigmodel.cn · do_sample 与 temperature',
                    overrides={'stream': False, 'max_tokens': 2048, 'do_sample': True, 'temperature': 0.2},
                ),
                case(
                    'zhipu_stream_usage_final', '流式用量仅末尾返回（chunk_include_usage=false）',
                    '设置 stream_options.chunk_include_usage=false，检查中间内容分片不带 usage、末尾分片带有效 usage。',
                    'stream_usage', category='智谱流式', group='special',
                    doc_ref='docs.bigmodel.cn · stream_options.chunk_include_usage',
                    overrides={'stream': True, 'max_tokens': 2048, 'stream_options': {'chunk_include_usage': False}},
                    rules={'usage_mode': 'final'},
                ),
                case(
                    'zhipu_stream_usage_chunks', '流式逐片返回用量（chunk_include_usage=true）',
                    '设置 stream_options.chunk_include_usage=true，检查各内容分片是否带有效 usage 并对照 A/B 行为。',
                    'stream_usage', category='智谱流式', group='special',
                    doc_ref='docs.bigmodel.cn · stream_options.chunk_include_usage',
                    overrides={'stream': True, 'max_tokens': 2048, 'stream_options': {'chunk_include_usage': True}},
                    rules={'usage_mode': 'chunks'},
                ),
                case(
                    'thinking_disabled', '关闭深度思考（thinking.type=disabled）',
                    '显式传 thinking={"type":"disabled"}，检查接口接受情况与可见 reasoning_content 是否关闭。',
                    'thinking_disabled', category='智谱参数', group='special',
                    doc_ref='docs.bigmodel.cn · thinking.type=disabled',
                    overrides={'stream': False, 'max_tokens': 2048, 'thinking': {'type': 'disabled'}},
                    rules={'reasoning': 'absent'},
                ),
                case(
                    'thinking_clear_history', '多轮保留式思考（clear_thinking=false 两步回传）',
                    '第 1 步采集本侧真实 reasoning_content，第 2 步按智谱文档原样回传 assistant 消息并追问历史标记。',
                    'thinking_clear_history', category='智谱参数', group='special', steps=2,
                    doc_ref='docs.bigmodel.cn · thinking.clear_thinking=false 保留式思考',
                    overrides={'stream': False, 'max_tokens': 2048, 'thinking': {'type': 'enabled', 'clear_thinking': False}},
                    rules={'expected_substring': 'MK9421'},
                ),
                case(
                    'thinking_clear_true', '多轮清除式思考（clear_thinking=true 清除生效探测）',
                    '显式传 thinking={"type":"enabled","clear_thinking":true}（GLM-5.3-Flash 默认模式）：第 1 步发无历史思考多轮对话，第 2 步在历史 assistant 消息附加 ~350 token reasoning_content；校验参数接受、当轮思考保留、多轮记忆及历史思考是否真正清除。',
                    'thinking_clear_true', category='智谱参数', group='special', steps=2,
                    doc_ref='docs.bigmodel.cn · thinking.clear_thinking=true 清除式思考',
                    overrides={'stream': False, 'max_tokens': 2048, 'thinking': {'type': 'enabled', 'clear_thinking': True}},
                    rules={'expected_substring': 'MK9421'},
                ),
            ],
            tool_stream=True,
            doc_prefix='docs.bigmodel.cn · Chat Completions',
        ),
        *_anthropic_suite(doc_prefix='docs.bigmodel.cn · Anthropic'),
        *_responses_suite(doc_prefix='docs.bigmodel.cn · Response API'),
    ],
    'deepseek': [
        *_openai_suite(
            extras=[
                case(
                    'deepseek_cache_usage', '上下文缓存用量字段（prompt_cache_hit/miss_tokens）',
                    '检查响应 usage 中的 prompt_cache_hit_tokens 与 prompt_cache_miss_tokens 是否存在且为非负整数。',
                    'basic_chat', category='DeepSeek 参数', group='special',
                    doc_ref='api-docs.deepseek.com · 上下文缓存 usage 字段',
                    overrides={'stream': False, 'max_tokens': 2048},
                    rules={'fields': [['usage', 'prompt_cache_hit_tokens'], ['usage', 'prompt_cache_miss_tokens']]},
                ),
                case(
                    'deepseek_thinking_off', '关闭深度思考（thinking.type=disabled）',
                    '显式传 thinking={"type":"disabled"}，检查接口接受情况与可见 reasoning_content 是否关闭。',
                    'thinking_disabled', category='DeepSeek 参数', group='special',
                    doc_ref='api-docs.deepseek.com · thinking.type=disabled',
                    overrides={'stream': False, 'max_tokens': 2048, 'thinking': {'type': 'disabled'}},
                    rules={'reasoning': 'absent'},
                ),
            ],
            doc_prefix='api-docs.deepseek.com · Chat Completions',
        ),
        *_anthropic_suite(doc_prefix='api-docs.deepseek.com · Anthropic'),
        *_responses_suite(doc_prefix='api-docs.deepseek.com · Response API'),
    ],
    'kimi': [
        *_openai_suite(
            extras=[
                case(
                    'kimi_temperature', 'K3.1 Pro 推荐采样参数（temperature=1.0, top_p=0.95）',
                    '按 Kimi K3.1 Pro 官方推荐传入 temperature=1.0 与 top_p=0.95，验证参数接受与基础响应正常。',
                    'basic_chat', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · temperature=1.0 / top_p=0.95',
                    overrides={'stream': False, 'max_tokens': 2048, 'temperature': 1.0, 'top_p': 0.95},
                ),
                case(
                    'kimi_reasoning_effort', 'K3.1 Pro 推理强度（reasoning_effort=low）',
                    '传入 reasoning_effort="low"，验证 K3.1 Pro 低强度思考参数接受与基础响应正常。',
                    'basic_chat', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · reasoning_effort=low',
                    overrides={'stream': False, 'max_tokens': 2048, 'reasoning_effort': 'low'},
                ),
                case(
                    'kimi_reasoning_effort_max', 'K3.1 Pro 最大推理强度（reasoning_effort=max）',
                    '按 Kimi K3.1 Pro 评测默认传 reasoning_effort="max"，检查返回可见 reasoning_content、reasoning_tokens 与正确结论 80。',
                    'thinking_enabled', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · reasoning_effort=max',
                    overrides={'stream': False, 'max_tokens': 4096, 'reasoning_effort': 'max'},
                    rules={'expected_substring': '80'},
                ),
                case(
                    'kimi_reasoning_effort_none', 'K3.1 Pro 关闭思考（reasoning_effort=none）',
                    '按 K3.1 Pro 协议传 reasoning_effort="none"（替代旧版 thinking.type=disabled），检查接口接受且不再返回可见思考内容。',
                    'thinking_disabled', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · reasoning_effort=none',
                    overrides={'stream': False, 'max_tokens': 2048, 'reasoning_effort': 'none'},
                    rules={'reasoning': 'absent'},
                ),
                case(
                    'kimi_stop_not_in_reasoning', 'K3.1 Pro 停止词思考隔离（stop 仅截断正文）',
                    '源自 KVV test_stop.py：要求输出 <block>no</block> 并设 stop=["</block>"]，验证停止词仅截断正文为 <block>no，不在思考阶段提前误截断。',
                    'stop_not_in_reasoning', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · test_stop.py',
                    overrides={'stream': False, 'max_tokens': 2048, 'stop': ['</block>']},
                    rules={'expected_content': '<block>no', 'stop_token': '</block>'},
                ),
                case(
                    'kimi_tool_choice_required', 'K3.1 Pro 强制工具调用（tool_choice=required）',
                    '源自 KVV test_tool_choice.py：声明 tools 并传 tool_choice="required"，验证即使提示词不强制也必须触发工具调用。',
                    'tool_choice_required', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · test_tool_choice.py',
                    overrides={'stream': False, 'max_tokens': 2048, 'tool_choice': 'required'},
                ),
                case(
                    'kimi_tool_choice_required_no_tools', 'K3.1 Pro 异常拒绝：tool_choice=required 但缺 tools',
                    '源自 KVV test_tool_choice.py：仅传 tool_choice="required" 而不传 tools，验证接口返回 HTTP 4xx 拒绝。',
                    'negative_reject', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · test_tool_choice.py',
                    overrides={'stream': False, 'max_tokens': 512, 'tool_choice': 'required'},
                ),
                case(
                    'kimi_tool_name_128', 'K3.1 Pro 极限 128 字符超长工具名调用',
                    '源自 KVV test_params.py：定义恰好 128 字符的工具名（tool+124个a）并强制调用，验证网关接受且完整回传工具名不截断。',
                    'tool_name_128', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · 128-char tool name',
                    overrides={'stream': False, 'max_tokens': 2048, 'tool_choice': 'required'},
                    rules={'expected_tool_name': 'tool' + 'a' * 124},
                ),
                case(
                    'kimi_dynamic_tools_system', 'K3.1 Pro 动态工具加载（messages[].tools）',
                    '源自 KVV test_dynamic_tools.py：不在顶层传 tools，而在 system 消息内通过 messages[].tools 声明工具并触发调用。',
                    'dynamic_tools_system', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · test_dynamic_tools.py',
                    overrides={'stream': False, 'max_tokens': 2048, 'tool_choice': 'required'},
                ),
                case(
                    'kimi_tool_schema_nested', 'K3.1 Pro 复杂嵌套 Tool Call Schema（非流式）',
                    '源自 KVV tool_call_json_schema：传入含嵌套对象、枚举与对象数组的严格工具 Schema，校验返回的 function.arguments 完全合规。',
                    'tool_schema_nested', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · tool_call_json_schema (non-stream)',
                    overrides={'stream': False, 'max_tokens': 2048, 'tool_choice': 'required'},
                ),
                case(
                    'kimi_tool_schema_nested_stream', 'K3.1 Pro 复杂嵌套 Tool Call Schema（流式 SSE）',
                    '源自 KVV tool_call_json_schema：以 stream=true 传入嵌套对象/数组工具 Schema，校验流式拼包后的 function.arguments 严格合规。',
                    'tool_schema_nested_stream', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · tool_call_json_schema (stream)',
                    overrides={'stream': True, 'max_tokens': 2048, 'tool_choice': 'required'},
                ),
                case(
                    'kimi_tool_schema_recursive_reject', 'K3.1 Pro 不可终结递归工具 Schema 拒绝（4xx）',
                    '源自 KVV go_validator_cases：传入无有限实例的递归 $ref 工具 Schema，验证网关返回 HTTP 4xx 拒绝而非死循环或崩溃。',
                    'tool_schema_recursive_reject', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · recursive schema reject',
                    overrides={'stream': False, 'max_tokens': 512, 'tool_choice': 'required'},
                ),
                case(
                    'kimi_toolcall_reject_malformed', 'K3.1 Pro 畸形工具历史拒绝（缺失 function.name）',
                    '源自 KVV toolcall_reject_cases：历史 assistant.tool_calls 缺失必填的 function.name 字段，验证接口返回 HTTP 4xx 拒绝。',
                    'toolcall_reject_malformed', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · toolcall_reject_cases',
                    overrides={'stream': False, 'max_tokens': 512},
                ),
                case(
                    'kimi_response_format_nonstrict', 'K3.1 Pro 结构化输出非严格模式（strict=false）',
                    '源自 KVV test_response_format.py：传 response_format.json_schema（strict=false），验证接受请求并返回合法 JSON 对象。',
                    'json_schema_nonstrict', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · response_format strict=false',
                    overrides={
                        'stream': False, 'max_tokens': 2048,
                        'response_format': {
                            'type': 'json_schema',
                            'json_schema': {
                                'name': 'weather_brief',
                                'strict': False,
                                'schema': {'type': 'object', 'properties': {'city': {'type': 'string'}}},
                            },
                        },
                    },
                ),
                case(
                    'kimi_response_format_invalid_reject', 'K3.1 Pro 非法 response_format 拒绝（4xx）',
                    '源自 KVV test_response_format.py：传入非法 response_format={"type":"invalid_format"}，验证返回 HTTP 4xx 拒绝。',
                    'negative_reject', category='Kimi K3.1 Pro 准入', group='special',
                    doc_ref='Kimi-Vendor-Verifier · K3.1 Pro · invalid response_format reject',
                    overrides={'stream': False, 'max_tokens': 512, 'response_format': {'type': 'invalid_format'}},
                ),
            ],
            doc_prefix='platform.moonshot.cn · K3.1 Pro Chat Completions',
            thinking_overrides={'stream': False, 'max_tokens': 2048, 'reasoning_effort': 'high'},
            thinking_purpose='按 Kimi K3.1 Pro 协议传 reasoning_effort="high"（替代旧版 thinking 对象），检查 reasoning_content、reasoning_tokens 与最终答案 80。',
            thinking_doc='Kimi-Vendor-Verifier · K3.1 Pro · reasoning_effort=high',
        ),
        *_anthropic_suite(doc_prefix='api.moonshot.ai · K3.1 Pro Anthropic'),
        *_responses_suite(doc_prefix='K3.1 Pro Responses API'),
    ],
    'minimax': [
        *_openai_suite(
            extras=[
                case(
                    'minimax_reasoning_split', '思考与正文分离（reasoning_split=true）',
                    '传入 MiniMax OpenAI 兼容参数 reasoning_split=true，验证参数接受与正文干净输出。',
                    'basic_chat', category='MiniMax 参数', group='special',
                    doc_ref='platform.minimaxi.com · reasoning_split 参数',
                    overrides={'stream': False, 'max_tokens': 2048, 'reasoning_split': True},
                ),
            ],
            doc_prefix='platform.minimaxi.com · Chat Completions',
        ),
        *_anthropic_suite(
            extras=[
                case(
                    'minimax_output_effort', 'Anthropic 推理强度控制（output_config.effort）',
                    '按 MiniMax Anthropic 兼容文档传入 output_config={"effort":"low"}，验证参数接受与基础响应。',
                    'basic_chat', category='MiniMax 参数', group='special', protocol='anthropic',
                    doc_ref='platform.minimaxi.com · Anthropic output_config.effort',
                    overrides={'stream': False, 'max_tokens': 2048, 'output_config': {'effort': 'low'}},
                ),
            ],
            doc_prefix='platform.minimaxi.com · Anthropic',
        ),
        *_responses_suite(doc_prefix='OpenAI Responses API'),
    ],
}


SUITES = {p: behavior_suite(p, cases, PROTOCOLS) for p, cases in _V7_SUITES.items()}


def _summary_params(body, *, legacy=False):
    keys = [k for k in ('stream', 'max_tokens', 'max_completion_tokens', 'max_output_tokens', 'do_sample', 'temperature',
                        'stop', 'stop_sequences', 'response_format', 'text', 'stream_options',
                        'request_id', 'thinking', 'reasoning', 'reasoning_effort', 'reasoning_split',
                        'output_config', 'store', 'tools', 'tool_choice', 'tool_stream', 'parallel_tool_calls')
            if k in body]
    out = {}
    if not legacy:
        keys.extend(k for k in ('top_p', 'top_k', 'seed', 'previous_response_id') if k in body)
    for k in keys:
        val = body[k]
        if k == 'response_format' and isinstance(val, dict) and val.get('type') == 'json_schema':
            js = val.get('json_schema') or {}
            out[k] = {'type': 'json_schema', 'name': js.get('name'), 'strict': js.get('strict')}
            if not legacy and 'strict' not in js:
                out[k].pop('strict')
        elif k == 'text' and isinstance(val, dict) and (val.get('format') or {}).get('type') == 'json_schema':
            fmt = val['format']
            out[k] = {'format': {'type': 'json_schema', 'name': fmt.get('name'), 'strict': fmt.get('strict')}}
            if not legacy and 'strict' not in fmt:
                out[k]['format'].pop('strict')
        elif k == 'tools' and isinstance(val, list):
            out[k] = [t.get('type') or t.get('name') for t in val if isinstance(t, dict)]
        else:
            out[k] = val
    return out


_CATALOG_CACHE: dict[tuple[str, str | None, bool], list[dict]] = {}
_CATALOG_CACHE_LOCK = threading.Lock()


def _estimate_input_tokens(item):
    """Rough input-token estimate across all steps of a case for user cost preview."""
    kind = item.get('kind', '')
    steps = int(item.get('steps', 1) or 1)
    rules = item.get('rules') or {}
    if kind in ('prefix_cache_probe', 'prefix_cache_tier'):
        target = int(rules.get('target_tokens') or 3000)
        return target * steps
    if kind == 'input_token_context_fidelity':
        return 3000
    if kind == 'input_token_baseline_slope':
        return 900
    if kind == 'input_token_image_cost':
        return 1200
    if kind == 'input_token_repeat':
        return 250 * steps
    if kind == 'thinking_clear_true':
        return 1000
    return 200 * steps


def catalog(profile=DEFAULT_PROFILE, protocol=None):
    return _catalog(profile, protocol, legacy=False)


def legacy_catalog(profile=DEFAULT_PROFILE, protocol=None):
    """The immutable v7 templates are only for validating historical evidence."""
    return _catalog(profile, protocol, legacy=True)


def _catalog(profile, protocol, *, legacy):
    from .wire import request_body

    if profile not in PROFILES or (protocol is not None and protocol not in PROTOCOLS):
        raise ValueError('请选择支持的测试套件和接口协议')
    cache_key = (profile, protocol, legacy)
    with _CATALOG_CACHE_LOCK:
        cached = _CATALOG_CACHE.get(cache_key)
    if cached is not None:
        return deepcopy(cached)
    rows = []
    single_requests = {}
    for template in (_V7_SUITES if legacy else SUITES)[profile]:
        current = template['protocol']
        if protocol is not None and current != protocol:
            continue
        item = deepcopy(template)
        item['id'] = current + '__' + item['id']
        item['name'] = '[' + PROTOCOLS[current] + '] ' + item['name']
        try:
            body = request_body({'model': 'preview'}, item, nonce='tvv-preview')
        except TypeError:
            body = request_body({'model': 'preview'}, item)
        field = ('max_output_tokens' if current == 'responses'
                 else 'max_completion_tokens' if 'max_completion_tokens' in body
                 else 'max_tokens')
        item['output_limit'] = {'field': field, 'sent': field in body}
        if field in body:
            item['output_limit']['value'] = body[field]
        item['summary_params'] = _summary_params(body, legacy=legacy)
        est_tokens = _estimate_input_tokens(item)
        item['est_input_tokens'] = est_tokens
        item['high_cost'] = est_tokens >= 100_000
        item['case_signature'] = case_signature(item)
        # Share only byte-identical one-step requests within the same protocol.
        # Multi-step controls and repeats must execute as a unit, even if the
        # first request happens to match an unrelated probe.
        if not legacy and item['steps'] == 1 and not item.get('rules', {}).get('dynamic_anchors'):
            identity = (current, json.dumps(body, ensure_ascii=False, sort_keys=True))
            prior = single_requests.setdefault(identity, item['id'])
            if prior != item['id']:
                item['request_key'] = prior
        rows.append(item)
    with _CATALOG_CACHE_LOCK:
        _CATALOG_CACHE[cache_key] = deepcopy(rows)
    return rows


def selected_ids(data):
    # Old drafts and replay requests used a task-wide protocol and unqualified IDs.
    legacy_protocol = data.get('protocol', 'openai')
    return list(dict.fromkeys(id if '__' in id else legacy_protocol + '__' + id
                             for id in data.get('case_ids', [])))


def _normalize_channel(raw, label='渠道号'):
    ch = str(raw or '').strip().lstrip('-')
    if not ch:
        return ''
    if len(ch) > 128 or not re.fullmatch(r'[0-9A-Za-z_.:-]+', ch):
        raise ValueError(f'{label}仅支持字母、数字及 - _ . : 字符（最多 128 位）')
    return ch


ARCHIVE_TAGS = {'official': '官方参考', 'platform': '常用平台', 'snapshot': '版本快照'}


def archive_classification(standard_model, source_kind):
    """Grouping labels are independent of the model and channel sent to the API."""
    model = standard_model or ''
    if len(model) > 300 or any(ord(c) < 32 for c in model):
        raise ValueError('标准模型名称最多 300 字，不能含控制字符')
    if source_kind not in (None, '', 'official', 'vendor'):
        raise ValueError('请选择有效的存档来源')
    return model.strip(), source_kind


def normalize(data):
    options = data.get('options', {})
    if 'output-tokens' in options:
        raise ValueError('输出上限已由各用例定义，请移除全局 output-tokens 参数')
    allowed_opts = {
        'operation', 'profile', 'reference', 'timeout', 'provider-name', 'channel',
        'archive-id', 'archive-name', 'archive-tag', 'archive-notes', 'skip-existing',
        'sync-archive-id', 'sync-archive-name', 'sync-archive-tag', 'allow-mixed', 'sync-mode',
        'archive-standard-model', 'archive-source-kind', 'sync-archive-standard-model', 'sync-archive-source-kind',
    }
    if set(options) - allowed_opts:
        raise ValueError('包含未支持的接口测试参数')
    operation = options.get('operation', 'direct')
    profile = options.get('profile', DEFAULT_PROFILE)
    if operation not in {'direct', 'record', 'compare', 'offline_compare'}:
        raise ValueError('请选择支持的接口测试方式')
    available = {c['id']: c for c in catalog(profile)}
    ids = selected_ids(data)
    if not ids or set(ids) - available.keys():
        raise ValueError('请选择当前测试套件支持的测试用例')
    normalized = dict(operation=operation, profile=profile, reference=str(options.get('reference') or '').strip())
    provider = options.get('provider-name', '').strip() or 'unknown'
    if not re.fullmatch(r'[\w .-]{1,200}', provider):
        raise ValueError('供应商名称最多 200 字，仅支持文字、数字、空格、点、连字符和下划线')
    normalized['provider-name'] = provider
    channel = _normalize_channel(options.get('channel'), '渠道号')
    if channel:
        normalized['channel'] = channel
    for key, default, high in [('timeout', DEFAULTS['timeout'], 900)]:
        raw = str(options.get(key, default))
        if not raw.isdigit() or not 1 <= int(raw) <= high:
            raise ValueError(f'{key} 应为 1–{high} 的整数')
        normalized[key] = str(int(raw))
    if operation == 'compare' and not normalized['reference']:
        raise ValueError('请选择基准接口存档或已采集的参考任务')
    if operation in {'direct', 'offline_compare'}:
        normalized.pop('reference', None)
    if options.get('allow-mixed') == '1':
        normalized['allow-mixed'] = '1'
    if 'sync-mode' in options:
        if options['sync-mode'] not in ('only_missing', 'safe_overwrite', 'keep_newer'):
            raise ValueError('同步策略无效')
        normalized['sync-mode'] = options['sync-mode']
    if operation == 'record':
        arc_id = str(options.get('archive-id') or '').strip()
        arc_name = str(options.get('archive-name') or '').strip()
        arc_tag = str(options.get('archive-tag') or '').strip()
        arc_notes = str(options.get('archive-notes') or '').strip()
        if arc_id:
            if len(arc_id) > 64 or not re.fullmatch(r'[0-9A-Za-z_-]+', arc_id):
                raise ValueError('目标存档 ID 格式无效')
            normalized['archive-id'] = arc_id
        if arc_name:
            if len(arc_name) > 120 or any(ord(c) < 32 for c in arc_name):
                raise ValueError('存档名称无效（最多 120 字且不能含控制字符）')
            normalized['archive-name'] = arc_name
        if arc_tag:
            if arc_tag not in ARCHIVE_TAGS:
                raise ValueError('存档标签无效')
            normalized['archive-tag'] = arc_tag
        if arc_notes:
            if len(arc_notes) > 500 or any(ord(c) < 32 and c not in '\n\r\t' for c in arc_notes):
                raise ValueError('存档备注无效（最多 500 字）')
            normalized['archive-notes'] = arc_notes
        if 'skip-existing' in options:
            raw_skip = str(options.get('skip-existing', '')).strip().lower()
            normalized['skip-existing'] = '0' if raw_skip in {'0', 'false', 'no'} else '1'
        elif arc_id:
            normalized['skip-existing'] = '1'
    if operation in {'compare', 'direct'}:
        sync_id = str(options.get('sync-archive-id') or '').strip()
        sync_name = str(options.get('sync-archive-name') or '').strip()
        sync_tag = str(options.get('sync-archive-tag') or '').strip()
        if sync_id:
            if len(sync_id) > 64 or not re.fullmatch(r'[0-9A-Za-z_-]+', sync_id):
                raise ValueError('同步目标存档 ID 格式无效')
            normalized['sync-archive-id'] = sync_id
        elif sync_name:
            if len(sync_name) > 120 or any(ord(c) < 32 for c in sync_name):
                raise ValueError('同步存档名称无效（最多 120 字且不能含控制字符）')
            normalized['sync-archive-name'] = sync_name
            if sync_tag:
                if sync_tag not in ARCHIVE_TAGS:
                    raise ValueError('同步存档标签无效')
                normalized['sync-archive-tag'] = sync_tag
    prefix = 'archive' if operation == 'record' else 'sync-archive'
    model_key, kind_key = prefix + '-standard-model', prefix + '-source-kind'
    standard_model, source_kind = archive_classification(options.get(model_key), options.get(kind_key))
    if model_key in options:
        normalized[model_key] = standard_model
    if kind_key in options:
        normalized[kind_key] = source_kind
    model = data.get('model', '').strip()
    if operation != 'offline_compare' and (not model or any(ord(c) < 32 for c in model)):
        raise ValueError('请填写有效模型名称')
    target_b = None
    if operation == 'direct':
        second = data.get('target_b') or {}
        second_model = second.get('model', '').strip()
        if not second.get('object_id') or not second_model or any(ord(c) < 32 for c in second_model):
            raise ValueError('请选择平台 B 的测试对象并填写模型名称')
        second_provider = second.get('provider_name', '').strip() or 'unknown'
        if not re.fullmatch(r'[\w .-]{1,200}', second_provider):
            raise ValueError('平台 B 供应商名称最多 200 字，仅支持文字、数字、空格、点、连字符和下划线')
        target_b = dict(object_id=second['object_id'], model=second_model, provider_name=second_provider)
        second_channel = _normalize_channel(second.get('channel'), '平台 B 渠道号')
        if second_channel:
            target_b['channel'] = second_channel
    protocols = [p for p in PROTOCOLS if any(available[id]['protocol'] == p for id in ids)]
    result = dict(mode='consistency', object_id=data.get('object_id', ''), model=model, protocols=protocols,
                  datasets=[], all=False, case_ids=ids, options=normalized, rules_version=VERSION)
    if target_b is not None:
        result['target_b'] = target_b
    return result


def case_signature(item):
    """Per-case signature decoupled from global suite VERSION and profile."""
    from .wire import request_body

    try:
        body = request_body({'model': 'deployment-alias'}, item, nonce='tvv-sig')
    except TypeError:
        body = request_body({'model': 'deployment-alias'}, item)
    canonical = {
        k: item[k] for k in ('id', 'protocol', 'kind', 'steps', 'overrides', 'rules', 'extra_body')
        if k in item
    }
    raw = [item['protocol'], canonical, body]
    return hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def signature(spec, item):
    from .wire import request_body

    # Endpoints, credentials and deployment aliases differ between the two sides.
    try:
        body = request_body({'model': 'deployment-alias'}, item, nonce='tvv-sig')
    except TypeError:
        body = request_body({'model': 'deployment-alias'}, item)
    return _task_digest(spec, item, body)


def _task_digest(spec, item, body, version=None):
    # Exclude dynamic display/computed metadata from item hash for stability.
    stable_item = {k: v for k, v in item.items() if k not in ('case_signature', 'est_input_tokens', 'high_cost', 'request_key')}
    raw = [VERSION if version is None else version, item['protocol'], spec['options']['profile'], stable_item, body]
    return hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def same_request_template(old, item):
    """Allow a rule-only change. Evidence replay separately checks every concrete step."""
    from .wire import request_body
    if not old or any(old.get(k) != item.get(k) for k in ('id','protocol','steps')):
        return False
    if item['steps'] > 1 and old['kind'] != item['kind']:
        return False
    def canonical(template):
        body = request_body({'model':'deployment-alias'}, template, nonce='tvv-sig')
        return json.dumps(body, sort_keys=True, ensure_ascii=False)
    return canonical(old) == canonical(item)


def matches_task_signature(spec, item, recorded):
    """Match the full task signature, including v7 probes from before per-case signatures."""
    if not recorded:
        return False
    if recorded == signature(spec, item):
        return True
    from .wire import request_body
    old = next((row for row in legacy_catalog(spec['options']['profile'], item['protocol'])
                if row['id'] == item['id']), None)
    if not same_request_template(old, item):
        return False
    # Earlier v7 used the fixed "canonical" nonce in the signature template.
    # The real nonce and every request step are checked separately during rebuild.
    nonces = ('tvv-sig', 'canonical') if item['kind'] == 'prefix_cache_probe' else ('tvv-sig',)
    return any(recorded == _task_digest(
        spec, old, request_body({'model': 'deployment-alias'}, old, nonce=nonce), version='7'
    ) for nonce in nonces)


def plan(spec):
    ids = selected_ids(spec)
    selected = [c for c in catalog(spec['options']['profile']) if c['id'] in ids]
    executions = {c.get('request_key', c['id']): c['steps'] for c in selected}
    side_mult = 0 if spec['options']['operation'] == 'offline_compare' else (2 if spec['options']['operation'] == 'direct' else 1)
    est_tokens_single = sum(
        {c.get('request_key', c['id']): c.get('est_input_tokens', 200 * c['steps']) for c in selected}.values()
    )
    return dict(cases=selected, requests_max=sum(executions.values()) * side_mult,
                request_groups=len(executions), defaults=DEFAULTS,
                est_input_tokens=est_tokens_single * side_mult,
                high_cost_count=sum(1 for c in selected if c.get('high_cost')),
                protocols=[p for p in PROTOCOLS if any(c['protocol'] == p for c in selected)],
                rules_version=VERSION, profile=PROFILES[spec['options']['profile']])
