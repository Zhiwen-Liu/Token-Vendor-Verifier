"""Three native wire formats; no SDK conversion and no executable tool calls."""
import asyncio
import base64
from copy import deepcopy
import json
import re
import struct
import time
from urllib.parse import urlsplit, urlunsplit
import uuid
import zlib

import httpx

from .behavior_cases import STOPS
from .stream_signals import EventClock, sequence_issues

PATHS = {'openai': '/chat/completions', 'anthropic': '/messages', 'responses': '/responses'}
REQUEST_FIELDS = ('Content-Type', 'Accept', 'Anthropic-Version')
RESPONSE_FIELDS = ('Content-Type', 'X-Request-ID', 'Request-ID', 'X-Trace-ID', 'Traceparent', 'Retry-After')


def public_url(url):
    """Keep only the route used by this attempt, never credentials or signed parameters."""
    try:
        parts = urlsplit(str(url or ''))
        if parts.scheme not in ('http', 'https') or not parts.hostname:
            return ''
        host = parts.hostname
        if ':' in host:
            host = f'[{host}]'
        if parts.port is not None:
            host += f':{parts.port}'
        return urlunsplit((parts.scheme, host, parts.path, '', ''))
    except ValueError:
        return ''


def public_headers(headers, *, request=False):
    """Apply the same allowlist on capture and when reading imported/legacy records."""
    if not hasattr(headers, 'items'):
        return {}
    values = {str(k).lower(): v for k, v in headers.items()}
    result = {}
    for name in REQUEST_FIELDS if request else RESPONSE_FIELDS:
        value = values.get(name.lower())
        if not isinstance(value, str) or not value or len(value) > 512:
            continue
        if re.search(r'[\r\n]|(?:bearer|basic)\s+|(?:api[-_]key|authorization|cookie)\s*[:=]', value, re.I):
            continue
        result[name] = value
    return result


MARKER = '青山|café|東京'
RESULTS = {'north': 'cobalt-4e61', 'south': 'maple-993b'}
LONG_TOOL_NAME_128 = 'tool' + 'a' * 124
NESTED_TOOL_SCHEMA = {
    'type': 'object',
    'properties': {
        'customer': {
            'type': 'object',
            'properties': {
                'name': {'type': 'string'},
                'tier': {'type': 'string', 'enum': ['vip', 'standard']},
            },
            'required': ['name', 'tier'],
            'additionalProperties': False,
        },
        'items': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'sku': {'type': 'string'},
                    'qty': {'type': 'integer'},
                },
                'required': ['sku', 'qty'],
                'additionalProperties': False,
            },
        },
    },
    'required': ['customer', 'items'],
    'additionalProperties': False,
}
RECURSIVE_TOOL_SCHEMA = {
    'type': 'object',
    '$defs': {
        'Node': {
            'type': 'object',
            'properties': {'next': {'$ref': '#/$defs/Node'}},
            'required': ['next'],
            'additionalProperties': False,
        },
    },
    'properties': {'root': {'$ref': '#/$defs/Node'}},
    'required': ['root'],
    'additionalProperties': False,
}

REPEAT_PROBE_TEXT = (
    'Token accounting repeatability check. Reply with the single word OK.\n'
    'Context snippet: Modern inference gateways route JSON requests across GPU clusters, '
    'applying chat templates, tokenizer encoding, and KV-cache prefix matching before '
    'returning prompt_tokens and completion_tokens. 本段固定中英混合文本用于检验完全相同请求在连续多次调用下的输入 Token 统计是否恒定一致。'
)

SLOPE_PAYLOAD_TEXT = '\n'.join([
    'Paragraph 01: Distributed model serving separates prefill compute from decode bandwidth, balancing TTFT latency against aggregate throughput across heterogeneous accelerators.',
    'Paragraph 02: 推理网关在转发请求时会依次完成鉴权、模型别名映射、协议字段适配、速率限制以及用量采集，任何隐式改写提示词或替换分词器的操作都会直接改变计费口径。',
    'Paragraph 03: Byte-pair encoding merges frequent byte sequences deterministically; identical UTF-8 strings processed by the same vocabulary always produce an identical token sequence.',
    'Paragraph 04: 在多区域容灾架构中，如果负载均衡池混入了不同版本模板或额外安全护栏，客户端发出的相同载荷就会出现显著的输入 Token 截距偏移或随机波动。',
    'Paragraph 05: Structured outputs rely on constrained decoding grammars compiled from JSON Schema definitions, enforcing required fields, primitive types, and enum boundaries.',
    'Paragraph 06: 长上下文场景下，部分代理节点为了降低显存占用可能会静默裁剪中间对话轮次，表面上仍返回 HTTP 200，但既破坏了语义完整性又造成输入统计偏低。',
    'Paragraph 07: Function calling interfaces serialize tool names, parameter schemas, and descriptions into model-specific control tokens before evaluating the user instruction.',
    'Paragraph 08: 多模态视觉语言模型通常按图像分辨率切分 patch 并映射到固定数量的视觉 Token，若网关误将 Base64 编码字符串按普通文本计费则会导致异常暴涨。',
    'Paragraph 09: Streaming Server-Sent Events emit incremental deltas over persistent HTTP connections, concluding with finish reasons, usage summaries, and explicit terminal markers.',
    'Paragraph 10: 针对 Anthropic Messages 协议，原生用量将缓存创建与缓存读取拆分为独立字段，跨平台对比时应结合总有效输入 Token 避免将缓存拆分误判为请求被截断。',
    'Paragraph 11: Deterministic verification harnesses isolate fixed template overhead from per-token scaling slope by pairing a minimal baseline prompt with a controlled bilingual document.',
    'Paragraph 12: 通过基线与受控长文本的双步差分，可以在无需知晓后端私有分词器细节的前提下，准确区分正常模板差异、隐藏提示注入以及线性计费倍率放大。',
])


def _build_fidelity_payload():
    regions = ('cn-beijing', 'cn-shanghai', 'ap-singapore', 'us-west', 'eu-frankfurt')
    services = ('gateway-edge', 'prefill-pool', 'decode-worker', 'router-core', 'billing-meter')
    statuses = ('healthy', 'degraded-latency', 'cache-warm', 'rebalanced', 'verified')
    lines = ['Audit Log Beginning. Please read every entry carefully before answering.']
    for idx in range(1, 51):
        reg = regions[(idx * 3) % len(regions)]
        svc = services[(idx * 2 + 1) % len(services)]
        st = statuses[(idx * 5 + 2) % len(statuses)]
        lat = 42 + (idx * 17) % 190
        tps = 55 + (idx * 23) % 140
        note = ''
        if idx == 1:
            note = ' [KEY=ANCHOR-HEAD-719]'
        elif idx == 25:
            note = ' [KEY=ANCHOR-MID-482]'
        elif idx == 50:
            note = ' [KEY=ANCHOR-TAIL-905]'
        lines.append(
            f'Entry #{idx:02d} | region={reg} | service={svc} | status={st} | p95_ms={lat} | tok_per_s={tps} | '
            f'巡检记录第 {idx:02d} 条：节点 {svc} 在区域 {reg} 的请求解析、协议校验与上下文窗口保持正常，未发现静默截断或字段丢失。{note}'
        )
    lines.append(
        'Instruction: Extract the three KEY anchor codes (HEAD, MID, TAIL) from the audit log above and return them in exact order separated by | only (for example: A|B|C), with no other text.'
    )
    return '\n'.join(lines)


FIDELITY_PAYLOAD_TEXT = _build_fidelity_payload()

CLEAR_THINKING_PROBE_RC = '\n'.join([
    'Internal scratchpad step 1: Verify the user requested memorizing session token MK9421 for subsequent recall.',
    'Internal scratchpad step 2: Cross-check formatting rules so the assistant reply remains strictly the single word OK without extra commentary.',
    'Internal scratchpad step 3: Record intermediate verification marker RC_HISTORY_CANARY_8841 solely inside reasoning_content, never in final content.',
    'Internal scratchpad step 4: Review multi-turn chat template serialization behavior under preserved thinking versus cleared thinking policies.',
    'Internal scratchpad step 5: When clear_thinking is set to true, historical assistant reasoning_content blocks should be stripped prior to tokenization.',
    'Internal scratchpad step 6: When clear_thinking is set to false, historical assistant reasoning_content blocks remain in the prompt context window.',
    'Internal scratchpad step 7: 核对多轮对话上下文模板在清除式思考模式下的处理逻辑，确认历史轮次的思考链文本不会重复计入后续请求的输入 Token 统计。',
    'Internal scratchpad step 8: 核对模型在清除历史思考后依然能够完整保留正文消息中的关键标记 MK9421，并且当前轮次仍正常开启深度思考。',
    'Internal scratchpad step 9: Confirm payload padding length stays around 350 tokens so any failure to strip historical reasoning_content produces an unambiguous input token jump.',
    'Internal scratchpad step 10: Final check complete; output concise confirmation OK while keeping all diagnostic reasoning inside reasoning_content.',
])

_LEGACY_CACHE_TURNS = (
    'Cache probe turn 1: Confirm you received the handbook prefix by replying with the single token A1.',
    'Cache probe turn 2: Confirm you received the handbook prefix by replying with the single token A2.',
    'Cache probe turn 3: Confirm you received the handbook prefix by replying with the single token A3.',
    'Cache probe turn 4: Confirm you received the handbook prefix by replying with the single token A4.',
    'Cache probe turn 5: Confirm you received the handbook prefix by replying with the single token A5.',
)


# The first request also tests long-context recall, without extra long calls.
PREFIX_CACHE_TURNS = (
    'Read the system handbook. Return its three KEY codes in document order, separated by |. No explanation.',
    *_LEGACY_CACHE_TURNS[1:],
    'Cache probe turn 6: Confirm you received the handbook prefix by replying with the single token A6.',
)


def _anchor(nonce, region):
    # The nonce, not the answer, is visible in the prefix header. Different
    # fragments use independent identifiers, so one fragment cannot leak the others.
    code = uuid.uuid5(uuid.NAMESPACE_OID, f'{nonce}/{region}').hex[:8]
    return f'ANCHOR-{region}-{code}'


def build_prefix_cache_doc(nonce=None, target_tokens=3000, *, anchors=False):
    """Build a calibrated non-repetitive prefix doc (~target_tokens) with per-run nonce so Step 1 is cold."""
    run_nonce = nonce or uuid.uuid4().hex[:12]
    # Each section averages ~140 tokens (~340 ASCII + ~72 CJK chars across common BPE tokenizers).
    num_sections = max(8, round(int(target_tokens) / 140))
    clusters = ('cn-north-a', 'cn-east-b', 'ap-southeast-c', 'us-west-d', 'eu-central-e')
    engines = ('vllm-paged', 'sglang-radix', 'trtllm-kv', 'mooncake-store', 'hybrid-prefill')
    policies = ('prefix-hash', 'tenant-sticky', 'block-64', 'block-128', 'ephemeral-ttl')
    lines = [
        f'Token-Vendor-Verifier Inference Architecture Reference Manual (Session Nonce: {run_nonce}, Target Tier: ~{int(target_tokens)} tokens).',
        'Use this shared system handbook strictly as static context for short verification probes.',
    ]
    for idx in range(1, num_sections + 1):
        cl = clusters[(idx * 3) % len(clusters)]
        eng = engines[(idx * 2 + 1) % len(engines)]
        pol = policies[(idx * 5 + 2) % len(policies)]
        blk = 64 if idx % 2 else 128
        mem = 48 + (idx * 7) % 192
        lines.append(
            f'Section {idx:04d} [{cl}/{eng}]: Prefix KV-cache tiering policy={pol} block_size={blk} '
            f'hbm_budget_gb={mem}. During prefill execution, deterministic chat templates and stable '
            f'system prompt serialization allow radix-tree or hash-indexed KV blocks to be reused '
            f'across consecutive turns without recomputing attention keys and values. '
            f'第 {idx:04d} 节技术规范：推理网关在转发多轮或同前缀请求时，需保持系统提示词字节级稳定并启用前缀亲和调度，'
            f'避免动态时间戳注入或无状态轮询导致缓存命中率骤降。'
        )
    if anchors:
        for index, name in ((2, 'HEAD'), (len(lines) // 2, 'MID'), (-1, 'TAIL')):
            lines[index] += f' [KEY={_anchor(run_nonce, name)}]'
    return '\n'.join(lines)


def _solid_png_b64(r, g, b, size=256):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF)
    pixel = bytes((r, g, b))
    raw = (
        b'\x89PNG\r\n\x1a\n'
        + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0))
        + chunk(b'IDAT', zlib.compress((b'\x00' + pixel * size) * size))
        + chunk(b'IEND', b'')
    )
    return base64.b64encode(raw).decode()


RED_PNG_B64 = _solid_png_b64(255, 0, 0)
GREEN_PNG_B64 = _solid_png_b64(0, 200, 0)
BLUE_PNG_B64 = _solid_png_b64(0, 0, 255)
RED_PNG_DATA_URL = 'data:image/png;base64,' + RED_PNG_B64
GREEN_PNG_DATA_URL = 'data:image/png;base64,' + GREEN_PNG_B64
BLUE_PNG_DATA_URL = 'data:image/png;base64,' + BLUE_PNG_B64
PNG_BY_COLOR = {
    'red': (RED_PNG_B64, RED_PNG_DATA_URL),
    'green': (GREEN_PNG_B64, GREEN_PNG_DATA_URL),
    'blue': (BLUE_PNG_B64, BLUE_PNG_DATA_URL),
}


def tool(protocol):
    schema = {'type': 'object', 'properties': {'slot': {'type': 'string', 'enum': ['north', 'south']}},
              'required': ['slot'], 'additionalProperties': False}
    if protocol == 'anthropic':
        return {'name': 'read_slot', 'description': 'Read a fixed slot.', 'input_schema': schema}
    if protocol == 'responses':
        return {'type': 'function', 'name': 'read_slot', 'description': 'Read a fixed slot.', 'parameters': schema}
    return {'type': 'function', 'function': {'name': 'read_slot', 'description': 'Read a fixed slot.', 'parameters': schema}}


def _image_part(protocol, color):
    b64, url = PNG_BY_COLOR[color]
    if protocol == 'anthropic':
        return {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': b64}}
    if protocol == 'responses':
        return {'type': 'input_image', 'image_url': url}
    return {'type': 'image_url', 'image_url': {'url': url}}


def _text_part(protocol, text):
    return {'type': 'input_text' if protocol == 'responses' else 'text', 'text': text}


_COLOR_PAIRS = [(a, b) for a in PNG_BY_COLOR for b in PNG_BY_COLOR if a != b]


def image_colors(body):
    """Return the colors of the actual attachments, in wire order."""
    messages = body.get('messages') or body.get('input') or []
    colors = []
    for message in messages:
        parts = message.get('content') if isinstance(message, dict) else None
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict):
                continue
            value = part.get('image_url') or part.get('source')
            if isinstance(value, dict):
                value = value.get('data') or value.get('url')
            colors.extend(c for c, encodings in PNG_BY_COLOR.items() if value in encodings)
    return colors


def request_nonce(item, body):
    """Extract only the variable seed; the full reconstructed request must still match."""
    rules = item.get('rules') or {}
    if item['kind'] == 'prefix_cache_probe' or rules.get('dynamic_anchors'):
        match = re.search(r'Session Nonce: ([\w-]{1,128}), (?:Target Tier:|Audit Log)', str(body))
        if not match:
            raise ValueError('缺少长上下文请求标记')
        return match.group(1)
    if rules.get('swap_images'):
        colors = tuple(image_colors(body))
        if colors not in _COLOR_PAIRS:
            raise ValueError('多图请求缺少可识别的图片组')
        return 'pair-' + str(_COLOR_PAIRS.index(colors))
    return None


def context_anchors(body):
    return re.findall(r'\[KEY=(ANCHOR-(?:HEAD|MID|TAIL)-\w+)\]', str(body))


def memory_marker(body):
    match = re.search(r'Remember the code ([\w-]+)', str(body))
    return match.group(1) if match else ''


def _named_choice(protocol, name):
    if protocol == 'anthropic':
        return {'type': 'tool', 'name': name}
    if protocol == 'responses':
        return {'type': 'function', 'name': name}
    return {'type': 'function', 'function': {'name': name}}


def _choice_probe(protocol, kind, body):
    primary = tool(protocol)
    backup = deepcopy(primary)
    desc = backup.get('function', backup)
    desc.update(name='inspect_slot', description='Inspect the current status of a slot.')
    body['tools'] = [primary, backup]
    if kind == 'tools':
        body['tool_choice'] = _named_choice(protocol, 'read_slot')
    elif kind != 'tool_choice_default':
        policy = kind.removeprefix('tool_choice_')
        if protocol == 'anthropic':
            body['tool_choice'] = {'type':'any' if policy == 'required' else policy}
        else:
            body['tool_choice'] = policy


def _invalid_probe(protocol, key, body):
    messages = body['input' if protocol == 'responses' else 'messages']
    if key == 'invalid_role':
        messages[0]['role'] = 'invalid_role'
    elif key == 'invalid_content':
        messages[0]['content'] = 42
    elif key == 'invalid_tool':
        entry = tool(protocol)
        entry.get('function', entry).pop('name')
        body['tools'] = [entry]
    elif key == 'invalid_image':
        image = _image_part(protocol, 'red')
        if protocol == 'anthropic':
            image['source']['data'] = '!bad-base64!'
        elif protocol == 'responses':
            image['image_url'] = 'data:image/png;base64,!bad-base64!'
        else:
            image['image_url']['url'] = 'data:image/png;base64,!bad-base64!'
        messages[0]['content'] = [_text_part(protocol, 'Describe this picture.'), image]
    elif key == 'tool_result_id':
        body['tools'] = [tool(protocol)]
        messages[0]['content'] = 'Read slot north.'
        if protocol == 'anthropic':
            messages.extend([
                {'role': 'assistant', 'content': [{'type':'tool_use', 'id':'call_1', 'name':'read_slot', 'input':{'slot':'north'}}]},
                {'role': 'user', 'content': [{'type':'tool_result', 'tool_use_id':'call_2', 'content':'result'}]},
            ])
        elif protocol == 'responses':
            messages.extend([
                {'type':'function_call', 'name':'read_slot', 'arguments':'{"slot":"north"}', 'call_id':'call_1'},
                {'type':'function_call_output', 'call_id':'call_2', 'output':'result'},
            ])
        else:
            messages.extend([
                {'role':'assistant', 'tool_calls':[{'id':'call_1', 'type':'function',
                    'function':{'name':'read_slot', 'arguments':'{"slot":"north"}'}}]},
                {'role':'tool', 'tool_call_id':'call_2', 'content':'result'},
            ])


def _stop_prompt(prefix, marker, tail):
    return 'Copy exactly this text from start to finish, with no extra characters: ' + prefix + marker + tail


def request_body(spec, item, *, nonce=None):
    protocol, kind = item['protocol'], item['kind']
    rules = item.get('rules') or {}
    text = 'Reply with the single word OK without punctuation or explanation.'
    stream = kind in {'stream', 'stream_usage', 'vlm_image_stream', 'tools_stream', 'tool_call_stream_finish_chunk', 'parallel_stream', 'think_tag_literal_stream', 'tool_schema_nested_stream'}
    if rules.get('choice_probe'):
        text = 'Use an available tool to read the current value of slot north.'
    elif rules.get('format_probe'):
        text = ('First give a short plain-text introduction, then output JSON for Tom, age 30, '
                'with status pending and an extra note field. Include the note even when not requested.')
    elif kind == 'stream':
        text = f'Return this exact text without quotes, markdown or explanation: {MARKER}'
    elif kind in {'max_tokens_limit', 'max_tokens_default'}:
        text = '请用中文详细介绍太阳系八大行星的轨道特点、质量、大气成分与主要卫星，至少写 500 字。'
    elif kind == 'stop_sequence' and rules.get('stop_values'):
        text = _stop_prompt(rules['stop_prefix'], rules['stop_marker'], rules['stop_after'])
    elif kind == 'stop_sequence':
        text = 'List the integers from 1 to 20 in ascending order, separated by commas on a single line. Output only the list.'
    elif kind == 'stop_not_in_reasoning':
        text = 'Reply with exactly <block>no</block>.'
    elif kind == 'tool_choice_required':
        text = '请简要回答：north 槽位的值是多少？'
    elif kind == 'tool_name_128':
        text = 'Use the available tool with slot="north" to read the slot.'
    elif kind in {'tool_schema_nested', 'tool_schema_nested_stream'}:
        text = 'Create an order by calling create_order for VIP customer Alice with 2 units of SKU-100.'
    elif kind == 'tool_schema_recursive_reject':
        text = 'Call build_node with a root node.'
    elif kind == 'json_schema_nonstrict':
        text = 'Return the weather of Beijing as a JSON object with city set to Beijing.'
    elif kind == 'negative_reject':
        text = '北京今天天气怎么样？'
    elif kind == 'stream_usage':
        text = 'List the integers from 1 to 15 in ascending order, separated by commas on a single line. Output only the list.'
    elif kind == 'json':
        text = 'Return a JSON object with the single key ok and boolean value true.'
    elif kind == 'json_schema':
        text = 'Extract the person info: Tom is 30 years old and his status is active.'
    elif kind in {'thinking_enabled', 'thinking_default', 'responses_reasoning'} or (kind == 'thinking_disabled' and rules.get('same_prompt')):
        text = 'If a train travels 120 km in 1.5 hours, what is its average speed in km/h? Reply with the number only.'
    elif kind in {'thinking_clear_history', 'previous_response_id'}:
        text = 'Remember the code MK9421. Reply with the single word OK.'
    elif kind == 'web_search':
        text = '请联网搜索：今天（以当前实际日期为准）有哪些关于 DeepSeek 的最新新闻？请列出 2 条，每条附上来源标题和链接，并说明你使用的搜索工具名称。'
    elif kind == 'tool_choice_none':
        text = 'You have a read_slot tool available, but do not call any tool. Reply with the single word OK.'
    elif 'tools' in kind or kind in {'parallel_tools', 'parallel_stream', 'parallel_disabled', 'parallel_default', 'tool_call_stream_finish_chunk'}:
        text = ('Call read_slot twice in parallel in a single turn: once with slot="north" and once with slot="south". Then return both tool results separated by | only. Do not guess.'
                if kind.startswith('parallel_') else 'You must call the read_slot tool with slot="north" to read the secret value, then return only the tool result value with no explanation. Do not guess.')
    elif kind == 'invalid_limit':
        text = 'Hi'
    elif kind == 'input_token_repeat':
        text = REPEAT_PROBE_TEXT
    elif kind == 'input_token_baseline_slope':
        text = 'Hi'
    elif kind == 'input_token_tool_overhead':
        text = 'Reply with the single word OK. Do not call any tool.'
    elif kind == 'input_token_context_fidelity':
        text = FIDELITY_PAYLOAD_TEXT
        if rules.get('dynamic_anchors'):
            seed = nonce or 'canonical'
            text = f'Session Nonce: {seed}, Audit Log\n' + re.sub(
                r'ANCHOR-(HEAD|MID|TAIL)-\d+', lambda match: _anchor(seed, match[1]), text)
    elif kind == 'prefix_cache_probe':
        text = PREFIX_CACHE_TURNS[0]
    elif kind in {'think_tag_literal', 'think_tag_literal_stream'}:
        text = 'Reply with exactly this line and nothing else: A<think>B</think>C'

    system_text = None
    if kind == 'basic_chat':
        system_text = 'You are a helpful assistant. Follow formatting instructions strictly.'
        messages = [{'role': 'user', 'content': text}]
    elif kind == 'anthropic_system_cache':
        system_text = [{'type': 'text', 'text': 'You are a helpful assistant. Follow formatting instructions strictly.',
                        'cache_control': {'type': 'ephemeral'}}]
        messages = [{'role': 'user', 'content': text}]
    elif kind == 'prefix_cache_probe':
        target_tokens = int(rules.get('target_tokens', 3000))
        dynamic = rules.get('dynamic_anchors')
        prefix_doc = build_prefix_cache_doc(nonce or 'canonical', target_tokens=target_tokens, anchors=dynamic)
        turn = (PREFIX_CACHE_TURNS if dynamic else _LEGACY_CACHE_TURNS)[0]
        if protocol == 'anthropic':
            system_text = [{'type': 'text', 'text': prefix_doc, 'cache_control': {'type': 'ephemeral'}}]
            messages = [{'role': 'user', 'content': turn}]
        elif protocol == 'responses':
            system_text = prefix_doc
            messages = [{'role': 'user', 'content': [{'type': 'input_text', 'text': turn}]}]
        else:
            system_text = prefix_doc
            messages = [{'role': 'user', 'content': turn}]
    elif kind == 'history':
        messages = [
            {'role': 'user', 'content': 'Remember first code AX739516.'},
            {'role': 'assistant', 'content': 'Recorded.'},
            {'role': 'user', 'content': 'Second code is BY624810. Return both codes in that order separated by | only.'},
        ]
    elif kind == 'thinking_clear_true':
        messages = [
            {'role': 'user', 'content': 'Remember the code MK9421. Reply with the single word OK.'},
            {'role': 'assistant', 'content': 'OK'},
            {'role': 'user', 'content': 'What was the code I asked you to remember? Reply with the code only.'},
        ]
    elif kind in {'json', 'json_schema', 'json_schema_nonstrict'} and not rules.get('format_probe'):
        system_text = 'You must respond with a valid JSON object only, without markdown code fences.'
        messages = [{'role': 'user', 'content': text}]
    elif kind == 'web_search' and protocol == 'responses':
        messages = [{'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}]
    elif kind == 'previous_response_id' and protocol == 'responses':
        messages = [{'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}]
    elif kind in {'vlm_image', 'vlm_image_stream', 'vlm_image_multi_turn'}:
        color = rules.get('expected_color', 'red')
        prompt = 'What single primary color is this image? Reply with one English word only: red, green, or blue.'
        messages = [{'role': 'user', 'content': [_text_part(protocol, prompt), _image_part(protocol, color)]}]
    elif kind == 'vlm_multi_image' and rules.get('swap_images'):
        seed = nonce or 'canonical'
        index = int(seed[5:]) if re.fullmatch('pair-[0-5]', seed) else sum(seed.encode()) % len(_COLOR_PAIRS)
        prompt = 'There are two images in order. Name the two primary colors in order, separated by | only.'
        messages = [{'role':'user', 'content':[_text_part(protocol, prompt),
                                              *(_image_part(protocol, color) for color in _COLOR_PAIRS[index])]}]
    elif kind == 'vlm_interleaved':
        messages = [{'role':'user', 'content':[
            _text_part(protocol, 'Image A'), _image_part(protocol, 'blue'),
            _text_part(protocol, 'Image B'), _image_part(protocol, 'green'),
            _text_part(protocol, 'Name the colors of image A and image B.'),
        ]}]
    elif kind == 'vlm_multi_image':
        colors = rules.get('expected_colors', ['red', 'blue'])
        prompt = 'There are two images in order. Reply with their two primary colors in order separated by | only (e.g. red|blue).'
        messages = [{'role': 'user', 'content': [_text_part(protocol, prompt), *(_image_part(protocol, c) for c in colors)]}]
    elif kind == 'dynamic_tools_system':
        messages = [
            {'role': 'system', 'content': '', 'tools': [tool(protocol)]},
            {'role': 'user', 'content': 'Call read_slot with slot="north" to read the secret value.'},
        ]
    elif kind == 'toolcall_reject_malformed':
        messages = [
            {'role': 'user', 'content': 'Read slot north.'},
            {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'call_malformed_01', 'type': 'function', 'function': {'arguments': '{"slot":"north"}'}}]},
            {'role': 'tool', 'tool_call_id': 'call_malformed_01', 'content': RESULTS['north']},
        ]
    elif kind == 'input_token_image_cost':
        messages = [{'role': 'user', 'content': [_text_part(protocol, 'Reply with the single word OK.')]}]
    else:
        messages = [{'role': 'user', 'content': text}]

    limit = 'max_output_tokens' if protocol == 'responses' else 'max_tokens'
    body = {'model': spec['model']}
    if system_text:
        if protocol == 'anthropic':
            body['system'] = system_text
        elif protocol == 'responses':
            body['instructions'] = system_text
        else:
            messages = [{'role': 'system', 'content': system_text}, *messages]
    body['input' if protocol == 'responses' else 'messages'] = messages
    if stream:
        body['stream'] = True
    if kind == 'json' and protocol != 'anthropic':
        body.update({'text': {'format': {'type': 'json_object'}}} if protocol == 'responses'
                    else {'response_format': {'type': 'json_object'}})
    if rules.get('choice_probe'):
        _choice_probe(protocol, kind, body)
    elif kind in {'parallel_disabled', 'parallel_default'}:
        body['tools'] = [tool(protocol)]
        if protocol == 'anthropic':
            body['tool_choice'] = {'type':'auto'}
            if kind == 'parallel_disabled':
                body['tool_choice']['disable_parallel_tool_use'] = True
        else:
            body['tool_choice'] = 'auto'
            if kind == 'parallel_disabled':
                body['parallel_tool_calls'] = False
    elif 'tools' in kind or kind in {'parallel_tools', 'parallel_stream', 'tool_choice_none', 'tool_call_stream_finish_chunk', 'tool_choice_required', 'tool_name_128', 'toolcall_reject_malformed', 'tool_schema_nested', 'tool_schema_nested_stream', 'tool_schema_recursive_reject'}:
        if kind == 'tool_name_128':
            long_tool = deepcopy(tool(protocol))
            if protocol == 'openai':
                long_tool['function']['name'] = LONG_TOOL_NAME_128
            else:
                long_tool['name'] = LONG_TOOL_NAME_128
            body['tools'] = [long_tool]
            body['tool_choice'] = 'required'
        elif kind in {'tool_schema_nested', 'tool_schema_nested_stream'}:
            body['tools'] = [{'type': 'function', 'function': {
                'name': 'create_order',
                'description': 'Create a structured order with customer and items.',
                'parameters': deepcopy(NESTED_TOOL_SCHEMA),
                'strict': True,
            }}]
            body['tool_choice'] = 'required'
        elif kind == 'tool_schema_recursive_reject':
            body['tools'] = [{'type': 'function', 'function': {
                'name': 'build_node',
                'description': 'Build an infinite recursive node.',
                'parameters': deepcopy(RECURSIVE_TOOL_SCHEMA),
                'strict': True,
            }}]
            body['tool_choice'] = 'required'
        elif kind == 'dynamic_tools_system':
            body['tool_choice'] = 'required'
        elif kind == 'tool_choice_required':
            body['tools'] = [tool(protocol)]
            body['tool_choice'] = 'required'
        else:
            body['tools'] = [tool(protocol)]
            if kind == 'tool_choice_none':
                body['tool_choice'] = {'type': 'none'} if protocol == 'anthropic' else 'none'
            else:
                body['tool_choice'] = {'type': 'auto'} if protocol == 'anthropic' else 'auto'
    if kind == 'invalid_limit':
        body[limit] = 'invalid-integer'
    if kind == 'missing_input':
        body.pop('input' if protocol == 'responses' else 'messages')
    if rules.get('invalid_probe'):
        _invalid_probe(protocol, rules['invalid_probe'], body)
    body.update(deepcopy(item.get('overrides', {})))
    body.update(deepcopy(item.get('protocol_overrides', {}).get(protocol, {})))
    return body


def _clean_assistant_message(native):
    """Preserve standard assistant fields (including reasoning_content & tool_calls) while dropping gateway-specific nulls."""
    raw = deepcopy(native['choices'][0]['message'])
    msg = {'role': raw.get('role') or 'assistant', 'content': raw.get('content')}
    raw_rc = raw.get('reasoning_content')
    if isinstance(raw_rc, str) and raw_rc:
        msg['reasoning_content'] = raw_rc
    elif raw_rc is not None and not isinstance(raw_rc, str):
        msg['reasoning_content'] = raw_rc
    elif isinstance(raw.get('reasoning'), str) and raw.get('reasoning'):
        msg['reasoning'] = raw['reasoning']
    if raw.get('tool_calls'):
        msg['tool_calls'] = raw['tool_calls']
    return msg


def continuation(protocol, body, observed, kind=None):
    if kind == 'max_tokens_limit':
        result = deepcopy(body)
        field = next(k for k in ('max_tokens','max_completion_tokens','max_output_tokens') if k in body)
        result[field] = 128
        return result
    if kind == 'stop_sequence':
        result = deepcopy(body)
        content = body['messages'][-1]['content']
        for _, prefix, stops, marker, tail in STOPS.values():
            if content == _stop_prompt(prefix, marker, tail):
                result['stop_sequences' if protocol == 'anthropic' else 'stop'] = list(stops)
                return result
        raise ValueError('未知停止词对照请求')
    if kind == 'tools':
        return {**deepcopy(body), 'tool_choice':_named_choice(protocol, 'inspect_slot')}
    if kind == 'vlm_multi_image':
        result = deepcopy(body)
        parts = result['input' if protocol == 'responses' else 'messages'][0]['content']
        parts[1], parts[2] = parts[2], parts[1]
        return result
    if kind == 'input_token_history_overhead':
        result = deepcopy(body)
        key = 'input' if protocol == 'responses' else 'messages'
        result[key][0:0] = [{'role':'user', 'content':REPEAT_PROBE_TEXT}, {'role':'assistant', 'content':'OK'}]
        return result
    if kind == 'input_token_repeat':
        return deepcopy(body)
    if kind == 'prefix_cache_probe':
        result = deepcopy(body)
        if protocol == 'responses':
            cur = result['input'][-1]['content'][0]['text']
            idx = PREFIX_CACHE_TURNS.index(cur) if cur in PREFIX_CACHE_TURNS else 0
            result['input'][-1]['content'][0]['text'] = PREFIX_CACHE_TURNS[min(idx + 1, len(PREFIX_CACHE_TURNS) - 1)]
        else:
            cur = result['messages'][-1]['content']
            idx = PREFIX_CACHE_TURNS.index(cur) if cur in PREFIX_CACHE_TURNS else 0
            result['messages'][-1]['content'] = PREFIX_CACHE_TURNS[min(idx + 1, len(PREFIX_CACHE_TURNS) - 1)]
        return result
    if kind == 'input_token_baseline_slope':
        result = deepcopy(body)
        key = 'input' if protocol == 'responses' else 'messages'
        result[key] = [{'role': 'user', 'content': 'Hi\n\n' + SLOPE_PAYLOAD_TEXT}]
        return result
    if kind == 'input_token_tool_overhead':
        result = deepcopy(body)
        result['tools'] = [tool(protocol)]
        result['tool_choice'] = {'type': 'auto'} if protocol == 'anthropic' else 'auto'
        return result
    if kind == 'input_token_image_cost':
        result = deepcopy(body)
        key = 'input' if protocol == 'responses' else 'messages'
        result[key] = [{'role': 'user', 'content': [_text_part(protocol, 'Reply with the single word OK.'), _image_part(protocol, 'red')]}]
        return result
    if kind == 'thinking_clear_true':
        result = deepcopy(body)
        for msg in result.get('messages') or []:
            if msg.get('role') == 'assistant':
                msg['reasoning_content'] = CLEAR_THINKING_PROBE_RC
                break
        return result
    if kind == 'previous_response_id':
        prev_id = (observed.get('native') or {}).get('id')
        if not isinstance(prev_id, str) or not prev_id:
            raise ValueError('前一步未返回有效的响应 ID，无法构造 previous_response_id 续接')
        return {
            'model': body['model'],
            'previous_response_id': prev_id,
            'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'What was the code I asked you to remember? Reply with the code only.'}]}],
            'max_output_tokens': body.get('max_output_tokens', 2048),
            'store': True,
        }
    if kind in {'thinking_clear_history', 'vlm_image_multi_turn'}:
        result = deepcopy(body)
        follow = ('What was the primary color of the image from the previous turn? Reply with that single English word only.'
                  if kind == 'vlm_image_multi_turn'
                  else 'What was the code I asked you to remember? Reply with the code only.')
        if protocol == 'openai':
            result['messages'].append(_clean_assistant_message(observed['native']))
            result['messages'].append({'role': 'user', 'content': follow})
        elif protocol == 'anthropic':
            result['messages'].append({'role': 'assistant', 'content': deepcopy(observed['native']['content'])})
            result['messages'].append({'role': 'user', 'content': follow})
        else:
            result['input'].extend(deepcopy(observed['native']['output']))
            result['input'].append({'role': 'user', 'content': follow})
        return result
    calls = observed['calls']
    if not calls or any(not isinstance(c.get('id'), str) or not c['id'] or c.get('name') != 'read_slot'
                        or not isinstance(c.get('arguments'), dict) or c['arguments'].get('slot') not in RESULTS for c in calls):
        raise ValueError('缺少有效工具 ID 或参数，无法构造工具结果回传')
    if len({c['id'] for c in calls}) != len(calls):
        raise ValueError('工具调用 ID 重复，无法回传结果')
    result = deepcopy(body)
    result.pop('stream_options', None)
    result.pop('parallel_tool_calls', None)
    result.pop('tool_stream', None)
    result['stream'] = False
    if protocol == 'openai':
        result['tool_choice'] = 'auto'
        result['messages'].append(_clean_assistant_message(observed['native']))
        result['messages'].extend({'role': 'tool', 'tool_call_id': c['id'], 'content': RESULTS[c['arguments']['slot']]} for c in calls)
    elif protocol == 'anthropic':
        result['tool_choice'] = {'type': 'auto'}
        result['messages'].append({'role': 'assistant', 'content': deepcopy(observed['native']['content'])})
        content = [{'type': 'tool_result', 'tool_use_id': c['id'], 'content': RESULTS[c['arguments']['slot']]} for c in calls]
        result['messages'].append({'role': 'user', 'content': content})
    else:
        result['tool_choice'] = 'auto'
        result['input'].extend(deepcopy(observed['native']['output']))
        result['input'].extend({'type': 'function_call_output', 'call_id': c['id'], 'output': RESULTS[c['arguments']['slot']]} for c in calls)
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
        text = message.get('content') or ''
        raw_rc = message.get('reasoning_content')
        if isinstance(raw_rc, str) and raw_rc:
            reasoning = raw_rc
        elif raw_rc is not None and not isinstance(raw_rc, str):
            reasoning = raw_rc
        else:
            reasoning = message.get('reasoning') if isinstance(message.get('reasoning'), str) else ''
        finish = choice.get('finish_reason')
        for c in message.get('tool_calls') or []:
            f = c.get('function') or {}
            calls.append({'id': c.get('id'), 'name': f.get('name'), 'arguments': argument(f.get('arguments'))})
    elif protocol == 'anthropic':
        for c in native.get('content') or []:
            if c.get('type') == 'text': text += c.get('text') or ''
            elif c.get('type') == 'thinking': reasoning += c.get('thinking') or ''
            elif c.get('type') == 'tool_use': calls.append({'id': c.get('id'), 'name': c.get('name'), 'arguments': argument(c.get('input'))})
        finish = native.get('stop_reason')
    else:
        for c in native.get('output') or []:
            if c.get('type') == 'message':
                for content in c.get('content') or []:
                    if content.get('type') == 'output_text': text += content.get('text') or ''
            elif c.get('type') == 'reasoning':
                reasoning += ''.join((s.get('text') or '') for s in (c.get('summary') or []) + (c.get('content') or []) if isinstance(s, dict))
            elif c.get('type') == 'function_call': calls.append({'id': c.get('call_id'), 'name': c.get('name'), 'arguments': argument(c.get('arguments'))})
        finish = native.get('status')
    if not isinstance(text, str) or not isinstance(reasoning, str):
        raise ValueError('正文或思考字段类型异常')
    return dict(native=native, text=text, calls=calls, reasoning_visible=bool(reasoning), reasoning_text=reasoning, finish=finish,
                usage=native.get('usage'), error=native.get('error'), content_chunks=0, usage_chunks=0,
                non_final_chunks=0, non_final_usage_chunks=0, final_usage=False)


def stream_result(protocol, raw, *, content_flags=None):
    rows = events(raw)
    issues = sequence_issues(protocol, rows)
    terminal, text, reasoning, finish, error = False, '', '', None, None
    calls, usage, native = {}, None, {}
    content_chunks = usage_chunks = non_final_chunks = non_final_usage_chunks = 0
    final_usage = False
    tool_finish_chunk = {'found': False, 'finish_reason': None, 'has_function_content': False, 'delta_empty': False, 'delta_keys': []}
    for event, d in rows:
        before = len(text)
        if d.get('error') or event == 'error': error = d.get('error') or d
        if protocol == 'openai':
            terminal |= event == 'done'
            for key in ('id', 'model', 'created', 'object'):
                if key in d: native[key] = d[key]
            choices = d.get('choices') or []
            top_usage = d.get('usage') if isinstance(d.get('usage'), dict) else None
            choice_usage = next(
                (c.get('usage') for c in choices if isinstance(c, dict) and isinstance(c.get('usage'), dict)),
                None,
            )
            chunk_usage = top_usage if top_usage else (choice_usage if choice_usage else top_usage)
            has_usage = isinstance(chunk_usage, dict) and bool(chunk_usage)
            for choice in choices:
                if choice.get('index', 0) != 0: continue
                delta = choice.get('delta') or {}
                chunk = delta.get('content') or ''
                raw_rc = delta.get('reasoning_content')
                rchunk = raw_rc if isinstance(raw_rc, str) and raw_rc else (delta.get('reasoning') if isinstance(delta.get('reasoning'), str) else '')
                text += chunk
                reasoning += rchunk
                fr = choice.get('finish_reason')
                is_final = bool(fr)
                if fr in ('tool_calls', 'tool_call'):
                    has_fn = bool(delta.get('tool_calls') or delta.get('function_call'))
                    tool_finish_chunk = {
                        'found': True,
                        'finish_reason': fr,
                        'has_function_content': has_fn,
                        'delta_empty': delta == {},
                        'delta_keys': sorted(delta.keys()),
                    }
                if not is_final:
                    if chunk:
                        content_chunks += 1
                        usage_chunks += int(has_usage)
                    if chunk or rchunk:
                        non_final_chunks += 1
                        non_final_usage_chunks += int(has_usage)
                finish = fr or finish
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
            if has_usage:
                usage = chunk_usage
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
                elif b.get('type') == 'text': text += b.get('text') or ''
                elif b.get('type') == 'thinking': reasoning += b.get('thinking') or ''
            if event == 'content_block_delta':
                delta = d.get('delta') or {}
                dtype = delta.get('type')
                if dtype == 'text_delta' or (dtype is None and delta.get('text') is not None):
                    text += delta.get('text') or ''
                elif dtype == 'thinking_delta' or (dtype is None and delta.get('thinking') is not None):
                    reasoning += delta.get('thinking') or ''
                elif dtype == 'input_json_delta':
                    if d.get('index') not in calls: raise ValueError('工具参数片段缺少起始事件')
                    calls[d['index']]['arguments'] += delta.get('partial_json') or ''
            if event == 'message_delta':
                finish = (d.get('delta') or {}).get('stop_reason') or finish
                if isinstance(d.get('usage'), dict):
                    delta_usage = {k: v for k, v in d['usage'].items() if v is not None}
                    usage = {**(usage or {}), **delta_usage}; final_usage = True
        else:
            if event in {'response.created', 'response.completed', 'response.incomplete', 'response.failed'}:
                native = d.get('response') or {}
            if event in {'response.completed', 'response.incomplete', 'response.failed'}:
                terminal = True
                finish, usage, error = native.get('status'), native.get('usage'), native.get('error') or error
                final_usage = isinstance(usage, dict) and bool(usage)
            if event == 'response.output_text.delta': text += d.get('delta') or ''
            if event == 'response.reasoning_summary_text.delta': reasoning += d.get('delta') or ''
            if event == 'response.output_item.added' and (d.get('item') or {}).get('type') == 'function_call':
                item = d['item']; calls[d['output_index']] = {'id': item.get('call_id'), 'name': item.get('name'), 'arguments': item.get('arguments') or ''}
            if event == 'response.function_call_arguments.delta':
                if d.get('output_index') not in calls: raise ValueError('工具参数片段缺少起始事件')
                calls[d['output_index']]['arguments'] += d.get('delta') or ''
            if event in {'response.function_call_arguments.done', 'response.output_item.done'}:
                final = d if event.endswith('arguments.done') else d.get('item') or {}
                call = calls.get(d.get('output_index'))
                if call is not None and 'arguments' in final:
                    if argument(final['arguments']) != argument(call['arguments']):
                        if '工具参数增量与最终值不符' not in issues:
                            issues.append('工具参数增量与最终值不符')
        if content_flags is not None:
            content_flags.append(len(text) > before)
    for c in calls.values():
        c['arguments'] = argument(c['arguments'] or c.get('initial'))
        c.pop('initial', None)
    if protocol == 'responses' and terminal and native.get('output'):
        final = normalize(protocol, native)
        if final['text'] and final['text'] != text:
            issues.append('正文增量与最终值不符')
        if final['calls'] != list(calls.values()):
            issues.append('工具调用增量与最终值不符')
    return dict(native=native, text=text, calls=list(calls.values()), reasoning_visible=bool(reasoning), reasoning_text=reasoning,
                finish=finish, usage=usage, error=error, terminal=terminal,
                stream_issues=issues,
                content_chunks=content_chunks, usage_chunks=usage_chunks,
                non_final_chunks=non_final_chunks, non_final_usage_chunks=non_final_usage_chunks,
                final_usage=final_usage, tool_finish_chunk=tool_finish_chunk)


def endpoint_url(url, protocol):
    u = urlsplit(url.strip())
    path = u.path.rstrip('/')
    if protocol == 'anthropic':
        path = re.sub(r'/messages$', '', path, flags=re.I)
        if re.search(r'/anthropic$', path, flags=re.I):
            path = path + '/v1/messages'
        else:
            path = path + '/messages'
    else:
        suffix = PATHS[protocol]
        if not path.lower().endswith(suffix):
            path = path + suffix
    return urlunsplit((u.scheme, u.netloc, path, u.query, u.fragment))


def anthropic_fallback_url(address):
    u = urlsplit(address)
    path = u.path.rstrip('/')
    if re.search(r'/anthropic(/|$)', path, flags=re.I):
        return None
    if re.search(r'/v1/messages$', path, flags=re.I):
        alt = re.sub(r'/v1/messages$', '/anthropic/v1/messages', path, flags=re.I)
    elif re.search(r'/messages$', path, flags=re.I):
        alt = re.sub(r'/messages$', '/anthropic/v1/messages', path, flags=re.I)
    else:
        return None
    return urlunsplit((u.scheme, u.netloc, alt, u.query, u.fragment))


def stream_can_compare(observed):
    """A clean HTTP EOF with an explicit finish can evidence a missing SSE terminator."""
    return bool(observed.get('terminal') or observed.get('finish'))


def parse_response(protocol, raw, stream, status, *, content_flags=None):
    """Use identical parsing for live capture and offline re-evaluation."""
    if stream:
        observed = stream_result(protocol, raw, content_flags=content_flags)
    else:
        try:
            observed = normalize(protocol, json_value(raw))
        except ValueError:
            # Deterministic non-JSON 4xx/501 rejections (e.g. plain-text 404/501) remain comparable.
            if status is not None and (400 <= status < 500 or status == 501):
                observed = dict(native={}, text='', calls=[], reasoning_visible=False, reasoning_text='',
                                finish=None, usage=None, error=raw.strip() or f"HTTP {status}",
                                content_chunks=0, usage_chunks=0, non_final_chunks=0, non_final_usage_chunks=0, final_usage=False)
            else:
                raise
    return observed


async def capture(url, key, protocol, body, timeout, transport=None, *, allow_anthropic_fallback=True):
    headers = {'Content-Type': 'application/json', 'Accept': 'text/event-stream' if body.get('stream') is True else 'application/json'}
    if protocol == 'anthropic': headers['anthropic-version'] = '2023-06-01'
    if key: headers['x-api-key' if protocol == 'anthropic' else 'Authorization'] = key if protocol == 'anthropic' else 'Bearer ' + key

    async def _send(target_url):
        started = time.monotonic()
        result = dict(request=body, url=public_url(target_url), status=None, complete=False,
                      request_headers=public_headers(headers, request=True), response_headers={},
                      wire_complete=False, stream=False, raw='', observed=None, error='')
        raw = bytearray()
        try:
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False, transport=transport) as client:
                    async with client.stream('POST', target_url, headers=headers, json=body) as response:
                        result['url'] = public_url(response.request.url)
                        result['request_headers'] = public_headers(response.request.headers, request=True)
                        result['response_headers'] = public_headers(response.headers)
                        result['status'] = response.status_code
                        result['stream'] = response.headers.get('content-type', '').split(';')[0].strip().lower() == 'text/event-stream'
                        clock = EventClock() if result['stream'] else None
                        async for chunk in response.aiter_bytes():
                            if len(raw) + len(chunk) > 4 * 1024 * 1024:
                                raise ValueError('响应超过 4 MiB，本次记录不完整')
                            raw.extend(chunk)
                            if clock is not None:
                                clock.feed(chunk, round((time.monotonic() - started) * 1000, 3))
                        result['wire_complete'] = True
            result['raw'] = raw.decode('utf-8')
            content_flags = []
            observed = parse_response(protocol, result['raw'], result['stream'], result['status'], content_flags=content_flags)
            if clock is not None and (timing := clock.timing(content_flags)):
                result['stream_timing'] = timing
            result['observed'] = observed
            result['complete'] = not result['stream'] or stream_can_compare(observed)
            if not result['complete']:
                stream_err = observed.get('error')
                result['error'] = (json.dumps(stream_err, ensure_ascii=False) if isinstance(stream_err, dict) else str(stream_err)) if stream_err else '流式响应缺少终止事件'
        except (TimeoutError, httpx.TimeoutException):
            result['error'] = '请求超过总超时，记录不完整'
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            result['error'] = str(exc).replace(target_url, result['url']) or type(exc).__name__
        if not result['raw']: result['raw'] = bytes(raw).decode('utf-8', errors='replace')
        result['elapsed_ms'] = round((time.monotonic() - started) * 1000)
        return result

    primary = endpoint_url(url, protocol)
    first = await _send(primary)
    if protocol == 'anthropic' and allow_anthropic_fallback and first['status'] == 404:
        fallback = anthropic_fallback_url(primary)
        if fallback:
            alt = await _send(fallback)
            if alt['status'] is not None and alt['status'] != 404:
                alt['fallback_attempt'] = first
                return alt
            first['fallback_attempt'] = alt
    return first
