(() => {
  // Embedded reports can contain several completed tasks.
  const roots = [...document.querySelectorAll('.wire-evidence')];
  async function restore(pre) {
    const button = pre.closest('.wire-code').querySelector('[data-wire-copy]');
    try {
      const bytes = Uint8Array.from(atob(pre.dataset.wireGzip), c => c.charCodeAt(0));
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
      pre.textContent = await new Response(stream).text();
      pre.removeAttribute('data-wire-gzip');
      button.disabled = false;
    } catch {
      pre.textContent = '无法解压长请求，请用支持 DecompressionStream 的浏览器打开此报告，或在 Excel 的接口请求明细中查看完整 JSON。';
    }
  }
  async function copy(button) {
    const pre = button.closest('.wire-code').querySelector('pre');
    const status = button.previousElementSibling;
    let ok = false;
    try {
      await navigator.clipboard.writeText(pre.textContent);
      ok = true;
    } catch {
      const selection = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(pre);
      selection.removeAllRanges();
      selection.addRange(range);
      try { ok = document.execCommand('copy'); } catch {}
      if (ok) selection.removeAllRanges();
    }
    status.textContent = ok ? '已复制' : '已选中，请手动复制';
    setTimeout(() => {status.textContent = '';}, 2800);
  }
  const ready = [window.tvvWireReady];
  for (const root of roots) {
    if (root.wireBound) continue;
    root.wireBound = true;
    ready.push(...[...root.querySelectorAll('[data-wire-gzip]')].map(restore));
    root.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button) return;
      if (button.hasAttribute('data-wire-copy')) copy(button);
      if (button.hasAttribute('data-wire-select')) {
        const picker = button.closest('.wire-picker');
        picker.dataset.wireActive = button.dataset.wireSelect;
        picker.querySelectorAll('[data-wire-select]').forEach(tab => {
          tab.setAttribute('aria-pressed', String(tab === button));
        });
      }
    });
  }
  window.tvvWireReady = Promise.all(ready);

  // The task page has extra search, severity and capability controls. The
  // exported assessment has the same overview without the advanced toolbar.
  function overview(root) {
    const rows = [...root.querySelectorAll('[data-wire-case]')];
    const counts = root.querySelectorAll('[data-wire-filter]');
    const issueIndex = root.querySelector('.wire-index');
    const status = root.querySelector('#status');
    const search = root.querySelector('#search');
    const group = root.querySelector('#group');
    const severity = root.querySelector('#severity');
    let selected = '';
    function filter() {
      if (status) selected = status.value;
      const query = search?.value.trim().toLowerCase();
      const level = severity?.value;
      const visible = new Set();
      for (const row of rows) {
        const data = row.dataset;
        const matches = (!query || data.search.includes(query)) && (!group?.value || data.group === group.value) &&
          (!level || (level === 'AB' ? ['A','B'].includes(data.severity) : data.severity === level)) &&
          (!selected || (selected === 'issues' ? data.issue === '1' : data.status === selected));
        if (matches) visible.add(row.id);
        // Embedded assessments filter on screen only, preserving all rows on print.
        if (status) row.hidden = !matches;
        else row.toggleAttribute('data-wire-filtered', !matches);
      }
      if (status) {
        root.querySelector('#visible-count').textContent = visible.size + ' / ' + rows.length + ' 个用例';
        root.querySelector('#empty').hidden = !!visible.size;
      }
      counts.forEach(link => link.setAttribute('aria-current',
        String(link.dataset.wireFilter === selected && !query && !group?.value && !level)));
      root.querySelectorAll('[data-filter-sev]').forEach(button =>
        button.setAttribute('aria-pressed', String(level === button.dataset.filterSev)));
      if (issueIndex) {
        let any = false;
        for (const link of issueIndex.querySelectorAll('[data-wire-jump]')) {
          const show = visible.has(link.hash.slice(1));
          link.toggleAttribute('data-wire-filtered', !show);
          any ||= show;
        }
        issueIndex.toggleAttribute('data-wire-filtered', !any);
      }
    }
    function select(key, level = '') {
      for (const control of [search, group]) if (control) control.value = '';
      if (severity) severity.value = level;
      if (status) status.value = key;
      selected = key;
      filter();
    }
    function jump(target) {
      if (!target || !root.contains(target)) return;
      if (target.hidden || target.hasAttribute('data-wire-filtered')) select('');
      root.querySelector('.wire-located')?.classList.remove('wire-located');
      if (target.hasAttribute('data-wire-case')) target.classList.add('wire-located');
      target.focus({preventScroll:true});
      target.scrollIntoView({block:'start'});
      // A sandboxed auto-height iframe can only scroll its own viewport.
      if (window.parent !== window) window.parent.postMessage({
        type:'tvv-report-jump', top:target.getBoundingClientRect().top
      }, '*');
    }
    root.addEventListener('click', e => {
      const link = e.target.closest('[data-wire-filter],[data-filter-sev],[data-wire-jump],a.blocker-case');
      if (!link) return;
      e.preventDefault();
      if (link.hasAttribute('data-wire-filter')) {
        select(link.dataset.wireFilter);
        if (issueIndex) issueIndex.scrollTop = 0;
      } else if (link.hasAttribute('data-filter-sev')) {
        select('', severity.value === link.dataset.filterSev ? '' : link.dataset.filterSev);
        jump(root.querySelector('#wire-overview'));
      } else jump(document.getElementById(link.hash.slice(1)));
    });
    for (const control of [search, status, group, severity]) control?.addEventListener('input', filter);
    root.wireFilter = filter;
    filter();
    function locateCase() {
      const id = new URLSearchParams(location.hash.slice(1)).get('case');
      if (id) jump(rows.find(row => row.dataset.wireCase === id));
    }
    window.addEventListener('hashchange', locateCase);
    // Wait for long bodies and for the task frame's initial height update.
    window.tvvWireReady.then(() => requestAnimationFrame(() => requestAnimationFrame(locateCase)));
  }
  for (const root of document.querySelectorAll('[data-wire-report]')) {
    if (!root.wireFilter) overview(root);
  }
})();
