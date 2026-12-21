// A column is one supplier run. Only the selected original provider is shared.
window.TVVCompareConsistency = function ({
  root, rows, comparison, manual, changeReference, openReport, displayDate, state, el
}) {
  const protocols = new Map([['openai', 'Chat Completions'], ['anthropic', 'Messages'], ['responses', 'Responses']]);
  const labels = {A:'严重差异', B:'一般差异', consistent:'一致', inconclusive:'无法验证', not_run:'未执行', unmeasured:'未测', observation:'观察'};
  const scopes = [['diff','仅看差异'], ['A','仅看严重差异'], ['inconclusive','无法验证'], ['all','全部用例']];
  const source = comparison.references.find(r => r.id === comparison.reference);
  const sourceName = ref => (ref.kind === 'archive' ? '原厂 API 存档 · ' : '历史任务 · ') + ref.label;

  function verdict(cell) {
    if (!cell || cell.status === 'unmeasured') return 'unmeasured';
    if (cell.status === 'different' && ['A','B'].includes(cell.severity)) return cell.severity;
    if (['consistent','not_run','observation'].includes(cell.status)) return cell.status;
    return 'inconclusive';
  }
  function button(text, key, click, cls = 'cmp-link') {
    const control = el('button', text, cls);
    control.type = 'button';
    control.dataset.focus = key;
    control.onclick = click;
    return control;
  }
  function select(name, options, value, change) {
    const control = el('select');
    control.setAttribute('aria-label', name);
    control.dataset.focus = name;
    for (const [id, text] of options) control.append(new Option(text, id));
    control.value = value;
    control.onchange = () => change(control.value);
    return control;
  }
  const timestamp = row => [row.channel && '渠道 ' + row.channel, displayDate(row.created)].filter(Boolean).join(' · ');
  const batches = rows.map(row => {
    const duplicate = rows.some(other => other !== row && other.provider === row.provider && timestamp(other) === timestamp(row));
    const when = timestamp(row) + (duplicate ? ' · #' + row.task_id.slice(0,8) : '');
    const cells = new Map(row.data.cases.map(item => [item.id, item]));
    const counts = {consistent:0, A:0, B:0, inconclusive:0};
    for (const cell of cells.values()) {
      const level = verdict(cell);
      if (Object.hasOwn(counts, level)) counts[level]++;
    }
    return {row, when, name:row.provider + ' · ' + when, cells, counts};
  });
  function batchHeading(batch, scope) {
    const heading = el('th', batch.row.provider);
    heading.scope = scope;
    if (batch.row.retest) heading.append(' ', el('span','复测','cmp-mark'));
    heading.append(el('small', batch.when, 'cmp-sub'));
    return heading;
  }

  // Keep one row per case. A reference-only case cannot tell us about any supplier.
  const cases = new Map();
  for (const {cells} of batches) {
    for (const item of cells.values()) {
      if (verdict(item) !== 'unmeasured' && !cases.has(item.id)) cases.set(item.id, item);
    }
  }
  const all = Array.from(cases.values(), item => {
    const entries = batches.map(batch => batch.cells.get(item.id));
    const terms = [item.id, item.name, protocols.get(item.protocol), item.protocol];
    for (const entry of entries) {
      for (const field of entry?.fields || []) terms.push(field.id, field.name);
      for (const diff of entry?.differences || []) terms.push(diff.name);
    }
    return {item, entries, levels:entries.map(verdict), search:terms.join(' ').toLowerCase()};
  });
  const available = new Set(all.map(({item}) => item.protocol).filter(Boolean));
  if (!available.has(state.protocol)) state.protocol = '';
  if (!scopes.some(([key]) => key === state.scope)) state.scope = 'diff';
  if (!batches.some(b => b.row.id === state.batch)) state.batch = '';

  function resetDetail() {
    state.detail = '';
    state.proof = false;
  }
  function switchReference(id) {
    resetDetail();
    changeReference(id);
  }
  const overview = el('section', '', 'cmp-paper');
  const referenceBar = el('div', '', 'cmp-toolbar cmp-api-reference');
  const referenceLabel = ref => sourceName(ref) + ' · 可比合计 ' + ref.coverage + ' 项';
  const references = comparison.references.map(ref => [ref.id,
    referenceLabel(ref) + (ref.id === comparison.recommended ? '（推荐）' : '')]);
  const reference = select('原厂对照', references, comparison.reference, switchReference);
  reference.id = 'cmp-api-source';
  // Native selects truncate the capture time and coverage on narrow screens.
  const picker = el('div', '', 'cmp-api-source');
  const current = el('span', referenceLabel(source));
  current.setAttribute('aria-hidden', 'true');
  picker.append(reference, current);
  const label = el('label', '原厂对照');
  label.htmlFor = reference.id;
  referenceBar.append(label, picker, manual ?
    button('恢复自动推荐', 'api-auto', () => switchReference('')) : el('span', '自动推荐', 'cmp-good'),
    el('span', '离线重算 · 0 请求', 'cmp-muted'));

  const summaryScroll = el('div', '', 'cmp-api-overview');
  const summary = el('table', '', 'cmp-api-summary');
  summary.setAttribute('aria-label', '对比总览');
  const columns = summary.createTHead().insertRow();
  for (const title of ['供应商 / 批次','可比 / 已测','一致','严重差异','一般差异','无法验证']) {
    const th = el('th', title);
    th.scope = 'col';
    columns.append(th);
  }
  const summaryBody = summary.createTBody();
  const totals = [];
  for (const batch of batches) {
    const {counts, row, name} = batch;
    const tr = summaryBody.insertRow();
    tr.dataset.batchId = row.id;
    tr.append(batchHeading(batch, 'row'));
    const comparable = counts.consistent + counts.A + counts.B;
    tr.insertCell().append(String(comparable), el('span', ' / ' + (comparable + counts.inconclusive), 'cmp-muted'));
    tr.insertCell().append(el('span', counts.consistent, 'cmp-good'));
    for (const level of ['A','B','inconclusive']) {
      const td = tr.insertCell();
      if (!counts[level]) {
        td.append(el('span', '0', 'cmp-muted'));
        continue;
      }
      const control = button(counts[level], 'count-' + row.id + '-' + level, () => {
        const off = state.batch === row.id && state.level === level;
        state.batch = off ? '' : row.id;
        state.level = off ? '' : level;
        scope.value = state.scope = off || level === 'B' ? 'diff' : level;
        protocol.value = state.protocol = '';
        search.value = state.query = '';
        filter();
        if (bar.getBoundingClientRect().top > window.innerHeight - 180) bar.scrollIntoView({block:'start'});
      }, 'cmp-link cmp-api-count');
      control.dataset.summary = level;
      control.setAttribute('aria-label', '查看' + name + '的' + counts[level] + '项' + labels[level]);
      totals.push({control, id:row.id, level});
      td.append(control);
    }
  }
  summaryScroll.append(summary);
  overview.append(referenceBar, summaryScroll);

  const matrix = el('section', '', 'cmp-paper');
  const bar = el('div', '', 'cmp-toolbar cmp-api-bar');
  const count = el('span', '', 'cmp-muted');
  count.setAttribute('role', 'status');
  const protocol = select('接口协议筛选', [['','全部协议'], ...Array.from(available, key => [key, protocols.get(key) || key])],
    state.protocol, value => { state.protocol = value; filter(); });
  const scope = select('展示范围', scopes, state.scope, value => {
    state.batch = '';
    state.scope = value;
    filter();
  });
  const search = el('input');
  search.type = 'search';
  search.placeholder = '搜索用例或字段';
  search.setAttribute('aria-label', search.placeholder);
  search.dataset.focus = 'api-search';
  search.value = state.query || '';
  search.oninput = () => { state.query = search.value; filter(); };
  const controls = el('div', '', 'cmp-toolbar cmp-api-filters');
  controls.append(protocol, scope, search);
  bar.append(el('h3','差异明细'), count, controls);
  const active = el('div', '', 'cmp-api-active');
  const scroll = el('div', '', 'cmp-scroll cmp-interface');
  matrix.append(bar, active, scroll);
  root.append(overview, matrix);

  function evidence(batch, cell, close) {
    const info = el('section', '', 'cmp-info');
    const title = el('div', '', 'cmp-toolbar');
    const result = el('strong', labels[verdict(cell)]);
    result.dataset.verdict = verdict(cell);
    title.append(el('strong', cell.name), result, button('收起 ×', 'api-close', close));
    info.append(title);
    const fields = cell.fields || [];
    const main = fields.find(f => verdict(f) === verdict(cell)) || fields[0];
    const reason = cell.status === 'different' ? '本用例的字段差异 · ' + cell.reason :
      cell.reason === 'B 与 A 的已比较行为一致' ? '该批次与原厂的已比较行为一致' : cell.reason;
    const reasons = new Set([reason, main?.diagnosis]);
    for (const reason of reasons) if (reason) info.append(el('div', reason));

    const pair = el('div', '', 'cmp-api-pair');
    const sample = (name, value, origin) => {
      const panel = el('div', '', 'cmp-api-sample');
      panel.append(el('span', name, 'cmp-muted'));
      if (main) panel.append(el('strong', value || '未记录'));
      panel.append(el('span', origin, 'cmp-muted'));
      pair.append(panel);
    };
    if (main) info.append(el('strong', main.name || main.id));
    sample('原厂对照', main?.reference, sourceName(source));
    sample(batch.row.provider + ' · ' + timestamp(batch.row), main?.candidate, batch.row.summary + ' · #' + batch.row.task_id.slice(0,8));
    info.append(pair);

    const other = (cell.differences || []).filter(d => d.name !== main?.name || (d.diagnosis && !reasons.has(d.diagnosis)));
    if (other.length || cell.observations?.length) {
      const list = el('ul');
      for (const d of other) list.append(el('li', [labels[d.severity], d.name, d.diagnosis].filter(Boolean).join(' · ')));
      for (const d of cell.observations || []) list.append(el('li', ['观察', d.name, d.diagnosis].filter(Boolean).join(' · ')));
      info.append(list);
    }
    if (fields.length) {
      const proof = el('details');
      proof.open = !!state.proof;
      proof.ontoggle = () => { if (proof.isConnected) state.proof = proof.open; };
      proof.append(el('summary', '核对字段证据'));
      for (const field of fields) {
        const item = el('div', '', 'cmp-api-field');
        item.append(el('strong', [field.name, field.id, labels[verdict(field)]].filter(Boolean).join(' · ')));
        const values = el('div', '', 'cmp-api-pair');
        for (const [name, text] of [['原厂对照',field.reference], [batch.row.provider,field.candidate]]) {
          const side = el('div', '', 'cmp-api-sample');
          side.append(el('span',name,'cmp-muted'), el('code',text || '未记录'));
          values.append(side);
        }
        item.append(values);
        if (field.diagnosis) item.append(el('div',field.diagnosis));
        proof.append(item);
      }
      info.append(proof);
    }
    const foot = el('div', '', 'cmp-toolbar');
    foot.append(el('span', cell.id, 'cmp-muted'), button('查看原任务', 'api-report', () => openReport(batch.row)));
    info.append(foot);
    return info;
  }

  function renderTable(visible) {
    const table = el('table', '', 'cmp-table');
    table.setAttribute('aria-label', '接口差异矩阵');
    const header = table.createTHead().insertRow();
    const corner = el('th', '用例 / 协议');
    corner.scope = 'col';
    header.append(corner);
    for (const batch of batches) {
      const th = batchHeading(batch, 'col');
      if (state.batch === batch.row.id) th.classList.add('cmp-api-focus');
      header.append(th);
    }
    const body = table.createTBody();
    let opened;
    function toggle(tr, control, batch, cell) {
      const same = opened === control;
      if (opened) {
        opened.setAttribute('aria-expanded', 'false');
        opened.closest('tr').classList.remove('is-open');
        body.querySelector('.cmp-case-row').remove();
        opened = null;
        resetDetail();
      }
      if (same) return;
      opened = control;
      state.detail = control.dataset.focus;
      control.setAttribute('aria-expanded', 'true');
      tr.classList.add('is-open');
      const panel = el('tr', '', 'cmp-case-row');
      const container = panel.insertCell();
      container.colSpan = batches.length + 1;
      container.append(evidence(batch, cell, () => { control.click(); control.focus(); }));
      tr.after(panel);
    }
    for (const {item, entries, levels} of visible) {
      const tr = body.insertRow();
      tr.dataset.caseId = item.id;
      const heading = el('th', item.name);
      heading.scope = 'row';
      heading.append(el('small', [protocols.get(item.protocol) || item.protocol, item.is_default && '默认行为'].filter(Boolean).join(' · '), 'cmp-sub'));
      tr.append(heading);
      batches.forEach((batch, i) => {
        const level = levels[i], cell = entries[i];
        const td = tr.insertCell();
        if (level === 'unmeasured') {
          td.append(el('span', labels[level], 'cmp-muted'));
          return;
        }
        const key = 'api-' + item.id + '-' + batch.row.id;
        const control = button(labels[level], key, () => toggle(tr, control, batch, cell), 'cmp-link cmp-verdict');
        control.dataset.verdict = level;
        control.setAttribute('aria-label', [batch.name,item.name,labels[level],'查看依据'].join('，'));
        control.setAttribute('aria-expanded', 'false');
        td.append(control);
        if (state.detail === key) toggle(tr, control, batch, cell);
      });
    }
    return table;
  }

  // Keep controls mounted during search so IME composition and focus survive.
  function filter(reset = true) {
    if (reset) resetDetail();
    for (const {control,id,level} of totals) {
      control.setAttribute('aria-pressed', String(state.batch === id && state.level === level));
    }
    const index = batches.findIndex(b => b.row.id === state.batch);
    active.replaceChildren();
    if (index >= 0) {
      active.append(button(batches[index].name + ' · ' + labels[state.level] + '　×', 'api-remove', () => {
        state.batch = '';
        scope.value = state.scope = 'diff';
        filter();
        scope.focus();
      }, 'cmp-button'));
    }
    const query = search.value.trim().toLowerCase();
    const selected = all.filter(({item}) => !state.protocol || item.protocol === state.protocol);
    const visible = selected.filter(({levels, search}) => {
      if (!search.includes(query)) return false;
      if (index >= 0) return levels[index] === state.level;
      if (state.scope === 'diff') return levels.some(k => k === 'A' || k === 'B');
      return state.scope === 'all' || levels.includes(state.scope);
    });
    count.textContent = visible.length + ' / ' + selected.length + ' 项';
    if (visible.length) {
      scroll.replaceChildren(renderTable(visible));
      // On a phone the requested batch may be beyond the first visible column.
      if (index >= 0) {
        const target = scroll.querySelector('.cmp-api-focus').getBoundingClientRect();
        const left = scroll.querySelector('th').getBoundingClientRect().right;
        if (target.left < left || target.right > scroll.getBoundingClientRect().right) {
          scroll.scrollLeft += target.left - left;
        }
      }
      return;
    }
    const empty = el('div', all.length ? '当前条件下没有匹配的用例。' : '没有可展示的接口用例。', 'cmp-note');
    if (all.length) empty.append(button('查看全部用例', 'api-show-all', () => {
      state.batch = '';
      scope.value = state.scope = 'all';
      protocol.value = state.protocol = '';
      search.value = state.query = '';
      filter();
      scope.focus();
    }));
    scroll.replaceChildren(empty);
  }
  filter(false);
};
