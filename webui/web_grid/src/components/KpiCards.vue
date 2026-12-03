<script setup lang="ts">
import { computed } from "vue";

import { bpsClockLabel, useBlockMetrics } from "@/lib/blockMetrics";
import { fmt } from "@/lib/format";
import { station } from "@/stores/station";

const { bps, label: bpsCaption } = useBlockMetrics();

const hits = computed(() => station.trials.filter((trial) => trial.outcome === "hit"));
const timeouts = computed(() => station.trials.length - hits.value.length);
const misclicks = computed(() =>
  station.trials.reduce((sum, trial) => sum + (trial.misclicks ?? 0), 0),
);
const hitRate = computed(() =>
  station.trials.length === 0
    ? "–"
    : `${Math.round((100 * hits.value.length) / station.trials.length)}%`,
);
const meanRt = computed(() =>
  hits.value.length === 0
    ? "–"
    : fmt(hits.value.reduce((sum, trial) => sum + trial.rt, 0) / hits.value.length),
);

const items = computed(() => {
  const mode = station.state.bps_mode;
  const unit = station.state.reward_unit ? ` (${station.state.reward_unit})` : "";
  return [
    { label: "命中", value: String(hits.value.length), color: "var(--green)" },
    { label: "超时", value: String(timeouts.value), color: "var(--red)" },
    { label: "误点", value: String(misclicks.value), color: "var(--orange)" },
    { label: "命中率", value: hitRate.value, color: "var(--text)" },
    { label: "平均 RT (s)", value: meanRt.value, color: "var(--text)" },
    {
      label: "本 block BPS",
      caption: `${bpsCaption.value} BPS`,
      value: fmt(bps.value),
      color: "var(--blue)",
      title: mode === "neuralink"
        ? "最近 60 秒墙钟时间内的净命中数 × log2(格子数 − 1) ÷ 60"
        : "log2(格子数) × max(命中 − 误点, 0) ÷ " +
          (mode === "rolling"
            ? `滚动窗口秒数（${bpsClockLabel(station.state)}）`
            : station.state.bps_cumulative_scope === "session" ? "全程有效时间" : "本 block 目标在屏时间"),
    },
    { label: "奖励请求", value: String(station.state.reward_count ?? 0), color: "var(--purple)" },
    station.state.reward_mode === "test"
      ? { label: "已模拟发放奖励", value: String(station.state.reward_simulated ?? 0), color: "var(--purple)" }
      : { label: "已下发", value: String(station.state.reward_dispatched ?? 0), color: "var(--purple)" },
    { label: `累计请求${unit}`, value: String(station.state.reward_total ?? 0), color: "var(--purple)" },
    { label: "奖励错误", value: String(station.state.reward_errors ?? 0), color: "var(--red)" },
    { label: "奖励丢弃", value: String(station.state.reward_dropped ?? 0), color: "var(--orange)" },
  ];
});
</script>

<template>
  <div class="kpis">
    <div v-for="item in items" :key="item.label" class="kpi" :data-kpi="item.label" :title="item.title">
      <div class="value" :style="{ color: item.color }">{{ item.value }}</div>
      <div class="label">{{ item.caption ?? item.label }}</div>
    </div>
  </div>
</template>

<style scoped>
.kpis {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(104px, 1fr));
  gap: 10px;
}

.kpi {
  background: var(--bg);
  border-radius: 10px;
  padding: 10px 12px;
}

.value {
  font-size: 22px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.label {
  color: var(--muted);
  font-size: 12px;
}
</style>
