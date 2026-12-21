import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import gzip
import json
import threading

import httpx
import pytest

from tvv.consistency import catalog as cat_mod
from tvv.consistency.catalog import case_signature, catalog, signature
from tvv.consistency.runner import execute, execute_pair
from web import connectivity, engine, interface_archives
from web.app import publish_artifacts
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app
from web.tests.test_interface import transport


def test_prefix_cache_signature_deterministic_and_case_signature_decoupled(monkeypatch):
    rows = catalog('zhipu')
    cache_items = [c for c in rows if c['id'].endswith(('prefix_cache_3k', 'prefix_cache_16k', 'prefix_cache_60k', 'prefix_cache_115k'))]
    assert len(cache_items) >= 4
    s = {'options': {'profile': 'zhipu'}}
    for item in cache_items:
        assert signature(s, item) == signature(s, item)
        assert case_signature(item) == case_signature(item)

    # High-cost flag and token estimates populated cleanly.
    by_id = {c['id']: c for c in rows}
    assert by_id['openai__prefix_cache_60k']['high_cost'] is True
    assert by_id['openai__prefix_cache_115k']['high_cost'] is True
    assert by_id['openai__basic_chat']['high_cost'] is False
    assert by_id['openai__prefix_cache_115k']['est_input_tokens'] > 300_000

    # case_signature stays stable across global VERSION bump, while changing if item overrides change.
    basic = by_id['openai__basic_chat']
    cs_before = case_signature(basic)
    sig_before = signature(s, basic)
    monkeypatch.setattr(cat_mod, 'VERSION', '999-test')
    assert case_signature(basic) == cs_before
    assert signature(s, basic) != sig_before
    mutated = deepcopy(basic)
    mutated.setdefault('overrides', {})['max_tokens'] = 42
    assert case_signature(mutated) != cs_before


def test_archive_record_incremental_skip_safe_upsert_and_recapture(tmp_path, monkeypatch):
    monkeypatch.setattr(connectivity, 'check', lambda *args, **kwargs: {'ready': True, 'elapsed_ms': 5, 'message': 'ok'})
    app = create_app(tmp_path / 'store', run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        store = app.state.store
        obj = client.post('/api/objects', json={
            'name': '智谱官方', 'url': 'http://official.example/v1', 'api_key': 'sk-official-secret-key',
        }).json()

        # 1. Record 1 case into a brand-new archive.
        rec_body = {
            'mode': 'consistency', 'object_id': obj['id'], 'model': 'GLM-5.4',
            'case_ids': ['openai__basic_chat'],
            'options': {
                'operation': 'record', 'profile': 'zhipu', 'provider-name': '智谱官方',
                'archive-name': '智谱官方 · GLM-5.4', 'archive-tag': 'official', 'archive-notes': '首轮基线',
            },
        }
        t1 = client.post('/api/tasks', json=rec_body)
        assert t1.status_code == 201, t1.text
        task1 = t1.json()
        f1 = store.directory / 'tasks' / task1['id']
        asyncio.run(execute(
            task1['spec'], obj['url'], 'sk-official-secret-key', f1 / 'work/consistency/results',
            transport=transport('openai'), redact_keys=('sk-official-secret-key',),
        ))
        publish_artifacts(f1 / 'work', f1 / 'artifacts', {'api_key': 'sk-official-secret-key'})
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task1['id'],))
        sync_res = interface_archives.sync_from_task_if_configured(store, store.task(task1['id']), ['sk-official-secret-key'])
        assert sync_res is not None and sync_res['merged'] == 1
        arc_id = sync_res['archive']['id']

        # Verify archive listing, detail, case evidence, and zero secret leakage.
        arcs = client.get('/api/interface/archives').json()['archives']
        assert len(arcs) == 1 and arcs[0]['valid_count'] == 1 and arcs[0]['tag'] == 'official'
        assert arcs[0]['case_statuses']['openai__basic_chat']['status'] == 'valid'
        case_detail = client.get(f'/api/interface/archives/{arc_id}/cases/openai__basic_chat').json()
        assert 'sk-official-secret-key' not in json.dumps(case_detail)

        # 2. Plan & enqueue incremental record: basic_chat (already valid) + stream_basic (missing) with skip-existing=1.
        inc_body = {
            'mode': 'consistency', 'object_id': obj['id'], 'model': 'GLM-5.4',
            'case_ids': ['openai__basic_chat', 'openai__stream_basic'],
            'options': {
                'operation': 'record', 'profile': 'zhipu', 'provider-name': '智谱官方',
                'archive-id': arc_id, 'skip-existing': '1',
            },
        }
        plan_res = client.post('/api/interface/plan', json=inc_body).json()
        assert plan_res['record_plan']['skip_ids'] == ['openai__basic_chat']
        assert plan_res['record_plan']['run_ids'] == ['openai__stream_basic']

        t2 = client.post('/api/tasks', json=inc_body)
        assert t2.status_code == 201, t2.text
        task2 = t2.json()
        assert task2['spec']['case_ids'] == ['openai__stream_basic']
        assert task2['skipped_from_archive'] == ['openai__basic_chat']
        f2 = store.directory / 'tasks' / task2['id']
        asyncio.run(execute(task2['spec'], obj['url'], '', f2 / 'work/consistency/results', transport=transport('openai')))
        publish_artifacts(f2 / 'work', f2 / 'artifacts', {})
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task2['id'],))
        interface_archives.sync_from_task_if_configured(store, store.task(task2['id']))
        assert client.get(f'/api/interface/archives/{arc_id}').json()['valid_count'] == 2

        # 3. All selected cases already valid + skip-existing=1 -> blocked cleanly (0 wasted requests).
        dup = client.post('/api/tasks', json=inc_body)
        assert dup.status_code == 422 and '无需重复采集' in dup.text

        # 4. Safe upsert: an incomplete 429 capture must NEVER overwrite a valid archived case.
        fail_upsert = interface_archives.upsert_cases(store, arc_id, [{
            'id': 'openai__basic_chat', 'evidence_complete': False, 'reference_usable': False,
            'verdict': 'unknown', 'evidence': [{'status': 429, 'complete': False}],
        }], merge_mode='safe_overwrite')
        assert fail_upsert['merged'] == 0 and fail_upsert['invalid_skipped'] == 1
        assert client.get(f'/api/interface/archives/{arc_id}').json()['case_statuses']['openai__basic_chat']['status'] == 'valid'

        # 5. Single-case recapture creates a force-refresh 1-case record task using archive binding.
        rc = client.post(f'/api/interface/archives/{arc_id}/recapture-case', json={'case_id': 'openai__basic_chat'})
        assert rc.status_code == 201, rc.text
        rc_task = rc.json()
        assert rc_task['spec']['case_ids'] == ['openai__basic_chat']
        assert rc_task['spec']['options']['skip-existing'] == '0'
        assert rc_task['spec']['options']['archive-id'] == arc_id
        store.execute("UPDATE tasks SET status='interrupted' WHERE id=?", (rc_task['id'],))

        # 6. Clone snapshot, rename, delete single case, delete clone.
        cloned = client.post(f'/api/interface/archives/{arc_id}/clone', json={'name': '智谱官方快照', 'tag': 'snapshot'})
        assert cloned.status_code == 201 and cloned.json()['valid_count'] == 2
        clone_id = cloned.json()['id']
        upd = client.patch(f'/api/interface/archives/{clone_id}', json={'name': '智谱快照-v1', 'notes': '留档'})
        assert upd.status_code == 200 and upd.json()['name'] == '智谱快照-v1'
        del_case = client.delete(f'/api/interface/archives/{clone_id}/cases/openai__stream_basic')
        assert del_case.status_code == 200 and del_case.json()['archive']['valid_count'] == 1
        assert client.delete(f'/api/interface/archives/{clone_id}').status_code == 200


def test_compare_archive_option_a_soft_expiry_sync_b_and_from_direct_task(tmp_path, monkeypatch):
    conn_calls = []
    def fake_check(url, model, protocol, key):
        conn_calls.append((url, model, protocol))
        return {'ready': True, 'elapsed_ms': 3, 'message': 'ok'}
    monkeypatch.setattr(connectivity, 'check', fake_check)

    app = create_app(tmp_path / 'store', run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        store = app.state.store
        obj_a = client.post('/api/objects', json={'name': '官方A', 'url': 'http://a.example/v1', 'api_key': 'sk-secret-a-12345'}).json()
        obj_b = client.post('/api/objects', json={'name': '供应商B', 'url': 'http://b.example/v1', 'api_key': 'sk-secret-b-67890'}).json()

        # Run a live direct A/B task first, then import A side into an archive ("历史任务一键存入存档").
        direct_body = {
            'mode': 'consistency', 'object_id': obj_a['id'], 'model': 'GLM-5.4',
            'case_ids': ['openai__basic_chat'],
            'target_b': {'object_id': obj_b['id'], 'model': 'GLM-5.4', 'provider_name': '供应商B'},
            'options': {'operation': 'direct', 'profile': 'zhipu', 'provider-name': '官方A'},
        }
        td = client.post('/api/tasks', json=direct_body).json()
        assert td['status'] == 'queued' and not conn_calls
        app.state.runner.preflight(store.task(td['id'], private=True), threading.Event())
        assert [call[0] for call in conn_calls] == [obj_a['url'], obj_b['url']]
        fd = store.directory / 'tasks' / td['id']
        asyncio.run(execute_pair(
            td['spec'], obj_a, obj_b, ('sk-secret-a-12345', 'sk-secret-b-67890'),
            fd / 'work/consistency/results',
            transports=(transport('openai'), transport('openai')),
            redact_keys=('sk-secret-a-12345', 'sk-secret-b-67890'),
        ))
        publish_artifacts(fd / 'work', fd / 'artifacts', {'a': 'sk-secret-a-12345', 'b': 'sk-secret-b-67890'})
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (td['id'],))

        imp = client.post('/api/interface/archives/from-task', json={
            'task_id': td['id'], 'side': 'a', 'name': '官方A存档', 'tag': 'official',
        })
        assert imp.status_code == 201, imp.text
        arc_a_id = imp.json()['archive']['id']
        assert imp.json()['merged'] == 1

        # Option A: selecting an uncovered case blocks comparison cleanly before calling connectivity.
        conn_calls.clear()
        cmp_missing = {
            'mode': 'consistency', 'object_id': obj_b['id'], 'model': 'GLM-5.4',
            'case_ids': ['openai__basic_chat', 'openai__stream_basic'],
            'options': {'operation': 'compare', 'profile': 'zhipu', 'provider-name': '供应商B', 'reference': f'archive:{arc_a_id}'},
        }
        p_miss = client.post('/api/interface/plan', json=cmp_missing).json()
        assert p_miss['archive_check']['ready'] is False
        assert p_miss['archive_check']['missing_ids'] == ['openai__stream_basic']
        assert client.post('/api/tasks', json=cmp_missing).status_code == 422
        assert conn_calls == []

        # Backdate archive case by 45 days -> soft reminder only, DOES NOT block comparison.
        cpath = store.directory / 'interface-archives' / arc_a_id / 'cases' / 'openai__basic_chat.json'
        old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        cdata = json.loads(cpath.read_text(encoding='utf-8'))
        cdata['captured_at'] = old_ts
        cpath.write_text(json.dumps(cdata, ensure_ascii=False), encoding='utf-8')
        idx_path = store.directory / 'interface-archives' / arc_a_id / 'index.json'
        idx = json.loads(idx_path.read_text(encoding='utf-8'))
        idx['cases']['openai__basic_chat']['captured_at'] = old_ts
        idx_path.write_text(json.dumps(idx, ensure_ascii=False), encoding='utf-8')

        cmp_ok = {
            'mode': 'consistency', 'object_id': obj_b['id'], 'model': 'GLM-5.4',
            'case_ids': ['openai__basic_chat'],
            'options': {
                'operation': 'compare', 'profile': 'zhipu', 'provider-name': '供应商B',
                'reference': f'archive:{arc_a_id}',
                'sync-archive-name': '供应商B常用存档', 'sync-archive-tag': 'platform',
            },
        }
        p_ok = client.post('/api/interface/plan', json=cmp_ok).json()
        assert p_ok['archive_check']['ready'] is True and p_ok['archive_check']['expired_ids'] == ['openai__basic_chat']

        tc = client.post('/api/tasks', json=cmp_ok)
        assert tc.status_code == 201, tc.text
        cmp_task = tc.json()
        assert cmp_task['status'] == 'queued' and not conn_calls
        app.state.runner.preflight(store.task(cmp_task['id'], private=True), threading.Event())
        # Connectivity checked ONLY for Platform B (never Platform A!).
        assert len(conn_calls) == 1 and conn_calls[0][0] == 'http://b.example/v1'
        fc = store.directory / 'tasks' / cmp_task['id']
        ref_snap = json.loads((fc / 'reference.json').read_text(encoding='utf-8'))
        asyncio.run(execute(cmp_task['spec'], obj_b['url'], '', fc / 'work/consistency/results', reference=ref_snap, transport=transport('openai')))
        (fc / 'work/consistency/results/reference.json').write_text(json.dumps(ref_snap, ensure_ascii=False), encoding='utf-8')
        publish_artifacts(fc / 'work', fc / 'artifacts', {})
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (cmp_task['id'],))

        # Auto-sync B into new platform archive ("测试即采集").
        synced = interface_archives.sync_from_task_if_configured(store, store.task(cmp_task['id']))
        assert synced is not None and synced['archive']['name'] == '供应商B常用存档' and synced['merged'] == 1

        # Verify compare HTML report shows archive source & 45-day soft warning, NOT legacy "这是历史任务".
        rep = client.get(f'/api/tasks/{cmp_task["id"]}/interface-report')
        assert rep.status_code == 200
        assert '对比存档基准' in rep.text and '官方A存档' in rep.text and '采于 45 天前' in rep.text
        assert '这是历史任务' not in rep.text


def test_offline_compare_zero_token_and_portable_export_import(tmp_path, monkeypatch):
    monkeypatch.setattr(connectivity, 'check', lambda *args, **kwargs: pytest.fail('offline compare must not check connectivity'))
    app = create_app(tmp_path / 'store', run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        store = app.state.store
        obj = client.post('/api/objects', json={'name': '官方', 'url': 'http://a.example/v1', 'api_key': 'sk-top-secret-xyz'}).json()

        # Build two archives with different behaviors on basic_chat (A passes, B has changed usage/text or identical).
        spec_a = {'mode': 'consistency', 'object_id': obj['id'], 'model': 'GLM-5.4', 'protocols': ['openai'],
                  'case_ids': ['openai__basic_chat', 'openai__stream_basic'],
                  'options': {'operation': 'record', 'profile': 'zhipu', 'timeout': '60', 'provider-name': '官方A'}, 'rules_version': cat_mod.VERSION}
        res_a = tmp_path / 'run_a'
        asyncio.run(execute(spec_a, obj['url'], 'sk-top-secret-xyz', res_a, transport=transport('openai'), redact_keys=('sk-top-secret-xyz',)))
        arc_a = interface_archives.create_archive(store, name='存档A', profile='zhipu', tag='official', model='GLM-5.4', provider_name='官方A')
        cases_a = [json.loads((res_a / f'{cid}.json').read_text(encoding='utf-8')) for cid in spec_a['case_ids']]
        interface_archives.upsert_cases(store, arc_a['id'], cases_a, secrets=['sk-top-secret-xyz'])

        res_b = tmp_path / 'run_b'
        asyncio.run(execute(spec_a, obj['url'], '', res_b, transport=transport('openai', mutate=lambda d: d.pop('usage', None))))
        arc_b = interface_archives.create_archive(store, name='存档B', profile='zhipu', tag='platform', model='GLM-5.4', provider_name='平台B')
        cases_b = [json.loads((res_b / f'{cid}.json').read_text(encoding='utf-8')) for cid in spec_a['case_ids']]
        interface_archives.upsert_cases(store, arc_b['id'], cases_b)

        # 1. Offline compare (0 token, auto intersection) detects real diff on basic_chat (missing usage) & consistency on stream_basic.
        off = client.post('/api/interface/offline-compare', json={
            'source_a': {'type': 'archive', 'id': arc_a['id']},
            'source_b': {'type': 'archive', 'id': arc_b['id']},
        })
        assert off.status_code == 201, off.text
        off_task = off.json()
        assert off_task['status'] == 'succeeded'
        assert off_task['spec']['options']['operation'] == 'offline_compare'
        assert set(off_task['spec']['case_ids']) == {'openai__basic_chat', 'openai__stream_basic'}
        detail = client.get(f'/api/tasks/{off_task["id"]}').json()
        assert detail['interface_results']['counts']['different'] == 1
        assert detail['interface_results']['counts']['consistent'] == 1
        rep = client.get(f'/api/tasks/{off_task["id"]}/interface-report')
        assert rep.status_code == 200 and '离线对比（0 请求）' in rep.text and '存档A' in rep.text and '存档B' in rep.text

        # 2. Export Archive A -> secret-free gzip bundle.
        exp = client.get(f'/api/interface/archives/{arc_a["id"]}/export')
        assert exp.status_code == 200 and 'attachment' in exp.headers['content-disposition']
        raw_json = gzip.decompress(exp.content).decode('utf-8')
        assert 'sk-top-secret-xyz' not in raw_json
        bundle = json.loads(raw_json)
        assert bundle['schema'] == 'tvv-interface-archive/v1' and len(bundle['cases']) == 2

        # 3. Import bundle as new archive & merge only_missing into a partial archive.
        imp_new = client.post('/api/interface/archives/import?name=跨机导入存档&tag=official', content=exp.content)
        assert imp_new.status_code == 201, imp_new.text
        assert imp_new.json()['merged'] == 2 and imp_new.json()['archive']['name'] == '跨机导入存档'

        partial = interface_archives.create_archive(store, name='部分存档', profile='zhipu', tag='platform')
        interface_archives.upsert_cases(store, partial['id'], [cases_a[0]])
        imp_merge = client.post(
            f'/api/interface/archives/import?target_archive_id={partial["id"]}&merge_mode=only_missing',
            content=exp.content,
        )
        assert imp_merge.status_code == 201, imp_merge.text
        assert imp_merge.json()['merged'] == 1 and imp_merge.json()['skipped'] == 1
        assert imp_merge.json()['archive']['valid_count'] == 2


def test_baseline_tabs_match_configuration_and_history_order():
    from html.parser import HTMLParser
    from pathlib import Path

    tabs = {attribute: [] for attribute in ('data-mode', 'data-history-tab', 'data-bl-tab')}
    panels = {}

    class Navigation(HTMLParser):
        def handle_starttag(self, tag, attrs):
            data = dict(attrs)
            for attr, rows in tabs.items():
                if tag == 'button' and attr in data:
                    value = data[attr]
                    rows.append('consistency' if value == 'interface' else value)
            if 'id' in data:
                panels[data['id']] = 'hidden' in data

    root = Path(__file__).resolve().parents[1] / 'static'
    Navigation().feed((root / 'index.html').read_text())
    for values in tabs.values():
        assert values == ['consistency', 'eval', 'perf']
    assert not panels['web-bl-interface-panel']
    assert all(panels[k] for k in ('web-bl-eval-panel', 'web-bl-perf-panel', 'web-bl-rollback-bar'))
    assert 'web-arc-load-error' in panels


def test_archive_page_groups_by_model_and_opens_history_only_on_demand():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / 'static'
    html = (root / 'index.html').read_text()
    panel = html.split('<div id="web-bl-interface-panel">', 1)[1].split('<div id="web-bl-eval-panel"', 1)[0]
    assert 'id="web-arc-model"' in panel and 'id="web-arc-model-options"' in panel
    assert 'id="web-arc-from-task"' in panel and 'id="web-arc-new-record"' in panel
    assert '从历史任务导入' in panel and '复用已有结果 · 0 Token' in panel
    assert '去测试配置实测' in panel and '开始测试后消耗 Token' in panel
    assert '<dialog id="web-arc-history"' in panel and 'id="web-arc-task"' in panel
    assert 'web-arc-history-rows' not in panel and 'type="file"' not in panel and '导入存档包' not in panel
    assert html.index('src="/archives.js"') < html.index('src="/interface.js"')
    assert (root / 'archives.css').is_file()
    script = (root / 'archives.js').read_text()
    assert '原厂 API 存档' in script and '供应商实测存档' in script and '对比原厂' in script


def test_frontend_interface_ui_exports_all_methods_called_by_app_js():
    """Prevent missing exports like interfaceUI.results from breaking task detail rendering."""
    import pathlib, re
    root = pathlib.Path(__file__).resolve().parents[2]
    app_src = (root / 'web/static/app.js').read_text(encoding='utf-8')
    iface_src = (root / 'web/static/interface.js').read_text(encoding='utf-8')
    called = sorted(set(re.findall(r'\binterfaceUI\.([A-Za-z0-9_]+)\b', app_src)))
    assert 'results' in called
    # Extract the final returned object literal from TVVInterface.
    ret_idx = iface_src.rfind('\n  return {')
    assert ret_idx != -1
    ret_block = iface_src[ret_idx:]
    exported = set(re.findall(r'(?:async\s+)?([A-Za-z0-9_]+)\s*(?:\(|[:,])', ret_block))
    missing = [m for m in called if m not in exported]
    assert missing == [], f'TVVInterface missing exported methods called by app.js: {missing}'


def test_selective_case_import_and_added_vs_overwritten_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(connectivity, 'check', lambda *args, **kwargs: {'ready': True, 'elapsed_ms': 4, 'message': 'ok'})
    app = create_app(tmp_path / 'store', run_jobs=False)
    with AuthenticatedClient(app, headers=HEADERS) as client:
        store = app.state.store
        obj_a = client.post('/api/objects', json={'name': '官方A', 'url': 'http://a.example/v1', 'api_key': 'sk-a'}).json()
        obj_b = client.post('/api/objects', json={'name': '平台B', 'url': 'http://b.example/v1', 'api_key': 'sk-b'}).json()
        body = {
            'mode': 'consistency', 'object_id': obj_a['id'], 'model': 'GLM-5.4',
            'case_ids': ['openai__basic_chat', 'openai__stream_basic'],
            'target_b': {'object_id': obj_b['id'], 'model': 'GLM-5.4', 'provider_name': '平台B'},
            'options': {'operation': 'direct', 'profile': 'zhipu', 'provider-name': '官方A'},
        }
        td = client.post('/api/tasks', json=body).json()
        fd = store.directory / 'tasks' / td['id']
        asyncio.run(execute_pair(
            td['spec'], obj_a, obj_b, ('sk-a', 'sk-b'), fd / 'work/consistency/results',
            transports=(transport('openai'), transport('openai')),
        ))
        publish_artifacts(fd / 'work', fd / 'artifacts', {})
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (td['id'],))

        # Empty case_ids must be rejected rather than importing everything.
        empty = client.post('/api/interface/archives/from-task', json={
            'task_id': td['id'], 'side': 'a', 'name': '空选择', 'case_ids': [],
        })
        assert empty.status_code == 422

        # Save ONLY 1 selected case into a brand-new archive.
        r1 = client.post('/api/interface/archives/from-task', json={
            'task_id': td['id'], 'side': 'a', 'name': '精选存档', 'tag': 'official',
            'case_ids': ['openai__basic_chat'],
        })
        assert r1.status_code == 201, r1.text
        d1 = r1.json()
        assert d1['added'] == 1 and d1['overwritten'] == 0 and d1['skipped'] == 0
        arc_id = d1['archive']['id']
        assert d1['archive']['valid_count'] == 1

        # Merge both cases with only_missing -> 1 added, 0 overwritten, 1 skipped.
        r2 = client.post('/api/interface/archives/from-task', json={
            'task_id': td['id'], 'side': 'a', 'archive_id': arc_id,
            'case_ids': ['openai__basic_chat', 'openai__stream_basic'], 'merge_mode': 'only_missing',
        })
        assert r2.status_code == 201, r2.text
        d2 = r2.json()
        assert d2['added'] == 1 and d2['overwritten'] == 0 and d2['skipped'] == 1
        assert d2['archive']['valid_count'] == 2

        # Merge both cases with safe_overwrite -> 0 added, 2 overwritten, 0 skipped.
        r3 = client.post('/api/interface/archives/from-task', json={
            'task_id': td['id'], 'side': 'a', 'archive_id': arc_id,
            'case_ids': ['openai__basic_chat', 'openai__stream_basic'], 'merge_mode': 'safe_overwrite',
        })
        assert r3.status_code == 201, r3.text
        d3 = r3.json()
        assert d3['added'] == 0 and d3['overwritten'] == 2 and d3['skipped'] == 0
