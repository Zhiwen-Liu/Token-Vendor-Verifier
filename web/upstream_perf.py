"""Read Tencent's performance reference data without importing the downloaded script."""
import ast
from functools import lru_cache
import math
from pathlib import Path
import re

from tvv.perf.scripts import sla_eval


# Only model membership and measurement values may change independently of the
# installed evaluator. Compare the code that interprets them, not the whole file.
_DATA = {'_ADMISSION_TABLES', '_ADMISSION_KEYS'}
_RULES = {
    '_ADMISSION_BANDS', '_ADMISSION_KEY_INDEX', 'DEFAULT_ADMISSION_RATIO', 'ADMISSION_RATIO',
    'ABSOLUTE_SLA_ENABLED', '_env_admission_ratio', 'set_admission_ratio', 'parse_admission_ratio',
    'FIELD_P50_TTFT', 'FIELD_P95_TTFT', 'FIELD_P50_RATE', 'FIELD_P5_RATE', 'FIELD_SUCCESS',
    '_norm_model_name', 'admission_model_key', '_bucket_tokens', 'admission_band',
    'admission_baseline', 'admission_threshold_rows', '_check_high', '_check_low',
    'evaluate_admission_row', '_mark_success_rate', 'evaluate_report_row',
}
_CHANGED = '上游性能准入规则、分桶或指标定义已变化，需要适配后再更新'


class ExternalTable(ValueError):
    """Tencent no longer publishes the values in the public script."""


def _definition(node):
    if isinstance(node, ast.FunctionDef):
        return node.name, node
    if isinstance(node, ast.AnnAssign):
        target = node.target
    elif isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
    else:
        return None, None
    return (target.id, node.value) if isinstance(target, ast.Name) else (None, None)


def _signature(node):
    # The two bundled releases spell type hints differently. Keep all operational
    # expressions, including percentile unpacking order and ratio comparisons.
    if isinstance(node, ast.FunctionDef):
        if ast.get_docstring(node) is not None:
            node.body.pop(0)
        node.returns = None
        for part in ast.walk(node):
            if isinstance(part, (ast.arg, ast.AnnAssign)):
                part.annotation = None
    return ast.dump(node)


def _read(source):
    if not isinstance(source, str) or len(source) > 256 * 1024:
        raise ValueError('上游性能脚本过大或格式无效')
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, OverflowError, RecursionError, MemoryError):
        raise ValueError('无法解析上游性能脚本，请核对文件格式') from None
    for index, _ in enumerate(ast.walk(tree)):
        if index >= 24000:
            raise ValueError('上游性能脚本过于复杂')

    rules, data = {}, {}
    for node in tree.body:
        name, value = _definition(node)
        # 5abb35d declares an empty dict, then assigns the result of a private
        # loader. Do not call it or consult any local environment variables.
        if (name == '_ADMISSION_TABLES' and isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name) and value.func.id == '_load_admission_tables'):
            raise ExternalTable('腾讯已改为从外部加载分桶准入值，公开脚本中没有可更新的性能数据。')
        if name in _DATA or name in _RULES:
            if name in data or name in rules or value is None:
                raise ValueError('上游性能脚本含有重复或不完整的准入定义')
            if name in _DATA:
                data[name] = value
            else:
                rules[name] = _signature(value)
        else:
            # Reject additional writes, aliases and in-place edits outside the
            # inspected declarations. No expression in this file is evaluated.
            for ref in ast.walk(node):
                if isinstance(ref, ast.Name) and (ref.id in _DATA or
                        (ref.id in _RULES and not isinstance(ref.ctx, ast.Load))):
                    raise ValueError('上游性能准入表包含额外操作，无法静态核对')
    if data.keys() != _DATA or rules.keys() != _RULES:
        raise ValueError('上游性能准入表或判定规则不完整，已保留当前版本')
    return rules, data


@lru_cache(maxsize=1)
def _installed_rules():
    try:
        source = Path(sla_eval.__file__).read_text(encoding='utf-8')
        # Both shipped upstream versions predate the local fix for numeric
        # percentage input (df06d5f). Web tasks always parse this option locally.
        earlier = source.replace('v = float(raw)\n        pct = v > 1', 'v, pct = float(raw), False', 1)
        return _read(source)[0], _read(earlier)[0]
    except (OSError, ValueError):
        raise ValueError('无法核对本地性能准入规则，请检查框架版本') from None


def _string(node):
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
        raise ValueError('性能基线的模型或分桶名称必须是固定字符串')
    return node.value


def _items(node, limit):
    # Keep the original AST pairs so repeated keys cannot silently overwrite data.
    if not isinstance(node, ast.Dict) or not 1 <= len(node.keys) <= limit:
        raise ValueError('性能基线的模型或分桶数量异常')
    keys = [_string(k) for k in node.keys]
    if len(keys) != len(set(keys)):
        raise ValueError('性能基线存在重复的模型或分桶')
    return zip(keys, node.values)


def _metrics(node):
    if not isinstance(node, ast.Tuple) or len(node.elts) != 4:
        raise ValueError('每个性能分桶应有四项准入指标')
    values = []
    for item in node.elts:
        if not isinstance(item, ast.Constant) or type(item.value) not in (int, float):
            raise ValueError('性能基线只能使用固定数值')
        value = item.value
        # Values must be usable in browser-side comparisons and as divisors.
        if not 0 < value < 2**53 or not math.isfinite(1 / value):
            raise ValueError('性能基线指标必须是有效正数')
        values.append(value)
    if values[1] > values[0] or values[2] > values[3]:
        raise ValueError('上游性能基线 TPS 或 TTFT 分位数顺序异常')
    return values


def parse_table(source: str) -> dict:
    """Return JSON-compatible model → band → [TPS P50, TPS P5, TTFT P50, TTFT P95]."""
    try:
        rules, data = _read(source)
    except (RecursionError, MemoryError, OverflowError):
        raise ValueError('上游性能脚本过于复杂') from None
    if rules not in _installed_rules():
        raise ValueError(_CHANGED)
    bands = dict(sla_eval._ADMISSION_BANDS)
    table = {}
    for model, node in _items(data['_ADMISSION_TABLES'], 128):
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_./+-]{0,127}', model):
            raise ValueError('上游性能模型名称格式异常')
        table[model] = {band: _metrics(row) for band, row in _items(node, len(bands))}
        if table[model].keys() != bands.keys():
            raise ValueError('上游性能基线分桶缺失或发生变化')
    keys = data['_ADMISSION_KEYS']
    if (not isinstance(keys, ast.Tuple) or len(keys.elts) != len(table)
            or {_string(k) for k in keys.elts} != set(table)
            or len({sla_eval._norm_model_name(k) for k in table}) != len(table)):
        raise ValueError('上游性能模型清单与准入表不一致或名称冲突')
    return table
