# 2026-12-14 BE Runtime Case 失败排查

核查时间：北京时间 2026-12-14 18:36–18:44。范围：生产只读指标、SQLite、Worker 日志、进程 owner 记录及容器内实际代码；另使用生产代码与纯内存假对象复现回收/启动冲突。未修改生产配置或业务数据，未重跑 Case、调用业务模型或发送交易。

## 结论

本日唯一失败为 BE 的 `case_ab6f6af0c686415398739840ef7ce36e`。直接原因已确认：W3 启动时，同一 prepared thread 的 Capsule 被判为 busy 或已有 cleanup_state，`CapsuleRuntime._reserve()` 拒绝取得线程。Job 随后将这个状态冲突统一改写为 `WORKER_INFRA_RECOVERY_EXHAUSTED`，终止 Case。

结合当时 PRESSURE 状态、线程准备完成后约两秒即正常关闭、没有第二个执行 Job，以及实际回收代码，最有证据支持的机制是：prepared Capsule 向 Case 交接期间，与后台压力回收发生竞态。现有日志未逐次记录 reaper 的选择时刻，不能把具体协程交错顺序当成已完整观测的事实。

这不是已经证实的模型错误、API 超时或进程清理失败。该 Job 尚未发送模型 run 命令，cleanup_error 为空，owner 最终为 CLOSED。错误名称中的“恢复耗尽”也不代表实际执行过恢复重试：infra_recovery_count 为 0。

## Case 与时间线

- ticker：BE；来源：Business Wire / `businesswire_massive`。
- 新闻：TotalEnergies 将 Casa dos Ventos 持股从 34% 增至 49%（法语稿）。这只是 Case 输入的辨识信息，不是对新闻本身的独立核验。
- source_message_id：`std_live_34149029116d7b3316c3dd9eb1fcb313`。
- run_id：`w3-ready-f990ed6bbb754dc8839bd41504418715`。
- thread_id：`01a2736a-438e-76c0-bab8-072fd8b68b72`。
- capsule_id：`aed2c110c8124f1ab6ef4ae73719c15e`。
- job_id：`80fdfb5ac64e380818d3891b7f6205c83a5b99650e6520e3c46ab745ac51aa1e`。

下表均为北京时间：

| 时间 | 生产证据 |
| --- | --- |
| 15:17:34.104780 | Case 创建。 |
| 15:17:39.686917 | W1 R1 成功。 |
| 15:17:42.560056 | W1 R2 成功，结果 NEW/normal；W4 为 PASS。 |
| 15:17:54.707245 | `w3-slot-fork:f990ed6bbb754dc8839bd41504418715` 为 COMPLETED/READY；startup_attempts=1。 |
| 15:17:54.844100 | ready slot 发布，已绑定该 Case。ready_claim 日志中两次 private_handoff 均返回。 |
| 15:17:55.820110 | trade_decision Job 入队。 |
| 15:17:56.035778 | Job 开始，dispatch_safety_level=PRESSURE。 |
| 15:17:56.104225 | Worker 警告：START_THREAD/CapsuleError，调用栈落在 capsules.py:435 `_reserve`。 |
| 15:17:56.105334–56.105354 | release 返回 ABSENT，约 0.016ms；该 Job 没有取得 Capsule。 |
| 15:17:56.197209 | Job failed；随后 execution_phase 从 CLEANUP_QUARANTINED 变为 SETTLED。 |
| 15:17:56.920858 | owner.closed 文件 mtime；内容 CLOSED、cleanup_error=null、close_reason=null。mtime 是文件观测时间，不等同于精确进程退出时间。 |
| 15:18:16.823326 | Case 最终 FAILED，总耗时 42.718546 秒。 |

Job 的 startup_failure.run_command_sent=false，thread_id/turn_id/final_response/telemetry 均为空。同 run_id 只有这个执行 Job，没有第二个 Job 并发占用该线程。生产 runtime_v2_trade_records 中该 Case 为 0 条；Case 没有 W3 方向结果或交易结果。

## 代码机制及证据边界

1. `capsules.py:_prepare()` 在 SDK 准备成功后将 Capsule 改为 idle；ready slot 发布与 `_handoff_private()` 保护通过后续异步步骤完成。这个过程存在未受 Case 交接保护的间隙。
2. `jobs.py:_reap_loop()` 每秒按 safety level 调用 `reap_idle()`。PRESSURE 下，未受 handoff_until 或 ready 保留配额保护的 idle Capsule 可以立即进入回收；当 allow_baseline() 为 false 时，ready 保留配额可降为 0。reaper 在锁内先把选中的 Capsule 标为 busy，随后异步关闭。
3. `_handoff_private()` 设置期限并不撤销已被选中 Capsule 的 busy/cleanup 状态，也没有在该处证明物理 owner 仍可执行。因此逻辑 READY 与物理 Capsule 的可用性可能短时不一致。
4. `_reserve(thread_id)` 遇到同线程 busy 或 cleanup_state，抛出 `CAPSULE_CLEANUP_QUARANTINED: original thread owner still active`。真实日志栈定位到这个分支。
5. `jobs.py:_settle_execution()` 把该错误直接当作 cleanup_ok=false，再统一改写为 `WORKER_INFRA_RECOVERY_EXHAUSTED: owned process cleanup failed; slot quarantined until owned-process exit is confirmed`，未保留原始状态冲突含义。这一路径没有触发安全启动重试。

生产 `capsules.py` SHA256：`72d8a59d9f8c9966cf9db452a6bb777f128cd37baeda44f315a471057ecc1f0f`，与本地一致。生产 `jobs.py` SHA256：`896f899e4e68d8a2d6e77fe79d36f0190e77e41c08d57c37e0796a6c898acc19`，与本地不同，因此错误转换和 reaper 调用均另读容器内实际代码确认。

隔离复现：在容器内另开 Python 进程，实例仅含假 Capsule、假 admission 与 asyncio 锁，替换实际 dispose 为内存事件等待；无真实 PID、SDK 连接或业务写入。令 pressure reaper 先选中 ready Capsule，再按相同 thread_id 调用 `_reserve()`，得到同一 `CapsuleError / CAPSULE_CLEANUP_QUARANTINED / original thread owner still active`。该实验验证机制可达，不等同于回放当时全部调度。

没有保存当时 allow_baseline() 的具体结果、reaper 逐 Capsule 选择记录或内存数值，因此不能进一步断言是哪一个具体内存阈值跨越触发了回收。当前 Worker running/healthy、OOMKilled=false、启动时间为 12 月 13 日 23:22，故本例没有容器重启/OOM 的支持证据。

## 建议

- 将 prepared Capsule 到已绑定 Case 的物理 owner 转交做成受同一锁保护的状态转换；交接完成前不能当作普通 idle 回收。
- ready 发布、handoff 和执行准入复核 owner 的可用状态；已经进入回收的 Capsule 应等待退出或重新准备，不能把旧 READY 直接用于执行。
- 区分“owner 正在关闭/暂不可取得”与“清理确实失败”；保留原始错误和 owner 状态。仅在已证明 run_command_sent=false、旧 owner 退出且仍在有效预算内时做有限恢复，避免重复模型执行。
- 增加定向并发回归，覆盖 reaper 先于 handoff、handoff 先于 reaper、真正清理失败，以及模型已发出时禁止盲重试。

本次止于排查和汇报，没有实施上述修复或重新消费该 Case。
