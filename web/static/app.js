
(()=>{
  const root=document.getElementById('tvv-concept');
  const q=s=>root.querySelector(s),qa=s=>[...root.querySelectorAll(s)];
  // Metadata transcribed from SUPPORTED_DATASETS in run_eval.py at 6e7a150.
  const datasets=[
    {id:'aime25',name:'AIME25',repeats:16,batch:30},
    {id:'aime26',name:'AIME2026（已废弃）',repeats:16,batch:30},
    {id:'arxivmath',name:'ArXiv-Math',repeats:1,batch:15},
    {id:'gpqa_diamond',name:'GPQA-Diamond',repeats:3,batch:25},
    {id:'hle',name:'HLE',repeats:1,batch:60,judge:true},
    {id:'tau2_bench',name:'tau2-bench',repeats:5,batch:30},
    {id:'mmlu_pro',name:'MMLU-Pro',repeats:1,batch:40},
    {id:'simple_qa',name:'SimpleQA',repeats:1,batch:35,judge:true},
    {id:'longbench_v2',name:'LongBench V2',repeats:1,batch:10},
    {id:'live_code_bench',name:'LiveCodeBench',repeats:1,batch:15,docker:true},
    {id:'swe_bench_verified_mini_agentic',name:'SWE-Bench Verified Mini Agentic',repeats:1,batch:10,docker:true,swebench:true,enclave:true},
    {id:'swe_bench_pro',name:'SWE-Bench Pro',repeats:1,batch:1,sandbox:true,enclave:true},
    {id:'msr_vtt',name:'MSR-VTT',repeats:1,batch:5,multimodal:'video'},
    {id:'mvbench',name:'MVBench',repeats:1,batch:5,multimodal:'video'},
    {id:'tvbench',name:'TVBench',repeats:1,batch:5,multimodal:'video',min_evalscope:'1.9.1'},
    {id:'math_vision',name:'MathVision',repeats:1,batch:10,multimodal:'image'},
    {id:'hallusion_bench',name:'HallusionBench',repeats:1,batch:10,multimodal:'image'},
    {id:'videomme_v2',name:'Video-MME-v2',repeats:1,batch:5,multimodal:'video'}
  ];
  const excluded=['aime25','aime26','swe_bench_pro'];
  const buckets=['1k','9k','16k','32k','64k','128k','200k','512k','1m'];
  const fields=['th-judge-model','th-judge-url','th-sandbox','th-model','th-standard-model','th-protocol','th-provider-name','th-channel','th-perf-command','th-bucket','th-number','th-parallel','th-buckets','th-ladder','th-cooldown','th-success','th-warmup','th-warmup-max-tokens','th-tokenizer','th-limit','th-repeats','th-batch','th-timeout',...buckets.map(b=>'th-n-'+b)];
  let evalscopePolicy='1.9.0';
  const state={version:7,stage:1,mode:'consistency',historyTab:'consistency',datasets:[],all:false,fields:{},connections:[],connectionsLoaded:false,connectionId:'',taskId:'',replay:null,taskTab:'results'};
  let editingId='',returnToTest=false;
  const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const logPctRe=/^(?:\s*\[stderr\]\s*)?(?:[^\n|]{1,120}?:\s*(\d{1,3})%\|[^|\n]*\|.+|\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s*-\s*evalscope\s*-\s*INFO:\s*[A-Za-z_][A-Za-z0-9_]*\[[^\]\n]+\]\s+(\d{1,3})%\|\s*.*\[Elapsed:.*|(?:Downloading LFS objects|Filtering content|Uploading LFS objects|Updating files|Resolving deltas|Receiving objects|Checking out files|Compressing objects|Counting objects|Writing objects|Downloading|Fetching):\s*(\d{1,3})%\s*\([^)\n]+\).*)$/;
  const logIterRe=/^(?:\s*\[stderr\]\s*)?[^\n|]{1,120}?:\s*\d+(?:\.\d+)?[kMGT]?(?:it|B|iB|req|obj|sample|file)s?\s*\[[^\]\n]*(?:s\/it|it\/s|\?it\/s|benchmark\/s|s\/benchmark|B\/s|iB\/s|req\/s|s\/req|sample\/s|s\/sample)[^\]\n]*\]$/;
  const logPipRe=/^\s*[━╺╸─\s]{8,}\s+(\d+(?:\.\d+)?)\/(\d+(?:\.\d+)?)\s*[kMG]?B\b/;
  const logWaitRe=/^\s*⏳\s*\[[^\]\n]+\]\s*(?:仍在运行|已运行|已结束)(?:\s|$|[，。,.（(])/;
  const logQuickRe=/(\d{1,3}%(?:\||\s*\())|(\d+(?:\.\d+)?[kMGT]?(?:it|B|iB|req|obj|sample|file)s?\s*\[)|[━╺╸─]{4}|⏳/;
  function renderLogView(el,text,autoScroll){
    if(!el)return;
    const content=text||'';
    if(el.dataset.lastLog===content)return;
    const wasEmpty=!el.dataset.lastLog;
    const nearBottom=wasEmpty||(el.scrollHeight-el.scrollTop-el.clientHeight<64);
    if(!logQuickRe.test(content)){
      el.textContent=content;
    }else{
      const lines=content.split('\n');
      el.innerHTML=lines.map(line=>{
        if(!line||!logQuickRe.test(line))return esc(line);
        const pm=logPctRe.exec(line);
        if(pm){
          const pct=Math.max(0,Math.min(100,parseInt(pm[1]||pm[2]||pm[3]||'0',10)));
          return '<span class="th-log-prog" data-done="'+(pct>=100?'true':'false')+'" style="--pct:'+pct+'%">'+esc(line)+'</span>';
        }
        const pip=logPipRe.exec(line);
        if(pip){
          const cur=parseFloat(pip[1]),tot=parseFloat(pip[2]);
          const pct=tot>0?Math.max(0,Math.min(100,Math.round(cur/tot*100))):0;
          return '<span class="th-log-prog" data-done="'+(pct>=100?'true':'false')+'" style="--pct:'+pct+'%">'+esc(line)+'</span>';
        }
        if(logIterRe.test(line))return '<span class="th-log-prog is-indet">'+esc(line)+'</span>';
        if(logWaitRe.test(line))return '<span class="th-log-wait" data-done="'+(line.includes('已结束')?'true':'false')+'">'+esc(line)+'</span>';
        return esc(line);
      }).join('\n');
    }
    el.dataset.lastLog=content;
    if(autoScroll&&nearBottom)el.scrollTop=el.scrollHeight;
  }
  const references=window.TVVBaselines({
    q,api,esc,state,tasks:()=>tasks,showError,feedback:(m)=>feedback(m),
    datasets, withButton, confirmDelete, onBaselineNavigate
  });
  const interfaceUI=window.TVVInterface({
    root,api,esc,
    isActive:()=>state.mode==='consistency',isConfigVisible:()=>state.stage===2,onBaselineNavigate,
    legacyProtocol:()=>q('#th-protocol').value||'openai',
    objects:()=>state.connections,
    objectsReady:()=>state.connectionsLoaded,
    replayTargetB:()=>state.replay?.target_b,
    onTargetBChanged:()=>targetUI.b.restore({reset:true}),
    replay:()=>state.replay?.id||null,
    changed:()=>{
      update();save();invalidateChecks();environmentButtons();
      if(state.stage===2&&state.mode==='consistency')navigation.record();
    },
    showError,withButton,confirmDelete,renderDropdown,setDropdown,
    feedback:(m,k)=>feedback(m,k),
    displayDate:v=>displayDate(v),
    tasks:()=>tasks,
    currentTask:displayedTask,
    exportTask:(id,format)=>assessment.exportTask(id,format),
    getRetest:()=>retest,
    navigateToStage:(stageNum,modeOverride,blTab)=>{
      state.stage=stageNum;
      if(modeOverride)state.mode=modeOverride;
      if(stageNum===6&&blTab){
        currentBlTab=blTab;
        switchBaselineTab(blTab);
      }
      render();
      if(stageNum===3)loadTasks().catch(showError);
      if(stageNum===6&&!blTab)switchBaselineTab(currentBlTab);
    },
    onTaskCreated:async task=>{state.taskTab='results';await viewTask(task.id);await loadTasks();},
    selectLiveTarget:({object_id,model,standard_model,provider_name,channel})=>{
      state.replay=null;
      if(object_id!==undefined)state.connectionId=state.connections.some(c=>c.id===object_id)?object_id:'';
      if(model!==undefined)q('#th-model').value=model||'';
      if(provider_name!==undefined)q('#th-provider-name').value=provider_name==='unknown'?'':(provider_name||'');
      if(channel!==undefined)q('#th-channel').value=channel||'';
      if(model!==undefined)q('#th-standard-model').value=standard_model||'';
      targetUI.a.restore();
      renderConnections();
    },
  });
  q('#th-bucket-numbers').innerHTML=buckets.map(b=>'<label class="th-field">'+b+' 档请求数<input type="number" step="1" id="th-n-'+b+'" data-native="N_'+b+'" placeholder="留空沿用框架规则"></label>').join('');
  const targetUI=window.TVVTargets({q,state,api,targetB:interfaceUI.targetB});
  const tokenizerRules=[
    [/glm|chatglm/,'glm / chatglm','zai-org/GLM-4.6'],
    [/deepseek|deep-seek/,'deepseek / deep-seek','deepseek-ai/DeepSeek-V3'],
    [/minimax|mini-max/,'minimax / mini-max','MiniMaxAI/MiniMax-M2'],
    [/kimi|moonshot/,'kimi / moonshot','moonshotai/Kimi-K2-Thinking'],
    [/qwen|tongyi/,'qwen / tongyi','Qwen/Qwen3-235B-A22B'],
    [/llama/,'llama','meta-llama/Llama-3.1-8B-Instruct'],
    [/mistral/,'mistral','mistralai/Mistral-7B-Instruct-v0.3'],
    [/baichuan/,'baichuan','baichuan-inc/Baichuan2-13B-Chat'],
    [/yi-|yi_|yi-l/,'yi- / yi_ / yi-l','01-ai/Yi-1.5-34B-Chat'],
    [/gemma|gemini/,'gemma / gemini','google/gemma-2-2b'],
    [/claude|anthropic/,'claude / anthropic','Xenova/gpt-4o'],
    [/gpt|openai/,'gpt / openai','Xenova/gpt-4o'],
    [/phi-|phi_|phi3/,'phi- / phi_ / phi3','microsoft/Phi-3-mini-4k-instruct']
  ];
  q('#th-tokenizer-rules').innerHTML=tokenizerRules.map(([,name,value])=>'<p>'+esc(name)+' → '+esc(value)+'</p>').join('')+'<p>按模型名包含的关键词顺序匹配，不区分大小写；未匹配时请手动指定。Claude 使用近似 Tokenizer。</p>';
  const defaultRules={
    'th-api-url':'无默认地址，请按服务商提供的基础地址填写。',
    'th-protocol':'当前 EvalScope 1.9.0 的性能压测与效果评测均使用 OpenAI 兼容接口（Anthropic 原生协议仅用于接口一致性）。',
    'th-judge-model':'未配置时默认：deepseek-v4-pro。',
    'th-judge-url':'未配置时默认：https://api.deepseek.com/v1。',
    'th-timeout':'默认不传 timeout，由框架及所用 SDK 决定；填写正整数秒数可覆盖单次请求超时。',
    'th-limit':'默认不指定 limit，不额外限制题数；数据集子集规则仍生效。',
    'th-repeats':'默认按所选数据集预设，具体轮次见各数据集卡片。',
    'th-batch':'默认按所选数据集预设，具体并发见各数据集卡片。',
    'th-bucket':'无默认档位，单档压测必须选择。',
    'th-number':'单档压测内置默认：500 次请求。',
    'th-parallel':'单档压测内置默认：10 并发。',
    'th-buckets':'多档内置默认：1k、9k、16k、32k、64k、128k、200k、512k。',
    'th-ladder':'多档内置默认：1、8、32、64、128，再应用各档上限与补充规则。',
    'th-cooldown':'内置默认：120 秒。',
    'th-success':'内置默认：0，关闭成功率早停。',
    'th-warmup':'内置默认：8 次（4 组前缀 × 2 轮，受 200 万 token 预算裁剪），不计入测量；填 0 关闭预热。',
    'th-warmup-max-tokens':'内置默认：1（预热阶段只 prefill 建缓存不 decode 长输出）；填 0 关闭。',
    'th-tokenizer':'按标准模型匹配。手动指定后为该模型记住此设置。'
  };
  for(const [id,rule] of Object.entries(defaultRules)){const small=document.createElement('small');small.className='th-default';small.textContent=rule;q('#'+id).parentElement.appendChild(small);}
  function selected(){return datasets.filter(d=>state.all?!excluded.includes(d.id):state.datasets.includes(d.id));}
  const evalAdvanced=window.TVVEvalOptions({q,selected});
  function baseAddress(value){
    const url=new URL(value);
    url.pathname=url.pathname.replace(/\/+$/,'').replace(/\/(chat\/completions|messages|responses)$/i,'')||'/';
    return url.toString();
  }
  function requestAddress(value,protocol){
    const raw=typeof value==='object'&&value!==null?(protocol==='anthropic'&&value.anthropic_url?value.anthropic_url:value.url):value;
    const url=new URL(baseAddress(raw));
    const clean=url.pathname.replace(/\/+$/,'');
    if(protocol==='anthropic'){
      url.pathname=/\/anthropic$/i.test(clean)?clean+'/v1/messages':clean+'/messages';
    }else{
      url.pathname=clean+({responses:'/responses',openai:'/chat/completions'}[protocol]);
    }
    return url.toString();
  }
  function renderDatasets(){
    q('#th-all-datasets').checked=state.all;
    q('#th-all-note').hidden=!state.all;
    const chosen=new Set(selected().map(d=>d.id));
    q('#th-datasets').innerHTML=datasets.map(d=>'<label class="th-dataset"><input type="checkbox" data-dataset="'+d.id+'" data-native="--datasets '+d.id+'"'+(chosen.has(d.id)?' checked':'')+(state.all?' disabled':'')+'><span>'+d.name+(d.multimodal==='video'?' 🎬':d.multimodal==='image'?' 🖼️':'')+'<small>默认 '+d.repeats+' 轮 · 并发 '+d.batch+(d.judge?' · Judge':'')+(d.multimodal?' · '+({video:'视频多模态',image:'图像多模态'}[d.multimodal]):'')+'</small></span></label>').join('');
    updateDatasetSelection();
  }
  function updateDatasetSelection(){buttonText(q('#web-toggle-datasets'),selected().length===datasets.length?'取消全选':'全选');}
  function renderEnginePolicy(){
    const tvbench=state.mode==='eval'&&selected().some(d=>d.id==='tvbench');
    const overridden=evalscopePolicy!=='1.9.0';
    q('#web-evalscope-notice').hidden=!tvbench&&!overridden;
    q('#web-evalscope-message').textContent=overridden
      ?'当前显式选择 EvalScope '+evalscopePolicy+'，框架默认锁定 1.9.0。此选择用于整个评测环境；切换数据集不会自动回退。'
      :'框架默认锁定 EvalScope 1.9.0；TVBench 的原生支持需要 1.9.1。可取消选择 TVBench，或单独确认升级。普通“准备缺失项”不会自动升级。';
    q('#web-evalscope-upgrade').hidden=!tvbench||overridden;
    q('#web-evalscope-restore').hidden=!overridden;
  }
  const tokenizerKey=()=> (q('#th-standard-model').value.trim()||q('#th-model').value.trim()).toLowerCase();
  const parseBuckets=value=>value.trim().toLowerCase().split(/[\s,，、;/|]+/).filter(Boolean).map(b=>b.replace(/档$/,''));
  // Match measurements.freeze() and run.sh's per-bucket token budget.
  function warmupPreview(bucket){
    const requested=Number(q('#th-warmup').value||8);
    const tokens=parseInt(bucket,10)*(bucket.endsWith('m')?1024*1024:1024);
    const effective=Math.min(requested,Math.max(4,Math.floor(2000000/tokens)));
    return String(effective)+(effective<requested?'（按输入长度调整）':q('#th-warmup').value?'':'（代码默认）');
  }
  let lastModel=null;
  function syncTokenizer(){
    const key=tokenizerKey(),field=q('#th-tokenizer');
    if(lastModel!==key){
      try {field.value=key?localStorage.getItem('tvv-tokenizer:'+key)||'':'';} catch {field.value='';}
      lastModel=key;
    }
    const detected=tokenizerRules.find(([pattern])=>pattern.test(key));
    const inputs=parseBuckets(q('#th-perf-command').value==='bench-all'?q('#th-buckets').value:q('#th-bucket').value);
    const longOnly=inputs.length>0&&inputs.every(b=>['512k','1m'].includes(b));
    const name=longOnly?'zai-org/GLM-4.6':detected?.[2];
    field.required=Boolean(key&&!name);
    if(field.required&&!field.value.trim())field.closest('details').open=true;
    q('#th-tokenizer-rule').textContent=field.value.trim()?'使用手动指定的分词器。':name?
      '默认分词器为 '+name+'。':key?'未识别该模型的分词器，请手动指定。':'填写标准模型后自动识别分词器。';
  }
  function update(){
    if(state.mode==='consistency'){
      interfaceUI.update();
      const op=interfaceUI.operation();
      const protocols=interfaceUI.protocols();
      const protocolNames={openai:'Chat Completions',anthropic:'Messages',responses:'Responses'};
      q('#th-protocol-note').textContent=op==='offline_compare'?'离线对比直接读取两侧已存档证据，不发起任何网络请求。':'协议由勾选的用例决定，无需额外选择；可在同一任务中测试不同协议。';
      const current=state.replay?.object||state.connections.find(c=>c.id===state.connectionId);
      const second=state.replay?.target_b||state.connections.find(c=>c.id===interfaceUI.targetB().object_id);
      let address='';
      try{
        if(op==='direct')address=[['平台 A',current],['平台 B',second]].filter(([,o])=>o).map(([side,o])=>side+' · '+protocols.map(p=>protocolNames[p]+'：'+requestAddress(o,p)).join('；')).join(' ｜ ');
        else if(op==='compare'&&current&&protocols.length)address='待测平台 B · '+protocols.map(p=>protocolNames[p]+'：'+requestAddress(current,p)).join('；');
        else if(op==='record'&&current&&protocols.length)address='采集平台 · '+protocols.map(p=>protocolNames[p]+'：'+requestAddress(current,p)).join('；');
      }catch{}
      q('#th-resolved-url').hidden=!address;q('#th-resolved-url').textContent=address?'用例请求地址：'+address:'';
      q('#web-start-note').textContent=interfaceUI.startNoteText();
      environmentButtons();
      return;
    }
    renderEnginePolicy();
    const perf=state.mode==='perf',all=q('#th-perf-command').value==='bench-all';
    const protocol=q('#th-protocol').value||'openai';
    const current=state.replay?.object||state.connections.find(c=>c.id===state.connectionId);
    const supported=protocol==='openai';
    q('#th-protocol-note').textContent=!supported?'当前 EvalScope 1.9.0 的'+(perf?'性能压测':'效果评测')+'仅支持 OpenAI 兼容接口，请选择 OpenAI 兼容协议（Anthropic 协议请在「接口一致性」模块测试）。':'网页按 OpenAI 兼容协议追加 /chat/completions。';
    let resolved='';try{if(current&&supported)resolved=requestAddress(current,protocol);}catch{}
    q('#th-resolved-url').hidden=!resolved;q('#th-resolved-url').textContent=resolved?'最终请求地址：'+resolved:'';
    if(perf)syncTokenizer();
    q('#th-single-fields').hidden=all;q('#th-matrix-fields').hidden=!all;
    const chosen=selected();
    if(!perf)evalAdvanced.update();
    q('#th-judge-fields').hidden=!chosen.some(d=>d.judge);
    q('#th-sandbox-field').hidden=!chosen.some(d=>d.sandbox);
    const deps=[];
    if(chosen.some(d=>d.docker||d.sandbox))deps.push('Docker');
    if(chosen.some(d=>d.swebench))deps.push('swebench');
    if(chosen.some(d=>d.enclave))deps.push('ms_enclave');
    if(chosen.some(d=>d.id==='tau2_bench'))deps.push('tau2');
    const notes=[];if(deps.length)notes.push('所选数据集依赖：'+deps.join('、')+'。');
    const mmVideo=chosen.filter(d=>d.multimodal==='video');
    const mmImage=chosen.filter(d=>d.multimodal==='image');
    if(mmVideo.length)notes.push('⚠️ '+mmVideo.map(d=>d.name).join('、')+' 为视频多模态数据集，需要模型支持视频输入，纯文本模型不适用。');
    if(mmImage.length)notes.push('⚠️ '+mmImage.map(d=>d.name).join('、')+' 为图像多模态数据集，需要模型支持图像输入，纯文本模型不适用。');
    if(chosen.some(d=>d.id==='aime26'))notes.push('AIME2026 在框架中标记为已废弃，数学类改用 ArXiv-Math。');
    const limits=evalAdvanced.read();
    if(limits['include-multi-modal']==='true')notes.push('HLE 已包含图文题，需要模型支持图像输入。');
    if(chosen.some(d=>d.id==='mvbench')&&!limits['mvbench-subset'])notes.push('MVBench 默认仅测 action_antonym（1/20），可在高级配置更改。');
    if(chosen.some(d=>d.id==='tvbench')&&!limits['tvbench-subset'])notes.push('TVBench 默认仅测 action_count（1/10），可在高级配置更改。');
    q('#th-dependencies').hidden=!notes.length;q('#th-dependencies').textContent=notes.join(' ');
    if(perf){
      const bucket=q('#th-bucket').value;
      const rawTokens=parseBuckets(q('#th-buckets').value);
      const effectiveList=rawTokens.length?[...new Set(rawTokens)]:['1k','9k','16k','32k','64k','128k','200k','512k'];
      const invalidTokens=rawTokens.filter(t=>!buckets.includes(t));
      const normBuckets=effectiveList.join(' ');
      const activeSet=new Set(effectiveList);
      qa('[data-bucket-preset]').forEach(btn=>{
        const match=!invalidTokens.length&&btn.dataset.bucketPreset===normBuckets;
        btn.dataset.state=match?'all':'none';
        btn.setAttribute('aria-pressed',String(match));
      });
      qa('[data-bucket-toggle]').forEach(btn=>{
        const on=activeSet.has(btn.dataset.bucketToggle);
        btn.dataset.state=on?'all':'none';
        btn.setAttribute('aria-pressed',String(on));
      });
      const defaultCap={'1k':128,'9k':128,'16k':128,'32k':128,'64k':64,'128k':32,'200k':16,'512k':8,'1m':8};
      const rawLadder=q('#th-ladder').value.trim();
      const customLadder=rawLadder?rawLadder.split(/[\s,，、;/|]+/).filter(Boolean).map(Number).filter(n=>Number.isInteger(n)&&n>=1):[];
      const planParts=effectiveList.filter(b=>buckets.includes(b)).map(b=>{
        let ps=customLadder.length?[...new Set(customLadder)]:[1,8,32,64,128,...(b==='200k'?[16]:[])].filter(p=>p<=(defaultCap[b]||128));
        ps.sort((a,c)=>a-c);
        return {b,ps};
      });
      const totalStages=planParts.reduce((s,x)=>s+x.ps.length,0);
      const planPreview=planParts.map(x=>x.b+'('+x.ps.join('/')+')').join(' · ');
      q('#th-selection-summary').textContent=all?(invalidTokens.length?'⚠️ 输入长度列表含无效档位：'+invalidTokens.join('、'):'执行框架多档压测 · '+effectiveList.length+' 档 · 共 '+totalStages+' 个阶段'):bucket?'单档压测：'+bucket:'请选择压测输入长度';
      q('#th-selection-detail').textContent=all?(invalidTokens.length?'当前仅支持：'+buckets.join(' ')+'（注意是 9k 而非 8k）。':'预计阶段：'+planPreview):'请求数 '+(q('#th-number').value||'500（代码默认）')+' · 并发 '+(q('#th-parallel').value||'10（代码默认）')+' · 预热 '+(bucket?warmupPreview(bucket):'待选择档位');
    }else{
      q('#th-selection-summary').textContent=chosen.length?'已选择 '+chosen.length+' 个数据集':'请选择评测数据集';
      const r=q('#th-repeats').value,b=q('#th-batch').value,l=q('#th-limit').value;
      const base=l?'每集最多 '+l+' 题':'不设置题数上限';
      q('#th-selection-detail').textContent=chosen.length===1?base+' · '+(r||chosen[0].repeats)+' 轮 · 并发 '+(b||chosen[0].batch):base+' · '+(r?r+' 轮':'轮次按各数据集默认')+' · '+(b?'并发 '+b:'并发按各数据集默认');
    }
  }
  const statusNames={queued:'排队中',running:'运行中',paused:'已暂停',succeeded:'执行完成',partial:'部分完成',early_stopped:'达到阈值早停',failed:'执行失败',interrupted:'已中断'};
  let tasks=[],currentTask=null,taskView=null,tasksRequest=null,tasksKnown=false;
  let environmentJob=null,environmentBusy=false,starting=false,environmentSelection={},connectionSelection='',judgeSelection='';
  let environmentFlowScopes=new Set();
  let environmentRowsSignature={};
  let environmentAction='',environmentScope='environment',cleanupPlan=null,feedbackTimer;
  const pendingButtons=new Set();
  const displayDate=value=>value?new Date(value).toLocaleString('zh-CN',{hour12:false}):'—';
  const comparison=window.TVVComparisons({q,api,state,displayDate,renderStages,viewTask,renderHistory,showError,
    current:displayedTask,tasks:()=>tasks});
  const taskQueue=window.TVVTaskQueue({q,esc,tasks:()=>tasks,statusNames,taskModelLabel,taskTargetSummary,providerExtra,duration,formatBytes});
  const retest=window.TVVRetest({root,q,api,esc,displayDate,tasks:()=>tasks,current:displayedTask,taskQueue,ensureReady,renderHistory,showError,
    onCreated:async(task,trigger)=>{
      state.taskTab='results';
      assessment.trackRetest(task.id,trigger);
      await viewTask(task.id);
      await loadTasks();
    }});
  const assessment=window.TVVAssessment({q,api,state,displayDate,esc,viewTask,showError,retest,comparison,tasks:()=>tasks,
    onHistoryNavigate:options=>{if(state.stage===3)navigation.record(options);}
  });
  const navigation=window.TVVNavigation({snapshot:pageSnapshot,restore:restorePage,showError});
  const hasActiveTasks=()=>tasks.some(taskQueue.active);
  const performanceRunning=()=>tasks.some(t=>t.status==='running'&&t.spec.mode==='perf');
  function duration(seconds){const n=Math.max(0,Math.floor(seconds||0));return (n>=3600?Math.floor(n/3600)+' 小时 ':'')+(n>=60?Math.floor(n%3600/60)+' 分 ':'')+(n%60)+' 秒';}
  function taskProgressMarkup(task,compact=false){
    if(task.status==='queued')return taskQueue.waiting(task,compact);
    if(task.starting)return '<div class="th-small">'+esc(task.startup_wait||'正在执行启动前检查…')+'</div>';
    if(task.startup_failed)return compact?'':'<div class="th-small">启动前检查未通过，请查看上方原因。</div>';
    const p=task.progress||{stage:statusNames[task.status],percent:task.status==='succeeded'?100:null,active:['queued','running'].includes(task.status)};
    const count=p.total?`${p.completed} / ${p.total} ${p.unit}`:'';
    const percent=p.percent===null||p.percent===undefined?null:p.percent;
    const label=[p.context,p.stage].filter(Boolean).join(' · ');
    const detail=percent===null?(p.active?'等待框架更新进度':'未取得完成数量'):percent+'%';
    return '<div class="th-task-progress'+(compact?' th-progress-compact':'')+'" data-active="'+!!p.active+'"><div class="th-progress-heading"><strong>'+esc(label)+'</strong><span>'+esc(count?count+' · '+detail:detail)+'</span></div><progress max="100"'+(percent!==null?' value="'+percent+'"':!p.active?' value="0"':'')+' aria-label="'+esc(label)+'" aria-valuetext="'+esc(count||detail)+'"></progress>'+(compact?'':'<p class="th-note">已用 '+esc(duration(p.elapsed_seconds))+(p.active?' · 显示当前阶段进度，阶段切换时重新计数；没有完成数量时仅显示进行中。':'')+'</p>')+'</div>';
  }
  function providerExtra(provider,objName,model){
    const p=(provider||'').trim();
    if(!p||p.toLowerCase()==='unknown')return '';
    const hay=((objName||'')+' '+(model||'')).toLowerCase();
    const norm=s=>s.toLowerCase().replace(/[\s_\-./:：（）()]+/g,'');
    if(norm(hay).includes(norm(p)))return '';
    const tokens=p.toLowerCase().split(/[\s_\-./:：（）()]+/).filter(Boolean);
    if(tokens.length&&tokens.every(tok=>hay.includes(tok)))return '';
    return p;
  }
  function taskModelLabel(t){
    const mA=(t.spec?.model||'').trim(),mB=(t.spec?.target_b?.model||'').trim();
    return t.target_b&&mB&&mB!==mA?mA+' ↔ '+mB:mA||'未命名模型';
  }
  function taskTargetSummary(t){
    if(t.target_b)return t.object.name+' ↔ '+t.target_b.name;
    if(t.reference_identity)return (t.reference_identity.archive_name||t.reference_identity.provider_name||'存档 A')+' ↔ '+t.object.name;
    return t.object.name;
  }
  function renderTaskAvailability(){
    taskQueue.render();
    q('#web-queue-note').textContent=performanceRunning()
      ?'性能压测独占运行，已暂停手动检查。可以继续提交，新任务将按顺序等待。'
      :'可以继续提交，任务按顺序启动，性能压测独占运行。全部任务结束后可以准备或清理环境。';
    environmentButtons();
  }
  function feedback(message,kind='success'){
    const box=q('#web-feedback');clearTimeout(feedbackTimer);box.dataset.kind=kind;box.textContent=message;box.hidden=false;
    feedbackTimer=setTimeout(()=>{box.hidden=true;},kind==='error'?6500:4500);
  }
  function buttonText(button,text){if(button.getAttribute('aria-busy')==='true')button.dataset.idleText=text;else button.textContent=text;}
  function buttonBusy(button,busy,label){
    const wasBusy=button.getAttribute('aria-busy')==='true';
    if(busy){if(!wasBusy)button.dataset.idleText=button.textContent;button.setAttribute('aria-busy','true');button.textContent=label;}
    else if(wasBusy){button.textContent=button.dataset.idleText;delete button.dataset.idleText;button.removeAttribute('aria-busy');}
  }
  async function withButton(button,label,action){
    const key=button.id||JSON.stringify(button.dataset);
    if(pendingButtons.has(key))return;
    pendingButtons.add(key);buttonBusy(button,true,label);button.disabled=true;
    try{return await action();}finally{pendingButtons.delete(key);buttonBusy(button,false);button.disabled=false;}
  }
  const deleteDialog=q('#th-delete-dialog');
  const cancelDelete=q('#th-delete-cancel'), submitDelete=q('#th-delete-submit');
  cancelDelete.onclick=()=>deleteDialog.close('cancel');
  deleteDialog.oncancel=event=>{if(submitDelete.disabled)event.preventDefault();};
  deleteDialog.onclick=event=>{
    if(event.target!==deleteDialog||submitDelete.disabled)return;
    const box=deleteDialog.getBoundingClientRect();
    if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom){
      deleteDialog.close('cancel');
    }
  };
  // Bind the request to the displayed snapshot. Refresh lists only after a
  // successful mutation, so a refresh failure cannot offer a second delete.
  async function confirmDelete({title,name,detail,warning,action='删除',remove}){
    if(deleteDialog.open||submitDelete.onclick)return false;
    q('#th-delete-title').textContent=title;
    q('#th-delete-name').textContent=name;
    q('#th-delete-detail').textContent=detail;
    q('#th-delete-warning').textContent=warning;
    const error=q('#th-delete-error');
    error.hidden=true;
    submitDelete.textContent='确认'+action;
    deleteDialog.returnValue='cancel';
    deleteDialog.showModal();
    deleteDialog.scrollTop=0;
    return new Promise(resolve=>{
      deleteDialog.addEventListener('close',()=>{
        submitDelete.onclick=null;
        resolve(deleteDialog.returnValue==='deleted');
      },{once:true});
      submitDelete.onclick=async()=>{
        if(!deleteDialog.open||submitDelete.disabled)return;
        error.hidden=true;
        cancelDelete.disabled=true;
        try{
          await withButton(submitDelete,action+'中…',remove);
          deleteDialog.close('deleted');
        }catch(err){
          error.textContent=err.message||String(err);
          error.hidden=false;
        }finally{
          cancelDelete.disabled=false;
          if(deleteDialog.open)cancelDelete.focus();
        }
      };
    });
  }
  let leavingSession=false;
  function leaveSession(resume=false){leavingSession=true;root.hidden=true;window.location.replace('/login'+(resume?location.hash:''));}
  function showError(error){if(leavingSession)return;const message=String(error?.message||error);q('#web-error').textContent=message;q('#web-error').hidden=false;feedback(message,'error');}
  async function api(path,method='GET',body){
    if(leavingSession)throw new Error('请重新登录');
    const response=await fetch('/api'+path,{method,headers:{'Content-Type':'application/json','X-TVV-Request':'1'},body:body===undefined?undefined:JSON.stringify(body)});
    if(response.status===401){leaveSession(true);throw new Error('请重新登录');}
    const text=await response.text();
    let data={};
    try{data=text?JSON.parse(text):{};}catch{if(!response.ok)throw new Error('服务响应异常（HTTP '+response.status+'）');throw new Error('服务返回了非 JSON 响应');}
    if(!response.ok)throw Object.assign(new Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail||('HTTP '+response.status))),{status:response.status});
    return data;
  }
  function save(tabOnly=false){
    for(const id of fields)state.fields[id]=q('#'+id).value;
    const draft={mode:state.mode,datasets:state.datasets,all:state.all,fields:state.fields,connectionId:state.connectionId,interface:interfaceUI.snapshot(),evalAdvanced:evalAdvanced.read({draft:true})};
    try{
      // Replays belong to this tab. Only persist the source ID, never its snapshot or keys.
      if(state.replay){
        sessionStorage.setItem('tvv-replay-form',JSON.stringify({...draft,replayId:state.replay.id}));
      }else{
        sessionStorage.removeItem('tvv-replay-form');
        sessionStorage.setItem('tvv-tab-form',JSON.stringify(draft));
        if(!tabOnly)localStorage.setItem('tvv-test-form',JSON.stringify(draft));
      }
    }catch{}
  }
  function renderConnections(){
    let items=state.connections.map(c=>({value:c.id,label:c.name+(c.is_official?' · 模型原厂':''),sub:c.url+(c.has_api_key?' · 已保存密钥':'')}));
    if(state.replay)items.unshift({value:'replay',label:state.replay.object.name+(state.replay.object.is_official?' · 模型原厂':'')+'（原任务配置）',sub:state.replay.object.url});
    const emptyLabel=state.connections.length?'请选择测试对象':'暂无测试对象';
    items.unshift({value:'',label:emptyLabel,sub:''});
    const current=state.replay?'replay':state.connectionId;
    renderDropdown('th-test-object',items,current);
    q('#th-object-rows').innerHTML=state.connections.length?state.connections.map(c=>'<tr><td>'+esc(c.name)+(c.is_official?'<span class="tvv-official">模型原厂</span>':'')+(c.has_api_key?'<small class="th-note"> · 已保存密钥</small>':'')+'</td><td>'+esc(c.url)+(c.anthropic_url?'<small class="th-default" style="display:block">Anthropic：'+esc(c.anthropic_url)+'</small>':'')+'</td><td><div class="th-task-actions"><button type="button" class="th-task-action" data-configure-object="'+esc(c.id)+'">去测试配置</button><button type="button" class="th-task-action" data-edit-object="'+esc(c.id)+'">编辑</button><button type="button" class="th-task-action th-task-delete" data-delete-object="'+esc(c.id)+'">删除</button></div></td></tr>').join(''):'<tr><td colspan="3">暂无测试对象，填写上方信息后保存。</td></tr>';
    q('#th-connection-heading').textContent=editingId?'编辑测试对象':'新增测试对象';
    buttonText(q('#th-save-connection'),returnToTest?'保存并返回测试配置':editingId?'保存修改':'保存测试对象');
    q('#th-cancel-edit').hidden=!editingId;
    q('#web-clear-key-row').hidden=!state.connections.find(c=>c.id===editingId)?.has_api_key;
  }
  // One dropdown implementation for existing configuration and interface testing.
  function renderDropdown(id,items,value){
    q('#'+id+'-menu').innerHTML=items.map(i=>'<button type="button" class="th-dropdown-item" data-dropdown-value="'+esc(i.value)+'" data-dropdown-label="'+esc(i.label)+'" title="'+esc(i.label)+'">'+esc(i.label)+(i.sub?'<span class="th-small">'+esc(i.sub)+'</span>':'')+'</button>').join('');
    setDropdown(id,value);
  }
  function setDropdown(id,value){
    const hidden=q('#'+id);if(!hidden)return;
    hidden.value=value;
    const wrap=q('#'+id+'-wrap');if(!wrap)return;
    const btn=q('#'+id+'-btn');
    const menu=q('#'+id+'-menu');
    btn.disabled=hidden.disabled;
    btn.setAttribute('role','combobox');btn.setAttribute('aria-haspopup','listbox');btn.setAttribute('aria-controls',menu.id);
    btn.setAttribute('aria-expanded',String(!menu.hidden));
    const field=hidden.closest('label');
    const fieldLabel=field&&[...field.childNodes].map(n=>n.nodeType===Node.TEXT_NODE?n.textContent:n.nodeType===Node.ELEMENT_NODE&&n.tagName==='SPAN'?n.textContent:'').join('').trim();
    if(fieldLabel)btn.setAttribute('aria-label',fieldLabel);
    menu.setAttribute('role','listbox');menu.setAttribute('aria-labelledby',btn.id);
    const items=wrap.querySelectorAll('.th-dropdown-item');
    let label='';
    items.forEach(item=>{
      const selected=item.dataset.dropdownValue===value;
      item.setAttribute('aria-selected',selected);
      item.setAttribute('role','option');item.tabIndex=-1;
      if(selected)label=item.dataset.dropdownLabel||item.textContent.trim();
    });
    const first=items[0];btn.textContent=label||(first&&(first.dataset.dropdownLabel||first.textContent.trim()))||'';
    btn.title=btn.textContent;
    btn.toggleAttribute('data-placeholder',!value&&wrap.dataset.emptyPlaceholder!=='false');
  }
  function syncAllDropdowns(){['th-protocol','th-perf-command','th-bucket','interface-filter-protocol'].forEach(id=>setDropdown(id,q('#'+id).value));}
  function closeDropdowns(restoreFocus=false){
    for(const menu of qa('.th-dropdown-menu')){
      if(menu.hidden)continue;menu.hidden=true;
      const btn=menu.closest('.th-dropdown').querySelector('.th-dropdown-btn');btn.setAttribute('aria-expanded','false');
      if(restoreFocus)btn.focus();
    }
  }
  function openDropdown(btn,edge){
    if(btn.disabled)return;
    const menu=btn.closest('.th-dropdown').querySelector('.th-dropdown-menu');closeDropdowns();
    menu.hidden=false;btn.setAttribute('aria-expanded','true');
    const bounds=btn.getBoundingClientRect();
    const below=window.innerHeight-bounds.bottom-12,above=bounds.top-12;
    const flip=below<Math.min(260,menu.scrollHeight+2)&&above>below;
    menu.toggleAttribute('data-above',flip);
    menu.style.maxHeight=Math.min(260,Math.max(88,flip?above:below))+'px';
    const items=[...menu.querySelectorAll('.th-dropdown-item:not(:disabled)')];
    const selected=edge==='first'?items[0]:edge==='last'?items.at(-1):items.find(i=>i.getAttribute('aria-selected')==='true')||items[0];
    if(selected){selected.focus({preventScroll:true});selected.scrollIntoView({block:'nearest'});}
  }
  root.addEventListener('click',e=>{
    const btn=e.target.closest('.th-dropdown-btn');
    if(btn){e.preventDefault();const menu=btn.closest('.th-dropdown').querySelector('.th-dropdown-menu');if(menu.hidden)openDropdown(btn);else closeDropdowns(true);return;}
    const item=e.target.closest('.th-dropdown-item');
    if(item){e.preventDefault();const val=item.dataset.dropdownValue;const wrap=item.closest('.th-dropdown');const hidden=wrap.querySelector('input[type=hidden]')||q('#'+wrap.id.replace(/-wrap$/,''));
      if(!hidden||hidden.disabled||item.disabled)return;closeDropdowns(true);
      if(wrap.id==='th-test-object-wrap'){if(val!=='replay'){state.replay=null;state.connectionId=val;targetUI.a.restore({reset:true});targetUI.b.restore({reset:true});}render();save();invalidateChecks();}
      else{setDropdown(hidden.id,val);hidden.dispatchEvent(new Event('change',{bubbles:true}));}
      return;}
  });
  document.addEventListener('click',e=>{if(!e.target.closest('.th-dropdown'))closeDropdowns();});
  root.addEventListener('keydown',e=>{
    const wrap=e.target.closest('.th-dropdown');if(!wrap)return;
    const btn=wrap.querySelector('.th-dropdown-btn'),menu=wrap.querySelector('.th-dropdown-menu');
    if(e.key==='Escape'){e.preventDefault();closeDropdowns(true);return;}
    if(e.key==='Tab'){if(!menu.hidden)btn.focus();closeDropdowns();return;}
    if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return;
    e.preventDefault();
    if(menu.hidden){openDropdown(btn,e.key==='End'?'last':e.key==='Home'?'first':undefined);return;}
    const items=[...menu.querySelectorAll('.th-dropdown-item:not(:disabled)')];if(!items.length)return;
    const current=items.indexOf(document.activeElement);
    const index=e.key==='Home'?0:e.key==='End'?items.length-1:Math.max(0,Math.min(items.length-1,current+(e.key==='ArrowDown'?1:-1)));
    items[index].focus({preventScroll:true});items[index].scrollIntoView({block:'nearest'});
  });
  function showStage(){
    const active=[4,7].includes(state.stage)?3:state.stage;
    qa('[data-stage-panel]').forEach(p=>p.hidden=Number(p.dataset.stagePanel)!==state.stage);
    qa('.th-stages button').forEach(b=>{
      if(Number(b.dataset.stage)===active)b.setAttribute('aria-current','page');
      else b.removeAttribute('aria-current');
    });
  }
  let lastScreen='';
  function renderStages({replace=false}={}){
    if(state.stage!==4 && taskView)clearTaskView();
    const obj=state.replay?.object||state.connections.find(c=>c.id===state.connectionId);
    // Startup renders prepare the forms before the URL has selected a page.
    if(!root.hasAttribute('aria-busy'))showStage();
    comparison.stageChanged();
    assessment.stageChanged();
    if(state.stage===4&&taskView){
      const source=assessment.historyRoute();
      if(source.sub==='assessment')taskView.assessment=source.filters;
      if(taskView.assessment)q('#qa-return').textContent='返回质量评估';
    }
    const screen=[state.stage,state.taskId,state.stage===2?state.mode:'',
      state.stage===7?comparison.navigationId():''].join('/');
    if(state.stage===7&&lastScreen.startsWith('7/'))replace=true;
    if(lastScreen!==screen){
      lastScreen=screen;
      navigation.record({replace});
    }
    q('#th-object-guidance').hidden=!!obj;
    q('#th-object-guidance').textContent=state.connections.length?'请选择测试对象。':'暂无测试对象，请先新增；也可先填写测试参数。';
    q('#th-current-object-detail').hidden=!obj;
    q('#th-current-object-detail').textContent=obj?obj.url+(state.replay?' · 重放将沿用原任务端点及密钥':''):'';
    q('#web-judge-key').placeholder=state.replay?'留空沿用原任务裁判密钥':'填写裁判模型密钥';
  }
  function render(){
    const perf=state.mode==='perf';
    qa('[data-mode]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.mode===state.mode)));
    const isInterface=state.mode==='consistency';
    q('#th-target-grid').classList.toggle('is-pair',isInterface);
    q('#interface-op-bar').hidden=!isInterface;
    q('#interface-target-a-heading').hidden=!isInterface;
    q('#interface-pair-note').hidden=!isInterface;
    if(!isInterface){
      interfaceUI.cancelPreview();
      q('#interface-archive-a-card').hidden=true;
      q('#interface-archive-b-card').hidden=true;
      q('#interface-target-a-card').hidden=false;
      q('#interface-target-a-card').style.borderTopColor='';
      q('#interface-target-b-card').hidden=true;
      q('#interface-record-target-card').hidden=true;
      q('#interface-sync-b-box').hidden=true;
      q('#th-connection-check-row').hidden=false;
    }
    if(!isInterface&&q('#th-protocol').value==='responses')setDropdown('th-protocol','');
    q('#th-perf-panel').hidden=!perf;q('#th-eval-panel').hidden=state.mode!=='eval';
    q('#interface-panel').hidden=!isInterface;q('#th-protocol-field').hidden=isInterface;
    qa('.th-readiness-group').forEach(el=>el.hidden=isInterface);
    q('#web-cleanup-confirm').hidden=true;
    q('#th-protocol').parentElement.querySelector('.th-default').textContent=defaultRules['th-protocol'];
    q('#web-start-note').textContent=isInterface?interfaceUI.startNoteText():'提交后按顺序自动执行。运行前核对环境、数据和模型连通性，不会自动安装或下载。';
    renderConnections();renderDatasets();update();renderStages();
  }
  const objectVersion=id=>state.connections.find(c=>c.id===id)?.updated;
  let objectRequest=0;
  async function loadObjects(background=false,initial){
    const request=++objectRequest;
    const objects=initial?.objects??await api('/objects');
    if(request!==objectRequest)return;
    if(background&&JSON.stringify(objects)===JSON.stringify(state.connections))return;
    const replaced=id=>id&&objectVersion(id)!==objects.find(c=>c.id===id)?.updated;
    const changedA=background&&!state.replay&&replaced(state.connectionId);
    const changedB=background&&!state.replay?.target_b&&replaced(interfaceUI.targetB().object_id);
    state.connections=objects;
    state.connectionsLoaded=true;
    if(changedA||!objects.some(c=>c.id===state.connectionId))state.connectionId='';
    if(changedB)interfaceUI.clearTargetB();
    await targetUI.reload(initial?.targets);
    // Returning to a tab can dispatch both focus and visibilitychange. A second
    // identical response must not cancel rendering the first one.
    if(state.connections!==objects)return;
    connectionSelection='';
    q('#web-connection-result').textContent='尚未检查';
    renderConnections();renderStages();update();
    if(changedA||changedB){
      // An inactive tab must not overwrite the active tab's test draft.
      invalidateChecks();
      showError(new Error('其他页面已修改或删除测试对象，请重新选择并核对地址和原厂标记。'));
    }
  }
  function refreshObjectsOnReturn(){
    if(state.connectionsLoaded&&!document.hidden&&!leavingSession)loadObjects(true).catch(showError);
  }
  window.addEventListener('focus',refreshObjectsOnReturn);
  document.addEventListener('visibilitychange',refreshObjectsOnReturn);
  // Same-origin windows can remain visible at once. Broadcast only a change
  // signal, then reload the authoritative object list (including deletions).
  function notifyObjectChange(){
    try{localStorage.setItem('tvv-objects-changed',String(Date.now()));}catch{}
  }
  window.addEventListener('storage',event=>{
    if(event.key==='tvv-objects-changed'&&state.connectionsLoaded&&!leavingSession)loadObjects(true).catch(showError);
  });
  function editConnection(id){
    const c=state.connections.find(c=>c.id===id);editingId=c?.id||'';
    q('#th-is-official').checked=!!c?.is_official;
    q('#th-connection-name').value=c?.name||'';q('#th-api-url').value=c?.url||'';q('#th-anthropic-url').value=c?.anthropic_url||'';q('#web-api-key').value='';q('#web-clear-key').checked=false;
    q('#web-api-key').placeholder=c?.has_api_key?'已保存；留空保持原密钥':'可留空';renderConnections();
  }
  async function saveConnection(){
    const b=q('#th-save-connection');b.disabled=true;
    try{
      const body={is_official:q('#th-is-official').checked,name:q('#th-connection-name').value.trim(),url:q('#th-api-url').value.trim(),anthropic_url:q('#th-anthropic-url').value.trim()};
      const key=q('#web-api-key').value;
      if(q('#web-clear-key').checked)body.api_key='';else if(key||!editingId)body.api_key=key;
      const obj=await api('/objects'+(editingId?'/'+editingId:''),editingId?'PATCH':'POST',body);
      notifyObjectChange();
      if(returnToTest){state.connectionId=obj.id;state.replay=null;state.stage=2;returnToTest=false;}
      editConnection('');await loadObjects();q('#th-connection-message').textContent='测试对象已保存。';save();feedback('测试对象已保存');
    }finally{b.disabled=false;}
  }
  async function deleteConnection(id){
    const object=state.connections.find(c=>c.id===id);
    if(!object)return;
    const path='/objects/'+encodeURIComponent(id)+'?updated='+encodeURIComponent(object.updated);
    if(!await confirmDelete({
      title:'确认删除测试对象？',name:object.name,
      detail:[object.url,object.anthropic_url].filter(Boolean).join('\n'),
      warning:'该对象保存的配置、密钥和模型映射会一并删除。已有历史任务会保留。',
      remove:()=>api(path,'DELETE')
    }))return;
    notifyObjectChange();
    if(editingId===id)editConnection('');
    await loadObjects();save();feedback('已删除测试对象「'+object.name+'」');
  }
  async function deleteTask(id){
    const task=tasks.find(t=>t.id===id);
    if(!task||taskQueue.active(task))return;
    if(!await confirmDelete({
      title:'确认删除历史任务？',name:taskModelLabel(task)+' · #'+id.slice(0,8),
      detail:taskTargetSummary(task)+'\n'+displayDate(task.created),
      warning:'该任务及其报告、日志和结果文件将永久删除。',
      remove:()=>api('/tasks/'+encodeURIComponent(id),'DELETE')
    }))return;
    await loadTasks();feedback('任务及报告已删除');
  }
  async function openArchiveTaskPicker(){
    await loadTasks();
    const eligible=tasks.filter(t=>t.spec.mode==='consistency'&&!['queued','running'].includes(t.status)&&interfaceUI.supportsArchive(t));
    const select=q('#web-arc-task');
    select.replaceChildren(...eligible.map(t=>new Option([
      taskModelLabel(t),taskTargetSummary(t),displayDate(t.created),taskQueue.label(t),'#'+t.id.slice(0,8)
    ].join(' · '),t.id)));
    select.disabled=q('#web-arc-transfer').disabled=!eligible.length;
    if(!eligible.length)select.add(new Option('暂无可导入任务',''));
    q('#web-arc-task-hint').textContent=eligible.length
      ? '直接使用任务中的请求和响应，不再调用模型。下一步选择平台、来源和用例，核对后再保存。'
      : '暂无已结束且支持转存的接口任务。旧套件的报告可在「结论与历史」中查看。';
    q('#web-arc-history').showModal();
  }
  const historyMarkup=new WeakMap();
  function renderHistory(){
    if(state.stage!==3){
      if(state.stage===4)comparison.history([]);
      return;
    }
    const tabLabels={consistency:'接口一致性',eval:'效果评测',perf:'性能压测'};
    const counts={consistency:0,eval:0,perf:0};
    for(const t of tasks){const m=t.spec.mode==='consistency'?'consistency':t.spec.mode==='perf'?'perf':'eval';counts[m]++;}
    qa('[data-history-tab]').forEach(b=>{
      const m=b.dataset.historyTab;
      b.setAttribute('aria-pressed',String(m===state.historyTab));
      b.textContent=tabLabels[m]+'（'+counts[m]+'）';
    });
    const search=(q('#web-history-search')?.value||'').trim().toLowerCase();
    const tabTasks=tasks.filter(t=>(t.spec.mode==='consistency'?'consistency':t.spec.mode==='perf'?'perf':'eval')===state.historyTab);
    const matches=search?tabTasks.filter(t=>[t.id,t.object?.name,t.target_b?.name,t.spec?.model,t.spec?.target_b?.model,
      t.spec?.standard_model,t.spec?.target_b?.standard_model,t.spec?.options?.['provider-name'],t.spec?.options?.channel,
      t.spec?.target_b?.provider_name,t.spec?.target_b?.channel].filter(Boolean).join(' ').toLowerCase().includes(search)):tabTasks;
    const filtered=retest.group(tabTasks,matches,!!search);
    const countEl=q('#web-history-count');
    if(countEl)countEl.textContent=search?'显示 '+filtered.length+' / '+tabTasks.length+' 条':'共 '+tabTasks.length+' 条';
    const emptyMsg=search?'没有匹配的'+tabLabels[state.historyTab]+'任务。':'暂无'+tabLabels[state.historyTab]+'任务。';
    const protoLabels={openai:'Chat',anthropic:'Messages',responses:'Responses'};
    const rows=q('#web-history-rows');
    const focused=rows.contains(document.activeElement)?document.activeElement:null;
    const previous=new Map([...rows.rows].map(r=>[r.dataset.taskId,r]));
    let index=0;
    function updateRow(id,markup){
      const row=previous.get(id)||document.createElement('tr');
      previous.delete(id);
      if(historyMarkup.get(row)!==markup){
        row.dataset.taskId=id;
        row.innerHTML=markup;
        historyMarkup.set(row,markup);
      }
      if(rows.rows[index]!==row)rows.insertBefore(row,rows.rows[index]||null);
      index++;
    }
    if(!filtered.length)updateRow('','<td colspan="5">'+esc(emptyMsg)+'</td>');
    filtered.forEach(t=>{
        let dsNames=[];
        if(t.spec.mode==='consistency'){
          const op=t.spec.options?.operation;
          dsNames.push(op==='direct'?'实时直比':op==='record'?'存档采集':op==='offline_compare'?'离线互比 · 0请求':'对比存档');
          const protos=Array.isArray(t.spec.protocols)&&t.spec.protocols.length?t.spec.protocols:(t.spec.protocol?[t.spec.protocol]:[]);
          protos.forEach(p=>dsNames.push(protoLabels[p]||p));
          if(t.spec.case_ids?.length)dsNames.push(t.spec.case_ids.length+' 个用例');
        }else if(t.retest_scenes?.length){
          dsNames=t.retest_scenes.map(s=>s.bucket.toUpperCase()+' × 并发 '+s.parallel+' · '+s.number+' 请求');
        }else if(t.spec.mode==='eval'){
          dsNames=t.spec.datasets.map(id=>{const d=datasets.find(d=>d.id===id);return d?d.name:id;});
        }else{
          const opts=t.spec.options||{};
          if(opts['perf-command']==='bench-all'){
            const bs=(opts.buckets||'').trim().split(/\s+/).filter(Boolean);
            dsNames.push(bs.length?'多档压测':'全档位压测');
            if(bs.length>0&&bs.length<=4)bs.forEach(b=>dsNames.push(b));
            else if(bs.length>4)dsNames.push(bs[0]+'~'+bs[bs.length-1]+' · '+bs.length+' 档');
            else dsNames.push('默认 8 档');
            if(opts.ladder)dsNames.push('并发 '+opts.ladder.trim().replace(/\s+/g,'/'));
          }else{
            dsNames.push((opts.bucket||'单')+' 档压测');
            if(opts.parallel)dsNames.push('并发 '+opts.parallel);
            if(opts.number)dsNames.push(opts.number+' 请求');
          }
        }
        const dsTags=dsNames.map(n=>'<span class="th-dataset-tag">'+esc(n)+'</span>').join('');
        const statusBadge=taskQueue.badge(t);
        const isActive=taskQueue.active(t);
        const progress=isActive?taskProgressMarkup(t,true):'';
        const importBtn=t.spec.mode!=='consistency'&&t.status==='succeeded'?'<button type="button" class="th-task-action" data-import-task="'+t.id+'">导入实测基线</button>':'';
        const deleteBtn=isActive?'':'<button type="button" class="th-task-action th-task-delete" data-delete-task="'+t.id+'">删除</button>';
        const extraA=providerExtra(t.spec.options?.['provider-name'],t.object?.name,t.spec?.model);
        const sideLabel=(name,extra,ch)=>esc(name)+(extra?'<span class="th-small">（'+esc(extra)+'）</span>':'')+(ch?' <span class="th-dataset-tag">渠道 '+esc(ch)+'</span>':'');
        let targetLine='';
        if(t.target_b){
          const extraB=providerExtra(t.spec.target_b?.provider_name,t.target_b?.name,t.spec.target_b?.model||t.spec?.model);
          targetLine='<div class="th-task-pair"><span class="th-side-tag is-a">A</span><span>'+sideLabel(t.object.name,extraA,t.spec.options?.channel)+'</span><span class="th-task-vs">↔</span><span class="th-side-tag is-b">B</span><span>'+sideLabel(t.target_b.name,extraB,t.spec.target_b?.channel)+'</span></div>';
        }else if(t.reference_identity){
          const refLabel=t.reference_identity.archive_name||t.reference_identity.provider_name||'基准存档';
          targetLine='<div class="th-task-pair"><span class="th-side-tag is-a">存档 A</span><span>'+esc(refLabel)+'</span><span class="th-task-vs">↔</span><span class="th-side-tag is-b">B</span><span>'+sideLabel(t.object.name,extraA,t.spec.options?.channel)+'</span></div>';
        }else{
          targetLine='<div class="th-task-pair"><span class="th-side-tag is-obj">对象</span><span>'+sideLabel(t.object.name,extraA,t.spec.options?.channel)+'</span></div>';
        }
        const taskCell='<div class="th-task-head"><strong class="th-task-model">'+esc(taskModelLabel(t))+'</strong><span class="th-task-id">#'+esc(t.id.slice(0,8))+'</span></div>'+targetLine+retest.marker(t,!!search);
        const replayBtn=t.retest_of||isActive?'':'<button type="button" class="th-task-action" data-replay-task="'+t.id+'">重放</button>';
        const viewBtn='<button type="button" class="th-task-action" data-view-task="'+t.id+'">'+(isActive||t.startup_failed?'查看任务':'查看结果')+'</button>';
        const timing=t.queued_resume?'<br>续跑入队 '+esc(displayDate(t.queued_at)):t.finished?'<br>'+esc(displayDate(t.finished)):'';
        updateRow(t.id,'<td>'+taskCell+'</td><td><div class="th-dataset-tags" style="margin-top:0">'+dsTags+'</div></td><td>'+statusBadge+progress+'</td><td><small class="th-note">'+esc(displayDate(t.created))+timing+'</small></td><td><div class="th-task-actions">'+viewBtn+replayBtn+taskQueue.actions(t)+importBtn+deleteBtn+'</div></td>');
      });
    previous.forEach(row=>row.remove());
    comparison.history(filtered);
    if(focused && focused!==document.activeElement){
      const key=Object.keys(focused.dataset)[0];
      if(key)[...rows.querySelectorAll('button,input')].find(el=>el.dataset[key]===focused.dataset[key])?.focus({preventScroll:true});
    }
  }
  let lastTaskList='';
  async function loadTasks(background=false){
    if(tasksRequest)return tasksRequest;
    tasksRequest=(async()=>{
      const latest=await api('/tasks');
      const snapshot=JSON.stringify(latest);
      if(background && tasksKnown && snapshot===lastTaskList && !hasActiveTasks())return;
      lastTaskList=snapshot;
      tasks=latest;
      renderHistory();
      if(displayedTask())retest.refreshLinks(currentTask);
      interfaceUI.history(tasks);tasksKnown=true;renderTaskAvailability();
    })();
    try{return await tasksRequest;}catch(error){tasksKnown=false;environmentButtons();throw error;}finally{tasksRequest=null;}
  }
  function taskBody(){
    const target={object_id:state.replay?.object.id||state.connectionId,model:q('#th-model').value.trim(),standard_model:q('#th-standard-model').value.trim(),mode:state.mode};
    if(!state.replay)target.object_updated=objectVersion(target.object_id);
    if(state.mode==='consistency'){
      const body={...target,...interfaceUI.body()};
      if(body.target_b&&!state.replay?.target_b)body.target_b_updated=objectVersion(body.target_b.object_id);
      return body;
    }
    const perfCmd=q('#th-perf-command').value||'bench';
    const chosen=selected();
    const needsJudge=chosen.some(d=>d.judge);
    const evalFields=new Set(['th-provider-name','th-channel','th-limit','th-repeats','th-batch','th-timeout']);
    if(needsJudge){evalFields.add('th-judge-model');evalFields.add('th-judge-url');}
    if(chosen.some(d=>d.sandbox))evalFields.add('th-sandbox');
    const perfCommon=new Set(['th-perf-command','th-provider-name','th-channel','th-warmup','th-warmup-max-tokens','th-tokenizer']);
    const perfSingle=new Set(['th-bucket','th-number','th-parallel']);
    const perfAll=new Set(['th-buckets','th-ladder','th-cooldown','th-success',...buckets.map(b=>'th-n-'+b)]);
    const activeFields=state.mode==='eval'?evalFields:new Set([...perfCommon,...(perfCmd==='bench-all'?perfAll:perfSingle)]);
    const options={};
    for(const id of fields){
      if(!activeFields.has(id))continue;
      const val=q('#'+id).value.trim();
      if(val)options[id.slice(3)]=val;
    }
    if(state.mode==='perf'&&target.standard_model)options['admission-model']=target.standard_model;
    if(state.mode==='eval')Object.assign(options,evalAdvanced.read());
    const body={...target,independent:true,protocol:q('#th-protocol').value||'openai',datasets:state.mode==='eval'?state.datasets:[],all:state.mode==='eval'?state.all:false,options};
    if(state.mode==='eval'&&needsJudge&&q('#web-judge-key').value)body.judge_api_key=q('#web-judge-key').value;
    return body;
  }
  async function startTask(){
    if(starting||!initialized)return;
    if(state.mode!=='consistency'){
      if(q('#interface-target-a-card').hidden||!q('#interface-archive-a-card').hidden||
          !q('#interface-archive-b-card').hidden||!q('#interface-target-b-card').hidden||
          !q('#interface-record-target-card').hidden){
        render();
        throw new Error('表单已恢复，请核对本次测试对象和模型后再开始');
      }
      if(!protocolSupported())throw new Error('当前测试仅支持 OpenAI 兼容协议');
    }
    const b=q('#web-start');starting=true;b.disabled=true;q('#web-error').hidden=true;
    try{
      if(state.mode==='eval')evalAdvanced.validate();
      const body=taskBody(),replayId=state.replay?.id;
      if(state.mode==='consistency'&&interfaceUI.operation()==='offline_compare'){
        buttonBusy(b,true,'正在离线对比…');
        const task=await interfaceUI.startOfflineCompare();
        state.replay=null;state.taskTab='results';await viewTask(task.id);await loadTasks();save();feedback('离线对比已完成（0 请求）');
        return;
      }
      await loadTasks();
      targetUI.validate(body);
      if(body.mode==='perf'&&q('#th-tokenizer').required&&!body.options.tokenizer){
        q('#th-tokenizer').closest('details').open=true;
        q('#th-tokenizer').focus();
        throw new Error('无法根据模型名识别分词器，请在高级设置中指定 Tokenizer');
      }
      buttonBusy(b,true,'正在检查就绪状态…');
      const ready=body.mode==='consistency'||hasActiveTasks()?{environment:true,data:true}:await api('/environment/readiness','POST',environmentBody());
      if(!ready.environment||!ready.data){
        environmentFlowScopes=new Set();
        for(const scope of ['environment','data']){
          if(ready[scope])continue;
          buttonBusy(b,true,scope==='environment'?'正在检查环境…':'正在检查数据…');
          const result=await runEnvironment(false,scope,true);
          environmentFlowScopes.add(scope);
          if(!result.ready)throw new Error(scope==='environment'?'运行环境尚未就绪，可在运行环境中点击"准备缺失项"':'数据尚未就绪，可在数据分组中点击"准备缺失项"');
        }
        if(JSON.stringify(body)!==JSON.stringify(taskBody())||replayId!==state.replay?.id)throw new Error('配置已变更，请按新配置重新开始');
      }
      if(state.stage!==2||JSON.stringify(body)!==JSON.stringify(taskBody())||replayId!==state.replay?.id)
        throw new Error('配置已变更，请按新配置重新开始');
      buttonBusy(b,true,'正在创建任务…');
      const submit = () => api(replayId?'/tasks/'+replayId+'/replay':'/tasks','POST',body);
      if(body.mode==='consistency'){
        const o=body.options;
        if(o.operation==='record'&&!o['archive-id']&&!o['archive-name'])throw new Error('请填写新存档名称或选择已有存档');
        if(['direct','compare'].includes(o.operation)&&q('#interface-sync-b-enabled').checked&&!o['sync-archive-id']&&!o['sync-archive-name'])
          throw new Error('请填写平台 B 的新存档名称或选择已有存档');
        if((o['archive-name']&&!o['archive-source-kind'])||(o['sync-archive-name']&&!o['sync-archive-source-kind']))
          throw new Error('请选择存档来源（原厂 API 或供应商实测）');
        if((o['sync-mode']==='safe_overwrite'||o['skip-existing']==='0')&&!confirm('将用有效结果覆盖目标存档的同名用例，写入前自动备份。继续？'))return;
      }
      let task;
      try { task=await submit(); }
      catch(err){
        if(err.status===409&&err.message.startsWith('测试对象'))await loadObjects(true);
        if(!err.message.startsWith('存档来源不一致'))throw err;
        if(!confirm(err.message+'\n继续测试并允许混合来源？'))return;
        body.options['allow-mixed']='1'; task=await submit();
      }
      if(!replayId&&body.mode==='perf'&&body.model) {
        try{
          const key='tvv-tokenizer:'+(body.standard_model||body.model).trim().toLowerCase();
          if(body.options.tokenizer)localStorage.setItem(key,body.options.tokenizer);
          else localStorage.removeItem(key);
        }catch{}
      }
      state.replay=null;state.taskTab='results';
      targetUI.reload().catch(showError);
      if(!state.connections.some(c=>c.id===state.connectionId))state.connectionId='';q('#web-judge-key').value='';judgeSelection='';q('#web-judge-connection-result').textContent='尚未检查';await viewTask(task.id);await loadTasks();save();feedback('测试任务已创建，可查看运行状态');
    }finally{starting=false;buttonBusy(b,false);environmentButtons();loadTasks().catch(showError);}
  }
  function environmentBody(){
    const body=taskBody();
    const keep=new Set(['bucket','buckets','perf-command','tokenizer','limit','sandbox',...evalAdvanced.dataKeys(selected().map(d=>d.id))]);
    const options=Object.fromEntries(Object.entries(body.options||{}).filter(([k])=>keep.has(k)));
    return {mode:body.mode,model:body.standard_model||body.model,datasets:body.datasets,all:body.all,options};
  }
  function connectionBody(){
    const protocols=state.mode==='consistency'?interfaceUI.protocols():[q('#th-protocol').value||'openai'];
    const chA=q('#th-channel').value.trim();
    const liveA={object_id:state.connectionId,replay_id:state.replay?.id||null,model:q('#th-model').value.trim(),side:'a',...(chA?{channel:chA}:{})};
    const targets=state.mode==='consistency'?interfaceUI.connectionTargets(liveA):[liveA];
    return targets.flatMap(t=>protocols.map(protocol=>({...t,protocol,
      object_updated:t.replay_id&&(t.side==='a'||state.replay?.target_b)?undefined:objectVersion(t.object_id)})));
  }
  function judgeBody(){
    const body={model:q('#th-judge-model').value.trim(),url:q('#th-judge-url').value.trim(),replay_id:state.replay?.id||null};
    if(q('#web-judge-key').value)body.api_key=q('#web-judge-key').value;
    return body;
  }
  let initialized=false;
  const protocolSupported=()=>state.mode==='consistency'||(q('#th-protocol').value||'openai')==='openai';
  function environmentButtons(){
    const busy=environmentBusy||environmentJob?.status==='running';
    const action=environmentBusy?environmentAction:environmentJob?.action;
    const activeScope=environmentBusy?environmentScope:environmentJob?.scope;
    const exclusive=performanceRunning(),active=hasActiveTasks();
    targetUI.setExclusive(exclusive);
    for(const b of qa('[data-evalscope-version]'))b.disabled=active||busy||starting;
    for(const b of qa('#web-check-connection,#web-check-judge-connection'))b.disabled=exclusive||pendingButtons.has(b.id);
    for(const scope of ['environment','data']){
      for(const name of ['check','prepare','clean']){
        const b=q('#web-'+name+'-'+scope);
        const current=activeScope===scope&&action===name;
        buttonBusy(b,busy&&current,{check:'检查中…',prepare:'准备中…',clean:'清理中…'}[name]);
        b.disabled=busy||starting||(name==='check'?exclusive:active);
      }
      const stopBtn=q('#web-stop-'+scope);
      if(stopBtn){stopBtn.hidden=!(busy&&activeScope===scope);stopBtn.disabled=false;}
    }
    const isOffline=state.mode==='consistency'&&interfaceUI.operation()==='offline_compare';
    q('#web-start').disabled=!initialized||!protocolSupported()||starting||(!isOffline&&(busy||!tasksKnown));
    if(!starting){
      const idleLabel=state.mode==='consistency'?interfaceUI.startButtonLabel():'开始测试';
      buttonText(q('#web-start'),initialized&&(isOffline||tasksKnown)?idleLabel:'正在确认任务状态…');
    }
    q('#web-confirm-cleanup').disabled=busy||starting||active||!cleanupPlan?.items.length;
  }
  // After a reload only the server can match the persisted result to this draft.
  let dataStatusRequest='',dataStatusTimer,dataExpiryTimer;
  function dataWarning(job){
    if(state.mode==='consistency'||job.status==='running')return '';
    const body=environmentBody(),selection=JSON.stringify(body);
    const remaining=(job.finished+300)*1000-Date.now();
    clearTimeout(dataExpiryTimer);
    if(job.ready&&remaining<=0)return '上次数据检查已过期，请重新检查。';
    if(job.ready&&remaining>0)dataExpiryTimer=setTimeout(renderEnvironment,remaining+1);
    if(environmentSelection.data?.id===job.id&&environmentSelection.data.value===selection){
      dataStatusRequest='';
      clearTimeout(dataStatusTimer);
      return environmentSelection.data.ready?'':'配置已变更或检查结果失效，请重新检查数据。';
    }
    if(!job.ready)return '';
    const key=JSON.stringify([job.id,selection]);
    if(dataStatusRequest!==key){
      dataStatusRequest=key;
      clearTimeout(dataStatusTimer);
      dataStatusTimer=setTimeout(async()=>{
        let ready=false;
        try{ready=(await api('/environment/readiness','POST',body)).data;}catch{}
        if(dataStatusRequest!==key||environmentJob?.groups?.data?.id!==job.id)return;
        environmentSelection.data={id:job.id,value:selection,ready};
        renderEnvironment();
      },200);
    }
    return environmentSelection.data?.id===job.id?'配置已变更，正在核对数据检查结果…':'正在核对当前配置与上次数据检查结果…';
  }
  function renderEnvironment(){
    environmentButtons();
    const names={checking:'检查中',preparing:'准备中',ready:'已就绪',online:'仍需联网',missing:'未就绪',blocked:'等待依赖',manual:'需手动准备',skipped:'已跳过'};
    for(const scope of ['environment','data']){
      const job=environmentJob?.groups?.[scope];
      if(!job){q('#web-'+scope+'-status').textContent='尚未检查';q('#web-'+scope+'-items').innerHTML='';q('#web-'+scope+'-log-panel').hidden=true;const pEl=q('#web-'+scope+'-progress');if(pEl)pEl.hidden=true;delete environmentRowsSignature[scope];continue;}
      const warning=scope==='data'?dataWarning(job):'';
      const seconds=Math.max(0,(job.finished||Date.now()/1000)-(job.started||Date.now()/1000));
      const items=job.items||[];
      const done=items.filter(i=>['ready','online','missing','blocked','manual','skipped'].includes(i.state)).length;
      const total=items.length;
      const isRunning=job.status==='running';
      let statusLine=warning||job.message+' · '+(job.finished?'用时 '+seconds.toFixed(1)+' 秒':'已用 '+Math.floor(seconds)+' 秒');
      if(isRunning&&total>0)statusLine+=' · '+done+'/'+total+' 项';
      q('#web-'+scope+'-status').textContent=statusLine;
      const progressEl=q('#web-'+scope+'-progress');
      if(progressEl){
        progressEl.hidden=!isRunning||total===0;
        if(isRunning&&total>0){progressEl.max=total;progressEl.value=done;}
      }
      if(scope==='environment'&&job.ready)q('#web-status').hidden=true;
      const signature=JSON.stringify(job.items);
      if(signature!==environmentRowsSignature[scope]){
      const expanded=new Set(qa('[data-env-detail]').filter(el=>el.open).map(el=>el.dataset.envDetail));
      const allItems=job.items||[];
      const childMap={};
      allItems.forEach(item=>{if(item.parent){(childMap[item.parent]=childMap[item.parent]||[]).push(item);}});
      const topItems=allItems.filter(item=>!item.parent);
      function renderItem(item,indent){
        const versions=(item.versions||[]).map(v=>'<tr><td>'+esc(v.name)+'</td><td>'+esc(v.required)+(v.install_constraint&&v.install_constraint!==v.required?'<small class="th-default" style="display:block">安装约束：'+esc(v.install_constraint)+'</small>':'')+'</td><td>'+esc(v.installed||'未安装')+(v.source_revision?'<small class="th-default" style="display:block">来源：'+esc(v.source_revision)+'</small>':'')+'</td><td>'+esc(v.matches?'符合':'不符合')+'</td></tr>').join('');
        let disclosure='';
        if(versions||item.error_details){
          disclosure='<details class="th-env-details" data-env-detail="'+esc(item.id)+'"'+(expanded.has(item.id)?' open':'')+'><summary>'+(versions?'查看版本信息':'查看错误详情')+'</summary>';
          if(versions)disclosure+='<div class="th-table-wrap"><table class="th-env-versions"><thead><tr><th>组件</th><th>框架要求</th><th>本机版本</th><th>结果</th></tr></thead><tbody>'+versions+'</tbody></table></div><p class="th-note">'+(item.id==='java'?'Java 8 来自框架使用的 pycocoevalcap 评分组件要求；自动准备使用 Azul 官方 Java 8 运行环境。':item.id==='docker'?'框架未锁定 Docker 版本；检查当前服务是否可用，安装时使用对应 Linux 发行版的 Docker 官方稳定源。':'按本地框架 6e7a150 的依赖文件核对。安装约束若不同，会另外列出。')+'</p>';
          if(item.error_details)disclosure+='<pre>'+esc(item.error_details)+'</pre>';
          disclosure+='</details>';
        }
        const disposition={reused:job.action==='check'?'可直接复用':'复用已有',prepared:'本次准备'}[item.disposition];
        const skippable=item.id.startsWith('data:')||item.id.startsWith('tokenizer:')||item.id.startsWith('docker_images:');
        const canSkip=skippable&&['checking','preparing'].includes(item.state);
        const skipBtn=canSkip?'<button type="button" class="th-task-action th-task-delete" data-skip-item="'+esc(item.id)+'" style="margin-top:6px;font-size:12px">跳过</button>':'';
        const labelStyle=indent?'style="padding-left:24px;font-size:12px;color:var(--th-muted)"':'';
        const dispText=disposition?'<small class="th-default" style="display:block">'+disposition+'</small>':'';
        return '<tr><td '+labelStyle+'>'+(indent?'└ ':'')+esc(item.label)+'</td><td><span class="th-env-state" data-env-state="'+esc(item.state)+'">'+esc(names[item.state]||item.state)+'</span></td><td><p>'+esc(item.detail)+'</p>'+dispText+disclosure+skipBtn+'</td></tr>';
      }
      const dockerDatasets=new Set(datasets.filter(d=>d.docker||d.sandbox).map(d=>d.id));
      const rows=topItems.map(item=>{
        let html=renderItem(item,false);
        const children=childMap[item.id]||[];
        if(item.state==='ready'&&children.length===0&&item.id.startsWith('data:')&&dockerDatasets.has(item.id.slice(5))){
          html+='<tr><td style="padding-left:24px;font-size:12px;color:var(--th-muted)">└ Docker 镜像</td><td><span class="th-env-state" data-env-state="checking">待检查</span></td><td><p class="th-small" style="color:var(--th-muted)">镜像检查将在所有数据集完成后进行</p></td></tr>';
        }
        children.forEach(child=>{html+=renderItem(child,true);});
        return html;
      }).join('');
      q('#web-'+scope+'-items').innerHTML=rows?'<table class="th-object-table th-env-table th-space"><thead><tr><th>检查项</th><th>状态</th><th>说明</th></tr></thead><tbody>'+rows+'</tbody></table>':'';
        environmentRowsSignature[scope]=signature;
      }
      q('#web-'+scope+'-log-panel').hidden=!job.log;
      renderLogView(q('#web-'+scope+'-log'),job.log||'',Boolean(job.log&&job.status==='running'));
    }
  }
  let envFollowGen=0;
  async function followEnvironment(job,gen=++envFollowGen){
    environmentJob=job;const id=job.id;renderEnvironment();
    while(environmentJob.status==='running'){
      await new Promise(resolve=>setTimeout(resolve,800));
      if(gen!==envFollowGen)return environmentJob;
      const latest=await api('/environment');
      if(gen!==envFollowGen)return environmentJob;
      if(!latest||latest.id!==id)throw new Error('操作已被其他页面更新，请重新检查');
      environmentJob=latest;renderEnvironment();
    }
    if(gen!==envFollowGen)return environmentJob;
    if(environmentJob.status!=='completed')throw new Error(environmentJob.message);
    return environmentJob;
  }
  async function runEnvironment(prepare,scope='environment',fromFlow=false,version=null,bodyOverride=null){
    if(!bodyOverride&&scope==='data'&&state.mode==='eval')evalAdvanced.validate();
    if(!fromFlow)environmentFlowScopes=new Set();
    const myGen=++envFollowGen;
    const reqBody=bodyOverride||environmentBody();
    environmentBusy=true;environmentScope=scope;environmentAction=prepare?'prepare':'check';environmentButtons();
    q('#web-'+scope+'-status').textContent='正在提交操作，请稍候…';
    try{
      const job=await api('/environment/'+(version?'evalscope':environmentAction),'POST',{...reqBody,scope,...(version?{version}:{} )});
      if(scope==='data'){
        dataStatusRequest='';
        clearTimeout(dataStatusTimer);
        environmentSelection.data={id:job.id,value:JSON.stringify(reqBody),ready:true};
      }
      const result=await followEnvironment(job,myGen);
      if(myGen!==envFollowGen)return result;
      if(version){evalscopePolicy=(await api('/meta')).evalscope_policy;renderEnginePolicy();}
      if(!starting&&!fromFlow)feedback(result.message,result.ready?'success':'warning');
      return result;
    }finally{if(myGen===envFollowGen){environmentBusy=false;environmentButtons();}}
  }
  async function stopEnvironment(){
    envFollowGen++;
    try{
      const result=await api('/environment/stop','POST');
      environmentJob=result;environmentBusy=false;renderEnvironment();environmentButtons();
      feedback('操作已终止','warning');
    }catch(error){feedback(error.message,'error');}
  }
  async function ensureEvalReadyForTask(task,datasetsOverride=null){
    const spec=task.spec||{};
    if(spec.mode!=='eval')return;
    const keep=new Set(['limit','sandbox',...evalAdvanced.dataKeys(datasetsOverride||spec.datasets||[])]);
    const options=Object.fromEntries(Object.entries(spec.options||{}).filter(([k])=>keep.has(k)));
    const checkBody={mode:'eval',model:spec.model||'',datasets:datasetsOverride||spec.datasets||[],all:false,options};
    return ensureReady(checkBody);
  }
  async function ensureReady(checkBody){
    await loadTasks();
    if(hasActiveTasks())return;
    if(typeof checkBody==='function')checkBody=await checkBody();
    const ready=await api('/environment/readiness','POST',checkBody);
    for(const scope of ['environment','data']){
      if(ready[scope])continue;
      const res=await runEnvironment(false,scope,true,null,checkBody);
      if(!res||!res.ready)throw new Error(scope==='environment'?'运行环境尚未就绪，请先在「测试配置」页准备环境':'数据集尚未就绪，请先在「测试配置」页检查或准备数据');
    }
  }
  for(const scope of ['environment','data']){
    const panel=q('#web-'+scope+'-log-panel');
    if(panel)panel.addEventListener('toggle',()=>{
      if(panel.open&&environmentJob?.groups?.[scope]?.status==='running'){
        const el=q('#web-'+scope+'-log');if(el)el.scrollTop=el.scrollHeight;
      }
    });
  }
  async function previewCleanup(scope){
    cleanupPlan=await api('/environment/cleanup-preview','POST',{...environmentBody(),scope});
    q('#web-cleanup-heading').textContent=(scope==='environment'?'清理依赖环境':'清理数据缓存')+' · 约 '+(cleanupPlan.bytes/1024/1024).toFixed(1)+' MB';
    q('#web-cleanup-items').innerHTML=cleanupPlan.items.length?cleanupPlan.items.map(i=>'<p>'+esc(i.label)+'<small class="th-default" style="display:block">'+esc(i.path)+'</small></p>').join(''):'<p>本次范围内没有可清理的内容。</p>';
    q('#web-cleanup-notes').textContent=cleanupPlan.notes.join(' ');
    q('#web-cleanup-confirm').hidden=false;environmentButtons();q('#web-cleanup-confirm').scrollIntoView({block:'nearest',behavior:'smooth'});
  }
  async function cleanEnvironment(){
    if(!cleanupPlan)return;
    environmentFlowScopes=new Set();
    const myGen=++envFollowGen;
    environmentBusy=true;environmentScope=cleanupPlan.scope;environmentAction='clean';environmentButtons();
    try{
      const job=await api('/environment/cleanup','POST',{plan_id:cleanupPlan.id});
      cleanupPlan=null;q('#web-cleanup-confirm').hidden=true;
      await followEnvironment(job,myGen);
      if(myGen===envFollowGen)feedback('清理完成，测试对象和历史任务已保留');
    }finally{if(myGen===envFollowGen){environmentBusy=false;environmentButtons();}}
  }
  async function checkConnection(){
    const b=q('#web-check-connection'),body=connectionBody();
    b.disabled=true;connectionSelection=JSON.stringify(body);q('#web-connection-result').textContent='正在发送最小请求…';
    try{
      if(!body.length)throw new Error('请先选择需要实测的接口测试用例，再检查连通性');
      if(body.some(r=>!r.model||(!r.object_id&&!r.replay_id)))throw new Error(state.mode==='consistency'&&interfaceUI.operation()==='direct'?'请先为两个平台选择测试对象并填写模型名称':'请先选择测试对象并填写模型名称');
      const results=[];
      for(const request of body)results.push({protocol:request.protocol,side:request.side,...await api('/connectivity','POST',request)});
      const names={openai:'Chat Completions',anthropic:'Messages',responses:'Responses'};
      const result=results.length===1?results[0]:{ready:results.every(r=>r.ready),elapsed_ms:results.reduce((n,r)=>n+r.elapsed_ms,0),message:results.map(r=>'平台 '+r.side.toUpperCase()+' · '+names[r.protocol]+'：'+r.message).join('；')};
      const changed=connectionSelection!==JSON.stringify(connectionBody());
      q('#web-connection-result').textContent=changed?'配置已变更，请重新检查':(result.ready?'已通过 · ':'未通过 · ')+result.message+' · '+result.elapsed_ms+' ms';
      feedback(changed?'配置已变更，请重新检查连通性':result.ready?'连通性检查通过':'连通性检查未通过，请查看原因',!changed&&result.ready?'success':'warning');
    }catch(error){q('#web-connection-result').textContent='未完成 · '+error.message;throw error;}finally{b.disabled=false;}
  }
  async function checkJudgeConnection(){
    const body=judgeBody();judgeSelection=JSON.stringify(body);
    q('#web-judge-connection-result').textContent='正在向裁判模型发送最小请求…';
    try{
      const result=await api('/judge-connectivity','POST',body);
      const changed=judgeSelection!==JSON.stringify(judgeBody());
      q('#web-judge-connection-result').textContent=changed?'Judge 配置已变更，请重新检查':(result.ready?'已通过 · ':'未通过 · ')+result.message+' · '+result.elapsed_ms+' ms';
      feedback(changed?'Judge 配置已变更，请重新检查':result.ready?'Judge 连通性检查通过':'Judge 连通性检查未通过，请查看原因',!changed&&result.ready?'success':'warning');
    }catch(error){q('#web-judge-connection-result').textContent='未完成 · '+error.message;throw error;}
  }
  function invalidateChecks(){
    cleanupPlan=null;q('#web-cleanup-confirm').hidden=true;
    environmentFlowScopes=new Set();
    if(connectionSelection&&connectionSelection!==JSON.stringify(connectionBody()))q('#web-connection-result').textContent='对象、模型或用例协议已变更，请重新检查';
    if(judgeSelection&&judgeSelection!==JSON.stringify(judgeBody()))q('#web-judge-connection-result').textContent='Judge 模型、地址或密钥已变更，请重新检查';
    if(environmentJob)renderEnvironment();else environmentButtons();
  }
  async function replayTask(id){
    const task=await api('/tasks/'+id);state.replay=task;state.mode=task.spec.mode;state.datasets=task.spec.datasets;state.all=task.spec.all;state.connectionId=task.spec.object_id;
    for(const field of fields)q('#'+field).value=field==='th-model'?task.spec.model:field==='th-protocol'?(task.spec.protocol||''):task.spec.options[field.slice(3)]||'';
    if(task.spec.mode==='eval')evalAdvanced.restore(task.spec.options);
    q('#th-standard-model').value=task.spec.standard_model||task.spec.options['admission-model']||task.spec.options['archive-standard-model']||(task.spec.options.operation==='compare'&&task.spec.options['sync-archive-standard-model'])||'';
    if(task.spec.mode==='consistency')interfaceUI.replay(task);
    targetUI.a.restore();
    targetUI.b.restore();
    q('#th-perf-command').value=task.spec.options['perf-command']||'bench';q('#web-judge-key').value='';lastModel=state.mode==='perf'?tokenizerKey():null;state.stage=2;syncAllDropdowns();render();
    q('#web-judge-key').placeholder='留空沿用原任务裁判密钥';
    save();invalidateChecks();feedback('原任务配置已带入，点击“开始测试”重新运行');
  }
  function renderTask(){
    const t=displayedTask();if(!t)return;
    comparison.report(t);
    const isLive=['queued','running'].includes(t.status);
    const reportUrl='/api/tasks/'+encodeURIComponent(t.id)+'/report';
    const hasSummary=t.eval_results.length>0||t.perf_results.length>0;
    const modeLabel=t.spec.mode==='consistency'?'接口一致性':t.spec.mode==='eval'?'效果评测':'性能压测';
    q('#web-task-title').textContent=taskModelLabel(t)+' · '+taskTargetSummary(t)+' · '+modeLabel+(t.retest_of?' · 复测':'');
    const timing=t.queued_resume?' · 续跑提交于 '+displayDate(t.queued_at):t.finished?' · 结束于 '+displayDate(t.finished):'';
    q('#web-task-meta').textContent='#'+t.id.slice(0,8)+' · '+(t.target_b?'A '+t.object.name+' / B '+t.target_b.name:'对象 '+t.object.name)+' · 创建于 '+displayDate(t.created)+timing;
    const controls='<span id="web-task-status">'+taskQueue.badge(t)+'</span>'+taskQueue.actions(t,true);
    q('#copy-task-link').hidden=false;
    const actionBar=q('#web-task-actions');
    if(actionBar.innerHTML!==controls)actionBar.innerHTML=controls;
    const issue=t.queued_resume?'':[t.error,t.archive_error&&'存档写入异常，可从本任务重新转存。'+t.archive_error].filter(Boolean).join(' · ');
    q('#web-task-error').hidden=!issue;q('#web-task-error').textContent=issue;
    q('#web-task-progress').innerHTML=taskProgressMarkup(t);
    q('#web-task-progress').hidden=false;
    const waiting=t.status==='queued'||t.starting||(t.startup_failed&&!hasSummary&&!t.interface_results);
    const selectedTab=waiting&&state.taskTab==='results'?'config':state.taskTab;
    q('[data-task-tab="results"]').hidden=waiting;
    for(const tab of ['results','config','reports'])q('#web-task-'+tab).hidden=selectedTab!==tab;
    qa('[data-task-tab]').forEach(b=>{b.disabled=false;b.setAttribute('aria-pressed',String(b.dataset.taskTab===selectedTab));});
    // A link to configuration or logs should not start a hidden report request.
    let results=t.spec.mode==='consistency'&&selectedTab==='results'?interfaceUI.results(t,state.reportCase):'';
    if(t.independent&&t.measurement){
      const m=t.measurement, measured=m.scores?.length||m.stages?.length;
      results=measured?'<div class="cmp-single" id="task-measurement"></div>':
        '<p class="th-note">'+esc(m.problem||(isLive?'任务正在执行，完成后显示实测结果。':'尚无结果摘要，请查看运行日志。'))+'</p>';
      if(measured&&t.status==='succeeded')results+='<div class="th-space"><button type="button" class="th-link-button" data-import-task="'+esc(t.id)+'">将本次结果导入本地实测基线</button></div>';
    }else if(t.eval_results.length){
      const blRow=id=>t.baseline_rows?.find(b=>b.dataset_id===id);
      results='<div class="th-table-wrap"><table style="table-layout:auto"><thead><tr><th>数据集</th><th style="text-align:center">得分</th><th style="text-align:center">基线范围</th><th style="text-align:center">样本</th><th style="text-align:center">跳过</th><th style="text-align:center">状态</th></tr></thead><tbody>'+t.eval_results.map(r=>{
        const dName=(datasets.find(d=>d.id===r.dataset)||{}).name||r.dataset;
        const b=blRow(r.dataset);
        let rawScore=r.score!=null?Number(r.score):null;
        let sc=rawScore!=null&&!Number.isNaN(rawScore)?rawScore:null;
        if(sc!=null&&sc>=0&&sc<=1)sc=sc*100;
        let scoreCell=sc!=null?'<strong>'+sc.toFixed(2)+'</strong>':'—';
        let baseCell='<span class="th-small" style="color:var(--th-muted)">—</span>';
        if(b){
          const vals=Object.values(b.scores);
          const mn=Math.min(...vals),mx=Math.max(...vals);
          if(sc!=null){
            const modelKey=(t.spec.standard_model||t.spec.model||'').toLowerCase().trim();
            const exact=Object.keys(b.scores).find(k=>k.toLowerCase().trim()===modelKey);
            if(exact){
              const gap=sc-b.scores[exact];
              scoreCell+='<div class="th-note" style="font-size:11px;margin-top:2px">同名基线 '+esc(b.scores[exact])+' · 差值 '+(gap>0?'+':'')+gap.toFixed(2)+' 分</div>';
            }else{
              scoreCell+='<div class="th-note" style="font-size:11px;margin-top:2px">暂无同名模型基线</div>';
            }
          }
          const detailRows=Object.entries(b.scores).map(([m,v])=>'<tr><td style="text-align:left;padding:3px 8px;font-size:12px">'+esc(m)+'</td><td style="text-align:right;padding:3px 8px;font-size:12px;font-weight:600;font-variant-numeric:tabular-nums">'+esc(v)+'</td></tr>').join('');
          baseCell='<div style="font-weight:600">'+mn+' ~ '+mx+'</div><details style="margin-top:4px;font-size:11px"><summary style="cursor:pointer;color:var(--th-accent)">'+Object.keys(b.scores).length+' 个模型基线（仅供参考）'+'</summary><table style="margin-top:4px;width:100%"><tbody>'+detailRows+'</tbody></table></details>';
        }
        return '<tr><td>'+esc(dName)+'</td><td style="text-align:center">'+scoreCell+'</td><td style="text-align:center;min-width:120px">'+baseCell+'</td><td style="text-align:center">'+esc(r.num_samples??'—')+'</td><td style="text-align:center">'+esc(r.skipped_count??0)+'</td><td style="text-align:center">'+(r.success?'完成':'<span style="color:#b32a36">失败</span>')+'</td></tr>';
      }).join('')+'</tbody></table></div><p class="th-note">基线来自基线管理数据库，各模型精度可在 ±2-4% 上下浮动；展开可查看各模型基线分数。</p>';
      if(t.status==='succeeded')results+='<div style="margin-top:12px"><button type="button" class="th-link-button" data-import-task="'+t.id+'">将本次结果导入本地实测基线</button></div>';
    }
    else if(t.perf_results.length){
      const reference=t.baseline_label||'历史基线未知';
      const noReference=t.perf_reference?.choice==='none';
      if(t.artifacts.some(a=>/\.(xlsx|html)$/.test(a.path)))results+='<p class="th-note">「报告与日志」中的原始 Excel 和压测附件沿用框架当时的准入表，结论可能与当前 Web 参考不同。</p>';
      const fmtCell=(v,u,dec=2)=>v===undefined||v===null||(typeof v==='number'&&v<0)?'—':typeof v==='number'?(Number.isInteger(v)?v.toLocaleString():v.toFixed(dec))+(u?' '+u:''):String(v);
      const stages=t.perf_results.map(r=>({...r,...r.averages}));
      const overviewRows=stages.map((r,i)=>{
        const tot=r['Total Requests']||0,ok=r['Success Requests']||0;
        const sr=tot>0?Math.round(100*ok/tot):0;
        const adm=r.admission||null,sp=r.stream_percentiles||null;
        let badge='<span class="th-small">'+(noReference?'不比较':'未匹配')+'</span>';
        if(adm?.matched){
          if(adm.pass===true)badge='<span class="th-task-badge" data-status="succeeded">达标</span>';
          else if(adm.pass===false)badge='<span class="th-task-badge" data-status="failed">未达标</span>';
          else badge='<span class="th-task-badge" data-status="queued">待核对</span>';
        }else if(adm&&adm.success_pass===false){
          badge='<span class="th-task-badge" data-status="failed">&lt;100%</span>';
        }
        return '<tr><td style="text-align:left;padding:7px 8px;font-weight:600;color:var(--th-text)">#'+(i+1)+' '+esc(r.bucket||'—')+'</td>'
          +'<td style="text-align:center;padding:7px 8px;font-variant-numeric:tabular-nums">'+esc(r['Concurrency']??'—')+'</td>'
          +'<td style="text-align:center;padding:7px 8px;font-variant-numeric:tabular-nums;color:'+(sr>=99?'#28a745':sr>=90?'#e8a630':'#d64545')+';font-weight:600">'+sr+'% <span class="th-small">('+esc(ok)+'/'+esc(tot)+')</span></td>'
          +'<td style="text-align:right;padding:7px 8px;font-variant-numeric:tabular-nums">'+esc(fmtCell(r['TTFT (ms)'],'',1))+'</td>'
          +'<td style="text-align:right;padding:7px 8px;font-variant-numeric:tabular-nums">'+esc(fmtCell(r['TPOT (ms)'],'',2))+'</td>'
          +'<td style="text-align:right;padding:7px 8px;font-variant-numeric:tabular-nums">'+esc(fmtCell(r['单流 TPS (tok/s)'],'',2))+'</td>'
          +'<td style="text-align:right;padding:7px 8px;font-variant-numeric:tabular-nums">'+esc(fmtCell(r['Output Throughput (tok/s)'],'',1))+'</td>'
          +'<td style="text-align:right;padding:7px 8px;font-variant-numeric:tabular-nums">'+esc(sp?fmtCell(sp['P50 Rate (t/s)'],'',1):'—')+'</td>'
          +'<td style="text-align:right;padding:7px 8px;font-variant-numeric:tabular-nums">'+esc(sp?fmtCell(sp['P95 TTFT (s)'],'',2):'—')+'</td>'
          +'<td style="text-align:center;padding:7px 8px">'+badge+'</td></tr>';
      }).join('');
      results+='<div class="th-table-wrap" style="margin:8px 0 12px;border:1px solid var(--th-line);border-radius:8px;background:var(--th-panel)"><table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr><th style="padding:7px 8px">阶段 / 档位</th><th style="padding:7px 8px;text-align:center">并发</th><th style="padding:7px 8px;text-align:center">成功率</th><th style="padding:7px 8px;text-align:right">平均 TTFT (ms)</th><th style="padding:7px 8px;text-align:right">平均 TPOT (ms)</th><th style="padding:7px 8px;text-align:right">平均单流 TPS (tok/s)</th><th style="padding:7px 8px;text-align:right">输出吞吐 (tok/s)</th><th style="padding:7px 8px;text-align:right">P50 Rate (t/s)</th><th style="padding:7px 8px;text-align:right">P95 TTFT (s)</th><th style="padding:7px 8px;text-align:center">准入</th></tr></thead><tbody>'+overviewRows+'</tbody></table></div>';
      stages.forEach((r,i)=>{
        const get=(k,d)=>r[k]!==undefined?r[k]:d;
        const fmt=(v,u)=>v===undefined||v===null||(typeof v==='number'&&v<0)?'—':typeof v==='number'?(Number.isInteger(v)?v.toLocaleString():v.toFixed(2))+' '+u:String(v);
        const successRate=get('Total Requests',0)>0?Math.round(100*get('Success Requests',0)/get('Total Requests',1)):0;
        const srColor=successRate>=99?'#28a745':successRate>=90?'#e8a630':'#d64545';
        const adm=r.admission||null;
        const sp=r.stream_percentiles||null;
        const stageReference=t.perf_reference?.perf?.[r.bucket+'·并发'+get('Concurrency','?')];
        const bucketLabel=r.bucket?(r.bucket+(!stageReference&&adm?.matched&&adm.band_label?'（'+adm.band_label+'）':'')):'';
        let admBadge='';
        if(adm?.matched){
          if(adm.pass===true)admBadge='<span class="th-task-badge" data-status="succeeded" style="margin-left:8px">准入达标</span>';
          else if(adm.pass===false)admBadge='<span class="th-task-badge" data-status="failed" style="margin-left:8px">未达准入</span>';
          else admBadge='<span class="th-task-badge" data-status="queued" style="margin-left:8px">待核对分位数</span>';
        }else if(adm&&adm.success_pass===false){
          admBadge='<span class="th-task-badge" data-status="failed" style="margin-left:8px">成功率 &lt; 100%</span>';
        }
        results+='<div class="th-panel" style="margin-top:12px"><h3 style="display:flex;align-items:center;flex-wrap:wrap;gap:4px"><span>压测 '+(i+1)+(bucketLabel?' · '+esc(bucketLabel):'')+(get('Concurrency')?' · 并发 '+esc(get('Concurrency')):'')+'</span>'+admBadge+'</h3>';
        results+='<div class="th-monitor-cards" style="margin:12px 0">';
        results+='<div class="th-monitor-card"><div class="th-card-label">成功率</div><div class="th-card-value" style="color:'+srColor+'">'+successRate+'%</div><div class="th-card-label">'+esc(get('Success Requests',0))+' / '+esc(get('Total Requests',0))+'</div></div>';
        results+='<div class="th-monitor-card"><div class="th-card-label">TTFT</div><div class="th-card-value" style="color:var(--th-accent)">'+esc(fmt(get('TTFT (ms)'),'ms'))+'</div><div class="th-card-label">首 Token 延迟（均值）</div></div>';
        results+='<div class="th-monitor-card"><div class="th-card-label">TPOT</div><div class="th-card-value" style="color:var(--th-accent)">'+esc(fmt(get('TPOT (ms)'),'ms'))+'</div><div class="th-card-label">每 Token 延迟（均值）</div></div>';
        results+='<div class="th-monitor-card"><div class="th-card-label">吞吐</div><div class="th-card-value" style="color:var(--th-accent)">'+esc(fmt(get('Output Throughput (tok/s)'),'tok/s'))+'</div><div class="th-card-label">输出吞吐</div></div>';
        results+='</div>';
        if(adm?.matched||sp){
          const ratioPct=Math.round(((adm?.ratio_min)||0.6)*100);
          results+='<div style="margin:10px 0 12px;padding:12px;background:var(--th-bg);border:1px solid var(--th-line);border-radius:8px">';
          if(adm?.matched){
            const kvHit=r['KV Cache Hit Rate (%)'];
            const kvInfo=adm.kv_design_pct!=null?(' · KV 设计命中 '+adm.kv_design_pct+'%'+(kvHit!=null?' / 实测 '+Number(kvHit).toFixed(1)+'%':'')):'';
            const scope=stageReference?'同档位、同并发':adm.model_key+' · 分桶 '+adm.band_label;
            results+='<div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:8px"><strong style="font-size:13px">准入对照（单流分位数）</strong><span class="th-small">'+esc(reference)+' · '+esc(scope)+' · 准入阈值 ≥'+ratioPct+'%'+esc(kvInfo)+'</span></div>';
            if(adm.success_pass===false){
              results+='<p style="margin:0 0 8px;padding:7px 10px;border-radius:6px;background:#fff3f3;color:#9a3030;font-size:12px">压测成功率 '+(adm.success_rate!=null?(adm.success_rate*100).toFixed(2)+'%':'< 100%')+'（原厂规则要求 100% 成功，存在失败请求即判定不达标）。</p>';
            }
            if(adm.metrics&&adm.metrics.length){
              const mRows=adm.metrics.map(m=>{
                const measuredText=m.measured===null||m.measured===undefined?'缺失':(m.unit==='s'?Number(m.measured).toFixed(2)+' s':Number(m.measured).toFixed(1)+' '+m.unit);
                const baseText=m.unit==='s'?Number(m.baseline).toFixed(2)+' s':Number(m.baseline).toFixed(1)+' '+m.unit;
                const pctText=m.ratio===null||m.ratio===undefined?'—':(m.ratio*100).toFixed(1)+'%';
                const statusHtml=m.pass?'<span style="color:#28603b;font-weight:600">达标</span>':'<span style="color:#9a3030;font-weight:600">不达标</span>';
                const dirHint=m.direction==='high'?'越大越好':'越小越好';
                return '<tr><td style="text-align:left;padding:6px 8px;color:var(--th-text)">'+esc(m.name)+' <span class="th-small">（'+dirHint+'）</span></td><td style="text-align:right;padding:6px 8px;font-variant-numeric:tabular-nums;color:var(--th-text);font-weight:600">'+esc(measuredText)+'</td><td style="text-align:right;padding:6px 8px;font-variant-numeric:tabular-nums;color:var(--th-muted)">'+esc(baseText)+'</td><td style="text-align:right;padding:6px 8px;font-variant-numeric:tabular-nums;color:'+(m.pass?'#28603b':'#9a3030')+';font-weight:600">'+esc(pctText)+'</td><td style="text-align:center;padding:6px 8px">'+statusHtml+'</td></tr>';
              }).join('');
              results+='<div class="th-table-wrap"><table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr><th style="padding:6px 8px">指标</th><th style="padding:6px 8px;text-align:right">实测值</th><th style="padding:6px 8px;text-align:right">参考值</th><th style="padding:6px 8px;text-align:right">达标比</th><th style="padding:6px 8px;text-align:center">结论</th></tr></thead><tbody>'+mRows+'</tbody></table></div>';
            }else{
              results+='<p class="th-note" style="margin:0">未找到同目录 benchmark_data.db，暂无法计算 P50/P5 Rate 与 P50/P95 TTFT 单流分位数。</p>';
            }
          }else if(sp){
            results+='<div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:8px"><strong style="font-size:13px">单流分位数</strong><span class="th-small">'+(noReference?'本次不比较':'此阶段未匹配完整参考值，不判定准入')+'</span></div>';
            results+='<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px">'+Object.entries(sp).map(([k,v])=>'<div style="display:flex;justify-content:space-between;padding:6px 10px;background:var(--th-panel);border:1px solid var(--th-line);border-radius:6px;font-size:12px"><span style="color:var(--th-muted)">'+esc(k)+'</span><strong style="font-variant-numeric:tabular-nums">'+esc(typeof v==='number'?v.toFixed(k.includes('TTFT')?2:1):v)+'</strong></div>').join('')+'</div>';
          }
          results+='</div>';
        }
        const groups=[
          {title:'平均值',keys:['TTFT (ms)','TPOT (ms)','单流 TPS (tok/s)','ITL (ms)','Avg Latency (s)','First-Turn TTFT (ms)']},
          {title:'吞吐指标',keys:['Req Throughput (req/s)','Output Throughput (tok/s)','Input Throughput (tok/s)','Total Throughput (tok/s)']},
          {title:'Token 统计',keys:['Avg Input Tokens','Avg Output Tokens','Decoded Tok/Iter','Spec. Accept Rate']},
          {title:'请求统计',keys:['Total Requests','Success Requests','Failed Requests','Concurrency','Request Rate (req/s)','Test Duration (s)','Avg Turns/Request','KV Cache Hit Rate (%)']},
        ];
        results+='<div class="th-monitor-grid" style="margin-top:8px">';
        groups.forEach(g=>{
          const items=g.keys.filter(k=>r[k]!=null);
          if(!items.length)return;
          results+='<div style="padding:12px;background:var(--th-bg);border-radius:8px"><div style="font-size:13px;font-weight:600;margin-bottom:8px">'+g.title+'</div>';
          items.forEach(k=>{
            const v=r[k];const isNegSentinel=typeof v==='number'&&v<0&&k!=='KV Cache Hit Rate (%)';const display=isNegSentinel?'—':typeof v==='number'?(Number.isInteger(v)?v.toLocaleString():v.toFixed(4)):String(v);
            results+='<div style="display:flex;justify-content:space-between;padding:4px 0;font-size:13px;border-bottom:1px solid var(--th-line)"><span style="color:var(--th-muted)">'+esc(k)+'</span><span style="font-variant-numeric:tabular-nums;font-weight:500">'+esc(display)+'</span></div>';
          });
          results+='</div>';
        });
        results+='</div></div>';
      });
      results+='<p class="th-note" style="margin-top:12px">'+(isLive?'压测进行中：每完成一个档位/并发阶段会自动追加到上方总表与详情卡片，无需等待全部结束。':'完整结论和并发梯度可点击上方「导出本任务」或在「报告与日志」查看。')+'</p>';
      if(t.status==='succeeded')results+='<div style="margin-top:12px"><button type="button" class="th-link-button" data-import-task="'+t.id+'">将本次结果导入本地实测基线</button></div>';
    }
    else if(t.spec.mode!=='consistency') results='<p class="th-note">'+(isLive?(t.spec.mode==='perf'?'当前阶段压测进行中，首个阶段完成后将立即在此展示结果，后续每完成一个阶段自动追加。':'任务尚未结束，结果生成后自动显示。'):'尚无结果摘要，请查看运行日志。')+'</p>';
    if(t.baseline_label){
      const url='/api/tasks/'+encodeURIComponent(t.id);
      const link=(t.eval_results.length||t.perf_results.length)?'<a class="th-link-button" target="_blank" rel="noopener" href="'+url+'/report?latest=1">按最新官方基线离线重算</a>':'';
      results='<p class="th-note">'+(t.spec.mode==='perf'?'Web 参考基线':'参考基线')+' · '+esc(t.baseline_label)+'　'+link+'　<a target="_blank" rel="noopener" href="'+url+'/baseline">查看快照和版本信息</a></p>'+results;
    }
    if(t.archive_result){
      const a=t.archive_result;
      results='<p class="th-note">存档「'+esc(a.name)+'」新增 '+a.added+' · 覆盖 '+a.overwritten+' · 跳过 '+a.skipped+' · 无效 '+a.invalid_skipped+'</p>'+results;
    }
    if(t.perf_stages?.length&&(!t.independent||t.status!=='succeeded')){
      const limited=['partial','early_stopped'].includes(t.status);
      const labels={completed:'完成',early_stopped:'早停未运行',incomplete:'请求不足',not_run:'未运行',failed:'失败',running:'未结束'};
      const stages=t.perf_stages.map(r=>{
        const key=r.bucket+'·并发'+r.parallel;
        const select=limited&&r.state==='completed'&&r.success>0?'<input type="checkbox" data-perf-stage value="'+esc(key)+'"> ':'';
        return '<p><label>'+select+esc(key)+' · '+esc(labels[r.state]||r.state)+' · 计划 '+esc(r.planned)+' / 实际 '+esc(r.actual??'—')+' / 成功 '+esc(r.success??'—')+'</label></p>';
      });
      results='<section class="th-panel"><h3>压测阶段</h3>'+stages.join('')+(limited?'<button class="th-link-button" data-partial="1" data-import-task="'+t.id+'">仅导入勾选的已完成阶段</button>':'')+'</section>'+results;
    }
    if(t.spec.mode!=='consistency'||(!isLive&&!t.interface_results)){
      const title={eval:'数据集结果',perf:'性能结果',consistency:'接口一致性测试报告'}[t.spec.mode];
      const livePill=isLive&&t.perf_results.length?'<span class="th-task-badge" data-status="running">实时更新中 · 已完成 '+t.perf_results.length+' 个阶段</span>':'';
      const preview=hasSummary&&!t.independent?'<a class="th-link-button" href="'+reportUrl+'" target="_blank" rel="noopener">预览当前阶段报告</a>':'';
      results='<div class="qa-task-heading"><h3>'+title+livePill+'</h3><div class="rt-actions">'+(isLive?preview:retest.button(t)+assessment.exportMenu(t.id))+'</div></div>'+results;
    }
    if(t.retest_of)results=retest.links(t)+results;
    const existingFrame=q('#interface-report-frame');
    const keepSameFrame=lastResultsMarkup&&t.spec.mode==='consistency'&&!['queued','running'].includes(t.status)&&existingFrame&&existingFrame.dataset.taskId===t.id;
    const resultsKey=t.id+':'+results+(t.measurement?JSON.stringify(t.measurement):'');
    if(!keepSameFrame&&resultsKey!==lastResultsMarkup){
      q('#web-task-results').innerHTML=results;
      const frame=q('#interface-report-frame');
      frame?.addEventListener('load',()=>{
        // Also clear the placeholder when the server returns an error document.
        if(frame===q('#interface-report-frame'))q('#interface-report-loading')?.remove();
      },{once:true});
      const measured=q('#task-measurement');
      if(measured){
        const opts=t.spec.options, provider=opts['provider-name'];
        comparison.single(measured,t.spec.mode,{id:t.id,task_id:t.id,created:t.created,
          provider:provider&&provider!=='unknown'?provider:t.object.name,channel:opts.channel||'',
          model:t.spec.standard_model||t.spec.model,data:t.measurement});
      }
      lastResultsMarkup=resultsKey;
    }
    retest.refreshLinks(t);
    const protocols=t.spec.mode==='consistency'?(t.spec.protocols||[t.spec.protocol]):[t.spec.protocol];
    const view={测试对象:t.object.name,接口基础地址:t.object.url+(t.object.anthropic_url?'（Anthropic：'+t.object.anthropic_url+'）':''),
      请求模型:t.spec.model,接口协议:protocols.map(p=>({openai:'Chat Completions',anthropic:'Messages',responses:'Responses'}[p])).join('、'),
      测试类型:t.spec.mode==='consistency'?'接口一致性':t.spec.mode==='eval'?'效果评测':'性能压测'};
    if(t.spec.mode==='consistency')view.请求地址='见各步骤的请求 URL';
    else if(t.resolved_url)view.最终请求地址=t.resolved_url;
    else view['请求地址（按配置推算）']=protocols.map(p=>requestAddress(t.object,p)).join('、');
    if(t.spec.standard_model)view.标准模型=t.spec.standard_model;
    if(t.spec.target_b?.standard_model)view['平台 B · 标准模型']=t.spec.target_b.standard_model;
    if(t.baseline_label)view.参考基线=t.baseline_label;
    if(t.measurement?.config){
      const config={...t.measurement.config};
      delete config['接口协议'];
      Object.assign(view,config);
    }
    if(t.provenance?.evalscope)view.EvalScope=t.provenance.evalscope;
    if(t.provenance?.rules)view[t.independent?'框架脚本版本':'判定规则']=t.provenance.rules;
    if(t.spec.mode==='consistency')view.接口用例=t.spec.case_ids.join('、');
    if(t.target_b){view['平台 B · 测试对象']=t.target_b.name;view['平台 B · 接口地址']=t.target_b.url+(t.target_b.anthropic_url?'（Anthropic：'+t.target_b.anthropic_url+'）':'');view['平台 B · 模型名称']=t.spec.target_b.model;view['平台 B · 供应商名称']=t.spec.target_b.provider_name;if(t.spec.target_b.channel)view['平台 B · 指定渠道']=t.spec.target_b.channel;}
    if(t.spec.mode==='eval')view.数据集=t.spec.datasets.map(id=>datasets.find(d=>d.id===id)?.name||id).join('、');
    const labels={'perf-command':'执行方式',bucket:'输入长度',number:'请求数',parallel:'并发数',buckets:'输入长度列表',ladder:'并发梯度',cooldown:'档间冷却（秒）',success:'成功率早停阈值（%）',warmup:'预热请求数','warmup-max-tokens':'预热 max_tokens','admission-model':'准入判定模型','admission-ratio':'分桶准入比例',tokenizer:'Tokenizer',limit:'每数据集题数上限',repeats:'重复次数',batch:'同时评测题数','provider-name':'供应商名称',channel:'指定渠道',timeout:'单请求超时（秒）','judge-model':'裁判模型','judge-url':'裁判基础地址',sandbox:'Sandbox 配置',operation:'接口测试操作',profile:'厂商测试套件',reference:'参考基准','output-tokens':'输出 Token 上限','archive-id':'写入目标存档 ID','archive-name':'新建存档名称','archive-tag':'存档标签','archive-notes':'存档备注','skip-existing':'跳过已有有效存档','sync-archive-id':'同步写入存档 ID','sync-archive-name':'同步新建存档名称','sync-archive-tag':'同步存档标签'};
    if(t.retest_scenes)view.复测场景=t.retest_scenes.map(s=>s.bucket.toUpperCase()+' × 并发 '+s.parallel+' · '+s.number+' 请求').join('、');
    for(const [key,value] of Object.entries(t.spec.options)){
      if(t.spec.mode==='eval'&&t.measurement?.config&&evalAdvanced.known(key))continue;
      if(t.retest_scenes&&(['buckets','ladder','bucket','number','parallel'].includes(key)||key.startsWith('n-')))continue;
      if(key==='channel'&&!value || key==='admission-model'&&value===t.spec.standard_model)continue;
      if(t.independent&&['warmup','tokenizer','warmup-max-tokens','success','cooldown','limit','timeout','repeats','batch','judge-model'].includes(key))continue;
      view[labels[key]||(key.startsWith('n-')?key.slice(2)+' 档请求数':key)]=value;
    }
    q('#web-task-config').innerHTML='<h3>当次配置</h3><dl class="th-fields th-space">'+Object.entries(view).map(([label,value])=>'<div><dt class="th-small">'+esc(label)+'</dt><dd style="margin:5px 0 0">'+esc(value)+'</dd></div>').join('')+'</dl><p class="th-note">未填写的参数沿用框架默认值。此处记录运行时的配置，之后修改测试对象不会更改历史记录。</p><p class="th-note">框架版本：'+esc(t.framework_commit)+'</p>';
    const files=[];
    if(hasSummary&&!isLive)files.push('<p class="th-note"><a href="'+reportUrl+'" target="_blank" rel="noopener">预览本次测试报告</a></p>');
    if(t.spec.mode==='perf'&&t.independent&&t.artifacts.length)files.push('<p class="th-note">原始压测附件可能包含框架自带的参考表。</p>');
    else if(t.spec.mode==='perf'&&t.artifacts.length)files.push('<p class="th-note">压测附件保留生成时的框架准入表。当前 Web 参考为「'+esc(t.baseline_label||'历史基线未知')+'」，详见测试结果。</p>');
    for(const a of t.artifacts){
      const u='/api/tasks/'+encodeURIComponent(t.id)+'/artifacts/'+a.path.split('/').map(encodeURIComponent).join('/');
      const label=t.spec.mode==='perf'&&a.path.endsWith('.xlsx')?'原始 Excel · ':'';
      const download=a.path.endsWith('.html')?' · <a href="'+u+'?download=1" download>下载 HTML</a>':'';
      files.push('<p class="th-note"><a target="_blank" rel="noopener noreferrer" href="'+u+'">'+label+esc(a.path)+'</a> · '+Math.ceil(a.size/1024)+' KB'+download+'</p>');
    }
    q('#web-artifacts').innerHTML=files.join('')||'<p class="th-note">报告尚未生成。</p>';
  }
  let lastResultsMarkup='';
  function displayedTask(){
    return state.stage===4 && currentTask?.id===state.taskId ? currentTask : null;
  }
  function clearTaskView(){
    taskView=null;
    currentTask=null;
    state.taskId='';
    lastResultsMarkup='';
    retest.dismiss();
    for(const name of ['actions','meta','error','progress','results','config'])q('#web-task-'+name).replaceChildren();
    q('#web-artifacts').replaceChildren();
    q('#copy-task-link').hidden=true;
    for(const name of ['error','progress','results','config','reports'])q('#web-task-'+name).hidden=true;
    qa('[data-task-tab]').forEach(b=>{b.disabled=true;b.hidden=false;b.setAttribute('aria-pressed','false');});
    const log=q('#web-task-log');
    delete log.dataset.lastLog;
    log.textContent='正在加载运行日志…';
    log.scrollTop=0;
  }
  function leaveCancelledTask(id){
    if(state.taskId!==id)return;
    if(state.stage===4){
      state.stage=3;
      renderStages({replace:true});
      q('[data-history-view="tasks"]').click();
    }
  }
  async function cancelQueued(id){
    const result=await api('/tasks/'+id+'/cancel','POST');
    leaveCancelledTask(id);
    // A list request started before cancellation may still contain the removed task.
    if(tasksRequest)await tasksRequest;
    await loadTasks();
    feedback(result.restored?'已取消续跑，原中断记录已保留':'已取消排队');
  }
  async function viewTask(id,caseId='',parentAssessment){
    clearTaskView();
    state.reportCase=caseId;
    state.taskId=id;state.stage=4;
    taskView={id,assessment:parentAssessment};
    renderStages();q('#web-task-title').textContent='正在加载任务…';
    // A long history can leave the document scrolled past the new report overview.
    if(!caseId)q('#qa-return').scrollIntoView({block:'nearest'});
    const view=taskView;
    await refreshTask();
    return view===taskView && displayedTask();
  }
  async function refreshTaskLog(view,task){
    const live=taskQueue.active(task);
    if(view.logRequest && live)return;
    // A terminal log supersedes any outstanding partial response.
    const request=view.logRequest={};
    const el=q('#web-task-log');
    try{
      const log=await api('/tasks/'+task.id+'/logs');
      if(view!==taskView || view.logRequest!==request)return;
      renderLogView(el,log.text||'等待运行日志…',live);
      view.logFailed=false;
    }catch(error){
      if(view!==taskView || view.logRequest!==request)return;
      view.logFailed=true;
      if(!el.dataset.lastLog)el.textContent='运行日志暂时无法加载，请重新打开「报告与日志」重试。';
    }finally{
      if(view.logRequest===request)view.logRequest=null;
    }
  }
  let initialTask;
  async function refreshTask(){
    // Each opening has its own identity, including an A → B → A round trip.
    const view=taskView;
    if(!view || view.loading || state.stage!==4)return;
    const id=view.id;
    if(currentTask && !taskQueue.active(currentTask)){
      const latest=tasks.find(t=>t.id===id);
      if(latest?.status===currentTask.status && latest.finished===currentTask.finished &&
        JSON.stringify(latest.archive_classification)===JSON.stringify(currentTask.archive_classification))return;
    }
    view.loading=true;
    try{
      const early=initialTask;
      initialTask=null;
      const task=await (early?.id===id ? early.request : api('/tasks/'+id));
      if(view!==taskView || state.stage!==4)return;
      if(task.id!==id)throw new Error('任务编号发生变化，请重新打开报告。');
      const prevStatus=currentTask?.status;
      currentTask=task;
      if(prevStatus&&['queued','running'].includes(prevStatus)&&!['queued','running'].includes(task.status)&&task.spec.mode==='consistency'){
        interfaceUI.loadArchives().catch(()=>{});
      }
      state.historyTab=task.spec.mode==='consistency'?'consistency':task.spec.mode==='perf'?'perf':'eval';
      renderTask();
      refreshTaskLog(view,task);
    }catch(err){
      if(view!==taskView || state.stage!==4)return;
      if(err.status!==404)throw err;
      leaveCancelledTask(id);
      await loadTasks();
      feedback('任务已移除','warning');
    }finally{
      view.loading=false;
    }
  }
  root.addEventListener('click',async e=>{
    const b=e.target.closest('button');if(!b||b.disabled)return;q('#web-error').hidden=true;
    try{
      if(b.id==='web-logout'){await withButton(b,'正在退出…',async()=>{await api('/auth/logout','POST');leaveSession();});return;}
      if(b.id==='copy-task-link'){await copyTaskLink();return;}
      if(b.id==='web-back-to-top'){window.scrollTo({top:0,behavior:'smooth'});return;}
      if(b.id==='th-save-connection'){await withButton(b,'保存中…',saveConnection);return;}
      if(b.id==='th-new-object'){returnToTest=true;editConnection('');state.stage=1;render();return;}
      if(b.dataset.configureObject){
        state.replay=null;state.connectionId=b.dataset.configureObject;state.stage=2;
        targetUI.a.restore({reset:true});targetUI.b.restore({reset:true});
        if(state.mode==='consistency'&&interfaceUI.operation()==='offline_compare')q('[data-interface-op="direct"]').click();
        render();save();invalidateChecks();return;
      }
      if(b.dataset.editObject){returnToTest=false;editConnection(b.dataset.editObject);q('#th-connection-name').focus();return;}
      if(b.id==='th-cancel-edit'){editConnection('');return;}
      if(b.dataset.deleteObject){await deleteConnection(b.dataset.deleteObject);return;}
      if(b.id==='web-start'){await startTask();return;}
      if(b.dataset.liveTask){state.taskTab='results';await viewTask(b.dataset.liveTask);return;}
      if(b.id==='web-check-connection'){await withButton(b,'检查中…',checkConnection);return;}
      if(b.id==='web-check-judge-connection'){await withButton(b,'检查中…',checkJudgeConnection);return;}
      for(const scope of ['environment','data']){
        if(b.id==='web-check-'+scope){await runEnvironment(false,scope);return;}
        if(b.id==='web-prepare-'+scope){await runEnvironment(true,scope);return;}
        if(b.id==='web-stop-'+scope){await stopEnvironment();return;}
        if(b.id==='web-clean-'+scope){await withButton(b,'正在计算清理范围…',()=>previewCleanup(scope));return;}
      }
      if(b.id==='web-confirm-cleanup'){await cleanEnvironment();return;}
      if(b.id==='web-cancel-cleanup'){cleanupPlan=null;q('#web-cleanup-confirm').hidden=true;return;}
      if(b.id==='web-toggle-datasets'){const allSelected=selected().length===datasets.length;state.all=false;state.datasets=allSelected?[]:datasets.map(d=>d.id);renderDatasets();update();save();invalidateChecks();return;}
      if(b.dataset.bucketPreset){q('#th-buckets').value=b.dataset.bucketPreset;update();save();invalidateChecks();return;}
      if(b.dataset.bucketToggle){
        const tok=b.dataset.bucketToggle;
        const curRaw=q('#th-buckets').value.trim();
        const cur=curRaw?parseBuckets(curRaw).filter(s=>buckets.includes(s)):['1k','9k','16k','32k','64k','128k','200k','512k'];
        const set=new Set(cur);
        if(set.has(tok)){if(set.size>1)set.delete(tok);}else{set.add(tok);}
        q('#th-buckets').value=buckets.filter(x=>set.has(x)).join(' ');
        update();save();invalidateChecks();return;
      }
      if(b.id==='web-arc-from-task'){await withButton(b,'加载中…',openArchiveTaskPicker);return;}
      if(b.id==='web-arc-cancel'){q('#web-arc-history').close();return;}
      if(b.dataset.viewTask||b.id==='web-arc-transfer'){
        const transfer=b.id==='web-arc-transfer';
        const id=transfer?q('#web-arc-task').value:b.dataset.viewTask;
        if(transfer)q('#web-arc-history').close();
        state.taskTab='results';
        if(b.closest('.rt-comparison,.rt-records'))assessment.followRelated(id);
        const opened=await viewTask(id);
        if(transfer&&opened)interfaceUI.openTaskSave(opened);
        return;
      }
      if(b.dataset.evalscopeVersion){
        if(environmentBusy||starting||hasActiveTasks())throw new Error('请等待当前测试或环境操作完成');
        const version=b.dataset.evalscopeVersion;
        if(confirm('确认将评测环境切换为 EvalScope '+version+'？此操作会安装依赖，并使环境和数据检查结果失效。')){
          await withButton(b,'准备版本中…',()=>runEnvironment(true,'environment',false,version));
        }
        return;
      }
      if(b.dataset.skipItem){await api('/environment/stop-item','POST',{item_id:b.dataset.skipItem});return;}
      if(b.closest('[data-stage-panel="4"]')){
        const target=b.dataset.cancelTask||b.dataset.stopTask||b.dataset.pauseTask||b.dataset.resumeTask||b.dataset.continueTask||b.dataset.retryFailed||b.dataset.importTask;
        if(target && target!==displayedTask()?.id)return;
      }
      if(b.dataset.replayTask){await withButton(b,'载入中…',()=>replayTask(b.dataset.replayTask));return;}
      if(b.dataset.deleteTask){await deleteTask(b.dataset.deleteTask);return;}
      if(b.dataset.cancelTask){await withButton(b,'取消中…',()=>cancelQueued(b.dataset.cancelTask));return;}
      if(b.dataset.stopTask){if(confirm('确定终止此任务？'))await withButton(b,'终止中…',async()=>{await api('/tasks/'+b.dataset.stopTask+'/stop','POST');await loadTasks();feedback('已请求终止任务','warning');});return;}
      if(b.dataset.pauseTask){await withButton(b,'暂停中…',async()=>{await api('/tasks/'+b.dataset.pauseTask+'/pause','POST');await loadTasks();feedback('任务已暂停');});return;}
      if(b.dataset.resumeTask){await withButton(b,'恢复中…',async()=>{await api('/tasks/'+b.dataset.resumeTask+'/resume','POST');await loadTasks();feedback('任务已恢复');});return;}
      if(b.dataset.continueTask){await withButton(b,'检查并续跑…',async()=>{const detail=await api('/tasks/'+b.dataset.continueTask);await ensureEvalReadyForTask(detail);await api('/tasks/'+b.dataset.continueTask+'/continue','POST');await loadTasks();state.taskTab='results';await viewTask(b.dataset.continueTask);feedback('已提交续跑任务');});return;}
      if(b.dataset.retryFailed){await withButton(b,'检查并创建…',async()=>{const detail=await api('/tasks/'+b.dataset.retryFailed);const failedDs=[...new Set((detail.eval_results||[]).filter(r=>(r.skipped_count||0)>0&&r.dataset).map(r=>r.dataset))];if(failedDs.length)await ensureEvalReadyForTask(detail,failedDs);const created=await api('/tasks/'+b.dataset.retryFailed+'/retry-failed','POST');await loadTasks();if(created?.id){state.taskTab='results';await viewTask(created.id);}feedback('已创建补跑任务，将只重跑失败样本，已成功的直接复用');});return;}
      if(b.dataset.importTask){references.importTask(b);return;}
      if(b.dataset.blTab){switchBaselineTab(b.dataset.blTab);navigation.record();return;}
      if(b.dataset.taskTab){
        if(!displayedTask())return;
        state.taskTab=b.dataset.taskTab;renderTask();navigation.record();
        if(state.taskTab==='reports'){
          if(taskView.logFailed&&!taskView.logRequest)refreshTaskLog(taskView,currentTask);
          if(taskQueue.active(currentTask)){const logEl=q('#web-task-log');logEl.scrollTop=logEl.scrollHeight;}
        }
        return;
      }
      if(b.dataset.historyTab){state.historyTab=b.dataset.historyTab;renderHistory();navigation.record();return;}
      if(b.id==='qa-return'&&taskView?.assessment&&assessment.historyRoute().sub!=='assessment'){
        // After a reload the parent assessment no longer has a mounted view.
        const filters=taskView.assessment;
        state.stage=3;
        render();
        await assessment.restoreHistory({sub:'assessment',filters});
        if(state.stage===3)navigation.record({replace:true});
        return;
      }
      if(b.dataset.stage){
        state.stage=Number(b.dataset.stage);
        returnToTest=false;
        if(state.stage===2)render();
        else renderStages();
        if(state.stage===3)await loadTasks(true);
        if(state.stage===5)refreshSystemStats(true);
        if(state.stage===6)switchBaselineTab(currentBlTab);
        return;
      }
      if(b.dataset.mode){state.mode=b.dataset.mode;render();save();invalidateChecks();}
    }catch(error){showError(error);}
  });
  root.addEventListener('change',e=>{const el=e.target;
    // Comparison controls can be replaced by their own change handler before
    // bubbling here. Their event path still identifies the original panel.
    if(e.composedPath().some(n=>['3','7'].includes(n.dataset?.stagePanel)))return;
    if(el.closest('[data-stage-panel="6"], #task-save-archive-panel, #reference-import, #pf-dialog'))return;
    if(el.id==='th-all-datasets'){state.all=el.checked;renderDatasets();}
    if(el.dataset.dataset){state.datasets=el.checked?[...new Set([...state.datasets,el.dataset.dataset])]:state.datasets.filter(id=>id!==el.dataset.dataset);updateDatasetSelection();}
    update();save();invalidateChecks();
  });
  root.addEventListener('input',e=>{
    if(e.target.id==='web-history-search'){renderHistory();navigation.record({replace:true});return;}
    if(fields.includes(e.target.id)||e.target.id==='web-judge-key'){update();invalidateChecks();}
    else if(e.target.closest('#eval-advanced'))evalAdvanced.update();
  });
  function onBaselineNavigate(options){
    if(state.stage===6)navigation.record(options);
  }
  function pageSnapshot(){
    const search=q('#web-history-search').value;
    switch(state.stage){
      case 1:return {path:'objects'};
      case 2:return {path:'config/'+state.mode+(state.mode==='consistency'?'/'+interfaceUI.operation():'')};
      case 3:{
        const {sub,filters}=assessment.historyRoute();
        return {path:'history/'+sub+(sub==='tasks'?'/'+state.historyTab:''),search,filters};
      }
      case 4:return {path:'tasks/'+state.taskId+'/'+state.taskTab,search,caseId:state.reportCase,
        comparisonId:comparison.navigationId(),parentAssessment:taskView?.assessment};
      case 5:return {path:'monitor'};
      case 6:{
        const {sub,filters}=(currentBlTab==='interface'?interfaceUI:references).baselineRoute()||{};
        return {path:'baselines/'+currentBlTab+(sub?'/'+sub:''),filters};
      }
      case 7:return {path:'history/compare/'+state.historyTab,search,comparisonId:comparison.navigationId(),
        origin:comparison.origin(),originTab:state.taskTab};
    }
  }
  async function restorePage(route,entry,current){
    returnToTest=false;
    closeDropdowns();
    for(const dialog of qa('dialog[open]')){
      if(dialog===deleteDialog&&submitDelete.disabled)continue;
      dialog.close('cancel');
    }
    if([3,4,7].includes(route.stage))q('#web-history-search').value=entry.search||'';
    if(route.stage===7){
      if(comparison.restoreNavigation(entry.comparisonId))return;
      // A fresh document has no temporary comparison. Resume its source.
      route=entry.origin?{stage:4,id:entry.origin,tab:entry.originTab}:
        {stage:3,sub:'tasks',mode:route.mode};
    }
    if(route.stage===4){
      state.taskTab=route.tab||'results';
      if(entry.comparisonId)comparison.restoreInspection(entry.comparisonId,route.id);
      if(displayedTask()?.id===route.id&&state.reportCase===(entry.caseId||'')){
        renderTask();
      }else await viewTask(route.id,entry.caseId,entry.parentAssessment);
      return;
    }
    state.stage=route.stage;
    if(route.stage===2){
      if(route.mode)state.mode=route.mode;
      if(route.operation&&route.operation!==interfaceUI.operation())interfaceUI.restoreOperation(route.operation);
    }
    if(route.stage===3&&route.mode)state.historyTab=route.mode;
    if(route.stage===2)render();
    else renderStages();
    if(route.stage===2){
      invalidateChecks();
    }else if(route.stage===3){
      await assessment.restoreHistory({sub:route.sub,filters:entry.filters});
    }else if(route.stage===5){
      refreshSystemStats(true);
    }else if(route.stage===6){
      await switchBaselineTab(route.tab, {initial:root.hasAttribute('aria-busy')});
      if(!current()||state.stage!==6||currentBlTab!==route.tab)return;
      const panel=route.tab==='interface'?interfaceUI:references;
      await panel.restoreBaseline({sub:route.sub,filters:entry.filters});
    }
  }
  async function copyTaskLink(){
    if(!displayedTask())return;
    const url=location.origin+location.pathname+'#/'+pageSnapshot().path;
    try{await navigator.clipboard.writeText(url);}
    catch{
      // HTTP deployments may not expose the asynchronous clipboard API.
      const field=document.createElement('input');
      field.value=url;field.readOnly=true;field.style.position='fixed';
      document.body.append(field);field.select();
      let copied=false;
      try{copied=document.execCommand('copy');}catch{}
      field.remove();
      q('#copy-task-link').focus({preventScroll:true});
      if(!copied){window.prompt('请复制当前报告链接',url);return;}
    }
    feedback('已复制报告链接，打开时需登录');
  }
  window.addEventListener('pagehide',()=>{
    if(initialized&&state.stage===2&&!leavingSession)save(true);
  });
  async function init(){
    const loading=q('#route-loading');
    const showPage=()=>{
      if(loading.hidden)return;
      showStage();
      loading.hidden=true;
      q('.th-stages').inert=false;
      root.removeAttribute('aria-busy');
    };
    try{
      let saved=null;
      try{saved=JSON.parse(sessionStorage.getItem('tvv-replay-form')||sessionStorage.getItem('tvv-tab-form')||localStorage.getItem('tvv-test-form')||'null');}catch{}
      if(saved?.replayId){
        try{
          const source=await api('/tasks/'+encodeURIComponent(saved.replayId));
          if(!source.object||source.id!==saved.replayId)throw new Error('无法读取原任务快照');
          state.replay=source;
        }catch(error){
          saved=null;
          try{sessionStorage.removeItem('tvv-replay-form');}catch{}
          showError(new Error('无法恢复重放草稿，请重新选择测试对象或从历史任务重放。'+error.message));
        }
      }
      if(saved){state.mode=['consistency','eval','perf'].includes(saved.mode)?saved.mode:'consistency';state.datasets=Array.isArray(saved.datasets)?saved.datasets:[];state.all=!!saved.all;state.connectionId=saved.connectionId||'';for(const id of fields)if(typeof saved.fields?.[id]==='string')q('#'+id).value=saved.fields[id];}
      if(saved?.mode==='perf'&&!q('#th-standard-model').value)q('#th-standard-model').value=saved.fields?.['th-admission-model']||'';
      if(state.mode==='perf'&&(state.replay||saved?.fields?.['th-tokenizer']))lastModel=tokenizerKey();
      syncAllDropdowns();
      render();
      const route=navigation.initialRoute();
      if(route?.stage===4){
        const request=api('/tasks/'+route.id);
        request.catch(()=>{}); // refreshTask handles errors if this route is still current.
        initialTask={id:route.id,request};
      }
      // Fetch independent resources together, but restore the target selection only
      // after interface defaults, archive choices and any replay are in place.
      const [meta,objects,targets,job]=await Promise.all([
        api('/meta'),api('/objects'),api('/targets'),api('/environment'),
        interfaceUI.load(saved?.interface?{...saved.interface,protocol:saved.interface.protocol||saved.fields?.['th-protocol']}:undefined),
        loadTasks()
      ]);
      if(state.replay?.spec.mode==='consistency')interfaceUI.replay(state.replay,saved.interface);
      evalscopePolicy=meta.evalscope_policy||'1.9.0';renderEnginePolicy();
      for(const [id,value] of meta.judge_defaults?[['th-judge-model',meta.judge_defaults.model],['th-judge-url',meta.judge_defaults.url]]:[]){
        q('#'+id).placeholder='框架默认：'+value;
        q('#'+id).parentElement.querySelector('.th-default').textContent='未配置时默认：'+value+'。';
      }
      if(meta.datasets&&Object.keys(meta.datasets).length){
        const fallbackById=Object.fromEntries(datasets.map(d=>[d.id,d]));
        datasets.length=0;
        for(const [id,cfg] of Object.entries(meta.datasets)){
          const fb=fallbackById[id]||{};
          datasets.push({id,name:fb.name||cfg.label||id,repeats:cfg.default_repeats??fb.repeats??1,batch:cfg.default_eval_batch_size??fb.batch??10,judge:fb.judge||['hle','simple_qa'].includes(id),docker:Boolean(cfg.requires_docker||fb.docker),sandbox:Boolean(cfg.requires_sandbox||fb.sandbox),swebench:Boolean(cfg.requires_swebench||fb.swebench),enclave:Boolean(cfg.requires_ms_enclave||fb.enclave),multimodal:cfg.multimodal||fb.multimodal,min_evalscope:fb.min_evalscope});
        }
        if(Array.isArray(meta.all_excluded)){excluded.length=0;excluded.push(...meta.all_excluded);}
        evalAdvanced.mount(meta.eval_options,datasets,saved?.evalAdvanced);
        renderDatasets();update();
      }
      if(!meta.engine.ready){q('#web-status').textContent='页面已就绪。可在下方分别检查、准备运行环境和数据。';q('#web-status').hidden=false;}
      await loadObjects(false,{objects,targets});
      environmentJob=job;
      initialized=true;
      render();
      const firstPage=navigation.start();
      initialTask=null;
      showPage();
      await firstPage;
      refreshSystemStats();
      if(environmentJob&&environmentJob.status==='running'){
        environmentBusy=true;environmentScope=environmentJob.scope||'environment';environmentAction=environmentJob.action||'check';
        renderEnvironment();
        followEnvironment(environmentJob).catch(showError).finally(()=>{environmentBusy=false;environmentButtons();});
      }else{
        renderEnvironment();
      }
    }catch(error){showError(error);}
    finally{showPage();}
  }
  setInterval(()=>{if(document.hidden||leavingSession||!initialized)return;loadTasks(true).catch(showError);if(state.stage===4)refreshTask().catch(showError);if(!environmentBusy&&environmentJob?.status==='running')api('/environment').then(job=>{environmentJob=job;renderEnvironment();}).catch(showError);},2000);

  let currentBlTab='interface';
  function switchBaselineTab(tab,{initial=false}={}){
    currentBlTab=tab;
    qa('[data-bl-tab]').forEach(t=>t.setAttribute('aria-pressed',String(t.dataset.blTab===currentBlTab)));
    q('#web-bl-eval-panel').hidden=currentBlTab!=='eval';
    q('#web-bl-perf-panel').hidden=currentBlTab!=='perf';
    q('#web-bl-interface-panel').hidden=currentBlTab!=='interface';
    const loading=references.show(tab);
    return tab==='interface'&&!initial?interfaceUI.loadArchives():loading;
  }
  let sysStats=null;
  let _prevNet={},_prevNetTime=0;
  const CHART_SECONDS=180, SAMPLE_GAP=4;
  const _history={time:[],cpu:[],mem:[],netRx:[],netTx:[]};

  function drawChart(canvasId,series,maxY,labels){
    const canvas=q('#'+canvasId);if(!canvas)return;
    const dpr=window.devicePixelRatio||1;
    const rect=canvas.getBoundingClientRect();
    canvas.width=rect.width*dpr;canvas.height=rect.height*dpr;
    const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);
    const w=rect.width,h=rect.height;
    const pad={top:10,right:12,bottom:24,left:46};
    const cw=w-pad.left-pad.right,ch=h-pad.top-pad.bottom;
    function _resolveCSSColor(varExpr,fb){const el=document.createElement('div');el.style.cssText='background-color:var('+varExpr+','+fb+');position:absolute;visibility:hidden';root.appendChild(el);const c=getComputedStyle(el).backgroundColor;el.remove();return c;}
    const panelBg=_resolveCSSColor('--th-panel','#fff');
    const lineBg=_resolveCSSColor('--th-line','#dfe5ec');
    const mutedColor=_resolveCSSColor('--th-muted','#637183');
    ctx.clearRect(0,0,w,h);
    ctx.fillStyle=panelBg;ctx.fillRect(0,0,w,h);
    ctx.font='10px -apple-system,BlinkMacSystemFont,sans-serif';
    ctx.textBaseline='middle';
    for(let i=0;i<=4;i++){
      const y=pad.top+ch*(1-i/4);
      ctx.strokeStyle=lineBg;ctx.lineWidth=0.6;
      ctx.beginPath();ctx.moveTo(pad.left,y);ctx.lineTo(pad.left+cw,y);ctx.stroke();
      ctx.fillStyle=mutedColor;ctx.textAlign='right';
      const lbl=labels?labels(maxY*i/4):Math.round(maxY*i/4)+'%';
      ctx.fillText(lbl,pad.left-6,y);
    }
    ctx.strokeStyle=lineBg;ctx.lineWidth=0.8;
    ctx.beginPath();ctx.moveTo(pad.left,pad.top);ctx.lineTo(pad.left,pad.top+ch);ctx.lineTo(pad.left+cw,pad.top+ch);ctx.stroke();
    ctx.fillStyle=mutedColor;ctx.textAlign='left';ctx.textBaseline='top';
    ctx.fillText(CHART_SECONDS/60+' 分钟前',pad.left,pad.top+ch+6);
    ctx.textAlign='right';ctx.fillText('最新采样',pad.left+cw,pad.top+ch+6);
    ctx.textAlign='center';ctx.fillText(CHART_SECONDS/2+' 秒前',pad.left+cw/2,pad.top+ch+6);
    const colors=['#4c8bf5','#f5a623','#34c759','#ff3b30'];
    const fills=['rgba(76,139,245,0.12)','rgba(245,166,35,0.10)','rgba(52,199,89,0.10)','rgba(255,59,48,0.10)'];
    const times=_history.time, end=times.at(-1);
    series.forEach((data,si)=>{
      ctx.strokeStyle=colors[si%colors.length];ctx.lineWidth=2;ctx.lineJoin='round';ctx.lineCap='round';
      let firstX;
      data.forEach((v,i)=>{
        if(v==null)return;
        const x=pad.left+cw*(1-(end-times[i])/CHART_SECONDS);
        const y=pad.top+ch*(1-Math.min(v,maxY)/maxY);
        if(firstX===undefined){ctx.beginPath();ctx.moveTo(x,y);firstX=x;}
        ctx.lineTo(x,y);
        if(data[i+1]!=null && times[i+1]-times[i]<=SAMPLE_GAP)return;
        ctx.stroke();
        ctx.lineTo(x,pad.top+ch);ctx.lineTo(firstX,pad.top+ch);ctx.closePath();
        ctx.fillStyle=fills[si%fills.length];ctx.fill();
        firstX=undefined;
      });
    });
  }

  function formatBytes(b){if(!b&&b!==0)return '—';if(b>=1073741824)return (b/1073741824).toFixed(1)+'G';if(b>=1048576)return (b/1048576).toFixed(0)+'M';return (b/1024).toFixed(0)+'K';}
  function formatDuration(s){const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);return (d?d+'天 ':'')+(h?h+'小时 ':'')+(m?m+'分钟':'<1分钟');}
  function fmtRate(v){return v==null?'—':v>=1048576?(v/1048576).toFixed(1)+' MB/s':v>=1024?(v/1024).toFixed(0)+' KB/s':'0 KB/s';}
  function meterHTML(value,max,label){
    const pct=max?Math.round(100*value/max):0;
    const warn=pct>=70&&pct<90?'data-warn':'';const danger=pct>=90?'data-danger':'';
    return '<div class="th-meter" '+warn+danger+'><progress max="'+max+'" value="'+value+'"></progress><div class="th-meter-label"><span>'+esc(label)+'</span><span>'+formatBytes(value)+' / '+formatBytes(max)+' ('+pct+'%)</span></div></div>';
  }
  function renderSystemBar(){
    if(!sysStats)return;
    const cpu=sysStats.cpu,mem=sysStats.memory,disks=sysStats.disk||[];
    q('#web-sys-cpu').textContent='CPU '+cpu.total_percent+'%';
    q('#web-sys-mem').textContent='内存 '+formatBytes(mem.used)+'/'+formatBytes(mem.total);
    q('#web-sys-disk').textContent=disks.length?'磁盘 '+disks.map(d=>d.mount+' '+formatBytes(d.used)+'/'+formatBytes(d.total)).join(' · '):'磁盘 —';
  }
  function renderSystemPanel(){
    if(!sysStats||state.stage!==5)return;
    const s=sysStats,sys=s.system,cpu=s.cpu,mem=s.memory,disk=s.disk||[];
    // The server can return a cached sample. Do not invent another point or
    // compute a rate across time spent away from the monitor.
    if(!Number.isFinite(s.timestamp)||s.timestamp<=_prevNetTime)return;
    const dt=s.timestamp-_prevNetTime;
    const ifaces=s.network?.interfaces||[];
    const rates=ifaces.map(n=>{
      const prev=dt<=SAMPLE_GAP && _prevNet[n.name];
      const rate=key=>prev?Math.max(0,(n[key]-prev[key])/dt):null;
      return {name:n.name,rx:rate('rx_bytes'),tx:rate('tx_bytes')};
    });
    const totalRate=key=>rates.some(n=>n[key]!=null)?rates.reduce((sum,n)=>sum+(n[key]??0),0):null;
    const rxRate=totalRate('rx'),txRate=totalRate('tx');
    const memPct=mem.total>0?Math.round(100*mem.used/mem.total):0;
    const sample={time:s.timestamp,cpu:cpu.total_percent,mem:memPct,netRx:rxRate,netTx:txRate};
    for(const key in sample)_history[key].push(sample[key]);
    while(_history.time[0]<s.timestamp-CHART_SECONDS)for(const values of Object.values(_history))values.shift();
    q('#web-sys-info').textContent=sys.os+' · '+sys.arch+' · '+cpu.count+' 核 · '+sys.hostname+' · 运行 '+formatDuration(s.uptime)+' · 负载 '+s.load['1m']+'/'+s.load['5m']+'/'+s.load['15m'];
    const worstDisk=disk.reduce((a,b)=>((b.total>0?b.used/b.total:0)>(a.total>0?a.used/a.total:0)?b:a),disk[0]);
    const diskPct=worstDisk&&worstDisk.total>0?Math.round(100*worstDisk.used/worstDisk.total):0;
    q('#web-sys-cards').innerHTML=[
      {label:'CPU',value:cpu.total_percent+'%',color:cpu.total_percent>=90?'#d64545':cpu.total_percent>=70?'#e8a630':'#28a745'},
      {label:'内存',value:memPct+'%',sub:formatBytes(mem.used)+' / '+formatBytes(mem.total),color:memPct>=90?'#d64545':memPct>=70?'#e8a630':'#28a745'},
      {label:'磁盘',value:diskPct+'%',sub:disk.length?disk.map(d=>esc(d.mount)+' '+formatBytes(d.used)+'/'+formatBytes(d.total)).join(' · '):'—',color:diskPct>=90?'#d64545':diskPct>=70?'#e8a630':'#28a745'},
      {label:'网络',value:'↓'+fmtRate(rxRate),sub:'↑'+fmtRate(txRate),color:'#2b5ad7'},
    ].map(c=>'<div class="th-monitor-card"><div class="th-card-label">'+c.label+'</div><div class="th-card-value" style="color:'+c.color+'">'+c.value+'</div>'+(c.sub?'<div class="th-card-label">'+c.sub+'</div>':'')+'</div>').join('');
    function dynamicMax(arr,minCeil){const peak=Math.max(...arr,0);const ceil=Math.ceil(peak/10)*10+10;return Math.max(ceil,minCeil||10);}
    drawChart('web-chart-cpu',[_history.cpu],dynamicMax(_history.cpu,10));
    drawChart('web-chart-mem',[_history.mem],dynamicMax(_history.mem,10));
    const netMax=Math.max(1024,..._history.netRx,..._history.netTx)*1.3;
    drawChart('web-chart-net',[_history.netRx,_history.netTx],netMax,v=>v>=1048576?(v/1048576).toFixed(1)+'M/s':v>=1024?(v/1024).toFixed(0)+'K/s':'0');
    q('#web-sys-cpu-detail').innerHTML='<div style="display:flex;flex-wrap:wrap;gap:4px;justify-content:center">'+cpu.cores.map((pct,i)=>'<span style="display:inline-block;padding:2px 7px;border-radius:4px;font-size:11px;font-variant-numeric:tabular-nums;background:'+(pct>=90?'#fff3f3':pct>=70?'#fff8ec':'var(--th-bg)')+';color:'+(pct>=90?'#d64545':pct>=70?'#e8a630':'var(--th-muted)')+'">核心'+i+' '+pct+'%</span>').join('')+'</div>';
    q('#web-sys-mem-detail').innerHTML='<div style="display:flex;gap:16px;flex-wrap:wrap;justify-content:center;font-size:12px;color:var(--th-muted)"><span>可用 '+formatBytes(mem.available)+'</span><span>缓存 '+formatBytes(mem.cached)+'</span><span>Swap '+formatBytes(mem.swap_used)+' / '+formatBytes(mem.swap_total)+'</span></div>';
    const netLegend='<span style="display:inline-block;width:10px;height:3px;background:#4c8bf5;border-radius:2px;vertical-align:middle;margin-right:3px"></span>接收 <span style="display:inline-block;width:10px;height:3px;background:#f5a623;border-radius:2px;vertical-align:middle;margin:0 3px 0 10px"></span>发送';
    const netDetail=rates.map(n=>esc(n.name)+' ↓'+fmtRate(n.rx)+' ↑'+fmtRate(n.tx)).join(' · ');
    q('#web-sys-net-detail').innerHTML='<div style="font-size:12px;color:var(--th-muted)">'+netLegend+'<span style="margin-left:14px">'+netDetail+'</span></div>';
    const _newNet={};ifaces.forEach(n=>{_newNet[n.name]={rx_bytes:n.rx_bytes,tx_bytes:n.tx_bytes};});
    _prevNet=_newNet;_prevNetTime=s.timestamp;
    q('#web-sys-disk-detail').innerHTML=disk.map(d=>meterHTML(d.used,d.total,d.mount)).join('')||'<p class="th-note">无磁盘信息</p>';
    const docker=s.docker||[];
    const dp=q('#web-sys-docker-panel');
    if(docker.length){dp.hidden=false;q('#web-sys-docker-detail').innerHTML='<div class="th-table-wrap"><table><thead><tr><th>容器</th><th>CPU</th><th>内存</th><th>进程数</th></tr></thead><tbody>'+docker.map(c=>'<tr><td style="text-align:left">'+esc(c.name)+'</td><td>'+esc(c.cpu_percent)+'</td><td>'+esc(c.mem_usage)+'</td><td>'+esc(c.pids)+'</td></tr>').join('')+'</tbody></table></div>';}else{dp.hidden=true;}
    const procs=s.processes||[];
    q('#web-sys-proc-detail').innerHTML=procs.length?'<div class="th-table-wrap"><table><thead><tr><th>标签</th><th>PID</th><th>进程</th><th>CPU 时间</th><th>内存</th><th>线程</th></tr></thead><tbody>'+procs.map(p=>'<tr><td style="text-align:left">'+esc(p.label)+'</td><td>'+p.pid+'</td><td>'+esc(p.comm)+'</td><td>'+p.cpu_seconds+'s</td><td>'+formatBytes(p.rss_bytes)+'</td><td>'+p.threads+'</td></tr>').join('')+'</tbody></table></div>':'<p class="th-note">无活跃子进程</p>';
  }
  let statsLoading=false, lastStatsPoll=0;
  async function refreshSystemStats(full=false){
    if(statsLoading)return;
    statsLoading=true;
    lastStatsPoll=performance.now();
    try{const data=await api('/system/stats'+(full?'':'?light=1'));if(data){sysStats=data;renderSystemBar();if(full)renderSystemPanel();}}catch{}finally{
      statsLoading=false;
      if(!full&&state.stage===5&&!document.hidden&&!leavingSession)refreshSystemStats(true);
    }
  }
  setInterval(()=>{
    if(document.hidden||leavingSession||!initialized)return;
    if(state.stage!==5&&!hasActiveTasks()&&performance.now()-lastStatsPoll<4500)return;
    refreshSystemStats(state.stage===5);
  },1000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!leavingSession)loadTasks().catch(showError);});
  window.addEventListener('pageshow',event=>{if(event.persisted)window.location.reload();});
  const backTopBtn=q('#web-back-to-top');
  if(backTopBtn){const toggleBackTop=()=>{backTopBtn.hidden=window.scrollY<=300;};window.addEventListener('scroll',toggleBackTop,{passive:true});toggleBackTop();}
  init();
})();
