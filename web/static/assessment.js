// Model assessments are independent of the polling task list and comparison session.
window.TVVAssessment = function ({q,api,state,displayDate,esc,viewTask,showError,retest,tasks,comparison,onHistoryNavigate=()=>{}}) {
  const host = q('#qa-models');
  const modes = {consistency:'接口一致性', eval:'效果测试', perf:'性能测试'};
  const statuses = {consistent:'一致', different:'不一致', inconclusive:'无法验证', not_run:'未执行'};
  let catalog, model, report, inspect, currentStage, sequence = 0;
  let activeMode, perfSettings;
  const adoption = new Map();
  let caseFilter, inspectButton, refreshOnReturn;

  const h = v => esc(v ?? '—');
  const small = v => v ? `<small>${h(v)}</small>` : '';
  const empty = text => `<p class="th-empty">${h(text)}</p>`;
  const option = (id, label, value) => `<option value="${h(id)}"${value === id ? ' selected' : ''}>${h(label)}</option>`;
  const table = (columns, rows) => `<div class="th-table-wrap" tabindex="0"><table><thead><tr>${
    columns.map(label => `<th scope="col">${h(label)}</th>`).join('')}</tr></thead><tbody>${
    rows.map(row => `<tr>${row.map((cell,i) => `<td data-label="${h(columns[i])}">${cell}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  const badge = status => {
    const tone = ['持平原厂','一致'].includes(status) ? 'good' :
      ['异常偏高','不一致','一般差异'].includes(status) ? 'warn' : ['低于原厂','严重差异'].includes(status) ? 'bad' : '';
    return `<span class="qa-badge ${tone}">${h(status)}</span>`;
  };
  const num = (n, signed = false, percent = false) => n == null ? '—' :
    (signed && n > 0 ? '+' : '') + (percent ? n.toFixed(2) : String(+n.toFixed(6)));
  const score = (v,unit) => v == null ? '—' : num(v,false,unit === '%') + h(unit || '');
  const title = t => `<strong>${h(t.provider)}</strong>` + (t.is_official ? ' ' + badge('模型原厂') : '') +
    small([t.object_name !== t.provider && t.object_name, t.channel && '渠道 ' + t.channel].filter(Boolean).join(' · '));
  const batchLabel = b => `${displayDate(b.created)} · #${b.id.slice(0,8)}`;
  const button = (attr,label) => `<button type="button" class="th-link-button" ${attr}>${h(label)}</button>`;

  function list() {
    report = null;
    if (!catalog.models.length) {
      host.innerHTML = empty('还没有可评估的测试结果。完成接口对比、效果或性能测试后，可按模型查看。') + button('data-refresh','刷新');
      return;
    }
    if (!catalog.models.includes(model)) model = catalog.models[0];
    const targets = catalog.targets.filter(t => t.model === model);
    const rows = targets.map(t => [title(t), ...Object.keys(modes).map(k => {
      const batches = t.batches[k];
      return batches.length ? h(displayDate(batches[0].created)) + small(`${batches.length} 个批次`) : '—';
    }), button(`data-assess="${h(t.id)}"`,'查看评估')]);
    host.innerHTML = `<section class="th-panel">
      <div class="qa-row"><label>标准模型<select id="qa-model">${catalog.models.map(m => option(m,m,model)).join('')}</select></label>
      ${button('data-refresh','刷新')}</div>
      <p class="th-note">每项显示最近一次有效测试时间。进入评估后，可分别选择批次。</p>
      ${table(['供应商 / 测试对象',...Object.values(modes),'操作'],rows)}</section>`;
  }

  async function refresh() {
    const token = ++sequence;
    report = null;
    host.innerHTML = empty('正在读取有效批次…');
    try {
      const result = await api('/assessments');
      if (token !== sequence) return;
      catalog = result;
      list();
      return token;
    } catch (err) {
      if (token === sequence) host.innerHTML = empty(err.message) + button('data-refresh','重试');
    }
  }

  function consistency(data) {
    const levels = {A:'严重差异', B:'一般差异', C:'历史 C 级差异'};
    const filters = {all:'全部', consistent:'一致', A:levels.A, B:levels.B, inconclusive:statuses.inconclusive,
      different:'不一致', default:'默认行为差异', observation:'含观察记录'};
    if (data.cases.some(c => c.status === 'not_run')) filters.not_run = statuses.not_run;
    const matches = (c, key) => key === 'all' || c.status === key ||
      (key === 'observation' && c.observations?.length) ||
      (c.status === 'different' && (c.severity === key || (key === 'default' && c.is_default)));
    const counts = {};
    for (const key of Object.keys(filters)) counts[key] = data.cases.filter(c => matches(c,key)).length;
    if (!Object.hasOwn(filters,caseFilter) || !counts[caseFilter])
      caseFilter = ['different','inconclusive','not_run','all'].find(key => counts[key]);
    const options = Object.entries(filters).map(([key,label]) =>
      `<button type="button" data-qa-filter="${key}" aria-pressed="${caseFilter === key}"${counts[key] ? '' : ' disabled'}>
        ${label} <strong>${counts[key]}</strong></button>`).join('');
    const visible = data.cases.filter(c => matches(c,caseFilter));
    if (caseFilter === 'different') {
      const priority = {A:0, B:1, C:2};
      visible.sort((a,b) => (priority[a.severity] ?? 3) - (priority[b.severity] ?? 3));
    }
    const rows = visible.map(c => {
      const diagnosis = c.differences?.map(d => d.diagnosis || d.name).filter(Boolean).join('、');
      const notes = c.observations?.map(d => d.diagnosis || d.name).filter(Boolean).join('、');
      const status = (c.status === 'different' && levels[c.severity]) || statuses[c.status];
      return [
        `<strong>${h(c.name)}</strong>` + small(c.id !== c.name ? c.id : ''),
        badge(status) + small(c.is_default ? '默认行为' : ''),
        h(diagnosis || c.reason || '—') + small(notes ? `观察 ${c.observations.length} 条 · ${notes}` : ''),
        button(`data-qa-case="${h(c.id)}" aria-label="查看用例 · ${h(c.name)}"`,'查看用例')
      ];
    });
    return `<div class="qa-row qa-counts" role="group" aria-label="按接口结论筛选">${options}</div>
      <p class="th-note">${data.reference_official ? '原厂对照' : '当次对照'} · ${h(data.reference_name || '未留存')}</p>
      ${table(['用例','结论','差异或原因','操作'],rows)}`;
  }

  function provenance(row) {
    const link = (id,created,text) => id ? '<small>'+button('data-inspect="'+h(id)+'"',text+' #'+id.slice(0,8))+' · '+h(displayDate(created))+'</small>' : '';
    return link(row.source_task_id,row.source_created,'采用复测') +
      link(row.failed_retest_id,row.failed_retest_created,'未采用 · 保留上次结果') + small(row.failed_retest_reason);
  }
  function evaluation(item) {
    const paired=!!item.reference_task;
    const refs=new Map((item.reference_data?.scores||[]).map(row=>[row.id,row]));
    const headings=paired?['数据集','原厂实测','供应商实测','分差','容差','分项结果']:
      ['数据集','实测成绩','通过 / 样本','重复次数','裁判模型及服务'];
    const rows=item.data.scores.map(row=>{
      const pct=row.unit==='%';
      const name='<strong>'+h(row.name)+'</strong>'+small(row.metric);
      const actual=row.score==null?h(row.problem||'未测'):'<strong>'+score(row.score,row.unit)+'</strong>';
      const samples=h(row.passed)+' / '+h(row.samples)+small(row.skipped?'跳过 '+row.skipped:'');
      if (!paired) return [name,actual+provenance(row),samples,h(row.repeats),
        h(row.judge||'—')+small(row.judge_service)];
      const ref=refs.get(row.id);
      const problem=row.reason||row.problem;
      const unit=pct?' 个百分点':' 原始分';
      const gap=row.delta==null?'—':num(row.delta,true,pct)+unit;
      const original=ref?score(ref.score,ref.unit)+small(ref.problem):'未测';
      const result=problem?h(problem):badge(row.status);
      return [name,original,actual+provenance(row),'<span class="qa-delta">'+gap+'</span>',
        row.tolerance==null?'—':'±'+h(row.tolerance)+' 个百分点',result];
    });
    if (!rows.length) return empty('未留存成绩');
    const scores=table(headings,rows);
    if (!paired) return scores;
    const counts=item.data.scores.map(row=>{
      const ref=refs.get(row.id);
      const count=r=>!r||r.reference_only?'未测':h(r.passed)+' / '+h(r.samples)+small(r.skipped?'跳过 '+r.skipped:'');
      return [h(row.name),count(ref),count(row)];
    });
    return scores+'<details class="qa-extra"><summary>通过题数与样本量</summary>'+
      table(['数据集','原厂通过 / 样本','供应商通过 / 样本'],counts)+'</details>';
  }

  function performanceName(task,stage) {
    const name=document.createElement('th');
    name.scope='row';
    name.innerHTML=title(task)+(task.is_official?'':stage?provenance(stage):'');
    return name;
  }
  function configDifferences(item) {
    if(!item.reference_task) return '';
    const diffs=item.differences;
    if(!diffs.length) return '<p class="th-note">已记录的配置相同</p>';
    const rows=diffs.map(d=>[h(d.name),h(d.supplier),h(d.reference)]);
    return `<div class="qa-diffs"><h3>配置差异 <span class="th-small">${diffs.length} 项</span></h3>
      ${table(['配置项','供应商','原厂'],rows)}</div>`;
  }
  function selectors(mode,item) {
    const {task,reference_task:ref}=item;
    const isMetric=mode!=='consistency';
    const paired=isMetric&&!task.is_official;
    const choice=(isRef,current,rows)=>{
      const label=isRef?'原厂批次':!isMetric?'接口任务':task.is_official?'原厂实测批次':'供应商批次';
      const id='qa-'+(isRef?'reference-':'supplier-')+mode;
      const options=rows.map(row=>option(row.id,(isRef?row.provider+' · ':'')+batchLabel(row),current?.id));
      if (isRef) options.push(option('none',rows.length?'暂不对照':'暂无原厂实测',item.reference_id));
      const attrs=isRef?'data-qa-reference':'data-qa-batch';
      const inspectLabel=isMetric?'查看原任务':'查看原始请求与响应';
      const go=current?button(`data-inspect="${h(current.id)}" aria-label="${label} · ${inspectLabel}"`,inspectLabel):'';
      const meta=current?[current.request_model,current.protocol,current.url&&
        (current.url_source==='derived'?'按配置推算 ':'')+current.url].filter(Boolean).join(' · '):'';
      return `<div><div class="qa-row qa-batch-title"><label for="${id}">${label}</label>${go}</div>
        <select id="${id}" ${attrs}="${mode}"${rows.length?'':' disabled'}>${options.join('')}</select>
        ${meta?'<div class="qa-source">'+h(meta)+'</div>':''}</div>`;
    };
    const reference=paired?choice(true,ref,item.references):'';
    const use=item.retest_count>0?`<label class="qa-adopt">
      <input type="checkbox" data-qa-retests="${mode}"${item.use_retests?' checked':''}>
      采用有效复测（${item.retest_count} 项）</label>`:'';
    return `<div class="qa-pickers">${choice(false,task,report.target.batches[mode])}${reference}</div>${use}`;
  }

  function section(mode) {
    const item=report.sections[mode];
    const {task,data}=item;
    const original=tasks().find(t=>t.id===task.id);
    const action=task.is_official?'':retest.button(original,mode==='consistency'?'':item.reference_id||'none');
    return `<section class="qa-section" id="qa-${mode}" aria-label="${modes[mode]}">
      ${selectors(mode,item)}
      ${mode==='eval'?'<div class="qa-grades">'+evaluation(item)+'</div>':
        mode==='perf'?'<div id="qa-metrics"></div>':'<div id="qa-cases">'+consistency(data)+'</div>'}
      ${configDifferences(item)}
      ${action?'<div class="qa-row qa-retest">'+action+'</div>':''}
      ${original?retest.links(original):''}
    </section>`;
  }

  function picks() {
    const chosen={};
    for(const [mode,item] of Object.entries(report.sections)) {
      chosen[mode]=item.task.id;
      if(mode!=='consistency') {
        chosen[mode+'_ref']=item.reference_id;
        chosen[mode+'_retests']=item.use_retests;
      }
    }
    return chosen;
  }
  const exportUrl = format => `/api/assessments/${report.target.id}/export?` +
    new URLSearchParams({...picks(),revision:report.revision,format});
  function exportMenu(taskId) {
    const label = taskId ? '导出本任务' : '导出评估报告';
    const attrs = taskId ? `id="qa-task-export" data-task-id="${h(taskId)}"` : 'id="qa-export"';
    return `<select ${attrs} class="qa-export" aria-label="${label}">
      <option disabled selected value="">${label}</option>
      <option value="html">HTML 完整报告</option><option value="xlsx">Excel 完整数据</option>
    </select>`;
  }
  function detail() {
    const t=report.target;
    const tabs=Object.entries(modes).map(([k,label])=>
      `<button type="button" data-qa-mode="${k}" aria-pressed="${k===activeMode}"${report.sections[k]?'':' disabled'}>${label}</button>`).join('');
    host.innerHTML=`<section class="th-panel qa-assessment">
      <div class="qa-row qa-heading">${button('data-list','← 返回模型列表')}
        <div class="qa-identity"><h3>${h(t.model)}</h3>${title(t)}</div>
        <a class="th-link-button" href="${h(exportUrl('html'))}&amp;inline=true" target="_blank" rel="noopener">预览完整报告</a>
        ${exportMenu()}</div>
      <p class="qa-source">导出所选批次的完整明细，包含所有接口用例、已留存的请求与响应、逐题明细，以及各性能场景的平均值和百分位。</p>
      <div class="qa-tabs" role="group" aria-label="评估模块">${tabs}</div>
      ${activeMode?section(activeMode):empty('暂无有效批次')}
      </section>`;
    if (activeMode==='perf') comparison.performance(q('#qa-metrics'),report.sections.perf,perfSettings,performanceName);
  }

  async function assess(id, choices = {}, focus, saved) {
    const token=++sequence;
    host.setAttribute('aria-busy','true');
    host.inert=true;
    try {
      const result=await api('/assessments/'+id+'?'+new URLSearchParams(choices));
      if (token!==sequence) return;
      if (!focus) {
        adoption.clear();
        activeMode=Object.hasOwn(modes,saved?.mode)?saved.mode:null;
        caseFilter=saved?.caseFilter;
        const {scene,level,metrics}=saved?.perf || {};
        perfSettings={scene,level,metrics};
      } else if(report.sections.consistency?.task.id!==result.sections.consistency?.task.id) caseFilter=null;
      report=result;
      if (!report.sections[activeMode]) activeMode=Object.keys(modes).find(k=>report.sections[k]);
      for (const k of ['eval','perf']) {
        const section=report.sections[k];
        if (section) adoption.set(section.task.id,section.use_retests);
      }
      detail();
      if (!focus && !saved) host.scrollIntoView({block:'start'});
      if (!saved) onHistoryNavigate({replace:!!focus});
    } catch (err) {
      if (token!==sequence) return;
      if (focus && report) detail();
      showError(err);
    } finally {
      if (token===sequence) {
        host.inert=false;
        host.removeAttribute('aria-busy');
        if (focus) host.querySelector(focus)?.focus({preventScroll:true});
      }
    }
  }

  async function download(url, control) {
    if (control) {
      control.value = '';
      control.disabled = true;
    }
    try {
      const response = await fetch(url);
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.detail || '导出失败，请检查登录状态并刷新页面。');
      }
      const file = response.headers.get('content-disposition')?.match(/filename\*=UTF-8''([^;]+)/i);
      if (!file) throw new Error('导出失败，请重新登录后重试。');
      const link = document.createElement('a');
      link.download = decodeURIComponent(file[1]);
      link.href = URL.createObjectURL(await response.blob());
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    } catch (err) {
      showError(err);
    } finally {
      if (control) control.disabled = false;
    }
  }

  host.addEventListener('change', e => {
    const el = e.target;
    if (e.composedPath().includes(q('#qa-metrics'))) {
      onHistoryNavigate({replace:true});
    } else if (el.id === 'qa-model') {
      model = el.value;
      list();
      onHistoryNavigate({replace:true});
      q('#qa-model').focus({preventScroll:true});
    } else if (el.dataset.qaBatch) {
      const key = el.dataset.qaBatch;
      const choices={...picks(),[key]:el.value};
      if (key!=='consistency') choices[key+'_retests']=adoption.get(el.value)??true;
      assess(report.target.id,choices,`[data-qa-batch="${key}"]`);
    } else if (el.dataset.qaReference) {
      const key=el.dataset.qaReference;
      assess(report.target.id,{...picks(),[key+'_ref']:el.value},`[data-qa-reference="${key}"]`);
    } else if (el.dataset.qaRetests) {
      const key=el.dataset.qaRetests;
      assess(report.target.id,{...picks(),[key+'_retests']:el.checked},`[data-qa-retests="${key}"]`);
    } else if (el.id === 'qa-export') download(exportUrl(el.value),el);
  });
  host.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    if (e.composedPath().includes(q('#qa-metrics')) && b.dataset.focus?.startsWith('perf-'))
      onHistoryNavigate({replace:true});
    if (b.hasAttribute('data-list')) {
      list();
      onHistoryNavigate();
    }
    if (b.hasAttribute('data-refresh')) refresh().then(token=>{
      if (token===sequence) onHistoryNavigate({replace:true});
    });
    if (b.dataset.assess) assess(b.dataset.assess);
    if (b.dataset.qaMode && b.dataset.qaMode!==activeMode) {
      activeMode=b.dataset.qaMode;
      detail();
      onHistoryNavigate({replace:true});
      q(`[data-qa-mode="${activeMode}"]`).focus({preventScroll:true});
    }
    if (b.dataset.qaFilter) {
      caseFilter = b.dataset.qaFilter;
      q('#qa-cases').innerHTML = consistency(report.sections.consistency.data);
      onHistoryNavigate({replace:true});
      q(`[data-qa-filter="${caseFilter}"]`).focus({preventScroll:true});
    }
    if (b.dataset.inspect || b.dataset.qaCase || b.dataset.viewTask) {
      inspect = b.dataset.inspect || b.dataset.viewTask || report.sections.consistency.task.id;
      e.stopPropagation();
      inspectButton = b;
      state.taskTab = 'results';
      viewTask(inspect,b.dataset.qaCase).catch(showError);
    }
  });

  function switchView(models) {
    ++sequence;
    host.inert = false;
    host.removeAttribute('aria-busy');
    host.hidden = !models;
    q('#qa-tasks').hidden = models;
    for (const key of ['tasks','models'])
      q(`[data-history-view="${key}"]`).setAttribute('aria-pressed',String(models === (key === 'models')));
    if (models) return refresh();
    report = null;
    inspect = null;
  }
  q('[data-history-view="models"]').onclick = async () => {
    if (!host.hidden) return;
    const pending=switchView(true);
    onHistoryNavigate();
    if (await pending===sequence) onHistoryNavigate({replace:true});
  };
  q('[data-history-view="tasks"]').onclick = () => {
    if (host.hidden) return;
    switchView(false);
    onHistoryNavigate();
  };

  // Only selections belong in browser history. Read all evidence and scores
  // from the server again, pinned to the exact batches visible at navigation.
  function historyRoute() {
    if (host.hidden) return {sub:'tasks',filters:{}};
    if (!report) return {sub:'models',filters:{model}};
    const {scene,level,metrics}=perfSettings;
    return {sub:'assessment',filters:{model,target:report.target.id,choices:picks(),
      mode:activeMode,caseFilter,perf:{scene,level,metrics}}};
  }
  async function restoreHistory({sub,filters}) {
    inspect=null;
    inspectButton=null;
    refreshOnReturn=false;
    if (sub!=='models' && sub!=='assessment') return switchView(false);
    model=filters?.model;
    const token=await switchView(true);
    if (token!==sequence || sub!=='assessment' || !filters?.target) return;
    const target=catalog.targets.find(t=>t.id===filters.target && t.model===model);
    if (!target) {
      showError(new Error('原评估对象已不可用，请重新选择。'));
      return;
    }
    const choices={};
    for (const key of ['consistency','eval','perf','eval_ref','perf_ref','eval_retests','perf_retests']) {
      const value=filters.choices?.[key];
      if (typeof value==='string' || typeof value==='boolean') choices[key]=value;
    }
    await assess(target.id,choices,null,filters);
  }
  function exportTask(id, format, control) {
    if (state.stage !== 4 || state.taskId !== id || !['html','xlsx'].includes(format)) return;
    return download(`/api/tasks/${encodeURIComponent(id)}/export?format=${format}`, control);
  }
  q('#web-task-results').addEventListener('change', e => {
    const menu = e.target;
    if (menu.id !== 'qa-task-export') return;
    e.stopPropagation();
    exportTask(menu.dataset.taskId, menu.value, menu);
  });
  function stageChanged() {
    if (currentStage === state.stage && state.stage !== 4) return;
    if (currentStage===3 && state.stage!==3) ++sequence;
    if (state.stage === 4) {
      // A comparison opened from an inspected report can itself open a report.
      // Keep the original assessment and its controls mounted throughout.
      if (inspect !== state.taskId && !(inspect && comparison.origin()===inspect)) switchView(false);
      q('#qa-return').textContent = inspect ? '返回质量评估' : '返回历史任务';
    } else if (state.stage === 3 && !host.hidden) {
      if (!inspect || !report) switchView(true);
      else if (refreshOnReturn) {
        const mode = inspectButton?.closest('section')?.id;
        assess(report.target.id,picks(),'[data-qa-mode][aria-pressed=true]').then(() => {
          if (mode && state.stage === 3) q('#'+CSS.escape(mode))?.scrollIntoView({block:'nearest'});
        });
      }
      else if (inspectButton?.isConnected) {
        inspectButton.focus({preventScroll:true});
        inspectButton.scrollIntoView({block:'nearest'});
      }
      inspectButton = null;
      refreshOnReturn = false;
      inspect = null;
    } else if (state.stage !== 3 && state.stage !== 7) inspect = null;
    currentStage = state.stage;
  }
  function trackRetest(id,trigger) {
    if (!host.hidden && report && (host.contains(trigger) || inspect)) {
      inspect = id;
      if (host.contains(trigger)) inspectButton = trigger;
      refreshOnReturn = true;
    }
  }
  function followRelated(id) {
    if (inspect && report) inspect = id;
  }
  return {exportMenu,exportTask,stageChanged,trackRetest,followRelated,historyRoute,restoreHistory};
};
