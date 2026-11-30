import { expect, test } from "@playwright/test";

import { choose } from "./helpers";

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

test("the performance form submits the rolling mode and labels its live BPS", async ({ page }) => {
  await page.route("**/api/start", (route) =>
    route.fulfill({ status: 200, json: { ok: true } }),
  );

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "运行表现", exact: true })).toBeVisible();
  await choose(page, "bps_mode", "rolling_60s");
  await expect(page.locator("[data-field=bps_mode]")).toContainText("最近 60 秒有效时间");

  const startRequest = page.waitForRequest("**/api/start");
  await page.getByRole("button", { name: "启动实验" }).click();
  expect((await startRequest).postDataJSON()).toMatchObject({ values: { bps_mode: "rolling_60s" } });

  const state = { ...payload.state, bps_mode: "rolling_60s", block_bps: 0.12 };
  await page.route("**/events", (route) =>
    route.fulfill({
      status: 200,
      headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
      body: `data: ${JSON.stringify({ ...payload, state })}\n\n`,
    }),
  );
  await page.reload();

  const card = page.locator('[data-kpi="本 block BPS"]');
  await expect(card).toContainText("最近 60 秒 BPS");
  await expect(card.locator(".value")).toHaveText("0.12");
  await expect(page.locator(".progress .meta")).toContainText("最近 60 秒");
});
