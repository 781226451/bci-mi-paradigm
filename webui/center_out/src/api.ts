// Typed access to the Python control panel API.

import type { Snapshot } from "@/types";

export async function fetchState(): Promise<Snapshot> {
  const response = await fetch("/api/state", { headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new Error(`GET /api/state -> ${response.status}`);
  }
  return (await response.json()) as Snapshot;
}

export async function fetchConfig(): Promise<Record<string, unknown>> {
  const response = await fetch("/api/config", { headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new Error(`GET /api/config -> ${response.status}`);
  }
  return (await response.json()) as Record<string, unknown>;
}
