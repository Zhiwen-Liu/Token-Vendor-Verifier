/* Pair comparison uses the console's saved targets, task lifecycle and connectivity. */
window.TVVInterface = function({root, api, esc, legacyProtocol, objects, objectsReady, replayTargetB, replay, changed, showError, withButton, renderDropdown, setDropdown}) {
  const q=s=>root.querySelector(s);
  const protocolOrder=['openai','anthropic','responses'];
  const protocolPaths={openai:'/chat/completions',anthropic:'/messages',responses:'/responses'};
  const groupTag={common:'基础',special:'厂商专属',advanced:'进阶'};
  const bucketOrder=['基础协议','厂商专属','工具调用','深度思考','多模态 VLM','输入计费探测','缓存命中探测'];
  function quickBucket(c){
    if(c.group==='common')return '基础协议';
    if(c.group==='special')return '厂商专属';
    if(c.category==='多模态 VLM')return '多模态 VLM';
    if(c.category==='缓存命中探测')return '缓存命中探测';
    if(c.category==='输入计费与加工')return '输入计费探测';
    if(c.category==='深度思考'||c.category==='特殊标记解析')return '深度思考';
    return '工具调用';
  }
  const legacyProfileMap={zhipu_basic:'zhipu',zhipu_anthropic:'zhipu',zhipu_responses:'zhipu',glm_flash:'zhipu',deepseek_flash:'deepseek'};
  const expandedProtocols=new Map();
  let meta=null,ids=[],lastCatalog='',targetId='',targetKey='',previewKey='',timer=null,generation=0;
  function defaultProfile(){return meta?.default_profile||Object.keys(meta?.profiles||{})[0]||'zhipu';}
  function resolveProfile(v){const mapped=legacyProfileMap[v]||v;return meta?.profiles?.[mapped]?mapped:defaultProfile();}
  function activeProfile(){return resolveProfile(q('#interface-profile').value);}
  function selectedCatalog(){return meta?.catalogs[activeProfile()]||[];}
  function protocols(){return [...new Set(selectedCatalog().filter(c=>ids.includes(c.id)).map(c=>c.protocol))];}
  function targetB(){const ch=q('#interface-channel-b').value.trim();return {object_id:targetId,model:q('#interface-model-b').value.trim(),provider_name:q('#interface-provider-b').value.trim(),...(ch?{channel:ch}:{})};}
  function snapshot(){const ch=q('#th-channel').value.trim();return {case_ids:ids,target_b:targetB(),options:{operation:'direct',profile:activeProfile(),timeout:q('#interface-timeout').value,'provider-name':q('#th-provider-name').value.trim(),...(ch?{channel:ch}:{})}};}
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
    q('#interface-target-b-note').textContent=selected?selected.url+(selected.anthropic_url?' · Anthropic：'+selected.anthropic_url:'')+(pinned?' · 重放沿用原任务端点和密钥':''):'没有可选对象时，先到“测试对象”页新增。';
  }
  function paramsSummary(c){
    const params=c.summary_params||{};
    const parts=Object.entries(params).map(([k,v])=>k+'='+JSON.stringify(v));
    if(parts.length)return '关键参数：'+parts.join(' · ');
    const x=c.output_limit;
    return !x?.sent?'不传输出上限，使用服务端默认':x.field+' = '+JSON.stringify(x.value);
  }
  function visibleCases(){
    const search=q('#interface-search').value.trim().toLowerCase(),protocol=q('#interface-filter-protocol').value;
    return selectedCatalog().filter(c=>(!protocol||c.protocol===protocol)&&(!search||[c.name,c.purpose,c.category,c.doc_ref,groupTag[c.group]||''].join(' ').toLowerCase().includes(search)));
  }
  function requestCount(cases){return [...new Map(cases.map(c=>[c.request_key||c.id,c.steps])).values()].reduce((a,b)=>a+b,0)*2;}
  function updateCaseCounts(){
    const all=selectedCatalog(),visible=visibleCases(),selected=new Set(ids);
    const totalSelected=all.filter(c=>selected.has(c.id)).length;
    q('#interface-total-count').textContent='共 '+all.length+' 项 · 已选 '+totalSelected;
    const clearBtn=q('#interface-clear-all');
    if(clearBtn)clearBtn.disabled=totalSelected===0;
    for(const panel of q('#interface-protocols').querySelectorAll('[data-interface-protocol]')){
      const protocol=panel.dataset.interfaceProtocol;
      const rows=all.filter(c=>c.protocol===protocol),shownRows=visible.filter(c=>c.protocol===protocol);
      panel.querySelector('[data-interface-protocol-count]').textContent=(shownRows.length===rows.length?'共 '+rows.length+' 项':'显示 '+shownRows.length+' / '+rows.length+' 项')+' · 已选 '+rows.filter(c=>selected.has(c.id)).length;
      const allBtn=panel.querySelector('[data-interface-selection="all"]');
      const allSelected=shownRows.length>0&&shownRows.every(c=>selected.has(c.id));
      const filtered=shownRows.length!==rows.length;
      const allLabel=allSelected?(filtered?'取消筛选项全选':'取消全选'):(filtered?'全选筛选项':'全选本协议');
      if(allBtn.getAttribute('aria-busy')==='true')allBtn.dataset.idleText=allLabel;else allBtn.textContent=allLabel;
      const baseBtn=panel.querySelector('[data-interface-selection="common"]');
      if(baseBtn){
        const baseRows=shownRows.filter(c=>c.group==='common');
        const baseSelected=baseRows.length>0&&baseRows.every(c=>selected.has(c.id));
        const baseLabel=baseSelected?'取消基础项':'只选基础项';
        if(baseBtn.getAttribute('aria-busy')==='true')baseBtn.dataset.idleText=baseLabel;else baseBtn.textContent=baseLabel;
      }
      for(const chip of panel.querySelectorAll('[data-interface-cat-toggle]')){
        const cat=chip.dataset.interfaceCatToggle;
        const catRows=shownRows.filter(c=>quickBucket(c)===cat);
        const picked=catRows.filter(c=>selected.has(c.id)).length;
        const state=picked===0?'none':picked===catRows.length?'all':'partial';
        chip.dataset.state=state;
        chip.setAttribute('aria-pressed',state==='all'?'true':state==='partial'?'mixed':'false');
        const labelEl=chip.querySelector('[data-cat-name]');
        if(labelEl)labelEl.textContent=(state==='all'?'✓ ':'')+cat;
        const countEl=chip.querySelector('.th-cat-count');
        if(countEl)countEl.textContent=picked+'/'+catRows.length;
      }
    }
  }
  function caseCard(c){
    const prefix='['+meta.protocols[c.protocol]+'] ',name=c.name.startsWith(prefix)?c.name.slice(prefix.length):c.name;
    const badge=[groupTag[c.group],c.category].filter(Boolean).join(' · ');
    const doc=c.doc_ref?'<small>依据：'+esc(c.doc_ref)+'</small>':'';
    return '<label class="th-dataset"><input type="checkbox" data-interface-case="'+esc(c.id)+'"'+(ids.includes(c.id)?' checked':'')+'><span>'+esc((badge?'['+badge+'] ':'')+name)+'<small>'+esc(c.purpose)+'</small>'+doc+'<small>'+esc(paramsSummary(c))+' · 每平台 '+c.steps+' 次请求</small>'+(c.notes||[]).map(note=>'<small>'+esc(note)+'</small>').join('')+'</span></label>';
  }
  function renderCases(){
    const visible=visibleCases(),all=selectedCatalog();
    const filtered=!!(q('#interface-search').value.trim()||q('#interface-filter-protocol').value);
    const hints=meta.profiles[activeProfile()]?.protocol_hints||{};
    const panels=protocolOrder.map(protocol=>{
      const cases=visible.filter(c=>c.protocol===protocol);if(!cases.length)return '';
      const bodyId='interface-cases-'+protocol;
      const open=expandedProtocols.get(protocol)??(filtered||protocol==='openai');
      const label=meta.protocols[protocol];
      const sub=protocolPaths[protocol]+(hints[protocol]?' · '+hints[protocol]:'');
      const hasBase=cases.some(c=>c.group==='common')&&cases.some(c=>c.group!=='common');
      const baseAction=hasBase?'<button type="button" class="th-link-button" data-interface-selection="common" data-interface-scope="'+protocol+'">只选基础项</button>':'';
      const presentBuckets=new Set(cases.map(quickBucket));
      const categories=bucketOrder.filter(b=>presentBuckets.has(b));
      const catBar=categories.length>1?'<div class="th-interface-cat-bar" role="group" aria-label="'+esc(label)+' 快捷选择"><span class="th-interface-cat-label">快捷选择：</span>'+categories.map(cat=>'<button type="button" class="th-cat-chip" data-interface-cat-toggle="'+esc(cat)+'" data-interface-scope="'+protocol+'" data-state="none" aria-pressed="false"><span data-cat-name>'+esc(cat)+'</span><span class="th-cat-count"></span></button>').join('')+'</div>':'';
      return '<section class="th-interface-protocol" data-interface-protocol="'+protocol+'"><div class="th-interface-protocol-head"><button type="button" class="th-interface-protocol-toggle" data-interface-toggle="'+protocol+'" aria-expanded="'+open+'" aria-controls="'+bodyId+'"><span class="th-interface-chevron" aria-hidden="true">›</span><span><strong>'+esc(label)+'</strong><small>'+esc(sub)+'</small></span><span class="th-interface-protocol-count" data-interface-protocol-count></span></button><div class="th-interface-protocol-actions">'+baseAction+'<button type="button" class="th-link-button" data-interface-selection="all" data-interface-scope="'+protocol+'">全选本协议</button></div></div><div class="th-interface-protocol-body" id="'+bodyId+'"'+(open?'':' hidden')+'>'+catBar+'<div class="th-grid">'+cases.map(caseCard).join('')+'</div></div></section>';
    }).join('');
    q('#interface-protocols').innerHTML=panels||'<p class="th-note">当前筛选条件下没有测试项。</p>';
    updateCaseCounts();
    q('#interface-filter-count').textContent='当前显示 '+visible.length+' / '+all.length+' 项。筛选只影响显示，不会取消已选项。';
  }
  function update(){
    syncTargets();if(!meta)return;
    const profile=activeProfile();
    q('#interface-profile').value=profile;
    setDropdown('interface-profile',profile);
    if(lastCatalog!==profile){
      lastCatalog=profile;const cases=selectedCatalog();ids=ids.filter(id=>cases.some(c=>c.id===id));
      expandedProtocols.clear();
      renderCases();
    }
    updateCaseCounts();
    q('#interface-basis').textContent=meta.profiles[profile]?.basis||'';
    const chosen=selectedCatalog().filter(c=>ids.includes(c.id));
    q('#th-selection-summary').textContent='已选择 '+chosen.length+' 个用例 · 两个平台';
    q('#th-selection-detail').textContent='两侧合计最多 '+requestCount(chosen)+' 次测试请求；连通性检查另发 '+(protocols().length*2)+' 次请求。';
    const body={mode:'consistency',model:q('#th-model').value.trim()||'preview',replay_id:replay(),...snapshot()};
    const key=JSON.stringify(body);if(previewKey===key)return;previewKey=key;clearTimeout(timer);const current=++generation;
    if(!ids.length){q('#interface-plan').textContent='请选择测试用例。';return;}
    if(!body.target_b.object_id||!body.target_b.model){q('#interface-plan').textContent='请选择平台 B 的测试对象并填写模型名称。';return;}
    q('#interface-plan').textContent='正在核对双平台请求计划…';
    timer=setTimeout(async()=>{try{const r=await api('/interface/plan','POST',body);if(current===generation)q('#interface-plan').textContent=r.cases.length+' 个用例，两侧合计最多 '+r.requests_max+' 次测试请求。本次直接并发请求 A、B。';}catch(e){if(current===generation)q('#interface-plan').textContent=e.message;}},250);
  }
  function restore(saved){
    if(!saved)return;
    q('#interface-profile').value=resolveProfile(saved.options?.profile);
    if(saved.options?.timeout!==undefined)q('#interface-timeout').value=saved.options.timeout;
    if(saved.options?.['provider-name']!==undefined)q('#th-provider-name').value=saved.options['provider-name'];
    if(saved.options?.channel!==undefined)q('#th-channel').value=saved.options.channel;
    targetId=saved.target_b?.object_id||'';q('#interface-model-b').value=saved.target_b?.model||'';q('#interface-provider-b').value=saved.target_b?.provider_name||'';q('#interface-channel-b').value=saved.target_b?.channel||'';
    ids=Array.isArray(saved.case_ids)?saved.case_ids.map(id=>id.includes('__')?id:(saved.protocol||legacyProtocol()||'openai')+'__'+id):[];
    lastCatalog='';previewKey='';update();
  }
  for(const panel of [q('#interface-panel'),q('#interface-target-b-card')]){
  panel.addEventListener('change',e=>{
    if(e.target.id==='interface-filter-protocol'){expandedProtocols.clear();renderCases();return;}
    if(e.target.dataset.interfaceCase){const id=e.target.dataset.interfaceCase;ids=e.target.checked?[...new Set([...ids,id])]:ids.filter(v=>v!==id);}
    if(e.target.id==='interface-target-b')targetId=e.target.value;
    changed();
  });
  panel.addEventListener('input',e=>{if(['interface-model-b','interface-provider-b','interface-channel-b','interface-timeout'].includes(e.target.id))changed();});
  }
  q('#interface-search').addEventListener('input',()=>{expandedProtocols.clear();renderCases();});
  q('#interface-panel').addEventListener('click',e=>{
    const toggle=e.target.closest('[data-interface-toggle]');
    if(toggle){
      const open=toggle.getAttribute('aria-expanded')!=='true';expandedProtocols.set(toggle.dataset.interfaceToggle,open);
      toggle.setAttribute('aria-expanded',String(open));q('#'+toggle.getAttribute('aria-controls')).hidden=!open;return;
    }
    if(e.target.closest('#interface-clear-all')){
      if(!ids.length)return;
      ids=[];
      for(const input of root.querySelectorAll('[data-interface-case]'))input.checked=false;
      updateCaseCounts();changed();return;
    }
    const catChip=e.target.closest('[data-interface-cat-toggle]');
    if(catChip){
      const cat=catChip.dataset.interfaceCatToggle,protocol=catChip.dataset.interfaceScope;
      const rows=visibleCases().filter(c=>c.protocol===protocol&&quickBucket(c)===cat).map(c=>c.id);
      if(!rows.length)return;
      const allSelected=rows.every(id=>ids.includes(id));
      ids=allSelected?ids.filter(id=>!rows.includes(id)):[...new Set([...ids,...rows])];
      const selected=new Set(ids);for(const input of root.querySelectorAll('[data-interface-case]'))input.checked=selected.has(input.dataset.interfaceCase);
      updateCaseCounts();changed();return;
    }
    const button=e.target.closest('[data-interface-selection]');if(!button)return;
    const mode=button.dataset.interfaceSelection,protocol=button.dataset.interfaceScope;
    const rows=visibleCases().filter(c=>c.protocol===protocol&&(mode==='all'||c.group===mode)).map(c=>c.id);
    if(!rows.length)return;
    const allSelected=rows.every(id=>ids.includes(id));
    withButton(button,allSelected?'正在取消…':'正在选中…',async()=>{
      ids=allSelected?ids.filter(id=>!rows.includes(id)):[...new Set([...ids,...rows])];
      const selected=new Set(ids);for(const input of root.querySelectorAll('[data-interface-case]'))input.checked=selected.has(input.dataset.interfaceCase);
      updateCaseCounts();changed();
    }).catch(showError);
  });
  q('#interface-check').addEventListener('click',()=>withButton(q('#interface-check'),'正在检查…',async()=>{const r=await api('/interface/readiness');q('#interface-ready').textContent=(r.ready?'已就绪':'未就绪')+' · Python '+r.python+' · httpx '+r.httpx+'（要求 '+r.expected_httpx+'） · '+r.message;}).catch(showError));
  window.addEventListener('message',e=>{
    const frame=q('#interface-report-frame');
    if(!frame||e.source!==frame.contentWindow)return;
    if(e.data?.type==='tvv-report-height'&&Number.isFinite(e.data.height))frame.style.height=Math.max(600,Math.min(40000,e.data.height))+'px';
    if(e.data?.type==='tvv-report-download'){const a=document.createElement('a');a.href=frame.getAttribute('src')+'?download=1';a.download='';document.body.appendChild(a);a.click();a.remove();}
  });
  function results(task){
    const url='/api/tasks/'+encodeURIComponent(task.id)+'/interface-report';
    if(['queued','running'].includes(task.status)){
      const done=task.interface_results?.cases?.length||0;
      return '<p class="th-note">接口一致性测试正在执行中（已采集 '+done+' 项），完成后自动展示完整报告'+(task.interface_results?'；也可 <a href="'+url+'" target="_blank" rel="noopener">在新窗口查看当前进度报告</a>':'')+'。</p>';
    }
    if(!task.interface_results)return '<p class="th-note">正在采集测试证据，任务结束后在这里显示报告。</p>';
    return '<p class="th-note" style="display:flex;align-items:center;gap:14px;flex-wrap:wrap"><a href="'+url+'" target="_blank" rel="noopener">在新窗口查看完整报告</a><a href="'+url+'?download=1" download>导出 HTML</a></p><iframe id="interface-report-frame" data-task-id="'+esc(task.id)+'" title="接口一致性报告" src="'+url+'" style="width:100%;height:1000px;border:0;border-radius:12px;background:#f6f8fb"></iframe>';
  }
  return {
    async load(saved){meta=await api('/interface/catalog');q('#interface-timeout').value=meta.defaults.timeout;q('#interface-profile').value=defaultProfile();if(saved?.timeout_default===undefined&&String(saved?.options?.timeout)==='60')saved={...saved,options:{...saved.options,timeout:String(meta.defaults.timeout)}};renderDropdown('interface-profile',Object.entries(meta.profiles).map(([value,p])=>({value,label:p.name})),activeProfile());restore(saved);update();},
    update,protocols,targetB,results,snapshot(){return {...snapshot(),timeout_default:meta?.defaults.timeout};},body(){return snapshot();},replay(task){restore(task.spec);},history(){}
  };
};
