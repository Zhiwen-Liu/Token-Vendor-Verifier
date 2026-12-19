"""Saved test routes and aliases. Request model IDs always remain unchanged."""
from __future__ import annotations

import json
import re

import httpx

from . import engine, perf_measurements


def install(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not any(row['name'] == 'is_official' for row in db.execute('PRAGMA table_info(objects)')):
            db.execute('ALTER TABLE objects ADD COLUMN is_official INTEGER NOT NULL DEFAULT 0')
        db.execute('''CREATE TABLE IF NOT EXISTS target_routes(
            object_id TEXT NOT NULL, channel TEXT NOT NULL, provider_name TEXT NOT NULL,
            updated TEXT NOT NULL, PRIMARY KEY(object_id, channel))''')
        db.execute('''CREATE TABLE IF NOT EXISTS target_models(
            object_id TEXT NOT NULL, channel TEXT NOT NULL, model TEXT NOT NULL,
            standard_model TEXT NOT NULL, updated TEXT NOT NULL, PRIMARY KEY(object_id, channel, model))''')


def standards(store):
    names = {}
    for mode, field in (('eval', 'models'), ('perf', 'admission')):
        versions, current = store.updates[mode].catalog()
        for name in versions[current][field]:
            names.setdefault(name.casefold(), name)
    for row in store.rows('''SELECT standard_model AS model FROM target_models
                             UNION SELECT standard_model FROM interface_archives
                             UNION SELECT model FROM baselines WHERE model NOT LIKE '% · %'
                             UNION SELECT model FROM perf_baselines WHERE model NOT LIKE '% · %' '''):
        name = row['model'].strip()
        if name:
            names.setdefault(name.casefold(), name)
    # Performance measurements use synthetic row keys containing provider and stage.
    for row in perf_measurements.measurements(store):
        name = row['model'].strip()
        if name:
            names.setdefault(name.casefold(), name)
    return sorted(names.values(), key=str.casefold)


def recognize(model, known):
    names = {m.casefold(): m for m in known}
    key = model.strip().casefold()
    if key in names:
        return names[key]
    bare = re.sub(r'^(zhipu|zhipuai|deepseek|moonshot)/', '', key)
    bare = re.sub(r'(?:[-_](?:thinking|20[0-9]{6}))+$', '', bare)
    return names.get(bare, '')


def preferences(store):
    routes = {}
    for row in store.rows('''SELECT r.object_id, r.channel, r.provider_name, m.model, m.standard_model
                             FROM target_routes r LEFT JOIN target_models m USING(object_id,channel)
                             ORDER BY r.updated DESC, m.updated DESC'''):
        route = routes.setdefault((row['object_id'], row['channel']), dict(
            object_id=row['object_id'], channel=row['channel'], provider_name=row['provider_name'], models=[]))
        if row['model']:
            route['models'].append(dict(model=row['model'], standard_model=row['standard_model']))
    return dict(standards=standards(store), routes=list(routes.values()))


def bind(store, spec, data, prior=None):
    """Freeze classifications. Replays never consult mutable route preferences."""
    known = standards(store) if prior is None else ()

    def resolve(side, options, explicit, previous, legacy=''):
        channel = options.get('channel', '')
        chosen = explicit.strip() or legacy.strip()
        if explicit.strip() and legacy and explicit.strip().casefold() != legacy.strip().casefold():
            raise ValueError('标准模型与准入或存档模型不一致，请核对本次配置')
        if not chosen and prior is not None:
            if previous.get('model') == side['model'] and previous.get('channel', '') == channel:
                chosen = previous.get('standard_model', '')
        elif not chosen:
            rows = store.rows('''SELECT standard_model FROM target_models
                                 WHERE object_id=? AND channel=? AND model=?''',
                              (side['object_id'], channel, side['model']))
            chosen = rows[0]['standard_model'] if rows else ''
        if not chosen and prior is None:
            chosen = recognize(side['model'], known)
        if chosen:
            if len(chosen) > 300 or any(ord(c) < 32 for c in chosen):
                raise ValueError('标准模型名称最多 300 字，不能含控制字符')
            side['standard_model'] = next((n for n in known if n.casefold() == chosen.casefold()), chosen)

    opts = spec['options']
    prev = prior or {}
    legacy = opts.get('admission-model') or opts.get('archive-standard-model')
    if opts.get('operation') == 'compare':
        legacy = opts.get('sync-archive-standard-model')
    resolve(spec, opts, data.standard_model, {**prev, 'channel': prev.get('options', {}).get('channel', '')}, legacy or '')
    if spec['mode'] == 'perf' and spec.get('standard_model') and spec['standard_model'] != spec['model']:
        opts['admission-model'] = spec['standard_model']
    if spec.get('target_b'):
        resolve(spec['target_b'], spec['target_b'], data.target_b.standard_model,
                prev.get('target_b') or {}, opts.get('sync-archive-standard-model', ''))


def remember(db, spec, ts):
    """Called within the task insertion transaction after preflight succeeds."""
    def write(side, channel, provider):
        if not db.execute('SELECT 1 FROM objects WHERE id=?', (side['object_id'],)).fetchone():
            return
        provider = '' if provider == 'unknown' else provider
        db.execute('''INSERT INTO target_routes VALUES(?,?,?,?)
                      ON CONFLICT(object_id,channel) DO UPDATE SET
                      provider_name=COALESCE(NULLIF(excluded.provider_name,''),provider_name),
                      updated=excluded.updated''', (side['object_id'], channel, provider, ts))
        if side.get('standard_model'):
            db.execute('''INSERT INTO target_models VALUES(?,?,?,?,?)
                          ON CONFLICT(object_id,channel,model) DO UPDATE SET
                          standard_model=excluded.standard_model,updated=excluded.updated''',
                       (side['object_id'], channel, side['model'], side['standard_model'], ts))

    opts = spec['options']
    write(spec, opts.get('channel', ''), opts.get('provider-name', ''))
    if b := spec.get('target_b'):
        write(b, b.get('channel', ''), b['provider_name'])


def discover(url, raw_key, channel):
    """Only use the saved OpenAI base URL. Never forward secrets on redirects or echo errors."""
    key = engine.apply_channel(raw_key, channel)
    headers = {'Accept-Encoding': 'identity'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    try:
        with httpx.stream('GET', engine.base_url(url) + '/models', headers=headers, timeout=8,
                          follow_redirects=False, trust_env=False) as response:
            response.raise_for_status()
            if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise ValueError
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > 2 * 1024 * 1024:
                    raise ValueError
                body.extend(chunk)
            payload = json.loads(body)
            rows = payload.get('data') if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                raise ValueError
    except (httpx.HTTPError, ValueError, RecursionError, httpx.InvalidURL):
        raise ValueError('获取模型列表失败，请核对地址、密钥和渠道，也可直接输入请求模型') from None
    ids = {}
    for row in rows:
        name = row.get('id') if isinstance(row, dict) else None
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 300:
            continue
        if not name.isprintable() or (raw_key and raw_key in name):
            continue
        ids[name.strip()] = None
    return list(ids)
