"""Reports stay bound to the chosen batches. No real provider or sensitive test data."""
import csv
import json
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from web.assessment_workbook import write_workbook
from web.tests.test_assessment_logic import _run, _score, _target
from web.tests.test_compare_consistency import inputs, pair
from web.tests.test_compare_eval import _publish
from web.tests.test_review_regressions import record
from web.tests.test_versioned_baselines import console


def _workbook(content):
    with ZipFile(BytesIO(content)) as book:
        assert not book.testzip()
        names = [node.get('name') for node in ET.fromstring(book.read('xl/workbook.xml')).findall('.//{*}sheet')]
        sheets = {}
        for i, name in enumerate(names, 1):
            doc = ET.fromstring(book.read(f'xl/worksheets/sheet{i}.xml'))
            assert doc.find('.//{*}f') is None and doc.find('.//{*}hyperlink') is None
            sheets[name] = [[''.join(cell.itertext()) for cell in row.findall('{*}c')]
                            for row in doc.findall('.//{*}row')]
        return sheets


def _model(client, target, **picks):
    path = '/api/assessments/' + target['id']
    result = client.get(path, params=picks)
    assert result.status_code == 200, result.text
    data = result.json()
    return path + '/export', dict(picks, revision=data['revision']), data


def _download(client, path, params, fmt):
    result = client.get(path, params=dict(params, format=fmt))
    assert result.status_code == 200, result.text[:300]
    assert result.headers['content-disposition'].startswith('attachment;')
    assert result.headers['cache-control'] == 'no-store'
    assert int(result.headers['content-length']) == len(result.content)
    if fmt == 'html':
        assert 'sandbox' in result.headers['content-security-policy']
        return result.text
    return _workbook(result.content)


def test_tolerances_saved_validation_and_revision_change(console):
    client, store, _ = console
    _publish(store, _run(console, official=True), _score(.80))
    tid = _run(console)
    _publish(store, tid, _score(.83))
    target = _target(store, is_official=False)
    path, params, result = _model(client, target, eval=tid)
    assert result['sections']['eval']['data']['scores'][0]['status'] == '异常偏高'
    url = '/api/eval-tolerances'
    assert client.get(url).json()['options'] == [2, 2.5, 3, 3.5, 4]
    for dataset, value in [('arxivmath', 4.5), ('arxivmath', 3.1), ('msr_vtt', 3),
                           ('unknown', 3), ('arxivmath', '2')]:
        assert client.put(url, json={'values':{dataset:value}}).status_code == 422
    response = client.put(url, json={'values':{'arxivmath':3}})
    assert response.status_code == 200, response.text
    assert next(d for d in client.get(url).json()['datasets'] if d['id'] == 'arxivmath')['value'] == 3
    assert client.get(path, params=params).status_code == 409
    _, params, result = _model(client, target, eval=tid)
    assert result['sections']['eval']['data']['scores'][0]['status'] == '持平原厂'
    assert '持平原厂' in _download(client, path, params, 'html')


def test_selected_model_exports_and_frozen_task(console):
    client, store, _ = console
    _publish(store, _run(console, official=True), _score(.79))
    earlier = _run(console)
    _publish(store, earlier, _score(.76, passed_count=76))
    later = _run(console)
    _publish(store, later, _score(.93))
    perf = _run(console, 'perf')
    _run(console, 'perf', official=True)
    root = store.directory / 'tasks' / earlier / 'artifacts'
    with (root/'per_sample_details.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['sample_id','score','request','response','dataset'])
        writer.writerow(['=1+2',1,'Authorization: Bearer dont-include-me','<script>alert(7)</script>','arxivmath'])
    target = _target(store, is_official=False)
    path, params, _ = _model(client, target, eval=earlier, perf=perf)
    report = _download(client, path, params, 'html')
    assert earlier[:8] in report and later[:8] not in report
    assert '低于原厂' in report and '76.00%' in report
    assert 'P50' in report and 'P95' in report and '单流 TPS' in report and 'TTFT' in report
    assert '&lt;script&gt;alert(7)' in report and 'dont-include-me' not in report
    assert 'beforeprint' in report and 'afterprint' in report and '测试信息' not in report
    sheets = _download(client, path, params, 'xlsx')
    assert set(sheets) == {'效果评估','效果测试明细','性能评估','性能测试明细'}
    assert '=1+2' in sheets['效果测试明细'][1] and 'dont-include-me' not in str(sheets)
    assert earlier in str(sheets) and later not in str(sheets)
    assert 'P95' in str(sheets['性能评估']) and 'P99' in str(sheets['性能评估'])
    for tid in [earlier, perf]:
        task = '/api/tasks/' + tid + '/export'
        one = _download(client, task, {}, 'html')
        assert '当次参考基线' in one and '低于原厂' not in one
        assert '测试信息' in _download(client, task, {}, 'xlsx')
        inline = client.get(task, params={'inline': 'true'})
        assert inline.headers['content-disposition'].startswith('inline;')
        assert inline.text == one
    assert client.get(path, params=dict(params, format='xlsx', inline=True)).status_code == 422
    (root/'per_sample_details.csv').write_text('sample_id,score\nreplace,1\n')
    assert client.get(path, params=params).status_code == 409


def test_record_only_task_export_and_running_guard(console):
    client, store, _ = console
    task, _ = record((client,store), 'live-only')
    assert not client.get('/api/assessments').json()['targets']
    path = '/api/tasks/' + task['id'] + '/export'
    assert 'wire-case' in _download(client, path, {}, 'html')
    assert '接口响应明细' in _download(client, path, {}, 'xlsx')
    store.execute("UPDATE tasks SET status='running' WHERE id=?", (task['id'],))
    assert client.get(path).status_code == 409


def _add_means(store, tid):
    folder = store.directory / 'tasks' / tid / 'artifacts'
    summary = next(folder.rglob('benchmark_summary.json'))
    stats = summary.with_name('benchmark_stream_stats.json')
    summary.write_text(json.dumps({**json.loads(summary.read_text()), 'TTFT (ms)':1123.45,
                                   'TPOT (ms)':21, 'ITL (ms)':6.78, 'Avg Latency (s)':1.92,
                                   'Output Throughput (tok/s)':145}))
    stats.write_text(json.dumps({**json.loads(stats.read_text()), 'rate_mean':52.1}))


def test_means_visible_across_task_and_model_exports(console):
    client, store, _ = console
    tid = _run(console, 'perf')
    _add_means(store, tid)
    _add_means(store, _run(console, 'perf', official=True))
    task = f'/api/tasks/{tid}'
    means = client.get(task).json()['perf_results'][0]['averages']
    assert means == {'TTFT (ms)':1123.45,'TPOT (ms)':21, 'ITL (ms)':6.78,
                     'Avg Latency (s)':1.92, '单流 TPS (tok/s)':52.1}
    native = client.get(task + '/report').text
    assert '平均单流 TPS' in native and '52.10' in native and 'P95 TTFT' in native
    url, params, _ = _model(client,_target(store,is_official=False))
    for path, query in [(task + '/export', {}), (url, params)]:
        html = _download(client, path, query, 'html')
        assert html.index('平均值') < html.index('P50')
        assert '1123.45' in html and '52.1' in html and '1600' in html
        sheets = _download(client, path, query, 'xlsx')
        for sheet in ['性能测试明细'] + (['性能评估'] if path == url else []):
            columns, *rows = sheets[sheet]
            metrics = [dict(zip(columns,r)) for r in rows]
            averages = [m for m in metrics if m['统计口径'] == '平均值']
            assert len(averages) == 5
            assert {m['指标']: float(m['实测']) for m in averages} == {
                'TTFT':1123.45, 'TPOT':21, 'ITL':6.78, '端到端延迟':1.92, '单流 TPS':52.1}
            assert [m['统计口径'] for m in metrics if m['指标'] == '输出吞吐'] == ['阶段值']
            if sheet == '性能评估':
                assert all(m['判定'] == '正常范围' for m in averages)


def test_task_exports_only_verified_baselines_and_unlinked_detail_files(console):
    client, store, _ = console
    tid = _run(console, mode='perf')
    path = '/api/tasks/' + tid + '/export'
    root = store.directory / 'tasks' / tid
    original = _download(client, path, {}, 'xlsx')
    assert '当次基线' in original and '准入比例' in original['当次基线'][0]
    (root/'baseline.json').write_text('{}')
    doc = _download(client, path, {}, 'html')
    assert '当次基线快照损坏或缺失' in doc and '单项判定' not in doc
    tid = _run(console)
    path = '/api/tasks/' + tid + '/export'
    outside = store.directory / 'private.csv'
    outside.write_text('dataset,sample_id,score\nx,forbidden-text,1\n')
    (store.directory / 'tasks' / tid / 'artifacts' / 'per_sample_details.csv').symlink_to(outside)
    sheets = _download(client, path, {}, 'xlsx')
    assert '未留存逐题明细' in str(sheets) and 'forbidden-text' not in str(sheets)


def test_consistency_task_and_model_contain_evidence(console):
    client, store, _ = console
    original = pair(store, *inputs((client,store)))
    path, params, _ = _model(client, _target(store,provider='beta'))
    for url, query in [(path,params), ('/api/tasks/' + original['id'] + '/export',{})]:
        doc = _download(client, url, query, 'html')
        assert 'wire-case' in doc and '请求体' in doc and '响应头' in doc and 'beta' in doc
        assert doc.count('aria-label="用例目录"') == 1
        assert doc.count("addEventListener('beforeprint'") == doc.count("addEventListener('afterprint'") == 1
        assert '附录 · 完整请求与响应证据' in doc
        sheets = _download(client, url, query, 'xlsx')
        assert {'接口一致性','接口请求明细','接口响应明细'} <= sheets.keys()
        assert '请求体' in sheets['接口请求明细'][0]
        assert '响应体' in sheets['接口响应明细'][0]
        assert len(sheets['接口请求明细']) >= 3


def test_workbook_splits_long_unicode_without_formula_or_truncation():
    value = '=HYPERLINK("https://fixture.example/")' + '测😀' * 32000
    stream = BytesIO()
    write_workbook(stream, [('明细', ['内容'], [{'内容': value}])])
    rows = _workbook(stream.getvalue())['明细'][1:]
    assert len(rows) > 3 and ''.join(r[3] for r in rows) == value
    assert all(int(row[1]) == i and int(row[2]) == len(rows) for i,row in enumerate(rows,1))
