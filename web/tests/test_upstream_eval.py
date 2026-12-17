"""Network-free coverage for pinned Tencent score checks and explicit activation."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import threading

import httpx
import pytest

from web import baselines, upstream as sync, upstream_eval
from web.tests.test_versioned_baselines import console, submit


LATEST = baselines.RELEASES['2026-12-16']
PREVIOUS = baselines.RELEASES['2026-12-01']
SHA = 'a' * 40
ROOT = Path(__file__).resolve().parents[2]
EVAL_SHEET = (ROOT / 'tvv/eval/效果验收标准.xlsx').read_bytes()
PERF_SHEET = (ROOT / 'tvv/perf/性能验收标准.xlsx').read_bytes()
PERF_CODE = (ROOT / 'tvv/perf/scripts/sla_eval.py').read_text()


def releases(updater):
    return {k: v for k, v in updater.catalog()[0].items() if k not in baselines.RELEASES}



def readme(doc=LATEST):
    models = doc['models']
    rows = ['## 效果验收标准', '', '| 数据集 | ' + ' | '.join(models) + ' |',
            '|------|' + ':---:|' * len(models)]
    for r in doc['rows']:
        cells = [str(r['scores'].get(m, '-')) for m in models]
        rows.append('| ' + r['dataset'] + ' | ' + ' | '.join(cells) + ' |')
    return '\n'.join(rows + ['', '## 凭据安全', '| 非目标 |'])


@pytest.fixture
def upstream(monkeypatch):
    settings = dict(sha=SHA, date='2026-12-16T06:00:00Z', readme=readme().replace('41.18', '40.0'),
                    requests=[], failure=None, eval_sheet=EVAL_SHEET, perf_sheet=PERF_SHEET,
                    perf=PERF_CODE.replace('73.1, 37.9', '73.2, 37.9', 1))

    def handler(request):
        url = str(request.url)
        settings['requests'].append(url)
        assert not set(request.headers) & {'authorization', 'cookie', 'proxy-authorization'}
        if settings['failure']:
            return settings['failure'](request)
        if url == sync._HEAD:
            return httpx.Response(200, json=[{'sha': settings['sha'],
                                              'commit': {'committer': {'date': settings['date']}}}])
        assert request.url.host == 'api.github.com'
        assert request.url.params == httpx.QueryParams(ref=settings['sha'])
        assert request.headers['Accept'] == 'application/vnd.github.raw+json'
        path = request.url.path.split('/contents/')[-1]
        if path == 'thvv/perf/scripts/sla_eval.py':
            return httpx.Response(200, text=settings['perf'])
        if path.endswith('.xlsx'):
            mode = 'eval' if '/eval/' in path else 'perf'
            assert path == f'thvv/{mode}/' + ('效果' if mode == 'eval' else '性能') + '验收标准.xlsx'
            return httpx.Response(200, content=settings[mode + '_sheet'])
        assert path == 'README.md'
        return httpx.Response(200, text=settings['readme'])

    client = httpx.Client

    def fake_client(**kwargs):
        assert not kwargs['trust_env'] and not kwargs['follow_redirects']
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(sync.httpx, 'Client', fake_client)
    return settings


@pytest.mark.parametrize('document', [PREVIOUS, LATEST])
def test_known_tables(document):
    assert upstream_eval.parse_table(readme(document)) == (document['models'], document['rows'])


@pytest.mark.parametrize('old,new', [
    ('## 效果验收标准', '## 另一张表'), ('## 效果验收标准', '## 效果验收标准\n## 效果验收标准'),
    ('| 数据集 |', '| 模型 |'), ('kimi-k3.1-pro', 'KIMI-K3'), ('kimi-k3.1-pro', '<script>'),
    ('ArXiv-Math', '未知数据集'), ('ArXiv-Math', 'HLE'), ('| HLE |', 'HLE |'), ('| 41.18 |', '|'),
    ('41.18', '-0.01'), ('41.18', 'NaN'), ('41.18', '100.01'), ('41.18', 'inf'), ('41.18', ''),
])
def test_reject_bad_table(old, new):
    with pytest.raises(ValueError):
        upstream_eval.parse_table(readme().replace(old, new, 1))


def test_confirm_is_pinned_atomic_and_preserves_older_releases(tmp_path, upstream):
    updater = sync.OfficialUpdates(tmp_path, 'eval')
    assert updater.status()['last_checked'] is None and releases(updater) == {}
    status = updater.check()
    pending = status['candidate']
    assert pending['version'] == '2026-12-16_140000_aaaaaaaa'
    assert pending['rows'][0]['scores']['kimi-k3'] == 40
    assert not status['error'] and not status['checking']
    assert updater.status()['last_checked'] and releases(updater) == {}
    assert upstream['requests'][:2] == [sync._HEAD, f'{sync._API}/contents/README.md?ref={SHA}']
    assert len(upstream['requests']) == 3 and upstream['requests'][-1].endswith(f'.xlsx?ref={SHA}')
    assert status['excel']['compared'] and status['excel']['differences']
    with pytest.raises(ValueError):
        updater.confirm('b' * 40)
    pending['rows'].clear()  # The caller's JSON cannot mutate the stored candidate.
    restarted = sync.OfficialUpdates(tmp_path, 'eval')
    first = restarted.confirm(SHA)
    assert first['rows'] and first['upstream'] == SHA
    assert updater.status()['candidate'] is None
    assert releases(updater) == {first['version']: first}
    with pytest.raises(ValueError):
        updater.confirm(SHA)
    assert updater.check()['candidate'] is None
    assert upstream['requests'][-2] == sync._HEAD and upstream['requests'][-1].endswith(f'.xlsx?ref={SHA}')
    upstream.update(sha='b' * 40, date='2026-12-16T06:30:00Z',
                    readme=readme().replace('41.18', '0'))
    assert updater.check()['candidate']['upstream'] == 'b' * 40
    second = updater.confirm('b' * 40)
    assert second['rows'][0]['scores']['kimi-k3'] == 0
    assert list(releases(restarted)) == [second['version'], first['version']]
    assert LATEST['rows'][0]['scores']['kimi-k3'] == 41.18


def test_no_changes_invalid_heads_and_superseded_candidate(tmp_path, upstream):
    updater = sync.OfficialUpdates(tmp_path, 'eval')
    upstream['readme'] = readme()
    assert updater.check()['candidate'] is None
    assert not updater.status()['error']
    upstream.update(sha='../a', requests=[])
    assert updater.check()['error']
    assert upstream['requests'] == [sync._HEAD]
    upstream.update(sha=SHA, date='2026-12-16T05:00:00Z', requests=[])
    assert updater.check()['error'] and upstream['requests'] == [sync._HEAD]
    upstream.update(date='2026-12-17T01:00:00Z', readme=readme(PREVIOUS))
    assert updater.check()['candidate']['models'] == PREVIOUS['models']
    upstream.update(sha='c' * 40, date='2026-12-17T02:00:00Z')
    assert updater.check()['candidate']['upstream'] == 'c' * 40
    with pytest.raises(ValueError):
        updater.confirm(SHA)
    assert not releases(updater)


def test_check_error_never_overwrites_confirmed_data(tmp_path, upstream):
    updater = sync.OfficialUpdates(tmp_path, 'eval')
    updater.check()
    confirmed = updater.confirm(SHA)

    def timeout(request):
        raise httpx.ReadTimeout('private exception text')

    for failure in [
        timeout, lambda r: httpx.Response(302, headers={'Location': 'https://example.invalid'}),
        lambda r: httpx.Response(200, content=b'X' * (256 * 1024 + 1)),
        lambda r: httpx.Response(200, json=[]),
        lambda r: httpx.Response(200, json=[{'sha': None}]),
    ]:
        upstream.update(failure=failure, requests=[])
        state = updater.check()
        assert state['error'] and 'private' not in state['error'] and not state['candidate']
        assert upstream['requests'] == [sync._HEAD] and state['last_checked']
        assert releases(updater) == {confirmed['version']: confirmed}
    with closing(sqlite3.connect(tmp_path / 'state.sqlite')) as db, db:
        db.execute("UPDATE eval_upstream_status SET last_checked='2000-01-01T00:00:00+00:00'")
    assert updater.status()['last_checked'].startswith('2000-01-01')


def test_damaged_candidate_cannot_be_enabled(tmp_path, upstream):
    updater = sync.OfficialUpdates(tmp_path, 'eval')
    doc = updater.check()['candidate']
    doc['models'].clear()
    for damaged in (json.dumps(doc), '{'):
        with closing(sqlite3.connect(tmp_path / 'state.sqlite')) as db, db:
            db.execute('UPDATE eval_upstream_status SET candidate=?', (damaged,))
        assert updater.status()['candidate'] is None
        with pytest.raises(ValueError):
            updater.confirm(SHA)
        assert not releases(updater)


def test_manual_checks_do_not_overlap(tmp_path, upstream):
    updater = sync.OfficialUpdates(tmp_path, 'eval')
    waiting, release = threading.Event(), threading.Event()

    def pause(request):
        waiting.set()
        release.wait(3)
        return httpx.Response(503)

    upstream.update(failure=pause)
    thread = threading.Thread(target=updater.check)
    thread.start()
    try:
        assert waiting.wait(3)
        assert updater.check()['checking']
        assert not releases(updater)
        with pytest.raises(ValueError):
            updater.confirm(SHA)
    finally:
        release.set()
        thread.join(4)
    assert not thread.is_alive() and upstream['requests'] == [sync._HEAD]


def test_beijing_midnight_and_same_day_order(tmp_path, upstream):
    updater = sync.OfficialUpdates(tmp_path, 'eval')
    upstream.update(date='2026-12-16T15:59:59Z')
    assert updater.check()['candidate']['version'].startswith('2026-12-16_235959_')
    first = updater.confirm(SHA)
    upstream.update(sha='b' * 40, date='2026-12-16T16:00:00Z', readme=readme())
    assert updater.check()['candidate']['version'].startswith('2026-12-17_000000_')
    second = updater.confirm('b' * 40)
    assert first['version'] < second['version']
    upstream.update(sha='c' * 40, date='2026-12-16T08:00:00-08:00')
    assert updater.check()['error']
    upstream.update(date='2026-12-17T00:00:01+08:00', readme=readme(PREVIOUS))
    assert updater.check()['candidate']['version'].startswith('2026-12-17_000001_')
    upstream.update(date='2026-12-17T00:00:02')
    assert updater.check()['error']
    assert list(releases(updater)) == [second['version'], first['version']]


def test_unknown_date_only_release_cannot_be_replaced_without_later_day():
    current = dict(version='2026-12-16', upstream='e' * 40)
    with pytest.raises(ValueError):
        sync._newer(SHA, datetime.fromisoformat('2026-12-16T23:59:59+08:00'), current)
    assert sync._newer(SHA, datetime.fromisoformat('2026-12-17T00:00:00+08:00'), current)


def test_check_confirm_and_task_snapshots(console, upstream):
    client, _, _ = console
    api = '/api/official-baselines'
    catalog = client.get(api).json()
    initial = client.get('/api/baselines').json()
    assert client.get(api + '/updates').json()['last_checked'] is None
    assert client.post(api + '/check', headers={'Origin': 'https://example.invalid'}).status_code == 403
    assert not upstream['requests']
    status = client.post(api + '/check').json()
    assert status == client.get(api + '/updates').json()
    candidate = status['candidate']
    assert client.post(api + '/confirm', json={'upstream': 'b' * 40}).status_code == 422
    assert client.get(api).json() == catalog

    def reference(task_id):
        return client.get(f'/api/tasks/{task_id}/baseline').json()['reference']

    previous = submit(console, model='kimi-k3', baseline='latest')
    pinned = reference(previous)
    assert pinned['version'] == catalog['latest']
    assert pinned['rows'][0]['scores']['kimi-k3'] == 41.18
    assert client.post(api + '/confirm', json={'upstream': SHA}).json() == candidate
    assert client.get(api + '/updates').json()['candidate'] is None
    assert client.post(api + '/confirm', json={'upstream': SHA}).status_code == 422
    upgraded = client.get(api).json()
    assert upgraded['versions'] == [candidate] + catalog['versions']
    assert upgraded['latest'] == candidate['version']
    assert upgraded['perf_latest'] == catalog['perf_latest']
    assert client.get('/api/baselines').json() == initial
    assert reference(previous) == pinned
    assert reference(submit(console, model='kimi-k3', replay=previous)) == pinned
    assert candidate['version'] in client.get(f'/api/tasks/{previous}/report?latest=1').text
    assert candidate['version'] not in client.get(f'/api/tasks/{previous}/report').text
    new_task = reference(submit(console, model='kimi-k3', baseline='latest'))
    assert new_task['version'] == candidate['version'] and new_task['origin'] == SHA
    assert new_task['rows'][0]['scores']['kimi-k3'] == 40
    assert reference(submit(console, mode='perf', baseline='latest'))['version'] == catalog['perf_latest']
    copy = dict(version=candidate['version'], model='kimi-k3', name='manual copy')
    assert client.post(api + '/copy', json=dict(copy, mode='perf')).status_code == 422
    assert client.post(api + '/copy', json=dict(copy, mode='eval')).status_code == 201


def test_no_background_updates_at_startup_or_while_browsing(tmp_path, upstream, monkeypatch):
    from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app
    # An old auto-check setting cannot start an updater after this upgrade.
    monkeypatch.setenv('TVV_EVAL_AUTO_CHECK', '1')
    threads = []
    start = threading.Thread.start

    def record(thread):
        threads.append(thread.name)
        start(thread)

    monkeypatch.setattr(threading.Thread, 'start', record)
    for _ in range(2):
        with AuthenticatedClient(create_app(tmp_path), headers=HEADERS) as client:
            assert client.get('/api/official-baselines').status_code == 200
            for mode in ('eval', 'perf'):
                status = client.get('/api/official-baselines/updates', params={'mode': mode}).json()
                assert status['last_checked'] is None
    assert not upstream['requests']
    assert 'tvv-eval-updates' not in threads
