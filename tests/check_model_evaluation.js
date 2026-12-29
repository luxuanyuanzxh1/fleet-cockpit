async (page) => {
  const url='http://127.0.0.1:20002/?tab=gw-benchmarks';
  const errors=[];
  page.on('pageerror', e => errors.push(e.message));
  const [response]=await Promise.all([page.waitForResponse(r => r.url().endsWith('/api/model-benchmarks')),page.goto(url,{waitUntil:'domcontentloaded'})]);
  const data=await response.json();
  const ev=data.evaluation, roster=data.models.filter(m=>m.scopes.includes('configured')).map(m=>m.id).sort();
  const assert=(condition,message)=>{if(!condition)throw Error(message);};
  const checkRows=async()=>{
    const ids=await page.locator('[data-ev-row]').evaluateAll(els=>els.map(el=>el.dataset.evRow));
    assert(JSON.stringify([...ids].sort())===JSON.stringify(roster),'实际列表缺少接入型号');
  };
  async function checkPublic(page, data, roster, assert) {
    const pub = data.public;
    const find = id => pub.profiles.find(p => p.id === id);
    const ids = async () => page.locator('[data-pub-row]').evaluateAll(els=>els.map(el=>el.dataset.pubRow).sort());
    await page.locator('.ev-public .ev-point').first().waitFor();
    assert(await page.locator('[data-benchmark-view="public"]').getAttribute('aria-pressed')==='true','首屏没有打开公开视图');
    assert(JSON.stringify(await ids())===JSON.stringify(roster),'公开成绩表遗漏接入型号');
    assert(await page.locator('[data-benchmark-filter="scope"]').inputValue()==='configured','默认范围并非已接入');
    await page.locator('[data-pub-open]').click();
    await page.locator('[data-pub-pick="all"]').click();
    await page.locator('[data-pub-close]').click();
    let marks;
    for(const width of [1440,390]){
      await page.setViewportSize({width,height:900});
      for(const theme of ['light','dark']){
        await page.evaluate(t=>document.documentElement.setAttribute('data-theme',t),theme);
        await page.waitForFunction(()=>Math.abs(document.querySelector('.ev-plot').clientWidth-document.querySelector('.ev-plot svg').viewBox.baseVal.width)<1);
        const plotted=await page.locator('.ev-plot').evaluate(plot=>{
          const xs=Object.fromEntries([...plot.querySelectorAll('[data-axis-group]')].map(g=>[g.dataset.axisGroup,+g.querySelector('line').getAttribute('x1')]));
          const ys=Object.fromEntries([...plot.querySelectorAll('.ev-grid')].map(g=>[g.querySelector('text').textContent,+g.querySelector('line').getAttribute('y1')]));
          return {xs,ys,lines:[...plot.querySelectorAll('[data-series-model]')].map(g=>({id:g.dataset.seriesModel,
            path:g.querySelector('.ev-line').getAttribute('d'),marks:[...g.querySelectorAll('.ev-point')].map(d=>[d.dataset.dim,+d.dataset.score,+d.dataset.px,+d.dataset.py])}))};
        });
        assert(plotted.lines.length===roster.length,'图例全选遗漏型号');
        marks=0;
        for(const line of plotted.lines){
          const p=find(line.id);
          let segments=0,connected=false;
          for(const k of Object.keys(plotted.xs)){
            const score=p?.scores[k];
            if(!Number.isFinite(score)){connected=false;continue;}
            if(!connected)segments++;
            connected=true;
            const dot=line.marks.find(([dim])=>dim===k);
            assert(dot && dot[1]===score && Math.abs(dot[2]-plotted.xs[k])<0.01 &&
              Math.abs(dot[3]-(plotted.ys[0]+(plotted.ys[100]-plotted.ys[0])*score/100))<0.01,'公开坐标与原始分数不符');
            marks++;
          }
          assert((line.path.match(/M/g)||[]).length===segments,'公开曲线跨过缺失值');
          assert(line.marks.every(([k])=>Number.isFinite(p?.scores[k])),'缺失分数被绘成零分');
        }
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'公开图表页面横向溢出');
      }
    }
    await page.locator('[data-pub-effort]').selectOption('high');
    assert(JSON.stringify(await ids())===JSON.stringify(roster),'指定强度后缺少无成绩型号');
    assert((await page.locator('[data-series-model]').evaluateAll(els=>els.map(el=>el.dataset.seriesModel))).every(id=>find(id)?.effort==='high'),'不同推理强度混入固定强度图');
    await page.locator('[data-pub-rank]').selectOption('gdpval-aa-normalized');
    let seen = 0;
    for(const asc of [false,true]){
      if(asc)await page.locator('[data-pub-sort="gdpval-aa-normalized"]').click();
      const cells=await page.locator('[data-pub-cell="gdpval-aa-normalized"]').allTextContents();
      const v=cells.filter(x=>x!=='—').map(x=>Number(x.replaceAll(',','')));
      assert(v.length && v.every((n,i)=>i===0 || (asc?n>=v[i-1]:n<=v[i-1])) && cells.slice(v.length).every(x=>x==='—'),'Elo 排序错误');
      seen=v.length;
    }
    await page.locator('[data-pub-effort]').selectOption('');
    await page.locator('[data-pub-open]').click();
    await page.locator('[data-pub-pick="clear"]').click();
    await page.getByRole('searchbox',{name:'搜索对比设置'}).fill('gpt-6.2-sol');
    const both=pub.profiles.filter(p=>p.model==='gpt-6.2-sol' && ['high','max'].includes(p.effort));
    for(const p of both) await page.locator(`[data-pub-profile="${p.id}"]`).check();
    await page.locator('[data-pub-close]').click();
    assert(both.length===2 && await page.locator('[data-series-model]').count()===2,'同一型号的两档强度无法叠加比较');
    const groups=page.locator('[data-pub-set]');
    for(const [label, axis] of [['金融与办公','atlas-finance-aa'],['前沿推理','frontierphysics']]){
      await groups.selectOption({label});
      assert(await page.locator(`[data-ev-axis="${axis}"]`).count() === 1, label+'评测轴缺失');
    }
    await groups.selectOption({label:'科学与数学'});
    await page.locator('[data-ev-axis="aime-2025"]').focus();
    assert(await page.locator('.pub-readout-label').textContent()==='竞赛数学','公开轴键盘读数失效');
    await page.locator('[data-pub-detail="gemini-3-flash"]').click();
    assert(await page.locator('.pub-extra').getByText(/SWE-bench Verified/).count()>0 && await page.locator('.pub-extra a').first().getAttribute('href')?.then(v=>v.startsWith('https://blog.google/')),'厂商原始证据缺失');
    await page.locator('[data-pub-detail="glm-5.3-flashx"]').click();
    assert((await page.locator('.pub-evidence').innerText()).includes('FlashX') && await page.locator('[data-pub-row="glm-5.3-flashx"] [data-pub-cell="intelligence-index"]').textContent()==='—','FlashX 错用其他型号分数');
    await page.locator('[data-benchmark-filter="scope"]').selectOption('mainstream');
    assert((await ids()).length>roster.length,'主流型号筛选未生效');
    await page.locator('[data-benchmark-filter="scope"]').selectOption('configured');
    await page.getByText('维护方榜单与厂商公布成绩',{exact:true}).click();
    await page.locator('[data-benchmark-filter="source"]').selectOption('www.tbench.ai');
    assert(await page.locator('[data-benchmark-filter="suite"]').isVisible(),'分榜筛选时折叠面板');
    const suite=await page.locator('[data-benchmark-filter="suite"] option:checked').textContent();
    assert(suite.includes('Terminal-Bench'),'维护方来源未生效');
    return {marks,eloRows:seen,metrics:pub.metrics.length};
  }
  const published=await checkPublic(page,data,roster,assert);
  await page.goto(url+'&view=local',{waitUntil:'domcontentloaded'});
  await page.locator('.ev-plot svg').waitFor();
  await checkRows();
  await page.getByRole('button',{name:'选择模型',exact:true}).click();
  assert(await page.locator('[data-ev-check]').count()===roster.length,'对比选择器缺少型号');
  await page.locator('[data-ev-set="clear"]').click();
  await page.locator('[data-ev-close]').click();
  assert(await page.locator('.ev-no-points').isVisible(),'清空后仍有曲线');
  await page.locator('[data-ev-open]').click();
  await page.locator('[data-ev-set="all"]').click();
  await page.locator('[data-ev-close]').click();
  const checkPoints=async()=>{
    const points=await page.locator('.ev-plot').evaluate(root=>{
      const svg=root.querySelector('svg'),h=svg.viewBox.baseVal.height;
      const lines=[...svg.querySelectorAll('.ev-grid')];
      const scale=t=>parseFloat(lines.find(g=>g.querySelector('text').textContent===String(t)).querySelector('line').getAttribute('y1'));
      const axes=[...svg.querySelectorAll('[data-axis-group]')];
      return {height:h,zero:scale(0),hundred:scale(100),axes:axes.map(a=>[a.dataset.axisGroup,+a.querySelector('line').getAttribute('x1')]),
        marks:[...svg.querySelectorAll('.ev-point')].map(p=>[p.closest('[data-series-model]').dataset.seriesModel,p.dataset.dim,+p.dataset.score,+p.dataset.px,+p.dataset.py])};
    });
    assert(points.axes.length===ev.dimensions.length,'坐标轴维度数不符');
    const xs=Object.fromEntries(points.axes);
    const expected=new Map();
    for(const r of ev.results)for(const [k,v] of Object.entries(r.scores || {}))if(Number.isFinite(v.score))expected.set(r.model+'/'+k,v.score);
    assert(points.marks.length===expected.size,'得分点遗漏或把缺值画成了零');
    for(const [model,k,v,x,y] of points.marks){
      assert(expected.get(model+'/'+k)===v && Math.abs(x-xs[k])<0.01 && Math.abs(y-(points.zero+(points.hundred-points.zero)*v/100))<0.01,'折线坐标与实测数据不符');
    }
    return expected.size;
  };
  let n;
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:900});
    for(const theme of ['light','dark']){
      await page.evaluate(t=>document.documentElement.setAttribute('data-theme',t),theme);
      await page.waitForFunction(()=>Math.abs(document.querySelector('.ev-plot').clientWidth-document.querySelector('.ev-plot svg').viewBox.baseVal.width)<1);
      n=await checkPoints();
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'页面横向溢出');
    }
  }
  await page.locator('[data-ev-axis="math"]').focus();
  assert(await page.locator('.ev-readout-label').textContent()==='数学推理','键盘读数失效');
  await page.locator('[data-ev-sort="code"]').click();
  for(const ascending of [false,true]){
    if(ascending)await page.locator('[data-ev-sort="code"]').click();
    const values=await page.locator('[data-ev-cell="code"]').allTextContents();
    const scored=values.filter(v=>v!=='—').map(Number);
    const ordered=[...scored].sort((a,b)=>ascending?a-b:b-a);
    assert(JSON.stringify(scored)===JSON.stringify(ordered) && values.slice(scored.length).every(v=>v==='—'),'维度排序或缺失值位置有误');
  }
  await page.locator('[data-ev-details]').first().click();
  assert(await page.locator('.ev-details').isVisible(),'调用回执未展开');
  await page.locator('[data-benchmark-view="routing"]').click();
  await page.getByText('今日错误趋势',{exact:true}).waitFor();
  await page.locator('[data-benchmark-view="local"]').click();
  await checkRows();
  assert(!errors.length,'浏览器脚本异常：'+errors.join(' / '));
  return {published,models:roster.length,points:n,dimensions:ev.dimensions.length,themes:2,widths:[1440,390]};
}
