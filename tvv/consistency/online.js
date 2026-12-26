// Only the console embeds this script. The sandbox never gets direct API access.
(() => {
  const report = document.getElementById('report');
  const version = report.dataset.wireVersion;
  const numberOf = row => Number(row.id.slice('case-'.length));
  const menu = report.querySelector('#qa-task-export');
  const pending = new WeakSet();

  function request(number, response = 0) {
    return new Promise((resolve, reject) => {
      const {port1, port2} = new MessageChannel();
      const timer = setTimeout(() => {
        port1.close();
        reject(new Error('读取超时，请重试'));
      }, 45000);
      port1.onmessage = ({data}) => {
        clearTimeout(timer);
        port1.close();
        if (data.error) reject(new Error(data.error));
        else resolve(data.rows);
      };
      window.parent.postMessage({type:'tvv-report-details', version, number, response}, '*', [port2]);
    });
  }

  function insert(row, item) {
    const body = row.querySelector('.case-body');
    if (item.body && body.querySelector(':scope > .wire-wait')) {
      body.innerHTML = item.body;
      const root = body.querySelector('.wire-evidence');
      window.tvvBindSteps(root);
      window.tvvWireReady = Promise.all([window.tvvWireReady, window.tvvBindEvidence(root)]);
    }
    if (item.raw) {
      for (const slot of body.querySelectorAll('[data-wire-response]')) {
        const html = item.raw[slot.dataset.wireResponse];
        if (html) slot.outerHTML = html;
      }
    }
  }

  async function load(row, slot) {
    if (!slot || pending.has(slot)) return;
    pending.add(slot);
    const number = numberOf(row);
    const response = Number(slot.dataset.wireResponse || 0);
    slot.textContent = response ? '正在加载响应…' : '正在加载用例详情…';
    try {
      const rows = await request(number, response);
      // Resolve into the original row, even if the selection changed while awaiting it.
      if (slot.isConnected) insert(row, rows[number]);
    } catch (error) {
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'export-html-btn';
      retry.textContent = '重试';
      retry.onclick = () => load(row, slot);
      slot.replaceChildren(error.message + ' ', retry);
    } finally {
      pending.delete(slot);
    }
  }
  window.tvvLoadCase = row => load(row, row.querySelector('.case-body > .wire-wait'));
  report.addEventListener('toggle', e => {
    const raw = e.target;
    if (raw.open && raw.matches('.wire-raw')) load(raw.closest('.case'), raw.querySelector('[data-wire-response]'));
  }, true);

  // The native print dialog must see every case, regardless of the current filter.
  window.tvvPreparePrint = async () => {
    if (!report.querySelector('.wire-wait')) return true;
    const status = document.createElement('span');
    status.setAttribute('role', 'status');
    status.textContent = '正在准备完整报告…';
    menu.before(status);
    menu.disabled = true;
    try {
      const rows = await request(0);
      for (const row of report.querySelectorAll('.case[data-wire-case]')) insert(row, rows[numberOf(row)]);
      if (report.querySelector('.wire-wait')) throw new Error('证据未加载完整，请重新打开报告');
      return true;
    } catch (error) {
      window.alert('未启动打印。' + error.message);
      return false;
    } finally {
      status.remove();
      menu.disabled = false;
    }
  };
})();
