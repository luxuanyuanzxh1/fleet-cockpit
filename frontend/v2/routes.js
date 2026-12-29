(function (root) {
  'use strict';

  const DOMAINS = Object.freeze([
    Object.freeze({ id: 'overview', label: '总览', icon: 'layout-grid', defaultRoute: 'overview', num: '01' }),
    Object.freeze({ id: 'devices', label: '设备', icon: 'laptop', defaultRoute: 'fleet', num: '02' }),
    Object.freeze({ id: 'tasks', label: '任务', icon: 'workflow', defaultRoute: 'agents', num: '03' }),
    Object.freeze({ id: 'gateway', label: '网关', icon: 'route', defaultRoute: 'gw-providers', num: '04' }),
    Object.freeze({ id: 'assets', label: '资产', icon: 'wallet', defaultRoute: 'billing-ledger', num: '05' }),
    Object.freeze({ id: 'ops', label: '运维', icon: 'wrench', defaultRoute: 'projects', num: '06' }),
  ]);

  const ROUTES = Object.freeze([
    Object.freeze({ id: 'overview', domain: 'overview', label: '运行总览', shortLabel: '总览', icon: 'layout-grid', keywords: '首页 双机 状态 异常' }),
    Object.freeze({ id: 'data-hub', domain: 'overview', label: '数据中台', shortLabel: '中台', icon: 'database', keywords: '血缘 目录 质量 拓扑' }),
    Object.freeze({ id: 'workbenches', domain: 'overview', label: '全局工作台', shortLabel: '工作台', icon: 'panels-top-left', keywords: '运行时间 服务 巡检 额度 GPT quota 共享经验 同步 采集 Orra 眼镜 考研 mude 裁判 小豆 QUANTAI' }),
    Object.freeze({ id: 'fleet', domain: 'devices', label: '设备与网络', shortLabel: '设备', icon: 'laptop', keywords: '硬件 风扇 电源 防休眠 雷雳 tailscale wifi' }),
    Object.freeze({ id: 'agents', domain: 'tasks', label: '智能体与任务', shortLabel: '任务', icon: 'bot', keywords: '执行 排队 审批 温控 codex hermes 个人助理' }),
    Object.freeze({ id: 'automations', domain: 'tasks', label: '自动化任务', shortLabel: '自动化', icon: 'workflow', keywords: '定时 守护 飞书 巡检' }),
    Object.freeze({ id: 'gw-mcp', domain: 'tasks', label: 'MCP 接口', shortLabel: 'MCP', icon: 'puzzle', keywords: '工具 接口 矩阵' }),
    Object.freeze({ id: 'gw-skills', domain: 'tasks', label: '技能库', shortLabel: '技能', icon: 'sparkles', keywords: 'skill 仓库' }),
    Object.freeze({ id: 'gw-providers', domain: 'gateway', label: '模型路由', shortLabel: '路由', icon: 'route', keywords: '模型 网关 直连 容灾' }),
    Object.freeze({ id: 'gw-suppliers', domain: 'gateway', label: '供应商', shortLabel: '供应商', icon: 'server', keywords: '上游 探活 节点' }),
    Object.freeze({ id: 'gw-verification', domain: 'gateway', label: '路由核对', shortLabel: '核对', icon: 'scan-search', keywords: '上游 实际模型 路由证据 转发 回退' }),
    Object.freeze({ id: 'gw-logs', domain: 'gateway', label: '请求与异常', shortLabel: '请求', icon: 'scroll-text', keywords: '日志 请求模型 转发模型 实际模型' }),
    Object.freeze({ id: 'gw-usage', domain: 'gateway', label: '用量与费用', shortLabel: '用量', icon: 'chart-column', keywords: '费用 token 缓存 监控' }),
    Object.freeze({ id: 'gw-benchmarks', domain: 'gateway', label: '评测与单价', shortLabel: '评测', icon: 'chart-no-axes-combined', keywords: '单价 价格 容灾 基准' }),
    Object.freeze({
      id: 'monitor',
      domain: 'gateway',
      label: '用量监控',
      shortLabel: '监控',
      icon: 'activity',
      redirectTo: 'gw-usage',
      defaultView: 'monitor',
      hiddenInSubbar: true,
      keywords: '会话 缓存 监控',
    }),
    Object.freeze({
      id: 'gw-pricing',
      domain: 'gateway',
      label: '模型单价',
      shortLabel: '单价',
      icon: 'tag',
      redirectTo: 'gw-benchmarks',
      defaultView: 'pricing',
      hiddenInSubbar: true,
      keywords: '价格 提示词 费率',
    }),
    Object.freeze({ id: 'billing-ledger', domain: 'assets', label: '付费与记账', shortLabel: '记账', icon: 'wallet', sensitive: true, keywords: '余额 续费 账本 支出' }),
    Object.freeze({ id: 'login-hub', domain: 'assets', label: '登录与会话', shortLabel: '会话', icon: 'key-round', sensitive: true, keywords: '账号 cookie oauth' }),
    Object.freeze({ id: 'bitwarden', domain: 'assets', label: '密码库', shortLabel: '密码库', icon: 'shield-check', sensitive: true, keywords: 'bitwarden 凭据 totp' }),
    Object.freeze({ id: 'otp', domain: 'assets', label: '验证码接管', shortLabel: '验证码', icon: 'message-square-code', sensitive: true, keywords: '短信 邮箱 otp' }),
    Object.freeze({ id: 'projects', domain: 'ops', label: '项目与端口', shortLabel: '项目', icon: 'folder', keywords: '端口 工程 进程' }),
    Object.freeze({ id: 'cleanup', domain: 'ops', label: '清理与回收', shortLabel: '清理', icon: 'trash-2', keywords: '废纸篓 清理 回收 删除' }),
  ]);

  const ROUTE_BY_ID = Object.freeze(Object.fromEntries(ROUTES.map((r) => [r.id, r])));
  const VALID_ROUTE_IDS = Object.freeze(ROUTES.map((r) => r.id));
  const VALID_ROUTE_SET = new Set(VALID_ROUTE_IDS);
  const LEGACY_ALIASES = Object.freeze({ gateway: 'gw-providers' });
  const REMOVED_ROUTES = Object.freeze(['stock', 'stocks', 'dsh', 'dsh-workbench']);

  const MOBILE_PRIMARY_TABS = Object.freeze([
    Object.freeze({ id: 'overview', label: '总览', icon: 'layout-grid', domain: 'overview' }),
    Object.freeze({ id: 'fleet', label: '设备', icon: 'laptop', domain: 'devices' }),
    Object.freeze({ id: 'agents', label: '任务', icon: 'workflow', domain: 'tasks' }),
    Object.freeze({ id: 'gw-providers', label: '网关', icon: 'route', domain: 'gateway' }),
    Object.freeze({ id: '__more__', label: '更多', icon: 'ellipsis', domain: 'more' }),
  ]);

  const MOBILE_MORE_ENTRIES = Object.freeze([
    Object.freeze({ id: 'billing-ledger', label: '资产与记账', group: '资产', icon: 'wallet' }),
    Object.freeze({ id: 'login-hub', label: '登录与会话', group: '资产', icon: 'key-round' }),
    Object.freeze({ id: 'bitwarden', label: '密码库', group: '资产', icon: 'shield-check' }),
    Object.freeze({ id: 'otp', label: '验证码接管', group: '资产', icon: 'message-square-code' }),
    Object.freeze({ id: 'projects', label: '运维与项目', group: '运维', icon: 'folder' }),
    Object.freeze({ id: 'cleanup', label: '清理与回收', group: '运维', icon: 'trash-2' }),
  ]);

  function normalizeRouteInput(rawTab, params = {}) {
    const cleaned = String(rawTab || '').trim();
    if (!cleaned || REMOVED_ROUTES.includes(cleaned)) return null;
    const aliased = LEGACY_ALIASES[cleaned] || cleaned;
    if (!VALID_ROUTE_SET.has(aliased)) return null;
    const meta = ROUTE_BY_ID[aliased];
    const targetId = meta.redirectTo || meta.id;
    const targetMeta = ROUTE_BY_ID[targetId];
    const explicitView = params.view ? String(params.view).trim() : '';
    const view = explicitView || meta.defaultView || '';
    const day = /^\d{4}-\d\d-\d\d$/.test(String(params.day || '')) ? String(params.day) : '';
    const app = params.app ? String(params.app).trim() : '';
    const host = params.host === 'book' || params.host === 'mini' ? params.host : '';
    const rawPeriod = String(params.period || params.range || '');
    const period = ['live', '24h', '7d', '30d', '1y'].includes(rawPeriod) ? rawPeriod : '';
    const rawGroup = String(params.group || '');
    const group = ['hardware', 'network', 'fan', 'power'].includes(rawGroup) ? rawGroup : '';
    return {
      requestedId: cleaned,
      id: targetId,
      domain: targetMeta.domain,
      view,
      day,
      app,
      host,
      group,
      period,
      range: period,
      redirected: Boolean(meta.redirectTo || LEGACY_ALIASES[cleaned]),
      meta: targetMeta,
    };
  }

  function parseLocationRoute(locationObj, storedTab = '') {
    const search = new URLSearchParams(locationObj?.search || '');
    const rawHash = String(locationObj?.hash || '').replace(/^#/, '').trim();
    const queryTab = (search.get('tab') || '').trim();
    const extra = {
      view: search.get('view') || '',
      day: search.get('day') || '',
      app: search.get('app') || '',
      host: search.get('host') || '',
      group: search.get('group') || '',
      period: search.get('period') || search.get('range') || '',
      range: search.get('range') || '',
    };
    return (
      normalizeRouteInput(queryTab, extra) ||
      normalizeRouteInput(rawHash, extra) ||
      normalizeRouteInput(storedTab, extra) ||
      normalizeRouteInput('overview', extra)
    );
  }

  function buildRouteUrl(baseHref, routeState) {
    const url = new URL(baseHref || 'http://127.0.0.1/v2/');
    url.searchParams.set('tab', routeState.id);
    if (routeState.view) url.searchParams.set('view', routeState.view);
    else url.searchParams.delete('view');
    if (routeState.day) url.searchParams.set('day', routeState.day);
    else url.searchParams.delete('day');
    if (routeState.app) url.searchParams.set('app', routeState.app);
    else url.searchParams.delete('app');
    if (routeState.id === 'fleet' && routeState.host) url.searchParams.set('host', routeState.host);
    else url.searchParams.delete('host');
    if (routeState.id === 'fleet' && routeState.group) url.searchParams.set('group', routeState.group);
    else url.searchParams.delete('group');
    const periodVal = routeState.period || routeState.range || '';
    if (routeState.id === 'fleet' && periodVal) url.searchParams.set('period', periodVal);
    else url.searchParams.delete('period');
    url.searchParams.delete('range');
    url.hash = '';
    return url.pathname + url.search;
  }

  function buildClassicUrl(routeState) {
    const st = routeState || { id: 'overview' };
    const qs = new URLSearchParams();
    if (st.id === 'gw-usage' && st.view === 'monitor') {
      qs.set('tab', 'monitor');
    } else if (st.id === 'gw-benchmarks' && st.view === 'pricing') {
      qs.set('tab', 'gw-pricing');
    } else {
      qs.set('tab', st.id || 'overview');
      if (st.view) qs.set('view', st.view);
    }
    if (st.day) qs.set('day', st.day);
    if (st.app) qs.set('app', st.app);
    return `/?${qs.toString()}`;
  }

  function domainSubRoutes(domainId) {
    return ROUTES.filter((r) => r.domain === domainId && !r.hiddenInSubbar);
  }

  function searchRoutes(query) {
    const kw = String(query || '').trim().toLowerCase();
    const domainLabel = Object.fromEntries(DOMAINS.map((d) => [d.id, d.label]));
    return ROUTES.filter((r) => {
      if (!kw) return true;
      const hay = `${r.id} ${r.label} ${r.shortLabel} ${domainLabel[r.domain] || ''} ${r.keywords || ''}`.toLowerCase();
      return hay.includes(kw);
    }).map((r) => ({
      id: r.id,
      label: r.label,
      domain: r.domain,
      domainLabel: domainLabel[r.domain] || '',
      redirectTo: r.redirectTo || null,
      defaultView: r.defaultView || '',
    }));
  }

  // Both entry points use the existing 15-minute, local-only service snapshot.
  const workbenchUrl = '/api/logs?' + new URLSearchParams({
    host: 'book', path: '~/Library/Application Support/DualMacAgents/workbench-runtime.log', lines: '10',
  });
  const workbenchStates = Object.freeze({
    running: '运行中', abnormal: '异常', idle: '按需待启动', scheduled: '计划待命', disabled: '已停用', unknown: '待核验',
  });

  function parseWorkbench(result) {
    const data = result?.ok === true && Array.isArray(result.lines) && JSON.parse(result.lines.at(-1) || 'null');
    const textField = value => typeof value === 'string' && value.trim().length > 0;
    if (data?.version !== 1 || !(Number.isFinite(data.checked_at) && data.checked_at > 0) ||
        !Number.isFinite(data.sample_interval_seconds) || data.sample_interval_seconds <= 0 ||
        !Array.isArray(data.groups) || !data.groups.every(g => textField(g?.id) && textField(g.label)) ||
        new Set(data.groups.map(g => g.id)).size !== data.groups.length ||
        !Array.isArray(data.items) || !data.items.every(i => textField(i?.id) && textField(i.name) &&
          ['book', 'mini'].includes(i.host) && data.groups.some(g => g.id === i.group)) ||
        new Set(data.items.map(i => i.id)).size !== data.items.length) {
      throw new Error('工作台采样格式不完整');
    }
    return data;
  }

  function inWindow(value, now, age) {
    return Number.isFinite(value) && value > 0 && now - value >= -30 && now - value <= age;
  }

  function workbenchRows(snapshot, failed = false, now = Date.now() / 1000) {
    if (!snapshot) return [];
    const maxAge = Math.min(900, snapshot.sample_interval_seconds) + 300;
    return snapshot.items.filter(i => !['dsh', 'quant'].includes(i.id)).map(row => {
      const stale = failed || !inWindow(row.checked_at, now, maxAge) || !inWindow(snapshot.checked_at, now, maxAge);
      const status = stale || !Object.hasOwn(workbenchStates, row.status) ? 'unknown' : row.status;
      const uptime = Number.isFinite(row.uptime_seconds) && row.uptime_seconds >= 0 ? row.uptime_seconds : null;
      const tab = row.tab === 'quant' ? 'projects' : row.tab;
      return { ...row, status, stale, uptime, tab };
    });
  }

  function workbenchSummary(rows) {
    const bad = rows.filter(row => row.status === 'abnormal');
    const pending = rows.filter(row => row.status === 'unknown');
    const missing = pending.length === rows.length;
    const filter = bad.length ? 'abnormal' : pending.length ? 'unknown' : 'all';
    const label = missing ? '待核验' : bad.length ? `${bad.length} 项异常`
      : pending.length ? `${pending.length} 待核验` : '未见异常';
    return { bad, pending, missing, filter, label,
      tone: bad.length ? 'bad' : missing || pending.length ? 'warn' : 'ok' };
  }

  function quotaReadings(snapshot, failed = false, now = Date.now() / 1000) {
    const guard = snapshot?.quota_guard;
    const gate = snapshot?.items?.find(item => item.id === 'quota-guard' && item.host === 'book');
    const trusted = !failed && gate?.status === 'running' && inWindow(gate.checked_at, now, 1200) &&
      inWindow(snapshot?.checked_at, now, 1200) && inWindow(guard?.updated_at, now, 1380) &&
      typeof guard.enabled === 'boolean' && typeof guard.tripped === 'boolean';
    const status = !trusted ? '待核验' : !guard.enabled ? '保护已关' : guard.tripped ? '保护中' : '已启用';
    const windows = ['five_hour', 'weekly'].map(key => {
      const w = guard?.windows?.[key];
      if (!trusted || !inWindow(w?.observed_at, now, 1800) || !Number.isFinite(w?.resets_at) ||
          w.resets_at <= now || w.resets_at > now + 8 * 86400 || !Number.isFinite(w.remaining_percent) ||
          w.remaining_percent < 0 || w.remaining_percent > 100) return null;
      return w;
    });
    return { status, windows };
  }

  const api = {
    workbenchUrl, workbenchStates, parseWorkbench, workbenchRows, workbenchSummary, quotaReadings,
    DOMAINS,
    ROUTES,
    ROUTE_BY_ID,
    VALID_ROUTE_IDS,
    VALID_ROUTE_SET,
    LEGACY_ALIASES,
    REMOVED_ROUTES,
    MOBILE_PRIMARY_TABS,
    MOBILE_MORE_ENTRIES,
    normalizeRouteInput,
    parseLocationRoute,
    buildRouteUrl,
    buildClassicUrl,
    domainSubRoutes,
    searchRoutes,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.FleetV2Routes = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : window);
