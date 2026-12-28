window.TVVBaselines = function ({q, api, esc, state, tasks, showError, feedback, datasets, withButton, confirmDelete, onBaselineNavigate = () => {}}) {
  let catalog, pending, mode = 'interface', selection = 0;
  const labels = {seed:'原有初始值',manual:'手工',task:'待确认来源',official_test:'原厂 API 实测',vendor_test:'供应商实测',official:'上游副本'};

  const evalUI = window.TVVEvalBaselines({
    onBaselineNavigate,
    q, api, esc, datasets, tasks, source, feedback, showError, withButton, confirmDelete,
    catalog: () => catalog, reload, refreshPerf: () => perfUI.refresh(),
    importTask: id => importTask({dataset:{importTask:id}})
  });

  const perfUI = window.TVVPerfBaselines({
    onBaselineNavigate,
    q, api, esc, tasks, feedback, withButton, confirmDelete, showError, catalog: () => catalog,
    reload, source
  });
  function source(value) {
    return labels[String(value || '').split(':')[0]] || '手工';
  }

  const active = () => mode === 'eval' ? evalUI : mode === 'perf' ? perfUI : null;
  async function show(tab) {
    mode = tab;
    const ticket = ++selection;
    if (!active()) return;
    const panel = q('#web-bl-' + tab + '-panel');
    if (!catalog) {
      panel.inert = true;
      panel.setAttribute('aria-busy', 'true');
      try {
        await reload();
      } catch (error) {
        if (ticket === selection) showError(error);
        return;
      } finally {
        panel.inert = false;
        panel.removeAttribute('aria-busy');
      }
    }
    if (ticket === selection) return active().open();
  }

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
      } catch (error) { showError(error); }
    };
    dialog.showModal();
  }
  function reload() {
    if (!pending) pending = api('/official-baselines').then(data => { catalog = data; })
      .finally(() => { pending = null; });
    return pending;
  }

  return {source, show, importTask,
    baselineRoute: () => active()?.baselineRoute(),
    restoreBaseline: route => catalog && active()?.restoreBaseline(route)
  };
};
