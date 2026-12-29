(function (root) {
  'use strict';

  const CHANNEL_NAME = 'fleet-v2-ops';
  const SLEEPLESS_CHANNEL = 'fleet-sleepless';
  const SLEEPLESS_EVENT = 'fleet-sleepless-changed';

  const DEVICE_NAMES = {
    book: 'MacBook Pro',
    mini: 'Mac mini',
    both: '双机',
    fleet: '双机集群',
    gateway: '模型网关',
  };

  const STATUS_META = {
    accepted: { label: '提交中…', tone: 'pending', mark: '○' },
    in_flight: { label: '提交中…', tone: 'pending', mark: '○' },
    confirmed: { label: '已确认', tone: 'good', mark: '●' },
    observed_match: { label: '当前状态符合预期', tone: 'warn', mark: '▲' },
    partial: { label: '双机部分成功', tone: 'warn', mark: '▲' },
    unknown: { label: '待核验', tone: 'warn', mark: '▲' },
    rejected: { label: '已拒绝', tone: 'err', mark: '◆' },
    failed: { label: '执行失败', tone: 'err', mark: '◆' },
  };

  const FORBIDDEN_KEYS = new Set([
    'password',
    'secret',
    'token',
    'api_key',
    'otp',
    'otp_code',
    'verification_code',
    'raw_logs',
    'raw_body',
    'request_body',
    'cookie',
    'session_cookie',
    'headers',
    'authorization',
    'passphrase',
    'private_key',
    'credential',
    'credentials',
    'prompt',
    'messages',
    'transcript',
  ]);

  function createOpId(prefix = 'op') {
    const cleanPrefix = String(prefix || 'op').replace(/[^A-Za-z0-9._-]/g, '').slice(0, 20) || 'op';
    const ts = Date.now().toString(36);
    const rnd = Math.random().toString(36).slice(2, 10);
    return `${cleanPrefix}-${ts}-${rnd}`;
  }

  function sanitizeReceipt(obj) {
    if (!obj || typeof obj !== 'object') return obj;
    if (Array.isArray(obj)) return obj.slice(0, 16).map(sanitizeReceipt);
    const out = {};
    for (const [key, val] of Object.entries(obj)) {
      if (FORBIDDEN_KEYS.has(String(key).toLowerCase())) continue;
      out[key] = sanitizeReceipt(val);
    }
    return out;
  }

  function formatDeviceStatus(dev) {
    if (!dev || typeof dev !== 'object') return '状态未知';
    const st = String(dev.status || 'unknown').toLowerCase();
    const meta = STATUS_META[st] || STATUS_META.unknown;
    return dev.message ? `${meta.label}（${dev.message}）` : meta.label;
  }

  function formatOpStatus(receipt) {
    if (!receipt || typeof receipt !== 'object') {
      return { label: '待核验', tone: 'warn', mark: '▲', detail: '未收到操作回执', devicesText: '' };
    }
    const status = String(receipt.status || 'unknown').toLowerCase();
    const code = String(receipt.code || '').toLowerCase();
    const base = STATUS_META[status] || STATUS_META.unknown;
    let label = base.label;
    if (status === 'rejected') {
      if (code === 'revision_conflict') label = '版本冲突已拒绝';
      else if (code === 'op_id_conflict') label = '重复编号冲突已拒绝';
      else if (code === 'persistence_unavailable') label = '记录不可用已阻止';
    }
    let devicesText = '';
    if (receipt.devices && typeof receipt.devices === 'object') {
      const parts = [];
      for (const [host, info] of Object.entries(receipt.devices)) {
        const hostName = DEVICE_NAMES[host] || host;
        parts.push(`${hostName}：${formatDeviceStatus(info)}`);
      }
      devicesText = parts.join('；');
    }
    const detail = receipt.message
      || (status === 'observed_match'
        ? '当前状态符合预期（仅现状回读，无原命令因果证明）'
        : status === 'unknown'
          ? '操作已提交但尚未确认结果，请只读核验状态'
          : devicesText || label);
    return {
      label,
      tone: base.tone,
      mark: base.mark,
      detail,
      devicesText,
    };
  }

  function normalizeReceipt(action, target, resourceKey, rawResult, httpStatus, fallbackOpId) {
    if (rawResult && typeof rawResult === 'object' && rawResult.operation && typeof rawResult.operation === 'object') {
      return sanitizeReceipt(rawResult.operation);
    }
    const nowIso = new Date().toISOString();
    const rawStatus = String(rawResult?.status || '').toLowerCase();
    let status = 'failed';
    if (rawStatus === 'unknown' || rawStatus === 'unconfirmed') status = 'unknown';
    else if (rawStatus === 'rejected' || httpStatus === 403 || httpStatus === 409) status = 'rejected';
    else if (rawStatus === 'partial') status = 'partial';
    else if (rawResult?.ok === true) status = 'confirmed';
    return sanitizeReceipt({
      op_id: fallbackOpId,
      action,
      target: target || 'fleet',
      resource_key: resourceKey || target || 'fleet',
      status,
      code: String(rawResult?.reason || (status === 'confirmed' ? 'ok' : status)),
      message: String(rawResult?.message || rawResult?.error || ''),
      observed_at: nowIso,
    });
  }

  function createControlClient(options = {}) {
    const fetchFn = options.fetchFn || (typeof fetch === 'function' ? fetch.bind(globalThis) : null);
    const ChannelCtor = options.BroadcastChannelCtor !== undefined
      ? options.BroadcastChannelCtor
      : (typeof BroadcastChannel === 'function' ? BroadcastChannel : null);
    const sourceWindow = String(options.sourceWindow || 'v2');
    const onReceipt = typeof options.onReceipt === 'function' ? options.onReceipt : null;
    const onExternalChange = typeof options.onExternalChange === 'function' ? options.onExternalChange : null;

    const revisions = new Map();
    const inFlight = new Map();
    const lastReceipts = new Map();
    const seenBroadcasts = new Set();

    let channel = null;
    let sleeplessChannel = null;
    if (ChannelCtor) {
      try {
        channel = new ChannelCtor(CHANNEL_NAME);
        channel.addEventListener?.('message', (event) => {
          const msg = event?.data;
          if (!msg || typeof msg !== 'object' || !msg.broadcast_id) return;
          if (seenBroadcasts.has(msg.broadcast_id)) return;
          seenBroadcasts.add(msg.broadcast_id);
          if (seenBroadcasts.size > 80) {
            const first = seenBroadcasts.values().next().value;
            seenBroadcasts.delete(first);
          }
          const rec = msg.receipt ? sanitizeReceipt(msg.receipt) : null;
          if (rec) {
            recordLocalReceipt(rec);
            if (onExternalChange) onExternalChange(rec);
          }
        });
      } catch (_) {
        channel = null;
      }
      try {
        sleeplessChannel = new ChannelCtor(SLEEPLESS_CHANNEL);
      } catch (_) {
        sleeplessChannel = null;
      }
    }

    function syncRevisions(revMap) {
      if (!revMap || typeof revMap !== 'object') return;
      for (const [key, val] of Object.entries(revMap)) {
        if (Number.isInteger(val) && val >= 0) {
          const prev = revisions.get(key);
          if (prev === undefined || val > prev) {
            revisions.set(key, val);
          }
        }
      }
    }

    function recordLocalReceipt(receipt) {
      if (!receipt || typeof receipt !== 'object') return;
      const rKey = receipt.resource_key || receipt.target;
      if (rKey) {
        lastReceipts.set(rKey, receipt);
        if (Number.isInteger(receipt.resource_revision) && receipt.resource_revision >= 0) {
          const prev = revisions.get(rKey);
          if (prev === undefined || receipt.resource_revision >= prev) {
            revisions.set(rKey, receipt.resource_revision);
          }
        }
      }
    }

    function broadcastReceipt(receipt) {
      if (!receipt || typeof receipt !== 'object') return;
      const broadcastId = `${receipt.op_id}:${receipt.status}:${receipt.updated_at || receipt.observed_at || Date.now()}`;
      seenBroadcasts.add(broadcastId);
      try {
        channel?.postMessage?.({ broadcast_id: broadcastId, source_window: sourceWindow, receipt: sanitizeReceipt(receipt) });
      } catch (_) {}
      if (receipt.domain === 'sleepless' || String(receipt.action || '').startsWith('/api/sleepless/')) {
        try {
          sleeplessChannel?.postMessage?.({ type: SLEEPLESS_EVENT, id: broadcastId });
        } catch (_) {}
        try {
          globalThis.window?.webkit?.messageHandlers?.cockpit?.postMessage?.({ action: SLEEPLESS_EVENT, id: broadcastId });
        } catch (_) {}
      }
    }

    function submit(params) {
      const action = String(params?.action || '');
      const body = params?.body && typeof params.body === 'object' ? params.body : {};
      const resourceKey = String(params?.resourceKey || params?.target || action);
      const target = String(params?.target || '');
      const opId = params?.opId || createOpId(resourceKey.split(':')[0] || 'op');
      const onPending = typeof params?.onPending === 'function' ? params.onPending : null;

      if (inFlight.has(resourceKey)) {
        const existing = inFlight.get(resourceKey);
        if (onPending) {
          onPending({
            op_id: existing.opId,
            action,
            target,
            resource_key: resourceKey,
            status: 'in_flight',
            message: '操作正在提交中，已忽略重复点击',
          });
        }
        return existing.promise;
      }

      const expectedRevision = params?.expectedRevision !== undefined
        ? params.expectedRevision
        : (revisions.has(resourceKey) ? revisions.get(resourceKey) : null);

      const pendingReceipt = {
        op_id: opId,
        action,
        target: target || resourceKey,
        resource_key: resourceKey,
        expected_revision: expectedRevision,
        status: 'accepted',
        code: 'submitting',
        message: '提交中…等待系统回读确认',
        observed_at: new Date().toISOString(),
      };
      recordLocalReceipt(pendingReceipt);
      if (onPending) onPending(pendingReceipt);
      if (onReceipt) onReceipt(pendingReceipt, null);

      const headers = {
        'Content-Type': 'application/json',
        'X-V2-Operation': '1',
        'X-Op-Id': opId,
      };
      if (target) headers['X-Op-Target'] = target;
      if (expectedRevision !== null && expectedRevision !== undefined) {
        headers['X-Expected-Revision'] = String(expectedRevision);
      }

      const promise = (async () => {
        if (!fetchFn) {
          const errRec = {
            ...pendingReceipt,
            status: 'failed',
            code: 'fetch_unavailable',
            message: '当前环境不支持发起控制请求',
          };
          recordLocalReceipt(errRec);
          if (onReceipt) onReceipt(errRec, { ok: false, reason: 'fetch_unavailable' });
          return { ok: false, httpStatus: 0, receipt: errRec, raw: { ok: false, reason: 'fetch_unavailable' } };
        }
        try {
          const resp = await fetchFn(action, {
            method: 'POST',
            headers,
            body: JSON.stringify(body),
            signal: params?.signal,
          });
          let raw = {};
          try {
            raw = await resp.json();
          } catch (_) {
            raw = { ok: false, status: 'unknown', reason: 'invalid_response', message: '未收到完整回执，请只读核验状态' };
          }
          const receipt = normalizeReceipt(action, target, resourceKey, raw, resp.status, opId);
          if (Number.isInteger(raw?.current_revision) && raw.current_revision >= 0) {
            revisions.set(resourceKey, raw.current_revision);
          }
          recordLocalReceipt(receipt);
          if (receipt.status !== 'accepted' && receipt.status !== 'in_flight') {
            broadcastReceipt(receipt);
          }
          if (onReceipt) onReceipt(receipt, raw);
          return {
            ok: receipt.status === 'confirmed',
            httpStatus: resp.status,
            receipt,
            raw,
          };
        } catch (_) {
          const unknownRec = sanitizeReceipt({
            op_id: opId,
            action,
            target: target || resourceKey,
            resource_key: resourceKey,
            status: 'unknown',
            code: 'response_lost',
            message: '请求已发出但未收到应答，未自动重发，请只读核验结果',
            observed_at: new Date().toISOString(),
          });
          recordLocalReceipt(unknownRec);
          broadcastReceipt(unknownRec);
          if (onReceipt) onReceipt(unknownRec, { ok: false, status: 'unknown', reason: 'response_lost' });
          return { ok: false, httpStatus: 0, receipt: unknownRec, raw: { ok: false, status: 'unknown' } };
        } finally {
          if (inFlight.get(resourceKey)?.opId === opId) {
            inFlight.delete(resourceKey);
          }
        }
      })();

      inFlight.set(resourceKey, { opId, promise });
      return promise;
    }

    async function queryOperation(opId, { observe = true, signal } = {}) {
      if (!fetchFn || !opId) return null;
      const url = `/api/v2/operations/${encodeURIComponent(opId)}${observe ? '?observe=1' : ''}`;
      try {
        const resp = await fetchFn(url, { cache: 'no-store', signal });
        if (!resp.ok) return null;
        const data = await resp.json();
        const rec = data?.operation ? sanitizeReceipt(data.operation) : null;
        if (rec) {
          recordLocalReceipt(rec);
          broadcastReceipt(rec);
          if (onReceipt) onReceipt(rec, data);
        }
        return rec;
      } catch (_) {
        return null;
      }
    }

    function ingestActionEvent(actionReceipt) {
      if (!actionReceipt || typeof actionReceipt !== 'object') return;
      const clean = sanitizeReceipt(actionReceipt);
      recordLocalReceipt(clean);
      if (onExternalChange) onExternalChange(clean);
    }

    return {
      submit,
      queryOperation,
      syncRevisions,
      ingestActionEvent,
      getRevision: (key) => (revisions.has(key) ? revisions.get(key) : null),
      isBusy: (key) => inFlight.has(key),
      getLastReceipt: (key) => lastReceipts.get(key) || null,
      dispose() {
        try { channel?.close?.(); } catch (_) {}
        try { sleeplessChannel?.close?.(); } catch (_) {}
        inFlight.clear();
      },
    };
  }

  const api = {
    CHANNEL_NAME,
    STATUS_META,
    createOpId,
    formatOpStatus,
    normalizeReceipt,
    sanitizeReceipt,
    createControlClient,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.FleetV2Ops = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : window);
