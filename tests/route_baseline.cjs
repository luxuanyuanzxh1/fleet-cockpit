const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..');
const FRONTEND_DIR = path.join(ROOT, 'frontend');
const APP_JS_PATH = path.join(FRONTEND_DIR, 'app.js');
const INDEX_HTML_PATH = path.join(FRONTEND_DIR, 'index.html');
const POPOVER_HTML_PATH = path.join(FRONTEND_DIR, 'popover.html');
const SWIFT_APP_PATH = path.join(ROOT, 'macos_app', 'FleetCockpitApp.swift');

const VALID_ROUTES = Object.freeze([
  Object.freeze({ id: 'overview', group: '总览', legacyDomain: 'hub' }),
  Object.freeze({ id: 'data-hub', group: '总览', legacyDomain: 'hub' }),
  Object.freeze({ id: 'workbenches', group: '总览', legacyDomain: 'hub' }),
  Object.freeze({ id: 'fleet', group: '设备', legacyDomain: 'fleet' }),
  Object.freeze({ id: 'login-hub', group: '资产', legacyDomain: 'assets' }),
  Object.freeze({ id: 'billing-ledger', group: '资产', legacyDomain: 'assets' }),
  Object.freeze({ id: 'bitwarden', group: '资产', legacyDomain: 'assets' }),
  Object.freeze({ id: 'otp', group: '资产', legacyDomain: 'assets' }),
  Object.freeze({
    id: 'monitor',
    group: '网关',
    legacyDomain: 'gateway',
    redirectTo: 'gw-usage',
    redirectStateKey: 'usageView',
    redirectStateValue: 'monitor',
  }),
  Object.freeze({ id: 'gw-providers', group: '网关', legacyDomain: 'gateway' }),
  Object.freeze({ id: 'gw-suppliers', group: '网关', legacyDomain: 'gateway' }),
  Object.freeze({ id: 'gw-usage', group: '网关', legacyDomain: 'gateway' }),
  Object.freeze({ id: 'gw-benchmarks', group: '网关', legacyDomain: 'gateway' }),
  Object.freeze({ id: 'gw-mcp', group: '任务', legacyDomain: 'agents' }),
  Object.freeze({ id: 'gw-skills', group: '任务', legacyDomain: 'agents' }),
  Object.freeze({
    id: 'gw-pricing',
    group: '网关',
    legacyDomain: 'gateway',
    redirectTo: 'gw-benchmarks',
    redirectStateKey: 'benchmarkView',
    redirectStateValue: 'pricing',
  }),
  Object.freeze({ id: 'gw-verification', group: '网关', legacyDomain: 'gateway' }),
  Object.freeze({ id: 'gw-logs', group: '网关', legacyDomain: 'gateway' }),
  Object.freeze({ id: 'automations', group: '任务', legacyDomain: 'agents' }),
  Object.freeze({ id: 'agents', group: '任务', legacyDomain: 'agents' }),
  Object.freeze({ id: 'cleanup', group: '运维', legacyDomain: '' }),
  Object.freeze({ id: 'projects', group: '运维', legacyDomain: 'projects' }),
]);

const VALID_ROUTE_IDS = Object.freeze(VALID_ROUTES.map((route) => route.id));
const VALID_ROUTE_SET = new Set(VALID_ROUTE_IDS);

const LEGACY_PREFERENCE_ALIASES = Object.freeze({
  gateway: 'gw-providers',
});

const SWITCH_REDIRECTS = Object.freeze(
  Object.fromEntries(
    VALID_ROUTES.filter((route) => route.redirectTo).map((route) => [
      route.id,
      Object.freeze({
        tab: route.redirectTo,
        stateKey: route.redirectStateKey,
        stateValue: route.redirectStateValue,
      }),
    ]),
  ),
);

const REMOVED_ROUTES = Object.freeze(['stock', 'stocks', 'dsh', 'dsh-workbench']);

const ACCESSIBLE_NAMES = Object.freeze({
  cmdkButton: '快速搜索',
  cmdkDialog: '快速搜索',
  cmdkInput: '搜索设备、供应商、定时任务、项目或快捷操作',
  removedStockCmdkInput: '搜索设备、供应商、定时任务、股票、项目或快捷操作',
  pickerDialog: '快捷切换供应商与路由组',
  pickerInput: '搜索供应商、模型或路由组',
});

const BOOT_LINE = "document.addEventListener('DOMContentLoaded', boot);";

function readSources() {
  return {
    appJs: fs.readFileSync(APP_JS_PATH, 'utf8'),
    indexHtml: fs.readFileSync(INDEX_HTML_PATH, 'utf8'),
    popoverHtml: fs.readFileSync(POPOVER_HTML_PATH, 'utf8'),
    swiftApp: fs.readFileSync(SWIFT_APP_PATH, 'utf8'),
  };
}

function extractHtmlNavTabs(html, className) {
  const pattern = new RegExp(
    `<button\\b[^>]*class="[^"]*\\b${className}\\b[^"]*"[^>]*data-tab="([^"]+)"[^>]*>([\\s\\S]*?)<\\/button>`,
    'g',
  );
  return [...html.matchAll(pattern)].map((match) => ({
    tab: match[1],
    label: match[2].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
  }));
}

function extractPopoverNavTabs(html) {
  return [...html.matchAll(/\bnav\('([^']+)'\)/g)].map((match) => match[1]);
}

function extractSwiftMenuTabs(swiftSource) {
  return [...swiftSource.matchAll(/openMainWindow\(tab:\s*"([^"]+)"\)/g)].map((match) => match[1]);
}

function extractAriaLabelById(html, id) {
  const match = html.match(new RegExp(`<[^>]+\\bid="${id}"[^>]*>`));
  if (!match) return null;
  const aria = match[0].match(/\baria-label="([^"]*)"/);
  return aria ? aria[1] : null;
}

function extractDialogAriaLabel(html, backdropId) {
  const match = html.match(
    new RegExp(`id="${backdropId}"[\\s\\S]*?<div[^>]*role="dialog"[^>]*aria-label="([^"]*)"`),
  );
  return match ? match[1] : null;
}

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...names) => names.forEach((name) => set.add(name)),
    remove: (...names) => names.forEach((name) => set.delete(name)),
    contains: (name) => set.has(name),
    toggle: (name, force) => {
      const enable = force === undefined ? !set.has(name) : Boolean(force);
      if (enable) set.add(name);
      else set.delete(name);
      return enable;
    },
    values: () => [...set],
  };
}

function createAppRouteHarness({
  url = 'https://cockpit.invalid/',
  storedTab = null,
  liveRender = false,
} = {}) {
  const appSource = fs.readFileSync(APP_JS_PATH, 'utf8');
  assert.ok(appSource.includes(BOOT_LINE), 'app.js boot hook missing');

  const nodes = new Map();
  const storage = new Map();
  if (storedTab != null) storage.set('fc_tab_v7', storedTab);
  const storageWrites = [];
  const historyCalls = [];
  const loadCalls = [];
  const renderCalls = [];
  const windowListeners = new Map();
  const documentListeners = new Map();
  const timers = [];
  let activeElement = null;

  function makeElement(id, { classes = [], dataset = {}, extra = {} } = {}) {
    const element = {
      id,
      dataset,
      value: '',
      innerHTML: '',
      textContent: '',
      classList: makeClassList(classes),
      style: {},
      offsetWidth: 0,
      scrollTop: 0,
      focus() {
        activeElement = element;
      },
      blur() {
        if (activeElement === element) activeElement = null;
      },
      setAttribute() {},
      getAttribute() {
        return null;
      },
      addEventListener() {},
      closest() {
        return null;
      },
      querySelector() {
        return null;
      },
      querySelectorAll() {
        return [];
      },
      appendChild() {},
      remove() {},
      ...extra,
    };
    return element;
  }

  function register(selector, options = {}) {
    const id = selector.startsWith('#') ? selector.slice(1) : '';
    const element = makeElement(id, options);
    nodes.set(selector, element);
    return element;
  }

  const { indexHtml } = readSources();
  const mnavButtons = [...indexHtml.matchAll(/<button\b([^>]*class="[^"]*\bmnav-item\b[^"]*"[^>]*)>/g)].map((m) => {
    const attrs = m[1];
    const id = attrs.match(/\bid="([^"]+)"/)?.[1] || '';
    const tab = attrs.match(/\bdata-tab="([^"]+)"/)?.[1];
    const domain = attrs.match(/\bdata-domain="([^"]+)"/)?.[1];
    const dataset = {};
    if (tab !== undefined) dataset.tab = tab;
    if (domain !== undefined) dataset.domain = domain;
    const btn = makeElement(id, { dataset });
    btn.classList.add('mnav-item');
    if (/\bactive\b/.test(attrs)) btn.classList.add('active');
    return btn;
  });

  register('#app-shell');
  const mainContent = register('#main-content');
  const renderedIds = new Map();
  Object.defineProperty(mainContent, 'innerHTML', {
    get() {
      return this._html || '';
    },
    set(markup) {
      this._html = String(markup ?? '');
      renderedIds.clear();
      for (const match of this._html.matchAll(/\bid="([^"]+)"/g)) {
        if (!renderedIds.has(match[1])) {
          renderedIds.set(match[1], makeElement(match[1]));
        }
      }
    },
  });
  register('.ccs-main-wrap');
  register('#toast-stack');
  register('#btn-sidebar-toggle');
  register('#btn-theme');
  register('#btn-refresh');
  register('#btn-sleepless-quick');
  register('#btn-cmdk');
  register('#btn-guide');
  register('#btn-guide-close');
  register('#guide-modal', { classes: ['hidden'] });
  register('#guide-body');
  register('#cmdk-modal', { classes: ['hidden'] });
  register('#cmdk-input');
  register('#cmdk-results');
  register('#mp-picker-modal', { classes: ['hidden'] });
  register('#mp-picker-input');
  register('#mp-picker-rail');
  register('#mp-picker-list');
  register('#topo-add-modal', { classes: ['hidden'] });
  register('#btn-topo-add-close');
  register('#btn-drawer-close');
  register('#drawer-backdrop', { classes: ['hidden'] });
  register('#inspector-drawer', { classes: ['hidden'] });
  register('#btn-drawer-expand');
  register('#drawer-tabs');

  const cmdkResults = nodes.get('#cmdk-results');
  let cmdkButtons = [];
  Object.defineProperty(cmdkResults, 'innerHTML', {
    get() {
      return this._html || '';
    },
    set(markup) {
      this._html = markup;
      const pattern = /data-cmd-idx="(\d+)"><span>([^<]*)<\/span><span class="chip">([^<]*)<\/span>/g;
      cmdkButtons = [...String(markup).matchAll(pattern)].map((match) => ({
        dataset: { cmdIdx: match[1] },
        title: match[2],
        sub: match[3],
        onclick: null,
      }));
    },
  });
  cmdkResults.querySelectorAll = (selector) => (selector === '[data-cmd-idx]' ? cmdkButtons : []);

  const location = new URL(url);
  const documentAttrs = new Map();
  const bodyClasses = makeClassList();

  const addListener = (bucket, type, handler) => {
    if (!bucket.has(type)) bucket.set(type, []);
    bucket.get(type).push(handler);
  };

  const documentObj = {
    hidden: false,
    get activeElement() {
      return activeElement;
    },
    body: { classList: bodyClasses },
    documentElement: {
      setAttribute(name, value) {
        documentAttrs.set(name, value);
      },
      getAttribute(name) {
        return documentAttrs.get(name) ?? null;
      },
    },
    querySelector: (selector) => {
      if (nodes.has(selector)) return nodes.get(selector);
      if (selector.startsWith('#') && renderedIds.has(selector.slice(1))) return renderedIds.get(selector.slice(1));
      return null;
    },
    querySelectorAll: (selector) => {
      if (selector === '.mnav-item' || selector === '.ccs-nav-item, .mnav-item') return mnavButtons;
      if (nodes.has(selector)) return [nodes.get(selector)];
      if (selector.startsWith('#') && renderedIds.has(selector.slice(1))) return [renderedIds.get(selector.slice(1))];
      return [];
    },
    getElementById: (id) => nodes.get('#' + id) || renderedIds.get(id) || null,
    createElement: () => makeElement(''),
    addEventListener: (type, handler) => addListener(documentListeners, type, handler),
  };

  const historyObj = {
    replaceState(_state, _title, nextUrl) {
      const resolved = nextUrl instanceof URL ? nextUrl.href : new URL(String(nextUrl), location.href).href;
      historyCalls.push(resolved);
      const parsed = new URL(resolved);
      location.href = parsed.href;
    },
  };

  const localStorageObj = {
    getItem: (key) => (storage.has(key) ? storage.get(key) : null),
    setItem: (key, value) => {
      storage.set(key, String(value));
      storageWrites.push([key, String(value)]);
    },
    removeItem: (key) => storage.delete(key),
  };

  const windowObj = {
    location,
    addEventListener: (type, handler) => addListener(windowListeners, type, handler),
    FleetModelEvaluation: { disconnect() {}, mount() {}, mountWork() {}, mountPublic() {} },
    FleetModelStudio: { mountRoutingLadders() {}, mountStudio() {} },
    FleetDataHub: { render: () => '<section class="data-hub-fixture">数据中台</section>', mount() {} },
    FleetDispatchCenter: { mountLines() {}, render: () => '<section class="dispatch-fixture">调度中心</section>' },
    FleetCharts: { mountFleet() {}, mountAgents() {}, mountLedger() {} },
    FleetVisualHub: {
      mountWorkbenches() {},
      mountGatewaySankey() {},
      mountGatewayLogs() {},
      mountSkillsTreemap() {},
      mountLoginHub() {},
      mountProjects() {},
    },
    FleetMonitor: {
      render: () => '<section class="monitor-fixture">用量监控</section>',
      routeLabel: (value) => String(value || ''),
      hardwareRows: () => '',
      exportData() {},
    },
    FleetParticleFlow: { disposeAll() {}, unmountAll() {}, mount: () => ({ updateNode() {}, dispose() {} }) },
    lucide: { createIcons() {} },
  };

  const context = {
    window: windowObj,
    document: documentObj,
    location,
    history: historyObj,
    localStorage: localStorageObj,
    URL,
    URLSearchParams,
    setTimeout: (fn) => {
      timers.push(fn);
      return timers.length;
    },
    clearTimeout() {},
    setInterval() {
      return 1;
    },
    clearInterval() {},
    requestAnimationFrame() {},
    queueMicrotask,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) }),
    recordLoad: (tab) => loadCalls.push(tab),
    recordRender: (tab) => renderCalls.push(tab),
  };
  context.globalThis = context;

  const hook = `
    loadTabData = async (tab) => { recordLoad(tab); return true; };
    loadOverview = async () => { recordLoad('overview'); return true; };
    ${liveRender ? '' : 'renderCurrentTab = () => { recordRender(state.tab); };'}
    touchHardwareDetail = () => {};
    globalThis.app = {
      VALID_TABS,
      state,
      initGlobalChrome,
      switchTab,
      renderCurrentTab,
      openCmdK,
      renderCmdK,
      openMagpiePicker,
    };
  `;

  vm.runInNewContext(appSource.replace(BOOT_LINE, hook), context);
  context.app.state.magpie = {
    ok: true,
    providers: [{ id: 'codex-direct', name: 'Codex 直连', app_type: 'codex', is_current: true }],
    live_state: { apps: { codex: { effective_mode: 'direct', stack_members: [] } } },
    config: { routing_groups: [] },
  };
  context.app.state.overview = { ok: true, ts: '2026-12-13T12:00:00Z', book: { hardware: {} }, mini: { hardware: {} } };

  return {
    app: context.app,
    state: context.app.state,
    nodes,
    mnavButtons,
    storage,
    storageWrites,
    historyCalls,
    loadCalls,
    renderCalls,
    location,
    documentAttrs,
    getCmdkButtons: () => cmdkButtons.slice(),
    getActiveElement: () => activeElement,
    flushTimers() {
      while (timers.length) timers.shift()();
    },
    dispatchWindowEvent(type, event = {}) {
      for (const handler of windowListeners.get(type) || []) handler(event);
    },
  };
}

module.exports = {
  ROOT,
  FRONTEND_DIR,
  APP_JS_PATH,
  INDEX_HTML_PATH,
  POPOVER_HTML_PATH,
  SWIFT_APP_PATH,
  VALID_ROUTES,
  VALID_ROUTE_IDS,
  VALID_ROUTE_SET,
  LEGACY_PREFERENCE_ALIASES,
  SWITCH_REDIRECTS,
  REMOVED_ROUTES,
  ACCESSIBLE_NAMES,
  readSources,
  extractHtmlNavTabs,
  extractPopoverNavTabs,
  extractSwiftMenuTabs,
  extractAriaLabelById,
  extractDialogAriaLabel,
  createAppRouteHarness,
};
