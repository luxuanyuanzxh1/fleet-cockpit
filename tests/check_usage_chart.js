async (page) => {
  const url = 'http://127.0.0.1:20002';
  await page.setViewportSize({ width: 1440, height: 900 });
  const [response] = await Promise.all([
    page.waitForResponse(url + '/api/magpie/analytics?period=today'),
    page.goto(url + '/?tab=gw-usage'),
  ]);
  const { ok, series, engine } = await response.json();
  if (!response.ok() || !ok || !series?.length) throw new Error('用量接口缺少时间序列');

  const requestMetric = page.locator('[data-hero-metric="requests"]');
  await requestMetric.click();
  const peak = Math.max(...series.map(bucket => bucket.requests));
  const expected = '峰值 ' + new Intl.NumberFormat('en-US').format(peak) + ' 次';
  await page.getByText(expected, { exact: true }).waitFor();
  if (engine === 'magpie') {
    if (!await page.locator('[data-hero-metric="cache"]').isDisabled()) throw new Error('未提供的缓存指标被显示为有效数值');
    const cells = page.locator('[data-heat-idx]');
    if (await cells.count() !== 24) throw new Error('热力图缺少全天时间分桶');
    await cells.first().click();
    await page.locator('[data-heat-idx="0"][aria-pressed="true"]').waitFor();
    await page.locator('#usage-heat-detail').getByText(/00:00/).waitFor();
  } else {
    const cache = page.locator('[data-hero-metric="cache"]');
    await cache.click();
    const hit = Math.max(...series.map(bucket => bucket.cache_hit_rate));
    await page.getByText('峰值 ' + hit + '%', { exact: true }).waitFor();
  }
  return { buckets: series.length, engine: engine || 'legacy', requestChart: 'pass', heatmap: 'pass' };
};
