const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../frontend/popover.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const response = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

// Run the menu's own startup, polling callback, renderers and event handlers with in-memory responses.
async function menu(current = 'old') {
  const elements = new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(([, id]) =>
    [id, { classList: { toggle() {} }, setAttribute() {}, textContent: '' }]));
  elements.delete('pf-mini-canvas');
  const select = { dataset: { swApp: 'codex' } };
  const profile = { dataset: { apProf: 'new-profile' } };
  const profiles = elements.get('p-profiles');
  const ui = { select, profile, profiles, posts: [], reads: [], current, active: 'old-profile',
    overview: () => response({ ok: true }), metrics: () => ['p-alerts', 'p-cost'].map(id => elements.get(id).textContent),
    hasElement: id => elements.has(id),
    sleepSwitch: elements.get('sl-main-sw'), lidSwitch: elements.get('sl-lid-sw'), notifications: [], nativeNotifications: [],
    sleepMessage: () => elements.get('sl-result').textContent,
    sleepFloor: elements.get('sl-floor'), lowPowerSwitch: elements.get('sl-lowpwr-sw'),
    sleepState: () => response({ ok: true, active: false, prefs: {}, power: { sleep_disabled: false }, mode_label: '合盖防休眠已关' }),
    sleepLabel: () => elements.get('sl-status-txt').textContent };
  const ccs = () => ({ ok: true, providers: ['new', 'old'].map(id => ({ app_type: 'codex', id, name: id, is_current: id === ui.current })) });
  ui.readProviders = () => response(ccs());
  Object.defineProperty(elements.get('p-provs'), 'innerHTML', { set(markup) {
    const options = [...markup.matchAll(/<option\b([^>]*)>/g)];
    const option = options.find(([, attrs]) => /\bselected\b/.test(attrs)) || options[0];
    select.value = option?.[1].match(/value="([^"]*)"/)?.[1] || '';
  } });
  const context = {
    window: {
      addEventListener(_type, listener) { ui.nativeSleepChanged = listener; },
      webkit: { messageHandlers: { cockpit: { postMessage(message) { ui.nativeNotifications.push(message); } } } },
    },
    document: {
      getElementById: id => elements.get(id) || null,
      querySelectorAll: s => [s.includes('[data-sw-app]') && select, s.includes('[data-ap-prof]') && profile].filter(Boolean),
    },
    setInterval(fn) { ui.poll = fn; return 1; },
    clearInterval() {},
    BroadcastChannel: class {
      addEventListener(_type, listener) { ui.sleepChanged = listener; }
      postMessage(message) { ui.notifications.push(message); }
    },
    fetch: async (url, options) => {
      if (options?.method === 'POST') {
        ui.posts.push([url, JSON.parse(options.body)]);
        return ui.post();
      }
      ui.reads.push(url);
      if (url === '/api/menubar-summary') return ui.overview();
      if (url === '/api/sleepless') return ui.sleepState();
      if (url === '/api/magpie') return ui.readProviders();
      assert.equal(url, '/api/magpie/state');
      return response({ ok: true, config: { active_profile: ui.active,
        profiles: ['old-profile', 'new-profile'].map(id => ({ id, name: id })) } });
    },
  };
  vm.runInNewContext(script, context);
  ui.setPopoverVisible = context.window.setPopoverVisible;
  await new Promise(resolve => setImmediate(resolve));
  ui.reads.length = 0;
  ui.status = () => {
    const result = elements.get('p-route-result');
    return result && !result.hidden ? result.textContent : '';
  };
  return ui;
}

test('the menu reads current sleep controls even when overview is stalled', async () => {
  const ui = await menu();
  const enabled = { ok: true, active: true, prefs: {}, power: { sleep_disabled: true }, mode_label: '合盖防休眠已开' };
  ui.sleepState = () => response(enabled);
  let finishOverview;
  ui.overview = () => new Promise(resolve => { finishOverview = resolve; });
  const poll = ui.poll();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(ui.sleepSwitch.disabled, false);
  assert.equal(ui.sleepLabel(), enabled.mode_label);
  finishOverview(response({ ok: true, sleepless: { active: false, mode_label: '旧总览' } }));
  await poll;
  assert.equal(ui.sleepLabel(), enabled.mode_label);
  ui.sleepState = () => response({ ...enabled, active: false, power: { sleep_disabled: false }, mode_label: '主窗口已关闭' });
  await ui.sleepChanged({ data: 'changed' });
  assert.equal(ui.sleepLabel(), '主窗口已关闭');
  ui.post = () => response({ ok: true, status: enabled });
  await ui.sleepSwitch.onclick();
  assert.equal(ui.sleepLabel(), enabled.mode_label);
  assert.equal(ui.notifications.length, 1);
  assert.equal(ui.notifications[0].type, 'fleet-sleepless-changed');
  assert.equal(ui.nativeNotifications[0].action, ui.notifications[0].type);
  assert.equal(ui.nativeNotifications[0].id, ui.notifications[0].id);
  ui.reads.length = 0;
  const update = { type: 'fleet-sleepless-changed', id: 'fixture-external' };
  await ui.nativeSleepChanged({ detail: update.id });
  await ui.sleepChanged({ data: update });
  assert.deepEqual(ui.reads, ['/api/sleepless']);
});

test('the lid switch starts a session from idle, shows progress and waits for the system readback', async () => {
  const ui = await menu();
  let finish;
  ui.post = () => new Promise(resolve => { finish = resolve; });
  const pending = ui.lidSwitch.onclick();
  assert.equal(ui.lidSwitch.disabled, true);
  assert.equal(ui.sleepMessage(), '正在执行…');
  await ui.lidSwitch.onclick();
  assert.deepEqual(ui.posts, [['/api/sleepless/enable', { duration_minutes: 120, prevent_lid_sleep: true, source: 'menubar' }]]);
  finish(response({ ok: true, status: { active: true, prefs: { prevent_lid_sleep: true },
    power: { sleep_disabled: false }, mode_label: '系统防休眠 · 合盖防休眠已关' } }));
  await pending;
  assert.match(ui.sleepMessage(), /尚未确认/);
  assert.equal(ui.lidSwitch.disabled, false);
  ui.post = () => response({ ok: true, active: true, lid_pmset_applied: true, prefs: { prevent_lid_sleep: true },
    power: { sleep_disabled: true }, mode_label: '合盖防休眠已开' });
  await ui.lidSwitch.onclick();
  assert.deepEqual(ui.posts[1], ['/api/sleepless/prefs', { prevent_lid_sleep: true }]);
  assert.equal(ui.sleepLabel(), '合盖防休眠已开');
});

test('the menu reads and updates the same battery settings as the main window', async () => {
  const ui = await menu();
  const next = { ok: true, active: true, power: { sleep_disabled: false },
    prefs: { battery_floor_pct: 25, auto_off_low_power: false } };
  ui.sleepState = () => response(next);
  await ui.nativeSleepChanged({ detail: 'battery-settings' });
  assert.equal(ui.sleepFloor.value, '25');
  assert.equal(ui.sleepFloor.disabled, false);
  assert.equal(ui.lowPowerSwitch.disabled, false);
  ui.post = () => response({ ...next, prefs: { battery_floor_pct: 30, auto_off_low_power: false } });
  await ui.sleepFloor.onchange({ target: { value: '30' } });
  ui.post = () => response({ ...next, prefs: { battery_floor_pct: 30, auto_off_low_power: true } });
  await ui.lowPowerSwitch.onclick();
  assert.deepEqual(ui.posts, [
    ['/api/sleepless/prefs', { battery_floor_pct: 30 }],
    ['/api/sleepless/prefs', { auto_off_low_power: true }],
  ]);
});

test('supplier refusals, bad HTTP, missing receipts and lost connections restore the confirmed selection', async () => {
  for (const [post, detail] of [
    [() => response({ ok: false, reason: 'provider_not_found' }), /provider_not_found/],
    [() => response({ ok: true }, 503), /HTTP 503/],
    [() => response({ ok: false, message: 'fixture refusal' }, 409), /HTTP 409.*fixture refusal/],
    [() => response({ ok: 'true' }), /回执/],
    [() => ({ ...response(null), json: async () => { throw SyntaxError(); } }), /回执/],
    [() => { throw Error('fixture offline'); }, /连接|网络|回执/],
  ]) {
    const ui = await menu();
    ui.post = post;
    ui.select.value = 'new';
    await ui.select.onchange();
    assert.deepEqual(ui.posts, [['/api/magpie/switch-provider', { app_type: 'codex', provider_id: 'new' }]]);
    assert.equal(ui.select.value, 'old');
    assert.match(ui.status(), detail);
    assert.doesNotMatch(ui.status(), /已切换/);
    assert.equal(ui.select.disabled, false);
  }
});

test('a successful switch establishes the next rollback value even if the subsequent read fails', async () => {
  const ui = await menu(null);
  assert.equal(ui.select.value, '');
  ui.post = () => response({ ok: true, provider_id: 'new' });
  ui.readProviders = () => response({ ok: false }, 503);
  ui.select.value = 'new';
  await ui.select.onchange();
  assert.match(ui.status(), /已切换.*刷新/);
  ui.post = () => response({ ok: false, reason: 'fixture_denied' });
  ui.select.value = 'old';
  await ui.select.onchange();
  assert.equal(ui.select.value, 'new');
  assert.match(ui.status(), /fixture_denied/);
});

test('profiles distinguish complete, partial and zero completed bindings and show actual refreshed state', async () => {
  const failed = [{ app_type: 'claude', step: 'mode' }, { app_type: 'dsh', step: 'provider' }];
  for (const [body, status, message, reread] of [
    [{ ok: true, applied: ['codex'], failed: [] }, 200, /方案已应用.*1 项/, true],
    [{ ok: false, applied: ['codex'], failed, reason: 'binding_failed' }, 200, /部分.*1 项.*2 项.*binding_failed/, true],
    [{ ok: false, applied: [], failed, reason: 'binding_failed' }, 200, /失败.*0 项.*2 项/, true],
    [{ ok: false, reason: 'profile_not_found' }, 200, /失败.*profile_not_found/, false],
    [{ ok: true, applied: ['codex'] }, 502, /HTTP 502/, false],
  ]) {
    const ui = await menu();
    ui.post = () => {
      if (reread) ui.current = 'new';
      if (body.ok && status === 200) ui.active = 'new-profile';
      return response(body, status);
    };
    await ui.profile.onclick();
    assert.deepEqual(ui.posts, [['/api/magpie/profile/apply', { id: 'new-profile' }]]);
    assert.match(ui.status(), message);
    if (!body.ok || status !== 200) assert.doesNotMatch(ui.status(), /方案已应用/);
    if (!body.applied?.length || status !== 200) assert.doesNotMatch(ui.status(), /部分生效/);
    assert.equal(ui.reads.includes('/api/magpie'), reread);
    assert.equal(ui.reads.includes('/api/magpie/state'), reread);
    assert.equal(ui.select.value, reread ? 'new' : 'old');
    assert.ok(ui.profiles.innerHTML.includes('prof-btn active" data-ap-prof="' + ui.active + '"'));
  }
});

test('a stale poll and a second click cannot overwrite an in-flight switch', async () => {
  const ui = await menu();
  const readProviders = ui.readProviders;
  const old = readProviders();
  let finishRead, finishPost;
  ui.readProviders = () => new Promise(resolve => { finishRead = resolve; });
  const poll = ui.poll();
  ui.readProviders = readProviders;
  ui.post = () => new Promise(resolve => { finishPost = resolve; });
  ui.select.value = 'new';
  const action = ui.select.onchange();
  assert.equal(ui.select.disabled, true);
  assert.equal(ui.profile.disabled, true);
  await ui.profile.onclick();
  assert.equal(ui.posts.length, 1);
  ui.current = 'new';
  finishPost(response({ ok: true, provider_id: 'new' }));
  await action;
  finishRead(old);
  await poll;
  assert.equal(ui.select.value, 'new');
  assert.match(ui.status(), /已切换/);
  assert.equal(ui.profile.disabled, false);

  // Overlapping background polls share one read; a later read can still update the state.
  const pending = [];
  ui.readProviders = () => new Promise(resolve => pending.push(resolve));
  const first = ui.poll();
  const second = ui.poll();
  assert.equal(pending.length, 1);
  pending[0](old);
  await first;
  await second;
  assert.equal(ui.select.value, 'old');
  const third = ui.poll();
  pending[1](readProviders());
  await third;
  assert.equal(ui.select.value, 'new');
});

test('alerts and cost distinguish unavailable samples, observed zeros and read failures', async () => {
  const ui = await menu();
  assert.equal(ui.hasElement('p-stock'), false);
  assert.deepEqual(ui.metrics(), ['—', '—']);
  for (const [alerts, cost, expected] of [
    [null, null, ['—', '—']],
    [undefined, undefined, ['—', '—']],
    [-1, Number.NaN, ['—', '—']],
    [0, 0, ['正常', '$0.00']],
    [17, 1.25, ['17 项', '$1.25']],
  ]) {
    ui.overview = () => response({ ok: true, alerts_count: alerts, observed_cost_usd: cost });
    await ui.poll();
    assert.deepEqual(ui.metrics(), expected);
  }
  ui.overview = () => response({ ok: false, alerts_count: 5, observed_cost_usd: 9.99 }, 503);
  await ui.poll();
  assert.deepEqual(ui.metrics(), ['—', '—']);
  ui.overview = () => { throw Error('fixture offline'); };
  await ui.poll();
  assert.deepEqual(ui.metrics(), ['—', '—']);
  assert.deepEqual(ui.posts, []);
});

test('popover pauses periodic detail reads while hidden and refreshes immediately when shown', async () => {
  const ui = await menu();
  assert.equal(typeof ui.setPopoverVisible, 'function');

  ui.reads.length = 0;
  ui.setPopoverVisible(false);
  await ui.poll();
  assert.deepEqual(ui.reads, [], 'hidden popover must not issue background detail reads');

  await ui.setPopoverVisible(true);
  assert.ok(ui.reads.includes('/api/menubar-summary'), 'showing popover triggers immediate summary refresh');
  assert.ok(ui.reads.includes('/api/sleepless'), 'showing popover triggers immediate sleepless refresh');
});

test('B2R2: hidden popover ignores fleet-sleepless-changed & wake, dedupes show refresh, honors [hidden], and isolates OTP code', async () => {
  assert.match(html, /\[hidden\]\s*\{\s*display:\s*none\s*!important;\s*\}/);

  // Run isolated menu instance with timer capture & /api/otp/status mock.
  const elements = new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(([, id]) =>
    [id, { classList: { toggle() {} }, setAttribute() {}, textContent: '', innerHTML: '', style: {}, hidden: false, disabled: false }]));
  elements.delete('pf-mini-canvas');
  const reads = [];
  const posts = [];
  const timeouts = [];
  const select = { dataset: { swApp: 'codex' } };
  const profile = { dataset: { apProf: 'new-profile' } };
  let nativeSleepChanged = null;
  let channelSleepChanged = null;
  let holdOtpStatus = null;
  const context = {
    window: {
      __FLEET_POPOVER_INITIAL_HIDDEN__: true,
      addEventListener(_type, listener) { nativeSleepChanged = listener; },
      webkit: { messageHandlers: { cockpit: { postMessage() {} } } },
    },
    document: {
      hidden: false,
      getElementById: id => elements.get(id) || null,
      querySelectorAll: s => [s.includes('[data-sw-app]') && select, s.includes('[data-ap-prof]') && profile].filter(Boolean),
      addEventListener() {},
    },
    AbortController: globalThis.AbortController,
    setInterval() { return 1; },
    clearInterval() {},
    setTimeout(fn, ms) { const rec = { fn, ms, cleared: false }; timeouts.push(rec); return rec; },
    clearTimeout(rec) { if (rec) rec.cleared = true; },
    BroadcastChannel: class {
      addEventListener(_type, listener) { channelSleepChanged = listener; }
      postMessage() {}
    },
    fetch: async (url, options) => {
      if (options?.method === 'POST') {
        posts.push([url, JSON.parse(options.body)]);
        return response({ ok: true });
      }
      reads.push(url);
      if (url === '/api/menubar-summary') {
        return response({
          ok: true,
          alerts_count: 0,
          otp: {
            enabled: true,
            running: true,
            captured_today: 2,
            has_latest: true,
          },
        });
      }
      if (url === '/api/otp/status') {
        if (holdOtpStatus) await holdOtpStatus();
        return response({ ok: true, latest: { id: 'otp-1', code: '849201', brand: 'GitHub', source_label: '短信' } });
      }
      if (url === '/api/sleepless') return response({ ok: true, active: false, prefs: {}, power: { sleep_disabled: false } });
      if (url === '/api/magpie') return response({ ok: true, providers: [] });
      return response({ ok: true, config: { active_profile: '', profiles: [] } });
    },
  };
  vm.runInNewContext(script, context);
  await new Promise(resolve => setImmediate(resolve));

  // 1. Pre-warmed hidden popover issues zero reads at startup, on sleepless events, or on wake.
  assert.deepEqual(reads, []);
  await nativeSleepChanged({ detail: 'hidden-evt-1' });
  await channelSleepChanged({ data: { type: 'fleet-sleepless-changed', id: 'hidden-evt-1' } });
  await channelSleepChanged({ data: 'changed' });
  await context.window.handlePopoverWake();
  assert.deepEqual(reads, [], 'hidden popover must stop all reads including sleepless events and wake');

  // 2. Showing popover triggers ONE refresh; redundant setPopoverVisible(true) does not duplicate reads.
  await context.window.setPopoverVisible(true);
  const afterShow = reads.slice();
  assert.equal(afterShow.filter(u => u === '/api/menubar-summary').length, 1);
  assert.equal(afterShow.filter(u => u === '/api/sleepless').length, 1);
  assert.equal(afterShow.includes('/api/otp/status'), false, 'summary must not auto-read OTP secret endpoint');
  assert.equal(elements.get('p-alert-strip').hidden, true);
  assert.doesNotMatch(elements.get('p-otp-code').textContent, /849201/);

  await context.window.setPopoverVisible(true);
  assert.equal(reads.length, afterShow.length, 'duplicate visible call must not duplicate refresh');

  // 3. Explicit user click on Reveal reads /api/otp/status; Copy uses it without plaintext feedback; Hide destroys it.
  await elements.get('p-otp-reveal').onclick();
  assert.ok(reads.includes('/api/otp/status'));
  assert.equal(elements.get('p-otp-code').textContent, '849201');
  assert.match(elements.get('p-otp-meta').textContent, /GitHub/);

  await elements.get('p-otp-copy').onclick();
  assert.deepEqual(posts, [['/api/otp/copy', { code: '849201', paste: false }]]);
  assert.doesNotMatch(elements.get('p-menu-result').textContent, /849201/);

  // Hiding popover destroys both the revealed OTP code and record-level metadata immediately.
  context.window.setPopoverVisible(false);
  assert.doesNotMatch(elements.get('p-otp-code').textContent, /849201/);
  assert.doesNotMatch(elements.get('p-otp-meta').textContent, /GitHub/);

  // Re-open, reveal again, and confirm auto-clear timeout destroys OTP secret too.
  await context.window.setPopoverVisible(true);
  await elements.get('p-otp-reveal').onclick();
  assert.equal(elements.get('p-otp-code').textContent, '849201');
  const activeTimer = timeouts.findLast(t => !t.cleared);
  assert.ok(activeTimer && activeTimer.ms > 0);
  activeTimer.fn();
  assert.doesNotMatch(elements.get('p-otp-code').textContent, /849201/);
  assert.doesNotMatch(elements.get('p-otp-meta').textContent, /GitHub/);

  // 4. Late /api/otp/status response resolving AFTER hide must be rejected and never render or copy.
  let releaseLateOtp;
  holdOtpStatus = () => new Promise(resolve => { releaseLateOtp = resolve; });
  const lateCopy = elements.get('p-otp-copy').onclick();
  context.window.setPopoverVisible(false);
  releaseLateOtp();
  await lateCopy;
  assert.doesNotMatch(elements.get('p-otp-code').textContent, /849201/);
  assert.doesNotMatch(elements.get('p-otp-meta').textContent, /GitHub/);
  assert.equal(posts.length, 1, 'late OTP response after hide must not post /api/otp/copy');
});
