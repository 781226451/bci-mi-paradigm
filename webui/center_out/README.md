# Center-Out 控制台前端

center-out 范式自己的控制台前端，独立于 `webui/web_grid/`。构建产物写入
`src/bci_mi_paradigm/paradigms/center_out/webui/static/`，由共享控制台在根路径 `/`
提供（控制台只会服务当前 `--paradigm` 的 `webui` 包）。

页面包含：参数表单（由 `/api/config` 的 schema 驱动）、中心—外周视野画布、进度、
KPI（命中/超时/误点/命中率/RT/奖励）、反应时图、Block 结果、最近 trial、
历史运行、LSL 状态流、奖励设备和日志。

## 命令

```powershell
cd webui/center_out
pnpm install          # 首次
pnpm dev              # http://127.0.0.1:5173/，/api 与 /events 代理到 8765
pnpm typecheck        # vue-tsc --noEmit
pnpm build            # 类型检查 + 构建 → ../../src/bci_mi_paradigm/paradigms/center_out/webui/static/
pnpm test:e2e         # Playwright（系统 Edge），会自己启动 uv run --frozen centerout
```

开发时先启动控制台：

```powershell
uv run centerout --no-open-dashboard --dashboard-port 8765
```

## 约定

- `pnpm build` 的产物**入库**（`paradigms/center_out/webui/static/`），这样 `uv build`
  与离线环境无需 Node。
- 只在构建期需要 Node ≥ 22 与 pnpm；运行时只依赖 Python 与浏览器。
- 服务端 API 契约保持共享：`/api/state`、`/api/config`、`/api/cameras`、`/events`(SSE)、
  `/api/start`、`/api/stop`、`/api/run/{streams,enter}`、`/api/reward/test`。
- 画布读取 SSE 的 `state.field`（环几何与目标列表）、`state.target`、`state.cursor`
  和 `state.phase`（含 `wait_center` 等待回中）。
- center-out 不计算 BPS；`useBlockMetrics()` 只负责在两次消息之间外推 block 时间。
- 表单里的 `auto_recenter` 默认开启：命中后光标回到中心；可在表单或命令行关闭。
- 端到端测试使用系统安装的 Edge（`channel: "msedge"`），不需要下载浏览器。
