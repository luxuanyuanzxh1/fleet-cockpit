const assert = require('node:assert/strict');
const test = require('node:test');

const ops = require('../frontend/v2/ops.js');

function makeChannelHub() {
  const channels = new Map();
  return class FakeBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.listeners = new Set();
      if (!channels.has(name)) channels.set(name, new Set());
      channels.get(name).add(this);
    }
    addEventListener(type, fn) {
      if (type === 'message') this.listeners.add(fn);
    }
    postMessage(data) {
      for (const peer of channels.get(this.name) || []) {
        if (peer === this) continue;
        for (const fn of peer.listeners) fn({ data });
      }
    }
    close() {
      channels.get(this.name)?.delete(this);
      this.listeners.clear();
    }
  };
}

test('B3: control client shows immediate pending feedback, deduplicates double-click, and waits for readback confirmation', async () => {
  const posts = [];
  let resolveFetch;
  const fetchFn = (url, opts) => {
    posts.push({ url, opts });
    return new Promise((resolve) => { resolveFetch = resolve; });
  };
  const states = [];
  const client = ops.createControlClient({
    fetchFn,
    BroadcastChannelCtor: makeChannelHub(),
    onReceipt(rec) { states.push(rec.status); },
  });
  client.syncRevisions({ 'book:sleepless': 3 });

  let pendingSeen = null;
  const p1 = client.submit({
    action: '/api/sleepless/enable',
    body: { prevent_lid_sleep: true },
    resourceKey: 'book:sleepless',
    target: 'book',
    opId: 'op-ui-1',
    onPending(rec) { pendingSeen = rec; },
  });
  // Immediate synchronous pending state (<1ms, before fetch settles).
  assert.equal(pendingSeen?.status, 'accepted');
  assert.equal(client.isBusy('book:sleepless'), true);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].opts.headers['X-Op-Id'], 'op-ui-1');
  assert.equal(posts[0].opts.headers['X-Expected-Revision'], '3');
  assert.equal(posts[0].opts.headers['X-V2-Operation'], '1');
  assert.deepEqual(JSON.parse(posts[0].opts.body), { prevent_lid_sleep: true });

  // Double click while in-flight is deduplicated with zero second POST.
  const p2 = client.submit({
    action: '/api/sleepless/enable',
    body: { prevent_lid_sleep: true },
    resourceKey: 'book:sleepless',
    target: 'book',
    opId: 'op-ui-2',
  });
  assert.equal(posts.length, 1);

  resolveFetch({
    ok: true,
    status: 200,
    json: async () => ({
      ok: true,
      operation: {
        op_id: 'op-ui-1',
        action: '/api/sleepless/enable',
        target: 'book',
        resource_key: 'book:sleepless',
        resource_revision: 4,
        status: 'confirmed',
        code: 'ok',
        message: '防休眠状态已通过系统回读确认',
        observed_at: '2026-12-13T12:00:00+08:00',
      },
    }),
  });
  const [r1, r2] = await Promise.all([p1, p2]);
  assert.equal(r1.ok, true);
  assert.equal(r2.ok, true);
  assert.equal(client.isBusy('book:sleepless'), false);
  assert.equal(client.getRevision('book:sleepless'), 4);
  assert.deepEqual(states, ['accepted', 'confirmed']);
  client.dispose();
});

test('B3: lost response stays unknown without retry and read-only query transitions to observed_match', async () => {
  const calls = [];
  const fetchFn = async (url, opts) => {
    calls.push({ method: opts?.method || 'GET', url });
    if (opts?.method === 'POST') {
      throw new Error('network dropped after write');
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        operation: {
          op_id: 'op-lost-1',
          action: '/api/sleepless/enable',
          target: 'book',
          resource_key: 'book:sleepless',
          resource_revision: 5,
          status: 'observed_match',
          verification_basis: 'observed_state_matches_without_causal_proof',
          code: 'observed_match',
          message: '当前状态符合预期（仅现状回读，无原命令因果证明）',
          observed_at: '2026-12-13T12:05:00+08:00',
        },
      }),
    };
  };
  const client = ops.createControlClient({ fetchFn, BroadcastChannelCtor: makeChannelHub() });
  const res = await client.submit({
    action: '/api/sleepless/enable',
    body: { prevent_lid_sleep: true },
    resourceKey: 'book:sleepless',
    target: 'book',
    opId: 'op-lost-1',
  });
  assert.equal(res.ok, false);
  assert.equal(res.receipt.status, 'unknown');
  assert.equal(calls.filter((c) => c.method === 'POST').length, 1);
  assert.equal(ops.formatOpStatus(res.receipt).label, '待核验');

  // Read-only query never sends a second POST.
  const verified = await client.queryOperation('op-lost-1', { observe: true });
  assert.equal(calls.filter((c) => c.method === 'POST').length, 1);
  assert.equal(calls.filter((c) => c.method === 'GET').length, 1);
  assert.equal(calls[1].url, '/api/v2/operations/op-lost-1?observe=1');
  assert.equal(verified.status, 'observed_match');
  assert.equal(ops.formatOpStatus(verified).label, '当前状态符合预期');
  client.dispose();
});

test('B3: formatOpStatus separates partial dual-host, conflicts, and cross-window sync redacts secrets', async () => {
  const partialFmt = ops.formatOpStatus({
    status: 'partial',
    devices: {
      book: { status: 'confirmed', message: '已切换' },
      mini: { status: 'unknown', message: '应答丢失' },
    },
  });
  assert.equal(partialFmt.label, '双机部分成功');
  assert.match(partialFmt.devicesText, /MacBook Pro.*已确认/);
  assert.match(partialFmt.devicesText, /Mac mini.*待核验/);

  assert.equal(ops.formatOpStatus({ status: 'rejected', code: 'revision_conflict' }).label, '版本冲突已拒绝');
  assert.equal(ops.formatOpStatus({ status: 'rejected', code: 'op_id_conflict' }).label, '重复编号冲突已拒绝');

  const Hub = makeChannelHub();
  const receivedByB = [];
  const winA = ops.createControlClient({
    BroadcastChannelCtor: Hub,
    sourceWindow: 'popover',
    fetchFn: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        operation: {
          op_id: 'op-sync-1',
          action: '/api/sleepless/enable',
          domain: 'sleepless',
          target: 'book',
          resource_key: 'book:sleepless',
          resource_revision: 9,
          status: 'confirmed',
          password: 'should-never-broadcast',
          otp_code: '998877',
          observed_at: '2026-12-13T12:10:00+08:00',
        },
      }),
    }),
  });
  const winB = ops.createControlClient({
    BroadcastChannelCtor: Hub,
    sourceWindow: 'v2',
    onExternalChange(rec) { receivedByB.push(rec); },
  });

  await winA.submit({
    action: '/api/sleepless/enable',
    body: { prevent_lid_sleep: true },
    resourceKey: 'book:sleepless',
    target: 'book',
    opId: 'op-sync-1',
  });
  assert.equal(receivedByB.length, 1);
  assert.equal(receivedByB[0].op_id, 'op-sync-1');
  assert.equal(receivedByB[0].password, undefined);
  assert.equal(receivedByB[0].otp_code, undefined);
  assert.equal(winB.getRevision('book:sleepless'), 9);
  winA.dispose();
  winB.dispose();
});

test('B3R1: sleepless broadcast aligns on fleet-sleepless channel and redacts expanded forbidden keys', async () => {
  const Hub = makeChannelHub();
  const legacySleeplessMsgs = [];
  const legacyListener = new Hub('fleet-sleepless');
  legacyListener.addEventListener('message', (ev) => legacySleeplessMsgs.push(ev.data));

  const received = [];
  const winA = ops.createControlClient({
    BroadcastChannelCtor: Hub,
    sourceWindow: 'v2',
    fetchFn: async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        operation: {
          op_id: 'op-sl-b3r1',
          action: '/api/sleepless/enable',
          domain: 'sleepless',
          target: 'book',
          resource_key: 'book:sleepless',
          resource_revision: 11,
          status: 'confirmed',
          otp: '123456',
          raw_body: 'secret',
          session_cookie: 'sid=1',
          headers: { Authorization: 'bearer xxx' },
          prompt: 'private prompt',
          messages: ['msg'],
          transcript: 'audio text',
          observed_at: '2026-12-13T12:20:00+08:00',
        },
      }),
    }),
  });
  const winB = ops.createControlClient({
    BroadcastChannelCtor: Hub,
    sourceWindow: 'classic',
    onExternalChange(rec) { received.push(rec); },
  });

  await winA.submit({
    action: '/api/sleepless/enable',
    body: { prevent_lid_sleep: true },
    resourceKey: 'book:sleepless',
    target: 'book',
    opId: 'op-sl-b3r1',
  });

  assert.equal(legacySleeplessMsgs.length, 1);
  assert.equal(legacySleeplessMsgs[0].type, 'fleet-sleepless-changed');
  assert.equal(received.length, 1);
  for (const key of ['otp', 'raw_body', 'session_cookie', 'headers', 'prompt', 'messages', 'transcript']) {
    assert.equal(received[0][key], undefined);
  }
  winA.dispose();
  winB.dispose();
  legacyListener.close();
});
