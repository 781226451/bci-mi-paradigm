import { expect, test, type Page } from "@playwright/test";

const whepPath = "/media/webgrid/whep";

async function openMonitor(page: Page) {
  await page.route("**/api/monitor", (route) =>
    route.fulfill({ json: { whep_path: whepPath } }),
  );
  await page.goto("/");
  return page.getByRole("region", { name: "实时监控" });
}

test("shows the monitor card at the top of the right column even without a playback address", async ({ page }) => {
  await page.route("**/api/monitor", (route) => route.fulfill({ json: { whep_path: null } }));
  await page.goto("/");

  const monitor = page.getByRole("region", { name: "实时监控" });
  await expect(monitor).toBeVisible();
  await expect(page.locator("main > .right > :first-child")).toHaveAttribute("aria-label", "实时监控");
  await expect(monitor.getByRole("status")).toHaveText("尚未开启摄像头预览");
  await expect(monitor.getByText("查询摄像头", { exact: false })).toBeVisible();
  await expect(monitor.getByRole("button", { name: "开始观看" })).toBeDisabled();
});

test("reports a denied stream while the experiment console stays connected", async ({ page }) => {
  let offers = 0;
  await page.route(`**${whepPath}`, (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204 });
    ++offers;
    return route.fulfill({ status: 403 });
  });

  const monitor = await openMonitor(page);
  await expect(monitor).toBeVisible();
  expect(offers).toBe(0);
  await monitor.getByRole("button", { name: "开始观看" }).click();
  await expect(monitor.getByRole("status")).toHaveText("无权观看，请检查监控权限");
  await expect(monitor.getByRole("button", { name: "开始观看" })).toBeVisible();
  await expect(page.getByText("已连接", { exact: true })).toBeVisible();
  await expect(page.getByText("实时网格", { exact: true })).toBeVisible();
  expect(offers).toBe(1);
});

test("releases a WHEP session created after the viewer has stopped", async ({ page }) => {
  const sessionPath = `${whepPath}/session-test`;
  let sendAnswer!: () => void;
  const answerReady = new Promise<void>((resolve) => { sendAnswer = resolve; });

  await page.route(`**${whepPath}`, async (route) => {
    if (route.request().method() === "OPTIONS") return route.fulfill({ status: 204 });
    await answerReady;
    await route.fulfill({ status: 201, headers: { Location: sessionPath } });
  });
  await page.route(`**${sessionPath}`, (route) => route.fulfill({ status: 204 }));

  const monitor = await openMonitor(page);
  const offer = page.waitForRequest((request) => request.method() === "POST" && request.url().endsWith(whepPath));
  await monitor.getByRole("button", { name: "开始观看" }).click();
  expect((await offer).postData()).toContain("m=video");
  await monitor.getByRole("button", { name: "停止观看" }).click();
  const sessionDelete = page.waitForRequest(
    (request) => request.method() === "DELETE" && request.url().endsWith(sessionPath),
  );
  sendAnswer();
  await sessionDelete;
  await expect(monitor.getByRole("status")).toHaveText("点击开始观看");
});
