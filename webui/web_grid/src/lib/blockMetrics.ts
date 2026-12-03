// Live block values shared by the progress bar and the KPI row.

import { computed } from "vue";

import { station } from "@/stores/station";
import type { BpsFields } from "@/types";

export const bpsCumulativeScopeLabels = { block: "Block", session: "Session" };
export const bpsRollingClockLabels = {
  active: "Active",
  active_without_dwell: "Active (no dwell)",
  wall: "Clock Time",
};

export function bpsLabel(score: BpsFields, settled = false): string {
  const { bps_mode: mode, bps_window_seconds: seconds } = score;
  if (mode === "neuralink") return settled ? "Neuralink Peak" : "Neuralink";
  if (mode === "rolling") return seconds == null ? "Rolling" : `Rolling ${seconds}s`;
  if (score.bps_cumulative_scope === "session") return "Session";
  return "Block";
}

export function bpsClockLabel(score: BpsFields): string {
  return bpsRollingClockLabels[score.bps_rolling_clock ?? "active"];
}

export function useBlockMetrics() {
  /** Wall-clock block time, extrapolated between SSE messages while it runs. */
  const elapsed = computed(() => {
    const base = station.state.block_elapsed;
    if (base === null || base === undefined) {
      return null;
    }
    const running = ["run", "iti"].includes(String(station.state.phase));
    return base + (running ? (performance.now() - station.receivedAt) / 1000 : 0);
  });

  /** Score from the selected backend BPS policy. */
  const bps = computed(() => station.state.block_bps ?? null);

  const label = computed(() => bpsLabel(station.state));
  return { elapsed, bps, label };
}
