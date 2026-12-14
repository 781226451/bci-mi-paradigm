<script setup lang="ts">
import { NAlert, NButton, NCard, NDropdown, NModal } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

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
const idle = computed(() => station.connected && form.control && !busy.value && form.loaded && !form.starting);
const canStart = computed(() => idle.value);
const canStop = computed(() => form.control && ["pending", "starting", "running"].includes(station.status) && !station.outcome);
// Import and reset rewrite the server draft: not in replay mode.
const canEditDraft = computed(() => idle.value && !form.locked && !form.working);
const canExport = computed(() => form.loaded && !form.working);

// Startup steps: the session waits with its configuration locked (open the
// LSL streams), then with the streams open (enter the paradigm).
const awaiting = computed(() => awaitingStep());
const stepBusy = ref(false);
const canStep = computed(() => form.control && !stepBusy.value && station.status === "starting");

const now = ref(serverNow());
const timer = window.setInterval(() => {
  now.value = serverNow();
}, 1000);
onBeforeUnmount(() => window.clearInterval(timer));

const waitedText = computed(() => {
  const since = Number(station.startup.await_since ?? 0);
  if (!awaiting.value || !since) return "";
  const seconds = Math.max(0, Math.floor(now.value - since));
  const minutes = Math.floor(seconds / 60);
  return minutes ? `已等待 ${minutes} 分 ${seconds % 60} 秒` : `已等待 ${seconds} 秒`;
});

// A step button stays busy until the page sees the session move on (or the
// request was refused), so the second click of a double click lands on a busy
// button rather than on a stale one (a misleading 409).  Never longer than
// STEP_SETTLE_MS, should the live update not arrive or the request hang.
//
// Each click has its own number: its fallback timer and its refusal only ever
// release that click's busy state.  The live update can come before the
// response, and the operator may then start the next step while the previous
// request is still settling - a late result must not release the next one.
const STEP_SETTLE_MS = 3000;
let settleTimer: number | undefined;
let stepId = 0;

function releaseStep(): void {
  window.clearTimeout(settleTimer);
  settleTimer = undefined;
  stepBusy.value = false;
}

async function step(action: () => Promise<boolean>): Promise<void> {
  if (stepBusy.value) return;
  const id = ++stepId;
  releaseStep(); // no earlier click's timer may outlive it
  stepBusy.value = true;
  settleTimer = window.setTimeout(() => {
    if (id === stepId) releaseStep();
  }, STEP_SETTLE_MS);
  const allowed = await action();
  if (!allowed && id === stepId) releaseStep(); // refused: the error is shown
}

watch(awaiting, () => {
  if (stepBusy.value) releaseStep();
});
onBeforeUnmount(() => window.clearTimeout(settleTimer));

// Step 3 is there to check that a recorder (e.g. LabRecorder) is connected to
// the state stream.  Entering while no client is connected asks first: that
// catches a forgotten check, and a double click on “开启 LSL” whose second
// click lands on “进入范式” (no recorder can have connected that fast).
const confirmEnter = ref(false);
let confirmationRunId: string | null = null;

function onEnter(): void {
  const runId = station.runId;
  if (!runId) return;
  if (station.lsl?.live && !station.lsl.consumers) {
    confirmationRunId = runId;
    confirmEnter.value = true;
    return;
  }
  void step(() => enterParadigm(runId));
}

function enterAnyway(): void {
  const runId = confirmationRunId;
  confirmEnter.value = false;
  if (runId) void step(() => enterParadigm(runId));
}

watch([awaiting, () => station.runId], ([value, runId]) => {
  if (value !== "paradigm" || runId !== confirmationRunId) confirmEnter.value = false;
});

const fileInput = ref<HTMLInputElement | null>(null);

const exportOptions = [
  { label: "实验文件（experiment.toml）", key: "experiment" },
  { label: "设备文件（devices.toml）", key: "device" },
  { label: "会话配置（session-config.toml）", key: "session" },
];

const statusText = computed(() => {
  if (form.starting) return "正在启动实验…";
  // A read-only panel (control=false) cannot press the step buttons.
  if (awaiting.value === "streams") {
    return form.control ? "配置已锁定：确认后点“开启 LSL”" : "配置已锁定：等待操作员开启 LSL";
  }
  if (station.lsl?.opening) return "正在创建 LSL 状态流…";
  if (awaiting.value === "paradigm") {
    if (!form.control) return "等待操作员进入范式";
    if (station.lsl?.live) return "LSL 已就绪：确认录制软件已连接后点“进入范式”";
    // Without the state stream, step 2 was skipped: nothing to check first.
    // (A stream that cannot be created fails the run, so it never waits here.)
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
        <!-- The buttons that come and go stay last: when one disappears only
             what follows it moves, so "中止" can never slide under the cursor
             (the second click of a double click on a step button). -->
        <n-button type="error" :disabled="!canStop" data-action="stop" @click="stopRun">
          中止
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
          @click="onEnter"
        >
          进入范式
        </n-button>
        <!-- Not closed by a click outside: the second click of a double click
             on "进入范式" lands on the mask and would close it at once.
             Esc and "取消" still close it. -->
        <n-modal
          v-model:show="confirmEnter"
          preset="dialog"
          type="warning"
          :mask-closable="false"
          title="暂无客户端连接状态流"
          positive-text="仍要进入"
          negative-text="取消"
          data-confirm="enter"
          @positive-click="enterAnyway"
        >
          还没有任何 LSL 客户端（如 LabRecorder）连接本次的状态流。仍要进入范式吗？
        </n-modal>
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
