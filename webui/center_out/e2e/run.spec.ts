import { expect, test } from "@playwright/test";

import { choose, numberInput, toggle } from "./helpers";

test("a started run locks the form and can be aborted", async ({ page }) => {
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

  // Parameters lock while the session runs.
  await expect(page.getByRole("button", { name: "中止" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "启动实验" })).toBeDisabled();

  // The paradigm window is waiting on its intro screen, so no trial is
  // expected here; the panel must simply lock the form and allow an abort.
  await page.getByRole("button", { name: "中止" }).click();
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled({
    timeout: 60_000,
  });
  await expect(page.locator(".device[data-device=reward] .status")).toContainText(
    "test 模式",
  );
});

test("a rejected start keeps the form usable and shows the error", async ({ page }) => {
  await page.route("**/api/start", (route) =>
    route.fulfill({
      status: 400,
      contentType: "application/json",
      body: JSON.stringify({ error: "trials must be >= 1" }),
    }),
  );

  await page.goto("/");
  await page.getByRole("button", { name: "启动实验" }).click();

  await expect(page.locator(".n-alert")).toContainText("trials must be >= 1");
  await expect(page.getByRole("button", { name: "启动实验" })).toBeEnabled();
  await expect(page.locator("[data-field=trials] input")).toBeEnabled();
});
