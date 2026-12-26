/* Saved evidence is read in place. Only an explicit handoff opens the live test form. */
window.TVVArchiveManager = function({root, api, esc, shortDate, displayDate, protocolOrder, fmtTokens, getTasks, configure, refresh, feedback, onBaselineNavigate}) {
  const picker = root.querySelector('#web-arc-model');
  const models = root.querySelector('#web-arc-model-options');
  const cards = root.querySelector('#web-bl-interface-cards');
  const q = selector => cards.querySelector(selector);
  const model = a => a.standard_model?.trim() || a.model?.trim() || '';
  const key = a => model(a).toLowerCase();
  const source = a => !a.mixed && ['official', 'vendor'].includes(a.source_kind) ? a.source_kind : 'pending';
  const target = a => [...new Set([a.provider_name !== 'unknown' && a.provider_name, a.object_name, a.channel].filter(Boolean))].join(' · ');
  const lastCapture = a => Object.keys(a.case_statuses).length ? shortDate(a.last_captured_at) : '尚未采集';
  const button = (id, action, label, style = '') =>
    `<button type="button" class="th-task-action ${style}" data-arc-${action}="${esc(id)}">${label}</button>`;
  const optionLabel = a => [...new Set([a.name, target(a), a.model, lastCapture(a)].filter(Boolean))].join(' · ');
  const tabNames = {cases:'用例明细', versions:'版本记录', plan:'实测计划'};
  const kindNames = {official:'原厂 API', vendor:'供应商实测', pending:'待确认来源'};
  const icons = {
    cases:'M8 6h13M8 12h13M8 18h13M3 6h.1M3 12h.1M3 18h.1',
    versions:'M3 4v5h5M3 9a9 9 0 1 1 1 8M12 7v5l3 2',
    plan:'M3 6h4m4 0h10M3 12h11m4 0h3M3 18h4m4 0h10M9 4v4M16 10v4M9 16v4',
  };
  let current = null, meta, tab = 'cases', detail = null;
  let position = {};
  let intent = '', singleId = '', issuesOnly = false;
  const picked = new Set();
  const catalog = () => meta?.catalogs?.[current.profile] || [];
  const path = () => '/interface/archives/' + encodeURIComponent(current.id);
  const protocolLabel = p => esc(meta?.protocols?.[p] || p);
  const protocols = () => protocolOrder.filter(p => current.protocol_coverage[p]?.total);
  const shortName = name => name.replace(/^\[[^\]]+\]\s*/, '');
  const issues = s => s && (s.status !== 'valid' || s.expired);
  const captureLabel = s => ({complete:'已采集', partial:'部分采集', failed:'采集失败'}[s] || '已留存');

  function group(rows, kind, label) {
    const list = rows.filter(a => source(a) === kind);
    if (kind === 'pending' && !list.length) return '';
    return `<section class="arc-group" data-arc-group="${kind}" aria-label="${label}">
      <h3>${label}</h3>
      ${list.map(a => `<button type="button" class="arc-item" data-arc-card="${esc(a.id)}" aria-pressed="${a.id === current.id}" aria-controls="arc-detail">
        <span><b>${esc(a.name)}</b><small>${esc(target(a) || a.profile_name)}</small>
        <small>已采集 ${Object.keys(a.case_statuses).length} 项 · ${a.version_count} 个版本</small></span>
        <span aria-hidden="true">›</span></button>`).join('') || '<small>该模型暂无此类存档</small>'}
    </section>`;
  }

  function header(a) {
    const kind = source(a);
    const info = [kindNames[kind], a.profile_name, Object.keys(a.case_statuses).length ? lastCapture(a) + ' 采集' : '尚未采集'];
    const identity = [target(a), a.model && '请求模型 ' + a.model].filter(Boolean);
    return `<header class="arc-head">
      <div><h3>${esc(a.name)}</h3><small>${esc(info.join(' · '))}</small></div>
      <div class="arc-tools">
        ${kind === 'vendor' ? button(a.id, 'against', '对比原厂 · 离线')
          : kind === 'pending' && !a.mixed ? button(a.id, 'edit', '确认来源') : ''}
        <button type="button" class="th-task-action" data-arc-more aria-expanded="false" aria-controls="arc-tools">更多操作 ▾</button>
      </div>
    </header>
    <div id="arc-tools" hidden>
      <small>${esc([...identity, a.notes, '累计 ' + fmtTokens(a.total_tokens) + ' Token'].filter(Boolean).join(' · '))}</small>
      <div class="arc-tools">
        ${button(a.id, 'edit', '编辑存档')}
        ${button(a.id, 'clone', '另存快照')}
        <a class="th-task-action" href="/api${path()}/export" download>导出</a>
        ${button(a.id, 'use-compare', '作为基准，去测试配置实时对比 →')}
        ${button(a.id, 'offline', '去测试配置离线互比 →')}
        ${button(a.id, 'delete', '删除存档', 'th-task-delete')}
      </div>
    </div>
    ${a.mixed ? '<p class="th-notice">混合来源，请逐项核对证据。此存档不能用于对比原厂。</p>' : ''}
    <nav aria-label="管理当前存档">${Object.entries(tabNames).map(([id, name]) =>
      `<button type="button" data-arc-tab="${id}" aria-controls="arc-view" aria-pressed="${id === tab}">
        <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="${icons[id]}"/></svg>${name}</button>`).join('')}
    </nav>`;
  }

  function render(archives, metadata, focusId, origin, route) {
    meta = metadata;
    const focus = archives.find(a => a.id === focusId);
    const previous = focus ? key(focus) : picker.disabled ? null : picker.value;
    const names = new Map();
    for (const a of archives) if (!names.has(key(a))) names.set(key(a), model(a));
    const entries = [...names].sort((a,b) => a[1].localeCompare(b[1], 'zh', {numeric:true}));
    models.replaceChildren(...entries.filter(([,m]) => m).map(([,m]) => new Option(m, m)));
    picker.replaceChildren(...entries.map(([k,m]) => new Option(m || '未指定模型', k)));
    picker.disabled = !archives.length;
    if (!archives.length) {
      current = null;
      picker.add(new Option('暂无已存档模型', ''));
      cards.innerHTML = '<div class="arc-empty th-empty"><h3>还没有接口存档</h3><p>已有测试结果可从历史任务导入。保存后会按模型分为原厂 API 存档和供应商实测存档。</p></div>';
      return;
    }
    picker.value = names.has(previous) ? previous : key(archives[0]);
    const rows = archives.filter(a => key(a) === picker.value);
    const next = focus || rows.find(a => a.id === current?.id) || rows.find(a => source(a) === 'official') || rows[0];
    if (origin?.id === next.id) {
      tab = 'plan';
      if (origin.updated === next.updated) {
        resetPlan(origin.intent, origin.singleId);
        issuesOnly = origin.issuesOnly;
        origin.picked.forEach(p => picked.add(p));
      } else {
        resetPlan();
        feedback('存档已更新，请重新确认实测范围');
      }
    } else if (current?.id !== next.id) {
      tab = 'cases';
      resetPlan();
    } else if (current.updated !== next.updated) {
      if (tab === 'plan' && intent) feedback('存档已更新，请重新确认实测范围');
      resetPlan();
    }
    current = next;
    detail = null;
    cards.innerHTML = `<div class="arc-board">
      <aside aria-label="选择存档">
        ${group(rows, 'official', '原厂 API 存档')}
        ${group(rows, 'vendor', '供应商实测存档')}
        ${group(rows, 'pending', '待确认来源')}
      </aside>
      <section id="arc-detail" aria-label="存档管理">${header(current)}
        <div id="web-bl-interface-dialog" hidden></div>
        <div id="arc-view"></div>
      </section>
    </div>`;
    openTab(route?.sub || tab, route?.filters);
  }

  function planSelection() {
    return {id:current.id, updated:current.updated, intent, singleId, issuesOnly, picked:[...picked]};
  }
  function baselineRoute() {
    if (!current) return {sub:'cases', filters:{}};
    return {sub:tab, filters:tab === 'plan' ? planSelection() : {id:current.id, ...position}};
  }
  function restoreBaseline(archives, metadata, {sub, filters = {}}) {
    if (!archives.length) return;
    const saved = archives.find(a => a.id === filters.id);
    if (filters.id && !saved) {
      feedback('原存档已不可用，请重新选择。', 'warning');
      sub = 'cases';
      filters = {};
    }
    if (!Object.hasOwn(tabNames, sub)) sub = 'cases';
    // Reuse the editor's existing version check. Never replay an action or a confirmation.
    const plan = sub === 'plan' && saved ? {
      id:saved.id, updated:filters.updated,
      intent:['fill','refresh'].includes(filters.intent) ? filters.intent : '',
      singleId:Object.hasOwn(saved.case_statuses, filters.singleId) ? filters.singleId : '',
      issuesOnly:filters.issuesOnly === true,
      picked:protocolOrder.filter(p => Array.isArray(filters.picked) && filters.picked.includes(p))
    } : null;
    render(archives, metadata, saved?.id, plan, {sub, filters});
  }

  function overview(a) {
    const warnings = [
      a.stale_count && '请求条件已更新 ' + a.stale_count + ' 项',
      a.incomplete_count && '证据不完整 ' + a.incomplete_count + ' 项',
      a.new_count && '未采集中含新版新增用例 ' + a.new_count + ' 项',
      a.expired_count && '可复用证据超过 30 天 ' + a.expired_count + ' 项',
    ].filter(Boolean);
    return `<div class="arc-count">
      <span>直接复用 <strong>${a.valid_count - a.replay_count}</strong></span>
      <span>可离线复核 <strong>${a.replay_count}</strong></span>
      <span>需重采 <strong>${a.recapture_count}</strong></span>
      <span>未采集 <strong>${a.missing_count}</strong></span>
    </div>
    ${a.replay_count ? '<p class="th-note">历史证据在新对比中自动按当前规则复核，不请求模型，原报告保持不变。</p>' : ''}
    ${warnings.length ? `<p class="th-note">${warnings.join(' · ')}。可在「实测计划」中选择补全或重测。</p>` : ''}
    <div class="arc-list">${protocols().map(p => {
      const cov = a.protocol_coverage[p];
      const count = cov.valid + cov.stale + cov.incomplete;
      return `<div class="arc-line">
        <div><b>${protocolLabel(p)}</b>
          <div class="arc-meter" aria-hidden="true"><span style="width:${100 * cov.valid / cov.total}%"></span></div>
          <small>${count ? `已采集 ${count} / ${cov.total} 项 · 可复用 ${cov.valid} 项` : `未采集 · 共 ${cov.total} 项`}</small>
        </div>
        ${count ? button(p, 'protocol', '查看用例 ›') : '<small>暂无实测数据</small>'}
      </div>`;
    }).join('')}</div>
    <div class="arc-foot"><small>查看证据不请求模型</small>${button('versions', 'tab', '查看版本变化 ›')}</div>`;
  }

  // Replacing the view detaches the old destination, including while the same archive is being reopened.
  async function readView(url, markup, back = '') {
    const view = q('#arc-view');
    view.innerHTML = back + '<div><p role="status">正在加载…</p></div>';
    if (back) view.firstElementChild.focus({preventScroll:true});
    const destination = view.lastElementChild;
    try {
      const data = await api(url);
      if (!destination.isConnected) return;
      destination.innerHTML = markup(data);
    } catch (err) {
      if (destination.isConnected) {
        destination.setAttribute('role','alert');
        destination.textContent = '加载失败，' + err.message + '。请重新打开此项。';
      }
    }
  }

  function caseList(arc, protocol) {
    if (arc.updated !== current.updated) {
      refresh();
      return '<p class="th-note">存档已更新，正在重新加载…</p>';
    }
    detail = arc;
    const cases = arc.cases.filter(c => c.protocol === protocol);
    return `<div class="arc-line"><b>${protocolLabel(protocol)}</b><small>已采集 ${cases.length} 项</small></div>
      <div class="arc-scroll">${cases.map(c => {
        const state = c.status === 'valid' ? (c.reuse === 'replay' ? '可离线复核' : '直接复用')
          : c.status === 'stale' ? '请求已变更' : '证据不完整';
        const origin = [c.category, c.source?.provider_name, c.source?.model, c.source?.channel, c.source?.url].filter(Boolean).join(' · ');
        return `<div class="arc-line">
          <div class="arc-case"><b>${esc(shortName(c.name))}</b>
            <span class="th-arc-badge ${c.status === 'valid' ? 'is-valid' : 'is-warn'}">${state}</span>
            ${c.expired ? '<span class="th-arc-badge is-warn">超过 30 天</span>' : ''}
            <small>${esc(origin || '来源未知')}${c.high_cost ? ' · 高消耗' : ''}</small>
            <small>${captureLabel(c.capture_status)} · ${esc(shortDate(c.captured_at))} · ${esc(fmtTokens(c.tokens?.total))} Token${c.missing_timing ? ' · 无流式分块时间' : ''}</small>
            ${c.reuse === 'recapture' ? `<small>已留存 ${c.evidence_count} 步 · ${c.required_steps > 1 ? '需整组重采 ' + c.required_steps + ' 步' : '需重新采集'}</small>` : ''}
          </div><div class="arc-tools">
            ${[['view-case','查看证据 ›'],['recapture-case','计划重测此项'],['del-case','删除']].map(([action,label]) =>
              `<button type="button" class="th-task-action ${action === 'del-case' ? 'th-task-delete' : ''}" data-arc-${action}="${esc(arc.id)}" data-case-id="${esc(c.id)}">${label}</button>`).join('')}
          </div></div>`;
      }).join('')}</div>`;
  }

  function showCases(protocol, returnId) {
    position = {protocol};
    const back = button('cases', 'tab', '← 返回协议概览');
    if (!detail) return readView(path(), arc => caseList(arc, protocol), back);
    q('#arc-view').innerHTML = back + caseList(detail, protocol);
    const previous = [...cards.querySelectorAll('[data-arc-view-case]')].find(b => b.dataset.caseId === returnId);
    previous?.focus({preventScroll:true});
    if (previous) previous.closest('.arc-scroll').scrollTop = previous.closest('.arc-line').offsetTop;
  }

  function showEvidence(caseId) {
    position.caseId = caseId;
    readView(path() + '/cases/' + encodeURIComponent(caseId), evidence, button(caseId, 'back-list', '← 返回用例'));
  }

  function showDiff(version) {
    position = {version};
    readView(path() + '/versions/' + encodeURIComponent(version) + '/diff', diff, button('versions', 'tab', '← 返回版本记录'));
  }

  function evidenceBody(label, text) {
    if (!text) return `<small>${label} · 未留存</small>`;
    const long = text.length > 12000;
    return `<div class="arc-evidence${long ? ' is-preview' : ''}">
      <div class="arc-tools"><small>${label}${long ? ' · ' + text.length.toLocaleString() + ' 字符' : ''}</small>
        ${long ? '<button type="button" class="th-task-action" data-arc-expand aria-expanded="false">展开完整内容</button>' : ''}
        <button type="button" class="th-task-action" data-arc-copy>复制完整${label}</button>
      </div>
      <pre class="th-evidence-pre"><span>${esc(text).replace(/\r/g, '&#13;')}</span></pre>
    </div>`;
  }

  function expandEvidence(button, expanded) {
    const block = button.closest('.arc-evidence');
    block.classList.toggle('is-preview', !expanded);
    button.setAttribute('aria-expanded', String(expanded));
    button.textContent = expanded ? '收起内容' : '展开完整内容';
    if (!expanded) block.querySelector('pre').scrollTop = 0;
  }

  async function copyEvidence(button) {
    const block = button.closest('.arc-evidence');
    const pre = block.querySelector('pre');
    try {
      await navigator.clipboard.writeText(pre.textContent);
    } catch {
      // The HTTP console may not expose the async clipboard API.
      if (!pre.isConnected) return;
      const selection = window.getSelection();
      selection.selectAllChildren(pre);
      let copied = false;
      try { copied = document.execCommand('copy'); } catch {}
      if (!copied) {
        const toggle = block.querySelector('[data-arc-expand]');
        if (toggle) expandEvidence(toggle, true);
        feedback('已选中完整内容，请手动复制。', 'warning');
        return;
      }
      selection.removeAllRanges();
    }
    feedback('已复制完整内容');
  }

  function evidence(c) {
    const state = current.case_statuses[c.id];
    const taskId = c.source?.task_id;
    const origin = [c.source?.provider_name, c.source?.model, c.source?.channel,
      taskId && '来源任务 #' + taskId.slice(0, 8), c.source?.side && c.source.side.toUpperCase() + ' 侧'
    ].filter(Boolean).join(' · ');
    const report = taskId && getTasks().some(t => t.id === taskId)
      ? ` <button type="button" class="th-task-action" data-view-task="${esc(taskId)}">查看来源任务 →</button>` : '';
    const steps = (c.evidence || []).map((ev, i) => `<details ${i ? '' : 'open'}>
      <summary>步骤 ${i + 1} · HTTP ${esc(ev.status ?? '无响应')}${ev.elapsed_ms != null ? ' · ' + esc(ev.elapsed_ms) + ' ms' : ''}</summary>
      ${evidenceBody('请求体', JSON.stringify(ev.request, null, 2))}
      ${evidenceBody('响应', ev.raw || JSON.stringify(ev.observed?.native, null, 2))}
      </details>`).join('');
    return `<h3>${esc(c.name || c.id)} · 原始存档证据</h3>
      <p class="th-note">${esc(origin)}${report}</p>
      <p class="th-note">${esc(displayDate(c.captured_at))} · ${captureLabel(state?.capture_status)} · ${esc(fmtTokens(c.tokens?.total))} Token</p>
      ${state?.missing_timing ? '<p class="th-note">本次采集未记录流式分块时间，无法判断传输分布。</p>' : ''}
      <div class="arc-scroll">${steps || '<p class="th-note">暂无可展示的请求与响应。</p>'}</div>`;
  }

  function versions(items) {
    const saved = items.filter(v => v.count);
    return `<div class="arc-line"><div><b>当前版本</b>
      <small>当前套件已采集 ${Object.keys(current.case_statuses).length} 项 · ${current.valid_count} 项有效</small></div>
      <span class="th-arc-badge is-valid">当前使用</span></div>
      <div class="arc-scroll">${saved.map(v => `<div class="arc-line">
        <div><b>${esc(displayDate(v.created))}</b><small>${esc(v.action)}保存 · ${v.count} 项</small></div>
        <div class="arc-tools">
          ${button(v.id, 'diff', '对比当前版本 ›')}
          <details><summary>管理版本</summary><div class="arc-tools">
            ${[['restore','恢复此版本'],['clone','另存'],['delete','删除版本']].map(([action,label]) =>
              `<button type="button" class="th-task-action ${action === 'delete' ? 'th-task-delete' : ''}"
                data-arc-version="${esc(current.id)}" data-version="${esc(v.id)}" data-created="${esc(displayDate(v.created))}" data-action="${action}">${label}</button>`).join('')}
          </div></details>
        </div></div>`).join('') || '<p class="th-empty">还没有可对比的历史版本。</p>'}</div>
      <div class="arc-foot"><small>对比只读。恢复前会自动备份「${esc(current.name)}」的当前内容。</small>${button('cases', 'tab', '返回用例明细')}</div>`;
  }

  function diff(data) {
    const names = new Map(catalog().map(c => [c.id, c.name]));
    const order = new Map(catalog().map((c,i) => [c.id, i]));
    const rows = [['added','新增'], ['removed','移除'], ['changed','变更']].map(([field, label]) =>
      data[field].sort((a,b) => (order.get(a) ?? names.size) - (order.get(b) ?? names.size))
        .map(id => `<div class="arc-line"><span>${esc(names.get(id) || id)}</span>
        <span class="th-arc-badge ${field === 'added' ? 'is-valid' : 'is-warn'}">${label}</span></div>`).join('')).join('');
    return `<h3>${esc(displayDate(data.created))} → 当前版本</h3>
      <p class="arc-note">存档用例 ${data.previous_count} → ${data.current_count} 项 · 新增 ${data.added.length} · 移除 ${data.removed.length} · 变更 ${data.changed.length} · 未变 ${data.unchanged_count}</p>
      <div class="arc-scroll">${rows || '<p class="th-empty">两个版本的用例证据一致。</p>'}</div>
      <small>这里只查看差异，不执行版本恢复。</small>`;
  }

  function resetPlan(mode = '', caseId = '') {
    intent = mode;
    singleId = caseId;
    issuesOnly = false;
    picked.clear();
  }

  // Scope is always derived from the selected archive's catalog, never the active test form.
  function candidates() {
    if (!intent) return [];
    return catalog().filter(c => {
      const s = current.case_statuses[c.id];
      if (intent === 'fill') return !s || s.status !== 'valid';
      if (singleId) return s && c.id === singleId;
      return issuesOnly ? issues(s) : !!s;
    });
  }

  function selectedCases() {
    return candidates().filter(c => singleId || picked.has(c.protocol));
  }

  function plan() {
    const fill = intent === 'fill';
    const options = candidates();
    const issueCount = Object.values(current.case_statuses).filter(issues).length;
    const choice = (mode, label, description) =>
      `<button type="button" class="arc-choice" data-arc-plan="${mode}" aria-pressed="${intent === mode}"><b>${label}</b><small>${description}</small></button>`;
    const scope = singleId
      ? `<div class="arc-line"><b>只重测「${esc(options[0]?.name || singleId)}」</b>${button('refresh','all-protocols','改按协议选择')}</div>`
      : `${!fill && issueCount ? `<label class="arc-check"><input type="checkbox" data-arc-issues ${issuesOnly ? 'checked' : ''}>仅重测请求变更、证据不完整或超过 30 天的用例（${issueCount} 项）</label>` : ''}
        ${protocols().map(p => {
          const rows = options.filter(c => c.protocol === p);
          if (!rows.length) return `<div class="arc-line"><small>${protocolLabel(p)}</small><small>${fill ? '已全部采集' : issuesOnly ? '没有符合条件的用例' : '尚未采集'}</small></div>`;
          const expensive = rows.filter(c => c.high_cost).length;
          const refresh = fill ? rows.filter(c => current.case_statuses[c.id]).length : 0;
          return `<label class="arc-line arc-check"><input type="checkbox" data-arc-protocol="${esc(p)}" ${picked.has(p) ? 'checked' : ''}>
            <b>${protocolLabel(p)}</b>${expensive ? `<span class="th-arc-badge is-cost">含 ${expensive} 项高消耗</span>` : ''}
            <span>${rows.length} 项${refresh ? ' · 含 ' + refresh + ' 项重采' : ''}</span></label>`;
        }).join('')}`;
    return `<div class="arc-pair">${choice('refresh','重测已有','重新测试已采集的用例')}${choice('fill','补全用例','采集缺失项，重采请求已变更或证据不完整的用例')}</div>
      ${intent ? `<p class="arc-note">${fill ? '跳过可复用和可离线复核的用例。' : '实测后用有效新结果更新所选用例。'}多步骤用例整组采集，写入前保存当前版本。</p>${scope}`
        : '<p class="arc-note">先选实测范围，再勾选协议。默认不选中任何用例。</p>'}
      ${current.mixed ? '<p class="arc-note">此存档包含多个来源。请在测试配置中重新选择测试对象，核对模型和渠道。</p>' : ''}
      <div class="arc-foot"><div><b role="status" data-arc-count></b><small>进入配置不请求模型，开始实测才消耗 Token。</small></div>
        <button type="button" class="th-save-button" data-arc-go disabled>去测试配置 →</button></div>`;
  }

  function updatePlan() {
    const rows = selectedCases();
    const expensive = rows.filter(c => c.high_cost).length;
    q('[data-arc-count]').textContent = `已选 ${rows.length} 项` + (expensive ? ` · 含 ${expensive} 项高消耗` : '');
    q('[data-arc-go]').disabled = !rows.length;
  }

  function openTab(id, filters = {}) {
    tab = id;
    position = {};
    q('#web-bl-interface-dialog').replaceChildren();
    q('#web-bl-interface-dialog').hidden = true;
    q('#arc-tools').hidden = true;
    q('[data-arc-more]').setAttribute('aria-expanded','false');
    for (const b of cards.querySelectorAll('nav [data-arc-tab]')) b.setAttribute('aria-pressed', String(b.dataset.arcTab === tab));
    const view = q('#arc-view');
    if (tab === 'versions') {
      if (/^[a-f0-9]{32}$/.test(filters.version)) showDiff(filters.version);
      else readView(path() + '/versions', versions);
    } else if (tab === 'cases') {
      if (!protocols().includes(filters.protocol)) view.innerHTML = overview(current);
      else if (Object.hasOwn(current.case_statuses, filters.caseId)) {
        position.protocol = filters.protocol;
        showEvidence(filters.caseId);
      } else showCases(filters.protocol);
    } else {
      view.innerHTML = plan();
      updatePlan();
    }
  }

  cards.addEventListener('change', event => {
    const input = event.target;
    if (input.matches('[data-arc-issues]')) {
      issuesOnly = input.checked;
      picked.clear();
      openTab('plan');
      q('[data-arc-issues]').focus({preventScroll:true});
    } else if (input.matches('input[data-arc-protocol]')) {
      if (input.checked) picked.add(input.dataset.arcProtocol);
      else picked.delete(input.dataset.arcProtocol);
      updatePlan();
    } else return;
    onBaselineNavigate({replace:true});
  });

  cards.addEventListener('click', event => {
    const b = event.target.closest('button');
    if (!b || b.disabled) return;
    const d = b.dataset;
    if ('arcCopy' in d) {
      copyEvidence(b);
    } else if ('arcExpand' in d) {
      expandEvidence(b, b.getAttribute('aria-expanded') !== 'true');
    } else if (d.arcTab) {
      openTab(d.arcTab);
      q('nav [aria-pressed=true]').focus({preventScroll:true});
    } else if ('arcMore' in d) {
      const tools = q('#arc-tools');
      tools.hidden = !tools.hidden;
      b.setAttribute('aria-expanded', String(!tools.hidden));
    } else if (d.arcProtocol) {
      showCases(d.arcProtocol);
    } else if (d.arcViewCase) {
      showEvidence(d.caseId);
    } else if (d.arcBackList) {
      showCases(position.protocol, d.arcBackList);
    } else if (d.arcDiff) {
      showDiff(d.arcDiff);
    } else if (d.arcRecaptureCase) {
      resetPlan('refresh', d.caseId);
      openTab('plan');
      q('[data-arc-plan][aria-pressed=true]').focus({preventScroll:true});
    } else if (d.arcPlan || d.arcAllProtocols) {
      const mode = d.arcPlan || d.arcAllProtocols;
      if (intent !== mode || singleId) resetPlan(mode);
      openTab('plan');
      q('[data-arc-plan][aria-pressed=true]').focus({preventScroll:true});
    } else if ('arcGo' in d) {
      const selection = selectedCases();
      if (selection.length) configure(current.id, selection.map(c => c.id), planSelection());
    }
    if (d.arcTab || d.arcProtocol || d.arcViewCase || d.arcBackList || d.arcDiff || d.arcRecaptureCase) onBaselineNavigate();
    if (d.arcPlan || d.arcAllProtocols) onBaselineNavigate({replace:true});
  });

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

  return {render, key, officialChoices, comparison, showSelection, baselineRoute, restoreBaseline,
    selectedModel:() => picker.value ? picker.selectedOptions[0]?.text : ''};
};
