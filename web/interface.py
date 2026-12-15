"""Console adapter for the lightweight native interface runner."""
import importlib.metadata
import json
from pathlib import Path
import sys

from tvv.consistency import VERSION
from tvv.consistency.catalog import ARCHIVE_TAGS, DEFAULTS, DEFAULT_PROFILE, PROFILES, PROTOCOLS, case_signature, catalog, plan, signature
from . import interface_archives


def metadata():
    def public(row): return {k:v for k,v in row.items() if k not in ('checks','source_title')}
    return dict(version=VERSION, default_profile=DEFAULT_PROFILE, defaults=DEFAULTS, profiles=PROFILES, protocols=PROTOCOLS,
                archive_tags=ARCHIVE_TAGS, expiry_days=interface_archives.EXPIRY_DAYS,
                catalogs={profile: [public(r) for r in catalog(profile)] for profile in PROFILES})


def readiness():
    version = importlib.metadata.version('httpx')
    names = ' / '.join(p['name'] for p in PROFILES.values())
    return dict(ready=sys.version_info >= (3, 11) and version == '0.28.1', python=sys.version.split()[0], httpx=version,
                expected_httpx='0.28.1', rules_version=VERSION,
                message=f'复用网页运行环境；内置 {len(PROFILES)} 家厂商套件（{names}），按协议分组，无需 EvalScope、Tokenizer 或外部数据集。')


def summary(store, task_id):
    folder = store.directory / 'tasks' / task_id
    for path in (folder / 'artifacts/consistency/summary.json', folder / 'work/consistency/results/summary.json'):
        if path.is_file():
            try:
                return json.loads(path.read_text())
            except (ValueError, OSError):
                continue
    return None


def references(store):
    rows = []
    for entry in store.rows("SELECT id FROM tasks WHERE status='succeeded' ORDER BY created DESC"):
        task = store.task(entry['id'])
        spec = task['spec']
        if spec['mode'] != 'consistency' or spec['options']['operation'] != 'record': continue
        report = summary(store, task['id'])
        if not report: continue
        usable = [c['id'] for c in report['cases'] if c.get('reference_usable')]
        rows.append(dict(id=task['id'], name=task['object']['name'], model=spec['model'],
                         protocols=spec.get('protocols') or [spec.get('protocol', 'openai')],
                         provider_name=spec['options'].get('provider-name', 'unknown'),
                         profile=spec['options']['profile'], created=task['created'], case_ids=usable,
                         rules_version=report['rules_version']))
    return rows


def reference_snapshot(store, spec, source=None):
    if spec['options']['operation'] != 'compare': return None
    reference_id = spec['options']['reference']
    if reference_id.startswith('archive:'):
        archive_id = reference_id.split(':', 1)[1]
        try:
            return interface_archives.build_reference_snapshot(store, archive_id, spec)
        except Exception as exc:
            # If replaying a comparison whose archive was later deleted, fall back to its pinned snapshot.
            if source:
                original = store.task(source)
                old = original.get('spec', {})
                if old.get('mode') == 'consistency' and old['options'].get('reference') == reference_id:
                    file = store.directory / 'tasks' / source / 'artifacts/consistency/reference.json'
                    if file.is_file():
                        saved = json.loads(file.read_text())
                        if saved['spec']['options']['profile'] != spec['options']['profile']:
                            raise ValueError('参考存档的厂商套件与本次配置不同')
                        by_id = {c['id']: c for c in saved.get('cases', [])}
                        selected = []
                        for item in plan(spec)['cases']:
                            row = by_id.get(item['id'])
                            expected_cs = item.get('case_signature') or case_signature(item)
                            sig_ok = (row.get('case_signature') == expected_cs) if (row and row.get('case_signature')) else (row and row.get('signature') == signature(spec, item))
                            if not row or not row.get('evidence_complete', row.get('reference_usable')) or not sig_ok or not row.get('evidence'):
                                raise ValueError('存档快照缺失、不完整或请求条件已变化，请重新采集：' + item['name'])
                            selected.append(dict(row))
                        return {**saved, 'cases': selected}
            raise exc
    saved = None
    # Replaying a comparison can reuse its pinned snapshot even if the reference task was deleted.
    if source:
        original = store.task(source)
        old = original.get('spec', {})
        if old.get('mode') == 'consistency' and old['options'].get('reference') == reference_id:
            file = store.directory / 'tasks' / source / 'artifacts/consistency/reference.json'
            if file.is_file(): saved = json.loads(file.read_text())
    if saved is None:
        task = store.task(reference_id)
        if task['status'] != 'succeeded' or task['spec']['mode'] != 'consistency' or task['spec']['options']['operation'] != 'record':
            raise ValueError('请选择已完成的原厂参考采集任务')
        saved = summary(store, reference_id)
        if saved is None: raise ValueError('参考记录已不存在，请重新采集')
        saved = {**saved, 'identity': dict(task_id=reference_id, model=task['spec']['model'],
                  object_name=task['object']['name'], provider_name=task['spec']['options'].get('provider-name', 'unknown'),
                  url=task['object']['url'], created=task['created'],
                  **({'channel': task['spec']['options']['channel']} if task['spec']['options'].get('channel') else {}))}
    if saved.get('rules_version') != VERSION:
        raise ValueError('用例请求规则已更新，请重新采集原厂参考；历史任务和证据仍可查看')
    if saved['spec']['options']['profile'] != spec['options']['profile']:
        raise ValueError('参考的原厂模型规则与本次配置不同')
    by_id = {c['id']: c for c in saved['cases']}
    for item in plan(spec)['cases']:
        row = by_id.get(item['id'])
        if not row or not row.get('reference_usable') or row['signature'] != signature(spec, item):
            raise ValueError('参考缺失、不完整或请求条件已变化，请重新采集：' + item['name'])
    # Preserve only the selected immutable evidence and facts, never reference credentials.
    selected = []
    for item in plan(spec)['cases']:
        row = dict(by_id[item['id']])
        if 'evidence' not in row:
            path = store.directory / 'tasks' / reference_id / 'artifacts/consistency' / (item['id'] + '.json')
            if not path.is_file(): raise ValueError('参考原始证据缺失，请重新采集：' + item['name'])
            row['evidence'] = json.loads(path.read_text()).get('evidence', [])
        if not row['evidence']: raise ValueError('参考原始证据缺失，请重新采集：' + item['name'])
        selected.append(row)
    saved = {**saved, 'cases': selected}
    return saved
