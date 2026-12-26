"""Progressive display for the console only. Offline exports remain self-contained."""
from collections import OrderedDict
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock

from fastapi import HTTPException

from tvv.consistency import evidence, report


def revision(directory: Path, task: dict) -> str:
    # Check the files themselves: replacing an exchange need not rewrite the summary.
    files = []
    for path in directory.glob('*.json'):
        stat = path.lstat()
        files.append((path.name, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    key = (str(directory), task, sorted(files))
    return sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


class ReportViews:
    """Bounded, per-console cache. Never cache raw exchanges or active jobs."""
    def __init__(self, limit=8 * 1024 * 1024):
        self.limit = limit
        self.pages = OrderedDict()
        self.lock = Lock()
        self.size = 0

    def page(self, directory, task):
        version = revision(directory, task)
        with self.lock:
            if version in self.pages:
                self.pages.move_to_end(version)
                return self.pages[version]
        html = report.render(directory, task, online=version).encode()
        if version != revision(directory, task):
            raise HTTPException(409, '报告已更新，请重新打开')
        if len(html) <= self.limit:
            with self.lock:
                if version not in self.pages:
                    while self.size + len(html) > self.limit:
                        self.size -= len(self.pages.popitem(last=False)[1])
                    self.pages[version] = html
                    self.size += len(html)
        return html


def details(directory, task, version, number, response):
    """Positive numbers address one saved row. Printing requests every row at once."""
    if number < 0 or response < 0 or (response and not number):
        raise HTTPException(400, '用例或响应编号无效')
    if version != revision(directory, task):
        raise HTTPException(409, '报告已更新，请重新打开')
    summary, _, rows = report.load_report(directory, task, number=number)
    if not rows:
        raise HTTPException(404, '找不到该用例')
    paired = summary.get('operation') != 'record'
    result = {}
    for index, (case, a, b) in enumerate(rows, number or 1):
        item = result[index] = {}
        if not response:
            item['body'] = report.case_body(case, a, b, paired, *report.case_explanation(case, a, b, paired),
                                            defer_raw=True)
        if response or not number:
            item['raw'] = {n: evidence.response_code(role, ev)
                           for n, (role, ev) in enumerate(evidence.responses(a, b, paired), 1)
                           if not response or n == response}
            if response and not item['raw']:
                raise HTTPException(404, '找不到该响应')
    if version != revision(directory, task):
        raise HTTPException(409, '报告已更新，请重新打开')
    return result
