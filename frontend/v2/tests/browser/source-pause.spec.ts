import { expect, test } from '@playwright/test';

for (const width of [1262, 1559]) test(`paused polling has no failure badge at ${width}px`, async ({page}) => {
  await page.setViewportSize({width,height:1000});
  const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto('/tests/browser/binding-extra.html?paused');
  await expect(page.locator('.poll-state')).toHaveText('已暂停');
  await expect(page.locator('.source-status')).toContainText('已暂停');
  await expect(page.locator('.source-status .tone-danger')).toHaveCount(0);
  await expect(page.locator('.source-status')).not.toContainText('失败');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  await page.screenshot({path:`../../artifacts/audits/message-source-failures-20261130/paused-${width}.png`,fullPage:true});
  expect(errors).toEqual([]);
});
