const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const { ACCESSIBLE_NAMES } = require('./route_baseline.cjs');
const frontend = path.resolve(__dirname, '../frontend');
const appSource = fs.readFileSync(path.join(frontend, 'app.js'), 'utf8');
const boot = "document.addEventListener('DOMContentLoaded', boot);";

test('ring summaries stay centered when chart size and label width change', {
  skip: process.env.DESKTOP_ROUTE_BROWSER !== '1' && 'set DESKTOP_ROUTE_BROWSER=1 to include Chrome',
}, async () => {
  const { chromium } = require(process.env.FLEET_PLAYWRIGHT_MODULE || 'playwright');
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' });
  try {
    const page = await browser.newPage();
    const rings = {
      'ec-wb-status': '总服务',
      'ec-gw-status-pie': '成功率',
      'ec-login-health': '在线率',
      'ec-auto-summary': '正常',
      'ec-ledger-donut': '总支出',
    };
    await page.setContent(Object.keys(rings).map(id => `<div id="${id}" style="width:620px;height:190px"></div>`).join(''));
    for (const asset of ['vendor/echarts.min.js', 'fleet_charts.js', 'visual_hub.js']) {
      await page.addScriptTag({ path: path.join(frontend, asset) });
    }
    for (const [width, longValue] of [[620, false], [280, true], [480, true]]) {
      const measurements = await page.evaluate(async ({ rings, width, longValue }) => {
        const F = window.FleetCharts;
        const V = window.FleetVisualHub;
        const amount = longValue ? 1234567 : 8;
        for (const id of Object.keys(rings)) document.getElementById(id).style.width = `${width}px`;
        V.mountWorkbenches({ workbenches: { items: [{ status: 'running' }, { status: 'standby' }] } });
        V.mountGatewayLogs({ magpie: { logs: [{ status_code: 200 }, { status_code: longValue ? 200 : 500 }] } });
        V.mountLoginHub({ loginHub: { groups: [{ items: [{ status: 'ok' }, { status: longValue ? 'ok' : 'warn' }] }] } });
        F.mountAutomations({ automations: { total: longValue ? 100 : 2, tasks: [{ status: 'ok' }, { status: 'warn' }] } });
        F.mountLedger({ ledger: { expense_total: amount, by_category: [{ category: '测试', amount }] } });
        window.dispatchEvent(new Event('resize'));
        await new Promise(resolve => requestAnimationFrame(resolve));
        const numberLabel = /^(?:¥)?\d+(?:\.\d+)?(?:%|\/\d+)?$/;
        return Object.entries(rings).map(([id, caption]) => {
          const chart = window.echarts.getInstanceByDom(document.getElementById(id));
          const elements = chart.getZr().storage.getDisplayList(true);
          const ring = elements.find(el => el.type === 'sector' && el.shape.r0 > 0);
          const labels = elements.filter(el => el.type === 'tspan' && (el.style.text === caption || numberLabel.test(el.style.text)));
          const midpoint = labels.map(el => {
            const bounds = el.getBoundingRect().clone();
            const transform = el.getComputedTransform();
            if (transform) bounds.applyTransform(transform);
            return { x: bounds.x + bounds.width / 2, top: bounds.y, bottom: bounds.y + bounds.height };
          });
          return { id, ring: ring ? { x: ring.shape.cx, y: ring.shape.cy } : null, midpoint };
        });

      }, { rings, width, longValue });
      for (const { id, ring, midpoint } of measurements) {
        assert.ok(ring, `${id} rendered a ring at ${width}px`);
        assert.equal(midpoint.length, 2, `${id} rendered both center labels at ${width}px`);
        assert.ok(midpoint.every(line => Math.abs(line.x - ring.x) < 1), `${id} horizontal alignment at ${width}px`);
        const groupY = (Math.min(...midpoint.map(line => line.top)) + Math.max(...midpoint.map(line => line.bottom))) / 2;
        assert.ok(Math.abs(groupY - ring.y) < 1, `${id} vertical alignment at ${width}px`);
      }
    }
  } finally {
    await browser.close();
  }
});

const primary = { model: 'Fixture A', wire_model: 'provider-a/fixture-a', provider: 'provider-a', effort: 'high' };
const target = {
  model: 'Fixture B', wire_model: 'provider-b/fixture-b', provider: 'provider-b', effort: 'high',
  benchmark: 'Fixture Bench', source_score: 0, score: 7.5, source_scenario_score: 81, scenario_score: 80,
  source: 'https://bench.invalid/fixture',
};
const gap = { ...primary, targets: [], reason: '缺少该强度的公开证据' };
const rows = [
  { ...primary, provider: 'retired', wire_model: 'retired/fixture-a', legacy_source: true,
    targets: [target, { ...target, model: 'Fixture C', wire_model: 'provider-c/fixture-c',
    provider: 'provider-c', source: 'about:blank', source_score: null, score: 0 }] },
  { ...gap, wire_model: 'alternate/fixture-a', provider: 'alternate', legacy_source: false },
  { ...gap, effort: 'max', reason: '缺少同档备选' },
  { ...gap, model: '未评分型号', wire_model: 'unrated-' + 'long'.repeat(24), effort: null, reason: '缺少场景分 <待测>' },
];
const desktop = { active: true, default_scenario: 'dev', drill: null, scenarios: [
  { id: 'ops', label: '运维验证', rows: [
    { ...gap, effort: 'medium', reason: '运维场景缺证据' },
    { ...rows[3], effort: 'medium', reason: '运维场景缺公开成绩' },
  ] },
  { id: 'dev', label: '软件验证', rows }, { id: 'empty', label: '空场景', rows: [] },
] };
const fallback = { entry: 'desktop', outcome: 'fallback_ok', at: '2026-01-01T08:00:00Z',
  requested_model: 'requested-fixture', effort: 'high', attempts: [
    { model: 'requested-fixture', status: 429, reason: 'rate_limit' }, { model: 'attempt-backup', status: 200 },
  ] };
const drill = { at: '2026-01-02T10:00:00Z', primary: 'drill-source', served_model: 'drill-backup',
  effort: 'max', turns: 2, same_thread: true, context_matched: false, transcript: 'fixture-omit-transcript' };

function routingPage(failover, fetch) {
  const matrix = { innerHTML: '', querySelector: () => null };
  const notices = [];
  const nodes = { '#desktop-route-matrix': matrix, '#toast-stack': { appendChild: el => notices.push(el) } };
  const context = { fetch, setTimeout() {}, clearTimeout() {}, localStorage: { getItem: () => null }, window: { addEventListener() {} }, document: {
    querySelector: selector => nodes[selector] || null,
    querySelectorAll: () => [], createElement: () => ({ remove() {} }),
  } };
  assert.ok(appSource.includes(boot));
  vm.runInNewContext(appSource.replace(boot, 'globalThis.app = { state, renderModelBenchmarks, bindStageEvents, loadTabData };'), context);
  const app = context.app;
  app.state.tab = 'gw-benchmarks';
  app.state.benchmarkView = 'routing';
  app.state.modelBenchmarks = { ok: true, failover: structuredClone(failover) };
  app.bindStageEvents();
  return {
    render: app.renderModelBenchmarks, notices,
    refresh: () => app.loadTabData('gw-benchmarks'),
    select(key, value) {
      matrix.onchange({ target: { dataset: { desktopFilter: key }, value } });
      return matrix.innerHTML;
    },
    clickDefault(id) {
      const button = { dataset: { desktopDefault: id } };
      return matrix.onclick({ target: { closest: () => button } });
    },
  };
}

test('uses the published default and keeps every source row, both targets and score pairs in API order', () => {
  const html = routingPage({ desktop }).render();
  assert.match(html, /默认场景 · 软件验证/);
  assert.match(html, /桌面入口已接入/);
  assert.match(html, /value="dev" selected/);
  assert.match(html, /本场景 2 个模型 · 已映射 1 条 · 缺口 3 条/);
  assert.equal((html.match(/class="st-ladder-row desktop-route-row"/g) || []).length, rows.length);
  for (const item of [...rows, ...rows[0].targets]) assert.ok(html.includes(item.wire_model));
  assert.ok(html.indexOf(target.wire_model) < html.indexOf('provider-c/fixture-c'));
  assert.match(html, /场景分 81 → 80/);
  assert.match(html, /公开分 0 → 7\.5/);
  assert.match(html, /公开分 — → 0/);
  assert.match(html, /href="https:\/\/bench.invalid\/fixture"[^>]*>Fixture Bench/);
  assert.match(html, /缺少场景分 &lt;待测&gt;/);
  assert.doesNotMatch(html, /href="about:blank"|运维场景缺证据/);
});

test('labels a legacy wire only in its request heading and lists the published backup wires in order', () => {
  const page = routingPage({ desktop });
  const mapped = page.select('coverage', 'mapped');
  const [request, backups] = mapped.split('<div class="desktop-route-targets">');
  assert.match(request, /<span class="st-lad-role">请求模型 · 旧聊天型号<\/span>/);
  assert.match(request, /retired\/fixture-a/);
  assert.match(backups, /provider-b\/fixture-b[\s\S]*provider-c\/fixture-c/);
  assert.doesNotMatch(backups, /旧聊天型号|retired\/fixture-a/);
  assert.doesNotMatch(page.select('coverage', 'gap'), /旧聊天型号/);
});

test('the actual controls intersect effort and coverage, keep ungraded sources, and handle empty scenarios', () => {
  const page = routingPage({ desktop });
  assert.match(page.select('effort', 'high'), /已映射 1 条 · 缺口 1 条/);
  let html = page.select('coverage', 'gap');
  assert.match(html, /alternate\/fixture-a/);
  assert.doesNotMatch(html, /provider-b\/fixture-b|缺少同档备选/);
  html = page.select('coverage', 'mapped');
  assert.match(html, /provider-b\/fixture-b/);
  assert.doesNotMatch(html, /alternate\/fixture-a/);
  assert.match(page.select('effort', 'max'), /当前筛选没有匹配的路由/);
  assert.match(page.select('coverage', 'gap'), /缺少同档备选/);
  assert.match(page.select('effort', ''), /未评分型号/);
  html = page.select('scenario', 'ops');
  assert.match(html, /value="\*" selected/);
  assert.match(html, /运维场景缺证据/);
  assert.match(html, /未评分型号/);
  assert.doesNotMatch(html, /缺少场景分 &lt;待测&gt;/);
  assert.match(page.select('scenario', 'empty'), /本场景暂无路由明细/);
  assert.match(page.render(), /value="empty" selected/);
  assert.match(page.render(), /默认场景 · 软件验证/);
});

test('previewing filters is read-only; only an explicit click sets a different default', async () => {
  const writes = [];
  const ui = routingPage({ desktop }, async (url, request) => {
    writes.push([request.method, url, request.headers['Content-Type'], JSON.parse(request.body)]);
    return { ok: true, json: async () => ({ ok: true, scenario: 'ops' }) };
  });
  assert.doesNotMatch(ui.render(), /data-desktop-default/);
  assert.match(ui.select('scenario', 'ops'), /data-desktop-default="ops"/);
  ui.select('effort', 'medium');
  ui.select('coverage', 'gap');
  assert.doesNotMatch(ui.select('scenario', 'dev'), /data-desktop-default/);
  ui.select('scenario', 'ops');
  ui.select('effort', 'medium');
  assert.deepEqual(writes, []);
  await ui.clickDefault('ops');
  assert.deepEqual(writes, [['POST', '/api/actions/codex-failover-scenario', 'application/json', { scenario: 'ops' }]]);
  assert.match(ui.render(), /默认场景 · 运维验证/);
  assert.match(ui.render(), /value="medium" selected/);
  assert.match(ui.render(), /value="gap" selected/);
  assert.doesNotMatch(ui.render(), /data-desktop-default/);
  assert.equal(ui.notices.at(-1).className, 'toast ok');
  assert.match(ui.notices.at(-1).textContent, /运维验证.*当前聊天.*下一次请求.*生效/);
  await ui.clickDefault('ops');
  assert.equal(writes.length, 1);
  assert.doesNotMatch(routingPage({ desktop: { ...desktop, default_scenario: null } }).render(), /data-desktop-default/);
});

test('a refusal or unconfirmed scenario keeps the default and leaves the selection ready to retry', async () => {
  let reply;
  const ui = routingPage({ desktop }, async () => ({ ok: true, json: async () => reply }));
  ui.select('scenario', 'ops');
  for (const result of [{ ok: false, reason: 'fixture_denied' }, { ok: true, scenario: 'empty' }, { ok: true }]) {
    reply = result;
    await ui.clickDefault('ops');
    assert.equal(ui.notices.at(-1).className, 'toast err');
    if (reply.reason) assert.match(ui.notices.at(-1).textContent, /fixture_denied/);
    assert.match(ui.render(), /默认场景 · 软件验证/);
    assert.match(ui.render(), /value="ops" selected/);
    assert.match(ui.render(), /data-desktop-default="ops"/);
    assert.doesNotMatch(ui.render(), /data-desktop-default="ops"[^>]*disabled/);
  }
  reply = { ok: true, scenario: 'ops' };
  await ui.clickDefault('ops');
  assert.match(ui.render(), /默认场景 · 运维验证/);
});

test('a pending save survives preview changes and an older poll cannot roll back its receipt', async () => {
  let finishSave, finishRead;
  let posts = 0;
  const ui = routingPage({ desktop }, (url, request) => {
    if (request?.method === 'POST') {
      posts++;
      return new Promise(resolve => { finishSave = resolve; });
    }
    if (!url.startsWith('/api/model-benchmarks')) return Promise.resolve({ ok: true, json: async () => null });
    return new Promise(resolve => { finishRead = resolve; });
  });
  const poll = ui.refresh();
  ui.select('scenario', 'ops');
  const pending = ui.clickDefault('ops');
  assert.match(ui.select('scenario', 'empty'), /data-desktop-default="empty"[^>]*disabled/);
  await ui.clickDefault('empty');
  assert.equal(posts, 1);
  finishSave({ ok: true, json: async () => ({ ok: true, scenario: 'ops' }) });
  await pending;
  finishRead({ ok: true, json: async () => ({ ok: true, failover: { desktop: { ...desktop, active: false } } }) });
  await poll;
  const html = ui.render();
  assert.match(html, /默认场景 · 运维验证/);
  assert.match(html, /桌面入口待接入/);
  assert.match(html, /value="empty" selected/);
  assert.doesNotMatch(html, /data-desktop-default="empty"[^>]*disabled/);
  const fresh = ui.refresh();
  finishRead({ ok: true, json: async () => ({ ok: true, failover: { desktop: { ...desktop, default_scenario: 'empty' } } }) });
  await fresh;
  assert.match(ui.render(), /默认场景 · 空场景/);
  assert.doesNotMatch(ui.render(), /data-desktop-default/);
});

test('shows pending, unpublished and legacy data without inferring actual routes', () => {
  assert.match(routingPage({ desktop: { ...desktop, active: false } }).render(), /桌面入口待接入/);
  const html = routingPage({ client: { active: true }, mappings: [primary],
    receipts: [{ ...fallback, entry: undefined }] }).render();
  assert.match(html, /桌面入口状态未知/);
  assert.match(html, /暂无桌面场景路由数据/);
  assert.match(html, /暂无桌面成功交接回执/);
  assert.match(html, /最近容灾切换回执（1）/);
  assert.match(html, /requested-fixture 429 调用限流 → attempt-backup 200/);
  assert.doesNotMatch(html, /provider-a\/fixture-a|undefined/);
});

test('renders the cooling receipt as a primary recheck', () => {
  const receipt = { ...fallback, outcome: 'routes_cooling', attempts: [fallback.attempts[0]] };
  const html = routingPage({ desktop, receipts: [receipt] }).render();
  assert.match(html, /主备均在冷却，已复查主路/);
  assert.match(html, /暂无桌面成功交接回执/);
  assert.doesNotMatch(html, /routes_cooling/);
});

test('selects the latest successful desktop handoff, including sticky continuations and legacy attempts', () => {
  const sticky = { ...fallback, outcome: 'sticky_ok', at: '2026-01-01T09:00:00Z', served_model: 'confirmed-sticky' };
  const later = { ...fallback, at: '2026-01-01T10:00:00Z', served_model: 'not-a-desktop-handoff' };
  const receipts = [fallback, sticky, { ...later, outcome: 'backups_failed' }, { ...later, entry: 'api' }, { ...later, synthetic: true }];
  const history = routingPage({ desktop, receipts }).render().split('最近演练')[0];
  assert.match(history, /requested-fixture → confirmed-sticky/);
  assert.match(history, /备路续接成功 · 2026-01-01 09:00:00/);
  assert.doesNotMatch(history, /not-a-desktop-handoff|attempt-backup/);
  const earlier = routingPage({ desktop, receipts: [fallback] }).render().split('最近演练')[0];
  assert.match(earlier, /requested-fixture → attempt-backup/);
  assert.match(earlier, /备路接手成功/);
  const reported = { ...fallback, attempts: [{ model: 'alias', returned_model: 'reported-backup' }] };
  assert.match(routingPage({ desktop, receipts: [reported] }).render(), /requested-fixture → reported-backup/);
});

test('reports drill evidence separately and preserves negative and missing continuity checks', () => {
  const html = routingPage({ desktop: { ...desktop, drill } }).render();
  assert.match(html.split('最近演练')[0], /暂无桌面成功交接回执/);
  assert.match(html, /最近演练[\s\S]*drill-source → drill-backup/);
  assert.match(html, /2 轮[\s\S]*同一会话[\s\S]*上下文不匹配/);
  assert.doesNotMatch(html, /fixture-omit-transcript|最近容灾切换回执|备路接手成功/);
  const partial = { ...drill, turns: 0, same_thread: false, context_matched: null };
  assert.match(routingPage({ desktop: { ...desktop, drill: partial } }).render(), /0 轮[\s\S]*不同会话[\s\S]*上下文未核对/);
  assert.match(routingPage({ desktop }).render(), /暂无演练记录/);
  const turns = { ...drill, turns: ['fixture-omit-turn'], context_matched: true };
  const verified = routingPage({ desktop: { ...desktop, drill: turns } }).render();
  assert.match(verified, /1 轮[\s\S]*上下文匹配/);
  assert.doesNotMatch(verified, /fixture-omit-turn/);
});

// Set DESKTOP_ROUTE_BROWSER=1 with Playwright and Chrome available to run the offline browser check.
test('global command and route picker inputs expose accessible names', {
  skip: process.env.DESKTOP_ROUTE_BROWSER !== '1' && 'set DESKTOP_ROUTE_BROWSER=1 to include Chrome',
}, async () => {
  const { chromium } = require(process.env.FLEET_PLAYWRIGHT_MODULE || 'playwright');
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const origin = 'https://cockpit.invalid';
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin || request.method() !== 'GET') return route.abort();
      if (url.pathname === '/api/stream') return route.fulfill({ status: 204 });
      if (url.pathname === '/api/overview') {
        return route.fulfill({ json: { ok: true, ts: new Date().toISOString() } });
      }
      if (url.pathname === '/api/magpie') {
        return route.fulfill({ json: {
          ok: true,
          providers: [{ id: 'codex-direct', name: 'Codex 直连', app_type: 'codex', is_current: true }],
          live_state: { apps: { codex: { effective_mode: 'direct', stack_members: [] } } },
          config: { routing_groups: [] },
        } });
      }
      if (url.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
      return route.fulfill({ path: path.join(frontend, url.pathname === '/' ? 'index.html' : url.pathname) });
    });
    await page.goto(origin + '/');
    const cmdButton = page.getByRole('button', { name: ACCESSIBLE_NAMES.cmdkButton, exact: true });
    const cmdDialog = page.getByRole('dialog', { name: ACCESSIBLE_NAMES.cmdkDialog, exact: true });
    const cmdInput = page.getByRole('textbox', { name: ACCESSIBLE_NAMES.cmdkInput, exact: true });
    const hiddenCmdInput = page.getByRole('textbox', {
      name: ACCESSIBLE_NAMES.cmdkInput,
      exact: true,
      includeHidden: true,
    });
    const removedCmdInput = page.getByRole('textbox', {
      name: ACCESSIBLE_NAMES.removedStockCmdkInput,
      exact: true,
      includeHidden: true,
    });
    const pickerDialog = page.getByRole('dialog', { name: ACCESSIBLE_NAMES.pickerDialog, exact: true });
    const pickerInput = page.getByRole('textbox', { name: ACCESSIBLE_NAMES.pickerInput, exact: true });
    const hiddenPickerInput = page.getByRole('textbox', {
      name: ACCESSIBLE_NAMES.pickerInput,
      exact: true,
      includeHidden: true,
    });

    await cmdButton.waitFor({ state: 'visible' });
    assert.equal(await removedCmdInput.count(), 0);
    assert.equal(await hiddenCmdInput.count(), 1);
    assert.equal(await cmdInput.isVisible(), false);
    assert.equal(await cmdDialog.isVisible(), false);
    assert.equal(await hiddenPickerInput.count(), 1);
    assert.equal(await pickerInput.isVisible(), false);

    await cmdButton.click();
    await cmdDialog.waitFor({ state: 'visible' });
    await cmdInput.waitFor({ state: 'visible' });
    assert.equal(await cmdInput.evaluate(el => el === document.activeElement), true);
    await page.keyboard.press('Escape');
    await cmdInput.waitFor({ state: 'hidden' });
    assert.equal(await cmdDialog.isVisible(), false);
    assert.equal(await hiddenCmdInput.evaluate(el => el === document.activeElement), false);
    assert.equal(await page.evaluate(() => document.activeElement?.id !== 'cmdk-input'), true);

    await page.keyboard.press('Meta+k');
    await cmdDialog.waitFor({ state: 'visible' });
    await cmdInput.waitFor({ state: 'visible' });
    assert.equal(await cmdInput.evaluate(el => el === document.activeElement), true);
    await page.keyboard.press('Escape');
    await cmdInput.waitFor({ state: 'hidden' });
    assert.equal(await cmdDialog.isVisible(), false);
    assert.equal(await hiddenCmdInput.evaluate(el => el === document.activeElement), false);
    assert.equal(await page.evaluate(() => document.activeElement?.id !== 'cmdk-input'), true);

    await page.locator('.ccs-nav-item[data-tab="gw-providers"]').click();
    const pickButton = page.locator('[data-mp-pick="codex"]');
    await pickButton.waitFor({ state: 'visible' });
    await pickButton.click();
    await pickerDialog.waitFor({ state: 'visible' });
    await pickerInput.waitFor({ state: 'visible' });
    await page.waitForFunction(() => document.activeElement?.id === 'mp-picker-input');
    await page.keyboard.press('Escape');
    await pickerInput.waitFor({ state: 'hidden' });
    assert.equal(await pickerDialog.isVisible(), false);
    assert.equal(await hiddenPickerInput.evaluate(el => el === document.activeElement), false);
    assert.equal(await page.evaluate(() => document.activeElement?.id !== 'mp-picker-input'), true);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});

test('filters routes at desktop and mobile widths and saves a new default through the page button', {
  skip: process.env.DESKTOP_ROUTE_BROWSER !== '1' && 'set DESKTOP_ROUTE_BROWSER=1 to include Chrome',
}, async () => {
  const { chromium } = require('playwright');
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(6000);
    await page.clock.install();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const origin = 'https://cockpit.invalid';
    let benchmarkReads = 0;
    let published = { ...desktop, drill };
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin || request.method() !== 'GET') {
        errors.push('Unexpected request ' + request.method() + ' ' + url.pathname);
        return route.abort();
      }
      if (url.pathname === '/api/model-benchmarks') {
        benchmarkReads++;
        return route.fulfill({ json: { ok: true, failover: { desktop: published, receipts: [fallback] },
          studio: { failover_ladders: [{ label: '评测参考场景', daily_weight: 20, accent: '#81746b' }] } } });
      }
      if (url.pathname === '/api/stream') return route.fulfill({ status: 204 });
      if (url.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
      return route.fulfill({ path: path.join(frontend, url.pathname === '/' ? 'index.html' : url.pathname) });
    });
    await page.goto(origin + '/?tab=gw-benchmarks&view=routing');
    const panel = page.getByRole('region', { name: 'Codex 桌面实际路由' });
    await panel.waitFor();
    const scenario = panel.getByLabel('场景', { exact: true });
    const effort = panel.getByLabel('推理强度');
    const coverage = panel.getByLabel('路由状态');
    const setDefault = panel.getByRole('button', { name: '设为 Codex 默认场景' });
    assert.equal(await scenario.inputValue(), 'dev');
    assert.equal(await setDefault.count(), 0);
    const reference = page.getByText('评测参考场景', { exact: true });
    assert.equal(await reference.isVisible(), false);
    await page.getByText('查看评测推荐阶梯').click();
    assert.equal(await reference.isVisible(), true);
    assert.equal(await panel.getByText('评测参考场景').count(), 0);
    await panel.getByText('最近容灾切换回执', { exact: false }).click();
    const readsBefore = benchmarkReads;
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await effort.selectOption('high');
      await coverage.selectOption('mapped');
      assert.equal(await panel.locator('.desktop-route-row').count(), 1);
      assert.equal(await panel.locator('.is-l1 .st-lad-role').innerText(), '请求模型 · 旧聊天型号');
      assert.equal(await panel.locator('.is-l2').count(), 2);
      assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'mapped routes overflow');
      await coverage.selectOption('gap');
      await effort.selectOption('');
      assert.match(await panel.locator('.desktop-route-row').innerText(), /未评分型号/);
      assert.ok(await panel.locator('details').evaluate(details => details.open));
      assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'routing panel overflows');
      assert.ok(await effort.evaluate(el => el === document.activeElement));
    }
    await scenario.selectOption('ops');
    assert.ok(await setDefault.isVisible());
    assert.equal(await effort.inputValue(), '*');
    assert.equal(benchmarkReads, readsBefore);
    published = { ...desktop, active: false, default_scenario: 'empty' };
    await page.clock.runFor(30000);
    await panel.getByText('桌面入口待接入').waitFor();
    assert.ok(await panel.getByText('默认场景 · 空场景').isVisible());
    assert.ok(await panel.getByText('暂无演练记录').isVisible());
    assert.ok(await panel.locator('details').evaluate(details => details.open));
    assert.ok(await reference.isVisible());
    await page.getByRole('button', { name: '多维工作台', exact: true }).click();
    await page.getByRole('button', { name: '智能容灾', exact: true }).click();
    assert.equal(await scenario.inputValue(), 'ops');
    assert.equal(await coverage.inputValue(), 'gap');
    assert.match(await panel.locator('.desktop-route-row').first().innerText(), /运维场景缺证据/);
    assert.equal(benchmarkReads, readsBefore + 1);

    const writes = [];
    let finishSave;
    const held = new Promise(resolve => { finishSave = resolve; });
    await page.route(origin + '/api/actions/codex-failover-scenario', async route => {
      const request = route.request();
      writes.push([request.method(), request.postDataJSON()]);
      if (writes.length === 1) return route.fulfill({ status: 400, json: { ok: false, reason: 'fixture_denied' } });
      await held;
      published = { ...published, default_scenario: request.postDataJSON().scenario };
      return route.fulfill({ json: { ok: true, scenario: published.default_scenario } });
    });
    await setDefault.click();
    await page.locator('.toast.err').filter({ hasText: 'fixture_denied' }).waitFor();
    assert.ok(await panel.getByText('默认场景 · 空场景').isVisible());
    assert.ok(await setDefault.isEnabled());

    await setDefault.click();
    const pending = panel.getByRole('button', { name: '保存中…' });
    await pending.waitFor();
    assert.ok(await pending.isDisabled());
    await effort.selectOption('medium');
    assert.ok(await pending.isDisabled());
    finishSave();
    await panel.getByText('默认场景 · 运维验证').waitFor();
    await page.locator('.toast.ok').filter({ hasText: /当前聊天.*下一次请求.*生效/ }).waitFor();
    assert.equal(await setDefault.count(), 0);
    assert.equal(await effort.inputValue(), 'medium');
    assert.equal(await coverage.inputValue(), 'gap');
    await page.reload();
    await panel.waitFor();
    assert.equal(await scenario.inputValue(), 'ops');
    assert.equal(await setDefault.count(), 0);
    assert.deepEqual(writes, [['POST', { scenario: 'ops' }], ['POST', { scenario: 'ops' }]]);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});

test('live request console stays attributable and overflow-safe at desktop and mobile widths', {
  skip: process.env.DESKTOP_ROUTE_BROWSER !== '1' && 'set DESKTOP_ROUTE_BROWSER=1 to include Chrome',
}, async () => {
  const { chromium } = require('playwright');
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const origin = 'https://cockpit-route.invalid';
    const liveRoutes = [
      { app_type: 'codex', provider_id: 'fandai-gemini', model: 'ccs-gemini/gemini-4-neon', count: 2 },
      { app_type: 'codex', provider_id: 'codex', model: 'gpt-6.2-4', count: 1 },
    ];
    const writes = [];
    let saveAllowed = false;
    const activity = routes => ({
      source: 'ok', observed_at: new Date().toISOString(), routes,
      mini_provider_receipts: [{ provider_id: 'fandai-gemini', status_code: 401, state: 'warn' }],
    });
    await page.addInitScript(() => {
      window.EventSource = class extends EventTarget {
        constructor() {
          super();
          window.fixtureStream = this;
        }
        close() {}
      };
    });
    const providers = [
      { id: 'first', name: 'First Provider', app_type: 'gemini', default_model: 'gemini-4-hydrogen', is_current: true },
      { id: 'second', name: 'Second Provider', app_type: 'codex', route_models: ['deepseek-v4.1-flash'] },
    ];
    await page.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/api/magpie/create-provider' && request.method() === 'POST') {
        writes.push(request.postDataJSON());
        if (!saveAllowed) return route.fulfill({ json: { ok: false, reason: 'fixture_denied' } });
        return route.fulfill({ json: { ok: true } });
      }
      if (url.pathname === '/api/magpie') {
        return route.fulfill({ json: {
          ok: true, providers, config: {}, trace: {
            traces: [], summary: {}, live_activity: activity(liveRoutes),
            provider_connectivity: [{ provider_id: 'fandai-gemini', status_code: 200, state: 'ok' }],
          },
          live_state: { apps: { gemini: { effective_mode: 'route', stack_members: ['first'] } } },
        } });
      }
      if (url.pathname === '/api/magpie/state') return route.fulfill({ json: {} });
      if (url.pathname === '/api/magpie/analytics') {
        return route.fulfill({ json: { totals: {
          requests: 12, errors: 1, input_tokens: 2000, output_tokens: 500,
          cache_read_tokens: 8000, cache_hit_rate: 80,
        } } });
      }
      if (url.pathname === '/api/magpie/logs') {
        return route.fulfill({ json: { logs: [
          { time: '2026-12-01T18:49:18+08:00', app_type: 'codex', provider: 'second',
            model: 'deepseek-v4.1-flash', status: 200, input_tokens: 1274, output_tokens: 383,
            cache_read_tokens: 158080, duration_ms: 4316 },
          { time: '2026-12-01T18:50:18+08:00', app_type: 'gemini', provider: 'first',
            model: 'gemini-4-hydrogen', status: 503, duration_ms: 900, error: 'upstream_unavailable' },
        ] } });
      }
      if (url.pathname === '/api/monitor') {
        return route.fulfill({ json: { devices: { book: { collected_at: new Date().toISOString(),
          workspace_routes: { version: 1, sources: { magpie_lifecycle: 'ok' }, sessions: [{
            agent: 'gemini', session: 'session-active', workspace: 'project-fixture',
            selected_model: 'gemini-4-hydrogen', receipts: [],
            live_requests: [{ status: 'started', phase: 'upstream', gateway_model: 'gemini-4-hydrogen',
              at: '2026-12-01T18:51:18+08:00' }],
          }] },
        }, mini: {} } } });
      }
      if (url.pathname === '/api/overview') return route.fulfill({ json: { ok: true, ts: new Date().toISOString() } });
      if (url.pathname.startsWith('/api/')) return route.fulfill({ json: {} });
      return route.fulfill({ path: path.join(frontend, url.pathname === '/' ? 'index.html' : url.pathname) });
    });

    await page.goto(origin + '/?tab=gw-logs');
    const consoleRegion = page.getByRole('region', { name: '请求记录' });
    await consoleRegion.waitFor();
    const active = page.locator('[data-fold="requests-active"]');
    const finished = page.locator('[data-fold="requests-finished"]');
    await active.locator('summary').click();
    await finished.locator('summary').click();
    const activeRows = active.locator('.route-request-row');
    const finishedRows = finished.locator('.route-request-row');
    assert.equal(await activeRows.count(), 2);
    assert.match(await activeRows.nth(0).innerText(), /反代 Gemini[\s\S]*请求中 · 2 路/);
    assert.match(await activeRows.nth(1).innerText(), /ChatGPT/);
    assert.match(await finishedRows.nth(0).innerText(), /Second Provider[\s\S]*88\.7 tok\/s/);
    assert.match(await finishedRows.nth(1).innerText(), /First Provider[\s\S]*失败/);
    await finishedRows.nth(0).evaluate(el => { window.originalReceipt = el; });
    await activeRows.nth(1).focus();
    await page.waitForFunction(() => Boolean(window.fixtureStream));
    await page.evaluate(live_activity => {
      window.fixtureStream.dispatchEvent(new MessageEvent('pulse', {
        data: JSON.stringify({ ts: live_activity.observed_at, ai_live: { live_activity } }),
      }));
    }, activity(liveRoutes.slice(1)));
    await activeRows.filter({ hasText: 'ccs-gemini/gemini-4-neon' }).waitFor({ state: 'detached' });
    assert.equal(await activeRows.count(), 1);
    assert.equal(await activeRows.nth(0).evaluate(el => el === document.activeElement), true);
    assert.equal(await finishedRows.nth(0).evaluate(el => el === window.originalReceipt), true);
    await page.locator('button[data-jump-tab="gw-providers"]').first().click();
    await page.locator('#ec-gw-sankey').waitFor();
    await page.getByText('gpt-6.2-4', { exact: true }).waitFor();
    await page.getByText('ccs-gemini/gemini-4-neon', { exact: true }).waitFor();
    const receiptTile = page.locator('#ec-gw-sankey .mp-topo-pill').filter({ hasText: '反代 Gemini' });
    await receiptTile.getByText('部分异常', { exact: true }).waitFor();
    assert.match(await receiptTile.innerText(), /MacBook 可连通.*Mac mini 鉴权失败/s);
    await page.setViewportSize({ width: 390, height: 900 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1));
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.locator('button[data-jump-tab="gw-logs"]').first().click();
    await consoleRegion.waitFor();
    assert.equal(await active.evaluate(el => el.open), true);
    assert.equal(await finished.evaluate(el => el.open), true);
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1),
        `page overflow at ${width}px`);
      assert.ok(await consoleRegion.evaluate(el => el.scrollWidth <= el.clientWidth + 1),
        `route console overflow at ${width}px`);
    }
    await finishedRows.nth(0).click();
    await page.locator('.drawer-title').filter({ hasText: 'deepseek-v4.1-flash' }).waitFor();
    assert.match(await page.locator('.drawer-body').innerText(), /Second Provider/);
    await page.keyboard.press('Escape');
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.locator('button[data-jump-tab="gw-usage"]').first().click();
    const usage = page.locator('[data-fold="usage-details"]');
    await usage.locator('summary').click();
    await usage.getByRole('button', { name: '供应商报错率' }).click();
    await page.locator('button[data-jump-tab="gw-suppliers"]').first().click();
    await page.locator('#btn-ccs-add-toggle').click();
    const form = page.locator('#ccs-add-form');
    await form.getByLabel('标识').fill('fixture-provider');
    await form.getByLabel('名称').fill('Fixture Provider');
    await form.getByLabel('接口地址').fill('https://provider.invalid/v1');
    await form.getByLabel('默认模型').fill('fixture-model');
    const save = form.getByRole('button', { name: '保存供应商' });
    await save.click();
    await page.getByText(/fixture_denied/).waitFor();
    assert.equal(await form.evaluate(el => el.open), true);
    assert.equal(await form.getByLabel('标识').inputValue(), 'fixture-provider');
    saveAllowed = true;
    await save.click();
    await form.waitFor({ state: 'hidden' });
    assert.equal(writes.length, 2);
    assert.equal(writes[1].base_url, 'https://provider.invalid/v1');
    await page.locator('button[data-jump-tab="gw-usage"]').first().click();
    assert.equal(await usage.evaluate(el => el.open), true);
    assert.equal(await usage.getByRole('button', { name: '供应商报错率' }).getAttribute('aria-pressed'), 'true');

    await page.goto(origin + '/?tab=overview');
    const workbuddy = page.locator('[data-node-id="ai-client-workbuddy"]');
    await workbuddy.waitFor({ state: 'attached' });
    await page.getByRole('button', { name: '泳道明细', exact: true }).click();
    await page.locator('#pf-overview').waitFor({ state: 'visible' });
    assert.equal(await workbuddy.isVisible(), false);
    await page.waitForFunction(() => Boolean(window.fixtureStream));
    for (const count of [1, 0]) {
      const snapshot = {
        ...activity(liveRoutes.slice(1)),
        client_tasks: count ? [{ app_type: 'workbuddy', count, hosts: { book: count } }] : [],
      };
      await page.evaluate(live_activity => {
        window.fixtureStream.dispatchEvent(new MessageEvent('pulse', {
          data: JSON.stringify({ ts: live_activity.observed_at, ai_live: { live_activity } }),
        }));
      }, snapshot);
      if (count) {
        await workbuddy.getByText('任务运行中 ×1', { exact: true }).waitFor();
        assert.match(await workbuddy.getAttribute('title'), /MacBook.*未观测到网关请求/);
        assert.ok(await page.locator('[data-node-id="ai-client-codex"]').isVisible());
      } else {
        await workbuddy.waitFor({ state: 'hidden' });
        assert.ok(await page.locator('[data-node-id="ai-client-codex"]').isVisible());
      }
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});
