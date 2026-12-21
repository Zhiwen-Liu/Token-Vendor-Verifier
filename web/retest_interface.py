"""Recheck supplier B against A's saved exchanges, never a live A endpoint."""

from cryptography.fernet import InvalidToken

from tvv.consistency import VERSION
from tvv.consistency.catalog import normalize
from tvv.consistency.checks import compare
from tvv.consistency.report import LABELS, SEVERITY_SHORT
from . import baselines, compare_consistency, interface_archives as archives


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


def _outcome(cid, row, item, results, direct):
    if not row:
        # Interrupted runs can have recorded an exchange before saving its verdict.
        sides = ('.a', '.b') if direct else ('',)
        partial = any(_read(results / f'{cid}{side}.json').get('evidence') for side in sides)
        detail = '采集已开始，尚无完整结论' if partial else '原任务未执行到此项'
        key = 'inconclusive' if partial else 'not_run'
        severity = None
    else:
        raw = row.get('comparison')
        comparison = compare_consistency._detail(raw if isinstance(raw, dict) else {})
        key = comparison['status']
        severity = comparison.get('severity') if key == 'different' else None
        detail = comparison.get('reason') or ''
        if severity and SEVERITY_SHORT[severity] not in detail:
            detail = ' · '.join(filter(None, (SEVERITY_SHORT[severity], detail)))
    return dict(id=cid, label=item.get('name') or row.get('name') or cid, status=LABELS[key],
                detail=detail, selected=key == 'inconclusive' or severity in ('A', 'B'), disabled_reason='')


def outcomes(store, task):
    """Public, saved outcomes only. A result never depends on current credentials."""
    _, results, _, rows = _report(store, task)
    opts = task['spec']['options']
    definitions = archives._catalog_by_id(opts['profile'])
    return [_outcome(cid, rows.get(cid, {}), definitions.get(cid, {}), results, opts['operation'] == 'direct')
            for cid in task['spec']['case_ids']]


def _vendor(store, task, direct):
    spec = task['spec']
    opts = spec['options']
    target = task.get('target_b' if direct else 'object') or {}
    live = (spec.get('target_b') or {}) if direct else spec
    classification = task.get('archive_classification') or {}
    if (target.get('is_official') or classification.get('source_kind') == 'official'
            or opts.get('sync-archive-source-kind') == 'official' or opts.get('sync-archive-tag') == 'official'):
        raise ValueError('原任务待测平台为模型原厂，仅支持复测供应商')
    if (not target.get('url') or not live.get('model') or not live.get('object_id')
            or live['object_id'] != target.get('id')):
        raise ValueError('原任务缺少供应商测试对象快照，无法复测')
    try:
        keys = store.task(task['id'], private=True)['secrets']
    except InvalidToken:
        raise ValueError('无法读取原任务的供应商凭据') from None
    # A stored empty key is a valid configuration for a keyless endpoint.
    key = keys.get('api_key_b' if direct else 'api_key') if isinstance(keys, dict) else None
    channel = (live if direct else opts).get('channel')
    if not isinstance(key, str) or (channel and not key.strip()):
        raise ValueError('缺少原任务的供应商凭据，无法复测')
    return target, {'api_key': key}


def _reference(task, folder, results, summary, direct):
    spec, obj = task['spec'], task['object']
    opts = spec['options']
    if direct:
        targets = summary.get('targets') or {}
        if ((targets.get('a') or {}).get('id') != obj.get('id')
                or (targets.get('b') or {}).get('id') != task['target_b']['id']):
            raise ValueError('原任务的对照或供应商与接口报告不一致')
        identity = dict(task_id=task['id'], object_id=obj['id'], object_name=obj['name'], url=obj['url'],
                        provider_name=opts['provider-name'], model=spec['model'], created=task['created'])
        if obj.get('is_official'):
            identity['source_kind'] = 'official'
        if opts.get('channel'):
            identity['channel'] = opts['channel']
        if spec.get('standard_model'):
            identity['standard_model'] = spec['standard_model']
        return dict(schema='tvv-interface/v1', rules_version=VERSION, identity=identity,
                    spec={'options': {'profile': opts['profile']}}), {}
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


def _checked_reference(profile, item, row, results, direct, frozen, identity):
    if not item:
        raise ValueError('当前套件已不支持此用例')
    cid = item['id']
    if direct:
        # The pair runner stores A separately; its case ID lives on the enclosing row.
        path = results / (cid + '.a.json')
        a = _read(path) if path.exists() or path.is_symlink() else _read(results / (cid + '.json')).get('platform_a')
        if a:
            a = {'id': cid, **a}
            captured = (row.get('platform_a') or {}).get('captured_at')
            if captured and a.get('captured_at') != captured:
                raise ValueError('平台 A 响应证据与原任务采集记录不一致')
    else:
        a = frozen.get(cid)
    if not a or not a.get('evidence'):
        raise ValueError('缺少原任务的平台 A 响应证据')
    checked = archives.checked_case(profile, item, a)
    if direct and checked['evidence'][0]['request']['model'] != identity['model']:
        raise ValueError('平台 A 响应证据与原任务模型不一致')
    return checked


def _rejudge(profile, item, results, direct, original_b, model, reference):
    """Compare both original responses under today's rules without changing the old report."""
    cid = item['id']
    try:
        saved = _read(results / (cid + ('.b.json' if direct else '.json')))
        if (not original_b.get('captured_at') or saved.get('captured_at') != original_b['captured_at']
                or not archives._entry_sig_matches(original_b, profile, item)):
            raise ValueError('供应商证据与原报告不匹配')
        candidate = archives.checked_case(profile, item, {'id': cid, **saved})
        if candidate['evidence'][0]['request']['model'] != model:
            raise ValueError('供应商请求模型与原任务不一致')
        return compare(candidate, reference), baselines.digest(candidate)
    except (ValueError, TypeError, AttributeError, OverflowError, KeyError, IndexError):
        # A complete reference still allows a B-only retest. A saved legacy
        # verdict cannot stand in for the missing original B evidence.
        return dict(status='inconclusive', reason='原任务的供应商证据缺失或无法核对，可复测供应商'), None


def _plan(store, task, ids=None):
    spec, opts = task['spec'], task['spec']['options']
    op = opts.get('operation')
    if task.get('retest_of') or task['status'] in ('queued', 'running'):
        raise ValueError('请从已结束的原始任务发起复测')
    if op == 'offline_compare':
        raise ValueError('离线对比没有供应商调用配置，无法发起复测')
    if op not in ('compare', 'direct'):
        raise ValueError('单侧采集没有接口对比结论，请使用存档重测')
    direct = op == 'direct'
    target, secrets = _vendor(store, task, direct)
    folder, results, report, rows = _report(store, task)
    if (report.get('operation') != op or report.get('rules_version') not in ('7', VERSION)
            or spec.get('rules_version') != report.get('rules_version') or report.get('spec') != spec):
        raise ValueError('接口报告缺失或原任务的请求规则已变化，无法复测')
    if ids is not None and (not ids or len(ids) != len(set(ids)) or set(ids) - set(spec['case_ids'])):
        raise ValueError('请选择原任务范围内的用例，不可重复选择')
    snapshot, frozen = _reference(task, folder, results, report, direct)
    definitions = archives._catalog_by_id(opts['profile'])
    live = spec['target_b'] if direct else spec
    legacy = report['rules_version'] != VERSION
    selected, choices, digests = [], [], []
    for cid in spec['case_ids']:
        if ids is not None and cid not in ids:
            continue
        item, row = definitions.get(cid, {}), rows.get(cid, {})
        b = row.get('platform_b') if direct else row
        reason = ''
        try:
            checked = _checked_reference(opts['profile'], item, row, results, direct, frozen, snapshot['identity'])
            if not legacy and b and not archives._entry_sig_matches(b, opts['profile'], item):
                raise ValueError('原任务的供应商请求规则与当前用例不一致')
            if ids is None:
                # Any evidence used for the preview must also pin the POST revision.
                digests.append(baselines.digest(checked))
                if legacy and row:
                    comparison, digest = _rejudge(opts['profile'], item, results, direct, b, live['model'], checked)
                    row = {'comparison': comparison}
                    digests.append(digest)
            else:
                selected.append(checked)
                continue
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) and str(exc) else '原始证据格式无效'
            if ids is not None:
                raise ValueError(f"{item.get('name') or cid} 无法复测：{reason}") from None
            if legacy and row:
                row = {'comparison': {'status': 'inconclusive'}}
        choice = _outcome(cid, row, item, results, direct)
        if reason:
            choice.update(selected=False, disabled_reason=reason)
        choices.append(choice)
    if ids is None:
        return choices, baselines.digest([target, snapshot['identity'], digests])

    # Rebuild from a positive list: never carry over sync-archive-* or the A credentials.
    settings = {'operation': 'compare', 'profile': opts['profile'], 'timeout': opts['timeout'],
                'reference': task['id'] if direct else opts['reference'],
                'provider-name': live['provider_name'] if direct else opts['provider-name'],
                'channel': (live if direct else opts).get('channel')}
    subset = normalize(dict(object_id=target['id'], model=live['model'], case_ids=[c['id'] for c in selected],
                            options=settings))
    standard = (live.get('standard_model') or (task.get('archive_classification') or {}).get('standard_model')
                or opts.get('sync-archive-standard-model'))
    if standard:
        subset['standard_model'] = standard
    return dict(spec=subset, object=target, secrets=secrets,
                reference={**snapshot, 'rules_version': VERSION, 'cases': selected})


def review(store, task):
    """Preview options and a fingerprint of the actual target and frozen evidence."""
    return _plan(store, task)


def options(store, task):
    return review(store, task)[0]


def prepare(store, task, ids):
    if not isinstance(ids, list) or not all(isinstance(cid, str) for cid in ids):
        raise ValueError('请选择需要复测的接口用例')
    return _plan(store, task, ids)
