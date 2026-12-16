# Web UI（Vue 3 + Vite + Naive UI）

web-grid 范式自己的控制台前端（每个范式一个独立前端工程）。构建产物写入
`src/bci_mi_paradigm/paradigms/web_grid/webui/static/`，由共享控制台在根路径 `/` 提供
（服务的是当前 `--paradigm` 的 `webui` 包）；旧的单文件页面（`panel/dashboard.html`）已在收尾时删除。

## 进度

- **Phase 0（已完成）**：Vite + Vue + Naive UI 脚手架、静态路由、类型化 API 封装。
- **Phase 1（已完成）**：只读监控——网格 canvas（目标/光标/dwell 进度/误点闪红）、
  进度条、KPI、反应时图、Block 结果、最近 trial、日志；数据全部来自 `/events` 的 SSE 增量。
- **Phase 2（已完成）**：`SchemaForm` 按 `/api/config` 的 `schema/groups` 渲染全部字段
  （text / int / float / bool / choice），启动/中止按钮，运行中锁定参数，服务端 400 错误显示在表单顶部。
- **Phase 3（已完成）**：奖励设备区（连接…弹窗填串口/波特率、断开、测试一次、按交付方式显示状态）
  与 LSL 状态流卡（推送计数、客户端连接；后来改为只显示状态：运行中不能开关，状态流在启动步骤 ② 按锁定的配置打开）。
- **Phase 4（已完成）**：Playwright E2E（Edge，最初 5 条：外壳/表单/监控卡/启动到完成/校验错误，后来随启动步骤等功能扩充，见 `e2e/`）、
  窄屏（≤1000px 单列、表单不再内部滚动）、`test:e2e` 脚本。
- **收尾（已完成）**：历史运行表（补齐旧页最后一个区块）、vendor 拆包（应用 chunk 23.6 KB，
  `naive-ui` 单独缓存）。
- 旧单文件页面与 `/legacy` 路由已删除，Git 历史里仍可找回。

## 命令

```powershell
cd webui/web_grid
pnpm install          # 首次
pnpm dev              # 开发服务器 http://127.0.0.1:5173/，/api 与 /events 代理到 8765
pnpm typecheck        # vue-tsc --noEmit
pnpm build            # 类型检查 + 构建 → ../../src/bci_mi_paradigm/paradigms/web_grid/webui/static/
```

开发时的典型流程：先在一个终端启动控制台，再启动前端。

```powershell
uv run webgrid --no-dashboard-open --dashboard-port 8765
cd webui/web_grid; pnpm dev
# 浏览器打开 http://127.0.0.1:5173/
```

## 实时监控画面

WebGrid 可以通过 MediaMTX 播放一路监控视频。监控服务负责采集并向 MediaMTX
提供画面，例如在实验机上通过 WHIP 推送至 `http://127.0.0.1:8889/webgrid/whip`。
如果监控服务已有 RTSP 输出，也可以在 MediaMTX 的 `paths.webgrid.source` 指定它。
优先使用浏览器兼容的 H.264 无 B 帧视频。

也可以在 WebGrid 页面里直接开启预览：「会话」分组 →「查询摄像头」→ 选择相机 →
「开启并预览」。控制台会通过 camera-service 打开相机、启动 WebRTC 推流，并把该相机
的 WHEP 路径交给「实时监控」卡片自动播放。**开启预览不会自动录像**；只有打开同一分组
的「保存范式视频」开关，进入范式后才会录制这台相机。下面的 `BCIMI_WEBGRID_WHEP_PATH`
是在不经过页面开启摄像头时使用的固定回退地址。

在启动 WebGrid 的终端设置播放路径。留空且尚未通过页面开启摄像头时，右栏顶部的「实时监控」卡片会提示先“查询摄像头 → 开启并预览”。

```powershell
$env:BCIMI_WEBGRID_WHEP_PATH = '/media/webgrid/whep'
uv run webgrid --dashboard --dashboard-host 0.0.0.0
```

先用 MediaMTX 自带的 `http://127.0.0.1:8889/webgrid` 播放页验证画面。
随后直接打开 `http://127.0.0.1:8765/` 并点击「开始观看」。WebGrid 内置代理会把
已配置流的 WHEP 信令转发给本机 MediaMTX 的 `127.0.0.1:8889`，浏览器直接接收视频。
默认情况下，即使实验控制台监听 `0.0.0.0`，内置媒体代理也只接受本机浏览器的请求。
开发时仍可使用 Vite 的 `5173` 入口。

### 受信任局域网直连 HTTP

若允许实验室网段中的设备查看实验状态和视频，可以在 A 上设置允许直连的 IPv4 网段。
启动后，B 在浏览器打开 `http://192.168.0.20:8765/` 即可访问。请根据实验室网络替换示例网段和播放路径。

```powershell
$env:BCIMI_WEBGRID_WHEP_PATH = '/media/camera-local/40159941/whep'
$env:BCIMI_WEBGRID_LAN_NETWORK = '192.168.0.0/24'
uv run webgrid --dashboard --dashboard-host 0.0.0.0
```

启用后，该网段内的电脑可以直接访问页面、只读实验状态和 WHEP，无需登录。
B 的地址只要仍在该网段内，DHCP 换址就不影响访问。WebGrid 把播放信令转发给本机 MediaMTX，浏览器直接连接
MediaMTX 的媒体端口 `8189/udp`。页面和状态走明文 HTTP，适合受信任的实验室局域网。

如果预览由 WebGrid 页面选择相机后开启，不需要设置 `BCIMI_WEBGRID_WHEP_PATH`：
页面会打开相机并把当前 WHEP 路径提供给它。局域网只读客户端也能看到同一个预览并随相机切换自动重连。
要让 B 上也能选择/开启摄像头、启动实验，需要设置 `BCIMI_WEBGRID_LAN_CONTROL=1`（见下）。

如需让该网段内的所有电脑都能改参数、启动和中止实验，在同一个终端执行
`$env:BCIMI_WEBGRID_LAN_CONTROL = '1'`，再启动 WebGrid。已经运行的 WebGrid 需重启。
开启后，该网段内的电脑无需登录即可控制实验。将开关设为 `0` 并重启可恢复只读。

如果 MediaMTX 另外提供了低码率预览流，可设置 `BCIMI_WEBGRID_LAN_WHEP_PATH`（例如
`/media/camera-local/40159941-preview/whep`），让局域网观看端使用预览流。A 本机仍使用
`BCIMI_WEBGRID_WHEP_PATH` 指定的原始流。这个回退路径只在不经过页面选择摄像头时生效；
通过页面「开启并预览」打开的相机始终使用它自己的 WHEP 路径。

### 对比接收端的高低帧率负载

在 A 上保持相机原始流运行。在仓库根目录打开 PowerShell，启动独立的诊断流。脚本需要带
`libx264` 的 FFmpeg，可从 `PATH` 或本项目虚拟环境中的 `imageio_ffmpeg` 获取。

```powershell
.\webui\web_grid\scripts\Publish-MonitorDiagnostic.ps1 -SourcePath camera-local/40159941 -Fps 60
```

在另一个终端首次启动诊断用的 WebGrid。在 B 上打开 `http://192.168.0.20:8765/` 并开始观看。
如果 8765 已有 WebGrid 实例，请在实验空闲时重启该实例以应用播放地址。

```powershell
$env:BCIMI_WEBGRID_WHEP_PATH = '/media/camera-local/40159941/whep'
$env:BCIMI_WEBGRID_LAN_WHEP_PATH = '/media/camera-local/40159941-diagnostic/whep'
$env:BCIMI_WEBGRID_LAN_NETWORK = '192.168.0.0/24'
uv run webgrid --dashboard --dashboard-host 0.0.0.0
```

第一轮结束后，在诊断流的终端按 Ctrl+C，再把 `-Fps 60` 改为 `-Fps 328` 重跑。WebGrid
沿用同一个播放地址，B 可以停止后重新开始观看。两轮均使用 720×540、H.264 和默认 16 Mb/s
目标码率。如需改变目标码率，给两轮传入相同的 `-BitrateKbps` 值。`-Fps` 设置诊断流发给浏览器的帧率，
相机采集和录制继续使用原来的设置。进行 328 fps 测试时，请用高帧率相机原始流作为输入。

用同一台 B、同一浏览器和同一网络，每轮记录至少 30 秒。对照接收帧率、实际接收码率、
解码帧率、冻结次数和浏览器 CPU 占用。如果高帧率那轮的实际接收帧率未达到设定值，先检查
A 的 FFmpeg 是否能实时发布诊断流。

### 带 HTTPS 网关的局域网部署

局域网部署时，使用带访问控制的同源 HTTPS 代理。以下 Caddy 片段保留 `/media` 会话地址，只转发该路视频的
WHEP 请求。实际使用时在入口应用现有身份验证和访问控制，观看者与实验操作员分别授权。

```caddyfile
https://localhost {
    tls internal
    @monitor path /media/webgrid/whep /media/webgrid/whep/*
    handle @monitor {
        uri strip_prefix /media
        reverse_proxy 127.0.0.1:8889 {
            header_down Location ^/ /media/
        }
    }
    handle {
        reverse_proxy 127.0.0.1:8765 {
            flush_interval -1
        }
    }
}
```

MediaMTX 的 WebRTC HTTP 信令端口默认为 `8889`，媒体默认使用 `8189/udp`。
为远端浏览器配置可达的媒体地址，例如在 `webrtcAdditionalHosts` 中填写实验机的局域网地址，
并验证该 UDP 端口可达。HTTPS 代理只处理信令。用真实监控源和另一台机器验证首次出画、停流与重连。

仓库内的播放器基于 [MediaMTX v1.22.1 的 reader.js](https://github.com/bluenviron/mediamtx/blob/v1.22.1/internal/servers/webrtc/reader.js)，
以 ES 模块加载，支持只协商视频以及关闭时释放 WHEP 会话。推荐先和同版本 MediaMTX 联调，升级时一起验证。
播放器许可证随前端构建产物发布。 [反向代理文档](https://mediamtx.org/docs/features/expose-the-server-in-a-subfolder) · [网络与编码文档](https://mediamtx.org/docs/features/webrtc-specific-features)

## 约定

- `pnpm build` 的产物**入库**（`paradigms/web_grid/webui/static/`），这样 `uv build` / 离线环境无需 Node。
- 只在构建期需要 Node ≥ 22 与 pnpm；运行时只依赖 Python 与浏览器。
- 目标浏览器 `chrome100+`；不引入 CDN、不下载网络字体（中文用系统字体）。
- 服务端 API 契约：`/api/state`、`/api/config`、`/api/cameras`、`/api/monitor`、
  `/api/video/open`、`/events`(SSE)、`/api/start`、`/api/stop`、
  `/api/run/{streams,enter}`、`/api/reward/test`。
- 表单继续由服务端 `/api/config` 的 `schema`/`groups` 驱动（`SchemaForm.vue`）。
- 当前 block 的 BPS 由前端计算（`lib/metrics.ts`，与 `scoring.py` 同公式），
  `useBlockMetrics()` 提供实时值；SSE 里的 `block_bps` 保留用于对照。
- BPS 采用 Eqn. 2（Shenoy, Willett, Nuyujukian & Henderson, *Performance Considerations
  for General-Purpose Typing BCIs, Including the Handwriting BCI*, Stanford Tech. Report #01, 2021）：
  `log2(N) × max(命中 − 误点, 0) ÷ block 秒数`（无 delete 键，因此不减去 1）；误点多于命中时按
  `max(…, 0)` 记为 0，`ntpm` 仍保留负值（`bps.spec.ts` 覆盖截断行为）。
- 端到端测试会自己启动控制台（`playwright.config.ts` 的 `webServer`），使用系统安装的 Edge
  （`channel: "msedge"`），不需要下载浏览器：

  ```powershell
  pnpm test:e2e        # 23 条（外壳与表单、启动步骤与运行、BPS），约 1–2 分钟；第一次会等 webgrid 启动
  ```
