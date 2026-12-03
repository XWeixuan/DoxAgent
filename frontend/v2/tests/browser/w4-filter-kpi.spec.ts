import { expect, test } from "@playwright/test";

for (const width of [1262, 1559]) {
  test(`W4 filter preserves archive and lightweight KPI ${width}`, async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/tests/browser/runtime-renewal.html?w4=1");
    const card = page
      .locator(".business-metrics article")
      .filter({ hasText: "W4 PASS / DROP" });
    await expect(card).toContainText("3 / 2");
    await expect(card).toContainText("PASS 比例 60.0%");
    await expect(
      page.getByText("Policy 命中 / 相关（数量）", { exact: true }),
    ).toHaveCount(0);
    const first = page
      .locator(".case-table tbody tr")
      .filter({ hasText: "Snapshot recovery case 1" });
    await expect(first).toContainText("W4 DROP");
    await expect(first).toContainText("归档");
    await page
      .getByRole("combobox", { name: "结果", exact: true })
      .selectOption("W4_DROP");
    await expect(page.locator(".case-table tbody tr")).toHaveCount(1);
    await expect(card).toContainText("3 / 2"); // Result filter does not change the view-scoped KPI.
    const calls = await page.evaluate(
      () =>
        (window as unknown as { runtimeRenewalCalls: string[] })
          .runtimeRenewalCalls,
    );
    expect(
      calls.some((c) => c.startsWith("Cases:") && c.includes("result=W4_DROP")),
    ).toBe(true);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    expect(errors).toEqual([]);
    await page.screenshot({
      path: `test-results/w4-filter-kpi-${width}.png`,
      fullPage: true,
    });
    await page
      .getByRole("combobox", { name: "结果", exact: true })
      .selectOption("ARCHIVE");
    await expect(page.locator(".case-table tbody tr")).toHaveCount(5);
  });
}

test("no successful verdict renders dash and FULL keeps Policy card", async ({
  page,
}) => {
  await page.goto("/tests/browser/runtime-renewal.html?w4=1&empty=1");
  const card = page
    .locator(".business-metrics article")
    .filter({ hasText: "W4 PASS / DROP" });
  await expect(card).toContainText("— / —");
  await expect(card).toContainText("PASS 比例 —");
  await expect(card).not.toContainText("0.0%");
  await page.goto("/tests/browser/runtime-renewal.html?w4=1&full=1");
  await expect(
    page.getByText("Policy 命中 / 相关（数量）", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("W4 PASS / DROP", { exact: true })).toHaveCount(
    0,
  );
});
