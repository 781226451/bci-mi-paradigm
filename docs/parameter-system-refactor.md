# 参数管理系统重构方案

> 状态：已实施（见第 12 节“实施记录”；架构图见 [parameter-architecture.md](parameter-architecture.md)）  
> 实现分支：`refactor/parameter-system`  
> `dev` 基线：`ec2ef21`

## 1. 目标与范围

1. **单一声明。** 每个参数只声明一次。CLI 参数、面板表单、文件作用域、类型与范围检查都从声明生成。
2. **统一的设备模型。** 输入设备与奖励设备使用同一套“设备族”机制：一个选择字段，加上按设备分节的私有参数。新增设备只需注册，不改核心配置。
3. **单一解析。** CLI、WebUI 和快照重跑使用同一个解析器完成类型转换、合并、设备默认值展开、验证和来源追踪。
4. **完整保存。** 每次会话写出 `session-config.toml`，包含会话元数据和除启动参数（`dashboard*`）外的全部生效值（只用于复现，不记录来源）。原配置文件移走后，仍能还原当次传给范式和各组件的启动参数。
5. **导入导出。** 配置可以从 CLI 和 WebUI 导入、导出；会话快照可以按原条件重跑，也可以作为模板导入面板后修改。

本方案允许破坏性变更，不考虑历史兼容。CLI 参数名、TOML 字段名与结构、面板 HTTP 接口、`Paradigm` 协议和设备注册 API 都可以修改；不读取已有的 `config.json`；快照只要求由当前版本代码写出和读取。全部破坏性变更见第 9 节。配置包和批量设备迁移不在本次范围内。较早的[配置包设计](config-bundle-design.md)与[设备配置模块设计](device-config-modules.md)中与本方案冲突的内容，以本方案为准。

## 2. 现状问题

### 2.1 结构问题

| 问题 | 现状 | 后果 |
| --- | --- | --- |
| 参数定义分散 | 一个字段要在 `core/config.py`（默认值与范围）、`core/settings.py`（作用域）、`app/cli_args.py`（参数、help、`_BASE_OVERRIDES`）、`panel/schema.py` 或范式 `settings.py`（表单）、范式 `paradigm.py`（`cli_overrides`）中分别声明 | 各处之间没有一致性检查；TOML 拿不到类型信息；表单范围与验证范围不同；help 中写的默认值可能过时 |
| 两套设备模型 | 奖励设备有注册表和按设备分节的私有字段；输入设备的 13 个参数（`joystick_*`、`lsl_velocity_*`、`demo_speed`）平铺在 `BaseConfig` 中，可选的输入方式在 `_INPUT_MODES`、CLI `choices` 和表单 `options` 中各写一次 | `velocity_inputs/registry.py` 能注册新的输入实现，却不能注册它的参数；奖励设备的分节、默认值、未选设备等逻辑无法复用 |
| 解析与校验分散在多处 | 合并：CLI 在 `load_config_resolved`，面板在 `Station.start` 与 `_resolve_reward_device`。奖励设备的解析与校验又在两个范式的运行器（`run_grid_session`、center-out 运行器调用 `resolve_reward_config`）、`RewardCatalog.create`、`RewardSystem`（检查 `reward_unit`）中各做一次。另有 `BaseConfig.from_toml`/`from_dict`/`validate` 一条独立路径 | CLI 与面板的来源判定（显式提供 vs 与基线不同）、设备默认值展开、未选设备处理和类型转换都不一致；组件内部的重复解析使“组件只消费已解析值”无法保证 |
| 配置状态游离在配置之外 | 面板的 `_reward_port`/`_reward_baud` 只用于状态显示，运行时不读取；前端已不调用 `/api/reward/connect`，这部分是死代码。LSL 状态流的启用状态、流名和频率由面板单独维护 | 面板显示的设置与实际运行的设置可能不同，快照无法记录 |
| 来源信息与配置分开传递 | `sources`、`config_files` 两个字典经 `_run`、`_serve`、`Station`、`request_start`、`SessionView` 逐层传递 | 函数签名冗长，任一环节遗漏就会丢失来源 |
| 存在冗余字段 | 启用的奖励设备要求 `reward_unit` 等于设备单位（`off` 不检查）；前端禁止编辑它，并在切换设备时自动改写 | 多一个必须与设备保持一致的字段，CLI 与面板还为它各写了一套处理逻辑 |
| CLI 模式靠互斥参数区分 | 运行、预览（`--screenshot`）由同一组参数控制；重跑和导出若继续加参数，还需要逐条规定参数之间的互斥关系 | 参数之间的组合规则只能靠运行时检查 |

### 2.2 具体缺陷

| 现象 | 原因 |
| --- | --- |
| `fullscreen = "no"`、`lsl_state = "false"`、`blocks = 3.7`、`seed = "abc"` 都能通过验证 | `read_config_table` 只检查字段名，随后直接调用 `dataclasses.replace` |
| WebUI 把 `"false"` 转成 `True`，把 3.7 截断为 3 | `coerce_params` 使用 `bool(raw)` 和 `int(raw)` |
| CLI 只指定 `--reward serial` 时，快照中的设备配置为空 | `resolve_reward_config` 只回填输入中已有的设备键 |
| 普通实验 TOML 的路径没有保存 | CLI 只给设备文件填写 `config_files` |
| LSL 发布器早于录制器打开 | `_begin_run` 先调用 `_open_lsl_state`，之后才创建录制器 |
| 快照写出后可能无法读回 | `_toml_value` 不转义控制字符；未选设备的值只按 JSON 检查（且带 `default=str`） |
| 会话 ID 与目录名可能不一致 | 目录重名时改用 `ses-X-2`，会话 ID 仍为 `X` |
| 会话参数存了多份 | `config.json` 与 `summary.json` 各自嵌入完整配置 |

## 3. 目标架构

```text
        字段声明（配置类）        设备声明（输入源注册、奖励设备注册）
                 └──────────────┬──────────────┘
    ┌────────────┬──────────────┼──────────────┬──────────────┐
 CLI 生成     表单生成      作用域与类别     类型、范围检查     设备默认值
    │            │
 CLI 输入层   WebUI 输入层     TOML 文件       会话快照
    └────────────┴──────┬───────┴───────────────┘
            解析器：转换 → 合并 → 展开 → 验证 → 来源
                        ↓
                 ResolvedConfig
                        ↓
     会话启动：分配目录 → 写快照 → 打开组件 → 运行
```

| 模块 | 职责 | 替代 |
| --- | --- | --- |
| `core/params.py`（新增） | `Param` 声明、字段内省、单字段类型转换与检查 | `core/settings.py` 中的字段集合、`coerce_params` 与 `validate_experiment` 中的单字段检查 |
| `core/devices.py`（新增） | 设备族：选择字段、私有参数分节、默认值展开、未选设备处理、设备校验函数调用 | `core/reward_config.py` 中的通用部分（`validate_device_config`、`reward_device_configs` 等） |
| `core/config.py` | 配置类字段声明与跨字段验证 | — |
| `core/config_resolve.py`（新增） | 分层输入、合并、调用设备族、验证、来源追踪 | `load_config_resolved` 与 `Station.start` 中的合并逻辑 |
| `core/config_io.py`（新增） | TOML 编码与读取、按角色读文件、快照读写、导出拆分、`load_session_config` | `to_toml`、`save_toml`、`read_config_table`、`_toml_value` |
| `core/reward_config.py` | 只保留奖励专属内容：内置奖励设备的能力与参数声明 | — |
| `velocity_inputs` 各输入源 | 注册时同时声明自己的参数，并从解析后的设备参数构造选项对象 | `router.py` 中读取平铺字段的代码 |
| `app/cli_args.py` | 生成子命令与参数，把参数转换为 CLI 输入层 | 手写的参数定义、`_BASE_OVERRIDES` |
| `app/session.py`（新增） | 会话启动顺序、快照写入、失败记录 | `cli._run` 中的启动逻辑 |
| `panel/schema.py` | 从声明生成表单 JSON | `_FORM`、范式的 `FORM_FIELDS` |
| `panel/state.py` | 运行队列、实时状态、面板草稿；不做配置合并 | 合并逻辑、`_reward_port` 状态 |

`Paradigm` 协议相应收缩：删除 `field_scopes`、`config_fields`、`device_fields`、`form_fields`、`form_groups`、`add_cli_arguments`、`cli_overrides`，保留 `config_class`，新增 `form_layout`（见 4.4）。范式只需要在配置类中声明字段，并给出表单布局。

现有分层规则（`tests/test_architecture.py`）禁止 `core` 导入 `velocity_inputs` 和 `reward`，也禁止 `panel` 导入 `velocity_inputs`。因此 `core` 不直接读取注册表：`app` 层从输入源注册表和奖励设备目录构建 `DeviceFamilies`（各设备族的可选设备、参数声明和校验函数），注入 parser 生成器、表单生成器和解析器。面板的 `Station` 在构造时接收它。与 `reward_catalog` 不同，它是必填参数：`panel` 不能导入输入源注册表，因此无法像 `get_reward_catalog()` 那样自行回退，构造 `Station` 的测试需要传入它（`tests/webui_stub` 等测试辅助代码提供一个默认实例）。`app/cli_args.py` 中现有的同名 `ResolvedConfig` 由 5.3 中的新类型取代。

## 4. 字段与设备声明

### 4.1 配置字段

字段类型取自注解，其他元数据由 `param()` 写入 `dataclasses.field(metadata=...)`：

```python
@dataclass(frozen=True)
class BaseConfig:
    subject: str = param(
        "sub-01", scope=EXPERIMENT, replay=ARCHIVE, pattern=SAFE_LABEL,
        form=Form("被试", group="会话"),
        help="subject label",
    )
    seed: int = param(
        20261107, scope=EXPERIMENT, replay=CONDITION, min=0, max=2147483647,
        form=Form("随机种子"),  # 不指定分组：由范式的 form_layout 放置
        help="target-sequence seed",
    )
    fullscreen: bool = param(
        True, scope=EXPERIMENT, replay=CONDITION,
        form=Form("全屏运行", group="显示"),
        help="run fullscreen",
    )
    input: str = param(
        "mouse", scope=EXPERIMENT, replay=CONDITION, family="input",
        form=Form("输入方式", group="输入"),
        help="cursor/click source",
    )
```

| 元数据 | 含义 |
| --- | --- |
| `scope` | 文件作用域：`EXPERIMENT`、`DEVICE`、`BOOTSTRAP`。决定字段能写在哪类文件里，以及面板能否修改 |
| `replay` | 重跑类别：`CONDITION`、`HOST`、`ARCHIVE`（见 5.5） |
| `min` / `max` / `pattern` / `choices` | 单字段约束；`choices` 为固定元组 |
| `family` | 标记该字段是某个设备族的选择字段，可选值来自 `DeviceFamilies` |
| `form` | 表单标签、提示、步长，以及可选的默认分组；省略时不在表单中显示 |
| `help` | CLI 帮助文字；默认值由生成器自动附加，不在 help 中手写 |

### 4.2 设备族

| 设备族 | 选择字段 | 参数节 | 注册位置 | 内置设备 |
| --- | --- | --- | --- | --- |
| 输入 | `input` | `input_devices.<kind>` | `velocity_inputs` 各输入源的注册 | `mouse`、`demo`、`joystick`、`lsl` |
| 奖励 | `reward` | `reward_devices.<kind>` | 奖励设备目录（`reward/sink.py`），内置声明在 `core/reward_config.py` | `serial`、`test`、`off` |

设备注册时用 `Param` 声明私有参数。私有参数没有注解，必须写明 `type`：

```python
@register_velocity_source(
    "joystick",
    params=(
        Param("port", type="serial_port", default="", replay=HOST,
              form=Form("串口", hint="如 COM4"), help="serial port"),
        Param("baud", type="int", default=9600, min=300, max=2_000_000,
              form=Form("波特率")),
        Param("speed_factor", type="float", default=1.0, min=0.05, max=5,
              form=Form("速度系数", step=0.05)),
    ),
    validate=validate_joystick_settings,  # 纯函数，例如要求 port 非空
)
class JoystickVelocitySource: ...
```

- 参数名只需在所属设备内唯一，因此不再带 `joystick_`、`reward_` 前缀。
- 每个参数都必须显式声明 `replay` 类别，不提供默认值；生成器检查所有配置字段和设备参数都已声明（见 5.5）。
- 设备族的通用行为由 `core/devices.py` 统一实现：展开所选设备的默认值，保留未选设备的显式配置，调用设备的纯校验函数。
- 设备参数保存在配置对象的 `input_devices`、`reward_devices` 字段中（族 → 设备 → 参数，只读映射）。组件不再读取平铺字段，而是调用 `config.device("input")` 取得所选设备的已验证参数。`Paradigm.run(config, recorder, monitor)` 和 `RewardCatalog.create(config)` 的签名因此不变。
- 每个输入源注册一个选项构造函数 `build_options(params, config)`，取代 `router.py` 中按设备名分支的代码。它需要同时接收配置对象，因为部分选项来自普通字段：例如 `mouse` 的可见性取自 `hide_cursor`，`joystick` 的 `address = 0` 要转换为 `None`。
- 每个输入源注册时还提供显示用的标签和按语言的摘要模板（如 `{"zh": "输入：串口摇杆（{port}）", "en": …}`，占位符取自设备参数）。以下按输入方式写死的代码改为读取注册信息：`web_grid/stimuli.py` 与 `center_out/stimuli.py` 中的说明文字字典、`core/i18n.py` 中的 `mode_*` 文案、`app/cli.py` 中按输入方式分支的日志、`InputDevice.vue` 中按模式写的摘要与校验。否则新增输入方式时，说明画面会因字典查不到键而抛出 `KeyError`。

LSL 状态流（`lsl_state`、`lsl_state_stream`、`lsl_state_rate`）不涉及设备选择，保留为平铺的 `DEVICE` 字段。（LSL 事件标记流 `lsl`、`lsl_stream` 已在后续移除。）

### 4.3 从声明生成

| 产物 | 生成规则 |
| --- | --- |
| CLI 参数 | 字段名按规则转换：`window_width` → `--window-width`；布尔字段 → `--x/--no-x`（如 `--fullscreen/--no-fullscreen`、`--hide-cursor/--no-hide-cursor`）。设备参数 → `--<族>-<设备>-<参数>`（如 `--input-joystick-port`、`--reward-serial-baud`），写入对应设备的参数节，与当前选中哪个设备无关。不提供别名，也没有特殊写法 |
| 表单 JSON | 普通字段按 4.4 的布局生成；每个设备族生成一组设备对话框 schema，前端用同一个对话框组件渲染两个设备族 |
| 作用域集合 | 由声明计算，不再手写 |
| 单字段检查 | 类型、范围、正则和可选值由 `core/params.py` 统一执行；`validate_experiment` 只保留跨字段约束（如 `trial_timeout > dwell_time`、两个 LSL 流名不同；后者已随事件标记流 `lsl_stream` 一起删除） |

### 4.4 表单布局

字段声明只描述字段本身，分组和顺序由布局决定。`blocks`、`block_rest`、`max_seconds`、`countdown_seconds`、`seed`、`require_clean_git` 等共享字段由各范式放进自己的“实验设计”“任务”分组，因此：

- 框架提供共享分组的布局（会话、奖励设备、奖励策略、输入、显示、LSL 状态流）。声明中带默认分组的字段，按声明顺序进入这些分组。
- 范式的 `form_layout` 按显示顺序列出自己的分组及其中的字段，其中可以包含共享字段和范式字段。
- 生成器检查：每个带 `form` 的字段恰好出现在一个分组中；布局中引用的字段必须存在。

### 4.5 统一范围

表单的 `min`/`max` 与 `validate_experiment` 目前不一致，例如：

| 字段 | 表单范围 | 验证范围 |
| --- | --- | --- |
| `seed` | 0–2147483647 | 无限制 |
| `demo_speed` | 0.1–20 | > 0 |
| `joystick_speed_factor` | 0.05–5 | > 0 |
| `window_width` | 640–7680 | ≥ 640 |
| `max_seconds` | 0–36000 | ≥ 0 |

声明时每个参数只保留一组范围，原则上采用表单的范围，CLI 和 TOML 也按这组范围检查。

`reward_magnitude` 例外：它不声明静态范围，范围取自所选奖励设备（见 5.2 第 5 条）。现在表单写死的最小值 1 与 `off` 设备的默认强度 0 矛盾，因此由前端按所选设备的范围设置输入框的上下限。

## 5. 解析与来源

### 5.1 分层输入

解析器的输入是若干有序的层，每层都带来源信息：

```text
普通启动：默认值 → 实验 TOML → 设备 TOML（可多个）→ CLI
面板启动：面板草稿（带来源的已解析配置）→ 本次提交的修改
面板导入：面板草稿 → 导入文件
按快照重跑：快照 [config] → 允许的 CLI 覆盖
```

层分两种：普通层只有值，来源由层的类型决定（`config`、`cli` 等）；已解析层是一份 `ResolvedConfig`，逐字段保留自己的来源。面板草稿和重跑快照都是已解析层，重跑时把其中的来源统一改记为 `replay`。

每层先独立完成字段归属检查和类型转换，再按顺序合并。合并以字段路径为单位：普通字段的路径是字段名，设备参数的路径是 `<族>_devices.<设备>.<参数>`（如 `input_devices.joystick.port`）。

### 5.2 规则

1. **字段归属。** 实验 TOML 接受 `EXPERIMENT` 与 `BOOTSTRAP` 字段；设备 TOML 接受 `DEVICE` 字段和设备参数节。多个设备文件写了同一字段路径时，报错并指出该路径和两个文件。WebUI 层不接受 `BOOTSTRAP` 字段。
2. **类型转换。** 三个入口共用以下规则：

   | 类型 | 接受 | 拒绝 |
   | --- | --- | --- |
   | `bool` | TOML/JSON 布尔值 | 字符串、数字 |
   | `int` | 整数 | 布尔值、浮点数、字符串 |
   | `float` | 整数与浮点数，统一转为 `float` | 布尔值、`nan`、`inf`、字符串 |
   | `str`、`serial_port` | 字符串 | 其他类型 |
   | `Path` | 字符串 | 其他类型 |

   CLI 参数先由 argparse 按声明的类型转换，再经过同一检查。错误信息包含字段路径和值的来源（文件名、`--flag` 或表单字段）。
3. **显式性。** 只有层中实际出现的字段才算显式提供。显式的 `false`、`0` 和允许的空字符串都按实际值处理。WebUI 只提交用户修改过的字段，不再用“与基线不同”来判断来源。
4. **设备展开。** 合并后，补齐每个设备族所选设备的参数默认值，来源记为 `device_default`。未选设备保留其显式配置，对其中出现的参数同样做类型与范围检查，但不补默认值，也不调用设备的校验函数（例如未选的 `joystick` 允许 `port` 为空）。
5. **奖励强度。** `reward_magnitude` 没有任何层显式提供时，取所选奖励设备的默认强度，来源为 `device_default`。显式提供时一律保留：所选设备处于启用状态（`active = True`）时，按其范围检查，超出范围就报错并给出该设备的范围；所选设备不发放奖励（`active = False`，如 `off`）时只检查数值有限，与现有 `off` 设备的处理一致，否则 `--reward off` 配合任何显式强度都会失败。服务端不做隐式回退。面板在用户切换奖励设备时，由前端把强度设为新设备的默认值，作为一次显式修改提交。
6. **验证。** 依次执行单字段检查、`validate_experiment` 中的跨字段约束和各设备的纯校验函数。
7. **完整性。** 生成的配置中所有字段都有确定值，所选设备的参数已展开。组件只消费这里的值。

### 5.3 `ResolvedConfig`

```python
@dataclass(frozen=True)
class Source:
    kind: str                # 见下表
    file: str | None = None  # 指向 files 的短标识

@dataclass(frozen=True)
class ResolvedConfig:
    paradigm: Paradigm
    config: BaseConfig             # 含 input_devices / reward_devices
    sources: Mapping[str, Source]  # 键为字段路径
    files: Mapping[str, FileRef]   # 短标识 → 路径与 sha256
    replay_of: ReplayRef | None = None
```

`ResolvedConfig` 是配置的唯一传递单位。CLI、面板队列、会话启动、录制器和快照写入都接收它，不再单独传递 `sources` 和 `config_files`；组件只接收其中的 `config`。

只有解析器生成的配置才能交给组件。直接构造的 `WebGridConfig()` 没有展开设备参数，`config.device()` 在所选设备参数未展开时抛出错误，而不是返回不完整的参数表。测试通过一个 `resolve_defaults(paradigm)` 辅助函数获得完整配置。配置的序列化由 `core/config_io.py` 实现，不使用 `dataclasses.asdict`：只读映射无法被它深拷贝。

| `kind` | 含义 |
| --- | --- |
| `default` | 配置类默认值 |
| `config` / `device` | 实验 TOML / 设备 TOML，附 `file` |
| `device_default` | 所选设备注册中的默认值 |
| `cli` / `webui` | 显式命令行参数 / 面板修改 |
| `import` | WebUI 导入的文件，附 `file` |
| `replay` | 取自原快照（`[session.replay_of]` 记录原快照的路径与哈希） |
| `replay_override` | 重跑时由 CLI 覆盖（仅限 5.5 中允许的字段） |

### 5.4 面板中的配置状态

- 面板持有两份 `ResolvedConfig`：`base` 是进程启动时的解析结果；`draft` 是面板草稿，表单的值和来源都从 `draft` 读取。
  - 启动时 `draft = base`；每次运行开始后，`draft` 变为该次运行的配置；导入文件时，`draft` 变为“`draft` + 导入层”的解析结果；`POST /api/config/reset` 把 `draft` 恢复为 `base`。
  - 启动请求只提交在当前草稿基础上的修改，由服务端按 5.1 叠加到 `draft` 上。用户没改过的字段沿用草稿中的值和来源：上次运行的值不会被静默还原，导入的值保留 `import` 来源。草稿保存在服务端，刷新页面后仍然有效。
  - `BOOTSTRAP` 字段始终取自 `base`。
- 删除 `_reward_port`、`_reward_baud` 以及 `/api/reward/connect`、`/api/reward/disconnect`。设备参数只能通过设备对话框写入草稿，随启动请求一起提交。SSE 推送的 `reward_status()` 改为显示当前运行（空闲时为草稿）所选奖励设备的参数。
- `lsl_state`、`lsl_state_stream`、`lsl_state_rate` 成为表单字段，空闲时随启动请求提交；`LslCard.vue` 空闲时改为编辑草稿，不再调用 `/api/lsl`。`/api/lsl` 只在运行中用于实时开关状态流，每次变化都写入会话事件（见 7.2）。（后续变更：运行中开关已删除，状态流只在启动步骤 ② 按锁定的配置打开，见 `docs/run-startup-gates.md`。）状态流由面板发布，不启用面板时这三个字段不起作用。

### 5.5 重跑类别

| 类别 | 字段 | 重跑时 |
| --- | --- | --- |
| 类别 | 普通字段 | 设备参数 | 重跑时 |
| --- | --- | --- | --- |
| `CONDITION` 实验条件 | 范式设计字段、block 流程、`seed`、`input`、`reward`、奖励策略与强度、主题、语言、字体、窗口模式与尺寸、`hide_cursor` | `demo.speed`；`joystick.feedback_duration`、`invert_x`、`invert_y`、`stale_after`；`lsl.feedback_duration`、`stale_after` | 锁定 |
| `HOST` 主机与运行 | `screen`、`dashboard*`、`auto_exit`、`require_clean_git`、LSL 状态流字段 | `joystick.port`、`baud`、`address`；`lsl.stream`、`type`、`timeout`；`serial.port`、`baud`、`pin` | 允许 CLI 覆盖 |
| `ARCHIVE` 归档 | `subject`、`session`、`output_dir` | — | 允许 CLI 覆盖 |

划分原则：会改变被试所经历任务的参数属于 `CONDITION`；只与本机接线、端口、网络流名或运行方式有关的参数属于 `HOST`。LSL 状态流影响外部采集，不影响任务本身，因此归入 `HOST`。奖励引脚 `pin` 取决于接线，归入 `HOST`。

## 6. 文件格式

### 6.1 三类文件

| 文件 | 结构 | 允许字段 | 产生方式 |
| --- | --- | --- | --- |
| 实验文件 | 平铺键 | `EXPERIMENT`、`BOOTSTRAP` | 手写或导出 |
| 设备文件 | 平铺键，加 `[input_devices.<kind>]` 与 `[reward_devices.<kind>]` 表 | `DEVICE` 与设备参数 | 手写或导出 |
| 会话配置文件 | `[session]`、`[config]` | `[config]` 中为全部字段 | 会话启动时自动写出，或导出 |

三类文件共用 `core/config_io.py` 中的同一个读取函数，区别只在允许的字段范围。会话配置文件的 `[config]` 表，结构上等于一份实验文件与一份设备文件合并后的内容，两者可以无损地互相拆分、合并。

设备文件示例：

```toml
lsl_state = false

[input_devices.joystick]
port = "COM4"
baud = 9600

[reward_devices.serial]
port = "COM3"
baud = 115200
pin = 13
```

### 6.2 会话配置文件

示例只列出部分字段；实际快照中所选设备的参数全部展开，例如 `joystick` 的 8 个参数都会写出。

```toml
[session]
schema_version = 1
kind = "session"
id = "20261201-140000"
paradigm = "web_grid"
data_dir = "C:/lab/data/sub-01/ses-20261201-140000"
created_utc = "2026-12-01T06:00:00Z"
python_version = "3.11.9"
psychopy_version = "2026.2.5"
platform = "Windows-11-10.0.26300-SP0"

[session.code]
commit = "ec2ef21…"
branch = "dev"
dirty = false

[config]
subject = "sub-01"
seed = 20261107
input = "joystick"
reward = "serial"
reward_magnitude = 50.0

[config.input_devices.joystick]
port = "COM4"
baud = 9600
feedback_duration = 2.0

[config.reward_devices.serial]
port = "COM9"
baud = 38400
pin = 13
```

| 表 | 内容 |
| --- | --- |
| `[session]` | `kind = "session"` 表示会话快照，`kind = "export"` 表示导出的完整配置（没有 `id` 和 `data_dir`）。另含范式、会话目录的绝对路径、生成时间、Python/PsychoPy 版本和平台。`[session.code]` 记录 commit、分支和工作区状态；重跑生成的快照另有 `[session.replay_of]`（见 8.5） |
| `[config]` | 除 `BOOTSTRAP` 作用域（`dashboard*`）外的全部生效值。每个设备族的所选设备完整展开；未选设备保留显式配置 |

### 6.3 编码与写入

1. **编码器。** 引入 `tomli-w`，替换 `_toml_value`。`tomli-w`（1.2.0）把所有嵌套映射都写成独立的表，不能输出内联表，因此来源用字符串表示（见 6.2），避免每个字段各占一个表头。写出前把 `Path` 和只读映射转换为字符串和普通字典。配置字段不允许为 `None`；未知的可选元数据直接省略。值无法编码时，报错并指出字段路径。
2. **自检。** 每次写出后用 `tomllib` 读回，逐字段比较类型和值，不一致时报错。
3. **原子写入。** 先在同一目录写临时文件，成功后用 `os.replace` 替换目标文件。

## 7. 会话启动与运行中变化

### 7.1 启动顺序

`app/session.py` 中的 `start_session(resolved, monitor)` 由 CLI 和面板共用（面板通过现有的 `serve(run)` 回调进入 `app`，不违反“`panel` 不导入 `app`”的分层规则）：

1. 执行 `require_clean_git` 检查。失败时不创建会话目录。
2. 分配会话目录与 ID。目录 `ses-X` 已存在时改用 `ses-X-2`，会话 ID 同步改为 `X-2`，CSV 中的 `session_id` 使用同一值。
3. 原子写入 `session-config.toml`。
4. 写入 `code_version.json`（工作区不干净时另写 `code.diff`），挂载 `session.log`，打开各 CSV。
5. 调用 `monitor.session_started(recorder)`。这是 `core/monitor.py` 中监视协议新增的钩子；面板在这里打开 LSL 状态流，取代现在 `Station._begin_run` 在录制器创建前打开发布器的做法。（后续变更：这个钩子已拆成三步启动 `session_locked` → `wait_step("streams")` / `streams_opened` → `wait_step("paradigm")`，每一步都由操作员在面板上确认；状态流在第 ② 步打开，打不开时运行失败。见 `docs/run-startup-gates.md`。）
6. 调用 `paradigm.run(config, recorder, monitor)`。窗口、输入设备和奖励设备仍由范式运行器打开，打开顺序不变；运行器内部不再调用 `resolve_reward_config`。

范式运行器按阶段上报：打开窗口后写入 `window_opened`（`presentation` 不能导入 `recording`，因此由运行器写，不由窗口模块写）；任一组件打开失败时写入 `startup_failed`，`detail` 记录阶段（`window`、`input`、`reward`）和错误。两个运行器通过 `recording` 中的同一个辅助函数完成这两件事。步骤 3 之后发生的失败都保留快照；失败发生在步骤 4 打开 `events.csv` 之前时，只写日志。

### 7.2 运行中变化

启动快照只记录启动时请求的值，会话开始后不再改写。运行中的实际情况写入事件：

- 窗口打开后写入 `window_opened` 事件，`detail` 包含实际像素尺寸和屏幕编号。
- 运行中通过面板开关 LSL 状态流时写入事件，`detail` 记录修改前后的值和应用结果。（后续变更：运行中开关已删除，这个事件 `lsl_state_changed` 也随之删除；启动的三个步骤改为写入 `session_locked`、`streams_opened`、`paradigm_entered`。）

### 7.3 其他输出文件

- `config.json`：删除，由 `session-config.toml` 取代。分析脚本通过 `load_session_config(path)` 读取快照。
- `summary.json`：不再嵌入配置，改为记录 `config_file = "session-config.toml"` 和该文件的 `sha256`。
- `rewards.csv` 中的 `unit` 列继续由奖励设备的能力声明填写。

## 8. 入口：命令行与面板

### 8.1 子命令

| 子命令 | 用途 | 参数 |
| --- | --- | --- |
| `run`（省略子命令时的默认值） | 普通启动 | `--paradigm`（仅 `bcimi`）、`--config`、`--device-config`、全部配置参数、`--run-now`、`--debug`、`--log-file` |
| `replay FILE` | 按快照重跑 | 只有 `HOST` 与 `ARCHIVE` 类别的配置参数，以及 `--require-same-code`、`--run-now`、`--debug`、`--log-file` |
| `export --to DIR` | 解析参数后导出，不运行 | 与 `run` 相同的配置输入；或 `--from FILE`，把一份会话配置文件拆分导出 |
| `preview PNG` | 渲染一帧用于视觉检查 | 与 `run` 相同的配置输入 |

`webgrid`、`centerout` 使用相同的子命令，只是固定了范式。`replay` 的 parser 只生成允许覆盖的参数，传入 `--rows`、`--config` 等参数时，argparse 直接报未知参数，不需要另写互斥检查。

parser 构建分两步：

- `run`、`export`、`preview` 先用探测 parser 读取 `--paradigm`（与现在的 `_preselect_paradigm` 相同），再为该范式构建完整的 parser。
- `replay` 先读取快照的 `[session].paradigm`，再构建只含 `HOST`、`ARCHIVE` 参数的 parser，因为范式也可能声明这两类字段。

省略子命令的判断规则：第一个参数不是子命令名，也不是 `-h`、`--help` 或 `--version` 时，在参数前插入 `run`。

### 8.2 保存

每次会话按 7.1 自动保存 `session-config.toml`，不需要用户操作。

### 8.3 导出

| 入口 | 用法 | 输出 |
| --- | --- | --- |
| CLI | `bcimi export [配置输入] --to DIR` | `experiment.toml`、`devices.toml` 和 `session-config.toml`（`kind = "export"`） |
| CLI | `bcimi export --from FILE --to DIR` | 把会话配置文件拆成实验文件和设备文件 |
| WebUI | “导出配置”按钮：`POST /api/config/export`，请求体与启动请求相同，参数 `format=experiment\|device\|session` | 当前草稿经解析、验证后，下载为 TOML |
| WebUI | 历史运行列表中的“下载配置”：`GET /api/runs/<id>/session-config` | 该次运行的快照 |

导出的实验文件和设备文件写出全部字段，不依赖当前版本的默认值。

### 8.4 导入

| 入口 | 文件 | 行为 |
| --- | --- | --- |
| CLI | 实验文件、设备文件 | `run` 的 `--config`、`--device-config` |
| CLI | 会话配置文件 | `replay`，按原条件重跑（见 8.5） |
| WebUI | 任意一类，自动识别：含 `[config]` 表的是会话配置文件；平铺文件的字段全部属于实验作用域时为实验文件，全部属于设备作用域时为设备文件；两类字段混合时报错 | 作为可编辑模板载入面板（见下文） |

WebUI 导入通过 `POST /api/config/import` 上传文件内容：

- 服务端把导入文件作为一层叠加到面板草稿上（见 5.4），用结果替换草稿，然后返回新的表单值、来源和被忽略的字段。导入的字段来源记为 `import`，`file` 记录文件名和 `sha256`。
- 草稿保存在服务端，所以启动时只需提交此后的修改，服务端仍能区分导入值和用户修改，并记录导入文件的哈希。`POST /api/config/reset` 撤销导入和全部修改。
- 实验文件和设备文件只覆盖文件中出现的字段；会话配置文件替换全部非 `BOOTSTRAP` 字段。
- `BOOTSTRAP` 字段在面板中不可修改，导入时忽略，并在响应中列出。
- 只接受上传的文件内容，不读取服务端路径；文件大小上限为 256 KB。与其他写操作一样，只读监控页面（`control = false`）不允许导入。
- 导入的值进入草稿后仍可修改，启动方式与普通启动相同。

### 8.5 按快照重跑

`bcimi replay <session-config.toml>`：

1. 检查 `[session].schema_version`，与当前版本不一致时报错。
2. 读取 `[session].paradigm`，进入对应范式。`webgrid`、`centerout` 收到其他范式的快照时报错。
3. 检查 `[config]` 的字段集：普通字段必须与当前范式完全一致；每个设备族所选设备的参数节必须完整；未选设备的参数节可以缺省或不完整，但其中的设备与参数必须已注册。缺少或多出字段都报错，并指出字段路径。随后执行 5.2 中的转换与验证。
4. 命令行覆盖的字段来源记为 `replay_override`，其余字段为 `replay`。
5. `session` 字段重置为空，即按当前时间生成新的会话 ID；需要指定时用 `--session`。这样原会话显式设置的标签不会被重复使用。新快照写入 `[session.replay_of]`，包含原会话 ID、原快照路径及其 `sha256`、原会话的 `[session.code]`。`kind = "export"` 的文件也可以重跑，此时 `replay_of` 中没有会话 ID。
6. 当前 commit 与原会话不同，或工作区不干净时，日志给出警告；加 `--require-same-code` 时拒绝启动。
7. 快照所在目录中有原会话的 `events.csv` 时，与其中 `window_opened` 事件记录的实际窗口尺寸对照，不同则给出警告（全屏时尺寸取决于显示器，会影响网格的像素大小和任务难度）。
8. 快照中 `dashboard = true` 时，面板以锁定模式打开：显示快照参数，只能启动和中止，导入与参数修改被禁用。锁定模式下，`/api/start` 的请求体必须为空，否则报错；（后续变更：运行中开关状态流的 `/api/lsl` 已删除，状态流只在启动步骤 ② 按锁定的配置打开。）`--run-now`、`--no-dashboard` 照常可用。

### 8.6 面板接口

| 接口 | 变化 |
| --- | --- |
| `GET /api/config` | 重新设计：`values`（普通字段）、`devices`（族 → 设备 → 参数）、`sources`（以字段路径为键）、`schema`（普通字段表单与设备族对话框）、`locked` |
| `POST /api/start` | 请求体为 `{ "values": {…}, "devices": {…} }`，只包含用户修改过的内容 |
| `POST /api/reward/test` | 请求体改为在草稿基础上的奖励设备修改；不再包含 `reward_unit` |
| `POST /api/reward/config/validate` | 改为 `POST /api/devices/validate`，按设备族校验对话框中的参数，两个设备族共用 |
| `POST /api/config/import`、`POST /api/config/reset`、`POST /api/config/export`、`GET /api/runs/<id>/session-config` | 新增 |
| `POST /api/reward/connect`、`/disconnect` | 删除；前端的 `connectReward` 本来已无调用方 |
| `POST /api/lsl` | 只在运行中有效，用于实时开关；空闲时调用返回错误（后续已删除，见 `docs/run-startup-gates.md`） |
| SSE 中的 `reward_device` | 显示当前运行（空闲时为草稿）所选奖励设备的参数 |

前端 `webui/web_grid` 和 `webui/center_out` 各有一份 store 与组件，接口变化需要两边同步修改，并重新构建 `static/`。`InputDevice.vue` 和 `RewardDevice.vue` 合并为一个按设备族 schema 渲染的对话框组件。

## 9. 破坏性变更清单

| 变更 | 旧 | 新 |
| --- | --- | --- |
| 输入设备参数 | 平铺的 `demo_speed`、`joystick_*`、`lsl_velocity_*` | `[input_devices.demo]`、`[input_devices.joystick]`、`[input_devices.lsl]`，参数名去掉前缀（`port`、`speed_factor`、`stream`、`stale_after` 等） |
| 奖励设备参数 | `reward_device_config = { serial = { reward_port = … } }` | `[reward_devices.serial]`，参数为 `port`、`baud`、`pin` |
| 奖励单位 | `reward_unit` 配置字段 | 删除；单位由所选设备决定 |
| web-grid 每个 block 的 trial 数 | `targets`，CLI 为 `--trials` 或 `--targets` | `trials`，与 center-out 一致 |
| CLI 模式 | `--screenshot`；重跑和导出无入口 | 子命令 `run`、`replay`、`export`、`preview` |
| CLI 布尔参数 | `--windowed`、`--show-cursor`、`--open-dashboard`/`--no-open-dashboard` | `--no-fullscreen`、`--no-hide-cursor`、`--dashboard-open`/`--no-dashboard-open` |
| CLI 中与字段名不同的参数 | `--angle-offset`（字段 `angle_offset_deg`） | `--angle-offset-deg` |
| CLI 设备参数 | `--joystick-port`、`--reward-port` 等 | `--input-joystick-port`、`--reward-serial-port` 等 |
| 类型检查 | 宽松 | 按 5.2 的规则严格检查；范围按 4.5 统一 |
| 会话输出 | `config.json`，`summary.json` 内嵌配置 | `session-config.toml`；`summary.json` 只记录快照文件名与哈希 |
| 面板接口 | 见 8.6 | 见 8.6 |
| `Paradigm` 协议 | 字段集合、表单条目、CLI 钩子 | `config_class` 与 `form_layout` |
| 设备注册 API | `DeviceConfigField`、`RewardCapabilities.config_fields`；输入源只注册实现类 | 两个设备族都用 `Param` 声明参数并提供纯校验函数 |

需要同步更新的仓库文件：

- 示例配置：`configs/*.toml`。`velocity_input.example.toml`、`reward.example.toml` 改为分节结构；`default.toml`、`center_out.example.toml` 删除 `reward_unit`；`default.toml` 中的 `targets` 改为 `trials`。
- 前端测试：`webui/*/e2e/fixtures/device.toml`；`webui/*/playwright.config.ts`（使用 `--windowed --no-open-dashboard`）；`webui/web_grid/e2e/run.spec.ts`、`bps.spec.ts`（使用 `targets`）；`webui/*/e2e/shell.spec.ts`（使用 `reward_unit`、`reward_device_config`）。
- 文档：README 中的参数与命令说明，`docs/center-out.md`、`docs/reward-redesign.md`、`docs/device-config-modules.md`、`docs/config-bundle-design.md`。
- 引用旧字段名、旧 CLI 参数和被删除 API（`BaseConfig.from_toml`/`from_dict`/`validate`、`coerce_params`、`DeviceConfigField`）的 Python 测试。

## 10. 实施阶段

每个阶段结束时全部测试通过，可以单独合并。

| 阶段 | 内容 | 删除 | 测试 |
| --- | --- | --- | --- |
| 0. 金样 | 改动前提交金样文件：当前生成的 parser 参数集合、两个范式的表单 JSON、奖励设备 schema JSON、作用域集合 | — | 金样测试，此时应全部通过 |
| 1. 字段声明 | 新增 `core/params.py`；三个配置类与奖励设备参数改用 `Param`；范式改用 `form_layout`；parser、表单 JSON、作用域集合改为生成。本阶段不改变外部行为：为复现金样，暂时保留 `legacy_cli`（`--windowed`、`--show-cursor`、`--open-dashboard`、`--trials`/`--targets`、`--angle-offset`、`--reward-port` 等现有写法）和表单的 `dialog` 键，二者在阶段 3 删除 | `settings.py` 中的字段集合、`_BASE_OVERRIDES`、`_FORM`、范式 `FORM_FIELDS`/`FORM_GROUPS`、`add_cli_arguments`、`cli_overrides`、`DeviceConfigField` | 阶段 0 的金样不变 |
| 2. 类型与编码 | 在 `core/params.py` 中实现 5.2 的类型转换与单字段检查；现有入口（`read_config_table`、`coerce_params`、parser）改为调用它，`BaseConfig.validate()` 也先执行它，使直接构造配置再调用 `validate()` 的测试继续有效；统一范围（4.5）；用 `tomli-w` 编码，并在写出后读回自检 | `coerce_params` 中的类型转换、`_toml_value`、`validate_experiment` 中的单字段检查 | 由声明自动生成逐字段测试：合法值在三个入口结果一致，非法类型在三个入口都报错，每个字段的 TOML 往返不变 |
| 3. 结构、解析器与面板接口 | 新增 `core/devices.py`、`DeviceFamilies` 与 `core/config_resolve.py`；输入设备改为设备族，输入源注册参数、选项构造函数、标签与摘要，并替换 4.2 列出的写死代码；完成第 9 节中的改名与删除；CLI 改为子命令（`run`、`preview`），参数按 4.3 机械生成；`ResolvedConfig` 贯穿调用链；运行器与 `RewardSystem` 不再重复解析；面板改用草稿（5.4），接口按 8.6 修改；同步修改两套前端、e2e 配置与 spec、示例配置 | `legacy_cli`、`dialog` 键、平铺的输入设备字段、`reward_device_config`、`reward_unit`、`_INPUT_MODES`、`load_config_resolved` 与 `Station.start` 中的合并逻辑、`coerce_params`、`BaseConfig.from_toml`/`from_dict`/`validate`、运行器中的 `resolve_reward_config` 调用、`sources`/`config_files` 参数、面板串口状态与 `/api/reward/connect`、`/disconnect` | 更新金样并人工逐项审阅差异；使用已删除 API 的测试改为通过解析器构造配置；CLI 与 WebUI 相同输入得到相同配置；草稿跨运行与导入保留来源；“只注册即可增加一种输入方式”；两套前端 e2e 通过 |
| 4. 会话与快照 | 新增 `app/session.py` 与监视协议的 `session_started` 钩子；写入快照并提供 `load_session_config`；会话 ID 与目录名对齐；运行器按阶段写入 `window_opened`、`startup_failed`；LSL 状态流改在钩子中打开，并记录运行中的变化（后续改为三步启动，运行中开关已删除）；调整 `summary.json` | `config.json`、`cli._run` 中的启动代码、`Station._begin_run` 中打开状态流的代码 | 启动顺序（模拟组件记录打开时刻）；失败阶段；快照读回 |
| 5. 导入导出与重跑 | 子命令 `replay`、`export` 与 `--require-same-code`；面板的导入、重置、导出、历史下载接口与界面；锁定模式 | — | 第 11 节中与导入、导出、重跑相关的用例；两套前端的 e2e 测试 |
| 6. 文档 | 更新第 9 节列出的文档 | 文档中关于 `config.json` 和旧参数名的描述 | — |

阶段 1 是纯重构，用金样锁定行为；破坏性变更集中在阶段 3。字段结构、CLI、面板接口和前端在阶段 3 一起修改：如果分开，就需要先为旧面板接口写一套过渡代码，前端也要改两次。阶段 3 的改动最大，可以在分支上分多次提交完成，但应作为一个整体合并。

## 11. 验收用例

| 场景 | 验收结果 |
| --- | --- |
| 新增一个范式字段 | 只修改配置类一处，CLI 参数、表单、作用域和检查自动生效 |
| 新增一种带私有参数的输入方式 | 只在 `velocity_inputs` 中注册；CLI 参数、表单对话框、设备文件分节和快照自动包含它；分层测试仍然通过 |
| TOML、CLI、WebUI 分别给布尔、整数和种子字段传入 `"false"`、`3.7`、`"abc"` | 三个入口都报错，错误中包含字段路径和来源 |
| CLI 或 TOML 传入超出声明范围的值 | 与 WebUI 一样被拒绝 |
| 字段值含换行、引号、反斜杠或 Windows 路径 | 快照往返后，逐字段的类型和值不变 |
| CLI 与 WebUI 使用相同参数启动 `web_grid` 和 `center_out` | `[config]` 逐字段一致；模拟设备收到的参数与快照一致 |
| 串口全用默认值，或设备 TOML 与显式 CLI 混合 | 串口参数全部保存；只有被覆盖的字段来源改变 |
| `run --reward test --reward-serial-port COM9`，随后在 WebUI 选择串口 | 采用 `COM9`，来源为 `cli` |
| 实验 TOML 设 `reward_magnitude = 50`，CLI 改为 `--reward off` | 正常启动，强度保留 50 且不做范围检查 |
| 面板运行一次后再次启动，期间未修改任何字段 | 第二次的 `[config]` 与第一次一致，各字段来源也一致，不会被还原为进程启动时的值 |
| 面板导入文件后刷新页面，再启动 | 导入的值与 `import` 来源仍然有效 |
| 新增的输入方式出现在说明画面和日志中 | 使用其注册的标签与摘要，不出现 `KeyError` |
| 实验 TOML 设 `reward_magnitude = 80`，CLI 改为 `--reward test` | 保留 80；换成范围不包含 80 的设备时报错，并给出该设备的范围 |
| 普通 TOML 含未知字段、设备文件中有重复字段路径、面板修改启动字段 | 给出具体的文件或字段错误，配置未进入会话 |
| 面板中设置的串口和 LSL 状态流 | 与快照中记录的值一致 |
| 会话目录重名 | 目录名、`[session].id` 与 CSV 中的 `session_id` 一致 |
| `export` 导出后，用导出的实验文件和设备文件普通启动 | `[config]` 与导出时一致 |
| 在 WebUI 导入会话配置文件，修改一个字段后启动 | 未修改字段的来源为 `import`，修改的字段为 `webui`；启动字段被忽略并给出提示 |
| 移走原实验和设备 TOML，仅用会话快照重跑 | 组件收到相同的启动参数；新会话有新 ID，并能追溯原会话 |
| 原会话用 `--session S1` 启动，按其快照重跑 | 新会话 ID 为新的时间戳，不是 `S1` 或 `S1-2` |
| `replay` 时用 `--reward-serial-port` 换串口、`--subject` 换被试 | 只有这两个字段的来源为 `replay_override`，其余为 `replay` |
| `replay` 时传入 `--rows` 或 `--config` | argparse 报未知参数，未打开窗口或硬件 |
| 快照的 `schema_version` 不一致、缺少字段或多出字段 | 报错并指出字段路径，未打开窗口或硬件 |
| 当前 commit 与原会话不同 | 日志警告；加 `--require-same-code` 时拒绝启动 |
| 重跑时开启面板 | 面板锁定：参数、设备设置和导入不可用，仍可启动和中止 |
| 设备打开失败，或运行中开关 LSL 状态流 | 快照仍可读取；失败阶段、实际窗口尺寸和设置变化都记录在会话事件中（后续变更：运行中开关状态流已删除；状态流在启动步骤 ② 打开，打不开时运行失败，记为 `startup_failed`，`stage=lsl_state`） |

## 12. 实施记录

实施时与上文的差异：

- **一次完成，未走阶段 0/1 的过渡。** 破坏性变更与结构重构一起完成，没有实现临时的 `legacy_cli` 和金样文件；行为由重写后的测试覆盖（584 个测试）。
- **监视钩子传入录制器。** `session_started(recorder)` 而不是 `data_dir`：面板需要录制器来写 `lsl_state_changed` 事件（该事件后来随运行中开关一起删除）。录制器的写入加了锁，因为面板线程与渲染循环会同时写 `events.csv`。
- **事件时钟统一。** 录制器持有 `clock`，运行器在开窗前把它设为 PsychoPy 时钟（后续变更：改为在锁定会话时、写第一个事件之前设置，见 `app/session.py` 的 `lock_session`，启动步骤的事件因此也在同一时钟上）；`window_opened`、`startup_failed` 与（已删除的）`lsl_state_changed` 都用它，与试次事件的 `monotonic_s` 处于同一时间基准。
- **串口名不做静默去空格。** `serial_port` 类型拒绝首尾空白，保证快照中的端口就是后端打开的端口。
- **会话文件的识别。** `session` 也是普通字段（会话标签），所以按是否存在 `[session]` / `[config]` 表来识别会话配置文件。
- **重复启动。** 面板在已有排队请求时拒绝新的启动请求，避免连点两次排进两个会话。
- **快照不含启动参数。** `dashboard*`（`BOOTSTRAP` 作用域）只决定操作员如何控制面板，不写入快照；重跑时由当次命令或默认值决定，避免把采集时的 `--dashboard-host 0.0.0.0` 带到另一台机器上。
- **快照只存值。** `session-config.toml` 只用于复现，只保留 `[session]` 与 `[config]`。逐字段来源和输入文件信息（`[sources]`、`[source_files]`）不再写入快照，只在内存中供面板的来源标签使用（见 6.2）。
- **旧文档。** `docs/device-config-modules.md`、`docs/config-bundle-design.md`、`docs/reward-redesign.md` 保留为历史记录，开头注明以本方案为准。
