"""Offline HTML report from saved evidence. No requests or grading are performed here."""
from collections import Counter
from html import escape
import json
from pathlib import Path

PROTOCOLS = {'openai': 'Chat Completions', 'anthropic': 'Messages', 'responses': 'Responses'}
LABELS = {'consistent': '已测项一致', 'different': '存在差异', 'inconclusive': '无法判定', 'not_run': '未执行',
          'pass': '通过', 'fail': '未通过', 'unknown': '无法判定'}
COMPARISON_LABELS = {'consistent':'与 A 一致', 'different':'与 A 不一致', 'inconclusive':'无法判定', 'not_run':'未执行'}
TYPES = {'string': '字符串', 'integer': '整数', 'number': '数值', 'boolean': '布尔值', 'array': '数组',
         'object': '对象', 'missing': '字段缺失', 'null': 'null（空值）', 'missing/null': '缺失或 null',
         'accepted': '接受请求', 'rejected': '拒绝请求', 'json': 'JSON', 'stream': '流式'}


def esc(value): return escape(str(value), quote=True)


def value(value):
    if value is None: return '<span class="muted">null</span>'
    if isinstance(value, str): return esc(TYPES.get(value, value)) or '<span class="muted">空字符串</span>'
    return '<code>'+esc(json.dumps(value, ensure_ascii=False))+'</code>'


def badge(status, labels=LABELS): return '<span class="badge '+esc(status)+'">'+esc(labels.get(status, status))+'</span>'


def code(data):
    raw = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    note = '<p class="muted">此处展示前 64,000 字符；完整内容保留在任务证据文件中。</p>' if len(raw)>64000 else ''
    return '<pre>'+esc(raw[:64000])+'</pre>'+note


def read(directory, name):
    root = Path(directory).resolve(); path = (root/name).resolve()
    if not path.is_relative_to(root) or not path.is_file(): return {}
    return json.loads(path.read_text())


def policy(id):
    if '.usage.' in id: return '比较字段类型及数值合法性；不比较 Token 数的精确值'
    if id.endswith(('.id', '.model')): return '比较类型；允许不同请求 ID 和部署模型别名'
    if id.endswith('.content_type'): return '记录返回类型差异；工具调用时允许正文为空'
    if '.error' in id: return '比较错误结构及错误码；不比较错误文案'
    return '按本用例的固定预期及双方实际结果判定'


def checks_table(a, b, comparison, paired):
    left={c['id']: c for c in a.get('checks', [])}; right={c['id']: c for c in b.get('checks', [])}
    diffs={d['id'] for d in comparison.get('differences', [])}
    rows=[]
    for id in dict.fromkeys([*left, *right]):
        x,y=left.get(id),right.get(id); current=x or y
        def cell(c):
            return '<span class="muted">未采集 / 未到达该步骤</span>' if c is None else value(c['actual'])+'<div class="cell-status">'+badge(c['status'])+'</div>'
        result = '与 A 不一致' if id in diffs else '未判定' if comparison.get('status') in {'inconclusive','not_run'} else '与 A 一致' if x and y else '未纳入对照范围'
        cells='<td>'+esc(current['name'])+'<small>'+esc(id.split('.')[0].replace('step','步骤 '))+'</small></td><td>'+value(current['expected'])+'<small>'+esc(current.get('scope') or policy(id))+'</small></td><td>'+cell(x)+'</td>'
        if paired: cells+='<td>'+cell(y)+'</td><td class="'+('difference' if id in diffs else 'muted')+'">'+result+'</td>'
        rows.append('<tr>'+cells+'</tr>')
    headers=['检查项','用例预设（辅助） / 比较范围' if paired else '用例要求','平台 A 实际']+(['平台 B 实际','B 与 A 的比较'] if paired else [])
    return '<div class="table-scroll"><table><thead><tr>'+''.join('<th>'+h+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join(rows)+'</tbody></table></div>' if rows else '<p class="muted">尚无检查结果。</p>'


def evidence(side, label):
    steps=side.get('evidence', [])
    if not steps: return '<section class="evidence-side"><h4>'+label+'</h4><p class="muted">没有完整证据，不能推断为通过。</p></section>'
    parts=['<section class="evidence-side"><h4>'+label+'</h4>']
    for index,ev in enumerate(steps):
        observed=ev.get('observed') or {}
        response=ev.get('raw','') if ev.get('stream') or not observed.get('native') else observed['native']
        parts.append('<div class="step-title">步骤 '+str(index+1)+' · HTTP '+esc(ev.get('status') if ev.get('status') is not None else '无响应')+
                     (' · '+esc(ev['elapsed_ms'])+' ms' if 'elapsed_ms' in ev else '')+'</div>')
        parts.append('<p class="endpoint">'+esc(ev.get('url',''))+'</p><details class="raw"><summary>实际请求</summary>'+code(ev.get('request',{}))+'</details>')
        parts.append('<details class="raw"><summary>实际响应'+(' · SSE 原文' if ev.get('stream') else '')+'</summary>'+code(response)+'</details>')
        if ev.get('error'): parts.append('<p class="notice">'+esc(ev['error'])+'</p>')
    return ''.join(parts)+'</section>'


# Presentation only: describe the saved checks; never run current rules on old evidence.
SCENARIOS = {
    'text': '发送简短提示，检查模型的正文、响应字段、结束状态和 Token 用量。',
    'stream': '要求模型流式返回包含中文、重音字母和日文的固定文本，检查文字是否完整、流是否正常结束。',
    'history': '在两轮历史消息中放入不同标记，再要求模型按顺序返回，检查历史消息是否保留。',
    'json': '要求模型返回只有 ok 字段且值为 true 的 JSON 对象，检查是否为合法 JSON、键和值的类型是否正确。',
    'tools': '要求模型调用 read_slot 工具读取 north，检查工具名称、参数和调用 ID。此项不回传工具结果。',
    'tools_stream': '要求模型以流式方式生成 read_slot 的调用参数，检查分片拼接后是否得到正确的 JSON 参数。',
    'tools_roundtrip': '第 1 步取得 read_slot 的真实调用 ID；第 2 步用本侧 ID 回传固定工具结果，检查模型能否正确返回该结果。',
    'parallel_tools': '要求模型用 north、south 两个不同参数分别调用 read_slot，再用各自的调用 ID 回传不同结果，检查是否混淆或遗漏。',
    'parallel_stream': '要求模型流式生成两个工具调用，检查分片归属、参数拼接和调用 ID，确认两个调用没有混串。',
    'invalid_limit': '故意把输出 Token 上限传成字符串，检查接口是否拒绝错误参数，以及两侧的错误返回是否相同。',
    'missing_input': '故意省略 messages 或 input 输入字段，检查接口是否拒绝请求，以及两侧的错误返回是否相同。',
    'ds_cache': '检查响应中的缓存命中与未命中用量字段是否存在、是否为非负整数；此项不判断是否真的命中缓存。',
    'ds_thinking_off': '请求关闭思考，检查接口是否接受，以及响应是否仍包含可见的思考内容。',
    'glm_usage_chunks': '开启分片用量选项，检查每个内容分片是否带有 Token 用量。',
    'glm_usage_final': '关闭分片用量选项，检查中间内容分片不带用量、末尾分片带有用量。',
    'glm_clear_thinking': '携带 clear_thinking 参数发送多轮历史请求，检查是否接受、能否返回历史标记；此项不判断内部思考是否真的被清理。',
}
CHECK_NAMES = {
    'http': 'HTTP 状态', 'handling': '是否接受请求', 'format': '普通 / 流式返回',
    'id': '响应 ID 字段', 'model': '模型名称字段', 'choices': '结果列表', 'content': '内容列表', 'output': '输出列表',
    'role': '响应角色', 'index': '结果索引', 'content_type': '正文类型',
    'finish': '结束原因', 'tools': '工具名称与参数', 'tool_ids': '工具调用 ID', 'json': 'JSON 输出',
    'text': '返回正文', 'result': '工具结果回传', 'visible_reasoning': '可见思考内容',
    'usage_position': '流式用量出现位置', 'steps': '执行步骤', 'complete': '响应完整性', 'error': '错误结构',
    'error.type': '错误类型', 'error.code': '错误码', 'error.param': '错误参数名',
}
TOKEN_NAMES = {'prompt_tokens':'输入 Token', 'input_tokens':'输入 Token', 'completion_tokens':'输出 Token',
               'output_tokens':'输出 Token', 'total_tokens':'总 Token', 'prompt_cache_hit_tokens':'缓存命中 Token',
               'prompt_cache_miss_tokens':'缓存未命中 Token'}


def field_id(id):
    return id.split('.', 1)[1] if id.startswith('step') and '.' in id else id


def check_name(check):
    field = field_id(check['id'])
    if field.startswith('usage.'):
        return TOKEN_NAMES.get(field[6:], field[6:]) + ' 用量'
    return CHECK_NAMES.get(field, check.get('name', field))


def short(text, limit=180):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + '…（完整内容见原始证据）'


def actual_text(check):
    if check is None: return '未采集到此检查项'
    actual, field = check.get('actual'), field_id(check['id'])
    if isinstance(actual,dict) and 'matches' in actual and 'values' in actual:
        if not actual['matches']: return '未返回该字段'
        return '；'.join(json.dumps(v,ensure_ascii=False) if not isinstance(v,str) else v for v in actual['values']) or '空值'
    if isinstance(actual,dict) and 'parsed' in actual:
        return json.dumps(actual.get('value'),ensure_ascii=False) if actual['parsed'] else '不是有效 JSON：'+str(actual.get('text',''))
    if field == 'text' and type(actual) is bool:
        return '有正文（旧记录仅检查非空）' if actual else '没有正文'
    if actual == '（字段缺失）' or actual == 'missing': return '未返回该字段'
    if actual is None: return 'null（空值）'
    if actual == '': return '空字符串，没有正文' if field in {'text','result'} else '空字符串'
    if field == 'finish':
        return {'stop':'正常结束（stop）','length':'达到输出上限（length）','tool_calls':'请求调用工具（tool_calls）',
                'tool_use':'请求调用工具（tool_use）','end_turn':'本轮结束（end_turn）','stop_sequence':'遇到停止标记（stop_sequence）',
                'completed':'已完成（completed）','string':'字符串（旧记录未比较具体结束原因）'}.get(str(actual), str(actual))
    if field == 'usage_position':
        return {'chunks':'每个内容分片都有用量','final':'仅末尾有用量','other':'未满足要求的分片用量分布'}.get(str(actual), str(actual))
    if field == 'visible_reasoning' and type(actual) is bool: return '仍有可见思考内容' if actual else '未见可见思考内容'
    if field == 'tool_ids' and type(actual) is bool: return 'ID 完整且不重复' if actual else 'ID 缺失或重复'
    if field.startswith('usage.') and actual in ('integer','number','missing/null','null'):
        return {'integer':'已返回整数（旧记录未保存具体数值）','number':'已返回数值（旧记录未保存具体数值）',
                'missing/null':'未返回有效用量（缺失或 null）','null':'null（空值）'}[actual]
    if field == 'tools' and isinstance(actual, list):
        return '；'.join(str(c.get('name'))+'('+json.dumps(c.get('arguments'),ensure_ascii=False)+')' for c in actual) or '没有工具调用'
    if isinstance(actual, str): return TYPES.get(actual, actual)
    return json.dumps(actual, ensure_ascii=False)


def finding_rows(a, b, comparison, paired):
    left={c['id']:c for c in a.get('checks',[])}; right={c['id']:c for c in b.get('checks',[])}
    differences={d['id']:d for d in comparison.get('differences',[])}
    ids=list(dict.fromkeys([*left, *right, *differences])); groups={}
    for id in ids:
        x,y=left.get(id),right.get(id)
        if paired:
            if id not in differences: continue
        elif not any(c and c.get('status')=='fail' for c in (x,y)): continue
        group=id.split('.usage.')[0]+'.usage' if '.usage.' in id else id
        groups.setdefault(group,[]).append(id)
    result=[]
    for group, ids in groups.items():
        usage=group.endswith('.usage')
        def side_text(checks, side):
            values=[]
            for id in ids:
                c=checks.get(id)
                # Preserve the original comparison facts when a legacy check is unavailable.
                if c is None and id in differences:
                    fact=differences[id].get(side)
                    if fact is not None: c={'id':id,'actual':fact.get('observed') if isinstance(fact,dict) else fact}
                val=actual_text(c)
                values.append((TOKEN_NAMES.get(field_id(id)[6:],field_id(id)[6:])+'：' if usage else '')+val)
            return '；'.join(values)
        failed_a=any(left.get(id,{}).get('status')=='fail' for id in ids)
        failed_b=any(right.get(id,{}).get('status')=='fail' for id in ids)
        measured_diff=any(id in differences for id in ids)
        meaning='B 的实际返回与 A 基准不同。' if paired else '未达到本项预期。'
        if usage: meaning+=' 用量检查关注字段是否有效，不要求两侧 Token 数相等。'
        first=left.get(ids[0]) or right.get(ids[0]) or differences[ids[0]]
        label='Token 用量统计' if usage else check_name(first)
        step=group.split('.')[0]
        if step.startswith('step') and step[4:].isdigit(): label='第 '+step[4:]+' 步 · '+label
        a_text,b_text=side_text(left,'reference'),side_text(right,'candidate')
        who='两侧' if failed_a and failed_b else 'A' if failed_a else 'B'
        location='第 '+step[4:]+' 步：' if step.startswith('step') and step[4:].isdigit() else ''
        if paired:
            summary=label+'：A 为'+short(a_text,100)+'，B 为'+short(b_text,100)+'。'
        elif usage and (failed_a or failed_b):
            summary=location+who+'的 Token 用量字段缺失或无效。'
        elif field_id(group)=='result' and (failed_a or failed_b):
            failed=[x.get(group) for x in (left,right) if x.get(group,{}).get('status')=='fail']
            summary=location+who+('在工具结果回传后返回了空正文。' if all(x.get('actual')=='' for x in failed) else '未正确返回工具回传结果。')
        elif field_id(group)=='usage_position' and (failed_a or failed_b):
            summary=location+who+'的流式用量出现位置不符合预期。'
        else:
            summary=label+'：A 为'+short(a_text,80)+('，B 为'+short(b_text,80) if paired else '')+'。'
        result.append(dict(label=label,a=a_text,b=b_text,meaning=meaning,summary=summary,
                           kind='different' if measured_diff else 'fail',ids=ids))
    return result


def side_summary(side):
    checks=side.get('checks',[]); failed=[c for c in checks if c.get('status')=='fail']
    if side.get('verdict')=='pass': return '本用例的 '+str(len(checks))+' 项检查均通过。'
    if failed:
        names=list(dict.fromkeys('Token 用量' if field_id(c['id']).startswith('usage.') else check_name(c) for c in failed))
        return '未通过：'+'、'.join(names)+'。'
    return short(side.get('reason') or '尚无完整结果，无法判断。')


def observation(side):
    checks=side.get('checks',[])
    primary=[c for c in checks if field_id(c['id']) in {'result','json','text','tools'}]
    if primary:
        c=primary[-1]
        return check_name(c)+'：'+short(actual_text(c))
    declared=[c for c in checks if '.report' in c['id']]
    if declared:
        return '；'.join(check_name(c)+'：'+short(actual_text(c),180) for c in declared[:2])
    evidence=side.get('evidence',[])
    if evidence:
        ev=evidence[-1]; status=ev.get('status')
        return '最后一次请求：HTTP '+str(status) if status is not None else '未收到 HTTP 响应'
    return '尚无已保存的响应。'


def case_explanation(c, a, b, paired):
    comparison=c.get('comparison',{}); status=comparison.get('status')
    findings=finding_rows(a,b,comparison,paired)
    details=''.join(f['summary'] for f in findings[:2])+('另有 '+str(len(findings)-2)+' 项，见下方。' if len(findings)>2 else '')
    if not paired: text=side_summary(a)
    elif status=='not_run': text='本次任务尚未执行到这个用例。'
    elif status=='inconclusive': text='无法完成对比：'+comparison.get('reason','至少一侧没有完整结果。')
    elif status=='consistent': text='B 与 A 的已比较行为一致。'
    elif status=='different': text='B 与 A 的已比较行为不一致。'+details
    elif findings: text=details
    else: text=comparison.get('reason') or '尚无完整对比结果。'
    return text, findings


def expectation(a, b):
    selected=[]
    for side in (a,b):
        for check in side.get('checks',[]):
            field=field_id(check['id'])
            if field in {'text','result','json','tools','usage_position','visible_reasoning'} and check['id'] not in [c['id'] for c in selected]: selected.append(check)
    values=[]
    for check in selected:
        expected=check.get('expected')
        # The evidence's expected value is authoritative, including historical rules.
        display=actual_text({**check,'actual':expected})
        values.append(check_name(check)+'：'+short(display))
    return '；'.join(values)



def capability(c,a):
    name=c['name'].split('] ',1)[-1]
    req=((a.get('evidence') or [{}])[0].get('request') or {})
    ids=[d['id'] for d in c.get('comparison',{}).get('differences',[])]
    if any('.error' in i for i in ids): return '错误响应'
    for key,label in (('thinking','关闭思考（thinking）'),('stream_options','流式用量（stream_options）'),('logprobs','logprobs 输出'),('tools','工具调用')):
        if key in req: return label
    if 'usage' in name: return 'usage 字段结构'
    if 'choices' in name: return '响应结构字段'
    return name


def root_causes(rows):
    groups={}
    for number,(c,a,b) in enumerate(rows,1):
        comparison=c.get('comparison',{})
        if comparison.get('status')!='different': continue
        findings=finding_rows(a,b,comparison,True)
        if not findings: continue
        cap=capability(c,a)
        group=groups.setdefault(cap,dict(label=cap,fields='',numbers=[],a=findings[0]['a'],b=findings[0]['b'],_fields=[],summaries=[]))
        group['numbers'].append(number)
        group['_fields'].extend(i.split('.',1)[-1] for f in findings for i in f['ids'])
        group['summaries'].extend(f['summary'] for f in findings[:2])
    for g in groups.values():
        g['fields']='、'.join(dict.fromkeys(g.pop('_fields')))
        g['overview']=' '.join(dict.fromkeys(s for s in g.pop('summaries') if s))[:220]
    return sorted(groups.values(),key=lambda g:-len(g['numbers']))


def render(directory, task):
    report=read(directory,'summary.json')
    if not report: return '<!doctype html><meta charset="utf-8"><p>报告尚未生成。</p>'
    spec=report['spec']; operation=report.get('operation'); paired=operation!='record'
    reference=read(directory,'reference.json'); reference_rows={c['id']:c for c in reference.get('cases',[])}
    targets=report.get('targets') or {'a':{**(report.get('reference') or task.get('object',{})),
               'model':(report.get('reference') or {}).get('model',spec['model']),
               'provider_name':(report.get('reference') or {}).get('provider_name',spec['options'].get('provider-name','unknown'))},
               'b':{**task.get('object',{}),'model':spec['model'],'provider_name':spec['options'].get('provider-name','unknown')}}
    rows=[]
    for entry in report.get('cases',[]):
        stored=read(directory,entry['id']+'.json') or entry
        if operation=='direct':
            a={**(stored.get('platform_a') or {}), **read(directory,entry['id']+'.a.json')}
            b={**(stored.get('platform_b') or {}), **read(directory,entry['id']+'.b.json')}
        else:
            a=stored if operation=='record' else reference_rows.get(entry['id'],{})
            b={} if operation=='record' else stored
        rows.append((entry,a,b))
    existing={r[0]['id'] for r in rows}
    for id in spec.get('case_ids',[]):
        if id not in existing: rows.append(({'id':id,'name':id,'group':'common','protocol':id.split('__')[0] if '__' in id else spec.get('protocol','openai'),
              'comparison':{'status':'not_run','reason':'任务未执行到此用例','differences':[]}}, {}, {}))
    def status(row):
        c,a,b=row
        return c.get('comparison',{}).get('status',a.get('verdict','not_run'))
    counts=Counter(status(r) for r in rows); selected=len(spec.get('case_ids',[]))
    passes={side:sum(row[i].get('verdict')=='pass' for row in rows) for side,i in [('a',1),('b',2)]}
    title='接口一致性测试报告' if paired else '接口功能测试报告'
    stats=[('测试用例',selected,'all'),('与 A 一致',counts['consistent'],'consistent'),('与 A 不一致',counts['different'],'different'),('无法判定 / 未执行',counts['inconclusive']+counts['not_run'],'inconclusive')] if paired else [('测试用例',selected,'all'),('通过',counts['pass'],'consistent'),('未通过',counts['fail'],'different'),('无法判定 / 未执行',counts['unknown']+counts['not_run'],'inconclusive')]
    summary=('以 A 的实际行为为基准，比较 '+str(selected)+' 个用例：B 有 '+str(counts['consistent'])+' 个一致，'+str(counts['different'])+' 个不一致，'+str(counts['inconclusive']+counts['not_run'])+' 个无法判定或未执行。') if paired else '本次测试 '+str(selected)+' 个用例，'+str(counts['pass'])+' 个通过，'+str(counts['fail'])+' 个未通过。'
    parts=['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Token Vendor Verifier · '+title+'</title><style>',Path(__file__).with_name('report.css').read_text(),'</style></head><body><main id="report">']
    parts.append('<header class="hero"><div class="eyebrow">TOKEN VENDOR VERIFIER</div><h1>'+title+'</h1><p>'+('以平台 A 的实际返回为基准，判断平台 B 的行为是否一致。' if paired else '查看每项测试的内容、实际表现和未通过原因。')+'</p><div class="run-meta">任务 '+esc(task['id'][:8])+' · <time>'+esc(report.get('created',''))+'</time></div></header>')
    parts.append('<div class="targets">')
    for side,label in [('a','平台 A · 行为基准'),('b','平台 B · 与 A 比较')] if paired else [('a','测试平台')]:
        t=targets.get(side,{})
        parts.append('<section class="target"><div class="target-label"><span class="letter '+side+'">'+side.upper()+'</span>'+label+'</div><h2>'+esc(t.get('provider_name') or 'unknown')+'</h2><p>'+esc(t.get('model',''))+'</p><small>'+esc(t.get('name') or t.get('object_name') or '')+'</small><p class="endpoint">'+esc(t.get('url',''))+'</p>')
        if not paired: parts.append('<div class="platform-total">功能检查通过 <strong>'+str(passes[side])+' / '+str(selected)+'</strong> 个用例</div>')
        parts.append('</section>')
    parts.append('</div><section class="report-summary"><h2>本次结果</h2><p>'+esc(summary)+'</p><div class="stats">')
    for label,n,kind in stats: parts.append('<div class="stat '+kind+'"><strong>'+str(n)+'</strong><span>'+label+'</span></div>')
    parts.append('</div></section>')
    causes=root_causes(rows) if paired else []
    if paired:
        blocked=counts['different']>0
        undecided=counts['inconclusive']+counts['not_run']
        verdict='不准入' if blocked else '待定' if undecided else '准入'
        reason=('存在 '+str(counts['different'])+' 个与 A 不一致的用例，涉及 '+str(len(causes))+' 项能力：'+'、'.join(g['label'] for g in causes)+'。任何不一致均视为阻断项。') if blocked else ('没有不一致用例，但仍有 '+str(undecided)+' 个用例无法判定或未执行，需补测后再给结论。') if undecided else '全部 '+str(selected)+' 个用例与 A 一致。'
        parts.append('<section class="report-summary"><h2>准入结论：'+esc(verdict)+'</h2><p>'+esc(reason)+'</p></section>')
    if causes:
        parts.append('<section class="report-summary" id="blockers"><h2>阻断项（按能力归并）</h2><p class="scope">共 '+str(counts['different'])+' 个不一致用例，归并为 '+str(len(causes))+' 项能力。点击跳转到对应用例。</p><div class="blocker-list">')
        for gi,g in enumerate(causes):
            first_num=g['numbers'][0]
            case_links=' '.join('<a class="blocker-case" href="#case-'+str(n).zfill(3)+'">#'+str(n).zfill(2)+'</a>' for n in g['numbers'])
            parts.append('<div class="blocker-card" data-blocker="'+str(gi)+'">'
                +'<div class="blocker-heading"><strong>'+esc(g['label'])+'</strong><span class="blocker-count">'+str(len(g['numbers']))+' 个用例</span></div>'
                +'<p class="blocker-overview">'+esc(g['overview'])+'</p>'
                +'<div class="blocker-ab"><div><span class="letter a">A</span> '+esc(short(g['a'],120))+'</div><div><span class="letter b">B</span> '+esc(short(g['b'],120))+'</div></div>'
                +'<div class="blocker-cases">'+case_links+'</div>'
                +'</div>')
        parts.append('</div></section>')
    if operation!='direct':
        parts.append('<p class="notice">这是历史任务，保留当时的判断，不重新判分。“一致”只表示原记录中的对照结果；基础规则检查保留在展开明细中。</p>')
    parts.append('<section class="toolbar"><input id="search" type="search" placeholder="搜索测试内容或差异" aria-label="搜索用例"><select id="status" aria-label="按结果筛选"><option value="">全部结果</option><option value="issues">只看差异与问题</option>')
    for s in (['consistent','different','inconclusive','not_run'] if paired else ['pass','fail','unknown','not_run']):
        parts.append('<option value="'+s+'">'+(COMPARISON_LABELS if paired else LABELS)[s]+'</option>')
    parts.append('</select><select id="group" aria-label="按能力筛选"><option value="">全部能力</option><option value="common">通用能力</option><option value="special">模型专属能力</option></select><span id="visible-count"></span></section><section class="case-list">')
    for number,(c,a,b) in enumerate(rows,1):
        s=status((c,a,b)); bad=s!='consistent' if paired else s!='pass'
        comparison=c.get('comparison',{}); proto=c.get('protocol') or spec.get('protocol','openai')
        name=c['name'].split('] ',1)[-1]; group='模型专属能力' if c.get('group')=='special' else '通用能力'
        scenario=SCENARIOS.get(c['id'].split('__')[-1], c.get('purpose') or '按当次用例要求检查响应。')
        explanation,findings=case_explanation(c,a,b,paired)
        outcome_badge=badge(s, COMPARISON_LABELS if paired else LABELS)
        keywords=' '.join([name,scenario,PROTOCOLS.get(proto,proto),explanation,*[f['label']+' '+f['a']+' '+f['b'] for f in findings]]).lower()
        parts.append('<article class="case" id="case-'+str(number).zfill(3)+'" data-status="'+esc(s)+'" data-group="'+esc(c.get('group','common'))+'" data-issue="'+str(int(bad))+'" data-search="'+esc(keywords)+'"><header class="case-header"><div class="case-heading"><div class="case-tags">'+esc(group)+' · '+esc(PROTOCOLS.get(proto,proto))+'</div><h3><span class="case-number">'+str(number).zfill(2)+'</span>'+esc(name)+'</h3></div>'+outcome_badge+'</header><div class="case-body">')
        parts.append('<div class="test-purpose"><span class="section-label">测了什么</span><p>'+esc(scenario)+'</p>')
        if c.get('source_row'):
            source='DeepSeek 报告' if c.get('source_profile')=='deepseek_flash' else 'GLM 报告'
            parts.append('<p class="scope">'+source+'第 '+str(c['source_row'])+' 项 · '+esc(c.get('category',''))+'</p>')
        for note in c.get('notes',[]): parts.append('<p class="scope">'+esc(note)+'</p>')
        expected=expectation(a,b)
        if expected and not paired: parts.append('<p class="expected"><strong>关键预期</strong> '+esc(expected)+'</p>')
        parts.append('</div><div class="side-results">')
        for side,label,letter in [(a,'平台 A','a')]+([(b,'平台 B','b')] if paired else []):
            parts.append('<section class="side-result"><div class="side-result-heading"><span class="letter '+letter+'">'+letter.upper()+'</span><strong>'+label+' 实际结果</strong>'+('' if paired else badge(side.get('verdict','unknown')))+'</div><p>'+esc(observation(side))+'</p>')
            detail=('与相同请求的其他检查项共用本次采集结果。' if side.get('reused_from') else '已保存 '+str(len(side.get('evidence',[])))+' 次请求的响应。') if paired else side_summary(side)
            if side.get('continuation_note'): detail+=' '+side['continuation_note']
            parts.append('<p class="observation">'+esc(detail)+'</p></section>')
        parts.append('</div><div class="case-conclusion '+('has-issues' if bad else '')+'"><span class="section-label">'+('对比结论' if paired else '测试结论')+'</span><p>'+esc(explanation)+'</p></div>')
        if findings:
            parts.append('<div class="findings"><h4>'+('B 与 A 的具体差异' if paired else '未通过项')+'</h4>')
            for f in findings:
                parts.append('<section class="finding-row"><h5>'+esc(f['label'])+'</h5><div class="finding-values"><div><span>平台 A 实际</span><p>'+esc(short(f['a'],400))+'</p></div>')
                if paired: parts.append('<div><span>平台 B 实际</span><p>'+esc(short(f['b'],400))+'</p></div>')
                parts.append('</div><p class="finding-meaning">'+esc(f['meaning'])+'</p></section>')
            parts.append('</div>')
        check_count=len(set(check['id'] for side in (a,b) for check in side.get('checks',[])))
        parts.append('<details class="all-checks"><summary>查看全部 '+str(check_count)+' 项基础规则检查与字段明细</summary>')
        if paired:
            parts.append('<p class="scope">以下“通过 / 未通过”仅表示各自是否满足用例的基础要求，作为辅助说明。B 是否一致以 A 的实际返回为准，不以这些预设要求为准。</p>')
            if expected: parts.append('<p class="scope">用例预设（辅助）：'+esc(expected)+'</p>')
            parts.append('<p class="scope">基础规则检查：平台 A '+badge(a.get('verdict','unknown'))+' · 平台 B '+badge(b.get('verdict','unknown'))+'</p>')
        parts.append(checks_table(a,b,comparison,paired)+'</details>')
        parts.append('<details class="evidence"><summary>查看原始请求与响应</summary><div class="evidence-grid">'+evidence(a,'平台 A')+(evidence(b,'平台 B') if paired else '')+'</div></details></div></article>')
    parts.append('</section><p id="empty" hidden class="empty">没有匹配的用例。</p><footer>仅说明本次用例覆盖的行为；单次测试不代表全部能力或长期稳定性。报告根据已保存的检查和证据生成，查看不会调用模型，也不会修改历史结果。</footer></main><script>'+Path(__file__).with_name('report.js').read_text()+'</script></body></html>')
    return ''.join(parts)
