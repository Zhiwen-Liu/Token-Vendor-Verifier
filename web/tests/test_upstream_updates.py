"""Check the independent eval/perf catalogs against actual workbook and framework fixtures."""
from contextlib import closing
import json
import sqlite3

import httpx
import pytest

from web import baselines, upstream as sync
from web.tests.test_upstream_eval import LATEST, PREVIOUS, PERF_CODE, SHA, readme, upstream
from web.tests.test_versioned_baselines import console, submit


API = '/api/official-baselines'
PERF = '?mode=perf'


def test_two_independent_candidates_and_perf_task_rollback(console, upstream):
    client, store, _ = console
    get = lambda: client.get(API).json()
    initial = get()
    current, earlier = LATEST['version'], PREVIOUS['version']
    local = client.get('/api/perf-baselines').json()
    first = submit(console, mode='perf', model='kimi-k3', baseline='latest')
    first_report = client.get(f'/api/tasks/{first}/report').text
    eval_pending = client.post(API + '/check').json()
    perf = client.post(API + '/check' + PERF).json()
    pending = perf['candidate']
    assert pending['upstream'] == SHA == perf['checked_sha']
    assert '不可直接比较' in perf['excel']['summary']
    assert 'rows' not in pending and 'admission' not in eval_pending['candidate']
    assert pending['admission']['kimi-k3']['le_128k'][0] == 73.2
    assert get() == initial and client.get('/api/perf-baselines').json() == local
    assert client.get(API + '/updates').json() == eval_pending
    assert client.post(API + '/check?mode=invalid').status_code == 422
    confirm = API + '/confirm' + PERF
    activate = API + '/activate' + PERF
    assert client.post(confirm, json=dict(upstream=SHA, current=earlier)).status_code == 422
    assert client.post(confirm, json=dict(upstream=SHA, current=current)).json() == pending
    assert client.post(confirm, json=dict(upstream=SHA, current=current)).status_code == 422
    version = pending['version']
    assert get()['perf_versions'] == [pending] + initial['perf_versions']
    assert get()['perf_latest'] == version and get()['latest'] == current
    assert client.get(API + '/updates').json() == eval_pending
    table = client.get('/api/perf-baselines').json()['admission_table']
    assert table['version'] == version
    assert next(m for m in table['models'] if m['model'] == 'kimi-k3')['bands']['le_128k']['tps_p50'] == 73.2
    coverage = client.post('/api/perf-baselines/coverage', json={
        'model': 'kimi-k3', 'baseline': 'latest', 'options': {'bucket':'32k'}}).json()
    assert version in coverage['label'] and coverage['stages'][0]['ready']
    assert client.get(f'/api/tasks/{first}/report').text == first_report
    second = submit(console, mode='perf', model='kimi-k3', baseline='latest')
    result = client.get(f'/api/tasks/{second}').json()['perf_results'][0]
    assert result['admission']['metrics'][0]['baseline'] == 73.2
    assert client.post(activate, json=dict(version=earlier, current=current)).status_code == 422
    assert client.post(activate, json=dict(version='unknown', current=version)).status_code == 422
    assert client.post(activate, json=dict(version=earlier, current=version)).json() == PREVIOUS
    assert sync.OfficialUpdates(store.directory, 'perf').catalog()[1] == earlier
    # An older default never creates duplicate releases for a known commit.
    assert not client.post(API + '/check' + PERF).json()['candidate']
    assert get()['perf_latest'] == earlier and get()['latest'] == current
    assert version in client.get(f'/api/tasks/{first}/report?latest=1').text
    assert client.get(f'/api/tasks/{first}/report').text == first_report
    assert client.get(f'/api/tasks/{second}/baseline').json()['reference']['version'] == version
    new = submit(console, mode='perf', model='kimi-k3', baseline='latest')
    assert store.task(new)['baseline_ref']['version'] == earlier
    assert client.post(API + '/confirm', json=dict(upstream=SHA, current=current)).json() == eval_pending['candidate']
    assert get()['latest'] == version and get()['perf_latest'] == earlier
    assert client.post(API + '/activate', json=dict(version=current, current=version)).json() == LATEST
    assert get()['latest'] == current
    assert client.post(activate, json=dict(version=version, current=earlier)).json() == pending
    latest = get()
    assert latest['latest'] == current and latest['perf_latest'] == version
    assert latest['versions'][0] != latest['perf_versions'][0]


@pytest.mark.parametrize('mode', ['eval', 'perf'])
def test_excel_only_and_unreadable_workbook_cannot_replace_primary(tmp_path, upstream, mode):
    updater = sync.OfficialUpdates(tmp_path, mode)
    upstream.update(readme=readme(), perf=PERF_CODE)
    before = updater.catalog()
    result = updater.check()
    assert not result['candidate'] and not result['error']
    assert result['excel']['changed'] is None
    if mode == 'eval':
        assert result['excel']['compared'] == 21 and result['excel']['mismatched'] == 11
    assert updater.check()['excel']['changed'] is False
    upstream[mode + '_sheet'] = b'bad xlsx'
    status = updater.check()
    assert status['excel']['changed'] and '无法核对' in status['excel']['summary']
    assert not status['candidate'] and not status['error']
    assert updater.catalog() == before
    with pytest.raises(ValueError):
        updater.confirm(SHA)


def test_failures_distinguish_main_from_optional_excel(tmp_path, upstream, monkeypatch):
    updater = sync.OfficialUpdates(tmp_path, 'perf')
    upstream['perf'] = PERF_CODE.replace('DEFAULT_ADMISSION_RATIO = 0.60', 'DEFAULT_ADMISSION_RATIO = 0.65')
    assert '规则' in updater.check()['error']
    assert not updater.status()['candidate'] and not updater.status()['excel']
    upstream['perf'] = PERF_CODE.replace('73.1, 37.9', '73.2, 37.9', 1)
    original = sync._get

    def block_sheet(client, url, limit, deadline, **kwargs):
        if '.xlsx?ref=' in url:
            raise httpx.ReadTimeout('sensitive')
        return original(client, url, limit, deadline, **kwargs)

    monkeypatch.setattr(sync, '_get', block_sheet)
    result = updater.check()
    assert '下载失败' in result['excel']['summary'] and result['candidate'] and not result['error']
    assert updater.catalog()[1] == LATEST['version']
    confirmed = updater.confirm(SHA)
    upstream['failure'] = lambda _: httpx.Response(503)
    failed = updater.check()
    assert '503' in failed['error'] and not failed['candidate'] and not failed['excel']
    assert updater.catalog()[1] == confirmed['version']


def test_existing_eval_database_is_preserved(tmp_path, upstream):
    version = '2026-12-16_140000_aaaaaaaa'
    doc = dict(version=version, upstream=SHA, committed_at='2026-12-16T14:00:00+08:00',
               rows=LATEST['rows'], models=LATEST['models'])
    with closing(sqlite3.connect(tmp_path / 'state.sqlite')) as db, db:
        db.executescript("""
            CREATE TABLE eval_upstream_docs(version TEXT PRIMARY KEY,sha TEXT UNIQUE NOT NULL,doc TEXT NOT NULL);
            CREATE TABLE eval_upstream_status(id INTEGER PRIMARY KEY,last_checked TEXT,error TEXT,candidate TEXT,digest TEXT);
            INSERT INTO eval_upstream_status VALUES(1,'2026-12-16T14:00:00+08:00','',NULL,NULL);
        """)
        db.execute('INSERT INTO eval_upstream_docs VALUES (?,?,?)', (version, SHA, json.dumps(doc)))
    e = sync.OfficialUpdates(tmp_path, 'eval')
    p = sync.OfficialUpdates(tmp_path, 'perf')
    assert e.catalog()[1] == version and e.catalog()[0][version] == doc
    assert e.status()['last_checked'] and not p.status()['last_checked']
    assert p.catalog()[1] == baselines.LATEST
    assert not upstream['requests']
    e.activate(PREVIOUS['version'], current=version)
    assert e.check()['candidate'] is None
    assert e.catalog()[1] == PREVIOUS['version'] and e.catalog()[0][version] == doc


def test_external_perf_table_stays_unavailable_even_with_local_env(tmp_path, upstream, monkeypatch):
    updater = sync.OfficialUpdates(tmp_path, 'perf')
    previous = updater.catalog()
    upstream['perf'] = """_ADMISSION_TABLES: dict = {}
def _load_admission_tables():
    raise RuntimeError('never run')
_ADMISSION_TABLES = _load_admission_tables()
_ADMISSION_KEYS = tuple(_ADMISSION_TABLES.keys())
"""
    monkeypatch.setenv('ADMISSION_BASELINES', '{"sensitive":{}}')
    result = updater.check()
    assert not result['candidate'] and not result['error']
    assert '从外部加载' in result['notice'] and result['checked_sha'] == SHA
    assert '不可直接比较' in result['excel']['summary']
    assert 'sensitive' not in json.dumps(result)
    assert sync.OfficialUpdates(tmp_path, 'perf').status() == result
    assert updater.catalog() == previous
    with pytest.raises(ValueError):
        updater.confirm(SHA)
    upstream['perf'] = PERF_CODE.replace('73.1, 37.9', '73.2, 37.9', 1)
    status = updater.check()
    assert not status['notice'] and status['candidate']


def test_rate_limit_is_not_a_successful_check(tmp_path, upstream):
    upstream.update(failure=lambda _: httpx.Response(403, headers={'X-RateLimit-Remaining': '0'}))
    updater = sync.OfficialUpdates(tmp_path, 'eval')
    state = updater.check()
    assert not state['candidate'] and not state['notice']
    assert '上限' in state['error']
