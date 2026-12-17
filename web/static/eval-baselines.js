// Effect baselines have three distinct sources. Performance only shares snapshot dialogs.
window.TVVEvalBaselines = function ({q, api, esc, datasets, tasks, source, feedback, showError, withButton,
                                   catalog, reload, refreshPerf, refreshPicker, importTask}) {
  const el = id => q('#ev-' + id);
  const labels = {measured:'本地实测基线', other:'其他参考值', perf:'自定义性能基线'};
  const tabs = [...q('#web-bl-eval-panel').querySelectorAll('[data-eval-source]')];
  const versions = el('version'), origin = el('origin'), dialog = el('dialog');
  const option = (id, name) => '<option value="' + esc(id) + '">' + esc(name) + '</option>';
  const field = (name, html) => '<label class="th-field">' + esc(name) + html + '</label>';
  const when = value => value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—';
  const note = text => '<p class="th-note">' + esc(text) + '</p>';
  const item = (name, value) => '<div class="ev-entry"><span>' + esc(name) + '</span><strong>' + esc(value) + '</strong></div>';
  const fmt = v => v == null ? '无' : String(v);
  const versionName = v => v.replace(/^(\d{4}-\d\d-\d\d)_(\d\d)(\d\d)(\d\d)_(.+)$/, '$1 $2:$3:$4 · $5');
  const table = window.TVVEvalTable({
    grid:el('grid'), models:el('models'), stats:el('stats'), hint:el('hint'), onCell:details
  });
  let mode = 'official', entries = [], update = null, request = 0;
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
      if (r.scope !== mode || (origin.value && origin.value !== kind)) continue;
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

  function render() {
    const official = mode === 'official', other = mode === 'other';
    for (const tab of tabs) {
      tab.hidden = tab.dataset.evalSource === 'other' && !other;
      tab.setAttribute('aria-pressed', String(tab.dataset.evalSource === mode));
    }
    for (const id of ['version-wrap','diff-wrap','update']) el(id).hidden = !official;
    for (const id of ['copy','add']) el(id).hidden = !other;
    el('other').hidden = other;
    el('import').hidden = mode !== 'measured';
    q('#web-bl-rollback-bar').hidden = el('origin-wrap').hidden = official;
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
    table.render({mode, key:official ? d.version : origin.value, columns, rows, changesOnly});
    el('ref').textContent = official
      ? 'Tencent · ' + d.upstream.slice(0, 7) + (d.version === catalog().latest ? ' · 新任务默认版' : ' · 历史版本')
      : other ? '初始值、上游副本与手工录入独立保存。' : '仅收录本地效果任务导入的成绩。';
    el('update').textContent = update?.candidate ? '查看更新' : '检查更新';
    el('message').hidden = !official || !(update?.error || update?.candidate || update?.checking);
    el('message').textContent = update?.error ? update.error + '。当前参考版本保持不变。' :
      update?.candidate ? '有待确认的上游更新 · ' + versionName(update.candidate.version) : '正在检查腾讯上游…';
  }

  function selectMode(next) {
    mode = next;
    const kinds = mode === 'measured' ? ['official_test','vendor_test','task'] : ['seed','official','manual'];
    origin.innerHTML = option('', '全部来源') + kinds.map(k => option(k,source(k))).join('');
    render();
  }
  function setVersions(target) {
    versions.innerHTML = catalog().versions.map(d => option(d.version,versionName(d.version))).join('');
    if (catalog().versions.some(d => d.version === target)) versions.value = target;
  }
  async function refresh(openMode) {
    const generation = ++request;
    const data = await api('/baselines');
    if (generation !== request) return;
    entries = data.datasets.flatMap(ds => ds.entries);
    if (openMode) selectMode(openMode);
    else render();
  }
  async function modified(openMode) {
    await refresh(openMode);
    await refreshPicker();
  }
  function open() {
    setVersions(versions.value);
    render();
    refresh().catch(showError);
    api('/official-baselines/updates').then(status => {update = status; render();}).catch(showError);
  }
  versions.onchange = () => {el('diff').checked = false; render();};
  origin.onchange = el('diff').onchange = render;
  for (const tab of tabs) tab.onclick = () => selectMode(tab.dataset.evalSource);
  el('other').onclick = () => selectMode('other');

  function details(column, row) {
    const id = row.dataset_id;
    let body = '<div class="ev-callout"><strong>' + column.scores[id].toFixed(2) + '%</strong>　效果得分</div>' +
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
    const [kind, ref, ...extra] = r.source.split(':');
    body += item('来源',source(kind)) + item('更新时间',when(r.updated));
    if (kind === 'official') body += item('上游版本',ref) + item('上游模型',extra.join(':'));
    if (r.scope === 'measured' && ref) {
      const task = tasks().find(t => t.id === ref);
      body += item('来源任务','#' + ref.slice(0,8)) +
        (task ? item('测试对象',task.object.name) + item('原始模型',task.spec.model) +
          '<button class="ev-btn" type="button" id="ev-report" data-view-task="' + esc(ref) + '">查看任务报告</button>'
          : note('当前历史列表中找不到原任务。'));
    }
    popup(labels[r.scope], body + '<button type="button" class="ev-remove" id="ev-remove">删除这条成绩</button>');
    if (el('report')) el('report').onclick = () => dialog.close();
    el('remove').onclick = () => popup('删除单条成绩', item('范围',labels[r.scope]) + item('模型',r.model) +
      item('数据集',row.dataset) + item('分数',r.score + '%') + note('删除前自动保存快照，原始任务不会被删除。'),
      '确认删除', async () => {
        const params = new URLSearchParams({model:r.model,dataset:id,scope:r.scope,updated:r.updated});
        await api('/baselines?' + params,'DELETE');
        await modified();
        feedback('已删除该项成绩');
      });
  }

  el('import').onclick = () => {
    const options = tasks().filter(t => t.status === 'succeeded' && t.spec.mode === 'eval');
    if (!options.length) return popup('从任务导入',note('还没有成功完成的效果评测任务。完成评测后可在这里导入成绩。'));
    const list = options.map(t => option(t.id, t.spec.model + ' · ' + t.object.name + ' · ' + when(t.created) + ' · #' + t.id.slice(0,8))).join('');
    popup('从本地评测任务导入',field('已完成的效果评测任务','<select id="ev-task">' + list + '</select>'),
      '选择来源和名称', () => {importTask(el('task').value);});
  };

  el('add').onclick = () => {
    const ids = [...new Set([...datasets.map(ds=>ds.id),...entries.map(r=>r.dataset)])];
    const modelNames = [...new Set(entries.filter(r=>r.scope === 'other').map(r=>r.model))];
    const input = (id,options) => '<input id="ev-input-' + id + '" required maxlength="200" autocomplete="off" list="ev-' +
      id + '-list"><datalist id="ev-' + id + '-list">' + options.map(v=>option(v,v)).join('') + '</datalist>';
    popup('手工录入其他参考值', field('模型名称',input('model',modelNames)) + field('数据集',input('ds',ids)) +
      field('分数（%）','<input required type="number" min="0" max="100" step="0.01" id="ev-score">') +
      note('同名模型的同一数据集会更新。写入前自动保存快照。'), '保存参考值', async () => {
        await api('/baselines','POST',{model:el('input-model').value.trim(), dataset:el('input-ds').value.trim(),
          score:el('score').valueAsNumber});
        await modified('other');
        feedback('已保存到其他参考值');
      });
  };

  el('copy').onclick = () => {
    popup('复制上游分数',field('上游版本','<select id="ev-copy-version">' + versions.innerHTML + '</select>') +
      field('模型','<select id="ev-copy-model"></select>') +
      field('副本名称','<input id="ev-copy-name" maxlength="200" required>') +
      note('副本保存在其他参考值中，原版和本地实测成绩保持不变。'), '复制', async () => {
        const result = await api('/official-baselines/copy','POST',{mode:'eval',version:el('copy-version').value,
          model:el('copy-model').value, name:el('copy-name').value.trim()});
        await modified('other');
        feedback('已复制 ' + result.copied + ' 条参考值');
      });
    const model = el('copy-model'), version = el('copy-version');
    model.onchange = () => {el('copy-name').value = model.value + ' · ' + version.value;};
    version.onchange = () => {
      const d = catalog().versions.find(x=>x.version === version.value);
      model.innerHTML = d.models.map(m=>option(m,m)).join('');
      model.onchange();
    };
    version.value = versions.value;
    version.onchange();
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
      return '<li><strong>' + esc(c.model) + '</strong>　' + esc(c.dataset) + '<br>' +
        esc(meta(c.before, c.before_source, c.before_updated)) + ' → ' +
        esc(meta(c.after, c.after_source, c.after_updated)) + '</li>';
    });
    return item('变化', '新增 ' + added + ' 条 · 更新 ' + changed + ' 条 · 移除 ' + removed + ' 条') +
      '<ul class="ev-changes" tabindex="0">' + rows.join('') + '</ul>';
  }

  function showUpdate(status) {
    update = status;
    render();
    const next = status.candidate, current = catalog().versions[0];
    let body = item('来源','Tencent / TokenHub-Vendor-Verifier') +
      item('最近检查',when(status.last_checked)) + item('当前默认版',versionName(current.version));
    if (!next) {
      body += note(status.error || (status.checking ? '检查仍在进行，请稍后再试。' : '没有新的效果基线。'));
      popup('检查腾讯上游更新',body);
      return;
    }
    const changes = [];
    for (const c of columnsFor(next, current, true)) {
      for (const r of next.rows) {
        const before = c.previous[r.dataset_id], after = c.scores[r.dataset_id];
        if (before !== after) changes.push({model:c.model, dataset:r.dataset, before, after});
      }
    }
    body += item('候选版本',versionName(next.version)) + item('上游提交',next.upstream.slice(0, 12));
    const added = next.models.filter(m=>!current.models.includes(m));
    const removed = current.models.filter(m=>!next.models.includes(m));
    if (added.length) body += item('新增模型',added.join('、'));
    if (removed.length) body += item('移除模型',removed.join('、'));
    body += changesHTML(changes) + note('仅更新新建效果任务的默认参考。保留原版本、历史报告和本地实测成绩。');
    popup('确认上游更新',body,'设为新任务默认版',async () => {
      const saved = await api('/official-baselines/confirm','POST',{upstream:next.upstream});
      update = null;
      await reload();
      setVersions(saved.version);
      el('diff').checked = false;
      render();
      feedback('已确认上游效果基线 ' + versionName(saved.version));
    });
  }

  el('update').onclick = () => {
    const pending = !!update?.candidate;
    withButton(el('update'),'正在检查…',() => pending
      ? api('/official-baselines/updates') : api('/official-baselines/check','POST'))
      .then(showUpdate).catch(showError);
  };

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
            if (scope === 'perf') {await refreshPerf(); await refreshPicker();}
            else await modified(scope);
            feedback('已恢复' + labels[scope] + ' · ' + when(plan.created_at));
          },() => history(scope));
        }).catch(err => {el('error').textContent = err.message; el('error').hidden = false;});
      }
    }).catch(showError);
  }

  el('history').onclick = () => history(mode);
  q('#perf-history').onclick = () => history('perf');
  return {open, imported:() => refresh('measured')};
};
