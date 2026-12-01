"""Compile the two supplied HTML reports into inert fixtures; never execute HTML/JS.

Usage: python scripts/import_interface_reports.py DEEPSEEK.html GLM.html
Only request bodies, declared checks and source identifiers are retained. No saved
response, endpoint, header, credential, verdict or latency enters the runnable suite.
"""
import base64
from copy import deepcopy
import gzip
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1] / 'thvv/consistency/fixtures'
PROTOCOLS = {'chat': 'openai', 'messages': 'anthropic', 'responses': 'responses'}
NAMES = {
    'arith-17x23':'整数计算：17 × 23', 'json-object-ok-value-8':'嵌套 JSON：布尔值与数值',
    'logic-red-box-heavy':'条件推理：红盒重量', 'pipe-upper-alpha-bravo-charlie-no-punct':'严格文本格式：大写单词与分隔符',
    'sort-asc-csv-711-761-715-406-748-846':'整数升序排序：六个数字', 'json-exact-pair-80-83':'JSON 数对：差值与奇偶',
    'table-sum-10-10-17-40-23':'表格金额求和：样本一', 'table-sum-31-21-29-33-36':'表格金额求和：样本二',
    'extract-code-west-2284':'地区编号提取：WEST', 'extract-code-east-7322':'地区编号提取：EAST',
    'arith-17x23-plus-5-plain':'整数计算：17 × 23 + 5，仅输出数字', 'algebra-x-plus-7-eq-15':'一元方程：x + 7 = 15',
    'one-word-hello':'严格文本格式：只输出 hello', 'english-1plus1':'英文题目：1 + 1',
    'json-schema-person-tom-30':'JSON 对象：姓名与年龄', 'json-schema-array-1-2-3':'JSON 数组：1、2、3',
    'extract-birth-date-alice':'出生日期提取', 'extract-name-zhangsan':'联系人姓名提取', 'sum-3-7-10':'数列求和：3、7、10',
    'sort-asc-5-2-9':'整数升序排序：5、2、9', 'logic-cats-fear-water':'条件推理：猫是否怕水',
    'max-of-77-60-68-33':'最大值查找：77、60、68、33', 'json-only-ok-true':'JSON 对象：ok 为 true',
}


class Node:
    def __init__(self, tag='', attrs=(), parent=None):
        self.tag, self.attrs, self.parent, self.parts = tag, dict(attrs), parent, []
    def text(self): return ''.join(p.text() if isinstance(p, Node) else p for p in self.parts)
    def walk(self):
        yield self
        for part in self.parts:
            if isinstance(part, Node): yield from part.walk()
    def find(self, cls=None, tag=None):
        return [n for n in self.walk() if (tag is None or n.tag == tag) and
                (cls is None or cls in n.attrs.get('class', '').split())]


class Parser(HTMLParser):
    def __init__(self, text):
        super().__init__(); self.root = self.current = Node(); self.feed(text)
    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.current); self.current.parts.append(node)
        if tag not in {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}:
            self.current = node
    def handle_endtag(self, tag):
        node = self.current
        while node.parent:
            if node.tag == tag: self.current = node.parent; return
            node = node.parent
    def handle_data(self, text): self.current.parts.append(text)


def canonical(value): return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
def digest(value): return hashlib.sha256(canonical(value).encode()).hexdigest()
def clean(text): return re.sub(r'\s+', ' ', text).strip()


def extract(path):
    rows = []
    for index, card in enumerate(Parser(path.read_text()).root.find('case-card')):
        packed = card.find('packed-evidence')
        root = Parser(gzip.decompress(base64.b64decode(packed[0].attrs['data-gzip'])).decode()).root if packed else card
        title = clean(card.find('case-name')[0].text()).removesuffix(card.attrs['data-category']+' · 被测服务')
        bodies = [json.loads(pre.text()) for panel in root.find('input-panel') for pre in panel.find('payload-json')]
        checks = []
        for block in root.find('assertion-raw'):
            data = json.loads(block.find(tag='pre')[0].text()); row = block
            while row.parent and row.tag != 'tr': row = row.parent
            step = re.search(r'步骤 STEP-(\d+)', row.text())
            checks.append({'name': clean(row.find(tag='td')[0].text()), 'step': int(step.group(1)) if step else 1,
                           'expected': data['expected'], 'path': data.get('actual', {}).get('path') if isinstance(data.get('actual'), dict) else None})
        record = json.loads(root.find(tag='pre')[-1].text())
        rows.append(dict(title=title, category=card.attrs['data-category'], bodies=bodies, checks=checks,
                         source_id=record['case_id'], source_row=index+1))
    return rows


def compile_reports(paths):
    ROOT.mkdir(parents=True, exist_ok=True)
    sources = {name: extract(path) for name, path in zip(('deepseek_flash','glm_flash'), paths)}
    # Original attachments survive in Messages bodies even where data: URLs were
    # redacted in Chat/Responses. Reuse those same bytes across all three protocols.
    images = {}
    for rows in sources.values():
        for row in rows:
            if ' · messages · ' not in row['title']: continue
            content = row['bodies'][0]['messages'][0].get('content', [])
            found = [p['source'] for p in content if isinstance(p, dict) and p.get('type') == 'image'] if isinstance(content, list) else []
            if found: images[row['title'].split(' · ', 2)[2]] = found
    png = next(s for s in images['PNG 和 JPEG 同请求的附件顺序正确'] if s['media_type'] == 'image/png')
    # The valid image parameter probe is a solid red image, recovered separately below.
    templates, catalogs, assets = {}, {}, {}
    def store_asset(raw, suffix):
        name = hashlib.sha256(raw).hexdigest()+suffix
        assets[name] = raw
        return name
    def pack(value):
        if isinstance(value, list): return [pack(v) for v in value]
        if isinstance(value, dict):
            if value.get('type') == 'base64' and value.get('media_type') and isinstance(value.get('data'), str):
                v = dict(value); suffix = {'image/png':'.png','image/jpeg':'.jpg','application/pdf':'.pdf'}.get(v['media_type'],'.bin')
                v['data'] = {'$asset_base64': store_asset(base64.b64decode(v['data'], validate=True), suffix)}
                return {k: pack(x) for k,x in v.items()}
            return {k: pack(v) for k,v in value.items()}
        if isinstance(value, str) and value.startswith('data:'):
            header, data = value.split(',',1)
            if ';base64' in header:
                mime = header[5:].split(';')[0]
                return {'$asset_url':store_asset(base64.b64decode(data, validate=True), {'image/png':'.png','image/jpeg':'.jpg','application/pdf':'.pdf'}.get(mime,'.bin')), 'mime':mime}
        return value
    # Recover any intact red-square URL from the equivalent report input panels.
    red_url = None
    for rows in sources.values():
        for row in rows:
            if 'valid messages[0].content[1].image_url.url' in row['title']:
                v = row['bodies'][0]['messages'][0]['content'][1]['image_url']['url']
                if v.startswith('data:'): red_url = v
    if red_url is None:
        # A deterministic one-pixel red fixture for the declared colour probe.
        # No imaging package or external download is needed at build or runtime.
        import struct, zlib
        def chunk(kind, data): return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
        raw = b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',32,32,8,2,0,0,0))+chunk(b'IDAT',zlib.compress((b'\x00'+b'\xff\x00\x00'*32)*32))+chunk(b'IEND',b'')
        red_url = 'data:image/png;base64,'+base64.b64encode(raw).decode()
    for profile, rows in sources.items():
        entries = []
        for row in rows:
            title = row['title']; group, proto, label = title.split(' · ',2)
            bodies = deepcopy(row['bodies']); checks = deepcopy(row['checks']); notes = []
            # Redaction affected literal true inside two prompts; the JSON check
            # and the other supplied report retain the unredacted boolean.
            def repair(value):
                if isinstance(value, dict): return {k:repair(v) for k,v in value.items()}
                if isinstance(value, list): return [repair(v) for v in value]
                if isinstance(value, str): return re.sub(r'("ok"\s*:\s*)\[已隐藏\]',r'\g<1>true',value)
                return value
            bodies, checks = repair(bodies), repair(checks)
            image_sources = images.get(label)
            if '长文本、图片和 PDF' in label or '读出 PNG' in label: image_sources = [png]
            image_index = 0
            def restore(value):
                nonlocal image_index
                if isinstance(value, dict):
                    out={}
                    for key, val in value.items():
                        if key in ('url','image_url') and val == '[已隐藏]':
                            if 'valid messages[0].content[1].image_url.url' in label:
                                out[key] = red_url; notes.append('原报告图片链接已脱敏；使用同目的的内置纯红色图片。')
                            else:
                                assert image_sources, title
                                source = image_sources[image_index]; image_index += 1
                                out[key] = 'data:'+source['media_type']+';base64,'+source['data']
                        else: out[key]=restore(val)
                    return out
                if isinstance(value,list):return [restore(v) for v in value]
                return value
            bodies = [restore(b) for b in bodies]
            continuation = None
            if len(bodies)>1:
                continuation = 'previous_response_id' if 'previous_response_id' in bodies[-1] else 'tools' if bodies[0].get('tools') else 'history'
            elif 'reasoning_content' in canonical(bodies) and '[推理正文已隐藏]' in canonical(bodies):
                initial=deepcopy(bodies[0]); initial['messages']=initial['messages'][:1]
                bodies.insert(0,initial); continuation='history'
                for c in checks: c['step']=2
                notes.append('历史思考内容已脱敏；先请求本平台生成真实历史，再回传。')
            if continuation:
                last=bodies[-1]; key='input' if proto=='responses' else 'messages'
                if continuation=='tools':
                    # All real-ID tool-roundtrip cases use read_slot north/south.
                    last.pop(key); last.pop('previous_response_id',None)
                elif continuation=='history':
                    last[key]=[last[key][-1]]
                else: last.pop('previous_response_id')
            for body in bodies: body['model']='${model}'
            assert '已隐藏' not in canonical(bodies), title
            template={'protocol':PROTOCOLS[proto], 'bodies':pack(bodies), 'continuation':continuation}
            key=digest(template); templates[key]=template
            display=re.sub(r' · [a-f0-9]{8}$','',label).replace('输出字段 输出字段 ','输出字段 ')
            display=re.sub(r'^输入参数 题目\d+：\[[^]]+\]\s*','',display)
            display=display.replace('[已隐藏]','true')
            display=NAMES.get(display,display).split('：预期')[0]
            display=re.sub(r'^输入参数 valid (.+)$',r'请求参数：\1（有效值）',display)
            limit='max_output_tokens' if proto=='responses' else 'max_tokens'
            entries.append(dict(id=PROTOCOLS[proto]+'__report_'+profile+'_'+row['source_id'].split('.')[-1],
                name=display, purpose=display.split('：预期')[0]+'；以平台 A 的实测行为为基准比较 B。',
                group='common' if group=='通用' else 'special', protocol=PROTOCOLS[proto], kind='report',
                steps=len(bodies), request_key=key, checks=checks, category=row['category'],
                source_id=row['source_id'], source_row=row['source_row'], source_profile=profile, source_title=title,
                notes=list(dict.fromkeys(notes)), input_chars=len(canonical(bodies)),
                output_limit={'field':limit,'sent':limit in bodies[0],**({'value':bodies[0][limit]} if limit in bodies[0] else {})}))
        assert len({r['id'] for r in entries})==len(entries)
        catalogs[profile]=entries
    (ROOT/'catalog.json').write_text(json.dumps(catalogs,ensure_ascii=False,indent=2)+'\n')
    (ROOT/'requests.json.gz').write_bytes(gzip.compress(canonical(templates).encode(),mtime=0))
    for name,raw in assets.items(): (ROOT/name).write_bytes(raw)
    manifest={'schema':1,'sources':{p:{'file':path.name,'sha256':hashlib.sha256(path.read_bytes()).hexdigest(), 'entries':len(catalogs[p])}
        for p,path in zip(sources,paths)},'request_sequences':len(templates), 'assets':{n:hashlib.sha256(b).hexdigest() for n,b in assets.items()}}
    manifest['definitions']={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in ('catalog.json','requests.json.gz')}
    (ROOT/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'entries':{k:len(v) for k,v in catalogs.items()},'requests':len(templates),'assets':len(assets)},ensure_ascii=False))


if __name__=='__main__':
    if len(sys.argv)!=3: raise SystemExit(__doc__)
    compile_reports([Path(p) for p in sys.argv[1:]])
