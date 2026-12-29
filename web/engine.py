"""Translate the approved web controls into native TVV invocations."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlsplit, urlunsplit

from tvv.perf.scripts.setup_tokenizer import configure_downloads
from tvv.prepare_linux import runtime_env
from . import eval_options

ROOT = Path(__file__).resolve().parents[1]
BUCKETS = ['1k', '9k', '16k', '32k', '64k', '128k', '200k', '512k', '1m']
PERF_ENV = {
    'buckets': 'BUCKETS',
    'ladder': 'CONCURRENCY_LADDER',
    'cooldown': 'BUCKET_COOLDOWN',
    'success': 'SUCCESS_RATE_MIN',
    'warmup': 'WARMUP_NUM',
    'warmup-max-tokens': 'WARMUP_MAX_TOKENS',
    'tokenizer': 'TOKENIZER',
    'admission-model': 'ADMISSION_MODEL',
    'admission-ratio': 'ADMISSION_RATIO',
}
EVAL_FLAGS = {'limit': '--limit', 'repeats': '--repeats', 'batch': '--eval_batch_size', 'judge-model': '--judge_model', 'judge-url': '--judge_base_url', 'sandbox': '--sandbox', 'timeout': '--request_timeout'}


_registry_cache = {'stamp': None, 'value': None}


def registry():
    script = ROOT / 'tvv/eval/scripts/run_eval.py'
    try:
        stat = script.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    if _registry_cache['value'] is not None and _registry_cache['stamp'] == stamp:
        return _registry_cache['value']
    tree = ast.parse(script.read_text())
    names = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in ('SUPPORTED_DATASETS', 'ALL_EXCLUDED_DATASETS',
                                                                  '_MVBENCH_SUBSETS', '_TVBENCH_SUBSETS', '_VIDEOMME_V2_SUBSETS'):
                    names[target.id] = ast.literal_eval(node.value)
    _registry_cache['videos'] = {ds: names[f'_{ds.upper()}_SUBSETS'] for ds in eval_options.VIDEOS}
    value = (names['SUPPORTED_DATASETS'], names['ALL_EXCLUDED_DATASETS'])
    _registry_cache['stamp'] = stamp
    _registry_cache['value'] = value
    return value


def video_subsets():
    registry()
    return _registry_cache['videos']


def judge_defaults():
    """Read the native CLI fallbacks without importing its runtime dependencies."""
    names = {'--judge_model': 'model', '--judge_base_url': 'url'}
    result = {}
    tree = ast.parse((ROOT / 'tvv/eval/scripts/run_eval.py').read_text())
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'add_argument' and node.args
                and isinstance(node.args[0], ast.Constant) and node.args[0].value in names):
            continue
        default = next(k.value for k in node.keywords if k.arg == 'default')
        # Web runs isolate these environment variables and use the native fallback.
        result[names[node.args[0].value]] = ast.literal_eval(default.args[1])
    if result.keys() != {'model', 'url'}:
        raise ValueError('无法读取框架裁判模型默认配置')
    return result


def requires_judge(spec):
    datasets, _ = registry()
    return spec['mode'] == 'eval' and any(datasets[d].get('requires_judge_model') for d in spec['datasets'])


def judge_config(options):
    defaults = judge_defaults()
    model = options.get('judge-model', '').strip() or defaults['model']
    url = options.get('judge-url', '').strip() or defaults['url']
    if any(ord(c) < 32 for c in model):
        raise ValueError('请填写有效裁判模型名称')
    return {'model': model, 'url': base_url(url)}


def base_url(value):
    value = value.strip()
    if any(ord(c) < 32 for c in value):
        raise ValueError('接口地址包含无效字符')
    u = urlsplit(value)
    if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password or u.fragment:
        raise ValueError('请填写不含账号密码的 HTTP(S) 基础地址')
    # Credentials belong in the encrypted key field, not in an endpoint URL.
    if re.search(r'(^|&)(api[-_]?key|key|token|access[-_]?token|authorization|secret)=', u.query, re.I):
        raise ValueError('请将密钥放到 API 密钥字段')
    if u.query:
        raise ValueError('当前框架入口不支持带查询参数的基础地址，请使用服务商提供的基础 URL')
    try:
        _ = u.port
    except ValueError:
        raise ValueError('接口地址端口无效') from None
    path = re.sub(r'/(chat/completions|messages|responses)$', '', u.path.rstrip('/'), flags=re.I)
    return urlunsplit((u.scheme, u.netloc, path, '', ''))


def protocol_base_url(target, protocol):
    if isinstance(target, dict):
        if protocol == 'anthropic' and (target.get('anthropic_url') or '').strip():
            return base_url(target['anthropic_url'])
        return base_url(target['url'])
    return base_url(target)


def endpoint(url, protocol):
    base = base_url(url)
    if protocol == 'anthropic':
        u = urlsplit(base)
        if re.search(r'/anthropic$', u.path.rstrip('/'), flags=re.I):
            return base + '/v1/messages'
        return base + '/messages'
    return base + {'openai': '/chat/completions', 'responses': '/responses'}[protocol]


def anthropic_fallback_url(address):
    """Derive .../anthropic/v1/messages fallback when .../v1/messages or .../messages returns 404."""
    u = urlsplit(address)
    path = u.path.rstrip('/')
    if re.search(r'/anthropic(/|$)', path, flags=re.I):
        return None
    if re.search(r'/v1/messages$', path, flags=re.I):
        alt = re.sub(r'/v1/messages$', '/anthropic/v1/messages', path, flags=re.I)
    elif re.search(r'/messages$', path, flags=re.I):
        alt = re.sub(r'/messages$', '/anthropic/v1/messages', path, flags=re.I)
    else:
        return None
    return urlunsplit((u.scheme, u.netloc, alt, u.query, u.fragment))


def engine_python():
    return Path(os.environ.get('TVV_ENGINE_PYTHON', ROOT / '.venv-engine/bin/python')).absolute()


def engine_env(data_dir=None):
    env = dict(os.environ)
    env.pop('DATASET_DIR', None)
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONHOME', None)
    for key in ['API_URL', 'API_KEY', 'OPENAI_API_KEY', 'OPENAI_BASE_URL', 'ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'TVV_USAGE_LEDGER', 'MODEL_NAME', 'PROVIDER', 'PROTOCOL', 'TOKENIZER', 'TEMPERATURE', 'DATASET_TOKENIZER', 'TPM_BUDGET', 'WARMUP_TOKEN_BUDGET', 'TARGET_MODEL', 'CLIENT', 'EVAL_DATASET_DIR', 'JUDGE_API_KEY', 'JUDGE_MODEL', 'JUDGE_BASE_URL', 'PROVIDER_OVERRIDE', 'datasets', *PERF_ENV.values(), *('N_' + b for b in BUCKETS)]:
        env.pop(key, None)
    env['PATH'] = str(engine_python().parent) + os.pathsep + env.get('PATH', '')
    env['PYTHONUNBUFFERED'] = '1'
    env['TVV_ALLOW_EMPTY_API_KEY'] = '1'
    env = runtime_env(env, data_dir or os.environ.get('TVV_WEB_DATA', ROOT / '.tvv-web'))
    return configure_downloads(env)


def readiness():
    return {'ready': engine_python().exists() and (engine_python().parent / 'evalscope').is_file(), 'python': str(engine_python())}


def normalize_channel(value):
    """Normalize optional manual channel ID; leading '-' is accepted and stripped."""
    ch = str(value or '').strip().lstrip('-')
    if not ch:
        return ''
    if len(ch) > 128 or not re.fullmatch(r'[0-9A-Za-z_.:-]+', ch):
        raise ValueError('渠道号仅支持字母、数字及 - _ . : 字符（最多 128 位）')
    return ch


def apply_channel(api_key, channel):
    """Append '-<channel>' to api_key only when channel is explicitly provided."""
    ch = normalize_channel(channel)
    if not ch:
        return api_key or ''
    if not api_key or not str(api_key).strip():
        raise ValueError('当前测试对象未保存 API 密钥，无法通过密钥追加渠道号')
    return f'{api_key}-{ch}'


def normalize_spec(data):
    if data['mode'] == 'consistency':
        from tvv.consistency.catalog import normalize
        return normalize(data)
    if data.get('protocol') == 'responses':
        raise ValueError('Responses 当前仅用于接口一致性测试')
    result = {key: data[key] for key in ('object_id', 'model', 'mode', 'protocol')}
    model = result['model'].strip()
    if not model or model.startswith(('/', '-')) or '..' in model.split('/') or any(ord(c) < 32 for c in model):
        raise ValueError('请填写有效模型名称')
    result['model'] = model
    options = {k: str(v).strip() for k, v in data.get('options', {}).items() if v is not None and str(v).strip()}
    allowed = {'perf-command', 'bucket', 'number', 'parallel', 'provider-name', 'channel', *PERF_ENV, *EVAL_FLAGS, *('n-' + b for b in BUCKETS)}
    if result['mode'] == 'eval':
        allowed.update(eval_options.KEYS)
    if options.keys() - allowed:
        raise ValueError('包含未支持的测试参数')
    if 'channel' in options:
        ch = normalize_channel(options['channel'])
        if ch:
            options['channel'] = ch
        else:
            options.pop('channel', None)
    for key in ['number', 'parallel', 'limit', 'repeats', 'batch', 'timeout', 'warmup', 'warmup-max-tokens', 'cooldown', *('n-' + b for b in BUCKETS)]:
        if key in options:
            if not options[key].isdigit() or int(options[key]) < (0 if key in ('warmup', 'warmup-max-tokens', 'cooldown') else 1):
                raise ValueError(f'{key} 的数值无效')
            # Strip leading zeros so Bash arithmetic never treats "08"/"09" as invalid octal.
            options[key] = str(int(options[key]))
    if 'success' in options:
        if not re.fullmatch(r'\d+(?:\.\d+)?', options['success']):
            raise ValueError('成功率阈值须为 0–100 的十进制数字')
        if not 0 <= float(options['success']) <= 100:
            raise ValueError('成功率阈值须在 0–100 之间')
    if 'admission-ratio' in options:
        from tvv.perf.scripts.sla_eval import parse_admission_ratio
        if parse_admission_ratio(options['admission-ratio']) is None:
            raise ValueError('分桶准入比例无效，请填写 (0,1] 小数或 (0,100]% 百分数（如 0.6 或 60%）')
    if 'admission-model' in options and any(ord(c) < 32 for c in options['admission-model']):
        raise ValueError('准入判定模型名包含无效字符')
    if 'provider-name' in options and not re.fullmatch(r'[\w .-]{1,200}', options['provider-name']):
        raise ValueError('供应商名称最多 200 字，仅支持文字、数字、空格、点、连字符和下划线')
    if 'judge-url' in options:
        options['judge-url'] = base_url(options['judge-url'])
    datasets, excluded = registry()
    chosen = list(dict.fromkeys(data.get('datasets', [])))
    if data.get('all'):
        chosen = [k for k in datasets if k not in excluded]
    if 'buckets' in options:
        parts = [b.lower().removesuffix('档') for b in re.split(r'[\s,，、;/|]+', options['buckets']) if b]
        parts = list(dict.fromkeys(parts))
        if parts:
            options['buckets'] = ' '.join(parts)
        else:
            options.pop('buckets', None)
    if 'bucket' in options:
        options['bucket'] = options['bucket'].lower().removesuffix('档')
    if 'ladder' in options:
        ladder_parts = [v for v in re.split(r'[\s,，、;/|]+', options['ladder']) if v]
        if ladder_parts:
            options['ladder'] = ' '.join(ladder_parts)
        else:
            options.pop('ladder', None)
    if result['mode'] == 'eval':
        if result['protocol'] != 'openai':
            raise ValueError('当前框架效果评测仅支持 OpenAI 兼容协议')
        if not chosen or set(chosen) - datasets.keys():
            raise ValueError('请选择框架支持的数据集')
        if 'swe_bench_pro' in chosen and 'sandbox' not in options:
            raise ValueError('SWE-Bench Pro 需要 Sandbox 配置')
        options = {k: v for k, v in options.items() if k in {'provider-name', 'channel', *EVAL_FLAGS, *eval_options.KEYS}}
        eval_options.validate(options, chosen)
    else:
        if result['protocol'] != 'openai':
            raise ValueError('当前 EvalScope 1.9.0 性能压测仅支持 OpenAI 兼容协议，请将接口协议切换为 OpenAI 兼容')
        command = options.get('perf-command', 'bench')
        if command not in ('bench', 'bench-all'):
            raise ValueError('无效压测方式')
        if command == 'bench' and options.get('bucket') not in BUCKETS:
            raise ValueError(f"请选择有效的压测输入长度（支持：{' '.join(BUCKETS)}）")
        if command == 'bench-all' and 'buckets' in options:
            invalid_buckets = [b for b in options['buckets'].split() if b not in BUCKETS]
            if invalid_buckets:
                raise ValueError(f"输入长度列表含无效档位：{'、'.join(invalid_buckets)}（支持：{' '.join(BUCKETS)}）")
        if 'ladder' in options:
            bad_ladder = [v for v in options['ladder'].split() if not v.isdigit() or int(v) < 1]
            if bad_ladder:
                raise ValueError(f"并发梯度含无效数值：{'、'.join(bad_ladder)}（应为空格或逗号分隔的正整数）")
            options['ladder'] = ' '.join(str(int(v)) for v in options['ladder'].split())
        perf_allowed = {'perf-command', 'bucket', 'number', 'parallel', 'provider-name', 'channel', *PERF_ENV, *('n-' + b for b in BUCKETS)}
        options = {k: v for k, v in options.items() if k in perf_allowed}
    result.update(options=options, datasets=chosen, all=bool(data.get('all')))
    return result


def prepare_run(task, workspace, secrets):
    """Real source directories keep all native outputs inside this task's workspace."""
    if task['spec']['mode'] == 'consistency':
        if workspace.is_symlink() or (workspace / 'consistency').is_symlink():
            raise ValueError('任务工作目录不能是符号链接')
        from tvv.consistency.runner import save
        workspace.mkdir(parents=True, exist_ok=True)
        dest = workspace / 'consistency'
        dest.mkdir(exist_ok=True)
        save(dest / 'input.json', {'spec': task['spec'], 'url': task['object']['url'],
                                 'target_a': task['object'], 'target_b': task.get('target_b')})
        source = workspace.parent / 'reference.json'
        if source.is_file():
            shutil.copy2(source, dest / 'reference.json')
            (dest / 'results').mkdir(exist_ok=True)
            shutil.copy2(source, dest / 'results/reference.json')
        env = dict(os.environ)
        env.pop('PYTHONHOME', None)
        env['PYTHONPATH'] = str(ROOT)
        spec = task['spec']
        raw_a = secrets.get('api_key', '')
        raw_b = secrets.get('api_key_b', '')
        env['TVV_INTERFACE_KEY'] = apply_channel(raw_a, spec.get('options', {}).get('channel'))
        env['TVV_INTERFACE_KEY_B'] = apply_channel(raw_b, (spec.get('target_b') or {}).get('channel'))
        env['TVV_INTERFACE_RAW_KEY'] = raw_a
        env['TVV_INTERFACE_RAW_KEY_B'] = raw_b
        env['PYTHONUNBUFFERED'] = '1'
        return [sys.executable, '-m', 'tvv.consistency.runner', str(dest)], env
    if workspace.is_symlink():
        raise ValueError('任务工作目录不能是符号链接')
    for mode in ('perf', 'eval'):
        dest = workspace / mode
        if dest.is_symlink():
            raise ValueError('任务工作目录无效')
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copytree(ROOT / 'tvv' / mode / 'scripts', dest / 'scripts', ignore=shutil.ignore_patterns('__pycache__'), dirs_exist_ok=True)
        shutil.copy2(ROOT / 'tvv' / mode / 'run.sh', dest / 'run.sh')
        shutil.copy2(ROOT / 'tvv' / mode / 'requirements.txt', dest / 'requirements.txt')
        for name in ('datasets', 'datasets_clean', 'references'):
            source = ROOT / 'tvv' / mode / name
            if source.exists():
                link = dest / name
                if not link.exists() and not link.is_symlink():
                    link.symlink_to(source, target_is_directory=True)
    (workspace / 'configs').mkdir(exist_ok=True)
    # No .env is copied: the selected endpoint must not be overridden by a global .env.
    env = engine_env()
    spec, obj = task['spec'], task['object']
    resolved_api_url = task.get('resolved_url') or endpoint(protocol_base_url(obj, spec['protocol']), spec['protocol'])
    effective_key = apply_channel(secrets.get('api_key', ''), spec.get('options', {}).get('channel'))
    env.update(API_URL=resolved_api_url, MODEL_NAME=spec['model'], API_KEY=effective_key, PROTOCOL=spec['protocol'])
    opts = spec['options']
    if spec['mode'] == 'eval':
        env['API_URL'] = obj['url']
        env['JUDGE_API_KEY'] = secrets.get('judge_api_key', '')
        env['PROVIDER'] = opts.get('provider-name', 'unknown')
        cmd = [str(engine_python()), str(workspace / 'eval/scripts/run_eval.py'), '--datasets', ','.join(spec['datasets'])]
        for key, flag in EVAL_FLAGS.items():
            if key in opts:
                cmd.extend([flag, opts[key]])
        if 'msr_vtt' in spec['datasets']:
            video_dir = ROOT / 'tvv/eval/datasets/msr_vtt/test_1k'
            if video_dir.is_dir():
                cmd.extend(['--dataset_hub', 'huggingface', '--msr_vtt_video_dir', str(video_dir)])
    else:
        if task.get('retest_of') or task.get('execution'):
            from . import retest_perf
            selected = task.get('retest_scenes') if task.get('retest_of') else task['execution']['stages']
            opts = retest_perf.restrict(spec, selected)['options']
            if opts.get('perf-command') == 'bench-all':
                retest_perf.configure_driver(workspace, selected, env)
        for key, name in PERF_ENV.items():
            if key in opts:
                env[name] = opts[key]
        if 'provider-name' in opts:
            env['PROVIDER'] = opts['provider-name']
        for b in BUCKETS:
            if 'n-' + b in opts:
                env['N_' + b] = opts['n-' + b]
        command = opts.get('perf-command', 'bench')
        cmd = ['bash', '-o', 'pipefail', str(workspace / 'perf/run.sh'), command]
        if command == 'bench':
            cmd += [opts['bucket'], opts.get('number', '500'), opts.get('parallel', '10')]
    if task.get('execution'):
        from . import measurements
        measurements.configure(task, workspace, cmd, env)
    return cmd, env


def missing_perf_data(spec):
    if spec['mode'] != 'perf':
        return []
    opts = spec['options']
    buckets = [opts.get('bucket')] if opts.get('perf-command', 'bench') == 'bench' else opts.get('buckets', ' '.join(BUCKETS[:-1])).split()
    missing = []
    for bucket in buckets:
        p = ROOT / 'tvv/perf/datasets_clean' / f'perf_zh_{bucket}.jsonl'
        if not p.is_file():
            missing.append(bucket)
        else:
            with p.open('rb') as f:
                beginning = f.read(80)
                if not beginning or beginning.startswith(b'version https://git-lfs.github.com/spec'):
                    missing.append(bucket)
                    continue
                f.seek(0)
                try:
                    first = json.loads(f.readline())
                    if not isinstance(first, list) or not first or not all(isinstance(message, dict) and 'role' in message and 'content' in message for message in first):
                        missing.append(bucket)
                except (ValueError, UnicodeError):
                    missing.append(bucket)
    return missing
