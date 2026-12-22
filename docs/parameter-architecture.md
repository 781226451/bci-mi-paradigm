# 参数管理系统架构

本文用图说明当前的参数管理系统：参数在哪里声明、如何合并与验证、如何保存与重新加载。设计背景与取舍见[参数管理系统重构方案](parameter-system-refactor.md)。

## 1. 模块分层

箭头表示“依赖 / 调用”。`core` 不导入 `velocity_inputs`、`reward`、`panel` 或 `app`；两个设备注册表由 `app` 组合成 `DeviceFamilies` 后注入。

```mermaid
flowchart TB
    subgraph decl["声明（每个参数只写一次）"]
        direction LR
        cfg["core/config.py<br/>BaseConfig 字段 param(...)"]
        pcfg["paradigms/*/config.py<br/>WebGridConfig / CenterOutConfig"]
        layout["paradigms/*/settings.py<br/>FORM_LAYOUT"]
        vin["velocity_inputs/*<br/>register_velocity_source(params=...)"]
        rew["core/reward_config.py<br/>RewardCapabilities(params=...)"]
    end

    subgraph core["core（无界面、无硬件依赖）"]
        direction LR
        params["params.py<br/>Param · Form · ConfigError"]
        devices["devices.py<br/>DeviceSpec · DeviceFamily · DeviceFamilies"]
        resolver["config_resolve.py<br/>Layer · resolve() · ResolvedConfig"]
        io["config_io.py<br/>TOML 读写 · 快照 · 导出拆分"]
    end

    subgraph app["app（组合根）"]
        direction LR
        families["families.py<br/>build_device_families()"]
        cliargs["cli_args.py<br/>生成命令行 · 构建输入层"]
        cli["cli.py<br/>run / replay / export / preview"]
        session["session.py<br/>start_session()"]
    end

    subgraph panel["panel（Web 控制台）"]
        direction LR
        schema["schema.py<br/>表单分组 · 设备对话框"]
        state["state.py<br/>Station：服务端草稿"]
        server["server.py<br/>HTTP 路由"]
    end

    subgraph runtime["运行时组件"]
        direction LR
        runner["paradigms/*/runner.py"]
        router["velocity_inputs/router.py"]
        sink["reward/sink.py<br/>RewardCatalog.create()"]
        recorder["recording/recorder.py"]
    end

    cfg --> params
    pcfg --> cfg
    vin --> params
    rew --> params
    rew --> devices
    vin --> devices

    resolver --> params
    resolver --> devices
    io --> resolver

    vin -.-> families
    sink -.-> families
    families --> devices
    cliargs --> resolver
    cliargs --> io
    cli --> cliargs
    cli --> session
    cli --> state
    session --> io
    session --> recorder
    session --> runner

    schema --> params
    state --> resolver
    state --> io
    state --> schema
    server --> state
    layout --> schema

    runner --> router
    runner --> sink
    runner --> recorder
```

## 2. 一个参数的声明如何被使用

同一份 `Param` 声明生成所有入口与检查，各入口不再各自维护字段列表。

```mermaid
flowchart LR
    P["Param 声明<br/>类型 · 默认值 · scope · replay<br/>min/max · pattern · choices · form · help"]

    P --> CLI["命令行参数<br/>--window-width / --no-fullscreen<br/>--input-joystick-port"]
    P --> FORM["面板表单 JSON<br/>分组由 form_layout 决定"]
    P --> SCOPE["文件作用域<br/>experiment / device / bootstrap"]
    P --> CHECK["类型与范围检查<br/>Param.coerce()"]
    P --> REPLAY["重跑类别<br/>condition 锁定<br/>host / archive 可覆盖"]
    P --> SNAP["快照中的字段"]
```

## 3. 解析：从输入层到 `ResolvedConfig`

所有入口都把输入整理成有序的 `Layer`，交给同一个 `resolve()`。

```mermaid
flowchart TB
    subgraph inputs["输入层（按顺序）"]
        direction LR
        D["声明的默认值<br/>source = default"]
        E["实验 TOML（--config）<br/>source = config:文件"]
        V["设备 TOML（--device-config，可多个，互斥）<br/>source = device:文件"]
        C["命令行参数<br/>source = cli"]
        W["面板修改 / 导入文件<br/>source = webui / import"]
        R["会话快照 + 允许的覆盖<br/>source = replay / replay_override"]
    end

    subgraph resolve["resolve(paradigm, families, layers, base=...)"]
        direction TB
        s1["1. 字段归属：按层的 scope 与 replay 类别过滤"]
        s2["2. 类型转换：Param.coerce()（严格，不做隐式转换）"]
        s3["3. 逐字段合并，记录每个字段路径的来源"]
        s4["4. 展开所选设备的默认值（device_default）<br/>保留未选设备的显式值"]
        s5["5. 跨字段规则 validate_relations()<br/>设备校验函数（含奖励强度范围）"]
        s1 --> s2 --> s3 --> s4 --> s5
    end

    inputs --> resolve
    resolve --> RC["ResolvedConfig<br/>config · sources · files · replay_of"]
    RC --> USE1["组件：config.device('input') / config.device('reward')"]
    RC --> USE2["session-config.toml（只写值）"]
    RC --> USE3["面板草稿（来源用于标签）"]
```

## 4. 配置对象的结构

```mermaid
classDiagram
    class ResolvedConfig {
        paradigm
        config : BaseConfig
        sources : 字段路径 → Source
        files : 文件标识 → FileRef
        replay_of : ReplayRef 或 None
    }
    class BaseConfig {
        subject / session / output_dir 等
        input : str
        input_devices : 设备 → 参数
        reward : str
        reward_magnitude : float
        reward_devices : 设备 → 参数
        lsl_state / lsl_state_stream / lsl_state_rate
        dashboard 等启动字段
        device(family) 所选设备参数
        validate_relations()
    }
    class Source {
        kind : 来源类型（default / config / device / device_default / cli / webui / import / replay / replay_override）
        file : 文件标识
    }
    class FileRef {
        path
        sha256
    }
    class DeviceFamilies {
        input : DeviceFamily
        reward : DeviceFamily
    }
    class DeviceFamily {
        name
        devices : 设备名 → DeviceSpec
    }
    class DeviceSpec {
        kind / label / summary
        params : Param[]
        validate(params, config)
        selection_defaults
        info
    }
    ResolvedConfig --> BaseConfig
    ResolvedConfig --> Source
    ResolvedConfig --> FileRef
    DeviceFamilies --> DeviceFamily
    DeviceFamily --> DeviceSpec
    BaseConfig <|-- WebGridConfig
    BaseConfig <|-- CenterOutConfig
```

## 5. 会话启动与保存

CLI 和面板共用 `start_session()`。快照写在打开任何设备之前。

```mermaid
sequenceDiagram
    participant Entry as CLI / 面板 serve()
    participant S as app/session.py
    participant IO as core/config_io.py
    participant Rec as SessionRecorder
    participant Mon as 监视器（面板 SessionView）
    participant Run as 范式运行器

    Entry->>S: start_session(resolved, monitor)
    S->>S: require_clean_git 检查（失败则不建目录）
    S->>S: allocate_session()：ses-X / ses-X-2，ID 同步
    S->>IO: write_session_config()（原子写入 + 读回自检）
    S->>S: code_version.json · session.log
    S->>Rec: 打开 events / trials / rewards CSV，recorder.clock = PsychoPy 时钟
    S->>Mon: session_locked(recorder)（① 配置已锁定）
    S->>Mon: wait_step("streams")（面板：等“开启 LSL”）
    S->>Mon: streams_opened()（②）
    Mon-->>Mon: 按 lsl_state 打开 LSL 状态流
    S->>Mon: wait_step("paradigm")（面板：等“进入范式”）
    S->>Run: paradigm.run(config, recorder, monitor)（③）
    Run->>Run: 打开窗口 / 输入 / 奖励
    Run->>Rec: window_opened，失败时 startup_failed(stage)
    Run->>Rec: 试次与事件
    Run->>Rec: 一次发布 result/events.csv 和 result/summary.json（引用会话根目录的快照）
```

## 6. 面板草稿的生命周期

页面只提交相对草稿的修改；草稿保存在服务端，刷新页面不丢失。

```mermaid
stateDiagram-v2
    [*] --> Base: 进程启动（CLI 解析结果）
    Base --> Draft: 草稿 = base
    Draft --> Draft: 导入文件（叠加导入层，来源 import）
    Draft --> Queued: 启动（叠加本次修改，来源 webui）
    Queued --> Running: 运行循环取出请求
    Running --> Draft: 运行结束，草稿 = 该次运行的配置
    Draft --> Base: 重置
    note right of Draft
        锁定模式（replay）：
        不接受修改、导入、重置，
        只能启动与中止
    end note
```

## 7. 保存、导入、导出与重跑

```mermaid
flowchart LR
    subgraph files["文件"]
        EXP["experiment.toml<br/>实验 + 启动字段"]
        DEV["devices.toml<br/>LSL 字段 + [input_devices.*] + [reward_devices.*]"]
        SC["session-config.toml<br/>[session] 元数据 + [config]（不含 dashboard*）"]
    end

    EXP -- "run --config" --> RES((resolve))
    DEV -- "run --device-config" --> RES
    RES -- "每次会话自动写出" --> SC
    SC -- "replay（条件锁定，可覆盖主机/归档字段）" --> RES
    SC -- "export --from" --> EXP
    SC -- "export --from" --> DEV
    RES -- "export --to" --> EXP
    RES -- "export --to" --> DEV
    RES -- "export --to" --> SC
    SC -- "面板导入（可编辑模板）" --> DRAFT["面板草稿"]
    EXP -- "面板导入" --> DRAFT
    DEV -- "面板导入" --> DRAFT
    DRAFT -- "面板导出（三种格式）" --> files
```
