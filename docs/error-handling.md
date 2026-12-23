# 实验异常处理

`bci_mi_paradigm.errors` 仅依赖 Python 标准库。每个实验会话创建一个 `ErrorHandler`，由它创建并持有同一个会话的 `ErrorQueue`。工作线程只接收 `ErrorSink` 接口。所有实际 I/O 由实验协调器在实验线程执行。

当前已提供独立模块和 `SessionRecorder.record_error()`。LSL、奖励系统及实验协调器尚未切换到新流程。

## 数据流

```mermaid
flowchart LR
  W[工作线程] -->|report| Q[ErrorQueue]
  Q -->|读取未确认事件| H[ErrorHandler]
  C[实验协调器] -->|同步异常| H
  H -->|ErrorDecision| C
  C -->|确认完成| Q
  C --> R[Recorder]
  C --> M[Monitor]
  C --> L[运行日志]
```

箭头表示数据传递。处理器不调用协调器、Recorder、Monitor 或运行日志。工作线程和实验线程共用同一份不可变停止策略。策略只根据事件内容分类，必须支持并发调用，不能访问外部设备。

## 上报与处理

```python
handler = ErrorHandler(ErrorPolicy(stop_on_reward_error=False))
sink: ErrorSink = handler.queue

# 工作线程在出错时捕获上下文
error = ErrorEvent(
    source="lsl", code="send_failed", message=str(exc),
    time_s=clock(), block=block, trial=trial, frame_index=frame,
)
accepted = sink.report(error)
```

`report()` 返回 `False` 表示队列已关闭或容量耗尽。生产者应结束对应的故障操作，避免循环重试。需要向调用方传递同一次故障时，使用 `raise ReportedError(error) from exc`，由捕获方将 `exc.event` 传递给 `handler.handle()`，保留原始 ID 和发生时间。不同故障各自创建事件。

协调器对同步异常调用 `handler.handle(event)`，对队列中的异常按以下顺序处理。

```python
while (delivery := handler.next_pending()) is not None:
    pending, decision = delivery
    if decision is not None:
        apply_decision(pending.event, decision)
    handler.acknowledge(pending)
```

`apply_decision` 代表协调器的输出与停止操作。实验循环可以限制每帧处理的数量，退出前应处理全部待确认事件。不要把协调器的处理接口与底层队列的直接确认接口混用。

- 重试未确认的事件时保留原停止决策，跳过上次处理时已失效的通道。确认后该事件移出队列。外部 I/O 成功后、确认前若发生中断，重试可能再次输出，接入方应以事件身份和级别识别重复写入。
- 处理器默认保存最近 8,192 个 `(source, error_id)`。相同或较低级别的重复上报返回 `None`，仍需确认队列项。级别升高时重新决策。超出历史窗口后旧 ID 可能再次处理。首次停止原因和停用通道独立于历史窗口。
- `time_s` 在产生事件时转换成有限的内置浮点数。记录器通过 `record_error(event)` 写入采集时的区块、试次和具体设备等信息。异常处理模块不定义 CSV 格式。

## 默认策略

| 来源 | 普通错误的处理 |
| --- | --- |
| `lsl`、`input` 及未知来源 | 记录并请求停止 |
| `reward` | 记录并继续，可通过 `stop_on_reward_error=True` 请求停止 |
| `recorder` | 停用实验记录通道，向其余通道报告并请求停止 |
| `monitor`、`runtime_log` | 停用相应通道，向其余通道报告并继续 |

`critical` 在结果确定前请求停止。`warning` 不请求停止，也不会永久停用通道。输出通道的警告只能从 Recorder 流向 Monitor 和运行日志，从 Monitor 流向运行日志，运行日志自身的警告终止转发。

当记录 LSL 故障的操作本身失败时，协调器以 `recorder` 为来源构造新事件，并同步交给 `handle()`。执行尚未完成的决策前，协调器要检查 `failed_outputs`，跳过已经停用的通道。三个通道全部失效后停止尝试输出。

## 优先级与会话结束

1. 只有 `report()` 可由多个线程调用。普通上报和需停止的上报各自按接收顺序交付。唯一的消费线程读取和确认时不获取生产者锁。正在处理的事件确认后优先交付需停止的上报。`queue.stop_pending` 在需要尽快处理停止请求时为真。
2. 队列默认容量为 4,096 条。首次满载拒收时，预留位置会生成一条严重的 `queue_full` 诊断。通过 `queue.pending_count` 查看积压，`queue.rejected_count` 查看满载拒收次数。
3. 准备确定结果时，让影响结果的生产者完成上报，处理并确认已有事件，再调用 `handler.seal()`。尚有待确认事件时该调用抛出 `RuntimeError`。封存检查和入队共用一把锁。
4. `stop_cause` 保存首次请求停止的原因。封存后，`session_end` 发送故障等仍可上报和记录，但不能改变实验结果。
5. 全部生产者退出后调用 `handler.queue.close()`，再确认所有剩余诊断。每个会话使用独立的处理器和队列。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest --noconftest tests/errors
.\.venv\Scripts\python.exe -m pytest tests/test_recorder.py tests/test_architecture.py
```
