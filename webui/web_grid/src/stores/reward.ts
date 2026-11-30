// Reward device connection and one-shot self-test.

import { station } from "@/stores/station";

export interface DeviceStatus {
  session_owned: boolean;
  port: string;
  baud: number;
  error: string | null;
  ports: { device: string; description: string }[];
}

export function device(): DeviceStatus {
  return (
    station.rewardDevice ?? {
      session_owned: true,
      port: "",
      baud: 115200,
      error: null,
      ports: [],
    }
  );
}

export async function connectReward(port: string, baud: number): Promise<string> {
  try {
    const response = await fetch("/api/reward/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ port, baud }),
    });
    const data = (await response.json()) as { error?: string };
    if (!response.ok) {
      throw new Error(data.error ?? response.statusText);
    }
    return "";
  } catch (err) {
    return err instanceof Error ? err.message : String(err);
  }
}

export async function testReward(payload: Record<string, unknown>): Promise<string> {
  try {
    const response = await fetch("/api/reward/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = (await response.json()) as {
      error?: string;
      command?: string;
      backend?: string;
      status?: string;
    };
    if (!response.ok) {
      throw new Error(data.error ?? response.statusText);
    }
    if (data.status === "simulated") {
      return "已模拟发放奖励";
    }
    const label =
      data.status === "dispatched"
        ? "已下发"
        : data.status === "queued"
          ? "已入队"
          : (data.status ?? "");
    return `${label}：${data.command ?? ""}（${data.backend ?? ""}）`;
  } catch (err) {
    return `失败：${err instanceof Error ? err.message : String(err)}`;
  }
}
