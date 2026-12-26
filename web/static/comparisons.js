// A comparison is a page-local selection of immutable batches, never a new task.
window.TVVComparisons = function ({q, api, state, displayDate, renderStages, viewTask, renderHistory, showError, current, tasks}) {
  const host = q('#web-comparison');
  const marked = {consistency: new Set(), eval: new Set(), perf: new Set()};
  const labels = {consistency: '接口一致性', eval: '效果', perf: '性能'};
  const renderers = {consistency: window.TVVCompareConsistency, eval: window.TVVCompareEval, perf: window.TVVComparePerf};
  let session = null;
  // History holds only a page-local key. Never serialize selected rows or evidence.
  const recent = new Map();
  let nextId = 0;
  function activate(s) {
    session = s;
    recent.delete(s.navigationId);
    recent.set(s.navigationId,s);
    if (recent.size > 3) recent.delete(recent.keys().next().value);
  }
  function restoreSession(id, inspect) {
    const s = recent.get(id);
    if (!s?.screen || (inspect && !s.results?.rows.some(row=>row.task_id===inspect))) return false;
    if (s!==session) {
      // Changing the owner prevents an old, delayed response from updating a
      // revisited comparison. Rebuild from the last displayed selection only.
      activate({...s});
      host.replaceChildren();
      if (s.screen==='results') showResults(session);
      else picker(session);
    }
    session.inspect=inspect;
    return true;
  }
  function restoreNavigation(id) {
    if (!restoreSession(id,'')) return false;
    enter();
    return true;
  }

  function el(tag, text = '', className = '') {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== '') node.textContent = text;
    return node;
  }
  function button(text, click, key, cls = 'cmp-button') {
    const node = el('button', text, cls);
    node.type = 'button';
    node.dataset.focus = key;
    node.onclick = click;
    return node;
  }
  function select(label, options, value, onChange) {
    const wrap = el('label', label), input = el('select');
    input.dataset.focus = label;
    input.setAttribute('aria-label', label);
    for (const [key, name, disabled] of options) {
      const option = new Option(name, key, false, value === key);
      option.disabled = !!disabled;
      input.append(option);
    }
    input.onchange = () => onChange(input.value);
    wrap.append(input);
    return wrap;
  }
  function checkbox(label, checked, onChange, key) {
    const input = el('input');
    input.type = 'checkbox';
    input.setAttribute('aria-label', label);
    input.dataset.focus = key;
    input.checked = checked;
    input.onchange = () => onChange(input.checked);
    return input;
  }
  function restoreFocus(key, fallback, parent=host) {
    if (!key) return;
    const target = [...parent.querySelectorAll('[data-focus]')].find(n => n.dataset.focus === key && !n.disabled);
    (target || fallback)?.focus({preventScroll:true});
  }
  const channel = row => row.channel ? '渠道 ' + row.channel : '';
  const identity = row => [row.provider, channel(row), displayDate(row.created)].filter(Boolean).join(' · ');
  function mismatch(a,b) {
    if (a.model.toLowerCase() !== b.model.toLowerCase()) return '标准模型不同';
    return a.group===b.group ? '' : '套件不同';
  }
  const aligned = (a,b) => !mismatch(a,b);
  const canSelect = t => t.status === 'succeeded' || (t.spec.mode === 'perf' && ['partial','early_stopped'].includes(t.status));
  const finished = t => t.spec.mode === 'consistency' && !['queued','running'].includes(t.status);
  const byTime = (a,b) => (Date.parse(b.created)||0) - (Date.parse(a.created)||0);
  const idList = (ids,ref) => [...new Set(ref ? [ref,...ids] : ids)];
  const valid = (s,ids,ref) => s.mode === 'consistency' ? ids.length >= 2 : ids.length && idList(ids,ref).length > 1;

  // Task polling and search both redraw history. Reuse eligibility until the finished tasks change.
  let catalog;
  function interfaceCatalog() {
    const key=JSON.stringify(tasks().filter(finished).map(t=>[t.id,t.status,t.finished,t.archive_classification]));
    if (catalog?.key===key) return catalog;
    const entry=catalog={key};
    entry.ready=api('/comparisons/consistency').then(({items})=>{
      entry.index=new Map(items.map(i=>[i.task_id,i]));
    }).catch(error=>{entry.error=error;}).then(()=>{
      if (entry!==catalog) return;
      if (state.stage===3 && state.historyTab==='consistency') renderHistory();
      if (state.stage===4 && current()?.id===state.taskId) report(current());
    });
    return entry;
  }
  function historyButtons(filtered,index,scope) {
    const n = marked[state.historyTab].size;
    const isInterface = state.historyTab==='consistency';
    q('#cmp-by-provider').hidden = isInterface;
    q('#cmp-guide').hidden = isInterface;
    q('#cmp-selected').disabled = isInterface ? !index || n < 2 : !n;
    q('#cmp-selected').textContent = n ? '对比所选（' + n + '）' : '对比所选';
    q('#cmp-clear').hidden = !n;
    const hint=q('#cmp-hint');
    hint.hidden=!isInterface;
    if (!isInterface) return;
    if (catalog?.error) {
      if (hint.querySelector('button')) return;
      hint.replaceChildren('暂时无法读取可对比批次。', button('重新加载',()=>{
        catalog=null;
        renderHistory();
      },'retry-catalog','cmp-link'));
      return;
    }
    let text=index?'勾选同一标准模型、同一套件的至少 2 批供应商实测，各自与原厂对比，无需重新测试。':'正在读取可对比批次…';
    if (scope) {
      const hidden=n-filtered.filter(t=>marked.consistency.has(t.id)).length;
      text=[scope.model,scope.group_label,'已选 '+n+' 批',hidden?'有 '+hidden+' 批未在当前列表显示':'',
        n===1?'再选 1 批即可对比':'各自与原厂对比'].filter(Boolean).join(' · ');
    }
    if (text!==hint.textContent) hint.textContent=text;
  }
  const comparisonControls = new WeakMap();
  function history(filtered) {
    if (state.stage===4 && current()?.id===state.taskId && finished(current())) report(current());
    if (state.stage!==3) return;
    const isInterface=state.historyTab==='consistency';
    const saved = marked[state.historyTab];
    const index=isInterface ? interfaceCatalog().index : null;
    let scope;
    if (isInterface) {
      if (index) for (const id of saved) {
        const item=index.get(id);
        if (!item || item.disabled || (scope && !aligned(item,scope))) saved.delete(id);
        else scope ||= item;
      }
    } else {
      const available = new Set(tasks().filter(canSelect).map(t => t.id));
      for (const id of saved) if (!available.has(id)) saved.delete(id);
    }
    historyButtons(filtered,index,scope);
    const rows = q('#web-history-rows').rows;
    filtered.forEach((t,i) => {
      const item=index?.get(t.id);
      const head=rows[i].querySelector('.th-task-head');
      // A poll can refresh another row or change the current comparison scope.
      // Reuse this selector unless its eligibility or selection actually changed.
      const reason=scope && item && mismatch(item,scope);
      const eligible=isInterface ? !!item : canSelect(t);
      const key=JSON.stringify([eligible,item?.disabled,reason,item?.model,item?.provider,item?.channel]);
      if (comparisonControls.get(head)===key) {
        const box=head.querySelector('[data-compare-task]');
        if (box && box.checked!==saved.has(t.id)) box.checked=saved.has(t.id);
        return;
      }
      comparisonControls.set(head,key);
      head.querySelectorAll('.cmp-history-check,.cmp-muted').forEach(node=>node.remove());
      if (item?.disabled) {
        head.append(el('small',item.disabled,'cmp-muted'));
        return;
      }
      if (!eligible) return;
      const box = checkbox('选择批次 ' + (item ? item.model+' '+item.provider+' '+channel(item) : t.spec.model) + ' ' + displayDate(t.created) + ' #' + t.id.slice(0,8),
        saved.has(t.id), checked => {
          if (checked) saved.add(t.id); else saved.delete(t.id);
          if (isInterface) renderHistory(); else historyButtons();
        }, 'history-' + t.id);
      box.dataset.compareTask = t.id;
      const label = el('label', '', 'cmp-history-check');
      if (reason) {
        box.disabled=true;
        box.setAttribute('aria-description',reason);
        label.title=reason;
        head.append(el('small',reason,'cmp-muted'));
      }
      label.append(box);
      head.prepend(label);
    });
  }
  function report(t) {
    const viewing = session?.inspect === t.id;
    const item=!viewing && finished(t) && interfaceCatalog().index?.get(t.id);
    q('#cmp-task').hidden = viewing || (t.spec.mode==='consistency' ? !item || !!item.disabled : !canSelect(t));
    q('#cmp-resume').hidden = !viewing;
  }
  function stageChanged() {
    if (state.stage === 4) {
      q('#cmp-task').hidden = true;
      q('#cmp-resume').hidden = true;
      if (current()?.id === state.taskId) report(current());
      if (session?.inspect === state.taskId) return;
    }
    if (state.stage !== 7) {
      session = null;
      host.replaceChildren();
    }
    if (state.stage===3) renderHistory();
  }
  function enter() {
    state.historyTab = session.mode;
    if (session.origin) state.taskTab = session.originTab;
    state.stage = 7;
    renderStages();
    host.scrollIntoView({block:'start'});
  }
  function exit(s) {
    if (session !== s) return;
    if (s.origin) {
      state.taskTab = s.originTab;
      viewTask(s.origin).then(opened => {
        if (opened) window.scrollTo(0,s.scroll);
      }).catch(showError);
    } else {
      state.stage = 3;
      state.historyTab = s.mode;
      renderStages();
      window.scrollTo(0,s.scroll);
    }
  }
  function header(s,title,cancel) {
    const area = el('div','','cmp-heading');
    const back = button('← '+(cancel?'取消调整':s.origin?'返回原报告':'返回历史'),
      cancel?() => showResults(s):() => exit(s),'back','cmp-link');
    area.append(back, el('h2',title));
    host.replaceChildren(area);
    return area;
  }
  function notice(s,text,reload=false) {
    if (session !== s) return;
    const warning = el('p',text,'cmp-info');
    warning.setAttribute('role','alert');
    if (reload) {
      const ids=s.mode==='consistency' ? s.draft : s.origin ? [s.origin] : [];
      const retry=button('重新加载并选择',()=>open(s.mode,ids,s.origin,false,s),'reload','cmp-link');
      warning.append(' ',retry);
    }
    host.querySelector('.cmp-heading').after(warning);
    warning.scrollIntoView({block:'nearest'});
  }
  function setScope(s,first,selected) {
    s.scope = first;
    s.pool = s.available.filter(i=>aligned(i,first)).sort(byTime);
    s.draft = selected;
    s.draftRef = s.mode==='consistency' ? '' : defaultReference(s,selected);
    s.manualRef = false;
    s.expanded = new Map();
    s.columnMenu = false;
    s.settings = {};
  }
  // Never add an unselected original to an explicit batch comparison.
  function defaultReference(s,ids) {
    const official=ids.find(id=>s.index.get(id)?.is_official || s.index.get(id)?.kind==='official_test');
    return official || (s.mode==='perf' ? ids[0] : '') || '';
  }
  async function openInterface(s,ids,immediate,previous) {
    if (previous) catalog=null;
    const source=interfaceCatalog();
    await source.ready;
    if (session!==s) return;
    if (source.error) throw source.error;
    s.available=[...source.index.values()].filter(item=>!item.disabled);
    s.index=new Map(s.available.map(i=>[i.id,i]));
    const first=previous?.scope || s.index.get(ids[0]);
    const selected=first ? ids.filter(id=>s.index.has(id) && aligned(s.index.get(id),first)) : [];
    if ((!previous && selected.length!==ids.length) || (s.origin && !selected.includes(s.origin))) {
      const id=ids.find(id=>!selected.includes(id));
      throw new Error('任务 #'+id.slice(0,8)+' 暂不可比。'+(source.index.get(id)?.disabled || '请重新选择同一标准模型、同一套件的供应商实测批次。'));
    }
    if (!first) throw new Error('没有可用的同模型、同套件实测批次。');
    setScope(s,first,selected);
    if (!s.pool.length) throw new Error('没有可用的同模型、同套件实测批次。');
    if (immediate && valid(s,selected)) await run(s,selected,'');
    else {
      picker(s);
      if (previous) {
        const message=el('p','已刷新可用批次，原厂对照将自动推荐。请确认选择后再开始对比。','cmp-note');
        message.setAttribute('role','status');
        host.querySelector('.cmp-heading').after(message);
      }
    }
  }
  async function open(mode, taskIds, origin, immediate, previous=null) {
    const s = {mode, origin, originTab:previous?.originTab??state.taskTab, scroll:previous?.scroll??window.scrollY, inspect:'', results:null};
    s.navigationId=window.performance.timeOrigin.toString(36)+'-'+(++nextId);
    activate(s);
    enter();
    header(s,'选择对比批次');
    host.append(el('p','正在读取可用批次…','cmp-note'));
    try {
      if (mode==='consistency') return await openInterface(s,taskIds,immediate,previous);
      const {items} = await api('/comparisons/'+mode);
      if (session !== s) return;
      s.available = items.filter(i=>!i.disabled);
      s.index = new Map(s.available.map(i=>[i.id,i]));
      const batches = s.available.filter(i=>i.kind!=='upstream');
      const byTask = taskIds.map(id => batches.filter(i=>i.task_id===id));
      const missing = byTask.findIndex(list=>!list.length);
      if (missing>=0) {
        const id = taskIds[missing];
        const reason = items.find(i=>i.task_id===id)?.disabled;
        throw new Error('任务 #'+id.slice(0,8)+' 暂不可比。'+(reason || '没有匹配的有效批次，请重新选择。'));
      }
      const first = taskIds.length ? byTask[0].find(i=>byTask.every(list=>list.some(r=>aligned(i,r)))) :
        batches.find(i=>previous?.scope && aligned(i,previous.scope)) || batches[0];
      if (!first) {
        if (taskIds.length) throw new Error('请选择同一标准模型下的测试批次。');
        throw new Error('暂无可用批次，请先完成'+labels[mode]+'测试或导入本地实测基线。');
      }
      const selected = byTask.map(list=>list.find(i=>aligned(i,first)).id);
      setScope(s,first,selected);
      if (immediate && valid(s,selected,s.draftRef)) await run(s,selected,s.draftRef);
      else picker(s);
    } catch (error) {
      if (session !== s) return;
      header(s,'选择对比批次');
      s.draft=taskIds;
      notice(s,error.message,mode==='consistency' && !!catalog?.error);
    }
  }

  function referenceControl(s,ids,ref,editing) {
    const choices = s.pool.filter(i => ids.includes(i.id) ||
      (s.mode==='eval' && ['official_test','vendor_test','upstream'].includes(i.kind)));
    const counts = new Map();
    const names = choices.map(i=>{
      const name=i.kind==='upstream'?i.provider:identity(i);
      counts.set(name,(counts.get(name)||0)+1);
      return name;
    });
    const opts = choices.map((i,n)=>{
      const suffix=counts.get(names[n])>1 && i.task_id ? ' #'+i.task_id.slice(0,8) : '';
      return [i.id,names[n]+suffix,!editing&&!valid(s,ids,i.id)];
    });
    opts.push(['','不设对照',!editing&&!valid(s,ids,'')]);
    return select('差值对照',opts,ref,next=>{
      if (editing) { s.draftRef=next; s.manualRef=true; picker(s); }
      else if (s.results.rows.length===ids.length && (!next || ids.includes(next))) {
        // The same immutable measurements can be compared entirely in memory.
        s.results.ref=next;
        refresh(s);
      } else run(s,ids,next);
    });
  }

  function batchRow(s,row,latest,group) {
    const selected=s.draft.includes(row.id);
    const pinned=s.origin && row.task_id===s.origin;
    const reference=row.id===s.draftRef;
    const wrapper=el('div','','cmp-run'+(latest?'':' cmp-past')+(selected?' is-checked':''));
    const who=el('div','','cmp-vendor');
    if (latest) {
      who.append(el('strong',row.provider));
      if (row.channel) who.append(el('span',channel(row),'cmp-muted'));
    } else who.append(el('span','↳ 较早批次','cmp-muted'));
    const test=el('label','','cmp-batch');
    if (!selected && reference) {
      test.append(el('span','对照','cmp-mark'));
    } else {
      const input=checkbox('选择 '+identity(row)+(s.mode==='consistency'?' #'+row.task_id.slice(0,8):''),selected,on=>{
        if (on) s.draft.push(row.id);
        else {
          s.draft=s.draft.filter(id=>id!==row.id);
          if (reference) s.draftRef='';
        }
        if (s.mode!=='consistency' && !s.manualRef) s.draftRef=defaultReference(s,s.draft);
        picker(s,!on&&!latest?'group-'+group:'');
      },'batch-'+row.id);
      input.dataset.batch=row.id;
      input.disabled=!!pinned;
      test.append(input);
    }
    test.append(el('span',displayDate(row.created),'cmp-time'));
    const badge=pinned?'当前报告':reference&&selected?'对照':latest&&!reference&&s.mode!=='consistency'?'最新':selected?'已选':'';
    if (badge) test.append(el('span',badge,'cmp-mark'));
    if (row.task_id && s.mode!=='consistency') test.append(el('small','#'+row.task_id.slice(0,8),'cmp-muted'));
    const summary=el('div',row.summary,'cmp-muted cmp-coverage');
    const type={official_test:'原厂实测基线',vendor_test:'供应商实测基线'}[row.kind];
    if (type) summary.append(el('span',type,'cmp-sub'));
    wrapper.append(who,test,summary);
    return wrapper;
  }
  function batchGroup(s,rows) {
    const wrap=el('div','','cmp-channel');
    const [first,...older]=rows;
    const key=first.id;
    const count=s.expanded.get(key)||0;
    const visible=r=>s.draft.includes(r.id)||r.id===s.draftRef;
    const hidden=older.filter(r=>!visible(r));
    const shown=older.filter((r,i)=>i<count||visible(r));
    const line=batchRow(s,first,true,key);
    const name=[first.provider,channel(first)].filter(Boolean).join(' ');
    wrap.setAttribute('role','group');
    wrap.setAttribute('aria-label',name);
    if (hidden.length) {
      const toggle=button(count?'收起未选 ▴':'另 '+hidden.length+' 批 ▾',()=>{
        s.expanded.set(key,count?0:older.indexOf(hidden[Math.min(2,hidden.length-1)])+1);
        picker(s);
      },'group-'+key,'cmp-link cmp-fold');
      toggle.setAttribute('aria-expanded',String(count>0));
      line.append(toggle);
    } else line.append(el('span',older.length?'已全部显示':'仅此一批','cmp-muted cmp-fold'));
    wrap.append(line);
    for (const r of shown) wrap.append(batchRow(s,r,false,key));
    const more=older.filter((r,i)=>i>=count&&!visible(r));
    if (count && more.length) {
      const next=button('再看 '+Math.min(3,more.length)+' 个更早批次',()=>{
        s.expanded.set(key,older.indexOf(more[Math.min(2,more.length-1)])+1);
        picker(s,'group-'+key);
      },'more-'+key,'cmp-link cmp-more');
      wrap.append(next);
    }
    return wrap;
  }
  function interfaceBatches(s,controls,area) {
    const search=el('input');
    search.id='cmp-batch-search';
    search.type='search';
    search.placeholder='搜索供应商、渠道、时间或任务 ID';
    search.setAttribute('aria-label','搜索历史批次');
    search.value=s.batchQuery || '';
    controls.append(el('strong',s.scope.model),el('span',s.scope.group_label,'cmp-muted'),search);
    if (!s.origin && s.draft.length) controls.append(button('清空选择',()=>{s.draft=[];picker(s);},'clear','cmp-link'));
    const heading=el('div','','cmp-run cmp-headings');
    for (const text of ['供应商 / 渠道','历史批次','测试内容','任务 ID']) heading.append(el('span',text));
    area.append(heading);
    const list=el('div','','cmp-channel cmp-interface-batches');
    const runs=s.pool.map(row=>{
      const line=batchRow(s,row,true);
      line.append(el('small','#'+row.task_id.slice(0,8),'cmp-muted cmp-fold'));
      list.append(line);
      return {line,text:[identity(row),row.task_id,row.summary].join(' ').toLowerCase()};
    });
    const empty=el('p','没有匹配的历史批次。','cmp-note');
    function filter() {
      s.batchQuery=search.value;
      const term=s.batchQuery.trim().toLowerCase();
      for (const {line,text} of runs) line.hidden=!text.includes(term);
      empty.hidden=runs.some(({line})=>!line.hidden);
    }
    search.oninput=filter;
    filter();
    list.append(empty);
    area.append(list);
  }
  function metricBatches(s,controls,area,editing) {
    const models=new Map();
    for (const row of s.available) {
      if (row.kind!=='upstream'&&!models.has(row.model.toLowerCase())) models.set(row.model.toLowerCase(),row);
    }
    const locked=!!(s.origin||s.draft.length||editing);
    const model=s.scope.model.toLowerCase();
    if (models.size>1&&!locked) {
      controls.append(select('标准模型',[...models.entries()].map(([k,v])=>[k,v.model]),model,next=>{
        setScope(s,models.get(next),[]); picker(s);
      }));
    } else controls.append(el('strong',s.scope.model));
    controls.append(el('span',labels[s.mode]+'对比','cmp-muted'));
    if (!s.origin && s.draft.length && !editing) {
      controls.append(button('清空选择',()=>{s.draft=[];s.draftRef='';s.manualRef=false;picker(s);},'clear','cmp-link'));
    }
    const heading=el('div','','cmp-run cmp-headings');
    for (const text of ['供应商 / 渠道','测试批次','测试内容','历史批次']) heading.append(el('span',text));
    area.append(heading);
    const grouped=new Map();
    for (const row of s.pool) {
      if (row.kind==='upstream') continue;
      const key=JSON.stringify([row.provider,row.channel]);
      if (!grouped.has(key)) grouped.set(key,[]);
      grouped.get(key).push(row);
    }
    for (const rows of [...grouped.values()].sort((a,b)=>a[0].provider.localeCompare(b[0].provider,'zh-CN')||
          a[0].channel.localeCompare(b[0].channel,'zh-CN',{numeric:true}))) area.append(batchGroup(s,rows));
  }
  function picker(s,key) {
    s.screen='picker';
    const focus=key||document.activeElement?.dataset.focus;
    const scroll=host.querySelector('.cmp-interface-batches')?.scrollTop || 0;
    const editing=!!s.results;
    header(s,editing?'调整对比批次':'选择对比批次',editing);
    const controls=el('div','','cmp-toolbar cmp-filters');
    const area=el('section','','cmp-paper');
    if (s.mode==='consistency') interfaceBatches(s,controls,area);
    else metricBatches(s,controls,area,editing);
    const foot=el('div','','cmp-toolbar cmp-picker-foot');
    if (s.mode==='eval' || (s.mode==='perf'&&s.draft.length>1)) foot.append(referenceControl(s,s.draft,s.draftRef,true));
    if (s.mode==='consistency') foot.append(el('span', s.pool.length<2?'暂无其他同模型、同套件的供应商实测批次':
      s.draftRef?'沿用手动指定的原厂对照':'自动推荐原厂对照','cmp-muted'));
    const ok=valid(s,s.draft,s.draftRef);
    const extra=s.mode==='eval'&&s.draftRef&&!s.draft.includes(s.draftRef);
    const status=el('span',ok?'已选 '+s.draft.length+' 批'+(extra?' + 1 份对照':''):
      !s.draft.length?'尚未选择批次':s.mode==='eval'?'再选一批或更换对照':'至少选择两个批次','cmp-muted');
    status.setAttribute('role','status');
    const submit=button(editing?'更新对比':'开始对比',()=>run(s,s.draft,s.draftRef),'start','th-save-button');
    submit.disabled=!ok;
    foot.append(status,submit);
    area.append(foot);
    host.append(controls,area);
    if (scroll) area.querySelector('.cmp-interface-batches').scrollTop=scroll;
    restoreFocus(focus,submit);
  }
  async function run(s,chosen,ref) {
    if (!valid(s,chosen,ref)) return;
    const isInterface=s.mode==='consistency';
    const ids=isInterface || s.mode==='perf' || chosen.includes(ref) ? [...chosen] : idList(chosen,ref);
    const revisions=Object.fromEntries(ids.map(id=>[id,s.index.get(id).revision]));
    const prior=s.results;
    if (isInterface && ref) revisions[ref]=prior.comparison.references.find(r=>r.id===ref).revision;
    s.draft=chosen.slice();
    const previous=prior && s.screen==='results' ? host.querySelector('.cmp-content') : null;
    const focus=document.activeElement?.dataset.focus;
    const scroll=previous?.querySelector('.cmp-scroll')?.scrollLeft;
    if (previous) {
      // Keep the displayed rows paired with their original reference while recalculating.
      const control=previous.querySelector(isInterface?'#cmp-api-source':'select[data-focus="差值对照"]');
      if (control) control.value=isInterface?prior.comparison.reference:prior.ref;
      previous.inert=true;
      previous.setAttribute('aria-busy','true');
      host.querySelector('[data-focus="adjust"]').disabled=true;
      const status=el('span','正在切换对照，当前显示上次结果…','cmp-muted');
      status.setAttribute('role','status');
      host.querySelector('.cmp-heading').append(status);
    } else header(s,'读取对比结果…');
    try {
      const response=await api('/comparisons/'+s.mode,'POST',{ids,revisions,reference:s.mode==='perf'?'':ref});
      if (session!==s) return;
      if (isInterface && prior && (ids.length!==prior.ids.length || ids.some((id,i)=>id!==prior.ids[i]))) s.settings={};
      s.results={ids:[...chosen],ref,rows:response.rows,comparison:response};
      s.columnMenu=false;
      showResults(s);
      if (isInterface && !s.origin) marked.consistency=new Set(ids);
      if (!previous) host.scrollIntoView({block:'start'});
    } catch (e) {
      if (session!==s) return;
      s.results=prior;
      if (prior) showResults(s); else picker(s);
      notice(s,e.message,true);
    } finally {
      if (previous && session===s) {
        const grid=host.querySelector('.cmp-scroll');
        if (grid && scroll) grid.scrollLeft=scroll;
        if (document.activeElement===document.body) restoreFocus(focus,host.querySelector('#cmp-api-source'));
      }
    }
  }
  function columns(s,label,options,selected,onChange,draw=()=>refresh(s),parent=host) {
    const wrap=el('div','','cmp-cols');
    const toggle=button(label+'（'+selected.length+'）'+(s.columnMenu?' ▴':' ▾'),()=>{
      s.columnMenu=!s.columnMenu;
      draw();
    },'columns');
    toggle.setAttribute('aria-expanded',String(s.columnMenu));
    wrap.append(toggle);
    if (s.columnMenu) {
      const panel=el('div','','cmp-options');
      const sections=new Map();
      for (const item of options) {
        const name=item.distribution===undefined?'':item.distribution?'按口径切换':'阶段汇总';
        if (!sections.has(name)) {
          const section=el('div','','cmp-choices');
          section.setAttribute('role','group');
          section.setAttribute('aria-label',name||label);
          if (name) section.append(el('span',name,'cmp-muted'));
          sections.set(name,section);
          panel.append(section);
        }
        const checked=selected.includes(item.id);
        const input=checkbox(item.label,checked,on=>{
          const next=on?[...selected,item.id]:selected.filter(id=>id!==item.id);
          if (next.length) onChange(next);
          const grid=parent.querySelector('.cmp-scroll');
          if (on && grid) grid.scrollLeft=grid.scrollWidth;
        },'column-'+item.id);
        input.disabled=checked&&selected.length===1;
        const row=el('label');
        row.append(input, item.label);
        sections.get(name).append(row);
      }
      wrap.append(panel);
    }
    return wrap;
  }
  async function openReport(s,item) {
    s.inspect=item.task_id;
    s.resultScroll=window.scrollY;
    state.taskTab='results';
    try {
      await viewTask(item.task_id);
      if (s===session) q('#cmp-resume').scrollIntoView({block:'start'});
    } catch (e) {
      if (s===session) {s.inspect='';enter();notice(s,e.message);}
    }
  }
  function nameCell(s,item) {
    const th=el('th','','cmp-name');
    th.scope='row';
    if (item.task_id) {
      const open=button(item.provider+' ›',()=>openReport(s,item),'report-'+item.id,'cmp-link');
      open.setAttribute('aria-label','查看原报告 '+identity(item));
      th.append(open);
    } else th.append(el('strong',item.provider));
    const prefix=s.results.ref===item.id?'对照':'';
    if (item.kind==='upstream') th.append(el('span','对照','cmp-sub'));
    else {
      if (prefix || item.channel) th.append(el('span',[prefix,channel(item)].filter(Boolean).join(' · '),'cmp-sub'));
      th.append(el('span',displayDate(item.created),'cmp-sub'));
      if (item.task_id && s.results.rows.some(r=>r.id!==item.id&&identity(r)===identity(item))) {
        th.append(el('span','#'+item.task_id.slice(0,8),'cmp-sub'));
      }
      if (!item.task_id) th.append(el('span','本地实测基线','cmp-sub'));
    }
    return th;
  }
  function refresh(s) {
    const root=host.querySelector('.cmp-content');
    if (!root||s!==session) return;
    const focus=document.activeElement?.dataset.focus;
    const x=root.querySelector('.cmp-scroll')?.scrollLeft||0;
    const {ids,rows,ref}=s.results;
    root.replaceChildren();
    renderers[s.mode]({
      root,rows,reference:rows.find(r=>r.id===ref)||null,state:s.settings,
      comparison:s.results.comparison,manual:!!ref,changeReference:id=>run(s,ids,id),openReport:item=>openReport(s,item),displayDate,
      refresh:()=>refresh(s),el,nameCell:item=>nameCell(s,item),columns:(...args)=>columns(s,...args),
      differences:(...args)=>differences(root,rows,...args)
    });
    if (s.mode!=='consistency') root.querySelector('.cmp-toolbar')?.prepend(referenceControl(s,ids,ref,false));
    const grid=root.querySelector('.cmp-scroll');
    if (grid) grid.scrollLeft=x;
    restoreFocus(focus);
  }
  function showResults(s) {
    s.screen='results';
    const {ids,ref,rows}=s.results;
    const isInterface=s.mode==='consistency';
    const head=header(s,s.scope.model+' · '+(isInterface?'接口对比':labels[s.mode]+'对比'));
    head.append(button(isInterface?'调整批次（'+ids.length+'）':'调整批次',()=>{
      s.draft=ids.slice();
      s.draftRef=ref;
      s.manualRef=true;
      s.batchQuery='';
      picker(s,'back');
    },'adjust'));
    if (!isInterface) head.lastChild.before(el('span','已选 '+ids.length+' 批'+(rows.length>ids.length?' + 1 份对照':''),'cmp-muted'));
    const content=el('section','',isInterface?'cmp-content cmp-interface-content':'cmp-content cmp-paper');
    host.append(content);
    refresh(s);
  }
  q('#cmp-clear').onclick=()=>{marked[state.historyTab].clear();renderHistory();};
  q('#cmp-selected').onclick=()=>open(state.historyTab,[...marked[state.historyTab]],'',true);
  q('#cmp-by-provider').onclick=()=>open(state.historyTab,[...marked[state.historyTab]],'',false);
  q('#cmp-task').onclick=()=>{
    const task=current();
    if (task?.id===state.taskId) open(task.spec.mode,[task.id],task.id,false);
  };
  q('#cmp-resume').onclick=()=>{
    if (!session?.inspect) return;
    session.inspect='';
    enter();
    window.scrollTo(0,session.resultScroll);
  };
  host.addEventListener('keydown',e=>{
    if (e.key==='Escape' && session?.columnMenu && host.querySelector('.cmp-content')) {
      session.columnMenu=false;
      refresh(session);
      restoreFocus('columns');
    }
  });
  function differences(root,rows,configs) {
    const keys=[...new Set(configs.flatMap(c=>Object.keys(c)))].filter(key=>
      configs.some(c=>c[key]!=null && c[key]!=='' && c[key]!=='未留存'));
    const fields=keys.map(key=>({key,values:configs.map(c=>Object.hasOwn(c,key)?c[key]:null)})).filter(field=>
      new Set(field.values.map(v=>String(v??'未留存'))).size>1);
    const block=el('section','','cmp-supplement');
    const heading=el('h3','配置差异');
    block.append(heading);
    if (!fields.length) {
      block.append(el('p',keys.length?'已记录的配置相同':'未留存可核对的配置','cmp-muted'));
    } else {
      heading.append(el('small','　'+fields.length+' 项','cmp-muted'));
      const grid=el('div','','cmp-scroll'),table=el('table','','cmp-secondary cmp-config');
      table.setAttribute('aria-label','各批次配置差异');
      const head=table.createTHead().insertRow();
      head.append(el('th','配置项'));
      const labels=rows.map(row=>{
        const label=[row.provider,channel(row)].filter(Boolean).join(' · ');
        const name=el('th',label);
        const stamp=row.kind==='upstream'?'':displayDate(row.created)+(row.task_id?' · #'+row.task_id.slice(0,8):'');
        if (stamp) name.append(el('small',stamp,'cmp-sub'));
        head.append(name);
        return [label,stamp].filter(Boolean).join(' · ');
      });
      const body=table.createTBody();
      for (const {key,values} of fields) {
        const tr=body.insertRow();
        tr.append(el('th',key));
        values.forEach((value,i)=>{
          const cell=el('td',String(value??'未留存'));
          cell.dataset.label=labels[i];
          tr.append(cell);
        });
      }
      grid.append(table);
      block.append(grid);
    }
    root.append(block);
  }

  // The same metric controls also live in task reports and model assessments.
  // Their selection and focus stay local, independent of the comparison session.
  function embedded(root,mode,context,settings) {
    root.classList.add('cmp-embedded');
    function draw() {
      const key=root.contains(document.activeElement)?document.activeElement.dataset.focus:'';
      const left=root.querySelector('.cmp-scroll')?.scrollLeft||0;
      root.replaceChildren();
      renderers[mode]({...context,root,el,state:settings,refresh:draw,displayDate,
        columns:(...args)=>columns(settings,...args,draw,root)});
      const grid=root.querySelector('.cmp-scroll');
      if (grid) grid.scrollLeft=left;
      restoreFocus(key,null,root);
    }
    root.onkeydown=e=>{
      if(e.key==='Escape'&&settings.columnMenu) {
        settings.columnMenu=false;
        draw();
        restoreFocus('columns',null,root);
      }
    };
    draw();
  }
  let currentTask, taskSettings;
  function single(root,mode,row) {
    if (!root || !['eval','perf'].includes(mode)) return;
    // Live stage updates re-render the table. Keep the selected scene and statistic.
    if (currentTask!==row.id) {
      currentTask=row.id;
      taskSettings={};
    }
    embedded(root,mode,{rows:[row],single:true},taskSettings);
  }
  function performance(root,item,settings,nameCell) {
    const rows=[{...item.task,data:{stages:item.data.stages.filter(s=>!s.reference_only)}}];
    const reference=item.reference_task && {...item.reference_task,data:item.reference_data};
    if(reference) rows.push(reference);
    embedded(root,'perf',{rows,reference,assessment:true,nameCell},settings);
  }
  return {history,report,stageChanged,single,performance,origin:()=>session?.origin,
    navigationId:()=>session?.navigationId || '',restoreNavigation,restoreInspection:restoreSession};
};
