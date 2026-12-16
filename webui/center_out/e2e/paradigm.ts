// What the shared control-panel specs expect from this paradigm's panel.
export const PARADIGM = {
  title: "Center-Out",
  name: "center_out",
  subject: "e2e-center",
  /** Inline form fields rendered from the schema (device parameters live in dialogs). */
  fieldCount: 35,
  groups: ["会话", "实验设计", "任务", "奖励设备", "奖励策略", "输入", "显示", "LSL 状态流"],
  canvasCard: "实时视野",
  /** The Center-Out console selects a recording camera but has no preview card. */
  videoPreview: false,
  /** An experiment-scope int field and its default. */
  intField: { name: "target_count", value: 8 },
};
