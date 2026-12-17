"""Read Tencent's small reference workbooks for diagnostics only, never as baseline input."""
from io import BytesIO
import math
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED
from zlib import error as ZlibError


_MIB = 1024 * 1024


def _xml(book, name):
    raw = book.read(name)
    if b'<!' in raw or b'\0' in raw:
        raise ValueError('Excel XML 格式不受支持')
    return ET.fromstring(raw.decode('utf-8'))


def _rows(sheet, strings):
    rows = []
    seen = set()
    for row in sheet.findall('./{*}sheetData/{*}row'):
        values = {}
        number = row.get('r')
        for cell in row.findall('{*}c'):
            addr = re.fullmatch(r'([A-Z]{1,2})([1-9][0-9]{0,4})', cell.get('r', ''))
            if not addr or addr[1] in values or number not in (None, addr[2]) or addr[2] in seen:
                raise ValueError('Excel 单元格地址异常')
            number = addr[2]
            if cell.find('{*}f') is not None or cell.get('t', 'n') not in ('n', 'inlineStr', 's'):
                raise ValueError('Excel 含有公式或不支持的单元格')
            value = ''.join(cell.itertext()).strip()
            if cell.get('t') == 's':
                if not re.fullmatch(r'[0-9]{1,5}', value):
                    raise ValueError('Excel 字符串索引异常')
                value = strings[int(value)]
            if len(value) > 256:
                raise ValueError('Excel 字段过长')
            values[addr[1]] = value
        seen.add(number)
        if len(values) > 132 or len(rows) >= 256:
            raise ValueError('Excel 表格超出核对范围')
        if any(values.values()):
            rows.append(values)
    return rows


def _sheets(raw):
    # Fixed part names only. Never extract an archive or resolve any relationship.
    if len(raw) > _MIB:
        raise ValueError('Excel 文件过大')
    with ZipFile(BytesIO(raw)) as book:
        names = book.namelist()
        if (len(names) > 64 or len(names) != len(set(names))
                or sum(info.file_size for info in book.infolist()) > 2 * _MIB
                or any(info.compress_type not in (ZIP_DEFLATED, ZIP_STORED) or info.flag_bits & 1
                       or info.file_size > _MIB for info in book.infolist())):
            raise ValueError('Excel 压缩包结构或大小异常')
        count = len(_xml(book, 'xl/workbook.xml').findall('./{*}sheets/{*}sheet'))
        parts = sorted(p for p in names if p.startswith('xl/worksheets/') and p.endswith('.xml'))
        if count not in (1, 2) or parts != [f'xl/worksheets/sheet{i + 1}.xml' for i in range(count)]:
            raise ValueError('Excel 工作表结构已变化')
        strings = []
        if 'xl/sharedStrings.xml' in names:
            strings = [''.join(s.itertext()).strip() for s in _xml(book, 'xl/sharedStrings.xml').findall('{*}si')]
        return [_rows(_xml(book, part), strings) for part in parts]


def _scores(rows):
    if len(rows) < 3 or rows[0].get('A') != '效果验收标准':
        raise ValueError('Excel 效果表结构已变化')
    header = rows[1]
    if header.get('A') != '数据集' or header.get('B') != '子项' or list(header.values()).count('浮动范围') != 1:
        raise ValueError('Excel 效果表列名已变化')
    models = {col: name for col, name in header.items() if col not in ('A', 'B') and name != '浮动范围'}
    if not models or len({m.casefold() for m in models.values()}) != len(models) or '' in models.values():
        raise ValueError('Excel 模型名缺失或重复')
    table = {}
    for row in rows[2:]:
        label = row.get('A', '').removesuffix('（HuggingFace）')
        sub = row.get('B', '')
        if label.startswith('注：') and not any(row.get(c) for c in models):
            continue
        if sub and sub != '-':
            label += f' ({sub})' if label == 'LongBench V2' else f' · {sub}'
        if not row.get('A') or label in table or row.keys() - header.keys():
            raise ValueError('Excel 数据集缺失、重复或列数异常')
        scores = {}
        for col, model in models.items():
            value = row.get(col, '')
            if value in ('', '-'):
                continue
            if not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]+)?', value) or float(value) > 100:
                raise ValueError('Excel 成绩格式或范围异常')
            scores[model] = float(value)
        table[label] = scores
    if not any(table.values()):
        raise ValueError('Excel 未找到有效成绩')
    return set(models.values()), table


def _display(value):
    return '未提供' if value is None else f'{value:.8f}'.rstrip('0').rstrip('.')


def _compare(rows, doc):
    models, table = _scores(rows)
    primary = {r['dataset']: r['scores'] for r in doc['rows']}
    current = {model for scores in primary.values() for model in scores}
    differences = []
    compared = mismatched = 0
    for label in sorted(primary.keys() & table.keys()):
        for model in sorted(current & models):
            left, right = primary[label].get(model), table[label].get(model)
            if left is None and right is None:
                continue
            if left is not None and right is not None:
                compared += 1
                if math.isclose(left, right, rel_tol=0, abs_tol=1e-8):
                    continue
                mismatched += 1
            differences.append(dict(model=model, item=label, primary=_display(left), excel=_display(right)))
    # Report coverage once per missing model/dataset, not once per empty cell.
    for left, right, kind in [(current, models, '模型'), (primary.keys(), table.keys(), '数据集')]:
        for name in sorted(left ^ right):
            differences.append(dict(model=name if kind == '模型' else '—',
                                    item='模型覆盖' if kind == '模型' else name,
                                    primary='有' if name in left else '无', excel='有' if name in right else '无'))
    summary = f'可核对 {compared} 项，分数不同 {mismatched} 项' if compared else '没有可核对的共同成绩'
    if len(differences) > mismatched:
        summary += f'，覆盖差异 {len(differences) - mismatched} 项'
    return dict(summary=summary, differences=differences, compared=compared, mismatched=mismatched)


def audit(mode, raw: bytes, doc: dict) -> dict:
    """Compare like-for-like scores; a workbook never contributes values to doc."""
    try:
        sheets = _sheets(raw)
    except (BadZipFile, OSError, RuntimeError, ZlibError, ET.ParseError, IndexError, KeyError, ValueError, EOFError):
        raise ValueError('Excel 文件损坏或格式不受支持，无法核对') from None
    if mode == 'eval' and len(sheets) == 1:
        return _compare(sheets[0], doc)
    if mode == 'perf' and len(sheets) == 2:
        ttft, otps = sheets
        if (len(ttft) > 2 and ttft[1].get('B') == '腾讯侧标准'
                and all(r.get('B', '').startswith('P90') for r in ttft[2:])
                and len(otps) > 2 and otps[1].get('A') == '模型激活参数' and otps[1].get('C') == '腾讯侧OTPS要求'):
            return dict(summary='Excel 按输入长度列出 TTFT P90 上限，按模型参数量列出 OTPS 要求，'
                                '与逐模型分桶的 TPS、TTFT 分位数不可直接比较。',
                        differences=[], compared=0, mismatched=0)
    raise ValueError('Excel 验收表结构已变化，无法核对')
