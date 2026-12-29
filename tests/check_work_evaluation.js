/* Browser contract test. Run with Node, Playwright and Chrome. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

const frontend = path.resolve(__dirname,'../frontend');
const origin = 'http://cockpit.test';
const workURL = origin + '/?tab=gw-benchmarks&view=work';
const dimensions = [
  ['quant','A股量化研究','量化'], ['coding','软件开发','开发'], ['ops','双Mac运维','运维'],
  ['automation','Agent/办公自动化','自动化'], ['knowledge','知识库文档','文档'], ['ppt','PPT答辩','PPT'],
  ['video','课程/太极视频理解','视频'],
].map(([id,label,short]) => ({id,label,short,note:label+'的测试口径',components:[]}));
dimensions[0].components = [
  {metric:'stock',label:'研究证据',weight:65,unit:'Elo',source:'https://bench.example/stock'},
  {metric:'missing',label:'待覆盖证据',weight:35,unit:'%',source:'https://bench.example/missing'},
];
dimensions[5].components = [{metric:'pptarena-full',label:'PPTArena Full',weight:100,unit:'%',source:'https://ppt-arena.onrender.com/evaluation'}];
dimensions[6].components = [{metric:'starzero-video',label:'StarZero 视频理解',weight:100,unit:'points',source:'https://starzero.ai/video-understanding-leaderboard/'}];
const profile = (model,label,effort,is_reference,values) => ({
  model,label,effort,is_reference,version_status:'as_published',
  scores:Object.fromEntries(values.map((score,i) => {
    const direct = i >= 5;
    const coverage = score === null ? 0 : direct ? 100 : 65;
    return [dimensions[i].id,{score,coverage,raw_coverage:coverage,components:[],
      score_kind:score === null ? null : direct ? 'published' : 'percentile'}];
  })),
});
const rows = [
  profile('gpt-6.2-sol','Sol · Max','max',false,[99,93,97,81,92,94,86]),
  profile('gpt-6.2-sol','Sol · Standard','high',true,[72,null,54,100,68,null,41]),
  profile('gpt-6.2-sol','Sol · Standard','high',false,[80,77,56,69,70,58,45]),
  profile('gemini-4-neon','Neon','max',true,[83,64,71,52,85,78,80]),
  profile('zero','Zero','high',true,[0,null,30,null,10,99,25]),
  profile('no-reference','Unpinned','max',false,[100]),
  profile('main-only','Mainstream Only','medium',true,[61,73,44,91,52,39,81]),
];
rows[1].scores.quant.components.push({...dimensions[0].components[0],raw:0,percentile:72,setting:'High standard',harness:'Codex',
  benchmark_version:'Research v1.2',published_label:'Sol High public record',source_detail:'https://bench.example/models/sol'});
rows[2].scores.quant.components.push({...dimensions[0].components[0],raw:1240,percentile:80,setting:'High alternate',harness:'Other harness'});
Object.assign(rows[1].scores.coding,{coverage:35,raw_coverage:70});
rows[1].scores.video.components.push({...dimensions[6].components[0],raw:41,percentile:52,ci_level:95,ci_half_width:2.1,runs:5,
  released_at:'2026-09-01',observed_at:'2026-11-25',model_version:'Sol 6.2',benchmark_version:'Video Understanding Leaderboard',
  harness:'StarZero proprietary video evaluation',judge:null,version_status:'as_published'});
const pptEvidence = {...dimensions[5].components[0],judge:'GPT-6.2 Sol',benchmark_version:'Full Set · 100 decks',harness:'Antigravity',
  observed_at:'2026-11-25',version_status:'as_published'};
rows[3].scores.ppt.components.push({...pptEvidence,raw:78,percentile:80,in_reference:true,model_version:'Gemini 4 Neon'});
rows[4].scores.ppt.components.push({...pptEvidence,raw:99,percentile:null,in_reference:false});
const pending = {...profile('gemini-4-neon','Neon · Unverified','low',false,[null,null,null,null,null,90,null]),version_status:'undisclosed'};
pending.scores.ppt.components.push({...pptEvidence,raw:90,percentile:null,version_status:'undisclosed'});
const differentJudge = profile('gemini-4-neon','Neon · Other judge','low',false,[null,null,null,null,null,100,null]);
differentJudge.scores.ppt.components.push({...pptEvidence,raw:100,percentile:null,judge:'Kimi K2.6'});
const system = {...profile('gemini-4-neon','Neon · System Only','low',false,[null,null,null,null,null,95,null]),version_status:'system_only'};
system.scores.ppt.components.push({...pptEvidence,raw:95,percentile:null,version_status:'system_only'});
rows.push(pending,differentJudge,system);
const model = (id,scopes,aliases = [id]) => ({id,scopes,aliases,clients:[],scores:0});
const models = [
  model('gpt-6.2-sol',['configured','mainstream'],['gpt-6.2-sol','nickname-sol']),
  model('gemini-4-neon',['configured','mainstream']), model('zero',['configured']),
  model('gemini-4-neon-uncovered',['configured']), model('no-reference',['configured']),
  model('main-only',['mainstream']), model('main-missing',['mainstream']),
];
const work = {dimensions,rows,methodology:'按测试权重汇总覆盖证据。',as_of:'2026-11-25'};
const localDims = [{id:'code',label:'代码',short:'代码',count:1}];
const data = {
  ok:true, date:'2026-11-25',updated_at:'2026-11-25T22:00:00+08:00',models,cohorts:[],
  public:require('../config/public-benchmark-profiles.json'),
  evaluation:{dimensions:localDims,results:[{model:'gpt-6.2-sol',label:'Sol',status:'scored',overall:100,
    scores:{code:{score:100,correct:1,count:1}}}],total:1,attempted:1,scored:1,questions:1},
  usage:{available:false,requests:0,errors:0,statuses:[]},
  failover:{client:{model:'gpt-6.2-sol'},mappings:[],receipts:[]},
};

async function run() {
  const browser = await chromium.launch({channel:process.env.PLAYWRIGHT_CHANNEL || 'chrome'});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:960}});
    const errors = [];
    page.on('pageerror',error => errors.push(error.message));
    let snapshot = {...data};
    await page.route(origin + '/**',async route => {
      const name = new URL(route.request().url()).pathname;
      if (name === '/api/actions/refresh' && route.request().method() === 'POST') return route.fulfill({json:{ok:true}});
      if (name === '/api/model-benchmarks') return route.fulfill({json:snapshot});
      if (name === '/api/stream') return route.fulfill({status:200,contentType:'text/event-stream',body:''});
      if (name.startsWith('/api/')) return route.fulfill({json:{}});
      const file = path.join(frontend,name === '/' ? 'index.html' : name);
      if (!fs.existsSync(file)) return route.fulfill({status:404});
      await route.fulfill({path:file});
    });
    const get = selector => page.locator(selector);
    const table = get('.work-table');
    const plot = get('.work-plot');
    const row = id => table.locator('[data-work-row="'+id+'"]');
    const pick = mode => get('[data-work-pick="'+mode+'"]').click();
    const open = () => get('[data-work-open]').click();
    const done = () => get('[data-work-close]').click();
    const ranking = dim => table.locator('[data-work-cell="'+dim+'"]').allTextContents();
    const effort = get('[data-work-effort]');
    const selectRank = get('[data-work-rank]');
    const scoresFor = async (id,dim) => row(id).locator('[data-work-cell="'+dim+'"]').allTextContents();

    await page.goto(workURL);
    await get('.work-hero').waitFor();
    assert.equal(await get('[data-benchmark-view="work"]').getAttribute('aria-pressed'),'true');
    assert.equal(await get('.work-hero time').count(),0);
    assert.match(await get('.work-hero .ev-facts').innerText(),/评分快照待提供/);
    assert.equal(await plot.locator('.ev-point').count(),0);
    assert.equal(await table.locator('[data-work-row]').count(),5);
    snapshot = {...data,work};
    await get('#btn-refresh').click();
    await plot.locator('.ev-point').first().waitFor();
    assert.equal(await get('.work-hero .ev-chart-unit').innerText(),'纵轴 0–100 分 · 百分位加权 / 榜单公开原分');
    await get('.work-matrix .ev-method summary').click();
    const methodology = await get('.work-matrix .ev-method').innerText();
    assert.match(methodology,/知识库文档使用百分位加权分（0–100）/);
    assert.match(methodology,/课程\/太极视频理解使用榜单公开原分（0–100）/);
    assert.match(methodology,/评委口径不同的直评记录单列原分/);
    await get('.work-matrix .ev-method summary').click();
    assert.equal(await effort.inputValue(),'');
    assert.equal(await row('gpt-6.2-sol').count(),1);
    assert.deepEqual(await scoresFor('gpt-6.2-sol','quant'),['72']);
    assert.deepEqual(await scoresFor('no-reference','quant'),['—']);
    assert.deepEqual(await scoresFor('gemini-4-neon-uncovered','quant'),['—']);
    assert.deepEqual(await ranking('quant'),['83','72','0','—','—']);
    assert.equal(await row('gpt-6.2-sol').locator('[data-work-coverage]').innerText(),'65%');

    await open();
    await pick('all');
    assert.equal(await get('[data-work-profile]:checked').count(),5);
    await done();
    assert.equal(await plot.locator('[data-series-model]').count(),5);
    const videoPoint = plot.locator('[data-dim="video"][data-score="41"]');
    assert.match(await plot.locator('[data-dim="quant"][data-score="72"] title').textContent(),/百分位加权分 72 分$/);
    assert.match(await plot.locator('[data-dim="ppt"][data-score="99"] title').textContent(),/榜单公开原分 99 分$/);
    assert.match(await videoPoint.locator('title').textContent(),/榜单公开原分 41 分$/);
    await videoPoint.hover();
    assert.equal(await get('.work-readout-label').innerText(),'课程/太极视频理解');
    assert.match(await get('.work-axis-note').innerText(),/^榜单公开原分/);
    const key = await row('gpt-6.2-sol').getAttribute('data-work-row-key');
    const assertChart = async () => {
      const chart = await plot.evaluate(el => {
        const groups = [...el.querySelectorAll('[data-axis-group]')];
        const xs = groups.map(g => +g.querySelector('line').getAttribute('x1'));
        const ys = Object.fromEntries([...el.querySelectorAll('.ev-grid')].map(g => [
          g.querySelector('text').textContent,+g.querySelector('line').getAttribute('y1'),
        ]));
        const series = [...el.querySelectorAll('[data-series-model]')].find(g => g.dataset.seriesModel ===
          document.querySelector('[data-work-row="gpt-6.2-sol"]').dataset.workRowKey);
        return {xs,ys,ids:groups.map(g => g.dataset.axisGroup),path:series.querySelector('.ev-line').getAttribute('d'),
          points:[...series.querySelectorAll('.ev-point')].map(p => [p.dataset.dim,+p.dataset.score,+p.dataset.px,+p.dataset.py])};
      });
      assert.deepEqual(chart.ids,dimensions.map(d => d.id));
      assert.deepEqual(Object.keys(chart.ys).map(Number),[0,20,40,60,80,100]);
      assert.deepEqual(chart.path.match(/[ML]/g),['M','M','L','L','M']);
      const want = dimensions.filter(d => rows[1].scores[d.id].score !== null);
      assert.deepEqual(chart.points.map(p => p[0]),want.map(d => d.id));
      for (const [id,score,x,y] of chart.points) {
        assert.equal(score,rows[1].scores[id].score);
        assert.ok(Math.abs(x-chart.xs[chart.ids.indexOf(id)])<0.01);
        assert.ok(Math.abs(y-(chart.ys[0]+(chart.ys[100]-chart.ys[0])*score/100))<0.01);
      }
    };
    await row('gpt-6.2-sol').locator('[data-work-detail]').click();
    const evidence = get('[data-work-evidence-body]');
    assert.match(await evidence.innerText(),/0 Elo/);
    assert.match(await evidence.innerText(),/65%/);
    assert.match(await evidence.innerText(),/35%/);
    assert.match(await evidence.innerText(),/High standard/);
    assert.match(await evidence.innerText(),/Codex/);
    assert.equal(await evidence.locator('a').first().getAttribute('href'),'https://bench.example/stock');
    assert.equal(await evidence.getByRole('link',{name:'公开记录原页'}).getAttribute('href'),'https://bench.example/models/sol');
    assert.match(await evidence.innerText(),/评测版本\s+Research v1\.2/);
    assert.match(await evidence.innerText(),/榜单记录\s+Sol High public record/);
    const evidenceSelect = get('[data-work-evidence]');
    await evidenceSelect.selectOption({label:'Sol · Standard · high · High alternate · Other harness'});
    assert.match(await evidence.innerText(),/1240 Elo/);
    assert.match(await evidence.innerText(),/Other harness/);
    assert.deepEqual(await scoresFor('gpt-6.2-sol','quant'),['72']);
    await evidenceSelect.selectOption(key);

    await selectRank.selectOption('coding');
    assert.deepEqual(await scoresFor('gpt-6.2-sol','coding'),['—']);
    assert.equal(await row('gpt-6.2-sol').locator('[data-work-coverage]').innerText(),'35%');
    assert.match(await evidence.innerText(),/无评分 · 计分覆盖 35%\s+· 原始证据覆盖 70%/);

    await selectRank.selectOption('video');
    let detail = await evidence.innerText();
    assert.match(detail,/榜单公开原分 41 分/);
    assert.match(detail,/评委（Judge）\s+未披露/);
    assert.match(detail,/评测版本\s+Video Understanding Leaderboard/);
    assert.match(detail,/95% 置信区间\s+41 ± 2\.1 分（5 次评测）/);
    assert.match(detail,/提交日期\s+2026-09-01/);
    assert.doesNotMatch(detail,/2026-11-25/);
    assert.match(detail,/参考百分位\s+52/);

    await selectRank.selectOption('ppt');
    await row('gemini-4-neon').locator('[data-work-detail]').click();
    detail = await evidence.innerText();
    assert.match(detail,/PPT答辩 · 榜单公开原分 78 分/);
    assert.match(detail,/榜单原分\s+78%/);
    assert.match(detail,/评委（Judge）\s+GPT-6\.2 Sol/);
    assert.match(detail,/评测版本\s+Full Set · 100 decks/);
    assert.match(detail,/提交日期\s+—/);
    await selectRank.selectOption('quant');
    await row('gpt-6.2-sol').locator('[data-work-detail]').click();

    for (const width of [1440,768,390,320]) {
      await page.setViewportSize({width,height:1000});
      for (const theme of ['light','dark']) {
        await page.evaluate(t => document.documentElement.dataset.theme = t,theme);
        await page.waitForFunction(() => {
          const el = document.querySelector('.work-plot');
          return Math.abs(el.clientWidth-el.querySelector('svg').viewBox.baseVal.width)<1;
        });
        await assertChart();
        const overflow = await page.evaluate(() => {
          const matrix = document.querySelector('.work-matrix .ev-table-wrap');
          return [document.documentElement.scrollWidth-innerWidth,matrix.scrollWidth-matrix.clientWidth];
        });
        assert.ok(overflow.every(v => v<=1),width+' '+theme+' horizontal overflow '+overflow);
        if (process.env.WORK_UI_SCREENSHOTS && ((width === 1440 && theme === 'light') || (width === 390 && theme === 'dark'))) {
          await page.screenshot({animations:'disabled',path:path.join(process.env.WORK_UI_SCREENSHOTS,width+'-'+theme+'.png')});
        }
      }
    }
    await page.setViewportSize({width:1440,height:960});
    await row('gpt-6.2-sol').locator('[data-work-detail]').click();
    await plot.locator('[data-ev-axis="quant"]').focus();
    await page.keyboard.press('ArrowRight');
    assert.equal(await get('.work-readout-label').innerText(),'软件开发');
    await page.keyboard.press('Enter');
    await selectRank.selectOption('ppt');
    assert.deepEqual(await ranking('ppt'),['99','78','—','—','—']);
    await get('[data-work-sort="ppt"]').click();
    assert.deepEqual(await ranking('ppt'),['78','99','—','—','—']);
    const search = get('[data-work-query]');
    await search.fill('nickname-sol');
    assert.equal(await table.locator('[data-work-row]').count(),1);
    await search.fill('');
    await open();
    await pick('clear');
    await get('.work-picker-query').fill('nickname-sol');
    assert.equal(await get('[data-work-profile]').count(),3);
    await get('.work-picker-query').fill('alternate');
    assert.equal(await get('[data-work-profile]').count(),1);
    await get('[data-work-profile]').check();
    await get('.work-picker-query').fill('max');
    await page.getByRole('checkbox',{name:/Sol · Max/}).check();
    await done();
    assert.equal(await plot.locator('[data-series-model]').count(),2);
    await get('[data-work-remove]').first().click();
    assert.equal(await plot.locator('[data-series-model]').count(),1);
    await open();
    await pick('clear');
    await done();
    assert.equal(await plot.locator('.ev-no-points').innerText(),'选择模型以显示曲线');

    await selectRank.selectOption('quant');
    await effort.selectOption('high');
    assert.deepEqual(await scoresFor('gpt-6.2-sol','quant'),['80','72']);
    assert.deepEqual(await scoresFor('gemini-4-neon','quant'),['—']);
    assert.deepEqual(await ranking('quant'),['80','72','0','—','—','—']);
    assert.deepEqual(await table.locator('[data-work-row]').evaluateAll(nodes =>
      [...new Set(nodes.map(n => n.dataset.workRowEffort))].sort()),['','high']);
    await open();
    assert.equal(await page.getByRole('checkbox',{name:/Sol · Max/}).count(),0);
    await done();

    await effort.selectOption('low');
    await selectRank.selectOption('ppt');
    assert.deepEqual(await scoresFor('gemini-4-neon','ppt'),['原分单列','原分单列','原分单列']);
    for (const [label,reason,raw] of [
      ['Unverified','版本待核','90%'], ['Other judge','评委口径不同','100%'], ['System Only','底层型号未披露','95%'],
    ]) {
      const record = row('gemini-4-neon').filter({hasText:label});
      assert.equal(await record.locator('.ev-rank').innerText(),'—');
      assert.equal(await record.locator('[data-work-coverage]').innerText(),'100%');
      assert.match(await record.locator('[data-work-cell="ppt"]').getAttribute('title'),new RegExp(reason));
      await record.locator('[data-work-detail]').click();
      assert.match(await evidence.innerText(),new RegExp(reason+' · 原分单列'));
      assert.match(await evidence.innerText(),new RegExp('榜单原分\\s+'+raw));
      assert.doesNotMatch(await evidence.innerText(),/参考百分位/);
    }
    await open();
    assert.equal(await page.getByRole('checkbox',{name:/Unverified.+版本待核.+原分单列/}).count(),1);
    await pick('all');
    await done();
    assert.equal(await plot.locator('.ev-point').count(),0);

    await effort.selectOption('high');
    await selectRank.selectOption('quant');
    const scope = get('[data-work-scope]');
    await scope.selectOption('mainstream');
    assert.equal(await effort.inputValue(),'high');
    assert.deepEqual(await scoresFor('main-only','quant'),['—']);
    await effort.selectOption('');
    assert.deepEqual(await scoresFor('main-only','quant'),['61']);
    assert.equal(await row('zero').count(),0);
    await open();
    await pick('all');
    assert.equal(await get('[data-work-profile]:checked').count(),4);
    await page.keyboard.press('Escape');
    assert.equal(await get('.work-dialog[open]').count(),0);
    assert.equal(await plot.locator('[data-series-model]').count(),4);

    for (const [view,selector] of [['public','.ev-public .ev-point'],['local','#model-evaluation .ev-point'],
      ['routing','.ccs-hero-strip'],['work','.work-hero']]) {
      await get('[data-benchmark-view="'+view+'"]').click();
      await get(selector).first().waitFor();
      assert.equal(new URL(page.url()).searchParams.get('view'),view);
    }
    assert.equal(await scope.inputValue(),'mainstream');

    const coverageRows = [
      {...profile('gpt-6.2-sol','Pinned','high',true,[10,20,null,40,null,null,null]),setting:'High'},
      {...profile('glm-5.3','Five adjacent','max',true,[99,80,70,70,70,null,null]),setting:'Max'},
      profile('glm-sparse-path','Five nonadjacent','max',true,[99,null,70,70,70,null,60]),
      profile('gpt-6.2-astra','Same family','high',true,[99,80,70,70,70,null,null]),
      profile('gemini-4-neon','PPT and video','xhigh',true,[null,62,null,null,null,72,90]),
      profile('gemini-4-neon-z','Same scores','xhigh',true,[null,62,null,null,null,72,90]),
      profile('gemini-4-hydrogen','Lower published','xhigh',true,[null,62,null,null,null,71,89]),
      profile('deepseek-flash','One point','high',true,[100,null,null,null,null,null,null]),
    ];
    for (const order of [coverageRows,[...coverageRows].reverse()]) {
      snapshot = {...data,work:{...work,rows:order},models:order.map(r => model(r.model,['configured']))};
      await page.reload();
      await plot.locator('.ev-point').first().waitFor();
      assert.deepEqual(await get('.work-hero .ev-series-name b').allTextContents(),['Pinned','Five adjacent','PPT and video']);
      assert.deepEqual(await get('.work-hero .ev-series-name small').allTextContents(),['High','Max','xhigh']);
      assert.equal(await plot.locator('.ev-line').evaluateAll(paths => paths.filter(p => p.getAttribute('d').includes('L')).length),3);
      assert.deepEqual(await plot.locator('.ev-point').evaluateAll(points => [...new Set(points.map(p => p.dataset.dim))].sort()),
        dimensions.map(d => d.id).sort());
    }
    assert.deepEqual(errors,[]);
    console.log('Work UI contract passed: score kinds, raw-only records, coverage, evidence, default selection, 4 widths, 2 themes and tab navigation.');
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
