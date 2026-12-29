/* ==========================================================================
   FleetTvTelemetry — High-Frequency Dual-Mac Telemetry Chart
   Powered by TradingView Lightweight Charts v5.3.0
   (github.com/tradingview/lightweight-charts, Apache-2.0)
   ========================================================================== */
(function () {
  'use strict';

  const MAX_POINTS = 120;
  const history = {
    cpu:  { book: [], mini: [] },
    temp: { book: [], mini: [] },
    net:  { book: [], mini: [] },
  };

  let activeMetric = 'cpu';
  let chartInstance = null;
  let bookSeries = null;
  let miniSeries = null;
  let resizeObserver = null;

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function themeOptions(dark) {
    return {
      layout: {
        background: { type: 'solid', color: 'transparent' },
        textColor: dark ? '#94a3b8' : '#64748b',
        fontFamily: '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif',
        fontSize: 11,
        attributionLogo: false,
      },
      grid: {
        vertLines: { color: dark ? 'rgba(148,163,184,0.08)' : 'rgba(15,23,42,0.06)' },
        horzLines: { color: dark ? 'rgba(148,163,184,0.10)' : 'rgba(15,23,42,0.07)' },
      },
      crosshair: {
        vertLine: { color: dark ? '#475569' : '#94a3b8', labelBackgroundColor: dark ? '#1e293b' : '#0f172a' },
        horzLine: { color: dark ? '#475569' : '#94a3b8', labelBackgroundColor: dark ? '#1e293b' : '#0f172a' },
      },
      rightPriceScale: {
        borderColor: dark ? 'rgba(148,163,184,0.15)' : 'rgba(15,23,42,0.10)',
      },
      timeScale: {
        borderColor: dark ? 'rgba(148,163,184,0.15)' : 'rgba(15,23,42,0.10)',
        timeVisible: true,
        secondsVisible: true,
        rightOffset: 2,
      },
    };
  }

  function pushToSeries(arr, ts, val) {
    if (!Number.isFinite(val)) return null;
    const t = Math.floor(ts);
    if (arr.length && arr[arr.length - 1].time >= t) {
      arr[arr.length - 1] = { time: arr[arr.length - 1].time, value: Number(val.toFixed(1)) };
      return arr[arr.length - 1];
    }
    const pt = { time: t, value: Number(val.toFixed(1)) };
    arr.push(pt);
    if (arr.length > MAX_POINTS) arr.shift();
    return pt;
  }

  function seedIfEmpty(bookCpu, miniCpu, bookTemp, miniTemp, netDown, netUp) {
    const now = Math.floor(Date.now() / 1000);
    if (history.cpu.book.length === 0 && Number.isFinite(bookCpu)) {
      for (let i = 10; i >= 0; i--) {
        const t = now - i * 2;
        history.cpu.book.push({ time: t, value: Number(bookCpu.toFixed(1)) });
        if (Number.isFinite(miniCpu)) history.cpu.mini.push({ time: t, value: Number(miniCpu.toFixed(1)) });
        if (Number.isFinite(bookTemp)) history.temp.book.push({ time: t, value: Number(bookTemp.toFixed(1)) });
        if (Number.isFinite(miniTemp)) history.temp.mini.push({ time: t, value: Number(miniTemp.toFixed(1)) });
        if (Number.isFinite(netDown)) history.net.book.push({ time: t, value: Number(netDown.toFixed(1)) });
        if (Number.isFinite(netUp)) history.net.mini.push({ time: t, value: Number(netUp.toFixed(1)) });
      }
    }
  }

  function pushSample(sample) {
    if (!sample) return;
    const now = Math.floor((sample.ts || Date.now()) / 1000);
    const bCpu = Number(sample.bookCpu);
    const mCpu = Number(sample.miniCpu);
    const bTemp = Number(sample.bookTemp);
    const mTemp = Number(sample.miniTemp);
    const nDown = Number(sample.netDown);
    const nUp = Number(sample.netUp);

    const pBookCpu = pushToSeries(history.cpu.book, now, bCpu);
    const pMiniCpu = pushToSeries(history.cpu.mini, now, mCpu);
    const pBookTemp = pushToSeries(history.temp.book, now, bTemp);
    const pMiniTemp = pushToSeries(history.temp.mini, now, mTemp);
    const pNetDown = pushToSeries(history.net.book, now, nDown);
    const pNetUp = pushToSeries(history.net.mini, now, nUp);

    if (!chartInstance || !bookSeries || !miniSeries) return;
    try {
      if (activeMetric === 'cpu') {
        if (pBookCpu) bookSeries.update(pBookCpu);
        if (pMiniCpu) miniSeries.update(pMiniCpu);
      } else if (activeMetric === 'temp') {
        if (pBookTemp) bookSeries.update(pBookTemp);
        if (pMiniTemp) miniSeries.update(pMiniTemp);
      } else if (activeMetric === 'net') {
        if (pNetDown) bookSeries.update(pNetDown);
        if (pNetUp) miniSeries.update(pNetUp);
      }
    } catch (_) {}
  }

  function mount(containerEl, initialSample) {
    if (!containerEl || !window.LightweightCharts) return null;
    if (chartInstance) {
      try { chartInstance.remove(); } catch (_) {}
      chartInstance = null;
    }
    if (resizeObserver) {
      try { resizeObserver.disconnect(); } catch (_) {}
      resizeObserver = null;
    }

    if (initialSample) {
      seedIfEmpty(
        Number(initialSample.bookCpu),
        Number(initialSample.miniCpu),
        Number(initialSample.bookTemp),
        Number(initialSample.miniTemp),
        Number(initialSample.netDown),
        Number(initialSample.netUp)
      );
      pushSample(initialSample);
    }

    containerEl.innerHTML = `
      <div class="tv-head">
        <div class="tv-title-group">
          <span class="tv-badge">TradingView</span>
          <strong>双机高频实时遥测</strong>
          <span class="tv-legend-item"><i style="background:#2563eb"></i><span id="tv-lbl-a">${activeMetric === 'net' ? '下行 KB/s' : 'MacBook Pro'}</span></span>
          <span class="tv-legend-item"><i style="background:#10b981"></i><span id="tv-lbl-b">${activeMetric === 'net' ? '上行 KB/s' : 'Mac mini'}</span></span>
        </div>
        <div class="tv-seg">
          <button type="button" class="tv-seg-btn ${activeMetric === 'cpu' ? 'active' : ''}" data-tv-metric="cpu">处理器 %</button>
          <button type="button" class="tv-seg-btn ${activeMetric === 'temp' ? 'active' : ''}" data-tv-metric="temp">温度 °C</button>
          <button type="button" class="tv-seg-btn ${activeMetric === 'net' ? 'active' : ''}" data-tv-metric="net">网速 KB/s</button>
        </div>
      </div>
      <div class="tv-canvas" id="tv-chart-canvas" style="height:185px;width:100%"></div>
    `;

    const canvas = containerEl.querySelector('#tv-chart-canvas');
    const LWC = window.LightweightCharts;
    chartInstance = LWC.createChart(canvas, {
      ...themeOptions(isDark()),
      width: Math.max(320, canvas.clientWidth || 720),
      height: 185,
    });

    const addArea = (opts) => (typeof chartInstance.addSeries === 'function' && LWC.AreaSeries
      ? chartInstance.addSeries(LWC.AreaSeries, opts)
      : chartInstance.addAreaSeries(opts));

    bookSeries = addArea({
      lineColor: '#2563eb',
      topColor: 'rgba(37, 99, 235, 0.28)',
      bottomColor: 'rgba(37, 99, 235, 0.01)',
      lineWidth: 2,
      priceLineVisible: false,
    });

    miniSeries = addArea({
      lineColor: '#10b981',
      topColor: 'rgba(16, 185, 129, 0.24)',
      bottomColor: 'rgba(16, 185, 129, 0.01)',
      lineWidth: 2,
      priceLineVisible: false,
    });

    function loadMetric(metric) {
      activeMetric = metric;
      const lblA = containerEl.querySelector('#tv-lbl-a');
      const lblB = containerEl.querySelector('#tv-lbl-b');
      if (lblA) lblA.textContent = metric === 'net' ? '下行 KB/s' : 'MacBook Pro';
      if (lblB) lblB.textContent = metric === 'net' ? '上行 KB/s' : 'Mac mini';
      containerEl.querySelectorAll('[data-tv-metric]').forEach((b) => {
        b.classList.toggle('active', b.dataset.tvMetric === metric);
      });
      bookSeries.setData(history[metric].book);
      miniSeries.setData(history[metric].mini);
      chartInstance.timeScale().fitContent();
    }

    loadMetric(activeMetric);

    containerEl.querySelectorAll('[data-tv-metric]').forEach((btn) => {
      btn.onclick = () => loadMetric(btn.dataset.tvMetric);
    });

    if (typeof ResizeObserver === 'function') {
      resizeObserver = new ResizeObserver(() => {
        if (chartInstance && canvas.clientWidth > 0) {
          chartInstance.applyOptions({ width: canvas.clientWidth });
        }
      });
      resizeObserver.observe(canvas);
    }

    return {
      refreshTheme() {
        if (chartInstance) chartInstance.applyOptions(themeOptions(isDark()));
      },
    };
  }

  window.FleetTvTelemetry = { mount, pushSample };
})();
