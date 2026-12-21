"""Compare equivalent observations, keeping diagnostics separate from differences."""
import json
from collections import Counter

from .metering import compare_meter

SEVERITY_LABELS = {'A': '严重差异', 'B': '一般差异'}


def classify_difference(key, left, right, *, reference_facts=None, result_facts=None):
    a = (left or {}).get('observed')
    b = (right or {}).get('observed')
    if isinstance(a, dict) and isinstance(b, dict) and a.get('kind') in (
            'tolerance_slope', 'tolerance_delta', 'tolerance_value', 'input_token_repeat',
            'clear_thinking_effect', 'prefix_cache_probe'):
        level, _ = compare_meter(a, b)
        if level in SEVERITY_LABELS:
            return level
    return (right or {}).get('severity') or (left or {}).get('severity') or 'A'


def _error(a, b):
    if a['field'] and b['field'] and a['field'] != b['field']:
        return 'A', '拒绝所指字段不同'
    if a['reason'] and b['reason'] and a['reason'] != b['reason']:
        return 'A', '拒绝原因不同'
    if a['target'] or b['target']:
        if not all((a['field'], b['field'], a['reason'], b['reason'])):
            return 'unknown', '仅确认两侧均拒绝，缺少可比的异常字段或具体原因'
        if a['field'] != a['target'] and b['field'] != b['target']:
            return 'unknown', '两侧均未指向目标字段'
    if not a['reason'] or not b['reason']:
        return 'unknown', '已观察到拒绝，缺少可核对的拒绝原因'
    return 'same', '两侧拒绝原因一致'


def _judge(key, left, right):
    """Return same, note, unknown or a formal severity, plus an optional explanation."""
    mode = left.get('mode') or right.get('mode')
    a, b = left.get('observed'), right.get('observed')
    note = left.get('note') or right.get('note')
    unknown = left.get('uncertain') or right.get('uncertain')
    if unknown:
        if left.get('mode') == right.get('mode') == 'boundary' and left['valid'] != right['valid']:
            return 'A', '一侧上报用量超过指定上限，另一侧自然结束且未超过上限'
        return 'unknown', unknown
    if mode == 'meter':
        return compare_meter(a, b)
    if key.endswith('.error'):
        return _error(a, b)
    same = json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    if mode == 'observe':
        return ('note' if not same or note else 'same'), note or ''
    if mode == 'variant' and left.get('valid') and right.get('valid'):
        return ('same' if same else 'note'), ''
    if mode == 'detail' or same:
        return 'same', ''
    return classify_difference(key, left, right), ''


def compare(result, reference):
    """A is the live or rebuilt reference. Neither side's legacy verdict decides the outcome."""
    differences, notes, behaviors, gaps = [], [], [], []
    ref = reference or {}
    a, b = ref.get('facts') or {}, result.get('facts') or {}
    is_default = bool(ref.get('is_default') or result.get('is_default'))

    def conclusion(status, reason):
        differences.sort(key=lambda d: d['severity'])
        counts = Counter(d['severity'] for d in differences)
        return dict(status=status, reason=reason, differences=differences, observations=notes, behaviors=behaviors,
                    is_default=is_default, basis='platform_a', severity=differences[0]['severity'] if differences else None,
                    severity_counts={k: counts[k] for k in SEVERITY_LABELS}, evidence_gaps=gaps)

    sig = 'case_signature' if ref.get('case_signature') and result.get('case_signature') else 'signature'
    if not ref.get(sig) or ref.get(sig) != result.get(sig):
        return conclusion('inconclusive', '缺少同一请求条件的对照，请补采对应的完整用例')
    unusable = [f"{role} · {side.get('reason') or '响应不完整'}" for role, side in (('A', ref), ('B', result))
                if not side.get('evidence_complete', side.get('reference_usable'))]
    if unusable:
        return conclusion('inconclusive', '，'.join(unusable))
    if not a or not b:
        return conclusion('inconclusive', '缺少有效比较字段')
    if a.get('step1.image_inputs') != b.get('step1.image_inputs'):
        return conclusion('inconclusive', '两侧图片或排列顺序不同，请按相同图片组重新采集')
    labels = {c['id']: c['name'] for side in (ref, result) for c in side.get('checks', [])}

    def record(key, level, diagnosis='', name=None):
        left, right = a.get(key), b.get(key)
        title = name or labels.get(key, key)
        reason = diagnosis or (left or {}).get('note') or (right or {}).get('note') or ''
        if level == 'unknown':
            gaps.append(reason or title)
        elif level != 'same':
            entry = dict(id=key, name=title, reference=left, candidate=right)
            if reason:
                entry['diagnosis'] = reason
            if level == 'note':
                notes.append(entry)
            else:
                differences.append(dict(entry, severity=level, severity_label=SEVERITY_LABELS[level]))
        status = {'same': 'consistent', 'unknown': 'inconclusive', 'note': 'observation'}.get(level, 'different')
        behaviors.append(dict(id=key, name=title, mode=(left or right).get('mode', 'compare'),
                              reference=(left or {}).get('observed'),
                              candidate=(right or {}).get('observed'), status=status, diagnosis=reason,
                              severity=level if level in SEVERITY_LABELS else None))

    for key in dict.fromkeys([*a, *b]):
        left, right = a.get(key), b.get(key)
        prefix, _, field = key.partition('.')
        if prefix.startswith('step') and field:
            handling = prefix + '.handling'
            if not a.get(handling) or not b.get(handling):
                # An unmet prerequisite cannot create dozens of fictional differences.
                continue
            if a[handling]['observed'] != b[handling]['observed'] and field not in ('handling', 'http'):
                continue
        if not left or not right:
            fact = left or right
            if fact.get('mode') == 'observe':
                record(key, 'note')
            elif key.endswith('.cache_invalid'):
                record(key, 'A', '缓存计量关系异常')
            elif key == 'steps' or fact.get('uncertain'):
                record(key, 'unknown', fact.get('uncertain') or '未完成可比的后续步骤')
            elif key.endswith('.web_search_status') or key.endswith('.web_search_links'):
                continue
            elif fact.get('mode') != 'meter':
                record(key, 'unknown', '缺少可比字段 · ' + labels.get(key, key))
            continue
        level, reason = _judge(key, left, right)
        if key.endswith('.long_input_tokens') and level == 'A':
            anchors = b.get(prefix + '.anchors', {}).get('observed')
            if anchors and not all(anchors) and right['observed']['value'] < left['observed']['value']:
                reason += '。输入量显著偏少且标记未完整召回，疑似上下文截断'
        record(key, level, reason)
        if level != 'note' and (left.get('note') or right.get('note')):
            # A diagnostic about one side can coexist with identical or different observations.
            notes.append(dict(id=key, name=labels.get(key, key), reference=left, candidate=right,
                              diagnosis=left.get('note') or right.get('note')))
    if differences:
        high = sum(d['severity'] == 'A' for d in differences)
        reason = f'严重差异 {high} 项，一般差异 {len(differences)-high} 项'
        if gaps:
            reason += f'，另有 {len(gaps)} 项缺少验证依据'
        return conclusion('different', reason)
    if gaps:
        return conclusion('inconclusive', '。'.join(dict.fromkeys(gaps)))
    if a.get('step1.handling', {}).get('observed') == 'rejected':
        return conclusion('consistent', '两侧均拒绝本次请求，拒绝行为一致')
    return conclusion('consistent', 'B 与 A 的已比较行为一致')
