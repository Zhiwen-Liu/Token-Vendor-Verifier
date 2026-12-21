"""Read-only access to historical interface tasks, shared by retests and comparisons."""
from . import interface_archives as archives


def measurement_identity(task):
    """Only use source and model metadata saved at measurement time."""
    spec = task['spec']
    opts = spec['options']
    direct = opts['operation'] == 'direct'
    prefix = 'archive-' if opts['operation'] == 'record' else 'sync-archive-'
    live = spec['target_b'] if direct else spec
    obj = task['target_b'] if direct else task['object']
    dest = opts.get(prefix + 'id')
    kind = opts.get(prefix + 'source-kind')
    model = opts.get(prefix + 'standard-model')
    if 'archive_classification' in task:
        frozen = task['archive_classification']
        if (not dest or frozen.get('id') != dest
                or (kind is not None and kind != frozen.get('source_kind'))
                or (model is not None and model != frozen.get('standard_model'))):
            raise ValueError('目标存档与归类快照不一致')
        kind, model = frozen.get('source_kind'), frozen.get('standard_model')
    if kind == 'official' or opts.get(prefix + 'tag') == 'official' or obj.get('is_official'):
        kind = 'official'
    elif dest or opts.get(prefix + 'name'):
        if kind != 'vendor' or (dest and not isinstance(model, str)):
            kind = ''
    else:
        kind = 'vendor'
    return dict(source_kind=kind, model=live['model'], standard_model=live.get('standard_model') or model or '',
                provider_name=live['provider_name'] if direct else opts.get('provider-name'),
                object_name=obj['name'], channel=(live if direct else opts).get('channel', ''))


def _index(rows):
    by_id = {}
    if not isinstance(rows, list):
        raise ValueError('缺少接口用例清单')
    for row in rows:
        cid = row.get('id') if isinstance(row, dict) else None
        if not isinstance(cid, str) or not archives._CASE_ID_RE.fullmatch(cid) or cid in by_id:
            raise ValueError('接口报告中的用例 ID 无效或重复')
        by_id[cid] = row
    return by_id


def _read(path):
    if path.is_symlink():
        raise ValueError('接口证据路径无效')
    return archives._read_json(path) or {}


def _report(store, task):
    spec = task['spec']
    if spec['mode'] != 'consistency' or not archives._ID_RE.fullmatch(task['id']):
        raise ValueError('请选择原接口对比任务')
    folder = store.directory / 'tasks' / task['id']
    results = archives._task_results_dir(folder)
    if (folder.parent.is_symlink() or folder.is_symlink()
            or results.resolve() != folder.resolve() / results.relative_to(folder)):
        raise ValueError('接口报告路径无效')
    summary = _read(results / 'summary.json')
    rows = _index(summary.get('cases', []))
    ids = spec.get('case_ids') or []
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(cid, str) or not archives._CASE_ID_RE.fullmatch(cid) for cid in ids)
            or len(set(ids)) != len(ids) or rows.keys() - set(ids)):
        raise ValueError('接口报告与原任务用例不一致')
    return folder, results, summary, rows


def frozen_reference(task, folder, results, summary):
    opts = task['spec']['options']
    path = results / 'reference.json'
    snapshot = _read(path if path.exists() or path.is_symlink() else folder / 'reference.json')
    identity = snapshot.get('identity')
    if (not isinstance(identity, dict) or not identity or identity != summary.get('reference')
            or (task.get('reference_identity') and identity != task['reference_identity'])
            or not isinstance(snapshot.get('spec'), dict)
            or not isinstance(snapshot['spec'].get('options'), dict)
            or snapshot['spec']['options'].get('profile') != opts['profile']):
        raise ValueError('原任务参考快照缺失或与当时的对照不一致，无法复测')
    ref = 'archive:' + str(identity['archive_id']) if identity.get('archive_id') else identity.get('task_id')
    if ref != opts['reference']:
        raise ValueError('原任务参考快照与所选来源不一致，无法复测')
    return snapshot, _index(snapshot.get('cases'))
