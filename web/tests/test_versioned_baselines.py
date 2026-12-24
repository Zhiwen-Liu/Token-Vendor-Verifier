"""Exercise snapshot selection and upgrade behavior with real local SQLite and mock results."""
import json
from pathlib import Path
import re

import pytest

from tvv.perf.scripts import sla_eval
from web import baselines, connectivity, engine
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app


@pytest.fixture
def console(tmp_path, monkeypatch):
    monkeypatch.setattr(connectivity, 'check', lambda *a, **kw: {'ready': True})
    monkeypatch.setattr(engine, 'readiness', lambda: {'ready': True})
    monkeypatch.setattr(engine, 'missing_perf_data', lambda spec: [])
    app = create_app(tmp_path, run_jobs=False)
    monkeypatch.setattr(app.state.environment, 'validated', lambda spec: True)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        obj = client.post('/api/objects', json={'name':'vendor', 'url':'https://fixture.example/v1'}).json()
        yield client, app.state.store, obj['id']


def submit(console, mode='eval', model='glm-5.4', replay=None, **fields):
    client, store, obj = console
    body = dict(object_id=obj, model=model, mode=mode, **fields)
    if mode == 'eval':
        body['datasets'] = ['arxivmath']
    else:
        body['options'] = {'bucket':'32k'}
    res = client.post('/api/tasks' + (f'/{replay}/replay' if replay else ''), json=body)
    assert res.status_code == 201, res.text
    tid = res.json()['id']
    root = store.directory / 'tasks' / tid / 'artifacts'
    if mode == 'eval':
        root.mkdir(exist_ok=True)
        (root / 'all_eval_summary.json').write_text(json.dumps(dict(results=[
            dict(dataset='arxivmath', score=.7, success=True, num_samples=4)])))
    else:
        folder = root / 'perf/perf-32k-20261217-1200/model/parallel_1_number_4'
        folder.mkdir(parents=True)
        (folder / 'benchmark_summary.json').write_text(json.dumps(
            {'Total Requests':4, 'Success Requests':4, 'Concurrency':1}))
        (folder / 'benchmark_stream_stats.json').write_text(json.dumps(
            dict(total=4, rate_p50=90, rate_p5=65, ttft_p50=1.6, ttft_p95=3)))
        (root / '性能测试报告.html').write_text('unrelated native thresholds')
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))
    return tid


def test_baseline_management_is_separate_from_task_inputs():
    static = Path(__file__).resolve().parents[1] / 'static'
    html = (static / 'index.html').read_text(encoding='utf-8')
    assert re.findall(r'data-eval-source="([^"]+)"', html) == ['official', 'measured']
    assert all(f'id="{control}"' not in html for control in ('ev-other', 'ev-copy', 'ev-add', 'official-copy', 'web-perf-bl-add'))
    assert all(f'id="{control}"' in html for control in ('ev-update', 'ev-import', 'ev-history', 'pf-history', 'pf-import'))
    assert all(name not in html for name in ('reference-picker', 'reference-controls', 'pf-coverage', 'th-admission-ratio'))
    assert 'perf-coverage.js' not in html


def test_bundled_versions_match_framework_and_are_independent(console):
    client, _, _ = console
    doc = client.get('/api/official-baselines').json()
    latest, previous = doc['versions'][:2]
    assert latest['version'] == doc['latest']
    assert latest['admission'] == json.loads(json.dumps(sla_eval._ADMISSION_TABLES))
    assert 'deepseek-flash' in latest['admission'] and 'deepseek-flash' not in previous['admission']
    assert len(latest['models']) == 8 and len(previous['models']) == 7
    assert latest['rows'][0]['scores']['glm-5.4'] == 48.04
    assert previous['rows'][0]['scores']['glm-5.4'] == 45.54
    assert all(r['scores']['deepseek-flash'] == r['scores']['deepseek-v4.1-flash-1017']
               for r in latest['rows'])
    for mode in ('eval', 'perf'):
        copy = dict(mode=mode, version=previous['version'], model='glm-5.4', name='my copy')
        result = client.post('/api/official-baselines/copy', json=copy)
        assert result.status_code == 201 and result.json()['copied'] == 12
        assert client.post('/api/official-baselines/copy', json=copy).status_code == 422
        tid = submit(console, mode=mode, baseline='custom', baseline_model='my copy')
        info = client.get('/api/tasks/' + tid).json()
        if mode == 'eval':
            assert next(r for r in info['baseline_rows'] if r['dataset_id']=='arxivmath')['scores']['glm-5.4'] == 45.54
        else:
            assert info['perf_results'][0]['admission']['metrics'][0]['baseline'] == 94.7
    assert client.get('/api/official-baselines').json() == doc


@pytest.mark.parametrize('mode', ['eval', 'perf'])
def test_frozen_reports_replay_latest_prior_and_none(console, mode):
    client, store, _ = console
    tid = submit(console, mode, baseline='official:2026-12-01')
    path = '/api/tasks/' + tid
    before = client.get(path+'/baseline').json()
    assert before['provenance']['commit'] == baselines.git_revision()
    assert before['provenance']['rules'] and 'evalscope' in before['provenance']
    report = client.get(path+'/report').text
    assert '2026-12-01' in report and ('45.54' if mode == 'eval' else '94.7') in report
    current = client.get(path+'/report?latest=1').text
    assert '离线重算' in current and ('48.04' if mode == 'eval' else '102.9') in current
    assert client.get(path+'/report').text == report
    assert client.get(path+'/baseline').json() == before
    replay = submit(console, mode, replay=tid)
    assert store.task(tid)['baseline_ref'] == store.task(replay)['baseline_ref']
    new = submit(console, mode, replay=tid, latest_reference=True)
    assert store.task(new)['baseline_ref']['version'] == baselines.LATEST
    other = submit(console, mode, model='other', baseline='task:'+tid)
    assert client.delete(path).status_code == 200
    no_ref = submit(console, mode, baseline='none')
    old = client.get('/api/tasks/'+other).json()
    none = client.get('/api/tasks/'+no_ref).json()
    if mode == 'eval':
        assert old['baseline_rows'][0]['scores']['other'] == 70
        assert none['baseline_rows'] == []
    else:
        assert old['perf_results'][0]['admission']['metrics'][0]['baseline'] == 90
        assert not none['perf_results'][0]['admission']['matched']


def test_corrupt_snapshot_cannot_fall_back_silently(console):
    client, store, _ = console
    tid = submit(console, baseline='latest')
    (store.directory/'tasks'/tid/'baseline.json').write_text('{}')
    url = '/api/tasks/'+tid+'/report'
    assert client.get(url).status_code == 422
    assert '离线重算' in client.get(url+'?latest=1').text


def test_measurement_sources_and_manual_records_stay_separate(console):
    client, store, _ = console
    tid = submit(console)
    assert client.post('/api/baselines',json=dict(model='hand',dataset='arxivmath',score=60)).status_code == 201
    for model, kind, code in [('hand','vendor_test',409), ('mine','official_test',200),
                              ('mine','vendor_test',409), ('vendor','vendor_test',200)]:
        assert client.post('/api/baselines/import',json=dict(model=model,kind=kind,task_id=tid)).status_code == code
    rows = {r['model']:r for r in store.rows("SELECT * FROM baselines WHERE dataset='arxivmath'")}
    assert rows['hand']['score'] == 60
    assert rows['mine']['source'] == 'official_test:'+tid
    assert rows['vendor']['source'] == 'vendor_test:'+tid


def test_restart_keeps_deletions_manual_rows_and_old_snapshots(tmp_path):
    app = create_app(tmp_path, run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        client.delete('/api/baselines',params=dict(model='glm-5.4',dataset='arxivmath'))
        client.post('/api/baselines',json=dict(model='own',dataset='arxivmath',score=17))
        store = app.state.store
        for _ in range(201):
            store.snapshot_baselines('manual')
        snapshots = store.rows('SELECT * FROM baseline_snapshots ORDER BY id')
        assert len(snapshots) == 203
        rows = client.get('/api/baselines').json()
    app = create_app(tmp_path, run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        assert app.state.store.rows('SELECT * FROM baseline_snapshots ORDER BY id') == snapshots
        assert client.get('/api/baselines').json() == rows
        assert 'own' in rows['models']
        assert not app.state.store.rows(
            "SELECT * FROM baselines WHERE model='glm-5.4' AND dataset='arxivmath'")
