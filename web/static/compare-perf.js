// Display measurements in the same units and with one statistic for all distributions.
window.TVVComparePerf = function ({root, rows, reference, single, assessment, state, refresh, nameCell, el, columns, differences}) {
  const metrics = [
    {id:'ttft', label:'TTFT', unit:'ms', distribution:true},
    {id:'tpot', label:'TPOT', unit:'ms', distribution:true},
    {id:'tps', label:'单流 TPS', unit:'tok/s', distribution:true},
    {id:'output', label:'输出吞吐', unit:'tok/s', distribution:false},
    {id:'itl', label:'ITL', unit:'ms', distribution:true},
    {id:'latency', label:'端到端延迟', unit:'s', distribution:true},
    {id:'input', label:'输入吞吐', unit:'tok/s', distribution:false},
    {id:'total', label:'总吞吐', unit:'tok/s', distribution:false},
    {id:'requests', label:'请求吞吐', unit:'req/s', distribution:false},
    {id:'success', label:'成功率', unit:'%', distribution:false}
  ];
  const mean='平均值', levels=[mean, 'P50', 'P90', 'P95', 'P99'];
  const scenarios=new Map();
  const key=stage=>stage.bucket+':'+stage.parallel;
  const sceneLabel=stage=>stage.bucket.toUpperCase()+' · 并发 '+stage.parallel;
  const size=bucket=>Number(bucket.slice(0,-1))*(bucket.endsWith('m')?1024:1);
  for (const row of rows) {
    for (const stage of row.data.stages) {
      const id=key(stage);
      if (!scenarios.has(id)) scenarios.set(id,{id,size:size(stage.bucket),parallel:stage.parallel,label:sceneLabel(stage),count:0,supplier:false});
      const scene=scenarios.get(id);
      // Keep unfinished stages selectable without treating the plan as a measurement.
      const observed=stage.eligible??(!single || (stage.state==='completed' && stage.success_count>0));
      if (observed) {
        scene.count++;
        if (row!==reference) scene.supplier=true;
      }
    }
  }
  if (!scenarios.size) {
    root.append(el('p','未留存压测场景。','cmp-note'));
    return;
  }
  // Single-stage tasks with different input sizes or concurrency can be
  // inspected together. Multiple stages use their exact (bucket, parallel) key.
  const paired=scenarios.size>1 && rows.every(r=>r.data.stages.length===1);
  const choices=[...scenarios.values()].sort((a,b)=>a.size-b.size || a.parallel-b.parallel);
  // Only a manual choice is sticky. A different batch can change the best overlap.
  if (!scenarios.has(state.scene)) state.scene='';
  const current=state.scene || choices.reduce((best,s)=>s.count>best.count ||
    (s.count===best.count && s.supplier && !best.supplier)?s:best).id;
  const stageOf=row=>paired?row.data.stages[0]:row.data.stages.find(s=>key(s)===current);
  const base=reference && stageOf(reference);
  if (rows.some(r=>r.data.stages.some(s=>s.metrics?.some(m=>m.rank==='P5') || s.tps?.P5!=null))) levels.splice(1,0,'P5');
  if (!levels.includes(state.level)) state.level=mean;
  if (state.metrics) state.metrics=Array.isArray(state.metrics)?state.metrics.filter(id=>metrics.some(m=>m.id===id)):[];
  if (!state.metrics?.length) state.metrics=metrics.slice(0,4).map(m=>m.id);
  const selected=state.metrics.map(id=>metrics.find(m=>m.id===id));
  const toolbar=el('div','','cmp-toolbar');
  if (paired || choices.length===1) toolbar.append(el('strong',paired?'各批实测场景':choices[0].label));
  else {
    const scene=el('select');
    scene.dataset.focus='perf-scene';
    if (assessment) scene.id='qa-stage';
    scene.setAttribute('aria-label','压测场景');
    for (const s of choices) {
      const missing=s.count===rows.length?'':'（'+s.count+'/'+rows.length+' 批有实测）';
      scene.append(new Option(s.label+missing,s.id,false,s.id===current));
    }
    scene.onchange=()=>{state.scene=scene.value;refresh();};
    const label=el('label','压测场景');
    label.append(scene);
    toolbar.append(label);
  }
  const levelsGroup=el('div','','cmp-segments');
  levelsGroup.setAttribute('role','group');
  levelsGroup.setAttribute('aria-label','统计口径');
  if (assessment) levelsGroup.id='qa-rank';
  levelsGroup.append(el('span','统计口径','cmp-muted'));
  for (const level of levels) {
    const b=el('button',level);
    b.type='button';
    b.dataset.focus='perf-'+level;
    b.setAttribute('aria-pressed',String(level===state.level));
    b.onclick=()=>{state.level=level;refresh();};
    levelsGroup.append(b);
  }
  toolbar.append(levelsGroup,columns('选择指标',metrics,state.metrics,ids=>{state.metrics=ids;refresh();}));
  root.append(toolbar);
  if (single) {
    const stage=stageOf(rows[0]);
    const status={not_run:'未运行',running:'运行中',incomplete:'请求未完整执行',early_stopped:'早停未运行',
      failed:'执行失败',unknown:'未留存完成状态'}[stage?.state];
    if (status) root.append(el('p','当前场景 · '+status,'cmp-note'));
  }
  const metricRank=m=>m.distribution?state.level:'阶段值';
  const recorded=(stage,m)=>stage?.metrics?.find(v=>v.id===m.id && v.rank===metricRank(m));
  function value(stage,m) {
    if (stage?.metrics) return recorded(stage,m)?.value;
    const n=m.distribution?stage?.[m.id]?.[state.level]:stage?.[m.id];
    // Comparison data uses stream statistics in seconds. Assessment rows above already use ms.
    return Number.isFinite(n)&&m.id==='ttft'?n*1000:n;
  }
  const fmt=(v,id)=>v.toLocaleString('zh-CN',{useGrouping:false,minimumFractionDigits:2,
    maximumFractionDigits:Math.abs(v)<0.1?5:id==='requests'?3:2})+(id==='success'?'%':'');
  function change(stage,m,n) {
    const ref=value(base,m);
    if (!base) return '对照未测';
    if (!Number.isFinite(ref)) return '对照未留存';
    if (ref===0 && m.id!=='success') return '对照为 0';
    const record=recorded(stage,m);
    const delta=assessment?record?.delta:(n-ref)*(m.id==='success'?1:100/ref);
    if (!Number.isFinite(delta)) return record?.reason || '未计算';
    const rounded=Number(delta.toFixed(2));
    return (rounded>0?'+':rounded<0?'−':'')+Math.abs(rounded).toFixed(2)+(m.id==='success'?' 个百分点':'%');
  }
  function tableBody(table,title,labels) {
    table.setAttribute('aria-label',title);
    const row=table.createTHead().insertRow();
    const headings=single?labels:[assessment?'测试对象':'测试批次',...labels];
    for (const label of headings) {
      const [name,detail]=Array.isArray(label)?label:[label];
      const th=el('th',name);
      th.scope='col';
      if (detail) th.append(el('small',detail,'cmp-sub'));
      row.append(th);
    }
    return table.createTBody();
  }
  const scroll=el('div','','cmp-scroll');
  const table=el('table','','cmp-table cmp-values'+(single?' cmp-one':''));
  const labels=selected.map(m=>[m.label,metricRank(m)+(m.id==='success'?'':' · '+m.unit)]);
  const body=tableBody(table,'性能实测 · '+state.level,labels);
  const requestTable=el('table','','cmp-secondary cmp-values'+(single?' cmp-one':''));
  const countLabels=['计划请求','实际发出','成功请求','成功率'];
  const counts=tableBody(requestTable,'请求统计',countLabels);
  const configs=[];
  for (const row of rows) {
    const stage=stageOf(row);
    const tr=body.insertRow(),total=counts.insertRow();
    if (!single) {
      const name=nameCell(row,stage);
      if (paired) name.append(el('small',sceneLabel(stage),'cmp-sub'));
      tr.append(name);
      const title=el('th',row.provider);
      title.scope='row';
      if (row.channel) title.append(el('small','渠道 '+row.channel,'cmp-sub'));
      if (paired) title.append(el('small',sceneLabel(stage),'cmp-sub'));
      if (!assessment && row.task_id) title.append(el('small','#'+row.task_id.slice(0,8),'cmp-sub'));
      total.append(title);
    }
    if (row===reference) tr.className='cmp-reference';
    configs.push({...row.data.config,...stage?.config,...(stage?{'输入档位':stage.bucket.toUpperCase(),'并发':stage.parallel,'计划请求数':stage.planned}:{})});
    if (!stage) {
      for (const [target,cols] of [[tr,selected.length],[total,countLabels.length]]) {
        const missing=el('td','未测','cmp-muted cmp-missing');
        missing.colSpan=cols;
        target.append(missing);
      }
      continue;
    }
    for (const [i,m] of selected.entries()) {
      const n=value(stage,m);
      const cell=tr.insertCell();
      cell.dataset.label=labels[i].join(' · ');
      if (!Number.isFinite(n)) {
        cell.className='cmp-muted';
        cell.textContent=recorded(stage,m)?.reason || '未留存';
        continue;
      }
      cell.append(el('strong',fmt(n,m.id)));
      if (reference && row!==reference) cell.append(el('span',change(stage,m,n),'cmp-sub cmp-delta'));
    }
    const rate=value(stage,{id:'success'});
    const stats=[stage.planned,stage.sent??(stage.metrics?stage.total:null),stage.success_count,
      Number.isFinite(rate)?fmt(rate,'success'):null];
    stats.forEach((v,i)=>{
      const td=total.insertCell();
      td.dataset.label=countLabels[i];
      td.textContent=v??'未留存';
    });
  }
  scroll.append(table);
  root.append(scroll);
  if (reference) root.append(el('p','差值相对所选对照计算，成功率差值用百分点表示。','cmp-note'));
  const requestBlock=el('section','','cmp-supplement');
  const requestScroll=el('div','','cmp-scroll');
  requestScroll.append(requestTable);
  requestBlock.append(el('h3','请求统计'),requestScroll);
  root.append(requestBlock);
  if (differences) differences(configs);
};
