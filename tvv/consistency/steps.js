(() => {
  // Without scripting all summaries and their native disclosure controls still work.
  function bind(root) {
    const steps = [...root.querySelectorAll(':scope > .wire-step')];
    if (steps.length < 2 || root.wireStepsBound) return;
    root.wireStepsBound = true;
    // A locally downloaded copy can already contain a rendered switcher.
    const saved = root.querySelector(':scope > .wire-step-tabs');
    const current = saved ? steps.findIndex(s => !s.hasAttribute('data-wire-inactive'))
                          : steps.findIndex(s => s.classList.contains('wire-issue'));
    const bar = document.createElement('div');
    bar.className = 'wire-step-tabs wire-screen';
    bar.setAttribute('role', 'group');
    bar.setAttribute('aria-label', '切换请求步骤');
    function select(index) {
      steps.forEach((step, n) => {
        step.toggleAttribute('data-wire-inactive', n !== index);
        bar.children[n].setAttribute('aria-pressed', String(n === index));
      });
    }
    steps.forEach((step, n) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.wireStepSelect = String(n);
      button.textContent = step.dataset.wireStepTab;
      button.addEventListener('click', () => select(n));
      bar.append(button);
    });
    if (saved) saved.replaceWith(bar);
    else root.prepend(bar);
    select(Math.max(0, current));
  }
  window.tvvBindSteps = bind;
  document.querySelectorAll('.wire-evidence').forEach(bind);
})();
