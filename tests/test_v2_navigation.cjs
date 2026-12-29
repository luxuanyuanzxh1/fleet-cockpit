const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const routesMod = require('../frontend/v2/routes.js');
const viewsMod = require('../frontend/v2/views.js');
const { mountV2App } = require('../frontend/v2/app.js');
const { VALID_ROUTE_IDS, REMOVED_ROUTES } = require('./route_baseline.cjs');

function createNavHarness({ url = 'http://127.0.0.1:20002/v2/', storedTab = '', fetchHandler = null } = {}) {
  class FakeClassList {
    constructor() { this._set = new Set(); }
    add(...xs) { xs.forEach((x) => x && this._set.add(x)); }
    remove(...xs) { xs.forEach((x) => x && this._set.delete(x)); }
    contains(x) { return this._set.has(x); }
    toggle(x, force) {
      const on = force === undefined ? !this._set.has(x) : Boolean(force);
      if (on) this._set.add(x); else this._set.delete(x);
      return on;
    }
    set(str) { this._set = new Set(String(str || '').split(/\s+/).filter(Boolean)); }
    toString() { return [...this._set].join(' '); }
  }

  class FakeEl {
    constructor(tag, doc, id = '') {
      this.tagName = String(tag || 'div').toUpperCase();
      this.ownerDocument = doc;
      this.id = id;
      this.children = [];
      this.parentNode = null;
      this.dataset = {};
      this.style = {};
      this.attrs = {};
      this.hidden = false;
      this.value = '';
      this.scrollTop = 0;
      this._text = '';
      this._html = '';
      this._listeners = new Map();
      this.classList = new FakeClassList();
    }
    get className() { return this.classList.toString(); }
    set className(v) { this.classList.set(v); }
    get textContent() { return this.children.length ? this.children.map((c) => c.textContent).join('') : this._text; }
    set textContent(v) { this._text = String(v ?? ''); this.children = []; }
    get innerHTML() { return this._html; }
    set innerHTML(v) {
      this._html = String(v ?? '');
      this.children = [];
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    appendChild(child) {
      if (child.parentNode && child.parentNode !== this) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) { this.children.splice(idx, 1); child.parentNode = null; }
      return child;
    }
    contains(node) {
      let cur = node;
      while (cur) { if (cur === this) return true; cur = cur.parentNode; }
      return false;
    }
    focus() { this.ownerDocument.activeElement = this; }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    removeEventListener(type, fn) {
      const list = this._listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    }
    click() { this.dispatchEvent({ type: 'click', target: this }); }
    dispatchEvent(ev) {
      for (const fn of (this._listeners.get(ev.type) || []).slice()) fn(ev);
    }
    _matches(sel) {
      if (sel.startsWith('.')) return this.classList.contains(sel.slice(1));
      const mVal = sel.match(/^\[data-([a-z0-9-]+)="([^"]+)"\]$/);
      if (mVal) {
        const key = mVal[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        return this.dataset[key] === mVal[2];
      }
      const mAttr = sel.match(/^\[data-([a-z0-9-]+)\]$/);
      if (mAttr) {
        const key = mAttr[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        return this.dataset[key] !== undefined;
      }
      return false;
    }
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const c of n.children) {
          if (c._matches(sel)) out.push(c);
          walk(c);
        }
      };
      walk(this);
      return out;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  }

  const docListeners = new Map();
  const winListeners = new Map();
  const byId = new Map();
  const doc = {
    hidden: false,
    activeElement: null,
    documentElement: null,
    head: null,
    body: null,
    createElement: (tag) => new FakeEl(tag, doc),
    getElementById: (id) => byId.get(id) || null,
    querySelector: (sel) => doc.body.querySelector(sel),
    querySelectorAll: (sel) => doc.body.querySelectorAll(sel),
    addEventListener(t, fn) { if (!docListeners.has(t)) docListeners.set(t, []); docListeners.get(t).push(fn); },
    removeEventListener(t, fn) { const l = docListeners.get(t); if (l) { const i = l.indexOf(fn); if (i >= 0) l.splice(i, 1); } },
    dispatchEvent(ev) { for (const fn of (docListeners.get(ev.type) || []).slice()) fn(ev); },
  };
  doc.documentElement = new FakeEl('html', doc);
  doc.documentElement.setAttribute('data-theme', 'light');
  doc.head = new FakeEl('head', doc);
  doc.body = new FakeEl('body', doc);
  doc.activeElement = doc.body;

  const titleNode = new FakeEl('h1', doc);
  titleNode.className = 'v2-title';
  doc.body.appendChild(titleNode);

  const ids = [
    'v2-main', 'v2-overview-pane', 'v2-route-pane', 'v2-subbar', 'v2-devices', 'v2-kpis',
    'v2-timeline', 'v2-activity-time', 'v2-incidents', 'v2-incidents-count', 'v2-inspector',
    'v2-inspector-title', 'v2-inspector-body', 'v2-btn-back', 'v2-meta', 'v2-stream-dot',
    'v2-history-health', 'v2-btn-resync', 'v2-btn-theme', 'v2-theme-label', 'v2-btn-cmdk',
    'v2-btn-more', 'v2-more-sheet', 'v2-btn-more-close', 'v2-cmdk-modal', 'v2-cmdk-input',
    'v2-cmdk-results', 'v2-sleepless-badge', 'v2-link-classic',
  ];
  for (const id of ids) {
    const node = new FakeEl(id.includes('btn') ? 'button' : 'div', doc, id);
    if (id === 'v2-more-sheet' || id === 'v2-cmdk-modal' || id === 'v2-route-pane' || id === 'v2-subbar') node.hidden = true;
    byId.set(id, node);
    doc.body.appendChild(node);
  }
  for (const domain of routesMod.DOMAINS) {
    const b = new FakeEl('button', doc);
    b.dataset.v2Domain = domain.id;
    b.dataset.v2Tab = domain.defaultRoute;
    doc.body.appendChild(b);
  }

  const storage = new Map();
  if (storedTab) storage.set('fc_v2_tab', storedTab);
  const location = new URL(url);
  const historyStack = [location.href];
  const streams = [];
  const fetches = [];
  let intervalFn = null;
  let chartInstances = 0;
  let chartDisposes = 0;
  let observerInstances = 0;
  let observerDisconnects = 0;

  class FakeEventSource {
    constructor(u) { this.url = u; this.readyState = 1; this.listeners = new Map(); streams.push(this); }
    addEventListener(t, fn) { this.listeners.set(t, fn); }
    close() { this.readyState = 2; }
  }

  const defaultSummary = {
    ok: true, epoch: 'e-b2', cursor: 1, sample_seq: 1, generated_at: new Date().toISOString(),
    devices: {
      book: { host: 'book', label: 'MacBook Pro', reachability: { device_online: true, probe_readable: true, ssh_available: true, links: {} }, metrics: {}, thermal_guard: { temperature_confirmed: true } },
      mini: { host: 'mini', label: 'Mac mini', reachability: { device_online: true, probe_readable: true, ssh_available: null, links: {} }, metrics: {}, thermal_guard: { temperature_confirmed: false } },
    },
    tasks: { running_count: 1, pending_approvals: 2, abnormal_count: 0, state: 'fresh', items: [{ id: 't1', name: 'codex', host: 'book', status: 'running', count: 1 }] },
    gateway: { in_flight_requests: 0, today_cost_usd: { value: 0, unit: 'USD', state: 'fresh' }, state: 'fresh', routes: [] },
    sleepless: { ok: true, active: false, mode_label: '合盖防休眠已关', power: { sleep_disabled: false } },
    incidents: [], recent_actions: [], history_health: { has_gap: false },
  };

  const win = {
    document: doc,
    location,
    FleetV2Routes: routesMod,
    FleetV2Views: viewsMod,
    AbortController: globalThis.AbortController,
    EventSource: FakeEventSource,
    echarts: {
      init() {
        chartInstances += 1;
        return { setOption() {}, resize() {}, dispose() { chartDisposes += 1; } };
      },
    },
    ResizeObserver: class {
      constructor() { observerInstances += 1; }
      observe() {}
      disconnect() { observerDisconnects += 1; }
    },
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    history: {
      pushState(_s, _t, next) {
        const resolved = new URL(next, location.href).href;
        location.href = resolved;
        historyStack.push(resolved);
      },
      replaceState(_s, _t, next) {
        const resolved = new URL(next, location.href).href;
        location.href = resolved;
        historyStack[historyStack.length - 1] = resolved;
      },
    },
    addEventListener(t, fn) { if (!winListeners.has(t)) winListeners.set(t, []); winListeners.get(t).push(fn); },
    removeEventListener(t, fn) { const l = winListeners.get(t); if (l) { const i = l.indexOf(fn); if (i >= 0) l.splice(i, 1); } },
    dispatchEvent(ev) { for (const fn of (winListeners.get(ev.type) || []).slice()) fn(ev); },
    setInterval(fn) { intervalFn = fn; return 1; },
    clearInterval() { intervalFn = null; },
    setTimeout() { return 1; },
    clearTimeout() {},
    tickInterval() { if (intervalFn) intervalFn(); },
    fetch: async (reqUrl, opts) => {
      fetches.push({ url: reqUrl, signal: opts?.signal || null });
      if (fetchHandler) {
        const custom = await fetchHandler(reqUrl, opts);
        if (custom) return custom;
      }
      if (reqUrl === '/api/v2/summary') return { ok: true, status: 200, json: async () => structuredClone(defaultSummary) };
      if (reqUrl.startsWith('/api/hardware/history')) {
        return { ok: true, status: 200, json: async () => ({ ok: true, points: [{ ts_iso: '2026-12-13 12:00:00', cpu_pct: 30, memory_pct: 55 }] }) };
      }
      if (reqUrl === '/api/network-hub') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            mobiles: [{ id: 'iphone', name: 'iPhone 15 Pro', last_seen_at: '2026-12-13T11:30:00+08:00', capabilities: ['短信取码', '语音转写'] }],
          }),
        };
      }
      if (reqUrl.startsWith('/api/magpie/logs')) {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            logs: [
              { request_id: 'req-1', requested_model: 'gpt-5.4', routed_model: 'codex/gpt-5.4', actual_model: 'gpt-5.4-2026', status_code: 200 },
              { request_id: 'req-2', requested_model: 'gemini-4-neon', routed_model: 'fandai/neon', status_code: 200 },
            ],
          }),
        };
      }
      if (reqUrl === '/api/thermal-dispatch') {
        return { ok: true, status: 200, json: async () => ({ ok: true, policy: 'conservative_hold', reason: '温度传感器未确认' }) };
      }
      if (reqUrl === '/api/otp/status') {
        return { ok: true, status: 200, json: async () => ({ ok: true, running: true, latest: { source_label: '短信' } }) };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    },
  };
  return {
    win, doc, storage, streams, fetches, historyStack,
    getResourceCounts: () => ({ chartInstances, chartDisposes, observerInstances, observerDisconnects }),
  };
}

test('v2 route catalog covers all 22 canonical IDs across 6 domains, mobile 5 entries, and excludes stock/DSH', () => {
  assert.equal(routesMod.DOMAINS.length, 6);
  assert.equal(routesMod.VALID_ROUTE_IDS.length, 22);
  assert.deepEqual(new Set(routesMod.VALID_ROUTE_IDS), new Set(VALID_ROUTE_IDS));
  assert.equal(routesMod.MOBILE_PRIMARY_TABS.length, 5);
  assert.equal(routesMod.MOBILE_PRIMARY_TABS[4].label, '更多');
  assert.ok(routesMod.MOBILE_MORE_ENTRIES.some((e) => e.id === 'cleanup'));

  for (const removed of REMOVED_ROUTES) {
    assert.equal(routesMod.normalizeRouteInput(removed), null);
  }
  assert.equal(routesMod.normalizeRouteInput('gateway').id, 'gw-providers');
  assert.deepEqual(
    { id: routesMod.normalizeRouteInput('monitor').id, view: routesMod.normalizeRouteInput('monitor').view },
    { id: 'gw-usage', view: 'monitor' },
  );
  assert.deepEqual(
    { id: routesMod.normalizeRouteInput('gw-pricing').id, view: routesMod.normalizeRouteInput('gw-pricing').view },
    { id: 'gw-benchmarks', view: 'pricing' },
  );
});

test('v2 deep links, aliases, history back/forward, Cmd+K IME/Esc focus restore, and mobile More->cleanup', async () => {
  const h1 = createNavHarness({ url: 'http://127.0.0.1:20002/v2/?tab=monitor' });
  const app1 = mountV2App(h1.win);
  await app1.ready;
  assert.equal(app1.store.route.id, 'gw-usage');
  assert.equal(app1.store.route.view, 'monitor');
  assert.match(h1.doc.getElementById('v2-route-pane').innerHTML, /data-v2-subview="monitor"/);
  app1.dispose();

  const h2 = createNavHarness({ url: 'http://127.0.0.1:20002/v2/?tab=gw-pricing&day=2026-12-10' });
  const app2 = mountV2App(h2.win);
  await app2.ready;
  assert.equal(app2.store.route.id, 'gw-benchmarks');
  assert.equal(app2.store.route.view, 'pricing');
  assert.equal(app2.store.route.day, '2026-12-10');
  assert.match(h2.doc.getElementById('v2-route-pane').innerHTML, /data-v2-subview="pricing"/);
  app2.dispose();

  // Cmd+K opens, respects IME composition, and Esc restores focus cleanly.
  const h3 = createNavHarness({ storedTab: 'gateway' });
  const app3 = mountV2App(h3.win);
  await app3.ready;
  assert.equal(app3.store.route.id, 'gw-providers');

  const btnCmdk = h3.doc.getElementById('v2-btn-cmdk');
  const cmdkModal = h3.doc.getElementById('v2-cmdk-modal');
  const cmdkInput = h3.doc.getElementById('v2-cmdk-input');
  btnCmdk.focus();
  h3.win.dispatchEvent({ type: 'keydown', metaKey: true, key: 'k', preventDefault() {} });
  assert.equal(cmdkModal.hidden, false);
  assert.equal(h3.doc.activeElement, cmdkInput);

  // During IME composition, input events do not trigger premature search churn.
  const initialCount = h3.doc.getElementById('v2-cmdk-results').children.length;
  cmdkInput.dispatchEvent({ type: 'compositionstart' });
  cmdkInput.value = '清理';
  cmdkInput.dispatchEvent({ type: 'input' });
  assert.equal(h3.doc.getElementById('v2-cmdk-results').children.length, initialCount);
  cmdkInput.dispatchEvent({ type: 'compositionend' });
  assert.equal(h3.doc.getElementById('v2-cmdk-results').children.length, 1);

  h3.win.dispatchEvent({ type: 'keydown', key: 'Escape' });
  assert.equal(cmdkModal.hidden, true);
  assert.equal(h3.doc.activeElement, btnCmdk);

  // Mobile More sheet opens, navigates directly to cleanup, and highlights More button.
  const btnMore = h3.doc.getElementById('v2-btn-more');
  btnMore.focus();
  btnMore.click();
  assert.equal(h3.doc.getElementById('v2-more-sheet').hidden, false);
  await app3.navigate('cleanup');
  assert.equal(h3.doc.getElementById('v2-more-sheet').hidden, true);
  assert.equal(btnMore.classList.contains('active'), true);
  assert.match(h3.win.location.href, /tab=cleanup/);

  // History back returns cleanly to gw-providers.
  h3.win.location.href = 'http://127.0.0.1:20002/v2/?tab=gw-providers';
  h3.win.dispatchEvent({ type: 'popstate' });
  await new Promise((r) => setImmediate(r));
  assert.equal(app3.store.route.id, 'gw-providers');
  app3.dispose();
});

test('50 rapid tab switches keep 1 stream, reject late responses, dispose charts, and enforce domain contracts', async () => {
  let releaseSlowFleet = null;
  let fleetAborted = false;
  const h = createNavHarness({
    fetchHandler: async (url, opts) => {
      if (url.startsWith('/api/v2/devices/book') && !releaseSlowFleet) {
        opts?.signal?.addEventListener?.('abort', () => { fleetAborted = true; });
        await new Promise((resolve) => { releaseSlowFleet = resolve; });
        return { ok: true, status: 200, json: async () => ({ ok: true, device: { host: 'book', label: 'STALE-LATE-BOOK', metrics: {}, reachability: {} } }) };
      }
      return null;
    },
  });
  const app = mountV2App(h.win);
  await app.ready;
  assert.equal(h.streams.length, 1);
  assert.deepEqual(h.fetches.map((f) => f.url), ['/api/v2/summary']);

  // Start slow fleet load, then immediately switch to gw-logs -> fleet fetch is aborted & ignored.
  const slowNav = app.navigate('fleet');
  await app.navigate('gw-logs');
  assert.equal(fleetAborted, true);
  if (releaseSlowFleet) releaseSlowFleet();
  await slowNav;
  const gwHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.doesNotMatch(gwHtml, /STALE-LATE-BOOK/);
  // Gateway logs strictly show requested/routed/actual model and leave missing actual_model blank ("—").
  assert.match(gwHtml, /req-1/);
  assert.match(gwHtml, /gpt-5\.4-2026/);
  assert.match(gwHtml, /req-2[\s\S]*gemini-4-neon[\s\S]*fandai\/neon[\s\S]*—/);

  // Device view renders mobile device last-seen time + capabilities & mounts/disposes history chart cleanly.
  await app.navigate('fleet');
  const devHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(devHtml, /iPhone 15 Pro/);
  assert.match(devHtml, /最后发现/);
  assert.match(devHtml, /短信取码/);

  // Task view keeps executor running count separate from gateway in-flight count and shows thermal reason.
  await app.navigate('agents');
  const taskHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(taskHtml, /温控调度/);
  assert.match(taskHtml, /温度传感器未确认/);
  assert.match(taskHtml, /执行器运行中/);
  assert.match(taskHtml, /网关在途请求/);

  // Sensitive route (otp) loads on demand, never writes to localStorage/summary, and clears DOM on leave.
  await app.navigate('otp');
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /验证码接管/);
  await app.navigate('overview');
  assert.equal(h.doc.getElementById('v2-route-pane').innerHTML, '');

  // 50 consecutive tab switches keep a single stream and leave zero leaked charts/observers.
  const cycle = ['fleet', 'agents', 'gw-providers', 'gw-logs', 'projects', 'cleanup', 'overview'];
  for (let i = 0; i < 50; i += 1) {
    await app.navigate(cycle[i % cycle.length]);
  }
  assert.equal(h.streams.length, 1);
  const stats = app.getViewStats();
  assert.equal(stats.hasActiveChart, false);
  assert.equal(stats.hasActiveObserver, false);
  const resCounts = h.getResourceCounts();
  assert.equal(resCounts.chartInstances, resCounts.chartDisposes);
  assert.equal(resCounts.observerInstances, resCounts.observerDisconnects);

  // Hidden tab pauses periodic updates until visible again.
  h.doc.hidden = true;
  h.doc.dispatchEvent({ type: 'visibilitychange' });
  const fetchesBeforeHidden = h.fetches.length;
  h.win.tickInterval();
  assert.equal(h.fetches.length, fetchesBeforeHidden);
  app.dispose();
});

test('Swift native shell keeps popover visibility pause, wake recovery, and full-screen close state', () => {
  const swift = fs.readFileSync(path.join(__dirname, '../macos_app/FleetCockpitApp.swift'), 'utf8');
  assert.match(swift, /notifyPopoverVisibility\(true\)/);
  assert.match(swift, /notifyPopoverVisibility\(false\)/);
  assert.match(swift, /didWakeNotification/);
  assert.match(swift, /struct MainWindowCloseState/);
  assert.match(swift, /fleet-sleepless-changed/);
});

test('B2R1: fleet uses period query, syncs URL/back state, guards slow ECharts & requests, and disposes charts', async () => {
  let releaseSlowEcharts = null;
  const h = createNavHarness({ url: 'http://127.0.0.1:20002/v2/?tab=fleet' });
  const routePane = h.doc.getElementById('v2-route-pane');
  // Teach routePane to expose chart box & device switcher buttons parsed from rendered HTML.
  const origQueryAll = routePane.querySelectorAll.bind(routePane);
  routePane.querySelectorAll = (sel) => {
    if (sel === '[data-v2-chart="hw-history"]') {
      return routePane.innerHTML.includes('data-v2-chart="hw-history"') ? [{ tagName: 'DIV' }] : [];
    }
    const attrMatch = sel.match(/^\[(data-dev-(?:host|group|period))\]$/);
    if (attrMatch) {
      const attr = attrMatch[1];
      const prop = attr.replace(/^data-/, '').replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      const re = new RegExp(`${attr}="([^"]+)"`, 'g');
      const btns = [];
      let m;
      while ((m = re.exec(routePane.innerHTML)) !== null) {
        const b = h.doc.createElement('button');
        b.dataset[prop] = m[1];
        btns.push(b);
      }
      routePane._lastButtons = routePane._lastButtons || {};
      routePane._lastButtons[attr] = btns;
      return btns;
    }
    return origQueryAll(sel);
  };
  routePane.querySelector = (sel) => routePane.querySelectorAll(sel)[0] || null;

  const app = mountV2App(h.win);
  await app.ready;
  const histUrls = h.fetches.map((f) => f.url).filter((u) => u.startsWith('/api/hardware/history'));
  assert.equal(histUrls.length, 1);
  assert.equal(histUrls[0], '/api/hardware/history?host=book&period=24h');
  assert.doesNotMatch(histUrls[0], /[?&]range=/);
  assert.deepEqual(h.getResourceCounts(), { chartInstances: 1, chartDisposes: 0, observerInstances: 1, observerDisconnects: 0 });

  // Click Mac mini host -> syncs URL and fetches period=24h for mini.
  routePane._lastButtons['data-dev-host'].find((b) => b.dataset.devHost === 'mini').click();
  await new Promise((r) => setImmediate(r));
  assert.match(h.win.location.href, /tab=fleet/);
  assert.match(h.win.location.href, /host=mini/);
  assert.match(h.win.location.href, /period=24h/);
  assert.ok(h.fetches.some((f) => f.url === '/api/hardware/history?host=mini&period=24h'));

  // Click 7d period -> syncs URL and fetches period=7d.
  routePane._lastButtons['data-dev-period'].find((b) => b.dataset.devPeriod === '7d').click();
  await new Promise((r) => setImmediate(r));
  assert.match(h.win.location.href, /period=7d/);
  assert.ok(h.fetches.some((f) => f.url === '/api/hardware/history?host=mini&period=7d'));

  // Click network group -> syncs URL & disposes active hardware chart and observer.
  routePane._lastButtons['data-dev-group'].find((b) => b.dataset.devGroup === 'network').click();
  await new Promise((r) => setImmediate(r));
  assert.match(h.win.location.href, /group=network/);
  const afterNet = h.getResourceCounts();
  assert.equal(afterNet.chartInstances, afterNet.chartDisposes);
  assert.equal(afterNet.observerInstances, afterNet.observerDisconnects);
  assert.equal(app.getViewStats().hasActiveChart, false);

  // Popstate back to /v2/?tab=fleet restores default host=book, group=hardware, period=24h.
  h.win.location.href = 'http://127.0.0.1:20002/v2/?tab=fleet';
  h.win.dispatchEvent({ type: 'popstate' });
  await new Promise((r) => setImmediate(r));
  assert.equal(app.store.route.host, '');
  assert.equal(h.fetches[h.fetches.length - 4].url, '/api/hardware/history?host=book&period=24h');

  // Slow ECharts script load finishing AFTER switching away must not mount a stale chart.
  const origEcharts = h.win.echarts;
  h.win.echarts = null;
  let createdScript = null;
  const origAppend = h.doc.head.appendChild.bind(h.doc.head);
  h.doc.head.appendChild = (node) => {
    createdScript = node;
    return origAppend(node);
  };
  const beforeSlow = h.getResourceCounts().chartInstances;
  await app.navigate('fleet', { host: 'book', group: 'hardware', period: '24h' });
  assert.ok(createdScript && createdScript.src === '/vendor/echarts.min.js');
  await app.navigate('agents');
  h.win.echarts = origEcharts;
  releaseSlowEcharts = createdScript.onload;
  releaseSlowEcharts();
  await new Promise((r) => setImmediate(r));
  assert.equal(h.getResourceCounts().chartInstances, beforeSlow);
  assert.equal(app.getViewStats().hasActiveChart, false);
  app.dispose();
});

test('verification keeps reported and routed names separate and marks old Mini samples at display time', async () => {
  const route = '/api/magpie/verification?period=24h';
  let age = 121000, state = 'ok';
  const h = createNavHarness({
    url: 'http://127.0.0.1:20002/v2/?tab=gw-verification',
    fetchHandler: async (url) => url === route ? {
      ok: true, status: 200, json: async () => ({
        ok: true, time: new Date().toISOString(),
        devices: {book:{state:'ok',total:1}, mini:{state,at:new Date(Date.now()-age).toISOString(),total:1}},
        recent:[{agent:'safe',time:new Date().toISOString(),device:'mini',provider:'provider',requested:'alpha',
          routed:'beta',wire:'',served:'',verdict:'failed'}],
      }),
    } : null,
  });
  const app = mountV2App(h.win);
  await app.ready;
  const html = ()=>h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(html(), /采样过期/);
  assert.match(html(), /网关 provider · beta/);
  assert.match(html(), /上游自报 未核验.*失败/);
  assert.doesNotMatch(html(), /发出 未记录/);
  for(const pair of [[1000,'partial'],[1000,'ok'],[1000,'stale'],[1000,'missing']]){
    [age,state]=pair;
    await app.navigate('overview');
    await app.navigate('gw-verification');
    assert.equal(html().includes('采样过期'),state==='stale');
    assert.equal(html().includes('不完整'),state==='partial');
    assert.equal(html().includes('暂无采样'),state==='missing');
  }
  app.dispose();
});

test('B2R1: benchmarks day & logs app_type params forwarded; real get_request_logs keeps recorded model and blank chain', async () => {
  const h = createNavHarness({
    url: 'http://127.0.0.1:20002/v2/?tab=gw-benchmarks&day=2026-12-10',
    fetchHandler: async (url) => {
      if (url.startsWith('/api/model-benchmarks')) {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true, date: '2026-12-13', usage_date: '2026-12-10',
            models: [{ id: 'gpt-5.4', clients: ['codex'] }],
          }),
        };
      }
      if (url.startsWith('/api/magpie/logs')) {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            logs: [{
              time: '2026-12-13T12:05:00+08:00',
              app_type: 'codex',
              provider: 'packy',
              host: 'book',
              model: 'gpt-5.4-real-only',
              status: 200,
              source: 'magpie',
            }],
          }),
        };
      }
      if (url.startsWith('/api/magpie/analytics')) {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            summary: { request_count: 0, total_cost_usd: null, cache_hit_rate: 0 },
          }),
        };
      }
      return null;
    },
  });
  const app = mountV2App(h.win);
  await app.ready;
  assert.ok(h.fetches.some((f) => f.url === '/api/model-benchmarks?day=2026-12-10'));
  assert.equal(h.doc.getElementById('v2-link-classic').getAttribute('href'), '/?tab=gw-benchmarks&day=2026-12-10');

  await app.navigate('gw-benchmarks', { view: 'pricing', day: '2026-12-10' });
  assert.equal(h.doc.getElementById('v2-link-classic').getAttribute('href'), '/?tab=gw-pricing&day=2026-12-10');

  await app.navigate('gw-logs', { app: 'codex' });
  assert.ok(h.fetches.some((f) => f.url === '/api/magpie/logs?limit=40&app_type=codex'));
  assert.equal(h.doc.getElementById('v2-link-classic').getAttribute('href'), '/?tab=gw-logs&app=codex');
  const logsHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(logsHtml, /记录模型/);
  assert.match(logsHtml, /magpie · packy · codex/);
  assert.match(logsHtml, /12:05:00/);
  // Recorded model appears once, while requested/routed/actual chain columns stay strictly "—".
  assert.match(
    logsHtml,
    /<td class="v2-mono">gpt-5\.4-real-only<\/td>\s*<td class="v2-mono">—<\/td>\s*<td class="v2-mono">—<\/td>\s*<td class="v2-mono">—<\/td>\s*<td class="v2-mono">200<\/td>/,
  );

  await app.navigate('gw-usage', { view: 'analytics', app: 'codex' });
  assert.ok(h.fetches.some((f) => f.url === '/api/magpie/analytics?period=today&limit=10&app_type=codex'));
  assert.equal(h.doc.getElementById('v2-link-classic').getAttribute('href'), '/?tab=gw-usage&view=analytics&app=codex');
  app.dispose();
});

test('B2R1: real /api/monitor payload renders without summary, and legacy monitor.js handles missing date/asr_scope', async () => {
  const h = createNavHarness({
    url: 'http://127.0.0.1:20002/v2/?tab=monitor',
    fetchHandler: async (url) => {
      if (url === '/api/monitor') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            date: '2026-12-13',
            devices: {
              book: {
                gateway_state: 'ok', scanner_state: 'ok', collected_at: '2026-12-13T12:00:00',
                gateway: [{ messages: 12, tokens: 3400, cost_usd: 0.45 }],
                activity: [{ messages: 5, tokens: 900 }],
              },
              mini: {
                gateway_state: 'ok', scanner_state: 'ok', stale: true, transport: 'tailscale_http',
                gateway: [], activity: [],
              },
            },
          }),
        };
      }
      return null;
    },
  });
  const app = mountV2App(h.win);
  await app.ready;
  const monHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(monHtml, /2026-12-13/);
  assert.match(monHtml, />12</);
  assert.match(monHtml, /\$0\.45/);
  assert.match(monHtml, />5</);
  assert.match(monHtml, /MacBook Pro/);
  assert.match(monHtml, /最后可用快照/);
  assert.equal(h.doc.getElementById('v2-link-classic').getAttribute('href'), '/?tab=monitor');
  app.dispose();

  // Legacy frontend/monitor.js regression: missing payload.date + missing asr_scope must not throw.
  const monitorSrc = fs.readFileSync(path.join(__dirname, '../frontend/monitor.js'), 'utf8');
  const sandbox = { window: {}, Intl, Date, Number, Object, Array, Map, Set, Math, String };
  vm.runInNewContext(monitorSrc, sandbox);
  const esc = (s) => String(s ?? '');
  const bars = () => '<div class="bars"></div>';
  const filter = { host: 'both', mode: 'gateway', period: 'day', tool: '', model: '', project: '' };
  const html1 = sandbox.window.FleetMonitor.render({ ok: true, devices: { book: {}, mini: {} } }, filter, esc, bars, null);
  assert.match(html1, /用量监控/);
  const html2 = sandbox.window.FleetMonitor.render({ ok: true }, filter, esc, bars, null);
  assert.match(html2, /用量监控/);
});

test('B2R1: real backend shapes for network, tasks, skills, billing/ledger, login-hub, bitwarden, data-hub + error vs empty', async () => {
  let failEndpoints = new Set();
  const h = createNavHarness({
    fetchHandler: async (url) => {
      if (failEndpoints.has(url)) {
        return { ok: false, status: 500, json: async () => ({ ok: false, reason: 'injected_error' }) };
      }
      if (url === '/api/network-hub') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            transport_mode: { mode: 'tailscale' },
            book_wifi: { ssid: 'Studio5G' },
            links_matrix: [{ id: 'ts', name: 'Tailscale 加密组网', status: 'ok', mode: '直连', detail: '192.0.2.12 ⇄ 192.0.2.11' }],
            tailscale: {
              ok: true,
              peers: [
                { id: 'mini', hostname: 'mac-mini', os: 'macOS', online: true },
                { id: 'ip1', hostname: 'My-iPhone', os: 'iOS', online: false, last_seen: '2026-12-13T10:00:00+08:00' },
              ],
            },
          }),
        };
      }
      if (url === '/api/agents') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            high_risk_approvals: [{ id: 'ap1', source: 'rsi', title: '升级网页通道', summary: '评分 90/100' }],
          }),
        };
      }
      if (url === '/api/automations') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            tasks: [{ id: 'c1', name: '晚间飞书日报', host: 'mini', host_label: 'Mac mini 24h', status: 'warn', error_zh: '缺少飞书凭据', last_run: '2026-12-13T08:00:00+08:00' }],
          }),
        };
      }
      if (url === '/api/skills/book') {
        return { ok: true, status: 200, json: async () => ({ ok: true, skills: [{ name: 'book-skill-1', source: 'codex' }] }) };
      }
      if (url === '/api/skills/mini') {
        return { ok: true, status: 200, json: async () => ({ ok: true, rows: [{ name: 'mini-skill-1', sources: ['hermes'] }] }) };
      }
      if (url === '/api/billing/hub') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            summary: { total_items: 2, alert_count: 1, cny_balance_total: 128.5, usd_balance_total: 14.2 },
            alerts: [{ id: 'ql', name: '青蓝API', level: 'warn' }],
            groups: [{ id: 'relay', title: '中转站', items: [{ id: 'ql', name: '青蓝API', balance: 128.5, currency: 'CNY', alert_reason: '余额偏低' }] }],
          }),
        };
      }
      if (url === '/api/ledger') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true, month: '2026-12', expense_total: 356.8, income_total: 0,
            entries: [{ tx_date: '2026-12-13', method: '微信', category: '餐饮', note: '牛肉面', amount: 28 }],
          }),
        };
      }
      if (url === '/api/login-hub') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true, attention_count: 1,
            groups: [{ id: 'cookie', title: 'Cookie 平台', items: [{ id: 'xhs', name: '小红书', status: 'warn', status_zh: 'Mini Chrome 待扫码', detail: '已入库 334 篇' }] }],
          }),
        };
      }
      if (url === '/api/bitwarden/') {
        return { ok: true, status: 200, json: async () => ({ ok: true, status: 'locked', unlocked: false }) };
      }
      if (url === '/api/topology/registry') {
        return { ok: true, status: 200, json: async () => ({ ok: true, items: [{ id: 'n1', label: '飞书入口', lane: 'input' }] }) };
      }
      return null;
    },
  });
  const app = mountV2App(h.win);
  await app.ready;

  // Network group + Tailscale mobile peer derivation.
  await app.navigate('fleet', { host: 'book', group: 'network', period: '24h' });
  const netHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(netHtml, /Tailscale 加密组网/);
  assert.match(netHtml, /Studio5G/);
  assert.match(netHtml, /My-iPhone/);

  // Agents view renders high_risk_approvals + real automations error_zh.
  await app.navigate('agents');
  const agHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(agHtml, /升级网页通道/);
  assert.match(agHtml, /晚间飞书日报/);
  assert.match(agHtml, /缺少飞书凭据/);

  // Skills view reads mini rows.
  await app.navigate('gw-skills');
  const skHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(skHtml, /book-skill-1/);
  assert.match(skHtml, /mini-skill-1/);

  // Billing + Ledger view reads groups[].items and /api/ledger.
  await app.navigate('billing-ledger');
  const blHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(blHtml, /青蓝API/);
  assert.match(blHtml, /¥128\.50/);
  assert.match(blHtml, /¥356\.80/);
  assert.match(blHtml, /牛肉面/);

  // Login Hub reads groups[].items.
  await app.navigate('login-hub');
  const lhHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(lhHtml, /小红书/);
  assert.match(lhHtml, /Mini Chrome 待扫码/);

  // Bitwarden reads status string.
  await app.navigate('bitwarden');
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /已锁定/);

  // Data Hub reads topology.items.
  await app.navigate('data-hub');
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /飞书入口/);

  // Read failures render distinct error state (.v2-err-note / data-v2-error="1") instead of empty state.
  failEndpoints = new Set(['/api/skills/mini', '/api/ledger', '/api/login-hub']);
  await app.navigate('gw-skills');
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /data-v2-error="1"/);
  await app.navigate('billing-ledger');
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /data-v2-error="1"/);
  await app.navigate('login-hub');
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /data-v2-error="1"/);
  app.dispose();
});

test('B2R1: mobile homepage device rows include CPU and 内存 short labels styled for <=768px', async () => {
  const h = createNavHarness({ url: 'http://127.0.0.1:20002/v2/' });
  const app = mountV2App(h.win);
  await app.ready;
  const labels = h.doc.getElementById('v2-devices').querySelectorAll('.v2-mobile-label').map((n) => n.textContent);
  assert.ok(labels.includes('CPU'));
  assert.ok(labels.includes('内存'));
  const css = fs.readFileSync(path.join(__dirname, '../frontend/v2/styles.css'), 'utf8');
  assert.match(css, /\.v2-mobile-label\s*\{\s*display:\s*none;/);
  assert.match(css, /@media\s*\(max-width:\s*768px\)[\s\S]*?\.v2-mobile-label\s*\{\s*display:\s*inline;/);
  app.dispose();
});

test('B2R2: fc_tab_v7=gateway restores gw-providers, hashchange overrides stale query while keeping query-first & back', async () => {
  // 1. fc_tab_v7=gateway recovers gw-providers even if fc_v2_tab had an older route.
  const h1 = createNavHarness({ url: 'http://127.0.0.1:20002/v2/', storedTab: 'projects' });
  h1.storage.set('fc_tab_v7', 'gateway');
  const app1 = mountV2App(h1.win);
  await app1.ready;
  assert.equal(app1.store.route.id, 'gw-providers');
  app1.dispose();

  // 2. Initial load with ?tab=overview#monitor keeps query priority (overview).
  const h2 = createNavHarness({ url: 'http://127.0.0.1:20002/v2/?tab=overview#monitor' });
  const app2 = mountV2App(h2.win);
  await app2.ready;
  assert.equal(app2.store.route.id, 'overview');

  // 3. Runtime location.hash = '#monitor' on /v2/?tab=overview navigates to gw-usage(monitor) & clears hash.
  h2.win.location.href = 'http://127.0.0.1:20002/v2/?tab=overview#monitor';
  h2.win.dispatchEvent({
    type: 'hashchange',
    oldURL: 'http://127.0.0.1:20002/v2/?tab=overview',
    newURL: 'http://127.0.0.1:20002/v2/?tab=overview#monitor',
  });
  await new Promise((r) => setImmediate(r));
  assert.equal(app2.store.route.id, 'gw-usage');
  assert.equal(app2.store.route.view, 'monitor');
  assert.match(h2.win.location.href, /tab=gw-usage/);
  assert.match(h2.win.location.href, /view=monitor/);
  assert.equal(h2.win.location.hash, '');

  // 4. Popstate back to /v2/?tab=overview restores overview cleanly.
  h2.win.location.href = 'http://127.0.0.1:20002/v2/?tab=overview';
  h2.win.dispatchEvent({ type: 'popstate' });
  await new Promise((r) => setImmediate(r));
  assert.equal(app2.store.route.id, 'overview');

  // 5. Native bridge helper window.fleetNavigateTab works directly.
  assert.equal(typeof h2.win.fleetNavigateTab, 'function');
  await h2.win.fleetNavigateTab('gw-pricing');
  assert.equal(app2.store.route.id, 'gw-benchmarks');
  assert.equal(app2.store.route.view, 'pricing');
  app2.dispose();

  // 6. Swift shell uses fleetNavigateTab with hash fallback and pre-hides popover.
  const swift = fs.readFileSync(path.join(__dirname, '../macos_app/FleetCockpitApp.swift'), 'utf8');
  assert.match(swift, /window\.fleetNavigateTab/);
  assert.match(swift, /__FLEET_POPOVER_INITIAL_HIDDEN__/);
  assert.match(swift, /view === popoverWebView && !popover\.isShown/);
});

test('B2R2: mobile topbar uses clean two-row layout without multi-line crowding', () => {
  const css = fs.readFileSync(path.join(__dirname, '../frontend/v2/styles.css'), 'utf8');
  assert.match(css, /@media\s*\(max-width:\s*768px\)[\s\S]*?\.v2-topbar\s*\{[^}]*flex-direction:\s*column/);
  assert.match(css, /@media\s*\(max-width:\s*768px\)[\s\S]*?\.v2-brand-text\s*\{[^}]*display:\s*flex/);
  assert.match(css, /@media\s*\(max-width:\s*768px\)[\s\S]*?\.v2-subtitle\s*\{[^}]*white-space:\s*nowrap/);
  assert.match(css, /@media\s*\(max-width:\s*768px\)[\s\S]*?\.v2-actions\s*\{[^}]*grid-template-columns:\s*repeat\(4,\s*minmax\(0,\s*1fr\)\)/);
});

test('B2R2: stateless automation separates unknown/approval/abnormal; sync button and live SSE refresh current view', async () => {
  let logRound = 0;
  const h = createNavHarness({
    url: 'http://127.0.0.1:20002/v2/?tab=agents',
    fetchHandler: async (url) => {
      if (url === '/api/automations') {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            tasks: [
              { name: '未执行样例', healthy: true },
              { name: '审核样例', status: 'pending_approval' },
              { name: '故障样例', healthy: false, error_zh: '超时' },
            ],
          }),
        };
      }
      if (url.startsWith('/api/magpie/logs')) {
        logRound += 1;
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            logs: [{ time: '2026-12-13T12:00:00+08:00', source: 'magpie', model: `sync-round-${logRound}`, status: 200 }],
          }),
        };
      }
      return null;
    },
  });
  const app = mountV2App(h.win);
  await app.ready;
  const taskHtml = h.doc.getElementById('v2-route-pane').innerHTML;
  assert.match(taskHtml, /未执行样例[\s\S]*状态未知/);
  assert.doesNotMatch(taskHtml, /未执行样例[\s\S]{0,180}最近已运行/);
  assert.match(taskHtml, /审核样例[\s\S]*待审批/);
  assert.match(taskHtml, /故障样例[\s\S]*异常/);

  // Live SSE change event updates current active agents view immediately.
  const stream = h.streams[0];
  stream.listeners.get('change')({
    data: JSON.stringify({
      epoch: 'e-b2',
      cursor: 2,
      kind: 'tasks_updated',
      tasks: { running_count: 4, pending_approvals: 3, abnormal_count: 1, state: 'fresh', items: [{ id: 'live-1', name: 'live-sse-job', host: 'mini', status: 'running' }] },
    }),
  });
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /live-sse-job/);
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, />4</);

  // Live SSE telemetry event updates current active fleet view immediately.
  await app.navigate('fleet', { host: 'book', group: 'hardware', period: '24h' });
  stream.listeners.get('telemetry')({
    data: JSON.stringify({
      epoch: 'e-b2',
      sample_seq: 2,
      host: 'book',
      metrics: { cpu_pct: { value: 77, state: 'fresh', sampled_at: new Date().toISOString() } },
    }),
  });
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /77%/);

  // Clicking Sync button on a non-overview route reloads that current view too.
  await app.navigate('gw-logs');
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /sync-round-1/);
  h.doc.getElementById('v2-btn-resync').click();
  await new Promise((r) => setImmediate(r));
  assert.match(h.doc.getElementById('v2-route-pane').innerHTML, /sync-round-2/);
  app.dispose();
});

test('B2R5: 390px gw-logs uses per-request key-value rows with all 6 labels and prevents single-char section titles', () => {
  const css = fs.readFileSync(path.join(__dirname, '../frontend/v2/styles.css'), 'utf8');
  assert.match(css, /\.v2-section-head\s*\{[^}]*flex-wrap:\s*wrap/);
  assert.match(css, /\.v2-section-head h2,\s*\.v2-section-head h3\s*\{[^}]*white-space:\s*nowrap/);
  assert.match(css, /@media\s*\(max-width:\s*768px\)[\s\S]*?\.v2-table\[data-v2-gw-logs\] thead\s*\{\s*display:\s*none;\s*\}/);
  for (const label of ['时间 / 来源', '记录模型', '请求模型', '转发模型', '实际返回模型', '状态']) {
    assert.ok(css.includes(`content: "${label}"`), `missing mobile key-value label ${label}`);
  }
});

test('B2R5: overview avoids claiming 双机平稳/正常 when devices lack data, and distinguishes missing task details from zero', async () => {
  const nowIso = new Date().toISOString();
  let summaryPayload = {
    ok: true, epoch: 'e-b2r5', cursor: 1, sample_seq: 1, generated_at: nowIso,
    devices: {},
    tasks: { running_count: 1, pending_approvals: 0, abnormal_count: 0, state: 'fresh', items: [] },
    gateway: { in_flight_requests: 0, today_cost_usd: { value: 0, unit: 'USD', state: 'fresh' }, state: 'fresh', routes: [] },
    incidents: [], recent_actions: [], history_health: { has_gap: false },
  };
  const h = createNavHarness({
    url: 'http://127.0.0.1:20002/v2/',
    fetchHandler: async (url) => {
      if (url === '/api/v2/summary') return { ok: true, status: 200, json: async () => structuredClone(summaryPayload) };
      if (url === '/api/sleepless') return { ok: true, status: 200, json: async () => ({ ok: true }) };
      return null;
    },
  });
  const app = mountV2App(h.win);
  await app.ready;

  // No device data -> must NOT show 双机运行平稳 / 正常!
  assert.doesNotMatch(h.doc.getElementById('v2-incidents').textContent, /双机运行平稳/);
  assert.doesNotMatch(h.doc.getElementById('v2-incidents-count').textContent, /当前无异常/);
  assert.doesNotMatch(h.doc.getElementById('v2-history-health').textContent, /正常/);
  assert.match(h.doc.getElementById('v2-devices').textContent, /暂未采集/);

  // running_count=1 with items=[] -> must NOT say 没有运行中任务!
  const tl1 = h.doc.getElementById('v2-timeline').textContent;
  assert.doesNotMatch(tl1, /没有运行中/);
  assert.match(tl1, /运行中任务 1 项/);
  assert.match(tl1, /缺少明细/);

  // Sidebar sleepless initial read with missing fields ({ ok: true }) must NOT claim 未开启/已关闭!
  const slText = h.doc.getElementById('v2-sleepless-badge').textContent;
  assert.doesNotMatch(slText, /未开启|已关闭/);
  assert.match(slText, /状态未知/);

  // When both devices have fresh metrics and running_count=0, in_flight=0 -> now accurately shows 平稳 & 确无任务.
  summaryPayload = {
    ...summaryPayload,
    cursor: 2,
    devices: {
      book: { host: 'book', label: 'MacBook Pro', reachability: { device_online: true }, metrics: { cpu_pct: { value: 12, state: 'fresh', sampled_at: nowIso } } },
      mini: { host: 'mini', label: 'Mac mini', reachability: { device_online: true }, metrics: { cpu_pct: { value: 8, state: 'fresh', sampled_at: nowIso } } },
    },
    tasks: { running_count: 0, pending_approvals: 0, abnormal_count: 0, state: 'fresh', items: [] },
    gateway: { in_flight_requests: 0, today_cost_usd: { value: 0, unit: 'USD', state: 'fresh' }, state: 'fresh', routes: [] },
  };
  await app.loadSummaryAndMerge();
  assert.match(h.doc.getElementById('v2-incidents').textContent, /双机运行平稳/);
  assert.match(h.doc.getElementById('v2-history-health').textContent, /历史记录正常/);
  assert.match(h.doc.getElementById('v2-timeline').textContent, /确无运行中/);
  app.dispose();
});

test('B2R5: initial summary failure runs bounded backoff, pauses when hidden, recovers with 1 stream, and manual sync works after cap', async () => {
  let failSummary = true;
  let summaryCalls = 0;
  const timers = [];
  const h = createNavHarness({
    url: 'http://127.0.0.1:20002/v2/',
    fetchHandler: async (url) => {
      if (url === '/api/v2/summary') {
        summaryCalls += 1;
        if (failSummary) return { ok: false, status: 503, json: async () => ({ ok: false }) };
        return null; // fall through to defaultSummary
      }
      return null;
    },
  });
  h.win.setTimeout = (fn, ms) => {
    const rec = { fn, ms, cleared: false };
    timers.push(rec);
    return rec;
  };
  h.win.clearTimeout = (rec) => { if (rec) rec.cleared = true; };

  const app = mountV2App(h.win);
  await app.ready;
  assert.equal(summaryCalls, 1);
  assert.equal(h.streams.length, 0);
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 1500);

  // Hide tab -> pauses pending backoff timer; firing while hidden does nothing.
  h.doc.hidden = true;
  h.doc.dispatchEvent({ type: 'visibilitychange' });
  assert.equal(timers[0].cleared, true);
  assert.equal(summaryCalls, 1);

  // Unhide tab -> resumes initial load; still failing -> schedules next bounded retry.
  h.doc.hidden = false;
  h.doc.dispatchEvent({ type: 'visibilitychange' });
  await new Promise((r) => setImmediate(r));
  assert.equal(summaryCalls, 2);

  // Exhaust remaining bounded retries (1500, 3000, 6000, 12000 -> total 4 auto attempts, then stops).
  while (true) {
    const next = timers.find((t) => !t.cleared && !t.ran);
    if (!next) break;
    next.ran = true;
    next.fn();
    await new Promise((r) => setImmediate(r));
  }
  const callsAtCap = summaryCalls;
  assert.ok(callsAtCap <= 6, `bounded backoff must cap retries, got ${callsAtCap}`);
  assert.match(h.doc.getElementById('v2-meta').textContent, /上限/);
  assert.equal(h.streams.length, 0);

  // Backend recovers -> manual Sync recovers and opens strictly 1 stream!
  failSummary = false;
  h.doc.getElementById('v2-btn-resync').click();
  await new Promise((r) => setImmediate(r));
  assert.equal(h.streams.length, 1);
  assert.equal(app.store.snapshotLoaded, true);

  // Another manual Sync does NOT duplicate the stream.
  h.doc.getElementById('v2-btn-resync').click();
  await new Promise((r) => setImmediate(r));
  assert.equal(h.streams.length, 1);
  app.dispose();
});

test('B2R5: sidebar sleepless sync never treats missing fields as off and updates on confirmed state', async () => {
  let slResp = { ok: true, active: false }; // power.sleep_disabled missing -> unknown, not off!
  const h = createNavHarness({
    url: 'http://127.0.0.1:20002/v2/',
    fetchHandler: async (url) => {
      if (url === '/api/sleepless') return { ok: true, status: 200, json: async () => slResp };
      return null;
    },
  });
  const app = mountV2App(h.win);
  await app.ready;
  h.win.dispatchEvent({ type: 'fleet-sleepless-changed', detail: 'sync-1' });
  await new Promise((r) => setImmediate(r));
  assert.match(h.doc.getElementById('v2-sleepless-badge').textContent, /状态未知/);
  assert.doesNotMatch(h.doc.getElementById('v2-sleepless-badge').textContent, /未开启|已关闭/);

  slResp = { ok: true, active: true, mode_label: '合盖防休眠已开', power: { sleep_disabled: true } };
  h.win.dispatchEvent({ type: 'fleet-sleepless-changed', detail: 'sync-2' });
  await new Promise((r) => setImmediate(r));
  assert.equal(h.doc.getElementById('v2-sleepless-badge').textContent, '合盖防休眠已开');
  app.dispose();
});

test('B2R6: inspector empty state follows device coverage and refreshes when readings arrive', async () => {
  const nowIso = new Date().toISOString();
  let summaryPayload = {
    ok: true, epoch: 'e-b2r6', cursor: 1, sample_seq: 1, generated_at: nowIso,
    devices: {},
    tasks: { running_count: 0, pending_approvals: 0, abnormal_count: 0, state: 'fresh', items: [] },
    gateway: { in_flight_requests: 0, today_cost_usd: { value: 0, unit: 'USD', state: 'fresh' }, state: 'fresh', routes: [] },
    sleepless: { ok: true, active: false, mode_label: '合盖防休眠已关', power: { sleep_disabled: false } },
    incidents: [], recent_actions: [], history_health: { has_gap: false },
  };
  const h = createNavHarness({
    url: 'http://127.0.0.1:20002/v2/',
    fetchHandler: async (url) => {
      if (url === '/api/v2/summary') return { ok: true, status: 200, json: async () => structuredClone(summaryPayload) };
      return null;
    },
  });
  const app = mountV2App(h.win);
  await app.ready;
  const bodyEl = h.doc.getElementById('v2-inspector-body');

  // 1. No device readings -> neutral "等待双机读数", never "双机状态正常" or "当前无活动异常".
  assert.match(bodyEl.innerHTML, /等待双机读数/);
  assert.doesNotMatch(bodyEl.innerHTML, /双机状态正常|当前无活动异常|class="good"/);

  // 2. Only 1 device fresh -> warn "部分设备待确认" (inspectorSignature updates).
  summaryPayload = {
    ...summaryPayload,
    cursor: 2,
    devices: {
      book: { host: 'book', label: 'MacBook Pro', reachability: { device_online: true }, metrics: { cpu_pct: { value: 18, state: 'fresh', sampled_at: nowIso } } },
      mini: { host: 'mini', label: 'Mac mini', reachability: { device_online: false }, metrics: {} },
    },
  };
  await app.loadSummaryAndMerge();
  assert.match(bodyEl.innerHTML, /部分设备待确认/);
  assert.match(bodyEl.innerHTML, /class="warn"/);
  assert.doesNotMatch(bodyEl.innerHTML, /双机状态正常|当前无活动异常/);

  // 3. Both devices fresh & online -> refreshes to "当前无活动异常" & "双机状态正常".
  summaryPayload = {
    ...summaryPayload,
    cursor: 3,
    devices: {
      book: { host: 'book', label: 'MacBook Pro', reachability: { device_online: true }, metrics: { cpu_pct: { value: 18, state: 'fresh', sampled_at: nowIso } } },
      mini: { host: 'mini', label: 'Mac mini', reachability: { device_online: true }, metrics: { cpu_pct: { value: 11, state: 'fresh', sampled_at: nowIso } } },
    },
  };
  await app.loadSummaryAndMerge();
  assert.match(bodyEl.innerHTML, /当前无活动异常/);
  assert.match(bodyEl.innerHTML, /class="good"><b>双机状态正常/);
  app.dispose();
});
