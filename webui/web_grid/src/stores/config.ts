// Parameter form state: schema, current values and the start/stop actions.

import { reactive, watch } from "vue";

import { station } from "@/stores/station";

const STARTING_MESSAGE = "正在启动实验，等待实验窗口…";

export interface FieldSchema {
  name: string;
  label: string;
  type: "text" | "int" | "float" | "bool" | "choice";
  group: string;
  min?: number;
  max?: number;
  step?: number;
  options?: string[];
  hint?: string;
  /** When set, the field is configured in the device dialog for this input mode. */
  dialog?: string;
}

export interface DeviceConfigField {
  name: string;
  label: string;
  type: "text" | "int" | "float" | "bool" | "choice" | "serial_port";
  default: unknown;
  min?: number | null;
  max?: number | null;
  step?: number | null;
  options?: string[];
  hint?: string;
}

export interface RewardDeviceSchema {
  kind: string;
  unit: string;
  min_magnitude: number;
  max_magnitude: number;
  supports_ack: boolean;
  async_delivery: boolean;
  active: boolean;
  config_fields: DeviceConfigField[];
}

export interface RewardMagnitudeSchema {
  label: string;
  type: string;
  min: number;
  max: number;
  step: number;
  default: number;
}

export interface RewardFormSchema {
  kind: string;
  unit: string;
  magnitude: RewardMagnitudeSchema;
  config_fields: DeviceConfigField[];
}

interface ConfigStore {
  loaded: boolean;
  schema: FieldSchema[];
  groups: string[];
  values: Record<string, string | number | boolean>;
  sources: Record<string, string>;
  sourceFiles: Record<string, string | null>;
  baseValues: Record<string, string | number | boolean>;
  baseSources: Record<string, string>;
  baseSourceFiles: Record<string, string | null>;
  scopes: Record<string, string>;
  editable: Record<string, boolean>;
  rewardDevices: Record<string, RewardDeviceSchema>;
  rewardForms: Record<string, RewardFormSchema>;
  rewardDeviceConfig: Record<string, unknown>;
  baseRewardDeviceConfigs: Record<string, Record<string, unknown>>;
  control: boolean;
  busy: boolean;
  error: string;
  message: string;
  starting: boolean;
}

const rewardDeviceConfigs = new Map<string, Record<string, unknown>>();
const rewardMagnitudes = new Map<
  string,
  { value: number; source?: string; sourceFile?: string | null }
>();

function rewardMagnitudeKey(kind: string): string {
  // The dry run simulates a serial reward at the same pulse duration.
  return kind === "test" ? "serial" : kind;
}

function rememberRewardMagnitude(
  kind: string,
  value: string | number | boolean,
  source?: string,
  sourceFile?: string | null,
): void {
  if (typeof value === "number" && Number.isFinite(value)) {
    rewardMagnitudes.set(rewardMagnitudeKey(kind), { value, source, sourceFile });
  }
}

export const form = reactive<ConfigStore>({
  loaded: false,
  schema: [],
  groups: [],
  values: {},
  sources: {},
  sourceFiles: {},
  baseValues: {},
  baseSources: {},
  baseSourceFiles: {},
  scopes: {},
  editable: {},
  rewardDevices: {},
  rewardForms: {},
  rewardDeviceConfig: {},
  baseRewardDeviceConfigs: {},
  control: true,
  busy: false,
  error: "",
  message: "",
  starting: false,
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
  },
);
watch(
  () => station.state.error,
  (error) => {
    if (error) {
      form.starting = false;
      if (form.message === STARTING_MESSAGE) {
        form.message = "";
      }
    }
  },
);

const SOURCE_LABELS: Record<string, string> = {
  default: "默认",
  config: "配置文件",
  device: "设备配置",
  cli: "CLI",
  webui: "WebUI",
};

export function sourceLabel(source: string | undefined): string {
  if (!source) return "";
  return SOURCE_LABELS[source] ?? source;
}

/** Tooltip for the source badge; device values also name their file. */
export function sourceTitle(name: string): string {
  const label = sourceLabel(form.sources[name]);
  const file = form.sourceFiles[name];
  return file ? `当前值来源：${label}（${file}）` : `当前值来源：${label}`;
}

export function defaultDeviceConfig(kind: string): Record<string, unknown> {
  const fields =
    form.rewardForms[kind]?.config_fields ??
    form.rewardDevices[kind]?.config_fields ??
    [];
  return {
    ...Object.fromEntries(fields.map((field) => [field.name, field.default])),
    ...form.baseRewardDeviceConfigs[kind],
  };
}

export function rewardDeviceOverrides(): Record<string, unknown> {
  const base = defaultDeviceConfig(String(form.values.reward ?? ""));
  return Object.fromEntries(
    Object.entries(form.rewardDeviceConfig).filter(([name, value]) => !Object.is(value, base[name])),
  );
}

export function setRewardDeviceConfig(values: Record<string, unknown>): void {
  form.rewardDeviceConfig = { ...values };
}

/** Apply the server-resolved capability schema to the experiment values. */
export function applyRewardForm(
  kind: string,
  options: { resetMagnitude?: boolean } = {},
): void {
  const resetMagnitude = options.resetMagnitude ?? false;
  const schema = form.rewardForms[kind];
  if (!schema) return;
  if (form.values.reward_unit !== schema.unit) {
    form.values.reward_unit = schema.unit;
    form.sources.reward_unit = "webui";
    delete form.sourceFiles.reward_unit;
  }
  const magnitude = Number(form.values.reward_magnitude);
  if (
    resetMagnitude ||
    !Number.isFinite(magnitude) ||
    magnitude < schema.magnitude.min ||
    magnitude > schema.magnitude.max
  ) {
    form.values.reward_magnitude = schema.magnitude.default;
    form.sources.reward_magnitude = "webui";
    delete form.sourceFiles.reward_magnitude;
  }
}

export function setValue(name: string, value: string | number | boolean): void {
  const previousReward = String(form.values.reward ?? "");
  form.values[name] = value;
  form.sources[name] = "webui";
  delete form.sourceFiles[name];
  if (name === "reward" && String(value) !== previousReward) {
    const kind = String(value);
    rewardDeviceConfigs.set(previousReward, form.rewardDeviceConfig);
    form.rewardDeviceConfig = rewardDeviceConfigs.get(kind) ?? defaultDeviceConfig(kind);
    rememberRewardMagnitude(
      previousReward,
      form.values.reward_magnitude,
      form.sources.reward_magnitude,
      form.sourceFiles.reward_magnitude,
    );
    const magnitude = rewardMagnitudes.get(rewardMagnitudeKey(kind));
    if (magnitude) {
      form.values.reward_magnitude = magnitude.value;
      if (magnitude.source !== undefined) {
        form.sources.reward_magnitude = magnitude.source;
      } else {
        delete form.sources.reward_magnitude;
      }
      if (magnitude.sourceFile !== undefined) {
        form.sourceFiles.reward_magnitude = magnitude.sourceFile;
      } else {
        delete form.sourceFiles.reward_magnitude;
      }
    }
    applyRewardForm(kind, { resetMagnitude: !magnitude });
  }
}

export function resetConfig(): void {
  form.values = { ...form.baseValues };
  form.sources = { ...form.baseSources };
  form.sourceFiles = { ...form.baseSourceFiles };
  form.rewardDeviceConfig = defaultDeviceConfig(String(form.values.reward ?? ""));
  rewardDeviceConfigs.clear();
  rewardMagnitudes.clear();
  applyRewardForm(String(form.values.reward ?? ""));
  form.error = "";
  form.message = "";
}

export function isBusy(): boolean {
  return station.status !== "idle";
}

export async function loadConfig(): Promise<void> {
  try {
    const response = await fetch("/api/config", { headers: { Accept: "application/json" } });
    if (!response.ok) {
      throw new Error(`GET /api/config -> ${response.status}`);
    }
    const data = (await response.json()) as {
      schema: FieldSchema[];
      groups: string[];
      values: Record<string, string | number | boolean>;
      sources?: Record<string, string>;
      source_files?: Record<string, string | null>;
      base_values?: Record<string, string | number | boolean>;
      base_sources?: Record<string, string>;
      base_source_files?: Record<string, string | null>;
      scopes?: Record<string, string>;
      editable?: Record<string, boolean>;
      reward_devices?: Record<string, RewardDeviceSchema>;
      reward_forms?: Record<string, RewardFormSchema>;
      reward_device_config?: Record<string, unknown>;
      base_reward_device_config?: Record<string, unknown>;
      base_reward_device_configs?: Record<string, Record<string, unknown>>;
      control: boolean;
    };
    form.schema = data.schema;
    form.groups = data.groups;
    form.values = { ...data.values };
    form.sources = { ...(data.sources ?? {}) };
    form.sourceFiles = { ...(data.source_files ?? {}) };
    form.baseValues = { ...(data.base_values ?? data.values) };
    form.baseSources = { ...(data.base_sources ?? data.sources ?? {}) };
    form.baseSourceFiles = {
      ...(data.base_source_files ?? data.source_files ?? {}),
    };
    form.scopes = { ...(data.scopes ?? {}) };
    form.editable = { ...(data.editable ?? {}) };
    form.rewardDevices = { ...(data.reward_devices ?? {}) };
    form.rewardForms = { ...(data.reward_forms ?? {}) };
    const baseKind = String(form.baseValues.reward ?? "");
    form.baseRewardDeviceConfigs = {
      [baseKind]: data.base_reward_device_config ?? data.reward_device_config ?? {},
      ...data.base_reward_device_configs,
    };
    form.rewardDeviceConfig = {
      ...defaultDeviceConfig(String(form.values.reward ?? "")),
      ...data.reward_device_config,
    };
    rewardDeviceConfigs.clear();
    rewardMagnitudes.clear();
    rememberRewardMagnitude(
      baseKind,
      form.baseValues.reward_magnitude,
      form.baseSources.reward_magnitude,
      form.baseSourceFiles.reward_magnitude,
    );
    applyRewardForm(String(form.values.reward ?? ""));
    form.control = data.control;
    form.loaded = true;
    form.error = "";
  } catch (err) {
    form.error = `无法读取参数表单: ${err instanceof Error ? err.message : String(err)}`;
  }
}

function payload(): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  for (const field of form.schema) {
    const value = form.values[field.name];
    if (value !== undefined) {
      body[field.name] = value;
    }
  }
  body.reward_device_config = rewardDeviceOverrides();
  return body;
}

export async function startRun(): Promise<void> {
  if (isBusy() || form.starting) {
    return;
  }
  form.starting = true;
  form.error = "";
  form.message = "";
  let accepted = false;
  try {
    const response = await fetch("/api/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload()),
    });
    const data = (await response.json()) as { error?: string };
    if (!response.ok) {
      throw new Error(data.error ?? response.statusText);
    }
    accepted = true;
    // The session may have started (and the SSE status may already be
    // non-idle) before this HTTP response arrives. Do not leave a stale
    // "starting" banner in that case.
    if (station.status !== "idle" || station.state.error) {
      form.starting = false;
      form.message = "";
    } else {
      form.message = STARTING_MESSAGE;
    }
  } catch (err) {
    form.error = `无法启动：${err instanceof Error ? err.message : String(err)}`;
  } finally {
    if (!accepted) {
      form.starting = false;
    }
  }
}


export async function stopRun(): Promise<void> {
  form.error = "";
  try {
    const response = await fetch("/api/stop", { method: "POST" });
    const data = (await response.json()) as { stopping?: boolean; error?: string };
    if (!response.ok) {
      throw new Error(data.error ?? response.statusText);
    }
    form.message = data.stopping ? "已请求中止（等同按 Esc）" : "当前没有运行中的实验";
  } catch (err) {
    form.error = `中止失败：${err instanceof Error ? err.message : String(err)}`;
  }
}

export function clearMessages(): void {
  form.error = "";
  form.message = "";
}
