<script setup lang="ts">
import { NAlert, NButton, NCard, NDropdown } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import SchemaForm from "@/components/SchemaForm.vue";
import {
  awaitingStep,
  clearMessages,
  enterParadigm,
  exportConfig,
  form,
  importConfig,
  isBusy,
  loadConfig,
  openStreams,
  resetConfig,
  startRun,
  stopRun,
  type ExportFormat,
} from "@/stores/config";
import { serverNow, station } from "@/stores/station";

const busy = computed(() => isBusy());
const idle = computed(() => form.control && !busy.value && form.loaded && !form.starting);
const canStart = computed(() => idle.value);
const canStop = computed(() => form.control && busy.value && station.status !== "stopping");
// Import and reset rewrite the server draft: not in replay mode.
const canEditDraft = computed(() => idle.value && !form.locked && !form.working);
const canExport = computed(() => form.loaded && !form.working);

// Startup steps: the session waits with its configuration locked (open the
// LSL streams), then with the streams open (enter the paradigm).
const awaiting = computed(() => awaitingStep());
const stepBusy = ref(false);
const canStep = computed(() => form.control && !stepBusy.value && station.status === "running");

const now = ref(serverNow());
const timer = window.setInterval(() => {
  now.value = serverNow();
}, 1000);
onBeforeUnmount(() => window.clearInterval(timer));

const waitedText = computed(() => {
  const since = Number(station.state.await_since ?? 0);
  if (!awaiting.value || !since) return "";
  const seconds = Math.max(0, Math.floor(now.value - since));
  const minutes = Math.floor(seconds / 60);
  return minutes ? `已等待 ${minutes} 分 ${seconds % 60} 秒` : `已等待 ${seconds} 秒`;
});

async function step(action: () => Promise<void>): Promise<void> {
  stepBusy.value = true;
  try {
    await action();
  } finally {
    stepBusy.value = false;
  }
}

const fileInput = ref<HTMLInputElement | null>(null);

const exportOptions = [
  { label: "实验文件（experiment.toml）", key: "experiment" },
  { label: "设备文件（devices.toml）", key: "device" },
  { label: "会话配置（session-config.toml）", key: "session" },
];

const statusText = computed(() => {
  if (form.starting) return "正在启动实验…";
  if (awaiting.value === "streams") return "配置已锁定：确认后点“开启 LSL”";
  if (awaiting.value === "paradigm") {
    if (station.lsl?.live) return "LSL 已就绪：确认录制软件已连接后点“进入范式”";
    // The stream was wanted but did not open: the run can still go on.
    if (station.lsl?.error) return "LSL 状态流未能打开（见 LSL 卡片）：仍可点“进入范式”";
    // Without the state stream, step 2 was skipped: nothing to check first.
    return "配置已锁定：点“进入范式”开始实验";
  }
  if (busy.value) return "实验进行中，参数已锁定";
  if (form.locked) return "按快照重跑：只能启动或中止";
  return "修改后点“启动实验”";
});

function pickFile(): void {
  fileInput.value?.click();
}

async function onFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (file) {
    await importConfig(file);
  }
}

function onExport(key: string | number): void {
  void exportConfig(String(key) as ExportFormat);
}

onMounted(() => {
  if (!form.loaded) {
    void loadConfig();
  }
});
</script>

<template>
  <n-card title="实验参数" size="small">
    <template #header-extra>
      <span class="status">{{ statusText }}</span>
    </template>

    <n-alert
      v-if="form.locked"
      type="warning"
      class="locked"
      data-banner="locked"
      :title="form.replayOf?.path ?? ''"
    >
      按快照重跑：参数已锁定<template v-if="form.replayOf?.session_id">（原会话 {{ form.replayOf.session_id }}）</template>
    </n-alert>

    <div class="toolbar">
      <n-button size="tiny" data-action="import" :disabled="!canEditDraft" @click="pickFile">
        导入配置…
      </n-button>
      <n-dropdown
        trigger="click"
        :options="exportOptions"
        :disabled="!canExport"
        @select="onExport"
      >
        <n-button size="tiny" data-action="export" :disabled="!canExport">导出配置 ▾</n-button>
      </n-dropdown>
      <n-button size="tiny" data-action="reset" :disabled="!canEditDraft" @click="resetConfig">
        重置为启动配置
      </n-button>
      <input
        ref="fileInput"
        type="file"
        accept=".toml,text/plain"
        class="file"
        data-action="import-file"
        @change="onFile"
      />
    </div>

    <n-alert
      v-if="form.error"
      type="error"
      closable
      class="msg"
      @close="clearMessages"
    >
      {{ form.error }}
    </n-alert>
    <n-alert
      v-else-if="form.message"
      type="info"
      closable
      class="msg"
      @close="clearMessages"
    >
      {{ form.message }}
    </n-alert>

    <SchemaForm />

    <template #footer>
      <div class="actions">
        <n-button
          type="primary"
          :disabled="!canStart"
          :loading="form.starting"
          @click="startRun"
        >
          启动实验
        </n-button>
        <n-button
          v-if="awaiting === 'streams'"
          type="primary"
          data-step="streams"
          :disabled="!canStep"
          :loading="stepBusy"
          @click="step(openStreams)"
        >
          开启 LSL
        </n-button>
        <n-button
          v-if="awaiting === 'paradigm'"
          type="primary"
          data-step="paradigm"
          :disabled="!canStep"
          :loading="stepBusy"
          @click="step(enterParadigm)"
        >
          进入范式
        </n-button>
        <n-button type="error" :disabled="!canStop" @click="stopRun">中止</n-button>
        <span v-if="waitedText" class="waited" data-step="waited">{{ waitedText }}</span>
      </div>
    </template>
  </n-card>
</template>

<style scoped>
.status {
  color: var(--muted);
  font-size: 12px;
}

.msg,
.locked {
  margin-bottom: 10px;
}

.toolbar {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.file {
  display: none;
}

.actions {
  display: flex;
  gap: 10px;
  align-items: center;
}

.waited {
  color: var(--muted);
  font-size: 12px;
}
</style>
