<script setup lang="ts">
import { NCard } from "naive-ui";
import { computed } from "vue";

import { fieldValue } from "@/stores/config";
import { station } from "@/stores/station";

const status = computed(() => station.lsl);

const streams = computed(() => {
  const current = status.value;
  if (!current) return [];
  const enabled = current.running ? current.enabled : Boolean(fieldValue("lsl_state") ?? current.enabled);
  const name = current.running ? current.stream : String(fieldValue("lsl_state_stream") ?? current.stream);
  const rate = current.running ? current.rate : Number(fieldValue("lsl_state_rate") ?? current.rate);
  const cursor = current.cursor;
  return [
    { id: "status", label: "状态流", name, cadence: `${rate} Hz`, source: current },
    { id: "cursor", label: "光标流", name: cursor?.stream ?? "BcimiCursor", cadence: "逐帧及点击", source: cursor },
  ].map(({ id, label, name, cadence, source }) => {
    const live = Boolean(current.running && source?.live);
    let text: string;
    if (!enabled) text = "未启用";
    else if (!current.running) text = "下次运行时打开";
    else if (current.opening) text = "正在创建";
    else if (!current.streams_open) text = "等待“开启 LSL”";
    else if (!source) text = "未获取到发布状态";
    else if (source.error) text = "发布异常";
    else if (live) text = source.consumers ? "已有客户端连接" : "暂无客户端";
    else text = "已关闭";
    const sent = current.running && current.streams_open && source ? source.sent : null;
    return { id, label, name, cadence, text, live, sent, error: source?.error };
  });
});
</script>

<template>
  <n-card title="LSL 数据流" size="small">
    <div v-if="!status" class="note">等待面板数据…</div>
    <div v-for="stream in streams" :key="stream.id" class="stream" :data-lsl="stream.id">
      <div class="line">
        <strong>{{ stream.label }}</strong>
        <span class="name">{{ stream.name }}</span>
        <span class="cadence">{{ stream.cadence }}</span>
      </div>
      <div class="line note">
        <span :class="{ on: stream.live && !stream.error }">
          {{ stream.live && !stream.error ? "发布中 · " : "" }}{{ stream.text }}
        </span>
        <span v-if="stream.sent !== null" class="count">已推送 {{ stream.sent }} 条</span>
      </div>
      <div v-if="stream.error" class="error" data-lsl="error">{{ stream.error }}</div>
    </div>
    <div v-if="status && !status.running" class="note hint">
      空闲时由“LSL 状态流”组的“发布 LSL 状态流”同时控制两条流。名称和频率设置仅用于状态流。
    </div>
    <div v-else-if="status?.live" class="note hint">
      请在 LabRecorder 勾选两条流。客户端连接仅表示有订阅，无法确认录制是否开始。
    </div>
  </n-card>
</template>

<style scoped>
.stream + .stream {
  border-top: 1px solid var(--line);
  margin-top: 8px;
  padding-top: 8px;
}

.line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
}

.name {
  min-width: 0;
  overflow-wrap: anywhere;
}

strong, .cadence, .count {
  flex-shrink: 0;
}

.cadence, .count {
  margin-left: auto;
  font-variant-numeric: tabular-nums;
}

.cadence, .note {
  color: var(--muted);
}

.on {
  color: var(--green);
}

.hint, .error {
  margin-top: 6px;
  font-size: 11px;
}

.error {
  color: var(--red);
  overflow-wrap: anywhere;
}
</style>
