"""The supplementary workbook can flag differences, never supply a baseline."""
from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from web.upstream_excel import audit


ROOT = Path(__file__).resolve().parents[2]
EVAL = (ROOT / 'tvv/eval/效果验收标准.xlsx').read_bytes()
PERF = (ROOT / 'tvv/perf/性能验收标准.xlsx').read_bytes()
DOC = json.loads((ROOT / 'web/official/2026-12-16.json').read_text())
SHEET = 'xl/worksheets/sheet1.xml'


def _edit(replace, extra=None):
    raw = BytesIO()
    with ZipFile(BytesIO(EVAL)) as orig, ZipFile(raw, 'w', ZIP_DEFLATED) as out:
        for name in orig.namelist():
            data = orig.read(name)
            if name == SHEET:
                changed = replace(data)
                assert changed != data
                data = changed
            out.writestr(name, data)
        for name, data in (extra or {}).items():
            out.writestr(name, data)
    return raw.getvalue()


def test_bundled_effect_scores_match_by_dataset_subtest_and_model():
    doc = {'rows': list(reversed(deepcopy(DOC['rows'])))}
    before = deepcopy(doc)
    result = audit('eval', EVAL, doc)
    assert doc == before
    assert (result['compared'], result['mismatched']) == (21, 11)
    diffs = result['differences']
    assert {'model': 'glm-5.3', 'item': 'HLE', 'primary': '37.69', 'excel': '40.18'} in diffs
    assert {'model': 'glm-5.3', 'item': 'τ²-Bench · OVERALL', 'primary': '86.88', 'excel': '87.2'} in diffs
    # AIME2026 and ArXiv-Math share a row position but are unrelated.
    assert {'model': '—', 'item': 'ArXiv-Math', 'primary': '有', 'excel': '无'} in diffs
    assert {'model': '—', 'item': 'AIME2026', 'primary': '无', 'excel': '有'} in diffs
    assert {'model': 'glm-5.4', 'item': '模型覆盖', 'primary': '有', 'excel': '无'} in diffs
    assert not any(d['model'] == 'kimi-k3' for d in diffs)  # Ignore Excel float representation noise.


def test_shared_strings_zero_and_missing_cells():
    def change(data):
        return data.replace(b't="inlineStr"><is><t>glm-5.3</t></is>', b't="s"><v>0</v>').replace(
            b'<v>40.18</v>', b'<v>0</v>').replace(b'<v>88.08</v>', b'')
    raw = _edit(change, {'xl/sharedStrings.xml': b'<sst><si><t>glm-5.3</t></si></sst>'})
    diffs = audit('eval', raw, DOC)['differences']
    assert {'model': 'glm-5.3', 'item': 'HLE', 'primary': '37.69', 'excel': '0'} in diffs
    assert {'model': 'glm-5.3', 'item': 'MMLU_Pro', 'primary': '87.78', 'excel': '未提供'} in diffs


def test_bundled_perf_thresholds_cannot_be_compared_to_per_model_percentiles():
    result = audit('perf', PERF, {'admission': DOC['admission']})
    assert result['compared'] == 0 and result['differences'] == []
    assert 'TTFT P90' in result['summary'] and '不可直接比较' in result['summary']


@pytest.mark.parametrize('raw', [b'not a zip', EVAL[:1024], PERF, b'a' * (1024 * 1024 + 1)])
def test_invalid_or_wrong_workbook(raw):
    with pytest.raises(ValueError, match='Excel'):
        audit('eval', raw, DOC)


@pytest.mark.parametrize('old,new', [
    (b'40.18', b'101'), (b'40.18', b'nan'), (b'glm-5.3', b'kimi-k3'),
    (b'<v>40.18</v>', b'<f>1+1</f><v>40.18</v>'),
    (b'G4"', b'C4"'), (b'<worksheet ', b'<!DOCTYPE worksheet><worksheet '),
])
def test_reject_invalid_scores_duplicate_cells_formula_and_dtd(old, new):
    with pytest.raises(ValueError, match='Excel'):
        audit('eval', _edit(lambda data: data.replace(old, new)), DOC)


def test_reject_oversized_decompressed_part():
    raw = _edit(lambda data: data + b' ' * (1024 * 1024))
    assert len(raw) < 16000
    with pytest.raises(ValueError, match='Excel'):
        audit('eval', raw, DOC)


def test_no_coverage_cannot_report_matching_scores():
    doc = {'rows': [{'dataset': 'HLE', 'scores': {'unseen-model': 20.5}}]}
    result = audit('eval', EVAL, doc)
    assert result['compared'] == 0 and '没有可核对' in result['summary']
    assert any(d['model'] == 'unseen-model' and d['excel'] == '无' for d in result['differences'])
