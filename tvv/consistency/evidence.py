"""Offline presentation of the saved HTTP exchanges. Never re-run a check here."""
import base64
import gzip
from html import escape
import json
import math
from pathlib import Path
import re

from .wire import events, public_headers, public_url


MISSING = '未留存'
# Even a legacy or imported wire record must go through the display allowlist.
_PRIVATE = re.compile(
    r'("(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|api[-_]?key|'
    r'access_token|refresh_token|client_secret)"\s*:\s*)"(?:[^"\\]|\\.)*"', re.I)
_BEARER = re.compile(r'\bBearer\s+[a-z0-9._+~/-]+=*', re.I)


def scrub(text):
    return _BEARER.sub('Bearer [REDACTED]', _PRIVATE.sub(r'\1"[REDACTED]"', text))


def dump(value, *, pretty=False):
    return scrub(json.dumps(value, ensure_ascii=False, indent=2 if pretty else None,
                            separators=None if pretty else (',', ':')))


def safe_text(value):
    return scrub(value) if isinstance(value, str) else dump(value)


def short(value, limit=180):
    text = safe_text(value)
    return text if len(text) <= limit else text[:limit] + '…'


def headers(ev, request):
    name = 'request_headers' if request else 'response_headers'
    values = public_headers(ev.get(name), request=request)
    if values:
        return dump(values, pretty=True)
    if isinstance(ev.get(name), dict) and (request or ev.get('status') is not None):
        return '无已选字段'
    return MISSING


def request_body(ev):
    body = ev.get('request')
    return dump(body, pretty=True) if isinstance(body, dict) else None


def raw_body(ev):
    raw = ev.get('raw')
    if raw == '' and ev.get('status') is None:
        return None
    if isinstance(raw, str):
        return scrub(raw)
    # Some older records only kept parsed JSON. Never present it as original SSE.
    native = (ev.get('observed') or {}).get('native')
    if native and not ev.get('stream'):
        return dump(native, pretty=True)
    return None


def raw_label(ev):
    if ev.get('wire_complete') is False or ev.get('complete') is False:
        return '响应片段（采集未完成）'
    if not isinstance(ev.get('raw'), str):
        return '响应体（解析后 JSON）' if raw_body(ev) is not None else '响应体'
    return '完整响应 · SSE 原文' if ev.get('stream') else '完整响应 · 原文'


def _arguments(call, ev, position):
    """The validator converts invalid/empty tool arguments to None. Keep the actual value visible."""
    if call.get('arguments') is not None:
        return dump(call['arguments'])
    native = (ev.get('observed') or {}).get('native') or {}
    try:
        if not ev.get('stream'):
            if 'output' in native:
                tool = [row for row in native['output'] if row.get('type') == 'function_call'][position]
                return dump(tool['arguments']) if 'arguments' in tool else '缺少 arguments'
            if 'content' in native:
                tool = [row for row in native['content'] if row.get('type') == 'tool_use'][position]
                return dump(tool['input']) if 'input' in tool else '缺少 input'
            tool = native['choices'][0]['message']['tool_calls'][position]['function']
            return dump(tool['arguments']) if 'arguments' in tool else '缺少 arguments'
        # Only inspect the recorded chunks. Do not infer missing arguments from the request.
        pieces = {}
        for event, frame in events(ev.get('raw') or ''):
            if event == 'response.output_item.added' and (frame.get('item') or {}).get('type') == 'function_call':
                tool = frame['item']
                pieces[frame['output_index']] = [tool['arguments']] if 'arguments' in tool else []
            elif event == 'response.function_call_arguments.delta':
                pieces.setdefault(frame['output_index'], []).append(frame['delta'])
            elif event == 'content_block_start' and (frame.get('content_block') or {}).get('type') == 'tool_use':
                pieces[frame['index']] = []
            elif event == 'content_block_delta' and (frame.get('delta') or {}).get('type') == 'input_json_delta':
                pieces.setdefault(frame['index'], []).append(frame['delta']['partial_json'])
            for choice in frame.get('choices') or []:
                if choice.get('index', 0) != 0:
                    continue
                for delta in (choice.get('delta') or {}).get('tool_calls') or []:
                    parts = pieces.setdefault(delta['index'], [])
                    fn = delta.get('function') or {}
                    if 'arguments' in fn:
                        parts.append(fn['arguments'])
        fields = list(pieces.values())[position]
        if not fields:
            return '缺少 arguments'
        return dump(''.join(fields)) if all(isinstance(f, str) for f in fields) else dump(fields)
    except (KeyError, IndexError, AttributeError, ValueError, TypeError):
        return '参数无法解析'


def response_focus(ev):
    if not ev:
        return '响应', MISSING
    obs = ev.get('observed') or {}
    error = ev.get('error') or obs.get('error')
    if error:
        return '错误', short(error)
    calls = obs.get('calls') or []
    if calls:
        values = [_arguments(c, ev, i) for i, c in enumerate(calls)]
        return '工具参数 · arguments', short(' / '.join(values))
    if 'text' in obs:
        return '响应正文', short(obs.get('text') or '""')
    return '响应内容', short(ev['raw']) if ev.get('raw') else MISSING


def records(a, b, paired):
    """Yield step, label, side records. Missing sides must not shift subsequent steps."""
    sides = [a, b] if paired else [a]
    series = [side.get('evidence') or [] for side in sides]
    for i in range(max(1, *map(len, series))):
        exchanges = [steps[i] if i < len(steps) and isinstance(steps[i], dict) else {} for steps in series]
        yield i + 1, '主记录', exchanges
        attempts = [ev.get('fallback_attempt') for ev in exchanges]
        if any(isinstance(ev, dict) and ev for ev in attempts):
            yield i + 1, 'Messages 路径回退的另一请求', [ev if isinstance(ev, dict) else {} for ev in attempts]


def roles(paired):
    return ('对照 A', '实测 B') if paired else ('采集对象',)


def _assets(*names):
    def bundle(ext):
        return '\n'.join(Path(__file__).with_name(f'{name}.{ext}').read_text(encoding='utf-8')
                         for name in names)
    css, js = bundle('css'), bundle('js')
    return f'<style>{css}</style><script>{js}</script>'


def controls_css():
    return Path(__file__).with_name('controls.css').read_text(encoding='utf-8')


def assets():
    return _assets('evidence', 'steps') + '<style>' + controls_css() + '</style>'


def print_assets():
    # Bind once, after the full document (including other assessment sections).
    return _assets('print')


def _code(title, text, *, kind=''):
    """Keep full content in one copyable element, including CRLF in SSE payloads."""
    controls, attr = '', ''
    label = '复制完整 JSON' if kind == 'request' else '复制完整响应' if kind == 'response' else '复制'
    if text and text not in (MISSING, '无已选字段'):
        if kind == 'request' and len(text) > 64000:
            # 60K/115K cache probes contain repeated manuals in both sides and every step.
            # Preserve every byte in the offline file without creating multi-MB text nodes.
            compressed = gzip.compress(text.encode('utf-8'), mtime=0)
            attr = ' data-wire-gzip="' + base64.b64encode(compressed).decode('ascii') + '"'
            text = '长请求已折叠中间内容，正在恢复完整 JSON…'
        controls = ('<span role="status"></span><button type="button" data-wire-copy'
                    + (' disabled' if attr else '') + '>' + label + '</button>')
    elif text == '':
        text = '空响应体'
    elif text is None:
        text = MISSING
    raw = escape(text, quote=False).replace('\r', '&#13;')
    return (f'<div class="wire-code"><div class="wire-caption"><span>{escape(title)}</span>{controls}</div>'
            f'<pre{attr}><span>{raw}</span></pre></div>')


def _fields(exchanges, kind):
    labels = roles(len(exchanges) == 2)
    if kind == 'url':
        name = '请求 URL · POST'
        values = [public_url(ev.get('url')) or None for ev in exchanges]
    elif kind == 'request':
        name = '实际请求体'
        values = [request_body(ev) for ev in exchanges]
    else:
        name = '请求头（已移除鉴权信息）' if kind == 'request_headers' else '响应头（节选）'
        values = [headers(ev, kind == 'request_headers') for ev in exchanges]
    if len(values) == 1:
        return _code(name, values[0], kind=kind)
    if values[0] == values[1]:
        suffix = '' if values[0] in (None, MISSING) else ' · 两侧共用' if kind == 'request' else ' · 两侧相同'
        return _code(name + suffix, values[0], kind=kind)
    if kind == 'request' and all(values):
        buttons = ''.join(f'<button type="button" data-wire-select="{i}" aria-pressed="{str(i == 1).lower()}">{role}</button>'
                          for i, role in enumerate(labels))
        bodies = ''.join(f'<div class="wire-panel" data-wire-panel="{i}">{_code(role+" · "+name, value, kind=kind)}</div>'
                         for i, (role, value) in enumerate(zip(labels, values)))
        return (f'<div class="wire-picker" data-wire-active="1"><div class="wire-tabs" role="group" '
                f'aria-label="选择完整请求体">{buttons}</div>{bodies}</div>')
    return '<div class="wire-pair">' + ''.join(
        _code(role + ' · ' + name, value, kind=kind) for role, value in zip(labels, values)
    ) + '</div>'


def _event_times(ev, name):
    timing = ev.get('stream_timing')
    values = timing.get(name) if isinstance(timing, dict) else None
    if (not isinstance(values, list)
            or not all(type(v) in (int, float) and 0 <= v <= 86400000 and math.isfinite(v) for v in values)
            or any(a > b for a, b in zip(values, values[1:]))):
        return []
    return values


def _timeline(ev, scale):
    """Count content frames by arrival time on a shared clock, including initial silence."""
    if not ev.get('stream'):
        return ''
    events = _event_times(ev, 'event_ms')
    content = _event_times(ev, 'content_ms')
    if not events and not content:
        return '<span class="wire-facts">未留存流式到达时间</span>'
    if not content:
        return f'<span class="wire-facts">{len(events)} 个 SSE 事件，未记录正文分片</span>'
    scale = max(1, scale, content[-1])
    bins = [0] * 24
    for ms in content:
        bins[min(len(bins)-1, int(ms / scale * len(bins)))] += 1
    high = max(bins)
    bars = ''.join(f'<i style="height:{max(8, round(100 * count / high)) if count else 0}%"></i>' for count in bins)
    summary = (f'正文 {len(content)} 片 · 首片 {content[0]:.1f} ms · 末片 {content[-1]:.1f} ms · '
               f'持续 {content[-1]-content[0]:.1f} ms')
    return (f'<span class="wire-facts">{summary}</span><span class="wire-chart" role="img" '
            f'aria-label="从请求发出至 {scale:.1f} 毫秒的正文分片分布，{summary}">{bars}</span>'
            f'<span class="wire-axis"><span>0 ms</span><span>正文分片到达分布</span><span>{scale:.1f} ms</span></span>')


def _timing_detail(ev, role):
    if not ev.get('stream'):
        return ''
    parts = []
    for key, label in [('event_ms', '全部 SSE 事件'), ('content_ms', '正文分片')]:
        times = _event_times(ev, key)
        if times:
            gaps = [round(t - prev, 3) for prev, t in zip(times, times[1:])]
            parts.append(_code(label + ' · 自请求开始的时间与相邻间隔（ms）',
                               dump({'到达时间': times, '间隔': gaps})))
    if not parts:
        return ''
    return (f'<details class="wire-raw wire-times"><summary>{role} · 查看流式到达时间</summary>'
            + ''.join(parts) + '</details>')


def _card(ev, role, scale):
    status = ev.get('status')
    timing = f" · {ev['elapsed_ms']} ms" if ev.get('elapsed_ms') is not None else ''
    http = f'HTTP {status}' if status is not None else '未收到响应' if ev else MISSING
    obs = ev.get('observed') or {}
    facts = []
    if obs.get('calls'):
        names = [str(c.get('name') or '未知工具') for c in obs['calls']]
        facts.append('工具名称 ' + short(' / '.join(names), 80))
        if any(c.get('arguments') is None for c in obs['calls']):
            facts.append('未返回有效参数')
    if (ev.get('request') or {}).get('model'):
        facts.append('调用模型 ' + short(ev['request']['model'], 80))
    if obs.get('finish') is not None:
        facts.append('结束原因 ' + short(obs['finish'], 60))
    if ev.get('stream') and 'terminal' in obs:
        terminal = '[DONE]' if 'data: [DONE]' in (ev.get('raw') or '') else '结束标记'
        facts.append('已收到 ' + terminal if obs['terminal'] else '缺少结束标记')
    if obs.get('stream_issues'):
        facts.append(short(obs['stream_issues']))
    usage = obs.get('usage')
    if isinstance(usage, dict):
        for name, key, alt in [('输入', 'input_tokens', 'prompt_tokens'), ('输出', 'output_tokens', 'completion_tokens')]:
            number = usage.get(key, usage.get(alt))
            if type(number) is int:
                facts.append(f'{name} {number} tokens')
    label, value = response_focus(ev)
    headline = role.split()[0] + '响应摘要' + (' · ' + role[-1] if ' ' in role else '')
    return (f'<span class="wire-card"><span class="wire-head"><strong>{headline}</strong>'
            f'<span>{escape(http+timing)}</span></span><span class="wire-label">{escape(label)}</span>'
            f'<b>{escape(value)}</b><span class="wire-facts">{escape(" · ".join(facts))}</span>'
            f'{_timeline(ev, scale)}</span>')


def responses(a, b, paired):
    """Match the displayed order, including missing sides and fallback attempts."""
    for _, _, exchanges in records(a, b, paired):
        for role, ev in zip(roles(paired), exchanges):
            if ev:
                yield role, ev


def response_code(role, ev):
    return _code(role + '响应体', raw_body(ev), kind='response')


def render_steps(a, b, paired, *, status='', findings=(), show_differences=True, defer_raw=False):
    parts = ['<div class="wire-evidence">']
    response_number = 0
    labels = roles(paired)
    behavior = a.get('behavior_kind') or b.get('behavior_kind')
    for step, occurrence, exchanges in records(a, b, paired):
        title = f'步骤 {step}' + (' · ' + occurrence if occurrence != '主记录' else '')
        tab = f'步骤 {step}'
        if occurrence != '主记录':
            tab += ' · 回退请求'
        elif behavior == 'prefix_cache_probe':
            tab = '首发' if step == 1 else f'热请求 {step - 1}'
        elif behavior == 'max_tokens_limit':
            # Use only a limit actually recorded on all sides.
            keys = ('max_tokens', 'max_completion_tokens', 'max_output_tokens')
            caps = [next((req[k] for k in keys if k in req), None)
                    for req in (ev.get('request') or {} for ev in exchanges)]
            if all(type(v) is int and v == caps[0] for v in caps):
                tab += f' · 上限 {caps[0]}'
        relevant = []
        if occurrence == '主记录':
            for finding in findings:
                step_ids = [k.split('.')[0] for k in finding['ids'] if re.match(r'step\d+\.', k)]
                if f'step{step}' in step_ids or (not step_ids and step == 1):
                    relevant.append(finding)
        issue = ' wire-issue' if relevant or (not findings and status in ('different', 'failed', 'partial') and occurrence == '主记录') else ''
        parts.append(f'<details class="wire-step{issue}" data-wire-step-label="{escape(title)}" '
                     f'data-wire-step-tab="{escape(tab)}"><summary>'
                     f'<span class="wire-open">{escape(title)} · 查看原始请求与响应</span>')
        scale = max((ms for ev in exchanges for ms in _event_times(ev, 'content_ms')), default=0)
        parts.append('<span class="wire-pair">' + ''.join(_card(ev, role, scale) for ev, role in zip(exchanges, labels)) + '</span>')
        for f in relevant if show_differences else ():
            parts.append('<span class="wire-diff">' + escape(short(f['label'], 80)) + '　' +
                         '　'.join(role + ' ' + escape(short(f[key])) for role, key in zip(labels, ('a', 'b'))) + '</span>')
        parts.append('</summary>')
        for kind in ('url', 'request_headers', 'request', 'response_headers'):
            parts.append(_fields(exchanges, kind))
        for role, ev in zip(labels, exchanges):
            if ev:
                parts.append(_timing_detail(ev, role))
                label = role + ' · ' + raw_label(ev)
                response_number += 1
                body = (f'<p class="wire-wait" role="status" data-wire-response="{response_number}">正在加载响应…</p>'
                        if defer_raw else response_code(role, ev))
                parts.append(f'<details class="wire-raw"><summary>{escape(label)}</summary>{body}</details>')
        parts.append('</details>')
    return ''.join(parts) + '</div>'
