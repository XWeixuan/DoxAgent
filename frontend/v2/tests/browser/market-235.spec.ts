import { expect, test } from "@playwright/test";

for (const width of [1262, 1559]) {
  test(`23h market states and closed graph at ${width}px`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.setViewportSize({ width, height: 1000 });
    for (const [state, label] of [
      ["EARLY", "EARLY"], ["CLOSED_ACCUMULATING", "休市积压"],
      ["CLOSED_MONITORING", "休市研判"],
    ]) {
      await page.goto(`/tests/browser/overview-monitor.html?marketSession=${state}`);
      await expect(page.getByText(label, { exact: true })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    }
    await page.goto("/tests/browser/runtime-trade.html?lightweight=1&closed235=1");
    await expect(page.getByText("W4 → W1 休市判定", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "W4 · 关注价值筛选", exact: true }).click();
    await expect(page.getByRole("button", { name: "恢复完整链路" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    expect(errors).toEqual([]);
    await page.screenshot({ path: `test-results/market-235-${width}.png`, fullPage: true });
  });
}
