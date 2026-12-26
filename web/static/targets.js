// Keep the request ID distinct from its local classification, even on the two live sides.
window.TVVTargets = function ({q, state, api, targetB}) {
  let reloadId = 0, exclusive = false;
  let prefs = {standards: [], routes: []};
  const canonical = name => prefs.standards.find(m => m.toLowerCase() === name.toLowerCase());
  const byId = id => state.connections.find(o => o.id === id);

  function config(side, getObject, model, standard, provider, channel) {
    const block = q('#request-' + side);
    const discover = block.querySelector('.tvv-discover');
    const expand = block.querySelector('.tvv-expand');
    const choices = block.querySelector('.tvv-choices');
    const rows = choices.querySelector('.tvv-choice-rows');
    const search = choices.querySelector('input');
    const note = block.querySelector('.tvv-model-message');
    const recent = block.querySelector('.tvv-recent');
    const status = q('#model-status-' + side);
    const useRequest = q('#use-request-' + side);
    const normalized = () => channel.value.trim().replace(/^-+/, '');
    const routes = () => state.replay ? [] : prefs.routes.filter(r => r.object_id === getObject()?.id);
    const route = () => routes().find(r => r.channel === normalized());
    const history = () => route()?.models || [];
    const supplier = () => route()?.provider_name || (normalized() ? '' : getObject()?.name || '');
    let previous, lastChannel = '', fetched = [], generation = 0, fetching = false;
    const group = document.createElement('small');
    group.className = 'tvv-group';
    standard.parentElement.append(group);

    function summary() {
      const value = standard.value.trim();
      group.hidden = !value || !provider.value.trim() || !model.value.trim();
      group.textContent = '对比分组　' + [value, provider.value.trim(), normalized() && '渠道 ' + normalized()].filter(Boolean).join(' / ');
    }

    function supplierNote() {
      summary();
      const manual = provider.value && provider.value !== supplier();
      q('#provider-note-' + side).textContent = state.replay ? '沿用原任务配置' : manual ? '手动填写'
        : route()?.provider_name ? '已记住该供应商，可修改' : normalized() ? '首次使用此渠道，请填写供应商' : '默认使用对象名称，可修改';
    }

    function resolve(id) {
      if (!id) return ['', '待选择请求模型'];
      const saved = history().find(m => m.model === id);
      if (saved) return [saved.standard_model, '已记忆'];
      const exact = canonical(id);
      if (exact) return [exact, '精确匹配'];
      const key = id.toLowerCase().replace(/^(zhipu|zhipuai|deepseek|moonshot)\//, '')
        .replace(/(?:[-_](?:thinking|20[0-9]{6}))+$/, '');
      const match = canonical(key);
      return match ? [match, '自动识别'] : ['', '待指定'];
    }

    function classify(keep = false) {
      const id = model.value.trim();
      const [name, reason] = resolve(id);
      if (!keep) standard.value = name;
      const value = standard.value.trim();
      status.textContent = !value && id ? '待指定' : value !== name ? '手动指定' : reason;
      status.classList.toggle('unmatched', !!id && !value);
      useRequest.hidden = !id || !!value;
      summary();
    }
    function message(text) {
      note.textContent = text;
      note.hidden = !text;
    }
    function close() {
      choices.hidden = true;
      expand.setAttribute('aria-expanded', 'false');
    }
    function select(id) {
      model.value = id;
      model.dispatchEvent(new Event('input', {bubbles:true}));
      model.dispatchEvent(new Event('change', {bubbles:true}));
      close();
      model.focus();
    }
    function button(id) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = id;
      btn.title = id;
      btn.onclick = () => select(id);
      return btn;
    }
    function list() {
      const filter = search.value.trim().toLowerCase();
      rows.replaceChildren();
      const ids = new Set([...history().slice(0, 6).map(m => m.model), ...fetched]);
      for (const id of ids) {
        const [name, reason] = resolve(id);
        if (!(id + ' ' + name).toLowerCase().includes(filter)) continue;
        const option = button(id);
        const label = document.createElement('small');
        label.textContent = (reason === '已记忆' ? '已记忆 · ' : '') + (name || '待指定标准模型');
        option.append(label);
        rows.append(option);
      }
      if (!rows.childElementCount) rows.textContent = filter ? '未找到匹配的模型' : '暂无记录，可获取模型列表或直接输入';
    }
    function open() {
      choices.hidden = false;
      expand.setAttribute('aria-expanded', 'true');
      search.value = '';
      list();
      search.focus();
    }
    function updateDiscovery() {
      const valid = !normalized() || /^[0-9A-Za-z_.:-]{1,128}$/.test(normalized());
      discover.disabled = exclusive || fetching || !previous || !!state.replay || !valid;
      discover.title = exclusive ? '性能压测独占运行，可手动输入模型' :
        state.replay ? '重放沿用原任务端点，可直接输入请求模型' : '使用当前对象和渠道获取候选列表';
      return valid;
    }
    function restore({reset = false} = {}) {
      const current = getObject()?.id || '';
      if (reset && previous !== undefined && current !== previous) {
        if (previous) model.value = channel.value = standard.value = '';
        provider.value = '';
      }
      previous = current;
      lastChannel = normalized();
      generation++;
      fetched = [];
      close();
      message('');
      fetching = false;
      if (!updateDiscovery()) message('请检查渠道号，最多 128 位，支持字母、数字和 - _ . :');
      discover.textContent = '获取模型列表';
      q('#channels-' + side).replaceChildren(...routes().filter(r => r.channel)
        .map(r => new Option(r.provider_name, r.channel)));
      q('#standards-' + side).replaceChildren(...prefs.standards.map(s => new Option(s, s)));
      if (!provider.value) provider.value = supplier();
      supplierNote();
      classify(!!standard.value);
      const latest = history().slice(0, 2);
      recent.hidden = !latest.length;
      recent.replaceChildren('最近使用', ...latest.map(row => button(row.model)));
    }

    discover.onclick = async () => {
      const current = getObject();
      if (!current || state.replay) return;
      const seq = ++generation;
      fetching = true;
      updateDiscovery();
      close();
      message('正在获取模型列表…');
      try {
        const reply = await api('/objects/' + encodeURIComponent(current.id) + '/models', 'POST',
          {channel:normalized(), object_updated:current.updated});
        if (seq !== generation) return;
        fetched = reply.models;
        discover.textContent = '刷新模型列表';
        message(fetched.length ? '已获取 ' + fetched.length + ' 个模型，请选择本次请求模型。' : '未返回候选模型，可直接输入。');
        if (fetched.length) open();
      } catch (error) {
        if (seq === generation) message(error.message);
      } finally {
        if (seq === generation) {
          fetching = false;
          updateDiscovery();
        }
      }
    };
    search.oninput = list;
    expand.onclick = () => choices.hidden ? open() : close();
    document.addEventListener('click', e => { if (!block.contains(e.target)) close(); });
    block.addEventListener('focusout', e => { if (!block.contains(e.relatedTarget)) close(); });
    block.addEventListener('keydown', e => {
      if (e.isComposing) return;
      if (e.key === 'Escape' && !choices.hidden) { close(); model.focus(); }
      if (e.key === 'ArrowDown' && e.target === model) { e.preventDefault(); open(); }
      else if (e.key === 'ArrowDown' && e.target === search) { e.preventDefault(); rows.firstElementChild?.focus(); }
      else if (rows.contains(e.target) && ['ArrowUp','ArrowDown'].includes(e.key)) {
        e.preventDefault();
        if (e.key === 'ArrowUp') (e.target.previousElementSibling || search).focus();
        else e.target.nextElementSibling?.focus();
      }
    });
    useRequest.onclick = () => {
      standard.value = model.value.trim();
      standard.dispatchEvent(new Event('input', {bubbles:true}));
      standard.dispatchEvent(new Event('change', {bubbles:true}));
    };
    model.addEventListener('input', () => { classify(); close(); message(''); });
    standard.addEventListener('input', () => classify(true));
    provider.addEventListener('input', supplierNote);
    channel.addEventListener('input', () => {
      if (normalized() === lastChannel) return;
      provider.value = model.value = standard.value = '';
      restore();
    });
    channel.addEventListener('change', () => { channel.value = normalized(); });
    return {restore,updateDiscovery};
  }

  const a = config('a', () => state.replay?.object || byId(state.connectionId), q('#th-model'),
    q('#th-standard-model'), q('#th-provider-name'), q('#th-channel'));
  const b = config('b', () => state.replay?.target_b || byId(targetB().object_id), q('#interface-model-b'),
    q('#interface-standard-b'), q('#interface-provider-b'), q('#interface-channel-b'));
  return {
    a, b,
    setExclusive(value) {
      if (exclusive === value) return;
      exclusive = value;
      a.updateDiscovery();
      b.updateDiscovery();
    },
    async reload(initial) {
      const id = ++reloadId;
      const response = initial ?? await api('/targets');
      if (id !== reloadId) return;
      prefs = response;
      a.restore({reset:true});
      b.restore({reset:true});
    },
    validate(body) {
      const direct = !!body.target_b;
      function check(label, item, provider) {
        if (!item.object_id || !item.model) throw new Error(label + '请选择测试对象并填写请求模型');
        if (!provider) throw new Error(label + '请填写供应商名称');
        if (!item.standard_model) throw new Error(label + '请确认标准模型，可直接输入新名称');
      }
      check(direct ? '平台 A · ' : '', body, body.options['provider-name']);
      if (direct) check('平台 B · ', body.target_b, body.target_b.provider_name);
    },
  };
};
