"""Preview and restore one part of a joint, pre-change baseline snapshot."""
import hashlib
import json
import math


_NAMES = {'measured': '本地实测基线', 'other': '其他参考值', 'perf': '性能基线',
          'perf_measured': '本地性能实测'}


def source_scope(source):
    return 'measured' if source.partition(':')[0] in ('task', 'official_test', 'vendor_test') else 'other'


def _schema(scope):
    if not isinstance(scope, str) or scope not in _NAMES:
        raise ValueError('请选择有效的基线恢复范围')
    if scope in ('perf', 'perf_measured'):
        return 'perf_baselines', 'perf_data', ('model', 'scenario', 'metric'), 'value'
    return 'baselines', 'eval_data', ('model', 'dataset'), 'score'


def _index(rows, scope):
    """Index on the SQLite primary key. Keep source and time even when the score is unchanged."""
    _, _, keys, metric = _schema(scope)
    result = {}
    protected = set()
    seen = set()
    for row in rows:
        try:
            key = tuple(row[k] for k in keys)
            source, updated, value = row['source'], row['updated'], row[metric]
            valid = (all(isinstance(x, str) for x in (*key, source, updated)) and
                     type(value) in (int, float) and math.isfinite(value))
        except (KeyError, TypeError, OverflowError) as exc:
            raise ValueError('基线快照记录不完整，无法恢复') from exc
        if not valid or key in seen:
            raise ValueError('基线快照存在无效或重复记录，无法恢复')
        seen.add(key)
        if scope == 'perf_measured' and source_scope(source) != 'measured':
            protected.add((key[0].casefold(), *key[1:]))
        elif scope in ('measured', 'other') and source_scope(source) != scope:
            # The reference selector looks up model names without regard to case.
            protected.add((key[0].casefold(), key[1]))
        else:
            result[key] = (float(value), source, updated)
    return result, protected


def _saved(snap, scope):
    _, field, _, _ = _schema(scope)
    try:
        rows = json.loads(snap[field])
    except (TypeError, ValueError) as exc:
        raise ValueError('基线快照内容损坏，无法恢复') from exc
    if not isinstance(rows, list):
        raise ValueError('基线快照格式不正确，无法恢复')
    return _index(rows, scope)[0]


def list_scoped(store, scope):
    # Each snapshot holds the state *before* its operation. The next snapshot
    # (or live table for the newest one) tells us which scopes actually changed.
    table, field, _, _ = _schema(scope)
    history = []
    with store.lock:
        after, _ = _index(store.db.execute(f'SELECT * FROM {table}'), scope)
        prior_data = None
        for snap in store.db.execute(
                f'SELECT id,created_at,label,{field} FROM baseline_snapshots ORDER BY id DESC'):
            if snap[field] == prior_data:
                continue
            prior_data = snap[field]
            before = _saved(snap, scope)
            if before != after:
                history.append(dict(id=snap['id'], created_at=snap['created_at'], label=snap['label'],
                                    scope=scope, count=len(before)))
            after = before
    return history


def _plan(db, scope, snapshot_id):
    table, field, _, _ = _schema(scope)
    if type(snapshot_id) is not int or not 0 < snapshot_id < 2**63:
        raise ValueError('无效的基线快照编号')
    snap = db.execute(f'SELECT id,created_at,label,{field} FROM baseline_snapshots WHERE id=?',
                      (snapshot_id,)).fetchone()
    if not snap:
        raise ValueError('找不到指定的基线快照')
    target = _saved(snap, scope)
    current, protected = _index(db.execute(f'SELECT * FROM {table}'), scope)
    for key in target:
        if protected and (key[0].casefold(), *key[1:]) in protected:
            raise ValueError(f'模型 {key[0]} 的数据集 {key[1]} 已有其他范围的参考值，无法覆盖')

    # Bind the confirmation to the entire selected scope, including unchanged
    # rows. Independent edits in another scope do not invalidate the preview.
    content = [scope, snapshot_id, snap['created_at'], snap['label'],
               sorted(current.items()), sorted(target.items())]
    token = hashlib.sha256(json.dumps(content, allow_nan=False).encode()).hexdigest()
    changes = []
    for key in sorted(current.keys() | target.keys()):
        if current.get(key) == target.get(key):
            continue
        before, old_source, old_time = current.get(key, (None, None, None))
        after, new_source, new_time = target.get(key, (None, None, None))
        change = dict(model=key[0], dataset=' · '.join(key[1:]), before=before, after=after,
                      before_source=old_source, after_source=new_source,
                      before_updated=old_time, after_updated=new_time)
        if scope in ('perf', 'perf_measured'):
            change.update(scenario=key[1], metric=key[2])
        changes.append(change)
    return dict(id=snapshot_id, created_at=snap['created_at'], label=snap['label'], scope=scope,
                before_count=len(current), after_count=len(target), token=token, changes=changes)


def preview(store, scope, snapshot_id):
    with store.lock:
        return _plan(store.db, scope, snapshot_id)


def restore(store, scope, snapshot_id, token):
    table, _, keys, metric = _schema(scope)
    with store.baseline_change(f'{_NAMES[scope]}恢复前自动备份') as db:
        plan = _plan(db, scope, snapshot_id)
        if token != plan['token']:
            raise ValueError('预览已失效，请重新查看恢复范围和变化')
        if not plan['changes']:
            raise ValueError('当前内容与目标快照相同，无需恢复')
        # Never use REPLACE: an unexpected key collision must abort the whole
        # transaction, including its automatic backup.
        where = ' AND '.join(f'{k}=?' for k in keys)
        columns = ','.join((*keys, metric, 'source', 'updated'))
        params = ','.join('?' for _ in range(len(keys) + 3))
        for change in plan['changes']:
            key = tuple(change[k] for k in keys)
            if change['before'] is not None:
                db.execute(f'DELETE FROM {table} WHERE {where}', key)
            if change['after'] is not None:
                db.execute(f'INSERT INTO {table} ({columns}) VALUES ({params})',
                           (*key, change['after'], change['after_source'], change['after_updated']))
    return dict(ok=True, id=snapshot_id, label=plan['label'], scope=scope,
                restored_from=plan['created_at'], count=plan['after_count'])
