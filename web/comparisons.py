"""Transient read-only comparisons. Only server-resolved batch IDs can be loaded."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import baselines, compare_consistency, compare_eval, compare_perf

Mode = Literal['consistency', 'eval', 'perf']
SOURCES = {'consistency': compare_consistency, 'eval': compare_eval, 'perf': compare_perf}
PUBLIC = ('id', 'task_id', 'model', 'provider', 'channel', 'created', 'kind', 'summary',
          'group', 'group_label', 'disabled')


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ids: list[str] = Field(min_length=1)
    revisions: dict[str, str]
    reference: str = ''


def _catalog(store, mode):
    tasks = [t for t in store.all_tasks()
             if t['status'] not in ('running', 'queued') and t['spec']['mode'] == mode]
    index = {}
    for item in SOURCES[mode].catalog(store, tasks):
        key = item['id']
        if not key or key in index:
            raise ValueError('批次标识有冲突，请核对来源')
        # Do not send internal paths, raw reports, task specs or authentication details.
        public = {k: item.get(k) or '' for k in PUBLIC}
        if mode != 'consistency':
            public['is_official'] = item.get('is_official', item.get('kind') == 'official_test')
        if mode == 'consistency':
            public.update(operation=item.get('operation', ''), retest=bool(item.get('retest')))
        public['revision'] = baselines.digest([public, item.get('_revision')])
        index[key] = (item, public)
    return index


def _compare(store, mode, body):
    ids = body.ids
    if len(set(ids)) != len(ids):
        raise ValueError('同一批次只能选择一次')
    if len(ids) < 2:
        if mode == 'consistency':
            raise ValueError('请至少选择两个供应商实测批次')
        raise ValueError('请至少选择两个不同批次，或选择一个批次和一份对照')
    if body.reference and mode != 'consistency' and (mode != 'eval' or body.reference not in ids):
        raise ValueError('对照必须来自本次效果对比')

    index = _catalog(store, mode)
    items = []
    for key in ids:
        if key not in index or body.revisions.get(key) != index[key][1]['revision']:
            raise HTTPException(409, '批次或对照已变化，请重新选择')
        item, public = index[key]
        if public['disabled']:
            raise ValueError(public['disabled'])
        if public['kind'] == 'upstream' and key != body.reference:
            raise ValueError('腾讯上游参考仅可用于效果对照')
        if not public['model'] or (mode == 'consistency' and not public['group']):
            raise ValueError('批次缺少标准模型或厂商套件信息')
        items.append((item, public))
    if len({(p['model'].casefold(), p['group']) for _, p in items}) != 1:
        raise ValueError('请选择同一标准模型和厂商套件的实测批次' if mode == 'consistency' else '请使用同一标准模型')

    source = SOURCES[mode]
    try:
        if mode == 'consistency':
            return compare_consistency.matrix(store, items, index, body.reference, body.revisions)
        return {'rows': [dict(p, data=source.load(store, item)) for item, p in items]}
    except OSError as exc:
        raise HTTPException(409, '批次文件不可用，请重新选择') from exc


def register(app, store):
    @app.get('/api/comparisons/{mode}')
    def catalog(mode: Mode):
        return {'items': [p for _, p in _catalog(store, mode).values()]}

    @app.post('/api/comparisons/{mode}')
    def compare(mode: Mode, body: Selection):
        return _compare(store, mode, body)
