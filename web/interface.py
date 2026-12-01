"""Console adapter for the lightweight native interface runner."""
import importlib.metadata
import json
from pathlib import Path
import sys

from thvv.consistency import VERSION
from thvv.consistency.catalog import DEFAULTS, PROFILES, PROTOCOLS, catalog, plan, signature
from thvv.consistency import suite


def metadata():
    def public(row): return {k:v for k,v in row.items() if k not in ('checks','source_title')}
    return dict(version=VERSION, defaults=DEFAULTS, profiles=PROFILES, protocols=PROTOCOLS,
                catalogs={profile: [public(r) for r in catalog(profile)] for profile in PROFILES})


def readiness():
    version = importlib.metadata.version('httpx')
    fixtures = suite.readiness()
    return dict(ready=sys.version_info >= (3, 11) and version == '0.28.1' and fixtures['ready'], python=sys.version.split()[0], httpx=version, fixtures=fixtures,
                expected_httpx='0.28.1', rules_version=VERSION,
                message='复用网页运行环境；679 个参考条目及内置图片、PDF、长文本素材'+('已就绪' if fixtures['ready'] else '不完整，请恢复用例素材')+'，无需 EvalScope 或 Tokenizer。')


def summary(store, task_id):
    path = store.directory / 'tasks' / task_id / 'artifacts/consistency/summary.json'
    return json.loads(path.read_text()) if path.is_file() else None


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
                  url=task['object']['url'], created=task['created'])}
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
