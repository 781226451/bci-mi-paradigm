<script setup lang="ts">
import { NAlert, NButton, NInput, NModal, NSpin, NTag } from "naive-ui";
import { computed, ref } from "vue";

import type { FieldValue } from "@/configTypes";
import { form } from "@/stores/config";
import { fetchCameras, openCameraPreview, type CameraInfo } from "@/video/api";
import { activatePreview } from "@/video/state";

// The serial-number field of the session video.  The input stays editable;
// the button opens a camera list queried from camera-service.  On consoles
// with live preview, choosing a camera opens it and starts its WebRTC stream.
const props = defineProps<{
  modelValue: FieldValue | undefined;
  disabled?: boolean;
}>();

const emit = defineEmits<{
  (event: "update:modelValue", value: FieldValue): void;
}>();

const previewSupported = computed(() => form.capabilities?.video_preview === true);
const currentCamera = computed(() => String(props.modelValue ?? ""));
const cameraOpen = ref(false);
const cameras = ref<CameraInfo[]>([]);
const cameraLoading = ref(false);
const cameraError = ref("");
const openingSerial = ref("");
const openError = ref("");
let cameraQuery = 0;

async function queryCameras(): Promise<void> {
  const query = ++cameraQuery;
  cameraLoading.value = true;
  cameraError.value = "";
  openError.value = "";
  try {
    const found = await fetchCameras();
    if (query !== cameraQuery) return;
    cameras.value = found;
  } catch (err) {
    if (query !== cameraQuery) return;
    cameras.value = [];
    cameraError.value = err instanceof Error ? err.message : String(err);
  } finally {
    if (query === cameraQuery) cameraLoading.value = false;
  }
}

function openCameraLookup(): void {
  if (props.disabled) return;
  cameraOpen.value = true;
  cameras.value = [];
  cameraError.value = "";
  openError.value = "";
  void queryCameras();
}

function cameraIsCurrent(camera: CameraInfo): boolean {
  return camera.serial === currentCamera.value;
}

function cameraTitle(camera: CameraInfo): string {
  return camera.name || camera.model || `摄像头 ${camera.serial}`;
}

function cameraSelectable(camera: CameraInfo): boolean {
  if (props.disabled || openingSerial.value) return false;
  if (camera.connected === false || camera.recording != null) return false;
  return previewSupported.value || !cameraIsCurrent(camera);
}

function cameraBlockedReason(camera: CameraInfo): string {
  if (props.disabled) return "当前不可修改参数";
  if (openingSerial.value) return "正在打开摄像头";
  if (cameraIsCurrent(camera) && !previewSupported.value) return "当前已填写该摄像头的序列号";
  if (camera.connected === false) return "摄像头未连接";
  if (camera.recording != null) return "摄像头正在录制，请先停止现有录制";
  return previewSupported.value
    ? `打开摄像头 ${camera.serial} 并启动预览`
    : `选择摄像头 ${camera.serial}`;
}

async function chooseCamera(camera: CameraInfo): Promise<void> {
  if (!cameraSelectable(camera)) return;
  if (!previewSupported.value) {
    emit("update:modelValue", camera.serial);
    cameraOpen.value = false;
    return;
  }
  const serial = camera.serial;
  openingSerial.value = serial;
  openError.value = "";
  try {
    const opened = await openCameraPreview(serial);
    emit("update:modelValue", opened.serial);
    activatePreview(opened.whep_path, opened.serial);
    cameraOpen.value = false;
  } catch (err) {
    openError.value = err instanceof Error ? err.message : String(err);
  } finally {
    if (openingSerial.value === serial) openingSerial.value = "";
  }
}
</script>

<template>
  <div class="video-camera-field">
    <n-input
      :value="modelValue as string"
      :disabled="disabled"
      placeholder="留空则不使用摄像头"
      @update:value="emit('update:modelValue', $event)"
    />
    <n-button
      size="small"
      data-action="query-cameras"
      :disabled="disabled"
      @click="openCameraLookup"
    >
      查询摄像头
    </n-button>
  </div>

  <n-modal
    v-model:show="cameraOpen"
    preset="card"
    title="选择摄像头"
    data-modal="cameras"
    :style="{ width: 'min(640px, calc(100vw - 32px))' }"
    :mask-closable="!cameraLoading && !openingSerial"
  >
    <p class="camera-intro">
      {{
        previewSupported
          ? "选择后会立即打开摄像头并启动预览；只有开启「保存范式视频」，进入范式后才会开始录像。"
          : "选择本次会话使用的摄像头；开启「保存范式视频」后，范式运行时会录制该摄像头。"
      }}
    </p>
    <div class="camera-toolbar">
      <span class="camera-note">来自本机 camera-service</span>
      <n-button
        size="tiny"
        data-action="refresh-cameras"
        :loading="cameraLoading"
        :disabled="openingSerial !== ''"
        @click="queryCameras"
      >
        刷新
      </n-button>
    </div>
    <n-alert v-if="openError" type="error" class="camera-alert" data-camera-open-error>
      {{ openError }}
    </n-alert>
    <n-alert v-if="cameraError" type="error" class="camera-alert" data-camera-error>
      {{ cameraError }}
    </n-alert>
    <div v-if="cameraLoading" class="camera-state" role="status">
      <n-spin size="small" />
      <span>正在查询摄像头…首次查询可能需要十几秒</span>
    </div>
    <div v-else-if="!cameraError && !cameras.length" class="camera-state" role="status">
      <span>未发现摄像头。请确认相机已连接，camera-service 正在运行。</span>
    </div>
    <ul v-else-if="!cameraError" class="camera-list">
      <li
        v-for="camera in cameras"
        :key="camera.serial"
        class="camera-row"
        :data-camera-serial="camera.serial"
      >
        <div class="camera-info">
          <div class="camera-name">{{ cameraTitle(camera) }}</div>
          <div class="camera-meta">
            序列号 {{ camera.serial }}
            <template v-if="camera.model"> · {{ camera.model }}</template>
            <template v-if="camera.transport"> · {{ camera.transport }}</template>
            <template v-if="camera.usb_port"> · USB {{ camera.usb_port }}</template>
          </div>
          <div class="camera-tags">
            <n-tag v-if="cameraIsCurrent(camera)" size="tiny" type="info" :bordered="false">
              当前
            </n-tag>
            <n-tag v-if="camera.connected !== false" size="tiny" type="success" :bordered="false">
              已连接
            </n-tag>
            <n-tag v-else size="tiny" type="warning" :bordered="false">未连接</n-tag>
            <n-tag v-if="camera.open" size="tiny" type="info" :bordered="false">已打开</n-tag>
            <n-tag v-if="camera.frame" size="tiny" :bordered="false">
              {{ camera.frame.width }}×{{ camera.frame.height }}
            </n-tag>
            <n-tag v-if="camera.frame_rate" size="tiny" :bordered="false">
              {{ camera.frame_rate.toFixed(1) }} fps
            </n-tag>
            <n-tag v-if="camera.recording" size="tiny" type="warning" :bordered="false">
              正在录制
            </n-tag>
            <n-tag v-if="camera.webrtc" size="tiny" :bordered="false">推流中</n-tag>
          </div>
        </div>
        <n-button
          size="small"
          type="primary"
          data-action="select-camera"
          :loading="openingSerial === camera.serial"
          :disabled="!cameraSelectable(camera)"
          :title="cameraBlockedReason(camera)"
          @click="chooseCamera(camera)"
        >
          {{ previewSupported ? "开启并预览" : cameraIsCurrent(camera) ? "当前" : "选择" }}
        </n-button>
      </li>
    </ul>
  </n-modal>
</template>

<style scoped>
.video-camera-field {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}

.video-camera-field :deep(.n-input) {
  flex: 1;
  min-width: 0;
}

.camera-intro {
  margin: 0 0 8px;
  color: var(--muted);
  font-size: 12px;
}

.camera-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.camera-note {
  color: var(--muted);
  font-size: 12px;
}

.camera-alert {
  margin-bottom: 8px;
}

.camera-state {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 18px 4px;
  color: var(--muted);
  font-size: 13px;
}

.camera-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 55vh;
  margin: 0;
  padding: 0;
  overflow: auto;
  list-style: none;
}

.camera-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
}

.camera-info {
  min-width: 0;
}

.camera-name {
  font-size: 13px;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.camera-meta {
  margin-top: 2px;
  color: var(--muted);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.camera-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 6px;
}

.camera-row :deep(.n-button) {
  flex: none;
}
</style>
