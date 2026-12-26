import { expect, test } from "@playwright/test";

for (const width of [1262, 1559]) {
  test(`exit state distinguishes request from flat at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto(
      new URL(
        "/tests/browser/exit-strategy.html",
        process.env.DOXAGENT_V2_URL || "http://127.0.0.1:5189",
      ).href,
    );
    await expect(page.getByText("跟踪中", { exact: true })).toBeVisible();
    await expect(page.getByText("等待建仓结束", { exact: true })).toBeVisible();
    await expect(
      page.getByText("建仓中，尚未采样", { exact: false }),
    ).toBeVisible();
    await expect(page.getByText("开始采样", { exact: true })).toBeVisible();
    await expect(
      page.getByText("退出已触发，等待平仓", { exact: true }),
    ).toBeVisible();
    await expect(page.getByText("已平仓", { exact: true })).toHaveCount(1);
    await expect(page.getByText("✓ ✓ · ✓ ✓ ✓", { exact: true })).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await page.screenshot({
      path: `test-results/exit-strategy-${width}.png`,
      fullPage: true,
    });
  });
}
