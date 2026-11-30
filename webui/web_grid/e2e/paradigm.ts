// What the shared control-panel specs expect from this paradigm's panel.
export const PARADIGM = {
  title: "BCI Web-Grid",
  name: "web_grid",
  subject: "e2e-cli",
  /** Inline form fields rendered from the schema (device parameters live in dialogs). */
  fieldCount: 33,
  groups: ["会话", "实验设计", "任务", "运行表现", "奖励设备", "奖励策略", "输入", "显示", "标记"],
  canvasCard: "实时网格",
  /** An experiment-scope int field and its default. */
  intField: { name: "rows", value: 12 },
};
