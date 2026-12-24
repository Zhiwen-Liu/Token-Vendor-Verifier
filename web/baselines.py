"""Versioned read-only upstream references and frozen per-task comparison inputs."""
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import subprocess

from tvv.perf.scripts import sla_eval
from . import engine, __version__
from .baseline_restore import source_scope


RELEASES = {p.stem: json.loads(p.read_text()) for p in sorted(
    Path(__file__).with_name('official').glob('*.json'), reverse=True)}
LATEST = next(iter(RELEASES))
METRICS = ('P50 Rate (t/s)', 'P5 Rate (t/s)', 'P50 TTFT (s)', 'P95 TTFT (s)')
KEYS = ('tps_p50', 'tps_p5', 'ttft_p50', 'ttft_p95')
BANDS = dict(sla_eval._ADMISSION_BANDS)


def git_revision(ref='HEAD'):
    try:
        return subprocess.check_output(['git', 'rev-parse', '--verify', ref], cwd=engine.ROOT,
                                       text=True, stderr=subprocess.DEVNULL, timeout=3).strip()
    except (OSError, subprocess.SubprocessError):
        return 'unknown'


def provenance(spec):
    mode = spec['mode']
    stamps = {'web': __version__, 'commit': git_revision(), 'rules': spec.get('rules_version')}
    if mode != 'consistency':
        root = engine.engine_python().parent.parent
        versions = [p.name.split('-')[1] for p in root.glob('lib/python*/site-packages/evalscope-*.dist-info')]
        stamps['evalscope'] = versions[0] if len(versions) == 1 else 'unknown'
        if mode == 'perf':
            stamps['dataset_tree'] = git_revision('HEAD:tvv/perf/datasets_clean')
            stamps['buckets'] = spec['options'].get('buckets') or spec['options'].get('bucket') or 'default'
            rules = 'tvv/perf/scripts/sla_eval.py'
        else:
            registry, _ = engine.registry()
            stamps['datasets'] = {k: registry[k] for k in spec['datasets']}
            rules = 'tvv/eval/scripts/run_eval.py'
        stamps['rules'] = git_revision('HEAD:' + rules)
    return stamps


def release(version, versions=RELEASES):
    if version not in versions:
        raise ValueError('未找到指定的官方基线版本')
    return versions[version]


def copy_to_custom(store, mode, version, model, name):
    versions, _ = store.updates[mode].catalog()
    doc = release(version, versions)
    target = name.strip()
    if not target:
        raise ValueError('请填写自定义模型名称')
    now = datetime.now(timezone.utc).isoformat()
    origin = 'official:' + version + ':' + model
    if mode == 'eval':
        table = 'baselines'
        data = [(target, r['dataset_id'], r['scores'][model], origin, now)
                for r in doc['rows'] if model in r['scores']]
    else:
        table = 'perf_baselines'
        data = [(target, band, metric, val, origin, now)
                for band, values in doc['admission'].get(model, {}).items()
                for metric, val in zip(METRICS, values)]
    if not data:
        raise ValueError('该版本无此模型的参考值')
    with store.baseline_change(f'复制官方基线 {version} · {model}') as db:
        if db.execute(f'SELECT 1 FROM {table} WHERE model=? COLLATE NOCASE', (target,)).fetchone():
            raise ValueError('该名称已有自定义基线，请使用新名称')
        db.executemany(f'INSERT INTO {table} VALUES(' + ','.join('?' * len(data[0])) + ')', data)
    return {'copied': len(data), 'model': target}


def _prior(store, tid, spec, load_perf):
    task = store.task(tid)
    if task['status'] != 'succeeded' or task['spec']['mode'] != spec['mode']:
        raise ValueError('请选择同一模块已成功的历史任务')
    folder = store.directory / 'tasks' / tid
    rows, perf = [], {}
    if spec['mode'] == 'eval':
        for p in (folder / 'artifacts').glob('**/all_eval_summary.json'):
            for entry in json.loads(p.read_text()).get('results', []):
                if not entry.get('success') or entry.get('score') is None:
                    continue
                value = float(entry['score'])
                if math.isfinite(value):
                    rows.append(dict(dataset_id=entry['dataset'], scores={spec['model']: round(
                        value * 100 if entry['dataset'] != 'msr_vtt' and 0 <= value <= 1 else value,
                        4 if entry['dataset'] == 'msr_vtt' else 2)}))
    else:
        for item in load_perf(folder, task):
            if item.get('Success Requests', 0) > 0 and item.get('stream_percentiles'):
                perf[scenario(item)] = item['stream_percentiles']
    if not rows and not perf:
        raise ValueError('历史任务没有可比较的成功结果')
    return dict(label=f"历史任务 {tid[:8]} · {task['spec']['model']}", rows=rows, perf=perf,
                origin=dict(id=tid, model=task['spec']['model'], created=task['created']))


def scenario(item):
    return f"{item.get('bucket')}·并发{item.get('Concurrency', '?')}"


def _custom(store, spec, model, choice):
    labels = {'custom': '自定义基线', 'measured': '本地实测基线', 'other': '其他参考值'}
    if spec['mode'] != 'eval' and choice != 'custom':
        raise ValueError('效果参考值不能用于性能任务')
    old, perf, rows = [], {}, {}
    if spec['mode'] == 'eval':
        old = store.rows('SELECT * FROM baselines WHERE model=? COLLATE NOCASE', (model,))
        if choice != 'custom':
            old = [r for r in old if source_scope(r['source']) == choice]
        for r in old:
            rows[r['dataset']] = dict(dataset_id=r['dataset'], scores={spec['model']: r['score']})
    else:
        old = store.rows('SELECT * FROM perf_baselines WHERE model=? COLLATE NOCASE', (model,))
        for r in old:
            perf.setdefault(r['scenario'], {})[r['metric']] = r['value']
    if not old:
        raise ValueError('未找到该模型的' + labels[choice])
    return dict(label=labels[choice] + ' · ' + model, rows=list(rows.values()), perf=perf, origin=old)


def select(store, spec, choice, model, load_perf, *, newest=False):
    target = model.strip() or spec['options'].get('admission-model') or spec.get('standard_model') or spec['model']
    versions, default = store.updates[spec['mode']].catalog()
    # Recalculation explicitly asks for the newest release even after a default rollback.
    latest = next(iter(versions)) if newest else default
    if not choice:
        # Older clients omit the selector. Preserve manually added models outside the upstream catalog.
        choice = 'latest'
        if spec['mode'] == 'eval' and not any(target.casefold() == m.casefold() for m in versions[latest]['models']):
            if store.rows('SELECT 1 FROM baselines WHERE model=? COLLATE NOCASE', (target,)):
                choice = 'custom'
    if choice == 'none':
        result = dict(label='不比较', rows=[], perf={})
    elif choice == 'perf_measured':
        from . import perf_measurements
        result = perf_measurements.select(store, spec, target)
        target = result['model_key']
    elif choice in ('custom', 'measured', 'other'):
        result = _custom(store, spec, target, choice)
    elif choice.startswith('task:'):
        result = _prior(store, choice[5:], spec, load_perf)
    else:
        version = latest if choice == 'latest' else choice.removeprefix('official:')
        doc = release(version, versions)
        admission_data = doc.get('admission', {})
        key = next((k for k in admission_data if sla_eval._norm_model_name(k)
                    == sla_eval._norm_model_name(target)), None)
        perf = {k: dict(zip(METRICS, v)) for k, v in admission_data.get(key, {}).items()}
        rows = doc['rows'] if spec['mode'] == 'eval' else []
        result = dict(label=('腾讯上游参考 · ' if spec['mode'] == 'perf' else '官方 · ') + version, version=version, rows=rows, perf=perf,
                      model_key=key, origin=doc['upstream'])
    result.update(choice=choice, model=target, mode=spec['mode'])
    if spec['mode'] == 'perf':
        result['ratio'] = sla_eval.parse_admission_ratio(spec['options'].get('admission-ratio')) or sla_eval.DEFAULT_ADMISSION_RATIO
        result['bands'] = {b: sla_eval.admission_band(b) for b in engine.BUCKETS}
        result['rules'] = 'success=100%, rates=actual/base, ttft=base/actual, all>=ratio'
    return result


def digest(doc):
    return hashlib.sha256(json.dumps(doc, sort_keys=True, allow_nan=False).encode()).hexdigest()


def frozen(store, task):
    if not task.get('baseline_ref'):
        return None
    path = store.directory / 'tasks' / task['id'] / 'baseline.json'
    if not path.is_file():
        raise ValueError('任务基线快照缺失，请改用最新基线重新分析')
    doc = json.loads(path.read_text())
    if digest(doc) != task['baseline_ref']['sha256']:
        raise ValueError('任务基线快照校验失败，请改用最新基线重新分析')
    return doc


def save_snapshot(folder, payload, doc):
    folder.mkdir(parents=True, exist_ok=True)
    payload['baseline_ref'] = {k: doc[k] for k in ('choice', 'label', 'version', 'model') if k in doc}
    payload['baseline_ref']['sha256'] = digest(doc)
    (folder / 'baseline.json').write_text(json.dumps(doc, ensure_ascii=False, allow_nan=False))


def admission(doc, item):
    band = doc['bands'].get(item.get('bucket'))
    values = doc['perf'].get(scenario(item), doc['perf'].get(band, {}))
    if not all(isinstance(values.get(m), (float, int)) and values[m] > 0 for m in METRICS):
        return None
    return dict(model_key=doc.get('model_key') or doc['model'], band=band,
                band_label=BANDS.get(band, ''), kv_pct=sla_eval.kv_design_pct(item.get('bucket')),
                **{k: values[m] for k, m in zip(KEYS, METRICS)})


def admission_metrics(stats, base, ratio_min):
    """Score the four frozen SLA indicators identically in task views and exports."""
    def _eval_high(name: str, measured: float | None, baseline: float, unit: str) -> dict:
        if measured is None or baseline <= 0:
            return {'name': name, 'measured': None, 'baseline': baseline, 'ratio': None, 'unit': unit, 'direction': 'high', 'pass': False}
        ratio = measured / baseline
        return {
            'name': name,
            'measured': round(measured, 2),
            'baseline': baseline,
            'ratio': round(ratio, 4),
            'unit': unit,
            'direction': 'high',
            'pass': ratio + 1e-12 >= ratio_min,
        }

    def _eval_low(name: str, measured: float | None, baseline: float, unit: str) -> dict:
        if measured is None:
            return {'name': name, 'measured': None, 'baseline': baseline, 'ratio': None, 'unit': unit, 'direction': 'low', 'pass': False}
        if measured <= 0:
            return {'name': name, 'measured': round(measured, 4), 'baseline': baseline, 'ratio': 1.0, 'unit': unit, 'direction': 'low', 'pass': True}
        ratio = baseline / measured
        return {
            'name': name,
            'measured': round(measured, 4),
            'baseline': baseline,
            'ratio': round(ratio, 4),
            'unit': unit,
            'direction': 'low',
            'pass': ratio + 1e-12 >= ratio_min,
        }

    return [
        _eval_high('P50 Rate (t/s)', stats.get('rate_p50'), base['tps_p50'], 't/s'),
        _eval_high('P5 Rate (t/s)', stats.get('rate_p5'), base['tps_p5'], 't/s'),
        _eval_low('P50 TTFT (s)', stats.get('ttft_p50'), base['ttft_p50'], 's'),
        _eval_low('P95 TTFT (s)', stats.get('ttft_p95'), base['ttft_p95'], 's'),
    ]
