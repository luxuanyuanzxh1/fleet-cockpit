/* Read-only projections of the atomic benchmark edition. Values do not drive routing. */
(function benchmarkBoard() {
  'use strict';
  const view = {
    metric:'intelligence-index', effort:'', scope:'listed', search:'', expanded:false, order:'score',
    tab:'products', weight:null, suite:'verified', pair:'10', cases:'', first:'', second:'', terminal:'',
  };
  const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits:2 });
  const fmt = n => Number.isFinite(n) ? number.format(n) : '—';
  const esc = x => String(x ?? '').replace(/[<>&"']/g, ch=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;',"'":'&#39;'})[ch]);
  const pct = value => Math.max(0,Math.min(100,value || 0));
  const option = (value, text, chosen) => `<option value="${esc(value)}"${value === chosen ? ' selected':''}>${esc(text)}</option>`;
  function source(url, label) {
    if (!/^https:\/\/(?:artificialanalysis\.ai|aiagentclash\.com|www\.swebench\.com|www\.tbench\.ai)\//.test(url)) return esc(label);
    return `<a class="bb-source" rel="noopener noreferrer" target="_blank" href="${esc(url)}">${esc(label)} <span aria-hidden="true">↗</span></a>`;
  }
  const meter = value=>`<div class="bb-track" aria-hidden="true"><i style="width:${pct(value)}%"></i></div>`;
  const unit = key=>key==='%'?'%':key==='Elo'?' Elo':' 分';
  const byName = (a,b) => a.label.localeCompare(b.label,'en');
  const distinct = (rows, id) => [...new Map(rows.map(row=>[row[id],row])).values()];
  function modelBoard(root, data, iconFor) {
    const pub=data?.public;
    if (!root || !pub?.index_version || !pub.profiles?.length) return;
    const metrics = pub.metrics;
    const active = pub.profiles.filter(r=>r.listed && !r.deprecated);
    const configured = new Set((data.models||[]).filter(m=>m.scopes?.includes('configured')).map(m=>m.id));
    const settings = [...new Set(pub.profiles.map(r=>r.effort))];
    if (!metrics.some(x=>x.id===view.metric)) view.metric = 'intelligence-index';
    if (!settings.includes(view.effort)) view.effort='';
    const order=['persistent','max','xhigh','high','medium','low','minimal','reasoning','non-reasoning','unspecified'];
    const efforts = [...order.filter(k=>settings.includes(k)),...settings.filter(k=>!order.includes(k))];
    const level=e=>({unspecified:'档位未披露',reasoning:'推理开启','non-reasoning':'非推理'})[e]||e;
    const names = {'intelligence-index':'综合智能指数','atlas-finance-aa':'金融 · ATLAS','frontiercode-2-0':'编程 · FrontierCode 2.0',
      'terminalbench-4-1':'终端 · TB 4.1','aa-inboxbench':'邮件 · InboxBench','aa-calendarbench':'日历 · CalendarBench',
      'automationbench-aa':'自动化 · AutomationBench','frontierphysics':'物理 · FrontierPhysics'};
    const metricName=m=>names[m.id]||m.name;
    const quick=['intelligence-index','atlas-finance-aa','frontiercode-2-0','terminalbench-4-1','aa-inboxbench','aa-calendarbench'];
    const archive=pub.profiles.filter(r=>!r.listed || r.deprecated);
    const tally = active.reduce((sum,r)=>sum+Object.keys(r.scores).length,0);
    const all = pub.profiles.reduce((sum,r)=>sum+Object.keys(r.scores).length,0);
    const version = String(pub.index_version).replace('Artificial Analysis Intelligence Index ','');
    const categoryCount = distinct(active,'release').length;
    const pending=pub.pending || [];
    root.innerHTML = `<section class="bb-board" aria-label="公开模型榜">
      <header class="bb-head"><div><div class="bb-kicker">${source(pub.source,'Artificial Analysis')} <span>采集于 ${esc(pub.observed_at)}</span></div>
      <h2>模型能力榜 <span>${esc(version)}</span></h2></div>
      <div class="bb-facts"><span><b>${fmt(pub.release_count)}</b>版本</span><span><b>${fmt(metrics.length)}</b>指标</span>
        <span title="在榜 ${fmt(tally)} 项，历史 ${fmt(all-tally)} 项"><b>${fmt(all)}</b>成绩含历史</span></div></header>
      <div class="bb-strip" aria-label="常用指标">${quick.filter(k=>metrics.some(x=>x.id===k)).map(k=>`<button data-bb-quick="${k}">${esc(names[k].split(' · ')[0])}</button>`).join('')}
      <label class="bb-indicator"><select data-bb-metric aria-label="所有评测指标">${metrics.map(m=>option(m.id,metricName(m),view.metric)).join('')}</select></label></div>
      <div class="bb-control">
        <label>范围<select data-bb-scope>${[['listed','当前在榜'],['configured','已配置且在榜'],['archive','历史版本']].map(([k,v])=>option(k,v,view.scope)).join('')}</select></label>
        <label>推理<select data-bb-effort>${option('','每版最佳档',view.effort)}${efforts.map(e=>option(e,level(e),view.effort)).join('')}</select></label>
        <label>排序<select data-bb-order>${option('score','成绩优先',view.order)}${option('date','最新发布',view.order)}</select></label>
        <input class="bb-search" type="search" aria-label="搜索榜单" data-bb-search placeholder="搜索模型或档位" value="${esc(view.search)}">
      </div>
      <div data-bb-models></div>
      <details class="bb-notes"><summary>数据口径 · ${fmt(pending.length)} 个档位待公布</summary>
        <p>当前收录 ${fmt(pub.release_count)} 个版本，其中 ${fmt(categoryCount)} 个版本有分数，共 ${fmt(active.length)} 个有效档位。历史成绩单独列出。每个版本按所选指标取最优档，保留原站对回退和推理方式的说明。条长为本组最高分的占比，百分制按 100% 展示。名次按原始分数计算。</p>
        ${pending.length?`<p>等待原站发布分数　${pending.map(r=>esc(r.label)).join('　·　')}</p>`:''}
        <p>公开分数与本机模型能否调用分别统计。${source(pub.method,'指标定义')}</p></details></section>`;
    const field=key=>root.querySelector('[data-bb-'+key+']');
    function draw() {
      const m=metrics.find(i=>i.id===view.metric);
      const score=r=>r.scores[m.id];
      const query=view.search.trim().toLowerCase();
      const pool = (view.scope==='archive'?archive:active).filter(p=>
        (!view.effort || p.effort===view.effort) && (view.scope!=='configured' || configured.has(p.model)));
      const inScope=pool.filter(p=>!query || [p.name,p.model,p.label,p.release,p.setting].some(s=>s?.toLowerCase().includes(query)));
      const best = new Map();
      for(const r of inScope){
        if(!Number.isFinite(score(r))) continue;
        const prev=best.get(r.release);
        if(!prev || score(prev)<score(r) || (score(r)===score(prev) && byName(r,prev)<0)) best.set(r.release,r);
      }
      const rows=[...best.values()].sort((a,b)=>score(b)-score(a)||byName(a,b));
      const ranks=new Map();
      rows.forEach((r,i)=>{ if(!ranks.has(score(r))) ranks.set(score(r),i+1); });
      const peak=m.unit==='%'?100:Math.max(1,...rows.map(score));
      const floor=Math.min(0,...rows.map(score));
      if(view.order==='date') rows.sort((a,b)=>String(b.released_at||'').localeCompare(a.released_at||''));
      root.querySelectorAll('[data-bb-quick]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.bbQuick===view.metric)));
      const limit=8;
      const show=view.expanded?rows:rows.slice(0,limit);
      field('models').innerHTML=`<div class="bb-desc"><div>${source(m.url,m.name)} <span>· ${fmt(rows.length)} 个版本有分</span></div>
        <span>${view.scope==='archive'?'历史设置':view.order==='date'?'按发布日期':'按原始成绩'} · ${esc(unit(m.unit).trim())}</span></div>
        <div class="bb-list">${show.map(r=>{
          const logo=iconFor?.(r.name);
          const rank=ranks.get(score(r));
          const mark = r.setting && r.setting!=='档位未披露' ? r.setting : '档位未披露';
          return `<div class="bb-row bb-model" data-bb-model="${esc(r.id)}" data-release="${esc(r.release)}" data-score="${score(r)}">
            <div class="bb-rank">${rank}</div>
            <div class="bb-label">${logo?`<img src="${esc(logo)}" alt="" width="22" height="22">`:`<i aria-hidden="true">${esc(r.name?.slice(0,1))}</i>`}
              <div><strong>${source('https://artificialanalysis.ai/models/'+encodeURIComponent(r.release),r.name)}</strong>
              <small>${esc(mark)}${configured.has(r.model)?' · 已配置':''}</small></div></div>
            <div class="bb-bar" title="${esc(r.label)} · ${score(r)}${unit(m.unit)}">${meter(100*(score(r)-floor)/(peak-floor))}</div>
            <strong class="bb-score" title="${score(r)}${unit(m.unit)}">${fmt(score(r))}${m.unit==='%'?'%':''}</strong>
            <time title="模型发布日期">${esc(r.released_at||'—')}</time></div>`;
        }).join('') || '<p class="bb-empty">没有匹配的公开成绩，可换一个档位或指标。</p>'}</div>
        ${rows.length>limit?`<button class="bb-more" data-bb-more aria-expanded="${view.expanded}">${view.expanded?'收起榜单':'查看全部 '+rows.length+' 个版本'}</button>`:''}`;
      const more=field('more');
      if(more) more.onclick=()=>{
        const collapse=view.expanded;
        view.expanded=!collapse;draw();
        if(collapse) root.querySelector('.bb-strip').scrollIntoView({block:'nearest'});
        field('more')?.focus({preventScroll:true});
      };
    }
    for(const key of ['metric','effort','scope','order','search']){
      field(key).addEventListener(key==='search'?'input':'change', event=>{
        view[key]=event.target.value; view.expanded=false; draw();
      });
    }
    root.querySelectorAll('[data-bb-quick]').forEach(button=>button.onclick=()=>{
      field('metric').value=view.metric=button.dataset.bbQuick;
      view.expanded=false;draw();
    });
    draw();
  }

  function productBoard(root,data) {
    if(view.weight==null) view.weight=data.default_weight;
    const titles=['编程','办公','研究','自动化','商业','额度'];
    root.innerHTML=`<div class="bb-desc"><div>${source(data.sources.products,'AgentClash')} · ${esc(data.edition)} 版</div>
      <span>${data.products.length} 款产品 · 每款 30 项</span></div>
      <section class="bb-mixer"><div class="bb-range">
      <label for="bb-weight">能力 <b data-bb-cap></b></label>
      <input id="bb-weight" data-bb-weight type="range" min="0" max="100" step="1" value="${view.weight}" aria-label="额度权重">
      <label for="bb-weight">额度 <b data-bb-allow></b></label></div>
      <button class="bb-reset" data-bb-reset>恢复原榜</button></section>
      <div class="bb-info" data-bb-info></div>
      <div class="bb-list" data-bb-products></div>
      <details class="bb-notes"><summary>评分口径与六项明细</summary>
        <p>能力分由五个类别的 25 项检查相加。额度取原站对产品可用额度的 5 项检查，与你的账户余量及实际调用次数无关。按这两项各自的完成比例加权，本组最高分定为 100，保留一位小数，并列同名次。</p>
        <div class="bb-facets">${data.products.map(p=>`<div><strong>${esc(p.name)}</strong>${titles.map((t,i)=>`<span>${t} ${p.facets[i]}/5</span>`).join('')}</div>`).join('')}</div>
      </details>`;
    const field=key=>root.querySelector('[data-bb-'+key+']');
    const draw=()=>{
      const w=view.weight;
      field('cap').textContent=(100-w)+'%';
      field('allow').textContent=w+'%';
      field('weight').setAttribute('aria-valuetext','能力 '+(100-w)+'%，额度 '+w+'%');
      field('info').textContent=(w===data.default_weight?'原站权重':'自选权重 · 本地重算')+'　能力按 25 项计，额度按 5 项计。最高分归一为 100。';
      const products=data.products.map(p=>({...p,value:(100-w)*p.capabilities+w*5*p.allowance}));
      const peak=Math.max(...products.map(p=>p.value));
      for(const p of products) p.points=peak>0?Math.round(p.value*1000/peak)/10:0;
      products.sort((a,b)=>b.points-a.points);
      let rank=0;
      field('products').innerHTML=products.map((p,i)=>{
        if(!i || products[i-1].points!==p.points) rank=i+1;
        const cap=pct(100*(100-w)*p.capabilities/peak);
        const allowance=pct(500*w*p.allowance/peak);
        return `<div class="bb-row bb-product" data-bb-agent="${esc(p.name)}" data-rank="${rank}" data-score="${p.points}">
          <div class="bb-rank">${rank}</div>
          <strong class="bb-name">${source(p.profile,p.name)}</strong>
          <div class="bb-bar"><div class="bb-track" aria-hidden="true"><i style="width:${cap}%"></i><i style="width:${allowance}%"></i></div></div>
          <strong class="bb-score">${p.points.toFixed(1)}</strong>
          <div class="bb-legend"><span>能力 ${p.capabilities}/25</span><span>额度 ${p.allowance}/5</span></div></div>`;
      }).join('');
    };
    field('weight').oninput=e=>{view.weight=Number(e.target.value);draw();};
    field('reset').onclick=()=>{field('weight').value=view.weight=data.default_weight;draw();};
    draw();
  }

  function sweBoard(root,data) {
    const suite=data.suites[view.suite];
    const run=id=>suite.runs.find(r=>r.id===id);
    const left=run(view.first)||suite.runs[0];
    const right=run(view.second)&&view.second!==left.id?run(view.second):suite.runs.find(r=>r.id!==left.id);
    view.first=left.id;view.second=right.id;
    const picker = (key, row, side)=>`<div class="bb-choice"><label>方案 ${side}<select aria-label="选择方案 ${side}" data-bb-${key}>
      ${suite.runs.map(item=>option(item.id,item.name+' · '+item.date,row.id)).join('')}</select></label>
      <div><strong>${fmt(row.score)}%</strong><span>${row.results.split('1').length-1} / ${suite.cases.length} 题通过</span></div>
      <small>${esc(row.date)} · ${esc(row.version||'未标明版本')} · ${row.checked?'原站标记已核验':'原站未标记核验'}</small></div>`;
    const items=suite.cases.map((id,i)=>({id, key:left.results[i]+right.results[i]}));
    const groups=[['10','仅 A 通过'],['11','共同通过'],['01','仅 B 通过'],['00','均未通过']].map(([key,name])=>({key,name,count:items.filter(item=>item.key===key).length}));
    root.innerHTML=`<div class="bb-desc"><div>${source(data.sources.swe,'SWE-bench')} · 原站取数 ${esc(data.swe_date)}</div>
      <select aria-label="SWE-bench 题集" data-bb-suite>${Object.entries(data.suites).map(([k,v])=>option(k,(k==='verified'?'Verified':'Multilingual')+' · '+v.cases.length+' 题',view.suite)).join('')}</select></div>
      <div class="bb-pair">${picker('first',left,'A')}${picker('second',right,'B')}</div>
      <div class="bb-info">同一组 ${items.length} 题，${suite.runs.length} 次公开提交可选。按题目编号逐项比较。${left.version===right.version?'':'两次运行的版本不同。'}</div>
      <div class="bb-stack" aria-hidden="true">${groups.map(g=>`<i class="bb-seg-${g.key}" style="width:${pct(g.count*100/items.length)}%"></i>`).join('')}</div>
      <div class="bb-categories">${groups.map(g=>`<button data-bb-pair="${g.key}" data-count="${g.count}"><i class="bb-seg-${g.key}"></i>${g.name}<b>${g.count}</b></button>`).join('')}</div>
      <div class="bb-control"><strong data-bb-caption></strong><input type="search" data-bb-query aria-label="搜索题号" class="bb-search" placeholder="搜索题号" value="${esc(view.cases)}"></div>
      <div class="bb-cases" tabindex="0" aria-label="逐题通过情况" data-bb-cases></div>
      <p class="bb-info">仅对照原站有完整逐题结果的运行。原站排除 ${fmt(data.omitted_count)} 组记录。${source(data.sources.swe_origin,'原始评测')}</p>`;
    const field=key=>root.querySelector('[data-bb-'+key+']');
    const drawCases=()=>{
      const selected=items.filter(row=>row.key===view.pair && row.id.toLowerCase().includes(view.cases.trim().toLowerCase()));
      field('caption').textContent=groups.find(g=>g.key===view.pair).name+' · '+selected.length+' 题';
      root.querySelectorAll('[data-bb-pair]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.bbPair===view.pair)));
      field('cases').innerHTML=selected.map(r=>`<div data-bb-case><code>${esc(r.id)}</code>${['A','B'].map((k,i)=>`<span class="${r.key[i]==='1'?'bb-pass':''}">${k} ${r.key[i]==='1'?'通过':'未过'}</span>`).join('')}</div>`).join('')||'<p class="bb-empty">没有符合条件的题目</p>';
      field('cases').scrollTop=0;
    };
    for(const name of ['suite','first','second']) field(name).onchange=event=>{
      const prev=view[name];
      view[name]=event.target.value;view.cases='';
      if(name==='suite'){ view.first=view.second=''; }
      else if(view.first===view.second) view[name==='first'?'second':'first']=prev;
      sweBoard(root,data);
      field(name).focus({preventScroll:true});
    };
    root.querySelectorAll('[data-bb-pair]').forEach(b=>b.onclick=()=>{view.pair=b.dataset.bbPair;drawCases();});
    field('query').oninput=event=>{view.cases=event.target.value;drawCases();};
    drawCases();
  }

  function terminalBoard(root,data) {
    root.innerHTML=`<div class="bb-desc"><div>${source(data.sources.terminal,'Terminal-Bench 4.1')} · 原站取数 ${esc(data.terminal_date)}</div>
      <input type="search" data-bb-terminal-search aria-label="搜索终端测评" class="bb-search" placeholder="搜索工具或模型" value="${esc(view.terminal)}"></div>
      <p class="bb-info">${data.terminal.length} 组公开运行 · 每组 ${data.terminal_trials} 次试验 · 成功率与误差沿用榜单标注，费用为整组美元成本。${source(data.sources.terminal_origin,'原始评测')}</p>
      <div class="bb-list" data-bb-terminal></div>`;
    const draw=()=>{
      const q=view.terminal.trim().toLowerCase();
      const rows=data.terminal.filter(r=>[r.model,r.agent,r.effort].join(' ').toLowerCase().includes(q));
      root.querySelector('[data-bb-terminal]').innerHTML=rows.map(r=>`<div class="bb-row bb-terminal" data-bb-run="${esc(r.id)}" data-score="${r.accuracy}">
        <div class="bb-rank">${fmt(r.rank)}</div><div class="bb-name"><strong>${esc(r.model)}</strong>
          <small>${esc([r.agent,r.effort,r.isRouter?'动态路由':''].filter(Boolean).join(' · '))}</small></div>
        <div class="bb-bar" title="通过 ${r.successes} / ${data.terminal_trials}">${meter(r.accuracy)}</div>
        <strong class="bb-score">${fmt(r.accuracy)}%<small>${Number.isFinite(r.ci)?'± '+fmt(r.ci)+'%':'未披露误差'}</small></strong>
        <div class="bb-cost">${Number.isFinite(r.cost)?'$'+fmt(r.cost):'—'}<small>${esc(r.date)}</small></div></div>`).join('')||'<p class="bb-empty">无匹配记录</p>';
    };
    root.querySelector('[data-bb-terminal-search]').oninput=e=>{view.terminal=e.target.value;draw();};
    draw();
  }

  function agentsBoard(root,data) {
    const a=data?.agents;
    if(!root) return;
    if(!a?.products?.length || !a.suites || !a.terminal?.length){
      root.innerHTML='<section class="ev-card">尚无可核验的 AgentClash 数据</section>';return;
    }
    root.innerHTML=`<section class="bb-board" aria-label="智能体对比">
      <header class="bb-head"><div><div class="bb-kicker">AgentClash <span>采集于 ${esc(a.observed_at)}</span></div><h2>Agent 对比</h2></div>
      <div class="bb-strip">${[['products','能力与额度'],['swe','同题对比'],['terminal','终端任务']].map(([key,name])=>`<button data-bb-tab="${key}">${name}</button>`).join('')}</div></header>
      <div data-bb-pane></div></section>`;
    function draw() {
      root.querySelectorAll('[data-bb-tab]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.bbTab===view.tab)));
      ({products:productBoard,swe:sweBoard,terminal:terminalBoard})[view.tab](root.querySelector('[data-bb-pane]'),a);
    }
    root.querySelectorAll('[data-bb-tab]').forEach(b=>b.onclick=()=>{view.tab=b.dataset.bbTab;draw();});
    draw();
  }
  window.FleetBenchBoard={modelBoard,agentsBoard};
})();
