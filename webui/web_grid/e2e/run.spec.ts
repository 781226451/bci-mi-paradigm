import { expect, test } from "@playwright/test";

import { choose, numberInput, resetDraft, stopCurrentRun, toggle } from "./helpers";

test.beforeEach(async ({ request }) => {
  await resetDraft(request);
});

test.afterEach(async ({ request }) => {
  // A failed test must not leave its run going: the next one could not start.
  await stopCurrentRun(request);
  await expect
    .poll(async () => (await (await request.get("/api/state")).json()).status, { timeout: 60_000 })
    .toBe("idle");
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
  expect(href).toMatch(/^\/api\/runs\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\/session-config$/);
  const snapshot = await page.request.get(href!);
  expect(snapshot.ok()).toBe(true);
  expect(snapshot.headers()["content-disposition"]).toContain("session-config.toml");
  expect(await snapshot.text()).toContain("trials = 3");

  // The panel computes the block BPS itself; it must agree with the server.
  const bpsText = await page.locator('[data-kpi="本 block BPS"] .value').textContent();
  const bps = Number(bpsText);
  const state = await page.evaluate(async () => (await fetch("/api/state")).json());
  expect(bps).toBeGreaterThan(0);
  expect(Math.abs(bps - state.metrics.block_bps)).toBeLessThan(0.05);
});

test("中止 on the end screen releases it and keeps the run finished", async ({ page, request }) => {
  await page.goto("/");

  await choose(page, "input", "demo");
  await numberInput(page, "blocks", "1");
  await numberInput(page, "trials", "3");
  await numberInput(page, "countdown_seconds", "0");
  await numberInput(page, "iti", "0.1");
  await toggle(page, "fullscreen", false);
  await toggle(page, "auto_exit", false);
  await choose(page, "reward", "test");

  await page.getByRole("button", { name: "启动实验" }).click();
  const enter = page.getByRole("button", { name: "进入范式" });
  await enter.click();
  await expect(enter).toHaveCount(0);

  // The demo finishes its trials and the end screen then waits: without
  // auto-exit and with no button on the demo source, only the experimenter
  // can leave it.
  await expect(page.locator('[data-kpi="命中"] .value')).toHaveText("3", { timeout: 60_000 });
  const state = async () => (await request.get("/api/state")).json();
  await expect.poll(async () => (await state()).outcome, { timeout: 30_000 }).toBe("finished");
  await page.waitForTimeout(3_000); // longer than the 2.5 s auto-exit delay
  const held = await state();
  expect(held.status).toBe("finishing");
  expect(held.state.phase).toBe("done");
  await expect(page.locator(".n-tag", { hasText: "收尾中" })).toBeVisible();

  // 中止 stays available on the end screen and only releases it.
  const stop = page.getByRole("button", { name: "中止" });
  await expect(stop).toBeEnabled();
  await stop.click();
  await expect(page.locator(".n-alert.msg")).toContainText("已请求关闭结束画面");
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled({ timeout: 30_000 });

  // The outcome sealed before the stop is kept: the run is finished, not aborted.
  const ended = await state();
  expect(ended.status).toBe("idle");
  expect(ended.outcome).toBe("finished");
  const run = ended.runs.find((item: { run_id: string }) => item.run_id === held.run_id);
  expect(run.status).toBe("finished");
  await expect(page.locator(".n-tag", { hasText: "已结束" })).toBeVisible();
  const history = page.locator(".n-card", { hasText: "历史运行" });
  await expect(history.locator("table tbody tr").first()).toContainText("完成");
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
  const state = page.locator("[data-lsl=status]");
  const cursor = page.locator("[data-lsl=cursor]");
  await expect(state).toContainText("E2EState");
  await expect(state).toContainText("发布中");
  await expect(cursor).toContainText("BcimiCursor");
  await expect(cursor).toContainText("发布中");
  await expect(cursor).toContainText("已推送 0 条");
  await expect(page.locator(".n-tag", { hasText: "LSL 已就绪" })).toBeVisible();
  const card = page.locator(".n-card", { hasText: "LSL 数据流" });
  await expect(card.getByRole("button")).toHaveCount(0);

  // Aborting at the gate ends the run without opening the paradigm window.
  await page.getByRole("button", { name: "中止" }).click();
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled({ timeout: 20_000 });
  const history = page.locator(".n-card", { hasText: "历史运行" });
  await expect(history.locator("table tbody tr").first()).toContainText("中止");
  await expect(state).toContainText("下次运行时打开");
  await expect(cursor).toContainText("下次运行时打开");
});

for (const gapMs of [5, 150]) {
  test(`a double click on 开启 LSL (${gapMs} ms apart) neither enters nor aborts; entering without a client asks first`, async ({
  page,
  request,
}) => {
  await page.goto("/");
  await toggle(page, "lsl_state", true);
  await choose(page, "reward", "test");
  await page.getByRole("button", { name: "启动实验" }).click();
  const open = page.getByRole("button", { name: "开启 LSL" });
  await expect(open).toBeVisible();

  // A human-speed double click.  Depending on how fast the stream is created,
  // the second click either lands on "进入范式", which has appeared in the
  // same place (no recorder can have connected that fast, so it only asks),
  // or on the still-loading "开启 LSL" or the gap between the two buttons,
  // which ignore it.  Both are right; neither may enter or report an error.
  const box = (await open.boundingBox())!;
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await page.waitForTimeout(gapMs);
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);

  const startup = async () => (await (await request.get("/api/state")).json()).startup;
  const confirm = page.getByText("暂无客户端连接状态流");
  const enter = page.getByRole("button", { name: "进入范式" });
  await expect.poll(async () => (await startup()).await).toBe("paradigm"); // step 2 passed once
  await expect(enter).toBeVisible();
  await page.waitForTimeout(300); // time for a dialog opened by the second click to show
  expect((await startup()).await).toBe("paradigm"); // still waiting at step 3: not entered
  await expect(page.locator(".n-alert", { hasText: "操作失败" })).toHaveCount(0);
  if (!(await confirm.isVisible())) {
    await enter.click(); // the second click was ignored: ask by hand
  }
  await expect(confirm).toBeVisible();

  // Cancelling keeps the run waiting; confirming enters.
  await page.getByRole("button", { name: "取消" }).click();
  await expect(confirm).toBeHidden();
  await expect(enter).toBeVisible();
  expect((await startup()).await).toBe("paradigm");
  await enter.click();
  await expect(confirm).toBeVisible();
  await page.getByRole("button", { name: "仍要进入" }).click();
  await expect(enter).toHaveCount(0);
  await expect.poll(async () => (await startup()).await ?? null).toBeNull();
  expect((await startup()).phase).not.toBe("ready");

  await stopCurrentRun(request);
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled({ timeout: 30_000 });
});
}

test("中止 stays in place while the startup step buttons come and go", async ({ page, request }) => {
  await page.goto("/");
  await toggle(page, "lsl_state", true);
  await choose(page, "reward", "test");
  await page.getByRole("button", { name: "启动实验" }).click();
  const open = page.getByRole("button", { name: "开启 LSL" });
  await expect(open).toBeVisible();

  // Every offset "中止" takes within its toolbar row (sampled every 2 ms) until
  // the step change is over: "进入范式" has appeared (step 2) or gone (step 3),
  // plus 300 ms, at most 5 s - the whole transition, however long it takes.
  // Relative to the row: the whole page may shift a few pixels when the
  // scrollbar comes or goes (a dialog, new content), which moves the step
  // buttons with it and cannot put "中止" under the cursor.
  const watchStop = (until: "enter shown" | "enter gone") =>
    page.evaluate(
      (mode) =>
        new Promise<number[]>((resolve) => {
          const stop = document.querySelector("[data-action=stop]")!;
          const seen = new Set<number>();
          const start = performance.now();
          let doneAt: number | null = null;
          const tick = () => {
            const row = stop.parentElement!.getBoundingClientRect().left;
            seen.add(Math.round(stop.getBoundingClientRect().left - row));
            const now = performance.now();
            const shown = document.querySelector("[data-step=paradigm]") !== null;
            if (doneAt === null && (mode === "enter shown" ? shown : !shown)) doneAt = now;
            if ((doneAt !== null && now - doneAt >= 300) || now - start >= 5000) {
              resolve([...seen]);
            } else {
              setTimeout(tick, 2);
            }
          };
          tick();
        }),
      until,
    );
  // Wait until it has settled: "启动实验" shrinks as its loading icon fades out
  // after the start, which moves everything after it a few pixels.
  const stopLeft = () =>
    page.evaluate(() => {
      const stop = document.querySelector("[data-action=stop]")!;
      return Math.round(
        stop.getBoundingClientRect().left - stop.parentElement!.getBoundingClientRect().left,
      );
    });
  let left = await stopLeft();
  for (let check = 0; check < 20; check += 1) {
    await page.waitForTimeout(300); // two readings 300 ms apart must agree
    const now = await stopLeft();
    if (now === left) break;
    left = now;
  }

  // Step 2: "开启 LSL" goes, "进入范式" comes a moment later.
  let sampling = watchStop("enter shown");
  await open.click();
  expect(await sampling).toEqual([left]);
  const enter = page.getByRole("button", { name: "进入范式" });
  await expect(enter).toBeVisible();

  // Step 3: entering removes the step button for the rest of the run.
  await enter.click();
  await expect(page.getByText("暂无客户端连接状态流")).toBeVisible();
  sampling = watchStop("enter gone");
  await page.getByRole("button", { name: "仍要进入" }).click();
  expect(await sampling).toEqual([left]);
  await expect(enter).toHaveCount(0);

  await stopCurrentRun(request);
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled({ timeout: 30_000 });
});

test("a double click on 进入范式 with no LSL client keeps the confirmation open", async ({
  page,
  request,
}) => {
  await page.goto("/");
  await toggle(page, "lsl_state", true);
  await choose(page, "reward", "test");
  await page.getByRole("button", { name: "启动实验" }).click();
  await page.getByRole("button", { name: "开启 LSL" }).click();
  const enter = page.getByRole("button", { name: "进入范式" });
  await expect(enter).toBeVisible();

  // The second click lands outside the dialog the first one opened: that must
  // not close it (it used to flash and vanish), and nothing may enter.
  const box = (await enter.boundingBox())!;
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await page.waitForTimeout(150);
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  const confirm = page.getByText("暂无客户端连接状态流");
  await page.waitForTimeout(400);
  await expect(confirm).toBeVisible();
  const startup = async () => (await (await request.get("/api/state")).json()).startup;
  expect((await startup()).await).toBe("paradigm");

  // Esc still closes it, and the run keeps waiting at step 3.
  await page.keyboard.press("Escape");
  await expect(confirm).toBeHidden();
  expect((await startup()).await).toBe("paradigm");
  await expect(enter).toBeVisible();
});
