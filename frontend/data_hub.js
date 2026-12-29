/* Data Hub: Asset Lineage DAG + Data Catalog + Pipeline Health */
(function () {
  'use strict';

  const ui = {
    view: 'lineage',
    domain: 'all',
    selectedId: 'asset-stockdb',
    search: '',
    statusFilter: 'all',
    sortKey: 'rows',
    sortDir: 'desc',
  };

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtRows(n) {
    const v = Number(n || 0);
    if (!v) return '--';
    if (v >= 1e8) return `${(v / 1e8).toFixed(2)} 亿`;
    if (v >= 1e4) return `${(v / 1e4).toFixed(1)} 万`;
    return v.toLocaleString('zh-CN');
  }

  function shortDate(str) {
    if (!str) return '--';
    const s = String(str).replace('T', ' ');
    if (s.length >= 16) return s.slice(5, 16);
    if (s.length === 10 && s[4] === '-') return s.slice(5);
    return s;
  }

  function buildDataModel(ctx) {
    const ov = ctx.overview || {};
    const q = ctx.quant || {};
    const auto = ctx.automations || {};
    const ds = ctx.dispatchState || {};

    const sources = Array.isArray(q.sources) ? q.sources : [];
    const totalStockRows = sources.reduce((acc, s) => acc + Number(s.rows || 0), 0);
    const amvLive = q.amv_live || {};
    const fa = q.factor_audit || {};
    const swarm = q.factor_swarm || {};
    const swTotals = swarm.totals || {};
    const wf = ov.weflow || {};
    const mpToday = ov.magpie_today || {};
    const tasks = Array.isArray(auto.tasks) ? auto.tasks : [];
    const providers = Array.isArray(ds.providers) ? ds.providers : [];
    const agents = Array.isArray(ds.agents) ? ds.agents : [];

    const contentTasks = tasks.filter((t) => /微信|夸克|小红书|抖音|B站|YouTube|X动态|晨报|新闻|晚间/.test(t.name || ''));
    const warnTasks = tasks.filter((t) => t.status && t.status !== 'ok' && t.status !== 'paused');

    const nodes = [
      {
        id: 'src-social',
        stage: 0,
        domain: 'content',
        name: '多平台消息与收藏',
        sub: '微信、钉钉、邮箱、B 站、小红书、抖音、夸克、YouTube、X',
        platforms: [
          ['微信', 'wechat'], ['钉钉', 'dingtalk'], ['邮箱', 'mail'],
          ['B 站', 'bilibili'], ['小红书', 'xiaohongshu'], ['抖音', 'douyin'],
          ['夸克', 'quark'], ['YouTube', 'youtube'], ['X', 'x'],
        ],
        status: wf.ok ? 'live' : 'warn',
        statusText: wf.ok ? '通道就绪' : '待检',
        rows: contentTasks.length,
        metric: `${contentTasks.length} 条采集链路`,
        updated: shortDate(ov.ts),
        host: 'Mac mini / Book',
        trigger: '事件触发 + 每日 4 次定时',
        targetTab: 'automations',
        desc: '整合 WeFlow 微信群聊、钉钉事件流、B站/小红书/抖音/夸克视频转写与 X 动态抓取。',
      },
      {
        id: 'src-gateway',
        stage: 0,
        domain: 'telemetry',
        name: '模型网关与双机探针',
        sub: `Magpie 3425 · 双机硬件 · ${providers.length || 41} 接口`,
        icon: '/assets/icons/magpie.png',
        status: ov.mini?.online === false ? 'warn' : 'live',
        statusText: ov.mini?.online === false ? 'Mini 离线' : '双机在线',
        rows: Number(mpToday.request_count || 0),
        metric: `今日 ${mpToday.request_count ?? '--'} 次请求`,
        updated: shortDate(ov.ts),
        host: 'Book + Mini',
        trigger: '2s 实时遥测 + 请求回执',
        targetTab: 'gw-providers',
        desc: '实时捕获各 Agent 的模型调用、Token 消耗、缓存命中率、Tailscale 流量与双机硬件状态。',
      },
      {
        id: 'asset-obsidian',
        stage: 1,
        domain: 'content',
        name: 'Obsidian 知识与记忆库',
        sub: '视频转写 · 群聊日报 · AI 自进化档案',
        icon: '/assets/icons/obsidian.png',
        status: 'live',
        statusText: '双机同步',
        rows: 1061,
        metric: 'Basic Memory 挂载',
        updated: shortDate(ov.ts),
        host: 'Book ↔ Mini',
        trigger: '归档写入 + Git 快照',
        targetTab: 'automations',
        desc: '沉淀所有收藏转写文稿、WeFlow 群聊提炼、课程笔记以及跨 Agent 共享自进化档案。',
      },
      {
        id: 'asset-telemetry',
        stage: 1,
        domain: 'telemetry',
        name: '统一路由与审计台账',
        sub: `缓存命中 ${mpToday.cache_hit_rate ?? '--'}% · ACL 权限表`,
        icon: '/assets/icons/cockpit.png',
        status: warnTasks.length > 0 ? 'warn' : 'live',
        statusText: warnTasks.length > 0 ? `${warnTasks.length} 项待查` : '健康',
        rows: Number(mpToday.request_count || 0),
        metric: `${providers.length || 41} 能力 · ${agents.length || 6} Agent`,
        updated: shortDate(ov.ts),
        host: 'Book (20002)',
        trigger: '事件写库 + 实时审计',
        targetTab: 'gw-mcp',
        desc: '记录双机所有大模型费用、缓存命中、异常熔断以及智能体 MCP 接口权限与高危审批审计。',
      },
      {
        id: 'cons-feishu',
        stage: 2,
        domain: 'content',
        name: '飞书 × Hermes 分发',
        sub: '群聊总结 · 收盘日报 · 异常抢修通知',
        icon: '/assets/icons/feishu.png',
        status: 'live',
        statusText: '推送在线',
        rows: tasks.length,
        metric: `${auto.ok_count ?? '--'}/${auto.total ?? tasks.length} 正常`,
        updated: shortDate(ov.ts),
        host: 'Hermes (Mini)',
        trigger: '消息触发 + 每日定时',
        targetTab: 'agents',
        desc: '将群聊提炼、收盘简报、异常自愈通知和高危审批卡片精准投递到飞书个人会话。',
      },
      {
        id: 'cons-agents',
        stage: 2,
        domain: 'telemetry',
        name: '多 Agent 协作集群',
        sub: 'Codex · Claude · Cursor · WorkBuddy',
        icon: '/assets/icons/codex.png',
        status: 'live',
        statusText: `${agents.length || 6} 端接入`,
        rows: providers.length || 41,
        metric: `${providers.length || 41} 个可调度接口`,
        updated: shortDate(ov.ts),
        host: 'Book + Mini',
        trigger: '统一 MCP 网关 /mcp',
        targetTab: 'gw-mcp',
        desc: '所有编码与研究智能体通过统一接口调度中心按权限读取知识库与系统控制能力。',
      },
    ];

    const edges = [
      { from: 'src-social', to: 'asset-obsidian', domain: 'content', active: !!wf.ok },
      { from: 'asset-obsidian', to: 'cons-feishu', domain: 'content', active: true },
      { from: 'asset-obsidian', to: 'cons-agents', domain: 'content', active: true },
      { from: 'src-gateway', to: 'asset-telemetry', domain: 'telemetry', active: true },
      { from: 'asset-telemetry', to: 'cons-agents', domain: 'telemetry', active: true },
      { from: 'asset-telemetry', to: 'cons-feishu', domain: 'telemetry', active: true },
    ];

    const catalog = [
      {
        id: 'tbl-weflow-db',
        assetId: 'asset-obsidian',
        name: 'WeFlow 微信消息与群聊库',
        code: 'weflow.sqlite (tunnel)',
        domain: 'content',
        domainLabel: '个人消息',
        kind: 'SQLite · 双向同步',
        rows: 1061,
        updated: shortDate(ov.ts),
        status: wf.ok ? 'live' : 'warn',
        statusText: wf.ok ? '已接通' : '待检',
        host: 'Mac mini → Book',
        targetTab: 'automations',
      },
      {
        id: 'tbl-magpie-telemetry',
        assetId: 'asset-telemetry',
        name: '模型网关调用与费用台账',
        code: 'gateway.usage_logs',
        domain: 'telemetry',
        domainLabel: 'AI 遥测',
        kind: `缓存命中 ${mpToday.cache_hit_rate ?? '--'}%`,
        rows: Number(mpToday.request_count || 0),
        updated: shortDate(ov.ts),
        status: 'live',
        statusText: '实时写库',
        host: 'Book + Mini',
        targetTab: 'gw-usage',
      },
      {
        id: 'tbl-dispatch-acl',
        assetId: 'asset-telemetry',
        name: 'Agent 接口权限与审批注册表',
        code: 'agent_dispatch_gateway.json',
        domain: 'telemetry',
        domainLabel: 'AI 遥测',
        kind: `${agents.length || 6} Agent × ${providers.length || 41} 接口`,
        rows: providers.length || 41,
        updated: shortDate(ov.ts),
        status: 'live',
        statusText: '生效中',
        host: 'Book (20002)',
        targetTab: 'gw-mcp',
      },
    ];

    return {
      nodes,
      edges,
      catalog,
      tasks,
      summary: {
        assets: nodes.length,
        tables: catalog.length,
        totalRows: totalStockRows,
        realtimeOk: !!q.realtime_connected,
        warnCount: warnTasks.length,
        okTaskCount: auto.ok_count ?? tasks.filter((t) => t.status === 'ok').length,
        totalTaskCount: auto.total ?? tasks.length,
        cacheHit: mpToday.cache_hit_rate ?? '--',
      },
    };
  }

  function getLineageSet(edges, rootId) {
    const up = new Set();
    const down = new Set();
    if (!rootId) return { up, down };
    const qUp = [rootId];
    while (qUp.length) {
      const cur = qUp.shift();
      edges.forEach((e) => {
        if (e.to === cur && !up.has(e.from)) {
          up.add(e.from);
          qUp.push(e.from);
        }
      });
    }
    const qDown = [rootId];
    while (qDown.length) {
      const cur = qDown.shift();
      edges.forEach((e) => {
        if (e.from === cur && !down.has(e.to)) {
          down.add(e.to);
          qDown.push(e.to);
        }
      });
    }
    return { up, down };
  }

  function platformIcons(node, iconClass) {
    if (!node.platforms) return `<img class="${iconClass}" src="${esc(node.icon)}" alt="" />`;
    return `<span class="dh-platform-icons">${node.platforms.map(([name, icon]) =>
      `<img src="/assets/icons/${icon}.png" alt="${esc(name)}" title="${esc(name)}" />`).join('')}</span>`;
  }

  function renderInspector(model) {
    const node = model.nodes.find((n) => n.id === ui.selectedId) || model.nodes[0];
    if (!node) return '';
    const { up, down } = getLineageSet(model.edges, node.id);
    const upNodes = model.nodes.filter((n) => up.has(n.id));
    const downNodes = model.nodes.filter((n) => down.has(n.id));
    const relatedTables = model.catalog.filter((c) => c.assetId === node.id).slice(0, 6);

    return `
      <aside class="dh-inspector" aria-label="资产详情">
        <div class="dh-ins-head">
          ${platformIcons(node, "dh-ins-icon")}
          <div class="dh-ins-title-wrap">
            <div class="dh-ins-title">${esc(node.name)}</div>
            <div class="dh-ins-sub">${esc(node.sub)}</div>
          </div>
          <span class="dh-badge ${node.status === 'live' ? 'is-live' : node.status === 'warn' ? 'is-warn' : ''}">${esc(node.statusText)}</span>
        </div>

        <p class="dh-ins-desc">${esc(node.desc)}</p>

        <div class="dh-ins-kv">
          <div class="dh-kv-cell"><span>规模指标</span><strong class="mono">${esc(node.metric)}</strong></div>
          <div class="dh-kv-cell"><span>最近物化</span><strong class="mono">${esc(node.updated)}</strong></div>
          <div class="dh-kv-cell"><span>承载节点</span><strong>${esc(node.host)}</strong></div>
          <div class="dh-kv-cell"><span>更新策略</span><strong>${esc(node.trigger)}</strong></div>
        </div>

        <div class="dh-ins-sec">
          <div class="dh-ins-sec-title">上游血缘 (${upNodes.length})</div>
          <div class="dh-rel-list">
            ${upNodes.length
              ? upNodes.map((u) => `<button type="button" class="dh-rel-chip" data-dh-select="${esc(u.id)}"><img src="${esc(u.icon)}" alt="" /><span>${esc(u.name)}</span></button>`).join('')
              : '<span class="dh-empty-hint">顶层外部数据源</span>'}
          </div>
        </div>

        <div class="dh-ins-sec">
          <div class="dh-ins-sec-title">下游消费 (${downNodes.length})</div>
          <div class="dh-rel-list">
            ${downNodes.length
              ? downNodes.map((d) => `<button type="button" class="dh-rel-chip" data-dh-select="${esc(d.id)}"><img src="${esc(d.icon)}" alt="" /><span>${esc(d.name)}</span></button>`).join('')
              : '<span class="dh-empty-hint">终端消费出口</span>'}
          </div>
        </div>

        ${relatedTables.length ? `
          <div class="dh-ins-sec">
            <div class="dh-ins-sec-title">包含数据表 (${relatedTables.length})</div>
            <div class="dh-mini-tables">
              ${relatedTables.map((t) => `
                <div class="dh-mini-row">
                  <span class="dh-mini-name" title="${esc(t.code)}">${esc(t.name)}</span>
                  <span class="dh-mini-meta mono">${esc(fmtRows(t.rows))}</span>
                </div>
              `).join('')}
            </div>
          </div>
        ` : ''}

        <div class="dh-ins-actions">
          <button type="button" class="btn sm primary" data-dh-jump="${esc(node.targetTab || 'overview')}">
            <i data-lucide="arrow-up-right"></i>进入模块操作
          </button>
          <button type="button" class="btn sm" data-dh-refresh="1">
            <i data-lucide="refresh-cw"></i>刷新状态
          </button>
        </div>
      </aside>
    `;
  }

  function renderLineage(model) {
    const visibleNodes = ui.domain === 'all'
      ? model.nodes
      : model.nodes.filter((n) => n.domain === ui.domain);
    const visibleIds = new Set(visibleNodes.map((n) => n.id));
    if (!visibleIds.has(ui.selectedId) && visibleNodes[0]) {
      ui.selectedId = visibleNodes[0].id;
    }
    const { up, down } = getLineageSet(model.edges, ui.selectedId);
    const stages = [
      { idx: 0, title: '采集源层' },
      { idx: 1, title: '中台资产层' },
      { idx: 2, title: '服务与消费层' },
    ];

    return `
      <div class="dh-workspace">
        <div class="dh-stage-wrap">
          <div class="dh-filter-bar">
            <div class="dh-domain-pills" role="tablist" aria-label="数据域筛选">
              ${[
                ['all', '全部数据域'],
                ['content', '消息与知识库'],
                ['telemetry', 'AI 网关与遥测'],
              ].map(([k, label]) => `
                <button type="button" class="dh-pill ${ui.domain === k ? 'active' : ''}" data-dh-domain="${k}">${label}</button>
              `).join('')}
            </div>
            <div class="dh-legend">
              <span><i class="dh-dot live"></i>在线 / 已物化</span>
              <span><i class="dh-dot warn"></i>待检 / 延迟</span>
            </div>
          </div>

          <div class="dh-dag-stage" id="dh-dag-stage">
            <svg class="dh-dag-svg" aria-hidden="true"></svg>
            <div class="dh-dag-cols">
              ${stages.map((st) => {
                const colNodes = visibleNodes.filter((n) => n.stage === st.idx);
                return `
                  <div class="dh-dag-col">
                    <div class="dh-col-head">
                      <span>${st.title}</span>
                      <span class="mono">${colNodes.length}</span>
                    </div>
                    <div class="dh-col-nodes">
                      ${colNodes.map((n) => {
                        const isSel = n.id === ui.selectedId;
                        const isRel = isSel || up.has(n.id) || down.has(n.id);
                        return `
                          <button type="button"
                            class="dh-node ${isSel ? 'is-selected' : ''} ${isRel ? 'is-related' : 'is-dim'}"
                            data-dh-node="${esc(n.id)}"
                            data-node-domain="${esc(n.domain)}">
                            <div class="dh-node-top">
                              ${n.platforms ? '<i data-lucide="layers" aria-hidden="true"></i>' : platformIcons(n, "dh-node-icon")}
                              <div class="dh-node-titles">
                                <div class="dh-node-name">${esc(n.name)}</div>
                                <div class="dh-node-sub">${esc(n.sub)}</div>
                              </div>
                              <span class="dh-dot ${n.status === 'live' ? 'live' : n.status === 'warn' ? 'warn' : 'idle'}"></span>
                            </div>
                            ${n.platforms ? platformIcons(n, "dh-node-icon") : ""}
                            <div class="dh-node-foot">
                              <span class="dh-node-metric mono">${esc(n.metric)}</span>
                              <span class="dh-node-time mono">${esc(n.updated)}</span>
                            </div>
                          </button>
                        `;
                      }).join('')}
                    </div>
                  </div>
                `;
              }).join('')}
            </div>
          </div>
        </div>
        ${renderInspector(model)}
      </div>
    `;
  }

  function renderCatalog(model) {
    const kw = ui.search.trim().toLowerCase();
    const rows = model.catalog
      .filter((r) => {
        if (ui.domain !== 'all' && r.domain !== ui.domain) return false;
        if (ui.statusFilter !== 'all' && r.status !== ui.statusFilter) return false;
        if (kw && !`${r.name} ${r.code} ${r.domainLabel} ${r.kind} ${r.host}`.toLowerCase().includes(kw)) return false;
        return true;
      })
      .sort((a, b) => {
        const dir = ui.sortDir === 'asc' ? 1 : -1;
        if (ui.sortKey === 'rows') return (a.rows - b.rows) * dir;
        if (ui.sortKey === 'updated') return String(a.updated).localeCompare(String(b.updated)) * dir;
        return String(a.name).localeCompare(String(b.name), 'zh-CN') * dir;
      });

    return `
      <div class="dh-workspace">
        <div class="dh-catalog-pane">
          <div class="dh-filter-bar">
            <div class="dh-search-wrap">
              <i data-lucide="search"></i>
              <input id="dh-catalog-search" class="dh-search-input" type="text" value="${esc(ui.search)}" placeholder="搜索表名、source_id、数据域或宿主机…" />
            </div>
            <div class="dh-domain-pills">
              ${[
                ['all', '全部'],
                ['content', '消息与知识'],
                ['telemetry', 'AI 遥测'],
              ].map(([k, label]) => `
                <button type="button" class="dh-pill ${ui.domain === k ? 'active' : ''}" data-dh-domain="${k}">${label}</button>
              `).join('')}
            </div>
            <div class="dh-domain-pills">
              ${[
                ['all', '全状态'],
                ['live', '正常'],
                ['warn', '待检'],
              ].map(([k, label]) => `
                <button type="button" class="dh-pill ${ui.statusFilter === k ? 'active' : ''}" data-dh-status="${k}">${label}</button>
              `).join('')}
            </div>
          </div>

          <div class="dh-table-card">
            <table class="dh-table">
              <thead>
                <tr>
                  <th><button type="button" class="dh-th-btn" data-dh-sort="name">数据资产 / 表名</button></th>
                  <th>数据域</th>
                  <th>形态 / 复权</th>
                  <th class="num"><button type="button" class="dh-th-btn" data-dh-sort="rows">记录规模</button></th>
                  <th><button type="button" class="dh-th-btn" data-dh-sort="updated">最新日期</button></th>
                  <th>承载位置</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                ${rows.length ? rows.map((r) => `
                  <tr class="dh-tr ${r.assetId === ui.selectedId ? 'is-selected' : ''}" data-dh-select="${esc(r.assetId)}">
                    <td>
                      <div class="dh-tbl-name">${esc(r.name)}</div>
                      <div class="dh-tbl-code mono">${esc(r.code)}</div>
                    </td>
                    <td><span class="dh-domain-tag is-${esc(r.domain)}">${esc(r.domainLabel)}</span></td>
                    <td class="dh-muted">${esc(r.kind)}</td>
                    <td class="num mono">${esc(fmtRows(r.rows))}</td>
                    <td class="mono dh-muted">${esc(r.updated)}</td>
                    <td class="dh-muted">${esc(r.host)}</td>
                    <td><span class="dh-badge ${r.status === 'live' ? 'is-live' : 'is-warn'}">${esc(r.statusText)}</span></td>
                  </tr>
                `).join('') : '<tr><td colspan="7" class="dh-empty-row">没有匹配的数据资产</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>
        ${renderInspector(model)}
      </div>
    `;
  }

  function renderPipeline(model) {
    const tasks = model.tasks || [];
    const okCount = tasks.filter((t) => t.status === 'ok').length;
    const warnCount = tasks.filter((t) => t.status && t.status !== 'ok' && t.status !== 'paused').length;
    const pausedCount = tasks.filter((t) => t.status === 'paused').length;
    const eventCount = tasks.filter((t) => t.trigger_type === 'event' || t.kind === 'event').length;

    return `
      <div class="dh-pipeline-wrap">
        <div class="dh-pipe-summary">
          <div class="dh-pipe-stat"><span>运行正常</span><strong class="mono is-live">${okCount}</strong></div>
          <div class="dh-pipe-stat"><span>需关注 / 告警</span><strong class="mono ${warnCount ? 'is-warn' : ''}">${warnCount}</strong></div>
          <div class="dh-pipe-stat"><span>已暂停</span><strong class="mono">${pausedCount}</strong></div>
          <div class="dh-pipe-stat"><span>触发分布</span><strong class="mono">${eventCount} 事件 / ${tasks.length - eventCount} 定时</strong></div>
        </div>

        <div class="dh-table-card">
          <table class="dh-table">
            <thead>
              <tr>
                <th>采集 / 同步流水线</th>
                <th>触发方式</th>
                <th>宿主机</th>
                <th>周期 / 策略</th>
                <th>状态</th>
                <th class="num">操作</th>
              </tr>
            </thead>
            <tbody>
              ${tasks.length ? tasks.map((t) => {
                const st = t.status || 'ok';
                const badgeCls = st === 'ok' ? 'is-live' : st === 'paused' ? '' : 'is-warn';
                const stText = st === 'ok' ? '正常' : st === 'paused' ? '已暂停' : '异常';
                const trig = (t.trigger_type || t.kind) === 'event' ? '事件触发' : '定时调度';
                return `
                  <tr>
                    <td>
                      <div class="dh-tbl-name">${esc(t.name || t.id)}</div>
                      <div class="dh-tbl-code mono">${esc(t.id || t.command || '')}</div>
                    </td>
                    <td><span class="dh-domain-tag ${trig === '事件触发' ? 'is-telemetry' : 'is-quant'}">${trig}</span></td>
                    <td class="dh-muted">${esc(t.host === 'mini' ? 'Mac mini' : t.host === 'book' ? 'MacBook' : (t.host || '双机'))}</td>
                    <td class="mono dh-muted">${esc(t.schedule || t.interval || '--')}</td>
                    <td><span class="dh-badge ${badgeCls}">${stText}</span></td>
                    <td class="num"><button type="button" class="btn sm" data-dh-jump="automations">调度详情 ↗</button></td>
                  </tr>
                `;
              }).join('') : '<tr><td colspan="6" class="dh-empty-row">正在读取采集流水线…</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function drawLineageEdges(model) {
    const stage = document.getElementById('dh-dag-stage');
    if (!stage) return;
    const svg = stage.querySelector('.dh-dag-svg');
    if (!svg) return;

    const sRect = stage.getBoundingClientRect();
    if (!sRect.width || !sRect.height) return;
    svg.setAttribute('viewBox', `0 0 ${sRect.width.toFixed(1)} ${sRect.height.toFixed(1)}`);

    const nodeEls = new Map();
    stage.querySelectorAll('.dh-node').forEach((el) => {
      nodeEls.set(el.dataset.dhNode, el.getBoundingClientRect());
    });

    const { up, down } = getLineageSet(model.edges, ui.selectedId);
    const activeNodes = new Set([ui.selectedId, ...up, ...down]);
    const parts = [];

    model.edges.forEach((e) => {
      const r1 = nodeEls.get(e.from);
      const r2 = nodeEls.get(e.to);
      if (!r1 || !r2) return;

      let d;
      if (Math.abs(r1.left - r2.left) < 24) {
        const x1 = r1.left - sRect.left + r1.width / 2;
        const y1 = r1.bottom - sRect.top;
        const x2 = r2.left - sRect.left + r2.width / 2;
        const y2 = r2.top - sRect.top;
        d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} L ${x2.toFixed(1)} ${y2.toFixed(1)}`;
      } else {
        const x1 = r1.right - sRect.left;
        const y1 = r1.top - sRect.top + r1.height / 2;
        const x2 = r2.left - sRect.left;
        const y2 = r2.top - sRect.top + r2.height / 2;
        const dx = Math.max(36, (x2 - x1) * 0.48);
        d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(x2 - dx).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
      }
      const isLit = activeNodes.has(e.from) && activeNodes.has(e.to);
      parts.push(`<path class="dh-edge ${isLit ? 'is-lit' : 'is-dim'} is-${esc(e.domain)}" d="${d}" />`);
      if (isLit && e.active) {
        parts.push(`<circle class="dh-particle is-${esc(e.domain)}" r="2.6"><animateMotion dur="2.4s" repeatCount="indefinite" path="${d}" /></circle>`);
      }
    });

    svg.innerHTML = parts.join('');
  }

  let _lastModel = null;
  let _resizeBound = false;

  function render(ctx) {
    const model = buildDataModel(ctx || {});
    _lastModel = model;
    const s = model.summary;

    return `
      <div class="dh-page">
        <header class="dh-header">
          <div class="dh-header-left">
            <div class="dh-header-title-row">
              <i data-lucide="database" class="dh-title-icon"></i>
              <h1>数据中台</h1>
              <span class="dh-live-pill ${s.realtimeOk ? 'is-live' : 'is-warn'}">
                <i class="dh-dot ${s.realtimeOk ? 'live' : 'warn'}"></i>
                ${s.realtimeOk ? '实时采集在线' : '行情流离线'}
              </span>
            </div>
            <div class="dh-header-sub">
              ${s.assets} 个核心资产 · ${s.tables} 张数据表 · ${fmtRows(s.totalRows)} 行存量 · 缓存命中 ${esc(s.cacheHit)}%
            </div>
          </div>

          <div class="dh-header-right">
            <div class="dh-segmented" role="tablist" aria-label="数据中台视图">
              <button type="button" class="dh-seg-btn ${ui.view === 'lineage' ? 'active' : ''}" data-dh-view="lineage">
                <i data-lucide="git-branch"></i>血缘拓扑
              </button>
              <button type="button" class="dh-seg-btn ${ui.view === 'catalog' ? 'active' : ''}" data-dh-view="catalog">
                <i data-lucide="table-2"></i>数据目录
              </button>
              <button type="button" class="dh-seg-btn ${ui.view === 'pipeline' ? 'active' : ''}" data-dh-view="pipeline">
                <i data-lucide="activity"></i>采集质量
              </button>
            </div>
            <button type="button" class="btn sm" data-dh-refresh="1" title="刷新中台实时数据">
              <i data-lucide="refresh-cw"></i>刷新
            </button>
          </div>
        </header>

        <section class="dh-kpi-strip" aria-label="中台关键指标">
          <div class="dh-kpi">
            <span class="dh-kpi-label">数据资产 / 数据表</span>
            <strong class="dh-kpi-val mono">${s.assets} / ${s.tables}</strong>
            <span class="dh-kpi-sub">行情 · 因子 · 知识 · 遥测</span>
          </div>
          <div class="dh-kpi">
            <span class="dh-kpi-label">结构化行情存量</span>
            <strong class="dh-kpi-val mono">${fmtRows(s.totalRows)}</strong>
            <span class="dh-kpi-sub">Mac mini DuckDB + 实时流</span>
          </div>
          <div class="dh-kpi">
            <span class="dh-kpi-label">采集流水线健康</span>
            <strong class="dh-kpi-val mono">${s.okTaskCount} / ${s.totalTaskCount}</strong>
            <span class="dh-kpi-sub">${s.warnCount ? `${s.warnCount} 项异常待处理` : '全部运行稳定'}</span>
          </div>
          <div class="dh-kpi">
            <span class="dh-kpi-label">网关缓存命中率</span>
            <strong class="dh-kpi-val mono">${esc(s.cacheHit)}%</strong>
            <span class="dh-kpi-sub">双机模型请求实时回执</span>
          </div>
        </section>

        <div class="dh-body">
          ${ui.view === 'lineage' ? renderLineage(model) : ui.view === 'catalog' ? renderCatalog(model) : renderPipeline(model)}
        </div>
      </div>
    `;
  }

  function mount(helpers) {
    const rerender = () => {
      if (helpers && typeof helpers.rerender === 'function') helpers.rerender();
    };
    const root = document.querySelector('.dh-page');
    if (!root) return;

    root.querySelectorAll('[data-dh-view]').forEach((btn) => {
      btn.addEventListener('click', () => {
        ui.view = btn.dataset.dhView;
        rerender();
      });
    });

    root.querySelectorAll('.dh-pill[data-dh-domain]').forEach((btn) => {
      btn.addEventListener('click', () => {
        ui.domain = btn.dataset.dhDomain;
        rerender();
      });
    });

    root.querySelectorAll('[data-dh-status]').forEach((btn) => {
      btn.addEventListener('click', () => {
        ui.statusFilter = btn.dataset.dhStatus;
        rerender();
      });
    });

    root.querySelectorAll('[data-dh-node]').forEach((btn) => {
      btn.addEventListener('click', () => {
        ui.selectedId = btn.dataset.dhNode;
        rerender();
      });
    });

    root.querySelectorAll('[data-dh-select]').forEach((el) => {
      el.addEventListener('click', () => {
        ui.selectedId = el.dataset.dhSelect;
        rerender();
      });
    });

    root.querySelectorAll('[data-dh-sort]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const k = btn.dataset.dhSort;
        if (ui.sortKey === k) ui.sortDir = ui.sortDir === 'desc' ? 'asc' : 'desc';
        else { ui.sortKey = k; ui.sortDir = k === 'name' ? 'asc' : 'desc'; }
        rerender();
      });
    });

    const searchInp = document.getElementById('dh-catalog-search');
    if (searchInp) {
      searchInp.addEventListener('input', (e) => {
        ui.search = e.target.value || '';
        const pos = e.target.selectionStart;
        rerender();
        const nextInp = document.getElementById('dh-catalog-search');
        if (nextInp) {
          nextInp.focus();
          if (typeof pos === 'number') nextInp.setSelectionRange(pos, pos);
        }
      });
    }

    root.querySelectorAll('[data-dh-jump]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (helpers && typeof helpers.jumpTab === 'function') {
          helpers.jumpTab(btn.dataset.dhJump);
        }
      });
    });

    root.querySelectorAll('[data-dh-refresh]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (helpers && typeof helpers.refresh === 'function') {
          helpers.refresh();
        }
      });
    });

    if (ui.view === 'lineage' && _lastModel) {
      requestAnimationFrame(() => drawLineageEdges(_lastModel));
    }

    if (!_resizeBound) {
      _resizeBound = true;
      window.addEventListener('resize', () => {
        if (ui.view === 'lineage' && _lastModel && document.getElementById('dh-dag-stage')) {
          drawLineageEdges(_lastModel);
        }
      });
    }
  }

  window.FleetDataHub = { render, mount };
})();
