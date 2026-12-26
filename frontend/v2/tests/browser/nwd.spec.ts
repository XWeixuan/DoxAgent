import { expect, test } from "@playwright/test";

test("NWD distinguishes provider and publisher clocks", async ({ page }) => {
  await page.goto("/tests/browser/nwd.html");
  const drawer = page.getByRole("dialog", { name: "NWD 研判明细" });
  await page
    .getByRole("button", { name: "Micron announces conference appearance" })
    .click();
  await expect(drawer).toContainText("供应商时间");
  await expect(drawer).toContainText("分钟精度");
  await page.keyboard.press("Escape");
  await page
    .getByRole("button", { name: "Micron announces new supply agreement" })
    .click();
  await expect(drawer).toContainText("公开时间");
});

for (const width of [1262, 1559])
  test(`NWD KPI and V2 drawer ${width}`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    await page.goto("/tests/browser/nwd.html");
    await expect(
      page.getByRole("region", { name: "NWD 累计指标" }),
    ).toContainText("127");
    await expect(page.locator(".business-metrics article")).toHaveCount(6);
    await expect(
      page.getByRole("region", { name: "NWD 累计指标" }),
    ).toContainText("20.2%");
    await expect(
      page.locator(".metric-comparisons span[title]"),
    ).toHaveAttribute("title", /W4N PASS/);
    await page.screenshot({
      path: `../../docs/evidence/nwd-ui-20261223/page-${width}.png`,
      fullPage: true,
    });
    await page
      .getByRole("button", {
        name: "Micron announces new supply agreement",
        exact: true,
      })
      .click();
    const drawer = page.getByRole("dialog", { name: "NWD 研判明细" });
    await expect(drawer).toContainText("实验判断，未下单");
    await expect(drawer).toContainText("Synthetic full article");
    await expect(drawer).toContainText("原有认识");
    await expect(drawer).toContainText("本次修订");
    const box = await drawer.boundingBox();
    expect(box!.x + box!.width).toBeLessThanOrEqual(width);
    expect(box!.width).toBeGreaterThan(600);
    expect(
      (await drawer.locator(".nwd-facts > div").first().boundingBox())!.width,
    ).toBeGreaterThan(250);
    await page.screenshot({
      path: `../../docs/evidence/nwd-ui-20261223/drawer-${width}.png`,
      fullPage: true,
    });
    await page.keyboard.press("Escape");
    await expect(drawer).not.toBeVisible();
    await expect(
      page.getByRole("button", {
        name: "Micron announces new supply agreement",
        exact: true,
      }),
    ).toBeFocused();
    await page
      .getByRole("button", {
        name: "Micron announces conference appearance",
        exact: true,
      })
      .click();
    await expect(drawer).toContainText("W4N 已筛除，未进入 W3");
    await page.getByRole("button", { name: "关闭", exact: true }).click();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    expect(errors).toEqual([]);
  });

test("NWD has no polling or prefetched details and manual refresh stays bounded", async ({
  page,
}) => {
  await page.clock.install();
  await page.goto("/tests/browser/nwd.html");
  const reads = () =>
    page.evaluate(
      () =>
        (
          window as unknown as {
            nwdReads: { status: number; detail: number; writes: number };
          }
        ).nwdReads,
    );
  await expect.poll(async () => (await reads()).status).toBe(1);
  expect((await reads()).detail).toBe(0);
  await page.clock.fastForward(120_000);
  expect((await reads()).status).toBe(1);
  expect((await reads()).detail).toBe(0);
  await page.getByRole("button", { name: "刷新", exact: true }).click();
  await expect.poll(async () => (await reads()).status).toBe(2);
  await page.locator(".nwd-cases button").first().click();
  await expect(page.getByRole("dialog")).toContainText("实验判断，未下单");
  expect((await reads()).detail).toBe(1);
  await page
    .getByRole("dialog")
    .getByRole("button", { name: "刷新", exact: true })
    .click();
  await expect.poll(async () => (await reads()).detail).toBe(2);
  await page.clock.fastForward(120_000);
  expect((await reads()).detail).toBe(2);
  expect((await reads()).writes).toBe(0);
});

test("NWD readonly controls and detail failure remain explicit", async ({
  page,
}) => {
  await page.goto("/tests/browser/nwd.html?readonly&detail-error");
  await expect(
    page.getByRole("button", { name: "启用", exact: true }),
  ).toBeDisabled();
  await expect(page.getByRole("combobox", { name: "时效模式" })).toBeDisabled();
  await page.locator(".nwd-cases button").first().click();
  await expect(page.getByRole("dialog")).toContainText("数据正在更新");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
});

test("NWD controls update only the status query", async ({ page }) => {
  await page.goto("/tests/browser/nwd.html");
  await page.getByRole("combobox", { name: "时效模式" }).click();
  await page.getByRole("option", { name: "测试 · 90 秒", exact: true }).click();
  await page.getByRole("combobox", { name: "W3 服务档位" }).click();
  await page
    .getByRole("option", { name: "Sol High Fast", exact: true })
    .click();
  await page.getByRole("button", { name: "启用", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "暂停", exact: true }),
  ).toBeEnabled();
  const reads = await page.evaluate(
    () =>
      (window as unknown as { nwdReads: { detail: number; writes: number } })
        .nwdReads,
  );
  expect(reads.writes).toBe(3);
  expect(reads.detail).toBe(0);
});
