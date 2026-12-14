// Small formatting helpers shared by the monitoring components.

export const TARGET_COLORS: Record<number, string> = {
  1: "#0a84ff",
  2: "#ff9500",
  3: "#af52de",
};

export const PHASE_LABELS: Record<string, string> = {
  pending: "等待启动",
  starting: "启动中",
  opening: "正在开启 LSL",
  testing: "奖励自检",
  closed: "已关闭",
  locked: "配置已锁定",
  // Waiting for step 3; "LSL 已就绪" only when a state stream is really open.
  ready: "等待进入范式",
  // Step 3 allowed; the paradigm is opening its window and devices.
  entering: "正在进入范式",
  intro: "指导语",
  countdown: "倒计时",
  run: "运行中",
  iti: "trial 间休息",
  wait_center: "等待回中",
  rest: "block 间休息",
  done: "已结束",
  aborted: "已中止",
  stopping: "正在中止",
  finishing: "收尾中…",
  idle: "空闲",
};

export function fmt(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "–";
  }
  return value.toFixed(digits);
}

export function phaseLabel(
  phase: string | null | undefined,
  status: string,
  lslLive = false,
): string {
  if (["stopping", "pending", "testing", "closed"].includes(status)) {
    return PHASE_LABELS[status] ?? status;
  }
  if (phase === "ready" && lslLive) {
    return "LSL 已就绪";
  }
  if (phase === "done" && status === "running") {
    return PHASE_LABELS.finishing;
  }
  if (!phase) {
    return status === "idle" ? PHASE_LABELS.idle : status;
  }
  return PHASE_LABELS[phase] ?? phase;
}
