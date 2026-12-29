/* Fleet Cockpit · text evaluation view */
(function fleetModelEvaluation() {
  'use strict';
  const labels = {
    scored: '已评分', partial: '部分维度可评分', pending: '待测', no_route: '缺少固定通道',
    authentication: '鉴权失败', forbidden: '权限受限', rate_limit: '通道限流', quota: '额度不足',
    timeout: '请求超时', model_unavailable: '通道未开放该型号', identity: '返回型号待核验',
    effort_mismatch: '回执推理档位不符', connection: '连接中断', parameters: '参数未获受理', endpoint: '接口不可用', upstream: '上游错误',
    incomplete: '输出未完成', invalid_answer: '答卷格式异常', invalid_response: '响应格式异常', rejected: '请求被拒绝',
  };
  const colors = ['var(--action-text)', 'var(--direct-text)', 'var(--route-text)', 'var(--stack-text)',
    'var(--chart-2)', 'var(--chart-1)', 'var(--success-text)', 'var(--warning-text)'];
  const state = { selection: null, custom: false, axis: null, sort: 'overall', ascending: false, effort: '', expanded: '' };
  let observer;
  const color = i => i < colors.length ? colors[i] : `hsl(${Math.round(137.508 * i) % 360} 55% var(--ev-lightness))`;
  const score = v => Number.isFinite(v) ? String(v) : '—';
  function resultLabel(r) {
    if (r.status === 'partial' && r.scores) {
      const values = Object.values(r.scores);
      return '部分成绩 · ' + values.reduce((n,v) => n+v.answered,0) + '/' + values.reduce((n,v) => n+v.count,0) + ' 题';
    }
    return labels[r.status] || '未取得成绩';
  }
  const byScore = (a, b) => (b.overall ?? -1) - (a.overall ?? -1) || a.label.localeCompare(b.label);
  function initial(rows, current) {
    const ordered = [...rows].filter(r => Object.values(r.scores || {}).some(v => Number.isFinite(v.score))).sort(byScore);
    const complete = ordered.filter(r => r.status === 'scored');
    const pool = complete.length >= 3 ? complete : ordered;
    if (!pool.length) return [];
    const chosen = [pool.find(r => r.model === current) || pool[0]];
    const distance = (a,b) => Object.keys(a.scores).reduce((sum,key) => {
      const av=a.scores[key]?.score, bv=b.scores[key]?.score;
      return sum + (Number.isFinite(av) && Number.isFinite(bv) ? Math.abs(av-bv) : 0);
    },0);
    while (chosen.length < Math.min(3,pool.length)) {
      const rest=pool.filter(r => !chosen.includes(r));
      const otherProviders=rest.filter(r => chosen.every(c => c.provider !== r.provider));
      const options=otherProviders.length ? otherProviders : rest;
      const separation=r => Math.min(...chosen.map(c => distance(c,r)));
      chosen.push(options.sort((a,b) => separation(b)-separation(a) || byScore(a,b))[0]);
    }
    return chosen.map(r => r.model);
  }
  const workAxisLabels = new Map([
    ['A股量化研究', ['A股', '量化']], ['软件开发', ['软件', '开发']], ['双Mac运维', ['双Mac', '运维']],
    ['Agent/办公自动化', ['Agent/', '办公']], ['知识库文档', ['知识库', '文档']],
    ['PPT答辩', ['PPT', '答辩']], ['课程/太极视频理解', ['课程/', '太极视频']],
  ]);
  const isDirectWork = (dimension, result) => result?.score_kind
    ? result.score_kind === 'published' : dimension.id === 'ppt' || dimension.id === 'video';
  const workKind = (d, result) => isDirectWork(d,result) ? '榜单公开原分' : '百分位加权分';
  const workValue = (d, result) => Number.isFinite(result?.score) ? `${workKind(d,result)} ${result.score} 分` : `${workKind(d,result)} · 无评分`;
  function paintPlot(plot, dims, series, esc, variant = 'local') {
    const published = variant === 'public', work = variant === 'work';
    const width = Math.max(work ? 1 : 245, Math.floor(plot.clientWidth));
    const compact = width < 640;
    const height = work ? (compact ? 254 : 286) : width < 490 ? 238 : 264;
    const left = published ? (width < 490 ? 31 : 41) : width < 490 ? 31 : 38;
    const captions = published && width >= 650;
    const right = work ? (compact ? 27 : 49) : published ? (width < 490 ? 24 : 42) : width < 490 ? 17 : 27;
    const top = 12, bottom = height - (captions || (work && compact) ? 46 : 32);
    const x = i => left + (width-left-right) * i / Math.max(1, dims.length-1);
    const y = v => bottom - (bottom-top) * v / 100;
    const grid = [0,20,40,60,80,100].map(v => `<g class="ev-grid"><line x1="${left}" x2="${width-right}" y1="${y(v)}" y2="${y(v)}"></line><text x="${left-9}" y="${y(v)+4}" text-anchor="end">${v}</text></g>`).join('');
    let any = false;
    const lines = series.map((r,i) => {
      const styleIndex = r.colorIndex ?? i;
      let path = '', connected = false;
      const points = [];
      dims.forEach((d,j) => {
        const s = r.scores?.[d.id];
        if (!Number.isFinite(s?.score)) { connected = false; return; }
        any = true;
        const px = x(j), py = y(s.score);
        path += `${connected ? 'L' : 'M'}${px},${py} `;
        connected = true;
        const value = work ? workValue(d,s) : `${s.score}%${published ? '' : `（${s.correct}/${s.count}）`}`;
        const title = `<title>${esc(r.label)} · ${esc(d.label)} ${value}</title>`;
        const mark = styleIndex%3 === 1 ? `<rect x="${px-3}" y="${py-3}" width="6" height="6" rx="0.7"/>`
          : styleIndex%3 === 2 ? `<path d="M${px},${py-4} l4,4 -4,4 -4,-4 Z"/>`
          : `<circle cx="${px}" cy="${py}" r="3.6"/>`;
        points.push(`<g class="ev-point" data-dim="${esc(d.id)}" data-score="${s.score}" data-px="${px}" data-py="${py}">${title}${mark}</g>`);
      });
      return `<g data-series-model="${esc(r.model)}" style="--series:${color(styleIndex)}"><path class="ev-line" d="${path}" stroke-dasharray="${['none','7 4','2 4'][styleIndex%3]}"/>${points.join('')}</g>`;
    }).join('');
    const axes = dims.map((d,i) => {
      const px=x(i), start=i ? (x(i-1)+px)/2 : left-6, end=i<dims.length-1 ? (px+x(i+1))/2 : width;
      const label = work ? d.label : published || width < 550 ? d.short : d.label;
      const wrapped = work && compact && (workAxisLabels.get(d.label) || [d.short || d.label]);
      return `<g data-axis-group="${esc(d.id)}" class="ev-axis">
        <line x1="${px}" x2="${px}" y1="${top-4}" y2="${bottom}"/>
        <text x="${px}" y="${work ? bottom+16 : height-(captions?24:8)}" text-anchor="middle">${wrapped ?
          wrapped.map((part,j) => `<tspan x="${px}" dy="${j ? 13 : 0}">${esc(part)}</tspan>`).join('') : esc(label)}</text>
        ${captions ? `<text class="pub-axis-caption" x="${px}" y="${height-8}" text-anchor="middle">${esc(d.caption || d.label)}</text>` : ''}
        <rect class="ev-axis-hit" data-ev-axis="${esc(d.id)}" x="${start}" width="${end-start}" y="0" height="${height}" fill="transparent" tabindex="0" role="button" aria-label="查看${esc(d.label)}各模型${work ? workKind(d) : '得分'}"/></g>`;
    }).join('');
    const chartLabel = work ? '七类工作场景折线图，前五项为百分位加权分，PPT 和视频为榜单公开原分' :
      published ? '公开多项评测成绩折线图' : '各模型六维正确率折线图';
    plot.innerHTML = `<svg viewBox="0 0 ${width} ${height}" width="100%" height="${height}" role="group" aria-label="${chartLabel}，纵轴零至一百">${grid}${work ? axes+lines : lines+axes}</svg>
      ${!any ? `<div class="ev-no-points">${series.length ? '所选型号暂无可绘制的成绩' : '选择模型以显示曲线'}</div>` : ''}`;
  }

  function disconnect() { observer?.disconnect(); }
  function mount(root, report, esc, iconFor, current) {
    disconnect();
    if (!root) return;
    if (!report?.dimensions?.length) {
      root.innerHTML = '<div class="ccs-card">统一评测结果暂不可用</div>';
      return;
    }
    const rows = report.results;
    const dims = report.dimensions;
    const partial = rows.filter(r => r.status === 'partial').length;
    const unavailable = report.attempted - report.scored - partial;
    const lookup = new Map(rows.map(r => [r.model, r]));
    const selected = state.selection = new Set([...(state.custom ? state.selection : initial(rows,current))].filter(id => lookup.has(id)));
    const $ = sel => root.querySelector(sel);
    const brand = r => {
      const img = iconFor(r.model);
      return img ? `<img class="ev-brand" alt="" src="${esc(img)}">` : '';
    };
    const status = r => `<span class="ev-status ${r.status === 'scored' ? 'is-good' : ''}">${esc(resultLabel(r))}</span>`;

    const selectedRows = () => [...selected].map(id => lookup.get(id)).filter(Boolean);
    const when = report.at ? report.at.slice(0,16).replace('T',' ') : '待执行';
    root.innerHTML = `
      <section class="ev-card ev-hero">
        <div class="ev-heading">
          <div><div class="ev-meta">本机实测记录 <span>·</span> ${esc(when.slice(0,10))} <span>·</span> v${esc(report.version)}</div>
            <h2>模型能力对比</h2></div>
          <button class="btn ev-picker-btn" data-ev-open><i data-lucide="sliders-horizontal"></i>选择模型</button>
        </div>
        <div class="ev-chart-layout">
          <div class="ev-plot-column"><div class="ev-chart-unit">正确率（%）</div><div class="ev-plot"></div></div>
          <aside class="ev-legend"><div class="ev-legend-head"><strong>对比模型</strong><span class="ev-readout-label"></span></div><div class="ev-series"></div></aside>
        </div>
        <footer class="ev-facts">
          <span>已请求 <b>${report.attempted} / ${report.total}</b> 个接入型号</span><span><b>${report.scored}</b> 个完整成绩</span>
          ${partial ? `<span>部分成绩 <b>${partial}</b></span>` : ''}${unavailable ? `<span>未出分 <b>${unavailable}</b></span>` : ''}
          <span>每个型号 <b>${report.questions}</b> 题</span><time>${esc(when)} 北京时间</time>
        </footer>
      </section>
      <section class="ev-card ev-matrix">
        <div class="ev-heading"><div><h2>接入模型成绩表</h2><p>点击列名排序，展开型号可查看逐题得分与调用回执。</p></div>
          <label class="ev-filter">请求强度 <select data-ev-effort class="input"><option value="">全部</option>${[...new Set(rows.map(r => r.effort).filter(Boolean))].sort().map(e => `<option ${state.effort === e ? 'selected' : ''}>${esc(e)}</option>`).join('')}</select></label>
        </div>
        <div class="ev-table-wrap"><table class="ev-table"><thead></thead><tbody></tbody></table></div>
        <details class="ev-method"><summary>题集与计分方法</summary><p>文本能力小样本评测 v${esc(report.version)}。每个型号独立完成同一份中文合成题，无工具调用。${dims.map(d => `${esc(d.label)} ${d.count} 题`).join('、')}。每题精确匹配标准答案得 1 分。非指令题单独补交时也接受单个明确的答案值。每项显示答对题目占比，完整答卷按各题等权计算总分，同分并列。</p><p>默认展示常用型号，并优先选取其他供应商中曲线差异较大的型号。整卷未完成时按维度分批补测，仍缺答的题目可单独补测，题目与标准答案相同。请求强度取自实际发出的参数，各供应商对档位的定义可能不同。通道返回的型号通过核对后才判分；缺题的维度显示空缺。更新时间为本轮最新回执时间。</p><div class="ev-question-bank">${(report.question_catalog || []).map(d => `<details><summary>${esc(d.label)} · ${d.items.length} 题</summary>
          ${d.material ? `<p>${esc(d.material)}</p>` : ''}<dl>${d.items.map(([id,q,a]) => `<dt><b>${esc(id)}</b> ${esc(q)}</dt><dd>标准答案　${esc(a)}</dd>`).join('')}</dl></details>`).join('')}</div></details>
      </section>
      <dialog class="ev-dialog" aria-label="选择对比模型">
        <div class="ev-dialog-head"><h2>选择对比模型</h2><button class="btn" data-ev-close>完成</button></div>
        <input class="input ev-search" type="search" placeholder="搜索型号或供应商" aria-label="搜索对比模型">
        <div class="ev-picker-tools"><span class="ev-selected-count"></span><button data-ev-set="all">全选</button><button data-ev-set="default">默认对比</button><button data-ev-set="clear">清空</button></div>
        <div class="ev-options"></div>
      </dialog>`;
    const plot = $('.ev-plot');
    const dialog = $('.ev-dialog');
    let hover = null;
    function legend() {
      const axis = hover ?? state.axis;
      const d = dims.find(v => v.id === axis);
      $('.ev-readout-label').textContent = d ? d.label : '综合分';
      $('.ev-series').innerHTML = selectedRows().map((r,i) => {
        const v = d ? r.scores?.[d.id] : null;
        const value = d ? v?.score : r.overall;
        const note = d && v ? `${v.correct}/${v.count} 题${v.answered < v.count ? ` · 作答 ${v.answered}` : ''}` : r.effort || '—';
        return `<div class="ev-legend-row" style="--series:${color(i)}"><i></i>
          <div class="ev-series-name"><b title="${esc(r.label)}">${esc(r.label)}</b><small>${esc(note)}${!r.scores ? ' · '+esc(resultLabel(r)) : ''}</small></div>
          <strong class="ev-value">${score(value)}</strong></div>`;
      }).join('') || '<p class="ev-hint">尚未选择模型</p>';
      plot.querySelectorAll('[data-axis-group]').forEach(g => g.classList.toggle('is-active', g.dataset.axisGroup === axis));
    }
    function draw() { paintPlot(plot, dims, selectedRows(), esc); legend(); }
    function value(r, k) { return k === 'overall' ? r.overall : r.scores?.[k]?.score; }
    function table() {
      const keys = [['overall','综合'], ...dims.map(d => [d.id,d.short])];
      $('.ev-table thead').innerHTML = `<tr><th scope="col">名次</th><th scope="col" class="ev-model-col">模型</th>${keys.map(([k,name]) =>
        `<th scope="col" aria-sort="${state.sort === k ? state.ascending ? 'ascending' : 'descending' : 'none'}"><button data-ev-sort="${esc(k)}">${esc(name)} <span>${state.sort === k ? state.ascending ? '↑' : '↓' : '↕'}</span></button></th>`).join('')}<th scope="col">结果</th></tr>`;
      const visible = rows.filter(r => !state.effort || r.effort === state.effort).sort((a,b) => {
        const av=value(a,state.sort), bv=value(b,state.sort);
        return (Number.isFinite(bv)-Number.isFinite(av)) || ((state.ascending ? 1 : -1)*((av ?? 0)-(bv ?? 0))) || a.label.localeCompare(b.label);
      });
      const ordered = visible.map(r => value(r,state.sort)).filter(Number.isFinite).sort((a,b) => b-a);
      $('.ev-table tbody').innerHTML = visible.map(r => {
        const val = value(r,state.sort), expanded = r.model === state.expanded;
        return `<tr data-ev-row="${esc(r.model)}"><td class="ev-rank">${Number.isFinite(val) ? ordered.indexOf(val)+1 : '—'}</td>
          <th scope="row" class="ev-model-col"><button class="ev-model-btn" data-ev-details="${esc(r.model)}" aria-expanded="${expanded}">${brand(r)}<span>${esc(r.label)}<small>${esc(r.effort || '—')}</small></span></button></th>
          ${keys.map(([k]) => `<td class="${k === 'overall' ? 'ev-total' : ''}" data-ev-cell="${esc(k)}">${score(value(r,k))}</td>`).join('')}<td>${status(r)}</td></tr>
          ${expanded ? `<tr class="ev-details"><td colspan="${keys.length + 3}">
            <strong>${esc(r.label)} · ${esc(resultLabel(r))}</strong>
            <p>交卷方式 ${r.delivery === 'sections' ? '分维度补测' : '整卷'}　通道 ${esc(r.provider || '—')}　请求强度 ${esc(r.effort || '—')}　回执型号 ${esc(r.returned_model || '—')}</p>
            ${r.retry_at ? `<p>供应商允许重试时间　${esc(r.retry_at.slice(0,16).replace('T',' '))} 北京时间</p>` : ''}
            ${(r.attempts || []).map(a => `<p>${esc(a.at.slice(0,19).replace('T',' '))}　${esc(dims.find(d => d.id === a.section)?.label || '整卷')}${a.question ? ' / '+esc(a.question) : ''} · ${esc(a.protocol)} · HTTP ${esc(a.http ?? '—')} · ${(a.ms/1000).toFixed(1)} 秒${Number.isInteger(a.output_tokens) ? ' · 输出 '+a.output_tokens.toLocaleString('zh-CN')+' tokens' : ''}${a.reported_effort ? ' · 回执强度 '+esc(a.reported_effort) : ''} · ${esc(labels[a.status] || a.status)}</p>`).join('')}
            ${r.marks ? `<div class="ev-marks">${Object.entries(r.marks).map(([id,hit]) => `<span>${esc(id)} ${hit === true ? '✓' : hit === false ? '×' : '—'}</span>`).join('')}</div>` : ''}</td></tr>` : ''}`;
      }).join('');
    }
    function options() {
      const q = $('.ev-search').value.trim().toLowerCase();
      $('.ev-selected-count').textContent = `已选 ${selected.size} / ${rows.length}`;
      $('.ev-options').innerHTML = rows.filter(r => (r.label+' '+(r.provider||'')).toLowerCase().includes(q)).map(r =>
        `<label class="ev-option">${brand(r)}<span><b>${esc(r.label)}</b><small>${esc(r.effort || '—')} · ${esc(resultLabel(r))}</small></span><input type="checkbox" data-ev-check="${esc(r.model)}" ${selected.has(r.model) ? 'checked' : ''}></label>`).join('') || '<p class="ev-hint">没有匹配的型号</p>';
    }
    function selectAxis(axis) { state.axis = state.axis === axis ? null : axis; hover=null; legend(); }
    root.onclick = event => {
      const t = event.target.closest('button, [data-ev-axis]');
      if (!t) return;
      if (t.hasAttribute('data-ev-open')) { $('.ev-search').value=''; options(); dialog.showModal(); $('.ev-search').focus(); }
      if (t.hasAttribute('data-ev-close')) dialog.close();
      if (t.dataset.evSet) {
        state.custom = t.dataset.evSet !== 'default';
        selected.clear();
        const ids=t.dataset.evSet === 'all' ? rows.map(r => r.model) : t.dataset.evSet === 'default' ? initial(rows,current) : [];
        ids.forEach(id => selected.add(id)); options(); draw();
      }
      if (t.dataset.evAxis) selectAxis(t.dataset.evAxis);
      if (t.dataset.evSort) {
        state.ascending = state.sort === t.dataset.evSort ? !state.ascending : false;
        state.sort=t.dataset.evSort; table(); $(`[data-ev-sort="${state.sort}"]`).focus({preventScroll:true});
      }
      if (t.dataset.evDetails) {
        state.expanded = state.expanded === t.dataset.evDetails ? '' : t.dataset.evDetails;
        table(); $(`[data-ev-details="${CSS.escape(t.dataset.evDetails)}"]`).focus({preventScroll:true});
      }
    };
    root.onchange = event => {
      const t=event.target;
      if (t.dataset.evCheck) {
        state.custom = true;
        if (t.checked) selected.add(t.dataset.evCheck); else selected.delete(t.dataset.evCheck);
        $('.ev-selected-count').textContent = `已选 ${selected.size} / ${rows.length}`; draw();
      }
      if (t.hasAttribute('data-ev-effort')) { state.effort=t.value; table(); }
    };
    $('.ev-search').oninput = options;
    plot.onpointerover = e => { if (e.pointerType !== 'touch' && e.target.dataset.evAxis) { hover=e.target.dataset.evAxis; legend(); } };
    plot.onpointerleave = () => {hover=null; legend();};
    plot.addEventListener('focusin', e => {hover=e.target.dataset.evAxis || null; legend();});
    plot.addEventListener('focusout', () => {hover=null; legend();});
    plot.onkeydown = e => {
      const axis=e.target.dataset.evAxis;
      if (!axis) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectAxis(axis); }
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        const i=(dims.findIndex(d => d.id === axis)+(e.key === 'ArrowRight' ? 1 : -1)+dims.length)%dims.length;
        plot.querySelector(`[data-ev-axis="${dims[i].id}"]`).focus();
      }
    };
    dialog.addEventListener('click', e => { if (e.target === dialog) {
      const rect=dialog.getBoundingClientRect();
      if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) dialog.close();
    } });
    draw(); table();
    let lastWidth=plot.clientWidth;
    observer=new ResizeObserver(() => {if (lastWidth !== plot.clientWidth) { lastWidth=plot.clientWidth; draw(); }});
    observer.observe(plot);
  }
  const publicState = {set:0, effort:'', axis:null, sort:'intelligence-index', asc:false, detail:'', selected:null, selectionKey:''};
  function mountPublic(root, data, filter, esc, iconFor) {
    disconnect();
    if (!root) return;
    const pub = data?.public;
    if (!pub?.profiles?.length) {
      root.innerHTML = '<section class="ev-card ev-heading">公开评测快照暂不可用</section>';
      return;
    }
    const ui = publicState;
    const $ = selector => root.querySelector(selector);
    const metrics = new Map(pub.metrics.map(m => [m.id, m]));
    const sets = [
      ['综合能力', ['hle-diamond','critpt-v2-hard','frontiercode-2-0','terminalbench-4-1','automationbench-aa','mlcr-aa']],
      ['金融与办公', ['atlas-finance-aa','aa-analyst-agent','aa-calendarbench','aa-inboxbench','automationbench-aa','gdp-pdf']],
      ['前沿推理', ['frontierphysics','hle-diamond','critpt-v2-hard','frontiercode-2-0','terminalbench-4-1']],
      ['科学与数学', ['gpqa-diamond','aime-2025','humanitys-last-exam','hle-diamond','critpt','critpt-v2-hard']],
      ['编程与工具', ['livecodebench','scicode','frontiercode-2-0','terminalbench-4-1','terminal-bench-science','tau2-bench']],
      ['长文与多模态', ['artificial-analysis-long-context-reasoning','mlcr-aa','mmmu-pro','mka','vials-aa']],
      ['指令与知识工作', ['ifbench','omniscience-accuracy','automationbench-aa','gdp-pdf','harvey-lab-aa','aa-analyst-agent']],
    ].map(([name,keys])=>[name,keys.filter(k=>metrics.get(k)?.unit==='%')]).filter(([,keys])=>keys.length);
    if (!sets[ui.set]) ui.set=0;
    const scopes = [['configured','已配置'],['mainstream','主流评测目录'],['used','已使用'],['all','全部型号'],['price','价格目录']];
    const levels = ['persistent','max','xhigh','high','medium','low','minimal','reasoning','none','non-reasoning','unspecified'];
    const levelName = e => ({unspecified:'档位未披露', 'non-reasoning':'非推理', reasoning:'推理开启'})[e] || e;
    const precision = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2,minimumFractionDigits:0});
    const fmt = n => Number.isFinite(n) ? precision.format(n) : '—';
    const unitName = unit => unit === 'points' ? '分' : unit;
    const link = (url, title) => `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(title)}</a>`;
    const option = (v, label, selected) => `<option value="${esc(v)}"${v === selected ? ' selected' : ''}>${esc(label)}</option>`;
    const profileURL = p => `https://artificialanalysis.ai/models/${encodeURIComponent(p.release)}`;
    const byRelease = new Map(), byModel = new Map();
    for (const p of pub.profiles) {
      if (!byRelease.has(p.release)) byRelease.set(p.release, []);
      byRelease.get(p.release).push(p);
      byModel.set(p.model,p.release);
    }
    for (const list of byRelease.values()) {
      list.sort((a,b) => {
        const order = p => {
          const level = levels.indexOf(p.effort);
          return level < 0 ? levels.length : level;
        };
        return order(a)-order(b) || Number(a.qualified)-Number(b.qualified) || a.label.localeCompare(b.label);
      });
    }
    function archivedEvidence() {
      const byHost = new Map();
      for (const group of data.cohorts) {
        let u;
        try { u = new URL(group.source); } catch { continue; }
        if (u.protocol !== 'https:' || u.username || u.password || !group.rows?.length) continue;
        if (!byHost.has(u.hostname)) byHost.set(u.hostname,[]);
        byHost.get(u.hostname).push(group);
      }
      if (!byHost.size) return '';
      const hosts = [...byHost.keys()].sort((a,b)=>a.localeCompare(b));
      const host = byHost.has(filter.source) ? filter.source : hosts[0];
      const groups = byHost.get(host);
      const suite = groups.find(g=>g.id===filter.suite) || groups[0];
      const kind = suite.evidence_kind==='benchmark_author_leaderboard' ? '维护方榜单' : '厂商公布';
      const setting = g => [g.benchmark,g.harness,g.effort,g.benchmark_version].filter(Boolean).join(' · ');
      const value = row => Number.isFinite(row.score) ? fmt(row.score) + (suite.unit==='percent' ? '%' : ' '+unitName(suite.unit)) : '—';
      return `<details class="ev-archive ev-card pub-archive">
        <summary>维护方榜单与厂商公布成绩</summary>
        <p>历史分榜按原始来源、评测环境和推理档位分开列出。这里的成绩不计入最新综合榜。</p>
        <div class="pub-table-controls">
          <label>来源<select class="input" data-benchmark-filter="source">${hosts.map(h=>option(h,h,host)).join('')}</select></label>
          <label>分榜<select class="input" data-benchmark-filter="suite">${groups.map(g=>option(g.id,setting(g),suite.id)).join('')}</select></label>
        </div>
        <p>${link(suite.source,kind+' ↗')} · ${esc(setting(suite))}</p>
        <div class="ev-table-wrap"><table class="ev-table" aria-label="历史分榜原始记录"><thead><tr><th>型号</th><th>原始成绩</th><th>记录日期</th></tr></thead>
          <tbody>${suite.rows.map(r=>`<tr><th scope="row">${esc(r.label || r.model)}</th><td>${esc(value(r))}</td><td>${esc(r.observed_at?.slice(0,10) || '未标注')}</td></tr>`).join('')}</tbody></table></div>
      </details>`;
    }
    const references = new Map();
    for (const c of data.cohorts) for (const r of c.rows) {
      const id = pub.model_releases[r.model.toLowerCase()] || r.model.toLowerCase();
      if (!references.has(id)) references.set(id,[]);
      references.get(id).push({row:r,group:c});
    }
    const list = [], seen = new Set();
    const inventory = data.models.filter(m => filter.scope === 'all' || m.scopes.includes(filter.scope));
    inventory.sort((a,b) => Number(b.scopes.includes('configured'))-Number(a.scopes.includes('configured')) || a.id.localeCompare(b.id));
    for (const m of inventory) {
      const release = byModel.get(m.id) || pub.model_releases[m.id];
      if (release && seen.has(release) && !m.scopes.includes('configured')) continue;
      if (release) seen.add(release);
      const profiles = byRelease.get(release) || [];
      const refs = references.get(release || m.id) || [];
      const independent = profiles.length > 0 || refs.some(r => r.group.evidence_kind === 'benchmark_author_leaderboard');
      list.push({id:m.id,aliases:m.aliases,profiles,refs,independent,name:profiles[0]?.name || m.id});
    }
    const availableLevels = levels.filter(l => list.some(m => m.profiles.some(p => p.effort === l)));
    const byId = new Map(list.map(m => [m.id,m]));
    const modelCount = list.length;
    const independentCount = list.filter(m => m.independent).length;
    const vendorOnly = list.filter(m => !m.independent && m.refs.length).length;
    const sourceName = 'Artificial Analysis';
    root.innerHTML = `<section class="ev-card ev-hero ev-public">
      <header class="ev-heading"><div><div class="ev-meta">${sourceName} <span>·</span> 独立评测</div><h2>多维能力对比</h2></div>
        <div class="pub-tools"><label class="sr-only" for="pub-scope">型号范围</label>
        <select id="pub-scope" class="input" data-benchmark-filter="scope">${scopes.map(([k,n]) => option(k,n,filter.scope)).join('')}</select>
        <button class="btn ev-picker-btn" data-pub-open><i data-lucide="sliders-horizontal"></i>比较模型</button></div></header>
      <div class="pub-controls"><label>测试维度 <select class="input" data-pub-set>${sets.map(([n],i)=>option(String(i),n,String(ui.set))).join('')}</select></label>
        <label>推理强度 <select class="input" data-pub-effort>${option('','各型号最高已评档',ui.effort)}${availableLevels.map(e=>option(e,levelName(e),ui.effort)).join('')}</select></label></div>
      <div class="ev-chart-layout"><div class="ev-plot-column"><div class="ev-chart-unit">单项得分（%）</div><div class="ev-plot"></div></div>
        <aside class="ev-legend"><div class="ev-legend-head"><strong>对比模型</strong><span class="pub-readout-label"></span></div><div class="ev-series"></div></aside></div>
      <div class="pub-axis-note"></div>
      <footer class="ev-facts"><span>独立成绩 <b>${independentCount} / ${modelCount}</b></span><span>仅厂商公布 <b>${vendorOnly}</b></span><span>暂无公开分数 <b>${modelCount-independentCount-vendorOnly}</b></span>
        <time>${esc(pub.observed_at)} 快照 · ${link(pub.method,'评测方法')}</time></footer></section>
      <section class="ev-card ev-matrix pub-matrix"><div class="ev-heading"><div><h2>对比明细</h2><p>范围与推理强度沿用上方对比图。展开行可查看具体档位与来源。</p></div></div>
        <div class="pub-table-controls"><label>排名指标 <select class="input" data-pub-rank>${pub.metrics.map(m=>option(m.id,`${m.name}（${unitName(m.unit)}）`,ui.sort)).join('')}</select></label>
          <input class="input" type="search" aria-label="搜索成绩表型号" placeholder="搜索型号或别名" data-benchmark-filter="query" value="${esc(filter.query)}"></div>
        <div class="ev-table-wrap"><table class="ev-table"><thead></thead><tbody></tbody></table></div>
        <details class="ev-method"><summary>排名口径与数据来源</summary><p>综合分使用 Artificial Analysis Intelligence Index v${esc((metrics.get('intelligence-index')?.version || '').match(/v([\d.]+)/)?.[1] || '—')}。每个单项沿用测试方定义，百分比、指数分、Elo 分别排序。并列分数共享名次，缺失值显示为「—」。</p>
        <p>默认每个型号取其已公开的最高推理档位。选择固定强度可按同一档名比较，发布方对档位的定义可能不同。未披露档位及额外回退设置保留原始标注。点击「比较模型」可叠加同一型号的多个公开设置。</p>
        <p>${link(pub.source,'独立总榜')} · ${link(pub.method,'计分方法')} · ${link('https://www.tbench.ai/','Terminal-Bench 维护方榜单')}</p></details></section>
      ${archivedEvidence()}
      <dialog class="ev-dialog" aria-label="选择公开评测模型"><div class="ev-dialog-head"><h2>选择型号与设置</h2><button class="btn" data-pub-close>完成</button></div>
        <input class="input pub-search" type="search" aria-label="搜索对比设置" placeholder="搜索型号或推理强度">
        <div class="ev-picker-tools"><span class="pub-count"></span><button data-pub-pick="all">每型号一条</button><button data-pub-pick="default">默认</button><button data-pub-pick="clear">清空</button></div>
        <div class="ev-options"></div></dialog>`;
    const plot = $('.ev-plot'), dialog = $('dialog'), table = $('.ev-table');
    let choices, byKey, selected, hover = null;
    const ghost = m => ({id:'gap/'+m.id, model:m.id, name:m.name, label:m.name, effort:'',setting:ui.effort ? `${levelName(ui.effort)} 无成绩` : m.refs.length?'见分榜来源':'暂无独立成绩', scores:{}});
    const eligible = m => m.profiles.filter(p => !ui.effort || (p.effort === ui.effort && !p.qualified));
    const best = m => eligible(m)[0] || ghost(m);
    const metric = k => metrics.get(k);
    const dims = () => sets[ui.set][1].map(k => {
      const name=metric(k).name;
      const caption=({'artificial-analysis-long-context-reasoning':'AA-LCR v1.1','humanitys-last-exam':'HLE',
        'terminal-bench-science':'TB-Science 0.1','omniscience-accuracy':'AA-Omniscience',
        'critpt-v2-hard':'CritPt v2 Hard','frontiercode-2-0':'FrontierCode 2.0','automationbench-aa':'AutomationBench'})[k] || name;
      return {id:k,label:name,short:metric(k).domain,caption};
    });
    const metricLabel = (m, n) => Number.isFinite(n) ? `${fmt(n)}${m.unit === '%' ? '%' : ' '+unitName(m.unit)}` : '—';
    const status = m => m.profiles.length ? '独立评测' : m.independent ? '维护方分榜' : m.refs.length ? '仅厂商公布' : '暂无公开分数';
    const settingsLabel = p => p.setting === p.effort ? levelName(p.effort) : p.setting;
    const series = () => [...selected].map(k => byKey.get(k)).filter(Boolean);
    function defaultIds() {
      const preferred = [data.failover?.client?.model,'gemini-4-neon','glm-5.3-flash'];
      const ids = new Set();
      const pool = [...preferred.map(id => byId.get(id)).filter(Boolean),...list];
      for (const m of pool) {
        const p = best(m);
        if (dims().some(d => Number.isFinite(p.scores[d.id]))) ids.add(p.id);
        if (ids.size === 3) break;
      }
      return ids;
    }
    function resetChoices() {
      choices = list.flatMap(m => eligible(m).length ? eligible(m) : [ghost(m)]);
      byKey = new Map(choices.map(p => [p.id,p]));
      const selectionKey = filter.scope + '/' + ui.effort;
      if (ui.selectionKey !== selectionKey) {ui.selected = null; ui.selectionKey = selectionKey;}
      selected = ui.selected === null ? defaultIds() : new Set([...ui.selected].filter(k => byKey.has(k)));
    }
    function readout() {
      const d = dims().find(v=>v.id === (hover || ui.axis)) || dims()[0];
      const m = metric(d.id);
      $('.pub-readout-label').textContent = m.domain;
      $('.ev-series').innerHTML = series().map((p,i) => `<div class="ev-legend-row" style="--series:${color(i)}"><i></i>
        <div class="ev-series-name"><b title="${esc(p.label)}">${esc(p.name)}</b><small>${esc(settingsLabel(p))}</small></div>
        <strong class="ev-value">${metricLabel(m,p.scores[d.id])}</strong></div>`).join('') || '<p class="ev-hint">尚未选择对比模型</p>';
      $('.pub-axis-note').innerHTML = `${link(m.url,m.name)} <span>· ${esc(m.domain)}</span>`;
      plot.querySelectorAll('[data-axis-group]').forEach(el => el.classList.toggle('is-active',el.dataset.axisGroup === d.id));
    }
    function draw() {
      const lines = series().map(p => ({model:p.id,label:p.label,scores:Object.fromEntries(dims().map(d=>[d.id,{score:p.scores[d.id]}]))}));
      paintPlot(plot,dims(),lines,esc,'public');
      readout();
    }
    function picker() {
      const query = $('.pub-search').value.trim().toLowerCase();
      $('.pub-count').textContent = `已选 ${selected.size} 条`;
      $('.ev-options').innerHTML = choices.filter(p => `${p.model} ${p.label} ${p.setting}`.toLowerCase().includes(query)).map(p =>
        `<label class="ev-option"><span><b>${esc(p.name)}</b><small>${esc(settingsLabel(p))} · ${Object.keys(p.scores).length} 项</small></span>
        <input type="checkbox" data-pub-profile="${esc(p.id)}"${selected.has(p.id)?' checked':''}></label>`).join('') || '<p class="ev-hint">没有匹配的设置</p>';
    }
    function details(m,p,span) {
      const note = pub.notes[m.id];
      const refs = m.refs.filter(({group}) => !(m.profiles.length && group.source === pub.source));
      return `<tr class="ev-details"><td colspan="${span}"><div class="pub-evidence"><p>目录型号 <strong>${esc(m.id)}</strong></p>
        ${note ? `<p>${esc(note.text)} ${link(note.url,'型号说明')}</p>` : ''}
        ${p.release ? `<p><strong>${esc(p.label)}</strong> · ${esc(settingsLabel(p))} · ${link(p.detail_page ? profileURL(p) : pub.source,p.detail_page ? '型号评测原页' : '独立总榜原页')}
        ${p.leaderboard_fields?.length ? ' · '+link(pub.source,'总榜补录分项') : ''}</p>
        <div class="pub-all-scores">${pub.metrics.filter(v=>Number.isFinite(p.scores[v.id])).map(v=>`<span>${link(v.url,v.name)} <b>${metricLabel(v,p.scores[v.id])}</b></span>`).join('')}</div>` : `<p>${esc(p.setting)}</p>`}
        ${refs.length ? `<div class="pub-extra">${refs.map(({row:r,group:c})=>`<p>${esc(c.evidence_kind==='vendor_reported'?'厂商公布':'评测维护方')} · ${link(r.source,r.benchmark)} · ${fmt(r.score)}${r.unit==='percent'?'%':' '+esc(r.unit)} · ${esc(r.harness)} / ${esc(r.effort)} · ${esc(r.observed_at.slice(0,10))}</p>`).join('')}</div>` : ''}
        </div></td></tr>`;
    }
    function ranking() {
      const cols = [...new Set(['intelligence-index',...dims().map(d=>d.id),ui.sort])];
      table.tHead.innerHTML = `<tr><th>名次</th><th class="ev-model-col">模型 / 评测强度</th>${cols.map(k => {
        const m=metric(k), label=k==='intelligence-index'?'AA 指数':m.domain;
        return `<th scope="col" aria-sort="${k===ui.sort?(ui.asc?'ascending':'descending'):'none'}"><button title="${esc(m.name)} · ${esc(unitName(m.unit))}" data-pub-sort="${esc(k)}">${esc(label)} <span>${k===ui.sort?(ui.asc?'↑':'↓'):'↕'}</span></button></th>`;
      }).join('')}<th>成绩来源</th></tr>`;
      const query = $('[data-benchmark-filter="query"]').value.toLowerCase().trim();
      const rows = list.filter(m=>`${m.id} ${m.name} ${m.aliases.join(' ')}`.toLowerCase().includes(query)).map(m=>({m,p:best(m)}));
      const value = r => r.p.scores[ui.sort];
      rows.sort((a,b) => Number(Number.isFinite(value(b)))-Number(Number.isFinite(value(a))) ||
        (ui.asc?1:-1)*((value(a)??0)-(value(b)??0)) || a.m.name.localeCompare(b.m.name));
      const scores = rows.map(value).filter(Number.isFinite).sort((a,b)=>b-a);
      table.tBodies[0].innerHTML = rows.map(r => {
        const {m,p} = r, v=value(r), expanded=ui.detail===m.id, img=iconFor(m.id);
        return `<tr data-pub-row="${esc(m.id)}"><td class="ev-rank">${Number.isFinite(v)?scores.indexOf(v)+1:'—'}</td>
          <th scope="row" class="ev-model-col"><button class="ev-model-btn" data-pub-detail="${esc(m.id)}" aria-expanded="${expanded}">${img?`<img class="ev-brand" src="${esc(img)}" alt="">`:''}<span>${esc(m.name)}<small>${esc(settingsLabel(p))}</small></span></button></th>
          ${cols.map(k=>`<td data-pub-cell="${esc(k)}" title="${esc(metric(k).name)} · ${Number.isFinite(p.scores[k])?p.scores[k]:'—'} ${esc(unitName(metric(k).unit))}" class="${k===ui.sort?'ev-total':''}">${fmt(p.scores[k])}</td>`).join('')}
          <td><span class="ev-status">${esc(status(m))}</span></td></tr>${expanded ? details(m,p,cols.length+3) : ''}`;
      }).join('') || `<tr><td colspan="${cols.length+3}">没有匹配的型号</td></tr>`;
      $('[data-pub-rank]').value = ui.sort;
    }
    root.onclick = e => {
      const b=e.target.closest('button,[data-ev-axis]');
      if (!b) return;
      if (b.hasAttribute('data-pub-open')) { $('.pub-search').value=''; picker(); dialog.showModal(); $('.pub-search').focus(); }
      if (b.hasAttribute('data-pub-close')) dialog.close();
      if (b.dataset.pubPick) {
        selected = b.dataset.pubPick==='all' ? new Set(list.map(m=>best(m).id)) : b.dataset.pubPick==='default' ? defaultIds() : new Set();
        ui.selected = selected; picker(); draw();
      }
      if (b.dataset.pubSort) {
        ui.asc=ui.sort===b.dataset.pubSort?!ui.asc:false; ui.sort=b.dataset.pubSort; ranking();
        $(`[data-pub-sort="${CSS.escape(ui.sort)}"]`).focus({preventScroll:true});
      }
      if (b.dataset.pubDetail) {
        ui.detail=ui.detail===b.dataset.pubDetail?'':b.dataset.pubDetail; ranking();
        $(`[data-pub-detail="${CSS.escape(b.dataset.pubDetail)}"]`).focus({preventScroll:true});
      }
      if (b.dataset.evAxis) {hover=null;ui.axis=b.dataset.evAxis;readout();}
    };
    root.onchange = e => {
      const el=e.target;
      if (el.hasAttribute('data-pub-set')) {ui.set=Number(el.value);ui.axis=null;hover=null;draw();ranking();}
      if (el.hasAttribute('data-pub-effort')) {ui.effort=el.value;resetChoices();draw();ranking();}
      if (el.hasAttribute('data-pub-rank')) {ui.sort=el.value;ui.asc=false;ranking();}
      if (el.dataset.pubProfile) {
        if (el.checked) selected.add(el.dataset.pubProfile); else selected.delete(el.dataset.pubProfile);
        ui.selected=selected;$('.pub-count').textContent=`已选 ${selected.size} 条`;draw();
      }
    };
    $('.pub-search').oninput = picker;
    $('[data-benchmark-filter="query"]').oninput = ranking;
    plot.onpointerover = e=>{if(e.pointerType!=='touch' && e.target.dataset.evAxis){hover=e.target.dataset.evAxis;readout();}};
    plot.onpointerleave = ()=>{hover=null;readout();};
    plot.addEventListener('focusin',e=>{if(e.target.dataset.evAxis){hover=e.target.dataset.evAxis;readout();}});
    plot.addEventListener('focusout',()=>{hover=null;readout();});
    plot.onkeydown = e=>{
      if(!e.target.dataset.evAxis) return;
      const items=Array.from(plot.querySelectorAll('[data-ev-axis]')), i=items.indexOf(e.target);
      if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();items[(i+(e.key==='ArrowLeft'?-1:1)+items.length)%items.length].focus();}
      if(e.key===' '||e.key==='Enter'){e.preventDefault();ui.axis=e.target.dataset.evAxis;hover=null;readout();}
    };
    dialog.addEventListener('click',e=>{if(e.target===dialog){const r=dialog.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();}});
    if (ui.effort && !availableLevels.includes(ui.effort)) ui.effort='';
    resetChoices(); draw(); ranking();
    let width=plot.clientWidth;
    observer=new ResizeObserver(()=>{if(width!==plot.clientWidth){width=plot.clientWidth;draw();}});
    observer.observe(plot);
  }
  const workState = {
    scope:'configured', effort:'', selected:null, axis:'', sort:'', asc:false,
    query:'', detail:'', evidence:'', styles:new Map(),
  };
  function mountWork(root, data, esc, iconFor) {
    disconnect();
    if (!root || !data?.ok) return;
    const ui = workState;
    const report = data.work;
    const ready = !!report?.dimensions?.length;
    const dims = ready ? report.dimensions : ['quant','coding','ops','automation','knowledge','ppt','video']
      .map((id,i) => ({id,label:[...workAxisLabels.keys()][i]}));
    const byDim = new Map(dims.map(d => [d.id, d]));
    const $ = selector => root.querySelector(selector);
    const levels = ['persistent','max','xhigh','high','medium','low','minimal','reasoning','none','non-reasoning','unspecified'];
    const levelName = e => ({unspecified:'档位未披露', 'non-reasoning':'非推理', reasoning:'推理开启'})[e] || e;
    const option = (value, label, current) => `<option value="${esc(value)}"${value === current ? ' selected' : ''}>${esc(label)}</option>`;
    const fmt = n => Number.isFinite(n) ? String(n) : '—';
    const percent = n => Number.isFinite(n) ? `${fmt(n)}%` : '—';
    const displayNumber = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2});
    const compactNumber = n => Number.isFinite(n) ? displayNumber.format(n) : '—';
    const comparable = (p, dim) => {
      const result = p?.scores?.[dim];
      return p?.rawOnly?.[dim] ? {...result, score:null} : result;
    };
    const workScore = (p, dim) => comparable(p,dim)?.score;
    const hasScore = p => dims.some(d => Number.isFinite(workScore(p, d.id)));
    const versionNote = status => {
      if (!status || status === 'as_published' || status === 'unavailable') return '';
      return status === 'system_only' ? '仅公布系统，底层型号未披露' : '版本待核';
    };
    const rows = report?.rows || [];
    const directDims = dims.filter(d => isDirectWork(d));
    const directComponent = (row,d) => row.scores?.[d.id]?.components?.[0];
    const referenceJudges = new Map(directDims.map(d => {
      const judges = new Set(rows.map(r => directComponent(r,d)).filter(c => c?.in_reference && c.judge).map(c => c.judge));
      return [d.id, judges.size === 1 ? [...judges][0] : null];
    }));
    function rawOnlyReason(row,d) {
      const c = directComponent(row,d);
      if (!Number.isFinite(c?.raw)) return '';
      const issue = versionNote(c.version_status || row.version_status);
      if (issue) return issue;
      const judge = referenceJudges.get(d.id);
      return judge && c.judge !== judge ? (c.judge ? '评委口径不同' : '评委未披露') : '';
    }
    const profiles = new Map(), keys = new Map();
    for (const row of rows) {
      const model = row.model.toLowerCase();
      const effort = row.effort || 'unspecified';
      const base = JSON.stringify([model, effort, row.profile_id || row.id || row.label, row.setting, row.harness]);
      const count = keys.get(base) || 0;
      keys.set(base, count+1);
      const group = profiles.get(model) || [];
      const rawOnly = Object.fromEntries(directDims.map(d => [d.id,rawOnlyReason(row,d)]).filter(([,reason]) => reason));
      group.push({...row, effort, rawOnly, key:`config:${base}:${count}`});
      profiles.set(model, group);
    }
    const inventory = (data.models || []).map(m => ({...m, profiles:profiles.get(m.id.toLowerCase()) || []}));
    const describe = p => {
      if (p.placeholder) return p.placeholder;
      const matching = profiles.get(p.model.toLowerCase()).filter(r => r.effort === p.effort && r.label === p.label);
      const sample = matching.length > 1 && Object.values(p.scores || {}).flatMap(d => d.components || []).find(c => c.setting || c.harness);
      const effort = levelName(p.effort), setting = p.setting || sample?.setting;
      const parts = [versionNote(p.version_status), setting?.trim().toLowerCase() === effort.toLowerCase() ? '' : effort,
        setting, p.harness || sample?.harness].flatMap(v => v?.trim() || []);
      return [...new Map(parts.map(part => [part.toLowerCase(),part])).values()].join(' · ');
    };
    const scopes = [['configured','全部接入型号'],['mainstream','主流评测目录']];
    if (!byDim.has(ui.sort)) { ui.sort = dims[0].id; ui.asc = false; }
    if (!byDim.has(ui.axis)) ui.axis = ui.sort;
    root.innerHTML = `<section class="ev-card ev-hero work-hero">
      <header class="ev-heading"><div><h2>个人工作场景评分</h2>
        <p>前五项为百分位加权分，PPT 和视频为榜单公开原分。缺分处折线断开。</p></div>
        <button class="btn ev-picker-btn" data-work-open><i data-lucide="sliders-horizontal"></i>比较模型</button></header>
      <div class="work-controls">
        <label>型号范围 <select class="input" data-work-scope>${scopes.map(([id,label]) => option(id,label,ui.scope)).join('')}</select></label>
        <label>推理档位 <select class="input" data-work-effort></select></label>
      </div>
      <div class="ev-chart-layout"><div class="ev-plot-column"><div class="ev-chart-unit">纵轴 0–100 分 · 百分位加权 / 榜单公开原分</div><div class="ev-plot work-plot"></div></div>
        <aside class="ev-legend"><div class="ev-legend-head"><strong>对比模型</strong><span class="work-readout-label"></span></div><div class="ev-series"></div></aside></div>
      <div class="work-axis-note"></div>
      <footer class="ev-facts"><span class="work-counts"></span><span>${ready ? '— 无评分' : '工作场景评分快照待提供'}</span>
        ${report?.as_of ? `<time>快照 ${esc(report.as_of)}</time>` : ''}</footer>
    </section>
    <section class="ev-card ev-matrix work-matrix"><header class="ev-heading"><div><h2>按工作场景排名</h2>
      <p>默认每型号展示固定代表配置。指定档位后只列该档位的记录。展开型号可查看当前维度的评分证据和单列原分。</p></div></header>
      <div class="work-controls work-rank-controls"><label>排名维度 <select class="input" data-work-rank>${dims.map(d => option(d.id,d.label,ui.sort)).join('')}</select></label>
        <input class="input" type="search" aria-label="搜索排名型号" placeholder="搜索型号或配置" data-work-query value="${esc(ui.query)}"></div>
      <div class="ev-table-wrap"><table class="ev-table work-table"><thead></thead><tbody></tbody></table></div>
      <details class="ev-method"><summary>评分口径</summary>
        <p>A股量化研究、软件开发、双Mac运维、Agent/办公自动化、知识库文档使用百分位加权分（0–100）。PPT答辩及课程/太极视频理解使用榜单公开原分（0–100）。</p>
        <p>缺分留空，覆盖率显示计分权重。版本待核、底层型号未披露或评委口径不同的直评记录单列原分。图表和名次使用可比成绩。</p>
        ${report?.methodology ? `<p>${esc(report.methodology)}</p>` : ''}</details>
    </section>
    <dialog class="ev-dialog work-dialog" aria-label="选择工作场景对比模型"><div class="ev-dialog-head"><h2>选择型号与公开记录</h2><button class="btn" data-work-close>完成</button></div>
      <input class="input work-picker-query" type="search" aria-label="搜索对比型号与配置" placeholder="搜索型号、别名或档位">
      <div class="ev-picker-tools"><span class="ev-selected-count"></span><button data-work-pick="all">每型号全选</button><button data-work-pick="default">默认</button><button data-work-pick="clear">清空</button></div>
      <div class="ev-options"></div>
    </dialog>`;
    const plot = $('.work-plot'), dialog = $('dialog'), table = $('.work-table');
    const matching = (query, m, p) => [m.id, ...m.aliases, p.label, describe(p)].some(text => text?.toLowerCase().includes(query));
    let list, choices, byKey, selected, hover = '';
    const series = () => [...selected].map(k => byKey.get(k).p);
    const placeholder = m => ({key:`gap:${m.id}`, model:m.id, label:m.id, scores:{}, rawOnly:{}, placeholder:
      !ready ? '等待工作评分' : ui.effort ? `${levelName(ui.effort)} · 无该档配置` :
        m.profiles.length ? '暂无固定代表配置' : '暂无工作评分'});
    const available = m => ui.effort ? m.profiles.filter(p => p.effort === ui.effort) : m.profiles;
    const representative = m => {
      const candidates = available(m);
      return candidates.find(p => p.is_reference === true) || (ui.effort && candidates[0]) || placeholder(m);
    };
    function defaultSelection() {
      const current = data.failover?.client?.model?.toLowerCase();
      const countBits = mask => {
        let count = 0;
        for (; mask; mask &= mask-1) count++;
        return count;
      };
      const entries = list.map(m => {
        const p = representative(m);
        const values = dims.map(d => workScore(p,d.id));
        const mask = values.reduce((bits,n,i) => Number.isFinite(n) ? bits | (1 << i) : bits,0);
        const published = values.reduce((sum,n,i) => isDirectWork(dims[i]) && Number.isFinite(n) ? sum+n : sum,0);
        return {m,p,mask,published,count:countBits(mask),segments:countBits(mask & (mask >> 1)),
          family:iconFor(m.id) || m.id.toLowerCase().split(/[-.:/]/)[0]};
      }).sort((a,b) => a.p.key < b.p.key ? -1 : a.p.key > b.p.key ? 1 : 0);
      const byQuality = (a,b) => b.count-a.count || b.segments-a.segments || b.published-a.published;
      const candidates = entries.filter(v => v.mask);
      const anchor = entries.find(v => v.m.id.toLowerCase() === current) ||
        entries.find(v => v.m.aliases.some(alias => alias.toLowerCase() === current)) ||
        [...candidates].sort(byQuality)[0];
      if (!anchor) return new Set();
      const options = candidates.filter(v => v !== anchor);
      if (options.length < 2) return new Set([anchor,...options].map(v => v.p.key));
      const uncovered = mask => countBits(mask & ~anchor.mask);
      let bestPair, bestQuality;
      // Evaluate the pair together so an early pick cannot crowd out complementary coverage.
      for (const [i,a] of options.entries()) {
        for (let j = i+1; j < options.length; j++) {
          const b = options[j];
          const quality = [uncovered(a.mask | b.mask), a.count+b.count, a.segments+b.segments,
            new Set([anchor.family,a.family,b.family]).size, a.published+b.published];
          const decisive = bestQuality && quality.findIndex((value,k) => value !== bestQuality[k]);
          if (!bestQuality || (decisive >= 0 && quality[decisive] > bestQuality[decisive])) {
            bestPair = [a,b];
            bestQuality = quality;
          }
        }
      }
      bestPair.sort((a,b) => uncovered(b.mask)-uncovered(a.mask) || byQuality(a,b));
      return new Set([anchor,...bestPair].map(v => v.p.key));
    }
    function refreshChoices() {
      list = inventory.filter(m => m.scopes.includes(ui.scope));
      const availableLevels = new Set(list.flatMap(m => m.profiles.map(p => p.effort)));
      // Keep a selected effort on scope changes, even when that scope has no results at that effort.
      if (ui.effort) availableLevels.add(ui.effort);
      const orderedLevels = [...levels.filter(e => availableLevels.has(e)), ...[...availableLevels].filter(e => !levels.includes(e)).sort()];
      $('[data-work-effort]').innerHTML = option('','各型号固定代表配置',ui.effort) +
        orderedLevels.map(e => option(e,levelName(e),ui.effort)).join('');
      choices = list.flatMap(m => {
        const existing = available(m);
        const p = representative(m);
        return [...existing, ...(p.placeholder ? [p] : [])].map(p => ({m,p}));
      });
      byKey = new Map(choices.map(item => [item.p.key,item]));
      selected = ui.selected === null ? defaultSelection() : new Set([...ui.selected].filter(k => byKey.has(k)));
      const covered = list.filter(m => ui.effort ? available(m).some(hasScore) : hasScore(representative(m))).length;
      $('.work-counts').textContent = `有评分型号 ${covered} / ${list.length}`;
    }
    function readout() {
      const d = byDim.get(hover || ui.axis);
      $('.work-readout-label').textContent = d.label;
      $('.work-axis-note').textContent = [workKind(d),d.note].filter(Boolean).join(' · ');
      root.querySelectorAll('[data-work-value]').forEach(el => {
        const p = byKey.get(el.dataset.workValue)?.p;
        const result = comparable(p,d.id);
        const rawOnly = p?.rawOnly[d.id];
        el.classList.toggle('is-raw-only',!!rawOnly);
        el.textContent = rawOnly ? '原分单列' : compactNumber(result?.score);
        el.title = rawOnly ? `${rawOnly} · 原分单列` : workValue(d,result);
      });
      plot.querySelectorAll('[data-axis-group]').forEach(el => el.classList.toggle('is-active',el.dataset.axisGroup === d.id));
    }
    function draw() {
      const focusedAxis = plot.contains(document.activeElement) && document.activeElement.dataset.evAxis;
      const lines = series().map(p => {
        if (!ui.styles.has(p.key)) ui.styles.set(p.key,ui.styles.size);
        const scores = Object.fromEntries(dims.map(d => [d.id,comparable(p,d.id)]));
        return {...p, scores, model:p.key, colorIndex:ui.styles.get(p.key)};
      });
      paintPlot(plot,dims,lines,esc,'work');
      const legend = $('.ev-series'), scroll = legend.scrollTop;
      legend.innerHTML = lines.map(p => {
        const setting = describe(byKey.get(p.key).p);
        return `<div class="ev-legend-row" style="--series:${color(p.colorIndex)}" data-work-marker="${p.colorIndex%3}"><i aria-hidden="true"></i>
          <div class="ev-series-name"><b title="${esc(p.label)}">${esc(p.label)}</b><small title="${esc(setting)}">${esc(setting)}</small></div>
          <strong class="ev-value" data-work-value="${esc(p.key)}"></strong>
          <button type="button" class="work-remove" data-work-remove="${esc(p.key)}" aria-label="取消比较 ${esc(p.label)} ${esc(setting)}">×</button></div>`;
      }).join('') || '<p class="ev-hint">尚未选择对比模型</p>';
      legend.scrollTop = scroll;
      if (focusedAxis) $(`[data-ev-axis="${CSS.escape(focusedAxis)}"]`).focus({preventScroll:true});
      readout();
    }
    function picker() {
      const query = $('.work-picker-query').value.trim().toLowerCase();
      $('.ev-selected-count').textContent = `已选 ${selected.size} 条`;
      $('.ev-options').innerHTML = choices.filter(({m,p}) => matching(query,m,p)).map(({p}) => {
        const n = dims.filter(d => Number.isFinite(workScore(p,d.id))).length;
        const rawOnly = Object.keys(p.rawOnly).length;
        return `<label class="ev-option"><span><b>${esc(p.label)}</b><small>${esc(describe(p))}${!p.placeholder ? ` · ${n}/${dims.length} 项有可比成绩` : ''}${rawOnly ? ` · ${rawOnly} 项原分单列` : ''}</small></span>
          <input type="checkbox" data-work-profile="${esc(p.key)}"${selected.has(p.key) ? ' checked' : ''}></label>`;
      }).join('') || '<p class="ev-hint">没有匹配的型号或配置</p>';
    }
    function sourceLink(href, label) {
      try {
        const url = new URL(href);
        if (url.protocol === 'https:' || url.protocol === 'http:') {
          return `<a href="${esc(url.href)}" title="${esc(url.href)}" target="_blank" rel="noopener noreferrer">${esc(label || url.hostname)}</a>`;
        }
      } catch {}
      return esc(label || href || '—');
    }
    function renderEvidence(p) {
      const d = byDim.get(ui.sort);
      const summary = p.scores?.[d.id];
      const direct = isDirectWork(d,summary);
      const rawOnly = p.rawOnly[d.id];
      const components = new Map((d.components || []).map(c => [c.metric,c]));
      for (const c of summary?.components || []) components.set(c.metric,{...components.get(c.metric),...c});
      const facts = [...components.values()].map(c => {
        const rate = c.unit === '%' || c.unit === 'percent';
        const unit = rate ? '%' : c.unit === 'points' ? ' 分' : c.unit ? ` ${esc(c.unit)}` : '';
        const hasRaw = Number.isFinite(c.raw);
        const raw = hasRaw ? `${fmt(c.raw)}${unit}` : '—';
        const href = c.source_url || c.source;
        const source = sourceLink(href,c.source !== href ? c.source : '');
        const sourceDetail = c.source_detail && c.source_detail !== href ? sourceLink(c.source_detail,'公开记录原页') : '';
        const range = Number.isFinite(c.ci_half_width) && hasRaw
          ? `${fmt(c.raw)} ± ${fmt(c.ci_half_width)}${rate ? ' 个百分点' : unit}${Number.isFinite(c.runs) ? `（${c.runs} 次评测）` : ''}` : '—';
        return `<div class="work-component"><strong>${esc(c.label || c.metric)}</strong><dl>
          <dt>${direct ? '榜单原分' : '原始值'}</dt><dd>${raw}</dd><dt>权重</dt><dd>${percent(c.weight)}</dd>
          ${!direct || (!rawOnly && Number.isFinite(c.percentile)) ? `<dt>${direct ? '参考百分位' : '百分位'}</dt><dd>${fmt(c.percentile)}</dd>` : ''}
          <dt>来源</dt><dd>${source}${sourceDetail ? ` · ${sourceDetail}` : ''}</dd>
          <dt>评测版本</dt><dd>${esc(c.benchmark_version || (hasRaw ? '未披露' : '—'))}</dd>
          ${c.published_label ? `<dt>榜单记录</dt><dd>${esc(c.published_label)}</dd>` : ''}
          <dt>测试设置</dt><dd>${esc(c.setting || '—')}</dd><dt>Harness</dt><dd>${esc(c.harness || '—')}</dd>
          ${direct ? `<dt>评委（Judge）</dt><dd>${esc(c.judge || (hasRaw ? '未披露' : '—'))}</dd>
          <dt>榜单型号</dt><dd>${esc(c.model_version || '—')}</dd>
          <dt>${Number.isFinite(c.ci_level) ? percent(c.ci_level)+' ' : ''}置信区间</dt><dd>${range}</dd>
          <dt>提交日期</dt><dd>${esc(c.released_at || '—')}</dd>` : ''}
          ${c.source_updated_at ? `<dt>榜单更新</dt><dd>${esc(c.source_updated_at)}</dd>` : ''}
        </dl></div>`;
      }).join('');
      const coverage = summary?.coverage, rawCoverage = summary?.raw_coverage;
      const result = rawOnly ? `${rawOnly} · 原分单列` : workValue(d,summary);
      return `<p class="work-evidence-summary">${esc(d.label)} · ${esc(result)} · 计分覆盖 ${percent(coverage)}
        ${Number.isFinite(rawCoverage) && rawCoverage !== coverage ? ` · 原始证据覆盖 ${percent(rawCoverage)}` : ''}</p>
        ${d.note ? `<p>${esc(d.note)}</p>` : ''}${facts ? `<div class="work-components">${facts}</div>` : '<p>暂无分项证据</p>'}`;
    }
    function evidence(m,p) {
      const alternatives = !ui.effort && m.profiles.length ? [p,...m.profiles.filter(v => v !== p)] : [p];
      const active = alternatives.find(v => v.key === ui.evidence) || p;
      return `<tr class="ev-details"><td colspan="${dims.length+3}"><div class="work-evidence">
        <div class="work-evidence-header"><strong>${esc(m.id)}</strong>
        ${alternatives.length > 1 ? `<label>证据记录 <select class="input" data-work-evidence>${alternatives.map(v => option(v.key,`${v.label} · ${describe(v)}`,active.key)).join('')}</select></label>` :
          `<span>${esc(describe(p))}</span>`}</div>
        <div data-work-evidence-body>${renderEvidence(active)}</div></div></td></tr>`;
    }
    function ranking() {
      table.tHead.innerHTML = `<tr><th scope="col" class="work-rank-col">名次</th><th scope="col" class="ev-model-col">型号 / 配置</th>
        ${dims.map(d => {
          const active = d.id === ui.sort;
          return `<th scope="col" class="work-score-col${active ? ' is-ranked' : ''}"${active ? ` aria-sort="${ui.asc ? 'ascending' : 'descending'}"` : ''}>
            <button title="${esc(d.label)} · ${workKind(d)}" data-work-sort="${esc(d.id)}">${esc(d.short || d.label)} <span aria-hidden="true">${active ? (ui.asc ? '↑' : '↓') : '↕'}</span></button></th>`;
        }).join('')}<th scope="col" class="work-coverage-col" title="当前排名维度的计分覆盖率">覆盖</th></tr>`;
      const query = ui.query.trim().toLowerCase();
      const value = p => workScore(p,ui.sort);
      const ranked = list.flatMap(m => {
        const exact = ui.effort ? available(m) : [];
        return (exact.length ? exact : [representative(m)]).map(p => ({m,p}));
      }).filter(({m,p}) => matching(query,m,p)).sort(({p:a},{p:b}) =>
        Number(Number.isFinite(value(b))) - Number(Number.isFinite(value(a))) ||
        (ui.asc ? 1 : -1)*((value(a) ?? 0) - (value(b) ?? 0)) || a.label.localeCompare(b.label,'zh-CN'));
      const ranks = ranked.map(({p}) => value(p)).filter(Number.isFinite).sort((a,b) => b-a);
      table.tBodies[0].innerHTML = ranked.map(({m,p}) => {
        const v = value(p), expanded = ui.detail === p.key, img = iconFor(m.id);
        const coverage = p.scores?.[ui.sort]?.coverage;
        return `<tr data-work-row="${esc(m.id)}" data-work-row-key="${esc(p.key)}" data-work-row-effort="${esc(p.effort || '')}">
          <td class="ev-rank work-rank-col">${Number.isFinite(v) ? ranks.indexOf(v)+1 : '—'}</td>
          <th scope="row" class="ev-model-col"><button class="ev-model-btn" data-work-detail="${esc(p.key)}" aria-expanded="${expanded}">
            ${img ? `<img class="ev-brand" src="${esc(img)}" alt="">` : ''}<span>${esc(p.label)}<small>${esc(describe(p))}</small></span></button></th>
          ${dims.map(d => {
            const result = comparable(p,d.id), rawOnly = p.rawOnly[d.id];
            const label = rawOnly ? `${rawOnly} · 原分单列` : workValue(d,result);
            return `<td class="work-score-col${d.id === ui.sort ? ' is-ranked ev-total' : ''}" data-work-cell="${esc(d.id)}"
              title="${esc(d.label)} · ${esc(label)}">${rawOnly ? '<span class="ev-status">原分单列</span>' : compactNumber(result?.score)}</td>`;
          }).join('')}
          <td class="work-coverage-col" data-work-coverage title="${percent(coverage)}">${Number.isFinite(coverage) ? compactNumber(coverage)+'%' : '—'}</td></tr>${expanded ? evidence(m,p) : ''}`;
      }).join('') || `<tr><td colspan="${dims.length+3}">没有匹配的型号</td></tr>`;
      $('[data-work-rank]').value = ui.sort;
    }
    root.onclick = e => {
      const b = e.target.closest('button,[data-ev-axis],.ev-point');
      if (!b) return;
      if (b.hasAttribute('data-work-open')) {
        $('.work-picker-query').value = '';
        picker();
        dialog.showModal();
        $('.work-picker-query').focus();
      }
      if (b.hasAttribute('data-work-close')) dialog.close();
      if (b.dataset.workPick) {
        selected = b.dataset.workPick === 'all' ? new Set(list.map(m => representative(m).key)) :
          b.dataset.workPick === 'default' ? defaultSelection() : new Set();
        ui.selected = b.dataset.workPick === 'default' ? null : selected;
        picker(); draw();
      }
      if (b.dataset.workRemove) {
        selected.delete(b.dataset.workRemove);
        ui.selected = selected;
        draw();
        ($('[data-work-remove]') || $('[data-work-open]')).focus({preventScroll:true});
      }
      if (b.dataset.workSort) {
        ui.asc = ui.sort === b.dataset.workSort && !ui.asc;
        ui.sort = b.dataset.workSort;
        ranking();
        $(`[data-work-sort="${CSS.escape(ui.sort)}"]`).focus({preventScroll:true});
      }
      if (b.dataset.workDetail) {
        ui.detail = ui.detail === b.dataset.workDetail ? '' : b.dataset.workDetail;
        ui.evidence = '';
        ranking();
        $(`[data-work-detail="${CSS.escape(b.dataset.workDetail)}"]`).focus({preventScroll:true});
      }
      const axis = b.dataset.evAxis || b.dataset.dim;
      if (axis) { ui.axis = axis; hover = ''; readout(); }
    };
    root.onchange = e => {
      const el = e.target;
      if (el.hasAttribute('data-work-scope') || el.hasAttribute('data-work-effort')) {
        ui[el.hasAttribute('data-work-scope') ? 'scope' : 'effort'] = el.value;
        ui.selected = null; ui.detail = ''; ui.evidence = '';
        refreshChoices(); draw(); ranking();
      }
      if (el.hasAttribute('data-work-rank')) { ui.sort = el.value; ui.asc = false; ranking(); }
      if (el.dataset.workProfile) {
        if (el.checked) selected.add(el.dataset.workProfile); else selected.delete(el.dataset.workProfile);
        ui.selected = selected;
        $('.ev-selected-count').textContent = `已选 ${selected.size} 条`;
        draw();
      }
      if (el.hasAttribute('data-work-evidence')) {
        ui.evidence = el.value;
        $('[data-work-evidence-body]').innerHTML = renderEvidence(byKey.get(el.value).p);
      }
    };
    $('.work-picker-query').oninput = picker;
    $('[data-work-query]').oninput = e => { ui.query = e.target.value; ranking(); };
    const peek = axis => { hover = axis || ''; readout(); };
    plot.onpointerover = e => {
      const axis = e.target.closest('[data-ev-axis],.ev-point')?.dataset;
      if (e.pointerType !== 'touch' && axis) peek(axis.evAxis || axis.dim);
    };
    plot.onpointerleave = () => peek('');
    plot.addEventListener('focusin',e => peek(e.target.dataset.evAxis));
    plot.addEventListener('focusout',() => peek(''));
    plot.onkeydown = e => {
      const axis = e.target.dataset.evAxis;
      if (!axis) return;
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault();
        const nodes = [...plot.querySelectorAll('[data-ev-axis]')];
        const step = e.key === 'ArrowRight' ? 1 : -1;
        nodes[(nodes.indexOf(e.target)+step+nodes.length)%nodes.length].focus();
      }
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); ui.axis = axis; peek(''); }
    };
    refreshChoices(); draw(); ranking();
    let width = plot.clientWidth;
    observer = new ResizeObserver(() => { if (width !== plot.clientWidth) { width = plot.clientWidth; draw(); } });
    observer.observe(plot);
  }
  window.FleetModelEvaluation = {mount, mountPublic, mountWork, disconnect};
})();
