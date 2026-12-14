# 实验启动流程

应用入口组装 `Station`、主线程上的 `RunLoop` 和可选的 `PanelServer`。启动请求通过校验后进入 `pending`，并立即获得 UUID `run_id`。主线程领取请求时原子切换为 `starting`，再执行以下步骤。

| 步骤 | 会话编排 | 面板操作 |
| --- | --- | --- |
| 锁定配置 | 检查代码版本、分配会话目录、写入 `session-config.toml`，打开记录器并记录 `session_locked` | 启动后等待“开启 LSL”或“进入范式” |
| 开启 LSL | 按锁定配置创建状态流，向本轮移交关闭操作，记录 `streams_opened` | 启用了 `lsl_state` 时点击“开启 LSL”，然后检查录制端是否已连接 |
| 进入范式 | 再次检查停止信号，切换为 `running`，记录 `paradigm_entered`，进入 `Paradigm.run(config, recorder, monitor)` | 点击“进入范式”。启用了状态流但还没有客户端时，面板先显示确认框 |

`--run-now` 和 `--no-dashboard` 自动放行两个步骤，仍按锁定配置开流。关闭 `lsl_state` 时直接等待“进入范式”。所有启动入口在受理时预检 LSL metadata，预检失败时不分配会话目录。开流失败记录 `startup_failed`，其中 `stage=lsl_state`，随后结束本轮。启动审计事件沿用刺激时钟。

## 控制与查询

- `POST /api/start` 接收表单编辑，返回 `ok`、`config` 和 `run_id`。同一时刻只能受理一轮，奖励自检也占用该运行资格。
- `POST /api/run/streams`、`POST /api/run/enter` 和 `POST /api/stop` 都要求在 JSON 请求体里提供 `run_id`。缺失或格式错误返回 400，过期运行、错误步骤或占用冲突返回 409。
- `startup.await` 表示正在等待的步骤（`streams` 或 `paradigm`），`startup.await_since` 记录等待起点。确认、清空等待字段和切换到 `opening` 或 `entering` 在同一临界区完成。范式自己的阶段通过 `state.phase` 上报。
- 中止优先于确认。中止 `pending` 运行直接记录 `cancelled`。锁定后、进入范式前中止时，已创建的会话照常收尾，写入 `aborted_before_paradigm` 事件和带 `aborted_before` 的摘要。
- 只读面板可查看状态和历史。运行快照保留到下一轮受理。配置快照用 `GET /api/runs/<run_id>/session-config` 下载，也可导入表单或交给 `bcimi replay` 锁定重跑。

## 状态流收尾

每轮有独立的发布线程和 outlet，状态流使用 `bcimi.state/3`，源标识为 `bcimi-state-<run_id>`。发布线程负责创建 outlet、推送样本、查询连接数和关闭 outlet。会话在线程启动成功后将非阻塞关闭操作移交给控制器，并在会话清理时等待发布线程结束。

范式进入结束页或会话异常退出时，控制器在同一临界区封存最终快照并请求关流。内置范式将最后一个试次与结束状态一起上报。关闭过程中才创建成功的 outlet 由会话关闭。已移交的 outlet 至多发送一条 `final=true` 的样本，带本轮身份和结果。LSL 字段和接收示例见 [README](../README.md#从-bcimistate2-升级)。

## 验证入口

- [会话启动测试](../tests/test_session_start.py) 覆盖锁定、两道启动步骤、启动审计和异常。
- [并发测试](../tests/test_station_concurrency.py) 覆盖请求领取、奖励自检、迟到命令和跨轮 SSE。
- [状态流测试](../tests/test_session_lsl.py) 覆盖无面板开流、关闭期间的归属移交和各类末帧。
- 两套 Playwright 测试覆盖手动启动、中止、确认弹窗和双击行为。
