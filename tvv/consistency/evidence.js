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
})();
