# 配置导入/导出与架构信息方案（草案 v2）

> 2026-12 更新：参数管理已按 [参数管理系统重构方案](parameter-system-refactor.md) 重写。本文中关于快照格式、导入导出与 `config.json`的内容是历史设计记录，以新方案和 README 为准。

> 状态：设计方案 v2（关键决策已定），尚未实现
> 基线：`dev`（`b891f3a`）
> 关联：`docs/reward-redesign.md`
> 参考：`origin/feat/config-export-zip`（旧包结构、仅导出，不能直接合并）
> 决策汇总：§12；下一步：§13

## 1. 结论

配置导入/导出不能只做一个“下载 config.toml”的按钮。现有架构把配置分成 experiment / bootstrap / device 三类，并且有逐字段来源；导出/导入必须保持这个划分，否则会破坏 `--config` / `--device-config` 的互斥约束和来源审计。

建议引入三个明确产物：

| 产物 | 内容 | 用途 | 是否可入库 |
| --- | --- | --- | --- |
| **场景（scenario）** | 只含 experiment 字段的平铺 TOML（可只写与默认值不同的键） | 实验协议/场景共享、WebUI 预设 | ✅ |
| **设备 profile** | 只含 device 字段的平铺 TOML（按模块拆分） | 本机/同型设备接线 | ⚠️ 仅示例入库，实际端口本机维护 |
| **完整配置包（bundle）** | manifest + config.toml + device/*.toml + snapshot.json + README | 跨机器迁移、审计、复现 | ✅（注意端口等本机信息） |

导入默认只作用于 **WebUI 表单草稿**，不自动启动、不直接改写启动配置；确认后来源标记为 `import`，可追溯到包内文件。

## 2. 为什么不是单一配置文件

- 当前 CLI 明确区分 `--config`（experiment/bootstrap）和 `--device-config`（device）；一个混合文件会被现有校验拒绝。
- 设备配置按模块维护（速度输入、奖励、LSL 输出），需要拆成多个文件。
- “架构信息”（范式、字段作用域、设备模块、版本、能力）不是配置值，不能塞进平铺 TOML；放在 ZIP 的 `manifest.json`。
- 完整包需要同时表达“值、来源、版本、结构”，单 TOML 不够。

## 3. 包格式

```text
webgrid-config-sub-07-20261123-164500.zip
└── webgrid-config-sub-07-20261123-164500/
    ├── manifest.json
    ├── config.toml
    ├── device/
    │   ├── velocity_input.toml
    │   ├── reward.toml
    │   └── lsl_outputs.toml
    ├── snapshot.json
    └── README.md
```

- `config.toml`：完整 experiment + bootstrap 值（平铺），可直接作为 `--config`。
- `device/*.toml`：按 `DEVICE_MODULES` 拆分的 device 值，可直接作为 `--device-config`。
- `snapshot.json`：全部字段 + 逐字段来源 + 文件来源 + 版本信息，用于审计；与 `SessionRecorder` 的 `config.json` 共用同一 schema。
- `README.md`：文件说明、命令行示例、来源注释说明、注意事项。
- 所有 TOML 保持平铺；结构化/元信息只出现在 JSON 中。

### 3.1 manifest.json

```json
{
  "schema": "bcimi.config-bundle/1",
  "config_schema": "bcimi.config/1",
  "exported_utc": "2026-11-23T08:45:00.000Z",
  "app": {
    "version": "0.1.0",
    "git_commit": "b891f3a",
    "dirty": false
  },
  "runtime": {
    "python": "3.11.9",
    "psychopy": "2026.2.5",
    "platform": "Windows-11-..."
  },
  "paradigm": {
    "name": "web_grid",
    "title": "BCI Web-Grid",
    "command": "webgrid"
  },
  "identity": {
    "subject": "sub-07",
    "session": ""
  },
  "documents": [
    {"path": "config.toml", "role": "experiment", "sha256": "..."},
    {"path": "device/velocity_input.toml", "role": "device", "module": "velocity_input", "sha256": "..."},
    {"path": "device/reward.toml", "role": "device", "module": "reward", "sha256": "..."},
    {"path": "device/lsl_outputs.toml", "role": "device", "module": "lsl_outputs", "sha256": "..."},
    {"path": "snapshot.json", "role": "snapshot", "sha256": "..."}
  ],
  "field_scopes": {
    "subject": "experiment",
    "dashboard_port": "bootstrap",
    "joystick_port": "device"
  },
  "device_modules": {
    "velocity_input": ["demo_speed", "joystick_port", "..."],
    "reward": ["reward_pin", "reward_port", "reward_baud"],
    "lsl_outputs": ["lsl_state", "lsl_state_stream", "lsl_state_rate"]
  },
  "capabilities": {
    "reward_backends": ["serial", "test", "off"],
    "reward_units": ["pulse_ms"]
  }
}
```

架构信息只放稳定、可验证的元数据：

- 范式名/命令：导入时校验目标范式是否一致；
- `field_scopes` / `device_modules`：工具无需 import 代码就能拆分/校验字段；
- 文档角色与 SHA-256：完整性检查；
- app/runtime 版本：兼容性判断与审计；
- capabilities：导入时校验目标是否支持奖励后端/单位（对接 `docs/reward-redesign.md`）；
- 不包含代码路径、对象结构、环境变量、密钥。

## 4. 字段划分与 `DEVICE_MODULES`

当前 `core/settings.py` 只有 `DEVICE_FIELDS`，没有模块划分；导出时无法把 device 字段稳定拆成多个文件。先补：

```python
DEVICE_MODULES: dict[str, frozenset[str]] = {
    "velocity_input": frozenset({...}),
    "reward": frozenset({...}),
    "lsl_outputs": frozenset({...}),
}
```

约束：

- `DEVICE_MODULES` 各项互不重叠；
- 并集严格等于 `DEVICE_FIELDS`；
- 每次新增/移动设备字段必须同步更新，测试断言。

奖励重构后的 `reward` 模块只包含 `reward_pin` / `reward_port` / `reward_baud`；`reward`、`reward_policy`、`reward_ratio`、`reward_magnitude`、`reward_unit` 属于 experiment，出现在 `config.toml`。

### 4.1 目标模块划分（奖励重构后）

| 模块 | 字段 |
| --- | --- |
| `velocity_input` | `demo_speed`、`joystick_port`、`joystick_baud`、`joystick_address`、`joystick_speed`、`joystick_speed_factor`、`joystick_invert_x`、`joystick_invert_y`、`joystick_stale_after`、`lsl_velocity_stream`、`lsl_velocity_type`、`lsl_velocity_timeout`、`lsl_velocity_stale_after` |
| `reward` | `reward_pin`、`reward_port`、`reward_baud` |
| `lsl_outputs` | `lsl_state`、`lsl_state_stream`、`lsl_state_rate` |

约定：

- 三个模块的并集严格等于 `DEVICE_FIELDS`，两两不重叠；
- `DEVICE_MODULES` 由 `Paradigm` 暴露（默认用共享划分），允许范式追加自己的设备字段；
- 任何新增/移动设备字段必须同时更新划分和测试。

> 注意：`docs/device-config-modules.md` 描述的是另一个分支（含 `--lab-config`/`--reward-config`），当前 dev 并未实现；文档与代码存在漂移，导出/导入应以当前 dev 的 `settings.py` 为准，并顺手校正文档。

## 5. 导出

### 5.1 模式

- **完整包**：默认，包含 config + 全部 device 模块 + snapshot + manifest + README。
- **场景**：只导出 experiment TOML，默认只写与代码默认值不同的字段，便于 git 管理和审阅。
- **设备 profile**：只导出 device 模块（可只选一个模块），供同型机器使用；文件名和 README 标注“本机/设备相关”。
- **快照**：只导出 snapshot.json，用于审计/脚本读取。

### 5.2 语义

- 导出的是 **WebUI 当前表单值**（含用户尚未启动的修改），不是只导出启动时的 base config。
- 导出前用 `coerce_params`/`validate()` 校验；非法表单拒绝导出并返回字段错误，避免生成不可用包。
- 来源写入注释（`# source: webui (file)`）和 snapshot；注释不参与解析。
- 面板必须处于空闲状态；运行中参数被锁定，导出意义不完整。
- 在内存中生成 ZIP，不写控制台机器磁盘；文件名使用 sanitized `subject`/时间戳。
- 导出包包含端口等本机信息，UI 明确提示“分享前检查设备配置”。

### 5.3 导出模式对照

| 模式 | 下载 | 内容 | 典型用途 |
| --- | --- | --- | --- |
| `bundle`（默认） | ZIP | manifest + `config.toml` + `device/*.toml` + snapshot + README | 跨机器复现、审计 |
| `scenario` | 单个 TOML | 只含 experiment 字段，只写与默认值不同的键 | 入库、共享实验协议 |
| `device` | ZIP | manifest + 选中的 `device/*.toml` + README | 同型设备/新机器接线 |
| `snapshot` | JSON | 全量字段 + 来源 + 版本 | 审计、脚本读取 |

- `scenario` 文件带 `# schema:`/`# paradigm:` 注释，便于人读，但解析不依赖注释。
- `device` 模式支持 `module=velocity_input|reward|lsl_outputs`；不传则导出全部模块。
- 只有 `bundle` 保证“解压后可按 README 直接跑”。

## 6. 导入

### 6.1 流程

```text
选择文件
  → 解析 ZIP/TOML（内存）
  → 校验 manifest / schema / paradigm / 文档哈希
  → 按角色读取 TOML，校验 scope、未知键、模块归属
  → 以启动配置 base_config 为基线，应用包内文件
  → coerce_params + validate()
  → 返回预览：候选值、来源、diff、警告、错误
  → 用户确认后整体替换表单（source=import）
  → 不自动启动；点“启动实验”才运行
```

**导入是“加载一套配置”，不是“在当前表单上打补丁”**：

- 基线是面板启动时的 `base_config`（来自 `--config`/`--device-config`/CLI）；
- 包内 experiment 文件覆盖实验字段；包内 device 模块覆盖设备字段；
- 包里没有的字段回到 base 值，不保留当前表单里的临时修改；
- 这样导入结果可预测、可校验，也不会把上一位被试的临时改动带进来。

```text
candidate = base_config
candidate ← 导入的 experiment 文档
candidate ← 导入的 device 文档（仅当用户勾选“同时应用设备配置”）
candidate.validate()
```

### 6.2 规则

- **范式不一致**：拒绝导入（不能把 web_grid 的 `rows` 导入 center_out）。
- **schema 不兼容**：拒绝；同 major 的旧版本可走迁移映射。
- **未知键、类型错误、跨字段校验失败**：400 + 字段级错误，整包不应用。
- **bootstrap 字段**（`dashboard_*`）：可预览，但不能热应用；提示“需重启控制台”，忽略导入值。
- **device 字段**：默认 **不应用**；UI 提供“同时应用设备配置”复选框（默认关），勾选后才覆盖；提示来自其他机器，串口需核对。
- **缺失字段/文档**：回到 `base_config` 的值；完整包缺少 `config.toml` 则拒绝。
- **snapshot**：仅审计，不作为首选导入来源；若只提供 snapshot，按全量值导入并标记来源。
- **来源**：新增 `SOURCE_IMPORT = "import"`；`config_files` 记录包内路径；WebUI 徽标显示“导入”；recorder 的 `config.json` 保留。
- **导入结果整体替换表单**：不做部分应用；应用后 source 为 `import` 的字段可单独查看；点“重置为启动配置”回到 base。


### 6.3 安全

- ZIP 只允许已知相对路径；拒绝绝对路径、`..`、符号链接、嵌套压缩包。
- 限制文件数/总大小/单文件大小，防 zip bomb。
- 只解析 TOML/JSON，不执行任何包内代码。
- 导入只在空闲状态；不写服务器磁盘（或写入临时目录后立即清理，推荐纯内存）。
- 错误信息不泄露本机路径以外的敏感信息。

### 6.4 裸 TOML、哈希与版本

**裸 TOML**（不带 manifest）也要能用，按键集合推断角色：

| 键集合 | 推断 |
| --- | --- |
| 全部属于 `CONFIG_FILE_FIELDS` | 场景（experiment/bootstrap） |
| 全部属于 `DEVICE_FIELDS` | 设备 profile；按 `DEVICE_MODULES` 推断模块 |
| 混合 experiment + device | 拒绝：提示拆成 `--config` + `--device-config` |
| 空文件 / 含未知键 | 拒绝 |

- 裸 ZIP 不带 manifest：v1 拒绝并提示“缺少 manifest.json”；裸 TOML 已覆盖单文件分享。
- 纯 device TOML 导入时，UI 自动勾选“同时应用设备配置”；否则候选值等于 base，导入没有效果。
- 上传格式按内容嗅探：ZIP magic `PK\x03\x04` 视为 ZIP，其余按 UTF-8 TOML 解析；`Content-Type` 只作提示。
- 哈希（SHA-256）用于完整性和审计，**不阻止导入**：用户可能手工改过包内 TOML，哈希不匹配只给 warning；schema/scope/类型/跨字段错误才阻止。
- 裸 TOML 没有 manifest：按 legacy 处理，给出 warning；ZIP 没有 manifest 则拒绝；范式无法推断时拒绝。
- `CONFIG_SCHEMA` 在字段集合/作用域/模块划分变化时递增；`BUNDLE_SCHEMA` 在包结构或 manifest 结构变化时递增。
- 导入同 major：直接接受；旧 minor：走迁移函数（例如 `reward_duration_ms` → `reward_magnitude`）；未知 major：拒绝并给出版本提示。

### 6.5 错误分类

| HTTP | 场景 |
| --- | --- |
| 400 | TOML/JSON 解析失败、schema/范式不匹配、未知键、scope 违例、类型/跨字段校验失败 |
| 403 | 页面为只读监控（`control=false`）时尝试导入 |
| 409 | 面板正在运行，导入/导出被锁定 |
| 413 | 上传超过大小限制 |
| 415 | 不支持的格式（非 ZIP/TOML） |

错误响应统一为：

```json
{
  "ok": false,
  "errors": [
    {"file": "config.toml", "field": "dwell_time", "message": "dwell_time 必须 > 0"}
  ]
}
```

## 7. 代码修改清单

### 7.1 API 契约

```text
GET /api/config/export?mode=bundle|scenario|device|snapshot&module=...&include_device=1
  → 200 application/zip（bundle/device）、text/plain（scenario）或 application/json（snapshot）
  → 409 运行中

POST /api/config/import?include_device=0
  Content-Type: application/zip | text/plain
  body: 原始文件字节（不做 multipart，避免额外解析）
  → 200 预览 JSON
  → 400 / 403 / 409 / 413 / 415
```

导入是**无状态**的：服务端只返回候选配置，不修改任何状态；前端确认后才整体替换表单。

预览响应：

```json
{
  "ok": true,
  "mode": "bundle",
  "manifest": {"schema": "bcimi.config-bundle/1", "paradigm": {"name": "web_grid"}},
  "values": {"subject": "sub-07", "dwell_time": 0.3, "...": "..."},
  "sources": {"subject": "import", "dwell_time": "import", "output_dir": "config"},
  "source_files": {"subject": "config.toml", "dwell_time": "config.toml"},
  "warnings": [
    "device/velocity_input.toml 来自另一台机器，串口需核对",
    "dashboard_port 需要重启控制台，已忽略"
  ],
  "errors": []
}
```

- `values/sources/source_files` 是**完整候选结果**（含未导入、回到 base 的字段），前端可整体替换；
- `diff` 由前端用当前表单与候选值计算，避免服务端需要知道页面状态；
- `sources` 对导入字段为 `import`，未导入字段保持 base 的来源（`default/config/device/cli`）；
- 只提供 snapshot 时，`source_files` 指向 `snapshot.json`。

### 7.2 WebUI 交互

- 参数面板底部新增两个按钮：`导出配置…`、`导入配置…`；运行中禁用。
- 导出对话框：模式（完整包/场景/设备 profile/快照）、是否包含设备配置、是否匿名化 `subject`；确认后浏览器下载。
- 导入对话框：选择 ZIP/TOML → 上传 → 预览：
  - 按 group 展示字段、当前值、导入值、scope、来源文件；
  - “同时应用设备配置”复选框，默认关；
  - 警告区显示设备/启动项/版本提示；
  - `应用` 整体替换表单并标记 `import`；`取消` 不改变任何状态。
- 应用后不自动启动；页面顶部提示“已导入，点启动实验运行”。
- 来源徽标新增 `导入`（tooltip 显示包内文件）；`重置为启动配置` 仍回到 base。
- 后端只做解析/校验/预览；表单状态仍在浏览器，避免服务端保存未确认的配置。

### 7.3 代码清单

| 文件 | 修改 |
| --- | --- |
| `core/settings.py` | 新增 `DEVICE_MODULES`、`SOURCE_IMPORT`、`BUNDLE_SCHEMA`/`CONFIG_SCHEMA` 常量；测试断言分区 |
| `core/config.py` | `to_toml(..., comments=...)`、`toml_document()`；`config_schema_info()`；旧键迁移错误 |
| `recording/recorder.py` | 统一 `config.json` snapshot schema，导出包复用同一构造函数 |
| `panel/export.py`（新） | 纯函数构建 ZIP（manifest、config、device、snapshot、README）；内存生成 |
| `panel/import_.py`（新） | 解析/校验/预览；返回 values/sources/source_files/warnings/errors |
| `panel/server.py` | `GET /api/config/export`、`POST /api/config/import`（原始 body，按 magic 识别 ZIP/TOML） |
| `panel/state.py` | 导出/导入入口；空闲检查；不启动、不写盘 |
| `panel/schema.py` | 导入后表单字段/来源；bootstrap 处理 |
| `webui/*/src` | 导出菜单/按钮、导入文件选择 + 预览 diff + 应用/取消；source 标签“导入”；重建两个 bundle |
| `app/cli_args.py` | 可选：`--export-config`/`--import-config`；首期可不做，WebUI 优先 |
| `README.md` / `docs/*` | 包格式、导入规则、安全提示、迁移说明 |
| `tests/` | 导出结构/哈希、导入校验/预览/来源、zip 安全、范式/版本不匹配、e2e |

## 8. 与奖励重构方案的关系

顺序很重要：**先把字段作用域定稿，再冻结 bundle schema v1**。

1. 奖励重构思定后：
   - `reward` / policy / ratio / magnitude / unit → experiment；
   - `reward_pin` / port / baud → device；
   - `DEVICE_MODULES["reward"]` 只剩编码/接线字段。
2. bundle 的 `config.toml` 含奖励协议；`device/reward.toml` 只含编码/接线。
3. manifest `capabilities.reward_units/backends` 让导入判断目标是否支持该协议。
4. snapshot/recorder 记录 `reward_magnitude`/`reward_unit`，导入导出后语义不丢失。
5. 场景导出只带奖励协议；设备 profile 导入时提示核对本机后端。

如果先做导入/导出、后做奖励字段迁移，bundle schema 会被迫升级一次；建议调整顺序：奖励字段/记录模型 → 配置 schema → 导出/导入。

## 9. 旧分支评估

`origin/feat/config-export-zip` 已经实现了“导出 ZIP”（commit `e79a3ec` 等），可借鉴：

- ZIP 结构、README、source 注释、in-memory 生成、空闲检查；
- `DEVICE_MODULES` 分区思想；
- `config.json` snapshot。

但不能直接合并：

- 路径是旧包结构 `src/web_grid_paradigm/...`、`webui/src`，当前 dev 是 `src/bci_mi_paradigm/...` + 每范式 WebUI；
- 字段已变化（如 `joystick_stream_mode`、`joystick_deadzone` 在当前 dev 不存在）；
- 只有导出，没有导入、manifest、版本/范式校验、来源 `import`。

结论：**移植设计，不 cherry-pick**。

## 10. 路线图

| 阶段 | 内容 | 依赖 |
| --- | --- | --- |
| A | 奖励字段/作用域 + `RewardSystem`/记录字段（`docs/reward-redesign.md` Phase 1–3）；`DEVICE_MODULES`；`CONFIG_SCHEMA`；snapshot 统一 | 奖励方案 |
| B | 导出：完整包 + 场景 + 设备 profile + snapshot；WebUI 导出对话框 | A |
| C | 导入：解析/校验/预览/整体替换表单；`SOURCE_IMPORT`；安全测试 | B |
| D | 场景预设下拉、保存为场景；复用 import/export | B/C |
| E | README/文档、两个 WebUI bundle、e2e、迁移说明 | C/D |

建议实际排期：

1. 先合并奖励字段迁移（避免导出 schema 立刻升级）；
2. 再做 `DEVICE_MODULES` + `CONFIG_SCHEMA` + snapshot（纯后端，可单测）；
3. 导出先行（风险低，立即有用）；
4. 导入随后（预览/校验/安全是主要工作量）；
5. 最后做 WebUI 场景预设和 e2e。

## 11. 测试与验收

- 导出包结构、manifest 哈希、TOML 可被 CLI 直接消费；
- 导出内容等于当前表单值，来源正确；
- 导入合法包 → 预览 → 整体替换表单 → 来源 `import` → 启动 → `config.json` 记录；
- 导入后未包含字段回到 base，不保留临时修改；
- 错误路径：范式不匹配、schema 不匹配、未知键、device 键混入 config、类型错误、跨字段失败、zip 路径穿越/zip bomb、bootstrap 热应用、只读页面导入、运行中导入/导出；
- 哈希不匹配只 warning、不阻止；未知 major 阻止；
- 裸 TOML 自动推断角色；混合键拒绝；
- 导入不自动启动、不改写启动配置、服务端不写盘；
- 两个范式/两个 WebUI 的导出下载与导入预览 e2e；
- 全量 pytest + Playwright。

测试夹具建议放在 `tests/fixtures/config_bundle/`：

| 夹具 | 用途 |
| --- | --- |
| `valid_bundle.zip` | 正常完整包 |
| `scenario_partial.toml` | 部分场景导入 |
| `device_reward.toml` | 设备 profile |
| `legacy_schema.zip` | 旧 minor 迁移 |
| `wrong_paradigm.zip` | 范式不匹配 |
| `mixed_keys.toml` | experiment+device 混写拒绝 |
| `traversal.zip` / `zip_bomb.zip` | 安全 |
| `hash_mismatch.zip` | 哈希 warning |
| `snapshot_only.json` | 快照导入 |

验收标准：

1. 一个 ZIP 包可在另一台机器上用 `--config` + `--device-config` 直接复现；
2. WebUI 可导入包并预览、应用，且不自动启动；
3. 包内包含范式/字段作用域/设备模块/版本/能力等架构信息；
4. 非法包被整体拒绝，不产生部分状态；
5. 奖励字段在 config/device 中的划分与 `docs/reward-redesign.md` 一致。

## 12. 已定决策

| 问题 | 决策 |
| --- | --- |
| 导入作用范围 | 只整体替换 WebUI 表单；不写回启动配置、不落盘、不自动启动 |
| 导入基线 | `base_config`（启动配置）；包里没有的字段回到 base，不保留临时修改 |
| 默认导出 | 完整包（bundle）；场景/设备/snapshot 作为可选模式 |
| 设备配置导入 | 默认不应用；勾选“同时应用设备配置”后才覆盖，并提示核对串口 |
| bootstrap 字段 | 预览可见，导入时忽略并提示“需重启控制台” |
| manifest 身份信息 | 默认包含 `subject/session`；导出对话框提供匿名化选项 |
| 哈希 | SHA-256 记录；不匹配只 warning，不阻止导入 |
| 裸文件 | 单个 TOML 支持；按键集合推断 experiment/device；混合键拒绝。裸 ZIP 必须带 manifest |
| 版本 | 同 major 接受；旧 minor 迁移；未知 major 拒绝；`CONFIG_SCHEMA`/`BUNDLE_SCHEMA` 分开递增 |
| API 上传 | 原始 body（ZIP/TOML），不用 multipart；无状态预览 |
| 服务端写入 | 不写盘；导出在内存生成；导入只解析 |
| CLI | 首期只做 WebUI；导出文件本身可被 `--config`/`--device-config` 使用 |
| 旧 export 分支 | 只借鉴设计，不合并；移植完成后归档/删除，避免与 dev 漂移 |
| 奖励字段顺序 | 先完成 `docs/reward-redesign.md` 的字段/运行时/记录模型，再冻结 bundle schema v1 |

## 13. 下一步

1. 确认奖励 Arduino `amount` 语义（`docs/reward-redesign.md` Phase 0）；
2. 实施奖励字段/作用域 + `RewardSystem` + snapshot 字段；
3. 补 `DEVICE_MODULES`、`CONFIG_SCHEMA`、共享 snapshot；
4. 做导出（先 bundle + scenario）；
5. 做导入（预览、校验、安全、WebUI）；
6. 最后做场景预设、e2e、文档和迁移说明。
