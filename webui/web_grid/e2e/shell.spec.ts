import { expect, test } from "@playwright/test";

import { choose, numberInput } from "./helpers";

test.describe("control panel shell", () => {
  test("restores reward magnitudes and accepts the device's fractional step", async ({ page }) => {
    await page.route("**/api/config", async (route) => {
      const response = await route.fetch();
      const config = await response.json();
      config.values = { ...config.values, reward: "off", reward_magnitude: 0 };
      config.base_values = { ...config.base_values, reward: "serial", reward_magnitude: 180 };
      config.base_sources.reward_magnitude = "config";
      config.base_source_files.reward_magnitude = "experiment.toml";
      const field = (config.schema as { name: string; options?: string[] }[]).find(
        (item) => item.name === "reward",
      );
      if (field) field.options = [...(field.options ?? []), "micro"];
      config.reward_forms.micro = {
        kind: "micro",
        unit: "uL",
        magnitude: {
          label: "奖励强度",
          type: "float",
          min: 0.001,
          max: 1,
          step: 0.001,
          default: 0.002,
        },
        config_fields: [],
      };
      await route.fulfill({ response, json: config });
    });
    await page.route("**/api/start", (route) => route.fulfill({ json: {} }));
    await page.goto("/");

    const field = page.locator("[data-field=reward_magnitude]");
    const magnitude = field.locator("input");
    await choose(page, "reward", "serial");
    await expect(magnitude).toHaveValue("180");
    await choose(page, "reward", "test");
    await expect(magnitude).toHaveValue("180");
    await choose(page, "reward", "off");
    await expect(magnitude).toHaveValue("0");
    await choose(page, "reward", "serial");
    await expect(magnitude).toHaveValue("180");
    await expect(field.locator(".source")).toHaveAttribute("title", /experiment\.toml/);

    await choose(page, "reward", "micro");
    await expect(magnitude).toHaveValue("0.002");
    await magnitude.fill("0.003");
    await magnitude.press("Tab");
    await expect(magnitude).toHaveValue("0.003");
    await magnitude.press("ArrowUp");
    await expect(magnitude).toHaveValue("0.004");
    await choose(page, "reward", "serial");
    await expect(magnitude).toHaveValue("180");
    await choose(page, "reward", "micro");
    await expect(magnitude).toHaveValue("0.004");

    const [request] = await Promise.all([
      page.waitForRequest("**/api/start"),
      page.getByRole("button", { name: "启动实验" }).click(),
    ]);
    expect(request.postDataJSON()).toMatchObject({
      reward: "micro",
      reward_unit: "uL",
      reward_magnitude: 0.004,
    });
  });

  test("device configuration keeps invalid values in the dialog for correction", async ({ page }) => {
    await page.goto("/");
    await numberInput(page, "reward_magnitude", "45");
    const reward = page.locator(".device[data-device=reward]");
    await reward.getByRole("button", { name: "设备配置…" }).click();
    const dialog = page.locator(".n-dialog").filter({ hasText: "serial 设备配置" });
    const field = dialog.locator(".n-form-item").filter({ hasText: "定时 TTL 引脚" });
    const pin = field.locator("input");
    const save = dialog.getByRole("button", { name: "保存" });
    await pin.fill("8.5");
    await pin.press("Tab");
    const [validation] = await Promise.all([
      page.waitForRequest("**/api/reward/config/validate"),
      save.click(),
    ]);
    expect(validation.postDataJSON()).toMatchObject({
      reward: "serial",
      reward_unit: "pulse_ms",
      reward_magnitude: 45,
    });
    await expect(field.getByText("reward_pin must be an integer")).toBeVisible();
    await expect(pin).toHaveValue("8.5");
    await expect(reward.getByText("serial 设备配置已保存", { exact: false })).toHaveCount(0);

    await pin.fill("9");
    await pin.press("Tab");
    await page.route("**/api/reward/config/validate", (route) => route.fulfill({
      status: 400,
      json: { field: "reward_magnitude", error: "Selected device rejects this magnitude" },
    }), { times: 1 });
    await save.click();
    await expect(dialog.getByRole("alert")).toHaveText("Selected device rejects this magnitude");
    await save.click();
    await expect(dialog).toBeHidden();
    await expect(reward.getByText("serial 设备配置已保存", { exact: false })).toBeVisible();
  });

  test("disables reward controls on a read-only panel", async ({ page }) => {
    await page.route("**/api/config", async (route) => {
      const response = await route.fetch();
      const config = await response.json();
      await route.fulfill({ response, json: { ...config, control: false } });
    });
    await page.goto("/");

    const reward = page.locator(".device[data-device=reward]");
    await expect(reward.locator(".status")).toBeVisible();
    await expect(reward.getByRole("button", { name: "设备配置…" })).toBeDisabled();
    await expect(reward.getByRole("button", { name: "测试一次" })).toBeDisabled();
  });

  for (const startupMode of ["test", "off"]) {
    test(`uses the startup serial settings when switching from ${startupMode}`, async ({ page }) => {
      await page.route("**/api/config", async (route) => {
        const response = await route.fetch();
        const config = await response.json();
        await route.fulfill({
          response,
          json: {
            ...config,
            values: { ...config.values, reward: startupMode },
            base_values: { ...config.base_values, reward: startupMode },
            reward_device_config: {},
            base_reward_device_config: {},
          },
        });
      });
      await page.route("**/api/reward/test", (route) =>
        route.fulfill({ json: { status: "dispatched", backend: "serial" } }),
      );
      await page.route("**/api/start", (route) => route.fulfill({ json: {} }));
      await page.goto("/");
      await choose(page, "reward", "serial");

      const reward = page.locator(".device[data-device=reward]");
      await expect(reward.locator(".status")).toContainText("COM_REWARD @ 57600");
      const selfTest = page.waitForRequest("**/api/reward/test");
      await reward.getByRole("button", { name: "测试一次" }).click();
      expect((await selfTest).postDataJSON()).toMatchObject({
        reward: "serial",
        reward_device_config: {},
      });
      const start = page.waitForRequest("**/api/start");
      await page.getByRole("button", { name: "启动实验" }).click();
      expect((await start).postDataJSON()).toMatchObject({
        reward: "serial",
        reward_device_config: {},
      });
    });
  }

  test("restores the serial configuration after switching reward modes", async ({ page }) => {
    await page.route("**/api/reward/test", (route) => {
      const backend = route.request().postDataJSON().reward;
      const status = backend === "test" ? "simulated" : "dispatched";
      return route.fulfill({ json: { status, backend } });
    });
    await page.route("**/api/start", (route) => route.fulfill({ json: {} }));
    await page.goto("/");
    await choose(page, "reward", "test");
    await choose(page, "reward", "serial");
    const reward = page.locator(".device[data-device=reward]");
    await expect(reward.locator(".status")).toContainText("COM_REWARD @ 57600");
    const request = page.waitForRequest("**/api/reward/test");
    await reward.getByRole("button", { name: "测试一次" }).click();
    expect((await request).postDataJSON().reward_device_config).toEqual({});

    await reward.getByRole("button", { name: "设备配置…" }).click();
    const dialog = page.locator(".n-dialog").filter({ hasText: "serial 设备配置" });
    const baud = dialog.locator(".n-form-item").filter({ hasText: "波特率" }).locator("input");
    await baud.fill("38400");
    await baud.press("Tab");
    const pin = dialog.locator(".n-form-item").filter({ hasText: "定时 TTL 引脚" }).locator("input");
    await pin.fill("9");
    await pin.press("Tab");
    await dialog.getByRole("button", { name: "保存" }).click();

    await choose(page, "reward", "off");
    await choose(page, "reward", "serial");
    await expect(reward.locator(".status")).toContainText("COM_REWARD @ 38400");
    const startRequest = page.waitForRequest("**/api/start");
    await page.getByRole("button", { name: "启动实验" }).click();
    expect((await startRequest).postDataJSON().reward_device_config).toEqual({
      reward_baud: 38400,
      reward_pin: 9,
    });

    const magnitude = page.locator("[data-field=reward_magnitude] input");
    await magnitude.fill("125");
    await magnitude.press("Tab");
    await choose(page, "reward", "test");
    const dryRun = page.waitForRequest("**/api/reward/test");
    await reward.getByRole("button", { name: "测试一次" }).click();
    expect((await dryRun).postDataJSON()).toMatchObject({
      reward: "test",
      reward_magnitude: 125,
      reward_device_config: {},
    });
    await expect(reward.getByText("已模拟发放奖励", { exact: true })).toBeVisible();
    await expect(reward.getByRole("button", { name: "设备配置…" })).toHaveCount(0);
  });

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
    await page
      .locator(".device[data-device=input]")
      .getByRole("button", { name: "配置…" })
      .click();
    await expect(page.getByText("配置串口摇杆")).toBeVisible();
    await expect(page.getByText("波特率", { exact: true })).toBeVisible();
    await expect(page.getByText("X 轴反向", { exact: true })).toBeVisible();
    await expect(page.getByText("Y 轴反向", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "取消" }).click();

    await choose(page, "input", "lsl");
    await page
      .locator(".device[data-device=input]")
      .getByRole("button", { name: "配置…" })
      .click();
    await expect(page.getByText("配置LSL 速度流")).toBeVisible();
    await expect(page.getByText("速度流名称", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "取消" }).click();
  });

  test("editing the joystick dialog updates the device summary", async ({ page }) => {
    await page.goto("/");

    await choose(page, "input", "joystick");
    await page
      .locator(".device[data-device=input]")
      .getByRole("button", { name: "配置…" })
      .click();
    const dialog = page.locator(".n-modal");
    await dialog.locator("input").first().fill("COM9");
    await page.getByRole("button", { name: "确定" }).click();
    await expect(page.locator(".device[data-device=input] .status")).toContainText(
      "COM9",
    );
  });

  test("joystick invert toggles are reflected in the summary", async ({ page }) => {
    await page.goto("/");
    await choose(page, "input", "joystick");
    await page.getByRole("button", { name: "配置…", exact: true }).click();
    const dialog = page.locator(".n-modal");
    await dialog.locator("[data-field=joystick_invert_x] .n-switch").click();
    await page.getByRole("button", { name: "确定" }).click();
    await expect(page.locator(".device[data-device=input] .status")).toContainText(
      "X 反向",
    );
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
    await page
      .locator(".device[data-device=input]")
      .getByRole("button", { name: "配置…" })
      .click();
    await page.locator(".n-modal input").first().fill("COM9");
    await page.getByRole("button", { name: "确定" }).click();
    await page.getByRole("button", { name: "启动实验" }).click();

    await expect(page.locator(".n-alert")).toContainText("intentional stop");
    expect(payload.input).toBe("joystick");
    expect(payload.joystick_port).toBe("COM9");
  });

  test("the LSL dialog requires both stream name and type", async ({ page }) => {
    await page.goto("/");

    await choose(page, "input", "lsl");
    await page
      .locator(".device[data-device=input]")
      .getByRole("button", { name: "配置…" })
      .click();
    const inputs = page.locator(".n-modal input");
    await inputs.nth(0).fill("");
    await page.getByRole("button", { name: "确定" }).click();
    await expect(page.locator(".n-modal")).toContainText(
      "速度流名称和类型都必须填写",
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
    await page
      .locator(".device[data-device=input]")
      .getByRole("button", { name: "配置…" })
      .click();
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

  test("serial uses the generic device config dialog", async ({ page }) => {
    await page.goto("/");
    await choose(page, "reward", "serial");
    await page
      .locator(".device[data-device=reward]")
      .getByRole("button", { name: "设备配置…" })
      .click();
    const dialog = page.locator(".n-dialog").filter({ hasText: "serial 设备配置" });
    await expect(dialog.getByText("串口", { exact: true })).toBeVisible();
    await expect(dialog.getByText("波特率", { exact: true })).toBeVisible();
    await expect(dialog.getByText("定时 TTL 引脚", { exact: true })).toBeVisible();
    await dialog.getByRole("button", { name: "取消" }).click();
  });

  test("a non-serial reward device has no serial controls", async ({ page }) => {
    await page.route("**/api/reward/config/validate", async (route) => {
      const { reward_device_config } = route.request().postDataJSON();
      await route.fulfill({ json: { reward_device_config } });
    });
    await page.route("**/api/config", async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      const field = (json.schema as { name: string; options?: string[] }[]).find(
        (item) => item.name === "reward",
      );
      if (field) {
        field.options = Array.from(new Set([...(field.options ?? []), "pellet"]));
      }
      json.reward_devices = {
        ...(json.reward_devices ?? {}),
        pellet: {
          kind: "pellet",
          unit: "pellet",
          min_magnitude: 1,
          max_magnitude: 10,
          supports_ack: true,
          async_delivery: false,
          config_fields: [],
        },
      };
      json.reward_forms = {
        ...(json.reward_forms ?? {}),
        pellet: {
          kind: "pellet",
          unit: "pellet",
          magnitude: {
            label: "奖励强度",
            type: "float",
            min: 1,
            max: 10,
            step: 1,
            default: 1,
          },
          config_fields: [
            {
              name: "pellet_port",
              label: "颗粒机串口",
              type: "text",
              default: "COM3",
            },
            {
              name: "pellet_timeout_ms",
              label: "ACK 超时",
              type: "int",
              default: 1000,
              min: 100,
              max: 5000,
            },
          ],
        },
      };
      await route.fulfill({ response, json });
    });
    await page.goto("/");
    await choose(page, "reward", "pellet");
    await expect(
      page.locator(".device[data-device=reward] .status"),
    ).toContainText("pellet");
    await expect(page.locator("[data-field=reward_unit]")).toContainText("pellet");
    await expect(
      page.locator("[data-field=reward_magnitude] input"),
    ).toHaveValue("1");
    await expect(page.getByRole("button", { name: "奖励串口…" })).toHaveCount(0);
    await page.getByRole("button", { name: "设备配置…" }).click();
    const dialog = page.locator(".n-dialog").filter({ hasText: "pellet 设备配置" });
    await expect(dialog.getByText("颗粒机串口")).toBeVisible();
    await expect(dialog.getByText("ACK 超时")).toBeVisible();
    await dialog.locator("input").nth(0).fill("COM9");
    await dialog.locator("input").nth(1).fill("1500");
    await dialog.getByRole("button", { name: "保存" }).click();
    await expect(page.getByText("pellet 设备配置已保存")).toBeVisible();

    let startBody: Record<string, unknown> | null = null;
    await page.route("**/api/start", async (route) => {
      startBody = JSON.parse(route.request().postData() ?? "{}") as Record<
        string,
        unknown
      >;
      await route.fulfill({ json: { ok: true, config: {} } });
    });
    await page.getByRole("button", { name: "启动实验" }).click();
    await expect
      .poll(() => startBody?.reward_device_config)
      .toMatchObject({ pellet_port: "COM9", pellet_timeout_ms: 1500 });

    // Switching back to serial restores its previous magnitude.
    await choose(page, "reward", "serial");
    await expect(page.locator("[data-field=reward_unit]")).toContainText("pulse_ms");
    await expect(
      page.locator("[data-field=reward_magnitude] input"),
    ).toHaveValue("50");
  });

});
