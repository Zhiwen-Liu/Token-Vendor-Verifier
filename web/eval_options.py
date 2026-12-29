"""Public, validated effect evaluation overrides. No arbitrary command or JSON passthrough."""
from datetime import date
import math
import re

# Keep identifiers identical to the installed adapters. Video lists are
# supplied by the native registry (read without importing the engine).
SUBSETS = {
    'mmlu_pro': ['computer science', 'math', 'chemistry', 'engineering', 'law', 'biology',
                 'health', 'physics', 'business', 'philosophy', 'economics', 'other', 'psychology', 'history'],
    'tau2_bench': ['airline', 'retail', 'telecom'],
    'longbench_v2': ['short', 'medium', 'long'],
    'live_code_bench': ['release_latest', *[f'release_v{i}' for i in range(1, 7)],
                        *[f'v{i}' if i == j else f'v{i}_v{j}' for i in range(1, 7) for j in range(i, 7)]],
}
VIDEOS = ('mvbench', 'tvbench', 'videomme_v2')
SUBSET_KEYS = {ds: ds.replace('_', '-') + '-subset' for ds in (*SUBSETS, *VIDEOS)}
START, END = 'live-code-bench-start-date', 'live-code-bench-end-date'
DATASET_KEYS = {**{key: ds for ds, key in SUBSET_KEYS.items()}, 'include-multi-modal': 'hle',
                START: 'live_code_bench', END: 'live_code_bench'}
LABELS = {'thinking': '思考模式', 'reasoning-effort': '推理强度', 'max-tokens': '输出上限',
          'temperature': '温度', 'top-p': 'Top P', 'top-k': 'Top K', 'seed': 'Seed',
          'frequency-penalty': '频率惩罚', 'presence-penalty': '存在惩罚', 'stream': '流式输出'}
CHOICES = {'thinking': ('omit', 'enabled', 'disabled', 'adaptive'),
           'reasoning-effort': ('omit', 'low', 'medium', 'high', 'xhigh', 'max'),
           'stream': ('true', 'false'), 'include-multi-modal': ('true', 'false')}
RANGES = {'temperature': (0, 2), 'top-p': (0, 1), 'frequency-penalty': (-2, 2),
          'presence-penalty': (-2, 2), 'max-tokens': (1, 2**31 - 1), 'top-k': (1, 2**31 - 1),
          'seed': (-2**63, 2**63 - 1)}
INTEGERS = {'top-k', 'max-tokens', 'seed'}
KEYS = LABELS.keys() | DATASET_KEYS.keys()


def choices():
    from .engine import video_subsets
    return {**SUBSETS, **video_subsets()}


def restrict(options, datasets):
    return {k: v for k, v in options.items() if k not in DATASET_KEYS or DATASET_KEYS[k] in datasets}


def validate(options, datasets):
    if restrict(options, datasets) != options:
        raise ValueError('请只配置已选择的数据集')
    for k, value in options.items():
        if k in CHOICES and value not in CHOICES[k]:
            raise ValueError(f'{LABELS.get(k, "HLE 多模态")}选项无效')
        if k in RANGES:
            if k in ('temperature', 'max-tokens') and value == 'omit':
                continue
            lo, hi = RANGES[k]
            try:
                if len(value) > 40 or not re.fullmatch(r'-?\d+' if k in INTEGERS else r'-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?', value):
                    raise ValueError
                n = int(value) if k in INTEGERS else float(value)
                if not math.isfinite(n) or not lo <= n <= hi:
                    raise ValueError
            except ValueError:
                raise ValueError(f'{LABELS[k]}须为 {lo} 至 {hi} 的{"整数" if k in INTEGERS else "数值"}') from None
        if k in (START, END):
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                raise ValueError('LiveCodeBench 日期须为 YYYY-MM-DD')
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ValueError('LiveCodeBench 日期无效') from None
    if START in options and END in options and options[START] > options[END]:
        raise ValueError('LiveCodeBench 开始日期不能晚于结束日期')
    for ds, key in SUBSET_KEYS.items():
        if key not in options:
            continue
        if options[key] == 'all' and ds in VIDEOS:
            continue
        values = [part.strip() for part in options[key].split(',')]
        allowed = choices()[ds]
        if len(values) != len(set(values)) or 'all' in values or set(values) - set(allowed):
            raise ValueError(f'{ds} 子集无效，请重新选择')
        options[key] = ','.join(s for s in allowed if s in values)


def dataset_args(ds, options):
    """EvalScope dataset_args, shared by the offline probe and the actual run."""
    args, extra = {}, {}
    if key := SUBSET_KEYS.get(ds):
        if value := options.get(key):
            args['subset_list'] = (choices()[ds] if value == 'all' and ds in ('mvbench', 'tvbench')
                                   else value.split(','))
    if ds == 'hle' and 'include-multi-modal' in options:
        extra['include_multi_modal'] = options['include-multi-modal'] == 'true'
    if ds == 'live_code_bench':
        for key, name in [(START, 'start_date'), (END, 'end_date')]:
            if key in options:
                extra[name] = options[key]
    if extra:
        args['extra_params'] = extra
    return args


def freeze(ds, opts, row, multimedia):
    """Freeze resolved settings, not just pointers to mutable registry defaults."""
    row['multimodal'] = bool(multimedia)
    row['stream'] = opts.get('stream', 'true') == 'true'
    for key in LABELS:
        if key not in opts or key == 'stream':
            continue
        value = opts[key]
        if value != 'omit' and key in RANGES:
            value = int(value) if key in INTEGERS else float(value)
        row[key.replace('-', '_')] = value
    row['dataset_args'] = dataset_args(ds, opts)
    return row


def scope(ds, row):
    args = row.get('dataset_args', {})
    extra = args.get('extra_params', {})
    if ds == 'hle':
        return '含多模态' if extra.get('include_multi_modal') else '仅文本'
    subsets = args.get('subset_list', [])
    if ds in ('mvbench', 'tvbench') and not subsets:
        return '默认 · ' + ('action_antonym' if ds == 'mvbench' else 'action_count')
    if ds == 'videomme_v2' and not subsets:
        return '全部'
    if ds not in SUBSET_KEYS:
        return ''
    value = '全部' if subsets == ['all'] else '、'.join(subsets) or '框架默认'
    if ds == 'live_code_bench' and extra:
        value += ' · ' + extra.get('start_date', '不限') + ' 至 ' + extra.get('end_date', '不限')
    return value
