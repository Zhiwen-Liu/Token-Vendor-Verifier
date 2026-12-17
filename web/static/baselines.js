window.TVVBaselines = function ({q, api, esc, state, tasks, showError, feedback, datasets, refreshPerf, withButton}) {
  let catalog, context = '', mode = 'interface';
  const picker = q('#reference-picker');
  const custom = q('#reference-custom');
  const panel = q('#official-view');
  const option = (v, text) => '<option value="' + esc(v) + '">' + esc(text) + '</option>';
  const labels = {seed:'原有初始值',manual:'手工',task:'待确认来源',official_test:'原厂 API 实测',vendor_test:'供应商实测',official:'上游副本'};

  const localChoice = key => ['measured', 'other', 'custom'].includes(key);
  const perfVersions = () => catalog.versions.filter(doc => doc.admission);
  const evalUI = window.TVVEvalBaselines({
    q, api, esc, datasets, tasks, source, feedback, showError, withButton,
    catalog: () => catalog, reload, refreshPerf, refreshPicker: customOptions,
    importTask: id => importTask({dataset:{importTask:id}})
  });

  async function customOptions() {
    const key = picker.value;
    custom.parentElement.hidden = !localChoice(key);
    if (!localChoice(key)) return;
    const requested = state.mode, prior = custom.dataset.choice === key ? custom.value : '';
    custom.dataset.choice = key;
    custom.innerHTML = option('', '选择参考模型');
    const data = await api(requested === 'eval' ? '/baselines' : '/perf-baselines');
    if (requested !== state.mode || picker.value !== key) return;
    const rows = data.rows || data.datasets.flatMap(d => d.entries).filter(r => r.scope === key);
    const models = data.models.filter(m => rows.some(r => r.model === m));
    if (!models.length) custom.innerHTML = option('', '暂无此类参考模型');
    custom.innerHTML += models.map(m => {
      const sources = new Set(rows.filter(r => r.model === m).map(r => source(r.source)));
      return option(m, m + ' · ' + [...sources].join(' / '));
    }).join('');
    if (models.includes(prior)) custom.value = prior;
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
    html += option('latest', perf ? '最新官方 · ' + catalog.perf_latest : '腾讯上游参考 · 最新已确认版 ' + catalog.latest);
    html += (perf ? perfVersions() : catalog.versions).map(v => option('official:' + v.version, '指定官方版本 · ' + v.version)).join('');
    html += perf ? option('custom', '自定义性能基线') : option('measured', '本地实测基线') + option('other', '其他参考值');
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
  }

  function selection() {
    const key = picker.value;
    if (key === 'pinned') return {};
    return {baseline: key, latest_reference: key === 'latest',
            ...(localChoice(key) ? {baseline_model: custom.value} : {})};
  }

  function show(tab) {
    mode = tab;
    panel.hidden = tab !== 'perf';
    if (!catalog) return;
    if (mode === 'eval') evalUI.open();
    if (panel.hidden) return;
    q('#official-version').innerHTML = perfVersions().map(v => option(v.version, v.version)).join('');
    renderOfficial();
  }

  function renderOfficial() {
    const versions = perfVersions();
    const i = versions.findIndex(v => v.version === q('#official-version').value);
    const doc = versions[i];
    const older = versions[i+1];
    const models = Object.keys(doc.admission);
    const copy = q('#official-model');
    const previousModel = copy.value;
    copy.innerHTML = models.map(m => option(m,m)).join('');
    if (models.includes(previousModel)) copy.value = previousModel;
    const diff = older && q('#official-diff').checked;
    q('#official-diff').disabled = !older;
    q('#official-diff-label').textContent = older ? '仅看相对 ' + older.version + ' 的变化' : '最早版本';
    const hdr = Object.values(catalog.bands);
    const head = ['标准模型', ...hdr].map(k => '<th>' + esc(k) + '</th>').join('');
    const text = val => Array.isArray(val) ? val.join(' / ') : String(val ?? '—');
    let changes = 0;
    const cells = (name, values) => {
      const before = changes;
      const cols = values.map(([val, old]) => {
        const changed = older && text(val) !== text(old);
        if (changed) changes++;
        if (diff && !changed) return '<td>—</td>';
        const change = changed ? '<br><small class="th-small">' + (old == null ? '新增' : '原值 ' + esc(text(old))) + '</small>' : '';
        return '<td>' + esc(text(val)) + change + '</td>';
      });
      return (diff && changes === before) ? '' : '<tr><th>' + esc(name) + '</th>' + cols.join('') + '</tr>';
    };
    const body = models.map(m => cells(m, Object.keys(catalog.bands).map(b => [doc.admission[m]?.[b], older?.admission[m]?.[b]])));
    q('#official-note').textContent = 'Tencent · ' + doc.upstream.slice(0, 7) + ' · ' + models.length + ' 个模型'
      + (older ? ' · ' + changes + ' 处变化' : '')
      + ' · 每格依次为 TPS P50 / P5 和 TTFT P50 / P95（秒）';
    q('#official-values').innerHTML = '<table style="white-space:nowrap;width:100%"><thead><tr>' + head
      + '</tr></thead><tbody>' + body.join('') + '</tbody></table>';
  }

  picker.addEventListener('change', () => customOptions().catch(showError));
  q('#official-version').addEventListener('change', renderOfficial);
  q('#official-diff').addEventListener('change', renderOfficial);
  q('#official-copy').addEventListener('click', async () => {
    const version = q('#official-version').value, model = q('#official-model').value;
    const name = prompt('给自定义基线填写新名称', model + ' · ' + version)?.trim();
    if (!name) return;
    try {
      const res = await api('/official-baselines/copy', 'POST', {mode:'perf', version, model, name});
      feedback('已复制 ' + res.copied + ' 条参考值到 ' + name);
      await refreshPerf();
      await customOptions();
    } catch (error) { showError(error); }
  });
  function importTask(button) {
    const dialog = q('#reference-import');
    const t = tasks().find(t => t.id === button.dataset.importTask);
    const stages = button.dataset.partial ? Array.from(document.querySelectorAll('[data-perf-stage]:checked'), e => e.value) : undefined;
    if (stages && !stages.length) throw new Error('请先勾选要导入的已完成阶段');
    q('#reference-import-title').textContent = t?.spec.mode === 'eval' ? '导入本地实测基线' : '导入性能基线';
    q('#reference-kind').value = 'vendor_test';
    q('#reference-name').value = [t?.spec.model, t?.object.name].filter(Boolean).join(' · ').slice(0, 200);
    dialog.returnValue = '';
    dialog.onclose = async () => {
      if (dialog.returnValue !== 'save') return;
      const model = q('#reference-name').value.trim();
      const kind = q('#reference-kind').value;
      try {
        const res = await api('/baselines/import', 'POST', {task_id:button.dataset.importTask, stages, model, kind});
        feedback('已导入 ' + (res.imported + res.perf_imported) + ' 条实测参考值 · ' + res.model);
        if (t?.spec.mode === 'perf') refreshPerf();
        else if (mode === 'eval') await evalUI.imported();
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
