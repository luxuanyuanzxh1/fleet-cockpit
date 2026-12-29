(function () {
  'use strict';

  const SERIES_COLORS = [
    '#2563eb', '#ea580c', '#0d9488', '#7c3aed', '#db2777', '#059669', '#ca8a04',
  ];

  const CHANNEL_COLORS = {
    gemini: '#2563eb',
    openai: '#10a37f',
    workbuddy: '#059669',
    claude: '#d97706',
    deepseek: '#4f46e5',
    kimi: '#0ea5e9',
    zhipu: '#6366f1',
    minimax: '#ec4899',
    qwen: '#7c3aed',
    mimo: '#f97316',
    xai: '#64748b',
    mistral: '#64748b',
    google: '#64748b',
    other: '#64748b',
  };

  const state = {
    presetId: 'daily',
    weights: null,
    weightsOpen: false,
    radarIds: null,
    radarHoverDim: null,
    scatterHoverId: null,
    filterGroup: 'all',
    showRestricted: false,
    search: '',
    sortBy: 'weighted',
    sortDir: 'desc',
    expandedId: null,
    pickerOpen: false,
    lastData: null,
  };

  function fmtPrice(pricing, isFree) {
    if (isFree) return '免费';
    if (!pricing || pricing.blended == null) return '—';
    const v = Number(pricing.blended);
    if (v === 0) return '免费';
    if (v < 0.1) return `$${v.toFixed(3)}`;
    if (v < 10) return `$${v.toFixed(2)}`;
    return `$${v.toFixed(1)}`;
  }

  function fmtCalls(n) {
    const v = Number(n || 0);
    if (!v) return '0';
    if (v >= 10000) return `${(v / 10000).toFixed(1)}万`;
    if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
    return String(v);
  }

  function heatClass(score) {
    if (score == null) return 'st-heat-none';
    if (score >= 90) return 'st-heat-s';
    if (score >= 80) return 'st-heat-a';
    if (score >= 68) return 'st-heat-b';
    if (score >= 52) return 'st-heat-c';
    return 'st-heat-d';
  }

  function errClass(rate) {
    const r = Number(rate || 0);
    if (r >= 10) return 'st-err-bad';
    if (r >= 3) return 'st-err-warn';
    return 'st-err-ok';
  }

  function brandImg(iconFn, modelId, esc) {
    if (typeof iconFn !== 'function') return '';
    const raw = iconFn(modelId);
    if (!raw) return '';
    if (String(raw).trim().startsWith('<')) return raw;
    return `<img class="st-brand-ico" src="${esc(raw)}" alt="" onerror="this.style.display='none'" />`;
  }

  function ensureDefaults(studio) {
    if (!state.weights) {
      const def = (studio.presets || [])[0];
      state.weights = def ? { ...def.weights } : {
        coding: 24, automation: 22, quant: 20, knowledge: 14, ops: 10, ppt: 5, video: 5,
      };
      state.presetId = def ? def.id : 'daily';
    }
    if (!state.radarIds) {
      const models = studio.models || [];
      const usable = models.filter(m => m.group === 'usable' && m.personal_score != null);
      const landmarks = models.filter(m => m.group === 'landmark' && m.personal_score != null);
      const picks = [];
      const pushUnique = (m) => { if (m && !picks.includes(m.id)) picks.push(m.id); };
      usable.slice(0, 3).forEach(pushUnique);
      pushUnique(usable.find(m => m.free) || usable.find(m => m.is_workbuddy));
      pushUnique(landmarks[0]);
      state.radarIds = picks.slice(0, 5);
    }
  }

  // Direct ratings use their own judges. Only percentile dimensions share a scale.
  function coreMix(dimensions, weights) {
    const core = dimensions.filter(d => !d.direct);
    const weight = d => Math.max(0, Number(weights[d.id] || 0));
    const total = core.reduce((s,d) => s + weight(d), 0);
    const base = core.reduce((s,d) => s + d.daily_weight, 0);
    const daily = core.every(d => weight(d) === d.daily_weight);
    // Distribute rounding remainders in display only. Scores use the original ratios.
    const exact = core.map(d => total ? 100 * weight(d) / total : 0);
    const shares = Object.fromEntries(core.map((d,i) => [d.id, Math.floor(exact[i])]));
    const left = total ? 100 - Object.values(shares).reduce((a,b) => a+b,0) : 0;
    const order = core.map((d,i) => [d.id,exact[i]-shares[d.id]]).sort((a,b) => b[1]-a[1]);
    for (const [id] of order.slice(0,left)) shares[id]++;
    return {core,weight,total,base,daily,shares};
  }

  function computeWeighted(model, mix) {
    let covered = 0, sum = 0;
    for (const d of mix.core) {
      const value = model.dimensions?.[d.id]?.display_score;
      if (!Number.isFinite(value)) continue;
      const w = mix.weight(d);
      covered += w;
      sum += value * w;
    }
    if (!mix.total) return { score: null, coveragePct: 0 };
    if (mix.daily && Object.hasOwn(model, 'personal_score')) {
      return { score: model.personal_score, coveragePct: model.core_coverage_pct };
    }
    // Keep the backend minimum of 55 of 90 core parts when the controls are rescaled.
    const score = covered > 0 && covered * mix.base >= 55 * mix.total
      ? Math.round(sum * 10 / covered) / 10 : null;
    return { score, coveragePct: Math.round(100 * covered / mix.total) };
  }

  function buildRadarSvg(studio, scoredMap, esc, mix) {
    const dims = studio.dimensions || [];
    const n = dims.length;
    const cx = 210;
    const cy = 166;
    const R = 110;
    const rings = [20, 40, 60, 80, 100];

    const pointAt = (idx, val) => {
      const angle = -Math.PI / 2 + (idx * 2 * Math.PI) / n;
      const r = (Math.max(0, Math.min(100, val)) / 100) * R;
      return [cx + r * Math.cos(angle), cy + r * Math.sin(angle)];
    };

    const ringPaths = rings.map(rv => {
      const pts = dims.map((_, i) => pointAt(i, rv).map(v => v.toFixed(1)).join(',')).join(' ');
      return `<polygon class="st-radar-ring ${rv === 100 ? 'is-outer' : ''}" points="${pts}" />`;
    }).join('');

    const ringLabels = [40, 60, 80, 100].map(rv => {
      const [, y] = pointAt(0, rv);
      return `<text class="st-radar-tick" x="${(cx + 4).toFixed(1)}" y="${(y + 3).toFixed(1)}">${rv}</text>`;
    }).join('');

    const spokes = dims.map((d, i) => {
      const [x2, y2] = pointAt(i, 100);
      const isHot = state.radarHoverDim === d.id;
      return `<line class="st-radar-spoke ${isHot ? 'is-hot' : ''}" x1="${cx}" y1="${cy}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" />`;
    }).join('');

    const selectedModels = (state.radarIds || [])
      .map((id, idx) => ({ model: scoredMap.get(id), color: SERIES_COLORS[idx % SERIES_COLORS.length] }))
      .filter(item => item.model);

    const seriesSvg = selectedModels.map(({ model, color }) => {
      const validPts = [];
      const dots = [];
      dims.forEach((d, i) => {
        const ds = model.dimensions?.[d.id];
        const sc = ds ? ds.display_score : null;
        if (sc != null) {
          const [x, y] = pointAt(i, sc);
          validPts.push({ idx: i, x, y, sc, partial: ds.is_partial });
          const isHot = state.radarHoverDim === d.id;
          const r = isHot ? 5.2 : (model.is_landmark ? 3.8 : 3.4);
          if (model.is_landmark) {
            dots.push(`<polygon class="st-radar-dot" fill="${color}" stroke="var(--bg-card)" stroke-width="1.3" points="${x.toFixed(1)},${(y - r - 0.8).toFixed(1)} ${(x + r + 0.8).toFixed(1)},${y.toFixed(1)} ${x.toFixed(1)},${(y + r + 0.8).toFixed(1)} ${(x - r - 0.8).toFixed(1)},${y.toFixed(1)}" />`);
          } else {
            dots.push(`<circle class="st-radar-dot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${r}" fill="${color}" stroke="var(--bg-card)" stroke-width="1.3" />`);
          }
        }
      });

      let shape = '';
      if (validPts.length === n && n >= 3) {
        const ptsStr = validPts.map(p => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
        const dash = model.is_landmark ? 'stroke-dasharray="5 3.5"' : '';
        const fillOp = model.is_landmark ? '0.07' : '0.13';
        shape = `<polygon points="${ptsStr}" fill="${color}" fill-opacity="${fillOp}" stroke="${color}" stroke-width="${model.is_landmark ? 1.8 : 2.1}" ${dash} stroke-linejoin="round" />`;
      } else {
        const points = new Map(validPts.map(p => [p.idx,p]));
        shape = validPts.map(a => {
          const b = points.get((a.idx + 1) % n);
          if (!b) return '';
          return `<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}" stroke="${color}" stroke-width="2"${model.is_landmark ? ' stroke-dasharray="5 3.5"' : ''} />`;
        }).join('');
      }
      return `<g class="st-radar-series" data-model-id="${esc(model.id)}">${shape}${dots.join('')}</g>`;
    }).join('');

    const axisLabels = dims.map((d, i) => {
      const angle = -Math.PI / 2 + (i * 2 * Math.PI) / n;
      const lx = cx + (R + 24) * Math.cos(angle);
      const ly = cy + (R + 20) * Math.sin(angle);
      const anchor = Math.abs(Math.cos(angle)) < 0.2 ? 'middle' : (Math.cos(angle) > 0 ? 'start' : 'end');
      const share = d.direct ? '原分' : mix.shares[d.id] + '%';
      const isHot = state.radarHoverDim === d.id;
      return `
        <g class="st-radar-axis-hit ${isHot ? 'is-hot' : ''}" data-radar-dim="${esc(d.id)}" style="cursor:pointer">
          <circle cx="${lx.toFixed(1)}" cy="${ly.toFixed(1)}" r="22" fill="transparent" />
          <text class="st-radar-label ${isHot ? 'is-hot' : ''}" x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="${anchor}" dominant-baseline="central">
            <tspan fill="${d.accent}">● </tspan>${esc(d.short)}<tspan class="st-radar-w"> ${share}</tspan>
          </text>
        </g>`;
    }).join('');

    return `
      <svg class="st-radar-svg" viewBox="0 0 420 332" role="img" aria-label="七维日常能力雷达图">
        ${ringPaths}
        ${spokes}
        ${ringLabels}
        ${seriesSvg}
        ${axisLabels}
      </svg>`;
  }

  function cyMid(pad, ph) {
    return pad.t + ph * 0.5;
  }

  function buildParetoSvg(models, esc) {
    const W = 500;
    const H = 310;
    const pad = { l: 44, r: 22, t: 18, b: 36 };
    const pw = W - pad.l - pad.r;
    const ph = H - pad.t - pad.b;

    const plotModels = models.filter(m => m._weighted.score != null && (m.free || (m.pricing && m.pricing.blended != null)));
    const minY = Math.max(0, Math.floor((Math.min(...plotModels.map(m => m._weighted.score), 40) - 6) / 10) * 10);
    const maxY = 100;

    const xForPrice = (price, isFree) => {
      if (isFree || price <= 0) return pad.l + pw * 0.055;
      const lo = Math.log10(0.12);
      const hi = Math.log10(26);
      const clamped = Math.max(0.12, Math.min(26, price));
      const frac = (Math.log10(clamped) - lo) / (hi - lo);
      return pad.l + pw * (0.155 + frac * 0.815);
    };

    const yForScore = (score) => {
      const frac = (Math.max(minY, Math.min(maxY, score)) - minY) / (maxY - minY);
      return pad.t + ph * (1 - frac);
    };

    const yTicks = [];
    for (let yv = minY; yv <= 100; yv += 20) yTicks.push(yv);
    if (!yTicks.includes(100)) yTicks.push(100);
    const xTicks = [
      { v: 0, free: true, label: '免费' },
      { v: 0.25, label: '$0.25' },
      { v: 0.5, label: '$0.5' },
      { v: 1, label: '$1' },
      { v: 3, label: '$3' },
      { v: 8, label: '$8' },
      { v: 20, label: '$20' },
    ];

    const yGrid = yTicks.map(yv => {
      const y = yForScore(yv);
      return `
        <line class="st-grid-line" x1="${pad.l}" y1="${y.toFixed(1)}" x2="${W - pad.r}" y2="${y.toFixed(1)}" />
        <text class="st-axis-tick" x="${pad.l - 7}" y="${(y + 3).toFixed(1)}" text-anchor="end">${yv}</text>`;
    }).join('');

    const xGrid = xTicks.map(t => {
      const x = xForPrice(t.v, t.free);
      return `
        <line class="st-grid-line ${t.free ? 'is-free' : ''}" x1="${x.toFixed(1)}" y1="${pad.t}" x2="${x.toFixed(1)}" y2="${H - pad.b}" />
        <text class="st-axis-tick ${t.free ? 'is-free' : ''}" x="${x.toFixed(1)}" y="${H - pad.b + 16}" text-anchor="middle">${t.label}</text>`;
    }).join('');

    const freeBandW = pw * 0.115;
    const freeBand = `<rect class="st-free-band" x="${pad.l}" y="${pad.t}" width="${freeBandW.toFixed(1)}" height="${ph}" rx="4" />`;

    const usablePlotted = plotModels
      .filter(m => m.group === 'usable')
      .map(m => ({ m, price: m.free ? 0 : m.pricing.blended, score: m._weighted.score }))
      .sort((a, b) => a.price - b.price || b.score - a.score);
    const frontier = [];
    let bestSoFar = -1;
    for (const item of usablePlotted) {
      if (item.score > bestSoFar + 0.15) {
        frontier.push(item);
        bestSoFar = item.score;
      }
    }
    const frontierIds = new Set(frontier.map(f => f.m.id));
    const frontierPath = frontier.length >= 2
      ? `<polyline class="st-pareto-line" fill="none" points="${frontier.map(f => `${xForPrice(f.price, f.m.free).toFixed(1)},${yForScore(f.score).toFixed(1)}`).join(' ')}" />`
      : '';

    // Label only well-spaced key anchors (frontier + top landmark), avoid top-right pileup; hover shows any bubble
    const labelIds = new Set([...frontierIds]);
    const topLm = plotModels.find(m => m.group === 'landmark');
    if (topLm) labelIds.add(topLm.id);
    const topOpenAI = usablePlotted.find(x => x.m.id === 'gpt-6.2-astra');
    if (topOpenAI) labelIds.add(topOpenAI.m.id);

    const maxCalls = Math.max(100, ...plotModels.map(m => m.usage_14d?.calls_14d || 0));
    const placedLabels = [];
    const orderedForPlot = [...plotModels].sort((a, b) => (a.id === state.scatterHoverId ? 1 : 0) - (b.id === state.scatterHoverId ? 1 : 0));

    const nodes = orderedForPlot.map(m => {
      const price = m.free ? 0 : m.pricing.blended;
      const x = xForPrice(price, m.free);
      const y = yForScore(m._weighted.score);
      const calls = m.usage_14d?.calls_14d || 0;
      const r = m.is_landmark ? 5.2 : Math.max(4.5, Math.min(12.0, 4.5 + 7.5 * Math.sqrt(calls / maxCalls)));
      const color = CHANNEL_COLORS[m.provider_group] || '#64748b';
      const isFrontier = frontierIds.has(m.id);
      const isHot = state.scatterHoverId === m.id;

      let shape = '';
      if (m.is_landmark) {
        const s = isHot ? 8 : 6.2;
        shape = `<polygon class="st-scatter-node is-landmark ${isHot ? 'is-hot' : ''}" data-scatter-id="${esc(m.id)}"
          points="${x.toFixed(1)},${(y - s).toFixed(1)} ${(x + s).toFixed(1)},${y.toFixed(1)} ${x.toFixed(1)},${(y + s).toFixed(1)} ${(x - s).toFixed(1)},${y.toFixed(1)}"
          fill="var(--bg-card)" stroke="${color}" stroke-width="${isHot ? 2.4 : 1.8}" />`;
      } else {
        shape = `<circle class="st-scatter-node ${isFrontier ? 'is-frontier' : ''} ${isHot ? 'is-hot' : ''}" data-scatter-id="${esc(m.id)}"
          cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${(isHot ? r + 2 : r).toFixed(1)}"
          fill="${color}" fill-opacity="${isHot ? 0.92 : 0.72}"
          stroke="${isFrontier ? '#059669' : 'var(--bg-card)'}" stroke-width="${isFrontier ? 2.1 : 1.4}" />`;
      }

      let labelSvg = '';
      if (labelIds.has(m.id) || isHot) {
        const shortName = m.display_name.replace(' (WorkBuddy免费)', ' 免费');
        const estW = Math.max(54, shortName.length * 7.2);
        let lx = x + r + 6;
        let ly = y + 3;
        let anchor = 'start';
        if (x > W - 175) { lx = x - r - 8; anchor = 'end'; }
        const boxOf = (cx, cy) => (anchor === 'end'
          ? { x1: cx - estW, x2: cx, y1: cy - 12, y2: cy + 4 }
          : { x1: cx, x2: cx + estW, y1: cy - 12, y2: cy + 4 });
        const offsets = [0, 16, -16, 32, -32, 48, -48, 64];
        let placed = false;
        for (const dy of offsets) {
          const candY = Math.max(pad.t + 12, Math.min(H - pad.b - 6, y + 3 + dy));
          const b = boxOf(lx, candY);
          const clash = placedLabels.some(p => !(b.x2 < p.x1 - 6 || b.x1 > p.x2 + 6 || b.y2 < p.y1 - 4 || b.y1 > p.y2 + 4));
          if (!clash) { ly = candY; placed = true; break; }
        }
        if (placed || isHot) {
          placedLabels.push(boxOf(lx, ly));
          labelSvg = `<text class="st-scatter-label ${m.is_landmark ? 'is-landmark' : ''} ${isHot ? 'is-hot' : ''}" x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="${anchor}">${esc(shortName)}</text>`;
        }
      }
      return shape + labelSvg;
    }).join('');

    return `
      <svg class="st-scatter-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="能力与成本帕累托性价比气泡图">
        ${freeBand}
        ${yGrid}
        ${xGrid}
        ${frontierPath}
        ${nodes}
        <text class="st-axis-caption" x="${W - pad.r}" y="${H - 4}" text-anchor="end">混合均价 / 1M Tokens（3:1 输入输出 · 对数轴）</text>
        <text class="st-axis-caption" x="${pad.l}" y="${pad.t - 5}" text-anchor="start">个人加权分</text>
      </svg>`;
  }

  function renderStudio(host, data, esc, iconFn) {
    if (!host) return;
    const studio = data?.studio;
    if (!studio || !studio.ok) {
      host.innerHTML = '<div class="loading-state">个人多维基准数据暂不可用</div>';
      return;
    }
    ensureDefaults(studio);
    state.lastData = { data, esc, iconFn };

    const dims = studio.dimensions || [];
    const mix = coreMix(dims, state.weights);
    const presets = studio.presets || [];
    const usage = data.usage || {};
    const errRateToday = usage.requests ? `${((100 * usage.errors) / usage.requests).toFixed(1)}%` : '—';

    const allModels = (studio.models || []).map(m => ({
      ...m,
      _weighted: computeWeighted(m, mix),
    }));
    const scoredMap = new Map(allModels.map(m => [m.id, m]));

    const usableScored = allModels
      .filter(m => m.group === 'usable' && m._weighted.score != null)
      .sort((a, b) => b._weighted.score - a._weighted.score);
    const topNow = usableScored[0] || null;
    const freeNow = usableScored.find(m => m.free) || null;
    const summary = studio.summary || {};

    const q = state.search.trim().toLowerCase();
    const visibleModels = allModels.filter(m => {
      if (m.group === 'restricted' && !state.showRestricted) return false;
      if (state.filterGroup === 'usable' && m.group !== 'usable') return false;
      if (state.filterGroup === 'workbuddy' && !m.is_workbuddy) return false;
      if (state.filterGroup === 'landmark' && m.group !== 'landmark') return false;
      if (q) {
        const hay = `${m.id} ${m.display_name} ${m.channel} ${m.badge} ${m.note}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const dir = state.sortDir === 'asc' ? 1 : -1;
    visibleModels.sort((a, b) => {
      if (a.group === 'restricted' && b.group !== 'restricted') return 1;
      if (b.group === 'restricted' && a.group !== 'restricted') return -1;
      let va;
      let vb;
      if (state.sortBy === 'weighted') {
        va = a._weighted.score; vb = b._weighted.score;
      } else if (state.sortBy === 'cost') {
        va = a.free ? 0 : (a.pricing?.blended ?? null);
        vb = b.free ? 0 : (b.pricing?.blended ?? null);
      } else if (state.sortBy === 'calls') {
        va = a.usage_14d?.calls_14d ?? 0;
        vb = b.usage_14d?.calls_14d ?? 0;
      } else {
        va = a.dimensions?.[state.sortBy]?.display_score ?? null;
        vb = b.dimensions?.[state.sortBy]?.display_score ?? null;
      }
      if (va == null && vb == null) return a.id.localeCompare(b.id);
      if (va == null) return 1;
      if (vb == null) return -1;
      return (va - vb) * dir || a.id.localeCompare(b.id);
    });

    const kpiHtml = `
      <div class="ccs-hero-strip st-kpi-strip">
        <div class="ccs-metric-cell">
          <div class="ccs-metric-label">已配置与内置模型</div>
          <div class="ccs-metric-val mono">${summary.usable_count || 0}<span class="st-kpi-unit"> 个</span></div>
          <div class="st-kpi-sub">WorkBuddy 原生 ${summary.workbuddy_count || 0} 个 · 已隔离 ${summary.restricted_count || 0} 个 403 限权</div>
        </div>
        <div class="ccs-metric-cell">
          <div class="ccs-metric-label">公开参照</div>
          <div class="ccs-metric-val mono">${summary.landmark_count || 0}<span class="st-kpi-unit"> 个</span></div>
          <div class="st-kpi-sub">参考范围覆盖 ${summary.universe_models ?? '—'} 个公开模型</div>
        </div>
        <div class="ccs-metric-cell">
          <div class="ccs-metric-label">当前权重综合榜首</div>
          <div class="ccs-metric-val">${topNow ? esc(topNow.display_name) : '—'}</div>
          <div class="st-kpi-sub mono">${topNow ? `${topNow._weighted.score} 分 · ${esc(topNow.channel)}` : '待测'}</div>
        </div>
        <div class="ccs-metric-cell">
          <div class="ccs-metric-label">免费模型 / 当日错误率</div>
          <div class="ccs-metric-val">${freeNow ? `HY4 ${freeNow._weighted.score}分` : '—'} <span class="st-kpi-sep">·</span> <span class="mono">${errRateToday}</span></div>
          <div class="st-kpi-sub">${esc(data.usage_date || data.date || '当日')} · ${usage.requests ?? '—'} 次请求</div>
        </div>
      </div>`;

    const ribbonSegs = mix.core.map(d => {
      if (!mix.weight(d)) return '';
      return `<div class="st-ribbon-seg" style="flex:${mix.weight(d)};background:${d.accent}" title="${esc(d.label)} ${mix.shares[d.id]}%"></div>`;
    }).join('');
    const presetBtns = presets.map(p => {
      const daily = p.id === 'daily';
      const active = state.presetId === p.id;
      return `<button class="st-preset-btn ${active ? 'active' : ''}" data-st-preset="${esc(p.id)}" aria-pressed="${active}" title="${daily ? '固定预设，可按需要调节' : esc(p.desc)}">${daily ? '日常均衡' : esc(p.name)}</button>`;
    }).join('');
    const directBtns = dims.filter(d=>d.direct).map(d => {
      const count = visibleModels.filter(m => m.group !== 'restricted' && Number.isFinite(m.dimensions?.[d.id]?.display_score)).length;
      const active = state.sortBy === d.id;
      return `<button class="st-preset-btn ${active?'active':''}" data-st-raw="${esc(d.id)}" aria-pressed="${active}" ${count ? '' : 'disabled'}>${esc(d.short)}原分 · ${count || '暂无'}</button>`;
    }).join('');

    const slidersHtml = state.weightsOpen ? `
      <div class="st-sliders-box">
        <div class="st-sliders-grid">
          ${mix.core.map(d => `
            <label class="st-slider-item">
              <div class="st-slider-head">
                <span><i class="st-dot" style="background:${d.accent}"></i>${esc(d.label)}</span>
                <strong class="mono">${mix.weight(d)} 份</strong>
              </div>
              <input type="range" min="0" max="60" step="1" value="${mix.weight(d)}" aria-label="${esc(d.label)}权重" aria-valuetext="${mix.weight(d)} 份" data-st-weight="${esc(d.id)}" />
              <div class="st-slider-benches">${esc((d.components || []).map(c => c.label).join(' + '))}</div>
            </label>`).join('')}
        </div>
      </div>` : '';

    const profileHtml = `
      <section class="ccs-card st-profile-card">
        <div class="st-profile-top">
          <div>
            <div class="ccs-card-title"><i data-lucide="sliders-horizontal"></i>综合分权重</div>
            <div class="muted-sm">按五项能力的相对权重排名。PPT 和视频单独按原分排序。</div>
          </div>
          <div class="st-preset-bar">
            ${presetBtns}
            <button class="st-preset-btn st-tune-btn ${state.weightsOpen ? 'active' : ''}" data-st-toggle-weights aria-expanded="${state.weightsOpen}">
              <i data-lucide="sliders"></i> 调权重
            </button>
          </div>
        </div>
        ${mix.total ? `<div class="st-ribbon-track" aria-label="综合分权重分布">${ribbonSegs}</div>` : '<p class="muted-sm" role="status">请为至少一项能力设置权重，或选择预设。</p>'}
        <div class="st-ribbon-legend">
          ${mix.core.map(d => `<span class="st-rl-item"><i class="st-dot" style="background:${d.accent}"></i>${esc(d.short)} <b class="mono">${mix.shares[d.id]}%</b></span>`).join('')}
        </div>
        ${slidersHtml}
        <div class="st-preset-bar st-direct-scores"><span class="muted-sm">独立评测</span>${directBtns}</div>
      </section>`;

    const activeRadarModels = (state.radarIds || [])
      .map((id, idx) => ({ m: scoredMap.get(id), color: SERIES_COLORS[idx % SERIES_COLORS.length] }))
      .filter(x => x.m);

    const radarReadout = (id) => {
      const hoverDimObj = dims.find(d => d.id === id);
      return hoverDimObj ? `
      <div class="st-radar-readout">
        <span class="st-ro-dim"><i class="st-dot" style="background:${hoverDimObj.accent}"></i>${esc(hoverDimObj.label)}</span>
        <div class="st-ro-vals">
          ${activeRadarModels.map(({ m, color }) => {
            const ds = m.dimensions?.[hoverDimObj.id];
            const val = ds?.display_score != null ? `${ds.display_score}${ds.is_partial ? '~' : ''}` : '未测';
            return `<span class="st-ro-chip"><i class="st-dot" style="background:${color}"></i>${esc(m.display_name.replace(' (WorkBuddy免费)', ''))} <b class="mono">${val}</b></span>`;
          }).join('')}
        </div>
      </div>` : '<div class="st-radar-readout is-hint">悬停维度名称可看分数。断线处缺少对应成绩。</div>';
    };

    const radarPickerHtml = state.pickerOpen ? renderRadarPicker(allModels, esc) : '';

    const scatterReadout = (id) => {
      const scatterHoverModel = scoredMap.get(id);
      return scatterHoverModel ? `
      <div class="st-scatter-readout">
        <strong>${esc(scatterHoverModel.display_name)}</strong>
        <span class="st-badge ${scatterHoverModel.is_landmark ? 'is-lm' : (scatterHoverModel.free ? 'is-free' : '')}">${esc(scatterHoverModel.badge || scatterHoverModel.channel)}</span>
        <span class="mono">综合 ${scatterHoverModel._weighted.score} 分</span>
        <span class="mono">均价 ${fmtPrice(scatterHoverModel.pricing, scatterHoverModel.free)}/1M</span>
        <span class="mono">${scatterHoverModel.usage_14d?.calls_14d ? `14 天本机记录 ${fmtCalls(scatterHoverModel.usage_14d.calls_14d)} 次 · 错误率 ${scatterHoverModel.usage_14d.error_rate_14d ?? '—'}%` : '近 14 天暂无本机记录'}</span>
      </div>` : '<div class="st-scatter-readout is-hint">气泡大小反映本机 14 天内记录的调用量，菱形为公开参照。</div>';
    };

    const chartsHtml = `
      <div class="st-charts-grid">
        <section class="ccs-card st-chart-card">
          <div class="ccs-card-head">
            <div class="ccs-card-title"><i data-lucide="radar"></i>七维能力对比</div>
            <button class="btn btn-sm" data-st-toggle-picker><i data-lucide="plus"></i> 选对比模型 (${activeRadarModels.length}/7)</button>
          </div>
          ${radarPickerHtml}
          <div class="st-radar-wrap">${buildRadarSvg(studio, scoredMap, esc, mix)}</div>
          ${radarReadout(state.radarHoverDim)}
          <div class="st-radar-legend">
            ${activeRadarModels.map(({ m, color }) => `
              <span class="st-leg-chip ${m.is_landmark ? 'is-lm' : ''}">
                <i class="st-dot ${m.is_landmark ? 'is-diamond' : ''}" style="background:${color}"></i>
                <span>${esc(m.display_name.replace(' (WorkBuddy免费)', ' 免费'))}</span>
                <b class="mono">${m._weighted.score ?? '—'}</b>
                <button class="st-leg-rm" data-st-rm-radar="${esc(m.id)}" title="移出雷达图">×</button>
              </span>`).join('')}
          </div>
        </section>

        <section class="ccs-card st-chart-card">
          <div class="ccs-card-head">
            <div class="ccs-card-title"><i data-lucide="scatter-chart"></i>能力 × 成本 帕累托性价比图</div>
            <span class="muted-sm">越靠左上越超值</span>
          </div>
          <div class="st-scatter-wrap">${buildParetoSvg(allModels.filter(m => m.group !== 'restricted'), esc)}</div>
          ${scatterReadout(state.scatterHoverId)}
        </section>
      </div>`;

    const champsHtml = `
      <section class="ccs-card st-champs-section">
        <div class="ccs-card-head">
          <div class="ccs-card-title"><i data-lucide="trophy"></i>各场景领先模型</div>
          <span class="muted-sm">按单项分数比较，调整综合权重不影响这里的排名。</span>
        </div>
        <div class="st-champ-grid">
          ${(studio.champions || []).map(c => {
            const champ = c.champion;
            const val = c.value_pick;
            const lm = c.landmark;
            const delta = (champ && lm && champ.score != null && lm.score != null)
              ? Math.round((champ.score - lm.score) * 10) / 10 : null;
            const deltaBadge = delta != null
              ? `<span class="st-delta ${delta >= 0 ? 'is-pos' : 'is-neg'}">${delta >= 0 ? '+' : ''}${delta}</span>` : '';
            return `
              <div class="st-champ-card" style="--dim-accent:${c.accent}">
                <div class="st-champ-top">
                  <span class="st-champ-title"><i data-lucide="${esc(c.icon || 'sparkles')}"></i>${esc(c.short)}</span>
                  <span class="st-champ-w mono">${dims.find(d=>d.id===c.dim_id)?.direct ? '原分' : '百分位'}</span>
                </div>
                <div class="st-champ-benches">${esc((c.benchmarks || []).join(' + '))}</div>
                <div class="st-champ-row is-primary">
                  <span class="st-cr-tag">主力</span>
                  <span class="st-cr-name">${champ ? esc(champ.name) : '—'}</span>
                  <strong class="mono">${champ ? champ.score : '—'}</strong>
                </div>
                <div class="st-mini-bar"><div class="st-mini-fill" style="width:${champ ? Math.min(100, champ.score) : 0}%;background:${c.accent}"></div></div>
                <div class="st-champ-row">
                  <span class="st-cr-tag is-val">${val?.free ? '免费' : '平替'}</span>
                  <span class="st-cr-name">${val ? esc(val.name.replace(' (WorkBuddy免费)', '')) : '—'}</span>
                  <span class="mono">${val ? val.score : '—'}</span>
                </div>
                <div class="st-champ-row is-lm">
                  <span class="st-cr-tag is-lm">标杆</span>
                  <span class="st-cr-name">${lm ? esc(lm.name) : '暂无同口径'}</span>
                  <span class="mono">${lm ? lm.score : '—'} ${deltaBadge}</span>
                </div>
              </div>`;
          }).join('')}
        </div>
      </section>`;

    const counts = {
      all: (summary.usable_count || 0) + (summary.landmark_count || 0),
      usable: summary.usable_count || 0,
      workbuddy: summary.workbuddy_count || 0,
      landmark: summary.landmark_count || 0,
    };
    const filterPills = [
      ['all', `全部 (${counts.all})`],
      ['usable', `已配置与内置 (${counts.usable})`],
      ['workbuddy', `WorkBuddy 原生 (${counts.workbuddy})`],
      ['landmark', `公开参照 (${counts.landmark})`],
    ].map(([k, lbl]) => `<button class="st-filter-pill ${state.filterGroup === k ? 'active' : ''}" data-st-filter="${k}">${lbl}</button>`).join('');

    const sortHead = (key, label, extraCls = '') => {
      const active = state.sortBy === key;
      const arrow = active ? (state.sortDir === 'desc' ? ' ↓' : ' ↑') : '';
      return `<th class="${extraCls}"><button class="st-th-btn ${active ? 'active' : ''}" data-st-sort="${key}">${label}${arrow}</button></th>`;
    };

    const sortDimension = dims.find(d=>d.id===state.sortBy);
    const ranks = new Map();
    const rowsHtml = visibleModels.map((m, idx) => {
      const value = sortDimension ? m.dimensions?.[sortDimension.id]?.display_score : state.sortBy === 'weighted' ? m._weighted.score : idx;
      if (Number.isFinite(value) && !ranks.has(value)) ranks.set(value,idx + 1);
      const isExpanded = state.expandedId === m.id;
      const inRadar = (state.radarIds || []).includes(m.id);
      const badgeCls = m.is_landmark ? 'is-lm' : (m.free ? 'is-free' : (m.group === 'restricted' ? 'is-restr' : (m.is_workbuddy ? 'is-wb' : '')));
      const badgeText = m.badge || (m.is_workbuddy ? 'WorkBuddy' : '');
      const u14 = m.usage_14d || {};
      const detailRow = isExpanded ? renderBreakdownRow(m, dims, esc) : '';
      return `
        <tr class="st-row ${m.is_landmark ? 'is-landmark' : ''} ${m.group === 'restricted' ? 'is-restricted' : ''} ${isExpanded ? 'is-expanded' : ''}" data-st-expand="${esc(m.id)}">
          <td class="mono st-rank-cell">${m.group === 'restricted' ? '—' : (ranks.get(value) ?? '—')}</td>
          <td class="st-model-cell">
            <div class="st-model-main">
              ${brandImg(iconFn, m.id, esc)}
              <div class="st-model-txt">
                <div class="st-model-name-row">
                  <span class="st-model-name">${esc(m.display_name)}</span>
                  ${badgeText ? `<span class="st-badge ${badgeCls}">${esc(badgeText)}</span>` : ''}
                </div>
                <div class="st-model-sub">${esc(m.channel)} · ${esc(m.setting || m.effort || '—')}</div>
              </div>
              <button class="st-radar-pin ${inRadar ? 'active' : ''}" data-st-pin-radar="${esc(m.id)}" title="${inRadar ? '已加入雷达图' : '加入雷达图对比'}">
                <i data-lucide="${inRadar ? 'check' : 'plus'}"></i>
              </button>
            </div>
          </td>
          <td class="st-score-cell">
            ${m._weighted.score != null
              ? `<div class="st-wscore mono"><strong>${m._weighted.score}</strong><div class="st-wbar"><div style="width:${Math.min(100, m._weighted.score)}%"></div></div></div>`
              : `<span class="muted-sm" title="核心维度覆盖率 ${m._weighted.coveragePct}%">覆盖${m._weighted.coveragePct}%</span>`}
          </td>
          ${dims.map(d => {
            const ds = m.dimensions?.[d.id];
            const sc = ds?.display_score;
            const cls = heatClass(sc);
            const partialMark = ds?.is_partial ? '<sup title="部分子榜覆盖">~</sup>' : '';
            return `<td class="st-heat-cell ${cls} mono">${sc != null ? `${sc}${partialMark}` : '—'}</td>`;
          }).join('')}
          <td class="mono st-price-cell">${fmtPrice(m.pricing, m.free)}</td>
          <td class="mono st-usage-cell">
            ${u14.calls_14d ? `<span>${fmtCalls(u14.calls_14d)}</span><span class="st-err-pill ${errClass(u14.error_rate_14d)}">${u14.error_rate_14d}%</span>` : '<span class="muted-sm">—</span>'}
          </td>
        </tr>
        ${detailRow}`;
    }).join('');

    const matrixHtml = `
      <section class="ccs-card st-matrix-card">
        <div class="st-matrix-head">
          <div class="ccs-card-title"><i data-lucide="table-2"></i>模型成绩 · 点行查看分项</div>
          <div class="st-matrix-tools">
            <div class="st-filter-group">${filterPills}</div>
            <label class="st-toggle-restr">
              <input type="checkbox" data-st-restr ${state.showRestricted ? 'checked' : ''} />
              显示 403 限权 (${summary.restricted_count || 0})
            </label>
            <input type="search" class="input st-search" placeholder="筛选模型或渠道…" value="${esc(state.search)}" data-st-search />
          </div>
        </div>
        <div class="table-wrap st-table-wrap">
          <table class="data-table st-matrix-table">
            <thead>
              <tr>
                <th class="st-rank-cell">#</th>
                <th>模型 / 渠道</th>
                ${sortHead('weighted', '综合分', 'st-score-cell')}
                ${dims.map(d => sortHead(d.id, `${d.short}`, 'st-dim-th')).join('')}
                ${sortHead('cost', '均价/1M', 'st-price-cell')}
                ${sortHead('calls', '14天/错率', 'st-usage-cell')}
              </tr>
            </thead>
            <tbody>
              ${rowsHtml || '<tr><td colspan="12" class="muted-sm" style="text-align:center;padding:24px">当前筛选下暂无匹配模型</td></tr>'}
            </tbody>
          </table>
        </div>
        <div class="st-method-foot muted-sm">综合分要求已计分维度至少覆盖核心权重的 55/90，缺项按剩余权重折算。${esc(studio.methodology || '')} · 数据更新时间 ${esc((studio.as_of || '').slice(0, 10) || '—')}</div>
      </section>`;

    host.innerHTML = `<div class="st-root">${kpiHtml}${profileHtml}${chartsHtml}${champsHtml}${matrixHtml}</div>`;
    bindStudioEvents(host, data, esc, iconFn, radarReadout, scatterReadout);
    if (window.lucide?.createIcons) window.lucide.createIcons();
  }

  function renderRadarPicker(allModels, esc) {
    const groups = [
      ['已配置模型', allModels.filter(m => m.group === 'usable' && !m.is_workbuddy)],
      ['WorkBuddy 原生（含免费）', allModels.filter(m => m.is_workbuddy)],
      ['公开参照', allModels.filter(m => m.group === 'landmark')],
    ];
    return `
      <div class="st-picker-drawer">
        <div class="st-picker-head">
          <span>勾选要放到雷达图上对比的模型（最多 7 个）</span>
          <button class="btn btn-sm" data-st-toggle-picker>收起</button>
        </div>
        <div class="st-picker-groups">
          ${groups.map(([title, list]) => `
            <div class="st-pg">
              <div class="st-pg-title">${title}</div>
              <div class="st-pg-chips">
                ${list.map(m => {
                  const checked = (state.radarIds || []).includes(m.id);
                  return `<button class="st-pick-chip ${checked ? 'active' : ''}" data-st-pin-radar="${esc(m.id)}">
                    ${esc(m.display_name.replace(' (WorkBuddy免费)', ' 免费'))}
                    <span class="mono">${m._weighted.score ?? '—'}</span>
                  </button>`;
                }).join('')}
              </div>
            </div>`).join('')}
        </div>
      </div>`;
  }

  function renderBreakdownRow(model, dims, esc) {
    const metaParts = [
      model.note,
      model.clients?.length ? `已同步客户端：${model.clients.join(' / ')}` : '',
      model.aa_intelligence_index != null ? `AA 综合智能指数：${model.aa_intelligence_index}` : '',
      model.pricing ? `输入 $${model.pricing.input} / 输出 $${model.pricing.output}（每 1M Tokens）` : '',
    ].filter(Boolean);

    return `
      <tr class="st-detail-row">
        <td colspan="12">
          <div class="st-detail-box">
            <div class="st-detail-head">
              <div>
                <strong>${esc(model.display_name)} · 分项成绩</strong>
                <div class="muted-sm">${esc(metaParts.join(' · ') || '官方独立评测子榜明细')}</div>
              </div>
              <span class="st-detail-cov mono">核心维度覆盖率 ${model._weighted.coveragePct}%</span>
            </div>
            <div class="st-detail-grid">
              ${dims.map(d => {
                const ds = model.dimensions?.[d.id] || {};
                const comps = ds.components || [];
                return `
                  <div class="st-dim-card" style="--dim-accent:${d.accent}">
                    <div class="st-dc-head">
                      <span><i class="st-dot" style="background:${d.accent}"></i>${esc(d.label)}</span>
                      <strong class="mono">${ds.display_score != null ? `${ds.display_score}分${ds.is_partial ? ' (部分)' : ''}` : '暂无评测'}</strong>
                    </div>
                    <div class="st-dc-comps">
                      ${comps.map(c => {
                        const pctVal = ds.score_kind === 'published' ? c.raw : c.percentile;
                        const fillW = pctVal != null ? Math.max(0, Math.min(100, pctVal)) : 0;
                        const rightText = c.raw != null
                          ? (ds.score_kind === 'published'
                            ? `${c.raw}${c.unit === '%' ? '%' : ''}`
                            : `原分 ${c.raw}${c.unit === '%' ? '%' : ''} · P${c.percentile}`)
                          : '未收录';
                        return `
                          <div class="st-comp-line">
                            <div class="st-comp-top">
                              <a href="${esc(c.source)}" target="_blank" rel="noopener noreferrer">${esc(c.label)}</a>
                              <span class="mono st-comp-w">${c.weight}%</span>
                            </div>
                            <div class="st-comp-bar-row">
                              <div class="st-comp-track"><div class="st-comp-fill" style="width:${fillW}%;background:${d.accent}"></div></div>
                              <span class="mono st-comp-val">${rightText}</span>
                            </div>
                          </div>`;
                      }).join('')}
                    </div>
                  </div>`;
              }).join('')}
            </div>
          </div>
        </td>
      </tr>`;
  }

  function bindStudioEvents(host, data, esc, iconFn, radarReadout, scatterReadout) {
    const rerender = () => renderStudio(host, data, esc, iconFn);

    host.querySelectorAll('[data-st-preset]').forEach(btn => {
      btn.onclick = () => {
        const pid = btn.dataset.stPreset;
        const found = (data.studio.presets || []).find(p => p.id === pid);
        if (!found) return;
        state.presetId = pid;
        state.weights = { ...found.weights };
        state.sortBy = 'weighted'; state.sortDir = 'desc';
        rerender();
        host.querySelector(`[data-st-preset="${pid}"]`)?.focus({preventScroll:true});
      };
    });

    const toggleW = host.querySelector('[data-st-toggle-weights]');
    if (toggleW) toggleW.onclick = () => {
      state.weightsOpen = !state.weightsOpen;
      rerender();
      host.querySelector('[data-st-toggle-weights]')?.focus({preventScroll:true});
    };
    host.querySelectorAll('[data-st-raw]').forEach(btn=>{
      btn.onclick=()=>{
        state.sortBy=btn.dataset.stRaw;
        state.sortDir='desc';
        rerender();
        const head=host.querySelector(`[data-st-sort="${state.sortBy}"]`);
        head?.focus({preventScroll:true});
        head?.scrollIntoView({block:'center',inline:'center'});
      };
    });
    host.querySelectorAll('[data-st-weight]').forEach(inp => {
      const key = inp.dataset.stWeight;
      inp.oninput = () => {
        inp.previousElementSibling.querySelector('strong').textContent = inp.value + ' 份';
        inp.setAttribute('aria-valuetext',inp.value + ' 份');
      };
      inp.onchange = () => {
        state.presetId = 'custom';
        state.weights[key] = Number(inp.value);
        state.sortBy = 'weighted'; state.sortDir = 'desc';
        rerender();
        host.querySelector(`[data-st-weight="${key}"]`)?.focus({preventScroll:true});
      };
    });

    host.querySelectorAll('[data-st-toggle-picker]').forEach(btn => {
      btn.onclick = () => { state.pickerOpen = !state.pickerOpen; rerender(); };
    });

    host.querySelectorAll('[data-st-rm-radar]').forEach(btn => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const id = btn.dataset.stRmRadar;
        state.radarIds = (state.radarIds || []).filter(x => x !== id);
        rerender();
      };
    });

    host.querySelectorAll('[data-st-pin-radar]').forEach(btn => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const id = btn.dataset.stPinRadar;
        const cur = state.radarIds || [];
        if (cur.includes(id)) {
          state.radarIds = cur.filter(x => x !== id);
        } else {
          state.radarIds = [...cur.slice(-6), id];
        }
        rerender();
      };
    });

    host.querySelectorAll('[data-radar-dim]').forEach(g => {
      g.onmouseenter = () => {
        host.querySelector('.st-radar-readout').outerHTML = radarReadout(g.dataset.radarDim);
      };
      g.onclick = () => {
        state.radarHoverDim = state.radarHoverDim === g.dataset.radarDim ? null : g.dataset.radarDim;
        rerender();
      };
    });

    host.querySelectorAll('[data-scatter-id]').forEach(el => {
      el.onmouseenter = () => {
        host.querySelector('.st-scatter-readout').outerHTML = scatterReadout(el.dataset.scatterId);
      };
      el.onclick = () => {
        const id = el.dataset.scatterId;
        state.scatterHoverId = id;
        state.expandedId = state.expandedId === id ? null : id;
        rerender();
      };
    });

    host.querySelectorAll('[data-st-filter]').forEach(btn => {
      btn.onclick = () => { state.filterGroup = btn.dataset.stFilter; rerender(); };
    });

    const restrCb = host.querySelector('[data-st-restr]');
    if (restrCb) restrCb.onchange = () => { state.showRestricted = restrCb.checked; rerender(); };

    const searchInp = host.querySelector('[data-st-search]');
    if (searchInp) {
      const search = event => {
        if (event.isComposing || state.search === searchInp.value) return;
        const { selectionStart, selectionEnd, selectionDirection } = searchInp;
        state.search = searchInp.value;
        rerender();
        const nextInp = host.querySelector('[data-st-search]');
        if (nextInp) {
          nextInp.focus({ preventScroll: true });
          nextInp.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
        }
      };
      searchInp.oninput = search;
      searchInp.oncompositionend = search;
    }

    host.querySelectorAll('[data-st-sort]').forEach(btn => {
      btn.onclick = () => {
        const key = btn.dataset.stSort;
        if (state.sortBy === key) state.sortDir = state.sortDir === 'desc' ? 'asc' : 'desc';
        else { state.sortBy = key; state.sortDir = key === 'cost' ? 'asc' : 'desc'; }
        rerender();
      };
    });

    host.querySelectorAll('[data-st-expand]').forEach(tr => {
      tr.onclick = (e) => {
        if (e.target.closest('button, a')) return;
        const id = tr.dataset.stExpand;
        state.expandedId = state.expandedId === id ? null : id;
        rerender();
      };
    });
  }

  function mountRoutingLadders(host, data, esc, iconFn) {
    if (!host) return;
    const ladders = data?.studio?.failover_ladders || [];
    if (!ladders.length) {
      host.innerHTML = '';
      return;
    }

    const renderTierNode = (node, roleLabel, roleCls) => {
      if (!node) {
        return `<div class="st-lad-node is-empty"><span class="st-lad-role">${roleLabel}</span><span class="muted-sm">暂无候选</span></div>`;
      }
      const priceStr = node.free ? '免费' : (node.blended_usd != null ? `$${Number(node.blended_usd).toFixed(2)}/M` : '—');
      const deltaStr = node.role !== 'primary' && node.delta != null
        ? `<span class="st-lad-delta mono">${node.delta >= 0 ? '+' : ''}${node.delta}</span>` : '';
      return `
        <div class="st-lad-node ${roleCls}">
          <div class="st-lad-node-top">
            <span class="st-lad-role">${roleLabel}</span>
            <span class="st-lad-score mono">${node.score ?? '—'}分 ${deltaStr}</span>
          </div>
          <div class="st-lad-model">
            ${brandImg(iconFn, node.id, esc)}
            <div>
              <strong>${esc(node.name)}</strong>
              <div class="muted-sm">${esc(node.channel)} · ${priceStr}</div>
            </div>
          </div>
          <div class="st-lad-foot mono">
            <span>14天 ${fmtCalls(node.calls_14d)}次</span>
            <span class="st-err-pill ${errClass(node.error_rate_14d)}">错 ${node.error_rate_14d ?? 0}%</span>
          </div>
        </div>`;
    };

    host.innerHTML = `
      <section class="ccs-card st-ladders-card" style="margin-bottom:14px">
        <div class="ccs-card-head">
          <div class="ccs-card-title"><i data-lucide="git-branch"></i>五个场景的备选模型</div>
          <span class="muted-sm">同档备选须跨供应商且分差不超过 12 分。仅供选型，榜单更新不会切换正在使用的模型。</span>
        </div>
        <div class="st-ladders-list">
          ${ladders.map(lad => `
            <div class="st-ladder-row" style="--dim-accent:${lad.accent}">
              <div class="st-lad-scene">
                <span class="st-lad-dot" style="background:${lad.accent}"></span>
                <strong>${esc(lad.label)}</strong>
                <span class="st-champ-w mono">预设 ${lad.daily_weight}%</span>
              </div>
              <div class="st-lad-chain">
                ${renderTierNode(lad.primary, 'L1 主力', 'is-l1')}
                <div class="st-lad-arrow">
                  <i data-lucide="arrow-right"></i>
                  <span>${lad.backup?.independent ? '跨商独立' : '暂无同档'}</span>
                </div>
                ${renderTierNode(lad.backup, 'L2 同档备选', 'is-l2')}
                <div class="st-lad-arrow">
                  <i data-lucide="arrow-right"></i>
                  <span>${!lad.safety_net ? '暂无候选' : lad.safety_net.free ? '免费兜底' : '低价兜底'}</span>
                </div>
                ${renderTierNode(lad.safety_net, 'L3 兜底防线', 'is-l3')}
              </div>
            </div>`).join('')}
        </div>
      </section>`;
    if (window.lucide?.createIcons) window.lucide.createIcons();
  }

  window.FleetModelStudio = {
    mountStudio: renderStudio,
    mountRoutingLadders,
  };
})();
