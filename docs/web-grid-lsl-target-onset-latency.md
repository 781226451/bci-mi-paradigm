# Web Grid 目标状态延迟修复方案

## Station 重构后的短程复测（2026-12-15）

在同一台 Windows 机器上，使用 Python 3.11.12、PsychoPy 2026.2.5 的 `pyglet` 窗口和本机 pylsl 接收端，对重构前的 `02fe459` 与重构后的工作区各运行一轮。两轮都使用 960 × 720 窗口、7 × 7 网格、演示输入、2 个 block × 10 个 dwell 试次、0.1 秒停留时间、3 秒 block 间休息和 50 Hz 状态流，奖励关闭。接收端用原始 LSL 样本时戳和会话摘要里的双时钟配对，按 block 和试次匹配 `events.csv`。翻帧间隔取首个 `run_start` 至最后一次命中之间的 `Window.flip()` 时戳。

| 指标 | 重构前 `/2` | 重构后 `/3` |
| --- | ---: | ---: |
| 目标、命中配对 | 20/20、20/20 | 20/20、20/20 |
| 目标滞后 P50 / P95 / 最大值 | 10.03 / 19.61 / 20.89 ms | 12.78 / 16.83 / 18.81 ms |
| 命中滞后 P50 / P95 / 最大值 | 11.05 / 18.98 / 19.27 ms | 6.76 / 20.41 / 20.49 ms |
| 常规样本间隔 P95 | 20.70 ms | 20.63 ms |
| 翻帧间隔中位数 / P95 / 最大值 | 16.98 / 33.78 / 34.67 ms | 16.97 / 33.70 / 35.13 ms |
| 负滞后或字段不一致的样本 | 0 | 0 |

两轮都接收到了 `final=true` 的末帧。命中滞后 P95 在这次单轮对照中增加了 1.43 ms，需要多轮数据判断是否可复现。真实输入设备、奖励设备和 LabRecorder 的 XDF 录制仍待验收。

## 目标

目标翻帧后立即提交实验状态，`BcimiState` 按 `lsl_state_rate` 定时读取。现有实验配置为 50 Hz，名义周期约 20 ms。30 Hz 的常规更新负责光标、FPS、停留进度、区块耗时和统计。

## 实现

1. 在 `_mark_target_onset()` 中用 `win.flip()` 返回的 `flip_time` 记录 `target_onset`，并在一次状态更新中提交阶段、block、目标、当前试次编号和停留进度。零秒倒计时同样以目标实际翻帧为准。
2. 试次结果、计数、已完成试次数和相关阶段在同一个锁内更新。`target.index` 表示当前目标试次，快照顶层的 `trial` 表示当前 block 已完成的试次数。ITI 保留刚结束试次的目标，倒计时、休息和结束清空目标。最终快照包含末次结果和最终进度。
3. 将常规刷新移到 `_publish_panel()`。LSL 快照与面板共用 FPS、停留进度和区块耗时，关键事件由对应的事件函数提交。`BcimiState` 使用现有的定时发送和最终样本流程。
4. Web Grid 的 `target.onset_s` 和 `last_trial.offset_s` 使用 PsychoPy 单调时钟，与 `events.csv` 的 `monotonic_s` 同源。启用 LSL 并记录数据时，`summary.json` 的 `results.lsl_clock_alignment` 保存首尾的双时钟配对。配对时间是 `psychopy_s` 与 `lsl_s`，`uncertainty_s` 是对应 LSL 夹读间隔的一半。原始 XDF 样本时间使用 `lsl_s - psychopy_s` 估计偏移。若读取器还应用了 XDF 的流时钟校正，给换算后的事件时刻应用同一校正。
5. block 的最后一个试次没有 ITI，结束后引擎直接进入 `DONE`。此时试次结果与随后的阶段一起提交，不再标记为 `run`。如果后面还有 block，结果与 `rest` 一起提交，并清空目标。会话最后一个试次的结果先暂存，由 `session_end` 在收尾开始时与 `done`、最终进度和会话汇总一起提交。之后才关闭奖励系统、写 `summary.json` 和事件，所以奖励队列排空不会推迟最终样本。在此之前，流保持“尚未收到该结果”的状态，各字段一致。
6. 面板收到 `phase="done"` 时，无论来自 `update` 还是 `add_trial`，都在写入状态的同一把锁内拍下最终样本并请求关流。定时样本无法在两步之间生成，因此 `done` 只出现在 `final: true` 的样本中。此前写入 `done` 与关流分两次加锁，中间可能多推送一条 `done`、`final: false` 的样本。Center-out 结束时同样受益。

## 验收

- 自动回归覆盖零秒倒计时、首次翻帧、ITI、跨 block、最终结果、LSL 定时发布、Center-out 和无面板路径。
- 测试包装面板的锁，在每次最外层释放锁（定时样本可能读取状态的时刻）时检查快照。快照需满足以下约束：运行中 `trial` 等于 `target.index − 1`；ITI 中 `trial` 等于 `last_trial.trial`；`trial` 不落后于 `last_trial`；`done` 只出现在最终样本中。测试同时覆盖最后一个试次后转为中止时，暂存的结果仍随最终样本提交。
- 使用相同配置复录。按会话、block 和试次，匹配 `events.csv` 与 XDF 中的第一条对应目标或结果快照。单列漏配数量，以及匹配延迟的 P50、P95 和最大值。同步检查实测采样间隔、翻帧间隔和校准误差。
- 改动前历史记录的目标快照最大滞后约 59.4 ms。改动后，预计延迟主要来自实际 LSL 采样间隔。极短的目标可能落在两个定时样本之间。

## 本次验证结果

完整测试套件通过 724 项。使用 LabRecorder CLI 分别录制 `dev` 和修复分支的模拟 Web Grid 会话。每轮为 2 个 block、40 个 dwell 试次，使用模拟翻帧和输入，奖励关闭。两轮均匹配到全部目标和命中，末次结果随 `final: true` 样本记录。

| 指标 | `dev` | 修复分支 |
|---|---:|---:|
| 目标快照滞后 P50 | 34.9 ms | 10.1 ms |
| 目标快照滞后 P95 | 48.9 ms | 20.3 ms |
| 目标快照滞后最大值 | 52.1 ms | 20.8 ms |
| 命中快照滞后 P95 | 20.4 ms | 20.5 ms |
| 常规定时样本间隔 P95 | 21.0 ms | 21.0 ms |
| 模拟翻帧间隔 P95 | 15.7 ms | 15.7 ms |

这次对照覆盖实际 LSL 发送和 XDF 记录链路。

### 桌面 LabRecorder 集成测试

使用桌面版 LabRecorder 1.18.0 和实际的 PsychoPy `pyglet` 窗口（960 × 720）分别录制 `dev` 与修复分支。两轮使用相同的演示输入和 7 × 7 网格，每轮 2 个 block、40 个 dwell 试次，停留时间 0.1 秒，奖励关闭。独立 LSL 会话只包含该测试状态流。两轮的 40 个目标和 40 个命中均逐条匹配，末次结果随 `final: true` 录入 XDF。

| 指标 | `dev` | 修复分支 |
|---|---:|---:|
| 目标快照滞后 P50 | 20.0 ms | 8.1 ms |
| 目标快照滞后 P95 | 48.1 ms | 15.0 ms |
| 目标快照滞后最大值 | 53.8 ms | 20.2 ms |
| 命中快照滞后 P95 | 20.6 ms | 20.2 ms |
| 常规定时样本间隔 P95 | 21.1 ms | 21.1 ms |
| PsychoPy 翻帧间隔 P95 | 18.2 ms | 17.7 ms |

以上两组测试的原始 XDF 与脚本未保留。

### 桌面 LabRecorder 1.19.0 复测

2026-12-14 使用桌面版 LabRecorder 1.19.0 复测，GUI 通过 RCS 控制开始和停止录制。被测版本为 `dev`（`5a9f1ed`）与修复分支（`58c18d4`），各会话的 `code_version.json` 记录了实际运行的提交。参数与上一节相同：960 × 720 窗口、演示输入、7 × 7 网格、2 个 block × 20 个 dwell 试次、停留 0.1 秒、奖励关闭、`lsl_state_rate` 50 Hz、独立 LSL 会话。block 间休息缩短为 3 秒。两个版本按 ABBA 顺序交替各录 5 轮，每个版本共 200 个目标。

测试条件：

| 项目 | 条件 |
|---|---|
| 系统 | Windows 11 专业版 10.0.26300，电源方案“平衡” |
| 硬件 | AMD Ryzen 9 9900X，62 GB 内存，NVIDIA GeForce RTX 4090 |
| 显示器 | 3840 × 2160，系统报告刷新率 59 Hz。测试窗口为 960 × 720，非全屏，屏幕 0 |
| 运行环境 | Python 3.11.12、PsychoPy 2026.2.5（pyglet 1.4.11）、pylsl 1.18.6（liblsl 1.18） |
| 录制 | LabRecorder 1.19.0 桌面版，与会话运行在同一台机器。LSL 配置 `SessionID = bcimi-onset-bench` |
| 分析 | Python 3.13.3、pyxdf 1.18.0、numpy 2.5.5 |
| 输入与奖励 | `demo` 输入，速度为默认 2.2。奖励为 `off` |
| 范式参数 | `rows = 7`、`cols = 7`、`blocks = 2`、`trials = 20`、`selection = "dwell"`、`dwell_time = 0.1`、`block_rest = 3`、`auto_exit = true` |
| 状态流 | `lsl_state = true`、`lsl_state_stream = "BcimiBench"`、`lsl_state_rate = 50` |
| 其余参数 | `countdown_seconds = 2`、`iti = 0`、`trial_timeout = 15`、`seed = 20261107`。本次测量使用的历史版本将每个 Block 限制为 300 秒，当前 Web Grid 已取消该限制。 |
| 运行方式 | 两个版本共用一个虚拟环境，通过 `PYTHONPATH` 指向各自 worktree 的 `src`。每轮间隔约 2 秒，测试期间不操作窗口 |

每轮的运行命令（`<label>` 为 `dev_r1` 至 `fix_r5`）：

```bash
python bench_run.py --label <label> --expect-src <worktree>/src \
  --data-root runs/main --xdf-root runs/main/xdf \
  --input demo --no-fullscreen --window-width 960 --window-height 720 \
  --rows 7 --cols 7 --blocks 2 --trials 20 --block-rest 3 \
  --selection dwell --dwell-time 0.1 --reward off --lsl-state-rate 50 --auto-exit
```

`bench_run.py` 还会附加 `run --run-now --no-dashboard-open --dashboard-port 0 --output-dir runs/main --session <label> --lsl-state --lsl-state-stream BcimiBench`。

测试脚本与会话在同一进程运行。等 LabRecorder 开始录制后，脚本才让开始页进入倒计时。脚本在进程内采集 PsychoPy/LSL 时钟配对，用线性拟合把 `events.csv` 的事件时刻换算到 LSL 时钟，两个版本使用同一换算方法。目标滞后的计算方法：从 `target_onset`，到 XDF 中第一条 block 与 `target.index` 相同的样本。命中滞后的计算方法：从 `hit`，到第一条 `last_trial` 为该试次的样本。XDF 使用原始样本时间，不做去抖动和流时钟校正。

10 轮均正常完成，每轮 40/40 命中。全部目标和命中都匹配到快照，没有漏配，也没有负滞后。每轮各有一条 `final: true` 样本，并带有末次结果。

| 指标 | `dev` | 修复分支 |
|---|---:|---:|
| 目标快照滞后 P50 | 13.1 ms | 11.1 ms |
| 目标快照滞后 P95 | 47.0 ms | 19.0 ms |
| 目标快照滞后最大值 | 54.8 ms | 20.6 ms |
| 目标快照滞后超过 25 ms | 40 / 200 | 0 / 200 |
| 各轮目标快照滞后 P95 | 37.7–49.1 ms | 16.4–19.3 ms |
| 命中快照滞后 P95 | 19.7 ms | 19.6 ms |
| 字段不一致的快照 | 444 / 6312 | 0 / 6328 |
| 常规定时样本间隔 P95 | 21.1 ms | 20.7 ms |
| PsychoPy 翻帧间隔 P50 / P95 | 33.2 / 33.9 ms | 33.0 / 33.8 ms |

- 修复分支的最大滞后约等于一个实测采样间隔（约 20.3 ms）。目标翻帧后立即提交，剩余延迟只来自定时采样。
- `dev` 上的不一致快照有两种。439 条出现在试次结束后：`last_trial` 已是该试次，但 `phase` 仍为 `run`，`target` 和 `trial` 仍停留在该试次开始时。另外 5 条是每轮的最终样本：`trial` 为 19，`last_trial` 已是第 20 个试次。修复分支的最终样本中，`trial` 为 20，与末次结果一致。修复分支的 10 次 block 结束中，也没有采到不一致快照。
- 时钟线性拟合残差不超过 20 µs，漂移小于 0.11 ppm。修复分支的 `target.onset_s` 与 `events.csv` 中 `target_onset` 的时刻一致。`summary.json` 中 `results.lsl_clock_alignment` 得到的偏移，与测试脚本的配对相差不超过 0.002 ms。
- 10 轮中有 9 轮，PsychoPy 窗口大部分时间约以 30 Hz 翻帧，只有修复分支第 1 轮约为 60 Hz。两个版本都出现了这种情况，应为窗口所在环境的原因。修复分支在 60 Hz（最大 18.9 ms）和 30 Hz（最大 20.6 ms）下结果一致。

该复测针对 `58c18d4`。之后的提交修复了 block 结束时的过渡快照和 `done` 的加锁顺序（见实现第 5、6 条），已由自动测试覆盖，尚未用 LabRecorder 复测。

原始数据保存在测试机的 `C:\Users\78122\lsl-bench`，不在仓库中：`runs/main/` 为 XDF、会话目录、日志和 `analysis.json`，`tools/` 为测试脚本 `bench_run.py`、分析脚本 `analyze.py`、批量运行脚本 `run_all.sh` 和 `lsl_api.cfg`。

时延按 PsychoPy 软件翻帧和 LSL 样本时间计算。以上测试均使用演示输入，实验设备与 EEG 链路的表现待带设备复录确认。
