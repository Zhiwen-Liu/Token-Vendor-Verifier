// Official admission bands and exact local test stages have different matching rules.
window.TVVPerfBaselines = function ({q, api, esc, tasks, feedback, withButton, confirmDelete, showError, catalog, reload, source, onBaselineNavigate}) {
  const el = id => q('#pf-' + id);
  const tabs = [...q('#web-bl-perf-panel').querySelectorAll('[data-pf-source]')];
  const option = (key, text) => '<option value="' + esc(key) + '">' + esc(text) + '</option>';
  const unique = list => [...new Set(list)];
  const time = value => value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—';
  const field = (text, control) => '<label class="th-field">' + esc(text) + control + '</label>';
  const note = text => '<p class="th-note">' + esc(text) + '</p>';
  const item = (title, text) => '<div class="ev-entry"><span>' + esc(title) + '</span><strong>' + esc(text) + '</strong></div>';
  const button = (id, text) => '<button class="ev-btn" type="button" id="pf-' + id + '">' + esc(text) + '</button>';
  const summary = values => ['TPS P50', 'TPS P5', 'TTFT P50', 'TTFT P95']
    .map((name,i) => item(name, values[i] > 0 ? values[i] + (i < 2 ? ' token/s' : ' 秒') : '缺失')).join('');
  const dialog = el('dialog'), grid = el('grid');
  const table = window.TVVPerfTable({grid, onDetails:details});
  let official = true, records = [], generation = 0, modelFilter = null;
  const upstream = window.TVVUpstream({
    mode:'perf', el, api, esc, catalog, reload, feedback, showError, withButton, popup,
    select(version) {modelFilter = null; el('diff').checked = false; render(version); saveFilters();}
  });
  const versions = upstream.versions;
  const current = () => versions().find(v => v.version === el('version').value) || versions()[0];

  function select(id, options, value = el(id).value) {
    const input = el(id);
    input.innerHTML = options.map(([key, text]) => option(key,text)).join('');
    if (options.some(([key]) => String(key) === value)) input.value = value;
    return input.value;
  }

  function renderOfficial(target, filters) {
    const docs = versions();
    const choice = target || el('version').value;
    select('version', docs.map(d => [d.version, upstream.label(d.version)]),
      docs.some(d => d.version === choice) ? choice : upstream.active());
    const band = select('band', Object.entries(catalog().bands), filters.band);
    const doc = current(), older = docs[docs.indexOf(doc)+1];
    el('diff').disabled = !older;
    if (!older) el('diff').checked = false;
    const changesOnly = el('diff').checked;
    const models = unique([...Object.keys(doc.admission), ...Object.keys(changesOnly ? older.admission : {})]);
    if (modelFilter && !models.some(m => modelFilter.has(m))) modelFilter = null;
    const chosen = models.filter(m => !modelFilter || modelFilter.has(m));
    el('models').textContent = '模型 ' + chosen.length + '/' + models.length;
    const rows = chosen.map(model => ({model, values:doc.admission[model]?.[band], previous:older?.admission[model]?.[band]}));
    table.render({rows, official:true, changesOnly});
    el('hint').textContent = changesOnly ? '与 ' + upstream.name(older.version) + ' 比较，· 表示未变化。' : 'TPS 越高越好，TTFT 越低越好。';
    el('ref').textContent = upstream.reference(doc);
  }

  function renderLocal(filters) {
    el('local').hidden = !records.length;
    if (!records.length) {
      grid.innerHTML = '<p class="pf-empty">还没有本地实测基线。可从已完成的性能测试阶段导入，无需重新压测。</p>';
      el('hint').textContent = el('ref').textContent = '';
      return;
    }
    const names = new Map();
    for (const row of records) names.set(row.model.toLowerCase(),row.model);
    const model = select('model', [...names].sort((a,b) => a[0].localeCompare(b[0])), filters.model);
    const candidates = records.filter(r => r.model.toLowerCase() === model);
    const size = b => parseInt(b) * (b.endsWith('m') ? 1024 : 1);
    const buckets = unique(candidates.map(r=>r.bucket)).sort((a,b) => size(a)-size(b));
    const bucket = select('bucket', buckets.map(b=>[b,b.toUpperCase()]), filters.bucket);
    const matching = candidates.filter(r=>r.bucket===bucket);
    const levels = unique(matching.map(r=>r.parallel)).sort((a,b)=>a-b);
    const parallel = select('parallel',levels.map(p=>[String(p),p || '未知']), filters.parallel);
    const order = ['official_test','vendor_test','task'];
    const rows = matching.filter(r=>String(r.parallel)===parallel)
      .sort((a,b)=>order.indexOf(a.kind)-order.indexOf(b.kind) || a.object_name.localeCompare(b.object_name,'zh-CN')
         || a.channel.localeCompare(b.channel,'zh-CN',{numeric:true}));
    const factory = rows.filter(r=>r.kind==='official_test' && r.ready);
    const compareId = select('compare', [['',factory.length?'不对比':'暂无同场景原厂实测'],
      ...factory.map(r=>[r.id,(r.provider_name || r.object_name) + (r.channel?' · 渠道 '+r.channel:'')])], filters.compare);
    el('compare').disabled = !factory.length;
    table.render({rows,official:false,compareId});
    el('hint').textContent = compareId ? '差值相对所选原厂实测。TPS 升高、TTFT 降低表示改善。' : '点击测试对象可查看来源、批次及缺项。';
    el('ref').textContent = '数据已就绪 ' + rows.filter(r=>r.ready).length + ' / ' + rows.length + ' 条';
  }

  function render(target, filters = {}) {
    for (const tab of tabs) tab.setAttribute('aria-pressed',String((tab.dataset.pfSource==='official')===official));
    el('upstream').hidden = el('check').hidden = !official;
    el('actions').hidden = el('local').hidden = official;
    if (official) renderOfficial(target, filters);
    else renderLocal(filters);
    upstream.render(official);
  }

  async function refresh(series, scenario, filters) {
    const id = ++generation;
    const data = await api('/perf-baselines');
    if (id !== generation) return;
    records = data.measurements;
    const selected = records.find(r=>r.series===series && r.scenario===scenario);
    if (selected) {
      official = false;
      el('model').innerHTML = option(selected.model.toLowerCase(),selected.model);
      el('bucket').innerHTML = option(selected.bucket,selected.bucket);
      el('parallel').innerHTML = option(selected.parallel,selected.parallel);
    }
    render(undefined, filters);
  }

  function open() {
    upstream.read();
    if (official) return render();
    return refresh().catch(showError);
  }
  const selectors = ['model','bucket','parallel','compare'];
  function baselineRoute() {
    if (official) return {sub:'official', filters:{
      version:el('version').value, band:el('band').value, diff:el('diff').checked,
      models:modelFilter && [...modelFilter]
    }};
    return {sub:'measured', filters:Object.fromEntries(selectors.map(id => [id, el(id).value]))};
  }
  function restoreBaseline({sub, filters = {}}) {
    const enteringLocal = official && sub === 'measured';
    official = sub !== 'measured';
    if (official) {
      modelFilter = Array.isArray(filters.models) ? new Set(filters.models) : null;
      el('diff').checked = filters.diff === true;
    }
    render(filters.version, filters);
    if (enteringLocal) return refresh(undefined, undefined, filters).catch(showError);
  }
  function saveFilters() { onBaselineNavigate({replace:true}); }
  tabs.forEach(tab => tab.onclick = () => {
    official = tab.dataset.pfSource === 'official';
    render();
    onBaselineNavigate();
    if (!official) refresh().catch(showError);
  });
  for (const key of ['band',...selectors]) el(key).onchange = () => {render(); saveFilters();};
  for (const key of ['version','diff']) el(key).onchange = () => {modelFilter = null; render(); saveFilters();};

  function error(e) {
    el('error').hidden = false;
    el('error').textContent = e.message;
  }

  function popup(title, content, action, submit, back) {
    el('heading').textContent = title;
    el('error').hidden = true;
    el('body').innerHTML = content;
    el('buttons').innerHTML = button('cancel',back ? '返回' : action ? '取消' : '关闭') +
       (action ? '<button id="pf-save" type="submit" class="ev-btn ev-primary">'+esc(action)+'</button>' : '');
    el('cancel').onclick = back || (()=>dialog.close());
    el('form').onsubmit = async event => {
      event.preventDefault();
      if (!action || el('save').disabled) return;
      el('cancel').disabled = el('close').disabled = true;
      dialog.oncancel = event => event.preventDefault();
      try {
        await withButton(el('save'),'处理中…',submit);
        dialog.close();
      } catch(e) { error(e); }
      finally {
        dialog.oncancel = null;
        el('cancel').disabled = el('close').disabled = false;
      }
    };
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
  }
  el('close').onclick = () => dialog.close();

  el('models').onclick = () => {
    const doc = current(), prior = versions()[versions().indexOf(doc)+1];
    const models = unique([...Object.keys(doc.admission), ...Object.keys(el('diff').checked ? prior.admission : {})]);
    const list = models.map(m=>'<label><input type="checkbox" value="'+esc(m)+'" '+
      (!modelFilter || modelFilter.has(m)?'checked':'')+'>'+esc(m)+'</label>').join('');
    popup('对比模型', button('all','全选') + ' ' + button('none','清空') +
      '<div class="pf-picks" id="pf-picks">'+list+'</div>', '应用筛选', ()=>{
        const set = new Set([...el('picks').querySelectorAll('input:checked')].map(n=>n.value));
        if (!set.size) throw new Error('请至少选择一个模型');
        modelFilter = set;
        render();
        saveFilters();
      });
    for (const id of ['all','none']) el(id).onclick = () => {
      for (const input of el('picks').querySelectorAll('input')) input.checked = id==='all';
    };
  };

  function identityFields(model, kind) {
    const names = unique([...Object.keys(versions().find(d => d.version === upstream.active()).admission),...records.map(r=>r.model)]);
    return field('标准模型','<input id="pf-standard" required maxlength="300" autocomplete="off" list="pf-names" value="'+esc(model)+'">'+
      '<datalist id="pf-names">'+names.map(m=>option(m,m)).join('')+'</datalist>') +
      field('实测来源','<select id="pf-kind" required>'+option('','请选择来源')+
        ['official_test','vendor_test'].map(k=>'<option value="'+k+'" '+(kind===k?'selected':'')+'>'+source(k)+'</option>').join('')+'</select>');
  }
  const identity = () => ({standard_model:el('standard').value.trim(), kind:el('kind').value});
  const origin = r => item('测试对象',r.object_name) + item('请求模型',r.request_model || '未知') +
    (r.provider_name && r.provider_name !== r.object_name ? item('供应商名称',r.provider_name) : '') +
    (r.channel ? item('渠道',r.channel) : '') + item('测试时间',time(r.created));

  async function changed(result, stage, text) {
    feedback(text);
    try { await refresh(result?.series, stage);  }
    catch(e) { showError(e); }
  }

  function importTask(taskId, preselected) {
    const eligible = tasks().filter(t=>t.spec.mode==='perf' && ['succeeded','partial','early_stopped'].includes(t.status));
    const choices = eligible.filter(t=>!taskId || t.id===taskId);
    if (!choices.length) return popup('从任务导入',note('暂无可导入的性能任务。先在测试配置中执行压测。'));
    const options = choices.map(t=>option(t.id,[t.spec.model,t.object.name,time(t.created),'#'+t.id.slice(0,8)].join(' · ')));
    popup('导入本地性能实测',field('来源任务','<select id="pf-task">'+options.join('')+'</select>') +
      '<div id="pf-selection"></div>','确认导入',async()=>{
        const stages = [...el('selection').querySelectorAll('input[name=stage]:checked')].map(n=>n.value);
        if (!stages.length) throw new Error('请选择至少一个已完成阶段');
        const result = await api('/baselines/import','POST',{...identity(),task_id:el('task').value,stages});
        await changed(result,stages[0],'已导入 '+stages.length+' 个实测阶段，共 '+result.perf_imported+' 项指标');
      });
    let request = 0;
    const control = el('task');
    async function load() {
      const ticket = ++request;
      const t = choices.find(t=>t.id===control.value);
      el('save').disabled = true;
      el('error').hidden = true;
      el('selection').innerHTML = note('核对可用的测试阶段…');
      try {
        const info = await api('/perf-baselines/tasks/'+encodeURIComponent(t.id)+'/stages');
        if (ticket!==request || !control.isConnected || !dialog.open) return;
        if (!info.stages.length) {
          el('selection').innerHTML = note('没有包含成功请求的已完成阶段。');
          return;
        }
        const checks = info.stages.map(r=>{
          const checked = preselected ? preselected.includes(r.scenario) : t.status==='succeeded';
          return '<label><input name="stage" type="checkbox" value="'+esc(r.scenario)+'" '+(checked?'checked':'')+'>'+
            esc(r.scenario)+' · '+(r.missing.length?'缺 '+r.missing.length+' 项，仅供查看':'四项齐全')+'</label>';
        });
        el('selection').innerHTML = origin(info) + identityFields(info.model, t.object.is_official == null ? '' : t.object.is_official ? 'official_test' : 'vendor_test') +
          '<strong>已完成阶段</strong><div class="pf-picks">'+checks.join('')+'</div>'+
          note('同一标准模型、来源、对象、渠道的相同阶段会整组更新，写入前自动保存快照。未勾选的阶段保持原样。');
        el('save').disabled = false;
      } catch(e) { if (ticket===request && control.isConnected) error(e); }
    }
    control.onchange = load;
    load();
  }
  el('import').onclick = () => importTask();

  function details(row) {
    const path = '/perf-baselines/measurements/'+row.id;
    const task = tasks().find(t=>t.id===row.task_id);
    const title = row.model + ' · ' + row.scenario;
    const report = task ? '<a target="_blank" rel="noopener" href="/api/tasks/'+encodeURIComponent(row.task_id)+'/report">查看来源报告 ↗</a>' : '来源任务已删除';
    const timeline = '<div id="pf-versions"></div>';
    const stats = Object.entries(row.metrics).filter(([name]) => !/^P(5|50|95) (Rate|TTFT) /.test(name));
    const extra = stats.length ? '<details><summary>常规统计 · '+stats.length+' 项</summary>'+
      stats.map(([name,value]) => item(name,value)).join('')+'</details>' : '';
    popup('实测详情', item('标准模型',row.model)+item('来源',source(row.kind))+origin(row)+
      item('测试场景',row.scenario)+item('导入时间',time(row.updated))+item('来源任务','#'+row.task_id.slice(0,8))+
      report+'<div class="ev-callout">'+summary(row.values)+'</div>'+extra+
      (!row.ready && task ? button('verify', row.missing.length?'从原报告核对缺项':'确认实测来源') : '')+
      timeline+button('remove','移除此场景'));
    const versionsNode = el('versions');
    api(path+'/versions').then(({versions})=>{
      if (!versions.length) return;
      versionsNode.innerHTML='<h4>历史批次</h4>'+versions.map(r=>'<details><summary>'+esc(time(r.updated))+
        ' · #'+esc(r.task_id.slice(0,8))+'</summary>'+summary(r.values)+'</details>').join('');
    }).catch(e=>{if(versionsNode.isConnected)error(e);});
    el('remove').onclick = async () => {
      if (!await confirmDelete({
        title:'确认移除此实测场景？', action:'移除', name:row.label,
        detail:row.scenario+' · 来源任务 #'+row.task_id.slice(0,8),
        warning:'移除前会自动保存快照。历史任务和其他场景不受影响。',
        remove:()=>api(path,'DELETE')
      })) return;
      dialog.close();
      await changed(null,null,'已移除所选实测场景');
    };
    const verify = el('verify');
    if (verify) verify.onclick = ()=>withButton(verify,'核对中…',async()=>{
      const check = await api('/perf-baselines/recover','POST',{id:row.id});
      if(!verify.isConnected || !dialog.open) return;
      popup('确认实测记录', item('场景',title)+origin(row)+identityFields(row.model,row.kind)+
        '<div class="ev-callout">'+summary(check.values)+'</div>'+
        note(row.missing.length?'Excel 与 HTML 已交叉核对。保存后补齐缺少的指标并保留原有统计。':'保存前会自动备份，历史任务和原始成绩不变。'),
        '确认保存',async()=>{
          const result = await api('/perf-baselines/recover','POST',{...identity(),id:row.id,token:check.token});
          await changed(result,row.bucket+'·并发'+row.parallel,'已保存实测记录');
        },()=>details(row));
    }).catch(e=>{if(verify.isConnected)error(e);});
  }

  return {open,refresh,importTask,baselineRoute,restoreBaseline};
};
