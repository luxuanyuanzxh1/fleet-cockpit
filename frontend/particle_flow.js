(() => {
  'use strict';

  const INSTANCES = new Set();

  function esc(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function cubicPoint(p0, p1, p2, p3, t) {
    const mt = 1 - t;
    const mt2 = mt * mt;
    const t2 = t * t;
    return {
      x: mt2 * mt * p0.x + 3 * mt2 * t * p1.x + 3 * mt * t2 * p2.x + t2 * t * p3.x,
      y: mt2 * mt * p0.y + 3 * mt2 * t * p1.y + 3 * mt * t2 * p2.y + t2 * t * p3.y,
    };
  }

  const STATUS_COLOR = {
    ok: '#10b981',
    live: '#4f46e5',
    info: '#0ea5e9',
    warn: '#f59e0b',
    err: '#ef4444',
    off: '#94a3b8',
  };

  const CONNECTIVITY_LABEL = {
    ok: '可联通',
    live: '调用中',
    warn: '降级',
    err: '阻断',
    off: '未验证',
  };

  /**
   * Zero-orb, multi-column End-to-End Directed Particle Flow Engine.
   * Config:
   *   columns: [{ id, title, sub, nodes: [{ id, label, sub, icon, state('ok'|'live'|'warn'|'err'|'off'), statusText, badge, group, detail, action }] }]
   *   edges:   [{ from, to, label, state('ok'|'live'|'warn'|'err'|'off'), color, weight, group }]
   *   filters: [{ id, label }]  (optional)
   *   onSelect(node, connectedEdges)
   */
  const collapsedLanes = new Map();

  function mountEndToEndFlow(container, config) {
    if (!container || !config) return null;
    const lanes = config.lanes || null;
    const laneScope = container.id || '';
    const laneCollapsed = (id) => collapsedLanes.get(laneScope)?.has(id) || false;
    const columns = config.columns || [];
    const colHeaders = config.colHeaders || (columns.map((c) => ({ title: c.title, sub: c.sub })));
    const allEdges = (config.edges || []).filter((e) => e && e.from && e.to);
    const filters = config.filters || [];
    const onSelect = typeof config.onSelect === 'function' ? config.onSelect : null;
    const healthItems = lanes
      ? lanes.flatMap((lane) => (lane.healthItems || []).map((item) => ({ ...item, laneId: lane.id })))
      : [];
    const healthById = new Map(healthItems.map((item) => [item.id, item]));
    const colCount = Math.max(
      2,
      lanes
        ? Math.max(0, ...lanes.map((lane) => (lane.cols || []).length))
        : (colHeaders.length || columns.length || 4),
    );

    const nodeMap = new Map();
    const nodeColIdx = new Map();
    const nodeLaneId = new Map();
    if (lanes) {
      lanes.forEach((ln) => {
        (ln.cols || []).forEach((colNodes, cIdx) => {
          (colNodes || []).forEach((n) => {
            nodeMap.set(n.id, n);
            nodeColIdx.set(n.id, cIdx);
            nodeLaneId.set(n.id, ln.id);
          });
        });
      });
    } else {
      columns.forEach((col, cIdx) => {
        (col.nodes || []).forEach((n) => {
          nodeMap.set(n.id, n);
          nodeColIdx.set(n.id, cIdx);
        });
      });
    }

    let activeFilter = config.defaultFilter || 'all';
    let searchKw = '';
    let hoverNodeId = null;
    let lockedNodeId = null;
    let activeHealthItem = null;
    let rafId = 0;
    let disposed = false;
    let visible = !('IntersectionObserver' in window);
    let geometryDirty = true;
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)');

    function nodeIsHidden(id) {
      return Boolean(nodeMap.get(id)?.hidden);
    }

    function visibleEdges() {
      const edges = activeFilter === 'all'
        ? allEdges
        : activeFilter === 'abnormal'
          ? allEdges.filter((e) => e.state === 'err' || e.state === 'warn' || nodeMap.get(e.from)?.state === 'err' || nodeMap.get(e.to)?.state === 'err' || nodeMap.get(e.from)?.state === 'warn' || nodeMap.get(e.to)?.state === 'warn')
          : allEdges.filter((e) => {
            if (e.group === activeFilter || (Array.isArray(e.groups) && e.groups.includes(activeFilter))) return true;
            if (lanes && (nodeLaneId.get(e.from) === activeFilter || nodeLaneId.get(e.to) === activeFilter)) return true;
            return false;
          });
      return edges.filter((e) => !nodeIsHidden(e.from) && !nodeIsHidden(e.to));
    }

    // Upstream + downstream BFS along directed edges so hovering/clicking a node highlights its FULL end-to-end chain
    function traceChain(seedId, edges) {
      const nodes = new Set([seedId]);
      const edgeIdxs = new Set();
      // Forward pass
      const qFwd = [seedId];
      while (qFwd.length) {
        const cur = qFwd.shift();
        edges.forEach((e, i) => {
          if (e.from === cur) {
            edgeIdxs.add(i);
            if (!nodes.has(e.to)) {
              nodes.add(e.to);
              qFwd.push(e.to);
            }
          }
        });
      }
      // Backward pass
      const qBwd = [seedId];
      while (qBwd.length) {
        const cur = qBwd.shift();
        edges.forEach((e, i) => {
          if (e.to === cur) {
            edgeIdxs.add(i);
            if (!nodes.has(e.from)) {
              nodes.add(e.from);
              qBwd.push(e.from);
            }
          }
        });
      }
      return { nodes, edgeIdxs };
    }

    function connectivitySummaryHtml() {
      const currentItems = [...healthById.values()];
      if (!currentItems.length) return '';
      const states = ['ok', 'live', 'warn', 'err', 'off'];
      const counts = Object.fromEntries(states.map((state) => [
        state,
        currentItems.filter((item) => (item.state || 'off') === state).length,
      ]));
      return `
        <div class="e2e-health-summary" aria-label="全系统联通状态汇总">
          <span class="e2e-health-summary-title">联通状态</span>
          ${states.filter((state) => counts[state] > 0).map((state) => `
            <span class="e2e-summary-chip st-${state}">
              <i></i>${CONNECTIVITY_LABEL[state]} <strong>${counts[state]}</strong>
            </span>
          `).join('')}
          <span class="e2e-health-summary-note">未知不冒充已联通</span>
        </div>
      `;
    }

    const filterHtml = filters.length ? `
      <div class="e2e-toolbar">
        <div class="e2e-filters">
          ${filters.map((f) => `<button type="button" class="e2e-fbtn ${f.id === activeFilter ? 'active' : ''}" data-e2e-filter="${esc(f.id)}">${esc(f.label)}</button>`).join('')}
          <input type="text" class="e2e-search" id="e2e-node-search" placeholder="搜索软件/硬件/模型…" autocomplete="off" />
        </div>
        <div class="e2e-toolbar-meta">
          <div class="e2e-legend">
            <span><i style="background:#4f46e5"></i>真实调用中</span>
            <span><i style="background:#10b981"></i>已观测可联通</span>
            <span><i style="background:#f59e0b"></i>降级/上次失败</span>
            <span><i style="background:#ef4444"></i>明确阻断</span>
            <span><i style="background:#94a3b8"></i>尚未验证</span>
          </div>
        </div>
      </div>
    ` : '';

    function renderNodeBtn(n) {
      const st = n.state || 'ok';
      const dotCol = STATUS_COLOR[st] || STATUS_COLOR.ok;
      const routeGlyph = n.routeGlyph
        ? `<span class="e2e-route-glyph st-${esc(st)}" aria-hidden="true">${st === 'err' ? '×' : st === 'warn' ? '!' : ''}</span>`
        : '';
      return `
        <button type="button" class="e2e-node st-${esc(st)}" data-node-id="${esc(n.id)}" title="${esc(n.detail || n.sub || n.label)}"${n.hidden ? ' hidden' : ''}>
          <span class="e2e-st-bar" style="background:${dotCol}"></span>
          ${routeGlyph}
          <span class="e2e-ico-wrap">
            ${n.icon ? `<img class="e2e-ico" src="${esc(n.icon)}" alt="" onerror="this.style.display='none'" />` : `<span class="pf-dot" style="background:${dotCol}"></span>`}
            ${st === 'live' || st === 'err' ? `<span class="e2e-pulse-dot st-${esc(st)}"></span>` : ''}
          </span>
          <span class="e2e-node-body">
            <span class="e2e-node-top">
              <span class="e2e-node-title">${esc(n.label)}</span>
              ${n.statusText ? `<span class="e2e-st-pill st-${esc(st)}">${esc(n.statusText)}</span>` : ''}
            </span>
            ${n.sub ? `<span class="e2e-node-sub mono">${esc(n.sub)}</span>` : ''}
          </span>
        </button>
      `;
    }

    function renderHealthItem(item) {
      const st = item.state || 'off';
      const tab = item.tab ? ` data-health-tab="${esc(item.tab)}"` : '';
      const edgeFrom = item.edgeFrom ? ` data-health-from="${esc(item.edgeFrom)}"` : '';
      const edgeTo = item.edgeTo ? ` data-health-to="${esc(item.edgeTo)}"` : '';
      const meta = item.meta ? ` · ${esc(item.meta)}` : '';
      return `
        <button type="button" class="e2e-conn-item st-${esc(st)}" data-health-id="${esc(item.id || '')}"${tab}${edgeFrom}${edgeTo}
          aria-label="${esc(`${item.label}：${item.statusText || CONNECTIVITY_LABEL[st]}`)}"
          title="${esc(item.detail || item.statusText || item.label)}">
          <span class="e2e-conn-dot"></span>
          <span class="e2e-conn-copy">
            <strong>${esc(item.label)}</strong>
            <small>${esc(item.statusText || item.sub || CONNECTIVITY_LABEL[st])}${meta}</small>
          </span>
        </button>
      `;
    }

    function renderConnectivity(ln) {
      return '';
    }

    const stageInnerHtml = lanes ? `
      <div class="e2e-lanes-stack">
        ${lanes.map((ln) => `
          <div class="e2e-lane-band${laneCollapsed(ln.id) ? ' is-collapsed' : ''}" data-lane-band="${esc(ln.id)}">
            <div class="e2e-lane-head">
              <div class="e2e-lane-tag" style="border-left-color:${esc(ln.color || '#4f46e5')}">
                <span class="e2e-lane-name">${esc(ln.title)}</span>
                ${ln.sub ? `<span class="e2e-lane-sub">${esc(ln.sub)}</span>` : ''}
              </div>
              <div class="e2e-lane-right">
                ${ln.stat ? `<span class="e2e-st-pill st-${esc(ln.statTone || 'ok')}">${esc(ln.stat)}</span>` : ''}
                ${typeof config.onAddNode === 'function' ? `<button type="button" class="e2e-lane-add" data-lane-add="${esc(ln.id)}" title="在此板块接入新数据源、模型、设备或任务">+ 接入</button>` : ''}
                ${ln.actionLabel ? `<button type="button" class="e2e-lane-action" data-lane-action-tab="${esc(ln.actionTab || '')}" aria-label="${esc(ln.actionLabel)}">${esc(ln.actionLabel)}</button>` : ''}
                <button type="button" class="e2e-collapse-btn" data-lane-toggle="${esc(ln.id)}" aria-expanded="${!laneCollapsed(ln.id)}">${laneCollapsed(ln.id) ? '展开' : '收起'}</button>
              </div>
            </div>
            ${ln.legend ? `<p class="e2e-lane-legend">${esc(ln.legend)}</p>` : ''}
            <div class="e2e-cols" style="grid-template-columns:repeat(${Math.max(2, (ln.cols || []).length)}, minmax(168px, 1fr))">
              ${(ln.cols || []).map((colNodes, index) => `
                <div class="e2e-col-list">
                  ${ln.headings?.[index] ? `<h3 class="e2e-lane-stage-title"><span>${index + 1}</span>${esc(ln.headings[index])}</h3>` : ''}
                  ${(colNodes || []).map(renderNodeBtn).join('')}
                </div>
              `).join('')}
            </div>
            ${renderConnectivity(ln)}
          </div>
        `).join('')}
      </div>
    ` : `
      <div class="e2e-cols" style="grid-template-columns:repeat(${colCount}, minmax(168px, 1fr))">
        ${columns.map((col) => `
          <div class="e2e-col" data-col="${esc(col.id)}">
            <div class="e2e-col-head">
              <span class="e2e-col-title">${esc(col.title)}</span>
              ${col.sub ? `<span class="e2e-col-sub">${esc(col.sub)}</span>` : ''}
            </div>
            <div class="e2e-col-list">
              ${(col.nodes || []).map(renderNodeBtn).join('')}
            </div>
          </div>
        `).join('')}
      </div>
    `;

    container.innerHTML = `
      <div class="e2e-shell">
        ${filterHtml}
        <div class="e2e-stage">
          <svg class="e2e-svg" aria-hidden="true"></svg>
          <canvas class="e2e-canvas" aria-hidden="true"></canvas>
          ${stageInnerHtml}
          <canvas class="e2e-label-canvas" aria-hidden="true"></canvas>
        </div>
        <div class="e2e-inspector" id="e2e-inspector-bar">
          <span class="muted-sm">悬停高亮整条「来源 → 加工 → 中转 → 去向」粒子流 · 点击任意节点直接打开实时监测面板</span>
        </div>
      </div>
    `;

    const stage = container.querySelector('.e2e-stage');
    const svgEl = container.querySelector('.e2e-svg');
    const canvas = container.querySelector('.e2e-canvas');
    const ctx = canvas.getContext('2d');
    const labelCanvas = container.querySelector('.e2e-label-canvas');
    const lctx = labelCanvas ? labelCanvas.getContext('2d') : ctx;
    const inspector = container.querySelector('.e2e-inspector');
    const layout = stage.querySelector('.e2e-lanes-stack, .e2e-cols');
    const nodeEls = new Map();
    container.querySelectorAll('.e2e-node').forEach((el) => {
      nodeEls.set(el.dataset.nodeId, el);
    });

    function healthItemFromElement(el) {
      return healthById.get(el.dataset.healthId) || {
        id: el.dataset.healthId || '',
        label: el.querySelector('strong')?.textContent || '联通线路',
        state: [...el.classList].find((name) => name.startsWith('st-'))?.slice(3) || 'off',
        statusText: el.querySelector('small')?.textContent || '',
        detail: el.title || '',
        edgeFrom: el.dataset.healthFrom || '',
        edgeTo: el.dataset.healthTo || '',
        tab: el.dataset.healthTab || '',
      };
    }

    function edgeMatchesHealth(edge, item) {
      if (!item) return false;
      return Boolean(
        (item.edgeFrom && item.edgeTo && edge.from === item.edgeFrom && edge.to === item.edgeTo)
        || (item.edgeFrom && !item.edgeTo && edge.from === item.edgeFrom)
        || (!item.edgeFrom && item.edgeTo && edge.to === item.edgeTo)
      );
    }

    function bindHealthButtons() {
      container.querySelectorAll('[data-health-id]').forEach((el) => {
        const item = healthItemFromElement(el);
        const activate = () => {
          activeHealthItem = item;
          renderHealthInspector(item);
          queueFrame();
        };
        const clear = () => {
          if (activeHealthItem?.id === item.id) {
            activeHealthItem = null;
            renderInspector(lockedNodeId);
            queueFrame();
          }
        };
        el.onmouseenter = activate;
        el.onfocus = activate;
        el.onmouseleave = clear;
        el.onblur = clear;
        el.onclick = () => {
          activate();
          if (item.tab && typeof config.onJump === 'function') config.onJump(item.tab);
        };
      });
    }
    bindHealthButtons();

    let width = 900;
    let height = 320;
    let dpr = Math.min(window.devicePixelRatio || 1, 3);
    let origin;
    let svgDirty = true;
    const nodeRects = new Map();

    function queueFrame() {
      if (visible && !disposed && !document.hidden && !rafId) rafId = requestAnimationFrame(drawFrame);
    }

    function geometryChanged() {
      geometryDirty = true;
      svgDirty = true;
      queueFrame();
    }

    // Seed particles per edge
    const edgeParticles = new Map();
    function seedParticles() {
      edgeParticles.clear();
      allEdges.forEach((e, idx) => {
        const isStopped = e.state === 'off' || e.state === 'err';
        const count = isStopped ? 0 : Math.max(1, Math.min(6, Number(e.weight || (e.state === 'live' ? 4 : e.state === 'warn' ? 2 : 3))));
        const list = [];
        for (let k = 0; k < count; k++) {
          list.push({
            t: (k / count) + Math.random() * 0.14,
            speed: (e.state === 'warn' ? 0.0038 : e.state === 'live' ? 0.0072 : 0.0052) + Math.random() * 0.0018,
            size: e.state === 'live' ? 2.7 : e.state === 'warn' ? 1.9 : 2.1,
          });
        }
        edgeParticles.set(idx, list);
      });
    }
    seedParticles();

    function syncSize() {
      if (!stage || disposed) return;
      const rect = stage.getBoundingClientRect();
      width = Math.max(360, Math.round(rect.width), layout.offsetLeft + layout.offsetWidth);
      height = Math.max(220, Math.round(rect.height));
      origin = { left: rect.left - stage.scrollLeft, top: rect.top - stage.scrollTop };
      nodeRects.clear();
      nodeEls.forEach((node, id) => nodeRects.set(id, node.getBoundingClientRect()));
      dpr = Math.min(window.devicePixelRatio || 1, 3);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (labelCanvas) {
        labelCanvas.width = Math.round(width * dpr);
        labelCanvas.height = Math.round(height * dpr);
        labelCanvas.style.width = `${width}px`;
        labelCanvas.style.height = `${height}px`;
        lctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      }
      if (svgEl) {
        svgEl.setAttribute('width', String(width));
        svgEl.setAttribute('height', String(height));
        svgEl.setAttribute('viewBox', `0 0 ${width} ${height}`);
        svgEl.style.width = `${width}px`;
        svgEl.style.height = `${height}px`;
      }
      svgDirty = true;
    }

    function renderSvgTracks(edges, chain, healthFocus) {
      if (!svgEl) return;
      const parts = [];
      edges.forEach((e, idx) => {
        const curve = getEdgeCurve(e, origin);
        if (!curve) return;
        const [p0, p1, p2, p3] = curve;
        const isHealthEdge = edgeMatchesHealth(e, healthFocus);
        const inChain = !chain || chain.edgeIdxs.has(idx) || isHealthEdge;
        const isOff = e.state === 'off';
        const isErr = e.state === 'err';
        const col = e.color || STATUS_COLOR[e.state || 'ok'] || STATUS_COLOR.ok;
        const sw = isHealthEdge ? 2.6 : chain && inChain ? 2 : (e.state === 'live' ? 1.75 : isErr ? 1.5 : 1.25);
        const op = !inChain ? 0.09 : isOff ? 0.34 : isHealthEdge ? 0.95 : chain ? 0.85 : (e.state === 'live' ? 0.72 : 0.48);
        const dash = (isOff || isErr || e.state === 'warn') ? ' stroke-dasharray="4 4"' : '';
        const d = `M ${p0.x.toFixed(1)} ${p0.y.toFixed(1)} C ${p1.x.toFixed(1)} ${p1.y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}, ${p3.x.toFixed(1)} ${p3.y.toFixed(1)}`;
        parts.push(`<path d="${d}" fill="none" stroke="${col}" stroke-width="${sw}" stroke-linecap="round" opacity="${op}"${dash} />`);
        if (inChain && !isOff) {
          const pre = cubicPoint(p0, p1, p2, p3, 0.94);
          const ang = Math.atan2(p3.y - pre.y, p3.x - pre.x);
          const al = 5.5;
          const x1 = (p3.x - al * Math.cos(ang - 0.45)).toFixed(1);
          const y1 = (p3.y - al * Math.sin(ang - 0.45)).toFixed(1);
          const x2 = (p3.x - al * Math.cos(ang + 0.45)).toFixed(1);
          const y2 = (p3.y - al * Math.sin(ang + 0.45)).toFixed(1);
          parts.push(`<polygon points="${p3.x.toFixed(1)},${p3.y.toFixed(1)} ${x1},${y1} ${x2},${y2}" fill="${col}" opacity="${chain ? 0.9 : 0.58}" />`);
        }
      });
      svgEl.innerHTML = parts.join('');
      svgDirty = false;
    }

    function updateNodeHighlightClasses(focusId, edges) {
      const kw = (searchKw || '').trim().toLowerCase();
      svgDirty = true;
      if (lanes) {
        container.querySelectorAll('[data-lane-band]').forEach((el) => {
          const lid = el.dataset.laneBand;
          const hideLane = activeFilter !== 'all' && activeFilter !== 'abnormal' && lid !== activeFilter;
          if (el.classList.contains('hidden') !== hideLane) {
            el.classList.toggle('hidden', hideLane);
            geometryChanged();
          }
        });
      }
      queueFrame();
      if (!focusId) {
        const visNodes = new Set();
        if (activeFilter !== 'all') {
          edges.forEach((e) => { visNodes.add(e.from); visNodes.add(e.to); });
          if (activeFilter === 'abnormal') {
            nodeMap.forEach((n, id) => { if (n.state === 'err' || n.state === 'warn') visNodes.add(id); });
          }
        }
        nodeEls.forEach((el, id) => {
          const n = nodeMap.get(id) || {};
          const kwMiss = kw && !`${n.label || ''} ${n.sub || ''} ${n.detail || ''} ${n.statusText || ''}`.toLowerCase().includes(kw);
          el.classList.remove('is-focus', 'is-chain');
          el.classList.toggle('is-dim', Boolean(kwMiss || (activeFilter !== 'all' && !visNodes.has(id))));
        });
        return null;
      }
      const chain = traceChain(focusId, edges);
      nodeEls.forEach((el, id) => {
        el.classList.toggle('is-focus', id === focusId);
        el.classList.toggle('is-chain', id !== focusId && chain.nodes.has(id));
        el.classList.toggle('is-dim', !chain.nodes.has(id));
      });
      return chain;
    }

    function renderInspector(nodeId) {
      if (!inspector) return;
      if (!nodeId || !nodeMap.has(nodeId)) {
        inspector.innerHTML = `<span class="muted-sm">悬停任意节点高亮完整端到端流向，点击锁定链路查看上下游关系或直达操作</span>`;
        return;
      }
      const n = nodeMap.get(nodeId);
      const edges = visibleEdges();
      const inc = edges.filter((e) => e.to === nodeId);
      const out = edges.filter((e) => e.from === nodeId);
      const inTxt = inc.map((e) => `${nodeMap.get(e.from)?.label || e.from}${e.label ? `(${e.label})` : ''}`).join('、') || '源头入口';
      const outTxt = out.map((e) => `${nodeMap.get(e.to)?.label || e.to}${e.label ? `(${e.label})` : ''}`).join('、') || '最终落盘/终端';
      inspector.innerHTML = `
        <div class="e2e-insp-main">
          <span class="e2e-st-pill st-${esc(n.state || 'ok')}">${esc(n.statusText || '在线')}</span>
          <strong>${esc(n.label)}</strong>
          ${n.detail ? `<span class="muted-sm">${esc(n.detail)}</span>` : ''}
        </div>
        <div class="e2e-insp-links">
          <span class="muted-sm">上游：${esc(inTxt)}</span>
          <span class="muted-sm">→ 下游：${esc(outTxt)}</span>
          ${typeof config.onMonitor === 'function' ? `<button type="button" class="btn sm action" id="e2e-monitor-btn" style="padding:2px 8px;height:22px;font-size:11px">实时监测详情</button>` : ''}
          ${n.tab ? `<button type="button" class="btn sm primary" id="e2e-jump-btn" style="padding:2px 8px;height:22px;font-size:11px">进入详情页</button>` : ''}
          ${n.appName ? `<button type="button" class="btn sm" id="e2e-launch-btn" style="padding:2px 8px;height:22px;font-size:11px">打开应用</button>` : ''}
          ${typeof config.onDeleteNode === 'function' ? `<button type="button" class="btn sm danger" id="e2e-delete-btn" style="padding:2px 8px;height:22px;font-size:11px">${n.custom ? '删除节点' : '隐藏节点'}</button>` : ''}
          ${lockedNodeId ? '<button type="button" class="btn sm" id="e2e-unlock-btn" style="padding:2px 8px;height:22px;font-size:11px">取消锁定</button>' : ''}
        </div>
      `;
      const mb = inspector.querySelector('#e2e-monitor-btn');
      if (mb && typeof config.onMonitor === 'function') mb.onclick = () => config.onMonitor(n);
      const jb = inspector.querySelector('#e2e-jump-btn');
      if (jb && typeof config.onJump === 'function') jb.onclick = () => config.onJump(n.tab, n);
      const lb = inspector.querySelector('#e2e-launch-btn');
      if (lb && typeof config.onLaunch === 'function') lb.onclick = () => config.onLaunch(n.appName, n);
      const db = inspector.querySelector('#e2e-delete-btn');
      if (db && typeof config.onDeleteNode === 'function') db.onclick = () => config.onDeleteNode(n);
      const ub = inspector.querySelector('#e2e-unlock-btn');
      if (ub) {
        ub.onclick = () => {
          lockedNodeId = null;
          hoverNodeId = null;
          updateNodeHighlightClasses(null, visibleEdges());
          renderInspector(null);
        };
      }
    }

    function renderHealthInspector(item) {
      if (!inspector || !item) return;
      const st = item.state || 'off';
      const observed = item.observedAt || item.checkedAt || '';
      inspector.innerHTML = `
        <div class="e2e-insp-main">
          <span class="e2e-st-pill st-${esc(st)}">${esc(item.statusText || CONNECTIVITY_LABEL[st] || '未验证')}</span>
          <strong>${esc(item.label)}</strong>
          ${item.latencyMs != null ? `<span class="mono muted-sm">${esc(item.latencyMs)} ms</span>` : ''}
          ${observed ? `<span class="muted-sm">检测于 ${esc(observed)}</span>` : ''}
        </div>
        <div class="e2e-insp-links">
          <span class="muted-sm">${esc(item.detail || '只展示已观测回执；没有回执时保留为未验证')}</span>
          ${item.tab ? `<button type="button" class="btn sm primary" id="e2e-health-jump" style="padding:2px 8px;height:22px;font-size:11px">进入详情页</button>` : ''}
        </div>
      `;
      const jump = inspector.querySelector('#e2e-health-jump');
      if (jump) jump.onclick = () => config.onJump?.(item.tab, item);
    }

    function getEdgeCurve(e, sr) {
      const ra = nodeRects.get(e.from);
      const rb = nodeRects.get(e.to);
      if (!ra || !rb) return null;
      const colA = nodeColIdx.get(e.from) ?? 0;
      const colB = nodeColIdx.get(e.to) ?? 1;

      // Same-column connection: short right-side loop arc
      if (colA === colB) {
        const x0 = ra.right - sr.left;
        const y0 = ra.top - sr.top + ra.height * 0.5;
        const x3 = rb.right - sr.left;
        const y3 = rb.top - sr.top + rb.height * 0.5;
        return [
          { x: x0, y: y0 },
          { x: x0 + 28, y: y0 },
          { x: x3 + 28, y: y3 },
          { x: x3, y: y3 },
        ];
      }
      const forward = colB > colA;
      const p0 = { x: (forward ? ra.right : ra.left) - sr.left, y: ra.top - sr.top + ra.height * 0.5 };
      const p3 = { x: (forward ? rb.left : rb.right) - sr.left, y: rb.top - sr.top + rb.height * 0.5 };
      const dx = Math.max(28, Math.abs(p3.x - p0.x) * 0.46);
      const dir = forward ? 1 : -1;
      // If jumping across columns (e.g. col 0 -> col 2), lift slightly so it doesn't collide visually
      const spanLift = Math.abs(colB - colA) > 1 ? -18 : 0;
      return [
        p0,
        { x: p0.x + dir * dx, y: p0.y + spanLift },
        { x: p3.x - dir * dx, y: p3.y + spanLift },
        p3,
      ];
    }

    function drawEdgeLabel(ctx2, pt, text, color, isDark) {
      if (!text) return;
      ctx2.save();
      ctx2.font = '600 11px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
      const padX = 7;
      const tw = ctx2.measureText(text).width;
      const bw = Math.ceil(tw + padX * 2);
      const bh = 20;
      const cx = Math.round(pt.x);
      const cy = Math.round(pt.y);
      const bx = Math.round(cx - bw * 0.5) + 0.5;
      const by = Math.round(cy - bh * 0.5) + 0.5;
      ctx2.shadowColor = isDark ? 'rgba(0,0,0,0.45)' : 'rgba(15,23,42,0.12)';
      ctx2.shadowBlur = 6;
      ctx2.shadowOffsetY = 1;
      ctx2.fillStyle = isDark ? '#18181b' : '#ffffff';
      ctx2.strokeStyle = color;
      ctx2.lineWidth = 1;
      ctx2.beginPath();
      ctx2.roundRect(bx, by, bw, bh, 6);
      ctx2.fill();
      ctx2.shadowBlur = 0;
      ctx2.stroke();
      ctx2.fillStyle = isDark ? '#fafafa' : '#111827';
      ctx2.textAlign = 'center';
      ctx2.textBaseline = 'middle';
      ctx2.fillText(text, cx, cy + 0.5);
      ctx2.restore();
    }

    function drawEdgeStatusMarker(ctx2, pt, state, isDark) {
      if (!['warn', 'err', 'off'].includes(state)) return;
      const color = STATUS_COLOR[state] || STATUS_COLOR.off;
      const symbol = state === 'err' ? '×' : state === 'warn' ? '!' : '?';
      const radius = 8;
      const cx = Math.round(pt.x);
      const cy = Math.round(pt.y);
      ctx2.save();
      ctx2.shadowColor = isDark ? 'rgba(0,0,0,0.45)' : 'rgba(15,23,42,0.12)';
      ctx2.shadowBlur = 5;
      ctx2.fillStyle = isDark ? '#18181b' : '#ffffff';
      ctx2.strokeStyle = color;
      ctx2.lineWidth = 1.25;
      ctx2.beginPath();
      ctx2.arc(cx, cy, radius, 0, Math.PI * 2);
      ctx2.fill();
      ctx2.shadowBlur = 0;
      ctx2.stroke();
      ctx2.fillStyle = color;
      ctx2.font = '700 12px -apple-system, BlinkMacSystemFont, sans-serif';
      ctx2.textAlign = 'center';
      ctx2.textBaseline = 'middle';
      ctx2.fillText(symbol, cx, cy + 0.5);
      ctx2.restore();
    }

    function drawFrame() {
      rafId = 0;
      if (disposed || !visible || document.hidden) return;
      if (geometryDirty) {
        syncSize();
        geometryDirty = false;
      }
      ctx.clearRect(0, 0, width, height);
      if (labelCanvas) lctx.clearRect(0, 0, width, height);
      const edges = visibleEdges();
      const focusId = hoverNodeId || lockedNodeId;
      const chain = focusId ? traceChain(focusId, edges) : null;
      const healthFocus = activeHealthItem;
      const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
      const labelsToDraw = [];
      if (svgDirty) renderSvgTracks(edges, chain, healthFocus);

      edges.forEach((e, idx) => {
        const origIdx = allEdges.indexOf(e);
        const curve = getEdgeCurve(e, origin);
        if (!curve) return;
        const [p0, p1, p2, p3] = curve;
        const isHealthEdge = edgeMatchesHealth(e, healthFocus);
        const inChain = !chain || chain.edgeIdxs.has(idx) || isHealthEdge;
        const col = e.color || STATUS_COLOR[e.state || 'ok'] || STATUS_COLOR.ok;

        // Crisp traveling particles along the vector SVG track
        const plist = reducedMotion?.matches ? [] : edgeParticles.get(origIdx) || [];
        for (const p of plist) {
          p.t = (p.t + p.speed * (chain && inChain ? 1.6 : 1.0)) % 1;
          if (!inChain) continue;
          const pos = cubicPoint(p0, p1, p2, p3, p.t);
          const fade = Math.max(0.25, Math.sin(p.t * Math.PI));
          const alpha = (chain ? 0.98 : 0.86) * fade;
          ctx.beginPath();
          ctx.arc(pos.x, pos.y, chain ? p.size : p.size * 0.88, 0, Math.PI * 2);
          ctx.fillStyle = col;
          ctx.globalAlpha = alpha;
          ctx.fill();
        }

        // Queue inline pill labels ONLY on focused chain (prevents resting labels from colliding with icons)
        if (e.label && (chain && inChain || isHealthEdge)) {
          const colSpan = Math.abs((nodeColIdx.get(e.to) ?? 1) - (nodeColIdx.get(e.from) ?? 0));
          // Cross-column jumps place their label inside the clean gutter before entry instead of over middle cards
          const labelT = colSpan > 1 ? 0.86 : 0.5;
          const mid = cubicPoint(p0, p1, p2, p3, labelT);
          labelsToDraw.push({ pt: mid, text: e.label, color: col });
        }
      });

      ctx.globalAlpha = 1;
      // Draw crisp non-overlapping labels on top overlay canvas (never clipped behind cards!)
      const placed = [];
      for (const lb of labelsToDraw.slice(0, 10)) {
        if (placed.some((q) => Math.abs(q.x - lb.pt.x) < 68 && Math.abs(q.y - lb.pt.y) < 23)) continue;
        placed.push(lb.pt);
        if (lb.markerOnly) drawEdgeStatusMarker(lctx, lb.pt, lb.status, isDark);
        else drawEdgeLabel(lctx, lb.pt, lb.text, lb.color, isDark);
      }

      if (!reducedMotion?.matches) queueFrame();
    }

    // Bind filter buttons
    container.querySelectorAll('[data-e2e-filter]').forEach((btn) => {
      btn.onclick = () => {
        activeFilter = btn.dataset.e2eFilter;
        container.querySelectorAll('[data-e2e-filter]').forEach((b) => b.classList.toggle('active', b === btn));
        updateNodeHighlightClasses(hoverNodeId || lockedNodeId, visibleEdges());
      };
    });
    const sInp = container.querySelector('#e2e-node-search');
    if (sInp) {
      sInp.oninput = () => {
        searchKw = sInp.value;
        updateNodeHighlightClasses(hoverNodeId || lockedNodeId, visibleEdges());
      };
    }
    container.querySelectorAll('[data-lane-toggle]').forEach((btn) => {
      btn.onclick = () => {
        const band = container.querySelector(`[data-lane-band="${btn.dataset.laneToggle}"]`);
        if (!band) return;
        const collapsed = band.classList.toggle('is-collapsed');
        if (!collapsedLanes.has(laneScope)) collapsedLanes.set(laneScope, new Set());
        const saved = collapsedLanes.get(laneScope);
        if (collapsed) saved.add(btn.dataset.laneToggle);
        else saved.delete(btn.dataset.laneToggle);
        btn.textContent = collapsed ? '展开' : '收起';
        btn.setAttribute('aria-expanded', String(!collapsed));
        geometryChanged();
      };
    });
    container.querySelectorAll('[data-lane-action-tab]').forEach((btn) => {
      btn.onclick = () => {
        const tab = btn.dataset.laneActionTab;
        if (tab && typeof config.onJump === 'function') config.onJump(tab);
      };
    });
    container.querySelectorAll('[data-lane-add]').forEach((btn) => {
      btn.onclick = () => {
        const laneId = btn.dataset.laneAdd;
        if (laneId && typeof config.onAddNode === 'function') config.onAddNode(laneId);
      };
    });

    // Bind hover & click on nodes
    nodeEls.forEach((el, id) => {
      el.addEventListener('mouseenter', () => {
        activeHealthItem = null;
        hoverNodeId = id;
        updateNodeHighlightClasses(id, visibleEdges());
        renderInspector(id);
      });
      el.addEventListener('mouseleave', () => {
        hoverNodeId = null;
        updateNodeHighlightClasses(lockedNodeId, visibleEdges());
        renderInspector(lockedNodeId);
      });
      el.addEventListener('click', () => {
        lockedNodeId = lockedNodeId === id ? null : id;
        const edges = visibleEdges();
        updateNodeHighlightClasses(lockedNodeId, edges);
        renderInspector(lockedNodeId);
        const node = nodeMap.get(id);
        if (onSelect) {
          const rel = edges.filter((e) => e.from === id || e.to === id);
          onSelect(node, rel);
        }
        if (lockedNodeId && typeof config.onMonitor === 'function' && node) {
          config.onMonitor(node);
        }
      });
    });

    const ro = new ResizeObserver(geometryChanged);
    ro.observe(stage);
    ro.observe(layout);
    const viewport = 'IntersectionObserver' in window ? new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      if (visible) geometryChanged();
    }) : null;
    viewport?.observe(stage);
    document.addEventListener('visibilitychange', queueFrame);
    reducedMotion?.addEventListener?.('change', queueFrame);
    updateNodeHighlightClasses(null, visibleEdges());

    const handle = {
      updateNodes(patches, edgePatches = []) {
        if (disposed) return;
        let changed = false;
        let edgeStateChanged = false;
        for (const patch of patches || []) {
          const node = nodeMap.get(patch.id);
          const el = nodeEls.get(patch.id);
          if (!node || !el) continue;
          const next = {};
          for (const key of ['sub', 'statusText', 'detail']) {
            if (typeof patch[key] === 'string' && patch[key] !== node[key]) next[key] = patch[key];
          }
          if (typeof patch.hidden === 'boolean' && patch.hidden !== Boolean(node.hidden)) next.hidden = patch.hidden;
          if (Object.hasOwn(STATUS_COLOR, patch.state) && patch.state !== node.state) next.state = patch.state;
          if (!Object.keys(next).length) continue;
          const oldState = node.state || 'ok';
          Object.assign(node, next);
          el.classList.remove(`st-${oldState}`);
          el.classList.add(`st-${node.state || 'ok'}`);
          el.innerHTML = renderNodeBtn(node).replace(/^[\s\S]*?<button\b[^>]*>/, '').replace(/<\/button>\s*$/, '');
          el.hidden = Boolean(node.hidden);
          el.title = node.detail || node.sub || node.label;
          changed = true;
        }
        for (const patch of edgePatches) {
          const edge = allEdges.find((e) => e.from === patch.from && e.to === patch.to);
          if (!edge) continue;
          if (Object.hasOwn(STATUS_COLOR, patch.state) && edge.state !== patch.state) {
            edge.state = patch.state;
            changed = true;
            edgeStateChanged = true;
          }
          if (typeof patch.label === 'string' && edge.label !== patch.label) {
            edge.label = patch.label;
            changed = true;
          }
        }
        if (edgeStateChanged) seedParticles();
        if (changed) {
          updateNodeHighlightClasses(hoverNodeId || lockedNodeId, visibleEdges());
          if (hoverNodeId || lockedNodeId) renderInspector(hoverNodeId || lockedNodeId);
          geometryChanged();
        }
      },
      updateHealth(laneId, items) {
        if (disposed || !laneId) return;
        const root = container.querySelector(`[data-connectivity-lane="${laneId}"] .e2e-connectivity-items`);
        if (!root) return;
        for (const item of items || []) {
          const previous = healthById.get(item.id) || {};
          healthById.set(item.id, { ...previous, ...item });
        }
        root.innerHTML = (items || []).map(renderHealthItem).join('');
        const summary = container.querySelector('.e2e-health-summary');
        if (summary) summary.outerHTML = connectivitySummaryHtml();
        bindHealthButtons();
      },
      dispose() {
        disposed = true;
        if (rafId) cancelAnimationFrame(rafId);
        ro.disconnect();
        viewport?.disconnect();
        document.removeEventListener('visibilitychange', queueFrame);
        reducedMotion?.removeEventListener?.('change', queueFrame);
        INSTANCES.delete(handle);
      },
    };
    INSTANCES.add(handle);
    return handle;
  }

  function disposeAll() {
    for (const inst of [...INSTANCES]) {
      try { inst.dispose(); } catch {}
    }
    INSTANCES.clear();
  }

  window.FleetParticleFlow = { mount: mountEndToEndFlow, disposeAll };
})();
