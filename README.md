# BCI MI 范式框架（PsychoPy）

一个用 **PsychoPy** 编写的 BCI（脑机接口）实验范式框架，按范式插件组织。仓库当前自带两个范式：**web-grid 离散目标选择**（屏幕显示网格，每次高亮一个目标格，被试通过 BCI 解码器、鼠标或串口摇杆移动光标，并用点击或停留完成选择）与 **center-out 中心—外周到达**（光标从中心移向环上目标）。程序记录行为数据（web-grid 计算信息传输率 BPS；center-out 报告命中率、RT 与路径效率），并可通过 LSL 状态流向其他程序（如 LabRecorder）实时发布实验状态。

> 本仓库负责**刺激呈现、输入接入、行为记录和 LSL 状态发布**，不包含 EEG 解码算法。解码器可以发布 LSL 控制流，把光标控制量和点击发送进来。

## 范式与扩展

框架把每个实验范式当作一个插件：

- 共享层（`app/`、`core/`、`panel/`、`presentation/`、`recording/`、`reward/`、`velocity_inputs/`）不依赖任何具体范式；
- 每个范式是 `src/bci_mi_paradigm/paradigms/` 下的一个子包，自带配置类、控制台表单字段、CLI 参数、运行器和**自己的前端**（`webui/` 包）；
- `src/bci_mi_paradigm/paradigms/__init__.py` 是注册表；每个范式有自己的命令和前端：
  web-grid 用 `uv run webgrid`，center-out 用 `uv run centerout`；框架入口 `bcimi --paradigm <name>` 可运行任意范式
  （`--paradigm webgrid` / `centerout` 等命令别名也接受）。

新增范式需要在 `paradigms/` 下加一个包并导出 `PARADIGM`（实现 `core.paradigm.Paradigm` 契约），
在 `pyproject.toml` 的 `[project.scripts]` 里注册一行范式命令（如 `webgrid = "...paradigms.web_grid.cli:main"`），
再为它建一个前端工程（`webui/<paradigm>/`，构建到该范式的 `webui/static/`）；共享面板 API、记录与奖励层无需改动。

![界面预览](docs/preview.png)

## 环境

- Python **3.11**（`pyproject.toml` 限定 `>=3.11,<3.12`，`.python-version` 为 `3.11`）
- [uv](https://docs.astral.sh/uv/)
- PsychoPy `2026.2.5`（由 `uv.lock` 锁定）
- Windows 10/11（暗色主题默认字体为 `Noto Sans SC`，经典主题为 `Microsoft YaHei`）

```powershell
uv sync
uv run webgrid --version
```

`pylsl`（LSL 状态流与速度输入）和 `loguru`（日志）已是默认依赖，`uv sync` 即可安装；监控/控制页面只用 Python 标准库，不需要额外组件。

## 快速开始（Web 控制台）

所有操作都在浏览器里完成：填参数 → 启动 → 实时监控。运行 `webgrid` 会启动本地控制台（默认 `http://127.0.0.1:8765/`，自动打开浏览器），在页面上点“启动实验”才开始，结束后可以直接改参数再跑一次，无需重启。

页头会显示当前运行的范式（例如「BCI Web-Grid（web_grid）」），用来确认这个控制台服务的是哪个范式。

```powershell
uv run webgrid                                   # 打开控制台，等你在页面上点启动
uv run webgrid --config configs/default.toml     # 用配置文件预填参数
uv run webgrid --no-dashboard-open               # 只启动服务、不自动开浏览器
```

页面左侧是参数表（被试、block 数、每 block trial 数、grid 行列、trial 间休息、选择方式、光标限制、输入源、LSL 等），右侧实时显示：网格中的当前目标与光标、block/trial 进度、命中/超时/误点/命中率/RT/BPS、反应时图、每个 block 的结果、最近 trial、历史运行和日志。“中止”按钮等同于按 Esc。

输入方式下方的“输入设备”卡片会显示当前模式；点“配置…”只弹出该模式需要的参数（演示速度 / 摇杆串口等 / LSL 流参数），不再把摇杆和 LSL 的细节平铺在参数表里。

不是程序默认值的参数都显示来源标签（设备默认值、配置文件、设备配置、CLI、WebUI、导入、重跑），来源是文件时 tooltip 显示具体路径。表单是服务端的草稿：每次运行后草稿变为该次运行的配置，所以不改表单再点启动就会用同样的参数和来源再跑一次。工具栏可以**导入**配置文件（实验文件、设备文件或某次会话的 `session-config.toml`）、**导出**当前表单（三种格式），或**重置**为启动时的配置。

![控制台](docs/dashboard.png)

其它启动方式：

```powershell
# 不改参数，直接用命令行参数立即开始（仍可在页面上监控）
uv run webgrid --run-now --input demo --trials 8 --auto-exit

# 完全不用网页
uv run webgrid --no-dashboard --input mouse

# 串口 Hall 摇杆 / LSL 控制解码器
uv run webgrid --input joystick --input-joystick-port COM4
uv run webgrid --input lsl --input-lsl-stream BcimiVelocity
```

点“启动实验”后，启动分三步，每一步都要在面板上确认后才会继续：

| 步骤 | 面板按钮 | 做了什么 |
| --- | --- | --- |
| ① 锁定配置 | “启动实验” | git 检查 → 分配 session_id 和目录 → 写 `session-config.toml` → 打开数据文件。此后本次运行的配置不再改变 |
| ② 开启 LSL | “开启 LSL” | 准备并隐藏实验窗口。Web Grid 创建一条逐帧行为流，Center-Out 创建状态流和光标流。面板显示客户端连接状态 |
| ③ 进入范式 | “进入范式” | 显示已准备好的窗口，或在未启用 LSL 时打开窗口。开始页上点击或按空格后进入倒计时。Web Grid 的行为流或 Center-Out 的状态流已开启但尚无客户端连接时，面板会弹出确认框，点“仍要进入”才继续 |

- Web Grid 的开关是“发布 LSL 行为流”，Center-Out 的开关是“发布 LSL 状态流”。两者均对应 `--lsl-state`。未启用时自动跳过步骤 ②，直接点“进入范式”。
- 步骤 ③ 的确认框是为了确认录制软件已经连上：忘了看“LSL 数据流”卡片，或者双击“开启 LSL”时第二下落在随即出现的“进入范式”上（刚开流时不可能已有客户端连接），都会先停在确认框；点“取消”或按 Esc，运行仍停在步骤 ③；点框外不会关闭它，免得双击“进入范式”时第二下落在框外把提示关掉。按钮点过后保持忙碌，直到页面收到步骤已变化的推送（最多 3 秒），所以双击不会在旧按钮上报“操作失败”。
- 启用 LSL 发布后，流配置或创建失败会阻止实验继续。
  - 点“启动实验”时先检查这次运行的 metadata，不合规就直接拒绝启动，不创建会话目录（见下文“流 metadata”）；
  - 步骤 ② 准备窗口或创建任一流失败时，运行结束并关闭已创建的资源。`events.csv` 的 `startup_failed` 事件会标明失败阶段（`window`、`lsl_state` 或 `lsl_cursor`）。
- 等待期间按钮旁显示已等待的时长，不会超时；“中止”随时有效。在步骤 ②、③ 之前中止时，会话照常收尾：`summary.json` 里 `aborted_before` 记下停在哪一步，`events.csv` 记录 `aborted_before_paradigm`。
- `events.csv` 依次记录 `session_locked`、`streams_opened`（记录本次开启的流名）、`paradigm_entered`，用来审计每一步的时刻。
- 所有确认都在全屏窗口打开之前完成，单显示器也能操作面板。
- `--run-now` 由命令行直接启动，以及不带面板的运行（`--no-dashboard`），三步自动连续执行。

**单面板操作与已知限制。** 请由一名操作员在同一个浏览器标签页中依次控制各轮实验。“开启 LSL”和“进入范式”的确认请求只携带步骤信息。若上一轮的请求延迟到下一轮恰好等待同一步骤时才到达，下一轮可能被提前放行。点击后请等面板显示步骤已变化；如果连接中断或状态长时间没有更新，请先刷新当前标签页，核对运行状态后再操作。中止后请等面板回到空闲状态，再启动下一轮。

设计细节见 [docs/run-startup-gates.md](docs/run-startup-gates.md)。

数据默认写入 `data/<subject>/ses-<timestamp>/`。

命令行也支持对应的主要参数，例如 `uv run webgrid --run-now --blocks 3 --trials 20 --rows 8 --cols 10`。

### Center-Out 任务

第二个范式是中心—外周到达（center-out）：光标先回到中心，外周目标激活后移动到目标上停留或点击。

```powershell
uv run centerout
uv run centerout --config configs/center_out.example.toml
uv run centerout --target-count 8 --trials 40 --selection click
uv run centerout --no-auto-recenter  # 关闭“命中后光标自动回中”（默认开启）
```

![Center-Out](docs/center-out.png)

试次流程、几何参数与数据列见 [docs/center-out.md](docs/center-out.md)。

## 界面风格

默认 **12×12** 网格，采用 CursorTasks 的 dark blue/red 视觉语言：

- 深蓝黑底板（`#050D19`）+ 细白网格线，不留单元格间隙；
- **任务界面默认不显示文字**：无 BPS/NTPM、无目标进度、无错误数、无图例；开始页始终显示完整指导语；
- 目标格为纯色块：蓝色；
- 目标带同色光晕，光标进入目标时放大 1.15×；
- 蓝色目标 = 左键；光标为红色发光圆点（带光晕和渐隐拖尾）；悬停单元格显示目标色描边，误点单元格短暂闪红；
- 倒计时只显示光标（固定在中心，无十字注视点），倒计时期间光标不随输入移动，点击也不计；鼠标模式下倒计时期间指针被保持在窗口中心，block 正式开始后光标直接跟随指针的绝对位置（不再周期回中），指针到窗口边缘时光标才到边缘，往回移动立即响应；Windows 下位置直接读取 `GetCursorPos`，不依赖 Pyglet 事件缓存，快速甩动不会先卡住再跳变；首次启动会先显示开始页，点击实验窗口后才确认光标回中并开始倒计时，回中失败会报错而不是带偏移开始；结束后为空白屏，保存路径只打印在实验者控制台。

主题默认 `dark`（暗色发光）；启动时加 `--theme classic`，或在 WebUI 的“显示”组选择 `classic`，即可切回经典白底黑线、无光晕/拖尾的样式。`theme` 也可以写在 `--config` TOML 里。

![暗色发光主题](docs/preview.png)

![经典白底主题](docs/preview_classic.png)

修改默认网格：

```powershell
uv run webgrid --rows 10 --cols 10
```

## 范式流程

1. 启动后先显示**开始页**：完整指导语 + 网格 + 中央光标 + 开始提示；在实验窗口内点击或按空格，窗口获得输入激活后才进入准备阶段。
2. 开始页确认后再次将光标居中，随后进入倒计时；倒计时 `countdown_seconds` 秒（默认 2 s）内光标固定在中心、不随输入移动，之后出现第一个目标，光标才开始响应输入。
3. 每个试次：
   - 随机高亮一个蓝色目标格，光标保留在上一帧位置；
   - 被试移动光标到目标格；
   - **click** 模式：按下与目标颜色对应的鼠标/BCI 按键；**dwell** 模式：在目标格内连续停留 `dwell_time` 秒自动选择。
4. 命中：立即进入下一个目标；如果设置了 `iti`，先显示空网格和光标。
5. 点错：目标保留，可继续尝试；仅用视觉提示（光标/单元格闪红），不显示文字。
6. 单个目标超时（默认 15 s）会结束当前试次。每个 Block 完成 `trials` 个试次后结束，命中和超时各计一次，误点不增加试次数。
7. 多 block 时，block 之间先休息 `block_rest` 秒；下一个 block 开始时光标**自动回到中心**（鼠标模式同时把指针移回窗口中心），确认回中后再进入倒计时（倒计时期间同样固定在中心），回中失败会报错结束会话，不会带着偏移开始。
8. 结束后显示空白屏；实验者按空格或 Esc 退出，数据路径打印在控制台。

网格默认 **12×12**；`--rows/--cols` 可调。目标序列使用洗牌袋（每个格子在一个袋内出现一次），避免连续重复，同时保证空间覆盖均衡。

默认光标可以移动到窗口任意位置；勾选页面上的「光标限制在 Grid 内」（或 `--clamp-cursor-to-grid`）后，光标最多停在网格外沿，点击与停留选择也只能落在网格内。

## 数据中的计分（界面不显示）

设：

- `N = rows × cols`：网格格子数
- `H`：命中数，`M`：误点次数，`T`：超时数
- `net = H − M`：净正确目标数

则：

```text
每目标信息量 = log2(N)                          （bit/target）
NTPM          = net / duration_min                （targets/min，可为负）
BPS           = log2(N) × max(net, 0) / t         （bit/s）
```

`BPS` 采用 Nuyujukian et al. 2021（*Technical Report 01: GPT-BCIs*）Eqn. 2 的
achieved-bitrate 定义：`B = log2(N) × max(S_c − S_i, 0) / t`。论文里写作 `log2(N − 1)`，
是因为其中有一个符号是 delete 键；web-grid 没有 delete 键，因此直接使用 `log2(N)`。
`max(…, 0)` 保证误点多于命中时 BPS 为 0，而不是负数（NTPM 仍保留原值，可为负，便于分析）。

`t` 是所有 trial 中目标在屏的时间之和（target onset → finish）：开始页、countdown、ITI、block 间休息都不计入。`summary.json` 同时保留 `wall_duration_s` 作为整个 block 的实际墙钟时长。

示例：12×12、120 s 内 20 次命中、1 次误点：

```text
net = 19, NTPM = 9.5, bits/target = log2(144) ≈ 7.17, BPS ≈ 1.14
```

> 目标固定为蓝色，只接受左键；右键/中键不会成为有效选择。点错位置计一次 misclick，目标保留。

## 串口 Hall 效应摇杆

```powershell
uv run webgrid --input joystick --input-joystick-port COM4 --input-joystick-baud 9600
```

实验室摇杆是 USB 转串口的 HZL Hall 效应手柄（RS232/RS422/RS485），不是 HID 手柄，所以走串口协议而不是 `psychopy.hardware.joystick`。默认 **9600 8N1**、通用 9 字节帧：

```text
FF YYH YYL XXH XXL ZZH ZZL Button CH
```

- `YY/XX/ZZ` 为大端原始轴值，中心 `0x0200`，范围 `0x0030–0x03D0`；Z 轴保留不用；
- `Button` 的 bit 5 是扳机，作为 1 号点击上报（因此 click 和 dwell 两种选择都可用）；
- `CH` 是除 `FF` 外各字节之和的低 8 位。校验失败会丢帧并自动重新同步。

常用参数：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--input-joystick-port` | 空 | 串口，如 `COM4`；`input=joystick` 时必填 |
| `--input-joystick-baud` | 9600 | 波特率 |
| `--input-joystick-address` | 0 | 0 = 通用 9 字节帧；1–64 = 总线寻址 10 字节帧 |
| `--input-joystick-feedback-duration` | 2.0 | 反馈时长（秒）：满偏时光标从中心到窗口边缘所需时间，X/Y 两个方向相同 |
| `--input-joystick-invert-x` / `--no-input-joystick-invert-x` | 关 | X 轴反向（左右） |
| `--input-joystick-invert-y` / `--no-input-joystick-invert-y` | 关 | Y 轴反向（上下） |
| `--input-joystick-stale-after` | 0.4 | 定时发送超过该时长无帧就停住光标（不保持最后速度） |

串口读取在后台线程完成，渲染循环只排空队列，不会阻塞。`status()` 会给出帧数、无效帧、丢帧、延迟和 stale 状态。

> 扳机固定映射为 **1 号键**；只有左键/扳机是有效选择。

## LSL 控制解码器

```powershell
uv run webgrid --input lsl --input-lsl-stream BcimiVelocity
```

外部解码器发布一个 LSL 流；必须**同时匹配名称 `BcimiVelocity` 和类型 `Control`** 才会连接。只匹配名称或只匹配类型都不会连接，这样不会误连到同名的其他类型流。每个样本是浮点数组：

```text
[timestamp, control_x, control_y, button?]
```

- `control_x/control_y`：无量纲控制量，范围 [-1, 1]，`+x` 向右、`+y` 向上；超出范围会被截断，非有限值按无效样本丢弃。速度按 BCI2000 CursorTask 的约定换算：`控制量 / feedback_duration`，即满控制量时光标在 `--input-lsl-feedback-duration`（默认 2 s）内从中心移到窗口边缘，X/Y 两个方向相同；
- 数组中的 `timestamp` 仅供参考。程序使用 LSL 样本时间戳计算控制样本的时间间隔。
- `button`（可选第 4 通道）：0 = 松开，1/2/3 = 点击，只在上升沿产生一次选择；
- 两个有效样本之间，光标沿用上一次的控制量。要让光标保持静止并继续实验，请持续发送零控制量样本（如 `[t, 0, 0]`）。
- **断流会中止实验。** 如果超过 `--input-lsl-stale-after`（默认 1 秒）没有新的有效控制样本，程序会停止光标运动，将实验标记为 `failed`。启用本地记录时，`events.csv` 会记录 `input_failed` 事件，原因为 `stale`。
- 如果尚未收到首个有效样本，程序从开始试次评分时起计算等待时间，使用同一超时阈值。读取 LSL 流时报错会立即中止实验，原因为 `read_error`。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--input-lsl-stream` | `BcimiVelocity` | 流名称 |
| `--input-lsl-type` | `Control` | 必须匹配的流类型 |
| `--input-lsl-feedback-duration` | 2.0 | 满控制量时中心到边缘的时间（秒） |
| `--input-lsl-timeout` | 5 | 名称+类型匹配的总超时（秒） |
| `--input-lsl-stale-after` | 1.0 | 等待首个或下一个有效控制样本的最长时间（秒），超时中止实验 |

最小的发送端（Python，需要 `pylsl`）：

```python
import time

from pylsl import StreamInfo, StreamOutlet, cf_float32

info = StreamInfo("BcimiVelocity", "Control", 3, 100, cf_float32, "demo")
outlet = StreamOutlet(info)
while True:
    outlet.push_sample([0.0, 0.5, 0.0])  # [timestamp, control_x, control_y]
    time.sleep(0.01)
```

`input=lsl` 时如果启动阶段找不到流，会直接报“no LSL control stream matched …”，不会带着空输入开始实验。

## LSL 行为数据录制

### Web Grid 逐帧行为流

在“LSL 行为流”分组勾选“发布 LSL 行为流”，或运行 `uv run webgrid --lsl-state`。点击“开启 LSL”后，在 LabRecorder 勾选 **BcimiFrame** 和所需的神经数据流，开始录制后再点“进入范式”。客户端连接状态无法证明录制已经开始。

- 默认流名为 `BcimiFrame`，可用 `lsl_state_stream` 修改。类型固定为 `BciMiFrame`，源标识为 `bcimi-frame-<run_id>`。流头和样本的 schema 均为 `bcimi.frame/2`。单通道 JSON 字符串，标称频率 0 Hz。请从 Web Grid 配置中删除 `lsl_state_rate`。
- 读端先检查 `kind`。进入范式时，第一条消息为 `session_start`，随后每次翻帧发送一条 `frame`，运行结果确定后发送一条 `session_end`。会话消息的 `events` 数组以同名事件结尾，`cursor_samples` 为空，无 `frame_index` 和 `flip_s`。结束时尚未随帧发送的事件（例如最后的 `block_end`）排在 `session_end` 前面。
- 显示帧的 `frame_index` 从 0 递增。LSL 时间戳等于 PsychoPy 的 `flip_s`（会话消息用事件的 `time_s`）加流头 `desc/psychopy_to_lsl_offset_s`。独立线程负责序列化和发送，队列上限为 4096 条。
- 摘要的 `results.lsl_frame` 记录发送线程结束或等待超时时的统计。`frame_count` 只计显示帧，`enqueued` 和 `sent` 分别统计入队和本机推送成功的消息，均包括会话消息。正常完整运行时两者都等于 `frame_count + 2`。
- `session_start_sent` 表示开始消息是否已成功推送。`session_end_status` 为 `sent`（本机推送成功）、`failed`（未能入队或推送失败）或 `unknown`（等待超时，仍无法确定推送结果）。传输异常写入 `results.lsl_frame.error`。推送成功后若关闭发送端出错，状态仍为 `sent`。结束消息发送失败不会改写已确定的实验状态。
- `state` 包含阶段、目标、光标和驻留进度，`progress` 和 `metrics` 记录进度和计分。坐标单位为窗口像素，原点在窗口中心，向右、向上为正。连续轨迹使用 `cursor_samples`，每个点为 `[t_lsl, x_px, y_px]`。未采样时数组为空，同一帧可包含按下时的位置和随后的光标位置。
- 会话、区块和试次的开始与结束事件和 `result/events.csv` 共用事件名和 `time_s`。按顺序遍历 `events`，按运行、`block` 和 `trial` 配对 `trial_start` 和 `trial_end`。用事件的 `time_s` 加流头偏移量换算到 LSL 时间。点击和驻留达标可能早于携带该事件的翻帧。试次结束事件还包含 `outcome`、`reason`、`rt`、`misclicks` 和 `end_position`。
- 启用行为流时，Web Grid 先翻帧，等待发送线程将含 `trial_end` 的帧交给本机 LSL，再执行奖励策略。普通帧继续异步发送。本机 `push_sample()` 成功返回不保证 LabRecorder 已写入 XDF。发送失败或等待超过 2 秒时，本次运行按失败收尾，该试次不触发奖励。关闭行为流时保持原来的即时奖励时序。
- 含 `trial_end` 的帧中的奖励计数尚未包含本次奖励。`rewards.csv` 的 `monotonic_s` 记录触发奖励的试次结束时刻，实际发放还需等待翻帧、发送和设备处理。
- 只有 `session_end` 携带 `final=true`。该消息包含 `frame_count`、`status`、`error` 和结算后的 `metrics`（含奖励统计）。正常完成为 `finished`，实验中按 Esc、面板中止、关闭实验站为 `aborted`，键盘中断为 `stopped`，程序异常为 `failed`。已开流但进入范式前取消时仅发送 `session_end`。退出已完成的结束页不会再次发送。
- 若进程被强杀、发送端故障或接收端断开，结束消息可能缺失。最终结果以 `result/summary.json` 为准。

### Center-Out 状态流与光标流

Center-Out 使用定时状态流 `BcimiState` 和独立的光标流 `BcimiCursor`。下列生命周期和定时快照说明适用于 Center-Out。

**生命周期：流只在实验运行期间存在，范式一结束立即关闭。**

| 时刻 | 流状态 |
| --- | --- |
| 已启用、实验未开始 | 不存在（不会产生任何数据） |
| 点“启动实验”（步骤 ① 锁定配置） | 还不存在 |
| 点“开启 LSL”（步骤 ②） | 按锁定配置创建流。等待进入范式时样本的 `status` 为 `starting` |
| 点“进入范式”（步骤 ③） | 样本的 `status` 变为 `running`，范式开始上报自己的 `state.phase` |
| 范式结束、出错或中止 | 发送一条 `final=true` 的样本。其 `status` 为 `finished`、`failed`、`aborted` 或 `stopped` |
| 下一次运行 | 为新 UUID 开流，流名可复用 |

状态流的 `source_id` 为 `bcimi-state-<run_id>`。UUID 在启动受理时生成，同一会话标签的多个运行各有独立的流标识。`session_id` 用于对应会话目录。无面板运行同样按锁定配置开流，自动放行启动步骤。

在步骤 ② 和 ③ 之间，请在 LabRecorder 同时勾选状态流和 `BcimiCursor` 并开始录制。确认“LSL 数据流”卡片中两行均显示“已有客户端连接”。该提示表示有客户端订阅，是否正在写入文件请在 LabRecorder 中确认。光标流在范式开始前可以已连接且发送条数为零。进入范式前的确认框只检查状态流。没有订阅光标流时，LabRecorder 录制的状态流仍可用于提取试次。实验结束后，默认的 inlet 会在超时后返回 `None`，用 `recover=False` 打开的 inlet 会抛出 `LostError`（下方示例用的是后者）。

> ⚠️ **已知限制：最后一条样本（`final=true`）不保证送达。**
>
> - **原因**：liblsl 异步发送，`push_sample` 只是把数据放进发送队列；outlet 没有“等发送完毕”的接口，销毁 outlet 时还没发出的数据会被丢弃。在本机实测推送后立即关流，最后一条样本丢失 4/10～10/10。
> - **现在的处理**：推送最后一条样本后，如果有客户端连接，发布线程等待 `FINAL_LINGER_S`（0.3 s，`recording/lsl_state.py`）再关流。本机实测等待 0.05 s 起即 10/10 送达，0.3 s 留了余量。这是经验值：录制软件在另一台机器上、网络较慢时仍可能丢失。
> - **为什么不能彻底解决**：liblsl 的同步模式（`transp_sync_blocking`，推送返回时数据已写入每个客户端的连接）只支持定长格式；状态流是变长的 `string`（JSON），创建同步 outlet 会失败。
> - 客户端也应将流结束（`pull_sample` 返回 `None` 或抛出 `LostError`）作为运行结束的信号，避免一直等待 `final=true`。运行结束的准确时刻以会话目录下的 `result/events.csv` 为准。

⚠️ 如果同时用 LabRecorder 记录这个流，流消失会被视为该流结束（对应记录文件收尾）。需要跨多次运行连续记录时，请只录 EEG 的流，每次运行再单独录状态流。

命令行启用（同样是“运行时才开流”）：

```powershell
uv run webgrid --lsl-state
uv run webgrid --no-dashboard --lsl-state --lsl-state-stream MyRig
```

下例展示旧版 Web Grid 的 `bcimi.state/3` 定时快照，仅供识别历史数据。Center-Out 仍使用这一快照结构，目标和指标字段由范式决定。

```json
{
  "schema": "bcimi.state/3",
  "run_id": "7d88c617-4e8a-42b6-9458-e71f3a147988",
  "session_id": "20261107-171124",
  "status": "running",
  "error": null,
  "final": false,
  "state": {
    "phase": "run",
    "target": {"index": 3, "row": 6, "col": 7, "label": "r6c7", "button": 1, "position": [58.0, -29.0]},
    "cursor": [27.9, 14.0],
    "dwell_progress": 0.0,
    "fps": 60.1
  },
  "progress": {"block": 1, "trials_done": 2, "block_elapsed": 2.5},
  "metrics": {"hits": 2, "timeouts": 0, "misclicks": 0, "block_bps": 2.37},
  "last_trial": {
    "block": 1, "trial": 2, "cell": "r3c2", "outcome": "hit", "rt": 0.135,
    "offset_s": 6.135, "end_position": [-232.125, 145.25]
  }
}
```

开流时三个命名空间可以为空。范式自行决定何时提交阶段、目标、进度和指标。只有已提交试次才有 `last_trial`。接收端可以用 `status` 区分启动、运行和收尾。

Web Grid 和 Center-Out 的 `state.target.position` 与 `state.cursor` 都是质心坐标 `[x, y]`，单位为像素，精确到 0.1 像素。原点在窗口中心，x 向右、y 向上。没有目标时，`state.target` 为 `null` 或在启动时省略。

历史 Web Grid 快照的字段对应关系如下。新录制请直接读取 `events`。

| 阶段 | `progress.trials_done` | `state.target` | `last_trial` |
| --- | --- | --- | --- |
| `run` | `state.target.index − 1` | 正在进行的目标 | 上一个试次（block 内第一个目标时为上一 block 的试次，首轮首试次前省略） |
| `iti` | 刚结束的试次编号 | 保留刚结束的目标 | 刚结束的试次，`trial` 相同 |
| `rest` | 该 block 已完成的试次数 | `null` | 该 block 的最后一个试次 |
| `done` | 最后一个 block 已完成的试次数 | `null` | 会话的最后一个试次；正常结束时它只出现在最终样本中 |

试次结果与随后的阶段一起出现：命中或超时后，同一条快照里已是 `iti`、`rest` 或 `done`，不会出现目标已有结果但仍标记为 `run` 的快照。

样本的发送时刻使用 LSL 自带的时间戳（`pull_sample()` 返回的第二个值，LabRecorder 也会写进 XDF）。LabRecorder 用流的时钟校正把样本与其他流对齐。Web Grid 的 `state.target.onset_s` 记录目标翻帧时间。两种范式的 `last_trial.offset_s` 都记录试次结束时间。这些值与 `events.csv` 中 Web Grid 的 `time_s`、Center-Out 的 `monotonic_s` 使用同一个 PsychoPy 时钟。

两种范式的 `last_trial.end_position` 都以 `[x, y]` 保存试次结束时的光标位置，使用与 `BcimiCursor` 相同的窗口像素坐标和计算精度。点击命中取按下时的位置，驻留命中和超时取判定帧的位置。光标随后移动或回到中心时，已记录的终点保持不变，直到下一个结果替换 `last_trial`。State 定期发送快照，连续两次快照之间结束的多个试次可能只保留最后一个结果。

Web Grid 的 Block 按试次数结束。单个试次从目标显示时开始计时，`trial_timeout` 设为 0 可关闭试次限时。Center Out 从目标激活时开始计算试次限时，从 Block 开始时计算整组限时。两种限时都启用时，Center Out 取较早的截止时刻。

两种范式都从首次观测到光标在目标内的帧开始计算驻留时间，离开后清零。相邻帧间隔最多计入 250 ms。驻留在截止时刻或之前达标即算命中，稍后才达标算超时。即使下一帧稍晚才确认命中，试次结束时间和 RT 也按驻留达标时刻计算。

Web Grid 会话的 `summary.json` 在 `results.lsl_clock_alignment` 保存首尾的 PsychoPy 与 LSL 时钟配对。计算事件到首条快照的延迟时，先用配对将事件时间转到 LSL 时钟。如果分析使用了 XDF 流时钟校正，也给换算后的事件时间应用同一校正。墙上时钟见 `events.csv` 的 `utc` 列。

### Center-Out 光标轨迹流 BcimiCursor

| 属性 | 约定 |
|---|---|
| 名称与类型 | `BcimiCursor`，`BciMiCursor` |
| 关联标识 | `bcimi-cursor-<run_id>`，通过 `desc/session/run_id` 与状态流配对 |
| 格式 | `bcimi.cursor/1`，两个 double64 通道 `[x, y]`，非固定频率（标称 0 Hz） |
| 坐标 | 窗口中心为原点，向右、向上为正，单位为窗口像素，保留计算精度 |
| 时间 | 实验帧或事件的 PsychoPy 时间加上流头 `desc/psychopy_to_lsl_offset_s`，单位为秒 |

倒计时、运动、试次间隔和休息阶段在更新光标时记录样本。相同位置在不同时间仍会记录。目标首次显示、Center-Out 目标激活时也记录对应翻帧样本。一次有效点击可能在帧内发生，这时先记录点击位置，再记录帧末位置。驻留命中和超时使用判定帧的样本。若达标时刻落在两帧之间，光标流保留实测帧，不额外插入推算的光标样本。同一时刻、同一坐标只写一次。

离线切段时，在原始 XDF 时间轴上用 `t_lsl = t_psychopy + psychopy_to_lsl_offset_s` 换算试次边界。偏移量在每次开流时测一次，适用于本机原始时间戳。若读取器已进行跨设备时钟校正，边界和样本需要应用一致的校正。该时间表示实验处理的位置或事件时刻，不代表输入设备硬件的采样时刻。

光标流使用独立的发送线程，最多缓冲 4096 条。每帧先把已判定的试次和事件写到本地，再提交光标样本。队列满、发送失败或排空超时时，运行以 `failed` 结束，Center-Out 的 `events.csv` 记录 `lsl_cursor_failed` 和 `run_failed`。

`summary.json` 的 `results.lsl_cursor` 包含入队数 `enqueued`、已交给本机 LSL 的样本数 `sent` 和错误 `error`。可将 `sent` 与 XDF 的光标样本数对照。接收端晚订阅或断开时仍可能少录。

实时监控使用保留一位小数的 `state.cursor`。读取试次终点请使用 `last_trial.end_position`，即使首次收到结果时光标已经移动，也能取得该试次的终点。连续轨迹分析请使用独立的光标流。

#### 状态流 metadata（`desc`）

一次运行内不变的信息只在建流时写一次，放在流描述 `desc` 里；LabRecorder 会把它存进 XDF 的 stream header。内容由参数声明自动生成：所有 `CONDITION` 类参数（被试经历的实验条件）都会导出，所选设备的 `CONDITION` 参数也会导出；端口、流名等 `HOST` 参数和数据目录等 `ARCHIVE` 参数不导出。界面语言、字体、主题、全屏、窗口宽高、隐藏系统光标这些显示细节在声明里标了 `stream=False`，也不导出；新增参数如果和分析无关，同样在 `param(...)` 里加 `stream=False`。

```xml
<desc>
  <manufacturer>bci-mi-paradigm</manufacturer>
  <schema>bcimi.state/3</schema>
  <session><paradigm>web_grid</paradigm><subject>sub-01</subject><session_id>20261107-171124</session_id><run_id>7d88c617-4e8a-42b6-9458-e71f3a147988</run_id></session>
  <condition><blocks>2</blocks><block_rest>10.0</block_rest>…<seed>20261107</seed><input>joystick</input>…
             <rows>12</rows><cols>12</cols><selection>dwell</selection><dwell_time>1.0</dwell_time>
             <trial_timeout>15.0</trial_timeout><iti>0.0</iti></condition>
  <devices><input><feedback_duration>2.0</feedback_duration>…</input></devices>
  <state_rate>10.0</state_rate>
  <screen_resolution><width_px>2880</width_px><height_px>1800</height_px></screen_resolution>
  <window><width_px>1440</width_px><height_px>900</height_px><screen>0</screen><fullscreen>true</fullscreen>
          <origin>window_center</origin><x_axis>right</x_axis><y_axis>up</y_axis></window>
  <layout><left_px>-402.5</left_px><top_px>402.5</top_px><pitch_px>67</pitch_px>
          <line_width_px>1</line_width_px><cell_size_px>66</cell_size_px></layout>
  <paradigm><required_button>1</required_button><grid_index_base>1</grid_index_base></paradigm>
</desc>
```

- `<devices>` 只列所选设备的 `CONDITION` 参数（设备种类本身已在 `condition/input`、`condition/reward`）；没有这类参数的设备（如鼠标）不出现，全都没有时整个节点省略。
- `<screen_resolution>` 记录建流时所选显示器的像素宽高（`width_px` 和 `height_px`），在全屏和窗口模式下都适用。无法查询显示器时省略此节点。
- `<window>` 来自建流前实测的 `win.size`。`state.cursor` 的像素坐标以窗口中心为原点，X 向右、Y 向上。回放到左上角原点的画布时，用 `x = window.width_px / 2 + x_px`、`y = window.height_px / 2 - y_px`。
- Web Grid 的 `<layout>` 保存实际网格几何。先从样本的行列号减去流头的 `grid_index_base`，得到从 0 开始的 `r` 和 `c`。目标中心为 `left_px + line_width_px + c * pitch_px + cell_size_px / 2` 和 `top_px - line_width_px - r * pitch_px - cell_size_px / 2`。状态流的 `iti` 阶段保留上一目标的信息，回放时该目标应隐藏。
- Center-Out 的 `<layout>` 保存 `ring_radius_px`、`target_radius_px` 和 `start_radius_px`。当前目标中心可直接读取 `state.target.x_px` 和 `state.target.y_px`。
- `session`、`condition`、`screen_resolution`、`window`、`layout`、`paradigm` 各是一层“名字 → 标量”。`devices` 下每个设备族一层。
- 值只能是字符串、数字、布尔或空：布尔值写作 `true`/`false`，空值写作空文本。
- 启用 LSL 发布时，启动请求先检查由配置生成的 metadata。配置或 `stream_extras` 不合规时拒绝启动，错误会指出字段。运行时的窗口和布局在步骤 ② 测量并写入流描述。如果进入范式时窗口尺寸已有变化，本次运行会停止，重新启动即可重新测量。
- `<paradigm>` 是范式自己补充的派生信息（范式实现可选方法 `stream_extras(config)`，返回一层“名字 → 标量”；名字须以字母或 `_` 开头，只含字母、数字、`_`、`.`、`-`）。Web Grid 的 `state.target.row` 和 `state.target.col` 从 1 开始计数，与标签和 `events.csv` 一致。读取旧 XDF 时，按其流头的 `grid_index_base` 解释行列号。

#### 从 `bcimi.state/2` 升级

| `/2` 字段 | Web Grid `/3` | Center-Out `/3` |
| --- | --- | --- |
| `schema` | `bcimi.state/3` | `bcimi.state/3` |
| `status` | `status`，末帧使用运行结果 | 同左 |
| `session_id` | `session_id` | `session_id` |
| `phase` | `state.phase` | `state.phase`，含 `wait_center` |
| `block` | `progress.block` | `progress.block` |
| `trial` | `progress.trials_done` | `progress.trials_done` |
| `target` | `state.target`，含 `index/row/col/label/button/onset_s/position` | `state.target`，含 `index/target_index/label/angle_deg/x_px/y_px/active/position` |
| `cursor` | `state.cursor` | `state.cursor` |
| `dwell_progress` | `state.dwell_progress` | `state.dwell_progress` |
| `elapsed_s` | `progress.block_elapsed` | `progress.block_elapsed` |
| `fps` | `state.fps` | `state.fps` |
| `hits` | `metrics.hits` | `metrics.hits` |
| `timeouts` | `metrics.timeouts` | `metrics.timeouts` |
| `misclicks` | `metrics.misclicks` | `metrics.misclicks` |
| `last_trial` | 含 `offset_s`、`end_position` | 含 `offset_s`、`end_position`、`angle_deg` 和 `path_efficiency` |
| `error` | `error` | `error` |
| `final` | `final` | `final` |
| 新字段 | `run_id`、`state.cursor`、`metrics.block_bps` | `run_id`、`state.cursor`、`metrics.mean_rt_s`、`metrics.mean_path_efficiency` |

历史行通过 `run_id` 下载对应的 `session-config.toml`。文件可以继续导入或用于锁定重跑。

Center-Out 定时状态流客户端示例（Python / pylsl）

```python
import json

import pylsl
from pylsl.util import LostError

streams = pylsl.resolve_byprop("name", "BcimiState", timeout=10)  # 步骤 ②“开启 LSL”之后
inlet = pylsl.StreamInlet(streams[0], recover=False)
inlet.open_stream()  # 流结束时抛 LostError
info = inlet.info()  # 读取 XML 节点期间保留拥有该文档的 StreamInfo
desc = info.desc()
session, condition = desc.child("session"), desc.child("condition")
print(session.child_value("subject"), condition.child_value("selection"))
while True:
    try:
        sample, ts = inlet.pull_sample(timeout=5)
    except LostError:  # 流已结束（这次运行结束）
        break
    if sample is None:      # 5 s 内没有数据（状态流至少每 2 s 推送一次）：连接出了问题
        break
    document = json.loads(sample[0])
    state, progress = document["state"], document["progress"]
    print(ts, document["run_id"], document["status"], state.get("phase"),
          progress.get("block"), progress.get("trials_done"), state.get("target"))
    if document["final"]:      # 最后一条；不保证送达（见上文“已知限制”），所以不能只靠它判断结束
        break
```

MATLAB（`lsl_loadlib`）、Unity、C#、C++ 等任何 LSL 客户端都能同样读取，只是把字符串解析成 JSON。

Center-Out 配置文件中对应 `lsl_state` / `lsl_state_stream` / `lsl_state_rate`。

状态流按固定频率采样，不适合做逐事件的 EEG 对齐。Web Grid 的 `trial_start` 和 Center-Out 的 `target_onset` 在 `win.flip()` 返回之后记录。反应时也从该次翻帧的时间戳计算。

## 奖励系统（三层）

奖励拆成三个互相独立的角色：

| 层 | 字段 / 模块 | 决定什么 |
| --- | --- | --- |
| **发放策略** | `reward_policy`、`reward_ratio` / [reward/policy.py](<src/bci_mi_paradigm/reward/policy.py>) | **何时发**：`per_hit` / `ratio` / `none` |
| **奖励强度** | `reward_magnitude` | **发多少**：物理量；单位和范围由所选设备声明（内置设备为 `pulse_ms`） |
| **奖励设备** | `reward` / [reward/sink.py](<src/bci_mi_paradigm/reward/sink.py>) | **怎么发**：设备类型；内置 `serial` / `test` / `off` |

`reward/policy.py` 只返回 `RewardDecision(reason, magnitude?)`，不碰硬件；`reward/sink.py` 只负责单位/范围校验、编码和发送；`reward/system.py` 的 `RewardSystem` 把两者组合起来，并统一计数和记录。

不同设备通过 `RewardBackend` 的统一接口接入：

- 设备只暴露 `device_id`、`RewardCapabilities(unit/min/max/ack)`、`validate/encode/deliver/poll/close`；
- 设备差异分成两部分：`transport` 是 backend 私有对象（可为 bytes/句柄），`RewardAudit` 是 JSON-safe 记录（`payload/wire/description/schema`）；通用层只接触 audit；
- 设备在 `reward/sink.py` 的 registry 注册，配置里的 `reward` 选择设备类型；
- 当前最多连接一台设备，每个 session 独占一个 backend。

```python
from bci_mi_paradigm.reward.policy import build_reward_policy
from bci_mi_paradigm.reward.sink import build_reward_backend
from bci_mi_paradigm.reward.system import RewardSystem
```

三个角色可以任意组合，例如“每 3 次命中给一次、80 ms、先不接硬件”：

```powershell
uv run webgrid --reward test --reward-policy ratio --reward-ratio 3 --reward-magnitude 80
```

| 发放策略 | 行为 |
| --- | --- |
| `per_hit` | 每次 trial **命中**（点中目标且按键正确，或 dwell 达标）立即发一次 |
| `ratio` | 命中累计到第 N 次才发（`--reward-ratio N`）；误点/超时不计数、不发 |
| `none` | 从不发（纯行为实验） |

误点、超时、block/会话结束都**不**发奖励；奖励时间戳就是该 trial 结束（点击或停留达成）的时刻，写在 `rewards.csv` 的 `monotonic_s` 里。

**奖励强度**：

- 单位与范围由设备的 `RewardCapabilities` 声明（串口定时 TTL 为 1–65535 ms），没有单独的单位字段。
- 没有任何地方设置强度时，取所选设备的默认强度（来源记为 `device_default`）；显式设置的强度一律保留，并在启动前按所选设备的范围检查，超出就报错并给出范围。
- 不发放奖励的设备（`off`）只要求强度是有限数，所以 `reward_magnitude = 50` 配合 `--reward off` 可以正常启动。
- `pin` 是 Arduino 的定时 TTL 输出引脚，默认 13；它属于设备参数，不是实验强度。

| 交付后端 | 说明 |
| --- | --- |
| `serial`（默认） | 串口定时 TTL 设备：每次奖励发 4 字节二进制包 |
| `test` | 每次触发时输出一条英文模拟奖励日志，实验数据标记为 `simulated` |
| `off` | 丢弃奖励，同时不写 `rewards.csv`（不虚报奖励） |

新增设备时实现 `RewardBackend` 并注册；设备私有参数用 `Param` 声明，每个参数都要写明类型、默认值和重跑类别（`HOST` = 接线/端口，可在重跑时覆盖；`CONDITION` = 实验条件，重跑时锁定）：

```python
from bci_mi_paradigm.app.cli import main
from bci_mi_paradigm.core.params import CONDITION, HOST, Form, Param
from bci_mi_paradigm.reward.sink import RewardCapabilities, register_backend
from my_pellet_driver import build_pellet_backend

register_backend(
    "pellet",
    RewardCapabilities(
        "pellet", "pellet", 1, 10,
        label="颗粒机",
        params=(
            Param("port", "serial_port", "COM3", HOST, form=Form("颗粒机串口")),
            Param("timeout_ms", "int", 1000, CONDITION, min=100, form=Form("ACK 超时")),
        ),
    ),
    build_pellet_backend,  # factory(config, params, directory)
)

if __name__ == "__main__":
    raise SystemExit(main(paradigm="web_grid"))
```

将上述代码保存为 `pellet_launcher.py`，并在 `my_pellet_driver.py` 中实现工厂。启动器在同一进程内先注册扩展，CLI 参数（`--reward-pellet-port`、`--reward-pellet-timeout-ms`）、面板的设备对话框、配置文件分节和会话快照都会自动包含它。

实验参数放在 `experiment.toml`，传给 `--config`：

```toml
reward = "pellet"
reward_magnitude = 2
```

设备参数放在 `pellet_device.toml`，传给 `--device-config`：

```toml
[reward_devices.pellet]
port = "COM5"
timeout_ms = 1500
```

```powershell
uv run python pellet_launcher.py --config experiment.toml --device-config pellet_device.toml
```

设备可以在 `RewardCapabilities(..., validate_config=validate_pellet_config)` 中提供同步校验回调。解析器先逐项转换并检查参数（类型、范围），再检查奖励强度，最后把只读的 `ResolvedRewardConfig`（`kind`、`unit`、`magnitude`、`device_settings`）交给回调；通过时返回 `None`，拒绝时抛出 `ValueError`。回调只检查数据，应保持无副作用。

```python
from bci_mi_paradigm.core.reward_config import ResolvedRewardConfig


def validate_pellet_config(config: ResolvedRewardConfig) -> None:
    if config.magnitude > 5 and config.device_settings["timeout_ms"] < 500:
        raise ValueError("大剂量需要 timeout_ms ≥ 500")
```

默认串口参数：`COM3`、115200 波特、定时 TTL 引脚 13；串口打不开时**直接拒绝启动并报错**，不会静默降级为 `test`。

主线程把奖励放入有界队列（`queued`），写线程独占串口，负责打开、写入和关闭。发送缓冲区确认排空后记为 `dispatched`，写失败记为 `error`，队列满时记为 `dropped`。正常结束时最多等待 2 秒排空队列，中止时立即将尚未开始写入的奖励记为 `dropped`。到达关闭时限后，仍在写入或等待排空的奖励记为 `error`，原因标为 `delivery unknown`。如果写线程仍占用串口，同一端口上的新会话需等它释放。`RewardSystem` 收集结果写入 `reward_delivery.csv` 和 `summary.json`。`reward_count/reward_total` 统计已接受的奖励，`reward_dispatched` 统计串口下发次数。没有设备 ACK，`dispatched` 表示主机侧发送完成。

```powershell
# 接到真实 Arduino
uv run webgrid --reward serial --reward-serial-port COM3 --reward-serial-baud 115200 `
  --reward-magnitude 50

# 通过模拟奖励核对策略何时触发
uv run webgrid --reward test --reward-magnitude 50
```

### 设备参数按模块放在 TOML 里（推荐）

实验设计放 `--config`，设备参数按模块放在各自的 `--device-config` 文件里。仓库内置三个模块示例：

```text
configs/velocity_input.example.toml   # demo / 摇杆 / LSL 控制流
configs/reward.example.toml           # 奖励硬件
configs/lsl_outputs.example.toml      # Web Grid 逐帧行为流
```

复制成不带 `.example` 的本地文件（已 gitignore），然后显式传给 `--device-config`（可重复）：

```powershell
copy configs\velocity_input.example.toml configs\velocity_input.toml
copy configs\reward.example.toml configs\reward.toml
copy configs\lsl_outputs.example.toml configs\lsl_outputs.toml

uv run webgrid `
  --config configs/default.toml `
  --device-config configs/velocity_input.toml `
  --device-config configs/reward.toml `
  --device-config configs/lsl_outputs.toml
```

从旧版本复制来的本地设备文件如果还有 `lsl`、`lsl_stream` 两行，启动会报错，删掉即可（见“从旧版本升级”）。

设备文件里，与设备选择无关的键（LSL 状态流）是平铺的；每个输入设备、奖励设备各占一个表：

```toml
lsl_state = false

[input_devices.joystick]
port = "COM4"

[reward_devices.serial]
port = "COM3"
baud = 115200
pin = 13
```

规则：

- 实验文件（`--config`）只允许实验与启动键；设备文件（`--device-config`）只允许设备键和设备表。写错位置会直接报错，并指出字段和文件。
- 每个值都按声明检查类型和范围：`fullscreen = "no"`、`blocks = 3.7`、`seed = "abc"` 都会被拒绝。
- 不同设备文件不能设置同一个键或同一个设备参数；重叠会在启动时直接报错，不存在“后一个覆盖前一个”。
- 没被选中的设备的表也会保留（例如 `reward = "test"` 时预置好串口），并照常检查类型和范围；选中该设备时才检查必填项。
- 没有隐式加载：配置文件只在显式传入时读取。
- 启动日志会列出每个配置文件；会话快照记录每个值来自哪个文件（含文件的 sha256）。

优先级：**默认值 → `--config` → `--device-config`（互斥，无顺序）→ 命令行参数 → WebUI**。临时换端口不用改文件：`uv run webgrid --reward-serial-port COM9`。设备参数的命令行参数写入该参数所属设备的表，不管当前是否选中这个设备。

### 在网页里配置与选择奖励方式

网页里的奖励分成两组：

**奖励设备**（外接设备）

- 交付后端：`serial`（运行时打开串口）/ `test`（只写文件，不发硬件）/ `off`（不发）
- 一行状态 + 两个按钮 `[设备配置…] [测试一次]`，状态**随后端变化**：

| 交付后端 | 状态行 | 设备配置 |
| --- | --- | --- |
| `serial` | `运行时打开 COM3 @ 115200 baud（实验结束关闭）` | 串口、波特率、定时 TTL 引脚 |
| `test` | `test 模式：记录模拟奖励` | 无 |
| `off` | `奖励已关闭，不发送` | 无（“测试一次”也禁用） |

- 选择 serial 后点“设备配置…”：对话框由设备注册时声明的参数生成（串口、波特率、引脚），输入设备的“配置…”对话框用的是同一个组件。
- 以 `test` 或 `off` 启动时，已配置的串口参数保留在草稿里；之后在面板上选择 `serial`，会使用这些值。
- 串口是**每个 session 独占**的：实验启动时打开，实验结束关闭；面板不保留长期连接。面板上的修改只进入草稿和本次会话的快照，不会写回 TOML；需要长期保存时用“导出”。
- 部分 Arduino 在串口打开时会因 DTR 复位；如果奖励设备需要预热/初始化，请在硬件侧确认或在启动流程中留出稳定时间。
- 切到 `test` / `off` 时不会打开串口，也不会检查串口必填项。

**奖励策略与强度**（每场实验）

- 发放策略：`per_hit` / `ratio` / `none`
- 每 N 次命中（ratio），N 为 1–100 的整数。
- 奖励强度 `reward_magnitude` 的范围、步长和单位由当前设备决定；切换设备时表单把强度设为新设备的默认值。

“测试一次”在实验会话外执行。选择 `test` 时，面板显示「已模拟发放奖励」。选择 `serial` 时，面板显示串口指令和状态，例如 `已下发：35 6E 32 00（serial）`。`queued` 表示已入队、尚未写出。串口打开失败时会显示错误。

服务端接口（也可给其他程序调用）：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/api/devices/validate` | 校验设备对话框（输入设备和奖励设备共用），返回各设备族所选设备的有效参数 |
| POST | `/api/reward/test` | 在草稿基础上应用请求中的修改，临时打开、发一次、关闭 |
| GET | `/api/state` | 含 `reward_device`：当前运行（空闲时为草稿）所选奖励设备及其参数、配置错误、检测到的串口 |

**串口协议**（内置固定，不可配置）：

```text
第 1 字节  0x35         命令 0x35 = timed_ttl
第 2 字节  0x6E         引脚编码 = 97 + pin（pin 13 → 110 = 0x6E）
第 3 字节  D0           脉冲时长低字节
第 4 字节  D1           脉冲时长高字节（little-endian uint16，毫秒）
```

例如 `reward_magnitude = 50 ms`、pin 13：

```text
35 6E 32 00
```

时长由 `reward_magnitude`（单位 `pulse_ms`）四舍五入而来，范围 1–65535 ms。编码实现在 [reward/sink.py](<src/bci_mi_paradigm/reward/sink.py>) 的 `encode_timed_ttl()`。

Arduino 侧最小示例：

```cpp
void setup() {
  Serial.begin(115200);
  pinMode(13, OUTPUT);
}

void loop() {
  if (Serial.available() < 4) return;
  byte command = Serial.read();
  byte pinByte = Serial.read();
  byte lo = Serial.read();
  byte hi = Serial.read();
  if (command != 0x35) return;
  int pin = pinByte - 97;
  unsigned int ms = (unsigned int)lo | ((unsigned int)hi << 8);
  digitalWrite(pin, HIGH);
  delay(ms);
  digitalWrite(pin, LOW);
}
```

说明：

- 奖励在 trial 命中时由**发放策略**决定是否触发，再由**交付后端**编码送出；关闭奖励用 `reward_policy = "none"` 或 `reward = "off"`。
- 串口写入在**独立线程**里完成，渲染循环不会因为 UART 阻塞而掉帧。
- 每次奖励尝试都会写 `rewards.csv` 和 `events.csv`（事件名 `reward`），包含 `reward_id/device_id/magnitude/unit/payload/wire/description/payload_schema/status/error`。异步的 `dispatched/error/dropped` 结果写入 `reward_delivery.csv`，包含 `device_id`、`latency_ms`（入队到写完成）和写出时的 `utc`，用 `reward_id` 关联。`test` 的记录状态为 `simulated`，`wire` 留空，汇总单独统计 `simulated` 次数。
- 串口没有设备 ACK：`dispatched` 只表示“已写入串口”，不保证 Arduino 执行；不要把它当成“奖励已送达”。
- 网页控制台分“奖励设备”（交付后端 + 由设备参数声明生成的设备配置）与“奖励策略”（策略、N、强度）两组，实时面板显示**奖励请求 / 已下发 / 累计请求（带单位）/ 奖励错误 / 奖励丢弃 / 当前通道与策略**。
- 新增发放策略只需实现 `on_trial()` 并返回 `RewardDecision`；新增交付后端只需实现 `RewardBackend` 的 `validate/encode/deliver/close` 并注册工厂。

## 数据文件

```text
data/
└── sub-01/
    └── ses-20261107-140000/
        ├── session-config.toml # 复现用的启动快照：会话元数据 + 除面板启动参数外的全部参数值
        ├── result/          # 会话收尾时一次发布整个目录
        │   ├── events.csv   # 事件日志，含结束事件
        │   └── summary.json # 汇总指标，引用会话根目录的 session-config.toml
        ├── trials.csv       # 每个目标一行（命中或超时）
        ├── rewards.csv      # 每次奖励尝试一行（device/payload/wire/status...）
        ├── reward_delivery.csv # 异步结果：device/status/error/latency_ms/utc
        ├── code_version.json # 分支、完整 commit、dirty 状态、变更列表
        ├── code.diff        # 仅 dirty 时：相对 HEAD 的已跟踪文件差异
        └── session.log      # loguru 运行日志（DEBUG 级）
```

**读取实验结果**时，请从会话目录下的 `result/` 读取 `events.csv` 和 `summary.json`。分析脚本原来从会话根目录读取这两个文件的，需要更新路径。`trials.csv`、奖励记录和启动快照的位置保持不变。

实验运行期间，程序将事件逐条写入 `events.inprogress.csv`。收尾时，程序将事件日志和摘要写入同一临时目录，关闭两个文件后将目录重命名为 `result/`。此时磁盘需要容纳一份额外的事件日志和摘要。正常结束、中止和失败都可以产生结果目录，请以摘要的 `results.status` 判断实验状态。

Web Grid 在每次试次结束时写入 `trials.csv` 和事件日志。启用行为流时，实验结束后先结算奖励，再将最终试次统计、奖励统计和实验状态随 `session_end` 发送。程序最多等待 3 秒让发送线程退出，然后发布 `result/events.csv` 和 `result/summary.json`。本地结束事件与 LSL 使用同一个 `time_s`。Center-Out 正常结束对应 `run_end`，失败对应 `run_failed`，中止或键盘中断对应 `abort`。如果实验在启动阶段就结束，事件日志会保留对应的启动记录。

如果首次发布失败，程序会从原始事件日志重试一次。Web Grid 已开通行为流并确定实验状态时，重试保留该状态，在 `results.publication_error` 中记录本地写入异常，不重发 `session_end`。其他情况下重试会生成失败结果。若仍无法发布，程序会报告失败并保留运行日志和已写入的试次。缺少 `result/` 表示没有完整发布的结果。请勿将 `.result-*` 临时目录或残留的 `events.inprogress.csv` 作为最终结果。此机制依赖文件系统支持同一父目录内的原子重命名。

- CSV 为 UTF-8 with BOM，方便 Excel 直接打开中文。JSON 为 UTF-8。
- `session-config.toml` 的 `[session]` 表带 `paradigm`（如 `web_grid`），换范式后数据仍可区分来源；分析脚本用 `bci_mi_paradigm.core.config_io.load_session_config(path)` 读取；`trials.csv` 的列由范式提供（web-grid 列为下一条），共享列只有 `subject/session_id/block`。
- `events.csv` 记录 PsychoPy 时钟和写入时的 `utc`。Web Grid 用 `time_s` 和 `trial` 替代 `monotonic_s` 和 `target_index`。Center-Out 保留原有列名。
- Web Grid 进入范式时记录 `session_start`，结束时记录 `session_end`，通过 `status` 区分 `finished`、`aborted`、`stopped` 和 `failed`。进入前取消时保留启动审计事件和 `session_end`，不补写 `session_start`。每个开始的区块记录 `block_start` 和 `block_end`，末行的 `status` 表示该区块完成或中止。
- Web Grid 按 `session_id`、`block`、`trial` 配对 `trial_start` 和 `trial_end`。前者取目标首次翻帧时间，后者取命中或超时的实际时刻。试次结果见 `outcome`（`hit` 或 `timeout`）、`reason`、`rt`、`misclicks` 和 `end_position`（像素坐标 JSON 数组，未知时留空）。`detail` 保留其他事件信息。中止时未完成的试次只有开始事件，离线分析时跳过。
- `trials.csv` 字段包括：目标格 `target_row/target_col`、要求按键 `required_button`、`onset_s/offset_s/rt_s`、`outcome`、`misclicks`、`path_px/straight_px/path_efficiency` 等。
- `path_efficiency = 直线距离 / 实际轨迹长度`，没有移动时为空白。
- 开启「光标限制在 Grid 内」后，光标在网格外沿被截断，`path_px` 只累计网格内的可见移动。
- 多 block：`events.csv` 与 `trials.csv` 都有 `block` 列，`trial_index` 在每个 block 内从 1 开始；`summary.json` 的 `results.blocks` 为每个 block 的结果，顶层为全部 block 合计（web-grid 的 NTPM/BPS 按 block 内时长计算，不含休息；center-out 不计算 BPS）。
- 流程：开始页 → 倒计时 → block 1 → 空白休息 → 倒计时 → block 2 → …；各 block 目标序列不同但由 `seed` 决定、可复现。
- 一个 block 内：目标 → 选中/超时 → trial 间休息（`--iti`，空网格）→ 下一个目标；没有额外停留，最后一个 trial 之后不再休息，直接结束 block。`events.csv` 记录 `iti_start`；反应时从目标真正出现（flip）开始计时，不含休息时间。
- `summary.json` 的 `results.status` 表示正常结束（`finished`）、按 Esc 或面板中止（`aborted`）、运行失败（`failed`）或键盘中断（`stopped`）。失败原因见 `results.error`。各 block 仍保留 `aborted`。
- 内置范式在收尾时核对 `results.recording.trials_written` 与 `results.attempts`。`trials_complete` 只表示已写入的试次数与已判定的试次数相符，中止的实验也可能为 `true`。
- 同一秒内重复启动（或会话标签重复）会自动加 `-2`、`-3` 后缀，会话 ID 同步加后缀，与目录名一致，不覆盖已有数据。
- `events.csv` 还记录启动过程：`window_opened`（实际窗口尺寸与屏幕）、`startup_failed`（打不开的组件：`window` / `input` / `reward`，以及步骤 ② 的状态流 `lsl_state` 和光标流 `lsl_cursor`）。

## 参数保存、导入导出与重跑

每个会话启动时，先在会话目录中写出 `session-config.toml`，再打开窗口和设备，所以设备打不开时快照也已经保存。它只用于复现：`[session]` 是元数据，`[config]` 是除面板启动参数（`dashboard`、`dashboard_host`、`dashboard_port`、`dashboard_open`）以外的全部参数值；参数来自哪个文件或哪一处修改只在运行时用于面板的来源标签，不写入快照。面板启动参数只决定操作员怎样控制面板，与实验无关，所以每次启动（包括重跑）都由当次命令决定：用 `0.0.0.0` 采集的会话，重跑时默认仍只监听本机，需要局域网访问时再显式加 `--dashboard-host 0.0.0.0`。

```toml
[session]
schema_version = 1
kind = "session"
id = "20261201-140000"
paradigm = "web_grid"

[session.code]
commit = "86e43014…"
dirty = false

[config]               # 全部生效值（不含 dashboard*）；结构等于“实验文件 + 设备文件”
rows = 12
reward = "serial"

[config.reward_devices.serial]
port = "COM9"
```

```powershell
# 按快照重跑：原实验与设备文件移走也能还原同样的参数
uv run webgrid replay data/sub-01/ses-20261201-140000/session-config.toml

# 换机器 / 换被试：只能覆盖主机与归档类参数（串口、屏幕、LSL 流名、被试、会话标签、输出目录）；面板参数照常由命令行决定
uv run webgrid replay <快照> --reward-serial-port COM5 --subject sub-02

# 要求当前代码与原会话的 commit 一致且工作区干净
uv run webgrid replay <快照> --require-same-code

# 导出：当前参数（或某个快照）写成 experiment.toml + devices.toml + session-config.toml
uv run webgrid export --config configs/default.toml --to exported/
uv run webgrid export --from <快照> --to exported/
```

- 重跑时会改变被试所经历任务的参数（网格、试次、种子、输入方式、奖励强度……）被锁定，传入这类参数会直接报错；`--config` / `--device-config` 也不能和 `replay` 一起用。
- 重跑默认生成新的会话 ID（不复用原会话的标签），新快照的 `[session.replay_of]` 记录原会话 ID、原快照路径与哈希、原会话的代码版本。
- 快照必须由当前版本写出：`schema_version` 不同、缺少字段或多出字段都会报错。旧版本的快照怎么重跑，见“从旧版本升级”。
- 重跑时如果开启面板，面板处于锁定状态：显示快照参数，只能启动和中止。
- 在面板上“导入”会话快照则是把它当作可编辑的模板，来源记为 `import`。

## 代码版本与可复现性

## 常用参数

`bcimi` 是框架级入口（`--paradigm` 选择范式），`webgrid` 是 web-grid 的专用命令，等价于
`bcimi run --paradigm web_grid`；下面用 `webgrid` 演示，换成别的范式时把命令换成对应的范式命令即可。

子命令：`run`（默认，可省略）、`replay`、`export`、`preview`。每个配置字段都有一个按字段名生成的参数（`window_width` → `--window-width`；布尔字段为 `--x` / `--no-x`），每个设备参数为 `--<族>-<设备>-<参数>`（如 `--input-joystick-port`、`--reward-serial-baud`）。完整列表见 `uv run webgrid run --help`。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--config` | 空 | 实验 + 启动配置（TOML） |
| `--device-config` | 空 | 设备模块 TOML（可重复；只允许设备键和设备表） |
| `--paradigm` | `web_grid` | 要运行的范式（`bcimi` 用；`webgrid` 固定为 `web_grid`） |
| `--subject` | `sub-01` | 被试标签，进入目录名 |
| `--session` | 时间戳 | 会话标签 |
| `--output-dir` | `data` | 数据根目录 |
| `--seed` | `20261107` | 目标序列随机种子 |
| `--require-clean-git` / `--no-require-clean-git` | 关 | 严格可复现：工作区不干净或 commit 未知时拒绝启动 |
| `--rows`, `--cols` | 12, 12 | 网格尺寸（2–40，需足够分辨率） |
| `--blocks` | 1 | block 数 |
| `--trials` | 40 | 每个 block 的 trial（目标）数 |
| `--block-rest` | 10 | block 之间的空白休息（秒） |
| `--run-now` | 关 | 用命令行参数立即开始（不等待页面上点启动） |
| `--no-dashboard` / `--dashboard` | 开 | 是否启动 Web 控制台 |
| `--dashboard-port` | 8765 | 控制台端口（0 = 随机空闲端口） |
| `--dashboard-host` | `127.0.0.1` | 绑定地址；`0.0.0.0` 允许局域网访问 |
| `--no-dashboard-open` / `--dashboard-open` | 自动打开 | 是否自动打开浏览器 |
| `--selection` | `click` | `click` 或 `dwell` |
| `--clamp-cursor-to-grid` / `--no-clamp-cursor-to-grid` | 关 | 光标限制在网格外沿内，不进入四周空白区 |
| `--dwell-time` | 1.0 | 停留选择时长（秒） |
| `--trial-timeout` | 15 | 单目标超时；0 关闭 |
| `--iti` | 0 | trial 间休息（秒）：只显示空网格和光标、不显示目标；0 为无 |
| `--countdown-seconds` | 2.0 | 倒计时总时长 |
| `--input` | `mouse` | `mouse` / `demo` / `joystick` / `lsl` |
| `--input-demo-speed` | 2.2 | autopilot 速度 |
| `--input-joystick-port` | 空 | 摇杆串口（`input=joystick` 时必填） |
| `--input-joystick-baud` | 9600 | 摇杆波特率 |
| `--input-joystick-address` | 0 | 0 = 通用帧；1–64 = 总线地址 |
| `--input-joystick-feedback-duration` | 2.0 | 满偏时中心到边缘的时间（秒） |
| `--input-joystick-invert-x` / `--no-input-joystick-invert-x` | 关 | X 轴反向 |
| `--input-joystick-invert-y` / `--no-input-joystick-invert-y` | 关 | Y 轴反向 |
| `--input-joystick-stale-after` | 0.4 | 无帧超时（秒） |
| `--input-lsl-stream` | `BcimiVelocity` | LSL 控制流名称 |
| `--input-lsl-type` | `Control` | 必须匹配的流类型 |
| `--input-lsl-feedback-duration` | 2.0 | 满控制量时中心到边缘的时间（秒） |
| `--input-lsl-timeout` | 5 | LSL 名称+类型匹配的总超时（秒） |
| `--input-lsl-stale-after` | 1.0 | 有效控制样本超时（秒），超时中止实验 |
| `--fullscreen` | 开 | 全屏（默认） |
| `--no-fullscreen` | 关 | 强制窗口模式（调试） |
| `--window-width/height` | 1280/800 | 窗口尺寸（`--no-fullscreen` 时生效） |
| `--screen` | 0 | 显示器索引 |
| `--no-hide-cursor` / `--hide-cursor` | 关 / 开 | 显示或隐藏操作系统光标 |
| `--language` | `zh` | `zh` / `en` |
| `--font` | 主题字体 | 覆盖当前主题的字体 |
| `--theme` | `dark` | 视觉主题：`dark` / `classic` |
| `--lsl-state` / `--no-lsl-state` | 关 | 启用或关闭范式的行为数据发布 |
| `--lsl-state-stream` | Web Grid 为 `BcimiFrame`，Center-Out 为 `BcimiState` | 主流名称 |
| `--lsl-state-rate` | 10 | 仅限 Center-Out。状态流频率（Hz，0.5–100） |
| `--reward` | `serial` | 奖励设备：内置 `serial` / `test` / `off`，可注册新设备 |
| `--reward-policy` | `per_hit` | 发放策略：`per_hit` / `ratio` / `none` |
| `--reward-ratio` | 2 | `ratio` 策略的 N（每 N 次命中给一次） |
| `--reward-magnitude` | 由奖励设备决定（串口为 50） | 物理奖励强度；单位与范围由设备决定 |
| `--reward-serial-port` | `COM3` | Arduino 串口 |
| `--reward-serial-baud` | 115200 | 串口波特率 |
| `--reward-serial-pin` | 13 | 定时 TTL 输出引脚（0–158） |
| `--debug` | 关 | 调试：DEBUG 日志、完整堆栈 |
| `--log-file` | 空 | 额外写一份滚动日志文件（每个会话目录总会有 `session.log`） |
| `--auto-exit` / `--no-auto-exit` | 关 | 空白结束屏 2.5 s 后是否自动关闭 |

配置文件示例见 [`configs/default.toml`](configs/default.toml)，命令行参数会覆盖文件中的同名字段。例如：

```powershell
uv run webgrid --config configs/default.toml --input joystick --input-joystick-port COM4
```

## 测试与开发

```powershell
uv run pytest
uv run webgrid preview docs/preview.png   # 视觉检查（渲染一帧，不记录数据）
```

项目结构（共享层不依赖任何具体范式；范式实现放在 `paradigms/` 下）：

```text
src/bci_mi_paradigm/
├── __init__.py          # 版本号；在任何子模块加载 pylsl 之前设置 LSLAPICFG
├── __main__.py          # python -m bci_mi_paradigm
├── lsl_api.cfg          # 随包分发的 liblsl 日志配置（只输出错误；环境里已有 LSLAPICFG 时不覆盖）
├── app/                 # 应用编排 / 组合根
│   ├── cli.py           # 入口：bcimi / webgrid / centerout，子命令 run/replay/export/preview
│   ├── cli_args.py      # 由参数声明生成命令行，并把参数转换为解析器的输入层
│   ├── families.py      # 组合输入源注册表与奖励设备目录 → DeviceFamilies
│   ├── session.py       # 会话启动：拒绝/分配目录/写快照/运行，CLI 与面板共用
│   ├── provenance.py    # 代码版本（commit、dirty、diff）
│   └── log.py           # loguru 配置、PsychoPy 日志桥接
├── core/                # 与范式无关的纯 Python 契约
│   ├── params.py        # Param 声明：类型、默认值、作用域、重跑类别、范围、表单信息
│   ├── config.py        # BaseConfig：每个通用参数声明一次 + 跨字段规则
│   ├── devices.py       # 设备族（输入 / 奖励）：选择字段 + 按设备分节的私有参数
│   ├── config_resolve.py # 唯一的解析器：分层合并、设备展开、验证、来源追踪（供面板显示）
│   ├── config_io.py     # TOML 读写、会话快照、导出拆分
│   ├── reward_config.py # 奖励设备能力与参数声明
│   ├── settings.py      # 主题与奖励硬件常量
│   ├── protocols.py     # Board / TrialOutcome / CursorTarget 协议
│   ├── paradigm.py      # Paradigm 契约（配置类、表单布局、运行器）
│   ├── i18n.py          # 通用中英文 UI 文案
│   └── monitor.py       # 监控协议 + 空实现（核心不依赖网页层）
├── paradigms/           # 范式插件（每个范式一个子包）
│   ├── __init__.py      # 注册表：--paradigm web_grid / center_out
│   ├── web_grid/        # 第一个范式：web-grid 离散目标选择
│       ├── config.py    # WebGridConfig：网格几何、试次数、选择方式
│       ├── settings.py  # 表单布局与 trials.csv 列
│       ├── paradigm.py  # 范式描述符（面板进度、运行入口）
│       ├── geometry.py  # 网格布局、像素/归一化坐标、目标洗牌袋
│       ├── session.py   # 试次状态机（纯 Python）
│       ├── scoring.py   # BPS/NTPM 统计、跨 block 合并
│       ├── renderer.py  # 逐帧绘制 + 误点/光标提示
│       ├── stimuli.py   # 所有视觉刺激对象（一次性构建）
│       ├── reporting.py # 范式输出：trials.csv 行、面板状态
│       ├── runner.py    # 会话编排：窗口、block 流程、主循环
│       ├── i18n.py      # 范式文案（标题、指导语、计分）
│       └── webui/       # 本范式自己的控制台前端（static/ 为构建产物）
│   └── center_out/      # 第二个范式：中心—外周到达
│       ├── config.py    # CenterOutConfig：目标数、环半径、停留/点击
│       ├── geometry.py  # 目标环、起始区、命中检测与目标洗牌袋
│       ├── session.py   # 试次状态机：回中 → 目标激活 → 到达
│       ├── scoring.py   # 命中率/RT/路径效率（不计算 BPS）
│       ├── reporting.py # trials.csv 行、面板状态
│       ├── runner.py    # 会话编排
│       └── webui/       # 本范式自己的控制台前端
├── presentation/        # 共享 PsychoPy 窗口与主题
│   ├── themes.py        # 颜色、光标/目标/布局样式
│   └── window.py        # PsychoPy 窗口创建
├── velocity_inputs/     # 输入策略 + 门面（只依赖 core 协议）
│   ├── router.py        # 选策略 + 积分 + 目标注入
│   └── ...              # base/registry/integrator/mouse/demo/joystick/hall_protocol/lsl
├── recording/           # 数据与事件输出（与范式解耦）
│   ├── coordinator.py   # 两个范式共用的试次发布、奖励记录和会话收尾
│   ├── recorder.py      # CSV/JSON 写入与启动事件，试次列由范式提供
│   ├── lsl_cursor.py    # 光标样本队列、发送线程与计数
│   ├── lsl_state.py     # 周期状态和最终快照
│   └── lsl.py           # LSL 状态流出口：建 StreamInfo、写 desc（validate_desc/create_desc）、显式关闭 outlet
├── reward/              # 奖励子系统：三个角色，互不越界
│   ├── policy.py        # 何时给：per_hit / ratio / none（返回 RewardDecision）
│   ├── sink.py          # 怎么送：serial / test / off（单位、编码、传输）
│   └── system.py        # 会话级门面：组合策略/后端，计数并写记录回调
└── panel/               # 共享 Web 控制台（API/SSE/运行队列，按当前范式生成表单）
    ├── __init__.py      # 对外导出
    ├── schema.py        # 由参数声明生成表单分组与设备对话框
    ├── state.py         # 服务端草稿、运行队列、实时快照、SessionView
    ├── server.py        # HTTP 路由、SSE、服务当前范式的前端（`/`、`/assets/*`）
    ├── lsl_state.py     # LSL 状态流发布线程：独占 outlet（创建、推送、最后一条样本、关闭）
    └── stream_meta.py   # 状态流 metadata（desc）的生成与启动前检查
```

前端：每个范式有自己的前端工程，页面不共享。`webui/web_grid/` 与 `webui/center_out/` 都用
Vue 3 + TypeScript + Vite + Naive UI 编写，构建产物分别写入对应范式的
`paradigms/<name>/webui/static/`；控制台按 `--paradigm` 选择要服务的 `webui` 包，在根路径
`/` 提供。开发/构建见 [webui/README.md](<webui/README.md>)。

依赖方向：`core` 不依赖 PsychoPy，也不依赖任何具体范式；`presentation`、`velocity_inputs` 只依赖 `core`；`recording` 依赖 `core`；`reward` 只依赖 `core`；`paradigms/*` 可以使用共享层，但不能依赖 `app`/`panel`，范式之间也互不依赖；`app` 是唯一同时依赖所有子系统的组合根；`panel` 依赖 `core`/`reward`/`recording` 与范式注册表，不依赖 `app`。`core` 不导入输入源注册表和奖励设备目录，二者由 `app` 组合成 `DeviceFamilies` 后注入。

## 从旧版本升级

### LSL 事件标记流已删除

LSL 事件标记流（`BcimiMarkers`）连同它的参数 `lsl`、`lsl_stream`（命令行 `--lsl`、`--lsl-stream`）一起删除了，没有做兼容处理。

- **实验文件、设备文件、导出的文件、在面板上导入的文件**：只要还写着 `lsl` 或 `lsl_stream`，启动或导入就会直接报错，例如：

  ```text
  configuration error: lsl: unknown configuration key (from configs\lsl_outputs.toml)
  ```

  删掉这两行即可，其余不用改。最常见的是从旧版 `configs/lsl_outputs.example.toml` 复制来的本地 `configs/lsl_outputs.toml`（已 gitignore，不会随代码更新）。
- **命令行**：`--lsl`、`--lsl-stream` 已不存在；`--lsl` 会被报为含糊的选项（`ambiguous option: --lsl could match --lsl-state, …`）。
- **旧会话的快照**（`session-config.toml`）：不能用当前版本重跑，会报 `unknown field(s): …, lsl, lsl_stream`，也不会创建会话目录。不要手动删字段：旧快照可能还含其他已变化的字段，而且改过的快照已不再是原会话的记录。要重跑旧会话，请检出快照 `[session.code]` 里记录的 commit（`dirty = true` 时再应用会话目录里的 `code.diff`），用那个版本运行 `replay`。
- **已录的数据与新数据的差别**：
  - 会话目录里各 CSV 的列不变；`events.csv` 新增启动事件 `session_locked`、`streams_opened`、`paradigm_entered`（在启动步骤中止时为 `aborted_before_paradigm`，`summary.json` 带 `aborted_before`），见“快速开始”中的三步启动。
  - 以前录的 XDF 里可能有 `BcimiMarkers` 流。新版 Web Grid 从 `BcimiFrame.events` 读取试次边界，本地事件日志仍保留在 `events.csv`。
  - 状态流样本的格式也变了，见上文“从 `bcimi.state/2` 升级”。

## 注意事项

- **Python 版本**：项目固定为 3.11（`uv.lock` 中的解释器也是 3.11）。如果系统只有 3.12，`uv sync` 会提示安装/选择 3.11；可先 `uv python install 3.11`。
- **字体**：默认使用主题字体（`dark` = `Noto Sans SC`，`classic` = `Microsoft YaHei`）；可用 `--font` 覆盖。macOS/Linux 请指定系统里可显示中文的字体，或 `--language en`。
- **显示器校准提示**：首次启动可能看到 `Monitor specification not found`；这是 PsychoPy 未找到显示器校准文件，本范式使用像素坐标，不依赖该设置，可忽略。
- **全屏与缩放**：默认全屏；本地调试用 `--no-fullscreen`。正式采集建议把 Windows 显示缩放设为 100%，避免像素坐标与刷新率偏差。
- **时序**：目标出现时间取 `win.flip()` 的返回时间；请确认显示器刷新率和垂直同步。PsychoPy 的浮点渲染精度足够行为实验，但毫秒级 EEG 对齐仍建议硬件/光电校验。
- **网格密度**：格子最小 8 px；40×40 需要足够大的窗口/分辨率，否则会报“grid is too dense”。
- **输入设备**：`input=joystick` 在启动时会打开串口，端口/波特率错误会直接中止；摇杆按定时发送处理，超过 `--input-joystick-stale-after` 没有帧时会停住光标。`input=lsl` 在启动时按名称+类型解析流，匹配不到会报错，可先用 `--input-lsl-timeout` 调整总等待时间。
- **数据安全**：每次事件即时 flush；程序崩溃/按 Esc 时仍保留已写入的数据，但不会补写未完成的试次。
- **范围**：本仓库不采集 EEG、不做解码、不实现 P300 行列闪烁；它提供 BCI 范式的共享框架、输入接口与 LSL 状态流，当前自带 web-grid 与 center-out 两个范式。

## 参考

- [Neuralink Webgrid](https://neuralink.com/webgrid/)：web-grid 任务与 BPS 计分说明
- [PsychoPy 文档](https://www.psychopy.org/)
