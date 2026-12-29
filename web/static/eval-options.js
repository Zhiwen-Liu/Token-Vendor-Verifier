// Keep UI-only choices out of the task spec and dependency cache.
window.TVVEvalOptions = function({q,selected}) {
  const panel=q('#eval-advanced'), generation=q('#eval-generation'), scopes=q('#eval-scope-fields');
  const run=['limit','timeout','repeats','batch'].map(k=>q('#th-'+k));
  const controls=new Map(), groups=new Map();
  let meta={keys:{},labels:{}};
  const names={
    'thinking':'思考模式','max-tokens':'最大输出 Token',temperature:'温度 Temperature',
    'include-multi-modal':'HLE · 包含多模态题目','live-code-bench-start-date':'开始日期','live-code-bench-end-date':'结束日期'
  };
  const values={omit:'不传参数',enabled:'开启 · enabled',disabled:'关闭 · disabled',adaptive:'自适应 · adaptive',
    true:'开启',false:'关闭',all:'全部子集',custom:'自定义选择',manual:'手动指定'};
  const hints={'top-p':'0 – 1', 'top-k':'正整数',seed:'整数','frequency-penalty':'-2 – 2','presence-penalty':'-2 – 2'};
  const defaults={mvbench:'默认 · action_antonym（1/20）',tvbench:'默认 · action_count（1/10）',
    videomme_v2:'默认 · 全部',mmlu_pro:'默认 · 全部学科',longbench_v2:'默认 · 全部长度',
    tau2_bench:'默认 · 全部场景',live_code_bench:'框架默认'};
  function node(parent,tag,cls,text){
    const el=document.createElement(tag);
    if(cls)el.className=cls;
    if(text)el.textContent=text;
    parent.append(el);
    return el;
  }
  function picker(parent,key,label,items,placeholder='框架默认'){
    const select=node(parent,'select');
    select.id='ea-'+key;
    select.setAttribute('aria-label',label);
    select.add(new Option(placeholder,''));
    for(const value of items)select.add(new Option(values[value]||value,value));
    return select;
  }
  function number(parent,key,label){
    const el=node(parent,'input');
    el.id='ea-'+key+(key==='temperature'||key==='max-tokens'?'-value':'');
    el.type='number';
    el.step=['top-k','max-tokens','seed'].includes(key)?'1':'any';
    if(key==='temperature'){el.min=0;el.max=2;}
    if(key==='max-tokens'||key==='top-k')el.min=1;
    if(key==='top-p'){el.min=0;el.max=1;}
    if(key.endsWith('-penalty')){el.min=-2;el.max=2;}
    el.placeholder=hints[key]?'留空不传 · '+hints[key]:key==='temperature'?'0 – 2':'正整数';
    el.setAttribute('aria-label',label+'数值');
    return el;
  }
  function addField(parent,key,label){
    const field=node(parent,'div','th-field');
    const caption=node(field,'label','',label);
    caption.htmlFor='ea-'+key;
    let input,manual;
    if(key.endsWith('-date')){
      input=node(field,'input');input.type='date';input.id=caption.htmlFor;
    }else if(meta.choices[key]){
      input=picker(field,key,label,meta.choices[key],key==='include-multi-modal'?'默认 · 仅文本':'框架默认');
      if(key==='include-multi-modal'){input.options[1].text='包含图文题';input.options[2].text='仅文本';}
      if(key==='stream')input.options[0].text='框架默认 · 开启';
      if(key==='reasoning-effort')input.options[0].text='框架默认 · 不传';
    }else if(key==='temperature'||key==='max-tokens'){
      const wrap=node(field,'div','ea-manual');
      input=picker(wrap,key,label,['omit','manual'],key==='temperature'?'框架默认 · 1.0':'框架默认 · 按模型和数据集');
      manual=number(wrap,key,label);
    }else input=number(field,key,label);
    controls.set(key,{input,manual});
  }
  function mount(schema,datasets,saved){
    if(!schema)return;
    meta=schema;
    for(const [key,title] of Object.entries(meta.labels))addField(generation,key,names[key]||title);
    for(const ds of datasets){
      const keys=Object.keys(meta.keys).filter(k=>meta.keys[k]===ds.id);
      if(!keys.length)continue;
      const group=node(scopes,'div','ea-scope');
      groups.set(ds.id,group);
      const fields=node(group,'div','ea-scope-controls');
      for(const key of keys){
        if(!key.endsWith('-subset')){addField(fields,key,names[key]);continue;}
        const field=node(fields,'div','th-field');
        const title=ds.name+(ds.id==='live_code_bench'?' · 版本':'');
        node(field,'label','',title).htmlFor='ea-'+key;
        const modes=['mvbench','tvbench','videomme_v2'].includes(ds.id)?['all','custom']:['custom'];
        const input=picker(field,key,title,modes,defaults[ds.id]);
        const choices=node(group,'div','ea-subsets');
        choices.setAttribute('role','group');choices.setAttribute('aria-label',title);
        const boxes=meta.subsets[ds.id].filter(id=>id!=='all').map(id=>{
          const label=node(choices,'label');
          const box=node(label,'input');box.type='checkbox';box.value=id;
          node(label,'span','',id);
          return box;
        });
        controls.set(key,{input,choices,boxes});
      }
    }
    restore(saved||{});
  }
  function restore(opts){
    for(const [key,{input,manual,boxes}] of controls){
      const val=opts[key]??'';
      if(manual){
        const custom=val!==''&&val!=='omit';
        input.value=custom?'manual':val;
        manual.value=custom&&val!=='manual'?val:'';
      }else if(boxes){
        input.value=val&&val!=='all'?'custom':val;
        const chosen=new Set(String(val).split(','));
        for(const box of boxes)box.checked=chosen.has(box.value);
      }else input.value=val;
    }
    update();
  }
  function read({draft=false,validate=false}={}){
    const result={};
    for(const [key,{input,manual,boxes}] of controls){
      if(!draft&&groups.get(meta.keys[key])?.hidden)continue;
      let value=input.value;
      if(!value)continue;
      if(manual&&value==='manual')value=manual.value;
      if(boxes&&value==='custom')value=boxes.filter(el=>el.checked).map(el=>el.value).join(',');
      if(value)result[key]=value;
      else if(draft)result[key]=input.value;
      else if(validate)fail(manual||input,manual?'请填写手动指定的数值':'请至少选择一个子集');
    }
    return result;
  }
  function update(){
    const active=new Set(selected().map(ds=>ds.id));
    for(const [id,el] of groups)el.hidden=!active.has(id);
    q('#eval-scopes').hidden=![...groups.values()].some(el=>!el.hidden);
    let count=run.filter(el=>el.value).length;
    for(const [key,{input,manual,choices}] of controls){
      if(manual){manual.hidden=input.value!=='manual';manual.disabled=manual.hidden;}
      if(choices)choices.hidden=input.value!=='custom';
      if(input.value&&!groups.get(meta.keys[key])?.hidden)count++;
    }
    q('#eval-advanced-count').textContent=count?'· 已覆盖 '+count+' 项':'· 使用框架默认参数';
    q('#eval-advanced-reset').disabled=!count&&!Object.keys(read({draft:true})).length;
  }
  function fail(el,message){
    panel.open=true;
    el.focus();
    throw new Error(message);
  }
  function validate(){
    const opts=read({validate:true});
    for(const el of panel.querySelectorAll('input:not(:disabled)')){
      if(!el.closest('[hidden]')&&!el.validity.valid)fail(el,el.validationMessage);
    }
    if(opts['live-code-bench-start-date']>opts['live-code-bench-end-date'])
      fail(controls.get('live-code-bench-end-date').input,'LiveCodeBench 开始日期不能晚于结束日期');
  }
  q('#eval-advanced-reset').onclick=()=>{
    for(const el of run)el.value='';
    restore({});
    panel.dispatchEvent(new Event('change',{bubbles:true}));
  };
  function dataKeys(ids){return Object.keys(meta.keys).filter(k=>ids.includes(meta.keys[k]));}
  return {mount,restore,update,validate,read,dataKeys,known:key=>Object.hasOwn(meta.labels,key)||Object.hasOwn(meta.keys,key)};
};
