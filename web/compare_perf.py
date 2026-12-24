"""Read performance metrics without replaying tests or evaluating admission."""
from collections import defaultdict
import json
import math
import re

from . import baselines, engine, perf_measurements, perf_recovery


_LEVELS = (50, 90, 95, 99)
_FILES = ('benchmark_summary.json', 'benchmark_stream_stats.json', 'benchmark_percentile.json')
_BUCKET = re.compile(r'perf-([0-9]+[km])(?:-|$)', re.I)
_PARALLEL = re.compile(r'parallel_([0-9]+)_number_[0-9]+')


def result_root(directory, task):
    """Only live tasks may read their private stage directory. Reject parent links too."""
    if directory.is_symlink() or directory.parent.is_symlink():
        return None
    if task.get('status') in ('queued', 'running'):
        root = directory
        for component in ('work', 'perf', 'results'):
            root = root / component
            if root.is_symlink():
                return None
        if root.is_dir():
            return root
    root = directory / 'artifacts'
    return root if not root.is_symlink() and root.is_dir() else None


def _read(path, cls):
    # Published stage summaries are small. Do not follow links to other runs or
    # load the database, prompt logs or request/response payloads.
    try:
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= 256 * 1024:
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


def _count(value, *, zero=False):
    n = _number(value)
    if n is not None and (n or zero) and n.is_integer() and n < 2**53:
        return int(n)


def stage_map(rows):
    return {(row['bucket'], _count(row['parallel'])): row for row in rows or ()
            if isinstance(row, dict) and row.get('bucket') in engine.BUCKETS and _count(row.get('parallel'))}


def saved_plan(task):
    return stage_map(task.get('retest_scenes') or (task.get('execution') or {}).get('stages'))


def stage_counts(task, key, folder, summary, event, plan):
    """Prefer the driver's event, then the stage path, then frozen settings.

    Planned load is never evidence of the number actually sent or successful.
    Keep conflicting counts visible but disallow them as completed retests.
    """
    bucket, parallel = key
    path_count = None
    if folder and _PARALLEL.fullmatch(folder.name):
        path_count = _count(folder.name.rsplit('_', 1)[-1])
    planned = _count(event.get('planned')) or path_count or _count(plan.get('number'))
    if planned is None:
        opts = task.get('spec', {}).get('options') or {}
        if opts.get('perf-command') == 'bench-all':
            planned = _count(opts.get('n-' + bucket))
        elif opts.get('bucket') == bucket and _count(opts.get('parallel', parallel)) == parallel:
            planned = _count(opts.get('number'))
    actual = _count(summary.get('Total Requests'), zero=True)
    ok = _count(summary.get('Success Requests'), zero=True)
    sent = _count(event.get('actual'), zero=True)
    success = _count(event.get('success'), zero=True)
    conflict = ((sent is not None and actual is not None and sent != actual)
                or (success is not None and ok is not None and success != ok))
    sent = sent if sent is not None else actual
    success = success if success is not None else ok
    if success is not None and sent is not None and success > sent:
        success, conflict = None, True
    return (dict(planned=planned, sent=sent, success_count=success),
            conflict or (path_count is not None and path_count != planned))


def config(task, bucket=None):
    """Use only saved execution settings. No inference from today's defaults for old runs."""
    spec = task['spec']
    opts = spec.get('options') or {}
    info = task.get('execution') or {}
    buckets = info.get('buckets', {})
    result = {'接口协议': spec.get('protocol', 'openai')}
    for name, key in [('预热请求数', 'warmup'), ('分词器', 'tokenizer')]:
        values = {b: str(c[key]) for b, c in buckets.items() if (not bucket or bucket == b) and c.get(key) not in (None, '')}
        unique = set(values.values())
        result[name] = (next(iter(unique)) if len(unique) == 1 else
                        '、'.join(f'{b.upper()} {v}' for b, v in values.items()) or opts.get(key, '未留存'))
    result['预热 max_tokens'] = str(info.get('warmup_max_tokens', opts.get('warmup-max-tokens', '未留存')))
    result['温度'] = str(info.get('temperature', '未留存'))
    if opts.get('perf-command') == 'bench-all':
        result['档间冷却（秒）'] = info.get('cooldown', opts.get('cooldown', '未留存'))
        result['早停成功率（%）'] = info.get('success', opts.get('success', '未留存'))
    return result


def stage_summaries(directory, task):
    """Use the same scene identity for live views, history and assessment."""
    root = result_root(directory, task)
    if root is None:
        return
    opts = task['spec'].get('options') or {}
    scope = set(task.get('retest_ids') or []) if task.get('retest_of') else None
    for path in root.rglob('benchmark_summary.json'):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            continue
        doc = _read(path, dict)
        if not doc:
            continue
        parts = path.relative_to(root).parts
        bucket = next((m[1].lower() for part in parts if (m := _BUCKET.match(part))), opts.get('bucket'))
        match = _PARALLEL.fullmatch(path.parent.name)
        parallel = _count(doc.get('Concurrency', match[1] if match else None))
        if (bucket not in engine.BUCKETS or not parallel or (match and parallel != _count(match[1]))
                or (scope is not None and f'{bucket}:{parallel}' not in scope)):
            continue
        yield (bucket, parallel), path.parent, doc


def _task_stages(store, task, completed):
    tid = task['id']
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', tid):
        return {}
    stages = {}
    for key, folder, doc in stage_summaries(store.directory / 'tasks' / tid, task):
        success, total = _count(doc.get('Success Requests')), _count(doc.get('Total Requests'))
        if not success or not total or success > total or (completed is not None and key not in completed):
            continue
        if key in stages:
            raise ValueError(f'{key[0]} 并发 {key[1]} 有多份结果，无法区分')
        stages[key] = (folder, doc)
    return stages


def _saved_stages(rows, completed=None):
    stages = {}
    for row in rows:
        key = row['bucket'], row['parallel']
        if completed is not None and key not in completed:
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
    return baselines.digest([inputs, item.get('_config'), item.get('_counts')])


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
        item['is_official'] = kind == 'official_test' or (kind == 'task' and bool((task.get('object') or {}).get('is_official')))
        archived = False
        events, plan = stage_map(task.get('perf_stages')), saved_plan(task)
        try:
            limited = task['status'] != 'succeeded' or bool(task.get('perf_stages'))
            completed = None
            if limited:
                # Older events only carry a state. A summary can still supply
                # the final count, but cannot override explicit zero success.
                completed = {key for key, event in events.items() if event.get('state') == 'completed'
                             and (event.get('success') is None or _count(event['success']))}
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
        item['_config'] = config(task)
        item['_counts'] = {}
        for key, (folder, summary) in stages.items():
            counts, _ = stage_counts(task, key, folder, summary, events.get(key, {}), plan.get(key, {}))
            item['_counts'][f'{key[0]}:{key[1]}'] = counts
        item['_by_bucket'] = {b: config(task, b) for b, _ in stages}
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
    # Preserve explicitly archived measurements without counts. Empty or
    # failed raw runs can have placeholder zeros in *every* metric file.
    if not success or not total or success > total:
        if folder or 'Success Requests' in summary or 'Total Requests' in summary:
            folder, summary, verified = None, {}, {}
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
        counts = item.get('_counts', {}).get(f'{bucket}:{parallel}')
        if counts is None:  # The source task has been deleted.
            counts, _ = stage_counts({}, (bucket, parallel), folder, summary, {}, {})
        values = _stage(folder, summary, verified)
        if counts['sent'] and counts['success_count'] is not None:
            values['success'] = 100 * counts['success_count'] / counts['sent']
        data.append(dict(bucket=bucket, parallel=parallel, config=item.get('_by_bucket', {}).get(bucket, {}),
                         **counts, **values))
    if _revision(item) != item['_revision']:
        raise ValueError('压测结果已变化，请重新选择批次')
    return {'stages': data, 'config': item.get('_config', {})}


def _live_values(task, header, folder, values):
    """Reuse only this exact live stage's already computed, whitelisted DB statistics."""
    if (task.get('status') not in ('queued', 'running') or not folder or not header['success_count']
            or not header['total'] or (folder / 'benchmark_stream_stats.json').exists()):
        return
    db = folder / 'benchmark_data.db'
    if db.is_symlink() or not db.is_file():
        return
    matches = [row for row in task.get('perf_results') or []
               if row.get('bucket') == header['bucket'] and _count(row.get('Concurrency')) == header['parallel']
               and _count(row.get('Total Requests')) == header['total']
               and _count(row.get('Success Requests')) == header['success_count']]
    if len(matches) != 1:
        return
    row = matches[0]
    for key, label, scale in [('ttft', 'TTFT (ms)', .001), ('tpot', 'TPOT (ms)', 1),
                              ('itl', 'ITL (ms)', 1), ('latency', 'Avg Latency (s)', 1),
                              ('tps', '单流 TPS (tok/s)', 1)]:
        if values[key]['平均值'] is None:
            values[key]['平均值'] = _number((row.get('averages') or {}).get(label), scale)
    percentiles = row.get('stream_percentiles')
    if isinstance(percentiles, dict):
        for key, rank, label in [('ttft', 'P50', 'P50 TTFT (s)'), ('ttft', 'P95', 'P95 TTFT (s)'),
                                 ('tps', 'P50', 'P50 Rate (t/s)')]:
            values[key][rank] = _number(percentiles.get(label))


def single(directory, task):
    """Adapt verified task measurements to the same units as the history table."""
    from . import assessment_perf
    try:
        entries = assessment_perf.stages(directory, task)
    except ValueError as error:
        return {'stages': [], 'config': config(task), 'problem': str(error)}
    result = []
    for header, folder, summary in entries:
        success, total = header['success_count'], header['total']
        values = _stage(folder, summary if success else {}, {})
        _live_values(task, header, folder, values)
        if total and success is not None:
            values['success'] = 100 * success / total
        result.append(dict(values, bucket=header['bucket'], parallel=header['parallel'],
                           planned=header['planned'], sent=total, success_count=success,
                           state=header['state'], config=config(task, header['bucket'])))
    return {'config': config(task), 'stages': result}
