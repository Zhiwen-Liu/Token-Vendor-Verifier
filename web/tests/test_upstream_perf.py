"""Offline extraction and rule compatibility checks for Tencent's SLA table."""
from pathlib import Path

import pytest

from tvv.perf.scripts import sla_eval
from web import baselines
from web.upstream_perf import parse_table


SOURCE = Path(sla_eval.__file__).read_text(encoding='utf-8')
TABLE = baselines.RELEASES['2026-12-16']['admission']
ROW = '(73.1, 37.9, 3.91, 10.81)'


def test_read_bundled_data_and_historical_type_hints():
    assert parse_table(SOURCE) == TABLE
    old = SOURCE.replace('str | None', 'Optional[str]').replace('list[str]', 'List[str]')
    old = old.replace('_ADMISSION_TABLES: dict[', '_ADMISSION_TABLES: Dict[')
    old = old.replace('v = float(raw)\n        pct = v > 1', 'v, pct = float(raw), False')
    assert parse_table(old) == TABLE


def test_support_new_model_and_new_measurements_without_executing_source(tmp_path):
    output = tmp_path / 'never-created'
    renamed = SOURCE.replace('"kimi-k3"', '"future-model"')
    source = renamed.replace(ROW, '(80, 40, 2, 8)') + f'\nopen({str(output)!r}, "w")\n'
    table = parse_table(source)
    assert not output.exists()
    assert table['future-model']['le_128k'] == [80, 40, 2, 8]
    assert 'kimi-k3' not in table and 'kimi-k3' in sla_eval._ADMISSION_TABLES
    with pytest.raises(ValueError):
        parse_table(SOURCE.replace(ROW, f'open({str(output)!r}, "w")'))
    assert not output.exists()


@pytest.mark.parametrize('bad_row', [
    '()', '(1, 1, 1)', '(1, 1, 1, 1, 1)', '(1, 1, 1, True)',
    '(1, 1, 1, "10")', '(1, 1, 1, 1e500)', '(1, 0, 1, 1)',
    '(1, -1, 1, 1)', '(1, 2, 1, 1)', '(1, 1, 5, 4)', '(1, 1, 1, 2 + 3)',
])
def test_reject_ineligible_metrics(bad_row):
    with pytest.raises(ValueError):
        parse_table(SOURCE.replace(ROW, bad_row))


@pytest.mark.parametrize(('before', 'after'), [
    ('"kimi-k3"', '"<script>"'),
    ('"kimi-k3"', '"KIMI_K3.1PRO"'),
    ('"kimi-k3"', '"kimi-k3.1-pro"'),
    ('"128_200k":', '"le_128k":'),
    ('"128_200k":', '"unrecognized":'),
    (f'"le_128k": {ROW},', ''),
    ('_ADMISSION_KEYS = (', '_ADMISSION_KEYS = ("not-in-table",'),
    ('_ADMISSION_TABLES:', '_ADMISSION_TABLES = {}\n_ADMISSION_TABLES:'),
    ('DEFAULT_ADMISSION_RATIO = 0.60', 'DEFAULT_ADMISSION_RATIO = 0.70'),
    ('ratio = v / 100.0', 'ratio = v / 1.0'),
    ('if n <= 128 * 1024:', 'if n <= 127 * 1024:'),
    ('("le_128k", "≤128K")', '("le_128k", "≤64K")'),
    ('tps_p50, tps_p5, ttft_p50, ttft_p95 =', 'tps_p5, tps_p50, ttft_p50, ttft_p95 ='),
    ('ratio = baseline / measured', 'ratio = measured / baseline'),
    ('and rate_f + 1e-9 < 1.0', 'and rate_f + 1e-9 < 0.9'),
])
def test_reject_ambiguous_models_bands_and_rule_changes(before, after):
    assert before in SOURCE
    with pytest.raises(ValueError):
        parse_table(SOURCE.replace(before, after, 1))


@pytest.mark.parametrize('suffix', [
    '\n_ADMISSION_TABLES["kimi-k3"]["le_128k"] = (1, 1, 1, 1)',
    '\n_ADMISSION_TABLES.update({})', '\nif True: _ADMISSION_KEYS = ()',
    '\n#' + 'x' * 256 * 1024, '\nx = [1,' + '1,' * 24000 + ']',
    '\n@oops!', '\n\x00',
], ids=['mutate', 'update', 'conditional', 'oversize', 'complex', 'syntax', 'null'])
def test_reject_dynamic_mutations_or_abnormal_source(suffix):
    with pytest.raises(ValueError):
        parse_table(SOURCE + suffix)
