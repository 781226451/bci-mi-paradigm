<script setup lang="ts">
import { NInput, NInputNumber, NSelect, NSwitch } from "naive-ui";
import { computed } from "vue";

import type { FieldSchema, FieldValue, SerialPortInfo } from "@/configTypes";

// One input generated from a parameter declaration (form field or device
// parameter).  `unit` is shown after numbers whose range comes from the
// selected device; `free` skips the fixed two-decimal display for them.
const props = defineProps<{
  field: FieldSchema & { unit?: string; free?: boolean };
  modelValue: FieldValue | undefined;
  disabled?: boolean;
  /** Display labels for choice values (device names for family fields). */
  optionLabels?: Record<string, string>;
  hideOptionValues?: boolean;
  serialPorts?: SerialPortInfo[];
}>();

const emit = defineEmits<{
  (event: "update:modelValue", value: FieldValue): void;
}>();

const choices = computed(() =>
  (props.field.options ?? []).map((option) => {
    const label = props.optionLabels?.[option];
    const text = label && !props.hideOptionValues && label !== option ? `${label}（${option}）` : label;
    return { label: text ?? option, value: option };
  }),
);

const ports = computed(() => {
  const listed = (props.serialPorts ?? []).map((item) => ({
    label: item.description ? `${item.device} · ${item.description}` : item.device,
    value: item.device,
  }));
  const current = String(props.modelValue ?? "");
  if (current && !listed.some((item) => item.value === current)) {
    listed.unshift({ label: current, value: current });
  }
  return listed;
});

const precision = computed(() => {
  if (props.field.type === "int") return 0;
  return props.field.free ? undefined : 2;
});
</script>

<template>
  <n-switch
    v-if="field.type === 'bool'"
    :value="modelValue as boolean"
    :disabled="disabled"
    @update:value="emit('update:modelValue', $event)"
  />
  <n-select
    v-else-if="field.type === 'choice'"
    :value="modelValue as string"
    :options="choices"
    :disabled="disabled"
    @update:value="emit('update:modelValue', $event)"
  />
  <n-select
    v-else-if="field.type === 'serial_port'"
    :value="(modelValue as string) || null"
    :options="ports"
    :disabled="disabled"
    filterable
    tag
    clearable
    placeholder="选择或输入串口（例如 COM4）"
    @update:value="emit('update:modelValue', $event ?? '')"
  />
  <n-input-number
    v-else-if="field.type === 'int' || field.type === 'float'"
    :value="modelValue as number"
    :min="field.min ?? undefined"
    :max="field.max ?? undefined"
    :step="field.step ?? (field.type === 'int' ? 1 : 0.1)"
    :precision="precision"
    :disabled="disabled"
    class="number"
    @update:value="emit('update:modelValue', $event ?? 0)"
  >
    <template v-if="field.unit" #suffix>
      <span class="unit">{{ field.unit }}</span>
    </template>
  </n-input-number>
  <n-input
    v-else
    :value="modelValue as string"
    :disabled="disabled"
    @update:value="emit('update:modelValue', $event)"
  />
</template>

<style scoped>
.number {
  width: 100%;
}

.unit {
  color: var(--muted);
  font-size: 12px;
}
</style>
