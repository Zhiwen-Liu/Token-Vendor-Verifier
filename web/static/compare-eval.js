// Scores are immutable. A reference only changes the difference shown alongside each score.
window.TVVCompareEval = function ({root, rows, reference, state, refresh, nameCell, el, columns, single, differences}) {
  const scores=new Map(), names=new Map();
  const ordered=[...rows.filter(r=>r.kind!=='upstream'),...rows.filter(r=>r.kind==='upstream')];
  for (const item of ordered) {
    scores.set(item.id,new Map(item.data.scores.map(x=>[x.id,x])));
    for (const x of item.data.scores) if (!names.has(x.id)) names.set(x.id,x.name);
  }
  const formatted=value=>{
    if (!Number.isFinite(value?.score)) return value?.problem || '未测';
    return value.unit==='%'?value.score.toFixed(2)+'%':value.score+' '+value.unit;
  };
  function details(dataset) {
    const grid=el('div','','cmp-scroll');
    const table=el('table','','cmp-secondary cmp-values');
    const headers=[single?'数据集':'测试批次','实测题数','重复次数','裁判模型及服务','实测成绩'];
    table.setAttribute('aria-label',single?'实测成绩':names.get(dataset)+'实测明细');
    const head=table.createTHead().insertRow();
    for (const name of headers) head.append(el('th',name));
    const body=table.createTBody();
    for (const item of rows) {
      const entries=single?item.data.scores:[scores.get(item.id).get(dataset)];
      for (const v of entries) {
        const tr=body.insertRow();
        if(single) {
          const th=el('th',v.name);
          th.scope='row';
          if (v.metric) th.append(el('small',v.metric,'cmp-sub'));
          tr.append(th);
        } else tr.append(nameCell(item));
        const judge=v?.judge?[v.judge,v.judge_service||'服务未留存'].join(' · '):'—';
        const cells=[v?.samples??'—',v?.repeats??'—',judge,formatted(v)];
        for (const [i,text] of cells.entries()) {
          const td=tr.insertCell();
          td.dataset.label=headers[i+1];
          if(i===3) td.append(el('strong',text));
          else td.textContent=text;
          if(i===0&&v?.skipped) td.append(el('small','跳过 '+v.skipped,'cmp-sub'));
          if(i===0&&v?.limit) td.append(el('small','上限 '+v.limit,'cmp-sub'));
          if(i===3&&!single&&v?.metric) td.append(el('small',v.metric,'cmp-sub'));
          if(i===3&&v?.subsets?.length) td.append(el('small',v.subsets.join('、'),'cmp-sub'));
        }
      }
    }
    grid.append(table);
    return grid;
  }
  if (single) {
    root.append(names.size?details():el('p','未留存评测结果。','cmp-note'));
    return;
  }
  const preferred=['mmlu_pro','gpqa_diamond','hle','simple_qa'];
  const ids=[...new Set([...preferred.filter(k=>names.has(k)),...names.keys()])];
  const measured=ids.filter(id=>rows.some(r=>r.kind!=='upstream'&&scores.get(r.id).has(id)));
  let chosen=(state.datasets||[]).filter(id=>names.has(id));
  if (!chosen.length) chosen=measured.slice(0,4);
  state.datasets=chosen;
  const toolbar=el('div','','cmp-toolbar');
  toolbar.append(columns('选择数据集',ids.map(id=>({id,label:names.get(id)})),chosen,next=>{
    state.datasets=next;
    refresh();
  }));
  root.append(toolbar);

  function gap(value) {
    const base=scores.get(reference.id).get(value.id);
    if (!Number.isFinite(base?.score)) return base?.problem?'对照无分数':'对照未测';
    if (value.unit!==base.unit) return '单位不同';
    if (value.unit==='存档分') return '存档单位未核实';
    const pct=value.unit==='%';
    const scale=pct?100:10000;
    const d=Math.round(value.score*scale)-Math.round(base.score*scale);
    const text=(d>0?'+':d<0?'−':'')+(Math.abs(d)/scale).toLocaleString('zh-CN',{
      useGrouping:false,minimumFractionDigits:2,maximumFractionDigits:pct?2:4
    });
    return text+(pct?' 个百分点':' '+value.unit);
  }

  const wrapper=el('div','','cmp-scroll');
  const table=el('table','','cmp-table cmp-values');
  table.setAttribute('aria-label','效果评测批次对比');
  const head=table.createTHead().insertRow();
  for (const label of ['测试批次',...chosen.map(id=>names.get(id))]) {
    const th=el('th',label);
    th.scope='col';
    head.append(th);
  }
  const body=table.createTBody();
  let detail;
  for (const item of rows) {
    const tr=body.insertRow();
    if (item===reference) tr.className='cmp-reference';
    tr.append(nameCell(item));
    for (const id of chosen) {
      const td=tr.insertCell(), value=scores.get(item.id).get(id);
      td.dataset.label=names.get(id);
      if (!Number.isFinite(value?.score)) {
        td.append(el('span',formatted(value),'cmp-muted'));
        continue;
      }
      const active=state.detail?.item===item.id && state.detail.dataset===id;
      const button=el('button',formatted(value),'cmp-link cmp-score');
      button.type='button';
      button.dataset.focus='eval-score-'+item.id+'-'+id;
      button.setAttribute('aria-expanded',String(active));
      if (active) button.setAttribute('aria-controls','cmp-eval-detail');
      button.setAttribute('aria-label',[item.provider,item.channel,item.created,value.name,formatted(value),
        active?'收起详情':'查看详情'].filter(Boolean).join(' · '));
      button.onclick=()=>{
        state.detail=active?null:{item:item.id,dataset:id};
        refresh();
      };
      td.append(button);
      if (reference&&item!==reference) td.append(el('span',gap(value),'cmp-sub cmp-delta'));
      if (active) detail={id,button};
    }
  }
  wrapper.append(table);
  root.append(wrapper);
  if (detail) {
    const {id,button}=detail;
    const info=el('section','','cmp-info');
    info.id='cmp-eval-detail';
    info.setAttribute('aria-live','polite');
    const close=el('button','收起详情','cmp-link');
    close.type='button';
    close.onclick=()=>{button.focus({preventScroll:true});state.detail=null;refresh();};
    info.append(el('strong',names.get(id)+' · 实测明细　'),close,details(id));
    root.append(info);
  } else state.detail=null;

  // Collapse repeated per-dataset differences into one line when their values match.
  const configs=rows.map(r=>({...r.data.config,'评测规则版本':r.data.rules||null,'EvalScope':r.data.evalscope||null}));
  const differing=new Map();
  const fields=[
    ['实测题数',v=>v.samples],['跳过题数',v=>v.skipped],
    ['评测并发',v=>v.batch],['输出上限',v=>v.max_tokens],['温度',v=>v.temperature],['思考模式',v=>v.thinking],
    ['重复次数',v=>v.repeats],['裁判模型',v=>v.judge||'—'],['裁判服务',v=>v.judge?v.judge_service:'—'],
    ['评测子集',v=>v.subsets?.join('、')],['计分指标',v=>v.metric]
  ];
  const extra=new Set(rows.flatMap(row=>row.data.scores.flatMap(v=>Object.keys(v.advanced||{}))));
  for(const label of extra)fields.push([label,v=>v.advanced?.[label]??(v.advanced&&label!=='配置范围'?'不传':null)]);
  for(const config of configs) for(const [label] of fields) delete config[label];
  for (const id of chosen) {
    const records=rows.map(row=>scores.get(row.id).get(id));
    for(const [label,read] of fields) {
      const values=records.map((v,i)=>!v?'未测':rows[i].data.archived||rows[i].kind==='upstream'?null:read(v)??null);
      if(new Set(values.filter(v=>v!=='未测')).size<2) continue;
      const key=JSON.stringify([label,values]);
      if(!differing.has(key)) differing.set(key,{label,values,sets:[]});
      differing.get(key).sets.push(names.get(id));
    }
  }
  for (const {label,values,sets} of differing.values()) {
    const name=sets.length===chosen.length?label:sets.join('、')+' · '+label;
    configs.forEach((c,i)=>{c[name]=values[i];});
  }
  const hint=reference?.kind==='upstream'?'腾讯上游只提供参考成绩，未提供完整配置。':'';
  root.append(el('p',hint+'点击成绩可查看同一数据集的各批实测明细。','cmp-note'));
  differences(configs);
};
