<script setup lang="ts">
import { NButton, NFormItem, NInputNumber, NModal, NSelect } from "naive-ui";
import { computed, ref } from "vue";

import { form } from "@/stores/config";
import { connectReward, device, testReward } from "@/stores/reward";

const show = ref(false);
const port = ref("");
const baud = ref(9600);
const message = ref("");
const busy = ref(false);

const mode = computed(() => String(form.values.reward ?? "serial"));
const status = computed(() => device());

const portOptions = computed(() =>
  (status.value.ports ?? []).map((item) => ({
    label: `${item.device}${item.description ? ` · ${item.description}` : ""}`,
    value: item.device,
  })),
);

const statusText = computed(() => {
  const current = status.value;
  if (mode.value === "off") {
    return "奖励已关闭，不发送";
  }
  if (mode.value === "test") {
    return "test 模式：只写入 reward_out.txt，不使用串口";
  }
  if (current.error !== null) {
    return `${mode.value} 初始化失败：${current.error}`;
  }
  if (mode.value !== "serial") {
    return `${mode.value}：实验启动时由该设备后端初始化`;
  }
  return `运行时打开 ${current.port} @ ${current.baud} baud（实验结束关闭）`;
});

const statusClass = computed(() => (status.value.error !== null ? "err" : ""));

function open(): void {
  port.value = status.value.port || "";
  baud.value = status.value.baud || 9600;
  message.value = "";
  show.value = true;
}

async function connect(): Promise<void> {
  if (!port.value.trim()) {
    message.value = "请填写串口";
    return;
  }
  busy.value = true;
  const error = await connectReward(port.value.trim(), baud.value);
  busy.value = false;
  if (error) {
    message.value = error;
    return;
  }
  show.value = false;
  message.value = `已保存 ${port.value} @ ${baud.value} baud（实验启动时打开）`;
}

async function selfTest(): Promise<void> {
  message.value = "发送中…";
  message.value = await testReward({
    reward: mode.value,
    reward_magnitude: form.values.reward_magnitude,
    reward_unit: form.values.reward_unit,
  });
}
</script>

<template>
  <div class="device" data-device="reward">
    <div class="row">
      <span class="status" :class="statusClass" :title="statusText">{{ statusText }}</span>
      <n-button
        v-if="mode === 'serial'"
        size="tiny"
        @click="open"
      >
        奖励串口…
      </n-button>
      <n-button size="tiny" :disabled="mode === 'off'" @click="selfTest">测试一次</n-button>
    </div>
    <div class="msg">{{ message }}</div>

    <n-modal v-model:show="show" preset="dialog" title="奖励串口配置">
      <n-form-item label="串口" label-placement="left" :show-feedback="false" class="compact">
        <n-select
          v-model:value="port"
          :options="portOptions"
          tag
          filterable
          placeholder="COM3"
        />
      </n-form-item>
      <n-form-item label="波特率" label-placement="left" :show-feedback="false" class="compact">
        <n-input-number v-model:value="baud" :min="300" :max="2000000" :step="1" />
      </n-form-item>
      <p class="hint">
        {{
          (status.ports ?? []).length
            ? "检测到：" + status.ports.map((item) => item.device).join(", ")
            : "没有检测到串口，请确认 USB 已插好"
        }}
      </p>
      <p v-if="message" class="message">{{ message }}</p>
      <template #action>
        <n-button :loading="busy" type="primary" @click="connect">保存</n-button>
        <n-button @click="show = false">取消</n-button>
      </template>
    </n-modal>
  </div>
</template>

<style scoped>
.device {
  margin-top: 6px;
}

.row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.status {
  flex: 1;
  min-width: 160px;
  color: var(--muted);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status.on { color: var(--green); }
.status.err { color: var(--red); }

.msg {
  color: var(--muted);
  font-size: 12px;
  min-height: 16px;
}

.compact {
  margin-bottom: 8px;
}

.hint {
  color: var(--muted);
  font-size: 12px;
  margin: 4px 0 0;
}

.message {
  color: var(--red);
  font-size: 12px;
  margin: 6px 0 0;
}
</style>
