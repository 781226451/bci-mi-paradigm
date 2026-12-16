// Wire types for the configuration API (GET /api/config and friends).
// Shape: bci_mi_paradigm.panel.schema.config_payload and
// bci_mi_paradigm.core.params.Param.to_schema / core.devices.DeviceSpec.to_schema.

export type FieldValue = string | number | boolean;

export type FieldType = "text" | "int" | "float" | "bool" | "choice" | "serial_port";

export interface FieldSchema {
  name: string;
  label: string;
  type: FieldType;
  default: FieldValue | null;
  min: number | null;
  max: number | null;
  step: number | null;
  options: string[];
  /** Optional query control rendered beside the input (for example ``"camera"``). */
  lookup?: string | null;
  hint: string;
  group: string | null;
  scope: string;
  replay: string;
  /** Set on selection fields (``input``, ``reward``): the device family they pick. */
  family?: string;
}

export interface FormGroup {
  title: string;
  fields: FieldSchema[];
}

/** Capabilities of a reward device (``DeviceSpec.info`` of the reward family). */
export interface RewardInfo {
  unit: string;
  min_magnitude: number;
  max_magnitude: number;
  magnitude_step: number;
  default_magnitude: number;
  active: boolean;
  supports_ack?: boolean;
  async_delivery?: boolean;
}

export interface DeviceSpecSchema {
  kind: string;
  label: string;
  params: FieldSchema[];
  selection_defaults: Record<string, FieldValue>;
  info: Partial<RewardInfo> & Record<string, unknown>;
}

export interface DeviceFamilySchema {
  family: string;
  label: string;
  devices: Record<string, DeviceSpecSchema>;
}

/** family -> device kind -> parameter -> value */
export type DeviceValues = Record<string, Record<string, Record<string, FieldValue>>>;

export interface SerialPortInfo {
  device: string;
  description: string;
}

export interface ConfigPayload {
  paradigm: { name: string; title: string; description?: string };
  schema: {
    groups: FormGroup[];
    devices: Record<string, DeviceFamilySchema>;
  };
  values: Record<string, FieldValue>;
  devices: DeviceValues;
  /** path ("rows", "reward_devices.serial.port") -> "kind" or "kind:fileId" */
  sources: Record<string, string>;
  files: Record<string, { path: string; sha256: string }>;
  editable: Record<string, boolean>;
  locked: boolean;
  replay_of: { session_id: string | null; path: string } | null;
  busy: boolean;
  control: boolean;
  options: { serial_ports: SerialPortInfo[] };
  capabilities: { video_preview: boolean };
}

/** What the page sends: only the user's edits relative to the server draft. */
export interface EditPayload {
  values?: Record<string, FieldValue>;
  devices?: DeviceValues;
}

export interface ApiError {
  error?: string;
  field?: string | null;
}
