const assert = require('node:assert/strict');
const test = require('node:test');

const {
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
} = require('./route_baseline.cjs');

test('VALID_TABS keeps all 22 canonical routes and excludes removed stock/DSH entries', () => {
  const harness = createAppRouteHarness();
  const actualTabs = [...harness.app.VALID_TABS];
  assert.equal(VALID_ROUTE_IDS.length, 22);
  assert.deepEqual(new Set(actualTabs), VALID_ROUTE_SET);
  assert.equal(actualTabs.length, VALID_ROUTE_IDS.length);
  for (const removed of [...REMOVED_ROUTES, 'gateway']) {
    assert.equal(harness.app.VALID_TABS.has(removed), false, `${removed} must not be in VALID_TABS`);
  }
});

test('all 22 routes initialize via query, hash and stored preference and render without throwing', () => {
  for (const route of VALID_ROUTES) {
    const redirect = SWITCH_REDIRECTS[route.id];
    const expectedTab = redirect ? redirect.tab : route.id;
    const fromQuery = createAppRouteHarness({ url: `https://cockpit.invalid/?tab=${route.id}`, liveRender: true });
    fromQuery.app.initGlobalChrome();
    assert.equal(fromQuery.state.tab, expectedTab, `?tab=${route.id}`);
    if (redirect) {
      assert.equal(fromQuery.state[redirect.stateKey], redirect.stateValue, `?tab=${route.id} subview`);
    }
    fromQuery.app.renderCurrentTab();
    assert.ok(fromQuery.nodes.get('#main-content').innerHTML.trim().length > 0, `render ${route.id}`);

    const fromHash = createAppRouteHarness({ url: `https://cockpit.invalid/#${route.id}` });
    fromHash.app.initGlobalChrome();
    assert.equal(fromHash.state.tab, expectedTab, `#${route.id}`);
    if (redirect) {
      assert.equal(fromHash.state[redirect.stateKey], redirect.stateValue, `#${route.id} subview`);
    }

    const fromStorage = createAppRouteHarness({ storedTab: route.id });
    fromStorage.app.initGlobalChrome();
    assert.equal(fromStorage.state.tab, expectedTab, `fc_tab_v7=${route.id}`);
    if (redirect) {
      assert.equal(fromStorage.state[redirect.stateKey], redirect.stateValue, `fc_tab_v7=${route.id} subview`);
    }
  }

  const queryWins = createAppRouteHarness({
    url: 'https://cockpit.invalid/?tab=projects#fleet',
    storedTab: 'agents',
  });
  queryWins.app.initGlobalChrome();
  assert.equal(queryWins.state.tab, 'projects');

  const hashWins = createAppRouteHarness({
    url: 'https://cockpit.invalid/#cleanup',
    storedTab: 'agents',
  });
  hashWins.app.initGlobalChrome();
  assert.equal(hashWins.state.tab, 'cleanup');
});

test('switchTab and hashchange resolve all 22 routes, redirects and query parameters', async () => {
  const harness = createAppRouteHarness({
    url: 'https://cockpit.invalid/?tab=gw-benchmarks&view=routing&day=2026-12-01&app=gemini&harness=1',
  });
  harness.app.initGlobalChrome();
  assert.equal(harness.state.tab, 'gw-benchmarks');
  assert.equal(harness.state.benchmarkView, 'routing');
  assert.equal(harness.state.benchmarkDay, '2026-12-01');
  assert.equal(harness.state.gatewayAppFilter, 'gemini');
  assert.equal(harness.documentAttrs.get('data-harness-embed'), '1');

  for (const route of VALID_ROUTES) {
    await harness.app.switchTab(route.id);
    const redirect = SWITCH_REDIRECTS[route.id];
    const expectedTab = redirect ? redirect.tab : route.id;
    assert.equal(harness.state.tab, expectedTab, `switchTab(${route.id})`);
    assert.equal(harness.storage.get('fc_tab_v7'), expectedTab);
    if (redirect) {
      assert.equal(harness.state[redirect.stateKey], redirect.stateValue);
    }
    const latestUrl = new URL(harness.location.href);
    assert.equal(latestUrl.searchParams.get('tab'), expectedTab);
    if (expectedTab === 'gw-benchmarks') {
      assert.equal(latestUrl.searchParams.get('view'), harness.state.benchmarkView);
    } else {
      assert.equal(latestUrl.searchParams.has('view'), false);
      assert.equal(latestUrl.searchParams.has('day'), false);
    }
  }

  for (const route of VALID_ROUTES) {
    harness.location.hash = '#' + route.id;
    harness.dispatchWindowEvent('hashchange');
    const redirect = SWITCH_REDIRECTS[route.id];
    const expectedTab = redirect ? redirect.tab : route.id;
    assert.equal(harness.state.tab, expectedTab, `hashchange #${route.id}`);
    if (redirect) {
      assert.equal(harness.state[redirect.stateKey], redirect.stateValue);
    }
  }
});

test('legacy gateway preference normalizes while removed stock/DSH and unknown routes are rejected', async () => {
  for (const [legacyTab, targetTab] of Object.entries(LEGACY_PREFERENCE_ALIASES)) {
    const harness = createAppRouteHarness({ storedTab: legacyTab });
    harness.app.initGlobalChrome();
    assert.equal(harness.state.tab, targetTab, `fc_tab_v7=${legacyTab} -> ${targetTab}`);
  }

  for (const invalid of [...REMOVED_ROUTES, 'nonexistent-route']) {
    const fromStorage = createAppRouteHarness({ storedTab: invalid });
    fromStorage.app.initGlobalChrome();
    assert.equal(fromStorage.state.tab, 'overview', `stored ${invalid} falls back to overview`);

    const fromQuery = createAppRouteHarness({ url: `https://cockpit.invalid/?tab=${invalid}` });
    fromQuery.app.initGlobalChrome();
    assert.equal(fromQuery.state.tab, 'overview', `?tab=${invalid} stays on overview`);

    const fromHash = createAppRouteHarness({ url: `https://cockpit.invalid/#${invalid}` });
    fromHash.app.initGlobalChrome();
    assert.equal(fromHash.state.tab, 'overview', `#${invalid} stays on overview`);

    const active = createAppRouteHarness({ url: 'https://cockpit.invalid/?tab=fleet' });
    active.app.initGlobalChrome();
    active.storageWrites.length = 0;
    await active.app.switchTab(invalid);
    assert.equal(active.state.tab, 'fleet', `switchTab(${invalid}) ignored`);
    assert.deepEqual(active.storageWrites, []);

    active.location.hash = '#' + invalid;
    active.dispatchWindowEvent('hashchange');
    assert.equal(active.state.tab, 'fleet', `hashchange #${invalid} ignored`);
    assert.deepEqual(active.storageWrites, []);
  }
});

test('navigation surfaces (sidebar, mobile, popover, Swift menu and Cmd+K) only target valid routes without stock/DSH', () => {
  const { indexHtml, popoverHtml, swiftApp } = readSources();

  const sidebarTabs = extractHtmlNavTabs(indexHtml, 'ccs-nav-item');
  assert.ok(sidebarTabs.length >= 6, 'sidebar must expose primary domain entries');
  for (const item of sidebarTabs) {
    assert.ok(VALID_ROUTE_SET.has(item.tab), `sidebar tab ${item.tab} must be valid`);
    assert.equal(REMOVED_ROUTES.includes(item.tab), false);
    assert.doesNotMatch(item.label, /股票|DSH/i);
  }

  const mobileTabs = extractHtmlNavTabs(indexHtml, 'mnav-item');
  assert.equal(mobileTabs.length, 4, 'mobile navigation exposes 4 direct tabs plus the More entry');
  assert.match(indexHtml, /id="btn-mobile-more"/, 'mobile navigation must expose More button');
  assert.match(indexHtml, /data-more-tab="cleanup"/, 'mobile More sheet must link directly to cleanup');
  for (const item of mobileTabs) {
    assert.ok(VALID_ROUTE_SET.has(item.tab), `mobile tab ${item.tab} must be valid`);
    assert.equal(REMOVED_ROUTES.includes(item.tab), false);
    assert.doesNotMatch(item.label, /股票|DSH/i);
  }

  const popoverTabs = extractPopoverNavTabs(popoverHtml);
  assert.ok(popoverTabs.includes('gw-verification'), 'menu bar opens verification page');
  assert.ok(popoverTabs.length > 0, 'popover must expose quick navigation targets');
  for (const tab of popoverTabs) {
    assert.ok(VALID_ROUTE_SET.has(tab), `popover nav('${tab}') must be valid`);
    assert.equal(REMOVED_ROUTES.includes(tab), false);
  }
  assert.doesNotMatch(popoverHtml, /\bid="p-stock"\b/, 'removed p-stock widget must stay absent');

  const swiftTabs = extractSwiftMenuTabs(swiftApp);
  assert.ok(swiftTabs.length > 0, 'Swift menu must expose native route shortcuts');
  for (const tab of swiftTabs) {
    assert.ok(VALID_ROUTE_SET.has(tab), `Swift openMainWindow(tab: "${tab}") must be valid`);
    assert.equal(REMOVED_ROUTES.includes(tab), false);
  }

  const harness = createAppRouteHarness();
  harness.app.initGlobalChrome();
  harness.app.openCmdK();
  const pageCommands = harness.getCmdkButtons().filter((btn) => btn.sub === '页面');
  assert.ok(pageCommands.length >= 18, 'Cmd+K must expose page navigation items');
  const reachedTabs = new Set();
  for (const button of pageCommands) {
    assert.doesNotMatch(button.title, /股票|DSH/i, `removed subsystem must not appear in Cmd+K: ${button.title}`);
    button.onclick();
    assert.ok(VALID_ROUTE_SET.has(harness.state.tab), `Cmd+K target ${harness.state.tab} must be valid`);
    reachedTabs.add(harness.state.tab);
  }
  assert.ok(reachedTabs.has('cleanup'), 'Cmd+K must reach cleanup');
  assert.ok(reachedTabs.has('gw-usage'), 'Cmd+K must reach gw-usage');
  assert.ok(reachedTabs.has('gw-benchmarks'), 'Cmd+K must reach gw-benchmarks');
});

test('command palette and route picker keep exact accessible names, keyboard open/Esc and focus rules', () => {
  const { indexHtml } = readSources();
  assert.equal(extractAriaLabelById(indexHtml, 'btn-cmdk'), ACCESSIBLE_NAMES.cmdkButton);
  assert.equal(extractDialogAriaLabel(indexHtml, 'cmdk-modal'), ACCESSIBLE_NAMES.cmdkDialog);
  assert.equal(extractAriaLabelById(indexHtml, 'cmdk-input'), ACCESSIBLE_NAMES.cmdkInput);
  assert.notEqual(extractAriaLabelById(indexHtml, 'cmdk-input'), ACCESSIBLE_NAMES.removedStockCmdkInput);
  assert.doesNotMatch(extractAriaLabelById(indexHtml, 'cmdk-input') || '', /股票/);
  assert.equal(extractDialogAriaLabel(indexHtml, 'mp-picker-modal'), ACCESSIBLE_NAMES.pickerDialog);
  assert.equal(extractAriaLabelById(indexHtml, 'mp-picker-input'), ACCESSIBLE_NAMES.pickerInput);

  const harness = createAppRouteHarness();
  harness.app.initGlobalChrome();
  const cmdModal = harness.nodes.get('#cmdk-modal');
  const cmdInput = harness.nodes.get('#cmdk-input');
  const pickerModal = harness.nodes.get('#mp-picker-modal');
  const pickerInput = harness.nodes.get('#mp-picker-input');

  assert.equal(cmdModal.classList.contains('hidden'), true);
  assert.equal(pickerModal.classList.contains('hidden'), true);

  const btnCmdk = harness.nodes.get('#btn-cmdk');
  btnCmdk.focus();
  btnCmdk.onclick();
  assert.equal(cmdModal.classList.contains('hidden'), false);
  assert.equal(harness.getActiveElement(), cmdInput);
  harness.dispatchWindowEvent('keydown', { key: 'Escape' });
  assert.equal(cmdModal.classList.contains('hidden'), true);
  assert.equal(harness.getActiveElement(), btnCmdk, 'Escape restores focus to Cmd+K trigger');

  cmdInput.value = 'stale-query';
  cmdInput.blur();
  btnCmdk.focus();
  let prevented = false;
  harness.dispatchWindowEvent('keydown', {
    metaKey: true,
    key: 'k',
    preventDefault() {
      prevented = true;
    },
  });
  assert.equal(prevented, true);
  assert.equal(cmdModal.classList.contains('hidden'), false);
  assert.equal(cmdInput.value, '');
  assert.equal(harness.getActiveElement(), cmdInput);
  harness.dispatchWindowEvent('keydown', { key: 'Escape' });
  assert.equal(cmdModal.classList.contains('hidden'), true);
  assert.equal(harness.getActiveElement(), btnCmdk, 'Escape restores focus after Meta+K');

  const btnTheme = harness.nodes.get('#btn-theme');
  btnTheme.focus();
  harness.app.openMagpiePicker('codex');
  harness.flushTimers();
  assert.equal(pickerModal.classList.contains('hidden'), false);
  assert.equal(harness.getActiveElement(), pickerInput);
  harness.dispatchWindowEvent('keydown', { key: 'Escape' });
  assert.equal(pickerModal.classList.contains('hidden'), true);
  assert.equal(harness.getActiveElement(), btnTheme, 'Escape restores focus after picker close');
});

test('mobile bottom nav highlights strictly one item across all 22 routes including gw-skills and gw-mcp', async () => {
  const harness = createAppRouteHarness({ liveRender: true });
  harness.state.agents = { ok: true };
  const mnavItems = harness.mnavButtons;
  assert.equal(mnavItems.length, 5);

  const expectedActiveByTab = {
    overview: 'hub', 'data-hub': 'hub', workbenches: 'hub',
    fleet: 'fleet',
    agents: 'agents', automations: 'agents', 'gw-mcp': 'agents', 'gw-skills': 'agents',
    'gw-providers': 'gateway', 'gw-suppliers': 'gateway', 'gw-verification': 'gateway', 'gw-logs': 'gateway', 'gw-usage': 'gateway',
    'gw-benchmarks': 'gateway', 'gw-pricing': 'gateway', monitor: 'gateway',
    'billing-ledger': 'more', 'login-hub': 'more', bitwarden: 'more', otp: 'more',
    projects: 'more', cleanup: 'more',
  };

  for (const route of VALID_ROUTE_IDS) {
    await harness.app.switchTab(route);
    const active = mnavItems.filter((n) => n.classList.contains('active'));
    assert.equal(active.length, 1, `route ${route} must highlight strictly 1 mobile nav item`);
    const expected = expectedActiveByTab[route];
    if (expected === 'more') {
      assert.equal(active[0].id, 'btn-mobile-more', `route ${route} highlights 更多`);
    } else {
      assert.equal(active[0].dataset.domain, expected, `route ${route} highlights domain ${expected}`);
    }
  }
  // Confirm agents page renders the inline subnav entry to gw-skills for mobile navigation.
  await harness.app.switchTab('agents');
  assert.match(harness.nodes.get('#main-content').innerHTML, /class="domain-subbar inline-subbar"[\s\S]*data-jump-tab="gw-skills"/);
});
