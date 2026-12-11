"""Regression tests covering the full-project audit fixes (P0/P1/P2)."""
import asyncio
import json
import threading
import time

import httpx
import pytest

from tvv.consistency.catalog import normalize as normalize_iface
from tvv.consistency.checks import classify_difference, evaluate
from tvv.consistency.report import render
from tvv.consistency.runner import execute_pair
from tvv.consistency.wire import capture, stream_result
from tvv.eval.scripts.run_eval import _detect_rate_limit, make_run_dir
from tvv.perf.scripts.patch_cache_metrics import extract_usage
from web import cleanup, engine, runtime_probe, system_stats
from web.tests.auth_helpers import AuthenticatedClient as TestClient, create_app
from web.tests.test_interface import response as mock_response
from web.tests.test_interface_pair import A, B
from web.tests.test_preflight import HEADERS


def test_negative_test_positive_superset_downgrades_cascading_diffs_to_c(tmp_path):
    """If A wrongly accepts 200 on a negative test and B properly rejects 400, severity must be C (not A)."""
    spec = normalize_iface(dict(
        mode='consistency', object_id='a', model='kimi-k3.1-pro',
        target_b=dict(object_id='b', model='kimi-k3.1-pro-vendor'),
        case_ids=['openai__error_invalid_param'],
        options={'profile': 'kimi'},
    ))
    a_bad = httpx.MockTransport(lambda r: httpx.Response(200, json=mock_response('openai', 'OK')))
    b_good = httpx.MockTransport(lambda r: httpx.Response(400, json={'error': {'type': 'invalid_request_error', 'message': 'bad max_tokens'}}))
    rep = asyncio.run(execute_pair(spec, A, B, ('', ''), tmp_path, (a_bad, b_good)))
    comp = rep['cases'][0]['comparison']
    assert comp['status'] == 'different'
    assert comp['severity'] == 'C'
    assert rep['severity_counts'] == {'A': 0, 'B': 0, 'C': 1}
    assert all(d['severity'] == 'C' for d in comp['differences'])


def test_report_verdict_is_pending_when_cases_are_not_run_and_prefers_case_purpose(tmp_path):
    """Report must not show '准入' when undecided/not_run cases exist, and must render per-case purpose."""
    summary = {
        'schema': 'tvv-interface/v2',
        'rules_version': '7',
        'operation': 'direct',
        'created': '2026-12-08T00:00:00+00:00',
        'spec': {'case_ids': ['openai__thinking_enabled', 'openai__basic_chat'], 'model': 'kimi-k3.1-pro', 'options': {'profile': 'kimi'}},
        'targets': {'a': {**A, 'model': 'kimi-k3.1-pro', 'provider_name': '官方'}, 'b': {**B, 'model': 'kimi-k3.1-pro', 'provider_name': '候选'}},
        'cases': [{
            'id': 'openai__thinking_enabled',
            'name': '[Chat Completions] 开启深度思考',
            'purpose': '显式传 reasoning_effort="high"（K3.1 Pro 专属说明）',
            'group': 'advanced',
            'protocol': 'openai',
            'platform_a': {'verdict': 'pass', 'checks': []},
            'platform_b': {'verdict': 'pass', 'checks': []},
            'comparison': {'status': 'different', 'severity': 'C', 'differences': [{'id': 'step1.object', 'name': 'object', 'severity': 'C'}]},
        }],
    }
    (tmp_path / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False))
    html = render(tmp_path, {'id': 'partial-run', 'object': A, 'target_b': B})
    assert '准入结论：待定' in html and '准入结论：准入' not in html
    assert 'reasoning_effort=&quot;high&quot;（K3.1 Pro 专属说明）' in html


def test_wire_null_deltas_empty_usage_and_non_json_http_errors():
    """Anthropic/Responses null fields do not crash; empty usage {} never clobbers valid usage; 502 HTML -> unknown."""
    anth_sse = (
        'event: message_start\n'
        'data: {"type":"message_start","message":{"id":"m1","type":"message","role":"assistant","model":"m","content":[],"usage":{"input_tokens":10,"output_tokens":1}}}\n\n'
        'event: content_block_delta\n'
        'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"OK","thinking":null}}\n\n'
        'event: message_delta\n'
        'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":5}}\n\n'
        'event: message_stop\n'
        'data: {"type":"message_stop"}\n\n'
    )
    obs_anth = stream_result('anthropic', anth_sse)
    assert obs_anth['text'] == 'OK' and obs_anth['terminal'] is True

    oai_sse = (
        'data: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"m","choices":[{"index":0,"delta":{"content":"OK"},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12}}\n\n'
        'data: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"m","choices":[],"usage":{}}\n\n'
        'data: [DONE]\n\n'
    )
    obs_oai = stream_result('openai', oai_sse)
    assert obs_oai['usage'] == {'prompt_tokens': 10, 'completion_tokens': 2, 'total_tokens': 12}

    # Non-JSON 502 HTML should evaluate to verdict='unknown' (service outage), not 'fail'.
    ev_502 = asyncio.run(capture(
        'https://example.com/v1', '', 'openai', {'model': 'm', 'messages': []}, 10,
        transport=httpx.MockTransport(lambda r: httpx.Response(502, text='<html>502 Bad Gateway</html>')),
    ))
    res_502 = evaluate('openai', {'kind': 'basic_chat', 'steps': 1}, [ev_502])
    assert res_502['verdict'] == 'unknown'

    # Non-JSON 501 text should stay complete=True and comparable as a rejection.
    ev_501 = asyncio.run(capture(
        'https://example.com/v1', '', 'responses', {'model': 'm', 'input': []}, 10,
        transport=httpx.MockTransport(lambda r: httpx.Response(501, text='Not Implemented')),
    ))
    assert ev_501['complete'] is True and ev_501['observed']['error'] == 'Not Implemented'


def test_input_token_slope_tiering_and_optional_stream_usage_malformed_stays_a():
    assert classify_difference(
        'input_token_slope',
        {'observed': {'kind': 'tolerance_slope', 't0': 10, 't1': 710, 'delta': 700}, 'valid': True},
        {'observed': {'kind': 'tolerance_slope', 't0': 25, 't1': 735, 'delta': 710}, 'valid': True},
    ) == 'B'
    assert classify_difference(
        'input_token_slope',
        {'observed': {'kind': 'tolerance_slope', 't0': 10, 't1': 710, 'delta': 700}, 'valid': True},
        {'observed': {'kind': 'tolerance_slope', 't0': 10, 't1': 1410, 'delta': 1400}, 'valid': True},
    ) == 'A'
    # Malformed string prompt_tokens on B must stay A even when optional_in_stream=True.
    assert classify_difference(
        'step1.usage.prompt_tokens',
        {'observed': {'type': 'integer', 'non_negative': True, 'optional_in_stream': True}, 'valid': True},
        {'observed': {'type': 'string', 'non_negative': False, 'optional_in_stream': True}, 'valid': False},
    ) == 'A'


def test_cleanup_protects_flat_modelscope_weights_and_runtime_probe_blocks_external_rmtree(tmp_path, monkeypatch):
    # 1. ModelScope flat .safetensors (no snapshots/ dir) must NOT be scheduled for deletion.
    monkeypatch.setattr(engine, 'ROOT', tmp_path / 'repo')
    monkeypatch.setenv('MODELSCOPE_CACHE', str(tmp_path / 'ms'))
    monkeypatch.setenv('HF_HUB_CACHE', str(tmp_path / 'hf'))
    flat_ms = tmp_path / 'ms/models/org--model'
    flat_ms.mkdir(parents=True)
    (flat_ms / 'tokenizer.json').write_text('{}')
    (flat_ms / 'model-00001.safetensors').write_text('weights')
    plan = cleanup.inventory('data', {'mode': 'eval', 'datasets': ['mmlu_pro'], 'options': {}}, ['org/model'])
    assert not plan['entries'] and any('模型权重' in n for n in plan['notes'])

    # 2. runtime_probe._clear_invalid_caches must refuse to delete hint paths outside cache roots.
    outside = tmp_path / 'do-not-delete'
    outside.mkdir()
    (outside / 'keep.txt').write_text('important')
    dummy_adapter = type('Adapter', (), {'subset_list': [], 'dataset_id': 'x', 'dataset_dir': str(tmp_path / 'cache')})()
    removed = runtime_probe._clear_invalid_caches(dummy_adapter, hint_paths=[str(outside)])
    assert removed == [] and (outside / 'keep.txt').exists()


def test_system_stats_concurrent_callers_wait_for_inflight_result(monkeypatch):
    calls = [0]
    def slow_cpu():
        calls[0] += 1
        time.sleep(0.15)
        return {'total_percent': 12.5, 'cores': [12.5], 'count': 1}
    monkeypatch.setattr(system_stats, '_cache', {'data': None, 'time': 0})
    monkeypatch.setattr(system_stats, '_computing', False)
    system_stats._ready.set()
    monkeypatch.setattr(system_stats, 'cpu_percent', slow_cpu)
    monkeypatch.setattr(system_stats, 'memory_info', lambda: {'total': 100, 'used': 50, 'available': 50, 'cached': 0, 'swap_total': 0, 'swap_used': 0})
    monkeypatch.setattr(system_stats, 'disk_info', lambda: [])
    monkeypatch.setattr(system_stats, 'network_info', lambda: {'interfaces': []})
    monkeypatch.setattr(system_stats, 'load_average', lambda: {'1m': 0, '5m': 0, '15m': 0})
    monkeypatch.setattr(system_stats, 'uptime_seconds', lambda: 10)
    monkeypatch.setattr(system_stats, 'system_info', lambda: {'os': 'Linux', 'arch': 'x86_64', 'hostname': 'h'})
    monkeypatch.setattr(system_stats, 'docker_containers', lambda: [])
    monkeypatch.setattr(system_stats, 'process_info', lambda pids: [])

    results = []
    def worker():
        results.append(system_stats.collect_all())
    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 3 and all(r is not None and r['cpu']['total_percent'] == 12.5 for r in results)
    assert calls[0] == 1


def test_perf_baseline_import_skips_zero_success_and_validation_rejects_nan_and_whitespace(tmp_path):
    app = create_app(tmp_path, run_jobs=False)
    with TestClient(app, headers=HEADERS) as client:
        # Whitespace-only strings and NaN/Infinity must be rejected with 422.
        assert client.post('/api/baselines', json={'model': '   ', 'dataset': 'mmlu_pro', 'score': 80}).status_code == 422
        assert client.post('/api/perf-baselines', json={'model': 'm', 'scenario': '   ', 'metric': 'TTFT (ms)', 'value': 10}).status_code == 422

        # Seed a succeeded perf task with 1 zero-success (-1000 sentinel) bucket and 1 healthy bucket.
        tid = 'perf0failtask1234567890abcdef1234'
        app.state.store.execute(
            'INSERT INTO tasks(id,payload,secrets,status,created) VALUES(?,?,?,?,?)',
            (tid, json.dumps({'spec': {'mode': 'perf', 'model': 'kimi-k3.1-pro', 'options': {}}, 'object': {'name': 'o', 'url': 'https://e/v1'}}),
             app.state.store.encrypt({}), 'succeeded', '2026-12-08T00:00:00+00:00'),
        )
        bad_dir = tmp_path / 'tasks' / tid / 'artifacts/perf/perf-200k-20261208-1200/kimi-k3.1-pro/parallel_8_number_60'
        bad_dir.mkdir(parents=True)
        (bad_dir / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests': 60, 'Success Requests': 0, 'Concurrency': 8,
            'TTFT (ms)': -1000, 'TPOT (ms)': -1000, 'Avg Latency (s)': -1, 'Output Throughput (tok/s)': 0.0,
        }))
        ok_dir = tmp_path / 'tasks' / tid / 'artifacts/perf/perf-32k-20261208-1200/kimi-k3.1-pro/parallel_1_number_20'
        ok_dir.mkdir(parents=True)
        (ok_dir / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests': 20, 'Success Requests': 20, 'Concurrency': 1,
            'TTFT (ms)': 450.5, 'TPOT (ms)': 15.2, 'Avg Latency (s)': 3.1, 'Output Throughput (tok/s)': 65.8,
        }))
        resp = client.post('/api/baselines/import', json={'task_id': tid})
        assert resp.status_code == 200
        rows = client.get('/api/perf-baselines').json()['rows']
        assert all(r['scenario'] == '32k·并发1' and r['value'] >= 0 for r in rows)


def test_eval_helpers_patch_cache_last_chunk_and_engine_normalization():
    # make_run_dir must sanitize slashes in model names so directory nesting never breaks resume/retry.
    run_dir = make_run_dir('vendor/a', 'deepseek-ai/DeepSeek-V3')
    assert '/' not in run_dir and 'deepseek-ai_DeepSeek-V3' in run_dir

    # Rate limit regex must not match unrelated numbers containing 429 (e.g. 0.429s or 429/1000).
    assert _detect_rate_limit('elapsed 0.429s, progress 429/1000') is False
    assert _detect_rate_limit('HTTP 429 Too Many Requests') is True
    assert _detect_rate_limit('status_code=429') is True

    # patch_cache_metrics.extract_usage picks the LAST usage chunk, not the first.
    chunks = [{'usage': {'prompt_tokens': 10}}, {'usage': {'prompt_tokens': 10, 'prompt_tokens_details': {'cached_tokens': 8}}}]
    assert extract_usage(chunks)['prompt_tokens_details']['cached_tokens'] == 8

    # engine.normalize_spec lowercases buckets and rejects scientific notation in success.
    spec = engine.normalize_spec({
        'object_id': 'o1', 'model': 'm1', 'mode': 'perf', 'protocol': 'openai',
        'options': {'perf-command': 'bench-all', 'buckets': '32K 200K', 'limit': '10'},
    })
    assert spec['options']['buckets'] == '32k 200k'
    assert 'limit' not in spec['options']
    with pytest.raises(ValueError, match='成功率'):
        engine.normalize_spec({
            'object_id': 'o1', 'model': 'm1', 'mode': 'perf', 'protocol': 'openai',
            'options': {'perf-command': 'bench-all', 'success': '1e-5'},
        })


def test_perf_and_eval_html_report_export_endpoints(tmp_path):
    """Both perf and eval tasks support inline HTML preview and ?download=1 attachment export."""
    app = create_app(tmp_path, run_jobs=False)
    with TestClient(app, headers=HEADERS) as client:
        # Seed a baseline for eval comparison.
        assert client.post('/api/baselines', json={'model': 'kimi-k3.1-pro', 'dataset': 'gpqa_diamond', 'score': 78.5}).status_code == 201
        assert client.post('/api/baselines', json={'model': 'glm-5.4', 'dataset': 'gpqa_diamond', 'score': 74.0}).status_code == 201

        # 1. Eval task -> self-contained HTML report with baseline comparison & download header.
        eval_tid = 'evalreport001234567890abcdef1234'
        app.state.store.execute(
            'INSERT INTO tasks(id,payload,secrets,status,created,finished) VALUES(?,?,?,?,?,?)',
            (eval_tid, json.dumps({
                'spec': {'mode': 'eval', 'model': 'kimi-k3.1-pro', 'protocol': 'openai', 'datasets': ['gpqa_diamond'], 'options': {'provider-name': '百度云'}},
                'object': {'name': '百度云', 'url': 'https://vendor.example/v1'},
                'framework_commit': '6e7a150',
            }), app.state.store.encrypt({}), 'succeeded', '2026-12-08T04:00:00+00:00', '2026-12-08T04:10:00+00:00'),
        )
        eval_dir = tmp_path / 'tasks' / eval_tid / 'artifacts/eval/run1'
        eval_dir.mkdir(parents=True)
        (eval_dir / 'all_eval_summary.json').write_text(json.dumps({
            'results': [{'dataset': 'gpqa_diamond', 'score': 0.802, 'num_samples': 198, 'skipped_count': 0, 'success': True}],
        }))
        r_eval = client.get(f'/api/tasks/{eval_tid}/report')
        assert r_eval.status_code == 200 and 'text/html' in r_eval.headers['content-type']
        assert '精度（效果）评测报告' in r_eval.text and 'GPQA-Diamond' in r_eval.text and '80.20' in r_eval.text and '78.50' in r_eval.text
        r_eval_dl = client.get(f'/api/tasks/{eval_tid}/report?download=1')
        assert r_eval_dl.status_code == 200 and 'attachment' in r_eval_dl.headers['content-disposition']
        assert 'eval-report-kimi-k3.1-pro' in r_eval_dl.headers['content-disposition']

        # 2. Perf task without native dashboard -> renders fallback HTML report cleanly.
        perf_fb_tid = 'perffb0000001234567890abcdef1234'
        app.state.store.execute(
            'INSERT INTO tasks(id,payload,secrets,status,created) VALUES(?,?,?,?,?)',
            (perf_fb_tid, json.dumps({
                'spec': {'mode': 'perf', 'model': 'kimi-k3.1-pro', 'protocol': 'openai', 'options': {'perf-command': 'bench', 'bucket': '32k'}},
                'object': {'name': '百度云', 'url': 'https://vendor.example/v1'},
            }), app.state.store.encrypt({}), 'succeeded', '2026-12-08T05:00:00+00:00'),
        )
        pdir = tmp_path / 'tasks' / perf_fb_tid / 'artifacts/perf/perf-32k-20261208-1200/kimi-k3.1-pro/parallel_1_number_20'
        pdir.mkdir(parents=True)
        (pdir / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests': 20, 'Success Requests': 20, 'Concurrency': 1,
            'TTFT (ms)': 412.3, 'TPOT (ms)': 14.5, 'Output Throughput (tok/s)': 68.9,
        }))
        r_perf_fb = client.get(f'/api/tasks/{perf_fb_tid}/report?download=1')
        assert r_perf_fb.status_code == 200 and 'attachment' in r_perf_fb.headers['content-disposition']
        assert '性能测试报告' in r_perf_fb.text and '412.30 ms' in r_perf_fb.text

        # 3. Perf task with native _group_*/性能测试报告.html -> serves native dashboard + artifact ?download=1 works.
        native_dir = tmp_path / 'tasks' / perf_fb_tid / 'artifacts/perf/_group_20261208-1200'
        native_dir.mkdir(parents=True)
        (native_dir / '性能测试报告.html').write_text('<!doctype html><html><body><h1>NATIVE PERF DASHBOARD</h1></body></html>', encoding='utf-8')
        r_perf_native = client.get(f'/api/tasks/{perf_fb_tid}/report?download=1')
        assert r_perf_native.status_code == 200 and 'NATIVE PERF DASHBOARD' in r_perf_native.text
        r_art_dl = client.get(f'/api/tasks/{perf_fb_tid}/artifacts/perf/_group_20261208-1200/性能测试报告.html?download=1')
        assert r_art_dl.status_code == 200 and 'attachment' in r_art_dl.headers['content-disposition']


def test_perf_buckets_and_ladder_accept_flexible_separators_and_explain_invalid():
    """Perf buckets/ladder accept commas/Chinese separators/slashes and report exact invalid tokens."""
    from web.engine import normalize_spec

    spec = normalize_spec({
        'object_id': 'obj-1', 'model': 'GLM-5.4', 'mode': 'perf', 'protocol': 'openai',
        'datasets': [], 'all': False,
        'options': {'perf-command': 'bench-all', 'buckets': '1K、9k，16k/32k档, 1k', 'ladder': '1, 8、32/64'},
    })
    assert spec['options']['buckets'] == '1k 9k 16k 32k'
    assert spec['options']['ladder'] == '1 8 32 64'

    with pytest.raises(ValueError, match='8k') as exc_info:
        normalize_spec({
            'object_id': 'obj-1', 'model': 'GLM-5.4', 'mode': 'perf', 'protocol': 'openai',
            'datasets': [], 'all': False,
            'options': {'perf-command': 'bench-all', 'buckets': '1k 8k 16k'},
        })
    assert '1k 9k 16k 32k 64k 128k 200k 512k 1m' in str(exc_info.value)


def test_perf_incremental_live_stage_results_and_report(tmp_path):
    """Running perf tasks expose completed stages incrementally from work/perf/results before final publish."""
    import os
    app = create_app(tmp_path, run_jobs=False)
    with TestClient(app, headers=HEADERS) as client:
        tid = 'perflive0001234567890abcdef12345'
        app.state.store.execute(
            'INSERT INTO tasks(id,payload,secrets,status,created,finished) VALUES(?,?,?,?,?,?)',
            (tid, json.dumps({
                'spec': {
                    'mode': 'perf', 'model': 'GLM-5.4', 'protocol': 'openai', 'datasets': [],
                    'options': {'perf-command': 'bench-all', 'buckets': '1k 9k'},
                },
                'object': {'name': 'kerapi', 'url': 'https://vendor.example/v1'},
                'framework_commit': '6e7a150',
            }), app.state.store.encrypt({}), 'running', '2026-12-10T12:00:00+00:00', None),
        )
        # Before any stage finishes -> empty perf_results.
        r0 = client.get(f'/api/tasks/{tid}')
        assert r0.status_code == 200 and r0.json()['perf_results'] == []

        # Stage 1 finishes in work/perf/results/ (artifacts/ is still empty).
        s1_dir = tmp_path / 'tasks' / tid / 'work/perf/results/perf-1k-20261210-2000/GLM-5.4/parallel_1_number_20'
        s1_dir.mkdir(parents=True)
        s1_summary = s1_dir / 'benchmark_summary.json'
        s1_summary.write_text(json.dumps({
            'Total Requests': 20, 'Success Requests': 20, 'Concurrency': 1,
            'TTFT (ms)': 1250.0, 'TPOT (ms)': 14.2, 'Output Throughput (tok/s)': 70.4,
            'KV Cache Hit Rate (%)': 0.0,
        }))
        r1 = client.get(f'/api/tasks/{tid}')
        assert r1.status_code == 200
        pr1 = r1.json()['perf_results']
        assert len(pr1) == 1 and pr1[0]['bucket'] == '1k' and pr1[0]['Concurrency'] == 1
        assert pr1[0]['KV Cache Hit Rate (%)'] == 0.0

        # Live HTML report preview works mid-run too.
        r_html = client.get(f'/api/tasks/{tid}/report')
        assert r_html.status_code == 200 and '1k' in r_html.text and 'GLM-5.4' in r_html.text

        # Cache metrics patch updates stage 1 summary -> cache invalidates and reflects new hit rate.
        s1_summary.write_text(json.dumps({
            'Total Requests': 20, 'Success Requests': 20, 'Concurrency': 1,
            'TTFT (ms)': 1250.0, 'TPOT (ms)': 14.2, 'Output Throughput (tok/s)': 70.4,
            'KV Cache Hit Rate (%)': 98.5,
        }))
        st = s1_summary.stat()
        os.utime(s1_summary, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

        # Stage 2 finishes in work/perf/results/ -> both stages immediately returned sorted by (bucket, concurrency).
        s2_dir = tmp_path / 'tasks' / tid / 'work/perf/results/perf-9k-20261210-2005/GLM-5.4/parallel_8_number_60'
        s2_dir.mkdir(parents=True)
        (s2_dir / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests': 60, 'Success Requests': 60, 'Concurrency': 8,
            'TTFT (ms)': 1820.0, 'TPOT (ms)': 15.1, 'Output Throughput (tok/s)': 520.0,
            'KV Cache Hit Rate (%)': 92.3,
        }))
        r2 = client.get(f'/api/tasks/{tid}')
        pr2 = r2.json()['perf_results']
        assert len(pr2) == 2
        assert [(x['bucket'], x['Concurrency']) for x in pr2] == [('1k', 1), ('9k', 8)]
        assert pr2[0]['KV Cache Hit Rate (%)'] == 98.5
        assert pr2[1]['KV Cache Hit Rate (%)'] == 92.3


def test_gen_report_find_run_dirs_handles_group_symlinks_and_filter(tmp_path):
    """_group_* symlinks visited before real run dirs must not hijack run_tag and break --filter."""
    from tvv.perf.scripts import gen_report_from_db as mod

    results = tmp_path / 'results'
    real_run = results / 'perf-512k-20261210-2022/GLM-5.3-Flash/parallel_8_number_60'
    real_run.mkdir(parents=True)
    (real_run / 'benchmark_data.db').write_bytes(b'')
    group = results / '_group_20261210-2022'
    group.mkdir()
    (group / 'perf-512k-20261210-2022').symlink_to('../perf-512k-20261210-2022')

    runs = mod.find_run_dirs(results)
    assert len(runs) == 1
    run_tag, _db, vendor, bucket, parallel, model = runs[0]
    assert run_tag == 'perf-512k-20261210-2022'
    assert bucket == '512k' and parallel == 8 and model == 'GLM-5.3-Flash'
    assert any(f in run_tag for f in ['perf-512k-20261210-2022'])


def test_format_log_collapses_progress_bars_and_glued_lines():
    from web.progress import format_log

    raw = (
        '\x1b[?25l\x1b]0;perf\x07---------- [bucket=512k parallel=1 number=20] ----------\n'
        'Running[perf]:   0%|          | 0/1 [00:00<?, ?it/s][transformers] PyTorch was not found.\n'
        '\n\n'
        'Loading[conversations]: 0it [00:00, ?it/s][transformers] Token indices long\n'
        'Loading[conversations]: 1it [00:01,  1.12s/it]\n'
        'Loading[conversations]: 20it [00:23,  1.21s/it]⏳ [512k/p=1] 仍在运行 ... 已等待 30s (PID=1)\n'
        'Loading[conversations]: 24it [00:28,  1.20s/it]\n'
        'Warmup[parallel_1_number_20]:  25%|██▌       | 1/4 [00:03<00:10, 3.51s/it]\r'
        'Warmup[parallel_1_number_20]:  50%|█████     | 2/4 [00:07<00:08, 4.03s/it]\n'
        'Warmup[parallel_1_number_20]: 100%|██████████| 4/4 [00:17<00:00, 4.38s/it]⏳ [512k/p=1] 仍在运行 ... 已等待 60s (PID=1)\n'
        'Warmup[parallel_1_number_20]: 100%|██████████| 4/4 [01:29<00:00, 22.49s/it]\n'
        'Processing[parallel_1_number_20]:   5%|▌         | 1/20 [01:29<28:29, 89.97s/it]\n'
        '2026-12-10 21:07:16 - evalscope - INFO: Processing[parallel_1_number_20]   5%| 1/20 [Elapsed: 01:29 < Remaining: 28:29, 89.97s/it]\n'
        'Running[perf]:   0%|          | 0/1 [02:00<?, ?it/s]\n'
        'Processing[parallel_1_number_20]: 100%|██████████| 20/20 [20:00<00:00, 60.00s/it]\n'
        '2026-12-10 21:27:16 - evalscope - INFO: Processing[parallel_1_number_20] 100%| 20/20 [Elapsed: 20:00 < Remaining: 00:00, 60.00s/it]\n'
        'Running[perf]: 100%|██████████| 1/1 [20:30<00:00, 1230.00s/it]\n'
        '⏳ [512k/p=1] 已结束，耗时 1231s\n'
        '---------- [bucket=512k parallel=8 number=60] ----------\n'
        'Running[perf]:   0%|          | 0/1 [00:00<?, ?it/s]\n'
        'Processing[parallel_8_number_60]:  10%|█         | 6/60 [01:00<09:00, 10.00s/it]\n'
        'Processing[parallel_8_number_60]:  50%|█████     | 30/60 [05:00<05:00, 10.00s/it]\n'
    )
    out = format_log(raw)
    assert '\x1b' not in out
    assert '[transformers] PyTorch was not found.' in out
    assert '[transformers] Token indices long' in out
    # Each bar in stage 1 collapsed to a single latest line
    assert out.count('Loading[conversations]:') == 1 and '24it [00:28,  1.20s/it]' in out
    assert out.count('Warmup[parallel_1_number_20]:') == 1 and '01:29<00:00' in out
    assert out.count('Processing[parallel_1_number_20]:') == 1 and '20/20' in out
    assert out.count('INFO: Processing[parallel_1_number_20]') == 1 and '100%| 20/20' in out
    assert '仍在运行 ... 已等待 30s' not in out and '仍在运行 ... 已等待 60s' not in out
    assert '⏳ [512k/p=1] 已结束，耗时 1231s' in out
    # Stage 2 keeps its own Running[perf] and collapsed Processing bar without wiping stage 1
    assert out.count('Running[perf]:') == 2
    assert out.count('Processing[parallel_8_number_60]:') == 1 and '30/60' in out

    # Git LFS, pip rich bars, and eval stderr progress bars also collapse cleanly
    env_raw = (
        'Downloading LFS objects:  10% (1/10), 10 MB | 2.0 MB/s\r'
        'Downloading LFS objects:  50% (5/10), 50 MB | 5.0 MB/s\n'
        'Downloading LFS objects: 100% (10/10), 100 MB | 8.0 MB/s, done.\n'
        '   ━━━━━━╺━━━━━━━━━━ 5.0/20.0 MB 2.5 MB/s eta 0:00:06\n'
        '   ━━━━━━━━━━━━━━━━━ 20.0/20.0 MB 4.0 MB/s eta 0:00:00\n'
        '  [stderr] Evaluating[arxivmath]:   1%|          | 1/103 [03:30<5:57:20, 210.20s/it]\n'
        '  ⏳ [arxivmath] 已运行 55s, 已完成 0 个预测文件\n'
        '  ⏳ [arxivmath] 已运行 115s (等待中...)\n'
        '  [stderr] Evaluating[arxivmath]: 100%|██████████| 103/103 [1:53:14<00:00, 65.97s/it]\n'
    )
    env_out = format_log(env_raw)
    assert env_out.count('Downloading LFS objects:') == 1 and '100% (10/10)' in env_out
    assert env_out.count('MB/s eta') == 1 and '20.0/20.0 MB' in env_out
    assert env_out.count('Evaluating[arxivmath]:') == 1 and '103/103' in env_out
    assert env_out.count('⏳ [arxivmath]') == 1 and '115s' in env_out


def test_logs_endpoint_and_environment_snapshot_format_progress(tmp_path):
    from web.environment import Environment
    import threading

    app = create_app(tmp_path, run_jobs=False)
    with TestClient(app, headers=HEADERS) as client:
        tid = 'logfmt1234567890'
        app.state.store.execute(
            'INSERT INTO tasks(id,payload,secrets,status,created,started) VALUES(?,?,?,?,?,?)',
            (tid, json.dumps({
                'spec': {'object_id': 'obj-1', 'model': 'GLM-5.3-Flash', 'mode': 'perf', 'protocol': 'openai', 'datasets': [], 'all': False, 'options': {}},
                'object': {'name': 'kerapi', 'url': 'https://vendor.example/v1'},
                'framework_commit': '6e7a150',
            }), app.state.store.encrypt({}), 'running', '2026-12-10T12:00:00+00:00', None),
        )
        task_dir = tmp_path / 'tasks' / tid
        task_dir.mkdir(parents=True)
        # Write >400KB of noisy progress ticks so offset > 0 trimming and collapse both execute.
        spam = ''.join(f'Processing[parallel_1_number_20]:  {i%100:3d}%|██        | {i%20}/20 [00:0{i%9}<01:00, 3.00s/it]\n\n' for i in range(6000))
        final_bar = 'Processing[parallel_1_number_20]: 100%|██████████| 20/20 [01:00<00:00, 3.00s/it]\n'
        (task_dir / 'run.log').write_text('PARTIAL_PREFIX_LINE\n' + spam + final_bar, encoding='utf-8')

        resp = client.get(f'/api/tasks/{tid}/logs')
        assert resp.status_code == 200
        text = resp.json()['text']
        assert text.count('Processing[parallel_1_number_20]:') == 1
        assert '100%|██████████| 20/20' in text
        assert not text.startswith('rocessing')  # no truncated leading fragment

    env = Environment(tmp_path, threading.Lock(), lambda: False)
    env.current = {'id': 'j1', 'scope': 'data', 'status': 'running', 'items': [], 'log': ''}
    env.groups['data'] = env.current
    env.log('\x1b[?25lDownloading LFS objects:  20% (1/5), 10 MB | 5 MB/s\rDownloading LFS objects: 100% (5/5), 50 MB | 9 MB/s, done.\n')
    snap = env.snapshot()
    assert '\x1b' not in snap['log']
    assert snap['log'].count('Downloading LFS objects:') == 1 and '100% (5/5)' in snap['log']
    assert snap['groups']['data']['log'] == snap['log']


def test_manual_channel_key_suffix_and_validation(tmp_path):
    from web.engine import apply_channel, normalize_channel, normalize_spec, prepare_run
    from web.app import _redact_secrets, redact

    assert normalize_channel('') == ''
    assert normalize_channel('  ') == ''
    assert normalize_channel('---') == ''
    assert normalize_channel('12') == '12'
    assert normalize_channel('-12') == '12'
    assert normalize_channel('cn_node:01-a') == 'cn_node:01-a'

    assert apply_channel('sk-base', '') == 'sk-base'
    assert apply_channel('sk-base', None) == 'sk-base'
    assert apply_channel('sk-base', '12') == 'sk-base-12'
    assert apply_channel('sk-base', '-12') == 'sk-base-12'
    assert apply_channel('', '') == ''

    with pytest.raises(ValueError):
        normalize_channel('12 34')
    with pytest.raises(ValueError):
        normalize_channel('12/bad')
    with pytest.raises(ValueError):
        apply_channel('', '12')

    # Perf spec & prepare_run: optional channel only takes effect when filled
    spec_plain = normalize_spec({
        'object_id': 'obj-1', 'model': 'GLM-5.4', 'mode': 'perf', 'protocol': 'openai',
        'datasets': [], 'all': False, 'options': {'perf-command': 'bench', 'bucket': '1k'},
    })
    assert 'channel' not in spec_plain['options']
    _, env_plain = prepare_run({'spec': spec_plain, 'object': {'url': 'https://v.example/v1'}}, tmp_path / 'w1', {'api_key': 'sk-base'})
    assert env_plain['API_KEY'] == 'sk-base'

    spec_ch = normalize_spec({
        'object_id': 'obj-1', 'model': 'GLM-5.4', 'mode': 'perf', 'protocol': 'openai',
        'datasets': [], 'all': False, 'options': {'perf-command': 'bench', 'bucket': '1k', 'channel': '-42'},
    })
    assert spec_ch['options']['channel'] == '42'
    _, env_ch = prepare_run({'spec': spec_ch, 'object': {'url': 'https://v.example/v1'}}, tmp_path / 'w2', {'api_key': 'sk-base'})
    assert env_ch['API_KEY'] == 'sk-base-42'

    # Consistency spec & prepare_run: independent optional channel for A and B
    spec_pair = normalize_spec({
        'object_id': 'obj-a', 'model': 'GLM-5.4', 'mode': 'consistency', 'protocol': 'openai',
        'case_ids': ['openai__basic_chat'],
        'options': {'operation': 'direct', 'profile': 'zhipu', 'provider-name': 'a', 'channel': '11'},
        'target_b': {'object_id': 'obj-b', 'model': 'GLM-5.4', 'provider_name': 'b', 'channel': '-22'},
    })
    assert spec_pair['options']['channel'] == '11'
    assert spec_pair['target_b']['channel'] == '22'
    _, env_pair = prepare_run(
        {'spec': spec_pair, 'object': {'url': 'https://a.example/v1'}, 'target_b': {'url': 'https://b.example/v1'}},
        tmp_path / 'w3', {'api_key': 'sk-alpha-key', 'api_key_b': 'sk-beta-key'},
    )
    assert env_pair['TVV_INTERFACE_KEY'] == 'sk-alpha-key-11'
    assert env_pair['TVV_INTERFACE_KEY_B'] == 'sk-beta-key-22'

    # Redaction strips full key+channel cleanly (never leaves '-11' or raw key)
    rs = _redact_secrets({'spec': spec_pair, 'secrets': {'api_key': 'sk-alpha-key', 'api_key_b': 'sk-beta-key'}})
    cleaned = redact('A=Bearer sk-alpha-key-11 B=Bearer sk-beta-key-22 base=sk-alpha-key', rs)
    assert 'sk-alpha-key' not in cleaned and 'sk-beta-key' not in cleaned
    assert '[REDACTED]-11' not in cleaned and '[REDACTED]-22' not in cleaned


def test_manual_channel_connectivity_and_replay_no_double_append(tmp_path, monkeypatch):
    from web import connectivity as conn_mod

    seen_keys = []

    def fake_check(url, model, protocol, key):
        seen_keys.append(key)
        return {'ready': True, 'status': 200, 'url': url + '/chat/completions', 'message': 'ok'}

    monkeypatch.setattr(conn_mod, 'check', fake_check)
    app = create_app(tmp_path, run_jobs=False)
    with TestClient(app, headers=HEADERS) as client:
        obj = client.post('/api/objects', json={
            'name': 'kerapi', 'url': 'https://kerapi.example/v1', 'api_key': 'sk-origin-secret',
        }).json()

        # Connectivity without channel -> base key
        r1 = client.post('/api/connectivity', json={'object_id': obj['id'], 'model': 'GLM-5.3-Flash', 'protocol': 'openai'})
        assert r1.status_code == 200 and seen_keys[-1] == 'sk-origin-secret'

        # Connectivity with channel -> base key + '-18'
        r2 = client.post('/api/connectivity', json={'object_id': obj['id'], 'model': 'GLM-5.3-Flash', 'protocol': 'openai', 'channel': '18'})
        assert r2.status_code == 200 and seen_keys[-1] == 'sk-origin-secret-18'

        # Create a historical task with channel='18' and base secret stored cleanly
        tid = 'chreplay00001234567890abcdef'
        app.state.store.execute(
            'INSERT INTO tasks(id,payload,secrets,status,created) VALUES(?,?,?,?,?)',
            (tid, json.dumps({
                'spec': {
                    'object_id': obj['id'], 'model': 'GLM-5.3-Flash', 'mode': 'perf', 'protocol': 'openai',
                    'datasets': [], 'all': False,
                    'options': {'perf-command': 'bench', 'bucket': '1k', 'channel': '18'},
                },
                'object': {'id': obj['id'], 'name': 'kerapi', 'url': 'https://kerapi.example/v1'},
                'framework_commit': '6e7a150',
            }), app.state.store.encrypt({'api_key': 'sk-origin-secret'}), 'succeeded', '2026-12-10T12:00:00+00:00'),
        )

        # Replay connectivity switching channel 18 -> 25 must NOT double-append
        r3 = client.post('/api/connectivity', json={'object_id': obj['id'], 'replay_id': tid, 'model': 'GLM-5.3-Flash', 'protocol': 'openai', 'channel': '25'})
        assert r3.status_code == 200 and seen_keys[-1] == 'sk-origin-secret-25'

        # Replay connectivity clearing channel -> back to raw base key
        r4 = client.post('/api/connectivity', json={'object_id': obj['id'], 'replay_id': tid, 'model': 'GLM-5.3-Flash', 'protocol': 'openai', 'channel': ''})
        assert r4.status_code == 200 and seen_keys[-1] == 'sk-origin-secret'


def test_audit_batch_redaction_protocol_and_validation(tmp_path, monkeypatch):
    from web import connectivity as conn_mod
    from web.engine import apply_channel, normalize_spec
    from tvv.consistency.runner import save as runner_save

    # 1. Whitespace-only API key cannot accept channel; leading-zero numeric options normalized; perf anthropic rejected.
    with pytest.raises(ValueError):
        apply_channel('   ', '12')
    with pytest.raises(ValueError):
        normalize_spec({
            'object_id': 'obj-1', 'model': 'GLM-5.4', 'mode': 'perf', 'protocol': 'anthropic',
            'datasets': [], 'all': False, 'options': {'perf-command': 'bench', 'bucket': '1k'},
        })
    norm = normalize_spec({
        'object_id': 'obj-1', 'model': 'GLM-5.4', 'mode': 'perf', 'protocol': 'openai',
        'datasets': [], 'all': False,
        'options': {'perf-command': 'bench-all', 'buckets': '1k', 'ladder': '01 08 09', 'warmup': '04'},
    })
    assert norm['options']['ladder'] == '1 8 9' and norm['options']['warmup'] == '4'

    # 2. Consistency runner save() never corrupts JSON dict keys & redacts both raw + channel keys.
    out_json = tmp_path / 'ev.json'
    runner_save(out_json, {'id': 'case1', 'type': 'normal', 'err': 'leaked sk-base-secret and sk-base-secret-99'}, ['sk-base-secret-99', 'sk-base-secret', 'id'])
    loaded = json.loads(out_json.read_text(encoding='utf-8'))
    assert loaded['id'] == 'case1' and loaded['type'] == 'normal'
    assert 'sk-base-secret' not in loaded['err'] and '-99' not in loaded['err']

    # 3. /api/connectivity redacts raw base key even when gateway strips -channel and echoes base key.
    monkeypatch.setattr(conn_mod, 'check', lambda u, m, p, k: {'ready': False, 'http_status': 401, 'message': 'Invalid key sk-base-secret'})
    app = create_app(tmp_path, run_jobs=False)
    with TestClient(app, headers=HEADERS) as client:
        obj = client.post('/api/objects', json={'name': 'v', 'url': 'https://v.example/v1', 'api_key': 'sk-base-secret'}).json()
        res = client.post('/api/connectivity', json={'object_id': obj['id'], 'model': 'GLM-5.4', 'protocol': 'openai', 'channel': '12'})
        assert res.status_code == 200
        assert 'sk-base-secret' not in res.json()['message']
        # Leading '-' + 128-char channel accepted by ConnectionCheckInput
        res_long = client.post('/api/connectivity', json={'object_id': obj['id'], 'model': 'GLM-5.4', 'protocol': 'openai', 'channel': '-' + 'a' * 128})
        assert res_long.status_code == 200


def test_audit_batch_reports_dashboard_and_consistency_checks(tmp_path):
    import sqlite3
    from web import task_report as tr
    from tvv.perf.scripts import gen_perf_dashboard as gpd
    from tvv.perf.scripts import sla_eval
    from tvv.consistency.checks import evaluate, extract_cache_usage

    # 1. find_native_perf_html skips EvalScope single-step perf_report.html
    art = tmp_path / 'artifacts'
    step_html = art / 'perf/perf-1k-20261210-1000/GLM-5.4/perf_report.html'
    step_html.parent.mkdir(parents=True)
    step_html.write_text('<html>single step</html>', encoding='utf-8')
    assert tr.find_native_perf_html(art) is None

    # 2. render_perf_report escapes non-numeric strings & never renders green 0/N pass on pending admission
    html_out = tr.render_perf_report(
        {'id': 'abc12345', 'spec': {'model': 'GLM-5.4', 'options': {}}, 'object': {'name': 'v', 'url': 'https://v.example/v1'}},
        [{
            'bucket': '1k', 'Concurrency': 1, 'Total Requests': 20, 'Success Requests': 20,
            'TTFT (ms)': '<script>alert(1)</script>',
            'admission': {'matched': True, 'has_db': False, 'pass': None, 'success_pass': True, 'model_key': 'glm-5.4', 'band_label': '≤128K'},
        }],
    )
    assert '<script>alert(1)</script>' not in html_out
    assert '准入达标（0/1' not in html_out and '待核对分位' in html_out

    # 3. gen_perf_dashboard.find_dbs deduplicates _group_ symlinks & sorts numerically by bucket tokens
    res_dir = tmp_path / 'results'
    for b in ('128k', '1k', '9k'):
        d = res_dir / f'perf-{b}-20261210-1000/GLM-5.4/parallel_1_number_20'
        d.mkdir(parents=True)
        con = sqlite3.connect(d / 'benchmark_data.db')
        con.execute('CREATE TABLE result(request TEXT, start_time REAL, completed_time REAL, latency REAL, first_chunk_latency REAL, prompt_tokens INT, completion_tokens INT, success INT)')
        con.execute("INSERT INTO result VALUES('HUGE_PROMPT', 1.0, 2.0, 1.0, 0.2, 1000, 100, 1)")
        con.commit(); con.close()
    grp = res_dir / '_group_20261210-1000'
    grp.mkdir()
    (grp / 'perf-1k-20261210-1000').symlink_to('../perf-1k-20261210-1000')
    dbs = gpd.find_dbs(str(res_dir))
    assert [x[1] for x in dbs] == ['1k', '9k', '128k']
    rows = gpd.load_rows(dbs[0][0])
    assert len(rows) == 1 and 'request' not in rows[0]

    # 4. sla_eval.parse_admission_ratio accepts numeric 60 -> 0.6
    assert sla_eval.parse_admission_ratio(60) == pytest.approx(0.6)

    # 5. extract_cache_usage prefers positive candidate over earlier 0
    cu = extract_cache_usage('openai', {'prompt_tokens_details': {'cached_tokens': 0}, 'prompt_cache_hit_tokens': 2800})
    assert cu['read'] == 2800 and cu['field'] == 'prompt_cache_hit_tokens'

    # 6. thinking_clear_true checks step 2 visible_reasoning and rejects anomalous negative delta
    item = {'id': 'openai__thinking_clear_true', 'kind': 'thinking_clear_true', 'steps': 2, 'rules': {'expected_substring': 'MK9421'}}
    ev1 = {'status': 200, 'complete': True, 'wire_complete': True, 'stream': False, 'request': {'stream': False}, 'error': None,
           'observed': {'text': 'MK9421', 'role': 'assistant', 'reasoning_visible': True, 'usage': {'prompt_tokens': 200, 'completion_tokens': 20, 'total_tokens': 220}, 'finish': 'stop', 'error': None, 'native': {'id': 'r1', 'choices': [{'message': {'role': 'assistant', 'content': 'MK9421'}}]}, 'calls': [], 'id': 'r1'}}
    ev2 = {'status': 200, 'complete': True, 'wire_complete': True, 'stream': False, 'request': {'stream': False}, 'error': None,
           'observed': {'text': 'MK9421', 'role': 'assistant', 'reasoning_visible': False, 'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120}, 'finish': 'stop', 'error': None, 'native': {'id': 'r2', 'choices': [{'message': {'role': 'assistant', 'content': 'MK9421'}}]}, 'calls': [], 'id': 'r2'}}
    res = evaluate('openai', item, [ev1, ev2])
    by_id = {c['id']: c for c in res['checks']}
    assert by_id['step2.visible_reasoning']['status'] == 'fail'
    assert by_id['clear_thinking_effect']['status'] == 'fail'


def test_p2_catalog_cache_and_tasks_retryable_cache(tmp_path):
    import os
    from tvv.consistency import catalog as cat_mod

    # 1. catalog() caches entries and returns isolated deep copies.
    c1 = cat_mod.catalog('zhipu', 'openai')
    c2 = cat_mod.catalog('zhipu', 'openai')
    assert c1 == c2 and len(c1) > 0
    orig_name = c1[0]['name']
    c1[0]['name'] = 'MUTATED'
    c1[0]['summary_params']['mutated'] = True
    c3 = cat_mod.catalog('zhipu', 'openai')
    assert c3[0]['name'] == orig_name
    assert 'mutated' not in c3[0]['summary_params']

    # 2. GET /api/tasks single-query + mtime-validated retryable_failed cache.
    app = create_app(tmp_path, run_jobs=False)
    tid = 'evalcache0001234567890abcdef1234'
    app.state.store.execute(
        'INSERT INTO tasks(id,payload,secrets,status,created,finished) VALUES(?,?,?,?,?,?)',
        (tid, json.dumps({
            'spec': {'mode': 'eval', 'model': 'GLM-5.4', 'protocol': 'openai', 'datasets': ['gpqa_diamond'], 'options': {}},
            'object': {'name': 'kerapi', 'url': 'https://vendor.example/v1'},
        }), app.state.store.encrypt({'api_key': 'sk-secret-value'}), 'succeeded', '2026-12-11T01:00:00+00:00', '2026-12-11T01:10:00+00:00'),
    )
    run_dir = tmp_path / 'tasks' / tid / 'artifacts/eval/run_01'
    (run_dir / 'gpqa_diamond' / 'predictions').mkdir(parents=True)
    summary_file = run_dir / 'all_eval_summary.json'
    summary_file.write_text(json.dumps({'results': [{'dataset': 'gpqa_diamond', 'skipped_count': 2}]}))

    with TestClient(app, headers=HEADERS) as client:
        rows1 = client.get('/api/tasks').json()
        assert len(rows1) == 1 and rows1[0]['can_retry_failed'] is True
        assert 'secrets' not in rows1[0]
        # Second call hits cache and returns identical result.
        rows2 = client.get('/api/tasks').json()
        assert rows2[0]['can_retry_failed'] is True
        # Mutating all_eval_summary.json invalidates cache immediately.
        summary_file.write_text(json.dumps({'results': [{'dataset': 'gpqa_diamond', 'skipped_count': 0}]}))
        st = summary_file.stat()
        os.utime(summary_file, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        rows3 = client.get('/api/tasks').json()
        assert rows3[0]['can_retry_failed'] is False


def test_p2_sla_multi_concurrency_and_eval_cli_fixes(tmp_path, monkeypatch):
    import sys
    from tvv.perf.scripts import sla_eval
    from tvv.eval.scripts import run_eval

    # 1. Same-minute perf directory with 2 concurrencies -> sla_eval captures BOTH rows.
    group_dir = tmp_path / '_group_20261211-1200'
    for par in (1, 5):
        step = group_dir / 'perf-1k-20261211-1200' / 'GLM-5.4' / f'parallel_{par}_number_{par * 10}'
        step.mkdir(parents=True)
        (step / 'benchmark_summary.json').write_text(json.dumps({
            'Total Requests': par * 10, 'Success Requests': par * 10, 'Concurrency': par,
            'TTFT (ms)': 500.0 + par * 100, 'Avg Input Tokens': 1024, 'Avg Output Tokens': 200,
            'Total Throughput (tok/s)': 80.0 * par,
        }))
    agg = sla_eval._build_aggregated_from_evalscope_group(group_dir)
    assert len(agg['rows']) == 2
    assert [r['concurrency'] for r in agg['rows']] == [1, 5]
    assert len({r['dataset'] for r in agg['rows']}) == 2

    # 2. run_eval CLI: judge & tau2 timeout propagation, multi-dataset --output_dir isolation, /cache normalization.
    base_argv = [
        'run_eval.py', '--model_name', 'GLM-5.4', '--base_url', 'https://v.example/v1', '--api_key', 'sk-test',
        '--judge_model', 'gpt-4o', '--judge_base_url', 'https://judge.example/v1', '--judge_api_key', 'sk-judge',
        '--request_timeout', '77', '--datasets', 'hle,tau2_bench', '--output_dir', str(tmp_path / 'out'),
    ]
    monkeypatch.setattr(sys, 'argv', base_argv)
    args = run_eval.parse_args()
    cmd_hle, out_hle = run_eval.build_eval_command(args, 'hle')
    assert out_hle == str(tmp_path / 'out' / 'hle')
    jargs = json.loads(cmd_hle[cmd_hle.index('--judge-model-args') + 1])
    assert jargs['generation_config']['timeout'] == 77

    cmd_tau2, out_tau2 = run_eval.build_eval_command(args, 'tau2_bench', use_cached_tau2=False)
    assert out_tau2 == str(tmp_path / 'out' / 'tau2_bench')
    dargs = json.loads(cmd_tau2[cmd_tau2.index('--dataset-args') + 1])
    assert dargs['tau2_bench']['extra_params']['generation_config']['timeout'] == 77

    # --judge_strategy llm on a non-hle dataset also forwards --judge-model-args.
    monkeypatch.setattr(sys, 'argv', [
        'run_eval.py', '--model_name', 'GLM-5.4', '--base_url', 'https://v.example/v1', '--api_key', 'sk-test',
        '--judge_model', 'gpt-4o', '--judge_base_url', 'https://judge.example/v1', '--judge_api_key', 'sk-judge',
        '--judge_strategy', 'llm', '--datasets', 'aime25',
    ])
    args_llm = run_eval.parse_args()
    cmd_llm, _ = run_eval.build_eval_command(args_llm, 'aime25')
    assert '--judge-model-args' in cmd_llm

    # --use_cache ending in /cache resolves cleanly to its sibling predictions/ parent.
    ds_dir = tmp_path / 'cached_run' / 'aime25'
    (ds_dir / 'predictions').mkdir(parents=True)
    (ds_dir / 'cache').mkdir(parents=True)
    monkeypatch.setattr(sys, 'argv', [
        'run_eval.py', '--model_name', 'GLM-5.4', '--base_url', 'https://v.example/v1', '--api_key', 'sk-test',
        '--datasets', 'aime25', '--use_cache', str(ds_dir / 'cache'),
    ])
    args_cache = run_eval.parse_args()
    cmd_cache, out_cache = run_eval.build_eval_command(args_cache, 'aime25')
    assert out_cache == str(ds_dir) and cmd_cache[cmd_cache.index('--use-cache') + 1] == str(ds_dir)
