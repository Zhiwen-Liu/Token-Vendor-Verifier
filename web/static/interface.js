/* Interface consistency testing: 4 execution modes (compare archive / offline compare / record archive / live direct) + Archive Manager. */
window.TVVInterface = function({
  root, api, esc, legacyProtocol, objects, objectsReady, replayTargetB, replay,
  changed, showError, withButton, renderDropdown, setDropdown,
  feedback, displayDate, tasks: getTasks, currentTask: getCurrentTask, navigateToStage, onTaskCreated, selectLiveTarget,
}) {
  const q = s => root.querySelector(s);
  const qa = s => [...root.querySelectorAll(s)];
  const protocolOrder = ['openai', 'anthropic', 'responses'];
  const protocolPaths = {openai: '/chat/completions', anthropic: '/messages', responses: '/responses'};
  const groupTag = {common: '基础', special: '厂商专属', advanced: '进阶'};
  const bucketOrder = ['基础协议', '厂商专属', '工具调用', '深度思考', '多模态 VLM', '输入计费探测', '缓存命中探测'];

  function quickBucket(c) {
    if (c.group === 'common') return '基础协议';
    if (c.group === 'special') return '厂商专属';
    if (c.category === '多模态 VLM') return '多模态 VLM';
    if (c.category === '缓存命中探测') return '缓存命中探测';
    if (c.category === '输入计费与加工') return '输入计费探测';
    if (c.category === '深度思考' || c.category === '特殊标记解析') return '深度思考';
    return '工具调用';
  }
  function fmtTokens(n) {
    const v = Number(n || 0);
    if (!v) return '0';
    if (v >= 1000000) return (v / 1000000).toFixed(2) + 'M';
    if (v >= 1000) return (v / 1000).toFixed(v >= 10000 ? 0 : 1) + 'K';
    return String(v);
  }
  function shortDate(iso) {
    if (!iso || typeof iso !== 'string') return '';
    return iso.slice(0, 10);
  }

  const legacyProfileMap = {zhipu_basic: 'zhipu', zhipu_anthropic: 'zhipu', zhipu_responses: 'zhipu', glm_flash: 'zhipu', deepseek_flash: 'deepseek'};
  const expandedProtocols = new Map();
  const archiveDetailsCache = new Map();

  let meta = null, archives = [], archivesLoaded = false;
  let op = 'direct', ids = [], lastCatalogKey = '', targetId = '', targetKey = '';
  let archiveAVal = '', archiveBVal = '', recordArchiveVal = '__new__', syncArchiveVal = '__new__';
  let dropdownSig = '', previewKey = '', timer = null, generation = 0;
  let lastPlan = null, replayReference = null;
  let taskSaveOpenFor = '';

  function defaultProfile() { return meta?.default_profile || Object.keys(meta?.profiles || {})[0] || 'zhipu'; }
  function resolveProfile(v) { const mapped = legacyProfileMap[v] || v; return meta?.profiles?.[mapped] ? mapped : defaultProfile(); }
  function activeProfile() { return resolveProfile(q('#interface-profile').value); }
  function selectedCatalog() { return meta?.catalogs[activeProfile()] || []; }
  function profileArchives() { const p = activeProfile(); return archives.filter(a => a.profile === p); }
  function findArchive(id) { return archives.find(a => a.id === id) || null; }

  function parseOfflineSource(val) {
    if (!val) return null;
    if (val.startsWith('archive:')) return {type: 'archive', id: val.slice(8)};
    if (val.startsWith('task:')) {
      const parts = val.split(':');
      return {type: 'task', id: parts[1], side: parts[2] || 'a'};
    }
    return null;
  }

  function offlineTaskOptions() {
    const p = activeProfile();
    const list = (typeof getTasks === 'function' ? getTasks() : []) || [];
    const out = [];
    for (const t of list) {
      if (t.spec?.mode !== 'consistency' || !['succeeded', 'interrupted'].includes(t.status)) continue;
      if ((t.spec?.options?.profile || defaultProfile()) !== p) continue;
      const top = t.spec?.options?.operation || 'direct';
      const dt = shortDate(t.finished || t.created);
      const count = (t.spec?.case_ids || []).length;
      if (top === 'direct' || top === 'offline_compare') {
        out.push({value: 'task:' + t.id + ':a', label: '[历史任务 A] ' + (t.spec.options?.['provider-name'] || t.object?.name || 'A') + ' · ' + (t.spec.model || '') + ' (#' + t.id.slice(0, 8) + ')', sub: dt + ' · ' + count + ' 项用例'});
        out.push({value: 'task:' + t.id + ':b', label: '[历史任务 B] ' + (t.spec.target_b?.provider_name || t.target_b?.name || 'B') + ' · ' + (t.spec.target_b?.model || '') + ' (#' + t.id.slice(0, 8) + ')', sub: dt + ' · ' + count + ' 项用例'});
      } else if (top === 'record') {
        out.push({value: 'task:' + t.id + ':a', label: '[历史采集] ' + (t.spec.options?.['provider-name'] || t.object?.name || 'A') + ' · ' + (t.spec.model || '') + ' (#' + t.id.slice(0, 8) + ')', sub: dt + ' · ' + count + ' 项用例'});
      } else if (top === 'compare') {
        out.push({value: 'task:' + t.id + ':b', label: '[历史待测 B] ' + (t.spec.options?.['provider-name'] || t.object?.name || 'B') + ' · ' + (t.spec.model || '') + ' (#' + t.id.slice(0, 8) + ')', sub: dt + ' · ' + count + ' 项用例'});
      }
    }
    return out;
  }

  function activeReferenceArchive() {
    if (op === 'compare') {
      if (replayReference && replayReference.taskId === replay() && replayReference.id === archiveAVal && !q('#interface-latest').checked)
        return replayReference;
      return findArchive(archiveAVal);
    }
    if (op === 'record' && recordArchiveVal && recordArchiveVal !== '__new__') return findArchive(recordArchiveVal);
    if (op === 'offline_compare') {
      const sa = parseOfflineSource(archiveAVal);
      return sa?.type === 'archive' ? findArchive(sa.id) : null;
    }
    return null;
  }
  function activeOfflineArchiveB() {
    if (op !== 'offline_compare') return null;
    const sb = parseOfflineSource(archiveBVal);
    return sb?.type === 'archive' ? findArchive(sb.id) : null;
  }

  function protocols() {
    let activeIds = ids;
    if (op === 'record' && recordArchiveVal !== '__new__' && q('#interface-record-skip')?.checked) {
      const arc = findArchive(recordArchiveVal);
      if (arc) {
        activeIds = ids.filter(id => arc.case_statuses?.[id]?.status !== 'valid');
      }
    }
    return [...new Set(selectedCatalog().filter(c => activeIds.includes(c.id)).map(c => c.protocol))];
  }

  function targetB() {
    const ch = q('#interface-channel-b').value.trim();
    return {
      object_id: targetId,
      model: q('#interface-model-b').value.trim(),
      provider_name: q('#interface-provider-b').value.trim(),
      ...(ch ? {channel: ch} : {}),
    };
  }

  function legacyArchiveTag(sourceKind) {
    return sourceKind === 'official' ? 'official' : 'platform';
  }

  function addArchiveIdentity(opts, prefix, field) {
    const kind = q('#' + field + '-tag').value;
    const model = q('#' + field + '-standard-model').value.trim();
    if (kind) {
      opts[prefix + '-source-kind'] = kind;
      opts[prefix + '-tag'] = legacyArchiveTag(kind);
    }
    if (model) opts[prefix + '-standard-model'] = model;
  }

  function buildOptions() {
    const ch = q('#th-channel').value.trim();
    const opts = {
      operation: op,
      profile: activeProfile(),
      timeout: q('#interface-timeout').value,
      'provider-name': q('#th-provider-name').value.trim(),
      ...(ch ? {channel: ch} : {}),
    };
    if (op === 'compare' || op === 'direct') {
      if (op === 'compare') opts.reference = archiveAVal
        ? (replayReference?.id === archiveAVal && replayReference.taskId === replay() ? replayReference.reference : 'archive:' + archiveAVal) : '';
      if (q('#interface-sync-b-enabled')?.checked) {
        if (syncArchiveVal && syncArchiveVal !== '__new__') {
          opts['sync-archive-id'] = syncArchiveVal;
          opts['sync-mode'] = q('#interface-sync-mode').value;
        } else {
          const sn = q('#interface-sync-b-name').value.trim();
          if (sn) {
            opts['sync-archive-name'] = sn;
            addArchiveIdentity(opts, 'sync-archive', 'interface-sync-b');
          }
        }
      }
    } else if (op === 'record') {
      if (recordArchiveVal && recordArchiveVal !== '__new__') {
        opts['archive-id'] = recordArchiveVal;
        opts['skip-existing'] = q('#interface-record-skip')?.checked ? '1' : '0';
      } else {
        const an = q('#interface-record-name').value.trim();
        if (an) opts['archive-name'] = an;
        addArchiveIdentity(opts, 'archive', 'interface-record');
        const notes = q('#interface-record-notes').value.trim();
        if (notes) opts['archive-notes'] = notes;
      }
    }
    return opts;
  }

  function snapshot() {
    return {
      case_ids: ids,
      target_b: op === 'direct' ? targetB() : null,
      options: buildOptions(),
      offline_a: archiveAVal,
      offline_b: archiveBVal,
      record_archive: recordArchiveVal,
      sync_b_enabled: !!q('#interface-sync-b-enabled')?.checked,
      sync_b_target: syncArchiveVal,
      sync_b_name: q('#interface-sync-b-name')?.value || '',
      sync_b_tag: q('#interface-sync-b-tag').value,
      sync_b_standard_model: q('#interface-sync-b-standard-model').value,
    };
  }

  function bodyForApi() {
    const out = {case_ids: ids, options: buildOptions()};
    if (op === 'compare' && replay()) out.latest_reference = q('#interface-latest').checked;
    if (op === 'direct') out.target_b = targetB();
    return out;
  }

  function configSourceLabel(arc) {
    if (arc.taskId) return '原任务快照';
    if (arc.mixed) return '混合来源';
    if (arc.source_kind === 'official') return '原厂 API';
    if (arc.source_kind === 'vendor') return '供应商实测';
    return '待确认';
  }

  function configArchiveLabel(arc) {
    return '[' + configSourceLabel(arc) + '] ' + arc.name;
  }

  function configArchiveDetail(arc) {
    const model = arc.standard_model && arc.model && arc.standard_model !== arc.model
      ? arc.standard_model + '（请求 ' + arc.model + '）' : arc.model || arc.standard_model;
    return [model || '未填模型', arc.provider_name === 'unknown' ? '' : arc.provider_name,
      arc.channel, '有效 ' + arc.valid_count + '/' + arc.total_catalog + ' 项', shortDate(arc.last_captured_at)]
      .filter(Boolean).join(' · ');
  }

  function archiveSummaryMarkup(arc, labelPrefix = '') {
    if (!arc) return '';
    const pills = protocolOrder.map(p => {
      const cov = arc.protocol_coverage?.[p];
      if (!cov || !cov.total) return '';
      return '<span class="th-arc-proto-pill">' + esc(meta.protocols[p]) + ' <strong>' + cov.valid + '/' + cov.total + '</strong></span>';
    }).join('');
    const warnParts = [];
    if (arc.stale_count) warnParts.push('<span class="th-arc-badge is-warn">规则变更 ' + arc.stale_count + ' 项</span>');
    if (arc.expired_count) warnParts.push('<span class="th-arc-badge is-warn">超 ' + (meta?.expiry_days || 30) + ' 天 ' + arc.expired_count + ' 项</span>');
    const tagCls = arc.mixed ? 'is-warn' : arc.source_kind === 'official' ? 'is-official' : 'is-miss';
    return '<div style="padding:10px 12px;border-radius:8px;background:var(--th-bg);border:1px solid var(--th-line);font-size:12px">'
      + '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">'
      + (labelPrefix ? '<span class="th-small">' + esc(labelPrefix) + '</span>' : '')
      + '<strong>' + esc(arc.name) + '</strong>'
      + '<span class="th-arc-badge ' + tagCls + '">' + esc(configSourceLabel(arc)) + '</span>'
      + (arc.standard_model && arc.standard_model !== arc.model ? '<span class="th-small">标准模型 ' + esc(arc.standard_model) + '</span>' : '')
      + (arc.model ? '<span class="th-small">请求模型 ' + esc(arc.model) + '</span>' : '')
      + (arc.provider_name && arc.provider_name !== 'unknown' ? '<span class="th-small">供应商 ' + esc(arc.provider_name) + '</span>' : '')
      + (arc.channel ? '<span class="th-arc-badge is-miss">渠道 ' + esc(arc.channel) + '</span>' : '')
      + '</div>'
      + '<div class="th-arc-proto-strip">' + pills + '</div>'
      + '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:8px">'
      + '<span class="th-small">有效 ' + arc.valid_count + '/' + arc.total_catalog + ' 项 · 最近更新 ' + esc(shortDate(arc.last_captured_at)) + '</span>'
      + warnParts.join('')
      + '</div></div>';
  }

  let lastOfflineA = '', lastOfflineB = '';

  function syncArchiveDropdowns() {
    const pArcs = profileArchives();
    const taskOpts = op === 'offline_compare' ? offlineTaskOptions() : [];
    const sig = JSON.stringify([
      op, activeProfile(),
      pArcs.map(a => [a.id, a.name, a.source_kind, a.standard_model, a.mixed, a.valid_count, a.stale_count, a.expired_count, a.updated]),
      taskOpts.map(t => t.value),
    ]);

    // Validate selections exist in current profile
    if (op === 'compare') {
      if (archiveAVal && archiveAVal.startsWith('archive:')) archiveAVal = archiveAVal.slice(8);
      if (archiveAVal && archiveAVal.startsWith('task:')) archiveAVal = '';
      if (!replay() && archivesLoaded && archiveAVal && !pArcs.some(a => a.id === archiveAVal)) archiveAVal = '';
      if (!archiveAVal && pArcs.length) archiveAVal = pArcs[0].id;
    } else if (op === 'offline_compare') {
      if (archiveAVal && !archiveAVal.includes(':')) archiveAVal = 'archive:' + archiveAVal;
      const validSet = new Set([...pArcs.map(a => 'archive:' + a.id), ...taskOpts.map(t => t.value)]);
      if (!replay() && archivesLoaded && archiveAVal && !validSet.has(archiveAVal)) archiveAVal = '';
      if (!replay() && archivesLoaded && archiveBVal && !validSet.has(archiveBVal)) archiveBVal = '';
      // Keep the side the user just picked, then fill the other from a different archive.
      if (archiveAVal.startsWith('archive:') && archiveAVal === archiveBVal) {
        if (archiveAVal === lastOfflineA && archiveBVal !== lastOfflineB) archiveAVal = '';
        else archiveBVal = '';
      }
      const other = val => [...validSet].find(v => v.startsWith('archive:') && v !== val) || '';
      if (!archiveAVal) archiveAVal = other(archiveBVal);
      if (!archiveBVal) archiveBVal = other(archiveAVal);
      lastOfflineA = archiveAVal;
      lastOfflineB = archiveBVal;
    }
    if (archivesLoaded && recordArchiveVal !== '__new__' && !pArcs.some(a => a.id === recordArchiveVal)) recordArchiveVal = '__new__';
    if (archivesLoaded && syncArchiveVal !== '__new__' && !pArcs.some(a => a.id === syncArchiveVal)) syncArchiveVal = '__new__';

    if (sig !== dropdownSig) {
      dropdownSig = sig;
      const arcItemsA = op === 'offline_compare'
        ? [
            {value: '', label: (pArcs.length || taskOpts.length) ? '请选择基准来源 A' : '暂无可用存档或历史任务'},
            ...pArcs.map(a => ({value: 'archive:' + a.id, label: configArchiveLabel(a), sub: configArchiveDetail(a)})),
            ...taskOpts,
          ]
        : [
            {value: '', label: pArcs.length ? '请选择基准接口存档' : '当前套件暂无接口存档'},
            ...pArcs.map(a => ({value: a.id, label: configArchiveLabel(a), sub: configArchiveDetail(a)})),
          ];
      if (op === 'compare' && replay() && archiveAVal && !arcItemsA.some(i => i.value === archiveAVal))
        arcItemsA.push({value: archiveAVal, label: '原任务参考快照（原存档不可用）'});
      renderDropdown('interface-archive-a', arcItemsA, archiveAVal);

      const arcItemsB = [
        {value: '', label: (pArcs.length || taskOpts.length) ? '请选择对比来源 B' : '暂无可用存档或历史任务'},
        ...pArcs.map(a => ({value: 'archive:' + a.id, label: configArchiveLabel(a), sub: configArchiveDetail(a)})),
        ...taskOpts,
      ];
      renderDropdown('interface-archive-b', arcItemsB, archiveBVal);

      const recItems = [
        {value: '__new__', label: '+ 新建接口存档', sub: '采集后自动创建独立接口存档'},
        ...pArcs.map(a => ({value: a.id, label: '追加到 ' + configArchiveLabel(a), sub: configArchiveDetail(a)})),
      ];
      renderDropdown('interface-record-archive', recItems, recordArchiveVal);

      const syncItems = [
        {value: '__new__', label: '+ 新建接口存档', sub: '完成后按下方名称新建存档'},
        ...pArcs.map(a => ({value: a.id, label: '合并到 ' + configArchiveLabel(a), sub: configArchiveDetail(a)})),
      ];
      renderDropdown('interface-sync-b-target', syncItems, syncArchiveVal);
    }

    setDropdown('interface-archive-a', archiveAVal);
    setDropdown('interface-archive-b', archiveBVal);
    setDropdown('interface-record-archive', recordArchiveVal);
    setDropdown('interface-sync-b-target', syncArchiveVal);

    // Update archive summaries
    const arcA = op === 'compare' ? activeReferenceArchive() : (parseOfflineSource(archiveAVal)?.type === 'archive' ? findArchive(parseOfflineSource(archiveAVal).id) : null);
    q('#interface-archive-a-summary').innerHTML = archiveSummaryMarkup(arcA);
    q('#interface-archive-a-note').hidden = !!arcA;
    const arcB = activeOfflineArchiveB();
    q('#interface-archive-b-summary').innerHTML = archiveSummaryMarkup(arcB);
    q('#interface-archive-b-note').hidden = !!arcB;

    // Record target form toggle
    const isNewRec = recordArchiveVal === '__new__';
    q('#interface-record-name-field').hidden = !isNewRec;
    q('#interface-record-tag-field').hidden = !isNewRec;
    q('#interface-record-standard-model-field').hidden = !isNewRec;
    q('#interface-record-notes-field').hidden = !isNewRec;
    q('#interface-record-skip-wrap').hidden = isNewRec;
    const recArc = isNewRec ? null : findArchive(recordArchiveVal);
    q('#interface-record-archive-note').textContent = recArc
      ? '目标存档已有 ' + recArc.valid_count + '/' + recArc.total_catalog + ' 项有效记录；可一键“只选缺失项”或“只选异常/过期项”。'
      : '请填写存档名称并选择来源。留空标准模型时，存档按实际请求模型归组。';

    // Sync-B form toggle
    const syncOn = !!q('#interface-sync-b-enabled')?.checked;
    q('#interface-sync-b-fields').hidden = !syncOn;
    const isNewSync = syncArchiveVal === '__new__';
    q('#interface-sync-mode-field').hidden = isNewSync;
    q('#interface-sync-b-name-field').hidden = !isNewSync;
    q('#interface-sync-b-tag-field').hidden = !isNewSync;
    q('#interface-sync-b-standard-model-field').hidden = !isNewSync;
  }

  function syncTargets() {
    const pinned = replayTargetB(), rows = pinned ? [pinned] : objects();
    if (pinned) targetId = pinned.id;
    else if (objectsReady() && !rows.some(o => o.id === targetId)) targetId = '';
    const key = JSON.stringify([pinned?.id, rows.map(o => [o.id, o.name, o.url, o.has_api_key])]);
    if (key !== targetKey) {
      targetKey = key;
      renderDropdown('interface-target-b', [{value: '', label: rows.length ? '请选择测试对象' : '暂无测试对象'}, ...rows.map(o => ({value: o.id, label: o.name + (pinned ? '（原任务配置）' : ''), sub: o.url + (o.has_api_key ? ' · 已保存密钥' : '')}))], targetId);
    }
    q('#interface-target-b').disabled = !!pinned;
    setDropdown('interface-target-b', targetId);
    const selected = rows.find(o => o.id === targetId);
    q('#interface-target-b-note').textContent = selected ? selected.url + (selected.anthropic_url ? ' · Anthropic：' + selected.anthropic_url : '') + (pinned ? ' · 重放沿用原任务端点和密钥' : '') : '没有可选对象时，先到“测试对象”页新增。';
  }

  function applyModeLayout() {
    qa('[data-interface-op]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.interfaceOp === op)));
    const noteMap = {
      compare: '以左侧接口存档 A 为行为基准（不发请求），仅实时请求右侧待测平台 B，费用减半；若勾选了存档未覆盖或规则变更的用例，将在启动前拦截提示。',
      offline_compare: '纯本地 0 Token 离线对比：选择两份接口存档或历史任务，直接基于已存证据按当前对比规则秒出一致/差异报告，不发起任何网络请求。',
      record: '对一个测试对象发起实时请求。任务结束后，系统校验本次响应并将有效证据写入所选存档。已有结果可在「基线管理 → 接口存档」从历史任务导入。',
      direct: '同一组用例同时并发请求两个平台，以 A 的实际行为为基准，判断 B 是否与 A 一致；跑完后也可一键将任一侧存入接口存档。',
    };
    q('#interface-pair-note').textContent = noteMap[op] || noteMap.direct;
    q('#interface-archive-a-card').hidden = !(op === 'compare' || op === 'offline_compare');
    q('#interface-archive-b-card').hidden = op !== 'offline_compare';
    q('#interface-target-a-card').hidden = op === 'offline_compare';
    q('#interface-target-b-card').hidden = op !== 'direct';
    q('#interface-record-target-card').hidden = op !== 'record';
    q('#interface-sync-b-box').hidden = !['compare','direct'].includes(op);
    q('#interface-replay-ref').hidden = !replay() || op !== 'compare' || replayReference?.id !== archiveAVal;
    q('#th-connection-check-row').hidden = op === 'offline_compare';

    const letterEl = q('#interface-target-a-letter');
    const titleEl = q('#interface-target-a-title');
    const subEl = q('#interface-target-a-sub');
    const cardA = q('#interface-target-a-card');
    if (op === 'compare') {
      letterEl.textContent = 'B';
      letterEl.style.background = '#f0ebfa'; letterEl.style.color = '#7651ad';
      titleEl.textContent = '待测平台 B';
      subEl.textContent = '实时实测 · 与存档 A 对比';
      cardA.style.borderTopColor = '#8463c4';
    } else if (op === 'record') {
      letterEl.textContent = 'A';
      letterEl.style.background = ''; letterEl.style.color = '';
      titleEl.textContent = '采集目标平台';
      subEl.textContent = '单平台实测 · 写入右侧存档';
      cardA.style.borderTopColor = '';
    } else {
      letterEl.textContent = 'A';
      letterEl.style.background = ''; letterEl.style.color = '';
      titleEl.textContent = '平台 A';
      subEl.textContent = '行为基准';
      cardA.style.borderTopColor = '';
    }
    q('#interface-archive-a-label').textContent = op === 'offline_compare' ? '选择基准来源（存档或历史任务）' : '选择接口存档';
  }

  function paramsSummary(c) {
    const params = c.summary_params || {};
    const parts = Object.entries(params).map(([k, v]) => k + '=' + JSON.stringify(v));
    if (parts.length) return '关键参数：' + parts.join(' · ');
    const x = c.output_limit;
    return !x?.sent ? '不传输出上限，使用服务端默认' : x.field + ' = ' + JSON.stringify(x.value);
  }

  function visibleCases() {
    const search = q('#interface-search').value.trim().toLowerCase(), protocol = q('#interface-filter-protocol').value;
    return selectedCatalog().filter(c => (!protocol || c.protocol === protocol) && (!search || [c.name, c.purpose, c.category, c.doc_ref, groupTag[c.group] || ''].join(' ').toLowerCase().includes(search)));
  }

  function caseStatusBadges(c) {
    const tags = [];
    if (c.high_cost) {
      tags.push('<span class="th-arc-badge is-cost">高消耗 ~' + fmtTokens(c.est_input_tokens) + '</span>');
    }
    const arcA = activeReferenceArchive();
    if (op === 'compare' && arcA) {
      const st = arcA.case_statuses?.[c.id];
      if (!st) tags.push('<span class="th-arc-badge is-miss">存档缺失</span>');
      else if (st.status === 'valid') {
        tags.push('<span class="th-arc-badge is-valid">✓ 已存档 ' + esc(shortDate(st.captured_at).slice(5)) + '</span>');
        if (st.expired) tags.push('<span class="th-arc-badge is-warn">超30天</span>');
      } else if (st.status === 'stale') tags.push('<span class="th-arc-badge is-warn">↻ 规则变更</span>');
      else tags.push('<span class="th-arc-badge is-warn">采集不完整</span>');
    } else if (op === 'record' && arcA) {
      const st = arcA.case_statuses?.[c.id];
      const skip = q('#interface-record-skip')?.checked;
      if (!st) tags.push('<span class="th-arc-badge is-miss">未存档</span>');
      else if (st.status === 'valid') {
        tags.push('<span class="th-arc-badge is-valid">✓ ' + (skip ? '已有将跳过' : '已有将刷新') + '</span>');
        if (st.expired) tags.push('<span class="th-arc-badge is-warn">超30天</span>');
      } else if (st.status === 'stale') tags.push('<span class="th-arc-badge is-warn">↻ 规则变更</span>');
      else tags.push('<span class="th-arc-badge is-warn">上次不完整</span>');
    } else if (op === 'offline_compare') {
      const arcB = activeOfflineArchiveB();
      if (arcA && arcB) {
        const okA = arcA.case_statuses?.[c.id]?.status === 'valid';
        const okB = arcB.case_statuses?.[c.id]?.status === 'valid';
        if (okA && okB) tags.push('<span class="th-arc-badge is-valid">✓ 两侧均覆盖</span>');
        else if (okA) tags.push('<span class="th-arc-badge is-miss">缺 B</span>');
        else if (okB) tags.push('<span class="th-arc-badge is-miss">缺 A</span>');
        else tags.push('<span class="th-arc-badge is-miss">两侧缺失</span>');
      }
    }
    return tags.length ? '<div class="th-case-tags">' + tags.join('') + '</div>' : '';
  }

  function caseCard(c) {
    const prefix = '[' + meta.protocols[c.protocol] + '] ', name = c.name.startsWith(prefix) ? c.name.slice(prefix.length) : c.name;
    const badge = [groupTag[c.group], c.category].filter(Boolean).join(' · ');
    const doc = c.doc_ref ? '<small>依据：' + esc(c.doc_ref) + '</small>' : '';
    const perSideNote = op === 'direct' ? ('每平台 ' + c.steps + ' 次请求') : op === 'offline_compare' ? '离线 0 请求' : (c.steps + ' 次请求');
    return '<label class="th-dataset"><input type="checkbox" data-interface-case="' + esc(c.id) + '"' + (ids.includes(c.id) ? ' checked' : '') + '><span>' + esc((badge ? '[' + badge + '] ' : '') + name) + caseStatusBadges(c) + '<small>' + esc(c.purpose) + '</small>' + doc + '<small>' + esc(paramsSummary(c)) + ' · ' + perSideNote + '</small>' + (c.notes || []).map(note => '<small>' + esc(note) + '</small>').join('') + '</span></label>';
  }

  function renderSmartBar() {
    const bar = q('#interface-smart-bar');
    if (!bar || !meta) return;
    const all = selectedCatalog();
    const arcA = activeReferenceArchive();
    const arcB = activeOfflineArchiveB();
    const btns = [];
    if (op === 'compare' && arcA) {
      const covered = all.filter(c => arcA.case_statuses?.[c.id]?.status === 'valid').length;
      btns.push('<button type="button" class="th-cat-chip" data-smart-select="covered">只选存档已覆盖 <span class="th-cat-count">' + covered + '</span></button>');
    } else if (op === 'offline_compare' && arcA && arcB) {
      const common = all.filter(c => arcA.case_statuses?.[c.id]?.status === 'valid' && arcB.case_statuses?.[c.id]?.status === 'valid').length;
      btns.push('<button type="button" class="th-cat-chip" data-smart-select="common_both">只选两侧共同覆盖 <span class="th-cat-count">' + common + '</span></button>');
    } else if (op === 'record' && arcA) {
      const missing = all.filter(c => !arcA.case_statuses?.[c.id]).length;
      const needRefresh = all.filter(c => { const s = arcA.case_statuses?.[c.id]; return s && (s.status !== 'valid' || s.expired); }).length;
      btns.push('<button type="button" class="th-cat-chip" data-smart-select="missing">只选缺失项 <span class="th-cat-count">' + missing + '</span></button>');
      btns.push('<button type="button" class="th-cat-chip" data-smart-select="refresh">只选异常/过期项 <span class="th-cat-count">' + needRefresh + '</span></button>');
    }
    const lowCost = all.filter(c => !c.high_cost).length;
    const highCost = all.filter(c => c.high_cost).length;
    btns.push('<button type="button" class="th-cat-chip" data-smart-select="low_cost">常规能力全选（不含 60K/115K） <span class="th-cat-count">' + lowCost + '</span></button>');
    if (highCost) btns.push('<button type="button" class="th-cat-chip" data-smart-select="high_cost">仅长缓存档（60K/115K） <span class="th-cat-count">' + highCost + '</span></button>');
    bar.innerHTML = '<span class="th-interface-cat-label">智能快选：</span>' + btns.join('');
  }

  function updateOptionABanner() {
    const box = q('#interface-option-a-box');
    if (!box) return;
    if (op === 'compare') {
      const arc = activeReferenceArchive();
      if (!arc || !ids.length) { box.hidden = true; return; }
      const missing = [], stale = [], incomplete = [], expired = [];
      for (const id of ids) {
        const st = arc.case_statuses?.[id];
        if (!st) missing.push(id);
        else if (st.status === 'stale') stale.push(id);
        else if (st.status === 'incomplete') incomplete.push(id);
        else if (st.expired) expired.push(id);
      }
      const blocking = [...missing, ...stale, ...incomplete];
      if (blocking.length) {
        const parts = [];
        if (missing.length) parts.push('存档缺失 ' + missing.length + ' 项');
        if (stale.length) parts.push('规则变更 ' + stale.length + ' 项');
        if (incomplete.length) parts.push('采集不完整 ' + incomplete.length + ' 项');
        box.hidden = false;
        box.innerHTML = '<strong>无法直接对比（选项 A 防浪费保护）：</strong>所选用例中有 ' + esc(parts.join('、')) + '，在存档「' + esc(arc.name) + '」中尚未有效覆盖。'
          + '<div class="th-arc-alert-actions">'
          + '<button type="button" class="th-link-button" data-option-a="trim">一键移除这 ' + blocking.length + ' 项</button>'
          + '<button type="button" class="th-link-button" data-option-a="recapture">去补采这 ' + blocking.length + ' 项到存档</button>'
          + '</div>';
        return;
      }
      if (expired.length) {
        box.hidden = false;
        box.innerHTML = '<strong>存档时效提醒（软提醒，不阻断对比）：</strong>所选用例中有 ' + expired.length + ' 项采集于 ' + (meta?.expiry_days || 30) + ' 天前，若该平台近期有接口升级建议适时刷新。'
          + '<div class="th-arc-alert-actions"><button type="button" class="th-link-button" data-option-a="refresh_expired">去刷新这 ' + expired.length + ' 项</button></div>';
        return;
      }
      box.hidden = true;
    } else if (op === 'offline_compare') {
      const arcA = activeReferenceArchive(), arcB = activeOfflineArchiveB();
      if (!arcA || !arcB || !ids.length) { box.hidden = true; return; }
      const bad = ids.filter(id => arcA.case_statuses?.[id]?.status !== 'valid' || arcB.case_statuses?.[id]?.status !== 'valid');
      if (bad.length) {
        box.hidden = false;
        box.innerHTML = '<strong>部分用例未在两侧存档同时有效覆盖（' + bad.length + ' 项）：</strong>离线对比要求两侧均有完整有效存档。'
          + '<div class="th-arc-alert-actions"><button type="button" class="th-link-button" data-option-a="trim_offline">一键仅保留两侧共同覆盖项</button></div>';
        return;
      }
      box.hidden = true;
    } else {
      box.hidden = true;
    }
  }

  function requestMetrics(cases) {
    const mapReq = new Map(), mapTok = new Map();
    for (const c of cases) {
      const k = c.request_key || c.id;
      if (!mapReq.has(k)) {
        mapReq.set(k, c.steps);
        mapTok.set(k, c.est_input_tokens || 200 * c.steps);
      }
    }
    const mult = op === 'offline_compare' ? 0 : (op === 'direct' ? 2 : 1);
    const reqs = [...mapReq.values()].reduce((a, b) => a + b, 0) * mult;
    const toks = [...mapTok.values()].reduce((a, b) => a + b, 0) * mult;
    return {reqs, toks};
  }

  function updateCaseCounts() {
    const all = selectedCatalog(), visible = visibleCases(), selected = new Set(ids);
    const totalSelected = all.filter(c => selected.has(c.id)).length;
    q('#interface-total-count').textContent = '共 ' + all.length + ' 项 · 已选 ' + totalSelected;
    const clearBtn = q('#interface-clear-all');
    if (clearBtn) clearBtn.disabled = totalSelected === 0;
    for (const panel of q('#interface-protocols').querySelectorAll('[data-interface-protocol]')) {
      const protocol = panel.dataset.interfaceProtocol;
      const rows = all.filter(c => c.protocol === protocol), shownRows = visible.filter(c => c.protocol === protocol);
      panel.querySelector('[data-interface-protocol-count]').textContent = (shownRows.length === rows.length ? '共 ' + rows.length + ' 项' : '显示 ' + shownRows.length + ' / ' + rows.length + ' 项') + ' · 已选 ' + rows.filter(c => selected.has(c.id)).length;
      const allBtn = panel.querySelector('[data-interface-selection="all"]');
      const allSelected = shownRows.length > 0 && shownRows.every(c => selected.has(c.id));
      const filtered = shownRows.length !== rows.length;
      const allLabel = allSelected ? (filtered ? '取消筛选项全选' : '取消全选') : (filtered ? '全选筛选项' : '全选本协议');
      if (allBtn.getAttribute('aria-busy') === 'true') allBtn.dataset.idleText = allLabel; else allBtn.textContent = allLabel;
      const baseBtn = panel.querySelector('[data-interface-selection="common"]');
      if (baseBtn) {
        const baseRows = shownRows.filter(c => c.group === 'common');
        const baseSelected = baseRows.length > 0 && baseRows.every(c => selected.has(c.id));
        const baseLabel = baseSelected ? '取消基础项' : '只选基础项';
        if (baseBtn.getAttribute('aria-busy') === 'true') baseBtn.dataset.idleText = baseLabel; else baseBtn.textContent = baseLabel;
      }
      for (const chip of panel.querySelectorAll('[data-interface-cat-toggle]')) {
        const cat = chip.dataset.interfaceCatToggle;
        const catRows = shownRows.filter(c => quickBucket(c) === cat);
        const picked = catRows.filter(c => selected.has(c.id)).length;
        const state = picked === 0 ? 'none' : picked === catRows.length ? 'all' : 'partial';
        chip.dataset.state = state;
        chip.setAttribute('aria-pressed', state === 'all' ? 'true' : state === 'partial' ? 'mixed' : 'false');
        const labelEl = chip.querySelector('[data-cat-name]');
        if (labelEl) labelEl.textContent = (state === 'all' ? '✓ ' : '') + cat;
        const countEl = chip.querySelector('.th-cat-count');
        if (countEl) countEl.textContent = picked + '/' + catRows.length;
      }
    }
  }

  function renderCases() {
    const visible = visibleCases(), all = selectedCatalog();
    const filtered = !!(q('#interface-search').value.trim() || q('#interface-filter-protocol').value);
    const hints = meta.profiles[activeProfile()]?.protocol_hints || {};
    const panels = protocolOrder.map(protocol => {
      const cases = visible.filter(c => c.protocol === protocol); if (!cases.length) return '';
      const bodyId = 'interface-cases-' + protocol;
      const open = expandedProtocols.get(protocol) ?? (filtered || protocol === 'openai');
      const label = meta.protocols[protocol];
      const sub = protocolPaths[protocol] + (hints[protocol] ? ' · ' + hints[protocol] : '');
      const hasBase = cases.some(c => c.group === 'common') && cases.some(c => c.group !== 'common');
      const baseAction = hasBase ? '<button type="button" class="th-link-button" data-interface-selection="common" data-interface-scope="' + protocol + '">只选基础项</button>' : '';
      const presentBuckets = new Set(cases.map(quickBucket));
      const categories = bucketOrder.filter(b => presentBuckets.has(b));
      const catBar = categories.length > 1 ? '<div class="th-interface-cat-bar" role="group" aria-label="' + esc(label) + ' 快捷选择"><span class="th-interface-cat-label">快捷选择：</span>' + categories.map(cat => '<button type="button" class="th-cat-chip" data-interface-cat-toggle="' + esc(cat) + '" data-interface-scope="' + protocol + '" data-state="none" aria-pressed="false"><span data-cat-name>' + esc(cat) + '</span><span class="th-cat-count"></span></button>').join('') + '</div>' : '';
      return '<section class="th-interface-protocol" data-interface-protocol="' + protocol + '"><div class="th-interface-protocol-head"><button type="button" class="th-interface-protocol-toggle" data-interface-toggle="' + protocol + '" aria-expanded="' + open + '" aria-controls="' + bodyId + '"><span class="th-interface-chevron" aria-hidden="true">›</span><span><strong>' + esc(label) + '</strong><small>' + esc(sub) + '</small></span><span class="th-interface-protocol-count" data-interface-protocol-count></span></button><div class="th-interface-protocol-actions">' + baseAction + '<button type="button" class="th-link-button" data-interface-selection="all" data-interface-scope="' + protocol + '">全选本协议</button></div></div><div class="th-interface-protocol-body" id="' + bodyId + '"' + (open ? '' : ' hidden') + '>' + catBar + '<div class="th-grid">' + cases.map(caseCard).join('') + '</div></div></section>';
    }).join('');
    q('#interface-protocols').innerHTML = panels || '<p class="th-note">当前筛选条件下没有测试项。</p>';
    renderSmartBar();
    updateCaseCounts();
    updateOptionABanner();
    q('#interface-filter-count').textContent = '当前显示 ' + visible.length + ' / ' + all.length + ' 项。筛选只影响显示，不会取消已选项。';
  }

  function catalogRenderKey() {
    const arcA = activeReferenceArchive(), arcB = activeOfflineArchiveB();
    return JSON.stringify([activeProfile(), op, arcA?.id, arcA?.updated, arcB?.id, arcB?.updated, q('#interface-record-skip')?.checked]);
  }

  function update() {
    syncTargets();
    if (!meta) return;
    applyModeLayout();
    const profile = activeProfile();
    q('#interface-profile').value = profile;
    setDropdown('interface-profile', profile);
    syncArchiveDropdowns();

    const rKey = catalogRenderKey();
    if (lastCatalogKey !== rKey) {
      const prevProfile = lastCatalogKey ? JSON.parse(lastCatalogKey)[0] : null;
      lastCatalogKey = rKey;
      const cases = selectedCatalog();
      ids = ids.filter(id => cases.some(c => c.id === id));
      if (prevProfile && prevProfile !== profile) expandedProtocols.clear();
      renderCases();
    } else {
      renderSmartBar();
      updateCaseCounts();
      updateOptionABanner();
    }
    q('#interface-basis').textContent = meta.profiles[profile]?.basis || '';
    const chosen = selectedCatalog().filter(c => ids.includes(c.id));

    if (op === 'offline_compare') {
      q('#th-selection-summary').textContent = chosen.length ? ('离线互比 · 已选 ' + chosen.length + ' 个用例（0 请求）') : '离线互比 · 未指定用例时自动取双方共同覆盖项';
      q('#th-selection-detail').textContent = '纯本地依据存档证据重算一致性，不向任何模型发送请求，立即生成可导出的完整 HTML 报告。';
      q('#interface-plan').textContent = (!archiveAVal || !archiveBVal)
        ? '请分别选择基准来源 A 与对比来源 B。'
        : (archiveAVal === archiveBVal ? '提示：A 与 B 选择了相同来源，建议选择两个不同存档或不同时间快照。' : '已就绪：点击下方按钮立即执行 0 Token 离线对比。');
      return;
    }

    if (op === 'record') {
      const recArc = recordArchiveVal !== '__new__' ? findArchive(recordArchiveVal) : null;
      const skip = !!(recArc && q('#interface-record-skip')?.checked);
      const effectiveCases = skip ? chosen.filter(c => recArc.case_statuses?.[c.id]?.status !== 'valid') : chosen;
      const skippedCount = chosen.length - effectiveCases.length;
      const {reqs, toks} = requestMetrics(effectiveCases);
      q('#th-selection-summary').textContent = '采集存档 · 已选 ' + chosen.length + ' 项' + (skippedCount ? '（跳过 ' + skippedCount + ' 项已有有效存档，实测 ' + effectiveCases.length + ' 项）' : '');
      q('#th-selection-detail').textContent = '预计最多 ' + reqs + ' 次测试请求 · 预估输入约 ' + fmtTokens(toks) + ' tokens · 连通性检查另发 ' + protocols().length + ' 次请求。';
    } else if (op === 'compare') {
      const {reqs, toks} = requestMetrics(chosen);
      q('#th-selection-summary').textContent = '对比存档 · 已选 ' + chosen.length + ' 个用例（仅测平台 B）';
      q('#th-selection-detail').textContent = '平台 A 直接复用存档不发请求；平台 B 最多 ' + reqs + ' 次测试请求 · 预估输入约 ' + fmtTokens(toks) + ' tokens · 连通性检查 ' + protocols().length + ' 次。';
    } else {
      const {reqs, toks} = requestMetrics(chosen);
      q('#th-selection-summary').textContent = '双平台实时直比 · 已选 ' + chosen.length + ' 个用例';
      q('#th-selection-detail').textContent = '两侧合计最多 ' + reqs + ' 次测试请求 · 预估输入约 ' + fmtTokens(toks) + ' tokens · 连通性检查 ' + (protocols().length * 2) + ' 次。';
    }

    const body = {mode: 'consistency', model: q('#th-model').value.trim() || 'preview', replay_id: replay(), ...bodyForApi()};
    const key = JSON.stringify(body);
    if (previewKey === key) return;
    previewKey = key; clearTimeout(timer); const current = ++generation;
    if (!ids.length) { q('#interface-plan').textContent = '请选择测试用例。'; return; }
    if (op === 'direct' && (!body.target_b?.object_id || !body.target_b?.model)) { q('#interface-plan').textContent = '请选择平台 B 的测试对象并填写模型名称。'; return; }
    if (op === 'compare' && !archiveAVal) { q('#interface-plan').textContent = '请先在左侧选择一份基准接口存档。'; return; }
    if (op === 'record' && recordArchiveVal === '__new__' && !q('#interface-record-name').value.trim()) { q('#interface-plan').textContent = '请填写新接口存档的名称，或从下拉框选择已有存档追加。'; return; }
    const opts = body.options;
    if ((opts['archive-name'] && !opts['archive-source-kind']) || (opts['sync-archive-name'] && !opts['sync-archive-source-kind'])) {
      q('#interface-plan').textContent = '请选择存档来源（原厂 API 或供应商实测）。';
      return;
    }
    q('#interface-plan').textContent = '正在核对执行计划…';
    timer = setTimeout(async () => {
      try {
        const r = await api('/interface/plan', 'POST', body);
        if (current !== generation) return;
        lastPlan = r;
        if (r.reference_error) {
          q('#interface-plan').textContent = '⚠️ ' + r.reference_error;
        } else if (op === 'record' && r.record_plan) {
          const rp = r.record_plan;
          q('#interface-plan').textContent = rp.run_ids.length
            ? ('目标存档「' + rp.archive_name + '」：跳过 ' + rp.skip_ids.length + ' 项有效存档，本次实测 ' + rp.run_ids.length + ' 项（最多 ' + rp.run_requests_max + ' 次请求 · 预估输入 ~' + fmtTokens(rp.run_est_input_tokens) + ' tokens）。')
            : ('目标存档「' + rp.archive_name + '」已完整覆盖所选 ' + rp.skip_ids.length + ' 项用例，无需重复采集（如需重测请取消勾选“自动跳过”）。');
        } else if (op === 'compare' && r.reference) {
          const age = r.archive_check?.max_age_days;
          q('#interface-plan').textContent = (r.pinned ? '沿用原任务快照 · ' : '') + r.cases.length + ' 个用例均已覆盖于存档「' + (r.reference.archive_name || r.reference.provider_name) + '」' + (age >= (meta?.expiry_days || 30) ? '（部分采于 ' + age + ' 天前）' : '') + '。本次仅测平台 B，最多 ' + r.requests_max + ' 次请求（预估输入 ~' + fmtTokens(r.est_input_tokens) + ' tokens）。';
        } else if (op === 'record') {
          q('#interface-plan').textContent = '将采集 ' + r.cases.length + ' 个用例（最多 ' + r.requests_max + ' 次请求 · 预估输入 ~' + fmtTokens(r.est_input_tokens) + ' tokens）并写入接口存档。';
        } else {
          q('#interface-plan').textContent = r.cases.length + ' 个用例，两侧合计最多 ' + r.requests_max + ' 次测试请求（预估输入 ~' + fmtTokens(r.est_input_tokens) + ' tokens）。本次并发请求 A、B。';
        }
      } catch (e) { if (current === generation) q('#interface-plan').textContent = e.message; }
    }, 250);
  }

  function setSelection(newIds) {
    ids = [...new Set(newIds)];
    const selected = new Set(ids);
    for (const input of root.querySelectorAll('[data-interface-case]')) input.checked = selected.has(input.dataset.interfaceCase);
    updateCaseCounts();
    updateOptionABanner();
    changed();
  }

  function restore(saved) {
    if (!saved) return;
    const savedOp = saved.options?.operation;
    if (['compare', 'offline_compare', 'record', 'direct'].includes(savedOp)) op = savedOp;
    q('#interface-profile').value = resolveProfile(saved.options?.profile);
    if (saved.options?.timeout !== undefined) q('#interface-timeout').value = saved.options.timeout;
    if (saved.options?.['provider-name'] !== undefined) q('#th-provider-name').value = saved.options['provider-name'];
    q('#th-channel').value = saved.options?.channel || '';
    targetId = saved.target_b?.object_id || '';
    q('#interface-model-b').value = saved.target_b?.model || '';
    q('#interface-provider-b').value = saved.target_b?.provider_name || '';
    q('#interface-channel-b').value = saved.target_b?.channel || '';
    if (saved.options?.reference) archiveAVal = saved.options.reference.replace(/^archive:/,'');
    else if (saved.offline_a) archiveAVal = saved.offline_a;
    if (saved.offline_b) archiveBVal = saved.offline_b;
    recordArchiveVal = saved.options?.['archive-id'] || saved.record_archive || '__new__';
    q('#interface-record-name').value = '';
    q('#interface-record-skip').checked = true;
    if (saved.options?.['archive-name']) q('#interface-record-name').value = saved.options['archive-name'];
    q('#interface-record-tag').value = saved.options?.['archive-source-kind'] || '';
    q('#interface-record-standard-model').value = saved.options?.['archive-standard-model'] || '';
    q('#interface-record-notes').value = saved.options?.['archive-notes'] || '';
    if (saved.options?.['skip-existing'] !== undefined) q('#interface-record-skip').checked = saved.options['skip-existing'] !== '0';
    q('#interface-latest').checked = false;
    q('#interface-sync-mode').value = saved.options?.['sync-mode'] || 'only_missing';
    q('#interface-sync-b-enabled').checked = false;
    if (saved.sync_b_enabled !== undefined) q('#interface-sync-b-enabled').checked = !!saved.sync_b_enabled;
    syncArchiveVal = saved.sync_b_target || saved.options?.['sync-archive-id'] || '__new__';
    q('#interface-sync-b-name').value = saved.sync_b_name ?? saved.options?.['sync-archive-name'] ?? '';
    q('#interface-sync-b-tag').value = saved.sync_b_tag ?? saved.options?.['sync-archive-source-kind'] ?? '';
    q('#interface-sync-b-standard-model').value = saved.sync_b_standard_model ?? saved.options?.['sync-archive-standard-model'] ?? '';
    ids = Array.isArray(saved.case_ids) ? saved.case_ids.map(id => id.includes('__') ? id : (saved.protocol || legacyProtocol() || 'openai') + '__' + id) : [];
    lastCatalogKey = ''; dropdownSig = ''; previewKey = '';
    update();
  }

  async function loadArchives(focusId) {
    try {
      const data = await api('/interface/archives');
      if (!Array.isArray(data.archives)) throw new Error('接口存档列表响应格式异常');
      q('#web-arc-load-error').hidden = true;
      closeArchiveDialog();
      archives = data.archives;
      archivesLoaded = true;
      archiveDetailsCache.clear();
      dropdownSig = '';
      lastCatalogKey = '';
      if (meta) update();
      renderArchiveManager(focusId);
    } catch (e) {
      q('#web-arc-load-error').hidden = false;
      if (!archives.length) {
        q('#web-bl-interface-cards').replaceChildren();
        q('#web-arc-model').replaceChildren(new Option('暂时无法加载', ''));
      }
      showError(e);
    }
  }

  function jumpToCaptureArchive(archiveId, preselectIds) {
    const arc = findArchive(archiveId);
    if (!arc) return;
    op = 'record';
    q('#interface-profile').value = resolveProfile(arc.profile);
    recordArchiveVal = arc.id;
    q('#interface-record-skip').checked = false;
    if (typeof selectLiveTarget === 'function') {
      selectLiveTarget({
        object_id: arc.object_id || '',
        model: arc.model || '',
        provider_name: arc.provider_name || '',
        channel: arc.channel || '',
      });
    }
    ids = [...new Set(preselectIds || [])];
    lastCatalogKey = ''; dropdownSig = ''; previewKey = '';
    if (typeof navigateToStage === 'function') navigateToStage(2, 'consistency');
    update();
    changed();
    feedback('已带入存档「' + arc.name + '」的采集配置（共 ' + ids.length + ' 项）');
  }

  function jumpToCompareArchive(archiveId) {
    const arc = findArchive(archiveId);
    if (!arc) return;
    selectLiveTarget({});
    op = 'compare';
    q('#interface-latest').checked = false;
    q('#interface-sync-b-enabled').checked = false;
    q('#interface-profile').value = resolveProfile(arc.profile);
    archiveAVal = arc.id;
    const valid = selectedCatalog().filter(c => arc.case_statuses?.[c.id]?.status === 'valid').map(c => c.id);
    ids = valid;
    lastCatalogKey = ''; dropdownSig = ''; previewKey = '';
    if (typeof navigateToStage === 'function') navigateToStage(2, 'consistency');
    update();
    changed();
    feedback('已选中基准存档「' + arc.name + '」及其覆盖的 ' + valid.length + ' 项用例');
  }

  function jumpToOfflineCompare(archiveId) {
    const arc = findArchive(archiveId);
    selectLiveTarget({});
    op = 'offline_compare';
    if (arc) {
      q('#interface-profile').value = resolveProfile(arc.profile);
      archiveAVal = 'archive:' + arc.id;
      const other = archives.find(a => a.profile === arc.profile && a.id !== arc.id && manager.key(a) === manager.key(arc));
      archiveBVal = other ? ('archive:' + other.id) : '';
    }
    ids = [];
    lastCatalogKey = ''; dropdownSig = ''; previewKey = '';
    if (typeof navigateToStage === 'function') navigateToStage(2, 'consistency');
    update();
    changed();
  }

  // ---- Stage 2 Event Listeners ----
  q('#interface-op-bar').addEventListener('click', e => {
    const btn = e.target.closest('[data-interface-op]');
    if (!btn) return;
    const nextOp = btn.dataset.interfaceOp;
    if (nextOp === op) return;
    op = nextOp;
    lastCatalogKey = ''; dropdownSig = ''; previewKey = '';
    changed();
  });
  q('#interface-manage-archives').addEventListener('click', () => {
    if (typeof navigateToStage === 'function') navigateToStage(6, null, 'interface');
  });

  for (const panel of [q('#interface-panel'), q('#interface-target-b-card'), q('#interface-archive-a-card'), q('#interface-archive-b-card'), q('#interface-record-target-card'), q('#interface-sync-b-box')]) {
    if (!panel) continue;
    panel.addEventListener('change', e => {
      const id = e.target.id;
      if (id === 'interface-filter-protocol') { expandedProtocols.clear(); renderCases(); return; }
      if (e.target.dataset.interfaceCase) {
        const cid = e.target.dataset.interfaceCase;
        ids = e.target.checked ? [...new Set([...ids, cid])] : ids.filter(v => v !== cid);
      }
      if (id === 'interface-target-b') targetId = e.target.value;
      if (id === 'interface-archive-a') { archiveAVal = e.target.value; q('#interface-latest').checked = false; lastCatalogKey = ''; }
      if (id === 'interface-archive-b') { archiveBVal = e.target.value; lastCatalogKey = ''; }
      if (id === 'interface-record-archive') { recordArchiveVal = e.target.value; lastCatalogKey = ''; }
      if (id === 'interface-record-skip') { lastCatalogKey = ''; }
      if (id === 'interface-sync-b-target') syncArchiveVal = e.target.value;
      if (id === 'interface-profile') { dropdownSig = ''; lastCatalogKey = ''; }
      changed();
    });
    panel.addEventListener('input', e => {
      if (['interface-model-b', 'interface-provider-b', 'interface-channel-b', 'interface-timeout', 'interface-record-name', 'interface-record-notes', 'interface-sync-b-name', 'interface-record-standard-model', 'interface-sync-b-standard-model'].includes(e.target.id)) changed();
    });
  }
  q('#interface-search').addEventListener('input', () => { expandedProtocols.clear(); renderCases(); });

  q('#interface-panel').addEventListener('click', e => {
    const optBtn = e.target.closest('[data-option-a]');
    if (optBtn) {
      const act = optBtn.dataset.optionA;
      const arc = activeReferenceArchive();
      if (act === 'trim' && arc) {
        setSelection(ids.filter(id => arc.case_statuses?.[id]?.status === 'valid'));
        feedback('已移除未覆盖/变更项，保留 ' + ids.length + ' 项有效用例');
      } else if (act === 'trim_offline') {
        const arcB = activeOfflineArchiveB();
        if (arc && arcB) setSelection(ids.filter(id => arc.case_statuses?.[id]?.status === 'valid' && arcB.case_statuses?.[id]?.status === 'valid'));
      } else if (act === 'recapture' && arc) {
        const blocking = ids.filter(id => arc.case_statuses?.[id]?.status !== 'valid');
        jumpToCaptureArchive(arc.id, blocking);
      } else if (act === 'refresh_expired' && arc) {
        const exp = ids.filter(id => arc.case_statuses?.[id]?.expired);
        jumpToCaptureArchive(arc.id, exp);
      }
      return;
    }
    const smart = e.target.closest('[data-smart-select]');
    if (smart) {
      const mode = smart.dataset.smartSelect;
      const all = selectedCatalog();
      const arcA = activeReferenceArchive(), arcB = activeOfflineArchiveB();
      let pick = [];
      if (mode === 'covered' && arcA) pick = all.filter(c => arcA.case_statuses?.[c.id]?.status === 'valid').map(c => c.id);
      else if (mode === 'common_both' && arcA && arcB) pick = all.filter(c => arcA.case_statuses?.[c.id]?.status === 'valid' && arcB.case_statuses?.[c.id]?.status === 'valid').map(c => c.id);
      else if (mode === 'missing' && arcA) pick = all.filter(c => !arcA.case_statuses?.[c.id]).map(c => c.id);
      else if (mode === 'refresh' && arcA) pick = all.filter(c => { const s = arcA.case_statuses?.[c.id]; return s && (s.status !== 'valid' || s.expired); }).map(c => c.id);
      else if (mode === 'low_cost') pick = all.filter(c => !c.high_cost).map(c => c.id);
      else if (mode === 'high_cost') pick = all.filter(c => c.high_cost).map(c => c.id);
      setSelection(pick);
      if (mode === 'refresh') q('#interface-record-skip').checked = false;
      feedback('已按规则选中 ' + pick.length + ' 个用例');
      return;
    }
    const toggle = e.target.closest('[data-interface-toggle]');
    if (toggle) {
      const open = toggle.getAttribute('aria-expanded') !== 'true'; expandedProtocols.set(toggle.dataset.interfaceToggle, open);
      toggle.setAttribute('aria-expanded', String(open)); q('#' + toggle.getAttribute('aria-controls')).hidden = !open; return;
    }
    if (e.target.closest('#interface-clear-all')) {
      if (!ids.length) return;
      setSelection([]);
      return;
    }
    const catChip = e.target.closest('[data-interface-cat-toggle]');
    if (catChip) {
      const cat = catChip.dataset.interfaceCatToggle, protocol = catChip.dataset.interfaceScope;
      const rows = visibleCases().filter(c => c.protocol === protocol && quickBucket(c) === cat).map(c => c.id);
      if (!rows.length) return;
      const allSelected = rows.every(id => ids.includes(id));
      setSelection(allSelected ? ids.filter(id => !rows.includes(id)) : [...ids, ...rows]);
      return;
    }
    const button = e.target.closest('[data-interface-selection]'); if (!button) return;
    const mode = button.dataset.interfaceSelection, protocol = button.dataset.interfaceScope;
    const rows = visibleCases().filter(c => c.protocol === protocol && (mode === 'all' || c.group === mode)).map(c => c.id);
    if (!rows.length) return;
    const allSelected = rows.every(id => ids.includes(id));
    withButton(button, allSelected ? '正在取消…' : '正在选中…', async () => {
      setSelection(allSelected ? ids.filter(id => !rows.includes(id)) : [...ids, ...rows]);
    }).catch(showError);
  });

  q('#interface-check').addEventListener('click', () => withButton(q('#interface-check'), '正在检查…', async () => {
    const r = await api('/interface/readiness');
    q('#interface-ready').textContent = (r.ready ? '已就绪' : '未就绪') + ' · Python ' + r.python + ' · httpx ' + r.httpx + '（要求 ' + r.expected_httpx + '） · ' + r.message;
  }).catch(showError));

  // ---- Stage 6 Archive Manager ----
  function renderArchiveCaseTable(arc) {
    const cases = arc.cases || [];
    if (!cases.length) return '<p class="th-note">该存档暂无已采集用例。点击上方“补全”开始采集。</p>';
    const byProto = {};
    for (const c of cases) (byProto[c.protocol] = byProto[c.protocol] || []).push(c);
    return protocolOrder.filter(p => byProto[p]?.length).map(p => {
      const rows = byProto[p].map(c => {
        const stBadge = c.status === 'valid'
          ? ('<span class="th-arc-badge is-valid">有效</span>' + (c.expired ? ' <span class="th-arc-badge is-warn">超30天</span>' : ''))
          : c.status === 'stale' ? '<span class="th-arc-badge is-warn">规则变更</span>'
          : '<span class="th-arc-badge is-warn">不完整</span>';
        const vBadge = c.verdict === 'pass' ? '<span class="th-arc-badge is-valid">通过</span>' : c.verdict === 'fail' ? '<span class="th-arc-badge is-warn">未通过</span>' : '<span class="th-arc-badge is-miss">未知</span>';
        const shortName = c.name.includes('] ') ? c.name.split('] ')[1] : c.name;
        return '<tr><td><strong>' + esc(shortName) + '</strong><div class="th-small">' + esc(c.category || '') + ' · ' + esc([c.source?.provider_name,c.source?.model,c.source?.channel,c.source?.url].filter(Boolean).join(' / ') || '来源未知') + (c.high_cost ? ' · 高消耗' : '') + '</div></td>'
          + '<td>' + vBadge + '</td>'
          + '<td>' + stBadge + '</td>'
          + '<td style="white-space:nowrap">' + esc(shortDate(c.captured_at)) + (c.age_days != null ? ' <span class="th-small">(' + c.age_days + '天)</span>' : '') + '</td>'
          + '<td style="font-variant-numeric:tabular-nums">' + esc(fmtTokens(c.tokens?.total || 0)) + '</td>'
          + '<td><div class="th-task-actions">'
          + '<button type="button" class="th-task-action" data-arc-view-case="' + esc(arc.id) + '" data-case-id="' + esc(c.id) + '">查看证据</button>'
          + '<button type="button" class="th-task-action" data-arc-recapture-case="' + esc(arc.id) + '" data-case-id="' + esc(c.id) + '">重采此项</button>'
          + '<button type="button" class="th-task-action th-task-delete" data-arc-del-case="' + esc(arc.id) + '" data-case-id="' + esc(c.id) + '">删除</button>'
          + '</div></td></tr>';
      }).join('');
      return '<div style="margin-top:10px"><strong style="font-size:13px">' + esc(meta?.protocols?.[p] || p) + '（' + byProto[p].length + ' 项）</strong>'
        + '<div class="th-table-wrap"><table class="th-arc-case-table"><thead><tr><th>用例</th><th>单侧检查</th><th>存档状态</th><th>采集日期</th><th>消耗 Token</th><th>操作</th></tr></thead><tbody>' + rows + '</tbody></table></div></div>';
    }).join('');
  }

  const manager = window.TVVArchiveManager({root, esc, shortDate, protocolOrder, fmtTokens});
  function renderArchiveManager(focusId) {
    manager.render(archives, meta?.protocols || {}, focusId);
  }

  function confirmPlan(plan) {
    const mixed = plan.conflicts.length ? '\n来源不一致（' + plan.conflicts.join('、') + '），确认混合来源？' : '';
    const summary = '新增 ' + plan.added + '，覆盖 ' + plan.overwritten + '，跳过 ' + plan.skipped + '，无效 ' + plan.invalid_skipped;
    const errors = plan.rejected.slice(0,5).map(r => '\n' + r.id + ' · ' + r.reason).join('');
    if (!plan.merged) throw new Error('没有可写入的证据。' + summary + errors);
    return confirm(summary + errors + mixed + '\n确认写入存档？');
  }

  function showArchiveDialog(html) {
    const dlg = q('#web-bl-interface-dialog');
    if (!dlg) return;
    dlg.hidden = false;
    dlg.innerHTML = '<section class="th-panel" style="margin-bottom:14px">' + html + '</section>';
    dlg.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  }
  function closeArchiveDialog() {
    const dlg = q('#web-bl-interface-dialog');
    if (dlg) { dlg.hidden = true; dlg.innerHTML = ''; }
  }

  const arcPanel = q('#web-bl-interface-panel');
  if (arcPanel) {
    arcPanel.addEventListener('change', e => {
      if (e.target.id === 'web-arc-model') {
        closeArchiveDialog();
        renderArchiveManager();
      }
      if (e.target.id === 'arc-official') {
        manager.showSelection();
      }
    });

    async function toggleDetails(button) {
      const id = button.dataset.arcExpand;
      const row = document.getElementById(button.getAttribute('aria-controls'));
      row.hidden = !row.hidden;
      button.setAttribute('aria-expanded', String(!row.hidden));
      button.textContent = row.hidden ? '查看' : '收起';
      if (row.hidden) return;
      const box = row.querySelector('[data-arc-cases]');
      box.innerHTML = '<p class="th-note">正在加载用例明细…</p>';
      try {
        const detail = archiveDetailsCache.get(id) || await api('/interface/archives/' + encodeURIComponent(id));
        if (!row.isConnected) return;
        archiveDetailsCache.set(id, detail);
        box.innerHTML = renderArchiveCaseTable(detail);
      } catch (err) { box.innerHTML = '<p class="th-note">加载失败：' + esc(err.message) + '</p>'; }
    }

    arcPanel.addEventListener('click', async e => {
      const b = e.target.closest('button'); if (!b || b.disabled) return;
      try {
        if (b.id === 'web-arc-retry') { await loadArchives(); return; }
        if (b.id === 'web-arc-new-record') {
          op = 'record'; recordArchiveVal = '__new__'; lastCatalogKey = ''; dropdownSig = ''; previewKey = '';
          ids = [];
          for (const field of ['name', 'notes', 'tag', 'standard-model']) q('#interface-record-' + field).value = '';
          q('#interface-record-skip').checked = true;
          const model = manager.selectedModel();
          const group = archives.filter(a => manager.key(a) === model.toLowerCase());
          const profiles = new Set(group.map(a => a.profile));
          if (profiles.size === 1) q('#interface-profile').value = resolveProfile(group[0].profile);
          // A grouping alias can differ from every model the endpoints accept.
          const actual = group.some(a => a.model === model) ? model : '';
          selectLiveTarget({object_id:'', model:actual, provider_name:'', channel:''});
          navigateToStage(2, 'consistency');
          update(); changed(); return;
        }
        if (b.dataset.arcExpand) { await toggleDetails(b); return; }
        if (b.dataset.arcRefresh) {
          const arc = findArchive(b.dataset.arcRefresh);
          if (arc) jumpToCaptureArchive(arc.id, Object.keys(arc.case_statuses));
          return;
        }
        if (b.dataset.arcAgainst) {
          const vendor = findArchive(b.dataset.arcAgainst);
          if (vendor) {
            showArchiveDialog(manager.comparison(archives, vendor));
            manager.showSelection();
          }
          return;
        }
        if (b.dataset.arcRunOfficial) {
          const vendor = findArchive(b.dataset.arcRunOfficial);
          const id = q('#arc-official').value;
          const pair = manager.officialChoices(archives, vendor).find(item => item.archive.id === id);
          if (!pair) throw new Error('请重新选择可用的原厂存档');
          await withButton(b, '生成中…', async () => {
            const task = await api('/interface/offline-compare', 'POST', {
              official_pair:true,
              source_a:{type:'archive', id, expected_updated:pair.archive.updated},
              source_b:{type:'archive', id:vendor.id, expected_updated:vendor.updated},
            });
            closeArchiveDialog();
            await onTaskCreated(task);
            feedback('已完成原厂离线对比，0 次模型请求');
          });
          return;
        }
        if (b.id === 'web-arc-dlg-close') { closeArchiveDialog(); return; }

        if (b.dataset.arcVersions) {
          const id = b.dataset.arcVersions;
          const versions = await api('/interface/archives/' + encodeURIComponent(id) + '/versions');
          const name = esc(findArchive(id)?.name || '');
          if (!b.isConnected) return;
          showArchiveDialog(`<h3>版本历史 · ${name}</h3><p class="th-note">以下为变更前保存的证据。恢复只影响「${name}」，当前内容会自动备份。</p>`
            + (versions.filter(v => v.count).map(v =>
              '<div class="arc-version"><strong>' + esc(displayDate(v.created)) + ' · ' + esc(v.action) + ' · ' + v.count + ' 项</strong>'
              + '<details><summary>变更用例（' + v.changed.length + '）</summary>' + esc(v.changed.join('、')) + '</details><div class="arc-tools">'
              + [['restore','恢复此版本'],['clone','另存'],['delete','删除版本']].map(([action,label]) =>
                `<button type="button" class="th-task-action" data-arc-version="${esc(id)}" data-version="${esc(v.id)}" data-created="${esc(displayDate(v.created))}" data-action="${action}">${label}</button>`).join('')
              + '</div></div>').join('') || '<p class="th-empty">还没有可恢复的历史版本。</p>')
            + '<button type="button" class="th-link-button" id="web-arc-dlg-close">关闭</button>');
          return;
        }
        if (b.dataset.arcVersion) {
          const action = b.dataset.action;
          const name = action === 'clone' ? prompt('请填写新存档名称')?.trim() : undefined;
          if (action === 'clone' ? !name : !confirm(action === 'restore' ? `将「${findArchive(b.dataset.arcVersion)?.name}」恢复到 ${b.dataset.created} 保存的版本？当前内容会自动备份。` : '永久删除这个历史版本？')) return;
          await api('/interface/archives/' + encodeURIComponent(b.dataset.arcVersion) + '/versions/' + encodeURIComponent(b.dataset.version), 'POST', {action,name});
          closeArchiveDialog(); await loadArchives(b.dataset.arcVersion); feedback('版本操作已完成'); return;
        }
        if (b.dataset.arcUseCompare) { jumpToCompareArchive(b.dataset.arcUseCompare); return; }
        if (b.dataset.arcOffline) { jumpToOfflineCompare(b.dataset.arcOffline); return; }
        if (b.dataset.arcFillGaps) {
          const arc = findArchive(b.dataset.arcFillGaps); if (!arc) return;
          const all = meta?.catalogs?.[arc.profile] || [];
          const gaps = all.filter(c => { const s = arc.case_statuses?.[c.id]; return !s || s.status !== 'valid' || s.expired; }).map(c => c.id);
          if (!gaps.length) { feedback('该存档已完整覆盖本套件全部用例且均在有效期内'); return; }
          jumpToCaptureArchive(arc.id, gaps); return;
        }
        if (b.dataset.arcEdit) {
          const arc = findArchive(b.dataset.arcEdit); if (!arc) return;
          showArchiveDialog(`<h3>编辑接口存档</h3>
            <p class="th-note">实际请求模型为 ${esc(arc.model || '未知')}。修改归类不会改写请求和响应。${arc.mixed ? '混合来源会保留在待确认列表。' : ''}</p>
            <div class="th-fields th-space">
              <label class="th-field">存档名称<input id="arc-edit-name" type="text" maxlength="120" value="${esc(arc.name)}"></label>
              <label class="th-field">标准模型（可选）<input id="arc-edit-standard-model" list="web-arc-model-options" maxlength="300" placeholder="留空使用实际请求模型" value="${esc(arc.standard_model || '')}"></label>
              <label class="th-field">存档来源<select id="arc-edit-kind" ${arc.mixed ? 'disabled' : ''}>
                <option value="">待确认来源</option><option value="official">原厂 API</option><option value="vendor">供应商实测</option>
              </select></label>
              <label class="th-field th-wide">备注<input id="arc-edit-notes" maxlength="500" value="${esc(arc.notes || '')}"></label>
            </div><div class="th-save-row"><button type="button" class="th-save-button" data-arc-edit-save="${esc(arc.id)}">保存修改</button>
            <button type="button" class="th-link-button" id="web-arc-dlg-close">取消</button></div>`);
          q('#arc-edit-kind').value = arc.source_kind || '';
          return;
        }
        if (b.dataset.arcEditSave) {
          await withButton(b, '保存中…', async () => {
            await api('/interface/archives/' + encodeURIComponent(b.dataset.arcEditSave), 'PATCH', {
              name: q('#arc-edit-name').value.trim(), source_kind: q('#arc-edit-kind').value,
              standard_model: q('#arc-edit-standard-model').value.trim(), notes: q('#arc-edit-notes').value.trim(),
            });
            closeArchiveDialog(); await loadArchives(b.dataset.arcEditSave); feedback('接口存档已更新');
          }); return;
        }
        if (b.dataset.arcClone) {
          const arc = findArchive(b.dataset.arcClone); if (!arc) return;
          const today = new Date().toISOString().slice(0, 10);
          showArchiveDialog('<h3>另存为版本快照</h3><p class="th-note">完整克隆当前存档的所有用例证据，方便后续升级后与历史快照做 0 Token 离线回归对比。</p><div class="th-fields th-space">'
            + '<label class="th-field">快照名称<input id="arc-clone-name" type="text" value="' + esc(arc.name + '（快照 ' + today + '）') + '"></label>'
            + '</div><div class="th-save-row"><button type="button" class="th-save-button" data-arc-clone-save="' + esc(arc.id) + '">确认克隆</button><button type="button" class="th-link-button" id="web-arc-dlg-close">取消</button></div>');
          return;
        }
        if (b.dataset.arcCloneSave) {
          await withButton(b, '克隆中…', async () => {
            await api('/interface/archives/' + encodeURIComponent(b.dataset.arcCloneSave) + '/clone', 'POST', {
              name: q('#arc-clone-name').value.trim(), tag: 'snapshot',
            });
            closeArchiveDialog(); await loadArchives(); feedback('已创建版本快照');
          }); return;
        }
        if (b.dataset.arcDelete) {
          const arc = findArchive(b.dataset.arcDelete); if (!arc) return;
          if (!confirm('确定删除接口存档「' + arc.name + '」及其全部用例证据？已生成的历史对比报告不受影响。')) return;
          await withButton(b, '删除中…', async () => {
            await api('/interface/archives/' + encodeURIComponent(arc.id), 'DELETE');
            await loadArchives(); feedback('接口存档已删除');
          }); return;
        }
        if (b.dataset.arcDelCase) {
          const arcId = b.dataset.arcDelCase, cid = b.dataset.caseId;
          if (!confirm('确定从存档中删除用例 ' + cid + '？删后可随时补采。')) return;
          await withButton(b, '删除中…', async () => {
            await api('/interface/archives/' + encodeURIComponent(arcId) + '/cases/' + encodeURIComponent(cid), 'DELETE');
            await loadArchives(); feedback('已删除该用例存档');
          }); return;
        }
        if (b.dataset.arcRecaptureCase) {
          const arcId = b.dataset.arcRecaptureCase, cid = b.dataset.caseId;
          if (!confirm(`重新采集「${findArchive(arcId)?.name}」的用例 ${cid}？将向模型发送请求，采集成功后更新存档。`)) return;
          await withButton(b, '启动重采…', async () => {
            const task = await api('/interface/archives/' + encodeURIComponent(arcId) + '/recapture-case', 'POST', {case_id: cid});
            feedback('已创建单条重采任务 #' + task.id.slice(0, 8) + '，完成后自动更新存档');
            if (typeof onTaskCreated === 'function') await onTaskCreated(task);
          }); return;
        }
        if (b.dataset.arcViewCase) {
          const arcId = b.dataset.arcViewCase, cid = b.dataset.caseId;
          await withButton(b, '加载中…', async () => {
            const c = await api('/interface/archives/' + encodeURIComponent(arcId) + '/cases/' + encodeURIComponent(cid));
            const taskId = c.source?.task_id;
            const origin = [c.source?.provider_name, c.source?.model, c.source?.channel,
              taskId && '来源任务 #' + taskId.slice(0, 8), c.source?.side && c.source.side.toUpperCase() + ' 侧'
            ].filter(Boolean).join(' · ');
            const report = taskId && getTasks().some(t => t.id === taskId)
              ? ` <button type="button" class="th-task-action" data-view-task="${esc(taskId)}">查看来源任务</button>` : '';
            const stepsHtml = (c.evidence || []).map((ev, i) => '<details style="margin-top:8px"' + (i === 0 ? ' open' : '') + '><summary>步骤 ' + (i + 1) + ' · HTTP ' + esc(ev.status ?? '无响应') + (ev.elapsed_ms != null ? ' · ' + ev.elapsed_ms + ' ms' : '') + '</summary>'
              + '<p class="th-small" style="margin:6px 0 4px">请求体</p><pre class="th-evidence-pre">' + esc(JSON.stringify(ev.request || {}, null, 2).slice(0, 12000)) + '</pre>'
              + '<p class="th-small" style="margin:6px 0 4px">响应</p><pre class="th-evidence-pre">' + esc((ev.stream ? (ev.raw || '') : JSON.stringify(ev.observed?.native || ev.raw || '', null, 2)).slice(0, 12000)) + '</pre></details>').join('');
            if (!b.isConnected) return;
            showArchiveDialog('<div style="display:flex;justify-content:space-between;align-items:center;gap:8px"><h3>' + esc(c.name || cid) + ' · 原始存档证据</h3><button type="button" class="th-link-button" id="web-arc-dlg-close">关闭</button></div>'
              + `<p class="th-note">${esc(origin)}${report}</p>`
              + '<p class="th-note">采集于 ' + esc(displayDate(c.captured_at)) + ' · 结论：' + esc(c.reason || c.verdict) + ' · 消耗 Token：' + esc(fmtTokens(c.tokens?.total || 0)) + '</p>' + stepsHtml);
          }); return;
        }
      } catch (err) { showError(err); }
    });
  }

  // ---- Stage 4 Task Detail: Save to Interface Archive (Selective Cases + Explicit New vs Merge/Overwrite Rules) ----
  const tsState = {
    taskId: '',
    side: 'a',
    writeMode: 'new', // 'new' | 'merge'
    targetArchiveId: '',
    mergeMode: 'only_missing', // 'only_missing' | 'safe_overwrite' | 'keep_newer'
    name: '',
    sourceKind: '',
    standardModel: '',
    notes: '',
    search: '',
    selectedIds: new Set(),
  };

  function getFullTaskById(tid) {
    const cur = typeof getCurrentTask === 'function' ? getCurrentTask() : null;
    if (cur && cur.id === tid) return cur;
    const tList = typeof getTasks === 'function' ? getTasks() : [];
    return tList.find(x => x.id === tid) || null;
  }

  function taskSideIdentity(task, side) {
    const opts = task.spec?.options || {};
    const top = opts.operation || 'direct';
    const isPair = top === 'direct' || top === 'offline_compare';
    const isRef = top === 'compare' && side === 'a';
    const isTargetB = isPair && side === 'b';
    const live = isTargetB ? task.spec?.target_b : task.spec;
    const object = isTargetB ? task.target_b : task.object;
    const saved = isRef ? (task.interface_results?.reference || task.reference_identity)
      : isPair ? task.interface_results?.targets?.[side] : null;
    const provider = saved?.provider_name || (isRef ? '' : isTargetB ? live?.provider_name : opts['provider-name']);
    const fallback = saved?.archive_name || saved?.object_name || saved?.name || (isRef ? '基准 A' : object?.name);
    // A/B are comparison roles. Only explicit metadata from this side can classify its source.
    const prefix = top === 'record' ? 'archive'
      : (top === 'direct' || top === 'compare') && side === 'b' ? 'sync-archive' : '';
    const source = saved?.source_kind || (prefix && opts[prefix + '-source-kind']);
    return {
      provider: provider && provider !== 'unknown' ? provider : fallback || '平台 ' + side.toUpperCase(),
      model: saved?.model || (!isRef && live?.model) || '',
      channel: saved?.channel || (!isRef && (isTargetB ? live?.channel : opts.channel)) || '',
      sourceKind: !saved?.mixed && ['official', 'vendor'].includes(source) ? source : '',
      standardModel: saved?.standard_model || (prefix && opts[prefix + '-standard-model']) || '',
    };
  }

  function defaultArchiveNameForTaskSide(task, side) {
    const {provider, model, channel} = taskSideIdentity(task, side);
    return [provider, model ? (model + (channel ? '-' + channel : '')) : ''].filter(Boolean).join(' · ');
  }

  function extractTaskSideCaseSummaries(task, side) {
    const top = task.spec?.options?.operation || 'direct';
    const rawCases = task.interface_results?.cases || [];
    const fallbackTs = task.finished || task.interface_results?.created || task.created || '';
    return rawCases.map(c => {
      const proto = c.protocol || (c.id.includes('__') ? c.id.split('__')[0] : 'openai');
      const shortName = c.name?.includes('] ') ? c.name.split('] ').slice(1).join('] ') : (c.name || c.id);
      let sideObj = c;
      if (top === 'direct' || top === 'offline_compare') {
        sideObj = side === 'b' ? (c.platform_b || {}) : (c.platform_a || {});
      } else if (top === 'compare' && side === 'a') {
        sideObj = task.interface_results?.reference_cases?.[c.id] || {};
      }
      const complete = Boolean(sideObj.evidence_complete ?? sideObj.reference_usable);
      const verdict = sideObj.verdict || 'unknown';
      const capturedAt = sideObj.captured_at || (top === 'compare' && side === 'a' ? '' : fallbackTs);
      return {id: c.id, name: shortName, fullName: c.name || c.id, protocol: proto, category: c.category || '', complete, verdict, capturedAt};
    });
  }

  function initTaskSaveState(task, side = task.spec?.options?.operation === 'compare' ? 'b' : 'a') {
    const identity = taskSideIdentity(task, side);
    tsState.taskId = task.id;
    tsState.side = side;
    tsState.writeMode = 'new';
    tsState.targetArchiveId = '';
    tsState.mergeMode = 'only_missing';
    tsState.name = [...defaultArchiveNameForTaskSide(task, side)].slice(0, 120).join('');
    tsState.sourceKind = identity.sourceKind;
    tsState.standardModel = identity.standardModel;
    tsState.notes = '';
    tsState.search = '';
    const items = extractTaskSideCaseSummaries(task, side);
    tsState.selectedIds = new Set(items.filter(x => x.complete).map(x => x.id));
  }

  function previewCaseAction(caseItem, targetArc) {
    if (!caseItem.complete) return {kind: 'disabled', label: '不完整不可存', cls: 'is-miss'};
    if (tsState.writeMode === 'new') return {kind: 'add', label: '+ 将存入', cls: 'is-valid'};
    if (!targetArc) return {kind: 'pending', label: '待选目标', cls: 'is-miss'};
    const ex = targetArc.case_statuses?.[caseItem.id];
    if (!ex) return {kind: 'add', label: '+ 新增', cls: 'is-valid'};
    if (ex.status !== 'valid') return {kind: 'overwrite', label: '↻ 修复更新', cls: 'is-valid'};
    if (tsState.mergeMode === 'only_missing') return {kind: 'skip', label: '↷ 已有将跳过', cls: 'is-miss'};
    if (tsState.mergeMode === 'keep_newer') {
      const oldTs = ex.captured_at || '';
      const newTs = caseItem.capturedAt || '';
      if (oldTs && newTs && Date.parse(oldTs) >= Date.parse(newTs)) return {kind: 'skip', label: '↷ 存档较新跳过', cls: 'is-miss'};
      return {kind: 'overwrite', label: '↻ 较新将覆盖', cls: 'is-warn'};
    }
    return {kind: 'overwrite', label: '↻ 将覆盖', cls: 'is-warn'};
  }

  function renderTaskSavePanel(task) {
    if (taskSaveOpenFor !== task.id) return '';
    if (tsState.taskId !== task.id) initTaskSaveState(task);
    const top = task.spec?.options?.operation || 'direct';
    const prof = task.spec?.options?.profile || defaultProfile();
    const sameProf = archives.filter(a => a.profile === prof);
    if (!sameProf.some(a => a.id === tsState.targetArchiveId)) tsState.targetArchiveId = '';
    const targetArc = tsState.writeMode === 'merge' ? sameProf.find(a => a.id === tsState.targetArchiveId) || null : null;
    const needsTarget = tsState.writeMode === 'merge' && !targetArc;
    const needsSource = tsState.writeMode === 'new' && !tsState.sourceKind;
    const requestModel = taskSideIdentity(task, tsState.side).model;
    const sideRoles = top === 'record' ? [['a', '采集平台']]
      : top === 'compare' ? [['b', '待测平台 B'], ['a', '基准 A（引用快照）']]
      : [['a', '平台 A'], ['b', '平台 B']];
    const sideOpts = sideRoles.map(([side, label]) =>
      '<option value="' + side + '"' + (tsState.side === side ? ' selected' : '') + '>'
      + label + ' · ' + esc(defaultArchiveNameForTaskSide(task, side)) + '</option>');

    const items = extractTaskSideCaseSummaries(task, tsState.side);
    const validItems = items.filter(x => x.complete);
    const protoShort = {openai: 'Chat', anthropic: 'Messages', responses: 'Responses'};

    let countAdd = 0, countOverwrite = 0, countSkip = 0;
    for (const it of validItems) {
      if (!tsState.selectedIds.has(it.id)) continue;
      const act = previewCaseAction(it, targetArc);
      if (act.kind === 'add') countAdd++;
      else if (act.kind === 'overwrite') countOverwrite++;
      else if (act.kind === 'skip') countSkip++;
    }
    const selectedValidCount = validItems.filter(it => tsState.selectedIds.has(it.id)).length;
    const effectiveWriteCount = countAdd + countOverwrite;

    const searchQ = tsState.search.trim().toLowerCase();
    const shownItems = searchQ
      ? items.filter(it => [it.name, it.id, it.category, protoShort[it.protocol] || it.protocol].join(' ').toLowerCase().includes(searchQ))
      : items;

    const ruleText = tsState.writeMode === 'new'
      ? '请按所选平台的实际来源归档。标准模型用于合并展示不同别名，保留请求模型' + (requestModel ? '「' + esc(requestModel) + '」' : '') + '。'
      : needsTarget ? '请选择与本次实测的模型、供应商和渠道一致的存档。写入后保留目标存档的标准模型和来源。'
      : tsState.mergeMode === 'only_missing'
        ? '<strong>当前规则（仅补缺失项 · 不覆盖）：</strong>只把目标存档「' + esc(targetArc?.name || '') + '」中尚未有效覆盖（缺失 / 规则变更 / 不完整）的勾选用例补录进去，已有有效记录保持不变。'
        : tsState.mergeMode === 'safe_overwrite'
          ? '<strong>当前规则（覆盖同名用例 · 安全覆写）：</strong>用本次勾选的有效记录直接覆盖目标存档「' + esc(targetArc?.name || '') + '」中的同名用例，缺失项一并新增；异常不完整记录绝不刷脏旧存档。'
          : '<strong>当前规则（仅当本次更新时才覆盖）：</strong>逐条对比采集时间，本次记录更新才覆盖，否则跳过并保留目标存档里的较新记录。';

    const caseListHtml = shownItems.length
      ? shownItems.map(it => {
          const checked = it.complete && tsState.selectedIds.has(it.id);
          const act = previewCaseAction(it, targetArc);
          const vTag = !it.complete
            ? '<span class="th-arc-badge is-miss">证据不完整</span>'
            : it.verdict === 'pass' ? '<span class="th-arc-badge is-valid">单侧通过</span>'
            : it.verdict === 'fail' ? '<span class="th-arc-badge is-warn">单侧未通过</span>'
            : '<span class="th-arc-badge is-miss">未知</span>';
          const actTag = (checked || !it.complete) ? '<span class="th-arc-badge ' + act.cls + '">' + esc(act.label) + '</span>' : '';
          return '<label class="th-ts-case-item' + (it.complete ? '' : ' is-disabled') + '">'
            + '<input type="checkbox" data-ts-case="' + esc(it.id) + '"' + (checked ? ' checked' : '') + (it.complete ? '' : ' disabled') + '>'
            + '<span style="min-width:0;flex:1"><div style="font-weight:500;line-height:1.4">' + esc(it.name) + '</div>'
            + '<div class="th-case-tags"><span class="th-arc-badge is-miss">' + esc(protoShort[it.protocol] || it.protocol) + '</span>' + vTag + actTag + '</div></span></label>';
        }).join('')
      : '<p class="th-note" style="grid-column:1/-1;margin:4px">没有匹配的用例。</p>';

    const summaryText = selectedValidCount === 0
      ? '请至少勾选 1 个有效用例。'
      : needsSource ? '请选择存档来源（原厂 API 或供应商实测）。'
      : needsTarget ? '请选择目标存档。'
      : tsState.writeMode === 'new'
        ? ('将新建独立存档并写入 <strong>' + countAdd + '</strong> 项用例（共 ' + validItems.length + ' 项可存）。')
        : ('已勾选 ' + selectedValidCount + ' 项 → 预计 <strong>新增 ' + countAdd + ' 项</strong>、<strong>覆盖 ' + countOverwrite + ' 项</strong>、跳过 ' + countSkip + ' 项' + (effectiveWriteCount === 0 ? '（当前所选均会被跳过，可改选用例或切换为“覆盖同名用例”）' : '。'));

    const submitLabel = needsTarget ? '确认写入' : tsState.writeMode === 'new'
      ? ('新建存档并写入（' + countAdd + ' 项）')
      : ('确认写入（新增 ' + countAdd + ' / 覆盖 ' + countOverwrite + '）');

    return '<section class="th-panel" id="task-save-archive-panel" style="margin:10px 0;border-color:var(--th-accent)">'
      + '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap"><h3 style="margin:0">将本次任务结果存入接口存档</h3><span class="th-small">套件：' + esc(meta?.profiles?.[prof]?.name || prof) + ' · 可存 ' + validItems.length + ' / ' + items.length + ' 项</span></div>'
      + '<div class="th-fields th-space">'
      + '<label class="th-field">1. 提取哪一侧<select id="ts-arc-side">' + sideOpts.join('') + '</select></label>'
      + '<div class="th-field"><span>2. 写入方式</span><div class="th-op-tabs" style="margin:0">'
      + '<button type="button" data-ts-write-mode="new" aria-pressed="' + String(tsState.writeMode === 'new') + '">新建独立存档</button>'
      + '<button type="button" data-ts-write-mode="merge" aria-pressed="' + String(tsState.writeMode === 'merge') + '"' + (sameProf.length ? '' : ' disabled title="当前套件下暂无已有存档"') + '>合并 / 覆盖到已有存档' + (sameProf.length ? '（' + sameProf.length + '）' : '（无）') + '</button>'
      + '</div></div>'
      + '</div>'
      + '<div class="th-ts-rule-box">' + ruleText + '</div>'
      + (tsState.writeMode === 'new'
          ? '<div class="th-fields th-space">'
            + '<label class="th-field">新存档名称（重名会提示，不覆盖已有存档）<input id="ts-arc-name" type="text" maxlength="120" value="' + esc(tsState.name) + '" placeholder="如智谱原厂 · GLM-5.4"></label>'
            + '<label class="th-field">存档来源<select id="ts-arc-tag"><option value="">请选择来源</option><option value="official"' + (tsState.sourceKind === 'official' ? ' selected' : '') + '>原厂 API</option><option value="vendor"' + (tsState.sourceKind === 'vendor' ? ' selected' : '') + '>供应商实测</option></select></label>'
            + '<label class="th-field">标准模型（可选）<input id="ts-arc-standard-model" type="text" list="web-arc-model-options" maxlength="300" value="' + esc(tsState.standardModel) + '" placeholder="留空使用' + esc(requestModel || '实际请求模型') + '" autocomplete="off"></label>'
            + '<label class="th-field">备注（可选）<input id="ts-arc-notes" type="text" maxlength="500" value="' + esc(tsState.notes) + '" placeholder="如：来自 #' + esc(task.id.slice(0, 8)) + ' 实测"></label>'
            + '</div>'
          : '<div class="th-fields th-space">'
            + '<label class="th-field">目标存档<select id="ts-arc-target"><option value="">请选择目标存档</option>'
            + sameProf.map(a => '<option value="' + esc(a.id) + '"' + (a.id === tsState.targetArchiveId ? ' selected' : '') + '>' + esc(configArchiveLabel(a) + ' · ' + configArchiveDetail(a)) + '</option>').join('') + '</select></label>'
            + '<label class="th-field">同名用例处理规则<select id="ts-arc-mode">'
            + '<option value="only_missing"' + (tsState.mergeMode === 'only_missing' ? ' selected' : '') + '>仅补缺失项（不覆盖目标已有有效用例）</option>'
            + '<option value="safe_overwrite"' + (tsState.mergeMode === 'safe_overwrite' ? ' selected' : '') + '>覆盖同名用例（安全覆写，缺失项一并新增）</option>'
            + '<option value="keep_newer"' + (tsState.mergeMode === 'keep_newer' ? ' selected' : '') + '>仅当本次更新时才覆盖（按采集时间）</option>'
            + '</select></label>'
            + '</div>')
      + '<div class="th-space">'
      + '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">'
      + '<strong style="font-size:13px">3. 勾选要存入的用例（已选 ' + selectedValidCount + ' / ' + validItems.length + '）</strong>'
      + '<input id="ts-arc-search" type="search" value="' + esc(tsState.search) + '" placeholder="筛选用例…" style="max-width:220px;padding:5px 9px;font-size:12px">'
      + '</div>'
      + '<div class="th-interface-cat-bar" style="margin:8px 0 0;padding-bottom:8px">'
      + '<span class="th-interface-cat-label">快捷勾选：</span>'
      + '<button type="button" class="th-cat-chip" data-ts-quick="all">全选有效项 (' + validItems.length + ')</button>'
      + '<button type="button" class="th-cat-chip" data-ts-quick="pass">只选单侧通过项 (' + validItems.filter(x => x.verdict === 'pass').length + ')</button>'
      + (targetArc ? '<button type="button" class="th-cat-chip" data-ts-quick="missing">只选目标存档缺失/需修项 (' + validItems.filter(x => { const s = targetArc.case_statuses?.[x.id]; return !s || s.status !== 'valid'; }).length + ')</button>' : '')
      + '<button type="button" class="th-cat-chip" data-ts-quick="none">清空勾选</button>'
      + '</div>'
      + '<div class="th-ts-case-list">' + caseListHtml + '</div>'
      + '</div>'
      + '<div class="th-save-row" style="justify-content:space-between;align-items:center">'
      + '<span class="th-small" style="color:var(--th-text)">' + summaryText + '</span>'
      + '<div style="display:flex;gap:8px;flex-wrap:wrap">'
      + '<button type="button" class="th-save-button" data-task-arc-submit="' + esc(task.id) + '"' + (effectiveWriteCount === 0 || needsSource || needsTarget ? ' disabled' : '') + '>' + esc(submitLabel) + '</button>'
      + '<button type="button" class="th-link-button" data-task-arc-cancel>取消</button>'
      + '</div></div></section>';
  }

  function refreshTaskSaveHost(tid, restoreFocusId = null) {
    const host = q('#task-save-archive-host');
    const t = getFullTaskById(tid);
    if (!host || !t) return;
    host.innerHTML = renderTaskSavePanel(t);
    if (restoreFocusId) {
      const el = q('#' + restoreFocusId);
      if (el) { el.focus(); if (el.setSelectionRange && typeof el.value === 'string') el.setSelectionRange(el.value.length, el.value.length); }
    }
  }

  root.addEventListener('change', e => {
    const el = e.target;
    if (!el.closest('#task-save-archive-panel')) return;
    const t = getFullTaskById(taskSaveOpenFor);
    if (!t) return;
    if (el.id === 'ts-arc-side') {
      initTaskSaveState(t, el.value);
      refreshTaskSaveHost(t.id);
    } else if (el.id === 'ts-arc-target') {
      tsState.targetArchiveId = el.value;
      refreshTaskSaveHost(t.id);
    } else if (el.id === 'ts-arc-mode') {
      tsState.mergeMode = el.value;
      refreshTaskSaveHost(t.id);
    } else if (el.id === 'ts-arc-tag') {
      tsState.sourceKind = el.value;
      refreshTaskSaveHost(t.id);
    } else if (el.dataset.tsCase) {
      const cid = el.dataset.tsCase;
      if (el.checked) tsState.selectedIds.add(cid); else tsState.selectedIds.delete(cid);
      refreshTaskSaveHost(t.id);
    }
  });

  root.addEventListener('input', e => {
    const el = e.target;
    if (!el.closest('#task-save-archive-panel')) return;
    if (el.id === 'ts-arc-name') { tsState.name = el.value; return; }
    if (el.id === 'ts-arc-standard-model') { tsState.standardModel = el.value; return; }
    if (el.id === 'ts-arc-notes') { tsState.notes = el.value; return; }
    if (el.id === 'ts-arc-search') {
      tsState.search = el.value;
      refreshTaskSaveHost(taskSaveOpenFor, 'ts-arc-search');
    }
  });

  root.addEventListener('click', async e => {
    const openBtn = e.target.closest('[data-task-save-archive]');
    if (openBtn) {
      const tid = openBtn.dataset.taskSaveArchive;
      if (taskSaveOpenFor === tid) {
        taskSaveOpenFor = '';
        const host = q('#task-save-archive-host'); if (host) host.innerHTML = '';
        return;
      }
      try { openTaskSave(getFullTaskById(tid)); } catch (err) { showError(err); }
      return;
    }
    const modeBtn = e.target.closest('[data-ts-write-mode]');
    if (modeBtn && !modeBtn.disabled) {
      tsState.writeMode = modeBtn.dataset.tsWriteMode;
      refreshTaskSaveHost(taskSaveOpenFor);
      return;
    }
    const qBtn = e.target.closest('[data-ts-quick]');
    if (qBtn) {
      const t = getFullTaskById(taskSaveOpenFor);
      if (!t) return;
      const items = extractTaskSideCaseSummaries(t, tsState.side).filter(x => x.complete);
      const act = qBtn.dataset.tsQuick;
      if (act === 'all') tsState.selectedIds = new Set(items.map(x => x.id));
      else if (act === 'pass') tsState.selectedIds = new Set(items.filter(x => x.verdict === 'pass').map(x => x.id));
      else if (act === 'missing') {
        const arc = findArchive(tsState.targetArchiveId);
        tsState.selectedIds = new Set(items.filter(x => { const s = arc?.case_statuses?.[x.id]; return !s || s.status !== 'valid'; }).map(x => x.id));
      } else if (act === 'none') tsState.selectedIds = new Set();
      refreshTaskSaveHost(t.id);
      return;
    }
    if (e.target.closest('[data-task-arc-cancel]')) {
      taskSaveOpenFor = '';
      const host = q('#task-save-archive-host'); if (host) host.innerHTML = '';
      return;
    }
    const subBtn = e.target.closest('[data-task-arc-submit]');
    if (subBtn) {
      const tid = subBtn.dataset.taskArcSubmit;
      await withButton(subBtn, '存入中…', async () => {
        const chosenIds = [...tsState.selectedIds];
        if (!chosenIds.length) throw new Error('请至少勾选 1 个测试用例');
        if (tsState.writeMode === 'new' && !tsState.sourceKind) throw new Error('请选择存档来源');
        if (tsState.writeMode === 'merge' && !tsState.targetArchiveId) throw new Error('请选择目标存档');
        const body = {
          task_id: tid,
          side: tsState.side,
          case_ids: chosenIds,
          ...(tsState.writeMode === 'merge'
            ? {archive_id: tsState.targetArchiveId, merge_mode: tsState.mergeMode}
            : {
                name: tsState.name.trim() || null, notes: tsState.notes.trim(), merge_mode: 'safe_overwrite',
                source_kind: tsState.sourceKind, standard_model: tsState.standardModel.trim(),
                tag: legacyArchiveTag(tsState.sourceKind),
              }),
        };
        const plan = await api('/interface/archives/from-task', 'POST', {...body,preview:true});
        if (!confirmPlan(plan)) return;
        const res = await api('/interface/archives/from-task', 'POST', {...body,expected_updated:plan.updated,allow_mixed:!!plan.conflicts.length});
        taskSaveOpenFor = '';
        const host = q('#task-save-archive-host'); if (host) host.innerHTML = '';
        await loadArchives(res.archive.id);
        const parts = [];
        if (res.added) parts.push('新增 ' + res.added + ' 项');
        if (res.overwritten) parts.push('覆盖 ' + res.overwritten + ' 项');
        if (res.skipped) parts.push('跳过 ' + res.skipped + ' 项');
        feedback('已存入接口存档「' + res.archive.name + '」（' + (parts.join('、') || ('写入 ' + res.merged + ' 项')) + '）');
      }).catch(showError);
    }
  });

  window.addEventListener('message', e => {
    const frame = q('#interface-report-frame');
    if (!frame || e.source !== frame.contentWindow) return;
    if (e.data?.type === 'tvv-report-height' && Number.isFinite(e.data.height)) frame.style.height = Math.max(600, Math.min(40000, e.data.height)) + 'px';
    if (e.data?.type === 'tvv-report-download') { const a = document.createElement('a'); a.href = frame.getAttribute('src') + '?download=1'; a.download = ''; document.body.appendChild(a); a.click(); a.remove(); }
  });

  function supportsArchive(task) {
    const profile = task.spec?.options?.profile || defaultProfile();
    return !!meta?.profiles && Object.hasOwn(meta.profiles, profile);
  }

  function openTaskSave(task) {
    if (!task?.interface_results?.cases?.length) throw new Error('该任务暂无可转存的接口证据');
    if (!supportsArchive(task)) throw new Error('该任务使用旧套件，仅支持查看报告');
    taskSaveOpenFor = task.id;
    initTaskSaveState(task);
    refreshTaskSaveHost(task.id);
    q('#task-save-archive-panel')?.scrollIntoView({block: 'start'});
  }

  function results(task) {
    const url = '/api/tasks/' + encodeURIComponent(task.id) + '/interface-report';
    if (['queued', 'running'].includes(task.status)) {
      const done = task.interface_results?.cases?.length || 0;
      return '<p class="th-note">接口一致性测试正在执行中（已采集 ' + done + ' 项），完成后自动展示完整报告' + (task.interface_results ? '；也可 <a href="' + url + '" target="_blank" rel="noopener">在新窗口查看当前进度报告</a>' : '') + '。</p>';
    }
    if (!task.interface_results) return '<p class="th-note">未找到该任务的接口结果摘要，请在「报告与日志」中核对原始文件。</p>';
    const saveBtn = !supportsArchive(task) ? '<span class="th-small">旧套件 · 仅查看报告</span>' : '<button type="button" class="th-link-button" data-task-save-archive="' + esc(task.id) + '">存入接口存档</button>';
    const saveHost = '<div id="task-save-archive-host">' + renderTaskSavePanel(task) + '</div>';
    return '<div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:8px">'
      + '<a class="th-link-button" href="' + url + '" target="_blank" rel="noopener">在新窗口查看完整报告</a>'
      + '<a class="th-link-button" href="' + url + '?download=1" download>导出 HTML</a>'
      + saveBtn + '</div>' + saveHost
      + '<iframe id="interface-report-frame" data-task-id="' + esc(task.id) + '" title="接口一致性报告" src="' + url + '" style="width:100%;height:1000px;border:0;border-radius:12px;background:#f6f8fb"></iframe>';
  }

  async function startOfflineCompare() {
    const sa = parseOfflineSource(archiveAVal);
    const sb = parseOfflineSource(archiveBVal);
    if (!sa || !sb) throw new Error('请分别选择基准来源 A 与对比来源 B');
    const body = {source_a: sa, source_b: sb, ...(ids.length ? {case_ids: ids} : {})};
    return await api('/interface/offline-compare', 'POST', body);
  }

  function startButtonLabel() {
    if (op === 'offline_compare') return '立即离线对比（0 请求）';
    if (op === 'compare') return '开始对比（仅测 B）';
    if (op === 'record') return '开始实测并存档';
    return '开始测试';
  }

  function startNoteText() {
    if (op === 'offline_compare') return '纯本地 0 Token 离线对比，不占用运行队列，立即生成可保存和导出的完整报告。';
    if (op === 'compare') return '开始前仅对平台 B 执行连通性检查，平台 A 直接使用已固化接口存档，不发请求。';
    if (op === 'record') return '开始后会检查连通性并请求模型，消耗 Token。任务结束后可在详情查看存档写入结果。';
    return '开始前复用现有运行环境与连通性检查；本次直接并发请求平台 A、B，只执行勾选用例。';
  }

  function connectionTargets(liveA) {
    if (op === 'offline_compare') return [];
    if (op === 'direct') {
      const b = targetB();
      return [liveA, {object_id: b.object_id, replay_id: replay(), model: b.model, side: 'b', ...(b.channel ? {channel: b.channel} : {})}];
    }
    return [liveA];
  }

  return {
    async load(saved) {
      meta = await api('/interface/catalog');
      q('#interface-timeout').value = meta.defaults.timeout;
      q('#interface-profile').value = defaultProfile();
      if (saved?.timeout_default === undefined && String(saved?.options?.timeout) === '60') saved = {...saved, options: {...saved.options, timeout: String(meta.defaults.timeout)}};
      renderDropdown('interface-profile', Object.entries(meta.profiles).map(([value, p]) => ({value, label: p.name})), activeProfile());
      await loadArchives();
      if (!saved?.options?.operation && archives.some(a => a.profile === activeProfile())) op = 'compare';
      restore(saved);
      update();
    },
    loadArchives,
    renderArchiveManager,
    supportsArchive,
    openTaskSave,
    update,
    protocols,
    targetB,
    results,
    operation() { return op; },
    startButtonLabel,
    startNoteText,
    connectionTargets,
    startOfflineCompare,
    snapshot() { return {...snapshot(), timeout_default: meta?.defaults.timeout}; },
    body() { return bodyForApi(); },
    replay(task) {
      const ref = task.spec.options?.reference;
      const identity = task.reference_identity || task.interface_results?.reference || {};
      replayReference = ref ? {
        ...identity, reference:ref, taskId:task.id, id:ref.replace(/^archive:/,''), updated:task.id,
        name:identity.archive_name || identity.object_name || '参考 A', tag_label:'原任务快照',
        valid_count:task.spec.case_ids.length, total_catalog:task.spec.case_ids.length,
        last_captured_at:identity.captured_at || task.created,
        case_statuses:Object.fromEntries(task.spec.case_ids.map(id => [id,{status:'valid'}]))
      } : null;
      if (task.spec?.options?.operation === 'offline_compare') {
        restore({...task.spec, offline_a:'task:' + task.id + ':a', offline_b:'task:' + task.id + ':b'});
      } else {
        restore(task.spec);
      }
    },
    history() {
      if (op === 'offline_compare') { dropdownSig = ''; if (meta) syncArchiveDropdowns(); }
    },
  };
};
