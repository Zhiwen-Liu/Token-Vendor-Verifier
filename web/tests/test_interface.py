"""Protocol evidence, comparisons, and integration with existing task lifecycle."""
import asyncio
from copy import deepcopy
import json
import shutil
from pathlib import Path

import httpx
import pytest

from thvv.consistency.catalog import catalog, normalize, signature
from thvv.consistency import VERSION
from thvv.consistency.checks import compare, evaluate
from thvv.consistency.runner import execute, save
from thvv.consistency.wire import capture, continuation, request_body, stream_result
from web import connectivity, engine, interface
from web.app import publish_artifacts
from web.tests.auth_helpers import AuthenticatedClient, HEADERS, create_app


def spec(protocol='openai', cases=None, **options):
    options.setdefault('operation', 'record')  # Explicit legacy fixtures; new tasks default to direct comparison.
    return normalize(dict(mode='consistency', model='model-alias', protocol=protocol,
                          case_ids=cases or ['text'], options=options))


def response(protocol, text='OK', calls=None):
    if protocol == 'openai':
        message = {'role': 'assistant', 'content': text}
        if calls:
            message['tool_calls'] = [{'id': 'call-'+s, 'type': 'function', 'function': {'name': 'read_slot', 'arguments': json.dumps({'slot': s})}} for s in calls]
        return dict(id='chat-id', model='model-alias', object='chat.completion',
                    choices=[{'index': 0, 'message': message, 'finish_reason': 'tool_calls' if calls else 'stop'}],
                    usage=dict(prompt_tokens=10, completion_tokens=2, total_tokens=12))
    if protocol == 'anthropic':
        content = [{'type': 'tool_use', 'id': 'call-'+s, 'name': 'read_slot', 'input': {'slot': s}} for s in calls] if calls else [{'type': 'text', 'text': text}]
        return dict(id='msg-id', model='model-alias', type='message', role='assistant', content=content,
                    stop_reason='tool_use' if calls else 'end_turn', usage={'input_tokens': 10, 'output_tokens': 2})
    output = [{'type': 'function_call', 'id': 'item-'+s, 'call_id': 'call-'+s, 'name': 'read_slot', 'arguments': json.dumps({'slot': s})} for s in calls] if calls else [
        {'type': 'message', 'id': 'item-text', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}]
    return dict(id='resp-id', object='response', model='model-alias', status='completed', output=output, usage={'input_tokens': 10, 'output_tokens': 2})


def transport(protocol, *, mutate=None, seen=None):
    def handler(request):
        body = json.loads(request.content)
        if seen is not None: seen.append(body)
        limit = body.get('max_tokens', body.get('max_output_tokens'))
        if limit == 'invalid-integer' or not ('input' in body or 'messages' in body):
            return httpx.Response(400, json={'error': {'type': 'invalid_request', 'message': 'bad input'}})
        is_result = body.get('tool_choice') in ('none',) or body.get('tool_choice') == {'type': 'none'}
        serialized = json.dumps(body)
        if is_result:
            text = 'cobalt-4e61|maple-993b' if 'call-south' in serialized else 'cobalt-4e61'
            data = response(protocol, text)
        elif body.get('tools'):
            data = response(protocol, '', ['north', 'south'] if 'twice' in serialized else ['north'])
        elif 'AX739516' in serialized:
            data = response(protocol, 'AX739516|BY624810')
        elif 'single key ok' in serialized:
            data = response(protocol, '{"ok":true}')
        else:
            data = response(protocol)
        if mutate: mutate(data)
        return httpx.Response(200, json=data)
    return httpx.MockTransport(handler)


@pytest.mark.parametrize('protocol', ['openai', 'anthropic', 'responses'])
def test_record_compare_and_changed_field(protocol, tmp_path):
    s = spec(protocol, ['text', 'json', 'history', 'invalid_limit', 'missing_input'])
    official = asyncio.run(execute(s, 'http://fixture/v1', '', tmp_path/'official', transport=transport(protocol)))
    assert all(c['verdict'] == 'pass' and c['reference_usable'] for c in official['cases'])
    s['options'].update(operation='compare', reference='official')
    candidate = asyncio.run(execute(s, 'http://fixture/v1', '', tmp_path/'candidate', official, transport(protocol)))
    assert candidate['counts'] == {'consistent': 5}
    different = asyncio.run(execute(s, 'http://fixture/v1', '', tmp_path/'different', official,
                                   transport(protocol, mutate=lambda d: d.pop('usage'))))
    assert different['counts']['different'] == 3
    assert different['status'] == 'completed'


@pytest.mark.parametrize('protocol', ['openai', 'anthropic', 'responses'])
@pytest.mark.parametrize('case_id', ['tools_roundtrip', 'parallel_tools'])
def test_real_tool_ids_and_fixed_outputs(protocol, case_id, tmp_path):
    seen=[]
    report = asyncio.run(execute(spec(protocol,[case_id]), 'http://fixture', '', tmp_path,
                                 transport=transport(protocol,seen=seen)))
    assert report['cases'][0]['verdict'] == 'pass', report['cases'][0]
    assert len(seen) == 2
    for body in seen:
        if protocol == 'anthropic':
            assert body['max_tokens'] == 2048
        else:
            assert 'max_tokens' not in body and 'max_output_tokens' not in body
    assert 'call-north' in json.dumps(seen[1]) and 'cobalt-4e61' in json.dumps(seen[1])
    if case_id == 'parallel_tools': assert 'call-south' in json.dumps(seen[1])


def sse(rows):
    return ''.join(('event: '+event+'\n' if event else '')+'data: '+(json.dumps(data,ensure_ascii=False) if isinstance(data,dict) else data)+'\n\n' for event,data in rows)


def test_interleaved_stream_tools_keep_arguments_separate():
    def chunk(calls): return ('',{'choices':[{'index':0,'delta':{'tool_calls':calls}}]})
    raw=sse([chunk([{'index':0,'id':'a','function':{'name':'read_slot','arguments':'{"slot":'}},
                    {'index':1,'id':'b','function':{'name':'read_slot','arguments':'{"slot":'}}]),
             chunk([{'index':1,'function':{'arguments':'"south"}'}}, {'index':0,'function':{'arguments':'"north"}'}}]),
             ('',{'choices':[{'index':0,'delta':{},'finish_reason':'tool_calls'}]}), ('','[DONE]')])
    result=stream_result('openai',raw)
    assert result['terminal']
    assert [c['arguments'] for c in result['calls']] == [{'slot':'north'},{'slot':'south'}]
    assert not stream_result('openai',raw.replace('data: [DONE]\n\n',''))['terminal']
    assert not stream_result('openai',raw.rstrip())['terminal']


@pytest.mark.parametrize('protocol', ['anthropic','responses'])
def test_native_stream_tool_events(protocol):
    if protocol=='anthropic':
        rows=[('message_start',{'message':response(protocol)}),
              ('content_block_start',{'index':0,'content_block':{'type':'tool_use','id':'a','name':'read_slot','input':{}}}),
              ('content_block_delta',{'index':0,'delta':{'type':'input_json_delta','partial_json':'{"slot":"north"}'}}),
              ('message_delta',{'delta':{'stop_reason':'tool_use'},'usage':{'output_tokens':4}}),('message_stop',{})]
    else:
        rows=[('response.created',{'response':response(protocol)}),
              ('response.output_item.added',{'output_index':0,'item':{'type':'function_call','call_id':'a','name':'read_slot','arguments':''}}),
              ('response.function_call_arguments.delta',{'output_index':0,'delta':'{"slot":"north"}'}),
              ('response.completed',{'response':response(protocol,'',['north'])})]
    result=stream_result(protocol,sse(rows))
    assert result['terminal'] and result['calls'][0]['arguments']=={'slot':'north'}


def test_deadline_is_total_and_never_retries():
    count=[]
    async def handler(request):
        count.append(1);await asyncio.sleep(.1)
        return httpx.Response(200,json=response('openai'))
    result=asyncio.run(capture('http://fixture','', 'openai',{},.01,httpx.MockTransport(handler)))
    assert not result['complete'] and '超时' in result['error'] and count==[1]


@pytest.mark.parametrize('status',[401,403,429,500])
def test_service_error_never_becomes_valid_reference(status):
    ev=asyncio.run(capture('http://fixture','', 'openai',{},1,httpx.MockTransport(lambda r:httpx.Response(status,json={'error':{'message':'unavailable'}}))))
    result=evaluate('openai',catalog()[0],[ev])
    assert result['verdict']=='unknown' and not result['reference_usable']


def test_secrets_redacted_without_corrupting_json(tmp_path):
    file=tmp_path/'evidence.json'
    save(file,{'ok':True,'text':'key=true','nested':['true']},'true')
    data=json.loads(file.read_text())
    assert data=={'ok':True,'text':'key=[REDACTED]','nested':['[REDACTED]']}


def test_model_rules_and_request_signatures():
    assert all(c['group']=='common' for c in catalog())
    rows=catalog('glm_flash','openai')
    assert any(c['group']=='special' and c['id']=='openai__glm_usage_chunks' for c in rows)
    assert not any(c['id'].endswith('__glm_usage_chunks') for c in catalog('glm_flash','responses'))
    a=spec();b=spec();b['model']='different-deployment-alias'
    assert signature(a,catalog()[0])==signature(b,catalog()[0])
    b['options']['timeout']='120'
    b['options']['provider-name']='候选供应商'
    b['protocol']='responses'  # A legacy/global value must not change a bound case.
    assert signature(a,catalog()[0])==signature(b,catalog()[0])
    assert request_body(a,catalog()[0])==request_body({**b,'model':a['model']},catalog()[0])
    changed=deepcopy(catalog()[0]);changed['overrides']={'max_tokens':16}
    assert signature(a,catalog()[0])!=signature(a,changed)


@pytest.mark.parametrize('protocol', ['openai', 'anthropic', 'responses'])
def test_case_limits_preserve_omission_and_invalid_input(protocol):
    s=spec(protocol)
    for item in catalog(protocol=protocol):
        body=request_body(s,item)
        field='max_output_tokens' if protocol=='responses' else 'max_tokens'
        if item['kind']=='invalid_limit':
            assert body[field]=='invalid-integer'
        elif item['kind']=='report':
            assert (field in body)==item['output_limit']['sent']
            if field in body: assert body[field]==item['output_limit']['value']
        elif protocol=='anthropic':
            assert type(body[field]) is int and body[field] > 0
        else:
            assert field not in body
        display=item['output_limit']
        assert display['field']==field and display['sent']==(field in body)
        if field in body: assert display['value']==body[field]
    assert 'output_tokens' not in interface.metadata()['defaults']
    with pytest.raises(ValueError, match='输出上限已由各用例定义'):
        spec(protocol, **{'output-tokens':'512'})


@pytest.mark.parametrize('protocol', ['openai', 'anthropic', 'responses'])
@pytest.mark.parametrize('limit', [10, 16, 1024, None, 'invalid-integer'])
def test_explicit_case_limit_is_never_replaced_or_coerced(protocol,limit):
    field='max_output_tokens' if protocol=='responses' else 'max_tokens'
    item={'kind':'text', 'protocol':protocol, 'overrides':{field:limit}}
    assert request_body(spec(protocol),item)[field]==limit


def test_model_specific_budgets_match_report_requests():
    expected={'ds_cache':2048,'ds_thinking_off':200,
              'glm_usage_chunks':1024,'glm_usage_final':1024,'glm_clear_thinking':1024}
    for profile in ['deepseek_flash','glm_flash']:
        for protocol in ['openai','anthropic','responses']:
            s=spec(protocol,profile=profile)
            for item in catalog(profile,protocol):
                original_id=item['id'].split('__',1)[1]
                if original_id in expected:
                    body=request_body(s,item)
                    assert body['max_tokens']==expected[original_id]
                    assert item['output_limit']['value']==body['max_tokens']


def test_signature_includes_effective_request_template(monkeypatch):
    from thvv.consistency import wire
    item=catalog()[0];s=spec();before=signature(s,item)
    original=wire.request_body
    def changed_request(spec,item):
        body=original(spec,item)
        body['messages'][0]['content']='A changed request'
        return body
    monkeypatch.setattr(wire,'request_body',changed_request)
    assert signature(s,item)!=before


def test_console_reference_snapshot_survives_deletion_and_checks_conditions(tmp_path, monkeypatch):
    monkeypatch.setattr(connectivity,'check',lambda *args:{'ready':True})
    monkeypatch.setattr(engine,'readiness',lambda:pytest.fail('must not require EvalScope'))
    app=create_app(tmp_path/'store',run_jobs=False)
    with AuthenticatedClient(app,headers=HEADERS) as client:
        store=app.state.store
        obj=client.post('/api/objects',json={'name':'fixture','url':'http://fixture/v1','api_key':'fixture-secret'}).json()
        body=dict(mode='consistency',object_id=obj['id'],model='alias',protocol='openai',case_ids=['text'],options={'operation':'record','provider-name':'原厂-A'})
        created=client.post('/api/tasks',json=body)
        assert created.status_code==201,created.text
        record=created.json();folder=store.directory/'tasks'/record['id']
        asyncio.run(execute(record['spec'],obj['url'],'',folder/'work/consistency/results',transport=transport('openai')))
        publish_artifacts(folder/'work',folder/'artifacts',{})
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(record['id'],))
        assert client.get('/api/interface/references').json()[0]['case_ids']==['openai__text']
        assert client.get('/api/interface/references').json()[0]['provider_name']=='原厂-A'
        body['options']={'operation':'compare','reference':record['id'],'provider-name':'候选-B'}
        candidate=client.post('/api/tasks',json=body)
        assert candidate.status_code==201,candidate.text
        task=candidate.json();dest=store.directory/'tasks'/task['id']
        snapshot=json.loads((dest/'reference.json').read_text())
        assert snapshot['identity']['provider_name']=='原厂-A'
        assert task['spec']['options']['provider-name']=='候选-B'
        assert snapshot['cases'][0]['evidence'][0]['request']['model']=='alias'
        assert client.post('/api/tasks',json=body).status_code==409
        artifacts=dest/'artifacts/consistency';artifacts.mkdir(parents=True)
        shutil.copy2(dest/'reference.json',artifacts/'reference.json')
        store.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(task['id'],))
        assert client.delete('/api/tasks/'+record['id']).status_code==200
        replay=client.post('/api/tasks/'+task['id']+'/replay',json=body)
        assert replay.status_code==201,replay.text
        assert replay.json()['spec']['options']['provider-name']=='候选-B'
        store.execute("UPDATE tasks SET status='interrupted' WHERE id=?",(replay.json()['id'],))
        body['options']['output-tokens']='1024'
        rejected=client.post('/api/tasks/'+task['id']+'/replay',json=body)
        assert rejected.status_code==422 and '输出上限已由各用例定义' in rejected.text
        del body['options']['output-tokens']
        reference_file=artifacts/'reference.json'
        snapshot['rules_version']='2'
        reference_file.write_text(json.dumps(snapshot))
        rejected=client.post('/api/tasks/'+task['id']+'/replay',json=body)
        assert rejected.status_code==422 and '请重新采集原厂参考' in rejected.text
        assert client.get('/api/tasks/'+task['id']).status_code==200
        snapshot['rules_version']=VERSION
        snapshot['cases'][0]['signature']='changed-request'
        reference_file.write_text(json.dumps(snapshot))
        rejected=client.post('/api/tasks/'+task['id']+'/replay',json=body)
        assert rejected.status_code==422 and '条件已变化' in rejected.text


def test_protocol_endpoints_and_parameter_validation():
    assert engine.endpoint('https://fixture/v1/responses','responses')=='https://fixture/v1/responses'
    with pytest.raises(ValueError): normalize(dict(model='x',case_ids=['ds_cache'],options={'profile':'generic'}))
    with pytest.raises(ValueError): spec(timeout='0')
    assert spec()['options']['provider-name']=='unknown'
    assert spec(**{'provider-name':'  '})['options']['provider-name']=='unknown'
    assert spec(**{'provider-name':' 原厂-A_1.0 '})['options']['provider-name']=='原厂-A_1.0'
    with pytest.raises(ValueError,match='供应商名称'):
        spec(**{'provider-name':'<b>vendor</b>'})


def test_interruption_retains_first_tool_step(tmp_path):
    calls=[]
    async def handler(request):
        calls.append(1)
        if len(calls)==1: return httpx.Response(200,json=response('openai','',['north']))
        await asyncio.sleep(10)
        return httpx.Response(200,json=response('openai','cobalt-4e61'))
    async def run():
        task=asyncio.create_task(execute(spec(cases=['tools_roundtrip']),'http://fixture','',tmp_path,transport=httpx.MockTransport(handler)))
        for _ in range(100):
            if len(calls)==2: break
            await asyncio.sleep(.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
    asyncio.run(run())
    assert json.loads((tmp_path/'summary.json').read_text())['status']=='interrupted'
    assert len(json.loads((tmp_path/'openai__tools_roundtrip.json').read_text())['evidence'])==1


def test_stream_utf8_split_over_network_chunks():
    raw=sse([('',{'id':'a','model':'m','choices':[{'index':0,'delta':{'content':'青山|café|東京'}}]}),
             ('',{'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}),('','[DONE]')]).encode()
    class Bytes(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(0,len(raw),2): yield raw[i:i+2]
    ev=asyncio.run(capture('http://fixture','','openai',{'stream':True},1,
                         httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'text/event-stream'},stream=Bytes()))))
    assert ev['complete'] and ev['observed']['text']=='青山|café|東京'


def test_duplicate_json_keys_and_truncated_stream_are_not_reference():
    for raw,content_type in [('data: {"choices":[]}\n\n','text/event-stream'),('{"id":"a","id":"b"}','application/json')]:
        ev=asyncio.run(capture('http://fixture','','openai',{},1,httpx.MockTransport(
            lambda r:httpx.Response(200,headers={'content-type':content_type},content=raw))))
        result=evaluate('openai',catalog()[0],[ev])
        assert not result['reference_usable']


def test_request_plan_replay_uses_saved_reference(tmp_path, monkeypatch):
    # The plan path must apply exactly the same source snapshot policy as enqueue.
    app=create_app(tmp_path,run_jobs=False)
    calls=[]
    monkeypatch.setattr(interface,'reference_snapshot',lambda store,spec,source=None:calls.append(source))
    with AuthenticatedClient(app,headers=HEADERS) as client:
        payload={'mode':'consistency','model':'fixture','case_ids':['text'],'replay_id':'original',
                 'options':{'operation':'compare','reference':'deleted-original-reference'}}
        assert client.post('/api/interface/plan',json=payload).status_code==200
        assert calls==['original']


def test_usage_values_ignored_but_invalid_counts_differ(tmp_path):
    s=spec()
    ref=asyncio.run(execute(s,'http://fixture','',tmp_path/'ref',transport=transport('openai')))
    s['options'].update(operation='compare',reference='ref')
    for count, expected in [(42,'consistent'),(-1,'different')]:
        result=asyncio.run(execute(s,'http://fixture','',tmp_path/str(count),ref,
                         transport('openai',mutate=lambda d:d['usage'].update(prompt_tokens=count))))
        assert result['cases'][0]['comparison']['status']==expected


def test_boolean_and_integer_never_compare_as_same_json_value(tmp_path):
    s=spec(cases=['json'])
    ref=asyncio.run(execute(s,'http://fixture','',tmp_path/'ref',transport=transport('openai')))
    s['options'].update(operation='compare',reference='ref')
    def wrong_type(data): data['choices'][0]['message']['content']='{"ok":1}'
    result=asyncio.run(execute(s,'http://fixture','',tmp_path/'result',ref,transport('openai',mutate=wrong_type)))
    assert result['cases'][0]['verdict']=='fail'
    assert result['cases'][0]['comparison']['status']=='different'


def test_cases_own_protocol_and_legacy_selection_migrates():
    rows=catalog()
    assert len({c['id'] for c in rows})==len(rows)
    assert len([c for c in rows if c['kind']!='report'])==33
    assert len([c for c in rows if c['kind']=='report'])>300
    assert {c['protocol'] for c in rows}=={'openai','anthropic','responses'}
    for c in rows:
        assert c['id'].startswith(c['protocol']+'__')
        assert 'protocols' not in c and 'protocol_overrides' not in c
    for p in ['openai','anthropic','responses']:
        old=spec(p,['text','tools_roundtrip'])
        assert old['case_ids']==[p+'__text',p+'__tools_roundtrip']
        assert old['protocols']==[p] and 'protocol' not in old
    selected=['openai__text','anthropic__text','responses__text']
    mixed=spec('responses',selected)
    assert mixed['case_ids']==selected
    assert mixed['protocols']==['openai','anthropic','responses']


def test_mixed_protocol_requests_and_reference_subset(tmp_path,monkeypatch):
    monkeypatch.setattr(connectivity,'check',lambda *args:{'ready':True})
    app=create_app(tmp_path/'store',run_jobs=False)
    seen=[]
    def route(request):
        p={'/v1/chat/completions':'openai','/v1/messages':'anthropic','/v1/responses':'responses'}[request.url.path]
        seen.append((p,json.loads(request.content),dict(request.headers)))
        return transport(p).handle_request(request)
    with AuthenticatedClient(app,headers=HEADERS) as client:
        obj=client.post('/api/objects',json={'name':'mixed','url':'http://fixture/v1'}).json()
        payload={'mode':'consistency','model':'alias','object_id':obj['id'],
                 'case_ids':['openai__text','anthropic__tools_roundtrip','responses__text'],'options':{'operation':'record'}}
        created=client.post('/api/tasks',json=payload)
        assert created.status_code==201,created.text
        task=created.json();folder=app.state.store.directory/'tasks'/task['id']
        report=asyncio.run(execute(task['spec'],obj['url'],'fixture-key',folder/'work/consistency/results',transport=httpx.MockTransport(route)))
        assert all(c['verdict']=='pass' for c in report['cases'])
        assert [p for p,b,h in seen]==['openai','anthropic','anthropic','responses']
        assert seen[0][2]['authorization']=='Bearer fixture-key'
        assert seen[1][2]['x-api-key']=='fixture-key' and 'authorization' not in seen[1][2]
        assert seen[3][2]['authorization']=='Bearer fixture-key'
        assert 'messages' in seen[1][1] and 'input' in seen[3][1]
        assert seen[1][1]['max_tokens']==2048 and seen[2][1]['max_tokens']==2048
        assert 'max_tokens' not in seen[0][1] and 'max_output_tokens' not in seen[3][1]
        for id in payload['case_ids']: assert (folder/'work/consistency/results'/f'{id}.json').is_file()
        publish_artifacts(folder/'work',folder/'artifacts',{})
        app.state.store.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(task['id'],))
        reference=client.get('/api/interface/references').json()[0]
        assert reference['protocols']==['openai','anthropic','responses']
        payload.update(case_ids=['responses__text'],options={'operation':'compare','reference':task['id']})
        candidate=client.post('/api/tasks',json=payload)
        assert candidate.status_code==201,candidate.text
        comparison=candidate.json()
        assert comparison['spec']['protocols']==['responses']
        snapshot=json.loads((app.state.store.directory/'tasks'/comparison['id']/'reference.json').read_text())
        assert [c['id'] for c in snapshot['cases']]==['responses__text']
        result=asyncio.run(execute(comparison['spec'],obj['url'],'',tmp_path/'comparison',snapshot,httpx.MockTransport(route)))
        assert result['counts']=={'consistent':1}
        app.state.store.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(comparison['id'],))
        payload['case_ids']=['responses__history']
        rejected=client.post('/api/tasks',json=payload)
        assert rejected.status_code==422 and '参考缺失' in rejected.text


@pytest.mark.parametrize('fail_protocol',[None,'anthropic'])
def test_existing_connectivity_is_reused_once_per_selected_protocol(tmp_path,monkeypatch,fail_protocol):
    calls=[]
    def check(url,model,protocol,key):
        calls.append(protocol)
        return {'ready':protocol!=fail_protocol,'message':'fixture connectivity','elapsed_ms':1}
    monkeypatch.setattr(connectivity,'check',check)
    app=create_app(tmp_path,run_jobs=False)
    with AuthenticatedClient(app,headers=HEADERS) as client:
        obj=client.post('/api/objects',json={'name':'fixture','url':'http://fixture/v1'}).json()
        manual=client.post('/api/connectivity',json={'object_id':obj['id'],'model':'alias','protocol':'openai'})
        assert manual.status_code==200 and calls==['openai']
        calls.clear()
        payload={'mode':'consistency','object_id':obj['id'],'model':'alias','protocol':'responses',
                 'case_ids':['openai__text','openai__json','anthropic__text'],'options':{'operation':'record'}}
        result=client.post('/api/tasks',json=payload)
        assert calls==['openai','anthropic']
        if fail_protocol:
            assert result.status_code==409 and 'Messages' in result.text
            assert client.get('/api/tasks').json()==[]
        else:
            assert result.status_code==201,result.text
            assert result.json()['spec']['protocols']==['openai','anthropic']
