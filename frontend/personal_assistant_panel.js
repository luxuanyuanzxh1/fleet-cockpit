/* Mini status belongs to the selected agent subview only. */
(() => {
  'use strict';

  let panel = null;
  let read = null;
  let timer = null;
  let cache = null;
  let readAt = 0;
  let failed = false;
  let busy = false;
  let receipt = '';
  const actions = {
    ping_xiaodou: '测试小豆连接',
    refresh_status: '更新 Mini 快照',
    run_content_harvest: '运行内容采集',
    reconnect_feishu_ws: '重启 Mini 助理',
  };
  const esc = value => String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const count = n => Number.isInteger(n) && n >= 0 ? n : '—';
  const label = value => typeof value === 'string' && value.trim() ? esc(value.trim()) : '待核验';
  const statusLabel = value => {
    const names = { healthy: '正常', running: '运行中', updated: '已更新', latest: '已是最新',
      connected: '已连接', stopped: '已停止', failed: '失败', pending: '待处理',
      disabled: '已停用', skipped: '已跳过', offline: '离线', ok: '正常', no_update: '无需更新' };
    return Object.hasOwn(names, value) ? names[value] : label(value);
  };
  const time = stamp => {
    const t = Date.parse(stamp);
    if (!Number.isFinite(t)) return '时间未知';
    return new Date(t).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit',
      day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  };
  const visible = () => Boolean(panel?.isConnected && !document.hidden);

  function render() {
    if (!visible()) return;
    const data = cache;
    const age = Date.now() - Date.parse(data?.updated_at);
    const stale = failed || !Number.isFinite(age) || age < -30000 || age > 1200000;
    const old = new Set(Array.from(panel.querySelectorAll('details[open]'), d => d.dataset.section));
    const active = panel.contains(document.activeElement) && document.activeElement;
    const key = active?.dataset?.paAct || (active?.tagName === 'SUMMARY' && active.parentElement?.dataset.section);
    const disclosure = (key, title, body) => `<details data-section="${key}" ${old.has(key) ? 'open' : ''}>
      <summary>${title}</summary>${body}</details>`;
    const status = failed ? '读取失败' : !data ? '正在读取' : stale ? '仅供回看' : '最近采样';
    const header = `<div class="pa-top">
      <h2>Mini 个人助理</h2>
      <span class="${stale ? 'wb-uncertain' : 'muted-sm'}">${status}${data ? ' · ' + time(data.updated_at) : ''}</span>
      <button type="button" class="btn sm" data-pa-act="read">刷新</button></div>`;
    const receiptArea = `<div class="pa-receipt" role="status">${esc(receipt)}</div>`;
    if (!data) {
      panel.innerHTML = header + receiptArea + (failed ? '<p class="muted-sm">暂无可用快照，请稍后刷新。</p>' : '');
      return;
    }

    const h = data.hermes || {};
    const a2a = data.xiaodou_a2a || {};
    const harvest = data.content_harvest || {};
    const platforms = Array.isArray(data.platforms) ? data.platforms.filter(p => p?.name) : [];
    const level = p => ['ok','connected','running'].includes(p.status) ? 'ok' :
      p.status === 'needs_auth' ? 'auth' : 'review';
    const labels = { ok: '已连接', auth: '待授权', review: '待核验' };
    const segments = Object.keys(labels).map(k => [k, platforms.filter(p => level(p) === k).length]);
    const platformSummary = platforms.length ? `
      <div class="pa-meter" aria-hidden="true">${segments.map(([k,n]) =>
        n ? `<span class="pa-${k}" style="flex:${n}"></span>` : '').join('')}</div>
      <div class="pa-key">${segments.map(([k,n]) => `<span><i class="pa-${k}"></i>${labels[k]} <b>${n}</b></span>`).join('')}</div>` : '';
    const chips = platforms.map(p => `<span class="pa-platform"><b>${esc(p.name)}</b><small>${labels[level(p)]}</small></span>`).join('');
    const tiers = [['L0', '自动处理'], ['L1', '重要提醒'], ['L2', '合并简报'], ['L3', '归档']];
    const taskViews = tiers.map(([k, name]) => {
      const group = data.layered_tasks?.[k];
      const rows = Array.isArray(group) ? group.filter(t => t?.name) : [];
      const cnt = data.tier_counts?.[k] || {};
      const legend = `${name}　${count(cnt.active)} / ${count(cnt.total)}`;
      return disclosure(k, legend, rows.length ? `<ul>${rows.map(t =>
        `<li><span>${esc(t.name)}</span><small>${t.enabled === false ? '停用' : label(t.schedule || t.last_status)}</small></li>`).join('')}</ul>` :
        '<p class="muted-sm">暂无任务明细</p>');
    }).join('');
    const metrics = [
      ['Hermes 网关', statusLabel(h.gateway_state)], ['主模型', label(h.primary_model)],
      ['小豆协作桥', a2a.bridge_ok === true ? '可达' : a2a.bridge_ok === false ? '未连通' : '待核验'],
      ['飞书长连接', statusLabel(data.feishu_ws_watchdog?.feishu_state || data.feishu_ws_watchdog?.status)],
      ['内容源', `${count(harvest.sources_ok)} / ${count(harvest.sources_total)}`],
      ['最近收集', time(data.task_intake?.last_checked)],
      ['版本', label(h.version)], ['自动更新', statusLabel(data.auto_update?.status)],
    ];
    panel.innerHTML = `${header}
      ${stale ? '<p class="wb-uncertain">以下是上次记录，当前连接状态待核验。</p>' : ''}
      <div class="pa-metrics">${metrics.map(([name,value]) =>
        `<div><span>${name}</span><strong>${value}</strong></div>`).join('')}</div>
      <div class="pa-columns">
        <div class="pa-section"><h3>平台接入</h3>${platformSummary}
          ${platforms.length ? disclosure('platforms', '平台明细 · ' + platforms.length, `<div class="pa-platforms">${chips}</div>`)
            : '<p class="muted-sm">暂无平台记录</p>'}</div>
        <div class="pa-section"><h3>分层任务 <small>启用 / 全部</small></h3>${taskViews}</div>
      </div>
      ${disclosure('actions', '手动操作', `<div class="pa-actions">${Object.entries(actions).map(([id, title]) =>
        `<button type="button" class="btn sm" data-pa-act="${id}" ${busy ? 'disabled' : ''}>${title}</button>`).join('')}</div>`)}
      ${receiptArea}`;
    if (key) {
      const target = Array.from(panel.querySelectorAll('[data-pa-act], details')).find(n =>
        n.dataset.paAct === key || n.dataset.section === key);
      (target?.tagName === 'DETAILS' ? target.querySelector('summary') : target)?.focus({ preventScroll: true });
    }
  }

  async function refresh(force = false) {
    clearTimeout(timer);
    if (!visible() || read) return;
    if (!force && cache && Date.now() - readAt < 60000) {
      render();
      timer = setTimeout(() => refresh(true), Math.max(1000, 60000 - (Date.now() - readAt)));
      return;
    }
    const controller = new AbortController();
    read = controller;
    const timeout = setTimeout(() => controller.abort(), 6000);
    try {
      const resp = await fetch('/api/personal-assistant/status', { cache: 'no-store', signal: controller.signal });
      const data = resp.ok && await resp.json();
      if (read !== controller || !visible()) return;
      const stamp = Date.parse(data?.updated_at);
      if (data?.ok !== true || !Number.isFinite(stamp) || stamp > Date.now() + 30000 ||
          (cache && stamp < Date.parse(cache.updated_at))) throw new Error();
      cache = data;
      readAt = Date.now();
      failed = false;
    } catch {
      if (read === controller) failed = true;
    } finally {
      clearTimeout(timeout);
      if (read === controller) {
        read = null;
        if (visible()) {
          render();
          timer = setTimeout(() => refresh(true), failed ? 20000 : 60000);
        }
      }
    }
  }

  async function click(event) {
    const action = event.target.closest('[data-pa-act]')?.dataset.paAct;
    if (action === 'read') return refresh(true);
    if (!Object.hasOwn(actions, action) || busy || !visible()) return;
    const warning = {
      run_content_harvest: '将在 Mini 上启动内容采集，并按原有设置向外推送。请确认本次需要立即执行。',
      reconnect_feishu_ws: '将重启 Mini 的 Hermes 网关，期间消息处理会短暂中断。',
    }[action];
    if (warning && !await window.FleetConfirmOperation?.(actions[action], warning)) return;
    if (!visible() || busy) return;
    busy = true;
    receipt = actions[action] + ' · 正在等待回执';
    render();
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 80000);
    try {
      const response = await fetch('/api/personal-assistant/action', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({action}), signal: controller.signal,
      });
      const result = await response.json();
      if (!response.ok || result?.ok !== true || result.action !== action) throw new Error();
      receipt = actions[action] + ' · 已收到执行回执，请核对快照时间';
    } catch {
      receipt = actions[action] + ' · 结果未确认，请先核对 Mini 状态';
    } finally {
      clearTimeout(timeout);
      busy = false;
      render();
      if (visible()) void refresh(true);
    }
  }

  function stopRead() {
    clearTimeout(timer);
    read?.abort();
    read = null;
  }

  function mount(element) {
    if (element === panel) return;
    panel?.removeEventListener('click', click);
    stopRead();
    panel = element;
    if (!panel) {
      cache = null;
      readAt = 0;
      failed = false;
      if (!busy) receipt = '';
      return;
    }
    panel.addEventListener('click', click);
    render();
    void refresh();
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stopRead();
    else if (visible()) void refresh(true);
  });
  window.FleetAssistant = { mount };
})();
