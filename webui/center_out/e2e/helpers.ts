import type { APIRequestContext, Page } from "@playwright/test";

function escape(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Fill a Naive UI number input and commit it (blur). */
export async function numberInput(page: Page, name: string, value: string): Promise<void> {
  const input = page.locator(`[data-field=${name}] input`);
  await input.fill(value);
  await input.press("Tab");
}

/**
 * Pick an option from a Naive UI select rendered for a schema field.  Device
 * selections are labelled "串口摇杆（joystick）"; pass the value ("joystick").
 */
export async function choose(page: Page, name: string, option: string): Promise<void> {
  await page.locator(`[data-field=${name}] .n-base-selection`).click();
  const text = new RegExp(`^(${escape(option)}|.*（${escape(option)}）)$`);
  await page.locator(".n-base-select-option", { hasText: text }).click();
}

/** Toggle a Naive UI switch rendered for a boolean field. */
export async function toggle(page: Page, name: string, on: boolean): Promise<void> {
  const control = page.locator(`[data-field=${name}] .n-switch`);
  const checked = await control.getAttribute("aria-checked");
  if ((checked === "true") !== on) {
    await control.click();
  }
}

/** Restore the server draft to the process configuration (tests share one panel). */
export async function resetDraft(request: APIRequestContext): Promise<void> {
  const response = await request.post("/api/config/reset", { data: {} });
  if (!response.ok()) {
    throw new Error(`reset failed: ${response.status()} ${await response.text()}`);
  }
}

/** Open the dialog of a device family's selected device. */
export async function openDevice(page: Page, family: string): Promise<void> {
  await page.locator(`.device[data-device=${family}]`).getByRole("button", { name: "配置…" }).click();
}

export async function stopCurrentRun(request: APIRequestContext): Promise<void> {
  const state = await (await request.get("/api/state")).json();
  if (["pending", "starting", "running"].includes(state.status) && !state.outcome) {
    await request.post("/api/stop", { data: { run_id: state.run_id } });
  }
}
