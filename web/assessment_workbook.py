"""Plain-data workbooks. Identifiers and untrusted text are always string cells."""
from __future__ import annotations

import json
import math
from collections.abc import Iterable
from typing import BinaryIO

import xlsxwriter


def _chunks(value):
    if value is None:
        return ['未留存']
    if isinstance(value, (bool, int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return ['未留存']
        return [value]
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    # Excel counts UTF-16 units. Do not bisect a surrogate pair or drop long SSE bodies.
    if len(value) < 16000:
        return [value]
    parts, start, units = [], 0, 0
    for pos, char in enumerate(value):
        n = 2 if ord(char) > 0xffff else 1
        if units + n > 32000:
            parts.append(value[start:pos])
            start, units = pos, 0
        units += n
    parts.append(value[start:])
    return parts


def write_workbook(stream: BinaryIO, sheets: Iterable):
    with xlsxwriter.Workbook(stream, {'constant_memory': True, 'strings_to_formulas': False,
                                      'strings_to_urls': False, 'use_zip64': True}) as book:
        heading = book.add_format({'bold': True, 'font_color': '#FFFFFF', 'bg_color': '#214768',
                                   'valign': 'vcenter'})
        text = book.add_format({'valign': 'top', 'text_wrap': True})
        numeric = book.add_format({'num_format': '0.00##', 'valign': 'top'})
        for name, columns, rows in sheets:
            headers = ['记录号', '分段', '总段数', *columns]
            sheet = None
            part = line = 0

            def start_page():
                nonlocal sheet, part, line
                if sheet is not None:
                    sheet.autofilter(0, 0, line - 1, len(headers) - 1)
                part += 1
                sheet = book.add_worksheet(name if part == 1 else f'{name}-{part}')
                sheet.freeze_panes(1, 1)
                sheet.set_row(0, 24)
                sheet.write_row(0, 0, headers, heading)
                for index, label in enumerate(headers):
                    width = 58 if any(w in label for w in ('响应体', '请求体', '原文', 'URL', '模型回答')) else 21
                    sheet.set_column(index, index, 10 if index < 3 else max(width, len(label)*2+4))
                line = 1

            start_page()
            for number, row in enumerate(rows, 1):
                cells = [_chunks(row.get(k)) for k in columns]
                size = max(map(len, cells), default=1)
                for chunk in range(size):
                    if line == 1048576:
                        start_page()
                    sheet.write_row(line, 0, (number, chunk + 1, size))
                    for col, parts in enumerate(cells, 3):
                        if chunk >= len(parts):
                            continue
                        val = parts[chunk]
                        if isinstance(val, str):
                            sheet.write_string(line, col, val, text)
                        else:
                            sheet.write(line, col, val, numeric if isinstance(val, float) else None)
                    line += 1
            sheet.autofilter(0, 0, line - 1, len(headers) - 1)
