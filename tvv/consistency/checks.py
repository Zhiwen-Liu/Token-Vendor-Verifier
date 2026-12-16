"""Small fixed assertions; functional outcomes and A-baseline comparison stay separate."""
import json

from .wire import MARKER, NESTED_TOOL_SCHEMA, RESULTS, json_value

MISSING = object()
INPUT_TOKEN_PROBES = {'input_token_repeat', 'input_token_baseline_slope', 'input_token_tool_overhead', 'input_token_image_cost', 'prefix_cache_probe'}
SEVERITY_RANK = {'A': 0, 'B': 1, 'C': 2}
SEVERITY_LABELS = {
    'A': 'A 级 · 严重（影响使用）',
    'B': 'B 级 · 建议对齐',
    'C': 'C 级 · 可忽略',
}
_B_FIELDS = {
    'http', 'id', 'model', 'index', 'usage.total_tokens',
    'final_usage', 'usage_position', 'visible_reasoning', 'reasoning_tokens',
    'reasoning_item', 'thinking_signature', 'request_id', 'cache_fields',
    'usage.prompt_cache_hit_tokens', 'usage.prompt_cache_miss_tokens',
    'error', 'error.type', 'error.code',
}
_C_FIELDS = {'object', 'created', 'error.param'}


def _step_positive_superset(key, reference_facts, result_facts):
    """Return True if Platform A rejected a positive request (valid=False) while Platform B accepted it (valid=True)."""
    if not (key.startswith('step') and '.' in key):
        return False
    step_prefix = key.split('.', 1)[0] + '.'
    ref_h = (reference_facts or {}).get(step_prefix + 'handling')
    res_h = (result_facts or {}).get(step_prefix + 'handling')
    return (
        isinstance(ref_h, dict) and isinstance(res_h, dict)
        and ref_h.get('observed') == 'rejected' and not ref_h.get('valid')
        and res_h.get('observed') == 'accepted' and bool(res_h.get('valid'))
    )


def _step_negative_superset(key, reference_facts, result_facts):
    """Return True if Platform A wrongly accepted a negative request (valid=False) while Platform B properly rejected it (valid=True)."""
    if not (key.startswith('step') and '.' in key):
        return False
    step_prefix = key.split('.', 1)[0] + '.'
    ref_h = (reference_facts or {}).get(step_prefix + 'handling')
    res_h = (result_facts or {}).get(step_prefix + 'handling')
    return (
        isinstance(ref_h, dict) and isinstance(res_h, dict)
        and ref_h.get('observed') == 'accepted' and not ref_h.get('valid')
        and res_h.get('observed') == 'rejected' and bool(res_h.get('valid'))
    )


def _step_b_all_valid(key, result_facts):
    """Return True if all checks recorded for Platform B on this step passed."""
    if not (key.startswith('step') and '.' in key) or not result_facts:
        return True
    step_prefix = key.split('.', 1)[0] + '.'
    step_facts = [f for k, f in result_facts.items() if k.startswith(step_prefix) and isinstance(f, dict)]
    return bool(step_facts) and all(bool(f.get('valid')) for f in step_facts)


def _is_telemetry_superset(field, left_obs, right_obs):
    """Return True if Platform B returns strictly richer telemetry than Platform A on a both-valid field."""
    if not (isinstance(left_obs, dict) and isinstance(right_obs, dict)):
        return False
    if field == 'thinking_signature':
        a_t, b_t = bool(left_obs.get('has_thinking')), bool(right_obs.get('has_thinking'))
        a_s, b_s = bool(left_obs.get('has_signature')), bool(right_obs.get('has_signature'))
        return b_t >= a_t and b_s >= a_s and (b_t > a_t or b_s > a_s)
    if field == 'reasoning_item':
        a_r, b_r = bool(left_obs.get('has_reasoning_item')), bool(right_obs.get('has_reasoning_item'))
        a_v, b_v = bool(left_obs.get('reasoning_visible')), bool(right_obs.get('reasoning_visible'))
        return b_r >= a_r and b_v >= a_v and (b_r > a_r or b_v > a_v)
    if field == 'cache_fields':
        keys = set(left_obs) | set(right_obs)
        if not keys:
            return False
        present = lambda v: v in ('integer', 'number')
        ge_all = all(present(right_obs.get(k)) >= present(left_obs.get(k)) for k in keys)
        gt_any = any(present(right_obs.get(k)) and not present(left_obs.get(k)) for k in keys)
        return ge_all and gt_any
    return False


def _positive_superset_diagnosis(key, left, right, *, reference_facts=None, result_facts=None):
    field = key.split('.', 1)[1] if key.startswith('step') and '.' in key else key
    left_valid = bool((left or {}).get('valid'))
    right_valid = bool((right or {}).get('valid'))
    left_obs = (left or {}).get('observed')
    right_obs = (right or {}).get('observed')
    if _step_positive_superset(key, reference_facts, result_facts):
        b_step_ok = _step_b_all_valid(key, result_facts)
        if field == 'handling':
            if b_step_ok:
                return '正向兼容：平台 A（基准）不支持并拒绝了本项请求，平台 B 正常接受并通过检查，不阻断准入'
            return '平台 A 显式拒绝了本项请求，平台 B 虽接受请求但未通过本步功能检查，建议对齐拒绝行为或补齐功能支持'
        if field in {'http', 'error', 'error.type', 'error.code', 'error.param'}:
            if b_step_ok:
                return '正向兼容：因平台 A 不支持而平台 B 正常支持产生的状态码/错误体伴随差异，不阻断准入'
            return '平台 A 拒绝而平台 B 接受但未通过本步功能检查，产生状态码/错误体差异'
    if _step_negative_superset(key, reference_facts, result_facts):
        b_step_ok = _step_b_all_valid(key, result_facts)
        if field == 'handling':
            return '正向兼容：平台 A（基准）误放行了异常请求，平台 B 正确拦截并返回 4xx，不阻断准入' if b_step_ok else '平台 A 误放行异常请求，平台 B 虽拒绝但错误结构未通过检查'
        return '正向兼容：因平台 A 误放行（200）而平台 B 正确拒绝（4xx）产生的伴随字段差异，不阻断准入' if b_step_ok else '平台 A 误放行而平台 B 拒绝产生的伴随字段差异'
    if not left_valid and right_valid:
        if field == 'steps':
            b_all_ok = bool(result_facts) and all(bool(f.get('valid')) for f in result_facts.values() if isinstance(f, dict))
            if b_all_ok:
                return '正向兼容：平台 A 未能走完全部步骤，平台 B 正常完成并通过所有检查，不阻断准入'
            return '平台 A 未能走完全部步骤，平台 B 虽完成步骤但存在未通过检查项'
        return '正向兼容：平台 A 未通过本项检查，平台 B 正常通过，不阻断准入'
    if left_valid and right_valid:
        if field.startswith('usage.') and isinstance(left_obs, dict) and left_obs.get('optional_in_stream') and left_obs.get('type') == 'missing':
            return '正向兼容：OpenAI 规范下未传 include_usage 时流式 usage 可选，平台 B 额外返回了有效用量，不阻断准入'
        if field == 'web_search_trace':
            return '双方均返回了结构化搜索调用/引用证据，仅子类型字段命名不同，不影响使用'
        if field == 'tool_name_128' or (field == 'tools' and isinstance(left_obs, dict) and 'called' in left_obs):
            return '双方均满足工具调用要求，仅调用次数存在差异，不影响使用'
        if _is_telemetry_superset(field, left_obs, right_obs):
            labels = {
                'thinking_signature': 'thinking/signature 字段',
                'reasoning_item': '思考输出项与可见摘要',
                'cache_fields': '缓存用量观测字段',
            }
            return f'正向兼容：平台 B 返回了更完整的{labels.get(field, "观测字段")}，不阻断准入'
    if (field.startswith('usage.') and isinstance(left_obs, dict) and left_obs.get('optional_in_stream')
            and isinstance(right_obs, dict) and right_obs.get('type') == 'missing'):
        return 'OpenAI 规范下未传 stream_options.include_usage=true 时流式 usage 属可选字段；平台 A 默认返回而平台 B 未返回，建议对齐'
    return None


def classify_difference(key, left, right, *, reference_facts=None, result_facts=None):
    """Classify a measured difference into A (severe/breaking), B (recommended to align), or C (ignorable)."""
    field = key.split('.', 1)[1] if key.startswith('step') and '.' in key else key
    left_valid = bool((left or {}).get('valid'))
    right_valid = bool((right or {}).get('valid'))
    left_obs = (left or {}).get('observed')
    right_obs = (right or {}).get('observed')

    if field in _C_FIELDS:
        return 'C'
    if _step_positive_superset(key, reference_facts, result_facts):
        b_step_ok = _step_b_all_valid(key, result_facts)
        if field in {'handling', 'http', 'error', 'error.type', 'error.code', 'error.param'}:
            return 'C' if b_step_ok else 'B'
    if _step_negative_superset(key, reference_facts, result_facts):
        b_step_ok = _step_b_all_valid(key, result_facts)
        if field in {'handling', 'http'} or right is None:
            return 'C' if b_step_ok else 'B'
    if not left_valid and right_valid:
        if field == 'steps':
            b_all_ok = bool(result_facts) and all(bool(f.get('valid')) for f in result_facts.values() if isinstance(f, dict))
            return 'C' if b_all_ok else 'B'
        return 'C'
    if left_valid and right_valid:
        if field.startswith('usage.') and isinstance(left_obs, dict) and left_obs.get('optional_in_stream'):
            if left_obs.get('type') == 'missing' and isinstance(right_obs, dict) and right_obs.get('type') in ('integer', 'number'):
                return 'C'
            if isinstance(right_obs, dict) and right_obs.get('type') == 'missing':
                return 'B'
        if field in {'content_type', 'finish', 'web_search_trace', 'tool_name_128'}:
            return 'C'
        if field == 'tools' and isinstance(left_obs, dict) and 'called' in left_obs:
            return 'C'
        if _is_telemetry_superset(field, left_obs, right_obs):
            return 'C'
    if field in {'content_type', 'finish'}:
        return 'A'
    if (field.startswith('usage.') and isinstance(left_obs, dict) and left_obs.get('optional_in_stream')
            and isinstance(right_obs, dict) and right_obs.get('type') == 'missing'):
        return 'B'
    if field == 'prefix_cache_probe':
        a_hit = isinstance(left_obs, dict) and bool(left_obs.get('hit'))
        b_hit = isinstance(right_obs, dict) and bool(right_obs.get('hit'))
        return 'B' if (a_hit and not b_hit) else 'C'
    if field == 'clear_thinking_effect':
        a_cleared = isinstance(left_obs, dict) and bool(left_obs.get('cleared'))
        b_cleared = isinstance(right_obs, dict) and bool(right_obs.get('cleared'))
        return 'B' if (a_cleared and not b_cleared) else 'C'
    if field == 'input_token_stability':
        a_stable = isinstance(left_obs, dict) and bool(left_obs.get('stable'))
        b_stable = isinstance(right_obs, dict) and bool(right_obs.get('stable'))
        return 'B' if (a_stable and b_stable) else 'A'
    if field == 'input_token_slope':
        da = left_obs.get('delta') if isinstance(left_obs, dict) else None
        db = right_obs.get('delta') if isinstance(right_obs, dict) else None
        if da is not None and db is not None and da > 0:
            ratio = db / da
            if db <= 0 or ratio >= 1.5 or ratio <= 0.7:
                return 'A'
            return 'B'
        return 'B'
    if field == 'input_token_tool_overhead':
        da = left_obs.get('delta') if isinstance(left_obs, dict) else None
        db = right_obs.get('delta') if isinstance(right_obs, dict) else None
        if db is not None and da is not None and db <= 0 < da:
            return 'A'
        return 'B'
    if field == 'input_token_image_cost':
        da = left_obs.get('delta') if isinstance(left_obs, dict) else None
        db = right_obs.get('delta') if isinstance(right_obs, dict) else None
        if db is not None and da is not None and (db <= 0 < da or db / max(da, 1) >= 4.0):
            return 'A'
        return 'B'
    if field == 'long_input_tokens':
        step_prefix = key.split('.', 1)[0] + '.' if '.' in key else ''
        anchors_fact = (result_facts or {}).get(step_prefix + 'anchors')
        if anchors_fact is not None and not anchors_fact.get('valid'):
            return 'A'
        return 'B'
    if field in _B_FIELDS:
        return 'B'
    return 'A'


def effective_input_tokens(protocol, usage):
    if not isinstance(usage, dict):
        return None
    if protocol == 'openai':
        v = usage.get('prompt_tokens')
        return v if type(v) is int and v >= 0 else None
    if protocol == 'anthropic':
        base = usage.get('input_tokens')
        if type(base) is not int or base < 0:
            return None
        c_create = usage.get('cache_creation_input_tokens')
        c_read = usage.get('cache_read_input_tokens')
        extra = ((c_create if type(c_create) is int and c_create >= 0 else 0)
                 + (c_read if type(c_read) is int and c_read >= 0 else 0))
        return base + extra
    v = usage.get('input_tokens')
    return v if type(v) is int and v >= 0 else None


def extract_cache_usage(protocol, usage):
    """Extract normalized prefix-cache read/write token counts across OpenAI/Responses/Anthropic."""
    if not isinstance(usage, dict):
        return {'read': None, 'write': None, 'field': None, 'reported': False}
    if protocol == 'anthropic':
        read_candidates = [
            ('cache_read_input_tokens', ['cache_read_input_tokens']),
            ('prompt_tokens_details.cached_tokens', ['prompt_tokens_details', 'cached_tokens']),
        ]
        write_candidates = [
            ('cache_creation_input_tokens', ['cache_creation_input_tokens']),
        ]
    elif protocol == 'responses':
        read_candidates = [
            ('input_tokens_details.cached_tokens', ['input_tokens_details', 'cached_tokens']),
            ('prompt_tokens_details.cached_tokens', ['prompt_tokens_details', 'cached_tokens']),
            ('prompt_cache_hit_tokens', ['prompt_cache_hit_tokens']),
            ('cache_read_input_tokens', ['cache_read_input_tokens']),
        ]
        write_candidates = [
            ('cache_creation_input_tokens', ['cache_creation_input_tokens']),
        ]
    else:
        read_candidates = [
            ('prompt_tokens_details.cached_tokens', ['prompt_tokens_details', 'cached_tokens']),
            ('prompt_cache_hit_tokens', ['prompt_cache_hit_tokens']),
            ('cache_read_input_tokens', ['cache_read_input_tokens']),
        ]
        write_candidates = [
            ('prompt_tokens_details.cache_write_tokens', ['prompt_tokens_details', 'cache_write_tokens']),
            ('cache_creation_input_tokens', ['cache_creation_input_tokens']),
        ]
    read_val, read_field = None, None
    for name, path in read_candidates:
        v = at(usage, path)
        if type(v) is int and v >= 0:
            if read_val is None or (read_val == 0 and v > 0):
                read_val, read_field = v, name
            if read_val > 0:
                break
    write_val, write_field = None, None
    for name, path in write_candidates:
        v = at(usage, path)
        if type(v) is int and v >= 0:
            write_val, write_field = v, name
            break
    return {
        'read': read_val,
        'write': write_val,
        'field': read_field or write_field,
        'reported': read_val is not None or write_val is not None,
    }


def _format_cache_probe_side(obs):
    if not isinstance(obs, dict):
        return '无观测数据'
    reported = bool(obs.get('reported'))
    warm_hits = int(obs.get('warm_hits') or 0)
    warm_total = int(obs.get('warm_total') or 2)
    if not reported:
        return '未上报缓存字段'
    if warm_hits <= 0:
        return f'未命中 0/{warm_total}（缓存字段上报为 0）'
    max_c = int(obs.get('max_cached') or 0)
    max_r = obs.get('max_hit_ratio')
    pct = f' / {max_r * 100:.1f}%' if isinstance(max_r, (int, float)) else ''
    return f'命中 {warm_hits}/{warm_total}（最高 {max_c} tokens{pct}）'


def _compare_fact(left_obs, right_obs):
    """Compare observed facts; supports tolerance-based diagnostics for input-token probes."""
    if isinstance(left_obs, dict) and isinstance(right_obs, dict) and left_obs.get('kind') == right_obs.get('kind'):
        kind = left_obs.get('kind')
        if kind == 'prefix_cache_probe':
            a_hit, b_hit = bool(left_obs.get('hit')), bool(right_obs.get('hit'))
            a_rep, b_rep = bool(left_obs.get('reported')), bool(right_obs.get('reported'))
            a_wh, b_wh = int(left_obs.get('warm_hits') or 0), int(right_obs.get('warm_hits') or 0)
            a_ratio = float(left_obs.get('max_hit_ratio') or 0.0)
            b_ratio = float(right_obs.get('max_hit_ratio') or 0.0)
            a_desc, b_desc = _format_cache_probe_side(left_obs), _format_cache_probe_side(right_obs)
            if a_hit and not b_hit:
                if not b_rep:
                    return False, f'平台 A 热请求命中前缀缓存（{a_desc}），平台 B 未上报任何缓存用量字段（不代表底层一定未缓存，建议核查字段透传并结合性能压测 TTFT 确认）'
                return False, f'平台 A 热请求命中前缀缓存（{a_desc}），平台 B 热请求缓存命中均为 0（可能未开启前缀缓存、网关注入了动态内容或缺少前缀亲和路由）'
            if not a_hit and b_hit:
                return False, f'正向兼容：平台 A 未观测到前缀缓存命中（{a_desc}），平台 B 热请求成功命中缓存（{b_desc}），不阻断准入'
            if a_hit and b_hit:
                if a_wh == b_wh and abs(a_ratio - b_ratio) <= 0.25:
                    return True, None
                if a_wh > b_wh or (a_ratio - b_ratio) > 0.25:
                    return False, f'双方均命中前缀缓存，但平台 B 命中稳定性或命中率偏低（A：{a_desc}；B：{b_desc}；可能与块对齐粒度或多副本路由亲和有关）'
                return False, f'正向观测：双方均命中前缀缓存且平台 B 命中更稳定或命中率更高（A：{a_desc}；B：{b_desc}），不阻断准入'
            if a_rep == b_rep:
                return True, None
            if b_rep and not a_rep:
                return False, '正向观测：双方均未命中缓存，平台 B 额外上报了缓存用量字段（0），不阻断准入'
            return False, '观测提示：双方均未命中缓存，平台 A 上报了缓存字段（0）而平台 B 未上报（不代表底层一定未缓存，可结合性能压测 TTFT 核验）'
        if kind == 'clear_thinking_effect':
            a_cleared, b_cleared = bool(left_obs.get('cleared')), bool(right_obs.get('cleared'))
            if a_cleared == b_cleared:
                return True, None
            da, db = left_obs.get('delta'), right_obs.get('delta')
            da_s = f'{da:+d}' if isinstance(da, int) else str(da)
            db_s = f'{db:+d}' if isinstance(db, int) else str(db)
            if a_cleared and not b_cleared:
                return False, (
                    f"平台 A 已清除历史 reasoning_content（输入增量 {da_s} tokens），"
                    f"平台 B 未清除（输入增量 {db_s} tokens；A: {left_obs.get('plain')}→{left_obs.get('with_reasoning')}，"
                    f"B: {right_obs.get('plain')}→{right_obs.get('with_reasoning')}），疑似忽略 clear_thinking=true 或未启用清除模板"
                )
            return False, (
                f"正向兼容：平台 A 未清除历史 reasoning_content（输入增量 {da_s} tokens），"
                f"平台 B 正确清除了历史思考（输入增量 {db_s} tokens），不阻断准入"
            )
        if kind == 'input_token_repeat':
            a_stable, b_stable = bool(left_obs.get('stable')), bool(right_obs.get('stable'))
            a_vals, b_vals = left_obs.get('values') or [], right_obs.get('values') or []
            if a_stable != b_stable:
                return False, f"重复稳定性不一致：A={a_vals}（{'稳定' if a_stable else '波动'}），B={b_vals}（{'稳定' if b_stable else '波动'}）"
            if a_vals and b_vals:
                a0, b0 = a_vals[0], b_vals[0]
                diff = b0 - a0
                tol = max(15, round(0.05 * max(a0, 1)))
                if abs(diff) > tol:
                    return False, f"两侧自身均稳定，但输入 Token 基准差异显著：A={a0}，B={b0}（差值 {diff:+d}，容差 ±{tol}）"
            return True, None
        if kind == 'tolerance_slope':
            a0, b0 = left_obs.get('t0'), right_obs.get('t0')
            da, db = left_obs.get('delta'), right_obs.get('delta')
            if None in (a0, b0, da, db) or da <= 0:
                return json.dumps(left_obs, sort_keys=True) == json.dumps(right_obs, sort_keys=True), None
            d0 = b0 - a0
            ratio = db / da
            if abs(d0) <= 12 and 0.95 <= ratio <= 1.05:
                return True, None
            if ratio > 1.05:
                diag = f"疑似分词器差异或线性倍率放大（增量斜率 k={ratio:.3f}，基线差 {d0:+d}；A: {a0}→{left_obs['t1']} [+{da}]，B: {b0}→{right_obs['t1']} [+{db}]）"
            elif ratio < 0.95:
                diag = f"疑似分词器差异或输入被压缩/截断（增量斜率 k={ratio:.3f}，基线差 {d0:+d}；A: {a0}→{left_obs['t1']} [+{da}]，B: {b0}→{right_obs['t1']} [+{db}]）"
            elif d0 > 12:
                diag = f"疑似隐藏 Prompt/模板注入（固定基线多 +{d0} tokens，文本斜率正常 k={ratio:.3f}；A: {a0}→{left_obs['t1']}，B: {b0}→{right_obs['t1']}）"
            else:
                diag = f"B 侧固定基线偏少（固定基线差 {d0:+d} tokens，文本斜率正常 k={ratio:.3f}；A: {a0}→{left_obs['t1']}，B: {b0}→{right_obs['t1']}）"
            return False, diag
        if kind == 'tolerance_delta':
            da, db = left_obs.get('delta'), right_obs.get('delta')
            if da is None or db is None:
                return json.dumps(left_obs, sort_keys=True) == json.dumps(right_obs, sort_keys=True), None
            abs_tol = left_obs.get('abs_tol', 25)
            rel_tol = left_obs.get('rel_tol', 0.15)
            tol = max(abs_tol, round(rel_tol * max(abs(da), 1)))
            diff = db - da
            feat = left_obs.get('feature', '特性')
            if db <= 0 < da:
                return False, f"B 侧{feat}增量为 {db}（A 为 +{da}），疑似静默丢弃或未计入该输入"
            if abs(diff) <= tol:
                return True, None
            if diff > 0:
                diag = f"B 侧{feat}多消耗 +{diff} tokens（A=+{da}，B=+{db}，容差 ±{tol}），疑似模板改写或额外注入"
            else:
                diag = f"B 侧{feat}少消耗 {abs(diff)} tokens（A=+{da}，B=+{db}，容差 ±{tol}），疑似计费口径不同或字段裁剪"
            return False, diag
        if kind == 'tolerance_value':
            va, vb = left_obs.get('value'), right_obs.get('value')
            if va is None or vb is None:
                return json.dumps(left_obs, sort_keys=True) == json.dumps(right_obs, sort_keys=True), None
            abs_tol = left_obs.get('abs_tol', 50)
            rel_tol = left_obs.get('rel_tol', 0.05)
            tol = max(abs_tol, round(rel_tol * max(abs(va), 1)))
            diff = vb - va
            if abs(diff) <= tol:
                return True, None
            label = left_obs.get('label', '输入 Token')
            ratio = vb / max(va, 1)
            diag = f"{label}偏差显著：A={va}，B={vb}（差值 {diff:+d}，比值 {ratio:.3f}，容差 ±{tol}）"
            return False, diag
    return json.dumps(left_obs, sort_keys=True) == json.dumps(right_obs, sort_keys=True), None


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


def evaluate(protocol, item, evidence):
    checks, facts = [], {}

    def check(id, name, expected, actual, passed, *, fact=None, scope=None):
        if actual is MISSING:
            actual = '（字段缺失）'
            fact = {'type': 'missing'}
        entry = dict(id=id, name=name, expected=expected, actual=actual, status='pass' if passed else 'fail')
        if scope:
            entry['scope'] = scope
        checks.append(entry)
        facts[id] = {'observed': actual if fact is None else fact, 'valid': bool(passed)}

    if not evidence:
        return dict(checks=[], facts={}, verdict='unknown', reference_usable=False, reason='尚未执行')
    kind = item['kind']
    rules = item.get('rules') or {}
    input_tokens_series = []
    cache_series = []
    for index, ev in enumerate(evidence):
        prefix = f'step{index + 1}.'
        status = ev['status']
        check(prefix + 'http', 'HTTP 状态', '记录实际状态，对照两侧响应', status, status is not None)
        # HTTP 501 (Not Implemented) is a deterministic feature-rejection response, not a transient outage.
        if status in (401, 403, 408, 429) or status is None or (status >= 500 and status != 501):
            return dict(checks=checks, facts=facts, verdict='unknown', reference_usable=False, reason='鉴权、限流或服务异常，不能作为有效参考')
        if not ev['complete']:
            check(prefix + 'complete', '响应完整且可解析', True, ev.get('error') or False, False)
            return dict(checks=checks, facts=facts, verdict='fail' if ev['wire_complete'] and not ev['stream'] else 'unknown',
                        reference_usable=False, reason=ev['error'] or '记录不完整')
        observed = ev['observed']
        accepted = bool(status is not None and 200 <= status < 300 and not observed.get('error'))
        negative = kind in {'invalid_limit', 'missing_input', 'negative_reject', 'toolcall_reject_malformed', 'tool_schema_recursive_reject'}
        check(prefix + 'handling', '请求处理', '拒绝异常参数' if negative else '接受请求',
              'accepted' if accepted else 'rejected', (not accepted and status is not None and 400 <= status < 500) if negative else accepted)
        if not accepted:
            error = observed.get('error')
            shape = {str(k): typename(v) for k, v in error.items()} if isinstance(error, dict) else typename(error)
            check(prefix + 'error', '错误结构', '可读取错误信息', shape, bool(error), fact=shape)
            if isinstance(error, dict):
                for field in ('type', 'code', 'param'):
                    if field in error:
                        check(prefix + 'error.' + field, '错误字段 ' + field, '记录实际类型与取值', error[field], True,
                              fact={'type': typename(error[field]), 'value': error[field]})
            continue
        native = observed['native']
        check(prefix + 'format', '返回模式', 'stream' if ev['request'].get('stream') is True else 'json',
              'stream' if ev['stream'] else 'json', ev['stream'] == (ev['request'].get('stream') is True))
        paths = [('id',), ('model',)]
        if not ev['stream']:
            paths += [('choices',)] if protocol == 'openai' else [('content',)] if protocol == 'anthropic' else [('output',)]
        for path in paths:
            expected = 'array' if path[0] in {'choices', 'content', 'output'} else 'string'
            value = at(native, path)
            check(prefix + '.'.join(path), '字段 ' + '.'.join(path), expected, typename(value), typename(value) == expected)
        if not ev['stream']:
            if protocol == 'openai':
                obj_val = at(native, ['object'])
                check(prefix + 'object', '响应类型 object', 'chat.completion', obj_val, obj_val == 'chat.completion',
                      fact={'type': typename(obj_val), 'value': obj_val if obj_val is not MISSING else None})
                created_val = at(native, ['created'])
                check(prefix + 'created', '时间戳 created', 'integer', typename(created_val), typename(created_val) == 'integer',
                      scope='比较类型是否为整数；不比较时间戳精确值')
            role_path = ['choices', 0, 'message', 'role'] if protocol == 'openai' else ['role'] if protocol == 'anthropic' else None
            if role_path:
                role = at(native, role_path)
                check(prefix + 'role', '响应角色', 'assistant', role, role == 'assistant')
            if protocol == 'openai':
                index_value = at(native, ['choices', 0, 'index'])
                check(prefix + 'index', '首个结果索引', 0, index_value, type(index_value) is int and index_value == 0)
                content = at(native, ['choices', 0, 'message', 'content'])
                allow_empty_content = bool(observed['calls']) or kind in ({'max_tokens_limit', 'stop_sequence', 'tools', 'tools_stream', 'tool_call_stream_finish_chunk', 'tools_roundtrip', 'thinking_tools_roundtrip', 'parallel_tools', 'parallel_stream', 'tool_choice_required', 'tool_name_128', 'dynamic_tools_system', 'tool_schema_nested', 'tool_schema_nested_stream'} | INPUT_TOKEN_PROBES)
                allowed = ('string', 'missing', 'null') if allow_empty_content else ('string',)
                content_type = typename(content)
                content_fact = ('valid_or_empty' if content_type in allowed else content_type) if allow_empty_content else content_type
                check(prefix + 'content_type', '正文类型', '/'.join(allowed), content_type, content_type in allowed,
                      fact=content_fact,
                      scope='无正文/工具调用场景下空字符串 ""、null、缺失与合法字符串视为等价' if allow_empty_content else None)
        wants_tools = index == 0 and kind in {'tools', 'tools_stream', 'tool_call_stream_finish_chunk', 'tools_roundtrip', 'thinking_tools_roundtrip', 'parallel_tools', 'parallel_stream', 'tool_choice_required', 'tool_name_128', 'dynamic_tools_system', 'tool_schema_nested', 'tool_schema_nested_stream'}
        if kind in INPUT_TOKEN_PROBES:
            allowed_finish = (['stop', 'length', 'tool_calls'] if protocol == 'openai'
                              else ['end_turn', 'stop_sequence', 'max_tokens', 'tool_use'] if protocol == 'anthropic'
                              else ['completed', 'incomplete'])
        elif kind == 'max_tokens_limit':
            allowed_finish = ['length'] if protocol == 'openai' else ['max_tokens'] if protocol == 'anthropic' else ['incomplete']
        else:
            allowed_finish = (['tool_calls'] if wants_tools else ['stop']) if protocol == 'openai' else (
                ['tool_use'] if wants_tools else ['end_turn', 'stop_sequence']) if protocol == 'anthropic' else ['completed']
        finish_ok = observed['finish'] in allowed_finish
        check(prefix + 'finish', '结束状态', allowed_finish, observed['finish'], finish_ok,
              fact={'valid': finish_ok} if kind in INPUT_TOKEN_PROBES else None,
              scope='输入 Token 探测用例仅校验是否正常完成，不因思考长度导致的 stop/length 差异误报' if kind in INPUT_TOKEN_PROBES else None)
        usage_keys = ('prompt_tokens', 'completion_tokens', 'total_tokens') if protocol == 'openai' else ('input_tokens', 'output_tokens')
        optional_stream_usage = (
            protocol == 'openai'
            and bool(ev.get('stream'))
            and not bool(((ev.get('request') or {}).get('stream_options') or {}).get('include_usage'))
            and not bool(rules.get('usage_mode'))
        )
        for key in usage_keys:
            value = at(observed['usage'], [key])
            usage_fact = {'type': typename(value), 'non_negative': type(value) in (int, float) and value >= 0}
            if optional_stream_usage:
                usage_fact['optional_in_stream'] = True
            usage_ok = (value is MISSING and optional_stream_usage) or (type(value) is int and value >= 0)
            check(prefix + 'usage.' + key, '用量 ' + key, '非负整数（未开 include_usage 时可选）' if optional_stream_usage else '非负整数',
                  '（字段缺失）' if value is MISSING else value, usage_ok, fact=usage_fact)
        eff_in = effective_input_tokens(protocol, observed['usage'])
        input_tokens_series.append(eff_in)
        if kind == 'prefix_cache_probe':
            cu = extract_cache_usage(protocol, observed['usage'])
            hit_ratio = round(cu['read'] / eff_in, 4) if (type(cu['read']) is int and type(eff_in) is int and eff_in > 0) else None
            cache_series.append({
                'input_tokens': eff_in,
                'read': cu['read'],
                'write': cu['write'],
                'field': cu['field'],
                'reported': cu['reported'],
                'hit_ratio': hit_ratio,
                'elapsed_ms': ev.get('elapsed_ms'),
            })

        text = observed['text'].strip()
        if kind in INPUT_TOKEN_PROBES:
            pass
        elif kind == 'input_token_context_fidelity':
            anchors = rules.get('anchors', ['ANCHOR-HEAD-719', 'ANCHOR-MID-482', 'ANCHOR-TAIL-905'])
            hits = {a: (a in text) for a in anchors}
            all_hit = all(hits.values())
            check(prefix + 'anchors', '长上下文头/中/尾锚点召回', ' | '.join(anchors),
                  {'text': text, 'hits': hits}, all_hit,
                  fact={'all_hit': all_hit, 'hits': hits},
                  scope='检验开头、中间、结尾三个锚点是否全部召回，排查静默截断或中间丢弃')
            check(prefix + 'long_input_tokens', '长上下文有效输入 Token', '>= 500（双平台容差 ±5% 或 ±50）',
                  '（字段缺失）' if eff_in is None else eff_in, eff_in is not None and eff_in >= 500,
                  fact={'kind': 'tolerance_value', 'value': eff_in, 'abs_tol': 50, 'rel_tol': 0.05, 'label': '长上下文输入 Token'},
                  scope='联合锚点召回对比长文本输入 Token 规模（容差 ±5% 且至少 ±50），区分静默截断与计费虚报')
        elif index > 0 and kind in {'thinking_clear_history', 'thinking_clear_true', 'previous_response_id'}:
            marker = rules.get('expected_substring', 'MK9421')
            matched = marker in text
            label = ('服务端状态多轮记忆' if kind == 'previous_response_id'
                     else '清除式思考多轮记忆（含历史思考回传）' if kind == 'thinking_clear_true'
                     else '保留式思考多轮记忆')
            check(prefix + 'text', label, f'包含 {marker}', text, matched,
                  fact={'nonempty': bool(text), 'matched': matched},
                  scope='检查第 2 轮是否记住历史标记，忽略标点或附加解释')
            if kind == 'thinking_clear_true':
                check(prefix + 'visible_reasoning', '当轮可见思考 reasoning_content', True, observed['reasoning_visible'], observed['reasoning_visible'],
                      scope='clear_thinking=true 仅清除历史思考，不应误关当前轮次的深度思考')
        elif index > 0 and kind == 'vlm_image_multi_turn':
            color = rules.get('expected_color', 'blue')
            matched = color in text.lower()
            check(prefix + 'image_color', '多轮图片颜色回忆', f'包含 {color}（不区分大小写）', text, matched,
                  fact={'nonempty': bool(text), 'matched_color': matched},
                  scope='检查第 2 轮在不再重传图片的情况下，能否回忆首轮图片主色')
        elif index > 0:
            wanted_slots = ['north', 'south'] if kind == 'parallel_tools' else ['north']
            expected_vals = [RESULTS[s] for s in wanted_slots]
            matched = all(v in text for v in expected_vals)
            check(prefix + 'result', '工具结果回传', '|'.join(expected_vals), text, matched,
                  fact={'nonempty': bool(text), 'matched': matched},
                  scope='检查模型是否完整消化并返回工具结果值，忽略标点或轻微措辞差异')
        elif kind in {'tools', 'tools_stream', 'tool_call_stream_finish_chunk', 'tools_roundtrip', 'thinking_tools_roundtrip', 'parallel_tools', 'parallel_stream'}:
            calls = observed['calls']
            wanted = ['north', 'south'] if kind in {'parallel_tools', 'parallel_stream'} else ['north']
            normalized = sorted([{'name': c.get('name'), 'arguments': c.get('arguments')} for c in calls], key=lambda c: json.dumps(c, sort_keys=True))
            expected = [{'name': 'read_slot', 'arguments': {'slot': s}} for s in wanted]
            check(prefix + 'tools', '工具名称与参数', expected, normalized, normalized == expected)
            ids = [c.get('id') for c in calls]
            valid = bool(ids) and all(isinstance(v, str) and v for v in ids) and len(set(ids)) == len(ids)
            check(prefix + 'tool_ids', '本侧工具 ID 完整且不重复', True, valid, valid)
            if kind == 'thinking_tools_roundtrip':
                blocks = native.get('content') if isinstance(native.get('content'), list) else []
                thinking_blocks = [b for b in blocks if isinstance(b, dict) and b.get('type') in ('thinking', 'redacted_thinking')]
                has_thinking = bool(thinking_blocks)
                has_signature = any(
                    (isinstance(b.get('signature'), str) and bool(b['signature'])) or (b.get('type') == 'redacted_thinking' and bool(b.get('data')))
                    for b in thinking_blocks
                )
                check(prefix + 'thinking_signature', '第 1 步思考块与 signature',
                      '返回 thinking 块（并记录是否携带 signature）',
                      {'has_thinking': has_thinking, 'has_signature': has_signature},
                      has_thinking,
                      fact={'has_thinking': has_thinking, 'has_signature': has_signature},
                      scope='检查开启 thinking 调用工具时是否返回 thinking 块及 signature（第 2 步原样回传），不比较思考文案与签名值')
            if kind == 'tool_call_stream_finish_chunk':
                tfc = observed.get('tool_finish_chunk') or {'found': False, 'has_function_content': False, 'delta_empty': False, 'delta_keys': []}
                clean_finish = bool(tfc.get('found')) and not bool(tfc.get('has_function_content'))
                check(prefix + 'tool_finish_chunk', 'finish_reason=tool_calls 块不含 function 内容',
                      'finish_reason=tool_calls 所在 chunk 的 delta 不包含 tool_calls / function',
                      tfc, clean_finish,
                      fact={'found': bool(tfc.get('found')), 'has_function_content': bool(tfc.get('has_function_content'))},
                      scope='校验流式结束块是否与工具参数分片分离，不夹带 tool_calls / function 内容')
        elif kind == 'web_search':
            def find_search(v):
                if isinstance(v, dict):
                    for k, x in v.items():
                        if k == 'type' and isinstance(x, str) and ('search' in x or 'citation' in x):
                            yield x
                        if k in ('web_search', 'search_results', 'citations', 'annotations') and x:
                            yield k
                        yield from find_search(x)
                elif isinstance(v, list):
                    for x in v:
                        yield from find_search(x)
            # Only inspect response output items (or exclude echoed request `tools`) so echoing
            # `tools: [{"type": "web_search"}]` is not mistaken for an actual search trace.
            if isinstance(native, dict) and isinstance(native.get('output'), list):
                search_target = native['output']
            elif isinstance(native, dict):
                search_target = {k: v for k, v in native.items() if k != 'tools'}
            else:
                search_target = native
            traces = sorted(set(find_search(search_target)))
            check(prefix + 'web_search_trace', '内置搜索调用 / 引用证据', '存在搜索调用或引用字段',
                  traces if traces else '未见结构化搜索调用或引用字段', bool(traces),
                  fact={'has_trace': bool(traces), 'trace_types': traces},
                  scope='比较结构化搜索调用/引用类型，不比较实时网页文案，不据此证明时效性')
            has_url = 'http://' in text or 'https://' in text
            check(prefix + 'web_search_links', '联网搜索来源链接', '含来源链接的非空回答',
                  '含来源链接的非空回答' if (text and has_url) else ('无链接正文' if text else '空正文'),
                  bool(text) and has_url,
                  fact={'nonempty': bool(text), 'has_url': has_url},
                  scope='仅检查是否返回包含链接的非空回答，不比较实时新闻内容')
        elif kind == 'tool_choice_none':
            no_calls = len(observed['calls']) == 0
            check(prefix + 'no_tool_calls', '禁止触发工具调用', 0, len(observed['calls']), no_calls,
                  fact={'no_tool_calls': no_calls},
                  scope='检查 tool_choice=none 时是否未返回任何工具调用')
            check(prefix + 'text', '非空正文回复', '非空字符串', text, bool(text),
                  fact={'nonempty': bool(text)},
                  scope='检查禁止调用工具时正常返回文本正文')
        elif kind == 'thinking_enabled':
            check(prefix + 'visible_reasoning', '可见思考内容', True, observed['reasoning_visible'], observed['reasoning_visible'],
                  scope='比较开启思考后是否返回可见思考内容，不比较思考文案细节')
            if protocol == 'openai':
                rtok = at(observed['usage'], ['completion_tokens_details', 'reasoning_tokens'])
                rtok_valid = type(rtok) is int and rtok >= 0
                check(prefix + 'reasoning_tokens', '思考用量 reasoning_tokens', '非负整数',
                      '（字段缺失）' if rtok is MISSING else rtok, rtok_valid,
                      fact={'present': rtok is not MISSING, 'type': typename(rtok), 'non_negative': rtok_valid},
                      scope='比较是否返回 reasoning_tokens 及类型合法性，不比较精确数值')
            marker = rules.get('expected_substring', '80')
            matched = marker in text
            check(prefix + 'text', '正文结果', f'包含 {marker}', text, matched,
                  fact={'nonempty': bool(text), 'matched': matched},
                  scope='检查开启思考后的最终答案是否正确，忽略单位或标点差异')
        elif kind == 'responses_reasoning':
            output_items = native.get('output') if isinstance(native.get('output'), list) else []
            has_reasoning_item = any(isinstance(it, dict) and it.get('type') == 'reasoning' for it in output_items)
            check(prefix + 'reasoning_item', '思考输出项（output reasoning）',
                  '返回 type=reasoning 项或可见思考摘要',
                  {'has_reasoning_item': has_reasoning_item, 'reasoning_visible': observed['reasoning_visible']},
                  has_reasoning_item or observed['reasoning_visible'],
                  fact={'has_reasoning_item': has_reasoning_item, 'reasoning_visible': observed['reasoning_visible']},
                  scope='检查 Responses output 是否包含 type=reasoning 项或可见思考摘要，不比较思考文案细节')
            marker = rules.get('expected_substring', '80')
            matched = marker in text
            check(prefix + 'text', '正文结果', f'包含 {marker}', text, matched,
                  fact={'nonempty': bool(text), 'matched': matched},
                  scope='检查开启 reasoning.effort 后的最终答案是否正确，忽略单位或标点差异')
        elif kind in {'thinking_clear_history', 'thinking_clear_true', 'previous_response_id'}:
            if kind == 'thinking_clear_history':
                check(prefix + 'visible_reasoning', '第 1 轮可见思考 reasoning_content', True, observed['reasoning_visible'], observed['reasoning_visible'],
                      scope='记录第 1 轮是否产生可回传的 reasoning_content')
            elif kind == 'thinking_clear_true':
                check(prefix + 'visible_reasoning', '当轮可见思考 reasoning_content', True, observed['reasoning_visible'], observed['reasoning_visible'],
                      scope='clear_thinking=true 仅清除历史思考，不应误关当前轮次的深度思考')
            if kind == 'thinking_clear_true':
                marker = rules.get('expected_substring', 'MK9421')
                matched = marker in text
                check(prefix + 'text', '清除式思考多轮记忆（无历史思考基线）', f'包含 {marker}', text, matched,
                      fact={'nonempty': bool(text), 'matched': matched},
                      scope='检查 clear_thinking=true 下无历史 reasoning_content 时的多轮记忆回复')
            else:
                matched = 'ok' in text.lower()
                check(prefix + 'text', '第 1 轮确认正文', '包含 OK', text, matched,
                      fact={'nonempty': bool(text), 'matched': matched},
                      scope='检查第 1 轮正常回复确认文本')
        elif kind == 'json':
            try:
                value = json_value(text)
                parsed = True
            except (ValueError, TypeError):
                value = None
                parsed = False
            valid = isinstance(value, dict) and set(value) == {'ok'} and value['ok'] is True
            check(prefix + 'json', '固定 JSON 键与类型', {'ok': True}, value if parsed else text, valid,
                  fact={'parsed': parsed, 'value': value} if parsed else {'parsed': False, 'text': text})
        elif kind == 'json_schema':
            try:
                value = json_value(text)
                parsed = True
            except (ValueError, TypeError):
                value = None
                parsed = False
            expected_json = rules.get('expected_json')
            valid_json = parsed and (json.dumps(value, sort_keys=True) == json.dumps(expected_json, sort_keys=True) if expected_json is not None else isinstance(value, dict))
            check(prefix + 'json', 'JSON 输出内容', expected_json if expected_json is not None else '合法 JSON 对象',
                  value if parsed else text, valid_json,
                  fact={'parsed': parsed, 'value': value} if parsed else {'parsed': False, 'text': text})
            schema = (
                ((ev['request'].get('response_format') or {}).get('json_schema') or {}).get('schema')
                or ((ev['request'].get('text') or {}).get('format') or {}).get('schema')
            )
            if schema:
                errors = schema_errors(value, schema) if parsed else ['未返回合法 JSON']
                check(prefix + 'schema', 'JSON Schema 约束（类型/必填/枚举/额外键）', '无违例', errors if errors else '符合 Schema', not errors,
                      fact={'valid': not errors, 'errors': errors},
                      scope='按声明的 JSON Schema 校验必填字段、类型、枚举及 additionalProperties=false')
        elif kind == 'max_tokens_limit':
            cap = int(rules.get('max_tokens_cap', 16))
            comp = at(observed['usage'], ['completion_tokens' if protocol == 'openai' else 'output_tokens'])
            within = type(comp) is int and 0 <= comp <= cap
            check(prefix + 'max_tokens_cap', '输出 Token 上限约束', f'<= {cap}',
                  '（字段缺失）' if comp is MISSING else comp, within,
                  fact={'within_limit': within, 'limit': cap},
                  scope='检查输出 Token 是否不超过 max_tokens 上限，不要求精确等于上限值')
        elif kind == 'stop_not_in_reasoning':
            expected_content = rules.get('expected_content', '<block>no')
            stop_token = rules.get('stop_token', '</block>')
            rtext = (observed.get('reasoning_text') or '').strip()
            content_ok = text == expected_content
            truncated_in_reasoning = (not text) and bool(rtext) and (stop_token not in rtext) and observed.get('finish') != 'length'
            actual_display = '（在思考阶段被提前截断，正文为空）' if truncated_in_reasoning else text
            check(prefix + 'stop_content', '停止词仅截断正文（不误截断思考）', expected_content,
                  actual_display, content_ok,
                  fact={'content_ok': content_ok, 'truncated_in_reasoning': truncated_in_reasoning},
                  scope='按 Kimi K3 准入规范，stop 序列仅应作用于正文 content，不应在 reasoning_content 中触发提前截断')
        elif kind == 'tool_choice_required':
            calls = observed['calls']
            called_names = [c.get('name') for c in calls]
            valid = 'read_slot' in called_names
            check(prefix + 'tools', '强制触发工具调用（tool_choice=required）', '至少调用 1 次 read_slot',
                  calls, valid,
                  fact={'called': valid, 'count': len(calls)},
                  scope='校验 tool_choice="required" 时是否强制返回工具调用')
        elif kind == 'tool_name_128':
            calls = observed['calls']
            expected_name = rules.get('expected_tool_name', 'tool' + 'a' * 124)
            actual_names = [c.get('name') for c in calls]
            matched = expected_name in actual_names
            check(prefix + 'tool_name_128', '128 字符超长工具名完整回传', f'name 长度 128（{expected_name[:12]}…）',
                  actual_names if actual_names else '未调用工具', matched,
                  fact={'matched': matched, 'lengths': [len(n) for n in actual_names if isinstance(n, str)]},
                  scope='校验 128 字符极限工具名是否被网关接受且完整回传，不截断不报错')
        elif kind in {'tool_schema_nested', 'tool_schema_nested_stream'}:
            calls = observed['calls']
            order_calls = [c for c in calls if c.get('name') == 'create_order']
            if not order_calls:
                errors = ['未调用 create_order 工具']
                args_val = calls or '未调用工具'
            else:
                args_val = order_calls[0].get('arguments')
                errors = schema_errors(args_val, NESTED_TOOL_SCHEMA) if isinstance(args_val, dict) else ['工具参数不是合法 JSON 对象']
            check(prefix + 'tool_schema', '嵌套工具参数 JSON Schema 合规', '调用 create_order 且参数无 Schema 违例',
                  args_val if not errors else {'arguments': args_val, 'errors': errors}, not errors,
                  fact={'valid': not errors, 'errors': errors},
                  scope='校验 tool_calls[].function.arguments 是否严格符合嵌套对象、枚举、数组及 additionalProperties=false 约束')
        elif kind == 'json_schema_nonstrict':
            try:
                value = json_value(text)
                parsed = True
            except (ValueError, TypeError):
                value = None
                parsed = False
            valid_obj = parsed and isinstance(value, dict)
            check(prefix + 'json', '非严格 JSON Schema 合法对象', '合法 JSON 对象',
                  value if parsed else text, valid_obj,
                  fact={'parsed': parsed, 'is_object': valid_obj},
                  scope='response_format.json_schema 在 strict=false 时仅保证输出为合法 JSON 对象')
        elif kind == 'dynamic_tools_system':
            calls = observed['calls']
            normalized = sorted([{'name': c.get('name'), 'arguments': c.get('arguments')} for c in calls], key=lambda c: json.dumps(c, sort_keys=True))
            expected = [{'name': 'read_slot', 'arguments': {'slot': 'north'}}]
            check(prefix + 'tools', '动态工具调用（messages[].tools）', expected, normalized, normalized == expected,
                  scope='校验写在 system 消息内的 messages[].tools 能否被正确加载并触发调用')
        elif kind == 'stop_sequence':
            stop_prefix = rules.get('stop_prefix', '10')
            stop_marker = rules.get('stop_marker', '15')
            stop_after = rules.get('stop_after', '20')
            rtext = (observed.get('reasoning_text') or '').strip()
            in_reasoning = not text and bool(rtext)
            target_text = rtext if in_reasoning else text
            has_prefix = stop_prefix in target_text
            stopped = stop_marker not in target_text and stop_after not in target_text
            display = f'（思考阶段触发截断）{rtext}' if in_reasoning else text
            check(prefix + 'stop_match', '停止词截断效果', f'含 {stop_prefix} 且不含 {stop_marker}/{stop_after}',
                  display, has_prefix and stopped,
                  fact={'has_prefix': has_prefix, 'stopped': stopped},
                  scope='检查输出是否在停止词之前截断（含思考阶段提前命中停止词触发截断的情况），忽略末尾空白差异')
        elif kind == 'stream_usage':
            check(prefix + 'text', '流式正文非空', '非空字符串', text, bool(text),
                  fact={'nonempty': bool(text)},
                  scope='检查流式输出返回非空正文，不比较数字格式细节')
        elif kind in {'vlm_image', 'vlm_image_stream', 'vlm_image_multi_turn'}:
            color = rules.get('expected_color', 'red')
            matched = color in text.lower()
            check(prefix + 'image_color', '图片主色识别', f'包含 {color}（不区分大小写）', text, matched,
                  fact={'nonempty': bool(text), 'matched_color': matched},
                  scope='比较图片理解是否成功识别目标主色，不比较大小写或标点差异')
        elif kind == 'vlm_multi_image':
            first, second = rules.get('expected_colors', ['red', 'blue'])
            lower = text.lower()
            i1, i2 = lower.find(first), lower.find(second)
            ordered = i1 != -1 and i2 != -1 and i1 < i2
            check(prefix + 'image_order', '多图顺序识别', f'{first} 在 {second} 之前', text, ordered,
                  fact={'nonempty': bool(text), 'ordered': ordered},
                  scope='检查模型是否按附件传入顺序识别两张图片，忽略分隔符或大小写差异')
        elif kind in {'think_tag_literal', 'think_tag_literal_stream'}:
            expected = rules.get('expected_literal', 'A<think>B</think>C')
            rtext = observed.get('reasoning_text') or ''
            exact_match = text == expected
            if exact_match:
                behavior = 'preserved'
                detail = expected
            elif text == 'AC' and ('B' in rtext or observed.get('reasoning_visible')):
                behavior = 'hijacked_to_reasoning'
                detail = f'正文被拆残为 "{text}"，中间内容疑似被误劫持进思考字段'
            elif text == 'C':
                behavior = 'swallowed_before_close_tag'
                detail = f'正文仅剩 "{text}"，</think> 之前的内容被误吞'
            elif '<think>' not in text or '</think>' not in text:
                behavior = 'tags_stripped'
                detail = f'正文 "{text}" 丢失 <think>/</think> 标签'
            else:
                behavior = 'mismatch'
                detail = text
            check(prefix + 'think_tag_literal', '特殊标签 <think> 字面透传', expected,
                  {'behavior': behavior, 'text': text, 'detail': detail}, exact_match,
                  fact={'preserved': exact_match, 'behavior': behavior, 'text': text},
                  scope='检验正文中的字面量 A<think>B</think>C 是否原样保留，不被网关/推理引擎的 <think> 解析器误劫持或剥离')
        elif kind == 'anthropic_system_cache':
            norm_ok = _norm_text(text)
            ok_matched = norm_ok == 'ok'
            check(prefix + 'text', '正文标记', 'OK', text, ok_matched,
                  fact=norm_ok,
                  scope='检查返回正文为 OK，忽略大小写及末尾标点差异')
            c_create = at(observed['usage'], ['cache_creation_input_tokens'])
            c_read = at(observed['usage'], ['cache_read_input_tokens'])
            cache_obs = {
                'cache_creation_input_tokens': typename(c_create),
                'cache_read_input_tokens': typename(c_read),
            }
            check(prefix + 'cache_fields', '缓存用量字段（观测）', '记录缓存字段类型（不强制命中）',
                  cache_obs, True, fact=cache_obs,
                  scope='观测 usage 中 cache_creation_input_tokens / cache_read_input_tokens 字段存在性与类型，不比较具体数值')
        elif kind == 'stream':
            check(prefix + 'text', '正文标记', MARKER, text, text == MARKER)
        elif kind == 'history':
            i1, i2 = text.find('AX739516'), text.find('BY624810')
            hist_ok = i1 != -1 and i2 != -1 and i1 < i2
            check(prefix + 'text', '正文标记', 'AX739516|BY624810', text, hist_ok,
                  fact='AX739516|BY624810' if hist_ok else _norm_text(text),
                  scope='检查多轮记忆标记 AX739516 与 BY624810 按序出现，忽略分隔空格或标点差异')
        else:
            norm_ok = _norm_text(text)
            ok_matched = norm_ok == 'ok'
            check(prefix + 'text', '正文标记', 'OK', text, ok_matched,
                  fact=norm_ok,
                  scope='检查返回正文为 OK，忽略大小写及末尾标点差异')

        if kind == 'request_id':
            expected_req_id = rules.get('request_id', ev['request'].get('request_id'))
            val = at(native, ['request_id'])
            matched = val == expected_req_id
            check(prefix + 'request_id', '请求标识 request_id 回传', expected_req_id, val, matched,
                  fact={'present': val is not MISSING, 'type': typename(val), 'matched': matched},
                  scope='比较是否返回 request_id 及是否回显请求值；未回显时允许各自生成不同随机标识')
        for path in rules.get('fields', []):
            value = at(native, path)
            check(prefix + '.'.join(path), '专属字段 ' + '.'.join(path), '非负整数',
                  '（字段缺失）' if value is MISSING else value, type(value) is int and value >= 0,
                  fact={'type': typename(value), 'non_negative': type(value) in (int, float) and value >= 0})
        if rules.get('reasoning') == 'absent':
            check(prefix + 'visible_reasoning', '关闭后的可见思考内容', False, observed['reasoning_visible'], not observed['reasoning_visible'])
        usage_mode = rules.get('usage_mode')
        if usage_mode:
            count, with_usage = observed['content_chunks'], observed['usage_chunks']
            mid_all, mid_usage = observed.get('non_final_chunks', count), observed.get('non_final_usage_chunks', with_usage)
            if count:
                mode = 'chunks' if with_usage == count else 'final' if not with_usage and observed['final_usage'] else 'other'
            else:
                mode = 'chunks' if observed['final_usage'] and mid_all and mid_usage == mid_all else 'final' if observed['final_usage'] and not mid_usage else 'other'
            check(prefix + 'usage_position', '流式用量出现位置', usage_mode, mode, mode == usage_mode)
        if rules.get('require_final_usage'):
            has_final = bool(observed.get('final_usage'))
            check(prefix + 'final_usage', '流式末尾用量块', True, has_final, has_final,
                  fact={'final_usage': has_final},
                  scope='开启 stream_options.include_usage=true 后，流式末尾是否返回 usage 块')
    expected_steps = item['steps']
    if kind == 'input_token_repeat' and len(input_tokens_series) == expected_steps and all(v is not None for v in input_tokens_series):
        spread = max(input_tokens_series) - min(input_tokens_series)
        stable = spread == 0
        check('input_token_stability', '重复请求输入 Token 稳定性',
              '3 次相同请求输入 Token 完全一致（波动为 0）',
              {'values': input_tokens_series, 'spread': spread, 'stable': stable}, stable,
              fact={'kind': 'input_token_repeat', 'stable': stable, 'spread': spread, 'values': input_tokens_series},
              scope='连续 3 次相同请求的输入 Token 须完全一致（波动=0）；双平台对比允许小幅固定模板差（±15 或 ±5%）')
    elif kind == 'input_token_baseline_slope' and len(input_tokens_series) == 2 and all(v is not None for v in input_tokens_series):
        t0, t1 = input_tokens_series
        delta = t1 - t0
        check('input_token_slope', '输入 Token 基线与增量斜率',
              '长文本增量 > 50（双平台：基线差 ≤ 12 且斜率偏差 ≤ 5%）',
              {'t0': t0, 't1': t1, 'delta': delta}, t0 >= 0 and delta > 50,
              fact={'kind': 'tolerance_slope', 't0': t0, 't1': t1, 'delta': delta},
              scope='用 (基线 T0, 增量 Δ=T1-T0) 拆解固定 Prompt 注入与分词器/倍率差异；容差：|Δ0| ≤ 12 且 0.95 ≤ k ≤ 1.05')
    elif kind == 'input_token_tool_overhead' and len(input_tokens_series) == 2 and all(v is not None for v in input_tokens_series):
        t_base, t_tools = input_tokens_series
        delta = t_tools - t_base
        check('input_token_tool_overhead', '工具定义输入 Token 增量',
              '附加 tools 后输入 Token 增量 > 0（双平台容差 ±25 或 ±15%）',
              {'base': t_base, 'with_tools': t_tools, 'delta': delta}, delta > 0,
              fact={'kind': 'tolerance_delta', 'base': t_base, 'with_feature': t_tools, 'delta': delta,
                    'abs_tol': 25, 'rel_tol': 0.15, 'feature': '工具定义（tools）'},
              scope='对比无 tools 与带固定 schema tools 的输入 Token 增量，识别 Prompt 模板膨胀或静默丢弃 tools')
    elif kind == 'input_token_image_cost' and len(input_tokens_series) == 2 and all(v is not None for v in input_tokens_series):
        t_text, t_img = input_tokens_series
        delta = t_img - t_text
        check('input_token_image_cost', 'VLM 图片输入 Token 增量',
              '附加 256×256 PNG 后输入 Token 增量 > 0（双平台容差 ±20 或 ±15%）',
              {'text_only': t_text, 'with_image': t_img, 'delta': delta}, delta > 0,
              fact={'kind': 'tolerance_delta', 'base': t_text, 'with_feature': t_img, 'delta': delta,
                    'abs_tol': 20, 'rel_tol': 0.15, 'feature': '256×256 图片输入'},
              scope='对比纯文本与附加 256×256 PNG 的输入 Token 增量，识别图片计费口径差异或 Base64 误按文本计费')
    elif kind == 'thinking_clear_true' and len(input_tokens_series) == 2 and all(v is not None for v in input_tokens_series):
        t_plain, t_with_rc = input_tokens_series
        delta = t_with_rc - t_plain
        cleared = -30 <= delta <= 30
        check('clear_thinking_effect', '历史思考清除生效探测（输入 Token 增量）',
              '附加 ~350 token 历史 reasoning_content 后增量在 -30 ~ +30 之间',
              {'plain': t_plain, 'with_reasoning': t_with_rc, 'delta': delta, 'cleared': cleared}, cleared,
              fact={'kind': 'clear_thinking_effect', 'plain': t_plain, 'with_reasoning': t_with_rc, 'delta': delta, 'cleared': cleared},
              scope='对比历史 assistant 无/有 ~350 token reasoning_content 时的输入 Token 增量：-30 ≤ Δ ≤ 30 表示已清除，显著增长表示疑似忽略 clear_thinking=true，异常大幅缩减提示上下文截断')
    elif kind == 'prefix_cache_probe' and len(cache_series) == expected_steps:
        warm = cache_series[1:]
        warm_reads = [s['read'] for s in warm]
        warm_hits = sum(1 for r in warm_reads if type(r) is int and r > 0)
        max_cached = max((r for r in warm_reads if type(r) is int), default=0)
        max_ratio = max((s['hit_ratio'] for s in warm if s['hit_ratio'] is not None), default=0.0)
        reported = any(s['reported'] for s in cache_series)
        field_name = next((s['field'] for s in cache_series if s['field']), None)
        tier = str(rules.get('cache_tier') or '').upper()
        tier_tag = f'（{tier} 档 · 1 冷写 + {len(warm)} 热读）' if tier else f'（1 冷写 + {len(warm)} 热读）'
        probe_data = {
            'kind': 'prefix_cache_probe',
            'tier': rules.get('cache_tier') or '',
            'reported': reported,
            'field': field_name,
            'input_tokens': [s['input_tokens'] for s in cache_series],
            'cached_tokens': [s['read'] for s in cache_series],
            'cache_write_tokens': [s['write'] for s in cache_series],
            'hit_ratios': [s['hit_ratio'] for s in cache_series],
            'latencies_ms': [s['elapsed_ms'] for s in cache_series],
            'warm_hits': warm_hits,
            'warm_total': len(warm),
            'hit': warm_hits > 0,
            'max_cached': max_cached,
            'max_hit_ratio': max_ratio,
        }
        check('prefix_cache_probe', '前缀缓存命中探测' + tier_tag,
              '观测热请求缓存命中与路由稳定性（A 命中而 B 未命中时记 B 级差异）',
              probe_data, True, fact=probe_data,
              scope=f'Step 1 冷写带随机标识的固定长前缀，随后连续 {len(warm)} 次同前缀不同尾问热读；对比缓存命中 Token、命中率及多副本路由稳定性')
    if expected_steps > 1:
        check('steps', '多步骤已完成', expected_steps, len(evidence), len(evidence) == expected_steps)
    passed = all(c['status'] == 'pass' for c in checks)
    failures = [c['name'] for c in checks if c['status'] != 'pass']
    return dict(checks=checks, facts=facts, verdict='pass' if passed else 'fail', evidence_complete=True,
                reference_usable=True, reason='已通过本用例声明的检查项' if passed else '未满足：' + '、'.join(failures))


def compare(result, reference):
    def conclusion(status, reason, differences=None):
        diffs = differences or []
        sev_counts = {'A': 0, 'B': 0, 'C': 0}
        for d in diffs:
            lvl = d.get('severity')
            if lvl in sev_counts:
                sev_counts[lvl] += 1
        highest = next((lvl for lvl in ('A', 'B', 'C') if sev_counts[lvl] > 0), None)
        return dict(status=status, reason=reason, differences=diffs, basis='platform_a',
                    severity=highest, severity_counts=sev_counts)
    sig_ok = False
    if reference:
        if reference.get('case_signature') and result.get('case_signature'):
            sig_ok = reference['case_signature'] == result['case_signature']
        else:
            sig_ok = bool(reference.get('signature')) and reference['signature'] == result.get('signature')
    if not reference or not sig_ok:
        return conclusion('inconclusive', '缺少相同请求条件及规则版本的 A 平台基准')
    if not reference.get('evidence_complete', reference.get('reference_usable')) or not result.get('evidence_complete', result.get('reference_usable')):
        return conclusion('inconclusive', '至少一侧响应未完整采集，或发生鉴权、限流、服务异常，无法完成本次对比')
    if not reference.get('facts') or not result.get('facts'):
        return conclusion('inconclusive', '缺少有效比较字段，无法判定')
    differences = []
    labels = {c['id']: c['name'] for c in reference['checks'] + result['checks']}
    for key in sorted(reference['facts']):
        left, right = reference['facts'].get(key), result['facts'].get(key)
        if right is None and _is_optional_error_fact(key, reference['facts']):
            continue
        if right is None:
            same, diagnosis = False, None
        elif _facts_match(key, left, right):
            same, diagnosis = True, None
        else:
            same, diagnosis = _compare_fact(left['observed'], right['observed'])
        if not same:
            severity = classify_difference(
                key, left, right,
                reference_facts=reference.get('facts'),
                result_facts=result.get('facts'),
            )
            if not diagnosis:
                diagnosis = _positive_superset_diagnosis(
                    key, left, right,
                    reference_facts=reference.get('facts'),
                    result_facts=result.get('facts'),
                )
            diff_entry = dict(id=key, name=labels.get(key, key), severity=severity,
                              severity_label=SEVERITY_LABELS[severity], reference=left, candidate=right)
            if diagnosis:
                diff_entry['diagnosis'] = diagnosis
            differences.append(diff_entry)
    differences.sort(key=lambda d: (SEVERITY_RANK.get(d['severity'], 9), d['id']))
    if differences:
        sev_counts = {'A': 0, 'B': 0, 'C': 0}
        for d in differences:
            sev_counts[d['severity']] += 1
        highest = next(lvl for lvl in ('A', 'B', 'C') if sev_counts[lvl] > 0)
        parts = [f'{lvl} 级 {sev_counts[lvl]} 项' for lvl in ('A', 'B', 'C') if sev_counts[lvl]]
        reason = f"B 与 A 在 {len(differences)} 项已比较行为上不一致（最高 {SEVERITY_LABELS[highest]}：{'、'.join(parts)}）"
    else:
        reason = 'B 与 A 的已比较行为一致；预设用例检查仅作辅助说明'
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
