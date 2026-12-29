/* Local usage views. Gateway and client observations are separate accounting scopes. */
(() => {
  'use strict';
  const labels = { both: '两台 Mac', book: 'MacBook Pro', mini: 'Mac mini' };
  const routes = {
    tailscale: 'Tailscale 探针', tailscale_http: 'Tailscale 探针', tailscale_ssh: 'Tailscale SSH',
    ssh_lan: '雷雳 SSH', thunderbolt: '雷雳 SSH', thunderbolt_ssh: '雷雳 SSH', thunderbolt_http: '雷雳直连探针',
  };
  const periods = { day: '今天', week: '近 7 天', '30d': '近 30 天', '90d': '近 90 天', month: '本月', all: '近一年', custom: '自选日期' };
  const modes = { gateway: '网关计量', activity: '工具活动', sessions: '今日会话', archived_sessions: '历史会话' };
  const tools = { codex: 'Codex', workbuddy: 'WorkBuddy', hermes: 'Hermes', dsh: 'DeepSeek Harness', claude: 'Claude Code', openclaw: 'OpenClaw', cursor: 'Cursor', codebuddy: 'CodeBuddy', opencode: 'OpenCode', gemini: 'Gemini CLI', grok: 'Grok', trae: 'TRAE' };
  const scanStatus = { ok: '可用', missing: '采集器缺失', unreadable: '读取失败', retention_error: '历史写入失败' };
  const metrics = ['tokens', 'cost_usd', 'input', 'cache_read', 'cache_write', 'output', 'messages'];
  const n = new Intl.NumberFormat('zh-CN');
  const compact = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 2 });
  const money = (x) => Number.isFinite(x) ? '$' + x.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 5 }) : '—';
  const num = (x, fmt = n) => Number.isFinite(x) ? fmt.format(x) : '—';
  const routeLabel = (r) => routes[r] || '未知链路';

  function dateRange(date, period) {
    if (period === 'day') return date;
    if (period === 'month') return date.slice(0, 7) + '-01';
    const days = { week: 6, '30d': 29, '90d': 89, all: 364 };
    return new Date(Date.parse(date + 'T00:00:00Z') - (days[period] || 0) * 86400000).toISOString().slice(0, 10);
  }

  function aggregate(rows, fields) {
    const result = {};
    for (const field of fields) {
      result[field] = rows.length && rows.every((row) => Number.isFinite(row[field]))
        ? rows.reduce((sum, row) => sum + row[field], 0) : null;
    }
    return result;
  }

  function data(payload, f) {
    if (!payload || !payload.date) return { available: [], rows: [] };
    const start = f.period === 'custom' ? f.start : dateRange(payload.date, f.period);
    const end = f.period === 'custom' ? f.end : payload.date;
    const available = Object.entries(payload.devices || {}).flatMap(([host, d]) => {
      if (f.host !== 'both' && f.host !== host) return [];
      return (d[f.mode] || []).filter((r) =>
        f.mode === 'sessions' || (r.date >= start && r.date <= end))
        .map((r) => ({ ...r, host, stale: !!d.stale }));
    });
    const rows = available.filter((r) => (!f.tool || r.tool === f.tool) && (!f.model || r.model === f.model)
      && (!f.project || r.project === f.project));
    return { available, rows, start, end };
  }

  function choices(label, key, values, current, esc) {
    return '<label class="monitor-filter"><span>' + label + '</span><select data-monitor-filter="' + key + '" aria-label="' + label + '">' +
      Object.entries(values).map(([k, v]) => '<option value="' + esc(k) + '"' + (k === current ? ' selected' : '') + '>' + esc(v) + '</option>').join('') + '</select></label>';
  }

  function optionRows(rows, field, name) {
    const values = [...new Set(rows.map((r) => r[field]).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
    return Object.fromEntries([['', '全部'], ...values.map((v) => [v, name ? name[v] || v : v])]);
  }

  function rank(rows, field, name, icon) {
    const groups = new Map();
    for (const r of rows) {
      const key = r[field];
      if (!Number.isFinite(r.tokens) || !key) continue;
      groups.set(key, (groups.get(key) || 0) + r.tokens);
    }
    return [...groups.entries()].sort((a, b) => b[1] - a[1]).map(([k, value]) =>
      ({ label: name?.[k] || k, value, display: num(value, compact), icon: icon?.(k), glyph: field === 'host' ? 'monitor' : 'cpu' }));
  }

  function heatmap(rows, start, end, esc) {
    if (!rows.length || !start || !end) return '<p class="muted">这个范围暂无已观测活动。</p>';
    const counts = new Map();
    for (const row of rows) {
      if (Number.isFinite(row.tokens)) counts.set(row.date, (counts.get(row.date) || 0) + row.tokens);
    }
    const max = Math.max(1, ...counts.values());
    const days = [];
    for (let i = Date.parse(start); i <= Date.parse(end); i += 86400000) days.push(new Date(i).toISOString().slice(0, 10));
    const short = days.length <= 34;
    return '<div class="monitor-heat ' + (short ? 'short' : '') + '" aria-label="每日用量图">' + days.map((day) => {
      const v = counts.get(day);
      const alpha = v == null ? 0 : v > 0 ? Math.max(0.18, Math.sqrt(v / max)) : .08;
      const title = day + ' · ' + (v == null ? '无观测' : num(v) + ' Token');
      return '<div class="monitor-heat-cell' + (v != null ? ' sampled' : '') + '" style="--amount:' + alpha + '" title="' + esc(title) + '"' +
        (short ? ' data-day="' + day.slice(-2) + '"' : '') + ' aria-label="' + esc(title) + '"></div>';
    }).join('') + '</div><div class="monitor-chart-dates muted"><span>' + start + '</span><span>' + end + '</span></div>';
  }

  function render(payload, f, esc, bars, icons, dateForm = '') {
    if (!payload) return '<div class="loading-state">正在汇集两台 Mac 的用量…</div>';
    const devices = payload.devices && typeof payload.devices === 'object' ? payload.devices : {};
    const { available, rows, start, end } = data(payload, f);
    const detailed = f.mode.includes('sessions');
    const totals = aggregate(rows, metrics);
    const counts = Object.entries(devices).map(([host, d]) => {
      const state = f.mode === 'gateway' ? d.gateway_state : d.scanner_state;
      return '<div class="monitor-source"><strong>' + labels[host] + '</strong><span>' +
        esc(d.stale ? '最后可用快照' : scanStatus[state] || (d.error ? '暂不可达' : '未采集')) +
        (d.collected_at ? ' · ' + esc(d.collected_at.replace('T', ' ').slice(0, 19)) : '') +
        (d.transport ? ' · ' + esc(routeLabel(d.transport)) : '') + '</span></div>';
    }).join('');
    const input = totals.input === null ? null : totals.input + totals.cache_read + totals.cache_write;
    const cacheRate = input > 0 && [totals.cache_read, totals.cache_write].every(Number.isFinite) ? totals.cache_read / input * 100 : null;
    const timed = aggregate(rows.filter((r) => r.timed_ms > 0 && Number.isFinite(r.timed_tokens)), ['timed_tokens', 'timed_ms']);
    const speed = timed.timed_ms > 0 ? timed.timed_tokens / (timed.timed_ms / 1000) : null;
    const asr = devices.book?.asr_scope;
    const asrWindow = f.period === 'day' ? 'asr_today' : f.period === 'week' ? 'asr_7d' : '';
    const asrRows = asr && typeof asr.date === 'string' && asr.date === payload.date && asr.devices && typeof asr.devices === 'object' && asrWindow
      ? Object.entries(asr.devices).filter(([host]) => f.host === 'both' || f.host === host)
      : [];
    const limitRows = Object.entries(devices).flatMap(([host, d]) => {
      if (f.host !== 'both' && host !== f.host) return [];
      return (d.limits || []).map((row) => {
        const reset = row.reset_epoch ? new Date(row.reset_epoch * 1000) : null;
        const expired = reset && reset.valueOf() < Date.now();
        const resetLabel = reset && Number.isFinite(reset.valueOf()) ? reset.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '未知';
        return '<div class="monitor-limit"><b>' + esc(labels[host] + ' · Codex ' + row.provider) + '</b><span>' +
          (expired || d.stale ? '快照已过期' : '剩余 ' + num(row.remaining_pct) + '%') +
          '</span><span>' + num(row.window_min) + ' 分钟窗口 · 重置 ' + esc(resetLabel) + '</span></div>';
      });
    });
    const table = rows.slice().sort((a, b) => (b.date || '').localeCompare(a.date || '') || (b.tokens || 0) - (a.tokens || 0)).slice(0, 100);
    const cards = [
      ['Token', num(totals.tokens, compact), '按当前来源统计'],
      ['估算费用', money(totals.cost_usd), 'USD · 来源记录'],
      ['缓存命中率', cacheRate !== null ? cacheRate.toFixed(1) + '%' : '—', num(totals.cache_read, compact) + ' 缓存读取 Token'],
      [f.mode === 'gateway' ? '网关请求' : '客户端消息', num(totals.messages), speed !== null ? speed.toFixed(1) + ' Token/秒（已测生成）' : '来源可用时显示速率'],
    ];
    const title = f.mode === 'gateway' ? '两台机器各自的网关请求' : detailed ? '会话和项目标识已脱敏' : '原生工具记录及历史归档';
    return '<section class="monitor-page"><header class="monitor-header"><div><h1>用量监控</h1><p class="muted">' + title + '</p></div>' +
      '<div class="monitor-source-list">' + counts + '</div></header><div class="monitor-controls">' +
      choices('数据来源', 'mode', modes, f.mode, esc) + choices('设备', 'host', labels, f.host, esc) +
      (f.mode === 'sessions' ? '' : choices('时间', 'period', periods, f.period, esc)) +
      choices('工具', 'tool', optionRows(available, 'tool', tools), f.tool, esc) +
      choices('模型', 'model', optionRows(available, 'model'), f.model, esc) +
      (detailed ? choices('项目', 'project', optionRows(available, 'project'), f.project, esc) : '') +
      '<div class="monitor-export"><button class="btn sm" data-jump-tab="gw-pricing">模型单价</button>' +
      '<button class="btn sm" data-monitor-export="csv">导出 CSV</button><button class="btn sm" data-monitor-export="json">JSON</button></div></div>' + dateForm +
      '<div class="monitor-metrics">' + cards.map(([label, value, tip]) =>
        '<div class="ccs-card monitor-metric"><span class="muted">' + esc(label) + '</span><strong>' + esc(value) + '</strong><span class="muted">' + esc(tip) + '</span></div>').join('') + '</div>' +
      '<div class="ccs-card monitor-panel"><h2>' + (detailed ? '活动拆分' : '每日活动') + '</h2>' +
      (detailed ? '' : heatmap(rows, start, end, esc)) +
      '<div class="monitor-breakdown"><span>新输入 <b>' + num(totals.input) + '</b></span><span>缓存写入 <b>' + num(totals.cache_write) +
      '</b></span><span>输出 <b>' + num(totals.output) + '</b></span><span>缓存读取 <b>' + num(totals.cache_read) + '</b></span></div></div>' +
      '<div class="monitor-ranks"><div class="ccs-card monitor-panel"><h2>设备</h2>' + bars(rank(rows, 'host', labels), 2) +
      '</div><div class="ccs-card monitor-panel"><h2>工具</h2>' + bars(rank(rows, 'tool', tools, icons), 8) +
      '</div><div class="ccs-card monitor-panel"><h2>模型</h2>' + bars(rank(rows, 'model'), 8) + '</div></div>' +
      (asrRows.length ? '<div class="ccs-card monitor-panel"><h2>语音转写</h2><div class="monitor-breakdown">' + asrRows.map(([host, d]) => {
        const r = d[asrWindow] || {};
        return '<span>' + labels[host] + ' · ' + num(r.calls) + ' 次 · ' + num(r.duration_sec) + ' 秒 · ' +
          (r.est_cost_cny != null ? '估算 ¥' + r.est_cost_cny.toFixed(2) : '费用未知') + '</span>';
      }).join('') + '</div></div>' : '') +
      '<div class="ccs-card monitor-panel"><h2>本机额度快照</h2>' +
      (limitRows.length ? '<div class="monitor-limit-list">' + limitRows.join('') + '</div>' :
        '<p class="muted">所选设备暂无可读的账户额度。账户快照按设备展示。</p>') + '</div>' +
      '<div class="ccs-card monitor-panel"><h2>明细 <span class="muted">' + rows.length + ' 项</span></h2><div class="monitor-table"><table><thead><tr>' +
      ['日期', '设备', '工具', '模型', ...(detailed ? ['会话', '项目'] : []), 'Token', '缓存读取', '估算费用', '来源']
        .map((s) => '<th>' + s + '</th>').join('') + '</tr></thead><tbody>' + table.map((r) => '<tr>' +
      [r.date || '—', labels[r.host], tools[r.tool] || r.tool, r.model, ...(detailed ? [r.session || '—', r.project || '—'] : []),
        num(r.tokens), num(r.cache_read), money(r.cost_usd),
        (({ archive: '日归档', client_live: '客户端', gateway: '网关', session_archive: '会话归档' })[r.origin] || '历史采样') + (r.stale ? ' · 旧数据' : '')]
        .map((v) => '<td>' + esc(v) + '</td>').join('') + '</tr>').join('') +
      '</tbody></table></div>' + (table.length ? '' : '<p class="muted">没有符合条件的记录。</p>') +
      (rows.length > table.length ? '<p class="muted">显示最近 100 项，导出可查看全部匹配记录。</p>' : '') + '</div></section>';
  }

  function exportData(payload, filters, kind) {
    const { rows } = data(payload, filters);
    const fields = ['date', 'host', 'tool', 'model', 'project', 'session', ...metrics, 'origin', 'stale'];
    const csvCell = (value) => {
      const text = String(value ?? '');
      const safe = /^[=+\-@\t\r\n]/.test(text) ? "'" + text : text;
      return '"' + safe.replace(/"/g, '""') + '"';
    };
    const content = kind === 'csv'
      ? '\uFEFF' + [fields, ...rows.map((r) => fields.map((k) => r[k]))].map((line) => line.map(csvCell).join(',')).join('\r\n')
      : JSON.stringify({ date: payload?.date, filters, rows }, null, 2);
    const filename = '模型用量-' + (payload?.date || 'export') + '.' + kind;
    const native = window.webkit?.messageHandlers?.cockpit;
    if (native) {
      native.postMessage({ action: 'export-monitor', filename, content });
      return;
    }
    const url = URL.createObjectURL(new Blob([content], { type: kind === 'csv' ? 'text/csv;charset=utf-8' : 'application/json' }));
    const a = Object.assign(document.createElement('a'), { href: url, download: filename });
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  function hardwareRows(h, esc, host) {
    const value = (key, unit) => Number.isFinite(h[key]) ? num(h[key]) + ' ' + unit : '未采集';
    const rows = [['GPU / 交换空间', value('gpu_pct', '%') + ' · ' + value('swap_used_gb', 'GB')],
      ['温度 / 风扇转速', value('temperature_c', '°C') + ' · ' + value('fan_rpm', 'RPM')],
      ['系统热压力 / 功耗', (({ 0: '正常', 1: '中等', 2: '偏高', 3: '严重' })[h.thermal_state] || '未知') + ' · ' + value('power_w', 'W')]];
    const history = Array.isArray(h.history) ? h.history : [];
    const charts = [['处理器', 'cpu_pct', '%'], ['温度', 'temperature_c', '°C'], ['风扇', 'fan_rpm', 'RPM']].map(([label, key, unit]) => {
      const slice = history.slice(-28);
      const samples = slice.map((r) => r[key]);
      const observed = samples.filter(Number.isFinite);
      if (!observed.length) return '';
      const max = Math.max(1, ...observed);
      const latest = observed[observed.length - 1];
      return '<div class="monitor-mini-chart" data-mini-chart="' + esc(key) + '"><div class="monitor-mini-head"><span>' + label + ' · 最近 ' + observed.length + ' 个读数</span><b class="monitor-mini-val mono" data-mini-readout>最新 ' + num(latest) + ' ' + unit + '</b></div><div class="monitor-mini-bars">' +
        slice.map((row) => {
          const v = row[key];
          const rawTs = row.ts ? String(row.ts).replace('T', ' ').trim() : '';
          const ts = rawTs.length >= 16 ? rawTs.slice(11, 19) : rawTs;
          return Number.isFinite(v)
            ? '<i tabindex="0" style="height:' + Math.max(5, Math.round(v / max * 100)) + '%" data-val="' + esc(num(v)) + '" data-unit="' + esc(unit) + '" data-label="' + esc(label) + '" data-ts="' + esc(ts) + '" aria-label="' + esc(label + ' ' + num(v) + ' ' + unit + (ts ? ' ' + ts : '')) + '"></i>'
            : '<i class="missing" data-missing="1" data-ts="' + esc(ts) + '"></i>';
        }).join('') + '</div></div>';
    });
    return rows.map(([label, val], index) => '<div class="row-item"><span class="muted">' + label +
      '</span><span class="mono"' + (host && index === 1 ? ' data-live-sensors="' + esc(host) + '"' : '') + '>' + esc(val) + '</span></div>' +
      (host && index === 1 ? '<div class="row-item"><span class="muted-sm">传感器采集时间</span><span class="mono muted-sm" data-live-sensor-time="' + esc(host) + '">' + esc((h.sensor_sampled_at || '未记录') + ({ifan_last_observation:' · iFan 上次读取', apple_smc:' · SMC', read_failed:' · 读取失败', collector_unavailable:' · 未采集'}[h.sensor_state] || '')) + '</span></div>' : '')).join('') + charts.join('');
  }

  window.FleetMonitor = { render, routeLabel, hardwareRows, exportData };
})();
