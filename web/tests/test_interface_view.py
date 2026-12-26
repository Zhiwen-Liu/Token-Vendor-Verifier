"""Progressive online views must keep the same saved evidence as offline exports."""
import json
import re

from tvv.consistency import report
from web.tests.test_review_regressions import BASIC, STREAM, record
from web.tests.test_versioned_baselines import console


def test_online_fragments_are_lazy_fresh_and_complete(console, monkeypatch):
    client, store, _ = console
    task, _ = record(console[:2], 'sample', cases=(BASIC, STREAM))
    base = '/api/tasks/' + task['id'] + '/interface-'
    path = store.directory / 'tasks' / task['id'] / 'artifacts/consistency' / (STREAM + '.json')
    saved = json.loads(path.read_text())
    ev = saved['evidence'][0]
    ev['request']['messages'][0]['content'] = 'REQUEST_MARKER'
    ev['raw'] = 'RESPONSE_MARKER\r\n{"authorization":"private-marker"}'
    ev['fallback_attempt'] = dict(ev, raw='FALLBACK_MARKER')
    path.write_text(json.dumps(saved))
    renders = []
    render = report.render

    def counted(*args, **kwargs):
        renders.append(1)
        return render(*args, **kwargs)

    monkeypatch.setattr(report, 'render', counted)
    online = base + 'report?embedded=1'
    first = client.get(online)
    assert first.status_code == 200
    assert client.get(online).text == first.text and len(renders) == 1
    version = re.search(r'data-wire-version="([0-9a-f]{64})"', first.text)[1]
    details = base + 'details?version=' + version
    assert 'REQUEST_MARKER' not in first.text and 'RESPONSE_MARKER' not in first.text
    assert first.text.count('<div class="wire-evidence">') == 1
    second = client.get(details + '&number=2').json()['2']
    assert 'REQUEST_MARKER' in second['body'] and 'RESPONSE_MARKER' not in second['body']
    assert 'raw' not in second
    response = client.get(details + '&number=2&response=1').json()['2']['raw']['1']
    assert 'RESPONSE_MARKER&#13;\n' in response and 'private-marker' not in response
    assert 'FALLBACK_MARKER' not in response
    bulk = client.get(details + '&number=0').json()
    assert set(bulk) == {'1', '2'}
    assert bulk['2']['body'] == second['body'] and bulk['2']['raw']['1'] == response
    assert 'FALLBACK_MARKER' in bulk['2']['raw']['2']
    assert client.get(details + '&number=3').status_code == 404
    assert client.get(details + '&number=2&response=999').status_code == 404
    assert client.get(details + '&number=-1').status_code == 400
    for suffix in ('', '?embedded=1&download=1'):
        html = client.get(base + 'report' + suffix).text
        assert 'REQUEST_MARKER' in html and 'RESPONSE_MARKER' in html and 'FALLBACK_MARKER' in html
        assert 'private-marker' not in html and 'data-wire-version=' not in html
    ev['raw'] = 'NEW_MARKER'
    path.write_text(json.dumps(saved))
    assert client.get(details + '&number=2').status_code == 409
    assert version not in client.get(online).text
    store.execute("UPDATE tasks SET status='running' WHERE id=?", (task['id'],))
    assert 'data-wire-version=' not in client.get(online).text
    assert client.get(details + '&number=2').status_code == 409
