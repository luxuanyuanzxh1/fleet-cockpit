/* Theme-aware ECharts 5.5.1 engine for Fleet (#fleet) and Agents (#agents)
   Supports flicker-free incremental live streaming, multi-period history (live/24h/7d/30d/90d/1y),
   vector particle topology, transfer history & sleep analytics. */
(function () {
  'use strict';

  const instances = new Map();
  const liveBuffers = { book: [], mini: [] };
  const hoveredCharts = new Set();
  const hoverBound = new WeakSet();

  function fanRpmToPct(rpm, host, fanInfo) {
    const v = Number(rpm);
    if (!Number.isFinite(v)) return null;
    const maxRpm = Number(fanInfo?.max_rpm) || (host === 'mini' ? 4900 : 6550);
    const minRpm = Number(fanInfo?.min_rpm) || 0;
    if (v <= 0) return 0;
    if (maxRpm > minRpm && minRpm > 0 && v >= minRpm) {
      return Math.max(0, Math.min(100, Math.round(((v - minRpm) / (maxRpm - minRpm)) * 100)));
    }
    return Math.max(0, Math.min(100, Math.round((v / maxRpm) * 100)));
  }

  function bindHoverGuard(el, chart, onHover, onLeave) {
    if (!el) return;
    el._onChartHover = onHover || null;
    el._onChartLeave = onLeave || null;
    if (hoverBound.has(el)) return;
    hoverBound.add(el);
    el.addEventListener('pointerenter', () => hoveredCharts.add(el.id));
    el.addEventListener('pointerleave', () => {
      hoveredCharts.delete(el.id);
      if (typeof el._onChartLeave === 'function') el._onChartLeave();
    });
    chart.on('updateAxisPointer', (ev) => {
      const idx = ev?.axesInfo?.[0]?.value;
      if (Number.isInteger(idx) && typeof el._onChartHover === 'function') {
        el._onChartHover(idx);
      }
    });
  }

  function updateTelemetryMeta(host, statsText, liveHtml) {
    const statEl = document.querySelector(`[data-hw-stats="${host}"]`);
    if (statEl && statsText != null) statEl.textContent = statsText;
    const readEl = document.querySelector(`[data-hw-readout="${host}"]`);
    if (readEl && liveHtml != null) readEl.innerHTML = liveHtml;
  }

  function cssVar(name, fallback) {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  }

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function disposeAll() {
    instances.forEach((chart) => { try { chart.dispose(); } catch (_) {} });
    instances.clear();
  }

  function getChart(el) {
    if (!el || !window.echarts) return null;
    const prev = instances.get(el.id);
    if (prev && !prev.isDisposed()) {
      if (prev.getDom() === el) return prev;
      try { prev.dispose(); } catch (_) {}
    }
    const chart = window.echarts.init(el, null, { renderer: 'canvas' });
    instances.set(el.id, chart);
    return chart;
  }

  function ringCenterText(center, text, color) {
    return {
      type: 'group',
      left: center[0],
      top: center[1],
      // Position the group origin independently of the text bounds.
      bounding: 'raw',
      silent: true,
      z: 10,
      children: [{
        type: 'text',
        style: {
          text,
          align: 'center',
          verticalAlign: 'middle',
          fill: color,
          font: '600 13px system-ui, sans-serif',
          lineHeight: 17,
        },
      }],
    };
  }

  function themePalette() {
    const dark = isDark();
    return {
      dark,
      text1: cssVar('--text-1', dark ? '#f1f2f6' : '#0f172a'),
      text2: cssVar('--text-2', dark ? '#a6aab8' : '#475569'),
      text3: cssVar('--text-3', dark ? '#7d8292' : '#64748b'),
      bgCard: cssVar('--bg-card', dark ? '#181a20' : '#ffffff'),
      bgSubtle: cssVar('--bg-subtle', dark ? '#20232c' : '#f8fafc'),
      border: cssVar('--border', dark ? 'rgba(255,255,255,0.10)' : 'rgba(15,23,42,0.10)'),
      gridLine: dark ? 'rgba(255,255,255,0.055)' : 'rgba(15,23,42,0.055)',
      tipBg: dark ? 'rgba(24,26,32,0.96)' : 'rgba(255,255,255,0.97)',
      tipBorder: dark ? 'rgba(255,255,255,0.14)' : 'rgba(15,23,42,0.12)',
      blue: dark ? '#4c9aff' : '#2563eb',
      teal: dark ? '#2dd4bf' : '#0d9488',
      indigo: dark ? '#818cf8' : '#4f46e5',
      amber: dark ? '#fbbf24' : '#d97706',
      rose: dark ? '#fb7185' : '#e11d48',
      green: dark ? '#34d399' : '#16a34a',
    };
  }

  function fmtTsLabel(ts, period, idx, total) {
    if (typeof ts === 'string' && ts.length >= 16) {
      if (period === '24h') return ts.slice(11, 16);
      if (period === '7d' || period === '30d' || period === '90d') return ts.slice(5, 10);
      if (period === '1y') return ts.slice(0, 7);
      return ts.replace('T', ' ').slice(11, 19);
    }
    if (typeof ts === 'string' && ts.length === 10) return ts.slice(5);
    if (typeof ts === 'string' && ts.length === 7) return ts;
    if (typeof ts === 'number' && ts > 1e9) {
      const d = new Date(ts > 1e12 ? ts : ts * 1000);
      return d.toTimeString().slice(0, 8);
    }
    return `-${(total - 1 - idx) * 2}s`;
  }

  function fmtBytes(bytes) {
    const b = Number(bytes || 0);
    if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(2)} GB`;
    if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(2)} MB`;
    if (b >= 1024) return `${(b / 1024).toFixed(1)} KB`;
    return `${Math.round(b)} B`;
  }

  function mountTrafficChart(elId, history, accentDown, accentUp, period = 'live', incremental = false, host = '') {
    const el = document.getElementById(elId);
    if (!el || !window.echarts) return;
    const chart = getChart(el);
    if (!chart) return;
    if (incremental && hoveredCharts.has(elId)) return;

    const rows = Array.isArray(history) ? history.slice(-60) : [];
    const labels = rows.map((r, i) => fmtTsLabel(r.ts || r.t || r.time, period, i, rows.length));
    const rxVals = rows.map((r) => {
      const v = r.down_kbps ?? r.rx_kbps ?? (r.rx_bps != null ? r.rx_bps / 1024 : null);
      return v != null && Number.isFinite(Number(v)) ? Number(Number(v).toFixed(1)) : null;
    });
    const txVals = rows.map((r) => {
      const v = r.up_kbps ?? r.tx_kbps ?? (r.tx_bps != null ? r.tx_bps / 1024 : null);
      return v != null && Number.isFinite(Number(v)) ? Number(Number(v).toFixed(1)) : null;
    });
    const finiteRx = rxVals.filter((v) => v != null);
    const maxRx = finiteRx.length ? Math.max(...finiteRx) : 0;
    const avgRx = finiteRx.length ? finiteRx.reduce((a, b) => a + b, 0) / finiteRx.length : 0;
    const fmtKbps = (v) => (v == null ? '无采样' : (v >= 1024 ? `${(v / 1024).toFixed(2)} MB/s` : `${Number(v).toFixed(1)} KB/s`));
    const defaultLiveHtml = `<span class="mono" data-live-rate="${host}">↓${fmtKbps(rxVals[rxVals.length - 1])} / ↑${fmtKbps(txVals[txVals.length - 1])}</span>`;
    if (host) {
      updateTelemetryMeta(host, `均值 ↓${fmtKbps(avgRx)} · 峰值 ↓${fmtKbps(maxRx)}`, hoveredCharts.has(elId) ? null : defaultLiveHtml);
    }
    bindHoverGuard(el, chart, (idx) => {
      if (!host || idx < 0 || idx >= labels.length) return;
      updateTelemetryMeta(host, null, `<span class="muted-sm">${labels[idx]}</span> <strong class="mono">↓${fmtKbps(rxVals[idx])} / ↑${fmtKbps(txVals[idx])}</strong>`);
    }, () => {
      if (host) updateTelemetryMeta(host, null, defaultLiveHtml);
    });

    if (incremental && el.dataset.chartMode === `net:${period}`) {
      chart.setOption({
        animation: true,
        animationDurationUpdate: 480,
        animationEasingUpdate: 'cubicOut',
        xAxis: { data: labels.length ? labels : ['--'] },
        series: [{ data: rxVals.length ? rxVals : [0] }, { data: txVals.length ? txVals : [0] }],
      }, false);
      return;
    }
    el.dataset.chartMode = `net:${period}`;
    const p = themePalette();

    chart.setOption({
      animation: true,
      animationDuration: 360,
      animationDurationUpdate: 480,
      animationEasingUpdate: 'cubicOut',
      grid: { top: 24, right: 14, bottom: period !== 'live' && rows.length > 20 ? 32 : 22, left: 46 },
      tooltip: {
        trigger: 'axis',
        confine: true,
        backgroundColor: p.tipBg,
        borderColor: p.tipBorder,
        borderWidth: 1,
        padding: [8, 12],
        extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
        textStyle: { color: p.text1, fontSize: 12 },
        axisPointer: { type: 'line', lineStyle: { color: accentDown, width: 1, type: 'dashed' } },
        valueFormatter: fmtKbps,
      },
      legend: {
        top: 0,
        right: 4,
        itemWidth: 10,
        itemHeight: 3,
        textStyle: { color: p.text3, fontSize: 11 },
        data: ['下载', '上传'],
      },
      dataZoom: period !== 'live' && rows.length > 20 ? [{ type: 'inside' }, { type: 'slider', height: 12, bottom: 2, borderColor: 'transparent', fillerColor: 'rgba(37,99,235,0.14)', handleSize: 0, showDetail: false }] : [],
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: labels.length ? labels : ['--'],
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: p.text3, fontSize: 10.5, hideOverlap: true },
      },
      yAxis: {
        type: 'value',
        splitNumber: 2,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { lineStyle: { color: p.gridLine } },
        axisLabel: {
          color: p.text3,
          fontSize: 10.5,
          formatter: (v) => (v >= 1024 ? `${(v / 1024).toFixed(1)}M` : `${Math.round(v)}K`),
        },
      },
      series: [
        {
          name: '下载',
          type: 'line',
          smooth: 0.25,
          connectNulls: true,
          showSymbol: false,
          symbolSize: 5,
          lineStyle: { width: 1.8, color: accentDown },
          itemStyle: { color: accentDown },
          areaStyle: {
            color: {
              type: 'linear',
              x: 0, y: 0, x2: 0, y2: 1,
              colorStops: [
                { offset: 0, color: p.dark ? 'rgba(76,154,255,0.22)' : 'rgba(37,99,235,0.14)' },
                { offset: 1, color: 'rgba(37,99,235,0.00)' },
              ],
            },
          },
          data: rxVals.length ? rxVals : [0],
        },
        {
          name: '上传',
          type: 'line',
          smooth: 0.25,
          connectNulls: true,
          showSymbol: false,
          symbolSize: 5,
          lineStyle: { width: 1.5, color: accentUp },
          itemStyle: { color: accentUp },
          areaStyle: {
            color: {
              type: 'linear',
              x: 0, y: 0, x2: 0, y2: 1,
              colorStops: [
                { offset: 0, color: p.dark ? 'rgba(45,212,191,0.16)' : 'rgba(13,148,136,0.10)' },
                { offset: 1, color: 'rgba(13,148,136,0.00)' },
              ],
            },
          },
          data: txVals.length ? txVals : [0],
        },
      ],
    }, true);
  }

  function mountSingleTelemetryChart(elId, history, key, maxKey, label, unit, strokeColor, areaTopRgba, currentVal, period = 'live', incremental = false, opts = {}) {
    const el = document.getElementById(elId);
    if (!el || !window.echarts) return;
    const chart = getChart(el);
    if (!chart) return;
    if (incremental && hoveredCharts.has(elId)) return;
    const host = opts.host || '';
    const transform = typeof opts.transform === 'function' ? opts.transform : (v) => v;

    const rows = Array.isArray(history) ? history.slice(-60) : [];
    let labels = rows.map((r, i) => fmtTsLabel(r.ts || r.t || r.time, period, i, rows.length));
    let rawValues = rows.map((r) => (r?.[key] != null && Number.isFinite(Number(r[key])) ? Number(r[key]) : null));
    let values = rawValues.map((v) => (v == null ? null : transform(v)));
    const maxValues = maxKey ? rows.map((r) => (r?.[maxKey] != null && Number.isFinite(Number(r[maxKey])) ? transform(Number(r[maxKey])) : null)) : [];
    const hasPeak = period !== 'live' && maxValues.some((v) => v != null);
    const hasObserved = values.some((v) => v != null);
    const curTransformed = Number.isFinite(Number(currentVal)) ? transform(Number(currentVal)) : null;
    if (!hasObserved && curTransformed != null) {
      labels = ['当前读数'];
      rawValues = [Number(currentVal)];
      values = [curTransformed];
    }

    const finiteVals = values.filter((v) => v != null);
    const avgVal = finiteVals.length ? finiteVals.reduce((a, b) => a + b, 0) / finiteVals.length : null;
    const peakVal = finiteVals.length ? Math.max(...finiteVals) : null;
    const latestVal = finiteVals.length ? finiteVals[finiteVals.length - 1] : curTransformed;
    const fmtVal = (v) => (v == null ? '未采集' : `${Number(v).toFixed(unit === '%' && key === 'fan_rpm' ? 0 : 1)}${unit}`);
    const defaultLiveHtml = `当前 <strong class="mono">${fmtVal(latestVal)}</strong>`;
    const statsStr = finiteVals.length ? `均值 ${fmtVal(avgVal)} · 峰值 ${fmtVal(peakVal)}` : '正在累积样本';
    if (host) {
      updateTelemetryMeta(host, statsStr, hoveredCharts.has(elId) ? null : defaultLiveHtml);
    }
    bindHoverGuard(el, chart, (idx) => {
      if (!host || idx < 0 || idx >= labels.length) return;
      const v = values[idx];
      const extra = key === 'fan_rpm' && rawValues[idx] != null ? ` (${Math.round(rawValues[idx])} RPM)` : '';
      updateTelemetryMeta(host, null, `<span class="muted-sm">${labels[idx]}</span> <strong class="mono">${fmtVal(v)}${extra}</strong>`);
    }, () => {
      if (host) updateTelemetryMeta(host, null, defaultLiveHtml);
    });

    const modeTag = `${key}:${period}`;
    const lastIdx = values.length - 1;
    const lastPoint = lastIdx >= 0 && values[lastIdx] != null ? [[labels[lastIdx], values[lastIdx]]] : [];
    if (incremental && el.dataset.chartMode === modeTag && hasObserved) {
      chart.setOption({
        animation: true,
        animationDurationUpdate: 480,
        animationEasingUpdate: 'cubicOut',
        xAxis: { data: labels },
        series: [
          {
            data: values,
            markLine: avgVal != null ? { silent: true, symbol: 'none', data: [{ yAxis: Number(avgVal.toFixed(1)) }] } : undefined,
          },
          ...(hasPeak ? [{ data: maxValues }] : []),
          { data: lastPoint },
        ],
      }, false);
      return;
    }
    el.dataset.chartMode = modeTag;
    const p = themePalette();

    if (!hasObserved && !Number.isFinite(Number(currentVal))) {
      chart.setOption({
        title: {
          text: `暂无${label}历史采样（正在持续累积）`,
          left: 'center',
          top: 'middle',
          textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 },
        },
        xAxis: { show: false },
        yAxis: { show: false },
        series: [],
      }, true);
      return;
    }

    const allFinite = hasPeak ? finiteVals.concat(maxValues.filter((v) => v != null)) : finiteVals;
    const minV = allFinite.length ? Math.min(...allFinite) : 0;
    const maxV = allFinite.length ? Math.max(...allFinite) : 100;
    const isPctAxis = unit === '%';
    const yMin = isPctAxis ? 0 : Math.max(0, Math.floor((minV - Math.max(4, (maxV - minV) * 0.2)) / 5) * 5);
    const yMax = isPctAxis ? 100 : Math.ceil((maxV + Math.max(6, (maxV - minV) * 0.25)) / 5) * 5;

    const series = [
      {
        name: period === 'live' ? label : `${label}均值`,
        type: 'line',
        smooth: 0.32,
        connectNulls: true,
        showSymbol: finiteVals.length <= 2,
        symbol: 'circle',
        symbolSize: 6,
        lineStyle: { width: 2.1, color: strokeColor, shadowBlur: 6, shadowColor: areaTopRgba, shadowOffsetY: 3 },
        itemStyle: { color: strokeColor, borderColor: p.bgCard, borderWidth: 1.5 },
        markLine: avgVal != null ? {
          silent: true,
          symbol: 'none',
          lineStyle: { color: strokeColor, width: 1, type: 'dashed', opacity: 0.36 },
          label: {
            show: true,
            position: 'insideEndTop',
            formatter: `均值 ${fmtVal(avgVal)}`,
            color: p.text3,
            fontSize: 10,
            backgroundColor: p.bgCard,
            padding: [1, 4],
            borderRadius: 3,
          },
          data: [{ yAxis: Number(avgVal.toFixed(1)) }],
        } : undefined,
        areaStyle: {
          color: {
            type: 'linear',
            x: 0, y: 0, x2: 0, y2: 1,
            colorStops: [
              { offset: 0, color: areaTopRgba },
              { offset: 0.72, color: p.dark ? 'rgba(15,23,42,0.04)' : 'rgba(37,99,235,0.02)' },
              { offset: 1, color: 'rgba(0,0,0,0.00)' },
            ],
          },
        },
        data: values,
      },
    ];
    if (hasPeak) {
      series.push({
        name: `${label}峰值`,
        type: 'line',
        smooth: 0.3,
        connectNulls: true,
        showSymbol: false,
        lineStyle: { width: 1.2, type: 'dashed', color: strokeColor, opacity: 0.55 },
        itemStyle: { color: strokeColor },
        data: maxValues,
      });
    }
    series.push({
      name: '最新点',
      type: 'effectScatter',
      coordinateSystem: 'cartesian2d',
      silent: true,
      tooltip: { show: false },
      rippleEffect: { brushType: 'stroke', scale: 2.8, period: 3.6 },
      symbolSize: 6,
      itemStyle: { color: strokeColor, borderColor: p.bgCard, borderWidth: 1.5 },
      data: lastPoint,
    });

    chart.setOption({
      animation: true,
      animationDuration: 360,
      animationDurationUpdate: 480,
      animationEasingUpdate: 'cubicOut',
      grid: { top: hasPeak ? 26 : 16, right: 14, bottom: period !== 'live' && rows.length > 20 ? 32 : 24, left: 42 },
      tooltip: {
        trigger: 'axis',
        confine: true,
        backgroundColor: p.tipBg,
        borderColor: p.tipBorder,
        borderWidth: 1,
        padding: [8, 12],
        extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
        textStyle: { color: p.text1, fontSize: 12 },
        axisPointer: { type: 'line', lineStyle: { color: strokeColor, width: 1.2, type: 'dashed' } },
        formatter: (items) => {
          const hit = (items || []).find((x) => x.seriesType === 'line');
          if (!hit) return '';
          const idx = hit.dataIndex;
          const v = values[idx];
          const raw = rawValues[idx];
          const diff = avgVal != null && v != null ? v - avgVal : null;
          const diffStr = diff != null ? `<span style="color:${diff >= 0 ? p.amber : p.green};margin-left:6px">${diff >= 0 ? '+' : ''}${diff.toFixed(1)}${unit}</span>` : '';
          const rpmNote = key === 'fan_rpm' && raw != null ? `<div style="color:${p.text3};font-size:11px;margin-top:2px">转速：${Math.round(raw)} RPM</div>` : '';
          const peakLine = hasPeak && maxValues[idx] != null ? `<div style="color:${p.text3};font-size:11px;margin-top:2px">时段峰值：${fmtVal(maxValues[idx])}</div>` : '';
          return `<div style="font-size:11px;color:${p.text3};margin-bottom:3px">${labels[idx] || ''}</div><div style="font-weight:600">${label}：${fmtVal(v)}${diffStr}</div>${rpmNote}${peakLine}`;
        },
      },
      legend: hasPeak ? { top: 0, right: 4, itemWidth: 10, itemHeight: 3, textStyle: { color: p.text3, fontSize: 11 } } : { show: false },
      dataZoom: period !== 'live' && rows.length > 20 ? [{ type: 'inside' }, { type: 'slider', height: 12, bottom: 2, borderColor: 'transparent', fillerColor: 'rgba(37,99,235,0.14)', handleSize: 0, showDetail: false }] : [],
      xAxis: {
        type: 'category',
        boundaryGap: false,
        data: labels.length ? labels : ['--'],
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: p.text3, fontSize: 10.5, hideOverlap: true, margin: 8 },
      },
      yAxis: {
        type: 'value',
        interval: isPctAxis ? 50 : undefined,
        splitNumber: 2,
        min: yMin,
        max: yMax,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } },
        axisLabel: {
          color: p.text3,
          fontSize: 10.5,
          formatter: (v) => `${Math.round(v)}${unit === '%' ? '%' : unit === '°C' ? '°' : ''}`,
        },
      },
      series,
    }, true);
  }

  function mountHostTelemetry(host, metric, period, hw, netHistory, histPayload, incremental = false, fanInfo = null) {
    const elId = `ec-fleet-${host}-telemetry`;
    const p = themePalette();
    const rows = period === 'live'
      ? (liveBuffers[host].length ? liveBuffers[host] : ((hw && hw.history) || []))
      : ((histPayload && histPayload.points) || []);
    if (metric === 'net') {
      const src = period === 'live' ? netHistory : rows;
      mountTrafficChart(elId, src, host === 'mini' ? p.indigo : p.blue, p.teal, period, incremental, host);
    } else if (metric === 'temp') {
      mountSingleTelemetryChart(elId, rows, 'temperature_c', 'temp_max', '温度', '°C', p.amber, p.dark ? 'rgba(251,191,36,0.22)' : 'rgba(217,119,6,0.16)', hw?.temperature_c, period, incremental, { host });
    } else if (metric === 'fan') {
      mountSingleTelemetryChart(elId, rows, 'fan_rpm', 'fan_max', '风扇转速', '%', p.teal, p.dark ? 'rgba(45,212,191,0.22)' : 'rgba(13,148,136,0.16)', hw?.fan_rpm, period, incremental, {
        host,
        transform: (rpm) => fanRpmToPct(rpm, host, fanInfo),
      });
    } else {
      mountSingleTelemetryChart(elId, rows, 'cpu_pct', 'cpu_max', '处理器', '%', host === 'mini' ? p.indigo : p.blue, host === 'mini' ? (p.dark ? 'rgba(129,140,248,0.24)' : 'rgba(79,70,229,0.16)') : (p.dark ? 'rgba(76,154,255,0.24)' : 'rgba(37,99,235,0.16)'), hw?.cpu_pct, period, incremental, { host });
    }
  }

  function appendLiveSample(host, sample, state) {
    if (!liveBuffers[host].length) {
      const ov = state.overview || {};
      const hw = host === 'mini' ? ((ov.mini?.online ? ov.mini : ov.mini?.last_known)?.hardware || {}) : (ov.book?.hardware || {});
      if (Array.isArray(hw.history) && hw.history.length) {
        liveBuffers[host] = hw.history.slice(-45).map((r) => ({ ...r }));
      }
    }
    liveBuffers[host].push({
      ts: sample.ts || new Date().toTimeString().slice(0, 8),
      cpu_pct: sample.cpu_pct,
      memory_pct: sample.memory_pct,
      temperature_c: sample.temperature_c,
      fan_rpm: sample.fan_rpm,
      down_kbps: sample.down_kbps,
      up_kbps: sample.up_kbps,
    });
    if (liveBuffers[host].length > 50) liveBuffers[host].shift();

    const period = (state.fleetChartPeriod && state.fleetChartPeriod[host]) || 'live';
    if (period !== 'live') return;
    const metric = (state.fleetChartMetric && state.fleetChartMetric[host]) || 'cpu';
    const ov = state.overview || {};
    const hw = host === 'mini' ? ((ov.mini?.online ? ov.mini : ov.mini?.last_known)?.hardware || {}) : (ov.book?.hardware || {});
    const netHist = (ov.traffic && ov.traffic[host] && ov.traffic[host].history) || [];
    const fanInfo = state.fanState?.[host] || null;
    mountHostTelemetry(host, metric, 'live', hw, netHist, null, true, fanInfo);
  }

  function mountNetworkTopology(elId, state) {
    const el = document.getElementById(elId);
    if (!el) return;
    const ov = state.overview || {};
    const nh = state.networkHub || {};
    const ts = nh.tailscale || {};
    const bWifi = nh.book_wifi || {};
    const tr = ov.traffic || {};
    const cTr = tr.combined || {};
    const bTr = tr.book || {};
    const mTr = tr.mini || {};
    const miniOnline = ov.mini?.online === true;
    const tbUp = Boolean(bWifi.thunderbolt_up);
    const srUp = Boolean(bWifi.shadowrocket_1082);
    const tsOk = Boolean(ts.ok);
    const miniSample = miniOnline ? ov.mini : ov.mini?.last_known;
    const latencyMs = miniSample?.probe_latency_ms;
    const primaryTransport = tbUp ? '雷雳直连' : tsOk ? 'Tailscale P2P' : '无线/待恢复';
    const magpieReqs = Number(state.magpie?.trace?.summary?.requests_today || 0);
    const magpieLive = Array.isArray(state.magpie?.trace?.live_activity?.routes)
      ? state.magpie.trace.live_activity.routes.reduce((s, r) => s + (Number(r?.count) || 0), 0)
      : 0;

    const escHtml = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const fmtRate = (rx, tx) => (Number.isFinite(rx) || Number.isFinite(tx))
      ? `↓${Math.round(rx || 0)} / ↑${Math.round(tx || 0)} KB/s`
      : '等待采样';

    const bookActive = Number(bTr.rx_kbps || 0) + Number(bTr.tx_kbps || 0) > 1;
    const miniActive = miniOnline && (Number(mTr.rx_kbps || 0) + Number(mTr.tx_kbps || 0) > 1);

    const leftNodes = [
      {
        id: 'book',
        name: 'MacBook Pro',
        sub: `${bWifi.ip || '192.0.2.12'} · ${fmtRate(bTr.rx_kbps, bTr.tx_kbps)}`,
        icon: '/assets/icons/macbook.png',
        state: bookActive ? 'live' : 'ok',
        badge: bookActive ? '传输中' : '在线',
      },
      {
        id: 'mini',
        name: 'Mac mini 24h',
        sub: `192.0.2.11 · ${miniOnline ? fmtRate(mTr.rx_kbps, mTr.tx_kbps) : '离线'}`,
        icon: '/assets/icons/macmini.png',
        state: miniActive ? 'live' : miniOnline ? 'ok' : 'warn',
        badge: miniActive ? '传输中' : miniOnline ? '在线' : '离线',
      },
    ];

    const rightNodes = [
      {
        id: 'stk',
        name: 'A股行情加密隧道',
        sub: '端口 8794 · 5,558 股日线',
        icon: '/assets/icons/stocks.png',
        state: miniOnline ? 'live' : 'warn',
        badge: miniOnline ? '实时通' : '待恢复',
      },
      {
        id: 'gw',
        name: '模型网关 & 海外代理',
        sub: magpieLive > 0 ? `3425 · ${magpieLive} 路在途请求` : `3425 / 1082 · 今日 ${magpieReqs} 次`,
        icon: '/assets/icons/magpie.png',
        state: magpieLive > 0 ? 'live' : srUp ? 'ok' : 'warn',
        badge: magpieLive > 0 ? `调用中 ×${magpieLive}` : srUp ? '就绪' : '代理关',
      },
      {
        id: 'ssh',
        name: '远程切网 / 文件同步',
        sub: `${tbUp ? '雷雳 SSH' : 'Tailscale SSH'} · Obsidian 双向`,
        icon: '/assets/icons/terminal.png',
        state: miniOnline ? 'ok' : 'off',
        badge: miniOnline ? (Number.isFinite(latencyMs) ? `${latencyMs} ms` : '就绪') : '待机',
      },
    ];

    const healthItems = [
      { name: '雷雳桥接', detail: '10.77.77.x', state: tbUp ? 'ok' : 'off', badge: tbUp ? '已插线' : '未插线' },
      { name: 'Tailscale 内网', detail: `累计 ${ts.total_gb ?? 0} GB`, state: tsOk ? 'ok' : 'warn', badge: tsOk ? 'P2P 直连' : '检测中' },
      { name: 'Shadowrocket', detail: '127.0.0.1:1082', state: srUp ? 'ok' : 'warn', badge: srUp ? '在线' : '关闭' },
      { name: 'iPhone / iPad', detail: '192.0.2.13', state: 'off', badge: '待机' },
    ];

    const nodeHtml = (n) => `
      <div class="mp-topo-node st-${n.state}" data-topo-node="${n.id}">
        <img class="mp-topo-ico" src="${n.icon}" alt="" onerror="this.style.display='none'" />
        <div class="mp-topo-meta">
          <div class="mp-topo-name">${escHtml(n.name)}</div>
          <div class="mp-topo-sub mono">${escHtml(n.sub)}</div>
        </div>
        <span class="mp-topo-badge st-${n.state}">${escHtml(n.badge)}</span>
      </div>
    `;

    el.innerHTML = `
      <div class="mp-topo-wrap">
        <div class="mp-topo-stage">
          <svg class="mp-topo-svg" aria-hidden="true"></svg>
          <div class="mp-topo-col mp-topo-left">
            <div class="mp-topo-col-title">活跃设备</div>
            ${leftNodes.map(nodeHtml).join('')}
          </div>
          <div class="mp-topo-col mp-topo-center">
            <div class="mp-topo-col-title">组网中枢</div>
            <div class="mp-topo-hub st-${miniOnline || tbUp || tsOk ? 'live' : 'warn'}" data-topo-hub="1">
              <div class="mp-topo-hub-top">
                <span class="mp-topo-pulse"></span>
                <strong>${escHtml(primaryTransport)}</strong>
              </div>
              <div class="mp-topo-hub-rate mono">${escHtml(fmtRate(cTr.rx_kbps, cTr.tx_kbps))}</div>
              <div class="mp-topo-hub-sub">Tailscale ${ts.total_gb ?? 0} GB${Number.isFinite(latencyMs) ? ` · ${latencyMs} ms` : ''}</div>
            </div>
          </div>
          <div class="mp-topo-col mp-topo-right">
            <div class="mp-topo-col-title">承载业务</div>
            ${rightNodes.map(nodeHtml).join('')}
          </div>
        </div>
        <div class="mp-topo-health">
          <span class="mp-topo-health-label">通道连通性</span>
          ${healthItems.map((h) => `
            <span class="mp-topo-pill st-${h.state}">
              <span class="mp-topo-dot"></span>
              <strong>${escHtml(h.name)}</strong>
              <span class="mono">${escHtml(h.detail)}</span>
              <em>${escHtml(h.badge)}</em>
            </span>
          `).join('')}
        </div>
      </div>
    `;

    const drawCurves = () => {
      const stage = el.querySelector('.mp-topo-stage');
      const svg = el.querySelector('.mp-topo-svg');
      const hub = el.querySelector('[data-topo-hub]');
      if (!stage || !svg || !hub) return;
      const sRect = stage.getBoundingClientRect();
      if (!sRect.width || !sRect.height) return;
      const hRect = hub.getBoundingClientRect();
      const hubL = { x: hRect.left - sRect.left, y: hRect.top - sRect.top + hRect.height / 2 };
      const hubR = { x: hRect.right - sRect.left, y: hRect.top - sRect.top + hRect.height / 2 };
      svg.setAttribute('viewBox', `0 0 ${sRect.width} ${sRect.height}`);

      const parts = [];
      const addPath = (id, x1, y1, x2, y2, stateKey, color) => {
        const dx = Math.abs(x2 - x1) * 0.48;
        const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(x2 - dx).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
        const isLive = stateKey === 'live';
        const isOff = stateKey === 'off' || stateKey === 'warn';
        const stroke = isOff ? 'rgba(148,163,184,0.45)' : color;
        parts.push(`<path id="${id}" d="${d}" fill="none" stroke="${stroke}" stroke-width="${isLive ? 2 : 1.4}" stroke-opacity="${isLive ? 0.72 : 0.42}" ${isOff ? 'stroke-dasharray="4 4"' : ''} stroke-linecap="round" />`);
        if (isLive) {
          parts.push(`<circle r="3.2" fill="${color}" opacity="0.95"><animateMotion dur="2.4s" repeatCount="indefinite" rotate="auto"><mpath href="#${id}" /></animateMotion></circle>`);
        }
      };

      leftNodes.forEach((n, i) => {
        const dom = el.querySelector(`[data-topo-node="${n.id}"]`);
        if (!dom) return;
        const r = dom.getBoundingClientRect();
        const x1 = r.right - sRect.left;
        const y1 = r.top - sRect.top + r.height / 2;
        const color = n.id === 'book' ? '#2563eb' : '#0d9488';
        addPath(`mp-e-l-${i}`, x1, y1, hubL.x, hubL.y, n.state, color);
      });

      rightNodes.forEach((n, i) => {
        const dom = el.querySelector(`[data-topo-node="${n.id}"]`);
        if (!dom) return;
        const r = dom.getBoundingClientRect();
        const x2 = r.left - sRect.left;
        const y2 = r.top - sRect.top + r.height / 2;
        const color = n.id === 'gw' ? '#6366f1' : n.id === 'stk' ? '#0d9488' : '#2563eb';
        addPath(`mp-e-r-${i}`, hubR.x, hubR.y, x2, y2, n.state, color);
      });

      svg.innerHTML = parts.join('');
    };

    requestAnimationFrame(drawCurves);
    setTimeout(drawCurves, 80);
  }

  function mountTransferHistory(elId, data) {
    const el = document.getElementById(elId);
    if (!el || !window.echarts) return;
    const chart = getChart(el);
    if (!chart) return;
    const p = themePalette();
    const rows = (data && data.points) || [];
    if (!rows.length) {
      chart.setOption({
        title: { text: '暂无传输历史样本', left: 'center', top: 'middle', textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 } },
        xAxis: { show: false },
        yAxis: { show: false },
        series: [],
      }, true);
      return;
    }
    const labels = rows.map((pt) => (data.bucket === 'hour' ? pt.time.slice(11) : data.bucket === 'day' ? pt.time.slice(5) : pt.time.slice(2)));
    const rxMb = rows.map((pt) => (pt.rx_bytes != null ? Number((pt.rx_bytes / (1024 ** 2)).toFixed(2)) : null));
    const txMb = rows.map((pt) => (pt.tx_bytes != null ? Number((pt.tx_bytes / (1024 ** 2)).toFixed(2)) : null));

    chart.setOption({
      animation: false,
      grid: { top: 26, right: 12, bottom: rows.length > 26 ? 32 : 22, left: 48 },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        backgroundColor: p.tipBg,
        borderColor: p.tipBorder,
        borderWidth: 1,
        textStyle: { color: p.text1, fontSize: 12 },
        formatter: (items) => {
          const idx = items[0]?.dataIndex ?? 0;
          const pt = rows[idx];
          if (!pt || pt.rx_bytes == null) return `<strong>${pt?.time || ''}</strong><br/>暂无采样`;
          return `<strong>${pt.time}</strong><br/>总计：${fmtBytes((pt.rx_bytes || 0) + (pt.tx_bytes || 0))}<br/>下载：${fmtBytes(pt.rx_bytes)}<br/>上传：${fmtBytes(pt.tx_bytes)}`;
        },
      },
      legend: { top: 0, right: 4, itemWidth: 10, itemHeight: 8, textStyle: { color: p.text3, fontSize: 11 }, data: ['下载', '上传'] },
      dataZoom: rows.length > 26 ? [{ type: 'inside' }, { type: 'slider', height: 12, bottom: 2, borderColor: 'transparent', fillerColor: 'rgba(37,99,235,0.14)', handleSize: 0, showDetail: false }] : [],
      xAxis: {
        type: 'category',
        data: labels,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: p.text3, fontSize: 10.5, hideOverlap: true },
      },
      yAxis: {
        type: 'value',
        splitNumber: 2,
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { lineStyle: { color: p.gridLine } },
        axisLabel: { color: p.text3, fontSize: 10.5, formatter: (v) => (v >= 1024 ? `${(v / 1024).toFixed(1)}G` : `${Math.round(v)}M`) },
      },
      series: [
        { name: '下载', type: 'bar', stack: 't', barMaxWidth: 14, itemStyle: { color: p.blue, borderRadius: [0, 0, 2, 2] }, data: rxMb },
        { name: '上传', type: 'bar', stack: 't', barMaxWidth: 14, itemStyle: { color: p.teal, borderRadius: [3, 3, 0, 0] }, data: txMb },
      ],
    }, true);
  }

  function mountSleepHistory(elId, historyPayload) {
    const el = document.getElementById(elId);
    if (!el || !window.echarts) return;
    const chart = getChart(el);
    if (!chart) return;
    const p = themePalette();
    const items = (historyPayload && historyPayload.items) || [];
    if (!items.length) {
      chart.setOption({
        title: { text: '所选时段暂无防休眠记录', left: 'center', top: 'middle', textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 } },
        xAxis: { show: false },
        yAxis: { show: false },
        series: [],
      }, true);
      return;
    }
    const byDay = new Map();
    for (const it of items) {
      const day = String(it.started_at || '').slice(0, 10);
      if (!day) continue;
      const cur = byDay.get(day) || { sec: 0, count: 0 };
      cur.sec += Number(it.duration_sec || 0);
      cur.count += 1;
      byDay.set(day, cur);
    }
    const days = Array.from(byDay.keys()).sort();
    const mins = days.map((d) => Number((byDay.get(d).sec / 60).toFixed(1)));
    const counts = days.map((d) => byDay.get(d).count);

    chart.setOption({
      animation: false,
      grid: { top: 26, right: 34, bottom: 22, left: 42 },
      tooltip: {
        trigger: 'axis',
        backgroundColor: p.tipBg,
        borderColor: p.tipBorder,
        borderWidth: 1,
        textStyle: { color: p.text1, fontSize: 12 },
      },
      legend: { top: 0, right: 4, itemWidth: 10, itemHeight: 8, textStyle: { color: p.text3, fontSize: 11 }, data: ['累计时长 (分)', '启动次数'] },
      xAxis: {
        type: 'category',
        data: days.map((d) => d.slice(5)),
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: p.text3, fontSize: 10.5, hideOverlap: true },
      },
      yAxis: [
        {
          type: 'value',
          splitNumber: 2,
          axisLine: { show: false },
          axisTick: { show: false },
          splitLine: { lineStyle: { color: p.gridLine } },
          axisLabel: { color: p.text3, fontSize: 10.5, formatter: '{value}m' },
        },
        {
          type: 'value',
          minInterval: 1,
          splitNumber: 2,
          axisLine: { show: false },
          axisTick: { show: false },
          splitLine: { show: false },
          axisLabel: { color: p.text3, fontSize: 10.5, formatter: '{value}次' },
        },
      ],
      series: [
        { name: '累计时长 (分)', type: 'bar', barMaxWidth: 18, itemStyle: { color: p.indigo, borderRadius: [4, 4, 0, 0] }, data: mins },
        { name: '启动次数', type: 'line', yAxisIndex: 1, smooth: 0.25, symbolSize: 5, lineStyle: { width: 1.8, color: p.amber }, itemStyle: { color: p.amber }, data: counts },
      ],
    }, true);
  }

  function mountTailscaleBar(elId, peers) {
    const el = document.getElementById(elId);
    if (!el || !window.echarts) return;
    const chart = getChart(el);
    if (!chart) return;

    const list = (Array.isArray(peers) ? peers : []).slice(0, 6);
    const names = list.map((p) => p.hostname || p.ip || '未知节点');
    const rx = list.map((p) => Number(p.rx_gb || 0));
    const tx = list.map((p) => Number(p.tx_gb || 0));
    const p = themePalette();

    chart.setOption({
      animation: false,
      grid: { top: 24, right: 18, bottom: 20, left: 124 },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        backgroundColor: p.tipBg,
        borderColor: p.tipBorder,
        borderWidth: 1,
        textStyle: { color: p.text1, fontSize: 12 },
        valueFormatter: (v) => `${Number(v || 0).toFixed(2)} GB`,
      },
      legend: {
        top: 0,
        right: 4,
        itemWidth: 10,
        itemHeight: 8,
        textStyle: { color: p.text3, fontSize: 11 },
        data: ['下载 (GB)', '上传 (GB)'],
      },
      xAxis: {
        type: 'value',
        splitNumber: 2,
        splitLine: { lineStyle: { color: p.gridLine } },
        axisLabel: { color: p.text3, fontSize: 10.5, formatter: '{value}G' },
      },
      yAxis: {
        type: 'category',
        inverse: true,
        data: names.length ? names : ['暂无节点'],
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: p.text2, fontSize: 11.5, width: 112, overflow: 'truncate' },
      },
      series: [
        { name: '下载 (GB)', type: 'bar', stack: 'total', barMaxWidth: 12, itemStyle: { color: p.blue, borderRadius: [3, 0, 0, 3] }, data: rx.length ? rx : [0] },
        { name: '上传 (GB)', type: 'bar', stack: 'total', barMaxWidth: 12, itemStyle: { color: p.teal, borderRadius: [0, 3, 3, 0] }, data: tx.length ? tx : [0] },
      ],
    }, true);
  }

  function mountAgentsBar(elId, data) {
    const el = document.getElementById(elId);
    if (!el || !window.echarts) return;
    const chart = getChart(el);
    if (!chart) return;
    const p = themePalette();

    const categories = ['Book', 'Mini 24h', '抢修实单', '冷却抑制', '活跃写锁', '待审高风险'];
    const values = [
      Number(data.bookCount || 0),
      Number(data.miniCount || 0),
      Number(data.dispatched || 0),
      Number(data.suppressed || 0),
      Number(data.locks || 0),
      Number(data.highRisk || 0),
    ];
    const colors = [p.blue, p.teal, p.green, p.text3, p.amber, p.rose];

    chart.setOption({
      animation: true,
      animationDuration: 420,
      animationEasing: 'cubicOut',
      grid: { top: 20, right: 16, bottom: 26, left: 36 },
      tooltip: {
        trigger: 'axis',
        confine: true,
        axisPointer: { type: 'shadow' },
        backgroundColor: p.tipBg,
        borderColor: p.tipBorder,
        borderWidth: 1,
        padding: [8, 12],
        extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
        textStyle: { color: p.text1, fontSize: 12 },
      },
      xAxis: {
        type: 'category',
        data: categories,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: p.text2, fontSize: 11, interval: 0 },
      },
      yAxis: {
        type: 'value',
        minInterval: 1,
        splitNumber: 3,
        splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } },
        axisLabel: { color: p.text3, fontSize: 10.5 },
      },
      series: [
        {
          type: 'bar',
          barMaxWidth: 26,
          data: values.map((v, i) => ({
            value: v,
            itemStyle: { color: colors[i], borderRadius: [5, 5, 0, 0] },
          })),
          label: { show: true, position: 'top', color: p.text2, fontSize: 11, fontWeight: 600 },
        },
      ],
    }, true);
  }

  function renderHubTopology(el, cfg) {
    if (!el) return;
    const escHtml = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const leftNodes = cfg.leftNodes || [];
    const rightNodes = cfg.rightNodes || [];
    const hub = cfg.hub || {};
    const healthItems = cfg.healthItems || [];
    const nodeHtml = (n) => `
      <div class="mp-topo-node st-${n.state || 'ok'}" data-topo-node="${escHtml(n.id)}">
        ${n.icon ? `<img class="mp-topo-ico" src="${escHtml(n.icon)}" alt="" onerror="this.style.display='none'" />` : ''}
        <div class="mp-topo-meta">
          <div class="mp-topo-name">${escHtml(n.name)}</div>
          <div class="mp-topo-sub mono">${escHtml(n.sub || '')}</div>
        </div>
        <span class="mp-topo-badge st-${n.state || 'ok'}">${escHtml(n.badge || '')}</span>
      </div>
    `;
    el.innerHTML = `
      <div class="mp-topo-wrap">
        <div class="mp-topo-stage">
          <svg class="mp-topo-svg" aria-hidden="true"></svg>
          <div class="mp-topo-col mp-topo-left">
            <div class="mp-topo-col-title">${escHtml(cfg.leftTitle || '入口与来源')}</div>
            ${leftNodes.map(nodeHtml).join('')}
          </div>
          <div class="mp-topo-col mp-topo-center">
            <div class="mp-topo-col-title">${escHtml(cfg.centerTitle || '中枢')}</div>
            <div class="mp-topo-hub st-${hub.state || 'live'}" data-topo-hub="1">
              <div class="mp-topo-hub-top">
                <span class="mp-topo-pulse"></span>
                <strong>${escHtml(hub.title || '')}</strong>
              </div>
              <div class="mp-topo-hub-rate mono">${escHtml(hub.metric || '')}</div>
              <div class="mp-topo-hub-sub">${escHtml(hub.sub || '')}</div>
            </div>
          </div>
          <div class="mp-topo-col mp-topo-right">
            <div class="mp-topo-col-title">${escHtml(cfg.rightTitle || '执行与输出')}</div>
            ${rightNodes.map(nodeHtml).join('')}
          </div>
        </div>
        ${healthItems.length ? `
          <div class="mp-topo-health">
            <span class="mp-topo-health-label">${escHtml(cfg.healthLabel || '状态总览')}</span>
            ${healthItems.map((h) => `
              <span class="mp-topo-pill st-${h.state || 'ok'}">
                <span class="mp-topo-dot"></span>
                <strong>${escHtml(h.name)}</strong>
                <span class="mono">${escHtml(h.detail || '')}</span>
                <em>${escHtml(h.badge || '')}</em>
              </span>
            `).join('')}
          </div>
        ` : ''}
      </div>
    `;
    const uid = el.id || 'topo';
    const drawCurves = () => {
      const stage = el.querySelector('.mp-topo-stage');
      const svg = el.querySelector('.mp-topo-svg');
      const hubEl = el.querySelector('[data-topo-hub]');
      if (!stage || !svg || !hubEl) return;
      const sRect = stage.getBoundingClientRect();
      if (!sRect.width || !sRect.height) return;
      const hRect = hubEl.getBoundingClientRect();
      const hubL = { x: hRect.left - sRect.left, y: hRect.top - sRect.top + hRect.height / 2 };
      const hubR = { x: hRect.right - sRect.left, y: hRect.top - sRect.top + hRect.height / 2 };
      svg.setAttribute('viewBox', `0 0 ${sRect.width} ${sRect.height}`);
      const parts = [];
      const addPath = (id, x1, y1, x2, y2, stateKey, color) => {
        const dx = Math.abs(x2 - x1) * 0.48;
        const d = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(x2 - dx).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
        const isLive = stateKey === 'live';
        const isOff = stateKey === 'off' || stateKey === 'warn';
        const stroke = isOff ? 'rgba(148,163,184,0.45)' : color;
        parts.push(`<path id="${id}" d="${d}" fill="none" stroke="${stroke}" stroke-width="${isLive ? 2 : 1.4}" stroke-opacity="${isLive ? 0.72 : 0.42}" ${isOff ? 'stroke-dasharray="4 4"' : ''} stroke-linecap="round" />`);
        if (isLive) {
          parts.push(`<circle r="3.2" fill="${color}" opacity="0.95"><animateMotion dur="2.4s" repeatCount="indefinite" rotate="auto"><mpath href="#${id}" /></animateMotion></circle>`);
        }
      };
      leftNodes.forEach((n, i) => {
        const dom = el.querySelector(`[data-topo-node="${n.id}"]`);
        if (!dom) return;
        const r = dom.getBoundingClientRect();
        addPath(`${uid}-l-${i}`, r.right - sRect.left, r.top - sRect.top + r.height / 2, hubL.x, hubL.y, n.state, n.color || '#2563eb');
      });
      rightNodes.forEach((n, i) => {
        const dom = el.querySelector(`[data-topo-node="${n.id}"]`);
        if (!dom) return;
        const r = dom.getBoundingClientRect();
        addPath(`${uid}-r-${i}`, hubR.x, hubR.y, r.left - sRect.left, r.top - sRect.top + r.height / 2, n.state, n.color || '#0d9488');
      });
      svg.innerHTML = parts.join('');
    };
    requestAnimationFrame(drawCurves);
    setTimeout(drawCurves, 80);
  }

  function mountAgentsTopology(elId, state) {
    const el = document.getElementById(elId);
    if (!el) return;
    const ag = state.agents || {};
    const hi = state.hermesIncidents || {};
    const lk = state.agentLocks || {};
    const bookCount = (ag.book_agents || []).length;
    const miniCount = (ag.mini_agents || []).length;
    const hiEnabled = hi.config?.enabled !== false;
    const hiHourly = Number(hi.dispatches_last_hour || 0);
    const locks = Number(lk.active_count || 0);
    const highRisk = (ag.high_risk_approvals || []).length;
    renderHubTopology(el, {
      leftTitle: '派单与触发入口',
      centerTitle: '双机协作中枢',
      rightTitle: '执行阵营',
      healthLabel: '协作护栏',
      leftNodes: [
        { id: 'feishu-sa', name: '飞书总控派单', sub: 'Super Agent 指定模型与 Harness', icon: '/assets/icons/feishu.png', state: 'live', badge: '在线', color: '#2563eb' },
        { id: 'hermes-bus', name: 'Hermes 抢修总线', sub: `近1h 派发 ${hiHourly} 次 · 累计 ${hi.stats?.total_dispatched || 0} 单`, icon: '/assets/icons/hermes.png', state: hiEnabled ? 'live' : 'warn', badge: hiEnabled ? '事件驱动' : '暂停', color: '#0d9488' },
      ],
      hub: {
        title: 'Agent Guard 防碰撞总控',
        metric: `${bookCount + miniCount} 个智能体 · ${locks} 把活跃锁`,
        sub: `同步总线 v${state.syncBus?.version ?? 1} · 同文件单写保护`,
        state: 'live',
      },
      rightNodes: [
        { id: 'book-team', name: 'MacBook 主力机阵营', sub: 'Codex / Claude / WorkBuddy / Cursor', icon: '/assets/icons/macbook.png', state: 'live', badge: `${bookCount} 个`, color: '#2563eb' },
        { id: 'mini-team', name: 'Mac mini 24h 阵营', sub: 'Hermes 巡检 + 飞书六人专职团', icon: '/assets/icons/macmini.png', state: 'live', badge: `${miniCount} 个`, color: '#0d9488' },
      ],
      healthItems: [
        { name: '文件写锁', detail: locks ? `${locks} 租约占用` : '空闲无冲突', state: locks ? 'warn' : 'ok', badge: locks ? '保护中' : '畅通' },
        { name: '待审高风险', detail: `${highRisk} 项`, state: highRisk ? 'warn' : 'ok', badge: highRisk ? '待批' : '已清零' },
        { name: 'Hermes 抢修', detail: `冷却 ${hi.config?.cooldown_minutes || 15}m`, state: hiEnabled ? 'ok' : 'warn', badge: hiEnabled ? '开启' : '关闭' },
      ],
    });
  }

  function mountAutomations(state) {
    const au = state.automations || {};
    const wf = au.weflow || {};
    const tasks = au.tasks || [];
    const okCnt = tasks.filter((t) => t.status === 'ok').length;
    const warnCnt = tasks.filter((t) => t.status === 'warn').length;
    const errCnt = tasks.filter((t) => t.status === 'err').length;
    const pausedCnt = tasks.filter((t) => t.status === 'paused').length;

    const topoEl = document.getElementById('ec-automations-topology');
    if (topoEl) {
      renderHubTopology(topoEl, {
        leftTitle: '触发来源',
        centerTitle: '自动化调度中枢',
        rightTitle: '执行与落盘',
        healthLabel: '通道健康度',
        leftNodes: [
          { id: 'src-cron', name: '定时计划 (Cron)', sub: 'LaunchAgent + Hermes 24h 排程', icon: '/assets/icons/clock.png', state: au.cron_count ? 'live' : 'off', badge: `${au.cron_count || 0} 项`, color: '#2563eb' },
          { id: 'src-evt', name: '消息与事件触发', sub: '钉钉 / 邮箱验证码 / 微信 / 视频链接', icon: '/assets/icons/dingtalk.png', state: au.event_count ? 'live' : 'off', badge: `${au.event_count || 0} 项`, color: '#0d9488' },
          { id: 'src-media', name: '收藏与音视频源', sub: 'B站 / 小红书 / 抖音 / 夸克 / YouTube', icon: '/assets/icons/bilibili.png', state: 'ok', badge: '按需转写', color: '#6366f1' },
        ],
        hub: {
          title: '双机零 Token 守底 + Hermes',
          metric: `${okCnt}/${au.total || tasks.length} 项正常`,
          sub: au.abnormal_count ? `${au.abnormal_count} 项待处理` : '全部自动化健康运行',
          state: au.abnormal_count ? 'warn' : 'live',
        },
        rightNodes: [
          { id: 'dst-obs', name: 'Obsidian 知识库', sub: '视频笔记 · 日报 · 个人记忆同步', icon: '/assets/icons/obsidian.png', state: 'live', badge: '双机同步', color: '#6366f1' },
          { id: 'dst-stk', name: 'StockDB & 行情对账', sub: '8794 实时流 + 收盘补齐校验', icon: '/assets/icons/stocks.png', state: 'live', badge: '日线/分钟', color: '#0d9488' },
          { id: 'dst-fs', name: '飞书卡片推送', sub: '微信日报 · 告警 · 余额提醒', icon: '/assets/icons/feishu.png', state: 'ok', badge: '已接通', color: '#2563eb' },
        ],
        healthItems: [
          { name: 'WeFlow 5031', detail: '微信消息采集', state: wf.ok ? 'ok' : 'warn', badge: wf.ok ? '已通' : '待查' },
          { name: '定时任务', detail: `${au.cron_count || 0} 项`, state: 'ok', badge: '已排程' },
          { name: '消息触发', detail: `${au.event_count || 0} 项`, state: 'ok', badge: '实时监听' },
          { name: '待处理异常', detail: `${au.abnormal_count || 0} 项`, state: au.abnormal_count ? 'warn' : 'ok', badge: au.abnormal_count ? '需关注' : '清零' },
        ],
      });
    }

    const sumEl = document.getElementById('ec-auto-summary');
    if (sumEl && window.echarts) {
      const chart = getChart(sumEl);
      const p = themePalette();
      if (chart) {
        const center = ['50%', '44%'];
        chart.setOption({
          animation: true,
          animationDuration: 420,
          tooltip: {
            trigger: 'item',
            confine: true,
            backgroundColor: p.tipBg,
            borderColor: p.tipBorder,
            borderWidth: 1,
            padding: [8, 12],
            extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
            textStyle: { color: p.text1, fontSize: 12 },
            formatter: '{b}：<strong>{c}</strong> 项 ({d}%)',
          },
          legend: { bottom: 0, itemWidth: 10, itemHeight: 8, textStyle: { color: p.text3, fontSize: 11 } },
          series: [{
            type: 'pie',
            radius: ['52%', '74%'],
            center,
            avoidLabelOverlap: true,
            itemStyle: { borderRadius: 5, borderColor: p.bgCard, borderWidth: 2 },
            label: { show: false },
            data: [
              { name: '正常运行', value: okCnt, itemStyle: { color: p.green } },
              { name: '待处理', value: warnCnt, itemStyle: { color: p.amber } },
              { name: '异常', value: errCnt, itemStyle: { color: p.rose } },
              { name: '已暂停', value: pausedCnt, itemStyle: { color: p.text3 } },
            ].filter((x) => x.value > 0),
          }],
          graphic: [ringCenterText(center, `${okCnt}/${au.total || tasks.length}\n正常`, p.text1)],
        }, true);
      }
    }
  }

  function mountHorizontalBars(elId, items, color) {
    const el = document.getElementById(elId);
    if (!el || !window.echarts) return;
    const chart = getChart(el);
    if (!chart) return;
    const p = themePalette();
    const rows = (items || []).slice(0, 8);
    if (!rows.length) {
      chart.setOption({ title: { text: '暂无统计数据', left: 'center', top: 'middle', textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 } }, xAxis: { show: false }, yAxis: { show: false }, series: [] }, true);
      return;
    }
    chart.setOption({
      animation: true,
      animationDuration: 420,
      grid: { top: 8, right: 56, bottom: 16, left: 118 },
      tooltip: {
        trigger: 'axis',
        confine: true,
        axisPointer: { type: 'shadow' },
        backgroundColor: p.tipBg,
        borderColor: p.tipBorder,
        borderWidth: 1,
        padding: [8, 12],
        extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
        textStyle: { color: p.text1, fontSize: 12 },
        formatter: (arr) => {
          const idx = arr[0]?.dataIndex ?? 0;
          const it = rows[idx];
          return it ? `<strong>${it.label}</strong><br/>${it.display || it.value}` : '';
        },
      },
      xAxis: { type: 'value', splitNumber: 2, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10.5 } },
      yAxis: { type: 'category', inverse: true, data: rows.map((r) => r.label), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text2, fontSize: 11, width: 110, overflow: 'truncate' } },
      series: [{
        type: 'bar',
        barMaxWidth: 14,
        itemStyle: { color, borderRadius: [0, 5, 5, 0] },
        label: { show: true, position: 'right', color: p.text2, fontSize: 11, fontWeight: 600, formatter: (x) => rows[x.dataIndex]?.short || x.value },
        data: rows.map((r) => Number(r.value || 0)),
      }],
    }, true);
  }

  function mountQuant(state) {
    const q = state.quant || {};
    const swarm = q.factor_swarm || {};
    const swTotals = swarm.totals || {};
    const swBudget = swarm.budget || {};
    const fa = q.factor_audit || {};
    const turbo = q.turbo_engine || {};
    const p = themePalette();

    const topoEl = document.getElementById('ec-quant-topology');
    if (topoEl) {
      renderHubTopology(topoEl, {
        leftTitle: '行情与数据源',
        centerTitle: '量化因子引擎',
        rightTitle: '因子库与产出',
        healthLabel: '量化状态',
        leftNodes: [
          { id: 'q-rt', name: 'A股实时行情 (8794)', sub: `${q.quotes_count || 0} 只标的 · ${q.minute_latest || '实时流'}`, icon: '/assets/icons/stocks.png', state: q.realtime_connected ? 'live' : 'warn', badge: q.realtime_connected ? '实时通' : '休市/离线', color: '#2563eb' },
          { id: 'q-amv', name: '活跃市值 (0AMV)', sub: `标的 ${q.amv_float_shares_count || '--'} · 实时结构`, icon: '/assets/icons/compass.png', state: 'ok', badge: '已同步', color: '#0d9488' },
          { id: 'q-db', name: 'StockDB 历史主库', sub: `${(q.sources || []).length} 路多源复权日线/分钟`, icon: '/assets/icons/postgres.png', state: 'ok', badge: '收盘对账', color: '#6366f1' },
        ],
        hub: {
          title: 'Mac mini 24h 量化中枢',
          metric: `PASS ${swTotals.pass || 0} · 评估 ${swTotals.evaluated || 0}`,
          sub: `第 ${swarm.wave || 0} 波 · 额度已用 ${Number(swBudget.pct_used || 0).toFixed(1)}%`,
          state: swarm.running ? 'live' : 'ok',
        },
        rightNodes: [
          { id: 'q-audit', name: '经典审计因子库', sub: `${fa.total_factors || 0} 因子 · ${fa.consistent_positive_alpha || 0} 稳定 Alpha`, icon: '/assets/icons/factors.png', state: 'ok', badge: '零前视', color: '#0d9488' },
          { id: 'q-swarm', name: '多模型蜂群挖掘', sub: `${Object.keys(swarm.by_model || {}).length} 路模型并行回测`, icon: '/assets/icons/quant.png', state: swarm.running ? 'live' : 'ok', badge: swarm.running ? '运行中' : '待命', color: '#6366f1' },
          { id: 'q-turbo', name: 'Turbo 10核遗传引擎', sub: `已测 ${turbo.tested_total || 0} · ${turbo.throughput_per_min || 0} 个/分`, icon: '/assets/icons/macmini.png', state: 'ok', badge: `PASS ${turbo.pass_total || 0}`, color: '#2563eb' },
        ],
        healthItems: [
          { name: '腾讯 8794', detail: `${q.quotes_count || 0} 股`, state: q.realtime_connected ? 'ok' : 'warn', badge: q.realtime_connected ? '在线' : '离线' },
          { name: '零前视校验', detail: `${fa.total_factors || 0} 经典因子`, state: 'ok', badge: '100% 通过' },
          { name: '额度使用率', detail: `${Number(swBudget.pct_used || 0).toFixed(1)}%`, state: 'ok', badge: `第 ${swarm.wave || 0} 波` },
        ],
      });
    }

    const libItems = Object.entries(fa.libraries || {}).map(([lb, cnt]) => ({
      label: lb,
      value: Number(cnt || 0),
      short: `${cnt}`,
      display: `${cnt} 个通过审计的经典因子`,
    }));
    const swarmItems = Object.entries(swarm.by_model || {}).map(([m, info]) => ({
      label: `${m} (${info.lanes || 0}路)`,
      value: Number(info.pass || 0),
      short: `${info.pass || 0}`,
      display: `PASS ${info.pass || 0} / 评估 ${info.evaluated || 0}`,
    }));
    mountHorizontalBars('ec-quant-libs', libItems, p.teal);
    mountHorizontalBars('ec-quant-swarm', swarmItems, p.indigo);
  }

  function mountLedger(state) {
    const ld = state.ledger || {};
    const p = themePalette();
    const dailyEl = document.getElementById('ec-ledger-daily');
    if (dailyEl && window.echarts) {
      const chart = getChart(dailyEl);
      const rows = ld.daily_series || [];
      if (chart) {
        if (!rows.length) {
          chart.setOption({ title: { text: '本月暂无逐日收支', left: 'center', top: 'middle', textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 } }, xAxis: { show: false }, yAxis: { show: false }, series: [] }, true);
        } else {
          chart.setOption({
            animation: true,
            animationDuration: 420,
            grid: { top: 26, right: 14, bottom: 24, left: 48 },
            tooltip: {
              trigger: 'axis',
              confine: true,
              axisPointer: { type: 'shadow' },
              backgroundColor: p.tipBg,
              borderColor: p.tipBorder,
              borderWidth: 1,
              padding: [8, 12],
              extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
              textStyle: { color: p.text1, fontSize: 12 },
              valueFormatter: (v) => `¥${Number(v || 0).toFixed(2)}`,
            },
            legend: { top: 0, right: 4, itemWidth: 10, itemHeight: 8, textStyle: { color: p.text3, fontSize: 11 }, data: ['支出', '收入'] },
            xAxis: { type: 'category', data: rows.map((r) => String(r.date || '').slice(5)), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text3, fontSize: 10.5, hideOverlap: true } },
            yAxis: { type: 'value', splitNumber: 3, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10.5, formatter: '¥{value}' } },
            series: [
              { name: '支出', type: 'bar', barMaxWidth: 14, itemStyle: { color: p.blue, borderRadius: [4, 4, 0, 0] }, data: rows.map((r) => Number(r.expense || 0)) },
              { name: '收入', type: 'line', smooth: 0.3, symbol: 'circle', symbolSize: 6, lineStyle: { width: 2, color: p.green }, itemStyle: { color: p.green }, data: rows.map((r) => Number(r.income || 0)) },
            ],
          }, true);
        }
      }
    }

    const donutEl = document.getElementById('ec-ledger-donut');
    if (donutEl && window.echarts) {
      const chart = getChart(donutEl);
      const cats = ld.by_category || [];
      const palette = [p.blue, p.teal, p.indigo, p.amber, p.rose, p.green];
      if (chart) {
        if (!cats.length) {
          chart.setOption({ title: { text: '本月暂无消费分类', left: 'center', top: 'middle', textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 } }, series: [] }, true);
        } else {
          const center = ['36%', '50%'];
          chart.setOption({
            animation: true,
            animationDuration: 420,
            tooltip: {
              trigger: 'item',
              confine: true,
              backgroundColor: p.tipBg,
              borderColor: p.tipBorder,
              borderWidth: 1,
              padding: [8, 12],
              extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
              textStyle: { color: p.text1, fontSize: 12 },
              formatter: (x) => `<strong>${x.name}</strong><br/>¥${Number(x.value || 0).toFixed(2)} (${x.percent}%)`,
            },
            legend: { orient: 'vertical', right: 6, top: 'middle', itemWidth: 10, itemHeight: 8, textStyle: { color: p.text2, fontSize: 11 } },
            series: [{
              type: 'pie',
              radius: ['52%', '74%'],
              center,
              itemStyle: { borderRadius: 5, borderColor: p.bgCard, borderWidth: 2 },
              label: { show: false },
              data: cats.map((c, i) => ({ name: c.category, value: Number(c.amount || 0), itemStyle: { color: palette[i % palette.length] } })),
            }],
            graphic: [ringCenterText(center, `¥${Number(ld.expense_total || 0).toFixed(0)}\n总支出`, p.text1)],
          }, true);
        }
      }
    }

    const histEl = document.getElementById('ec-ledger-history');
    if (histEl && window.echarts) {
      const chart = getChart(histEl);
      const data = state.ledgerHistory;
      const rows = data?.rows || [];
      if (chart) {
        if (!rows.some((r) => r.count)) {
          chart.setOption({ title: { text: '所选时段暂无账目', left: 'center', top: 'middle', textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 } }, xAxis: { show: false }, yAxis: { show: false }, series: [] }, true);
        } else {
          chart.setOption({
            animation: true,
            animationDuration: 420,
            grid: { top: 24, right: 12, bottom: 24, left: 48 },
            tooltip: {
              trigger: 'axis',
              confine: true,
              axisPointer: { type: 'shadow' },
              backgroundColor: p.tipBg,
              borderColor: p.tipBorder,
              borderWidth: 1,
              padding: [8, 12],
              extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
              textStyle: { color: p.text1, fontSize: 12 },
              valueFormatter: (v) => `¥${Number(v || 0).toFixed(2)}`,
            },
            legend: { top: 0, right: 4, itemWidth: 10, itemHeight: 8, textStyle: { color: p.text3, fontSize: 11 }, data: ['支出', '收入'] },
            xAxis: { type: 'category', data: rows.map((r) => r.month.slice(data.bucket === 'month' ? 2 : 5)), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text3, fontSize: 10.5, hideOverlap: true } },
            yAxis: { type: 'value', splitNumber: 2, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10.5, formatter: '¥{value}' } },
            series: [
              { name: '支出', type: 'bar', barMaxWidth: 12, itemStyle: { color: p.blue, borderRadius: [3, 3, 0, 0] }, data: rows.map((r) => Number(r.expense || 0)) },
              { name: '收入', type: 'bar', barMaxWidth: 12, itemStyle: { color: p.green, borderRadius: [3, 3, 0, 0] }, data: rows.map((r) => Number(r.income || 0)) },
            ],
          }, true);
        }
      }
    }
  }

  function mountUsageTrend(state) {
    const el = document.getElementById('ec-usage-trend');
    if (!el || !window.echarts) return;
    const chart = getChart(el);
    if (!chart) return;
    const p = themePalette();
    const an = state.ccsAnalytics || {};
    const seriesRows = an.series || an.trend_series || [];
    const hero = state.usageHeroMetric || 'cost';
    const metaMap = {
      cost: { field: 'cost_usd', label: '费用', color: p.blue, fmt: (v) => `$${Number(v || 0).toFixed(4)}` },
      requests: { field: 'requests', label: '请求数', color: p.indigo, fmt: (v) => `${Math.round(v || 0)} 次` },
      error_rate: { field: 'error_rate', label: '报错率', color: p.rose, fmt: (v) => `${Number(v || 0).toFixed(1)}%` },
      tokens: { field: 'tokens', label: 'Token', color: p.teal, fmt: (v) => (v >= 1e6 ? `${(v / 1e6).toFixed(2)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}K` : `${Math.round(v || 0)}`) },
      cache: { field: 'cache_hit_rate', label: '缓存命中率', color: p.green, fmt: (v) => `${Number(v || 0).toFixed(1)}%` },
    };
    const m = metaMap[hero] || metaMap.cost;
    if (!seriesRows.length) {
      chart.setOption({ title: { text: '所选时段暂无用量采样', left: 'center', top: 'middle', textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 } }, xAxis: { show: false }, yAxis: { show: false }, series: [] }, true);
      return;
    }
    const labels = seriesRows.map((x) => x.label || x.hour || x.date || '');
    const vals = seriesRows.map((x) => (x.is_future ? null : Number(x[m.field] || 0)));
    const finite = vals.filter((v) => v != null);
    const avg = finite.length ? finite.reduce((a, b) => a + b, 0) / finite.length : null;
    chart.setOption({
      animation: true,
      animationDuration: 420,
      grid: { top: 20, right: 16, bottom: 26, left: 52 },
      tooltip: {
        trigger: 'axis',
        confine: true,
        backgroundColor: p.tipBg,
        borderColor: p.tipBorder,
        borderWidth: 1,
        padding: [8, 12],
        extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
        textStyle: { color: p.text1, fontSize: 12 },
        axisPointer: { type: 'line', lineStyle: { color: m.color, width: 1.2, type: 'dashed' } },
        formatter: (items) => {
          const hit = items?.[0];
          if (!hit) return '';
          const row = seriesRows[hit.dataIndex];
          return `<div style="font-size:11px;color:${p.text3};margin-bottom:3px">${row?.label || hit.axisValue}</div><div style="font-weight:600">${m.label}：${hit.value == null ? '未到时段' : m.fmt(hit.value)}</div>`;
        },
      },
      xAxis: { type: 'category', boundaryGap: false, data: labels, axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text3, fontSize: 10.5, hideOverlap: true } },
      yAxis: {
        type: 'value',
        splitNumber: 3,
        max: hero === 'cache' ? 100 : undefined,
        splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } },
        axisLabel: { color: p.text3, fontSize: 10.5, formatter: (v) => m.fmt(v) },
      },
      series: [{
        name: m.label,
        type: 'line',
        smooth: 0.3,
        showSymbol: finite.length <= 2,
        symbolSize: 6,
        lineStyle: { width: 2.1, color: m.color },
        itemStyle: { color: m.color, borderColor: p.bgCard, borderWidth: 1.5 },
        markLine: avg != null ? {
          silent: true,
          symbol: 'none',
          lineStyle: { color: m.color, width: 1, type: 'dashed', opacity: 0.36 },
          label: { show: true, position: 'insideEndTop', formatter: `均值 ${m.fmt(avg)}`, color: p.text3, fontSize: 10, backgroundColor: p.bgCard, padding: [1, 4], borderRadius: 3 },
          data: [{ yAxis: avg }],
        } : undefined,
        areaStyle: {
          color: {
            type: 'linear',
            x: 0, y: 0, x2: 0, y2: 1,
            colorStops: [
              { offset: 0, color: `${m.color}33` },
              { offset: 1, color: `${m.color}00` },
            ],
          },
        },
        data: vals,
      }],
    }, true);
  }

  function mountFleet(state) {
    const ov = state.overview || {};
    const tr = ov.traffic || {};
    const nh = state.networkHub || {};
    const metrics = state.fleetChartMetric || { book: 'cpu', mini: 'cpu' };
    const periods = state.fleetChartPeriod || { book: 'live', mini: 'live' };
    const histMap = state.hwHistory || {};
    const bHw = (ov.book && ov.book.hardware) || {};
    const mSample = ov.mini?.online ? ov.mini : ov.mini?.last_known;
    const mHw = (mSample && mSample.hardware) || {};
    mountHostTelemetry('book', metrics.book || 'cpu', periods.book || 'live', bHw, (tr.book && tr.book.history) || [], histMap[`book:${periods.book || 'live'}`], false, state.fanState?.book || null);
    mountHostTelemetry('mini', metrics.mini || 'cpu', periods.mini || 'live', mHw, (tr.mini && tr.mini.history) || [], histMap[`mini:${periods.mini || 'live'}`], false, state.fanState?.mini || null);
    mountNetworkTopology('ec-fleet-topology', state);
    mountTailscaleBar('ec-fleet-ts-peers', (nh.tailscale && nh.tailscale.peers) || []);
    mountTransferHistory('ec-fleet-transfer-hist', state.transferHistory);
    mountSleepHistory('ec-fleet-sleep-hist', state.sleepHistory);
  }

  function mountAgents(state) {
    const ag = state.agents || {};
    const hi = state.hermesIncidents || {};
    const stats = hi.stats || {};
    const lk = state.agentLocks || {};
    mountAgentsBar('ec-agents-overview', {
      bookCount: (ag.book_agents || []).length,
      miniCount: (ag.mini_agents || []).length,
      dispatched: stats.total_dispatched || 0,
      suppressed: stats.total_suppressed || 0,
      locks: lk.active_count || 0,
      highRisk: (ag.high_risk_approvals || []).length,
    });
    mountAgentsTopology('ec-agents-topology', state);
  }

  window.addEventListener('resize', () => {
    instances.forEach((c) => {
      try { if (!c.isDisposed()) c.resize(); } catch (_) {}
    });
  });

  window.FleetCharts = {
    ringCenterText,
    mountFleet,
    mountAgents,
    mountAutomations,
    mountQuant,
    mountLedger,
    mountUsageTrend,
    renderHubTopology,
    appendLiveSample,
    mountSleepHistory,
    mountTransferHistory,
    disposeAll,
  };
})();
