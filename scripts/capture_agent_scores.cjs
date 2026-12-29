const { chromium } = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
(async () => {
  const proxy = process.env.FLEET_SOURCE_PROXY;
  if (proxy && !/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(proxy)) throw Error('invalid source proxy');
  const browser = await chromium.launch({channel: 'chrome', ...(proxy ? {proxy: {server: proxy}} : {})});
  try {
    const context = await browser.newContext({locale: 'zh-CN', serviceWorkers: 'block', acceptDownloads: true});
    const page = await context.newPage();
    await context.route('**/*', route => {
      const req = route.request();
      const url = new URL(req.url());
      const allowed = url.origin === 'https://aiagentclash.com' && req.method() === 'GET' &&
        (url.pathname === '/harness' || url.pathname === '/harness.html' || /^\/(js|styles|datasets|data)\//.test(url.pathname));
      return allowed ? route.continue() : route.abort();
    });
    page.setDefaultTimeout(24000);
    await page.goto('https://aiagentclash.com/harness?lang=zh', {waitUntil:'domcontentloaded'});
    for (const [action, name] of [['scores', 'harness.csv'], ['all', 'checks.csv']]) {
      const button = page.locator('[data-act="' + action + '"]').first();
      const [file] = await Promise.all([page.waitForEvent('download'), button.click()]);
      await file.saveAs(path.join(process.argv[2], name));
      console.log(name,fs.statSync(path.join(process.argv[2], name)).size);
    }
  } finally {
    await browser.close();
  }
})().catch(err => { console.error('AgentClash export failed', err.name); process.exitCode = 1; });
