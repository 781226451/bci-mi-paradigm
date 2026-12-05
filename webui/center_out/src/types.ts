// Wire types for the SSE payload published by bci_mi_paradigm.panel.state.

export interface ParadigmInfo {
  name: string;
  title: string;
  description?: string;
}

export interface FieldTargetInfo {
  index: number;
  angle_deg: number;
  x_px: number;
  y_px: number;
  label: string;
}

export interface FieldInfo {
  window_w: number;
  window_h: number;
  ring_radius_px: number;
  target_radius_px: number;
  start_radius_px: number;
  targets: FieldTargetInfo[];
}

export interface TargetInfo {
  index: number;
  target_index: number;
  label: string;
  angle_deg?: number;
  x_px?: number;
  y_px?: number;
  active: boolean;
}

export interface ExperimentConfigView {
  target_count?: number;
  trials?: number;
  ring_radius?: number;
  target_radius?: number;
  start_radius?: number;
  blocks?: number;
  iti?: number;
  block_rest?: number;
  countdown_seconds?: number;
  selection?: string;
  dwell_time?: number;
  input?: string;
  max_seconds?: number;
  reward?: string;
  reward_policy?: string;
  reward_ratio?: number;
  reward_magnitude?: number;
  /** device kind -> parameters (only configured devices). */
  input_devices?: Record<string, Record<string, unknown>>;
  reward_devices?: Record<string, Record<string, unknown>>;
  lsl_state?: boolean;
  lsl_state_stream?: string;
  lsl_state_rate?: number;
  [key: string]: unknown;
}

export interface StationState {
  phase?: string | null;
  /** The startup step the session waits for (see the 开启 LSL / 进入范式 buttons). */
  await?: "streams" | "paradigm" | null;
  /** Server time when that wait began. */
  await_since?: number | null;
  /** Step 2 has passed: the run's state stream is open, or the run has none. */
  streams_open?: boolean | null;
  subject?: string | null;
  session_id?: string | null;
  data_dir?: string | null;
  config?: ExperimentConfigView | null;
  field?: FieldInfo | null;
  block?: number | null;
  trials_done?: number | null;
  target?: TargetInfo | null;
  cursor?: [number, number] | null;
  dwell_progress?: number | null;
  block_elapsed?: number | null;
  fps?: number | null;
  flash_until?: number | null;
  aborted?: boolean | null;
  reward_mode?: string | null;
  reward_policy?: string | null;
  reward_count?: number | null;
  reward_total?: number | null;
  reward_dispatched?: number | null;
  reward_simulated?: number | null;
  reward_unit?: string | null;
  reward_errors?: number | null;
  reward_dropped?: number | null;
  error?: string | null;
  [key: string]: unknown;
}

export interface Trial {
  block: number;
  trial: number;
  cell: string;
  angle_deg?: number;
  outcome: "hit" | "timeout";
  reason?: string;
  rt: number;
  misclicks: number;
  path_efficiency: number | null;
}

export interface BlockResult {
  block: number;
  attempts: number;
  hits: number;
  misclicks: number;
  timeouts: number;
  mean_rt_s: number | null;
  duration_s: number;
  aborted: boolean;
}

export interface RunResult {
  id: number;
  status: string;
  subject: string;
  blocks: number;
  trials_per_block: number;
  target_count?: number;
  rows?: number;
  cols?: number;
  hits: number | null;
  attempts: number | null;
  session_id?: string;
  data_dir: string;
  error?: string | null;
}

export interface LslStatus {
  /** Running: the stream is open; idle: the draft lsl_state value. */
  enabled: boolean;
  live: boolean;
  running: boolean;
  stream: string;
  rate: number;
  sent: number;
  consumers: number;
  /** The run has passed its streams step; the stream is then fixed for the run. */
  streams_open?: boolean;
  /** Step 2 was allowed and the stream is being created right now. */
  opening?: boolean;
  error: string | null;
}

export interface RewardDeviceStatus {
  /** Reward device of the current run (idle: the draft) and its parameters. */
  kind: string;
  params: Record<string, unknown>;
  error: string | null;
  ports: { device: string; description: string }[];
}

export interface Snapshot {
  reset: boolean;
  server_time: number;
  status: string;
  control: boolean;
  locked?: boolean;
  paradigm?: ParadigmInfo | null;
  state: StationState;
  trial_offset: number;
  trials: Trial[];
  blocks: BlockResult[];
  runs: RunResult[];
  logs: string[];
  lsl?: LslStatus;
  reward_device?: RewardDeviceStatus;
}
