import { expect, test } from "@playwright/test";

test("monitoring terms UI applies to native Bus database and reads it back", async ({ page }) => {
  test.skip(!process.env.DOXAGENT_TERMS_BACKEND, "Start the disposable native-Bus backend fixture first");
  await page.goto("http://127.0.0.1:5174/tests/browser/monitoring-terms.html?real=1");
  await expect(page.getByRole("heading", { name: "MU 统一监测词" })).toBeVisible();
  await page.getByRole("textbox", { name: "概念 1 en" }).fill("Micron HBM supply");
  const fast = page.locator("#monitoring-massive_fastlane");
  await fast.getByText("原始 JSON").click();
  const editor = fast.locator("textarea");
  await editor.fill("null");
  await expect(page.getByRole("button", { name: "应用更新" })).toBeDisabled();
  await editor.fill(JSON.stringify({ en: { groups: [{ id: "issuer", any: [
    { field: "summary", literal: "Micron", regex: null, case_sensitive: false, whole_word: true },
  ], all: [], none: [] }] } }));
  await page.getByRole("button", { name: "检查并预览" }).click();
  await expect(page.getByText("实际搜索语句预览")).toBeVisible();
  await page.getByRole("button", { name: "应用更新" }).click();
  await expect(page.getByText("版本 2")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("textbox", { name: "概念 1 en" })).toHaveValue("Micron HBM supply");
  await expect(fast.getByText(/issuer ·/)).toBeVisible();
  for (const width of [1262, 1559]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }
  await fast.getByText("原始 JSON").click();
  await editor.fill("{}");
  await page.getByRole("button", { name: "应用更新" }).click();
  await expect(page.getByText("版本 3")).toBeVisible();
  await page.reload();
  await expect(page.locator("#monitoring-massive_l2").getByText(/massive-memory ·/)).toBeVisible();
  await expect(fast.getByText(/issuer ·/)).toHaveCount(0);
});

test('massive editor saves through native API while preserving ordinary rules', async ({page}) => {
  test.skip(!process.env.DOXAGENT_TERMS_BACKEND, 'Start the disposable native-Bus backend fixture first');
  await page.goto('http://127.0.0.1:5174/tests/browser/monitoring-terms.html?real=1');
  const massive=page.locator('#monitoring-massive_l2');
  await massive.locator('summary').click();
  await massive.getByRole('textbox',{name:'至少命中一项 条件 1'}).fill('HBM native API');
  await page.getByRole('button',{name:'应用更新'}).click();
  await expect(page.getByText('版本 4',{exact:true})).toBeVisible();
  await page.reload();
  await massive.locator('summary').click();
  await expect(massive.getByRole('textbox',{name:'至少命中一项 条件 1'})).toHaveValue('HBM native API');
  const ordinary=page.locator('#monitoring-l2');
  await ordinary.locator('summary').click();
  await expect(ordinary.getByRole('textbox',{name:'至少命中一项 条件 1'})).toHaveValue('Micron');
});
