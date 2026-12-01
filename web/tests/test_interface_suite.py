"""Full source inventory plus behavioral tests for the new small interpreter."""
import asyncio
from collections import Counter
from copy import deepcopy
import hashlib
import json

import httpx
import pytest

from thvv.consistency import suite
from thvv.consistency.catalog import catalog, normalize, plan, signature
from thvv.consistency.checks import compare, evaluate
from thvv.consistency.runner import execute_pair
from thvv.consistency.wire import normalize as native, stream_result, request_body
from web.tests.test_interface import response, sse
from web.tests.test_interface_pair import A, B


def item(profile='glm_flash', row=1): return deepcopy(suite.definitions()[profile][row-1])


def spec(items, profile='glm_flash'):
    return normalize(dict(model='alias-a',object_id='a',target_b=dict(model='alias-b',object_id='b'),
                          case_ids=[r['id'] for r in items],options={'profile':profile}))


def ev(current, data=None, raw=None, status=200):
    p=current['protocol']; body=suite.request({'model':'fixture'},current)
    data=data or response(p)
    observed=stream_result(p,raw) if raw else native(p,data)
    return dict(request=body, status=status, raw=raw or json.dumps(data), url='http://fixture', error='',
                complete=not raw or observed['terminal'], wire_complete=True, stream=bool(raw), observed=observed)


def result(current, evidence):
    return dict(signature='fixed-fixture',**evaluate(current['protocol'],current,evidence))


def test_every_source_row_is_in_catalog_and_all_assets_ship():
    assert suite.readiness()['ready']
    manifest=json.loads((suite.ROOT/'manifest.json').read_text())
    for profile, count, groups in [('deepseek_flash',357,{'common':313,'special':44}),('glm_flash',322,{'common':287,'special':35})]:
        rows=suite.definitions()[profile]
        assert len(rows)==count
        assert {r['source_row'] for r in rows}==set(range(1,count+1))
        assert len({r['source_id'] for r in rows})==count
        assert Counter(r['group'] for r in rows)==groups
        available={r['id'] for r in catalog(profile)}
        assert all(r['id'] in available and len(r['checks'])>=2 for r in rows)
        for r in rows:
            for step in range(r['steps']):
                body=suite.request({'model':'deployment-alias'},r,step)
                encoded=json.dumps(body,ensure_ascii=False)
                assert body['model']=='deployment-alias'
                assert '已隐藏' not in encoded and '${model}' not in encoded
                assert 'authorization' not in encoded.lower() and 'api_key' not in encoded.lower()
    for name,digest in {**manifest['assets'],**manifest['definitions']}.items():
        assert hashlib.sha256((suite.ROOT/name).read_bytes()).hexdigest()==digest
    # Includes source PDFs and PNG/JPEG bytes; no download or model SDK.
    assert {p.suffix for p in suite.ROOT.iterdir()}>={'.pdf','.png','.jpg'}


@pytest.mark.parametrize('profile',['deepseek_flash','glm_flash'])
def test_every_declared_check_executes_on_a_complete_response(profile):
    for current in suite.definitions()[profile]:
        evidence=[ev(current) for _ in range(current['steps'])]
        output=result(current,evidence)
        assert output['reference_usable'],current['source_title']
        assert output['facts'],current['source_title']
        assert compare(output,output)['status']=='consistent'
        declared=[r for r in current['checks'] if 'HTTP' not in r['name']]
        assert len(output['checks'])>=len(declared)


def test_same_unexpected_field_matches_a_and_different_unexpected_field_does_not():
    current=item(row=6) # object
    a=response('openai');a['object']='unexpected-a'
    b=deepcopy(a);b['object']='unexpected-b'
    baseline=result(current,[ev(current,a)])
    assert compare(baseline,baseline)['status']=='consistent'
    diff=compare(result(current,[ev(current,b)]),baseline)
    assert diff['status']=='different' and any('report' in d['id'] for d in diff['differences'])


def test_field_dynamic_ids_and_token_values_are_not_literal_comparisons():
    for row,key in [(5,'id'),(14,'usage')]:
        current=item(row=row); a=response('openai');b=deepcopy(a)
        if key=='id':b[key]='another-request-id'
        else:b['usage']['prompt_tokens']=73
        assert compare(result(current,[ev(current,b)]),result(current,[ev(current,a)]))['status']=='consistent'
        b.pop(key)
        assert compare(result(current,[ev(current,b)]),result(current,[ev(current,a)]))['status']=='different'


def test_json_contract_extra_keys_and_types_are_observable():
    current=next(r for r in suite.definitions()['glm_flash'] if '结构化输出限制必填字段' in r['name'])
    a=response(current['protocol'],'{"city":"Paris"}')
    b=response(current['protocol'],'{"city":19,"extra":true}')
    out=result(current,[ev(current,b)])
    assert compare(out,result(current,[ev(current,a)]))['status']=='different'
    assert any(c['name'].startswith('JSON Schema') and len(c['actual'])==2 for c in out['checks'])


def test_stream_fields_compare_complete_text_not_fragment_count():
    current=next(r for r in suite.definitions()['glm_flash'] if 'response.output_text.delta.delta' in r['name'])
    def evidence(parts):
        raw=sse([('response.output_text.delta',{'type':'response.output_text.delta','delta':s}) for s in parts]+[
            ('response.completed',{'type':'response.completed','response':response('responses',''.join(parts))})])
        return ev(current,raw=raw)
    a=result(current,[evidence(['O','K'])]); b=result(current,[evidence(['OK'])])
    assert compare(b,a)['status']=='consistent'
    assert compare(result(current,[evidence(['NO'])]),a)['status']=='different'


def test_field_type_filter_and_missing_are_distinct():
    value={'output':[{'type':'reasoning','id':'r'},{'type':'message','content':[{'type':'output_text','text':'OK'}]}]}
    assert suite.select_path(value,'output[message].content[output_text].text')==['OK']
    assert suite.select_path(value,'output[*].id')==['r']
    assert suite.select_path(value,'output[8].id')==[]


def test_fixed_text_in_parameter_probe_is_compared_not_only_nonempty():
    current=next(r for r in suite.definitions()['glm_flash'] if r['name']=='请求参数：temperature（有效值）' and r['protocol']=='openai')
    a=result(current,[ev(current,response('openai','unexpected-A'))])
    b=result(current,[ev(current,response('openai','unexpected-B'))])
    assert compare(a,a)['status']=='consistent'
    assert compare(b,a)['status']=='different'


def test_generated_title_wording_does_not_change_field_compatibility():
    current=next(r for r in suite.definitions()['deepseek_flash'] if any(isinstance(c['expected'],dict) and any(f['path']=='choices[*].message.title' for f in c['expected'].get('fields',[])) for c in r['checks']))
    a=response('openai');b=deepcopy(a)
    a['choices'][0]['message']['title']='Sky colour';b['choices'][0]['message']['title']='Why the sky is blue'
    assert compare(result(current,[ev(current,b)]),result(current,[ev(current,a)]))['status']=='consistent'
    b['choices'][0]['message'].pop('title')
    assert compare(result(current,[ev(current,b)]),result(current,[ev(current,a)]))['status']=='different'


def test_missing_packaged_assets_prevent_starting_requests(monkeypatch,tmp_path):
    from web import engine
    monkeypatch.setattr(suite,'readiness',lambda:{'ready':False})
    with pytest.raises(ValueError,match='内置素材不完整'):
        engine.prepare_run({'spec':{'mode':'consistency'}},tmp_path/'work',{})


def test_include_usage_key_presence_is_distinct_from_nonnull_usage():
    current=item('deepseek_flash',179)
    def sample(include_key):
        chunk={'choices':[{'index':0,'delta':{'content':'OK'}}]}
        if include_key:chunk['usage']=None
        raw=sse([('',chunk),('',{'choices':[],'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}}),('','[DONE]')])
        return result(current,[ev(current,raw=raw)])
    a=sample(True)
    check=next(c for c in a['checks'] if c['id'].endswith('.usage_position'))
    assert check['status']=='pass' and check['actual']['usage_types']==['null']
    assert compare(sample(False),a)['status']=='different'


def test_readiness_reports_missing_fixture_without_crashing(monkeypatch,tmp_path):
    monkeypatch.setattr(suite,'ROOT',tmp_path)
    assert not suite.readiness()['ready']


@pytest.mark.parametrize('protocol',['openai','anthropic','responses'])
def test_report_tool_roundtrip_binds_each_platforms_ids(protocol,tmp_path):
    current=next(r for r in suite.definitions()['glm_flash'] if r['protocol']==protocol and '用真实工具调用 ID' in r['name'])
    seen={'a':[],'b':[]}
    def route(side):
        def handle(req):
            body=json.loads(req.content);seen[side].append(body)
            if len(seen[side])==1:
                data=response(protocol,'',['north'])
                data=json.loads(json.dumps(data).replace('call-north','fresh-'+side))
            else:
                encoded=json.dumps(body);assert 'fresh-'+side in encoded and 'fresh-'+('b' if side=='a' else 'a') not in encoded
                assert 'cobalt-4e61' in encoded
                data=response(protocol,'cobalt-4e61')
            return httpx.Response(200,json=data)
        return httpx.MockTransport(handle)
    report=asyncio.run(execute_pair(spec([current]),A,B,('',''),tmp_path,(route('a'),route('b'))))
    assert report['counts']=={'consistent':1} and report['requests_sent']==4
    assert all(s['verdict']=='pass' for s in (report['cases'][0]['platform_a'],report['cases'][0]['platform_b']))


@pytest.mark.parametrize('protocol',['openai','anthropic','responses'])
def test_reasoning_history_replays_real_content_and_signatures(protocol,tmp_path):
    current=next(r for r in suite.definitions()['glm_flash'] if r['protocol']==protocol and suite.templates()[r['request_key']]['continuation']=='history')
    seen={'a':[],'b':[]}
    def route(side):
        def handle(req):
            body=json.loads(req.content);seen[side].append(body);data=response(protocol,'小林' if protocol!='responses' else '蓝色')
            if len(seen[side])==1:
                if protocol=='openai':data['choices'][0]['message']['reasoning_content']='thought-'+side
                elif protocol=='anthropic':data['content'].insert(0,{'type':'thinking','thinking':'thought-'+side,'signature':'signature-'+side})
                else:data['output'].insert(0,{'type':'reasoning','id':'reason-'+side,'encrypted_content':'thought-'+side})
            else:
                encoded=json.dumps(body);assert 'thought-'+side in encoded and 'thought-'+('b' if side=='a' else 'a') not in encoded
            return httpx.Response(200,json=data)
        return httpx.MockTransport(handle)
    report=asyncio.run(execute_pair(spec([current]),A,B,('',''),tmp_path,(route('a'),route('b'))))
    assert report['counts']=={'consistent':1} and report['requests_sent']==4


def test_previous_response_id_is_generated_not_copied(tmp_path):
    current=item(row=208);seen={'a':0,'b':0}
    assert suite.templates()[current['request_key']]['continuation']=='previous_response_id'
    def route(side):
        def handle(req):
            body=json.loads(req.content);seen[side]+=1
            if seen[side]==2: assert body['previous_response_id']=='fresh-'+side
            data=response('responses','AX739516');data['id']='fresh-'+side
            return httpx.Response(200,json=data)
        return httpx.MockTransport(handle)
    report=asyncio.run(execute_pair(spec([current]),A,B,('',''),tmp_path,(route('a'),route('b'))))
    assert report['counts']=={'consistent':1} and seen=={'a':2,'b':2}


def test_identical_requests_are_shared_but_fields_keep_independent_outcomes(tmp_path):
    currents=[item(row=i) for i in (5,6,7)] # id, object, created
    assert len({c['request_key'] for c in currents})==1
    count={'a':0,'b':0}
    def route(side):
        def handle(req):
            count[side]+=1;data=response('openai');data['created']=42
            if side=='b': data['object']='different-object'
            return httpx.Response(200,json=data)
        return httpx.MockTransport(handle)
    s=spec(currents);assert plan(s)['requests_max']==2
    report=asyncio.run(execute_pair(s,A,B,('',''),tmp_path,(route('a'),route('b'))))
    assert count=={'a':1,'b':1} and report['requests_sent']==2
    assert report['counts']=={'consistent':2,'different':1}
    assert report['cases'][1]['platform_a']['reused_from']==currents[0]['id']


def test_complete_rejection_is_comparable_but_transport_errors_are_not():
    current=item();data={'error':{'type':'unsupported','message':'no'}}
    rejected=result(current,[ev(current,data,status=400)])
    assert compare(rejected,rejected)['status']=='consistent'
    broken=result(current,[ev(current,data,status=503)])
    assert compare(broken,rejected)['status']=='inconclusive'


def test_request_metadata_keeps_case_limits_and_profile_specific_variants():
    original=item('deepseek_flash',1);s=spec([original],'deepseek_flash')
    assert request_body(s,original)['max_tokens']==10
    changed=deepcopy(original);changed['checks'][1]['expected']=11
    assert signature(s,original)!=signature(s,changed)
    assert len(catalog('deepseek_flash'))==393 and len(catalog('glm_flash'))==358
