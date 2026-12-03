<script setup lang="ts">
import { NButton, NCard } from "naive-ui";
import { computed, ref } from "vue";

import { fieldValue, form } from "@/stores/config";
import { setLsl } from "@/stores/lsl";
import { station } from "@/stores/station";

// While idle the stream is configured by the form fields of the “LSL 状态流” group.
// A run opens its streams in its startup step 2 (“开启 LSL”); only after that
// can the state stream be switched live.
const message = ref("");
const busy = ref(false);

const status = computed(() => station.lsl ?? null);
const running = computed(() => Boolean(status.value?.running));
const live = computed(() => Boolean(status.value?.live));
const streamsOpen = computed(() => Boolean(status.value?.streams_open));

// liblsl only reports whether *some* inlet is connected, not how many.
function connected(value: number | undefined): string {
  return value ? "已有客户端连接" : "暂无客户端";
}

const statusText = computed(() => {
  const current = status.value;
  if (current === null) {
    return "未知";
  }
  if (!current.running) {
    const enabled = Boolean(fieldValue("lsl_state") ?? current.enabled);
    const stream = String(fieldValue("lsl_state_stream") ?? current.stream);
    const rate = Number(fieldValue("lsl_state_rate") ?? current.rate);
    return enabled
      ? `空闲 · 下次运行时打开 ${stream} @ ${rate} Hz`
      : "空闲 · 下次运行不发布状态流";
  }
  if (!streamsOpen.value) {
    // The run's locked config decides; `enabled` only means "open" while running.
    const wanted = Boolean((station.state.config as Record<string, unknown> | null)?.lsl_state);
    return wanted
      ? `等待“开启 LSL”：将打开 ${current.stream} @ ${current.rate} Hz`
      : "等待“开启 LSL”：本次运行不发布状态流";
  }
  if (!current.live) {
    return `本次运行未发布（${current.stream} @ ${current.rate} Hz）`;
  }
  return `发布中 ${current.stream} @ ${current.rate} Hz · 已推送 ${current.sent} 条 · ${connected(current.consumers)}`;
});

async function toggle(): Promise<void> {
  busy.value = true;
  message.value = "";
  const error = await setLsl(!live.value);
  busy.value = false;
  message.value = error ? `失败：${error}` : "";
}
</script>

<template>
  <n-card title="LSL 状态流（供其他 LSL 客户端读取）" size="small">
    <div class="row">
      <span class="status" :class="live ? 'on' : ''" data-lsl="status">{{ statusText }}</span>
      <n-button
        size="small"
        data-lsl="toggle"
        :loading="busy"
        :disabled="!running || !streamsOpen || !form.control"
        @click="toggle"
      >
        {{ live ? "停止" : "启动" }}
      </n-button>
    </div>
    <div v-if="!running" class="note">
      空闲时由“LSL 状态流”组的“发布 LSL 状态流 / 状态流名称 / 状态流频率”控制；运行中点“开启 LSL”后可在此实时开关。
    </div>
    <div v-if="status?.error" class="error">{{ status.error }}</div>
    <div v-if="message" class="error">{{ message }}</div>
  </n-card>
</template>

<style scoped>
.row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.status {
  flex: 1;
  color: var(--muted);
  font-size: 12px;
}

.status.on {
  color: var(--green);
}

.note {
  margin-top: 6px;
  color: var(--muted);
  font-size: 11px;
}

.error {
  margin-top: 4px;
  color: var(--red);
  font-size: 12px;
}
</style>
