"""Run fixed cases sequentially and persist evidence after every request."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal
import sys
import uuid

from .catalog import case_signature, plan, signature
from .checks import compare, evaluate
from .wire import capture, continuation
from . import wire


def save(path, value, key=''):
    raw_keys = [key] if isinstance(key, str) else list(key)
    keys = sorted({variant for s in raw_keys if isinstance(s, str) and s
                   for variant in (s, json.dumps(s)[1:-1])}, key=len, reverse=True)
    def clean(item):
        if isinstance(item, str):
            for secret in keys:
                item = item.replace(secret, '[REDACTED]')
            return item
        if isinstance(item, list): return [clean(v) for v in item]
        if isinstance(item, dict): return {k: clean(v) for k, v in item.items()}
        return item
    style = {'separators': (',', ':')} if path.name == 'summary.json' else {'indent': 2}
    raw = json.dumps(clean(value) if keys else value, ensure_ascii=False, allow_nan=False, **style)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(raw, encoding='utf-8')
    temp.replace(path)


async def execute(spec, url, key, output, reference=None, transport=None, anthropic_url=None, redact_keys=()):
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    selected = plan(spec)
    save_keys = [key, *(redact_keys or ())]
    report = dict(schema='tvv-interface/v1', rules_version=spec['rules_version'], spec=spec,
                  created=datetime.now(timezone.utc).isoformat(), operation=spec['options']['operation'],
                  profile=selected['profile'], cases=[], requests_sent=0, planned_requests=selected['requests_max'],
                  status='running', reference=reference.get('identity') if reference else None)
    references = {c['id']: c for c in (reference or {}).get('cases', [])}
    cache = {}
    resolved_anthropic = {'url': (anthropic_url or '').strip() or None}
    def progress():
        save(output / 'progress.json', dict(completed=len(report['cases']), total=len(selected['cases']),
             requests_sent=report['requests_sent'], planned_requests=report['planned_requests'], stage=report.get('current', '整理报告')), save_keys)
    def persist():
        report['counts'] = dict(Counter(c.get('comparison', {}).get('status', c['capture_status']) for c in report['cases']))
        if spec['options']['operation'] == 'compare':
            report['severity_counts'] = {lvl: sum(1 for c in report['cases'] if c.get('comparison', {}).get('severity') == lvl) for lvl in ('A', 'B')}
        save(output / 'summary.json', report, save_keys)
        progress()
    persist()
    try:
        for item in selected['cases']:
            protocol = item['protocol']
            report['current'] = item['name']
            row = dict(id=item['id'], name=item['name'], purpose=item['purpose'], group=item['group'], protocol=protocol,
                       signature=signature(spec, item), case_signature=case_signature(item),
                       evidence=[], verdict='unknown', reference_usable=False)
            cache_key = item.get('request_key', item['id'])
            cached = cache.get(cache_key)
            if cached:
                row['evidence'] = cached['evidence']; row['reused_from'] = cached['id']
            # Reuse the same input for live comparison and retests. Cache probes
            # alone require a separate cold prefix to avoid warming the other side.
            frozen = (references.get(item['id']) or {}).get('evidence')
            nonce = None
            if frozen and item['kind'] != 'prefix_cache_probe':
                nonce = wire.request_nonce(item, frozen[0]['request'])
            body = wire.request_body(spec, item, nonce=nonce or uuid.uuid4().hex[:12])
            for step in range(0 if cached else item['steps']):
                report['requests_sent'] += 1
                progress()
                req_url = (resolved_anthropic['url'] or url) if protocol == 'anthropic' else url
                ev = await capture(req_url, key, protocol, body, int(spec['options']['timeout']), transport)
                if protocol == 'anthropic' and resolved_anthropic['url'] is None and ev.get('status') not in (None, 404) and ev.get('url'):
                    u = wire.urlsplit(ev['url'])
                    resolved_anthropic['url'] = wire.urlunsplit((u.scheme, u.netloc, re.sub(r'/messages$', '', u.path, flags=re.I), u.query, u.fragment))
                row['evidence'].append(ev)
                save(output / (item['id']+'.json'), row, save_keys)
                if step + 1 < item['steps']:
                    try:
                        if not ev['complete'] or not 200 <= (ev['status'] or 0) < 300 or ev['observed'].get('error'):
                            break
                        body = continuation(protocol, body, ev['observed'], kind=item['kind'])
                    except (ValueError, TypeError, KeyError, AttributeError):
                        break
            row.update(evaluate(protocol, item, row['evidence']))
            row['captured_at'] = cached['captured_at'] if cached else datetime.now(timezone.utc).isoformat()
            cache.setdefault(cache_key, dict(id=item['id'], evidence=row['evidence'], captured_at=row['captured_at']))
            if spec['options']['operation'] == 'compare':
                row['comparison'] = compare(row, references.get(item['id']))
            save(output / (item['id']+'.json'), row, save_keys)
            # Evidence remains in per-case files; the summary is compact.
            report['cases'].append({k: v for k, v in row.items() if k != 'evidence'})
            persist()
            state = row.get('comparison', {}).get('status', row['capture_status'])
            print(f"接口用例 {len(report['cases'])}/{len(selected['cases'])}：{item['name']} · {state}", flush=True)
        report['status'] = 'completed'
    except (KeyboardInterrupt, asyncio.CancelledError):
        report['status'] = 'interrupted'
        raise
    except Exception:
        report['status'] = 'failed'
        raise
    finally:
        report.pop('current', None)
        persist()
    return report


async def execute_pair(spec, target_a, target_b, keys, output, transports=(None, None), redact_keys=()):
    """One scenario at a time; the two platforms execute that scenario concurrently."""
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    save_keys = [*keys, *(redact_keys or ())]
    selected = plan(spec)
    second = {**spec, 'model': spec['target_b']['model']}
    targets = dict(
        a={**target_a, 'model': spec['model'], 'provider_name': spec['options']['provider-name'],
           **({'channel': spec['options']['channel']} if spec['options'].get('channel') else {})},
        b={**target_b, 'model': second['model'], 'provider_name': spec['target_b']['provider_name'],
           **({'channel': spec['target_b']['channel']} if spec['target_b'].get('channel') else {})},
    )
    for target in targets.values():
        for name in ('url', 'anthropic_url'):
            if target.get(name):
                target[name] = wire.public_url(target[name])
    report = dict(schema='tvv-interface/v2', rules_version=spec['rules_version'], spec=spec,
                  created=datetime.now(timezone.utc).isoformat(), operation='direct', profile=selected['profile'],
                  targets=targets, cases=[], requests_sent=0, planned_requests=selected['requests_max'], status='running')
    cache = {'a':{},'b':{}}
    resolved_anthropic = {'a': (target_a.get('anthropic_url') or '').strip() or None,
                          'b': (target_b.get('anthropic_url') or '').strip() or None}
    def compact(row):
        return {**row, **{side: {k: v for k, v in row[side].items() if k != 'evidence'} for side in ('platform_a', 'platform_b')}}
    def progress():
        save(output/'progress.json', dict(completed=sum(c.get('finished', False) for c in report['cases']), total=len(selected['cases']),
             requests_sent=report['requests_sent'], planned_requests=report['planned_requests'], stage=report.get('current', '整理报告')), save_keys)
    def persist():
        report['counts'] = dict(Counter(c['comparison']['status'] for c in report['cases']))
        report['severity_counts'] = {lvl: sum(1 for c in report['cases'] if c.get('comparison', {}).get('severity') == lvl) for lvl in ('A', 'B')}
        save(output/'summary.json', {**report, 'cases': [compact(c) for c in report['cases']]}, save_keys)
        progress()
    async def side_run(item, side, side_spec, target, key, transport, row, nonce):
        cache_key = item.get('request_key', item['id'])
        cached = cache[side].get(cache_key)
        if cached:
            row['evidence'] = cached['evidence']; row['reused_from'] = cached['id']
            row['captured_at'] = cached['captured_at']
            row.update(evaluate(item['protocol'],item,row['evidence']))
            save(output/(item['id']+'.'+side+'.json'),row,save_keys)
            return
        body = wire.request_body(side_spec, item, nonce=nonce)
        try:
            for step in range(item['steps']):
                report['requests_sent'] += 1
                progress()
                req_url = (resolved_anthropic[side] or target['url']) if item['protocol'] == 'anthropic' else target['url']
                ev = await capture(req_url, key, item['protocol'], body, int(spec['options']['timeout']), transport)
                if item['protocol'] == 'anthropic' and resolved_anthropic[side] is None and ev.get('status') not in (None, 404) and ev.get('url'):
                    u = wire.urlsplit(ev['url'])
                    resolved_anthropic[side] = wire.urlunsplit((u.scheme, u.netloc, re.sub(r'/messages$', '', u.path, flags=re.I), u.query, u.fragment))
                row['evidence'].append(ev)
                save(output/(item['id']+'.'+side+'.json'), row, save_keys)
                if step + 1 < item['steps']:
                    if not ev['complete'] or not 200 <= (ev['status'] or 0) < 300 or ev['observed'].get('error'): break
                    try: body = continuation(item['protocol'], body, ev['observed'], kind=item['kind'])
                    except (ValueError, TypeError, KeyError, AttributeError) as exc:
                        row['continuation_note']=str(exc); break
            row.update(evaluate(item['protocol'], item, row['evidence']))
            row['captured_at'] = datetime.now(timezone.utc).isoformat()
            cache[side][cache_key] = dict(id=item['id'], evidence=row['evidence'], captured_at=row['captured_at'])
        finally:
            save(output/(item['id']+'.'+side+'.json'), row, save_keys)
    persist()
    try:
        for item in selected['cases']:
            report['current'] = item['name']
            def side_row():
                return dict(signature=signature(spec, item), case_signature=case_signature(item),
                            evidence=[], checks=[], facts={}, verdict='unknown',
                            reference_usable=False, evidence_complete=False, reason='尚未完成采集')
            row = {**{k: item[k] for k in ('id', 'name', 'purpose', 'group', 'protocol')},
                   'platform_a': side_row(), 'platform_b': side_row(), 'finished': False,
                   'comparison': dict(status='inconclusive', reason='正在采集两侧证据', differences=[])}
            for field in ('source_id','source_row','source_profile','source_title','notes','category','doc_ref'):
                if field in item: row[field]=item[field]
            report['cases'].append(row)
            nonce_a = uuid.uuid4().hex[:12]
            nonce_b = uuid.uuid4().hex[:12] if item['kind'] == 'prefix_cache_probe' else nonce_a
            async with asyncio.TaskGroup() as group:
                group.create_task(side_run(item, 'a', spec, target_a, keys[0], transports[0], row['platform_a'], nonce_a))
                group.create_task(side_run(item, 'b', second, target_b, keys[1], transports[1], row['platform_b'], nonce_b))
            row['comparison'] = compare(row['platform_b'], row['platform_a'])
            row['finished'] = True
            save(output/(item['id']+'.json'), row, save_keys); persist()
            print(f"双平台用例 {len(report['cases'])}/{len(selected['cases'])}：{item['name']} · {row['comparison']['status']}", flush=True)
        report['status'] = 'completed'
    except (KeyboardInterrupt, asyncio.CancelledError):
        report['status'] = 'interrupted'
        raise
    except Exception:
        report['status'] = 'failed'
        raise
    finally:
        for row in report['cases']:
            if not row['finished']:
                row['comparison'] = dict(status='inconclusive', reason='任务已中断，保留已采集证据', differences=[])
                save(output/(row['id']+'.json'), row, save_keys)
        report.pop('current', None); persist()
    return report


def main():
    directory = Path(sys.argv[1])
    config = json.loads((directory / 'input.json').read_text())
    reference_file = directory / 'reference.json'
    reference = json.loads(reference_file.read_text()) if reference_file.exists() else None
    def stop(signum, frame): raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    raw_keys = (os.environ.get('TVV_INTERFACE_RAW_KEY', ''), os.environ.get('TVV_INTERFACE_RAW_KEY_B', ''))
    try:
        if config['spec']['options']['operation'] == 'direct':
            asyncio.run(execute_pair(config['spec'], config['target_a'], config['target_b'],
                                    (os.environ.get('TVV_INTERFACE_KEY', ''), os.environ.get('TVV_INTERFACE_KEY_B', '')),
                                    directory/'results', redact_keys=raw_keys))
        else:
            target_a = config.get('target_a') or {}
            anth_url = (target_a.get('anthropic_url') or '').strip() or None
            asyncio.run(execute(config['spec'], config['url'], os.environ.get('TVV_INTERFACE_KEY', ''),
                                directory / 'results', reference, anthropic_url=anth_url, redact_keys=(raw_keys[0],)))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
