(() => {
  // Both standalone tasks and model exports have one report shell. Keep the
  // appendix after every section, including performance and evaluation.
  const report = document.querySelector('#qr-report, #report');
  if (!report) return;

  function add(parent, tag, text) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    parent.append(el);
    return el;
  }

  function appendix(undo) {
    const cases = report.querySelectorAll('[data-wire-case]');
    if (!cases.length) return;
    const end = add(report, 'section');
    end.id = 'wire-appendix';
    end.className = 'wire-evidence';
    add(end, 'h2', '附录 · 完整请求与响应证据');
    undo.push(() => end.remove());

    // Move the original nodes. Large requests must not be copied, re-parsed
    // or re-encoded, and the screen's copy handlers must survive printing.
    function move(target, nodes) {
      if (!nodes.length) return;
      const place = document.createComment('wire');
      nodes[0].before(place);
      target.append(...nodes);
      undo.push(() => place.replaceWith(...nodes));
    }

    cases.forEach((row, index) => {
      const steps = row.querySelectorAll('.wire-step');
      const checks = row.querySelector('.all-checks, .wire-checks');
      if (!steps.length && !checks) return;
      const number = String(index + 1).padStart(2, '0');
      const item = add(end, 'section');
      item.className = 'wire-appendix-case';
      item.dataset.caseNumber = number;
      const name = row.dataset.wireTitle || row.dataset.wireCase;
      const back = add(add(item, 'h3'), 'a', '#' + number + ' · ' + name);
      back.href = '#' + row.id;
      steps.forEach((step, offset) => {
        const summary = step.querySelector(':scope > summary');
        const label = step.dataset.wireStepLabel;
        const part = add(item, 'section');
        part.className = 'wire-appendix-step';
        part.id = 'wire-evidence-' + number + '-' + (offset + 1);
        part.dataset.wireStepLabel = label;
        add(part, 'h4', '#' + number + ' · ' + label);
        const link = document.createElement('a');
        link.className = 'wire-appendix-ref';
        link.href = '#' + part.id;
        link.textContent = '#' + number + ' ' + name + '　·　' + label + '　·　附录 #' + number;
        summary.prepend(link);
        undo.push(() => link.remove());
        move(part, [...step.children].filter(el => el !== summary));
      });
      if (checks) {
        move(item, [checks]);
        const prefix = document.createTextNode('#' + number + ' · ');
        checks.querySelector('summary').prepend(prefix);
        undo.push(() => prefix.remove());
      }
    });
  }

  let pending;
  window.addEventListener('beforeprint', () => {
    if (pending) return;
    const undo = pending = [];
    // A print preview can run more than once before afterprint. Record only
    // the state we actually change, not a reconstructed filter selection.
    // Case and step filtering is screen-only. Leave selection and search intact.
    for (const node of report.querySelectorAll('details:not([open])')) {
      node.open = true;
      undo.push(() => { node.open = false; });
    }
    appendix(undo);
  });
  function restore() {
    if (!pending) return;
    for (const restore of pending.reverse()) restore();
    pending = null;
  }
  window.addEventListener('afterprint', restore);
  window.tvvPrintReport = async () => {
    if (window.tvvPreparePrint && !await window.tvvPreparePrint()) return;
    await window.tvvWireReady;
    window.print();
    // A dismissed or unavailable print dialog can return without afterprint.
    // Wait for the next screen paint and never undo a later print job.
    const job = pending;
    if (job) requestAnimationFrame(() => {
      if (pending === job && !matchMedia('print').matches) restore();
    });
  };
})();
