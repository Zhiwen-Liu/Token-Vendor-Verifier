"""A's observed behavior, not the preset assertion, defines B's comparison."""
import asyncio
from copy import deepcopy

import httpx
import pytest

from thvv.consistency.checks import compare
from thvv.consistency.runner import execute_pair
from thvv.consistency.report import render
from web.tests.test_interface import response, transport
from web.tests.test_interface_pair import A, B, pair_spec


@pytest.mark.parametrize('protocol', ['openai','anthropic','responses'])
@pytest.mark.parametrize('b_text,expected', [('A answer','consistent'),('different answer','different'),('OK','different')])
def test_a_answer_is_baseline_even_when_better_b_matches_the_preset(protocol,b_text,expected,tmp_path):
    def fixture(text): return httpx.MockTransport(lambda r:httpx.Response(200,json=response(protocol,text)))
    report=asyncio.run(execute_pair(pair_spec([protocol+'__text']),A,B,('',''),tmp_path,(fixture('A answer'),fixture(b_text))))
    case=report['cases'][0]
    assert case['platform_a']['verdict']=='fail'
    assert case['platform_a']['reference_usable']
    assert case['comparison']['status']==expected
    assert case['comparison']['basis']=='platform_a'
    if b_text=='OK': assert case['platform_b']['verdict']=='pass'
    if expected=='consistent':
        html=render(tmp_path,{'id':'fixture','object':A,'target_b':B})
        main=html.split('<details class="all-checks"',1)[0]
        assert 'B 与 A 的已比较行为一致' in main and 'A answer' in main
        assert '不能把相同的失败' not in html and '对照一致 · 功能未通过' not in html
        assert 'class="findings"' not in main and '关键预期' not in main
        assert '用例预设（辅助）' in html


@pytest.mark.parametrize('b_rejects,expected', [(True,'consistent'),(False,'different')])
def test_a_rejection_is_a_comparable_behavior(b_rejects,expected,tmp_path):
    reject=httpx.MockTransport(lambda r:httpx.Response(400,json={'error':{'type':'unsupported_feature','message':'not supported'}}))
    report=asyncio.run(execute_pair(pair_spec(),A,B,('',''),tmp_path,(reject,reject if b_rejects else transport('openai'))))
    case=report['cases'][0]
    assert case['platform_a']['verdict']=='fail'
    assert case['comparison']['status']==expected
    if b_rejects: assert '均拒绝' in case['comparison']['reason'] and '按用例预期' not in case['comparison']['reason']


@pytest.mark.parametrize('short_a,short_b,expected', [(True,True,'consistent'),(True,False,'different'),(False,True,'different')])
def test_finished_tool_trace_without_continuation_is_an_observation(short_a,short_b,expected,tmp_path):
    short=httpx.MockTransport(lambda r:httpx.Response(200,json=response('openai','No tool call')))
    report=asyncio.run(execute_pair(pair_spec(['openai__tools_roundtrip']),A,B,('',''),tmp_path,
        (short if short_a else transport('openai'),short if short_b else transport('openai'))))
    case=report['cases'][0]
    assert case['comparison']['status']==expected
    assert case['platform_a']['evidence_complete'] and case['platform_b']['evidence_complete']
    if short_a and short_b:
        assert case['platform_a']['verdict']==case['platform_b']['verdict']=='fail'
    else:
        assert 'steps' in [d['id'] for d in case['comparison']['differences']]


@pytest.mark.parametrize('b_text,expected', [('not-json-A','consistent'),('not-json-B','different'),('{"ok":true}','different')])
def test_invalid_json_output_is_compared_to_a_without_collapsing_different_texts(b_text,expected,tmp_path):
    def fixture(text): return httpx.MockTransport(lambda r:httpx.Response(200,json=response('openai',text)))
    report=asyncio.run(execute_pair(pair_spec(['openai__json']),A,B,('',''),tmp_path,(fixture('not-json-A'),fixture(b_text))))
    assert report['counts']=={expected:1}


def test_auxiliary_valid_flags_do_not_override_matching_observations():
    a={'signature':'same','evidence_complete':True,'verdict':'fail','checks':[],
       'facts':{'x':{'observed':{'value':'same'},'valid':False}}}
    b=deepcopy(a);b['verdict']='pass';b['facts']['x']['valid']=True
    assert compare(b,a)['status']=='consistent'


@pytest.mark.parametrize('status',[401,403,429,500])
def test_operational_failures_still_cannot_establish_a_baseline(status,tmp_path):
    err=httpx.MockTransport(lambda r:httpx.Response(status,json={'error':{'message':'unavailable'}}))
    report=asyncio.run(execute_pair(pair_spec(),A,B,('',''),tmp_path,(err,err)))
    assert report['counts']=={'inconclusive':1}
