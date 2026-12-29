(function (root) {
  'use strict';

  const SENSITIVE_ROUTES = new Set(['billing-ledger', 'login-hub', 'bitwarden', 'otp']);
  const DEVICE_GROUPS = Object.freeze([
    Object.freeze({ id: 'hardware', label: '硬件' }),
    Object.freeze({ id: 'network', label: '网络' }),
    Object.freeze({ id: 'fan', label: '风扇' }),
    Object.freeze({ id: 'power', label: '电源与防休眠' }),
  ]);
  const TIME_RANGES = Object.freeze([
    Object.freeze({ id: 'live', label: '实时' }),
    Object.freeze({ id: '24h', label: '24 小时' }),
    Object.freeze({ id: '7d', label: '7 天' }),
    Object.freeze({ id: '30d', label: '30 天' }),
    Object.freeze({ id: '1y', label: '1 年' }),
  ]);
  const TASK_FILTERS = Object.freeze([
    Object.freeze({ id: 'all', label: '全部' }),
    Object.freeze({ id: 'running', label: '执行中' }),
    Object.freeze({ id: 'queued', label: '排队等待' }),
    Object.freeze({ id: 'approval', label: '待审批' }),
    Object.freeze({ id: 'done', label: '已完成 / 异常' }),
    Object.freeze({ id: 'unknown', label: '状态未知' }),
  ]);

  function esc(val) {
    return String(val ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtNum(val, suffix = '') {
    if (val === null || val === undefined || val === '') return '—';
    const num = Number(val);
    if (!Number.isFinite(num)) return '—';
    return `${num}${suffix}`;
  }

  function fmtMoney(val) {
    if (val === null || val === undefined || val === '') return '—';
    const num = Number(val);
    if (!Number.isFinite(num)) return '—';
    return `$${num.toFixed(2)}`;
  }

  function fmtCurrency(val, currency = 'USD') {
    if (val === null || val === undefined || val === '') return '—';
    const num = Number(val);
    if (!Number.isFinite(num)) return '—';
    const sym = String(currency || '').toUpperCase() === 'CNY' ? '¥' : '$';
    return `${sym}${num.toFixed(2)}`;
  }

  function renderErrorNote(msg) {
    return `<div class="v2-err-note" data-v2-error="1">${esc(msg)}</div>`;
  }

  function createV2ViewController({ win, doc, store, navigate, buildClassicUrl, formatZhTime, formatSourceName, controlClient, opsMod }) {
    let viewSeq = 0;
    let workbenchTimer = null;
    let workbenchSample = null;
    let activeAbort = null;
    let currentRouteId = 'overview';
    let activeChart = null;
    let activeResizeObserver = null;
    let echartsPromise = null;
    const scrollByKey = new Map();
    const viewState = {
      deviceHost: 'book',
      deviceGroup: 'hardware',
      devicePeriod: '24h',
      deviceRange: '24h',
      taskFilter: 'all',
      usageView: 'analytics',
      benchmarkView: 'studio',
      benchmarkDay: '',
      gatewayApp: '',
      lastData: null,
      lastError: null,
    };

    function classicHref(routeState) {
      if (typeof buildClassicUrl === 'function') return buildClassicUrl(routeState);
      const id = routeState?.id || 'overview';
      return `/?tab=${encodeURIComponent(id)}`;
    }

    function renderClassicLink(routeState, label = '前往完整经典功能') {
      return `<a class="v2-btn v2-btn-sm" data-v2-classic-link href="${esc(classicHref(routeState))}">${esc(label)}</a>`;
    }

    function renderOpFeedback(resourceKey) {
      const rec = controlClient?.getLastReceipt?.(resourceKey);
      if (!rec) {
        return `<div class="v2-op-feedback" data-v2-op-status="${esc(resourceKey)}" hidden></div>`;
      }
      const fmt = opsMod ? opsMod.formatOpStatus(rec) : { label: rec.status || '已记录', tone: 'warn', detail: rec.message || '', devicesText: '' };
      const verifyBtn = rec.status === 'unknown' && rec.op_id
        ? ` <button type="button" class="v2-btn v2-btn-sm" data-v2-verify-op="${esc(rec.op_id)}" data-v2-verify-key="${esc(resourceKey)}">复查回执</button>`
        : '';
      return `
        <div class="v2-op-feedback is-${esc(fmt.tone)}" data-v2-op-status="${esc(resourceKey)}" role="status">
          <strong>${esc(fmt.label)}</strong>
          <span>${esc(fmt.detail)}</span>
          ${fmt.devicesText ? `<span class="v2-op-devices">${esc(fmt.devicesText)}</span>` : ''}
          ${verifyBtn}
        </div>
      `;
    }

    function disposeChart() {
      if (activeResizeObserver) {
        try { activeResizeObserver.disconnect(); } catch (_) {}
        activeResizeObserver = null;
      }
      if (activeChart) {
        try { activeChart.dispose(); } catch (_) {}
        activeChart = null;
      }
    }

    function cancelInFlight() {
      if (workbenchTimer != null) win.clearTimeout(workbenchTimer);
      workbenchTimer = null;
      viewSeq += 1;
      if (activeAbort) {
        try { activeAbort.abort(); } catch (_) {}
        activeAbort = null;
      }
    }

    function clearSensitiveSurface(container) {
      if (SENSITIVE_ROUTES.has(currentRouteId)) {
        viewState.lastData = null;
        if (container) container.innerHTML = '';
      }
    }

    async function fetchChecked(url, signal) {
      try {
        const res = await win.fetch(url, signal ? { signal } : undefined);
        if (!res || !res.ok) {
          return { ok: false, data: null, error: `HTTP ${res ? res.status : 'ERR'}` };
        }
        const json = await res.json();
        if (json && typeof json === 'object' && json.ok === false) {
          return {
            ok: false,
            data: json,
            error: String(json.reason || json.error || '接口返回失败'),
          };
        }
        return { ok: true, data: json, error: null };
      } catch (err) {
        if (err && err.name === 'AbortError') throw err;
        return { ok: false, data: null, error: String(err?.message || '网络或读取失败') };
      }
    }

    async function ensureECharts() {
      if (win.echarts && typeof win.echarts.init === 'function') return win.echarts;
      if (!doc || typeof doc.createElement !== 'function' || !doc.head) return null;
      if (!echartsPromise) {
        echartsPromise = new Promise((resolve) => {
          const script = doc.createElement('script');
          script.src = '/vendor/echarts.min.js';
          script.async = true;
          script.onload = () => resolve(win.echarts || null);
          script.onerror = () => {
            echartsPromise = null;
            resolve(null);
          };
          doc.head.appendChild(script);
        });
      }
      return echartsPromise;
    }

    async function mountHistoryChart(container, points, seq) {
      disposeChart();
      const chartEl = container?.querySelector?.('[data-v2-chart="hw-history"]');
      if (!chartEl || !Array.isArray(points) || !points.length) return;
      const echarts = await ensureECharts();
      if (seq !== viewSeq || currentRouteId !== 'fleet' || viewState.deviceGroup !== 'hardware') return;
      if (!echarts || typeof echarts.init !== 'function') return;
      const inst = echarts.init(chartEl);
      activeChart = inst;
      const labels = points.map((p) => String(p.ts || p.ts_iso || p.hour_key || p.day_key || '').slice(-8));
      const cpu = points.map((p) => (p.cpu_pct ?? p.cpu_avg ?? null));
      const mem = points.map((p) => (p.memory_pct ?? p.mem_avg ?? null));
      inst.setOption({
        animation: false,
        grid: { left: 36, right: 16, top: 20, bottom: 26 },
        tooltip: { trigger: 'axis' },
        xAxis: { type: 'category', data: labels },
        yAxis: { type: 'value', min: 0, max: 100 },
        series: [
          { name: '处理器 %', type: 'line', showSymbol: false, data: cpu, connectNulls: false },
          { name: '内存 %', type: 'line', showSymbol: false, data: mem, connectNulls: false },
        ],
      });
      if (typeof win.ResizeObserver === 'function') {
        activeResizeObserver = new win.ResizeObserver(() => {
          try { inst.resize(); } catch (_) {}
        });
        activeResizeObserver.observe(chartEl);
      }
    }

    function deriveMobileDevices(netHub) {
      if (!netHub || typeof netHub !== 'object') return [];
      if (Array.isArray(netHub.mobiles)) return netHub.mobiles;
      if (Array.isArray(netHub.apple_devices)) return netHub.apple_devices;
      const peers = Array.isArray(netHub.tailscale?.peers) ? netHub.tailscale.peers : [];
      return peers
        .filter((p) => {
          if (!p || typeof p !== 'object') return false;
          const os = String(p.os || '').toLowerCase();
          const host = String(p.hostname || p.dns_name || '').toLowerCase();
          if (host.includes('macbook') || host.includes('mac-mini') || host.includes('macmini')) return false;
          return os === 'ios' || os === 'ipados' || os === 'android' || /iphone|ipad|watch/.test(host);
        })
        .map((p) => ({
          id: p.id || p.ip || p.hostname,
          name: p.hostname || p.dns_name || p.ip || '移动设备',
          last_seen_at: p.last_seen || null,
          capabilities: [p.os ? `${p.os}` : '', p.online ? `在线 · ${p.conn_mode || 'Tailscale'}` : '离线 · Tailscale 节点'].filter(Boolean),
        }));
    }

    function renderDeviceView(routeState, data) {
      const host = viewState.deviceHost;
      const group = viewState.deviceGroup;
      const period = viewState.devicePeriod;
      const devRes = data?.deviceDetailRes;
      const histRes = data?.historyRes;
      const fanRes = data?.fanRes;
      const sleeplessRes = data?.sleeplessRes;
      const netHubRes = data?.netHubRes;
      const dev = devRes?.data?.device || store.summary?.devices?.[host] || {};
      const metrics = dev.metrics || {};
      const reach = dev.reachability || {};
      const links = reach.links || {};
      const history = histRes?.data || {};
      const fan = fanRes?.data || {};
      const sleepless = sleeplessRes?.data || {};
      const netHub = netHubRes?.data || {};
      const mobiles = deriveMobileDevices(netHub);

      const hostTabs = ['book', 'mini'].map((h) => `
        <button type="button" class="v2-seg-btn ${host === h ? 'active' : ''}" data-dev-host="${h}">
          ${h === 'book' ? 'MacBook Pro' : 'Mac mini'}
        </button>
      `).join('');

      const groupTabs = DEVICE_GROUPS.map((g) => `
        <button type="button" class="v2-seg-btn ${group === g.id ? 'active' : ''}" data-dev-group="${g.id}">
          ${esc(g.label)}
        </button>
      `).join('');

      const rangeTabs = TIME_RANGES.map((r) => `
        <button type="button" class="v2-seg-btn ${period === r.id ? 'active' : ''}" data-dev-period="${r.id}" data-dev-range="${r.id}">
          ${esc(r.label)}
        </button>
      `).join('');

      let groupBody = '';
      if (group === 'hardware') {
        const pts = Array.isArray(history.points) ? history.points : [];
        const histBody = !histRes?.ok
          ? renderErrorNote(`读取硬件历史失败（${histRes?.error || '未知错误'}），与空记录区分显示。`)
          : pts.length
            ? `<div class="v2-chart-box" data-v2-chart="hw-history">已载入 ${pts.length} 个历史点</div>`
            : '<div class="v2-empty-note">该时间范围暂无有效历史样本</div>';
        groupBody = `
          ${devRes && !devRes.ok ? renderErrorNote(`设备实时详情读取失败（${devRes.error}），当前展示最近摘要。`) : ''}
          <div class="v2-kv-grid">
            <div class="v2-kv-cell"><span>处理器</span><strong class="v2-mono" data-v2-live="cpu_pct">${fmtNum(metrics.cpu_pct?.value, '%')}</strong></div>
            <div class="v2-kv-cell"><span>内存</span><strong class="v2-mono" data-v2-live="memory_pct">${fmtNum(metrics.memory_pct?.value, '%')}</strong></div>
            <div class="v2-kv-cell"><span>温度</span><strong class="v2-mono" data-v2-live="temperature_c">${fmtNum(metrics.temperature_c?.value, '°C')}</strong></div>
            <div class="v2-kv-cell"><span>温控状态</span><strong data-v2-live="thermal_guard">${dev.thermal_guard?.temperature_confirmed ? '温度已确认' : '温度未确认（保守限流）'}</strong></div>
          </div>
          <div class="v2-toolbar-row"><span class="v2-muted">历史趋势（按需加载）</span><div class="v2-seg" role="group" aria-label="时间范围">${rangeTabs}</div></div>
          ${history.precision_note ? `<div class="v2-muted">${esc(history.precision_note)}</div>` : ''}
          ${histBody}
        `;
      } else if (group === 'network') {
        const linkRows = Object.entries(links).map(([k, info]) => `
          <tr>
            <td>${esc(formatSourceName(k))}</td>
            <td>${esc(info?.status || 'unknown')}</td>
            <td class="v2-mono">${info?.latency_ms != null ? `${esc(info.latency_ms)} ms` : '—'}</td>
            <td>${esc(info?.detail || '—')}</td>
          </tr>
        `).join('');
        const matrix = Array.isArray(netHub.links_matrix) ? netHub.links_matrix : [];
        const matrixRows = matrix.map((m) => `
          <tr>
            <td>${esc(m.name || m.id || '线路')}</td>
            <td>${esc(m.status || 'unknown')}</td>
            <td>${esc(m.mode || '—')}</td>
            <td>${esc(m.detail || '—')}</td>
          </tr>
        `).join('');
        const hostWifi = host === 'mini' ? netHub.mini_wifi : netHub.book_wifi;
        const wifiLabel = hostWifi?.ssid || hostWifi?.interface || (hostWifi?.thunderbolt_up ? '雷雳桥接在线' : '未读取');
        const transportLabel = netHub.transport_mode?.mode || '—';
        const wifiKey = `${host}:wifi`;
        const wifiOn = hostWifi?.power_on ?? hostWifi?.on ?? (hostWifi?.ssid ? true : null);
        const wifiBusy = Boolean(controlClient?.isBusy?.(wifiKey));
        groupBody = `
          ${netHubRes && !netHubRes.ok ? renderErrorNote(`跨机网络中心读取失败（${netHubRes.error}）`) : ''}
          <div class="v2-kv-grid">
            <div class="v2-kv-cell"><span>下行速率</span><strong class="v2-mono" data-v2-live="down_kbps">${fmtNum(metrics.down_kbps?.value, ' KiB/s')}</strong></div>
            <div class="v2-kv-cell"><span>上行速率</span><strong class="v2-mono" data-v2-live="up_kbps">${fmtNum(metrics.up_kbps?.value, ' KiB/s')}</strong></div>
            <div class="v2-kv-cell"><span>探针可读</span><strong data-v2-live="probe_readable">${reach.probe_readable === true ? '可读' : reach.probe_readable === false ? '失败' : '待采集'}</strong></div>
            <div class="v2-kv-cell"><span>传输模式 / Wi-Fi</span><strong>${esc(`${transportLabel} · ${wifiLabel}`)}</strong></div>
          </div>
          <div class="v2-op-bar" aria-label="Wi-Fi 电源控制">
            <button type="button" class="v2-btn v2-btn-sm" data-v2-op="wifi:power" data-op-host="${esc(host)}" data-op-on="${wifiOn === true ? '0' : '1'}" ${wifiBusy ? 'disabled' : ''}>${wifiBusy ? '提交中…' : (wifiOn === true ? '关闭 Wi-Fi 电源' : '开启 Wi-Fi 电源')}</button>
          </div>
          ${renderOpFeedback(wifiKey)}
          <table class="v2-table" data-v2-net-matrix><thead><tr><th>跨机线路</th><th>状态</th><th>模式 / 时延</th><th>说明</th></tr></thead>
          <tbody>${matrixRows || linkRows || '<tr><td colspan="4" class="v2-muted">暂无跨机线路观测记录</td></tr>'}</tbody></table>
        `;
      } else if (group === 'fan') {
        const hostFan = fan?.[host] || fan?.devices?.[host] || {};
        const nq = fan?.night_quiet || {};
        const fanKey = `${host}:fan`;
        const nqKey = 'both:night-quiet';
        const fanBusy = Boolean(controlClient?.isBusy?.(fanKey) || controlClient?.isBusy?.('both:fan'));
        const nqBusy = Boolean(controlClient?.isBusy?.(nqKey));
        groupBody = `
          ${fanRes && !fanRes.ok ? renderErrorNote(`风扇状态读取失败（${fanRes.error}）`) : ''}
          <div class="v2-kv-grid">
            <div class="v2-kv-cell"><span>当前转速</span><strong class="v2-mono">${fmtNum(hostFan.rpm ?? metrics.fan_rpm?.value, ' RPM')}</strong></div>
            <div class="v2-kv-cell"><span>运行模式</span><strong>${esc(hostFan.mode_label || hostFan.mode || '待读取')}</strong></div>
            <div class="v2-kv-cell"><span>温度读数</span><strong class="v2-mono">${fmtNum(hostFan.temperature_c ?? metrics.temperature_c?.value, '°C')}</strong></div>
            <div class="v2-kv-cell"><span>温控保护</span><strong>${dev.thermal_guard?.temperature_confirmed ? '正常' : '保守保持'}</strong></div>
          </div>
          <div class="v2-op-bar" aria-label="风扇与夜间静音控制">
            <button type="button" class="v2-btn v2-btn-sm" data-v2-op="fan:system" data-op-host="${esc(host)}" ${fanBusy ? 'disabled' : ''}>系统自动</button>
            <button type="button" class="v2-btn v2-btn-sm" data-v2-op="fan:auto_curve" data-op-host="${esc(host)}" ${fanBusy ? 'disabled' : ''}>温控曲线</button>
            <button type="button" class="v2-btn v2-btn-sm" data-v2-op="fan:full_speed" data-op-host="${esc(host)}" ${fanBusy ? 'disabled' : ''}>全速散热</button>
            <button type="button" class="v2-btn v2-btn-sm" data-v2-op="fan:auto_curve" data-op-host="both" ${fanBusy ? 'disabled' : ''}>双机温控</button>
            <button type="button" class="v2-btn v2-btn-sm" data-v2-op="night_quiet:toggle" data-op-enabled="${nq.enabled ? '0' : '1'}" ${nqBusy ? 'disabled' : ''}>${nqBusy ? '提交中…' : (nq.enabled ? '关闭双机夜间静音' : '开启双机夜间静音')}</button>
          </div>
          ${renderOpFeedback(fanKey)}
          ${renderOpFeedback('both:fan')}
          ${renderOpFeedback(nqKey)}
          <div class="v2-actions-inline">${renderClassicLink(routeState, '前往完整风扇控制')}</div>
        `;
      } else {
        const slKey = 'book:sleepless';
        const slBusy = Boolean(controlClient?.isBusy?.(slKey));
        const isActive = sleepless.active === true;
        const lidDisabled = sleepless.power?.sleep_disabled === true;
        groupBody = `
          ${sleeplessRes && !sleeplessRes.ok ? renderErrorNote(`防休眠状态读取失败（${sleeplessRes.error}）`) : ''}
          <div class="v2-kv-grid">
            <div class="v2-kv-cell"><span>防休眠状态</span><strong>${esc(sleepless.mode_label || (sleepless.active === true ? '已开启' : sleepless.active === false ? '未开启' : '状态未知'))}</strong></div>
            <div class="v2-kv-cell"><span>合盖防休眠</span><strong>${sleepless.power?.sleep_disabled === true ? '已启用' : sleepless.power?.sleep_disabled === false ? '未启用' : '未知'}</strong></div>
            <div class="v2-kv-cell"><span>电量保护阈值</span><strong class="v2-mono">${fmtNum(sleepless.prefs?.battery_floor_pct, '%')}</strong></div>
            <div class="v2-kv-cell"><span>最近确认</span><span>${esc(formatZhTime(sleepless.updated_at || dev.last_success_at))}</span></div>
          </div>
          <div class="v2-op-bar" aria-label="防休眠快捷控制">
            <button type="button" class="v2-btn primary v2-btn-sm" data-v2-op="${isActive ? 'sleepless:disable' : 'sleepless:enable'}" ${slBusy ? 'disabled' : ''}>${slBusy ? '提交中…' : (isActive ? '关闭防休眠' : '开启防休眠')}</button>
            <button type="button" class="v2-btn v2-btn-sm" data-v2-op="sleepless:lid" data-op-lid="${lidDisabled ? '0' : '1'}" ${slBusy ? 'disabled' : ''}>${slBusy ? '提交中…' : (lidDisabled ? '关闭合盖防休眠' : '开启合盖防休眠')}</button>
          </div>
          ${renderOpFeedback(slKey)}
          <div class="v2-actions-inline">${renderClassicLink(routeState, '前往完整电源与防休眠控制')}</div>
        `;
      }

      const mobileRows = mobiles.map((m) => {
        const caps = Array.isArray(m.capabilities) ? m.capabilities.join('、') : (m.role || '协同与取码');
        const seen = m.last_seen_at || m.observed_at || m.updated_at || null;
        return `
          <div class="v2-row-line" data-mobile-device="${esc(m.id || m.name || '')}">
            <div><strong>${esc(m.name || m.label || '移动设备')}</strong><div class="v2-muted">支持能力：${esc(caps)}</div></div>
            <div class="v2-muted">最后发现：${seen ? esc(formatZhTime(seen)) : '暂无发现记录'}</div>
          </div>
        `;
      }).join('');
      const mobileBody = netHubRes && !netHubRes.ok
        ? renderErrorNote(`无法读取移动设备发现记录（${netHubRes.error}）`)
        : (mobileRows || '<div class="v2-empty-note">当前未发现已登记的移动设备记录。</div>');

      return `
        <div class="v2-view-head">
          <div class="v2-seg" role="group" aria-label="切换设备">${hostTabs}</div>
          <div class="v2-seg" role="group" aria-label="设备分组">${groupTabs}</div>
          ${renderClassicLink(routeState, '完整设备控制台')}
        </div>
        <section class="v2-block">${groupBody}</section>
        <section class="v2-block">
          <div class="v2-section-head"><h2>无实时信号的移动设备</h2><span class="v2-muted">仅展示最后发现时间与支持能力</span></div>
          <div class="v2-rows">${mobileBody}</div>
        </section>
      `;
    }

    function renderTasksView(routeState, data) {
      const routeId = routeState.id;
      if (routeId === 'gw-mcp') {
        const magpieRes = data?.magpieRes;
        const servers = Array.isArray(magpieRes?.data?.mcp_servers) ? magpieRes.data.mcp_servers : [];
        const body = magpieRes && !magpieRes.ok
          ? renderErrorNote(`读取 MCP 配置失败（${magpieRes.error}）`)
          : (servers.slice(0, 30).map((s) => `<div class="v2-row-line"><strong>${esc(s.name || s.id)}</strong><span class="v2-muted">${s.enabled === false ? '已停用' : '已配置'}</span></div>`).join('') || '<div class="v2-empty-note">暂无 MCP 配置数据</div>');
        return `
          <div class="v2-section-head"><h2>MCP 接口调度</h2><div class="v2-actions-inline"><span class="v2-muted">${magpieRes?.ok ? `${servers.length} 项配置` : '读取失败'}</span>${renderClassicLink(routeState, '完整 MCP 调度')}</div></div>
          <div class="v2-rows">${body}</div>
        `;
      }
      if (routeId === 'gw-skills') {
        const bookRes = data?.bookSkillsRes;
        const miniRes = data?.miniSkillsRes;
        const bookSkills = Array.isArray(bookRes?.data?.skills) ? bookRes.data.skills : [];
        const miniSkills = Array.isArray(miniRes?.data?.rows)
          ? miniRes.data.rows
          : Array.isArray(miniRes?.data?.skills)
            ? miniRes.data.skills
            : [];
        const errors = [];
        if (bookRes && !bookRes.ok) errors.push(renderErrorNote(`本机技能库读取失败（${bookRes.error}）`));
        if (miniRes && !miniRes.ok) errors.push(renderErrorNote(`Mac mini 技能库读取失败（${miniRes.error}）`));
        const bookRows = bookSkills.slice(0, 20).map((s) => `<div class="v2-row-line"><strong>${esc(s.name || s.id)}</strong><span class="v2-muted">${esc(s.source || '本机')}</span></div>`).join('');
        const miniRows = miniSkills.slice(0, 20).map((s) => `<div class="v2-row-line"><strong>${esc(s.name || s.directory || s.id)}</strong><span class="v2-muted">Mini${Array.isArray(s.sources) && s.sources.length ? ` · ${esc(s.sources.join('/'))}` : ''}</span></div>`).join('');
        const listBody = (bookRows + miniRows) || (errors.length ? '' : '<div class="v2-empty-note">暂无技能目录记录</div>');
        return `
          <div class="v2-section-head"><h2>技能库</h2><div class="v2-actions-inline"><span class="v2-muted">本机 ${bookRes?.ok ? bookSkills.length : '失败'} · Mini ${miniRes?.ok ? miniSkills.length : '失败'}</span>${renderClassicLink(routeState, '完整技能库')}</div></div>
          ${errors.join('')}
          <div class="v2-rows">${listBody}</div>
        `;
      }

      const summaryTasks = store.summary?.tasks || {};
      const summaryGw = store.summary?.gateway || {};
      const agentsRes = data?.agentsRes;
      const thermalRes = data?.thermalRes;
      const autoRes = data?.automationsRes;
      const agentsData = agentsRes?.data || {};
      const thermal = thermalRes?.data || {};
      const autoTasks = Array.isArray(autoRes?.data?.tasks) ? autoRes.data.tasks : [];
      const liveItems = Array.isArray(summaryTasks.items) ? summaryTasks.items : [];
      const rows = [];
      const errors = [];
      if (agentsRes && !agentsRes.ok) errors.push(renderErrorNote(`智能体与审批状态读取失败（${agentsRes.error}）`));
      if (thermalRes && !thermalRes.ok) errors.push(renderErrorNote(`温控调度读取失败（${thermalRes.error}）`));
      if (autoRes && !autoRes.ok) errors.push(renderErrorNote(`自动化任务读取失败（${autoRes.error}）`));

      for (const item of liveItems) {
        const st = String(item.status || '').toLowerCase();
        let bucket = 'unknown';
        let statusText = '状态未知';
        if (st === 'running' || st === 'active') {
          bucket = 'running';
          statusText = '执行中';
        } else if (st === 'waiting' || st === 'queued') {
          bucket = 'queued';
          statusText = '排队等待';
        } else if (st === 'pending_approval' || st === 'approval') {
          bucket = 'approval';
          statusText = '待审批';
        } else if (st === 'abnormal' || st === 'error' || st === 'warn' || st === 'failed') {
          bucket = 'done';
          statusText = '异常';
        } else if (st === 'ok' || st === 'done' || st === 'completed') {
          bucket = 'done';
          statusText = '已完成';
        }
        rows.push({
          bucket,
          name: item.name || item.id || '任务',
          host: item.host === 'mini' ? 'Mac mini' : item.host === 'both' ? '双机' : 'MacBook Pro',
          statusText,
          reason: item.reason || (bucket === 'queued' && thermal.reason ? `温控原因：${thermal.reason}` : ''),
          time: item.updated_at,
        });
      }
      const approvals = Array.isArray(agentsData.high_risk_approvals)
        ? agentsData.high_risk_approvals
        : [
          ...((agentsData.rsi?.pending_proposals || []).map((p) => ({ id: p.id || p.proposal_id || '', title: p.title || '通道升级建议', summary: p.domain || '', source: 'rsi' }))),
          ...((agentsData.radar?.pending_needs || []).map((n) => ({ id: n.id || n.need_id || '', title: n.title || '发现新需求', summary: n.evidence || '', source: 'radar' }))),
          ...((agentsData.codex_evolve?.pending_skill_proposals || []).map((sp) => ({ id: sp.id || '', title: sp.skill || sp.title || '技能变更建议', summary: sp.reason || '', source: '技能演进' }))),
        ];
      for (const ap of approvals) {
        rows.push({
          bucket: 'approval',
          name: ap.title || ap.id || '待审批建议',
          host: ap.source ? `审批来源：${ap.source}` : '待审批',
          statusText: '待审批',
          reason: ap.summary || '',
          time: ap.updated_at || null,
          approvalId: ap.id || ap.approval_id || '',
          approvalSource: String(ap.source || 'dispatch').toLowerCase(),
        });
      }
      for (const row of autoTasks.slice(0, 24)) {
        const st = String(row.status || '').toLowerCase();
        const runTime = row.last_run || row.last_run_at || row.updated_at || null;
        const isAbnormal = row.healthy === false || st === 'warn' || st === 'error' || st === 'failed' || Boolean(row.error_zh || row.last_error);
        let bucket = 'unknown';
        let statusText = row.status_label || '状态未知';
        if (isAbnormal) {
          bucket = 'done';
          statusText = '异常';
        } else if (st === 'pending_approval' || st === 'approval') {
          bucket = 'approval';
          statusText = '待审批';
        } else if (st === 'running' || st === 'active') {
          bucket = 'running';
          statusText = '执行中';
        } else if (st === 'queued' || st === 'waiting') {
          bucket = 'queued';
          statusText = '排队等待';
        } else if (st === 'paused' || st === 'disabled' || row.enabled === false) {
          bucket = 'done';
          statusText = '已暂停';
        } else if (st === 'ok' || st === 'done' || st === 'success' || st === 'succeeded') {
          bucket = 'done';
          statusText = row.status_label || (runTime ? '最近已运行' : '正常');
        }
        rows.push({
          bucket,
          name: row.zh_name || row.name || row.label || '定时任务',
          host: row.host_label || (row.host === 'mini' ? 'Mac mini' : 'MacBook Pro'),
          statusText,
          reason: row.error_zh || row.thermal_reason || row.last_error || '',
          time: runTime,
        });
      }

      const filtered = viewState.taskFilter === 'all' ? rows : rows.filter((r) => r.bucket === viewState.taskFilter);
      const filterBtns = TASK_FILTERS.map((f) => `
        <button type="button" class="v2-seg-btn ${viewState.taskFilter === f.id ? 'active' : ''}" data-task-filter="${f.id}">
          ${esc(f.label)}
        </button>
      `).join('');

      const thermalNote = thermalRes && !thermalRes.ok
        ? `温控调度读取失败（${thermalRes.error}）`
        : thermal.policy || thermal.reason
          ? `温控调度：${thermal.policy || '保守'}（${thermal.reason || '按设备温度守卫执行'}）`
          : '温控调度：未确认温度时重任务保持排队';
      const pendingCount = agentsRes?.ok ? approvals.length : (summaryTasks.pending_approvals ?? '—');

      return `
        <div class="v2-view-head">
          <div class="v2-seg" role="group" aria-label="任务状态筛选">${filterBtns}</div>
          <div class="v2-actions-inline">
            <span class="v2-muted">${esc(thermalNote)}</span>
            ${renderClassicLink(routeState, routeId === 'automations' ? '完整自动化中心' : '完整智能体工作台')}
          </div>
        </div>
        ${errors.join('')}
        <div class="v2-kv-grid">
          <div class="v2-kv-cell"><span>执行器运行中</span><strong class="v2-mono" data-v2-task-kpi="running">${summaryTasks.running_count ?? '—'}</strong></div>
          <div class="v2-kv-cell"><span>待审批</span><strong class="v2-mono" data-v2-task-kpi="pending">${pendingCount}</strong></div>
          <div class="v2-kv-cell"><span>网关在途请求</span><strong class="v2-mono" data-v2-task-kpi="inflight">${summaryGw.in_flight_requests ?? '—'}</strong></div>
          <div class="v2-kv-cell"><span>异常后台项</span><strong class="v2-mono" data-v2-task-kpi="abnormal">${summaryTasks.abnormal_count ?? '—'}</strong></div>
        </div>
        <div class="v2-rows" data-v2-task-list>
          ${filtered.map((r) => `
            <div class="v2-row-line">
              <div>
                <strong>${esc(r.name)}</strong>
                <div class="v2-muted">${esc(r.host)}${r.reason ? ` · ${esc(r.reason)}` : ''}</div>
              </div>
              <div class="v2-col-end">
                <span>${esc(r.statusText)}</span>
                <div class="v2-muted">${r.time ? esc(formatZhTime(r.time)) : '无回执时间'}</div>
                ${r.bucket === 'approval' && r.approvalId && (r.approvalSource === 'rsi' || r.approvalSource === 'radar' || r.approvalSource === 'dispatch') ? `
                  <div class="v2-op-bar">
                    <button type="button" class="v2-btn primary v2-btn-sm" data-v2-op="approval:approve" data-op-id-val="${esc(r.approvalId)}" data-op-src="${esc(r.approvalSource)}">批准</button>
                    <button type="button" class="v2-btn v2-btn-sm" data-v2-op="approval:reject" data-op-id-val="${esc(r.approvalId)}" data-op-src="${esc(r.approvalSource)}">拒绝</button>
                  </div>
                ` : ''}
              </div>
            </div>
          `).join('') || (errors.length ? '' : '<div class="v2-empty-note">当前筛选条件下暂无任务记录。</div>')}
        </div>
        ${renderOpFeedback('fleet:approval')}
      `;
    }

    function summarizeMonitorDevices(devices) {
      const entries = Object.entries(devices || {});
      let gwRows = 0;
      let gwTokens = 0;
      let gwCost = 0;
      let gwHasCost = false;
      let gwCostMissing = false;
      let gwObserved = false;
      let actMessages = 0;
      let actTokens = 0;
      let actObserved = false;
      for (const [, d] of entries) {
        if (!d || typeof d !== 'object') continue;
        if (Array.isArray(d.gateway) && (d.gateway_state === 'ok' || d.gateway.length > 0)) {
          gwObserved = true;
          for (const row of d.gateway) {
            gwRows += Number.isFinite(row.messages) ? row.messages : Number.isFinite(row.requests) ? row.requests : 1;
            if (Number.isFinite(row.tokens)) gwTokens += row.tokens;
            if (Number.isFinite(row.cost_usd)) { gwCost += row.cost_usd; gwHasCost = true; }
            else gwCostMissing = true;
          }
        }
        if (Array.isArray(d.activity) && (d.scanner_state === 'ok' || d.activity.length > 0)) {
          actObserved = true;
          for (const row of d.activity) {
            if (Number.isFinite(row.messages)) actMessages += row.messages;
            if (Number.isFinite(row.tokens)) actTokens += row.tokens;
          }
        }
      }
      return {
        gwRequests: gwObserved ? gwRows : null,
        gwTokens: gwObserved ? gwTokens : null,
        gwCost: gwObserved && !gwCostMissing && (gwHasCost || gwRows === 0) ? gwCost : null,
        actMessages: actObserved ? actMessages : null,
        actTokens: actObserved ? actTokens : null,
      };
    }

    function verificationCaption(report) {
      const devices = report?.devices;
      return ['book','mini'].map(key => {
        const d = devices?.[key];
        const label = key === 'book' ? 'MacBook' : 'Mac mini 最近样本';
        if (!['ok','partial','stale'].includes(d?.state)) return label + ' · ' + (key==='mini'?'暂无采样':'未核验');
        const at = Date.parse(key==='mini'?d.at:report.time);
        const age = Date.now()-at;
        const status = [];
        if (!Number.isFinite(age) || age< -5000) status.push('时间未核验');
        else if (d.state==='stale' || age>90000) status.push(key==='mini'?'采样过期':'上次记录');
        if (d.state==='partial' || d.limited) status.push('不完整');
        return [label,...status,d.total+' 条'].join(' · ');
      }).join('　');
    }

    function renderGatewayView(routeState, data) {
      const routeId = routeState.id;
      if (routeId === 'gw-verification') {
        const result = data?.verificationRes;
        const report = result?.data;
        const latest = report?.recent || [];
        const counts = verificationCaption(report);
        const title = `<div class="v2-section-head"><h2>路由核对 · 近 24 小时</h2>${renderClassicLink(routeState,'详细核对')}</div>`;
        if (!result?.ok || !report?.ok) return title + renderErrorNote('路由记录暂不可用');
        return `${title}<p class="v2-muted" data-v2-verification-counts>${esc(counts)}</p><div class="v2-rows" data-v2-route-verification>
          ${latest.slice().sort((a,b)=>String(b.time).localeCompare(a.time)).slice(0,30).map(r=>`<div class="v2-row-line">
            <strong>${r.device==='mini'?'Mac mini':'MacBook'} · ${esc(r.agent)} · ${esc(formatZhTime(r.time))}</strong>
            <span>请求 ${esc(r.requested || '未记录')}　网关 ${esc(r.provider || '未知')} · ${esc(r.routed || '未记录')}${r.wire ? `　发出 ${esc(r.wire)}` : ''}　上游自报 ${esc(r.served || '未核验')}${r.verdict==='failed'?'　失败':r.handed||r.verdict==='handoff'?'　已转交':r.handoffs?'　经转交':''}</span></div>`).join('') || '<div class="v2-empty-note">暂无可核验的请求</div>'}</div>`;
      }
      if (routeId === 'gw-logs') {
        const logsRes = data?.logsRes;
        const logs = Array.isArray(logsRes?.data?.logs)
          ? logsRes.data.logs
          : Array.isArray(logsRes?.data?.items)
            ? logsRes.data.items
            : [];
        const appLabel = viewState.gatewayApp ? `应用筛选：${esc(viewState.gatewayApp)} · ` : '';
        const tableBody = logsRes && !logsRes.ok
          ? renderErrorNote(`读取网关请求日志失败（${logsRes.error}）`)
          : `
          <table class="v2-table" data-v2-gw-logs>
            <thead><tr><th>时间 / 来源</th><th>记录模型</th><th>请求模型</th><th>转发模型</th><th>实际返回模型</th><th>状态</th></tr></thead>
            <tbody>
              ${logs.slice(0, 40).map((row) => {
                const when = row.time ? formatZhTime(row.time) : '';
                const metaParts = [row.source, row.provider, row.app_type, row.host, row.request_id || row.id].filter(Boolean);
                const srcText = [when, metaParts.join(' · ')].filter(Boolean).join(' · ') || '—';
                const recordedModel = row.model || '—';
                const reqModel = row.requested_model || row.request_model || '—';
                const routedModel = row.routed_model || row.forward_model || row.target_model || '—';
                const actualModel = row.actual_model || row.response_model || '—';
                const status = row.status_code ?? row.status ?? '—';
                return `<tr>
                  <td class="v2-mono">${esc(srcText)}</td>
                  <td class="v2-mono">${esc(recordedModel)}</td>
                  <td class="v2-mono">${esc(reqModel)}</td>
                  <td class="v2-mono">${esc(routedModel)}</td>
                  <td class="v2-mono">${esc(actualModel)}</td>
                  <td class="v2-mono">${esc(status)}</td>
                </tr>`;
              }).join('') || '<tr><td colspan="6" class="v2-muted">暂无网关请求记录</td></tr>'}
            </tbody>
          </table>`;
        return `
          <div class="v2-section-head">
            <h2>请求与异常</h2>
            <div class="v2-actions-inline">
              <span class="v2-muted">${appLabel}缺关联字段保持留空，不推测实际模型</span>
              ${renderClassicLink(routeState, '完整请求日志')}
            </div>
          </div>
          ${tableBody}
        `;
      }

      if (routeId === 'gw-usage') {
        const uv = viewState.usageView === 'monitor' ? 'monitor' : 'analytics';
        const sub = `
          <div class="v2-view-head">
            <div class="v2-seg" role="group" aria-label="用量视图">
              <button type="button" class="v2-seg-btn ${uv === 'analytics' ? 'active' : ''}" data-usage-sub="analytics">费用与模型分析</button>
              <button type="button" class="v2-seg-btn ${uv === 'monitor' ? 'active' : ''}" data-usage-sub="monitor">用量监控</button>
            </div>
            ${renderClassicLink(routeState, uv === 'monitor' ? '完整用量监控' : '完整费用分析')}
          </div>
        `;
        if (uv === 'monitor') {
          const monRes = data?.monitorRes;
          if (monRes && !monRes.ok) {
            return `${sub}<div data-v2-subview="monitor">${renderErrorNote(`读取用量监控失败（${monRes.error}）`)}</div>`;
          }
          const mon = monRes?.data || {};
          const devices = mon.devices && typeof mon.devices === 'object' ? mon.devices : {};
          const agg = summarizeMonitorDevices(devices);
          const devRows = Object.entries(devices).map(([host, d]) => {
            const label = host === 'mini' ? 'Mac mini' : host === 'book' ? 'MacBook Pro' : host;
            const gwCount = Array.isArray(d?.gateway) ? d.gateway.length : 0;
            const actCount = Array.isArray(d?.activity) ? d.activity.length : 0;
            const stateParts = [
              d?.stale ? '最后可用快照' : (d?.gateway_state || '未知'),
              d?.transport ? formatSourceName(d.transport) : '',
              d?.collected_at ? formatZhTime(d.collected_at) : '',
              d?.error || '',
            ].filter(Boolean);
            return `
              <div class="v2-row-line" data-monitor-device="${esc(host)}">
                <div><strong>${esc(label)}</strong><div class="v2-muted">${esc(stateParts.join(' · ') || '待采集')}</div></div>
                <div class="v2-mono">网关 ${gwCount} 条 · 工具 ${actCount} 条</div>
              </div>
            `;
          }).join('');
          return `${sub}
            <div data-v2-subview="monitor">
              <div class="v2-kv-grid">
                <div class="v2-kv-cell"><span>统计日期</span><strong class="v2-mono">${esc(mon.date || '—')}</strong></div>
                <div class="v2-kv-cell"><span>网关观测请求</span><strong class="v2-mono">${agg.gwRequests !== null ? agg.gwRequests : '—'}</strong></div>
                <div class="v2-kv-cell"><span>实测费用</span><strong class="v2-mono">${agg.gwCost !== null ? fmtMoney(agg.gwCost) : '—'}</strong></div>
                <div class="v2-kv-cell"><span>工具活动消息</span><strong class="v2-mono">${agg.actMessages !== null ? agg.actMessages : '—'}</strong></div>
              </div>
              <div class="v2-rows">${devRows || '<div class="v2-empty-note">暂无设备用量监控记录</div>'}</div>
            </div>
          `;
        }
        const anRes = data?.analyticsRes;
        if (anRes && !anRes.ok) {
          return `${sub}<div data-v2-subview="analytics">${renderErrorNote(`读取费用与模型分析失败（${anRes.error}）`)}</div>`;
        }
        const an = anRes?.data || {};
        const sum = an.summary || an.totals || {};
        const reqCnt = sum.request_count ?? sum.requests ?? null;
        const costVal = sum.total_cost_usd ?? sum.cost_usd ?? null;
        return `${sub}
          <div class="v2-kv-grid" data-v2-subview="analytics">
            <div class="v2-kv-cell"><span>今日请求</span><strong class="v2-mono">${reqCnt !== null ? reqCnt : '—'}</strong></div>
            <div class="v2-kv-cell"><span>今日费用</span><strong class="v2-mono">${costVal !== null ? fmtMoney(costVal) : '费用未知'}</strong></div>
            <div class="v2-kv-cell"><span>缓存命中率</span><strong class="v2-mono">${fmtNum(sum.cache_hit_rate, '%')}</strong></div>
          </div>
        `;
      }

      if (routeId === 'gw-benchmarks') {
        const bv = viewState.benchmarkView === 'pricing' ? 'pricing' : 'studio';
        const sub = `
          <div class="v2-view-head">
            <div class="v2-seg" role="group" aria-label="评测与单价视图">
              <button type="button" class="v2-seg-btn ${bv === 'studio' ? 'active' : ''}" data-bench-sub="studio">评测与容灾</button>
              <button type="button" class="v2-seg-btn ${bv === 'pricing' ? 'active' : ''}" data-bench-sub="pricing">模型单价</button>
            </div>
            <div class="v2-actions-inline">
              ${viewState.benchmarkDay ? `<span class="v2-muted">日期：${esc(viewState.benchmarkDay)}</span>` : ''}
              ${renderClassicLink(routeState, bv === 'pricing' ? '完整模型单价' : '完整评测与容灾')}
            </div>
          </div>
        `;
        if (bv === 'pricing') {
          const magpieRes = data?.magpieRes;
          if (magpieRes && !magpieRes.ok) {
            return `${sub}<div data-v2-subview="pricing">${renderErrorNote(`读取模型单价失败（${magpieRes.error}）`)}</div>`;
          }
          const prices = Array.isArray(magpieRes?.data?.model_pricing) ? magpieRes.data.model_pricing : [];
          return `${sub}
            <div class="v2-rows" data-v2-subview="pricing">
              ${prices.slice(0, 30).map((p) => `<div class="v2-row-line"><strong class="v2-mono">${esc(p.model_id || p.id || '—')}</strong><span class="v2-mono">${fmtMoney(p.input_per_1m)} / ${fmtMoney(p.output_per_1m)}</span></div>`).join('') || '<div class="v2-empty-note">暂无单价记录</div>'}
            </div>
          `;
        }
        const bmRes = data?.benchmarksRes;
        if (bmRes && !bmRes.ok) {
          return `${sub}<div data-v2-subview="studio">${renderErrorNote(`读取模型评测失败（${bmRes.error}）`)}</div>`;
        }
        const bm = bmRes?.data || {};
        const profiles = bm.public?.profiles?.filter(p=>p.listed && !p.deprecated && Number.isFinite(p.scores?.['intelligence-index'])) || [];
        if (profiles.length) {
          const releases = new Set();
          const best = profiles.sort((a,b)=>b.scores['intelligence-index']-a.scores['intelligence-index'])
            .filter(p=>!releases.has(p.release) && releases.add(p.release));
          return `${sub}<p class="v2-muted">${esc(bm.public.index_version)} · ${esc(bm.public.observed_at)} · 每版最佳档</p>
          <div class="v2-rows" data-v2-subview="studio">${best.map(p=>`<div class="v2-row-line"><strong>${esc(p.label)}</strong><span class="v2-mono">${p.scores['intelligence-index'].toFixed(2)} 分</span></div>`).join('')}</div>`;
        }
        const models = Array.isArray(bm.models) ? bm.models : [];
        const dayNote = bm.usage_date || bm.date ? `<div class="v2-muted">样本日期：${esc(bm.usage_date || bm.date)}</div>` : '';
        return `${sub}
          ${dayNote}
          <div class="v2-rows" data-v2-subview="studio">
            ${models.slice(0, 24).map((m) => `<div class="v2-row-line"><strong>${esc(m.id || m.name || '—')}</strong><span class="v2-muted">${esc(m.provider || (Array.isArray(m.clients) ? m.clients.join(' / ') : ''))}</span></div>`).join('') || '<div class="v2-empty-note">暂无评测样本</div>'}
          </div>
        `;
      }

      // gw-providers & gw-suppliers
      const magpieRes = data?.magpieRes;
      if (magpieRes && !magpieRes.ok) {
        return `
          <div class="v2-section-head"><h2>${routeId === 'gw-suppliers' ? '供应商列表' : '模型路由与供应商'}</h2>${renderClassicLink(routeState, '完整网关控制台')}</div>
          ${renderErrorNote(`读取模型路由与供应商失败（${magpieRes.error}）`)}
        `;
      }
      const providers = Array.isArray(magpieRes?.data?.providers) ? magpieRes.data.providers : [];
      const filtered = viewState.gatewayApp
        ? providers.filter((p) => String(p.app_type || '').toLowerCase() === viewState.gatewayApp.toLowerCase())
        : providers;
      return `
        <div class="v2-section-head">
          <h2>${routeId === 'gw-suppliers' ? '供应商列表' : '模型路由与供应商'}</h2>
          <div class="v2-actions-inline">
            <span class="v2-muted">${viewState.gatewayApp ? `应用筛选：${esc(viewState.gatewayApp)} · ` : ''}${filtered.length} 项</span>
            ${renderClassicLink(routeState, routeId === 'gw-suppliers' ? '完整供应商管理' : '完整路由与切换')}
          </div>
        </div>
        ${renderOpFeedback(`gateway:provider:${viewState.gatewayApp || 'codex'}`)}
        <div class="v2-rows">
          ${filtered.slice(0, 30).map((p) => {
            const pApp = p.app_type || viewState.gatewayApp || 'codex';
            const pKey = `gateway:provider:${pApp}`;
            const busy = Boolean(controlClient?.isBusy?.(pKey));
            const actionBtn = p.is_current
              ? '<span class="v2-muted">当前默认</span>'
              : `<button type="button" class="v2-btn v2-btn-sm" data-v2-op="gateway:switch" data-op-app="${esc(pApp)}" data-op-provider="${esc(p.id)}" ${busy ? 'disabled' : ''}>${busy ? '提交中…' : '设为默认'}</button>`;
            return `<div class="v2-row-line"><div><strong>${esc(p.name || p.id)}</strong><div class="v2-muted">${esc(p.app_type || '通用')}</div></div><div>${actionBtn}</div></div>`;
          }).join('') || '<div class="v2-empty-note">暂无供应商数据</div>'}
        </div>
      `;
    }

    function renderAssetsView(routeState, data) {
      const routeId = routeState.id;
      const note = '<div class="v2-muted">按原权限按需读取，离开本页即清空界面缓存，不进入公共摘要。</div>';
      if (routeId === 'billing-ledger') {
        const billingRes = data?.billingRes;
        const ledgerRes = data?.ledgerRes;
        const billing = billingRes?.data || {};
        const summary = billing.summary || {};
        const groups = Array.isArray(billing.groups) ? billing.groups : [];
        const items = groups.length
          ? groups.flatMap((g) => (Array.isArray(g.items) ? g.items : []))
          : Array.isArray(billing.items)
            ? billing.items
            : [];
        const billingBody = billingRes && !billingRes.ok
          ? renderErrorNote(`读取余额与订阅监控失败（${billingRes.error}）`)
          : `
            <div class="v2-kv-grid">
              <div class="v2-kv-cell"><span>人民币余额合计</span><strong class="v2-mono">${fmtCurrency(summary.cny_balance_total, 'CNY')}</strong></div>
              <div class="v2-kv-cell"><span>美元余额合计</span><strong class="v2-mono">${fmtCurrency(summary.usd_balance_total, 'USD')}</strong></div>
              <div class="v2-kv-cell"><span>预警项</span><strong class="v2-mono">${summary.alert_count ?? (Array.isArray(billing.alerts) ? billing.alerts.length : 0)}</strong></div>
              <div class="v2-kv-cell"><span>监控总数</span><strong class="v2-mono">${summary.total_items ?? items.length}</strong></div>
            </div>
            <div class="v2-rows" data-v2-billing-items>
              ${items.slice(0, 24).map((it) => {
                const bal = it.balance !== undefined ? fmtCurrency(it.balance, it.currency || 'CNY')
                  : it.balance_usd !== undefined ? fmtMoney(it.balance_usd)
                    : '—';
                const meta = [it.alert_reason || '', it.days_left != null ? `剩余 ${it.days_left} 天` : ''].filter(Boolean).join(' · ');
                return `<div class="v2-row-line"><div><strong>${esc(it.name || it.id)}</strong>${meta ? `<div class="v2-muted">${esc(meta)}</div>` : ''}</div><span class="v2-mono">${esc(bal)}</span></div>`;
              }).join('') || '<div class="v2-empty-note">暂无账单监控项</div>'}
            </div>`;

        const ledger = ledgerRes?.data || {};
        const entries = Array.isArray(ledger.entries) ? ledger.entries : [];
        const ledgerBody = ledgerRes && !ledgerRes.ok
          ? renderErrorNote(`读取个人账本失败（${ledgerRes.error}）`)
          : `
            <div class="v2-kv-grid">
              <div class="v2-kv-cell"><span>账本月份</span><strong class="v2-mono">${esc(ledger.month || '—')}</strong></div>
              <div class="v2-kv-cell"><span>本月支出</span><strong class="v2-mono">${fmtCurrency(ledger.expense_total, 'CNY')}</strong></div>
              <div class="v2-kv-cell"><span>本月收入</span><strong class="v2-mono">${fmtCurrency(ledger.income_total, 'CNY')}</strong></div>
              <div class="v2-kv-cell"><span>记录笔数</span><strong class="v2-mono">${entries.length}</strong></div>
            </div>
            <div class="v2-rows" data-v2-ledger-entries>
              ${entries.slice(0, 12).map((e) => `<div class="v2-row-line"><div><strong>${esc(e.note || e.category || '记账')}</strong><div class="v2-muted">${esc([e.tx_date || e.date, e.method, e.category].filter(Boolean).join(' · '))}</div></div><span class="v2-mono">${fmtCurrency(e.amount, 'CNY')}</span></div>`).join('') || '<div class="v2-empty-note">本月暂无记账明细</div>'}
            </div>`;
        return `
          <div class="v2-section-head"><h2>付费与记账</h2>${renderClassicLink(routeState, '完整付费与记账')}</div>
          ${note}
          <section class="v2-block">${billingBody}</section>
          <section class="v2-block"><div class="v2-section-head"><h3>个人账本</h3></div>${ledgerBody}</section>
        `;
      }
      if (routeId === 'login-hub') {
        const lhRes = data?.loginHubRes;
        if (lhRes && !lhRes.ok) {
          return `
            <div class="v2-section-head"><h2>登录与会话</h2>${renderClassicLink(routeState, '完整登录与会话')}</div>
            ${note}
            ${renderErrorNote(`读取登录与会话状态失败（${lhRes.error}）`)}
          `;
        }
        const lh = lhRes?.data || {};
        const groups = Array.isArray(lh.groups) ? lh.groups : [];
        const fallbackAccounts = Array.isArray(lh.accounts) ? lh.accounts : [];
        const groupHtml = groups.length
          ? groups.map((g) => {
            const gItems = Array.isArray(g.items) ? g.items : [];
            return `
              <section class="v2-block">
                <div class="v2-section-head"><h3>${esc(g.title || g.id || '分组')}</h3><span class="v2-muted">${gItems.length} 项</span></div>
                <div class="v2-rows">
                  ${gItems.map((it) => `<div class="v2-row-line"><div><strong>${esc(it.name || it.id || '账号')}</strong>${it.detail ? `<div class="v2-muted">${esc(it.detail)}</div>` : ''}</div><span class="v2-muted">${esc(it.status_zh || it.status || '待检查')}</span></div>`).join('') || '<div class="v2-empty-note">该分组暂无项</div>'}
                </div>
              </section>
            `;
          }).join('')
          : fallbackAccounts.length
            ? `<div class="v2-rows">${fallbackAccounts.slice(0, 24).map((a) => `<div class="v2-row-line"><strong>${esc(a.platform || a.name || '账号')}</strong><span class="v2-muted">${esc(a.status_zh || a.status_label || a.status || '待检查')}</span></div>`).join('')}</div>`
            : '<div class="v2-empty-note">暂无登录会话记录</div>';
        return `
          <div class="v2-section-head"><h2>登录与会话</h2><div class="v2-actions-inline"><span class="v2-muted">需关注 ${lh.attention_count ?? 0} 项</span>${renderClassicLink(routeState, '完整登录与扫码入口')}</div></div>
          ${note}
          ${groupHtml}
        `;
      }
      if (routeId === 'bitwarden') {
        const bwRes = data?.bitwardenRes;
        const st = bwRes?.data || {};
        const rawStatus = String(st.status || (st.unlocked === true ? 'unlocked' : st.unlocked === false ? 'locked' : '')).toLowerCase();
        const statusLabel = {
          unlocked: '已解锁',
          locked: '已锁定',
          unauthenticated: '未登录',
          unavailable: 'CLI 未安装或不可用',
          error: '状态读取异常',
        }[rawStatus] || '未知';
        const errNote = (bwRes && !bwRes.ok)
          ? renderErrorNote(`读取密码库状态失败（${bwRes.error}）`)
          : (rawStatus === 'error' || st.error)
            ? renderErrorNote(`密码库提示：${st.error || '状态异常'}`)
            : '';
        return `
          <div class="v2-section-head"><h2>密码库</h2>${renderClassicLink(routeState, '完整密码库管理')}</div>
          ${note}
          ${errNote}
          <div class="v2-kv-grid">
            <div class="v2-kv-cell"><span>锁定状态</span><strong>${esc(statusLabel)}</strong></div>
            <div class="v2-kv-cell"><span>只读边界</span><strong>明文凭据不在总览展示</strong></div>
          </div>
        `;
      }
      // otp
      const otpRes = data?.otpRes;
      if (otpRes && !otpRes.ok) {
        return `
          <div class="v2-section-head"><h2>验证码接管</h2>${renderClassicLink(routeState, '完整验证码接管')}</div>
          ${note}
          ${renderErrorNote(`读取验证码接管状态失败（${otpRes.error}）`)}
        `;
      }
      const otp = otpRes?.data || {};
      const guardText = otp.paused_for_legacy_conflict
        ? '因旧版冲突暂停'
        : otp.active_guard === true
          ? '接管守护运行中'
          : otp.running === true
            ? '运行中'
            : otp.running === false
              ? '未运行'
              : '待读取';
      return `
        <div class="v2-section-head"><h2>验证码接管</h2>${renderClassicLink(routeState, '完整验证码接管')}</div>
        ${note}
        ${otp.last_error ? renderErrorNote(`最近错误：${otp.last_error}`) : ''}
        <div class="v2-kv-grid">
          <div class="v2-kv-cell"><span>接管状态</span><strong>${esc(guardText)}</strong></div>
          <div class="v2-kv-cell"><span>最近来源</span><strong>${esc(otp.latest?.source_label || otp.latest?.source || '暂无新验证码')}</strong></div>
          <div class="v2-kv-cell"><span>最近扫描</span><span>${esc(otp.last_scan_at ? formatZhTime(otp.last_scan_at) : '—')}</span></div>
        </div>
      `;
    }

    function renderOpsView(routeState, data) {
      const routeId = routeState.id;
      const projectsRes = data?.projectsRes;
      const portsRes = data?.portsRes;
      const magpieRes = data?.magpieRes;
      const billingRes = data?.billingRes;
      const projects = Array.isArray(projectsRes?.data?.projects) ? projectsRes.data.projects : [];
      const ports = Array.isArray(portsRes?.data?.ports) ? portsRes.data.ports : [];
      const billingGroups = Array.isArray(billingRes?.data?.groups) ? billingRes.data.groups : [];
      const billingCount = billingGroups.reduce((acc, g) => acc + (Array.isArray(g.items) ? g.items.length : 0), 0);
      if (routeId === 'cleanup') {
        const errs = [];
        if (projectsRes && !projectsRes.ok) errs.push(renderErrorNote(`项目目录读取失败（${projectsRes.error}）`));
        if (magpieRes && !magpieRes.ok) errs.push(renderErrorNote(`网关配置读取失败（${magpieRes.error}）`));
        return `
          <div class="v2-section-head"><h2>清理与回收</h2><span class="v2-muted">复用原安全确认边界，仅移入废纸篓</span></div>
          ${errs.join('')}
          <div class="v2-kv-grid">
            <div class="v2-kv-cell"><span>可核查项目</span><strong class="v2-mono">${projectsRes?.ok ? projects.length : '—'}</strong></div>
            <div class="v2-kv-cell"><span>模型供应商</span><strong class="v2-mono">${magpieRes?.ok && Array.isArray(magpieRes.data?.providers) ? magpieRes.data.providers.length : '—'}</strong></div>
            <div class="v2-kv-cell"><span>付费监控项</span><strong class="v2-mono">${billingRes?.ok ? billingCount : '—'}</strong></div>
          </div>
          <div class="v2-actions-inline">
            <button type="button" class="v2-btn" data-v2-route="projects">返回项目与端口</button>
            <a class="v2-btn primary" data-v2-classic-link href="${esc(classicHref(routeState))}">进入清理确认工作流</a>
          </div>
        `;
      }
      const errs = [];
      if (projectsRes && !projectsRes.ok) errs.push(renderErrorNote(`项目列表读取失败（${projectsRes.error}）`));
      if (portsRes && !portsRes.ok) errs.push(renderErrorNote(`端口台账读取失败（${portsRes.error}）`));
      return `
        <div class="v2-section-head">
          <h2>项目与端口</h2>
          <div class="v2-actions-inline">
            <button type="button" class="v2-btn v2-btn-sm" data-v2-route="cleanup">清理与回收</button>
            ${renderClassicLink(routeState, '完整项目与端口')}
          </div>
        </div>
        ${errs.join('')}
        <div class="v2-kv-grid">
          <div class="v2-kv-cell"><span>工作区项目</span><strong class="v2-mono">${projectsRes?.ok ? projects.length : '—'}</strong></div>
          <div class="v2-kv-cell"><span>活跃端口</span><strong class="v2-mono">${portsRes?.ok ? ports.length : '—'}</strong></div>
        </div>
        <div class="v2-rows">
          ${projects.slice(0, 20).map((p) => `<div class="v2-row-line"><strong>${esc(p.zh_title || p.name)}</strong><span class="v2-muted">${esc(p.name || '')}</span></div>`).join('') || (projectsRes && !projectsRes.ok ? '' : '<div class="v2-empty-note">暂无项目列表</div>')}
        </div>
      `;
    }

    function renderSecondaryOverview(routeState, data) {
      const routeId = routeState.id;
      if (routeId === 'data-hub') {
        const topoRes = data?.topologyRes;
        const nodes = Array.isArray(topoRes?.data?.items)
          ? topoRes.data.items
          : Array.isArray(topoRes?.data?.nodes)
            ? topoRes.data.nodes
            : [];
        const body = topoRes && !topoRes.ok
          ? renderErrorNote(`读取拓扑目录失败（${topoRes.error}）`)
          : (nodes.slice(0, 20).map((n) => `<div class="v2-row-line"><strong>${esc(n.label || n.name || n.id)}</strong><span class="v2-muted">${esc(n.lane || n.layer || '节点')}</span></div>`).join('') || '<div class="v2-empty-note">暂无拓扑节点记录</div>');
        return `
          <div class="v2-section-head"><h2>数据中台与完整拓扑</h2>${renderClassicLink(routeState, '展开完整图谱')}</div>
          <div class="v2-rows">${body}</div>
        `;
      }
      const routes = win.FleetV2Routes;
      const snapshot = data?.snapshot;
      const heading = `<div class="v2-section-head"><h2>全局工作台</h2>${renderClassicLink(routeState, '完整筛选与明细')}</div>`;
      if (!snapshot) return heading + renderErrorNote('双机采样读取失败，请点同步重试。');
      const rows = routes.workbenchRows(snapshot, data?.failed);
      if (!rows.length) return heading + '<div class="v2-empty-note">暂无服务记录</div>';
      const totals = Object.entries(routes.workbenchStates).map(([id, label]) =>
        `<span data-state="${id}">${label} <b>${rows.filter(row => row.status === id).length}</b></span>`).join('');
      const quota = routes.quotaReadings(snapshot, data?.failed);
      const remaining = quota.windows.map((w, i) =>
        `${i ? '每周' : '5 小时'}剩余 ${w ? w.remaining_percent + '%' : '待核验'}`).join(' · ');
      const when = new Date(snapshot.checked_at * 1000);
      const time = Number.isFinite(when.getTime()) ? formatZhTime(when.toISOString()) : '待核验';
      const priority = { abnormal: 0, unknown: 1, running: 2, scheduled: 3, idle: 4, disabled: 5 };
      const body = rows.sort((a,b) => priority[a.status] - priority[b.status]).map(row =>
        `<div class="v2-service" data-state="${row.status}">
           <span class="v2-muted">${row.host === 'mini' ? 'Mac mini' : 'MacBook'}</span>
           <strong>${esc(row.name)}</strong>
           <span class="v2-muted">${row.stale ? '采样失效' : esc(row.detail)}</span>
           <b>${routes.workbenchStates[row.status]}</b>
         </div>`).join('');
      const warning = data?.failed ? '读取失败，服务清单来自上次采样。' :
        rows.every(row => row.stale) ? '采样已失效，请等待新的巡检记录。' : '';
      return `${heading}${warning ? renderErrorNote(warning) : ''}<div class="v2-service-counts">${totals}</div>
        <p class="v2-muted">双机采样 · ${esc(time)}　 GPT 额度保护 · ${quota.status} · ${remaining}</p>
        <div class="v2-rows">${body}</div>`;
    }

    function bindViewControls(container, routeState) {
      if (!container || typeof container.querySelectorAll !== 'function') return;
      container.querySelectorAll('[data-dev-host]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const nextHost = btn.dataset.devHost;
          void navigate('fleet', { host: nextHost, group: viewState.deviceGroup, period: viewState.devicePeriod });
        });
      });
      container.querySelectorAll('[data-dev-group]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const nextGroup = btn.dataset.devGroup;
          void navigate('fleet', { host: viewState.deviceHost, group: nextGroup, period: viewState.devicePeriod });
        });
      });
      container.querySelectorAll('[data-dev-period]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const nextPeriod = btn.dataset.devPeriod || btn.dataset.devRange;
          void navigate('fleet', { host: viewState.deviceHost, group: viewState.deviceGroup, period: nextPeriod });
        });
      });
      container.querySelectorAll('[data-task-filter]').forEach((btn) => {
        btn.addEventListener('click', () => {
          viewState.taskFilter = btn.dataset.taskFilter;
          renderLoaded(container, routeState, viewState.lastData, viewSeq);
        });
      });
      container.querySelectorAll('[data-usage-sub]').forEach((btn) => {
        btn.addEventListener('click', () => {
          viewState.usageView = btn.dataset.usageSub;
          void navigate('gw-usage', { view: viewState.usageView, app: viewState.gatewayApp });
        });
      });
      container.querySelectorAll('[data-bench-sub]').forEach((btn) => {
        btn.addEventListener('click', () => {
          viewState.benchmarkView = btn.dataset.benchSub;
          void navigate('gw-benchmarks', { view: viewState.benchmarkView, day: viewState.benchmarkDay, app: viewState.gatewayApp });
        });
      });
      container.querySelectorAll('[data-v2-route]').forEach((btn) => {
        btn.addEventListener('click', () => {
          void navigate(btn.dataset.v2Route);
        });
      });
      function updateInlineFeedback(resourceKey, receipt) {
        const box = container.querySelector?.(`[data-v2-op-status="${resourceKey}"]`)
          || container.querySelector?.(`[data-v2-op-status="${resourceKey.split(':').slice(0, 2).join(':')}"]`);
        if (!box) return;
        const fmt = opsMod ? opsMod.formatOpStatus(receipt) : { label: receipt.status, tone: 'warn', detail: receipt.message || '', devicesText: '' };
        box.hidden = false;
        box.className = `v2-op-feedback is-${fmt.tone}`;
        const verifyHtml = receipt.status === 'unknown' && receipt.op_id
          ? ` <button type="button" class="v2-btn v2-btn-sm" data-v2-verify-op="${esc(receipt.op_id)}" data-v2-verify-key="${esc(resourceKey)}">复查回执</button>`
          : '';
        box.innerHTML = `<strong>${esc(fmt.label)}</strong> <span>${esc(fmt.detail)}</span>${fmt.devicesText ? ` <span class="v2-op-devices">${esc(fmt.devicesText)}</span>` : ''}${verifyHtml}`;
        bindVerifyButtons(box);
      }
      function bindVerifyButtons(scope) {
        if (!scope || typeof scope.querySelectorAll !== 'function' || !controlClient) return;
        scope.querySelectorAll('[data-v2-verify-op]').forEach((vbtn) => {
          vbtn.addEventListener('click', async () => {
            const opId = vbtn.dataset.v2VerifyOp;
            const key = vbtn.dataset.v2VerifyKey || '';
            vbtn.disabled = true;
            vbtn.textContent = '核验中…';
            const rec = await controlClient.queryOperation(opId, { observe: true });
            if (rec && key) updateInlineFeedback(key, rec);
          });
        });
      }
      bindVerifyButtons(container);
      if (controlClient) {
        container.querySelectorAll('[data-v2-op]').forEach((btn) => {
          btn.addEventListener('click', async () => {
            const opKind = btn.dataset.v2Op || '';
            let action = '';
            let body = {};
            let resourceKey = '';
            let target = '';
            if (opKind === 'sleepless:enable') {
              action = '/api/sleepless/enable';
              body = { source: 'v2' };
              resourceKey = 'book:sleepless';
              target = 'book';
            } else if (opKind === 'sleepless:disable') {
              action = '/api/sleepless/disable';
              body = { reason: '手动关闭' };
              resourceKey = 'book:sleepless';
              target = 'book';
            } else if (opKind === 'sleepless:lid') {
              action = '/api/sleepless/prefs';
              body = { prevent_lid_sleep: btn.dataset.opLid === '1' };
              resourceKey = 'book:sleepless';
              target = 'book';
            } else if (opKind.startsWith('fan:')) {
              const fanAct = opKind.slice(4);
              const host = btn.dataset.opHost || viewState.deviceHost || 'book';
              action = '/api/actions/fan-control';
              body = { host, action: fanAct };
              resourceKey = `${host}:fan`;
              target = host;
            } else if (opKind === 'night_quiet:toggle') {
              action = '/api/night-quiet/apply';
              body = { enabled: btn.dataset.opEnabled === '1' };
              resourceKey = 'both:night-quiet';
              target = 'both';
            } else if (opKind === 'wifi:power') {
              const host = btn.dataset.opHost || viewState.deviceHost || 'book';
              action = '/api/network/wifi-power';
              body = { host, on: btn.dataset.opOn === '1' };
              resourceKey = `${host}:wifi`;
              target = host;
            } else if (opKind === 'approval:approve' || opKind === 'approval:reject') {
              const itemId = btn.dataset.opIdVal || '';
              const src = btn.dataset.opSrc || 'dispatch';
              const isApprove = opKind === 'approval:approve';
              if (src === 'rsi') {
                action = isApprove ? '/api/actions/rsi-promote' : '/api/actions/rsi-reject';
                body = { proposal_id: itemId };
                resourceKey = `fleet:rsi:${itemId}`;
              } else if (src === 'radar') {
                action = isApprove ? '/api/actions/need-approve' : '/api/actions/need-reject';
                body = { need_id: itemId };
                resourceKey = `fleet:need:${itemId}`;
              } else {
                action = '/api/dispatch/approval';
                body = { approval_id: itemId, decision: isApprove ? 'approve' : 'deny' };
                resourceKey = `fleet:approval:${itemId}`;
              }
              target = 'fleet';
            } else if (opKind === 'gateway:switch') {
              const appType = btn.dataset.opApp || viewState.gatewayApp || 'codex';
              const providerId = btn.dataset.opProvider || '';
              action = '/api/magpie/switch-provider';
              body = { app_type: appType, provider_id: providerId };
              resourceKey = `gateway:provider:${appType}`;
              target = 'gateway';
            }
            if (!action) return;
            const origText = btn.textContent;
            btn.disabled = true;
            btn.textContent = '提交中…';
            const res = await controlClient.submit({
              action,
              body,
              resourceKey,
              target,
              onPending(pendingRec) {
                updateInlineFeedback(resourceKey, pendingRec);
              },
            });
            btn.disabled = false;
            btn.textContent = origText;
            if (res?.receipt) {
              updateInlineFeedback(resourceKey, res.receipt);
              if (res.receipt.status === 'confirmed' || res.receipt.status === 'partial') {
                await loadRoute(container, routeState);
              }
            }
          });
        });
      }
    }

    function renderLoaded(container, routeState, data, seq) {
      if (!container) return;
      const id = routeState.id;
      let html = '';
      if (id === 'fleet') html = renderDeviceView(routeState, data);
      else if (id === 'agents' || id === 'automations' || id === 'gw-mcp' || id === 'gw-skills') html = renderTasksView(routeState, data);
      else if (id.startsWith('gw-')) html = renderGatewayView(routeState, data);
      else if (SENSITIVE_ROUTES.has(id)) html = renderAssetsView(routeState, data);
      else if (id === 'projects' || id === 'cleanup') html = renderOpsView(routeState, data);
      else if (id === 'data-hub' || id === 'workbenches') html = renderSecondaryOverview(routeState, data);
      const preserveLink = id === 'workbenches' && doc.activeElement?.matches?.('[data-v2-classic-link]');
      container.innerHTML = html;
      bindViewControls(container, routeState);
      if (preserveLink) container.querySelector?.('[data-v2-classic-link]')?.focus?.({ preventScroll: true });
      if (id === 'fleet' && viewState.deviceGroup === 'hardware' && data?.historyRes?.ok) {
        void mountHistoryChart(container, data.historyRes.data?.points || [], seq);
      } else {
        disposeChart();
      }
      const scrollKey = `${id}:${viewState.deviceHost}:${viewState.deviceGroup}`;
      if (scrollByKey.has(scrollKey) && typeof container.scrollTop === 'number') {
        container.scrollTop = scrollByKey.get(scrollKey);
      }
    }

    async function loadRoute(container, routeState) {
      if (container && typeof container.scrollTop === 'number') {
        scrollByKey.set(`${currentRouteId}:${viewState.deviceHost}:${viewState.deviceGroup}`, container.scrollTop);
      }
      clearSensitiveSurface(container);
      disposeChart();
      cancelInFlight();
      const refreshingServices = currentRouteId === 'workbenches' && routeState.id === currentRouteId && workbenchSample;
      currentRouteId = routeState.id;
      if (routeState.id !== 'workbenches') workbenchSample = null;
      if (routeState.id === 'fleet') {
        viewState.deviceHost = routeState.host || 'book';
        viewState.deviceGroup = routeState.group || 'hardware';
        viewState.devicePeriod = routeState.period || routeState.range || '24h';
        viewState.deviceRange = viewState.devicePeriod;
      }
      if (routeState.id === 'gw-usage') viewState.usageView = routeState.view || 'analytics';
      if (routeState.id === 'gw-benchmarks') {
        viewState.benchmarkView = routeState.view || 'studio';
        viewState.benchmarkDay = routeState.day || '';
      }
      if (routeState.app !== undefined) viewState.gatewayApp = routeState.app || '';

      if (routeState.id === 'overview') return;
      if (!container) return;

      const seq = viewSeq;
      const ctrl = typeof win.AbortController === 'function' ? new win.AbortController() : null;
      activeAbort = ctrl;
      const signal = ctrl ? ctrl.signal : undefined;
      if (!refreshingServices) container.innerHTML = '<div class="v2-empty-note">正在按需读取页面数据…</div>';

      const safe = (url) => fetchChecked(url, signal);
      let data = {};
      try {
        const id = routeState.id;
        if (id === 'fleet') {
          const h = viewState.deviceHost;
          const p = viewState.devicePeriod;
          const [deviceDetailRes, historyRes, fanRes, sleeplessRes, netHubRes] = await Promise.all([
            safe(`/api/v2/devices/${encodeURIComponent(h)}`),
            safe(`/api/hardware/history?host=${encodeURIComponent(h)}&period=${encodeURIComponent(p)}`),
            safe('/api/fan/state'),
            safe('/api/sleepless'),
            safe('/api/network-hub'),
          ]);
          data = { deviceDetailRes, historyRes, fanRes, sleeplessRes, netHubRes };
        } else if (id === 'agents') {
          const [agentsRes, thermalRes, automationsRes] = await Promise.all([
            safe('/api/agents'),
            safe('/api/thermal-dispatch'),
            safe('/api/automations'),
          ]);
          data = { agentsRes, thermalRes, automationsRes };
        } else if (id === 'workbenches') {
          const routes = win.FleetV2Routes;
          const timer = ctrl && win.setTimeout?.(() => ctrl.abort(), 5500);
          try {
            const result = await safe(routes.workbenchUrl);
            if (seq !== viewSeq) return;
            const snapshot = routes.parseWorkbench(result.ok && result.data);
            if (snapshot.checked_at < workbenchSample?.checked_at && workbenchSample.checked_at <= Date.now() / 1000 + 30) {
              throw new Error('采样时间倒退');
            }
            workbenchSample = snapshot;
            data = { snapshot };
          } catch {
            if (seq !== viewSeq) return;
            data = { snapshot: workbenchSample, failed: true };
          } finally {
            if (timer != null) win.clearTimeout(timer);
            if (seq === viewSeq && typeof win.setTimeout === 'function') {
              const recheck = () => {
                if (seq !== viewSeq) return;
                if (doc.hidden) workbenchTimer = win.setTimeout(recheck, 15000);
                else void loadRoute(container, routeState);
              };
              workbenchTimer = win.setTimeout(recheck, data.failed ? 20000 : 60000);
            }
          }
        } else if (id === 'automations') {
          data = { automationsRes: await safe('/api/automations') };
        } else if (id === 'gw-mcp' || id === 'gw-providers' || id === 'gw-suppliers') {
          data = { magpieRes: await safe('/api/magpie') };
        } else if (id === 'gw-skills') {
          const [bookSkillsRes, miniSkillsRes] = await Promise.all([safe('/api/skills/book'), safe('/api/skills/mini')]);
          data = { bookSkillsRes, miniSkillsRes };
        } else if (id === 'gw-verification') {
          data = { verificationRes: await safe('/api/magpie/verification?period=24h') };
        } else if (id === 'gw-logs') {
          const qs = new URLSearchParams({ limit: '40' });
          if (viewState.gatewayApp) qs.set('app_type', viewState.gatewayApp);
          data = { logsRes: await safe(`/api/magpie/logs?${qs.toString()}`) };
        } else if (id === 'gw-usage') {
          if (viewState.usageView === 'monitor') {
            data = { monitorRes: await safe('/api/monitor') };
          } else {
            const qs = new URLSearchParams({ period: 'today', limit: '10' });
            if (viewState.gatewayApp) qs.set('app_type', viewState.gatewayApp);
            data = { analyticsRes: await safe(`/api/magpie/analytics?${qs.toString()}`) };
          }
        } else if (id === 'gw-benchmarks') {
          if (viewState.benchmarkView === 'pricing') {
            data = { magpieRes: await safe('/api/magpie') };
          } else {
            const bmUrl = viewState.benchmarkDay
              ? `/api/model-benchmarks?day=${encodeURIComponent(viewState.benchmarkDay)}`
              : '/api/model-benchmarks';
            data = { benchmarksRes: await safe(bmUrl) };
          }
        } else if (id === 'billing-ledger') {
          const [billingRes, ledgerRes] = await Promise.all([safe('/api/billing/hub'), safe('/api/ledger')]);
          data = { billingRes, ledgerRes };
        } else if (id === 'login-hub') {
          data = { loginHubRes: await safe('/api/login-hub') };
        } else if (id === 'bitwarden') {
          data = { bitwardenRes: await safe('/api/bitwarden/') };
        } else if (id === 'otp') {
          data = { otpRes: await safe('/api/otp/status') };
        } else if (id === 'projects') {
          const [projectsRes, portsRes] = await Promise.all([safe('/api/projects'), safe('/api/ports')]);
          data = { projectsRes, portsRes };
        } else if (id === 'cleanup') {
          const [projectsRes, magpieRes, billingRes] = await Promise.all([
            safe('/api/projects'),
            safe('/api/magpie'),
            safe('/api/billing/hub'),
          ]);
          data = { projectsRes, magpieRes, billingRes };
        } else if (id === 'data-hub') {
          data = { topologyRes: await safe('/api/topology/registry') };
        }
        if (seq !== viewSeq) return;
        viewState.lastData = data;
        viewState.lastError = null;
        renderLoaded(container, routeState, data, seq);
      } catch (err) {
        if (seq !== viewSeq) return;
        viewState.lastError = err;
        container.innerHTML = renderErrorNote('读取页面数据失败，请点击同步重试。');
      } finally {
        if (activeAbort === ctrl) activeAbort = null;
      }
    }

    function refreshFromSummary(container, routeState) {
      if (!container || !routeState || routeState.id === 'overview' || currentRouteId !== routeState.id) return false;
      if (routeState.id === 'fleet') {
        const host = viewState.deviceHost;
        const dev = store.summary?.devices?.[host];
        if (!dev) return false;
        if (viewState.lastData?.deviceDetailRes?.ok && viewState.lastData.deviceDetailRes.data) {
          viewState.lastData.deviceDetailRes.data = {
            ...viewState.lastData.deviceDetailRes.data,
            device: { ...(viewState.lastData.deviceDetailRes.data.device || {}), ...dev },
          };
        }
        const metrics = dev.metrics || {};
        const reach = dev.reachability || {};
        const updates = {
          cpu_pct: fmtNum(metrics.cpu_pct?.value, '%'),
          memory_pct: fmtNum(metrics.memory_pct?.value, '%'),
          temperature_c: fmtNum(metrics.temperature_c?.value, '°C'),
          thermal_guard: dev.thermal_guard?.temperature_confirmed ? '温度已确认' : '温度未确认（保守限流）',
          down_kbps: fmtNum(metrics.down_kbps?.value, ' KiB/s'),
          up_kbps: fmtNum(metrics.up_kbps?.value, ' KiB/s'),
          probe_readable: reach.probe_readable === true ? '可读' : reach.probe_readable === false ? '失败' : '待采集',
        };
        let touched = false;
        if (typeof container.querySelector === 'function') {
          for (const [key, val] of Object.entries(updates)) {
            const node = container.querySelector(`[data-v2-live="${key}"]`);
            if (node) {
              node.textContent = val;
              touched = true;
            }
          }
        }
        // When container is a synthetic innerHTML-only host without live DOM nodes, re-render cleanly.
        if (!touched && viewState.lastData && viewState.deviceGroup !== 'hardware') {
          renderLoaded(container, routeState, viewState.lastData, viewSeq);
          touched = true;
        } else if (!touched && viewState.lastData && !activeChart) {
          renderLoaded(container, routeState, viewState.lastData, viewSeq);
          touched = true;
        }
        return touched;
      }
      if (routeState.id === 'gw-verification') {
        const counter = container.querySelector?.('[data-v2-verification-counts]');
        const report = viewState.lastData?.verificationRes?.data;
        if (!counter || !report) return false;
        const caption = verificationCaption(report);
        if (counter.textContent !== caption) counter.textContent = caption;
        return true;
      }
      if (routeState.id === 'agents' || routeState.id === 'automations') {
        if (!viewState.lastData) return false;
        renderLoaded(container, routeState, viewState.lastData, viewSeq);
        return true;
      }
      return false;
    }

    return {
      viewState,
      loadRoute,
      refreshFromSummary,
      cancelInFlight,
      dispose() {
        cancelInFlight();
        disposeChart();
        workbenchSample = null;
        viewState.lastData = null;
      },
      getStats() {
        return {
          hasActiveChart: activeChart !== null,
          hasActiveObserver: activeResizeObserver !== null,
          hasInFlightFetch: activeAbort !== null,
          currentRouteId,
        };
      },
    };
  }

  const api = {
    SENSITIVE_ROUTES,
    DEVICE_GROUPS,
    TIME_RANGES,
    TASK_FILTERS,
    createV2ViewController,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.FleetV2Views = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : window);
