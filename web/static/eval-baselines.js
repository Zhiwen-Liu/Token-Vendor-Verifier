// Compare upstream scores or measured results. Performance shares the snapshot dialogs.
window.TVVEvalBaselines = function ({q, api, esc, datasets, tasks, source, feedback, showError, withButton, confirmDelete,
                                   catalog, reload, refreshPerf, importTask, onBaselineNavigate}) {
  const el = id => q('#ev-' + id);
  const labels = {measured:'本地实测基线', perf_measured:'本地性能实测'};
  const tabs = [...q('#web-bl-eval-panel').querySelectorAll('[data-eval-source]')];
  const versions = el('version'), origin = el('origin'), dialog = el('dialog');
  const option = (id, name) => '<option value="' + esc(id) + '">' + esc(name) + '</option>';
  const field = (name, html) => '<label class="th-field">' + esc(name) + html + '</label>';
  const when = value => value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—';
  const note = text => '<p class="th-note">' + esc(text) + '</p>';
  const item = (name, value) => '<div class="ev-entry"><span>' + esc(name) + '</span><strong>' + esc(value) + '</strong></div>';
  const fmt = v => v == null ? '无' : String(v);
  const upstream = window.TVVUpstream({
    mode:'eval', el, api, esc, catalog, reload, feedback, showError, withButton, popup,
    select(version) {setVersions(version); el('diff').checked = false; render(); saveFilters();}
  });
  const versionName = upstream.name;
  const table = window.TVVEvalTable({
    grid:el('grid'), models:el('models'), stats:el('stats'), hint:el('hint'), onCell:details, onSelect:saveFilters
  });
  let mode = 'official', entries = [], request = 0;
  const doc = () => catalog().versions.find(d => d.version === versions.value) || catalog().versions[0];
  const previous = () => catalog().versions[catalog().versions.indexOf(doc()) + 1];

  function popup(title, body, action, submit, back) {
    el('heading').textContent = title;
    el('body').innerHTML = body;
    el('error').hidden = true;
    el('buttons').innerHTML = '<button class="ev-btn" type="button" id="ev-cancel">' +
      (back ? '返回' : action ? '取消' : '关闭') + '</button>' +
      (action ? '<button class="ev-btn ev-primary" type="submit" id="ev-ok">' + esc(action) + '</button>' : '');
    el('cancel').onclick = back || (() => dialog.close());
    el('form').onsubmit = async e => {
      e.preventDefault();
      if (!action || el('ok').disabled) return;
      el('close').disabled = el('cancel').disabled = true;
      dialog.oncancel = event => event.preventDefault();
      try {
        await withButton(el('ok'), '处理中…', submit);
        dialog.close();
      } catch (err) {
        el('error').textContent = err.message;
        el('error').hidden = false;
      } finally {
        el('close').disabled = el('cancel').disabled = false;
        dialog.oncancel = null;
      }
    };
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
  }
  el('close').onclick = () => dialog.close();
  el('tolerances').onclick = () => withButton(el('tolerances'), '加载中…', async () => {
    const {datasets, options} = await api('/eval-tolerances');
    const controls = datasets.map(d => field(d.name, '<select data-tolerance="' + esc(d.id) + '">' +
      options.map(v => '<option value="' + v + '"' + (v === d.value ? ' selected' : '') +
        '>±' + v + ' 个百分点</option>').join('') + '</select>')).join('');
    popup('数据集容差', note('用于按模型评估，所有模型共用。与原厂实测的绝对差值在容差内（含边界）视为持平。默认 ±2 个百分点，最高 ±4 个百分点。') +
      '<div class="th-fields th-space">' + controls + '</div>' +
      note('仅适用于百分制指标。调整后，历史任务的原始结论保持不变。'), '保存容差', async () => {
        const values = {};
        for (const select of el('body').querySelectorAll('[data-tolerance]')) {
          if (Number(select.value) !== datasets.find(d => d.id === select.dataset.tolerance).value)
            values[select.dataset.tolerance] = Number(select.value);
        }
        if (Object.keys(values).length) await api('/eval-tolerances','PUT',{values});
        feedback('已保存数据集容差');
      });
  }).catch(showError);

  function columnsFor(current, older, changed) {
    const models = new Set(current.models);
    if (changed) older?.models.forEach(model => models.add(model));
    const values = (d, m) => Object.fromEntries((d?.rows || []).map(r => [r.dataset_id, r.scores[m]]));
    return [...models].map(model => ({id:model, model, scores:values(current, model), previous:values(older, model)}));
  }

  function localColumns() {
    const groups = new Map();
    for (const r of entries) {
      const kind = r.source.split(':')[0];
      if (origin.value && origin.value !== kind) continue;
      // Keep differently sourced cells separate even for pre-upgrade mixed columns.
      const id = JSON.stringify([r.model, kind]);
      if (!groups.has(id)) groups.set(id, {
        id, model:r.model, kind, provider:source(kind), scores:Object.create(null), cells:new Map()
      });
      const column = groups.get(id);
      column.scores[r.dataset] = r.score;
      column.cells.set(r.dataset, r);
    }
    return [...groups.values()].sort((a,b) => a.model.localeCompare(b.model));
  }

  function render(selection) {
    const official = mode === 'official';
    for (const tab of tabs) {
      tab.setAttribute('aria-pressed', String(tab.dataset.evalSource === mode));
    }
    for (const id of ['version-wrap','diff-wrap']) el(id).hidden = !official;
    el('import').hidden = q('#web-bl-rollback-bar').hidden = el('origin-wrap').hidden = official;
    el('model-label').textContent = mode === 'measured' ? '对比对象' : '对比模型';
    const d = doc(), older = previous();
    el('diff').disabled = !older;
    const priorLabel = older?.version.slice(0,10) === d.version.slice(0,10)
      ? versionName(older.version).split(' · ')[0] : older?.version.slice(0,10);
    el('diff-text').textContent = older ? '仅看与 ' + priorLabel + ' 的变化' : '最早版本';
    const changesOnly = official && !!older && el('diff').checked;
    const columns = official ? columnsFor(d, older, changesOnly) : localColumns();
    const names = new Map(d.rows.map(r => [r.dataset_id, r.dataset]));
    if (changesOnly) for (const r of older.rows) if (!names.has(r.dataset_id)) names.set(r.dataset_id, r.dataset);
    if (!official) {
      for (const ds of datasets) if (!names.has(ds.id)) names.set(ds.id, ds.name);
      for (const r of entries) if (!names.has(r.dataset)) names.set(r.dataset, r.dataset);
    }
    const rows = [...names].map(([dataset_id,dataset]) => ({dataset_id,dataset}));
    table.render({mode, key:official ? d.version : origin.value, columns, rows, changesOnly, selection});
    el('ref').textContent = official ? upstream.reference(d) : '仅收录本地效果任务导入的成绩。';
    upstream.render(official);
  }

  function selectMode(next) {
    mode = next;
    origin.value = '';
    render();
  }
  function setVersions(target) {
    versions.innerHTML = catalog().versions.map(d => option(d.version,upstream.label(d.version))).join('');
    versions.value = catalog().versions.some(d => d.version === target) ? target : upstream.active();
  }
  async function refresh(openMode) {
    const generation = ++request;
    const data = await api('/baselines');
    if (generation !== request) return;
    entries = data.datasets.flatMap(ds => ds.entries).filter(r => r.scope === 'measured');
    if (openMode) selectMode(openMode);
    else render();
  }
  async function modified(openMode) {
    await refresh(openMode);

  }
  function open() {
    setVersions(versions.value);
    render();
    upstream.read();
    return refresh().catch(showError);
  }
  function baselineRoute() {
    const filters = mode === 'official' ? {version:versions.value, diff:el('diff').checked} : {origin:origin.value};
    return {sub:mode, filters:{...filters, models:table.selection()}};
  }
  function restoreBaseline({sub, filters = {}}) {
    mode = sub === 'measured' ? 'measured' : 'official';
    if (mode === 'official') {
      setVersions(filters.version);
      el('diff').checked = !!previous() && filters.diff === true;
    } else {
      origin.value = [...origin.options].some(o => o.value === filters.origin) ? filters.origin : '';
    }
    render(filters.models ?? null);
  }
  function saveFilters() { onBaselineNavigate({replace:true}); }
  versions.onchange = () => {el('diff').checked = false; render(); saveFilters();};
  origin.onchange = el('diff').onchange = () => {render(); saveFilters();};
  for (const tab of tabs) tab.onclick = () => {selectMode(tab.dataset.evalSource); onBaselineNavigate();};
  origin.innerHTML = option('', '全部来源') +
    ['official_test','vendor_test','task'].map(k => option(k,source(k))).join('');

  function details(column, row) {
    const id = row.dataset_id;
    let body = '<div class="ev-callout"><strong>' + window.TVVScoreLabel(column, id) + '</strong>　效果得分</div>' +
      item('模型', column.model) + item('数据集', row.dataset);
    if (mode === 'official') {
      body += item('上游版本', versionName(doc().version)) + item('提交', doc().upstream.slice(0, 8));
      if (previous()) {
        const old = column.previous[id];
        body += item('上一版 ' + versionName(previous().version),old == null ? '暂无成绩' : old.toFixed(2) + '%');
        if (old != null) body += item('差值', (column.scores[id] - old).toFixed(2) + ' 个百分点');
      }
      popup('腾讯上游参考',body);
      return;
    }
    const r = column.cells.get(id);
    const [kind, ref] = r.source.split(':');
    body += item('来源',source(kind)) + item('更新时间',when(r.updated));
    if (ref) {
      const task = tasks().find(t => t.id === ref);
      body += item('来源任务','#' + ref.slice(0,8)) +
        (task ? item('测试对象',task.object.name) + item('原始模型',task.spec.model) +
          '<button class="ev-btn" type="button" id="ev-report" data-view-task="' + esc(ref) + '">查看任务报告</button>'
          : note('当前历史列表中找不到原任务。'));
    }
    popup(labels[r.scope], body + '<button type="button" class="ev-remove" id="ev-remove">删除这条成绩</button>');
    if (el('report')) el('report').onclick = () => dialog.close();
    el('remove').onclick = async () => {
      const params = new URLSearchParams({model:r.model,dataset:id,scope:r.scope,updated:r.updated});
      if (!await confirmDelete({
        title:'确认删除这条成绩？', name:r.model,
        detail:[labels[r.scope],row.dataset,window.TVVScoreLabel(column, id)].join(' · '),
        warning:'删除前会自动保存快照。原始任务会保留。',
        remove:()=>api('/baselines?' + params,'DELETE')
      })) return;
      dialog.close();
      feedback('已删除该项成绩');
      await modified().catch(showError);
    };
  }

  el('import').onclick = () => {
    const options = tasks().filter(t => t.status === 'succeeded' && t.spec.mode === 'eval');
    if (!options.length) return popup('从任务导入',note('还没有成功完成的效果评测任务。完成评测后可在这里导入成绩。'));
    const list = options.map(t => option(t.id, t.spec.model + ' · ' + t.object.name + ' · ' + when(t.created) + ' · #' + t.id.slice(0,8))).join('');
    popup('从本地评测任务导入',field('已完成的效果评测任务','<select id="ev-task">' + list + '</select>'),
      '选择来源和名称', () => {importTask(el('task').value);});
  };

  function changesHTML(changes) {
    const added = changes.filter(c => c.before == null).length;
    const removed = changes.filter(c => c.after == null).length;
    const changed = changes.length - added - removed;
    const rows = changes.map(c => {
      const meta = (value, src, updated) => {
        const [kind, ref] = (src || '').split(':');
        const origin = source(kind) + (ref ? ' · ' + ref.slice(0,12) : '');
        return fmt(value) + (src ? ' · ' + origin + ' · ' + when(updated) : '');
      };
      const model = c.scenario == null ? c.model : c.model.replace(/ #[a-f0-9]{20}$/, '');
      return '<li><strong>' + esc(model) + '</strong>　' + esc(c.dataset) + '<br>' +
        esc(meta(c.before, c.before_source, c.before_updated)) + ' → ' +
        esc(meta(c.after, c.after_source, c.after_updated)) + '</li>';
    });
    return item('变化', '新增 ' + added + ' 条 · 更新 ' + changed + ' 条 · 移除 ' + removed + ' 条') +
      '<ul class="ev-changes" tabindex="0">' + rows.join('') + '</ul>';
  }

  function history(scope) {
    const url = '/baselines/snapshots?scope=' + scope;
    return api(url).then(({snapshots}) => {
      const list = snapshots.map(s => '<div class="ev-snapshot"><span>' + esc(s.label) +
        '<small>' + esc(when(s.created_at)) + ' · ' + s.count + ' 条</small></span>' +
        '<button type="button" class="ev-btn" data-ev-snapshot="' + s.id + '">查看影响</button></div>').join('');
      popup(labels[scope] + ' · 快照历史', note('快照记录操作发生前的数据。仅列出这类基线发生变化的操作。') +
        (list || note('暂无相关快照。')));
      for (const button of el('body').querySelectorAll('[data-ev-snapshot]')) {
        button.onclick = () => withButton(button,'加载中…', async () => {
          const plan = await api('/baselines/snapshots/' + button.dataset.evSnapshot + '/preview?scope=' + scope);
          if (!dialog.open || !button.isConnected) return;
          const body = '<div class="ev-callout"><strong>只恢复' + labels[scope] + ' · 所有模型</strong>' +
            note('包括筛选范围外的记录。其他基线、接口存档和任务不受影响。恢复前将自动备份。') + '</div>' +
            item('目标时间',when(plan.created_at)) + item('目标状态',plan.label) +
            item('记录数',plan.before_count + ' 条 → ' + plan.after_count + ' 条') +
            (plan.changes.length ? changesHTML(plan.changes) : note('当前内容与快照一致，无需恢复。'));
          popup('确认恢复范围',body,plan.changes.length ? '恢复' + labels[scope] : null,async () => {
            await api('/baselines/restore','POST',{scope, snapshot_id:plan.id, token:plan.token});
            if (scope === 'perf_measured') {await refreshPerf(); }
            else await modified(scope);
            feedback('已恢复' + labels[scope] + ' · ' + when(plan.created_at));
          },() => history(scope));
        }).catch(err => {el('error').textContent = err.message; el('error').hidden = false;});
      }
    }).catch(showError);
  }

  el('history').onclick = () => history(mode);
  q('#pf-history').onclick = () => history('perf_measured');
  return {open, baselineRoute, restoreBaseline, imported:() => refresh('measured')};
};
