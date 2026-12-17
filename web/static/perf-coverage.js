// Preview the server's actual stage plan and reference matching, without creating a task.
window.TVVPerfCoverage = function ({q, state, taskBody, api, esc}) {
  const panel = q('#pf-coverage');
  const labels = {
    'P50 Rate (t/s)': 'TPS P50', 'P5 Rate (t/s)': 'TPS P5',
    'P50 TTFT (s)': 'TTFT P50', 'P95 TTFT (s)': 'TTFT P95'
  };
  let timer, generation = 0;

  function selected({model, options, baseline, baseline_model}, replayId) {
    const choice = baseline ?? 'pinned';
    if (choice === 'none' || (choice === 'pinned' && state.replay?.baseline_ref?.choice === 'none')) return null;
    return {model, options, baseline:choice, baseline_model:baseline_model || '',
            ...(choice === 'pinned' ? {replay_id:replayId} : {})};
  }

  function note(message) {
    panel.hidden = !message;
    panel.innerHTML = message ? '<p class="th-note" role="status">' + esc(message) + '</p>' : '';
  }

  function stageText(stage) {
    const title = stage.bucket + ' · 并发 ' + stage.parallel;
    if (stage.ready) return title + ' · 可判定';
    const missing = (stage.missing || []).map(k => labels[k] || k);
    const reason = stage.reason || '缺少参考值';
    return title + ' · ' + reason + (missing.length ? '（' + missing.join('、') + '）' : '');
  }

  async function check(request, id) {
    try {
      const {label, stages} = await api('/perf-baselines/coverage', 'POST', request);
      if (id !== generation) return;
      const gaps = stages.filter(stage => !stage.ready);
      const count = (stages.length - gaps.length) + ' / ' + stages.length + ' 个计划阶段可判定准入';
      const warning = gaps.length ? '未匹配阶段只记录实测结果，不会自动切换参考。' : '';
      panel.hidden = false;
      panel.innerHTML = '<div class="th-notice"><div role="status"><strong>' + esc(count) +
        '</strong> · ' + esc(label) + '</div>' + (warning ? '<p>' + warning + '</p>' : '') +
        (stages.length === 1 ? '<p>' + esc(stageText(stages[0])) + '</p>' :
          '<details><summary>查看阶段匹配明细</summary>' +
          stages.map(stage => '<p>' + esc(stageText(stage)) + '</p>').join('') + '</details>') + '</div>';
      return gaps.length ? [label, count, ...gaps.slice(0, 3).map(stageText),
        ...(gaps.length > 3 ? ['另有 ' + (gaps.length - 3) + ' 个阶段未匹配'] : []),
        warning, '继续执行全部压测阶段？'].join('\n') : '';
    } catch (e) {
      if (id !== generation) return;
      note('无法预览基线匹配。' + e.message);
      throw e;
    }
  }

  function refresh() {
    clearTimeout(timer);
    const id = ++generation;
    if (state.mode !== 'perf' || state.stage !== 2) return note('');
    const request = selected(taskBody(), state.replay?.id);
    if (!request) return note('本次只记录性能数据，不判定准入。');
    if (!request.baseline || request.baseline === 'missing') return note('请重新选择参考基线。');
    if (request.baseline === 'perf_measured' && !request.baseline_model)
      return note('请选择本地实测参考对象。');
    if (!request.model || (request.options['perf-command'] !== 'bench-all' && !request.options.bucket))
      return note('填写模型和输入长度后可预览各阶段的基线匹配情况。');
    note('正在核对计划阶段与参考基线…');
    timer = setTimeout(() => check(request, id).catch(() => {}), 250);
  }

  async function allow(body, replayId) {
    clearTimeout(timer);
    const request = selected(body, replayId);
    if (!request) return true;
    const warning = await check(request, ++generation);
    if (warning === undefined) throw new Error('配置已变更，请重新核对基线匹配情况');
    return !warning || confirm(warning);
  }

  q('#reference-picker').addEventListener('reference-updated', refresh);
  return {refresh, allow};
};
