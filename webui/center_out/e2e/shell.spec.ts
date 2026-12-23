import { readFileSync } from "node:fs";

import { expect, test, type Page } from "@playwright/test";

import { choose, numberInput, openDevice, resetDraft, toggle } from "./helpers";
import { PARADIGM } from "./paradigm";

// Every test starts from the process configuration: the panel keeps its
// draft across page loads, and the suite shares one panel.
test.beforeEach(async ({ request }) => {
  await resetDraft(request);
});

/** Reject /api/start (so the form stays usable) and collect the request bodies. */
async function captureStarts(page: Page): Promise<Record<string, unknown>[]> {
  const bodies: Record<string, unknown>[] = [];
  await page.route("**/api/start", async (route) => {
    bodies.push(route.request().postDataJSON() as Record<string, unknown>);
    await route.fulfill({ status: 400, json: { error: "intentional stop" } });
  });
  return bodies;
}

async function start(page: Page, bodies: Record<string, unknown>[]): Promise<Record<string, unknown>> {
  const before = bodies.length;
  await page.getByRole("button", { name: "启动实验" }).click();
  await expect.poll(() => bodies.length).toBe(before + 1);
  await expect(page.locator(".n-alert.msg")).toContainText("intentional stop");
  return bodies[before];
}

type Json = Record<string, any>;

/** Add a reward device to the served schema (the server never sees it). */
async function withRewardDevice(page: Page, kind: string, spec: Json, extra: (config: Json) => void = () => {}): Promise<void> {
  await page.route("**/api/config", async (route) => {
    const response = await route.fetch();
    const config = (await response.json()) as Json;
    config.schema.devices.reward.devices[kind] = { kind, ...spec };
    for (const group of config.schema.groups) {
      for (const field of group.fields) {
        if (field.family === "reward") field.options = [...field.options, kind];
      }
    }
    extra(config);
    await route.fulfill({ response, json: config });
  });
}

test.describe("control panel shell", () => {
  test("shows session diagnostics from the event stream", async ({ page, request }) => {
    const state = await (await request.get("/api/state")).json();
    state.logs = [];
    state.metrics.errors = {
      total: 2, warnings: 1, errors: 1, critical: 0, rejected: 0, failed_outputs: [],
      latest: { source: "reward", code: "delivery_failed", message: "wire lost", time_s: 2.5,
                device_id: "serial", block: 2, trial: 7 },
      stop_cause: null,
    };
    await page.route("**/events", (route) => route.fulfill({
      contentType: "text/event-stream", body: "data: " + JSON.stringify(state) + "\n\n",
    }));
    await page.goto("/");
    const card = page.getByTestId("session-errors");
    await expect(card).toContainText("错误 1");
    await expect(card).toContainText("wire lost");
    await expect(card).toContainText("试次 7");
  });

  test("submits the strict reward policy over a live connection", async ({ page }) => {
    const bodies = await captureStarts(page);
    await page.goto("/");
    await toggle(page, "stop_on_reward_error", true);
    expect(await start(page, bodies)).toMatchObject({ values: { stop_on_reward_error: true } });
  });

  test("renders the parameter form from the server schema", async ({ page }) => {
    await page.goto("/");

    await expect(page).toHaveTitle(/BCI MI/);
    await expect(page.getByRole("heading", { name: "BCI MI 控制台" })).toBeVisible();
    await expect(page.locator(".bar .paradigm")).toContainText(PARADIGM.title);
    await expect(page.locator(".bar .paradigm")).toContainText(PARADIGM.name);
    await expect(page.locator(".bar .n-tag", { hasText: "已连接" })).toBeVisible();

    // Inline fields only; device parameters live in the device dialogs.
    await expect(page.locator("form [data-field]")).toHaveCount(PARADIGM.fieldCount);
    const titles = await page.locator(".group-title").allTextContents();
    expect(titles).toEqual(PARADIGM.groups);

    await expect(page.locator("[data-field=subject] input")).toHaveValue(PARADIGM.subject);
    await expect(page.locator(`[data-field=${PARADIGM.intField.name}] input`)).toHaveValue(
      String(PARADIGM.intField.value),
    );
    for (const name of ["lsl_state", "lsl_state_stream", "lsl_state_rate"]) {
      await expect(page.locator(`[data-group="LSL 状态流"] [data-field=${name}]`)).toBeVisible();
    }

    // Device selections are labelled from the device-family schema.
    await page.locator("[data-field=input] .n-base-selection").click();
    await expect(page.locator(".n-base-select-option")).toHaveText([
      "鼠标（mouse）",
      "演示（自动）（demo）",
      "串口摇杆（joystick）",
      "LSL 控制流（lsl）",
    ]);
    await page.keyboard.press("Escape");
  });

  test("source badges follow the draft, edits and reset", async ({ page }) => {
    await page.goto("/");

    const subject = page.locator("[data-field=subject]");
    await expect(subject.locator(".source")).toHaveText("CLI");
    await expect(page.locator("[data-field=blocks] .source")).toHaveCount(0); // program default
    await expect(page.locator("[data-field=reward_magnitude] .source")).toHaveText("设备默认");

    const lsl = page.locator("[data-field=lsl_state] .source");
    await expect(lsl).toHaveText("设备配置");
    await expect(lsl).toHaveAttribute("title", /device\.toml/);

    await subject.locator("input").fill("e2e-web");
    await expect(subject.locator(".source")).toHaveText("WebUI");
    // Typing the draft value back removes the edit.
    await subject.locator("input").fill(PARADIGM.subject);
    await expect(subject.locator(".source")).toHaveText("CLI");

    await subject.locator("input").fill("e2e-web");
    await page.locator("[data-action=reset]").click();
    await expect(subject.locator("input")).toHaveValue(PARADIGM.subject);
    await expect(subject.locator(".source")).toHaveText("CLI");
  });

  test("start submits only the user's edits", async ({ page }) => {
    const bodies = await captureStarts(page);
    await page.goto("/");

    expect(await start(page, bodies)).toEqual({});

    await numberInput(page, "blocks", "2");
    await toggle(page, "auto_exit", true);
    expect(await start(page, bodies)).toEqual({ values: { blocks: 2, auto_exit: true } });

    await numberInput(page, "blocks", "1");
    await toggle(page, "auto_exit", false);
    expect(await start(page, bodies)).toEqual({});
  });

  test("a rejected value marks the field and keeps the form usable", async ({ page }) => {
    await page.route("**/api/start", (route) =>
      route.fulfill({
        status: 400,
        json: { error: `${PARADIGM.intField.name}: must be >= 2, got 1 (from web form)`, field: PARADIGM.intField.name },
      }),
    );
    await page.goto("/");
    await page.getByRole("button", { name: "启动实验" }).click();
    await expect(page.locator(".n-alert")).toContainText("must be >= 2");
    await expect(
      page.locator(`[data-field=${PARADIGM.intField.name}] .n-form-item-blank--error`),
    ).toHaveCount(1);
    await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled();
  });

  test("the reward magnitude follows the selected device", async ({ page }) => {
    await withRewardDevice(page, "micro", {
      label: "微量泵",
      params: [],
      selection_defaults: { reward_magnitude: 0.002 },
      info: {
        unit: "uL",
        min_magnitude: 0.001,
        max_magnitude: 1,
        magnitude_step: 0.001,
        default_magnitude: 0.002,
        active: true,
      },
    });
    const bodies = await captureStarts(page);
    await page.goto("/");

    const field = page.locator("[data-field=reward_magnitude]");
    const magnitude = field.locator("input");
    await expect(magnitude).toHaveValue("50");
    await expect(field).toContainText("pulse_ms");

    // A default magnitude follows the device; it is not a user edit.
    await choose(page, "reward", "off");
    await expect(magnitude).toHaveValue("0");
    await expect(field.locator(".source")).toHaveText("设备默认");

    await choose(page, "reward", "micro");
    await expect(magnitude).toHaveValue("0.002");
    await expect(field.locator(".source")).toHaveText("设备默认");
    await expect(field).toContainText("uL");
    await magnitude.fill("0.003");
    await magnitude.press("Tab");
    await magnitude.press("ArrowUp");
    await expect(magnitude).toHaveValue("0.004");
    expect(await start(page, bodies)).toEqual({
      values: { reward: "micro", reward_magnitude: 0.004 },
    });

    // Switching device drops the edit made for the previous device.
    await choose(page, "reward", "test");
    await expect(magnitude).toHaveValue("50");
    await expect(field.locator(".source")).toHaveText("设备默认");
    expect(await start(page, bodies)).toEqual({ values: { reward: "test" } });

    // Back to the draft's device: the draft value and its source return.
    await choose(page, "reward", "serial");
    await expect(magnitude).toHaveValue("50");
    await expect(field.locator(".source")).toHaveText("设备默认");
    expect(await start(page, bodies)).toEqual({});
  });

  test("the input device dialog edits the selected device's parameters", async ({ page }) => {
    const bodies = await captureStarts(page);
    await page.goto("/");

    await choose(page, "input", "joystick");
    const input = page.locator(".device[data-device=input]");
    await expect(input.locator(".status")).toContainText("串口摇杆 · 串口 COM_TEST");

    await openDevice(page, "input");
    const dialog = page.locator(".n-modal");
    await expect(dialog.getByText("配置串口摇杆")).toBeVisible();
    for (const label of ["串口", "波特率", "反馈时长 (s)", "X 轴反向", "Y 轴反向"]) {
      await expect(dialog.getByText(label, { exact: true })).toBeVisible();
    }
    const port = dialog.locator("[data-field=port]");
    await expect(port.locator(".source")).toHaveText("设备配置");
    await expect(port.locator(".source")).toHaveAttribute("title", /device\.toml/);
    await expect(dialog.locator("[data-field=baud] .source")).toHaveCount(0);

    const baud = dialog.locator("[data-field=baud] input");
    await baud.fill("19200");
    await baud.press("Tab");
    await dialog.locator("[data-field=invert_x] .n-switch").click();
    const [validation] = await Promise.all([
      page.waitForRequest("**/api/devices/validate"),
      dialog.getByRole("button", { name: "确定" }).click(),
    ]);
    expect(validation.postDataJSON()).toEqual({
      values: { input: "joystick" },
      devices: { input: { joystick: { baud: 19200, invert_x: true } } },
    });
    await expect(dialog).toBeHidden();
    await expect(input.locator(".status")).toContainText("波特率 19200");
    await expect(input.locator(".status")).toContainText("X 轴反向");

    expect(await start(page, bodies)).toEqual({
      values: { input: "joystick" },
      devices: { input: { joystick: { baud: 19200, invert_x: true } } },
    });

    // Reopening shows the edit as a web edit; mouse has nothing to configure.
    await openDevice(page, "input");
    await expect(dialog.locator("[data-field=baud] .source")).toHaveText("WebUI");
    await dialog.getByRole("button", { name: "取消" }).click();

    await choose(page, "input", "lsl");
    await openDevice(page, "input");
    await expect(dialog.getByText("配置LSL 控制流")).toBeVisible();
    for (const label of ["控制流名称", "控制流类型", "反馈时长 (s)"]) {
      await expect(dialog.getByText(label, { exact: true })).toBeVisible();
    }
    await expect(dialog.locator("[data-field=type] input")).toHaveValue("Control");
    await expect(dialog.locator("[data-field=feedback_duration] input")).toHaveValue("2.00");
    await dialog.getByRole("button", { name: "取消" }).click();
    await choose(page, "input", "mouse");
    await expect(input.getByRole("button", { name: "无需配置" })).toBeDisabled();
  });

  test("device validation errors stay in the dialog for correction", async ({ page, request }) => {
    const imported = await request.post("/api/config/import", {
      data: { filename: "empty-joystick-port.toml", content: '[input_devices.joystick]\nport = ""\n' },
    });
    await expect(imported).toBeOK();
    await page.goto("/");

    // Server-side check of the whole selection: a joystick needs a port.
    await choose(page, "input", "joystick");
    await openDevice(page, "input");
    const dialog = page.locator(".n-modal");
    const port = dialog.locator("[data-field=port]");
    await dialog.getByRole("button", { name: "确定" }).click();
    // The error names the parameter, so it is shown on that parameter.
    await expect(port).toContainText("must be set");
    await dialog.getByRole("button", { name: "取消" }).click();

    // An empty feedback duration commits as 0, which the server rejects on
    // that parameter; editing it clears the error.
    await openDevice(page, "input");
    const duration = dialog.locator("[data-field=feedback_duration]");
    await expect(duration.locator("input")).toHaveValue("2.00");
    await duration.locator("input").fill("");
    await duration.locator("input").press("Tab");
    await dialog.getByRole("button", { name: "确定" }).click();
    await expect(duration).toContainText("must be >= 0.1");
    await duration.locator("input").fill("2.5");
    await duration.locator("input").press("Tab");
    await expect(duration).not.toContainText("must be >= 0.1");
    await dialog.getByRole("button", { name: "取消" }).click();
    await choose(page, "input", "mouse");

    // A parameter error is shown on that parameter.
    await page.route("**/api/devices/validate", (route) =>
      route.fulfill({
        status: 400,
        json: {
          error: "reward_devices.serial.pin: must be <= 158, got 200 (from web form)",
          field: "reward_devices.serial.pin",
        },
      }),
      { times: 1 },
    );
    const reward = page.locator(".device[data-device=reward]");
    await openDevice(page, "reward");
    const serial = page.locator(".n-modal").filter({ hasText: "配置串口定时 TTL" });
    const pin = serial.locator("[data-field=pin] input");
    await pin.fill("9");
    await pin.press("Tab");
    await serial.getByRole("button", { name: "确定" }).click();
    await expect(serial.locator("[data-field=pin]")).toContainText("must be <= 158");
    await expect(pin).toHaveValue("9");

    await serial.getByRole("button", { name: "确定" }).click();
    await expect(serial).toBeHidden();
    await expect(reward.locator(".msg")).toContainText("参数已保存");
    await expect(reward.locator(".status")).toContainText("定时 TTL 引脚 9");
  });

  test("serial ports are offered in a combobox", async ({ page }) => {
    await page.route("**/api/config", async (route) => {
      const response = await route.fetch();
      const config = (await response.json()) as Json;
      config.options.serial_ports = [{ device: "COM7", description: "Arduino Uno" }];
      await route.fulfill({ response, json: config });
    });
    const bodies = await captureStarts(page);
    await page.goto("/");

    await openDevice(page, "reward");
    const dialog = page.locator(".n-modal");
    await dialog.locator("[data-field=port] .n-base-selection").click();
    await page.locator(".n-base-select-option", { hasText: "COM7 · Arduino Uno" }).click();
    await dialog.getByRole("button", { name: "确定" }).click();
    await expect(dialog).toBeHidden();
    await expect(page.locator(".device[data-device=reward] .status")).toContainText("串口 COM7");
    expect(await start(page, bodies)).toEqual({
      devices: { reward: { serial: { port: "COM7" } } },
    });
  });

  test("the reward self-test sends the current edits", async ({ page }) => {
    await page.goto("/");
    const reward = page.locator(".device[data-device=reward]");

    await choose(page, "reward", "test");
    const [request] = await Promise.all([
      page.waitForRequest("**/api/reward/test"),
      reward.getByRole("button", { name: "测试一次" }).click(),
    ]);
    expect(request.postDataJSON()).toEqual({ values: { reward: "test" } });
    await expect(reward.getByText("已模拟发放奖励", { exact: true })).toBeVisible();
    await expect(reward.getByRole("button", { name: "无需配置" })).toBeDisabled();

    await choose(page, "reward", "off");
    await expect(reward.locator(".status")).toContainText("奖励已关闭");
    await expect(reward.getByRole("button", { name: "测试一次" })).toBeDisabled();

    await page.route("**/api/reward/test", (route) =>
      route.fulfill({
        json: {
          ok: true,
          backend: "serial",
          params: { port: "COM_REWARD", baud: 57600, pin: 8 },
          command: "R 8 50",
          description: "TTL 50 ms on pin 8",
          magnitude: 50,
          unit: "pulse_ms",
          status: "dispatched",
          latency_ms: 1.5,
          utc: "",
        },
      }),
    );
    await choose(page, "reward", "serial");
    const [serial] = await Promise.all([
      page.waitForRequest("**/api/reward/test"),
      reward.getByRole("button", { name: "测试一次" }).click(),
    ]);
    expect(serial.postDataJSON()).toEqual({});
    await expect(reward.locator(".msg")).toContainText("已下发：TTL 50 ms on pin 8 50 pulse_ms");
  });

  test("a read-only panel disables editing and hardware controls", async ({ page }) => {
    await page.route("**/api/config", async (route) => {
      const response = await route.fetch();
      const config = await response.json();
      await route.fulfill({ response, json: { ...config, control: false } });
    });
    await page.goto("/");

    const reward = page.locator(".device[data-device=reward]");
    await expect(reward.locator(".status")).toBeVisible();
    await expect(reward.getByRole("button", { name: "测试一次" })).toBeDisabled();
    await expect(reward.getByRole("button", { name: "查看…" })).toBeEnabled();
    await expect(page.locator("[data-field=subject] input")).toBeDisabled();
    await expect(page.locator("[data-action=import]")).toBeDisabled();
    await expect(page.locator("[data-action=reset]")).toBeDisabled();
    await expect(page.getByRole("button", { name: "启动实验" })).toBeDisabled();
  });

  test("replay mode locks every parameter and starts with an empty body", async ({ page }) => {
    await page.route("**/api/config", async (route) => {
      const response = await route.fetch();
      const config = (await response.json()) as Json;
      config.locked = true;
      config.replay_of = { session_id: "20261201-101500", path: "C:/data/session-config.toml" };
      config.editable = Object.fromEntries(Object.keys(config.editable).map((key) => [key, false]));
      for (const key of Object.keys(config.sources)) config.sources[key] = "replay";
      await route.fulfill({ response, json: config });
    });
    const bodies = await captureStarts(page);
    await page.goto("/");

    const banner = page.locator("[data-banner=locked]");
    await expect(banner).toContainText("按快照重跑：参数已锁定");
    await expect(banner).toContainText("20261201-101500");
    await expect(page.locator("[data-field=subject] input")).toBeDisabled();
    await expect(page.locator("[data-field=subject] .source")).toHaveText("快照");
    await expect(page.locator("[data-field=reward] .n-base-selection")).toHaveClass(/disabled/);
    await expect(page.locator("[data-action=import]")).toBeDisabled();
    await expect(page.locator("[data-action=reset]")).toBeDisabled();
    await expect(page.locator("[data-action=export]")).toBeEnabled();

    await page.locator(".device[data-device=reward]").getByRole("button", { name: "查看…" }).click();
    const dialog = page.locator(".n-modal");
    await expect(dialog.locator("[data-field=port] .n-base-selection")).toHaveClass(/disabled/);
    await expect(dialog.getByRole("button", { name: "确定" })).toHaveCount(0);
    await dialog.getByRole("button", { name: "关闭" }).click();

    expect(await start(page, bodies)).toEqual({});
  });

  test("importing a file layers it over the draft and reports ignored fields", async ({ page }) => {
    await page.goto("/");
    const name = PARADIGM.intField.name;

    await page.locator("[data-action=import-file]").setInputFiles({
      name: "e2e-experiment.toml",
      mimeType: "text/plain",
      buffer: Buffer.from(`${name} = 5\ndashboard_port = 9000\n`),
    });
    const notice = page.locator(".n-alert", { hasText: "已导入" });
    await expect(notice).toContainText("e2e-experiment.toml（实验文件）");
    await expect(notice).toContainText("dashboard_port");
    const field = page.locator(`[data-field=${name}]`);
    await expect(field.locator("input")).toHaveValue("5");
    await expect(field.locator(".source")).toHaveText("导入");
    await expect(field.locator(".source")).toHaveAttribute("title", /e2e-experiment\.toml/);

    // A device file goes to the device sections.
    await page.locator("[data-action=import-file]").setInputFiles({
      name: "e2e-devices.toml",
      mimeType: "text/plain",
      buffer: Buffer.from("[reward_devices.serial]\nbaud = 38400\n"),
    });
    await expect(page.locator(".n-alert", { hasText: "已导入" })).toContainText("设备文件");
    await expect(page.locator(".device[data-device=reward] .status")).toContainText("波特率 38400");

    // A file mixing both kinds is rejected without touching the draft.
    await page.locator("[data-action=import-file]").setInputFiles({
      name: "mixed.toml",
      mimeType: "text/plain",
      buffer: Buffer.from(`${name} = 6\nlsl_state = true\n`),
    });
    await expect(page.locator(".n-alert")).toContainText("无法导入 mixed.toml");
    await expect(field.locator("input")).toHaveValue("5");

    await page.locator("[data-action=reset]").click();
    await expect(field.locator("input")).toHaveValue(String(PARADIGM.intField.value));
    await expect(field.locator(".source")).toHaveCount(0);
  });

  test("export downloads the draft plus the edits", async ({ page }) => {
    await page.goto("/");
    await numberInput(page, "blocks", "3");

    async function download(option: string): Promise<{ name: string; text: string }> {
      await page.locator("[data-action=export]").click();
      const [file] = await Promise.all([
        page.waitForEvent("download"),
        page.locator(".n-dropdown-option", { hasText: option }).click(),
      ]);
      return { name: file.suggestedFilename(), text: readFileSync(await file.path(), "utf8") };
    }

    const experiment = await download("实验文件");
    expect(experiment.name).toBe("experiment.toml");
    expect(experiment.text).toContain("blocks = 3");

    const device = await download("设备文件");
    expect(device.name).toBe("devices.toml");
    expect(device.text).toContain("[reward_devices.serial]");
    expect(device.text).toContain('port = "COM_REWARD"');

    const session = await download("会话配置");
    expect(session.name).toBe("session-config.toml");
    expect(session.text).toContain("blocks = 3");
  });

  test("the LSL card explains the form fields while idle", async ({ page }) => {
    await page.goto("/");

    await expect(page.locator("[data-field=lsl_state_stream] input")).toHaveValue("E2EState");
    await expect(page.locator("[data-field=lsl_state_rate] input")).toHaveValue("25.00");
    const status = page.locator("[data-lsl=status]");
    const cursor = page.locator("[data-lsl=cursor]");
    await expect(status).toContainText("未启用");
    await expect(cursor).toContainText("BcimiCursor");
    await expect(cursor).toContainText("未启用");
    await expect(page.getByText("空闲时由“LSL 状态流”组", { exact: false })).toBeVisible();

    await toggle(page, "lsl_state", true);
    await expect(status).toContainText("下次运行时打开");
    await expect(status).toContainText("E2EState");
    await expect(status).toContainText("25 Hz");
    await expect(cursor).toContainText("下次运行时打开");
    await expect(cursor).toContainText("逐帧及点击");
  });

  test("shows the monitoring and hardware cards", async ({ page }) => {
    await page.goto("/");

    for (const title of [
      "实验参数",
      PARADIGM.canvasCard,
      "会话信息",
      "LSL 数据流",
      "进度",
      "本次运行表现",
      "Block 结果",
      "最近 trial",
      "历史运行",
      "日志",
    ]) {
      await expect(page.getByText(title, { exact: true }).first()).toBeVisible();
    }

    await expect(page.locator(".device[data-device=reward] .status")).toContainText(
      "串口定时 TTL · 串口 COM_REWARD · 波特率 57600 · 定时 TTL 引脚 8",
    );
    await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled();
    await expect(page.getByRole("button", { name: "中止" })).toBeDisabled();
  });
});
