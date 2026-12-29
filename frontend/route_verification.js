/* Fleet Cockpit • 路由核对. All data is redacted by the local, read-only endpoint. */
(() => {
  'use strict';
  const rootId = 'fleet-route-verification';
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);
  const nf = new Intl.NumberFormat('zh-CN');
  const num = (n) => nf.format(Number(n) || 0);
  const deviceNames = {book:'MacBook', mini:'Mac mini'};
  const periods = {'today':'今天','24h':'24 小时','7d':'7 天','30d':'30 天'};
  const scopes = {regular:'常规', subagent:'子任务', background:'后台', unspecified:'其他'};
  const names = {
    codex:'Codex', chatgpt:'ChatGPT', claude:'Claude Code', 'claude-desktop':'Claude',
    hermes:'Hermes', workbuddy:'WorkBuddy', opencode:'OpenCode', openbot:'OpenBot', other:'未标明客户端',
  };
  const kinds = {
    agent_created_thread:'自动建会话', collab_spawn:'子任务', memory_consolidation:'记忆整理',
    compact:'上下文压缩', compaction:'上下文压缩', composer_predictions:'输入预测',
    guardian:'安全检查', ambient_suggestions:'后台建议', ambient_suggestion_safety:'建议检查',
    thread_title:'自动标题', thread_description:'摘要', voice_chat:'语音', system:'系统任务',
  };
  const verdicts = {
    same:['同名','ok'], variant:['别名或版本','ok'], group:['路由组','info'],
    routed:['网关改道','route'], different:['回报异名','warn'], missing:['未报模型','mute'],
    failed:['失败','fail'], handoff:['转交未闭合','warn'], unknown:['待核对','mute'],
  };
  const reasons = {
    timeout:'超时', rejected:'网关拒绝', cancelled:'已取消', rate_limit:'限流', auth:'授权失败',
    stream:'响应中断', http:'接口报错', unconfirmed:'状态不明',
  };
  const buckets = [
    ['ok','名称相符',['same','variant']], ['route','网关改道',['routed']], ['warn','回报异名',['different']],
    ['mute','待核对',['group','missing','unknown','handoff']], ['fail','失败或取消',['failed']],
  ];
  const size = 12;
  const model = (v, fallback = '未记录') => esc(v || fallback);
  const named = (table, v, fallback) => Object.hasOwn(table,v) ? table[v] : fallback;
  const agentName = v => named(names, String(v).toLowerCase(), v);
  const purpose = r => named(kinds, r.kind, r.kind || named(scopes,r.scope,'未标注'));
  const result = r => r.reason === 'cancelled' && r.verdict === 'failed' ? ['已取消','mute'] :
    named(verdicts,r.verdict,verdicts.unknown);
  const isMatch = (r, f) => !f || (f === 'retry' ? r.retried :
    buckets.some(([id,,values]) => id === f && values.includes(r.verdict)));
  const count = list => list.reduce((total, x) => total + x.count, 0);
  function stamp(value, date = false) {
    const d = new Date(value);
    if (!value || !Number.isFinite(d.getTime())) return '—';
    const pad = v => String(v).padStart(2,'0');
    return (date ? `${pad(d.getMonth()+1)}/${pad(d.getDate())} ` : '') +
      `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
  const defaults = () => ({device:'', scope:'', agent:'', query:'', filter:'', page:0, selected:0});
  const state = {...defaults(), mode:'paths', period:'24h', data:null, coverage:false};
  let root, ctl, request, timer, api, busy=false, offline=false;
  function render() {
    return `<section class="rv" id="${rootId}" aria-label="路由核对">
      <div class="rv-top">
        <div class="rv-title"><h2>路由核对</h2><span>被动监测</span></div>
        <div class="rv-actions"><div data-rv-periods class="rv-seg" role="group" aria-label="时间范围"></div>
          <button class="rv-btn" type="button" data-rv-action="refresh">刷新</button></div>
      </div>
      <div class="rv-status" role="status" data-rv-status>正在读取本地回执…</div>
      <div data-rv-content hidden>
        <div class="rv-tools">
          <select aria-label="设备" data-rv-input="device"></select>
          <select aria-label="客户端" data-rv-input="agent"></select>
          <select aria-label="用途" data-rv-input="scope"></select>
          <input type="search" aria-label="搜索模型或渠道" placeholder="搜索模型或渠道" data-rv-input="query" maxlength="96" autocomplete="off">
          <button type="button" class="rv-btn" data-rv-action="clear">重置</button>
        </div>
        <div class="rv-panel rv-overview" data-rv-chart></div>
        <div class="rv-panel rv-ledger">
          <div class="rv-list-top">
            <div class="rv-seg" data-rv-mode role="group" aria-label="查看方式"></div>
            <small data-rv-amount></small>
          </div>
          <div data-rv-detail></div>
          <div data-rv-rows></div>
        </div>
        <div data-rv-coverage></div>
        <div data-rv-foot class="rv-note"></div>
      </div>
    </section>`;
  }
  const find = s => root?.querySelector(`[data-rv-${s}]`);
  function seg(group, values, current) {
    return Object.entries(values).map(([key,label])=>`<button type="button" data-rv-action="${group}" data-value="${esc(key)}" aria-pressed="${key === current}">${esc(label)}</button>`).join('');
  }
  function select(key,title,options) {
    const el=find(`input="${key}"`);
    const html=[['',title], ...options].map(([v,t])=>`<option value="${esc(v)}">${esc(t)}</option>`).join('');
    if (el.innerHTML !== html) el.innerHTML=html;
    el.value=state[key];
  }
  function matches(r) {
    const term = state.query.trim().toLowerCase();
    return (!state.device || r.device === state.device) && (!state.agent || r.agent === state.agent)
      && (!state.scope || r.scope === state.scope) && (!term || [
        r.requested,r.routed,r.wire,r.served,r.provider,r.upstream,r.agent,agentName(r.agent),purpose(r),
        ...r.prior.flatMap(p => [p.provider,p.routed,p.wire]),
      ].some(v=>String(v||'').toLowerCase().includes(term)));
  }
  function chart(rows) {
    const total = count(rows);
    const bands = buckets.map(([id,label,values])=>[id,label,count(rows.filter(r => values.includes(r.verdict)))]);
    const button = (id,label,n) => `<button type="button" class="rv-stat rv-${id || 'all'}" data-rv-action="filter" data-value="${id}"
      aria-pressed="${state.filter === id}"><span>${label}</span><b>${num(n)}</b></button>`;
    return `<div class="rv-bands" aria-hidden="true">${bands.map(([id,,n])=> n ?
      `<i class="rv-${id}" style="flex-grow:${n}"></i>` : '').join('')}</div>
      <div class="rv-stats" role="group" aria-label="按核对结果筛选">
        ${button('','全部请求',total)}${bands.map(v=>button(...v)).join('')}
        ${button('retry','有重试',count(rows.filter(r=>r.retried)))}
      </div>`;
  }
  function tag(row) {
    const [title,tone]=result(row);
    return `<span class="rv-tag rv-${tone}">${title}</span>`;
  }
  function timeline(r) {
    if (!r.prior.length && !r.retried && !r.handed) return '';
    const steps = r.prior.concat(r);
    const tries = Math.max(steps.length, r.tries || 0);
    return `<div class="rv-timeline"><b>${r.handed?'已转交':num(tries)+' 次尝试'}</b>
      ${steps.map((a,i)=>{
        const final=i===steps.length-1 && !r.handed;
        const code=a.status ? `HTTP ${num(a.status)}` : '状态未知';
        const reason=named(reasons,a.reason,'');
        return `<span class="rv-step"><strong>${model(a.provider,'渠道未知')}</strong>
        ${model(a.wire || a.routed)} <em>${code} ${esc(reason)}</em>
        ${final?'':'<span aria-hidden="true">→</span>'}</span>`;
      }).join('')}
      ${tries>steps.length || r.handoffs>r.prior.length?'<small>部分尝试没有明细</small>':''}
      ${r.handed?'<small>未见最终回执</small>':''}</div>`;
  }
  function detail(r) {
    if (!r) return '';
    const final = r.served || (r.handed?'等待最终回执':r.reason ? '没有成功回执' : '上游未声明');
    const reason = named(reasons,r.reason,'');
    const stateText = [
      r.status ? 'HTTP '+r.status : '状态未知',
      r.upstream_status && r.upstream_status!==r.status ? '上游 '+r.upstream_status : '',
      reason, r.ms ? (r.ms/1000).toLocaleString('zh-CN',{maximumFractionDigits:2})+' 秒' : '',
    ].filter(Boolean).join(' · ');
    const nameMismatch=r.gateway==='different';
    const replyMismatch=r.report==='different';
    return `<article class="rv-detail" aria-label="所选请求链路">
      <div class="rv-caption">
        <span>${tag(r)} <b>${esc(agentName(r.agent))}</b> · ${esc(purpose(r))} · ${esc(deviceNames[r.device])}</span>
        <span>${state.mode==='paths'?'最近一次 · ':''}${stamp(r.time,true)}</span>
      </div>
      <div class="rv-flow">
        <div class="rv-node"><small>请求模型</small><b>${model(r.requested)}</b></div>
        <span class="rv-link ${nameMismatch?'rv-bend':''}" aria-hidden="true"></span>
        <div class="rv-node rv-mid">
          <small>${model(r.provider,'渠道未标明')}${r.upstream?' → '+esc(r.upstream):''}</small>
          <b>${model(r.routed)}</b>${r.wire?`<small>发出　${esc(r.wire)}</small>`:''}
        </div>
        <span class="rv-link ${replyMismatch?'rv-bend':''} ${!r.served?'rv-broken':''}" aria-hidden="true"></span>
        <div class="rv-node"><small>上游回报</small><b class="${r.served?'':'rv-dim'}">${esc(final)}</b></div>
      </div>
      <div class="rv-caption rv-end">
        <span>${nameMismatch && r.served ? '请求与网关选定的名称不同' :
          r.gateway==='group' ? '请求使用路由组' : r.verdict==='variant' ? '仅前缀、版本或规格标记不同' :
          !r.requested ? '缺少原始请求名' : !r.served?'无法确认响应模型': '根据网关记录核对名称'}
          ${replyMismatch?' · 回报名与发出名不同':''}</span><span>${esc(stateText)}</span>
      </div>
      ${timeline(r)}
    </article>`;
  }
  function rowsHtml(rows) {
    if (!rows.length) return `<div class="rv-empty">当前条件下没有路由记录
      <button type="button" class="rv-btn" data-rv-action="clear">清除筛选</button>
      ${state.period!=='30d'?'<button type="button" class="rv-btn" data-rv-action="period" data-value="30d">查看近 30 天</button>':''}</div>`;
    const start = state.page * size;
    const visible = rows.slice(start, start + size);
    const aggregated=state.mode==='paths';
    return `<div class="rv-grid rv-head" aria-hidden="true">
      <span>${aggregated?'最近一次':'时间'} / 客户端</span><span>请求模型</span><span>网关选定 / 渠道</span>
      <span>上游回报</span><span>核对结果</span><span>${aggregated?'请求数':'耗时'}</span></div>
      <div class="rv-list" aria-label="路由记录">${visible.map((r,i)=>`<button type="button"
        class="rv-grid rv-row" data-rv-action="row" data-value="${i+start}" aria-pressed="${state.selected===i+start}">
        <span><b>${esc(agentName(r.agent))}</b><small>${stamp(r.time,true)} · ${r.device==='mini'?'Mini':'Book'} · ${esc(purpose(r))}</small></span>
        <span class="rv-id" data-label="请求">${model(r.requested)}</span>
        <span class="rv-id" data-label="网关">${model(r.wire||r.routed)}<small>${model(r.provider,'渠道未标明')}</small></span>
        <span class="rv-id" data-label="回报">${model(r.served,'—')}</span>
        <span>${tag(r)}${r.retried?'<small>有重试</small>':''}</span>
        <span class="rv-number">${aggregated?num(r.count)+' 次':(r.ms?num(r.ms)+' ms':'—')}</span>
      </button>`).join('')}</div>
      <div class="rv-pager"><small>${num(start+1)}–${num(start+visible.length)} / ${num(rows.length)}</small>
        <button type="button" class="rv-btn" data-rv-action="prev" ${!start?'disabled':''}>上一页</button>
        <button type="button" class="rv-btn" data-rv-action="next" ${start+size>=rows.length?'disabled':''}>下一页</button>
      </div>`;
  }
  function coverage(data) {
    const apps = new Map(data.inventory.map(x=>[x.agent.toLowerCase(), {...x,count:0,reported:0,source:x.agent}]));
    for (const r of data.paths) {
      if (r.device !== 'book') continue;
      const key=r.agent.toLowerCase();
      if (!apps.has(key)) apps.set(key,{agent:key,label:agentName(r.agent),count:0,reported:0});
      const row=apps.get(key);
      row.source=r.agent;
      row.count+=r.count;
      if (r.served) row.reported+=r.count;
    }
    const list=Array.from(apps.values()).sort((a,b)=>b.count-a.count || Number(!!b.model)-Number(!!a.model));
    return `<div class="rv-panel rv-cover">
      <button type="button" class="rv-cover-head" data-rv-action="coverage" aria-expanded="${state.coverage}">
        <b>MacBook 客户端覆盖</b><span>${list.filter(x=>x.reported).length} 个有回报 · ${list.filter(x=>!x.reported).length} 个未见回报</span>
        <strong>${state.coverage?'收起 −':'展开 ＋'}</strong>
      </button>
      ${state.coverage?`<div class="rv-inventory">${list.map(x=>`<button type="button" data-rv-action="client"
        data-value="${esc(x.source)}" ${x.count?'':'disabled'}>
        <span>${esc(x.label)}</span>
        <small>${x.count?`${num(x.reported)} / ${num(x.count)} 条有回报`: x.model?'仅有会话记录':x.configured?'仅有配置':'仅检测到应用或配置'}</small>
        ${x.configured || x.entry ? `<em>设置 · ${esc(x.configured || '未指定模型')}${x.entry==='quota'?' · 额度保护 → Magpie':x.entry==='magpie'?' · Magpie':''}</em>`:''}
        ${x.model?`<em>会话所选 · ${esc(x.model)} · ${stamp(x.time,true)}</em>`:''}
      </button>`).join('')}</div><p>会话所选与网关回执分别统计，未经过网关的流量可能不可见。</p>`:''}
    </div>`;
  }
  function drawStatus() {
    if (!root) return;
    const d=state.data;
    const chips=[];
    if (offline) chips.push(d?'刷新失败，保留上次结果':'没有读到路由记录，请检查中控台连接后重试');
    if (d) {
      const {book,mini}=d.devices;
      chips.push(`MacBook · ${book.state==='missing'?'记录不可读':num(book.total)+' 条'}`);
      if (book.state==='partial' || book.limited) chips.push('部分记录不可用');
      if (mini.state==='missing') chips.push('Mac mini · 暂无采样');
      else {
        // A cached snapshot can outlive the probe's freshness window.
        const stale=mini.state==='stale' || Date.now()-Date.parse(mini.at)>90000;
        chips.push(`Mac mini · ${stale?'采样过期 · ':''}${mini.state==='partial'?'不完整 · ':''}${num(mini.total)} 条样本${mini.at?' · '+stamp(mini.at):''}`);
      }
      const old=Date.now()-Date.parse(d.time)>90000;
      chips.push(`${old?'上次记录 · ':'更新于 '}${stamp(d.time,old)}`);
    }
    if (busy) chips.push(d?'正在刷新…':'正在读取本地回执…');
    find('status').innerHTML=chips.map((v,i)=>`<span class="${offline&&i===0?'rv-error':''}">${esc(v)}</span>`).join('');
    find('periods').innerHTML=seg('period',periods,state.period);
    find('action="refresh"').disabled=busy;
  }
  function draw() {
    if (!root || !root.isConnected) return;
    const d=state.data;
    drawStatus();
    find('content').hidden=!d;
    if (!d) return;
    const options=Array.from(new Set(d.paths.filter(x=>!state.device||x.device===state.device).map(r=>r.agent))).sort();
    if (!options.includes(state.agent)) state.agent='';
    select('device','全部设备',Object.entries(deviceNames));
    select('agent','全部客户端',options.map(v=>[v,agentName(v)]));
    select('scope','全部用途',Object.entries(scopes));
    find('input="query"').value=state.query;
    const paths=d[state.mode].filter(matches).sort((x,y)=>y.time.localeCompare(x.time));
    find('mode').innerHTML=seg('mode',{paths:'按路径汇总',recent:'最近请求'},state.mode);
    find('chart').innerHTML=chart(paths);
    const rows=paths.filter(x=>isMatch(x,state.filter));
    if (state.selected >= rows.length) state.selected=state.page=0;
    const aggregated=state.mode==='paths';
    find('amount').textContent=aggregated ? `${num(rows.length)} 条路径 · ${num(count(rows))} 次请求` :
      `${num(rows.length)} 条 · 最多 Book 100 条 / Mini 60 条`;
    find('detail').innerHTML=detail(rows[state.selected]);
    find('rows').innerHTML=rowsHtml(rows);
    find('coverage').innerHTML=coverage(d);
    const isLocal=['localhost','127.0.0.1','[::1]'].includes(location.hostname);
    const bank=!!d.fingerprint_installed;
    find('foot').innerHTML=`<span>上游回报是接口声明，不能证明底层模型权重。${state.device==='book'?'':'Mini 仅含最近 60 条采样。'}
      ${d.devices.book.excluded?'本机已排除 '+num(d.devices.book.excluded)+' 条搜索、探测或非推理记录。':''}</span>
      ${bank&&isLocal?'<a href="http://127.0.0.1:43881/workbench" target="_blank" rel="noopener noreferrer">指纹工具 ↗　手动检测会用额度</a>':''}`;
  }
  function syncFocus(fn) {
    const active=document.activeElement;
    const attr=active?.dataset?.rvAction;
    const key=active?.dataset?.value;
    fn();
    if (attr && !active.isConnected) {
      const target=Array.from(root.querySelectorAll('[data-rv-action]')).find(el=>el.dataset.rvAction===attr && el.dataset.value===key);
      target?.focus({preventScroll:true});
    }
  }
  async function update(automatic=false) {
    if (!root?.isConnected || (automatic && (busy || document.hidden))) return;
    request?.abort();
    const next = new AbortController();
    request=next;
    const period=state.period;
    busy=true;
    drawStatus();
    const deadline=window.setTimeout(()=>next.abort(),18000);
    try {
      const d=await api(`/api/magpie/verification?period=${encodeURIComponent(period)}`,next.signal);
      if (request!==next) return;
      if (!d?.ok || d.version!==1 || d.period!==period || !Array.isArray(d.paths) || !Array.isArray(d.recent)
          || !Array.isArray(d.inventory) || !d.devices?.book || !d.devices?.mini) throw new Error('missing');
      const previous=state.data;
      // Do not shift a selected row under a reader during refresh.
      if (automatic && previous && (state.selected || state.page || root.querySelector('.rv-row:focus'))) {
        const sorted=x=>x[state.mode].filter(r=>matches(r)&&isMatch(r,state.filter)).sort((a,b)=>b.time.localeCompare(a.time));
        const prior=sorted(previous)[state.selected];
        const index=prior ? sorted(d).findIndex(r=>r.time===prior.time && r.agent===prior.agent &&
          r.device===prior.device && r.requested===prior.requested && r.provider===prior.provider && r.status===prior.status):-1;
        if (index>=0) {state.selected=index;state.page=Math.floor(index/size);}
      }
      state.data=d;
      offline=false;
    } catch {
      if (request!==next) return;
      offline=true;
      if (state.data && state.data.period!==state.period) state.period=state.data.period;
    } finally {
      window.clearTimeout(deadline);
      if (request===next && root?.isConnected) {
        busy=false;
        syncFocus(draw);
      }
    }
  }
  function act(e) {
    const btn=e.target.closest('[data-rv-action]');
    if (!btn || btn.disabled) return;
    const {rvAction:action,value:v}=btn.dataset;
    if (action==='refresh') {update();return;}
    if (action==='period') {
      if (state.period!==v) {state.period=v;state.page=state.selected=0;update();}
      return;
    }
    if (action==='row') state.selected=Number(v);
    else if (action==='coverage') state.coverage=!state.coverage;
    else if (action==='prev' || action==='next') {
      state.page=Math.max(0, state.page+(action==='prev'?-1:1));
      state.selected=state.page*size;
    } else {
      state.page=state.selected=0;
      if (action==='filter') state.filter=state.filter===v?'':v;
      if (action==='mode') state.mode=v;
      if (action==='clear') Object.assign(state,defaults());
      if (action==='client') Object.assign(state,defaults(),{device:'book',agent:v,mode:'paths'});
    }
    syncFocus(draw);
    if (['row','client','prev','next'].includes(action)) {
      const target=find('detail');
      if (target.getBoundingClientRect().top<0 || action==='client') target.scrollIntoView({block:'start'});
    }
  }
  function unmount() {
    window.clearInterval(timer);
    ctl?.abort();
    request?.abort();
    request=ctl=root=null;
    busy=false;
  }
  function mount(options={}) {
    const node=document.getElementById(rootId);
    if (!node || node===root) return;
    unmount();
    root=node;
    ctl=new AbortController();
    const {signal}=ctl;
    api=options.apiGet || (async(url,signal)=>{
      const res=await fetch(url,{cache:'no-store',signal});
      if(!res.ok) throw new Error('offline');
      return res.json();
    });
    root.addEventListener('click', act, {signal});
    root.addEventListener('input', e=>{
      const key=e.target.dataset.rvInput;
      if (!['device','agent','query','scope'].includes(key)) return;
      state[key]=e.target.value;
      state.page=state.selected=0;
      if (key==='device') state.agent='';
      draw();
    },{signal});
    document.addEventListener('visibilitychange',()=>{ if(!document.hidden) update(true); },{signal});
    draw();
    update();
    timer=window.setInterval(()=>{if (!node.isConnected) unmount(); else update(true);},15000);
  }
  window.FleetRouteVerification=Object.freeze({render,mount,unmount});
})();
