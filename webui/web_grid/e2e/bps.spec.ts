import { expect, test } from "@playwright/test";

// The achieved-bitrate formula clamps the net count at zero, so a block with
// more misclicks than hits reports 0.00 bits/s instead of a negative rate.

const payload = {
  reset: true,
  server_time: Date.now() / 1000,
  status: "running",
  control: true,
  locked: false,
  run_id: "00000000-0000-4000-8000-000000000001",
  session_id: "e2e",
  version: 1,
  startup: { phase: "entering", await: null, await_since: null, streams_open: true },
  config: { blocks: 1, trials: 8, rows: 8, cols: 10, reward: "test", reward_devices: {} },
  progress: { block: 1, trials_done: 1, block_elapsed: 4 },
  metrics: { reward_count: 0, reward_total: 0, block_bps: 0 },
  state: {
    phase: "run",
    grid: { rows: 8, cols: 10, left: 0, top: 0, pitch: 1, line: 1 },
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
  lsl: { enabled: false, live: false, running: true, streams_open: true, stream: "BcimiState", rate: 10, sent: 0, consumers: 0, error: null },
  reward_device: {
    kind: "test",
    params: {},
    error: null,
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
  const elapsed = page.locator(".progress .row").filter({ hasText: "本 block" }).locator("span").last();
  await expect(elapsed).toHaveText(/^\d+\.\d s$/);
});
