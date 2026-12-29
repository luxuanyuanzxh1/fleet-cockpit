const assert = require('node:assert/strict');
const { join } = require('node:path');
const { setTimeout: wait } = require('node:timers/promises');
const test = require('node:test');

const origin = 'https://fleet-fixture.invalid';
const frontend = join(__dirname, '../frontend');
const enabled = Boolean(process.env.FLEET_PLAYWRIGHT_MODULE);

test('button presses survive refreshes, keep one write in flight, and sync confirmed sleep state', { skip: !enabled }, async () => {
  const { chromium } = require(process.env.FLEET_PLAYWRIGHT_MODULE);
  const browser = await chromium.launch({ executablePath: process.env.FLEET_CHROME_EXECUTABLE, channel: process.env.FLEET_CHROME_EXECUTABLE ? undefined : 'chrome' });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    let sleeping = { ok: true, active: false, mode_label: '防休眠已关',
      lid_label: '合盖防休眠已关', power: { sleep_disabled: false },
      prefs: { keep_display: false, auto_off_low_power: false, battery_floor_pct: 20 }, history: [] };
    let releasePing;
    let analyticsGate;
    let providerGate;
    let sleepReads = 0;
    const commands = [];
    const errors = [];
    const skills = Array.from({ length: 27 }, (_, index) => ({
      name: index === 0 ? 'test-research' : 'catalogue-' + index,
      description: index === 0 ? '可搜索的示例技能' : '',
      sources: [index === 0 ? 'codex' : 'dsh'],
    }));
    await context.addInitScript(() => {
      const interval = window.setInterval;
      window.setInterval = (fn, ms, ...args) => {
        if (ms === 15000) {
          window.runBackgroundRefresh = () => { fn(); fn(); };
          return -1;
        }
        return interval(fn, ms, ...args);
      };
    });
    await context.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      const path = url.pathname;
      if (url.origin !== origin) return route.abort();
      if (req.method() === 'POST') {
        commands.push(path);
        if (path === '/api/actions/network-ping') {
          await new Promise(resolve => { releasePing = resolve; });
          return route.fulfill({ status: 503, json: { ok: false, error: 'fixture_denied' } });
        }
        if (path === '/api/sleepless/prefs') {
          sleeping = { ...sleeping, prefs: { ...sleeping.prefs, ...req.postDataJSON() } };
          return route.fulfill({ json: sleeping });
        }
        if (path === '/api/magpie/switch-provider' && providerGate) await providerGate;
        return route.fulfill({ status: 409, json: { ok: false, error: 'fixture_denied' } });
      }
      if (path === '/api/stream') return route.fulfill({ status: 204 });
      if (path === '/api/sleepless') {
        sleepReads++;
        return route.fulfill({ json: sleeping });
      }
      if (path === '/api/magpie') return route.fulfill({ json: { ok: true, skills,
        skill_inventory: { host: 'book', installed: skills.length },
        providers: [{ app_type: 'codex', id: 'fixture', name: 'fixture', is_current: true }] } });
      if (path === '/api/magpie/state') return route.fulfill({ json: { ok: true, config: { profiles: [],
        routing_groups: [{ id: 'fixture-group', name: '示例路由组', members: ['fixture'], strategy: 'order' }] } } });
      if (path === '/api/magpie/analytics') {
        if (analyticsGate) await analyticsGate;
        const sample = { requests: 2, errors: 1, input_tokens: 7, output_tokens: 3 };
        return route.fulfill({ json: { ok: true, engine: 'magpie', series: [{ hour: 0, ...sample }],
          by_model: { fixture: sample }, by_provider: { fixture: sample } } });
      }
      if (path.startsWith('/api/')) return route.fulfill({ json: { ok: true } });
      return route.fulfill({ path: join(frontend, path === '/' ? 'index.html' : path === '/popover' ? 'popover.html' : path) });
    });

    const main = await context.newPage();
    const menu = await context.newPage();
    main.setDefaultTimeout(7000);
    menu.setDefaultTimeout(7000);
    await menu.setViewportSize({ width: 368, height: 620 });
    for (const page of [main, menu]) page.on('pageerror', error => errors.push(error.message));
    await main.goto(origin + '/?tab=fleet');
    await menu.goto(origin + '/popover');
    await main.locator('[data-fleet-sub="sleep"]').click();
    await menu.locator('[data-pop-tab="sleep"]').click();
    const display = main.locator('#sw-sleep-display');
    await display.waitFor();
    await menu.locator('#sl-disp-sw:enabled').waitFor();
    const firstSwitch = await display.elementHandle();
    const readsBefore = sleepReads;
    await main.evaluate(() => window.dispatchEvent(new CustomEvent('fleet-sleepless-changed', { detail: 'fixture-held' })));
    for (let i = 0; sleepReads === readsBefore && i < 20; i++) await wait(10);
    assert(sleepReads > readsBefore);
    await display.click();
    await main.locator('#sw-sleep-display[aria-pressed="true"]').waitFor();
    await menu.locator('#sl-disp-sw[aria-pressed="true"]').waitFor();
    assert.equal(await firstSwitch.evaluate(el => el.isConnected), true);
    await menu.locator('#sl-disp-sw').press('Space');
    await menu.locator('#sl-disp-sw[aria-pressed="false"]').waitFor();
    await main.locator('#sw-sleep-display[aria-pressed="false"]').waitFor();
    assert.equal(await firstSwitch.evaluate(el => el.isConnected), true);
    for (const [page, selector] of [[main, '#sw-sleep-display'], [menu, '#sl-disp-sw']]) {
      const { width, height } = await page.locator(selector).boundingBox();
      assert.deepEqual([width, height], [38, 22]);
    }

    await main.locator('[data-fleet-sub="network"]').click();
    const ping = main.locator('#btn-net-ping');
    await ping.click();
    await main.locator('#btn-net-ping[aria-busy="true"]').waitFor();
    await ping.evaluate(el => { el.click(); el.click(); });
    assert.equal(commands.filter(path => path === '/api/actions/network-ping').length, 1);
    releasePing();
    await main.getByText(/测速失败.*fixture_denied/).waitFor();
    assert.equal(await ping.getAttribute('aria-busy'), null);

    await main.goto(origin + '/?tab=gw-mcp');
    const add = main.locator('[data-dc-drawer="import"]');
    await add.scrollIntoViewIfNeeded();
    await main.waitForFunction(() => Boolean(window.runBackgroundRefresh));
    const held = await add.elementHandle();
    const rect = await add.boundingBox();
    await main.mouse.move(rect.x + rect.width / 2, rect.y + rect.height / 2);
    await main.mouse.down();
    await Promise.all([
      main.waitForResponse(res => res.url() === origin + '/api/overview'),
      main.evaluate(() => window.runBackgroundRefresh()),
    ]);
    await wait(120);
    assert.equal(await held.evaluate(el => el.isConnected), true);
    await main.mouse.up();
    await main.locator('#btn-dc-import').waitFor();
    await add.click();
    const search = main.locator('#inp-dc-search');
    await search.focus();
    await main.keyboard.type('fixture', { delay: 6 });
    assert.equal(await search.inputValue(), 'fixture');

    let releaseAnalytics;
    analyticsGate = new Promise(resolve => { releaseAnalytics = resolve; });
    try {
      await main.locator('#sidebar [data-tab="gw-providers"]').click();
      await main.locator('button[data-jump-tab="gw-usage"]').click();
      assert.equal(await main.locator('[data-hero-metric]').count(), 0);
      assert.equal(await main.getByRole('status').filter({ hasText: '正在读取用量数据' }).isVisible(), true);
    } finally {
      releaseAnalytics();
      analyticsGate = null;
    }
    await main.locator('[data-hero-metric="requests"].selected').waitFor();
    assert.equal(await main.locator('[data-hero-metric="cost"]').isDisabled(), true);
    assert.equal(await main.locator('[data-hero-metric="cache"]').isDisabled(), true);
    await main.locator('[data-hero-metric="tokens"]').click();
    await main.getByText('峰值 10', { exact: true }).waitFor();
    const heat = main.locator('[data-heat-idx="0"]');
    await heat.click();
    await main.locator('#usage-heat-detail').filter({ hasText: 'Token 10' }).waitFor();
    await main.locator('[data-usage-period="7d"]').click();
    await main.locator('[data-usage-period="7d"].active').waitFor();
    assert.equal(await main.locator('[data-heat-idx]').count(), 7);
    assert.equal(await main.locator('[data-heat-idx][aria-pressed="true"]').count(), 1);
    await main.locator('[data-usage-period="30d"]').click();
    await main.locator('[data-usage-period="30d"].active').waitFor();
    assert.equal(await main.locator('[data-heat-idx]').count(), 30);
    await main.locator('[data-usage-period="today"]').click();
    await main.locator('[data-usage-period="today"].active').waitFor();
    assert.equal(await main.locator('[data-heat-idx]').count(), 1);

    await main.locator('#sidebar [data-tab="gw-providers"]').click();
    await main.locator('[data-mp-pick="codex"]').click();
    const provider = main.locator('[data-pick-prov="fixture"]');
    const group = main.locator('[data-pick-group="fixture-group"]');
    let releaseProvider;
    providerGate = new Promise(resolve => { releaseProvider = resolve; });
    try {
      await provider.click();
      await main.getByRole('status').filter({ hasText: '正在切换' }).waitFor({ timeout: 1800 });
      assert.equal(await provider.isDisabled(), true);
      assert.equal(await group.isDisabled(), true);
      await group.evaluate(el => el.click());
      assert.equal(commands.filter(path => path === '/api/magpie/switch-provider').length, 1);
      assert.equal(commands.includes('/api/magpie/set-mode'), false);
    } finally {
      releaseProvider();
      providerGate = null;
    }
    await main.locator('[data-pick-prov="fixture"]:enabled').waitFor();
    await main.getByText(/fixture_denied/).last().waitFor();
    assert.equal(await group.isEnabled(), true);

    await main.keyboard.press('Escape');
    await main.locator('#mp-picker-modal').waitFor({ state: 'hidden' });
    await main.locator('#sidebar [data-tab="agents"]').click();
    await main.locator('[data-agents-sub="assistant"]').waitFor();
    assert.equal(await main.locator('#sidebar .ccs-nav-item.active').getAttribute('data-tab'), 'agents');
    await main.locator('.domain-subbar [data-jump-tab="gw-mcp"]').click();
    await main.locator('[data-dc-drawer="import"]').waitFor();
    assert.equal(await main.locator('.domain-subbar .active').getAttribute('data-jump-tab'), 'gw-mcp');
    await main.locator('button[data-jump-tab="gw-skills"]').click();
    const skillResults = main.locator('.skill-library-item');
    await skillResults.nth(23).waitFor();
    assert.equal(await skillResults.count(), 24);
    await main.getByRole('button', { name: '下一页', exact: true }).click();
    assert.equal(await skillResults.count(), 3);
    await main.setViewportSize({ width: 390, height: 844 });
    const mobileTasks = main.locator('.mobile-nav [data-tab="agents"]');
    await mobileTasks.click();
    assert.equal(await main.locator('.mobile-nav .active').count(), 1);
    assert.equal(await main.locator('.mobile-nav [data-tab="agents"].active').count(), 1);
    const mobileSkillsSub = main.locator('.domain-subbar [data-jump-tab="gw-skills"]');
    await mobileSkillsSub.click();
    assert.equal(await main.locator('.mobile-nav .active').count(), 1);
    assert.equal(await main.locator('.mobile-nav [data-tab="agents"].active').count(), 1);
    await main.locator('#sel-skill-source').selectOption('codex');
    await main.locator('#inp-skill-search').fill('示例');
    await main.getByRole('heading', { name: 'test-research' }).waitFor();
    assert.equal(await skillResults.count(), 1);
    await main.locator('#inp-skill-search').fill('no-such-skill');
    await main.getByText('没有匹配技能，换个关键词或目录试试。').waitFor();
    assert.equal(await main.evaluate(() => document.documentElement.scrollWidth), 390);

    const cold = await context.newPage();
    cold.setDefaultTimeout(7000);
    cold.on('pageerror', error => errors.push(error.message));
    let releaseOverview;
    const staleOverview = new Promise(resolve => { releaseOverview = resolve; });
    await cold.route('**/api/overview', async route => {
      await staleOverview;
      await route.fulfill({ status: 503, json: { ok: false } });
    });
    try {
      await cold.goto(origin + '/');
      await cold.locator('#sidebar [data-tab="fleet"]').click();
      await cold.locator('[data-fleet-sub="sleep"]').click();
      await cold.locator('#sw-sleep-display').waitFor();
      await Promise.all([cold.waitForResponse(res => res.url() === origin + '/api/overview'), releaseOverview()]);
      await cold.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
      assert.equal(await cold.locator('#sw-sleep-display').isVisible(), true);
      assert.equal(await cold.getByText('连接总控台后端失败', { exact: false }).count(), 0);
    } finally {
      releaseOverview();
      await cold.close();
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});
