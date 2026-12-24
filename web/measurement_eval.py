"""Entry point copied next to the task-local run_eval.py by measurements.configure."""
import json
import os


def configure(driver, settings):
    for dataset, row in settings.items():
        config = driver.SUPPORTED_DATASETS[dataset]
        if bool(config.get('multimodal')) != (row['thinking'] == '关闭'):
            raise ValueError('数据集模态已变更，无法沿用原测试参数')
        config.update(default_repeats=row['repeats'], default_eval_batch_size=row['batch'],
                      default_temperature=row['temperature'])

    build = driver.build_eval_command

    def build_frozen(args, dataset_key, *rest, **kwargs):
        # Make a private copy so a text dataset cannot change a subsequent
        # video's token limit or enable thinking on a multimodal request.
        from copy import copy
        args = copy(args)
        row = settings[dataset_key]
        args.max_tokens = row['max_tokens']
        args.thinking = row['thinking'] != '关闭'
        args.thinking_type = row['thinking'] if args.thinking else None
        return build(args, dataset_key, *rest, **kwargs)

    driver.build_eval_command = build_frozen
    text = next((r for r in settings.values() if r['thinking'] != '关闭'), None)
    if text:
        # The native startup banner also looks up this value by request ID.
        driver.get_max_tokens = lambda model_name, thinking: text['max_tokens'] if thinking else 16384


if __name__ == '__main__':
    import run_eval
    configure(run_eval, json.loads(os.environ.pop('TVV_EVAL_SETTINGS')))
    run_eval.main()
