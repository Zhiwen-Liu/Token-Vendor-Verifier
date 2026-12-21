"""API and offline runner coverage for supplier-only evaluation retests."""
import json
import sys

import pytest

from web import connectivity, engine
from web.tests.test_assessment_logic import _run, _score
from web.tests.test_compare_eval import _publish
from web.tests.test_versioned_baselines import console


def _url(tid):
    return f'/api/tasks/{tid}/retest'


def _plan(client, tid):
    response = client.get(_url(tid))
    assert response.status_code == 200, response.text
    return response.json()


def _start(client, tid, *ids):
    response = client.post(_url(tid), json=dict(ids=ids, revision=_plan(client, tid)['revision']))
    assert response.status_code == 201, response.text
    return response.json()


def _finish(store, tid, *entries):
    (store.directory / 'tasks' / tid / 'artifacts').mkdir(exist_ok=True)
    _publish(store, tid, *entries)
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))


def test_eval_retest_uses_original_supplier_and_judge_and_runs_whole_datasets(console, monkeypatch):
    client, store, oid = console
    address = '/api/objects/' + oid
    supplier = dict(name='gateway', url='https://gateway.example/v1', api_key='fixture-gateway-token')
    assert client.patch(address, json=supplier).status_code == 200
    options = {'limit': '100', 'batch': '4', 'repeats': '2', 'timeout': '65', 'channel': '12',
               'judge-model': 'fixture-judge', 'judge-url': 'https://judge.example/v1'}
    created = client.post('/api/tasks', json=dict(
        object_id=oid, model='ep-42', standard_model='glm-5.4', mode='eval', provider_name='supplier',
        datasets=['arxivmath', 'gpqa_diamond', 'hle'], options=options, judge_api_key='fixture-judge-token'))
    assert created.status_code == 201, created.text
    tid = created.json()['id']
    root = store.directory / 'tasks' / tid
    parent_results = root / 'artifacts/eval/run_01'
    preds = parent_results / 'hle/predictions'
    preds.mkdir(parents=True)
    (preds / 'retained.jsonl').write_text('{"id":1}\n')
    summary = parent_results / 'all_eval_summary.json'
    summary.write_text(json.dumps(dict(results=[
        _score(.5), _score(.4, 'gpqa_diamond'), _score(.6, 'hle', skipped_count=2)])))
    store.execute("UPDATE tasks SET status='succeeded' WHERE id=?", (tid,))
    parent = store.task(tid, private=True)
    before = summary.read_bytes()
    assert client.get('/api/tasks/' + tid).json()['can_retry_failed']

    # Editing the current object must never redirect this retest or rotate its frozen key.
    edited = dict(name='changed', url='https://changed.example/v1', api_key='fixture-rotated-token')
    assert client.patch(address, json=edited).status_code == 200
    calls = []
    monkeypatch.setattr(connectivity, 'check', lambda *args: calls.append(args) or {'ready': True})
    plan = _plan(client, tid)
    assert plan['channel'] == '12' and plan['config']['请求模型'] == 'ep-42'
    assert [item['id'] for item in plan['options']] == ['arxivmath', 'gpqa_diamond', 'hle']
    ids = ['arxivmath', 'hle']
    selection = dict(ids=list(reversed(ids)), revision=plan['revision'])
    check = client.post(_url(tid) + '/environment', json=selection)
    assert check.status_code == 200, check.text
    assert check.json() == dict(mode='eval', model='', datasets=ids, options={'limit': '100'})
    assert not calls
    res = client.post(_url(tid), json=selection)
    assert res.status_code == 201, res.text
    child = res.json()
    cid = child['id']
    assert child['status'] == 'queued' and not calls
    assert child['object'] == parent['object']
    assert child['spec'] == dict(parent['spec'], datasets=ids, all=False)
    assert child['retest_of'] == tid and child['retest_ids'] == ids
    assert not child.get('retry_of') and not child.get('replay_of')
    assert store.task(cid, private=True)['secrets'] == parent['secrets']
    snapshot = store.directory / 'tasks' / cid / 'retest-source.json'
    public = json.dumps(plan) + check.text + res.text + snapshot.read_text()
    for secret in ('fixture-gateway-token', 'fixture-rotated-token', 'fixture-judge-token'):
        assert secret not in public

    # Keep the real command preparation, retry handling and artifact publication.
    # Replace the evaluation process with an offline writer that checks the final CLI.
    prepare = engine.prepare_run

    def offline(task, workspace, secrets):
        cmd, env = prepare(task, workspace, secrets)
        assert env['API_URL'] == supplier['url'] and env['API_KEY'] == 'fixture-gateway-token-12'
        assert env['JUDGE_API_KEY'] == 'fixture-judge-token'
        for flag, value in (('--datasets', 'arxivmath,hle'), ('--limit', '100'), ('--repeats', '2'),
                            ('--eval_batch_size', '4'), ('--request_timeout', '65')):
            assert cmd[cmd.index(flag) + 1] == value
        payload = json.dumps(dict(results=[_score(.51), _score(.63, 'hle', skipped_count=1)]))
        script = """
import sys
from pathlib import Path
assert '--use_cache' not in sys.argv and not Path('eval/results/_retry_cache').exists()
out = Path('eval/results/run_02')
(out / 'hle/predictions').mkdir(parents=True)
(out / 'hle/predictions/retained.jsonl').write_text('{}')
(out / 'all_eval_summary.json').write_text(sys.argv[1])
"""
        return [sys.executable, '-c', script, payload, *cmd[2:]], env

    monkeypatch.setattr(engine, 'prepare_run', offline)
    client.app.state.runner.run(cid)
    assert calls == [(supplier['url'], 'ep-42', 'openai', 'fixture-gateway-token-12'),
                     (options['judge-url'], 'fixture-judge', 'openai', 'fixture-judge-token')]
    detail = client.get('/api/tasks/' + cid).json()
    assert detail['status'] == 'succeeded', detail.get('error')
    assert [r['id'] for r in detail['retest_comparison']['rows']] == ids
    assert not detail['can_retry_failed']
    assert client.post(f'/api/tasks/{cid}/retry-failed').status_code == 422
    assert store.task(tid, private=True) == parent and summary.read_bytes() == before
    assert (preds / 'retained.jsonl').read_text() == '{"id":1}\n'


def test_eval_retest_rejects_non_supplier_active_task_and_invalid_selection(console, monkeypatch):
    client, store, _ = console
    official = _run(console, official=True)
    assert client.get(_url(official)).status_code == 422
    tid = _run(console)
    plan = _plan(client, tid)
    selection = dict(ids=['arxivmath'], revision=plan['revision'])
    monkeypatch.setattr(connectivity, 'check', lambda *args: pytest.fail('unexpected connectivity check'))
    invalid = [dict(ids=[]), dict(ids=['arxivmath', 'arxivmath']), dict(ids=['gpqa_diamond']),
               dict(ids=['arxivmath', 'unknown']), dict(options={'limit': '1'}),
               dict(object_id=official), dict(model='other'), dict(judge_api_key='forged')]
    for path in (_url(tid), _url(tid) + '/environment'):
        for overrides in invalid:
            assert client.post(path, json=dict(selection, **overrides)).status_code == 422
    store.execute("UPDATE tasks SET status='running' WHERE id=?", (tid,))
    assert client.get(_url(tid)).status_code == 422
    blocked = client.post(_url(tid), json=selection)
    assert blocked.status_code == 422 and '任务结束后才能复测' in blocked.text
    assert len(store.all_tasks()) == 2


def test_eval_retest_stale_plan_blocks_preflight_and_launch(console):
    client, store, _ = console
    official = _run(console, official=True)
    _publish(store, official, _score(.80))
    tid = _run(console)
    _publish(store, tid, _score(.77))
    initial = _plan(client, tid)
    assert initial['options'][0]['selected']
    assert client.put('/api/eval-tolerances', json={'values': {'arxivmath': 3}}).status_code == 200
    updated = _plan(client, tid)
    assert not updated['options'][0]['selected']

    def assert_stale(plan):
        for path in (_url(tid), _url(tid) + '/environment'):
            response = client.post(path, json=dict(ids=['arxivmath'], revision=plan['revision']))
            assert response.status_code == 409, response.text

    assert_stale(initial)
    _publish(store, official, _score(.85))
    assert_stale(updated)
    assert len(store.all_tasks()) == 2


@pytest.mark.parametrize('skipped', [None, 1])
def test_skipped_or_unknown_sample_coverage_cannot_confirm_recovery(console, skipped):
    client, store, _ = console
    _publish(store, _run(console, official=True), _score(.80))
    tid = _run(console)
    _publish(store, tid, _score(.70))
    child = _start(client, tid, 'arxivmath')
    _finish(store, child['id'], _score(.80, skipped_count=skipped))
    detail = client.get('/api/tasks/' + child['id']).json()
    row, = detail['retest_comparison']['rows']
    assert row['change'] == '不可比' and '不可比' in row['after']


def test_eval_retest_comparison_pins_references_and_guards_parent(console):
    client, store, _ = console
    official = _run(console, official=True)
    _publish(store, official, _score(.80), _score(.80, 'gpqa_diamond'))
    tid = _run(console)
    ids = ['arxivmath', 'gpqa_diamond']
    store.task_update(tid, spec=dict(store.task(tid)['spec'], datasets=ids))
    summary = _publish(store, tid, _score(.77), _score(.85, 'gpqa_diamond'))
    original = summary.read_bytes()
    plan = _plan(client, tid)
    assert [r['status'] for r in plan['options'] if r['selected']] == ['低于原厂', '异常偏高']
    child = _start(client, tid, *ids)
    cid = child['id']
    # Later edits to reference measurements and tolerances cannot rewrite the report.
    _publish(store, official, _score(.50), _score(.83, 'gpqa_diamond'))
    assert client.put('/api/eval-tolerances', json={'values': {'gpqa_diamond': 4}}).status_code == 200
    _finish(store, cid, _score(.78), _score(.83, 'gpqa_diamond'))
    parent_path, child_path = '/api/tasks/' + tid, '/api/tasks/' + cid
    detail = client.get(child_path).json()
    comparison = detail['retest_comparison']
    assert comparison['parent_id'] == tid and comparison['mode'] == 'eval'
    low, high = comparison['rows']
    assert low['reference'] == high['reference'] == '80%'
    assert (low['before'], low['after'], low['change']) == ('77% · 低于原厂', '78% · 持平原厂', '已恢复')
    assert '+1.00 pp' in low['detail']
    assert (high['after'], high['change']) == ('83% · 异常偏高', '仍异常')
    assert '-2.00 pp' in high['detail']
    assert not detail['can_retry_failed']
    assert client.get(_url(cid)).status_code == 422
    assert client.post(_url(cid), json=dict(ids=ids, revision=plan['revision'])).status_code == 422
    assert client.delete(parent_path).status_code == 409
    assert summary.read_bytes() == original
    snapshot = store.directory / 'tasks' / cid / 'retest-source.json'
    snapshot.write_text('{}')
    tampered = client.get(child_path).json()
    assert tampered.get('retest_error') and 'retest_comparison' not in tampered
    assert client.delete(child_path).status_code == 200
    assert summary.read_bytes() == original
    assert client.delete(parent_path).status_code == 200
