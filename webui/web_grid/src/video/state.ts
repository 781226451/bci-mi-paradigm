// Shared state between the camera picker and the live preview card.

import { reactive } from "vue";

export interface VideoPreviewState {
  /** Same-origin WHEP path shown by the preview card. */
  path: string | null;
  /** Camera whose preview was most recently activated (empty for env fallback). */
  serial: string;
  /** Incremented when the operator explicitly starts a preview; the card then plays. */
  startToken: number;
}

export const videoPreview = reactive<VideoPreviewState>({
  path: null,
  serial: "",
  startToken: 0,
});

/** Adopt a path discovered from the server without forcing playback. */
export function setPreviewPath(path: string | null): void {
  if (videoPreview.path === path) return;
  videoPreview.path = path;
  if (path === null) videoPreview.serial = "";
}

/** Show the preview of the camera that the operator just opened and start it. */
export function activatePreview(path: string, serial: string): void {
  videoPreview.path = path;
  videoPreview.serial = serial;
  videoPreview.startToken += 1;
}
