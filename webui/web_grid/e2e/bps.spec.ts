import { expect, test } from "@playwright/test";

import { choose, numberInput } from "./helpers";

// The achieved-bitrate formula clamps the net count at zero, so a block with
// more misclicks than hits reports 0.00 bits/s instead of a negative rate.

const payload = {
  reset: true,
  server_time: Date.now() / 1000,
  status: "running",
  control: true,
  locked: false,
  state: {
    phase: "run",
    block: 1,
    trials_done: 1,
    block_elapsed: 4,
    block_bps: 0,
    config: { blocks: 1, trials: 8, rows: 8, cols: 10, max_seconds: 0, reward: "test", reward_devices: {} },
    grid: { rows: 8, cols: 10, left: 0, top: 0, pitch: 1, line: 1 },
    reward_count: 0,
    reward_total: 0,
  },
  trial_offset: 0,
  trials: [
    {
      block: 1,
      trial: 1,
      cell: "r1c1",
      outcome: "hit",
      rt: 0.5,
      misclicks: 5,
      path_efficiency: null,
    },
  ],
  blocks: [],
  runs: [],
  logs: [],
  lsl: { enabled: false, live: false, running: true, stream: "BcimiState", rate: 10, sent: 0, consumers: 0, error: null },
  reward_device: {
    kind: "test",
    params: {},
    error: null,
    ports: [],
  },
};

test("a negative net count clamps the block BPS to zero", async ({ page }) => {
  await page.route("**/events", (route) =>
    route.fulfill({
      status: 200,
      headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
      body: `data: ${JSON.stringify(payload)}\n\n`,
    }),
  );

  await page.goto("/");

  const value = page.locator('[data-kpi="本 block BPS"] .value');
  await expect(value).toHaveText("0.00");

  const card = page.locator('[data-kpi="本 block BPS"]');
  await expect(card).toHaveAttribute("title", /max\(命中 − 误点, 0\)/);
  await expect(page.locator(".progress .meta")).toContainText("0.00 BPS");
});

test("the compact BPS form submits rolling mode at a narrow viewport", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/start", (route) =>
    route.fulfill({ status: 200, json: { ok: true } }),
  );

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "BPS", exact: true })).toBeVisible();
  const windowField = page.locator("[data-field=bps_window_seconds]");
  const clockField = page.locator("[data-field=bps_rolling_clock]");
  const scopeField = page.locator("[data-field=bps_cumulative_scope]");
  const modeControl = page.locator("[data-field=bps_mode] .n-base-selection");
  await expect(modeControl).toHaveText("Rolling");
  await expect(clockField.locator(".n-base-selection")).toHaveText("Active");
  await expect(windowField.locator("input")).toHaveValue("60");
  await expect(scopeField).toHaveCount(0);

  const bounds = await Promise.all([
    page.locator("[data-field=require_clean_git] .n-switch"),
    modeControl,
    clockField.locator(".n-base-selection"),
    windowField.locator(".n-input-number"),
    page.locator("[data-field=reward] .n-base-selection"),
  ].map((control) => control.boundingBox()));
  const [above, mode, clock, window, below] = bounds;
  if (!above || !mode || !clock || !window || !below) throw new Error("Missing BPS alignment controls");
  for (const control of [above, clock, window, below]) {
    expect(Math.abs(control.x - mode.x)).toBeLessThan(1);
  }
  for (const control of [clock, window, below]) {
    expect(Math.abs(control.width - mode.width)).toBeLessThan(1);
  }

  await modeControl.click();
  const modeOptions = page.locator(".n-base-select-menu").filter({ hasText: "Cumulative" })
    .locator(".n-base-select-option");
  await expect(modeOptions).toHaveText(["Rolling", "Cumulative", "Neuralink"]);
  await modeOptions.filter({ hasText: /^Cumulative$/ }).click();
  await expect(scopeField).toContainText("Block");
  await choose(page, "bps_cumulative_scope", "Session");
  await expect(clockField).toHaveCount(0);
  await expect(windowField).toHaveCount(0);
  await choose(page, "bps_mode", "Rolling");
  await expect(scopeField).toHaveCount(0);
  await expect(clockField).toContainText("Active");
  await clockField.locator(".n-base-selection").click();
  const menu = page.locator(".n-base-select-menu").filter({ hasText: "Clock Time" });
  const options = menu.locator(".n-base-select-option");
  // Click selection (the default) has no dwell period, so the no-dwell clock is not offered.
  await expect(options).toHaveText(["Active", "Clock Time"]);
  await options.filter({ hasText: /^Clock Time$/ }).click();
  await expect(clockField).toContainText("计时");
  await expect(clockField.locator(".n-base-selection-input__content")).toHaveText("Clock Time");
  expect(await clockField.evaluate((field) => field.scrollWidth)).toBeLessThanOrEqual(
    await clockField.evaluate((field) => field.clientWidth),
  );
  await expect(windowField.locator("input")).toHaveValue("60");
  await numberInput(page, "bps_window_seconds", "30");
  await choose(page, "bps_mode", "Neuralink");
  await expect(windowField).toHaveCount(0);
  await expect(clockField).toHaveCount(0);
  await expect(scopeField).toHaveCount(0);
  await choose(page, "bps_mode", "Rolling");
  await expect(windowField.locator("input")).toHaveValue("30");

  const startRequest = page.waitForRequest("**/api/start");
  await page.getByRole("button", { name: "启动实验" }).click();
  expect((await startRequest).postDataJSON()).toMatchObject({ values: { bps_window_seconds: 30, bps_rolling_clock: "wall" } });

  const state = { ...payload.state, bps_mode: "rolling", bps_window_seconds: 30, block_bps: 0.12 };
  await page.route("**/events", (route) =>
    route.fulfill({
      status: 200,
      headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
      body: `data: ${JSON.stringify({ ...payload, state })}\n\n`,
    }),
  );
  await page.reload();

  const card = page.locator('[data-kpi="本 block BPS"]');
  await expect(card).toContainText("Rolling 30s BPS");
  await expect(card.locator(".value")).toHaveText("0.12");
  await expect(page.locator(".progress .meta")).toContainText("Rolling 30s");
});

test("the no-dwell clock is offered only with dwell selection", async ({ page }) => {
  await page.route("**/api/start", (route) =>
    route.fulfill({ status: 200, json: { ok: true } }),
  );
  await page.goto("/");
  const clock = page.locator("[data-field=bps_rolling_clock]");
  const selected = clock.locator(".n-base-selection-input__content");
  const clockOptions = (marker: string) =>
    page.locator(".n-base-select-menu").filter({ hasText: marker }).locator(".n-base-select-option");

  await clock.locator(".n-base-selection").click();
  await expect(clockOptions("Clock Time")).toHaveText(["Active", "Clock Time"]);
  await clockOptions("Clock Time").filter({ hasText: /^Active$/ }).click();

  await choose(page, "selection", "dwell");
  await clock.locator(".n-base-selection").click();
  const dwellOptions = clockOptions("Active (no dwell)");
  await expect(dwellOptions).toHaveText(["Active", "Active (no dwell)", "Clock Time"]);
  await dwellOptions.filter({ hasText: /^Active \(no dwell\)$/ }).click();
  await expect(selected).toHaveText("Active (no dwell)");

  // Going back to click selection resets the clock instead of keeping an option it does not offer.
  await choose(page, "selection", "click");
  await expect(selected).toHaveText("Active");

  const startRequest = page.waitForRequest("**/api/start");
  await page.getByRole("button", { name: "启动实验" }).click();
  const values = ((await startRequest).postDataJSON().values ?? {}) as Record<string, unknown>;
  expect(values.bps_rolling_clock ?? "active").toBe("active");
});
