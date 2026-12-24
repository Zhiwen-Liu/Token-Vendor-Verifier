"""Read-only assessment and export routes. The only setting is dataset tolerance."""
from __future__ import annotations

import json
import re
from typing import Literal
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from . import assessment, assessment_exports, baselines, engine
from .interface_archives import _task_results_dir
from .task_report import _DATASET_LABELS

_FORMATS = {'html': 'text/html', 'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}
Format = Literal['html', 'xlsx']
_SETTING = 'assessment.eval_tolerances'
_STEPS = (2, 2.5, 3, 3.5, 4)


class Changes(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    values: dict[str, float] = Field(max_length=256)


def _tolerances(store):
    saved = store.rows('SELECT value FROM console_settings WHERE key=?', (_SETTING,))
    return json.loads(saved[0]['value']) if saved else {}


def retest_source(store, task, reference_id=''):
    return assessment.retest_source(store, task, _tolerances(store), reference_id)


def _editable():
    # CIDEr and other non-percentage metrics cannot use percentage point tolerances.
    return {ds: _DATASET_LABELS.get(ds, ds) for ds in engine.registry()[0] if ds != 'msr_vtt'}


def _evidence_files(store, sections):
    """Pin detached details without loading entire transcripts into the picker."""
    for mode, item in sections.items():
        if mode == 'perf':
            continue  # Its full published metrics are already in the assessment.
        folders = (assessment_exports._sample_folders(store, item).values() if mode == 'eval'
                   else [assessment._task_dir(store, item['task'])])
        for folder in folders:
            if mode == 'consistency':
                files = [folder / 'reference.json', *_task_results_dir(folder).glob('*.json')]
            else:
                files = (folder / 'artifacts').rglob('per_sample_details.csv')
            for path in sorted(files):
                if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(folder.resolve()):
                    continue
                stat = path.stat()
                yield mode, folder.name, str(path.relative_to(folder)), stat.st_size, stat.st_mtime_ns


def _report(store, target, consistency, evaluation, perf, eval_ref='', perf_ref='',
            eval_retests=True, perf_retests=True):
    picks = {k: v for k, v in [('consistency', consistency), ('eval', evaluation), ('perf', perf)] if v}
    data = assessment.report(store, target, picks, _tolerances(store),
                             references={'eval': eval_ref, 'perf': perf_ref},
                             use_retests={'eval': eval_retests, 'perf': perf_retests})
    # A new *candidate* must not invalidate a pinned choice. Include the chosen
    # reference data, effective rows, configuration and all published evidence.
    pinned = {mode: {key: value for key, value in item.items()
                     if key not in ('references', 'retest_count')}
              for mode, item in data['sections'].items()}
    data['revision'] = baselines.digest([pinned, list(_evidence_files(store, data['sections']))])
    return data


def _response(store, data, fmt, inline, *, task=None):
    if inline and fmt != 'html':
        raise HTTPException(422, '只支持在线预览 HTML')
    name = (task['id'] if task else data['target']['id'])[:12]
    label = '任务报告' if task else '模型质量评估'
    model = data['task']['model'] if task else data['target']['model']
    filename = re.sub(r'[^\w.-]', '_', f'{label}_{model}_{name}')[:110] + '.' + fmt
    safe_tag = re.sub('[^A-Za-z0-9_-]', '', name)
    headers = {'Content-Disposition': ('inline' if inline else 'attachment') +
               f'''; filename="report-{safe_tag}.{fmt}"; filename*=UTF-8''{quote(filename)}'''}
    if fmt == 'html':
        headers['Content-Security-Policy'] = (
            "sandbox allow-scripts allow-downloads allow-modals; default-src 'none'; "
            "style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
        headers['X-Frame-Options'] = 'SAMEORIGIN'
    output = assessment_exports.generate(store, data, task, fmt)
    headers['Content-Length'] = str(output.tell())
    output.seek(0)

    def chunks():
        with output:
            while block := output.read(256 * 1024):
                yield block

    return StreamingResponse(chunks(), media_type=_FORMATS[fmt], headers=headers)


def register(app, store):
    @app.get('/api/eval-tolerances')
    def tolerances():
        saved = _tolerances(store)
        return {'options': _STEPS, 'datasets': [
            {'id': ds, 'name': name, 'value': saved.get(ds, 2)}
            for ds, name in _editable().items()]}

    @app.put('/api/eval-tolerances')
    def update_tolerances(body: Changes):
        known = _editable()
        if any(k not in known or v not in _STEPS for k, v in body.values.items()):
            raise ValueError('数据集无效或容差超出范围。请选择 2 至 4 个百分点，步长 0.5。')
        with store.lock, store.db:
            saved = _tolerances(store)
            saved.update(body.values)
            store.db.execute('INSERT OR REPLACE INTO console_settings(key,value) VALUES(?,?)',
                             (_SETTING, json.dumps(saved)))
        return tolerances()

    @app.get('/api/assessments')
    def catalog():
        return assessment.catalog(store)

    @app.get('/api/assessments/{target}')
    def result(target: str, consistency: str = '', eval: str = '', perf: str = '',
               eval_ref: str = '', perf_ref: str = '', eval_retests: bool = True, perf_retests: bool = True):
        return _report(store, target, consistency, eval, perf, eval_ref, perf_ref, eval_retests, perf_retests)

    @app.get('/api/assessments/{target}/export')
    def model_export(target: str, revision: str, format: Format = 'html', inline: bool = False,
                     consistency: str = '', eval: str = '', perf: str = '',
                     eval_ref: str = '', perf_ref: str = '', eval_retests: bool = True, perf_retests: bool = True):
        data = _report(store, target, consistency, eval, perf, eval_ref, perf_ref, eval_retests, perf_retests)
        if revision != data['revision']:
            raise HTTPException(409, '批次、原厂对照或容差已变化，请刷新评估后再导出')
        return _response(store, data, format, inline)

    @app.get('/api/tasks/{task_id}/export')
    def task_export(task_id: str, format: Format = 'html', inline: bool = False):
        task = store.task(task_id)
        if task['status'] in ('queued', 'running'):
            raise HTTPException(409, '任务结束后可导出完整报告')
        data = assessment.raw(store, task)
        return _response(store, data, format, inline, task=task)
