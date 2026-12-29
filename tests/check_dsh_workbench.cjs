const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { homedir } = require('node:os');
const { join } = require('node:path');
const { chromium } = require(process.env.FLEET_PLAYWRIGHT_MODULE || 'playwright');

const startupLog = join(homedir(), 'Library/Application Support/DualMacAgents/dsh-fleet-cockpit.stdout.log');
const isolatedWorkspaceFile = join(homedir(), '.dsh/fleet-cockpit-data/storages/workspace.json');
const conversation = '[data-slot="main.conversation"] > div[data-phase]';
const picker = '[data-slot="conversation.input.model"] button';
const menu = '._7KE1Ra_menu';
let stage = 'start';

async function drag(page, separator, delta) {
  const handle = await separator.boundingBox();
  const x = handle.x + handle.width / 2;
  await page.mouse.move(x, 350);
  await page.mouse.down();
  await page.mouse.move(x + delta, 350, { steps: 12 });
  await page.mouse.up();
}

async function checkFrameRecovery(browser, url) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  try {
    let refused = 0;
    let remaining = 1;
    await page.route('http://127.0.0.1:20002/**', (route) => {
      if (!route.request().isNavigationRequest() || remaining === 0) return route.continue();
      remaining -= 1;
      refused += 1;
      return route.abort('connectionrefused');
    });
    const frame = page.frameLocator('.fc-dsh-frame');
    const visibleNav = frame.locator('#sidebar');
    await page.goto(url);
    await visibleNav.waitFor({ timeout: 12000 });
    assert.equal(refused, 1);

    remaining = 2;
    await page.reload();
    const retry = page.getByRole('button', { name: '重新连接' });
    await retry.waitFor({ timeout: 15000 });
    assert.equal(refused, 3);
    assert.equal(await page.locator('.fc-dsh-frame').isVisible(), false);
    assert.equal(await page.getByRole('button', { name: '收起对话' }).isVisible(), true);
    await retry.click();
    await visibleNav.waitFor({ timeout: 12000 });
    assert.equal(await retry.count(), 0);
  } finally {
    await page.close();
  }
}

async function check() {
  const matches = [...readFileSync(startupLog, 'utf8').matchAll(/dsh web:\s*(http:\/\/127\.0\.0\.1:20003\/\?token=[A-Za-z0-9_=-]+)/g)];
  assert(matches.length, 'Missing authenticated local workbench entry');
  const browser = await chromium.launch({ executablePath: process.env.FLEET_CHROME_EXECUTABLE });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(6500);
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.name));
    stage = 'workbench';
    await page.goto(matches.at(-1)[1]);
    const pane = page.locator(conversation);
    const separator = page.getByRole('separator', { name: '调整右侧对话宽度' });
    await pane.getByRole('button', { name: '选择工作区' }).waitFor();
    assert.equal(await page.title(), '示例工作台');
    const fleetFrame = page.locator('.fc-dsh-frame');
    assert.equal(await fleetFrame.getAttribute('aria-label'), '全设备与 AI 集群总控台');
    assert.equal(await fleetFrame.getAttribute('title'), null);
    await pane.locator('.pXSMma_headline').waitFor({ state: 'hidden' });
    await pane.locator('[data-slot="conversation.hero.agentPreset"]').waitFor({ state: 'hidden' });

    stage = 'resize';
    await drag(page, separator, -465);
    assert((await pane.boundingBox()).width > 800);
    await drag(page, separator, 700);
    assert.equal((await pane.boundingBox()).width, 300);
    await separator.press('ArrowLeft');
    assert.equal((await pane.boundingBox()).width, 324);
    await page.reload();
    await separator.waitFor();
    assert.equal((await pane.boundingBox()).width, 324);

    stage = 'composer controls';
    await pane.getByRole('button', { name: '选择工作区' }).click();
    await page.getByText('添加工作区…', { exact: true }).waitFor();
    await page.keyboard.press('Escape');
    const plus = pane.getByRole('button', { name: '添加文件或调用指令' });
    await plus.click();
    await page.locator('[role="listbox"]').waitFor();
    await page.keyboard.press('Escape');
    await pane.getByRole('button', { name: '发送消息' }).waitFor();

    stage = 'model menu';
    await pane.locator(picker).first().click();
    await page.locator(`${menu} button`).filter({ hasText: '模型' }).click();
    await page.locator(`${menu} [role="menuitemradio"]`).filter({ hasText: 'DeepSeek-V4-Pro' }).first().click();
    await pane.locator(picker).first().click();
    await page.locator(`${menu} button`).filter({ hasText: '推理等级' }).click();
    const efforts = await page.locator(`${menu} [role="menuitemradio"]`).allTextContents();
    assert(efforts.includes('High') && efforts.includes('Max'), `DeepSeek V4 Pro menu: ${efforts.join(', ')}`);
    await page.keyboard.press('Escape');
    await page.keyboard.press('Escape');

    stage = 'narrow viewport';
    await page.setViewportSize({ width: 430, height: 700 });
    assert((await pane.boundingBox()).width <= 390);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 430);
    await page.getByRole('button', { name: '收起对话' }).click();
    assert.equal((await page.locator('.fc-dsh-frame').boundingBox()).width, 430);

    stage = 'network history layout';
    const cockpit = page.frameLocator('.fc-dsh-frame');
    await cockpit.locator('.mnav-item[data-tab="fleet"]').click();
    await cockpit.getByRole('button', { name: '组网与流量' }).click();
    const hourly = cockpit.locator('[data-ts-hist="hourly"]');
    const daily = cockpit.locator('[data-ts-hist="daily"]');
    const transferChart = cockpit.locator('#ec-fleet-transfer-hist');
    await transferChart.locator('canvas').waitFor();
    for (const [button, period, bucket, count] of [[daily, '14d', 'day', 14], [hourly, '24h', 'hour', 24]]) {
      const range = page.waitForResponse(res => new URL(res.url()).pathname === '/api/network/history'
        && new URL(res.url()).searchParams.get('period') === period && res.ok());
      await button.click();
      const history = await (await range).json();
      assert.equal(history.bucket, bucket);
      assert.equal(history.points.length, count);
      await cockpit.locator('.transfer-coverage').waitFor();
      const chart = await transferChart.evaluate(el => {
        const option = el.ownerDocument.defaultView.echarts.getInstanceByDom(el)?.getOption();
        const canvas = el.querySelector('canvas');
        return { labels: option?.xAxis[0]?.data?.length, fits: canvas?.getBoundingClientRect().width <= el.clientWidth + 1 };
      });
      assert.deepEqual(chart, { labels: count, fits: true });
    }

    stage = 'history window';
    const entry = page.getByRole('button', { name: '历史会话', exact: true });
    await entry.click();
    const history = page.getByRole('region', { name: '历史会话', exact: true });
    await history.getByRole('button', { name: '搜索会话', exact: true }).click();
    await history.getByPlaceholder('搜索会话名称').waitFor();
    await page.getByRole('button', { name: '关闭历史会话' }).click();
    await history.waitFor({ state: 'hidden' });
    assert.equal(await entry.getAttribute('aria-expanded'), 'false');
    await entry.click();
    await page.keyboard.press('Escape');
    await history.waitFor({ state: 'hidden' });

    stage = 'find saved session';
    await entry.click();
    const historyText = await history.evaluate((el) => el.innerText || '');
    for (const quantLeak of ['动量低波策略画布生成', 'project-0072', '量化研究工作台', 'Obsidian']) {
      assert(!historyText.includes(quantLeak), `Quant/shared history leaked into workbench: ${quantLeak}`);
    }
    const wsRaw = readFileSync(isolatedWorkspaceFile, 'utf8');
    assert(!wsRaw.includes('/Users/example/Desktop"'), 'Shared Desktop workspace leaked into isolated store');
    assert(!wsRaw.includes('project-0072'), 'Quant workspace leaked into isolated store');

    const savedSession = history.locator('[data-row-key^="session:"][aria-selected="false"]:not([aria-description])')
      .filter({ hasNotText: '新会话' }).first();
    if ((await savedSession.count()) > 0) {
      await savedSession.waitFor();
      const sessionKey = await savedSession.getAttribute('data-row-key');
      stage = 'select saved session';
      await savedSession.click();
      stage = 'close after selecting session';
      await history.waitFor({ state: 'hidden' });
      stage = 'show conversation after selection';
      await page.getByRole('button', { name: '收起对话' }).waitFor();
      stage = 'show conversation transcript';
      await page.locator('[data-slot="main.conversation"]').waitFor();
      stage = 'verify active saved session';
      await entry.click();
      await history.locator('[data-row-key][aria-selected="true"]').filter({ visible: true }).first().waitFor();
      assert.equal(await history.locator('[data-row-key][aria-selected="true"]').filter({ visible: true }).first().getAttribute('data-row-key'), sessionKey);
    } else {
      const activeRow = history.locator('[data-row-key^="session:"][aria-selected="true"]').first();
      await activeRow.waitFor();
      assert((await activeRow.getAttribute('data-row-key'))?.startsWith('session:'));
    }
    await page.getByRole('button', { name: '关闭历史会话' }).click();
    assert.deepEqual(errors, []);
    stage = 'connection refused recovery';
    await checkFrameRecovery(browser, matches.at(-1)[1]);
    console.log('Workbench resizing, composer, model menu, network chart, isolated session history and reconnection passed.');
  } finally {
    await browser.close();
  }
}

check().catch((error) => {
  // Playwright errors can include the private startup URL.
  console.error(`Workbench check failed at ${stage}: ${error.name}`);
  process.exitCode = 1;
});
