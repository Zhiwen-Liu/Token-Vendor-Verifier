window.TVVBaselines = function ({q, api, esc, state, tasks, showError, feedback, datasets, withButton}) {
  let catalog, context = '', mode = 'interface';
  const picker = q('#reference-picker');
  const custom = q('#reference-custom');
  const changed = () => picker.dispatchEvent(new Event('reference-updated'));
  const option = (v, text) => '<option value="' + esc(v) + '">' + esc(text) + '</option>';
  const labels = {seed:'原有初始值',manual:'手工',task:'待确认来源',official_test:'原厂 API 实测',vendor_test:'供应商实测',official:'上游副本'};

  const localChoice = key => ['measured', 'perf_measured'].includes(key);
  const evalUI = window.TVVEvalBaselines({
    q, api, esc, datasets, tasks, source, feedback, showError, withButton,
    catalog: () => catalog, reload, refreshPerf: () => perfUI.refresh(), refreshPicker: customOptions,
    importTask: id => importTask({dataset:{importTask:id}})
  });

  const perfUI = window.TVVPerfBaselines({
    q, api, esc, tasks, feedback, withButton, showError, catalog: () => catalog,
    reload, refreshPicker: customOptions, source
  });
  let generation = 0;
  async function customOptions() {
    const request = ++generation;
    const key = picker.value;
    custom.parentElement.hidden = !localChoice(key);
    if (!localChoice(key)) return changed();
    q('#reference-custom-label').textContent = key === 'perf_measured' ? '实测参考对象' : '参考模型';
    const requested = state.mode, prior = custom.dataset.choice === key ? custom.value : '';
    custom.dataset.choice = key;
    custom.innerHTML = option('', '选择参考模型');
    const data = await api(requested === 'eval' ? '/baselines' : '/perf-baselines');
    if (request !== generation || requested !== state.mode || picker.value !== key) return;
    if (key === 'perf_measured') {
      const byId = new Map();
      for (const row of data.measurements.filter(r => r.ready)) {
        if (!byId.has(row.series) || byId.get(row.series).updated < row.updated) byId.set(row.series, row);
      }
      const refs = [...byId.values()].sort((a,b) => a.label.localeCompare(b.label, 'zh-CN'));
      custom.innerHTML = option('', refs.length ? '选择模型、对象与渠道' : '暂无可判定准入的实测基线') +
        refs.map(r => option(r.series,r.label)).join('');
      if (byId.has(prior)) custom.value = prior;
      return changed();
    }
    const rows = data.datasets.flatMap(d => d.entries).filter(r => r.scope === key);
    const models = data.models.filter(m => rows.some(r => r.model === m));
    if (!models.length) custom.innerHTML = option('', '暂无此类参考模型');
    custom.innerHTML += models.map(m => {
      const sources = new Set(rows.filter(r => r.model === m).map(r => source(r.source)));
      return option(m, m + ' · ' + [...sources].join(' / '));
    }).join('');
    if (models.includes(prior)) custom.value = prior;
    changed();
  }

  function source(value) {
    return labels[String(value || '').split(':')[0]] || '手工';
  }

  function configure() {
    q('#reference-controls').hidden = state.mode === 'consistency';
    if (state.mode === 'consistency' || !catalog) return;
    const replay = state.replay?.spec.mode === state.mode ? state.replay : null;
    const next = state.mode + (replay?.id || '');
    const keep = context === next ? picker.value : '';
    context = next;
    let html = replay?.baseline_ref ? option('pinned', '沿用原任务 · ' + replay.baseline_ref.label) : '';
    const perf = state.mode === 'perf';
    html += option('latest', '腾讯上游参考 · 默认版 ' + (perf ? catalog.perf_latest : catalog.latest));
    html += (perf ? catalog.perf_versions : catalog.versions).map(v => option('official:' + v.version, '指定官方版本 · ' + v.version)).join('');
    html += perf ? option('perf_measured', '本地实测基线') : option('measured', '本地实测基线');
    html += tasks().filter(t => t.spec.mode === state.mode && t.status === 'succeeded')
      .map(t => option('task:' + t.id, '任务 · ' + t.spec.model + ' · ' + t.object.name + ' · #' + t.id.slice(0, 8))).join('');
    html += option('none', '不比较');
    if (html === picker.dataset.list) return;
    picker.dataset.list = html;
    picker.innerHTML = html;
    if (keep && !Array.from(picker.options).some(o => o.value === keep))
      picker.add(new Option('原参考任务已删除，请重新选择', 'missing'), 0);
    if (keep && Array.from(picker.options).some(o => o.value === keep)) picker.value = keep;
    custom.parentElement.hidden = !localChoice(picker.value);
    q('#reference-hint').textContent = replay && !replay.baseline_ref
      ? '原任务没有基线快照，请确认本次使用的参考。'
      : '创建任务时固定参考值。历史报告可另按最新官方基线离线重算。';
    changed();
  }

  function selection() {
    const key = picker.value;
    if (key === 'pinned') return {};
    return {baseline: key, latest_reference: key === 'latest',
            ...(localChoice(key) ? {baseline_model: custom.value} : {})};
  }

  function show(tab) {
    mode = tab;
    if (!catalog) return;
    if (mode === 'eval') evalUI.open();
    if (mode === 'perf') perfUI.open();
  }

  picker.addEventListener('change', () => customOptions().catch(showError));
  custom.addEventListener('change', changed);

  function importTask(button) {
    const dialog = q('#reference-import');
    const t = tasks().find(t => t.id === button.dataset.importTask);
    const stages = button.dataset.partial ? Array.from(document.querySelectorAll('[data-perf-stage]:checked'), e => e.value) : undefined;
    if (stages && !stages.length) throw new Error('请先勾选要导入的已完成阶段');
    if (t?.spec.mode === 'perf') return perfUI.importTask(t.id, stages);
    q('#reference-import-title').textContent = '导入本地实测基线';
    q('#reference-kind').value = t?.object.is_official ? 'official_test' : 'vendor_test';
    const opts = t?.spec.options || {};
    const provider = opts['provider-name'] && opts['provider-name'] !== 'unknown' ? opts['provider-name'] : t?.object.name;
    q('#reference-name').value = [t?.spec.standard_model || t?.spec.model, provider, opts.channel && '渠道 ' + opts.channel]
      .filter(Boolean).join(' · ').slice(0, 200);
    dialog.returnValue = '';
    dialog.onclose = async () => {
      if (dialog.returnValue !== 'save') return;
      const model = q('#reference-name').value.trim();
      const kind = q('#reference-kind').value;
      try {
        const res = await api('/baselines/import', 'POST', {task_id:button.dataset.importTask, stages, model, kind});
        feedback('已导入 ' + (res.imported + res.perf_imported) + ' 条实测参考值 · ' + res.model);
        if (mode === 'eval') await evalUI.imported();
        await customOptions();
      } catch (error) { showError(error); }
    };
    dialog.showModal();
  }
  async function reload() {
    catalog = await api('/official-baselines');
    configure();
  }

  return {configure, selection, source, show, importTask,
    async load() {
      await reload();
      show(mode);
    }
  };
};
