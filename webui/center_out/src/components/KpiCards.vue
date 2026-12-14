<script setup lang="ts">
import { computed } from "vue";

import { fmt } from "@/lib/format";
import { station } from "@/stores/station";

const hitRate = computed(() => {
  const hits = station.metrics.hits ?? 0;
  const attempts = station.metrics.attempts ?? 0;
  return attempts ? `${Math.round((100 * hits) / attempts)}%` : "–";
});

const items = computed(() => {
  const unit = station.metrics.reward_unit ? ` (${station.metrics.reward_unit})` : "";
  return [
    { label: "命中", value: String(station.metrics.hits ?? 0), color: "var(--green)" },
    { label: "超时", value: String(station.metrics.timeouts ?? 0), color: "var(--red)" },
    { label: "误点", value: String(station.metrics.misclicks ?? 0), color: "var(--orange)" },
    { label: "命中率", value: hitRate.value, color: "var(--text)" },
    { label: "平均 RT (s)", value: fmt(station.metrics.mean_rt_s), color: "var(--text)" },
    { label: "奖励请求", value: String(station.metrics.reward_count ?? 0), color: "var(--purple)" },
    station.metrics.reward_mode === "test"
      ? { label: "已模拟发放奖励", value: String(station.metrics.reward_simulated ?? 0), color: "var(--purple)" }
      : { label: "已下发", value: String(station.metrics.reward_dispatched ?? 0), color: "var(--purple)" },
    { label: `累计请求${unit}`, value: String(station.metrics.reward_total ?? 0), color: "var(--purple)" },
    { label: "奖励错误", value: String(station.metrics.reward_errors ?? 0), color: "var(--red)" },
    { label: "奖励丢弃", value: String(station.metrics.reward_dropped ?? 0), color: "var(--orange)" },
  ];
});
</script>

<template>
  <div class="kpis">
    <div v-for="item in items" :key="item.label" class="kpi" :data-kpi="item.label">
      <div class="value" :style="{ color: item.color }">{{ item.value }}</div>
      <div class="label">{{ item.label }}</div>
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
