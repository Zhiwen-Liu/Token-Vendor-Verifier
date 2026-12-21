// Model assessments are independent of the polling task list and comparison session.
window.TVVAssessment = function ({q,api,state,displayDate,esc,viewTask,showError,retest,tasks}) {
  const host = q('#qa-models');
  const modes = {consistency:'接口一致性', eval:'效果测试', perf:'性能测试'};
  const mean = '平均值', ranks = ['P50','P90','P95','P99'];
  const statuses = {consistent:'一致', different:'不一致', inconclusive:'无法验证', not_run:'未执行'};
  let catalog, model, report, inspect, currentStage, sequence = 0, stage = 0, rank = mean;
  let caseFilter, inspectButton, refreshOnReturn;

  const h = v => esc(v ?? '—');
  const small = v => v ? `<small>${h(v)}</small>` : '';
  const empty = text => `<p class="th-empty">${h(text)}</p>`;
  const option = (id, label, value) => `<option value="${h(id)}"${value === id ? ' selected' : ''}>${h(label)}</option>`;
  const table = (columns, rows) => `<div class="th-table-wrap" tabindex="0"><table><thead><tr>${
    columns.map(label => `<th scope="col">${h(label)}</th>`).join('')}</tr></thead><tbody>${
    rows.map(row => `<tr>${row.map(cell => `<td>${cell}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  const badge = status => {
    const tone = ['持平原厂','正常范围','一致'].includes(status) ? 'good' :
      ['建议复测','异常偏高','不一致','一般差异'].includes(status) ? 'warn' : ['低于原厂','严重差异'].includes(status) ? 'bad' : '';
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
    host.innerHTML = empty('正在读取有效批次…');
    try {
      const result = await api('/assessments');
      if (token !== sequence) return;
      catalog = result;
      list();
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
    if (!counts[caseFilter])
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
      link(row.failed_retest_id,row.failed_retest_created,'未采用 · 保留上次结果');
  }
  function evaluation(data) {
    const rows = data.scores.map(s => [
      `<strong>${h(s.name)}</strong>` + small(s.metric), score(s.reference,s.unit) +
        small(s.reference_id && `${s.reference_name} · #${s.reference_id.slice(0,8)}`),
      `<strong>${score(s.score,s.unit)}</strong>` + provenance(s), `${h(s.passed)} / ${h(s.samples)}` + small(s.skipped ? `跳过 ${s.skipped}` : ''),
      num(s.delta,true,true), s.tolerance == null ? '—' : `±${h(s.tolerance)}`,
      badge(s.status) + small(s.reason || s.problem)
    ]);
    return table(['数据集','原厂','实测','通过 / 样本','差值','容差','判定'],rows) +
      '<p class="th-note">差值 = 实测 − 原厂，单位为百分点。超出容差时标记偏低或异常偏高。通过题数仅展示已留存的记录。</p>';
  }

  function performance(data) {
    if (!data.stages.length) return empty('未留存性能阶段');
    const row = data.stages[stage];
    const hasP5 = data.stages.some(s => s.metrics.some(m => m.rank === 'P5'));
    const available = hasP5 ? [mean, 'P5', ...ranks] : [mean, ...ranks];
    if (!available.includes(rank)) rank = mean;
    const selected = row.metrics.filter(m => m.rank === rank || m.rank === '阶段值');
    const rows = selected.map(m => [
      `<strong>${h(m.name)}</strong> <span class="th-small">${h(m.unit)}</span>`,
      h(m.rank), m.reference == null ? '—' : (m.lower ? '≤ ' : '≥ ') + num(m.reference) + small(`${m.count} 批`),
      `<strong>${num(m.value)}</strong>`,num(m.delta,true),badge(m.status)
    ]);
    const sources = [...new Set(selected.flatMap(m => m.reference_ids))];
    const notes = [...new Set(selected.map(m => m.reason).filter(Boolean))];
    return `<div class="qa-row">
      <label>测试场景<select id="qa-stage">${data.stages.map((s,i) =>
        option(i,`${s.bucket.toUpperCase()} · 并发 ${s.parallel}`,stage)).join('')}</select></label>
      <label>统计口径<select id="qa-rank">${available.map(r => option(r,r,rank)).join('')}</select></label>
      <span class="th-small">成功请求 ${h(row.success_count)} / ${h(row.total)}</span></div>
      ${provenance(row)}
      ${table(['指标','口径','原厂边界','实测','差值','判定'],rows)}
      <p class="th-note">同条件原厂实测中，延迟取上限，速率、吞吐和成功率取下限。吞吐和成功率始终显示阶段值。</p>
      ${notes.length ? `<p class="th-note">${h(notes.join(' · '))}</p>` : ''}
      ${sources.length ? `<details class="th-advanced"><summary>原厂对照批次（${sources.length}）</summary>${sources.map(h).join('、')}</details>` : ''}`;
  }

  function section(mode) {
    const item = report.sections[mode], heading = `<h3>${modes[mode]}</h3>`;
    if (!item) return `<section class="th-panel">${heading}<p class="th-note">暂无有效批次</p></section>`;
    const {task,data} = item;
    const original = tasks().find(t => t.id === task.id);
    const options = report.target.batches[mode].map(b => option(b.id,batchLabel(b),task.id));
    const meta = [task.request_model, task.protocol, task.url && (task.url_source === 'derived' ? '按配置推算 ' : '') + task.url];
    return `<section class="th-panel" id="qa-${mode}">
      <div class="qa-row">${heading}
        <select data-qa-batch="${mode}" aria-label="${modes[mode]}批次">${options.join('')}</select>
        ${button(`data-inspect="${h(task.id)}"`,mode === 'consistency' ? '查看原始请求与响应' : '查看原始结果')}
        ${task.is_official ? '' : retest.button(original)}</div>
      <div class="qa-source">${h(meta.filter(Boolean).join(' · '))}</div>
      ${mode === 'eval' ? evaluation(data) : mode === 'perf' ? `<div id="qa-metrics">${performance(data)}</div>` : `<div id="qa-cases">${consistency(data)}</div>`}
      ${original ? retest.links(original) : ''}
    </section>`;
  }

  const picks = () => Object.fromEntries(Object.entries(report.sections).map(([mode,s]) => [mode, s.task.id]));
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
    const t = report.target;
    host.innerHTML = `<div class="qa-row qa-heading">${button('data-list','返回模型列表')}
      <div class="qa-identity"><h3>${h(t.model)}</h3>${title(t)}</div>
      <a class="th-link-button" href="${h(exportUrl('html'))}&amp;inline=true" target="_blank" rel="noopener">预览完整报告</a>
      ${exportMenu()}</div>
      <div class="qa-source">报告包含所选批次的全部用例、已留存的请求与响应、逐题明细，以及各性能场景的平均值和百分位。</div>
      ${Object.keys(modes).map(section).join('')}`;
  }

  async function assess(id, choices = {}, changed) {
    const token = ++sequence;
    host.setAttribute('aria-busy','true');
    host.inert = true;
    try {
      const result = await api('/assessments/' + id + '?' + new URLSearchParams(choices));
      if (token !== sequence) return;
      report = result;
      if (!changed || changed === 'perf') stage = 0;
      if (!changed) rank = mean;
      if (!changed || changed === 'consistency') caseFilter = null;
      detail();
      if (!changed) host.scrollIntoView({block:'nearest'});
    } catch (err) {
      if (token !== sequence) return;
      if (changed) detail();
      showError(err);
    } finally {
      if (token === sequence) {
        host.inert = false;
        host.removeAttribute('aria-busy');
        if (changed) q(`[data-qa-batch="${changed}"]`)?.focus({preventScroll:true});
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
    if (el.id === 'qa-model') {
      model = el.value;
      list();
      q('#qa-model').focus({preventScroll:true});
    } else if (el.dataset.qaBatch) {
      const key = el.dataset.qaBatch;
      assess(report.target.id,{...picks(), [key]:el.value},key);
    } else if (el.id === 'qa-stage' || el.id === 'qa-rank') {
      if (el.id === 'qa-stage') stage = Number(el.value);
      else rank = el.value;
      q('#qa-metrics').innerHTML = performance(report.sections.perf.data);
      q('#'+el.id).focus({preventScroll:true});
    } else if (el.id === 'qa-export') download(exportUrl(el.value),el);
  });
  host.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    if (b.hasAttribute('data-list')) list();
    if (b.hasAttribute('data-refresh')) refresh();
    if (b.dataset.assess) assess(b.dataset.assess);
    if (b.dataset.qaFilter) {
      caseFilter = b.dataset.qaFilter;
      q('#qa-cases').innerHTML = consistency(report.sections.consistency.data);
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
    if (models) refresh();
    else { report = null; inspect = null; }
  }
  q('[data-history-view="models"]').onclick = () => { if (host.hidden) switchView(true); };
  q('[data-history-view="tasks"]').onclick = () => switchView(false);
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
    if (state.stage === 4) {
      if (inspect !== state.taskId) switchView(false);
      q('#qa-return').textContent = inspect ? '返回质量评估' : '返回历史任务';
    } else if (state.stage === 3 && !host.hidden) {
      if (!inspect || !report) switchView(true);
      else if (refreshOnReturn) {
        const mode = inspectButton?.closest('section')?.id;
        assess(report.target.id,picks(),'retest').then(() => {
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
    } else if (state.stage !== 3) inspect = null;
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
  return {exportMenu,exportTask,stageChanged,trackRetest,followRelated};
};
