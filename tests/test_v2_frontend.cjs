const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const v2Dir = path.resolve(__dirname, '../frontend/v2');
const {
  createV2Store,
  resolveSignalState,
  resolveSeverity,
  formatSignalValue,
  formatSourceName,
  formatZhTime,
  mountV2App,
} = require('../frontend/v2/app.js');

function createFakeDom(winRef) {
  class FakeClassList {
    constructor(node) {
      this._node = node;
      this._set = new Set();
    }
    add(...cls) { cls.forEach((c) => c && this._set.add(c)); }
    remove(...cls) { cls.forEach((c) => this._set.delete(c)); }
    contains(c) { return this._set.has(c); }
    toggle(c, force) {
      if (force === undefined) {
        if (this._set.has(c)) { this._set.delete(c); return false; }
        this._set.add(c); return true;
      }
      if (force) this._set.add(c); else this._set.delete(c);
      return Boolean(force);
    }
    setFromString(str) {
      this._set = new Set(String(str || '').split(/\s+/).filter(Boolean));
    }
    toString() { return Array.from(this._set).join(' '); }
  }

  class FakeElement {
    constructor(tagName, ownerDoc, id = '') {
      this.tagName = String(tagName || 'div').toUpperCase();
      this.ownerDocument = ownerDoc;
      this.id = id;
      this.children = [];
      this.parentNode = null;
      this.dataset = {};
      this.style = {};
      this.attrs = {};
      this.hidden = false;
      this.type = '';
      this._textContent = '';
      this._innerHTML = '';
      this._listeners = new Map();
      this.classList = new FakeClassList(this);
    }
    get className() { return this.classList.toString(); }
    set className(val) { this.classList.setFromString(val); }
    get textContent() {
      if (this.children.length) {
        return this.children.map((c) => c.textContent).join('');
      }
      return this._textContent;
    }
    set textContent(val) {
      this._textContent = String(val ?? '');
      this.children = [];
    }
    get innerHTML() { return this._innerHTML; }
    set innerHTML(val) {
      this._innerHTML = String(val ?? '');
      this.children = [];
      if (this.ownerDocument.activeElement && this.contains(this.ownerDocument.activeElement)) {
        this.ownerDocument.activeElement = this.ownerDocument.body;
      }
    }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    getAttribute(k) { return this.attrs[k] ?? null; }
    appendChild(child) {
      if (child.parentNode && child.parentNode !== this) child.parentNode.removeChild(child);
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      child.parentNode = this;
      this.children.push(child);
      return child;
    }
    insertBefore(child, ref) {
      if (child.parentNode && child.parentNode !== this) child.parentNode.removeChild(child);
      const oldIdx = this.children.indexOf(child);
      if (oldIdx >= 0) this.children.splice(oldIdx, 1);
      const idx = ref ? this.children.indexOf(ref) : -1;
      child.parentNode = this;
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) {
        this.children.splice(idx, 1);
        child.parentNode = null;
        if (this.ownerDocument.activeElement && child.contains(this.ownerDocument.activeElement)) {
          this.ownerDocument.activeElement = this.ownerDocument.body;
        }
      }
      return child;
    }
    contains(node) {
      let cur = node;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode;
      }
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
      const mAttrVal = sel.match(/^\[data-([a-z0-9-]+)="([^"]+)"\]$/);
      if (mAttrVal) {
        const key = mAttrVal[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        return this.dataset[key] === mAttrVal[2];
      }
      const mAttr = sel.match(/^\[data-([a-z0-9-]+)\]$/);
      if (mAttr) {
        const key = mAttr[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        return this.dataset[key] !== undefined;
      }
      if (sel.startsWith('.')) return this.classList.contains(sel.slice(1));
      return false;
    }
    querySelectorAll(sel) {
      const out = [];
      const walk = (node) => {
        for (const child of node.children) {
          if (child._matches(sel)) out.push(child);
          walk(child);
        }
      };
      walk(this);
      return out;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  }

  const docListeners = new Map();
  const doc = {
    activeElement: null,
    documentElement: null,
    body: null,
    _byId: new Map(),
    createElement(tag) { return new FakeElement(tag, doc); },
    getElementById(id) { return doc._byId.get(id) || null; },
    querySelector(sel) { return doc.body.querySelector(sel); },
    querySelectorAll(sel) { return doc.body.querySelectorAll(sel); },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = docListeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(ev) {
      for (const fn of (docListeners.get(ev.type) || []).slice()) fn(ev);
    },
  };
  doc.documentElement = new FakeElement('html', doc);
  doc.documentElement.setAttribute('data-theme', 'light');
  doc.body = new FakeElement('body', doc);
  doc.activeElement = doc.body;

  const ids = [
    'v2-devices', 'v2-kpis', 'v2-timeline', 'v2-activity-time',
    'v2-incidents', 'v2-incidents-count', 'v2-inspector', 'v2-inspector-title',
    'v2-inspector-body', 'v2-btn-back', 'v2-meta', 'v2-stream-dot',
    'v2-history-health', 'v2-btn-resync', 'v2-btn-theme', 'v2-theme-label',
  ];
  for (const id of ids) {
    const node = new FakeElement(id.startsWith('v2-btn') ? 'button' : 'div', doc, id);
    doc._byId.set(id, node);
    if (id !== 'v2-inspector-title' && id !== 'v2-inspector-body' && id !== 'v2-btn-back') {
      doc.body.appendChild(node);
    }
  }
  const inspector = doc.getElementById('v2-inspector');
  inspector.appendChild(doc.getElementById('v2-btn-back'));
  inspector.appendChild(doc.getElementById('v2-inspector-title'));
  inspector.appendChild(doc.getElementById('v2-inspector-body'));

  let selection = { isCollapsed: true, anchorNode: null, focusNode: null };
  let intervalFn = null;
  const timers = [];
  let lucideCalls = 0;

  const win = {
    document: doc,
    AbortController: globalThis.AbortController,
    lucide: { createIcons() { lucideCalls += 1; } },
    getSelection() { return selection; },
    setSelection(next) { selection = next; },
    setInterval(fn) { intervalFn = fn; return 1; },
    clearInterval() { intervalFn = null; },
    setTimeout(fn) { timers.push(fn); return timers.length; },
    clearTimeout() {},
    tickInterval() { if (intervalFn) intervalFn(); },
    getLucideCalls() { return lucideCalls; },
    ...(winRef || {}),
  };
  return { win, doc };
}

test('v2 static bundle stays lightweight and isolated from legacy entry', () => {
  const files = ['index.html', 'styles.css', 'routes.js', 'views.js', 'app.js'];
  let totalBytes = 0;
  for (const name of files) {
    const filePath = path.join(v2Dir, name);
    assert.ok(fs.existsSync(filePath), `missing frontend/v2/${name}`);
    totalBytes += fs.statSync(filePath).size;
  }
  assert.ok(totalBytes < 256 * 1024, `v2 own bundle unexpectedly large: ${totalBytes}`);
  const lucideBytes = fs.statSync(path.join(v2Dir, '../vendor/lucide.min.js')).size;
  assert.ok(totalBytes + lucideBytes < 1.5 * 1024 * 1024, `v2 total initial scripts exceed 1.50 MiB: ${totalBytes + lucideBytes}`);

  const html = fs.readFileSync(path.join(v2Dir, 'index.html'), 'utf8');
  assert.match(html, /\/vendor\/lucide\.min\.js/);
  assert.match(html, /\/v2\/routes\.js/);
  assert.match(html, /\/v2\/views\.js/);
  // Incidents section appears right after devices so mobile first screen shows both.
  assert.ok(html.indexOf('id="v2-devices"') < html.indexOf('id="v2-incidents"'));
  assert.ok(html.indexOf('id="v2-incidents"') < html.indexOf('id="v2-kpis"'));
  assert.doesNotMatch(html, /代次|游标|遥测/);
});

test('v2 store buffers pre-snapshot events, ignores duplicates/stale telemetry, and coalesces resync', () => {
  const { store, applySnapshot, ingestEvent } = createV2Store();

  // Events arriving before snapshot finishes are buffered.
  const buf1 = ingestEvent('change', {
    epoch: 'e-1', cursor: 4, kind: 'incident_updated',
    incident: { id: 'inc-early', title: '早到异常', device: 'mini', source: 'probe' },
  });
  assert.equal(buf1.buffered, true);

  const bufStale = ingestEvent('change', {
    epoch: 'e-1', cursor: 2, kind: 'incident_updated',
    incident: { id: 'inc-old', title: '过期事件', device: 'mini', source: 'probe' },
  });
  assert.equal(bufStale.buffered, true);

  const snapResult = applySnapshot({
    ok: true, epoch: 'e-1', cursor: 3, sample_seq: 10, generated_at: '2026-12-13T12:00:00+08:00',
    devices: { book: { metrics: {} }, mini: { metrics: {} } },
    tasks: { running_count: 1, pending_approvals: 0, abnormal_count: 0 },
    gateway: { in_flight_requests: 0, today_cost_usd: { value: 0, unit: 'USD', state: 'fresh' } },
    incidents: [], recent_actions: [],
  });
  assert.equal(snapResult.needResync, false);
  assert.equal(store.cursor, 4);
  assert.deepEqual(store.summary.incidents.map((i) => i.id), ['inc-early']);

  // Duplicate cursor is ignored.
  const dup = ingestEvent('change', { epoch: 'e-1', cursor: 4, kind: 'incident_cleared', id: 'inc-early' });
  assert.equal(dup.applied, false);
  assert.equal(dup.needResync, false);
  assert.equal(store.summary.incidents.length, 1);

  // Telemetry advances sampleSeq without overwriting reliable cursor, and ignores older sampleSeq.
  const telNew = ingestEvent('telemetry', {
    epoch: 'e-1', sample_seq: 12, host: 'book', device_online: true,
    metrics: { cpu_pct: { value: 18.5, unit: '%', state: 'fresh' } },
  });
  assert.equal(telNew.applied, true);
  assert.equal(store.sampleSeq, 12);
  assert.equal(store.cursor, 4);
  const telOld = ingestEvent('telemetry', {
    epoch: 'e-1', sample_seq: 11, host: 'book',
    metrics: { cpu_pct: { value: 99.0, unit: '%', state: 'fresh' } },
  });
  assert.equal(telOld.applied, false);
  assert.equal(store.summary.devices.book.metrics.cpu_pct.value, 18.5);

  // Gap or epoch change requires resync.
  assert.equal(ingestEvent('change', { epoch: 'e-1', cursor: 9, kind: 'tasks_updated' }).needResync, true);
  assert.equal(ingestEvent('telemetry', { epoch: 'e-2', sample_seq: 1, host: 'book' }).needResync, true);
  assert.equal(ingestEvent('resync', { epoch: 'e-1', cursor: 9, reason: 'cursor_evicted' }).needResync, true);
});

test('client-side freshness expires stale signals proactively and preserves real zero vs missing', () => {
  const freshUntil = '2026-12-13T12:00:20+08:00';
  const sigZero = { value: 0, unit: 'USD', state: 'fresh', fresh_until: freshUntil };
  const sigNull = { value: null, unit: 'USD', state: 'unavailable', fresh_until: null };

  assert.equal(resolveSignalState(sigZero, Date.parse('2026-12-13T12:00:10+08:00')), 'fresh');
  assert.equal(resolveSignalState(sigZero, Date.parse('2026-12-13T12:00:25+08:00')), 'stale');
  assert.equal(formatSignalValue(sigZero), '$0.00');
  assert.equal(formatSignalValue(sigNull), '—');
  assert.equal(resolveSeverity('warn').label, '待关注');
  assert.equal(resolveSeverity('err').label, '异常');
  assert.equal(formatSourceName('link:thunderbolt'), '雷雳直连');
  assert.equal(formatSourceName('book:hardware'), '本机硬件采样');
  assert.match(formatZhTime('2026-12-13T12:00:00+08:00', Date.parse('2026-12-13T12:00:05+08:00')), /5 秒前/);
});

test('v2 homepage startup issues at most 1 summary GET and 1 stream and coalesces resync', async () => {
  const elements = new Map();
  const ids = [
    'v2-devices', 'v2-kpis', 'v2-incidents', 'v2-incidents-count', 'v2-inspector-title',
    'v2-inspector-body', 'v2-btn-back', 'v2-meta', 'v2-stream-dot', 'v2-history-health',
    'v2-btn-resync', 'v2-btn-theme',
  ];
  for (const id of ids) {
    elements.set(id, {
      id, innerHTML: '', textContent: '', hidden: false, dataset: {},
      addEventListener() {}, querySelectorAll() { return []; },
    });
  }
  const bodyClasses = new Set();
  const fetches = [];
  const streams = [];
  let releaseSecondFetch = null;

  class FakeEventSource {
    constructor(url) {
      this.url = url;
      this.listeners = new Map();
      this.closed = false;
      streams.push(this);
    }
    addEventListener(type, fn) { this.listeners.set(type, fn); }
    emit(type, payload) {
      const fn = this.listeners.get(type);
      if (fn) fn({ data: JSON.stringify(payload) });
    }
    close() { this.closed = true; }
  }

  const makeSnap = (cursor) => ({
    ok: true, epoch: 'e-home', cursor, sample_seq: 1, generated_at: '2026-12-13T12:00:00+08:00',
    devices: {
      book: { host: 'book', label: 'MacBook Pro', reachability: { device_online: true }, metrics: {} },
      mini: { host: 'mini', label: 'Mac mini', reachability: { device_online: true }, metrics: {} },
    },
    tasks: { running_count: 0, pending_approvals: 0, abnormal_count: 0, state: 'fresh' },
    gateway: { in_flight_requests: 0, today_cost_usd: { value: 0, unit: 'USD', state: 'fresh' }, state: 'fresh' },
    incidents: [], recent_actions: [], history_health: { has_gap: false, queue_depth: 0, queue_capacity: 256 },
  });

  const win = {
    document: {
      documentElement: { getAttribute: () => 'light', setAttribute() {} },
      body: { classList: { add: (c) => bodyClasses.add(c), remove: (c) => bodyClasses.delete(c), contains: (c) => bodyClasses.has(c) } },
      getElementById: (id) => elements.get(id) || null,
    },
    EventSource: FakeEventSource,
    setInterval: () => 1,
    clearInterval() {},
    fetch: async (url) => {
      fetches.push(url);
      if (fetches.length === 2) {
        await new Promise((resolve) => { releaseSecondFetch = resolve; });
      }
      return { ok: true, status: 200, json: async () => makeSnap(fetches.length) };
    },
  };

  const app = mountV2App(win);
  await app.ready;
  assert.deepEqual(fetches, ['/api/v2/summary']);
  assert.equal(streams.length, 1);
  assert.match(streams[0].url, /^\/api\/v2\/stream\?after=1&epoch=e-home$/);

  // Two rapid resync events coalesce into a single /api/v2/summary request.
  streams[0].emit('resync', { epoch: 'e-home', cursor: 5, reason: 'cursor_evicted' });
  streams[0].emit('resync', { epoch: 'e-home', cursor: 6, reason: 'cursor_evicted' });
  assert.equal(fetches.length, 2);
  releaseSecondFetch();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(fetches.length, 2);
  app.dispose();
});

test('focus, DOM identity, pointerdown/selection, severity vs freshness, late detail guard, and mobile back', async () => {
  const nowIso = new Date().toISOString();
  const freshUntil = new Date(Date.now() + 60_000).toISOString();
  const streams = [];
  let resolveBookDetail = null;
  let bookSignal = null;

  class FakeEventSource {
    constructor(url) {
      this.url = url;
      this.readyState = 1;
      this.listeners = new Map();
      streams.push(this);
    }
    addEventListener(type, fn) { this.listeners.set(type, fn); }
    emit(type, payload) {
      const fn = this.listeners.get(type);
      if (fn) fn({ data: JSON.stringify(payload) });
    }
    close() { this.readyState = 2; }
  }

  const snap = {
    ok: true,
    epoch: 'e-ui',
    cursor: 2,
    sample_seq: 10,
    generated_at: nowIso,
    devices: {
      book: {
        host: 'book',
        label: 'MacBook Pro',
        reachability: { device_online: true, probe_readable: true, ssh_available: true, links: {} },
        metrics: {
          cpu_pct: { value: 32.0, unit: '%', source: 'book:hardware', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
          memory_pct: { value: 61.0, unit: '%', source: 'book:hardware', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
          temperature_c: { value: 56.0, unit: '°C', source: 'book:sensor', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
          down_kbps: { value: 120.0, unit: 'KiB/s', source: 'book:network', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
          up_kbps: { value: 18.0, unit: 'KiB/s', source: 'book:network', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
        },
        thermal_guard: { temperature_confirmed: true, thermal_policy: 'normal' },
        last_success_at: nowIso,
      },
      mini: {
        host: 'mini',
        label: 'Mac mini',
        reachability: { device_online: true, probe_readable: true, ssh_available: null, links: {} },
        metrics: {
          cpu_pct: { value: 14.0, unit: '%', source: 'mini:mini_probe', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
          memory_pct: { value: 48.0, unit: '%', source: 'mini:mini_probe', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
          temperature_c: { value: 49.0, unit: '°C', source: 'mini:sensor', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
          down_kbps: { value: 0, unit: 'KiB/s', source: 'mini:network', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
          up_kbps: { value: 0, unit: 'KiB/s', source: 'mini:network', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
        },
        thermal_guard: { temperature_confirmed: true, thermal_policy: 'normal' },
        last_success_at: nowIso,
      },
    },
    tasks: {
      running_count: 1,
      pending_approvals: 0,
      abnormal_count: 0,
      state: 'fresh',
      sampled_at: nowIso,
      fresh_until: freshUntil,
      items: [{ id: 'task:run:codex', name: 'codex', host: 'book', status: 'running', count: 1, updated_at: nowIso }],
    },
    gateway: {
      in_flight_requests: 0,
      today_cost_usd: { value: 0, unit: 'USD', source: 'magpie', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
      state: 'fresh',
      sampled_at: nowIso,
      fresh_until: freshUntil,
      routes: [],
    },
    incidents: [
      {
        id: 'link:mini:thunderbolt',
        severity: 'warn',
        device: 'mini',
        source: 'link:thunderbolt',
        title: 'mini 雷雳直连断开（Tailscale 仍可用）',
        detail: '单线路异常，不自动派单',
        observed_at: nowIso,
        affected_tasks: [],
        auto_dispatch_hermes: false,
        action: { label: '查看连接证据', tab: 'fleet' },
      },
    ],
    recent_actions: [],
    history_health: { has_gap: false, write_failures: 0, dropped_count: 0 },
  };

  const { win, doc } = createFakeDom({
    EventSource: FakeEventSource,
    fetch: async (url, opts) => {
      if (url === '/api/v2/summary') return { ok: true, status: 200, json: async () => structuredClone(snap) };
      if (url === '/api/v2/devices/book') {
        bookSignal = opts?.signal || null;
        await new Promise((resolve) => { resolveBookDetail = resolve; });
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            device: snap.devices.book,
            incidents: [],
          }),
        };
      }
      throw new Error(`unexpected fetch ${url}`);
    },
  });

  const app = mountV2App(win);
  await app.ready;

  // Local Lucide icons initialized; no developer jargon or noisy "最新" badges.
  assert.equal(win.getLucideCalls(), 1);
  assert.doesNotMatch(doc.getElementById('v2-meta').textContent, /代次|游标|遥测/);
  assert.doesNotMatch(doc.getElementById('v2-devices').textContent, /最新/);

  // Incident with severity="warn" renders "待关注" (data-severity="warn"), NEVER "已过期".
  const incBtn = doc.querySelector('[data-incident-id="link:mini:thunderbolt"]');
  assert.ok(incBtn);
  const sevTag = incBtn.querySelector('[data-severity="warn"]');
  assert.ok(sevTag);
  assert.equal(sevTag.textContent, '待关注');
  assert.equal(sevTag.dataset.state, undefined);
  assert.doesNotMatch(incBtn.textContent, /已过期/);
  assert.match(incBtn.textContent, /雷雳直连/);

  // Focus on [data-inspect-device="book"] survives 1s timer ticks AND live telemetry/change updates.
  const bookBtn = doc.querySelector('[data-inspect-device="book"]');
  const bookCard = doc.querySelector('[data-device-card="book"]');
  assert.ok(bookBtn && bookCard);
  bookBtn.focus();
  assert.equal(doc.activeElement, bookBtn);

  win.tickInterval();
  win.tickInterval();
  streams[0].emit('telemetry', {
    epoch: 'e-ui',
    sample_seq: 11,
    host: 'book',
    device_online: true,
    metrics: {
      cpu_pct: { value: 44.5, unit: '%', source: 'book:hardware', sampled_at: nowIso, fresh_until: freshUntil, state: 'fresh' },
    },
  });
  streams[0].emit('change', {
    epoch: 'e-ui',
    cursor: 3,
    kind: 'incident_updated',
    incident: { ...snap.incidents[0], title: 'mini 雷雳直连断开（已复核）' },
  });
  assert.equal(doc.querySelector('[data-inspect-device="book"]'), bookBtn);
  assert.equal(doc.querySelector('[data-device-card="book"]'), bookCard);
  assert.equal(doc.querySelector('[data-incident-id="link:mini:thunderbolt"]'), incBtn);
  assert.equal(doc.activeElement, bookBtn);
  assert.match(bookCard.textContent, /44\.5%/);

  // Pointerdown inside incidents preserves held node even if incident clears before pointerup.
  doc.dispatchEvent({ type: 'pointerdown', target: incBtn });
  streams[0].emit('change', { epoch: 'e-ui', cursor: 4, kind: 'incident_cleared', id: 'link:mini:thunderbolt' });
  assert.equal(doc.querySelector('[data-incident-id="link:mini:thunderbolt"]'), incBtn);
  doc.dispatchEvent({ type: 'pointerup', target: incBtn });
  assert.equal(doc.querySelector('[data-incident-id="link:mini:thunderbolt"]'), null);

  // Re-add incident so we can verify late /api/v2/devices/book reply cannot overwrite newer incident click.
  streams[0].emit('change', { epoch: 'e-ui', cursor: 5, kind: 'incident_updated', incident: snap.incidents[0] });
  const incBtn2 = doc.querySelector('[data-incident-id="link:mini:thunderbolt"]');
  assert.ok(incBtn2);
  bookBtn.click(); // starts slow /api/v2/devices/book
  incBtn2.click(); // newer user selection cancels slow book fetch
  assert.equal(bookSignal?.aborted, true);
  resolveBookDetail();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(doc.getElementById('v2-inspector-title').textContent, '异常详情');
  assert.equal(app.store.selectedDeviceDetail, null);

  // Mobile back button hides detail and restores focus to trigger button.
  assert.equal(doc.body.classList.contains('mobile-detail-open'), true);
  assert.equal(doc.getElementById('v2-btn-back').hidden, false);
  doc.getElementById('v2-btn-back').click();
  assert.equal(doc.body.classList.contains('mobile-detail-open'), false);
  assert.equal(doc.getElementById('v2-btn-back').hidden, true);
  assert.equal(doc.activeElement, incBtn2);

  // Theme toggle flips light <-> dark cleanly.
  doc.getElementById('v2-btn-theme').click();
  assert.equal(doc.documentElement.getAttribute('data-theme'), 'dark');
  assert.equal(doc.getElementById('v2-btn-theme').getAttribute('aria-pressed'), 'true');
  app.dispose();
});

test('initial summary failure, stream disconnect, anti-regression snapshot, and single-stream epoch reconnect', async () => {
  const streams = [];
  class FakeEventSource {
    constructor(url) {
      this.url = url;
      this.readyState = 0;
      this.listeners = new Map();
      streams.push(this);
    }
    addEventListener(type, fn) { this.listeners.set(type, fn); }
    emit(type, payload) {
      const fn = this.listeners.get(type);
      if (fn) fn({ data: JSON.stringify(payload) });
    }
    close() { this.readyState = 2; }
  }

  const makeSnap = (epoch, cursor, sampleSeq) => ({
    ok: true,
    epoch,
    cursor,
    sample_seq: sampleSeq,
    generated_at: new Date().toISOString(),
    devices: {
      book: { host: 'book', label: 'MacBook Pro', reachability: { device_online: true }, metrics: {} },
      mini: { host: 'mini', label: 'Mac mini', reachability: { device_online: true }, metrics: {} },
    },
    tasks: { running_count: 0, pending_approvals: 0, abnormal_count: 0, state: 'fresh', items: [] },
    gateway: { in_flight_requests: 0, today_cost_usd: { value: 0, unit: 'USD', state: 'fresh' }, state: 'fresh', routes: [] },
    incidents: [],
    recent_actions: [],
    history_health: { has_gap: false },
  });

  const responses = [
    { ok: false, status: 503 },
    { ok: true, status: 200, json: async () => makeSnap('e-1', 5, 20) },
    { ok: true, status: 200, json: async () => makeSnap('e-1', 3, 10) }, // regressive!
    { ok: true, status: 200, json: async () => makeSnap('e-2', 1, 1) },  // new server epoch!
  ];
  let callIdx = 0;

  const { win, doc } = createFakeDom({
    EventSource: FakeEventSource,
    fetch: async () => responses[Math.min(callIdx++, responses.length - 1)],
  });

  const app = mountV2App(win);
  await app.ready;
  // Initial fetch failure must NOT open an unanchored stream.
  assert.equal(streams.length, 0);
  assert.equal(app.store.streamState, 'unavailable');
  assert.match(doc.getElementById('v2-meta').textContent, /失败/);

  // Manual resync recovers and opens exactly 1 stream.
  await app.loadSummaryAndMerge();
  assert.equal(streams.length, 1);
  assert.equal(app.store.cursor, 5);
  assert.equal(app.store.sampleSeq, 20);

  // Transient onerror marks stale without opening a duplicate EventSource.
  streams[0].readyState = 0;
  streams[0].onerror();
  assert.equal(app.store.streamState, 'stale');
  assert.equal(streams.length, 1);

  // Regressive same-epoch snapshot is rejected (no state rollback) and keeps single stream.
  await app.loadSummaryAndMerge();
  assert.equal(app.store.cursor, 5);
  assert.equal(app.store.sampleSeq, 20);
  assert.equal(streams.length, 1);

  // New epoch closes old stream and opens exactly 1 new stream; old stream callbacks are ignored.
  await app.loadSummaryAndMerge();
  assert.equal(app.store.epoch, 'e-2');
  assert.equal(app.store.cursor, 1);
  assert.equal(streams.length, 2);
  assert.equal(streams[0].readyState, 2);
  streams[0].emit('change', { epoch: 'e-2', cursor: 2, kind: 'incident_updated', incident: { id: 'ghost' } });
  assert.equal(app.store.cursor, 1);
  assert.equal(app.store.summary.incidents.length, 0);
  app.dispose();
});
