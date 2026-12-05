<script setup lang="ts">
import { NCard } from "naive-ui";
import { computed } from "vue";

import { fieldValue } from "@/stores/config";
import { station } from "@/stores/station";

// While idle the stream is configured by the form fields of the “LSL 状态流” group.
// A run opens it in its startup step 2 (“开启 LSL”) from the locked
// configuration and closes it at the end screen; it cannot be switched during
// the run, so this card only reports its status.
const status = computed(() => station.lsl ?? null);
const live = computed(() => Boolean(status.value?.live));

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
  // The run's locked config decides; `enabled` only means "open" while running.
  const wanted = Boolean((station.state.config as Record<string, unknown> | null)?.lsl_state);
  if (!wanted) {
    return "本次运行不发布状态流";
  }
  if (current.opening) {
    // “开启 LSL” was clicked: the stream is being created (up to its timeout).
    return `正在创建状态流 ${current.stream} @ ${current.rate} Hz…`;
  }
  if (!current.streams_open) {
    return `等待“开启 LSL”：将打开 ${current.stream} @ ${current.rate} Hz`;
  }
  if (current.live) {
    return `发布中 ${current.stream} @ ${current.rate} Hz · 已推送 ${current.sent} 条 · ${connected(current.consumers)}`;
  }
  return `已关闭 · 共推送 ${current.sent} 条`;
});
</script>

<template>
  <n-card title="LSL 状态流（供其他 LSL 客户端读取）" size="small">
    <span class="status" :class="live ? 'on' : ''" data-lsl="status">{{ statusText }}</span>
    <div v-if="!status?.running" class="note">
      空闲时由“LSL 状态流”组的“发布 LSL 状态流 / 状态流名称 / 状态流频率”控制；运行时在“开启 LSL”一步按本次锁定的配置打开，运行中不能开关。
    </div>
    <!-- A stream that cannot be created fails the run: the reason stays here. -->
    <div v-if="status?.error" class="error" data-lsl="error">
      {{ status.running ? "" : "上次运行未能创建状态流，运行已终止：" }}{{ status.error }}
    </div>
  </n-card>
</template>

<style scoped>
.status {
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
