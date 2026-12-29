"""Entry point copied next to the task-local run_eval.py by measurements.configure."""
import json
import os
from copy import copy


def apply_dataset_args(command, dataset, settings):
    """Merge into native args without losing its mirror, video source or simulator."""
    if not settings:
        return
    if '--dataset-args' not in command:
        command.extend(['--dataset-args', '{}'])
    index = command.index('--dataset-args') + 1
    configs = json.loads(command[index])
    config = configs.setdefault(dataset, {})
    if 'subset_list' in settings:
        config['subset_list'] = settings['subset_list']
    if 'extra_params' in settings:
        config.setdefault('extra_params', {}).update(settings['extra_params'])
    command[index] = json.dumps(configs)


def apply_generation(command, row):
    index = command.index('--generation-config') + 1
    config = json.loads(command[index])
    for key in ('temperature', 'max_tokens', 'top_p', 'top_k', 'seed', 'frequency_penalty', 'presence_penalty'):
        if row.get(key) == 'omit':
            config.pop(key, None)
        elif key in row:
            config[key] = row[key]
    # EvalScope 1.9's typed reasoning_effort excludes max and xhigh.
    # OpenAI SDK merges extra_body into the top level of the actual request.
    extra = config.get('extra_body', {})
    if row['thinking'] in ('关闭', 'omit'):
        extra.pop('thinking', None)
    else:
        extra['thinking'] = {'type': row['thinking']}
    if row.get('reasoning_effort', 'omit') != 'omit':
        extra['reasoning_effort'] = row['reasoning_effort']
    if extra:
        config['extra_body'] = extra
    else:
        config.pop('extra_body', None)
    if not row.get('stream', True):
        config['stream'] = False
    if not config:
        # Empty generation_config makes EvalScope reintroduce temperature=0.
        config['stream'] = True
    command[index] = json.dumps(config)
    if not row.get('stream', True) and '--stream' in command:
        command.remove('--stream')


def configure(driver, settings):
    for dataset, row in settings.items():
        config = driver.SUPPORTED_DATASETS[dataset]
        if bool(config.get('multimodal')) != row.get('multimodal', row['thinking'] == '关闭'):
            raise ValueError('数据集模态已变更，无法沿用原测试参数')
        config.update(default_repeats=row['repeats'], default_eval_batch_size=row['batch'])
        if row['temperature'] != 'omit':
            config['default_temperature'] = row['temperature']

    build = driver.build_eval_command

    def build_frozen(args, dataset_key, *rest, **kwargs):
        # Mutations must stay local to this dataset, including across retries.
        args = copy(args)
        row = settings[dataset_key]
        args.max_tokens = None if row['max_tokens'] == 'omit' else row['max_tokens']
        args.thinking = row['thinking'] not in ('关闭', 'omit')
        args.thinking_type = row['thinking'] if args.thinking else None
        command, path = build(args, dataset_key, *rest, **kwargs)
        apply_generation(command, row)
        apply_dataset_args(command, driver.SUPPORTED_DATASETS[dataset_key]['label'], row.get('dataset_args'))
        return command, path

    driver.build_eval_command = build_frozen
    text = next((r for r in settings.values() if not r.get('multimodal', r['thinking'] == '关闭')), None)
    if text:
        driver.get_max_tokens = lambda model_name, thinking: text['max_tokens'] if text['max_tokens'] != 'omit' else None


if __name__ == '__main__':
    import run_eval
    configure(run_eval, json.loads(os.environ.pop('TVV_EVAL_SETTINGS')))
    run_eval.main()
