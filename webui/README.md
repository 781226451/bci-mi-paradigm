# Web UI 前端工程（每范式一个）

每个范式拥有自己独立的前端工程，页面与组件不跨范式共享：

```text
webui/
├── web_grid/        # web-grid 范式的前端（Vue 3 + TypeScript + Vite + Naive UI）
└── center_out/      # center-out 范式的前端（独立工程，互不共享页面）
```

构建产物写入该范式自己的 Python 包，由共享控制台在根路径 `/` 提供：

```text
src/bci_mi_paradigm/paradigms/<paradigm>/webui/static/
```

共享的只有**后端**：控制台 API（`/api/config`、`/api/start`、`/events`、`/api/state`、
`/api/run/{streams,enter}`、`/api/reward/test`）和运行队列；范式只负责自己的页面，构建结果随范式包分发。
控制台根据 `--paradigm` 选择要服务的 `webui` 包（见 `core/paradigm.py` 的
`webui_package`）。

## 开发与构建

```powershell
cd webui/web_grid        # 或 webui/center_out
pnpm install
pnpm dev        # http://127.0.0.1:5173/，/api 与 /events 代理到 8765
pnpm build      # 类型检查 + 构建到该范式的 webui/static/
pnpm test:e2e   # Playwright（系统 Edge），会自己启动该范式的命令
```

开发时先启动对应范式的控制台：

```powershell
uv run webgrid --no-open-dashboard       # web-grid
uv run centerout --no-open-dashboard     # center-out
```

## 新增范式的前端

1. 新建 `webui/<paradigm>/`（可直接复制 `webui/web_grid/` 的脚手架）；
2. 把 `vite.config.ts` 的 `outDir` 指向 `../../src/bci_mi_paradigm/paradigms/<paradigm>/webui/static`；
3. 在 `paradigms/<paradigm>/webui/__init__.py` 建包（构建产物落在这里），并在范式描述符里设置
   `webui_package = "bci_mi_paradigm.paradigms.<paradigm>.webui"`；
4. 控制台无需修改：`/` 会自动服务当前范式的前端。
