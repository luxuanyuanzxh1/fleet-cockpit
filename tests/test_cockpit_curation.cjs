const assert = require('node:assert/strict');
const { join } = require('node:path');
const test = require('node:test');
const routes = require('../frontend/v2/routes.js');

const snapshot = now => {
  const row = (id, name, host, group, status, port) => ({
    id, name, host, group, status, port, tab: 'projects', checked_at: now,
    detail: 'fixture', summary: 'fixture', link: host === 'book' ? 'local' : 'thunderbolt',
  });
  return {
    version: 1, checked_at: now, sample_interval_seconds: 900,
    groups: [{ id: 'tools', label: '工具', icon: 'box' }, { id: 'system', label: '系统', icon: 'cpu' }],
    items: [
      row('quota-guard', 'GPT 额度保护', 'book', 'system', 'running', 21005),
      row('mude', 'mu 裁判', 'book', 'tools', 'idle', 21004),
      row('content', '内容采集', 'mini', 'tools', 'scheduled'),
      { ...row('trigger', '示例定时任务', 'mini', 'system', 'abnormal'),
        detail: '未能读取到任务结果，请检查这台 Mac 的网络连接和最近一次任务收集记录，等待下次检查。' },
      row('review', '<img id="invalid-node">', 'mini', 'tools', 'unknown'),
    ],
    quota_guard: { enabled: true, tripped: false, updated_at: now,
      windows: {
        five_hour: { observed_at: now, resets_at: now + 600, remaining_percent: 0 },
        weekly: { observed_at: now, resets_at: now + 36000, remaining_percent: 92 },
      } },
  };
};
const receipt = sample => ({ ok: true, lines: [JSON.stringify(sample)] });

test('shared service catalogue rejects malformed identities and duplicate groups before replacing the last reading', () => {
  const sample = snapshot(4000);
  assert.deepEqual(routes.parseWorkbench(receipt(sample)), JSON.parse(JSON.stringify(sample)));
  for (const invalid of [null, { ok: false, lines: ['{}'] }, { ok: true, lines: ['partial'] },
    receipt({ ...sample, checked_at: 0 }), receipt({ ...sample, sample_interval_seconds: -1 }),
    receipt({ ...sample, groups: sample.groups.concat(sample.groups[0]) }),
    receipt({ ...sample, items: sample.items.concat(sample.items[0]) }),
    ...[{ host: 'other' }, { id: '' }, { group: 'missing' }, { name: '  ' }].map(change =>
      receipt({ ...sample, items: [{ ...sample.items[0], ...change }] }))]) {
    assert.throws(() => routes.parseWorkbench(invalid));
  }
});

test('old links, missing samples, down hosts, clocks and true zero are distinct across three entry points', () => {
  const data = snapshot(4000);
  data.items[0].uptime_seconds = 0;
  data.items[2].tab = 'quant';
  data.items.push(...['dsh', 'quant'].map(id => ({ ...data.items[0], id })));
  const read = (now = 4000, failed = false) => routes.workbenchRows(data, failed, now);
  assert.equal(read().length, 5);
  assert.equal(read()[0].uptime, 0);
  assert.equal(read()[1].uptime, null);
  assert.equal(read()[2].tab, 'projects');
  assert.equal(routes.workbenchSummary(read()).filter, 'abnormal');
  assert.equal(routes.workbenchSummary(read()).pending.length, 1);
  data.items[3].checked_at = 1000;
  const states = read().map(i => i.status);
  assert.deepEqual(states, ['running', 'idle', 'scheduled', 'unknown', 'unknown']);
  assert.equal(routes.workbenchSummary(read()).filter, 'unknown');
  assert.equal(routes.workbenchSummary(read().slice(0, 3)).tone, 'ok');
  data.items[1].status = 'constructor';
  assert.equal(read()[1].status, 'unknown');
  for (const rows of [read(3969), read(5201), read(4000, true), []]) {
    const stats = routes.workbenchSummary(rows);
    assert.equal(stats.bad.length, 0);
    assert.equal(stats.label, '待核验');
    assert.equal(stats.tone, 'warn');
  }
});

test('quota requires a live local guard, observation and an unexpired reset per window', () => {
  const data = snapshot(4000);
  const read = (now = 4000, failed = false) => routes.quotaReadings(data, failed, now);
  assert.deepEqual(read().windows.map(w => w.remaining_percent), [0, 92]);
  assert.equal(read(4600).windows[0], null);
  assert.equal(read(4600).windows[1].remaining_percent, 92);
  assert.deepEqual(read(4000, true).windows, [null, null]);
  assert.deepEqual(read(5201).windows, [null, null]);
  data.quota_guard.tripped = true;
  assert.equal(read().status, '保护中');
  data.quota_guard.enabled = false;
  assert.equal(read().status, '保护已关');
  for (const bad of [-1, 101, null, '0', false, NaN]) {
    data.quota_guard.windows.weekly.remaining_percent = bad;
    assert.equal(read().windows[1], null);
  }
  data.quota_guard.windows.weekly.remaining_percent = 100;
  for (const bad of [{ observed_at: 2199 }, { resets_at: 4000 }, { observed_at: 4031 }, { resets_at: 4000 + 9 * 86400 }]) {
    const copy = structuredClone(data);
    Object.assign(copy.quota_guard.windows.weekly, bad);
    assert.equal(routes.quotaReadings(copy, false, 4000).windows[1], null);
  }
  for (const change of [{ host: 'mini' }, { status: 'unknown' }, { checked_at: 0 }]) {
    const copy = structuredClone(data);
    Object.assign(copy.items[0], change);
    assert.deepEqual(routes.quotaReadings(copy, false, 4000).windows, [null, null]);
  }
});

const origin = 'https://fleet-curation.invalid';
const frontend = join(__dirname, '../frontend');
const enabled = Boolean(process.env.FLEET_PLAYWRIGHT_MODULE);

async function inBrowser(run) {
  const { chromium } = require(process.env.FLEET_PLAYWRIGHT_MODULE);
  const browser = await chromium.launch({ executablePath: process.env.FLEET_CHROME_EXECUTABLE,
    channel: process.env.FLEET_CHROME_EXECUTABLE ? undefined : 'chrome' });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    const page = await context.newPage();
    const seen = [], writes = [], errors = [];
    const now = Date.now() / 1000;
    const source = { sample: snapshot(now), alerts: [], book: {}, assistant: { ok: true, updated_at: new Date().toISOString(),
      hermes: { gateway_state: 'running' }, platforms: [{ name: '<svg id="injected"></svg>', status: 'needs_auth' }] } };
    page.on('pageerror', e => errors.push(e.message));
    page.setDefaultTimeout(7000);
    await context.route('**/*', async route => {
      const req = route.request();
      const { pathname: path, origin: site } = new URL(req.url());
      if (site !== origin) return route.abort();
      if (req.method() !== 'GET') {
        if (path !== '/api/hardware/detail-focus') writes.push(path);
        return route.fulfill({ json: { ok: path === '/api/hardware/detail-focus' } });
      }
      if (path.startsWith('/api/')) seen.push(path);
      if (path === '/api/stream') return route.fulfill({ status: 204 });
      if (path === '/api/logs') return route.fulfill({ json: receipt(source.sample) });
      if (path === '/api/overview') {
        const at = new Date().toISOString();
        return route.fulfill({ json: { ok: true, ts: at, alerts: source.alerts, book: { hardware: {
          cpu_pct: 0, memory_pct: 8.5, sampled_at: at, ...source.book } }, mini: { online: false,
          hardware: { cpu_pct: 80, sampled_at: at } } } });
      }
      if (path === '/api/personal-assistant/status') return route.fulfill({ json: source.assistant });
      if (path.startsWith('/api/')) return route.fulfill({ json: { ok: true } });
      return route.fulfill({ path: join(frontend, path === '/' ? 'index.html' : path) });
    });
    const loc = s => page.locator(s);
    const click = s => loc(s).first().click();
    const wait = (s, state = 'visible') => loc(s).first().waitFor({ state });
    const visibility = hidden => page.evaluate(value => {
      Object.defineProperty(document, 'hidden', { value, configurable: true });
      document.dispatchEvent(new Event('visibilitychange'));
    }, hidden);
    const checkLayout = async width => {
      await page.setViewportSize({ width, height: 800 });
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.deepEqual(await page.evaluate(() => {
        const areas = document.querySelectorAll('html,.live-summary,.service-grid,.ccs-main-wrap,.ccs-header,.workbench-row,.workbench-toolbar,.cmdk-dialog,.pa-columns');
        return Array.from(areas).filter(el => el.clientWidth && el.scrollWidth - el.clientWidth > 2).map(el => el.className || el.localName);
      }), [], 'overflow at ' + width);
    };
    await page.goto(origin + '/?tab=overview');
    await wait('.service-tile');
    await run({ page, loc, click, wait, seen, source, visibility, checkLayout });
    assert.deepEqual(writes, []);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

test('action notices keep background refresh silent, compact, accessible and dismissible', { skip: !enabled }, async () => {
  await inBrowser(async ({ page, loc, seen, wait, click }) => {
    await page.route('**/app.js*', async route => {
      const code = require('node:fs').readFileSync(join(frontend, 'app.js'), 'utf8');
      await route.fulfill({ contentType: 'text/javascript', body: code.replace(
        "document.addEventListener('DOMContentLoaded', boot);",
        "window.notify = toast; window.emitChange = data => state.es.dispatchEvent(new MessageEvent('change', {data: JSON.stringify(data)})); document.addEventListener('DOMContentLoaded', boot);") });
    });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.reload();
    await wait('.service-tile');
    const initial = seen.filter(p => p === '/api/overview').length;
    const refreshed = page.waitForResponse(r => new URL(r.url()).pathname === '/api/overview');
    await page.evaluate(() => {
      document.documentElement.dataset.theme = 'dark';
      window.notify('写锁已释放');
      window.emitChange({source: 'action:/api/actions/agent-lock', summary: '已响应改动 /api/actions/agent-lock，自动联动更新相关模块', affected_tabs: ['agents']});
      window.notify('写锁已释放');
    });
    await refreshed;
    assert.ok(seen.filter(p => p === '/api/overview').length > initial);
    assert.deepEqual(await loc('.toast').allTextContents(), ['写锁已释放']);
    const dims = await loc('.toast').evaluate(el => {
      const css = getComputedStyle(el);
      return [el.offsetWidth, el.offsetHeight, css.backgroundColor, css.animationName];
    });
    assert.ok(dims[0] >= 100 && dims[0] < 196 && dims[1] >= 32 && dims[1] <= 48);
    assert.doesNotMatch(dims[2], /244, 244, 245/);
    assert.equal(dims[3], 'none');
    await loc('.toast button').focus();
    await page.keyboard.press('Enter');
    await wait('.toast', 'detached');
    await page.setViewportSize({ width: 320, height: 560 });
    await page.evaluate(() => {
      document.documentElement.dataset.theme = 'light';
      window.notify('连接未完成 ' + 'x'.repeat(160) + '<img id="unsafe">', 'err');
      window.notify('请检查设备状态', 'warn');
      window.notify('已更新');
      window.notify('已刷新');
    });
    assert.equal(await loc('#unsafe').count(), 0);
    assert.equal(await loc('.toast.err').count(), 1);
    assert.equal(await loc('.toast.err').getAttribute('role'), 'alert');
    assert.ok(await loc('.toast').count() <= 3);
    assert.equal(await loc('.toast').evaluateAll(rows => rows.every(el => el.getBoundingClientRect().left >= 8
      && el.getBoundingClientRect().right <= innerWidth - 8 && el.scrollWidth <= el.clientWidth + 1)), true);
    await click('.toast.err button');
    await wait('.toast.err', 'detached');
    await wait('.toast', 'detached');
  });
});

test('overview to device filters and keyboard search survives late, older and broken service snapshots', { skip: !enabled }, async () => {
  await inBrowser(async ({ page, loc, click, wait, source, checkLayout, seen }) => {
    assert.equal(await loc('.service-tile').count(), 5);
    assert.equal(await loc('#invalid-node').count(), 0);
    assert.equal(await loc('[data-reading="five"]').textContent(), '0%');
    assert.equal(await loc('[data-reading="book-cpu"]').textContent(), '0%');
    assert.equal(await loc('[data-reading="mini-cpu"]').textContent(), '—');
    assert.equal(await loc('[data-wb-focus]').getAttribute('data-wb-focus'), 'abnormal');
    assert.equal(seen.some(p => ['/api/magpie', '/api/system-deep', '/api/interflow', '/api/personal-assistant/status'].includes(p)), false);
    for (const width of [1440, 980, 390, 320]) await checkLayout(width);
    await click('[data-wb-focus]');
    await wait('[data-wb-item="trigger"]');
    assert.equal(await loc('.workbench-row').count(), 1);
    for (const width of [390, 320]) {
      await checkLayout(width);
      assert.equal(await loc('.workbench-pill').evaluate(el => {
        const range = document.createRange();
        range.selectNodeContents(el.lastChild);
        return range.getClientRects().length;
      }), 1, 'long diagnostics must not break the status label at ' + width);
    }
    await click('#wb-reset');
    await wait('#wb-reset', 'detached');
    assert.equal(await loc('.workbench-row').count(), 5);
    await loc('#sel-workbench-host').selectOption('mini');
    await click('[data-wb-group="tools"]');
    assert.equal(await loc('.workbench-row').count(), 2);
    await click('[data-wb-status="scheduled"]');
    assert.equal(await loc('.workbench-row').count(), 1);
    await wait('[data-wb-item="content"]');
    await checkLayout(320);
    await click('#btn-run-heal-top');
    await wait('#fleet-operation-confirm[open]');
    assert.equal(await page.evaluate(() => document.activeElement.value), 'cancel');
    await page.keyboard.press('Escape');
    await wait('#fleet-operation-confirm', 'detached');

    await click('#btn-mobile-more');
    await click('#btn-mobile-search');
    await loc('#cmdk-input').fill('21004');
    await checkLayout(320);
    await page.keyboard.press('Enter');
    await wait('[data-wb-item="mude"]');
    assert.equal(await loc('.workbench-row').count(), 1);
    await click('#wb-reset');
    await checkLayout(1440);
    await page.keyboard.press('Meta+k');
    await loc('#cmdk-input').fill('本地裁判');
    await page.keyboard.press('ArrowDown');
    assert.equal(await page.evaluate(() => document.activeElement.classList.contains('cmdk-item')), true);
    await page.keyboard.press('Enter');
    await wait('[data-wb-item="mude"]');
    const saved = source.sample;
    for (const broken of [null, { ...saved, checked_at: saved.checked_at - 1 }]) {
      source.sample = broken;
      await click('#btn-workbench-refresh');
      await wait('[data-wb-state="unknown"][data-wb-item="mude"]');
      source.sample = saved;
      await click('#btn-workbench-refresh');
      await wait('[data-wb-state="idle"][data-wb-item="mude"]');
    }
    await click('.domain-subbar [data-jump-tab="overview"]');
    await click('[data-service-id="review"]');
    await wait('[data-wb-item="review"]');
    assert.equal(await loc('#invalid-node').count(), 0);
  });
});

test('hardware clocks age independently and a missing observation cannot borrow a newer clock', { skip: !enabled }, async () => {
  await inBrowser(async ({ page, loc, click, wait, source, checkLayout }) => {
    source.book = { cpu_pct: 90, cpu_sampled_at: null, memory_pct: 0, thermal_state: 2,
      temperature_c: 85, fan_rpm: 0, sensor_sampled_at: new Date().toISOString() };
    await page.reload();
    await wait('.service-tile');
    assert.equal(await loc('[data-reading="book-cpu"]').textContent(), '—');
    assert.equal(await loc('[data-reading="book-mem"]').textContent(), '0%');
    assert.equal(await loc('[data-reading="book-heat"]').getAttribute('data-tone'), 'warn');
    await click('.live-book');
    await wait('.device-sheet');
    assert.deepEqual(await loc('.device-sheet dd').allTextContents(), ['—', '0 %', '85 °C', '0 RPM']);
    await click('#btn-drawer-close');
    const old = new Date(Date.now() - 500000).toISOString();
    source.book = { ...source.book, cpu_sampled_at: old, memory_sampled_at: old, sensor_sampled_at: old };
    await page.reload();
    await wait('.service-tile');
    for (const key of ['cpu','mem','heat']) assert.equal(await loc('[data-reading="book-' + key + '"]').textContent(), '—');
    await checkLayout(320);
    await click('#btn-mobile-more');
    await click('#btn-mobile-search');
    await wait('#cmdk-input');
    await click('#btn-cmdk-close');
    await wait('#cmdk-modal', 'hidden');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'btn-mobile-more');
  });
});

test('alert review never auto-dispatches, keeps private notices local and groups repeated categories', { skip: !enabled }, async () => {
  await inBrowser(async ({ page, loc, click, wait, source, checkLayout }) => {
    const alert = { title: '网络待核验', detail: '<img id="fake-alert">', severity: 'warn',
      target_tab: 'automations', category: '后台任务', host: 'book', target_peer: 'book-codex' };
    source.alerts = [alert, { ...alert, title: '任务待核验', target_peer: '' },
      { ...alert, title: '续期', target_tab: 'billing-ledger', category: '付费与余额' }];
    await page.reload();
    await wait('#btn-toggle-alerts');
    assert.equal(await loc('[data-alert-jump-tab]').count(), 2);
    await click('#btn-toggle-alerts');
    assert.equal(await loc('[data-alert-dispatch]').count(), 1);
    await click('[data-alert-dispatch]');
    await wait('#fleet-operation-confirm[open]');
    assert.match(await loc('#operation-message').innerText(), /MacBook Codex/);
    assert.match(await loc('#operation-message').innerText(), /网络待核验/);
    assert.equal(await loc('#fake-alert').count(), 0);
    await checkLayout(320);
    await page.keyboard.press('Escape');
    await wait('#fleet-operation-confirm', 'detached');
    assert.equal(await loc('[data-alert-dispatch]').isEnabled(), true);
  });
});

test('assistant reads only while selected, keeps disclosure state and cancels operations without a write', { skip: !enabled }, async () => {
  await inBrowser(async ({ page, loc, click, wait, seen, visibility, source, checkLayout }) => {
    const reads = () => seen.filter(p => p === '/api/personal-assistant/status').length;
    assert.equal(reads(), 0);
    await checkLayout(390);
    await click('#btn-mobile-more');
    await click('#btn-mobile-assistant');
    await wait('.pa-metrics');
    assert.equal(reads(), 1);
    assert.equal(await loc('#injected').count(), 0);
    assert.equal(await loc('[data-section="actions"][open]').count(), 0);
    await click('[data-section="actions"] summary');
    for (const action of ['run_content_harvest', 'reconnect_feishu_ws']) {
      await click('[data-pa-act="' + action + '"]');
      await wait('#fleet-operation-confirm[open]');
      await click('#fleet-operation-confirm [value="cancel"]');
      await wait('#fleet-operation-confirm', 'detached');
    }
    await visibility(true);
    assert.equal(reads(), 1);
    source.assistant = { ...source.assistant, updated_at: new Date(0).toISOString() };
    await visibility(false);
    await wait('.pa-top .wb-uncertain');
    assert.equal(reads(), 2);
    assert.equal(await loc('[data-section="actions"][open]').count(), 1);
    await checkLayout(320);
    await click('.mnav-item[data-tab="overview"]');
    await wait('#pa-hermes-hub-card', 'detached');
    await visibility(true);
    await visibility(false);
    await wait('.service-tile');
    assert.equal(reads(), 2);
    await checkLayout(1440);
    await click('#btn-cmdk');
    await loc('#cmdk-input').fill('个人助理');
    await page.keyboard.press('Enter');
    await wait('.pa-metrics');
    assert.equal(reads(), 3);
  });
});

test('opening the graph loads detail on demand, updates selected nodes safely and releases the canvas', { skip: !enabled }, async () => {
  await inBrowser(async ({ page, loc, click, wait, seen }) => {
    await page.evaluate(() => {
      const original = window.FleetCytoTopology.mount;
      window.FleetCytoTopology.mount = (...args) => (window.testGraph = original(...args));
    });
    assert.equal(seen.includes('/api/interflow'), false);
    const loaded = page.waitForResponse(r => new URL(r.url()).pathname === '/api/interflow');
    await click('[data-overview-mode="cyto"]');
    await loaded;
    await wait('#cyto-canvas canvas');
    const result = await page.evaluate(() => {
      const graph = window.testGraph;
      const id = 'hw-mini';
      graph.cy.getElementById(id).emit('tap');
      graph.updateNodes([{ id, state: 'warn', statusText: '待核验', sub: '<b>新读数</b>' }]);
      const sub = document.querySelector('.cyto-insp-sub');
      return [sub?.textContent, sub?.children.length, document.querySelector('.cyto-insp-badge')?.textContent];
    });
    assert.deepEqual(result, ['<b>新读数</b>', 0, '待核验']);
    await click('[data-cy-filter="abnormal"]');
    assert.equal(await loc('[data-cy-filter="abnormal"]').getAttribute('aria-pressed'), 'true');
    await click('[data-overview-mode="lanes"]');
    await wait('#pf-overview');
    await wait('#cyto-topo-shell', 'detached');
    assert.equal(await page.evaluate(() => window.testGraph.cy.destroyed()), true);
    await click('[data-overview-mode="services"]');
    await wait('.service-tile');
    assert.equal(await loc('#cyto-canvas').count(), 0);
  });
});

test('real edition opens on current releases and compares all verified AgentClash figures without writes', {skip:!enabled}, async () => {
  const edition = JSON.parse(require('node:fs').readFileSync(join(__dirname, 'fixtures/public-comparison.json')));
  const {public: pub, agents} = edition;
  const models = [...new Set(pub.profiles.filter(p => p.listed).map(p=>p.model))]
    .map(id=>({id, aliases:[], scopes:['mainstream'], scores:0}));
  await inBrowser(async ({page,loc,click,wait,checkLayout}) => {
    await page.route(origin+'/api/model-benchmarks', r=>r.fulfill({json:{
      ok:true, models, agents, public:pub, edition:edition.revision, cohorts:[], usage:{},
    }}));
    await page.goto(origin+'/?tab=gw-benchmarks');
    await wait('[data-bb-model]');
    assert.equal(await loc('[data-benchmark-view="public"]').getAttribute('aria-pressed'),'true');
    assert.equal(await loc('[data-bb-metric] option').count(),pub.metrics.length);
    const resize = async () => {
      for(const width of [1440,840,390,320]) {
        await checkLayout(width);
        const clipped = await loc('.bb-board,.bb-row,.bb-control,.bb-list,.bb-score,.bb-strip,.bb-pair').evaluateAll(nodes =>
          nodes.filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 2).map(el=>el.className));
        assert.deepEqual(clipped, [],'chart clipping at ' + width);
      }
    };
    const select = async (key,value) => loc('[data-bb-'+key+']').selectOption(value);
    for(const key of ['intelligence-index','atlas-finance-aa','aa-calendarbench','deeprsi','tinkerbench-aa','frontierphysics','aa-inboxbench']){
      await select('metric',key);
      const sorted = pub.profiles.filter(p=>p.listed && !p.deprecated && Number.isFinite(p.scores[key])).sort((a,b)=>b.scores[key]-a.scores[key]);
      const best = loc('[data-bb-model]').first();
      assert.equal(Number(await best.getAttribute('data-score')), sorted[0].scores[key]);
      const leaders = sorted.filter(p=>p.scores[key]===sorted[0].scores[key]).map(p=>p.id);
      assert.ok(leaders.includes(await best.getAttribute('data-bb-model')));
      assert.equal(new Set(await loc('[data-bb-model]').evaluateAll(nodes=>nodes.map(el=>el.dataset.release))).size,await loc('[data-bb-model]').count());
    }
    await select('metric','intelligence-index');
    await select('effort','high');
    const indexes=await loc('[data-bb-model]').evaluateAll(nodes=>nodes.map(n=>n.dataset.bbModel));
    assert.ok(indexes.length>0 && indexes.every(id=>pub.profiles.find(p=>p.id===id).effort==='high'));
    await select('effort','');
    await loc('[data-bb-search]').fill('no-such-model-xx');
    assert.equal(await loc('[data-bb-model]').count(),0);
    await loc('[data-bb-search]').fill('');
    await click('[data-bb-more]');
    assert.equal(await loc('[data-bb-model]').count(), new Set(pub.profiles.filter(p=>p.listed && Number.isFinite(p.scores['intelligence-index'])).map(p=>p.release)).size);
    await click('[data-bb-more]');
    await resize();
    await click('[data-benchmark-view="agents"]');
    await wait('[data-bb-agent]');
    const ranks = async()=>loc('[data-bb-agent]').evaluateAll(nodes=>nodes.map(el=>[el.dataset.bbAgent,+el.dataset.rank,+el.dataset.score]));
    const expected = agents.products.map(p=>[p.name,p.rank,p.score]);
    assert.deepEqual((await ranks()).sort(),expected.sort());
    await loc('[data-bb-weight]').focus();
    await page.keyboard.press('Home');
    assert.equal((await ranks())[0][2],100);
    assert.notDeepEqual((await ranks()).sort(),expected);
    await page.keyboard.press('End');
    const maximum = Math.max(...agents.products.map(p=>p.allowance));
    assert.equal((await ranks()).filter(p=>p[1]===1).length,agents.products.filter(p=>p.allowance===maximum).length);
    await click('[data-bb-reset]');
    assert.deepEqual((await ranks()).sort(),expected);
    await resize();
    await click('[data-bb-tab="swe"]');
    for (const [key,suite] of Object.entries(agents.suites)) {
      await select('suite',key);
      await select('first',suite.runs[2].id);
      const right = await loc('[data-bb-second]').inputValue();
      const scores=suite.runs.find(r=>r.id===right).results;
      for(const pair of ['01','10','11','00']){
        const count = suite.cases.filter((_,i)=>suite.runs[2].results[i]+scores[i]===pair).length;
        assert.equal(+await loc('[data-bb-pair="'+pair+'"]').getAttribute('data-count'),count);
      }
      await click('[data-bb-pair="10"]');
      assert.equal(await loc('[data-bb-case]').count(),suite.cases.filter((_,i)=>suite.runs[2].results[i]+scores[i]==='10').length);
      await resize();
    }
    await click('[data-bb-tab="terminal"]');
    assert.equal(await loc('[data-bb-run]').count(),agents.terminal.length);
    await resize();
    await loc('[data-bb-terminal-search]').fill(agents.terminal[0].model);
    assert.equal(+(await loc('[data-bb-run]').first().getAttribute('data-score')), agents.terminal[0].accuracy);
  });
});

test('studio normalizes its comparable weights, separates raw scores and gaps missing radar axes', {skip:!enabled},async()=>{
  const weights = {coding:24,automation:22,quant:20,knowledge:14,ops:10,ppt:5,video:5};
  const dimensions=Object.keys(weights).map((id,i)=>({id,short:id,label:id,daily_weight:weights[id],direct:i>4,
    accent:'var(--text-1)',components:[]}));
  const row=(id,scores,score)=>({id,group:'usable',display_name:id,channel:'fixture',personal_score:score,
    core_coverage_pct:score==null?51:100,dimensions:Object.fromEntries(dimensions.map((d,i)=>[d.id,{display_score:scores[i]}]))});
  const models=[row('first',[90,70,50,40,20,null,30],60.7),
    row('second',[20,20,20,20,20,90,70],20),row('sparse',[70,60,null,null,null,null,null],null)];
  const studio={ok:true,dimensions,models,presets:[{id:'daily',name:'daily',desc:'old',weights}],
    summary:{usable_count:models.length},champions:dimensions.map(d=>({dim_id:d.id,short:d.short}))};
  await inBrowser(async({page,loc,click,wait,checkLayout})=>{
    await page.route(origin+'/api/model-benchmarks', route=>route.fulfill({json:{ok:true,studio,usage:{},models:[]}}));
    await page.goto(origin+'/?tab=gw-benchmarks&view=studio');
    await wait('.st-radar-series');
    assert.deepEqual(await loc('.st-champ-w').allTextContents(),[...Array(5).fill('百分位'),'原分','原分']);
    const series=loc('.st-radar-series[data-model-id="first"]');
    assert.equal(await series.locator('polygon:not(.st-radar-dot)').count(),0);
    assert.equal(await series.locator('line').count(),5);
    assert.equal(await loc('.st-radar-series[data-model-id="second"] polygon').count(),1);
    const first=loc('[data-st-expand="first"] .st-wscore strong');
    assert.equal(await first.textContent(),'60.7');
    assert.equal(await loc('[data-st-expand=sparse] .st-wscore').count(),0);
    await click('[data-st-toggle-weights]');
    assert.equal(await loc('[data-st-weight]').count(),5);
    const ratio=()=>loc('.st-ribbon-legend b').evaluateAll(nodes=>nodes.reduce((sum,n)=>sum+parseFloat(n.textContent),0));
    assert.equal(await ratio(),100);
    const inp=loc('[data-st-weight="coding"]');
    await inp.press('ArrowRight');
    assert.equal(await inp.inputValue(),'25');
    assert.equal(await inp.evaluate(n=>n===document.activeElement),true);
    assert.equal(await ratio(),100);
    assert.equal(await first.textContent(),'61');
    for(const weight of Object.keys(weights).slice(0,5)){
      await loc('[data-st-weight="'+weight+'"]').press('Home');
    }
    assert.equal(await loc('.st-wscore').count(),0);
    assert.equal(await ratio(),0);
    assert.match(await loc('.st-profile-card').textContent(),/至少/);
    await click('[data-st-preset="daily"]');
    assert.equal(await first.textContent(),'60.7');
    await click('[data-st-raw="video"]');
    assert.equal(await loc('.st-row').first().getAttribute('data-st-expand'),'second');
    assert.equal(await loc('[data-st-expand=sparse] .st-rank-cell').innerText(),'—');
    await click('[data-st-raw="ppt"]');
    assert.equal(await loc('[data-st-expand=first] .st-rank-cell').innerText(),'—');
    await click('[data-st-preset="daily"]');
    assert.equal(await loc('.st-row').first().getAttribute('data-st-expand'),'first');
    for(const w of [1440,768,390,320]) await checkLayout(w);
  });
});
