<script setup lang="ts">
import {
  NButton,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NSelect,
  NSwitch,
} from "naive-ui";
import { computed, reactive, ref } from "vue";

import {
  defaultDeviceConfig,
  form,
  rewardDeviceOverrides,
  setRewardDeviceConfig,
} from "@/stores/config";
import { device, testReward } from "@/stores/reward";

const genericShow = ref(false);
const message = ref("");
const draft = reactive<Record<string, any>>({});

const mode = computed(() => String(form.values.reward ?? "serial"));
const status = computed(() => device());
const schema = computed(
  () =>
    form.rewardForms[mode.value]?.config_fields ??
    form.rewardDevices[mode.value]?.config_fields ??
    [],
);

const statusText = computed(() => {
  const current = status.value;
  if (mode.value === "off") {
    return "奖励已关闭，不发送";
  }
  if (mode.value === "test") {
    return "test 模式：记录模拟奖励";
  }
  if (current.error !== null) {
    return `${mode.value} 初始化失败：${current.error}`;
  }
  if (mode.value === "serial") {
    const port = form.rewardDeviceConfig.reward_port ?? current.port;
    const baud = form.rewardDeviceConfig.reward_baud ?? current.baud;
    return `运行时打开 ${port} @ ${baud} baud（实验结束关闭）`;
  }
  return `${mode.value}：实验启动时由该设备后端初始化`;
});

const statusClass = computed(() => (status.value.error !== null ? "err" : ""));

function openGeneric(): void {
  const defaults = defaultDeviceConfig(mode.value);
  for (const key of Object.keys(draft)) {
    delete draft[key];
  }
  for (const field of schema.value) {
    const current = form.rewardDeviceConfig[field.name];
    draft[field.name] = current ?? defaults[field.name];
  }
  genericShow.value = true;
}

function saveGeneric(): void {
  setRewardDeviceConfig({ ...draft });
  genericShow.value = false;
  message.value = `${mode.value} 设备配置已保存（实验启动时使用）`;
}

function fieldOptions(
  field: { type: string; options?: string[] },
): { label: string; value: string }[] {
  if (field.type === "serial_port") {
    return (status.value.ports ?? []).map((item) => ({
      label: `${item.device}${item.description ? ` · ${item.description}` : ""}`,
      value: item.device,
    }));
  }
  return (field.options ?? []).map((value) => ({ label: value, value }));
}

async function selfTest(): Promise<void> {
  message.value = "发送中…";
  message.value = await testReward({
    reward: mode.value,
    reward_magnitude: form.values.reward_magnitude,
    reward_unit: form.values.reward_unit,
    reward_device_config: rewardDeviceOverrides(),
  });
}
</script>

<template>
  <div class="device" data-device="reward">
    <div class="row">
      <span class="status" :class="statusClass" :title="statusText">{{ statusText }}</span>
      <n-button
        v-if="schema.length"
        size="tiny"
        :disabled="!form.control"
        @click="openGeneric"
      >
        设备配置…
      </n-button>
      <n-button size="tiny" :disabled="!form.control || mode === 'off'" @click="selfTest">
        测试一次
      </n-button>
    </div>
    <div class="msg">{{ message }}</div>

    <n-modal
      v-model:show="genericShow"
      preset="dialog"
      :title="`${mode} 设备配置`"
      positive-text="保存"
      negative-text="取消"
      @positive-click="saveGeneric"
    >
      <n-form-item
        v-for="field in schema"
        :key="field.name"
        :label="field.label"
        label-placement="left"
        :show-feedback="false"
        class="compact"
      >
        <n-select
          v-if="field.type === 'choice' || field.type === 'serial_port'"
          v-model:value="draft[field.name]"
          :options="fieldOptions(field)"
          :tag="field.type === 'serial_port'"
          :filterable="field.type === 'serial_port'"
        />
        <n-switch
          v-else-if="field.type === 'bool'"
          v-model:value="draft[field.name]"
        />
        <n-input-number
          v-else-if="field.type === 'int' || field.type === 'float'"
          v-model:value="draft[field.name]"
          :min="field.min ?? undefined"
          :max="field.max ?? undefined"
          :step="field.step ?? undefined"
        />
        <n-input v-else v-model:value="draft[field.name]" />
      </n-form-item>
      <p v-if="schema.length" class="hint">
        这些参数在实验启动时交给 {{ mode }} 后端；self-test 也使用同一组值。
      </p>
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
