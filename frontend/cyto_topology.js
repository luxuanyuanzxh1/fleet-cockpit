/* ==========================================================================
   FleetCytoTopology — Interactive System Topology Graph
   Powered by Cytoscape.js v3.35.0 (github.com/cytoscape/cytoscape.js, MIT)
   ========================================================================== */
(function () {
  'use strict';

  const STATE_COLORS = {
    live: { bg: '#059669', border: '#10b981', glow: 'rgba(16,185,129,0.22)', text: '#047857', label: '运行中' },
    ok:   { bg: '#2563eb', border: '#3b82f6', glow: 'rgba(37,99,235,0.18)', text: '#1d4ed8', label: '正常' },
    warn: { bg: '#d97706', border: '#f59e0b', glow: 'rgba(245,158,11,0.22)', text: '#b45309', label: '告警' },
    err:  { bg: '#dc2626', border: '#ef4444', glow: 'rgba(239,68,68,0.24)', text: '#b91c1c', label: '异常' },
    off:  { bg: '#64748b', border: '#94a3b8', glow: 'rgba(100,116,139,0.12)', text: '#475569', label: '待核' },
  };

  const LANE_META = {
    'lane-ai':    { title: 'AI 与模型',   accent: '#4f46e5', yIndex: 0 },
    'lane-msg':   { title: '消息与情报', accent: '#0284c7', yIndex: 1 },
    'lane-infra': { title: '硬件与底座', accent: '#7c3aed', yIndex: 2 },
  };

  let activeCy = null;
  let currentDomain = 'all';

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function buildElements(lanes, edges) {
    const nodes = [];
    const nodeMap = new Map();
    const colSpacingX = 205;
    const rowSpacingY = 56;
    const quadrants = [
      { ox: 0,    oy: 0 },
      { ox: 960,  oy: 0 },
      { ox: 0,    oy: 435 },
      { ox: 960,  oy: 435 },
    ];

    (lanes || []).forEach((lane, lIdx) => {
      const cols = lane.cols || [];
      const laneId = lane.id || `lane-${lIdx}`;
      const laneColor = (LANE_META[laneId] && LANE_META[laneId].accent) || lane.color || '#3b82f6';
      const quad = quadrants[lIdx % quadrants.length];
      let colOffsetX = quad.ox;

      cols.forEach((col, cIdx) => {
        const items = (col || []).filter(Boolean);
        const subCols = items.length > 5 ? 2 : 1;
        const perCol = Math.ceil(items.length / subCols);
        items.forEach((n, rIdx) => {
          if (!n.id || nodeMap.has(n.id)) return;
          const st = STATE_COLORS[n.state] ? n.state : 'off';
          const shortLabel = String(n.label || n.id).replace(/\s*\([^)]*\)/g, '').slice(0, 16);
          const statusText = String(n.statusText || STATE_COLORS[st].label).slice(0, 10);
          nodeMap.set(n.id, n);
          const sc = Math.floor(rIdx / perCol);
          const sr = rIdx % perCol;
          nodes.push({
            data: {
              id: n.id,
              label: `${shortLabel}\n${statusText}`,
              shortLabel,
              statusText,
              sub: n.sub || '',
              detail: n.detail || '',
              state: st,
              lane: laneId,
              laneColor,
              tab: n.tab || '',
              inactive: Boolean(n.hidden),
              rawNode: { ...n },
            },
            position: {
              x: colOffsetX + sc * 176,
              y: quad.oy + sr * rowSpacingY,
            },
          });
        });
        colOffsetX += subCols > 1 ? 375 : colSpacingX;
      });
    });

    const cyEdges = [];
    const seenEdge = new Set();
    (edges || []).forEach((e, idx) => {
      if (!e || !nodeMap.has(e.from) || !nodeMap.has(e.to)) return;
      const key = `${e.from}->${e.to}`;
      if (seenEdge.has(key)) return;
      seenEdge.add(key);
      cyEdges.push({
        data: {
          id: `e-${idx}-${e.from}-${e.to}`,
          source: e.from,
          target: e.to,
          label: e.label || '',
          state: STATE_COLORS[e.state] ? e.state : 'off',
          lane: e.group || nodeMap.get(e.from)?.lane || 'all',
        },
      });
    });

    return { elements: [...nodes, ...cyEdges], nodeMap };
  }

  function buildStylesheet(dark) {
    const nodeBg = dark ? '#131b2b' : '#ffffff';
    const nodeText = dark ? '#f1f5f9' : '#0f172a';
    const edgeDefault = dark ? '#334155' : '#cbd5e1';

    return [
      {
        selector: 'node',
        style: {
          shape: 'round-rectangle',
          width: 158,
          height: 44,
          'background-color': nodeBg,
          'border-width': 1.8,
          'border-color': (ele) => (STATE_COLORS[ele.data('state')] || STATE_COLORS.off).border,
          label: 'data(label)',
          'text-wrap': 'wrap',
          'text-max-width': '144px',
          'text-valign': 'center',
          'text-halign': 'center',
          'font-family': '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif',
          'font-size': 11,
          'font-weight': 600,
          'line-height': 1.32,
          color: nodeText,
          'overlay-padding': 4,
          'transition-property': 'opacity, border-width, border-color, background-color',
          'transition-duration': '160ms',
        },
      },
      {
        selector: 'node[state = "live"]',
        style: {
          'border-width': 2.2,
          'background-color': dark ? '#0b2620' : '#ecfdf5',
        },
      },
      {
        selector: 'node[state = "warn"]',
        style: {
          'border-width': 2.2,
          'background-color': dark ? '#2a1f0c' : '#fffbeb',
        },
      },
      {
        selector: 'node[state = "err"]',
        style: {
          'border-width': 2.5,
          'background-color': dark ? '#2c1015' : '#fef2f2',
        },
      },
      {
        selector: 'edge',
        style: {
          width: 1.6,
          'curve-style': 'bezier',
          'target-arrow-shape': 'triangle',
          'arrow-scale': 0.8,
          'line-color': edgeDefault,
          'target-arrow-color': edgeDefault,
          opacity: 0.78,
          'transition-property': 'opacity, line-color, width',
          'transition-duration': '160ms',
        },
      },
      {
        selector: 'edge[state = "live"], edge[state = "ok"]',
        style: {
          'line-color': '#10b981',
          'target-arrow-color': '#10b981',
          width: 2,
          opacity: 0.88,
        },
      },
      {
        selector: 'edge[state = "warn"]',
        style: {
          'line-color': '#f59e0b',
          'target-arrow-color': '#f59e0b',
          'line-style': 'dashed',
          width: 2,
        },
      },
      {
        selector: 'edge[state = "err"]',
        style: {
          'line-color': '#ef4444',
          'target-arrow-color': '#ef4444',
          'line-style': 'dashed',
          width: 2.3,
        },
      },
      {
        selector: '.faded',
        style: { opacity: 0.14 },
      },
      {
        selector: '.highlighted',
        style: {
          opacity: 1,
          'border-width': 3,
          'z-index': 20,
        },
      },
      {
        selector: 'edge.highlighted',
        style: {
          opacity: 1,
          width: 2.8,
          'z-index': 20,
        },
      },
    ];
  }

  function mount(hostEl, cfg) {
    if (!hostEl || typeof window.cytoscape !== 'function') return null;
    const parent = hostEl.parentElement;
    if (!parent) return null;

    if (activeCy) {
      try { activeCy.destroy(); } catch (_) {}
      activeCy = null;
    }

    let wrapper = parent.querySelector('#cyto-topo-shell');
    if (wrapper) wrapper.remove();

    const { elements, nodeMap } = buildElements(cfg.lanes || [], cfg.edges || []);
    const totals = { ok: '在线', warn: '告警', err: '异常', off: '待核' };

    wrapper = document.createElement('div');
    wrapper.id = 'cyto-topo-shell';
    wrapper.className = 'cyto-shell';
    wrapper.innerHTML = `
      <div class="cyto-toolbar">
        <div class="cyto-filters" role="group" aria-label="拓扑板块筛选">
          <button type="button" class="cyto-pill ${currentDomain === 'all' ? 'active' : ''}" data-cy-filter="all">全部 (${nodeMap.size})</button>
          <button type="button" class="cyto-pill ${currentDomain === 'lane-ai' ? 'active' : ''}" data-cy-filter="lane-ai">AI 与模型</button>
          <button type="button" class="cyto-pill ${currentDomain === 'lane-msg' ? 'active' : ''}" data-cy-filter="lane-msg">消息与情报</button>
          <button type="button" class="cyto-pill ${currentDomain === 'lane-infra' ? 'active' : ''}" data-cy-filter="lane-infra">硬件与底座</button>
          <button type="button" class="cyto-pill ${currentDomain === 'abnormal' ? 'active' : ''}" data-cy-filter="abnormal">异常</button>
        </div>
        <div class="cyto-controls">
          <button type="button" class="cyto-tool-btn" id="cyto-fit" title="自适应缩放">适配</button>
          <button type="button" class="cyto-tool-btn" id="cyto-zoom-in" title="放大">+</button>
          <button type="button" class="cyto-tool-btn" id="cyto-zoom-out" title="缩小">−</button>
        </div>
      </div>
      <div class="cyto-stage-wrap" id="cyto-stage-wrap">
        <div class="cyto-empty" role="status" hidden>暂无匹配节点</div>
        <div class="cyto-canvas" id="cyto-canvas" aria-label="系统交互拓扑图"></div>
        <div class="cyto-inspector hidden" id="cyto-inspector"></div>
        <div class="cyto-legend">
          ${Object.keys(totals).map(k => `<span><i class="cyto-dot ${k === 'ok' ? 'live' : k}"></i><span data-cy-count="${k}"></span></span>`).join('')}
          <span class="cyto-engine-tag">滚轮缩放 · 点击查看上下游</span>
        </div>
      </div>
    `;

    parent.insertBefore(wrapper, hostEl);
    hostEl.style.display = 'none';

    const canvasEl = wrapper.querySelector('#cyto-canvas');
    const inspectorEl = wrapper.querySelector('#cyto-inspector');

    const cy = window.cytoscape({
      container: canvasEl,
      elements,
      style: buildStylesheet(isDark()),
      layout: { name: 'preset', padding: 28, fit: true },
      minZoom: 0.12,
      maxZoom: 2.2,
      wheelSensitivity: 0.22,
    });
    activeCy = cy;

    const abnormal = s => s === 'err' || s === 'warn';
    const edgeByPair = new Map();
    cy.edges().forEach(edge => edgeByPair.set(`${edge.data('source')}->${edge.data('target')}`, edge));
    function updateCounts() {
      const counts = { ok: 0, warn: 0, err: 0, off: 0 };
      const active = cy.nodes().filter(node => !node.data('inactive'));
      active.forEach(node => {
        const state = node.data('state');
        counts[state === 'live' ? 'ok' : state]++;
      });
      for (const [key, title] of Object.entries(totals)) {
        wrapper.querySelector(`[data-cy-count="${key}"]`).textContent = `${title} ${counts[key]}`;
      }
      wrapper.querySelector('[data-cy-filter="all"]').textContent = `全部 (${active.length})`;
      wrapper.querySelector('[data-cy-filter="abnormal"]').textContent = `异常 (${counts.err + counts.warn})`;
    }

    function applyFilter(domain, fit = true) {
      currentDomain = domain;
      wrapper.querySelectorAll('[data-cy-filter]').forEach((b) => {
        b.classList.toggle('active', b.dataset.cyFilter === domain);
        b.setAttribute('aria-pressed', String(b.dataset.cyFilter === domain));
      });
      const nodes = cy.nodes().filter(n => !n.data('inactive'));
      let visible = nodes;
      if (domain === 'abnormal') {
        const matched = nodes.filter(n => abnormal(n.data('state')));
        visible = matched.closedNeighborhood().nodes().intersection(nodes);
      } else if (domain !== 'all') {
        visible = nodes.filter(n => n.data('lane') === domain);
      }
      cy.batch(() => {
        cy.elements().style('display', 'none');
        visible.union(visible.edgesWith(visible)).style('display', 'element');
      });
      wrapper.querySelector('.cyto-empty').hidden = Boolean(visible.length);
      if (fit && visible.length) cy.fit(visible, 28);
      if (fit || !visible.getElementById(inspectorEl.dataset.nodeId || '').length) {
        cy.elements().removeClass('faded highlighted');
        inspectorEl.classList.add('hidden');
      }
    }
    updateCounts();
    applyFilter(currentDomain);

    function updateInspector(node) {
      const raw = node.data('rawNode');
      const state = node.data('state');
      const st = STATE_COLORS[state] || STATE_COLORS.off;
      inspectorEl.querySelector('.cyto-dot').className = `cyto-dot ${state}`;
      inspectorEl.querySelector('strong').textContent = raw.label || node.data('shortLabel');
      const status = inspectorEl.querySelector('.cyto-insp-badge');
      status.textContent = node.data('statusText');
      status.style.color = isDark() ? st.border : st.text;
      const sub = inspectorEl.querySelector('.cyto-insp-sub');
      sub.textContent = raw.sub || '';
      sub.hidden = !raw.sub;
      inspectorEl.querySelector('#cyto-act-jump').hidden = !raw.tab;
    }

    cy.on('tap', 'node', (evt) => {
      const node = evt.target;
      const hood = node.closedNeighborhood();
      cy.elements().addClass('faded').removeClass('highlighted');
      hood.removeClass('faded').addClass('highlighted');
      inspectorEl.dataset.nodeId = node.id();
      inspectorEl.innerHTML = `
        <div class="cyto-insp-head">
          <span class="cyto-dot"></span>
          <strong></strong>
          <span class="cyto-insp-badge"></span>
        </div>
        <div class="cyto-insp-sub"></div>
        <div class="cyto-insp-actions">
          <button type="button" class="btn xs primary" id="cyto-act-detail">查看详情</button>
          <button type="button" class="btn xs" id="cyto-act-jump">进入模块</button>
          <button type="button" class="btn xs" id="cyto-act-clear">清除高亮</button>
        </div>
      `;
      updateInspector(node);
      inspectorEl.classList.remove('hidden');
      inspectorEl.querySelector('#cyto-act-detail').onclick = () => cfg.onMonitor?.(node.data('rawNode'));
      inspectorEl.querySelector('#cyto-act-jump').onclick = () => cfg.onJump?.(node.data('rawNode').tab);
      inspectorEl.querySelector('#cyto-act-clear').onclick = () => {
        cy.elements().removeClass('faded highlighted');
        inspectorEl.classList.add('hidden');
      };
    });

    cy.on('tap', (evt) => {
      if (evt.target === cy) {
        cy.elements().removeClass('faded highlighted');
        inspectorEl.classList.add('hidden');
      }
    });

    wrapper.querySelectorAll('[data-cy-filter]').forEach((btn) => {
      btn.onclick = () => applyFilter(btn.dataset.cyFilter);
    });

    const btnFit = wrapper.querySelector('#cyto-fit');
    if (btnFit) btnFit.onclick = () => cy.fit(cy.elements(':visible'), 28);
    const btnIn = wrapper.querySelector('#cyto-zoom-in');
    if (btnIn) btnIn.onclick = () => cy.zoom({ level: cy.zoom() * 1.22, renderedPosition: { x: canvasEl.clientWidth / 2, y: canvasEl.clientHeight / 2 } });
    const btnOut = wrapper.querySelector('#cyto-zoom-out');
    if (btnOut) btnOut.onclick = () => cy.zoom({ level: cy.zoom() * 0.82, renderedPosition: { x: canvasEl.clientWidth / 2, y: canvasEl.clientHeight / 2 } });

    return {
      cy,
      updateNodes(patches, edges = []) {
        if (activeCy !== cy) return;
        let membership = false;
        let changed = false;
        cy.batch(() => {
          for (const patch of patches) {
            const node = cy.getElementById(patch.id);
            if (!node.length || !node.isNode()) continue;
            const old = node.data();
            const raw = { ...old.rawNode, ...patch };
            const state = Object.hasOwn(STATE_COLORS, raw.state) ? raw.state : 'off';
            const statusText = String(raw.statusText || STATE_COLORS[state].label).slice(0, 10);
            const inactive = Boolean(raw.hidden);
            if (state === old.state && inactive === old.inactive && statusText === old.statusText &&
                raw.sub === old.rawNode.sub && raw.detail === old.rawNode.detail) continue;
            membership ||= old.inactive !== inactive ||
              (currentDomain === 'abnormal' && abnormal(old.state) !== abnormal(state));
            changed ||= old.state !== state || old.inactive !== inactive;
            node.data({ state, inactive, statusText, rawNode: raw, label: `${old.shortLabel}\n${statusText}` });
            if (!inspectorEl.classList.contains('hidden') && inspectorEl.dataset.nodeId === patch.id) updateInspector(node);
          }
          for (const patch of edges) {
            const edge = edgeByPair.get(`${patch.from}->${patch.to}`);
            if (!edge) continue;
            const state = Object.hasOwn(STATE_COLORS, patch.state) ? patch.state : 'off';
            if (state !== edge.data('state')) edge.data('state', state);
            if (typeof patch.label === 'string' && patch.label !== edge.data('label')) edge.data('label', patch.label);
          }
        });
        if (changed) updateCounts();
        if (membership) applyFilter(currentDomain, currentDomain === 'abnormal');
      },
      refreshTheme() {
        if (activeCy) activeCy.style(buildStylesheet(isDark()));
      },
      destroy() {
        try { cy.destroy(); } catch (_) {}
        if (activeCy === cy) activeCy = null;
        wrapper.remove();
        hostEl.style.display = '';
      },
    };
  }

  window.FleetCytoTopology = { mount };
})();
