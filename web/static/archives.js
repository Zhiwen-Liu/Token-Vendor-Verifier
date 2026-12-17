/* View of saved evidence. Task history and live configurations have separate entry points. */
window.TVVArchiveManager = function({root, esc, shortDate, protocolOrder, fmtTokens}) {
  const picker = root.querySelector('#web-arc-model');
  const models = root.querySelector('#web-arc-model-options');
  const cards = root.querySelector('#web-bl-interface-cards');
  const model = a => a.standard_model?.trim() || a.model?.trim() || '';
  const key = a => model(a).toLowerCase();
  const source = a => !a.mixed && ['official', 'vendor'].includes(a.source_kind) ? a.source_kind : 'pending';
  const target = a => [...new Set([a.provider_name !== 'unknown' && a.provider_name, a.object_name, a.channel].filter(Boolean))].join(' · ');
  const lastCapture = a => Object.keys(a.case_statuses || {}).length ? shortDate(a.last_captured_at) : '尚未采集';
  const button = (id, action, label, style = '') =>
    `<button type="button" class="th-task-action ${style}" data-arc-${action}="${esc(id)}">${label}</button>`;
  const optionLabel = a => [...new Set([a.name, target(a), a.model, lastCapture(a)].filter(Boolean))].join(' · ');

  function row(a, protocols) {
    const kind = source(a);
    const warnings = [
      a.mixed && '混合来源',
      a.stale_count && '规则变更 ' + a.stale_count,
      a.incomplete_count && '不完整 ' + a.incomplete_count,
      a.expired_count && '超过 30 天 ' + a.expired_count,
    ].filter(Boolean).map(w => `<span class="th-arc-badge is-warn">${esc(w)}</span>`).join(' ');
    const protocolSummary = protocolOrder.map(p => {
      const cov = a.protocol_coverage?.[p];
      if (!cov?.total) return '';
      return `<span>${esc(protocols[p] || p)} <b>${cov.valid}/${cov.total}</b></span>`;
    }).join('');
    const id = esc(a.id);
    const mainAction = kind === 'vendor' ? button(a.id, 'against', '对比原厂')
      : kind === 'official' ? button(a.id, 'refresh', '更新')
      : !a.mixed ? button(a.id, 'edit', '确认来源') : '';
    const info = [target(a), a.model && '请求模型 ' + a.model, a.profile_name, a.notes].filter(Boolean).join(' · ');
    return `<tr data-arc-card="${id}">
      <th scope="row"><strong>${esc(a.name)}</strong><small>${esc(target(a) || '未指定测试对象')}</small>
        ${a.model && a.model !== model(a) ? `<small>请求模型 ${esc(a.model)}</small>` : ''}${warnings}</th>
      <td class="arc-protocols" data-label="协议">${protocolSummary}</td>
      <td data-label="有效覆盖"><strong>${a.valid_count} / ${a.total_catalog}</strong><small>${esc(a.profile_name)}</small></td>
      <td data-label="最近采集">${esc(lastCapture(a))}</td>
      <td data-label="版本"><button type="button" class="th-task-action" data-arc-versions="${id}" title="版本历史包含当前和历史非空证据集">版本历史 (${a.version_count})</button></td>
      <td><div class="arc-tools">
        <button type="button" class="th-task-action" data-arc-expand="${id}" aria-expanded="false" aria-controls="arc-detail-${id}">查看</button>
        ${mainAction}
        ${button(a.id, 'fill-gaps', '补全')}
      </div></td>
    </tr>
    <tr id="arc-detail-${id}" class="arc-detail" hidden><td colspan="6">
      <p class="th-note">${esc(info)} · 累计记录 ${esc(fmtTokens(a.total_tokens))} tokens</p>
      <div class="arc-tools">
        ${button(a.id, 'edit', '编辑存档')}
        ${kind !== 'official' ? button(a.id, 'refresh', '更新') : ''}
        ${button(a.id, 'use-compare', '作为实时比对基准')}
        ${button(a.id, 'offline', '自选离线互比')}
        ${button(a.id, 'clone', '另存快照')}
        <a class="th-task-action" href="/api/interface/archives/${encodeURIComponent(a.id)}/export" download>导出</a>
        ${button(a.id, 'delete', '删除存档', 'th-task-delete')}
      </div>
      <div data-arc-cases="${id}"></div>
    </td></tr>`;
  }

  function group(rows, protocols, kind, label, empty) {
    const list = rows.filter(a => source(a) === kind);
    if (kind === 'pending' && !list.length) return '';
    const note = kind === 'pending'
      ? '请核对后确认来源。混合来源存档请查看逐项证据，不能用于对比原厂。'
      : kind === 'vendor' ? '对比原厂仅使用已存证据，不消耗 Token。' : '按协议展示有效用例数与套件总数。';
    return `<section class="arc-group" data-arc-group="${kind}" aria-label="${label}">
      <header><h3>${label} <span>${list.length}</span></h3><small>${note}</small></header>
      ${list.length ? `<table class="arc-list" aria-label="${label}">
        <thead><tr><th scope="col">存档 / ${kind === 'vendor' ? '供应商' : '测试对象'}</th>
        <th scope="col">协议</th><th scope="col">有效覆盖</th><th scope="col">最近采集</th>
        <th scope="col">版本</th><th scope="col">操作</th></tr></thead>
        <tbody>${list.map(a => row(a, protocols)).join('')}</tbody></table>`
        : `<p class="th-empty">${empty}</p>`}
    </section>`;
  }

  function render(archives, protocols, focusId) {
    const focus = archives.find(a => a.id === focusId);
    const previous = focus ? key(focus) : picker.disabled ? null : picker.value;
    const names = new Map();
    for (const a of archives) if (!names.has(key(a))) names.set(key(a), model(a));
    const entries = [...names].sort((a,b) => a[1].localeCompare(b[1], 'zh', {numeric:true}));
    models.replaceChildren(...entries.filter(([,m]) => m).map(([,m]) => new Option(m, m)));
    picker.replaceChildren(...entries.map(([k,m]) => new Option(m || '未指定模型', k)));
    picker.disabled = !archives.length;
    if (!archives.length) {
      picker.add(new Option('暂无已存档模型', ''));
      cards.innerHTML = '<div class="arc-group th-empty"><h3>还没有接口存档</h3><p>已有测试结果可从历史任务导入。保存后会按模型分为原厂 API 存档和供应商实测存档。</p></div>';
      return;
    }
    picker.value = names.has(previous) ? previous : key(archives[0]);
    const rows = archives.filter(a => key(a) === picker.value);
    cards.innerHTML = group(rows, protocols, 'official', '原厂 API 存档', '该模型还没有原厂 API 存档。')
      + group(rows, protocols, 'vendor', '供应商实测存档', '该模型还没有供应商实测存档。')
      + group(rows, protocols, 'pending', '待确认来源', '');
  }

  // A catalog match is a preview. The server rechecks both sources and reconstructs the evidence.
  function officialChoices(archives, vendor) {
    if (!vendor || source(vendor) !== 'vendor' || !key(vendor)) return [];
    return archives.filter(a => a.id !== vendor.id && source(a) === 'official' &&
      key(a) === key(vendor) && a.profile === vendor.profile).map(a => {
      const common = Object.entries(a.case_statuses).filter(([id,s]) =>
        s.status === 'valid' && vendor.case_statuses[id]?.status === 'valid');
      const older = common.filter(([id,s]) => s.expired || vendor.case_statuses[id].expired).length;
      return {archive:a, count:common.length, older};
    }).filter(item => item.count);
  }

  function comparison(archives, vendor) {
    const options = officialChoices(archives, vendor);
    const choices = options.map(({archive, count, older}) =>
      `<option value="${esc(archive.id)}" data-count="${count}" data-older="${older}">${esc(optionLabel(archive))} · 共同有效 ${count} 项</option>`).join('');
    return `<h3>对比原厂 · ${esc(model(vendor) || '未指定模型')}</h3>
      <p class="th-note">供应商实测 B　${esc(optionLabel(vendor))}</p>
      ${choices ? `<label class="th-field th-space">原厂 API 存档 A<select id="arc-official">
        ${options.length > 1 ? '<option value="">请选择原厂存档</option>' : ''}${choices}
      </select></label><p id="arc-common" class="th-note" role="status"></p>
      <p class="th-note">只对比校验通过的共同用例，报告保存在「结论与历史」。全程离线，0 次模型请求。</p>`
        : '<p class="th-notice">没有可用的原厂存档。请核对双方的标准模型和测试套件，并确保至少有一项共同有效的用例。</p>'}
      <div class="th-save-row">
        ${choices ? `<button type="button" class="th-save-button" data-arc-run-official="${esc(vendor.id)}" ${options.length > 1 ? 'disabled' : ''}>生成离线报告</button>` : ''}
        <button type="button" class="th-link-button" id="web-arc-dlg-close">关闭</button>
      </div>`;
  }

  function showSelection() {
    const select = root.querySelector('#arc-official');
    if (!select) return;
    const {count, older} = select.selectedOptions[0].dataset;
    root.querySelector('[data-arc-run-official]').disabled = !select.value;
    const note = root.querySelector('#arc-common');
    note.textContent = count ? `共同有效 ${count} 项${Number(older) ? '，其中 ' + older + ' 项证据已超过 30 天' : ''}` : '';
  }

  return {render, key, officialChoices, comparison, showSelection, selectedModel:() => picker.value ? picker.selectedOptions[0]?.text : ''};
};
