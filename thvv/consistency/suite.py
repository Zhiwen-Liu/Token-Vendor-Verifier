"""Declarative report scenarios, backed only by bundled data and stdlib helpers."""
import base64
from copy import deepcopy
from functools import lru_cache
import gzip
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).with_name('fixtures')


@lru_cache(maxsize=1)
def definitions(): return json.loads((ROOT/'catalog.json').read_text())


@lru_cache(maxsize=1)
def templates(): return json.loads(gzip.decompress((ROOT/'requests.json.gz').read_bytes()))


def rows(profile):
    if profile != 'generic': return deepcopy(definitions()[profile])
    # Keep variants when the two references used different request parameters.
    seen, result = set(), []
    for entries in definitions().values():
        for row in entries:
            key = json.dumps([row['source_id'], row['request_key'], row['checks']], sort_keys=True)
            if row['group'] == 'common' and key not in seen:
                seen.add(key); result.append(deepcopy(row))
    return result


def expand(value):
    if isinstance(value, list): return [expand(v) for v in value]
    if isinstance(value, dict):
        key = '$asset_url' if '$asset_url' in value else '$asset_base64' if '$asset_base64' in value else None
        if key:
            path = ROOT/value[key]
            if path.parent != ROOT or not re.fullmatch(r'[a-f0-9]{64}\.[a-z]+', path.name):
                raise ValueError('用例素材路径无效')
            encoded = base64.b64encode(path.read_bytes()).decode()
            return 'data:'+value['mime']+';base64,'+encoded if key == '$asset_url' else encoded
        return {k: expand(v) for k,v in value.items()}
    return value


def request(spec, item, step=0):
    body = expand(templates()[item['request_key']]['bodies'][step])
    body['model'] = spec['model']
    return body


def execution_key(item):
    # Original small scenarios intentionally remain independent for replay.
    return item.get('request_key', item['id'])


def next_request(spec, item, evidence):
    """Bind a next step to this side's live IDs/output, never saved report values."""
    from .wire import RESULTS
    template = templates()[item['request_key']]
    ev = evidence[-1]; observed = ev['observed']; native = observed['native']
    body = request(spec, item, len(evidence))
    mode, protocol = template['continuation'], item['protocol']
    if mode == 'previous_response_id':
        value = native.get('id')
        if not isinstance(value, str) or not value: raise ValueError('前一步没有可回传的响应 ID')
        body['previous_response_id'] = value
        return body
    key = 'input' if protocol == 'responses' else 'messages'
    if mode=='history':
        if protocol=='openai': ready=isinstance(native.get('choices',[{}])[0].get('message',{}).get('reasoning_content'),str)
        elif protocol=='anthropic': ready=any(c.get('type')=='thinking' and isinstance(c.get('signature'),str) and c['signature'] for c in native.get('content',[]))
        else: ready=any(c.get('type')=='reasoning' for c in native.get('output',[]))
        if not ready: raise ValueError('前一步未产生本场景需要的思考字段或签名，未发送思考历史回传请求')
    history = deepcopy(ev['request'][key])
    if isinstance(history, str): history = [{'role':'user', 'content':history}]
    if protocol == 'openai': history.append(deepcopy(native['choices'][0]['message']))
    elif protocol == 'anthropic': history.append({'role':'assistant', 'content':deepcopy(native['content'])})
    else: history.extend(deepcopy(native['output']))
    if mode == 'history':
        history.extend(body[key]); body[key] = history
        return body
    calls = observed['calls']; ids = [c.get('id') for c in calls]
    if not calls or any(not isinstance(v,str) or not v for v in ids) or len(ids)!=len(set(ids)):
        raise ValueError('前一步工具 ID 缺失或重复，未发送后续请求')
    if any(c.get('name')!='read_slot' or not isinstance(c.get('arguments'),dict) or c['arguments'].get('slot') not in RESULTS for c in calls):
        raise ValueError('前一步未返回本用例支持的工具参数，未发送后续请求')
    if protocol == 'anthropic':
        history.append({'role':'user','content':[{'type':'tool_result','tool_use_id':c['id'], 'content':RESULTS[c['arguments']['slot']]} for c in calls]})
    elif protocol == 'openai':
        history.extend({'role':'tool','tool_call_id':c['id'],'content':RESULTS[c['arguments']['slot']]} for c in calls)
    else:
        history.extend({'type':'function_call_output','call_id':c['id'],'output':RESULTS[c['arguments']['slot']]} for c in calls)
    body[key] = history
    return body


def _readiness():
    """Verify packaged fixtures, without downloading or touching user task data."""
    manifest=json.loads((ROOT/'manifest.json').read_text()); failures=[]
    for name,digest in {**manifest['assets'],**manifest['definitions']}.items():
        path=ROOT/name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=digest: failures.append(name)
    for profile,info in manifest['sources'].items():
        if len(definitions().get(profile,[]))!=info['entries']: failures.append(profile)
    for entries in definitions().values():
        for row in entries:
            if row['request_key'] not in templates(): failures.append(row['id'])
    return {'ready':not failures, 'entries':{k:len(v) for k,v in definitions().items()},
            'assets':len(manifest['assets']), 'missing':failures}


def readiness():
    try: return _readiness()
    except (OSError,ValueError,KeyError,TypeError) as exc:
        return {'ready':False,'entries':{},'assets':0,'missing':['内置用例或素材不可读取：'+type(exc).__name__]}


def select_path(value, path):
    """Small, non-executable JSON path: key, [index], [*], or [type-tag]."""
    parts=re.findall(r'([^.[\]]+)|\[([^\]]+)\]', path)
    values=[value]
    for name, selector in parts:
        found=[]
        for current in values:
            if name:
                if isinstance(current,dict) and name in current: found.append(current[name])
            elif isinstance(current,list):
                if selector=='*': found.extend(current)
                elif selector.isdigit():
                    if int(selector)<len(current): found.append(current[int(selector)])
                else: found.extend(v for v in current if isinstance(v,dict) and v.get('type')==selector)
        values=found
    return values


def shape(value):
    from .checks import typename
    if isinstance(value,dict): return {k:shape(v) for k,v in sorted(value.items())}
    if isinstance(value,list): return sorted({json.dumps(shape(v),sort_keys=True) for v in value})
    return typename(value)


def schema_errors(value, schema, path='$'):
    """Only the JSON Schema vocabulary present in the supplied fixtures."""
    from .checks import typename
    errors=[]; t=schema.get('type'); actual=typename(value)
    if t and not (actual==t or t=='number' and actual=='integer'): return [path+': 应为 '+t+'，实际 '+actual]
    if 'enum' in schema and json.dumps(value,sort_keys=True) not in [json.dumps(v,sort_keys=True) for v in schema['enum']]: errors.append(path+': 不在枚举范围')
    if isinstance(value,dict):
        for key in schema.get('required',[]):
            if key not in value: errors.append(path+'.'+key+': 缺少必填字段')
        properties=schema.get('properties',{})
        for key,v in value.items():
            if key in properties: errors.extend(schema_errors(v,properties[key],path+'.'+key))
            elif schema.get('additionalProperties') is False: errors.append(path+'.'+key+': 多余字段')
    if isinstance(value,list) and isinstance(schema.get('items'),dict):
        for i,v in enumerate(value): errors.extend(schema_errors(v,schema['items'],path+f'[{i}]'))
    return errors


def evaluate(item, evidence):
    from .checks import typename
    from .wire import events, json_value
    checks, facts = [], {}
    def add(id, name, expected, actual, passed=True, fact=None, scope='比较 A、B 实际观测；原报告预期只作辅助'):
        checks.append(dict(id=id,name=name,expected=expected,actual=actual,status='pass' if passed else 'fail',scope=scope))
        facts[id]={'observed':actual if fact is None else fact,'valid':bool(passed)}
    usable=bool(evidence)
    for i,ev in enumerate(evidence,1):
        status=ev.get('status'); observed=ev.get('observed') or {}; prefix=f'step{i}.'
        add(prefix+'http','HTTP 状态',200,status,status==200)
        if not ev.get('complete') or status is None or status in (401,403,429) or status>=500:
            usable=False
            add(prefix+'complete','响应完整性','完整响应',ev.get('error') or status,False)
            continue
        accepted=200<=status<300 and not observed.get('error')
        add(prefix+'handling','请求处理','接受请求','accepted' if accepted else 'rejected',accepted)
        if not accepted:
            error=observed.get('error'); add(prefix+'error','错误结构','可读错误',shape(error),bool(error))
            if isinstance(error,dict):
                for k in ('type','code','param'):
                    if k in error: add(prefix+'error.'+k,'错误字段 '+k,'实际错误',error[k])
            continue
        add(prefix+'format','返回模式','stream' if ev['request'].get('stream') else 'json','stream' if ev.get('stream') else 'json',bool(ev.get('stream'))==bool(ev['request'].get('stream')))
        add(prefix+'finish','结束状态','记录实际结束原因',observed.get('finish'))
        if i==1 and templates()[item['request_key']]['continuation']=='history':
            native=observed['native']; protocol=item['protocol']
            if protocol=='openai': actual=typename(native.get('choices',[{}])[0].get('message',{}).get('reasoning_content'))
            elif protocol=='anthropic': actual=[{'thinking':typename(c.get('thinking')),'signature':typename(c.get('signature')),'signature_nonempty':bool(c.get('signature'))} for c in native.get('content',[]) if c.get('type')=='thinking']
            else: actual=[shape(c) for c in native.get('output',[]) if c.get('type')=='reasoning']
            add(prefix+'history_fields','可回传的思考字段与签名','取得本侧真实思考历史',actual,bool(actual) and actual!='null')
    for number, rule in enumerate(item['checks']):
        step=rule['step']; id=f'step{step}.report{number}'; expected=rule['expected']; name=rule['name']
        if 'HTTP' in name: continue # Recorded once per request above.
        if step>len(evidence):
            add(id,name,expected,'未到达该步骤',False); continue
        ev=evidence[step-1]; o=ev.get('observed') or {}
        if not ev.get('complete') or not (200<=(ev.get('status') or 0)<300) or o.get('error'): continue
        native=o['native']; text=o['text'].strip(); stream=ev.get('stream',False)
        stream_events=events(ev['raw']) if stream else []
        def field(f, suffix=''):
            path=f['path']; source=f.get('source','native')
            if source=='events':
                vs=[v for event,payload in stream_events if not f.get('event') or f['event']==event for v in select_path(payload,path)]
            else: vs=select_path(o.get('usage') if source=='usage' else native,path)
            def valid(v):
                t=typename(v); types=f.get('types',[])
                return ((not types or t in types or t=='integer' and 'number' in types) and
                        (not f.get('nonempty') or bool(v)) and
                        ('minimum' not in f or type(v) in (int,float) and v>=f['minimum']) and
                        ('enum' not in f or any(json.dumps(v,sort_keys=True)==json.dumps(x,sort_keys=True) for x in f['enum'])))
            volatile=bool(re.search(r'(^|[.\]])(id|call_id|item_id|model|created|created_at|completed_at|signature|system_fingerprint|request_id)$',path))
            free_title=path=='title' or path.endswith('.title')
            numeric='usage' in path or source=='usage' or 'logprob' in path and path.endswith(('logprob','logprobs'))
            def normalize(v):
                if volatile or free_title: return {'type':typename(v),'nonempty':bool(v)}
                if numeric and type(v) in (int,float): return {'type':typename(v),'non_negative':v>=0,'minimum_met':v>=f.get('minimum',0)}
                if isinstance(v,(dict,list)): return {'type':typename(v),'nonempty':bool(v),'shape':shape(v),**({'length':len(v)} if isinstance(v,list) else {})}
                if path.endswith(('arguments','input')) and isinstance(v,str):
                    try:return json_value(v)
                    except ValueError:return {'invalid_json':v}
                if any(x in path for x in ('thinking','reasoning_content','reasoning.summary')): return {'type':typename(v),'nonempty':bool(v)}
                return {'type':typename(v),'value':v}
            normalized=[normalize(v) for v in vs]
            # Chunk size/count and random IDs vary; compare aggregate event field
            # values, not chunk boundaries. Missing event/field stays observable.
            if source=='events': normalized=sorted({json.dumps(v,sort_keys=True,ensure_ascii=False) for v in normalized})
            if source=='events' and path.endswith(('.content','.text','delta')) and all(isinstance(v,str) for v in vs):
                normalized={'type':'string','text':''.join(vs)} if vs else []
            actual={'matches':len(vs),'values':vs}
            scope='比较字段是否存在、类型及取值；对象比较结构，数组比较结构及长度'
            if volatile: scope='比较存在性、类型及是否为空；不比较随机 ID、时间或模型别名'
            elif free_title: scope='比较标题字段的存在性、类型及是否为空，不比较自由生成标题的措辞'
            elif numeric: scope='比较类型、非负性及声明范围；不比较用量或概率的精确数值'
            elif source=='events': scope='比较事件字段及拼接结果；不比较分片数量和边界'
            add(id+suffix,('流式事件 '+(f.get('event') or '')+' ' if source=='events' else '输出字段 ')+path,f,actual,bool(vs) and all(valid(v) for v in vs),normalized,scope)
        def tools(expected_calls=None, suffix='.tools', source=None):
            obs=source or o; calls=obs.get('calls',[])
            actual=sorted([{'name':c.get('name'),'arguments':c.get('arguments')} for c in calls],key=lambda c:json.dumps(c,sort_keys=True))
            wanted=sorted(expected_calls,key=lambda c:json.dumps(c,sort_keys=True)) if expected_calls is not None else None
            add(id+suffix,'工具名称与参数',wanted or '记录实际调用',actual,actual==wanted if wanted is not None else bool(calls))
            ids=[c.get('id') for c in calls]; valid=bool(ids) and all(isinstance(v,str) and v for v in ids) and len(set(ids))==len(ids)
            add(id+suffix+'.ids','工具 ID 完整且不重复',True,valid,valid)
        def json_output(value=None, allow_fence=False, auxiliary_expected=True):
            raw=text
            if allow_fence:
                match=re.fullmatch(r'```(?:json)?\s*([\s\S]*?)\s*```',raw)
                if match:raw=match.group(1)
            try: parsed=json_value(raw); actual={'parsed':True,'value':parsed}
            except ValueError: parsed=None; actual={'parsed':False,'text':raw}
            passed=actual['parsed'] and (json.dumps(parsed,sort_keys=True)==json.dumps(value,sort_keys=True) if auxiliary_expected else isinstance(parsed,(dict,list)))
            add(id+'.json','JSON 输出',value if auxiliary_expected else '合法 JSON',actual,passed)
            fmt=ev['request'].get('response_format', ev['request'].get('text',{}).get('format',{}))
            schema=fmt.get('schema') or fmt.get('json_schema',{}).get('schema')
            if schema:
                errors=schema_errors(parsed,schema) if actual['parsed'] else ['未返回合法 JSON']
                add(id+'.schema','JSON Schema：必填字段、类型及额外键',schema,errors,not errors)
        def mode(kind):
            if kind=='text':
                if 'Reply with exactly OK.' in json.dumps(ev['request']):
                    add(id+'.text_mode','固定正文','OK',text,text=='OK')
                else: add(id+'.text_mode','正文存在且为文本',True,bool(text),bool(text))
            elif kind=='tool': tools()
            elif kind=='echo_request_id':
                value=native.get('request_id'); add(id+'.request_id','请求标识回传',ev['request'].get('request_id'),value,value==ev['request'].get('request_id'))
            elif kind in ('usage_present_all','usage_absent_partial','usage_chunks','usage_final'):
                payloads=[d for _,d in stream_events if isinstance(d,dict) and d.get('choices') and any(c.get('delta',{}).get('content') for c in d['choices'])]
                valid_usage=lambda d:isinstance(d.get('usage'),dict) and bool(d['usage']) and all(type(v)is int and v>=0 for k,v in d['usage'].items() if k in ('prompt_tokens','completion_tokens','total_tokens'))
                with_usage=sum(valid_usage(d) for d in payloads)
                with_key=sum('usage' in d for d in payloads)
                def distribution(n): return 'missing' if not payloads else 'all' if n==len(payloads) else 'none' if not n else 'mixed'
                actual={'content_chunks':distribution(with_usage),'usage_keys':distribution(with_key),
                        'usage_types':sorted({typename(d['usage']) if 'usage' in d else 'missing' for d in payloads}),
                        'final_usage':bool(o.get('final_usage'))}
                passed=(with_key==len(payloads) if kind=='usage_present_all' else with_key<len(payloads) if kind=='usage_absent_partial' else with_usage==len(payloads) if kind=='usage_chunks' else not with_usage and actual['final_usage'])
                add(id+'.usage_position','流式用量字段及有效数值的出现位置',kind,actual,bool(payloads) and passed)
            else: raise ValueError('未实现的字段模式：'+kind)
        if name=='后续请求所需标识':
            if templates()[item['request_key']]['continuation']=='previous_response_id': field({'path':'id','types':['string'],'nonempty':True})
            else:
                ids=[c.get('id') for c in o.get('calls',[])]; valid=bool(ids) and all(isinstance(v,str) and v for v in ids) and len(ids)==len(set(ids))
                add(id,name,expected,{'count':len(ids),'unique_nonempty':valid},valid)
        elif name=='工具调用数量': add(id,name,expected,len(o['calls']),len(o['calls'])==expected)
        elif name=='原生响应结构': add(id,name,expected,shape(native),not o.get('error'))
        elif name=='标准答案':
            try: wanted=json_value(expected)
            except ValueError: wanted=expected
            try:
                actual=json_value(text)
                if not isinstance(wanted,dict) and isinstance(actual,dict) and set(actual)=={'answer'}: actual=actual['answer']
            except ValueError: actual=text
            add(id,'答案内容',wanted,actual,json.dumps(actual,sort_keys=True)==json.dumps(wanted,sort_keys=True))
        elif rule.get('path'): field({'path':rule['path']})
        elif isinstance(expected,dict):
            kind=expected.get('type')
            if kind=='field_contract':
                for n,f in enumerate(expected.get('fields',[])): field(f,'.field'+str(n))
                if expected.get('mode'): mode(expected['mode'])
            elif kind=='json': json_output(expected['value'],expected.get('allow_json_fence',False))
            elif kind=='thinking_off': add(id,'可见思考内容',False,o['reasoning_visible'],not o['reasoning_visible'])
            elif kind in ('tools','tool_stream_contract') or kind=='stream' and 'tool' in expected:
                wanted=expected.get('calls') or [{'name':expected['tool'],'arguments':expected.get('expected_args',{})}]
                tools(wanted)
                if kind in ('stream','tool_stream_contract'): add(id+'.stream','工具参数流式返回',True,stream,stream)
                if expected.get('stop_reason'): add(id+'.stop','工具结束原因',expected['stop_reason'],o['finish'],o['finish']==expected['stop_reason'])
            elif kind in ('text','stream'):
                if 'exact' in expected:
                    actual=text.casefold() if expected.get('case_insensitive') else text
                    wanted=expected['exact'].casefold() if expected.get('case_insensitive') else expected['exact']
                    add(id+'.text','返回正文',wanted,actual,actual==wanted)
                if 'contains' in expected:
                    found={marker:marker in text for marker in expected['contains']}
                    add(id+'.markers','正文中的指定信息',expected['contains'],found,all(found.values()))
                if kind=='stream' or expected.get('stream_required'): add(id+'.stream','流式文本',True,stream,stream)
                if expected.get('calls'): tools(expected['calls'],source=evidence[0]['observed'])
            elif kind=='web_search':
                # Evidence of built-in search output, not a claim that the network
                # or the factual answer has been independently verified.
                def find_search(v):
                    if isinstance(v,dict):
                        for k,x in v.items():
                            if k=='type' and isinstance(x,str) and ('search' in x or 'citation' in x): yield x
                            if k in ('web_search','search_results','citations') and x: yield k
                            yield from find_search(x)
                    elif isinstance(v,list):
                        for x in v: yield from find_search(x)
                traces=sorted(set(find_search(native)))
                add(id,'内置搜索的返回证据','搜索结果 / 调用 / 引用',traces,bool(traces),scope='比较搜索调用或引用结构，不比较实时网页内容，不据此证明真实联网')
            elif 'output_tokens' in expected:
                n=(o.get('usage') or {}).get('output_tokens',(o.get('usage') or {}).get('completion_tokens'))
                actual={'output_tokens':n,'finish':o['finish']};add(id,'输出上限与截断原因',expected,actual,actual==expected)
            else: raise ValueError('未实现的报告检查：'+str(expected))
        elif type(expected)is int:
            n=(o.get('usage') or {}).get('output_tokens',(o.get('usage') or {}).get('completion_tokens'))
            add(id,'输出 Token 上限',expected,n,n==expected)
        elif expected=='stream': add(id,'流式返回',True,stream,stream)
        elif expected=='tool_choice=none': add(id,'禁止工具调用',0,len(o['calls']),not o['calls'])
        elif expected=='thinking.type=disabled': add(id,'可见思考内容',False,o['reasoning_visible'],not o['reasoning_visible'])
        elif expected=='已声明 json_object 且最终正文为 JSON 对象': json_output(auxiliary_expected=False)
        elif expected is None and item.get('category')=='字段一致性':
            usage=o.get('usage'); add(id,'用量字段名称、层级与类型','原生 usage 结构',usage,isinstance(usage,dict) and bool(usage),shape(usage),scope='比较全部用量字段的名称、层级与类型，不比较 Token 数的精确值')
        elif expected is None: tools()
        elif isinstance(expected,str):
            try: wanted=json_value(expected)
            except ValueError: wanted=None
            if isinstance(wanted,(dict,list)): json_output(wanted)
            else: add(id+'.text','返回正文',expected,text,text==expected)
        else: raise ValueError('未实现的报告检查：'+str(expected))
    if item['steps']>1: add('steps','执行步骤',item['steps'],len(evidence),len(evidence)==item['steps'])
    passed=bool(checks) and all(c['status']=='pass' for c in checks)
    return dict(checks=checks,facts=facts,verdict='pass' if passed else 'fail' if usable else 'unknown',
                reference_usable=usable,evidence_complete=usable,
                reason='已采集用例声明的行为' if usable else '响应未完整采集，或鉴权、限流、服务异常')
