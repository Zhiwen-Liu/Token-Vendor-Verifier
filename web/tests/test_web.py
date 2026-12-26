import json
from pathlib import Path
import sys
import tarfile
import time
import zipfile

from web.tests.auth_helpers import AuthenticatedClient as TestClient, create_app
import pytest

from web.app import publish_artifacts, redact
from web import connectivity, engine
from web.environment import Environment
from web.scheduler_resources import ResourceGuard

HEADERS = {'X-TVV-Request': '1'}


@pytest.fixture
def preflight_passes(monkeypatch):
    monkeypatch.setattr(ResourceGuard, 'sample', lambda self: '')
    monkeypatch.setattr(Environment, 'validated', lambda self, spec: True)
    monkeypatch.setattr(connectivity, 'check', lambda *args: {'ready': True, 'message': 'fixture success'})


@pytest.fixture
def client(tmp_path, monkeypatch, preflight_passes):
    monkeypatch.setattr(engine, 'readiness', lambda: {'ready': True, 'python': sys.executable})
    app = create_app(tmp_path, run_jobs=False)
    with TestClient(app, headers=HEADERS) as c:
        yield c, app.state.store


def add_object(c, key='secret-original-123'):
    r = c.post('/api/objects', json={'name': '端点 A', 'url': 'http://localhost:9900/v1', 'api_key': key})
    assert r.status_code == 201, r.text
    assert key not in r.text if key else True
    return r.json()


def test_console_compression_preserves_data_and_access_headers(client):
    c, _ = client
    for path in ('/', '/app.js', '/api/interface/catalog'):
        plain = c.get(path, headers={'Accept-Encoding': 'gzip;q=0, identity'})
        encoded = c.get(path, headers={'Accept-Encoding': 'gzip, deflate'})
        assert encoded.status_code == plain.status_code == 200
        assert 'content-encoding' not in plain.headers
        assert encoded.headers['content-encoding'] == 'gzip'
        assert encoded.headers['cache-control'] == 'no-store'
        assert 'accept-encoding' in encoded.headers['vary'].lower()
        assert encoded.content == plain.content
        assert 0 < encoded.num_bytes_downloaded < len(plain.content)
    partial = c.get('/app.js', headers={'Accept-Encoding': 'gzip', 'Range':'bytes=0-4999'})
    assert partial.status_code == 206 and 'content-encoding' not in partial.headers
    assert len(partial.content) == 5000


def spec(obj):
    return {'object_id': obj['id'], 'model': 'test/model', 'mode': 'eval', 'protocol': 'openai', 'datasets': ['arxivmath'], 'options': {}}


def test_objects_do_not_require_model_and_secrets_never_return(client):
    c, store = client
    obj = add_object(c)
    assert obj['has_api_key'] is True
    assert store.rows('SELECT secret FROM objects')[0]['secret'] != 'secret-original-123'
    assert 'secret-original-123' not in c.get('/api/objects').text
    r = c.patch('/api/objects/' + obj['id'], json={'name': '编辑端点', 'url': 'http://localhost:9900/v1'})
    assert r.status_code == 200 and r.json()['has_api_key']
    r = c.patch('/api/objects/' + obj['id'], json={'name': '编辑端点', 'url': 'http://localhost:9900/v1', 'api_key': ''})
    assert r.status_code == 200 and not r.json()['has_api_key']
    assert c.delete('/api/objects/' + obj['id']).status_code == 200
    assert c.get('/api/objects').json() == []


def test_replay_retains_original_endpoint_secret_and_parameters(client):
    c, store = client
    obj = add_object(c)
    request = spec(obj)
    request['options'] = {'limit': '5', 'repeats': '2'}
    original = c.post('/api/tasks', json=request).json()
    assert original['status'] == 'queued'
    assert 'secrets' not in original
    c.patch('/api/objects/' + obj['id'], json={'name': '修改后的对象', 'url': 'https://other.example.com/v1', 'api_key': 'different-secret'})
    c.delete('/api/objects/' + obj['id'])
    assert c.delete('/api/tasks/' + original['id']).status_code == 409
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (original['id'],))
    replay = c.post('/api/tasks/' + original['id'] + '/replay', json=request)
    assert replay.status_code == 201, replay.text
    replay = replay.json()
    assert replay['id'] != original['id']
    assert replay['object']['url'] == obj['url']
    assert replay['spec']['options'] == request['options']
    assert store.task(replay['id'], private=True)['secrets']['api_key'] == 'secret-original-123'
    assert 'secret-original-123' not in c.get('/api/tasks').text
    assert c.delete('/api/tasks/' + original['id']).status_code == 200
    assert c.get('/api/tasks/' + original['id']).status_code == 404


def test_defaults_registry_and_protocol_validation(client):
    c, store = client
    meta = c.get('/api/meta').json()
    assert len(meta['datasets']) == 18
    assert meta['datasets']['arxivmath']['default_eval_batch_size'] == 15
    assert meta['datasets']['gpqa_diamond']['default_repeats'] == 3
    obj = add_object(c, '')
    request = spec(obj)
    request['options'] = {'limit': '', 'repeats': ''}
    assert c.post('/api/tasks', json=request).json()['spec']['options'] == {}
    store.execute("UPDATE tasks SET status='succeeded'")
    request['all'] = True
    request['judge_api_key'] = 'judge-fixture-key'
    created = c.post('/api/tasks', json=request).json()
    assert len(created['spec']['datasets']) == 15
    store.execute("UPDATE tasks SET status='succeeded'")
    request['protocol'] = 'anthropic'
    assert c.post('/api/tasks', json=request).status_code == 422
    request['protocol'] = 'openai'; request['model'] = '../../escape'
    assert c.post('/api/tasks', json=request).status_code == 422


@pytest.mark.parametrize('active,finished', [('queued', 'succeeded'), ('running', 'failed'), ('running', 'interrupted')])
def test_active_task_queues_start_and_replay_before_model_request(client, monkeypatch, active, finished):
    c, store = client
    obj = add_object(c)
    request = spec(obj)
    original = c.post('/api/tasks', json=request).json()
    store.execute('UPDATE tasks SET status=? WHERE id=?', (active, original['id']))
    monkeypatch.setattr(connectivity, 'check', lambda *args: pytest.fail('queued submission must not call model'))
    for path in ['/api/tasks', '/api/tasks/' + original['id'] + '/replay']:
        response = c.post(path, json=request)
        assert response.status_code == 201 and response.json()['status'] == 'queued'
    assert len(c.get('/api/tasks').json()) == 3
    store.execute('UPDATE tasks SET status=? WHERE id=?', (finished, original['id']))
    monkeypatch.setattr(connectivity, 'check', lambda *args: {'ready': True})
    assert c.post('/api/tasks', json=request).status_code == 201


def test_simultaneous_submissions_create_two_ordered_jobs(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    c, store = client
    request = spec(add_object(c))
    calls = []
    def check(*args):
        calls.append(1)
        time.sleep(.05)
        return {'ready': True}
    monkeypatch.setattr(connectivity, 'check', check)
    barrier = Barrier(2)
    def start():
        barrier.wait(timeout=2)
        return c.post('/api/tasks', json=request).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(start) for _ in range(2)]
        assert sorted(f.result(timeout=5) for f in futures) == [201, 201]
    assert calls == [] and len(store.rows('SELECT id FROM tasks')) == 2
    assert [t['queue_position'] for t in c.get('/api/tasks').json()] == [2, 1]


def test_invalid_and_browser_cross_site_requests_do_not_leak_keys(client):
    c, _ = client
    assert c.post('/api/objects', headers={'X-TVV-Request': ''}, json={'name': 'x', 'url': 'http://localhost'}).status_code == 403
    assert c.get('/api/objects', headers={'Host': 'deployment.example'}).status_code == 200
    bad = c.post('/api/objects', json={'name': 'x', 'url': 'http://localhost', 'api_key': ['sensitive-test-value']})
    assert bad.status_code == 422 and 'sensitive-test-value' not in bad.text
    bad = c.post('/api/objects', json={'name': 'x', 'url': 'https://example.com/v1?api_key=sensitive-test-value'})
    assert bad.status_code == 422 and 'sensitive-test-value' not in bad.text


def test_native_command_mapping_and_workspace_isolation(tmp_path):
    task = {'object': {'url': 'http://localhost:9900/v1'}, 'spec': {'mode': 'perf', 'model': 'test', 'protocol': 'anthropic', 'options': {'bucket': '1k', 'number': '20', 'parallel': '3', 'warmup': '0'}}}
    cmd, env = engine.prepare_run(task, tmp_path / 'work', {'api_key': ''})
    assert cmd[-4:] == ['bench', '1k', '20', '3']
    assert env['API_URL'] == 'http://localhost:9900/v1/messages'
    assert env['WARMUP_NUM'] == '0'
    assert env['TVV_ALLOW_EMPTY_API_KEY'] == '1'
    assert not (tmp_path / 'work/configs/.env').exists()
    assert (tmp_path / 'work/perf/run.sh').is_file()
    task['spec'] = {'mode': 'eval', 'model': 'test', 'protocol': 'openai', 'datasets': ['arxivmath'], 'options': {}}
    cmd, env = engine.prepare_run(task, tmp_path / 'second', {'api_key': 'private-key'})
    assert '--limit' not in cmd and '--repeats' not in cmd
    assert 'private-key' not in ' '.join(cmd)
    assert env['API_URL'] == 'http://localhost:9900/v1'


def test_archive_and_excel_are_sanitized(tmp_path):
    assert 'private&amp;secret' not in redact('key=private&amp;secret', {'api_key': 'private&secret'})
    source = tmp_path / 'work/eval/results/run'
    source.mkdir(parents=True)
    (source / 'eval_summary.json').write_text('{"api_key":"sensitive-key"}')
    with zipfile.ZipFile(source / 'report.xlsx', 'w') as archive:
        archive.writestr('xl/sharedStrings.xml', '<t>sensitive-key</t>')
    publish_artifacts(tmp_path / 'work', tmp_path / 'artifacts', {'api_key': 'sensitive-key'})
    with tarfile.open(tmp_path / 'artifacts/results.tar.gz') as archive:
        summary = archive.extractfile('eval/run/eval_summary.json').read()
        assert b'sensitive-key' not in summary
    with zipfile.ZipFile(tmp_path / 'artifacts/eval/run/report.xlsx') as archive:
        assert b'sensitive-key' not in archive.read('xl/sharedStrings.xml')


def test_background_process_to_results_and_history(tmp_path, monkeypatch, preflight_passes):
    monkeypatch.setattr(engine, 'readiness', lambda: {'ready': True})
    def fake_native(task, workspace, secrets):
        workspace.mkdir(parents=True)
        script = """
import json, pathlib
p=pathlib.Path('eval/results/run/arxivmath');p.mkdir(parents=True)
(p.parent/'all_eval_summary.json').write_text(json.dumps({'results':[{'dataset':'arxivmath','success':True,'score':0.5,'num_samples':2,'skipped_count':0}]}))
(p/'report.html').write_text('<h1>report</h1><script>alert(1)</script>')
(p/'configs.yaml').write_text('api_key: sensitive-fixture-key')
print('fixture completed sensitive-fixture-key',flush=True)
"""
        return [sys.executable, '-c', script], {}
    monkeypatch.setattr(engine, 'prepare_run', fake_native)
    app = create_app(tmp_path, run_jobs=True)
    with TestClient(app, headers=HEADERS) as c:
        obj = add_object(c, 'sensitive-fixture-key')
        task = c.post('/api/tasks', json=spec(obj)).json()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            detail = c.get('/api/tasks/' + task['id']).json()
            if detail['status'] not in ('queued', 'running'):
                break
            time.sleep(.05)
        assert detail['status'] == 'succeeded', detail
        assert detail['eval_results'][0]['score'] == .5
        assert 'sensitive-fixture-key' not in c.get('/api/tasks/' + task['id'] + '/logs').text
        assert not (tmp_path / 'tasks' / task['id'] / 'work').exists()
        html = next(a['path'] for a in detail['artifacts'] if a['path'].endswith('.html'))
        response = c.get('/api/tasks/' + task['id'] + '/artifacts/' + html)
        assert response.status_code == 200 and 'sandbox' in response.headers['content-security-policy']
        assert c.get('/api/tasks/' + task['id'] + '/artifacts/%2e%2e/%2e%2e/state.sqlite').status_code == 404
        assert c.delete('/api/tasks/' + task['id']).status_code == 200
        assert not (tmp_path / 'tasks' / task['id']).exists()


def test_upstream_perf_admission_options_and_baselines_api(client, tmp_path):
    c, _ = client
    perf_spec = engine.normalize_spec({
        'object_id': 'obj1', 'model': 'ep-glm-5.4-prod', 'mode': 'perf', 'protocol': 'openai',
        'options': {'bucket': '1k', 'admission-model': 'glm-5.4', 'admission-ratio': '65%', 'warmup-max-tokens': '1'},
    })
    cmd, env = engine.prepare_run({'object': {'url': 'http://localhost:9900/v1'}, 'spec': perf_spec}, tmp_path / 'work', {'api_key': ''})
    assert env['ADMISSION_MODEL'] == 'glm-5.4'
    assert env['ADMISSION_RATIO'] == '65%'
    assert env['WARMUP_MAX_TOKENS'] == '1'
    assert (tmp_path / 'work/perf/scripts/warmup_short.py').is_file()
    with pytest.raises(ValueError, match='分桶准入比例'):
        engine.normalize_spec({'object_id': 'obj1', 'model': 'm', 'mode': 'perf', 'protocol': 'openai', 'options': {'bucket': '1k', 'admission-ratio': '150%'}})

    resp = c.get('/api/perf-baselines')
    assert resp.status_code == 200
    adm = resp.json()['admission_table']
    assert adm['default_ratio'] == 0.6
    model_names = [m['model'] for m in adm['models']]
    assert 'glm-5.4' in model_names and 'deepseek-v4.1-flash' in model_names and len(model_names) == 11
    assert {'deepseek-flash','hy4-flash','hy4','minimax-m4'} <= set(model_names)

    eval_bl = c.get('/api/baselines').json()
    assert 'glm-5.4' in eval_bl['models']


def test_perf_task_enriches_stream_percentiles_admission_and_imports_baseline(tmp_path, monkeypatch, preflight_passes):
    monkeypatch.setattr(engine, 'readiness', lambda: {'ready': True})
    monkeypatch.setattr(engine, 'missing_perf_data', lambda spec: [])

    def fake_perf_run(task, workspace, secrets):
        workspace.mkdir(parents=True, exist_ok=True)
        script = """
import json, os, pathlib, sqlite3
base = pathlib.Path('perf/results/perf-32k-20261206-1200/glm-5.4/parallel_8_number_60')
base.mkdir(parents=True)
summary = {
    'Concurrency': 8,
    'Total Requests': 4,
    'Success Requests': 4,
    'Failed Requests': 0,
    'TTFT (ms)': 1800.0,
    'TPOT (ms)': 12.5,
    'ITL (ms)': 12.0,
    'Output Throughput (tok/s)': 600.0,
    'Total Throughput (tok/s)': 8000.0,
    'Req Throughput (req/s)': 0.8,
    'Avg Latency (s)': 6.8,
    'KV Cache Hit Rate (%)': 88.5,
}
(base / 'benchmark_summary.json').write_text(json.dumps(summary))
conn = sqlite3.connect(base / 'benchmark_data.db')
conn.execute(
    'CREATE TABLE result (success INTEGER, latency REAL, first_chunk_latency REAL, '
    'time_per_output_token REAL, prompt_tokens INTEGER, completion_tokens INTEGER, '
    'start_time REAL, completed_time REAL, inter_token_latencies TEXT)'
)
# glm-5.4 le_128k baseline: tps_p50=102.9, tps_p5=66.1, ttft_p50=1.73s, ttft_p95=4.99s
# With 500 completion tokens in (latency - ttft) = 5.0s => 100.0 t/s (> 102.9*0.65)
# TTFT = 1.5s..2.0s => well under 1.73/0.65 and 4.99/0.65
rows = [
    (1, 6.5, 1.5, 0.01, 32000, 500, 0.0, 6.5, '[]'),
    (1, 6.6, 1.6, 0.01, 32000, 500, 0.1, 6.7, '[]'),
    (1, 6.8, 1.8, 0.01, 32000, 500, 0.2, 7.0, '[]'),
    (1, 7.0, 2.0, 0.01, 32000, 500, 0.3, 7.3, '[]'),
]
conn.executemany('INSERT INTO result VALUES (?,?,?,?,?,?,?,?,?)', rows)
conn.commit()
conn.close()
group = pathlib.Path('perf/results/_group_20261206-1200')
group.mkdir(parents=True)
os.symlink((pathlib.Path('perf/results/perf-32k-20261206-1200')).resolve(), group / 'perf-32k-20261206-1200')
"""
        return [sys.executable, '-c', script], {}

    monkeypatch.setattr(engine, 'prepare_run', fake_perf_run)
    app = create_app(tmp_path, run_jobs=True)
    with TestClient(app, headers=HEADERS) as c:
        obj = add_object(c)
        task_resp = c.post('/api/tasks', json={
            'object_id': obj['id'],
            'model': 'ep-glm-5.4-prod',
            'baseline': 'latest',
            'mode': 'perf',
            'protocol': 'openai',
            'options': {
                'perf-command': 'bench',
                'bucket': '32k',
                'admission-model': 'glm-5.4',
                'admission-ratio': '65%',
            },
        })
        assert task_resp.status_code == 201, task_resp.text
        task_id = task_resp.json()['id']
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            detail = c.get('/api/tasks/' + task_id).json()
            if detail['status'] not in ('queued', 'running'):
                break
            time.sleep(.05)
        assert detail['status'] == 'succeeded', detail
        # Symlink inside _group_* must be deduplicated
        assert len(detail['perf_results']) == 1
        r = detail['perf_results'][0]
        assert r['bucket'] == '32k'
        assert r['stream_percentiles']['P50 Rate (t/s)'] == 100.0
        assert r['stream_percentiles']['P5 Rate (t/s)'] == 100.0
        assert r['stream_percentiles']['P50 TTFT (s)'] == 1.7
        assert r['stream_percentiles']['P95 TTFT (s)'] == 1.97
        adm = r['admission']
        assert adm['matched'] is True
        assert adm['has_db'] is True
        assert adm['model_key'] == 'glm-5.4'
        assert adm['band'] == 'le_128k'
        assert adm['band_label'] == '≤128K'
        assert adm['ratio_min'] == 0.65
        assert adm['success_pass'] is True
        assert adm['pass'] is True
        assert len(adm['metrics']) == 4 and all(m['pass'] for m in adm['metrics'])

        imp = c.post('/api/baselines/import', json={'task_id': task_id})
        assert imp.status_code == 200, imp.text
        body = imp.json()
        # 7 benchmark_summary.json metrics + 4 stream_percentiles metrics = 11
        assert body['perf_imported'] == 11
        perf_bl = c.get('/api/perf-baselines').json()
        imported_metrics = {row['metric']: row['value'] for row in perf_bl['rows'] if row['scenario'] == '32k·并发8'}
        assert imported_metrics['P50 Rate (t/s)'] == 100.0
        assert imported_metrics['P5 Rate (t/s)'] == 100.0
        assert imported_metrics['P50 TTFT (s)'] == 1.7
        assert imported_metrics['P95 TTFT (s)'] == 1.97
        assert imported_metrics['TTFT (ms)'] == 1800.0

        # Verify failing admission evaluation (200k band -> 128K–200K, low rate + slow TTFT + failed request)
        from web.app import _enrich_perf_result
        bad_dir = tmp_path / 'bad_artifacts' / 'perf' / 'perf-200k-20261206-1300' / 'glm-5.4' / 'parallel_16_number_80'
        bad_dir.mkdir(parents=True)
        bad_summary_path = bad_dir / 'benchmark_summary.json'
        bad_summary = {'Concurrency': 16, 'Total Requests': 10, 'Success Requests': 9, 'Failed Requests': 1}
        bad_summary_path.write_text(json.dumps(bad_summary))
        (bad_dir / 'benchmark_stream_stats.json').write_text(json.dumps({
            'total': 10, 'success': 9, 'failed': 1, 'success_rate': 0.9,
            'rate_p50': 40.0, 'rate_p5': 25.0, 'ttft_p50': 8.0, 'ttft_p95': 20.0,
        }))
        bad_enriched = _enrich_perf_result(bad_summary_path, tmp_path / 'bad_artifacts', bad_summary, {
            'spec': {'model': 'glm-5.4', 'options': {'perf-command': 'bench-all'}},
        })
        assert bad_enriched['bucket'] == '200k'
        assert bad_enriched['admission']['matched'] is True
        assert bad_enriched['admission']['band'] == '128_200k'
        assert bad_enriched['admission']['band_label'] == '128K–200K'
        assert bad_enriched['admission']['success_pass'] is False
        assert bad_enriched['admission']['pass'] is False
        assert all(not m['pass'] for m in bad_enriched['admission']['metrics'])
