"""Input accounting and warm cache comparisons. Missing telemetry never means zero."""
from fractions import Fraction
from statistics import median


def _count(n):
    return type(n) is int and n >= 0


def effective_input_tokens(protocol, usage):
    if not isinstance(usage, dict):
        return None
    fields = ['prompt_tokens' if protocol == 'openai' else 'input_tokens']
    if protocol == 'anthropic':
        fields.extend(k for k in ('cache_creation_input_tokens', 'cache_read_input_tokens') if k in usage)
    values = [usage.get(k) for k in fields]
    return sum(values) if all(map(_count, values)) else None


def extract_cache_usage(protocol, usage):
    usage = usage if isinstance(usage, dict) else {}
    total = effective_input_tokens(protocol, usage)
    reads = ['prompt_tokens_details.cached_tokens', 'prompt_cache_hit_tokens', 'cache_read_input_tokens']
    writes = ['cache_creation_input_tokens']
    if protocol == 'responses':
        reads.insert(0, 'input_tokens_details.cached_tokens')
    elif protocol == 'anthropic':
        reads = ['cache_read_input_tokens', 'prompt_tokens_details.cached_tokens']
    else:
        writes.insert(0, 'prompt_tokens_details.cache_write_tokens')
    issues = []

    def extract(fields):
        found = {}
        for path in fields:
            name, _, part = path.partition('.')
            if name not in usage:
                continue
            val = usage[name]
            if part:
                if not isinstance(val, dict) or part not in val:
                    continue
                val = val[part]
            if not _count(val):
                issues.append(path + ' 非有效计数')
            else:
                found[path] = val
        if len(set(found.values())) > 1:
            issues.append('多个缓存字段读数冲突')
        key = max(found, key=found.get, default=None)
        return key, found.get(key)

    rkey, read = extract(reads)
    wkey, write = extract(writes)
    if total is not None:
        if (read or 0) > total or (write or 0) > total:
            issues.append('缓存用量超过输入总量')
        if 'prompt_cache_miss_tokens' in usage:
            miss = usage['prompt_cache_miss_tokens']
            if not _count(miss) or miss > total or (read is not None and read + miss != total):
                issues.append('命中与未命中计量不符合输入总量')
    return dict(read=read, write=write, field=rkey or wkey, reported=read is not None or write is not None,
                issues=issues, input_tokens=total,
                hit_ratio=read / total if total and read is not None and not issues else None)


def cache_summary(samples, tier):
    warm = samples[1:]
    valid = [s for s in warm if s['hit_ratio'] is not None]
    hits = sum(s['read'] > 0 for s in valid)
    ratios = [s['hit_ratio'] for s in valid]
    # Do not extrapolate partial warm measurements, or count the initial request as a read.
    total = sum(s['input_tokens'] for s in valid)
    cached = sum(s['read'] for s in valid)
    return dict(kind='prefix_cache_probe', tier=tier,
                reported=any(s['reported'] for s in samples),
                field=next((s['field'] for s in samples if s['field']), None),
                input_tokens=[s['input_tokens'] for s in samples],
                cached_tokens=[s['read'] for s in samples],
                cache_write_tokens=[s['write'] for s in samples],
                hit_ratios=[s['hit_ratio'] for s in samples],
                invalid_steps=[i for i, s in enumerate(samples, 1) if s['issues']],
                latencies_ms=[s.get('elapsed_ms') for s in samples],
                warm_hits=hits, warm_total=len(warm), warm_reported=len(valid), hit=bool(hits),
                max_cached=max((s['read'] for s in valid), default=None),
                min_hit_ratio=min(ratios, default=None), max_hit_ratio=max(ratios, default=None),
                weighted_hit_ratio=cached / total if total and len(valid) == len(warm) else None)


def _cache_result(a, b):
    if a['invalid_steps'] or b['invalid_steps']:
        return ('A' if a['invalid_steps'] != b['invalid_steps'] else 'unknown'), '缓存读数异常，无法核算整体比例'
    if a['weighted_hit_ratio'] is None or b['weighted_hit_ratio'] is None:
        return 'unknown', '热请求读数不全，无法核算命中率。未上报与明确零命中分开记录'
    if not a['hit']:
        if b['hit']:
            return 'note', '仅供应商观察到缓存命中'
        return 'unknown', '两侧均未观察到缓存复用'
    if not b['hit']:
        return 'A', '原厂已命中，供应商热请求均明确上报零命中'
    # Use integer ratios for exact 10/20 percentage point boundaries.
    def ratio(x):
        return Fraction(sum(x['cached_tokens'][1:]), sum(x['input_tokens'][1:]))
    delta = (ratio(a) - ratio(b)) * 100
    label = f'热请求加权命中率相差 {float(-delta):+.2f} 个百分点'
    if delta > 20:
        return 'A', label
    if delta > 10:
        return 'B', label
    if delta < 0 or a['warm_hits'] != b['warm_hits']:
        return 'note', label + '。逐次波动仅供观察'
    return 'same', label


def compare_meter(a, b):
    """Return a severity, same, note, or unknown together with the evidence."""
    kind = a['kind']
    if kind == 'prefix_cache_probe':
        return _cache_result(a, b)
    if kind == 'clear_thinking_effect':
        if a['cleared'] != b['cleared']:
            return 'B', f"历史思考输入增量不同，A 为 {a['delta']:+d}，B 为 {b['delta']:+d}"
        return 'same', '仅反映输入增量，不能直接确认内部处理'
    if kind == 'input_token_repeat':
        if not a['stable'] or not b['stable']:
            if a['stable'] != b['stable'] or a['spread'] != b['spread']:
                return 'A', f"相同请求输入计量波动，A {a['values']}，B {b['values']}"
            return 'unknown', '两侧重复计量均有波动，无法确认稳定性'
        offset = median(b['values']) - median(a['values'])
        return ('B' if abs(offset) > 12 else 'same'), f'输入计量基线差 {offset:+} Token'
    if kind == 'tolerance_delta':
        da, db = a['delta'], b['delta']
        diff = db - da
        tol = max(a['abs_tol'], abs(da) * a['rel_tol'])
        label = f"{a['feature']}增量差 {diff:+d} Token，容差 ±{tol:g} Token"
        if abs(diff) <= tol:
            return 'same', label
        if da > 0 >= db or (da > 0 and db >= 4 * da):
            return 'A', label
        return 'B', label
    base = b['t0'] - a['t0'] if kind == 'tolerance_slope' else None
    field = 'delta' if base is not None else 'value'
    left, right = a[field], b[field]
    if left is None or right is None or left <= 0:
        return 'unknown', '缺少有效的原厂输入基数或可比用量'
    diff = right - left
    label = f'输入相差 {diff:+d} Token（{diff / left:+.2%}）'
    if base is not None:
        label += f'，短文本固定开销差 {base:+d} Token'
    if abs(diff) * 100 > left * 5:
        return 'A', label
    if abs(diff) * 100 > left * 2 or (base is not None and abs(base) > 12):
        return 'B', label
    return 'same', label
