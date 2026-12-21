// Queue order and eligibility belong to the server. Show the same state in every view.
window.TVVTaskQueue = function({q,esc,tasks,statusNames,taskModelLabel,taskTargetSummary,providerExtra,duration,formatBytes}) {
  const active = t => t.status === 'running' || t.status === 'queued';
  const modes = {consistency:'接口一致性',eval:'效果评测',perf:'性能压测'};
  const position = t => Number.isInteger(t.queue_position) && t.queue_position > 0 ? t.queue_position : null;
  const reason = t => t.queue_reason || '等待调度';
  function label(t) {
    if (t.status === 'queued') return '排队中' + (position(t) ? ' #'+position(t) : '');
    if (t.starting) return t.startup_wait ? '等待资源' : '启动中';
    if (t.paused) return '已暂停';
    if (t.startup_failed) return '启动失败';
    return statusNames[t.status] || t.status;
  }
  function badge(t) {
    return `<span class="th-task-badge" data-status="${esc(t.paused ? 'paused' : t.status)}">${esc(label(t))}</span>`;
  }

  function actions(t, detail=false) {
    const button = (name,text,id=name,danger=false) => {
      const cls = (detail?'th-link-button':'th-task-action') + (danger?' th-task-delete':'');
      const anchor = detail ? ` id="web-task-${id}"` : '';
      return `<button type="button" class="${cls}"${anchor} data-${name}="${esc(t.id)}">${text}</button>`;
    };
    if (t.status === 'queued') return button('cancel-task','取消排队','cancel',true);
    if (t.status === 'running') {
      const pause = t.spec.mode === 'consistency' || t.starting ? '' :
        t.paused ? button('resume-task','恢复','pause') : button('pause-task','暂停','pause');
      return pause + button('stop-task','终止','stop',true);
    }
    return (t.can_continue ? button('continue-task',detail?'继续执行':'继续','continue') : '') +
      (t.can_retry_failed ? button('retry-failed',detail?'补跑失败样本':'补跑失败') : '');
  }

  function waiting(t, compact) {
    const elapsed = duration(t.waiting_seconds);
    if (compact) return `<div class="tq-summary th-small">${esc(reason(t))} · 已等待 ${esc(elapsed)}</div>`;
    const ahead = position(t) ? position(t)-1 : '—';
    return `<div class="tq-queue">
      <h3>正在等待执行</h3>
      <dl>
        <div><dt>前方排队</dt><dd>${ahead} 个任务</dd></div>
        <div><dt>已等待</dt><dd>${esc(elapsed)}</dd></div>
        <div><dt>等待原因</dt><dd>${esc(reason(t))}</dd></div>
      </dl>
      <p class="th-small">任务按提交顺序自动开始。${t.queued_resume?'取消排队会保留先前的中断记录。':''}</p>
    </div>`;
  }

  function summary(t) {
    if (t.status === 'queued') return esc(reason(t)) + ' · 已等待 ' + esc(duration(t.waiting_seconds));
    if (t.starting) return esc(t.startup_wait || '执行前检查中');
    const p = t.progress;
    const parts = [p?.context,p?.stage];
    if (Number.isFinite(p?.percent)) parts.push(p.percent + '%');
    if (t.spec.mode === 'perf') parts.push('独占运行');
    return esc(parts.filter(Boolean).join(' · ') || '等待进度更新');
  }
  function identity(t) {
    const request = t.spec.target_b || t.spec.options || {};
    const supplier = providerExtra(t.spec.target_b ? request.provider_name : request['provider-name'],
      t.target_b?.name || t.object.name, t.spec.target_b?.model || t.spec.model);
    const details = [taskTargetSummary(t),supplier,request.channel && '渠道 '+request.channel,
      modes[t.spec.mode],t.retest_of && '复测','#'+t.id.slice(0,8)];
    return `<button type="button" class="th-task-action" data-live-task="${esc(t.id)}">${esc(taskModelLabel(t))}</button>
      <div class="th-small">${esc(details.filter(Boolean).join(' · '))}</div>`;
  }
  function renderList(host, markup) {
    // Preserve keyboard navigation across the 2-second task poll.
    const id = host.contains(document.activeElement) && document.activeElement.dataset.liveTask;
    host.innerHTML = markup;
    if (id) host.querySelector('[data-live-task="'+CSS.escape(id)+'"]')?.focus({preventScroll:true});
  }
  const toggle = q('#web-queue-toggle');
  toggle.addEventListener('click',()=>{
    toggle.setAttribute('aria-expanded',String(toggle.getAttribute('aria-expanded') !== 'true'));
    render();
  });
  function render() {
    const running = tasks().filter(t=>t.status==='running');
    const queued = tasks().filter(t=>t.status==='queued').sort((a,b)=>a.queue_position-b.queue_position);
    const all = [...running,...queued];
    const paused = running.filter(t=>t.paused).length;
    const heading = [`${running.length-paused} 个运行中`, paused && `${paused} 个已暂停`,
      `${queued.length} 个排队中`].filter(Boolean).join(' · ');
    q('#web-active-task').hidden = !all.length;
    q('#web-active-task-name').textContent = heading;
    const limit = Math.max(1,3-running.length);
    toggle.hidden = queued.length <= limit;
    if (toggle.hidden) toggle.setAttribute('aria-expanded','false');
    const expanded = toggle.getAttribute('aria-expanded') === 'true';
    toggle.textContent = expanded ? '收起' : '查看全部任务（'+all.length+'）';
    const visible = expanded ? all : [...running,...queued.slice(0,limit)];
    renderList(q('#web-active-task-progress'),visible.map(t=>`<div class="tq-line">
      <div>${identity(t)}</div>${badge(t)}<span class="th-small">${summary(t)}</span>
    </div>`).join(''));

    q('#web-sys-task-count').textContent = all.length ? heading : '';
    renderList(q('#web-sys-tasks'),all.length ? `<table><thead><tr><th>任务</th><th>状态</th><th>CPU</th><th>内存</th><th>进度 / 等待原因</th></tr></thead><tbody>${
      all.map(t=>{
        const cpu = t.resources?.cpu_percent, mem = t.resources?.rss_bytes;
        return `<tr><td>${identity(t)}</td><td>${badge(t)}</td>
          <td>${Number.isFinite(cpu) ? cpu.toFixed(1)+'%' : '—'}</td>
          <td>${Number.isFinite(mem) ? formatBytes(mem) : '—'}</td><td>${summary(t)}</td></tr>`;
      }).join('')}</tbody></table>` : '<p class="th-note">暂无运行中或排队中的任务。</p>');
    q('#web-sys-task-note').hidden = !running.length;
  }
  return {active,label,badge,actions,waiting,render};
};
