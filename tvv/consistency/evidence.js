(() => {
  // Embedded reports can contain several completed tasks.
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
  function bind(root) {
    if (root.wireBound) return;
    root.wireBound = true;
    const ready = [...root.querySelectorAll('[data-wire-gzip]')].map(restore);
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
    return Promise.all(ready);
  }
  window.tvvBindEvidence = bind;
  window.tvvWireReady = Promise.all([window.tvvWireReady, ...Array.from(document.querySelectorAll('.wire-evidence'), bind)]);

  function overview(root) {
    const directory = root.querySelector('.wire-directory');
    if (!directory) return;
    const counts = root.querySelectorAll('[data-wire-filter]');
    const search = root.querySelector('#search');
    const status = root.querySelector('#status');
    const group = root.querySelector('#group');
    const picker = directory.querySelector('.wire-mobile-case');
    const previous = directory.querySelector('[data-wire-move=prev]');
    const next = directory.querySelector('[data-wire-move=next]');
    const list = directory.querySelector('.wire-entries');
    const entries = [...list.querySelectorAll('[data-wire-jump]')].map(link => {
      const row = document.getElementById(link.hash.slice(1));
      // A saved local copy may have a previously active case.
      row.setAttribute('data-wire-inactive', '');
      link.setAttribute('aria-current','false');
      const label = link.querySelector('.wire-idx').textContent + ' ' + row.dataset.wireTitle;
      const option = new Option(label + ' · ' + link.querySelector('b').textContent, row.id);
      return {link, row, option};
    });
    let visible = [], active;

    function display(entry) {
      if (active !== entry) {
        active?.row.classList.remove('wire-located');
        active?.row.setAttribute('data-wire-inactive', '');
        active?.link.setAttribute('aria-current', 'false');
        active = entry;
        active?.row.removeAttribute('data-wire-inactive');
        active?.link.setAttribute('aria-current', 'true');
      }
      const pos = visible.indexOf(active);
      previous.disabled = pos <= 0;
      next.disabled = pos < 0 || pos === visible.length - 1;
      picker.disabled = !active;
      if (!active) return;
      picker.value = active.row.id;
      window.tvvLoadCase?.(active.row);
      // Keep only the directory scrolled to the selected item, not the whole page.
      const rect = active.link.getBoundingClientRect();
      const box = list.getBoundingClientRect();
      if (rect.top < box.top) list.scrollTop += rect.top - box.top;
      else if (rect.bottom > box.bottom) list.scrollTop += rect.bottom - box.bottom;
    }

    function filter(reset = false) {
      const query = search.value.trim().toLowerCase();
      const selected = status.value;
      visible = entries.filter(({row, link}) => {
        const data = row.dataset;
        const match = !selected || data.status === selected ||
          (data.status === 'different' && (selected === data.severity || (selected === 'default' && data.default === '1'))) ||
          (selected === 'observation' && Number(data.observations) > 0);
        const show = match && (!query || data.search.includes(query)) && (!group.value || data.group === group.value);
        link.hidden = !show;
        return show;
      });
      picker.replaceChildren(...visible.map(item => item.option));
      root.querySelector('#visible-count').textContent = visible.length + ' / ' + entries.length + ' 个用例';
      root.querySelector('#empty').hidden = !!visible.length;
      counts.forEach(link => link.setAttribute('aria-current',
        String(link.dataset.wireFilter === selected && !query && !group.value)));
      display(!reset && visible.includes(active) ? active : visible[0]);
    }

    function select(key) {
      search.value = group.value = '';
      status.value = key;
      filter(true);
    }
    function jump(target, fromMenu = false) {
      if (!target || !root.contains(target)) return;
      const entry = entries.find(item => item.row === target);
      if (entry) {
        if (!visible.includes(entry)) select('');
        display(entry);
        target.classList.add('wire-located');
      }
      target.focus({preventScroll:true});
      if (fromMenu && target.getBoundingClientRect().top >= 0) return;
      target.scrollIntoView({block:'start'});
      if (window.parent !== window) window.parent.postMessage({
        type:'tvv-report-jump', top:target.getBoundingClientRect().top
      }, '*');
    }
    root.addEventListener('click', e => {
      const link = e.target.closest('[data-wire-filter],[data-wire-jump],a.blocker-case');
      if (!link) return;
      e.preventDefault();
      if (link.hasAttribute('data-wire-filter')) select(link.dataset.wireFilter);
      else jump(document.getElementById(link.hash.slice(1)), directory.contains(link));
    });
    for (const control of [search, status, group]) control.addEventListener('input', () => filter());
    picker.addEventListener('change', () => display(visible[picker.selectedIndex]));
    previous.addEventListener('click', () => display(visible[visible.indexOf(active) - 1]));
    next.addEventListener('click', () => display(visible[visible.indexOf(active) + 1]));
    root.classList.add('wire-interactive');
    filter();
    function locateCase() {
      const id = new URLSearchParams(location.hash.slice(1)).get('case');
      if (id) jump(entries.find(item => item.row.dataset.wireCase === id)?.row);
      else if (/^#case-\d+$/.test(location.hash)) jump(document.getElementById(location.hash.slice(1)));
    }
    window.addEventListener('hashchange', locateCase);
    window.tvvWireReady.then(() => requestAnimationFrame(() => requestAnimationFrame(locateCase)));
  }
  for (const root of document.querySelectorAll('[data-wire-report]')) {
    if (root.wireBound) continue;
    root.wireBound = true;
    overview(root);
  }
})();
