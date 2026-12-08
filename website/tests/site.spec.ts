import {test, expect} from './static-site';

test('home request path responds to keyboard and enters MaaS 101', async ({page}) => {
  await page.goto('/');
  await expect(page.getByRole('heading', {level: 1})).toContainText('Robot policy');
  const robot = page.getByRole('button', {name: 'Robot', exact: true});
  await robot.focus();
  await page.keyboard.press('Enter');
  await expect(robot).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('figcaption')).toContainText('camera images');
  await page.getByRole('link', {name: 'Start with MaaS 101'}).click();
  await expect(page).toHaveURL(/\/docs\/tutorials\/maas-101\//);
  await expect(page.getByRole('heading', {level: 1})).toContainText('MaaS 101');
  await expect(page.locator('article')).toContainText('robotctl whoami');
});

test('Chinese pages are localized and do not overflow', async ({page}) => {
  await page.goto('/zh-CN/');
  await expect(page.getByRole('heading', {level: 1})).toContainText('机器人策略');
  await page.getByRole('link', {name: '从 MaaS 101 开始'}).click();
  await expect(page).toHaveURL(/\/zh-CN\/docs\/tutorials\/maas-101\//);
  await expect(page.getByRole('heading', {level: 1})).toContainText('MaaS 101');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBeTruthy();
});

test('reading pages link back to the corresponding language', async ({page}) => {
  await page.goto('/zh-CN/docs/models/catalog/');
  await page.getByRole('link', {name: 'MaaS', exact: true}).first().click();
  await expect(page).toHaveURL(/\/zh-CN\/$/);
});

for (const [locale, query] of [['', 'PolicyClient'], ['/zh-CN', '夹爪']]) {
  test(`local search finds ${locale || 'English'} documentation`, async ({page, isMobile}) => {
    test.skip(isMobile, 'Desktop search is exercised here; mobile layout is covered separately.');
    await page.goto(`${locale}/`);
    const input = page.getByRole('textbox', {name: 'Search', exact: true});
    await input.fill(query);
    const suggestions = page.locator('[class*="suggestions"], [class*="dropdownMenu"]').first();
    await expect(suggestions).toBeVisible();
    await expect(suggestions).toContainText(query);
    if (locale) {
      const hrefs = await suggestions.locator('a[href]').evaluateAll(links => links.map(link => link.getAttribute('href')));
      expect(hrefs.length).toBeGreaterThan(0);
      expect(hrefs.every(href => href?.startsWith(`${locale}/`))).toBeTruthy();
    }
  });
}

test('language switching keeps the current reading page', async ({page, isMobile}) => {
  test.skip(isMobile, 'The desktop locale menu is exercised here; Chinese mobile navigation is checked separately.');
  await page.goto('/docs/sdk/policy-client/');
  await page.getByRole('button', {name: 'English', exact: true}).click();
  await page.getByRole('link', {name: '简体中文', exact: true}).click();
  await expect(page).toHaveURL(/\/zh-CN\/docs\/sdk\/policy-client\/$/);
  await expect(page.locator('article')).toContainText('阻塞');
});

for (const locale of ['', '/zh-CN']) {
  test(`the ${locale || 'English'} example download contains Python source`, async ({page}) => {
    for (const document of ['tutorials/maas-101', 'examples/recorded-observation']) {
      await page.goto(`${locale}/docs/${document}/`);
      const href = await page.locator('article a[href*="recorded_observation"]').getAttribute('href');
      expect(href).toMatch(/\.py$/);
      const response = await page.evaluate(async url => {
        const result = await fetch(url);
        return {ok: result.ok, text: await result.text()};
      }, href!);
      expect(response.ok).toBeTruthy();
      expect(response.text).toContain('from vla_maas_robot.client import PolicyClient');
    }
  });

  test(`the ${locale || 'English'} online tutorial is reachable from the old quickstart and downloads an observation`, async ({page}) => {
    await page.goto(`${locale}/docs/quickstart/`);
    const tutorial = page.locator('article').getByRole('link', {name: /MaaS 101/});
    await expect(tutorial).toBeVisible();
    await tutorial.click();
    await expect(page).toHaveURL(`${locale}/docs/tutorials/maas-101/`);
    await expect(page.locator('article')).toContainText('--send');
    const href = await page.locator('article a[href*="demo_observation.npz"]').getAttribute('href');
    expect(href).toMatch(/\.npz$/);
    const response = await page.evaluate(async url => {
      const result = await fetch(url);
      const bytes = new Uint8Array(await result.arrayBuffer());
      return {ok: result.ok, zipHeader: Array.from(bytes.slice(0, 4))};
    }, href!);
    expect(response.ok).toBeTruthy();
    expect(response.zipHeader).toEqual([0x50, 0x4b, 0x03, 0x04]);
  });
}
