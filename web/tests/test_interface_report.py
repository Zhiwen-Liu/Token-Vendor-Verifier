"""Report wording must explain saved evidence without silently regrading it."""
import asyncio
from copy import deepcopy

from thvv.consistency.report import case_explanation, finding_rows, render
from thvv.consistency.runner import execute_pair
from web.tests.test_interface import transport
from web.tests.test_interface_pair import A, B, pair_spec


def check(id,actual,status='pass',expected='string'):
    return dict(id=id,name=id,expected=expected,actual=actual,status=status)


def test_valid_format_difference_explains_both_values_without_claiming_failure():
    a={'verdict':'pass','checks':[check('step1.content_type','null')]}
    b={'verdict':'pass','checks':[check('step1.content_type','string')]}
    c={'comparison':{'status':'different','differences':[{'id':'step1.content_type','name':'正文类型'}]}}
    text,rows=case_explanation(c,a,b,True)
    assert 'B 与 A 的已比较行为不一致' in text
    assert rows[0]['a']=='null（空值）' and rows[0]['b']=='字符串'
    assert 'B 的实际返回与 A 基准不同' in rows[0]['meaning']


def test_matching_behavior_stays_consistent_despite_diagnostic_failures():
    a={'verdict':'fail','checks':[check('step2.result','','fail','cobalt-4e61')]}
    c={'comparison':{'status':'consistent','differences':[]}}
    text,rows=case_explanation(c,a,deepcopy(a),True)
    assert text=='B 与 A 的已比较行为一致。'
    assert rows==[]
    assert a['verdict']=='fail'  # The stored diagnostic result is not rewritten.


def test_usage_findings_group_per_step_and_preserve_numeric_values():
    a={'checks':[]};b={'checks':[]};diffs=[]
    for step in (1,2):
        for key,n in [('prompt_tokens',10),('completion_tokens',2),('total_tokens',12)]:
            id=f'step{step}.usage.{key}'
            a['checks'].append(check(id,n,expected='非负整数'))
            b['checks'].append(check(id,'（字段缺失）','fail','非负整数'))
            diffs.append({'id':id,'name':key})
    rows=finding_rows(a,b,{'differences':diffs},True)
    assert len(rows)==2
    assert rows[0]['a']=='输入 Token：10；输出 Token：2；总 Token：12'
    assert rows[0]['b'].count('未返回该字段')==3
    assert '不要求两侧 Token 数相等' in rows[0]['meaning']


def test_new_report_title_and_findings_visible_without_opening_details(tmp_path):
    s=pair_spec()
    report=asyncio.run(execute_pair(s,A,B,('',''),tmp_path,(transport('openai'),transport('openai',mutate=lambda d:d.pop('usage')))))
    before={p.name:p.read_bytes() for p in tmp_path.glob('*.json')}
    html=render(tmp_path,{'id':'fixture','object':A,'target_b':B})
    assert '<h1>接口一致性测试报告</h1>' in html
    assert '<h1>发现行为差异</h1>' not in html
    card=html.split('<article class="case"',1)[1].split('<details class="all-checks"',1)[0]
    assert '测了什么' in card and '响应字段、结束状态和 Token 用量' in card
    assert '输入 Token：10' in card and '输入 Token：未返回该字段' in card
    assert 'B 的实际返回与 A 基准不同' in card
    assert 'step1.usage' not in card
    assert before=={p.name:p.read_bytes() for p in tmp_path.glob('*.json')}
    assert report['counts']=={'different':1}


def test_incomplete_case_does_not_invent_a_success_or_observed_difference():
    a={'verdict':'pass','checks':[]}
    b={'verdict':'unknown','reason':'请求超时','checks':[]}
    c={'comparison':{'status':'inconclusive','reason':'平台 B 响应不完整','differences':[]}}
    text,rows=case_explanation(c,a,b,True)
    assert text=='无法完成对比：平台 B 响应不完整' and rows==[]


def test_valid_platforms_have_one_comparison_conclusion_in_main_report(tmp_path):
    def content_null(data): data['choices'][0]['message']['content']=None
    s=pair_spec(['openai__tools'])
    report=asyncio.run(execute_pair(s,A,B,('',''),tmp_path,(transport('openai'),transport('openai',mutate=content_null))))
    row=report['cases'][0]
    assert row['platform_a']['verdict']==row['platform_b']['verdict']=='pass'
    assert row['comparison']['status']=='different'
    html=render(tmp_path,{'id':'fixture','object':A,'target_b':B})
    main=html.split('<details class="all-checks"',1)[0]
    assert '已比较行为不一致' in main and '与 A 不一致' in main
    assert '平台 A 实际结果' in main and '平台 B 实际结果' in main
    assert 'badge pass' not in main and '功能检查通过' not in main
    assert '仅表示各自是否满足用例的基础要求' in html
    assert 'badge pass' in html.split('<details class="all-checks"',1)[1]
