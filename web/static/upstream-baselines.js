// Local status reads never contact Tencent. Only the explicit check button starts a fetch.
window.TVVUpstream = function ({mode, el, api, esc, catalog, reload, feedback, showError, withButton, popup, select}) {
  const perf = mode === 'perf';
  const moduleName = perf ? '性能' : '效果';
  const primary = perf ? 'sla_eval.py' : 'README.md';
  const path = action => '/official-baselines/' + action + '?mode=' + mode;
  const versions = () => perf ? catalog().perf_versions : catalog().versions;
  const active = () => perf ? catalog().perf_latest : catalog().latest;
  const name = v => v.replace(/^(\d{4}-\d\d-\d\d)_(\d\d)(\d\d)(\d\d)_(.+)$/, '$1 $2:$3:$4 · $5');
  const label = v => name(v) + (v === active() ? ' · 默认' : '');
  const reference = doc => 'Tencent · ' + doc.upstream.slice(0,7) + ' · ' +
    (doc.version === active() ? '新任务默认版' : doc.version === versions()[0].version ? '最新已收录版' : '历史版本');
  const when = time => new Date(time).toLocaleString('zh-CN', {hour12:false});
  const note = text => '<p class="th-note">' + esc(text) + '</p>';
  const item = (key, value) => '<div class="ev-entry"><span>' + esc(key) + '</span><strong>' + esc(value) + '</strong></div>';
  const models = doc => perf ? Object.keys(doc.admission) : doc.models;
  let status, busy = false, serial = 0, visible = false;

  function render(official = visible) {
    visible = official;
    el('update').hidden = el('message').hidden = !official;
    if (!official) return;
    el('activate').hidden = el('version').value === active();
    el('activate').disabled = busy;
    const checked = status?.last_checked;
    const pending = status?.candidate;
    const summary = busy ? '正在检查上游…' : status?.error ? '检查失败' :
      status?.checking ? '检查进行中' : status?.notice ? '上游未公开性能基准' :
      pending ? '有待确认的更新' : '';
    el('status').textContent = '默认版 ' + name(active()) + '　·　' +
      (checked ? '上次检查 ' + when(checked) : '尚无检查记录') + (summary ? '　·　' + summary : '');
    el('review').hidden = busy || !(checked || pending || status?.error);
    el('review').textContent = status?.error ? '查看原因' : pending ? '查看更新' : '查看核验结果';
  }

  function diffTable(rows, left, right) {
    const body = rows.map(r => '<tr><th scope="row">' + esc(r.model) + '<small>' + esc(r.item) + '</small></th>' +
      '<td>' + esc(r.before ?? '—') + '</td><td>' + esc(r.after ?? '—') + '</td></tr>');
    return '<div class="up-changes" tabindex="0"><table><thead><tr><th>模型 / 指标</th><th>' + esc(left) +
      '</th><th>' + esc(right) + '</th></tr></thead><tbody>' + body.join('') + '</tbody></table></div>';
  }

  // Compare the complete releases regardless of the user's model and input filters.
  function differences(current, next) {
    const before = models(current), after = models(next);
    const added = after.filter(m => !before.includes(m));
    const removed = before.filter(m => !after.includes(m));
    const changes = [];
    function record(model, metric, a, b) {
      if (a !== b) changes.push({model, item:metric, before:a, after:b});
    }
    const metrics = ['TPS P50 (token/s)', 'TPS P5 (token/s)', 'TTFT P50 (秒)', 'TTFT P95 (秒)'];
    const datasets = perf ? [] : new Map([...current.rows, ...next.rows].map(r => [r.dataset_id, r.dataset]));
    for (const model of new Set([...after, ...before])) {
      if (perf) {
        for (const [band, title] of Object.entries(catalog().bands)) {
          metrics.forEach((m, i) => record(model, title + ' · ' + m,
            current.admission[model]?.[band]?.[i], next.admission[model]?.[band]?.[i]));
        }
      } else {
        const score = (doc, id) => doc.rows.find(r => r.dataset_id === id)?.scores[model];
        for (const [id, title] of datasets) record(model, title + ' (%)', score(current,id), score(next,id));
      }
    }
    const plus = changes.filter(c => c.before == null).length;
    const minus = changes.filter(c => c.after == null).length;
    return (added.length ? item('新增模型',added.join('、')) : '') +
      (removed.length ? item('移除模型',removed.join('、')) : '') +
      item('指标变化', '新增 ' + plus + ' · 更新 ' + (changes.length - plus - minus) + ' · 移除 ' + minus) +
      (changes.length ? diffTable(changes, '当前默认版', '目标版本') : '');
  }

  function audit(excel, checkedSha) {
    if (!excel) return note('本次没有 Excel 核验结果。');
    const rows = excel.differences || [];
    const url = checkedSha && excel.path && 'https://github.com/Tencent/TokenHub-Vendor-Verifier/blob/' +
      encodeURIComponent(checkedSha) + '/' + excel.path.split('/').map(encodeURIComponent).join('/');
    return '<div class="up-excel"><strong>Excel 辅助核验</strong>' +
      (url ? '<a target="_blank" rel="noopener noreferrer" href="' + esc(url) + '">查看原表 ↗</a>' : '') +
      (excel.changed === true ? note('Excel 文件较上次有变化。') : '') + note(excel.summary) +
      (rows.length ? '<details><summary>查看 ' + rows.length + ' 项差异</summary>' +
        diffTable(rows.map(r => ({...r, before:r.primary, after:r.excel})), primary, 'Excel') + '</details>' : '') +
      note('Excel 仅供核验，不会补齐或覆盖基线。') + '</div>';
  }

  function preview(target) {
    const switching = !!target;
    const next = target || status.candidate;
    const current = versions().find(d => d.version === active());
    let html = item('数据来源', '腾讯上游 · ' + primary) + item('当前默认版', name(current.version));
    if (!switching) {
      if (status.last_checked) html += item('最近检查',when(status.last_checked));
      if (status.checked_sha) html += item('检查的提交',status.checked_sha.slice(0,12));
      if (status.error || status.checking) {
        const result = status.error ? '检查失败，默认版保持不变。' + status.error : '检查仍在进行，请稍后再试。';
        popup(moduleName + '基线检查结果',html + note(result));
        return;
      }
      if (status.notice) {
        html += note(status.notice + '继续使用当前默认版。') + audit(status.excel, status.checked_sha);
        popup('上游未公开性能基准',html);
        return;
      }
      if (!next) {
        const newest = versions()[0].version;
        html += item('最新已收录版',name(newest)) + note('没有需要确认的' + moduleName + '基线更新。' +
          (newest !== current.version ? '如需使用最新已收录版，请在上游版本中选中它并设为默认。' : ''));
        popup(moduleName + '基线检查结果',html + audit(status.excel, status.checked_sha));
        return;
      }
    }
    html += item(switching ? '所选版本' : '候选版本', name(next.version)) + differences(current, next) +
      (switching ? '' : audit(status.excel, status.checked_sha)) +
      note('仅更改新建' + moduleName + '任务的默认参考。保留所有版本、历史报告和本地实测。');
    const action = switching ? 'activate' : 'confirm';
    const payload = switching ? {version:next.version} : {upstream:next.upstream};
    popup(switching ? '切换默认' + moduleName + '基线' : '确认' + moduleName + '基线更新', html, '设为新任务默认版', async () => {
      const saved = await api(path(action),'POST',{...payload, current:current.version});
      try { await reload(); }
      catch (err) {
        showError(new Error('默认版本已更改，但未能读取版本列表，请刷新页面。' + err.message));
        return;
      }
      select(saved.version);
      feedback('新建' + moduleName + '任务默认使用 ' + name(saved.version));
      await read();
    });
  }

  async function read(check = false) {
    if (busy) return;
    const id = ++serial;
    busy = check;
    render();
    try {
      const result = check ? await withButton(el('update'),'正在检查…',() => api(path('check'),'POST')) :
        await api(path('updates'));
      if (id !== serial) return;
      status = result;
      if (status.current && status.current !== active()) {
        await reload();
        if (id !== serial) return;
        select(active());
      }
      if (check && el('update').getClientRects().length && !document.querySelector('dialog[open]')) preview();
    } catch (err) {
      if (id !== serial) return;
      status = {error:err.message};
      showError(err);
    } finally {
      if (id === serial) {
        busy = false;
        render();
      }
    }
  }

  el('update').onclick = () => read(true);
  el('review').onclick = () => preview();
  el('activate').onclick = () => preview(versions().find(d => d.version === el('version').value));
  return {read, render, name, label, reference, active, versions};
};
