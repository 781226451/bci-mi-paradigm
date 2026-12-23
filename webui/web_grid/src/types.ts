// Wire types for the SSE payload published by bci_mi_paradigm.app.station.

export interface GridInfo {
  rows: number;
  cols: number;
  left: number;
  top: number;
  pitch: number;
  line: number;
}

export interface TargetInfo {
  row: number;
  col: number;
  label: string;
  button: number;
  index: number;
}

export interface ExperimentConfigView {
  subject?: string;
  rows?: number;
  cols?: number;
  blocks?: number;
  trials?: number;
  iti?: number;
  block_rest?: number;
  countdown_seconds?: number;
  selection?: string;
  dwell_time?: number;
  input?: string;
  reward?: string;
  reward_policy?: string;
  stop_on_reward_error?: boolean;
  reward_ratio?: number;
  reward_magnitude?: number;
  /** device kind -> parameters (only configured devices). */
  input_devices?: Record<string, Record<string, unknown>>;
  reward_devices?: Record<string, Record<string, unknown>>;
  lsl_state?: boolean;
  lsl_state_stream?: string;
  [key: string]: unknown;
}

export type StationStatus = "idle" | "pending" | "starting" | "running" | "stopping" | "finishing" | "testing" | "closed";

export interface StartupState {
  phase: string;
  await: "streams" | "paradigm" | null;
  await_since: number | null;
  streams_open: boolean;
}

export interface StationState {
  phase?: string | null;
  grid?: GridInfo | null;
  target?: TargetInfo | null;
  cursor?: [number, number] | null;
  dwell_progress?: number | null;
  fps?: number | null;
  flash_until?: number | null;
}

export interface Progress {
  block?: number;
  trials_done?: number;
  block_elapsed?: number | null;
}

interface SessionError {
  source: string;
  code: string;
  message: string;
  time_s: number;
  device_id: string | null;
  block: number | null;
  trial: number | null;
}

export interface Metrics {
  errors?: {
    total: number;
    warnings: number;
    errors: number;
    critical: number;
    rejected: number;
    failed_outputs: string[];
    latest: SessionError | null;
    stop_cause: SessionError | null;
  };
  attempts?: number;
  hits?: number;
  timeouts?: number;
  misclicks?: number;
  bps?: number | null;
  block_bps?: number | null;
  mean_rt_s?: number | null;
  mean_path_efficiency?: number | null;
  reward_mode?: string;
  reward_count?: number;
  reward_total?: number;
  reward_dispatched?: number;
  reward_simulated?: number;
  reward_unit?: string;
  reward_errors?: number;
  reward_dropped?: number;
}

export interface Plan {
  blocks?: number;
  trials_per_block?: number;
  rows?: number;
  cols?: number;
  target_count?: number;
}

export interface Trial {
  block: number;
  trial: number;
  cell: string;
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
  bps: number;
  mean_rt_s: number | null;
  duration_s: number;
  aborted: boolean;
}

export interface RunResult {
  run_id: string;
  status: string;
  subject: string;
  session_id: string | null;
  data_dir: string | null;
  started: number;
  finished: number;
  duration_s: number | null;
  error: string | null;
  plan: Plan;
  metrics: Metrics;
}

export interface LslStatus {
  /** Independent cursor publisher, available after startup. */
  cursor?: {
    stream: string;
    live: boolean;
    sent: number;
    consumers: number;
    error: string | null;
  } | null;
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
}

export interface Snapshot {
  reset: boolean;
  version: number;
  server_time: number;
  status: StationStatus;
  control: boolean;
  locked: boolean;
  paradigm: string;
  run_id: string | null;
  session_id: string | null;
  data_dir: string | null;
  config: ExperimentConfigView | null;
  startup: StartupState;
  state: StationState;
  progress: Progress;
  metrics: Metrics;
  plan: Plan;
  outcome: string | null;
  error: string | null;
  sse_error: string | null;
  trial_offset: number;
  trials: Trial[];
  blocks: BlockResult[];
  runs: RunResult[];
  logs: string[];
  lsl: LslStatus;
  reward_device: RewardDeviceStatus;
}
