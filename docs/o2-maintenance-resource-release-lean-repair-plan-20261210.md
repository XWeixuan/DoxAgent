# O2 Maintenance 内存压力与资源释放阻塞：精益修复执行方案

日期：2026-12-10。时间为北京时间。**用户已批准开发与发布：O2 固定 12 个驻留额度，3GiB 仅作观测，禁止作为任何门禁，不修改全局资源限额机制。** 下文保留方案设计阶段的取证与边界；后续开发及发布结果另记验收记录。

依据：[事故报告](/C:/Users/WEIXUANXIE/.codex/worktrees/fast-lane-upgrade-20261210/DoxAgent/docs/server-memory-incident-fast-lane-resource-audit-20261210.md)、现役容器源码及原始事故证据。原报告的开发建议只作参考，本方案以实际调用链与必要业务合同为准。

## 1. 结论与修复顺序

报告定位的主要放大机制成立：**完成后的执行先等待多层落盘，才进入释放；回收又依赖可能等盘的派发循环，最终将短期工作集增长放大为长期资源滞留。** 单纯降低 O2 并发不能修复这些机制。

本轮进一步确认：

1. `CLEANING` 更新不仅有两次 SQLite 事务，还夹着一次同步审计镜像。这个顺序使释放必须等待三段 I/O。
2. `Capsule._close_owned()` 在开始原有 15 秒清理超时前，直接在 asyncio 线程读写 owner 文件。`try/except OSError` 无法处理“写调用一直不返回”。因此只是前移 `runtime.release()`，仍不能保证及时发出终止信号。
3. `AppServerThreads._close_client_owned()` 也有同类关闭前 owner 写入；`_forget_client()` 又先写 CLOSED 文件才释放内存中的 owner/隔离记录。
4. idle reaper 当前是由派发循环反复启动的单次任务。只把启动位置移到 safety 元数据写入前，最多补救一次，不能让派发循环长期受阻时持续回收。
5. 正常派发每轮还同步写一份 safety SQLite 元数据，循环最短约 250ms；资源接口直接读取 safety 文件，未发现该数据库副本的业务消费者。应直接退役这次重复持久化，而不是另建缓存或写入队列。

执行主线：**P0 解除释放链条上的非必要 I/O → P0 将必要 Job 状态/事件合成一个事务并退役 O2 镜像 → P1 完成回执、异常和压力边界验证 → 实测决定温和的 O2 常驻执行上限。** 维持现有模型、提示词、Fact 有限生命周期、阶段顺序及发布可见性合同。

## 2. 证据强度、基底与责任边界

### 2.1 已确认与仍未知

| 项目 | 当前结论 |
|---|---|
| 初始增长 | 云代理显示 14:59:18 匿名内存约 19.81GiB，15:00:58 约 24.69GiB；与 O2 边界启动重合。按进程/模块分摊仍未知。 |
| 滞留链条 | IVA SDK 完成到 Job finished_at 为 869.213 秒；ONDS 同期状态内容与事件实际写入相差约 14 分钟。源码确认释放入口排在这些写入后。 |
| 物理退出时刻 | CLOSED 文件时间只说明关闭记录何时落盘，不能单独当作 PID 实际退出时刻。原报告的持续滞留机制成立，但不能据此声称“整个 869 秒每个 Native 都以同样内存存活”。 |
| 初始占用构成 | 每个 Capsule 除 Python/Native 外还可能有 code-mode、MCP、工具子进程；max_subagents=0 不等于没有这些子进程。缺乏同一时点 PSS/USS，不能补造比例。 |
| OOM/Fast | 保留原报告边界：没有事故窗口新增 oom_kill 的证据；不能把 Exit 137 当作 OOM，也不能推导 Fast 固定新增 7GB。 |
| 写入耗时分摊 | 原记录尚不能将 869 秒精确分为 SQL 排队、commit、文件镜像、事件及真正杀进程的时间。它们不能全部算模型时间，也不能全部算 SIGKILL 时间。 |

本机对保存的 O2 Job 记录重新计量：12 月 9 日 94 个 Job 的 request 合计 251,556B，最大 2,699B；Job payload 合计 653,122B，最大 23,643B。12 月 10 日 61 个 Job 对应为 162,846B / 2,699B、255,927B / 10,537B。这些是已保存记录的序列化尺寸，不是 heap profile；它们不支持“HTTP 请求正文自身占数 GB”的说法。模型工具工作集与运行时内存仍需另测。

### 2.2 现场代码不能被当前 main 盲目覆盖

本地审查基底为 `934a378ac31d6758ab4ef95ffd881f02c56b56dc`；Fast 工作树为 `fe0eba67588a8b843317684cfc6b44d13df08916`。对停止容器使用 `docker cp` 读取源码并规范化换行，核对 **22 个关键文件**：

| 角色 | 现役镜像 | 核对结果 |
|---|---|---|
| Worker | `03045e0417b3` | 13 文件；jobs、JobStore、Capsule、child、receipt、helper、进程树和控制 I/O 等与本地一致；`sdk_runtime.py`、`w3_ready.py` 存在现役 Fast / priority tier 增量，已另存实际源码。 |
| Scheduler | `6b95ba12a829` | 9 文件；Maintenance、normal_o2、Journal、Compiler、Native Repository 等一致；Coordinator、ReceiptWorker 有现役 Fast 增量，已另存实际源码。 |

该 Scheduler 镜像与原事故报告记载的首轮 Fast 镜像不同，应以本次实际读取为实现起点。两角色本次读取时均为 exited，未启动。

此前有限生命周期提交 `624b833d2 → ba1f18f59` 没有修改 Worker / `control_io.py`。本次阻塞主体属于既有共享路径；有限生命周期和此前 W3 短窗验收没有覆盖日 Maintain 的真实资源峰值，不能据此称 O2 高峰已经验收。此前减少历史输入的机制应保留，本次补齐资源生命周期与高峰验收。

## 3. 当前调用链与应保留的机制

```text
02:00 ET / 15:00 北京时间
  schedule235 → 每 ticker MAINTENANCE
  Coordinator._background（32 个传输线程，不是 Native 内存预算）
    → RuntimeMaintenance：冻结本周期输入、按 128 条分页
    → RemoteEventLibraryInitializer：map → edit → review（按需）
    → ReceiptWorker → HTTP Worker Job

Worker SDK 完成
  → child 保存 completion receipt（文件 fsync + rename + 目录 fsync）
  → telemetry / usage 汇总、再次 receipt commit、结果管道
  → _settle_execution
       _update(CLEANING)
         JobStore.save / FULL commit
         audit/jobs/<job>.json / workspace 全局锁 / fsync
         JobStore.event / 第二次 FULL commit
       runtime.release
         普通健康 Capsule 只转 idle；异常 Capsule 执行 dispose
         _close_owned 先同步写 owner，再开始清理超时与 kill
       _update(terminal) / 镜像 / 事件 / telemetry 文件

另一条链：派发循环 → safety 元数据 FULL commit → 单次 reap_idle
```

保留以下已有能力，不围绕本事故另建编排：

- 原 request hash、Job ID、idempotency key、Thread 身份、结果文件、`_pending_finish` / `_settling` / 有界基础设施恢复。
- PID start ticks、随机 Capsule identity、脱离进程组的后代检查、清理隔离及原 15 秒有界终止尝试。不能按进程名杀、不把标记 idle 当作已释放物理内存。
- Runtime 当前周期 fresh/retry 部分索引、128 条语义页、一次下一周期模型重试、过期终结。
- LIGHTWEIGHT 在原 Native 库追加版本，不复制完整历史库；Job 执行期间不持有 Library 发布写事务。
- Journal checkpoint 已在事务外编码新增字段、复用未变 Native 引用；ReceiptWorker 已把 Native 编码移出短写 owner、一次保存 invocation/receipt。没有证据支持再次重写这些机制。
- Native Publication 的单库事务、活动 Reference 切换与 Runtime ACK 桥接。模型完成、Library 发布、Reference 激活、物理进程退出是不同事实。

## 4. P0：先让物理资源释放不等非必要落盘

### R1. 重排正常结束、失败及取消的共同出口

模块：`codex_worker/jobs.py::{_execute_owned,_settle_execution,cancel,close}`，`capsules.py::release`。

- 已有结果到达后，直接用已有 request / handle / `_pending_finish` 进入 `runtime.release()`；不能先 `store.get()`、写 CLEANING、审计镜像或事件。
- CLEANING 只需由现有正在运行的 settlement/cleanup task 表达。常规成功路径取消这次独立持久化；旧 CLEANING 记录仍可读取恢复，保留原 schema 兼容，不做历史迁移。
- `cancel/close` 判断是否正在终结时复用 `_settling` 与同一 cleanup task，不再依赖“CLEANING 是否已写进 SQLite”。重复取消等待原 owner，不中断或重开一次释放。
- 释放后再读/合并 Job，提交终态。SQL 阻塞时，Job 可以暂时仍显示 running，但不能继续持有一套已无用途的 Native。`_settling`、原 Job 身份继续防止同一执行重复派发。
- 终态提交或通知失败仅重试原结算，保持 `_settlement_planned`，不得增加模型代次；runtime.release 保持重复调用无害。
- 保留 W3 后续 Operations 所需的 A / 普通 resident 例外，不把所有成功 Capsule 一律销毁。O2 的逻辑 Thread 已持久化，不意味着必须无限保留其物理进程。

**成功判据：**将 CLEANING/terminal SQL、镜像和事件任意一处人为阻塞，已经完成的执行仍能进入实际释放；解除阻塞后恢复原结果、原身份，不再次请求模型。

### R2. 关闭时先发信号、确认物理退出，再做可丢弃的状态记录

模块：`capsules.py::{_close_owned,_record_cleanup,_dispose,_dispose_batch}`，`thread_lifecycle.py::{_close_client_owned,_forget_client}`，`process_tree.py`。

- 从 `_close_owned()` 和 helper 的关闭前路径移除同步 owner 文件读写。先在内存标记 CLOSING，立即进入原有 graceful close / terminate_owned；关闭前诊断不能占用事件循环。
- 实际进程退出确认后，先从 pool / active / clients / quarantine 中完成对应内存所有权收口，再安排 CLOSED 文件镜像。不要因 CLOSED 文件写不出而继续保留“活资源”配额。
- 后续 owner 状态文件使用已有 `control_io.diagnostic_call` 的有界 drain（现有队列 256），只携带小 owner 快照，不携带 prompt/Job 大对象；允许拥塞时合并或丢弃诊断更新。初始创建/执行身份记录仍保留，不能把所有 owner 写入一并删掉。
- 丢失最终 CLOSED 标记时，原启动恢复仍按 identity / PID start ticks 检查实际进程；不得仅因旧文件仍为 CREATED/CLOSING 就重跑模型或永久占槽。不新增 owner ledger。
- `/proc` 所有权扫描/信号辅助使用 Worker 内一个小型、独立的 cleanup executor，最多 1 个工作线程，只处理进程检查与信号，不执行 SQL、fsync、workspace 写入。保留已有按秒复用的 process_owners 快照，不为每个 Capsule 另开线程。仅将这些同步小函数投递过去；SDK client、异步 cleanup owner、超时及 `process.wait()` 仍在原事件循环，不能跨 loop 搬迁。目的是避免现有默认 I/O executor 全部等盘时，清理也排在其后；这条依赖在源码存在，事故中具体线程饱和比例仍未知。
- `_dispose_batch` 从串行等待全部退出改成最多 3 个并行清理，复用每个 Capsule 的 `_cleanup_task`。防止前一个清理耗尽 15 秒时，其余已可退出的资源还在串行排队；不做无界 gather。
- 若进程处于不可中断的内核等待，SIGKILL 也不能保证立刻退出。保留原隔离与禁止复用语义，不能超时即宣称成功，或不断启动替代进程扩大占用。

本机对实际 `Capsule._close_owned()` 做过短时故障注入：清理 timeout=20ms，owner 记录函数各阻塞约 80ms，整个调用约 156ms、事件循环首个 heartbeat 约 187ms，仍返回 CLOSED。**它验证的是同步 I/O 位于超时外、超时无法抢占该代码，不是生产耗时比例。**

### R3. 复用 `_reaper`，让它持续推进而不是依赖派发循环返回

模块：`jobs.py::{start,_dispatch_attempt,close}`，`capsules.py::{release,reap_idle}`。

- 进程恢复完成后，启动现有 `_reaper` 作为进程内周期协程，约 1 秒检查一次；沿用同一字段/生命周期，移除派发循环内单次重建方式。没有新服务、第二套定时系统或额外持久状态。
- 协程只负责已有 idle/closing/quarantined Capsule 的物理回收与小内存状态；不得先读 JobStore、写 safety 元数据或等待 settlement SQL。
- 正常健康 O2 保留原最多 30 秒 idle 交接窗口，允许 map→edit 同 Thread 快速接续；已经被下一阶段认领的不回收。真实 PRESSURE/CRITICAL 时，立即回收无后续运行所有者的 O2 idle，不保留该窗口；已运行的模型不因普通 PRESSURE 被取消。
- W3 READY、交易后 Operations、prepared resident 继续按原用途保护；CRITICAL 的既有应急语义保留。不能用清空全部 W3 READY 代替修复 O2。
- 退出流程停止周期调度，并等待已启动的原 cleanup task；不让新的周期循环使 `close()` 永久等待，也不抛弃正在执行的进程所有权操作。

**本机探针已复现：**仅让 CLEANING `_update` 等待 gate，`runtime.release` 就无法发生。前移一次 reap 启动不能覆盖该 gate 长期不打开的情况，必须测持续回收。

## 5. P0：减少无业务价值的同步写入与事务

### R4. Job 状态与事件同事务；O2 审计镜像退役

模块：`jobs.py::{_submit_owned,_update,_persist,_emit,_recover_snapshots}`，`job_store.py::{save,event}`。

1. 提供一个沿用现有短写 owner 的 JobStore 写入口，在同一个 SQLite 连接/事务内完成 Job/request 更新、必要 local_sessions 更新及对应 Job event。抽出连接内 helper，避免在事务里调用会另开连接的现有 `save()` / `event()`。
2. 原 FIFO、唯一键、事件 sequence、request SHA 和 FULL/WAL 持久性保持。提交成功后再 notify。**不把 SQLite 改为 OFF/NORMAL，不将最终业务结果当诊断丢弃。**
3. 按需去掉没有字段变化的状态更新。首次 thread/turn identity 仍及时落盘；RUNNING 再回报相同身份时不重复制造相同进度写入。
4. 对 `runtime-maintain-*` 的正常 O2 Job，取消运行链路上的 `audit/jobs/<id>.json` 镜像。JobStore 和已存在的 SDK result receipt 已是恢复依据；不要把该镜像改成另一套持续队列。旧 mirror 文件不批量删除，原 legacy importer 保留兼容，手动导出仍可按需生成。
5. pilot/case builder 有读取历史 mirror 的路径，故本轮不全局删除非 O2 镜像合同。O2 恢复入口也不能重新调用 mirror 后阻塞启动；终态 telemetry 文件作为现有有界诊断处理，计费/结果本身留在正式 Job 中。
6. 事件保持现有客户端合同：W3 `job.running` 会按 WorkerJob 解析，不能未经适配改成无法验证的任意 delta。保留必要身份与标量，继续排除 final_response/大 telemetry；非关键中间 CLEANING 事件无需单独保留。

`control_io.write_io` 当前入队实际统一使用 FIFO，不能通过调用处填写 `priority=0` 就抢占正在进行的 fsync。保留其 cancellation-safe 所有权，不用缩短 asyncio timeout 或抛弃后台写线程假装已释放资源；真正解除依赖的是先完成物理释放、缩短和减少需要串行的事务。

本机用实际 JobStore、`_update(CLEANING)` 和代表性 O2 Job，在临时库观测到 **2 次 BEGIN/COMMIT + 1 份审计镜像 + 1 条 event**。合并后同一必要状态变化应为 **1 次事务、0 份自动 O2 mirror**；不要仅凭 Windows 临时库毫秒数推算生产提速倍数。

### R5. 退役每轮 safety 元数据写入

模块：`jobs.py::_dispatch_attempt`，`resource_safety.py`，`startup_admission.py`。

- 直接移除派发循环的 `store.metadata('safety', ...)`。`resources()` 已读取同一 safety 文件，不需要其 SQLite 副本；这比“比较后少写”更简单。其他 metadata 业务键保持。
- 当前循环间隔最小 250ms，理论可产生约 4 次 FULL 提交/秒；实际频率受其他工作与 I/O 影响，不能将上限当事故实测次数。
- safety 读取、物理 reaper 与调度判断使用现有小快照，诊断来源仍是现有 controller。没有新缓存体系或观测数据库。

## 6. P1：保留付费回执，精简后续落盘与 O2 局部重复工作

### R6. completion receipt 不可一刀切异步化

模块：`capsule_child.py::save_completed_fact/execute`，`result_receipt.py`，`sdk_runtime.py::_SdkTurnHandle`，`jobs.py` 的 timeout / recovery / forced failure 路径。

- 第一份有效 SDK completion receipt 保留原 fsync、原路径、原身份与截止时刻校验；它使“模型已成功、控制面尚未结算”可恢复，不能为了提前 kill 而丢失付费结果。
- 当前 callback 和最后发送 result 前，会对同一路径各 commit 一次。对普通 O2，第一份已含业务结果的回执作为不变的成功依据；第二份仅为 telemetry/timing 丰富化时，改由正式 terminal Job 一次承载，避免重复 fsync 完整结果文件。正常返回的费用数据仍保留；崩溃缺失的 usage 复用现有按原 Thread/Turn 读取的恢复能力，标记未知，不能填零。
- 先针对 O2 实施并验证；W3 observation/stream/Operations 的合同不在未验证情况下套用该改法。不得把完整模型产物替换成只有“成功”二字的通知。
- 若第一份必要回执本身遇到存储硬阻塞，不能承诺全部完成链路零等待；应测它的实际耗时，并靠已修复的及时回收和下面的启动余量限制避免继续放大压力，不新增 RAM-only 成功账本。
- 原成功 receipt / `_pending_finish` 已证明按时完成时，CRITICAL 取消、镜像失败或后处理超时不能将其改成基础设施失败并再付费执行。复用已有按身份读回执的分支，保持 `_settlement_planned` 的一次性恢复代次。

### R7. O2 本地准备仅修可见的重复工作，不重写发布架构

模块：`persistent_runtime_v2/maintenance.py`、`worker_receipts.py`、`journal.py`，`workflows/codex_event_library/remote_runner.py`、`event_library/{compiler,repository}.py`。

- `maintenance.py` 中 prompt 文件已存在且相同时直接跳过写入；内容不同仍报 immutable conflict。当前代码校验相同后仍 `write_text`，恢复时会重复写同一份资产。
- 复用原 frame / Frozen View / phase Job / 有效 Bundle，禁止因本次中断重新冻结全周期或另起成功阶段。不能跨不同 Library base 或不同页共用旧 Frozen View。
- 保留现有事务外 Native 编码、checkpoint 引用复用、fresh/retry 查询索引和轻量模式直接追加发布。本轮没有证据支持大改分页、建立新的快照服务、全量缓存 Event Library 或放松身份检查。
- Native 发布、Reference 激活和 Runtime settlement 继续各自原有短事务及桥接，事务内不做 HTTP、文件下载/导出、等待 Worker。必要发布事务不能被拆成先暴露半个 Library 再补 Fact。
- 原每任务约 20 秒租约续期是防重复所有权的必要开销；不为事故缩短成高频心跳，不把租约取消，也不把 33 个任务长时间合并到一把跨库大事务中。
- 原 Native logs/thread-store 的 locked/pool timeout 是实在故障现象，但也符合磁盘失速的下游表现。先修释放链条；未解释清楚的 Rust 全局池/日志架构不在本轮推测性重写。

## 7. P1：有限的并发约束补首峰余量，不能代替 P0

单是修好完成后退出，不能证明 15:00 尚未完成任何模型时的并行峰值必然安全。启动并发 3 只限制 STARTING，不限制 RUNNING、idle、关闭中仍未消失的 Native。需要一条轻量、可量化的 O2 驻留边界作为补充。

### R8. 复用 Worker 准入入口，约束实际 O2 驻留而不是维护流程数

- Coordinator 的 32 线程保持传输职责，不把整个 Maintain 包含等待模型的生命周期串成 2/3 条工作流。当前同 ticker 页与阶段的依赖保持，独立 ticker 仍并行。
- 在既有 Worker background 排队与 Capsule 启动准入处，增加一个 O2 常驻执行预算：包括已获准启动、RUNNING、保留交接窗口及尚未确认退出的 O2 Capsule；不能仅数逻辑 Job RUNNING，也不能把已物理退出但还等 terminal SQL 的 Job 算成占用内存。
- 预算复用已有 pool/启动所有者的小标量，禁止每次调度扫描全机 PID/PSS 或读全部历史 Job。共享一个有界额度，不为每个 ticker 建资源状态机。
- 同 Thread 已有健康 Capsule 的下一阶段复用不新增额度；真正需要新建 Native 时才等预算。无额度的 Job 保持原 queued 身份、wait_reason 只在变化时更新；**不能先开始 START_THREAD 超时计时，再把容量等待算作模型/启动失败。**
- 按用户确认固定为 12 个 O2 驻留额度。主机可用余量仅作观测；3GiB 不得作为任何准入、等待、暂停或发布门禁。不修改全局 cgroup 限额、全局 controller 阈值或原有全局保护机制。
- 不以调大 20GiB/30GiB 上限、永久减少 W3 READY、定期重启或取消正常在途 O2 来换取表面健康。若共享浏览器已吃掉余量，控制新的后台 cold start，不能假设只设置 O2 数量就覆盖全部主机压力。

### R9. stale 信号的局部修复

- 显式区分“新鲜 NORMAL”和“stale/unknown”；stale 不得覆盖最后已知 PRESSURE/CRITICAL 并被当作已恢复。
- stale 时暂停投机 READY 补货；O2 新 cold start 结合上述驻留额度及现有本机 PSI/准入能力决定是否等待。不能把失联控制器变成全部实时研判、交易及恢复的永久硬门禁。
- 已运行任务、物理回收和原结果结算继续推进；真正持续压力采用原有级别与恢复迟滞，不另加多层阈值状态机，也不让投机补货与回收互相等待。
- 本次没有历史 safety 文件，不能声称已证明事故由 stale 放行造成。修复依据是当前失效语义及可复现的 controller 失联场景。

## 8. 次优先级与明确不扩大的范围

### R10. Fast B 的独立释放

实际 Fast 源码 `persistent_runtime_v2/fast_execution.py::_consume` 在整个 race 结束后才统一安排 ACK / B resident release。B 自身结果已验证并以原分支身份持久提交后，就可进入原 `w3_resident_release` / ACK 路径，不必等 A；A 如需 Operations，继续保留原用途。

复用原 result commit、resident release、ACK 和幂等检查，不增加 Fast 专用回收器。该项代码问题明确，但没有生产 Fast Case 将其归因到本事故；安排在公共释放修复之后，不作为 O2 首峰主因。

BroadTape 失败积压/IBKR 错误历史的边界、浏览器常驻工作集和新 Native 二进制成本仍值得其所属专项验证；本轮不把它们合并为 O2 事务重构，不借机全局改数据保留或删消息。

## 9. 实施顺序与验收

| 批次 | 执行粒度 | 必须验证后再继续 |
|---|---|---|
| A | R1 + R2 + R3：公共物理释放与 reaper | 释放不等待 SQL/owner 文件；重复取消、隔离与所有权测试通过 |
| B | R4 + R5：Job 单事务、O2 mirror 和 safety 写退役 | 原 Job/SSE/HTTP 合同、启动恢复及事件唯一序号通过；无模型重复执行 |
| C | R6 + R7：O2 回执写放大、恢复重复准备 | 成功结果、费用未知/补齐、页及 Reference/ACK 一致性通过 |
| D | R8 + R9：同负载采样与有限驻留准入 | 验证固定 12 个驻留额度，确认没有新增内存余量门禁、无效等待或超时消耗 |
| E | R10：Fast B | B 先完成及时退出；A 的 Operations、迟到分支和重复交易保护不回退 |

### 必要的故障测试

1. **写盘阻塞矩阵：**分别卡住 CLEANING/terminal SQL、Job event、audit mirror、owner file、telemetry 和 safety persistence。资源释放不等非必要项；正式结果只在必要提交后可消费。
2. **回收持续性：**派发 SQL 持续等待期间，已 idle 的多个 Capsule 仍按既定窗口退出；第一个关闭卡住不阻止其他关闭。循环取消/重启只保留一个 reaper。
3. **默认线程池被占满：**物理所有权检查/信号仍可推进，事件循环 heartbeat 不因 owner 文件写入卡住。用 gate 验证先后次序，不用脆弱的毫秒精确断言。
4. **取消与 PID 安全：**普通取消、重复取消、graceful close 失败、PID 重用、脱离进程组后代、D-state 式无法确认退出。只有原 identity/start ticks 进程受影响；隔离未解除不复用原额度。
5. **成功回执优先：**模型完成后、terminal SQL 前终止控制面；原 completion receipt 恢复原结果，模型调用数不增加。已成功者不因 CRITICAL/diagnostic timeout 消耗一次新付费尝试。
6. **原子提交：**Job 更新与 event 插入任一失败整笔回滚；重复 submit、SSE 重连、已 ACK event、manual recovery 的旧合同保持。
7. **O2 正确性：**fresh / 一次 retry / 过期 DROP、空输入 NOOP、某页失败其他页继续、已发布但激活/ACK 中断。Canonical 与活动 Reference 无遗漏、重复或提前可见。
8. **资源预算：**额度等待不变成 START_TIMEOUT；warm reuse 不多占额度；closing/quarantine 真正未退出者仍占额；真实 W3 优先级不回退。
9. **读端：**正常 Maintain 的 Runtime CDC/Read 投影继续；不跳事件、不重置读库。检查是否产生不必要的重复更新，与一次性历史清理成本分开。

复用现有 `test_worker_resource_budget.py`、`test_persistent_runtime_worker_receipts.py`、`test_o2_finite_lifecycle.py`、`test_closed_runtime_235.py`、`test_normal_o2_boundaries.py`、`test_runtime_orchestration_recovery.py` 和 Worker 生命周期现有用例，补上上述实质缺口，不以新增大量镜像实现的测试凑数量。

### 资源与效率验收

- 先用无真实模型的 SDK fixture / 本地受控负载验证逻辑；不得在生产启动另一组测试 Native 与真实维护叠加。需要模型观测时，观察获准的真实自然周期，原成功 Job 不重复执行。
- 使用已有脚本/短窗口 JSONL，约 5–10 秒一组：主机 available/anon、aggregate/Worker anon/file、memory high/PSI、磁盘 await/队列；按 owner→PID/start_ticks 抽取 PSS/USS，分 Capsule Python、Native、code-mode/MCP/工具后代与 lifecycle helper。PSS 不与 Docker working-set 混算，历史 CLOSED 行数不算活进程数。
- 同负载至少包含多 ticker 首批启动、map→edit→review 接续、模型完成但 SQL 被卡住三个阶段。旧/新 Native 对照必须使用相同 cohort、工具轨迹、READY 数及内存口径；不重演整机失速。
- 终态已有 resource_receipt 增加少量 `release_started`、`physical_exit_confirmed` 或 `idle_handoff` 时间/耗时；保留旧 cleanup_ms 兼容，但明确它包含其他等待。只在原终态提交写一次，不新增逐次采样 SQL 或审计表。
- 受控 I/O 故障下，终止请求应在不等待非关键写入的情况下发出；可运行进程沿原 15 秒清理预算退出。正常模式未被认领的 O2 idle 不超过约 30 秒窗口；真实压力时不等该窗口。不能对内核 D-state 承诺 15 秒内必然退出。
- 完整 Maintain 应正常成功/按有限失败收口，不留下无限 Pending；记录总用时、每阶段排队/运行时间、有效模型请求数、峰值驻留数。新旧效率比较先扣除原事故的无效 I/O 滞留，不能用“故障版本很慢”证明任意低并发合理。
- 同期 Runtime 非模型延时以自然有效样本验证 p50<5 秒、p95<10 秒；缺失和未完成记 unknown，不记零。CPU/磁盘无长时间高压平台才算恢复，单看 available 一次回升不够。

## 10. 事故任务恢复与后续发布约束

- 后续实施从上面的实际镜像/增量基底开始，保留 Fast、tier、消息源及其他已部署修正。按正式 release Owner 和锁做角色最小切换；本轮未请求执行该操作。
- 恢复前按本次事故 Job ID 小集合核对旧进程所有权、有效 SDK result receipt、阶段 Bundle 和 Native 发布版本；不机械将全部旧 FAILED/running 改 queued，不重放历史交易。
- 本维护周期仍有效、已有成功阶段者复用原 Job/产物续跑；已正式发布者只补活动 Reference/ACK，不 DROP 已发布 Fact。无有效结果且已经错过有效周期/有限恢复机会者，沿原 DROP_INVALID 退出，不滚动续期或补建历史 Maintain。
- 不全历史扫描补费用、重建所有审计 JSON、清空原 Library 或为这次事故新增迁移账本。必要使用现有按 Thread/Turn 的 usage 恢复，只处理选定原 Job。

**重要业务冲突/待决策：目前没有新的业务决策项。** O2 驻留额度已由用户固定为 12；正常交接窗口内的回收测试与发布批次属于已有授权方向下的工程选择。首次匿名峰值完整分摊及新 Native 同负载成本仍是证据缺口，不能在本轮方案里写成已证明或以猜测制定“安全并发”。它们不阻碍先修已证实的同步写入/释放缺陷，但完整资源验收需要补齐短窗口实测。

## 11. 证据位置与本轮变更范围

原始事故证据：`D:/DoxAgentBacktest/oom-incident-20261210/`，本轮未改写。

补充证据：`D:/DoxAgentBacktest/o2-maintenance-resource-plan-20261210/`：

- `production-source-hashes.json`：22 个关键文件的现役/本地 hash；4 个不同文件的实际源码和 diff。
- `release-order-fault-probes.json`：CLEANING gate 阻塞释放、owner 同步写位于 cleanup timeout 外的本机探针。
- `update-write-count-probe.json`：真实 JobStore 更新的事务数与 mirror 观测。
- `job-payload-sizes.json`：两天已保存 O2 Job 的序列化尺寸统计。

以上探针只使用临时目录、临时库和 fake SDK/进程方法；没有实例化真实模型执行、没有修复生产任务。仓库本轮仅新增本方案 MD，未修改业务源码、提示词、changelog 或部署配置。
