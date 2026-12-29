"""Execution defaults recorded independently of comparison references."""
import json
import shutil
from pathlib import Path

from . import engine, environment, eval_options, retest_perf


def validate_tokenizer(spec):
    if (not spec['options'].get('tokenizer')
            and any(b not in ('512k', '1m') for b in environment.selected_buckets(spec))
            and not environment.detect_tokenizer(spec.get('standard_model') or spec['model'])):
        raise ValueError('无法根据标准模型识别分词器，请在高级设置中指定 Tokenizer')


def freeze(spec, provenance):
    opts = spec['options']
    model = (spec.get('standard_model') or spec['model']).casefold()
    if spec['mode'] == 'eval':
        rows = {}
        for ds in spec['datasets']:
            cfg = provenance['datasets'][ds]
            multimedia = cfg.get('multimodal')
            row = dict(
                repeats=int(opts.get('repeats', cfg.get('default_repeats', 1))),
                batch=int(opts.get('batch', cfg.get('default_eval_batch_size', 10))),
                temperature=cfg.get('default_temperature', 1.0),
                max_tokens=8192 if multimedia else (98304 if 'kimi' in model else 131072),
                thinking='omit' if multimedia else ('adaptive' if 'minimax' in model else 'enabled'),
            )
            rows[ds] = eval_options.freeze(ds, opts, row, multimedia)
        return dict(datasets=rows, judge=engine.judge_config(opts) if engine.requires_judge(spec) else {})

    explicit = opts.get('tokenizer')
    auto = environment.detect_tokenizer(model) or 'zai-org/GLM-4.6'  # Legacy clients use the bundled fallback.
    stages = retest_perf.scenes({'spec': spec})
    buckets = {}
    for bucket in dict.fromkeys(stage['bucket'] for stage in stages):
        size = int(bucket[:-1]) * 1024 if bucket.endswith('k') else 1024 * 1024
        # run.sh warmup_for() clips to a 2M token budget, allowing at least four.
        warmup = min(int(opts.get('warmup', 8)), max(4, 2_000_000 // size))
        tokenizer = explicit or ('zai-org/GLM-4.6' if bucket in ('512k', '1m') else auto)
        buckets[bucket] = dict(tokenizer=tokenizer, warmup=warmup)
    return dict(buckets=buckets, stages=stages, warmup_max_tokens=int(opts.get('warmup-max-tokens', 1)),
                cooldown=opts.get('cooldown', '120'), success=opts.get('success', '0'),
                temperature=1.0 if 'kimi' in model or 'moonshot' in model else 0.0)


def configure(task, workspace, cmd, env):
    """Preserve the requested endpoint model ID while using the standard model's defaults."""
    info, spec = task['execution'], task['spec']
    if spec['mode'] == 'perf':
        env['TEMPERATURE'] = str(info['temperature'])
        env['WARMUP_MAX_TOKENS'] = str(info['warmup_max_tokens'])
        env['WARMUP_NUM'] = str(max(cfg['warmup'] for cfg in info['buckets'].values()))
        env['WARMUP_TOKEN_BUDGET'] = '2000000'
        env['BUCKET_COOLDOWN'] = info['cooldown']
        env['SUCCESS_RATE_MIN'] = info['success']
        # A manual TOKENIZER otherwise overrides the native long-context exception too.
        for bucket, cfg in info['buckets'].items():
            if cfg['tokenizer']:
                env['DATASET_TOKENIZER' if bucket in ('512k', '1m') else 'TOKENIZER'] = cfg['tokenizer']
        return
    if info.get('judge') and engine.requires_judge(spec):
        env.update(JUDGE_MODEL=info['judge']['model'], JUDGE_BASE_URL=info['judge']['url'])
    # Each run has its own driver process. Override per-dataset defaults in
    # that process only, including mixed text/video tests with different limits.
    driver = workspace / 'eval/scripts/measurement_eval.py'
    shutil.copyfile(Path(__file__).with_name(driver.name), driver)
    cmd[1] = str(driver)
    env['TVV_EVAL_SETTINGS'] = json.dumps(info['datasets'])
