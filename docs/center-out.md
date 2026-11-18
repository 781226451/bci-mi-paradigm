# Center-Out 任务

![Center-Out 任务](center-out.png)

中心—外周到达范式（center-out reaching）：屏幕中央有一个起始圆，外周目标均匀分布在一个环上。每个试次先让光标回到中心（目标显示为待激活状态），进入中心区后目标激活，被试把光标移动到目标上并停留或点击完成选择。

## 试次流程

1. **呈现目标（cue）**：目标以“待激活”颜色显示，记录 `target_onset` 事件与 LSL 标记。
2. **回到中心**：光标进入中心起始区（`start_radius`）后目标激活，记录 `target_armed` 事件；反应时从这里开始计。
3. **到达目标**：`selection = dwell` 时在目标内停留 `dwell_time` 秒；`selection = click` 时在目标内按左键。
4. **结果**：命中（hit）或超时（timeout）；`auto-recenter` 默认开启，命中后光标立即回到中心（`--no-auto-recenter` 可关闭）；`iti` 秒休息后进入下一个试次（目标环与光标仍显示，仅去掉目标高亮）。
5. 达到 `trials` 或 `max_seconds` 后结束本 block；多个 block 之间有 `block_rest` 秒休息。

目标序列使用洗牌袋：一轮内每个目标恰好出现一次，且不会与上一个试次重复。

## 启动

```powershell
uv run centerout                              # 控制台（http://127.0.0.1:8765/）
uv run centerout --config configs/center_out.example.toml
uv run centerout --target-count 8 --trials 40 --ring-radius 0.6
uv run centerout --selection click
uv run centerout --selection dwell --dwell-time 0.3
uv run centerout --screenshot docs/center-out.png
```

`bcimi --paradigm center_out` 与 `uv run centerout` 等价（`--paradigm centerout` / `center-out` 也接受）；`uv run centerout --help` 查看全部参数。

## 几何参数

三个半径都相对于**窗口短边的一半**归一化（`1.0` = 短边的一半）：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--target-count` | 8 | 环上目标数（2–16） |
| `--ring-radius` | 0.6 | 目标中心到屏幕中心的距离 |
| `--target-radius` | 0.09 | 目标圆半径 |
| `--start-radius` | 0.12 | 中心起始区半径 |
| `--angle-offset` | 0 | 整个环的旋转角度 |

校验会拒绝：目标环与起始区重叠、相邻目标圆重叠、半径越界等情况。

## 任务参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--trials` | 40 | 每个 block 的试次数 |
| `--selection` | `dwell` | `dwell` 或 `click` |
| `--dwell-time` | 0.4 | 停留选择时长（秒） |
| `--trial-timeout` | 20 | 目标激活后的超时；0 关闭 |
| `--iti` | 0.5 | trial 间空白休息（秒） |
| `--auto-recenter` / `--no-auto-recenter` | 开 | 命中后把光标自动跳回中心（下一个试次直接激活目标）；`--no-auto-recenter` 可关闭 |

> 鼠标是绝对设备：自动回中会把系统指针移到中心，但手仍停在旧目标位置；ITI 中的轻微移动就可能把光标带离中心，任务会等待光标重新进入中心区（这段时间不计入 RT，但计入 block 时长）。可把 `--iti` 设为 0，或使用 `--no-auto-recenter`。

## 数据

`trials.csv` 在共享列（`subject/session_id/block`）之后增加：

```text
trial_index, target_index, target_label, angle_deg, target_x_px, target_y_px,
onset_s, armed_s, offset_s, rt_s, outcome, reason, correct, misclicks,
button, path_px, straight_px, path_efficiency, dwell
```

- `onset_s`：目标出现时间；`armed_s`：光标进入中心、目标激活时间；`rt_s` 从 `armed_s` 起算。
- `path_px`：从目标激活（`armed_s`，光标进入中心区）到命中的光标路径长度；`straight_px`：从激活点到目标的直线距离；`path_efficiency` 为两者比值（≤1）。回中阶段的移动不计入路径。
- `target_index` 是环上的目标序号（0 起）；`target_label` 是显示名（`T1` 起）。
- `events.csv` 记录 `target_onset`、`target_armed`、`click`/`dwell_select`、`recenter`、`hit/timeout`、`iti_start` 等；LSL 事件标记：`TARGET_ONSET`（cue）、`TARGET_ARMED`（回到中心、目标激活）、`HIT`、`MISCLICK`、`TIMEOUT`、`SESSION_*`、`BLOCK_*`。

## 指标（不计算 BPS）

center-out 是到达任务，不计算信息传输率（BPS）或每目标比特数；`summary.json` 报告：

- `attempts` / `hits` / `misclicks` / `timeouts` / `net_targets`
- `hit_rate`（命中率）、`mean_rt_s` / `median_rt_s`（目标激活到命中的反应时）
- `mean_path_efficiency`（路径效率）
- `duration_s`（目标在屏、引擎运行的时长）与 `ntpm`（净命中/分钟，仅作简单计数率）

## Web 控制台

每个范式有自己的前端：`webui/center_out/`（源码）→
`src/bci_mi_paradigm/paradigms/center_out/webui/static/`（构建产物）。
控制台会显示当前范式「Center-Out（center_out）」，并提供目标环视野、进度、KPI、反应时、历史运行、LSL 状态流和奖励设备控制。
