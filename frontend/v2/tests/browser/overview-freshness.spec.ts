import { expect, test } from "@playwright/test";

type Fixture = {
  revision: number;
  requests: { name: string; view: string | null }[];
};
const fixture = () =>
  (window as unknown as { freshnessFixture: Fixture }).freshnessFixture;

for (const width of [1262, 1559]) {
  test(`visible overview refreshes counts and latest messages under one new view at ${width}px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 1000 });
    await page.clock.install();
    await page.goto("/tests/browser/overview-freshness.html");
    const count = page
      .locator(".metric-card")
      .filter({ hasText: "当日消息" })
      .locator(".metric-value");
    await expect(count).toHaveText("75条");
    const row = page
      .locator("tr")
      .filter({ has: page.getByText("MU", { exact: true }) });
    await expect(row).toContainText("03:56");
    await page.evaluate(() => {
      (
        window as unknown as { freshnessFixture: Fixture }
      ).freshnessFixture.revision = 1;
    });
    await page.clock.fastForward(59_000);
    await expect(count).toHaveText("75条");
    await page.clock.fastForward(1_000);
    await expect(count).toHaveText("82条");
    await expect(row).toContainText("04:18");
    const reads = await page.evaluate(fixture).then((s) => s.requests);
    const views = reads.filter((r) => r.name === "Metrics").map((r) => r.view);
    expect(new Set(views).size).toBe(2);
    expect(reads.filter((r) => r.name === "Tickers").at(-1)?.view).toBe(
      views.at(-1),
    );
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await page.getByRole("button", { name: "刷新 Overview", exact: true }).click();
    await expect
      .poll(() =>
        page
          .evaluate(fixture)
          .then((s) => s.requests.filter((r) => r.name === "Metrics").length),
      )
      .toBe(3);
    await page.screenshot({
      path: `test-results/overview-freshness-${width}.png`,
    });
  });
}

test("hidden overview stays quiet and refreshes when visible again", async ({
  page,
}) => {
  await page.clock.install();
  await page.goto("/tests/browser/overview-freshness.html");
  const count = page
    .locator(".metric-card")
    .filter({ hasText: "当日消息" })
    .locator(".metric-value");
  await expect(count).toHaveText("75条");
  const before = await page.evaluate(fixture).then((s) => s.requests.length);
  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      value: "hidden",
    });
    (
      window as unknown as { freshnessFixture: Fixture }
    ).freshnessFixture.revision = 1;
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await page.clock.fastForward(180_000);
  expect(await page.evaluate(fixture).then((s) => s.requests.length)).toBe(
    before,
  );
  await page.evaluate(() => {
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      value: "visible",
    });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await expect(count).toHaveText("82条");
});

