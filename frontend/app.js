/* Fleet Cockpit — 1:1 Magpie v7 Aesthetic & 7-Workspace Operational Console */
(() => {
  'use strict';

  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

  function fanRpmToPct(rpm, host, fanInfo) {
    if (Number.isFinite(fanInfo?.percent) && !Number.isFinite(rpm)) return Math.max(0, Math.min(100, Math.round(fanInfo.percent)));
    const v = Number(rpm);
    if (!Number.isFinite(v)) return null;
    const maxRpm = Number(fanInfo?.max_rpm) || (host === 'mini' ? 4900 : 6550);
    const minRpm = Number(fanInfo?.min_rpm) || 0;
    if (v <= 0) return 0;
    if (maxRpm > minRpm && minRpm > 0 && v >= minRpm) {
      return Math.max(0, Math.min(100, Math.round(((v - minRpm) / (maxRpm - minRpm)) * 100)));
    }
    return Math.max(0, Math.min(100, Math.round((v / maxRpm) * 100)));
  }

  const _metricRaf = new WeakMap();
  function smoothMetricText(el, targetNum, formatFn) {
    if (!el) return;
    if (!Number.isFinite(targetNum) || typeof requestAnimationFrame !== 'function' || typeof performance === 'undefined') {
      el.textContent = formatFn(targetNum);
      el._metricVal = targetNum;
      return;
    }
    const prev = Number.isFinite(el._metricVal) ? el._metricVal : parseFloat(String(el.textContent || '').replace(/[^\d.-]/g, ''));
    if (!Number.isFinite(prev) || Math.abs(targetNum - prev) < 0.05) {
      el.textContent = formatFn(targetNum);
      el._metricVal = targetNum;
      return;
    }
    const oldRaf = _metricRaf.get(el);
    if (oldRaf) cancelAnimationFrame(oldRaf);
    const start = performance.now();
    const duration = 520;
    const step = (now) => {
      const t = Math.min(1, (now - start) / duration);
      const ease = 1 - Math.pow(1 - t, 3);
      const cur = prev + (targetNum - prev) * ease;
      el._metricVal = cur;
      el.textContent = formatFn(cur);
      if (t < 1) _metricRaf.set(el, requestAnimationFrame(step));
      else {
        el._metricVal = targetNum;
        el.textContent = formatFn(targetNum);
        _metricRaf.delete(el);
      }
    };
    _metricRaf.set(el, requestAnimationFrame(step));
  }

  const state = {
    tab: localStorage.getItem('fc_tab_v7') || 'overview',
    theme: localStorage.getItem('fc_theme_v7') || 'light',
    live: true,
    overviewMode: 'services',
    overview: null,
    workbenches: null,
    workbenchReadFailed: false,
    workbenchFilters: { group: 'all', status: 'all', host: 'all', item: '' },
    networkHub: null,
    networkReadFailed: false,
    fanState: null,
    fanBusyHosts: new Set(),
    fanFeedback: {},
    transferRange: { link: 'tailscale', period: '24h', start: '', end: '' },
    transferHistory: null,
    transferLoading: false,
    transferReadFailed: false,
    historyCustomOpen: new Set(),
    sleepHistoryRange: { period: '7d', start: '', end: '' },
    sleepHistory: null,
    sleepHistoryFailed: false,
    wifiBusyHosts: new Set(),
    wifiStatus: {},
    usageView: 'analytics',
    wifiScanBook: null,
    wifiScanMini: null,
    wifiScanBookLoading: false,
    wifiScanMiniLoading: false,
    wifiPwdTarget: null,
    wifiOtherOpen: { book: false, mini: false },
    saDevice: 'macbook',
    monitorHealth: null,
    magpie: null,
    magpieTraceSelectedId: '',
    magpieTraceFilter: { agent: '', provider: '', status: 'all', maskedOnly: false },
    topologyRegistry: { items: [], hidden_ids: [], presets: {} },
    otpStatus: null,
    nightQuiet: null,
    ccsProbeResults: {},
    ccsAnalytics: null,
    monitor: null,
    monitorFetch: 0,
    routesRequest: null,
    routesRefreshing: false,
    routesFailed: false,
    routeOpen: new Set(),
    monitorFilters: { mode: 'gateway', period: 'week', host: 'both', tool: '', model: '', project: '' },
    ccsLogs: null,
    gatewayErrorsOnly: false,
    gatewayEngine: null,
    modelBenchmarks: null,
    benchmarkWatch: null,
    upstreamWatch: null,
    loginHub: null,
    billingHub: null,
    billingSubtab: 'recharge', // 'recharge' | 'ledger'
    billingEditId: '',
    billingAddOpen: false,
    billingBusy: false,
    ledger: null,
    ledgerMonth: '',
    ledgerRange: { period: '90d', start: '', end: '' },
    ledgerHistory: null,
    ledgerHistoryFailed: false,
    ledgerMethodFilter: '',
    ledgerCatFilter: '',
    ledgerQuery: '',
    ledgerInputMode: 'quick', // 'quick' | 'form' | 'csv'
    ledgerSelectedDay: -1,
    agentLocks: null,
    superAgentStatus: null,
    dispatchBusy: false,
    dispatchLastResult: null,
    bwStatus: null,
    bwVault: null,
    bwSelectedId: '',
    bwSelectedItem: null,
    bwSubtab: 'vault',
    bwAuthMode: 'unlock', // 'unlock' | 'relogin' | 'apikey'
    bwFilter: { kind: 'all', folderId: '', trash: false },
    bwSearch: '',
    bwReveal: {},
    bwEditMode: '', // '' | 'create' | 'edit'
    bwEditType: 1,
    bwBusy: false,
    bwError: '',
    bwGenValue: '',
    bwGenOpts: { mode: 'password', length: 20, uppercase: true, lowercase: true, number: true, special: true, words: 4, separator: '-', capitalize: true, include_number: true },
    bwImportFormat: 'safaricsv',
    bwImportText: '',
    bwImportName: '',
    usageSelectedSlot: -1,
    usageSelectedCell: null,
    benchmarkDay: '',
    benchmarkView: 'public',
    benchmarkRefreshing: false,
    desktopRouteFilter: { scenario: '', effort: '*', coverage: 'all' },
    benchmarkFilter: { scope: 'configured', suite: '', source: '', order: 'desc', query: '', page: 0 },
    magpie: null,
    sysDeep: null,
    interflow: null,
    pickerCtx: null,
    maskPreview: null,
    agents: null,
    hermesIncidents: null,
    dispatchState: null,
    dispatchSelectedAgent: 'codex',
    dispatchFilter: 'all',
    dispatchQuery: '',
    dispatchDrawer: '',
    dispatchSyncBundle: null,
    automations: null,
    quant: null,
    quoteSearchRows: null,
    factorLibFilter: 'all',
    factorSearch: '',
    ports: null,
    portAudit: null,
    projects: null,
    cleanupProjectSearch: '',
    cleanupShowAllProjects: false,
    syncBus: null,
    gatewayAppFilter: 'codex',
    usagePeriod: 'today',
    usageRange: { start: '', end: '' },
    usageHeroMetric: 'cost',
    usageDetailsView: 'usage',
    mcpSearch: '',
    skillSearch: '',
    skillFilter: 'all',
    skillPage: 0,
    miniSkills: null,
    bookSkills: null,
    priceSearch: '',
    priceVendor: 'all',
    priceShowAll: false,
    autoFilter: 'all',
    fleetSubView: 'hardware',
    fleetChartMetric: { book: 'cpu', mini: 'cpu' },
    fleetChartPeriod: { book: 'live', mini: 'live' },
    hwHistory: {},
    agentsSubView: 'dispatch',
    autoExpandedId: '',
    alertsExpanded: false,
    drawer: { open: false, tab: 'overview', kind: '', title: '', kicker: '', data: null },
    es: null,
    pollTimer: null,
  };

  const VALID_TABS = new Set([
    'overview',
    'data-hub',
    'workbenches',
    'fleet',
    'login-hub',
    'billing-ledger',
    'bitwarden',
    'otp',
    'monitor',
    'gw-providers',
    'gw-suppliers',
    'gw-usage',
    'gw-benchmarks',
    'gw-mcp',
    'gw-skills',
    'gw-pricing',
    'gw-logs',
    'gw-verification',
    'automations',
    'agents',
    'cleanup',
    'projects',
  ]);
  if (state.tab === 'gateway') state.tab = 'gw-providers';
  if (!VALID_TABS.has(state.tab)) state.tab = 'overview';

  const esc = (s) =>
    String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');

  const fmtMoney = (v, cur = '$') => `${cur}${Number(v || 0).toFixed(2)}`;
  const fmtNum = (v) => Number(v || 0).toLocaleString('zh-CN');
  const fmtCompact = (v) => {
    const n = Number(v || 0);
    if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
    if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
    return String(n);
  };
  const fmtDur = (sec) => {
    const s = Math.max(0, Number(sec || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = Math.floor(s % 60);
    if (h > 0) return `${h}小时 ${m}分`;
    if (m > 0) return `${m}分 ${r}秒`;
    return `${r}秒`;
  };

  function aiBrandIcon(key) {
    if (/gemini|fandai/i.test(key)) return '/assets/icons/gemini.png';
    if (/deepseek|\bdsh\b/i.test(key)) return '/assets/icons/deepseek.png';
    if (/zhipu|\bglm|智谱/i.test(key)) return '/assets/icons/glm.png';
    if (/\bkimi|moonshot/i.test(key)) return '/assets/icons/kimi.png';
    if (/qwen|百炼|阿里云|\balicloud\b|\bdashscope\b/i.test(key)) return '/assets/icons/qwen.png';
    if (/minimax|海螺/i.test(key)) return '/assets/icons/minimax.png';
    if (/\bmimo/i.test(key)) return '/assets/icons/mimo.png';
    if (/workbuddy|\bhy4|hunyuan|混元/i.test(key)) return '/assets/icons/workbuddy.png';
    if (/ollama/i.test(key)) return '/assets/icons/ollama.png';
    if (/\bgrok/i.test(key)) return '/assets/icons/grokbot.png';
    if (/claude|anthropic/i.test(key)) return '/assets/icons/claude.png';
    if (/openai|chatgpt|\bgpt/i.test(key) || /^codex(?:$|[- /])/i.test(key)) return '/assets/icons/codex.png';
    return '';
  }

  function nodeBrandIcon(idOrLabel, fallback = '/assets/icons/folder.png') {
    const s = String(idOrLabel || '').toLowerCase();
    const direct = {
      cockpit: '/assets/icons/cockpit.png',
      'sw-hermes': '/assets/icons/hermes.png',
      'sw-codex': '/assets/icons/codex.png',
      'sw-claude': '/assets/icons/claude.png',
      'sw-wb': '/assets/icons/workbuddy.png',
      'sw-cursor': '/assets/icons/cursor.png',
      'sw-dsh': '/assets/icons/deepseek.png',
      'sw-orca': '/assets/icons/orca.png',
      'gw-ccs': '/assets/icons/magpie.png',
      'in-bili': '/assets/icons/bilibili.png',
      'in-xhs': '/assets/icons/xiaohongshu.png',
      'in-douyin': '/assets/icons/douyin.png',
      'in-quark': '/assets/icons/quark.png',
      'in-youtube': '/assets/icons/youtube.png',
      'in-x': '/assets/icons/x.png',
      'in-stockdb': '/assets/icons/disk.png',
      'pipe-bilinote': '/assets/icons/bilinote.png',
      'sw-quant': '/assets/icons/quant.png',
      'hw-mini': '/assets/icons/macmini.png',
      'hw-book': '/assets/icons/macbook.png',
      'out-obsidian': '/assets/icons/obsidian.png',
      'out-feishu': '/assets/icons/feishu.png',
      'out-feedback': '/assets/icons/feedback.png',
      'in-wechat': '/assets/icons/wechat.png',
      'in-dingtalk': '/assets/icons/dingtalk.png',
      'in-mail': '/assets/icons/mail.png',
      'in-bw': '/assets/icons/bitwarden.png',
      'sw-pg': '/assets/icons/postgres.png',
      'sw-redis': '/assets/icons/redis.png',
    };
    if (Object.hasOwn(direct, s)) return direct[s];
    if (/grok[ -]?bot/.test(s)) return '/assets/icons/grokbot.png';
    if (/bilinote/.test(s)) return '/assets/icons/bilinote.png';
    if (/weflow/.test(s)) return '/assets/icons/weflow.png';
    if (/stockdb|duckdb/.test(s)) return '/assets/icons/disk.png';
    if (/指南针|compass/.test(s)) return '/assets/icons/compass.png';
    if (/东方财富|东财|eastmoney/.test(s)) return '/assets/icons/eastmoney.png';
    if (/同花顺/.test(s)) return '/assets/icons/tonghuashun.png';
    if (/\btailscale\b/.test(s)) return '/assets/icons/tailscale.png';
    if (/shadowrocket/.test(s)) return '/assets/icons/shadowrocket.png';
    if (/\bcursor\b/.test(s)) return '/assets/icons/cursor.png';
    if (/\bworkbuddy\b/.test(s)) return '/assets/icons/workbuddy.png';
    if (/\borca\b/.test(s)) return '/assets/icons/orca.png';
    if (/\bchrome\b/.test(s)) return '/assets/icons/chrome.png';
    if (/\bsafari\b/.test(s)) return '/assets/icons/safari.png';
    if (/visual studio code|vs code/.test(s)) return '/assets/icons/vscode.png';
    if (/bitwarden/.test(s)) return '/assets/icons/bitwarden.png';
    if (/macbook/.test(s)) return '/assets/icons/macbook.png';
    if (/mac[ -]?mini/.test(s)) return '/assets/icons/macmini.png';
    if (/b站|bilibili/.test(s)) return '/assets/icons/bilibili.png';
    if (/小红书|xhs|rednote/.test(s)) return '/assets/icons/xiaohongshu.png';
    if (/抖音|douyin/.test(s)) return '/assets/icons/douyin.png';
    if (/夸克|quark/.test(s)) return '/assets/icons/quark.png';
    if (/youtube/.test(s)) return '/assets/icons/youtube.png';
    if (/x动态|x监控|^x$/.test(s)) return '/assets/icons/x.png';
    if (/微信|wechat/.test(s)) return '/assets/icons/wechat.png';
    if (/钉钉|dingtalk/.test(s)) return '/assets/icons/dingtalk.png';
    if (/飞书|feishu|lark/.test(s)) return '/assets/icons/feishu.png';
    if (/邮箱|mail|otp|验证码/.test(s)) return '/assets/icons/mail.png';
    if (/股票|a股|收盘|行情|stock|因子|量化|0amv/.test(s)) return '/assets/icons/stocks.png';
    if (/obsidian|笔记|记忆/.test(s)) return '/assets/icons/obsidian.png';
    if (/hermes/.test(s)) return '/assets/icons/hermes.png';
    if (/chatgpt|codex/.test(s)) return '/assets/icons/codex.png';
    if (/claude/.test(s)) return '/assets/icons/claude.png';
    if (/Magpie|8317|网关|用量/.test(s)) return '/assets/icons/magpie.png';
    if (/太极|taiji|ios|iphone/.test(s)) return '/assets/icons/iphone.png';
    if (/blender|3d/.test(s)) return '/assets/icons/blender.png';
    if (/mole|清理/.test(s)) return '/assets/icons/mole.png';
    if (/总控台|中控台|fleet/.test(s)) return '/assets/icons/cockpit.png';
    if (/百度|baidu/.test(s)) return '/assets/icons/baidu.png';
    if (/notion/.test(s)) return '/assets/icons/notion.png';
    if (/docker/.test(s)) return '/assets/icons/docker.png';
    if (/日历|日程|早报|复盘/.test(s)) return '/assets/icons/calendar.png';
    if (/巡检|自愈|安全|端口/.test(s)) return '/assets/icons/shield.png';
    return fallback;
  }

  const notices = new Map();

  function toast(msg, kind = 'ok') {
    const stack = $('#toast-stack');
    const text = String(msg ?? '').trim();
    if (!stack || !text) return;
    const key = kind + ':' + text;
    if (notices.has(key)) {
      if (kind !== 'err') return;
      notices.get(key).dismiss(true);
    }
    if (notices.size >= 3) {
      const active = [...notices.values()];
      const oldest = active.find(item => item.kind === 'ok') || active.find(item => item.kind === 'warn');
      if (!oldest && kind === 'ok') return;
      (oldest || active[0]).dismiss(true);
    }

    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.setAttribute?.('role', kind === 'err' ? 'alert' : 'status');
    el.textContent = text;
    const mark = kind === 'ok' ? 'M6.5 12.5l3.4 3.4 7.6-7.7' : 'M12 7v6m0 3.6v.1';
    el.insertAdjacentHTML?.('afterbegin', `<svg class="toast-mark" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="11" fill="currentColor" opacity=".15"/><circle cx="12" cy="12" r="9.5" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="${mark}" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2.1"/></svg>`);
    el.insertAdjacentHTML?.('beforeend', '<button class="toast-close" type="button" aria-label="关闭提示"><svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 2.5l7 7m0-7l-7 7" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg></button>');
    let timer;
    const dismiss = (immediate = false) => {
      if (!notices.delete(key)) return;
      clearTimeout(timer);
      if (immediate || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
        el.remove();
        return;
      }
      el.classList.add('is-leaving');
      setTimeout(() => el.remove(), 160);
    };
    const pause = () => clearTimeout(timer);
    const resume = () => {
      pause();
      if (!el.matches(':hover, :focus-within')) timer = setTimeout(dismiss, delay);
    };
    const delay = kind === 'ok' && text.length < 30 ? 2400 : 6000;
    el.onmouseenter = el.onfocusin = pause;
    el.onmouseleave = el.onfocusout = resume;
    el.onclick = event => { if (event.target.closest('button')) dismiss(true); };
    el.onkeydown = event => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        dismiss(true);
      }
    };
    notices.set(key, { kind, dismiss });
    stack.appendChild(el);
    timer = setTimeout(dismiss, delay);
  }

  async function apiGet(url, signal) {
    const res = await fetch(url, { cache: 'no-store', signal });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }

  const readVersions = new Map();
  function beginRead(key) {
    const version = Symbol();
    readVersions.set(key, version);
    return () => readVersions.get(key) === version;
  }

  const pendingPosts = new Map();
  const v2ResourceRevisions = new Map();
  const v2OpsChannel = typeof BroadcastChannel === 'function' ? (() => {
    try { return new BroadcastChannel('fleet-v2-ops'); } catch { return null; }
  })() : null;

  function v2ControlMeta(url, body) {
    const b = body && typeof body === 'object' ? body : {};
    if (url.startsWith('/api/sleepless/') && url !== '/api/sleepless/clear-history') {
      return { target: 'book', resourceKey: 'book:sleepless' };
    }
    if (url === '/api/actions/fan-control') {
      const host = String(b.host || 'book').toLowerCase();
      return { target: host, resourceKey: `${host}:fan` };
    }
    if (url === '/api/night-quiet/apply') {
      return { target: 'both', resourceKey: 'both:night-quiet' };
    }
    if (url === '/api/network/switch-wifi' || url === '/api/network/wifi-power') {
      const host = String(b.host || 'book').toLowerCase();
      return { target: host, resourceKey: `${host}:wifi` };
    }
    if (url === '/api/actions/evolution-policy') return { target: 'fleet', resourceKey: 'fleet:evolution-policy' };
    if (url === '/api/actions/automation-run') {
      const host = String(b.host || 'mini').toLowerCase();
      return { target: host, resourceKey: `${host}:automation:${b.kind || 'task'}:${b.raw_id || 'unknown'}` };
    }
    if (url === '/api/dispatch/approval') return { target: 'fleet', resourceKey: `fleet:approval:${b.approval_id || 'unknown'}` };
    if (url === '/api/dispatch/policy') return { target: 'fleet', resourceKey: 'fleet:dispatch-policy' };
    if (url === '/api/actions/rsi-promote' || url === '/api/actions/rsi-reject') {
      return { target: 'fleet', resourceKey: `fleet:rsi:${b.proposal_id || 'unknown'}` };
    }
    if (url === '/api/actions/need-approve' || url === '/api/actions/need-reject') {
      return { target: 'fleet', resourceKey: `fleet:need:${b.need_id || 'unknown'}` };
    }
    if (url === '/api/magpie/switch-provider') return { target: 'gateway', resourceKey: `gateway:provider:${b.app_type || 'codex'}` };
    if (url === '/api/magpie/set-mode') return { target: 'gateway', resourceKey: `gateway:mode:${b.app_type || 'codex'}` };
    if (url === '/api/magpie/profile/apply') return { target: 'gateway', resourceKey: 'gateway:profile' };
    if (url === '/api/dispatch/toggle-provider') return { target: 'gateway', resourceKey: `gateway:dispatch-provider:${b.provider_id || 'unknown'}` };
    if (url === '/api/dispatch/toggle-tool') return { target: 'gateway', resourceKey: `gateway:dispatch-tool:${b.tool_name || 'unknown'}` };
    return null;
  }

  function makeV2OpId(prefix) {
    if (globalThis.FleetV2Ops?.createOpId) return globalThis.FleetV2Ops.createOpId(prefix);
    return `${prefix || 'op'}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 9)}`;
  }

  async function apiPost(url, body = {}, signal) {
    try {
      const payload = JSON.stringify(body);
      const key = url + '\n' + payload;
      if (pendingPosts.has(key)) return await pendingPosts.get(key);
      const meta = v2ControlMeta(url, body);
      const headers = { 'Content-Type': 'application/json' };
      if (meta) {
        headers['X-V2-Operation'] = '1';
        headers['X-Op-Id'] = makeV2OpId(meta.target);
        headers['X-Op-Target'] = meta.target;
        if (v2ResourceRevisions.has(meta.resourceKey)) {
          headers['X-Expected-Revision'] = String(v2ResourceRevisions.get(meta.resourceKey));
        }
      }
      const request = fetch(url, {
        method: 'POST',
        headers,
        body: payload,
        signal,
      }).then(async res => {
        const receipt = await res.json().catch(() => null);
        if (meta && receipt?.operation && typeof receipt.operation === 'object') {
          const op = receipt.operation;
          if (op.resource_key && Number.isInteger(op.resource_revision)) {
            v2ResourceRevisions.set(op.resource_key, op.resource_revision);
          }
          try {
            const clean = globalThis.FleetV2Ops?.sanitizeReceipt ? globalThis.FleetV2Ops.sanitizeReceipt(op) : op;
            v2OpsChannel?.postMessage({ broadcast_id: `${op.op_id}:${op.status}:${op.observed_at || Date.now()}`, source_window: 'classic', receipt: clean });
          } catch {}
        } else if (meta && Number.isInteger(receipt?.current_revision)) {
          v2ResourceRevisions.set(meta.resourceKey, receipt.current_revision);
        }
        if (receipt?.ok === false) return receipt;
        if (!res.ok) return { ok: false, error: 'HTTP ' + res.status };
        return receipt?.ok === true ? receipt : { ok: false, error: '未收到有效的操作回执' };
      }).finally(() => {
        pendingPosts.delete(key);
        queueBackgroundRender();
      });
      pendingPosts.set(key, request);
      return await request;
    } catch {
      return { ok: false, error: '连接中断，未收到操作回执' };
    }
  }

  function actionFailure(receipt, label = '操作失败') {
    const detail = receipt.message || receipt.error || receipt.reason;
    return detail ? `${label}：${detail}` : label;
  }

  async function confirmedPost(url, body) {
    const receipt = await apiPost(url, body);
    if (receipt.ok) return receipt;
    toast(actionFailure(receipt), 'err');
    return null;
  }

  async function postSelection(select, url, body) {
    const value = select.value;
    select.disabled = true;
    try {
      const receipt = await confirmedPost(url, body);
      if (receipt) {
        for (const option of select.options) option.defaultSelected = option.value === value;
      } else {
        const previous = Array.from(select.options).find(option => option.defaultSelected);
        if (previous) select.value = previous.value;
      }
      return receipt;
    } finally {
      select.disabled = false;
    }
  }

  async function reloadGateway(tab = state.tab) {
    const latest = beginRead('magpie');
    try {
      const snapshot = await apiGet('/api/magpie');
      if (!latest()) return;
      if (!snapshot.ok) throw new Error();
      state.magpie = { ...state.magpie, ...snapshot };
      requestBackgroundRender(tab);
    } catch {
      if (latest()) toast('网关状态刷新失败', 'err');
    }
  }

  async function saveGateway(url, body, success, onSaved) {
    const tab = state.tab;
    if (!await confirmedPost(url, body)) return;
    onSaved?.();
    toast(success);
    await reloadGateway(tab);
  }

  function renderIcons() {
    if (window.lucide && typeof window.lucide.createIcons === 'function') {
      window.lucide.createIcons();
    }
  }

  function clockLabel(value) {
    const match = /^(\d{4}-\d\d-\d\dT)?(\d\d:\d\d:\d\d)/.exec(value || '');
    return match ? match[2] : (value || '未记录');
  }

  function pageHeader(icon, title, subtitle = '', actionsHtml = '', subId = '') {
    const domainTabs = {
      hub: [
        ['overview', 'layout-grid', '运行总览'],
        ['workbenches', 'panels-top-left', '全局工作台'],
        ['data-hub', 'database', '数据中台'],
      ],
      gateway: [
        ['gw-providers', 'route', '模型路由'],
        ['gw-suppliers', 'server', '供应商'],
        ['gw-verification', 'scan-search', '路由核对'],
        ['gw-logs', 'scroll-text', '请求与异常'],
        ['gw-usage', 'chart-column', '用量与费用'],
        ['gw-benchmarks', 'chart-no-axes-combined', '评测与容灾'],
      ],
      agents: [
        ['agents', 'bot', '智能体调度'],
        ['automations', 'workflow', '自动化任务'],
        ['gw-mcp', 'puzzle', 'MCP 接口'],
        ['gw-skills', 'sparkles', '技能库'],
      ],
      assets: [
        ['billing-ledger', 'wallet', '付费与记账'],
        ['login-hub', 'key-round', '登录与会话'],
        ['bitwarden', 'shield-check', 'Bitwarden 密码库'],
        ['otp', 'message-square-code', '验证码接管'],
      ],
      projects: [
        ['projects', 'folder', '项目与端口'],
        ['cleanup', 'trash-2', '清理与回收'],
      ],
    };
    const domainOf = (t) => {
      if (['overview', 'data-hub', 'workbenches'].includes(t)) return 'hub';
      if (['gw-providers', 'gw-suppliers', 'gw-verification', 'gw-logs', 'gw-usage', 'gw-benchmarks', 'gw-pricing', 'monitor'].includes(t)) return 'gateway';
      if (['gw-mcp', 'agents', 'automations', 'gw-skills'].includes(t)) return 'agents';
      if (['billing-ledger', 'login-hub', 'bitwarden', 'otp'].includes(t)) return 'assets';
      if (['projects', 'cleanup'].includes(t)) return 'projects';
      return '';
    };
    const curDomain = domainOf(state.tab);
    const subList = domainTabs[curDomain] || [];
    const subBar = subList.length ? `
      <nav class="domain-subbar inline-subbar" aria-label="主域子页签">
        ${subList.map(([t, ic, lbl]) => `
          <button type="button" class="domain-sub-btn ${state.tab === t ? 'active' : ''}" data-jump-tab="${t}">
            <i data-lucide="${ic}"></i><span>${lbl}</span>
          </button>
        `).join('')}
      </nav>
    ` : '';
    return `
      <header class="ccs-header">
        <div class="ccs-header-left">
          <i data-lucide="${icon}"></i>
          <h1 class="ccs-header-title">${esc(title)}</h1>
          ${subtitle ? `<span class="ccs-header-sub"${subId ? ` id="${esc(subId)}"` : ''}>${esc(subtitle)}</span>` : ''}
        </div>
        ${subBar}
        <div class="ccs-header-actions">${actionsHtml}</div>
      </header>
    `;
  }

  function chartIcon(icon, glyph = 'chart-column') {
    return icon
      ? `<img class="chart-icon" src="${esc(icon)}" alt="" />`
      : `<i class="chart-icon" data-lucide="${glyph}" aria-hidden="true"></i>`;
  }

  function svgCyanChart(series, uploadSeries = null) {
    if (!series.length && !uploadSeries?.length) return '<div class="muted-sm chart-empty">暂无采样数据</div>';
    const W = 540;
    const H = 86;
    const a = series.map((x) => Number(x || 0));
    const b = (uploadSeries || []).map((x) => Number(x || 0));
    const n = Math.max(a.length, b.length, 2);
    const maxV = Math.max(0, ...a, ...b) * 1.15 || 1;
    const pts = (arr) =>
      Array.from({ length: n }, (_, i) => {
        const v = arr[Math.min(i, arr.length - 1)] || 0;
        const x = ((i / (n - 1)) * (W - 16) + 8).toFixed(1);
        const y = (H - 18 - (v / maxV) * (H - 34)).toFixed(1);
        return `${x},${y}`;
      }).join(' ');
    const pA = pts(a);
    const pB = pts(b);
    return `
      <svg class="chart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
        <line x1="8" y1="${H - 18}" x2="${W - 8}" y2="${H - 18}" stroke="var(--chart-grid)" stroke-width="1" />
        <line x1="8" y1="${(H - 18) / 2}" x2="${W - 8}" y2="${(H - 18) / 2}" stroke="var(--chart-grid)" stroke-dasharray="3 4" />
        <polygon points="8,${H - 18} ${pA} ${W - 8},${H - 18}" fill="var(--chart-1)" fill-opacity="0.14" />
        <polyline points="${pA}" fill="none" stroke="var(--chart-1)" stroke-width="2" />
        ${b.length ? `<polyline points="${pB}" fill="none" stroke="var(--action-bg)" stroke-width="2" stroke-dasharray="4 3" />` : ''}
      </svg>
    `;
  }

  function normalizeUsageAnalytics(data, period) {
    if (!data?.by_model || Array.isArray(data.by_model) || data.engine !== 'magpie') return data;
    const point = (sample = {}) => ({
      ...sample,
      requests: sample.requests || 0,
      errors: sample.errors || 0,
      input_tokens: sample.input_tokens || 0,
      output_tokens: sample.output_tokens || 0,
      tokens: (sample.input_tokens || 0) + (sample.output_tokens || 0),
      error_rate: sample.requests ? Math.round(1000 * (sample.errors || 0) / sample.requests) / 10 : 0,
    });
    const date = new Date();
    const dayKey = (day) => {
      const local = new Date(day);
      local.setMinutes(local.getMinutes() - local.getTimezoneOffset());
      return local.toISOString().slice(0, 10);
    };
    const today_date = dayKey(date);
    const days = period === '30d' ? 30 : 7;
    const series = Array.isArray(data.timeline) ? data.timeline.map(sample => {
      const key = sample.time;
      const hour = data.range?.bucket === 'hour' ? key.slice(11) : '';
      return { ...point(sample), label: hour || key.slice(data.range?.bucket === 'month' ? 2 : 5), full_label: key,
        is_future: period === 'today' && Number(hour.slice(0, 2)) > date.getHours() };
    }) : period === 'today' ? (data.series || []).map((sample) => {
      const label = String(sample.hour).padStart(2, '0') + ':00';
      return { ...point(sample), label, full_label: today_date + ' ' + label, is_future: sample.hour > date.getHours() };
    }) : Array.from({ length: days }, (_, index) => {
      const day = new Date(date.getFullYear(), date.getMonth(), date.getDate() - days + index + 1, 12);
      const key = dayKey(day);
      return { ...point(data.by_day?.[key]), label: key.slice(5), full_label: key };
    });
    const total = series.reduce((sum, row) => {
      for (const key of Object.keys(sum)) sum[key] += row[key];
      return sum;
    }, { requests: 0, errors: 0, tokens: 0, input_tokens: 0, output_tokens: 0 });
    return {
      ...data, today_date, series, request_metrics_only: true, heatmap_matrix: null,
      summary: {
        request_count: total.requests, ok_count: total.requests - total.errors, error_count: total.errors,
        total_tokens: total.tokens, new_input_tokens: total.input_tokens, output_tokens: total.output_tokens,
      },
      by_provider: Object.entries(data.by_provider || {}).map(([provider_id, row]) => ({ ...point(row), provider_id })),
      by_model: Object.entries(data.by_model).map(([model, row]) => ({ ...point(row), model, new_input: row.input_tokens, output: row.output_tokens })),
    };
  }

  function usageCostDetail(item) {
    if (!Number.isFinite(item?.cost_usd)) return '—';
    return fmtMoney(item.cost_usd) + ' (¥' + Number(item.cost_cny ?? item.cost_usd * 7.25).toFixed(2) + ')';
  }

  const historyLabels = { today: '今日', '24h': '24 小时', '7d': '7 天', '14d': '14 天', '30d': '30 天', '90d': '90 天', '1y': '1 年', custom: '自选日期' };
  const transferLinks = { tailscale: 'Tailscale', thunderbolt: '雷雳直连', book: 'MacBook 总流量', mini: 'Mac mini 总流量' };
  const historyQuery = (period, { start, end }) => new URLSearchParams(period === 'custom' ? { period, from: start, to: end } : { period });
  const localDateKey = (date) => new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  function historyControls(scope, period, range, presets) {
    const today = new Date();
    const lastMonth = new Date(today);
    lastMonth.setDate(today.getDate() - 29);
    const showForm = period === 'custom' || state.historyCustomOpen.has(scope);
    return `<div class="history-range">
      ${presets.length ? `<div class="segmented history-presets" role="group" aria-label="历史时段">
        ${presets.map(key => `<button type="button" class="seg-btn ${period === key ? 'active' : ''}"
          aria-pressed="${period === key}" data-history-scope="${scope}" data-history-period="${key}"
          ${scope === 'usage' ? `data-usage-period="${key}"` : scope === 'transfer' && ['24h', '14d'].includes(key) ? `data-ts-hist="${key === '24h' ? 'hourly' : 'daily'}"` : ''}>${historyLabels[key]}</button>`).join('')}
      </div>` : ''}
      ${showForm ? `<form class="history-dates" data-history-form="${scope}">
        <label>起始日 <input class="input" type="date" name="start" value="${esc(range.start || localDateKey(lastMonth))}" max="${localDateKey(today)}" required></label>
        <label>结束日 <input class="input" type="date" name="end" value="${esc(range.end || localDateKey(today))}" max="${localDateKey(today)}" required></label>
        <button type="submit" class="btn sm">查询</button>
      </form>` : ''}
    </div>`;
  }

  function transferSize(bytes) {
    if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
    if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(2)} MB`;
    if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${bytes} B`;
  }

  function transferDetail(pt) {
    if (!pt) return '暂无采样';
    if (pt.tx_bytes == null || pt.rx_bytes == null) return '这个时段暂无采样';
    return `总 ${transferSize(pt.tx_bytes + pt.rx_bytes)} · ↑${transferSize(pt.tx_bytes)} · ↓${transferSize(pt.rx_bytes)}`;
  }

  function renderTransferHistory() {
    const range = state.transferRange;
    const data = state.transferHistory;
    const rows = data?.points || [];
    const sample = rows.findLast(pt => pt.tx_bytes != null);
    return `<div class="ccs-card ts-history-card">
      <div class="ccs-card-head">
        <h3 class="ccs-card-title">${chartIcon('', 'chart-column')}历史传输</h3>
        <select class="input history-link-select" id="transfer-link" aria-label="统计链路">
          ${Object.entries(transferLinks).map(([key, name]) => `<option value="${key}" ${range.link === key ? 'selected' : ''}>${name}</option>`).join('')}
        </select>
      </div>
      ${historyControls('transfer', range.period, range, ['24h', '14d', '30d', '90d', '1y', 'custom'])}
      <div class="ts-hist-readout-row" id="ts-hist-readout">
        <strong id="ts-hist-time">${esc(sample?.time || transferLinks[range.link])}</strong>
        <span id="ts-hist-value" class="mono">${state.transferLoading ? '正在读取所选时段…' : state.transferReadFailed ? '读取失败，切换时段可重试' : data ? transferDetail(sample) : '正在读取历史…'}</span>
      </div>
      <div id="ec-fleet-transfer-hist" class="bnt-echart" style="height:190px;margin-top:4px"></div>
      ${data ? `<p class="muted-sm transfer-coverage">${esc(data.from)} 至 ${esc(data.to)} · ${data.available_from ? `最早采样 ${esc(data.available_from)}` : '尚无已记录样本'}</p>` : ''}
    </div>`;
  }
  const usageCacheDetail = (item) => Number.isFinite(item?.cache_hit_rate) ? item.cache_hit_rate + '%' : '—';
  let usagePeriodRead = 0;
  function updateUsageAnalytics(data) {
    state.ccsAnalytics = normalizeUsageAnalytics(data, state.usagePeriod);
    if (state.ccsAnalytics?.request_metrics_only && ['cost', 'cache'].includes(state.usageHeroMetric)) {
      state.usageHeroMetric = 'requests';
    }
  }

  function renderInteractiveUsageTrend(series, metric, todayDate) {
    if (!series.length) return '<div class="muted-sm chart-empty">暂无采样数据</div>';
    const W = 600;
    const H = 228;
    const padL = 68;
    const padR = 20;
    const padT = 26;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const vals = series.map((x) => Number(x[metric.field] || 0));
    const maxRaw = Math.max(0, ...vals);
    const maxV = metric.field === 'cache_hit_rate' ? 100 : (maxRaw > 0 ? maxRaw * 1.18 : 1);
    const n = series.length;
    const accent = metric.color || '#0d9488';
    const coords = vals.map((v, i) => {
      const x = n === 1 ? padL + plotW / 2 : padL + (i / (n - 1)) * plotW;
      const y = padT + plotH - (v / maxV) * plotH;
      return { x, y, v, item: series[i], idx: i };
    });
    const activeCoords = coords.filter((c) => !c.item.is_future);
    const drawCoords = activeCoords.length ? activeCoords : coords;
    const linePath = drawCoords.map((c, i) => {
      if (i === 0) return `M ${c.x.toFixed(1)} ${c.y.toFixed(1)}`;
      const prev = drawCoords[i - 1];
      const cx = ((prev.x + c.x) / 2).toFixed(1);
      return `C ${cx} ${prev.y.toFixed(1)}, ${cx} ${c.y.toFixed(1)}, ${c.x.toFixed(1)} ${c.y.toFixed(1)}`;
    }).join(' ');
    const baseY = (padT + plotH).toFixed(1);
    const areaPath = drawCoords.length
      ? `${linePath} L ${drawCoords[drawCoords.length - 1].x.toFixed(1)} ${baseY} L ${drawCoords[0].x.toFixed(1)} ${baseY} Z`
      : '';
    const firstFuture = coords.find((c) => c.item.is_future);
    const yTicks = [0, 0.5, 1].map((r) => ({
      y: (padT + plotH * (1 - r)).toFixed(1),
      label: metric.shortFormat ? metric.shortFormat(maxV * r) : metric.format(maxV * r),
    }));
    const xStep = n <= 8 ? 1 : Math.max(1, Math.ceil(n / 6));
    const peakIdx = vals.indexOf(maxRaw);
    const selIdx = state.usageSelectedSlot >= 0 && state.usageSelectedSlot < n ? state.usageSelectedSlot : peakIdx;
    const selItem = series[selIdx] || series[0];
    const hitW = Math.max(12, plotW / Math.max(n, 1));
    const barW = Math.max(4, Math.min(14, (plotW / Math.max(n, 1)) * 0.45));
    const labelPoints = [];
    const ranked = drawCoords.filter((c) => c.v > 0).slice().sort((a, b) => b.v - a.v);
    for (const c of ranked) {
      if (labelPoints.length >= 4) break;
      if (labelPoints.every((p) => Math.abs(p.x - c.x) >= 68)) labelPoints.push(c);
    }
    return `
      <div class="ichart-wrap" id="usage-trend-wrap">
        <div class="ichart-tooltip hidden" id="usage-trend-tip"></div>
        <svg class="ichart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
          <defs>
            <linearGradient id="usageTrendGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="${accent}" stop-opacity="0.26" />
              <stop offset="100%" stop-color="${accent}" stop-opacity="0.02" />
            </linearGradient>
          </defs>
          ${firstFuture ? `<rect class="ichart-future-band" x="${(firstFuture.x - hitW / 2).toFixed(1)}" y="${padT}" width="${Math.max(0, W - padR - (firstFuture.x - hitW / 2)).toFixed(1)}" height="${plotH}" rx="4" />` : ''}
          ${yTicks.map((t) => `
            <line x1="${padL}" y1="${t.y}" x2="${W - padR}" y2="${t.y}" stroke="var(--chart-grid)" stroke-dasharray="${t.y === baseY ? '' : '3 4'}" stroke-width="1" />
            <text x="${padL - 8}" y="${Number(t.y) + 3.5}" text-anchor="end" class="ichart-axis-txt">${esc(t.label)}</text>
          `).join('')}
          ${drawCoords.map((c) => {
            const bh = Math.max(0, Number(baseY) - c.y);
            return bh > 1 ? `<rect x="${(c.x - barW / 2).toFixed(1)}" y="${c.y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="2.5" fill="${accent}" opacity="${c.idx === selIdx ? '0.26' : '0.11'}" />` : '';
          }).join('')}
          ${areaPath ? `<path d="${areaPath}" fill="url(#usageTrendGrad)" />` : ''}
          ${linePath ? `<path d="${linePath}" fill="none" stroke="${accent}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />` : ''}
          <line id="usage-trend-crosshair" x1="0" y1="${padT}" x2="0" y2="${baseY}" stroke="${accent}" stroke-dasharray="3 3" stroke-width="1.2" opacity="0" />
          ${labelPoints.map((c) => {
            const lx = Math.max(padL + 22, Math.min(W - padR - 22, c.x));
            const ly = Math.max(13, c.y - 8);
            const txt = metric.shortFormat ? metric.shortFormat(c.v) : metric.format(c.v);
            return `<text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle" class="ichart-val-lbl">${esc(txt)}</text>`;
          }).join('')}
          ${coords.map((c) => `
            ${c.item.is_future
              ? `<circle class="ichart-dot" data-trend-dot="${c.idx}" cx="${c.x.toFixed(1)}" cy="${baseY}" r="2" fill="var(--bg-card)" stroke="var(--text-3)" stroke-dasharray="1.5 1.5" stroke-width="1.1" opacity="0.6" />`
              : `<circle class="ichart-dot ${c.idx === selIdx ? 'active' : ''}" data-trend-dot="${c.idx}" cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="${c.v > 0 ? 3.4 : 2}" fill="${c.idx === selIdx ? accent : 'var(--bg-card)'}" stroke="${accent}" stroke-width="1.8" />`
            }
            <rect class="ichart-hit" data-trend-idx="${c.idx}" x="${(c.x - hitW / 2).toFixed(1)}" y="${padT}" width="${hitW.toFixed(1)}" height="${plotH}" fill="transparent" />
          `).join('')}
          ${coords.filter((c, i) => i % xStep === 0 || i === n - 1).map((c, idx) => {
            const lbl = state.usagePeriod === 'today' && idx === 0 && todayDate
              ? `${todayDate.slice(5)} ${c.item.label}`
              : c.item.label;
            const tx = Math.max(padL + 16, Math.min(W - padR - 16, c.x));
            return `<text x="${tx.toFixed(1)}" y="${H - 8}" text-anchor="middle" class="ichart-axis-txt">${esc(lbl)}</text>`;
          }).join('')}
        </svg>
        <div class="ichart-slot-bar" id="usage-slot-detail">
          <span><strong>${esc(selItem.full_label || selItem.label)}</strong>${selItem.is_future ? '（未来时段）' : ''} · ${metric.label} <strong class="mono">${esc(metric.format(Number(selItem[metric.field] || 0)))}</strong></span>
          <span class="mono muted-sm">费用 ${usageCostDetail(selItem)} · ${fmtNum(selItem.requests)}次 · Token ${fmtCompact(selItem.tokens)} · 缓存 ${usageCacheDetail(selItem)}</span>
        </div>
      </div>
    `;
  }

  function renderInteractiveUsageHeatmap(an, metric) {
    const hm = an.heatmap_matrix;
    const series = an.series || [];
    const accent = metric.color || '#0d9488';
    const field = metric.field;
    const valOf = (item) => Number(item?.[field] || 0);
    const levelOf = (v, maxV) => (v > 0 ? `l${Math.min(4, Math.ceil((v / Math.max(0.0001, maxV)) * 4))}` : '');

    if (hm && hm.mode === 'week_hourly' && Array.isArray(hm.rows) && hm.rows.length) {
      const allCells = hm.rows.flatMap((r) => r.cells || []);
      const maxV = field === 'cache_hit_rate' ? 100 : Math.max(0.0001, ...allCells.map(valOf));
      const activeCell = state.usageSelectedCell || allCells.filter((c) => !c.is_future).reduce((best, c) => (valOf(c) > valOf(best) ? c : best), allCells[0]);
      return `
        <div class="ichart-wrap" id="usage-heat-wrap" style="--hm-accent:${accent}">
          <div class="ichart-tooltip hidden" id="usage-heat-tip"></div>
          <div class="hm-week-wrap">
            <div class="hm-hour-axis">
              <span>日期 \\ 时段</span>
              ${Array.from({ length: 24 }, (_, h) => `<span>${h % 4 === 0 || h === 23 ? String(h).padStart(2, '0') : ''}</span>`).join('')}
            </div>
            ${hm.rows.map((row, ri) => `
              <div class="hm-week-row">
                <span class="hm-row-label ${row.is_today ? 'today' : ''}">${esc(row.short_date)} <span style="opacity:.65">${esc(row.weekday)}</span></span>
                ${(row.cells || []).map((cell, ci) => {
                  const v = valOf(cell);
                  const lvl = cell.is_future ? 'future' : levelOf(v, maxV);
                  const isSel = activeCell && activeCell.full_label === cell.full_label;
                  const aria = `${cell.full_label} ${metric.label} ${metric.format(v)}`;
                  return `<button type="button" class="hm-cell ${lvl} ${isSel ? 'selected' : ''}" data-hm-ri="${ri}" data-hm-ci="${ci}" aria-label="${esc(aria)}"></button>`;
                }).join('')}
              </div>
            `).join('')}
          </div>
          <div class="ichart-slot-bar" id="usage-heat-detail">
            <span><strong>${esc(activeCell?.full_label || '--')}</strong>${activeCell?.is_future ? '（未来待发生）' : ''} · ${metric.label} <strong class="mono">${esc(metric.format(valOf(activeCell)))}</strong></span>
            <span class="mono muted-sm">费用 ${usageCostDetail(activeCell)} · ${fmtNum(activeCell?.requests)}次 · Token ${fmtCompact(activeCell?.tokens)} · 缓存 ${usageCacheDetail(activeCell)}</span>
          </div>
        </div>
      `;
    }

    if (hm && hm.mode === 'month_calendar' && Array.isArray(hm.weeks) && hm.weeks.length) {
      const allCells = hm.weeks.flatMap((w) => w.cells || []);
      const maxV = field === 'cache_hit_rate' ? 100 : Math.max(0.0001, ...allCells.map(valOf));
      const activeCell = state.usageSelectedCell || allCells.filter((c) => !c.is_future).reduce((best, c) => (valOf(c) > valOf(best) ? c : best), allCells[0]);
      return `
        <div class="ichart-wrap" id="usage-heat-wrap" style="--hm-accent:${accent}">
          <div class="ichart-tooltip hidden" id="usage-heat-tip"></div>
          <div class="hm-cal-head">${(hm.weekdays || []).map((w) => `<span>${esc(w)}</span>`).join('')}</div>
          <div class="hm-cal-grid">
            ${hm.weeks.flatMap((w, wi) => (w.cells || []).map((cell, ci) => {
              const v = valOf(cell);
              const lvl = cell.is_future ? 'future' : levelOf(v, maxV);
              const isSel = activeCell && activeCell.date === cell.date;
              const disp = cell.is_future ? '待发生' : (v > 0 ? (metric.shortFormat ? metric.shortFormat(v) : metric.format(v)) : '0');
              return `
                <button type="button" class="hm-cal-cell ${lvl} ${isSel ? 'selected' : ''}" data-hm-wi="${wi}" data-hm-ci="${ci}" aria-label="${esc(cell.full_label)} ${esc(metric.format(v))}">
                  <span class="iheat-cell-time">${esc(cell.label)}</span>
                  <span class="iheat-cell-val">${esc(disp)}</span>
                </button>
              `;
            })).join('')}
          </div>
          <div class="ichart-slot-bar" id="usage-heat-detail">
            <span><strong>${esc(activeCell?.full_label || '--')}</strong>${activeCell?.is_future ? '（未来）' : ''} · ${metric.label} <strong class="mono">${esc(metric.format(valOf(activeCell)))}</strong></span>
            <span class="mono muted-sm">费用 ${usageCostDetail(activeCell)} · ${fmtNum(activeCell?.requests)}次 · Token ${fmtCompact(activeCell?.tokens)} · 缓存 ${usageCacheDetail(activeCell)}</span>
          </div>
        </div>
      `;
    }

    if (!series.length) return '<div class="muted-sm chart-empty">暂无统计数据</div>';
    const maxV = field === 'cache_hit_rate' ? 100 : Math.max(0.0001, ...series.map(valOf));
    const selected = state.usageSelectedCell || series.filter(x => !x.is_future)
      .reduce((best, x) => valOf(x) > valOf(best) ? x : best, series[0]);
    return `
      <div class="ichart-wrap" id="usage-heat-wrap" style="--hm-accent:${accent}">
        <div class="ichart-tooltip hidden" id="usage-heat-tip"></div>
        <div class="iheat-grid">
          ${series.map((x, idx) => {
            const v = valOf(x);
            const lvl = x.is_future ? 'future' : levelOf(v, maxV);
            return `<button type="button" class="iheat-cell ${lvl} ${x.full_label === selected.full_label ? 'selected' : ''}" data-heat-idx="${idx}" aria-pressed="${x.full_label === selected.full_label}" aria-label="${esc(x.full_label || x.label)} ${esc(metric.format(v))}"><span class="iheat-cell-time">${esc(x.label)}</span><span class="iheat-cell-val">${esc(metric.shortFormat ? metric.shortFormat(v) : metric.format(v))}</span></button>`;
          }).join('')}
        </div>
        <div class="ichart-slot-bar" id="usage-heat-detail">
          <span><strong>${esc(selected.full_label || selected.label)}</strong>${selected.is_future ? '（未来时段）' : ''} · ${metric.label} <strong class="mono">${esc(metric.format(valOf(selected)))}</strong></span>
          <span class="mono muted-sm">费用 ${usageCostDetail(selected)} · ${fmtNum(selected.requests)}次 · Token ${fmtCompact(selected.tokens)} · 缓存 ${usageCacheDetail(selected)}</span>
        </div>
      </div>
    `;
  }

  function bindUsageChartInteractions() {
    const an = state.ccsAnalytics;
    const series = an?.series || [];
    if (!series.length) return;
    const metricMap = {
      cost: { field: 'cost_usd', label: '模型费用', color: '#0d9488', format: (x) => (x > 0 && x < 0.01 ? `$${x.toFixed(4)}` : fmtMoney(x)) },
      requests: { field: 'requests', label: '请求次数', color: '#2563eb', format: (x) => `${fmtNum(x)} 次` },
      error_rate: { field: 'error_rate', label: '模型报错率', color: '#dc2626', format: (x) => Number(x).toFixed(1) + '%' },
      tokens: { field: 'tokens', label: 'Token 用量', color: '#7c3aed', format: fmtCompact },
      cache: { field: 'cache_hit_rate', label: '缓存命中率', color: '#d97706', format: (x) => `${x}%` },
    };
    const metric = metricMap[state.usageHeroMetric] || metricMap.cost;
    const formatTip = (item) => `
      <div class="ichart-tip-title"><span>${esc(item.full_label || item.label)}${item.is_future ? ' · 待发生' : ''}</span><span class="mono" style="color:${metric.color}">${esc(metric.format(Number(item[metric.field] || 0)))}</span></div>
      <div class="ichart-tip-grid mono">
        <span class="muted-sm">费用</span><span>${usageCostDetail(item)}</span>
        <span class="muted-sm">请求 / 报错</span><span>${fmtNum(item.requests)} / ${fmtNum(item.errors || 0)}</span>
        <span class="muted-sm">Token 总量</span><span>${fmtCompact(item.tokens)}</span>
        <span class="muted-sm">缓存命中率</span><span>${usageCacheDetail(item)}</span>
      </div>
    `;
    const positionTip = (wrap, tip, ev) => {
      const rect = wrap.getBoundingClientRect();
      const relX = ev.clientX - rect.left;
      const relY = ev.clientY - rect.top;
      const tipW = tip.offsetWidth || 215;
      const left = relX + 14 + tipW > rect.width ? Math.max(6, relX - tipW - 14) : Math.max(6, relX + 14);
      const top = Math.max(6, Math.min(rect.height - 108, relY - 12));
      tip.style.left = `${left}px`;
      tip.style.top = `${top}px`;
    };
    const trendWrap = $('#usage-trend-wrap');
    const trendTip = $('#usage-trend-tip');
    const cross = $('#usage-trend-crosshair');
    const slotDetail = $('#usage-slot-detail');
    if (trendWrap && trendTip) {
      trendWrap.querySelectorAll('[data-trend-idx]').forEach((rect) => {
        const idx = Number(rect.dataset.trendIdx);
        const item = series[idx];
        if (!item) return;
        const show = (ev) => {
          trendTip.innerHTML = formatTip(item);
          trendTip.classList.remove('hidden');
          positionTip(trendWrap, trendTip, ev);
          const dot = trendWrap.querySelector(`[data-trend-dot="${idx}"]`);
          if (dot && cross) {
            cross.setAttribute('x1', dot.getAttribute('cx'));
            cross.setAttribute('x2', dot.getAttribute('cx'));
            cross.setAttribute('opacity', '0.8');
          }
          trendWrap.querySelectorAll('.ichart-dot').forEach((d) => d.classList.toggle('active', Number(d.dataset.trendDot) === idx));
          if (slotDetail) {
            slotDetail.innerHTML = `<span><strong>${esc(item.full_label || item.label)}</strong>${item.is_future ? '（未来时段）' : ''} · ${metric.label} <strong class="mono">${esc(metric.format(Number(item[metric.field] || 0)))}</strong></span><span class="mono muted-sm">费用 ${usageCostDetail(item)} · ${fmtNum(item.requests)}次 · Token ${fmtCompact(item.tokens)} · 缓存 ${usageCacheDetail(item)}</span>`;
          }
        };
        rect.onmouseenter = show;
        rect.onmousemove = (ev) => positionTip(trendWrap, trendTip, ev);
        rect.onclick = () => {
          state.usageSelectedSlot = idx;
          renderCurrentTab();
        };
      });
      trendWrap.onmouseleave = () => {
        trendTip.classList.add('hidden');
        if (cross) cross.setAttribute('opacity', '0');
      };
    }
    const heatWrap = $('#usage-heat-wrap');
    const heatTip = $('#usage-heat-tip');
    const heatDetail = $('#usage-heat-detail');
    const hm = an?.heatmap_matrix;
    if (heatWrap && heatTip) {
      const lookupCell = (el) => {
        if (el.dataset.hmRi !== undefined && hm?.rows) {
          return hm.rows[Number(el.dataset.hmRi)]?.cells?.[Number(el.dataset.hmCi)] || null;
        }
        if (el.dataset.hmWi !== undefined && hm?.weeks) {
          return hm.weeks[Number(el.dataset.hmWi)]?.cells?.[Number(el.dataset.hmCi)] || null;
        }
        if (el.dataset.heatIdx !== undefined) return series[Number(el.dataset.heatIdx)] || null;
        return null;
      };
      heatWrap.querySelectorAll('[data-hm-ri], [data-hm-wi], [data-heat-idx]').forEach((el) => {
        const item = lookupCell(el);
        if (!item) return;
        el.onmouseenter = (ev) => {
          heatTip.innerHTML = formatTip(item);
          heatTip.classList.remove('hidden');
          positionTip(heatWrap, heatTip, ev);
          if (heatDetail) {
            heatDetail.innerHTML = `<span><strong>${esc(item.full_label || item.label)}</strong>${item.is_future ? '（未来待发生）' : ''} · ${metric.label} <strong class="mono">${esc(metric.format(Number(item[metric.field] || 0)))}</strong></span><span class="mono muted-sm">费用 ${usageCostDetail(item)} · ${fmtNum(item.requests)}次 · Token ${fmtCompact(item.tokens)} · 缓存 ${usageCacheDetail(item)}</span>`;
          }
        };
        el.onmousemove = (ev) => positionTip(heatWrap, heatTip, ev);
        el.onclick = () => {
          state.usageSelectedCell = item;
          renderCurrentTab();
        };
      });
      heatWrap.onmouseleave = () => heatTip.classList.add('hidden');
    }
  }

  function trafficChart(history) {
    if (!history.length) return svgCyanChart([]);
    const down = history.map((x) => Number(x.down_kbps ?? x.rx_kbps ?? 0));
    const up = history.map((x) => Number(x.up_kbps ?? x.tx_kbps ?? 0));
    return `
      <div class="chart-legend">
        <span>${chartIcon('', 'arrow-down')}下载</span>
        <span class="chart-upload">${chartIcon('', 'arrow-up')}上传</span>
        <span class="muted-sm mono">峰值 ${Math.max(...down, ...up).toFixed(1)} KB/s</span>
      </div>
      ${svgCyanChart(down, up)}
    `;
  }

  function svgBarList(items, maxItems = 7) {
    const list = (items || []).slice(0, maxItems);
    if (!list.length) return '<div class="muted-sm">暂无数据</div>';
    const maxV = Math.max(0.0001, ...list.map((i) => Number(i.value || 0)));
    return `
      <div class="row-list">
        ${list
          .map((it) => {
            const value = Number(it.value || 0);
            const pct = value > 0 ? Math.min(100, Math.max(2, value / maxV * 100)) : 0;
            return `
              <div class="row-item" style="padding:8px 0">
                <div style="flex:1;min-width:0">
                  <div class="chart-row-head">
                    <span class="chart-row-label">${chartIcon(it.icon, it.glyph)}<span>${esc(it.label)}</span></span>
                    <span class="chart-row-value mono muted-sm">${esc(it.display)}</span>
                  </div>
                  <div class="bar-track"><div class="bar-fill" style="width:${pct.toFixed(1)}%"></div></div>
                </div>
              </div>
            `;
          })
          .join('')}
      </div>
    `;
  }

  function pipelineStepsHtml(steps) {
    if (!Array.isArray(steps) || !steps.length) return '';
    return `
      <div class="pipeline-flow">
        ${steps
          .map(
            (s, i) => `
              <div class="pipe-step">
                <div class="pipe-stage">${i + 1}. ${esc(s.stage)}</div>
                <div class="pipe-label">${esc(s.label)}</div>
              </div>
              ${i < steps.length - 1 ? '<div class="pipe-arrow"><i data-lucide="arrow-right"></i></div>' : ''}
            `
          )
          .join('')}
      </div>
    `;
  }

  // =========================================================================
  // SIDEBAR LIVE CHROME
  // =========================================================================
  let sleeplessBusy = false, sleeplessRevision = 0, sleeplessRead = 0;
  let sleeplessStatus = null;
  let lastSleeplessEvent = null;
  const sleeplessEvent = 'fleet-sleepless-changed';
  const sleeplessChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('fleet-sleepless') : null;

  function updateSleeplessStatus(sl) {
    sleeplessStatus = sl;
    updateSleeplessControls();
  }

  async function refreshSleeplessStatus() {
    if (sleeplessBusy) return;
    const revision = sleeplessRevision;
    const read = ++sleeplessRead;
    const sl = await apiGet('/api/sleepless', globalThis.AbortSignal?.timeout?.(3000)).catch(() => null);
    if (!sleeplessBusy && revision === sleeplessRevision && read === sleeplessRead) {
      sleeplessRevision++;
      updateSleeplessStatus(sl?.ok ? sl : null);
    }
  }
  function receiveSleeplessEvent(id) {
    if (typeof id !== 'string' || lastSleeplessEvent === id) return;
    lastSleeplessEvent = id;
    return refreshSleeplessStatus();
  }

  sleeplessChannel?.addEventListener('message', event => {
    if (event.data === 'changed') return refreshSleeplessStatus();
    if (event.data?.type === sleeplessEvent) return receiveSleeplessEvent(event.data.id);
  });
  v2OpsChannel?.addEventListener('message', event => {
    const rec = event.data?.receipt;
    if (!rec || typeof rec !== 'object') return;
    if (rec.resource_key && Number.isInteger(rec.resource_revision)) {
      v2ResourceRevisions.set(rec.resource_key, rec.resource_revision);
    }
    if (rec.domain === 'sleepless' || String(rec.action || '').startsWith('/api/sleepless/')) {
      void receiveSleeplessEvent(event.data.broadcast_id || rec.op_id);
    }
  });
  window.addEventListener(sleeplessEvent, event => receiveSleeplessEvent(event.detail));
  window.addEventListener('message', event => {
    if (window.parent !== window && event.source === window.parent &&
        event.origin === 'http://127.0.0.1:20003' && event.data?.type === sleeplessEvent) {
      return receiveSleeplessEvent(event.data.id);
    }
  });

  function notifySleeplessChange() {
    const id = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
    sleeplessChannel?.postMessage({ type: sleeplessEvent, id });
    window.webkit?.messageHandlers?.cockpit?.postMessage({ action: sleeplessEvent, id });
  }

  async function runSleeplessAction(action, body) {
    if (sleeplessBusy) return;
    sleeplessBusy = true;
    updateSleeplessControls();
    const result = await apiPost('/api/sleepless/' + action, body, globalThis.AbortSignal?.timeout?.(12000));
    const sl = result.status || (result.prefs ? result : await apiGet('/api/sleepless', globalThis.AbortSignal?.timeout?.(3000)).catch(() => null));
    sleeplessBusy = false;
    sleeplessRevision++;
    if (result.ok) notifySleeplessChange();
    updateSleeplessStatus(sl);
    const unconfirmed = result.ok && typeof body?.prevent_lid_sleep === 'boolean' && sl?.power?.sleep_disabled !== body.prevent_lid_sleep;
    const message = result.error || result.warning || result.reason || (unconfirmed ? 'macOS 尚未确认合盖防休眠状态' : '') ||
      (result.ok && (action === 'prefs' && !Object.hasOwn(body, 'prevent_lid_sleep') ? '防休眠偏好已保存' : sl?.mode_label));
    toast(message || '未收到成功的防休眠操作回执', result.ok && !result.warning && !unconfirmed ? 'ok' : 'err');
  }

  function toggleSleeplessLid() {
    const sl = sleeplessStatus;
    const current = sl?.power?.sleep_disabled;
    if (typeof current !== 'boolean') return;
    if (current && !sl.lid_pmset_applied) {
      return runSleeplessAction('disable', { reason: '主窗口关闭合盖防休眠', force_lid: true });
    }
    if (!current && !sl.active) {
      return runSleeplessAction('enable', {
        duration_minutes: sl.prefs?.default_duration_min ?? 120, prevent_lid_sleep: true, source: 'web',
      });
    }
    return runSleeplessAction('prefs', { prevent_lid_sleep: !current });
  }

  function toggleSleeplessSession(source) {
    const sl = sleeplessStatus;
    if (typeof sl?.active !== 'boolean' || typeof sl?.power?.sleep_disabled !== 'boolean') return;
    if (sl.active || sl.lid_restore_pending || sl.power.sleep_disabled) {
      const force = sl.power.sleep_disabled && !sl.lid_pmset_applied;
      return runSleeplessAction('disable', { reason: '主窗口关闭', force_lid: force });
    }
    return runSleeplessAction('enable', {
      duration_minutes: sl.prefs?.default_duration_min ?? 120, prevent_lid_sleep: true, source,
    });
  }

  function updateChrome() {
    const ov = state.overview;
    if (!ov) return;
    const bHw = (ov.book && ov.book.hardware) || {};
    const mHw = (ov.mini && ov.mini.hardware) || {};
    const pctText = (value) => Number.isFinite(value) ? `${value}%` : '--';
    const bookCpuText = pctText(bHw.cpu_pct);
    const miniCpuText = ov.mini?.online === false ? '离线' : pctText(mHw.cpu_pct);
    const trC = (ov.traffic && ov.traffic.combined) || {};
    const ccsToday = ov.magpie_today || {};
    const autoSum = ov.automations_summary || {};
    const hub = ((ov.mini || {}).stock || {}).realtime_hub || {};

    const writeText = (selector, value) => {
      const node = $(selector);
      if (node) node.textContent = value;
    };
    writeText('#tick-hosts', `Book ${bookCpuText} · Mini ${miniCpuText}`);
    updateOverviewReadings();
    writeText('#health-score-val', Number.isFinite(ov.health_score) ? `${ov.health_score} 分` : '');
    writeText('#nav-net-speed', Number.isFinite(trC.rx_kbps) ? `↓${Math.round(trC.rx_kbps)}K` : '待读数');
    writeText('#nav-today-cost', Number.isFinite(ccsToday.total_cost_usd) ? fmtMoney(ccsToday.total_cost_usd) : '—');
    writeText('#nav-ccs-count', ov.magpie_summary?.providers_total ? String(ov.magpie_summary.providers_total) : '');
    if ($('#nav-mcp-count') && state.magpie?.summary) $('#nav-mcp-count').textContent = String(state.magpie.summary.mcp_total || '');
    if ($('#nav-skill-count')) $('#nav-skill-count').textContent = String(state.magpie?.summary?.skills_total ?? ov.magpie_summary?.skills_total ?? '');
    if ($('#nav-price-count') && state.magpie?.summary) $('#nav-price-count').textContent = String(state.magpie.summary.pricing_total || '');

    const alertsCnt = (ov.alerts || []).length;
    const navAl = $('#nav-alerts-count');
    if (navAl) {
      navAl.textContent = alertsCnt > 0 ? String(alertsCnt) : '';
      navAl.className = `ccs-nav-pill ${alertsCnt > 0 ? 'warn' : ''}`;
    }

    const pending = Number(ov.pending_approvals || 0);
    const navRsi = $('#nav-rsi-count');
    if (navRsi) {
      navRsi.textContent = pending > 0 ? String(pending) : '';
      navRsi.className = `ccs-nav-pill ${pending > 0 ? 'warn' : ''}`;
    }

    const navJobs = $('#nav-jobs-count');
    if (navJobs) {
      navJobs.textContent = autoSum.abnormal_count ? `${autoSum.abnormal_count}异常` : '';
      navJobs.className = `ccs-nav-pill ${autoSum.abnormal_count ? 'warn' : ''}`;
    }

    const navBill = $('#nav-billing-alerts');
    if (navBill) {
      const bAlert = (ov.alerts || []).find((a) => a.id === 'billing-low-or-expiring');
      const bCnt = Number(state.billingHub?.summary?.alert_count || 0) || (bAlert ? 1 : 0);
      navBill.textContent = bCnt > 0 ? `${bCnt}预警` : '';
      navBill.className = `ccs-nav-pill ${bCnt > 0 ? 'warn' : ''}`;
    }

  }

  function updateSleeplessControls() {
    const sl = sleeplessStatus || {};
    const lid = sl.power?.sleep_disabled;
    const running = typeof sl.active === 'boolean' && typeof lid === 'boolean' ? sl.active || lid : null;
    const prefs = sl.prefs || {};
    const status = sleeplessBusy ? '正在执行…' : sl.mode_label || '防休眠状态未确认';
    const overviewLabel = $('#overview-sleepless-label');
    if (overviewLabel) overviewLabel.textContent = status;
    const panelStatus = $('#sleep-control-status');
    if (panelStatus) {
      panelStatus.textContent = status;
      panelStatus.classList.toggle('warn', Boolean(sl.lid_restore_pending));
      panelStatus.classList.toggle('action', Boolean(running && !sl.lid_restore_pending));
    }
    for (const [id, value] of [
      ['sw-sleep-session', running], ['sw-sleep-lid', lid],
      ['sw-sleep-display', prefs.keep_display], ['sw-sleep-lowpwr', prefs.auto_off_low_power],
    ]) {
      const button = $('#' + id);
      if (!button) continue;
      button.classList.toggle('on', value === true);
      button.setAttribute('aria-pressed', String(value === true));
      button.disabled = sleeplessBusy || typeof value !== 'boolean';
    }
    $$('[data-sleep-preset]').forEach(button => {
      const selected = Boolean(sl.active && Number(button.dataset.sleepPreset) === (sl.planned_minutes || 0));
      button.classList.toggle('primary', selected);
      button.setAttribute('aria-pressed', String(selected));
      button.disabled = sleeplessBusy || typeof sl.active !== 'boolean';
    });
    const floor = prefs.battery_floor_pct;
    const range = $('#rng-sleep-floor');
    if (range) {
      if (Number.isFinite(floor) && !range.matches(':active')) range.value = String(floor);
      range.disabled = sleeplessBusy || !Number.isFinite(floor);
    }
    for (const [id, value] of [
      ['sleep-lid-note', sl.lid_label || '合盖防休眠状态未知'],
      ['sleep-floor-label', '低电量自动关闭（当前 ' + (Number.isFinite(floor) ? floor + '%' : '未确认') + '）'],
      ['sleep-usage', '今日 ' + (sl.stats?.today_minutes ?? '—') + ' 分钟 · 累计 ' + (sl.stats?.total_hours ?? '—') + ' 小时'],
      ['fleet-battery-level', (sl.power?.battery_pct ?? '--') + '%'],
    ]) {
      const label = $('#' + id);
      if (label) label.textContent = value;
    }
    const archive = $('#sleep-history');
    if (archive) {
      const items = state.sleepHistory?.items || [];
      const previous = archive.querySelector('.row-list')?.scrollTop || 0;
      const markup = renderSleeplessHistory(items, sl.legacy_sleepless_running);
      if (archive._lastMarkup !== markup) {
        archive.innerHTML = markup;
        archive._lastMarkup = markup;
        const list = archive.querySelector('.row-list');
        if (list) list.scrollTop = previous;
      }
    }
    if ($('#ec-fleet-sleep-hist') && window.FleetCharts) {
      window.FleetCharts.mountSleepHistory('ec-fleet-sleep-hist', state.sleepHistory);
    }
    const slBtn = $('#btn-sleepless-quick');
    const slLbl = $('#sleepless-top-label');
    if (slBtn && slLbl) {
      slBtn.classList.toggle('active-sleep', Boolean(running));
      slBtn.disabled = sleeplessBusy || running === null;
      slBtn.title = status;
      if (sleeplessBusy) slLbl.textContent = '正在执行…';
      else if (sl.lid_restore_pending) slLbl.textContent = '合盖待恢复';
      else if (sl.power?.sleep_disabled == null) slLbl.textContent = '合盖状态未知';
      else if (sl.power.sleep_disabled) slLbl.textContent = '合盖防休眠 开';
      else if (sl.active) slLbl.textContent = sl.remaining_sec == null ? '防休眠会话 开' : `防休眠 ${Math.ceil(sl.remaining_sec / 60)}m`;
      else slLbl.textContent = '防休眠 关';
    }
  }

  // =========================================================================
  // Total, live and historical values keep their own source clocks.
  function freshHardware(time, now = Date.now()) {
    const stamp = typeof time === 'string' && /^\d{4}-\d\d-\d\dT/.test(time) ?
      Date.parse(time.replace(/(T\d\d:\d\d:\d\d(?:\.\d+)?)$/, '$1+08:00')) : NaN;
    return now - stamp >= -30000 && now - stamp <= 180000;
  }

  const thermalZh = v => Number.isInteger(v) ? ['正常', '中等', '偏高', '严重'][v] || '未知' : '未知';

  function deviceReadings(hw, online) {
    // Only old probes without per-metric clocks use the bundle's sample time.
    const sourceTime = key => Object.hasOwn(hw, key) ? hw[key] : hw.sampled_at;
    const read = (n, at, max) => online && Number.isFinite(n) && n >= 0 && n <= max && freshHardware(at) ? n : null;
    const cpuAt = sourceTime('cpu_sampled_at');
    const memAt = sourceTime('memory_sampled_at');
    const cpu = read(hw.cpu_pct, cpuAt, 100);
    const memory = read(hw.memory_pct, memAt, 100);
    const temperature = read(hw.temperature_c, hw.sensor_sampled_at, 130);
    const fan = read(hw.fan_rpm, hw.sensor_sampled_at, 20000);
    const thermal = read(hw.thermal_state, hw.sampled_at, 3);
    const disk = read(hw.disk_free_gb, hw.sampled_at, Infinity);
    const at = cpu !== null ? cpuAt : memory !== null ? memAt : hw.sensor_sampled_at;
    return { cpu, memory, at, fan, thermal, disk,
      temperature: temperature !== null && temperature > 0 && temperature < 130 ? temperature : null };
  }

  function updateOverviewReadings() {
    const root = $('#overview-readings');
    const ov = state.overview;
    if (!root || !ov || state.tab !== 'overview') return;
    const set = (key, value, tone = '') => {
      const node = root.querySelector(`[data-reading="${key}"]`);
      if (!node) return;
      const text = String(value ?? '—');
      if (node.textContent !== text) node.textContent = text;
      if (node.dataset.tone !== tone) node.dataset.tone = tone;
    };
    const meter = (key, n) => {
      const valid = Number.isFinite(n) && n >= 0 && n <= 100;
      const bar = root.querySelector(`[data-level="${key}"]`);
      if (bar) {
        bar.style.setProperty('--fill', (valid ? n : 0) + '%');
        bar.dataset.missing = String(!valid);
      }
      set(key, valid ? (Math.round(n * 10) / 10) + '%' : '—');
    };
    for (const host of ['book', 'mini']) {
      const hw = ov[host]?.hardware || {};
      const offline = host === 'mini' && ov.mini?.online === false;
      const reachable = host === 'book' || ov.mini?.online === true;
      const { cpu, memory, temperature, thermal, disk, at } = deviceReadings(hw, reachable);
      const confirmed = Number.isFinite(cpu) || Number.isFinite(memory);
      set(host + '-state', offline ? '不可达' : !reachable ? '待核验' : confirmed ?
        (host === 'book' ? '本机' : '已连接') : '等待读数', offline ? 'bad' : confirmed ? 'ok' : 'warn');
      meter(host + '-cpu', cpu);
      meter(host + '-mem', memory);
      const tempValid = Number.isFinite(temperature);
      const heat = tempValid ? Math.round(temperature * 10) / 10 + ' °C' : '—';
      set(host + '-heat', heat, thermal === 3 ? 'bad' : thermal === 2 ? 'warn' : '');
      const machine = root.querySelector(`.live-${host}`);
      if (machine) machine.title = [`macOS 热压力${thermalZh(thermal)}`, tempValid ? `温度采样于 ${clockLabel(hw.sensor_sampled_at)}` : '', '点击查看设备详情'].filter(Boolean).join(' · ');
      set(host + '-disk', disk === null ? '—' : Math.round(disk) + ' GB');
      set(host + '-time', offline ? '等待重连' : confirmed ? clockLabel(at) : '待采样');
    }

    const summary = root.querySelector('.live-summaries');
    const cpuLabel = host => root.querySelector(`[data-reading="${host}-cpu"]`)?.textContent || '—';
    if (summary) summary.setAttribute('aria-label', `CPU 采样 · Book ${cpuLabel('book')} · Mini ${ov.mini?.online === false ? '离线' : cpuLabel('mini')}`);
    const snapshot = state.workbenches;
    const routes = window.FleetV2Routes;
    const quota = routes?.quotaReadings(snapshot, state.workbenchReadFailed);
    const readingTime = (seconds, day = false) => {
      if (!Number.isFinite(seconds) || seconds <= 0 || seconds > 8640000000000) return '—';
      const str = workbenchClock.format(new Date(seconds * 1000));
      return day ? str.slice(0, -3) : str.slice(-8, -3);
    };
    set('guard-state', quota?.status || '待核验', quota?.status === '已启用' ? 'ok' : 'warn');
    for (const [idx, id] of ['five', 'week'].entries()) {
      const data = quota?.windows[idx];
      meter(id, data?.remaining_percent);
      set(id + '-reset', data ? `${readingTime(data.resets_at, idx === 1)} 重置` : '待核验');
      const line = root.querySelector(`[data-quota="${id}"]`);
      if (line) line.title = data ? `采样于 ${readingTime(data.observed_at, true)}，重置于 ${readingTime(data.resets_at, true)}` : '没有有效额度读数';
    }
    const rows = routes?.workbenchRows(snapshot, state.workbenchReadFailed) || [];
    syncServiceMatrix(rows, snapshot);
    const { bad, pending, missing, filter, label, tone } = routes?.workbenchSummary(rows) ||
      { bad: [], pending: [], missing: true, filter: 'all', label: '待核验', tone: 'warn' };
    const focus = root.querySelector('[data-wb-focus]');
    if (focus) {
      focus.dataset.wbFocus = filter;
      focus.title = (bad.length ? bad : pending).map(row => `${workbenchHosts[row.host]} · ${row.name}`).join('\n') || '查看全局工作台';
    }
    const at = snapshot ? readingTime(snapshot.checked_at) : '';
    set('services', label, tone);
    set('service-detail', missing ? (state.workbenchReadFailed ? '读取失败 · 查看详情' : snapshot ? '采样无效' : '等待读取') :
      `${rows.length} 项 · ${at} 采样${pending.length && bad.length ? ' · ' + pending.length + ' 待核验' : ''}`);
    const steps = ov.automations_summary || {};
    const today = ov.magpie_today || {};
    set('jobs', Number.isFinite(steps.total) ? steps.total + ' 项' : '—');
    set('jobs-detail', Number.isFinite(steps.abnormal_count) ? `${steps.abnormal_count} 异常` : '异常待核验',
      steps.abnormal_count > 0 ? 'warn' : '');
    set('requests', Number.isFinite(today.request_count) ? fmtNum(today.request_count) + ' 次' : '—');
    set('request-detail', Number.isFinite(today.cache_hit_rate) ? `缓存命中 ${today.cache_hit_rate}%` : '缓存待核验');
    for (const [key, val] of [['rx', ov.traffic?.combined?.rx_kbps], ['tx', ov.traffic?.combined?.tx_kbps]]) {
      const el = root.querySelector(`[data-live-overview="${key}"]`);
      if (el) el.textContent = Number.isFinite(val) && ov.mini?.online === true ? String(val) : '—';
    }
  }

  const serviceTitles = {
    cockpit: '中控台', orra: 'Orra 眼镜', 'kaoyan-mobile': '考研手机端', mude: '本地裁判',
    'hermes-studio': 'Hermes 管理端', 'hermes-mini': 'Hermes 服务',
    'evolve-book': '经验同步', 'evolve-mini': '经验同步', 'xiaodou-bridge': '小豆协作桥',
    'agent-bridge': '智能体通信', 'mini-probe': '遥测探针', 'quant-bridge': 'QUANTAI 桥接',
    'quant-data': '数据服务', 'quant-tunnel': '数据隧道', ticker: '实时行情', stockdb: 'StockDB',
    'task-intake-book': '任务收集', 'task-intake-mini': '任务收集', 'auth-watchdog': '登录巡检',
    'content-harvester': '内容采集', 'feishu-watchdog': '飞书巡检', 'weflow-book': 'WeFlow',
    'weflow-mini': 'WeFlow', bilinote: 'BiliNote', 'bilinote-sync': '笔记归档', 'quota-guard': '额度保护',
    magpie: 'Magpie', 'magpie-mini': '模型网关', 'fleet-gateway': '模型转发',
    'gemini-book': '上传中继', 'gemini-mini': '上传中继',
    'cli-proxy-book': 'CLI 代理', 'cli-proxy-mini': 'CLI 代理',
  };

  let matrixUpdatePending = false;

  function syncServiceMatrix(rows, snapshot) {
    const matrix = $('#service-matrix');
    if (!matrix || state.overviewMode !== 'services') return;
    const stamp = JSON.stringify([snapshot?.checked_at, state.workbenchReadFailed,
      rows.map(item => [item.id, item.status, item.checked_at])]);
    if (matrix.dataset.stamp === stamp) return;
    if (matrix.firstElementChild && (activePointers.size || keyPress)) {
      matrixUpdatePending = true;
      return;
    }
    matrixUpdatePending = false;
    const active = document.activeElement?.dataset?.serviceId;
    matrix.dataset.stamp = stamp;
    if (!rows.length) {
      matrix.innerHTML = `<div role="status" class="matrix-empty">${state.workbenchReadFailed ? '暂时无法读取双机采样' :
        snapshot ? '暂无服务记录' : '正在读取双机采样…'}</div>`;
      return;
    }
    const legend = Object.entries(workbenchStates).map(([status,label]) => {
      const count = rows.filter(row => row.status === status).length;
      if (!count) return '';
      return `<button class="matrix-key wb-color-${status}" type="button" data-service-filter="${status}" title="只看${label}的服务">
        <i></i>${label} <b>${count}</b></button>`;
    }).join('');
    const cell = (host, group) => {
      const items = rows.filter(row => row.host === host && row.group === group);
      const tiles = items.map(item => {
        const status = workbenchStates[item.status];
        const name = serviceTitles[item.id] || item.name;
        const why = item.stale ? '采样失效' : item.detail;
        const hint = [workbenchHosts[host], item.name, status, why, item.port ? `端口 ${item.port}` : ''].filter(Boolean).join(' · ');
        return `<button type="button" class="service-tile wb-color-${item.status}" data-service-id="${esc(item.id)}"
          aria-label="${esc(hint)}" title="${esc(hint)}"><i></i>${esc(name)}</button>`;
      }).join('');
      return `<div class="service-cell" data-device="${workbenchHosts[host]}">${tiles || '<span class="muted-sm">—</span>'}</div>`;
    };
    const groups = snapshot.groups.filter(group => rows.some(item => item.group === group.id));
    matrix.innerHTML = `<div class="matrix-legend">${legend}</div>
      ${state.workbenchReadFailed || rows.every(row => row.stale) ?
        '<p role="status" class="wb-uncertain">当前采样不可用，以下仅列出上次检查的服务。</p>' : ''}
      <div class="service-grid">
        <div class="service-grid-head"><span>用途</span><span>MacBook</span><span>Mac mini</span></div>
        ${groups.map(group => `<div class="service-grid-row">
          <h3>${esc(group.label)}</h3>${cell('book', group.id)}${cell('mini', group.id)}
        </div>`).join('')}
      </div>`;
    if (active) Array.from(matrix.querySelectorAll('[data-service-id]')).find(el =>
      el.dataset.serviceId === active)?.focus({ preventScroll: true });
  }

  function bindOverviewModes() {
    const matrix = $('#service-matrix');
    if (!matrix) return;
    matrix.onclick = event => {
      const target = event.target.closest('[data-service-id],[data-service-filter]');
      if (target) void openWorkbench(target.dataset.serviceFilter, target.dataset.serviceId);
    };
    $$('[data-overview-mode]').forEach(button => {
      button.onclick = () => {
        const mode = button.dataset.overviewMode;
        if (state.overviewMode === mode) return;
        state.overviewMode = mode;
        $$('[data-overview-mode]').forEach(el => el.setAttribute('aria-pressed', String(el === button)));
        matrix.hidden = mode !== 'services';
        $('#flow-visual').hidden = mode === 'services';
        $('#flow-title').textContent = mode === 'services' ? '双机服务' : '全系统信息流';
        if (mode === 'services') {
          stopFlowReads();
          updateOverviewReadings();
        } else {
          void loadFlowSources();
        }
        mountTabParticleFlows();
      };
    });
  }


  function overviewReadings() {
    const bar = (id, name, quota = false) => `<span class="live-metric" ${quota ? `data-quota="${id}"` : ''}>
      <span>${name}</span><span class="live-level" data-level="${id}" aria-hidden="true"></span>
      <strong data-reading="${id}">—</strong>${quota ? `<small data-reading="${id}-reset"></small>` : ''}
    </span>`;
    const machines = ['book', 'mini'].map(host => `
      <button type="button" class="live-summary live-${host}" data-open-device="${host}">
        <span class="live-heading"><img src="/assets/icons/${host === 'book' ? 'macbook' : 'macmini'}.png" alt=""/>
          <strong>${workbenchHosts[host]}</strong><span class="live-state" data-reading="${host}-state"></span>
          <i data-lucide="chevron-right"></i></span>
        ${bar(host + '-cpu', 'CPU')}${bar(host + '-mem', '内存')}
        <span class="live-foot"><span>温度 <b data-reading="${host}-heat"></b></span><span>可用 <b data-reading="${host}-disk"></b></span><time data-reading="${host}-time"></time></span>
      </button>`).join('');
    const ov = state.overview;
    const cpuValue = (value) => Number.isFinite(value) ? value + '%' : '待核验';
    const cpuSummary = `Book ${cpuValue(ov.book?.hardware?.cpu_pct)} · Mini ${ov.mini?.online === false ? '离线' : cpuValue(ov.mini?.hardware?.cpu_pct)}`;
    return `<section id="overview-readings" aria-label="双机与服务">
      <div class="live-summaries" role="group" aria-label="CPU 采样 · ${esc(cpuSummary)}">
        ${machines}
        <button type="button" class="live-summary live-guard" data-jump-tab="workbenches" data-wb-target="quota-guard">
          <span class="live-heading"><img src="/assets/icons/codex.png" alt=""/><strong>GPT 剩余额度</strong>
            <span class="live-state" data-reading="guard-state"></span><i data-lucide="chevron-right"></i></span>
          ${bar('five', '5 小时', true)}${bar('week', '每周', true)}
          <span class="live-foot">额度保护 · 每 15 分钟采样</span>
        </button>
      </div>
      <div class="live-indicators">
        <button type="button" data-jump-tab="workbenches" data-wb-focus="all">
          <span><i data-lucide="server"></i>服务巡检</span><strong data-reading="services"></strong><small data-reading="service-detail"></small>
        </button>
        <button type="button" data-jump-tab="automations" data-focus-automations title="优先查看异常的自动化任务">
          <span><i data-lucide="workflow"></i>自动化任务</span><strong data-reading="jobs"></strong><small data-reading="jobs-detail"></small>
        </button>
        <button type="button" data-jump-tab="gw-usage">
          <span><i data-lucide="chart-no-axes-combined"></i>今日模型请求</span><strong data-reading="requests"></strong><small data-reading="request-detail"></small>
        </button>
        <button type="button" data-jump-tab="fleet" data-network="1">
          <span><i data-lucide="arrow-down-up"></i>双机网速</span><strong>↓ <span data-live-overview="rx">—</span> <em>KB/s</em></strong>
          <small>↑ <span data-live-overview="tx">—</span> KB/s</small>
        </button>
      </div>
    </section>`;
  }

  const alertRecipients = {
    'book-codex': 'MacBook Codex', 'mini-hermes': 'Mac mini Hermes',
    'book-workbuddy': 'MacBook WorkBuddy', 'book-hermes': 'MacBook Hermes', 'mini-codex': 'Mac mini Codex',
  };

  function alertRecipient(alert) {
    if (!alert?.title || ['billing-ledger', 'otp', 'bitwarden', 'login-hub'].includes(alert.target_tab)) return '';
    return Object.hasOwn(alertRecipients, alert.target_peer) ? alertRecipients[alert.target_peer] : '';
  }

  function renderOverview() {
    const ov = state.overview;
    if (!ov) return '<div class="loading-state">正在加载总览数据…</div>';
    const alerts = ov.alerts || [];
    const categories = [...new Map(alerts.map(a => [[a.target_tab, a.category].join('|'), a])).values()];
    return `
      ${pageHeader('layout-grid', '运行总览', '', `<span class="live-clock" id="overview-updated">${esc(clockLabel(ov.ts))}</span>`)}
      <div class="ccs-body overview-body">
        <div id="overview-alert-slot">
        ${
          alerts.length
            ? `
              <div class="alert-dock" id="overview-alert-dock">
                <div class="alert-dock-bar">
                  <div class="alert-dock-left">
                    <span class="dot ${alerts.some((a) => a.severity !== 'info') ? 'warn' : 'direct'}"></span>
                    <span class="alert-dock-title">${alerts.length} 项系统提醒</span>
                    <span class="muted-sm" id="overview-alert-time">更新于 ${clockLabel(ov.ts)}</span>
                    <div class="alert-dock-tags">
                      ${categories.map((a) => `<button type="button" class="chip alert-tag-jump ${a.severity === 'info' ? 'direct' : 'warning'}" data-alert-jump-tab="${esc(a.target_tab || 'fleet')}" title="点击直达「${esc(a.category || '提醒')}」对应页面">${esc(a.category || '提醒')} ↗</button>`).join('')}
                    </div>
                  </div>
                  <button type="button" class="alert-dock-right" id="btn-toggle-alerts" aria-expanded="${state.alertsExpanded ? 'true' : 'false'}">
                    <span>${state.alertsExpanded ? '收起' : '查看明细'}</span>
                    <i data-lucide="${state.alertsExpanded ? 'chevron-up' : 'chevron-down'}" style="width:14px;height:14px"></i>
                  </button>
                </div>
                ${state.alertsExpanded ? `
                  <div class="alert-dock-list">
                    ${alerts
                      .map(
                        (a, idx) => `
                          <div class="alert-dock-item">
                            <span class="dot ${a.severity === 'info' ? 'direct' : 'warn'}"></span>
                            <div class="alert-dock-item-body" data-jump-tab="${esc(a.target_tab || 'fleet')}" style="cursor:pointer" title="点击前往对应管理页">
                              <div class="alert-dock-item-top">
                                <span class="alert-dock-item-title">${esc(a.title)}</span>
                                <span class="chip ${a.severity === 'info' ? 'direct' : 'warning'}">${esc(a.category || '提醒')}</span>
                              </div>
                              <div class="alert-dock-item-sub">${esc(a.detail)}</div>
                            </div>
                            <div class="alert-dock-item-actions">
                              <button type="button" class="btn sm" data-jump-tab="${esc(a.target_tab || 'fleet')}">前往查看 ↗</button>
                              ${alertRecipient(a) ? `<button type="button" class="btn sm" data-alert-dispatch="${idx}">派给 ${esc(alertRecipient(a))}…</button>` : ''}
                            </div>
                          </div>
                        `
                      )
                      .join('')}
                  </div>
                ` : ''}
              </div>
            `
            : ''
        }
        </div>

        ${overviewReadings()}
        <section class="flow-surface">
          <div class="ccs-card-head">
            <div class="ccs-card-title"><i data-lucide="workflow"></i><span id="flow-title">${state.overviewMode === 'services' ? '双机服务' : '全系统信息流'}</span></div>
            <div class="flow-switch" role="group" aria-label="切换展示方式">
              ${[['services', '运行矩阵'], ['cyto', '交互图谱'], ['lanes', '泳道明细']].map(([id, label]) =>
                `<button type="button" aria-pressed="${state.overviewMode === id}" data-overview-mode="${id}">${label}</button>`).join('')}
            </div>
          </div>
          <div id="service-matrix" ${state.overviewMode !== 'services' ? 'hidden' : ''}></div>
          <div id="flow-visual" ${state.overviewMode === 'services' ? 'hidden' : ''}><div id="pf-overview"></div></div>
        </section>
      </div>
    `;
  }

  // =========================================================================
  // TAB 2: FLEET — HARDWARE, TRAFFIC & BUILT-IN SLEEPLESS
  // =========================================================================
  const monitorRoute = (value) => window.FleetMonitor.routeLabel(value);
  const monitorHardwareRows = (hw, host) => window.FleetMonitor.hardwareRows(hw, esc, host);
  const renderMonitor = () => window.FleetMonitor.render(state.monitor, state.monitorFilters, esc, svgBarList, aiBrandIcon,
    state.monitorFilters.mode === 'sessions' ? '' : historyControls('monitor', state.monitorFilters.period, state.monitorFilters, []));
  const exportMonitor = (kind) => window.FleetMonitor.exportData(state.monitor, state.monitorFilters, kind);

  function renderSleeplessHistory(items, legacyRunning) {
    return `
      <div class="ccs-card-head">
        <div class="ccs-card-title">防休眠历史记录（${items.length} 条）</div>
        ${legacyRunning ? '<span class="chip outline">旧 Sleepless 正在运行</span>' : ''}
      </div>
      ${state.sleepHistoryFailed ? '<p class="muted-sm sleep-history-empty">读取失败，切换时段可重试。</p>' : !state.sleepHistory ? '<p class="muted-sm sleep-history-empty">正在读取历史…</p>' : items.length ? `<div class="row-list sleep-history-list">${items.map((item) => `
        <div class="row-item">
          <div>
            <div style="font-weight:500">${esc(item.mode)} <span class="chip">${esc(item.end_reason)}</span></div>
            <div class="muted-sm mono">${esc((item.started_at || '').replace('T', ' '))} · ${fmtDur(item.duration_sec)}</div>
          </div>
          <span class="chip outline">${item.source === 'menubar' ? '菜单栏' : '网页'}</span>
        </div>`).join('')}</div>`
        : '<p class="muted-sm sleep-history-empty">所选时段暂无记录。</p>'}
    `;
  }

  function renderFleet() {
    const ov = state.overview || {};
    const bHw = (ov.book && ov.book.hardware) || {};
    const miniSample = ov.mini?.online ? ov.mini : ov.mini?.last_known;
    const mHw = miniSample?.hardware || {};
    const tr = ov.traffic || {};
    const bTr = tr.book || {};
    const mTr = tr.mini || {};
    const cTr = tr.combined || {};
    const mobiles = ov.mobiles || [];
    const stg = ov.storage || {};
    const lock = ov.iphone_lock || {};
    const fanBook = state.fanState?.book || null;
    const fanMini = state.fanState?.mini || null;

    const bHist = bTr.history || [];
    const mHist = mTr.history || [];
    const nh = state.networkHub || {};
    const ts = nh.tailscale || {};
    const tsPeers = ts.peers || [];
    const bWifi = nh.book_wifi || {};
    const mWifi = nh.mini_wifi || {};
    const linksMatrix = nh.links_matrix || [];
    const tsBarItems = tsPeers.map((p) => ({
      label: `${p.hostname} (${p.ip}) · ${p.conn_mode}`,
      glyph: /android|ios/i.test(p.os) ? 'smartphone' : 'monitor',
      value: Number(p.tx_gb || 0) + Number(p.rx_gb || 0),
      display: `↑${p.tx_gb}GB / ↓${p.rx_gb}GB`,
    }));
    const bookScanList = state.wifiScanBook || [];
    const miniScanList = state.wifiScanMini || [];
    const parseRssi = (net) => {
      if (Number.isFinite(net?.rssi_dbm)) return Number(net.rssi_dbm);
      const m = String(net?.signal || '').match(/(-\d+)/);
      return m ? Number(m[1]) : null;
    };
    const wifiBarsCount = (rssi, isSaved) => {
      if (!Number.isFinite(rssi)) return isSaved ? 3 : 2;
      if (rssi >= -55) return 4;
      if (rssi >= -67) return 3;
      if (rssi >= -78) return 2;
      return 1;
    };
    const wifiBarsHtml = (count) => `<span class="wifi-bars" aria-hidden="true">${[1, 2, 3, 4].map((i) => `<i class="${i <= count ? 'on' : ''}"></i>`).join('')}</span>`;

    const renderMacWifiCard = (host, panel, scanList, isLoading) => {
      const isBook = host === 'book';
      const switching = state.wifiBusyHosts.has(host);
      const wifiStatus = state.wifiStatus[host];
      const curSsid = (panel.ssid || '').trim();
      const hasCurrent = Boolean(curSsid) && (isBook ? panel.power_on !== false : panel.connected !== false);
      const savedList = Array.isArray(panel.saved_networks) ? panel.saved_networks : [];
      const savedSet = new Set(savedList);
      const bySsid = new Map();
      for (const n of scanList) {
        const ssid = String(n?.ssid || '').trim();
        if (!ssid || ssid === '<redacted>') continue;
        if (hasCurrent && (n.current || ssid === curSsid)) continue;
        const prev = bySsid.get(ssid);
        const item = {
          ssid,
          rssi: parseRssi(n),
          signal: n.signal || '',
          channel: n.channel ? String(n.channel) : '',
          saved: Boolean(n.saved || savedSet.has(ssid)),
        };
        if (!prev || (item.rssi ?? -999) > (prev.rssi ?? -999)) bySsid.set(ssid, item);
      }
      for (const s of savedList) {
        const ssid = String(s || '').trim();
        if (!ssid || (hasCurrent && ssid === curSsid) || bySsid.has(ssid)) continue;
        bySsid.set(ssid, { ssid, rssi: null, signal: '已知网络', channel: '', saved: true });
      }
      const allRows = Array.from(bySsid.values());
      const knownRows = allRows.filter((x) => x.saved);
      const nearbyRows = allRows.filter((x) => !x.saved).sort((a, b) => (b.rssi ?? -999) - (a.rssi ?? -999));
      const pwdTarget = state.wifiPwdTarget && state.wifiPwdTarget.host === host ? state.wifiPwdTarget.ssid : '';
      const otherOpen = Boolean(state.wifiOtherOpen?.[host]);

      const renderNetRow = (item) => {
        const bars = wifiBarsCount(item.rssi, item.saved);
        const subParts = [];
        if (item.saved) subParts.push('已知网络');
        if (Number.isFinite(item.rssi)) subParts.push(`${item.rssi} dBm`);
        else if (item.signal && item.signal !== '已知网络') subParts.push(item.signal);
        if (item.channel) subParts.push(`信道 ${item.channel}`);
        const isSel = pwdTarget === item.ssid;
        return `
          <button type="button" class="mac-wifi-row ${isSel ? 'selected' : ''}" data-wifi-write data-wifi-pick="${host}" ${switching ? 'disabled' : ''} data-ssid="${esc(item.ssid)}" data-saved="${item.saved ? '1' : '0'}">
            <span class="mac-wifi-row-left">
              <span class="mac-wifi-badge"><i data-lucide="wifi"></i></span>
              <span class="mac-wifi-ssid-wrap">
                <div class="mac-wifi-ssid">${esc(item.ssid)}</div>
                ${subParts.length ? `<div class="mac-wifi-sub">${esc(subParts.join(' · '))}</div>` : ''}
              </span>
            </span>
            <span class="mac-wifi-right">
              <i data-lucide="lock" class="mac-wifi-lock"></i>
              ${wifiBarsHtml(bars)}
            </span>
          </button>
          ${isSel ? `
            <form class="mac-wifi-pwd-box" onsubmit="return false" data-wifi-pwd-form="${host}">
              <input class="input" type="password" autocomplete="off" id="inp-wifi-pwd-${host}" placeholder="输入「${esc(item.ssid)}」密码" style="flex:1;min-width:140px" />
              <button type="button" class="btn sm primary" data-wifi-write data-wifi-connect="${host}" ${switching ? 'disabled' : ''} data-ssid="${esc(item.ssid)}">${isBook ? '连接' : '安全切网'}</button>
              <button type="button" class="btn sm" data-wifi-pwd-cancel="${host}">取消</button>
            </form>
          ` : ''}
        `;
      };

      const curBars = wifiBarsCount(parseRssi(panel), true);
      const curMeta = [
        hasCurrent ? '已连接' : '未连接',
        Number.isFinite(panel.rssi_dbm) ? `${panel.rssi_dbm} dBm` : '',
        panel.tx_rate_mbps ? `${panel.tx_rate_mbps} Mbps` : '',
      ].filter(Boolean).join(' · ');

      return `
        <div class="ccs-card mac-wifi-card" data-wifi-card="${host}">
          <div class="mac-wifi-head">
            <div class="mac-wifi-title">
              <img src="/assets/icons/${isBook ? 'macbook' : 'macmini'}.png" style="width:18px;height:18px" alt="" />
              <div>
                <div>${isBook ? 'MacBook Wi-Fi' : 'Mac mini 远程 Wi-Fi'}</div>
                <div class="mac-wifi-meta mono">${esc(panel.iface || (isBook ? 'en0' : 'en1'))} · ${esc(panel.ip || (isBook ? '未分配 IP' : '192.0.2.11'))}</div>
              </div>
            </div>
            <div class="mac-wifi-head-actions">
              <button type="button" class="btn sm" id="${isBook ? 'btn-scan-wifi-book' : 'btn-scan-wifi-mini'}">${isLoading ? '扫描中…' : '扫描附近'}</button>
              ${isBook
                ? `<button type="button" class="switch ${panel.power_on ? 'on' : ''}" data-wifi-write ${switching ? 'disabled' : ''} id="sw-book-wifi-pwr" title="本机 Wi-Fi 电源开关"></button>`
                : `<span class="chip ${panel.ok ? 'success' : 'warning'}">${panel.ok ? '远程在线' : '离线'}</span>`}
            </div>
          </div>
          <p class="wifi-result" id="wifi-result-${host}" role="status" data-state="${esc(wifiStatus?.status || '')}">${esc(wifiStatus?.text || '')}</p>
          <div class="mac-wifi-sec-label">当前网络</div>
          <div class="mac-wifi-row current">
            <span class="mac-wifi-row-left">
              <span class="mac-wifi-badge ${hasCurrent ? 'active' : ''}"><i data-lucide="wifi"></i></span>
              <span class="mac-wifi-ssid-wrap">
                <div class="mac-wifi-ssid">${esc(curSsid || (isBook && !panel.power_on ? 'Wi-Fi 已关闭' : '未连接网络'))}</div>
                <div class="mac-wifi-sub">${esc(curMeta)}</div>
              </span>
            </span>
            <span class="mac-wifi-right">
              ${isBook && panel.ssid_redacted ? '<button type="button" class="btn sm" data-open-mac-pane="privacy">显示名称</button>' : ''}
              ${hasCurrent ? '<span class="chip success">已连接</span>' : ''}
              ${hasCurrent ? wifiBarsHtml(curBars) : ''}
            </span>
          </div>
          <div class="mac-wifi-list">
            ${knownRows.length ? `<div class="mac-wifi-sec-label">已知网络（${knownRows.length} · 点击直接切换）</div>${knownRows.map(renderNetRow).join('')}` : ''}
            ${nearbyRows.length ? `<div class="mac-wifi-sec-label">其他网络（${nearbyRows.length}）</div>${nearbyRows.map(renderNetRow).join('')}` : ''}
            ${!knownRows.length && !nearbyRows.length ? `<div class="muted-sm" style="padding:10px 6px">${isLoading ? '正在扫描周围 Wi-Fi…' : '暂未发现周围 Wi-Fi，可点击右上角「扫描附近」刷新'}</div>` : ''}
          </div>
          <div class="mac-wifi-foot">
            <span>${isBook ? '点击已知网络即可直接切换' : '切网后复核连接；可识别原网络时支持失联回滚'}</span>
            <button type="button" class="btn sm" data-wifi-other-toggle="${host}">${otherOpen ? '收起手动输入' : '其他网络…'}</button>
          </div>
          ${otherOpen ? `
            <form class="mac-wifi-pwd-box" onsubmit="return false">
              <input class="input" id="${isBook ? 'sel-book-wifi' : 'inp-mini-wifi'}" placeholder="输入隐藏或指定 Wi-Fi 名称" style="flex:1;min-width:130px" />
              <input class="input" id="${isBook ? 'pwd-book-wifi' : 'pwd-mini-wifi'}" type="password" autocomplete="off" placeholder="密码（无密码可留空）" style="width:140px" />
              <button type="button" class="btn sm primary" data-wifi-write ${switching ? 'disabled' : ''} id="${isBook ? 'btn-switch-book-wifi' : 'btn-switch-mini-wifi'}">${isBook ? '连接' : '安全切网'}</button>
            </form>
          ` : ''}
        </div>
      `;
    };

    const sub = state.fleetSubView === 'wifi' ? 'hardware' : (state.fleetSubView || 'hardware');
    const linksOk = linksMatrix.filter((x) => x.status === 'ok').length;
    const linksTotal = linksMatrix.length || 6;
    const miniOnline = ov.mini?.online === true;
    const fmtMb = (mb) => {
      const v = Number(mb || 0);
      return v >= 1024 ? `${(v / 1024).toFixed(1)} GB` : `${Math.round(v)} MB`;
    };
    const sensorTag = (s) => ({ ifan_last_observation: 'iFan', apple_smc: 'SMC', read_failed: '读取失败', collector_unavailable: '未采集' }[s] || '');
    const routeShort = { thunderbolt: '雷雳直连', tailscale: 'TS 探针', thunderbolt_ssh: '雷雳 SSH', tailscale_ssh: 'TS SSH' };
    const bMetric = (state.fleetChartMetric && state.fleetChartMetric.book) || 'cpu';
    const mMetric = (state.fleetChartMetric && state.fleetChartMetric.mini) || 'cpu';
    const bPeriod = (state.fleetChartPeriod && state.fleetChartPeriod.book) || 'live';
    const mPeriod = (state.fleetChartPeriod && state.fleetChartPeriod.mini) || 'live';
    const telemetryTabs = [['cpu', 'CPU'], ['temp', '温度'], ['fan', '风扇'], ['net', '网速']];
    const periodTabs = [['live', '实时'], ['24h', '24h'], ['7d', '7天'], ['30d', '30天'], ['90d', '90天'], ['1y', '1年']];
    const readoutFor = (metric, hw, trInfo, host) => {
      if (metric === 'net') return `<span class="mono" data-live-rate="${host}">↓${trInfo.rx_kbps ?? '--'} / ↑${trInfo.tx_kbps ?? '--'} KB/s</span> · 今日 ↓${fmtMb(trInfo.today_rx_mb)} / ↑${fmtMb(trInfo.today_tx_mb)}`;
      if (metric === 'temp') return `最新 <strong class="mono">${Number.isFinite(hw.temperature_c) ? `${hw.temperature_c} °C` : '未采集'}</strong>`;
      if (metric === 'fan') {
        const fPct = fanRpmToPct(hw.fan_rpm, host, state.fanState?.[host]);
        return `当前 <strong class="mono" title="${Number.isFinite(hw.fan_rpm) ? `${hw.fan_rpm} RPM` : ''}">${fPct != null ? `${fPct}%` : '未采集'}</strong>`;
      }
      return `当前 <strong class="mono">${hw.cpu_pct ?? '--'}%</strong>`;
    };
    const fleetSubItems = [
      ['hardware', '硬件与风扇'],
      ['network', '组网与流量'],
      ['sleep', '防休眠'],
    ];

    return `
      ${pageHeader(
        'wifi',
        '网络与设备',
        `Tailscale 累计 ${ts.total_gb ?? '--'} GB · 双机今日流量 ${cTr.today_total_gb ?? '--'} GB`,
        `
          <button class="btn sm" id="btn-net-ping"><i data-lucide="activity"></i>延迟测速</button>
          <button class="btn sm" id="btn-mole-scan"><i data-lucide="hard-drive"></i>空间体检</button>
        `
      )}
      <div class="ccs-body bnt-page">
        ${state.networkReadFailed ? `<p class="muted-sm" role="status">网络状态读取失败${state.networkHub ? '，以下保留上次读数' : ''}。</p>` : ''}

        <div class="bnt-kpi-strip">
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>MacBook Pro · 处理器负载</span><span class="bnt-dot ok"></span></div>
            <div class="bnt-kpi-val mono" data-live-hardware="book-cpu">${bHw.cpu_pct ?? '--'}%</div>
            <div class="bnt-kpi-sub">内存 ${bHw.memory_pct ?? '--'}% · 盘余 ${stg.book_disk_free_gb ?? '--'} GB</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>Mac mini 24h · 处理器负载</span><span class="bnt-dot ${miniOnline ? 'ok' : ov.mini?.online === false ? 'err' : 'warn'}"></span></div>
            <div class="bnt-kpi-val mono" data-live-hardware="mini-cpu">${mHw.cpu_pct ?? '--'}%</div>
            <div class="bnt-kpi-sub">${esc(monitorRoute(miniSample?.probe_transport))} ${miniSample?.probe_latency_ms ?? '—'} ms · 盘余 ${mHw.disk_free_gb ?? '--'} GB</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>双机实时下行网速</span><span class="bnt-tag">${bWifi.thunderbolt_up ? '雷雳已连' : '无线/隧道'}</span></div>
            <div class="bnt-kpi-val mono" data-live-kpi="combined-rx">↓${Number.isFinite(cTr.rx_kbps) ? Math.round(cTr.rx_kbps) : '--'} KB/s</div>
            <div class="bnt-kpi-sub"><span data-live-rate="combined">实时 ↓${cTr.rx_kbps ?? '--'} / ↑${cTr.tx_kbps ?? '--'} KB/s</span> · 今日 ${cTr.today_total_gb ?? 0} GB</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>Tailscale 累计加密流量</span><span class="bnt-dot ${ts.ok ? 'ok' : 'warn'}"></span></div>
            <div class="bnt-kpi-val mono">${ts.total_gb ?? 0} GB</div>
            <div class="bnt-kpi-sub">↑${ts.total_tx_gb ?? 0}G / ↓${ts.total_rx_gb ?? 0}G · ${linksOk}/${linksTotal} 链路通</div>
          </div>
        </div>

        <div class="bnt-subbar">
          <div class="segmented" role="tablist" aria-label="网络与设备视图">
            ${fleetSubItems.map(([k, label]) => `<button type="button" class="seg-btn ${sub === k ? 'active' : ''}" data-fleet-sub="${k}">${label}</button>`).join('')}
          </div>
          <div class="bnt-subbar-right">
            <span class="chip ${bWifi.shadowrocket_1082 ? 'success' : ''}">${bWifi.shadowrocket_1082 ? '代理 1082 在线' : '直连模式'}</span>
            <button class="btn sm" id="btn-toggle-iphone-lock">${lock.locked ? '释放 iPhone 锁' : '锁定 iPhone 调试'}</button>
          </div>
        </div>

        ${sub === 'hardware' ? `
          ${renderUnifiedFanPanel(fanBook, fanMini, bHw, mHw)}
          <div id="tv-fleet-telemetry" class="bnt-card tv-card" style="margin-bottom:14px"></div>
          <div class="bnt-grid-2">
            <div class="bnt-card">
              <div class="bnt-card-head">
                <div class="bnt-card-title">
                  <img class="bnt-ico" src="/assets/icons/macbook.png" alt="" />
                  <span>MacBook Pro 主力机</span>
                  <span class="chip direct">192.0.2.12</span>
                </div>
                <button class="btn sm" data-open-device="book">进程与日志</button>
              </div>
              <div class="bnt-stat-grid">
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>处理器</span><span>实时负载</span></div>
                  <div class="bnt-stat-val mono" data-live-hardware="book-cpu">${bHw.cpu_pct ?? '--'}%</div>
                  <div class="bar-track"><div class="bar-fill" data-live-hardware-bar="book-cpu" style="width:${bHw.cpu_pct || 0}%"></div></div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>内存</span><span class="mono">${bHw.memory_used_gb ?? '--'}/${bHw.memory_total_gb ?? '--'}G</span></div>
                  <div class="bnt-stat-val mono" data-live-hardware="book-mem">${bHw.memory_pct ?? '--'}%</div>
                  <div class="bar-track"><div class="bar-fill ok" data-live-hardware-bar="book-mem" style="width:${bHw.memory_pct || 0}%"></div></div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>温度 / 风扇</span></div>
                  <div class="bnt-stat-val mono" style="font-size:12.5px" data-live-sensors="book" title="${Number.isFinite(bHw.fan_rpm) ? `${bHw.fan_rpm} RPM` : ''}">${Number.isFinite(bHw.temperature_c) ? `${bHw.temperature_c}°C` : '--'} · ${Number.isFinite(bHw.fan_rpm) ? `${fanRpmToPct(bHw.fan_rpm, 'book', fanBook)}%` : '--'}</div>
                  <div class="bnt-stat-sub">来源 · ${esc(sensorTag(bHw.sensor_state) || 'SMC')}</div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>GPU / 交换</span></div>
                  <div class="bnt-stat-val mono">${Number.isFinite(bHw.gpu_pct) ? `${bHw.gpu_pct}%` : '--'} · ${Number.isFinite(bHw.swap_used_gb) ? `${bHw.swap_used_gb}G` : '--'}</div>
                  <div class="bnt-stat-sub">图形负载与 Swap</div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>热压力 / 功耗</span></div>
                  <div class="bnt-stat-val mono">${esc(thermalZh(bHw.thermal_state))} · ${Number.isFinite(bHw.power_w) ? `${bHw.power_w} W` : '--'}</div>
                  <div class="bnt-stat-sub">实时整机功耗</div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>盘余 / 电池</span></div>
                  <div class="bnt-stat-val mono">${stg.book_disk_free_gb ?? '--'} GB</div>
                  <div class="bnt-stat-sub">电量 <span id="fleet-battery-level">--%</span></div>
                </div>
              </div>
              <div class="bnt-telemetry-box">
                <div class="bnt-telemetry-head">
                  <div class="bnt-pill-tabs" role="tablist">
                    ${telemetryTabs.map(([k, lbl]) => `<button type="button" class="bnt-pill-btn ${bMetric === k ? 'active' : ''}" data-hw-metric="book:${k}">${lbl}</button>`).join('')}
                  </div>
                  <div class="bnt-pill-tabs" role="tablist" aria-label="MacBook 历史周期">
                    ${periodTabs.map(([k, lbl]) => `<button type="button" class="bnt-pill-btn ${bPeriod === k ? 'active' : ''}" data-hw-period="book:${k}">${lbl}</button>`).join('')}
                  </div>
                </div>
                <div class="bnt-telemetry-sub">
                  <span class="bnt-telemetry-live" data-hw-readout="book">${readoutFor(bMetric, bHw, bTr, 'book')}</span>
                  <span class="bnt-telemetry-stats mono" data-hw-stats="book">移动光标查看各时点精确数值</span>
                </div>
                <div id="ec-fleet-book-telemetry" class="bnt-echart" style="height:178px"></div>
              </div>
              <div class="bnt-card-foot">
                <span>采样 <span class="mono" data-live-hardware-time="book">${esc(bHw.sampled_at || '—')}</span></span>
                <span>传感器 <span class="mono" data-live-sensor-time="book">${esc((bHw.sensor_sampled_at || '—') + (sensorTag(bHw.sensor_state) ? ` · ${sensorTag(bHw.sensor_state)}` : ''))}</span></span>
              </div>
            </div>

            <div class="bnt-card">
              <div class="bnt-card-head">
                <div class="bnt-card-title">
                  <img class="bnt-ico" src="/assets/icons/macmini.png" alt="" />
                  <span>Mac mini 24h 中枢</span>
                  <span class="chip route">192.0.2.11</span>
                </div>
                <button class="btn sm" data-open-device="mini">进程与日志</button>
              </div>
              <div class="bnt-stat-grid">
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>处理器</span><span>实时负载</span></div>
                  <div class="bnt-stat-val mono" data-live-hardware="mini-cpu">${mHw.cpu_pct ?? '--'}%</div>
                  <div class="bar-track"><div class="bar-fill" data-live-hardware-bar="mini-cpu" style="width:${mHw.cpu_pct || 0}%"></div></div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>内存</span><span class="mono">${mHw.memory_used_gb ?? '--'}/${mHw.memory_total_gb ?? '--'}G</span></div>
                  <div class="bnt-stat-val mono" data-live-hardware="mini-mem">${mHw.memory_pct ?? '--'}%</div>
                  <div class="bar-track"><div class="bar-fill ok" data-live-hardware-bar="mini-mem" style="width:${mHw.memory_pct || 0}%"></div></div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>温度 / 风扇</span></div>
                  <div class="bnt-stat-val mono" style="font-size:12.5px" data-live-sensors="mini" title="${Number.isFinite(mHw.fan_rpm) ? `${mHw.fan_rpm} RPM` : ''}">${Number.isFinite(mHw.temperature_c) ? `${mHw.temperature_c}°C` : '--'} · ${Number.isFinite(mHw.fan_rpm) ? `${fanRpmToPct(mHw.fan_rpm, 'mini', fanMini)}%` : '--'}</div>
                  <div class="bnt-stat-sub">来源 · ${esc(sensorTag(mHw.sensor_state) || 'SMC')}</div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>GPU / 交换</span></div>
                  <div class="bnt-stat-val mono">${Number.isFinite(mHw.gpu_pct) ? `${mHw.gpu_pct}%` : '--'} · ${Number.isFinite(mHw.swap_used_gb) ? `${mHw.swap_used_gb}G` : '--'}</div>
                  <div class="bnt-stat-sub">图形负载与 Swap</div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>热压力 / 功耗</span></div>
                  <div class="bnt-stat-val mono">${esc(thermalZh(mHw.thermal_state))} · ${Number.isFinite(mHw.power_w) ? `${mHw.power_w} W` : '未采集'}</div>
                  <div class="bnt-stat-sub">持续 24h 运行中枢</div>
                </div>
                <div class="bnt-stat-tile">
                  <div class="bnt-stat-label"><span>盘余 / 延迟</span></div>
                  <div class="bnt-stat-val mono">${mHw.disk_free_gb ?? '--'} GB</div>
                  <div class="bnt-stat-sub">${esc(monitorRoute(miniSample?.probe_transport))} ${miniSample?.probe_latency_ms ?? '—'} ms</div>
                </div>
              </div>
              <div class="bnt-telemetry-box">
                <div class="bnt-telemetry-head">
                  <div class="bnt-pill-tabs" role="tablist">
                    ${telemetryTabs.map(([k, lbl]) => `<button type="button" class="bnt-pill-btn ${mMetric === k ? 'active' : ''}" data-hw-metric="mini:${k}">${lbl}</button>`).join('')}
                  </div>
                  <div class="bnt-pill-tabs" role="tablist" aria-label="Mac mini 历史周期">
                    ${periodTabs.map(([k, lbl]) => `<button type="button" class="bnt-pill-btn ${mPeriod === k ? 'active' : ''}" data-hw-period="mini:${k}">${lbl}</button>`).join('')}
                  </div>
                </div>
                <div class="bnt-telemetry-sub">
                  <span class="bnt-telemetry-live" data-hw-readout="mini">${readoutFor(mMetric, mHw, mTr, 'mini')}</span>
                  <span class="bnt-telemetry-stats mono" data-hw-stats="mini">移动光标查看各时点精确数值</span>
                </div>
                <div id="ec-fleet-mini-telemetry" class="bnt-echart" style="height:178px"></div>
              </div>
              ${Object.keys(nh.transport || {}).length ? `
                <div class="bnt-link-grid">
                  ${Object.entries(nh.transport || {}).map(([route, sample]) => `
                    <div class="bnt-link-pill">
                      <div class="bnt-link-pill-top"><span class="bnt-dot ${sample.ok ? 'ok' : 'warn'}"></span><span>${esc(routeShort[route] || monitorRoute(route))}</span></div>
                      <div class="bnt-link-pill-ms mono">${sample.ok ? `${sample.latency_ms} ms` : '待恢复'}</div>
                    </div>
                  `).join('')}
                </div>
              ` : ''}
              <div class="bnt-card-foot">
                <span>采样 <span class="mono" data-live-hardware-time="mini">${esc(mHw.sampled_at || '—')}${miniSample && !ov.mini?.online ? ' · 最后可用' : ''}</span></span>
                <span>传感器 <span class="mono" data-live-sensor-time="mini">${esc((mHw.sensor_sampled_at || '—') + (sensorTag(mHw.sensor_state) ? ` · ${sensorTag(mHw.sensor_state)}` : ''))}</span></span>
              </div>
            </div>
          </div>
        ` : ''}

        ${sub === 'network' ? `
          <div class="bnt-card">
            <div class="bnt-card-head">
              <div class="bnt-card-title"><i data-lucide="network" style="width:15px;height:15px"></i>组网与加密隧道拓扑</div>
              <span class="muted-sm">单中枢汇聚 · 仅活跃链路流动</span>
            </div>
            <div id="ec-fleet-topology"></div>
          </div>
          <div class="bnt-grid-2">
            <div class="bnt-card">
              <div class="bnt-card-head">
                <div class="bnt-card-title"><img class="bnt-ico" src="/assets/icons/tailscale.png" alt="" />Tailscale 各节点累计传输量</div>
                <span class="chip ${ts.ok ? 'success' : 'warning'}">${ts.ok ? '在线' : '检测中'}</span>
              </div>
              <div id="ec-fleet-ts-peers" class="bnt-echart" style="height:210px"></div>
              <div class="row-list" style="margin-top:8px">
                ${tsPeers.map((p) => `
                  <div class="row-item">
                    <div><div style="font-weight:500"><span class="dot ${p.online ? 'ok' : 'muted'}"></span> ${esc(p.hostname)} <span class="mono muted-sm">${esc(p.ip)}</span></div><div class="muted-sm">${esc(p.os)} · ${esc(p.conn_mode)}</div></div>
                    <span class="mono muted-sm">↑${p.tx_gb}G / ↓${p.rx_gb}G</span>
                  </div>
                `).join('')}
              </div>
            </div>
            <div class="bnt-stack">
              ${renderTransferHistory()}
              <div class="bnt-card">
                <div class="bnt-card-head"><div class="bnt-card-title">链路连通矩阵</div><span class="mono muted-sm">${linksOk}/${linksTotal}</span></div>
                <div class="row-list">
                  ${linksMatrix.map((lk) => `
                    <div class="row-item">
                      <div><div style="font-weight:500"><span class="dot ${lk.status === 'ok' ? 'ok' : lk.status === 'warn' ? 'warn' : 'muted'}"></span> ${esc(lk.name)}</div><div class="muted-sm">${esc(lk.detail)}</div></div>
                      <span class="chip ${lk.status === 'ok' ? 'success' : lk.status === 'warn' ? 'warning' : ''}">${esc(lk.mode)}</span>
                    </div>
                  `).join('')}
                </div>
              </div>
            </div>
          </div>
        ` : ''}

        ${sub === 'sleep' ? `
          <div class="bnt-grid-2">
            <div class="bnt-card" id="sleep-settings">
              <div class="bnt-card-head">
                <div class="bnt-card-title"><i data-lucide="moon" style="width:15px;height:15px"></i>防休眠策略</div>
                <span id="sleep-control-status" role="status" class="chip">防休眠状态未确认</span>
              </div>
              <div class="row-list">
                <div class="row-item">
                  <div style="font-weight:500">防休眠会话</div>
                  <button class="sleep-switch" id="sw-sleep-session" aria-label="防休眠会话" aria-pressed="false" disabled></button>
                </div>
              </div>
              <div class="sleep-presets">
                ${[30, 60, 120, 240, 0]
                  .map((m) => `<button class="btn sm" data-sleep-preset="${m}" aria-pressed="false" disabled>${m === 0 ? '不限时' : m < 60 ? `${m} 分钟` : `${m / 60} 小时`}</button>`)
                  .join('')}
              </div>
              <div class="row-list">
                <div class="row-item">
                  <div><div style="font-weight:500">合盖防休眠</div><div class="muted-sm" id="sleep-lid-note"></div></div>
                  <button class="sleep-switch" id="sw-sleep-lid" aria-label="合盖防休眠" aria-pressed="false" disabled></button>
                </div>
                <div class="row-item">
                  <div><div style="font-weight:500">同时保持亮屏</div><div class="muted-sm">下次开启会话时生效</div></div>
                  <button class="sleep-switch" id="sw-sleep-display" aria-label="同时保持亮屏" aria-pressed="false" disabled></button>
                </div>
                <div class="row-item">
                  <div><div style="font-weight:500" id="sleep-floor-label">低电量自动关闭</div><div class="muted-sm">电池电量降至阈值时关闭</div></div>
                  <input type="range" min="10" max="60" step="5" value="20" id="rng-sleep-floor" aria-label="低电量自动关闭阈值" disabled />
                </div>
                <div class="row-item">
                  <div><div style="font-weight:500">低电量模式自动关闭</div><div class="muted-sm" id="sleep-usage"></div></div>
                  <button class="sleep-switch" id="sw-sleep-lowpwr" aria-label="低电量模式自动关闭" aria-pressed="false" disabled></button>
                </div>
              </div>
            </div>
            <div class="bnt-card">
              <div class="bnt-card-head"><div class="bnt-card-title">防休眠历史记录</div></div>
              ${historyControls('sleep', state.sleepHistoryRange.period, state.sleepHistoryRange, ['7d', '30d', '90d', '1y', 'custom'])}
              <div id="ec-fleet-sleep-hist" class="bnt-echart" style="height:175px;margin:8px 0 10px"></div>
              <div id="sleep-history"></div>
            </div>
          </div>
        ` : ''}
      </div>
    `;
  }

  // =========================================================================
  // TAB 3: MODEL GATEWAY — COMPLETE 1:1 CC SWITCH V7 CONTROL PLANE (6 VIEWS)
  // =========================================================================
  const AGENT_ICON_MAP = {
    enabled_codex: '/assets/icons/codex.png',
    enabled_claude: '/assets/icons/claude.png',
    enabled_hermes: '/assets/icons/hermes.png',
    enabled_workbuddy: '/assets/icons/workbuddy.png',
    enabled_gemini: '/assets/icons/gemini.png',
    enabled_dsh: '/assets/icons/deepseek.png',
    enabled_opencode: '/assets/icons/terminal.png',
    enabled_pi: '/assets/icons/terminal.png',
  };

  const benchmarkViews = [
    ['public', '模型榜'],
    ['agents', 'Agent 对比'],
    ['studio', '多维工作台'],
    ['work', '评测依据'],
    ['local', '本机实测'],
    ['routing', '智能容灾'],
    ['pricing', '单价与提示词'],
    ['watch', '追榜'],
  ];
  const handoffOutcomes = { fallback_ok: '备路接手成功', sticky_ok: '备路续接成功' };
  let savingDesktopScenario = '';
  let desktopScenarioRevision = 0;

  function servedModel(receipt) {
    if (receipt.served_model) return receipt.served_model;
    if (Object.hasOwn(handoffOutcomes, receipt.outcome)) {
      const last = receipt.attempts?.at(-1);
      return last?.returned_model || last?.model || last?.wire_model;
    }
  }

  function renderDesktopHandoffs(receipts, drill) {
    const latest = receipts.filter(r => r.entry === 'desktop' && !r.drill && !r.synthetic && Object.hasOwn(handoffOutcomes, r.outcome))
      .sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0))[0];
    const time = at => esc(at ? at.replace('T', ' ') : '时间未记录');
    const turns = Array.isArray(drill?.turns) ? drill.turns.length : drill?.turns;
    const handoff = (primary, served, effort) => `<strong>${esc(primary || '请求型号未记录')} → ${esc(served || '接手型号未记录')}</strong>
      <span class="muted-sm">${esc(effort || '强度未记录')}</span>`;
    return `<div class="grid-2 desktop-route-history">
      <div class="st-lad-node"><span class="st-lad-role">最近桌面交接</span>${latest
        ? `${handoff(latest.requested_model, servedModel(latest), latest.effort)}
          <span class="muted-sm">${handoffOutcomes[latest.outcome]} · ${time(latest.at)}</span>`
        : '<span class="muted-sm">暂无桌面成功交接回执</span>'}</div>
      <div class="st-lad-node"><span class="st-lad-role">最近演练</span>${drill
        ? `${handoff(drill.primary, drill.served_model, drill.effort)}<span class="muted-sm">${time(drill.at)}
          · ${Number.isInteger(turns) ? turns + ' 轮' : '轮数未记录'}
          · ${drill.same_thread == null ? '会话未核对' : drill.same_thread ? '同一会话' : '不同会话'}
          · ${drill.context_matched == null ? '上下文未核对' : drill.context_matched ? '上下文匹配' : '上下文不匹配'}</span>`
        : '<span class="muted-sm">暂无演练记录</span>'}</div>
    </div>`;
  }

  function desktopRouteModel(route) {
    const name = route.model || route.wire_model || '型号未记录';
    const icon = aiBrandIcon(name);
    return `<div class="st-lad-model">
      ${icon ? `<img class="st-brand-ico" src="${icon}" alt="">` : ''}
      <div><strong>${esc(name)}</strong>
        ${route.wire_model && route.wire_model !== name ? `<div class="mono muted-sm">${esc(route.wire_model)}</div>` : ''}
        <div class="muted-sm">${esc(route.provider || '供应商未记录')} · ${esc(route.effort || '强度未注明')}</div>
      </div></div>`;
  }

  function desktopRouteTarget(target, index) {
    const benchmark = esc(target.benchmark || '公开评测');
    const source = /^https?:\/\//i.test(target.source || '')
      ? `<a href="${esc(target.source)}" target="_blank" rel="noopener noreferrer">${benchmark}</a>` : benchmark;
    const pair = (primary, backup) => `${esc(primary ?? '—')} → ${esc(backup ?? '—')}`;
    return `<div class="st-lad-node is-l2">
      <span class="st-lad-role">备选 ${index + 1}</span>${desktopRouteModel(target)}
      <div class="st-lad-foot desktop-route-scores">
        <span>场景分 ${pair(target.source_scenario_score, target.scenario_score)}</span>
        <span>${source} · 公开分 ${pair(target.source_score, target.score)}</span>
      </div></div>`;
  }

  function renderDesktopRouteMatrix(desktop) {
    const scenarios = desktop?.scenarios || [];
    if (!scenarios.length) return '<div class="muted-sm">暂无桌面场景路由数据</div>';
    const filter = state.desktopRouteFilter;
    const scenario = scenarios.find(s => s.id === filter.scenario)
      || scenarios.find(s => s.id === desktop.default_scenario) || scenarios[0];
    const rows = scenario.rows || [];
    const modelCount = new Set(rows.map(row => row.model || row.wire_model).filter(Boolean)).size;
    const efforts = [...new Set(rows.map(row => row.effort || ''))];
    if (filter.effort !== '*' && !efforts.includes(filter.effort)) filter.effort = '*';
    const byEffort = rows.filter(row => filter.effort === '*' || (row.effort || '') === filter.effort);
    const hasMapping = row => Boolean(row.targets?.length);
    const mapped = byEffort.filter(hasMapping).length;
    const visible = byEffort.filter(row => filter.coverage === 'all' || hasMapping(row) === (filter.coverage === 'mapped'));
    const control = (key, label, choices, selected) => `<div class="ev-filter"><label for="desktop-route-${key}">${label}</label>
      <select class="select" id="desktop-route-${key}" data-desktop-filter="${key}">${choices.map(([value, text]) =>
        `<option value="${esc(value)}"${value === selected ? ' selected' : ''}>${esc(text)}</option>`).join('')}</select></div>`;
    return `<div class="st-matrix-head"><div class="st-matrix-tools">
      ${control('scenario', '场景', scenarios.map(s => [s.id, s.label || s.id]), scenario.id)}
      ${desktop.default_scenario && scenario.id !== desktop.default_scenario
        ? `<button type="button" class="btn sm" title="从当前聊天的下一次请求起生效" data-desktop-default="${esc(scenario.id)}"${savingDesktopScenario ? ' disabled' : ''}>
            ${savingDesktopScenario === scenario.id ? '保存中…' : '设为 Codex 默认场景'}</button>` : ''}
      ${control('effort', '推理强度', [['*', '全部强度'], ...efforts.map(e => [e, e || '强度未注明'])], filter.effort)}
      ${control('coverage', '路由状态', [['all', '全部'], ['mapped', '已映射'], ['gap', '缺口']], filter.coverage)}
      </div><span class="muted-sm" role="status">本场景 ${modelCount} 个模型 · 已映射 ${mapped} 条 · 缺口 ${byEffort.length - mapped} 条</span></div>
      <div class="st-ladders-list">${visible.map(row => `<div class="st-ladder-row desktop-route-row">
        <div class="st-lad-node is-l1"><span class="st-lad-role">请求模型${row.legacy_source === true ? ' · 旧聊天型号' : ''}</span>${desktopRouteModel(row)}</div>
        <span class="st-lad-arrow" aria-hidden="true">→</span>
        <div class="desktop-route-targets">${hasMapping(row) ? row.targets.map(desktopRouteTarget).join('')
          : `<div class="st-lad-node is-l3"><span class="st-lad-role">路由缺口</span><span class="muted-sm">${esc(row.reason || '暂无合格备选，原因未提供')}</span></div>`}
        </div></div>`).join('') || `<div class="muted-sm">${rows.length ? '当前筛选没有匹配的路由' : '本场景暂无路由明细'}</div>`}</div>`;
  }

  async function saveDesktopDefaultScenario({ target }) {
    const button = target.closest('button[data-desktop-default]');
    if (!button || savingDesktopScenario) return;
    const desktop = state.modelBenchmarks?.failover?.desktop;
    const scenario = desktop?.scenarios?.find(s => s.id === button.dataset.desktopDefault);
    if (!scenario || !desktop.default_scenario || scenario.id === desktop.default_scenario) return;

    savingDesktopScenario = scenario.id;
    button.disabled = true;
    button.textContent = '保存中…';
    try {
      const receipt = await confirmedPost('/api/actions/codex-failover-scenario', { scenario: scenario.id });
      if (!receipt) return;
      if (receipt.scenario !== scenario.id) {
        toast('保存回执未确认所选的默认场景', 'err');
        return;
      }
      const current = state.modelBenchmarks?.failover?.desktop;
      if (current) current.default_scenario = receipt.scenario;
      desktopScenarioRevision++;
      toast(`Codex 默认场景已设为「${scenario.label || scenario.id}」，从当前聊天的下一次请求起生效`);
    } finally {
      savingDesktopScenario = '';
      if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'routing') renderCurrentTab();
    }
  }

  const magpieNative = () => state.magpie?.engine === 'magpie';
  const addPriceButton = () => '<button type="button" class="btn sm primary" id="btn-price-add-toggle"' +
    (magpieNative() ? ' disabled title="Magpie 暂不提供单价写入"' : '') +
    '><i data-lucide="plus"></i>新增模型单价</button>';
  function renderGatewayErrorTrend(data) {
    const usage = data.usage || {};
    const date = data.usage_date || data.date || '';
    const today = date === data.date;
    const hours = Array.isArray(usage.hours) ? usage.hours : [];
    const valid = usage.available && hours.length === 24 && hours.every(n=>Number.isInteger(n) && n>=0)
      && hours.reduce((sum,n)=>sum+n,0)===usage.errors;
    const now = today && data.updated_at ? Number(data.updated_at.slice(11,13)) : 23;
    const height = Math.max(1,...(valid ? hours : []));
    const magpie = usage.sources?.some(s=>s.source==='magpie');
    const note = magpie ? 'MacBook · 每次请求按最后回执计数，含流式中断和取消' : '按本机日志统计';
    return `<section class="ccs-card gw-errors" aria-labelledby="gw-errors-title">
      <header><h2 id="gw-errors-title">${today?'今日错误趋势':'当日错误趋势'}</h2>
        ${date ? `<input type="date" class="input" data-benchmark-day aria-label="错误统计日期" value="${esc(date)}" max="${esc(data.date)}">` : ''}
      </header>
      ${valid ? `<div class="gw-errors-hours" role="list" aria-label="每小时错误数">${hours.map((count,hour)=>{
        const h=String(hour).padStart(2,'0');
        const later=hour>now;
        const text=h+' 时 · '+(later?'未到时间':count+' 次错误');
        return `<div class="gw-errors-hour${later?' is-later':''}" role="listitem" data-hour="${h}" data-count="${later?'':count}" title="${text}" aria-label="${text}">
          <span>${!later && count===height?fmtNum(count):''}</span><i class="${count?'raised':''}" style="--gw-height:${later?0:100*count/height}%"></i>
          <small>${hour%4===0||hour===23?h:''}</small></div>`;
      }).join('')}</div>
      <footer>${note}${usage.unconfirmed?' · '+fmtNum(usage.unconfirmed)+' 条待确认，未计入错误率':''}${usage.partial?' · 部分记录不可读':''} · 北京时间</footer>` :
      '<p class="muted-sm">当天没有可核对的完整趋势数据。</p>'}
    </section>`;
  }

  function renderModelBenchmarks() {
    const data = state.modelBenchmarks;
    const nav = (state.benchmarkView === 'pricing' && data?.ok && state.magpie?.ok ? addPriceButton() : '') +
      '<button class="btn" data-jump-tab="gw-usage">费用与用量监控</button>';
    const header = pageHeader('chart-no-axes-combined', '评测与容灾', '', nav);
    if (!data?.ok) return `${header}<div class="loading-state">${data ? '评测数据暂不可用' : '正在加载模型评测…'}</div>`;
    const activeView = state.benchmarkView;
    const views = benchmarkViews;
    const tabs = views.map(([key, title]) => `<button class="subtab ${activeView === key ? 'active' : ''}" data-benchmark-view="${key}" aria-pressed="${activeView === key}">${title}</button>`).join('');
    const top = `${header}<div class="ccs-body ev-shell"><nav class="ev-nav" aria-label="评测视图">${tabs}</nav>`;
    if (activeView === 'agents') return `${top}<div id="bench-agents"></div></div>`;
    if (activeView === 'studio') return `${top}<div id="personal-benchmark-studio"></div></div>`;
    if (activeView === 'public') return `${top}<div id="bench-board"></div><div id="work-benchmark-evidence"></div></div>`;
    if (activeView === 'work' || activeView === 'local') {
      return `${top}<div id="${activeView === 'local' ? 'model-evaluation' : 'work-benchmark-evidence'}"></div></div>`;
    }
    if (activeView === 'pricing') {
      const pricingHtml = renderGateway('pricing');
      const bodyOnly = pricingHtml.includes('<div class="ccs-body">') ? pricingHtml.split('<div class="ccs-body">').slice(1).join('<div class="ccs-body">') : pricingHtml;
      return `${top}<div class="ccs-pricing-embed">${bodyOnly}</div>`;
    }
    if (activeView === 'watch') {
      const bw = state.benchmarkWatch || {};
      const uw = state.upstreamWatch || {};
      const sb = state.syncBus || {};
      const labs = bw.labs || [];
      const pending = bw.pending_retry || [];
      const matched = bw.matched_recent || [];
      const sat = bw.saturation || {};
      const satList = sat.saturated || [];
      const appList = sat.approaching || [];
      const tiers = sb.tiers || [];
      return `${top}
        <div class="ccs-card" style="margin-bottom:14px">
          <div class="ccs-card-head">
            <div>
              <div class="ccs-card-title">模型与 Agent 榜单更新</div>
              <div class="muted-sm">${esc(bw.schedule_note || '每日 06:30 自动拉取权威榜单 + 10 大厂商追榜 + 饱和度重算')}</div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button type="button" class="btn sm" id="btn-run-bench-watch">扫描 10 大厂商动态</button>
              <button type="button" class="btn sm primary" id="btn-run-bench-full-refresh" ${state.benchmarkRefreshing?'disabled':''}>${state.benchmarkRefreshing?'正在更新榜单…':'刷新全部榜单'}</button>
            </div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">
            ${labs.map((l) => `<span class="chip route">${esc(l.label)}</span>`).join('')}
          </div>
          <div class="muted-sm">当前收录 <strong>${bw.known_benchmark_count ?? '—'}</strong> 个模型版本 · 采集于 ${esc(data.public?.observed_at || sat.observed_at || '—')} · 上次扫描 ${esc(bw.updated_at || '尚未扫描')}</div>
          ${bw.last_full_attempt_at && bw.last_full_refresh_steps?.some(step=>!step.ok) ? `<div class="muted-sm" role="status">${esc(bw.last_full_attempt_at)} 更新失败，仍显示上次核验的数据。</div>` : ''}
        </div>

        <div class="ccs-card" style="margin-bottom:14px">
          <div class="ccs-card-head">
            <div>
              <div class="ccs-card-title">Benchmark 能力上限（饱和）检测与前沿换榜</div>
              <div class="muted-sm">每个在榜版本只取该项最高分，比较前五名的分差。替代指标仅供参考，模型路由保持原有设置。</div>
            </div>
            <span class="chip ${satList.length ? 'warning' : 'success'}">近满分 ${satList.length} · 观察中 ${appList.length} · 充足 ${sat.healthy_count ?? 0}</span>
          </div>
          <div class="row-list">
            ${satList.concat(appList.slice(0, 3)).map((b) => `
              <div class="row-item">
                <div style="min-width:0">
                  <div><strong>${esc(b.name)}</strong> <span class="chip ${b.status === 'saturated' ? 'warning' : 'direct'}">${esc(b.status_label)}</span></div>
                  <div class="muted-sm">榜首 <strong>${b.top1}%</strong> · 前5均值 ${b.top5_avg}% · 头部极差仅 ${b.top5_spread}% → <strong>替补：${esc(b.replacement)}</strong>（${esc(b.reason)}）</div>
                </div>
              </div>
            `).join('') || '<div class="muted-sm" style="padding:10px 0">全部在用榜单区分度充足</div>'}
          </div>
        </div>

        <div class="grid-2" style="margin-bottom:14px">
          <div class="ccs-card">
            <div class="ccs-card-head"><div class="ccs-card-title">待出榜自动复查队列（${pending.length}）</div><span class="chip warning">隔 2 天重查</span></div>
            <div class="row-list">
              ${pending.length ? pending.map((p) => `<div class="row-item"><div><strong>${esc(p.display || p.model)}</strong><div class="muted-sm">${esc(p.lab_label || p.lab)} · 首次发现 ${esc(p.first_seen)} · 第 ${p.attempts || 1} 次检查</div></div><span class="chip mono">下次 ${esc(p.retry_after)}</span></div>`).join('') : '<div class="muted-sm" style="padding:12px 0">当前无待出榜模型</div>'}
            </div>
          </div>
          <div class="ccs-card">
            <div class="ccs-card-head"><div class="ccs-card-title">近期已匹配入榜型号（${matched.length}）</div><span class="chip success">已对齐</span></div>
            <div class="row-list">
              ${matched.length ? matched.map((m) => `<div class="row-item"><div><strong>${esc(m.display || m.model)}</strong><div class="muted-sm">${esc(m.lab_label || m.lab)}</div></div><span class="chip success mono">${esc(m.matched_at)}</span></div>`).join('') : '<div class="muted-sm" style="padding:12px 0">点击右上角立即扫描即可从近期早报匹配</div>'}
            </div>
          </div>
        </div>

        <div class="ccs-card" style="margin-bottom:14px">
          <div class="ccs-card-head">
            <div>
              <div class="ccs-card-title">Magpie & Magpie（喜鹊）上游追更与完全替代体检</div>
              <div class="muted-sm">每日 07:00 自动监测两个上游 GitHub 仓库的新版本/新特性并归档至 Obsidian，供你一键吸收进中控台</div>
            </div>
            <button type="button" class="btn sm primary" id="btn-run-upstream-watch">立即检查上游更新</button>
          </div>
          <div class="grid-2" style="margin-bottom:10px">
            ${(uw.repos || []).map((r) => `
              <div style="padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--bg-subtle)">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                  <strong>${esc(r.label)}</strong>
                  <span class="chip ${r.has_update ? 'warning' : 'success'}">${r.has_update ? '发现新版本' : '已对齐基线'}</span>
                </div>
                <div class="muted-sm mono" style="margin-top:4px">${esc(r.repo)} · 基线 ${esc(r.integrated_version)} → 最新 ${esc(r.latest_version)}</div>
                <div class="muted-sm" style="margin-top:4px">${esc(r.summary || r.role)}</div>
              </div>
            `).join('')}
          </div>
          <div class="row-list">
            ${(uw.parity || []).map((p) => `
              <div class="row-item">
                <div><strong>${esc(p.feature)}</strong> <span class="muted-sm">（来源：${esc(p.source)}）</span><div class="muted-sm">${esc(p.note)}</div></div>
                <span class="chip ${p.integrated ? 'success' : 'warning'}">${esc(p.status)}</span>
              </div>
            `).join('')}
          </div>
        </div>

        ${tiers.length ? `
          <div class="ccs-card">
            <div class="ccs-card-head"><div class="ccs-card-title">全系统实时更新 vs 定时更新机制总表</div><span class="muted-sm">透明标注每块数据的刷新方式</span></div>
            <div class="row-list">
              ${tiers.map((t) => `
                <div class="row-item">
                  <div><strong>${esc(t.name)}</strong><div class="muted-sm">${esc(t.desc)}</div></div>
                  <span class="chip ${t.mode === 'realtime' ? 'success' : t.mode === 'hybrid' ? 'route' : 'direct'}">${t.mode === 'realtime' ? '实时推送' : t.mode === 'hybrid' ? '变更实时 + 定时兜底' : (t.interval_sec >= 86400 ? '每日定时' : `每 ${t.interval_sec}s 定时`)}</span>
                </div>
              `).join('')}
            </div>
          </div>
        ` : ''}
      </div>`;
    }
    const usage = data.usage || {};
    const failover = data.failover || { receipts: [] };
    const desktop = failover.desktop;
    const defaultScenario = desktop?.scenarios?.find(s => s.id === desktop.default_scenario);
    const periodName = data.usage_date && data.usage_date !== data.date ? '当日' : '今日';
    const pct = usage.available && usage.requests ? `${(100 * usage.errors / usage.requests).toFixed(1)}%` : '—';
    const reasons = { authentication: '登录失效', quota: '额度或订阅受限', rate_limit: '调用限流',
      timeout: '请求超时', connection: '连接中断', delivery_unknown: '送达状态未确认', upstream: '上游错误', no_account: '上游无可用账号', model_mapping: '模型或推理参数不兼容',
      model_not_allowed: '此 Key 未获该型号权限', request_rejected: '请求被拒绝', client_or_stream_disconnected: '输出后断开' };
    const outcomes = { ...handoffOutcomes, stream_interrupted: '当前流已中断', model_mismatch: '实际返回型号不匹配',
      routes_cooling: '主备均在冷却，已复查主路',
      delivery_unknown: '送达状态未确认，已停止尝试', no_backup: '缺少合格备选', provider_stream_failed: '上游流式请求失败', backups_failed: '备选接手失败', request_rejected: '请求被拒绝' };
    const stat = (label, value) => `<div class="ccs-metric-cell"><div class="ccs-metric-label">${label}</div><div class="ccs-metric-val mono">${value}</div></div>`;
    const openDetails = id => $('#' + id)?.open ? ' open' : '';
    const ladders = data.studio?.failover_ladders || [];
    const usable = data.studio?.summary?.usable_count;
    const receipts = failover.receipts || [];
    const receiptBar = receipts.length ? `
      <details id="routing-receipts" class="st-receipts-bar"${openDetails('routing-receipts')}>
        <summary>最近容灾切换回执（${receipts.length}）</summary>
        <div class="st-receipts-list">
          ${receipts.map(r => {
            const served = servedModel(r);
            const attempts = (r.attempts || []).map(a => [a.model, a.status, reasons[a.reason] || a.reason].filter(Boolean).map(esc).join(' '));
            return `<div class="ccs-row-card"><div><strong>${esc(r.requested_model || '请求型号未记录')}${served ? ' → ' + esc(served) : ''} · ${esc(r.effort || '默认强度')}</strong>
              <div class="muted-sm">${r.drill || r.synthetic || r.entry === 'drill' ? '演练 · ' : r.entry === 'desktop' ? '桌面入口 · ' : ''}${esc(r.at?.slice(0, 19).replace('T', ' '))}
                · ${esc(outcomes[r.outcome] || r.outcome)}${attempts.length ? ' · ' + attempts.join(' → ') : ''}</div></div></div>`;
          }).join('')}
        </div>
      </details>` : '';
    return `${top}
      <div class="ccs-hero-strip" style="margin-bottom:14px">
        ${stat(periodName+'已确认请求', usage.available ? fmtNum(usage.requests) : '—')}
        ${stat('失败或取消', usage.available ? fmtNum(usage.errors) : '—')}
        ${stat(periodName+'错误率', pct)}
        ${stat('桌面路由场景', desktop?.scenarios ? fmtNum(desktop.scenarios.length) : '—')}
      </div>
      ${renderGatewayErrorTrend(data)}
      ${ladders.length ? `<details id="routing-reference" class="st-receipts-bar"${openDetails('routing-reference')}>
        <summary>查看评测推荐阶梯（${ladders.length} 个场景${usable == null ? '' : ' · ' + fmtNum(usable) + ' 个可用主力'}）</summary>
        <div id="routing-failover-ladders"></div></details>` : ''}
      <section class="ccs-card st-ladders-card desktop-routes" aria-labelledby="desktop-route-title">
        <div class="st-matrix-head"><h2 class="ccs-section-title" id="desktop-route-title"><i data-lucide="git-branch"></i>Codex 桌面实际路由</h2>
          <div class="st-matrix-tools"><span class="muted-sm">默认场景 · ${esc(defaultScenario?.label || desktop?.default_scenario || '未提供')}</span>
            <span class="chip ${desktop?.active === true ? 'success' : 'outline'}">${desktop?.active === true ? '桌面入口已接入' : desktop?.active === false ? '桌面入口待接入' : '桌面入口状态未知'}</span></div></div>
        ${desktop?.active === false ? '<div class="gw-standby">此桌面入口当前待命。下方是可选配置。<button type="button" class="btn sm" data-jump-tab="gw-verification">查看实际请求</button></div>' : ''}
        ${renderDesktopHandoffs(receipts, desktop?.drill)}
        ${receiptBar}
        <div id="desktop-route-matrix">${renderDesktopRouteMatrix(desktop)}</div>
      </section>
    </div>`;
  }

  function generationReceipt(row) {
    const explanations = { no_account: '上游无可用账号', model_not_allowed: '此 Key 未获该型号权限' };
    let result = '未确认指定型号回复';
    if (row.generated === true) result = '指定型号已回复';
    else if (row.error) result = Object.hasOwn(explanations, row.error) ? `${row.error}（${explanations[row.error]}）` : row.error;
    return [row.http && `HTTP ${row.http}`, result].filter(Boolean).join(' · ');
  }

  function renderWorkspaceRoutes() {
    const names = {
      codex: 'Codex', hermes: 'Hermes', claude: 'Claude Code', workbuddy: 'WorkBuddy',
      dsh: 'DeepSeek Harness', codebuddy: 'CodeBuddy', gemini: 'Gemini CLI',
      opencode: 'OpenCode', openclaw: 'OpenClaw', trae: 'TRAE', grok: 'Grok Bot',
      copilot: 'Copilot', pi: 'Pi Agent', cursor: 'Cursor',
    };
    const chip = r => {
      if (!r) return '';
      const [style, label] = {
        http_ok: ['success', 'HTTP 已返回'],
        failed: ['danger', '请求报错'],
        usage_recorded: ['route', '用量已入账'],
      }[r.status] || ['warning', '状态未证实'];
      return `<span class="chip ${style}">${label}</span>`;
    };
    const time = value => typeof value === 'string' && Number.isFinite(Date.parse(value)) ? value.slice(0, 19).replace('T', ' ') : '时间未知';
    const provider = r => r.provider || (r.provider_ref ? `线路 ${r.provider_ref}` : '未证实');
    const renderReceipt = r => `<li>
      <div class="wr-line"><time datetime="${esc(r.at || '')}">${esc(time(r.at))}</time>${chip(r)}</div>
      <div class="wr-line">
        <span>${r.status === 'failed' ? '尝试供应商' : '供应商'}：<strong>${esc(provider(r))}</strong></span>
        ${r.source === 'magpie' ? '<span>Magpie 回执</span>' : ''}
        ${r.http_status ? `<span>HTTP ${esc(r.http_status)}</span>` : ''}
      </div>
      ${r.requested_model ? `<div>请求模型：<strong>${esc(r.requested_model)}</strong></div>` : ''}
      <div>${r.source === 'hermes_usage' ? '用量模型' : r.status === 'failed' ? '尝试模型' : '网关记录模型'}：
        <strong>${esc(r.usage_model || r.gateway_model || '未证实')}</strong></div>
      ${r.source === 'magpie' && r.status === 'http_ok' ? `<div>上游响应模型：<strong>${esc(r.served_model || '未记录')}</strong></div>` : ''}
    </li>`;
    const renderSession = (row, device, stale) => {
      const key = [device, row.agent, row.session].join(':');
      const latest = row.receipts?.[0];
      const running = stale ? [] : (row.live_requests || []).filter(request => request.status === 'started');
      const recentState = row.live_requests?.[0];
      const receiptTime = Date.parse(latest?.at || '');
      const stateTime = Date.parse(recentState?.at || '');
      const stateNewer = recentState && (!Number.isFinite(receiptTime) || Number.isFinite(stateTime) && stateTime > receiptTime);
      const summary = stale && ((row.live_requests || []).some(request => request.status === 'started') || row.turn_lease) ? '旧快照 · 当前请求状态未知' : running.length ? `请求中 ${running.length} 项 · 上游结果待返回` : row.turn_lease && !stale ? '会话回合占用中 · 模型请求状态未确认' : stateNewer
        ? (recentState.status === 'completed' ? '请求已完成 · 查看回执' : recentState.status === 'failed' ? '最近请求失败' : '最近请求结果未知') : latest
        ? `${provider(latest)} · ${latest.served_model || latest.usage_model || latest.gateway_model || '模型未证实'}`
        : (row.observed_models || []).join('、') || row.selected_model || '没有模型回执';
      const noReceipt = row.status === 'configured' ? (row.selected_model ? '仅有会话配置' : '未观测') : '仅有本地用量';
      return `<details class="wr-session" data-wr-key="${esc(key)}" ${state.routeOpen.has(key) ? 'open' : ''}>
        <summary><span><strong>会话 ${esc(row.session.slice(0, 8))}</strong><small>${esc(summary)}</small></span>
          ${stale && ((row.live_requests || []).some(request => request.status === 'started') || row.turn_lease) ? '<span class="chip warning">状态未知</span>' : running.length ? `<span class="chip route">请求中 ${running.length}</span>` : row.turn_lease && !stale ? '<span class="chip route">回合占用</span>' : stateNewer ? `<span class="chip ${recentState.status === 'completed' ? 'success' : 'warning'}">${recentState.status === 'completed' ? '已完成' : recentState.status === 'failed' ? '请求失败' : '结果未知'}</span>` : latest ? chip(latest) : `<span class="chip direct">${noReceipt}</span>`}</summary>
        <div class="wr-session-body">
          <div>会话所选模型：<strong>${esc(row.selected_model || '未记录')}</strong></div>
          ${row.turn_lease ? `<div>${stale ? '上次记录的会话回合占用' : '会话回合占用始于'} ${esc(time(row.turn_lease.at))}；不代表正在调用模型。</div>` : ''}
          ${row.observed_models?.length ? `<div>本地观察到：<strong>${esc(row.observed_models.join('、'))}</strong></div>` : ''}
          ${row.live_requests?.length ? `<div>请求状态</div><ol>${row.live_requests.map(request => `<li><div class="wr-line"><time datetime="${esc(request.at || '')}">${esc(time(request.at))}</time><span class="chip route">${request.status === 'started' ? (stale ? '旧快照 · 当前状态未知' : (({ slot: '等待并发槽', rpm: '等待速率限制', upstream: '上游处理中', preflight: '准备请求或等待返回' })[request.phase] || '请求已发起')) : request.status === 'completed' ? '已返回' : request.status === 'failed' ? '请求失败' : '结果未知'}</span></div><div>线路：<strong>${esc(provider(request))}</strong></div><div>${stale ? '上次记录的路由模型' : '当前路由模型'}：<strong>${esc(request.gateway_model || '未确认')}</strong></div>${request.status === 'completed' ? `<div>返回模型：<strong>${esc(request.served_model || '未记录')}</strong></div>` : ''}</li>`).join('')}</ol>` : ''}
          ${latest ? `<ol>${row.receipts.map(renderReceipt).join('')}</ol>` : '<div>实际供应商：未观测</div>'}
        </div>
      </details>`;
    };
    return `<section class="workspace-routes" aria-label="工作区真实模型路由">
      <div class="ccs-section-head">
        <h2 class="ccs-section-title"><i data-lucide="route"></i>工作区真实模型路由</h2>
        <div class="wr-controls">
          <span class="muted-sm">最近 7 天 · 按会话显示已观测状态</span>
          <button type="button" class="btn sm" data-wr-refresh ${state.routesRefreshing ? 'disabled' : ''}><i data-lucide="refresh-cw"></i>刷新路由</button>
        </div>
      </div>
      <div class="wr-devices">${[['book', 'MacBook', 'laptop'], ['mini', 'Mac mini', 'monitor']].map(([device, name, icon]) => {
        const snap = state.monitor?.devices?.[device];
        const routes = snap?.workspace_routes;
        const valid = routes?.version === 1 && Array.isArray(routes.sessions);
        const sessions = valid ? routes.sessions : [];
        const sampledAt = typeof snap?.collected_at === 'string' ? Date.parse(snap.collected_at) : NaN;
        const sampleAge = Date.now() - sampledAt;
        const stale = Boolean(snap?.stale || state.routesFailed || (valid &&
          (!Number.isFinite(sampledAt) || sampleAge > 120000 || sampleAge < -30000)));
        let status = stale ? (valid ? '旧快照' : '暂不可读') : valid ? '快照可用' :
          snap?.collected_at ? '采集器未接入' : state.routesRequest || !state.monitor ? '读取中' : '暂未取得快照';
        const byAgent = new Map();
        sessions.forEach(row => {
          if (!byAgent.has(row.agent)) byAgent.set(row.agent, new Map());
          const byWorkspace = byAgent.get(row.agent);
          const workspace = row.workspace || '未记录工作区';
          if (!byWorkspace.has(workspace)) byWorkspace.set(workspace, []);
          byWorkspace.get(workspace).push(row);
        });
        const sourceLabels = { scanner: '本地扫描', gateway: '原网关账本', magpie: 'Magpie 账本', magpie_lifecycle: 'Magpie 请求状态', codex: 'Codex 会话库', hermes: 'Hermes 账本', hermes_turn_lease: 'Hermes 回合租约', hermes_lifecycle: 'Hermes 请求状态' };
        const unavailable = Object.entries(routes?.sources || {}).filter(([, s]) => s === 'unreadable').map(([k]) => sourceLabels[k] || k);
        return `<div class="wr-device" data-wr-device="${device}">
          <header><div><h3><i data-lucide="${icon}"></i>${name}</h3>
            ${snap?.collected_at ? `<small>采集于 ${esc(time(snap.collected_at))}</small>` : ''}</div>
            <span class="chip ${stale ? 'warning' : valid ? 'success' : 'direct'}">${status}</span></header>
          ${unavailable.length ? `<p class="wr-empty">${esc(unavailable.join('、'))}暂不可读</p>` : ''}
          ${valid && routes?.sources?.hermes_lifecycle === 'inactive' ? '<p class="wr-empty">Hermes 请求观察器未运行，历史回执仍可查看</p>' : ''}
          ${valid && routes?.sources?.hermes_lifecycle === 'missing' ? '<p class="wr-empty">Hermes 请求观察器尚未提供运行状态</p>' : ''}
          ${valid && routes?.sources?.magpie_lifecycle !== 'ok' ? `<p class="wr-empty">实时请求状态${routes?.sources?.magpie_lifecycle === 'missing' ? '未提供' : '暂不可读'}</p>` : ''}
          ${byAgent.size ? Array.from(byAgent, ([agent, groups]) => {
            const key = `${device}:${agent}`;
            const count = Array.from(groups.values()).reduce((n, rows) => n + rows.length, 0);
            return `<details class="wr-agent" data-wr-key="${esc(key)}" ${state.routeOpen.has(key) ? 'open' : ''}>
              <summary><strong>${esc(names[agent] || agent)}</strong><small>${groups.size} 个工作区 · ${count} 个会话</small></summary>
              ${Array.from(groups, ([workspace, rows]) => {
                const groupKey = `${key}:workspace:${workspace}`;
                const receipts = rows.filter(row => row.receipts?.length).length;
                return `<details class="wr-workspace" data-wr-key="${esc(groupKey)}" ${state.routeOpen.has(groupKey) ? 'open' : ''}>
                  <summary><strong>${esc(workspace)}</strong><small>${rows.length} 个会话 · ${receipts} 个有回执</small></summary>
                  ${rows.map(row => renderSession(row, device, stale)).join('')}
                </details>`;
              }).join('')}
            </details>`;
          }).join('') : `<p class="wr-empty">${valid ? '该范围内未观测到会话' : '暂无可归属到工作区的路由数据'}</p>`}
        </div>`;
      }).join('')}</div>
    </section>`;
  }

  function freshAiActivity(magpie) {
    const activity = magpie?.trace?.live_activity;
    const age = Date.now() - Date.parse(activity?.observed_at);
    return age >= -5000 && age <= 20000 ? activity : null;
  }

  function currentRouteActivity(magpie) {
    const activity = freshAiActivity(magpie);
    if (activity?.source !== 'ok' || !Array.isArray(activity.routes)) return null;
    return { ...activity, routes: activity.routes.filter(row => row?.count > 0 && row.app_type && row.provider_id && row.model) };
  }

  function routeRequestRecords() {
    const records = [];
    const logs = Array.isArray(state.ccsLogs?.logs) ? state.ccsLogs.logs : [];
    logs.forEach((log, index) => {
      const status = Number(log.status || 0);
      const outcomes = {completed:'已完成', handoff:'已转交', failed:'失败', unknown:'未核验'};
      const outcome = Object.hasOwn(outcomes,log.outcome) ? log.outcome :
        log.handed_on ? 'handoff' : status >= 400 ? 'failed' : status >= 200 && status < 300 ? 'completed':'unknown';
      records.push({
        id: `log:${index}:${log.time || ''}`,
        active: false,
        status,
        state: outcome,
        stateText: outcomes[outcome],
        time: String(log.time || ''),
        app_type: String(log.app_type || ''),
        agent: String(log.app_type || ''),
        workspace: '',
        session: '',
        provider: String(log.provider || ''),
        model: String(log.routed_model || log.model || ''),
        requested_model: String(log.requested_model || ''),
        sent_model: String(log.sent_model || ''),
        served_model: outcome === 'completed' ? String(log.served_model || log.actual_model || '') : '',
        scope: String(log.scope || ''),
        endpoint: String(log.endpoint || ''),
        phase: String(log.kind || ''),
        error: String(log.error || ''),
        duration_ms: Number(log.duration_ms || 0),
        input_tokens: Number(log.input_tokens || 0),
        output_tokens: Number(log.output_tokens || 0),
        cache_read_tokens: Number(log.cache_read_tokens || 0),
      });
    });
    const activity = currentRouteActivity(state.magpie);
    if (activity) {
      for (const row of activity.routes) {
        records.push({
          id: `active:${row.app_type}:${row.provider_id}:${row.model}`,
          active: true, status: 0, state: 'active', stateText: `请求中 · ${row.count} 路`,
          time: activity.observed_at, app_type: row.app_type, provider: row.provider_id,
          model: row.model, count: row.count,
          host: [row.hosts?.book ? 'MacBook' : '', row.hosts?.mini ? 'Mac mini' : ''].filter(Boolean).join(' / '),
        });
      }
    }
    return records;
  }

  function routeProviderFor(record, providers = state.magpie?.providers || []) {
    if (!record) return null;
    return providers.find(provider => provider.app_type === record.app_type && provider.id === record.provider)
      || providers.find(provider => provider.id === record.provider + '@' + record.app_type)
      || providers.find(provider => provider.id === record.provider)
      || null;
  }


  function renderRequestRows(displayRecords, emptyText) {
    const routeTime = value => {
      if (!value) return '时间未记录';
      const date = new Date(value);
      return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
    };
    const duration = value => {
      const ms = Number(value || 0);
      if (!ms) return '--';
      return ms >= 1000 ? `${(ms / 1000).toFixed(ms >= 10000 ? 1 : 2)} 秒` : `${Math.round(ms)} 毫秒`;
    };
    const speed = record => {
      if (!record.duration_ms || !record.output_tokens) return '--';
      return `${(record.output_tokens / (record.duration_ms / 1000)).toFixed(1)} tok/s`;
    };
    return displayRecords.map(record => {
      const icon = aiBrandIcon(record.model);
      const recordProvider = ({ 'fandai-gemini': '反代 Gemini', codex: 'ChatGPT', qinglan: '青岚' })[record.provider] || routeProviderFor(record)?.name || record.provider || '未观测';
      return `<button type="button" class="route-request-row is-${esc(record.state)}" data-route-request="${esc(record.id)}" aria-label="查看 ${esc(record.model || '未记录模型')} 的请求详情">
            <span class="rr-time">${record.active ? '—' : esc(routeTime(record.time))}</span>
            <span class="rr-model">${icon ? `<img src="${icon}" alt="" />` : ''}<span><strong>${esc(record.model || '模型未记录')}</strong><small>${esc(record.app_type || 'Agent 未记录')}${record.workspace ? ' · ' + esc(record.workspace) : ''}${record.active && record.host ? ' · ' + esc(record.host) : ''}</small></span></span>
            <span>${esc(recordProvider)}</span>
            <span class="mono">${record.active ? '—' : `${fmtCompact(record.input_tokens)} / ${fmtCompact(record.output_tokens)}`}</span>
            <span class="mono">${duration(record.duration_ms)}</span>
            <span class="mono">${speed(record)}</span>
            <span><span class="chip ${record.state === 'completed' ? 'success' : record.state === 'failed' ? 'danger' : 'route'}">${esc(record.stateText)}</span></span>
          </button>`;
    }).join('') || `<div class="route-request-empty">${emptyText}</div>`;
  }

  function routeConsoleHtml() {
    const records = routeRequestRecords();
    const renderGroup = (title, key, rows, emptyText) => `
      <details class="ccs-card request-group" data-fold="${key}">
        <summary class="ccs-card-title">${title} <span class="mono" data-request-count>${rows.length}</span></summary>
        <div class="route-request-list" aria-label="${title}">
          <div class="route-request-columns" aria-hidden="true">
            <span>时间</span><span>应用 / 模型</span><span>供应商</span><span>Token</span><span>耗时</span><span>速度</span><span>结果</span>
          </div>
          <div data-request-rows${key === 'requests-active' ? ` data-signature="${esc(activeRequestSignature(rows, emptyText))}"` : ''}>${renderRequestRows(rows, emptyText)}</div>
        </div>
      </details>`;
    return `<section aria-label="请求记录">
      ${renderGroup('请求中', 'requests-active', records.filter(record => record.active), activeRequestsEmptyText())}
      ${renderGroup('已结束', 'requests-finished', records.filter(record => !record.active), '暂无请求回执')}
    </section>`;
  }

  function activeRequestsEmptyText() {
    const activity = currentRouteActivity(state.magpie);
    if (!activity) return '实时状态待核验';
    if (activity.sources?.book === 'unavailable') return 'MacBook 请求状态待核验';
    if (activity.sources?.mini === 'unavailable') return 'Mac mini 请求状态待核验';
    return '暂无在途请求';
  }

  function activeRequestSignature(pending, emptyText) {
    return JSON.stringify([emptyText, pending.map(({ id, count, host }) => [id, count, host])]);
  }

  function patchActiveRequests() {
    const group = $('[data-fold="requests-active"]');
    const rows = group?.querySelector('[data-request-rows]');
    if (!rows) return;
    const pending = routeRequestRecords().filter(record => record.active);
    const emptyText = activeRequestsEmptyText();
    const signature = activeRequestSignature(pending, emptyText);
    if (rows.dataset.signature === signature) return;
    rows.dataset.signature = signature;
    const focused = rows.contains(document.activeElement) ? document.activeElement.dataset.routeRequest : null;
    group.querySelector('[data-request-count]').textContent = String(pending.length);
    rows.innerHTML = renderRequestRows(pending, emptyText);
    if (focused) {
      const target = [...rows.querySelectorAll('[data-route-request]')].find(button => button.dataset.routeRequest === focused);
      (target || group.querySelector('summary'))?.focus({ preventScroll: true });
    }
  }

  function fmtShortTs(val) {
    if (!val) return '';
    const s = String(val).trim();
    const m = s.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2})(?::(\d{2}))?/);
    if (m) return `${m[2]}-${m[3]} ${m[4]}`;
    return s.length > 22 ? s.slice(0, 22) : s;
  }

  function renderMagpieQuotaCards(nf) {
    const nfQuotas = Array.isArray(nf?.quotas) ? nf.quotas : [];
    const fmtReset = (iso) => {
      if (!iso) return '';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return '';
      const diffH = Math.round((d.getTime() - Date.now()) / 3600000);
      if (diffH <= 0) return '即将重置';
      if (diffH < 48) return `${diffH}h 后重置`;
      return `${Math.round(diffH / 24)}d 后重置`;
    };
    const gemini = nfQuotas.some(row => /fandai|反代.*Gemini/i.test(`${row.provider || ''} ${row.name || ''}`))
      ? '' : '<div class="mp-quota-card"><strong>反代 Gemini</strong><span class="muted-sm">配额未提供</span></div>';
    return gemini + nfQuotas.map((q) => {
      const wins = (q.windows || []).slice(0, 3);
      return `
        <div class="mp-quota-card">
          <div class="mp-quota-head">
            <div>
              <div class="mp-quota-title">${esc(q.name)}</div>
              <div class="muted-sm" style="font-size:11px">${esc(q.plan || (q.kind === 'balance' ? '余额计费' : '订阅额度'))}</div>
            </div>
            ${q.balance ? `<span class="mp-quota-bal mono">${esc(q.balance)}</span>` : `<span class="chip">${q.kind === 'balance' ? '余额' : '订阅'}</span>`}
          </div>
          ${wins.length ? `<div class="mp-quota-wins">${wins.map((w) => {
            const pct = Math.max(0, Math.min(100, Number(w.used || 0)));
            const tone = pct >= 90 ? 'is-danger' : pct >= 70 ? 'is-warn' : 'is-ok';
            return `
              <div class="mp-qwin-row">
                <div class="mp-qwin-top">
                  <span>${esc(w.name)}</span>
                  <span class="mono">${w.text_only && w.display ? esc(w.display) : `已用 ${pct}%`}${w.resets_at ? ` · ${esc(fmtReset(w.resets_at))}` : ''}</span>
                </div>
                ${w.text_only ? '' : `<div class="mp-qwin-track"><div class="mp-qwin-fill ${tone}" style="width:${pct}%"></div></div>`}
              </div>
            `;
          }).join('')}</div>` : (q.error ? `<div class="muted-sm" style="font-size:11.5px;margin-top:6px;line-height:1.45">${esc(q.error)}</div>` : `<div class="muted-sm" style="font-size:11.5px;margin-top:6px">${q.last_served_at ? '近期有活跃调用' : '余额线路就绪'}</div>`)}
        </div>
      `;
    }).join('');
  }

  function renderMagpieTraceExplorer(nf, opts = {}) {
    const showFilters = Boolean(opts.showFilters);
    const allTraces = Array.isArray(nf?.traces) ? nf.traces : [];
    const nfTotals = nf?.trace_totals || { requests: 0, rerouted: 0, errors: 0 };
    const f = state.magpieTraceFilter || { agent: '', provider: '', status: 'all', maskedOnly: false };
    const agents = Array.from(new Set(allTraces.map((t) => t.agent).filter(Boolean)));
    const providers = Array.from(new Set(allTraces.map((t) => t.provider).filter(Boolean)));
    const filtered = showFilters ? allTraces.filter((tr) => {
      if (f.agent && tr.agent !== f.agent) return false;
      if (f.provider && tr.provider !== f.provider) return false;
      if (f.status === 'ok' && (!tr.done || tr.status >= 400)) return false;
      if (f.status === 'err' && (tr.status < 400 || !tr.done)) return false;
      if (f.status === 'live' && tr.done) return false;
      if (f.maskedOnly && !(Number(tr.masked_count || 0) > 0)) return false;
      return true;
    }) : allTraces;
    const selTrace = filtered.find((t) => String(t.id) === String(state.magpieTraceSelectedId)) || filtered[0] || null;
    const partMeta = {
      system: { label: '系统指令', color: '#2563eb' },
      tools: { label: '工具定义', color: '#7c3aed' },
      skills: { label: '技能/规则', color: '#0891b2' },
      files: { label: '文件上下文', color: '#d97706' },
      results: { label: '工具返回', color: '#059669' },
      chat: { label: '对话历史', color: '#64748b' },
    };
    const maxMs = Math.max(500, ...filtered.map((t) => Number(t.ms || 0)));
    const promptParts = selTrace?.prompt?.parts || [];
    const promptTotal = Number(selTrace?.prompt?.tokens || 0);
    const promptWin = Number(selTrace?.prompt?.window || 0);
    const winPct = promptWin > 0 ? Math.min(100, +(promptTotal * 100 / promptWin).toFixed(1)) : 0;
    return `
      <div class="ccs-card mp-inspector-card">
        <div class="ccs-card-head" style="flex-wrap:wrap;gap:8px">
          <div>
            <div class="ccs-card-title">请求瀑布流与 Prompt 上下文透视（点击左侧任意请求查看拆解）</div>
            <div class="muted-sm">2 秒 SSE 实时同步 · 累计 ${fmtNum(nfTotals.requests)} 次请求 · 改道 ${fmtNum(nfTotals.rerouted)} 次 · 异常 ${fmtNum(nfTotals.errors)} 次</div>
          </div>
          ${showFilters ? `
            <div class="mp-trace-filters">
              <select class="mp-mode-select" data-mp-filter="agent" aria-label="按应用筛选">
                <option value="">全部应用</option>
                ${agents.map((a) => `<option value="${esc(a)}" ${f.agent === a ? 'selected' : ''}>${esc(a)}</option>`).join('')}
              </select>
              <select class="mp-mode-select" data-mp-filter="provider" aria-label="按供应商筛选">
                <option value="">全部供应商</option>
                ${providers.map((p) => `<option value="${esc(p)}" ${f.provider === p ? 'selected' : ''}>${esc(p)}</option>`).join('')}
              </select>
              <select class="mp-mode-select" data-mp-filter="status" aria-label="按状态筛选">
                <option value="all" ${f.status === 'all' ? 'selected' : ''}>全部状态</option>
                <option value="live" ${f.status === 'live' ? 'selected' : ''}>仅生成中</option>
                <option value="ok" ${f.status === 'ok' ? 'selected' : ''}>仅成功 (2xx)</option>
                <option value="err" ${f.status === 'err' ? 'selected' : ''}>仅异常 (4xx/5xx)</option>
              </select>
              <button type="button" class="btn sm ${f.maskedOnly ? 'primary' : ''}" id="btn-mp-filter-masked" aria-pressed="${f.maskedOnly}">仅看触发脱敏</button>
            </div>
          ` : ''}
        </div>
        ${filtered.length ? `
          <div class="mp-trace-split">
            <div class="mp-waterfall">
              ${filtered.map((tr) => {
                const isSel = selTrace && String(tr.id) === String(selTrace.id);
                const barPct = Math.max(4, Math.min(100, Math.round((Number(tr.ms || 0) / maxMs) * 100)));
                const ttftPct = tr.ms > 0 ? Math.max(2, Math.min(barPct, Math.round((Number(tr.ttft || 0) / maxMs) * 100))) : 0;
                const statusCls = !tr.done ? 'route' : tr.status >= 400 ? 'danger' : 'success';
                return `
                  <button type="button" class="mp-wf-row ${isSel ? 'is-selected' : ''}" data-mp-trace-select="${esc(tr.id)}">
                    <div class="mp-wf-top">
                      <span class="mono mp-wf-ts">${esc(tr.ts || '--:--:--')}</span>
                      <span class="chip">${esc(tr.agent)}</span>
                      <span class="mp-wf-model mono">${esc(tr.model)}</span>
                      <span class="chip ${statusCls}">${tr.done ? `HTTP ${tr.status || 200}` : '流式生成中'}</span>
                    </div>
                    <div class="mp-wf-bar-wrap">
                      <div class="mp-wf-bar-track">
                        <div class="mp-wf-bar-total" style="width:${barPct}%"></div>
                        ${ttftPct ? `<div class="mp-wf-bar-ttft" style="width:${ttftPct}%"></div>` : ''}
                      </div>
                      <span class="mono mp-wf-meta">${tr.ms ? `${fmtNum(tr.ms)}ms` : '进行中'}${tr.ttft ? ` · 首字 ${fmtNum(tr.ttft)}ms` : ''}${tr.cache_read ? ` · 缓存 ${fmtNum(tr.cache_read)}` : ''}${tr.masked_count ? ` · 脱敏 ${tr.masked_count}` : ''}</span>
                    </div>
                  </button>
                `;
              }).join('')}
            </div>
            <div class="mp-inspector-pane">
              ${selTrace ? `
                <div class="mp-insp-head">
                  <div>
                    <div class="mp-insp-title">${esc(selTrace.model)}</div>
                    <div class="muted-sm mono">${esc(selTrace.agent)} → ${esc(selTrace.provider || '直连')}${selTrace.effort ? ` · 推理 ${esc(selTrace.effort)}` : ''}${selTrace.tries_count > 1 ? ` · 重试 ${selTrace.tries_count} 次` : ''}</div>
                  </div>
                  <span class="chip ${!selTrace.done ? 'route' : selTrace.status >= 400 ? 'danger' : 'success'}">${selTrace.done ? `HTTP ${selTrace.status || 200}` : '进行中'}</span>
                </div>
                <div class="mp-insp-metrics">
                  <div class="mp-insp-kpi"><div class="muted-sm">总耗时</div><div class="mono">${selTrace.ms ? `${fmtNum(selTrace.ms)} ms` : '--'}</div></div>
                  <div class="mp-insp-kpi"><div class="muted-sm">首字 TTFT</div><div class="mono">${selTrace.ttft ? `${fmtNum(selTrace.ttft)} ms` : '--'}</div></div>
                  <div class="mp-insp-kpi"><div class="muted-sm">缓存命中</div><div class="mono" style="color:var(--success-text)">${fmtNum(selTrace.cache_read)} tok</div></div>
                  <div class="mp-insp-kpi"><div class="muted-sm">输出 / 思考</div><div class="mono">${fmtNum(selTrace.out_tokens)} / ${fmtNum(selTrace.reasoning)}</div></div>
                  <div class="mp-insp-kpi"><div class="muted-sm">隐私脱敏</div><div class="mono">${selTrace.masked_count} 项 (${selTrace.masking_ms}ms)</div></div>
                </div>
                <div class="mp-insp-block">
                  <div class="mp-insp-subhead">
                    <span>Prompt 上下文构成${selTrace.prompt?.turns ? `（${selTrace.prompt.turns} 轮）` : ''}</span>
                    <span class="mono">${fmtNum(promptTotal)} / ${promptWin ? fmtNum(promptWin) : '--'} tok (${winPct}%)</span>
                  </div>
                  ${promptParts.length ? `
                    <div class="mp-prompt-bar">
                      ${promptParts.map((p) => {
                        const pct = promptTotal > 0 ? Math.max(1.5, +(p.tokens * 100 / promptTotal).toFixed(1)) : 0;
                        const meta = partMeta[p.kind] || { label: p.kind, color: '#64748b' };
                        return `<div class="mp-prompt-seg" style="width:${pct}%;background:${meta.color}" title="${esc(meta.label)}: ${fmtNum(p.tokens)} tok (${pct}%)"></div>`;
                      }).join('')}
                    </div>
                    <div class="mp-prompt-legend">
                      ${promptParts.map((p) => {
                        const meta = partMeta[p.kind] || { label: p.kind, color: '#64748b' };
                        const pct = promptTotal > 0 ? +(p.tokens * 100 / promptTotal).toFixed(1) : 0;
                        return `<div class="mp-pl-item"><span class="bl-dot" style="background:${meta.color}"></span><span>${esc(meta.label)}</span><span class="mono muted-sm">${fmtNum(p.tokens)} (${pct}%)</span></div>`;
                      }).join('')}
                    </div>
                  ` : `<div class="muted-sm" style="font-size:12px">该请求未携带 Prompt 分段明细</div>`}
                </div>
                <div class="mp-insp-block">
                  <div class="mp-insp-subhead"><span>网络阶段耗时（ms）</span><span class="mono">flow ${selTrace.flow || 0}</span></div>
                  <div class="mp-net-pills">
                    <span class="chip mono">建连 ${selTrace.net?.connect ?? 0}ms</span>
                    <span class="chip mono">TLS ${selTrace.net?.tls ?? 0}ms</span>
                    <span class="chip mono">发送 ${selTrace.net?.send ?? 0}ms</span>
                    <span class="chip mono">上游等待 ${selTrace.net?.wait ?? 0}ms</span>
                    <span class="chip mono">本机开销 ${selTrace.net?.own ?? 0}ms</span>
                  </div>
                </div>
              ` : ''}
            </div>
          </div>
        ` : `<div class="muted-sm" style="padding:12px 0">当前筛选条件下暂无匹配请求</div>`}
      </div>
    `;
  }

  function renderMagpieNativeSection(nf) {
    return `<details class="ccs-card" data-fold="gateway-quota">
      <summary class="ccs-card-title">供应商配额</summary>
      <div id="mp-quota-grid-slot" class="mp-quota-grid">${renderMagpieQuotaCards(nf)}</div>
    </details>`;
  }

  function bindMagpieTraceControls() {
    $$('[data-mp-trace-select]').forEach((b) => {
      b.onclick = () => {
        state.magpieTraceSelectedId = b.dataset.mpTraceSelect || '';
        patchMagpieNativeLive();
      };
    });
    $$('[data-mp-filter]').forEach((sel) => {
      sel.onchange = () => {
        const key = sel.dataset.mpFilter;
        if (!state.magpieTraceFilter) state.magpieTraceFilter = { agent: '', provider: '', status: 'all', maskedOnly: false };
        state.magpieTraceFilter[key] = sel.value;
        patchMagpieNativeLive();
      };
    });
    const maskBtn = $('#btn-mp-filter-masked');
    if (maskBtn) {
      maskBtn.onclick = () => {
        if (!state.magpieTraceFilter) state.magpieTraceFilter = { agent: '', provider: '', status: 'all', maskedOnly: false };
        state.magpieTraceFilter.maskedOnly = !state.magpieTraceFilter.maskedOnly;
        patchMagpieNativeLive();
      };
    }
  }

  function patchMagpieNativeLive() {
    const nf = state.magpie?.native_features || {};
    const qSlot = $('#mp-quota-grid-slot');
    if (qSlot && Array.isArray(nf.quotas)) {
      qSlot.innerHTML = renderMagpieQuotaCards(nf);
    }
    const onlineChip = $('#mp-native-online-chip');
    if (onlineChip) {
      onlineChip.className = `chip ${nf.online ? 'success' : 'danger'}`;
      onlineChip.textContent = nf.online ? 'Magpie 3425 实时同步' : 'Magpie 未连接';
    }
    const slot = $('#mp-trace-explorer-slot');
    if (slot && slot.closest('details')?.open) {
      const prevScroll = slot.querySelector('.mp-waterfall')?.scrollTop || 0;
      slot.innerHTML = renderMagpieTraceExplorer(nf, { showFilters: state.tab === 'gw-logs' });
      const wf = slot.querySelector('.mp-waterfall');
      if (wf && prevScroll) wf.scrollTop = prevScroll;
      bindMagpieTraceControls();
    }
  }

  function renderGateway(sub) {
    const ccs = state.magpie || (sub === 'skills' && state.bookSkills?.ok ? { ok: true } : null);
    if (!ccs || !ccs.ok) return '<div class="loading-state">正在加载模型网关…</div>';
    const ov = state.overview || {};
    const native = magpieNative();
    const an = state.ccsAnalytics || {};
    const eng = state.gatewayEngine || {};
    const providers = ccs.providers || [];
    const appTypes = Array.from(new Set(providers.map((p) => p.app_type))).sort();
    if (!appTypes.includes(state.gatewayAppFilter) && appTypes.length) state.gatewayAppFilter = appTypes[0];
    const liveApps = (ccs.live_state && ccs.live_state.apps) || {};
    const curLive = liveApps[state.gatewayAppFilter] || { effective_mode: 'direct', stack_members: [] };

    let pageTitle = '供应商与路由';
    let pageSub = '直连 · 路由 · 聚合三模式与容灾队列';
    let pageIcon = 'route';
    let headerAction = '';

    let bodyHtml = '';
    if (sub === 'providers' || sub === 'suppliers') {
      headerAction = `
        <button class="btn sm" id="btn-ccs-add-harness" title="${native ? '检查 Magpie 是否支持这款工具' : '注册新的 AI Harness 或工具'}"><i data-lucide="blocks"></i>${native ? '检查 Harness 兼容' : '接入新 Harness'}</button>
        <button class="btn sm" id="btn-ccs-probe-all" title="并发测试当前应用所有供应商连通性"><i data-lucide="zap"></i>全部测速</button>
        <button class="btn sm primary" id="btn-ccs-add-toggle"><i data-lucide="plus"></i>添加供应商</button>
      `;
      const list = providers.filter((p) => p.app_type === state.gatewayAppFilter);
      const effMode = curLive.effective_mode || 'direct';
      const stackMembers = new Set(curLive.stack_members || []);
      const mp = state.magpie || {};
      const mpCfg = mp.config || {};
      const mpGroups = mpCfg.routing_groups || [];
      const mpProfiles = mpCfg.profiles || [];
      const appIconMap = {
        codex: '/assets/icons/codex.png',
        claude: '/assets/icons/claude.png',
        'claude-desktop': '/assets/icons/claude.png',
        hermes: '/assets/icons/hermes.png',
        workbuddy: '/assets/icons/workbuddy.png',
        dsh: '/assets/icons/deepseek.png',
        gemini: '/assets/icons/gemini.png',
        pi: '/assets/icons/terminal.png',
      };
      const appLabelMap = {
        codex: 'Codex',
        claude: 'Claude Code',
        'claude-desktop': 'Claude Desktop',
        hermes: 'Hermes Agent',
        workbuddy: 'WorkBuddy',
        dsh: 'DeepSeek Harness',
        gemini: 'Gemini CLI',
        pi: 'Pi Agent',
      };
      const unifiedRows = appTypes.map((at) => {
        const appProvs = providers.filter((p) => p.app_type === at);
        const cur = appProvs.find((p) => p.is_current);
        const ls = liveApps[at] || { effective_mode: 'direct', stack_members: [] };
        const mode = ls.effective_mode || 'direct';
        return `
          <div class="mp-row">
            <div class="mp-row-left">
              <img class="mp-row-ico" src="${appIconMap[at] || '/assets/icons/magpie.png'}" alt="" onerror="this.style.display='none'" />
              <div>
                <div class="mp-row-name">${esc(appLabelMap[at] || at)}</div>
                <div class="mp-row-meta"><span class="mp-live-dot"></span>${appProvs.length} 家可选 · ${mode === 'stack' ? `聚合 ${(ls.stack_members || []).length} 路` : mode === 'route' ? '网关路由' : '直连'}</div>
              </div>
            </div>
            <div class="mp-row-right">
              <button type="button" class="mp-picker-btn" data-mp-pick="${esc(at)}">
                <span>${esc(cur ? cur.name : '选择供应商')}</span>
                <i data-lucide="chevrons-up-down" style="width:13px;height:13px;color:var(--text-3)"></i>
              </button>
              <select class="mp-mode-select" data-mp-mode="${esc(at)}" title="切换接入模式">
                <option value="direct" ${mode === 'direct' ? 'selected' : ''}>直连 Direct</option>
                <option value="route" ${mode === 'route' ? 'selected' : ''} ${native ? 'disabled' : ''}>网关路由</option>
                <option value="stack" ${mode === 'stack' ? 'selected' : ''} ${native ? 'disabled' : ''}>多通道聚合</option>
              </select>
            </div>
          </div>
        `;
      }).join('');

      pageTitle = sub === 'providers' ? '模型路由' : '供应商管理';
      if (sub === 'providers') headerAction = '';
      bodyHtml = sub === 'providers' ? `
        <section class="bnt-card gateway-live">
          <div class="bnt-card-head"><h2 class="bnt-card-title">实时请求流向</h2></div>
          <div id="ec-gw-sankey"></div>
        </section>
        <h2 class="ccs-section-title gateway-switch-heading">模型切换</h2>
        <div class="mp-list-card">${unifiedRows}</div>
        ${renderMagpieNativeSection(mp.native_features || {})}
      ` : `

        <!-- Magpie One-Click Profiles Strip -->
        <div class="mp-profile-bar">
          <div class="mp-profile-chips">
            <span class="muted-sm" style="font-weight:600;margin-right:4px">方案快照</span>
            ${mpProfiles.map((pr) => `
              <button type="button" class="mp-prof-chip ${mpCfg.active_profile === pr.id ? 'active' : ''}" data-mp-apply-profile="${esc(pr.id)}" title="${esc(pr.desc || '')}">
                <span class="pf-dot" style="background:${mpCfg.active_profile === pr.id ? '#38bdf8' : '#6366f1'}"></span>${esc(pr.name)}
              </button>
            `).join('')}
          </div>
          <button type="button" class="btn sm" id="btn-mp-save-profile"><i data-lucide="plus"></i>保存当前为新方案</button>
        </div>


        <details class="ccs-card" data-fold="routing-groups" style="margin-bottom:10px">
          <summary class="ccs-card-head" style="cursor:pointer;margin-bottom:0;list-style:none">
            <div class="ccs-card-title">智能路由组（${mpGroups.length} 组）</div>
          </summary>
          <button type="button" class="btn sm" id="btn-mp-add-group"><i data-lucide="plus"></i>新建路由组</button>
          <div class="row-list" style="margin-top:8px">
            ${mpGroups.map((g) => `
              <div class="row-item" style="gap:10px;flex-wrap:wrap">
                <div style="flex:1;min-width:220px">
                  <div style="font-weight:600">${esc(g.name)} <span class="mono muted-sm">${esc(g.id)}</span></div>
                  <div class="muted-sm">${(g.members || []).map((m) => `<span class="chip" style="margin-right:4px">${esc(m)}</span>`).join('')} ${esc(g.note || '')}</div>
                </div>
                <div style="display:flex;gap:6px;align-items:center">
                  <select class="mp-mode-select" data-mp-grp-strategy="${esc(g.id)}">
                    <option value="smart" ${g.strategy === 'smart' ? 'selected' : ''}>智能优先 Smart</option>
                    <option value="order" ${g.strategy === 'order' ? 'selected' : ''}>按顺序容灾 Order</option>
                    <option value="rotate" ${g.strategy === 'rotate' ? 'selected' : ''}>轮询分摊 Rotate</option>
                    <option value="usage" ${g.strategy === 'usage' ? 'selected' : ''}>最低用量 Usage</option>
                    <option value="fastest" ${g.strategy === 'fastest' ? 'selected' : ''}>最低延迟 Fastest</option>
                  </select>
                  <button type="button" class="ccs-icon-btn danger" data-mp-del-group="${esc(g.id)}" title="删除路由组"><i data-lucide="trash-2"></i></button>
                </div>
              </div>
            `).join('')}
          </div>
        </details>

        <div class="ccs-section-head" style="margin-bottom:12px">
          <div class="segmented">
            ${appTypes.map((a) => `<button class="seg-btn ${a === state.gatewayAppFilter ? 'active' : ''}" data-gw-app="${esc(a)}">${esc(a)}</button>`).join('')}
          </div>
          <span class="muted-sm">共 ${list.length} 个供应商${native ? ' · 在供应商选择器更换当前通道，聚合与容灾顺序见路由组' : ''}</span>
        </div>

        <div class="mode-bar">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
            <span style="font-weight:600;font-size:12.5px">接入模式：</span>
            <div class="mode-pill-group">
              <button class="mode-pill direct ${effMode === 'direct' ? 'active' : ''}" data-set-mode="direct"><i data-lucide="arrow-up-right" style="width:13px;height:13px"></i>${native ? '恢复客户端默认' : '直连'}</button>
              <button class="mode-pill route ${effMode === 'route' ? 'active' : ''}" data-set-mode="route" ${native ? 'disabled title="请在上方选择实际供应商"' : ''}><i data-lucide="git-branch" style="width:13px;height:13px"></i>单通道路由</button>
              <button class="mode-pill stack ${effMode === 'stack' ? 'active' : ''}" data-set-mode="stack" ${native ? 'disabled title="聚合配置由 Magpie 路由组管理"' : ''}><i data-lucide="layers" style="width:13px;height:13px"></i>多通道聚合</button>
            </div>
          </div>
          <div class="muted-sm">
            ${effMode === 'stack' ? `聚合已启用 · 当前聚合 ${stackMembers.size} 家供应商（按模型前缀自动分流）` : effMode === 'route' ? `经本地网关路由 → ${esc(curLive.proxy_route || '当前供应商')}` : '直连模式 · 客户端直接请求当前生效供应商'}
          </div>
        </div>

        <div class="ccs-card hidden" id="ccs-harness-form" style="margin-bottom:14px;border-color:var(--action-bg)">
          <div class="ccs-card-head"><div class="ccs-card-title">接入未来任意新 Harness / AI 工具（自动写入网关库与路由）</div></div>
          <div class="grid-4">
            <input class="input" id="nh-id" placeholder="英文标识（如 windsurf / cline）" />
            <input class="input" id="nh-name" placeholder="显示名称（如 Windsurf）" />
            <select class="select" id="nh-proto">
              <option value="openai">OpenAI 兼容协议</option>
              <option value="anthropic">Anthropic 协议</option>
              <option value="gemini">Gemini 协议</option>
            </select>
            <input class="input" id="nh-model" placeholder="默认模型" value="gemini-4-neon" />
          </div>
          <div style="margin-top:8px;display:flex;gap:8px;align-items:center;justify-content:space-between;flex-wrap:wrap">
            <input class="input" id="nh-url" placeholder="默认入口地址" value="http://127.0.0.1:3425/v1" style="flex:1;min-width:220px" />
            <div style="display:flex;gap:6px">
              <button class="btn sm" id="btn-nh-cancel">取消</button>
              <button class="btn sm action" id="btn-nh-submit">${native ? '检查是否支持' : '立即注册并接入'}</button>
            </div>
          </div>
        </div>

        <dialog class="ccs-card supplier-dialog" id="ccs-add-form" aria-labelledby="new-prov-title">
          <h2 class="ccs-card-title" id="new-prov-title">添加供应商</h2>
          <div class="supplier-fields">
            <label>标识 <input class="input" id="new-prov-id" placeholder="my-provider" /></label>
            <label>名称 <input class="input" id="new-prov-name" /></label>
            <label>接口地址 <input class="input" id="new-prov-url" type="url" placeholder="https://" /></label>
            <label>默认模型 <input class="input" id="new-prov-model" /></label>
          </div>
          <div class="supplier-actions">
            <button type="button" class="btn sm" id="btn-ccs-add-cancel">取消</button>
            <button type="button" class="btn sm primary" id="btn-ccs-add-submit">保存供应商</button>
          </div>
        </dialog>

        <details class="ccs-card" data-fold="suppliers" open>
          <summary class="ccs-card-head" style="cursor:pointer;margin-bottom:0;list-style:none">
            <div class="ccs-card-title">全部供应商明细（${list.length} 家）</div>
            <span class="muted-sm">展开切换、测速或增删</span>
          </summary>
          <div class="ccs-stack" style="margin-top:8px">
          ${list
            .map((p) => {
              const brand = aiBrandIcon(p.name || p.id);
              const isActive = Boolean(p.is_current);
              const inFail = Boolean(p.in_failover_queue);
              const inStack = stackMembers.has(p.id);
              const hl = p.health;
              const unhealthy = hl && hl.is_healthy === 0;
              const pr = state.ccsProbeResults[`${state.gatewayAppFilter}:${p.id}`];
              const catalog = Array.isArray(p.catalog_check?.models) ? p.catalog_check : null;
              const checks = p.generation_check;
              const apiBase = catalog ? catalog.api_base : checks?.api_base;
              const sdkInfo = apiBase ? `<div>SDK Base URL　<code class="mono" style="-webkit-user-select:all;user-select:all">${esc(apiBase)}</code></div><div>每次调用时，将对应的型号 ID 填入 <code>model</code>。</div>` : '';
              const toneCls = isActive ? (effMode === 'stack' ? 'tone-stack' : effMode === 'route' ? 'tone-route' : 'tone-direct') : '';
              return `
                <div class="ccs-row-card ${toneCls}">
                  <div class="ccs-icon-box">
                    ${chartIcon(brand, 'server')}
                  </div>
                  <div class="ccs-row-body">
                    <div class="ccs-row-top">
                      <h3 class="ccs-row-title">${esc(p.name)}</h3>
                      ${isActive ? '<span class="chip direct"><span class="dot direct"></span>使用中</span>' : ''}
                      ${effMode === 'stack' && inStack ? '<span class="chip stack">已入聚合</span>' : ''}
                      ${inFail ? '<span class="chip route">容灾队列</span>' : ''}
                      ${unhealthy ? `<span class="chip danger">熔断 (${hl.consecutive_failures}次失败)</span>` : hl ? '<span class="chip success">健康</span>' : ''}
                      ${pr ? `<span class="chip ${pr.ok ? 'success' : 'danger'} mono" title="${esc(pr.error || pr.host || '')}">${pr.ok ? `✓ ${pr.latency_ms}ms` : `✗ 异常${pr.status_code ? ` HTTP ${pr.status_code}` : ''}`}</span>` : ''}
                      ${p.default_model ? `<span class="chip outline mono" title="默认模型">${esc(p.default_model)}</span>` : ''}
                      ${(p.stack_models || []).length ? `<span class="chip outline">${p.stack_models.length} 模型</span>` : ''}
                    </div>
                    <div class="ccs-row-sub mono">${esc(p.base_host || p.website_url || '内置官方通道')}${unhealthy && hl.last_error ? ` · 最近报错：${esc(String(hl.last_error).slice(0, 60))}` : ''}</div>
                    ${p.route_models?.length ? `<details class="muted-sm"><summary>线路配置的型号（${p.route_models.length}）</summary><div class="mono">${p.route_models.map(esc).join(' · ')}</div>${catalog ? '' : sdkInfo}</details>` : ''}
                    ${catalog ? `<details class="muted-sm"><summary>API Key 可见型号（${catalog.models.length}）</summary>
                      <div class="mono">${catalog.models.map(esc).join(' · ')}</div>
                      ${catalog.observed_at ? `<div>检查时间　<time datetime="${esc(catalog.observed_at)}">${esc(new Date(catalog.observed_at).toLocaleString('zh-CN', {hour12:false}))}</time></div>` : ''}
                      ${sdkInfo}</details>` : ''}
                    ${checks?.results?.length ? `<details class="muted-sm"><summary>历史对话回执　${checks.results.filter((row) => row.generated === true).length}/${checks.results.length} 个型号有回复${checks.observed_at ? ' · ' + esc(new Date(checks.observed_at).toLocaleString('zh-CN', {hour12:false})) : ''}</summary>
                      ${checks.results.map((row) => `<div><span class="mono">${esc(row.model)}</span> · ${esc(generationReceipt(row))}</div>`).join('')}</details>` : ''}
                  </div>
                  <div class="ccs-row-actions">
                    ${unhealthy ? `<button class="btn sm" data-ccs-reset-health="${esc(p.id)}" title="清除连续失败计数并恢复健康">重置熔断</button>` : ''}
                    ${effMode === 'stack' && !native ? `<button class="btn sm ${inStack ? 'primary' : ''}" data-toggle-stack="${esc(p.id)}">${inStack ? '聚合中' : '加入聚合'}</button>` : ''}
                    ${
                      !isActive
                        ? `<button class="btn sm primary" data-ccs-switch="${esc(p.id)}" title="设为当前活跃供应商"><i data-lucide="play"></i>启用</button>`
                        : `<span class="chip direct" style="height:26px;padding:0 10px">当前生效</span>`
                    }
                    <button class="ccs-icon-btn" data-ccs-failover="${esc(p.id)}" data-val="${inFail ? '0' : '1'}" ${native ? 'disabled' : ''} title="${native ? '容灾顺序由 Magpie 路由组管理' : inFail ? '移出故障转移队列' : '加入故障转移队列'}">
                      <i data-lucide="${inFail ? 'list-minus' : 'list-plus'}"></i>
                    </button>
                    <button class="ccs-icon-btn" data-ccs-probe="${esc(p.id)}" title="检测接口连通与延迟">
                      <i data-lucide="zap"></i>
                    </button>
                    <button class="ccs-icon-btn" data-ccs-clone="${esc(p.id)}" data-name="${esc(p.name)}" title="复制一份副本">
                      <i data-lucide="copy"></i>
                    </button>
                    ${
                      !isActive
                        ? `<button class="ccs-icon-btn danger" data-ccs-del="${esc(p.id)}" title="删除该备用供应商"><i data-lucide="trash-2"></i></button>`
                        : ''
                    }
                  </div>
                </div>
              `;
            })
            .join('')}
          </div>
        </details>
      `;
    } else if (sub === 'usage') {
      pageTitle = '费用与用量监控';
      pageSub = '双机统一计费、缓存命中率、工具用量与历史会话合一视图';
      pageIcon = 'chart-column';
      headerAction = `<div class="segmented">
        <button class="seg-btn ${state.usageView !== 'monitor' ? 'active' : ''}" data-usage-view="analytics">费用与模型分析</button>
        <button class="seg-btn ${state.usageView === 'monitor' ? 'active' : ''}" data-usage-view="monitor">工具与会话监控</button>
      </div>`;
      if (state.usageView === 'monitor') {
        const monHtml = renderMonitor();
        return `${pageHeader(pageIcon, pageTitle, pageSub, headerAction)}<div class="ccs-body">${monHtml}</div>`;
      }
      if (!state.ccsAnalytics) {
        return `${pageHeader(pageIcon, pageTitle, pageSub, headerAction)}
          <div class="ccs-body"><div class="loading-state" role="status">正在读取用量数据…</div></div>`;
      }
      const s = an.summary || ov.magpie_today || {};
      const metricsLimited = Boolean(an.request_metrics_only);
      const errRate = (typeof s.error_rate === 'number')
        ? s.error_rate
        : (s.request_count ? Number(((100 * (s.error_count || 0)) / s.request_count).toFixed(1)) : 0);
      const rawProvs = Array.isArray(an.by_provider) ? an.by_provider : (an.by_provider && typeof an.by_provider === 'object' ? Object.values(an.by_provider) : []);
      const byProv = rawProvs.map((x) => ({
        label: x.provider_name || x.provider_id,
        icon: aiBrandIcon(x.provider_name || x.provider_id),
        glyph: 'server',
        value: Number((metricsLimited ? x.requests : x.cost_usd) || 0),
        display: `${usageCostDetail(x)} · ${fmtNum(x.requests)}次 · 报错 ${x.error_rate ?? 0}% · 命中 ${usageCacheDetail(x)}`,
      }));
      const rawModels = Array.isArray(an.by_model) ? an.by_model : (an.by_model && typeof an.by_model === 'object' ? Object.values(an.by_model) : []);
      const byModel = rawModels.map((x) => ({
        label: x.model,
        icon: aiBrandIcon(x.model),
        glyph: 'cpu',
        value: Number((metricsLimited ? x.requests : x.cost_usd) || 0),
        display: `${usageCostDetail(x)} · ${fmtNum(x.requests || 0)}次 · 报错 ${x.error_rate ?? 0}% · 命中 ${usageCacheDetail(x)}`,
      }));
      const errBarModels = [...rawModels]
        .filter((x) => (x.requests || 0) > 0)
        .sort((a, b) => (b.error_rate || 0) - (a.error_rate || 0) || (b.errors || 0) - (a.errors || 0))
        .map((x) => ({
          label: x.model,
          icon: aiBrandIcon(x.model),
          glyph: 'alert-triangle',
          value: Number(x.error_rate || 0),
          display: `${x.error_rate ?? 0}%（报错 ${fmtNum(x.errors || 0)} / ${fmtNum(x.requests || 0)} 次）`,
        }));
      const errBarProvs = [...rawProvs]
        .filter((x) => (x.requests || 0) > 0)
        .sort((a, b) => (b.error_rate || 0) - (a.error_rate || 0) || (b.errors || 0) - (a.errors || 0))
        .map((x) => ({
          label: x.provider_name || x.provider_id,
          icon: aiBrandIcon(x.provider_name || x.provider_id),
          glyph: 'shield-alert',
          value: Number(x.error_rate || 0),
          display: `${x.error_rate ?? 0}%（报错 ${fmtNum(x.errors || 0)} / ${fmtNum(x.requests || 0)} 次）`,
        }));
      const series = an.series || [];
      const metrics = {
        cost: { field: 'cost_usd', glyph: 'wallet', label: '模型费用', color: '#0d9488', format: (x) => (x > 0 && x < 0.01 ? `$${x.toFixed(4)}` : fmtMoney(x)), shortFormat: (x) => (x >= 100 ? `$${Math.round(x)}` : `$${Number(x || 0).toFixed(x >= 10 ? 1 : 2)}`) },
        requests: { field: 'requests', glyph: 'activity', label: '请求次数', color: '#2563eb', format: (x) => `${fmtNum(x)} 次`, shortFormat: (x) => fmtCompact(x) },
        error_rate: { field: 'error_rate', glyph: 'alert-triangle', label: '模型报错率', color: '#dc2626', format: (x) => `${Number(x || 0).toFixed(1)}%`, shortFormat: (x) => `${Number(x || 0).toFixed(0)}%` },
        tokens: { field: 'tokens', glyph: 'layers', label: 'Token 用量', color: '#7c3aed', format: fmtNum, shortFormat: (x) => fmtCompact(x) },
        cache: { field: 'cache_hit_rate', glyph: 'database', label: '缓存命中率', color: '#d97706', format: (x) => `${x}%`, shortFormat: (x) => `${Math.round(x)}%` },
      };
      const metric = metrics[state.usageHeroMetric] || metrics.cost;
      const trend = series.map((x) => Number(x[metric.field] || 0));
      const cOpt = state.gatewayEngine?.cache_optimizer || { enabled: true, prompt_cache_key_enabled: true, anthropic_cache_control_enabled: true, session_sticky_account: true, fandai_threshold_mb: 1.4 };
      const lowCache = an.cache_insights?.low_cache_models || [];
      const todayStr = an.today_date || new Date().toISOString().slice(0, 10);

      bodyHtml = `
        <div class="ccs-section-head">
          ${historyControls('usage', state.usagePeriod, state.usageRange, ['today', '7d', '30d', '90d', '1y', 'custom'])}
          <span class="muted-sm">${an.range ? `${esc(an.range.from)} 至 ${esc(an.range.to)}` : `日期 ${esc(todayStr)}`}</span>
        </div>

        <!-- 1:1 Magpie UsageHero Selectable Strip -->
        <div class="ccs-hero-strip">
          <button class="ccs-metric-cell ${state.usageHeroMetric === 'cost' ? 'selected' : ''}" data-hero-metric="cost" ${metricsLimited ? 'disabled title="当前用量源未提供费用"' : ''}>
            <div class="ccs-metric-label"><span>总费用 (USD)</span>${chartIcon('', metrics.cost.glyph)}</div>
            <div class="ccs-metric-val mono">${metricsLimited ? '—' : fmtMoney(s.total_cost_usd)}</div>
            <div class="ccs-metric-sub">${metricsLimited ? '当前用量源未提供费用' : '约 ¥' + Number(s.total_cost_cny || (s.total_cost_usd || 0) * 7.25).toFixed(2)}</div>
          </button>
          <button class="ccs-metric-cell ${state.usageHeroMetric === 'requests' ? 'selected' : ''}" data-hero-metric="requests">
            <div class="ccs-metric-label"><span>总请求数</span>${chartIcon('', metrics.requests.glyph)}</div>
            <div class="ccs-metric-val mono">${fmtNum(s.request_count)}</div>
            <div class="ccs-metric-sub">成功 ${fmtNum(s.ok_count)} · 报错 ${fmtNum(s.error_count)}</div>
          </button>
          <button class="ccs-metric-cell ${state.usageHeroMetric === 'error_rate' ? 'selected' : ''}" data-hero-metric="error_rate">
            <div class="ccs-metric-label"><span>模型报错率</span>${chartIcon('', metrics.error_rate.glyph)}</div>
            <div class="ccs-metric-val mono" style="color:${errRate >= 5 ? 'var(--danger)' : errRate >= 2 ? 'var(--warn)' : 'var(--ok)'}">${errRate.toFixed(1)}%</div>
            <div class="ccs-metric-sub">失败 ${fmtNum(s.error_count || 0)} / ${fmtNum(s.request_count || 0)} 次</div>
          </button>
          <button class="ccs-metric-cell ${state.usageHeroMetric === 'tokens' ? 'selected' : ''}" data-hero-metric="tokens">
            <div class="ccs-metric-label"><span>Token 总量</span>${chartIcon('', metrics.tokens.glyph)}</div>
            <div class="ccs-metric-val mono">${fmtCompact(s.total_tokens)}</div>
            <div class="ccs-metric-sub">输入 ${fmtCompact(s.new_input_tokens)} · 输出 ${fmtCompact(s.output_tokens)}</div>
          </button>
          <button class="ccs-metric-cell ${state.usageHeroMetric === 'cache' ? 'selected' : ''}" data-hero-metric="cache" ${metricsLimited ? 'disabled title="当前用量源未提供缓存命中率"' : ''}>
            <div class="ccs-metric-label"><span>缓存命中率</span>${chartIcon('', metrics.cache.glyph)}</div>
            <div class="ccs-metric-val mono">${usageCacheDetail(s)}</div>
            <div class="ccs-metric-sub">${metricsLimited ? '当前用量源未提供缓存命中率' : '读取缓存 ' + fmtCompact(s.cache_read_tokens)}</div>
          </button>
        </div>

        <div class="grid-2" style="margin-bottom:14px">
          <div class="ccs-card">
            <div class="ccs-card-head">
              <div>
                <div class="ccs-card-title">${chartIcon('', metric.glyph)}${metric.label}趋势（${state.usagePeriod === 'today' ? esc(todayStr) : esc(historyLabels[state.usagePeriod])}）</div>
                  <div class="muted-sm">悬停查看各时段精确数值与均值参考线</div>
              </div>
              <span class="chip route mono">${trend.length ? `峰值 ${metric.format(Math.max(...trend))}` : '暂无数据'}</span>
            </div>
              <div id="ec-usage-trend" class="bnt-echart" style="height:228px"></div>
          </div>
          <div class="ccs-card">
            <div class="ccs-card-head">
              <div>
                <div class="ccs-card-title">${chartIcon('', 'grid-3x3')}${metric.label}热力矩阵</div>
                <div class="muted-sm">${esc(an.heatmap_matrix?.title_range || '随上方指标和日期范围联动')}</div>
              </div>
              <div class="iheat-legend">
                <span>低</span>
                <i class="iheat-swatch" style="background:var(--heat-0);border:1px solid var(--border)"></i>
                <i class="iheat-swatch" style="background:color-mix(in srgb, ${metric.color} 18%, var(--bg-card))"></i>
                <i class="iheat-swatch" style="background:color-mix(in srgb, ${metric.color} 40%, var(--bg-card))"></i>
                <i class="iheat-swatch" style="background:color-mix(in srgb, ${metric.color} 68%, var(--bg-card))"></i>
                <i class="iheat-swatch" style="background:${metric.color}"></i>
                <span>高</span>
              </div>
            </div>
            ${renderInteractiveUsageHeatmap(an, metric)}
          </div>
        </div>

        <div class="grid-2" style="margin-bottom:10px">
          <div class="ccs-card">
            <div class="ccs-card-head"><div class="ccs-card-title">${chartIcon('', 'server')}按供应商统计</div></div>
            ${svgBarList(byProv, 8)}
          </div>
          <div class="ccs-card">
            <div class="ccs-card-head"><div class="ccs-card-title">${chartIcon('', 'cpu')}按模型统计</div></div>
            ${svgBarList(byModel, 8)}
          </div>
        </div>

        <details class="ccs-card" data-fold="usage-details">
          <summary class="ccs-card-title">用量与报错明细</summary>
          <div class="segmented usage-detail-tabs" aria-label="用量明细">
            ${[['usage', '模型用量与缓存'], ['model', '模型报错率'], ['provider', '供应商报错率'], ['cache', '缓存设置']].map(([key, label]) =>
              `<button type="button" class="seg-btn ${state.usageDetailsView === key ? 'active' : ''}" aria-pressed="${state.usageDetailsView === key}" data-usage-detail="${key}">${label}</button>`).join('')}
          </div>
          <div data-usage-panel="cache" ${state.usageDetailsView === 'cache' ? '' : 'hidden'}>
        <div class="cache-opt-bar">
          <div>
            <div style="font-weight:600;font-size:13px;display:flex;align-items:center;gap:6px">${chartIcon('', 'zap')}21003 缓存命中率实时优化引擎（当前 ${usageCacheDetail(s)}）</div>
            <div class="muted-sm" style="margin-top:2px">
              Gemini 防误压缩阈值已升至 ${cOpt.fandai_threshold_mb || 3.2} MB + 同图哈希稳定编码${lowCache.length ? ` · 待提效低命中模型：${lowCache.map((m) => `${m.model}(${m.cache_hit_rate}%)`).join('、')}` : ''}
            </div>
          </div>
          <div class="cache-opt-toggles">
            <button type="button" class="cache-opt-pill ${cOpt.prompt_cache_key_enabled ? 'on' : ''}" data-cache-opt="prompt_cache_key_enabled" data-val="${cOpt.prompt_cache_key_enabled ? '0' : '1'}">${cOpt.prompt_cache_key_enabled ? '✓' : '○'} 会话 prompt_cache_key 稳态锚点</button>
            <button type="button" class="cache-opt-pill ${cOpt.anthropic_cache_control_enabled ? 'on' : ''}" data-cache-opt="anthropic_cache_control_enabled" data-val="${cOpt.anthropic_cache_control_enabled ? '0' : '1'}">${cOpt.anthropic_cache_control_enabled ? '✓' : '○'} Qwen/Claude/MiniMax 缓存断点自动注入</button>
            <button type="button" class="cache-opt-pill ${cOpt.session_sticky_account ? 'on' : ''}" data-cache-opt="session_sticky_account" data-val="${cOpt.session_sticky_account ? '0' : '1'}">${cOpt.session_sticky_account ? '✓' : '○'} ChatGPT OAuth 会话粘性锁号</button>
          </div>
        </div>
          </div>
          <div data-usage-panel="model" ${state.usageDetailsView === 'model' ? '' : 'hidden'}>${svgBarList(errBarModels, 8)}</div>
          <div data-usage-panel="provider" ${state.usageDetailsView === 'provider' ? '' : 'hidden'}>${svgBarList(errBarProvs, 8)}</div>
          <div data-usage-panel="usage" ${state.usageDetailsView === 'usage' ? '' : 'hidden'}>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>模型</th><th>通道</th><th>请求 / 报错</th><th>报错率</th><th>输入</th><th>输出</th><th>缓存读取</th><th>缓存命中率</th><th>首字/速度</th><th>费用</th></tr></thead>
              <tbody>
                ${rawModels.map((x) => {
                  const mErr = typeof x.error_rate === 'number' ? x.error_rate : (x.requests ? Number(((100 * (x.errors || 0)) / x.requests).toFixed(1)) : 0);
                  return `
                  <tr>
                    <td class="mono" style="font-weight:600"><span class="chart-row-label">${chartIcon(aiBrandIcon(x.model), 'cpu')}${esc(x.model)}</span></td>
                    <td class="muted-sm">${esc(x.providers || '--')}</td>
                    <td class="mono">${fmtNum(x.requests || 0)} / <span style="color:${(x.errors || 0) > 0 ? 'var(--danger)' : 'var(--text-3)'}">${x.errors || 0}</span></td>
                    <td><span class="chip ${mErr >= 5 ? 'danger' : mErr >= 2 ? 'warning' : 'success'} mono">${mErr.toFixed(1)}%</span></td>
                    <td class="mono">${fmtCompact(x.new_input || 0)}</td>
                    <td class="mono">${fmtCompact(x.output || 0)}</td>
                    <td class="mono">${Number.isFinite(x.cache_read) ? fmtCompact(x.cache_read) : '—'}</td>
                    <td><span class="chip ${(x.cache_hit_rate || 0) >= 60 ? 'success' : (x.cache_hit_rate || 0) > 0 ? 'route' : ''}">${usageCacheDetail(x)}</span></td>
                    <td class="mono muted-sm">${x.avg_ttft_s ?? '--'}s · ${x.avg_speed_tps ?? '--'} t/s</td>
                    <td class="mono" style="font-weight:600">${Number.isFinite(x.cost_usd) ? fmtMoney(x.cost_usd) : '—'}</td>
                  </tr>
                `;
                }).join('')}
              </tbody>
            </table>
          </div>
          </div>
        </details>
      `;
    } else if (sub === 'mcp') {
      pageTitle = '接口调度中心';
      pageSub = '左选 Agent，右点接口胶囊即可一键启用或取消接入';
      pageIcon = 'network';
      headerAction = '';
      const mcps = ccs.mcp_servers || [];
      const kw = (state.mcpSearch || '').trim().toLowerCase();
      const filteredMcps = mcps.filter((m) => !kw || `${m.name} ${m.id} ${m.command_line} ${m.description}`.toLowerCase().includes(kw));
      const cols = (ccs.agent_columns || []).filter((c) => ['enabled_codex', 'enabled_hermes', 'enabled_claude', 'enabled_opencode', 'enabled_pi', 'enabled_workbuddy', 'enabled_dsh', 'enabled_gemini'].includes(c.col));
      const colCounts = {};
      cols.forEach((c) => { colCounts[c.col] = mcps.filter((m) => Boolean(m.agents && m.agents[c.col])).length; });
      bodyHtml = `
        ${window.FleetDispatchCenter ? window.FleetDispatchCenter.render(
          state.dispatchState,
          { selectedAgent: state.dispatchSelectedAgent, filter: state.dispatchFilter, query: state.dispatchQuery, drawer: state.dispatchDrawer },
          state.dispatchSyncBundle
        ) : ''}
        <details style="margin-top:16px">
          <summary class="muted-sm" style="cursor:pointer;padding:6px 2px">展开原始客户端 MCP 对照表（${mcps.length} 项）</summary>
          <div class="ccs-section-head" style="margin:10px 0 12px">
            <input class="input" id="inp-mcp-search" value="${esc(state.mcpSearch)}" placeholder="搜索名称、命令或地址…" style="max-width:300px" />
            <span class="muted-sm">共 ${filteredMcps.length} / ${mcps.length} 个 MCP</span>
          </div>
          <div class="ccs-card hidden" id="mcp-add-form" style="margin-bottom:14px">
          <div class="ccs-card-head"><div class="ccs-card-title">新增 / 更新 MCP 工具</div></div>
          <div class="grid-4">
            <input class="input" id="mcp-new-id" placeholder="名称/ID（如 my-mcp）" />
            <select class="select" id="mcp-new-type"><option value="stdio">本地命令 (stdio)</option><option value="http">远程地址 (HTTP/SSE)</option></select>
            <input class="input" id="mcp-new-cmd" placeholder="命令或 URL（如 python3 / https://...）" />
            <input class="input" id="mcp-new-args" placeholder="命令参数（空格分隔）" />
          </div>
          <div style="margin-top:8px;display:flex;gap:8px;justify-content:flex-end">
            <button class="btn sm" id="btn-mcp-add-cancel">取消</button>
            <button class="btn sm primary" id="btn-mcp-add-submit">保存 MCP</button>
          </div>
        </div>
        <div class="table-wrap">
          <table class="ccs-matrix-table">
            <thead>
              <tr>
                <th>名称与运行命令</th>
                ${cols.map((c) => `<th><div class="ccs-col-head">${AGENT_ICON_MAP[c.col] ? `<img src="${AGENT_ICON_MAP[c.col]}" alt="" onerror="this.style.display='none'" />` : ''}<span>${esc(c.label)}</span><span class="mono" style="color:var(--action-text)">${colCounts[c.col]}</span></div></th>`).join('')}
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              ${filteredMcps.map((m) => `
                <tr>
                  <td>
                    <div style="display:flex;align-items:center;gap:6px"><span class="dot ${m.enabled_count > 0 ? 'ok' : 'muted'}"></span><strong style="font-size:13px">${esc(m.name || m.id)}</strong></div>
                    <div class="ccs-cmd-line" title="${esc(m.command_line || m.description || '')}">${esc(m.command_line || m.description || m.id)}</div>
                  </td>
                  ${cols.map((c) => {
                    const on = Boolean(m.agents && m.agents[c.col]);
                    return `<td><button class="ccs-chk ${on ? 'on' : ''}" data-matrix="mcp_servers" data-id="${esc(m.id)}" data-col="${esc(c.col)}" data-val="${on ? '0' : '1'}" aria-pressed="${on}" ${native ? 'disabled' : ''} title="${esc(c.label)}${native ? ' · 当前状态，只读' : ''}">${on ? '<i data-lucide="check"></i>' : ''}</button></td>`;
                  }).join('')}
                  <td><button class="ccs-icon-btn danger" data-del-mcp="${esc(m.id)}" ${native ? 'disabled title="请在工具所属客户端移除"' : 'title="删除该 MCP"'}><i data-lucide="trash-2"></i></button></td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
        </details>
      `;
    } else if (sub === 'skills') {
      const skills = [
        ...(state.bookSkills?.skills || ccs.skills || []).map(skill => ({ ...skill, host: 'book' })),
        ...(state.miniSkills?.ok ? state.miniSkills.rows.map(skill => ({ ...skill, host: 'mini' })) : []),
      ];
      const inventory = state.bookSkills?.skill_inventory || ccs.skill_inventory;
      const repos = ccs.skill_repos || [];
      const scopeNames = { book: 'MacBook', mini: 'Mac mini', shared: '共享技能', codex: 'Codex', dsh: 'DeepSeek 工作台', hermes: 'Hermes',
        claude: 'Claude Code', workbuddy: 'WorkBuddy', cursor: 'Cursor', codebuddy: 'CodeBuddy',
        gemini: 'Gemini CLI', opencode: 'OpenCode', magpie: 'Magpie' };
      const sourcesOf = skill => [skill.host, ...(skill.sources || []), ...(skill.in_library ? ['magpie'] : [])];
      const counts = new Map();
      for (const skill of skills) {
        for (const source of sourcesOf(skill)) counts.set(source, (counts.get(source) || 0) + 1);
      }
      const kw = state.skillSearch.trim().toLowerCase();
      const filtered = skills.filter(skill => (state.skillFilter === 'all' || sourcesOf(skill).includes(state.skillFilter)) &&
        (!kw || [skill.name, skill.description, skill.directory].some(value => value?.toLowerCase().includes(kw))));
      const pageSize = 24;
      const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
      const page = Math.min(state.skillPage, pages - 1);
      const pageRows = filtered.slice(page * pageSize, (page + 1) * pageSize);
      pageTitle = '技能库';
      pageSub = inventory
        ? `MacBook ${fmtNum(inventory.installed)} 项 · Mac mini ${state.miniSkills?.ok ? `${fmtNum(state.miniSkills.rows.length)} 项${state.miniSkills.sampled_at ? `（更新于 ${esc(state.miniSkills.sampled_at)}）` : ''}` : '暂不可读'} · 按设备或目录筛选`
        : '浏览技能名称和所在目录';
      pageIcon = 'sparkles';
      bodyHtml = `
        <div class="bnt-card" style="margin-bottom:14px">
          <div class="bnt-card-head">
            <div class="bnt-card-title"><i data-lucide="layout-grid" style="width:15px;height:15px"></i>技能目录分布</div>
            <span class="mono muted-sm">共 ${fmtNum(skills.length)} 项技能</span>
          </div>
          <div id="ec-skills-treemap" class="bnt-echart" style="height:135px"></div>
        </div>
        <section class="ccs-card skill-library" aria-label="技能列表">
          <div class="skill-library-tools">
            <label class="skill-library-control">搜索技能
              <input class="input" id="inp-skill-search" type="text" inputmode="search" value="${esc(state.skillSearch)}" placeholder="名称或说明" />
            </label>
            <label class="skill-library-control">所在目录
              <select class="input" id="sel-skill-source">
                <option value="all">全部 (${skills.length})</option>
                ${Object.entries(scopeNames).filter(([key]) => counts.has(key)).map(([key, label]) =>
                  `<option value="${key}" ${state.skillFilter === key ? 'selected' : ''}>${esc(label)} (${counts.get(key)})</option>`).join('')}
              </select>
            </label>
            <span class="muted-sm skill-library-count" role="status">匹配 ${fmtNum(filtered.length)} 项</span>
          </div>
          ${pageRows.length ? `
            <ul class="skill-library-results">
              ${pageRows.map(skill => `
                <li class="skill-library-item">
                  <div>
                    <h3>${esc(skill.name || skill.directory)}</h3>
                    ${skill.description ? `<p>${esc(skill.description)}</p>` : ''}
                  </div>
                  <div class="skill-library-sources" aria-label="所在目录">
                    ${sourcesOf(skill).map(source => `<span class="chip outline">${esc(scopeNames[source] || source)}</span>`).join('')}
                  </div>
                </li>
              `).join('')}
            </ul>` : `
            <div class="skill-library-empty muted-sm">${skills.length ? '没有匹配技能，换个关键词或目录试试。'
              : inventory ? '暂未找到已安装的技能目录。' : '技能索引暂不可用。'}</div>`}
          ${pages > 1 ? `<div class="skill-library-pager">
            <button type="button" class="btn sm" data-skill-page="${page - 1}" ${page === 0 ? 'disabled' : ''}>上一页</button>
            <span class="muted-sm">第 ${page + 1} / ${pages} 页</span>
            <button type="button" class="btn sm" data-skill-page="${page + 1}" ${page === pages - 1 ? 'disabled' : ''}>下一页</button>
          </div>` : ''}
        </section>
        ${repos.length ? `
          <details class="ccs-card" style="margin-top:12px">
            <summary>技能仓库（${repos.length}）</summary>
            <div class="row-list">${repos.map(repo => `
              <div class="row-item">
                <span>${esc(repo.owner)}/${esc(repo.name)}</span>
                <button type="button" class="switch ${repo.enabled ? 'on' : ''}" data-toggle-repo
                  data-owner="${esc(repo.owner)}" data-name="${esc(repo.name)}" data-val="${repo.enabled ? '0' : '1'}"
                  aria-label="${esc(repo.name)}" aria-pressed="${!!repo.enabled}" ${native ? 'disabled' : ''}></button>
              </div>`).join('')}</div>
          </details>` : ''}
      `;
    } else if (sub === 'pricing') {
      pageTitle = '全部模型单价、缓存命中与提示词';
      pageSub = `已加载全部 ${(ccs.model_pricing || []).length} 个模型（输入/输出/缓存读取/缓存写入单价 + 30天真实缓存命中率）`;
      pageIcon = 'tags';
      headerAction = addPriceButton();
      const allPricing = ccs.model_pricing || [];
      const usage30 = ccs.model_usage_30d || {};
      const prompts = ccs.prompts || [];
      const slots = ccs.claude_desktop_slots || {};
      const kw = (state.priceSearch || '').trim().toLowerCase();
      const vend = state.priceVendor || 'all';
      const filteredPricing = allPricing.filter((m) => {
        const idl = String(m.model_id || '').toLowerCase();
        if (vend === 'used' && !usage30[m.model_id]) return false;
        if (vend !== 'all' && vend !== 'used' && !idl.includes(vend)) return false;
        return !kw || idl.includes(kw) || String(m.display_name || '').toLowerCase().includes(kw);
      });
      const sortedPricing = [...filteredPricing].sort((a, b) => {
        const ua = (usage30[a.model_id]?.requests || 0);
        const ub = (usage30[b.model_id]?.requests || 0);
        if (ua !== ub) return ub - ua;
        return String(a.model_id).localeCompare(String(b.model_id));
      });
      const priceLimit = (state.priceShowAll || kw || vend !== 'all') ? sortedPricing.length : 60;
      const shownPricing = sortedPricing.slice(0, priceLimit);
      bodyHtml = `
        ${native ? '<p class="muted-sm">Magpie 当前未向中控台提供可编辑的模型单价。已发布的参考价格可在多维工作台查看。</p>' : ''}
        <div class="ccs-card hidden" id="price-add-form" style="margin-bottom:14px">
          <div class="ccs-card-head"><div class="ccs-card-title">新增 / 覆盖模型单价（USD / 百万 Token）</div></div>
          <div class="grid-4">
            <input class="input" id="pr-new-id" placeholder="模型 ID（如 gemini-4-neon）" />
            <input class="input" id="pr-new-in" type="number" step="0.01" placeholder="输入单价 $" />
            <input class="input" id="pr-new-out" type="number" step="0.01" placeholder="输出单价 $" />
            <input class="input" id="pr-new-cr" type="number" step="0.01" placeholder="缓存读取单价 $" />
          </div>
          <div style="margin-top:8px;display:flex;gap:8px;align-items:center;justify-content:space-between">
            <input class="input" id="pr-new-cc" type="number" step="0.01" placeholder="缓存写入单价 $（可选）" style="width:220px" />
            <div style="display:flex;gap:6px">
              <button class="btn sm" id="btn-price-add-cancel">取消</button>
              <button class="btn sm primary" id="btn-price-add-submit">保存单价</button>
            </div>
          </div>
        </div>

        <div class="ccs-card" style="margin-bottom:14px">
          <div class="ccs-card-head" style="flex-wrap:wrap;gap:8px">
            <div class="ccs-card-title">${chartIcon('', 'tag')}模型单价（美元 / 百万 Token）</div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
              <input class="input" id="inp-price-search" value="${esc(state.priceSearch)}" placeholder="搜索模型名…" style="width:200px" />
              <div class="segmented">
                ${[['all', `全部(${allPricing.length})`], ['used', '已用过'], ['gemini', 'Gemini'], ['deepseek', 'DeepSeek'], ['gpt', 'GPT'], ['claude', 'Claude'], ['qwen', 'Qwen'], ['glm', 'GLM'], ['kimi', 'Kimi'], ['minimax', 'MiniMax']]
                  .map(([k, lb]) => `<button class="seg-btn ${vend === k ? 'active' : ''}" data-price-vendor="${k}">${lb}</button>`)
                  .join('')}
              </div>
            </div>
          </div>
          <div class="table-wrap" style="max-height:460px;overflow-y:auto">
            <table class="data-table">
              <thead><tr><th>模型 ID</th><th>输入 $/1M</th><th>输出 $/1M</th><th>缓存读取 $/1M</th><th>缓存写入 $/1M</th><th>30天缓存命中</th><th>30天请求/费用</th><th>操作</th></tr></thead>
              <tbody>
                ${shownPricing.map((m) => {
                  const u = usage30[m.model_id];
                  return `
                    <tr>
                      <td class="mono" style="font-weight:${u ? 600 : 400}"><span class="chart-row-label">${chartIcon(aiBrandIcon(m.model_id), 'cpu')}${esc(m.model_id)}</span></td>
                      <td class="mono">$${esc(m.input_cost_per_million)}</td>
                      <td class="mono">$${esc(m.output_cost_per_million)}</td>
                      <td class="mono">$${esc(m.cache_read_cost_per_million ?? '0')}</td>
                      <td class="mono">$${esc(m.cache_creation_cost_per_million ?? '0')}</td>
                      <td>${u ? `<span class="chip ${u.cache_hit_rate >= 60 ? 'success' : u.cache_hit_rate > 0 ? 'route' : ''}">${u.cache_hit_rate}%</span>` : '<span class="muted-sm">--</span>'}</td>
                      <td class="mono muted-sm">${u ? `${fmtNum(u.requests)}次 · ${fmtMoney(u.cost_usd)}` : '--'}</td>
                      <td style="white-space:nowrap">
                        <button class="ccs-icon-btn" data-edit-price="${esc(m.model_id)}" data-in="${esc(m.input_cost_per_million)}" data-out="${esc(m.output_cost_per_million)}" data-cr="${esc(m.cache_read_cost_per_million ?? '0')}" data-cc="${esc(m.cache_creation_cost_per_million ?? '0')}" title="编辑四项单价"><i data-lucide="pencil"></i></button>
                        <button class="ccs-icon-btn danger" data-del-price="${esc(m.model_id)}" title="删除"><i data-lucide="trash-2"></i></button>
                      </td>
                    </tr>
                  `;
                }).join('')}
              </tbody>
            </table>
          </div>
          ${sortedPricing.length > shownPricing.length ? `
            <div style="margin-top:10px;display:flex;justify-content:center">
              <button class="btn sm" id="btn-price-show-all">展开全部 ${sortedPricing.length} 个模型（当前显示前 ${shownPricing.length} 个常用模型）</button>
            </div>
          ` : ''}
        </div>

        <div class="grid-2">
          <div class="ccs-card">
            <div class="ccs-card-head"><div class="ccs-card-title">Claude Desktop 模型槽位映射（${Object.keys(slots).length}）</div></div>
            <div class="row-list">
              ${Object.entries(slots).map(([k, v]) => `
                <div class="row-item">
                  <span class="mono" style="font-size:12px">${esc(k)}</span>
                  <div style="display:flex;gap:6px;align-items:center">
                    <input class="input mono" data-slot-input="${esc(k)}" value="${esc(v)}" style="width:155px;height:26px;font-size:12px" />
                    <button class="btn sm" data-save-slot="${esc(k)}">保存</button>
                  </div>
                </div>
              `).join('')}
            </div>
          </div>
          <div class="ccs-card">
            <div class="ccs-card-head"><div class="ccs-card-title">系统提示词（${prompts.length}）</div></div>
            <div style="display:flex;flex-direction:column;gap:8px;margin-bottom:14px">
              <input class="input" id="prompt-name" placeholder="提示词名称" />
              <textarea class="textarea" id="prompt-content" placeholder="输入提示词正文…"></textarea>
              <button class="btn sm primary" id="btn-save-prompt">保存到网关库</button>
            </div>
            <div class="ccs-stack">
              ${prompts.map((pr) => `<div class="ccs-row-card" style="min-height:48px"><div class="ccs-row-body"><div class="ccs-row-top"><h3 class="ccs-row-title">${esc(pr.name)}</h3><span class="chip">${esc(pr.app_type)}</span></div><div class="ccs-row-sub">${esc((pr.content || '').slice(0, 80))}</div></div><button class="ccs-icon-btn danger" data-del-prompt="${esc(pr.id)}" data-app="${esc(pr.app_type)}" title="删除"><i data-lucide="trash-2"></i></button></div>`).join('')}
            </div>
          </div>
        </div>
      `;
    } else if (sub === 'logs') {
      pageTitle = '请求与异常';
      pageSub = '查看真实网关回执，向下管理代理和保护规则';
      pageIcon = 'scroll-text';
      const pcfgs = ccs.proxy_configs || [];
      const mp = state.magpie || {};
      const mpCfg = mp.config || {};
      const pm = mpCfg.privacy_masking || {};
      const sg = mpCfg.stall_guard || {};
      const ca = mpCfg.cache_affinity || {};
      const ms = mp.masking_stats || {};
      bodyHtml = `
        <div class="bnt-grid-2" style="margin-bottom:14px">
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title"><i data-lucide="timer" style="width:15px;height:15px"></i>请求耗时分位分布</div><span class="muted-sm">近 120 条真实回执</span></div>
            <div id="ec-gw-latency" class="bnt-echart" style="height:180px"></div>
          </div>
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title"><i data-lucide="shield-check" style="width:15px;height:15px"></i>HTTP 状态码健康分布</div><span class="muted-sm">2xx / 4xx / 5xx</span></div>
            <div id="ec-gw-status-pie" class="bnt-echart" style="height:180px"></div>
          </div>
        </div>
        ${routeConsoleHtml()}
        <details class="ccs-card" data-fold="request-diagnostics">
          <summary class="ccs-card-title">请求链路诊断</summary>
          <div id="mp-trace-explorer-slot">${renderMagpieTraceExplorer(mp.native_features || {}, { showFilters: true })}</div>
        </details>
        <details class="ccs-card" style="margin-top:8px">
          <summary class="ccs-card-head" style="cursor:pointer;margin-bottom:0;list-style:none">
            <div class="ccs-card-title">高级保护与代理策略（脱敏 · 防卡死 · 熔断）</div>
            <span class="muted-sm">点击展开配置</span>
          </summary>
          <div style="margin-top:10px">
        <!-- Magpie Privacy Masking Particle Flow + Stall Guard -->
        <div class="ccs-card" style="margin-bottom:14px">
          <div class="ccs-card-head" style="flex-wrap:wrap;gap:8px">
            <div>
              <div class="ccs-card-title">本机隐私脱敏粒子滤核（请求离机前脱敏，回复原样还原，原值永不落盘）</div>
              <div class="muted-sm">累计拦截 ${fmtNum(ms.total_masked || 0)} 处敏感值 · 规则覆盖 API Key / Bearer / 私钥 / 密码 / 邮箱 / 手机号 / 身份证</div>
            </div>
            <div style="display:flex;align-items:center;gap:10px">
              <span class="chip ${pm.enabled ? 'success' : ''}">${pm.enabled ? '脱敏引擎运行中' : '当前已关闭（可随时开启）'}</span>
              <button type="button" class="switch ${pm.enabled ? 'on' : ''}" id="sw-mp-mask-enabled" title="开启或关闭本机脱敏"></button>
            </div>
          </div>
          <div id="pf-masking" style="margin-bottom:12px"></div>
          <div class="grid-3" style="margin-bottom:12px">
            <div class="row-item" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px">
              <div><div style="font-weight:600;font-size:12px">机密密钥脱敏</div><div class="muted-sm">API Key / Token / 私钥 / 密码</div></div>
              <button type="button" class="switch ${pm.mask_secrets !== false ? 'on' : ''}" data-mp-pm-toggle="mask_secrets"></button>
            </div>
            <div class="row-item" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px">
              <div><div style="font-weight:600;font-size:12px">个人隐私脱敏</div><div class="muted-sm">邮箱 / 手机号 / 身份证号</div></div>
              <button type="button" class="switch ${pm.mask_personal !== false ? 'on' : ''}" data-mp-pm-toggle="mask_personal"></button>
            </div>
            <div class="row-item" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px">
              <div><div style="font-weight:600;font-size:12px">命中动作</div><div class="muted-sm">脱敏换回 / 仅提醒 / 拦截</div></div>
              <select class="mp-mode-select" id="sel-mp-mask-mode">
                <option value="mask" ${(pm.mode || 'mask') === 'mask' ? 'selected' : ''}>本机脱敏并还原</option>
                <option value="alert" ${pm.mode === 'alert' ? 'selected' : ''}>仅提醒不改写</option>
                <option value="block" ${pm.mode === 'block' ? 'selected' : ''}>直接拦截离机</option>
              </select>
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <input class="input mono" id="inp-mp-mask-sample" style="flex:1;min-width:260px" placeholder="试一试：粘贴含 sk-xxxx、邮箱或手机号的测试文本，查看厂商实际收到内容…" value="示例邮箱 demo@example.invalid，示例字段 CODE_SAMPLE" />
            <button type="button" class="btn sm primary" id="btn-mp-mask-test">试一试脱敏效果</button>
          </div>
          ${state.maskPreview ? `
            <div style="margin-top:8px;padding:9px 12px;border-radius:8px;background:var(--bg-subtle);border:1px solid var(--border)">
              <div class="muted-sm" style="margin-bottom:4px">厂商实际看到的内容（已替换 ${state.maskPreview.count} 处，回复时自动换回原值）：</div>
              <div class="mono" style="font-size:12px;word-break:break-all">${esc(state.maskPreview.masked)}</div>
            </div>
          ` : ''}
        </div>

        <div class="ccs-card" style="margin-bottom:14px">
          <div class="ccs-card-head">
            <div class="ccs-card-title">Magpie 流式防卡死（Stall Guard）与提示词缓存粘性</div>
            <span class="chip success">按字节重置空闲超时 · 不误杀长思考流</span>
          </div>
          <div class="grid-3">
            <div class="row-item" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px">
              <div><div style="font-weight:600;font-size:12px">流式字节防卡死</div><div class="muted-sm">空闲超限自动切断改道</div></div>
              <button type="button" class="switch ${sg.enabled !== false ? 'on' : ''}" id="sw-mp-stall"></button>
            </div>
            <div class="row-item" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px">
              <div><div style="font-weight:600;font-size:12px">流空闲超时 (秒)</div><div class="muted-sm">每收到字节自动续命</div></div>
              <input class="input mono" id="inp-mp-stall-idle" type="number" style="width:70px;height:28px" value="${sg.stream_idle_timeout_s || 30}" />
            </div>
            <div class="row-item" style="border:1px solid var(--border);border-radius:8px;padding:8px 10px">
              <div><div style="font-weight:600;font-size:12px">提示词缓存粘性</div><div class="muted-sm">缓存命中 ≥${ca.min_cache_read_tokens || 512} 锁定同路</div></div>
              <button type="button" class="switch ${ca.enabled !== false ? 'on' : ''}" id="sw-mp-cache-aff"></button>
            </div>
          </div>
        </div>

        <div class="ccs-row-card tone-route" style="margin-bottom:14px">
          <div class="ccs-icon-box"><i data-lucide="server"></i></div>
          <div class="ccs-row-body">
            <div class="ccs-row-top">
              <h3 class="ccs-row-title">内置独立模型网关引擎（127.0.0.1:21003）</h3>
              <span class="chip ${eng.ok ? 'success' : 'warning'}">${eng.ok ? (eng.desktop_active ? '桌面入口已接管（反代 Gemini → 青岚 → ChatGPT 池 → DeepSeek）' : '备用引擎就绪') : '未启动'}</span>
            </div>
            <div class="ccs-row-sub">21003 负责四级容灾与 ChatGPT 本机 OAuth 池直出，3425 (Magpie) 负责零重试协议转换与账本，21002 负责双路出口熔断、确定性压图与青岚 token 校准</div>
          </div>
        </div>

        <div class="ccs-card" style="margin-bottom:14px">
          <div class="ccs-card-head"><div class="ccs-card-title">代理、故障转移与熔断策略（proxy_config）</div></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>应用</th><th>本地代理</th><th>自动容灾</th><th>日志记录</th><th>最大重试</th><th>首字超时(s)</th><th>熔断失败阈值</th><th>恢复冷却(s)</th></tr></thead>
              <tbody>
                ${pcfgs.map((pc) => `
                  <tr>
                    <td class="mono" style="font-weight:600">${esc(pc.app_type)}</td>
                    <td><button class="switch ${pc.enabled ? 'on' : ''}" data-pc-toggle="${esc(pc.app_type)}" data-field="enabled" data-val="${pc.enabled ? '0' : '1'}"></button></td>
                    <td><button class="switch ${pc.auto_failover_enabled ? 'on' : ''}" data-pc-toggle="${esc(pc.app_type)}" data-field="auto_failover_enabled" data-val="${pc.auto_failover_enabled ? '0' : '1'}"></button></td>
                    <td><button class="switch ${pc.enable_logging ? 'on' : ''}" data-pc-toggle="${esc(pc.app_type)}" data-field="enable_logging" data-val="${pc.enable_logging ? '0' : '1'}"></button></td>
                    <td><input class="input mono" style="width:62px;height:26px" type="number" value="${pc.max_retries}" data-pc-num="${esc(pc.app_type)}" data-field="max_retries" /></td>
                    <td><input class="input mono" style="width:72px;height:26px" type="number" value="${pc.streaming_first_byte_timeout}" data-pc-num="${esc(pc.app_type)}" data-field="streaming_first_byte_timeout" /></td>
                    <td><input class="input mono" style="width:62px;height:26px" type="number" value="${pc.circuit_failure_threshold}" data-pc-num="${esc(pc.app_type)}" data-field="circuit_failure_threshold" /></td>
                    <td><input class="input mono" style="width:72px;height:26px" type="number" value="${pc.circuit_timeout_seconds}" data-pc-num="${esc(pc.app_type)}" data-field="circuit_timeout_seconds" /></td>
                  </tr>
                `).join('')}
              </tbody>
            </table>
          </div>
        </div>
          </div>
        </details>
      `;
    }

    return `
      ${pageHeader(pageIcon, pageTitle, pageSub, headerAction)}
      <div class="ccs-body">
        ${bodyHtml}
      </div>
    `;
  }

  // =========================================================================
  // TAB 4: STOCK & QUANT
  // =========================================================================
  function renderCodexMining(job) {
    if (!job?.model) return '';
    const phases = {loading_history:'核对历史表达式', loading_panel:'加载面板', proposing:'并发提案',
      proposals_received:'提案已返回', evaluating:'回测中', wave_complete:'本批已结算', finished:'已收尾', failed:'已中断'};
    const stale = job.running && (!job.source_online || Date.now()/1000 - job.updated > 300);
    const status = stale ? '等待 Mini 更新' : phases[job.phase] || '等待回执';
    const stamp = new Date(job.updated * 1000).toLocaleTimeString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false});
    const names = {track_full_cycle_mf:'全周期多因子', track_bull_alpha:'牛市进攻', track_chop_rotation:'震荡轮动',
      track_bear_defense:'熊市防守', track_smallcap_qual:'小盘质量', track_free_strategy:'自由策略'};
    const rows = Object.entries(names).map(([id, name]) => {
      const t = job.tracks?.[id] || {};
      return `<tr><td>${name}</td><td class="mono">${fmtNum(t.proposed)}</td><td class="mono">${fmtNum(t.evaluated)}</td><td class="mono">${fmtNum(t.pass)}</td></tr>`;
    }).join('');
    const channels = Object.entries(job.channels || {}).map(([model, channel]) => {
      const blocked = {access_denied:'未取得推理权限',unverified:'等待实测',rate_limit:'通道限流',timeout:'本次请求超时',channel_unavailable:'通道暂不可用'};
      let activity = blocked[channel.state] || `本批 ${fmtNum(job.lanes_by_model?.[model])} 路`;
      if (channel.retry_after) {
        const when = new Date(channel.retry_after*1000);
        activity = when > new Date()
          ? '额度等待 · ' + when.toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false}) + ' 起单路复验'
          : job.phase === 'proposing' && job.lanes_by_model?.[model] ? '单路复验中' : '等待下一批复验';
      }
      const peak = job.peak_by_model?.[model] ?? channel.route_peak;
      const current = channel.route_peak != null && peak > channel.route_peak ? `（当前线路 ${channel.route_peak}）` : '';
      const line = `${activity} · 实测峰值 ${fmtNum(peak)} 路${current} · 回测 ${fmtNum(channel.evaluated)} 个 · 自由原案 ${fmtNum(channel.free_strategies)} 份`;
      const harness = channel.harness ? ` · ${esc(channel.harness)}` : '';
      return `<span>${esc(model)} / ${esc(channel.effort)}${harness} <b>${line}</b></span>`;
    }).join('');
    return `<section id="codex-night-mining" class="ccs-card" style="margin-bottom:14px">
      <header class="ccs-card-head"><div class="ccs-card-title">${chartIcon('/assets/icons/quant.png')}夜间因子与自由策略挖掘</div><span class="chip ${stale ? 'warn' : 'direct'}">${status}</span></header>
      <div class="ev-facts"><span>去重提案 <b>${fmtNum(job.unique_proposals)}</b></span><span>已回测 <b>${fmtNum(job.evaluated)}</b></span><span>通过审核 <b>${fmtNum(job.verdicts?.PASS)}</b></span><span>本批提案 <b>${fmtNum(job.lanes)} 路</b></span>
      <span>回测进程峰值 <b>${fmtNum(job.peak_workers)}</b></span><span>Mini 更新于 <b>${esc(stamp)}</b></span></div>
      ${channels ? `<div class="ev-facts">${channels}</div>` : ''}
      <div id="ec-quant-night-tracks" class="bnt-echart" style="height:185px;margin:8px 0 10px"></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>赛道</th><th>去重提案</th><th>已验真</th><th>PASS</th></tr></thead><tbody>${rows}</tbody></table></div>
    </section>`;
  }

  function renderQuant() {
    const q = state.quant;
    if (!q) return '<div class="loading-state">正在读取 A 股实时行情、0AMV 与全部因子库…</div>';
    const sources = q.sources || [];
    const swarm = q.factor_swarm || {};
    const swTotals = swarm.totals || {};
    const swBudget = swarm.budget || {};
    const swByModel = swarm.by_model || {};
    const fa = q.factor_audit || {};
    const turbo = q.turbo_engine || {};
    const runs = q.evolve_runs || [];
    const amvLive = q.amv_live || {};
    const amvPrev = (q.amv_state && q.amv_state.snapshots && (q.amv_state.snapshots.latest || q.amv_state.snapshots.previous)) || {};
    const amvCount = Number(q.amv_float_shares_count || amvPrev.active_stocks || 0);
    const amvDate = amvLive.trade_date || (q.amv_state && q.amv_state.float_share_latest_date) || amvPrev.trade_date || '';

    const libBars = Object.entries(fa.libraries || {}).map(([lb, cnt]) => ({
      label: lb,
      icon: '/assets/icons/factors.png',
      value: Number(cnt || 0),
      display: `${cnt} 因子`,
    }));
    const swarmBars = Object.entries(swByModel).map(([m, info]) => ({
      label: `${m}（${info.lanes || 0}路）`,
      icon: aiBrandIcon(m),
      glyph: 'cpu',
      value: Number(info.pass || 0),
      display: `PASS ${fmtNum(info.pass || 0)} / 评估 ${fmtNum(info.evaluated || 0)}`,
    }));

    const allFactors = fa.factors || [];
    const fkw = (state.factorSearch || '').trim().toLowerCase();
    const flib = state.factorLibFilter || 'all';
    const filteredFactors = allFactors.filter((f) => {
      if (flib !== 'all' && f.library !== flib) return false;
      return !fkw || `${f.name} ${f.id} ${f.expr} ${f.desc}`.toLowerCase().includes(fkw);
    });
    const topPassList = [...(turbo.top_pass || []), ...(swarm.top_wave_pass || [])].slice(0, 14);

    return `
      ${pageHeader(
        'trending-up',
        '股票实时行情与量化因子库',
        `${fmtNum(q.quotes_count)} 只实时标的 · ${fa.total_factors || 0} 个经典审计因子 · ${q.codex_mining?.model ? `Codex 已验真 ${fmtNum(q.codex_mining.evaluated)} 个` : `历史 35 路累计 PASS ${fmtNum(swTotals.pass || 0)} 个`}`,
        `<button class="btn sm action" id="btn-quant-evolve"><i data-lucide="sparkles"></i>一键触发量化自进化</button>`
      )}
      <div class="ccs-body bnt-page">
        <div class="bnt-kpi-strip">
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>A股实时行情 (8794)</span><span class="bnt-dot ${q.realtime_connected ? 'ok' : 'warn'}"></span></div>
            <div class="bnt-kpi-val mono">${fmtNum(q.quotes_count)} 只</div>
            <div class="bnt-kpi-sub">${q.realtime_connected ? '腾讯实时在线' : '离线'} · ${esc(q.minute_latest)}</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>活跃市值 (0AMV) 实时</span><span class="bnt-dot ok"></span></div>
            <div class="bnt-kpi-val mono">${amvLive.close ? fmtNum(Math.round(amvLive.close)) : fmtNum(amvCount)}</div>
            <div class="bnt-kpi-sub">标的 ${fmtNum(amvCount)} · ${amvLive.active_ratio ? `活跃比 ${(amvLive.active_ratio * 100).toFixed(1)}%` : esc(amvDate)}</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>经典审计因子库</span><span class="bnt-dot ok"></span></div>
            <div class="bnt-kpi-val mono">${fa.total_factors || 0} <span class="muted-sm" style="font-size:12px">/ ${fa.consistent_positive_alpha || 0} Alpha</span></div>
            <div class="bnt-kpi-sub">零前视检验 100% 通过（${Object.keys(fa.libraries || {}).length} 大库）</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>35 路多模型历史批次</span><span class="bnt-dot ${swarm.running ? 'ok' : 'warn'}"></span></div>
            <div class="bnt-kpi-val mono">${fmtNum(swTotals.pass || 0)} PASS</div>
            <div class="bnt-kpi-sub">共评估 ${fmtNum(swTotals.evaluated || 0)} · 第 ${swarm.wave || 0} 波 · 额度仅用 ${Number(swBudget.pct_used || 0).toFixed(1)}%</div>
          </div>
        </div>

        ${renderCodexMining(q.codex_mining)}

        <div class="bnt-card">
          <div class="bnt-card-head">
            <div class="bnt-card-title"><img class="bnt-ico" src="/assets/icons/quant.png" alt="" />行情与因子实时链路</div>
            <span class="chip ${q.realtime_connected ? 'success' : 'warning'}">${q.realtime_connected ? '实时拉取中' : '待核验'} · 第 ${swarm.wave || 0} 波</span>
          </div>
          <div id="ec-quant-topology"></div>
          <div class="mp-topo-health" style="margin-top:8px">
            <span class="mp-topo-health-label">数据源与对账</span>
            <span class="mp-topo-pill st-${q.realtime_connected ? 'ok' : 'warn'}"><span class="mp-topo-dot"></span><strong>8794 实时流</strong><span class="mono">${esc(q.minute_latest || '--')}</span><em>${q.realtime_connected ? '拉取中' : '空闲'}</em></span>
            <span class="mp-topo-pill st-${(state.overview?.mini?.stock?.realtime_hub?.feed?.last_postclose_reconcile_date || sources[0]?.latest) ? 'ok' : 'warn'}"><span class="mp-topo-dot"></span><strong>收盘对账</strong><span class="mono">${esc(state.overview?.mini?.stock?.realtime_hub?.feed?.last_postclose_reconcile_date || sources[0]?.latest || '--')}</span><em>已同步</em></span>
            <span class="mp-topo-pill st-${sources.length ? 'ok' : 'warn'}"><span class="mp-topo-dot"></span><strong>StockDB</strong><span class="mono">${sources.length} 路源</span><em>${esc(sources[0]?.latest || '--')}</em></span>
          </div>
        </div>


        <div class="bnt-grid-2">
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title"><i data-lucide="library" style="width:15px;height:15px"></i>经典因子库分布（${fa.total_factors || 0} 个）</div><span class="chip success">样本外验证</span></div>
            <div id="ec-quant-libs" class="bnt-echart" style="height:210px"></div>
          </div>
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title"><img class="bnt-ico" src="/assets/icons/macmini.png" alt="" />Mac mini 因子产出（已评估 ${fmtNum(swTotals.evaluated || 0)} 个）</div><span class="chip ${swarm.running ? 'success' : 'route'}">${swarm.running ? '挖掘运行中' : `第 ${swarm.wave || 0} 波完成`}</span></div>
            <div id="ec-quant-swarm" class="bnt-echart" style="height:185px"></div>
            <div class="muted-sm" style="margin-top:8px">Turbo 10核遗传引擎：已测 ${fmtNum(turbo.tested_total || 0)} · PASS ${fmtNum(turbo.pass_total || 0)}（${turbo.throughput_per_min || 0} 个/分）</div>
          </div>
        </div>

        <div class="bnt-card" style="margin-bottom:14px">
          <div class="bnt-card-head"><div class="bnt-card-title"><i data-lucide="scatter-chart" style="width:15px;height:15px"></i>经典因子样本外 IC × ICIR Alpha 分布图</div><span class="muted-sm">绿点=稳定正 Alpha · 气泡大小=多空收益</span></div>
          <div id="ec-quant-ic-scatter" class="bnt-echart" style="height:230px"></div>
        </div>

        <details class="ccs-card" style="margin-bottom:10px">
          <summary class="ccs-card-head" style="flex-wrap:wrap;gap:8px;cursor:pointer;margin-bottom:0;list-style:none">
            <div class="ccs-card-title">经典因子明细（${filteredFactors.length} / ${allFactors.length}）</div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
              <input class="input" id="inp-factor-search" value="${esc(state.factorSearch)}" placeholder="搜因子名或公式…" style="width:180px" />
              <div class="segmented">
                <button class="seg-btn ${flib === 'all' ? 'active' : ''}" data-factor-lib="all">全部</button>
                ${Object.keys(fa.libraries || {}).map((lb) => `<button class="seg-btn ${flib === lb ? 'active' : ''}" data-factor-lib="${esc(lb)}">${esc(lb.split(' ')[0])}</button>`).join('')}
              </div>
            </div>
          </summary>
          <div class="table-wrap" style="max-height:360px;overflow-y:auto;margin-top:8px">
            <table class="data-table">
              <thead><tr><th>因子名称</th><th>所属库</th><th>样本外 IC</th><th>样本外 ICIR</th><th>多空收益</th><th>Alpha</th><th>表达式</th></tr></thead>
              <tbody>
                ${filteredFactors.map((f) => `
                  <tr>
                    <td><div style="font-weight:600">${esc(f.name)}</div><div class="muted-sm">${esc(f.desc || '')}</div></td>
                    <td><span class="chip">${esc(f.library)}</span></td>
                    <td class="mono ${Number(f.ic_oos || 0) > 0 ? 'stk-up' : 'stk-down'}">${Number(f.ic_oos || 0).toFixed(4)}</td>
                    <td class="mono">${Number(f.icir_oos || 0).toFixed(2)}</td>
                    <td class="mono">${f.ls_oos_pct != null ? `${Number(f.ls_oos_pct).toFixed(2)}%` : '--'}</td>
                    <td><span class="chip ${f.consistent_alpha ? 'success' : ''}">${f.consistent_alpha ? '稳定正 Alpha' : '观察'}</span></td>
                    <td class="mono muted-sm" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(f.expr || '')}">${esc(f.expr || '')}</td>
                  </tr>
                `).join('')}
              </tbody>
            </table>
          </div>
        </details>

        <div class="grid-2">
          <details class="ccs-card">
            <summary class="ccs-card-head" style="cursor:pointer;margin-bottom:0;list-style:none"><div class="ccs-card-title">候选因子榜</div><span class="chip action">Top ${topPassList.length}</span></summary>
            <div class="table-wrap" style="max-height:340px;overflow-y:auto;margin-top:8px">
              <table class="data-table">
                <thead><tr><th>因子名</th><th>来源</th><th>样本外年化</th><th>夏普</th><th>最大回撤</th></tr></thead>
                <tbody>
                  ${topPassList.map((p) => `
                    <tr>
                      <td><div style="font-weight:600">${esc(p.name)}</div><div class="mono muted-sm" style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(p.expr || p.receipt_id || '')}">${esc(p.expr || p.ws_id || '')}</div></td>
                      <td><span class="chip outline">${esc(p.proposer || '--')}</span></td>
                      <td class="mono stk-up">${p.oos_cagr != null ? `${Number(p.oos_cagr).toFixed(1)}%` : '--'}</td>
                      <td class="mono">${p.oos_sharpe != null ? Number(p.oos_sharpe).toFixed(2) : '--'}</td>
                      <td class="mono muted-sm">${(p.oos_max_dd ?? p.oos_dd) != null ? `${Number(p.oos_max_dd ?? p.oos_dd).toFixed(1)}%` : '--'}</td>
                    </tr>
                  `).join('')}
                </tbody>
              </table>
            </div>
          </details>
        </div>
      </div>
    `;
  }

  // =========================================================================
  // TAB 5: AUTOMATIONS CENTER
  // =========================================================================
  function renderAutomations() {
    const au = state.automations;
    if (!au) return '<div class="loading-state">正在读取定时与消息触发任务…</div>';
    const transcription = state.overview?.mini?.transcription_progress;
    const transTasks = Array.isArray(transcription?.tasks) ? transcription.tasks : [];
    const transStage = { starting: '准备启动', preparing: '准备音频', transcribing: '语音转写', archiving: '写入归档', finished: '已结束' };
    const transState = { running: '处理中（最近回执）', completed: '已完成', failed: '失败', unknown: '结果未知' };
    const wf = au.weflow || {};
    const tasks = au.tasks || [];
    const filtered = tasks.filter((t) => {
      if (state.autoFilter === 'cron') return t.trigger_type === 'cron';
      if (state.autoFilter === 'event') return t.trigger_type === 'event';
      if (state.autoFilter === 'abnormal') return t.status === 'warn' || t.status === 'err';
      return true;
    }).sort((a, b) => Number(b.status === 'err') - Number(a.status === 'err') ||
      Number(b.status === 'warn') - Number(a.status === 'warn'));

    const lanes = [
      { title: 'Hermes 24h 总管家', sub: 'Mac mini 定时调度与系统巡检', icon: '/assets/icons/hermes.png', items: tasks.filter((t) => t.trigger_type === 'cron' && !/股票|收盘|因子|微信|夸克|常士杉/.test(t.name)).slice(0, 6) },
      { title: '微信 · 钉钉 · 飞书消息', sub: `WeFlow 5031 (${wf.ok ? '已通' : '待查'}) + 实时消息筛选与随口记事`, icon: '/assets/icons/wechat.png', items: tasks.filter((t) => /微信|钉钉|WeFlow|随口记事|语音备忘录/.test(t.name)).slice(0, 6) },
      { title: '股票与量化引擎', sub: '8794 实时行情 + StockDB 收盘对账', icon: '/assets/icons/stocks.png', items: tasks.filter((t) => /股票|收盘|行情|因子|StockDB|A股/.test(t.name)).slice(0, 6) },
      { title: '收藏转写与自进化', sub: 'B站 / 小红书 / 抖音 / 夸克 / YouTube / X', icon: '/assets/icons/obsidian.png', items: tasks.filter((t) => /夸克|B站|小红书|抖音|常士杉|进化|X动态|复盘/.test(t.name)).slice(0, 6) },
    ];

    return `
      ${pageHeader(
        'workflow',
        '自动化任务',
        `共 ${au.total} 项 · 待处理 ${au.abnormal_count} 项`,
        `
          <div class="segmented">
            <button class="seg-btn ${state.autoFilter === 'abnormal' ? 'active' : ''}" data-auto-filter="abnormal">异常 (${au.abnormal_count})</button>
            <button class="seg-btn ${state.autoFilter === 'all' ? 'active' : ''}" data-auto-filter="all">全部 (${au.total})</button>
            <button class="seg-btn ${state.autoFilter === 'cron' ? 'active' : ''}" data-auto-filter="cron">定时 (${au.cron_count})</button>
            <button class="seg-btn ${state.autoFilter === 'event' ? 'active' : ''}" data-auto-filter="event">消息触发 (${au.event_count})</button>
          </div>
        `
      )}
      <div class="ccs-body bnt-page">
        <div class="bnt-kpi-strip">
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>自动化任务总数</span><span class="bnt-dot ok"></span></div>
            <div class="bnt-kpi-val mono">${au.total || tasks.length}</div>
            <div class="bnt-kpi-sub">定时 ${au.cron_count || 0} 项 · 消息触发 ${au.event_count || 0} 项</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>运行健康状态</span><span class="bnt-dot ${au.abnormal_count ? 'warn' : 'ok'}"></span></div>
            <div class="bnt-kpi-val mono">${tasks.filter((t) => t.status === 'ok').length}/${au.total || tasks.length}</div>
            <div class="bnt-kpi-sub">${au.abnormal_count ? `${au.abnormal_count} 项待处理` : '全部正常运转'}</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>WeFlow 微信采集</span><span class="bnt-dot ${wf.ok ? 'ok' : 'warn'}"></span></div>
            <div class="bnt-kpi-val mono">${wf.ok ? '已连通' : '待排查'}</div>
            <div class="bnt-kpi-sub">端口 5031 · 每日 4 次飞书日报</div>
          </div>
          <div class="bnt-kpi">
            <div class="bnt-kpi-top"><span>Mac mini 转写回执</span><span class="bnt-dot ${transcription?.source === 'ok' ? 'ok' : 'warn'}"></span></div>
            <div class="bnt-kpi-val mono">${transTasks.length} 条</div>
            <div class="bnt-kpi-sub">${transcription?.source === 'ok' ? '近 24 小时回执可读' : '暂无或不可读'}</div>
          </div>
        </div>

        <div class="bnt-card">
          <div class="bnt-card-head">
            <div class="bnt-card-title"><i data-lucide="workflow" style="width:15px;height:15px"></i>定时与消息触发流程拓扑</div>
            <span class="muted-sm">单中枢汇聚 · ${au.cron_count} 定时 / ${au.event_count} 事件</span>
          </div>
          <div id="ec-automations-topology"></div>
        </div>

        <div class="bnt-grid-2">
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title"><i data-lucide="pie-chart" style="width:15px;height:15px"></i>任务健康分布</div><span class="muted-sm">实时状态统计</span></div>
            <div id="ec-auto-summary" class="bnt-echart" style="height:190px"></div>
          </div>
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title">Mac mini 视频转写回执</div><span class="muted-sm">仅展示原生脚本报告的阶段</span></div>
          ${transcription?.source === 'ok' ? (transTasks.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>状态</th><th>阶段</th><th>分段进度</th><th>更新时间</th></tr></thead><tbody>${transTasks.map(t => `<tr><td>${esc(transState[t.status] || '未知')}</td><td>${esc(transStage[t.stage] || '未知')}</td><td>${Number.isInteger(t.completed) && Number.isInteger(t.total) ? `${t.completed} / ${t.total}` : '未提供'}</td><td>${Number.isFinite(t.updated_at) ? esc(new Date(t.updated_at * 1000).toLocaleString('zh-CN')) : '未提供'}</td></tr>`).join('')}</tbody></table></div>` : '<div class="muted-sm">最近 24 小时没有可用回执。</div>') : `<div class="muted-sm">${transcription?.source === 'unreadable' ? '回执读取失败，请检查 Mini。' : '暂无可用回执，任务状态未知。'}</div>`}
          </div>
        </div>
        <div class="ccs-card" style="margin-bottom:14px">
          <div class="ccs-card-head"><div class="ccs-card-title">任务状态</div><span class="muted-sm">点击任务查看执行流程</span></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>任务</th><th>运行时间</th><th>执行端</th><th>状态与输出</th><th>操作</th></tr></thead>
              <tbody>
                ${filtered.map((t) => {
                  const exp = state.autoExpandedId === t.id;
                  return `
                    <tr style="cursor:pointer" data-expand-auto="${esc(t.id)}">
                      <td style="font-weight:600"><span class="chart-row-label"><span class="dot ${t.status === 'ok' ? 'ok' : t.status === 'warn' ? 'warn' : 'err'}"></span>${chartIcon(nodeBrandIcon(t.name, ''), 'workflow')}${esc(t.name)}</span></td>
                      <td><div>${esc(t.trigger_label)}</div><div class="muted-sm mono" style="font-size:11px">上次 ${esc(fmtShortTs(t.last_run) || '暂无')} · 下次 ${esc(fmtShortTs(t.next_run) || '未安排')}</div>${t.observed_at ? `<div class="muted-sm mono" style="font-size:10.5px">采集时间 ${esc(fmtShortTs(t.observed_at))}</div>` : ''}</td>
                      <td><div>${esc(t.owner_agent || t.owner || '待识别')}</div><div class="muted-sm">${esc(t.host_label)}</div></td>
                      <td><span class="chip ${({ok: 'success', warn: 'warning', err: 'warning'})[t.status] || ''}">${({ok: t.trigger_type === 'event' ? '待命' : '已启用', warn: '待处理', err: '异常', paused: '已暂停'})[t.status] || '待确认'}</span>
                        <div class="muted-sm">${esc(t.error_zh || (t.trigger_type === 'cron' && t.last_result ? `最近结果：${({ok:'成功', error:'失败', delivery_failed:'投递失败', timeout:'超时', cancelled:'已取消', canceled:'已取消'})[t.last_result] || t.last_result}` : t.last_result) || t.deliver_target || '—')}</div></td>
                      <td><button class="btn sm" data-run-auto="${esc(t.id)}" onclick="event.stopPropagation()"><i data-lucide="play"></i>试跑</button></td>
                    </tr>
                    ${exp ? `<tr><td colspan="5" style="background:var(--bg-subtle);padding:10px 14px">${pipelineStepsHtml(t.pipeline_steps)}</td></tr>` : ''}
                  `;
                }).join('')}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;
  }

  // =========================================================================
  // TAB 6: AGENTS, COLLABORATION DIAGRAM & SELF-EVOLVING SYNC BUS
  // =========================================================================
  function renderAgentWorkflowDiagram(wg) {
    if (!wg || !wg.nodes) return '';
    const colX = [16, 248, 492, 746, 990];
    const rowY = [22, 130, 238];
    const boxW = 168;
    const boxH = 74;
    const pos = {};
    wg.nodes.forEach((n) => { pos[n.id] = { x: colX[n.col] || 16, y: rowY[n.row] || 130 }; });
    const iconFallback = { you: '/assets/icons/iphone.png', feishu: '/assets/icons/feishu.png', hermes: '/assets/icons/hermes.png', codex: '/assets/icons/codex.png', stock: '/assets/icons/stocks.png', weflow: '/assets/icons/wechat.png', dingtalk: '/assets/icons/dingtalk.png', media: '/assets/icons/quark.png', obsidian: '/assets/icons/obsidian.png' };
    const edgesSvg = (wg.edges || [])
      .map((e) => {
        const a = pos[e.from];
        const b = pos[e.to];
        if (!a || !b) return '';
        const x1 = a.x + boxW;
        const y1 = a.y + boxH / 2;
        const x2 = b.x;
        const y2 = b.y + boxH / 2;
        const mx = (x1 + x2) / 2;
        const vertical = a.x === b.x;
        const d = vertical ? `M ${a.x + boxW / 2} ${a.y < b.y ? a.y + boxH : a.y} L ${b.x + boxW / 2} ${a.y < b.y ? b.y : b.y + boxH}` : `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
        const lx = vertical ? a.x + boxW / 2 + 52 : mx;
        const ly = vertical ? (a.y + b.y + boxH) / 2 + 4 : (y1 + y2) / 2 - 6;
        return `
          <path d="${d}" fill="none" stroke="var(--direct-fill)" stroke-opacity="0.55" stroke-width="2" marker-end="url(#arr-head)" />
          <text x="${lx}" y="${ly}" fill="var(--text-2)" font-size="10.5" font-weight="500" text-anchor="middle">${esc(e.label)}</text>
        `;
      })
      .join('');

    const nodesSvg = wg.nodes
      .map((n) => {
        const p = pos[n.id];
        const stroke = n.kind === 'core' ? 'var(--action-bg)' : n.kind === 'hub' ? 'var(--direct-fill)' : 'var(--border-strong)';
        const fill = n.kind === 'core' ? 'var(--action-soft)' : n.kind === 'hub' ? 'var(--direct-soft)' : 'var(--bg-sidebar)';
        const ico = n.icon || iconFallback[n.id] || '/assets/icons/codex.png';
        const dotCol = n.status === 'warn' ? '#d97706' : '#059669';
        return `
          <g transform="translate(${p.x}, ${p.y})">
            <rect width="${boxW}" height="${boxH}" rx="10" fill="${fill}" stroke="${stroke}" stroke-width="${n.kind === 'core' ? 2 : 1.2}" />
            <image href="${ico}" x="10" y="18" width="34" height="34" preserveAspectRatio="xMidYMid slice" />
            <circle cx="${boxW - 12}" cy="14" r="4" fill="${dotCol}" />
            <text x="52" y="31" fill="var(--text-1)" font-size="12" font-weight="600">${esc(n.label)}</text>
            <text x="52" y="50" fill="var(--text-2)" font-size="10.5">${esc(n.sub)}</text>
          </g>
        `;
      })
      .join('');

    return `
      <div class="arch-canvas">
        <svg viewBox="0 0 1176 334" style="width:100%;min-width:840px;height:auto;display:block">
          <defs>
            <marker id="arr-head" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto">
              <polygon points="0 0, 8 3, 0 6" fill="var(--direct-fill)" />
            </marker>
          </defs>
          ${edgesSvg}
          ${nodesSvg}
        </svg>
      </div>
    `;
  }

  function _formatBalanceMoney(val, currency) {
    if (val === null || val === undefined || val === '') return '待填写 / 未公开';
    const num = Number(val);
    if (!Number.isFinite(num)) return String(val);
    if (currency === 'USD') return `$${num.toFixed(2)}`;
    if (currency === 'CNY') return `¥${num.toFixed(2)}`;
    return `${num.toFixed(1)} ${currency || ''}`.trim();
  }

  function _renderLedgerDailySvg(series, selectedDay) {
    const rows = Array.isArray(series) ? series : [];
    if (!rows.length) return '<div class="muted-sm chart-empty">本月暂无逐日消费数据</div>';
    const W = 760, H = 200, padL = 50, padR = 14, padT = 18, padB = 28;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const maxV = Math.max(10, ...rows.map((r) => Math.max(Number(r.expense || 0), Number(r.income || 0))));
    const step = plotW / rows.length;
    const barW = Math.max(5, Math.min(16, step * 0.58));
    const baseY = padT + plotH;
    const ticks = [0, 0.5, 1].map((t) => ({
      y: (baseY - plotH * t).toFixed(1),
      label: `¥${Math.round(maxV * t)}`,
    }));
    const selIdx = selectedDay >= 0 && selectedDay < rows.length
      ? selectedDay
      : rows.reduce((best, r, i, arr) => (Number(r.expense || 0) >= Number(arr[best]?.expense || 0) ? i : best), 0);
    const sel = rows[selIdx] || rows[0];
    return `
      <div class="ichart-wrap" id="ledger-daily-wrap">
        <div class="ichart-tooltip hidden" id="ledger-daily-tip"></div>
        <svg class="ichart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
          ${ticks.map((t) => `
            <line x1="${padL}" y1="${t.y}" x2="${W - padR}" y2="${t.y}" stroke="var(--chart-grid)" stroke-dasharray="${t.y === baseY.toFixed(1) ? '' : '3 4'}" stroke-width="1" />
            <text x="${padL - 8}" y="${Number(t.y) + 3.5}" text-anchor="end" class="ichart-axis-txt">${esc(t.label)}</text>
          `).join('')}
          ${rows.map((r, i) => {
            const exp = Number(r.expense || 0);
            const inc = Number(r.income || 0);
            const cx = padL + i * step + step / 2;
            const bh = exp > 0 ? Math.max(3, (exp / maxV) * plotH) : 0;
            const ih = inc > 0 ? Math.max(3, (inc / maxV) * plotH) : 0;
            const active = i === selIdx;
            const showTick = i === 0 || i === rows.length - 1 || (r.day % 5 === 0);
            return `
              ${bh > 0 ? `<rect x="${(cx - barW / 2).toFixed(1)}" y="${(baseY - bh).toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${active ? '#2563eb' : 'var(--chart-1)'}" opacity="${active ? '1' : '0.82'}" />` : ''}
              ${ih > 0 ? `<circle cx="${cx.toFixed(1)}" cy="${(baseY - ih).toFixed(1)}" r="3" fill="#10b981" stroke="var(--bg-card)" stroke-width="1.2" />` : ''}
              <rect class="ichart-hit" data-ledger-day-idx="${i}" x="${(padL + i * step).toFixed(1)}" y="${padT}" width="${step.toFixed(1)}" height="${plotH}" fill="transparent" />
              ${showTick ? `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" class="ichart-axis-txt">${r.day}日</text>` : ''}
            `;
          }).join('')}
        </svg>
        <div class="ichart-slot-bar" id="ledger-daily-detail">
          <span><b>${esc(sel.date)}</b> · 支出 <b>¥${Number(sel.expense || 0).toFixed(2)}</b> · 收入 <b>¥${Number(sel.income || 0).toFixed(2)}</b> · 共 ${sel.count || 0} 笔</span>
          <span class="muted-sm">悬停柱子查看每日明细</span>
        </div>
      </div>
    `;
  }

  function _renderLedgerDonut(byCategory, expenseTotal) {
    const list = Array.isArray(byCategory) ? byCategory : [];
    if (!list.length || expenseTotal <= 0) {
      return '<div class="muted-sm chart-empty">本月暂无支出分类数据，记一笔后自动生成环形分布图</div>';
    }
    const palette = ['#2563eb', '#0ea5e9', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#64748b'];
    const r = 56, c = 2 * Math.PI * r;
    let offset = 0;
    const arcs = list.slice(0, 7).map((it, idx) => {
      const frac = Math.max(0, Number(it.amount || 0) / expenseTotal);
      const len = frac * c;
      const seg = `<circle cx="76" cy="76" r="${r}" fill="none" stroke="${palette[idx % palette.length]}" stroke-width="18" stroke-dasharray="${len.toFixed(2)} ${(c - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 76 76)"><title>${esc(it.category)}：¥${Number(it.amount).toFixed(2)} (${it.pct}%)</title></circle>`;
      offset += len;
      return { seg, color: palette[idx % palette.length], ...it };
    });
    return `
      <div class="bl-donut-wrap">
        <svg width="152" height="152" viewBox="0 0 152 152" style="flex-shrink:0">
          <circle cx="76" cy="76" r="${r}" fill="none" stroke="var(--bg-subtle)" stroke-width="18" />
          ${arcs.map((a) => a.seg).join('')}
          <text x="76" y="72" text-anchor="middle" font-size="11" fill="var(--text-3)">本月支出</text>
          <text x="76" y="90" text-anchor="middle" font-size="15" font-weight="700" fill="var(--text-1)">¥${Number(expenseTotal).toFixed(0)}</text>
        </svg>
        <div class="bl-legend-list">
          ${arcs.map((a) => `
            <div class="bl-legend-row">
              <div class="bl-legend-top">
                <span style="display:inline-flex;align-items:center;gap:6px"><span class="bl-dot" style="background:${a.color}"></span><b>${esc(a.category)}</b> <span class="muted-sm">(${a.count}笔)</span></span>
                <span class="mono"><b>¥${Number(a.amount).toFixed(2)}</b> <span class="muted-sm">${a.pct}%</span></span>
              </div>
              <div class="bl-bar-track"><div class="bl-bar-fill" style="width:${Math.max(2, a.pct)}%;background:${a.color}"></div></div>
            </div>
          `).join('')}
        </div>
      </div>
    `;
  }

  function renderLedgerHistoryChart(data) {
    const rows = data?.rows || [];
    if (!rows.some(row => row.count)) return '<div class="muted-sm chart-empty">所选时段暂无账目</div>';
    const latest = rows.findLast(row => row.count);
    const detail = row => `${row.month} · 支出 ¥${row.expense.toFixed(2)} · 收入 ¥${row.income.toFixed(2)} · ${row.count} 笔`;
    return `<div id="ec-ledger-history" class="bnt-echart" style="height:185px;margin-top:4px"></div>
      <div class="ts-hist-readout-row" id="ledger-history-detail">${esc(detail(latest))}</div>`;
  }

  function renderBillingLedger() {
    const hub = state.billingHub;
    const ld = state.ledger;
    const sub = state.billingSubtab || 'recharge';
    if (sub === 'recharge' && !hub) return '<div class="loading-state">正在查询各模型厂商与中转站实时余额…</div>';
    if (sub === 'ledger' && !ld) return '<div class="loading-state">正在加载个人账本与可视化数据…</div>';
    const allItems = (hub?.groups || []).flatMap((g) => g.items || []);
    const editItem = state.billingEditId ? allItems.find((x) => x.id === state.billingEditId) : null;
    const sum = hub?.summary || {};
    const alerts = hub?.alerts || [];
    const lMonth = state.ledgerMonth || ld?.month || new Date().toISOString().slice(0, 7);

    return `
      ${pageHeader(
        'wallet',
        '统一付费入口与每日记账',
        '模型厂商 API 充值（不含 Anthropic）、青蓝中转站实时余量、Grok Bot 支付宝续费、低余额/到期飞书预警与支付宝/微信每日记账',
        `<button class="btn sm" id="btn-billing-refresh" ${state.billingBusy ? 'disabled' : ''}><i data-lucide="refresh-cw"></i>${state.billingBusy ? '探测中…' : '刷新实时余额'}</button>
         <button class="btn sm" id="btn-billing-alert-push"><i data-lucide="bell-ring"></i>立即检测并推飞书</button>
         <button class="btn sm primary" id="btn-billing-add-toggle"><i data-lucide="plus"></i>新增付费监控</button>`
      )}
      <div class="ccs-body">
        <div class="bl-subtabs">
          <button type="button" class="bl-subtab ${sub === 'recharge' ? 'active' : ''}" data-bl-subtab="recharge">
            <i data-lucide="credit-card"></i>统一付费与余额预警${alerts.length ? ` <span class="chip danger">${alerts.length}</span>` : ''}
          </button>
          <button type="button" class="bl-subtab ${sub === 'ledger' ? 'active' : ''}" data-bl-subtab="ledger">
            <i data-lucide="pie-chart"></i>每日记账与数据可视化
          </button>
        </div>

        ${sub === 'recharge' ? `
          ${alerts.length ? `
            <div class="bl-alert-banner">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
                <strong style="color:#b91c1c;display:inline-flex;align-items:center;gap:6px"><i data-lucide="triangle-alert"></i>余额不足或会员临期预警（${alerts.length} 项）</strong>
                <span class="muted-sm">每 15 分钟自动巡检，触发时同步推送飞书卡片（12 小时防刷屏冷却）</span>
              </div>
              ${alerts.map((a) => `
                <div class="bl-alert-row">
                  <span><span class="chip ${a.level === 'critical' ? 'danger' : 'warn'}">${a.level === 'critical' ? '紧急' : '注意'}</span> <b>${esc(a.name)}</b>：${esc(a.reason)}</span>
                  <button type="button" class="btn sm primary" data-billing-open="${esc(a.id)}" data-billing-mode="pay">立即去充值 / 续费</button>
                </div>
              `).join('')}
            </div>
          ` : ''}

          <div class="ccs-metrics-grid" style="margin-bottom:14px">
            <div class="ccs-metric-card">
              <div class="ccs-metric-label">集中付费渠道</div>
              <div class="ccs-metric-val mono">${sum.total_items || 0} 项</div>
              <div class="ccs-metric-sub">已按要求排除 Anthropic</div>
            </div>
            <div class="ccs-metric-card">
              <div class="ccs-metric-label">低余额 / 临期预警</div>
              <div class="ccs-metric-val mono" style="color:${(sum.alert_count || 0) > 0 ? '#dc2626' : '#059669'}">${sum.alert_count || 0} 项</div>
              <div class="ccs-metric-sub">最近探测 ${esc((hub?.updated_at || '').slice(11, 19) || '--')}</div>
            </div>
            <div class="ccs-metric-card">
              <div class="ccs-metric-label">实时人民币账户余额</div>
              <div class="ccs-metric-val mono">¥${Number(sum.cny_balance_total || 0).toFixed(2)}</div>
              <div class="ccs-metric-sub">含 DeepSeek / Kimi / 手动录入</div>
            </div>
            <div class="ccs-metric-card">
              <div class="ccs-metric-label">实时美元账户余额</div>
              <div class="ccs-metric-val mono">$${Number(sum.usd_balance_total || 0).toFixed(2)}</div>
              <div class="ccs-metric-sub">青蓝中转站 · 月固定约 ¥${Number(sum.monthly_cny_est || 0).toFixed(0)} + $${Number(sum.monthly_usd_est || 0).toFixed(0)}</div>
            </div>
          </div>

          ${(state.billingAddOpen || editItem) ? `
            <div class="ccs-card" style="margin-bottom:14px">
              <div class="ccs-card-head">
                <div>
                  <div class="ccs-card-title">${editItem ? `设置「${esc(editItem.name)}」余额线与会员到期日` : '新增付费订阅 / API 充值监控项'}</div>
                  <div class="muted-sm">无公开余额接口的厂商可手动记录最新余额或会员到期日，系统会在临期/低余额时自动提醒</div>
                </div>
                <button type="button" class="btn sm" id="btn-billing-form-close">收起</button>
              </div>
              <div class="bl-form-grid">
                <input type="hidden" id="bl-f-id" value="${esc(editItem?.id || '')}" />
                ${!editItem ? `
                  <div><div class="muted-sm">名称</div><input class="input" id="bl-f-name" style="width:100%" placeholder="如：机场节点 / 某模型" /></div>
                  <div><div class="muted-sm">分组</div><select class="input" id="bl-f-group" style="width:100%"><option value="relay_software">中转站与 AI 软件</option><option value="model_api">模型厂商 API</option><option value="custom_other">其他自定义订阅</option></select></div>
                ` : ''}
                <div><div class="muted-sm">付费网页 (https://)</div><input class="input" id="bl-f-url" style="width:100%" value="${esc(editItem?.url || '')}" placeholder="https://..." /></div>
                <div><div class="muted-sm">当前手动余额（无接口时填）</div><input class="input mono" id="bl-f-manual-bal" type="number" step="0.01" style="width:100%" value="${editItem?.manual_balance ?? ''}" placeholder="留空则优先用实时接口" /></div>
                <div><div class="muted-sm">低余额提醒阈值</div><input class="input mono" id="bl-f-threshold" type="number" step="0.1" style="width:100%" value="${editItem?.low_threshold ?? ''}" placeholder="如 20 或 5" /></div>
                <div><div class="muted-sm">会员到期日</div><input class="input mono" id="bl-f-expires" type="date" style="width:100%" value="${esc(editItem?.expires_at || '')}" /></div>
                <div><div class="muted-sm">提前几天提醒</div><input class="input mono" id="bl-f-warn-days" type="number" min="1" max="60" style="width:100%" value="${editItem?.warn_days ?? 5}" /></div>
                <div><div class="muted-sm">预估月费</div><input class="input mono" id="bl-f-monthly" type="number" step="1" style="width:100%" value="${editItem?.monthly_cost ?? ''}" placeholder="如 200" /></div>
                ${!editItem ? `<div><div class="muted-sm">币种</div><select class="input" id="bl-f-currency" style="width:100%"><option value="CNY">CNY (¥)</option><option value="USD">USD ($)</option></select></div>` : ''}
              </div>
              <div style="display:flex;gap:8px;margin-top:10px;justify-content:flex-end">
                ${editItem?.is_custom ? `<button type="button" class="btn sm" data-billing-delete="${esc(editItem.id)}">删除此项</button>` : ''}
                <button type="button" class="btn sm primary" id="btn-billing-form-save">保存设置</button>
              </div>
            </div>
          ` : ''}

          ${(hub?.groups || []).map((g) => `
            <div class="ccs-section">
              <div class="ccs-section-head">
                <h2 class="ccs-section-title">${esc(g.title)}</h2>
                <span class="muted-sm">${esc(g.desc)}</span>
              </div>
              <div class="bl-grid">
                ${(g.items || []).map((it) => {
                  const lvl = it.alert_level || 'manual';
                  const badgeCls = lvl === 'critical' ? 'danger' : lvl === 'warn' ? 'warn' : lvl === 'ok' ? 'success' : '';
                  const badgeTxt = lvl === 'critical' ? '余额/到期紧急' : lvl === 'warn' ? '临期或偏低' : lvl === 'ok' ? '正常' : '直达入口';
                  const srcLabel = it.balance_source === 'live_api' ? '实时接口' : it.balance_source === 'local_snapshot' ? '本地快照' : it.balance_source === 'manual' ? `手动(${it.manual_updated_at || '已记'})` : '';
                  return `
                    <div class="bl-card level-${esc(lvl)}">
                      <div class="bl-card-head">
                        <div class="bl-card-title">
                          ${chartIcon(it.icon, it.glyph || 'wallet')}
                          <span>${esc(it.name)}</span>
                        </div>
                        <span class="chip ${badgeCls}">${badgeTxt}</span>
                      </div>
                      <div class="bl-balance-row">
                        <div>
                          <div class="muted-sm">${it.billing_type === 'subscription' && it.balance === null ? '会员状态' : '当前剩余'} ${srcLabel ? `· ${esc(srcLabel)}` : ''}</div>
                          <div class="bl-balance-val mono">${it.days_left !== null && it.balance === null ? (it.days_left <= 0 ? '已到期' : `剩 ${it.days_left} 天`) : esc(_formatBalanceMoney(it.balance, it.currency))}</div>
                        </div>
                        <div style="text-align:right">
                          ${it.expires_at ? `<div class="muted-sm mono">到期 ${esc(it.expires_at)}</div>` : ''}
                          ${it.monthly_cost ? `<div class="muted-sm mono">约 ${it.currency === 'USD' ? '$' : '¥'}${it.monthly_cost}/月</div>` : ''}
                        </div>
                      </div>
                      <div class="muted-sm">${esc(it.alert_reason || it.probe_note || it.desc || '')}</div>
                      <div class="bl-pay-tags">
                        ${(it.pay_methods || []).map((pm) => `<span class="bl-pay-tag">${esc(pm)}</span>`).join('')}
                      </div>
                      <div class="login-card-actions">
                        <button type="button" class="btn sm primary" data-billing-open="${esc(it.id)}" data-billing-mode="pay"><i data-lucide="external-link"></i>去充值/付费</button>
                        ${it.console_url && it.console_url !== it.url ? `<button type="button" class="btn sm" data-billing-open="${esc(it.id)}" data-billing-mode="console">用量页</button>` : ''}
                        <button type="button" class="btn sm" data-billing-edit="${esc(it.id)}">设置阈值/到期</button>
                        ${it.is_custom ? `<button type="button" class="ccs-icon-btn danger" data-billing-delete="${esc(it.id)}" data-name="${esc(it.name || it.id)}" title="删除此自定义付费项" aria-label="删除 ${esc(it.name || it.id)}"><i data-lucide="trash-2"></i></button>` : ''}
                      </div>
                    </div>
                  `;
                }).join('')}
              </div>
            </div>
          `).join('')}
        ` : `
          <div class="ccs-card" style="margin-bottom:14px">
            <div class="ccs-card-head">
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                <button type="button" class="btn sm ${state.ledgerInputMode === 'quick' ? 'primary' : ''}" data-ld-mode="quick">一句话记账</button>
                <button type="button" class="btn sm ${state.ledgerInputMode === 'form' ? 'primary' : ''}" data-ld-mode="form">明细填报</button>
                <button type="button" class="btn sm ${state.ledgerInputMode === 'csv' ? 'primary' : ''}" data-ld-mode="csv">导入支付宝/微信 CSV</button>
              </div>
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                <input type="month" class="input mono" id="ld-month-pick" value="${esc(lMonth)}" />
                <button type="button" class="btn sm" id="btn-ld-open-obsidian"><i data-lucide="book-open"></i>Obsidian 月账本</button>
              </div>
            </div>

            ${state.ledgerInputMode === 'quick' ? `
              <div style="display:flex;gap:8px;align-items:center;margin-top:8px;flex-wrap:wrap">
                <input class="input" id="inp-ld-quick" style="flex:1;min-width:240px" placeholder="直接输一句话回车入账，如：午饭牛肉面 28 微信 / 充青蓝API 200 支付宝 / 收入报销 500" />
                <button type="button" class="btn sm primary" id="btn-ld-quick-add">记一笔</button>
              </div>
            ` : state.ledgerInputMode === 'form' ? `
              <div class="bl-form-grid">
                <div><div class="muted-sm">金额 (元)</div><input class="input mono" id="ld-f-amt" type="number" step="0.01" style="width:100%" placeholder="0.00" /></div>
                <div><div class="muted-sm">类型</div><select class="input" id="ld-f-dir" style="width:100%"><option value="expense">支出</option><option value="income">收入</option></select></div>
                <div><div class="muted-sm">渠道</div><select class="input" id="ld-f-method" style="width:100%">${(ld.methods_available || ['微信', '支付宝', '其他']).map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join('')}</select></div>
                <div><div class="muted-sm">分类</div><select class="input" id="ld-f-cat" style="width:100%">${(ld.categories_available || ['餐饮', '订阅与AI', '交通', '购物', '其他']).map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join('')}</select></div>
                <div><div class="muted-sm">日期</div><input class="input mono" id="ld-f-date" type="date" style="width:100%" value="${esc(ld.today || '')}" /></div>
                <div><div class="muted-sm">备注</div><input class="input" id="ld-f-note" style="width:100%" placeholder="买了什么" /></div>
              </div>
              <div style="display:flex;justify-content:flex-end;margin-top:10px">
                <button type="button" class="btn sm primary" id="btn-ld-form-add">确认入账</button>
              </div>
            ` : `
              <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px">
                <div class="muted-sm">选择支付宝或微信导出的账单 CSV 文件（自动按流水号 SHA-256 去重，不会重复入库；银行卡账单你可按需手动记录或另行导出）</div>
                <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
                  <input type="file" id="inp-ld-csv-file" accept=".csv,text/csv" class="input" />
                  <button type="button" class="btn sm primary" id="btn-ld-csv-import">解析并去重导入</button>
                </div>
              </div>
            `}
          </div>

          <div class="bnt-kpi-strip" style="margin-bottom:14px">
            <div class="bnt-kpi">
              <div class="bnt-kpi-top"><span>${esc(ld.month)} 本月支出</span><span class="bnt-dot ok"></span></div>
              <div class="bnt-kpi-val mono">¥${Number(ld.expense_total || 0).toFixed(2)}</div>
              <div class="bnt-kpi-sub">今日已花 ¥${Number(ld.today_expense || 0).toFixed(2)}</div>
            </div>
            <div class="bnt-kpi">
              <div class="bnt-kpi-top"><span>${esc(ld.month)} 本月收入</span><span class="bnt-dot ok"></span></div>
              <div class="bnt-kpi-val mono" style="color:#059669">¥${Number(ld.income_total || 0).toFixed(2)}</div>
              <div class="bnt-kpi-sub">本月结余 ¥${Number(ld.net || 0).toFixed(2)}</div>
            </div>
            <div class="bnt-kpi">
              <div class="bnt-kpi-top"><span>日均消费</span><span class="bnt-tag">本月</span></div>
              <div class="bnt-kpi-val mono">¥${Number(ld.daily_avg || 0).toFixed(2)}</div>
              <div class="bnt-kpi-sub">峰值日 ${esc(ld.peak_day?.date || '--')} (¥${Number(ld.peak_day?.expense || 0).toFixed(0)})</div>
            </div>
            <div class="bnt-kpi">
              <div class="bnt-kpi-top"><span>记账笔数</span><span class="bnt-dot ok"></span></div>
              <div class="bnt-kpi-val mono">${ld.count || 0} 笔</div>
              <div class="bnt-kpi-sub">同步写入 Obsidian 个人账本</div>
            </div>
          </div>

          <div class="bl-charts-grid">
            <div class="ccs-card bl-chart-wide">
              <div class="ccs-card-head">
                <div><div class="ccs-card-title">本月逐日收支趋势（蓝柱=支出 · 绿点=收入）</div><div class="muted-sm">鼠标悬停查看每天具体花了多少</div></div>
              </div>
              <div id="ec-ledger-daily" class="bnt-echart" style="height:210px"></div>
            </div>

            <div class="ccs-card bl-chart-half">
              <div class="ccs-card-head">
                <div><div class="ccs-card-title">消费分类占比</div><div class="muted-sm">餐饮 / 订阅与AI / 交通 / 购物等分布</div></div>
              </div>
              <div id="ec-ledger-donut" class="bnt-echart" style="height:210px"></div>
            </div>

            <div class="ccs-card bl-chart-half">
              <div class="ccs-card-head">
                <div><div class="ccs-card-title">本月支付渠道</div><div class="muted-sm">按渠道汇总</div></div>
              </div>
              <div class="bl-legend-list" style="margin-bottom:10px">
                ${(ld.by_method || []).length ? ld.by_method.map((m) => `
                  <div class="bl-legend-row">
                    <div class="bl-legend-top">
                      <span><b>${esc(m.method)}</b> <span class="muted-sm">(${m.count}笔)</span></span>
                      <span class="mono"><b>¥${Number(m.amount).toFixed(2)}</b> <span class="muted-sm">${m.pct}%</span></span>
                    </div>
                    <div class="bl-bar-track"><div class="bl-bar-fill" style="width:${Math.max(2, m.pct)}%;background:${m.method === '微信' ? '#10b981' : m.method === '支付宝' ? '#0ea5e9' : '#8b5cf6'}"></div></div>
                  </div>
                `).join('') : '<div class="muted-sm">暂无渠道数据</div>'}
              </div>
            </div>
            <div class="ccs-card bl-chart-half">
              <div class="ccs-card-head"><div class="ccs-card-title">收支历史</div><span class="muted-sm">蓝色支出 · 绿色收入</span></div>
              ${historyControls('ledger', state.ledgerRange.period, state.ledgerRange, ['7d', '30d', '90d', '1y', 'custom'])}
              ${state.ledgerHistory
                ? renderLedgerHistoryChart(state.ledgerHistory)
                : `<div class="muted-sm chart-empty">${state.ledgerHistoryFailed ? '读取失败，切换时段可重试' : '正在读取历史…'}</div>`}
            </div>
          </div>

          <div class="ccs-card" style="margin-bottom:14px">
            <div class="ccs-card-head">
              <div>
                <div class="ccs-card-title">手机端天天记账推荐方式（零风控）</div>
                <div class="muted-sm">① 飞书随口记直接发“晚饭 32 微信”；② iPhone「快捷指令 + 轻点背面」POST 到下面局域网/Tailscale 接口直接入库；③ 月底导出微信/支付宝 CSV 拖拽导入去重</div>
              </div>
              <button type="button" class="btn sm" id="btn-ld-copy-shortcut"><i data-lucide="copy"></i>复制捷径接口</button>
            </div>
            <div class="mono muted-sm" style="margin-top:6px">POST ${esc(ld.iphone_shortcut_hint?.endpoint || 'http://127.0.0.1:20002/api/actions/ledger-add')} · JSON {"text":"午饭 35 微信"}</div>
          </div>

          <div class="ccs-card">
            <div class="ccs-card-head">
              <div class="ccs-card-title">本月流水明细（${ld.filtered_count || 0} / ${ld.count || 0} 笔）</div>
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <select class="input" id="ld-flt-method"><option value="">全部渠道</option>${(ld.methods_available || []).map((m) => `<option value="${esc(m)}" ${state.ledgerMethodFilter === m ? 'selected' : ''}>${esc(m)}</option>`).join('')}</select>
                <select class="input" id="ld-flt-cat"><option value="">全部分类</option>${(ld.categories_available || []).map((c) => `<option value="${esc(c)}" ${state.ledgerCatFilter === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>
                <input class="input" id="ld-flt-q" value="${esc(state.ledgerQuery)}" placeholder="搜索备注…" />
              </div>
            </div>
            <div class="ccs-table-wrap" style="margin-top:10px">
              <table class="ccs-table">
                <thead><tr><th>日期</th><th>类型</th><th>分类</th><th>渠道</th><th style="text-align:right">金额</th><th>备注</th><th>操作</th></tr></thead>
                <tbody>
                  ${(ld.entries || []).length ? ld.entries.map((e) => `
                    <tr>
                      <td class="mono">${esc(e.date)}</td>
                      <td><span class="chip ${e.direction === 'income' ? 'success' : ''}">${e.direction === 'income' ? '收入' : '支出'}</span></td>
                      <td>${esc(e.category)}</td>
                      <td>${esc(e.method)}</td>
                      <td class="mono" style="text-align:right;font-weight:600;color:${e.direction === 'income' ? '#059669' : 'var(--text-1)'}">${e.direction === 'income' ? '+' : '-'}¥${Number(e.amount).toFixed(2)}</td>
                      <td>${esc(e.note)}</td>
                      <td><button type="button" class="btn sm" data-ld-del="${e.id}">删</button></td>
                    </tr>
                  `).join('') : '<tr><td colspan="7" class="muted-sm" style="text-align:center;padding:18px">本月暂无符合条件的记录，上方输入一句话即可立即记一笔</td></tr>'}
                </tbody>
              </table>
            </div>
          </div>
        `}
      </div>
    `;
  }

  function renderLoginHub() {
    const hub = state.loginHub;
    if (!hub) return '<div class="loading-state">正在检查全平台登录与 Cookie 会话状态…</div>';
    const pool = hub.oauth_pool || { total: 0, healthy: 0, accounts: [] };
    const groups = hub.groups || [];
    return `
      ${pageHeader(
        'key-round',
        '全平台登录与 Cookie 会话中心',
        '飞书、小红书、抖音、B站、钉钉、夸克、ChatGPT 官方账号池等全部易掉线入口统一集中，点开即直接登录',
        `<button class="btn sm" id="btn-oauth-pool-sync"><i data-lucide="refresh-cw"></i>同步账号池</button>
         <button class="btn sm primary" data-login-target="chatgpt-oauth" data-login-mode="oauth_add"><i data-lucide="plus"></i>新增 ChatGPT OAuth 账号</button>`
      )}
      <div class="ccs-body">
        <div class="bnt-grid-2" style="margin-bottom:14px">
          <div class="bnt-card">
            <div class="bnt-card-head">
              <div>
                <div class="bnt-card-title">${chartIcon('/assets/icons/codex.png', 'key-round')}21003 ChatGPT 官方 OAuth 账号池（${pool.healthy}/${pool.total} 在线）</div>
                <div class="muted-sm">支持多窗口同时跑 GPT + Gemini 零冲突 · 自动续签</div>
              </div>
              <span class="chip ${pool.healthy > 0 ? 'success' : 'warn'}">${pool.healthy > 0 ? '双窗口并发已就绪' : '待登录'}</span>
            </div>
            <div class="row-list">
              ${(pool.accounts || []).length ? pool.accounts.map((a) => `
                <div class="row-item">
                  <span style="font-weight:600">${esc(a.label)}</span>
                  <span class="chip ${a.status === 'healthy' ? 'success' : 'warn'}">${esc(a.status_zh)}</span>
                  <span class="mono muted-sm">到期 ${esc(a.expires_at)} · 成功 ${a.requests_ok || 0} / 错 ${a.requests_err || 0}</span>
                </div>
              `).join('') : '<div class="muted-sm" style="padding:8px 0">账号池暂无账号，点击右上角「新增 ChatGPT OAuth 账号」一键浏览器登录。</div>'}
            </div>
          </div>
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title"><i data-lucide="pie-chart" style="width:15px;height:15px"></i>全平台登录态健康总览</div><span class="muted-sm">Cookie & OAuth 实时巡检</span></div>
            <div id="ec-login-health" class="bnt-echart" style="height:175px"></div>
          </div>
        </div>

        ${groups.map((g) => `
          <div class="ccs-section">
            <div class="ccs-section-head">
              <h2 class="ccs-section-title">${esc(g.title)}</h2>
              <span class="muted-sm">${esc(g.desc)}</span>
            </div>
            <div class="login-hub-grid">
              ${(g.items || []).map((it) => `
                <div class="login-card">
                  <div class="login-card-head">
                    <div class="login-card-title">
                      ${chartIcon(it.icon, it.glyph)}
                      <span>${esc(it.name)}</span>
                    </div>
                    <span class="chip ${it.status === 'ok' ? 'success' : it.status === 'err' ? 'danger' : 'warn'}">${esc(it.status_zh)}</span>
                  </div>
                  <div class="muted-sm">${esc(it.detail)}</div>
                  <div class="login-card-actions">
                    ${it.id === 'bitwarden' ? `<button type="button" class="btn sm primary" data-jump-tab="bitwarden">打开内置密码库</button>` : ''}
                    ${(it.actions || []).map((act) => `
                      <button type="button" class="btn sm ${act.primary ? 'primary' : ''}" data-login-target="${esc(act.target_override || it.id)}" data-login-mode="${esc(act.mode)}">${esc(act.label)}</button>
                    `).join('')}
                  </div>
                </div>
              `).join('')}
            </div>
          </div>
        `).join('')}
      </div>
    `;
  }

  function bwCopyText(text, label) {
    if (!text) return toast('无可复制内容', 'err');
    navigator.clipboard?.writeText(String(text))
      .then(() => toast(`已复制${label || '内容'}（建议用完清理剪贴板）`, 'ok'))
      .catch(() => toast('复制失败，请手动选中复制', 'err'));
  }

  function renderBitwarden() {
    const st = state.bwStatus;
    if (!st) return '<div class="loading-state">正在检测 Bitwarden 密码库与跨平台自动填充状态…</div>';
    const unlocked = Boolean(st.unlocked);
    const ps = st.platform_sync || {};
    const vault = state.bwVault || { counts: {}, folders: [], items: [], audit: null };
    const sub = state.bwSubtab || 'vault';
    const remMin = Math.max(0, Math.ceil((st.remaining_sec || 0) / 60));
    const typeLabels = { 1: '登录账号', 2: '安全笔记', 3: '银行卡', 4: '身份信息' };
    const typeIcons = { 1: 'globe', 2: 'file-text', 3: 'credit-card', 4: 'id-card' };

    const headerActions = unlocked
      ? `<span class="chip success">已解锁 · ${remMin}分钟后自动锁库</span>
         <button class="btn sm" id="btn-bw-sync"><i data-lucide="refresh-cw"></i>云端同步</button>
         <button class="btn sm primary" id="btn-bw-new-item"><i data-lucide="plus"></i>新建条目</button>
         <button class="btn sm" id="btn-bw-lock"><i data-lucide="lock"></i>立即锁库</button>`
      : '';

    const renderUnlockGate = () => {
      const authMode = st.status === 'unauthenticated' && state.bwAuthMode === 'unlock' ? 'relogin' : (state.bwAuthMode || 'unlock');
      return `
      <section class="bw-access" aria-label="密码库登录">
        <div class="bw-access-intro">
          <img src="/assets/icons/bitwarden.png" alt="" />
          <h2>Bitwarden 密码库</h2>
          <p>登录后查看和管理保存在密码库中的账号。</p>
          <span class="bw-access-state"><i data-lucide="lock"></i>${st.status === 'unauthenticated' ? '待登录' : '已锁定'}</span>
          <button type="button" class="btn sm" data-bw-open-platform="bitwarden_app"><i data-lucide="external-link"></i>打开桌面客户端</button>
        </div>
        <div class="bw-unlock-card">
        <div class="bw-unlock-head">
          <h3>${authMode === 'apikey' ? '用 API 密钥登录' : authMode === 'relogin' ? '登录并解锁' : '解锁密码库'}</h3>
        </div>
        <div class="bw-subtabs bw-auth-modes" aria-label="登录方式">
          <button type="button" class="bw-subtab ${authMode === 'unlock' ? 'active' : ''}" data-bw-authmode="unlock">主密码解锁</button>
          <button type="button" class="bw-subtab ${authMode === 'relogin' ? 'active' : ''}" data-bw-authmode="relogin">重新登录 / 2FA</button>
          <button type="button" class="bw-subtab ${authMode === 'apikey' ? 'active' : ''}" data-bw-authmode="apikey">API Key 登录</button>
        </div>
        ${authMode === 'relogin' ? `
          <div>
            <div class="bw-field-label">Bitwarden 邮箱</div>
            <input class="input" id="inp-bw-email" type="email" style="width:100%" value="${esc(st.user_email || '')}" placeholder="输入 Bitwarden 登录邮箱" />
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
            <div>
              <div class="bw-field-label">二步验证方式（如开启）</div>
              <select class="select" id="sel-bw-2fa-method" style="width:100%">
                <option value="">无二步验证</option>
                <option value="0">身份验证器 App（6位码）</option>
                <option value="1">邮箱验证码</option>
                <option value="3">YubiKey</option>
              </select>
            </div>
            <div>
              <div class="bw-field-label">二步验证码（可选）</div>
              <input class="input mono" id="inp-bw-2fa-code" style="width:100%" placeholder="6 位验证码" />
            </div>
          </div>
        ` : authMode === 'apikey' ? `
          <div class="muted-sm" style="display:flex;align-items:center;justify-content:space-between;gap:8px">
            <span>适用于长期稳定免验证码登录（在网页版「账号设置 → 安全 → 密钥」查看）</span>
            <button type="button" class="btn sm" data-bw-open-platform="bw_security_apikey">去网页取 Key</button>
          </div>
          <div>
            <div class="bw-field-label">client_id（形如 user.xxxxxxxx-...）</div>
            <input class="input mono" id="inp-bw-cid" style="width:100%" placeholder="user.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" />
          </div>
          <div>
            <div class="bw-field-label">client_secret</div>
            <input class="input mono" id="inp-bw-csec" type="password" style="width:100%" placeholder="粘贴 Bitwarden client_secret" />
          </div>
        ` : ''}
        <div>
          <label class="bw-field-label" for="inp-bw-master">主密码</label>
          <div style="display:flex;gap:8px;align-items:center">
            <input class="input" id="inp-bw-master" type="${state.bwReveal.master ? 'text' : 'password'}" style="flex:1;min-width:0" placeholder="输入主密码" autocomplete="current-password" />
            <button type="button" class="btn sm" id="btn-bw-toggle-master" aria-label="${state.bwReveal.master ? '隐藏主密码' : '显示主密码'}"><i data-lucide="${state.bwReveal.master ? 'eye-off' : 'eye'}"></i></button>
          </div>
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <label class="muted-sm" style="display:inline-flex;align-items:center;gap:6px">
            自动锁库
            <select class="select" id="sel-bw-autolock">
              <option value="5" ${st.auto_lock_minutes === 5 ? 'selected' : ''}>5 分钟</option>
              <option value="15" ${st.auto_lock_minutes === 15 ? 'selected' : ''}>15 分钟（推荐）</option>
              <option value="30" ${st.auto_lock_minutes === 30 ? 'selected' : ''}>30 分钟</option>
              <option value="60" ${st.auto_lock_minutes === 60 ? 'selected' : ''}>60 分钟</option>
            </select>
          </label>
          <button type="button" class="btn primary" id="btn-bw-unlock" ${state.bwBusy ? 'disabled' : ''}>
            <i data-lucide="unlock"></i>${state.bwBusy ? '认证并同步中…' : (authMode === 'apikey' ? 'API Key 登录并解锁' : authMode === 'relogin' ? '重新登录并解锁' : '解锁密码库')}
          </button>
        </div>
        ${state.bwError ? `<div class="chip danger" style="align-self:flex-start;white-space:normal;line-height:1.45">${esc(state.bwError)}</div>` : ''}
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding-top:6px;border-top:1px solid var(--border-subtle)">
          <span class="muted-sm">本机解锁 · 空闲自动锁定</span>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn sm" data-bw-open-platform="bw_terminal_login" title="遇到新设备邮箱验证码时在官方终端交互完成一次登录">终端交互登录</button>
            <button type="button" class="btn sm" id="btn-bw-logout" title="清除过期的本地 CLI 旧令牌">清除旧登录态</button>
          </div>
        </div>
        </div>
      </section>
    `;
    };

    const renderItemForm = (mode) => {
      const cur = mode === 'edit' && state.bwSelectedItem ? state.bwSelectedItem : null;
      const itype = cur ? cur.type : (state.bwEditType || 1);
      const login = cur?.login || {};
      const card = cur?.card || {};
      const ident = cur?.identity || {};
      const folders = vault.folders || [];
      return `
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:12px">
          <div style="font-weight:700;font-size:15px">${mode === 'edit' ? '编辑条目' : '新建密码库条目'}</div>
          <button type="button" class="btn sm" id="btn-bw-cancel-edit">取消</button>
        </div>
        <div style="display:flex;flex-direction:column;gap:10px">
          ${mode === 'create' ? `
            <div>
              <div class="bw-field-label">条目类型</div>
              <select class="select" id="bw-f-type" style="width:100%">
                <option value="1" ${itype === 1 ? 'selected' : ''}>登录账号（账号 / 密码 / TOTP / 网址）</option>
                <option value="2" ${itype === 2 ? 'selected' : ''}>安全笔记</option>
                <option value="3" ${itype === 3 ? 'selected' : ''}>银行卡</option>
                <option value="4" ${itype === 4 ? 'selected' : ''}>身份信息</option>
              </select>
            </div>
          ` : ''}
          <div>
            <div class="bw-field-label">名称 *</div>
            <input class="input" id="bw-f-name" style="width:100%" value="${esc(cur?.name || '')}" placeholder="例如：GitHub、Apple ID、招商银行" />
          </div>
          <div style="display:grid;grid-template-columns:1fr auto;gap:10px;align-items:end">
            <div>
              <div class="bw-field-label">文件夹</div>
              <select class="select" id="bw-f-folder" style="width:100%">
                <option value="">无文件夹</option>
                ${folders.map((f) => `<option value="${esc(f.id)}" ${cur?.folder_id === f.id ? 'selected' : ''}>${esc(f.name)}</option>`).join('')}
              </select>
            </div>
            <label class="muted-sm" style="display:inline-flex;align-items:center;gap:6px;padding-bottom:6px;cursor:pointer">
              <input type="checkbox" id="bw-f-fav" ${cur?.favorite ? 'checked' : ''} /> 设为收藏
            </label>
          </div>
          ${itype === 1 ? `
            <div>
              <div class="bw-field-label">用户名 / 邮箱 / 手机号</div>
              <input class="input" id="bw-f-user" style="width:100%" value="${esc(login.username || '')}" placeholder="账号或邮箱" />
            </div>
            <div>
              <div class="bw-field-label">密码</div>
              <div style="display:flex;gap:8px;align-items:center">
                <input class="input mono" id="bw-f-pass" type="text" style="flex:1;min-width:0" value="${esc(login.password || '')}" placeholder="输入或点击右侧一键生成强密码" />
                <button type="button" class="btn sm" id="btn-bw-inline-gen"><i data-lucide="wand-sparkles"></i>随机生成</button>
              </div>
            </div>
            <div>
              <div class="bw-field-label">TOTP 二步验证密钥（可选，otpauth:// 或 Base32 密钥）</div>
              <input class="input mono" id="bw-f-totp" style="width:100%" value="${esc(login.totp || '')}" placeholder="粘贴二步验证密钥即可自动生成 6 位动态码" />
            </div>
            <div>
              <div class="bw-field-label">网站地址（每行一个 URL）</div>
              <textarea class="input mono" id="bw-f-uris" rows="2" style="width:100%" placeholder="https://example.com">${esc((login.uris || []).join('\n'))}</textarea>
            </div>
          ` : itype === 3 ? `
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
              <div><div class="bw-field-label">持卡人</div><input class="input" id="bw-f-cardholder" style="width:100%" value="${esc(card.cardholderName || '')}" /></div>
              <div><div class="bw-field-label">发卡行 / 品牌</div><input class="input" id="bw-f-brand" style="width:100%" value="${esc(card.brand || '')}" /></div>
              <div style="grid-column:1 / -1"><div class="bw-field-label">卡号</div><input class="input mono" id="bw-f-cardnum" style="width:100%" value="${esc(card.number || '')}" /></div>
              <div><div class="bw-field-label">到期月 / 年</div><div style="display:flex;gap:6px"><input class="input mono" id="bw-f-expm" style="width:50%" placeholder="MM" value="${esc(card.expMonth || '')}" /><input class="input mono" id="bw-f-expy" style="width:50%" placeholder="YYYY" value="${esc(card.expYear || '')}" /></div></div>
              <div><div class="bw-field-label">安全码 CVV</div><input class="input mono" id="bw-f-cvv" style="width:100%" value="${esc(card.code || '')}" /></div>
            </div>
          ` : itype === 4 ? `
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
              <div><div class="bw-field-label">名</div><input class="input" id="bw-f-first" style="width:100%" value="${esc(ident.firstName || '')}" /></div>
              <div><div class="bw-field-label">姓</div><input class="input" id="bw-f-last" style="width:100%" value="${esc(ident.lastName || '')}" /></div>
              <div><div class="bw-field-label">邮箱</div><input class="input" id="bw-f-iemail" style="width:100%" value="${esc(ident.email || '')}" /></div>
              <div><div class="bw-field-label">电话</div><input class="input" id="bw-f-iphone" style="width:100%" value="${esc(ident.phone || '')}" /></div>
              <div><div class="bw-field-label">公司 / 机构</div><input class="input" id="bw-f-icompany" style="width:100%" value="${esc(ident.company || '')}" /></div>
              <div><div class="bw-field-label">用户名</div><input class="input" id="bw-f-iuser" style="width:100%" value="${esc(ident.username || '')}" /></div>
            </div>
          ` : ''}
          <div>
            <div class="bw-field-label">备注</div>
            <textarea class="input" id="bw-f-notes" rows="3" style="width:100%" placeholder="安全备注或恢复码…">${esc(cur?.notes || '')}</textarea>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">
            <button type="button" class="btn primary" id="btn-bw-save-item" ${state.bwBusy ? 'disabled' : ''}>${state.bwBusy ? '保存中…' : '保存并同步'}</button>
          </div>
        </div>
      `;
    };

    const renderItemDetail = () => {
      if (state.bwEditMode === 'create' || state.bwEditMode === 'edit') return renderItemForm(state.bwEditMode);
      const it = state.bwSelectedItem;
      if (!it) {
        return `<div class="muted-sm" style="padding:36px 16px;text-align:center">在中间列表点击任意账号条目，即可查看账号、明文密码、动态 TOTP 验证码并一键复制或编辑。</div>`;
      }
      const revPass = Boolean(state.bwReveal[`pass:${it.id}`]);
      const revCard = Boolean(state.bwReveal[`card:${it.id}`]);
      const revCvv = Boolean(state.bwReveal[`cvv:${it.id}`]);
      const login = it.login || {};
      const card = it.card || {};
      const ident = it.identity || {};
      const totp = it.totp_live;
      const totpPct = totp ? Math.max(4, Math.min(100, Math.round((totp.remaining_sec / (totp.period || 30)) * 100))) : 0;

      return `
        <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px;margin-bottom:14px">
          <div>
            <div style="display:flex;align-items:center;gap:8px">
              <span style="font-size:16px;font-weight:700">${esc(it.name)}</span>
              <span class="chip">${esc(typeLabels[it.type] || '条目')}</span>
              ${it.favorite ? '<span class="chip route">★ 收藏</span>' : ''}
              ${it.deleted_date ? '<span class="chip danger">回收站</span>' : ''}
            </div>
            <div class="muted-sm" style="font-size:11.5px;margin-top:3px">更新时间：${esc((it.revision_date || '').slice(0, 19).replace('T', ' ') || '--')}</div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            ${it.deleted_date
              ? `<button type="button" class="btn sm primary" id="btn-bw-restore-item"><i data-lucide="rotate-ccw"></i>恢复</button>
                 <button type="button" class="btn sm" id="btn-bw-perm-del-item">彻底删除</button>`
              : `<button type="button" class="btn sm" id="btn-bw-toggle-fav" title="收藏/取消收藏"><i data-lucide="star"></i></button>
                 <button type="button" class="btn sm" id="btn-bw-edit-item"><i data-lucide="pencil"></i>编辑</button>
                 <button type="button" class="btn sm" id="btn-bw-del-item"><i data-lucide="trash-2"></i>删除</button>`
            }
          </div>
        </div>

        ${it.type === 1 ? `
          <div class="bw-field-row">
            <div style="min-width:0;flex:1">
              <div class="bw-field-label">用户名 / 账号</div>
              <div class="bw-field-val mono">${esc(login.username || '（未填）')}</div>
            </div>
            <button type="button" class="btn sm" data-bw-copy="username"><i data-lucide="copy"></i>复制</button>
          </div>
          <div class="bw-field-row">
            <div style="min-width:0;flex:1">
              <div class="bw-field-label">密码</div>
              <div class="bw-field-val mono">${login.password ? (revPass ? esc(login.password) : '••••••••••••••••') : '（未填）'}</div>
            </div>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn sm" data-bw-reveal="pass:${esc(it.id)}" title="明文查看或隐藏"><i data-lucide="${revPass ? 'eye-off' : 'eye'}"></i>${revPass ? '隐藏' : '查看'}</button>
              <button type="button" class="btn sm primary" data-bw-copy="password"><i data-lucide="copy"></i>复制密码</button>
            </div>
          </div>
          ${login.totp_configured ? `
            <div class="bw-field-row">
              <div style="min-width:0;flex:1">
                <div class="bw-field-label">二步验证 TOTP 动态码（剩余 ${totp ? totp.remaining_sec : '--'} 秒）</div>
                <div class="bw-field-val mono" style="font-size:18px;letter-spacing:2px;color:#1d4ed8">${esc(totp ? totp.code : '点击刷新')}</div>
                <div class="bw-totp-bar"><div class="bw-totp-fill" style="width:${totpPct}%"></div></div>
              </div>
              <div style="display:flex;gap:6px">
                <button type="button" class="btn sm" id="btn-bw-refresh-totp"><i data-lucide="refresh-cw"></i>刷新</button>
                <button type="button" class="btn sm" data-bw-copy="totp"><i data-lucide="copy"></i>复制</button>
              </div>
            </div>
          ` : ''}
          ${(login.uris || []).map((u, idx) => `
            <div class="bw-field-row">
              <div style="min-width:0;flex:1">
                <div class="bw-field-label">关联网站 ${idx + 1}</div>
                <div class="bw-field-val mono" style="font-size:12.5px">${esc(u)}</div>
              </div>
              <div style="display:flex;gap:6px">
                <a class="btn sm" href="${esc(/^https?:\/\//i.test(u) ? u : 'https://' + u)}" target="_blank" rel="noopener"><i data-lucide="external-link"></i>打开</a>
                <button type="button" class="btn sm" data-bw-copy-uri="${idx}"><i data-lucide="copy"></i></button>
              </div>
            </div>
          `).join('')}
        ` : it.type === 3 ? `
          <div class="bw-field-row"><div style="flex:1"><div class="bw-field-label">持卡人 / 品牌</div><div class="bw-field-val">${esc(card.cardholderName || '--')} · ${esc(card.brand || '--')}</div></div></div>
          <div class="bw-field-row">
            <div style="flex:1"><div class="bw-field-label">卡号</div><div class="bw-field-val mono">${card.number ? (revCard ? esc(card.number) : `•••• •••• •••• ${esc(card.number.slice(-4))}`) : '--'}</div></div>
            <div style="display:flex;gap:6px"><button type="button" class="btn sm" data-bw-reveal="card:${esc(it.id)}">${revCard ? '隐藏' : '查看'}</button><button type="button" class="btn sm" data-bw-copy="card_number">复制</button></div>
          </div>
          <div class="bw-field-row">
            <div style="flex:1"><div class="bw-field-label">有效期 / 安全码</div><div class="bw-field-val mono">${esc(card.expMonth || '--')}/${esc(card.expYear || '--')} · CVV ${card.code ? (revCvv ? esc(card.code) : '•••') : '--'}</div></div>
            <div style="display:flex;gap:6px"><button type="button" class="btn sm" data-bw-reveal="cvv:${esc(it.id)}">${revCvv ? '隐藏' : '查看'}</button><button type="button" class="btn sm" data-bw-copy="card_code">复制</button></div>
          </div>
        ` : it.type === 4 ? `
          <div class="bw-field-row"><div style="flex:1"><div class="bw-field-label">姓名 / 公司</div><div class="bw-field-val">${esc(`${ident.firstName || ''} ${ident.lastName || ''}`.trim() || '--')} · ${esc(ident.company || '--')}</div></div></div>
          <div class="bw-field-row"><div style="flex:1"><div class="bw-field-label">邮箱 / 电话</div><div class="bw-field-val mono">${esc(ident.email || '--')} · ${esc(ident.phone || '--')}</div></div><button type="button" class="btn sm" data-bw-copy="ident_email">复制邮箱</button></div>
        ` : ''}

        ${(it.fields || []).map((f, idx) => `
          <div class="bw-field-row">
            <div style="flex:1"><div class="bw-field-label">自定义字段 · ${esc(f.name || '未命名')}</div><div class="bw-field-val mono">${f.type === 1 && !state.bwReveal[`cf:${it.id}:${idx}`] ? '••••••••' : esc(f.value)}</div></div>
            ${f.type === 1 ? `<button type="button" class="btn sm" data-bw-reveal="cf:${esc(it.id)}:${idx}">${state.bwReveal[`cf:${it.id}:${idx}`] ? '隐藏' : '查看'}</button>` : ''}
            <button type="button" class="btn sm" data-bw-copy-cf="${idx}">复制</button>
          </div>
        `).join('')}

        ${it.notes ? `
          <div class="bw-field-row" style="align-items:flex-start">
            <div style="flex:1;min-width:0">
              <div class="bw-field-label">安全备注</div>
              <pre class="mono" style="margin:0;white-space:pre-wrap;font-size:12.5px;color:var(--text-1)">${esc(it.notes)}</pre>
            </div>
            <button type="button" class="btn sm" data-bw-copy="notes"><i data-lucide="copy"></i>复制</button>
          </div>
        ` : ''}
      `;
    };

    const renderVaultTab = () => {
      if (!unlocked) return renderUnlockGate();
      const cnt = vault.counts || {};
      const folders = vault.folders || [];
      const items = vault.items || [];
      const flt = state.bwFilter || { kind: 'all', folderId: '', trash: false };
      const catBtn = (kind, label, count, icon) => `
        <button type="button" class="bw-cat-btn ${!flt.folderId && !flt.trash && flt.kind === kind ? 'active' : ''}" data-bw-cat="${kind}">
          <span style="display:inline-flex;align-items:center;gap:7px"><i data-lucide="${icon}" style="width:14px;height:14px"></i>${label}</span>
          <span class="mono muted-sm">${count ?? 0}</span>
        </button>
      `;
      return `
        <div class="bw-workspace">
          <div class="bw-col">
            <div class="bw-nav-group-title">密码库视图</div>
            ${catBtn('all', '全部条目', cnt.all, 'layers')}
            ${catBtn('favorites', '我的收藏', cnt.favorites, 'star')}
            <div class="bw-nav-group-title">条目类型</div>
            ${catBtn('type:1', '登录账号', cnt.login, 'globe')}
            ${catBtn('type:2', '安全笔记', cnt.note, 'file-text')}
            ${catBtn('type:3', '银行卡', cnt.card, 'credit-card')}
            ${catBtn('type:4', '身份信息', cnt.identity, 'id-card')}
            <div class="bw-nav-group-title" style="display:flex;align-items:center;justify-content:space-between">
              <span>文件夹</span>
              <button type="button" class="ccs-icon-btn" id="btn-bw-add-folder" title="新建文件夹"><i data-lucide="folder-plus"></i></button>
            </div>
            ${folders.map((f) => `
              <button type="button" class="bw-cat-btn ${flt.folderId === f.id ? 'active' : ''}" data-bw-folder="${esc(f.id)}">
                <span style="display:inline-flex;align-items:center;gap:7px;overflow:hidden;text-overflow:ellipsis"><i data-lucide="folder" style="width:14px;height:14px;flex-shrink:0"></i>${esc(f.name)}</span>
              </button>
            `).join('') || '<div class="muted-sm" style="padding:4px 8px;font-size:11.5px">暂无文件夹</div>'}
            <div class="bw-nav-group-title">其他</div>
            <button type="button" class="bw-cat-btn ${flt.trash ? 'active' : ''}" data-bw-trash="1">
              <span style="display:inline-flex;align-items:center;gap:7px"><i data-lucide="trash-2" style="width:14px;height:14px"></i>回收站</span>
            </button>
          </div>

          <div class="bw-col">
            <div style="display:flex;gap:6px;align-items:center">
              <input class="input" id="inp-bw-search" style="flex:1;min-width:0" value="${esc(state.bwSearch || '')}" placeholder="搜索网站、账号、名称…" />
            </div>
            <div class="bw-list">
              ${items.length ? items.map((it) => `
                <button type="button" class="bw-item-row ${state.bwSelectedId === it.id ? 'active' : ''}" data-bw-select="${esc(it.id)}">
                  <div class="bw-item-top">
                    <span style="display:inline-flex;align-items:center;gap:6px;min-width:0;overflow:hidden;text-overflow:ellipsis">
                      <i data-lucide="${typeIcons[it.type] || 'key-round'}" style="width:13px;height:13px;flex-shrink:0"></i>
                      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(it.name)}</span>
                    </span>
                    <span style="display:inline-flex;gap:4px;flex-shrink:0">
                      ${it.favorite ? '<span style="color:#d97706">★</span>' : ''}
                      ${it.has_totp ? '<span class="chip direct" style="font-size:10px;padding:0 4px">2FA</span>' : ''}
                    </span>
                  </div>
                  <div class="bw-item-sub mono">${esc(it.subtitle || '无副标题')}</div>
                </button>
              `).join('') : '<div class="muted-sm" style="padding:28px 10px;text-align:center">当前筛选下暂无条目</div>'}
            </div>
          </div>

          <div class="bw-col">${renderItemDetail()}</div>
        </div>
      `;
    };

    const renderGeneratorTab = () => {
      const g = state.bwGenOpts;
      return `
        <div class="ccs-card" style="max-width:680px">
          <div class="ccs-card-head">
            <div>
              <div class="ccs-card-title">Bitwarden 强密码 & 助记词生成器</div>
              <div class="muted-sm">直调官方 <code>bw generate</code> 密码学随机引擎（锁库状态也能随时生成）</div>
            </div>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn sm ${g.mode === 'password' ? 'primary' : ''}" data-bw-gen-mode="password">随机密码</button>
              <button type="button" class="btn sm ${g.mode === 'passphrase' ? 'primary' : ''}" data-bw-gen-mode="passphrase">助记词短语</button>
            </div>
          </div>
          <div class="bw-gen-output mono" id="bw-gen-val">${esc(state.bwGenValue || '点击下方「立即生成」')}</div>
          <div style="display:flex;gap:8px;margin:12px 0">
            <button type="button" class="btn primary" id="btn-bw-gen-run"><i data-lucide="refresh-cw"></i>立即生成</button>
            <button type="button" class="btn" id="btn-bw-gen-copy"><i data-lucide="copy"></i>复制密码</button>
          </div>
          ${g.mode === 'password' ? `
            <div style="display:flex;flex-direction:column;gap:10px">
              <label class="muted-sm" style="display:flex;align-items:center;gap:10px">
                长度：<strong class="mono">${g.length}</strong>
                <input type="range" id="bw-gen-len" min="8" max="64" value="${g.length}" style="flex:1" />
              </label>
              <div style="display:flex;gap:14px;flex-wrap:wrap;font-size:12.5px">
                <label><input type="checkbox" data-bw-gchk="uppercase" ${g.uppercase ? 'checked' : ''} /> 大写 A-Z</label>
                <label><input type="checkbox" data-bw-gchk="lowercase" ${g.lowercase ? 'checked' : ''} /> 小写 a-z</label>
                <label><input type="checkbox" data-bw-gchk="number" ${g.number ? 'checked' : ''} /> 数字 0-9</label>
                <label><input type="checkbox" data-bw-gchk="special" ${g.special ? 'checked' : ''} /> 特殊符号 !@#$</label>
              </div>
            </div>
          ` : `
            <div style="display:flex;flex-direction:column;gap:10px">
              <label class="muted-sm" style="display:flex;align-items:center;gap:10px">
                词数：<strong class="mono">${g.words}</strong>
                <input type="range" id="bw-gen-words" min="3" max="10" value="${g.words}" style="flex:1" />
              </label>
              <div style="display:flex;gap:14px;flex-wrap:wrap;align-items:center;font-size:12.5px">
                <label>分隔符 <input class="input mono" id="bw-gen-sep" style="width:44px;text-align:center" value="${esc(g.separator)}" maxlength="2" /></label>
                <label><input type="checkbox" data-bw-gchk="capitalize" ${g.capitalize ? 'checked' : ''} /> 首字母大写</label>
                <label><input type="checkbox" data-bw-gchk="include_number" ${g.include_number ? 'checked' : ''} /> 包含数字</label>
              </div>
            </div>
          `}
        </div>
      `;
    };

    const renderAuditTab = () => {
      if (!unlocked) return renderUnlockGate();
      const au = vault.audit;
      if (!au) return '<div class="muted-sm">正在计算安全体检…</div>';
      return `
        <div class="ccs-metric-grid" style="margin-bottom:14px">
          <div class="ccs-metric-card"><div class="ccs-metric-label">密码库安全分</div><div class="ccs-metric-val mono">${au.score} 分</div><div class="ccs-metric-sub">全本机内存计算，零上传</div></div>
          <div class="ccs-metric-card"><div class="ccs-metric-label">登录条目 / 已开 2FA</div><div class="ccs-metric-val mono">${au.totp_count} / ${au.total_logins}</div><div class="ccs-metric-sub">共 ${au.total_items} 条加密记录</div></div>
          <div class="ccs-metric-card"><div class="ccs-metric-label">弱密码条目</div><div class="ccs-metric-val mono" style="color:${au.weak_count ? '#dc2626' : '#059669'}">${au.weak_count}</div><div class="ccs-metric-sub">少于 10 位或字符单一</div></div>
          <div class="ccs-metric-card"><div class="ccs-metric-label">重复复用密码</div><div class="ccs-metric-val mono" style="color:${au.reused_count ? '#d97706' : '#059669'}">${au.reused_count}</div><div class="ccs-metric-sub">涉及 ${au.reused_groups} 组重复口令</div></div>
        </div>
        <div class="grid-2">
          <div class="ccs-card">
            <div class="ccs-card-title" style="margin-bottom:8px">弱密码提醒（点击直接跳转修改）</div>
            <div class="row-list">
              ${(au.weak_items || []).length ? au.weak_items.map((x) => `<div class="row-item"><span>${esc(x.name)}</span><button type="button" class="btn sm" data-bw-audit-jump="${esc(x.id)}">去改密码</button></div>`).join('') : '<div class="muted-sm">太棒了，没有检测到弱密码</div>'}
            </div>
          </div>
          <div class="ccs-card">
            <div class="ccs-card-title" style="margin-bottom:8px">重复复用密码提醒</div>
            <div class="row-list">
              ${(au.reused_items || []).length ? au.reused_items.map((x) => `<div class="row-item"><span>${esc(x.name)}</span><button type="button" class="btn sm" data-bw-audit-jump="${esc(x.id)}">去换新密码</button></div>`).join('') : '<div class="muted-sm">没有重复密码，隔离良好</div>'}
            </div>
          </div>
        </div>
      `;
    };

    const renderSyncTab = () => `
      <div class="ccs-card" style="margin-bottom:14px">
        <div class="ccs-card-head">
          <div>
            <div class="ccs-card-title">${chartIcon('/assets/icons/bitwarden.png', 'shield-check')}如何让 Apple 密码、Google Chrome、夸克全部直接共用 Bitwarden？</div>
            <div class="muted-sm" style="margin-top:4px;line-height:1.6">${esc(ps.architecture_note || '')}</div>
          </div>
        </div>
      </div>

      <div class="bw-platform-grid" style="margin-bottom:14px">
        ${(ps.platforms || []).map((pl) => `
          <div class="login-card">
            <div class="login-card-head">
              <div class="login-card-title">${chartIcon(pl.icon, 'globe')}<span>${esc(pl.name)}</span></div>
              <span class="chip ${pl.ready ? 'success' : 'warn'}">${esc(pl.status_zh)}</span>
            </div>
            <div class="chip direct" style="align-self:flex-start">${esc(pl.sync_mode)}</div>
            <ol class="bw-step-list">${(pl.steps || []).map((s) => `<li>${esc(s)}</li>`).join('')}</ol>
            <div class="login-card-actions">
              ${(pl.actions || []).map((a) => `<button type="button" class="btn sm ${a.primary ? 'primary' : ''}" data-bw-open-platform="${esc(a.target)}">${esc(a.label)}</button>`).join('')}
            </div>
          </div>
        `).join('')}
      </div>

      <div class="ccs-card">
        <div class="ccs-card-head">
          <div>
            <div class="ccs-card-title"><i data-lucide="upload"></i>一键汇总导入：把 Apple 密码 / Google Chrome / 夸克存量密码迁入 Bitwarden</div>
            <div class="muted-sm">文件仅在本机 <code>0600</code> 临时权限下交给官方 <code>bw import</code> 写入你的加密库，导入完成立刻粉碎临时文件并云端同步</div>
          </div>
          <span class="chip ${unlocked ? 'success' : 'warn'}">${unlocked ? '密码库已解锁，可立即导入' : '请先在「密码库」页解锁'}</span>
        </div>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:8px">
          <select class="select" id="sel-bw-import-fmt">
            ${(st.import_formats || []).map((f) => `<option value="${esc(f.id)}" ${state.bwImportFormat === f.id ? 'selected' : ''}>${esc(f.label)}</option>`).join('')}
          </select>
          <input type="file" id="inp-bw-import-file" accept=".csv,.json,.1pux" class="input" style="max-width:280px" />
          <button type="button" class="btn primary" id="btn-bw-import-run" ${(!unlocked || !state.bwImportText || state.bwBusy) ? 'disabled' : ''}>
            <i data-lucide="upload"></i>${state.bwBusy ? '正在导入并同步…' : `导入到 Bitwarden${state.bwImportName ? `（${esc(state.bwImportName)}）` : ''}`}
          </button>
        </div>
      </div>
    `;

    return `
      ${pageHeader(
        'shield-check',
        '密码库',
        '',
        headerActions
      )}
      <div class="ccs-body ${unlocked ? '' : 'bw-access-page'}">
        <div class="bw-subtabs">
          <button type="button" class="bw-subtab ${sub === 'vault' ? 'active' : ''}" data-bw-subtab="vault"><i data-lucide="key-round" style="width:14px;height:14px"></i>密码库${unlocked ? ` (${vault.counts?.all ?? 0})` : ''}</button>
          <button type="button" class="bw-subtab ${sub === 'generator' ? 'active' : ''}" data-bw-subtab="generator"><i data-lucide="wand-sparkles" style="width:14px;height:14px"></i>密码生成器</button>
          <button type="button" class="bw-subtab ${sub === 'audit' ? 'active' : ''}" data-bw-subtab="audit"><i data-lucide="shield-alert" style="width:14px;height:14px"></i>安全体检</button>
          <button type="button" class="bw-subtab ${sub === 'sync' ? 'active' : ''}" data-bw-subtab="sync"><i data-lucide="refresh-cw" style="width:14px;height:14px"></i>Apple / Chrome / 夸克联动与导入</button>
        </div>
        ${sub === 'vault' ? renderVaultTab() : sub === 'generator' ? renderGeneratorTab() : sub === 'audit' ? renderAuditTab() : renderSyncTab()}
      </div>
    `;
  }

  async function loadBitwardenItems(force = false) {
    const latest = beginRead('vault-items');
    const flt = state.bwFilter || { kind: 'all', folderId: '', trash: false };
    const params = new URLSearchParams();
    if (state.bwSearch) params.set('search', state.bwSearch);
    if (flt.folderId) params.set('folder_id', flt.folderId);
    if (flt.trash) params.set('trash', '1');
    else if (flt.kind === 'favorites') params.set('favorite', '1');
    else if (flt.kind && flt.kind.startsWith('type:')) params.set('type', flt.kind.slice(5));
    if (force) params.set('force', '1');
    const r = await apiGet('/api/bitwarden/items?' + params.toString());
    if (!latest() || !state.bwStatus?.unlocked) return;
    if (r?.locked) {
      const status = await apiGet('/api/bitwarden/status?force=1').catch(() => state.bwStatus);
      if (!latest()) return;
      state.bwStatus = status;
      state.bwVault = null;
      state.bwSelectedItem = null;
      return;
    }
    if (r?.ok) state.bwVault = r;
  }

  function renderAgents() {
    const sub = state.agentsSubView || 'dispatch';
    const ag = state.agents || {};
    if (!state.agents && sub !== 'assistant') return '<div class="loading-state">正在读取智能体状态…</div>';
    const bookAgents = ag.book_agents || [];
    const pol = ag.policy || { sensitivity: 'balanced' };
    const highRisk = ag.high_risk_approvals || [];
    const silentObs = ag.silent_observations || [];
    const lk = state.agentLocks || { active_count: 0, leases: [], recent_history: [] };
    const hi = state.hermesIncidents || {};
    const hiCfg = hi.config || { enabled: true, auto_dispatch_l1: true, auto_dispatch_l2: true, auto_dispatch_l3: true, cooldown_minutes: 15, max_dispatches_per_hour: 6 };
    const hiStats = hi.stats || {};
    const hiList = (hi.incidents || []).slice(0, 6);
    const hiHourly = Number(hi.dispatches_last_hour || 0);
    const hiCap = Number(hiCfg.max_dispatches_per_hour || 6);
    const thermal = state.thermalDispatch;
    const thermalReasons = {
      temperature_limit: '高温暂停',
      cooling: '等待降温',
      temperature_unavailable: '等待读数',
      device_unavailable: '设备离线',
    };

    const agentsSubItems = [
      ['dispatch', '运行概览'],
      ['assistant', '个人助理'],
      ['roster', '成员'],
      ['incidents', '故障记录'],
      ['sync', highRisk.length ? `审批 ${highRisk.length} · 同步` : '同步与审批'],
    ];

    return `
      ${pageHeader(
        'bot',
        '智能体调度',
        '双机在线状态、会话路由与任务派发'
      )}
      <div class="ccs-body bnt-page agents-page">
        <div class="bnt-subbar">
          <div class="segmented" role="group" aria-label="智能体调度视图">
            ${agentsSubItems.map(([k, label]) => `<button type="button" aria-pressed="${sub === k}" class="seg-btn ${sub === k ? 'active' : ''}" data-agents-sub="${k}">${esc(label)}</button>`).join('')}
          </div>
          ${sub === 'sync' ? `<div class="bnt-subbar-right">
            <button class="btn sm" id="btn-sync-bus-all"><i data-lucide="refresh-cw"></i>同步全系统</button>
            ${state.syncBus?.version != null ? `<span class="mono muted-sm">总线 v${esc(state.syncBus.version)}</span>` : ''}
          </div>` : ''}
        </div>
        ${sub === 'assistant' ? '<section class="bnt-card" id="pa-hermes-hub-card" aria-label="Mini 个人助理"></section>' : `
        <div class="ops-metrics">
          <span>智能体 <strong>${bookAgents.length}</strong></span>
          <span>近一小时抢修 <strong>${hiHourly} / ${hiCap}</strong></span>
          <span>写锁 <strong>${lk.active_count || 0}</strong></span>
          <span>待审批 <strong>${highRisk.length}</strong></span>
        </div>

        ${highRisk.length && ['sync', 'dispatch'].includes(sub) ? `
          <div class="bnt-approval-dock">
            <div class="bnt-card-head" style="margin-bottom:8px">
              <div class="bnt-card-title"><i data-lucide="shield-alert" style="width:15px;height:15px"></i>待你审批的高风险改动（${highRisk.length}）</div>
              <span class="muted-sm">批准后立即生效</span>
            </div>
            <div class="ccs-stack">
              ${highRisk.map((it) => `<div class="ccs-row-card"><div class="ccs-row-body"><div class="ccs-row-top"><span class="chip warning">高风险</span><h3 class="ccs-row-title">${esc(it.title)}</h3></div><div class="ccs-row-sub">${esc(it.summary)}</div></div>
                <div class="ccs-row-actions"><button class="btn sm primary" data-approve-item="${esc(it.id)}" data-src="${esc(it.source)}">批准</button>
                  ${it.source === 'rsi' || it.source === 'radar' ? `<button class="btn sm" data-reject-item="${esc(it.id)}" data-src="${esc(it.source)}">忽略</button>` : ''}
                </div></div>`).join('')}
            </div>
          </div>
        ` : ''}

        `}
        ${sub === 'dispatch' ? `
          <div class="bnt-card" id="thermal-dispatch-status">
            <div class="bnt-card-head">
              <div class="bnt-card-title">温控派单</div>
              <span class="chip ${thermal?.ok ? 'direct' : 'warn'}">${thermal?.ok ? 'Mini 调度中' : '等待 Mini 状态'}</span>
            </div>
            ${thermal?.ok ? `
              <div class="ops-metrics">
                ${[['book', 'MacBook'], ['mini', 'Mac mini']].map(([key, label]) => {
                  const sample = thermal.devices?.[key];
                  if (!sample) return '';
                  const current = Number.isFinite(sample.temperature_c) ? `${sample.temperature_c.toFixed(1)}°` : '—';
                  return `<span>${label} <strong>${current} / ${esc(sample.limit_c)}°</strong> ${thermalReasons[sample.reason] || '可派发'}</span>`;
                }).join('')}
                <span>排队 <strong>${Number(thermal.counts?.queued || 0)}</strong></span>
                <span>运行 <strong>${Number(thermal.counts?.running || 0)}</strong></span>
              </div>` : ''}
          </div>
          <div class="bnt-grid-2 agents-overview">

            <div class="bnt-stack">
              <div class="bnt-card">
                <div class="bnt-card-head">
                  <div class="bnt-card-title"><i data-lucide="bar-chart-3" style="width:15px;height:15px"></i>调度与并发总览</div>
                  <span class="muted-sm">实时状态分布</span>
                </div>
                <div id="ec-agents-overview" class="bnt-echart" style="height:190px"></div>
              </div>

              <div class="bnt-card">
                <div class="bnt-card-head">
                  <div class="bnt-card-title"><i data-lucide="lock" style="width:15px;height:15px"></i>文件写锁</div>
                  <button type="button" class="btn sm" id="btn-locks-refresh">刷新</button>
                </div>
                ${(lk.leases || []).length ? `
                  <div class="row-list" style="max-height:170px;overflow-y:auto">
                    ${(lk.leases || []).map((l) => `
                      <div class="row-item">
                        <div style="flex:1;min-width:0">
                          <div style="font-weight:600;font-size:12px">${esc(l.agent)} <span class="mono muted-sm">${esc(l.task_id || l.lease_id)}</span></div>
                          <div class="muted-sm mono" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc((l.paths || []).join(', '))}</div>
                          <div class="muted-sm">到期：${esc((l.expires_at || '').replace('T', ' '))}</div>
                        </div>
                        <button type="button" class="btn sm" data-release-lock="${esc(l.lease_id)}">释放锁</button>
                      </div>
                    `).join('')}
                  </div>
                ` : `<div class="muted-sm" style="padding:8px 0">无活跃写锁</div>`}
              </div>
            </div>
          </div>
        ` : ''}

        ${sub === 'roster' ? `
          <div class="bnt-grid-2">
            <div class="bnt-card">
              <div class="bnt-card-head">
                <div class="bnt-card-title"><img class="bnt-ico" src="/assets/icons/macbook.png" alt="" />MacBook 主力机负责</div>
                <span class="chip direct">${bookAgents.length} 个</span>
              </div>
              <div class="ccs-stack">
                ${bookAgents.map((a) => `
                  <div class="ccs-row-card" style="min-height:56px">
                    <div class="ccs-icon-box"><img src="${esc(a.icon)}" alt="" onerror="this.style.display='none'" /></div>
                    <div class="ccs-row-body">
                      <div class="ccs-row-top"><h3 class="ccs-row-title">${esc(a.name)}</h3><span class="chip direct">${esc(a.trigger)}</span></div>
                      <div class="ccs-row-sub">${esc(a.role)}</div>
                    </div>
                  </div>
                `).join('')}
              </div>
            </div>
          </div>
        ` : ''}

        ${sub === 'incidents' ? `
          <div class="bnt-card">
            <div class="bnt-card-head">
              <div class="bnt-card-title"><i data-lucide="zap" style="width:15px;height:15px"></i>Hermes 消息触发抢修总线</div>
              <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                <span class="chip ${hiCfg.enabled ? 'success' : 'muted'}">${hiCfg.enabled ? '事件驱动已开启' : '已暂停'}</span>
                <span class="chip direct">近1小时派发 ${hiHourly} / ${hiCap}</span>
                <span class="muted-sm">同指纹冷却 ${esc(hiCfg.cooldown_minutes || 15)}m</span>
              </div>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">
              <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                <button type="button" class="btn sm ${hiCfg.enabled ? 'primary' : ''}" id="btn-hi-toggle">${hiCfg.enabled ? '已启用抢修总线' : '开启抢修总线'}</button>
                <button type="button" class="btn sm ${hiCfg.auto_dispatch_l1 ? 'primary' : ''}" data-hi-tier="auto_dispatch_l1">L1 接口失效自动自愈</button>
                <button type="button" class="btn sm ${hiCfg.auto_dispatch_l2 ? 'primary' : ''}" data-hi-tier="auto_dispatch_l2">L2 数据修改先备份待审</button>
                <button type="button" class="btn sm ${hiCfg.auto_dispatch_l3 ? 'primary' : ''}" data-hi-tier="auto_dispatch_l3">L3 权限失效推直达入口</button>
              </div>
              <div style="display:flex;gap:6px;align-items:center">
                <button type="button" class="btn sm" id="btn-hi-dryrun">演练测试 (Dry-Run)</button>
                <button type="button" class="btn sm" id="btn-hi-clear">清空记录</button>
                <button type="button" class="btn sm" id="btn-hi-refresh">刷新</button>
              </div>
            </div>
            <div class="muted-sm" style="margin-bottom:8px">
              累计接收 ${Number(hiStats.total_received || 0)} 条 · 实单派发 ${Number(hiStats.total_dispatched || 0)} 条 · 冷却/限流抑制 ${Number(hiStats.total_suppressed || 0)} 条 · 自动过滤 499/客户端断连噪声
            </div>
            ${hiList.length ? `
              <div class="row-list" style="max-height:280px;overflow-y:auto">
                ${hiList.map((inc) => {
                  const st = String(inc.status || '');
                  const stChip = st === 'dispatched' ? 'success' : st === 'dry_run_ok' ? 'direct' : st.startsWith('suppressed') ? 'muted' : 'warn';
                  const stLabel = st === 'dispatched' ? '已派发 Hermes' : st === 'dry_run_ok' ? '演练通过' : st.startsWith('suppressed:') ? `抑制(${st.slice(11)})` : (st || '处理中');
                  return `
                    <div class="ccs-row-card" style="padding:8px 10px">
                      <div class="ccs-row-body">
                        <div class="ccs-row-top" style="gap:6px">
                          <span class="chip ${inc.tier === 'L3' ? 'warn' : inc.tier === 'L2' ? 'direct' : 'success'}">${esc(inc.tier || 'L1')}</span>
                          <span class="chip ${stChip}">${esc(stLabel)}</span>
                          <strong style="font-size:12px">${esc(inc.summary || '')}</strong>
                          <span class="muted-sm" style="margin-left:auto">${esc((inc.ts || '').slice(11, 19))}</span>
                        </div>
                        <div class="ccs-row-sub">${esc(inc.host || 'book')} · ${esc(inc.endpoint || inc.source || '')} · ${esc(inc.dispatch?.summary || inc.error || '')}</div>
                      </div>
                    </div>`;
                }).join('')}
              </div>
            ` : '<div class="muted-sm">暂无事件记录，系统出现接口 5xx、数据写库异常或权限过期时会自动分级触发 Hermes。</div>'}
          </div>
        ` : ''}

        ${sub === 'sync' ? `
          <div class="bnt-grid-2">
            <div class="bnt-stack">
              <div class="bnt-card">
                <div class="bnt-card-head"><div class="bnt-card-title">各模块更新频率设置</div></div>
                <div class="row-list">
                  ${((state.syncBus && state.syncBus.tiers) || []).map((t) => `
                    <div class="row-item">
                      <div style="flex:1;min-width:0">
                        <div style="font-weight:500">${esc(t.name)} <span class="chip ${t.mode === 'realtime' ? 'success' : t.mode === 'hybrid' ? 'action' : ''}">${t.mode === 'realtime' ? '实时' : t.mode === 'hybrid' ? '实时+定时' : '定时'}</span></div>
                        <div class="muted-sm">${esc(t.desc)}</div>
                      </div>
                      <select class="select" style="height:28px;font-size:12px" data-tier-mode="${esc(t.id)}">
                        <option value="realtime:2" ${t.mode === 'realtime' ? 'selected' : ''}>实时联动</option>
                        <option value="scheduled:30" ${t.mode === 'scheduled' && t.interval_sec <= 30 ? 'selected' : ''}>每 30 秒</option>
                        <option value="scheduled:60" ${t.mode === 'scheduled' && t.interval_sec > 30 && t.interval_sec <= 60 ? 'selected' : ''}>每 1 分钟</option>
                        <option value="scheduled:300" ${t.mode === 'scheduled' && t.interval_sec > 60 && t.interval_sec <= 300 ? 'selected' : ''}>每 5 分钟</option>
                        <option value="hybrid:1800" ${t.mode === 'hybrid' || t.interval_sec > 300 ? 'selected' : ''}>改后联动+30分</option>
                      </select>
                    </div>
                  `).join('')}
                </div>
              </div>
              <div class="bnt-card">
                <div class="bnt-card-head"><div class="bnt-card-title">随口记事与日程安排</div><span class="chip direct">苹果日历 / 备忘录</span></div>
                <div style="display:flex;gap:8px;margin-bottom:10px">
                  <input class="input" id="quick-note-input" style="flex:1" placeholder="输入一句话：明天下午 3 点提醒我复盘股票…" />
                  <button class="btn primary" id="btn-quick-note-send">识别写入</button>
                </div>
                <div id="quick-note-result" class="muted-sm">自动按关键词区分日程、待办、记账、收藏与偏好并同步归档。</div>
              </div>
            </div>

            <div class="bnt-stack">
              <div class="bnt-card">
                <div class="bnt-card-head">
                  <div class="bnt-card-title">进化审批策略（已降噪）</div>
                  <div class="segmented">
                    <button class="seg-btn ${pol.sensitivity === 'quiet' ? 'active' : ''}" data-evo-sens="quiet">安静</button>
                    <button class="seg-btn ${pol.sensitivity === 'balanced' ? 'active' : ''}" data-evo-sens="balanced">平衡</button>
                    <button class="seg-btn ${pol.sensitivity === 'strict' ? 'active' : ''}" data-evo-sens="strict">全审</button>
                  </div>
                </div>
                ${!highRisk.length ? '<div class="muted-sm" style="padding:8px 0">当前没有需要你操心的高风险改动。</div>' : '<div class="muted-sm" style="padding:4px 0">高风险待审项已置顶在页面顶部审批栏。</div>'}
                ${silentObs.length ? `<details style="margin-top:8px"><summary class="muted-sm" style="cursor:pointer">已静默归档的低优观察（${silentObs.length} 条）</summary><div class="row-list" style="margin-top:6px">${silentObs.map((s) => `<div class="row-item"><div><div style="font-weight:500">${esc(s.title)}</div><div class="muted-sm">${esc(s.summary)}</div></div></div>`).join('')}</div></details>` : ''}
              </div>
              <div class="bnt-card">
                <div class="bnt-card-head"><div class="bnt-card-title">最近实时变更联动记录</div></div>
                ${((state.syncBus && state.syncBus.recent_events) || []).length ? `
                  <div class="row-list" style="max-height:240px;overflow-y:auto">
                    ${state.syncBus.recent_events.slice(0, 12).map((ev) => `<div class="row-item"><div><div style="font-weight:500">${esc(ev.summary)}</div><div class="muted-sm mono">${esc((ev.ts || '').replace('T', ' '))} · ${esc(ev.source)}</div></div><span class="chip success">已联动</span></div>`).join('')}
                  </div>
                ` : '<div class="muted-sm" style="padding:14px 0">修改供应商、防休眠、策略或自进化档案时会自动在此记录并联动刷新全系统。</div>'}
              </div>
            </div>
          </div>
        ` : ''}
      </div>
    `;
  }

  // =========================================================================
  // TAB 7: PROJECTS & PORTS
  // =========================================================================
  const workbenchStates = window.FleetV2Routes?.workbenchStates || {};
  const workbenchHosts = { book: 'MacBook', mini: 'Mac mini' };
  const workbenchLinks = { local: '本机采样', thunderbolt: '雷雳直连', tailscale_ssh: 'Tailscale SSH' };
  const workbenchPages = {
    overview: '总览', agents: '智能体', projects: '项目与端口', 'gw-usage': '用量与费用',
    automations: '自动化', 'gw-providers': '模型路由', 'gw-logs': '请求记录', fleet: '设备',
  };
  const workbenchClock = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit',
    minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });

  function workbenchTime(value) {
    if (!Number.isFinite(value) || value <= 0 || value > 8640000000000) return '—';
    const date = new Date(value * 1000);
    return `<time datetime="${date.toISOString()}" title="${date.toISOString()}">${esc(workbenchClock.format(date))}</time>`;
  }

  function workbenchDuration(value) {
    if (!Number.isFinite(value) || value < 0) return '—';
    if (value < 60) return `${Math.floor(value)} 秒`;
    return [[86400, '天'], [3600, '小时'], [60, '分']].map(([unit, name]) => {
      const n = Math.floor(value / unit);
      value %= unit;
      return n ? `${n} ${name}` : '';
    }).filter(Boolean).join(' ');
  }

  function renderWorkbenchOverview() {
    const snapshot = state.workbenches;
    const retry = '<button type="button" id="btn-workbench-refresh" class="btn sm" title="重读最近一次巡检记录"><i data-lucide="refresh-cw"></i>刷新</button>' +
      '<button type="button" class="btn sm" id="btn-run-heal-top"><i data-lucide="shield-check"></i>双机修复</button>';
    const header = pageHeader('panels-top-left', '全局工作台', '分类查看两台 Mac 的工作台和服务', retry);
    if (!snapshot) {
      const msg = state.workbenchReadFailed ? '暂时读不到巡检数据。可点「刷新」重试。' : '正在读取工作台状态…';
      return `${header}<div class="ccs-body"><div class="loading-state" role="status">${msg}</div></div>`;
    }

    const interval = snapshot.sample_interval_seconds;
    const filter = state.workbenchFilters;
    const rows = window.FleetV2Routes.workbenchRows(snapshot, state.workbenchReadFailed);
    const { groups } = snapshot;
    const scoped = rows.filter(row => (filter.host === 'all' || filter.host === row.host) &&
      (filter.group === 'all' || filter.group === row.group));
    const counts = Object.fromEntries(Object.keys(workbenchStates).map(key => [key, scoped.filter(row => row.status === key).length]));
    const visible = scoped.filter(row => (!filter.item || row.id === filter.item) &&
      (filter.status === 'all' || row.status === filter.status));
    const selected = rows.find(item => item.id === filter.item);
    const focused = !!filter.item || filter.status !== 'all' || filter.host !== 'all' || filter.group !== 'all';
    const controls = `
      ${focused ? `<div class="wb-applied"><span>${esc(selected?.name || (filter.item ? '该服务已不在当前清单' : '当前筛选'))} · ${visible.length} 项</span><button type="button" class="btn sm" id="wb-reset">清除筛选</button></div>` : ''}
      <div class="workbench-toolbar">
        <div class="workbench-tags" aria-label="按用途筛选">
          ${[['all', '全部分类'], ...groups.map(g => [g.id, g.label])].map(([key, name]) =>
            `<button type="button" class="btn sm" data-wb-group="${esc(key)}" aria-pressed="${filter.group === key}">${esc(name)}</button>`
          ).join('')}
        </div>
        <label class="workbench-host-filter"><span>设备</span><select id="sel-workbench-host" class="input">
          ${[['all', '两台 Mac'], ...Object.entries(workbenchHosts)].map(([key, name]) =>
            `<option value="${key}" ${filter.host === key ? 'selected' : ''}>${name}</option>`
          ).join('')}
        </select></label>
      </div>
      <section class="workbench-health" aria-label="状态分布">
        <div class="workbench-health-head">
          <strong>服务巡检</strong><span>${state.workbenchReadFailed ? '上次采样' : '采样'} ${workbenchTime(snapshot.checked_at)} · 每 ${Math.round(interval / 60)} 分钟</span>
        </div>
        <div class="workbench-meter" aria-hidden="true">
          ${Object.entries(counts).filter(([, count]) => count > 0).map(([key, count]) =>
            `<span class="wb-color-${key}" style="flex:${count}"></span>`
          ).join('')}
        </div>
        <div class="workbench-counts" aria-label="按状态筛选">
          ${[['all', '全部'], ...Object.entries(workbenchStates)].map(([key, name]) =>
            `<button type="button" class="workbench-count wb-color-${key}" data-wb-status="${key}" aria-pressed="${filter.status === key}"><span>${name}</span><strong>${key === 'all' ? scoped.length : counts[key]}</strong></button>`
          ).join('')}
        </div>
        ${state.workbenchReadFailed ? '<p class="workbench-hint" role="status">读取失败，已保留上次采集结果。</p>' : ''}
      </section>
    `;
    const lists = groups.map(group => {
      const priority = { abnormal: 0, unknown: 1, running: 2, scheduled: 3, idle: 4, disabled: 5 };
      const items = visible.filter(row => row.group === group.id).sort((a,b) => priority[a.status] - priority[b.status]);
      if (!items.length) return '';
      const bad = items.filter(row => row.status === 'abnormal').length;
      const unknown = items.filter(row => row.status === 'unknown').length;
      const expand = focused || bad > 0;
      return `<details class="workbench-disclosure" data-fold="workbench-${esc(group.id)}-${focused ? 'filtered' : 'all'}" ${expand ? 'open' : ''}>
        <summary><i data-lucide="${esc(group.icon)}"></i>${esc(group.label)}
          <span>${items.length} 项</span>
          ${bad ? `<b class="wb-warning">${bad} 异常</b>` : ''}
          ${unknown ? `<b class="wb-uncertain">${unknown} 待核验</b>` : ''}
        </summary>
        <div class="workbench-group">
        ${items.map(row => {
          const host = workbenchHosts[row.host] || '未知设备';
          const link = workbenchLinks[row.link] || '链路未确认';
          const oldExit = Number.isInteger(row.last_exit) && row.last_exit !== 0 && row.status !== 'abnormal'
            ? ` · 上次退出码 ${row.last_exit}` : '';
          const detail = row.stale ? `${state.workbenchReadFailed ? '本轮读取失败' : '采样已失效'} · 历史记录为「${row.detail || '未确认'}」` :
            (row.status === 'abnormal' && Number.isInteger(row.last_exit) && row.last_exit !== 0 && !String(row.detail).includes('退出码')
              ? `${row.detail} · 退出码 ${row.last_exit}` : row.detail);
          const guide = row.status !== 'abnormal' ? '' : row.id === 'stockdb'
            ? '请核对 Mini 上的只读程序和启动路径，主数据服务另行检查。'
            : row.id === 'task-intake-book' || row.id === 'task-intake-mini'
              ? '请检查这台 Mac 的网络连接和最近一次收集记录。' : '';
          const tab = Object.hasOwn(workbenchPages, row.tab) ? row.tab : '';
          return `<article class="workbench-row" data-wb-item="${esc(row.id)}" data-wb-host="${esc(row.host)}" data-wb-state="${row.status}">
            <div class="workbench-identity" title="${esc(row.summary)}">
              <img src="/assets/icons/${row.host === 'mini' ? 'macmini' : 'macbook'}.png" alt="" />
              <div><h3>${esc(row.name)}</h3><p>${esc(row.summary)}</p>
              <div class="workbench-meta">${host}${row.port ? ` · 端口 ${esc(row.port)}` : ''}${row.pid ? ` · 进程 ${esc(row.pid)}` : ''}</div></div>
            </div>
            <div class="workbench-result">
              <span class="workbench-pill wb-color-${row.status}"><span></span>${workbenchStates[row.status]}</span>
              <div>${esc(detail)}${oldExit}${guide ? `<small class="workbench-hint">${guide}</small>` : ''}</div>
            </div>
            ${row.started_at ? `<dl class="workbench-time"><dt>启动时间</dt><dd>${workbenchTime(row.started_at)}</dd></dl>` : '<span class="wb-unset"></span>'}
            ${Number.isFinite(row.uptime) ? `<dl class="workbench-time"><dt>采样时已运行</dt><dd>${workbenchDuration(row.uptime)}</dd></dl>` : '<span class="wb-unset"></span>'}
            <dl class="workbench-time workbench-check"><dt>最近检查 · ${link}</dt><dd>${workbenchTime(row.checked_at)}</dd></dl>
            ${tab ? `<button type="button" class="btn sm workbench-open" data-jump-tab="${tab}">${workbenchPages[tab]}<i data-lucide="arrow-up-right"></i></button>` : ''}
          </article>`;
        }).join('')}
      </div></details>`;
    }).join('');
    return `${header}<div class="ccs-body workbench-page">${controls}${lists ||
      '<p class="workbench-empty" role="status">当前筛选下没有对应的工作台。</p>'}</div>`;
  }

  let workbenchRequest = null;
  let workbenchReadAt = 0;
  function loadWorkbenchOverview(maxAge = 0) {
    if (workbenchRequest) return workbenchRequest;
    if (maxAge && Date.now() - workbenchReadAt < maxAge) return Promise.resolve();
    const routes = window.FleetV2Routes;
    if (!routes) {
      state.workbenchReadFailed = true;
      return Promise.resolve();
    }
    const ctrl = new AbortController();
    const timeout = setTimeout(() => ctrl.abort(), 5500);
    workbenchRequest = apiGet(routes.workbenchUrl, ctrl.signal).then(result => {
      const snapshot = routes.parseWorkbench(result);
      const previous = state.workbenches?.checked_at;
      if (previous && previous <= Date.now() / 1000 + 30 && snapshot.checked_at < previous) {
        throw new Error('采样时间倒退');
      }
      state.workbenches = snapshot;
      state.workbenchReadFailed = false;
    }).catch(() => {
      state.workbenchReadFailed = true;
    }).finally(() => {
      clearTimeout(timeout);
      workbenchRequest = null;
      workbenchReadAt = Date.now();
      if (state.tab === 'overview') updateOverviewReadings();
    });
    return workbenchRequest;
  }

  function clearFilteredFolds() {
    for (const key of rememberedFolds.keys()) {
      if (key.startsWith('workbenches:workbench-') && key.includes('-filtered:')) rememberedFolds.delete(key);
    }
  }

  function openWorkbench(status = 'all', item = '') {
    state.workbenchFilters = { group: 'all', host: 'all', status, item };
    clearFilteredFolds();
    return switchTab('workbenches');
  }

  function portAuditSummary(audit) {
    const at = Date.parse(audit?.scanned_at || '');
    if (!audit?.ok || !Number.isFinite(at)) return { text: '尚未完成端口体检', tone: 'warning' };
    if (Date.now() - at > 120000 || Date.now() - at < -30000) return { text: '端口体检结果已过期', tone: 'warning' };
    if (!audit.complete) return { text: '双机采集不完整 · 结果待确认', tone: 'warning' };
    const text = `台账冲突 ${audit.static_duplicates} · 已知风险 ${audit.known_risks} · 未登记 ${audit.unregistered} · 暴露 ${audit.wildcard_exposed} · 隧道异常 ${audit.tunnels_failed}`;
    return { text, tone: (audit.static_duplicates || audit.known_risks || audit.unregistered || audit.wildcard_exposed || audit.tunnels_failed) ? 'warning' : 'success' };
  }

  function renderProjects() {
    const pr = state.ports || {};
    const audit = portAuditSummary(state.portAudit);
    const entries = pr.entries || pr.ports || [];

    return `
      ${pageHeader(
        'folder',
        '项目与端口',
        `${entries.length} 个已登记端口 · ${audit.text}`,
        `<div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn sm primary" id="btn-port-audit"><i data-lucide="shield-check"></i>双机端口体检</button>
        </div>`
      )}
      <div class="ccs-body bnt-page">
        <div class="bnt-card">
          <div class="bnt-card-head"><div class="bnt-card-title"><i data-lucide="network" style="width:15px;height:15px"></i>双机端口分类与守护拓扑</div><span class="chip ${audit.tone}">${esc(audit.text)}${state.portAudit?.scanned_at ? ` · ${esc(state.portAudit.scanned_at)}` : ''}</span></div>
          <div id="ec-projects-topology"></div>
        </div>
        <div class="bnt-grid-2" style="margin-bottom:14px">
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title"><i data-lucide="chart-column" style="width:15px;height:15px"></i>端口分类占用分布</div><span class="chip success"></span></div>
            <div id="ec-projects-ports" class="bnt-echart" style="height:210px"></div>
          </div>
          <div class="bnt-card">
            <div class="bnt-card-head"><div class="bnt-card-title">端口台账</div></div>
            <div class="row-list" style="max-height:220px;overflow-y:auto">
              ${entries.map((e) => `<div class="row-item"><div><span class="mono" style="font-weight:600;margin-right:8px">${esc(e.port)}</span><span>${esc(e.desc || e.service || e.name)}</span></div><span class="chip">${esc(e.host || 'book')}</span></div>`).join('')}
            </div>
          </div>
        </div>

      </div>
    `;
  }

  function renderCleanupCenter() {
    const providers = state.magpie?.providers || [];
    const groups = state.magpie?.config?.routing_groups || state.magpie?.routing_groups || [];
    const billingGroups = state.billingHub?.groups || [];
    const billingItems = billingGroups.flatMap(group =>
      (group.items || []).map(item => ({ ...item, groupTitle: group.title || '' })));
    const customBilling = billingItems.filter(item => item.is_custom);
    const ledgerEntries = state.ledger?.entries || [];
    const projects = state.projects || [];
    const automations = state.automations?.tasks || [];
    const mcpCount = (state.magpie?.mcp_servers || []).length;
    const pricingCount = (state.magpie?.model_pricing || []).length;
    const promptCount = (state.magpie?.prompts || []).length;
    const removableProviders = providers.filter(item => !item.is_current && !item.subscription);
    const protectedProviders = providers.filter(item => item.is_current || item.subscription);

    const query = state.cleanupProjectSearch.trim().toLowerCase();
    const filteredProjects = projects
      .filter(item => !query || `${item.name} ${item.zh_title || ''}`.toLowerCase().includes(query))
      .sort((a, b) => String(a.updated_at || '').localeCompare(String(b.updated_at || '')));
    const projectLimit = state.cleanupShowAllProjects ? filteredProjects.length : 12;
    const visibleProjects = filteredProjects.slice(0, projectLimit);
    const totalDirect = removableProviders.length + groups.length + customBilling.length + ledgerEntries.length;

    const statePill = (text, tone = '') => `<span class="cleanup-pill ${esc(tone)}">${esc(text)}</span>`;
    const empty = text => `<div class="cleanup-empty">${esc(text)}</div>`;
    const supplierRows = providers.length ? providers.map(item => {
      const blocked = item.is_current || item.subscription;
      const blocker = item.is_current ? '当前正在使用' : item.subscription ? '订阅账号需在账号页退出' : '';
      return `
        <div class="cleanup-row">
          <span class="cleanup-row-icon">${chartIcon(aiBrandIcon(item.name || item.id), 'server')}</span>
          <div class="cleanup-row-main">
            <strong>${esc(item.name || item.id)}</strong>
            <small>${esc(item.app_type || '')} · ${esc(item.default_model || item.base_host || item.id)}</small>
          </div>
          ${blocked ? statePill(blocker, item.is_current ? 'active' : 'protected') : statePill('可删除', 'ready')}
          <button type="button" class="btn sm danger" data-cleanup-provider
            data-app-type="${esc(item.app_type || '')}" data-provider-id="${esc(item.id || '')}"
            data-name="${esc(item.name || item.id || '')}" ${blocked ? 'disabled' : ''}>
            <i data-lucide="trash-2"></i>删除
          </button>
        </div>`;
    }).join('') : empty('当前没有可读取的模型供应商。');

    const groupRows = groups.length ? groups.map(group => `
      <div class="cleanup-row">
        <span class="cleanup-row-icon">${chartIcon('', 'route')}</span>
        <div class="cleanup-row-main">
          <strong>${esc(group.name || group.id)}</strong>
          <small>${esc(group.strategy || 'smart')} · ${(group.members || []).length} 个成员 · ${esc(group.note || group.id)}</small>
        </div>
        ${statePill(group.enabled === false ? '已停用' : '配置存在', 'muted')}
        <button type="button" class="btn sm danger" data-cleanup-group="${esc(group.id)}" data-name="${esc(group.name || group.id)}">
          <i data-lucide="trash-2"></i>删除
        </button>
      </div>`).join('') : empty('当前没有自定义路由组。');

    const billingRows = customBilling.length ? customBilling.map(item => `
      <div class="cleanup-row">
        <span class="cleanup-row-icon">${chartIcon(item.icon, item.glyph || 'wallet')}</span>
        <div class="cleanup-row-main">
          <strong>${esc(item.name)}</strong>
          <small>${esc(item.groupTitle)} · ${esc(item.billing_type || 'subscription')}</small>
        </div>
        ${statePill('自定义监控项', 'ready')}
        <button type="button" class="btn sm danger" data-cleanup-billing="${esc(item.id)}" data-name="${esc(item.name)}">
          <i data-lucide="trash-2"></i>删除
        </button>
      </div>`).join('') : empty(`没有自定义付费监控项；内置 ${billingItems.length} 项不能从清理页永久删除。`);

    const ledgerRows = ledgerEntries.length ? ledgerEntries.slice(0, 12).map(entry => `
      <div class="cleanup-row">
        <span class="cleanup-row-icon">${chartIcon('', entry.direction === 'income' ? 'trending-up' : 'receipt-text')}</span>
        <div class="cleanup-row-main">
          <strong>${esc(entry.note || '未备注记录')}</strong>
          <small>${esc(entry.date || '')} · ${esc(entry.category || '')} · ${esc(entry.method || '')} · ¥${Number(entry.amount || 0).toFixed(2)}</small>
        </div>
        ${statePill(entry.direction === 'income' ? '收入' : '支出', 'muted')}
        <button type="button" class="btn sm danger" data-cleanup-ledger="${esc(entry.id)}" data-name="${esc(entry.note || entry.id)}">
          <i data-lucide="trash-2"></i>删除记录
        </button>
      </div>`).join('') : empty('当前月份没有账本记录。');

    const projectRows = visibleProjects.length ? visibleProjects.map(item => {
      const linked = item.ports || [];
      const isCurrent = item.name === 'project-0073-全设备与AI集群总控台';
      const blocked = isCurrent || linked.length > 0;
      const reason = isCurrent ? '总控台自身' : linked.length ? `端口台账关联 ${linked.length} 项` : '待检查 Git';
      return `
        <div class="cleanup-row cleanup-project-row">
          <span class="cleanup-row-icon">${chartIcon(nodeBrandIcon(item.zh_title || item.name), 'folder')}</span>
          <div class="cleanup-row-main">
            <strong>${esc(item.zh_title || item.name)}</strong>
            <small>${esc(item.updated_at || '时间未知')} · ${item.size_mb ? `${Number(item.size_mb).toFixed(1)} MB` : '大小待查'} · ${item.has_git ? 'Git 项目' : '普通目录'}</small>
          </div>
          ${statePill(reason, blocked ? 'protected' : 'ready')}
          <button type="button" class="btn sm danger" data-cleanup-project="${esc(item.name)}" data-name="${esc(item.name)}" ${blocked ? 'disabled' : ''}>
            <i data-lucide="trash-2"></i>移入废纸篓
          </button>
        </div>`;
    }).join('') : empty(query ? '没有匹配项目。' : '项目清单暂不可读。');

    return `
      ${pageHeader(
        'trash-2',
        '清理与回收',
        `${totalDirect} 项可直接清理 · ${protectedProviders.length + projects.length} 项受保护或需检查 · 删除后重新读取后端状态`,
        '<button class="btn sm" id="btn-cleanup-refresh"><i data-lucide="refresh-cw"></i>重新检查</button>'
      )}
      <div class="ccs-body cleanup-page">
        <section class="cleanup-hero" aria-label="清理风险说明">
          <div class="cleanup-hero-main">
            <span class="cleanup-hero-kicker">安全边界</span>
            <h2>可逆操作与管理操作分开</h2>
            <p>项目只移动到 macOS 废纸篓；正在使用、订阅账号、端口占用和未提交 Git 改动会被拦截。不支持的源端项不会假装删除。</p>
          </div>
          <div class="cleanup-summary">
            <div><strong>${removableProviders.length}</strong><span>备用供应商</span></div>
            <div><strong>${groups.length}</strong><span>路由组</span></div>
            <div><strong>${customBilling.length}</strong><span>自定义付费项</span></div>
            <div><strong>${ledgerEntries.length}</strong><span>账本记录</span></div>
            <div><strong>${automations.length}</strong><span>自动化任务</span></div>
          </div>
        </section>

        <div class="cleanup-grid">
          <section class="cleanup-panel cleanup-span-2">
            <div class="cleanup-panel-head">
              <div><span class="cleanup-panel-icon">${chartIcon('', 'server')}</span><h2>模型供应商</h2></div>
              <span class="muted-sm">当前使用中与订阅账号不可删除</span>
            </div>
            <div class="cleanup-list">${supplierRows}</div>
          </section>

          <section class="cleanup-panel">
            <div class="cleanup-panel-head">
              <div><span class="cleanup-panel-icon">${chartIcon('', 'route')}</span><h2>路由组</h2></div>
              <span class="muted-sm">删除后配置会重新读取</span>
            </div>
            <div class="cleanup-list">${groupRows}</div>
          </section>

          <section class="cleanup-panel">
            <div class="cleanup-panel-head">
              <div><span class="cleanup-panel-icon">${chartIcon('', 'wallet')}</span><h2>付费监控项</h2></div>
              <span class="muted-sm">内置项只允许恢复默认</span>
            </div>
            <div class="cleanup-list">${billingRows}</div>
          </section>

          <section class="cleanup-panel cleanup-span-2">
            <div class="cleanup-panel-head">
              <div><span class="cleanup-panel-icon">${chartIcon('', 'receipt-text')}</span><h2>账本流水</h2></div>
              <a class="cleanup-link" href="#" data-cleanup-tab="billing-ledger">打开完整账本 <i data-lucide="arrow-up-right"></i></a>
            </div>
            <div class="cleanup-list">${ledgerRows}</div>
          </section>

          <section class="cleanup-panel cleanup-span-2">
            <div class="cleanup-panel-head cleanup-project-head">
              <div><span class="cleanup-panel-icon">${chartIcon('', 'folder')}</span><h2>项目目录</h2></div>
              <div class="cleanup-project-tools">
                <input class="input" id="cleanup-project-search" value="${esc(state.cleanupProjectSearch)}" placeholder="搜索项目名…" aria-label="搜索项目名" />
                <span class="muted-sm">${filteredProjects.length} 个匹配</span>
              </div>
            </div>
            <div class="cleanup-notice"><i data-lucide="shield-check"></i><span>按钮只把项目移动到废纸篓，并再次校验完整项目名、端口台账和 Git 工作区。</span></div>
            <div class="cleanup-list">${projectRows}</div>
            ${filteredProjects.length > 12 ? `
              <button type="button" class="btn sm cleanup-more" id="btn-cleanup-projects-more">
                ${state.cleanupShowAllProjects ? '只看最近 12 项' : `显示全部 ${filteredProjects.length} 项`}
              </button>` : ''}
          </section>

          <section class="cleanup-panel">
            <div class="cleanup-panel-head">
              <div><span class="cleanup-panel-icon">${chartIcon('', 'workflow')}</span><h2>自动化任务</h2></div>
              <span class="muted-sm">${automations.length} 项</span>
            </div>
            <div class="cleanup-source-list">
              <div><strong>Hermes 定时任务</strong><small>由 Mac mini 的 Hermes 源配置管理</small><button class="btn sm" data-cleanup-tab="automations">去自动化页</button></div>
              <div><strong>LaunchAgent 消息触发</strong><small>需在对应机器停用并移动 plist，避免只从页面消失</small><button class="btn sm" data-cleanup-tab="automations">查看源任务</button></div>
            </div>
          </section>

          <section class="cleanup-panel">
            <div class="cleanup-panel-head">
              <div><span class="cleanup-panel-icon">${chartIcon('', 'shield')}</span><h2>源端管理与密码库</h2></div>
              <span class="muted-sm">不提供假删除</span>
            </div>
            <div class="cleanup-source-list">
              <div><strong>MCP 工具</strong><small>${mcpCount} 项；Magpie 只提供库级查看，需去工具所属客户端移除</small><button class="btn sm" data-cleanup-tab="gw-mcp">查看工具</button></div>
              <div><strong>模型单价与提示词</strong><small>${pricingCount} 个单价 · ${promptCount} 个提示词；当前后端明确返回“不支持删除”</small><button class="btn sm" data-cleanup-tab="gw-benchmarks">查看配置</button></div>
              <div><strong>Bitwarden 密码库</strong><small>保留独立回收站、恢复与永久删除流程</small><button class="btn sm" data-cleanup-tab="bitwarden">打开密码库</button></div>
            </div>
          </section>
        </div>
      </div>
    `;
  }

  // =========================================================================
  // DRAWER & EVENT BINDINGS
  // =========================================================================
  function openDrawer(kind, title, kicker, data) {
    if (state.monitorTimer) { clearInterval(state.monitorTimer); state.monitorTimer = null; }
    state.drawer = { open: true, tab: 'overview', kind, title, kicker, data };
    touchHardwareDetail();
    $('#drawer-title').textContent = title;
    $('#drawer-kicker').textContent = kicker;
    $('#drawer-backdrop').classList.remove('hidden');
    $('#inspector-drawer').classList.remove('hidden');
    renderDrawerBody();
    if (kind === 'monitor') {
      state.monitorTimer = setInterval(() => {
        if (state.drawer.open && state.drawer.kind === 'monitor') renderDrawerBody(true);
        else { clearInterval(state.monitorTimer); state.monitorTimer = null; }
      }, 5000);
    }
  }
  function closeDrawer() {
    state.drawer.open = false;
    if (state.monitorTimer) { clearInterval(state.monitorTimer); state.monitorTimer = null; }
    $('#drawer-backdrop').classList.add('hidden');
    $('#inspector-drawer').classList.add('hidden');
  }

  async function runMonitorAction(act) {
    if (!act) return;
    if (act.tab) {
      closeDrawer();
      switchTab(act.tab);
    } else if (act.api) {
      toast(`正在执行：${act.label}…`);
      if (!await confirmedPost(act.api, {})) return;
      toast(`${act.label}完成`);
      await renderDrawerBody(false);
    } else if (act.app_name && await confirmedPost('/api/actions/launch-app', { app_name: act.app_name })) {
      toast(`已唤醒 ${act.app_name}`);
    }
  }

  // The macOS wrapper does not supply a JavaScript confirm delegate.
  async function confirmOperation(label, message) {
    if ($('#fleet-operation-confirm')) return false;
    const dialog = document.createElement('dialog');
    if (typeof dialog.showModal !== 'function') return typeof confirm === 'function' && confirm(message);
    dialog.id = 'fleet-operation-confirm';
    dialog.setAttribute('aria-labelledby', 'operation-title');
    dialog.setAttribute('aria-describedby', 'operation-message');
    dialog.innerHTML = `<form method="dialog">
      <h2 id="operation-title">${esc(label)}</h2><p id="operation-message">${esc(message)}</p>
      <footer><button class="btn" value="cancel" autofocus>取消</button>
        <button class="btn danger" value="proceed">${esc(label)}</button></footer>
    </form>`;
    document.body.appendChild(dialog);
    try {
      const result = new Promise(resolve => dialog.addEventListener('close', () => resolve(dialog.returnValue === 'proceed'), { once: true }));
      dialog.showModal();
      return await result;
    } finally {
      dialog.remove();
    }
  }
  window.FleetConfirmOperation = confirmOperation;

  async function runSelfHeal(host) {
    const target = host === 'both' ? '两台 Mac' : workbenchHosts[host];
    if (!target || !await confirmOperation('运行巡检修复', `将在${target}上运行现有修复脚本，可能重启异常服务并按原有设置发送告警。`)) return;
    toast('正在执行巡检…');
    const r = await apiPost('/api/actions/self-heal-run', { host }, globalThis.AbortSignal?.timeout?.(120000));
    if (!r.ok) {
      const failed = [['book', 'MacBook'], ['mini', 'Mini']].filter(([id]) => r[id]?.ok === false);
      const hosts = failed.map(([, label]) => label).join('、');
      return toast(actionFailure(r, `${hosts}巡检失败`), 'err');
    }
    toast('巡检完成');
    await refreshAll();
  }

  let drawerRead = 0;
  async function renderDrawerBody(silent = false) {
    const dr = state.drawer;
    const tab = dr.tab;
    $$('.dtab').forEach((b) => b.classList.toggle('active', b.dataset.dtab === dr.tab));
    const body = $('#drawer-body');
    if (!body) return;
    const interacting = () => tab === 'actions' || activePointers.size || keyPress || activeActions || pendingPosts.size ||
      body.contains?.(document.activeElement) || Boolean($('#drawer-if-msg')?.value);
    if (silent && interacting()) return;
    const revision = ++drawerRead;
    const current = () => state.drawer === dr && dr.open !== false && dr.tab === tab && revision === drawerRead;

    if (dr.kind === 'monitor' && dr.data) {
      const node = dr.data;
      if (!silent) body.innerHTML = '<div class="loading-state">正在采集该节点实时监测数据…</div>';
      const m = await apiGet(`/api/node-monitor?id=${encodeURIComponent(node.id)}`).catch(() => null);
      if (!current() || silent && interacting()) return;
      if (!m || !m.ok) {
        if (silent) return;
        body.innerHTML = '<div class="loading-state">实时监测读取失败 <button type="button" class="btn sm" id="btn-monitor-retry">重试</button></div>';
        $('#btn-monitor-retry').onclick = () => renderDrawerBody(false);
        return;
      }
      const st = m.status || node.state || 'ok';
      if (dr.tab === 'logs') {
        body.innerHTML = `<div class="log-box">${esc(JSON.stringify(m, null, 2))}</div>`;
        return;
      }
      if (dr.tab === 'actions') {
        const acts = [...(m.actions || [])];
        if (node.tab && !acts.some((a) => a.tab === node.tab)) acts.push({ label: '进入对应管理页', tab: node.tab });
        if (node.appName && !acts.some((a) => a.app_name === node.appName)) acts.push({ label: `唤醒 ${node.appName}`, app_name: node.appName });
        body.innerHTML = `
          <div style="display:flex;flex-direction:column;gap:8px">
            <button class="btn primary" id="btn-mon-refresh-now">立即刷新实时监测</button>
            ${acts.map((a, i) => `<button class="btn" data-mon-act="${i}">${esc(a.label)}</button>`).join('')}
          </div>
        `;
        $('#btn-mon-refresh-now').onclick = () => renderDrawerBody(false);
        body.querySelectorAll('[data-mon-act]').forEach((b) => {
          b.onclick = () => runMonitorAction(acts[Number(b.dataset.monAct)]);
        });
        bindButtonFeedback(body);
        return;
      }
      body.innerHTML = `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px">
          <span class="e2e-st-pill st-${esc(st)}" style="font-size:11.5px;padding:3px 9px">${esc(m.status_text || node.statusText || '实时监测')}</span>
          <span class="muted-sm mono">自动刷新 5s · 更新于 ${esc(m.ts || '')}</span>
        </div>
        <p class="muted" style="margin:0 0 12px">${esc(m.summary || node.detail || '')}</p>
        <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin-bottom:14px">
          ${(m.metrics || []).map((x) => `
            <div style="padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:var(--bg-subtle)">
              <div class="muted-sm" style="font-size:10.5px">${esc(x.k)}</div>
              <div class="mono" style="font-weight:600;font-size:12.5px;margin-top:2px;word-break:break-word">${esc(x.v)}</div>
            </div>
          `).join('')}
        </div>
        ${(m.items && m.items.length) ? `
          <div style="font-size:12px;font-weight:600;margin-bottom:6px">实时明细 / 最近动态</div>
          <div class="row-list drawer-history-list" style="margin-bottom:14px;max-height:280px;overflow-y:auto">
            ${m.items.map((it) => it.obsidian_uri ? `
              <a class="row-item row-link" href="${esc(it.obsidian_uri)}" title="在 Obsidian 中打开：${esc(it.rel_path || it.k)}" style="text-decoration:none;color:inherit;cursor:pointer">
                <span style="font-size:12px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:72%">${esc(it.k)}</span>
                <span class="mono muted-sm" style="font-size:11px;text-align:right;flex-shrink:0;color:var(--accent)">${esc(it.v)} · 打开 ↗</span>
              </a>
            ` : `
              <div class="row-item">
                <span style="font-size:12px;font-weight:500">${esc(it.k)}</span>
                <span class="mono muted-sm" style="font-size:11.5px;text-align:right">${esc(it.v)}</span>
              </div>
            `).join('')}
          </div>
        ` : ''}
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn sm primary" id="btn-mon-sync">立即刷新</button>
          ${(m.actions || []).map((a, i) => `<button class="btn sm" data-mon-quick="${i}">${esc(a.label)}</button>`).join('')}
          <button type="button" class="btn sm danger" id="btn-mon-delete-node">${node.custom ? '删除节点' : '隐藏节点'}</button>
        </div>
        <div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border-subtle)">
          <div style="font-size:12px;font-weight:600;margin-bottom:6px">从该节点向其他节点发送控制 / 交流反馈</div>
          <div style="display:flex;gap:6px;margin-bottom:6px;flex-wrap:wrap">
            <select class="select" id="drawer-if-to" style="flex:1;min-width:130px">
              ${((state.interflow && state.interflow.directory) || [
                { id: 'sw-hermes', label: 'Hermes 24h 总管家' },
                { id: 'sw-codex', label: 'Codex 主力编码' },
                { id: 'gw-ccs', label: 'Magpie 网关' },
                { id: 'sw-quant', label: '量化工作台' },
                { id: 'hw-mini', label: 'Mac mini 24h 中枢' },
              ]).filter((d) => d.id !== node.id).map((d) => `<option value="${esc(d.id)}">目标：${esc(d.label)}</option>`).join('')}
            </select>
            <select class="select" id="drawer-if-cmd" style="width:128px">
              <option value="message">交流消息</option>
              <option value="sync_all">触发实时同步</option>
              <option value="self_heal">巡检并修复</option>
              <option value="probe_gateway">网关测速</option>
              <option value="quant_evolve">量化自进化</option>
              <option value="feishu_test">同步推飞书</option>
            </select>
          </div>
          <div style="display:flex;gap:6px">
            <input class="input" id="drawer-if-msg" placeholder="附带消息或控制说明…" style="flex:1" />
            <button type="button" class="btn sm primary" id="btn-drawer-if-send">下发并回执</button>
          </div>
        </div>
      `;
      if ($('#btn-mon-sync')) $('#btn-mon-sync').onclick = () => renderDrawerBody(false);
      if ($('#btn-mon-delete-node')) {
        $('#btn-mon-delete-node').onclick = async () => {
          const actionLabel = node.custom ? '彻底删除' : '隐藏';
          if (!await confirmOperation(actionLabel + '节点', `确认${actionLabel}节点「${node.label || node.id}」吗？${node.custom ? '' : '（随时可在该板块“+ 接入”中一键恢复）'}`)) return;
          const res = await confirmedPost('/api/topology/registry/delete', { id: node.id });
          if (!res) return;
          if (res.registry) state.topologyRegistry = res.registry;
          closeDrawer();
          toast(`已${actionLabel}节点「${node.label || node.id}」`);
          renderCurrentTab();
        };
      }
      if ($('#btn-drawer-if-send')) {
        $('#btn-drawer-if-send').onclick = async () => {
          const toNode = $('#drawer-if-to')?.value || 'sw-hermes';
          const cmd = $('#drawer-if-cmd')?.value || 'message';
          const msg = ($('#drawer-if-msg')?.value || '').trim();
          toast('正在跨节点下发并写入统一回执…');
          const r = await apiPost('/api/interflow/dispatch', { from_node: node.id, to_node: toNode, cmd, message: msg, push_feishu: cmd === 'feishu_test' });
          toast(r.summary || (r.ok ? '已回执' : actionFailure(r)), r.ok ? 'ok' : 'err');
          if (!r.ok && !r.entry) return;
          state.interflow = await apiGet('/api/interflow').catch(() => state.interflow);
          renderDrawerBody(false);
          if (state.tab === 'overview') renderCurrentTab();
        };
      }
      body.querySelectorAll('[data-mon-quick]').forEach((b) => {
        b.onclick = () => runMonitorAction((m.actions || [])[Number(b.dataset.monQuick)]);
      });
      bindButtonFeedback(body);
      return;
    }

    if (dr.kind === 'task' && dr.data) {
      const t = dr.data;
      if (dr.tab === 'overview') {
        body.innerHTML = `<p class="muted" style="margin-top:0">${esc(t.summary)}</p>${pipelineStepsHtml(t.pipeline_steps)}${t.error_zh ? `<div class="ccs-row-card tone-warn" style="margin-top:12px"><div class="ccs-row-body">${esc(t.error_zh)}</div></div>` : ''}`;
      } else if (dr.tab === 'actions') {
        body.innerHTML = `<button class="btn primary" id="btn-drawer-run-task">立即试跑一次</button>`;
        $('#btn-drawer-run-task').onclick = () => runAutomationTask(t);
      } else {
        body.innerHTML = `<div class="log-box">${esc(JSON.stringify(t, null, 2))}</div>`;
      }
      renderIcons();
      bindButtonFeedback(body);
      return;
    }
    if (dr.kind === 'device') {
      const host = dr.data === 'mini' ? 'mini' : 'book';
      const info = host === 'mini' ? state.overview?.mini : state.overview?.book;
      if (dr.tab === 'overview') {
        const online = host === 'book' || info?.online === true;
        const hw = info?.hardware || {};
        const procs = online && Array.isArray(info?.top_processes) ? info.top_processes.slice(0, 12) : [];
        const { cpu, memory, temperature, fan, thermal, at } = deviceReadings(hw, online);
        const value = (number, unit) => number === null ? '—' : `${Math.round(number * 10) / 10} ${unit}`;
        const metrics = [
          ['CPU', value(cpu, '%')], ['内存', value(memory, '%')],
          ['温度', value(temperature, '°C')], ['风扇', value(fan, 'RPM')],
        ];
        const validTime = metrics.some(([, v]) => v !== '—') && at;
        const pressure = thermalZh(thermal);
        const status = !online ? (info?.online === false ? '设备不可达' : '设备状态待核验')
          : !validTime ? '等待读数' : `设备采样 · ${esc(clockLabel(validTime))} · 热压力${pressure}`;
        body.innerHTML = `<div class="device-sheet">
          <div class="device-sheet-head"><span>${status}</span>
            <button class="btn sm" type="button" id="drawer-fleet">设备与网络 ↗</button></div>
          <dl>${metrics.map(([label, v]) => `<div><dt>${label}</dt><dd>${v}</dd></div>`).join('')}</dl>
          <h3>进程快照</h3>
          <div class="row-list">${procs.map(p => {
            const cpu = p.cpu_pct ?? p.cpu;
            const memory = p.mem_mb ?? p.rss_mb;
            const name = p.name || String(p.cmd || '').split(/\s+/)[0].split('/').pop() || '未命名进程';
            return `<div class="row-item"><span>${esc(name)}</span><span class="mono muted-sm">CPU ${Number.isFinite(cpu) ? cpu + '%' : '—'} · ${Number.isFinite(memory) ? memory + ' MB' : '—'}</span></div>`;
          }).join('') || '<p class="muted-sm" role="status">暂无可用进程记录</p>'}</div></div>`;
        $('#drawer-fleet').onclick = () => { closeDrawer(); state.fleetSubView = 'hardware'; return switchTab('fleet'); };
      } else if (dr.tab === 'logs') {
        const lp = host === 'mini' ? '~/Library/Application Support/DualMacAgents/self-heal.log' : '~/Library/Application Support/DualMacAgents/fandai-upload-guard.log';
        const logBox = document.createElement('div');
        logBox.className = 'log-box';
        logBox.textContent = '正在读取日志…';
        body.replaceChildren(logBox);
        const res = await apiGet(`/api/logs?host=${host}&path=${encodeURIComponent(lp)}&lines=80`).catch(() => null);
        let logText = '日志读取失败';
        if (res && res.ok !== false) {
          if (Array.isArray(res.lines)) {
            logText = res.lines.length ? res.lines.join('\n') : '暂无日志';
          } else if (typeof res.content === 'string' || typeof res.text === 'string') {
            logText = res.content || res.text || '暂无日志';
          }
        }
        logBox.textContent = logText;
      } else {
        body.innerHTML = `<button class="btn primary" id="btn-drawer-heal">立即运行巡检修复</button>`;
        $('#btn-drawer-heal').onclick = () => runSelfHeal(host);
        bindButtonFeedback(body);
      }
      return;
    }
    if (dr.kind === 'project') {
      const det = await apiGet(`/api/project/${encodeURIComponent(dr.data)}`).catch(() => ({}));
      if (!current()) return;
      if (dr.tab === 'actions') {
        body.innerHTML = `<button class="btn primary" id="btn-drawer-open-proj">在访达中打开项目</button>`;
        $('#btn-drawer-open-proj').onclick = async () => {
          if (await confirmedPost('/api/actions/open-project', { project: dr.data })) toast('已在访达中打开项目');
        };
        bindButtonFeedback(body);
      } else {
        body.innerHTML = `<div class="log-box">${esc(det.readme || det.summary || JSON.stringify(det, null, 2))}</div>`;
      }
    } else if (dr.kind === 'route-request' && dr.data) {
      const record = dr.data;
      const recordProvider = routeProviderFor(record)?.name || record.provider || '未观测';
      if (dr.tab === 'logs') {
        body.innerHTML = `<div class="log-box">${esc(JSON.stringify(record, null, 2))}</div>`;
      } else if (dr.tab === 'actions') {
        body.innerHTML = `
          <div style="display:flex;flex-direction:column;gap:8px">
            <button class="btn primary" id="btn-route-refresh">刷新请求与路由</button>
            <button class="btn" id="btn-route-open-logs">打开请求与异常页</button>
          </div>`;
        const refresh = $('#btn-route-refresh');
        const openLogs = $('#btn-route-open-logs');
        if (refresh) refresh.onclick = async () => {
          await loadTabData('gw-providers');
          renderDrawerBody(false);
        };
        if (openLogs) openLogs.onclick = () => {
          closeDrawer();
          switchTab('gw-logs');
        };
        bindButtonFeedback(body);
      } else {
        const rows = [
          ['Agent', record.agent || record.app_type || '未记录'],
          ['工作区', record.workspace || '未记录'],
          ['会话', record.session || '未记录'],
          ['请求模型', record.requested_model || '未记录'],
          ['路由模型', record.model || '未记录'],
          ['发往上游', record.sent_model || '未记录'],
          ['上游自报', record.served_model || '未核验'],
          ['用途', ({regular:'常规请求',background:'后台任务',subagent:'子任务',other:'其他活动'})[record.scope] || '未标明'],
          ['实际供应商', recordProvider],
          ['接口', record.endpoint || '未记录'],
          [record.active ? '观测时间' : '记录时间', record.time || '未记录'],
          ['耗时', record.duration_ms ? `${record.duration_ms} ms` : '进行中或未记录'],
          ['输入 Token', record.active ? '—' : fmtNum(record.input_tokens)],
          ['输出 Token', record.active ? '—' : fmtNum(record.output_tokens)],
          ['缓存读取 Token', record.active ? '—' : fmtNum(record.cache_read_tokens)],
          ['错误', record.error || '无'],
        ];
        body.innerHTML = `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px">
            <span class="chip ${record.state === 'completed' ? 'success' : record.state === 'failed' ? 'danger' : 'route'}">${esc(record.stateText)}</span>
            <span class="mono muted-sm">${esc(record.id.split(':').at(-1) || '')}</span>
          </div>
          <div class="route-detail-grid">
            ${rows.map(([label, value]) => `<div><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('')}
          </div>`;
      }
      renderIcons();
    }
  }

  async function runAutomationTask(t) {
    toast(`正在触发「${t.name}」…`);
    if (!await confirmedPost('/api/actions/automation-run', { kind: t.action_kind, raw_id: t.raw_id, host: t.host })) return;
    toast(`已触发：${t.name}`);
    await refreshAll();
  }

  function bindOverviewAlerts() {
    const alertToggle = $('#btn-toggle-alerts');
    if (alertToggle) {
      alertToggle.onclick = (e) => {
        if (e.target.closest('[data-alert-jump-tab]')) return;
        state.alertsExpanded = !state.alertsExpanded;
        refreshOverviewAlertSlot();
        $('#btn-toggle-alerts')?.focus({ preventScroll: true });
      };
    }
    $$('[data-alert-jump-tab]').forEach((b) => {
      b.onclick = (e) => {
        e.stopPropagation();
        switchTab(b.dataset.alertJumpTab);
      };
    });
    $$('[data-alert-dispatch]').forEach((b) => {
      b.onclick = async (e) => {
        e.stopPropagation();
        const idx = Number(b.dataset.alertDispatch);
        const alert = (state.overview?.alerts || [])[idx];
        const target = alertRecipient(alert);
        if (!target || b.disabled) return;
        const message = `接收方为 ${target}。将发送以下提醒及其分类、设备和页面，并允许对方排查、尝试常规修复。\n\n${String(alert.title).trim().slice(0, 160)}\n${String(alert.detail || '').trim().slice(0, 320)}`;
        if (!await confirmOperation('发送派单', message)) return;
        if (!b.isConnected || state.tab !== 'overview' || JSON.stringify(state.overview?.alerts?.[idx]) !== JSON.stringify(alert)) {
          return toast('提醒已更新，请重新核对后再派单', 'err');
        }
        b.disabled = true;
        const origText = b.textContent;
        b.textContent = '派单中…';
        toast(`正在派给 ${target}…`);
        const r = await apiPost('/api/actions/alert-dispatch', {
          title: alert.title,
          detail: alert.detail,
          category: alert.category,
          host: alert.host || 'book',
          target_peer: alert.target_peer || '',
          target_tab: alert.target_tab || '',
        }, globalThis.AbortSignal?.timeout?.(25000));
        const verified = r?.ok === true && r.peer === alert.target_peer && Boolean(r.session_id);
        b.textContent = verified ? '已派单' : origText;
        b.disabled = verified;
        toast(verified ? `${target} 已收到派单` : '派单未确认，请先到任务页核对，避免重复发送', verified ? 'ok' : 'err');
      };
    });
  }

  function bindStageEvents() {
    if (state.tab === 'overview') bindOverviewModes();
    $$('[data-usage-detail]').forEach(button => {
      button.onclick = () => {
        state.usageDetailsView = button.dataset.usageDetail;
        $$('[data-usage-detail]').forEach(item => {
          item.classList.toggle('active', item === button);
          item.setAttribute('aria-pressed', String(item === button));
        });
        $$('[data-usage-panel]').forEach(panel => { panel.hidden = panel.dataset.usagePanel !== state.usageDetailsView; });
      };
    });
    if (state.tab === 'fleet') {
      const pctRange = $('#nq-book-pct');
      if (pctRange) {
        pctRange.oninput = () => {
          const lbl = $('#nq-book-pct-lbl');
          if (lbl) lbl.textContent = `${pctRange.value}%`;
        };
      }
      const collectNqPayload = (overrideEnabled) => ({
        ...(typeof overrideEnabled === 'boolean' ? { enabled: overrideEnabled } : {}),
        control_book: true,
        control_mini: true,
        book_fan_max_pct: Number($('#nq-book-pct')?.value || 38),
        max_ai_concurrency: Number($('#nq-ai-conc')?.value || 3),
        max_agent_workers: Number($('#nq-agent-conc')?.value || 2),
        max_quant_workers: Number($('#nq-quant-conc')?.value || 1),
        max_media_workers: Number($('#nq-media-conc')?.value || 1),
      });
      if ($('#sw-night-quiet')) {
        $('#sw-night-quiet').onclick = async () => {
          const nextOn = !Boolean(state.nightQuiet?.enabled);
          const res = await confirmedPost('/api/night-quiet/apply', collectNqPayload(nextOn));
          if (!res) return;
          state.nightQuiet = await apiGet('/api/night-quiet').catch(() => state.nightQuiet);
          toast(nextOn ? '已开启夜间静音模式（双机风扇上限 + 多并发限流）' : '已关闭夜间静音模式');
          renderCurrentTab();
        };
      }
      if ($('#btn-nq-save')) {
        $('#btn-nq-save').onclick = async () => {
          const res = await confirmedPost('/api/night-quiet/apply', collectNqPayload());
          if (!res) return;
          state.nightQuiet = await apiGet('/api/night-quiet').catch(() => state.nightQuiet);
          toast('夜间静音参数已保存' + (state.nightQuiet?.enabled ? '并立即生效' : ''));
          renderCurrentTab();
        };
      }
    }

    if (state.tab === 'otp') {
      const reloadOtp = async () => {
        const st = await apiGet('/api/otp/status').catch(() => null);
        if (st?.ok) state.otpStatus = st;
        const navOtp = $('#nav-otp-state');
        if (navOtp && st) navOtp.textContent = st.legacy?.conflict ? '待接管' : (st.active_guard ? '已接管' : '');
        renderCurrentTab();
      };
      $$('[data-otp-toggle]').forEach((btn) => {
        btn.onclick = async () => {
          const key = btn.dataset.otpToggle;
          const cur = Boolean(state.otpStatus?.config?.[key]);
          const res = await confirmedPost('/api/otp/config', { [key]: !cur });
          if (!res) return;
          if (res.status) state.otpStatus = res.status;
          toast('验证码设置已更新');
          renderCurrentTab();
        };
      });
      if ($('#btn-otp-save-rules')) {
        $('#btn-otp-save-rules').onclick = async () => {
          const res = await confirmedPost('/api/otp/config', {
            verification_keywords: $('#otp-keywords')?.value || '',
            verification_regex: $('#otp-regex')?.value || '',
          });
          if (!res) return;
          if (res.status) state.otpStatus = res.status;
          toast('关键词与正则规则已保存');
          renderCurrentTab();
        };
      }
      if ($('#btn-otp-test')) {
        $('#btn-otp-test').onclick = async () => {
          const text = ($('#otp-test-input')?.value || '').trim();
          if (!text) return toast('请先输入测试文本', 'err');
          const res = await apiPost('/api/otp/test-extract', { text, copy: false });
          const out = $('#otp-test-result');
          if (out) {
            out.textContent = res?.matched
              ? `提取成功：${res.code}（命中关键词：${res.keyword}）`
              : '未提取到验证码（可检查关键词或正则）';
          }
        };
      }
      if ($('#btn-otp-scan')) {
        $('#btn-otp-scan').onclick = async () => {
          const res = await confirmedPost('/api/otp/scan-now', {});
          if (!res) return;
          if (res.status) state.otpStatus = res.status;
          toast(`回扫完成，新增 ${res.added_count ?? 0} 条验证码记录`);
          renderCurrentTab();
        };
      }
      const doTakeover = async () => {
        const res = await confirmedPost('/api/otp/takeover', {});
        if (!res) return;
        if (res.status) state.otpStatus = res.status;
        toast('已停用旧 MessAuto 并由中控台正式接管');
        await reloadOtp();
      };
      if ($('#btn-otp-takeover')) $('#btn-otp-takeover').onclick = doTakeover;
      if ($('#btn-otp-takeover-banner')) $('#btn-otp-takeover-banner').onclick = doTakeover;
      if ($('#btn-otp-rollback')) {
        $('#btn-otp-rollback').onclick = async () => {
          const res = await confirmedPost('/api/otp/rollback', {});
          if (!res) return;
          if (res.status) state.otpStatus = res.status;
          toast('已恢复旧 MessAuto');
          await reloadOtp();
        };
      }
      if ($('#btn-otp-clear')) {
        $('#btn-otp-clear').onclick = async () => {
          const res = await confirmedPost('/api/otp/clear-history', {});
          if (!res) return;
          if (res.status) state.otpStatus = res.status;
          toast('已清空验证码记录');
          renderCurrentTab();
        };
      }
      $$('[data-otp-copy]').forEach((btn) => {
        btn.onclick = async () => {
          const res = await confirmedPost('/api/otp/copy', { code: btn.dataset.otpCopy, paste: false });
          if (res) toast(`已复制验证码 ${btn.dataset.otpCopy}`);
        };
      });
      $$('[data-otp-paste]').forEach((btn) => {
        btn.onclick = async () => {
          const res = await confirmedPost('/api/otp/copy', { code: btn.dataset.otpPaste, paste: true });
          if (res) toast(`已尝试粘贴验证码 ${btn.dataset.otpPaste}`);
        };
      });
    }

    if (state.tab === 'cleanup') {
      const refreshCleanup = async () => {
        await loadTabData('cleanup');
        if (state.tab === 'cleanup') renderCurrentTab();
      };
      const confirmedName = (action, name) => {
        const entered = window.prompt(`即将继续「${action}」。请输入完整名称确认：\n${name}`, '');
        return entered === name;
      };
      const runCleanupAction = async (button, url, body, success, staleMessage) => {
        if (!button || button.disabled) return;
        button.disabled = true;
        const receipt = await apiPost(url, body);
        button.disabled = false;
        if (!receipt.ok) {
          return toast(receipt.message?.includes(staleMessage)
            ? receipt.message
            : actionFailure(receipt, '清理未完成'), 'err');
        }
        toast(receipt.message || success);
        await refreshCleanup();
      };

      $$('[data-cleanup-provider]').forEach(button => {
        button.onclick = () => {
          const name = button.dataset.name;
          if (!confirmedName('删除备用供应商', name)) {
            return toast('名称不一致，已取消删除');
          }
          return runCleanupAction(button, '/api/magpie/delete-provider',
            { app_type: button.dataset.appType, provider_id: button.dataset.providerId },
            '供应商已删除', '订阅账号');
        };
      });
      $$('[data-cleanup-group]').forEach(button => {
        button.onclick = () => {
          const name = button.dataset.name;
          if (!confirmedName('删除路由组', name)) {
            return toast('名称不一致，已取消删除');
          }
          return runCleanupAction(button, '/api/magpie/group/delete', { id: button.dataset.cleanupGroup },
            '路由组已删除', '不存在');
        };
      });
      $$('[data-cleanup-billing]').forEach(button => {
        button.onclick = () => {
          const name = button.dataset.name;
          if (!confirmedName('删除自定义付费监控项', name)) {
            return toast('名称不一致，已取消删除');
          }
          return runCleanupAction(button, '/api/actions/billing-delete', { id: button.dataset.cleanupBilling },
            '付费监控项已删除', '不存在');
        };
      });
      $$('[data-cleanup-ledger]').forEach(button => {
        button.onclick = () => {
          const name = button.dataset.name;
          if (!confirmedName('删除账本流水', name)) {
            return toast('名称不一致，已取消删除');
          }
          return runCleanupAction(button, '/api/actions/ledger-delete', { id: button.dataset.cleanupLedger },
            '账本记录已删除', '不存在');
        };
      });
      $$('[data-cleanup-project]').forEach(button => {
        button.onclick = () => {
          const name = button.dataset.name;
          if (!confirmedName('把项目移入废纸篓', name)) {
            return toast('名称不一致，已取消移动');
          }
          return runCleanupAction(button, '/api/actions/project-trash', {
            project: name,
            confirmation: name,
          }, '项目已移入废纸篓', '不存在');
        };
      });
      $$('[data-cleanup-tab]').forEach(button => {
        button.onclick = event => {
          event.preventDefault();
          const tab = button.dataset.cleanupTab;
          if (VALID_TABS.has(tab)) switchTab(tab);
        };
      });
      const search = $('#cleanup-project-search');
      if (search) {
        const applySearch = () => {
          state.cleanupProjectSearch = search.value.trim();
          state.cleanupShowAllProjects = false;
          renderCurrentTab();
          $('#cleanup-project-search')?.focus({ preventScroll: true });
        };
        search.onkeydown = event => {
          if (event.key === 'Enter') {
            event.preventDefault();
            applySearch();
          }
        };
        search.onchange = () => {
          state.cleanupProjectSearch = search.value.trim();
          state.cleanupShowAllProjects = false;
        };
      }
      const more = $('#btn-cleanup-projects-more');
      if (more) {
        more.onclick = () => {
          state.cleanupShowAllProjects = !state.cleanupShowAllProjects;
          renderCurrentTab();
        };
      }
      const refresh = $('#btn-cleanup-refresh');
      if (refresh) {
        refresh.onclick = async () => {
          refresh.disabled = true;
          await refreshCleanup();
        };
      }
    }
    $$('[data-trash-project]').forEach(button => {
      button.onclick = async event => {
        event.preventDefault();
        event.stopPropagation();
        if (button.disabled) return;
        const name = button.dataset.trashProject || button.dataset.name || '';
        const entered = window.prompt(`移入废纸篓确认：请输入完整项目名「${name}」`);
        if (entered === null) return;
        if (entered.trim() !== name) {
          return toast('名称不一致，已取消移动');
        }
        button.disabled = true;
        const receipt = await apiPost('/api/actions/project-trash', { project: name, confirmation: name });
        button.disabled = false;
        if (!receipt?.ok) {
          return toast(actionFailure(receipt, '项目移入废纸篓未完成'), 'err');
        }
        toast(receipt.message || '项目已移入废纸篓');
        await loadTabData('projects');
        renderCurrentTab();
      };
    });
    if (state.tab === 'workbenches') {
      const reset = $('#wb-reset');
      if (reset) reset.onclick = () => openWorkbench();
      const changeFilter = (field, key, selector) => {
        state.workbenchFilters.item = '';
        state.workbenchFilters[field] = key;
        clearFilteredFolds();
        renderCurrentTab();
        $(selector)?.focus({ preventScroll: true });
      };
      $$('[data-wb-group]').forEach(b => {
        b.onclick = () => changeFilter('group', b.dataset.wbGroup, '[data-wb-group][aria-pressed="true"]');
      });
      $$('[data-wb-status]').forEach(b => {
        b.onclick = () => changeFilter('status', b.dataset.wbStatus, '[data-wb-status][aria-pressed="true"]');
      });
      const host = $('#sel-workbench-host');
      if (host) host.onchange = () => changeFilter('host', host.value, '#sel-workbench-host');
      const refresh = $('#btn-workbench-refresh');
      if (refresh) refresh.onclick = () => refreshAll();
    }
    const nativeFan = $('#btn-mini-fan-native');
    if (nativeFan) nativeFan.onclick = () => window.webkit?.messageHandlers?.cockpit?.postMessage({ action: 'mini-fan' });
    const fanTool = $('#btn-mini-fan');
    if (fanTool) fanTool.onclick = async () => {
      fanTool.disabled = true;
      try {
        if (await confirmedPost('/api/actions/mini-fan-ui', {})) toast('已在 Mac mini 启动 iFan，可用屏幕共享操作');
      } finally {
        fanTool.disabled = false;
      }
    };
    const runFanControl = async (host, payload, msg) => {
      if (state.fanBusyHosts.has(host)) return;
      state.fanBusyHosts.add(host);
      state.fanFeedback[host] = '正在执行，请等待设备回执…';
      beginRead(`fan:${host}`);
      renderCurrentTab();
      try {
        const r = await apiPost('/api/actions/fan-control', { host, ...payload }, globalThis.AbortSignal?.timeout?.(25000));
        if (r?.state) {
          state.fanState = { ...(state.fanState || {}), [host]: r.state };
        } else if (r?.ok && r.host === host) {
          state.fanState = { ...(state.fanState || {}), [host]: r };
        } else {
          await loadFanState([host]);
        }
        const actual = r?.state || (r?.host === host ? r : null);
        const expectedMode = payload.action === 'system'
          ? 'system'
          : (payload.action === 'auto_curve' || payload.action === 'sleep')
            ? 'auto_curve'
            : (payload.action === 'manual' && Number(payload.percent) === 0)
              ? 'system'
              : (payload.action === 'manual' || payload.action === 'full_speed')
                ? 'manual'
                : null;
        const confirmed = host === 'both'
          ? r?.ok === true
          : r?.ok === true && actual?.ok === true && actual.available !== false &&
            (payload.action === 'install' ? actual.writable === true : expectedMode ? actual.policy?.mode === expectedMode : payload.action === 'boost' ? actual.mode === 'max' : false);
        state.fanFeedback[host] = confirmed ? (msg || '设备已确认风扇状态') : r?.ok ? '指令已受理，但设备状态尚未确认' : actionFailure(r || {}, '风扇操作未完成');
        toast(state.fanFeedback[host], confirmed ? 'ok' : 'err');
        if (r?.night_quiet) state.nightQuiet = r.night_quiet;
        if (host === 'both') {
          await loadFanState(['book', 'mini']);
          state.nightQuiet = await apiGet('/api/night-quiet').catch(() => state.nightQuiet);
        }
      } catch (err) {
        state.fanFeedback[host] = `风扇请求失败：${err?.message || '请检查连接'}`;
        toast(state.fanFeedback[host], 'err');
      } finally {
        state.fanBusyHosts.delete(host);
        requestBackgroundRender('fleet');
      }
    };
    $$('[data-fan-both]').forEach((b) => {
      b.onclick = () => {
        const act = b.dataset.fanBoth;
        if (act === 'sleep') {
          const nextOn = !Boolean(state.nightQuiet?.enabled);
          return runFanControl('both', nextOn ? { action: 'sleep', book_fan_max_pct: Number($('#nq-book-pct')?.value || 38) } : { action: 'system' }, nextOn ? '已开启双机睡眠静音模式' : '已退出睡眠静音，恢复系统自动');
        }
        const msgMap = { auto_curve: '已开启双机一键全自动温控', full_speed: '已开启双机全速散热', system: '已切回双机系统自动' };
        return runFanControl('both', { action: act }, msgMap[act]);
      };
    });
    $$('[data-fan-install]').forEach((b) => {
      b.onclick = () => runFanControl(b.dataset.fanInstall, { action: 'install' }, '已启用 MacBook 风扇控制');
    });
    $$('[data-fan-action]').forEach((b) => {
      b.onclick = () => {
        const [host, action] = (b.dataset.fanAction || '').split(':');
        const msgMap = {
          system: '已切回系统自动',
          auto_curve: '已开启自动调节',
          sleep: '已开启睡眠静音（上限自动封顶）',
          manual: '已切为手动转速',
          full_speed: '已开启全速运行',
          boost: '已开启 20 秒全速降温',
        };
        let payload = { action };
        if (action === 'manual') {
          payload = { action, percent: Number($('#rng-book-fan-pct')?.value ?? state.fanState?.book?.policy?.manual_pct ?? 55) };
        } else if (action === 'sleep') {
          if (host === 'book') {
            payload = { action: 'sleep', max_pct: Number($('#nq-book-pct')?.value || state.nightQuiet?.config?.book_fan_max_pct || 38) };
          } else {
            payload = { action: 'auto_curve', preset: 'quiet', start_temp_c: state.nightQuiet?.config?.mini_fan_start_temp_c || 86 };
          }
        }
        return runFanControl(host, payload, msgMap[action]);
      };
    });
    $$('[data-fan-preset]').forEach((b) => {
      b.onclick = () => {
        const [host, preset] = (b.dataset.fanPreset || '').split(':');
        return runFanControl(host, { action: 'auto_curve', preset }, '已切换温控预设');
      };
    });
    $$('[data-fan-save-curve]').forEach((b) => {
      b.onclick = () => {
        const host = b.dataset.fanSaveCurve;
        const start_temp_c = Number($(`#inp-fan-start-${host}`)?.value || 72);
        const hysteresis_c = Number($(`#inp-fan-hyst-${host}`)?.value || 5);
        const payload = { action: 'auto_curve', start_temp_c, hysteresis_c };
        if (host === 'book') {
          const minEl = $(`#inp-fan-min-${host}`);
          const maxEl = $(`#inp-fan-max-${host}`);
          if (minEl) payload.min_pct = Number(minEl.value || 35);
          if (maxEl) payload.max_pct = Number(maxEl.value || 100);
        }
        return runFanControl(host, payload, '已保存温控阈值并生效');
      };
    });
    if ($('#rng-book-fan-pct')) {
      $('#rng-book-fan-pct').oninput = (e) => {
        if ($('#lbl-book-fan-pct')) $('#lbl-book-fan-pct').textContent = `${e.target.value}%`;
      };
    }
    if ($('#btn-book-fan-apply')) {
      $('#btn-book-fan-apply').onclick = () => {
        const pct = Number($('#rng-book-fan-pct')?.value ?? 55);
        return runFanControl('book', { action: 'manual', percent: pct }, `已设置 MacBook 风扇目标 ${pct}%`);
      };
    }
    $$('[data-monitor-filter]').forEach((el) => {
      el.onchange = () => {
        if (el.dataset.monitorFilter === 'period' && el.value === 'custom') {
          state.historyCustomOpen.add('monitor');
          renderCurrentTab();
          $('[data-history-form="monitor"] input')?.focus();
          return;
        }
        if (el.dataset.monitorFilter === 'period') state.historyCustomOpen.delete('monitor');
        state.monitorFilters[el.dataset.monitorFilter] = el.value;
        if (el.dataset.monitorFilter === 'mode') Object.assign(state.monitorFilters, { tool: '', model: '', project: '' });
        renderCurrentTab();
      };
    });
    $$('[data-monitor-export]').forEach((el) => { el.onclick = () => exportMonitor(el.dataset.monitorExport); });
    $$('[data-jump-tab]').forEach((el) => {
      el.onclick = () => {
        if (el.dataset.network) state.fleetSubView = 'network';
        if (el.dataset.gwJump) state.gatewaySub = el.dataset.gwJump;
        if (el.dataset.jumpTab === 'workbenches') return openWorkbench(el.dataset.wbFocus, el.dataset.wbTarget);
        if (el.dataset.assistant) state.agentsSubView = 'assistant';
        if (el.dataset.focusAutomations !== undefined) {
          state.autoFilter = state.overview?.automations_summary?.abnormal_count > 0 ? 'abnormal' : 'all';
        }
        switchTab(el.dataset.jumpTab);
      };
    });
    bindOverviewAlerts();
    bindUsageChartInteractions();
    $$('[data-open-device]').forEach((el) => {
      el.onclick = () => openDrawer('device', el.dataset.openDevice === 'mini' ? 'Mac mini 24h 中枢' : 'MacBook Pro 主力机', '设备详情', el.dataset.openDevice);
    });
    $$('[data-open-project]').forEach((el) => {
      el.onclick = () => openDrawer('project', el.dataset.openProject, '本机项目', el.dataset.openProject);
    });
    const healTop = $('#btn-run-heal-top');
    if (healTop) healTop.onclick = () => runSelfHeal('both');

    // Inter-Node Mutual Control & Unified Feedback Hub
    const bindInterflowPresets = () => {
      const toSel = $('#sel-interflow-to');
      const wrap = $('#interflow-preset-wrap');
      if (!toSel || !wrap) return;
      const dir = (state.interflow && state.interflow.directory) || [];
      const hit = dir.find((d) => d.id === toSel.value);
      wrap.innerHTML = ((hit && hit.commands) || [])
        .map((c) => `<button type="button" class="btn sm" data-if-cmd="${esc(c.cmd)}" data-if-app="${esc(c.app_name || '')}">${esc(c.label)}</button>`)
        .join('');
      wrap.querySelectorAll('[data-if-cmd]').forEach((b) => {
        b.onclick = async () => {
          const fromNode = $('#sel-interflow-from')?.value || 'cockpit';
          const toNode = toSel.value;
          const cmd = b.dataset.ifCmd;
          const appName = b.dataset.ifApp || '';
          const pushFeishu = Boolean($('#chk-interflow-feishu')?.checked);
          toast(`正在下发控制：${b.textContent}…`);
          const r = await apiPost('/api/interflow/dispatch', { from_node: fromNode, to_node: toNode, cmd, app_name: appName, push_feishu: pushFeishu });
          toast(r.summary || (r.ok ? '控制已执行并回执' : actionFailure(r)), r.ok ? 'ok' : 'err');
          if (!r.ok && !r.entry) return;
          state.interflow = await apiGet('/api/interflow').catch(() => state.interflow);
          renderCurrentTab();
        };
      });
    };
    if ($('#sel-interflow-to')) {
      $('#sel-interflow-to').onchange = bindInterflowPresets;
      bindInterflowPresets();
    }
    if ($('#btn-interflow-send')) {
      $('#btn-interflow-send').onclick = async () => {
        const fromNode = $('#sel-interflow-from')?.value || 'cockpit';
        const toNode = $('#sel-interflow-to')?.value || 'sw-hermes';
        const message = ($('#inp-interflow-msg')?.value || '').trim();
        const pushFeishu = Boolean($('#chk-interflow-feishu')?.checked);
        if (!message) return toast('请先输入跨节点交流内容', 'err');
        toast('正在发送跨节点消息…');
        const r = await apiPost('/api/interflow/dispatch', { from_node: fromNode, to_node: toNode, cmd: 'message', message, push_feishu: pushFeishu });
        toast(r.summary || (r.ok ? '已收到消息回执' : actionFailure(r, '发送失败')), r.ok ? 'ok' : 'err');
        if (!r.ok && !r.entry) return;
        state.interflow = await apiGet('/api/interflow').catch(() => state.interflow);
        renderCurrentTab();
      };
    }

    // Sleepless
    $$('[data-sleep-preset]').forEach((b) => {
      b.onclick = async () => {
        const mins = Number(b.dataset.sleepPreset || 0);
        await runSleeplessAction('enable', { duration_minutes: mins || null, source: 'web' });
      };
    });
    if ($('#sw-sleep-session')) $('#sw-sleep-session').onclick = () => toggleSleeplessSession('web');
    const bindSw = (sel, key) => {
      const el = $(sel);
      if (el) el.onclick = () => runSleeplessAction('prefs', { [key]: !el.classList.contains('on') });
    };
    if ($('#sw-sleep-lid')) $('#sw-sleep-lid').onclick = toggleSleeplessLid;
    bindSw('#sw-sleep-display', 'keep_display');
    bindSw('#sw-sleep-lowpwr', 'auto_off_low_power');
    if ($('#rng-sleep-floor')) $('#rng-sleep-floor').onchange = (e) => runSleeplessAction('prefs', { battery_floor_pct: Number(e.target.value) });
    if ($('#btn-net-ping')) $('#btn-net-ping').onclick = async () => {
      const result = await apiPost('/api/actions/network-ping', {});
      if (!result.ok && !result.book && !result.mini) return toast(actionFailure(result, '测速失败'), 'err');
      const summary = [['book', 'MacBook'], ['mini', 'Mini']].map(([host, label]) => {
        const probe = result[host];
        if (!probe?.ok) return `${label} 测速失败`;
        const rows = probe.results || [];
        return `${label} ${rows.filter((row) => row.ok).length}/${rows.length} 个目标可达`;
      });
      toast(summary.join(' · '), result.ok ? 'ok' : 'err');
    };
    if ($('#btn-mole-scan')) $('#btn-mole-scan').onclick = async () => {
      toast('正在运行 Mole 只读体检…');
      if (await confirmedPost('/api/actions/mole-dry-run', {})) toast('空间体检完成');
    };
    if ($('#btn-toggle-iphone-lock')) $('#btn-toggle-iphone-lock').onclick = async () => {
      const locked = !state.overview?.iphone_lock?.locked;
      if (!await confirmedPost('/api/actions/iphone-lock', { locked, owner: locked ? '总控台' : '' })) return;
      toast(locked ? '已锁定 iPhone' : '已释放 iPhone');
      await refreshAll();
    };

    // Gateway (Magpie clone)
    // Network & Wi-Fi controls
    if ($('#btn-wifi-scan-both')) {
      $('#btn-wifi-scan-both').onclick = async () => {
        toast('正在扫描 MacBook 与 Mac mini 附近 Wi-Fi…');
        const [rb, rm] = await Promise.all([scanNearbyWifi('book'), scanNearbyWifi('mini')]);
        if (rb === undefined || rm === undefined) return;
        const book = rb?.ok ? '本机 ' + state.wifiScanBook.length + ' 个' : '本机扫描失败';
        const mini = rm?.ok ? 'Mini ' + state.wifiScanMini.length + ' 个' : 'Mini 扫描失败';
        toast(book + ' · ' + mini, rb?.ok && rm?.ok ? 'ok' : 'err');
      };
    }
    if ($('#sw-book-wifi-pwr')) {
      $('#sw-book-wifi-pwr').onclick = async () => {
        const nextOn = !$('#sw-book-wifi-pwr').classList.contains('on');
        const r = await confirmedPost('/api/network/wifi-power', { host: 'book', on: nextOn });
        if (!r) return;
        toast(r.message || '已切换');
        await loadNetworkHub();
        requestBackgroundRender('fleet');
      };
    }
    const connectWifiHost = async (host, ssid, password) => {
      if (state.wifiBusyHosts.has(host)) return;
      const target = state.wifiPwdTarget;
      const setStatus = (text, status) => {
        state.wifiStatus[host] = { text, status };
        const live = $(`#wifi-result-${host}`);
        if (live) {
          live.textContent = text;
          live.dataset.state = status;
        }
      };
      const card = $(`[data-wifi-card="${host}"]`);
      const controls = card?.querySelectorAll('[data-wifi-write]') || [];
      state.wifiBusyHosts.add(host);
      controls.forEach(button => { button.disabled = true; });
      setStatus('正在提交切网…', 'pending');
      try {
        const receipt = await apiPost('/api/network/switch-wifi', { host, ssid, password: password || '' }, globalThis.AbortSignal?.timeout?.(20000));
        if (receipt.ok && receipt.status === 'confirmed' && receipt.ssid === ssid) {
          setStatus(receipt.message || '已连接目标 Wi-Fi', 'confirmed');
        } else if (receipt.status === 'scheduled' || receipt.status === 'unknown' || receipt.error === '连接中断，未收到操作回执') {
          setStatus('正在确认目标 Wi-Fi…', 'pending');
          let observed;
          for (const delay of host === 'mini' ? [13500, 2500] : [1200, 1800]) {
            await new Promise(resolve => setTimeout(resolve, delay));
            observed = await apiGet('/api/network/wifi-status?host=' + host, AbortSignal.timeout(16000)).catch(() => null);
            if (observed?.verified && observed.ssid === ssid) break;
          }
          if (observed?.verified) {
            const key = host + '_wifi';
            if (state.networkHub?.[key]) Object.assign(state.networkHub[key], { ssid: observed.ssid, ssid_redacted: false, connected: true });
            setStatus(observed.ssid === ssid ? '已连接目标 Wi-Fi' : '目标 Wi-Fi 未连接，当前网络已回读', observed.ssid === ssid ? 'confirmed' : 'warning');
          } else {
            setStatus('暂未确认。系统未提供网络名称或设备不可达', 'warning');
          }
        } else {
          setStatus(actionFailure(receipt, '切网未完成'), 'warning');
        }
        if (state.wifiStatus[host]?.status === 'confirmed') {
          if (state.networkHub?.[host + '_wifi']) Object.assign(state.networkHub[host + '_wifi'], { ssid, ssid_redacted: false, connected: true });
          if (state.wifiPwdTarget === target) state.wifiPwdTarget = null;
          $('#pwd-' + host + '-wifi')?.blur();
          $(`#inp-wifi-pwd-${host}`)?.blur();
        }
        toast(state.wifiStatus[host].text, state.wifiStatus[host].status === 'confirmed' ? 'ok' : 'err');
      } finally {
        state.wifiBusyHosts.delete(host);
        controls.forEach(button => { button.disabled = false; });
        requestBackgroundRender('fleet');
      }
    };
    for (const host of ['book', 'mini']) {
      const manual = $(`#btn-switch-${host}-wifi`);
      if (!manual) continue;
      manual.onclick = () => {
        const ssid = $(host === 'book' ? '#sel-book-wifi' : '#inp-mini-wifi')?.value.trim();
        const password = $(`#pwd-${host}-wifi`)?.value;
        return ssid ? connectWifiHost(host, ssid, password) : toast('请输入目标 Wi-Fi 名称', 'err');
      };
    }
    $$('[data-wifi-pick]').forEach((b) => {
      b.onclick = () => {
        const host = b.dataset.wifiPick;
        const ssid = b.dataset.ssid || '';
        if (!ssid) return;
        if (b.dataset.saved === '1') {
          return connectWifiHost(host, ssid, '');
        } else {
          state.wifiPwdTarget = state.wifiPwdTarget?.host === host && state.wifiPwdTarget?.ssid === ssid ? null : { host, ssid };
          renderCurrentTab();
          setTimeout(() => $(`#inp-wifi-pwd-${host}`)?.focus(), 20);
        }
      };
    });
    $$('[data-wifi-connect]').forEach((b) => {
      b.onclick = () => {
        const host = b.dataset.wifiConnect;
        const ssid = b.dataset.ssid || '';
        const pwd = $(`#inp-wifi-pwd-${host}`)?.value || '';
        if (!ssid) return;
        return connectWifiHost(host, ssid, pwd);
      };
    });
    $$('[data-wifi-pwd-cancel]').forEach((b) => {
      b.onclick = () => { state.wifiPwdTarget = null; renderCurrentTab(); };
    });
    $$('[data-wifi-other-toggle]').forEach((b) => {
      b.onclick = () => {
        const host = b.dataset.wifiOtherToggle;
        state.wifiOtherOpen = { ...(state.wifiOtherOpen || {}), [host]: !state.wifiOtherOpen?.[host] };
        renderCurrentTab();
      };
    });
    if ($('#btn-scan-wifi-book')) {
      $('#btn-scan-wifi-book').onclick = async () => {
        toast('正在扫描 MacBook 附近 Wi-Fi…');
        const r = await scanNearbyWifi('book', true);
        if (r === undefined) return;
        if (r?.ok) toast(`扫描到 ${state.wifiScanBook.length} 个附近 Wi-Fi`);
        else toast('附近 Wi-Fi 扫描失败（如需名称请先开启定位权限）', 'err');
      };
    }
    if ($('#btn-scan-wifi-mini')) {
      $('#btn-scan-wifi-mini').onclick = async () => {
        toast('正在扫描 Mac mini 附近 Wi-Fi…');
        const r = await scanNearbyWifi('mini', true);
        if (r === undefined) return;
        if (r?.ok) toast(`Mini 扫描到 ${state.wifiScanMini.length} 个 Wi-Fi`);
        else toast('Mini 附近 Wi-Fi 扫描暂不可用', 'err');
      };
    }
    $('#transfer-link')?.addEventListener('change', ev => {
      state.transferRange.link = ev.currentTarget.value;
      state.transferHistory = null;
      state.transferReadFailed = false;
      state.transferLoading = true;
      renderCurrentTab();
      void loadTransferHistory().then(() => requestBackgroundRender('fleet'));
    });
    const transferBars = $('#ts-hist-wrap');
    if (transferBars) {
      const rows = state.transferHistory?.points || [];
      const time = $('#ts-hist-time');
      const value = $('#ts-hist-value');
      let last = null;
      const show = ev => {
        const col = ev.target.closest('[data-transfer-point]');
        if (!col || col === last || state.transferLoading) return;
        const point = rows[Number(col.dataset.transferPoint)];
        if (!point) return;
        last?.classList.remove('active');
        last = col;
        col.classList.add('active');
        time.textContent = point.time;
        value.textContent = transferDetail(point);
      };
      transferBars.addEventListener('pointerover', show);
      transferBars.addEventListener('focusin', show);
      transferBars.addEventListener('click', show);
    }
    $$('.monitor-mini-chart[data-mini-chart]').forEach((chart) => {
      const barsBox = chart.querySelector('.monitor-mini-bars');
      const readout = chart.querySelector('[data-mini-readout]');
      if (!barsBox || !readout) return;
      const defaultText = readout.textContent;
      let tip = chart.querySelector('.monitor-mini-tip');
      if (!tip) {
        tip = document.createElement('div');
        tip.className = 'monitor-mini-tip hidden mono';
        chart.appendChild(tip);
      }
      const bars = Array.from(barsBox.querySelectorAll('i'));
      const showBar = (bar) => {
        if (!bar) return;
        bars.forEach((b) => b.classList.toggle('active', b === bar));
        const ts = bar.dataset.ts || '';
        if (bar.dataset.missing === '1') {
          readout.textContent = ts ? `${ts} · 未采集` : '未采集';
          tip.textContent = readout.textContent;
        } else {
          const val = bar.dataset.val || '--';
          const unit = bar.dataset.unit || '';
          const lbl = bar.dataset.label || '';
          readout.textContent = `${lbl} ${val} ${unit}${ts ? ` (${ts})` : ''}`;
          tip.textContent = `${ts ? `${ts} · ` : ''}${val} ${unit}`;
        }
        tip.classList.remove('hidden');
        const chartRect = chart.getBoundingClientRect();
        const barRect = bar.getBoundingClientRect();
        const tipW = tip.offsetWidth || 110;
        const center = barRect.left - chartRect.left + barRect.width / 2;
        const left = Math.max(0, Math.min(Math.max(0, chartRect.width - tipW), center - tipW / 2));
        tip.style.left = `${left}px`;
      };
      const findBarByX = (clientX) => {
        let best = null;
        let bestDist = Infinity;
        for (const b of bars) {
          const r = b.getBoundingClientRect();
          if (clientX >= r.left && clientX <= r.right) return b;
          const d = Math.abs(clientX - (r.left + r.width / 2));
          if (d < bestDist) { bestDist = d; best = b; }
        }
        return best;
      };
      barsBox.onmousemove = (ev) => showBar(ev.target.closest('i') || findBarByX(ev.clientX));
      barsBox.onclick = (ev) => showBar(ev.target.closest('i') || findBarByX(ev.clientX));
      bars.forEach((b) => { b.onfocus = () => showBar(b); });
      barsBox.onmouseleave = () => {
        bars.forEach((b) => b.classList.remove('active'));
        readout.textContent = defaultText;
        tip.classList.add('hidden');
      };
    });
    $$('[data-usage-view]').forEach((b) => {
      b.onclick = async () => {
        state.usageView = b.dataset.usageView;
        if (state.usageView === 'monitor' && !state.monitor) {
          state.monitor = await apiGet('/api/monitor').catch(() => null);
          state.monitorFetch = Date.now();
        }
        renderCurrentTab();
      };
    });
    $$('[data-open-mac-pane]').forEach((b) => {
      b.onclick = async () => {
        if (await confirmedPost('/api/actions/macos-setting', { action: 'open_pane', value: b.dataset.openMacPane })) {
          toast('已打开对应 macOS 系统设置页');
        }
      };
    });
    if ($('#btn-run-bench-watch')) {
      $('#btn-run-bench-watch').onclick = async () => {
        toast('正在扫描近期资讯并匹配 10 大厂商最新模型…');
        const r = await apiPost('/api/actions/benchmark-watch-run', {}).catch(() => null);
        if (r?.ok) {
          state.benchmarkWatch = r;
          toast(`扫描完成：新匹配 ${r.newly_matched?.length || 0} 个，入观察队列 ${r.newly_queued?.length || 0} 个`);
          renderCurrentTab();
        } else toast(actionFailure(r || {}, '榜单检查失败'), 'err');
      };
    }
    if ($('#btn-run-bench-full-refresh')) {
      $('#btn-run-bench-full-refresh').onclick = async event => {
        if (state.benchmarkRefreshing) return;
        state.benchmarkRefreshing = true;
        event.currentTarget.disabled = true;
        event.currentTarget.textContent = '正在更新榜单…';
        try {
          const r = await apiPost('/api/actions/benchmark-full-refresh', {});
          if (!r?.ok) {
            const running = r?.steps?.[0]?.error === 'already_running';
            toast(running ? '已有一次更新正在运行' : '榜单更新未完成，保留上次数据', running ? 'warn':'err');
            return;
          }
          if (state.tab === 'gw-benchmarks') {
            await loadTabData('gw-benchmarks');
            if (r.revision && r.revision !== state.modelBenchmarks?.edition) {
              toast('榜单已写入，当前视图尚未同步', 'warn');
              return;
            }
          }
          toast('榜单已更新');
        } catch {
          toast('暂时无法确认更新结果，请查看追榜记录', 'warn');
        } finally {
          state.benchmarkRefreshing = false;
          if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'watch') renderCurrentTab();
        }
      };
    }
    if ($('#btn-run-upstream-watch')) {
      $('#btn-run-upstream-watch').onclick = async () => {
        toast('正在检查 Magpie 与 Magpie（喜鹊）GitHub 最新版本…');
        const r = await apiPost('/api/actions/upstream-watch-run', {}).catch(() => null);
        if (r?.ok) {
          state.upstreamWatch = r;
          toast(`检查完成：发现 ${r.new_updates_count || 0} 个上游新动态`);
          renderCurrentTab();
        } else {
          toast('上游 GitHub 检查失败，请稍后重试', 'err');
        }
      };
    }

    // Direct / Route / Stack Mode Switcher & Stack Member Toggles & Dynamic Harness
    $$('[data-set-mode]').forEach((b) => {
      b.onclick = async () => {
        const mode = b.dataset.setMode;
        await saveGateway('/api/magpie/set-mode', { app_type: state.gatewayAppFilter, effective_mode: mode },
          `已切换 ${state.gatewayAppFilter} 为 ${mode === 'stack' ? '多通道聚合' : mode === 'route' ? '单通道路由' : '直连'} 模式`);
      };
    });
    $$('[data-toggle-stack]').forEach((b) => {
      b.onclick = async () => {
        const pid = b.dataset.toggleStack;
        const cur = ((state.magpie?.live_state?.apps || {})[state.gatewayAppFilter]?.stack_members || []).slice();
        const idx = cur.indexOf(pid);
        if (idx >= 0) cur.splice(idx, 1);
        else cur.push(pid);
        await saveGateway('/api/magpie/set-mode', { app_type: state.gatewayAppFilter, effective_mode: 'stack', stack_members: cur }, '聚合通道成员已更新');
      };
    });
    $$('[data-ccs-reset-health]').forEach((b) => {
      b.onclick = async () => {
        await saveGateway('/api/magpie/reset-health', { app_type: state.gatewayAppFilter, provider_id: b.dataset.ccsResetHealth }, '熔断状态已清除');
      };
    });
    if ($('#btn-ccs-add-harness')) {
      $('#btn-ccs-add-harness').onclick = () => {
        const el = $('#ccs-harness-form');
        if (!el) return;
        el.classList.toggle('hidden');
        if (!el.classList.contains('hidden')) {
          el.scrollIntoView({ behavior: 'smooth', block: 'center' });
          $('#nh-id')?.focus();
        }
      };
    }
    if ($('#btn-nh-cancel')) $('#btn-nh-cancel').onclick = () => $('#ccs-harness-form')?.classList.add('hidden');
    if ($('#btn-nh-submit')) {
      $('#btn-nh-submit').onclick = async () => {
        const r = await confirmedPost('/api/magpie/add-harness', {
          app_id: $('#nh-id')?.value,
          display_name: $('#nh-name')?.value,
          protocol: $('#nh-proto')?.value,
          default_model: $('#nh-model')?.value,
          default_base_url: $('#nh-url')?.value,
        });
        if (!r) return;
        toast(`已接入新 Harness：${r.display_name}`);
        state.gatewayAppFilter = r.app_type;
        await reloadGateway();
      };
    }
    $('#btn-gateway-errors')?.addEventListener('click', () => { state.gatewayErrorsOnly = !state.gatewayErrorsOnly; renderCurrentTab(); });
    $$('[data-gw-app]').forEach((b) => { b.onclick = () => { state.gatewayAppFilter = b.dataset.gwApp; renderCurrentTab(); }; });
    $$('[data-history-period]').forEach(button => {
      button.onclick = () => {
        const { historyScope: scope, historyPeriod: period } = button.dataset;
        if (period === 'custom') {
          if (state.historyCustomOpen.has(scope)) return;
          state.historyCustomOpen.add(scope);
          renderCurrentTab();
          document.querySelector(`[data-history-form="${scope}"] input`)?.focus();
          return;
        }
        return changeHistoryRange(scope, period, '', '');
      };
    });
    $$('[data-history-form]').forEach(form => {
      form.onsubmit = event => {
        event.preventDefault();
        const dates = new FormData(form);
        const start = dates.get('start');
        const end = dates.get('end');
        if (!start || !end || start > end || (Date.parse(end) - Date.parse(start)) / 86400000 > 365) {
          toast('请检查起止日期，单次最多查询一年', 'err');
          return;
        }
        changeHistoryRange(form.dataset.historyForm, 'custom', start, end);
      };
    });
    $$('[data-hero-metric]').forEach((b) => { b.onclick = () => { state.usageHeroMetric = b.dataset.heroMetric; renderCurrentTab(); }; });
    $$('[data-cache-opt]').forEach((b) => {
      b.onclick = async () => {
        const key = b.dataset.cacheOpt;
        const val = b.dataset.val === '1';
        const r = await apiPost('/api/actions/cache-optimizer-config', { [key]: val });
        if (r?.ok) {
          if (!state.gatewayEngine) state.gatewayEngine = {};
          state.gatewayEngine.cache_optimizer = r.config;
          toast('缓存命中率优化策略已即时生效');
          renderCurrentTab();
        } else {
          toast('更新缓存策略失败', 'err');
        }
      };
    });
    $$('[data-login-target]').forEach((b) => {
      b.onclick = async () => {
        const target_id = b.dataset.loginTarget;
        const mode = b.dataset.loginMode;
        b.disabled = true;
        const r = await apiPost('/api/actions/login-launch', { target_id, mode }).catch((e) => ({ ok: false, summary: e?.message || '拉起失败' }));
        b.disabled = false;
        toast(r?.summary || (r?.ok ? '已打开登录入口' : '打开失败'), r?.ok ? 'ok' : 'err');
      };
    });
    // ===== Bitwarden Vault Event Bindings =====
    $$('[data-bw-subtab]').forEach((b) => {
      b.onclick = async () => {
        state.bwSubtab = b.dataset.bwSubtab;
        if (state.bwSubtab === 'generator' && !state.bwGenValue) {
          const r = await apiPost('/api/bitwarden/generate', state.bwGenOpts).catch(() => null);
          if (r?.ok) state.bwGenValue = r.value;
        }
        renderCurrentTab();
      };
    });
    $$('[data-bw-authmode]').forEach((b) => {
      b.onclick = () => { state.bwAuthMode = b.dataset.bwAuthmode; state.bwError = ''; renderCurrentTab(); };
    });
    if ($('#btn-bw-logout')) {
      $('#btn-bw-logout').onclick = async () => {
        const r = await apiPost('/api/bitwarden/logout', {});
        state.bwStatus = r?.ok ? r : state.bwStatus;
        state.bwVault = null; state.bwAuthMode = 'relogin'; state.bwError = '';
        toast(r?.message || '已清除旧登录态', 'ok');
        renderCurrentTab();
      };
    }
    if ($('#btn-bw-toggle-master')) {
      $('#btn-bw-toggle-master').onclick = () => {
        const cur = $('#inp-bw-master')?.value || '';
        state.bwReveal.master = !state.bwReveal.master;
        renderCurrentTab();
        if ($('#inp-bw-master')) { $('#inp-bw-master').value = cur; $('#inp-bw-master').focus(); }
      };
    }
    const doBwUnlock = async () => {
      const authMode = state.bwStatus?.status === 'unauthenticated' && state.bwAuthMode === 'unlock' ? 'relogin' : (state.bwAuthMode || 'unlock');
      const pw = $('#inp-bw-master')?.value || '';
      const email = $('#inp-bw-email')?.value || state.bwStatus?.user_email || '';
      const method = $('#sel-bw-2fa-method')?.value || '';
      const code = ($('#inp-bw-2fa-code')?.value || '').trim();
      const cid = ($('#inp-bw-cid')?.value || '').trim();
      const csec = ($('#inp-bw-csec')?.value || '').trim();
      const mins = Number($('#sel-bw-autolock')?.value || 15);
      if (!pw) { state.bwError = '请输入主密码'; renderCurrentTab(); return; }
      state.bwBusy = true; state.bwError = ''; renderCurrentTab();
      let endpoint = '/api/bitwarden/unlock';
      let payload = { master_password: pw, auto_lock_minutes: mins };
      if (authMode === 'apikey') {
        endpoint = '/api/bitwarden/login-apikey';
        payload = { client_id: cid, client_secret: csec, master_password: pw, auto_lock_minutes: mins };
      } else if (authMode === 'relogin') {
        endpoint = '/api/bitwarden/login';
        payload = { email, master_password: pw, method: method || undefined, code: code || undefined, auto_lock_minutes: mins };
      }
      const r = await apiPost(endpoint, payload).catch((e) => ({ ok: false, error: e?.message || '解锁失败' }));
      state.bwBusy = false;
      if (!r?.ok) {
        state.bwError = r?.error || '解锁失败';
        if (r?.need_apikey) state.bwAuthMode = 'apikey';
        else if (r?.need_relogin) state.bwAuthMode = 'relogin';
        renderCurrentTab();
        return;
      }
      state.bwStatus = r;
      state.bwAuthMode = 'unlock';
      state.bwReveal = {};
      toast(r.message || '密码库已解锁', 'ok');
      await loadBitwardenItems(true);
      renderCurrentTab();
    };
    if ($('#btn-bw-unlock')) $('#btn-bw-unlock').onclick = doBwUnlock;
    if ($('#inp-bw-master')) $('#inp-bw-master').onkeydown = (e) => { if (e.key === 'Enter') doBwUnlock(); };
    if ($('#btn-bw-lock')) {
      $('#btn-bw-lock').onclick = async () => {
        const r = await confirmedPost('/api/bitwarden/lock', {});
        if (!r) return;
        beginRead('vault-items');
        beginRead('tab:bitwarden');
        state.bwStatus = r;
        state.bwVault = null; state.bwSelectedId = ''; state.bwSelectedItem = null; state.bwReveal = {}; state.bwEditMode = '';
        toast('密码库已锁定', 'ok');
        renderCurrentTab();
      };
    }
    if ($('#btn-bw-sync')) {
      $('#btn-bw-sync').onclick = async () => {
        toast('正在与 Bitwarden 云端同步…');
        const r = await apiPost('/api/bitwarden/sync', {});
        if (r?.ok) { state.bwStatus = r; await loadBitwardenItems(true); toast(r.message || '同步完成', 'ok'); }
        else toast(r?.error || '同步失败', 'err');
        renderCurrentTab();
      };
    }
    if ($('#btn-bw-new-item')) {
      $('#btn-bw-new-item').onclick = () => { state.bwSubtab = 'vault'; state.bwEditMode = 'create'; state.bwEditType = 1; renderCurrentTab(); };
    }
    if ($('#btn-bw-cancel-edit')) $('#btn-bw-cancel-edit').onclick = () => { state.bwEditMode = ''; renderCurrentTab(); };
    if ($('#bw-f-type')) $('#bw-f-type').onchange = (e) => { state.bwEditType = Number(e.target.value || 1); renderCurrentTab(); };
    if ($('#btn-bw-inline-gen')) {
      $('#btn-bw-inline-gen').onclick = async () => {
        const r = await apiPost('/api/bitwarden/generate', state.bwGenOpts);
        if (r?.ok && $('#bw-f-pass')) { $('#bw-f-pass').value = r.value; toast('已填入随机强密码', 'ok'); }
      };
    }
    if ($('#btn-bw-save-item')) {
      $('#btn-bw-save-item').onclick = async () => {
        const isEdit = state.bwEditMode === 'edit' && state.bwSelectedItem;
        const itype = isEdit ? state.bwSelectedItem.type : Number($('#bw-f-type')?.value || state.bwEditType || 1);
        const payload = {
          id: isEdit ? state.bwSelectedItem.id : undefined,
          type: itype,
          name: ($('#bw-f-name')?.value || '').trim(),
          folder_id: $('#bw-f-folder')?.value || '',
          favorite: Boolean($('#bw-f-fav')?.checked),
          notes: $('#bw-f-notes')?.value || '',
        };
        if (itype === 1) {
          payload.username = $('#bw-f-user')?.value || '';
          payload.password = $('#bw-f-pass')?.value || '';
          payload.totp = $('#bw-f-totp')?.value || '';
          payload.uris = $('#bw-f-uris')?.value || '';
        } else if (itype === 3) {
          payload.cardholderName = $('#bw-f-cardholder')?.value || '';
          payload.brand = $('#bw-f-brand')?.value || '';
          payload.number = $('#bw-f-cardnum')?.value || '';
          payload.expMonth = $('#bw-f-expm')?.value || '';
          payload.expYear = $('#bw-f-expy')?.value || '';
          payload.code = $('#bw-f-cvv')?.value || '';
        } else if (itype === 4) {
          payload.firstName = $('#bw-f-first')?.value || '';
          payload.lastName = $('#bw-f-last')?.value || '';
          payload.email = $('#bw-f-iemail')?.value || '';
          payload.phone = $('#bw-f-iphone')?.value || '';
          payload.company = $('#bw-f-icompany')?.value || '';
          payload.username = $('#bw-f-iuser')?.value || '';
        }
        if (!payload.name) return toast('请先填写条目名称', 'err');
        state.bwBusy = true; renderCurrentTab();
        const r = await apiPost(isEdit ? '/api/bitwarden/item/edit' : '/api/bitwarden/item/create', payload).catch((e) => ({ ok: false, error: e?.message || '保存失败' }));
        state.bwBusy = false;
        if (!r?.ok) { toast(r?.error || '保存失败', 'err'); renderCurrentTab(); return; }
        toast(r.message || '已保存', 'ok');
        state.bwEditMode = '';
        await loadBitwardenItems(true);
        if (r.id) {
          state.bwSelectedId = r.id;
          const det = await apiGet('/api/bitwarden/item?id=' + encodeURIComponent(r.id)).catch(() => null);
          if (det?.ok) state.bwSelectedItem = det.item;
        }
        renderCurrentTab();
      };
    }
    $$('[data-bw-cat]').forEach((b) => {
      b.onclick = async () => {
        state.bwFilter = { kind: b.dataset.bwCat, folderId: '', trash: false };
        await loadBitwardenItems(false);
        renderCurrentTab();
      };
    });
    $$('[data-bw-folder]').forEach((b) => {
      b.onclick = async () => {
        state.bwFilter = { kind: 'all', folderId: b.dataset.bwFolder, trash: false };
        await loadBitwardenItems(false);
        renderCurrentTab();
      };
    });
    $$('[data-bw-trash]').forEach((b) => {
      b.onclick = async () => {
        state.bwFilter = { kind: 'all', folderId: '', trash: true };
        await loadBitwardenItems(false);
        renderCurrentTab();
      };
    });
    if ($('#btn-bw-add-folder')) {
      $('#btn-bw-add-folder').onclick = async () => {
        const name = window.prompt('输入新文件夹名称：');
        if (!name || !name.trim()) return;
        const r = await apiPost('/api/bitwarden/folder/create', { name: name.trim() });
        toast(r?.message || r?.error || '操作完成', r?.ok ? 'ok' : 'err');
        if (r?.ok) { await loadBitwardenItems(true); renderCurrentTab(); }
      };
    }
    if ($('#inp-bw-search')) {
      let timer = null;
      $('#inp-bw-search').oninput = (e) => {
        state.bwSearch = e.target.value;
        clearTimeout(timer);
        timer = setTimeout(async () => {
          await loadBitwardenItems(false);
          const pos = e.target.selectionStart;
          renderCurrentTab();
          const el = $('#inp-bw-search');
          if (el) { el.focus(); el.setSelectionRange(pos, pos); }
        }, 180);
      };
    }
    $$('[data-bw-select]').forEach((b) => {
      b.onclick = async () => {
        const id = b.dataset.bwSelect;
        state.bwSelectedId = id;
        state.bwEditMode = '';
        const r = await apiGet('/api/bitwarden/item?id=' + encodeURIComponent(id)).catch(() => null);
        if (r?.ok) state.bwSelectedItem = r.item;
        else if (r?.locked) { state.bwStatus = await apiGet('/api/bitwarden/status?force=1'); state.bwVault = null; }
        renderCurrentTab();
      };
    });
    $$('[data-bw-reveal]').forEach((b) => {
      b.onclick = () => { const k = b.dataset.bwReveal; state.bwReveal[k] = !state.bwReveal[k]; renderCurrentTab(); };
    });
    $$('[data-bw-copy]').forEach((b) => {
      b.onclick = () => {
        const it = state.bwSelectedItem;
        if (!it) return;
        const kind = b.dataset.bwCopy;
        if (kind === 'username') bwCopyText(it.login?.username, '用户名');
        else if (kind === 'password') bwCopyText(it.login?.password, '密码');
        else if (kind === 'totp') bwCopyText(it.totp_live?.code, 'TOTP 验证码');
        else if (kind === 'notes') bwCopyText(it.notes, '备注');
        else if (kind === 'card_number') bwCopyText(it.card?.number, '卡号');
        else if (kind === 'card_code') bwCopyText(it.card?.code, 'CVV');
        else if (kind === 'ident_email') bwCopyText(it.identity?.email, '邮箱');
      };
    });
    $$('[data-bw-copy-uri]').forEach((b) => {
      b.onclick = () => bwCopyText((state.bwSelectedItem?.login?.uris || [])[Number(b.dataset.bwCopyUri)], '网址');
    });
    $$('[data-bw-copy-cf]').forEach((b) => {
      b.onclick = () => bwCopyText((state.bwSelectedItem?.fields || [])[Number(b.dataset.bwCopyCf)]?.value, '字段值');
    });
    if ($('#btn-bw-refresh-totp')) {
      $('#btn-bw-refresh-totp').onclick = async () => {
        if (!state.bwSelectedItem?.id) return;
        const r = await apiGet('/api/bitwarden/totp?id=' + encodeURIComponent(state.bwSelectedItem.id));
        if (r?.ok) { state.bwSelectedItem.totp_live = r; renderCurrentTab(); }
      };
    }
    if ($('#btn-bw-edit-item')) $('#btn-bw-edit-item').onclick = () => { state.bwEditMode = 'edit'; renderCurrentTab(); };
    if ($('#btn-bw-toggle-fav')) {
      $('#btn-bw-toggle-fav').onclick = async () => {
        if (!state.bwSelectedItem?.id) return;
        const nextFav = !state.bwSelectedItem.favorite;
        const r = await apiPost('/api/bitwarden/item/edit', { id: state.bwSelectedItem.id, favorite: nextFav });
        if (r?.ok) { state.bwSelectedItem.favorite = nextFav; await loadBitwardenItems(true); renderCurrentTab(); }
      };
    }
    if ($('#btn-bw-del-item')) {
      $('#btn-bw-del-item').onclick = async () => {
        if (!state.bwSelectedItem?.id || !window.confirm(`确定将「${state.bwSelectedItem.name}」移入回收站吗？`)) return;
        const r = await apiPost('/api/bitwarden/item/delete', { id: state.bwSelectedItem.id, permanent: false });
        toast(r?.message || r?.error || '已处理', r?.ok ? 'ok' : 'err');
        if (r?.ok) { state.bwSelectedId = ''; state.bwSelectedItem = null; await loadBitwardenItems(true); renderCurrentTab(); }
      };
    }
    if ($('#btn-bw-restore-item')) {
      $('#btn-bw-restore-item').onclick = async () => {
        if (!state.bwSelectedItem?.id) return;
        const r = await apiPost('/api/bitwarden/item/restore', { id: state.bwSelectedItem.id });
        toast(r?.message || r?.error || '已恢复', r?.ok ? 'ok' : 'err');
        if (r?.ok) { state.bwSelectedId = ''; state.bwSelectedItem = null; await loadBitwardenItems(true); renderCurrentTab(); }
      };
    }
    if ($('#btn-bw-perm-del-item')) {
      $('#btn-bw-perm-del-item').onclick = async () => {
        if (!state.bwSelectedItem?.id || !window.confirm(`彻底永久删除「${state.bwSelectedItem.name}」？此操作不可撤销！`)) return;
        const r = await apiPost('/api/bitwarden/item/delete', { id: state.bwSelectedItem.id, permanent: true });
        toast(r?.message || r?.error || '已永久删除', r?.ok ? 'ok' : 'err');
        if (r?.ok) { state.bwSelectedId = ''; state.bwSelectedItem = null; await loadBitwardenItems(true); renderCurrentTab(); }
      };
    }
    $$('[data-bw-audit-jump]').forEach((b) => {
      b.onclick = async () => {
        state.bwSubtab = 'vault';
        state.bwSelectedId = b.dataset.bwAuditJump;
        state.bwEditMode = 'edit';
        const r = await apiGet('/api/bitwarden/item?id=' + encodeURIComponent(state.bwSelectedId)).catch(() => null);
        if (r?.ok) state.bwSelectedItem = r.item;
        renderCurrentTab();
      };
    });
    $$('[data-bw-gen-mode]').forEach((b) => {
      b.onclick = async () => {
        state.bwGenOpts.mode = b.dataset.bwGenMode;
        const r = await apiPost('/api/bitwarden/generate', state.bwGenOpts).catch(() => null);
        if (r?.ok) state.bwGenValue = r.value;
        renderCurrentTab();
      };
    });
    for (const [id, key] of [['bw-gen-len', 'length'], ['bw-gen-words', 'words']]) {
      const range = $('#' + id);
      if (!range) continue;
      range.oninput = () => {
        state.bwGenOpts[key] = Number(range.value);
        range.previousElementSibling.textContent = range.value;
      };
    }
    if ($('#bw-gen-sep')) $('#bw-gen-sep').oninput = (e) => { state.bwGenOpts.separator = e.target.value || '-'; };
    $$('[data-bw-gchk]').forEach((c) => { c.onchange = () => { state.bwGenOpts[c.dataset.bwGchk] = c.checked; }; });
    if ($('#btn-bw-gen-run')) {
      $('#btn-bw-gen-run').onclick = async () => {
        const r = await apiPost('/api/bitwarden/generate', state.bwGenOpts);
        if (r?.ok) { state.bwGenValue = r.value; renderCurrentTab(); }
        else toast(r?.error || '生成失败', 'err');
      };
    }
    if ($('#btn-bw-gen-copy')) $('#btn-bw-gen-copy').onclick = () => bwCopyText(state.bwGenValue, '生成的密码');
    $$('[data-bw-open-platform]').forEach((b) => {
      b.onclick = async () => {
        const r = await apiPost('/api/bitwarden/open-platform', { target: b.dataset.bwOpenPlatform }).catch(() => null);
        if (r?.ok) toast(r.message || '已打开');
        else toast(actionFailure(r || {}, '打开入口失败'), 'err');
      };
    });
    if ($('#sel-bw-import-fmt')) $('#sel-bw-import-fmt').onchange = (e) => { state.bwImportFormat = e.target.value; };
    if ($('#inp-bw-import-file')) {
      $('#inp-bw-import-file').onchange = async (e) => {
        const f = e.target.files?.[0];
        if (!f) return;
        state.bwImportName = f.name;
        state.bwImportText = await f.text();
        renderCurrentTab();
      };
    }
    if ($('#btn-bw-import-run')) {
      $('#btn-bw-import-run').onclick = async () => {
        if (!state.bwImportText) return toast('请先选择要导入的 CSV / JSON 文件', 'err');
        state.bwBusy = true; renderCurrentTab();
        const r = await apiPost('/api/bitwarden/import', { format: state.bwImportFormat, content: state.bwImportText }).catch((e) => ({ ok: false, error: e?.message || '导入失败' }));
        state.bwBusy = false;
        if (r?.ok) {
          state.bwImportText = ''; state.bwImportName = '';
          toast(r.message || '导入完成', 'ok');
          await loadBitwardenItems(true);
        } else {
          toast(r?.error || '导入失败', 'err');
        }
        renderCurrentTab();
      };
    }
    if ($('#btn-oauth-pool-sync')) {
      $('#btn-oauth-pool-sync').onclick = async () => {
        const r = await apiPost('/api/actions/oauth-pool-sync', {});
        toast(r?.ok ? `已同步账号池（共 ${r.total} 个，新增 ${r.imported} 个）` : '同步失败', r?.ok ? 'ok' : 'err');
        if (await loadTabData('login-hub')) requestBackgroundRender('login-hub');
      };
    }
    if (state.tab === 'billing-ledger') {
      const showLedgerHistoryPoint = event => {
        const detail = $('#ledger-history-detail');
        if (detail) detail.textContent = event.currentTarget.getAttribute('aria-label');
      };
      $$('[data-ledger-hist-point]').forEach(point => {
        point.addEventListener('pointerenter', showLedgerHistoryPoint);
        point.addEventListener('focus', showLedgerHistoryPoint);
        point.addEventListener('click', showLedgerHistoryPoint);
      });
      $$('[data-bl-subtab]').forEach((b) => {
        b.onclick = async () => {
          state.billingSubtab = b.dataset.blSubtab || 'recharge';
          await loadTabData('billing-ledger');
          renderCurrentTab();
        };
      });
      if ($('#btn-billing-refresh')) {
        $('#btn-billing-refresh').onclick = async () => {
          state.billingBusy = true;
          renderCurrentTab();
          const r = await apiPost('/api/actions/billing-refresh', {}).catch(() => null);
          state.billingBusy = false;
          if (r?.ok) state.billingHub = r;
          toast(r?.ok ? '已刷新各厂商与中转站实时余额' : '刷新失败', r?.ok ? 'ok' : 'err');
          renderCurrentTab();
        };
      }
      if ($('#btn-billing-alert-push')) {
        $('#btn-billing-alert-push').onclick = async () => {
          const r = await apiPost('/api/actions/billing-alert', { force: true }).catch(() => null);
          if (r?.sent) toast(`已向飞书推送 ${r.alert_count} 项余额/到期提醒`, 'ok');
          else if (r?.reason === 'no_billing_alerts') toast('当前所有余额与会员均正常，无需告警', 'ok');
          else toast(r?.reason || '飞书推送失败', 'err');
        };
      }
      if ($('#btn-billing-add-toggle')) {
        $('#btn-billing-add-toggle').onclick = () => {
          state.billingEditId = '';
          state.billingAddOpen = !state.billingAddOpen;
          renderCurrentTab();
        };
      }
      if ($('#btn-billing-form-close')) {
        $('#btn-billing-form-close').onclick = () => {
          state.billingEditId = '';
          state.billingAddOpen = false;
          renderCurrentTab();
        };
      }
      $$('[data-billing-open]').forEach((b) => {
        b.onclick = async () => {
          const r = await apiPost('/api/actions/billing-open', { id: b.dataset.billingOpen, mode: b.dataset.billingMode || 'pay' }).catch(() => null);
          toast(r?.summary || (r?.ok ? '已打开充值页' : '打开失败'), r?.ok ? 'ok' : 'err');
        };
      });
      $$('[data-billing-edit]').forEach((b) => {
        b.onclick = () => {
          state.billingAddOpen = false;
          state.billingEditId = b.dataset.billingEdit || '';
          renderCurrentTab();
        };
      });
      $$('[data-billing-delete]').forEach((b) => {
        b.onclick = async () => {
          const label = b.dataset.name || b.dataset.billingDelete || '此项';
          if (!window.confirm(`确认删除自定义付费监控项「${label}」？`)) return;
          const r = await apiPost('/api/actions/billing-delete', { id: b.dataset.billingDelete }).catch(() => null);
          if (r?.ok && r.hub) state.billingHub = r.hub;
          state.billingEditId = '';
          toast(r?.ok ? '已删除自定义订阅' : '删除失败', r?.ok ? 'ok' : 'err');
          renderCurrentTab();
        };
      });
      if ($('#btn-billing-form-save')) {
        $('#btn-billing-form-save').onclick = async () => {
          const payload = {
            id: $('#bl-f-id')?.value || '',
            name: $('#bl-f-name')?.value || '',
            group: $('#bl-f-group')?.value || '',
            url: $('#bl-f-url')?.value || '',
            manual_balance: $('#bl-f-manual-bal')?.value ?? '',
            low_threshold: $('#bl-f-threshold')?.value ?? '',
            expires_at: $('#bl-f-expires')?.value || '',
            warn_days: $('#bl-f-warn-days')?.value || '5',
            monthly_cost: $('#bl-f-monthly')?.value ?? '',
            currency: $('#bl-f-currency')?.value || 'CNY',
          };
          const r = await apiPost('/api/actions/billing-save', payload).catch((e) => ({ ok: false, reason: e?.message }));
          if (r?.ok && r.hub) {
            state.billingHub = r.hub;
            state.billingEditId = '';
            state.billingAddOpen = false;
            toast('已保存监控阈值与到期设置', 'ok');
            renderCurrentTab();
          } else {
            toast(r?.reason || '保存失败（网址需以 https:// 开头）', 'err');
          }
        };
      }
      $$('[data-ld-mode]').forEach((b) => {
        b.onclick = () => {
          state.ledgerInputMode = b.dataset.ldMode || 'quick';
          renderCurrentTab();
        };
      });
      if ($('#ld-month-pick')) {
        $('#ld-month-pick').onchange = async (e) => {
          state.ledgerMonth = e.target.value || '';
          state.ledgerSelectedDay = -1;
          await loadTabData('billing-ledger');
          renderCurrentTab();
        };
      }
      const submitQuick = async () => {
        const text = ($('#inp-ld-quick')?.value || '').trim();
        if (!text) return toast('请先输入消费内容与金额，如：午饭 35 微信', 'err');
        const r = await apiPost('/api/actions/ledger-add', { text }).catch((e) => ({ ok: false, reason: e?.message }));
        if (r?.ok) {
          if (r.snapshot) state.ledger = r.snapshot;
          toast(`已入账：${r.category} · ${r.method} ¥${Number(r.amount || 0).toFixed(2)}`, 'ok');
          renderCurrentTab();
        } else {
          toast(r?.reason || '未能识别金额', 'err');
        }
      };
      if ($('#btn-ld-quick-add')) $('#btn-ld-quick-add').onclick = submitQuick;
      if ($('#inp-ld-quick')) $('#inp-ld-quick').onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); submitQuick(); } };
      if ($('#btn-ld-form-add')) {
        $('#btn-ld-form-add').onclick = async () => {
          const r = await apiPost('/api/actions/ledger-add', {
            amount: $('#ld-f-amt')?.value || '',
            direction: $('#ld-f-dir')?.value || 'expense',
            method: $('#ld-f-method')?.value || '微信',
            category: $('#ld-f-cat')?.value || '其他',
            tx_date: $('#ld-f-date')?.value || '',
            note: $('#ld-f-note')?.value || '',
          }).catch((e) => ({ ok: false, reason: e?.message }));
          if (r?.ok) {
            if (r.snapshot) state.ledger = r.snapshot;
            toast('已写入个人账本并更新 Obsidian', 'ok');
            renderCurrentTab();
          } else {
            toast(r?.reason || '入账失败', 'err');
          }
        };
      }
      if ($('#btn-ld-csv-import')) {
        $('#btn-ld-csv-import').onclick = async () => {
          const file = $('#inp-ld-csv-file')?.files?.[0];
          if (!file) return toast('请先选择导出的支付宝或微信账单 CSV 文件', 'err');
          const buf = await file.arrayBuffer();
          let text = '';
          try { text = new TextDecoder('utf-8', { fatal: true }).decode(buf); }
          catch { try { text = new TextDecoder('gb18030').decode(buf); } catch { text = new TextDecoder('utf-8').decode(buf); } }
          const r = await apiPost('/api/actions/ledger-import-csv', { csv_text: text, filename: file.name }).catch((e) => ({ ok: false, reason: e?.message }));
          if (r?.ok) {
            if (r.snapshot) state.ledger = r.snapshot;
            toast(`导入完成：新增 ${r.added} 笔，自动去重 ${r.deduped} 笔`, 'ok');
            renderCurrentTab();
          } else {
            toast(r?.reason || 'CSV 导入失败', 'err');
          }
        };
      }
      if ($('#btn-ld-open-obsidian')) {
        $('#btn-ld-open-obsidian').onclick = async () => {
          const r = await apiPost('/api/actions/ledger-open-obsidian', { month: state.ledgerMonth || state.ledger?.month || '' }).catch(() => null);
          toast(r?.summary || (r?.ok ? '已打开 Obsidian 月账本' : '打开失败'), r?.ok ? 'ok' : 'err');
        };
      }
      if ($('#btn-ld-copy-shortcut')) {
        $('#btn-ld-copy-shortcut').onclick = () => {
          const ep = state.ledger?.iphone_shortcut_hint?.endpoint || 'http://127.0.0.1:20002/api/actions/ledger-add';
          navigator.clipboard?.writeText(ep).then(() => toast('已复制记账接口地址，可直接填入 iPhone 快捷指令', 'ok')).catch(() => toast('复制失败', 'err'));
        };
      }
      $$('[data-ld-del]').forEach((b) => {
        b.onclick = async () => {
          if (!window.confirm('确认删除这笔账本记录？')) return;
          const r = await apiPost('/api/actions/ledger-delete', { id: Number(b.dataset.ldDel) }).catch(() => null);
          if (r?.ok && r.snapshot) state.ledger = r.snapshot;
          toast(r?.ok ? '已删除该笔记录并同步更新 Obsidian' : '删除失败', r?.ok ? 'ok' : 'err');
          renderCurrentTab();
        };
      });
      const reloadLedgerFilters = async () => {
        state.ledgerMethodFilter = $('#ld-flt-method')?.value || '';
        state.ledgerCatFilter = $('#ld-flt-cat')?.value || '';
        state.ledgerQuery = $('#ld-flt-q')?.value || '';
        await loadTabData('billing-ledger');
        renderCurrentTab();
      };
      if ($('#ld-flt-method')) $('#ld-flt-method').onchange = reloadLedgerFilters;
      if ($('#ld-flt-cat')) $('#ld-flt-cat').onchange = reloadLedgerFilters;
      if ($('#ld-flt-q')) $('#ld-flt-q').onchange = reloadLedgerFilters;
      const dailyWrap = $('#ledger-daily-wrap');
      const dailyTip = $('#ledger-daily-tip');
      const dailyDetail = $('#ledger-daily-detail');
      if (dailyWrap && state.ledger?.daily_series) {
        const series = state.ledger.daily_series;
        dailyWrap.querySelectorAll('[data-ledger-day-idx]').forEach((el) => {
          el.onmouseenter = () => {
            const idx = Number(el.dataset.ledgerDayIdx);
            const row = series[idx];
            if (!row) return;
            state.ledgerSelectedDay = idx;
            if (dailyDetail) {
              dailyDetail.innerHTML = `<span><b>${esc(row.date)}</b> · 支出 <b>¥${Number(row.expense || 0).toFixed(2)}</b> · 收入 <b>¥${Number(row.income || 0).toFixed(2)}</b> · 共 ${row.count || 0} 笔</span><span class="muted-sm">悬停柱子查看每日明细</span>`;
            }
            if (dailyTip) {
              dailyTip.textContent = `${row.date} 支出 ¥${Number(row.expense || 0).toFixed(2)} (${row.count || 0}笔)`;
              dailyTip.classList.remove('hidden');
              const rect = dailyWrap.getBoundingClientRect();
              const er = el.getBoundingClientRect();
              dailyTip.style.left = `${Math.max(8, Math.min(rect.width - 180, er.left - rect.left))}px`;
              dailyTip.style.top = '6px';
            }
          };
          el.onmouseleave = () => { if (dailyTip) dailyTip.classList.add('hidden'); };
        });
      }
    }
    if ($('#btn-sa-dispatch')) {
      $('#btn-sa-dispatch').onclick = async () => {
        const task = ($('#inp-sa-task')?.value || '').trim();
        if (!task) return toast('请先输入要派发的任务内容', 'err');
        const harness = $('#sel-sa-harness')?.value || '';
        const model = $('#sel-sa-model')?.value || '';
        const rawPaths = ($('#inp-sa-paths')?.value || '').trim();
        const target_paths = rawPaths ? rawPaths.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean) : [];
        const isolate_worktree = Boolean($('#chk-sa-worktree')?.checked);
        const execute = Boolean($('#chk-sa-exec')?.checked);
        state.dispatchBusy = true;
        renderCurrentTab();
        const r = await apiPost('/api/actions/super-agent-dispatch', {
          task, harness, model, target_paths, isolate_worktree, execute, source: 'cockpit-ui',
        }).catch((e) => ({ ok: false, reason: e?.message || '派单失败' }));
        state.dispatchBusy = false;
        state.dispatchLastResult = r;
        toast(r?.conflict ? '检测到并发写锁冲突，已拦截（可勾选 Worktree 隔离）' : (r?.ok ? '派单完成' : (r?.reason || '派单失败')), r?.ok ? 'ok' : 'err');
        await loadTabData('agents');
        renderCurrentTab();
      };
    }
    $$('[data-release-lock]').forEach((b) => {
      b.onclick = async () => {
        const r = await apiPost('/api/actions/agent-lock', { action: 'release', lease_id: b.dataset.releaseLock, force: true }).catch(() => null);
        toast(r?.ok ? '写锁已释放' : '释放失败', r?.ok ? 'ok' : 'err');
        await loadTabData('agents');
        renderCurrentTab();
      };
    });
    if ($('#btn-locks-refresh')) {
      $('#btn-locks-refresh').onclick = async () => {
        await loadTabData('agents');
        renderCurrentTab();
      };
    }
    if ($('#btn-hi-toggle')) {
      $('#btn-hi-toggle').onclick = async () => {
        const cur = Boolean(state.hermesIncidents?.config?.enabled ?? true);
        const r = await confirmedPost('/api/hermes-incidents/config', { enabled: !cur });
        if (r?.status) state.hermesIncidents = r.status;
        renderCurrentTab();
      };
    }
    $$('[data-hi-tier]').forEach((b) => {
      b.onclick = async () => {
        const key = b.dataset.hiTier;
        const cur = Boolean(state.hermesIncidents?.config?.[key] ?? true);
        const r = await confirmedPost('/api/hermes-incidents/config', { [key]: !cur });
        if (r?.status) state.hermesIncidents = r.status;
        renderCurrentTab();
      };
    });
    if ($('#btn-hi-dryrun')) {
      $('#btn-hi-dryrun').onclick = async () => {
        const r = await confirmedPost('/api/hermes-incidents/report', {
          source: 'cockpit-ui-dryrun',
          endpoint: '/api/magpie/probe',
          host: 'mini',
          error: 'HTTP 503 upstream timeout (dry-run drill)',
          summary: '消息触发抢修总线演练',
          dry_run: true,
          sync: true,
        });
        toast(r?.ok ? `演练通过：${r.incident?.tier || 'L1'} -> ${r.incident?.dispatch?.peer || 'mini-hermes'}` : '演练失败', r?.ok ? 'ok' : 'err');
        const st = await apiGet('/api/hermes-incidents').catch(() => null);
        if (st?.ok) state.hermesIncidents = st;
        renderCurrentTab();
      };
    }
    if ($('#btn-hi-clear')) {
      $('#btn-hi-clear').onclick = async () => {
        const r = await confirmedPost('/api/hermes-incidents/clear', {});
        if (r?.status) state.hermesIncidents = r.status;
        renderCurrentTab();
      };
    }
    if ($('#btn-hi-refresh')) {
      $('#btn-hi-refresh').onclick = async () => {
        const st = await apiGet('/api/hermes-incidents').catch(() => null);
        if (st?.ok) state.hermesIncidents = st;
        renderCurrentTab();
      };
    }
    $$('[data-dc-agent]').forEach((b) => {
      b.onclick = () => {
        state.dispatchSelectedAgent = b.dataset.dcAgent || '__all__';
        renderCurrentTab();
      };
    });
    $$('[data-dc-filter]').forEach((b) => {
      b.onclick = () => {
        state.dispatchFilter = b.dataset.dcFilter || 'all';
        renderCurrentTab();
      };
    });
    $$('[data-dc-drawer]').forEach((b) => {
      b.onclick = async () => {
        const next = b.dataset.dcDrawer || '';
        state.dispatchDrawer = state.dispatchDrawer === next ? '' : next;
        if (state.dispatchDrawer === 'sync' && !state.dispatchSyncBundle) {
          const r = await apiPost('/api/dispatch/sync-clients', { write_files: false }).catch(() => null);
          if (r?.ok) state.dispatchSyncBundle = r;
        }
        renderCurrentTab();
      };
    });
    if ($('#inp-dc-search')) {
      $('#inp-dc-search').oninput = (e) => {
        state.dispatchQuery = e.target.value;
        renderCurrentTab();
        const inp = $('#inp-dc-search');
        if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
      };
    }
    $$('[data-dc-toggle-prov]').forEach((b) => {
      b.onclick = async () => {
        const pid = b.dataset.dcToggleProv;
        const agentId = state.dispatchSelectedAgent === '__all__' ? '' : state.dispatchSelectedAgent;
        const r = await confirmedPost('/api/dispatch/toggle-provider', { provider_id: pid, agent_id: agentId });
        if (r?.state) state.dispatchState = r.state;
        renderCurrentTab();
      };
    });
    if ($('#btn-dc-policy')) {
      $('#btn-dc-policy').onclick = async () => {
        const next = state.dispatchState?.high_risk_policy === 'approve' ? 'allow_audit' : 'approve';
        const r = await confirmedPost('/api/dispatch/policy', { high_risk_policy: next });
        if (r?.state) state.dispatchState = r.state;
        renderCurrentTab();
      };
    }
    $$('[data-dc-approve]').forEach((b) => {
      b.onclick = async () => {
        const r = await confirmedPost('/api/dispatch/approval', { approval_id: b.dataset.dcApprove, decision: 'approve' });
        if (r?.state) state.dispatchState = r.state;
        toast(r?.ok ? '已放行并执行' : '放行失败', r?.ok ? 'ok' : 'err');
        renderCurrentTab();
      };
    });
    $$('[data-dc-reject]').forEach((b) => {
      b.onclick = async () => {
        const r = await confirmedPost('/api/dispatch/approval', { approval_id: b.dataset.dcReject, decision: 'reject' });
        if (r?.state) state.dispatchState = r.state;
        renderCurrentTab();
      };
    });
    if ($('#btn-dc-import')) {
      $('#btn-dc-import').onclick = async () => {
        const raw = ($('#inp-dc-paste')?.value || '').trim();
        if (!raw) { toast('请先粘贴 JSON 配置', 'warn'); return; }
        const r = await confirmedPost('/api/dispatch/import-paste', { raw_json: raw });
        if (r?.state) state.dispatchState = r.state;
        toast(r?.ok ? `已接入 ${(r.added || []).join(', ')}` : (r?.error || '解析失败'), r?.ok ? 'ok' : 'err');
        renderCurrentTab();
      };
    }
    $$('[data-dc-del]').forEach((b) => {
      b.onclick = async () => {
        const r = await confirmedPost('/api/dispatch/remove-provider', { provider_id: b.dataset.dcDel });
        if (r?.state) state.dispatchState = r.state;
        renderCurrentTab();
      };
    });
    $$('[data-dc-probe]').forEach((b) => {
      b.onclick = async () => {
        const r = await confirmedPost('/api/dispatch/probe-provider', { provider_id: b.dataset.dcProbe });
        if (r?.state) state.dispatchState = r.state;
        toast(r?.ok ? `探测成功（${r.tool_count ?? 0} 个工具）` : (r?.error || '探测失败'), r?.ok ? 'ok' : 'err');
        renderCurrentTab();
      };
    });
    if ($('#btn-dc-test-call')) {
      $('#btn-dc-test-call').onclick = async () => {
        const ag = state.dispatchSelectedAgent === '__all__' ? 'codex' : state.dispatchSelectedAgent;
        const r = await apiPost('/api/dispatch/call-tool', { agent_id: ag, tool_name: 'fleet__hardware_status', arguments: {} }).catch(() => null);
        const st = await apiGet('/api/dispatch/state').catch(() => null);
        if (st?.ok) state.dispatchState = st;
        toast(r?.ok ? `已实测 ${ag} -> fleet__hardware_status` : (r?.error || '调用被拦截或失败'), r?.ok ? 'ok' : 'warn');
        renderCurrentTab();
      };
    }
    if ($('#btn-dc-sync-preview')) {
      $('#btn-dc-sync-preview').onclick = async () => {
        const r = await confirmedPost('/api/dispatch/sync-clients', { write_files: false });
        if (r?.ok) state.dispatchSyncBundle = r;
        toast(r?.ok ? '已生成全 6 家 Agent 单入口配置' : '生成失败', r?.ok ? 'ok' : 'err');
        renderCurrentTab();
      };
    }
    if ($('#btn-dc-sync-write')) {
      $('#btn-dc-sync-write').onclick = async () => {
        const r = await confirmedPost('/api/dispatch/sync-clients', { write_files: true });
        if (r?.ok) state.dispatchSyncBundle = r;
        toast(r?.ok ? '已安全写入 JSON 客户端（已自动备份原文件）' : '写入失败', r?.ok ? 'ok' : 'err');
        renderCurrentTab();
      };
    }
    $$('[data-confirm-dispatch]').forEach((b) => {
      b.onclick = async () => {
        const r = await apiPost('/api/actions/super-agent-dispatch', { action: 'confirm', task_id: b.dataset.confirmDispatch }).catch(() => null);
        toast(r?.ok ? `已确认执行 ${b.dataset.confirmDispatch}` : (r?.reason || '确认失败'), r?.ok ? 'ok' : 'err');
        await loadTabData('agents');
        renderCurrentTab();
      };
    });
    if ($('#btn-ccs-add-toggle')) {
      $('#btn-ccs-add-toggle').onclick = () => $('#ccs-add-form')?.showModal();
    }
    if ($('#btn-ccs-add-cancel')) $('#btn-ccs-add-cancel').onclick = () => $('#ccs-add-form')?.close();
    if ($('#btn-ccs-add-submit')) {
      $('#btn-ccs-add-submit').onclick = async () => {
        const button = $('#btn-ccs-add-submit');
        const dialog = $('#ccs-add-form');
        button.disabled = true;
        try {
          await saveGateway('/api/magpie/create-provider', {
            app_type: state.gatewayAppFilter, provider_id: $('#new-prov-id').value.trim(), name: $('#new-prov-name').value.trim(),
            base_url: $('#new-prov-url').value.trim(), default_model: $('#new-prov-model').value.trim(),
          }, '已添加供应商', () => dialog?.close());
        } finally {
          button.disabled = false;
        }
      };
    }
    $$('[data-benchmark-view]').forEach(button => {
      button.onclick = () => {
        state.benchmarkView = button.dataset.benchmarkView;
        const url = new URL(location.href);
        url.searchParams.set('tab','gw-benchmarks');
        url.searchParams.set('view',state.benchmarkView);
        if (state.benchmarkView === 'routing' && state.benchmarkDay) url.searchParams.set('day',state.benchmarkDay);
        else url.searchParams.delete('day');
        history.replaceState(null,'',url);
        renderCurrentTab();
      };
    });
    const routeMatrix = $('#desktop-route-matrix');
    if (routeMatrix) {
      routeMatrix.onchange = ({ target }) => {
        const key = target.dataset.desktopFilter;
        if (!Object.hasOwn(state.desktopRouteFilter, key)) return;
        state.desktopRouteFilter[key] = target.value;
        routeMatrix.innerHTML = renderDesktopRouteMatrix(state.modelBenchmarks.failover.desktop);
        routeMatrix.querySelector(`[data-desktop-filter="${key}"]`)?.focus({ preventScroll: true });
      };
      routeMatrix.onclick = saveDesktopDefaultScenario;
    }
    $$('.request-group').forEach(group => {
      group.onclick = event => {
        const button = event.target.closest('[data-route-request]');
        if (!button) return;
        const record = routeRequestRecords().find(item => item.id === button.dataset.routeRequest);
        if (!record) return toast('请求详情已更新，请刷新后重试', 'err');
        openDrawer(
          'route-request',
          record.model || record.requested_model || '模型请求详情',
          `${record.agent || record.app_type || 'Agent'} · ${record.stateText}`,
          record,
        );
      };
    });
    const dayInput = $('[data-benchmark-day]');
    if (dayInput) dayInput.onchange = async () => {
      if (!dayInput.validity.valid) return;
      const previous = state.benchmarkDay;
      const chosen = dayInput.value === state.modelBenchmarks.date ? '' : dayInput.value;
      state.benchmarkDay = chosen;
      try {
        await loadTabData('gw-benchmarks');
      } catch (e) {
        if (state.benchmarkDay === chosen) {
          state.benchmarkDay = previous;
          dayInput.value = previous || state.modelBenchmarks.date;
          toast('读取当天代理日志失败', 'err');
        }
        return;
      }
      if (state.benchmarkDay !== chosen || state.tab !== 'gw-benchmarks' || state.benchmarkView !== 'routing') return;
      const url = new URL(location.href);
      if (state.benchmarkDay) url.searchParams.set('day',state.benchmarkDay);
      else url.searchParams.delete('day');
      history.replaceState(null,'',url);
      renderCurrentTab();
    };
    $$('[data-benchmark-filter]').forEach((element) => {
      element.onchange = () => {
        const key = element.dataset.benchmarkFilter;
        state.benchmarkFilter[key] = element.value;
        if (key === 'query' || key === 'scope') state.benchmarkFilter.source = '';
        state.benchmarkFilter.page = 0;
        if (key === 'query') return;
        const expanded = $$('.ev-archive').map(section => section.open);
        const top = $('#main-content').scrollTop;
        renderCurrentTab();
        $$('.ev-archive').forEach((section,i) => { section.open = expanded[i]; });
        $('#main-content').scrollTop = top;
        $(`[data-benchmark-filter="${key}"]`)?.focus({preventScroll:true});
      };
    });
    $$('[data-benchmark-model]').forEach((element) => {
      element.onclick = () => {
        state.benchmarkFilter.query = element.dataset.benchmarkModel;
        state.benchmarkFilter.page = 0;
        renderCurrentTab();
        $('[data-benchmark-filter="query"]')?.focus();
      };
    });
    $$('[data-benchmark-page]').forEach((element) => {
      element.onclick = () => {
        state.benchmarkFilter.page = Number(element.dataset.benchmarkPage);
        renderCurrentTab();
        $('#benchmark-inventory').open = true;
        $('#benchmark-inventory')?.scrollIntoView({ block: 'nearest' });
      };
    });
    if ($('#btn-ccs-probe-all')) $('#btn-ccs-probe-all').onclick = async () => {
      const btn = $('#btn-ccs-probe-all');
      if (btn) btn.disabled = true;
      toast('正在并发实测全部供应商连通性与延迟…');
      const r = await confirmedPost('/api/magpie/probe-all', { app_type: state.gatewayAppFilter });
      if (btn) btn.disabled = false;
      if (r && Array.isArray(r.results)) {
        r.results.forEach((item) => {
          state.ccsProbeResults[`${item.app_type || state.gatewayAppFilter}:${item.id}`] = item;
        });
        const failed = r.results.filter((x) => !x.ok).map((x) => x.provider).slice(0, 3);
        toast(
          `测速完成：${r.reachable}/${r.total} 可达${failed.length ? ` · 异常：${failed.join('、')}` : ''}`,
          r.reachable === r.total ? 'ok' : 'err'
        );
        renderCurrentTab();
      }
    };
    $$('[data-ccs-switch]').forEach((b) => {
      b.onclick = () => saveGateway('/api/magpie/switch-provider', { app_type: state.gatewayAppFilter, provider_id: b.dataset.ccsSwitch }, '已切换当前供应商');
    });
    $$('[data-ccs-failover]').forEach((b) => {
      b.onclick = () => saveGateway('/api/magpie/update-provider', { app_type: state.gatewayAppFilter,
        provider_id: b.dataset.ccsFailover, in_failover_queue: b.dataset.val === '1' }, '容灾队列已更新');
    });
    $$('[data-ccs-probe]').forEach((b) => {
      b.onclick = async () => {
        const r = await apiPost('/api/magpie/probe', { app_type: state.gatewayAppFilter, provider_id: b.dataset.ccsProbe });
        const provider = r.provider || b.dataset.ccsProbe;
        const status = r.status_code ? ` · HTTP ${r.status_code}` : '';
        if (!r.ok) {
          toast(actionFailure(r, `${provider} 测速失败${status}`), 'err');
          return;
        }
        state.ccsProbeResults[`${state.gatewayAppFilter}:${b.dataset.ccsProbe}`] = r;
        toast(`${provider} 延迟 ${r.latency_ms}ms${status}`, 'ok');
        renderCurrentTab();
      };
    });
    $$('[data-ccs-clone]').forEach((b) => {
      b.onclick = () => saveGateway('/api/magpie/clone-provider', { app_type: state.gatewayAppFilter, source_id: b.dataset.ccsClone,
        new_id: `${b.dataset.ccsClone}-copy-${Date.now().toString().slice(-4)}`, new_name: `${b.dataset.name} 副本` }, '已复制副本');
    });
    $$('[data-ccs-del]').forEach((b) => {
      b.onclick = () => saveGateway('/api/magpie/delete-provider', { app_type: state.gatewayAppFilter, provider_id: b.dataset.ccsDel }, '已删除供应商');
    });
    $$('[data-matrix]').forEach((b) => {
      b.onclick = async () => {
        const r = await confirmedPost('/api/magpie/toggle-matrix', {
          table: b.dataset.matrix, id: b.dataset.id, agent_col: b.dataset.col, enabled: b.dataset.val === '1',
        });
        if (!r) return;
        const synced = (r.synced_targets || []).length ? ` · 已写入 ${r.synced_targets.join(', ')}` : '';
        toast(`${r.hot_reload_hint || '开关已保存'}${synced}`, 'ok');
        state.magpie = { ...state.magpie, ...await apiGet('/api/magpie').catch(() => null) };
        renderCurrentTab();
      };
    });
    bindLiveSearch('#inp-mcp-search', 'mcpSearch');
    if ($('#btn-mcp-add-toggle')) $('#btn-mcp-add-toggle').onclick = () => $('#mcp-add-form')?.classList.toggle('hidden');
    if ($('#btn-mcp-add-cancel')) $('#btn-mcp-add-cancel').onclick = () => $('#mcp-add-form')?.classList.add('hidden');
    if ($('#btn-mcp-add-submit')) {
      $('#btn-mcp-add-submit').onclick = async () => {
        const st = $('#mcp-new-type')?.value || 'stdio';
        const cmdOrUrl = $('#mcp-new-cmd')?.value || '';
        await saveGateway('/api/magpie/upsert-mcp', {
          id: $('#mcp-new-id')?.value,
          name: $('#mcp-new-id')?.value,
          server_type: st,
          command: st === 'stdio' ? cmdOrUrl : '',
          url: st === 'http' ? cmdOrUrl : '',
          args: $('#mcp-new-args')?.value || '',
          enabled_agents: { enabled_codex: true },
        }, 'MCP 已保存');
      };
    }
    $$('[data-del-mcp]').forEach((b) => {
      b.onclick = async () => {
        if (!confirm(`确定删除 MCP「${b.dataset.delMcp}」？`)) return;
        await saveGateway('/api/magpie/delete-mcp', { id: b.dataset.delMcp }, 'MCP 已删除');
      };
    });
    bindLiveSearch('#inp-skill-search', 'skillSearch', () => { state.skillPage = 0; });
    const skillSource = $('#sel-skill-source');
    if (skillSource) skillSource.onchange = () => {
      state.skillFilter = skillSource.value;
      state.skillPage = 0;
      renderCurrentTab();
    };
    $$('[data-skill-page]').forEach(button => {
      button.onclick = () => { state.skillPage = Number(button.dataset.skillPage); renderCurrentTab(); };
    });
    $$('[data-toggle-repo]').forEach((b) => {
      b.onclick = async () => {
        await saveGateway('/api/magpie/toggle-skill-repo', { owner: b.dataset.owner, name: b.dataset.name, enabled: b.dataset.val === '1' }, '技能仓库状态已更新');
      };
    });
    bindLiveSearch('#inp-price-search', 'priceSearch');
    $$('[data-price-vendor]').forEach((b) => { b.onclick = () => { state.priceVendor = b.dataset.priceVendor; renderCurrentTab(); }; });
    if ($('#btn-price-show-all')) $('#btn-price-show-all').onclick = () => { state.priceShowAll = true; renderCurrentTab(); };
    if ($('#btn-price-add-toggle')) $('#btn-price-add-toggle').onclick = () => $('#price-add-form')?.classList.toggle('hidden');
    if ($('#btn-price-add-cancel')) $('#btn-price-add-cancel').onclick = () => $('#price-add-form')?.classList.add('hidden');
    if ($('#btn-price-add-submit')) {
      $('#btn-price-add-submit').onclick = async () => {
        await saveGateway('/api/magpie/update-pricing', {
          model_id: $('#pr-new-id')?.value,
          input_cost: parseFloat($('#pr-new-in')?.value || '0'),
          output_cost: parseFloat($('#pr-new-out')?.value || '0'),
          cache_read_cost: parseFloat($('#pr-new-cr')?.value || '0'),
          cache_creation_cost: parseFloat($('#pr-new-cc')?.value || '0'),
        }, '模型单价已保存');
      };
    }
    $$('[data-edit-price]').forEach((b) => {
      b.onclick = async () => {
        const nv = prompt(`修改 ${b.dataset.editPrice} 四项单价（输入,输出,缓存读取,缓存写入 USD/1M）`, `${b.dataset.in},${b.dataset.out},${b.dataset.cr || 0},${b.dataset.cc || 0}`);
        if (!nv) return;
        const fields = nv.split(',').map(s => s.trim());
        if (!fields[0] || !fields[1] || fields.length > 4 || fields.some(s => s && !Number.isFinite(Number(s)))) {
          return toast('请输入有效的输入和输出单价，缓存单价可省略', 'err');
        }
        const [input_cost, output_cost, cache_read_cost, cache_creation_cost] = fields.map(s => s ? Number(s) : undefined);
        await saveGateway('/api/magpie/update-pricing', { model_id: b.dataset.editPrice,
          input_cost, output_cost, cache_read_cost, cache_creation_cost }, '模型单价已保存');
      };
    });
    $$('[data-del-price]').forEach((b) => {
      b.onclick = async () => {
        if (!confirm(`确定删除模型单价「${b.dataset.delPrice}」？`)) return;
        await saveGateway('/api/magpie/delete-pricing', { model_id: b.dataset.delPrice }, '单价条目已删除');
      };
    });
    $$('[data-save-slot]').forEach((b) => {
      b.onclick = async () => {
        const sm = b.dataset.saveSlot;
        const inp = document.querySelector(`[data-slot-input="${sm}"]`);
        if (!await confirmedPost('/api/magpie/update-slot', { slot_model: sm, target_model: inp?.value || '' })) return;
        toast(`槽位 ${sm} 映射已保存`);
        state.magpie = { ...state.magpie, ...await apiGet('/api/magpie') };
      };
    });
    $$('[data-del-prompt]').forEach((b) => {
      b.onclick = async () => {
        await saveGateway('/api/magpie/delete-prompt', { prompt_id: b.dataset.delPrompt, app_type: b.dataset.app }, '提示词已删除');
      };
    });
    $$('[data-pc-toggle]').forEach((b) => {
      b.onclick = async () => {
        await saveGateway('/api/magpie/proxy-config', { app_type: b.dataset.pcToggle, updates: { [b.dataset.field]: b.dataset.val === '1' } }, '代理策略已保存');
      };
    });
    $$('[data-pc-num]').forEach((inp) => {
      inp.onchange = async () => {
        const value = Number(inp.value);
        if (!inp.value.trim() || !Number.isInteger(value)) return toast('请输入整数', 'err');
        if (!await confirmedPost('/api/magpie/proxy-config', { app_type: inp.dataset.pcNum, updates: { [inp.dataset.field]: value } })) return;
        toast('超时/熔断参数已更新');
        state.magpie = { ...state.magpie, ...await apiGet('/api/magpie') };
      };
    });
    if ($('#btn-save-prompt')) $('#btn-save-prompt').onclick = () => saveGateway('/api/magpie/upsert-prompt', {
      app_type: state.gatewayAppFilter, name: $('#prompt-name').value, content: $('#prompt-content').value,
    }, '提示词已保存');

    // Quant & Automations
    if ($('#btn-quant-evolve')) $('#btn-quant-evolve').onclick = async () => {
      toast('正在触发量化自进化…');
      const r = await apiPost('/api/actions/quant-evolve', {});
      toast(r.run?.summary || (r.ok ? '完成' : actionFailure(r)), r.ok ? 'ok' : 'err');
      if (!r.ok && !r.run) return;
      state.quant = await apiGet('/api/quant');
      renderCurrentTab();
    };
    if ($('#btn-quote-search')) {
      $('#btn-quote-search').onclick = async () => {
        const qv = ($('#inp-quote-search')?.value || '').trim();
        if (!qv) return toast('请输入股票代码后再查询', 'err');
        const r = await apiGet(`/api/quant/quotes?symbols=${encodeURIComponent(qv)}`);
        if (r?.ok === false) return toast(actionFailure(r, '行情查询失败'), 'err');
        state.quoteSearchRows = r.rows || [];
        toast(`已查询到 ${state.quoteSearchRows.length} 只实时行情`);
        renderCurrentTab();
      };
    }
    if ($('#btn-quote-reset')) $('#btn-quote-reset').onclick = () => { state.quoteSearchRows = null; renderCurrentTab(); };
    bindLiveSearch('#inp-factor-search', 'factorSearch');
    $$('[data-factor-lib]').forEach((b) => { b.onclick = () => { state.factorLibFilter = b.dataset.factorLib; renderCurrentTab(); }; });
    $$('[data-auto-filter]').forEach((b) => { b.onclick = () => { state.autoFilter = b.dataset.autoFilter; renderCurrentTab(); }; });
    $$('[data-expand-auto]').forEach((tr) => { tr.onclick = () => { state.autoExpandedId = state.autoExpandedId === tr.dataset.expandAuto ? '' : tr.dataset.expandAuto; renderCurrentTab(); }; });
    $$('[data-run-auto]').forEach((b) => { b.onclick = () => { const t = (state.automations?.tasks || []).find((x) => x.id === b.dataset.runAuto); if (t) runAutomationTask(t); }; });

    // Agents & Sync Bus
    $$('[data-evo-sens]').forEach((b) => {
      b.onclick = async () => {
        const nextSens = b.dataset.evoSens;
        if (!await confirmedPost('/api/actions/evolution-policy', { sensitivity: nextSens })) return;
        if (state.agents?.policy) state.agents.policy.sensitivity = nextSens;
        toast('审批敏感度已更新');
        await loadTabData('agents');
        renderCurrentTab();
      };
    });
    async function decideItem(src, id, approve) {
      let action, body;
      if (src === 'rsi') {
        action = approve ? 'rsi-promote' : 'rsi-reject';
        body = { proposal_id: id };
      } else if (src === 'radar') {
        action = approve ? 'need-approve' : 'need-reject';
        body = { need_id: id };
      } else if (src === 'codex_skill' && approve) {
        action = 'skill-patch-action';
        body = { id, action: 'approve' };
      } else {
        return toast('该条目不支持此操作', 'err');
      }
      toast(approve ? '正在执行批准…' : '正在忽略条目…');
      if (!await confirmedPost('/api/actions/' + action, body)) return;
      if (state.agents?.high_risk_approvals) {
        state.agents.high_risk_approvals = state.agents.high_risk_approvals.filter((x) => x.id !== id);
      }
      renderCurrentTab();
      toast(approve ? '已批准' : '已忽略');
      await loadTabData('agents');
      renderCurrentTab();
    }
    $$('[data-approve-item]').forEach((b) => { b.onclick = () => decideItem(b.dataset.src, b.dataset.approveItem, true); });
    $$('[data-reject-item]').forEach((b) => { b.onclick = () => decideItem(b.dataset.src, b.dataset.rejectItem, false); });
    if ($('#btn-sync-bus-all')) $('#btn-sync-bus-all').onclick = async () => {
      if (!await confirmedPost('/api/sync-bus/trigger', { tier_id: 'all' })) return;
      toast('已触发全系统同步');
      await loadTabData('agents');
      renderCurrentTab();
    };
    $$('[data-tier-mode]').forEach((sel) => {
      sel.onchange = async () => {
        const [mode, sec] = sel.value.split(':');
        const r = await postSelection(sel, '/api/sync-bus/config', { tier_id: sel.dataset.tierMode, mode, interval_sec: Number(sec) });
        if (!r) return;
        state.syncBus = r.status;
        toast('更新频率已保存');
        renderCurrentTab();
      };
    });
    if ($('#btn-quick-note-send')) $('#btn-quick-note-send').onclick = async () => {
      const text = ($('#quick-note-input')?.value || '').trim();
      if (!text) return toast('请输入要记录的内容', 'err');
      const r = await apiPost('/api/actions/quick-capture', { text });
      const names = { schedule: '日程', todo: '待办', expense: '记账', bookmark: '收藏', preference: '偏好', note: '记事' };
      const result = r.ok ? `已识别为「${names[r.routed] || r.routed || '记事'}」并写入` : actionFailure(r, '记录失败');
      if ($('#quick-note-result')) $('#quick-note-result').textContent = result;
      toast(r.ok ? '已记录' : result, r.ok ? 'ok' : 'err');
    };
    if ($('#btn-port-audit')) $('#btn-port-audit').onclick = async () => {
      const receipt = await confirmedPost('/api/actions/port-guard-check', {});
      if (!receipt) return;
      beginRead('port-audit');
      state.portAudit = receipt;
      toast(receipt.complete ? '端口体检完成，请查看结果' : '端口体检采集不完整，请查看结果', receipt.complete ? 'ok' : 'err');
      state.ports = await apiGet('/api/ports');
      renderCurrentTab();
    };
    $$('[data-launch-app]').forEach((b) => {
      b.onclick = async () => {
        const nm = b.dataset.launchApp;
        if (await confirmedPost('/api/actions/launch-app', { app_name: nm })) toast(`已唤醒 ${nm}`);
      };
    });

    // Magpie Unified Agent Card + Dual-Column Picker + Profiles + Routing Groups + Privacy Masking
    $$('[data-mp-pick]').forEach((b) => {
      b.onclick = () => openMagpiePicker(b.dataset.mpPick);
    });
    $$('[data-mp-mode]').forEach((sel) => {
      sel.onchange = async () => {
        if (!await postSelection(sel, '/api/magpie/set-mode', { app_type: sel.dataset.mpMode, effective_mode: sel.value })) return;
        toast(`已切换 ${sel.dataset.mpMode} 为 ${sel.value}`);
        await loadTabData('gw-providers');
        renderCurrentTab();
      };
    });
    bindMagpieTraceControls();
    $$('[data-mp-apply-profile]').forEach((b) => {
      b.onclick = async () => {
        toast('正在按方案一键切换所有 Agent…');
        const r = await apiPost('/api/magpie/profile/apply', { id: b.dataset.mpApplyProfile });
        const applied = r.applied?.length || 0;
        const failed = r.failed?.length || 0;
        if (r.ok) toast(`已切换到方案「${r.profile_name}」（${applied} 项）`);
        else {
          toast(actionFailure(r, failed ? `方案未全部应用，完成 ${applied} 项，失败 ${failed} 项` : '切换方案失败'), 'err');
          if (!applied && !failed) return;
        }
        await Promise.all([loadTabData('gw-providers'), loadOverview()]);
        renderCurrentTab();
      };
    });
    if ($('#btn-mp-save-profile')) {
      $('#btn-mp-save-profile').onclick = async () => {
        const name = window.prompt('输入新方案名称（如：夜间省钱、全速冲刺）：');
        if (!name || !name.trim()) return;
        if (!await confirmedPost('/api/magpie/profile/save', { name: name.trim() })) return;
        toast(`已保存方案「${name.trim()}」`);
        state.magpie = { ...state.magpie, ...await apiGet('/api/magpie/state').catch(() => null) };
        renderCurrentTab();
      };
    }
    $$('[data-mp-grp-strategy]').forEach((sel) => {
      sel.onchange = async () => {
        const grp = ((state.magpie?.config?.routing_groups) || []).find((g) => g.id === sel.dataset.mpGrpStrategy);
        if (!grp) return;
        if (!await postSelection(sel, '/api/magpie/group/upsert', { ...grp, strategy: sel.value })) return;
        toast(`路由组「${grp.name}」已切换为 ${sel.value} 策略`, 'ok');
        state.magpie = { ...state.magpie, ...await apiGet('/api/magpie/state').catch(() => null) };
        renderCurrentTab();
      };
    });
    $$('[data-mp-del-group]').forEach((b) => {
      b.onclick = async () => {
        const r = await confirmedPost('/api/magpie/group/delete', { id: b.dataset.mpDelGroup });
        if (!r) return;
        toast(r.removed ? '已删除路由组' : '该路由组已不存在');
        state.magpie = { ...state.magpie, ...await apiGet('/api/magpie/state').catch(() => null) };
        renderCurrentTab();
      };
    });
    if ($('#btn-mp-add-group')) {
      $('#btn-mp-add-group').onclick = async () => {
        const name = window.prompt('输入新路由组名称（如：夜盘因子专用组）：');
        if (!name || !name.trim()) return;
        const membersStr = window.prompt('输入成员供应商标识（逗号分隔，如 fandai,deepseek,kimi）：', 'fandai,deepseek,kimi');
        if (membersStr === null) return;
        const members = (membersStr || '').split(',').map((s) => s.trim()).filter(Boolean);
        if (!await confirmedPost('/api/magpie/group/upsert', { name: name.trim(), strategy: 'smart', members, note: '自定义路由组' })) return;
        toast(`已创建路由组「${name.trim()}」`, 'ok');
        state.magpie = { ...state.magpie, ...await apiGet('/api/magpie/state').catch(() => null) };
        renderCurrentTab();
      };
    }
    async function saveMagpieSettings(updates, message, select) {
      const r = select ? await postSelection(select, '/api/magpie/settings', updates)
        : await confirmedPost('/api/magpie/settings', updates);
      if (!r) return;
      state.magpie = { ...state.magpie, config: r.config };
      if (message) toast(message);
      renderCurrentTab();
    }
    if ($('#sw-mp-mask-enabled')) {
      $('#sw-mp-mask-enabled').onclick = async () => {
        const cur = Boolean(state.magpie?.config?.privacy_masking?.enabled);
        await saveMagpieSettings({ privacy_masking: { enabled: !cur } }, !cur ? '已开启本机隐私脱敏' : '已关闭本机隐私脱敏');
      };
    }
    $$('[data-mp-pm-toggle]').forEach((b) => {
      b.onclick = async () => {
        const k = b.dataset.mpPmToggle;
        const cur = state.magpie?.config?.privacy_masking?.[k] !== false;
        await saveMagpieSettings({ privacy_masking: { [k]: !cur } });
      };
    });
    if ($('#sel-mp-mask-mode')) {
      $('#sel-mp-mask-mode').onchange = async (e) => {
        await saveMagpieSettings({ privacy_masking: { mode: e.target.value } }, '脱敏策略已更新', e.target);
      };
    }
    if ($('#btn-mp-mask-test')) {
      $('#btn-mp-mask-test').onclick = async () => {
        const txt = $('#inp-mp-mask-sample')?.value || '';
        const r = await confirmedPost('/api/magpie/mask-test', { text: txt, record: false });
        if (!r) return;
        state.maskPreview = r;
        toast(`试测完成：识别并替换 ${r.count || 0} 处敏感值`, 'ok');
        renderCurrentTab();
      };
    }
    if ($('#sw-mp-stall')) {
      $('#sw-mp-stall').onclick = async () => {
        const cur = state.magpie?.config?.stall_guard?.enabled !== false;
        await saveMagpieSettings({ stall_guard: { enabled: !cur } }, !cur ? '已开启流式防卡死' : '已关闭流式防卡死');
      };
    }
    if ($('#inp-mp-stall-idle')) {
      $('#inp-mp-stall-idle').onchange = async (e) => {
        const sec = Math.max(10, Math.min(300, Number(e.target.value || 30)));
        await saveMagpieSettings({ stall_guard: { stream_idle_timeout_s: sec } }, `流空闲防卡死超时已设为 ${sec} 秒`);
      };
    }
    if ($('#sw-mp-cache-aff')) {
      $('#sw-mp-cache-aff').onclick = async () => {
        const cur = state.magpie?.config?.cache_affinity?.enabled !== false;
        await saveMagpieSettings({ cache_affinity: { enabled: !cur } }, !cur ? '已开启提示词缓存粘性' : '已关闭提示词缓存粘性');
      };
    }
  }

  let pickerReturnFocus = null;

  function closeMagpiePicker(restoreFocus = false) {
    const modal = $('#mp-picker-modal');
    const wasOpen = Boolean(modal && !modal.classList.contains('hidden'));
    if (modal) modal.classList.add('hidden');
    const target = pickerReturnFocus;
    pickerReturnFocus = null;
    if (restoreFocus && wasOpen && target && typeof target.focus === 'function') {
      try { target.focus(); } catch {}
    }
  }

  function openMagpiePicker(appType) {
    state.pickerCtx = { appType, vendor: 'all', search: '' };
    const modal = $('#mp-picker-modal');
    if (!modal) return;
    if (modal.classList.contains('hidden')) pickerReturnFocus = document.activeElement || null;
    modal.classList.remove('hidden');
    const inp = $('#mp-picker-input');
    if (inp) {
      inp.value = '';
      inp.oninput = () => {
        state.pickerCtx.search = inp.value;
        renderMagpiePicker();
      };
      setTimeout(() => inp.focus(), 30);
    }
    modal.onclick = (e) => {
      if (e.target === modal) closeMagpiePicker(true);
    };
    renderMagpiePicker();
  }

  function renderMagpiePicker() {
    if (!state.pickerCtx || !state.magpie) return;
    const picker = state.pickerCtx;
    const { appType, vendor, search } = picker;
    const allProvs = (state.magpie.providers || []).filter((p) => p.app_type === appType);
    const groups = (state.magpie?.config?.routing_groups || []).filter(g => g.enabled !== false);
    const vBucket = (p) => {
      const s = `${p.id} ${p.name} ${p.base_host || ''}`.toLowerCase();
      if (s.includes('gemini') || s.includes('fandai') || s.includes('azure')) return 'Gemini';
      if (s.includes('deepseek')) return 'DeepSeek';
      if (s.includes('kimi') || s.includes('moonshot')) return 'Kimi';
      if (s.includes('zhipu') || s.includes('glm') || s.includes('bigmodel')) return 'GLM';
      if (s.includes('qwen') || s.includes('bailian') || s.includes('aliyun')) return 'Qwen';
      if (s.includes('minimax')) return 'MiniMax';
      if (s.includes('mimo') || s.includes('xiaomi')) return 'MiMo';
      if (s.includes('openai') || s.includes('chatgpt') || s.includes('codex')) return 'OpenAI';
      if (s.includes('claude') || s.includes('anthropic')) return 'Claude';
      return '其他';
    };
    const railVendors = [
      { id: 'all', label: '全部' },
      ...Array.from(new Set(allProvs.map(vBucket))).map((v) => ({ id: v, label: v.slice(0, 2) })),
    ];
    const rail = $('#mp-picker-rail');
    if (rail) {
      rail.innerHTML = railVendors.map((rv) => `
        <button type="button" class="mp-rail-btn ${vendor === rv.id ? 'active' : ''}" data-rail="${esc(rv.id)}" title="${esc(rv.id === 'all' ? '全部厂商' : rv.id)}">${esc(rv.label)}</button>
      `).join('');
      rail.querySelectorAll('[data-rail]').forEach((b) => {
        b.onclick = () => {
          state.pickerCtx.vendor = b.dataset.rail;
          renderMagpiePicker();
        };
      });
    }
    const kw = (search || '').trim().toLowerCase();
    const matched = allProvs.filter((p) => {
      if (vendor !== 'all' && vBucket(p) !== vendor) return false;
      return !kw || `${p.name} ${p.id} ${p.base_host || ''} ${p.website_url || ''}`.toLowerCase().includes(kw);
    });
    const listEl = $('#mp-picker-list');
    if (!listEl) return;
    const switching = picker.busy === true;
    let html = `<div class="mp-picker-group-hd" role="status">${switching
      ? '正在切换，等待网关回执…' : `${esc(appType)} 可选供应商（${matched.length}）`}</div>`;
    html += matched.map((p) => `
      <button type="button" class="mp-picker-opt ${p.is_current ? 'selected' : ''}" data-pick-prov="${esc(p.id)}" ${switching ? 'disabled' : ''}>
        <div style="min-width:0">
          <div style="font-weight:600;font-size:13px">${esc(p.name)} <span class="muted-sm mono" style="font-weight:400">${esc(vBucket(p))}</span></div>
          <div class="muted-sm mono" style="font-size:11px;overflow:hidden;text-overflow:ellipsis">${esc(p.base_host || p.website_url || p.id)}</div>
        </div>
        ${p.is_current ? '<span class="chip success">使用中 ✓</span>' : '<span class="muted-sm">切换</span>'}
      </button>
    `).join('');
    if (groups.length && vendor === 'all') {
      html += `<div class="mp-picker-group-hd">智能路由组（切换至聚合多通道）</div>`;
      html += groups.map((g) => `
        <button type="button" class="mp-picker-opt" data-pick-group="${esc(g.id)}" ${switching ? 'disabled' : ''}>
          <div>
            <div style="font-weight:600;font-size:13px">${esc(g.name)} <span class="mono muted-sm">${esc(g.id)}</span></div>
            <div class="muted-sm" style="font-size:11px">策略：${esc(g.strategy)} · 成员：${esc((g.members || []).join(' → '))}</div>
          </div>
          <span class="chip route">启用聚合</span>
        </button>
      `).join('');
    }
    listEl.innerHTML = html;
    async function applyPick(url, body, success) {
      if (picker.busy) return;
      picker.busy = true;
      try {
        renderMagpiePicker();
        if (!await confirmedPost(url, body)) return;
        if (state.pickerCtx === picker) $('#mp-picker-modal').classList.add('hidden');
        toast(success);
        await Promise.all([loadTabData('gw-providers'), loadOverview()]);
        renderCurrentTab();
      } catch {
        toast('供应商状态刷新失败', 'err');
      } finally {
        picker.busy = false;
        if (state.pickerCtx === picker && !$('#mp-picker-modal')?.classList.contains('hidden')) {
          renderMagpiePicker();
        }
      }
    }
    listEl.querySelectorAll('[data-pick-prov]').forEach((b) => {
      b.onclick = () => applyPick('/api/magpie/switch-provider', { app_type: appType, provider_id: b.dataset.pickProv }, `已切换 ${appType} 供应商`);
    });
    listEl.querySelectorAll('[data-pick-group]').forEach((b) => {
      b.onclick = () => {
        const group = groups.find(g => g.id === b.dataset.pickGroup);
        if (!group?.members?.length) return toast('该路由组没有可用成员', 'err');
        return applyPick('/api/magpie/set-mode', { app_type: appType, effective_mode: 'stack', stack_members: group.members },
          `已为 ${appType} 启用「${group.name}」的聚合成员`);
      };
    });
  }

  function refreshOverviewAlertSlot() {
    if (state.tab !== 'overview') return;
    const slot = $('#overview-alert-slot');
    if (!slot) return;
    const template = document.createElement('template');
    template.innerHTML = renderOverview();
    const updated = template.content.querySelector('#overview-alert-slot');
    if (!updated || slot.innerHTML === updated.innerHTML) return;
    slot.innerHTML = updated.innerHTML;
    bindOverviewAlerts();
    slot.querySelectorAll('[data-jump-tab]').forEach((el) => {
      el.onclick = () => switchTab(el.dataset.jumpTab);
    });
    window.lucide?.createIcons?.();
  }

  let overviewFlow = null;
  let overviewGraph = null;
  let flowShape = '';

  function patchFlow(patches, edges = []) {
    overviewGraph?.updateNodes(patches, edges);
    overviewFlow?.updateNodes(patches, edges);
  }

  function transcriptionNodePatch(overview) {
    const mini = overview?.mini;
    const result = mini?.transcription_progress;
    const base = { id: 'pipe-bilinote', state: 'info', statusText: '待核验', sub: '任务进度与模型待观测',
      detail: '仅展示 Mac mini 原生转写脚本提供的回执；其他转写链路及模型仍需核验' };
    if (mini?.online !== true) return { ...base, statusText: 'Mini 不可达', sub: '任务状态未知' };
    if (result?.source === 'unreadable') return { ...base, state: 'warn', statusText: '读取失败', sub: '转写回执暂不可读' };
    if (result?.source !== 'ok' || !Array.isArray(result.tasks) || !result.tasks.length) return base;
    const tasks = result.tasks;
    const count = (status) => tasks.filter(t => t?.status === status).length;
    const running = count('running'), failed = count('failed'), unknown = count('unknown'), completed = count('completed');
    const summary = [`处理中 ${running}`, `完成 ${completed}`, `失败 ${failed}`, `未知 ${unknown}`].join(' · ');
    if (running) return { ...base, state: 'live', statusText: `处理中 ${running}`, sub: summary };
    if (unknown) return { ...base, state: 'warn', statusText: '结果未知', sub: summary };
    if (failed) return { ...base, state: 'warn', statusText: `失败 ${failed}`, sub: summary };
    return { ...base, state: 'ok', statusText: '有完成回执', sub: summary };
  }

  function updateOverviewFlow(d) {
    if (state.tab !== 'overview' || !overviewFlow || !d) return;
    const patches = [];
    const metric = (value) => Number.isFinite(value) ? `${value}%` : '--';
    if (Number.isFinite(d.book_cpu)) {
      const battery = state.sysDeep?.hardware?.battery?.pct;
      const mem = Number.isFinite(d.book_mem) ? ` · 内存 ${metric(d.book_mem)}` : '';
      const temp = Number.isFinite(d.book_temp) ? ` · ${d.book_temp}°C` : '';
      patches.push({ id: 'hw-book', sub: `独立出网 · 电${Number.isFinite(battery) ? battery : '--'}% · CPU ${metric(d.book_cpu)}${mem}${temp}` });
    }
    if (typeof d.mini_online === 'boolean') {
      const online = d.mini_online;
      const hw = state.overview?.mini?.hardware || {};
      const temp = Number.isFinite(hw.temperature_c) ? ` · ${hw.temperature_c}°C` : '';
      patches.push({ id: 'hw-mini', state: online ? 'ok' : 'err', statusText: online ? '在线' : '不可达',
        sub: online ? `独立出网 · CPU ${metric(hw.cpu_pct)} · 内存 ${metric(hw.memory_pct)}${temp}` : '设备不可达 · 等待恢复' });
      const connections = state.monitorHealth?.links;
      const hasLinks = connections?.thunderbolt != null || connections?.tailscale != null;
      if (!online || !hasLinks) patches.push({ id: 'net-ts', state: online ? 'ok' : 'warn', statusText: online ? '跨机可用' : 'Mini 不可达' });
      patches.push(transcriptionNodePatch(state.overview));
      patchFlow(patches, [
        { from: 'hw-mini', to: 'net-sr', state: online ? 'ok' : 'err' },
        ...(!online || !hasLinks ? [{ from: 'hw-mini', to: 'net-ts', state: online ? 'ok' : 'err' }] : []),
      ]);
    } else if (patches.length) patchFlow(patches);
  }

  function normalizeConnectivityState(value, fallback = 'off') {
    if (value === true) return 'ok';
    if (value === false) return 'off';
    const state = String(value || '').trim().toLowerCase();
    if (!state) return fallback;
    if (['live', 'running', 'active', 'processing', 'in_progress'].includes(state)) return 'live';
    if (['ok', 'available', 'connected', 'healthy', 'success', 'ready', 'completed', 'logged_in', 'online'].includes(state)) return 'ok';
    if (['warn', 'warning', 'degraded', 'stale', 'partial', 'limited', 'rate_limited', 'unknown'].includes(state)) return 'warn';
    if (['err', 'error', 'failed', 'failure', 'offline', 'missing', 'unavailable', 'disconnected', 'unreadable', 'blocked'].includes(state)) return 'err';
    if (['off', 'disabled', 'paused', 'idle', 'not_configured', 'not_running', 'pending'].includes(state)) return 'off';
    return fallback;
  }

  function automationTaskState(task, fallback = 'off') {
    if (!task) return fallback;
    if (task.ok === true) return 'ok';
    return normalizeConnectivityState(task.status, fallback);
  }

  function connectivityItem({
    id,
    label,
    state,
    statusText,
    detail,
    edgeFrom = '',
    edgeTo = '',
    tab = '',
    meta = '',
    latencyMs = null,
    observedAt = '',
  }) {
    return {
      id,
      label,
      state: normalizeConnectivityState(state),
      statusText,
      detail,
      edgeFrom,
      edgeTo,
      tab,
      meta,
      latencyMs,
      observedAt,
    };
  }

  function buildAiRouteState(magpie) {
    const trace = magpie?.trace || {};
    const activity = currentRouteActivity(magpie);
    const liveRows = activity?.routes || [];
    const taskRows = freshAiActivity(magpie)?.client_tasks;
    const clientTasks = new Map((Array.isArray(taskRows) ? taskRows : []).map(row => [row.app_type, row]));
    const waitingRows = freshAiActivity(magpie)?.client_waiting;
    const waitingTasks = new Map((Array.isArray(waitingRows) ? waitingRows : []).map(row => [row.app_type, row]));
    const connectivityRows = window.FleetVisualHub?.gatewayProviderEvidence?.(trace, activity) || [];
    const connectionByProvider = new Map(connectivityRows.map((row) => [row?.provider_id, row]));
    const clientDefinitions = [
      { id: 'ai-client-codex', appType: 'codex', label: 'Codex', icon: '/assets/icons/codex.png', appName: 'ChatGPT' },
      { id: 'ai-client-claude', appType: 'claude', label: 'Claude', icon: '/assets/icons/claude.png', appName: 'Claude' },
      { id: 'ai-client-hermes', appType: 'hermes', label: 'Hermes', icon: '/assets/icons/hermes.png', appName: 'Hermes' },
      { id: 'ai-client-workbuddy', appType: 'workbuddy', label: 'WorkBuddy', icon: '/assets/icons/workbuddy.png', appName: 'WorkBuddy' },
      { id: 'ai-client-cursor', appType: 'cursor', label: 'Cursor', icon: '/assets/icons/cursor.png', appName: 'Cursor' },
      { id: 'ai-client-gemini', appType: 'gemini', label: 'Gemini CLI', icon: '/assets/icons/gemini.png', appName: 'Gemini' },
    ];
    const otherClients = { opencode: 'OpenCode', codebuddy: 'CodeBuddy', openclaw: 'OpenClaw',
      trae: 'TRAE', grok: 'Grok', copilot: 'Copilot', pi: 'Pi' };
    for (const [appType, label] of Object.entries(otherClients)) {
      clientDefinitions.push({ id: 'ai-client-' + appType, appType, label, appName: label });
    }
    const definitions = [
      { id: 'route-qinglan', label: '青岚网关', providerId: 'qinglan', icon: '/assets/icons/magpie.png', detail: '青岚主线路' },
      { id: 'route-fandai', label: '反代 Gemini', providerId: 'fandai-gemini', icon: '/assets/icons/gemini.png', detail: '反代 Gemini 线路' },
      { id: 'route-chatgpt', label: 'ChatGPT', providerId: 'codex', icon: '/assets/icons/codex.png', detail: 'ChatGPT 本机 OAuth 线路' },
    ];
    const liveTotal = liveRows.reduce((sum, row) => sum + Math.max(0, Number(row?.count) || 0), 0);
    const clients = clientDefinitions.map((def) => {
      const active = liveRows.filter((row) => String(row?.app_type || '').toLowerCase() === def.appType);
      const count = active.reduce((sum, row) => sum + Math.max(0, Number(row?.count) || 0), 0);
      const task = clientTasks.get(def.appType);
      const taskCount = Number(task?.count) || 0;
      const waiting = waitingTasks.get(def.appType);
      const waitingCount = Number(waiting?.count) || 0;
      const taskHosts = [(task?.hosts?.book || waiting?.hosts?.book) && 'MacBook',
        (task?.hosts?.mini || waiting?.hosts?.mini) && 'Mac mini'].filter(Boolean).join(' / ');
      const running = count > 0 || taskCount > 0;
      const hidden = !running && !waitingCount &&
        (liveTotal > 0 || clientTasks.size > 0 || waitingTasks.size > 0 || def.appType !== 'codex');
      const taskLabel = [taskCount && `任务运行中 ×${taskCount}`, waitingCount && `等待审批 ×${waitingCount}`]
        .filter(Boolean).join(' · ');
      return {
        ...def,
        count,
        hidden,
        state: running ? 'live' : waitingCount ? 'warn' : 'off',
        statusText: count > 0 ? `调用中 ×${count}` : taskLabel || '待命',
        sub: count > 0 ? taskLabel || `${count} 路在途请求` : taskLabel ? `${taskHosts} · 应用回报` : '当前空闲',
        detail: count > 0
          ? `${def.label} 正在经 Magpie 发起 ${count} 路在途请求`
          : taskLabel ? `${taskHosts} · ${def.label} · ${taskLabel} · 未观测到网关请求`
            : `${def.label} 当前无在途请求（调用时自动亮起对应客户端）`,
        tab: 'gw-providers',
      };
    });
    const routes = definitions.map((def) => {
      const active = liveRows.filter((row) => row?.provider_id === def.providerId);
      const count = active.reduce((sum, row) => sum + Math.max(0, Number(row?.count) || 0), 0);
      const activeModels = [...new Set(active.map((row) => row?.model).filter(Boolean))];
      const model = activeModels.join(' / ');
      const observed = connectionByProvider.get(def.providerId);
      const state = count > 0 ? 'live' : ['ok', 'warn', 'err'].includes(observed?.state) ? observed.state : 'off';
      const hidden = liveTotal > 0 ? (count === 0 && !['err', 'warn'].includes(state)) : false;
      return {
        ...def,
        model,
        count,
        hidden,
        routeGlyph: true,
        state,
        statusText: count > 0 ? `调用中 ×${count}` : observed?.label || '待验证',
        sub: count > 0 ? `${model} · ${count} 路并发` : observed?.detail || '暂无回执',
        detail: `${def.detail} · ${count > 0 ? `正在调用 ${model}（${count} 路）` : observed?.detail || '尚无请求回执'}`,
        tab: 'gw-providers',
      };
    });
    const healthItems = routes.map((route) => {
      const observed = connectionByProvider.get(route.providerId);
      return {
        id: `health-${route.providerId}`,
        label: route.label,
        state: route.count > 0 ? 'live' : ['ok', 'warn', 'err'].includes(observed?.state) ? observed.state : 'off',
        statusText: route.count > 0
          ? `调用中 ${route.count} 路`
          : observed?.label || '待验证',
        detail: observed
          ? `${route.detail} · ${clockLabel(observed.observed_at)}`
          : route.detail,
        tab: 'gw-providers',
        observedAt: observed?.observed_at || '',
      };
    });
    const taskTotal = [...clientTasks.values()].reduce((sum, row) => sum + (Number(row.count) || 0), 0);
    const waitingTotal = [...waitingTasks.values()].reduce((sum, row) => sum + (Number(row.count) || 0), 0);
    const taskSummary = [taskTotal && `${taskTotal} 项任务运行中`, waitingTotal && `${waitingTotal} 项待审批`]
      .filter(Boolean).join(' · ');
    return {
      clients,
      routes,
      healthItems,
      liveTotal,
      liveLabel: [liveTotal && `实时 ${liveTotal} 路在途`, taskSummary, !activity && '网关状态待核验']
        .filter(Boolean).join(' · ') || '暂无活动回报',
    };
  }

  function updateAiRouteActivity(magpie = state.magpie) {
    if (state.tab !== 'overview' || !overviewFlow) return;
    const ai = buildAiRouteState(magpie);
    const patches = [
      ...ai.clients.map((client) => ({
        id: client.id,
        hidden: client.hidden,
        state: client.state,
        statusText: client.statusText,
        sub: client.sub,
        detail: client.detail,
      })),
      ...ai.routes.map((route) => ({
        id: route.id,
        hidden: route.hidden,
        state: route.state,
        statusText: route.statusText,
        sub: route.sub,
        detail: route.detail,
      })),
    ];
    const edgePatches = ai.routes.map((route) => ({
      from: 'gw-ccs',
      to: route.id,
      state: route.count > 0 ? 'live' : route.state,
    }));
    ai.clients.forEach((client) => {
      edgePatches.push({
        from: client.id,
        to: 'gw-ccs',
        state: client.count > 0 ? 'live' : 'off',
        label: '',
      });
    });
    patchFlow(patches, edgePatches);
    overviewFlow.updateHealth('lane-ai', ai.healthItems);
    const laneStat = $('[data-lane-band="lane-ai"] .e2e-lane-head .e2e-st-pill');
    if (laneStat) {
      const reqs = magpie?.trace?.summary?.requests_today;
      const todayKey = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
      const todayRollup = (magpie?.daily_rollups || []).find((row) => row?.date === todayKey) || {};
      const tokens = Number(todayRollup.input_tokens || 0) + Number(todayRollup.output_tokens || 0);
      laneStat.textContent = `今天 ${fmtNum(reqs || 0)} 次调用 · ${fmtCompact(tokens)} token · ${ai.liveLabel}`;
    }
  }

  function disposeFlow() {
    overviewGraph?.destroy();
    overviewGraph = null;
    window.FleetParticleFlow.disposeAll();
    overviewFlow = null;
    flowShape = '';
  }

  function mountTabParticleFlows(refresh = false) {
    if (!window.FleetParticleFlow) return;
    if (!refresh) disposeFlow();
    const ov = state.overview || {};

    if (state.tab === 'overview' && $('#pf-overview')) {
      const bHw = ov.book?.hardware || {};
      const mHw = ov.mini?.hardware || {};
      const autoSum = ov.automations_summary || {};
      const alerts = ov.alerts || [];
      const wf = ov.weflow || ov.mini?.weflow || {};
      const hub = ov.mini?.stock?.realtime_hub || {};
      const swarm = ov.mini?.factor_swarm || {};
      const feishuMissing = alerts.some((a) => /飞书|Secret/i.test(`${a.title} ${a.detail}`));
      const stockLag = alerts.some((a) => /滞后|日线/.test(`${a.title} ${a.detail}`));
      const sd = state.sysDeep || {};
      const sdHw = sd.hardware || {};
      const sdBatt = sdHw.battery || {};
      const sdSwap = sdHw.swap || {};
      const sdApps = sd.apps_live || [];
      const sdInfra = sd.local_infra || [];
      const sdBt = (sd.peripherals && sd.peripherals.bluetooth) || [];
      const firstBt = sdBt[0] || null;
      const sdWs = sd.workspace || {};
      const automationTasks = state.automations?.tasks || [];
      const automationTask = (predicate, fallback = null) =>
        automationTasks.find(predicate) || fallback;
      const taskById = id => automationTask(task => task?.id === id);
      const taskByName = name => automationTask(task => String(task?.name || '').includes(name));
      const isAppOn = (id, fallback = false) => {
        const hit = sdApps.find((a) => a.id === id);
        if (hit) return Boolean(hit.running);
        const agHit = ((state.agents && state.agents.agents) || []).find((a) => a.id === id);
        return agHit ? Boolean(agHit.running_on_book) : fallback;
      };
      const isInfraUp = (id) => Boolean((sdInfra.find((s) => s.id === id) || {}).up);
      const browserOnCount = ['chrome', 'safari', 'ego'].filter((k) => isAppOn(k)).length;
      const pgUp = isInfraUp('postgres');
      const rdUp = isInfraUp('redis');
      const quantUiUp = isInfraUp('quant-ui');
      const ccsProvs = (state.magpie && state.magpie.providers) || [];
      const geminiProbe = ccsProvs.find((p) => p.app_type === 'gemini' && p.id === 'fandai')?.generation_check;
      const geminiResults = geminiProbe?.results || [];
      const geminiOk = geminiResults.filter((r) => r.generated).length;
      const geminiState = !geminiResults.length ? 'off' : geminiOk === geminiResults.length ? 'live' : geminiOk ? 'warn' : 'err';
      const miniOnline = ov.mini?.online === true;
      const cTr = ov.traffic?.combined || {};
      const allAlertCnt = alerts.length + ((sd.warnings || []).length);

      const dirty = sdWs.dirty_git_repos || {};
      const mailOk = Boolean(sdWs.mail_otp_ready);
      const bwOk = Boolean(sdWs.bitwarden_installed);
      const weflow = state.automations?.weflow || wf || {};
      const weflowChecks = [
        weflow.book_web_ok,
        weflow.db_tunnel_ok,
        weflow.wechat_running,
        weflow.wechat_logged_in,
        weflow.accessibility_ready,
      ].filter(value => typeof value === 'boolean');
      const weflowOkCount = weflowChecks.filter(Boolean).length;
      const weflowState = weflow.ok === true && (weflowChecks.length === 0 || weflowOkCount === weflowChecks.length)
        ? 'ok'
        : weflow.ok == null && !weflowChecks.length ? 'off'
        : (weflowOkCount > 0 || weflow.ok === true) ? 'warn' : 'err';
      const mediaTask = taskById('evt_media_collect');
      const quarkTask = taskByName('夸克');
      const youtubeTask = taskByName('常士杉');
      const xTask = taskByName('X动态');
      const dingTask = taskById('evt_dingtalk_filter');
      const captureTask = taskById('evt_feishu_hub');
      const quarkState = automationTaskState(quarkTask);
      const youtubeState = automationTaskState(youtubeTask);
      const dingState = automationTaskState(dingTask);
      const captureState = automationTaskState(captureTask);
      const xTaskState = automationTaskState(xTask);
      const xState = xTaskState === 'ok' && isAppOn('grokbot')
        ? 'ok'
        : xTaskState === 'err' ? 'err' : xTaskState === 'off' ? 'off' : 'warn';
      const monitorLinks = state.monitorHealth?.links || {};
      const monitorDevices = state.monitorHealth?.devices || {};
      const linkState = key => {
        const link = monitorLinks[key];
        if (!link) return 'off';
        if (link.ok === true) return 'ok';
        if (link.last_success_at || Number(link.consecutive_failures || 0) > 0) return 'warn';
        return 'err';
      };
      const linkMeta = key => {
        const link = monitorLinks[key] || {};
        const latency = Number.isFinite(Number(link.latency_ms)) && link.latency_ms != null
          ? `${Number(link.latency_ms)}ms`
          : '';
        const when = link.checked_at ? clockLabel(link.checked_at) : '';
        return [latency, when].filter(Boolean).join(' · ');
      };
      const linkStatus = key => linkState(key) === 'ok'
        ? '可联通'
        : linkState(key) === 'warn' ? '本次失败' : linkState(key) === 'err' ? '阻断' : '未返回探针';
      const msLinks = [linkState('thunderbolt'), linkState('tailscale')].filter(state => state !== 'off');
      const connected = msLinks.filter(s => s === 'ok').length;
      const networkState = !msLinks.length ? 'off' : connected === 2 ? 'ok'
        : !connected && msLinks.length === 2 ? 'err' : 'warn';
      const networkStatus = networkState === 'ok' ? '双线可用' : networkState === 'off' ? '待核验'
        : networkState === 'err' ? '双线失败' : connected ? '单线可用' : '单线失败';
      const bookProbe = monitorDevices.book || {};
      const miniProbeState = ov.mini?.online === false ? 'err' : monitorDevices.mini?.stale ? 'warn'
        : monitorDevices.mini?.time || miniOnline ? 'ok' : 'off';
      const proxyState = isInfraUp('shadowrocket-1082') ? 'ok' : 'off';
      const feishuState = feishuMissing ? 'err' : captureState;
      const obsidianState = Number(sdWs.obsidian_notes || 0) > 0 ? 'ok' : 'off';
      const feedbackState = Number(state.interflow?.stats?.total || 0) > 0 ? 'live' : 'off';
      const autoAbnormal = Number(autoSum.abnormal_count || 0);
      const amv = hub.amv_minutes || {};
      const amvState = Number(amv.rows || 0) > 0 ? 'ok' : 'off';
      const postcloseDate = hub.feed?.last_postclose_reconcile_date || '';
      const stockDbState = stockLag ? 'warn' : postcloseDate ? 'ok' : 'off';
      const quoteState = hub.status === 'available' ? 'ok' : hub.status ? 'warn' : 'off';
      const factorModels = Object.values(swarm.by_model || {});
      const factorErrors = factorModels.reduce((sum, row) => sum + Number(row?.errors || 0), 0);
      const factorPass = Number(swarm.totals?.pass || 0);
      const factorState = swarm.ok === false
        ? 'err'
        : swarm.running ? 'live' : factorErrors > 0 ? 'warn' : factorModels.length ? 'ok' : 'off';
      const transcriptionNode = transcriptionNodePatch(ov);
      const transcriptionVerified = ov.mini?.transcription_progress?.source === 'ok'
        && Array.isArray(ov.mini?.transcription_progress?.tasks)
        && ov.mini.transcription_progress.tasks.length > 0;

      const todayRequests = state.magpie?.trace?.summary?.requests_today;
      const ovGw = ov.gateway || ov.ccswitch || {};
      const todayRequestsResolved = Number.isFinite(Number(todayRequests)) && Number(todayRequests) > 0
        ? Number(todayRequests)
        : (Number.isFinite(Number(ovGw.today_requests)) ? Number(ovGw.today_requests) : (Number.isFinite(Number(todayRequests)) ? Number(todayRequests) : 0));
      const magpieSample = window.FleetV2Routes?.workbenchRows(state.workbenches, state.workbenchReadFailed)
        .find(row => row.id === 'magpie');
      const magpieOnline = isInfraUp('magpie-gw') || ovGw.ok === true ||
        (ovGw.ok == null && !sdInfra.some(item => item.id === 'magpie-gw') && magpieSample?.status === 'running');
      const todayKey = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
      const todayRollup = (state.magpie?.daily_rollups || []).find((row) => row?.date === todayKey) || {};
      const todayTokens = (Number(todayRollup.input_tokens || 0) + Number(todayRollup.output_tokens || 0)) || Number(ovGw.today_tokens || 0);
      const aiRouteState = buildAiRouteState(state.magpie);
      const activeRouteNodes = aiRouteState.routes;
      const routeEdgeState = Object.fromEntries(activeRouteNodes.map((node) => [node.id, node.state]));
      const messageHealthItems = [
        connectivityItem({
          id: 'health-weflow',
          label: 'WeFlow 微信双向',
          state: weflowState,
          statusText: weflowState === 'ok' ? '双向已接通' : weflowState === 'warn' ? '部分异常' : weflowState === 'off' ? '待核验' : '未接通',
          detail: `网页、数据库隧道、微信运行、登录和无障碍共 ${weflowOkCount}/${weflowChecks.length || 5} 项通过`,
          edgeFrom: 'in-wechat',
          edgeTo: 'sw-hermes',
          tab: 'automations',
          meta: `${weflowOkCount}/${weflowChecks.length || 5} 项`,
        }),
        connectivityItem({
          id: 'health-mail-otp',
          label: '邮箱验证码触发',
          state: mailOk ? 'ok' : 'off',
          statusText: mailOk ? '读取就绪' : '未验证',
          detail: mailOk ? '本机邮箱事件与验证码读取入口已就绪' : '没有返回邮箱验证码读取就绪证据',
          edgeFrom: 'in-mail',
          edgeTo: 'sw-hermes',
          tab: 'automations',
        }),
        connectivityItem({
          id: 'health-dingtalk',
          label: '钉钉事件入口',
          state: dingState,
          statusText: dingState === 'ok' ? '事件已登记' : dingState === 'warn' ? '需检查' : '未验证',
          detail: dingTask ? `任务「${dingTask.name}」状态 ${dingTask.status}，留学大群过滤规则保留` : '没有找到钉钉事件任务',
          edgeFrom: 'in-dingtalk',
          edgeTo: 'sw-hermes',
          tab: 'automations',
          meta: dingTask?.status || '',
        }),
        connectivityItem({
          id: 'health-bilibili',
          label: 'B站公开收藏',
          state: 'off',
          statusText: '未独立验证',
          detail: mediaTask ? `联合媒体任务「${mediaTask.name}」状态 ${mediaTask.status}，但没有 B站接口级回执` : '没有返回 B站独立探针',
          edgeFrom: 'in-bili',
          edgeTo: 'pipe-bilinote',
          tab: 'automations',
        }),
        connectivityItem({
          id: 'health-xhs',
          label: '小红书防风控',
          state: 'off',
          statusText: '未独立验证',
          detail: mediaTask ? `联合媒体任务状态 ${mediaTask.status}，但没有小红书平台级回执` : '没有返回小红书独立探针',
          edgeFrom: 'in-xhs',
          edgeTo: 'pipe-bilinote',
          tab: 'automations',
        }),
        connectivityItem({
          id: 'health-douyin',
          label: '抖音抓取转写',
          state: 'off',
          statusText: '未独立验证',
          detail: mediaTask ? `联合媒体任务状态 ${mediaTask.status}，但没有抖音接口级回执` : '没有返回抖音独立探针',
          edgeFrom: 'in-douyin',
          edgeTo: 'pipe-bilinote',
          tab: 'automations',
        }),
        connectivityItem({
          id: 'health-quark',
          label: '夸克课程补齐',
          state: quarkState,
          statusText: quarkState === 'ok' ? '任务正常' : quarkState === 'warn' ? '任务降级' : '未验证',
          detail: quarkTask ? `${quarkTask.name} · ${quarkTask.status || '状态未知'} · 下次 ${quarkTask.next_run || '--'}` : '没有找到夸克课程任务',
          edgeFrom: 'in-quark',
          edgeTo: 'pipe-bilinote',
          tab: 'automations',
          meta: quarkTask?.status || '',
        }),
        connectivityItem({
          id: 'health-youtube',
          label: 'YouTube 直播追踪',
          state: youtubeState,
          statusText: youtubeState === 'ok' ? '任务正常' : youtubeState === 'warn' ? '任务降级' : '未验证',
          detail: youtubeTask ? `${youtubeTask.name} · ${youtubeTask.status || '状态未知'} · 下次 ${youtubeTask.next_run || '--'}` : '没有找到常士杉直播追踪任务',
          edgeFrom: 'in-youtube',
          edgeTo: 'pipe-bilinote',
          tab: 'automations',
          meta: youtubeTask?.status || '',
        }),
        connectivityItem({
          id: 'health-x-monitor',
          label: 'X 监控',
          state: xState,
          statusText: xState === 'ok' ? '任务与 App 均在' : xState === 'warn' ? '任务在、App 待确认' : '未验证',
          detail: `${xTask ? `${xTask.name} · ${xTask.status}` : '没有 X 任务'} · Grok Bot ${isAppOn('grokbot') ? '运行中' : '未运行'}`,
          edgeFrom: 'in-x',
          edgeTo: 'sw-grok',
          tab: 'automations',
          meta: xTask?.status || '',
        }),
        connectivityItem({
          id: 'health-obsidian',
          label: 'Obsidian 归档',
          state: obsidianState,
          statusText: `${fmtNum(sdWs.obsidian_notes || 0)} 篇`,
          detail: `24 小时新增或修改 ${fmtNum(sdWs.obsidian_recent_24h || 0)} 篇 · ${sdWs.obsidian_vault || '主知识库'}`,
          edgeFrom: 'pipe-bilinote',
          edgeTo: 'out-obsidian',
          tab: 'agents',
          meta: `24h +${fmtNum(sdWs.obsidian_recent_24h || 0)}`,
        }),
        connectivityItem({
          id: 'health-feishu',
          label: '飞书事件与汇报',
          state: feishuState,
          statusText: feishuState === 'ok' ? '事件已登记' : feishuState === 'warn' ? '需检查' : '阻断',
          detail: feishuMissing ? '检测到飞书密钥缺失异常' : captureTask ? `${captureTask.name} · ${captureTask.status}` : '没有找到飞书事件任务',
          edgeFrom: 'pipe-trans',
          edgeTo: 'out-feishu',
          tab: 'automations',
          meta: captureTask?.status || '',
        }),
      ];
      const quantHealthItems = [
        connectivityItem({
          id: 'health-quote',
          label: 'A股实时行情',
          state: quoteState,
          statusText: quoteState === 'ok' ? '源可用' : quoteState === 'warn' ? '降级' : '未验证',
          detail: `腾讯行情 ${fmtNum(hub.quote_objects || 0)} 只 · 缺失 ${fmtNum(hub.feed?.sweep_missing || 0)} 只 · ${hub.session?.short_note || '时段未知'}`,
          edgeFrom: 'in-stock',
          edgeTo: 'sw-quant',
          tab: 'quant',
          observedAt: hub.feed?.last_received_at || '',
          meta: clockLabel(hub.feed?.last_received_at || ''),
        }),
        connectivityItem({
          id: 'health-amv',
          label: '0AMV 活跃市值',
          state: amvState,
          statusText: amvState === 'ok' ? `${fmtNum(amv.rows || 0)} 条分钟线` : '未验证',
          detail: amvState === 'ok' ? `${amv.source_id || '0AMV'} · 最新 ${amv.latest || '--'}` : '没有返回 0AMV 分钟数据',
          edgeFrom: 'in-amv',
          edgeTo: 'sw-quant',
          tab: 'quant',
          observedAt: amv.latest || '',
        }),
        connectivityItem({
          id: 'health-stockdb',
          label: 'StockDB 收盘对账',
          state: stockDbState,
          statusText: stockDbState === 'ok' ? '当日已对账' : stockDbState === 'warn' ? '日线滞后' : '未验证',
          detail: `最近收盘对账 ${postcloseDate || '--'} · ${hub.feed?.last_postclose_reconcile_at || '没有时间回执'}`,
          edgeFrom: 'in-stockdb',
          edgeTo: 'sw-quant',
          tab: 'quant',
          observedAt: hub.feed?.last_postclose_reconcile_at || '',
        }),
        connectivityItem({
          id: 'health-factor-swarm',
          label: '因子蜂群',
          state: factorState,
          statusText: swarm.running ? '挖掘中' : factorErrors > 0 ? '有分支异常' : factorPass > 0 ? '有有效产出' : '未验证',
          detail: `第 ${swarm.wave || '--'} 波 · PASS ${fmtNum(factorPass)} · 模型错误 ${fmtNum(factorErrors)} · ${swarm.running ? '运行中' : '当前未运行'}`,
          edgeFrom: 'sw-quant',
          edgeTo: 'pipe-swarm',
          tab: 'quant',
          observedAt: swarm.updated_at || '',
          meta: `错误 ${fmtNum(factorErrors)}`,
        }),
        connectivityItem({
          id: 'health-factor-store',
          label: '因子库入库',
          state: factorPass > 0 ? 'ok' : 'off',
          statusText: factorPass > 0 ? `${fmtNum(factorPass)} 个 PASS` : '无入库证据',
          detail: factorPass > 0 ? `已记录 ${fmtNum(factorPass)} 个通过样本外验证的因子` : '没有返回因子入库数量',
          edgeFrom: 'pipe-swarm',
          edgeTo: 'out-factors',
          tab: 'quant',
        }),
      ];
      const infraHealthItems = [
        connectivityItem({
          id: 'health-thunderbolt',
          label: '雷雳 HTTP',
          state: linkState('thunderbolt'),
          statusText: linkStatus('thunderbolt'),
          detail: `HTTP 长连接探针 · 连续失败 ${monitorLinks.thunderbolt?.consecutive_failures ?? '--'} 次`,
          edgeFrom: 'hw-book',
          edgeTo: 'net-ts',
          tab: 'fleet',
          latencyMs: monitorLinks.thunderbolt?.latency_ms ?? null,
          observedAt: monitorLinks.thunderbolt?.checked_at || '',
          meta: linkMeta('thunderbolt'),
        }),
        connectivityItem({
          id: 'health-tailscale',
          label: 'Tailscale HTTP',
          state: linkState('tailscale'),
          statusText: linkStatus('tailscale'),
          detail: `Tailscale HTTP 探针 · 连续失败 ${monitorLinks.tailscale?.consecutive_failures ?? '--'} 次`,
          edgeFrom: 'hw-mini',
          edgeTo: 'net-ts',
          tab: 'fleet',
          latencyMs: monitorLinks.tailscale?.latency_ms ?? null,
          observedAt: monitorLinks.tailscale?.checked_at || '',
          meta: linkMeta('tailscale'),
        }),
        connectivityItem({
          id: 'health-mini-probe',
          label: 'Mac mini 探针',
          state: miniProbeState,
          statusText: miniProbeState === 'ok' ? '在线' : miniProbeState === 'warn' ? '旧快照' : miniProbeState === 'err' ? '不可达' : '待核验',
          detail: `网关 ${monitorDevices.mini?.gateway || '--'} · 扫描器 ${monitorDevices.mini?.scanner || '--'} · ${monitorDevices.mini?.time || '无时间'}`,
          edgeFrom: 'hw-mini',
          edgeTo: 'net-ts',
          tab: 'fleet',
          observedAt: monitorDevices.mini?.time || '',
          meta: clockLabel(monitorDevices.mini?.time || ''),
        }),
        connectivityItem({
          id: 'health-book-probe',
          label: 'MacBook 探针',
          state: bookProbe.time ? (bookProbe.stale ? 'warn' : 'ok') : 'off',
          statusText: bookProbe.time ? (bookProbe.stale ? '旧快照' : '在线') : '未返回',
          detail: `网关 ${bookProbe.gateway || '--'} · 扫描器 ${bookProbe.scanner || '--'} · ${bookProbe.time || '无时间'}`,
          edgeFrom: 'hw-book',
          edgeTo: 'net-ts',
          tab: 'fleet',
          observedAt: bookProbe.time || '',
          meta: clockLabel(bookProbe.time || ''),
        }),
        connectivityItem({
          id: 'health-proxy',
          label: 'Shadowrocket 出口',
          state: proxyState,
          statusText: proxyState === 'ok' ? '端口在线' : '未运行',
          detail: proxyState === 'ok' ? '本机 1082 代理端口正在监听' : '没有检测到本机 1082 代理端口',
          edgeFrom: 'hw-book',
          edgeTo: 'net-sr',
          tab: 'fleet',
        }),
        connectivityItem({
          id: 'health-postgres',
          label: 'PostgreSQL',
          state: pgUp ? 'ok' : 'off',
          statusText: pgUp ? '5432 在线' : '未启动',
          detail: pgUp ? '本机 PostgreSQL 端口正在监听' : '本机 PostgreSQL 当前未启动',
          edgeFrom: 'net-ts',
          edgeTo: 'sw-pg',
          tab: 'projects',
        }),
        connectivityItem({
          id: 'health-redis',
          label: 'Redis',
          state: rdUp ? 'ok' : 'off',
          statusText: rdUp ? '6379 在线' : '未启动',
          detail: rdUp ? '本机 Redis 端口正在监听' : '本机 Redis 当前未启动',
          edgeFrom: 'net-sr',
          edgeTo: 'sw-redis',
          tab: 'projects',
        }),
        connectivityItem({
          id: 'health-bitwarden',
          label: 'Bitwarden',
          state: bwOk ? 'warn' : 'off',
          statusText: bwOk ? '已安装·待解锁验证' : '未安装',
          detail: bwOk ? '只确认客户端已安装，未把安装状态冒充为密码库已解锁' : '没有检测到 Bitwarden 客户端',
          edgeFrom: 'hw-bt',
          edgeTo: 'in-bw',
          tab: 'bitwarden',
        }),
      ];

      const topoReg = state.topologyRegistry || { items: [], hidden_ids: [], presets: {} };
      const hiddenNodeIds = new Set(Array.isArray(topoReg.hidden_ids) ? topoReg.hidden_ids : []);
      const customTopoItems = Array.isArray(topoReg.items) ? topoReg.items : [];
      const overviewLanes = [
          {
            id: 'lane-ai',
            title: '板块一 · AI 开发与模型调用',
            sub: '',
            stat: `今天 ${fmtNum(todayRequestsResolved || 0)} 次调用 · ${fmtCompact(todayTokens)} token · ${aiRouteState.liveLabel}`,
            legend: '',
            statTone: 'live',
            color: '#4f46e5',
            actionLabel: '打开路由',
            actionTab: 'gw-providers',
            healthTitle: '线路连通',
            healthItems: aiRouteState.healthItems,
            cols: [
              aiRouteState.clients,
              [
                { id: 'gw-ccs', label: 'Magpie', sub: todayRequestsResolved > 0 ? `今日 ${fmtNum(todayRequestsResolved)} 次` : '等待用量回执', icon: '/assets/icons/magpie.png', state: magpieOnline ? 'live' : 'off', statusText: magpieOnline ? '在线' : '待核对', detail: '本机统一模型入口 · 记录请求、供应商和实际模型回执', tab: 'gw-providers', appName: 'Magpie' },
              ],
              activeRouteNodes,
            ],
          },
          {
            id: 'lane-msg',
            title: '板块 2 · 个人消息、平台收藏与情报知识管线',
            sub: '微信 / 钉钉 / 全邮箱 / B站 / 小红书 / 抖音 / 夸克 / YouTube / X → 各自加工管道 → Obsidian / 飞书 / 日历（点击看历史与跳转）',
            headings: ['信息源头', '加工与 Agent', '统一处理', '去向与产出'],
            stat: feishuMissing ? '飞书缺Secret阻断' : `${autoSum.ok_count || 0} 正常 · ${autoAbnormal} 异常`,
            statTone: feishuMissing || autoAbnormal ? 'warn' : 'ok',
            color: '#0ea5e9',
            healthTitle: '消息链路连通',
            healthItems: messageHealthItems,
            cols: [
              [
                { id: 'in-wechat', label: '微信全消息 (WeFlow)', sub: `${isAppOn('wechat') ? '微信开' : '微信关'} · ${weflowOkCount}/${weflowChecks.length || 5} 项检查`, icon: '/assets/icons/wechat.png', state: weflowState, statusText: weflowState === 'ok' ? '双向接通' : weflowState === 'warn' ? '部分异常' : weflowState === 'off' ? '待核验' : '断开', detail: '五项 WeFlow 检查直接来自后端回执，不以配置存在代替已接通', tab: 'automations', appName: 'WeChat' },
                { id: 'in-dingtalk', label: '钉钉消息触发', sub: `${isAppOn('dingtalk') ? '钉钉开' : '钉钉关'} · 已屏蔽留学大群`, icon: '/assets/icons/dingtalk.png', state: dingState, statusText: dingState === 'ok' ? '事件已登记' : '待检查', detail: '消息到达即时触发重要度判断，当前只确认事件任务登记状态', tab: 'automations', appName: 'DingTalk' },
                { id: 'in-mail', label: '全邮箱 & 验证码触发', sub: '双QQ + Outlook + Gmail', icon: '/assets/icons/mail.png', state: mailOk ? 'ok' : 'off', statusText: mailOk ? '读取就绪' : '未验证', detail: '只按 mail_otp_ready 回执显示读取就绪，不冒充所有邮箱都已登录', tab: 'automations' },
                { id: 'in-bili', label: 'B站 (公开收藏 API)', sub: '免登公开收藏 + 链接即转', icon: '/assets/icons/bilibili.png', state: 'off', statusText: '未独立验证', detail: '联合媒体任务存在，但还没有 B站接口级本轮回执', tab: 'automations', appName: '哔哩哔哩' },
                { id: 'in-xhs', label: '小红书 (防风控分批)', sub: '低速抓取 + 自动取消收藏', icon: '/assets/icons/xiaohongshu.png', state: 'off', statusText: '未独立验证', detail: '联合媒体任务存在，但还没有小红书平台级本轮回执', tab: 'automations', appName: 'rednote' },
                { id: 'in-douyin', label: '抖音 (抓取 + 链接即转)', sub: '已登录态 + 发链接即转', icon: '/assets/icons/douyin.png', state: 'off', statusText: '未独立验证', detail: '联合媒体任务存在，但还没有抖音接口级本轮回执', tab: 'automations', appName: '抖音' },
                { id: 'in-quark', label: '夸克网盘 (课程同步)', sub: `${isAppOn('quark') ? '夸克开' : '夸克关'} · 双来源补齐`, icon: '/assets/icons/quark.png', state: quarkState, statusText: quarkState === 'ok' ? '定时正常' : quarkState === 'warn' ? '任务降级' : '待确认', detail: '每日 14:30 自动比对补齐课程并转写；状态取自动化任务回执', tab: 'automations', appName: 'Quark' },
                { id: 'in-youtube', label: 'YouTube 常士杉直播', sub: '每日 10:00 / 23:00 追踪', icon: '/assets/icons/youtube.png', state: youtubeState, statusText: youtubeState === 'ok' ? '定时正常' : youtubeState === 'warn' ? '任务降级' : '待确认', detail: '追踪常士杉直播；状态取自动化任务回执，不冒充视频源已连通', tab: 'automations' },
                { id: 'in-x', label: 'X / 常总动态', sub: 'Grok Bot 专属监控', icon: '/assets/icons/x.png', state: xState, statusText: xState === 'ok' ? '任务与 App 均在' : xState === 'warn' ? 'App 待确认' : '未验证', detail: '同时核对 X 定时任务和 Grok Bot 本机运行状态', tab: 'automations', appName: 'Grok Bot' },
              ],
              [
                { ...transcriptionNode, label: '视频转写', icon: '/assets/icons/bilinote.png', tab: 'automations', ...(transcriptionVerified ? {} : { state: 'off', statusText: '未验证', sub: '没有本轮转写任务回执' }) },
                { id: 'sw-grok', label: 'Grok Bot (X / 云电脑)', sub: 'X 监控 + 每日汇总', icon: '/assets/icons/grokbot.png', state: isAppOn('grokbot') ? 'ok' : 'off', statusText: isAppOn('grokbot') ? '运行中' : '未开', detail: '定时汇总 X 平台关注博主动态并回传 Hermes', tab: 'automations', appName: 'Grok Bot' },
                { id: 'sw-hermes', label: 'Hermes 24h 总管家', sub: `${autoSum.cron_count || 0} 定时 · ${autoSum.event_count || 0} 事件触发`, icon: '/assets/icons/hermes.png', state: feishuMissing ? 'err' : autoAbnormal ? 'warn' : 'live', statusText: feishuMissing ? '缺飞书密钥' : autoAbnormal ? `${autoAbnormal} 项降级` : '24h运行', detail: '统一承接每日晨报/晚报、消息过滤、随口记与自动修复巡检', tab: 'automations', appName: 'Hermes' },
              ],
              [
                { id: 'pipe-trans', label: '过滤 / 随口记 / 自动修复', sub: '屏蔽广告 · 严守派单门禁', icon: '/assets/icons/automator.png', state: captureState, statusText: captureState === 'ok' ? '事件已登记' : '待检查', detail: '随口记只忠实记录与提醒，获明确指令才转交总控派单', tab: 'agents' },
                { id: 'out-obsidian', label: `Obsidian (${fmtNum(sdWs.obsidian_notes || 0)}篇)`, sub: `24h 新改 ${sdWs.obsidian_recent_24h || 0} 篇 · 全部沉淀`, icon: '/assets/icons/obsidian.png', state: obsidianState, statusText: obsidianState === 'ok' ? (isAppOn('obsidian') ? '运行中' : '已入库') : '未验证', detail: `${sdWs.obsidian_vault || '主库'} · 视频文稿、日报与记忆入库`, tab: 'agents', appName: 'Obsidian' },
              ],
              [
                { id: 'out-feishu', label: '飞书精简卡片 & 总控派单', sub: feishuMissing ? '需核对飞书密钥' : '晨报 / 晚报 / 随口记 / 总控派单', icon: '/assets/icons/feishu.png', state: feishuState, statusText: feishuState === 'ok' ? '事件已登记' : feishuState === 'warn' ? '需检查' : '阻断', detail: '只把真实任务回执显示为已接通，密钥缺失会明确阻断', tab: 'automations', appName: 'Lark' },
                { id: 'out-intel', label: '每日情报与视野卡片', sub: '08:15 晨报 · 22:30 晚间收官', icon: '/assets/icons/notes.png', state: obsidianState === 'ok' ? 'ok' : 'off', statusText: obsidianState === 'ok' ? '有知识库产出' : '未验证', detail: '按 Obsidian 实际篇数与近 24 小时变化显示', tab: 'automations' },
                { id: 'out-cal', label: '苹果日历 / 备忘录', sub: '随口说自动建日程与待办', icon: '/assets/icons/calendar.png', state: 'off', statusText: '待授权验证', detail: '当前总览没有返回 EventKit 写入回执，不冒充已联动', tab: 'agents' },
                { id: 'out-feedback', label: '统一反馈回执总线', sub: `累计 ${(state.interflow?.stats?.total) || 0} 条跨节点回执`, icon: '/assets/icons/feedback.png', state: feedbackState, statusText: feedbackState === 'live' ? '闭环联动' : '暂无回执', detail: '没有回执时显示未验证，有真实互控记录才进入调用中', tab: 'overview' },
              ],
            ],
          },
          {
            id: 'lane-infra',
            title: '板块 3 · 双机独立出网、硬件与基础设施底座',
            sub: 'MacBook Pro 与 Mac mini 各自独立直连外网数据源/API · 雷雳/Tailscale 双活互通 · Bitwarden 与本地库',
            headings: ['硬件与终端', '连接与代理', '基础设施', '巡检与产出'],
            stat: `Swap ${sdSwap.pct ?? '--'}% · 待提交仓库 ${dirty.dirty_count ?? '--'} · ${networkStatus}`,
            statTone: sdSwap.high || networkState !== 'ok' ? 'warn' : 'ok',
            color: '#f59e0b',
            healthTitle: '设备与底座连通',
            healthItems: infraHealthItems,
            cols: [
              [
                { id: 'hw-book', label: sdHw.chip ? `MacBook Pro (${sdHw.chip})` : 'MacBook Pro', sub: `独立出网 · 电${sdBatt.pct ?? '--'}% · CPU ${bHw.cpu_pct ?? '--'}%`, icon: '/assets/icons/macbook.png', state: bookProbe.time ? (bookProbe.stale ? 'warn' : 'ok') : 'off', statusText: bookProbe.time ? (bookProbe.stale ? '旧快照' : '在线') : '未验证', detail: `主力机独立直连外网 API · 电池 ${sdBatt.pct ?? '--'}% · Swap ${sdSwap.used_gb ?? '--'}/${sdSwap.total_gb ?? '--'}G`, tab: 'fleet' },
                { id: 'hw-mini', label: 'Mac mini 24h 中枢', sub: miniOnline ? `独立出网 · CPU ${mHw.cpu_pct ?? '--'}% · 内存 ${mHw.memory_pct ?? '--'}%` : '设备不可达 · 等待恢复', icon: '/assets/icons/macmini.png', state: miniProbeState, statusText: miniProbeState === 'ok' ? '在线' : miniProbeState === 'warn' ? '旧快照' : miniProbeState === 'err' ? '不可达' : '待核验', detail: `支持雷雳和 Tailscale；探针时间 ${monitorDevices.mini?.time || '--'}`, tab: 'fleet' },
                { id: 'hw-bt', label: firstBt ? `蓝牙：${firstBt.name}` : '蓝牙与移动终端', sub: firstBt ? `左${firstBt.battery_left || '--'} · 右${firstBt.battery_right || '--'}` : 'iPad/Watch 已配对', icon: '/assets/icons/bluetooth.png', state: firstBt && firstBt.low_battery ? 'warn' : 'ok', statusText: firstBt && firstBt.low_battery ? '左耳低电' : '已连', detail: `音频输出：${sd.peripherals?.audio_output || '--'}`, tab: 'fleet' },
              ],
              [
                { id: 'net-sr', label: 'Shadowrocket (1082)', sub: '双机各自独立出网代理', icon: '/assets/icons/shadowrocket.png', state: proxyState, statusText: proxyState === 'ok' ? '端口在线' : '未运行', detail: '按本机 1082 监听端口显示真实出口状态', tab: 'fleet', appName: 'Shadowrocket' },
                { id: 'net-ts', label: '雷雳直连 + Tailscale', sub: `${linkMeta('thunderbolt') || '无雷雳回执'} · ${linkMeta('tailscale') || '无 TS 回执'}`, icon: '/assets/icons/tailscale.png', state: networkState, statusText: networkStatus, detail: '雷雳与 Tailscale 使用独立 HTTP 探针，当前线路以 monitor/health 为准', tab: 'fleet', appName: 'Tailscale' },
                { id: 'in-bw', label: 'Bitwarden 密码基础设施', sub: `${bwOk ? '客户端已安装' : '未装'} · 解锁状态需单独验证`, icon: '/assets/icons/bitwarden.png', state: bwOk ? 'warn' : 'off', statusText: bwOk ? '待解锁验证' : '未装', detail: '安装状态不冒充密码库已解锁；查看详情页获取真实会话状态', appName: 'Bitwarden' },
              ],
              [
                { id: 'sw-pg', label: 'PostgreSQL (:5432)', sub: pgUp ? '关系库常驻在线' : '当前未启动', icon: '/assets/icons/postgres.png', state: pgUp ? 'ok' : 'off', statusText: pgUp ? '在线' : '未开', detail: '本机 5432 结构化数据库', tab: 'projects' },
                { id: 'sw-redis', label: 'Redis (:6379)', sub: rdUp ? '内存缓存常驻在线' : '当前未启动', icon: '/assets/icons/redis.png', state: rdUp ? 'ok' : 'off', statusText: rdUp ? '在线' : '未开', detail: '本机 6379 缓存与队列服务', tab: 'projects' },
                { id: 'net-vnc', label: '屏幕共享 VNC / SSH', sub: `${isAppOn('screenshare') ? '屏幕共享开' : '未开'} · 远程操控 Mini`, icon: '/assets/icons/macmini.png', state: isAppOn('screenshare') ? 'ok' : 'off', statusText: isAppOn('screenshare') ? '已连' : '空闲', detail: '直接查看和操控 Mac mini 桌面', tab: 'fleet', appName: 'Screen Sharing' },
              ],
              [
                { id: 'out-guard', label: '工作区巡检', sub: `主盘余 ${sdHw.disk?.free_gb ?? '--'}G · ${portAuditSummary(state.portAudit).text}`, icon: '/assets/icons/shield.png', state: !state.portAudit?.ok ? 'off' : portAuditSummary(state.portAudit).tone === 'warning' ? 'warn' : 'ok', statusText: state.portAudit?.ok ? '查看体检' : '待核验', detail: `共 ${dirty.total ?? '--'} 个 Git 仓库，${dirty.dirty_count ?? '--'} 个含未提交改动`, tab: 'projects' },
              ],
            ],
          },
      ];
      const overviewEdges = [
          // Plate 1: AI Coding & All Live Models
          ...aiRouteState.clients.map((client) => ({
            from: client.id,
            to: 'gw-ccs',
            label: '',
            state: client.count > 0 ? 'live' : 'off',
            weight: 5,
            group: 'lane-ai',
          })),
          { from: 'gw-ccs', to: 'route-qinglan', state: routeEdgeState['route-qinglan'], color: '#7c3aed', weight: 4, group: 'lane-ai' },
          { from: 'gw-ccs', to: 'route-fandai', state: routeEdgeState['route-fandai'], color: '#ef4444', weight: 4, group: 'lane-ai' },
          { from: 'gw-ccs', to: 'route-chatgpt', state: routeEdgeState['route-chatgpt'], color: '#64748b', weight: 4, group: 'lane-ai' },
          // Plate 2: Merged Messages, Collections & Intel
          { from: 'in-wechat', to: 'sw-hermes', label: 'WeFlow五项检查', state: weflowState, group: 'lane-msg' },
          { from: 'in-dingtalk', to: 'sw-hermes', label: '事件入口', state: dingState, group: 'lane-msg' },
          { from: 'in-mail', to: 'sw-hermes', label: '邮箱/OTP', state: mailOk ? 'ok' : 'off', group: 'lane-msg' },
          { from: 'in-bili', to: 'pipe-bilinote', label: '未独立验证', state: 'off', group: 'lane-msg' },
          { from: 'in-xhs', to: 'pipe-bilinote', label: '未独立验证', state: 'off', group: 'lane-msg' },
          { from: 'in-douyin', to: 'pipe-bilinote', label: '未独立验证', state: 'off', group: 'lane-msg' },
          { from: 'in-quark', to: 'pipe-bilinote', label: quarkTask?.status || '任务状态未知', state: quarkState, group: 'lane-msg' },
          { from: 'in-youtube', to: 'pipe-bilinote', label: youtubeTask?.status || '任务状态未知', state: youtubeState, group: 'lane-msg' },
          { from: 'in-x', to: 'sw-grok', label: 'X监控', state: xState, group: 'lane-msg' },
          { from: 'pipe-bilinote', to: 'out-obsidian', label: transcriptionVerified ? '归档回执' : '转写未验证', state: transcriptionVerified ? 'ok' : 'off', group: 'lane-msg' },
          { from: 'sw-grok', to: 'out-obsidian', label: 'X纪要入库', state: xState, group: 'lane-msg' },
          { from: 'sw-hermes', to: 'pipe-trans', label: '过滤与记事', state: captureState, group: 'lane-msg' },
          { from: 'out-obsidian', to: 'out-intel', label: '知识沉淀', state: obsidianState, group: 'lane-msg' },
          { from: 'out-obsidian', to: 'out-feishu', label: 'Hermes汇报', state: feishuState, group: 'lane-msg' },
          { from: 'pipe-trans', to: 'out-feishu', label: feishuMissing ? '缺AppSecret!' : '飞书卡片', state: feishuState, weight: 4, group: 'lane-msg' },
          { from: 'pipe-trans', to: 'out-obsidian', label: '归档入库', state: obsidianState, group: 'lane-msg' },
          { from: 'pipe-trans', to: 'out-cal', label: '待授权验证', state: 'off', group: 'lane-msg' },
          { from: 'pipe-trans', to: 'out-feedback', label: '统一回执', state: feedbackState, group: 'lane-msg' },
          // Plate 3: Independent Book & Mini External Access + Dual-link Infra
          { from: 'hw-book', to: 'net-sr', label: '独立出网', state: proxyState, group: 'lane-infra' },
          { from: 'hw-mini', to: 'net-sr', label: 'Mini独立出网', state: miniProbeState, group: 'lane-infra' },
          { from: 'hw-book', to: 'net-ts', label: linkMeta('thunderbolt') || '雷雳待验证', state: linkState('thunderbolt'), group: 'lane-infra' },
          { from: 'hw-mini', to: 'net-ts', label: linkMeta('tailscale') || 'TS待验证', state: linkState('tailscale'), group: 'lane-infra' },
          { from: 'hw-bt', to: 'in-bw', label: bwOk ? '已安装待解锁' : '凭据未验证', state: bwOk ? 'warn' : 'off', group: 'lane-infra' },
          { from: 'net-ts', to: 'sw-pg', label: '数据互联', state: pgUp ? 'ok' : 'off', group: 'lane-infra' },
          { from: 'net-ts', to: 'net-vnc', label: '远程桌面', state: isAppOn('screenshare') ? 'ok' : 'off', group: 'lane-infra' },
          { from: 'net-sr', to: 'sw-redis', label: '缓存守护', state: rdUp ? 'ok' : 'off', group: 'lane-infra' },
          { from: 'sw-pg', to: 'out-guard', label: 'PG守护', state: pgUp ? 'ok' : 'off', group: 'lane-infra' },
          { from: 'sw-redis', to: 'out-guard', label: '端口体检', state: rdUp ? 'ok' : 'off', group: 'lane-infra' },
          // Live recent cross-node control & feedback pulses
          ...((state.interflow && state.interflow.active_links) || []).map((lk) => ({
            from: lk.from,
            to: lk.to,
            label: `互控:${lk.label}`,
            state: lk.status === 'ok' ? 'live' : 'err',
            weight: 3,
            group: 'lane-msg',
          })),
      ];
      // Apply dynamic topology registry: filter hidden built-in nodes & inject custom nodes + edges
      overviewLanes.forEach((ln) => {
        ln.cols = (ln.cols || []).map((col) => (col || []).filter((n) => !hiddenNodeIds.has(n.id)));
      });
      customTopoItems.forEach((item) => {
        const lane = overviewLanes.find((l) => l.id === item.lane);
        if (!lane || !Array.isArray(lane.cols)) return;
        const colIdx = Math.max(0, Math.min(lane.cols.length - 1, Number(item.col || 0)));
        lane.cols[colIdx].push({
          id: item.id,
          label: item.label,
          sub: item.sub || item.schedule || '自定义接入',
          icon: item.icon || '/assets/icons/magpie.png',
          state: item.state || 'ok',
          statusText: item.statusText || '已接入',
          detail: [item.sub, item.endpoint, item.schedule].filter(Boolean).join(' · ') || item.label,
          tab: item.tab || 'overview',
          custom: true,
          routeGlyph: item.lane === 'lane-ai' && colIdx === 2,
        });
        if (item.source) {
          overviewEdges.push({ from: item.source, to: item.id, label: item.kind || '自定义接入', state: 'ok', group: item.lane });
        }
        if (item.target) {
          overviewEdges.push({ from: item.id, to: item.target, label: item.kind || '自定义接入', state: 'ok', group: item.lane });
        }
      });
      const filteredEdges = overviewEdges.filter((e) => !hiddenNodeIds.has(e.from) && !hiddenNodeIds.has(e.to));

      const nodes = overviewLanes.flatMap(lane => lane.cols.flat());
      const shape = JSON.stringify([overviewLanes.map(lane => lane.cols.map(col => col.map(n => [n.id, n.label]))),
        filteredEdges.map(edge => [edge.from, edge.to]), customTopoItems]);
      if (refresh && overviewFlow && shape === flowShape) {
        patchFlow(nodes, filteredEdges);
        for (const lane of overviewLanes) {
          overviewFlow.updateHealth(lane.id, lane.healthItems);
          const stat = document.querySelector(`[data-lane-band="${lane.id}"] .e2e-lane-head .e2e-st-pill`);
          if (stat) stat.textContent = lane.stat;
        }
        return;
      }
      if (refresh) disposeFlow();
      flowShape = shape;
      overviewFlow = window.FleetParticleFlow.mount($('#pf-overview'), {
        filters: [
          { id: 'all', label: '全部 3 大板块' },
          { id: 'lane-ai', label: 'AI 开发与模型调用' },
          { id: 'lane-msg', label: '消息·收藏·情报' },
          { id: 'lane-infra', label: '硬件与底座' },
          { id: 'abnormal', label: `仅看异常 (${allAlertCnt})` },
        ],
        lanes: overviewLanes,
        edges: filteredEdges,
        onMonitor(node) {
          if (node) openDrawer('monitor', node.label, '实时监测 · 自动刷新', node);
        },
        onJump(tabId) {
          if (VALID_TABS.has(tabId)) switchTab(tabId);
        },
        async onLaunch(appName) {
          if (await confirmedPost('/api/actions/launch-app', { app_name: appName })) toast(`已唤醒 ${appName}`);
        },
        onAddNode(laneId) {
          openTopoAddModal(laneId);
        },
        async onDeleteNode(node) {
          if (!node?.id) return;
          const actionLabel = node.custom ? '彻底删除' : '隐藏';
          if (!await confirmOperation(actionLabel + '节点', `确认${actionLabel}节点「${node.label}」吗？${node.custom ? '' : '（随时可在该板块“+ 接入”中一键恢复）'}`)) return;
          const res = await confirmedPost('/api/topology/registry/delete', { id: node.id });
          if (!res) return;
          if (res.registry) state.topologyRegistry = res.registry;
          toast(`已${actionLabel}节点「${node.label}」`);
          renderCurrentTab();
        },
      });
      if (state.overviewMode === 'cyto' && window.FleetCytoTopology) {
        overviewGraph = window.FleetCytoTopology.mount($('#pf-overview'), {
          lanes: overviewLanes,
          edges: filteredEdges,
          onMonitor(node) {
            if (node) openDrawer('monitor', node.label, '实时监测 · 自动刷新', node);
          },
          onJump(tabId) {
            if (VALID_TABS.has(tabId)) switchTab(tabId);
          },
        });
      }
    }

    if (state.tab === 'fleet' && $('#pf-network')) {
      const nh = state.networkHub || {};
      const ts = nh.tailscale || {};
      const bWifi = nh.book_wifi || {};
      const miniPeer = (ts.peers || []).find((p) => p.ip === '192.0.2.11') || {};
      const peerRoute = miniPeer.direct === false ? '中继连接' : miniPeer.direct === true ? 'P2P直连' : '线路待确认';
      const miniReachable = ov.mini?.online === true;
      window.FleetParticleFlow.mount($('#pf-network'), {
        columns: [
          {
            id: 'dev', title: '① 物理设备', sub: '双机与移动终端',
            nodes: [
              { id: 'd-book', label: 'MacBook Pro', sub: `192.0.2.12 · ${bWifi.ip || 'en0'}`, icon: '/assets/icons/macbook.png', state: 'ok', statusText: '在线' },
              { id: 'd-mini', label: 'Mac mini 24h', sub: '192.0.2.11', icon: '/assets/icons/macmini.png', state: miniReachable ? 'ok' : 'warn', statusText: miniReachable ? '在线' : '状态待确认' },
              { id: 'd-ios', label: 'iPad / iPhone', sub: '192.0.2.13 · iOS', icon: '/assets/icons/iphone.png', state: 'off', statusText: '待机' },
            ],
          },
          {
            id: 'link', title: '② 组网与代理通道', sub: '实际传输介质',
            nodes: [
              { id: 'l-ts', label: 'Tailscale 加密内网', sub: `累计 ${ts.total_gb ?? '--'} GB`, icon: '/assets/icons/tailscale.png', state: miniReachable ? 'ok' : 'off', statusText: peerRoute },
              { id: 'l-tb', label: '雷电直连桥接', sub: 'bridge0 / 10.77.77.x', icon: '/assets/icons/network.png', state: bWifi.thunderbolt_up ? 'ok' : 'off', statusText: bWifi.thunderbolt_up ? '已插线' : '未插' },
              { id: 'l-sr', label: 'Shadowrocket 代理', sub: '127.0.0.1:1082', icon: '/assets/icons/shadowrocket.png', state: bWifi.shadowrocket_1082 ? 'ok' : 'warn', statusText: bWifi.shadowrocket_1082 ? '在线' : '关闭' },
            ],
          },
          {
            id: 'svc', title: '③ 承载的业务数据', sub: '真实服务端口',
            nodes: [
              { id: 's-stk', label: 'A股行情加密隧道', sub: '端口 8794 · 5,558股', icon: '/assets/icons/stocks.png', state: 'ok', statusText: '实时通' },
              { id: 's-gw', label: '海外 API & 模型网关', sub: '3425 / 21002 / 21003', icon: '/assets/icons/magpie.png', state: 'live', statusText: '转发中' },
              { id: 's-ssh', label: '远程切网 / 文件同步', sub: 'SSH + Obsidian 双向', icon: '/assets/icons/terminal.png', state: 'ok', statusText: '就绪' },
            ],
          },
        ],
        edges: [
          { from: 'd-book', to: 'l-ts', label: `↑${ts.total_tx_gb ?? 0}G`, state: 'ok' },
          { from: 'd-mini', to: 'l-ts', label: `↓${ts.total_rx_gb ?? 0}G`, state: 'ok' },
          { from: 'd-ios', to: 'l-ts', label: '离线', state: 'off' },
          { from: 'd-book', to: 'l-tb', label: '高速直连', state: bWifi.thunderbolt_up ? 'ok' : 'off' },
          { from: 'd-mini', to: 'l-tb', label: '桥接', state: bWifi.thunderbolt_up ? 'ok' : 'off' },
          { from: 'd-book', to: 'l-sr', label: '出网代理', state: bWifi.shadowrocket_1082 ? 'live' : 'off' },
          { from: 'd-mini', to: 'l-sr', label: '独立出网', state: 'ok' },
          { from: 'l-ts', to: 's-stk', label: '8794', state: 'ok' },
          { from: 'l-ts', to: 's-ssh', label: 'SSH控制', state: 'ok' },
          { from: 'l-tb', to: 's-ssh', label: '高速互通', state: bWifi.thunderbolt_up ? 'ok' : 'off' },
          { from: 'l-sr', to: 's-gw', label: '1082出网', state: 'live' },
        ],
      });
    }

    if (state.tab === 'gw-providers' && $('#pf-gw-routing')) {
      const mp = state.magpie || {};
      const triples = (mp.trace && mp.trace.flow_edges) || [];
      const provsAll = state.magpie?.providers || [];
      const liveApps = state.magpie?.live_state?.apps || {};
      const appIconMap = { codex: '/assets/icons/codex.png', claude: '/assets/icons/claude.png', 'claude-desktop': '/assets/icons/claude.png', hermes: '/assets/icons/hermes.png', workbuddy: '/assets/icons/workbuddy.png', dsh: '/assets/icons/deepseek.png', gemini: '/assets/icons/gemini.png', pi: '/assets/icons/terminal.png' };
      const appLabelMap = { codex: 'Codex', claude: 'Claude Code', 'claude-desktop': 'Claude Desktop', hermes: 'Hermes', workbuddy: 'WorkBuddy', dsh: 'DSH', gemini: 'Gemini CLI', pi: 'Pi' };

      // Build real 3-column end-to-end Harness -> Provider -> Model graph from live DB + configured bindings
      const harnessIds = Array.from(new Set([...triples.map((t) => t.app_type).filter((t) => t !== 'dsh'), 'codex', 'claude', 'hermes', 'workbuddy'])).slice(0, 7);
      const provMap = new Map();
      const modelMap = new Map();
      const edges = [];

      triples.slice(0, 14).forEach((t) => {
        const pid = `p-${t.provider_id}`;
        const mid = `m-${t.model}`;
        if (!provMap.has(pid)) {
          provMap.set(pid, { id: pid, rawId: t.provider_id, label: t.provider_name, sub: `${t.count}次 · 缓存${t.cache_pct}%`, icon: aiBrandIcon(t.provider_name || t.provider_id), state: t.active_now ? 'live' : 'ok', statusText: t.active_now ? '活跃' : '健康' });
        }
        if (!modelMap.has(mid)) {
          modelMap.set(mid, { id: mid, rawModelId: t.model, label: t.model, sub: `${t.count}次 · ${t.cost_usd == null ? '费用未记录' : fmtMoney(t.cost_usd)}`, icon: aiBrandIcon(t.model), state: t.active_now ? 'live' : 'ok', statusText: `${t.avg_ms || '--'}ms` });
        }
        edges.push({ from: `h-${t.app_type}`, to: pid, label: `${t.count}次`, state: t.active_now ? 'live' : 'ok', weight: Math.min(5, Math.max(2, Math.round(t.count / 80))) });
        edges.push({ from: pid, to: mid, label: t.cache_pct ? `缓存${t.cache_pct}%` : `${t.count}次`, state: t.active_now ? 'live' : 'ok', weight: Math.min(5, Math.max(2, Math.round(t.count / 80))) });
      });

      // Ensure configured Harnesses without 24h traffic still show their real configured provider route
      harnessIds.forEach((at) => {
        if (edges.some((e) => e.from === `h-${at}`)) return;
        const cur = provsAll.find((p) => p.app_type === at && p.is_current);
        if (!cur) return;
        const pid = `p-${cur.id}`;
        if (!provMap.has(pid)) {
          provMap.set(pid, { id: pid, rawId: cur.id, label: cur.name, sub: cur.base_host || '已配置', icon: aiBrandIcon(cur.name || cur.id), state: 'ok', statusText: '就绪' });
        }
        const mode = (liveApps[at]?.effective_mode) || 'direct';
        edges.push({ from: `h-${at}`, to: pid, label: mode === 'stack' ? '聚合' : '直连', state: 'off' });
      });

      const colHarnesses = harnessIds.map((at) => {
        const hit = triples.filter((t) => t.app_type === at);
        const totalCnt = hit.reduce((s, x) => s + x.count, 0);
        const act = hit.some((x) => x.active_now);
        const mode = (liveApps[at]?.effective_mode) || 'direct';
        return {
          id: `h-${at}`,
          appType: at,
          label: appLabelMap[at] || at,
          sub: totalCnt ? `24h ${totalCnt} 次 · ${mode}` : `已配置 · ${mode}`,
          icon: appIconMap[at] || '/assets/icons/magpie.png',
          state: act ? 'live' : totalCnt ? 'ok' : 'off',
          statusText: act ? '活跃' : totalCnt ? `${totalCnt}次` : '待命',
        };
      });

      window.FleetParticleFlow.mount($('#pf-gw-routing'), {
        columns: [
          { id: 'harness', title: '① AI Harness 入口', sub: '点击切线', nodes: colHarnesses },
          { id: 'prov', title: '② 实际命中供应商', sub: '直连 / 聚合', nodes: [...provMap.values()].slice(0, 7) },
          { id: 'model', title: '③ 实际调用模型', sub: '点击查成功率与单价', nodes: [...modelMap.values()].slice(0, 12) },
        ],
        edges,
        onSelect(node) {
          if (node?.appType && node.appType !== state.gatewayAppFilter) {
            state.gatewayAppFilter = node.appType;
            renderCurrentTab();
          } else if (node?.rawModelId) {
            openDrawer('monitor', `模型遥测 · ${node.rawModelId}`, '30天调用·成功率·单价', { ...node, id: `m-model:${node.rawModelId}` });
          }
        },
      });
    }

    if (state.tab === 'gw-logs' && $('#pf-masking')) {
      const pm = state.magpie?.config?.privacy_masking || {};
      const st = pm.enabled ? 'live' : 'off';
      window.FleetParticleFlow.mount($('#pf-masking'), {
        columns: [
          {
            id: 'src', title: '① 敏感内容来源', sub: '本地文件与消息',
            nodes: [
              { id: 'ms-codex', label: 'Codex 代码 / .env', sub: 'API Key · Token · 私钥', icon: '/assets/icons/codex.png', state: 'live', statusText: '来源' },
              { id: 'ms-hermes', label: 'Hermes 群聊 / 邮件', sub: '手机号 · 邮箱 · 身份证', icon: '/assets/icons/hermes.png', state: 'ok', statusText: '来源' },
            ],
          },
          {
            id: 'rule', title: '② 本机规则替换', sub: pm.enabled ? '已开启' : '已关闭',
            nodes: [
              { id: 'mr-sec', label: '机密密钥规则', sub: '→ {{API_KEY_xxxx}}', icon: '/assets/icons/shield.png', state: pm.enabled && pm.mask_secrets !== false ? 'live' : 'off', statusText: pm.enabled && pm.mask_secrets !== false ? '生效' : '关闭' },
              { id: 'mr-pii', label: '个人隐私规则', sub: '→ {{EMAIL_…}} / {{PHONE_…}}', icon: '/assets/icons/bitwarden.png', state: pm.enabled && pm.mask_personal !== false ? 'live' : 'off', statusText: pm.enabled && pm.mask_personal !== false ? '生效' : '关闭' },
            ],
          },
          {
            id: 'dst', title: '③ 外部厂商可见', sub: '回复自动换回原值',
            nodes: [
              { id: 'md-g', label: 'Gemini / OpenAI', sub: pm.enabled ? '仅见占位符 · 不破缓存' : '直通未脱敏', icon: '/assets/icons/gemini.png', state: pm.enabled ? 'ok' : 'warn', statusText: pm.enabled ? '安全' : '直通' },
              { id: 'md-d', label: 'DeepSeek / Kimi / GLM', sub: '原值仅留本机内存', icon: '/assets/icons/deepseek.png', state: pm.enabled ? 'ok' : 'warn', statusText: pm.enabled ? '安全' : '直通' },
            ],
          },
        ],
        edges: [
          { from: 'ms-codex', to: 'mr-sec', label: '正则识别', state: st },
          { from: 'ms-hermes', to: 'mr-pii', label: '隐私识别', state: st },
          { from: 'mr-sec', to: 'md-g', label: '占位符发往', state: st },
          { from: 'mr-pii', to: 'md-d', label: '占位符发往', state: st },
        ],
      });
    }

    if (state.tab === 'quant' && $('#pf-quant')) {
      const q = state.quant || {};
      const sw = q.factor_swarm || {};
      const byM = sw.by_model || {};
      const fa = q.factor_audit || {};
      window.FleetParticleFlow.mount($('#pf-quant'), {
        columns: [
          {
            id: 'src', title: '① 股票数据源', sub: '实时 + 历史',
            nodes: [
              { id: 'q-rt', label: '腾讯 8794 实时流', sub: `${fmtNum(q.quotes_count || 5558)} 只A股`, icon: '/assets/icons/stocks.png', state: q.realtime_connected ? 'ok' : 'err', statusText: q.realtime_connected ? '实时通' : '断开' },
              { id: 'q-amv', label: '0AMV 股本与活跃市值', sub: `实时 ${q.amv_live?.close ? fmtNum(Math.round(q.amv_live.close)) : '--'}`, icon: '/assets/icons/compass.png', state: 'ok', statusText: '就绪' },
              { id: 'q-db', label: 'StockDB DuckDB 库', sub: '13 路日/分钟线源', icon: '/assets/icons/disk.png', state: 'warn', statusText: '待补日线' },
            ],
          },
          {
            id: 'eng', title: '② 因子挖掘模型路', sub: `第 ${sw.wave || 0} 波 · 35 路`,
            nodes: Object.entries(byM).map(([m, info]) => ({
              id: `qe-${m}`, label: m, sub: `${info.lanes || 0}路 · 评估 ${fmtNum(info.evaluated || 0)}`, icon: aiBrandIcon(m), state: 'live', statusText: `${fmtNum(info.pass || 0)} PASS`,
            })),
          },
          {
            id: 'out', title: '③ 验证入库产出', sub: '零前视检验',
            nodes: [
              { id: 'qo-pass', label: '35路挖掘 PASS 因子库', sub: `累计 ${fmtNum(sw.totals?.pass || 0)} 个有效因子`, icon: '/assets/icons/factors.png', state: 'live', statusText: '持续产出' },
              { id: 'qo-classic', label: '经典零前视审计库', sub: `${fa.total_factors || 43} 因子 / ${fa.consistent_positive_alpha || 23} Alpha`, icon: '/assets/icons/quant.png', state: 'ok', statusText: '100%通过' },
            ],
          },
        ],
        edges: [
          { from: 'q-rt', to: 'qo-classic', label: '实时验证', state: 'ok' },
          { from: 'q-amv', to: 'qo-classic', label: '0AMV择时', state: 'ok' },
          ...Object.keys(byM).flatMap((m) => [
            { from: 'q-db', to: `qe-${m}`, label: '历史K线', state: 'warn' },
            { from: `qe-${m}`, to: 'qo-pass', label: '回测通过', state: 'live' },
          ]),
        ],
      });
    }

    if (state.tab === 'automations' && $('#pf-automations')) {
      const au = state.automations || {};
      window.FleetParticleFlow.mount($('#pf-automations'), {
        columns: [
          {
            id: 'trig', title: '① 触发方式', sub: '点击筛选下方清单',
            nodes: [
              { id: 'cron', label: '定时触发 Cron', sub: `${au.cron_count || 14} 条 Mac mini 计划`, icon: '/assets/icons/clock.png', state: 'live', statusText: `${au.cron_count || 14}条` },
              { id: 'event', label: '消息事件实时触发', sub: `${au.event_count || 8} 条微信/钉钉/飞书`, icon: '/assets/icons/feishu.png', state: 'ok', statusText: `${au.event_count || 8}条` },
            ],
          },
          {
            id: 'exec', title: '② 执行软件', sub: '统一归口 Hermes',
            nodes: [
              { id: 'ex-hermes', label: 'Hermes 24h 调度器', sub: '早报 / 直播 / X / 用量', icon: '/assets/icons/hermes.png', state: au.abnormal_count ? 'warn' : 'live', statusText: au.abnormal_count ? `${au.abnormal_count}异常` : '正常' },
              { id: 'ex-msg', label: 'WeFlow + 钉钉过滤', sub: '5031 读库 + 屏蔽留学群', icon: '/assets/icons/wechat.png', state: 'ok', statusText: '运行中' },
              { id: 'ex-stk', label: '股票收盘对账脚本', sub: '8794 + StockDB 补齐', icon: '/assets/icons/stocks.png', state: 'ok', statusText: '工作日跑' },
            ],
          },
          {
            id: 'dst', title: '③ 最终投递与归档', sub: '结果去向',
            nodes: [
              ...(() => {
                const fsErr = (au.tasks || []).some((t) => t.missing_feishu_credentials);
                return [{ id: 'd-feishu', label: '飞书推送卡片', sub: fsErr ? '需核对 Mini 飞书凭据' : '早报 / 告警 / 日报自动推送', icon: '/assets/icons/feishu.png', state: fsErr ? 'err' : 'ok', statusText: fsErr ? '缺凭据' : '已接通' }];
              })(),
              { id: 'd-obs', label: 'Obsidian 笔记库', sub: '视频转写 / 日报归档', icon: '/assets/icons/obsidian.png', state: 'ok', statusText: '正常入库' },
            ],
          },
        ],
        edges: [
          { from: 'cron', to: 'ex-hermes', label: '每日定时', state: 'live' },
          { from: 'cron', to: 'ex-stk', label: '15:20/18:30', state: 'ok' },
          { from: 'event', to: 'ex-msg', label: '消息到达', state: 'ok' },
          ...(() => {
            const fsErr = (au.tasks || []).some((t) => t.missing_feishu_credentials);
            return [{ from: 'ex-hermes', to: 'd-feishu', label: fsErr ? '飞书凭据异常' : '卡片推送', state: fsErr ? 'err' : 'ok' }];
          })(),
          { from: 'ex-hermes', to: 'd-obs', label: '归档', state: 'ok' },
          { from: 'ex-msg', to: 'd-feishu', label: '重要提醒', state: 'ok' },
          { from: 'ex-stk', to: 'd-obs', label: '收盘日志', state: 'ok' },
        ],
        onSelect(node) {
          if (node && ['cron', 'event'].includes(node.id)) {
            state.autoFilter = node.id;
            renderCurrentTab();
          }
        },
      });
    }

    if (state.tab === 'agents' && $('#pf-agents')) {
      window.FleetParticleFlow.mount($('#pf-agents'), {
        columns: [
          {
            id: 'in', title: '① 你的指令与消息源', sub: '人机入口',
            nodes: [
              { id: 'ag-feishu', label: '飞书 4 专职频道', sub: '随口记 / 日程 / 语音', icon: '/assets/icons/feishu.png', state: 'live', statusText: '主入口' },
              { id: 'ag-chat', label: '微信 / 钉钉群消息', sub: 'WeFlow 5031 + 钉钉', icon: '/assets/icons/wechat.png', state: 'ok', statusText: '实时' },
              { id: 'ag-dev', label: '桌面开发 / 系统需求', sub: 'MacBook 本地终端', icon: '/assets/icons/macbook.png', state: 'live', statusText: '本机' },
            ],
          },
          {
            id: 'mid', title: '② 专职 Agent 分工', sub: 'Book 管 Book · Mini 管 Mini',
            nodes: [
              { id: 'ag-hermes', label: 'Hermes 24h 总管家', sub: '意图分流 / 定时 / 进化', icon: '/assets/icons/hermes.png', state: 'live', statusText: 'Mini 24h' },
              { id: 'ag-codex', label: 'Codex + Orca 蜂群', sub: '写代码 / 排障 / 系统改造', icon: '/assets/icons/codex.png', state: 'live', statusText: 'Book 主力' },
              { id: 'ag-claude', label: 'Claude 方案顾问', sub: '复审与长文推演', icon: '/assets/icons/claude.png', state: 'off', statusText: '按需' },
            ],
          },
          {
            id: 'out', title: '③ 落地系统与记忆', sub: '可执行产物',
            nodes: [
              { id: 'ag-cal', label: '苹果日历 / 备忘录', sub: '随口说自动建日程', icon: '/assets/icons/calendar.png', state: 'ok', statusText: '已联动' },
              { id: 'ag-obs', label: 'Obsidian 共享记忆', sub: 'basic-memory 跨Agent同步', icon: '/assets/icons/obsidian.png', state: 'live', statusText: '双向同步' },
              { id: 'ag-repo', label: '本地项目代码与服务', sub: '73 个工程 + 中控台', icon: '/assets/icons/terminal.png', state: 'ok', statusText: '运行中' },
            ],
          },
        ],
        edges: [
          { from: 'ag-feishu', to: 'ag-hermes', label: '随口指令', state: 'live' },
          { from: 'ag-chat', to: 'ag-hermes', label: '消息摘要', state: 'ok' },
          { from: 'ag-dev', to: 'ag-codex', label: '工程任务', state: 'live' },
          { from: 'ag-dev', to: 'ag-claude', label: '方案复审', state: 'off' },
          { from: 'ag-hermes', to: 'ag-cal', label: '写入日程', state: 'ok' },
          { from: 'ag-hermes', to: 'ag-obs', label: '归档笔记', state: 'live' },
          { from: 'ag-codex', to: 'ag-repo', label: '代码交付', state: 'live' },
          { from: 'ag-codex', to: 'ag-obs', label: '经验沉淀', state: 'ok' },
        ],
      });
    }

    if (state.tab === 'projects' && $('#pf-projects')) {
      const entries = state.ports?.entries || state.ports?.ports || [];
      window.FleetParticleFlow.mount($('#pf-projects'), {
        columns: [
          {
            id: 'svc', title: '① 本地服务入口', sub: `${entries.length} 个已登记`,
            nodes: [
              { id: 'p-web', label: '总控台 / WeFlow', sub: '20002 / 20001', icon: '/assets/icons/cockpit.png', state: 'ok', statusText: '在线' },
              { id: 'p-gw', label: '模型网关集群', sub: '3425 / 21002 / 21003', icon: '/assets/icons/magpie.png', state: 'live', statusText: '转发中' },
              { id: 'p-tun', label: '行情 & 微信隧道', sub: '8794 / 5031', icon: '/assets/icons/tailscale.png', state: 'ok', statusText: '加密通' },
            ],
          },
          {
            id: 'host', title: '② 实际宿主机器', sub: portAuditSummary(state.portAudit).text,
            nodes: [
              { id: 'ph-book', label: 'MacBook Pro 本机', sub: '127.0.0.1 本地环回', icon: '/assets/icons/macbook.png', state: 'ok', statusText: '安全' },
              { id: 'ph-mini', label: 'Mac mini 24h 节点', sub: '经 Tailscale 192.0.2.11', icon: '/assets/icons/macmini.png', state: 'ok', statusText: '在线' },
            ],
          },
        ],
        edges: [
          { from: 'p-web', to: 'ph-book', label: '20002', state: 'ok' },
          { from: 'p-gw', to: 'ph-book', label: '3425/21002/21003', state: 'live' },
          { from: 'p-tun', to: 'ph-mini', label: 'SSH加密转发', state: 'ok' },
        ],
      });
    }
  }

  // =========================================================================
  // NAVIGATION & LIVE STREAM
  // =========================================================================
  let activeFlowRead = null;
  function stopFlowReads() {
    activeFlowRead?.abort();
    activeFlowRead = null;
  }

  async function loadFlowSources() {
    if (state.tab !== 'overview' || state.overviewMode === 'services' || document.hidden || activeFlowRead) return;
    const controller = new AbortController();
    activeFlowRead = controller;
    const timeout = setTimeout(() => controller.abort(), 9000);
    const latestMagpie = beginRead('magpie');
    try {
      const [ccs, mp, ag, sd, ifl, au, mh, treg] = await Promise.all([
        '/api/magpie', '/api/magpie/state', '/api/agents', '/api/system-deep', '/api/interflow',
        '/api/automations', '/api/monitor/health', '/api/topology/registry',
      ].map(url => apiGet(url, controller.signal).catch(() => null)));
      if (activeFlowRead !== controller || state.tab !== 'overview' || state.overviewMode === 'services') return;
      if (latestMagpie() && (ccs || mp)) {
        const previous = state.magpie?.trace?.live_activity;
        state.magpie = { ...state.magpie, ...ccs, ...mp };
        const trace = state.magpie.trace;
        if (previous && trace && (!trace.live_activity || Date.parse(previous.observed_at) > Date.parse(trace.live_activity.observed_at))) {
          trace.live_activity = previous;
        }
      }
      if (ag) state.agents = ag;
      state.sysDeep = sd;
      state.interflow = ifl;
      if (au?.ok) state.automations = au;
      state.monitorHealth = mh?.ok ? mh : null;
      if (treg?.ok) state.topologyRegistry = treg;
      updateChrome();
      mountTabParticleFlows(true);
    } finally {
      clearTimeout(timeout);
      if (activeFlowRead === controller) activeFlowRead = null;
    }
  }

  async function loadOverview() {
    const latest = beginRead('overview');
    if (state.tab === 'overview') {
      void loadWorkbenchOverview(45000);
      void loadFlowSources();
    }
    const ov = await apiGet('/api/overview');
    if (!latest()) return false;
    const alertsChanged = JSON.stringify(ov?.alerts) !== JSON.stringify(state.overview?.alerts);
    state.overview = ov;
    if (alertsChanged && state.tab === 'overview' && $('#overview-alert-slot')) refreshOverviewAlertSlot();
    updateChrome();
    if (state.tab === 'overview' && ($('#initial-loading') || !$('#pf-overview'))) {
      requestBackgroundRender('overview');
    }
    return true;
  }

  function loadWorkspaceRoutes(force = false) {
    if (state.routesRequest) return state.routesRequest;
    if (!force && Date.now() - state.monitorFetch < 15000) return;
    state.monitorFetch = Date.now();
    state.routesRequest = apiGet('/api/monitor').then(result => {
      if (!result?.devices) throw new Error('missing devices');
      state.monitor = result;
      state.routesFailed = false;
    }).catch(() => { state.routesFailed = true; }).finally(() => {
      state.routesRequest = null;
      const panel = $('.workspace-routes');
      if (panel && holdBackgroundRender()) {
        backgroundTab = state.tab;
      } else if (panel) {
        panel.outerHTML = renderWorkspaceRoutes();
        renderIcons();
        bindWorkspaceRoutes();
      }
    });
    return state.routesRequest;
  }

  async function loadNetworkHub() {
    const latest = beginRead('network-hub');
    const result = await apiGet('/api/network-hub').catch(() => null);
    if (!latest()) return;
    state.networkReadFailed = !result?.ok;
    if (result?.ok) state.networkHub = result;
  }

  let transferRequest;
  function loadTransferHistory() {
    const { link, period, start, end } = state.transferRange;
    const query = historyQuery(period, { start, end });
    query.set('link', link);
    const path = '/api/network/history?' + query;
    if (transferRequest?.path === path) return transferRequest.promise;
    const latest = beginRead('transfer-history');
    const promise = apiGet(path).catch(() => null).then(result => {
      if (!latest()) return;
      state.transferLoading = false;
      state.transferReadFailed = !result?.ok;
      if (result?.ok) state.transferHistory = result;
    }).finally(() => {
      if (transferRequest?.path === path && latest()) transferRequest = null;
    });
    transferRequest = { path, promise };
    return promise;
  }

  async function loadHardwareHistory(host, period) {
    if (!host || !period || period === 'live') {
      window.FleetCharts?.mountFleet(state);
      return;
    }
    const r = await apiGet(`/api/hardware/history?host=${encodeURIComponent(host)}&period=${encodeURIComponent(period)}`).catch(() => null);
    if (r?.ok) state.hwHistory[`${host}:${period}`] = r;
    window.FleetCharts?.mountFleet(state);
  }

  async function loadSleeplessHistory() {
    const latest = beginRead('sleepless-history');
    const r = await apiGet('/api/sleepless/history?' + historyQuery(state.sleepHistoryRange.period, state.sleepHistoryRange)).catch(() => null);
    if (!latest()) return;
    state.sleepHistoryFailed = !r?.ok;
    if (r?.ok) state.sleepHistory = r;
    updateSleeplessControls();
  }

  async function loadLedgerHistory() {
    const latest = beginRead('ledger-history');
    const r = await apiGet('/api/ledger/history?' + historyQuery(state.ledgerRange.period, state.ledgerRange)).catch(() => null);
    if (!latest()) return;
    state.ledgerHistoryFailed = !r?.ok;
    if (r?.ok) state.ledgerHistory = r;
  }

  async function changeHistoryRange(scope, period, start, end) {
    if (scope === 'transfer') {
      state.historyCustomOpen.delete(scope);
      state.transferRange = { ...state.transferRange, period, start, end };
      state.transferLoading = true;
      state.transferReadFailed = false;
      renderCurrentTab();
      await loadTransferHistory();
      requestBackgroundRender('fleet');
    } else if (scope === 'monitor') {
      state.historyCustomOpen.delete(scope);
      Object.assign(state.monitorFilters, { period, start, end });
      renderCurrentTab();
    } else if (scope === 'sleep') {
      state.historyCustomOpen.delete(scope);
      state.sleepHistoryRange = { period, start, end };
      state.sleepHistory = null;
      state.sleepHistoryFailed = false;
      renderCurrentTab();
      await loadSleeplessHistory();
    } else if (scope === 'ledger') {
      state.historyCustomOpen.delete(scope);
      state.ledgerRange = { period, start, end };
      state.ledgerHistory = null;
      state.ledgerHistoryFailed = false;
      renderCurrentTab();
      await loadLedgerHistory();
      requestBackgroundRender('billing-ledger');
    } else if (scope === 'usage') {
      const request = ++usagePeriodRead;
      try {
        const r = await apiGet('/api/magpie/analytics?' + historyQuery(period, { start, end }));
        if (!r?.ok) throw new Error('invalid_usage_range');
        if (request !== usagePeriodRead || state.tab !== 'gw-usage') return;
        state.historyCustomOpen.delete(scope);
        state.usageRange = { start, end };
        state.usagePeriod = period;
        state.usageSelectedSlot = -1;
        state.usageSelectedCell = null;
        updateUsageAnalytics(r);
        renderCurrentTab();
      } catch {
        if (request === usagePeriodRead && state.tab === 'gw-usage') toast('用量读取失败，已保留当前时段', 'err');
      }
    }
  }

  async function loadFanState(hosts) {
    if (!hosts.length) return;
    const reads = hosts.map(host => [host, beginRead(`fan:${host}`)]);
    const result = await apiGet('/api/fan/state').catch(() => null);
    if (!result?.ok) return;
    for (const [host, latest] of reads) {
      if (latest() && result[host]) {
        state.fanState = { ...(state.fanState || {}), ok: true, [host]: result[host] };
      }
    }
  }

  async function scanNearbyWifi(host, manual = false) {
    const slot = host === 'book' ? 'wifiScanBook' : 'wifiScanMini';
    const loading = slot + 'Loading';
    const latest = beginRead(`wifi:${host}`);
    state[loading] = true;
    const result = manual
      ? await apiPost('/api/actions/wifi-scan', { host })
      : await apiGet('/api/network/scan-wifi?host=' + host).catch(() => null);
    if (!latest()) return;
    state[loading] = false;
    if (result?.ok) state[slot] = result.networks || [];
    requestBackgroundRender('fleet');
    return result;
  }

  async function loadTabData(tab) {
    const latest = beginRead(`tab:${tab}`);
    try {
      await readTabData(tab, latest);
    } catch (error) {
      if (latest()) throw error;
    }
    return latest();
  }

  async function loadPortAudit() {
    const latest = beginRead('port-audit');
    const audit = await apiGet('/api/port-audit').catch(() => ({ ok: false }));
    if (!latest()) return;
    state.portAudit = audit;
    if (state.tab === 'projects') requestBackgroundRender('projects');
  }

  async function readTabData(tab, latest) {
    if (tab === 'workbenches') return loadWorkbenchOverview();
    if (tab === 'overview') return loadWorkbenchOverview(45000);
    if (tab === 'monitor') {
      if (!state.monitor || Date.now() - state.monitorFetch >= 15000) {
        const result = await apiGet('/api/monitor');
        if (!latest()) return;
        state.monitorFetch = Date.now();
        state.monitor = result;
      }
    } else if (tab === 'fleet') {
      await Promise.all([
        loadNetworkHub(),
        loadTransferHistory(),
        loadSleeplessHistory(),
        loadFanState(['book', 'mini'].filter(host => !state.fanBusyHosts.has(host))),
        apiGet('/api/night-quiet').then((r) => { if (r?.ok) state.nightQuiet = r; }).catch(() => null),
      ]);
      if (!latest()) return;
      if (!state.wifiScanBook && !state.wifiScanBookLoading) void scanNearbyWifi('book');
      if (!state.wifiScanMini && !state.wifiScanMiniLoading) void scanNearbyWifi('mini');
    } else if (tab === 'otp') {
      const data = await apiGet('/api/otp/status');
      if (!latest()) return;
      state.otpStatus = data;
      const navOtp = $('#nav-otp-state');
      if (navOtp) navOtp.textContent = data?.legacy?.conflict ? '待接管' : (data?.active_guard ? '已接管' : '');
    } else if (tab === 'login-hub') {
      const data = await apiGet('/api/login-hub');
      if (!latest()) return;
      state.loginHub = data;
      const badge = $('#nav-login-count');
      if (badge) badge.textContent = state.loginHub?.attention_count ? `${state.loginHub.attention_count}` : '';
    } else if (tab === 'billing-ledger') {
      const qs = new URLSearchParams();
      if (state.ledgerMonth) qs.set('month', state.ledgerMonth);
      if (state.ledgerMethodFilter) qs.set('method', state.ledgerMethodFilter);
      if (state.ledgerCatFilter) qs.set('category', state.ledgerCatFilter);
      if (state.ledgerQuery) qs.set('query', state.ledgerQuery);
      const [bh, ld] = await Promise.all([
        apiGet('/api/billing/hub'),
        apiGet('/api/ledger' + (qs.toString() ? `?${qs.toString()}` : '')),
        state.billingSubtab === 'ledger' ? loadLedgerHistory() : null,
      ]);
      if (!latest()) return;
      state.billingHub = bh;
      state.ledger = ld;
      const navBill = $('#nav-billing-alerts');
      if (navBill) {
        const cnt = Number(bh?.summary?.alert_count || 0);
        navBill.textContent = cnt > 0 ? `${cnt}预警` : '';
        navBill.className = `ccs-nav-pill ${cnt > 0 ? 'warn' : ''}`;
      }
    } else if (tab === 'bitwarden') {
      const status = await apiGet('/api/bitwarden/status');
      if (!latest()) return;
      state.bwStatus = status;
      const bwBadge = $('#nav-bw-state');
      if (bwBadge) bwBadge.textContent = state.bwStatus?.unlocked ? '已解锁' : '';
      if (state.bwStatus?.unlocked) {
        await loadBitwardenItems(false);
      } else {
        state.bwVault = null;
      }
    } else if (tab === 'gw-benchmarks') {
      const day = state.benchmarkDay;
      const revision = desktopScenarioRevision;
      const latestMagpie = beginRead('magpie');
      const [data, bw, ccs, uw, sb] = await Promise.all([
        apiGet('/api/model-benchmarks' + (day ? '?day=' + encodeURIComponent(day) : '')),
        apiGet('/api/benchmark-watch').catch(() => null),
        apiGet('/api/magpie').catch(() => state.magpie),
        apiGet('/api/upstream-watch').catch(() => null),
        apiGet('/api/sync-bus').catch(() => null),
      ]);
      if (!latest()) return;
      if (bw) state.benchmarkWatch = bw;
      if (latestMagpie() && ccs) state.magpie = { ...state.magpie, ...ccs };
      if (uw) state.upstreamWatch = uw;
      if (sb) state.syncBus = sb;
      if (day === state.benchmarkDay) {
        const current = state.modelBenchmarks?.failover?.desktop;
        // A poll started before the save can return the previous default after the receipt.
        if (current && data.failover?.desktop && (savingDesktopScenario || revision !== desktopScenarioRevision)) {
          data.failover.desktop.default_scenario = current.default_scenario;
        }
        state.modelBenchmarks = data;
      }
    } else if (tab === 'gw-skills') {
      const [book, mini] = await Promise.all([
        apiGet('/api/skills/book'),
        apiGet('/api/skills/mini').catch(() => ({ ok: false })),
      ]);
      if (!latest()) return;
      state.bookSkills = book;
      state.miniSkills = mini?.ok && Array.isArray(mini.rows) ? mini : { ok: false };
    } else if (tab === 'gw-verification') {
      // The panel fetches its chosen period and cancels stale reads on unmount.
      return latest();
    } else if (tab.startsWith('gw-')) {
      const usagePeriod = state.usagePeriod;
      const usageRead = usagePeriodRead;
      const latestMagpie = beginRead('magpie');
      const reqs = [apiGet('/api/magpie'), apiGet('/api/magpie/state').catch(() => null)];
      if (tab === 'gw-usage') reqs.push(apiGet('/api/magpie/analytics?' + historyQuery(usagePeriod, state.usageRange)));
      else if (tab === 'gw-providers') reqs.push(apiGet('/api/magpie/analytics?period=today&limit=30').catch(() => state.ccsAnalytics));
      else reqs.push(Promise.resolve(state.ccsAnalytics));
      if (tab === 'gw-logs' || tab === 'gw-usage' || tab === 'gw-providers') {
        reqs.push(
          tab === 'gw-logs' || tab === 'gw-usage'
            ? apiGet('/api/magpie/logs?limit=80')
            : apiGet('/api/magpie/logs?limit=40').catch(() => state.ccsLogs),
          apiGet('/api/gateway-engine').catch(() => ({ ok: false })),
        );
      } else {
        reqs.push(Promise.resolve(state.ccsLogs), Promise.resolve(state.gatewayEngine));
      }
      if (tab === 'gw-usage' && state.usageView === 'monitor' && (!state.monitor || Date.now() - state.monitorFetch >= 15000)) {
        reqs.push(apiGet('/api/monitor').catch(() => state.monitor));
      } else {
        reqs.push(Promise.resolve(state.monitor));
      }
      if (tab === 'gw-mcp') {
        apiGet('/api/dispatch/state').then(r => {
          if (!r?.ok || !latest()) return;
          state.dispatchState = r;
          requestBackgroundRender(tab);
        }).catch(() => null);
      }
      const [c, mp, a, lg, g, mon] = await Promise.all(reqs);
      if (!latest()) return;
      if (latestMagpie()) state.magpie = { ...state.magpie, ...c, ...mp };
      if (a && tab === 'gw-usage' && usagePeriod === state.usagePeriod && usageRead === usagePeriodRead) updateUsageAnalytics(a);
      else if (a && tab === 'gw-providers') state.ccsAnalytics = a;
      if (lg) state.ccsLogs = lg;
      if (g) state.gatewayEngine = g;
      if (mon && mon !== state.monitor) { state.monitor = mon; state.monitorFetch = Date.now(); }
      updateChrome();
    } else if (tab === 'data-hub') {
      const [ov, au, ds] = await Promise.all([
        state.overview ? Promise.resolve(state.overview) : apiGet('/api/overview').catch(() => null),
        apiGet('/api/automations').catch(() => null),
        apiGet('/api/dispatch/state').catch(() => null),
      ]);
      if (!latest()) return;
      if (ov?.ok) state.overview = ov;
      if (au?.ok) state.automations = au;
      if (ds?.ok) state.dispatchState = ds;
      return true;
    } else if (tab === 'automations') {
      const data = await apiGet('/api/automations');
      if (latest()) state.automations = data;
    } else if (tab === 'agents') {
      if (state.agentsSubView === 'assistant') return;
      const [ag, sb, lk, sa, hi, thermal] = await Promise.all([
        apiGet('/api/agents'),
        apiGet('/api/sync-bus').catch(() => null),
        apiGet('/api/agent-locks').catch(() => null),
        apiGet('/api/super-agent/status').catch(() => null),
        apiGet('/api/hermes-incidents').catch(() => null),
        apiGet('/api/thermal-dispatch').catch(() => null),
      ]);
      if (!latest()) return;
      state.agents = ag;
      state.syncBus = sb;
      if (lk) state.agentLocks = lk;
      if (sa) state.superAgentStatus = sa;
      if (hi?.ok) state.hermesIncidents = hi;
      state.thermalDispatch = thermal;
    } else if (tab === 'projects') {
      const pr = await apiGet('/api/ports');
      if (!latest()) return;
      state.ports = pr;
      void loadPortAudit();
    } else if (tab === 'cleanup') {
      const [mp, mpState, bh, ld, pj, au] = await Promise.all([
        apiGet('/api/magpie').catch(() => state.magpie),
        apiGet('/api/magpie/state').catch(() => null),
        apiGet('/api/billing/hub').catch(() => state.billingHub),
        apiGet('/api/ledger' + (state.ledgerMonth ? `?month=${encodeURIComponent(state.ledgerMonth)}` : '')).catch(() => state.ledger),
        apiGet('/api/projects').catch(() => ({ projects: state.projects || [] })),
        apiGet('/api/automations').catch(() => state.automations),
      ]);
      if (!latest()) return;
      if (mp) state.magpie = { ...state.magpie, ...mp, ...(mpState || {}) };
      if (bh?.ok) state.billingHub = bh;
      if (ld?.ok) state.ledger = ld;
      if (Array.isArray(pj?.projects)) state.projects = pj.projects;
      if (au?.ok) state.automations = au;
    }
  }

  const rememberedFolds = new Map();

  function rememberDetails(main, tab) {
    const seen = new Map();
    main.querySelectorAll('details').forEach(details => {
      const summary = details.querySelector(':scope > summary');
      if (!summary) return;
      const label = details.dataset.fold || details.id || summary.textContent.replace(/\d+(?:[.,]\d+)*/g, '#').trim();
      const occurrence = seen.get(label) || 0;
      seen.set(label, occurrence + 1);
      const key = `${tab}:${label}:${occurrence}`;
      if (rememberedFolds.has(key)) details.open = rememberedFolds.get(key);
      details.addEventListener('toggle', () => {
        if (details.isConnected) rememberedFolds.set(key, details.open);
      });
      summary.addEventListener('click', () => queueMicrotask(() => rememberedFolds.set(key, details.open)));
    });
  }

  let lastRenderedTab = '';
  let lastRenderedMarkup = '';
  let lastBenchmarkSnapshot = null;

  function renderCurrentTab(opts = null) {
    const main = $('#main-content');
    if (!main) return;
    const isBackground = Boolean(opts && opts.background);
    const tabChanged = lastRenderedTab !== state.tab;
    if (backgroundTab === state.tab) backgroundTab = null;
    const domainByTab = {
      overview: 'hub', 'data-hub': 'hub', workbenches: 'hub',
      fleet: 'fleet',
      'gw-providers': 'gateway', 'gw-suppliers': 'gateway', 'gw-verification': 'gateway', 'gw-logs': 'gateway', 'gw-usage': 'gateway', 'gw-benchmarks': 'gateway', 'gw-pricing': 'gateway', monitor: 'gateway',
      'gw-mcp': 'agents', agents: 'agents', automations: 'agents', 'gw-skills': 'agents',
      'billing-ledger': 'assets', 'login-hub': 'assets', bitwarden: 'assets', otp: 'assets',
      projects: 'projects', cleanup: 'projects',
    };
    const activeDomain = domainByTab[state.tab] || '';
    $$('.ccs-nav-item, .mnav-item').forEach((b) => {
      const isMobile = b.classList.contains('mnav-item');
      const isMoreMobile = b.id === 'btn-mobile-more' && (activeDomain === 'assets' || activeDomain === 'projects');
      const isDomainMatch = Boolean(activeDomain && b.dataset.domain === activeDomain);
      b.classList.toggle('active', isMobile ? (isDomainMatch || isMoreMobile) : (b.dataset.tab === state.tab || isDomainMatch));
    });
    let nextMarkup = '';
    if (state.tab === 'overview') nextMarkup = renderOverview();
    else if (state.tab === 'data-hub') {
      const hubSub = `<nav class="domain-subbar" aria-label="主域子页签">
        <button type="button" class="domain-sub-btn" data-jump-tab="overview"><i data-lucide="layout-grid"></i><span>运行总览</span></button>
        <button type="button" class="domain-sub-btn" data-jump-tab="workbenches"><i data-lucide="panels-top-left"></i><span>全局工作台</span></button>
        <button type="button" class="domain-sub-btn active" data-jump-tab="data-hub"><i data-lucide="database"></i><span>数据中台</span></button>
      </nav>`;
      nextMarkup = window.FleetDataHub ? (hubSub + window.FleetDataHub.render(state)) : (hubSub + '<div class="loading-state">正在加载数据中台…</div>');
    }
    else if (state.tab === 'workbenches') nextMarkup = renderWorkbenchOverview();
    else if (state.tab === 'fleet') nextMarkup = renderFleet();
    else if (state.tab === 'login-hub') nextMarkup = renderLoginHub();
    else if (state.tab === 'billing-ledger') nextMarkup = renderBillingLedger();
    else if (state.tab === 'bitwarden') nextMarkup = renderBitwarden();
    else if (state.tab === 'otp') nextMarkup = renderOtpAutomator();
    else if (state.tab === 'monitor') nextMarkup = renderMonitor();
    else if (state.tab === 'gw-benchmarks') nextMarkup = renderModelBenchmarks();
    else if (state.tab === 'gw-verification') {
      nextMarkup = pageHeader('scan-search', '模型网关') + '<div class="ccs-body">' +
        (window.FleetRouteVerification?.render?.() || '<div class="loading-state">路由核对组件未加载，请刷新页面。</div>') + '</div>';
    }
    else if (state.tab.startsWith('gw-')) nextMarkup = renderGateway(state.tab.slice(3));
    else if (state.tab === 'automations') nextMarkup = renderAutomations();
    else if (state.tab === 'agents') nextMarkup = renderAgents();
    else if (state.tab === 'cleanup') nextMarkup = renderCleanupCenter();
    else if (state.tab === 'projects') nextMarkup = renderProjects();

    // Chart modules mount after the shell renders. Identical shell HTML can carry a new data set.
    const benchmarkChanged = state.tab === 'gw-benchmarks' && state.modelBenchmarks !== lastBenchmarkSnapshot;
    if (isBackground && !tabChanged && !benchmarkChanged && nextMarkup === lastRenderedMarkup) {
      if (state.tab === 'gw-providers') {
        window.FleetVisualHub?.mountGatewaySankey(state, currentRouteActivity(state.magpie));
      }
      updateSleeplessControls();
      return;
    }
    const wrap = $('.ccs-main-wrap');
    const savedScroll = wrap ? wrap.scrollTop : 0;
    if (lastRenderedTab === 'gw-verification') window.FleetRouteVerification?.unmount?.();
    const existingAssistant = $('#pa-hermes-hub-card', main);
    main.innerHTML = nextMarkup;
    const assistant = $('#pa-hermes-hub-card', main);
    if (assistant && existingAssistant) assistant.replaceWith(existingAssistant);
    window.FleetAssistant?.mount(assistant && (existingAssistant || assistant));
    lastRenderedTab = state.tab;
    lastRenderedMarkup = nextMarkup;
    lastBenchmarkSnapshot = state.tab === 'gw-benchmarks' ? state.modelBenchmarks : null;
    if (tabChanged) {
      if (wrap) wrap.scrollTop = 0;
      main.classList.remove('fc-view-enter');
      void main.offsetWidth;
      main.classList.add('fc-view-enter');
    } else if (isBackground && wrap) {
      wrap.scrollTop = savedScroll;
    }

    if (state.tab === 'gw-verification') {
      window.FleetModelEvaluation.disconnect();
      window.FleetRouteVerification?.mount?.({apiGet});
    } else if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'routing') {
      window.FleetModelEvaluation.disconnect();
      window.FleetModelStudio?.mountRoutingLadders($('#routing-failover-ladders'), state.modelBenchmarks, esc, aiBrandIcon);
    } else if (state.tab === 'data-hub') {
      window.FleetModelEvaluation.disconnect();
      window.FleetDataHub?.mount({
        rerender: () => renderCurrentTab(),
        jumpTab: (t) => { if (VALID_TABS.has(t)) switchTab(t); },
        refresh: async () => {
          await Promise.all([loadOverview(), loadTabData('data-hub')]);
          if (state.tab === 'data-hub') renderCurrentTab();
        },
      });
    } else if (state.tab === 'gw-mcp') {
      window.FleetDispatchCenter?.mountLines();
    } else if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'agents') {
      window.FleetModelEvaluation.disconnect();
      window.FleetBenchBoard?.agentsBoard($('#bench-agents'), state.modelBenchmarks);
    } else if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'studio') {
      window.FleetModelEvaluation.disconnect();
      window.FleetModelStudio?.mountStudio($('#personal-benchmark-studio'), state.modelBenchmarks, esc, aiBrandIcon);
    } else if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'work') {
      window.FleetModelEvaluation.mountWork($('#work-benchmark-evidence'), state.modelBenchmarks, esc, aiBrandIcon);
    } else if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'public') {
      window.FleetBenchBoard?.modelBoard($('#bench-board'), state.modelBenchmarks, aiBrandIcon);
      window.FleetModelEvaluation.mountPublic($('#work-benchmark-evidence'), state.modelBenchmarks, state.benchmarkFilter, esc, aiBrandIcon);
    } else if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'local') {
      window.FleetModelEvaluation.mount($('#model-evaluation'), state.modelBenchmarks?.evaluation, esc, aiBrandIcon,
        state.modelBenchmarks?.failover?.client?.model);
    } else {
      window.FleetModelEvaluation.disconnect();
    }
    rememberDetails(main, state.tab);
    renderIcons();
    bindStageEvents();
    updateOverviewReadings();
    updateSleeplessControls();
    bindWorkspaceRoutes();
    bindButtonFeedback(main);
    mountTabParticleFlows();
    $$('[data-fleet-sub]').forEach((b) => {
      b.onclick = () => { state.fleetSubView = b.dataset.fleetSub; renderCurrentTab(); };
    });
    $$('[data-hw-metric]').forEach((b) => {
      b.onclick = () => {
        const [host, metric] = String(b.dataset.hwMetric || '').split(':');
        if (!host || !metric) return;
        if (!state.fleetChartMetric) state.fleetChartMetric = { book: 'cpu', mini: 'cpu' };
        state.fleetChartMetric[host] = metric;
        $$(`[data-hw-metric^="${host}:"]`).forEach((btn) => btn.classList.toggle('active', btn === b));
        const elR = $(`[data-hw-readout="${host}"]`);
        if (elR) {
          const ov = state.overview || {};
          const hwObj = host === 'mini' ? ((ov.mini?.online ? ov.mini : ov.mini?.last_known)?.hardware || {}) : (ov.book?.hardware || {});
          const trObj = (ov.traffic && ov.traffic[host]) || {};
          const fmtMbLocal = (mb) => { const v = Number(mb || 0); return v >= 1024 ? `${(v / 1024).toFixed(1)} GB` : `${Math.round(v)} MB`; };
          if (metric === 'net') elR.innerHTML = `<span class="mono" data-live-rate="${host}">↓${trObj.rx_kbps ?? '--'} / ↑${trObj.tx_kbps ?? '--'} KB/s</span> · 今日 ↓${fmtMbLocal(trObj.today_rx_mb)} / ↑${fmtMbLocal(trObj.today_tx_mb)}`;
          else if (metric === 'temp') elR.innerHTML = `最新 <strong class="mono">${Number.isFinite(hwObj.temperature_c) ? `${hwObj.temperature_c} °C` : '未采集'}</strong>`;
          else if (metric === 'fan') {
            const fPct = fanRpmToPct(hwObj.fan_rpm, host, state.fanState?.[host]);
            elR.innerHTML = `当前 <strong class="mono">${fPct != null ? `${fPct}%` : '未采集'}</strong>`;
          } else elR.innerHTML = `当前 <strong class="mono">${hwObj.cpu_pct ?? '--'}%</strong>`;
        }
        window.FleetCharts?.mountFleet(state);
      };
    });
    $$('[data-hw-period]').forEach((b) => {
      b.onclick = () => {
        const [host, period] = String(b.dataset.hwPeriod || '').split(':');
        if (!host || !period) return;
        if (!state.fleetChartPeriod) state.fleetChartPeriod = { book: 'live', mini: 'live' };
        state.fleetChartPeriod[host] = period;
        $$(`[data-hw-period^="${host}:"]`).forEach((btn) => btn.classList.toggle('active', btn === b));
        if (period === 'live') {
          window.FleetCharts?.mountFleet(state);
        } else {
          void loadHardwareHistory(host, period);
        }
      };
    });
    $$('[data-agents-sub]').forEach((b) => {
      b.onclick = async () => {
        const wasAssistant = state.agentsSubView === 'assistant';
        state.agentsSubView = b.dataset.agentsSub;
        renderCurrentTab();
        if (wasAssistant && state.agentsSubView !== 'assistant') {
          try {
            if (await loadTabData('agents') && state.tab === 'agents') requestBackgroundRender('agents');
          } catch {
            if (state.tab === 'agents') {
              state.agentsSubView = 'assistant';
              renderCurrentTab();
              toast('智能体状态读取失败，请稍后重试', 'err');
            }
          }
        }
        if (state.tab === 'agents') $('[data-agents-sub][aria-pressed="true"]')?.focus({ preventScroll: true });
      };
    });
    requestAnimationFrame(() => {
      if (state.tab === 'fleet') {
        window.FleetCharts?.mountFleet(state);
        if (window.FleetTvTelemetry && document.getElementById('tv-fleet-telemetry')) {
          const bHwInit = state.overview?.book?.hardware || {};
          const mHwInit = state.overview?.mini?.hardware || {};
          const cTrInit = state.overview?.traffic?.combined || {};
          window.FleetTvTelemetry.mount(document.getElementById('tv-fleet-telemetry'), {
            bookCpu: bHwInit.cpu_pct,
            miniCpu: mHwInit.cpu_pct,
            bookTemp: bHwInit.temperature_c,
            miniTemp: mHwInit.temperature_c,
            netDown: Number(cTrInit.down_bps || 0) / 1024,
            netUp: Number(cTrInit.up_bps || 0) / 1024,
          });
        }
      }
      else if (state.tab === 'agents') window.FleetCharts?.mountAgents(state);
      else if (state.tab === 'automations') window.FleetCharts?.mountAutomations(state);
      else if (state.tab === 'billing-ledger') window.FleetCharts?.mountLedger(state);
      else if (state.tab === 'gw-usage') window.FleetCharts?.mountUsageTrend(state);
      else if (state.tab === 'overview') window.FleetVisualHub?.mountOverview(state);
      else if (state.tab === 'workbenches') window.FleetVisualHub?.mountWorkbenches(state);
      else if (state.tab === 'gw-providers') window.FleetVisualHub?.mountGatewaySankey(state, currentRouteActivity(state.magpie));
      else if (state.tab === 'gw-logs') window.FleetVisualHub?.mountGatewayLogs(state);
      else if (state.tab === 'gw-skills') {
        window.FleetVisualHub?.mountSkillsTreemap(state, (scopeKey) => {
          state.skillFilter = scopeKey;
          state.skillPage = 0;
          renderCurrentTab();
        });
      } else if (state.tab === 'login-hub') window.FleetVisualHub?.mountLoginHub(state);

      else if (state.tab === 'projects') window.FleetVisualHub?.mountProjects(state);
    });
  }

  const clickTarget = 'button,a[href],summary,input,textarea,select,[role="button"],[data-node-id],[data-expand-auto],[data-open-project]';
  const activePointers = new Set();
  const feedbackHandlers = new WeakSet();
  let backgroundTab = null, activeActions = 0, keyPress = false, navigationRevision = 0;

  function holdBackgroundRender() {
    const main = $('#main-content');
    if (activePointers.size || keyPress || activeActions || pendingPosts.size) return true;
    const focused = document.activeElement;
    if (main?.contains(focused) && (focused.matches('input,textarea,[contenteditable="true"]') ||
      (globalThis.CSS?.supports('selector(select:open)') && focused.matches('select:open')))) return true;
    return Boolean(main?.querySelector('#ccs-add-form[open],#ccs-harness-form:not(.hidden),#mcp-add-form:not(.hidden),#price-add-form:not(.hidden)') ||
      (state.tab === 'fleet' && state.wifiPwdTarget) ||
      (state.tab === 'billing-ledger' && (state.billingAddOpen || state.billingEditId)));
  }

  function requestBackgroundRender(tab) {
    if (tab !== state.tab) return;
    if (holdBackgroundRender()) backgroundTab = tab;
    else renderCurrentTab({ background: true });
  }

  function queueBackgroundRender() {
    if (matrixUpdatePending && !activePointers.size && !keyPress) {
      matrixUpdatePending = false;
      if (state.tab === 'overview') updateOverviewReadings();
    }
    if (backgroundTab !== state.tab) return;
    setTimeout(() => {
      if (backgroundTab === state.tab && !holdBackgroundRender()) renderCurrentTab({ background: true });
    }, 0);
  }

  function bindButtonFeedback(root) {
    root?.querySelectorAll?.('button').forEach(button => {
      const handler = button.onclick;
      if (!handler || feedbackHandlers.has(handler)) return;
      button.onclick = function (event) {
        if (button.hasAttribute('data-action-pending')) return;
        let result;
        try {
          result = handler.call(button, event);
        } catch {
          toast('操作未完成，请核对当前页面后重试', 'err');
          return;
        }
        if (!result?.then) {
          queueBackgroundRender();
          return result;
        }
        activeActions++;
        button.setAttribute('data-action-pending', '');
        button.setAttribute('aria-busy', 'true');
        return result.catch(() => toast('操作未完成，未能读取最新状态', 'err')).finally(() => {
          button.removeAttribute('data-action-pending');
          button.removeAttribute('aria-busy');
          activeActions--;
          queueBackgroundRender();
        });
      };
      feedbackHandlers.add(button.onclick);
    });
  }

  function bindLiveSearch(selector, field, onEdit) {
    const input = $(selector);
    if (!input) return;
    const search = (event) => {
      if (event.isComposing || state[field] === input.value) return;
      const { selectionStart, selectionEnd, selectionDirection } = input;
      state[field] = input.value;
      onEdit?.();
      renderCurrentTab();
      const next = $(selector);
      next?.focus({ preventScroll: true });
      if (next && selectionStart != null) next.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
    };
    input.oninput = search;
    input.oncompositionend = search;
  }

  function bindWorkspaceRoutes() {
    const refresh = $('[data-wr-refresh]');
    if (refresh) refresh.onclick = refreshWorkspaceRoutes;
    $$('.workspace-routes details[data-wr-key]').forEach(detail => {
      detail.ontoggle = () => {
        if (!detail.isConnected) return;
        if (detail.open) state.routeOpen.add(detail.dataset.wrKey);
        else state.routeOpen.delete(detail.dataset.wrKey);
      };
    });
  }

  async function refreshWorkspaceRoutes() {
    if (state.routesRefreshing) return false;
    state.routesRefreshing = true;
    const refresh = $('[data-wr-refresh]');
    if (refresh) refresh.disabled = true;
    try {
      await state.routesRequest;
      if (!await confirmedPost('/api/actions/refresh', {})) return false;
      await loadWorkspaceRoutes(true);
      if (state.routesFailed) toast('路由读取失败，已保留最近一次数据', 'err');
      return true;
    } finally {
      state.routesRefreshing = false;
      const current = $('[data-wr-refresh]');
      if (current) current.disabled = false;
    }
  }

  async function switchTab(tab) {
    if (tab === 'gateway') tab = 'gw-providers';
    if (tab === 'monitor') {
      state.usageView = 'monitor';
      tab = 'gw-usage';
    } else if (tab === 'gw-pricing') {
      state.benchmarkView = 'pricing';
      tab = 'gw-benchmarks';
    }
    if (!VALID_TABS.has(tab)) return;
    const revision = ++navigationRevision;
    $('#fleet-operation-confirm')?.close('cancel');
    if (tab !== 'overview') {
      stopFlowReads();
      state.overviewMode = 'services';
    }
    state.tab = tab;
    touchHardwareDetail();
    backgroundTab = null;
    const url = new URL(location.href);
    if (url.searchParams.has('tab') || url.searchParams.has('view')) {
      url.searchParams.set('tab',tab);
      if (tab === 'gw-benchmarks') url.searchParams.set('view',state.benchmarkView);
      else url.searchParams.delete('view');
      if (tab === 'gw-benchmarks' && state.benchmarkView === 'routing' && state.benchmarkDay) url.searchParams.set('day',state.benchmarkDay);
      else url.searchParams.delete('day');
      url.hash = '';
      history.replaceState(null,'',url);
    }
    localStorage.setItem('fc_tab_v7', tab);
    renderCurrentTab();
    try {
      const loaded = tab === 'overview' && !state.overview ? await loadOverview() : await loadTabData(tab);
      if (loaded !== false && revision === navigationRevision) requestBackgroundRender(tab);
    } catch (e) {
      if (revision === navigationRevision) toast(`加载失败：${e.message}`, 'err');
    }
  }

  async function refreshAll(background = false) {
    const tab = state.tab;
    const revision = navigationRevision;
    try {
      if (tab === 'workbenches') {
        if (await loadTabData(tab) && revision === navigationRevision) requestBackgroundRender(tab);
        return;
      }
      await loadOverview();
      const previousEvaluation = state.modelBenchmarks?.evaluation;
      const prior = state.modelBenchmarks;
      const publicRevision = data => data?.public?.revision + '|' +
        (data?.models || []).map(m => m.id + '/' + m.scopes.join(',') + '/' + m.scores).join('|');
      const workRevision = data => JSON.stringify([data?.ok, data?.work, data?.failover?.client?.model,
        data?.models?.map(({id, scopes, aliases}) => [id, scopes, aliases])]);
      const studioRevision = data => JSON.stringify([data?.ok, data?.edition, data?.studio?.as_of, data?.studio?.summary, data?.usage?.requests, data?.usage?.errors]);
      const previousPublic = prior && publicRevision(prior);
      if (state.tab === 'gw-benchmarks' && $('.ev-dialog[open]')) return;
      if (state.tab === 'bitwarden') { updateChrome(); return; }
      if (revision !== navigationRevision) return;
      if (!(await loadTabData(tab)) || revision !== navigationRevision) return;
      if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'agents' && prior?.edition && prior.edition === state.modelBenchmarks?.edition) return;
      if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'studio' && prior && studioRevision(prior) === studioRevision(state.modelBenchmarks)) return;
      if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'public' && previousPublic
          && previousPublic === publicRevision(state.modelBenchmarks)) return;
      if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'work' && workRevision(prior) === workRevision(state.modelBenchmarks)) return;
      if (state.tab === 'gw-benchmarks' && state.benchmarkView === 'local' && previousEvaluation
          && previousEvaluation.at === state.modelBenchmarks?.evaluation?.at
          && previousEvaluation.total === state.modelBenchmarks.evaluation.total) return;
      if (state.tab !== 'overview') {
        if (background && state.tab === 'fleet' && (state.fleetSubView || 'hardware') === 'hardware') {
          updateChrome();
          return;
        }
        if (background) requestBackgroundRender(tab);
        else renderCurrentTab();
      }
      else updateChrome();
    } catch {}
  }

  let cmdkReturnFocus = null;

  function closeCmdK(restoreFocus = false) {
    const modal = $('#cmdk-modal');
    const wasOpen = Boolean(modal && !modal.classList.contains('hidden'));
    if (modal) modal.classList.add('hidden');
    const target = cmdkReturnFocus;
    cmdkReturnFocus = null;
    if (restoreFocus && wasOpen && target && typeof target.focus === 'function') {
      try { target.focus(); } catch {}
    }
  }

  function toggleMobileSheet(open) {
    $('#mobile-more-sheet')?.classList.toggle('hidden', !open);
    $('#btn-mobile-more')?.setAttribute('aria-expanded', String(open));
  }

  function openAssistant() {
    state.agentsSubView = 'assistant';
    return switchTab('agents');
  }

  function openCmdK() {
    const modal = $('#cmdk-modal');
    if (modal && modal.classList.contains('hidden')) cmdkReturnFocus = document.activeElement || null;
    modal.classList.remove('hidden');
    const inp = $('#cmdk-input');
    inp.value = '';
    inp.focus();
    renderCmdK('');
    if (window.FleetV2Routes && Date.now() - workbenchReadAt > 45000) {
      void loadWorkbenchOverview(45000).then(() => {
        if (!modal.classList.contains('hidden') && document.activeElement === inp && inp.value.trim()) renderCmdK(inp.value);
      });
    }
  }

  function renderCmdK(q) {
    const keyword = (q || '').trim().toLowerCase();
    const terms = keyword.split(/\s+/);
    const matches = value => terms.every(term => value.toLowerCase().includes(term));
    const routes = window.FleetV2Routes;
    const pages = routes?.ROUTES || [...VALID_TABS].map(id => ({ id, label: id }));
    const items = pages.filter(route => matches(`${route.id} ${route.label} ${route.keywords || ''}`))
      .map(route => ({
        title: route.label, sub: '页面',
        run: () => route.id === 'workbenches' ? openWorkbench() : switchTab(route.id),
      }));
    if (keyword && matches('个人助理 Hermes Mini 助手 平台接入 分层任务')) {
      items.unshift({ title: 'Mini 个人助理', sub: '智能体', run: openAssistant });
    }
    if (keyword && matches('异常服务 故障 巡检 未监听')) {
      items.unshift({ title: '仅看异常服务', sub: '筛选', run: () => openWorkbench('abnormal') });
    }
    if (keyword && routes) {
      const rows = routes.workbenchRows(state.workbenches, state.workbenchReadFailed);
      const found = rows.filter(row => matches(`${row.name} ${serviceTitles[row.id] || ''} ${row.id} ${row.port || ''} ${workbenchHosts[row.host]} ${row.host} ${row.summary || ''}`));
      items.unshift(...found.map(row => ({
        title: row.name, sub: `${workbenchHosts[row.host]} · ${workbenchStates[row.status]}`, run: () => openWorkbench('all', row.id),
      })));
    }
    const box = $('#cmdk-results');
    box.innerHTML = items.map((it, i) => `<button type="button" class="cmdk-item" data-cmd-idx="${i}"><span>${esc(it.title)}</span><span class="chip">${esc(it.sub)}</span></button>`).join('') ||
      '<p class="cmdk-empty" role="status">没有匹配的页面或服务</p>';
    $$('[data-cmd-idx]', box).forEach((button, i) => {
      button.onclick = () => {
        closeCmdK();
        items[i].run();
        $('#main-content')?.focus?.({ preventScroll: true });
      };
    });
  }

  function cmdKey(event) {
    if (event.isComposing || event.keyCode === 229) return;
    const input = $('#cmdk-input');
    const results = $$('[data-cmd-idx]', $('#cmdk-results'));
    const index = results.indexOf(document.activeElement);
    if (event.key === 'Enter' && event.target === input && input.value.trim()) {
      event.preventDefault();
      results[0]?.click();
    } else if (['ArrowDown','ArrowUp','Tab'].includes(event.key)) {
      event.preventDefault();
      const back = event.key === 'ArrowUp' || (event.key === 'Tab' && event.shiftKey);
      const controls = [input, ...results];
      controls[(index + 1 + (back ? -1 : 1) + controls.length) % controls.length].focus();
    }
  }

  function initGlobalChrome() {
    window.addEventListener('pointerdown', (event) => {
      if (event.target.closest?.('#main-content,#inspector-drawer') && event.target.closest(clickTarget)) activePointers.add(event.pointerId);
    }, true);
    const releasePointer = (event) => {
      if (activePointers.has(event.pointerId)) setTimeout(() => {
        activePointers.delete(event.pointerId);
        queueBackgroundRender();
      }, 0);
    };
    window.addEventListener('pointerup', releasePointer, true);
    window.addEventListener('pointercancel', releasePointer, true);
    window.addEventListener('keydown', (event) => {
      if ((event.key === ' ' || event.key === 'Enter') &&
          event.target.closest?.('#main-content,#inspector-drawer') && event.target.closest(clickTarget)) keyPress = true;
    }, true);
    window.addEventListener('keyup', (event) => {
      if (keyPress && (event.key === ' ' || event.key === 'Enter')) setTimeout(() => {
        keyPress = false;
        queueBackgroundRender();
      }, 0);
    }, true);
    window.addEventListener('blur', () => {
      activePointers.clear();
      keyPress = false;
      queueBackgroundRender();
    });
    document.addEventListener('focusout', queueBackgroundRender);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        stopFlowReads();
        return;
      }
      if (state.tab === 'overview') {
        updateOverviewReadings();
        if (state.live) void loadOverview().catch(() => {});
      } else if (state.tab === 'workbenches') {
        requestBackgroundRender(state.tab);
        if (state.live && Date.now() - workbenchReadAt >= 45000) void refreshAll(true);
      }
    });
    document.documentElement.setAttribute('data-theme', state.theme);
    window.addEventListener('message', (e) => {
      if (e.origin !== 'http://127.0.0.1:20003' && e.origin !== 'http://localhost:20003') return;
      if (e.source === window.parent && e.data?.type === 'fleet:frame-check') {
        window.parent.postMessage({ type: 'fleet:frame-ready' }, e.origin);
      }
      if (e.data?.type === 'fleet:theme' && (e.data.scheme === 'light' || e.data.scheme === 'dark')) {
        state.theme = e.data.scheme;
        document.documentElement.setAttribute('data-theme', state.theme);
        mountTabParticleFlows?.();
        if (state.tab === 'fleet') window.FleetCharts?.mountFleet(state);
        else if (state.tab === 'agents') window.FleetCharts?.mountAgents(state);
      }
    });
    if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.cockpit) {
      document.body.classList.add('native-app');
      document.addEventListener('mousedown', (e) => {
        if (e.button !== 0) return;
        if (e.target.closest('button, input, select, textarea, a, [role="button"]')) return;
        if (e.target.closest('.ccs-brand-row, .ccs-header')) {
          window.webkit.messageHandlers.cockpit.postMessage({ action: 'drag' });
        }
      });
    }
    window.addEventListener('hashchange', () => {
      const h = (location.hash || '').replace(/^#/, '');
      const mapped = h === 'gateway' ? 'gw-providers' : h;
      if (VALID_TABS.has(mapped)) switchTab(mapped);
    });
    window.fleetNavigateTab = (tab) => {
      const mapped = tab === 'gateway' ? 'gw-providers' : tab;
      if (VALID_TABS.has(mapped)) return switchTab(mapped);
    };
    const initHash = (location.hash || '').replace(/^#/, '');
    if (VALID_TABS.has(initHash)) state.tab = initHash;
    $$('.ccs-nav-item, .mnav-item').forEach((b) => {
      b.onclick = () => {
        if (b.id === 'btn-mobile-more') {
          const sheet = $('#mobile-more-sheet');
          if (sheet) toggleMobileSheet(sheet.classList.contains('hidden'));
          return;
        }
        toggleMobileSheet(false);
        switchTab(b.dataset.tab);
      };
    });
    $$('[data-more-tab]').forEach((b) => {
      b.onclick = () => {
        toggleMobileSheet(false);
        switchTab(b.dataset.moreTab);
      };
    });
    if ($('#mobile-more-sheet')) {
      $('#mobile-more-sheet').onclick = (e) => {
        if (e.target.id === 'mobile-more-sheet') toggleMobileSheet(false);
      };
    }
    $('#btn-mobile-search')?.addEventListener('click', () => {
      toggleMobileSheet(false);
      $('#btn-mobile-more')?.focus({ preventScroll: true });
      openCmdK();
    });
    $('#btn-mobile-assistant')?.addEventListener('click', () => {
      toggleMobileSheet(false);
      void openAssistant();
    });
    $('#btn-cmdk-close')?.addEventListener('click', () => closeCmdK(true));
    $('#btn-sidebar-toggle').onclick = () => $('#app-shell').classList.toggle('collapsed');
    $('#btn-theme').onclick = () => {
      state.theme = state.theme === 'light' ? 'dark' : 'light';
      localStorage.setItem('fc_theme_v7', state.theme);
      document.documentElement.setAttribute('data-theme', state.theme);
      mountTabParticleFlows();
      if (state.tab === 'fleet') window.FleetCharts?.mountFleet(state);
      else if (state.tab === 'agents') window.FleetCharts?.mountAgents(state);
    };
    $('#btn-refresh').onclick = async () => {
      const tab = state.tab;
      const revision = navigationRevision;
      if (tab === 'workbenches') return refreshAll();
      const routesTab = ['gw-providers', 'agents'].includes(tab);
      if (!(routesTab ? await refreshWorkspaceRoutes() : await confirmedPost('/api/actions/refresh', {}))) return;
      try {
        await loadOverview();
        if (revision !== navigationRevision) return;
        const loaded = await loadTabData(tab);
        if (loaded === false || revision !== navigationRevision) return;
        requestBackgroundRender(tab);
        if (!routesTab || !state.routesFailed) toast('已刷新当前页面数据');
      } catch {
        if (revision === navigationRevision) toast('刷新请求已受理，读取页面数据失败', 'err');
      }
    };
    $('#btn-sleepless-quick').onclick = () => toggleSleeplessSession('sidebar');
    $('#btn-cmdk').onclick = openCmdK;
    $('#cmdk-input').oninput = (e) => { if (!e.isComposing) renderCmdK(e.target.value); };
    $('#cmdk-input').oncompositionend = (e) => renderCmdK(e.target.value);
    $('#cmdk-modal').onkeydown = cmdKey;
    $('#cmdk-modal').onclick = (e) => { if (e.target.id === 'cmdk-modal') closeCmdK(true); };
    $('#btn-guide').onclick = () => {
      $('#guide-body').innerHTML = `
        <div class="row-list">
          ${[
            ['查看设备', '总览对比两台 Mac 的 CPU、内存与温度。点设备看详情，点双机网速看网络。'],
            ['定位异常', '点服务巡检会优先筛出异常，再看待核验项。全局工作台可以按用途、设备和状态筛选。按需工具没有启动时不算异常。'],
            ['读数时间', '硬件读数随实时流更新。全局工作台和 GPT 剩余额度每 15 分钟采样，额度超时或越过重置时间后显示待核验。'],
            ['查看助理', '从任务与智能体进入个人助理，按需展开各平台连接和分层任务。手机可点「更多」直达。'],
            ['查找与跳转', '按 ⌘K 搜页面、服务名或端口，方向键选择，回车打开。手机点「更多」里的「搜索服务」。'],
            ['图谱与泳道', '在全系统信息流筛选分组或异常，点节点看上下游，切到泳道明细看完整状态。'],
          ].map(([title, text]) => `<div class="row-item"><div><strong>${title}</strong><div class="muted-sm">${text}</div></div></div>`).join('')}
        </div>
      `;
      $('#guide-modal').classList.remove('hidden');
    };
    $('#btn-guide-close').onclick = () => $('#guide-modal').classList.add('hidden');
    $('#guide-modal').onclick = (e) => { if (e.target.id === 'guide-modal') $('#guide-modal').classList.add('hidden'); };
    const closeTopoAddModal = () => $('#topo-add-modal')?.classList.add('hidden');
    if ($('#btn-topo-add-close')) $('#btn-topo-add-close').onclick = closeTopoAddModal;
    if ($('#topo-add-modal')) $('#topo-add-modal').onclick = (e) => { if (e.target.id === 'topo-add-modal') closeTopoAddModal(); };
    const LANE_META = {
      'lane-ai': {
        title: 'AI 开发与模型调用 · 接入新节点',
        cols: ['① 开发入口 / Harness', '② 统一模型网关', '③ 模型路由通道'],
      },
      'lane-msg': {
        title: '消息 · 收藏 · 情报 · 接入新数据源/任务',
        cols: ['① 消息与平台源', '② 采集 / 调度引擎', '③ 加工 / 过滤节点', '④ 归档与推送出口'],
      },
      'lane-infra': {
        title: '硬件与底座 · 接入新设备/服务',
        cols: ['① 终端与算力设备', '② 组网与隧道', '③ 基础设施服务', '④ 守护与监控出口'],
      },
    };
    window.openTopoAddModal = function openTopoAddModal(laneId = 'lane-msg') {
      const modal = $('#topo-add-modal');
      const body = $('#topo-add-body');
      const titleEl = $('#topo-add-title');
      if (!modal || !body) return;
      const reg = state.topologyRegistry || { items: [], hidden_ids: [], presets: {} };
      const lane = LANE_META[laneId] ? laneId : 'lane-msg';
      const meta = LANE_META[lane];
      const presets = (reg.presets && reg.presets[lane]) || [];
      const hiddenIds = Array.isArray(reg.hidden_ids) ? reg.hidden_ids : [];
      if (titleEl) titleEl.textContent = meta.title;

      let selectedPreset = presets[0] || { kind: 'custom', label: '', sub: '', col: 0, icon: '/assets/icons/magpie.png', tab: 'overview' };
      body.innerHTML = `
        <div class="muted-sm" style="margin-bottom:8px">点选下方模板可快速填入，也可以直接自定义名称、位置、接口地址或触发周期。</div>
        ${presets.length ? `<div class="topo-preset-bar" id="topo-preset-bar">
          ${presets.map((p, idx) => `<button type="button" class="topo-preset-chip" data-preset-idx="${idx}">${esc(p.label)}</button>`).join('')}
        </div>` : ''}
        <form id="topo-add-form" class="topo-form-grid">
          <div class="topo-field">
            <label for="topo-f-label">节点名称 *</label>
            <input id="topo-f-label" type="text" required maxlength="64" placeholder="例如：TikTok 收藏 / 新股票源" value="${esc(selectedPreset.label || '')}" />
          </div>
          <div class="topo-field">
            <label for="topo-f-col">所属阶段列</label>
            <select id="topo-f-col">
              ${meta.cols.map((c, idx) => `<option value="${idx}" ${idx === Number(selectedPreset.col || 0) ? 'selected' : ''}>${esc(c)}</option>`).join('')}
            </select>
          </div>
          <div class="topo-field topo-form-full">
            <label for="topo-f-sub">职责 / 说明</label>
            <input id="topo-f-sub" type="text" maxlength="96" placeholder="例如：视频抓取 + 自动转写" value="${esc(selectedPreset.sub || '')}" />
          </div>
          <div class="topo-field">
            <label for="topo-f-endpoint">接口 / 地址（可选）</label>
            <input id="topo-f-endpoint" type="text" maxlength="200" placeholder="https://... 或本地端口" />
          </div>
          <div class="topo-field">
            <label for="topo-f-schedule">触发方式 / 周期（可选）</label>
            <input id="topo-f-schedule" type="text" maxlength="64" placeholder="例如：消息触发 / 每日 22:00" />
          </div>
          <div class="topo-form-full" style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">
            <button type="button" class="btn" id="topo-f-cancel">取消</button>
            <button type="submit" class="btn primary" id="topo-f-submit">确认接入</button>
          </div>
        </form>
        ${hiddenIds.length ? `
          <div class="topo-hidden-list">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px">
              <span class="muted-sm">已隐藏的默认节点（${hiddenIds.length}）</span>
              <button type="button" class="btn sm" id="topo-restore-all">全部恢复</button>
            </div>
            <div class="topo-preset-bar">
              ${hiddenIds.map((hid) => `<button type="button" class="topo-preset-chip" data-restore-id="${esc(hid)}">恢复 ${esc(hid)}</button>`).join('')}
            </div>
          </div>
        ` : ''}
      `;

      body.querySelectorAll('[data-preset-idx]').forEach((btn) => {
        btn.onclick = () => {
          const p = presets[Number(btn.dataset.presetIdx)];
          if (!p) return;
          selectedPreset = p;
          $('#topo-f-label').value = p.label || '';
          $('#topo-f-sub').value = p.sub || '';
          const colSel = $('#topo-f-col');
          if (colSel && p.col !== undefined) colSel.value = String(Math.min(meta.cols.length - 1, Math.max(0, Number(p.col) || 0)));
        };
      });
      if ($('#topo-f-cancel')) $('#topo-f-cancel').onclick = closeTopoAddModal;
      if ($('#topo-restore-all')) {
        $('#topo-restore-all').onclick = async () => {
          const res = await confirmedPost('/api/topology/registry/restore', {});
          if (res?.registry) state.topologyRegistry = res.registry;
          toast('已恢复全部默认节点');
          closeTopoAddModal();
          renderCurrentTab();
        };
      }
      body.querySelectorAll('[data-restore-id]').forEach((btn) => {
        btn.onclick = async () => {
          const nid = btn.dataset.restoreId;
          const res = await confirmedPost('/api/topology/registry/restore', { id: nid });
          if (res?.registry) state.topologyRegistry = res.registry;
          toast(`已恢复节点 ${nid}`);
          closeTopoAddModal();
          renderCurrentTab();
        };
      });
      $('#topo-add-form').onsubmit = async (ev) => {
        ev.preventDefault();
        const payload = {
          lane,
          kind: selectedPreset.kind || 'custom',
          label: $('#topo-f-label').value.trim(),
          col: Number($('#topo-f-col').value || 0),
          sub: $('#topo-f-sub').value.trim() || '自定义接入节点',
          endpoint: $('#topo-f-endpoint').value.trim(),
          schedule: $('#topo-f-schedule').value.trim(),
          icon: selectedPreset.icon || '/assets/icons/magpie.png',
          tab: selectedPreset.tab || 'overview',
          source: selectedPreset.source || '',
          target: selectedPreset.target || '',
        };
        if (!payload.label) return toast('请填写节点名称', 'err');
        const res = await confirmedPost('/api/topology/registry/add', payload);
        if (!res) return;
        if (res.registry) state.topologyRegistry = res.registry;
        toast(`已接入节点「${payload.label}」`);
        closeTopoAddModal();
        renderCurrentTab();
      };
      modal.classList.remove('hidden');
      setTimeout(() => $('#topo-f-label')?.focus(), 20);
    };
    $('#btn-drawer-close').onclick = closeDrawer;
    $('#drawer-backdrop').onclick = closeDrawer;
    $('#btn-drawer-expand').onclick = () => $('#inspector-drawer').classList.toggle('wide');
    $$('.dtab').forEach((b) => { b.onclick = () => { state.drawer.tab = b.dataset.dtab; return renderDrawerBody(); }; });
    bindButtonFeedback($('#app-shell'));
    bindButtonFeedback($('#drawer-tabs'));

    window.addEventListener('keydown', (e) => {
      if ($('#fleet-operation-confirm')) return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openCmdK(); }
      else if (e.key === 'Escape') {
        closeDrawer();
        closeCmdK(true);
        closeMagpiePicker(true);
        $('#guide-modal').classList.add('hidden');
        toggleMobileSheet(false);
        closeTopoAddModal();
      }
    });

    const params = new URLSearchParams(window.location.search);
    if (params.get('app') === 'gemini') state.gatewayAppFilter = 'gemini';
    if (params.get('harness') === '1') document.documentElement.setAttribute('data-harness-embed', '1');
    const initTab = params.get('tab') || (window.location.hash || '').replace(/^#/, '');
    if (initTab === 'gateway') state.tab = 'gw-providers';
    else if (VALID_TABS.has(initTab)) state.tab = initTab;
    if (state.tab === 'gateway') state.tab = 'gw-providers';
    if (state.tab === 'monitor') {
      state.usageView = 'monitor';
      state.tab = 'gw-usage';
    } else if (state.tab === 'gw-pricing') {
      state.benchmarkView = 'pricing';
      state.tab = 'gw-benchmarks';
    }
    const reqView = params.get('view');
    if (benchmarkViews.some(([key]) => key === reqView)) state.benchmarkView = reqView;
    if (/^\d{4}-\d\d-\d\d$/.test(params.get('day') || '')) state.benchmarkDay = params.get('day');
  }

  const liveTraffic = { book: [], mini: [], sampledAt: { book: null, mini: null } };
  let detailFocusTimer = null, detailFocusPending = false;

  function touchHardwareDetail() {
    if (document.hidden || !state.live || detailFocusPending) return;
    const drawer = state.drawer;
    const viewingHardware = state.tab === 'overview' || state.tab === 'fleet' || (drawer?.open && drawer.kind === 'device');
    if (!viewingHardware) return;
    detailFocusPending = true;
    fetch('/api/hardware/detail-focus', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      signal: globalThis.AbortSignal?.timeout?.(3000),
    }).catch(() => {}).finally(() => { detailFocusPending = false; });
  }

  let streamInterrupted = false;
  let reconnectWork = null;
  let reconnectAgain = false;
  function refreshAfterReconnect(retryIfBusy = false) {
    if (reconnectWork) { if (retryIfBusy) reconnectAgain = true; return reconnectWork; }
    reconnectWork = (async () => {
      do {
        reconnectAgain = false;
        await refreshAll(true);
        if (state.tab === 'overview') {
          refreshOverviewAlertSlot();
          updateOverviewFlow({ mini_online: state.overview?.mini?.online });
        }
      } while (reconnectAgain && state.live);
    })().finally(() => { reconnectWork = null; });
    return reconnectWork;
  }

  function startLiveStream() {
    if (detailFocusTimer) clearInterval(detailFocusTimer);
    touchHardwareDetail();
    detailFocusTimer = setInterval(touchHardwareDetail, 5000);
    try {
      if (state.es) { try { state.es.close(); } catch {} state.es = null; }
      state.es = new EventSource('/api/stream');
      state.es.onopen = () => {
        const d = $('#sse-dot');
        if (d) { d.className = 'dot ok'; d.title = '实时推送在线'; }
        refreshSleeplessStatus();
        if (streamInterrupted && state.live) {
          streamInterrupted = false;
          void refreshAfterReconnect(true);
        }
      };
      state.es.onerror = () => {
        streamInterrupted = true;
        const d = $('#sse-dot');
        if (d) { d.className = 'dot warn'; d.title = '实时推送已断开，正在重连'; }
        const clock = $('#overview-updated');
        if (clock) clock.textContent = '实时推送重连中';
      };
      state.es.addEventListener('pulse', (ev) => {
        if (!state.live) return;
        try {
          const d = JSON.parse(ev.data);
          if (d && d.ts && state.overview) {
            if (Number.isFinite(d.health_score)) state.overview.health_score = d.health_score;
            if (Number.isFinite(d.pending_approvals)) state.overview.pending_approvals = d.pending_approvals;
            if (typeof d.mini_online === 'boolean' && state.overview.mini) state.overview.mini.online = d.mini_online;
            if (Object.hasOwn(d, 'book_cpu') && state.overview.book?.hardware) state.overview.book.hardware.cpu_pct = d.book_cpu;
            if (d.mini_online && Object.hasOwn(d, 'mini_cpu') && state.overview.mini?.hardware) state.overview.mini.hardware.cpu_pct = d.mini_cpu;
            if (Object.hasOwn(d, 'book_mem') && state.overview.book?.hardware) state.overview.book.hardware.memory_pct = d.book_mem;
            if (d.book_temp != null && state.overview.book?.hardware) state.overview.book.hardware.temperature_c = d.book_temp;
            if (d.mini_online && Object.hasOwn(d, 'mini_mem') && state.overview.mini?.hardware) state.overview.mini.hardware.memory_pct = d.mini_mem;
            for (const [host, ready] of [['book', true], ['mini', d.mini_online]]) {
              const hw = state.overview[host]?.hardware;
              if (!hw || !ready) continue;
              if (Object.hasOwn(d, host + '_temp')) hw.temperature_c = d[host + '_temp'];
              if (Object.hasOwn(d, host + '_fan')) hw.fan_rpm = d[host + '_fan'];
              if (d[host + '_hw_at']) hw.sampled_at = d[host + '_hw_at'];
              if (Object.hasOwn(d, host + '_cpu_at')) hw.cpu_sampled_at = d[host + '_cpu_at'];
              if (Object.hasOwn(d, host + '_mem_at')) hw.memory_sampled_at = d[host + '_mem_at'];
              if (Object.hasOwn(d, host + '_sensor_at')) hw.sensor_sampled_at = d[host + '_sensor_at'];
            }
            if (state.overview.traffic?.combined) {
              state.overview.traffic.combined.rx_kbps = d.mini_online && d.book_down_bps != null && d.mini_down_bps != null ? Math.round((d.book_down_bps + d.mini_down_bps) / 102.4) / 10 : null;
              state.overview.traffic.combined.tx_kbps = d.mini_online && d.book_up_bps != null && d.mini_up_bps != null ? Math.round((d.book_up_bps + d.mini_up_bps) / 102.4) / 10 : null;
            }
            const overviewRx = $('[data-live-overview="rx"]');
            const overviewTx = $('[data-live-overview="tx"]');
            const overviewCpu = $('[data-live-overview="cpu-pair"]');
            if (overviewRx) overviewRx.textContent = String(state.overview.traffic?.combined?.rx_kbps ?? '--');
            if (overviewTx) overviewTx.textContent = String(state.overview.traffic?.combined?.tx_kbps ?? '--');
            if (overviewCpu) {
              const book = Number.isFinite(d.book_cpu) ? `${d.book_cpu}%` : '--';
              const mini = d.mini_online === false ? '离线' : (d.mini_online && Number.isFinite(d.mini_cpu) ? `${d.mini_cpu}%` : '--');
              overviewCpu.textContent = `Book ${book} · Mini ${mini}`;
            }
            if (state.tab === 'fleet') {
              for (const [host, ready] of [['book', true], ['mini', d.mini_online]]) {
                const hw = state.overview[host]?.hardware;
                const sensor = $(`[data-live-sensors="${host}"]`);
                const timestamp = $(`[data-live-hardware-time="${host}"]`);
                const sensorTime = $(`[data-live-sensor-time="${host}"]`);
                if (timestamp && hw?.sampled_at) timestamp.textContent = hw.sampled_at + (ready ? '' : ' · 最后可用');
                if (sensorTime && Object.hasOwn(d, host + '_sensor_at')) {
                  const sensorLabels = { ifan_last_observation: ' · iFan 上次读取', apple_smc: ' · SMC', read_failed: ' · 读取失败', collector_unavailable: ' · 未采集' };
                  sensorTime.textContent = (hw?.sensor_sampled_at || '未记录') + (sensorLabels[d[host + '_sensor_state']] || '') + (ready ? '' : ' · 最后可用');
                }
                if (sensor && hw && ready && (Object.hasOwn(d, host + '_temp') || Object.hasOwn(d, host + '_fan'))) {
                  const reading = (value, unit) => Number.isFinite(value) ? `${value} ${unit}` : '未采集';
                  const fanInfo = state.fanState?.[host];
                  if (fanInfo) {
                    const fPct = fanRpmToPct(hw.fan_rpm, host, fanInfo);
                    sensor.textContent = `${reading(hw.temperature_c, '°C')} · ${fPct != null ? `${fPct}%` : '未采集'}`;
                    if (Number.isFinite(hw.fan_rpm)) sensor.title = `${hw.fan_rpm} RPM`;
                  } else {
                    sensor.textContent = `${reading(hw.temperature_c, '°C')} · ${reading(hw.fan_rpm, 'RPM')}`;
                  }
                }
              }
              for (const [key, value] of [
                ['book-cpu', d.book_cpu], ['book-mem', d.book_mem],
                ['mini-cpu', d.mini_online ? d.mini_cpu : null],
                ['mini-mem', d.mini_online ? d.mini_mem : null],
              ]) {
                const [host, module] = key.split('-');
                const sampledAt = d[host + '_' + module + '_at'];
                $$(`[data-live-hardware="${key}"]`).forEach((label) => {
                  if (Number.isFinite(value)) smoothMetricText(label, Number(value), (v) => `${v.toFixed(1)}%`);
                  else label.textContent = '等待读数';
                  label.title = sampledAt ? '采集时间：' + sampledAt : '采集时间未提供';
                });
                $$(`[data-live-hardware-bar="${key}"]`).forEach((bar) => {
                  const pctVal = Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : 0;
                  bar.style.width = `${pctVal}%`;
                  if (bar.classList) {
                    bar.classList.toggle('warn', pctVal >= 75 && pctVal < 90);
                    bar.classList.toggle('hot', pctVal >= 90);
                  }
                });
              }
              const speed = (down, up) => `↓${(down / 1024).toFixed(1)} / ↑${(up / 1024).toFixed(1)} KB/s`;
              const book = $('[data-live-rate="book"]');
              const mini = $('[data-live-rate="mini"]');
              const combined = $('[data-live-rate="combined"]');
              const combinedRxKpi = $('[data-live-kpi="combined-rx"]');
              const bookReady = d.book_down_bps != null && d.book_up_bps != null;
              const miniReady = d.mini_online && d.mini_down_bps != null && d.mini_up_bps != null;
              if (book) book.textContent = bookReady ? speed(d.book_down_bps, d.book_up_bps) : '等待读数';
              if (mini) mini.textContent = miniReady ? speed(d.mini_down_bps, d.mini_up_bps) : '等待读数';
              if (combined && bookReady && miniReady) combined.textContent = '实时 ' + speed(d.book_down_bps + d.mini_down_bps, d.book_up_bps + d.mini_up_bps);
              else if (combined) combined.textContent = '双机读数不全';
              if (combinedRxKpi && bookReady) {
                const totalRx = (d.book_down_bps + (miniReady ? d.mini_down_bps : 0)) / 1024;
                smoothMetricText(combinedRxKpi, totalRx, (v) => `↓${Math.round(v)} KB/s`);
              }
              if (!document.hidden) {
                for (const [host, ready, down, up] of [
                  ['book', bookReady, d.book_down_bps, d.book_up_bps],
                  ['mini', miniReady, d.mini_down_bps, d.mini_up_bps],
                ]) {
                  const sampleTime = d[host + '_net_at'] ?? d.ts;
                  if (!ready || liveTraffic.sampledAt[host] === sampleTime) continue;
                  liveTraffic.sampledAt[host] = sampleTime;
                  const history = liveTraffic[host];
                  if (!history.length) {
                    const existing = state.overview.traffic?.[host]?.history;
                    if (Array.isArray(existing)) history.push(...existing.slice(-29));
                  }
                  history.push({ ts: Date.now(), down_kbps: down / 1024, up_kbps: up / 1024, rx_kbps: down / 1024, tx_kbps: up / 1024 });
                  if (history.length > 30) history.shift();
                  if (state.overview.traffic?.[host]) state.overview.traffic[host].history = history;
                  const chart = $(`[data-live-chart="${host}"]`);
                  if (chart) chart.innerHTML = trafficChart(history);
                }
                if (window.FleetCharts && (state.fleetSubView || 'hardware') === 'hardware') {
                  const bHwLive = state.overview.book?.hardware || {};
                  const mHwLive = state.overview.mini?.hardware || {};
                  if (document.getElementById('ec-fleet-book-telemetry')) {
                    window.FleetCharts.appendLiveSample('book', {
                      ts: d.book_hw_at || d.ts,
                      cpu_pct: d.book_cpu,
                      memory_pct: d.book_mem,
                      temperature_c: bHwLive.temperature_c,
                      fan_rpm: bHwLive.fan_rpm,
                      down_kbps: bookReady ? d.book_down_bps / 1024 : null,
                      up_kbps: bookReady ? d.book_up_bps / 1024 : null,
                    }, state);
                  }
                  if (d.mini_online && document.getElementById('ec-fleet-mini-telemetry')) {
                    window.FleetCharts.appendLiveSample('mini', {
                      ts: d.mini_hw_at || d.ts,
                      cpu_pct: d.mini_cpu,
                      memory_pct: d.mini_mem,
                      temperature_c: mHwLive.temperature_c,
                      fan_rpm: mHwLive.fan_rpm,
                      down_kbps: miniReady ? d.mini_down_bps / 1024 : null,
                      up_kbps: miniReady ? d.mini_up_bps / 1024 : null,
                    }, state);
                  }
                  if (window.FleetTvTelemetry) {
                    window.FleetTvTelemetry.pushSample({
                      ts: Date.now(),
                      bookCpu: d.book_cpu,
                      miniCpu: d.mini_online ? d.mini_cpu : NaN,
                      bookTemp: bHwLive.temperature_c,
                      miniTemp: d.mini_online ? mHwLive.temperature_c : NaN,
                      netDown: bookReady ? ((Number(d.book_down_bps || 0) + Number(d.mini_down_bps || 0)) / 1024) : NaN,
                      netUp: bookReady ? ((Number(d.book_up_bps || 0) + Number(d.mini_up_bps || 0)) / 1024) : NaN,
                    });
                  }
                }
              }
            }
            updateOverviewFlow(d);
            if (d.ai_live) {
              if (!state.magpie) state.magpie = {};
              const prevTrace = state.magpie.trace || {};
              state.magpie.trace = {
                ...prevTrace,
                live_activity: d.ai_live.live_activity || prevTrace.live_activity,
                provider_connectivity: Array.isArray(d.ai_live.provider_connectivity)
                  ? d.ai_live.provider_connectivity
                  : prevTrace.provider_connectivity,
                summary: {
                  ...(prevTrace.summary || {}),
                  ...(Number.isFinite(d.ai_live.requests_today) ? { requests_today: d.ai_live.requests_today } : {}),
                },
              };
              if (state.tab === 'overview') updateAiRouteActivity(state.magpie);
              if (state.tab === 'gw-providers') window.FleetVisualHub?.mountGatewaySankey(state, currentRouteActivity(state.magpie));
              if (state.tab === 'gw-logs') patchActiveRequests();
              if (d.ai_live.native_features) {
                state.magpie.native_features = {
                  ...(state.magpie.native_features || {}),
                  ...d.ai_live.native_features,
                };
                if (state.tab === 'gw-providers' || state.tab === 'gw-logs') {
                  patchMagpieNativeLive();
                }
              }
            }
            state.overview.ts = d.ts;
            const updatedLabel = `更新于 ${clockLabel(d.ts)}`;
            const overviewUpdated = $('#overview-updated');
            if (overviewUpdated && state.tab === 'overview') overviewUpdated.textContent = updatedLabel;
            const alertTime = $('#overview-alert-time');
            if (alertTime) alertTime.textContent = updatedLabel;
            try { updateChrome(); } catch {}
            const alertBadge = $('#nav-alerts-count');
            if (alertBadge && Number.isFinite(d.alerts_count)) {
              alertBadge.textContent = d.alerts_count > 0 ? String(d.alerts_count) : '';
              alertBadge.className = `ccs-nav-pill ${d.alerts_count > 0 ? 'warn' : ''}`;
            }
            if (state.tab === 'overview' && Number.isFinite(d.alerts_count) && (state.overview.alerts || []).length !== d.alerts_count && !state.alertListRefresh) {
              state.alertListRefresh = true;
              Promise.resolve(loadOverview()).then(() => {
                if (state.tab === 'overview') refreshOverviewAlertSlot();
              }).catch(() => {}).finally(() => { state.alertListRefresh = false; });
            }
          }
        } catch {}
      });
      state.es.addEventListener('change', async (ev) => {
        if (!state.live) return;
        try {
          const d = JSON.parse(ev.data);
          if (d?.source === 'watch:resync') {
            await refreshAfterReconnect();
            return;
          }
          if (d?.source?.startsWith('action:/api/sleepless/')) {
            await refreshSleeplessStatus();
            return;
          }
          if (d?.source === 'watch:magpie_usage' || d?.source === 'watch:magpie_active' || d?.source === 'watch:hermes_request') {
            const tab = state.tab;
            if (tab === 'overview') {
              await loadOverview();
              updateAiRouteActivity(state.magpie);
            }
            if (['gw-providers', 'gw-usage', 'gw-logs'].includes(tab) && await loadTabData(tab) && state.tab === tab) {
              requestBackgroundRender(tab);
            }
            return;
          }
          if (d?.source === 'watch:mini_activity') {
            const tab = state.tab;
            await loadOverview();
            if (state.tab === 'overview') {
              refreshOverviewAlertSlot();
              updateOverviewFlow({ mini_online: state.overview?.mini?.online });
            }
            if ((d.affected_tabs || []).includes(tab) && tab !== 'overview' && await loadTabData(tab) && state.tab === tab) {
              requestBackgroundRender(tab);
            }
            return;
          }
          if (d?.source === 'watch:skill_inventory' || d?.source?.startsWith('watch:skill_root_') || d?.source?.startsWith('watch:mcp_config_')) {
            const tab = state.tab;
            if ((d.affected_tabs || []).includes(tab) && await loadTabData(tab) && state.tab === tab) requestBackgroundRender(tab);
            return;
          }
          if (d && d.summary) {
            await loadOverview();
            const tab = state.tab;
            if (tab === 'overview') {
              refreshOverviewAlertSlot();
              updateOverviewFlow({ mini_online: state.overview?.mini?.online });
            }
            if ((d.affected_tabs || []).includes(tab)) {
              await loadTabData(tab);
              if (tab !== 'overview') requestBackgroundRender(tab);
            }
          }
        } catch {}
      });
    } catch {}
    if (state.pollTimer) clearInterval(state.pollTimer);
    let pollTick = 0;
    let quickRefreshPending = false;
    state.pollTimer = setInterval(() => {
      if (!state.live || document.hidden) return;
      pollTick++;
      if (pollTick % 2 === 0) {
        refreshSleeplessStatus();
        refreshAll(true);
      } else if (!quickRefreshPending && ['gw-providers', 'gw-logs', 'gw-usage', 'agents'].includes(state.tab)) {
        const tab = state.tab;
        quickRefreshPending = true;
        loadTabData(tab).then(loaded => {
          if (loaded && state.tab === tab) requestBackgroundRender(tab);
        }).catch(() => {}).finally(() => { quickRefreshPending = false; });
      }
    }, 15000);
  }

  async function boot() {
    initGlobalChrome();
    renderIcons();
    updateSleeplessControls();
    refreshSleeplessStatus();
    const tab = state.tab;
    const revision = navigationRevision;
    try {
      if (tab === 'overview') {
        if (await loadOverview() && revision === navigationRevision) requestBackgroundRender(tab);
      } else {
        loadOverview().then(applied => {
          if (applied && state.tab === 'fleet') requestBackgroundRender('fleet');
        }).catch(() => {});
        if (await loadTabData(tab) && revision === navigationRevision) requestBackgroundRender(tab);
      }
    } catch (e) {
      if (revision === navigationRevision) {
        $('#main-content').innerHTML = `<div class="loading-state">连接总控台后端失败：${esc(e.message)}</div>`;
      }
    } finally {
      startLiveStream();
    }
  }

  function renderUnifiedFanPanel(fanBook, fanMini, bHw, mHw) {
    const nq = state.nightQuiet || {};
    const cfg = nq.config || {
      enabled: false,
      control_book: true,
      control_mini: true,
      book_fan_max_pct: 38,
      book_fan_start_temp_c: 82,
      mini_fan_start_temp_c: 86,
      max_ai_concurrency: 3,
      max_agent_workers: 2,
      max_quant_workers: 1,
      max_media_workers: 1,
    };
    const on = Boolean(cfg.enabled);
    const lastApply = nq.last_apply || {};
    const bothBusy = state.fanBusyHosts.has('both');
    const bPol = fanBook?.policy || {};
    const mPol = fanMini?.policy || {};
    const bothAuto = bPol.mode === 'auto_curve' && mPol.mode === 'auto_curve' && !on;
    const bothSys = bPol.mode === 'system' && mPol.mode === 'system' && !on;

    const renderDeviceFan = (host, info, hwFallback) => {
      const busy = state.fanBusyHosts.has(host) || bothBusy;
      const observed = info?.ok === true && info.available !== false && (typeof info.mode === 'string' || typeof info.policy?.mode === 'string');
      const pol = info?.policy || { mode: 'system', preset: 'balanced', manual_pct: 55, min_pct: 35, max_pct: 100, start_temp_c: host === 'mini' ? 76 : 70, hysteresis_c: 5 };
      const curMode = info?.mode || 'auto';
      const rpm = Number.isFinite(info?.rpm) ? info.rpm : hwFallback?.fan_rpm;
      const pct = Number.isFinite(info?.percent) ? info.percent : (rpm != null ? fanRpmToPct(rpm, host, info) : null);
      const tempC = Number.isFinite(info?.temperature_c) ? info.temperature_c : hwFallback?.temperature_c;
      const isSleepActive = on && (host === 'book' ? cfg.control_book !== false : cfg.control_mini !== false);
      const isFullSpeed = host === 'book' ? (pol.mode === 'manual' && Number(pol.manual_pct) >= 100) : (curMode === 'max' && pol.mode !== 'auto_curve');
      const modeZh = busy ? '正在执行…' : !observed ? '状态未确认' : isSleepActive ? '睡眠静音' : isFullSpeed ? '全速运行' : pol.mode === 'auto_curve'
        ? (curMode === 'manual' || curMode === 'max' ? '自动调速中' : '自动待命')
        : (curMode === 'manual' ? `手动 ${pol.manual_pct ?? 55}%` : curMode === 'max' ? '全速降温' : '系统自动');
      const needsInstall = host === 'book' && info && info.needs_install;
      const presets = info?.presets || {
        quiet: { label: '静音优先', start_temp_c: host === 'mini' ? 82 : 78, hysteresis_c: 5 },
        balanced: { label: '均衡智能', start_temp_c: host === 'mini' ? 76 : 70, hysteresis_c: 5 },
        cool: { label: '积极散热', start_temp_c: host === 'mini' ? 68 : 62, hysteresis_c: 4 },
      };
      const rawReason = info?.last_decision?.reason || '';
      const showReason = rawReason && rawReason !== '尚未运行温控决策';
      return `
        <div class="bnt-fan-strip" data-fan-host="${host}" style="padding:10px;border:1px solid var(--border);border-radius:8px;background:var(--bg-subtle)">
          <div class="bnt-fan-strip-head">
            <span class="fan-box-title">
              <img class="bnt-ico" src="${host === 'book' ? '/assets/icons/macbook.png' : '/assets/icons/macmini.png'}" alt="" style="width:15px;height:15px" />
              <span>${host === 'book' ? 'MacBook Pro' : 'Mac mini'}</span>
              <span class="chip ${isSleepActive || pol.mode === 'auto_curve' ? 'route' : isFullSpeed || curMode === 'manual' ? 'warning' : ''}">${esc(modeZh)}</span>
            </span>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <span class="mono muted-sm" title="${rpm != null ? `${rpm} RPM` : ''}">${pct != null ? `${pct}%` : '读取中'}${rpm != null ? ` · ${rpm} RPM` : ''}${Number.isFinite(tempC) ? ` · ${tempC}°C` : ''}</span>
              ${host === 'mini' ? `${window.webkit?.messageHandlers?.cockpit ? '<button class="btn sm" id="btn-mini-fan-native">调速</button>' : ''}<button class="btn sm" id="btn-mini-fan">iFan</button><a class="btn sm" href="vnc://192.0.2.14">雷雳屏享</a>` : ''}
            </div>
          </div>
          ${needsInstall ? `
            <div class="row-item" style="padding:4px 0">
              <span class="muted-sm">需一次本机管理员授权才可写入 MacBook 风扇</span>
              <button type="button" class="btn sm primary" data-fan-install="book" ${busy ? 'disabled' : ''}>授权开启调速</button>
            </div>
          ` : ''}
          <div class="segmented" role="group" aria-label="${host === 'book' ? 'MacBook 风扇模式' : 'Mac mini 风扇模式'}">
            <button type="button" class="seg-btn ${observed && pol.mode === 'auto_curve' && !isSleepActive ? 'active' : ''}" data-fan-action="${host}:auto_curve" ${busy ? 'disabled' : ''}>自动调节</button>
            <button type="button" class="seg-btn ${isSleepActive ? 'active' : ''}" data-fan-action="${host}:sleep" ${busy ? 'disabled' : ''}>睡眠模式</button>
            ${host === 'book'
              ? `<button type="button" class="seg-btn ${pol.mode === 'manual' && !isFullSpeed ? 'active' : ''}" data-fan-action="book:manual" ${busy || needsInstall ? 'disabled' : ''}>手动调节</button>`
              : ''}
            <button type="button" class="seg-btn ${isFullSpeed ? 'active' : ''}" data-fan-action="${host}:${host === 'book' ? 'full_speed' : 'boost'}" ${busy || (host === 'book' ? needsInstall : !info?.ok) ? 'disabled' : ''}>全速跑</button>
            <button type="button" class="seg-btn ${observed && pol.mode === 'system' && !isSleepActive ? 'active' : ''}" data-fan-action="${host}:system" ${busy ? 'disabled' : ''}>系统自动</button>
          </div>
          ${host === 'book' && pol.mode === 'manual' && !isFullSpeed ? `
            <div class="fan-curve-row">
              <span class="muted-sm">手动转速 <strong class="mono" id="lbl-book-fan-pct">${pol.manual_pct ?? 55}%</strong></span>
              <input type="range" id="rng-book-fan-pct" min="0" max="100" value="${pol.manual_pct ?? 55}" style="flex:1;min-width:120px" ${needsInstall ? 'disabled' : ''} />
              <button type="button" class="btn sm primary" id="btn-book-fan-apply" ${busy || needsInstall ? 'disabled' : ''}>应用</button>
            </div>
          ` : ''}
          ${pol.mode === 'auto_curve' ? `
            <div class="fan-curve-row">
              ${Object.entries(presets).map(([k, p]) => `<button type="button" class="btn sm ${pol.preset === k ? 'primary' : ''}" data-fan-preset="${host}:${k}" ${busy ? 'disabled' : ''}>${esc(p.label || k)}</button>`).join('')}
            </div>
            <div class="fan-curve-row">
              <span class="muted-sm">启转 ≥</span>
              <input type="number" class="input fan-num-input" id="inp-fan-start-${host}" min="50" max="95" step="1" value="${pol.start_temp_c ?? (host === 'mini' ? 76 : 70)}" />
              <span class="muted-sm">°C · 回落</span>
              <input type="number" class="input fan-num-input" id="inp-fan-hyst-${host}" min="2" max="15" step="1" value="${pol.hysteresis_c ?? 5}" />
              <span class="muted-sm">°C</span>
              ${host === 'book' ? `
                <span class="muted-sm">· 下限</span>
                <input type="number" class="input fan-num-input" id="inp-fan-min-${host}" min="10" max="90" step="1" value="${pol.min_pct ?? 35}" />
                <span class="muted-sm">% · 上限</span>
                <input type="number" class="input fan-num-input" id="inp-fan-max-${host}" min="15" max="100" step="1" value="${pol.max_pct ?? 100}" />
                <span class="muted-sm">%</span>
              ` : ''}
              <button type="button" class="btn sm" data-fan-save-curve="${host}" ${busy ? 'disabled' : ''}>保存规则</button>
            </div>
          ` : ''}
          ${state.fanFeedback[host] ? `<div class="muted-sm" role="status">${esc(state.fanFeedback[host])}</div>` : showReason ? `<div class="muted-sm">${esc(rawReason)}</div>` : ''}
        </div>
      `;
    };

    return `
      <div class="ccs-card" style="margin-bottom:12px;border-color:${on ? 'var(--direct-fill)' : 'var(--border)'}">
        <div class="ccs-card-head" style="flex-wrap:wrap;gap:8px">
          <div class="ccs-card-title">
            <i data-lucide="wind" style="width:16px;height:16px;color:${on ? 'var(--direct-fill)' : 'var(--text-2)'}"></i>
            <span>双机风扇与睡眠静音总控</span>
            ${on ? '<span class="chip success">睡眠静音生效中</span>' : ''}
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <button type="button" class="btn sm ${bothAuto ? 'primary' : ''}" data-fan-both="auto_curve" ${bothBusy ? 'disabled' : ''}>一键双机全自动</button>
            <button type="button" class="btn sm ${on ? 'primary' : ''}" data-fan-both="sleep" ${bothBusy ? 'disabled' : ''}>${on ? '睡眠静音中' : '双机睡眠模式'}</button>
            <button type="button" class="btn sm" data-fan-both="full_speed" ${bothBusy ? 'disabled' : ''}>双机全速</button>
            <button type="button" class="btn sm ${bothSys ? 'primary' : ''}" data-fan-both="system" ${bothBusy ? 'disabled' : ''}>双机系统自动</button>
          </div>
        </div>
        ${state.fanFeedback.both ? `<div class="muted-sm" role="status" style="margin-bottom:8px">${esc(state.fanFeedback.both)}</div>` : ''}
        <div class="bnt-grid-2" style="gap:10px;margin-bottom:10px">
          ${renderDeviceFan('book', fanBook, bHw)}
          ${renderDeviceFan('mini', fanMini, mHw)}
        </div>
        <div style="padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:var(--bg-subtle);display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;flex:1">
            <span style="font-size:12px;font-weight:600;display:inline-flex;align-items:center;gap:4px">
              <i data-lucide="moon" style="width:13px;height:13px"></i>睡眠上限
            </span>
            <span class="muted-sm">Book ≤ <strong class="mono" id="nq-book-pct-lbl">${cfg.book_fan_max_pct ?? 38}%</strong></span>
            <input type="range" id="nq-book-pct" min="15" max="70" step="1" value="${cfg.book_fan_max_pct ?? 38}" style="width:110px" />
            <label class="muted-sm" style="display:inline-flex;align-items:center;gap:4px">AI≤<input class="input fan-num-input" type="number" id="nq-ai-conc" min="1" max="16" value="${cfg.max_ai_concurrency ?? 3}" /></label>
            <label class="muted-sm" style="display:inline-flex;align-items:center;gap:4px">Agent≤<input class="input fan-num-input" type="number" id="nq-agent-conc" min="1" max="8" value="${cfg.max_agent_workers ?? 2}" /></label>
            <label class="muted-sm" style="display:inline-flex;align-items:center;gap:4px">回测≤<input class="input fan-num-input" type="number" id="nq-quant-conc" min="1" max="8" value="${cfg.max_quant_workers ?? 1}" /></label>
            <label class="muted-sm" style="display:inline-flex;align-items:center;gap:4px">转写≤<input class="input fan-num-input" type="number" id="nq-media-conc" min="1" max="6" value="${cfg.max_media_workers ?? 1}" /></label>
          </div>
          <div style="display:flex;align-items:center;gap:8px">
            <button type="button" class="sleep-switch ${on ? 'on' : ''}" id="sw-night-quiet" aria-label="一键开启夜间静音模式" aria-pressed="${on}" title="睡眠静音总开关"></button>
            <button type="button" class="btn sm primary" id="btn-nq-save">保存上限</button>
          </div>
        </div>
        ${lastApply.at ? `<div class="muted-sm mono" style="margin-top:6px">睡眠规则最近下发：${esc(lastApply.at)} · Book: ${esc(lastApply.book?.message || '—')} · Mini: ${lastApply.mini?.ok ? '已同步' : (lastApply.mini?.skipped ? '跳过' : '待重试')}</div>` : ''}
      </div>
    `;
  }

  function renderOtpAutomator() {
    const st = state.otpStatus;
    if (!st) return '<div class="loading-state">正在读取短信与邮件验证码接管状态…</div>';
    const cfg = st.config || {};
    const perms = st.permissions || {};
    const legacy = st.legacy || {};
    const history = Array.isArray(st.history) ? st.history : [];
    const latest = st.latest || history[0] || null;
    const stats = st.stats || {};
    const kwsText = (cfg.verification_keywords || []).join(', ');
    const sourceCounts = new Map();
    for (const item of history) {
      const source = item.source_label || item.source || '未知来源';
      sourceCounts.set(source, (sourceCounts.get(source) || 0) + 1);
    }

    return `
      ${pageHeader(
        'message-square-code',
        '验证码接管',
        '',
        `
          <button type="button" class="btn sm" id="btn-otp-scan">立即回扫最近消息</button>
          ${legacy.conflict
            ? '<button type="button" class="btn sm primary" id="btn-otp-takeover">一键停用旧 MessAuto 并接管</button>'
            : '<button type="button" class="btn sm" id="btn-otp-rollback">恢复旧 MessAuto</button>'}
        `
      )}
      <div class="ccs-body bnt-page otp-page">
        ${legacy.conflict ? `
          <div class="ccs-card" style="margin-bottom:12px;border-color:var(--warn);background:var(--warn-bg, rgba(245,158,11,0.08))">
            <div class="ccs-card-head">
              <div class="ccs-card-title"><span class="dot warn"></span>检测到旧版 MessAuto 仍在运行或自启</div>
              <button type="button" class="btn sm primary" id="btn-otp-takeover-banner">一键安全接管（避免重复粘贴）</button>
            </div>
            <div class="muted-sm">为避免双开导致剪贴板冲突或粘贴两次，当前中控台仅记录状态、暂不自动粘贴。点右上角按钮会自动退出旧 MessAuto 并停用其开机自启（保留 <code>/Applications/MessAuto.app</code> 随时可回退）。</div>
          </div>
        ` : ''}

        <div class="ops-metrics">
          <span>接管 <strong>${st.active_guard ? '运行中' : legacy.conflict ? '待接管' : cfg.enabled ? '待核验' : '已暂停'}</strong></span>
          <span>今日 <strong>${fmtNum(stats.captured_today ?? 0)}</strong></span>
          <span>累计 <strong>${fmtNum(stats.captured_total ?? 0)}</strong></span>
          <span>短信权限 <strong>${perms.messages_readable ? '可读' : '未就绪'}</strong></span>
          <span>邮件权限 <strong>${perms.mail_readable ? '可读' : '未就绪'}</strong></span>
          ${latest ? `<button type="button" class="btn sm" data-otp-copy="${esc(latest.code)}">复制最近验证码</button>` : ''}
        </div>
        <section class="ccs-card otp-sources">
          <div class="ccs-card-head"><h2 class="ccs-card-title">验证码来源</h2><span>最近 ${history.length} 条</span></div>
          ${history.length ? svgBarList([...sourceCounts].map(([label, value]) => ({ label, value, display: value + ' 条' })), sourceCounts.size) : '<span>暂无捕获记录</span>'}
        </section>

        <div class="grid-2" style="gap:14px">
          <div class="ccs-card">
            <div class="ccs-card-head">
              <div class="ccs-card-title"><i data-lucide="sliders-horizontal"></i>MessAuto 全量功能开关</div>
              <span class="chip ${cfg.imported_from_legacy ? 'direct' : 'muted'}">${cfg.imported_from_legacy ? '已继承原 config.toml' : '默认配置'}</span>
            </div>
            <div class="row-list">
              ${[
                ['enabled', '启用验证码自动监听', '后台零 Token 监听新短信与新邮件'],
                ['listen_message', '监听短信（iMessage / SMS）', '读取本机 Messages chat.db（支持 iPhone 短信转发）'],
                ['listen_email', '监听苹果邮件（Apple Mail）', '读取本机 Mail 主题与新邮件验证码'],
                ['auto_paste', '自动粘贴（Cmd+V）', '识别后自动复制到剪贴板并粘贴到当前光标处'],
                ['auto_enter', '粘贴后自动回车', '自动按下 Enter 提交验证码'],
                ['direct_input', '直接模拟键入（不占剪贴板）', '用系统按键逐字输入，适合禁止粘贴的输入框'],
                ['restore_clipboard', '粘贴后恢复原剪贴板', '自动粘贴 0.6 秒后还原你之前复制的内容'],
                ['floating_window', '系统通知提醒', '识别到新验证码时弹出 macOS 通知'],
              ].map(([key, title, desc]) => `
                <div class="row-item">
                  <div>
                    <div style="font-weight:500">${title}</div>
                    <div class="muted-sm">${desc}</div>
                  </div>
                  <button type="button" class="sleep-switch ${cfg[key] ? 'on' : ''}" data-otp-toggle="${key}" aria-pressed="${Boolean(cfg[key])}"></button>
                </div>
              `).join('')}
            </div>
          </div>

          <div class="ccs-card">
            <div class="ccs-card-head">
              <div class="ccs-card-title"><i data-lucide="filter"></i>关键词、正则与实时提取测试</div>
            </div>
            <div style="display:flex;flex-direction:column;gap:10px">
              <div>
                <label class="muted-sm" for="otp-keywords" style="display:block;margin-bottom:4px">触发关键词（逗号分隔）</label>
                <textarea class="input" id="otp-keywords" rows="3" style="width:100%;font-size:12px">${esc(kwsText)}</textarea>
              </div>
              <div>
                <label class="muted-sm" for="otp-regex" style="display:block;margin-bottom:4px">验证码正则表达式</label>
                <input class="input mono" id="otp-regex" type="text" value="${esc(cfg.verification_regex || '')}" style="width:100%" />
              </div>
              <div style="display:flex;justify-content:flex-end">
                <button type="button" class="btn sm primary" id="btn-otp-save-rules">保存规则</button>
              </div>
              <div style="border-top:1px solid var(--border);padding-top:10px">
                <label class="muted-sm" for="otp-test-input" style="display:block;margin-bottom:4px">提取测试（输入任意短信/邮件文本实测）</label>
                <div style="display:flex;gap:8px">
                  <input class="input" id="otp-test-input" type="text" style="flex:1" placeholder="例如：【招商银行】您的验证码为 482910，5分钟内有效" />
                  <button type="button" class="btn sm" id="btn-otp-test">测试提取</button>
                </div>
                <div class="muted-sm mono" id="otp-test-result" style="margin-top:6px"></div>
              </div>
            </div>
          </div>
        </div>

        <div class="ccs-card" style="margin-top:14px">
          <div class="ccs-card-head">
            <div class="ccs-card-title"><i data-lucide="history"></i>最近捕获验证码（${history.length} 条）</div>
            ${history.length ? '<button type="button" class="btn sm" id="btn-otp-clear">清空记录</button>' : ''}
          </div>
          ${history.length ? `
            <div class="row-list">
              ${history.map((item) => `
                <div class="row-item">
                  <div style="min-width:0">
                    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                      <span class="mono" style="font-size:15px;font-weight:700;color:var(--direct-text)">${esc(item.code)}</span>
                      <span class="chip ${item.source === 'message' ? 'direct' : 'route'}">${esc(item.source_label)}</span>
                      <span style="font-weight:600">${esc(item.brand)}</span>
                      <span class="muted-sm mono">${esc(fmtShortTs(item.received_at))}</span>
                    </div>
                    <div class="muted-sm" style="margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:680px">${esc(item.snippet)}</div>
                  </div>
                  <div style="display:flex;gap:6px;flex-shrink:0">
                    <button type="button" class="btn sm" data-otp-copy="${esc(item.code)}">复制</button>
                    <button type="button" class="btn sm primary" data-otp-paste="${esc(item.code)}">粘贴</button>
                  </div>
                </div>
              `).join('')}
            </div>
          ` : '<div class="muted-sm" style="padding:14px 0">暂无记录，点右上角「立即回扫最近消息」可读取最近 40 条短信与邮件中的验证码。</div>'}
        </div>
      </div>
    `;
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
