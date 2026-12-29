(function (root) {
  'use strict';

  const STATE_META = {
    fresh: { label: '', mark: '' },
    stale: { label: '已过期', mark: '▲' },
    pending: { label: '待采集', mark: '○' },
    unavailable: { label: '不可用', mark: '◆' },
  };

  const SEVERITY_META = {
    err: { key: 'err', label: '异常', mark: '◆' },
    error: { key: 'err', label: '异常', mark: '◆' },
    critical: { key: 'err', label: '异常', mark: '◆' },
    warn: { key: 'warn', label: '待关注', mark: '▲' },
    warning: { key: 'warn', label: '待关注', mark: '▲' },
    info: { key: 'info', label: '提示', mark: '●' },
  };

  const SOURCE_LABELS = {
    'book:hardware': '本机硬件采样',
    'book:network': '本机网络采样',
    'book:sensor': '本机温度传感器',
    'mini:mini_probe': 'Mini 探针',
    'mini:hardware': 'Mini 硬件采样',
    'mini:network': 'Mini 网络采样',
    'mini:sensor': 'Mini 温度传感器',
    'link:thunderbolt': '雷雳直连',
    thunderbolt: '雷雳直连',
    'link:tailscale': 'Tailscale 线路',
    tailscale: 'Tailscale 线路',
    'probe:http': '探针接口',
    probe: '设备探针',
    magpie: '模型网关',
    'fleet:tasks': '任务执行器',
    'fleet:gateway': '模型网关',
  };

  const DEVICE_LABELS = {
    book: 'MacBook Pro',
    mini: 'Mac mini',
    both: '双机',
    fleet: '双机集群',
  };

  const LINK_STATUS_LABELS = {
    ok: '正常',
    down: '断开',
    degraded: '降级',
    unknown: '未实测',
  };

  const AGENT_LABELS = {
    codex: 'Codex',
    claude: 'Claude',
    hermes: 'Hermes',
    workbuddy: 'WorkBuddy',
    gemini: 'Gemini',
    opencode: 'OpenCode',
    cursor: 'Cursor',
  };

  function esc(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function resolveSeverity(severity) {
    const key = String(severity || 'warn').toLowerCase();
    return SEVERITY_META[key] || SEVERITY_META.warn;
  }

  function formatDeviceName(device) {
    const key = String(device || '').toLowerCase();
    return DEVICE_LABELS[key] || String(device || '双机');
  }

  function formatSourceName(source) {
    if (!source) return '系统采样';
    const raw = String(source).trim();
    if (SOURCE_LABELS[raw]) return SOURCE_LABELS[raw];
    if (raw.startsWith('source:book:')) return '本机采样源';
    if (raw.startsWith('source:mini:')) return 'Mini 采样源';
    if (raw.startsWith('source:fleet:')) return '集群采样源';
    return raw;
  }

  function formatLinkStatus(status) {
    const key = String(status || 'unknown').toLowerCase();
    return LINK_STATUS_LABELS[key] || '未实测';
  }

  function pad2(n) {
    return n < 10 ? `0${n}` : String(n);
  }

  function parseTimeMs(iso) {
    if (!iso) return NaN;
    if (typeof iso === 'number') return Number.isFinite(iso) ? (iso > 1e12 ? iso : iso * 1000) : NaN;
    return Date.parse(String(iso));
  }

  function formatRelativeZh(iso, nowMs = Date.now()) {
    const ts = parseTimeMs(iso);
    if (!Number.isFinite(ts)) return '尚未采样';
    const diffSec = Math.round((nowMs - ts) / 1000);
    if (diffSec < -30) return '时钟超前，待核验';
    if (diffSec < 2) return '刚刚';
    if (diffSec < 60) return `${diffSec} 秒前`;
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`;
    if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`;
    return `${Math.floor(diffSec / 86400)} 天前`;
  }

  function formatZhTime(iso, nowMs = Date.now()) {
    const ts = parseTimeMs(iso);
    if (!Number.isFinite(ts)) return '尚未采样';
    const d = new Date(ts);
    const clock = `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
    return `${clock}（${formatRelativeZh(ts, nowMs)}）`;
  }

  function resolveSignalState(signal, nowMs = Date.now()) {
    if (!signal || typeof signal !== 'object') return 'unavailable';
    const base = signal.state || 'unavailable';
    if (base === 'fresh' && signal.fresh_until) {
      const exp = Date.parse(signal.fresh_until);
      if (Number.isFinite(exp) && nowMs > exp) return 'stale';
    }
    return STATE_META[base] ? base : 'unavailable';
  }

  function signalBadgeText(signal, state) {
    if (state === 'fresh') return '';
    if (state === 'pending' && signal && signal.clock_skew) return '待核验';
    return (STATE_META[state] || STATE_META.unavailable).label;
  }

  function formatSignalValue(signal) {
    if (!signal || signal.value === null || signal.value === undefined) return '—';
    const num = Number(signal.value);
    if (!Number.isFinite(num)) return '—';
    if (signal.unit === 'USD') return `$${num.toFixed(2)}`;
    if (signal.unit === 'RPM') return `${Math.round(num)} RPM`;
    if (signal.unit === '%') return `${num.toFixed(1)}%`;
    if (signal.unit === '°C') return `${num.toFixed(1)}°C`;
    if (signal.unit === 'KiB/s') {
      if (num >= 1024) return `${(num / 1024).toFixed(1)} MiB/s`;
      return `${num.toFixed(1)} KiB/s`;
    }
    return `${num} ${signal.unit || ''}`.trim();
  }

  function latestDeviceTimestamp(dev) {
    const metrics = dev?.metrics || {};
    let best = NaN;
    let bestIso = null;
    for (const sig of Object.values(metrics)) {
      if (!sig || !sig.sampled_at || sig.clock_skew) continue;
      const ms = parseTimeMs(sig.sampled_at);
      if (Number.isFinite(ms) && (!Number.isFinite(best) || ms > best)) {
        best = ms;
        bestIso = sig.sampled_at;
      }
    }
    return bestIso || dev?.last_success_at || null;
  }

  function createV2Store() {
    const store = {
      snapshotLoaded: false,
      epoch: '',
      cursor: 0,
      sampleSeq: 0,
      summary: null,
      selectedIncidentId: null,
      selectedHost: null,
      selectedDeviceDetail: null,
      pendingEvents: [],
      resyncCount: 0,
      streamState: 'pending',
    };

    function applyReliableEvent(type, payload) {
      if (!payload || typeof payload !== 'object') return { applied: false, needResync: false };
      if (payload.epoch && store.epoch && payload.epoch !== store.epoch) {
        return { applied: false, needResync: true };
      }
      const cursor = payload.cursor;
      if (!Number.isInteger(cursor) || cursor <= store.cursor) {
        return { applied: false, needResync: false };
      }
      if (cursor > store.cursor + 1) {
        return { applied: false, needResync: true };
      }
      store.cursor = cursor;
      if (!store.summary) return { applied: true, needResync: false };
      store.summary.cursor = cursor;
      if (type === 'change') {
        if (payload.kind === 'incident_updated' && payload.incident) {
          const list = (store.summary.incidents || []).filter((it) => it.id !== payload.incident.id);
          list.unshift(payload.incident);
          store.summary.incidents = list;
        } else if (payload.kind === 'incident_cleared' && payload.id) {
          store.summary.incidents = (store.summary.incidents || []).filter((it) => it.id !== payload.id);
        } else if (payload.kind === 'tasks_updated' && payload.tasks) {
          store.summary.tasks = payload.tasks;
        } else if (payload.kind === 'gateway_updated' && payload.gateway) {
          store.summary.gateway = payload.gateway;
        }
      } else if (type === 'action' && payload.action) {
        const opId = payload.action.op_id;
        const prev = (store.summary.recent_actions || []).filter((it) => !opId || it.op_id !== opId);
        const actions = [payload.action, ...prev].slice(0, 20);
        store.summary.recent_actions = actions;
        if (payload.action.resource_key && Number.isInteger(payload.action.resource_revision)) {
          store.summary.resource_revisions = {
            ...(store.summary.resource_revisions || {}),
            [payload.action.resource_key]: payload.action.resource_revision,
          };
        }
      }
      return { applied: true, needResync: false };
    }

    function applyTelemetryEvent(payload) {
      if (!payload || typeof payload !== 'object') return { applied: false, needResync: false };
      if (payload.epoch && store.epoch && payload.epoch !== store.epoch) {
        return { applied: false, needResync: true };
      }
      const seq = payload.sample_seq;
      if (!Number.isInteger(seq) || seq <= store.sampleSeq) {
        return { applied: false, needResync: false };
      }
      // Telemetry advances only sampleSeq and NEVER overwrites reliable cursor.
      store.sampleSeq = seq;
      if (store.summary && payload.host && store.summary.devices?.[payload.host]) {
        const dev = store.summary.devices[payload.host];
        if (typeof payload.device_online === 'boolean') {
          dev.reachability = { ...(dev.reachability || {}), device_online: payload.device_online };
        }
        if (payload.metrics && typeof payload.metrics === 'object') {
          dev.metrics = { ...(dev.metrics || {}), ...payload.metrics };
        }
        if (payload.thermal_guard && typeof payload.thermal_guard === 'object') {
          dev.thermal_guard = payload.thermal_guard;
        }
      }
      return { applied: true, needResync: false };
    }

    function ingestEvent(type, payload) {
      if (type === 'resync') {
        return { applied: false, needResync: true };
      }
      if (!store.snapshotLoaded) {
        store.pendingEvents.push({ type, payload });
        return { applied: false, needResync: false, buffered: true };
      }
      if (type === 'telemetry') return applyTelemetryEvent(payload);
      if (type === 'change' || type === 'action') return applyReliableEvent(type, payload);
      return { applied: false, needResync: false };
    }

    function applySnapshot(snap) {
      if (!snap || snap.ok !== true) return { applied: false, rejected: true, needResync: false, epochChanged: false };
      const snapEpoch = String(snap.epoch || '');
      const snapCursor = Number.isInteger(snap.cursor) ? snap.cursor : 0;
      const snapSampleSeq = Number.isInteger(snap.sample_seq) ? snap.sample_seq : 0;

      // Reject regressive snapshots within the same server epoch.
      if (store.snapshotLoaded && store.epoch && snapEpoch && snapEpoch === store.epoch) {
        if (snapCursor < store.cursor || (snapCursor === store.cursor && snapSampleSeq < store.sampleSeq)) {
          return { applied: false, rejected: true, needResync: false, epochChanged: false };
        }
      }
      const epochChanged = Boolean(store.epoch && snapEpoch && snapEpoch !== store.epoch);
      store.epoch = snapEpoch;
      store.cursor = snapCursor;
      store.sampleSeq = snapSampleSeq;
      store.summary = snap;
      store.snapshotLoaded = true;

      const queued = store.pendingEvents.splice(0, store.pendingEvents.length);
      let needResync = false;
      for (const item of queued) {
        const res = ingestEvent(item.type, item.payload);
        if (res.needResync) needResync = true;
      }
      return { applied: true, rejected: false, needResync, epochChanged };
    }

    return { store, applySnapshot, ingestEvent };
  }

  function mountV2App(win = root) {
    const doc = win.document;
    if (!doc) return null;
    const { store, applySnapshot, ingestEvent } = createV2Store();
    let source = null;
    let streamGen = 0;
    let sourceEpoch = '';
    let reconnectTimer = null;
    const INIT_BACKOFF_MS = [1500, 3000, 6000, 12000];
    let initRetryTimer = null;
    let initRetryAttempts = 0;
    let initRetryPendingOnShow = false;
    let initialRouteLoaded = false;
    let initialSleeplessLoaded = false;
    let resyncInFlight = null;
    let inspectSeq = 0;
    let inspectAbort = null;
    let lastTriggerEl = null;
    let inspectorSignature = '';
    let pointerTarget = null;
    let deferredRender = false;

    const deviceRows = new Map();
    const incidentNodes = new Map();
    const timelineNodes = new Map();
    let kpiRefs = null;
    let devicesEmptyEl = null;
    let incidentsEmptyEl = null;
    let timelineEmptyEl = null;

    function el(tag, className, text) {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined && text !== null) node.textContent = String(text);
      return node;
    }

    function setTag(tagEl, state, customText) {
      if (!tagEl) return;
      const text = customText !== undefined ? customText : (STATE_META[state] || STATE_META.unavailable).label;
      if (!text) {
        tagEl.hidden = true;
        tagEl.textContent = '';
        delete tagEl.dataset.state;
        return;
      }
      tagEl.hidden = false;
      tagEl.dataset.state = state;
      tagEl.textContent = text;
    }

    function nodeInside(container, target) {
      if (!container || !target) return false;
      if (typeof container.contains === 'function') return container.contains(target);
      return container === target;
    }

    function isUserInteractingIn(container) {
      if (!container) return false;
      if (pointerTarget && nodeInside(container, pointerTarget)) return true;
      if (typeof win.getSelection === 'function') {
        try {
          const sel = win.getSelection();
          if (sel && !sel.isCollapsed && (nodeInside(container, sel.anchorNode) || nodeInside(container, sel.focusNode))) {
            return true;
          }
        } catch (_) {}
      }
      return false;
    }

    function onPointerDown(ev) {
      pointerTarget = ev && ev.target ? ev.target : null;
    }
    function onPointerEnd() {
      const hadPointer = pointerTarget !== null;
      pointerTarget = null;
      if (hadPointer && deferredRender && store.summary) {
        deferredRender = false;
        renderAll();
      }
    }
    if (typeof doc.addEventListener === 'function') {
      doc.addEventListener('pointerdown', onPointerDown, true);
      doc.addEventListener('pointerup', onPointerEnd, true);
      doc.addEventListener('pointercancel', onPointerEnd, true);
    }

    function ensureDeviceRow(wrap, host) {
      if (deviceRows.has(host)) return deviceRows.get(host);
      const row = el('article', 'v2-device-row');
      row.dataset.deviceCard = host;

      const idCol = el('div', 'v2-dev-id');
      const nameLine = el('div', 'v2-dev-name-line');
      const nameEl = el('span', 'v2-device-name', formatDeviceName(host));
      const statusTag = el('span', 'v2-tag');
      statusTag.hidden = true;
      nameLine.appendChild(nameEl);
      nameLine.appendChild(statusTag);
      const subEl = el('div', 'v2-dev-sub', '等待采样');
      idCol.appendChild(nameLine);
      idCol.appendChild(subEl);

      const cpuCell = el('div', 'v2-cell v2-cell-cpu');
      const cpuTop = el('div', 'v2-cell-top');
      const cpuLbl = el('span', 'v2-mobile-label', 'CPU');
      const cpuVal = el('span', 'v2-meter', '—');
      const cpuTag = el('span', 'v2-tag');
      cpuTag.hidden = true;
      cpuTop.appendChild(cpuLbl);
      cpuTop.appendChild(cpuVal);
      cpuTop.appendChild(cpuTag);
      const cpuGauge = el('span', 'v2-gauge');
      const cpuBar = el('i');
      cpuBar.style.width = '0%';
      cpuGauge.appendChild(cpuBar);
      cpuCell.appendChild(cpuTop);
      cpuCell.appendChild(cpuGauge);

      const memCell = el('div', 'v2-cell v2-cell-mem');
      const memTop = el('div', 'v2-cell-top');
      const memLbl = el('span', 'v2-mobile-label', '内存');
      const memVal = el('span', 'v2-meter', '—');
      const memTag = el('span', 'v2-tag');
      memTag.hidden = true;
      memTop.appendChild(memLbl);
      memTop.appendChild(memVal);
      memTop.appendChild(memTag);
      const memGauge = el('span', 'v2-gauge ram');
      const memBar = el('i');
      memBar.style.width = '0%';
      memGauge.appendChild(memBar);
      memCell.appendChild(memTop);
      memCell.appendChild(memGauge);

      const netCell = el('div', 'v2-cell v2-cell-net');
      const tempTop = el('div', 'v2-cell-top');
      const tempLbl = el('span', 'v2-mobile-label', '温度');
      const tempVal = el('span', 'v2-meter', '—');
      const tempTag = el('span', 'v2-tag');
      tempTag.hidden = true;
      tempTop.appendChild(tempLbl);
      tempTop.appendChild(tempVal);
      tempTop.appendChild(tempTag);
      const netSub = el('div', 'v2-cell-sub v2-mono', '↓ — · ↑ —');
      netCell.appendChild(tempTop);
      netCell.appendChild(netSub);

      const actCol = el('div', 'v2-dev-act');
      const btn = el('button', 'v2-btn v2-btn-sm', '详情');
      btn.type = 'button';
      btn.dataset.inspectDevice = host;
      btn.addEventListener('click', () => {
        void inspectDevice(host, btn);
      });
      actCol.appendChild(btn);

      row.appendChild(idCol);
      row.appendChild(cpuCell);
      row.appendChild(memCell);
      row.appendChild(netCell);
      row.appendChild(actCol);
      wrap.appendChild(row);

      const refs = {
        row, nameEl, statusTag, subEl,
        cpuCell, cpuVal, cpuTag, cpuBar,
        memCell, memVal, memTag, memBar,
        netCell, tempVal, tempTag, netSub, btn,
      };
      deviceRows.set(host, refs);
      return refs;
    }

    function summarizeDeviceCoverage(summary, nowMs) {
      const devices = summary?.devices && typeof summary.devices === 'object' ? summary.devices : {};
      let present = 0;
      let observed = 0;
      let confirmedFresh = 0;
      for (const host of ['book', 'mini']) {
        const dev = devices[host];
        if (!dev || typeof dev !== 'object') continue;
        present += 1;
        const reach = dev.reachability || {};
        const metrics = dev.metrics || {};
        const cpuState = resolveSignalState(metrics.cpu_pct, nowMs);
        const memState = resolveSignalState(metrics.memory_pct, nowMs);
        const tempState = resolveSignalState(metrics.temperature_c, nowMs);
        const hasAnyMetric = [metrics.cpu_pct, metrics.memory_pct, metrics.temperature_c, metrics.down_kbps, metrics.up_kbps]
          .some((sig) => sig && (Number.isFinite(Number(sig.value)) || (sig.state && sig.state !== 'pending')));
        const hasReach = typeof reach.device_online === 'boolean';
        if (hasAnyMetric || hasReach) observed += 1;
        if (reach.device_online === true && (cpuState === 'fresh' || memState === 'fresh' || tempState === 'fresh')) {
          confirmedFresh += 1;
        }
      }
      return { present, observed, confirmedFresh };
    }

    function renderDevices(nowMs) {
      const wrap = doc.getElementById('v2-devices');
      if (!wrap || !store.summary || typeof doc.createElement !== 'function') return;
      const devices = store.summary.devices || {};
      const hasDevices = Boolean(devices.book || devices.mini);
      if (!hasDevices) {
        for (const [host, refs] of deviceRows.entries()) {
          if (refs.row.parentNode === wrap) wrap.removeChild(refs.row);
          deviceRows.delete(host);
        }
        if (!devicesEmptyEl) {
          devicesEmptyEl = el('div', 'v2-empty-note', '暂未采集到双机设备数据。');
          wrap.appendChild(devicesEmptyEl);
        }
        return;
      }
      if (devicesEmptyEl && devicesEmptyEl.parentNode === wrap) {
        wrap.removeChild(devicesEmptyEl);
        devicesEmptyEl = null;
      }
      for (const host of ['book', 'mini']) {
        const dev = devices[host];
        if (!dev) continue;
        const refs = ensureDeviceRow(wrap, host);
        const reach = dev.reachability || {};
        const metrics = dev.metrics || {};
        const cpuState = resolveSignalState(metrics.cpu_pct, nowMs);
        const memState = resolveSignalState(metrics.memory_pct, nowMs);
        const tempState = resolveSignalState(metrics.temperature_c, nowMs);

        refs.nameEl.textContent = dev.label || formatDeviceName(host);
        if (reach.device_online === false) {
          setTag(refs.statusTag, 'unavailable', '离线');
        } else if (reach.device_online === null || reach.device_online === undefined) {
          setTag(refs.statusTag, 'pending', '待采集');
        } else if (cpuState === 'stale' && memState === 'stale') {
          setTag(refs.statusTag, 'stale', '读数过期');
        } else {
          setTag(refs.statusTag, 'fresh', '');
        }

        const latestIso = latestDeviceTimestamp(dev);
        const relText = formatRelativeZh(latestIso, nowMs);
        const thermalHint = dev.thermal_guard?.temperature_confirmed === false && reach.device_online !== false
          ? ' · 温度待确认'
          : '';
        refs.subEl.textContent = `${relText}${thermalHint}`;

        refs.cpuCell.dataset.state = cpuState;
        refs.cpuVal.textContent = formatSignalValue(metrics.cpu_pct);
        setTag(refs.cpuTag, cpuState, signalBadgeText(metrics.cpu_pct, cpuState));
        const cpuNum = Number(metrics.cpu_pct?.value);
        refs.cpuBar.style.width = Number.isFinite(cpuNum) ? `${Math.max(0, Math.min(100, cpuNum))}%` : '0%';

        refs.memCell.dataset.state = memState;
        refs.memVal.textContent = formatSignalValue(metrics.memory_pct);
        setTag(refs.memTag, memState, signalBadgeText(metrics.memory_pct, memState));
        const memNum = Number(metrics.memory_pct?.value);
        refs.memBar.style.width = Number.isFinite(memNum) ? `${Math.max(0, Math.min(100, memNum))}%` : '0%';

        refs.netCell.dataset.state = tempState;
        refs.tempVal.textContent = formatSignalValue(metrics.temperature_c);
        setTag(refs.tempTag, tempState, signalBadgeText(metrics.temperature_c, tempState));
        const downState = resolveSignalState(metrics.down_kbps, nowMs);
        const upState = resolveSignalState(metrics.up_kbps, nowMs);
        const netStaleNote = (downState === 'stale' || upState === 'stale') ? ' · 已过期' : '';
        refs.netSub.textContent = `↓ ${formatSignalValue(metrics.down_kbps)} · ↑ ${formatSignalValue(metrics.up_kbps)}${netStaleNote}`;

        const isDim = reach.device_online === false || (cpuState === 'stale' && memState === 'stale');
        refs.row.classList.toggle('is-dim', isDim);
        refs.row.classList.toggle('is-selected', store.selectedHost === host && Boolean(store.selectedDeviceDetail));
      }
    }

    function ensureKpiStrip(wrap) {
      if (kpiRefs) return kpiRefs;
      function makeKpi(label) {
        const box = el('div', 'v2-kpi');
        const k = el('div', 'v2-kpi-k');
        const kLabel = el('span', '', label);
        const kTag = el('span', 'v2-tag');
        kTag.hidden = true;
        k.appendChild(kLabel);
        k.appendChild(kTag);
        const v = el('div', 'v2-kpi-v', '—');
        const sub = el('div', 'v2-kpi-sub', '');
        box.appendChild(k);
        box.appendChild(v);
        box.appendChild(sub);
        wrap.appendChild(box);
        return { box, tag: kTag, val: v, sub };
      }
      kpiRefs = {
        tasks: makeKpi('运行中任务'),
        gateway: makeKpi('在途模型请求'),
        cost: makeKpi('今日模型费用'),
      };
      return kpiRefs;
    }

    function renderKpis(nowMs) {
      const wrap = doc.getElementById('v2-kpis');
      if (!wrap || !store.summary || typeof doc.createElement !== 'function') return;
      const refs = ensureKpiStrip(wrap);
      const tasks = store.summary.tasks || {};
      const gw = store.summary.gateway || {};
      const costSig = gw.today_cost_usd;
      const costState = resolveSignalState(costSig, nowMs);
      const taskState = resolveSignalState({ state: tasks.state, fresh_until: tasks.fresh_until }, nowMs);
      const gwState = gw.in_flight_requests === null || gw.in_flight_requests === undefined
        ? (gw.sampled_at ? 'unavailable' : 'pending')
        : resolveSignalState({ state: gw.state, fresh_until: gw.fresh_until }, nowMs);

      refs.tasks.box.dataset.state = taskState;
      setTag(refs.tasks.tag, taskState, signalBadgeText(tasks, taskState));
      refs.tasks.val.textContent = tasks.running_count === null || tasks.running_count === undefined ? '—' : String(tasks.running_count);
      const pendingTxt = tasks.pending_approvals === null || tasks.pending_approvals === undefined ? '—' : String(tasks.pending_approvals);
      const abnTxt = tasks.abnormal_count === null || tasks.abnormal_count === undefined ? '—' : String(tasks.abnormal_count);
      refs.tasks.sub.textContent = `待审批 ${pendingTxt} · 异常 ${abnTxt}`;

      refs.gateway.box.dataset.state = gwState;
      setTag(refs.gateway.tag, gwState, signalBadgeText(gw, gwState));
      refs.gateway.val.textContent = gw.in_flight_requests === null || gw.in_flight_requests === undefined ? '—' : String(gw.in_flight_requests);
      refs.gateway.sub.textContent = gwState === 'unavailable' ? '网关未返回在途数' : '来自模型网关';

      refs.cost.box.dataset.state = costState;
      setTag(refs.cost.tag, costState, signalBadgeText(costSig, costState));
      refs.cost.val.textContent = formatSignalValue(costSig);
      refs.cost.sub.textContent = costSig?.sampled_at ? formatRelativeZh(costSig.sampled_at, nowMs) : '等待统计';

      const actTime = doc.getElementById('v2-activity-time');
      if (actTime) {
        const latestTs = tasks.sampled_at || gw.sampled_at || null;
        actTime.textContent = latestTs ? `更新于 ${formatRelativeZh(latestTs, nowMs)}` : '待采集';
      }
    }

    function renderTimeline(nowMs) {
      const wrap = doc.getElementById('v2-timeline');
      if (!wrap || !store.summary || typeof doc.createElement !== 'function') return;
      const tasks = store.summary.tasks || {};
      const gw = store.summary.gateway || {};
      const rows = [];

      for (const item of (tasks.items || [])) {
        if (!item) continue;
        const hostName = formatDeviceName(item.host);
        const rawName = AGENT_LABELS[String(item.name || '').toLowerCase()] || item.name || item.id || '任务';
        const cntSuffix = Number.isInteger(item.count) && item.count > 1 ? ` ×${item.count}` : '';
        const st = String(item.status || 'running').toLowerCase();
        const cls = st === 'abnormal' || st === 'error' ? 'err' : st === 'waiting' ? 'wait' : 'run';
        const label = cls === 'err' ? `${hostName}异常` : cls === 'wait' ? `${hostName}等待中` : `${hostName}运行中`;
        rows.push({
          key: `t:${item.id || rawName}`,
          name: `${rawName}${cntSuffix}`,
          cls,
          lead: cls === 'wait' ? 42 : cls === 'err' ? 28 : 16,
          active: cls === 'wait' ? 58 : cls === 'err' ? 72 : 84,
          status: label,
        });
      }

      for (const route of (gw.routes || [])) {
        if (!route || !route.count) continue;
        const appLabel = AGENT_LABELS[String(route.app_type || '').toLowerCase()] || route.app_type || '模型请求';
        const modelText = route.model ? ` · ${route.model}` : '';
        rows.push({
          key: `g:${route.app_type}:${route.provider_id}:${route.model}`,
          name: `${appLabel}${modelText}`,
          cls: 'request',
          lead: 20,
          active: Math.min(80, 24 + route.count * 16),
          status: `在途 ${route.count}`,
        });
      }

      const activeKeys = new Set(rows.map((r) => r.key));
      for (const [key, refs] of timelineNodes.entries()) {
        if (!activeKeys.has(key)) {
          if (refs.rowEl.parentNode === wrap) wrap.removeChild(refs.rowEl);
          timelineNodes.delete(key);
        }
      }

      if (!rows.length) {
        if (!timelineEmptyEl) {
          timelineEmptyEl = el('div', 'v2-empty-note');
          wrap.appendChild(timelineEmptyEl);
        }
        const runningCount = Number.isInteger(tasks.running_count) ? tasks.running_count : null;
        const inFlightCount = Number.isInteger(gw.in_flight_requests) ? gw.in_flight_requests : null;
        const activeParts = [];
        if (runningCount !== null && runningCount > 0) activeParts.push(`运行中任务 ${runningCount} 项`);
        if (inFlightCount !== null && inFlightCount > 0) activeParts.push(`在途模型请求 ${inFlightCount} 个`);
        if (activeParts.length) {
          timelineEmptyEl.textContent = `已观测到 ${activeParts.join('、')}，但当前缺少明细条目。`;
        } else if (runningCount === 0 && inFlightCount === 0) {
          timelineEmptyEl.textContent = '当前确无运行中的任务或模型在途请求。';
        } else if (runningCount === 0) {
          timelineEmptyEl.textContent = '当前确无运行中任务；模型在途请求待采集。';
        } else if (inFlightCount === 0) {
          timelineEmptyEl.textContent = '当前确无模型在途请求；运行中任务待采集。';
        } else {
          timelineEmptyEl.textContent = `任务与网关摘要暂未就绪（${formatRelativeZh(tasks.sampled_at || gw.sampled_at, nowMs)}）。`;
        }
        return;
      }

      if (timelineEmptyEl && timelineEmptyEl.parentNode === wrap) {
        wrap.removeChild(timelineEmptyEl);
        timelineEmptyEl = null;
      }

      rows.forEach((item, idx) => {
        let refs = timelineNodes.get(item.key);
        if (!refs) {
          const rowEl = el('div', 'v2-job');
          const nameEl = el('span', 'v2-job-name');
          const barsEl = el('span', 'v2-bars');
          barsEl.setAttribute('aria-hidden', 'true');
          const leadBar = el('i');
          const activeBar = el('i');
          barsEl.appendChild(leadBar);
          barsEl.appendChild(activeBar);
          const statusEl = el('span', 'v2-job-status');
          rowEl.appendChild(nameEl);
          rowEl.appendChild(barsEl);
          rowEl.appendChild(statusEl);
          refs = { rowEl, nameEl, leadBar, activeBar, statusEl };
          timelineNodes.set(item.key, refs);
        }
        refs.nameEl.textContent = item.name;
        refs.leadBar.style.width = `${item.lead}%`;
        refs.activeBar.className = item.cls;
        refs.activeBar.style.width = `${item.active}%`;
        refs.statusEl.className = `v2-job-status ${item.cls}`;
        refs.statusEl.textContent = item.status;

        const currentAt = wrap.children ? wrap.children[idx] : null;
        if (currentAt !== refs.rowEl) {
          if (currentAt && typeof wrap.insertBefore === 'function') {
            wrap.insertBefore(refs.rowEl, currentAt);
          } else {
            wrap.appendChild(refs.rowEl);
          }
        }
      });
    }

    function renderIncidents(nowMs) {
      const wrap = doc.getElementById('v2-incidents');
      const counter = doc.getElementById('v2-incidents-count');
      if (!wrap || !store.summary || typeof doc.createElement !== 'function') return;
      const incidents = store.summary.incidents || [];
      const cov = summarizeDeviceCoverage(store.summary, nowMs);
      if (counter) {
        if (incidents.length) counter.textContent = `${incidents.length} 项待关注`;
        else if (cov.confirmedFresh === 2) counter.textContent = '当前无异常';
        else if (cov.observed > 0) counter.textContent = '部分设备待确认';
        else counter.textContent = '等待设备读数';
      }

      const interacting = isUserInteractingIn(wrap);
      const seenIds = new Set();

      if (!incidents.length) {
        if (interacting) {
          deferredRender = true;
          return;
        }
        for (const [id, refs] of incidentNodes.entries()) {
          if (refs.btn.parentNode === wrap) wrap.removeChild(refs.btn);
          incidentNodes.delete(id);
        }
        const emptyText = cov.confirmedFresh === 2
          ? '双机运行平稳，暂无活动异常。'
          : cov.observed > 0
            ? '暂无已上报异常，但部分设备离线、读数过期或尚未采集完成。'
            : '暂未收到双机有效读数，暂无法判定双机平稳。';
        if (!incidentsEmptyEl) {
          incidentsEmptyEl = el('div', 'v2-empty-note', emptyText);
          wrap.appendChild(incidentsEmptyEl);
        } else {
          incidentsEmptyEl.textContent = emptyText;
        }
        return;
      }

      if (incidentsEmptyEl && incidentsEmptyEl.parentNode === wrap) {
        wrap.removeChild(incidentsEmptyEl);
        incidentsEmptyEl = null;
      }

      incidents.forEach((inc, idx) => {
        const id = String(inc.id || `inc-${idx}`);
        seenIds.add(id);
        const sev = resolveSeverity(inc.severity);
        let refs = incidentNodes.get(id);
        if (!refs) {
          const btn = el('button', 'v2-incident-item');
          btn.type = 'button';
          btn.dataset.incidentId = id;
          const titleRow = el('div', 'v2-incident-title');
          const titleSpan = el('span');
          const tagEl = el('span', 'v2-tag');
          titleRow.appendChild(titleSpan);
          titleRow.appendChild(tagEl);
          const metaEl = el('div', 'v2-incident-meta');
          btn.appendChild(titleRow);
          btn.appendChild(metaEl);
          btn.addEventListener('click', () => {
            cancelPendingInspect();
            lastTriggerEl = btn;
            store.selectedIncidentId = id;
            store.selectedHost = null;
            store.selectedDeviceDetail = null;
            doc.body.classList.add('mobile-detail-open');
            renderAll();
          });
          refs = { btn, titleSpan, tagEl, metaEl };
          incidentNodes.set(id, refs);
          wrap.appendChild(btn);
        }
        refs.titleSpan.textContent = inc.title || id;
        refs.tagEl.dataset.severity = sev.key;
        delete refs.tagEl.dataset.state;
        refs.tagEl.textContent = sev.label;
        refs.metaEl.textContent = `${formatDeviceName(inc.device)} · ${formatSourceName(inc.source)} · ${formatZhTime(inc.observed_at, nowMs)}`;
        refs.btn.classList.toggle('selected', !store.selectedDeviceDetail && store.selectedIncidentId === id);

        if (!interacting) {
          const currentAt = wrap.children ? wrap.children[idx] : null;
          if (currentAt !== refs.btn) {
            if (currentAt && typeof wrap.insertBefore === 'function') {
              wrap.insertBefore(refs.btn, currentAt);
            } else {
              wrap.appendChild(refs.btn);
            }
          }
        } else {
          deferredRender = true;
        }
      });

      if (!interacting) {
        for (const [id, refs] of incidentNodes.entries()) {
          if (!seenIds.has(id)) {
            if (refs.btn.parentNode === wrap) wrap.removeChild(refs.btn);
            incidentNodes.delete(id);
          }
        }
      } else {
        deferredRender = true;
      }
    }

    function patchInspectorRelativeTimes(bodyEl, nowMs) {
      if (!bodyEl || typeof bodyEl.querySelectorAll !== 'function') return;
      bodyEl.querySelectorAll('[data-rel-iso]').forEach((node) => {
        const iso = node.dataset?.relIso;
        if (iso) node.textContent = formatZhTime(iso, nowMs);
      });
    }

    function renderInspector(nowMs) {
      const inspectorEl = doc.getElementById('v2-inspector');
      const titleEl = doc.getElementById('v2-inspector-title');
      const bodyEl = doc.getElementById('v2-inspector-body');
      const backBtn = doc.getElementById('v2-btn-back');
      if (!titleEl || !bodyEl || !store.summary) return;
      if (backBtn) backBtn.hidden = !doc.body.classList.contains('mobile-detail-open');

      if (isUserInteractingIn(inspectorEl)) {
        deferredRender = true;
        return;
      }

      if (store.selectedDeviceDetail) {
        const dev = store.selectedDeviceDetail.device || {};
        const links = dev.reachability?.links || {};
        const sig = JSON.stringify({
          mode: 'device',
          host: dev.host,
          reach: dev.reachability,
          last: dev.last_success_at,
          tg: dev.thermal_guard,
          inc: (store.selectedDeviceDetail.incidents || []).map((i) => i.id),
        });
        if (sig === inspectorSignature) {
          patchInspectorRelativeTimes(bodyEl, nowMs);
          return;
        }
        inspectorSignature = sig;
        titleEl.textContent = `${dev.label || formatDeviceName(dev.host)} · 连接与采样`;
        const linkItems = Object.entries(links).map(([name, info]) => {
          const st = String(info?.status || 'unknown').toLowerCase();
          const cls = st === 'ok' ? 'good' : st === 'down' ? 'err' : st === 'degraded' ? 'warn' : '';
          const lat = info?.latency_ms != null ? ` · ${esc(info.latency_ms)} ms` : '';
          return `<li class="${cls}"><b>${esc(formatSourceName(name))} · ${esc(formatLinkStatus(st))}${lat}</b><small>${esc(info?.detail || '暂无补充说明')}</small></li>`;
        }).join('');
        bodyEl.innerHTML = `
          <div class="v2-inspector-kicker">${esc(formatDeviceName(dev.host))} / 连接证据</div>
          <dl class="v2-detail-kv">
            <dt>设备在线</dt><dd>${dev.reachability?.device_online === true ? '在线' : dev.reachability?.device_online === false ? '离线' : '待采集'}</dd>
            <dt>探针状态</dt><dd>${dev.reachability?.probe_readable === true ? '可读' : dev.reachability?.probe_readable === false ? '读取失败' : '待采集'}</dd>
            <dt>SSH 连接</dt><dd>${dev.reachability?.ssh_available === true ? '可达' : dev.reachability?.ssh_available === false ? '不可达' : '未实测'}</dd>
            <dt>温控策略</dt><dd>${dev.thermal_guard?.temperature_confirmed === true ? '温度已确认，正常运行' : '温度未确认，保持保守限流'}</dd>
            <dt>最近采样</dt><dd data-rel-iso="${esc(dev.last_success_at || '')}">${esc(formatZhTime(dev.last_success_at, nowMs))}</dd>
          </dl>
          <ol class="v2-track">
            ${linkItems || '<li><b>本机直接采集</b><small>无需跨机链路转发</small></li>'}
          </ol>
        `;
        return;
      }

      const incidents = store.summary.incidents || [];
      const selected = incidents.find((it) => it.id === store.selectedIncidentId) || incidents[0] || null;
      if (selected) {
        store.selectedIncidentId = selected.id;
        const sev = resolveSeverity(selected.severity);
        const sig = JSON.stringify({ mode: 'incident', selected });
        if (sig === inspectorSignature) {
          patchInspectorRelativeTimes(bodyEl, nowMs);
          return;
        }
        inspectorSignature = sig;
        titleEl.textContent = '异常详情';
        const targetTab = selected.action?.tab ? `/?tab=${encodeURIComponent(selected.action.tab)}` : '/';
        const affected = (selected.affected_tasks || []).length ? selected.affected_tasks.join('、') : '暂未影响正在执行的任务';
        bodyEl.innerHTML = `
          <div class="v2-inspector-kicker"><span class="v2-tag" data-severity="${esc(sev.key)}">${esc(sev.label)}</span><span>${esc(formatDeviceName(selected.device))}</span></div>
          <p class="v2-inspector-summary"><strong>${esc(selected.title || selected.id)}</strong><br />${esc(selected.detail || '请核对设备与线路状态。')}</p>
          <dl class="v2-detail-kv">
            <dt>信息来源</dt><dd>${esc(formatSourceName(selected.source))}</dd>
            <dt>观测时间</dt><dd data-rel-iso="${esc(selected.observed_at || '')}">${esc(formatZhTime(selected.observed_at, nowMs))}</dd>
            <dt>受影响任务</dt><dd>${esc(affected)}</dd>
            <dt>处置策略</dt><dd>${selected.auto_dispatch_hermes ? '已启用自动派修' : '单路径异常仅提示，不自动派修'}</dd>
          </dl>
          <div class="v2-inspector-foot">
            <a class="v2-btn primary" href="${esc(targetTab)}">${esc(selected.action?.label || '前往所属页面')}</a>
          </div>
        `;
        return;
      }

      const actions = store.summary.recent_actions || [];
      const pending = store.summary.tasks?.pending_approvals;
      const cov = summarizeDeviceCoverage(store.summary, nowMs);
      const coverageState = cov.confirmedFresh === 2 ? 'fresh' : cov.observed > 0 ? 'partial' : 'none';
      const sig = JSON.stringify({ mode: 'overview', pending, actions, coverageState });
      if (sig === inspectorSignature) {
        patchInspectorRelativeTimes(bodyEl, nowMs);
        return;
      }
      inspectorSignature = sig;
      titleEl.textContent = '待审批与最近操作';
      const kickerText = coverageState === 'fresh'
        ? '当前无活动异常'
        : coverageState === 'partial'
          ? '部分设备待确认'
          : '等待双机读数';
      const emptyActionItem = coverageState === 'fresh'
        ? '<li class="good"><b>双机状态正常</b><small>最近暂无操作回执记录</small></li>'
        : coverageState === 'partial'
          ? '<li class="warn"><b>部分设备待确认</b><small>最近暂无操作回执记录</small></li>'
          : '<li><b>等待双机读数</b><small>暂未收到有效读数，最近暂无操作回执记录</small></li>';
      bodyEl.innerHTML = `
        <div class="v2-inspector-kicker">${esc(kickerText)}</div>
        <p class="v2-inspector-summary">待审批项：<strong>${pending === null || pending === undefined ? '—' : esc(pending)}</strong></p>
        <ol class="v2-track">
          ${actions.length
            ? actions.map((act) => {
              const fmt = opsMod ? opsMod.formatOpStatus(act) : (() => {
                const st = String(act.status || '').toLowerCase();
                const cls = st === 'confirmed' || st === 'succeeded' || st === 'ok' ? 'good' : st === 'failed' || st === 'rejected' || st === 'error' ? 'err' : 'warn';
                return { label: act.status || '已记录', tone: cls, detail: act.message || '', devicesText: '' };
              })();
              const cls = fmt.tone === 'good' ? 'good' : fmt.tone === 'err' ? 'err' : 'warn';
              const title = `${formatDeviceName(act.target)}${act.label ? ` · ${act.label}` : ''} · ${fmt.label}`;
              const extra = fmt.devicesText || (act.status === 'observed_match' ? '无原命令因果证明' : (act.message || ''));
              const verifyBtn = act.status === 'unknown' && act.op_id
                ? ` <button type="button" class="v2-btn v2-btn-sm" data-v2-verify-op="${esc(act.op_id)}">复查回执</button>`
                : '';
              return `<li class="${cls}"><b>${esc(title)}</b>${extra ? `<div class="v2-muted">${esc(extra)}</div>` : ''}<small data-rel-iso="${esc(act.observed_at || '')}">${esc(formatZhTime(act.observed_at, nowMs))}</small>${verifyBtn}</li>`;
            }).join('')
            : emptyActionItem}
        </ol>
      `;
    }

    function renderHeader(nowMs) {
      const metaEl = doc.getElementById('v2-meta');
      const dotEl = doc.getElementById('v2-stream-dot');
      const histEl = doc.getElementById('v2-history-health');
      if (dotEl) dotEl.dataset.state = store.streamState;
      if (metaEl) {
        if (store.summary) {
          const connText = store.streamState === 'fresh'
            ? '实时推送已连接'
            : store.streamState === 'stale'
              ? '实时连接重连中'
              : store.streamState === 'unavailable'
                ? '连接中断，请点击同步重试'
                : '正在建立实时推送';
          metaEl.textContent = `${connText} · ${formatZhTime(store.summary.generated_at, nowMs)}`;
        } else if (store.streamState === 'unavailable') {
          metaEl.textContent = initRetryAttempts >= INIT_BACKOFF_MS.length
            ? '读取总览失败，自动重试已达上限，请点击「同步」重试'
            : '读取总览失败，将自动退避重试或点击「同步」重试';
        }
      }
      if (histEl && store.summary?.history_health) {
        const hh = store.summary.history_health;
        const cov = summarizeDeviceCoverage(store.summary, nowMs);
        if (hh.has_gap) {
          histEl.textContent = `历史记录有缺口（写入失败 ${hh.write_failures || 0} 次）`;
        } else if (cov.observed === 0) {
          histEl.textContent = '等待双机读数';
        } else {
          histEl.textContent = '历史记录正常';
        }
      }
    }

    function formatSleeplessBadge(sl, failed = false) {
      if (failed) return '合盖防休眠：读取失败';
      if (!sl || typeof sl !== 'object' || sl.ok === false) return '合盖防休眠：状态未知';
      if (typeof sl.mode_label === 'string' && sl.mode_label.trim()) {
        const lbl = sl.mode_label.trim();
        return lbl.includes('防休眠') ? lbl : `合盖防休眠：${lbl}`;
      }
      if (typeof sl.lid_label === 'string' && sl.lid_label.trim()) {
        return sl.lid_label.trim();
      }
      const lidDisabled = sl.power?.sleep_disabled;
      if (typeof lidDisabled === 'boolean') {
        return lidDisabled ? '合盖防休眠：已开启' : '合盖防休眠：已关闭';
      }
      if (sl.active === true) {
        return '防休眠：已开启（合盖状态未知）';
      }
      return '合盖防休眠：状态未知';
    }

    function renderSleeplessBadge(sl, failed = false) {
      const badge = doc.getElementById('v2-sleepless-badge');
      if (badge) badge.textContent = formatSleeplessBadge(sl, failed);
    }

    function renderAll() {
      const nowMs = Date.now();
      renderHeader(nowMs);
      if (!store.summary) return;
      if (store.summary.sleepless && typeof store.summary.sleepless === 'object') {
        renderSleeplessBadge(store.summary.sleepless, false);
      }
      renderDevices(nowMs);
      renderIncidents(nowMs);
      renderKpis(nowMs);
      renderTimeline(nowMs);
      renderInspector(nowMs);
    }

    function cancelPendingInspect() {
      inspectSeq += 1;
      if (inspectAbort) {
        try { inspectAbort.abort(); } catch (_) {}
        inspectAbort = null;
      }
    }

    async function inspectDevice(host, triggerEl) {
      cancelPendingInspect();
      const seq = inspectSeq;
      lastTriggerEl = triggerEl || doc.activeElement || null;
      store.selectedHost = host;
      const ctrl = typeof win.AbortController === 'function' ? new win.AbortController() : null;
      inspectAbort = ctrl;
      try {
        const opts = ctrl ? { signal: ctrl.signal } : undefined;
        const res = await win.fetch(`/api/v2/devices/${encodeURIComponent(host)}`, opts);
        if (seq !== inspectSeq || !res || !res.ok) return;
        const data = await res.json();
        if (seq !== inspectSeq) return;
        store.selectedDeviceDetail = data;
        store.selectedIncidentId = null;
        doc.body.classList.add('mobile-detail-open');
        renderDevices(Date.now());
        renderInspector(Date.now());
      } catch (_) {
        // Ignore aborted or failed late inspect requests cleanly.
      } finally {
        if (inspectAbort === ctrl) inspectAbort = null;
      }
    }

    async function loadSummaryAndMerge() {
      if (resyncInFlight) return resyncInFlight;
      resyncInFlight = (async () => {
        let followUp = false;
        store.resyncCount += 1;
        try {
          const res = await win.fetch('/api/v2/summary');
          if (!res || !res.ok) throw new Error(`HTTP ${res ? res.status : 'ERR'}`);
          const snap = await res.json();
          const outcome = applySnapshot(snap);
          if (controlClient && snap?.resource_revisions) {
            controlClient.syncRevisions(snap.resource_revisions);
          }
          renderAll();
          if (outcome.applied) {
            const needNewStream = !source || source._v2Closed || source.readyState === 2 || outcome.epochChanged;
            if (needNewStream) connectStream({ forceReconnect: outcome.epochChanged });
          }
          if (outcome.needResync) followUp = true;
        } finally {
          resyncInFlight = null;
          if (followUp) {
            void loadSummaryAndMerge().catch(() => {});
          }
        }
      })();
      return resyncInFlight;
    }

    function connectStream({ forceReconnect = false } = {}) {
      if (!store.snapshotLoaded || !store.epoch) return;
      if (!forceReconnect && source && !source._v2Closed && sourceEpoch === store.epoch && source.readyState !== 2) {
        return;
      }
      if (reconnectTimer) {
        win.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (source) {
        source._v2Closed = true;
        try { source.close(); } catch (_) {}
        source = null;
      }
      const gen = ++streamGen;
      sourceEpoch = store.epoch;
      const qs = new URLSearchParams();
      if (store.cursor >= 0) qs.set('after', String(store.cursor));
      if (store.epoch) qs.set('epoch', store.epoch);
      const nextSource = new win.EventSource(`/api/v2/stream?${qs.toString()}`);
      nextSource._v2Closed = false;
      source = nextSource;
      nextSource.onopen = () => {
        if (gen !== streamGen) return;
        store.streamState = 'fresh';
        renderHeader(Date.now());
      };
      nextSource.onerror = () => {
        if (gen !== streamGen) return;
        store.streamState = 'stale';
        renderHeader(Date.now());
        if (nextSource.readyState === 2 && !reconnectTimer) {
          reconnectTimer = win.setTimeout(() => {
            reconnectTimer = null;
            if (gen !== streamGen) return;
            connectStream({ forceReconnect: true });
          }, 1500);
        }
      };
      for (const evtType of ['telemetry', 'change', 'action', 'resync']) {
        nextSource.addEventListener(evtType, (ev) => {
          if (gen !== streamGen) return;
          let parsed = null;
          try { parsed = JSON.parse(ev.data); } catch (_) { return; }
          const outcome = ingestEvent(evtType, parsed);
          if (outcome.needResync) {
            void loadSummaryAndMerge().then(() => {
              if (!hiddenPaused && currentRoute.id !== 'overview' && viewCtrl) {
                void viewCtrl.loadRoute(doc.getElementById('v2-route-pane'), currentRoute);
              }
            }).catch(() => {});
            return;
          }
          if (outcome.applied) {
            if (evtType === 'action' && parsed.action) {
              controlClient?.ingestActionEvent(parsed.action);
              if (parsed.action.domain === 'sleepless' || String(parsed.action.action || '').startsWith('/api/sleepless/')) {
                void refreshSleeplessBadge();
              }
            }
            renderAll();
            if (!hiddenPaused && currentRoute.id !== 'overview' && viewCtrl) {
              const refreshed = viewCtrl.refreshFromSummary(doc.getElementById('v2-route-pane'), currentRoute);
              if (!refreshed && (evtType === 'action' || (evtType === 'change' && parsed.kind === 'gateway_updated' && currentRoute.id.startsWith('gw-')))) {
                void viewCtrl.loadRoute(doc.getElementById('v2-route-pane'), currentRoute);
              }
            }
          }
        });
      }
    }

    doc.getElementById('v2-btn-resync')?.addEventListener('click', () => {
      void attemptInitialLoad({ manual: true });
    });
    doc.getElementById('v2-btn-theme')?.addEventListener('click', () => {
      const nextTheme = doc.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      doc.documentElement.setAttribute('data-theme', nextTheme);
      const themeBtn = doc.getElementById('v2-btn-theme');
      const themeLabel = doc.getElementById('v2-theme-label');
      if (themeBtn && typeof themeBtn.setAttribute === 'function') {
        themeBtn.setAttribute('aria-pressed', String(nextTheme === 'dark'));
      }
      if (themeLabel) themeLabel.textContent = nextTheme === 'dark' ? '浅色' : '深色';
    });
    doc.getElementById('v2-btn-back')?.addEventListener('click', () => {
      cancelPendingInspect();
      doc.body.classList.remove('mobile-detail-open');
      store.selectedDeviceDetail = null;
      store.selectedHost = null;
      renderDevices(Date.now());
      renderInspector(Date.now());
      if (lastTriggerEl && typeof lastTriggerEl.focus === 'function') {
        try { lastTriggerEl.focus(); } catch (_) {}
      }
    });

    // Stage 2: Unified 6-domain / 21-route navigation, Cmd+K, mobile More sheet, history & hidden-tab pause.
    const routesMod = win.FleetV2Routes || (typeof require === 'function' ? (() => { try { return require('./routes.js'); } catch (_) { return null; } })() : null);
    const opsMod = win.FleetV2Ops || (typeof require === 'function' ? (() => { try { return require('./ops.js'); } catch (_) { return null; } })() : null);
    const viewsMod = win.FleetV2Views || (typeof require === 'function' ? (() => { try { return require('./views.js'); } catch (_) { return null; } })() : null);
    const controlClient = opsMod
      ? opsMod.createControlClient({
        fetchFn: win.fetch ? win.fetch.bind(win) : null,
        BroadcastChannelCtor: typeof win.BroadcastChannel === 'function' ? win.BroadcastChannel : null,
        sourceWindow: 'v2',
        onReceipt(receipt) {
          if (store.summary && receipt) {
            const prev = (store.summary.recent_actions || []).filter((it) => it.op_id !== receipt.op_id);
            store.summary.recent_actions = [receipt, ...prev].slice(0, 20);
            if (receipt.resource_key && Number.isInteger(receipt.resource_revision)) {
              store.summary.resource_revisions = {
                ...(store.summary.resource_revisions || {}),
                [receipt.resource_key]: receipt.resource_revision,
              };
            }
            renderInspector(Date.now());
          }
          if (receipt && (receipt.domain === 'sleepless' || String(receipt.action || '').startsWith('/api/sleepless/')) && receipt.status !== 'accepted' && receipt.status !== 'in_flight') {
            void refreshSleeplessBadge();
          }
        },
        onExternalChange(receipt) {
          if (store.summary && receipt) {
            const prev = (store.summary.recent_actions || []).filter((it) => it.op_id !== receipt.op_id);
            store.summary.recent_actions = [receipt, ...prev].slice(0, 20);
            if (receipt.resource_key && Number.isInteger(receipt.resource_revision)) {
              store.summary.resource_revisions = {
                ...(store.summary.resource_revisions || {}),
                [receipt.resource_key]: receipt.resource_revision,
              };
            }
            if (!hiddenPaused) renderInspector(Date.now());
          }
          if (!hiddenPaused) {
            if (receipt?.domain === 'sleepless' || String(receipt?.action || '').startsWith('/api/sleepless/')) {
              void refreshSleeplessBadge();
            }
            if (currentRoute.id !== 'overview' && viewCtrl) {
              void viewCtrl.loadRoute(doc.getElementById('v2-route-pane'), currentRoute);
            }
          }
        },
      })
      : null;
    const storedTab = (() => {
      try {
        const v7 = win.localStorage?.getItem('fc_tab_v7') || '';
        if (v7 && (!routesMod || routesMod.normalizeRouteInput(v7))) return v7;
        const v2 = win.localStorage?.getItem('fc_v2_tab') || '';
        if (v2 && (!routesMod || routesMod.normalizeRouteInput(v2))) return v2;
        return '';
      } catch (_) {
        return '';
      }
    })();
    let currentRoute = routesMod
      ? routesMod.parseLocationRoute(win.location, storedTab)
      : { id: 'overview', domain: 'overview', view: '', day: '', app: '', host: '', range: '' };
    store.route = currentRoute;

    let viewCtrl = null;
    let cmdkReturnFocus = null;
    let moreReturnFocus = null;
    let isComposing = false;
    let hiddenPaused = Boolean(doc.hidden);

    function syncNavChrome(routeState) {
      const overviewPane = doc.getElementById('v2-overview-pane');
      const routePane = doc.getElementById('v2-route-pane');
      const mainEl = doc.getElementById('v2-main');
      const isOverview = routeState.id === 'overview';
      if (overviewPane) overviewPane.hidden = !isOverview;
      if (routePane) routePane.hidden = isOverview;
      if (mainEl && mainEl.classList) mainEl.classList.toggle('is-route-mode', !isOverview);

      const titleEl = doc.querySelector?.('.v2-title');
      if (titleEl && routeState.meta?.label) titleEl.textContent = routeState.meta.label;
      const classicLink = doc.getElementById('v2-link-classic');
      if (classicLink && routesMod && typeof routesMod.buildClassicUrl === 'function') {
        const href = routesMod.buildClassicUrl(routeState);
        if (typeof classicLink.setAttribute === 'function') classicLink.setAttribute('href', href);
        else classicLink.href = href;
      }

      if (typeof doc.querySelectorAll === 'function') {
        doc.querySelectorAll('[data-v2-domain]').forEach((btn) => {
          const active = btn.dataset?.v2Domain === routeState.domain;
          if (btn.classList) btn.classList.toggle('active', active);
        });
      }
      const moreBtn = doc.getElementById('v2-btn-more');
      if (moreBtn && moreBtn.classList) {
        moreBtn.classList.toggle('active', routeState.domain === 'assets' || routeState.domain === 'ops');
      }
      const subbar = doc.getElementById('v2-subbar');
      if (subbar && routesMod && typeof doc.createElement === 'function') {
        const subs = routesMod.domainSubRoutes(routeState.domain);
        if (subs.length <= 1) {
          subbar.hidden = true;
          subbar.innerHTML = '';
        } else {
          subbar.hidden = false;
          subbar.innerHTML = '';
          for (const item of subs) {
            const b = el('button', `v2-sub-btn${item.id === routeState.id ? ' active' : ''}`, item.label);
            b.type = 'button';
            b.dataset.v2Tab = item.id;
            b.addEventListener('click', () => { void navigate(item.id); });
            subbar.appendChild(b);
          }
        }
      }
    }

    async function navigate(rawTab, opts = {}) {
      if (!routesMod) return false;
      const next = routesMod.normalizeRouteInput(rawTab, opts);
      if (!next) return false;
      closeMoreSheet(false);
      closeCmdK(false);
      doc.body.classList.remove('mobile-detail-open');
      currentRoute = next;
      store.route = next;
      try {
        win.localStorage?.setItem('fc_v2_tab', next.id);
        win.localStorage?.setItem('fc_tab_v7', next.id);
      } catch (_) {}
      if (!opts.fromHistory && win.history && typeof win.history.pushState === 'function' && win.location?.href) {
        const nextHref = routesMod.buildRouteUrl(win.location.href, next);
        const method = opts.replace ? 'replaceState' : 'pushState';
        try {
          win.history[method](
            { v2Tab: next.id, view: next.view, day: next.day, app: next.app, host: next.host, group: next.group, period: next.period },
            '',
            nextHref,
          );
        } catch (_) {}
      }
      syncNavChrome(next);
      const routePane = doc.getElementById('v2-route-pane');
      if (viewCtrl) {
        await viewCtrl.loadRoute(routePane, next);
      }
      return true;
    }

    if (viewsMod) {
      viewCtrl = viewsMod.createV2ViewController({
        win,
        doc,
        store,
        navigate,
        buildClassicUrl: routesMod ? routesMod.buildClassicUrl : () => '/',
        formatZhTime,
        formatSourceName,
        controlClient,
        opsMod,
      });
    }

    function openMoreSheet(trigger) {
      const sheet = doc.getElementById('v2-more-sheet');
      if (!sheet) return;
      moreReturnFocus = trigger || doc.activeElement || null;
      sheet.hidden = false;
    }

    function closeMoreSheet(restoreFocus = true) {
      const sheet = doc.getElementById('v2-more-sheet');
      if (!sheet || sheet.hidden) return;
      sheet.hidden = true;
      const target = moreReturnFocus;
      moreReturnFocus = null;
      if (restoreFocus && target && typeof target.focus === 'function') {
        try { target.focus(); } catch (_) {}
      }
    }

    function renderCmdKList(query) {
      const listEl = doc.getElementById('v2-cmdk-results');
      if (!listEl || !routesMod || typeof doc.createElement !== 'function') return;
      const items = routesMod.searchRoutes(query);
      listEl.innerHTML = '';
      for (const item of items) {
        const btn = el('button', 'v2-cmdk-item');
        btn.type = 'button';
        btn.dataset.cmdkRoute = item.id;
        btn.appendChild(el('span', '', item.label));
        btn.appendChild(el('span', 'v2-muted', item.domainLabel));
        btn.addEventListener('click', () => {
          void navigate(item.id, { view: item.defaultView });
        });
        listEl.appendChild(btn);
      }
    }

    function openCmdK(trigger) {
      const modal = doc.getElementById('v2-cmdk-modal');
      const input = doc.getElementById('v2-cmdk-input');
      if (!modal || !input) return;
      if (modal.hidden) cmdkReturnFocus = trigger || doc.activeElement || null;
      modal.hidden = false;
      input.value = '';
      renderCmdKList('');
      if (typeof input.focus === 'function') input.focus();
    }

    function closeCmdK(restoreFocus = true) {
      const modal = doc.getElementById('v2-cmdk-modal');
      if (!modal || modal.hidden) return;
      modal.hidden = true;
      const target = cmdkReturnFocus;
      cmdkReturnFocus = null;
      if (restoreFocus && target && typeof target.focus === 'function') {
        try { target.focus(); } catch (_) {}
      }
    }

    if (typeof doc.querySelectorAll === 'function') {
      doc.querySelectorAll('[data-v2-tab]').forEach((btn) => {
        btn.addEventListener('click', () => {
          void navigate(btn.dataset.v2Tab);
        });
      });
    }
    doc.getElementById('v2-btn-more')?.addEventListener('click', (ev) => {
      const sheet = doc.getElementById('v2-more-sheet');
      if (sheet && !sheet.hidden) closeMoreSheet(true);
      else openMoreSheet(ev?.target || doc.getElementById('v2-btn-more'));
    });
    doc.getElementById('v2-btn-more-close')?.addEventListener('click', () => closeMoreSheet(true));
    doc.getElementById('v2-more-sheet')?.addEventListener('click', (ev) => {
      if (ev?.target === doc.getElementById('v2-more-sheet')) closeMoreSheet(true);
    });
    doc.getElementById('v2-btn-cmdk')?.addEventListener('click', () => openCmdK(doc.getElementById('v2-btn-cmdk')));
    doc.getElementById('v2-cmdk-modal')?.addEventListener('click', (ev) => {
      if (ev?.target === doc.getElementById('v2-cmdk-modal')) closeCmdK(true);
    });
    const cmdkInput = doc.getElementById('v2-cmdk-input');
    cmdkInput?.addEventListener('compositionstart', () => { isComposing = true; });
    cmdkInput?.addEventListener('compositionend', () => {
      isComposing = false;
      renderCmdKList(cmdkInput.value);
    });
    cmdkInput?.addEventListener('input', () => {
      if (!isComposing) renderCmdKList(cmdkInput.value);
    });
    cmdkInput?.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !isComposing) {
        const first = doc.getElementById('v2-cmdk-results')?.querySelector?.('[data-cmdk-route]');
        if (first && typeof first.click === 'function') {
          ev.preventDefault?.();
          first.click();
        }
      }
    });

    function onGlobalKeyDown(ev) {
      if (!ev) return;
      if ((ev.metaKey || ev.ctrlKey) && String(ev.key || '').toLowerCase() === 'k') {
        ev.preventDefault?.();
        openCmdK(doc.activeElement);
      } else if (ev.key === 'Escape') {
        closeCmdK(true);
        closeMoreSheet(true);
      }
    }
    function onHistoryNav() {
      if (!routesMod) return;
      const parsed = routesMod.parseLocationRoute(win.location, '');
      void navigate(parsed.id, { ...parsed, fromHistory: true });
    }
    function onHashChange(ev) {
      if (!routesMod) return;
      if (ev?.oldURL && ev?.newURL) {
        try {
          const oldU = new URL(ev.oldURL);
          const newU = new URL(ev.newURL);
          if (oldU.pathname !== newU.pathname || oldU.search !== newU.search) {
            return;
          }
        } catch (_) {}
      }
      const rawHash = String(win.location?.hash || '').replace(/^#/, '').trim();
      if (!rawHash) {
        onHistoryNav();
        return;
      }
      const search = new URLSearchParams(win.location?.search || '');
      const meta = routesMod.ROUTE_BY_ID?.[rawHash] || null;
      const parsed = routesMod.normalizeRouteInput(rawHash, {
        view: meta?.defaultView ? '' : (search.get('view') || ''),
        day: search.get('day') || '',
        app: search.get('app') || '',
      });
      if (!parsed) return;
      void navigate(parsed.id, { ...parsed, replace: true });
    }
    function onVisibilityChange() {
      hiddenPaused = Boolean(doc.hidden);
      if (hiddenPaused) {
        if (currentRoute.id === 'workbenches') viewCtrl?.cancelInFlight();
        clearInitRetryTimer();
        if (!store.snapshotLoaded && initRetryAttempts < INIT_BACKOFF_MS.length) {
          initRetryPendingOnShow = true;
        }
        return;
      }
      if (!store.snapshotLoaded) {
        if (initRetryPendingOnShow || initRetryAttempts < INIT_BACKOFF_MS.length) {
          initRetryPendingOnShow = false;
          void attemptInitialLoad();
        }
        return;
      }
      if (store.summary) {
        renderAll();
        if (store.streamState !== 'fresh') {
          void loadSummaryAndMerge().catch(() => {});
        }
        if (currentRoute.id === 'workbenches' && viewCtrl) {
          void viewCtrl.loadRoute(doc.getElementById('v2-route-pane'), currentRoute);
        } else if (currentRoute.id !== 'overview' && viewCtrl) {
          viewCtrl.refreshFromSummary(doc.getElementById('v2-route-pane'), currentRoute);
        }
      }
    }
    async function refreshSleeplessBadge() {
      if (doc.hidden) return;
      if (!doc.getElementById('v2-sleepless-badge')) return;
      try {
        const res = await win.fetch('/api/sleepless');
        if (!res || !res.ok) {
          renderSleeplessBadge(null, true);
          return;
        }
        const sl = await res.json();
        renderSleeplessBadge(sl, false);
      } catch (_) {
        renderSleeplessBadge(null, true);
      }
    }
    function onSleeplessSync() {
      if (doc.hidden) return;
      void refreshSleeplessBadge();
      if (currentRoute.id === 'fleet' && viewCtrl) {
        void viewCtrl.loadRoute(doc.getElementById('v2-route-pane'), currentRoute);
      }
    }
    let sleeplessChannel = null;
    if (typeof win.BroadcastChannel === 'function') {
      try {
        sleeplessChannel = new win.BroadcastChannel('fleet-sleepless');
        sleeplessChannel.addEventListener('message', onSleeplessSync);
      } catch (_) {}
    }
    win.fleetNavigateTab = (rawTab, opts = {}) => navigate(rawTab, opts);
    if (typeof win.addEventListener === 'function') {
      win.addEventListener('keydown', onGlobalKeyDown);
      win.addEventListener('popstate', onHistoryNav);
      win.addEventListener('hashchange', onHashChange);
      win.addEventListener('fleet-sleepless-changed', onSleeplessSync);
    }
    if (typeof doc.addEventListener === 'function') {
      doc.addEventListener('visibilitychange', onVisibilityChange);
    }

    // Route inspector action link clicks inside /v2/ when targeting a valid route.
    doc.getElementById('v2-inspector-body')?.addEventListener('click', (ev) => {
      const verifyBtn = ev?.target?.closest ? ev.target.closest('[data-v2-verify-op]') : null;
      if (verifyBtn && controlClient) {
        const opId = verifyBtn.dataset?.v2VerifyOp;
        if (opId) {
          verifyBtn.disabled = true;
          verifyBtn.textContent = '核验中…';
          void controlClient.queryOperation(opId, { observe: true }).finally(() => {
            renderInspector(Date.now());
          });
        }
        return;
      }
      const link = ev?.target?.closest ? ev.target.closest('a[href^="/?tab="]') : null;
      if (!link || !routesMod) return;
      const href = link.getAttribute?.('href') || '';
      const m = href.match(/^\/\?tab=([^&]+)/);
      if (m && routesMod.normalizeRouteInput(decodeURIComponent(m[1]))) {
        ev.preventDefault?.();
        void navigate(decodeURIComponent(m[1]));
      }
    });

    if (win.lucide && typeof win.lucide.createIcons === 'function') {
      try { win.lucide.createIcons(); } catch (_) {}
    }

    const freshnessTimer = win.setInterval(() => {
      if (!hiddenPaused && store.summary) renderAll();
    }, 1000);

    function clearInitRetryTimer() {
      if (initRetryTimer && typeof win.clearTimeout === 'function') {
        win.clearTimeout(initRetryTimer);
      }
      initRetryTimer = null;
    }

    function scheduleInitRetry() {
      if (store.snapshotLoaded) {
        clearInitRetryTimer();
        initRetryAttempts = 0;
        initRetryPendingOnShow = false;
        return;
      }
      if (initRetryAttempts >= INIT_BACKOFF_MS.length) {
        renderHeader(Date.now());
        return;
      }
      if (hiddenPaused || doc.hidden) {
        clearInitRetryTimer();
        initRetryPendingOnShow = true;
        return;
      }
      if (initRetryTimer || typeof win.setTimeout !== 'function') return;
      const delay = INIT_BACKOFF_MS[initRetryAttempts];
      initRetryAttempts += 1;
      initRetryTimer = win.setTimeout(() => {
        initRetryTimer = null;
        if (store.snapshotLoaded) return;
        if (hiddenPaused || doc.hidden) {
          initRetryPendingOnShow = true;
          return;
        }
        void attemptInitialLoad();
      }, delay);
    }

    async function attemptInitialLoad({ manual = false } = {}) {
      if (manual) {
        clearInitRetryTimer();
        initRetryAttempts = 0;
        initRetryPendingOnShow = false;
      }
      try {
        await loadSummaryAndMerge();
        clearInitRetryTimer();
        initRetryAttempts = 0;
        initRetryPendingOnShow = false;
        if (currentRoute.id !== 'overview' && viewCtrl && (manual || !initialRouteLoaded)) {
          initialRouteLoaded = true;
          await viewCtrl.loadRoute(doc.getElementById('v2-route-pane'), currentRoute);
        }
        if (doc.getElementById('v2-sleepless-badge') && !store.summary?.sleepless && (manual || !initialSleeplessLoaded)) {
          initialSleeplessLoaded = true;
          await refreshSleeplessBadge();
        }
      } catch (_) {
        store.streamState = 'unavailable';
        renderHeader(Date.now());
        if (!store.snapshotLoaded) {
          scheduleInitRetry();
        }
        if (manual && currentRoute.id !== 'overview' && viewCtrl) {
          void viewCtrl.loadRoute(doc.getElementById('v2-route-pane'), currentRoute);
        }
      }
    }

    syncNavChrome(currentRoute);
    const ready = attemptInitialLoad();

    return {
      store,
      ready,
      navigate,
      openCmdK,
      closeCmdK,
      openMoreSheet,
      closeMoreSheet,
      getViewStats: () => (viewCtrl ? viewCtrl.getStats() : null),
      controlClient,
      renderAll,
      inspectDevice,
      loadSummaryAndMerge,
      connectStream,
      dispose() {
        win.clearInterval(freshnessTimer);
        if (reconnectTimer) win.clearTimeout(reconnectTimer);
        clearInitRetryTimer();
        cancelPendingInspect();
        if (viewCtrl) viewCtrl.dispose();
        if (sleeplessChannel) {
          try { sleeplessChannel.close(); } catch (_) {}
        }
        if (controlClient) {
          controlClient.dispose();
        }
        streamGen += 1;
        if (source) {
          source._v2Closed = true;
          source.close();
        }
        if (typeof win.removeEventListener === 'function') {
          win.removeEventListener('keydown', onGlobalKeyDown);
          win.removeEventListener('popstate', onHistoryNav);
          win.removeEventListener('hashchange', onHashChange);
          win.removeEventListener('fleet-sleepless-changed', onSleeplessSync);
        }
        if (win.fleetNavigateTab) delete win.fleetNavigateTab;
        if (typeof doc.removeEventListener === 'function') {
          doc.removeEventListener('pointerdown', onPointerDown, true);
          doc.removeEventListener('pointerup', onPointerEnd, true);
          doc.removeEventListener('pointercancel', onPointerEnd, true);
          doc.removeEventListener('visibilitychange', onVisibilityChange);
        }
      },
    };
  }

  const api = {
    createV2Store,
    resolveSignalState,
    resolveSeverity,
    formatSignalValue,
    formatSourceName,
    formatZhTime,
    formatRelativeZh,
    mountV2App,
  };
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.FleetV2 = api;
    if (root.document) {
      root.document.addEventListener('DOMContentLoaded', () => { mountV2App(root); });
    }
  }
})(typeof globalThis !== 'undefined' ? globalThis : window);
