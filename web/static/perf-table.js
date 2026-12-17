// The caller selects the model, input size and concurrency before comparing measurements.
window.TVVPerfTable = function ({grid, onDetails}) {
  const metrics = ['TPS P50', 'TPS P5', 'TTFT P50', 'TTFT P95'];
  const sources = {official_test: '原厂 API', vendor_test: '供应商实测', task: '待确认来源'};
  const valid = value => Number.isFinite(value) && value > 0;
  const complete = row => metrics.every((_, i) => valid(row.values?.[i]));
  const percent = new Intl.NumberFormat('zh-CN', {
    style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: 'exceptZero'
  });
  let view, sort = -1, direction = 1;

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }

  function format(value, index) {
    // Preserve the extra decimal places stored for individual test results.
    const places = index < 2 ? 1 : 2;
    const rounded = Number(value.toFixed(places * 2));
    return rounded === Number(rounded.toFixed(places)) ? rounded.toFixed(places) : String(rounded);
  }

  function sortHeader(metric, i) {
    const th = el('th');
    th.scope = 'col';
    const active = i === sort;
    if (active) th.setAttribute('aria-sort', direction === 1 ? 'ascending' : 'descending');
    const button = el('button', null, 'pf-order');
    button.type = 'button';
    button.dataset.pfSort = i;
    button.setAttribute('aria-label', '按 ' + metric + (i < 2 ? '（token/s）' : '（秒）') + '排序');
    const [name, quantile] = metric.split(' ');
    const arrow = active ? (direction === 1 ? '↑' : '↓') : '↕';
    button.append(name + ' ', el('span', quantile + ' ' + arrow), el('small', i < 2 ? 'token/s' : '秒'));
    button.onclick = () => {
      const first = i < 2 ? -1 : 1;
      if (!active) {
        sort = i;
        direction = first;
      } else if (direction === first) direction *= -1;
      else sort = -1;
      draw();
      grid.querySelector('[data-pf-sort="' + i + '"]').focus({preventScroll: true});
    };
    th.append(button);
    return th;
  }

  function compareRows(a, b) {
    const left = a.values?.[sort], right = b.values?.[sort];
    if (!valid(left) || !valid(right)) return Number(valid(right)) - Number(valid(left));
    return (left - right) * direction;
  }

  function label(row, base, diff) {
    const th = el('th');
    th.scope = 'row';
    if (view.official) {
      th.append(row.model);
      if (diff && !row.previous?.some(valid)) th.append(el('small', '新增模型', 'pf-added'));
      else if (diff && !row.values?.some(valid)) th.append(el('small', '已移除模型', 'pf-down'));
      return th;
    }
    const button = el('button', null, 'pf-source');
    button.type = 'button';
    button.dataset.pfDetails = row.id;
    button.setAttribute('aria-haspopup', 'dialog');
    button.onclick = () => onDetails(row);
    const name = el('span', row.object_name || '未知测试对象');
    const channel = row.channel ? '渠道 ' + row.channel : '默认渠道';
    name.append(' · ', el('span', channel, 'pf-channel'));
    const kind = sources[row.kind] || sources.task;
    const info = el('small', null, 'pf-origin');
    info.append(el('span', row === base ? '原厂 API · 对比基准' : kind), el('span', row.model));
    const action = !complete(row) ? '核对缺项' : row.kind === 'task' ? '核对来源' : '来源详情';
    info.append(el('span', action, 'pf-open'));
    button.append(name, info);
    th.append(button);
    return th;
  }

  function cell(row, i, base, diff) {
    const td = el('td');
    const current = row.values?.[i];
    const old = diff ? row.previous?.[i] : base?.values[i];
    if (!valid(current)) {
      if (diff && valid(old)) {
        td.append(el('span', '已移除', 'pf-down'), el('small', '原 ' + format(old, i)));
      } else {
        td.textContent = '—';
        td.setAttribute('aria-label', '缺少有效的 ' + metrics[i]);
      }
      return td;
    }
    if (diff && current === old) {
      td.textContent = '·';
      td.setAttribute('aria-label', '未变化');
      return td;
    }
    td.textContent = format(current, i);
    if (diff && !valid(old) && row.previous?.some(valid)) td.append(el('small', '新增', 'pf-added'));
    if (valid(old) && row !== base) {
      const delta = current - old;
      const text = diff ? (delta > 0 ? '+' : '−') + format(Math.abs(delta), i) : percent.format(delta / old);
      const better = i < 2 ? delta > 0 : delta < 0;
      td.append(el('small', text, delta === 0 ? '' : better ? 'pf-up' : 'pf-down'));
    }
    return td;
  }

  function draw() {
    const {rows, official, changesOnly, compareId} = view;
    const diff = official && changesOnly;
    const shown = rows.filter(row => !diff || metrics.some((_, i) =>
      (row.values?.[i] ?? null) !== (row.previous?.[i] ?? null)));
    if (!shown.length) {
      grid.replaceChildren(el('p', diff ? '所选模型在此分桶没有变化。' : '暂无匹配的性能基线。', 'pf-empty'));
      return;
    }
    if (sort >= 0) shown.sort(compareRows);
    const base = !official && compareId ? shown.find(row => row.kind === 'official_test' &&
      String(row.id) === String(compareId) && row.ready !== false && complete(row)) : null;
    const table = el('table');
    table.setAttribute('aria-label', official ? '腾讯上游性能参考' : '本地性能实测');
    const header = table.createTHead().insertRow();
    const corner = el('th', official ? '模型' : '测试对象 / 模型');
    corner.scope = 'col';
    corner.append(el('small', sort < 0 ? '点击指标排序' : metrics[sort] + (direction === 1 ? ' 升序' : ' 降序')));
    header.append(corner, ...metrics.map(sortHeader));
    const body = table.createTBody();
    for (const row of shown) {
      const tr = body.insertRow();
      if (row === base) tr.className = 'pf-reference';
      const reference = base && row.model.toLowerCase() === base.model.toLowerCase() &&
        row.bucket === base.bucket && row.parallel === base.parallel ? base : null;
      tr.append(label(row, reference, diff), ...metrics.map((_, i) => cell(row, i, reference, diff)));
    }
    grid.replaceChildren(table);
    grid.scrollTop = 0;
  }

  grid.setAttribute('role', 'region');
  grid.setAttribute('aria-label', '性能指标对照');
  grid.tabIndex = 0;
  return {
    render(next) {
      if (view?.official !== next.official) {
        sort = -1;
        grid.scrollLeft = 0;
      }
      view = next;
      draw();
    }
  };
};
