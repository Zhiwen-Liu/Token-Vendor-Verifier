// The row set is the union of observed/planned cases. A gap is never a match.
window.TVVCompareConsistency = function ({root, rows, state, refresh, nameCell, el}) {
  const protocols = new Map([['openai', 'Chat Completions'], ['anthropic', 'Messages'], ['responses', 'Responses']]);
  const levels = {A: '严重差异', B: '一般差异', C: '历史 C 级差异'};
  const labels = {consistent: '一致', different: '不一致', inconclusive: '无法验证', not_run: '未执行', unmeasured: '未测'};
  const definitions = new Map();
  const columns = rows.map(row => {
    const cells = new Map();
    for (const item of row.data.cases) {
      definitions.set(item.id, item);
      cells.set(item.id, item);
    }
    return cells;
  });
  const all = Array.from(definitions.values());
  const available = new Set(all.map(item => item.protocol));
  if (!available.has(state.protocol)) state.protocol = '';
  if (state.onlyDiff == null) state.onlyDiff = true;
  const selected = all.filter(item => !state.protocol || state.protocol === item.protocol);
  const visible = selected.filter(item => !state.onlyDiff ||
    columns.some(column => column.get(item.id)?.status !== 'consistent'));
  const toolbar = el('div', '', 'cmp-toolbar');
  const filter = el('select');
  filter.dataset.focus = 'api-protocol';
  filter.setAttribute('aria-label', '接口协议筛选');
  filter.append(new Option('全部协议', ''));
  for (const [key, label] of protocols) {
    if (available.has(key)) filter.append(new Option(label, key));
  }
  filter.value = state.protocol;
  filter.onchange = () => { state.protocol = filter.value; state.detail = ''; refresh(); };
  const field = el('label', '协议');
  field.append(filter);
  const toggle = el('label');
  const checkbox = el('input');
  checkbox.type = 'checkbox';
  checkbox.checked = state.onlyDiff;
  checkbox.dataset.focus = 'api-only-diff';
  checkbox.setAttribute('aria-label', '仅看差异');
  checkbox.onchange = () => { state.onlyDiff = checkbox.checked; state.detail = ''; refresh(); };
  toggle.append(checkbox, '仅看差异');
  const count = el('span', '显示 ' + visible.length + ' / ' + selected.length + ' 项', 'cmp-muted');
  count.setAttribute('role', 'status');
  toolbar.append(field, toggle, count);
  root.append(toolbar);
  if (!visible.length) {
    root.append(el('p', selected.length ? '所选批次的这些用例均与原厂一致。取消「仅看差异」可查看全部。' :
      '没有可对比的接口用例。', 'cmp-note'));
    return;
  }

  const scroll = el('div', '', 'cmp-scroll cmp-interface');
  const table = el('table', '', 'cmp-table');
  table.setAttribute('aria-label', '接口差异矩阵');
  const header = table.createTHead().insertRow();
  const corner = el('th', '接口能力 / 用例');
  corner.scope = 'col';
  header.append(corner);
  for (const row of rows) {
    const heading = nameCell(row);
    heading.scope = 'col';
    header.append(heading);
  }
  const body = table.createTBody();
  for (const item of visible) {
    const tr = body.insertRow();
    const heading = el('th', item.name);
    heading.scope = 'row';
    heading.append(el('small', protocols.get(item.protocol) || item.protocol, 'cmp-sub'));
    tr.append(heading);
    rows.forEach((row, i) => {
      const cell = columns[i].get(item.id);
      const td = tr.insertCell();
      if (!cell || cell.status === 'unmeasured') {
        td.append(el('span', '未测', 'cmp-muted'));
        return;
      }
      const label = cell.status === 'different' && levels[cell.severity] ?
        levels[cell.severity] : labels[cell.status] || '无法验证';
      const key = 'api-' + item.id + '-' + row.id;
      const opened = state.detail === key;
      const button = el('button', label, 'cmp-link cmp-verdict');
      button.type = 'button';
      button.dataset.focus = key;
      button.dataset.verdict = cell.severity || cell.status;
      button.setAttribute('aria-expanded', String(opened));
      const detail = [row.provider, row.channel, row.kind === 'archive' ? row.summary : '#' + row.task_id.slice(0, 8),
        item.name, label].filter(Boolean);
      button.setAttribute('aria-label', detail.join('，') + '，查看依据');
      button.onclick = () => { state.detail = opened ? '' : key; refresh(); };
      td.append(button);
      if (cell.is_default || cell.observations?.length) {
        td.append(el('small', [cell.is_default && '默认行为',
          cell.observations?.length && '观察 ' + cell.observations.length + ' 条'
        ].filter(Boolean).join(' · '), 'cmp-sub'));
      }
      if (!opened) return;
      const panel = body.insertRow();
      panel.className = 'cmp-case-row';
      const container = panel.insertCell();
      container.colSpan = rows.length + 1;
      const info = el('div', '', 'cmp-info');
      info.append(el('strong', detail.join(' · ')),
        el('div', cell.reason || '未记录详细原因'), el('small', item.id, 'cmp-sub'));
      if (cell.differences?.length) {
        const list = el('ul');
        for (const diff of cell.differences) {
          list.append(el('li', [levels[diff.severity], diff.name, diff.diagnosis].filter(Boolean).join(' · ')));
        }
        info.append(list);
      }
      if (cell.observations?.length) {
        info.append(el('strong', '观察记录 · ' + cell.observations.length + ' 条'));
        const notes = el('ul');
        for (const record of cell.observations) {
          notes.append(el('li', [record.name, record.diagnosis].filter(Boolean).join(' · ')));
        }
        info.append(notes);
      }
      container.append(info);
    });
  }
  scroll.append(table);
  root.append(scroll, el('p', '差异按每条用例的最高等级显示。仅看差异时保留未测、未执行和无法验证项。', 'cmp-note'));
};
