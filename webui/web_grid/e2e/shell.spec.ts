import { expect, test } from "@playwright/test";

import { choose } from "./helpers";

test.describe("control panel shell", () => {
  test("renders the parameter form from the server schema", async ({ page }) => {
    await page.goto("/");

    await expect(page).toHaveTitle(/BCI MI/);
    await expect(page.getByRole("heading", { name: "BCI MI 控制台" })).toBeVisible();
    await expect(page.locator(".bar .paradigm")).toContainText("BCI Web-Grid");
    await expect(page.locator(".bar .paradigm")).toContainText("web_grid");
    await expect(page.locator(".bar .n-tag", { hasText: "已连接" })).toBeVisible();

    // 30 inline fields; device-specific fields live in the "输入设备" dialog.
    await expect(page.locator("form [data-field]")).toHaveCount(30);
    for (const group of ["会话", "实验设计", "任务", "奖励设备", "奖励策略", "输入", "显示", "标记"]) {
      await expect(page.locator(".group-title", { hasText: group })).toBeVisible();
    }

    await expect(page.locator("[data-field=subject] input")).toHaveValue("e2e-cli");
    await expect(page.locator("[data-field=blocks] input")).toHaveValue(/\d+/);
    await expect(
      page.locator("[data-field=clamp_cursor_to_grid] .n-switch"),
    ).toBeVisible();
  });

  test("input device dialog only shows the selected mode's fields", async ({ page }) => {
    await page.goto("/");

    await choose(page, "input", "joystick");
    await page.getByRole("button", { name: "配置…" }).click();
    await expect(page.getByText("配置串口摇杆")).toBeVisible();
    await expect(page.getByText("波特率", { exact: true })).toBeVisible();
    await expect(page.getByText("反馈时长 (s)", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "取消" }).click();

    await choose(page, "input", "lsl");
    await page.getByRole("button", { name: "配置…" }).click();
    await expect(page.getByText("配置LSL 控制流")).toBeVisible();
    await expect(page.getByText("控制流名称", { exact: true })).toBeVisible();
    await expect(page.getByText("反馈时长 (s)", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "取消" }).click();
  });

  test("editing the joystick dialog updates the device summary", async ({ page }) => {
    await page.goto("/");

    await choose(page, "input", "joystick");
    await page.getByRole("button", { name: "配置…" }).click();
    const dialog = page.locator(".n-modal");
    await dialog.locator("input").first().fill("COM9");
    await page.getByRole("button", { name: "确定" }).click();
    await expect(page.locator(".device[data-device=input] .status")).toContainText(
      "COM9",
    );
  });

  test("joystick feedback duration must be positive", async ({ page }) => {
    await page.goto("/");
    await choose(page, "input", "joystick");
    await page
      .locator(".device[data-device=input]")
      .getByRole("button", { name: "配置…" })
      .click();
    const dialog = page.locator(".n-modal");
    await dialog
      .locator("[data-field=joystick_feedback_duration] input")
      .fill("");
    await page.getByRole("button", { name: "确定" }).click();
    await expect(dialog).toContainText("反馈时长必须大于 0");
    await page.getByRole("button", { name: "取消" }).click();
  });

  test("dialog values are sent with the start request", async ({ page }) => {
    let payload: Record<string, unknown> = {};
    await page.route("**/api/start", async (route) => {
      payload = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 400,
        contentType: "application/json",
        body: JSON.stringify({ error: "intentional stop" }),
      });
    });

    await page.goto("/");
    await choose(page, "input", "joystick");
    await page.getByRole("button", { name: "配置…" }).click();
    await page.locator(".n-modal input").first().fill("COM9");
    await page.getByRole("button", { name: "确定" }).click();
    await page.getByRole("button", { name: "启动实验" }).click();

    await expect(page.locator(".n-alert")).toContainText("intentional stop");
    expect(payload.input).toBe("joystick");
    expect(payload.joystick_port).toBe("COM9");
    expect(payload.joystick_feedback_duration).toBe(2);
  });

  test("the LSL dialog requires both stream name and type", async ({ page }) => {
    await page.goto("/");

    await choose(page, "input", "lsl");
    await page.getByRole("button", { name: "配置…" }).click();
    const inputs = page.locator(".n-modal input");
    await inputs.nth(0).fill("");
    await page.getByRole("button", { name: "确定" }).click();
    await expect(page.locator(".n-modal")).toContainText(
      "控制流名称和类型都必须填写",
    );

    await inputs.nth(0).fill("BcimiVelocity");
    await page.getByRole("button", { name: "确定" }).click();
    await expect(page.locator(".device[data-device=input] .status")).toContainText(
      "BcimiVelocity",
    );
  });

  test("config form shows startup source and resets to it", async ({ page }) => {
    await page.goto("/");

    const subject = page.locator('[data-field="subject"]');
    await page.locator('[data-action="reset"]').click();
    await expect(subject.locator("input")).toHaveValue("e2e-cli");
    await expect(subject.locator(".source")).toHaveText("CLI");

    await subject.locator("input").fill("e2e-web");
    await expect(subject.locator(".source")).toHaveText("WebUI");

    await page.locator('[data-action="reset"]').click();
    await expect(subject.locator("input")).toHaveValue("e2e-cli");
    await expect(subject.locator(".source")).toHaveText("CLI");
  });

  test("source badges name the device config file", async ({ page }) => {
    await page.goto("/");

    const lslField = page.locator('[data-field="lsl"]');
    await expect(lslField.locator(".source")).toHaveText("设备配置");
    await expect(lslField.locator(".source")).toHaveAttribute(
      "title",
      /device\.toml/,
    );

    await choose(page, "input", "joystick");
    await page.getByRole("button", { name: "配置…" }).click();
    const port = page.locator('.n-modal [data-field="joystick_port"]');
    await expect(port.locator(".source")).toHaveText("设备配置");
    await expect(port.locator(".source")).toHaveAttribute(
      "title",
      /device\.toml/,
    );
  });

  test("LSL state card starts from the configured stream and rate", async ({ page }) => {
    await page.goto("/");

    await expect(page.locator('[data-lsl="stream"] input')).toHaveValue("E2EState");
    await expect(page.locator('[data-lsl="rate"] input')).toHaveValue("25");
  });

  test("shows the monitoring and hardware cards", async ({ page }) => {
    await page.goto("/");

    for (const title of [
      "实验参数",
      "实时网格",
      "会话信息",
      "LSL 状态流（供其他 LSL 客户端读取）",
      "进度",
      "本次运行表现",
      "Block 结果",
      "最近 trial",
      "历史运行",
      "日志",
    ]) {
      await expect(page.getByText(title, { exact: true }).first()).toBeVisible();
    }

    // The device line follows the delivery mode; switch back to serial so the
    // assertion does not depend on the previous test.
    await choose(page, "reward", "serial");
    await expect(page.locator(".device[data-device=reward] .status")).toContainText("运行时打开");
    await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled();
    await expect(page.getByRole("button", { name: "中止" })).toBeDisabled();
  });

});
