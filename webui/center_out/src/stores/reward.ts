// Reward device connection and one-shot self-test.

import { station } from "@/stores/station";

export interface DeviceStatus {
  connected: boolean;
  port: string;
  baud: number;
  queued: number;
  dispatched: number;
  errors: number;
  dropped: number;
  error: string | null;
  ports: { device: string; description: string }[];
}

export function device(): DeviceStatus {
  return (
    station.rewardDevice ?? {
      connected: false,
      port: "",
      baud: 9600,
      queued: 0,
      dispatched: 0,
      errors: 0,
      dropped: 0,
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

export async function disconnectReward(): Promise<string> {
  try {
    const response = await fetch("/api/reward/disconnect", { method: "POST" });
    if (!response.ok) {
      const data = (await response.json()) as { error?: string };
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
