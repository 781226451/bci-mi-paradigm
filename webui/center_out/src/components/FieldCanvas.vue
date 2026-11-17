<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import { serverNow, station } from "@/stores/station";

const canvas = ref<HTMLCanvasElement | null>(null);
let frame = 0;

const field = computed(() => station.state.field ?? null);
const target = computed(() => station.state.target ?? null);

function draw(): void {
  const element = canvas.value;
  if (element === null) {
    return;
  }
  const width = element.clientWidth;
  const height = element.clientHeight;
  const ratio = window.devicePixelRatio || 1;
  const size = Math.max(1, Math.min(width, height));
  element.width = size * ratio;
  element.height = size * ratio;

  const ctx = element.getContext("2d");
  if (ctx === null) {
    return;
  }
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, size, size);

  const info = field.value;
  if (info === null) {
    ctx.fillStyle = "#6e6e73";
    ctx.font = "13px sans-serif";
    ctx.fillText("等待实验窗口…", 12, 24);
    return;
  }

  const pad = 10;
  const scale = (size - 2 * pad) / Math.max(info.window_w, info.window_h);
  const cx = size / 2;
  const cy = size / 2;
  const px = (x: number): number => cx + x * scale;
  const py = (y: number): number => cy - y * scale;
  const radius = Math.max(5, info.target_radius_px * scale);

  const current = target.value;
  const active = (current?.active ?? false) && station.state.phase === "run";
  const waiting = station.state.phase === "wait_center";
  const selected = info.targets.find((item) => item.index === current?.target_index);

  if (selected !== undefined) {
    ctx.beginPath();
    ctx.arc(px(selected.x_px), py(selected.y_px), radius, 0, Math.PI * 2);
    ctx.fillStyle = active ? "#0a84ff" : "#d9d9de";
    ctx.fill();
  }

  const progress = station.state.dwell_progress ?? 0;
  if (active && selected !== undefined && progress > 0.01) {
    ctx.beginPath();
    ctx.arc(
      px(selected.x_px),
      py(selected.y_px),
      radius * 1.18,
      -Math.PI / 2,
      -Math.PI / 2 + Math.PI * 2 * progress,
    );
    ctx.strokeStyle = "#111111";
    ctx.lineWidth = 3;
    ctx.stroke();
  }

  for (const item of info.targets) {
    ctx.beginPath();
    ctx.arc(px(item.x_px), py(item.y_px), radius, 0, Math.PI * 2);
    ctx.lineWidth = 2;
    ctx.strokeStyle = item.index === selected?.index ? "#0a84ff" : "#c7c7cc";
    ctx.stroke();
  }

  ctx.beginPath();
  ctx.arc(cx, cy, Math.max(6, info.start_radius_px * scale), 0, Math.PI * 2);
  ctx.lineWidth = waiting ? 3 : 2;
  ctx.strokeStyle = waiting ? "#ff9f0a" : "#111111";
  ctx.setLineDash(waiting ? [4, 4] : []);
  ctx.stroke();
  ctx.setLineDash([]);

  if (waiting) {
    ctx.fillStyle = "#ff9f0a";
    ctx.font = "12px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(
      "回到中心",
      cx,
      cy - Math.max(12, info.start_radius_px * scale) - 8,
    );
    ctx.textAlign = "start";
  }

  const cursor = station.state.cursor;
  if (cursor !== null && cursor !== undefined) {
    const [x, y] = cursor;
    const flashing = (station.state.flash_until ?? 0) > serverNow();
    ctx.beginPath();
    ctx.arc(px(x), py(y), Math.max(4, size * 0.014), 0, Math.PI * 2);
    ctx.fillStyle = flashing ? "#ff3b30" : "#111111";
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#ffffff";
    ctx.stroke();
  }
}

function loop(): void {
  draw();
  frame = requestAnimationFrame(loop);
}

onMounted(() => {
  loop();
});

onBeforeUnmount(() => {
  cancelAnimationFrame(frame);
});

watch(field, draw, { deep: true });
watch(target, draw, { deep: true });
</script>

<template>
  <div class="field-wrap">
    <canvas ref="canvas" class="field-canvas" />
    <div class="legend">
      <span><i class="swatch target" />激活目标</span>
      <span><i class="swatch idle" />等待回中</span>
      <span><i class="swatch center" />中心起始区</span>
      <span><i class="swatch cursor" />光标</span>
    </div>
  </div>
</template>

<style scoped>
.field-wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.field-canvas {
  width: 100%;
  aspect-ratio: 1 / 1;
  max-height: min(46vh, 420px);
  border-radius: 6px;
  background: #fafafa;
}

.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  color: var(--muted);
  font-size: 12px;
}

.swatch {
  display: inline-block;
  width: 10px;
  height: 10px;
  margin-right: 4px;
  border-radius: 2px;
  vertical-align: -1px;
}

.swatch.target { background: var(--blue); }
.swatch.idle { background: #d9d9de; }
.swatch.center { background: #ff9f0a; border-radius: 50%; }
.swatch.cursor { background: #111111; border-radius: 50%; }
</style>
