// Parameter form state.
//
// The server keeps a *draft* configuration (values, device parameters and the
// source of every value).  The page loads it, records which fields and device
// parameters the user changed, and sends only those edits with every request
// (start, export, device validation, reward self-test).  After a start, import
// or reset the draft changes on the server, so the page reloads it.

import { reactive, watch } from "vue";

import type {
  ApiError,
  ConfigPayload,
  DeviceFamilySchema,
  DeviceSpecSchema,
  DeviceValues,
  EditPayload,
  FieldSchema,
  FieldValue,
  FormGroup,
  RewardInfo,
  SerialPortInfo,
} from "@/configTypes";
import { station } from "@/stores/station";

export type { FieldSchema, FieldValue } from "@/configTypes";

const STARTING_MESSAGE = "正在启动实验，锁定配置…";

export type ExportFormat = "experiment" | "device" | "session";

interface ConfigStore {
  paradigm: ConfigPayload["paradigm"] | null;
  loaded: boolean;
  groups: FormGroup[];
  families: Record<string, DeviceFamilySchema>;
  /** The server draft as last loaded. */
  draftValues: Record<string, FieldValue>;
  draftDevices: DeviceValues;
  /** The user's edits relative to the draft. */
  editValues: Record<string, FieldValue>;
  editDevices: DeviceValues;
  sources: Record<string, string>;
  files: Record<string, { path: string; sha256: string }>;
  editable: Record<string, boolean>;
  locked: boolean;
  replayOf: { session_id: string | null; path: string } | null;
  control: boolean;
  capabilities: { video_preview: boolean };
  serialPorts: SerialPortInfo[];
  error: string;
  /** Field path the last error refers to (``rows``, ``reward_devices.serial.pin``). */
  errorField: string;
  message: string;
  starting: boolean;
  working: boolean;
}

export const form = reactive<ConfigStore>({
  loaded: false,
  paradigm: null,
  groups: [],
  families: {},
  draftValues: {},
  draftDevices: {},
  editValues: {},
  editDevices: {},
  sources: {},
  files: {},
  editable: {},
  locked: false,
  replayOf: null,
  control: true,
  capabilities: { video_preview: false },
  serialPorts: [],
  error: "",
  errorField: "",
  message: "",
  starting: false,
  working: false,
});

// The /api/start response only means "queued"; the session may still fail while
// opening the window/backend. Keep the start button in its loading state and
// replace the neutral message only when the live state confirms success/failure.
watch(
  () => station.status,
  (status) => {
    if (status !== "idle") {
      form.starting = false;
      if (form.message === STARTING_MESSAGE) {
        form.message = "";
      }
    }
    // A run replaces the server draft when it begins, and the busy flag and
    // serial-port list change with the status: reload on every transition.
    if (form.loaded) {
      void loadConfig();
    }
  },
);
watch(
  () => station.runError,
  (error) => {
    if (error) {
      form.starting = false;
      if (form.message === STARTING_MESSAGE) {
        form.message = "";
      }
    }
  },
);

// --- sources ---------------------------------------------------------------
const SOURCE_LABELS: Record<string, string> = {
  default: "默认",
  config: "配置文件",
  device: "设备配置",
  device_default: "设备默认",
  cli: "CLI",
  webui: "WebUI",
  import: "导入",
  replay: "快照",
  replay_override: "重跑覆盖",
};

const SOURCE_DESCRIPTIONS: Record<string, string> = {
  default: "程序默认值",
  config: "实验配置文件",
  device: "设备配置文件",
  device_default: "所选设备的默认值",
  cli: "命令行参数",
  webui: "网页中修改（尚未启动）",
  import: "网页导入的文件",
  replay: "重跑的会话快照",
  replay_override: "重跑时的命令行覆盖",
};

export function sourceLabel(kind: string): string {
  return SOURCE_LABELS[kind] ?? kind;
}

export function devicePath(family: string, kind: string, param: string): string {
  return `${family}_devices.${kind}.${param}`;
}

function splitPath(path: string): { family: string; kind: string; param: string } | null {
  const match = /^([a-z][a-z0-9_]*)_devices\.([^.]+)\.([^.]+)$/.exec(path);
  return match ? { family: match[1], kind: match[2], param: match[3] } : null;
}

export function isEdited(path: string): boolean {
  const device = splitPath(path);
  if (device) {
    return device.param in (form.editDevices[device.family]?.[device.kind] ?? {});
  }
  return path in form.editValues;
}

/** Source of the value shown at ``path``: ``{kind, file}``. */
export function sourceOf(path: string): { kind: string; file: string | null } {
  if (isEdited(path)) {
    return { kind: "webui", file: null };
  }
  if (impliedValue(path) !== undefined) {
    return { kind: "device_default", file: null };
  }
  const text = form.sources[path] ?? "default";
  const colon = text.indexOf(":");
  return colon < 0
    ? { kind: text, file: null }
    : { kind: text.slice(0, colon), file: text.slice(colon + 1) };
}

export function sourceTitle(path: string): string {
  const { kind, file } = sourceOf(path);
  const text = `当前值来源：${SOURCE_DESCRIPTIONS[kind] ?? sourceLabel(kind)}`;
  if (!file) return text;
  const ref = form.files[file];
  return `${text}（${ref?.path ?? file}）`;
}

// --- values ----------------------------------------------------------------
const IMPLICIT_SOURCES = new Set(["default", "device_default"]);

/**
 * The value the server will use for a device-dependent field (the reward
 * magnitude) after the user switched device, when the draft value was only a
 * default.  The field is not submitted: the resolver applies the selected
 * device's default itself, so the source stays ``device_default``.  An
 * explicit draft value (file, CLI, import, an earlier panel run) is kept.
 */
function impliedValue(name: string): FieldValue | undefined {
  if (name in form.editValues) return undefined;
  const family = dependentFamily(name);
  const selector = family ? familyField(family) : undefined;
  if (!family || !selector) return undefined;
  const kind = selectedKind(family);
  if (kind === String(form.draftValues[selector.name] ?? "")) return undefined;
  const source = (form.sources[name] ?? "default").split(":")[0];
  if (!IMPLICIT_SOURCES.has(source)) return undefined;
  return deviceSpec(family, kind)?.selection_defaults?.[name] as FieldValue | undefined;
}

export function fieldValue(name: string): FieldValue | undefined {
  if (name in form.editValues) return form.editValues[name];
  return impliedValue(name) ?? form.draftValues[name];
}

/** The form field that selects a device of ``family`` (``input``, ``reward``). */
export function familyField(family: string): FieldSchema | undefined {
  for (const group of form.groups) {
    const field = group.fields.find((item) => item.family === family);
    if (field) return field;
  }
  return undefined;
}

export function selectedKind(family: string): string {
  const field = familyField(family);
  if (!field) return "";
  const value = field.name in form.editValues ? form.editValues[field.name] : form.draftValues[field.name];
  return String(value ?? "");
}

export function deviceSpec(family: string, kind = selectedKind(family)): DeviceSpecSchema | undefined {
  return form.families[family]?.devices[kind];
}

export function deviceLabel(family: string, kind: string): string {
  return deviceSpec(family, kind)?.label ?? kind;
}

function draftDeviceValue(family: string, kind: string, param: string): FieldValue | undefined {
  const value = form.draftDevices[family]?.[kind]?.[param];
  if (value !== undefined) return value;
  const fallback = deviceSpec(family, kind)?.params.find((item) => item.name === param)?.default;
  return fallback ?? undefined;
}

export function deviceValue(family: string, kind: string, param: string): FieldValue | undefined {
  const edits = form.editDevices[family]?.[kind];
  if (edits && param in edits) return edits[param];
  return draftDeviceValue(family, kind, param);
}

/** Every parameter of one device: edits over the draft over the declared default. */
export function deviceParams(family: string, kind: string): Record<string, FieldValue> {
  const result: Record<string, FieldValue> = {};
  for (const param of deviceSpec(family, kind)?.params ?? []) {
    const value = deviceValue(family, kind, param.name);
    if (value !== undefined) result[param.name] = value;
  }
  return result;
}

/** One-line description, e.g. ``串口摇杆 · 串口 COM4 · 波特率 9600 · X 轴反向``. */
export function describeDevice(
  family: string,
  kind: string,
  params: Record<string, unknown>,
): string {
  const spec = deviceSpec(family, kind);
  if (!spec) return kind || "–";
  const parts = spec.params.flatMap((param) => {
    const value = params[param.name];
    if (param.type === "bool") return value ? [param.label] : [];
    if (value === undefined || value === null || value === "") return [`${param.label} 未设置`];
    return [`${param.label} ${String(value)}`];
  });
  return parts.length ? `${spec.label} · ${parts.join(" · ")}` : spec.label;
}

/** Capabilities of the selected reward device (unit, magnitude range). */
export function rewardInfo(kind = selectedKind("reward")): Partial<RewardInfo> {
  return deviceSpec("reward", kind)?.info ?? {};
}

/**
 * Families whose selected device supplies the default of ``name``
 * (``reward_magnitude`` follows the reward device).
 */
function dependentFamily(name: string): string | undefined {
  return Object.keys(form.families).find((family) =>
    Object.values(form.families[family]?.devices ?? {}).some(
      (spec) => name in (spec.selection_defaults ?? {}),
    ),
  );
}

/** The field with bounds that depend on the selected device applied. */
export function effectiveField(field: FieldSchema): FieldSchema & { unit?: string; free?: boolean } {
  if (dependentFamily(field.name) !== "reward") return field;
  const info = rewardInfo();
  return {
    ...field,
    min: info.min_magnitude ?? field.min,
    max: info.max_magnitude ?? field.max,
    step: info.magnitude_step ?? field.step,
    unit: info.unit,
    free: true,
  };
}

export function isBusy(): boolean {
  return station.status !== "idle";
}

/** Inputs are read-only on a monitor page, in replay mode and while a run is active. */
export function readOnly(): boolean {
  return !form.control || form.locked || isBusy();
}

export function fieldDisabled(name: string): boolean {
  return readOnly() || form.editable[name] === false;
}

function clearError(): void {
  form.error = "";
  form.errorField = "";
}

export function setValue(name: string, value: FieldValue): void {
  const field = form.groups.flatMap((group) => group.fields).find((item) => item.name === name);
  const previous = fieldValue(name);
  // Typing the value the field would have anyway is not an edit.
  const baseline = impliedValue(name) ?? form.draftValues[name];
  if (Object.is(value, baseline)) {
    delete form.editValues[name];
  } else {
    form.editValues[name] = value;
  }
  if (form.errorField === name) clearError();
  const family = field?.family;
  if (!family || Object.is(previous, value)) return;
  // A panel edit of a device-dependent field (the reward magnitude) was meant
  // for the previous device: drop it.  The field then shows the draft value,
  // or the new device's default when the draft value was only a default.
  for (const dependent of Object.keys(deviceSpec(family, String(value))?.selection_defaults ?? {})) {
    delete form.editValues[dependent];
    if (form.errorField === dependent) clearError();
  }
}

/** Record the device dialog's values; only those differing from the draft become edits. */
export function setDeviceParams(
  family: string,
  kind: string,
  params: Record<string, FieldValue>,
): void {
  const edits: Record<string, FieldValue> = { ...(form.editDevices[family]?.[kind] ?? {}) };
  for (const [param, value] of Object.entries(params)) {
    if (Object.is(value, draftDeviceValue(family, kind, param))) {
      delete edits[param];
    } else {
      edits[param] = value;
    }
  }
  setDeviceParamsRaw(family, kind, edits);
}

/** The request body: only the user's edits (empty in replay mode). */
export function editPayload(): EditPayload {
  if (form.locked) return {};
  const body: EditPayload = {};
  if (Object.keys(form.editValues).length) {
    body.values = { ...form.editValues };
  }
  const devices: DeviceValues = {};
  for (const [family, sections] of Object.entries(form.editDevices)) {
    for (const [kind, params] of Object.entries(sections)) {
      if (Object.keys(params).length) {
        devices[family] = { ...(devices[family] ?? {}), [kind]: { ...params } };
      }
    }
  }
  if (Object.keys(devices).length) {
    body.devices = devices;
  }
  return body;
}

export function hasEdits(): boolean {
  return Object.keys(editPayload()).length > 0;
}

/** Drop edits that now equal the draft (e.g. after a run adopted them). */
function pruneEdits(drop: (path: string) => boolean = () => false): void {
  for (const [name, value] of Object.entries(form.editValues)) {
    if (drop(name) || Object.is(value, form.draftValues[name])) {
      delete form.editValues[name];
    }
  }
  for (const [family, sections] of Object.entries(form.editDevices)) {
    for (const [kind, params] of Object.entries(sections)) {
      const kept = Object.fromEntries(
        Object.entries(params).filter(
          ([param, value]) =>
            !drop(devicePath(family, kind, param)) &&
            !Object.is(value, draftDeviceValue(family, kind, param)),
        ),
      );
      setDeviceParamsRaw(family, kind, kept);
    }
  }
}

function setDeviceParamsRaw(family: string, kind: string, params: Record<string, FieldValue>): void {
  const sections = { ...(form.editDevices[family] ?? {}) };
  if (Object.keys(params).length) sections[kind] = params;
  else delete sections[kind];
  if (Object.keys(sections).length) form.editDevices[family] = sections;
  else delete form.editDevices[family];
}

function applyConfig(data: ConfigPayload): void {
  form.paradigm = data.paradigm;
  form.groups = data.schema.groups;
  form.families = data.schema.devices;
  form.draftValues = { ...data.values };
  form.draftDevices = JSON.parse(JSON.stringify(data.devices ?? {})) as DeviceValues;
  form.sources = { ...data.sources };
  form.files = { ...data.files };
  form.editable = { ...data.editable };
  form.locked = data.locked;
  form.replayOf = data.replay_of;
  form.control = data.control;
  form.capabilities = { video_preview: data.capabilities?.video_preview === true };
  form.serialPorts = data.options?.serial_ports ?? [];
  form.loaded = true;
}

function clearEdits(): void {
  form.editValues = {};
  form.editDevices = {};
}

async function readError(response: Response): Promise<ApiError> {
  try {
    return (await response.json()) as ApiError;
  } catch {
    return { error: `${response.status} ${response.statusText}` };
  }
}

function fail(prefix: string, err: unknown, field?: string | null): void {
  form.message = "";
  form.error = `${prefix}${err instanceof Error ? err.message : String(err)}`;
  form.errorField = field ?? "";
}

class ApiFailure extends Error {
  constructor(
    message: string,
    readonly field: string | null = null,
  ) {
    super(message);
  }
}

async function postJson<T>(url: string, body: unknown): Promise<T> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await readError(response);
    throw new ApiFailure(data.error ?? response.statusText, data.field ?? null);
  }
  return (await response.json()) as T;
}

export async function loadConfig(): Promise<void> {
  try {
    const response = await fetch("/api/config", { headers: { Accept: "application/json" } });
    if (!response.ok) {
      throw new Error(`GET /api/config -> ${response.status}`);
    }
    applyConfig((await response.json()) as ConfigPayload);
    pruneEdits();
  } catch (err) {
    form.error = `无法读取参数表单: ${err instanceof Error ? err.message : String(err)}`;
  }
}

export async function resetConfig(): Promise<void> {
  if (form.working) return;
  form.working = true;
  clearError();
  form.message = "";
  try {
    applyConfig(await postJson<ConfigPayload>("/api/config/reset", {}));
    clearEdits();
    form.message = "已重置为启动配置";
  } catch (err) {
    fail("重置失败：", err);
  } finally {
    form.working = false;
  }
}

const IMPORT_KINDS: Record<string, string> = {
  experiment: "实验文件",
  device: "设备文件",
  session: "会话配置",
};

export async function importConfig(file: File): Promise<void> {
  if (form.working) return;
  form.working = true;
  clearError();
  form.message = "";
  try {
    const content = await file.text();
    const before = { ...form.files };
    const data = await postJson<{
      ok: boolean;
      kind: string;
      ignored: string[];
      config: ConfigPayload;
    }>("/api/config/import", { filename: file.name, content });
    applyConfig(data.config);
    // The file wins over earlier edits of the fields it sets; other edits stay.
    const fresh = new Set(
      Object.entries(form.files)
        .filter(([key, ref]) => before[key]?.sha256 !== ref.sha256)
        .map(([key]) => key),
    );
    pruneEdits((path) => {
      const source = form.sources[path] ?? "";
      const colon = source.indexOf(":");
      return source.startsWith("import") && colon >= 0 && fresh.has(source.slice(colon + 1));
    });
    const kind = IMPORT_KINDS[data.kind] ?? data.kind;
    const ignored = data.ignored.length
      ? `；以下启动参数不能在面板中修改，已忽略：${data.ignored.join("、")}`
      : "";
    form.message = `已导入 ${file.name}（${kind}）${ignored}`;
  } catch (err) {
    fail(`无法导入 ${file.name}：`, err, err instanceof ApiFailure ? err.field : null);
  } finally {
    form.working = false;
  }
}

function downloadName(response: Response, fallback: string): string {
  const header = response.headers.get("Content-Disposition") ?? "";
  const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(header);
  return match ? decodeURIComponent(match[1]) : fallback;
}

export async function exportConfig(format: ExportFormat): Promise<void> {
  if (form.working) return;
  form.working = true;
  clearError();
  form.message = "";
  try {
    const response = await fetch(`/api/config/export?format=${format}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(editPayload()),
    });
    if (!response.ok) {
      const data = await readError(response);
      throw new ApiFailure(data.error ?? response.statusText, data.field ?? null);
    }
    const name = downloadName(response, `${format}.toml`);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    form.message = `已导出 ${name}`;
  } catch (err) {
    fail("导出失败：", err, err instanceof ApiFailure ? err.field : null);
  } finally {
    form.working = false;
  }
}

export async function startRun(): Promise<void> {
  if (isBusy() || form.starting) {
    return;
  }
  form.starting = true;
  clearError();
  form.message = "";
  let accepted = false;
  try {
    await postJson<{ ok: boolean }>("/api/start", editPayload());
    accepted = true;
    // The session may have started (and the SSE status may already be
    // non-idle) before this HTTP response arrives. Do not leave a stale
    // "starting" banner in that case.
    if (station.status !== "idle" || station.runError) {
      form.starting = false;
      form.message = "";
    } else {
      form.message = STARTING_MESSAGE;
    }
    void loadConfig();
  } catch (err) {
    fail("无法启动：", err, err instanceof ApiFailure ? err.field : null);
  } finally {
    if (!accepted) {
      form.starting = false;
    }
  }
}

// The session waits twice before the paradigm opens its window: once with the
// configuration locked (step 2 opens the LSL streams) and once with the
// streams open (step 3 enters the paradigm).  See docs/run-startup-gates.md.
export function awaitingStep(): "streams" | "paradigm" | null {
  return station.status === "starting" ? station.startup.await : null;
}

/** True when the server allowed the step (an error is shown otherwise). */
async function allowStep(url: string, runId: string | null): Promise<boolean> {
  if (!runId) return false;
  // Success needs no message: the live state moves on and the button changes.
  clearError();
  try {
    await postJson<{ ok: boolean }>(url, { run_id: runId });
    return true;
  } catch (err) {
    fail("操作失败：", err);
    return false;
  }
}

export async function openStreams(): Promise<boolean> {
  return allowStep("/api/run/streams", station.runId);
}

export async function enterParadigm(runId: string): Promise<boolean> {
  return allowStep("/api/run/enter", runId);
}

export async function stopRun(): Promise<void> {
  const runId = station.runId;
  if (!runId) return;
  // A finishing run has its outcome sealed: stopping only releases its end screen.
  const ended = station.status === "finishing";
  clearError();
  try {
    const data = await postJson<{ stopping?: boolean }>("/api/stop", { run_id: runId });
    form.message = !data.stopping ? "当前没有运行中的实验" : ended ? "已请求关闭结束画面" : "已请求中止（等同按 Esc）";
  } catch (err) {
    fail("中止失败：", err);
  }
}

function changedParams(
  family: string,
  kind: string,
  params: Record<string, FieldValue>,
): Record<string, FieldValue> {
  return Object.fromEntries(
    Object.entries(params).filter(([param, value]) => !Object.is(value, draftDeviceValue(family, kind, param))),
  );
}

export interface DeviceValidation {
  ok: boolean;
  params?: Record<string, FieldValue>;
  error?: string;
  field?: string | null;
}

/**
 * Validate a device dialog: the current edits plus ``params`` for
 * ``family``/``kind``, without changing the draft.
 */
export async function validateDevice(
  family: string,
  kind: string,
  params: Record<string, FieldValue>,
): Promise<DeviceValidation> {
  const body = editPayload();
  body.devices = {
    ...(body.devices ?? {}),
    [family]: {
      ...(body.devices?.[family] ?? {}),
      [kind]: { ...(body.devices?.[family]?.[kind] ?? {}), ...changedParams(family, kind, params) },
    },
  };
  try {
    const data = await postJson<Record<string, { kind: string; params: Record<string, FieldValue> }>>(
      "/api/devices/validate",
      body,
    );
    const result = data[family];
    return { ok: true, params: result && result.kind === kind ? result.params : params };
  } catch (err) {
    return {
      ok: false,
      error: err instanceof Error ? err.message : String(err),
      field: err instanceof ApiFailure ? err.field : null,
    };
  }
}

export function clearMessages(): void {
  clearError();
  form.message = "";
}
