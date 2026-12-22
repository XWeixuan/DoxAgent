import { expect, test } from "@playwright/test";

for (const width of [1262, 1559])
  test(`NWD independent controls and results ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.goto("/tests/browser/nwd.html");
    await expect(
      page.getByRole("heading", { name: "NWD", exact: true }),
    ).toBeVisible();
    await page.getByRole("combobox", { name: "时效模式" }).click();
    await page.getByRole("option", { name: "测试 · 90 秒", exact: true }).click();
    await expect(page.getByRole("combobox", { name: "时效模式" })).toContainText("90 秒");
    await page.getByRole("button", { name: "启用", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "暂停", exact: true }),
    ).toBeEnabled();
    await page.getByRole("combobox", { name: "W3 服务档位" }).click();
    await page
      .getByRole("option", { name: "Sol High Fast", exact: true })
      .click();
    await expect(
      page.getByRole("combobox", { name: "W3 服务档位" }),
    ).toContainText("Sol High Fast");
    await page.locator(".nwd-cases button").first().click();
    await expect(page.getByRole("region", { name: "Case 详情" })).toContainText(
      "实验判断，未下单",
    );
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await page.screenshot({
      path: `../../docs/evidence/nwd-development-20261222/ui-${width}.png`,
      fullPage: true,
    });
    expect(errors).toEqual([]);
  });

test("NWD read-only identity cannot change configuration", async ({ page }) => {
  await page.goto("/tests/browser/nwd.html?readonly");
  await expect(
    page.getByRole("button", { name: "启用", exact: true }),
  ).toBeDisabled();
  await expect(
    page.getByRole("combobox", { name: "W3 服务档位" }),
  ).toBeDisabled();
});
