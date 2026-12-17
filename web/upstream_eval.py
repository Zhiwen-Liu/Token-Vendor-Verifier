"""Parse the score table from a pinned Tencent README without inferring dataset ids."""
import re

from . import baselines


def parse_table(readme):
    """Only map labels with known benchmark semantics. Never infer IDs by position."""
    sections = re.split(r'(?m)^##[ \t]+效果验收标准[ \t]*$', readme.replace('\r\n', '\n'))
    if len(sections) != 2:
        raise ValueError('找不到唯一的效果验收标准章节')
    section = re.split(r'(?m)^#{1,2}[ \t]', sections[1], maxsplit=1)[0]
    lines = [line.strip() for line in section.splitlines() if line.strip().startswith('|')]
    known = {r['dataset']: r['dataset_id'] for r in baselines.RELEASES[baselines.LATEST]['rows']}
    if len(lines) != len(known) + 2 or not all(line.endswith('|') for line in lines):
        raise ValueError('效果基线表不完整或数据集已变更，请核对上游格式')
    header, separator, *rows = [[s.strip() for s in line[1:-1].split('|')] for line in lines]
    models = header[1:]
    if (not 1 <= len(models) <= 128 or header[0] != '数据集' or len(separator) != len(header)
            or not all(re.fullmatch(':?-{3,}:?', s) for s in separator)
            or len({m.casefold() for m in models}) != len(models)
            or not all(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_./+-]{0,127}', m) for m in models)):
        raise ValueError('效果基线表头无效或含有重复模型')
    by_dataset = {}
    for name, *cells in rows:
        if name not in known or name in by_dataset or len(cells) != len(models):
            raise ValueError('上游数据集名称、列数或唯一性校验失败')
        scores = {}
        for model, cell in zip(models, cells):
            if cell == '-':
                continue
            if not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,6})?', cell) or float(cell) > 100:
                raise ValueError('上游成绩超出 0 至 100 范围或格式异常')
            scores[model] = float(cell)
        if not scores:
            raise ValueError('上游存在没有成绩的数据集')
        by_dataset[name] = dict(dataset=name, dataset_id=known[name], scores=scores)
    if {m for r in by_dataset.values() for m in r['scores']} != set(models):
        raise ValueError('上游存在没有成绩的模型')
    return models, [by_dataset[name] for name in known]
