"""Read-only verification of older TVV runs that predate benchmark_stream_stats.json."""
import json
import math
import re
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from .baselines import METRICS


_SUMMARY = ('TTFT (ms)', 'TPOT (ms)', 'ITL (ms)', 'Output Throughput (tok/s)',
            'Total Throughput (tok/s)', 'Req Throughput (req/s)', 'Avg Latency (s)')
_MIB = 1024 * 1024


class _Invalid(ValueError):
    """Only these validation errors are safe to display to the user."""


def _one(items, what):
    if not items:
        raise _Invalid(f'找不到匹配的{what}，无法补齐')
    if len(items) != 1:
        raise _Invalid(f'匹配到多份{what}，无法唯一确定来源')
    return items[0]


def _check_file(root, path, limit):
    if (path.is_symlink() or not path.is_file() or
            not path.resolve().is_relative_to(root) or path.stat().st_size > limit):
        raise _Invalid('原始性能报告路径或大小异常，无法补齐')


def _count(value, *, minimum=1):
    n = float(value)
    if isinstance(value, bool) or not n.is_integer() or n < minimum:
        raise _Invalid('报告中的并发数或请求数无效')
    return int(n)


def _fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _Invalid('原任务汇总存在重复字段')
    return obj


def _summary(root, bucket, parallel, saved):
    candidates = []
    for path in root.rglob('benchmark_summary.json'):
        run = path.relative_to(root).parts[0]
        match = re.fullmatch(r'parallel_(\d+)_number_\d+', path.parent.name)
        if run.startswith(f'perf-{bucket}-') and match and int(match[1]) == parallel:
            candidates.append(path)
    path = _one(candidates, '阶段汇总')
    _check_file(root, path, 256 * 1024)
    summary = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_fields)
    total, success = _count(summary['Total Requests']), _count(summary['Success Requests'])
    if (_count(summary['Concurrency']) != parallel or success > total or
            ('Failed Requests' in summary and _count(summary['Failed Requests'], minimum=0) != total - success)):
        raise _Invalid('阶段汇总的并发数或成功请求数不符')
    if not all(name in saved and name in summary and
               type(summary[name]) in (int, float) and 0 <= summary[name] < math.inf and
               round(summary[name], 4) == saved[name] for name in _SUMMARY):
        raise _Invalid('原任务汇总与已保存的七项指标不符，无法补齐')
    return root / path.relative_to(root).parts[0], total, success


def _xml(raw):
    # Both the worksheet and the native dashboard matrix use a small XML subset.
    # No entity declarations, DTDs or encoding overrides from input documents.
    if b'<!' in raw or b'\0' in raw:
        raise _Invalid('原报告表格格式不受支持')
    return ET.fromstring(raw.decode('utf-8'))


def _excel_rows(path):
    # The first worksheet contains performance metrics. Never load failure sheets.
    with ZipFile(path) as book:
        def read(name):
            info = book.getinfo(name)
            if info.file_size > 4 * _MIB or info.compress_type not in (0, 8):
                raise _Invalid('Excel 工作表过大或压缩格式异常')
            return _xml(book.read(info))

        names = book.namelist()
        if len(names) > 128 or len(names) != len(set(names)):
            raise _Invalid('Excel 工作簿结构异常')
        strings = []
        if 'xl/sharedStrings.xml' in names:
            strings = [''.join(item.itertext()) for item in read('xl/sharedStrings.xml')]
        sheet = read('xl/worksheets/sheet1.xml')
    rows = []
    for row in sheet.findall('./{*}sheetData/{*}row'):
        values = {}
        for cell in row.findall('{*}c'):
            col = cell.attrib['r'].rstrip('0123456789')
            if col in values or cell.find('{*}f') is not None:
                raise _Invalid('Excel 指标行包含重复列或公式')
            text = ''.join(cell.itertext())
            if cell.get('t') == 's':
                if not text.isdecimal():
                    raise _Invalid('Excel 字符串索引无效')
                text = strings[int(text)]
            values[col] = text
        rows.append(values)
    return rows


def _html_rows(path, bucket):
    # Only parse the matrix for the exact bucket, not the SLA note or failures.
    html = path.read_text(encoding='utf-8')
    heading = f'<h3>档位 {bucket}</h3>'
    if html.count(heading) != 1:
        raise _Invalid('HTML 报告缺少唯一匹配的输入档位')
    section = html.split(heading, 1)[1].split('<h3>', 1)[0].split('<h2>', 1)[0]
    start, end = section.find('<table>'), section.find('</table>')
    if start < 0 or end < start or end - start > 4 * _MIB or section.count('<table>') != 1:
        raise _Invalid('HTML 报告缺少唯一的并发梯度表格')
    table = _xml(section[start:end + len('</table>')].encode('utf-8'))
    return [{i: ''.join(cell.itertext()) for i, cell in enumerate(row)}
            for row in table.iter('tr')]


def _values(rows, run, bucket, parallel, total, success, *, excel):
    report = 'Excel' if excel else 'HTML'
    labels = ('并发数', '总请求数', '成功数') if excel else ('并发', '总请求', '成功')
    headers = {name.replace(' ', ''): col for col, name in rows[0].items()}
    if len(headers) != len(rows[0]):
        raise _Invalid(f'{report} 报告包含重复表头')
    candidates = []
    for row in rows[1:]:
        if excel and row[headers['数据集']] != f'{bucket} ({run.name})':
            continue
        if _count(row[headers[labels[0]]]) == parallel:
            candidates.append(row)
    row = _one(candidates, report + ' 指标行')
    if tuple(_count(row[headers[name]]) for name in labels[1:]) != (total, success):
        raise _Invalid(f'{report} 总请求数或成功数与原任务不符')
    values = [float(row[headers[name.replace(' ', '')]]) for name in METRICS]
    if (not all(0 < v < math.inf for v in values) or
            values[1] > values[0] or values[2] > values[3]):
        raise _Invalid(f'{report} 的四项准入分位数无效')
    return values


def recover(folder: Path, scenario: str, saved: dict[str, float]) -> dict[str, float]:
    """Return candidate percentiles only when all three original artifacts agree."""
    match = re.fullmatch(r'([0-9]+[km])\s*·\s*并发\s*([1-9][0-9]{0,8})', scenario.strip().lower())
    if not match:
        raise _Invalid('旧基线缺少明确的输入档位或并发数')
    bucket, parallel = match[1], int(match[2])
    try:
        root = folder / 'artifacts' / 'perf'
        if any(p.is_symlink() for p in (folder, root.parent, root)) or not root.is_dir():
            raise _Invalid('找不到原任务的有效性能报告目录')
        root = root.resolve()
        run, total, success = _summary(root, bucket, parallel, saved)
        # bench writes to perf-<bucket>-<timestamp>. bench-all uses one _group_*.
        dirs = [run, *(d for d in root.glob('_group_*') if d.is_dir() and not d.is_symlink())]
        html = _one([d / '性能测试报告.html' for d in dirs if (d / '性能测试报告.html').exists()],
                    'HTML 报告')
        xlsx = _one([p for d in dirs for p in d.glob('*.xlsx')], 'Excel 报告')
        if html.parent != xlsx.parent:
            raise _Invalid('两份报告不属于同一批任务')
        for path in (html, xlsx):
            _check_file(root, path, 16 * _MIB)
        stage = (run, bucket, parallel, total, success)
        raw = _values(_excel_rows(xlsx), *stage, excel=True)
        shown = _values(_html_rows(html, bucket), *stage, excel=False)
        # Native HTML rounds the full-precision workbook numbers to 3 decimals.
        if any(abs(a - b) > 0.0005001 for a, b in zip(raw, shown)):
            raise _Invalid('Excel 与 HTML 报告的分位数不一致，无法补齐')
        result = {name: round(v, digits) for name, v, digits in zip(METRICS, raw, (2, 2, 4, 4))}
        if any(v <= 0 or saved.get(k, v) != v for k, v in result.items()):
            raise _Invalid('原报告的分位数无效或与已有分位数冲突')
        return result
    except _Invalid:
        raise
    except (OSError, RuntimeError, BadZipFile, ZlibError, ET.ParseError, KeyError,
            IndexError, TypeError, ValueError, OverflowError, EOFError) as exc:
        raise _Invalid('原始性能报告缺少必要字段或文件损坏，无法补齐') from exc
