/* Pair comparison uses the console's saved targets, task lifecycle and connectivity. */
window.TVVInterface = function({root, api, esc, legacyProtocol, objects, objectsReady, replayTargetB, replay, changed, showError, withButton, renderDropdown, setDropdown}) {
  const q=s=>root.querySelector(s);
  const protocolOrder=['openai','anthropic','responses'];
  const protocolPaths={openai:'/chat/completions',anthropic:'/messages',responses:'/responses'};
  const expandedGroups=new Map();
  let meta=null,ids=[],lastCatalog='',targetId='',targetKey='',previewKey='',timer=null,generation=0;
  function selectedCatalog(){return meta?.catalogs[q('#interface-profile').value]||[];}
  function protocols(){return [...new Set(selectedCatalog().filter(c=>ids.includes(c.id)).map(c=>c.protocol))];}
  function targetB(){return {object_id:targetId,model:q('#interface-model-b').value.trim(),provider_name:q('#interface-provider-b').value.trim()};}
  function snapshot(){return {case_ids:ids,target_b:targetB(),options:{operation:'direct',profile:q('#interface-profile').value,timeout:q('#interface-timeout').value,'provider-name':q('#th-provider-name').value.trim()}};}
  function syncTargets(){
    const pinned=replayTargetB(),rows=pinned?[pinned]:objects();
    if(pinned)targetId=pinned.id;
    else if(objectsReady()&&!rows.some(o=>o.id===targetId))targetId='';
    const key=JSON.stringify([pinned?.id,rows.map(o=>[o.id,o.name,o.url,o.has_api_key])]);
    if(key!==targetKey){
      targetKey=key;
      renderDropdown('interface-target-b',[{value:'',label:rows.length?'请选择测试对象':'暂无测试对象'},...rows.map(o=>({value:o.id,label:o.name+(pinned?'（原任务配置）':''),sub:o.url+(o.has_api_key?' · 已保存密钥':'')}))],targetId);
    }
    q('#interface-target-b').disabled=!!pinned;setDropdown('interface-target-b',targetId);
    const selected=rows.find(o=>o.id===targetId);
    q('#interface-target-b-note').textContent=selected?selected.url+(pinned?' · 重放沿用原任务端点和密钥':''):'没有可选对象时，先到“测试对象”页新增。';
  }
  function outputLimit(c){const x=c.output_limit;return !x?.sent?'不传输出上限，使用服务端默认':x.field+' = '+JSON.stringify(x.value)+(c.kind==='invalid_limit'?'（故意传入的异常值）':'（用例指定）');}
  function visibleCases(){const search=q('#interface-search').value.trim().toLowerCase(),protocol=q('#interface-filter-protocol').value;return selectedCatalog().filter(c=>(!protocol||c.protocol===protocol)&&(!search||[c.name,c.purpose,c.category,c.source_profile].join(' ').toLowerCase().includes(search)));}
  function requestCount(cases){return [...new Map(cases.map(c=>[c.request_key||c.id,c.steps])).values()].reduce((a,b)=>a+b,0)*2;}
  function updateCaseCounts(){
    const all=selectedCatalog(),visible=visibleCases(),selected=new Set(ids);
    for(const group of ['common','special']){
      const total=all.filter(c=>c.group===group),shown=visible.filter(c=>c.group===group);
      q('#interface-'+group+'-count').textContent=total.length+' 项 · 已选 '+total.filter(c=>selected.has(c.id)).length;
      for(const panel of q('#interface-'+group).querySelectorAll('[data-interface-protocol]')){
        const protocol=panel.dataset.interfaceProtocol,rows=total.filter(c=>c.protocol===protocol),shownRows=shown.filter(c=>c.protocol===protocol);
        panel.querySelector('[data-interface-protocol-count]').textContent=(shownRows.length===rows.length?'共 '+rows.length+' 项':'显示 '+shownRows.length+' / '+rows.length+' 项')+' · 已选 '+rows.filter(c=>selected.has(c.id)).length;
        const button=panel.querySelector('[data-interface-selection]');
        const allSelected=shownRows.length>0&&shownRows.every(c=>selected.has(c.id));
        const filtered=shownRows.length!==rows.length;
        const label=allSelected?(filtered?'取消筛选项全选':'取消全选'):(filtered?'全选筛选项':'全选本组');
        if(button.getAttribute('aria-busy')==='true')button.dataset.idleText=label;else button.textContent=label;
        button.setAttribute('aria-label',(group==='common'?'通用能力':'模型特殊能力')+' · '+meta.protocols[protocol]+'：'+label);
      }
    }
  }
  function caseCard(c){
    const prefix='['+meta.protocols[c.protocol]+'] ',name=c.name.startsWith(prefix)?c.name.slice(prefix.length):c.name;
    return '<label class="th-dataset"><input type="checkbox" data-interface-case="'+esc(c.id)+'"'+(ids.includes(c.id)?' checked':'')+'><span>'+esc(name)+'<small>'+esc(c.purpose)+'</small><small>'+esc(outputLimit(c))+'</small><small>'+esc(c.source_row?(c.source_profile==='deepseek_flash'?'DeepSeek':'GLM')+' 参考 · 第 '+c.source_row+' 项 · '+c.category:'原有用例')+' · 每平台最多 '+c.steps+' 次请求</small>'+(c.notes||[]).map(note=>'<small>'+esc(note)+'</small>').join('')+'</span></label>';
  }
  function renderCases(){
    const visible=visibleCases(),all=selectedCatalog();
    const filtered=!!(q('#interface-search').value.trim()||q('#interface-filter-protocol').value);
    for(const group of ['common','special']){
      const rows=visible.filter(c=>c.group===group),total=all.filter(c=>c.group===group);
      q('#interface-'+group).innerHTML=protocolOrder.map(protocol=>{
        const cases=rows.filter(c=>c.protocol===protocol);if(!cases.length)return '';
        const key=group+'.'+protocol,bodyId='interface-cases-'+group+'-'+protocol;
        const open=expandedGroups.get(key)??filtered,label=meta.protocols[protocol];
        return '<section class="th-interface-protocol" data-interface-protocol="'+protocol+'"><div class="th-interface-protocol-head"><button type="button" class="th-interface-protocol-toggle" data-interface-toggle="'+key+'" aria-expanded="'+open+'" aria-controls="'+bodyId+'"><span class="th-interface-chevron" aria-hidden="true">›</span><span><strong>'+esc(label)+'</strong><small>'+esc(protocolPaths[protocol])+'</small></span><span class="th-interface-protocol-count" data-interface-protocol-count></span></button><div class="th-interface-protocol-actions"><button type="button" class="th-link-button" data-interface-selection="'+group+'" data-interface-scope="'+protocol+'">全选本组</button></div></div><div class="th-interface-protocol-body" id="'+bodyId+'"'+(open?'':' hidden')+'><div class="th-grid">'+cases.map(caseCard).join('')+'</div></div></section>';
      }).join('')||'<p class="th-note">'+(total.length?'当前筛选条件下没有测试项。':'当前规则没有模型特殊测试项。')+'</p>';
    }
    updateCaseCounts();
    q('#interface-filter-count').textContent='当前显示 '+visible.length+' / '+all.length+' 项。筛选只影响显示，不会取消已选项。';
  }
  function update(){
    syncTargets();if(!meta)return;
    const profile=q('#interface-profile').value;
    setDropdown('interface-profile',profile);
    if(lastCatalog!==profile){
      lastCatalog=profile;const cases=selectedCatalog();ids=ids.filter(id=>cases.some(c=>c.id===id));
      expandedGroups.clear();
      renderCases();
    }
    updateCaseCounts();
    q('#interface-basis').textContent=meta.profiles[profile]?.basis||'';
    const chosen=selectedCatalog().filter(c=>ids.includes(c.id));
    q('#th-selection-summary').textContent='已选择 '+chosen.length+' 个用例 · 两个平台';
    q('#th-selection-detail').textContent='合并相同请求后，两侧合计最多 '+requestCount(chosen)+' 次测试请求；连通性检查另发 '+(protocols().length*2)+' 次请求。';
    const body={mode:'consistency',model:q('#th-model').value.trim()||'preview',replay_id:replay(),...snapshot()};
    const key=JSON.stringify(body);if(previewKey===key)return;previewKey=key;clearTimeout(timer);const current=++generation;
    if(!ids.length){q('#interface-plan').textContent='请选择测试用例。';return;}
    if(!body.target_b.object_id||!body.target_b.model){q('#interface-plan').textContent='请选择平台 B 的测试对象并填写模型名称。';return;}
    q('#interface-plan').textContent='正在核对双平台请求计划…';
    timer=setTimeout(async()=>{try{const r=await api('/interface/plan','POST',body);if(current===generation)q('#interface-plan').textContent=r.cases.length+' 个用例，合并为 '+r.request_groups+' 组请求，两侧合计最多 '+r.requests_max+' 次测试请求。本次直接请求 A、B。';}catch(e){if(current===generation)q('#interface-plan').textContent=e.message;}},250);
  }
  function restore(saved){
    if(!saved)return;
    for(const k of ['profile','timeout'])if(saved.options?.[k]!==undefined)q('#interface-'+k).value=saved.options[k];
    if(saved.options?.['provider-name']!==undefined)q('#th-provider-name').value=saved.options['provider-name'];
    targetId=saved.target_b?.object_id||'';q('#interface-model-b').value=saved.target_b?.model||'';q('#interface-provider-b').value=saved.target_b?.provider_name||'';
    ids=Array.isArray(saved.case_ids)?saved.case_ids.map(id=>id.includes('__')?id:(saved.protocol||legacyProtocol()||'openai')+'__'+id):[];
    lastCatalog='';previewKey='';update();
  }
  for(const panel of [q('#interface-panel'),q('#interface-target-b-card')]){
  panel.addEventListener('change',e=>{
    if(e.target.id==='interface-filter-protocol'){expandedGroups.clear();renderCases();return;}
    if(e.target.dataset.interfaceCase){const id=e.target.dataset.interfaceCase;ids=e.target.checked?[...new Set([...ids,id])]:ids.filter(v=>v!==id);}
    if(e.target.id==='interface-target-b')targetId=e.target.value;
    changed();
  });
  panel.addEventListener('input',e=>{if(['interface-model-b','interface-provider-b','interface-timeout'].includes(e.target.id))changed();});
  }
  q('#interface-search').addEventListener('input',()=>{expandedGroups.clear();renderCases();});
  q('#interface-panel').addEventListener('click',e=>{
    const toggle=e.target.closest('[data-interface-toggle]');
    if(toggle){
      const open=toggle.getAttribute('aria-expanded')!=='true';expandedGroups.set(toggle.dataset.interfaceToggle,open);
      toggle.setAttribute('aria-expanded',String(open));q('#'+toggle.getAttribute('aria-controls')).hidden=!open;return;
    }
    const button=e.target.closest('[data-interface-selection]');if(!button)return;
    const group=button.dataset.interfaceSelection,protocol=button.dataset.interfaceScope;
    const visible=visibleCases().filter(c=>c.group===group&&c.protocol===protocol).map(c=>c.id);
    if(!visible.length)return;
    const allSelected=visible.every(id=>ids.includes(id));
    withButton(button,allSelected?'正在取消…':'正在选中…',async()=>{
      ids=allSelected?ids.filter(id=>!visible.includes(id)):[...new Set([...ids,...visible])];
      const selected=new Set(ids);for(const input of root.querySelectorAll('[data-interface-case]'))input.checked=selected.has(input.dataset.interfaceCase);
      updateCaseCounts();changed();
    }).catch(showError);
  });
  q('#interface-check').addEventListener('click',()=>withButton(q('#interface-check'),'正在检查…',async()=>{const r=await api('/interface/readiness');q('#interface-ready').textContent=(r.ready?'已就绪':'未就绪')+' · Python '+r.python+' · httpx '+r.httpx+'（要求 '+r.expected_httpx+'） · '+r.message;}).catch(showError));
  window.addEventListener('message',e=>{
    const frame=q('#interface-report-frame');
    if(frame&&e.source===frame.contentWindow&&e.data?.type==='tvv-report-height'&&Number.isFinite(e.data.height))frame.style.height=Math.max(600,Math.min(40000,e.data.height))+'px';
  });
  function results(task){
    if(!task.interface_results)return '<p class="th-note">正在采集测试证据，任务结束后在这里显示报告。</p>';
    const url='/api/tasks/'+encodeURIComponent(task.id)+'/interface-report';
    return '<p class="th-note"><a href="'+url+'" target="_blank" rel="noopener">在新窗口查看完整报告</a></p><iframe id="interface-report-frame" title="接口一致性报告" src="'+url+'" style="width:100%;height:1000px;border:0;border-radius:12px;background:#f6f8fb"></iframe>';
  }
  return {
    async load(saved){meta=await api('/interface/catalog');q('#interface-timeout').value=meta.defaults.timeout;if(saved?.timeout_default===undefined&&String(saved?.options?.timeout)==='60')saved={...saved,options:{...saved.options,timeout:String(meta.defaults.timeout)}};renderDropdown('interface-profile',Object.entries(meta.profiles).map(([value,p])=>({value,label:p.name})),q('#interface-profile').value);restore(saved);update();},
    update,protocols,targetB,results,snapshot(){return {...snapshot(),timeout_default:meta?.defaults.timeout};},body(){return snapshot();},replay(task){restore(task.spec);},history(){}
  };
};
