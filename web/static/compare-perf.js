// Every distribution uses the same statistic and exact stage.
window.TVVComparePerf = function ({root, rows, state, refresh, nameCell, el, columns}) {
  const metrics = [
    {id: 'ttft', label: 'TTFT', unit: '秒', distribution: true, lower: true},
    {id: 'tpot', label: 'TPOT', unit: 'ms', distribution: true, lower: true},
    {id: 'tps', label: '单流 TPS', unit: 'tok/s', distribution: true},
    {id: 'output', label: '输出吞吐', unit: 'tok/s', distribution: false},
    {id: 'itl', label: 'ITL', unit: 'ms', distribution: true, lower: true},
    {id: 'latency', label: '端到端延迟', unit: '秒', distribution: true, lower: true},
    {id: 'input', label: '输入吞吐', unit: 'tok/s', distribution: false},
    {id: 'total', label: '总吞吐', unit: 'tok/s', distribution: false},
    {id: 'requests', label: '请求吞吐', unit: 'req/s', distribution: false},
    {id: 'success', label: '成功率', unit: '%', distribution: false}
  ];
  const levels = ['平均值', 'P50', 'P90', 'P95', 'P99'];
  const scenarios = new Map();
  const key = stage => stage.bucket + ':' + stage.parallel;
  const size = bucket => Number(bucket.slice(0, -1)) * (bucket.endsWith('m') ? 1024 : 1);
  for (const row of rows) {
    for (const stage of row.data.stages) {
      const id = key(stage);
      if (!scenarios.has(id)) {
        scenarios.set(id, {id, size: size(stage.bucket), parallel: stage.parallel,
          label: stage.bucket.toUpperCase() + ' · 并发 ' + stage.parallel, count: 0});
      }
      scenarios.get(id).count++;
    }
  }
  if (!scenarios.size) {
    root.append(el('p', '所选批次没有可用的压测场景。', 'cmp-note'));
    return;
  }
  const choices = [...scenarios.values()].sort((a, b) => a.size - b.size || a.parallel - b.parallel);
  if (!scenarios.has(state.scene)) {
    // Start with the best coverage, but keep other scenes visible for inspection.
    state.scene = choices.reduce((best, s) => s.count > best.count ? s : best).id;
  }
  if (!levels.includes(state.level)) state.level = levels[0];
  if (!state.metrics?.length) state.metrics = metrics.slice(0, 4).map(m => m.id);
  const selected = state.metrics.map(id => metrics.find(m => m.id === id));
  const current = scenarios.get(state.scene);

  const toolbar = el('div', '', 'cmp-toolbar');
  const scene = el('select');
  scene.dataset.focus = 'perf-scene';
  scene.setAttribute('aria-label', '压测场景');
  for (const s of choices) {
    const missing = s.count === rows.length ? '' : '（' + s.count + '/' + rows.length + ' 批）';
    scene.append(new Option(s.label + missing, s.id, false, s.id === state.scene));
  }
  scene.onchange = () => { state.scene = scene.value; refresh(); };
  const sceneLabel = el('label', '压测场景');
  sceneLabel.append(scene);
  const levelsGroup = el('div', '', 'cmp-segments');
  levelsGroup.setAttribute('role', 'group');
  levelsGroup.setAttribute('aria-label', '统计口径');
  levelsGroup.append(el('span', '统计口径', 'cmp-muted'));
  for (const level of levels) {
    const b = el('button', level);
    b.type = 'button';
    b.dataset.focus = 'perf-' + level;
    b.setAttribute('aria-pressed', String(level === state.level));
    b.onclick = () => { state.level = level; refresh(); };
    levelsGroup.append(b);
  }
  toolbar.append(sceneLabel, levelsGroup, columns('选择指标', metrics, state.metrics, ids => {
    state.metrics = ids;
    refresh();
  }));
  root.append(toolbar);
  if (current.count < 2) {
    const overlap = choices.some(s => s.count >= 2);
    root.append(el('p', overlap ? '该场景只有一批实测，请切换场景或调整批次。' :
      '所选批次没有相同输入长度和并发数的场景，无法横向比较。', 'cmp-note'));
  }

  const scroll = el('div', '', 'cmp-scroll');
  const table = el('table', '', 'cmp-table');
  table.setAttribute('aria-label', '性能对比 · ' + current.label + ' · ' + state.level);
  const header = table.createTHead().insertRow();
  const corner = el('th', '测试批次');
  corner.scope = 'col';
  header.append(corner);
  for (const metric of selected) {
    const th = el('th', metric.label + (metric.lower ? ' ↓' : ' ↑'));
    th.scope = 'col';
    th.append(el('small', (metric.distribution ? state.level : '阶段值') + ' · ' + metric.unit, 'cmp-sub'));
    header.append(th);
  }
  const body = table.createTBody();
  for (const row of rows) {
    const stage = row.data.stages.find(s => key(s) === state.scene);
    const tr = body.insertRow();
    tr.append(nameCell(row));
    if (!stage) {
      const td = el('td', '未测', 'cmp-muted');
      td.colSpan = selected.length;
      tr.append(td);
      continue;
    }
    for (const m of selected) {
      const value = m.distribution ? stage[m.id]?.[state.level] : stage[m.id];
      if (!Number.isFinite(value)) {
        tr.append(el('td', '未记录', 'cmp-muted'));
        continue;
      }
      const places = m.id === 'requests' ? 3 : 2;
      const number = value.toLocaleString('zh-CN', {
        minimumFractionDigits: places, maximumFractionDigits: Math.abs(value) < 0.1 ? 5 : places
      });
      tr.append(el('td', number + (m.id === 'success' ? '%' : '')));
    }
  }
  scroll.append(table);
  root.append(scroll, el('p', '↓ 越低越好　↑ 越高越好。切换统计口径不影响吞吐、成功率和原报告的准入判定。', 'cmp-note'));
};
