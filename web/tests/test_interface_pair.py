"""Direct comparison: independent sides, truthful outcomes, preserved evidence."""
import asyncio
from copy import deepcopy
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from thvv.consistency.catalog import normalize, plan
from thvv.consistency.runner import execute_pair
from thvv.consistency.report import render
from web import connectivity, engine
from web.app import publish_artifacts
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app
from web.tests.test_interface import response, transport

A = {'id': 'a', 'name': '原厂', 'url': 'http://a.fixture/v1'}
B = {'id': 'b', 'name': '候选', 'url': 'http://b.fixture/v1'}


def pair_spec(cases=None):
    return normalize(dict(mode='consistency', object_id='a', model='alias-a',
                          target_b=dict(object_id='b', model='alias-b', provider_name='供应商B'),
                          case_ids=cases or ['openai__text'], options={'provider-name': '供应商A'}))


def test_pair_defaults_and_missing_second_target():
    s = pair_spec(['openai__text', 'anthropic__tools_roundtrip'])
    assert s['options']['operation'] == 'direct'
    assert s['options']['timeout'] == '300'
    assert plan(s)['requests_max'] == 6
    for b in [None, {}, {'object_id':'b', 'model':' '}]:
        with pytest.raises(ValueError, match='平台 B'):
            normalize(dict(model='a', case_ids=['text'], target_b=b))


@pytest.mark.parametrize('protocol', ['openai', 'anthropic', 'responses'])
def test_two_sides_start_together_and_keep_own_tool_ids(protocol, tmp_path):
    async def run():
        arrived, release, seen = set(), asyncio.Event(), {'a':[], 'b':[]}
        def fixture(side):
            async def handle(req):
                body=json.loads(req.content); seen[side].append(body)
                assert body['model']=='alias-'+side
                header='x-api-key' if protocol=='anthropic' else 'authorization'
                assert req.headers[header]==('key-'+side if protocol=='anthropic' else 'Bearer key-'+side)
                if len(seen[side])==1:
                    arrived.add(side)
                    if len(arrived)==2: release.set()
                    await asyncio.wait_for(release.wait(), .5)
                    data=response(protocol,'',['north'])
                    data=json.loads(json.dumps(data).replace('call-north','call-'+side))
                else:
                    raw=json.dumps(body)
                    assert 'call-'+side in raw and 'call-'+('b' if side=='a' else 'a') not in raw
                    assert 'cobalt-4e61' in raw
                    data=response(protocol,'cobalt-4e61')
                return httpx.Response(200,json=data)
            return httpx.MockTransport(handle)
        result=await execute_pair(pair_spec([protocol+'__tools_roundtrip']), A,B,('key-a','key-b'),tmp_path,(fixture('a'),fixture('b')))
        assert result['counts']=={'consistent':1}
        assert result['requests_sent']==result['planned_requests']==4
        assert all(len(rows)==2 for rows in seen.values())
    asyncio.run(run())


@pytest.mark.parametrize('change,expected', [('usage_count','consistent'),('finish','different'),('missing_role','different'),('both_fail','consistent'),('error_code','consistent'),('content_null','different')])
def test_comparison_uses_a_observed_behavior_instead_of_preset_pass(change,expected,tmp_path):
    cases=['openai__invalid_limit'] if change=='error_code' else ['openai__tools'] if change=='content_null' else None
    s=pair_spec(cases)
    def modify(data):
        if change=='usage_count': data['usage']['prompt_tokens']=42
        elif change=='finish': data['choices'][0]['finish_reason']='length'
        elif change=='missing_role': data['choices'][0]['message'].pop('role')
        elif change=='both_fail': data['choices'][0]['message']['content']='wrong'
        elif change=='content_null': data['choices'][0]['message']['content']=None
    ta=transport('openai',mutate=modify if change=='both_fail' else None)
    tb=transport('openai',mutate=modify)
    if change=='error_code':
        def error(code):
            return httpx.MockTransport(lambda r:httpx.Response(400,json={'error':{'type':'invalid_request','code':code,'message':'bad input'}}))
        ta,tb=error('invalid_argument'),error('unsupported_parameter')
    report=asyncio.run(execute_pair(s,A,B,('',''),tmp_path,(ta,tb)))
    assert report['counts']=={expected:1}
    row=report['cases'][0]
    if change=='both_fail':
        assert row['platform_a']['verdict']==row['platform_b']['verdict']=='fail'
    if change=='content_null':
        assert row['platform_a']['verdict']==row['platform_b']['verdict']=='pass'
        assert any(d['id']=='step1.content_type' for d in row['comparison']['differences'])
    # Every result, including a missing required field, must remain serializable.
    assert json.loads((tmp_path/'summary.json').read_text())['status']=='completed'


def test_pair_cancellation_keeps_one_side_evidence(tmp_path):
    async def run():
        entered=asyncio.Event()
        async def slow(req):
            entered.set(); await asyncio.sleep(10)
        task=asyncio.create_task(execute_pair(pair_spec(),A,B,('',''),tmp_path,(transport('openai'),httpx.MockTransport(slow))))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
    asyncio.run(run())
    report=json.loads((tmp_path/'summary.json').read_text())
    row=json.loads((tmp_path/'openai__text.json').read_text())
    assert report['status']=='interrupted' and report['counts']=={'inconclusive':1}
    assert len(row['platform_a']['evidence'])==1 and not row['platform_b']['evidence']
    assert json.loads((tmp_path/'progress.json').read_text())['completed']==0


def test_pair_secrets_redacted_and_report_escapes_evidence(tmp_path):
    def modify(data): data['choices'][0]['message']['content']='<script>alert(1)</script> secret-A secret-B'
    s=pair_spec()
    asyncio.run(execute_pair(s,A,B,('secret-A','secret-B'),tmp_path,(transport('openai'),transport('openai',mutate=modify))))
    before={p.name:p.read_bytes() for p in tmp_path.glob('*.json')}
    html=render(tmp_path,{'id':'fixture-task','spec':s,'object':A,'target_b':B})
    assert '供应商A' in html and '供应商B' in html
    assert '平台 A 实际' in html and '平台 B 实际' in html and '实际请求' in html
    assert '<script>alert(1)' not in html and '&lt;script&gt;alert(1)' in html
    assert '[REDACTED]' in html and 'secret-A' not in html and 'secret-B' not in html
    assert before=={p.name:p.read_bytes() for p in tmp_path.glob('*.json')}
    assert all(b'secret-A' not in data and b'secret-B' not in data for data in before.values())


def test_pair_web_connectivity_replay_and_report(tmp_path,monkeypatch):
    calls=[]
    monkeypatch.setattr(connectivity,'check',lambda *args:(calls.append(args) or {'ready':True}))
    app=create_app(tmp_path/'store',run_jobs=False)
    with AuthenticatedClient(app,headers=HEADERS) as client:
        a=client.post('/api/objects',json={**{k:A[k] for k in ('name','url')},'api_key':'secret-A'}).json()
        b=client.post('/api/objects',json={**{k:B[k] for k in ('name','url')},'api_key':'secret-B'}).json()
        payload={'mode':'consistency','object_id':a['id'],'model':'alias-a',
                 'target_b':{'object_id':b['id'],'model':'alias-b','provider_name':'供应商B'},
                 'case_ids':['openai__text','anthropic__tools_roundtrip','responses__json'],'options':{}}
        created=client.post('/api/tasks',json=payload)
        assert created.status_code==201,created.text
        task=created.json(); folder=app.state.store.directory/'tasks'/task['id']
        assert [(v[0],v[1],v[2],v[3]) for v in calls]==[(target['url'],model,p,key) for target,model,key in [(a,'alias-a','secret-A'),(b,'alias-b','secret-B')] for p in ['openai','anthropic','responses']]
        assert 'secret-' not in created.text
        private=app.state.store.task(task['id'],private=True)
        command,env=engine.prepare_run(task,folder/'work',private['secrets'])
        assert env['TVV_INTERFACE_KEY']=='secret-A' and env['TVV_INTERFACE_KEY_B']=='secret-B'
        assert 'secret-' not in (folder/'work/consistency/input.json').read_text()
        def route(req):
            protocol={'/v1/chat/completions':'openai','/v1/messages':'anthropic','/v1/responses':'responses'}[req.url.path]
            return transport(protocol).handle_request(req)
        report=asyncio.run(execute_pair(task['spec'],a,b,('secret-A','secret-B'),folder/'work/consistency/results',(httpx.MockTransport(route),httpx.MockTransport(route))))
        assert report['counts']=={'consistent':3}
        publish_artifacts(folder/'work',folder/'artifacts',private['secrets'])
        app.state.store.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(task['id'],))
        page=client.get('/api/tasks/'+task['id']+'/interface-report')
        assert page.status_code==200 and 'sandbox allow-scripts' in page.headers['content-security-policy']
        assert page.headers['x-frame-options']=='SAMEORIGIN'
        assert client.get('/').headers['x-frame-options']=='DENY'
        assert '平台 B 实际' in page.text and 'secret-' not in page.text
        client.delete('/api/objects/'+a['id']); client.delete('/api/objects/'+b['id'])
        calls.clear()
        check=client.post('/api/connectivity',json={'object_id':b['id'],'model':'alias-b','protocol':'openai','side':'b','replay_id':task['id']})
        assert check.status_code==200 and calls==[(b['url'],'alias-b','openai','secret-B')]
        replay=client.post('/api/tasks/'+task['id']+'/replay',json=payload)
        assert replay.status_code==201,replay.text
        assert replay.json()['target_b']==task['target_b']
        assert app.state.store.task(replay.json()['id'],private=True)['secrets']['api_key_b']=='secret-B'
    with TestClient(app) as guest:
        assert guest.get('/api/tasks/'+task['id']+'/interface-report').status_code==401
