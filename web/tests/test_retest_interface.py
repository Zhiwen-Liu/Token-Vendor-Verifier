"""Supplier-only rechecks use the parent task's frozen counterpart and credentials."""
import asyncio
import json
import threading

import pytest

from tvv.consistency import VERSION
from tvv.consistency.runner import execute, execute_pair
from web import connectivity, engine, interface_archives as archives, retest_interface
from web.tests.test_compare_consistency import direct_report, live_report
from web.tests.test_interface import transport
from web.tests.test_review_regressions import BASIC, STREAM, console


def _results(store, task):
    return store.directory / 'tasks' / task['id'] / 'artifacts/consistency'


def _legacy_report(store, task, comparison):
    folder = _results(store, task)
    path = folder / 'summary.json'
    report = json.loads(path.read_text())
    report['rules_version'] = report['spec']['rules_version'] = '7'
    report['cases'][0]['comparison'] = comparison
    path.write_text(json.dumps(report))
    store.task_update(task['id'], spec=report['spec'])
    return store.task(task['id'])


@pytest.mark.parametrize('make_task', [direct_report, live_report])
def test_retest_rejudges_v7_inputs_and_freezes_comparable_before_value(console, make_task):
    client, store = console
    task = _legacy_report(store, make_task(console, {}), dict(status='different', severity='A', reason='旧规则'))
    folder = _results(store, task)
    path = folder / (BASIC + ('.b.json' if make_task is direct_report else '.json'))
    original_b = json.loads(path.read_text())
    # A legacy comparison could penalize the supplier's choice of words.
    ev = original_b['evidence'][0]
    response = json.loads(ev['raw'])
    response['choices'][0]['message']['content'] = 'different wording'
    ev['raw'] = json.dumps(response)
    original_b['facts'] = {'untrusted': {'observed': 'stale'}}
    path.write_text(json.dumps(original_b))
    files = {p: p.read_bytes() for p in folder.glob('*.json')}
    url = f"/api/tasks/{task['id']}/retest"
    preview = client.get(url).json()
    option, = preview['options']
    assert preview['rejudged'] and option['status'] == '一致'
    assert not option['selected'] and not option['disabled_reason']
    assert '旧规则' not in option['detail'] and 'different wording' not in json.dumps(preview)
    assert retest_interface.outcomes(store, task)[0]['status'] == '不一致'
    submitted = client.post(url, json=dict(ids=[BASIC], revision=preview['revision']))
    assert submitted.status_code == 201, submitted.text
    child = submitted.json()
    assert child['spec']['rules_version'] == VERSION
    pinned = json.loads((store.directory / 'tasks' / child['id'] / 'reference.json').read_text())
    assert pinned['rules_version'] == VERSION
    asyncio.run(execute(child['spec'], 'https://example.test/v1', '', _results(store, child),
                        reference=pinned, transport=transport()))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (child['id'],))
    result = client.get(f"/api/tasks/{child['id']}").json()['retest_comparison']
    row, = result['rows']
    assert result['rejudged'] and row['before'] == row['after'] == '一致'
    assert row['change'] == '保持一致'
    assert all(p.read_bytes() == raw for p, raw in files.items())


@pytest.mark.parametrize('damage', ['missing', 'time', 'model', 'incomplete', 'signature'])
def test_v7_candidate_damage_keeps_supplier_retest_available_without_old_verdict(console, damage):
    client, store = console
    task = _legacy_report(store, direct_report(console, {}), dict(status='consistent'))
    url = f"/api/tasks/{task['id']}/retest"
    before = client.get(url).json()
    path = _results(store, task) / (BASIC + '.b.json')
    data = json.loads(path.read_text())
    if damage == 'missing':
        path.unlink()
    else:
        if damage == 'time':
            data['captured_at'] = 'different capture'
        elif damage == 'model':
            data['evidence'][0]['request']['model'] = 'another-model'
        elif damage == 'incomplete':
            data['evidence'][0]['wire_complete'] = False
        else:
            data['case_signature'] = 'other'
        path.write_text(json.dumps(data))
    preview = client.get(url).json()
    option, = preview['options']
    assert option['status'] == '无法验证' and option['selected'] and not option['disabled_reason']
    assert client.post(url, json=dict(ids=[BASIC], revision=before['revision'])).status_code == 409
    submitted = client.post(url, json=dict(ids=[BASIC], revision=preview['revision']))
    assert submitted.status_code == 201, submitted.text
    child = submitted.json()
    source = json.loads((store.directory / 'tasks' / child['id'] / 'retest-source.json').read_text())
    assert source['selection'] == [option] and not child.get('target_b')


def _pair(console):
    client, store = console
    a, b = [client.post('/api/objects', json=dict(name=n, url=f'https://{n}.example/v1',
                api_key=f'secret-for-{n}', is_official=n == 'factory')).json()
            for n in ('factory', 'gateway')]
    response = client.post('/api/tasks', json=dict(
        mode='consistency', object_id=a['id'], model='alpha', case_ids=[BASIC, STREAM],
        target_b=dict(object_id=b['id'], model='alpha-deployment', standard_model='alpha',
                      provider_name='vendor', channel='12'),
        options={'operation': 'direct', 'profile': 'zhipu', 'provider-name': 'factory', 'timeout': '45',
                 'sync-archive-name': '新供应商存档', 'sync-archive-source-kind': 'vendor'}))
    assert response.status_code == 201, response.text
    task = response.json()
    asyncio.run(execute_pair(task['spec'], a, b, ('secret-for-factory', 'secret-for-gateway-12'),
                             _results(store, task), transports=(transport(), transport(mutate=lambda d: d.pop('usage', None)))))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (task['id'],))
    return store.task(task['id'])


def test_v7_retest_detects_real_difference_and_revalidates_wire_changes(console):
    client, store = console
    task = _legacy_report(store, _pair(console), dict(status='consistent'))
    url = f"/api/tasks/{task['id']}/retest"
    before = client.get(url).json()
    first = before['options'][0]
    assert first['status'] == '不一致' and first['selected']
    path = _results(store, task) / (BASIC + '.b.json')
    data = json.loads(path.read_text())
    data['evidence'][0]['raw'] += ' '
    path.write_text(json.dumps(data))
    after = client.get(url).json()
    assert after['options'] == before['options']
    assert client.post(url, json=dict(ids=[BASIC], revision=before['revision'])).status_code == 409


def _submit(client, task, monkeypatch, expected):
    url = f"/api/tasks/{task['id']}/retest"
    calls = []

    def check(*args):
        calls.append(args)
        return {'ready': True}

    monkeypatch.setattr(connectivity, 'check', check)
    preview = client.get(url)
    assert preview.status_code == 200, preview.text
    assert not calls and 'secret-for' not in preview.text and '"evidence"' not in preview.text
    selection = dict(ids=[BASIC], revision=preview.json()['revision'])
    modified = client.post(url, json=dict(selection, model='other'))
    assert modified.status_code == 422 and not calls
    response = client.post(url, json=selection)
    assert response.status_code == 201, response.text
    assert not calls
    assert 'secret-for' not in response.text
    child = response.json()
    client.app.state.runner.preflight(client.app.state.store.task(child['id'], private=True), threading.Event())
    assert calls == [expected]
    assert child['retest_of'] == task['id'] and child['retest_ids'] == [BASIC]
    assert not child.get('target_b') and child['spec']['options']['operation'] == 'compare'
    return child


def test_direct_retests_only_selected_supplier_with_frozen_channel(console, monkeypatch):
    client, store = console
    task = _pair(console)
    # Editing the connection outside the task cannot silently point this retest elsewhere.
    store.execute('UPDATE objects SET url=?,secret=? WHERE id=?', (
        'https://other.example/v1', store.encrypt({'api_key': 'changed'}), task['target_b']['id']))
    files = {p: p.stat().st_mtime_ns for p in store.directory.rglob('*.json')}
    count = store.db.total_changes
    rows = retest_interface.options(store, task)
    assert [r['id'] for r in rows] == [BASIC, STREAM]
    assert rows[0]['status'] == '不一致'
    assert all(set(r) == {'id', 'label', 'status', 'detail', 'selected', 'disabled_reason'} for r in rows)
    assert not any(s in json.dumps(rows) for s in ('evidence', 'secret-for', '.example/'))
    run = retest_interface.prepare(store, task, [BASIC])
    assert store.db.total_changes == count
    assert {p: p.stat().st_mtime_ns for p in store.directory.rglob('*.json')} == files
    assert run['spec']['case_ids'] == [BASIC]
    assert 'target_b' not in run['spec']
    assert run['spec']['options'] == {'operation': 'compare', 'reference': task['id'], 'profile': 'zhipu',
                                      'provider-name': 'vendor', 'channel': '12', 'timeout': '45'}
    assert run['object'] == task['target_b']
    assert run['spec']['model'] == 'alpha-deployment'
    assert run['spec']['standard_model'] == 'alpha'
    assert run['secrets'] == {'api_key': 'secret-for-gateway'}
    assert 'secret-for-factory' not in json.dumps(run)
    assert run['reference']['identity']['object_id'] == task['object']['id']
    assert [c['id'] for c in run['reference']['cases']] == [BASIC]
    child = _submit(client, task, monkeypatch,
                    ('https://gateway.example/v1', 'alpha-deployment', 'openai', 'secret-for-gateway-12'))
    assert store.task(child['id'], private=True)['secrets'] == run['secrets']
    folder = store.directory / 'tasks' / child['id']
    assert json.loads((folder / 'reference.json').read_text()) == run['reference']
    _, env = engine.prepare_run(child, folder / 'work', run['secrets'])
    assert env['TVV_INTERFACE_KEY'] == 'secret-for-gateway-12'
    assert not env['TVV_INTERFACE_KEY_B']
    config = json.loads((folder / 'work/consistency/input.json').read_text())
    assert config['url'] == 'https://gateway.example/v1'
    assert not config['target_b']
    seen = []
    asyncio.run(execute(config['spec'], config['url'], env['TVV_INTERFACE_KEY'], _results(store, child),
                        reference=run['reference'], transport=transport(seen=seen)))
    assert [r['model'] for r in seen] == ['alpha-deployment']
    result, = retest_interface.outcomes(store, child)
    assert result['id'] == BASIC and result['status'] == '一致'
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (child['id'],))
    detail = client.get(f"/api/tasks/{child['id']}").json()
    row, = detail['retest_comparison']['rows']
    assert row['before'] == '不一致' and row['after'] == '一致'
    with pytest.raises(ValueError, match='原始任务'):
        retest_interface.options(store, child)


def test_compare_uses_only_the_pinned_version_and_accepts_explicit_keyless_endpoint(console, monkeypatch):
    client, store = console
    task = live_report(console, {})
    dest = _results(store, task)
    path = dest / 'reference.json'
    snapshot = json.loads(path.read_text())
    archives.delete_archive(store, snapshot['identity']['archive_id'])
    run = retest_interface.prepare(store, task, [BASIC])
    assert run['reference']['identity'] == snapshot['identity']
    assert run['reference']['cases'][0]['evidence'] == snapshot['cases'][0]['evidence']
    assert run['secrets'] == {'api_key': ''}
    child = _submit(client, task, monkeypatch, ('https://alpha.example/v1', 'alpha', 'openai', ''))
    assert child['reference_identity'] == snapshot['identity']
    snapshot['identity']['archive_name'] = '不同来源'
    path.write_text(json.dumps(snapshot))
    with pytest.raises(ValueError, match='参考快照'):
        retest_interface.prepare(store, task, [BASIC])
    path.unlink()
    assert retest_interface.options(store, task)[0]['status'] == '一致'
    (dest.parents[1] / 'reference.json').unlink()
    with pytest.raises(ValueError, match='参考快照'):
        retest_interface.options(store, task)


def test_stale_or_incomplete_evidence_never_triggers_requests(console, monkeypatch):
    client, store = console
    task = _pair(console)
    calls = []
    monkeypatch.setattr(connectivity, 'check', lambda *args: calls.append(args) or {'ready': True})
    url = f"/api/tasks/{task['id']}/retest"
    before = client.get(url).json()
    path = _results(store, task) / (BASIC + '.a.json')
    data = json.loads(path.read_text())
    data['evidence'][0]['raw'] += ' '
    path.write_text(json.dumps(data))
    after = client.get(url).json()
    assert before['options'] == after['options']
    assert client.post(url, json=dict(ids=[BASIC], revision=before['revision'])).status_code == 409
    data['evidence'][0]['wire_complete'] = False
    path.write_text(json.dumps(data))
    disabled = client.get(url).json()
    assert disabled['options'][0]['disabled_reason']
    assert client.post(url, json=dict(ids=[BASIC], revision=disabled['revision'])).status_code == 422
    assert not calls and len(store.all_tasks()) == 1


def test_unrun_case_is_optional_if_reference_is_already_saved(console):
    _, store = console
    task = live_report(console, {})
    dest = _results(store, task)
    path = dest / 'summary.json'
    report = json.loads(path.read_text())
    report.update(cases=[], status='interrupted')
    path.write_text(json.dumps(report))
    task['status'] = 'interrupted'
    (dest / (BASIC + '.json')).unlink()
    row, = retest_interface.options(store, task)
    assert row['status'] == '未执行' and not row['selected'] and not row['disabled_reason']
    assert retest_interface.prepare(store, task, [BASIC])['spec']['case_ids'] == [BASIC]


def test_direct_default_selection_and_unusable_evidence(console):
    _, store = console
    task = _pair(console)
    dest = _results(store, task)
    path = dest / 'summary.json'
    report = json.loads(path.read_text())
    for severity, label in [('A', '严重差异'), ('B', '一般差异'), ('C', '历史 C 级差异')]:
        report['cases'][0]['comparison'] = dict(status='different', severity=severity)
        report['cases'][1]['comparison'] = dict(status='inconclusive')
        path.write_text(json.dumps(report))
        first, second = retest_interface.options(store, task)
        assert first['selected'] == (severity != 'C') and label in first['detail']
        assert second['selected'] and second['status'] == '无法验证'
    assert retest_interface.prepare(store, task, [BASIC])['spec']['case_ids'] == [BASIC]
    for suffix in ('.a.json', '.json'):
        (dest / (STREAM + suffix)).unlink()
    first, second = retest_interface.options(store, task)
    assert not first['disabled_reason'] and not second['selected'] and '平台 A' in second['disabled_reason']
    with pytest.raises(ValueError, match='平台 A'):
        retest_interface.prepare(store, task, [BASIC, STREAM])
    for ids in ([], [BASIC, BASIC], ['not-in-task'], [None]):
        with pytest.raises(ValueError):
            retest_interface.prepare(store, task, ids)


def test_unsupported_or_missing_supplier_credentials(console):
    _, store = console
    task = direct_report(console, {})
    for op, wording in [('record', '单侧采集'), ('offline_compare', '离线对比')]:
        task['spec']['options']['operation'] = op
        with pytest.raises(ValueError, match=wording):
            retest_interface.options(store, task)
    task['spec']['options']['operation'] = 'direct'
    with pytest.raises(ValueError, match='原厂'):
        retest_interface.options(store, dict(task, target_b=dict(task['target_b'], is_official=True)))
    store.execute('UPDATE tasks SET secrets=? WHERE id=?', (store.encrypt({'api_key': 'only-a'}), task['id']))
    with pytest.raises(ValueError, match='供应商凭据'):
        retest_interface.prepare(store, task, [BASIC])
    assert retest_interface.outcomes(store, task)[0]['status'] == '一致'
