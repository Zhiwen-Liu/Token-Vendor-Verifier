// All selections and score details are transient. Changing the reference never
// changes the baseline that was recorded in the original evaluation report.
window.TVVCompareEval = function ({root, rows, reference, state, refresh, nameCell, el, columns}) {
  const scores = new Map();
  const names = new Map();
  const ordered = [...rows.filter(r => r.kind !== 'upstream'), ...rows.filter(r => r.kind === 'upstream')];
  for (const item of ordered) {
    scores.set(item.id, new Map(item.data.scores.map(x => [x.id, x])));
    for (const x of item.data.scores) if (!names.has(x.id)) names.set(x.id, x.name);
  }
  const preferred = ['mmlu_pro', 'gpqa_diamond', 'hle', 'simple_qa'];
  const ids = [...new Set([...preferred.filter(k => names.has(k)), ...names.keys()])];
  const measured = ids.filter(id => rows.some(r => r.kind !== 'upstream' && scores.get(r.id).has(id)));
  let chosen = (state.datasets || []).filter(id => names.has(id));
  if (!chosen.length) chosen = measured.slice(0, 4);
  state.datasets = chosen;

  const toolbar = el('div', '', 'cmp-toolbar');
  toolbar.append(columns('选择数据集', ids.map(id => ({id, label:names.get(id)})), chosen, next => {
    state.datasets = next;
    refresh();
  }));
  root.append(toolbar);
  if (!chosen.some(id => rows.filter(item => Number.isFinite(scores.get(item.id).get(id)?.score)).length > 1)) {
    root.append(el('p', '当前列没有两份可同时查看的成绩，请切换数据集或调整批次。', 'cmp-note'));
  }

  function mismatch(item, value, base) {
    if (!Number.isFinite(base?.score)) return base?.problem ? '对照无分数' : '对照未测';
    if (value.unit !== '%' || base.unit !== '%') return '非百分制';
    if (item.data.archived || reference.data.archived) return '缺少评测配置';
    if (value.skipped || base.skipped) return '存在跳题';
    if (value.samples == null || value.skipped == null || value.repeats == null) return '口径未知';
    if (reference.kind === 'upstream') {
      // Published scores have no local sample/engine identity. Compare default
      // runs only, and respect subset restrictions in the upstream table.
      if (value.limit) return '限制了题量';
      if (value.repeats !== value.default_repeats) return '自定义重复次数';
      if (value.id === 'longbench_v2' && value.subsets.join(',').toLowerCase() !== 'short') return '上游仅 Short';
      if (value.id === 'tau2_bench' && value.subsets.length &&
          value.subsets.join(',') !== 'airline,retail,telecom') return '上游为整体成绩';
      return '';
    }
    if (base.samples == null || base.skipped == null || base.repeats == null) return '对照口径未知';
    if (value.judge_key !== base.judge_key) return '裁判不同';
    if (value.repeats !== base.repeats) return '重复次数不同';
    if (value.limit !== base.limit) return '题量限制不同';
    if (value.samples !== base.samples) return '样本量不同';
    if (value.scope !== base.scope) return '子集不同';
    if (value.metric !== base.metric) return '指标不同';
    if (item.data.rules !== reference.data.rules || item.data.evalscope !== reference.data.evalscope) {
      return '评测版本不同';
    }
    return '';
  }

  function gap(item, value) {
    if (!reference || item.id === reference.id) return null;
    const base = scores.get(reference.id).get(value.id);
    const problem = mismatch(item, value, base);
    if (problem) return {text:problem, explanation:problem + '，不计算差值'};
    const d = Math.round(value.score * 100) - Math.round(base.score * 100);
    const text = (d > 0 ? '+' : d < 0 ? '−' : '') + (Math.abs(d) / 100).toFixed(2);
    return {text, style:d > 0 ? 'cmp-good' : d < 0 ? 'cmp-bad' : '',
      explanation:'相对' + reference.provider + ' ' + text + ' 个百分点'};
  }

  const wrapper = el('div', '', 'cmp-scroll');
  const table = el('table', '', 'cmp-table');
  table.setAttribute('aria-label', '效果评测批次对比');
  const head = table.createTHead().insertRow();
  for (const label of ['测试批次', ...chosen.map(id => names.get(id))]) {
    const th = el('th', label);
    th.scope = 'col';
    head.append(th);
  }
  const body = table.createTBody();
  let detail;
  for (const item of rows) {
    const tr = body.insertRow();
    if (item.id === reference?.id) tr.className = 'cmp-reference';
    tr.append(nameCell(item));
    for (const id of chosen) {
      const td = tr.insertCell();
      const value = scores.get(item.id).get(id);
      if (!Number.isFinite(value?.score)) {
        td.append(el('span', value?.problem || '未测', 'cmp-muted'));
        continue;
      }
      const active = state.detail?.item === item.id && state.detail.dataset === id;
      const formatted = value.unit === '%' ? value.score.toFixed(2) + '%' : value.score + ' ' + value.unit;
      const button = el('button', formatted, 'cmp-link cmp-score');
      button.type = 'button';
      button.dataset.focus = 'eval-score-' + item.id + '-' + id;
      button.setAttribute('aria-expanded', String(active));
      if (active) button.setAttribute('aria-controls', 'cmp-eval-detail');
      button.setAttribute('aria-label', [item.provider, item.channel, item.created, value.name, formatted,
        active ? '收起详情' : '查看详情'].filter(Boolean).join(' · '));
      button.onclick = () => {
        state.detail = active ? null : {item:item.id, dataset:id};
        refresh();
      };
      td.append(button);
      const change = gap(item, value);
      if (change) td.append(el('span', change.text, 'cmp-sub ' + (change.style || '')));
      if (active) detail = {item, value, formatted, change, button};
    }
  }
  wrapper.append(table);
  root.append(wrapper);

  if (detail) {
    const {item, value, formatted, change, button} = detail;
    const info = el('div', '', 'cmp-info');
    info.id = 'cmp-eval-detail';
    info.setAttribute('aria-live', 'polite');
    const title = [item.provider, item.channel && '渠道 ' + item.channel, value.name, formatted].filter(Boolean);
    info.append(el('strong', title.join(' · ')));
    if (item.data.archived) {
      info.append(el('div', '保留的本地实测基线 · ' + item.data.label + ' · 来源任务 #' + item.data.source.slice(0, 8)));
    } else if (item.kind === 'upstream') {
      info.append(el('div', '腾讯上游参考 · 默认版本 ' + item.data.version));
    } else {
      const facts = ['样本 ' + (value.samples ?? '未知'), '跳过 ' + (value.skipped ?? '未知'),
        value.limit ? '题量上限 ' + value.limit : '未限制题量',
        '重复 ' + (value.repeats ?? '未知') + ' 次', value.judge ? '裁判 ' + value.judge : '自动评分'];
      if (value.metric) facts.push(value.metric);
      info.append(el('div', facts.join(' · ')));
      if (value.subsets.length) info.append(el('div', '评测子集　' + value.subsets.join('、')));
      info.append(el('div', '来源任务 #' + item.task_id.slice(0, 8), 'cmp-muted'));
    }
    if (change) info.append(el('div', change.explanation));
    const close = el('button', '收起详情', 'cmp-link');
    close.type = 'button';
    close.onclick = () => {button.focus({preventScroll:true}); state.detail = null; refresh();};
    info.append(close);
    root.append(info);
  } else {
    state.detail = null;
  }
  const hint = reference ? '分数下方为相对对照的差值，单位为百分点。' : '';
  const scope = reference?.kind === 'upstream' ? '上游未提供完整评测配置，分差仅供参考。' : '';
  root.append(el('p', hint + scope + '点击成绩可查看评测详情。', 'cmp-note'));
};
