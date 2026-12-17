"""Recovery uses only matching native report rows, never thresholds or another stage."""
import json
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from web.perf_recovery import recover


SAVED = {'TTFT (ms)': 1800, 'TPOT (ms)': 12.5, 'ITL (ms)': 12,
         'Output Throughput (tok/s)': 600, 'Total Throughput (tok/s)': 8000,
         'Req Throughput (req/s)': 0.8, 'Avg Latency (s)': 6.8012}
SCENARIO = '1k·并发8'
METRICS = ['P50 TTFT(s)', 'P95 TTFT(s)', 'P5 Rate(t/s)', 'P50 Rate(t/s)']
EXPECTED = {'P50 Rate (t/s)': 102.24, 'P5 Rate (t/s)': 56.78,
            'P50 TTFT (s)': 1.2346, 'P95 TTFT (s)': 2.3454}


def _workbook(file, dataset, *, shared=False):
    headers = ['数据集', '并发数', '总请求数', '成功数', *METRICS]
    values = [dataset, 8, 40, 39, 1.23456, 2.34544, 56.7819, 102.2399]
    strings = []

    def row(n, items):
        cells = []
        for letter, value in zip('ABCDEFGH', items):
            ref = f'{letter}{n}'
            if not isinstance(value, str):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            elif shared:
                cells.append(f'<c r="{ref}" t="s"><v>{len(strings)}</v></c>')
                strings.append(value)
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>')
        return '<row>' + ''.join(cells) + '</row>'

    with ZipFile(file, 'w', ZIP_DEFLATED) as book:
        body = row(1, headers) + row(2, values)
        book.writestr('xl/worksheets/sheet1.xml',
                      f'<worksheet xmlns="urn:x"><sheetData>{body}</sheetData></worksheet>')
        if shared:
            cells = ''.join(f'<si><t>{x}</t></si>' for x in strings)
            book.writestr('xl/sharedStrings.xml', f'<sst xmlns="urn:x">{cells}</sst>')
        # The other worksheets (including failure details) should never be parsed.
        book.writestr('xl/worksheets/sheet2.xml', 'not XML')


@pytest.fixture
def artifacts(tmp_path):
    run = tmp_path / 'artifacts/perf/perf-1k-20261201-1320'
    folder = run / 'glm-5.4/parallel_8_number_40'
    folder.mkdir(parents=True)
    summary = folder / 'benchmark_summary.json'
    summary.write_text(json.dumps({**SAVED, 'Avg Latency (s)': 6.801235, 'Concurrency': 8,
                                   'Total Requests': 40, 'Success Requests': 39}))
    xlsx = run / '性能测试报告-渠道甲.xlsx'
    _workbook(xlsx, f'1k ({run.name})')
    html = run / '性能测试报告.html'
    headers = ['并发', '总请求', '成功', *METRICS]
    head = ''.join(f'<th>{name}</th>' for name in headers)
    cells = ['8', '40', '39', '1.235', '<span class="cell-bad">2.345</span>', '56.782', '102.240']
    row = '<tr>' + ''.join(f'<td>{v}</td>' for v in cells) + '</tr>'
    html.write_text(f'<h3>档位 1k</h3><div>准入标准 0.60</div><table><thead><tr>{head}</tr></thead>'
                    f'<tbody>{row}</tbody></table><h2>失败明细</h2><table></table>')
    return summary, xlsx, html


def test_read_only_matching_run(tmp_path, artifacts):
    before = {p: p.read_bytes() for p in artifacts}
    assert recover(tmp_path, SCENARIO, SAVED) == EXPECTED
    assert {p: p.read_bytes() for p in artifacts} == before


def test_group_reports_select_exact_stage(tmp_path, artifacts):
    _, xlsx, html = artifacts
    group = xlsx.parent.parent / '_group_20261201-1320'
    group.mkdir()
    _workbook(xlsx, f'1k ({xlsx.parent.name})', shared=True)
    xlsx.rename(group / xlsx.name)
    extra = html.read_text().replace('档位 1k', '档位 128k').replace('56.782', '45.001')
    html.write_text(extra + html.read_text())
    html.rename(group / html.name)
    assert recover(tmp_path, '1K · 并发 8', SAVED) == EXPECTED


@pytest.mark.parametrize('field,value', [('Concurrency', 16), ('Total Requests', 42),
                                         ('Success Requests', 40), ('Success Requests', 0),
                                         ('Failed Requests', 0),
                                         ('Avg Latency (s)', 6.9), ('ITL (ms)', None)])
def test_reject_problematic_summary(tmp_path, artifacts, field, value):
    summary = artifacts[0]
    summary.write_text(json.dumps({**json.loads(summary.read_text()), field: value}))
    with pytest.raises(ValueError):
        recover(tmp_path, SCENARIO, SAVED)


@pytest.mark.parametrize('original,replacement', [
    ('56.782', '60.123'), ('56.782', '0'), ('56.782', 'NaN'), ('102.240', 'inf'),
    ('档位 1k', '档位 128k'), ('<td>39', '<td>40'), ('<td>8', '<td>16'),
    ('</tbody>', '<tr><td>8</td></tr></tbody>'), ('P5 Rate(t/s)', 'Avg Rate(t/s)'),
])
def test_reject_inconsistent_or_missing_metric(tmp_path, artifacts, original, replacement):
    html = artifacts[2]
    html.write_text(html.read_text().replace(original, replacement))
    with pytest.raises(ValueError):
        recover(tmp_path, SCENARIO, SAVED)


def test_reject_wrong_run_and_duplicate_sources(tmp_path, artifacts):
    summary, xlsx, _ = artifacts
    _workbook(xlsx, '1k (perf-1k-20261130-1234)')
    with pytest.raises(ValueError, match='Excel'):
        recover(tmp_path, SCENARIO, SAVED)
    extra = xlsx.with_name('duplicate.xlsx')
    extra.write_bytes(xlsx.read_bytes())
    with pytest.raises(ValueError, match='多份Excel'):
        recover(tmp_path, SCENARIO, SAVED)
    other = summary.parent.with_name('parallel_8_number_60') / summary.name
    other.parent.mkdir()
    other.write_bytes(summary.read_bytes())
    with pytest.raises(ValueError, match='多份阶段汇总'):
        recover(tmp_path, SCENARIO, SAVED)


def test_reject_mismatch_in_stored_values(tmp_path, artifacts):
    with pytest.raises(ValueError, match='七项'):
        recover(tmp_path, SCENARIO, {'TTFT (ms)': 1800})
    with pytest.raises(ValueError, match='冲突'):
        recover(tmp_path, SCENARIO, {**SAVED, 'P5 Rate (t/s)': 9})


def test_reject_duplicate_summary_field(tmp_path, artifacts):
    summary = artifacts[0]
    summary.write_text('{"Concurrency": 1,' + summary.read_text()[1:])
    with pytest.raises(ValueError, match='重复字段'):
        recover(tmp_path, SCENARIO, SAVED)


@pytest.mark.parametrize('index', [0, 1, 2])
def test_no_links_outside_artifacts(tmp_path, artifacts, index):
    file = artifacts[index]
    external = tmp_path / file.name
    file.rename(external)
    file.symlink_to(external)
    with pytest.raises(ValueError, match='路径'):
        recover(tmp_path, SCENARIO, SAVED)


def test_corrupt_and_oversized_excel(tmp_path, artifacts):
    xlsx = artifacts[1]
    xlsx.write_bytes(b'not a spreadsheet')
    with pytest.raises(ValueError, match='损坏'):
        recover(tmp_path, SCENARIO, SAVED)
    with ZipFile(xlsx, 'w', ZIP_DEFLATED) as book:
        book.writestr('xl/worksheets/sheet1.xml', b' ' * (4 * 1024 * 1024 + 1))
    with pytest.raises(ValueError, match='过大'):
        recover(tmp_path, SCENARIO, SAVED)
