import { expect, test } from "@playwright/test";

// The centre-out trial table must align each header with its cell:
// 目标 -> cell, 结果 -> outcome, 角度 -> angle. Regression for a swapped
// outcome/angle pair that the old table rendered under the wrong headers.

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
  config: { blocks: 1, trials: 8, target_count: 8, max_seconds: 0, reward: "test", reward_devices: {} },
  progress: { block: 1, trials_done: 1, block_elapsed: 4 },
  metrics: { reward_count: 0, reward_total: 0 },
  state: {
    phase: "run",
  },
  trial_offset: 0,
  trials: [
    {
      block: 1,
      trial: 1,
      cell: "T3",
      angle_deg: 90,
      outcome: "hit",
      rt: 0.5,
      misclicks: 0,
      path_efficiency: 0.91,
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

test("the trial table aligns outcome and angle with their headers", async ({ page }) => {
  await page.route("**/events", (route) =>
    route.fulfill({
      status: 200,
      headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" },
      body: `data: ${JSON.stringify(payload)}\n\n`,
    }),
  );

  await page.goto("/");

  const row = page.locator("tbody tr", { hasText: "T3" });
  await expect(row).toHaveCount(1);
  const cells = row.locator("td");
  await expect(cells.nth(2)).toHaveText("T3");
  await expect(cells.nth(3)).toHaveText("命中");
  await expect(cells.nth(4)).toHaveText("90°");
});
