const assert = require('node:assert/strict');
const { chromium } = require(process.env.FLEET_PLAYWRIGHT_MODULE || 'playwright');

const base = 'http://127.0.0.1:20002';

async function check() {
  const response = await fetch(base + '/api/monitor');
  assert.equal(response.status, 200);
  const actual = await response.json();
  for (const device of ['book', 'mini']) {
    const snap = actual.devices[device];
    assert.ok(!snap.stale && snap.workspace_routes?.version === 1, device + ' collector not ready');
    assert.ok(snap.workspace_routes.sessions.some(row => row.receipts?.length), device + ' has no natural receipts');
  }
  const magpie = actual.devices.book.workspace_routes.sessions.find(row =>
    row.receipts.some(receipt => receipt.source === 'magpie' && receipt.served_model));
  if (process.env.FLEET_REQUIRE_MAGPIE === '1') assert.ok(magpie, 'MacBook Magpie has no native-session served model');

  const browser = await chromium.launch({ executablePath: process.env.FLEET_CHROME_EXECUTABLE });
  try {
    for (const width of [1440, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      page.setDefaultTimeout(15000);
      const errors = [];
      let failNextRead = false;
      page.on('pageerror', error => errors.push(error.name));
      if (width < 500) {
        await page.route('**/api/monitor', route => failNextRead ? route.fulfill({ status: 503 }) : route.fulfill({ json: {
          ...actual,
          devices: { ...actual.devices, mini: { ...actual.devices.mini, stale: true } },
        } }));
      }
      await page.goto(base + '/?tab=' + (width > 500 ? 'gw-providers' : 'agents'));
      const panel = page.getByRole('region', { name: '工作区真实模型路由' });
      const book = panel.locator('[data-wr-device=book]');
      const mini = panel.locator('[data-wr-device=mini]');
      await book.getByText('快照可用', { exact: true }).waitFor();
      await mini.getByText(width > 500 ? '快照可用' : '旧快照', { exact: true }).waitFor();

      const agent = book.locator('.wr-agent').filter({ hasText: 'Codex' }).first();
      await agent.locator(':scope > summary').click();
      const magpieSession = magpie && page.locator(`[data-wr-key="book:codex:${magpie.session}"]`);
      const workspace = magpieSession ? agent.locator('.wr-workspace').filter({ has: magpieSession }) :
        agent.locator('.wr-workspace').filter({ hasText: /[1-9]\d* 个有回执/ }).first();
      await workspace.locator(':scope > summary').click();
      const session = magpieSession || workspace.locator('.wr-session').filter({ has: page.locator('ol') }).first();
      await session.locator(':scope > summary').click();
      await session.getByText('会话所选模型：').waitFor();
      await session.locator('time').first().waitFor();
      if (magpieSession) {
        await session.getByText('Magpie 回执', { exact: true }).first().waitFor();
        await session.getByText('上游响应模型：').first().waitFor();
      }
      const key = await session.getAttribute('data-wr-key');
      const oldPanel = await panel.elementHandle();
      const refresh = async (button, label, status) => {
        const seen = [];
        const capture = response => {
          const path = new URL(response.url()).pathname;
          if (['/api/actions/refresh', '/api/monitor'].includes(path)) seen.push(path + ' ' + response.status());
        };
        page.on('response', capture);
        try {
          await Promise.all([
            page.waitForResponse(response => new URL(response.url()).pathname === '/api/monitor' && response.status() === status),
            button.click(),
          ]);
        } catch (error) {
          throw new Error(`${width}px ${label}: ${error.message} [${seen.join(', ')}]`);
        } finally {
          page.off('response', capture);
        }
      };
      if (width > 500) {
        await refresh(page.getByRole('button', { name: '刷新', exact: true }), 'global refresh', 200);
        await panel.locator(`[data-wr-key="${key}"] time`).first().waitFor();
      }
      const routeRefresh = panel.getByRole('button', { name: '刷新路由', exact: true });
      if (width < 500) {
        failNextRead = true;
        await refresh(routeRefresh, 'card refresh with failed read', 503);
        await book.getByText('旧快照', { exact: true }).waitFor();
        failNextRead = false;
      }
      await refresh(routeRefresh, 'card refresh', 200);
      await page.waitForFunction(el => !el.isConnected, oldPanel);
      await oldPanel.dispose();
      await book.getByText('快照可用', { exact: true }).waitFor();
      await panel.locator(`[data-wr-key="${key}"] time`).first().waitFor();
      const layout = await panel.evaluate(el => {
        const grid = el.querySelector('.wr-devices');
        const columns = getComputedStyle(grid).gridTemplateColumns.split(' ').length;
        const overflow = [...grid.children].some(card => card.scrollWidth - card.clientWidth > 2);
        return { columns, overflow };
      });
      assert.equal(layout.columns, width > 500 ? 2 : 1);
      assert.equal(layout.overflow, false);
      assert.deepEqual(errors, []);
      console.log(width + 'px: both devices, card read, retained drill-down, responsive layout' +
        (width < 500 ? ', 503 recovery and stale Mini replay' : ', live API and global refresh'));
      await page.close();
    }
  } finally {
    await browser.close();
  }
}

check().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
