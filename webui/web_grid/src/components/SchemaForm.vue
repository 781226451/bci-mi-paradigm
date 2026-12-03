<script setup lang="ts">
import { NForm, NFormItem } from "naive-ui";
import { computed } from "vue";

import DeviceDialog from "@/components/DeviceDialog.vue";
import SchemaField from "@/components/SchemaField.vue";
import SourceBadge from "@/components/SourceBadge.vue";
import { bpsCumulativeScopeLabels, bpsRollingClockLabels } from "@/lib/blockMetrics";
import {
  effectiveField,
  fieldDisabled,
  fieldValue,
  form,
  setValue,
} from "@/stores/config";

// The form is generated from the server schema: groups and fields in the
// server's order; a device-selection field is followed by its device dialog.
const groups = computed(() =>
  form.groups
    .map((group) => ({
      title: group.title,
      fields: group.fields
        .filter((field) => {
          const mode = fieldValue("bps_mode");
          if (field.name === "bps_cumulative_scope") return mode === "cumulative";
          if (field.name === "bps_rolling_clock" || field.name === "bps_window_seconds") {
            return mode === "rolling";
          }
          return true;
        })
        .map(effectiveField),
    }))
    .filter((group) => group.fields.length > 0),
);

function optionLabels(name: string, family: string | undefined): Record<string, string> | undefined {
  if (name === "bps_mode") {
    return { cumulative: "Cumulative", rolling: "Rolling", neuralink: "Neuralink" };
  }
  if (name === "bps_cumulative_scope") return bpsCumulativeScopeLabels;
  if (name === "bps_rolling_clock") return bpsRollingClockLabels;
  if (!family) return undefined;
  const devices = form.families[family]?.devices ?? {};
  return Object.fromEntries(Object.entries(devices).map(([kind, spec]) => [kind, spec.label]));
}
</script>

<template>
  <n-form
    v-if="form.loaded"
    class="schema-form"
    label-placement="left"
    label-width="150"
    size="small"
    :show-feedback="false"
  >
    <section v-for="group in groups" :key="group.title" class="group" :data-group="group.title">
      <h3 class="group-title">{{ group.title }}</h3>
      <template v-for="field in group.fields" :key="field.name">
        <n-form-item
          :data-field="field.name"
          class="row"
          :validation-status="form.errorField === field.name ? 'error' : undefined"
        >
          <template #label>
            <span class="label">{{ field.label }}</span>
            <SourceBadge :path="field.name" />
            <span v-if="field.hint" class="hint">{{ field.hint }}</span>
          </template>

          <SchemaField
            :field="field"
            :model-value="fieldValue(field.name)"
            :disabled="fieldDisabled(field.name)"
            :option-labels="optionLabels(field.name, field.family)"
            :hide-option-values="group.title === 'BPS'"
            :serial-ports="form.serialPorts"
            @update:model-value="setValue(field.name, $event)"
          />
        </n-form-item>
        <DeviceDialog v-if="field.family" :family="field.family" />
      </template>
    </section>
  </n-form>
</template>

<style scoped>
.schema-form {
  max-height: 56vh;
  overflow: auto;
  padding-right: 6px;
}

.group {
  margin-bottom: 6px;
}

.group-title {
  margin: 10px 0 4px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 700;
}

.row {
  margin-bottom: 2px;
}

.label {
  font-size: 13px;
}

.hint {
  display: block;
  color: var(--muted);
  font-size: 11px;
}

/* On a single-column layout the card can grow with the page instead of
   scrolling inside 56vh. */
@media (max-width: 1000px) {
  .schema-form {
    max-height: none;
    overflow: visible;
  }
}
</style>
