<script setup lang="ts">
import { NEmpty, NTable } from "naive-ui";
import { computed } from "vue";

import { fmt } from "@/lib/format";
import { station } from "@/stores/station";

const rows = computed(() => [...station.runs].reverse());

function outcome(run: (typeof station.runs)[number]): string {
  if (["aborted", "cancelled", "stopped"].includes(run.status)) return "中止";
  if (run.status === "failed") return "出错";
  // The sealed outcome is kept when cleaning up afterwards failed; the error is shown beside it.
  return run.error ? "完成（有错误）" : "完成";
}

function outcomeClass(run: (typeof station.runs)[number]): string {
  if (["aborted", "cancelled", "stopped"].includes(run.status) || run.status === "failed") return "bad";
  return run.error ? "warn" : "ok";
}
</script>

<template>
  <n-table v-if="rows.length" :single-line="false" size="small" class="table">
    <thead>
      <tr>
        <th>#</th>
        <th>被试</th>
        <th>Block×Trial</th>
        <th>目标数</th>
        <th>命中/尝试</th>
        <th>平均 RT (s)</th>
        <th>平均路径效率</th>
        <th>状态</th>
        <th>配置</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="run in rows" :key="run.run_id">
        <td :title="run.run_id">{{ run.run_id.slice(0, 8) }}</td>
        <td>{{ run.subject }}</td>
        <td>{{ run.plan.blocks }} × {{ run.plan.trials_per_block }}</td>
        <td>{{ run.plan.target_count ?? "–" }}</td>
        <td>{{ run.metrics.hits ?? "–" }} / {{ run.metrics.attempts ?? "–" }}</td>
        <td>{{ fmt(run.metrics.mean_rt_s) }}</td>
        <td>{{ fmt(run.metrics.mean_path_efficiency) }}</td>
        <td :class="outcomeClass(run)" :title="run.error ?? undefined">{{ outcome(run) }}</td>
        <td>
          <a
            v-if="run.data_dir"
            class="download"
            :href="`/api/runs/${run.run_id}/session-config`"
            download
            :title="`${run.data_dir}（session-config.toml）`"
          >
            下载配置
          </a>
          <span v-else class="none">–</span>
        </td>
      </tr>
    </tbody>
  </n-table>
  <n-empty v-else description="尚无记录" size="small" />
</template>

<style scoped>
.table {
  font-variant-numeric: tabular-nums;
}

.ok { color: var(--green); }
.bad { color: var(--red); }
.warn { color: var(--orange); }
.download { color: var(--blue); text-decoration: none; }
.download:hover { text-decoration: underline; }
.none { color: var(--muted); }
</style>
