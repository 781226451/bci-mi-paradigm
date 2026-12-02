# 奖励强度与奖励后端重构方案（草案）

> 2026-12 更新：参数管理已按 [参数管理系统重构方案](parameter-system-refactor.md) 重写。本文中关于`reward_unit`、`reward_device_config`、`config_fields` 与 `--reward-port` 等参数的内容是历史设计记录，以新方案和 README 为准。

> 2026-11-27 实现更新：串口后端已改为 Pump_arduino 的 4 字节 timed-TTL 协议
> （`0x35, 97+pin, uint16le(duration_ms)`），设备配置使用 `reward_pin` 取代
> 旧的 `reward_amount`。本文中涉及 `reward_amount` 的段落是历史设计记录。
> 当前 `test` 后端输出模拟奖励日志，以 `simulated` 状态记录在通用会话数据中。
> 下文关于 `test` 输出 `reward_out.txt` 的内容是历史设计记录。

> 状态：已实现（`refactor/reward-system`，未合并）
> 基线：`dev`（`b891f3a`）
> 关联：`docs/config-bundle-design.md`（配置导入/导出与 bundle schema）
> 涉及：`reward/`、`core/config.py`、`core/settings.py`、`app/cli_args.py`、`panel/`、两个 paradigm 的 `reporting.py`、WebUI、记录格式、文档

## 1. 目标

把现在含糊的“奖励量 + 脉冲时长”收敛成三个明确概念：

| 概念 | 回答的问题 | 归属 |
| --- | --- | --- |
| **RewardSchedule** | 什么时候发 | 实验/场景 |
| **RewardMagnitude** | 发多少（物理量 + 单位） | 实验/场景 |
| **RewardBackend** | 怎么编码、怎么发送 | 设备 |

具体目标：

1. 实验配置只出现一个“奖励强度”物理量（首期单位 `pulse_ms`），不再同时暴露 `reward_amount` 和 `reward_duration_ms` 两个旋钮。
2. 设备配置负责单位、范围、编码和串口接线；不同设备可以有不同物理单位。
3. `RewardPolicy` 只决定“发不发”，不再读取 `amount/duration`。
4. `rewards.csv` 同时记录物理量、单位、编码指令和后端，保证事后可解释。
5. 新增设备/单位时，不修改策略层和记录层。

## 2. 非目标

- 首期不做逐 trial/block 的强度调节 UI（只在 `RewardDecision` 预留 `magnitude` 覆盖）。
- 首期不实现通用插件式奖励设备注册表；先支持 `serial` / `test` / `off` 三个后端。
- 不改变 `per_hit` / `ratio` / `none` 的发放语义。
- 不改变 LSL、输入设备、范式本身的逻辑。
- 不把 `reward_amount` 继续当作实验参数；它只作为串口固件的编码细节。

## 3. 现状与问题

当前实现：

```
RewardPolicy（何时发）
  → Reward(amount, duration_ms, reason)     # 何时 + 多少 + 编码混在一起
  → Sink（serial/test/off，怎么发）
  → rewards.csv(amount, duration_ms, reason, sink)
```

问题：

1. **强度没有定义**：`reward_amount`（“每次奖励量”）和 `reward_duration_ms`（“脉冲时长”）都能改变实际奖励量，谁是实验变量、谁是设备编码没有约定。
2. **参考固件只用了脉宽**：README 的 Arduino 示例解析 `amount` 后并未使用，只执行 `delay(ms)`；当前 `reward_amount` 在参考实现里没有物理效果。
3. **策略层耦合设备字段**：`RewardPolicy.on_trial()` 直接读取 `config.reward_amount/reward_duration_ms`，与“策略不依赖传输”的设计目标矛盾。
4. **关闭方式过多**：`reward=off`、`reward_policy=none`、`reward_amount=0` 三种方式都能“不发奖励”。
5. **记录缺少语义**：`rewards.csv` 只有 `amount/duration_ms/sink`，无法区分“80 ms 脉宽”和“2 个脉冲”这类不同单位的强度。
6. **两个范式重复实现**：`web_grid/reporting.py` 与 `center_out/reporting.py` 各自维护奖励计数、发送和记录，容易出现分歧。

## 4. 设计决策

| 决策 | 选择 | 理由 |
| --- | --- | --- |
| 强度的表示 | **物理量 + 单位**（`reward_magnitude` + `reward_unit`） | 可解释、可跨设备比较；避免无单位 0–1 强度 |
| 强度归属 | 实验/场景 | 奖励强度是实验协议变量 |
| 后端选择 `reward` | 实验/场景（`serial/test/off`） | 调试/正式场景需要切换 |
| 固件编码 `reward_amount` | 设备 | 不同固件/接线不同 |
| 策略返回值 | `RewardDecision(reason, magnitude=None)` | 策略只管“发不发”；自适应策略可覆盖强度 |
| 编码/发送 | `RewardBackend.encode()/deliver()` | 单位、范围、协议由后端负责 |
| 记录 | 物理量 + 单位 + 编码命令 + 后端 | 分析可追溯，不再保留旧列 |
| 关闭方式 | 统一为 `reward_policy="none"` 或 `reward="off"` | 去掉 `reward_amount=0` 的隐式关闭 |
| 强度等级 | 仅当无法定义物理单位时作为退路 | 避免跨设备不可比的“high/medium” |

## 5. 目标模型

```
实验/场景层
  reward           = serial | test | off      # 选后端
  reward_policy    = per_hit | ratio | none
  reward_ratio     = N
  reward_magnitude = 50.0                     # 物理量
  reward_unit      = "pulse_ms"               # 单位

设备层
  reward_amount    = 1                        # 固件编码：每次脉冲的 unit 数
  reward_port      = "COM3"
  reward_baud      = 9600

运行时
  RewardSystem.on_trial(trial, block)
    -> policy 决定发不发
    -> backend.encode/deliver(magnitude)
    -> journal 记录
```

### 5.1 字段迁移

| 当前字段 | 当前 scope | 目标字段 | 目标 scope | 说明 |
| --- | --- | --- | --- | --- |
| `reward` | device | `reward` | **experiment** | 场景选择 `serial/test/off` |
| `reward_policy` | device | `reward_policy` | **experiment** | 发放策略 |
| `reward_ratio` | device | `reward_ratio` | **experiment** | ratio 的 N |
| `reward_amount` | device | `reward_amount` | device | 保留，仅作固件编码 |
| `reward_duration_ms` | device | **删除** | — | 由 `reward_magnitude` 取代 |
| `reward_port` | device | `reward_port` | device | 不变 |
| `reward_baud` | device | `reward_baud` | device | 不变 |
| — | — | `reward_magnitude` | **experiment** | 新增，默认 `50.0` |
| — | — | `reward_unit` | **experiment** | 新增，默认 `pulse_ms` |

首期允许的单位只有 `pulse_ms`；后续增加 `volume_ul`、`pellets` 等时，由后端声明支持范围。

### 5.2 校验规则

- `reward_unit` 必须属于已知单位集合。
- `reward_magnitude > 0`；不再用 0 表示关闭。
- 后端在创建时校验单位和范围：
  - `serial` / `test`：`1 <= pulse_ms <= 5000`，`1 <= reward_amount <= 255`。
  - `off`：不发送；仍校验单位已知。
- `reward_policy="ratio"` 时 `reward_ratio >= 1`。
- `reward="off"` 与 `reward_policy="none"` 都合法，含义不同：
  - `off`：不交付硬件，也不写 `rewards.csv`；
  - `none`：没有发放计划。
- 旧字段 `reward_duration_ms` 不再接受；读取配置时给出明确迁移提示。

### 5.3 配置示例

```toml
# configs/scenarios/web_grid/formal.toml（入库）
reward = "serial"
reward_policy = "per_hit"
reward_ratio = 2
reward_magnitude = 50.0
reward_unit = "pulse_ms"
```

```toml
# configs/reward.toml（本机，gitignore）
reward_port = "COM3"
reward_baud = 9600
reward_amount = 1
```

`configs/default.toml` 必须补上新的 experiment 字段（现有测试会检查 `CONFIG_FILE_FIELDS` 全覆盖）；`configs/reward.example.toml` 只保留设备键。

## 6. 接口设计

### 6.1 策略层（`reward/policy.py`）

```python
@dataclass(frozen=True)
class RewardDecision:
    reason: str
    magnitude: float | None = None   # 自适应策略可覆盖会话默认值

class RewardPolicy(Protocol):
    name: str
    def reset(self) -> None: ...
    def on_trial(self, trial, *, block: int, config: BaseConfig) -> RewardDecision | None: ...
```

- `per_hit`：命中返回 `RewardDecision("hit")`。
- `ratio`：达到 N 返回 `RewardDecision(f"hit_fr{N}")`。
- `none`：返回 `None`。
- 删除 `Reward` 数据类；策略不再引用 `reward_amount/duration`。

### 6.2 后端层（`reward/sink.py`）

保留文件与工厂，扩展为“编码 + 发送”：

```python
class DeliveryStatus(str, Enum):
    QUEUED = "queued"
    DISPATCHED = "dispatched"
    ERROR = "error"
    DROPPED = "dropped"

@dataclass(frozen=True)
class DeviceConfigField:
    name: str
    label: str
    type: str = "text"
    default: object = ""
    min: float | None = None
    max: float | None = None
    step: float | None = None
    options: tuple[str, ...] = ()
    hint: str = ""

@dataclass(frozen=True)
class RewardCapabilities:
    kind: str
    unit: str
    min_magnitude: float
    max_magnitude: float
    supports_ack: bool = False
    async_delivery: bool = False
    config_fields: tuple[DeviceConfigField, ...] = ()

@dataclass(frozen=True)
class RewardAudit:
    payload: dict[str, JsonValue] = field(default_factory=dict)
    wire: str = ""
    description: str = ""
    schema: str = ""

@dataclass(frozen=True)
class EncodedReward:
    transport: object = field(repr=False, compare=False)
    audit: RewardAudit = field(default_factory=RewardAudit)

@dataclass(frozen=True)
class DeliveryReport:
    status: DeliveryStatus
    device_id: str = ""
    error: str | None = None
    latency_ms: float | None = None
    utc: str = ""
    reward_id: int = 0

class RewardBackend(Protocol):
    device_id: str
    capabilities: RewardCapabilities
    active: bool

    def validate(self, magnitude: float) -> None: ...
    def encode(self, magnitude: float, *, reward_id: int = 0) -> EncodedReward: ...
    def deliver(self, transport: object) -> DeliveryStatus: ...
    def poll(self) -> list[DeliveryReport]: ...
    def close(self) -> None: ...
```

- `EncodedReward` 把 backend 私有 `transport`（可为 bytes/serial 句柄/厂商对象）和 JSON-safe `audit` 分开；记录层永远看不到 transport。
- `SerialRewardBackend`（`device_id="serial"`）：transport 是 `SerialPulseTransport(reward_id, text)`；audit payload 是 `{"amount", "duration_ms"}`，`wire` 是 `"R 1 50"`，`schema="serial_pulse/v1"`；`deliver` 只入队并返回 `QUEUED`；writer 线程写串口成功后报告 `DISPATCHED`，失败报告 `ERROR`；队列满返回 `DROPPED`；close 超时后 in-flight 报告 `ERROR`（`backend close timeout; delivery unknown`）。
- `DryRunRewardBackend`（`test`）：同步写 `reward_out.txt`，返回 `DISPATCHED`。
- `OffRewardBackend`（`off`）：`active=False`；不发送、不记录。
- registry：`register_backend(kind, capabilities, factory)`；`build_reward_backend` 按 `config.reward` 选择设备；新增设备只需注册，不改 `RewardSystem`。
- 设备私有参数放在 `reward_device_config` inline table；backend 用 `config_fields` 声明默认值、类型和范围。panel 在 `/api/config` 返回 schema，start/self-test 携带同一个 dict；`build_reward_backend` 校验并填入默认值后传给 factory。
- 实验层单位/强度由 `/api/config` 的 `reward_forms` 提供：每个设备一个 `unit` 和 `magnitude{min,max,step,default}`；前端锁定单位并按设备范围渲染强度，后端仍做最终校验。
- `RewardSystem` 构造时用 `backend.capabilities` 校验 unit/范围；当前最多一台设备。
- `deliver` 即时异常由 `RewardSystem` 捕获为 `status="error"`，不让一次奖励失败终止实验。
- serial 异步：`queued` 只表示已入队；`dispatched` 只表示已写入串口；当前没有 ACK。

### 6.3 会话外观（新增 `reward/system.py`）

优化点：**不再让 reporter 先调 policy 再调一个独立的 runtime**，而是把 policy、backend、记录回调和计数器收进一个会话级对象。范式/报告器只调 `on_trial`。

```python
@dataclass(frozen=True)
class RewardState:
    accepted: int
    total: float
    dispatched: int
    dispatched_total: float
    errors: int
    dropped: int
    pending: int
    unit: str

@dataclass(frozen=True)
class RewardRecord:
    reward_id: int
    device_id: str
    magnitude: float
    unit: str
    payload: dict[str, JsonValue]
    wire: str
    description: str
    payload_schema: str
    reason: str
    status: str = "queued"  # queued | dispatched | error | dropped
    error: str | None = None

class RewardJournal(Protocol):
    def __call__(
        self, record: RewardRecord, *, now: float, trial_index: int | None
    ) -> None: ...

class RewardSystem:
    def __init__(
        self,
        config,
        *,
        backend: RewardBackend,
        policy: RewardPolicy | None = None,
        journal: RewardJournal | None = None,
        delivery_journal: Callable[[DeliveryReport], None] | None = None,
        on_state: Callable[[RewardState], None] | None = None,
    ) -> None: ...

    def on_trial(
        self, now: float, trial: Any, *, block: int, trial_index: int | None = None
    ) -> RewardRecord | None: ...

    def deliver(
        self, now: float, decision: RewardDecision, *, trial_index: int | None = None
    ) -> RewardRecord | None: ...

    def poll(self) -> list[DeliveryReport]: ...

    def close(self) -> None: ...
```

职责：

- `on_trial`：调用 policy；无 decision 直接返回 `None`；否则转 `deliver`。
- `deliver`：分配 `reward_id`；取 `decision.magnitude` 或 `config.reward_magnitude`；`backend.encode(..., reward_id=...)` → `deliver`；生成 `RewardRecord`；调用 `journal`；更新 `accepted/total/dispatched/errors/dropped`；`on_state(RewardState)` 通知面板。
- `poll`：排空 backend 的 `DeliveryReport`，更新 `dispatched/errors/dropped`，调用 `delivery_journal(report)`；reporter 在每个 trial 和 `close` 时调用。
- `off`：返回 `None`，不写记录。
- 后端 `deliver` 抛异常时：记录 `status="error"`、`error` 文本，`errors += 1`，不抛给 trial 循环。
- `journal`：由 reporter 提供，内部转发到 `SessionRecorder.reward` 和 `events.csv`；`delivery_journal` 转发到 `reward_delivery.csv`。
- `on_state`：由 reporter 提供，用于更新 monitor；`reward/` 包不依赖面板。
- `close`：幂等；每个 session 独占 backend，session 结束时关闭；关闭后仍会 `poll()` 一次，收集已排空的报告。
- 构造时校验 magnitude/unit/range；会话开始前失败，避免跑到一半才发现。

`web_grid/reporting.py` 与 `center_out/reporting.py`：

- 删除各自的 `reward()` 和 `reward_count/total` 维护；
- 创建 `RewardSystem`，把记录写入、monitor 更新作为回调传入；
- runner 只调 `reward_system.on_trial(...)`（或 reporter 暴露同名薄封装）。
- `reward/policy.py` 与 `reward/sink.py` 仍保持互不 import（现有 `test_reward_modules.py` 约束）；只有 `reward/system.py` 组合两者。

## 7. 数据格式

### 7.1 `rewards.csv`

新表头：

```
subject, session_id, block, trial_index, reward_id, utc, monotonic_s,
magnitude, unit, device_id, payload, wire, description, payload_schema,
status, error, reason
```

- `reward_id`：会话内递增，关联 `reward_delivery.csv`；
- `magnitude/unit`：实验请求的物理量；
- `device_id`：设备类型/实例；
- `payload`：设备语义数据，JSON-safe；
- `wire`：实际发送的协议文本；
- `description`：人可读命令；
- `payload_schema`：payload 版本，例如 `serial_pulse/v1`；
- `status`：`queued`（serial 已入队）、`dispatched`（同步写出）、`error`（即时失败）、`dropped`（队列满/关闭）；
- `error`：失败原因，正常为空；
- 串口是异步队列：`queued` 不代表已写到 Arduino；最终 `dispatched/error/dropped` 追加到 `reward_delivery.csv`；
- `off` 仍然不写奖励行；`reward_total` 累计已接受的 magnitude，`reward_dispatched` 单独统计已写出次数。

### 7.2 `reward_delivery.csv`

```
subject, session_id, block, device_id, reward_id, status, error, latency_ms, utc
```

- 每个异步 `DeliveryReport` 一行，`reward_id` 关联 `rewards.csv`；
- `device_id`：报告所属设备；
- `status`：`dispatched`（写串口成功）或 `error` / `dropped`；
- `latency_ms`：从入队到写完成的时间（只用于差值，不受时钟原点影响）；
- `utc`：writer 写完成/丢弃时的 UTC，只用于排查，不参与 session 时间轴；
- 不记录 `monotonic_s`，避免把 `perf_counter` 误当成 `core.getTime`；
- 没有 ACK 时 `dispatched` 只代表 host 侧写出，不代表 Arduino 执行。

### 7.3 `events.csv` 与 summary

- `reward` 事件 detail 包含 `reward_id/device_id/magnitude/unit/payload/wire/description/payload_schema/status/error/reason`；
- `summary.json` 的 `results.reward` 包含 `accepted/total/dispatched/dispatched_total/errors/dropped/pending/unit`；
- `reward_count` = accepted；`reward_dispatched` = dispatched；`reward_errors` / `reward_dropped` 分别统计失败与丢弃；
- WebUI KPI 显示“奖励请求 / 已下发 / 累计请求（单位）/ 奖励错误 / 奖励丢弃”。

> 这是语义变化：旧数据 `reward_total` 是累计 amount，新数据是累计物理强度。README 和数据文档要注明。

## 8. 配置、CLI 与 WebUI

### 8.1 `core/config.py` / `core/settings.py`

- 新增 `reward_magnitude: float = 50.0`、`reward_unit: str = "pulse_ms"`（experiment）。
- `reward/reward_policy/reward_ratio` 移入 experiment；`reward_amount/port/baud` 留在 device。
- 删除 `reward_duration_ms`。
- 校验：单位、magnitude、policy、ratio、amount。
- `configs/default.toml`、`configs/reward.example.toml`、`docs/device-config-modules.md` 同步。

### 8.2 CLI（`app/cli_args.py`）

- 新增 `--reward-magnitude`（float）、`--reward-unit`（choices）。
- 保留 `--reward-amount`（device override）、`--reward-policy`、`--reward-ratio`、`--reward-port`、`--reward-baud`。
- `--reward-duration-ms` 已移除，使用 `--reward-magnitude` + `--reward-unit`。
- 更新 `_BASE_OVERRIDES`、帮助文本、README CLI 表。

### 8.3 WebUI

- `panel/schema.py` 奖励策略组：
  - 删除“每次奖励量 / 奖励脉冲 (ms)”；
  - 新增“奖励强度”（float，min 1，step 1）和“强度单位”（choice，首期只有 `pulse_ms`）；
  - `reward_policy/reward_ratio` 保留。
- `panel/state.py`：
  - `_REWARD_TEST_KEYS` 改为 magnitude/unit 等；
  - `reward_self_test()` 临时打开 backend、发送并关闭，返回 `{command, unit, status, latency_ms}`；
  - 面板不持有长期 backend，每个 session 自己打开/关闭串口。
- 两个前端的 `RewardDevice.vue` 自检 payload 改为 `{reward, reward_magnitude, reward_unit}`；`types.ts` 更新；KPI 显示单位。
- 重新构建 `webui/web_grid` 与 `webui/center_out` 的静态资源，并更新 e2e。
- e2e 内联字段数：删除 2 个（amount/duration）+ 新增 2 个（magnitude/unit），总数不变，但选择器/自检 payload 要改。

## 9. 迁移与兼容

### 9.1 配置

| 旧写法 | 新写法 |
| --- | --- |
| `reward_duration_ms = 50` | `reward_magnitude = 50.0` + `reward_unit = "pulse_ms"` |
| `reward.toml` 里的 `reward_policy/reward_ratio/reward` | 移到场景 `--config` |
| `reward_amount = 1` | 留在 `--device-config` |
| `reward_amount = 0` 关闭 | 改为 `reward_policy = "none"` 或 `reward = "off"` |

- 读取旧 `reward_duration_ms` 时抛出带迁移提示的错误，不静默接受。
- 旧设备文件含实验键会被现有 `--device-config` 校验拒绝，错误信息已足够定位。

### 9.2 数据

- 新 `rewards.csv` 表头不保留旧列；旧数据保持原样，新数据以 `unit` 解释。
- 新增 `reward_delivery.csv`，异步结果按 `reward_id` 关联。
- `reward_total` 语义变化；新数据以 `unit` 解释。

### 9.3 API / CLI

- `/api/reward/test` 请求体从 amount/duration 改为 magnitude/unit；前端同步更新，外部调用方需迁移。
- `--reward-duration-ms` 已移除；`--reward-amount` 继续存在（device）。

## 10. 实施阶段

### Phase 0：确认固件语义（前置门槛）

- 确认 Arduino 侧 `amount` 是“脉冲个数”、通道，还是完全未使用。
- 若 `amount` 参与物理强度，则单位/模型需要改为 `pulses × pulse_ms` 或等效复合量；本方案的字段名可调整，但分层不变。

### Phase 1：配置与 CLI

- `core/config.py`、`core/settings.py`、`app/cli_args.py`；
- `configs/default.toml`、`configs/reward.example.toml`；
- 校验/迁移错误、CLI 帮助、测试。

### Phase 2：奖励核心

- `reward/policy.py`：`RewardDecision`；
- `reward/sink.py`：`RewardBackend`/`EncodedReward`/`RewardAudit`/三个后端；
- 新增 `reward/system.py`（`RewardSystem`）；
- 单元测试与模块独立性测试。

### Phase 3：记录与面板

- `recording/recorder.py` 新列；
- 两个 paradigm 的 `reporting.py` 接入 `RewardSystem`；
- `panel/state.py` 自检、monitor 单位；
- 测试。

### Phase 4：WebUI 与文档

- `panel/schema.py`、两个前端的 `RewardDevice.vue`/`types.ts`/`KpiCards.vue`；
- 重新构建静态资源；
- e2e；
- README 奖励章节、CLI 表、数据文件说明、`docs/device-config-modules.md`。

### Phase 5：回归

- 全量 `pytest`；
- Playwright e2e（两个范式）；
- 手工验证：`serial`（无硬件时拒绝启动，不降级）、`test`、`off`、ratio、非法单位/范围；
- 迁移旧配置样例。

## 11. 测试矩阵

| 层 | 测试 |
| --- | --- |
| 策略 | per_hit/ratio/none 返回 `RewardDecision`；不读取 amount/duration；自适应 magnitude 覆盖 |
| 后端 | 编码字符串；单位/范围校验；serial 假串口；test 文件字节；off 不发送 |
| 系统 | 构造时单位/范围校验；`on_trial` 组合策略；journal/on_state 回调；off 不写行；每个 session 独占 backend；close 幂等；deliver 异常记录为 error；serial queued → dispatched/error/dropped |
| 记录 | `rewards.csv` 新列；`reward_delivery.csv` 异步结果；events detail；summary reward 计数 |
| 配置 | 作用域划分；`default.toml` 全覆盖；旧键迁移错误；CLI 覆盖/弃用别名 |
| 面板 | 表单字段；`/api/reward/test` payload；自检返回 command/unit/status |
| 范式 | web_grid 与 center_out 的 reporter 都走 `RewardSystem`；summary/monitor |
| WebUI | 字段数、KPI 单位、RewardDevice 自检、e2e fixtures |
| 模块 | `policy` 不 import `sink`；`sink` 不 import `policy`；`system` 允许组合两者 |

## 12. 风险与待确认

1. **Arduino `amount` 语义未知**：这是 Phase 0 的门槛；若 `amount` 参与强度，单位定义要调整。
2. **物理单位可比性**：`pulse_ms` 对螺线管/泵并不等价于体积；跨设备比较需要标定或换用 `volume_ul` 后端。
3. **破坏性变更**：配置字段、数据列、面板 API 都变；需要迁移说明和测试。
4. **前端构建**：两个 WebUI 都要重建静态资源；需确认 pnpm/Node 环境。
5. **KPI 语义变化**：`reward_total` 从累计 amount 变为累计物理量，需要文档和 e2e 更新。
6. **无 ACK**：`dispatched` 只代表 host 侧写入串口；设备执行无法确认。需要严格证明时，后续加 `reward_protocol=acked` 和 `R2/A` 协议。
6. **逐 trial 强度**：本方案只预留 `RewardDecision.magnitude`，不提供 UI/条件序列。
7. **`reward` 后端选择的归属**：本方案放在 experiment；若实验室认为它是机器能力，可改回 device，但场景切换 `test/off` 会变麻烦。

## 13. 验收标准

- 场景配置只出现一个奖励强度物理量和单位；设备配置只出现编码/接线参数。
- 非法单位、超范围强度在会话开始前失败，错误可读。
- `serial` 发送 `R amount duration`；`test` 写 `reward_out.txt`；`off` 不发送、不写奖励行。
- `rewards.csv` 同时包含 magnitude/unit/amount/duration/sink/command/reason。
- 面板可自检并按单位显示累计请求奖励。
- 新增一个不同单位/不同协议的后端时，不需要改 `RewardPolicy` 和 `RewardSystem` 的调度逻辑。
- 两个范式行为一致，全量测试和 e2e 通过。
- 旧配置迁移路径清晰，旧数据仍可读。
