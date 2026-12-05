import { expect, test } from "@playwright/test";

import { choose, numberInput, resetDraft, toggle } from "./helpers";

test.beforeEach(async ({ request }) => {
  await resetDraft(request);
});

test.afterAll(async ({ request }) => {
  await resetDraft(request);
});

test("a short demo run completes and fills the tables", async ({ page }) => {
  await page.goto("/");

  await choose(page, "input", "demo");
  await numberInput(page, "blocks", "1");
  await numberInput(page, "trials", "3");
  await numberInput(page, "countdown_seconds", "0");
  await numberInput(page, "iti", "0.1");
  await toggle(page, "fullscreen", false);
  await toggle(page, "auto_exit", true);
  await choose(page, "reward", "test");

  await page.getByRole("button", { name: "启动实验" }).click();

  // Startup step 1 locks the run; with no LSL stream enabled step 2 is
  // skipped, and the paradigm waits for 进入范式 before opening its window.
  const enter = page.getByRole("button", { name: "进入范式" });
  await expect(enter).toBeVisible();
  await expect(page.getByRole("button", { name: "开启 LSL" })).toHaveCount(0);
  // No stream was opened: nothing may claim that LSL is ready.
  await expect(page.locator(".n-tag", { hasText: "等待进入范式" })).toBeVisible();
  await expect(page.getByText("LSL 已就绪")).toHaveCount(0);
  await expect(page.locator("[data-step=waited]")).toContainText("已等待");
  await enter.click();
  await expect(enter).toHaveCount(0);

  // Parameters lock while the session runs.
  await expect(page.getByRole("button", { name: "中止" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "启动实验" })).toBeDisabled();
  await expect(page.locator("[data-field=trials] input")).toBeDisabled();
  await expect(page.locator(".progress")).toContainText("/ 3");

  // Three demo trials finish by themselves; the KPI card then shows 3 hits.
  await expect(page.locator('[data-kpi="命中"] .value')).toHaveText("3", {
    timeout: 60_000,
  });
  await expect(page.locator('[data-kpi="已模拟发放奖励"] .value')).toHaveText("3");
  await expect(page.locator("table tbody tr").first()).toBeVisible();
  // The neutral start banner must disappear once the session is running.
  await expect(page.locator(".n-alert.msg")).toHaveCount(0);

  // The run goes back to idle on its own (auto-exit) and unlocks the form.
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled({ timeout: 60_000 });
  await expect(page.locator(".device[data-device=reward] .status")).toContainText("模拟");

  // The run became the draft: its values are kept with their web source.
  await expect(page.locator("[data-field=trials] input")).toHaveValue("3");
  await expect(page.locator("[data-field=trials] .source")).toHaveText("WebUI");
  const session = page.locator(".n-card", { hasText: "会话信息" });
  await expect(session).toContainText("1 × 3");
  await expect(session).toContainText("模拟（仅记录）");

  // The finished run is listed in the history card with its snapshot.
  const history = page.locator(".n-card", { hasText: "历史运行" });
  await expect(history.locator("table tbody tr")).toHaveCount(1);
  await expect(history.locator("table tbody tr")).toContainText("完成");
  const link = history.getByRole("link", { name: "下载配置" });
  const href = await link.getAttribute("href");
  expect(href).toMatch(/^\/api\/runs\/\d+\/session-config$/);
  const snapshot = await page.request.get(href!);
  expect(snapshot.ok()).toBe(true);
  expect(snapshot.headers()["content-disposition"]).toContain("session-config.toml");
  expect(await snapshot.text()).toContain("trials = 3");

  // The panel computes the block BPS itself; it must agree with the server.
  const bpsText = await page.locator('[data-kpi="本 block BPS"] .value').textContent();
  const bps = Number(bpsText);
  const state = await page.evaluate(async () => (await fetch("/api/state")).json());
  expect(bps).toBeGreaterThan(0);
  expect(Math.abs(bps - state.state.block_bps)).toBeLessThan(0.05);
});

test("a rejected start keeps the form usable and shows the error", async ({ page }) => {
  await page.route("**/api/start", (route) =>
    route.fulfill({
      status: 400,
      contentType: "application/json",
      body: JSON.stringify({ error: "trials: must be >= 1, got 0", field: "trials" }),
    }),
  );

  await page.goto("/");
  await page.getByRole("button", { name: "启动实验" }).click();

  await expect(page.locator(".n-alert")).toContainText("trials: must be >= 1");
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled();
  await expect(page.locator("[data-field=trials] input")).toBeEnabled();
  await expect(page.locator("[data-field=trials] .n-form-item-blank--error")).toHaveCount(1);
});

test("the LSL state stream opens on 开启 LSL, before the paradigm, and an abort there ends the run", async ({
  page,
}) => {
  await page.goto("/");
  await toggle(page, "lsl_state", true);
  await page.getByRole("button", { name: "启动实验" }).click();

  // Step 1: locked.  The state stream is not open yet.
  const open = page.getByRole("button", { name: "开启 LSL" });
  await expect(open).toBeVisible();
  await expect(page.getByRole("button", { name: "进入范式" })).toHaveCount(0);
  await expect(page.locator("[data-lsl=status]")).toContainText("等待“开启 LSL”");

  // Step 2: the stream is published; the paradigm still waits.  It follows the
  // locked configuration, so the card offers no switch.
  await open.click();
  await expect(page.getByRole("button", { name: "进入范式" })).toBeVisible();
  await expect(page.locator("[data-lsl=status]")).toContainText("发布中 E2EState");
  await expect(page.locator(".n-tag", { hasText: "LSL 已就绪" })).toBeVisible();
  const card = page.locator(".n-card", { hasText: "LSL 状态流（供其他 LSL 客户端读取）" });
  await expect(card.getByRole("button")).toHaveCount(0);

  // Aborting at the gate ends the run without opening the paradigm window.
  await page.getByRole("button", { name: "中止" }).click();
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled({ timeout: 20_000 });
  const history = page.locator(".n-card", { hasText: "历史运行" });
  await expect(history.locator("table tbody tr").first()).toContainText("中止");
  await expect(page.locator("[data-lsl=status]")).toContainText("空闲");
});

test("entering without an LSL client asks first, so a double click on 开启 LSL cannot enter", async ({
  page,
  request,
}) => {
  await page.goto("/");
  await toggle(page, "lsl_state", true);
  await choose(page, "reward", "test");
  await page.getByRole("button", { name: "启动实验" }).click();
  const open = page.getByRole("button", { name: "开启 LSL" });
  await expect(open).toBeVisible();

  // A human-speed double click: the second click lands where "进入范式"
  // appears a moment later.  No recorder can have connected that fast.
  const box = (await open.boundingBox())!;
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await page.waitForTimeout(150);
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);

  const confirm = page.getByText("暂无客户端连接状态流");
  await expect(confirm).toBeVisible();
  const state = async () => (await (await request.get("/api/state")).json()).state;
  expect((await state()).await).toBe("paradigm"); // still waiting at step 3
  await expect(page.locator(".n-alert", { hasText: "操作失败" })).toHaveCount(0);

  // Cancelling keeps the run waiting; confirming enters.
  await page.getByRole("button", { name: "取消" }).click();
  await expect(confirm).toBeHidden();
  const enter = page.getByRole("button", { name: "进入范式" });
  await expect(enter).toBeVisible();
  await enter.click();
  await expect(confirm).toBeVisible();
  await page.getByRole("button", { name: "仍要进入" }).click();
  await expect(enter).toHaveCount(0);
  await expect.poll(async () => (await state()).await ?? null).toBeNull();
  expect((await state()).phase).not.toBe("ready");

  await request.post("/api/stop");
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled({ timeout: 30_000 });
});
