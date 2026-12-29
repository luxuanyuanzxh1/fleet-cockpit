/* Fleet Visual Hub — Unified High-Density ECharts Visualizations across all 7 Domains */
(function () {
  'use strict';

  const charts = new Map();

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function pal() {
    const dark = isDark();
    return {
      dark,
      text1: dark ? '#f1f5f9' : '#0f172a',
      text2: dark ? '#94a3b8' : '#475569',
      text3: dark ? '#64748b' : '#64748b',
      bgCard: dark ? '#181a20' : '#ffffff',
      border: dark ? 'rgba(255,255,255,0.10)' : 'rgba(15,23,42,0.09)',
      gridLine: dark ? 'rgba(255,255,255,0.06)' : 'rgba(15,23,42,0.06)',
      tipBg: dark ? 'rgba(22,25,33,0.95)' : 'rgba(255,255,255,0.96)',
      tipBorder: dark ? 'rgba(255,255,255,0.14)' : 'rgba(15,23,42,0.12)',
      blue: dark ? '#60a5fa' : '#2563eb',
      teal: dark ? '#2dd4bf' : '#0d9488',
      indigo: dark ? '#818cf8' : '#4f46e5',
      amber: dark ? '#fbbf24' : '#d97706',
      green: dark ? '#34d399' : '#059669',
      rose: dark ? '#fb7185' : '#e11d48',
      slate: dark ? '#94a3b8' : '#64748b',
    };
  }

  function tipBase(p, trigger = 'axis') {
    return {
      trigger,
      confine: true,
      backgroundColor: p.tipBg,
      borderColor: p.tipBorder,
      borderWidth: 1,
      padding: [8, 12],
      extraCssText: 'backdrop-filter:blur(10px);box-shadow:0 8px 24px rgba(15,23,42,0.12);border-radius:8px;',
      textStyle: { color: p.text1, fontSize: 12 },
    };
  }

  function getChart(elId) {
    const el = typeof elId === 'string' ? document.getElementById(elId) : elId;
    if (!el || !window.echarts) return null;
    const prev = charts.get(el.id);
    if (prev && !prev.isDisposed() && prev.getDom() === el) return prev;
    if (prev && !prev.isDisposed()) {
      try { prev.dispose(); } catch (_) {}
    }
    const c = window.echarts.init(el, null, { renderer: 'canvas' });
    charts.set(el.id, c);
    return c;
  }

  function emptyChart(chart, p, text) {
    chart.setOption({
      title: { text, left: 'center', top: 'middle', textStyle: { color: p.text3, fontSize: 12, fontWeight: 400 } },
      xAxis: { show: false },
      yAxis: { show: false },
      series: [],
    }, true);
  }

  /* 1. OVERVIEW: Cluster Health Gauge + Dual-Mac Sparkline + Top Processes */
  function mountOverview(state) {
    const ov = state.overview || {};
    const sd = state.sysDeep || {};
    const p = pal();

    const gChart = getChart('ec-ov-health-gauge');
    if (gChart) {
      const score = Number.isFinite(Number(ov.health_score)) ? Number(ov.health_score) : 0;
      const col = score >= 85 ? p.green : score >= 65 ? p.amber : p.rose;
      gChart.setOption({
        animation: true,
        animationDuration: 520,
        series: [{
          type: 'gauge',
          startAngle: 205,
          endAngle: -25,
          min: 0,
          max: 100,
          radius: '92%',
          center: ['50%', '60%'],
          progress: { show: true, width: 10, roundCap: true, itemStyle: { color: col } },
          pointer: { show: false },
          axisLine: { roundCap: true, lineStyle: { width: 10, color: [[1, p.gridLine]] } },
          axisTick: { show: false },
          splitLine: { show: false },
          axisLabel: { show: false },
          title: { offsetCenter: [0, '26%'], fontSize: 11, color: p.text3 },
          detail: {
            valueAnimation: true,
            offsetCenter: [0, '-4%'],
            fontSize: 24,
            fontWeight: 700,
            fontFamily: 'ui-monospace, SFMono-Regular, monospace',
            color: p.text1,
            formatter: '{value}分',
          },
          data: [{ value: score, name: ov.mini?.online ? '双机在线' : 'Mini 状态待核' }],
        }],
      }, true);
    }

    const sChart = getChart('ec-ov-dual-spark');
    if (sChart) {
      const bHist = ov.book?.hardware?.history || [];
      const mHist = (ov.mini?.online ? ov.mini : ov.mini?.last_known)?.hardware?.history || [];
      const len = Math.max(bHist.length, mHist.length);
      if (!len) {
        emptyChart(sChart, p, '正在采集双机实时负载…');
      } else {
        const labels = Array.from({ length: len }, (_, i) => `-${(len - 1 - i) * 2}s`);
        const bVals = bHist.slice(-len).map((r) => (Number.isFinite(Number(r.cpu_pct)) ? Number(r.cpu_pct) : null));
        const mVals = mHist.slice(-len).map((r) => (Number.isFinite(Number(r.cpu_pct)) ? Number(r.cpu_pct) : null));
        sChart.setOption({
          animation: true,
          animationDuration: 420,
          grid: { top: 24, right: 12, bottom: 20, left: 34 },
          tooltip: { ...tipBase(p, 'axis'), valueFormatter: (v) => (v == null ? '--' : `${Number(v).toFixed(1)}%`) },
          legend: { top: 0, right: 4, itemWidth: 10, itemHeight: 3, textStyle: { color: p.text3, fontSize: 11 } },
          xAxis: { type: 'category', boundaryGap: false, data: labels, axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text3, fontSize: 10, hideOverlap: true } },
          yAxis: { type: 'value', min: 0, max: 100, interval: 50, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10, formatter: '{value}%' } },
          series: [
            { name: 'MacBook', type: 'line', smooth: 0.3, showSymbol: false, lineStyle: { width: 2, color: p.blue }, itemStyle: { color: p.blue }, areaStyle: { color: `${p.blue}22` }, data: bVals },
            { name: 'Mac mini', type: 'line', smooth: 0.3, showSymbol: false, lineStyle: { width: 2, color: p.teal }, itemStyle: { color: p.teal }, areaStyle: { color: `${p.teal}1e` }, data: mVals },
          ],
        }, true);
      }
    }

    const pChart = getChart('ec-ov-top-procs');
    if (pChart) {
      const rows = (sd.top_ram || sd.top_cpu || []).slice(0, 6);
      const isRam = Boolean((sd.top_ram || []).length);
      if (!rows.length) {
        emptyChart(pChart, p, '正在读取进程资源占用…');
      } else {
        pChart.setOption({
          animation: true,
          animationDuration: 420,
          grid: { top: 8, right: 56, bottom: 12, left: 96 },
          tooltip: {
            ...tipBase(p, 'axis'),
            axisPointer: { type: 'shadow' },
            formatter: (arr) => {
              const r = rows[arr[0]?.dataIndex ?? 0];
              if (!r) return '';
              const v = isRam ? (r.rss_mb >= 1024 ? `${(r.rss_mb / 1024).toFixed(2)} GB` : `${Math.round(r.rss_mb)} MB`) : `${r.cpu}%`;
              return `<strong>${r.name}</strong> (${r.count || 1} 进程)<br/>${isRam ? '内存占用' : 'CPU'}: ${v}`;
            },
          },
          xAxis: { type: 'value', show: false },
          yAxis: { type: 'category', inverse: true, data: rows.map((r) => r.name), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text2, fontSize: 11, width: 88, overflow: 'truncate' } },
          series: [{
            type: 'bar',
            barMaxWidth: 11,
            itemStyle: { color: isRam ? p.indigo : p.blue, borderRadius: [0, 5, 5, 0] },
            label: {
              show: true,
              position: 'right',
              color: p.text2,
              fontSize: 10.5,
              formatter: (x) => {
                const r = rows[x.dataIndex];
                return isRam ? (r.rss_mb >= 1024 ? `${(r.rss_mb / 1024).toFixed(1)}G` : `${Math.round(r.rss_mb)}M`) : `${r.cpu}%`;
              },
            },
            data: rows.map((r) => (isRam ? Number(r.rss_mb || 0) : Number(r.cpu || 0))),
          }],
        }, true);
      }
    }
  }

  /* 2. WORKBENCHES: Service Status Ring + Uptime Horizontal Bars */
  function mountWorkbenches(state) {
    const snap = state.workbenches;
    if (!snap || !Array.isArray(snap.items)) return;
    const p = pal();
    const items = snap.items;

    const rChart = getChart('ec-wb-status');
    if (rChart) {
      const center = ['36%', '50%'];
      const cnt = { running: 0, scheduled: 0, standby: 0, abnormal: 0, unknown: 0 };
      items.forEach((it) => { cnt[it.status in cnt ? it.status : 'unknown'] += 1; });
      const data = [
        { name: '运行中', value: cnt.running, itemStyle: { color: p.green } },
        { name: '定时调度', value: cnt.scheduled, itemStyle: { color: p.blue } },
        { name: '待命', value: cnt.standby, itemStyle: { color: p.slate } },
        { name: '异常', value: cnt.abnormal, itemStyle: { color: p.rose } },
        { name: '未知', value: cnt.unknown, itemStyle: { color: p.amber } },
      ].filter((x) => x.value > 0);
      rChart.setOption({
        animation: true,
        animationDuration: 420,
        tooltip: { ...tipBase(p, 'item'), formatter: '{b}：<strong>{c}</strong> 项 ({d}%)' },
        legend: { orient: 'vertical', right: 8, top: 'middle', itemWidth: 10, itemHeight: 8, textStyle: { color: p.text2, fontSize: 11 } },
        series: [{
          type: 'pie',
          radius: ['52%', '76%'],
          center,
          itemStyle: { borderRadius: 5, borderColor: p.bgCard, borderWidth: 2 },
          label: { show: false },
          data,
        }],
        graphic: [window.FleetCharts.ringCenterText(center, `${items.length}\n总服务`, p.text1)],
      }, true);
    }

    const uChart = getChart('ec-wb-uptime');
    if (uChart) {
      const top = items
        .filter((it) => Number.isFinite(it.uptime_seconds) && it.uptime_seconds > 0)
        .sort((a, b) => b.uptime_seconds - a.uptime_seconds)
        .slice(0, 8);
      if (!top.length) {
        emptyChart(uChart, p, '暂无运行时长采样');
      } else {
        uChart.setOption({
          animation: true,
          animationDuration: 420,
          grid: { top: 8, right: 56, bottom: 16, left: 118 },
          tooltip: {
            ...tipBase(p, 'axis'),
            axisPointer: { type: 'shadow' },
            formatter: (arr) => {
              const it = top[arr[0]?.dataIndex ?? 0];
              if (!it) return '';
              const h = (it.uptime_seconds / 3600).toFixed(1);
              return `<strong>${it.name}</strong> (${it.host === 'mini' ? 'Mac mini' : 'MacBook'})<br/>已稳定运行 ${h} 小时`;
            },
          },
          xAxis: { type: 'value', splitNumber: 2, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10, formatter: '{value}h' } },
          yAxis: { type: 'category', inverse: true, data: top.map((it) => it.name), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text2, fontSize: 11, width: 110, overflow: 'truncate' } },
          series: [{
            type: 'bar',
            barMaxWidth: 12,
            data: top.map((it) => ({
              value: Number((it.uptime_seconds / 3600).toFixed(1)),
              itemStyle: { color: it.host === 'mini' ? p.teal : p.blue, borderRadius: [0, 5, 5, 0] },
            })),
            label: { show: true, position: 'right', color: p.text2, fontSize: 10.5, formatter: '{c}h' },
          }],
        }, true);
      }
    }
  }

  /* 3. GATEWAY PROVIDERS: Magpie Hub-and-Spoke Flow + Recent Request Chart */
  function gatewayProviderEvidence(trace, activity) {
    const byProvider = new Map();
    const label = (row) => {
      const code = row.status_code;
      if ([401, 403].includes(code)) return '鉴权失败';
      if (code === 402) return '额度不足';
      if (code === 429) return '被限流';
      if (code >= 500 || row.state === 'err') return '线路异常';
      return code < 400 ? '可连通' : '请求异常';
    };
    for (const [host, rows] of [['MacBook', trace?.provider_connectivity], ['Mac mini', activity?.mini_provider_receipts]]) {
      if (!Array.isArray(rows)) continue;
      for (const row of rows) {
        if (!row?.provider_id || !Number.isInteger(row.status_code) || row.status_code < 200 || row.status_code === 499) continue;
        if (!byProvider.has(row.provider_id)) byProvider.set(row.provider_id, []);
        byProvider.get(row.provider_id).push({ ...row, host, label: label(row) });
      }
    }
    return [...byProvider].map(([provider_id, receipts]) => {
      const bad = receipts.filter(row => row.label !== '可连通');
      const mixed = bad.length > 0 && bad.length < receipts.length;
      return {
        provider_id,
        label: mixed ? '部分异常' : bad[0]?.label || '可连通',
        state: mixed ? 'warn' : bad.some(row => row.state === 'err' || row.label === '线路异常') ? 'err' : bad.length ? 'warn' : 'ok',
        detail: receipts.map(row => `${row.host} ${row.label} · HTTP ${row.status_code}`).join(' / '),
        observed_at: receipts.map(row => row.observed_at).filter(Boolean).sort().at(-1) || '',
      };
    });
  }

  function mountGatewaySankey(state, activity) {
    const flowEl = document.getElementById('ec-gw-sankey');
    if (!flowEl || !window.FleetCharts?.renderHubTopology) return;
    const routes = activity?.routes || [];
    const names = { codex: 'Codex', claude: 'Claude Code', hermes: 'Hermes', workbuddy: 'WorkBuddy', dsh: 'DeepSeek', gemini: 'Gemini CLI' };
    const appCounts = new Map();
    const targets = new Map();
    for (const row of routes) {
      appCounts.set(row.app_type, (appCounts.get(row.app_type) || 0) + row.count);
      const key = JSON.stringify([row.provider_id, row.model]);
      const target = targets.get(key) || { ...row, count: 0 };
      target.count += row.count;
      targets.set(key, target);
    }
    const providerName = (id, app) => ({ 'fandai-gemini': '反代 Gemini', codex: 'ChatGPT', qinglan: '青岚' })[id]
      || state.magpie?.providers?.find(row => row.id === id && row.app_type === app || row.id === id + '@' + app)?.name
      || state.magpie?.providers?.find(row => row.id === id)?.name || id;
    const total = routes.reduce((sum, row) => sum + row.count, 0);
    const cfg = {
      leftNodes: [...appCounts].map(([app, count]) => ({
        id: 'gw-app-' + app, name: names[app] || app, state: 'live', badge: count + ' 路',
      })),
      rightNodes: [...targets.values()].map((row, index) => ({
        id: 'gw-dst-' + index, name: providerName(row.provider_id, row.app_type), sub: row.model, state: 'live',
        badge: row.count + ' 路',
        color: row.provider_id === 'fandai-gemini' ? '#2563eb' : '#0d9488',
      })),
      hub: {
        title: '模型路由',
        metric: activity ? (total ? total + ' 路在途' : '暂无在途请求') : '实时状态待核验',
        state: total ? 'live' : activity ? 'ok' : 'off',
      },
      healthLabel: '线路连通性',
      healthItems: gatewayProviderEvidence(state.magpie?.trace, activity).map(row => ({
        name: providerName(row.provider_id),
        detail: row.detail,
        state: row.state,
        badge: row.label,
      })),
    };
    const signature = JSON.stringify(cfg);
    if (flowEl.dataset.routeSignature === signature) return;
    flowEl.dataset.routeSignature = signature;
    window.FleetCharts.renderHubTopology(flowEl, cfg);
  }

  /* 4. GATEWAY LOGS: Latency Distribution Histogram + Status Breakdown */
  function mountGatewayLogs(state) {
    const p = pal();
    const traces = state.magpie?.trace?.traces || state.magpie?.logs || [];
    const lChart = getChart('ec-gw-latency');
    if (lChart) {
      const durs = traces.map((t) => Number(t.duration_ms || t.latency_ms || 0)).filter((v) => v > 0);
      if (!durs.length) {
        emptyChart(lChart, p, '暂无请求耗时样本');
      } else {
        const bins = [
          { label: '<2s', min: 0, max: 2000, count: 0 },
          { label: '2-5s', min: 2000, max: 5000, count: 0 },
          { label: '5-10s', min: 5000, max: 10000, count: 0 },
          { label: '10-20s', min: 10000, max: 20000, count: 0 },
          { label: '>20s', min: 20000, max: Infinity, count: 0 },
        ];
        durs.forEach((d) => {
          const b = bins.find((x) => d >= x.min && d < x.max);
          if (b) b.count += 1;
        });
        const sorted = [...durs].sort((a, b) => a - b);
        const p50 = (sorted[Math.floor(sorted.length * 0.5)] / 1000).toFixed(1);
        const p95 = (sorted[Math.floor(sorted.length * 0.95)] / 1000).toFixed(1);
        lChart.setOption({
          animation: true,
          animationDuration: 420,
          title: { text: `P50 ${p50}s · P95 ${p95}s`, right: 8, top: 0, textStyle: { color: p.text3, fontSize: 11, fontWeight: 500 } },
          grid: { top: 24, right: 12, bottom: 24, left: 36 },
          tooltip: { ...tipBase(p, 'axis'), axisPointer: { type: 'shadow' }, valueFormatter: (v) => `${v} 次` },
          xAxis: { type: 'category', data: bins.map((b) => b.label), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text2, fontSize: 11 } },
          yAxis: { type: 'value', minInterval: 1, splitNumber: 2, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10.5 } },
          series: [{
            type: 'bar',
            barMaxWidth: 28,
            data: bins.map((b, i) => ({ value: b.count, itemStyle: { color: i >= 4 ? p.amber : p.blue, borderRadius: [5, 5, 0, 0] } })),
            label: { show: true, position: 'top', color: p.text2, fontSize: 11 },
          }],
        }, true);
      }
    }

    const sChart = getChart('ec-gw-status-pie');
    if (sChart) {
      let ok = 0, err4 = 0, err5 = 0;
      traces.forEach((t) => {
        const c = Number(t.status_code || (t.ok === false ? 500 : 200));
        if (c >= 500) err5 += 1;
        else if (c >= 400) err4 += 1;
        else ok += 1;
      });
      if (!ok && !err4 && !err5) {
        emptyChart(sChart, p, '暂无状态回执');
      } else {
        const rate = ((ok / (ok + err4 + err5)) * 100).toFixed(1);
        const center = ['36%', '50%'];
        sChart.setOption({
          animation: true,
          animationDuration: 420,
          tooltip: { ...tipBase(p, 'item'), formatter: '{b}：<strong>{c}</strong> 次 ({d}%)' },
          legend: { orient: 'vertical', right: 8, top: 'middle', itemWidth: 10, itemHeight: 8, textStyle: { color: p.text2, fontSize: 11 } },
          series: [{
            type: 'pie',
            radius: ['54%', '76%'],
            center,
            itemStyle: { borderRadius: 5, borderColor: p.bgCard, borderWidth: 2 },
            label: { show: false },
            data: [
              { name: 'HTTP 2xx', value: ok, itemStyle: { color: p.green } },
              { name: '4xx 限流/鉴权', value: err4, itemStyle: { color: p.amber } },
              { name: '5xx/超时', value: err5, itemStyle: { color: p.rose } },
            ].filter((x) => x.value > 0),
          }],
          graphic: [window.FleetCharts.ringCenterText(center, `${rate}%\n成功率`, p.text1)],
        }, true);
      }
    }
  }

  /* 5. QUANT: Factor IC x ICIR Alpha Scatter + Quote Breadth */
  function mountQuantExtras(state) {
    const q = state.quant || {};
    const p = pal();
    const nmChart = getChart('ec-quant-night-tracks');
    if (nmChart) {
      const tracks = q.codex_mining?.tracks || {};
      const names = [
        ['track_full_cycle_mf', '全周期多因子'],
        ['track_bull_alpha', '牛市进攻'],
        ['track_chop_rotation', '震荡轮动'],
        ['track_bear_defense', '熊市防守'],
        ['track_smallcap_qual', '小盘质量'],
        ['track_free_strategy', '自由策略'],
      ];
      const evals = names.map(([k]) => Number(tracks[k]?.evaluated || 0));
      const passes = names.map(([k]) => Number(tracks[k]?.pass || 0));
      nmChart.setOption({
        animation: true,
        animationDuration: 420,
        grid: { top: 24, right: 14, bottom: 24, left: 42 },
        tooltip: { ...tipBase(p, 'axis'), axisPointer: { type: 'shadow' } },
        legend: { top: 0, right: 4, itemWidth: 10, itemHeight: 8, textStyle: { color: p.text3, fontSize: 11 }, data: ['已验真', '通过 PASS'] },
        xAxis: { type: 'category', data: names.map((x) => x[1]), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text2, fontSize: 11, interval: 0 } },
        yAxis: { type: 'value', splitNumber: 3, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10.5 } },
        series: [
          { name: '已验真', type: 'bar', barMaxWidth: 20, itemStyle: { color: p.blue, borderRadius: [4, 4, 0, 0] }, data: evals },
          { name: '通过 PASS', type: 'bar', barMaxWidth: 20, itemStyle: { color: p.green, borderRadius: [4, 4, 0, 0] }, label: { show: true, position: 'top', color: p.green, fontSize: 10.5, fontWeight: 600 }, data: passes },
        ],
      }, true);
    }
    const scChart = getChart('ec-quant-ic-scatter');
    if (scChart) {
      const factors = (q.factor_audit?.factors || []).filter((f) => Number.isFinite(Number(f.ic_oos)) && Number.isFinite(Number(f.icir_oos)));
      if (!factors.length) {
        emptyChart(scChart, p, '暂无样本外因子散点数据');
      } else {
        const pts = factors.map((f) => ({
          value: [Number(f.ic_oos), Number(f.icir_oos), Number(f.ls_oos_pct || 0)],
          name: f.name,
          library: f.library,
          alpha: Boolean(f.consistent_alpha),
          expr: f.expr || '',
          itemStyle: { color: f.consistent_alpha ? p.green : p.blue, opacity: 0.85 },
        }));
        scChart.setOption({
          animation: true,
          animationDuration: 460,
          grid: { top: 24, right: 18, bottom: 32, left: 46 },
          tooltip: {
            ...tipBase(p, 'item'),
            formatter: (x) => {
              const d = x.data;
              return `<strong>${d.name}</strong> (${d.library})<br/>样本外 IC：${d.value[0].toFixed(4)}<br/>样本外 ICIR：${d.value[1].toFixed(2)}<br/>多空收益：${d.value[2].toFixed(1)}%`;
            },
          },
          xAxis: { name: 'OOS IC', nameLocation: 'middle', nameGap: 20, nameTextStyle: { color: p.text3, fontSize: 10.5 }, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10 } },
          yAxis: { name: 'ICIR', nameTextStyle: { color: p.text3, fontSize: 10.5 }, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10 } },
          series: [{
            type: 'scatter',
            symbolSize: (val) => Math.max(8, Math.min(20, 8 + Math.abs(val[2] || 0) * 0.25)),
            data: pts,
          }],
        }, true);
      }
    }
  }

  /* 6. SKILLS: Clean Horizontal Sorted Bar Chart (click bar to filter by directory/host) */
  function mountSkillsTreemap(state, onSelectScope) {
    const chart = getChart('ec-skills-treemap');
    if (!chart) return;
    const p = pal();
    const skills = [
      ...(state.bookSkills?.skills || state.magpie?.skills || []).map((s) => ({ ...s, host: 'book' })),
      ...(state.miniSkills?.ok ? state.miniSkills.rows.map((s) => ({ ...s, host: 'mini' })) : []),
    ];
    if (!skills.length) {
      emptyChart(chart, p, '正在读取双机技能目录…');
      return;
    }
    const counts = new Map();
    const labels = { book: 'MacBook', mini: 'Mac mini', shared: '共享技能', codex: 'Codex', dsh: 'DeepSeek 工作台', hermes: 'Hermes', claude: 'Claude Code', workbuddy: 'WorkBuddy', cursor: 'Cursor', codebuddy: 'CodeBuddy', gemini: 'Gemini CLI', opencode: 'OpenCode', magpie: 'Magpie' };
    skills.forEach((s) => {
      const primary = (s.sources && s.sources[0]) || s.host || 'shared';
      counts.set(primary, (counts.get(primary) || 0) + 1);
    });
    const data = Array.from(counts.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 8)
      .map(([k, v], i) => ({
        name: labels[k] || k,
        scopeKey: k,
        value: v,
        itemStyle: { color: i === 0 ? p.blue : i === 1 ? p.teal : p.indigo, borderRadius: [0, 5, 5, 0] },
      }));
    chart.setOption({
      animation: true,
      animationDuration: 360,
      grid: { top: 8, right: 56, bottom: 16, left: 108 },
      tooltip: {
        ...tipBase(p, 'axis'),
        axisPointer: { type: 'shadow' },
        formatter: (arr) => {
          const d = arr?.[0]?.data;
          return d ? `<strong>${d.name}</strong><br/>${d.value} 项技能（点击按目录筛选）` : '';
        },
      },
      xAxis: { type: 'value', minInterval: 1, splitNumber: 3, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10 } },
      yAxis: { type: 'category', inverse: true, data: data.map((d) => d.name), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text2, fontSize: 11.5, fontWeight: 500 } },
      series: [{
        type: 'bar',
        barMaxWidth: 14,
        label: { show: true, position: 'right', color: p.text2, fontSize: 11, fontWeight: 600, formatter: '{c} 项' },
        data,
      }],
    }, true);
    chart.off('click');
    chart.on('click', (params) => {
      if (params?.data?.scopeKey && typeof onSelectScope === 'function') {
        onSelectScope(params.data.scopeKey);
      }
    });
  }

  /* 7. LOGIN HUB & OTP & BITWARDEN VISUALS */
  function mountLoginHub(state) {
    const hub = state.loginHub;
    if (!hub) return;
    const p = pal();
    const items = (hub.groups || []).flatMap((g) => g.items || []);
    const okCnt = items.filter((i) => i.status === 'ok').length;
    const warnCnt = items.filter((i) => i.status !== 'ok' && i.status !== 'err').length;
    const errCnt = items.filter((i) => i.status === 'err').length;
    const chart = getChart('ec-login-health');
    if (chart) {
      const pct = items.length ? Math.round((okCnt / items.length) * 100) : 0;
      const center = ['36%', '50%'];
      chart.setOption({
        animation: true,
        animationDuration: 420,
        tooltip: { ...tipBase(p, 'item'), formatter: '{b}：<strong>{c}</strong> 项' },
        legend: { orient: 'vertical', right: 8, top: 'middle', itemWidth: 10, itemHeight: 8, textStyle: { color: p.text2, fontSize: 11 } },
        series: [{
          type: 'pie',
          radius: ['54%', '76%'],
          center,
          itemStyle: { borderRadius: 5, borderColor: p.bgCard, borderWidth: 2 },
          label: { show: false },
          data: [
            { name: '会话健康', value: okCnt, itemStyle: { color: p.green } },
            { name: '需复核/续签', value: warnCnt, itemStyle: { color: p.amber } },
            { name: '已掉线', value: errCnt, itemStyle: { color: p.rose } },
          ].filter((x) => x.value > 0),
        }],
        graphic: [window.FleetCharts.ringCenterText(center, `${pct}%\n在线率`, p.text1)],
      }, true);
    }
  }


  /* 8. PROJECTS & PORTS: Magpie Hub Topology + Port Distribution Bar */
  function mountProjects(state) {
    const p = pal();
    const pr = state.ports || {};
    const entries = pr.entries || pr.ports || [];
    const audit = state.portAudit || {};
    const cats = { web: 0, gateway: 0, tunnel: 0, api: 0, other: 0 };
    entries.forEach((e) => {
      const port = Number(e.port || 0);
      const nm = `${e.service || e.name || ''} ${e.category || ''}`.toLowerCase();
      if (nm.includes('tunnel') || nm.includes('隧道') || port === 5031 || port === 22003) cats.tunnel += 1;
      else if (port === 3425 || port === 8317 || port === 21002 || port === 21003 || nm.includes('gateway') || nm.includes('proxy')) cats.gateway += 1;
      else if (port >= 20000 && port < 20100) cats.web += 1;
      else if (nm.includes('api') || nm.includes('probe') || nm.includes('stock') || port === 8794 || port === 17989) cats.api += 1;
      else cats.other += 1;
    });

    const topoEl = document.getElementById('ec-projects-topology');
    if (topoEl && window.FleetCharts?.renderHubTopology) {
      window.FleetCharts.renderHubTopology(topoEl, {
        leftTitle: '本地服务入口',
        centerTitle: '端口台账守卫',
        rightTitle: '宿主设备',
        healthLabel: '端口体检结果',
        leftNodes: [
          { id: 'pt-web', name: '网页控制台入口', sub: '20002 实时总控台', icon: '/assets/icons/cockpit.png', state: 'live', badge: `${cats.web} 端口`, color: '#2563eb' },
          { id: 'pt-gw', name: '模型网关与中继', sub: '3425 / 21002 / 21003', icon: '/assets/icons/magpie.png', state: 'live', badge: `${cats.gateway} 端口`, color: '#6366f1' },
          { id: 'pt-tun', name: '双机加密隧道', sub: '15722 Bridge / 5031 WeFlow', icon: '/assets/icons/tailscale.png', state: 'ok', badge: `${cats.tunnel} 端口`, color: '#0d9488' },
        ],
        hub: {
          title: 'port-guard 唯一台账',
          metric: `${entries.length} 个已登记端口`,
          sub: `冲突 ${audit.static_duplicates ?? 0} · 暴露 ${audit.wildcard_exposed ?? 0}`,
          state: (audit.static_duplicates || audit.wildcard_exposed) ? 'warn' : 'live',
        },
        rightNodes: [
          { id: 'pt-book', name: 'MacBook Pro 本机', sub: '127.0.0.1 本地回环绑定', icon: '/assets/icons/macbook.png', state: 'live', badge: '安全', color: '#2563eb' },
          { id: 'pt-mini', name: 'Mac mini 24h 节点', sub: 'Tailscale 192.0.2.11', icon: '/assets/icons/macmini.png', state: state.overview?.mini?.online ? 'live' : 'warn', badge: state.overview?.mini?.online ? '在线' : '待查', color: '#0d9488' },
        ],
        healthItems: [
          { name: '静态冲突', detail: `${audit.static_duplicates ?? 0}`, state: audit.static_duplicates ? 'warn' : 'ok', badge: audit.static_duplicates ? '需处理' : '正常' },
          { name: '未登记监听', detail: `${audit.unregistered ?? 0}`, state: audit.unregistered ? 'warn' : 'ok', badge: audit.unregistered ? '待核' : '干净' },
          { name: '全网暴露', detail: `${audit.wildcard_exposed ?? 0}`, state: audit.wildcard_exposed ? 'warn' : 'ok', badge: audit.wildcard_exposed ? '风险' : '零暴露' },
        ],
      });
    }

    const bChart = getChart('ec-projects-ports');
    if (bChart) {
      const rows = [
        { label: '网页控制台', v: cats.web, c: p.blue },
        { label: '模型网关', v: cats.gateway, c: p.indigo },
        { label: '加密隧道', v: cats.tunnel, c: p.teal },
        { label: '数据与探针', v: cats.api, c: p.green },
        { label: '其他服务', v: cats.other, c: p.slate },
      ];
      bChart.setOption({
        animation: true,
        animationDuration: 420,
        grid: { top: 10, right: 48, bottom: 26, left: 88 },
        tooltip: { ...tipBase(p, 'axis'), axisPointer: { type: 'shadow' }, valueFormatter: (v) => `${v} 个端口` },
        xAxis: { type: 'value', minInterval: 1, splitNumber: 2, splitLine: { lineStyle: { color: p.gridLine, type: 'dashed' } }, axisLabel: { color: p.text3, fontSize: 10 } },
        yAxis: { type: 'category', inverse: true, data: rows.map((r) => r.label), axisLine: { show: false }, axisTick: { show: false }, axisLabel: { color: p.text2, fontSize: 11 } },
        series: [{
          type: 'bar',
          barMaxWidth: 14,
          data: rows.map((r) => ({ value: r.v, itemStyle: { color: r.c, borderRadius: [0, 5, 5, 0] } })),
          label: { show: true, position: 'right', color: p.text2, fontSize: 11, fontWeight: 600, formatter: '{c} 个' },
        }],
      }, true);
    }
  }

  window.addEventListener('resize', () => {
    charts.forEach((c) => {
      try { if (!c.isDisposed()) c.resize(); } catch (_) {}
    });
  });

  window.FleetVisualHub = {
    gatewayProviderEvidence,
    mountOverview,
    mountWorkbenches,
    mountGatewaySankey,
    mountGatewayLogs,
    mountQuantExtras,
    mountSkillsTreemap,
    mountLoginHub,
    mountProjects,
  };
})();
