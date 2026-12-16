// Browser access to video features, proxied through the Python control panel.

/** One camera as reported by camera-service's ``GET /api/cameras``. */
export interface CameraInfo {
  serial: string;
  name?: string;
  model?: string;
  transport?: string;
  usb_port?: string | null;
  connected?: boolean;
  open?: boolean;
  frame?: { width: number; height: number } | null;
  frame_rate?: number | null;
  recording?: { path: string; duration_s: number } | null;
  webrtc?: { viewer_url?: string; whep_url?: string; viewers?: number } | null;
  [key: string]: unknown;
}

export interface CameraPreviewResult {
  serial: string;
  whep_path: string;
}

const WHEP_PATH = /^\/media\/(?:[A-Za-z0-9_~-]+\/)+whep$/;

/** Whether a value is a same-origin WHEP path the control panel can relay. */
export function isPreviewPath(value: unknown): value is string {
  return typeof value === "string" && WHEP_PATH.test(value);
}

async function readError(response: Response): Promise<string> {
  try {
    const data = (await response.json()) as { error?: unknown };
    if (typeof data.error === "string" && data.error) return data.error;
  } catch {
    // The error body is optional; fall back to the HTTP status.
  }
  return `HTTP ${response.status}`;
}

/** Ask the panel to query camera-service for the cameras it can see. */
export async function fetchCameras(): Promise<CameraInfo[]> {
  const response = await fetch("/api/cameras", { headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(await readError(response));
  let data: { cameras?: unknown };
  try {
    data = (await response.json()) as { cameras?: unknown };
  } catch {
    throw new Error("camera-service 返回了无效的摄像头列表");
  }
  const cameras = data.cameras;
  if (
    !Array.isArray(cameras) ||
    cameras.some((item: unknown) => {
      if (typeof item !== "object" || item === null) return true;
      return typeof (item as { serial?: unknown }).serial !== "string";
    })
  ) {
    throw new Error("camera-service 返回了无效的摄像头列表");
  }
  return cameras as CameraInfo[];
}

/** The WHEP path currently served by the panel, or null when nothing is configured. */
export async function fetchMonitorPath(): Promise<string | null> {
  const response = await fetch("/api/monitor", { headers: { Accept: "application/json" } });
  if (!response.ok) throw new Error(await readError(response));
  let data: { whep_path?: unknown };
  try {
    data = (await response.json()) as { whep_path?: unknown };
  } catch {
    throw new Error("控制台返回了无效的监控配置");
  }
  if (data.whep_path === null) return null;
  if (isPreviewPath(data.whep_path)) return data.whep_path;
  throw new Error("控制台返回了无效的监控播放地址");
}

/** Open the selected camera and start its WebRTC stream for the live preview. */
export async function openCameraPreview(serial: string): Promise<CameraPreviewResult> {
  const response = await fetch("/api/video/open", {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ serial }),
  });
  if (!response.ok) throw new Error(await readError(response));
  let data: { serial?: unknown; whep_path?: unknown };
  try {
    data = (await response.json()) as { serial?: unknown; whep_path?: unknown };
  } catch {
    throw new Error("控制台返回了无效的预览结果");
  }
  if (typeof data.serial !== "string" || !isPreviewPath(data.whep_path)) {
    throw new Error("控制台返回了无效的预览结果");
  }
  return { serial: data.serial, whep_path: data.whep_path };
}
