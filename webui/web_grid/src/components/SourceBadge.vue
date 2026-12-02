<script setup lang="ts">
import { computed } from "vue";

import { sourceLabel, sourceOf, sourceTitle } from "@/stores/config";

// Where the value at `path` came from (default, config file, CLI, import ...);
// the tooltip names the file when there is one.  Program defaults carry no
// badge, so only values that were set somewhere stand out.
const props = defineProps<{ path: string }>();

const source = computed(() => sourceOf(props.path));
</script>

<template>
  <span
    v-if="source.kind !== 'default'"
    class="source"
    :class="`source-${source.kind}`"
    :data-source="source.kind"
    :title="sourceTitle(path)"
  >
    {{ sourceLabel(source.kind) }}
  </span>
</template>

<style scoped>
.source {
  display: inline-block;
  margin-left: 6px;
  padding: 0 4px;
  color: var(--blue);
  border: 1px solid color-mix(in srgb, var(--blue), transparent 65%);
  border-radius: 4px;
  font-size: 10px;
  line-height: 15px;
  vertical-align: middle;
}

.source-device_default {
  color: var(--muted);
  border-color: color-mix(in srgb, var(--muted), transparent 70%);
}

.source-webui {
  color: var(--orange);
  border-color: color-mix(in srgb, var(--orange), transparent 60%);
}

.source-import,
.source-replay,
.source-replay_override {
  color: var(--purple);
  border-color: color-mix(in srgb, var(--purple), transparent 60%);
}
</style>
