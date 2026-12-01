// One-shot reward self-test with the selected reward device.

import type { EditPayload } from "@/configTypes";

interface SelfTestResult {
  ok?: boolean;
  error?: string;
  backend?: string;
  detail?: string;
  command?: string;
  description?: string;
  magnitude?: number;
  unit?: string;
  status?: string;
  latency_ms?: number | null;
}

const STATUS_LABELS: Record<string, string> = {
  dispatched: "已下发",
  queued: "已入队",
  error: "出错",
  dropped: "已丢弃",
};

/** Send one test reward (the draft plus ``edits``); returns a message for the page. */
export async function testReward(edits: EditPayload): Promise<string> {
  try {
    const response = await fetch("/api/reward/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(edits),
    });
    const data = (await response.json()) as SelfTestResult;
    if (!response.ok) {
      throw new Error(data.error ?? response.statusText);
    }
    if (data.detail) {
      return data.detail;
    }
    if (data.status === "simulated") {
      return "已模拟发放奖励";
    }
    const label = STATUS_LABELS[data.status ?? ""] ?? data.status ?? "";
    const amount = data.magnitude !== undefined ? ` ${data.magnitude} ${data.unit ?? ""}`.trimEnd() : "";
    const latency =
      typeof data.latency_ms === "number" ? ` · ${data.latency_ms.toFixed(1)} ms` : "";
    const what = data.description || data.command || "";
    return `${label}：${what}${amount}（${data.backend ?? ""}）${latency}`;
  } catch (err) {
    return `失败：${err instanceof Error ? err.message : String(err)}`;
  }
}
