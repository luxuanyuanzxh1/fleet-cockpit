const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../frontend/app.js'), 'utf8');
const visualHubSource = fs.readFileSync(path.join(__dirname, '../frontend/visual_hub.js'), 'utf8');
const boot = "document.addEventListener('DOMContentLoaded', boot);";
assert.ok(source.includes(boot));

// Run the real handlers and renderers. Record refreshes in place of starting the live console.
function fixture({ liveReads = false } = {}) {
  const nodes = new Map();
  const posts = [], reads = [], notices = [], refreshes = [], prompts = [];
  const pageEvents = new Map();
  function add(selector, props = {}) {
    const classes = new Set();
    const el = {
      dataset: {}, value: '', innerHTML: '', options: [], classList: classes,
      querySelectorAll: (s) => nodes.has(s) ? [nodes.get(s)] : [],
      ...props,
    };
    classes.remove = classes.delete;
    classes.contains = classes.has;
    classes.toggle = (name, on = !classes.has(name)) => on ? (classes.add(name), true) : (classes.delete(name), false);
    nodes.set(selector, el);
    return el;
  }
  add('#toast-stack', { appendChild: (el) => notices.push({ kind: el.className, text: el.textContent }) });
  const location = new URL('https://fixture.invalid/');
  const context = {
    document: {
      querySelector: (s) => nodes.get(s) || null,
      querySelectorAll: (s) => nodes.has(s) ? [nodes.get(s)] : [],
      createElement: () => ({ remove() {} }), documentElement: { setAttribute() {} }, addEventListener() {},
    },
    localStorage: { getItem: () => null }, location, URL, URLSearchParams,
    setTimeout() {}, clearTimeout() {}, confirm: () => true, prompt: () => prompts.shift(),
    window: { location, addEventListener: (name, handle) => pageEvents.set(name, handle), prompt: () => prompts.shift() },
    recordRefresh: (name) => refreshes.push(name),
  };
  const ui = { posts, reads, notices, refreshes, prompts, add, context, pageEvents, reply: { ok: true }, status: 200 };
  context.fetch = async (url, options) => {
    if (options?.method !== 'POST') {
      reads.push(url);
      return { ok: true, json: async () => ({ ok: true }) };
    }
    posts.push([url, JSON.parse(options.body)]);
    if (ui.offline) throw new Error('fixture offline');
    return { ok: ui.status >= 200 && ui.status < 300, status: ui.status, json: async () => {
      if (ui.invalidJson) throw new SyntaxError('fixture response');
      return ui.reply;
    } };
  };
  vm.runInNewContext(source.replace(boot, `
    ${liveReads ? '' : "loadTabData = async (tab) => recordRefresh(tab); loadOverview = async () => recordRefresh('overview');"}
    renderCurrentTab = () => recordRefresh('render');
    refreshAll = async () => recordRefresh('all');
    globalThis.app = { state, apiPost, loadTabData, bindStageEvents, initGlobalChrome, renderDrawerBody, renderOverview,
      renderProjects, renderCleanupCenter,
      renderMagpiePicker, renderAgents, renderGateway, renderModelBenchmarks, runSleeplessAction,
      updateSleeplessStatus, toggleSleeplessLid, mountTabParticleFlows, startLiveStream, touchHardwareDetail, renderWorkspaceRoutes, renderAutomations, renderFleet,
      setOverviewFlow: (value) => { overviewFlow = value; }, transcriptionNodePatch, portAuditSummary, buildAiRouteState };
  `), context);
  ui.app = context.app;
  ui.state = ui.app.state;
  ui.state.gatewayAppFilter = 'gemini';
  ui.state.magpie = {
    ok: true, providers: [{ id: 'first', name: 'First', app_type: 'gemini' }],
    live_state: { apps: { gemini: { effective_mode: 'route', stack_members: ['first'] } } },
    config: { routing_groups: [{ id: 'group/test', name: 'Test', members: ['first', 'other'], strategy: 'order' }] },
  };
  return ui;
}

test('overview renderer derives device CPU labels without relying on chrome scope', () => {
  const ui = fixture();
  ui.state.overview = {
    health_score: 88,
    book: { hardware: { cpu_pct: 12 } },
    mini: { online: false, hardware: { cpu_pct: 34 } },
    traffic: { combined: { rx_kbps: 1, tx_kbps: 2 } },
    alerts: [],
  };
  ui.state.sysDeep = {};
  const html = ui.app.renderOverview();
  assert.match(html, /Book 12% · Mini 离线/);
});

test('concurrent lifecycle observations do not imply an actual upstream model', () => {
  const ui = fixture();
  ui.state.monitor = { devices: { book: { collected_at: new Date().toISOString(), workspace_routes: {
    version: 1, sources: { magpie_lifecycle: 'ok' }, sessions: [{
      agent: 'codex', session: '123456789abc', workspace: 'project-0073', selected_model: 'selected', receipts: [],
      live_requests: [{ status: 'started', gateway_model: 'route-a', at: '2026-12-01T09:00:00+08:00' },
        { status: 'started', gateway_model: 'route-b', at: '2026-12-01T09:01:00+08:00' },
        { status: 'unknown', gateway_model: 'route-c', at: '2026-12-01T08:00:00+08:00' }],
    }],
  } }, mini: {} } };
  const html = ui.app.renderWorkspaceRoutes();
  assert.match(html, /请求中 2 项 · 上游结果待返回/);
  assert.match(html, /当前路由模型：<strong>route-a<\/strong>/);
  assert.match(html, /当前路由模型：<strong>route-b<\/strong>/);
  assert.match(html, /结果未知/);
  assert.match(html, /实际供应商：未观测/);
  const session = ui.state.monitor.devices.book.workspace_routes.sessions[0];
  session.live_requests = [{ status: 'unknown', requested_model: 'route-b', at: '2026-12-01T09:01:00+08:00' }];
  session.receipts = [{ status: 'http_ok', source: 'magpie', provider: 'old-provider', served_model: 'old-model', at: '2026-12-01T08:00:00+08:00' }];
  assert.match(ui.app.renderWorkspaceRoutes(), /最近请求结果未知/);
});

test('stale or invalid workspace snapshots never claim current requests or leases', () => {
  const ui = fixture();
  const session = { agent: 'hermes', session: '123456789abc', workspace: 'fixture', selected_model: 'model', receipts: [],
    turn_lease: { at: '2026-12-01T09:00:00+08:00' },
    live_requests: [{ status: 'started', phase: 'upstream', gateway_model: 'fixture-model', at: '2026-12-01T09:00:00+08:00' }] };
  const snap = { collected_at: new Date().toISOString(), workspace_routes: { version: 1, sources: {}, sessions: [session] } };
  ui.state.monitor = { devices: { book: snap, mini: {} } };
  assert.match(ui.app.renderWorkspaceRoutes(), /请求中 1 项/);
  for (const collectedAt of ['invalid', '', new Date(Date.now() - 121000).toISOString(), new Date(Date.now() + 31000).toISOString()]) {
    snap.collected_at = collectedAt;
    const html = ui.app.renderWorkspaceRoutes();
    assert.match(html, /当前请求状态未知/);
    assert.match(html, /上次记录的路由模型/);
    assert.doesNotMatch(html, /请求中 1 项/);
    assert.doesNotMatch(html, /上游处理中/);
  }
  snap.collected_at = new Date().toISOString();
  snap.stale = true;
  assert.match(ui.app.renderWorkspaceRoutes(), /当前请求状态未知/);
});

test('port audit displays observed risks and treats stale or incomplete audits as unknown', () => {
  const ui = fixture();
  const report = { ok: true, complete: true, scanned_at: new Date().toISOString(), static_duplicates: 0,
    known_risks: 0, unregistered: 1, wildcard_exposed: 0, tunnels_failed: 0 };
  assert.match(ui.app.portAuditSummary(report).text, /未登记 1/);
  assert.equal(ui.app.portAuditSummary(report).tone, 'warning');
  assert.match(ui.app.portAuditSummary({ ...report, complete: false }).text, /不完整/);
  assert.match(ui.app.portAuditSummary({ ...report, scanned_at: '2000-01-01T00:00:00Z' }).text, /已过期/);
  assert.match(ui.app.portAuditSummary(null).text, /尚未完成/);
});

test('slow dual-host port audit does not block project list loading', async () => {
  const ui = fixture({ liveReads: true });
  ui.state.tab = 'projects';
  let completeAudit;
  const waiting = new Promise(resolve => { completeAudit = resolve; });
  ui.context.fetch = async (url) => {
    assert.notEqual(url, '/api/projects');
    if (url === '/api/port-audit') return waiting;
    return { ok: true, json: async () => ({ ports: [] }) };
  };
  assert.equal(await ui.app.loadTabData('projects'), true);
  assert.equal(ui.state.portAudit, null);
  completeAudit({ ok: true, json: async () => ({ ok: true, complete: false }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.state.portAudit.complete, false);
});

test('automation panel distinguishes last result and service readiness from actual execution', () => {
  const ui = fixture();
  ui.state.automations = { total: 2, abnormal_count: 1, cron_count: 1, event_count: 1, weflow: {}, tasks: [
    { id:'a', name:'定时任务', status:'warn', trigger_type:'cron', trigger_label:'定时', host_label:'Mini', last_run:'10:00', last_result:'delivery_failed', observed_at:'10:05' },
    { id:'b', name:'事件任务', status:'ok', trigger_type:'event', trigger_label:'事件', host_label:'Book', last_run:'未观测执行记录', last_result:'服务就绪，任务执行状态未观测' },
  ] };
  ui.state.autoFilter = 'all';
  const html = ui.app.renderAutomations();
  assert.match(html, /最近结果：投递失败/);
  assert.match(html, /采集时间 10:05/);
  assert.match(html, /服务就绪，任务执行状态未观测/);
  assert.doesNotMatch(html, /持续运行中/);
});

test('transcription panel uses only observed receipts and shows unavailable sources', () => {
  const ui = fixture();
  ui.state.automations = { total: 0, abnormal_count: 0, cron_count: 0, event_count: 0, tasks: [] };
  ui.state.overview = { mini: { transcription_progress: { source: 'ok', tasks: [
    { status: 'running', stage: 'transcribing', completed: 2, total: 5, updated_at: 1000 },
    { status: 'unknown', stage: 'archiving', updated_at: 1001 },
  ] } } };
  let html = ui.app.renderAutomations();
  assert.match(html, /语音转写/);
  assert.match(html, /2 \/ 5/);
  assert.match(html, /结果未知/);
  ui.state.overview.mini.transcription_progress.source = 'unreadable';
  html = ui.app.renderAutomations();
  assert.match(html, /回执读取失败/);
  assert.doesNotMatch(html, /2 \/ 5/);
});

test('overview updates only observed device nodes and does not treat relay as failure', () => {
  const ui = fixture();
  const updates = [];
  let stream;
  ui.context.EventSource = class {
    constructor() { stream = this; this.handlers = {}; }
    addEventListener(name, callback) { this.handlers[name] = callback; }
    close() {}
  };
  ui.context.setInterval = () => 1;
  ui.context.clearInterval = () => {};
  ui.state.live = true;
  ui.state.tab = 'overview';
  ui.state.overview = { book: { hardware: {} }, mini: { hardware: {} }, traffic: { combined: {} } };
  ui.app.setOverviewFlow({ updateNodes: (nodes, edges) => updates.push({ nodes, edges }) });
  ui.app.startLiveStream();
  stream.handlers.pulse({ data: JSON.stringify({ ts: 'a', mini_online: true, mini_cpu: 23, mini_mem: 51, book_cpu: 12 }) });
  assert.equal(updates[0].nodes.find(n => n.id === 'hw-mini').sub, '独立出网 · CPU 23% · 内存 51%');
  assert.equal(updates[0].nodes.find(n => n.id === 'net-ts').statusText, '跨机可用');
  stream.handlers.pulse({ data: JSON.stringify({ ts: 'b', mini_online: false }) });
  assert.equal(updates[1].nodes.find(n => n.id === 'hw-mini').sub, '设备不可达 · 等待恢复');
  assert.equal(updates[1].edges[1].state, 'err');
  stream.handlers.pulse({ data: JSON.stringify({ ts: 'c', mini_online: true, mini_cpu: 8, mini_mem: 30 }) });
  assert.equal(updates[2].nodes.find(n => n.id === 'hw-mini').state, 'ok');
  assert.equal(updates[2].edges[1].state, 'ok');
});

test('AI route nodes appear only for live Magpie requests while connectivity stays visible', () => {
  const ui = fixture();
  vm.runInNewContext(visualHubSource, ui.context);
  const model = ui.app.buildAiRouteState({
    trace: {
      live_activity: { source: 'ok', observed_at: new Date().toISOString(), routes: [
        { app_type: 'codex', provider_id: 'qinglan', model: 'deepseek-v4.1-flash', count: 2 },
      ] },
      provider_connectivity: [
        { provider_id: 'qinglan', status_code: 200, state: 'ok', observed_at: '2026-12-01T21:00:00+08:00' },
        { provider_id: 'fandai-gemini', status_code: 200, state: 'ok', observed_at: '2026-12-01T21:01:00+08:00' },
        { provider_id: 'codex', status_code: 429, state: 'err', observed_at: '2026-12-01T20:00:00+08:00' },
      ],
    },
  }, 'gpt-6.2-sol');
  assert.equal(model.clients.find(c => c.id === 'ai-client-codex').hidden, false);
  assert.equal(model.clients.find(c => c.id === 'ai-client-claude').hidden, true);
  assert.equal(model.routes.find(r => r.id === 'route-qinglan').hidden, false);
  assert.equal(model.routes.find(r => r.id === 'route-fandai').hidden, true);
  assert.equal(model.routes.find(r => r.id === 'route-chatgpt').hidden, false);
  assert.equal(model.routes.find(r => r.id === 'route-chatgpt').state, 'err');
  assert.equal(model.routes.find(r => r.id === 'route-qinglan').routeGlyph, true);
  assert.equal(model.healthItems.find(h => h.id === 'health-qinglan').statusText, '调用中 2 路');
  assert.equal(model.healthItems.find(h => h.id === 'health-fandai-gemini').statusText, '可连通');
  assert.equal(model.healthItems.find(h => h.id === 'health-codex').statusText, '被限流');
});

test('overview preserves observed concurrent Gemini and ChatGPT routes until they end or the snapshot expires', () => {
  const ui = fixture();
  const activity = { source: 'ok', observed_at: new Date().toISOString(), routes: [
    { app_type: 'codex', provider_id: 'codex', model: 'gpt-6.2-4', count: 1 },
    { app_type: 'codex', provider_id: 'fandai-gemini', model: 'ccs-gemini/gemini-4-neon', count: 2 },
  ] };
  const snapshot = { trace: { live_activity: activity } };
  const live = () => ui.app.buildAiRouteState(snapshot, 'configured-default').routes.filter(route => route.state === 'live');
  assert.deepEqual(Array.from(live(), route => route.model), ['ccs-gemini/gemini-4-neon', 'gpt-6.2-4']);
  activity.routes.shift();
  assert.deepEqual(Array.from(live(), route => route.model), ['ccs-gemini/gemini-4-neon']);
  activity.observed_at = new Date(Date.now() - 21000).toISOString();
  assert.equal(live().length, 0);
});

test('native WorkBuddy work shows even without a gateway request or an available gateway', () => {
  const ui = fixture();
  const activity = { source: 'ok', observed_at: new Date().toISOString(), routes: [
    { app_type: 'codex', provider_id: 'codex', model: 'gpt-fixture', count: 1 },
  ], client_tasks: [{ app_type: 'workbuddy', count: 1, hosts: { book: 1 } }] };
  const snapshot = { trace: { live_activity: activity } };
  const node = () => ui.app.buildAiRouteState(snapshot).clients.find(c => c.appType === 'workbuddy');
  assert.equal(node().hidden, false);
  assert.equal(node().statusText, '任务运行中 ×1');
  assert.equal(node().count, 0);
  assert.match(node().sub, /MacBook/);
  activity.source = 'unreadable';
  assert.equal(node().hidden, false);
  activity.client_tasks = [];
  assert.equal(node().hidden, true);
});

test('native approval and running states appear without adding model routes', () => {
  const ui = fixture();
  const snapshot = { trace: { live_activity: {
    source: 'unreadable', observed_at: new Date().toISOString(), routes: [],
    client_tasks: [{ app_type: 'hermes', count: 1, hosts: { mini: 1 } }],
    client_waiting: [{ app_type: 'claude', count: 2, hosts: { book: 2 } }],
  } } };
  const activity = ui.app.buildAiRouteState(snapshot);
  assert.equal(activity.clients.find(c => c.appType === 'claude').statusText, '等待审批 ×2');
  assert.equal(activity.clients.find(c => c.appType === 'hermes').statusText, '任务运行中 ×1');
  assert.equal(activity.clients.find(c => c.appType === 'claude').hidden, false);
  assert.equal(activity.routes.filter(route => route.state === 'live').length, 0);
  assert.match(activity.liveLabel, /2 项待审批/);
});

test('DSH task observer subscribes to notifications without replacing task decisions', async () => {
  const { apply } = await import('../integrations/dsh-fleet-cockpit/task-observer.mjs');
  const observers = new Map();
  apply({ on(event, callback) { observers.set(event, callback); } });
  assert.deepEqual([...observers.keys()].sort(), ['agent/disposed', 'agent/status', 'session/event']);
  assert.doesNotThrow(() => observers.get('session/event')({}, { type: 'step/start' }));
});

test('transcription topology distinguishes concurrent work, stale reports and offline Mini', () => {
  const ui = fixture();
  const snapshot = { mini: { online: true, transcription_progress: { source: 'ok', tasks: [
    { status: 'running' }, { status: 'failed' }, { status: 'completed' }, { status: 'unknown' },
  ] } } };
  let node = ui.app.transcriptionNodePatch(snapshot);
  assert.equal(node.statusText, '处理中 1');
  assert.match(node.sub, /失败 1/);
  assert.match(node.sub, /未知 1/);
  snapshot.mini.transcription_progress.tasks.shift();
  node = ui.app.transcriptionNodePatch(snapshot);
  assert.equal(node.statusText, '结果未知');
  snapshot.mini.online = false;
  node = ui.app.transcriptionNodePatch(snapshot);
  assert.equal(node.statusText, 'Mini 不可达');
  assert.doesNotMatch(node.sub, /完成/);
  snapshot.mini.online = true;
  snapshot.mini.transcription_progress = { source: 'unreadable', tasks: [] };
  assert.equal(ui.app.transcriptionNodePatch(snapshot).statusText, '读取失败');
});

test('Hermes turn ownership does not imply an active model request', () => {
  const ui = fixture();
  ui.state.monitor = { devices: { book: {}, mini: { collected_at: new Date().toISOString(), workspace_routes: {
    version: 1, sources: { hermes_turn_lease: 'ok' }, sessions: [{
      agent: 'hermes', session: '123456789abc', workspace: 'project-0073', selected_model: 'chosen',
      receipts: [], turn_lease: { at: '2026-12-01T09:00:00+08:00' },
    }],
  } } } };
  const html = ui.app.renderWorkspaceRoutes();
  assert.match(html, /回合占用/);
  assert.match(html, /不代表正在调用模型/);
  assert.doesNotMatch(html, /请求中 1 项/);
});

test('skill library distinguishes devices and an unavailable mini', () => {
  const ui = fixture();
  ui.state.magpie.skills = [{ name: 'book-skill', sources: ['codex'] }];
  ui.state.magpie.skill_inventory = { installed: 1 };
  ui.state.miniSkills = { ok: true, rows: [{ name: 'mini-skill', sources: ['hermes'] }] };
  let html = ui.app.renderGateway('skills');
  assert.match(html, /book-skill/);
  assert.match(html, /mini-skill/);
  assert.match(html, /Mac mini 1 项/);
  ui.state.miniSkills = { ok: false };
  html = ui.app.renderGateway('skills');
  assert.match(html, /Mac mini 暂不可读/);
  assert.doesNotMatch(html, /mini-skill/);
  ui.state.magpie = null;
  ui.state.bookSkills = { ok: true, skills: [{ name: 'quick-skill', sources: ['codex'] }], skill_inventory: { installed: 1 } };
  assert.match(ui.app.renderGateway('skills'), /quick-skill/);
});

test('hardware detail focus follows visible device views', async () => {
  const ui = fixture();
  ui.state.live = true;
  ui.state.tab = 'overview';
  ui.context.document.hidden = false;
  ui.app.touchHardwareDetail();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(ui.posts.map(row => row[0]), ['/api/hardware/detail-focus']);
  ui.state.tab = 'fleet';
  ui.app.touchHardwareDetail();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.posts.length, 2);
  ui.state.tab = 'agents';
  ui.state.drawer = null;
  ui.app.touchHardwareDetail();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.posts.length, 2);
  ui.state.drawer = { open: true, kind: 'device' };
  ui.app.touchHardwareDetail();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.posts.length, 3);
  ui.context.document.hidden = true;
  ui.app.touchHardwareDetail();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.posts.length, 3);
});

test('live hardware readings update only the observed device and keep source time', () => {
  const ui = fixture();
  const nodes = {};
  for (const id of ['tick-hosts', 'health-score-val', 'nav-net-speed', 'nav-today-cost', 'nav-ccs-count', 'nav-stock-cnt', 'nav-alerts-count', 'nav-rsi-count', 'nav-jobs-count']) {
    ui.add('#' + id, { textContent: '' });
  }
  const alerts = ui.add('#nav-alerts-count', { textContent: '' });
  const bookChart = ui.add('[data-live-chart="book"]', { innerHTML: '' });
  for (const key of ['book', 'mini']) {
    nodes[key] = ui.add(`[data-live-sensors="${key}"]`, { textContent: '' });
    nodes[key + 'Time'] = ui.add(`[data-live-hardware-time="${key}"]`, { textContent: '' });
    nodes[key + 'SensorTime'] = ui.add(`[data-live-sensor-time="${key}"]`, { textContent: '' });
  }
  let stream;
  ui.context.EventSource = class {
    constructor() { stream = this; this.handlers = {}; }
    addEventListener(name, callback) { this.handlers[name] = callback; }
    close() {}
  };
  ui.context.setInterval = () => 1;
  ui.context.clearInterval = () => {};
  ui.state.live = true;
  ui.state.tab = 'fleet';
  ui.state.overview = { book: { hardware: {} }, mini: { hardware: {} }, traffic: { combined: {} } };
  ui.app.startLiveStream();
  stream.handlers.pulse({ data: JSON.stringify({
    ts: 'sample', health_score: 77, pending_approvals: 4, alerts_count: 7,
    book_cpu: 15, book_mem: 30, book_temp: 48, book_fan: 1200, book_down_bps: 1024, book_up_bps: 2048, book_net_at: 100,
    book_hw_at: '2026-12-01T09:15:01', mini_online: true, mini_cpu: 12, mini_mem: 40,
    mini_temp: 53, mini_fan: 1700, mini_hw_at: '2026-12-01T09:14:59', mini_sensor_at: '2026-12-01T09:14:55',
  }) });
  assert.equal(nodes.book.textContent, '48 °C · 1200 RPM');
  assert.equal(nodes.mini.textContent, '53 °C · 1700 RPM');
  assert.equal(nodes.miniTime.textContent, '2026-12-01T09:14:59');
  assert.equal(nodes.miniSensorTime.textContent, '2026-12-01T09:14:55');
  assert.equal(alerts.textContent, '7');
  const chart = bookChart.innerHTML;
  stream.handlers.pulse({ data: JSON.stringify({ ts: 'repeat', book_down_bps: 1024, book_up_bps: 2048, book_net_at: 100, mini_online: true }) });
  assert.equal(bookChart.innerHTML, chart);
  stream.handlers.pulse({ data: JSON.stringify({ ts: 'next', mini_online: false }) });
  assert.equal(nodes.mini.textContent, '53 °C · 1700 RPM');
  assert.equal(nodes.miniTime.textContent, '2026-12-01T09:14:59 · 最后可用');
});

test('overview metrics follow the live pulse without rebuilding the page', () => {
  const ui = fixture();
  const rx = ui.add('[data-live-overview="rx"]', { textContent: '--' });
  const tx = ui.add('[data-live-overview="tx"]', { textContent: '--' });
  const cpu = ui.add('[data-live-overview="cpu-pair"]', { textContent: '' });
  let stream;
  ui.context.EventSource = class {
    constructor() { stream = this; this.handlers = {}; }
    addEventListener(name, callback) { this.handlers[name] = callback; }
    close() {}
  };
  ui.context.setInterval = () => 1;
  ui.context.clearInterval = () => {};
  ui.state.live = true;
  ui.state.tab = 'overview';
  ui.state.overview = { book: { hardware: {} }, mini: { hardware: {}, online: true }, traffic: { combined: {} } };
  ui.app.startLiveStream();
  stream.handlers.pulse({ data: JSON.stringify({
    ts: 'sample', book_cpu: 21.5, mini_online: true, mini_cpu: 14,
    book_down_bps: 2048, book_up_bps: 1024, mini_down_bps: 1024, mini_up_bps: 512,
  }) });
  assert.equal(rx.textContent, '3');
  assert.equal(tx.textContent, '1.5');
  assert.equal(cpu.textContent, 'Book 21.5% · Mini 14%');
  stream.handlers.pulse({ data: JSON.stringify({ ts: 'offline', book_cpu: 9, mini_online: false }) });
  assert.equal(rx.textContent, '--');
  assert.equal(tx.textContent, '--');
  assert.equal(cpu.textContent, 'Book 9% · Mini 离线');
});

test('overview reloads the alert list only when the pushed count changes', async () => {
  const ui = fixture();
  const updates = [];
  let stream;
  ui.context.EventSource = class {
    constructor() { stream = this; this.handlers = {}; }
    addEventListener(name, callback) { this.handlers[name] = callback; }
    close() {}
  };
  ui.context.setInterval = () => 1;
  ui.context.clearInterval = () => {};
  ui.state.live = true;
  ui.state.tab = 'overview';
  ui.state.overview = { alerts: [{ title: '旧提醒' }], book: { hardware: {} }, mini: { hardware: {} }, traffic: { combined: {} } };
  ui.app.setOverviewFlow({ updateNodes: (nodes) => updates.push(nodes) });
  ui.app.startLiveStream();
  stream.handlers.pulse({ data: JSON.stringify({ ts: 'same', alerts_count: 1, mini_online: true, mini_cpu: 4, mini_mem: 8, book_cpu: 6, book_mem: 20, book_temp: 61, mini_temp: 42 }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.refreshes.filter(name => name === 'overview').length, 0);
  assert.match(updates.at(-1).find(node => node.id === 'hw-book').sub, /CPU 6% · 内存 20% · 61°C/);
  assert.match(updates.at(-1).find(node => node.id === 'hw-mini').sub, /CPU 4% · 内存 8% · 42°C/);
  stream.handlers.pulse({ data: JSON.stringify({ ts: 'changed', alerts_count: 2, mini_online: true }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.refreshes.filter(name => name === 'overview').length, 1);
});

test('stream reconnect requests a fresh snapshot without refreshing on initial connect', async () => {
  const ui = fixture();
  let stream;
  ui.context.EventSource = class {
    constructor() { stream = this; this.handlers = {}; }
    addEventListener(name, callback) { this.handlers[name] = callback; }
    close() {}
  };
  ui.context.setInterval = () => 1;
  ui.context.clearInterval = () => {};
  ui.state.live = true;
  ui.state.tab = 'agents';
  ui.app.startLiveStream();
  stream.onopen();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.refreshes.filter(x => x === 'all').length, 0);
  stream.onerror();
  stream.onopen();
  await stream.handlers.change({ data: JSON.stringify({ source: 'watch:resync', summary: 'fixture' }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.refreshes.filter(x => x === 'all').length, 1);
});

function lastError(ui, detail) {
  assert.equal(ui.notices.at(-1)?.kind, 'toast err');
  assert.match(ui.notices.at(-1).text, detail);
}

test('POST requires both a successful HTTP status and a boolean success receipt', async () => {
  const ui = fixture();
  const send = () => ui.app.apiPost('/fixture', {});
  for (const receipt of [null, [], {}, { ok: 'false' }, { ok: 1 }]) {
    ui.reply = receipt;
    assert.equal((await send()).ok, false);
  }
  ui.reply = { ok: true };
  ui.status = 503;
  assert.equal((await send()).ok, false);
  ui.invalidJson = true;
  assert.equal((await send()).ok, false);
  ui.offline = true;
  assert.equal((await send()).ok, false);
});

test('structured failures still reach sleepless, dual-host ping and interflow handlers', async () => {
  const ui = fixture();
  const ping = ui.add('#btn-net-ping');
  const dispatch = ui.add('#btn-interflow-send');
  ui.add('#inp-interflow-msg', { value: 'fixture' });
  ui.app.bindStageEvents();
  ui.status = 409;
  ui.reply = { ok: false, warning: 'fixture warning', status: { active: false } };
  await ui.app.runSleeplessAction('disable', {});
  lastError(ui, /fixture warning/);
  assert.equal(ui.reads.length, 0);
  ui.reply = { ok: false, book: { ok: true, results: [{ ok: true }] }, mini: { ok: false } };
  await ping.onclick();
  lastError(ui, /MacBook 1\/1.*Mini 测速失败/);
  ui.reply = { ok: false, summary: 'fixture delivery uncertain', entry: { status: 'error' } };
  await dispatch.onclick();
  lastError(ui, /fixture delivery uncertain/);
});

test('main-window lid switch actuates from idle and uses the system state to choose the next action', async () => {
  const ui = fixture();
  const label = ui.add('#sleep-control-status');
  const idle = { ok: true, active: false, power: { sleep_disabled: false },
    prefs: { prevent_lid_sleep: true, default_duration_min: 60 } };
  ui.app.updateSleeplessStatus(idle);
  ui.reply = { ok: true, status: { ...idle, active: true } };
  const applying = ui.app.toggleSleeplessLid();
  assert.equal(label.textContent, '正在执行…');
  await ui.app.toggleSleeplessLid();
  await applying;
  assert.deepEqual(ui.posts, [['/api/sleepless/enable', { duration_minutes: 60, prevent_lid_sleep: true, source: 'web' }]]);
  lastError(ui, /尚未确认/);

  const confirmed = { ...idle, active: true, lid_pmset_applied: true, power: { sleep_disabled: true },
    mode_label: '合盖防休眠已开' };
  ui.reply = confirmed;
  await ui.app.toggleSleeplessLid();
  assert.deepEqual(ui.posts[1], ['/api/sleepless/prefs', { prevent_lid_sleep: true }]);
  assert.equal(label.textContent, confirmed.mode_label);
});

test('sleepless uses the native notification only once and accepts a frame relay only from the workbench parent', async () => {
  const ui = fixture();
  const parent = {};
  ui.context.window.parent = parent;
  const name = 'fleet-sleepless-changed';
  const message = ui.pageEvents.get('message');
  const data = { type: name, id: 'native-test-1' };
  await message({ origin: 'https://example.invalid', source: parent, data });
  await message({ origin: 'http://127.0.0.1:20003', source: {}, data });
  assert.deepEqual(ui.reads, []);
  await message({ origin: 'http://127.0.0.1:20003', source: parent, data });
  await ui.pageEvents.get(name)({ detail: data.id });
  assert.deepEqual(ui.reads, ['/api/sleepless']);
});

test('project drawer sends project and only confirms Finder on success', async () => {
  const ui = fixture();
  ui.state.drawer = { kind: 'project', data: 'fixture-project', tab: 'actions' };
  ui.add('#drawer-body');
  const button = ui.add('#btn-drawer-open-proj');
  await ui.app.renderDrawerBody();
  ui.reply = { ok: false, reason: 'project_not_found' };
  await button.onclick();
  assert.deepEqual(ui.posts, [['/api/actions/open-project', { project: 'fixture-project' }]]);
  lastError(ui, /project_not_found/);
  ui.reply = { ok: true, app: 'Finder' };
  await button.onclick();
  assert.match(ui.notices.at(-1).text, /访达/);
  assert.equal(ui.notices.at(-1).kind, 'toast ok');
});

test('ports page omits workspace projects while cleanup retains guarded project trash', async () => {
  const ui = fixture();
  ui.state.projects = [
    { name: 'project-safe-cleanup', zh_title: '可清理项目', running: false },
    { name: 'project-0073-全设备与AI集群总控台', zh_title: '当前总控台', running: true },
  ];
  ui.state.ports = { entries: [] };
  ui.state.portAudit = null;
  const projectsHtml = ui.app.renderProjects();
  assert.doesNotMatch(projectsHtml, /id="btn-project-cleanup"/);
  assert.doesNotMatch(projectsHtml, /project-safe-cleanup|当前总控台/);
  const cleanupHtml = ui.app.renderCleanupCenter();
  assert.match(cleanupHtml, /data-cleanup-project="project-safe-cleanup"/);
  assert.match(cleanupHtml, /data-cleanup-project="project-0073-全设备与AI集群总控台"[^>]*disabled/);

  const button = ui.add('[data-cleanup-project]', {
    dataset: { cleanupProject: 'project-safe-cleanup', name: 'project-safe-cleanup' },
    disabled: false,
  });
  ui.state.tab = 'cleanup';
  ui.prompts.push('different-name');
  ui.app.bindStageEvents();
  await button.onclick();
  assert.equal(ui.posts.length, 0);
  ui.prompts.push('project-safe-cleanup');
  ui.reply = { ok: true, message: '项目已移入废纸篓' };
  await button.onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(ui.posts.at(-1), [
    '/api/actions/project-trash',
    { project: 'project-safe-cleanup', confirmation: 'project-safe-cleanup' },
  ]);
  assert.ok(ui.refreshes.includes('cleanup'));
});

test('picker keeps selection on failure, applies the chosen group members on success', async () => {
  const ui = fixture();
  ui.state.pickerCtx = { appType: 'gemini', vendor: 'all', search: 'first' };
  const modal = ui.add('#mp-picker-modal');
  ui.add('#mp-picker-list');
  const provider = ui.add('[data-pick-prov]', { dataset: { pickProv: 'first' } });
  const group = ui.add('[data-pick-group]', { dataset: { pickGroup: 'group/test' } });
  ui.app.renderMagpiePicker();
  for (const button of [provider, group]) {
    ui.reply = { ok: false, reason: 'provider_not_found' };
    await button.onclick();
    lastError(ui, /provider_not_found/);
    assert.equal(modal.classList.has('hidden'), false);
    assert.deepEqual(ui.refreshes, []);
  }
  assert.deepEqual(ui.posts[0], ['/api/magpie/switch-provider', { app_type: 'gemini', provider_id: 'first' }]);
  ui.reply = { ok: true, effective_mode: 'stack' };
  await group.onclick();
  assert.deepEqual(ui.posts.at(-1), ['/api/magpie/set-mode',
    { app_type: 'gemini', effective_mode: 'stack', stack_members: ['first', 'other'] }]);
  assert.equal(modal.classList.has('hidden'), true);
  assert.ok(ui.refreshes.includes('render'));
});

test('Magpie mode and proxy controls send the server field names', async () => {
  const ui = fixture();
  const mode = ui.add('[data-mp-mode]', { dataset: { mpMode: 'gemini' }, value: 'stack',
    options: [{ value: 'route', defaultSelected: true }, { value: 'stack' }] });
  const toggle = ui.add('[data-pc-toggle]', { dataset: { pcToggle: 'gemini', field: 'enabled', val: '0' } });
  const number = ui.add('[data-pc-num]', { dataset: { pcNum: 'gemini', field: 'max_retries' }, value: '0' });
  ui.app.bindStageEvents();
  ui.reply = { ok: false, reason: 'fixture_denied' };
  await mode.onchange();
  await toggle.onclick();
  await number.onchange();
  assert.deepEqual(ui.posts, [
    ['/api/magpie/set-mode', { app_type: 'gemini', effective_mode: 'stack' }],
    ['/api/magpie/proxy-config', { app_type: 'gemini', updates: { enabled: false } }],
    ['/api/magpie/proxy-config', { app_type: 'gemini', updates: { max_retries: 0 } }],
  ]);
  assert.equal(mode.value, 'route');
  assert.deepEqual(ui.reads, []);
  assert.deepEqual(ui.refreshes, []);
});

test('approval buttons use source-specific identifiers and expose only supported actions', async () => {
  for (const [src, approve, reject, body] of [
    ['rsi', 'rsi-promote', 'rsi-reject', { proposal_id: 'item' }],
    ['radar', 'need-approve', 'need-reject', { need_id: 'item' }],
    ['codex_skill', 'skill-patch-action', null, { id: 'item', action: 'approve' }],
  ]) {
    const ui = fixture();
    ui.state.agents = { high_risk_approvals: [{ source: src, id: 'item' }] };
    const html = ui.app.renderAgents();
    assert.equal(html.includes('data-reject-item="item"'), Boolean(reject));
    const yes = ui.add('[data-approve-item]', { dataset: { src, approveItem: 'item' } });
    const no = ui.add('[data-reject-item]', { dataset: { src, rejectItem: 'item' } });
    ui.app.bindStageEvents();
    ui.reply = { ok: false, reason: 'fixture_denied' };
    await yes.onclick();
    assert.deepEqual(ui.posts[0], ['/api/actions/' + approve, body]);
    lastError(ui, /fixture_denied/);
    if (reject) {
      await no.onclick();
      assert.deepEqual(ui.posts[1], ['/api/actions/' + reject, body]);
      lastError(ui, /fixture_denied/);
    }
    assert.deepEqual(ui.refreshes, []);
  }
});

test('quick capture displays the recorded category and preserves the draft on rejection', async () => {
  const ui = fixture();
  const button = ui.add('#btn-quick-note-send');
  const input = ui.add('#quick-note-input', { value: ' fixture ' });
  const output = ui.add('#quick-note-result');
  ui.app.bindStageEvents();
  ui.reply = { ok: true, routed: 'schedule' };
  await button.onclick();
  assert.deepEqual(ui.posts[0], ['/api/actions/quick-capture', { text: 'fixture' }]);
  assert.match(output.textContent, /日程|schedule/);
  ui.reply = { ok: false, error: 'fixture rejected' };
  await button.onclick();
  lastError(ui, /fixture rejected/);
  assert.doesNotMatch(output.textContent, /已写入|并写入/);
  assert.equal(input.value, ' fixture ');
});

test('same-tier receipts distinguish an uncertain delivery from a failed fallback', () => {
  const ui = fixture();
  ui.state.benchmarkView = 'routing';
  ui.state.modelBenchmarks = { ok: true, models: [], cohorts: [], usage: { statuses: [] },
    failover: { client: {}, mappings: [], receipts: [
      { at: '2026-01-01T00:00:00', requested_model: 'sample', outcome: 'delivery_unknown',
        attempts: [{ model: 'sample', status: 408, reason: 'delivery_unknown' }] },
      { at: '2026-01-01T00:01:00', requested_model: 'sample', outcome: 'backups_failed',
        attempts: [{ model: 'other', reason: 'future_reason' }] },
    ] } };
  const html = ui.app.renderModelBenchmarks();
  assert.match(html, /送达.*(未知|未确认)|交付.*(未知|未确认)/);
  assert.match(html, /备选.*失败/);
  assert.match(html, /future_reason/);
});

test('Gemini model details expose the supplied SDK base as selectable text beside model IDs', () => {
  const ui = fixture();
  const p = ui.state.magpie.providers[0];
  p.route_models = ['gemini-fixture-a', 'gemini-fixture-b'];
  p.generation_check = { observed_at: '2026-01-01T00:00:00Z', results: [],
    api_base: 'https://sdk.example.invalid/v1' };
  const details = () => ui.app.renderGateway('suppliers').match(/<summary>线路配置的型号[\s\S]*?<\/details>/)[0];
  assert.match(details(), /SDK Base URL/);
  assert.match(details(), />https:\/\/sdk\.example\.invalid\/v1</);
  assert.doesNotMatch(details(), /href=/);
  assert.match(details(), /gemini-fixture-a.*gemini-fixture-b/);
  assert.match(details(), /每次调用[^。]*model/);
  delete p.generation_check.api_base;
  assert.doesNotMatch(details(), /SDK Base URL|undefined/);
  assert.deepEqual(ui.posts, []);
});

test('configured routes, key-visible catalog and historical chat receipts render independently', () => {
  const ui = fixture();
  const p = ui.state.magpie.providers[0];
  p.route_models = ['gemini-4-neon', 'gemini-4-hydrogen', 'flash-a', 'flash-b', 'flash-c'];
  p.generation_check = { observed_at: '2026-01-01T00:00:00Z', results: [
    { model: 'gemini-4-neon', generated: true, http: 200 }, { model: 'gemini-4-hydrogen', generated: false, http: 503, error: 'no_account' },
  ] };
  const model = 'gemini-3.1-flash-image';
  p.catalog_check = { models: [...p.route_models, model], observed_at: '2026-01-02T00:00:00Z',
    api_base: 'https://sdk.example.invalid/agy/v1' };
  const render = () => ui.app.renderGateway('suppliers');
  const section = (html, name) => html.match(/<details\b[^>]*>[\s\S]*?<\/details>/g)
    .find(details => details.includes('<summary>' + name));
  const html = render();
  const catalog = section(html, 'API Key 可见型号（6）');
  assert.ok(catalog);
  assert.ok(catalog.includes(model));
  assert.ok(catalog.includes(p.catalog_check.observed_at));
  assert.ok(catalog.includes('>' + p.catalog_check.api_base + '<'));
  assert.match(catalog, /每次调用[^。]*model/);
  assert.doesNotMatch(catalog, /href=|已回复|有回复/);
  const configured = section(html, '线路配置的型号（5）');
  assert.ok(configured);
  assert.ok(!configured.includes(model));
  const receipts = section(html, '历史对话回执');
  assert.ok(receipts);
  assert.ok(!receipts.includes(model));
  assert.match(receipts, /1\/2.*有回复/);
  assert.match(receipts, /503.*no_account/);
  p.catalog_check.models = ['gemini-4-neon', 'gemini-4-hydrogen'];
  p.generation_check.results = [
    ...p.catalog_check.models.map(model => ({ model, generated: true, http: 200 })),
    ...['flash-a', 'flash-b', 'flash-c'].map(model => ({ model, generated: false, http: 403, error: 'model_not_allowed' })),
  ];
  const next = render();
  assert.ok(section(next, 'API Key 可见型号（2）'));
  assert.ok(!section(next, 'API Key 可见型号（6）'));
  assert.ok(section(next, '线路配置的型号（5）'));
  assert.match(section(next, '历史对话回执'), /2\/5.*有回复/);
  assert.match(section(next, '历史对话回执'), /403.*model_not_allowed.*此 Key 未获该型号权限/);
  assert.equal(section(next, '历史对话回执').split('HTTP 200 · 指定型号已回复').length - 1, 2);
  assert.equal(section(next, '历史对话回执').split('HTTP 403 · model_not_allowed（此 Key 未获该型号权限）').length - 1, 3);
  delete p.generation_check;
  p.catalog_check.models = [];
  assert.ok(section(render(), 'API Key 可见型号（0）'));
  assert.ok(!section(render(), '历史对话回执'));
  delete p.catalog_check;
  assert.ok(!section(render(), 'API Key 可见型号'));
  assert.deepEqual(ui.posts, []);
  assert.deepEqual(ui.reads, []);
});

test('live route console keeps active, completed and failed requests attributable to their own providers', () => {
  const ui = fixture();
  ui.state.gatewayAppFilter = 'gemini';
  ui.state.magpie.providers = [
    { id: 'first', name: 'First Provider', app_type: 'gemini', default_model: 'gemini-4-hydrogen', is_current: true },
    { id: 'second', name: 'Second Provider', app_type: 'codex', route_models: ['deepseek-v4.1-flash'] },
  ];
  ui.state.ccsAnalytics = { totals: {
    requests: 12, errors: 1, input_tokens: 2000, output_tokens: 500,
    cache_read_tokens: 8000, cache_hit_rate: 80,
  } };
  ui.state.ccsLogs = { logs: [
    { time: '2026-12-01T18:49:18+08:00', app_type: 'codex', provider: 'second',
      model: 'deepseek-v4.1-flash', status: 200, input_tokens: 1274, output_tokens: 383,
      cache_read_tokens: 158080, duration_ms: 4316 },
    { time: '2026-12-01T18:50:18+08:00', app_type: 'gemini', provider: 'first',
      model: 'gemini-4-hydrogen', status: 503, duration_ms: 900, error: 'upstream_unavailable' },
  ] };
  ui.state.monitor = { devices: { book: { workspace_routes: { sessions: [{
    agent: 'gemini', session: 'session-active', workspace: 'project-fixture',
    selected_model: 'gemini-4-hydrogen', live_requests: [{
      status: 'started', phase: 'upstream', gateway_model: 'gemini-4-hydrogen',
      at: '2026-12-01T18:51:18+08:00',
    }],
  }] } } } };

  ui.state.magpie.trace = { live_activity: { source: 'ok', observed_at: new Date().toISOString(), routes: [
    { app_type: 'codex', provider_id: 'fandai-gemini', model: 'ccs-gemini/gemini-4-hydrogen', count: 2 },
    { app_type: 'codex', provider_id: 'codex', model: 'gpt-6.2-4', count: 1 },
  ] } };
  const html = ui.app.renderGateway('logs');
  const rows = html.match(/<button type="button" class="route-request-row[\s\S]*?<\/button>/g) || [];
  assert.equal(rows.length, 4);
  assert.doesNotMatch(ui.app.renderGateway('providers'), /data-route-request=/);
  assert.match(rows[0], /is-active/);
  assert.match(rows[0], /反代 Gemini[\s\S]*请求中 · 2 路/);
  assert.match(rows[1], /ChatGPT[\s\S]*请求中 · 1 路/);
  assert.match(rows[2], /Second Provider/);
  assert.match(rows[2], /1\.3K \/ 383/);
  assert.match(rows[2], /4\.32 秒/);
  assert.match(rows[2], /88\.7 tok\/s/);
  assert.match(rows[3], /First Provider/);
  assert.match(rows[3], /is-failed/);
  assert.match(rows[3], /失败/);
  assert.doesNotMatch(rows[2], /First Provider/);
  assert.deepEqual(ui.posts, []);
});

const refusedButtons = [
  ['#btn-run-heal-top'], ['#btn-mole-scan'], ['#btn-toggle-iphone-lock'], ['#btn-port-audit'],
  ['[data-ccs-switch]', { ccsSwitch: 'first' }], ['[data-ccs-failover]', { ccsFailover: 'first', val: '1' }],
  ['[data-ccs-clone]', { ccsClone: 'first', name: 'First' }], ['[data-ccs-del]', { ccsDel: 'first' }],
  ['[data-ccs-reset-health]', { ccsResetHealth: 'first' }], ['[data-toggle-stack]', { toggleStack: 'first' }],
  ['[data-set-mode]', { setMode: 'stack' }], ['#btn-ccs-probe-all'], ['[data-ccs-probe]', { ccsProbe: 'first' }],
  ['[data-matrix]', { matrix: 'skills', id: 'sample', col: 'enabled_gemini', val: '1' }],
  ['#btn-mcp-add-submit'], ['[data-del-mcp]', { delMcp: 'm' }], ['[data-toggle-repo]', { owner: 'o', name: 'n', val: '1' }],
  ['#btn-price-add-submit'], ['[data-edit-price]', { editPrice: 'm' }], ['[data-del-price]', { delPrice: 'm' }],
  ['[data-save-slot]', { saveSlot: 'slot' }], ['[data-del-prompt]', { delPrompt: 'p', app: 'gemini' }],
  ['#btn-save-prompt'], ['#btn-sync-bus-all'], ['[data-evo-sens]', { evoSens: 'strict' }],
  ['[data-tier-mode]', { tierMode: 'fleet' }], ['#btn-mp-save-profile'],
  ['[data-mp-grp-strategy]', { mpGrpStrategy: 'group/test' }], ['#btn-mp-add-group'],
  ['[data-mp-del-group]', { mpDelGroup: 'group/test' }], ['#sw-mp-mask-enabled'],
  ['[data-mp-pm-toggle]', { mpPmToggle: 'mask_personal' }], ['#sel-mp-mask-mode'], ['#btn-mp-mask-test'],
  ['#sw-mp-stall'], ['#inp-mp-stall-idle'], ['#sw-mp-cache-aff'],
];

for (const [selector, dataset = {}] of refusedButtons) {
  test(selector + ' reports a refusal without a success refresh', async () => {
    const ui = fixture();
    ui.add('#prompt-name', { value: 'sample' });
    ui.add('#prompt-content', { value: 'fixture' });
    ui.add('[data-slot-input="slot"]', { value: 'model' });
    ui.prompts.push(selector.includes('edit-price') ? '1,2,3,4' : 'group', 'first');
    const el = ui.add(selector, { dataset, value: '30', defaultValue: '25' });
    ui.app.bindStageEvents();
    ui.reply = { ok: false, reason: 'fixture_denied' };
    await (el.onchange || el.onclick)({ target: el });
    assert.equal(ui.posts.length, 1);
    lastError(ui, /fixture_denied/);
    assert.deepEqual(ui.refreshes, []);
    assert.deepEqual(ui.reads, []);
    assert.equal(ui.state.maskPreview, null);
  });
}

test('global refresh cannot confirm a failed POST or a failed subsequent data read', async () => {
  const ui = fixture();
  for (const id of ['btn-sidebar-toggle', 'btn-theme', 'btn-refresh', 'btn-sleepless-quick', 'btn-cmdk',
    'cmdk-input', 'cmdk-modal', 'btn-guide', 'btn-guide-close', 'guide-modal', 'btn-drawer-close',
    'drawer-backdrop', 'btn-drawer-expand']) ui.add('#' + id);
  ui.app.initGlobalChrome();
  const button = ui.context.document.querySelector('#btn-refresh');
  ui.offline = true;
  await button.onclick();
  lastError(ui, /回执|连接|网络/);
  assert.deepEqual(ui.refreshes, []);
  ui.offline = false;
  ui.context.recordRefresh = () => { throw Error('fixture read failed'); };
  await button.onclick();
  lastError(ui, /刷新|读取/);
});

test('a partial profile application reports both counts and refreshes actual bindings', async () => {
  const ui = fixture();
  const button = ui.add('[data-mp-apply-profile]', { dataset: { mpApplyProfile: 'test' } });
  ui.app.bindStageEvents();
  ui.reply = { ok: false, reason: 'binding_failed', applied: ['gemini'], failed: [{ app_type: 'other', step: 'mode' }] };
  await button.onclick();
  lastError(ui, /1.*1/);
  assert.ok(ui.refreshes.includes('gw-providers'));
});

test('price edits require both base prices and preserve omitted cache prices', async () => {
  const ui = fixture();
  const edit = ui.add('[data-edit-price]', { dataset: { editPrice: 'model' } });
  ui.app.bindStageEvents();
  for (const invalid of ['1', '1,', '1,2,no', '1,2,Infinity']) {
    ui.prompts.push(invalid);
    await edit.onclick();
    assert.deepEqual(ui.posts, []);
    assert.equal(ui.notices.at(-1).kind, 'toast err');
  }
  ui.prompts.push('0,2');
  await edit.onclick();
  assert.deepEqual(ui.posts, [['/api/magpie/update-pricing', { model_id: 'model', input_cost: 0, output_cost: 2 }]]);
});

test('an older ledger filter read cannot replace the latest month', async () => {
  const ui = fixture({ liveReads: true });
  let finishOld;
  const oldLedger = new Promise(resolve => { finishOld = resolve; });
  const response = json => ({ ok: true, json: async () => json });
  ui.context.fetch = async url => {
    if (url.includes('month=2026-10')) return oldLedger;
    if (url.startsWith('/api/ledger')) return response({ month: '2026-11' });
    return response({ ok: true });
  };
  ui.state.ledgerMonth = '2026-10';
  const older = ui.app.loadTabData('billing-ledger');
  ui.state.ledgerMonth = '2026-11';
  await ui.app.loadTabData('billing-ledger');
  assert.equal(ui.state.ledger.month, '2026-11');
  finishOld(response({ month: '2026-10' }));
  await older;
  assert.equal(ui.state.ledger.month, '2026-11');
});

test('a poll started before a fan command cannot replace the confirmed mode', async () => {
  const ui = fixture({ liveReads: true });
  ui.state.tab = 'fleet';
  const fan = ui.add('[data-fan-action]', { dataset: { fanAction: 'mini:auto_curve' } });
  const before = { ok: true, host: 'mini', policy: { mode: 'system' } };
  const after = { ok: true, host: 'mini', policy: { mode: 'auto_curve' } };
  let finishPoll;
  const poll = new Promise(resolve => { finishPoll = resolve; });
  const response = json => ({ ok: true, json: async () => json });
  const ordinaryFetch = ui.context.fetch;
  ui.context.fetch = async (url, options) => {
    if (options?.method === 'POST') return ordinaryFetch(url, options);
    if (url === '/api/fan/state') return poll;
    return response({ ok: true });
  };
  ui.state.fanState = { ok: true, mini: before };
  ui.reply = after;
  ui.app.bindStageEvents();
  const earlier = ui.app.loadTabData('fleet');
  await fan.onclick();
  assert.equal(ui.state.fanState.mini.policy.mode, 'auto_curve');
  finishPoll(response({ ok: true, mini: before }));
  await earlier;
  assert.equal(ui.state.fanState.mini.policy.mode, 'auto_curve');
  assert.deepEqual(ui.posts, [['/api/actions/fan-control', { host: 'mini', action: 'auto_curve' }]]);
});

test('fan control shows pending immediately and does not call an unconfirmed response successful', async () => {
  const ui = fixture();
  ui.state.tab = 'fleet';
  const fan = ui.add('[data-fan-action]', { dataset: { fanAction: 'mini:auto_curve' } });
  let finish;
  ui.context.fetch = () => new Promise(resolve => { finish = resolve; });
  ui.app.bindStageEvents();
  const action = fan.onclick();
  assert.equal(ui.state.fanBusyHosts.has('mini'), true);
  assert.match(ui.state.fanFeedback.mini, /正在执行/);
  finish({ ok: true, json: async () => ({ ok: true, host: 'mini', policy: { mode: 'system' } }) });
  await action;
  assert.equal(ui.state.fanBusyHosts.has('mini'), false);
  assert.match(ui.state.fanFeedback.mini, /尚未确认/);
  assert.equal(ui.notices.at(-1)?.kind, 'toast err');
});

test('fan cards do not select a default mode before device state is observed', () => {
  const ui = fixture();
  ui.context.window.FleetMonitor = { hardwareRows: () => '', routeLabel: () => '待确认' };
  ui.state.overview = {};
  let html = ui.app.renderFleet();
  assert.match(html, /状态未确认/);
  assert.doesNotMatch(html, /seg-btn active" data-fan-action="book:system"/);
  ui.state.fanBusyHosts.add('mini');
  html = ui.app.renderFleet();
  assert.match(html, /正在执行…/);
});

test('wifi switch only confirms the requested SSID from the device receipt', async () => {
  const ui = fixture();
  ui.state.tab = 'fleet';
  const choice = ui.add('[data-wifi-pick]', { dataset: { wifiPick: 'book', ssid: 'target', saved: '1' } });
  ui.reply = { ok: true, status: 'confirmed', ssid: 'different' };
  ui.app.bindStageEvents();
  await choice.onclick();
  assert.equal(ui.state.wifiStatus.book.status, 'warning');
  assert.notEqual(ui.notices.at(-1)?.kind, 'toast ok');
  ui.reply = { ok: true, status: 'confirmed', ssid: 'target' };
  await choice.onclick();
  assert.equal(ui.state.wifiStatus.book.status, 'confirmed');
});

test('a manual Wi-Fi scan keeps its result when the earlier automatic scan finishes', async () => {
  const ui = fixture({ liveReads: true });
  ui.state.tab = 'fleet';
  const scan = ui.add('#btn-scan-wifi-book');
  let finishAutomatic;
  const automatic = new Promise(resolve => { finishAutomatic = resolve; });
  const response = json => ({ ok: true, json: async () => json });
  const ordinaryFetch = ui.context.fetch;
  ui.context.fetch = async (url, options) => {
    if (options?.method === 'POST') return ordinaryFetch(url, options);
    if (url === '/api/network/scan-wifi?host=book') return automatic;
    return response({ ok: true });
  };
  ui.app.bindStageEvents();
  await ui.app.loadTabData('fleet');
  assert.equal(ui.state.wifiScanBookLoading, true);
  ui.reply = { ok: true, networks: [{ ssid: 'new-fixture' }] };
  await scan.onclick();
  finishAutomatic(response({ ok: true, networks: [{ ssid: 'old-fixture' }] }));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.state.wifiScanBook[0].ssid, 'new-fixture');
  assert.equal(ui.state.wifiScanBookLoading, false);
  assert.deepEqual(ui.posts, [['/api/actions/wifi-scan', { host: 'book' }]]);
});

test('vault lock confirmation requires a successful receipt and supersedes pending reads', async () => {
  const ui = fixture({ liveReads: true });
  ui.state.tab = 'bitwarden';
  const button = ui.add('#btn-bw-lock');
  let finishItems;
  const items = new Promise(resolve => { finishItems = resolve; });
  const response = json => ({ ok: true, json: async () => json });
  const ordinaryFetch = ui.context.fetch;
  ui.context.fetch = async (url, options) => {
    if (options?.method === 'POST') return ordinaryFetch(url, options);
    if (url.startsWith('/api/bitwarden/items')) return items;
    return response({ ok: true, unlocked: true });
  };
  ui.state.bwVault = { items: [] };
  const reading = ui.app.loadTabData('bitwarden');
  ui.app.bindStageEvents();
  ui.reply = { ok: false, error: 'fixture_denied' };
  await button.onclick();
  lastError(ui, /fixture_denied/);
  assert.ok(ui.state.bwVault);
  ui.reply = { ok: true, unlocked: false };
  await button.onclick();
  finishItems(response({ ok: true, items: [{ id: 'stale-fixture' }] }));
  await reading;
  assert.equal(ui.state.bwStatus.unlocked, false);
  assert.equal(ui.state.bwVault, null);
});
