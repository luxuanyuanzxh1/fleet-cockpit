/* Unified Agent Interface Dispatch Center — High-Density Bento Matrix Console */
(function () {
  'use strict';

  const AGENT_ICONS = {
    codex: '/assets/icons/codex.png',
    'claude-code': '/assets/icons/claude.png',
    hermes: '/assets/icons/hermes.png',
    workbuddy: '/assets/icons/workbuddy.png',
    cursor: '/assets/icons/cursor.png',
    dsh: '/assets/icons/deepseek.png',
  };

  function escHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function isProviderActiveFor(ds, agentId, prov) {
    if (!prov || prov.enabled === false) return false;
    if (!agentId || agentId === '__all__') return true;
    const acl = (ds.acl && ds.acl[agentId]) || {};
    const rule = acl[prov.id] || 'inherit';
    if (rule === 'deny') return false;
    if (rule === 'allow') return true;
    const ag = (ds.agents || []).find((a) => a.id === agentId);
    return (ag && ag.default_policy) !== 'deny';
  }

  function countEnabledForAgent(ds, agentId) {
    return (ds.providers || []).filter((p) => isProviderActiveFor(ds, agentId, p)).length;
  }

  function drawLines() {}
  function mountLines() {}

  function renderDispatchCenter(ds, ui, syncBundle) {
    if (!ds || !ds.ok) {
      return '<div class="ccs-card"><div class="muted-sm">正在加载接口调度中心…</div></div>';
    }
    const sel = (ui && ui.selectedAgent) || 'codex';
    const filter = (ui && ui.filter) || 'all';
    const query = ((ui && ui.query) || '').trim().toLowerCase();
    const drawer = (ui && ui.drawer) || '';
    const agents = ds.agents || [];
    const providers = ds.providers || [];
    const pending = ds.pending_approvals || [];
    const audit = (ds.audit || []).slice(0, 18);
    const okProviders = new Set(audit.filter((a) => a.status === 'ok').map((a) => a.provider_id));

    const builtinCount = providers.filter((p) => p.builtin).length;
    const mcpCount = providers.filter((p) => !p.builtin).length;
    const enabledCount = providers.filter((p) => isProviderActiveFor(ds, sel, p)).length;
    const totalCount = Math.max(1, providers.length);
    const covPct = Math.round((enabledCount / totalCount) * 100);
    const selAgentObj = agents.find((a) => a.id === sel);
    const selLabel = sel === '__all__' ? '全部 Agent' : (selAgentObj?.name || sel);

    const filtered = providers.filter((p) => {
      const lit = isProviderActiveFor(ds, sel, p);
      if (filter === 'enabled' && !lit) return false;
      if (filter === 'builtin' && !p.builtin) return false;
      if (filter === 'mcp' && p.builtin) return false;
      if (query) {
        const hay = `${p.name || ''} ${p.id || ''} ${p.subtitle || ''}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });
    // Sort enabled (lit) items first so active connections are immediately visible at top
    filtered.sort((a, b) => {
      const la = isProviderActiveFor(ds, sel, a) ? 1 : 0;
      const lb = isProviderActiveFor(ds, sel, b) ? 1 : 0;
      if (la !== lb) return lb - la;
      if (Boolean(a.builtin) !== Boolean(b.builtin)) return a.builtin ? -1 : 1;
      return String(a.name || '').localeCompare(String(b.name || ''));
    });

    const litItems = filtered.filter((p) => isProviderActiveFor(ds, sel, p));
    const dimItems = filtered.filter((p) => !isProviderActiveFor(ds, sel, p));

    const cardHtml = (p, lit) => {
      const hasFlow = okProviders.has(p.id);
      const meta = p.builtin ? `${p.tool_count || 0} 个软硬件工具` : (p.subtitle || 'MCP 服务');
      return `
        <div class="dcm-card ${lit ? 'is-on' : 'is-off'}">
          <button type="button"
            class="dcm-card-btn"
            data-dc-toggle-prov="${escHtml(p.id)}"
            data-dc-flow="${hasFlow ? '1' : '0'}"
            title="${lit ? '点击取消接入' : '点击启用接入'}">
            <div class="dcm-card-top">
              <span class="dcm-dot ${lit ? 'on' : 'off'}"></span>
              <span class="dcm-name">${escHtml(p.name)}</span>
              <span class="dcm-switch ${lit ? 'on' : ''}" aria-hidden="true"></span>
            </div>
            <div class="dcm-card-sub">
              <span class="dcm-type ${p.builtin ? 'builtin' : 'mcp'}">${p.builtin ? '内置' : 'MCP'}</span>
              <span class="dcm-meta">${escHtml(meta)}</span>
              ${hasFlow ? '<span class="dcm-live-tag">近期有调用</span>' : ''}
            </div>
          </button>
          ${!p.builtin && !p.discovered ? `<button type="button" class="dcm-del" data-dc-del="${escHtml(p.id)}" title="移除接口"><i data-lucide="x"></i></button>` : ''}
        </div>
      `;
    };

    return `
      <div class="bnt-kpi-strip" style="margin-bottom:12px">
        <div class="bnt-kpi">
          <div class="bnt-kpi-top"><span>当前对象 · 接口接入率</span><span class="bnt-dot ok"></span></div>
          <div class="bnt-kpi-val mono">${covPct}% <span class="muted-sm" style="font-size:12px">(${enabledCount}/${providers.length})</span></div>
          <div class="rc-mini-bar"><div class="rc-mini-fill" style="width:${covPct}%;background:#2563eb"></div></div>
        </div>
        <div class="bnt-kpi">
          <div class="bnt-kpi-top"><span>内置软硬件接口</span><span class="bnt-tag">系统级</span></div>
          <div class="bnt-kpi-val mono">${builtinCount}</div>
          <div class="bnt-kpi-sub">硬件电源 / 双机网络 / 模型抢修</div>
        </div>
        <div class="bnt-kpi">
          <div class="bnt-kpi-top"><span>外部 MCP 服务</span><span class="bnt-dot ok"></span></div>
          <div class="bnt-kpi-val mono">${mcpCount}</div>
          <div class="bnt-kpi-sub">统一经 20002 单入口热插拔</div>
        </div>
        <div class="bnt-kpi">
          <div class="bnt-kpi-top"><span>安全护栏与审计</span><span class="bnt-dot ${pending.length ? 'warn' : 'ok'}"></span></div>
          <div class="bnt-kpi-val mono">${ds.high_risk_policy === 'approve' ? '高危待审' : '高危直通'}</div>
          <div class="bnt-kpi-sub">待审批 ${pending.length} · 近期审计 ${audit.length} 条</div>
        </div>
      </div>

      <div class="dc-toolbar">
        <div class="dc-seg" role="tablist">
          <button type="button" class="dc-seg-btn ${filter === 'all' ? 'active' : ''}" data-dc-filter="all">全部 <span>${providers.length}</span></button>
          <button type="button" class="dc-seg-btn ${filter === 'enabled' ? 'active' : ''}" data-dc-filter="enabled">已接入 <span>${enabledCount}</span></button>
          <button type="button" class="dc-seg-btn ${filter === 'builtin' ? 'active' : ''}" data-dc-filter="builtin">软硬件 <span>${builtinCount}</span></button>
          <button type="button" class="dc-seg-btn ${filter === 'mcp' ? 'active' : ''}" data-dc-filter="mcp">MCP <span>${mcpCount}</span></button>
        </div>
        <div class="dc-toolbar-right">
          <input class="dc-search" id="inp-dc-search" value="${escHtml((ui && ui.query) || '')}" placeholder="筛选接口或 MCP…" />
          <button type="button" class="btn sm ${drawer === 'import' ? 'primary' : ''}" data-dc-drawer="import"><i data-lucide="plus"></i>接入</button>
          <button type="button" class="btn sm ${drawer === 'sync' ? 'primary' : ''}" data-dc-drawer="sync"><i data-lucide="link-2"></i>同步配置</button>
          <button type="button" class="btn sm ${drawer === 'audit' ? 'primary' : ''}" data-dc-drawer="audit"><i data-lucide="activity"></i>审计${audit.length ? ` (${audit.length})` : ''}</button>
          <button type="button" class="btn sm" id="btn-dc-policy" title="切换高危写入接口策略">
            <i data-lucide="shield-check"></i>${ds.high_risk_policy === 'approve' ? '高危待审' : '高危直通'}
          </button>
        </div>
      </div>

      ${pending.length ? `
        <div class="dc-approval-banner">
          ${pending.map((p) => `
            <div class="dc-approval-item">
              <span class="chip warn">高危拦截</span>
              <strong>${escHtml(p.agent_id)} → ${escHtml(p.tool)}</strong>
              <span class="muted-sm">${escHtml(JSON.stringify(p.arguments || {}))}</span>
              <div class="dc-approval-actions">
                <button type="button" class="btn sm primary" data-dc-approve="${escHtml(p.id)}">放行</button>
                <button type="button" class="btn sm" data-dc-reject="${escHtml(p.id)}">拒绝</button>
              </div>
            </div>`).join('')}
        </div>` : ''}

      <div class="dcm-layout">
        <aside class="dcm-sidebar" aria-label="选择智能体">
          <div class="dcm-side-title">选择智能体 (${agents.length})</div>
          <button type="button" class="dcm-agent ${sel === '__all__' ? 'active' : ''}" data-dc-agent="__all__">
            <img src="/assets/icons/cockpit.png" alt="" onerror="this.style.display='none'" />
            <div class="dcm-agent-body">
              <div class="dcm-agent-top"><span>全部 Agent</span><strong class="mono">${countEnabledForAgent(ds, '__all__')}</strong></div>
              <div class="dcm-agent-bar"><i style="width:${Math.round((countEnabledForAgent(ds, '__all__') / totalCount) * 100)}%"></i></div>
            </div>
          </button>
          ${agents.map((a) => {
            const isSel = sel === a.id;
            const ico = AGENT_ICONS[a.id] || '/assets/icons/cockpit.png';
            const cnt = countEnabledForAgent(ds, a.id);
            const pct = Math.round((cnt / totalCount) * 100);
            return `
              <button type="button" class="dcm-agent ${isSel ? 'active' : ''}" data-dc-agent="${escHtml(a.id)}">
                <img src="${ico}" alt="" onerror="this.style.display='none'" />
                <div class="dcm-agent-body">
                  <div class="dcm-agent-top"><span>${escHtml(a.name)}</span><strong class="mono">${cnt}</strong></div>
                  <div class="dcm-agent-bar"><i style="width:${pct}%"></i></div>
                </div>
              </button>`;
          }).join('')}
        </aside>

        <section class="dcm-main">
          <div class="dcm-main-head">
            <div>
              <strong>${escHtml(selLabel)}</strong>
              <span class="muted-sm"> · 点击任意卡片开关即时生效，无需重启客户端</span>
            </div>
            <span class="mono muted-sm">已接入 ${litItems.length} / 显示 ${filtered.length}</span>
          </div>
          ${litItems.length ? `
            <div class="dcm-group-label">已接入 (${litItems.length})</div>
            <div class="dcm-grid">${litItems.map((p) => cardHtml(p, true)).join('')}</div>
          ` : ''}
          ${dimItems.length ? `
            <div class="dcm-group-label" style="margin-top:${litItems.length ? '14px' : '0'}">未接入 / 可启用 (${dimItems.length})</div>
            <div class="dcm-grid">${dimItems.map((p) => cardHtml(p, false)).join('')}</div>
          ` : ''}
          ${!filtered.length ? '<div class="muted-sm" style="padding:24px 8px;text-align:center">当前筛选下没有匹配的接口</div>' : ''}
        </section>
      </div>

      ${drawer === 'import' ? `
        <div class="dc-drawer-panel">
          <div class="dc-drawer-head">
            <strong>粘贴 mcp.json 热插拔接入</strong>
            <button type="button" class="btn sm" data-dc-drawer="">收起</button>
          </div>
          <textarea class="input" id="inp-dc-paste" rows="3" style="width:100%;font-family:var(--font-mono,monospace);font-size:12px" placeholder='{"mcpServers":{"my-server":{"url":"http://127.0.0.1:8080/mcp"}}}'></textarea>
          <div style="display:flex;justify-content:flex-end;margin-top:8px">
            <button type="button" class="btn sm primary" id="btn-dc-import">解析并接入</button>
          </div>
        </div>` : ''}

      ${drawer === 'sync' ? `
        <div class="dc-drawer-panel">
          <div class="dc-drawer-head">
            <strong>单入口配置同步（<code>${escHtml(ds.gateway_url)}</code>）</strong>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn sm" id="btn-dc-sync-preview">刷新预览</button>
              <button type="button" class="btn sm primary" id="btn-dc-sync-write">备份并写入 JSON 客户端</button>
              <button type="button" class="btn sm" data-dc-drawer="">收起</button>
            </div>
          </div>
          ${syncBundle && syncBundle.agents ? `
            <div class="grid-3" style="gap:8px;margin-top:8px">
              ${syncBundle.agents.map((ag) => `
                <div class="dc-sync-card">
                  <div style="display:flex;justify-content:space-between;align-items:center">
                    <strong>${escHtml(ag.name)}</strong>
                    <span class="chip ${ag.applied ? 'success' : 'direct'}">${ag.applied ? '已写入' : escHtml(ag.config_format)}</span>
                  </div>
                  <pre class="dc-pre">${escHtml(ag.snippet)}</pre>
                </div>`).join('')}
            </div>` : '<div class="muted-sm">正在生成 6 家客户端配置…</div>'}
        </div>` : ''}

      ${drawer === 'audit' ? `
        <div class="dc-drawer-panel">
          <div class="dc-drawer-head">
            <strong>实时接口调用审计</strong>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn sm" id="btn-dc-test-call">实测调用</button>
              <button type="button" class="btn sm" data-dc-drawer="">收起</button>
            </div>
          </div>
          ${audit.length ? `
            <div class="row-list" style="max-height:220px;overflow-y:auto;margin-top:6px">
              ${audit.map((a) => `
                <div class="ccs-row-card" style="padding:6px 10px">
                  <div class="ccs-row-body">
                    <div class="ccs-row-top" style="gap:6px">
                      <span class="chip ${a.status === 'ok' ? 'success' : a.status === 'pending_approval' ? 'warn' : 'muted'}">${escHtml(a.status)}</span>
                      <strong style="font-size:12px">${escHtml(a.agent_id)} → ${escHtml(a.tool)}</strong>
                      <span class="muted-sm" style="margin-left:auto">${escHtml(a.latency_ms)}ms · ${escHtml((a.ts || '').slice(11, 19))}</span>
                    </div>
                    <div class="ccs-row-sub">${escHtml(a.summary || '')}</div>
                  </div>
                </div>`).join('')}
            </div>` : '<div class="muted-sm" style="margin-top:6px">暂无调用记录</div>'}
        </div>` : ''}
    `;
  }

  window.FleetDispatchCenter = {
    render: renderDispatchCenter,
    mountLines,
    drawLines,
    isProviderActiveFor,
  };
})();
