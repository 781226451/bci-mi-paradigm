<script setup lang="ts">
import { NButton, NCard } from "naive-ui";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import type MediaMTXReader from "@/lib/mediamtx/reader.js";
import { form } from "@/stores/config";
import { fetchMonitorPath } from "@/video/api";
import { setPreviewPath, videoPreview } from "@/video/state";

const statusText = {
  loading: "正在读取监控配置…",
  unconfigured: "尚未开启摄像头预览",
  configError: "无法读取监控配置",
  idle: "点击开始观看",
  connecting: "正在连接监控服务…",
  playing: "播放中",
  waiting: "等待监控画面…",
  retrying: "连接中断，正在重连…",
  forbidden: "无权观看，请检查监控权限",
  unavailable: "监控画面暂不可用",
  unsupported: "当前浏览器无法播放 WebRTC 画面",
};
const retryDelays = [1000, 2000, 4000];
const connectionTimeout = 10000;
const stalledAfter = 5000;
const pathPollInterval = 3000;

const path = computed(() => videoPreview.path);
const video = ref<HTMLVideoElement | null>(null);
const status = ref<keyof typeof statusText>("loading");
const watching = ref(false);
let reader: MediaMTXReader | null = null;
let attempt = 0;
let retries = 0;
let timer: number | undefined;
let frameCallback: number | undefined;
let lastFrame = 0;
let pollTimer: number | undefined;
let polling = false;

function closeAttempt(): void {
  ++attempt;
  window.clearTimeout(timer);
  reader?.close();
  reader = null;
  if (video.value) {
    if (frameCallback !== undefined) video.value.cancelVideoFrameCallback(frameCallback);
    video.value.srcObject = null;
  }
  frameCallback = undefined;
}

function stop(): void {
  watching.value = false;
  closeAttempt();
  if (path.value) status.value = "idle";
}

function onFailure(waiting: boolean): void {
  closeAttempt();
  const delay = retryDelays[retries];
  if (delay === undefined) {
    watching.value = false;
    status.value = "unavailable";
    return;
  }
  status.value = waiting ? "waiting" : "retrying";
  ++retries;
  timer = window.setTimeout(() => void open(), delay);
}

async function open(): Promise<void> {
  if (!watching.value || !path.value) return;
  const currentAttempt = ++attempt;
  const url = new URL(path.value, window.location.origin).href;
  status.value = "connecting";
  timer = window.setTimeout(() => onFailure(true), connectionTimeout);
  try {
    const { default: MediaMTXReader } = await import("@/lib/mediamtx/reader.js");
    if (attempt !== currentAttempt) return;
    reader = new MediaMTXReader({
      url,
      videoOnly: true,
      onTrack: ({ track }) => {
        if (attempt === currentAttempt && video.value && track.kind === "video") {
          const element = video.value;
          element.srcObject = new MediaStream([track]);
          if (typeof element.requestVideoFrameCallback === "function") {
            watchFrames(element, currentAttempt);
          }
        }
      },
      onError: (error) => {
        if (attempt !== currentAttempt) return;
        if (/bad status code (401|403)\b/.test(error)) {
          stop();
          status.value = "forbidden";
          return;
        }
        onFailure(error.includes("stream not found"));
      },
    });
  } catch {
    if (attempt === currentAttempt) {
      stop();
      status.value = "unavailable";
    }
  }
}

function start(): void {
  if (watching.value || !path.value) return;
  if (typeof RTCPeerConnection === "undefined") {
    status.value = "unsupported";
    return;
  }
  watching.value = true;
  retries = 0;
  void open();
}

function markPlaying(): void {
  window.clearTimeout(timer);
  retries = 0;
  status.value = "playing";
}

function checkFrames(): void {
  if (!document.hidden && performance.now() - lastFrame > stalledAfter) {
    onFailure(true);
    return;
  }
  timer = window.setTimeout(checkFrames, 1000);
}

function watchFrames(element: HTMLVideoElement, currentAttempt: number): void {
  const onFrame = (now: number): void => {
    if (currentAttempt !== attempt) return;
    lastFrame = now;
    if (status.value !== "playing") {
      markPlaying();
      timer = window.setTimeout(checkFrames, 1000);
    }
    frameCallback = element.requestVideoFrameCallback(onFrame);
  };
  frameCallback = element.requestVideoFrameCallback(onFrame);
}

function onPlaying(): void {
  const element = video.value;
  if (watching.value && element?.srcObject && !element.requestVideoFrameCallback) markPlaying();
}

async function refreshFromServer(): Promise<void> {
  if (polling) return;
  polling = true;
  const tokenAtStart = videoPreview.startToken;
  try {
    const next = await fetchMonitorPath();
    // An explicit "open camera" while this request was in flight owns the path.
    if (videoPreview.startToken !== tokenAtStart) return;
    if (next !== videoPreview.path) setPreviewPath(next);
    else if (next === null && status.value === "configError") status.value = "unconfigured";
  } catch {
    // A transient polling failure keeps the current stream and retries later.
  } finally {
    polling = false;
  }
}

async function initializeMonitor(): Promise<void> {
  const tokenAtStart = videoPreview.startToken;
  try {
    const next = await fetchMonitorPath();
    if (videoPreview.startToken !== tokenAtStart) return;
    if (next !== videoPreview.path) setPreviewPath(next);
    if (status.value === "loading") status.value = next ? "idle" : "unconfigured";
  } catch {
    if (videoPreview.startToken !== tokenAtStart) return;
    if (status.value === "loading") {
      status.value = videoPreview.path ? "idle" : "configError";
    }
  }
}

function onVisibilityChange(): void {
  lastFrame = performance.now();
  if (!document.hidden) void refreshFromServer();
}

watch(
  () => [videoPreview.path, videoPreview.startToken] as const,
  ([nextPath, nextToken], [previousPath, previousToken]) => {
    const pathChanged = nextPath !== previousPath;
    const startRequested = nextToken !== previousToken;
    if (pathChanged) {
      const wasWatching = watching.value;
      closeAttempt();
      watching.value = false;
      retries = 0;
      status.value = nextPath ? "idle" : "unconfigured";
      if (nextPath && (wasWatching || startRequested)) start();
      return;
    }
    if (startRequested) start();
  },
);

onMounted(() => {
  window.addEventListener("pagehide", stop);
  document.addEventListener("visibilitychange", onVisibilityChange);
  void initializeMonitor();
  pollTimer = window.setInterval(() => {
    if (!document.hidden) void refreshFromServer();
  }, pathPollInterval);
});

onBeforeUnmount(() => {
  window.clearInterval(pollTimer);
  window.removeEventListener("pagehide", stop);
  document.removeEventListener("visibilitychange", onVisibilityChange);
  stop();
});
</script>

<template>
  <n-card title="实时监控" size="small" role="region" aria-label="实时监控">
    <template #header-extra>
      <n-button v-if="watching" size="small" @click="stop">停止观看</n-button>
      <n-button v-else size="small" :disabled="!path" @click="start">开始观看</n-button>
    </template>
    <div :class="{ viewer: path }">
      <video v-if="path" ref="video" autoplay muted playsinline aria-label="实时监控画面" @playing="onPlaying" />
      <div v-if="!path" class="configuration">
        <span role="status" data-monitor-status>{{ statusText[status] }}</span>
        <span v-if="status === 'unconfigured'" class="configuration-hint">
          {{
            form.control
              ? "在左侧「会话」分组的相机序列号旁点击「查询摄像头」，选择相机后点击「开启并预览」"
              : "请在实验电脑的控制台上点击「查询摄像头 → 开启并预览」，随后点击「开始观看」"
          }}
        </span>
      </div>
      <span v-else :class="['status', { playing: status === 'playing' }]" role="status" data-monitor-status>
        {{ statusText[status] }}
      </span>
    </div>
  </n-card>
</template>

<style scoped>
.configuration {
  display: flex;
  flex-direction: column;
  gap: 4px;
  color: var(--muted);
  font-size: 13px;
}

.configuration-hint {
  font-size: 12px;
}

.viewer {
  position: relative;
  display: grid;
  place-items: center;
  aspect-ratio: 16 / 9;
  overflow: hidden;
  border-radius: 6px;
  background: #101216;
  color: #fff;
}

.viewer video {
  position: absolute;
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.status {
  position: relative;
  padding: 3px 8px;
  border-radius: 4px;
  background: rgba(16, 18, 22, 0.8);
  font-size: 12px;
}

.status.playing {
  position: absolute;
  right: 8px;
  bottom: 8px;
}
</style>
