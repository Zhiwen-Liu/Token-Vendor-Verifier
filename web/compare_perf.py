"""Read published performance metrics without replaying tests or evaluating admission."""
from collections import defaultdict
import json
import math
import re

from . import baselines, engine, perf_measurements, perf_recovery


_LEVELS = (50, 90, 95, 99)
_FILES = ('benchmark_summary.json', 'benchmark_stream_stats.json', 'benchmark_percentile.json')
_BUCKET = re.compile(r'perf-([0-9]+[km])(?:-|$)', re.I)
_PARALLEL = re.compile(r'parallel_([0-9]+)_number_[0-9]+')


def _read(path, cls):
    # Published stage summaries are small. Do not follow links to other runs or
    # load the database, prompt logs or request/response payloads.
    try:
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 256 * 1024:
            data = json.loads(path.read_text(encoding='utf-8'), parse_constant=lambda _: None)
            if isinstance(data, cls):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    return cls()


def _number(value, scale=1):
    if isinstance(value, bool):
        return None
    try:
        n = float(value) * scale
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) and n >= 0 else None


def _count(value):
    n = _number(value)
    if n and n.is_integer() and n < 2**53:
        return int(n)


def _task_stages(store, task, completed):
    tid = task['id']
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', tid):
        return {}
    directory = store.directory / 'tasks' / tid
    root = directory / 'artifacts'
    if directory.is_symlink() or root.is_symlink() or not root.is_dir():
        return {}
    stages = {}
    opts = task['spec'].get('options', {})
    for path in root.rglob('benchmark_summary.json'):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            continue
        doc = _read(path, dict)
        success, total = _count(doc.get('Success Requests')), _count(doc.get('Total Requests'))
        if not success or not total or success > total:
            continue
        parts = path.relative_to(root).parts
        bucket = next((m[1].lower() for part in parts if (m := _BUCKET.match(part))), opts.get('bucket'))
        match = _PARALLEL.fullmatch(path.parent.name)
        parallel = _count(doc.get('Concurrency', match[1] if match else None))
        if (bucket not in engine.BUCKETS or not parallel or (match and parallel != _count(match[1]))
                or (completed is not None and f'{bucket}·并发{parallel}' not in completed)):
            continue
        if (bucket, parallel) in stages:
            raise ValueError(f'{bucket} 并发 {parallel} 有多份结果，无法区分')
        stages[bucket, parallel] = (path.parent, doc)
    return stages


def _saved_stages(rows, completed=None):
    stages = {}
    for row in rows:
        key = row['bucket'], row['parallel']
        if completed is not None and f'{key[0]}·并发{key[1]}' not in completed:
            continue
        if key in stages:
            raise ValueError('同一批次的同一场景有多份实测记录')
        stages[key] = (None, row['metrics'])
    return stages


def _revision(item):
    """Pin file identity without parsing every old percentile table in the picker."""
    inputs = []
    for key, (folder, summary) in sorted(item['_stages'].items()):
        stamps = []
        if folder:
            for name in _FILES:
                try:
                    stat = (folder / name).lstat()
                    stamps.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
                except OSError:
                    stamps.append(None)
        inputs.append((key, stamps if folder else summary))
    inputs.extend(sorted(item.get('_legacy', {}).items()))
    return baselines.digest(inputs)


def catalog(store, tasks):
    """One batch per source task, never per series (series can span tasks)."""
    saved = defaultdict(list)
    for row in perf_measurements.measurements(store):
        if (row['kind'] in ('official_test', 'vendor_test') and row['task_id']
                and row['bucket'] in engine.BUCKETS and row['parallel']):
            saved[row['task_id']].append(row)
    result = []
    for task in tasks:
        tid = task['id']
        imported = saved.pop(tid, [])
        if task['spec']['mode'] != 'perf' or task['status'] not in ('succeeded', 'partial', 'early_stopped'):
            continue
        # A confirmed alias at import time also identifies the raw task. If
        # several interpretations exist, retain the original task's identity.
        identities = {(r['kind'], r['model']) for r in imported}
        kind, standard = next(iter(identities)) if len(identities) == 1 else ('task', '')
        meta = perf_measurements.identity(task, standard)
        provider = task['spec'].get('options', {}).get('provider-name')
        if not provider or provider == 'unknown':
            provider = meta['object_name']
        item = dict(id=tid, task_id=tid, provider=provider, model=meta['model'], channel=meta['channel'],
                    created=meta['created'], kind=kind)
        archived = False
        try:
            limited = task['status'] != 'succeeded' or bool(task.get('perf_stages'))
            completed = perf_measurements._completed(task) if limited else None
            stages = _task_stages(store, task, completed)
            if len({r['series'] for r in imported}) == 1:
                if not stages:
                    # No raw results left. Keep this source's surviving stages.
                    stages = _saved_stages(imported, completed)
                    archived = bool(stages)
                else:
                    # A recovered legacy baseline is only a candidate. Verify
                    # the original reports again at load time before use.
                    item['_legacy'] = {(r['bucket'], r['parallel']): r['metrics'] for r in imported
                                       if r['ready'] and r['model'] == meta['model']}
        except ValueError as exc:
            stages = {}
            item['disabled'] = str(exc)
        if not stages:
            item.setdefault('disabled', '没有完成且有成功请求的压测场景')
        note = ' · 已存基线' if archived else ''
        result.append(dict(item, summary=f'{len(stages)} 个场景{note}', _stages=stages))

    # A saved measurement can survive deletion of its source. The original
    # timestamp is retained; an updated series must not replace a chosen batch.
    for rows in saved.values():
        if len({(r['model'], r['series']) for r in rows}) != 1:
            continue
        try:
            stages = _saved_stages(rows)
        except ValueError:
            continue
        row = rows[0]
        result.append(dict(id='baseline:perf:' + baselines.digest(sorted(r['id'] for r in rows)),
                           task_id='', provider=row.get('provider_name') or row['object_name'], model=row['model'], channel=row['channel'],
                           created=row['created'] or row['updated'], kind=row['kind'],
                           summary=f'{len(stages)} 个场景 · 已存基线', _stages=stages))
    for item in result:
        item['_revision'] = _revision(item)
    return result


def _aligned_stats(stats, success, total):
    if (not isinstance(stats, dict) or not success or not total or success > total
            or _count(stats.get('total')) != total
            or ('success' in stats and _count(stats['success']) != success)
            or ('failed' in stats and _number(stats['failed']) != total - success)):
        return {}
    return stats


def averages(summary, stats=None, *, verified=None):
    """Stage means for task views and comparisons, with TTFT and latency in seconds."""
    success, total = _count(summary.get('Success Requests')), _count(summary.get('Total Requests'))
    stats = _aligned_stats(stats, success, total)
    if not success or not total or success > total:
        # Some archived measurements retained explicit means without counts.
        # Do not publish placeholder zeros from a run with no successful requests.
        summary = verified or {}

    def delay(label, field, summary_scale=1, stream_scale=1):
        # EvalScope saves TTFT, TPOT and ITL in ms. TVV's stream statistics
        # keep all durations in seconds, and can fill gaps in older reports.
        value = _number(summary.get(label), summary_scale)
        return value if value is not None else _number(stats.get(field), stream_scale)

    return {
        'ttft': delay('TTFT (ms)', 'ttft_mean', summary_scale=.001),
        'tpot': delay('TPOT (ms)', 'tpot_mean', stream_scale=1000),
        'itl': delay('ITL (ms)', 'itl_mean', stream_scale=1000),
        'latency': delay('Avg Latency (s)', 'latency_mean'),
        # Only TVV's mean of individual stream rates uses the same population
        # as rate_pXX. Aggregate output throughput has a different denominator.
        'tps': _number(stats.get('rate_mean')),
    }


def _stage(folder, summary, verified, *, include_p5=False):
    stats, percentiles = {}, {}
    success, total = _count(summary.get('Success Requests')), _count(summary.get('Total Requests'))
    if folder:
        stats = _aligned_stats(_read(folder / 'benchmark_stream_stats.json', dict), success, total)
        for row in _read(folder / 'benchmark_percentile.json', list):
            if isinstance(row, dict):
                pct = row.get('Percentiles')
                if isinstance(pct, str):
                    percentiles[pct] = row if pct not in percentiles else {}

    # TVV interpolates at (n - 1) * p. EvalScope selects index int(n * p).
    # Never substitute one estimator for the other within a column. TPOT
    # percentiles are unavailable in TVV's published stream statistics.
    result = {key: {'平均值': value} for key, value in averages(summary, stats, verified=verified).items()}
    if include_p5:
        p5 = _number(stats.get('rate_p5', verified.get('P5 Rate (t/s)')))
        if p5 is not None:
            result['tps']['P5'] = p5
    for p in _LEVELS:
        label = f'P{p}'
        result['tpot'][label] = _number(percentiles.get(f'{p}%', {}).get('TPOT (ms)'))
        result['itl'][label] = _number(stats.get(f'itl_p{p}'), 1000)
        result['latency'][label] = _number(stats.get(f'latency_p{p}'))
        for key, native, metric in (('ttft', 'ttft', 'TTFT (s)'), ('tps', 'rate', 'Rate (t/s)')):
            value = _number(stats.get(f'{native}_p{p}'))
            if value is None:
                value = _number(verified.get(f'{label} {metric}'))
            result[key][label] = value

    # EvalScope's LLM rates share an all-request wall clock. Its embedding
    # Input Throughput uses another denominator. TVV's successful-request
    # wall clock is equivalent only when every request succeeded.
    output = _number(summary.get('Output Throughput (tok/s)'))
    combined = _number(summary.get('Total Throughput (tok/s)'))
    prompt = None
    if output is not None and combined is not None:
        prompt = _number(combined - output)
    elif output is None and combined is None and total and total == success == _count(stats.get('success')):
        output, prompt = _number(stats.get('output_tps')), _number(stats.get('input_tps'))
        if output is not None and prompt is not None:
            combined = _number(output + prompt)
    return dict(result, input=prompt, output=output, total=combined,
                requests=_number(summary.get('Req Throughput (req/s)')),
                success=100 * success / total if success and total else None)


def load(store, item):
    if item.get('disabled'):
        raise ValueError(item['disabled'])
    data = []
    for (bucket, parallel), (folder, summary) in item['_stages'].items():
        verified = summary if folder is None else {}
        saved = item.get('_legacy', {}).get((bucket, parallel))
        if saved and not (folder / 'benchmark_stream_stats.json').exists():
            try:
                # This compares the summary, workbook and dashboard with the
                # saved seven metrics and all four previously confirmed values.
                verified = perf_recovery.recover(store.directory / 'tasks' / item['task_id'],
                                                 f'{bucket}·并发{parallel}', saved)
            except ValueError:
                pass  # Unsupported or inconsistent reports never supply values.
        data.append(dict(bucket=bucket, parallel=parallel, **_stage(folder, summary, verified)))
    if _revision(item) != item['_revision']:
        raise ValueError('压测结果已变化，请重新选择批次')
    return {'stages': data}
