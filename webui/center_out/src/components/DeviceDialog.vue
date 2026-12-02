<script setup lang="ts">
import { NButton, NFormItem, NModal } from "naive-ui";
import { computed, reactive, ref } from "vue";

import SchemaField from "@/components/SchemaField.vue";
import SourceBadge from "@/components/SourceBadge.vue";
import type { FieldValue } from "@/configTypes";
import {
  describeDevice,
  deviceParams,
  devicePath,
  deviceSpec,
  editPayload,
  form,
  readOnly,
  rewardInfo,
  selectedKind,
  setDeviceParams,
  validateDevice,
} from "@/stores/config";
import { testReward } from "@/stores/reward";
import { station } from "@/stores/station";

// The parameters of the selected device of one family (input or reward),
// rendered from that device's declarations and validated by the server.
const props = defineProps<{ family: string }>();

const show = ref(false);
const saving = ref(false);
const testing = ref(false);
const message = ref("");
const error = ref<{ message: string; param?: string } | null>(null);
const draft = reactive<Record<string, FieldValue>>({});

const kind = computed(() => selectedKind(props.family));
const spec = computed(() => deviceSpec(props.family, kind.value));
const params = computed(() => spec.value?.params ?? []);
const current = computed(() => deviceParams(props.family, kind.value));
const disabled = computed(() => readOnly());
const isReward = computed(() => props.family === "reward");
const inactive = computed(() => isReward.value && rewardInfo(kind.value).active === false);
const runtimeError = computed(() => {
  const status = station.rewardDevice;
  return isReward.value && status?.error && status.kind === kind.value ? status.error : "";
});

const summary = computed(() => {
  if (!spec.value) return kind.value ? `${kind.value}（未注册的设备）` : "–";
  if (inactive.value) return `${spec.value.label}：奖励已关闭，不发送`;
  const text = describeDevice(props.family, kind.value, current.value);
  if (runtimeError.value) return `${text} · 初始化失败：${runtimeError.value}`;
  return params.value.length ? text : `${text} · 无需额外参数`;
});

const title = computed(() => `配置${spec.value?.label ?? kind.value}`);

function open(): void {
  error.value = null;
  for (const key of Object.keys(draft)) {
    delete draft[key];
  }
  Object.assign(draft, current.value);
  show.value = true;
}

function edit(param: string, value: FieldValue): void {
  draft[param] = value;
  if (error.value?.param === param) error.value = null;
}

async function confirm(): Promise<void> {
  if (disabled.value) {
    show.value = false;
    return;
  }
  if (saving.value) return;
  const family = props.family;
  const device = kind.value;
  saving.value = true;
  error.value = null;
  try {
    const result = await validateDevice(family, device, { ...draft });
    if (!show.value || device !== kind.value) return;
    if (!result.ok) {
      const prefix = `${devicePath(family, device, "")}`;
      const param = result.field?.startsWith(prefix) ? result.field.slice(prefix.length) : "";
      const known = params.value.some((item) => item.name === param);
      error.value = { message: result.error ?? "设备参数无效", param: known ? param : undefined };
      return;
    }
    const names = new Set(params.value.map((item) => item.name));
    const accepted = Object.fromEntries(
      Object.entries(result.params ?? draft).filter(([name]) => names.has(name)),
    ) as Record<string, FieldValue>;
    setDeviceParams(family, device, accepted);
    message.value = `${spec.value?.label ?? device} 参数已保存（实验启动时使用）`;
    show.value = false;
  } finally {
    saving.value = false;
  }
}

async function selfTest(): Promise<void> {
  testing.value = true;
  message.value = "发送中…";
  try {
    message.value = await testReward(editPayload());
  } finally {
    testing.value = false;
  }
}
</script>

<template>
  <div class="device" :data-device="family">
    <div class="row">
      <span class="status" :class="runtimeError ? 'err' : ''" :title="summary">{{ summary }}</span>
      <n-button
        size="tiny"
        :disabled="params.length === 0"
        @click="open"
      >
        {{ params.length ? (disabled ? "查看…" : "配置…") : "无需配置" }}
      </n-button>
      <n-button
        v-if="isReward"
        size="tiny"
        :disabled="!form.control || inactive || testing"
        :loading="testing"
        @click="selfTest"
      >
        测试一次
      </n-button>
    </div>
    <div v-if="message" class="msg">{{ message }}</div>

    <n-modal
      v-model:show="show"
      preset="dialog"
      :title="title"
      style="width: 520px"
    >
      <div class="dialog" :data-dialog="family">
        <n-form-item
          v-for="param in params"
          :key="param.name"
          :data-field="param.name"
          label-placement="left"
          label-width="130"
          :show-feedback="error?.param === param.name"
          :validation-status="error?.param === param.name ? 'error' : undefined"
          :feedback="error?.param === param.name ? error.message : undefined"
          class="compact"
        >
          <template #label>
            <span class="field-label">{{ param.label }}</span>
            <SourceBadge :path="devicePath(family, kind, param.name)" />
          </template>
          <div class="control">
            <SchemaField
              :field="param"
              :model-value="draft[param.name]"
              :disabled="disabled"
              :serial-ports="form.serialPorts"
              @update:model-value="edit(param.name, $event)"
            />
            <span v-if="param.hint" class="hint">{{ param.hint }}</span>
          </div>
        </n-form-item>
        <p v-if="error && !error.param" class="message" role="alert">{{ error.message }}</p>
        <p v-if="disabled" class="note">
          {{ form.locked ? "按快照重跑：参数已锁定" : "当前不可修改参数" }}
        </p>
      </div>
      <template #action>
        <n-button v-if="!disabled" type="primary" :loading="saving" @click="confirm">确定</n-button>
        <n-button @click="show = false">{{ disabled ? "关闭" : "取消" }}</n-button>
      </template>
    </n-modal>
  </div>
</template>

<style scoped>
.device {
  margin: 2px 0 8px;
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

.status.err {
  color: var(--red);
}

.msg {
  color: var(--muted);
  font-size: 12px;
  min-height: 16px;
}

.compact {
  margin-bottom: 8px;
}

.control {
  width: 100%;
}

.hint {
  display: block;
  color: var(--muted);
  font-size: 11px;
  margin-top: 2px;
}

.message {
  color: var(--red);
  font-size: 12px;
  margin: 6px 0 0;
}

.note {
  color: var(--muted);
  font-size: 12px;
  margin: 6px 0 0;
}
</style>
