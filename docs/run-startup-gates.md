# 运行启动流程重构：锁定配置 → 开启 LSL → 进入范式

> 状态：已实施（2026-12-03）。使用说明见 README“快速开始”一节。
>
> 后续变更（2026-12-03）：
> - LSL 事件标记流（`lsl`、`lsl_stream`、`recording/markers.py`）已整体删除，阶段 ② 只打开 LSL 状态流。
> - 运行中开关状态流（`/api/lsl`、`set_lsl_live`、事件 `lsl_state_changed`）已删除：状态流只在阶段 ② 按锁定的配置打开，结束页出现时关闭。outlet 从创建到关闭都只由它的发布器线程使用（创建、推送、查询连接数、最后一条样本、关闭；线程起不来时不会创建 outlet），关流不阻塞调用者；快照按 run_id 绑定；每次运行的 `source_id` 为 `bcimi-state-<session_id>`。
> - 状态流改为快速失败（2026-12-04）：请求启动时先检查 metadata（`check_state_metadata` → `validate_desc`），不合规就拒绝启动，不创建会话目录；阶段 ② 创建状态流时出现任何错误，运行立即失败（`startup_failed`，`stage=lsl_state`），不再“记下错误、没有状态流也继续”。`streams_opened` 不再带 `error`。
>
> 下文已按这些变更更新，第 1 节保留当时的背景。

## 1. 背景

原来的启动顺序写在 `app/session.py:start_session` 里，一口气执行到底：

```
点击“启动实验” → git 检查 → 分配 session_id/目录 → 写 session-config.toml → recorder
             → monitor.session_started（面板在这里打开 LSL 状态流）
             → paradigm.run（范式内部才创建 marker 流，随后打开 PsychoPy 窗口）
```

问题：

- **没有阶段边界**：开流和进入范式只隔几毫秒，操作员没有机会在实验开始前确认 LabRecorder 已经连上。
- **两个流不在同一时刻创建**：状态流在 `session_started` 时创建，marker 流在 `paradigm.run` 内部（`web_grid/runner.py`、`center_out/runner.py` 的 `build_marker_sink`）创建。状态流 metadata 里的 `<markers>` 有一段时间指向一个还不存在的流。
- **状态流 metadata 可能缺 session_id**：从 `_begin_run` 到 `session_started` 之间，面板已经可以手动打开状态流（`/api/lsl`），这时 session_id 还没分配。metadata 一经创建就不能修改，于是会定型为空值。
- **全屏窗口挡住面板**：单显示器时，窗口一打开操作员就看不到面板了。所有确认都应当在开窗口之前完成。

## 2. 目标流程

```
① 锁定配置   点“启动实验”
             git 检查 → 分配 session_id/目录 → 写快照 → recorder → 事件 session_locked
             之后本次运行的配置不可再改
                  │  面板阶段 locked，显示“开启 LSL”按钮       ← 闸门 1（手动）
② 开启 LSL   点“开启 LSL”
             创建状态流（带 metadata）→ 事件 streams_opened
                  │  面板阶段 ready，显示状态流是否已有客户端和“进入范式”按钮   ← 闸门 2（手动）
③ 进入范式   点“进入范式”
             事件 paradigm_entered → paradigm.run：开窗口 → intro → countdown → run …
```

## 3. 规则

| 规则 | 说明 |
|---|---|
| 跳过闸门 1 | `lsl_state` 关闭时，阶段 ② 没有要开的流：锁定后直接停在闸门 2，只显示“进入范式” |
| LSL 配置不可在 ② 修改 | 开哪些流、流名、频率都按锁定的配置执行，否则会和 `session-config.toml` 不一致。要改就中止，回到表单重新启动 |
| 状态流不能在运行中开关 | 只在阶段 ② 按锁定的配置打开（`lsl_state`），结束页出现时关闭；要改就中止后重新启动 |
| 在闸门处中止 | “中止”按钮在两个闸门处都有效。会话照常收尾：写 `summary.json`（`aborted: true`，并用 `aborted_before` 记下停在哪一步）、写事件 `aborted_before_paradigm`、关闭已经打开的流。运行记录的状态为 `aborted`，历史运行显示“中止” |
| 不用面板时 | CLI 或 `--no-dashboard` 使用 `NullMonitor`，两个闸门自动通过，三个阶段连续执行，行为和以前一样 |
| `--run-now` | 面板模式下由命令行直接启动（`source="cli"`）。闸门自动通过，这正是 `--run-now`“不点按钮就开始”的本意 |
| 不设超时 | 闸门可以一直等待，随时可以中止；面板上显示已等待的时长 |
| 只有拥有控制权的面板能操作闸门 | 沿用 `_require_control`；只读面板只能看 |
| 审计 | `events.csv` 记录 `session_locked`、`streams_opened`（detail 里有状态流名）、`paradigm_entered`，时间戳用的都是刺激时钟 |

## 4. 设计

### 4.1 监视协议（`core/monitor.py`）

`session_started(recorder)` 改成三个钩子：

```python
def session_locked(self, recorder) -> None
    """阶段 ①：配置已锁定，快照已写，recorder 已打开。"""

def wait_step(self, step: str) -> bool
    """阻塞到操作员放行 step（"streams" | "paradigm"）。返回 False 表示中止。"""

def streams_opened(self) -> Mapping[str, str | None]
    """阶段 ②：面板在这里打开状态流。
    返回监视器自己打开的流，例如 {"state": "BcimiState"}，写进 streams_opened 事件。
    想要的流创建失败时抛出异常，会话随即失败（startup_failed，stage=lsl_state）。"""
```

`NullMonitor` 的实现：`wait_step` 立即返回 True，`streams_opened` 返回 `{}`。

### 4.2 启动编排（`app/session.py`）

```python
def start_session(resolved, monitor=None, *, reward_catalog=None):
    locked = lock_session(resolved)           # ① git 检查、分配目录、写快照、code_version、session.log、recorder
    try:
        monitor.session_locked(recorder);  event session_locked
        if not monitor.wait_step("streams"):   return _abort_before(locked, "streams")
        opened = monitor.streams_opened(); event streams_opened
        if not monitor.wait_step("paradigm"): return _abort_before(locked, "paradigm")
        event paradigm_entered
        return paradigm.run(config, recorder, monitor=monitor)
    finally:
        recorder.close(); 移除 session.log sink
```

### 4.3 事件标记流（已删除）

最初的设计在阶段 ② 由框架创建 marker 流并传给 `Paradigm.run(..., markers=...)`。事件标记流删除后，`Paradigm.run` 恢复为 `run(config, recorder, monitor=None)`，阶段 ② 只由监视器打开状态流。

### 4.4 面板（`app/run_controller.py`、`panel/server.py`）

- `session` 新增 `await` 字段，取值 `"streams" | "paradigm" | None`，以及开始等待的时刻 `await_since`（页面据此显示“已等待 N 秒”）；新增阶段 `locked`、`ready`，以及点“进入范式”后、范式上报第一个阶段之前的 `entering`。
- `_view_locked`：写入 recorder、session_id、data_dir，`phase = "locked"`。这里不再打开状态流。
- `_view_wait(step)`：
  - step 为 `"streams"` 且没有启用 `lsl_state` 时，直接通过；`source == "cli"` 时，直接通过。
  - 否则设置 `await`，在 `_cond` 上等待，直到放行、中止或面板关闭。
- `_view_streams_opened()`：`lsl_state` 为真时先打开状态流（这时 metadata 里一定有 session_id），成功后才设置 `streams_open = True`；创建失败时抛出异常，运行失败。
- `advance(run_id, step)` 校验当前运行身份、等待步骤和停止信号。过期命令和错误步骤返回 HTTP 409。
- `POST /api/start` 返回本轮的 UUID `run_id`。中止和两步确认的 JSON 请求体都携带 `run_id`。缺失和无效 UUID 返回 HTTP 400。中止可以撤销尚未领取的运行。
- 运行中开关状态流的 `set_lsl_live` 和 `/api/lsl` 已删除（见文首的后续变更）。
- `lsl_status` 新增 `streams_open`，以及 `opening`：点了“开启 LSL”、状态流还在创建时为真。它和清除 `await` 在同一段加锁代码里设置（`_step_allowed`），建好或失败后清除，所以页面不会看到“已放行却还在等点击”的中间状态。
- `_end_run` 清理 `await`、`streams_open` 和 `streams_opening`。

### 4.5 前端（`webui/web_grid` 和 `webui/center_out`，共用文件两边同步修改）

- `ConfigPanel.vue`：工具栏顺序为“启动实验 | 中止 | 开启 LSL / 进入范式 | 已等待 N 秒”，根据 `state.await` 显示步骤按钮，状态文字随阶段变化。会出现和消失的按钮放在最后：步骤按钮消失时只有它后面的元素移动，“中止”不会被挪到鼠标下面（双击步骤按钮时的第二下）。
  - 两个按钮在同一位置互相替换：点过后保持忙碌，直到 `await` 变化（请求出错时立即恢复，最多 3 秒）。
  - “进入范式”在状态流已发布但 `lsl.consumers` 为 0 时先弹确认框，点“仍要进入”才放行。这同时挡住了双击“开启 LSL”时落在“进入范式”上的第二下（刚开流时不可能已有客户端连接）和忘了确认录制软件的情况；录制软件已连上时直接进入。确认框点框外不会关闭（Esc 或“取消”关闭），免得双击“进入范式”的第二下落在框外把它关掉。
- `stores/config.ts`：新增 `openStreams()` 和 `enterParadigm()`。
- `LslCard.vue`：只显示状态流的状态（等待“开启 LSL”、正在创建、发布中及已推送条数和是否已有客户端连接、已关闭），没有开关。
- `lib/format.ts`：新增阶段文字 `locked`（配置已锁定）、`ready`（等待进入范式；状态流确实在发布时显示“LSL 已就绪”）、`entering`（正在进入范式）。
- `types.ts`：`StationState` 新增 `await`、`await_since`、`streams_open`；`LslStatus` 新增 `streams_open`、`opening`。
- 重新构建两个前端的 static。

## 5. 测试

- `tests/test_session_start.py`：
  - 闸门顺序：locked → wait streams → streams_opened → wait paradigm → run；
  - 在每个闸门处中止时，summary 和事件都正确，且 paradigm.run 没有被调用；
  - 三个审计事件都写入了 `events.csv`；
  - 用 `NullMonitor` 时自动连续执行。
- `tests/test_station.py`：
  - 闸门 1 跳过（`lsl_state` 关闭）；
  - `advance` 在错误的阶段返回 409；
  - 中止能唤醒正在等待的闸门；
  - `source="cli"` 自动通过；
  - `/api/lsl` 已不存在（404）；
  - 快速失败：metadata 不合规时拒绝启动；状态流创建失败或发布器启动失败时，阶段 ② 抛出异常；
  - 状态流在 ② 打开，且 metadata 带 session_id；
  - 两个新接口；

- e2e（`run.spec.ts`，两个前端相同）：
  - 启动后点“进入范式”完成一次运行；开流后在阶段 ② 中止；
  - 双击“开启 LSL”（两次点击间隔 5 ms 和 150 ms）既不进入范式也不中止，没有客户端时会弹确认框，确认后才进入；
  - 没有客户端时双击“进入范式”，确认框保持打开；
  - 两个步骤按钮出现、消失时，“中止”在工具栏里的位置不变；
  - 每个测试结束后中止它留下的运行（`afterEach`），一个测试失败不会拖垮后面的测试。

## 6. 文档

- `README.md`：在“快速开始（Web 控制台）”一节加入三阶段流程，并更新状态流的生命周期表。
- `app/session.py` 和 `core/monitor.py` 的模块文档。
