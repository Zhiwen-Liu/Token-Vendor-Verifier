window.TVVScoreLabel = function(col, id) {
  const score = col.scores[id];
  if (id !== 'msr_vtt') return score.toFixed(2) + '%';
  return String(score) + (col.cells?.get(id)?.source?.endsWith(':raw') ? ' 原始分' : ' 存档分');
};

// Shared matrix for upstream scores and local measurements.
window.TVVEvalTable = function ({grid, models, stats, hint, onCell, onSelect}) {
  const compact = window.matchMedia('(max-width: 750px)');
  const names = {official: '腾讯上游参考', measured: '本地实测基线'};
  const title = col => [col.model, col.provider].filter(Boolean).join(' · ');
  let view, selected, picker;

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }

  function visibleColumns() {
    const all = view.columns;
    if (selected) {
      const matches = all.filter(col => selected.has(col.id));
      if (matches.length) return matches;
      selected = null;
    }
    return compact.matches ? all.slice(0, 2) : all;
  }

  function chooseModels() {
    const all = view.columns;
    const draft = new Set(visibleColumns().map(col => col.id));
    const dialog = el('dialog', null, 'tvv-eval-picker');
    const heading = view.mode === 'measured' ? '选择对比的实测结果' : '选择对比模型';
    dialog.setAttribute('aria-label', heading);
    dialog.innerHTML = `
      <form>
        <div class="picker-heading"><strong></strong><button type="button" aria-label="关闭">×</button></div>
        <input type="search" placeholder="搜索模型或来源" aria-label="搜索模型或来源" autofocus>
        <div class="picker-tools">
          <button type="button" name="all">全选</button>
          <button type="button" name="clear">清空</button>
          <span role="status"></span>
        </div>
        <div class="picker-choices"></div>
        <div class="picker-actions">
          <button type="button" name="cancel">取消</button>
          <button type="submit">应用</button>
        </div>
      </form>`;
    const q = selector => dialog.querySelector(selector);
    q('strong').textContent = heading;
    const search = q('input[type=search]');
    const choices = q('.picker-choices');
    const selectAll = q('[name=all]');

    function updateCount() {
      q('[role=status]').textContent = '已选 ' + draft.size + ' / ' + all.length;
      q('[type=submit]').disabled = !draft.size;
    }

    for (const col of all) {
      const label = el('label');
      const checkbox = el('input');
      checkbox.type = 'checkbox';
      checkbox.checked = draft.has(col.id);
      checkbox.onchange = () => {
        if (checkbox.checked) draft.add(col.id);
        else draft.delete(col.id);
        updateCount();
      };
      label.append(checkbox, title(col));
      choices.append(label);
    }
    const empty = el('p', '没有匹配的模型');
    choices.append(empty);
    const labels = [...choices.querySelectorAll('label')];
    search.oninput = () => {
      const term = search.value.trim().toLowerCase();
      labels.forEach(label => { label.hidden = !label.textContent.toLowerCase().includes(term); });
      empty.hidden = labels.some(label => !label.hidden);
      selectAll.disabled = !empty.hidden;
      selectAll.textContent = term ? '全选匹配项' : '全选';
    };
    selectAll.onclick = () => {
      labels.forEach((label, i) => {
        if (!label.hidden) {
          label.firstChild.checked = true;
          draft.add(all[i].id);
        }
      });
      updateCount();
    };
    q('[name=clear]').onclick = () => {
      labels.forEach(label => { label.firstChild.checked = false; });
      draft.clear();
      updateCount();
    };
    q('.picker-heading button').onclick = q('[name=cancel]').onclick = () => dialog.close();
    q('form').onsubmit = event => {
      event.preventDefault();
      if (!draft.size) return;
      selected = draft;
      dialog.close();
      draw();
      grid.scrollLeft = 0;
      onSelect?.();
    };
    dialog.onclose = () => { dialog.remove(); if (picker === dialog) picker = null; };
    search.oninput();
    updateCount();
    document.body.append(dialog);
    picker = dialog;
    dialog.showModal();
  }

  function scoreCell(col, row) {
    const id = row.dataset_id;
    const score = col.scores[id];
    const old = col.previous?.[id];
    const td = el('td');
    if (!Number.isFinite(score)) {
      if (view.changesOnly && Number.isFinite(old)) {
        td.append(el('span', '已移除', 'score-down'));
        td.title = '上一版 ' + old.toFixed(2) + '%';
      } else {
        td.textContent = '—';
        td.setAttribute('aria-label', '缺少成绩');
      }
      return td;
    }
    if (view.changesOnly && score === old) {
      td.textContent = '·';
      td.setAttribute('aria-label', '未变化');
      return td;
    }
    const label = window.TVVScoreLabel(col, id);
    const button = el('button', id === 'msr_vtt' ? label : score.toFixed(2));
    button.type = 'button';
    button.dataset.evalScore = id;
    button.onclick = () => onCell(col, row);
    let desc = title(col) + ' ' + (row.dataset || id) + ' ' + label;
    if (view.changesOnly) {
      if (Number.isFinite(old)) {
        const delta = (score > old ? '+' : '−') + Math.abs(score - old).toFixed(2);
        button.append(el('span', delta, score > old ? 'score-up' : 'score-down'));
        button.title = '上一版 ' + old.toFixed(2) + '%';
        desc += ' 变化 ' + delta + ' 个百分点';
      } else {
        button.append(el('span', '新增', 'score-added'));
        desc += ' 新增';
      }
    }
    button.setAttribute('aria-label', desc + ' 查看详情');
    td.append(button);
    return td;
  }

  function draw() {
    if (!view) return;
    const {mode, changesOnly} = view;
    const columns = visibleColumns();
    const n = columns.length;
    const rows = view.rows.filter(({dataset_id: id}) => columns.some(col => {
      const score = col.scores[id];
      const old = col.previous?.[id];
      if (!changesOnly) return mode === 'official' || Number.isFinite(score);
      return (Number.isFinite(score) || Number.isFinite(old)) && score !== old;
    }));
    const measured = mode === 'measured';
    models.textContent = (n === view.columns.length ? '全部' : '已选') +
      (measured ? '对象' : '模型') + ' (' + n + ')';
    models.disabled = !view.columns.length;
    stats.textContent = n + (measured ? ' 组成绩' : ' 个模型') + ' · ' + rows.length + ' 个数据集';
    if (!rows.length) {
      const empty = changesOnly ? '所选模型的成绩没有变化。' : view.empty ||
        (measured ? '该来源暂无实测成绩，可从任务导入。' : '暂无参考值。');
      grid.replaceChildren(el('p', empty, 'score-empty'));
      hint.textContent = '';
      return;
    }

    const table = el('table');
    table.setAttribute('aria-label', names[mode]);
    table.style.setProperty('--score-count', n);
    const header = table.createTHead().insertRow();
    const corner = el('th', '数据集');
    corner.scope = 'col';
    corner.append(el('small', rows.some(row=>row.dataset_id==='msr_vtt')?'得分（默认 %）':'得分（%）'));
    header.append(corner);
    for (const col of columns) {
      const th = el('th');
      th.scope = 'col';
      th.title = title(col);
      th.append(el('div', col.model, 'score-model'));
      if (col.provider) {
        th.append(el('span', col.provider, col.kind === 'official_test' ? 'score-origin' : ''));
      }
      header.append(th);
    }
    const body = table.createTBody();
    for (const row of rows) {
      const tr = body.insertRow();
      const name = row.dataset || row.dataset_id;
      const label = name.replace(/^(τ²-Bench · .+) (retail|telecom|airline)$/, '$1')
        .replace('SWE-bench_Verified_Mini_Agentic', 'SWE-bench Verified Mini Agentic')
        .replace('τ²-Bench · OVERALL', 'τ²-Bench · 总分');
      const th = el('th', label);
      th.scope = 'row';
      th.title = name;
      tr.append(th);
      for (const col of columns) tr.append(scoreCell(col, row));
    }
    grid.replaceChildren(table);
    const action = {official: '版本详情', measured: '来源任务'};
    hint.textContent = changesOnly ? '差值单位为百分点，· 表示未变化，— 表示缺少成绩。' :
      '点击分数可查看' + action[mode] + '。— 表示缺少成绩。';
  }

  models.classList.add('tvv-eval-models');
  models.type = 'button';
  models.disabled = true;
  models.setAttribute('aria-haspopup', 'dialog');
  models.addEventListener('click', chooseModels);
  grid.classList.add('tvv-eval-grid');
  grid.tabIndex = 0;
  grid.setAttribute('role', 'region');
  grid.setAttribute('aria-label', '数据集与模型得分');
  compact.addEventListener('change', () => { if (!selected) draw(); });
  return {
    selection: () => selected && [...selected],
    render(next) {
      const reset = !view || view.mode !== next.mode || view.key !== next.key;
      if (reset) {
        picker?.close();
        selected = null;
        grid.scrollLeft = 0;
      }
      if (reset || view.changesOnly !== next.changesOnly) grid.scrollTop = 0;
      if (next.selection !== undefined) {
        selected = Array.isArray(next.selection) && next.selection.length ? new Set(next.selection) : null;
      }
      view = next;
      draw();
    }
  };
};
