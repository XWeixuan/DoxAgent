import { test, expect } from "@playwright/test";

for (const width of [1262, 1559]) {
  test(`W4 graph and actual W3 KPI at ${width}px`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/tests/browser/runtime-trade.html?lightweight=1");
    await expect(
      page.getByRole("button", { name: "W4 · 关注价值筛选", exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText("W1 / W4 并行判定", { exact: true }),
    ).toBeVisible();
    await page
      .getByRole("button", { name: "W4 · 关注价值筛选", exact: true })
      .click();
    await expect(
      page.getByRole("button", { name: "恢复完整链路" }),
    ).toBeVisible();
    await page.screenshot({
      path: `test-results/w4-graph-${width}.png`,
      fullPage: true,
    });
    await page.goto("/tests/browser/overview-monitor.html");
    const card = page.locator(".metric-card").filter({ hasText: "当日消息" });
    await expect(card).toContainText("W3 PASS 38 条");
    await expect(card.locator(".metric-value")).toContainText("2,496");
    await page.getByRole("radio", { name: "7 天", exact: true }).click();
    await expect(
      page.locator(".metric-card").filter({ hasText: "7日消息" }),
    ).toContainText("W3 PASS 95 条");
    await page
      .locator(".metric-card")
      .filter({ hasText: "7日消息" })
      .screenshot({ path: `test-results/w4-overview-${width}.png` });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    expect(errors).toEqual([]);
  });
}

for (const status of ["PASS", "DROP", "SKIPPED_SOURCE", "FAILED"]) {
  test(`W4 detail ${status}`, async ({ page }) => {
    await page.goto(
      `/tests/browser/runtime-case.html?mode=lightweight&w4=${status}`,
    );
    const section = page
      .locator("section")
      .filter({
        has: page.getByRole("heading", {
          name: "W4 · 关注价值筛选",
          exact: true,
        }),
      });
    await expect(section).toBeVisible();
    if (status === "SKIPPED_SOURCE") {
      await expect(section).toContainText("来源豁免");
      await expect(section).toContainText("corporate_ir_press_releases");
      await expect(section).toContainText("未调用 W4 模型");
      await expect(section.getByText("PASS", { exact: true })).toHaveCount(0);
      await expect(section.locator("table")).toHaveCount(0);
    } else {
      await expect(section).toContainText(
        status === "FAILED" ? "技术失败放行" : status,
      );
      await expect(section).toContainText("W4 · R1");
      await expect(section).not.toContainText("W4 · R2");
    }
    await section.screenshot({ path: `test-results/w4-detail-${status}.png` });
  });
}
