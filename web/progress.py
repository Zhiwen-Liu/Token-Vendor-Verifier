"""Read bounded native log output; percentages describe the current stage only."""
from datetime import datetime, timezone
import math
import json
import re


ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
COUNTER = re.compile(r'(Evaluating|Reviewing|Scoring|Processing|Warmup|Loading|Generating)\[([^\]\r\n]{1,160})\](.*)')
STAGES = {'Evaluating': ('推理与评分', '条'), 'Reviewing': ('评审', '条'),
          'Scoring': ('评分', '条'), 'Processing': ('压测请求', '次'),
          'Warmup': ('预热', '次'), 'Loading': ('加载数据', '条'),
          'Generating': ('生成压测请求', '条')}

_TQDM_PCT_RE = re.compile(r'^(?:\[stderr\]\s*)?([^\n|]{1,120}?):\s*(\d{1,3})%\|[^|\n]*\|\s*(.+)$')
_TQDM_ITER_RE = re.compile(
    r'^(?:\[stderr\]\s*)?([^\n|]{1,120}?):\s*\d+(?:\.\d+)?[kMGT]?(?:it|B|iB|req|obj|sample|file)s?\s*'
    r'\[[^\]\n]*(?:s/it|it/s|\?it/s|benchmark/s|s/benchmark|B/s|iB/s|req/s|s/req|sample/s|s/sample)[^\]\n]*\]$'
)
_EVALSCOPE_PROG_RE = re.compile(
    r'^(?:\[stderr\]\s*)?\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s*-\s*evalscope\s*-\s*INFO:\s*'
    r'([A-Za-z_][A-Za-z0-9_]*\[[^\]\n]+\])\s+(\d{1,3})%\|\s*.*\[Elapsed:'
)
_LFS_LINE_RE = re.compile(
    r'^(Downloading LFS objects|Filtering content|Uploading LFS objects|Updating files|Resolving deltas|'
    r'Receiving objects|Checking out files|Compressing objects|Counting objects|Writing objects|'
    r'Downloading|Fetching):\s*(\d{1,3})%\s*\(([^)\n]+)\)(.*)$'
)
_PIP_BAR_RE = re.compile(r'^[━╺╸─\s]{8,}\s+(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)\s*([kMG]?B)\b')
_WAIT_LINE_RE = re.compile(r'^⏳\s*(\[[^\]\n]+\])\s*(仍在运行|已运行|已结束)\b')
_TQDM_END_RE = re.compile(
    r'(\[[^\]\n]*(?:s/it|it/s|\?it/s|benchmark/s|s/benchmark|B/s|iB/s|req/s|s/req|sample/s|s/sample)[^\]\n]*\])(?=\s*\S)'
)
_TQDM_HINT_RE = re.compile(r'(?:\d{1,3}%\|)|\d+(?:\.\d+)?[kMGT]?(?:it|B|iB|req|obj|sample|file)s?\s*\[|\[Elapsed:')
_STAGE_RESET_RE = re.compile(
    r'^(?:={5,}|-{5,}\s*\[bucket=|\[bench\]|---\s*续跑恢复\s*---|={3,}\s*\[|数据集:\s*\S+)'
)


def _apply_cr(raw_line: str) -> str:
    if '\r' not in raw_line:
        return raw_line
    parts = raw_line.split('\r')
    # Terminal carriage return overwrites the current line; keep the latest non-empty segment.
    for seg in reversed(parts):
        if seg.strip():
            return seg
    return ''


def _split_glued(line: str) -> list[str]:
    if ']' not in line or not _TQDM_HINT_RE.search(line) or not _TQDM_END_RE.search(line):
        return [line]
    parts = _TQDM_END_RE.split(line)
    # re.split with 1 capturing group yields [prefix, group1, rest, ...]
    result: list[str] = []
    buf = ''
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            buf += part
            result.append(buf)
            buf = ''
        else:
            buf += part.lstrip() if result else part
    if buf:
        result.append(buf)
    return result


def _progress_key(line: str) -> tuple[str, bool] | None:
    """Return (bar_key, is_done) if `line` is an in-place progress/heartbeat line."""
    s = line.strip()
    if not s:
        return None
    m = _TQDM_PCT_RE.match(s)
    if m:
        label = re.sub(r'\s+', ' ', m.group(1).strip())
        pct = int(m.group(2))
        return (f'tqdm:{label}', pct >= 100)
    m = _TQDM_ITER_RE.match(s)
    if m:
        label = re.sub(r'\s+', ' ', m.group(1).strip())
        return (f'tqdm:{label}', False)
    m = _EVALSCOPE_PROG_RE.match(s)
    if m:
        label = re.sub(r'\s+', ' ', m.group(1).strip())
        pct = int(m.group(2))
        return (f'evalscope:{label}', pct >= 100)
    m = _LFS_LINE_RE.match(s)
    if m:
        pct = int(m.group(2))
        return (f'lfs:{m.group(1)}', pct >= 100)
    m = _PIP_BAR_RE.match(s)
    if m:
        try:
            is_done = float(m.group(1)) >= float(m.group(2)) > 0
        except ValueError:
            is_done = False
        return ('pip:bar', is_done)
    m = _WAIT_LINE_RE.match(s)
    if m:
        return (f'wait:{m.group(1)}', m.group(2) == '已结束')
    return None


def format_log(text: str) -> str:
    """Render raw terminal log text cleanly: handle \\r overwrites, unstick glued lines, and collapse progress bars in place."""
    if not text:
        return ''
    cleaned = ANSI.sub('', text)
    # Normalize CRLF first, then apply bare CR overwrites per logical line.
    cleaned = cleaned.replace('\r\n', '\n')
    raw_lines: list[str] = []
    for chunk in cleaned.split('\n'):
        line = _apply_cr(chunk)
        raw_lines.extend(_split_glued(line))

    # Classify each raw line once so blank lines adjacent to progress redraws can be dropped cleanly.
    keys = [_progress_key(line) for line in raw_lines]
    is_blank = [not line.strip() for line in raw_lines]

    # Map each blank index to whether the nearest non-blank line before OR after it is a progress line.
    prev_bar = [False] * len(raw_lines)
    last_was_bar = False
    for i in range(len(raw_lines)):
        if is_blank[i]:
            prev_bar[i] = last_was_bar
        else:
            last_was_bar = keys[i] is not None

    next_bar = [False] * len(raw_lines)
    upcoming_is_bar = False
    for i in range(len(raw_lines) - 1, -1, -1):
        if is_blank[i]:
            next_bar[i] = upcoming_is_bar
        else:
            upcoming_is_bar = keys[i] is not None

    slots: list[str | None] = []
    active_bars: dict[str, int] = {}
    completed_bars: set[str] = set()

    for i, line in enumerate(raw_lines):
        if is_blank[i]:
            if prev_bar[i] or next_bar[i]:
                continue
            slots.append('')
            continue

        stripped = line.strip()
        if _STAGE_RESET_RE.match(stripped):
            active_bars.clear()
            completed_bars.clear()

        pk = keys[i]
        if pk is not None:
            key, is_done = pk
            # If a bar already hit 100% and restarts at <100% (new stage without explicit divider), start a fresh entry.
            if key in completed_bars and not is_done:
                active_bars.pop(key, None)
                completed_bars.discard(key)
            # Move updated bar to the current tail (emulates terminal tqdm.write() keeping live bars at the bottom).
            if key in active_bars:
                slots[active_bars[key]] = None
            active_bars[key] = len(slots)
            slots.append(line.rstrip())
            if is_done:
                completed_bars.add(key)
            continue

        # A normal log line after a completed pip/LFS bar seals it so the next download starts fresh.
        for done_key in [k for k in completed_bars if k.startswith(('pip:', 'lfs:'))]:
            active_bars.pop(done_key, None)
            completed_bars.discard(done_key)
        slots.append(line.rstrip())

    out: list[str] = []
    blank_streak = 0
    for item in slots:
        if item is None:
            continue
        if item == '':
            blank_streak += 1
            if blank_streak <= 1 and out:
                out.append('')
            continue
        blank_streak = 0
        out.append(item)

    while out and out[-1] == '':
        out.pop()
    return ('\n'.join(out) + '\n') if out else ''


def parse_progress(spec, text):
    result = {'stage': '启动评测框架', 'context': '', 'completed': None, 'total': None,
              'percent': None, 'unit': ''}
    dataset, bucket = '', ''

    def stage(name, context=''):
        result.update(stage=name, context=context, completed=None, total=None, percent=None, unit='')

    for line in ANSI.sub('', text).splitlines():
        ds = re.search(r'^\s*数据集:\s*(\S+)', line)
        bench = re.search(r'\[bench\].*\bbucket=(\S+)\s+parallel=(\d+)\s+number=(\d+)', line)
        if ds:
            dataset = ds[1]
            stage('加载数据集', dataset)
        elif bench:
            bucket = f'{bench[1]} · 并发 {bench[2]}'
            stage('准备压测', bucket)
        elif re.search(r'等待\s*\d+s\s*后重试|第\s*\d+/\d+\s*次尝试', line):
            stage('等待重试 / 重新执行', dataset or bucket)
        elif 'bucket cooldown' in line:
            stage('档位间冷却', bucket)
        elif '[report]' in line or '结果打包完成' in line or '评测完成!' in line or '[done] 结果目录:' in line:
            stage('整理结果与报告', dataset or bucket)
        match = COUNTER.search(line)
        if not match:
            continue
        kind, label, remainder = match.groups()
        if kind == 'Evaluating':
            dataset = label
        context = dataset if spec['mode'] == 'eval' else bucket
        if spec['mode'] == 'eval' and dataset in spec.get('datasets', []):
            context = f"{dataset} · 数据集 {spec['datasets'].index(dataset) + 1}/{len(spec['datasets'])}"
        if spec['mode'] == 'perf' and not context:
            parallel = re.search(r'parallel_(\d+)', label)
            context = '并发 ' + parallel[1] if parallel else label
        stage(STAGES[kind][0], context)
        result['unit'] = STAGES[kind][1]
        count = re.search(r'\b(\d[\d,]*)\s*/\s*(\d[\d,]*)\b', remainder)
        if count:
            completed, total = (int(v.replace(',', '')) for v in count.groups())
            if total > 0 and 0 <= completed <= total:
                # Native text rounds 593/594 to 100%; use the actual counts instead.
                result.update(completed=completed, total=total,
                              percent=math.floor(1000 * completed / total) / 10)
    return result


def task_progress(task, folder):
    status = task['status']
    text = ''
    if status not in ('queued', 'succeeded'):
        try:
            with (folder / 'run.log').open('rb') as file:
                file.seek(0, 2)
                file.seek(max(0, file.tell() - 128_000))
                text = file.read().decode(errors='replace')
        except FileNotFoundError:
            pass
    result = parse_progress(task['spec'], text)
    if task['spec']['mode'] == 'consistency':
        for file in (folder / 'work/consistency/results/progress.json', folder / 'artifacts/consistency/progress.json'):
            if file.is_file():
                try:
                    progress = json.loads(file.read_text())
                    total = progress['total']
                    result.update(stage=progress['stage'], completed=progress['completed'], total=total, unit='个用例',
                                  percent=round(100 * progress['completed'] / total, 1) if total else None,
                                  context=f"已发出 {progress['requests_sent']} 次请求 / 最多 {progress['planned_requests']} 次")
                except (ValueError, KeyError): pass
                break
    if status == 'queued':
        result.update(stage='等待任务启动', percent=None)
    elif status == 'succeeded':
        result.update(stage='测试完成', percent=100)
    elif status in ('partial', 'early_stopped'):
        result.update(stage='部分完成' if status == 'partial' else '已按成功率阈值早停', percent=None)
    elif status in ('failed', 'interrupted'):
        result['stage'] = ('测试失败' if status == 'failed' else '任务已中断') + ' · ' + result['stage']
    result['active'] = status in ('queued', 'running')
    result['elapsed_seconds'] = 0
    if task.get('started'):
        try:
            start = datetime.fromisoformat(task['started'])
            end = datetime.fromisoformat(task['finished']) if task.get('finished') else datetime.now(timezone.utc)
            result['elapsed_seconds'] = max(0, int((end - start).total_seconds()))
        except (ValueError, TypeError):
            pass
    return result


def perf_stages(root):
    """Read only driver events and the matching stage summaries, never model payloads."""
    stages = {}
    stopped = set()
    for log in [*root.glob('_group_*/stages.jsonl'), *root.glob('perf-*/stages.jsonl')]:
        for line in log.read_text().splitlines():
            try:
                event = json.loads(line)
                key = (event['bucket'], event['parallel'])
                if event['state'] == 'threshold':
                    stopped.add(event['bucket'])
                    if key in stages:
                        stages[key]['threshold'] = True
                else:
                    stages[key] = event
            except (ValueError, KeyError, TypeError):
                continue
    for (bucket, parallel), stage in stages.items():
        if stage['state'] == 'planned':
            stage['state'] = 'early_stopped' if bucket in stopped else 'not_run'
            continue
        suffix = f"parallel_{parallel}_number_{stage['planned']}/benchmark_summary.json"
        file = next(root.glob(f'perf-{bucket}-*/**/{suffix}'), None)
        if file:
            try:
                doc = json.loads(file.read_text())
                stage.update(actual=int(doc['Total Requests']), success=int(doc['Success Requests']))
            except (OSError, ValueError, TypeError, OverflowError, KeyError):
                pass
        if stage['state'] == 'completed' and stage.get('actual', 0) < stage['planned']:
            stage['state'] = 'incomplete'
    return list(stages.values())


def perf_outcome(stages, code):
    completed = [s for s in stages if s['state'] == 'completed']
    if not completed:
        return 'failed', '所有并发阶段均未正常完成'
    if code or any(s['state'] not in ('completed', 'early_stopped') for s in stages):
        return 'partial', f'仅有 {len(completed)}/{len(stages)} 个阶段完成，请核对阶段清单和日志'
    if any(s.get('threshold') or s['state'] == 'early_stopped' for s in stages):
        return 'early_stopped', '触发成功率早停阈值，已保留完成阶段'
    return 'succeeded', ''
