// One picker for original reports and model assessments. The server owns the run configuration.
window.TVVRetest = function ({root,q,api,esc,displayDate,tasks,current,taskQueue,ensureReady,onCreated,renderHistory,showError}) {
  const dialog = q('#rt-dialog'), expanded = new Set();
  const modes = {consistency:'接口一致性',eval:'效果测试',perf:'性能测试'};
  const units = {consistency:'个用例',eval:'个数据集',perf:'个场景'};
  const h = v => esc(v ?? '—');
  const short = id => '#' + h(id.slice(0,8));
  let indexedTasks, byParent;
  function related(id) {
    const all = tasks();
    if (indexedTasks !== all) {
      indexedTasks = all;
      byParent = new Map();
      for (const task of all) if (task.retest_of) {
        if (!byParent.has(task.retest_of)) byParent.set(task.retest_of,[]);
        byParent.get(task.retest_of).push(task);
      }
    }
    return byParent.get(id) || [];
  }
  const view = (id,text) => `<button type="button" class="th-link-button" data-view-task="${h(id)}">${h(text)}</button>`;
  let plan, trigger, busy = false, seq = 0;

  function can(t) {
    if (!t || t.retest_of || ['queued','running'].includes(t.status)) return false;
    const op = t.spec.options?.operation;
    if (t.spec.mode === 'consistency' && !['direct','compare'].includes(op)) return false;
    const target = op === 'direct' ? t.target_b : t.object;
    return !!target && !target.is_official && t.archive_classification?.source_kind !== 'official'
      && t.spec.options?.['sync-archive-source-kind'] !== 'official' && t.spec.options?.['sync-archive-tag'] !== 'official';
  }
  function button(t, referenceId='') {
    return can(t) ? `<button type="button" class="th-save-button" data-retest="${h(t.id)}" data-rt-reference="${h(referenceId)}">发起复测</button>` : '';
  }

  function picker(p) {
    const note = {eval:'按原任务题量重跑所选数据集，包含原先答对的样本。',perf:'保留每个场景的并发数与请求数，复测该场景的全部指标。',
      consistency:'只请求供应商 B，沿用原任务的 A 侧响应。' + (p.rejudged
        ? '下方结论已按当前规则离线复核，原报告保持不变。' : '保留原任务的对比结果。')};
    const choices = p.options.map(o => `<label class="rt-choice">
      <input type="checkbox" value="${h(o.id)}" ${o.disabled_reason ? 'disabled' : o.selected ? 'checked' : ''}>
      <span><strong>${h(o.label)}</strong>${o.detail ? `<small>${h(o.detail)}</small>` : ''}
      ${o.disabled_reason ? `<small class="rt-warn">${h(o.disabled_reason)}</small>` : ''}</span>
      <span class="${o.selected ? 'rt-warn' : ''}">${h(o.status)}</span></label>`);
    const fields = Object.entries(p.config).map(([k,v]) => `<div><dt>${h(k)}</dt><dd>${h(v)}</dd></div>`);
    return `<div class="rt-body">
      <div class="rt-identity"><strong>${h(p.model)} · ${h(p.provider)}</strong>${p.channel ? ' · 渠道 '+h(p.channel) : ''}
        <small>${modes[p.mode]} · 原任务 ${short(p.task_id)} · 仅复测供应商</small></div>
      <p class="th-note">${note[p.mode]}</p>
      <div class="rt-row rt-picker"><h3>复测范围</h3><div class="rt-actions">
        ${p.mode==='perf'?'':'<button type="button" data-rt-pick="issues">选择异常项</button>'}
        <button type="button" data-rt-pick="all">全选</button>
        <button type="button" data-rt-pick="none">清空</button>
      </div></div>
      <div role="group" class="rt-options" aria-label="复测范围">${choices.join('')}</div>
      <details><summary>查看配置 <span class="th-small">沿用原任务参数</span></summary>
        <dl>${fields.join('')}<div><dt>对照</dt><dd>${h(p.reference)}</dd></div></dl>
      </details></div>
      <div class="rt-foot"><p id="rt-error" role="alert" class="rt-warn" hidden></p>
        <div class="rt-row"><strong id="rt-count" aria-live="polite"></strong><div class="rt-actions">
        <button type="button" class="th-link-button" data-rt-cancel>取消</button>
        <button type="button" class="th-save-button" id="rt-start">开始复测</button></div></div>
      </div>`;
  }

  const boxes = () => [...dialog.querySelectorAll('input[type=checkbox]')];
  const selected = () => boxes().filter(el => el.checked && !el.disabled).map(el => el.value);
  function update() {
    const count = selected().length;
    q('#rt-count').textContent = `已选 ${count} / ${plan.options.length} ${units[plan.mode]}`;
    q('#rt-start').disabled = busy || !count;
  }
  async function open(id, from) {
    if (dialog.open || busy || (q('#web-task-results').contains(from) && current()?.id!==id)) return;
    const token = ++seq;
    plan = null;
    trigger = from;
    const body = q('#rt-content');
    body.textContent = '正在读取原任务…';
    dialog.showModal();
    try {
      const reference=from?.dataset.rtReference;
      const data = await api('/tasks/'+encodeURIComponent(id)+'/retest'+(reference?'?reference_id='+encodeURIComponent(reference):''));
      if (token !== seq || !dialog.open) return;
      if (data.task_id !== id) throw new Error('原任务已变化，请重新打开复测。');
      plan = data;
      body.innerHTML = picker(data);
      update();
    } catch (err) {
      if (token === seq) body.textContent = err.message;
    }
  }
  async function start() {
    const ids = selected();
    if (!plan || busy || !ids.length) return;
    const token = seq;
    const path = '/tasks/'+encodeURIComponent(plan.task_id)+'/retest';
    const selection = {ids, revision:plan.revision};
    if(plan.reference_id) selection.reference_id = plan.reference_id;
    const error = q('#rt-error'), button = q('#rt-start');
    const controls = [...dialog.querySelectorAll('button:enabled,input:enabled')];
    busy = true;
    error.hidden = true;
    controls.forEach(el => el.disabled = true);
    button.textContent = '正在检查…';
    let task;
    try {
      if (plan.mode !== 'consistency') await ensureReady(() => api(path+'/environment','POST',selection));
      if (token !== seq || !dialog.open) return;
      button.textContent = '正在创建…';
      task = await api(path,'POST',selection);
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    } finally {
      busy = false;
      controls.forEach(el => el.disabled = false);
      button.textContent = '开始复测';
      if (token === seq) update();
    }
    if (task && token === seq) {
      dialog.close();
      await onCreated(task,trigger);
    }
  }
  function dismiss() {
    if (!dialog.open) return;
    ++seq;
    dialog.close();
  }
  dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
  dialog.addEventListener('click', e => {
    e.stopPropagation();
    if (busy) return;
    const b = e.target.closest('button');
    if (!b) return;
    if (b.hasAttribute('data-rt-cancel')) dialog.close();
    if (b.id === 'rt-start') start().catch(showError);
    if (b.dataset.rtPick) {
      const pick = b.dataset.rtPick;
      boxes().forEach((el,i) => {
        el.checked = !el.disabled && (pick === 'all' || (pick === 'issues' && plan.options[i].selected));
      });
      update();
    }
  });
  dialog.addEventListener('change', e => { e.stopPropagation(); update(); });

  function group(list, matches, searching) {
    if (searching) return matches;
    const parents = new Set(list.map(t => t.id));
    return list.filter(t => !parents.has(t.retest_of)).flatMap(t =>
      [t,...(expanded.has(t.id) ? related(t.id) : related(t.id).filter(taskQueue.active))]);
  }
  function marker(t, searching) {
    if (t.retest_of) return `<span class="rt-child">↳ 复测 · 原任务 ${short(t.retest_of)}</span>`;
    const children = related(t.id), count = children.length;
    if (searching || !children.some(c=>!taskQueue.active(c))) return '';
    const shown = expanded.has(t.id);
    return `<button type="button" class="rt-toggle" data-rt-toggle="${h(t.id)}" aria-expanded="${shown}">${shown?'▾':'▸'} 复测记录（${count}）</button>`;
  }
  root.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (b?.dataset.retest) open(b.dataset.retest,b);
    const id = b?.dataset.rtToggle;
    if (id) {
      if (expanded.has(id)) expanded.delete(id);
      else expanded.add(id);
      renderHistory();
      q('[data-rt-toggle="'+CSS.escape(id)+'"]')?.focus({preventScroll:true});
    }
  });

  function metrics(row) {
    const val = n => n == null ? '—' : h(+n.toFixed(6));
    return `<details><summary>指标详情</summary><div class="th-table-wrap" tabindex="0"><table>
      <thead><tr><th>指标</th><th>口径</th><th>当时原厂</th><th>原任务</th><th>本次复测</th><th>变化</th></tr></thead><tbody>${
      row.metrics.map(m => `<tr data-rt-metric="${h(m.rank)}"${['平均值','阶段值'].includes(m.rank)?'':' hidden'}>
        <td>${h(m.name)} ${h(m.unit)}</td><td>${h(m.rank)}</td><td>${val(m.reference)}</td>
        <td>${val(m.before)}</td><td>${val(m.after)}</td><td>${h(m.change)}</td></tr>`).join('')}</tbody></table></div></details>`;
  }
  q('#web-task-results').addEventListener('change', e => {
    if (e.target.id !== 'rt-rank') return;
    e.stopPropagation();
    q('.rt-comparison').querySelectorAll('[data-rt-metric]').forEach(row => {
      row.hidden = ![e.target.value,'阶段值'].includes(row.dataset.rtMetric);
    });
  });
  function resultRows(mode, rows) {
    const isEval = mode === 'eval';
    const columns = isEval ? ['数据集','原厂','原任务','本次复测','变化','当前判定'] :
      [mode === 'perf' ? '输入 × 并发' : '接口用例','原任务','本次复测',mode === 'perf'?'成功率变化':'变化'];
    const cls = isEval ? 'rt-grid rt-eval' : 'rt-grid';
    const head = `<div class="${cls} rt-head">${columns.map(c=>`<span>${c}</span>`).join('')}</div>`;
    return head + rows.map(row => {
      const values = isEval ? [row.label,row.reference,row.original_score,row.current_score,row.delta,row.current_status] :
        [row.label,row.before,row.after,row.change];
      const info = isEval ? row.reason : row.detail;
      const cells = values.map((v,i) => {
        const tag = i === 0 || i === columns.length-1 ? 'strong' : 'span';
        const tone = ['已恢复','首次通过','保持一致','已确认一致','持平原厂'].includes(v) ? 'rt-good' :
          ['新增异常','仍异常','执行失败','低于原厂','异常偏高'].includes(v) ? 'rt-warn' : '';
        return `<${tag} class="${tone}"${i ? ` data-caption="${columns[i]}"` : ''}>${h(v)}</${tag}>`;
      });
      return `<div class="rt-result"><div class="${cls}">${cells.join('')}</div>
        ${info ? `<small>${h(info)}</small>` : ''}${row.metrics?.length ? metrics(row) : ''}</div>`;
    }).join('');
  }
  function links(t) {
    if (!t.retest_of) {
      const children = related(t.id);
      if (!children.length) return '';
      return `<details class="rt-records"><summary>复测记录（${children.length}）<span class="th-small">每次均与原任务对比</span></summary>${
        children.map(c => `<div class="rt-row"><span>${h(displayDate(c.created))} · ${short(c.id)} · ${c.retest_ids.length} ${units[c.spec.mode]} · ${h(taskQueue.label(c))}</span>${view(c.id,'查看复测')}</div>`).join('')}</details>`;
    }
    const {rows=[],mode} = t.retest_comparison || {};
    const ranks = new Set(rows.flatMap(r => (r.metrics || []).map(m => m.rank)));
    const rankMenu = mode === 'perf' ? `<label>统计口径 <select id="rt-rank">${
      ['平均值','P5','P50','P90','P95','P99'].filter(r => ranks.has(r) || r === '平均值').map(r=>`<option>${r}</option>`).join('')}</select></label>` : '';
    const summary = [...new Set(rows.map(r => r.change))].map(k => h(k)+' '+rows.filter(r=>r.change===k).length).join(' · ');
    const scope = {consistency:t.retest_comparison?.rejudged
      ? '「原任务」列使用复测时按同一规则离线复核的结果，原报告保持不变。'
      : '仅核对所选用例，保留原任务的对比结果。',eval:'质量评估按数据集采用最近的有效成绩。',perf:'质量评估按场景采用最近的有效结果，同一场景的指标来自同一次测试。'};
    return `<section class="rt-comparison"><div class="rt-row"><h3>供应商复测 · 原任务 ${short(t.retest_of)}</h3>
      <div class="rt-actions">${rankMenu}${view(t.retest_of,'查看原始报告')}</div></div>
      <p class="th-note">${scope[t.spec.mode]}</p>${t.retest_error ? `<p class="rt-warn">${h(t.retest_error)}</p>` : ''}
      ${rows.length ? `<strong>${summary}</strong>${resultRows(mode,rows)}` : ''}</section>`;
  }
  // A new retest only changes the parent report's related records. Keep the
  // report itself, its selected metrics, and any embedded frame intact.
  const recordMarkup = new WeakMap();
  function refreshLinks(t) {
    if (t.retest_of) return;
    const host = q('#web-task-results');
    const prev = host.querySelector('.rt-records');
    const html = links(t);
    if (!html) { prev?.remove(); return; }
    if (prev && recordMarkup.get(prev) === html) return;
    const focused = prev?.contains(document.activeElement) && document.activeElement;
    host.insertAdjacentHTML('afterbegin',html);
    const next = host.firstElementChild;
    recordMarkup.set(next,html);
    if (!prev) return;
    next.open = prev.open;
    prev.remove();
    if (focused) {
      const id = focused.dataset.viewTask;
      const button = id && next.querySelector('[data-view-task="'+CSS.escape(id)+'"]');
      (button || next.querySelector('summary')).focus({preventScroll:true});
    }
  }
  return {open, dismiss, can, button, group, marker, links, refreshLinks};
};
