<script setup lang="ts">
import {
  NAlert,
  NCard,
  NConfigProvider,
  NDescriptions,
  NDescriptionsItem,
  NTag,
  dateZhCN,
  useMessage,
  zhCN,
} from "naive-ui";
import { computed, onBeforeUnmount, onMounted, watch } from "vue";

import BlockTable from "@/components/BlockTable.vue";
import ConfigPanel from "@/components/ConfigPanel.vue";
import FieldCanvas from "@/components/FieldCanvas.vue";
import HistoryRuns from "@/components/HistoryRuns.vue";
import LslCard from "@/components/LslCard.vue";
import KpiCards from "@/components/KpiCards.vue";
import LogPanel from "@/components/LogPanel.vue";
import ProgressCard from "@/components/ProgressCard.vue";
import RtChart from "@/components/RtChart.vue";
import TrialTable from "@/components/TrialTable.vue";
import { fmt, PHASE_LABELS, phaseLabel } from "@/lib/format";
import { describeDevice, form } from "@/stores/config";
import { connect, disconnect, station } from "@/stores/station";

const ABORTED = ["aborted", "cancelled", "stopped"];

const cfg = computed(() => station.config ?? {});
const diagnostics = computed(() => station.metrics.errors);
const latest = computed(() => diagnostics.value?.latest);
const phase = computed(() => {
  // "finishing": the outcome is sealed and the paradigm is cleaning up or holding
  // its end screen.  The sealed outcome tells the experimenter which one it is.
  if (station.status === "finishing") {
    if (station.outcome === "failed") return "运行失败，收尾中…";
    if (ABORTED.includes(station.outcome ?? "")) return PHASE_LABELS.stopping;
    return PHASE_LABELS.finishing;
  }
  if (station.status === "idle" && station.outcome) {
    if (station.outcome === "finished") return "已结束";
    if (station.outcome === "failed") return "运行失败";
    return "已中止";
  }
  return phaseLabel(station.state.phase ?? station.startup.phase, station.status, Boolean(station.lsl?.live));
});
const message = useMessage();
let lastError = "";

watch(
  () => station.runError,
  (error) => {
    if (!error) {
      lastError = "";
      return;
    }
    if (error === lastError) {
      return;
    }
    lastError = error;
    // A finished run keeps its outcome when cleaning up afterwards failed.
    const notice = station.outcome === "finished"
      ? `实验已完成，但收尾出错：${error}`
      : `实验启动/运行失败：${error}`;
    message.error(notice, {
      duration: 8000,
      closable: true,
    });
  },
);

const tagType = computed(() => {
  if (station.status === "idle") return "default";
  if (station.outcome === "failed" || ABORTED.includes(station.outcome ?? "")) return "error";
  if (station.status === "finishing") return "info";
  return "success";
});

const where = computed(() =>
  station.config?.subject
    ? `${station.config?.subject} · ses-${station.sessionId ?? ""}`
    : "",
);

// The panel serves one paradigm; show which one is running the session.
const paradigmLabel = computed(() => {
  const paradigm = form.paradigm;
  if (!paradigm) return "…";
  return `${paradigm.title}（${paradigm.name}）`;
});

function sessionDevice(family: string): string {
  const config = cfg.value;
  const kind = String(config[family] ?? "");
  if (!kind) return "–";
  const sections = (config[`${family}_devices`] ?? {}) as Record<string, Record<string, unknown>>;
  const params = sections[kind] ?? {};
  if (form.families[family]?.devices[kind]) {
    return describeDevice(family, kind, params);
  }
  const text = Object.entries(params).map(([key, value]) => `${key} ${String(value)}`);
  return text.length ? `${kind} · ${text.join(" · ")}` : kind;
}

const info = computed(() => {
  const config = cfg.value;
  return [
    ["目标数", String(config.target_count ?? "–")],
    ["目标环半径", fmt(config.ring_radius, 2)],
    ["Block × Trial", `${config.blocks ?? 1} × ${config.trials ?? 0}`],
    ["输入", sessionDevice("input")],
    ["选择方式", String(config.selection ?? "–")],
    ["Trial 间休息", `${fmt(config.iti)} s`],
    ["Block 间休息", `${fmt(config.block_rest, 1)} s`],
    [
      "LSL 状态流",
      config.lsl_state
        ? `${String(config.lsl_state_stream ?? "")} @ ${String(config.lsl_state_rate ?? "")} Hz`
        : "关闭",
    ],
    ["LSL 光标流", config.lsl_state ? "BcimiCursor · 逐帧及点击" : "关闭"],
    ["奖励", sessionDevice("reward")],
    ["数据目录", String(station.dataDir ?? "–")],
    ["错误", String(station.runError ?? "–")],
  ];
});

onMounted(connect);
onBeforeUnmount(disconnect);
</script>

<template>
  <n-config-provider :locale="zhCN" :date-locale="dateZhCN">
    <div class="page">
      <header class="bar">
        <h1>BCI MI 控制台</h1>
        <n-tag
          class="paradigm"
          size="small"
          round
          :bordered="false"
          type="info"
          :title="form.paradigm?.description ?? ''"
        >
          范式：{{ paradigmLabel }}
        </n-tag>
        <n-tag :type="tagType" round size="small">{{ phase }}</n-tag>
        <span class="where">{{ where }}</span>
        <span class="spacer" />
        <n-tag size="small" :type="station.connected ? 'success' : 'error'" round>
          {{ station.connected ? "已连接" : "未连接" }}
        </n-tag>
      </header>

      <n-alert v-if="station.error" type="warning" closable @close="station.error = ''">
        {{ station.error }}
      </n-alert>
      <n-alert v-if="station.runError" type="error" class="run-error">
        {{ station.outcome === "finished" ? "实验已完成，收尾出错" : "实验失败" }} · {{ station.runError }}
      </n-alert>

      <main class="layout">
        <section class="col left">
          <ConfigPanel />
          <n-card title="实时视野" size="small">
            <FieldCanvas />
          </n-card>
          <n-card title="会话信息" size="small">
            <n-descriptions :column="1" label-placement="left" size="small">
              <n-descriptions-item v-for="[label, value] in info" :key="label" :label="label">
                {{ value }}
              </n-descriptions-item>
            </n-descriptions>
          </n-card>
        </section>

        <section class="col right">
          <LslCard />
          <n-card v-if="diagnostics?.total" title="会话异常" size="small" data-testid="session-errors">
            <div class="error-counts">
              <n-tag size="small" :type="diagnostics.warnings ? 'warning' : 'default'">警告 {{ diagnostics.warnings }}</n-tag>
              <n-tag size="small" :type="diagnostics.errors ? 'error' : 'default'">错误 {{ diagnostics.errors }}</n-tag>
              <n-tag size="small" :type="diagnostics.critical ? 'error' : 'default'">严重 {{ diagnostics.critical }}</n-tag>
              <n-tag v-if="diagnostics.rejected" size="small" type="error">队列拒收 {{ diagnostics.rejected }}</n-tag>
            </div>
            <div v-if="latest" class="diagnostic">
              <strong>{{ latest.source }} · {{ latest.code }}</strong>
              <span v-if="latest.device_id"> · {{ latest.device_id }}</span>
              <span v-if="latest.block != null"> · 区块 {{ latest.block }}</span>
              <span v-if="latest.trial != null"> · 试次 {{ latest.trial }}</span>
              <span> · {{ latest.time_s.toFixed(3) }} s</span>
              <div>{{ latest.message }}</div>
            </div>
            <div v-if="diagnostics.stop_cause" class="diagnostic">
              停止原因 · {{ diagnostics.stop_cause.source }} · {{ diagnostics.stop_cause.message }}
            </div>
            <div v-if="diagnostics.failed_outputs.length" class="diagnostic">
              已停用的输出通道 · {{ diagnostics.failed_outputs.join("、") }}
            </div>
          </n-card>
          <n-card title="进度" size="small">
            <ProgressCard />
          </n-card>
          <n-card title="本次运行表现" size="small">
            <KpiCards />
          </n-card>
          <n-card title="反应时（每个 trial；红色 = 超时）" size="small">
            <RtChart />
          </n-card>
          <n-card title="Block 结果" size="small">
            <BlockTable />
          </n-card>
          <n-card title="最近 trial" size="small">
            <TrialTable />
          </n-card>
          <n-card title="历史运行" size="small">
            <HistoryRuns />
          </n-card>
          <n-card title="日志" size="small">
            <LogPanel />
          </n-card>
        </section>
      </main>
    </div>
  </n-config-provider>
</template>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 14px 20px 24px;
}

.bar {
  display: flex;
  align-items: center;
  gap: 12px;
}

.bar h1 {
  font-size: 17px;
  margin: 0;
}

.bar .paradigm {
  font-weight: 600;
}

.where {
  color: var(--muted);
  font-size: 13px;
}

.spacer {
  flex: 1;
}

.error-counts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.diagnostic {
  margin-top: 8px;
  overflow-wrap: anywhere;
  font-size: 13px;
}

.layout {
  display: grid;
  grid-template-columns: minmax(300px, 380px) 1fr;
  gap: 16px;
  align-items: start;
}

@media (max-width: 1000px) {
  .layout {
    grid-template-columns: 1fr;
  }
}

.col {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}
</style>
