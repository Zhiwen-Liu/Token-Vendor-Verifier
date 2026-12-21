"""Record SSE event arrival times separately from parsing replayable response data."""


class EventClock:
    """Keep a timestamp for each complete SSE data event, not each HTTP read.

    A read may contain any number of events, or half of a line ending or a UTF-8
    character. Only the first five bytes of each line are needed to locate data.
    """

    def __init__(self):
        self.event_ms = []
        self._line = b''
        self._has_data = False
        self._cr = False

    def feed(self, chunk, elapsed_ms):
        if not chunk:
            return
        if self._cr and chunk.startswith(b'\n'):
            chunk = chunk[1:]
        self._cr = chunk.endswith(b'\r')
        lines = chunk.replace(b'\r\n', b'\n').replace(b'\r', b'\n').split(b'\n')
        for part in lines[:-1]:
            line = (self._line + part[:5])[:5]
            self._line = b''
            if line == b'data:':
                self._has_data = True
            elif not line and self._has_data:
                self.event_ms.append(elapsed_ms)
                self._has_data = False
        self._line = (self._line + lines[-1][:5])[:5]

    def timing(self, content_flags):
        if len(content_flags) != len(self.event_ms):
            return None
        content = [t for t, yes in zip(self.event_ms, content_flags) if yes]
        return {'event_ms': self.event_ms, 'content_ms': content}


def sequence_issues(protocol, rows):
    """Check ordering separately from aggregating text and tool arguments."""
    issues = []
    terminal = started = finished = False
    blocks, closed = set(), set()
    sequence = -1

    def flag(label):
        if label not in issues:
            issues.append(label)

    for event, data in rows:
        if terminal:
            if protocol == 'responses' and event == 'done':
                continue  # optional end-of-stream sentinel after response.completed
            if event not in ('ping', 'heartbeat'):
                flag('终止事件后仍有数据')
            continue
        if protocol == 'openai':
            if event == 'done':
                terminal = True
                continue
            for choice in data.get('choices') or []:
                if choice.get('index', 0) != 0:
                    continue
                if finished and (choice.get('delta') or choice.get('finish_reason')):
                    flag('finish_reason 后仍有增量或重复结束')
                finished |= bool(choice.get('finish_reason'))
        elif protocol == 'anthropic':
            if event == 'message_start':
                if started:
                    flag('重复 message_start')
                started = True
            if event.startswith(('message_', 'content_block_')) and not started:
                flag('缺少前置 message_start')
            idx = data.get('index')
            if event == 'content_block_start':
                if idx in blocks or idx in closed:
                    flag('重复内容块索引')
                blocks.add(idx)
            elif event in ('content_block_delta', 'content_block_stop'):
                if idx not in blocks:
                    flag('内容块未开始或已结束')
                if event == 'content_block_stop':
                    blocks.discard(idx)
                    closed.add(idx)
            elif event == 'message_delta':
                finished |= bool((data.get('delta') or {}).get('stop_reason'))
            elif event == 'message_stop':
                if blocks:
                    flag('内容块未关闭')
                terminal = True
            if finished and event.startswith('content_block_'):
                flag('stop_reason 后仍有内容块')
        else:
            number = data.get('sequence_number')
            if type(number) is int:
                if number <= sequence:
                    flag('事件序号乱序或重复')
                sequence = number
            if event == 'response.created':
                if started:
                    flag('重复 response.created')
                started = True
            if event.startswith('response.') and not started:
                flag('缺少前置 response.created')
            index = data.get('output_index')
            if event == 'response.output_item.added':
                if index in blocks or index in closed:
                    flag('重复输出项索引')
                blocks.add(index)
            elif event == 'response.output_item.done':
                if index not in blocks:
                    flag('输出项缺少起始事件')
                closed.add(index)
                blocks.discard(index)
            elif event.endswith('.delta') and index in closed:
                flag('输出项已结束后仍有增量')
            if event in ('response.completed', 'response.incomplete', 'response.failed'):
                terminal = True
    if not terminal:
        flag('缺少终止事件')
    return issues
