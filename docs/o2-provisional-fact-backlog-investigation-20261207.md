# O2 / Provisional Fact 历史积压现状与根因排查

日期：2026-12-07。状态：**只读排查完成，待用户审查；未修改业务代码、提示词、配置、事实状态或生产任务，未调用模型或下单。**

文中展示时间为北京时间；任务 ID、原始回执及 SQL 字段中的时间保留 UTC。主统计来自北京时间 **18:24–18:31** 的连续只读取证，未编译项分类补证至 18:35；18:32 复核总数为 65,425，说明采集期间生产仍在正常产生新记录。各快照不是跨数据库的原子快照，不把不同时间点的新流量当成统计冲突。

## 1. 结论与问题性质

**这不是一个“每天 O2 都没运行，所以堆了六万多条待处理事实”的单一故障。主要问题是未解决状态没有正常出路：历史 Delta 已被接纳或判为 KEEP_PENDING，之后又被幂等过滤永久跳过；与此同时，有效但不属本 ticker 的内容也使用 KEEP_PENDING，持续沉淀在同一待处理池。**

| 结论 | 生产证据与判断边界 |
|---|---|
| 当前积压确实存在，且长期累积 | 主统计 65,424 条 PENDING；57,854 条创建于 11 月 30 日以前，24,606 条创建于 11 月 7 日以前。最早 MU 9 月 11 日。不同日期的年龄比较采用明确 UTC 截点，见第 4 节。 |
| 最主要的机制缺口已确认 | 65,156 条，占原始 PENDING 的 **99.59%**，当前生产编译器会因相同 atomic version/signature 跳过。其中 64,858 条已有 KEEP_PENDING 判定；298 条只创建了 Delta，尚无发布结算。 |
| 这不意味着 65,156 条都应反复送模型 | KEEP_PENDING 混合“有效但不相关/背景性内容”与“相关但边界待解”。前一类可能应该长期留审计、退出活动义务；后一类才需要有条件重审。当前账本缺少足够原因，无法可靠给两类分配全量数量。 |
| 不是大面积已固化但漏回写 | 全量复算 Runtime→O2 的生产签名，未发现与当前原子匹配的终态映射仍为 Runtime PENDING。当前活动 Canonical Library 中，完整业务内容精确匹配为 0，单独命题文字匹配仅 3 条；语义改写重复仍需抽样复核。 |
| 重复写入不是数量的主要解释 | 同一 source_message_id/candidate_index 有主键幂等；PENDING 中相同完整候选签名的冗余仅 33 条，归一化命题文字的冗余为 64 条。存在多个来源换写法的语义重复可能，不能据这两个精确检查宣称语义重复为零。 |
| 新版 O2 会运行，也会固化新事实，但不能自然消化这批旧集合 | 今天 INTC/MU/NBIS/COHR 的新版周期 Maintain 全部 SUCCEEDED，却分别仅结算 9/21/29/10 条；其历史集合绝大多数不再进入新 Delta。新输入仍大量产生 KEEP_PENDING。 |
| W1 巨量上下文事故已止住，O2 正确性债务仍在 | 本轮窗口模型可见集合合计 276 条，未恢复六万条回灌。Reference Review 和活动库版本也在推进；这两点都不能证明历史事实已固化。 |

建议优先修正 **Pending 的业务分类与已有未解决 Delta 的承接方式**，再决定历史重审范围和节奏。直接清 PENDING、强制标 PROCESSED、重跑全部历史或只增加 O2 并发，都缺少依据。

## 2. 取证范围、版本与证据入口

### 2.1 当前拥有事实的系统

生产事实账本是新加坡主机的 `/data/runtime/runtime.sqlite3`，并非 Supabase 中的同名远端表。先做过 Supabase 元数据只读核对，相关远端表主要是终态 Case/Daily Close 投影，不能拿它代替本地 Runtime 与 Event Library 的事务状态。

- Scheduler 容器：`ba6c7bec02f2…`；镜像 `sha256:749d812a49d8ccbd6aae7c25631bbbe1c469dd4c0536c2952e68e94f1a3da1ea`。
- 启动：2026-12-07 09:25:37，restart_count=0。
- Control：`/data/initialization/control.sqlite3`；活动 Event Library 路径从每个 ticker 的实际 active revision 解析，逐个打开对应 `US/<ticker>/event_library.sqlite3`。
- 27 个已激活 ticker 均为 LIGHTWEIGHT；26 个 RUNNING，SMMT 为 PAUSED；ASTS 为 INITIALIZING，不纳入已激活事实维护范围。`schedule235` 有 26 个 ticker。
- 从运行容器直接读取了 29 份源码/提示词文件，保存内容及 SHA-256；规范化换行后均与本地相应文件一致。不能仅凭服务器 Git HEAD 推断正在运行的代码。
- 本地 HEAD 记录在 metadata.json。现有工作区有大量其他任务的修改与删除，本轮未 reset、stash、切换分支或覆盖它们。

### 2.2 本轮可复查证据

以下文件均在 [本轮证据目录](../artifacts/audits/o2_backlog_20261207/)：

| 编号 | 文件 | 可核对内容 |
|---|---|---|
| E1 | [metadata.json](../artifacts/audits/o2_backlog_20261207/metadata.json)、[inventory.json](../artifacts/audits/o2_backlog_20261207/inventory.json) | 容器版本、数据库 schema、事实与任务总量、生产源码内容及 hash |
| E2 | [runtime_state.json](../artifacts/audits/o2_backlog_20261207/runtime_state.json) | 全 ticker 日/月分布、来源消息数、精确重复、729 个正常 Maintain 摘要、失败回执、最近冻结集合和逐页结算 |
| E3 | [event_state.json](../artifacts/audits/o2_backlog_20261207/event_state.json) | 全量 PENDING 生产签名复算、当前 Delta/mapping 分类、示例身份、活动库版本、历史批次与执行状态 |
| E4 | [verification.json](../artifacts/audits/o2_backlog_20261207/verification.json) | 来源完整性/准入排除、当前可见窗口、Canonical 内容比对、Reference Review 历史、实际 Worker 回执及已产出 Bundle 文件 |
| E5 | [causal_probe.json](../artifacts/audits/o2_backlog_20261207/causal_probe.json) | 生产编译器的内存复现、未发布旧批次、今日新 Delta 的实际结算、Control 和活动任务状态 |
| E6 | [unmapped_state.json](../artifacts/audits/o2_backlog_20261207/unmapped_state.json) | 无自身 Delta 记录的再分类，含同签名代表项、暂停 ticker、截止后新事实及准入排除 |
| E7 | [source_contracts.json](../artifacts/audits/o2_backlog_20261207/source_contracts.json)、[production/](../artifacts/audits/o2_backlog_20261207/production/) | 补充生产周期编排、Reference 与 KEEP_PENDING 提示词合同 |

每个探针源码与结果 JSON 同目录；`run_probe.py` 通过 SSH 将只读 Python 送入当前 Scheduler，结果仅落到本地。连接使用 SQLite `mode=ro`、`query_only=on`；Event Library 业务读接口使用 `read_only=True`。没有执行维护入口、触发模型、启动新任务或更新生产表。内存复现仅把编译器的保存边界替换为内存列表。

历史材料另对照 [11 月正常 O2/历史保留修复回执](runtime_normal_o2_history_retention_implementation_release_20261128.md)、[12 月 7 日 Runtime 事故回执](runtime-nonmodel-latency-and-provisional-incident-20261207.md)。历史回执用于时间线，不作为当前健康证明。

## 3. O2 全生命周期与实际编排

### 3.1 产生、身份及归属

| 环节 | 当前实现 | 与本次积压的关系 |
|---|---|---|
| 事实产生 | FULL 历史路径与轻量 W3 在 NEW 结果后写 `delta_candidates`；W1_R3 也能提取候选。候选合同每次最多 12 条。 | 当前 PENDING：W3 41,091 条，W1_R3 24,333 条。不同来源的不同描述可以产生不同候选。 |
| 入库身份 | `candidate_identity = runtime-v2-msg:<source_message_id>:<candidate_index>`；已存在即返回，不再次插入。候选内容另有 runtime_signature。 | 重试同一索引不会无限增加行数；身份幂等不等于跨来源语义去重。 |
| 临时编号 | 按 ticker/trading_date 分配临时 E# 与 snapshot_version。 | 它不是 Canonical Event 身份，也不表示一条候选已经固化。 |
| 周期归属 | 新插入时记录 maintenance_period_id/end，使用真实插入时刻；旧行保留原有可见日/边界信息，不被重新赋予寿命。 | 当前大量旧行没有新周期字段，仍可被正常 O2 的历史候选收集读取。 |
| Library bridge | 已发布事实的临时展示桥接使用 `already_published=True`，直接入 PROCESSED。 | 全量 PENDING 没有 `library-bridge:` 行；不能用桥接记录解释六万条积压。 |

Owning source：[service.py](../src/doxagent/persistent_runtime_v2/service.py)、[repository.py](../src/doxagent/persistent_runtime_v2/repository.py)、[schema.py](../src/doxagent/persistent_runtime_v2/schema.py)、[daily_index.py](../src/doxagent/persistent_runtime_v2/daily_index.py)。

### 3.2 模型可见性与正常 Maintain

1. W1/Selection 通过 `fact_periods.visible_pending` 读取**当前维护周期及前一周期交接窗口**；SQL 先过滤时间、状态与准入排除，再解码。旧行还受原可见日约束。轻量 Case 在获得 W1 资格时冻结 Reference/有效 Provisional，后续读取沿用冻结身份。
2. `schedule235.reconcile` 按真实市场维护边界独立生产 Maintain：工作日 ET02、周五收市边界、周日 ET18 等；不等待 Sweep/W3/Selection 全局屏障。同 ticker Maintain 串行，普通后台池执行。
3. 新周期任务的 `freeze_candidates` 用计划 cutoff（`created_at < cutoff`）及 rowid highwater 冻结该 ticker **全部合格历史 PENDING**；没有“只维护本日”的过滤。排除 admission_exclusions/invalid_admissions。旧非 period235 任务仍保留其旧冻结时钟语义。
4. `_frame` 持久化固定候选与 base revision。按 Runtime 候选签名选代表项，再分为最多 128 个代表项一页；保留 signature_members，以便代表项成功后连同同签名行一起 ACK。
5. `RuntimeDeltaBatchAdapter` 把页转换为 atomics，读取源 Case 的发布时间/来源，生成 O2 业务签名。Runtime 原候选签名和 O2 atomic 签名不是同一个 hash，不能直接混比。

Owning source：[fact_periods.py](../src/doxagent/persistent_runtime_v2/fact_periods.py)、[schedule235.py](../src/doxagent/persistent_runtime_v2/schedule235.py)、[normal_o2.py](../src/doxagent/persistent_runtime_v2/normal_o2.py)、[maintenance.py](../src/doxagent/persistent_runtime_v2/maintenance.py)、[daily.py](../src/doxagent/persistent_runtime_v2/daily.py)。

### 3.3 固化、Reference、激活与 ACK

- DeltaCompiler 接收当前页的新 snapshot，先做已有 atomic 的 version/signature 检查，然后建立新 DeltaBatch。只有新批次 items 被该轮增量模型处理。
- O2 正常阶段为 Candidate Map → Incremental Edit → Reference Review；无新 Delta 但有到期 Event 时，也可只运行 Reference Review；两者皆空则直接 NOOP。
- 模型的 Fact `consumes_delta_ids`、`DUPLICATE_FACT`、`DROP_INVALID` 成为已解决记录；`KEEP_PENDING` 留下 PENDING。缺失、多重或冲突的映射也会由仓储兜底转 KEEP_PENDING。
- Native 发布在 Event Library 事务内落入 Canonical Event/Fact 修订、Delta 结果及 atomic mapping，再推进版本。没有库内容变化的发布可沿用原版本，PARTIAL 是允许的有效结果。
- Reference View 由已发布 Event 的 `include_in_reference_view` 编译；Reference Review 自有审查时钟和决策账本。一个事实被保留为 Pending，不会自动出现在 Reference View；一个 Event 不在 Reference View，也不等于其事实没有固化。
- 每页通过本页 RESOLVED Delta 和相同签名终态 mapping 收集 resolved identities；分页 checkpoint 保存后继续下一页。所有页结束后激活新的 Runtime bundle，再由 `_consume` 只对 resolved 集合将 Runtime 行标为 PROCESSED。LIGHTWEIGHT 跳过 O3，并不代表跳过 O2。
- Control 激活先于 ACK；中断后可识别已激活 maintenance_id 并补做消费。这是现有幂等恢复能力，不应在修复中破坏。

Owning source：[delta_compiler.py](../src/doxagent/event_library/delta_compiler.py)、[Event Library repository.py](../src/doxagent/event_library/repository.py)、[remote_runner.py](../src/doxagent/workflows/codex_event_library/remote_runner.py)、[compiler.py](../src/doxagent/event_library/compiler.py)、[maintenance.py](../src/doxagent/persistent_runtime_v2/maintenance.py)。

### 3.4 失败处理与恢复边界

ReceiptWorker 固定 Worker 身份、请求、原 Job 与付费结果；中断恢复优先复用回执，不盲目重发。维护按阶段计数并退避，基础设施异常可重新排队；后台恢复器周期性扫描 FAILED，按白名单恢复临时错误或特定兼容故障。页回执存在的页不重复执行，激活冲突需要原 base/CAS 检查。

这套机制主要恢复 **任务/阶段失败**。它不自动恢复一个已经 SUCCEEDED 的部分发布任务中未解决的 Delta，也不会因 Runtime 行仍 PENDING 就强制重新打开其旧批次。旧 SUPPLEMENTAL 在 11 月已行政退役，保留原始审计与 PENDING，不是另一条仍能后台消化积压的执行通道。

Owning source：[worker_receipts.py](../src/doxagent/persistent_runtime_v2/worker_receipts.py)、[journal.py](../src/doxagent/persistent_runtime_v2/journal.py)、[maintenance_recovery.py](../src/doxagent/persistent_runtime_v2/maintenance_recovery.py)。

## 4. 实际规模、时间分布与增长

### 4.1 逐 ticker 主统计

下表原始 PENDING/年龄/来源数取 E2；同签名跳过数取 E3；模型可见数取 E4。它们属于同一段连续取证窗口，各子字段有自己的观察时间。`30日截点前`明确指 `created_at < 2026-11-07T00:00:00Z`，不是四舍五入的实时年龄。ABSI/LAES 无 PENDING，仍列出以说明范围。

| ticker | 原始 PENDING | 30日截点前 | 最早创建日 UTC | 源消息数 | 同签名旁路 | W1有效可见 |
|---|---:|---:|---|---:|---:|---:|
| INTC | 16,725 | 7,698 | 2026-09-22 | 7,229 | 16,704 | 57 |
| MU | 12,578 | 6,034 | 2026-09-11 | 5,293 | 12,458 | 44 |
| NBIS | 10,270 | 3,092 | 2026-10-18 | 4,068 | 10,261 | 45 |
| BE | 7,079 | 2,869 | 2026-09-22 | 2,914 | 7,061 | 22 |
| COHR | 6,011 | 2,055 | 2026-10-18 | 2,217 | 6,007 | 10 |
| CEG | 3,620 | 948 | 2026-10-19 | 1,479 | 3,611 | 9 |
| IONQ | 2,898 | 489 | 2026-10-29 | 1,305 | 2,886 | 14 |
| SNOW | 2,353 | 695 | 2026-10-19 | 908 | 2,343 | 15 |
| RKLB | 1,719 | 490 | 2026-09-17 | 776 | 1,716 | 0 |
| ONDS | 1,107 | 236 | 2026-10-19 | 488 | 1,103 | 4 |
| COIN | 823 | 0 | 2026-11-25 | 453 | 804 | 26 |
| USAR | 89 | 0 | 2026-11-30 | 43 | 89 | 6 |
| SECZ | 65 | 0 | 2026-11-30 | 31 | 59 | 6 |
| UAMY | 29 | 0 | 2026-11-30 | 18 | 27 | 2 |
| SMMT | 16 | 0 | 2026-11-27 | 11 | 1 | 0 |
| ALM | 11 | 0 | 2026-12-01 | 7 | 6 | 5 |
| QUBT | 9 | 0 | 2026-12-07 | 4 | 0 | 9 |
| CGEM | 5 | 0 | 2026-12-06 | 1 | 5 | 0 |
| IVA | 3 | 0 | 2026-12-04 | 1 | 3 | 0 |
| KOD | 3 | 0 | 2026-12-04 | 2 | 3 | 0 |
| PRAX | 3 | 0 | 2026-12-01 | 2 | 3 | 0 |
| XENE | 3 | 0 | 2026-11-29 | 1 | 3 | 0 |
| ACHR | 2 | 0 | 2026-12-07 | 1 | 0 | 2 |
| RGNX | 2 | 0 | 2026-12-02 | 1 | 2 | 0 |
| GPCR | 1 | 0 | 2026-12-04 | 1 | 1 | 0 |
| ABSI | 0 | 0 | — | 0 | 0 | 0 |
| LAES | 0 | 0 | — | 0 | 0 | 0 |

合计 **65,424** 条 PENDING，来自 **27,254** 个源消息；平均每个有待处理候选的源消息约 **2.40** 条 Fact。INTC 的 16,725 条来自 7,229 个源消息，约 2.31 条/消息。因此上万条在多月持续抽取、低结算率下数学上完全可能；行数本身不是重复生成的证据。业务上它不应作为无限活动队列持续保留。

当前原始总数包含 MU 的 **88 条被准入排除的 PENDING**；扣除后为 65,336 条。SMMT 的 16 条处于显式暂停范围。它们需要在指标里独立展示，不应归咎为当前调度未运行。276 条是当前模型可见集合，不是全部仍有维护义务的数量。

### 4.2 当前存量的创建月份

| 创建月份（UTC） | 当前仍 PENDING | 当前 PROCESSED |
|---|---:|---:|
| 2026-09 | 2,976 | 1,969 |
| 2026-10 | 13,066 | 5,601 |
| 2026-11 | 43,386 | 24,724 |
| 2026-12，截至本轮 | 5,996 | 4,088 |

这是**当前存活行的创建 cohort**，不等于当月末历史 backlog，也不能据 PROCESSED 的创建月推断当月何时完成维护；已处理集合还包含桥接等来源。完整逐日分布保存在 E2 `by_day`，避免在正文堆出数百行。

| ticker | 9月仍待处理 | 10月仍待处理 | 11月仍待处理 | 12月仍待处理 |
|---|---:|---:|---:|---:|
| INTC | 518 | 5,107 | 10,010 | 1,090 |
| MU | 1,643 | 3,070 | 7,100 | 765 |
| NBIS | 0 | 1,714 | 7,422 | 1,134 |
| COHR | 0 | 895 | 4,674 | 442 |

### 4.3 可定位的演化过程

1. **9–10 月已形成未解决存量**：最早待处理事实为 MU 9/11、RKLB 9/17、INTC/BE 9/22。INTC 最早示例是 CNN Fear & Greed Index 的大盘事实，说明池内并不全是应固化的公司核心事实。源码历史显示相同签名即跳过的核心逻辑在 8 月已存在，不能把问题起点归为本次 23h 改造。
2. **11 月是主要沉淀月份**：当前 43,386 条来自 11 月。历史任务存在模型容量、Worker 清理隔离、磁盘 I/O、历史库路径退出、STALE_BASE 和输出校验失败等多种异常；这些会留下从未成功发布的 Delta，也会减慢结算。
3. **11/28 的修复改变了接管方式，没有完成历史消化**：既有回执明确保留约 60,882 条 PENDING、退役旧补充通道，交给正常 O2 有限页处理；该回执已经把长期吞吐列为未验收项。
4. **11/29 之后正常窗口能处理部分新/旧输入，但很快出现大量空结算页**：INTC 11/29 正常接管结算 1,256 条，此后最近任务反复出现 120 多页而仅少量结算；MU 同日结算 644 条。说明“完全没有能力处理旧事实”不准确，但没有覆盖掉剩余未解决集合。
5. **12/7 23h 改造扩大模型可见性造成过一次独立事故**：过期 PENDING 被重新放入 W1，上下文和费用暴涨。当前可见性已修复，本轮没有重现全历史回灌。原回执的 65,346 与本轮 65,424 观察时间、活动 ticker 范围不同，不应把差值当成稳定增长速率。

没有完整历史每日账本快照，本轮不构造精确每日净增长曲线。可确认的是：早期候选一直存活、正常 Maintain 多次成功仍保留同一集合、11 月 cohort 占大头，而非最近一次发布突然生成全部积压。

## 5. 根因一：未解决 Delta 被“已见过”过滤永久旁路

### 5.1 代码闭环

生产 [delta_compiler.py](../src/doxagent/event_library/delta_compiler.py) 的 `compile` 对每个 atomic 读取 `runtime_atomic_signature`，只要 `(version, signature)` 相同就 `continue`。

该查询在 [Event Library repository.py](../src/doxagent/event_library/repository.py) 中：

1. 先从最近 `delta_items` 返回 version/signature；**不检查 status 或 resolution**。
2. 没有 Delta 行时，从 minimal branch 保留的 `runtime_atomic_mappings` 返回相同二元组；**不检查 disposition**。

所以，旧批次尚未发布的 PENDING、已部分发布的 KEEP_PENDING、仅保留映射的 KEEP_PENDING，都能让新窗口生成的 batch 不包含它。`remote_runner.run` 又只处理当前 batch items 和到期 Reference candidates，不会顺便把别的旧 Pending batch 纳入。

另一方面，维护结算只认可 RESOLVED 或相同签名的终态 mapping。于是形成：

```text
Runtime PENDING
  → 正常 Maintain 重新冻结
  → Adapter 得到同一 atomic version/signature
  → Compiler：已见过，跳过
  → 新页无对应 Delta；可能 NOOP / 仅 Reference Review
  → 没有 RESOLVED / 终态 mapping，不能 ACK
  → Runtime 继续 PENDING，下一轮重复
```

这是持久化未解决义务与增量幂等之间的缺口，不能靠修复 W1 可见性或再次触发正常 Maintain 消除。

### 5.2 全量分类

| 类别 | 当前行数 | 实际性质 |
|---|---:|---|
| 相同签名、当前 Delta 仍 PENDING | 35,338 | 其中 35,040 有 KEEP_PENDING，298 尚无 resolution |
| 相同签名、仅有 KEEP_PENDING mapping | 29,818 | 旧 Delta payload 已由 minimal branch 退出，但未解决身份仍在；新批次照样跳过 |
| 无对应 Delta / mapping | 268 | 不能整体称为遗漏：含准入排除、同签名代表项的别名、暂停 ticker 及截止后新事实，见第 6 节 |
| 签名变化 | 0 | 没有证据表明这些旧候选会通过内容版本变化自行重新进入模型 |
| 相同签名终态 mapping、Runtime 仍 PENDING | 0 | 当前 active lineage 未发现大规模漏 ACK |

E3 对每条候选按生产 Adapter/atomic signature 函数复算，未发现 Runtime 原候选签名与自身内容不一致。无源 Case、ticker 归属错误均为 0。原始源对象可能外置为 NativeContent；只查内联 `$.source.published_at` 会误判源缺失，本轮已解码外置内容后核验。

### 5.3 不写库的生产代码复现

INTC、MU、NBIS、COHR 各取 2 条真实未解决 atomic，调用当前容器的生产 DeltaCompiler，只将最终保存动作替换为内存收集。四组均为：**输入 2，输出 0 个 Delta，状态 FINALIZED_NOOP**。结果见 E5 `in_memory_compiler_reproduction`。没有启动模型、维护任务或真实发布。

需要特别注意：数据库有全局唯一索引 `idx_delta_runtime_identity(runtime_scope,runtime_atomic_id,runtime_atomic_version,runtime_signature)`。**不能只删掉 continue，把同一 atomic 再插入一个新 batch**，否则会触发唯一键冲突；也不能伪造 atomic version 来绕过身份约束。修复应明确复用/承接已有未解决 Delta 的合法方式。

## 6. 根因二：KEEP_PENDING 是混合池，持续接纳而缺少退出/重审语义

### 6.1 业务合同本身允许大量有效背景内容留下

生产 Incremental Edit 提示词明确要求：对于有效但明显超出 ticker 范围的内容，以及合理展开后仍不能确定边界的相关内容，使用 KEEP_PENDING；只有提取失败或没有可用命题才用 DROP_INVALID。Candidate Map 也把独立市场快照、陈旧背景等放入 KEEP_PENDING 类候选。

因此，不能把所有 KEEP_PENDING 解释成“模型失败待重试”，也不能为了清队列一律转 DROP_INVALID。当前 residual 仅记录 resolution/target，没有结构化延期原因、重审触发或下次时点，无法从全量账本准确区分应退出活动维护的背景内容与仍有实际价值的待证实事实。

### 6.2 今天的新输入仍在进入同一状态

从今天已完成任务的最后一个实际增量页核对源 Delta、Bundle residual 和发布结果：

| ticker | 页内新 Delta | PUBLISHED_FACT | KEEP_PENDING | KEEP_PENDING 比例 |
|---|---:|---:|---:|---:|
| INTC | 57 | 9 | 48 | 84.2% |
| MU | 61 | 21 | 40 | 65.6% |
| NBIS | 49 | 15 | 34 | 69.4% |
| COHR | 1 | 0 | 1 | 100% |

它们不是统计“128 个被冻结候选”得出的比例，而是这几个页面真正形成的新 Delta 的结算。不能把这些少量页面外推为全系统稳定日处理率，但足以证明新版路径仍在产生将来会被同签名跳过的 KEEP_PENDING。

示例：INTC 的半导体设备大盘销售数据；MU 的国产 AI/HBM 供给预测；NBIS 的云厂商/数据中心行业信息。NBIS 页内也包含直接提及 Nebius B300/B200 租赁价格的命题而被 KEEP_PENDING。前者可能符合有效背景保留合同，后者可能涉及 occurrence、证据或合并边界；**仅从 residual 不能把该决定判为模型错误**。建议语义复核以这些具体身份/Bundle 为起点，而不是先改筛选阈值。

### 6.3 重复、归属和未编译项的专项检查

- PENDING 完整候选签名冗余 33 条，约占 0.05%；归一化命题文字冗余 64 条，约占 0.10%。跨来源语义改写不在此精确检查的证明范围内，仍可能增加无效抽取量。
- 暂无同一 source/index 重复写入、候选签名损坏、PENDING 的源 Case 消失、已发布 bridge 错入 Pending 等证据。
- E6 后续快照对截止前尚无自身 Delta 的 45 条进一步检查：**30 条有已知 Delta 的同签名代表项**，另 **15 条属于 PAUSED 的 SMMT**。前 30 条能被正常签名去重解释，并非 30 个独立丢失的任务；代表项未解决使别名也一直 Pending。
- MU 的 88 条准入排除不进入正常冻结，也没有自己的 O2 Delta；原始状态仍保留 PENDING 用于审计。指标应单列。
- 其余相当部分无 Delta 项为当前 cutoff 后新生成，下一正常窗口才到期。E3 与 E6 之间仍有新流量，E6 单独快照列出其新增数，不能把两个时点机械相减当作漏处理。

## 7. 历史 Maintain 的失败、遗漏与处理能力

### 7.1 今日维护并未停摆，但吞吐的统计口径有问题

四个重点 ticker 的最新冻结/结算如下。任务 cutoff 均为北京时间 15:00；结束时刻包含调度、I/O、模型、Reference 和发布等待，不是模型纯执行时长。

| ticker | 冻结候选 | 去重后 | 页数 | 结算为零的页 | 本次 ACK | 任务结束 |
|---|---:|---:|---:|---:|---:|---|
| INTC | 16,721 | 16,712 | 131 | 130 | 9 | 15:45:04 |
| MU | 12,493 | 12,478 | 98 | 97 | 21 | 16:06:14 |
| NBIS | 10,291 | 10,289 | 81 | 79 | 29 | 16:18:45 |
| COHR | 6,017 | 6,017 | 48 | 47 | 10 | 15:41:27 |

这些数字不是同一时点的待处理库存：冻结早于当前主统计，后来有新写入、部分已结算。正常情况也允许空结算页，不能据此宣称每页都调用了付费模型。E4 可见 INTC/MU 本轮各 4 个已保存 Worker 阶段回执，NBIS/COHR 各 7 个，明显不是 131/98/81/48 页全部付费处理。

新版 26 个周期任务合计 530 页、ACK 210 条。成功意味着本轮合法发布/激活与结算流程完成，**不意味着历史集合已解决**。现有健康视图偏重任务失败/最老活动任务，缺少历史 Pending 年龄和实际剩余义务进展，容易把合法 PARTIAL/NOOP 当成积压已被处理。

### 7.2 历史执行证据

| ticker | 保留的正常 Maintain | SUCCEEDED | FAILED | 最近现象 |
|---|---:|---:|---:|---|
| INTC | 76 | 68 | 8 | 12/6 的 131 页全部 ACK=0；12/7 仅 9 条 |
| MU | 87 | 72 | 15 | 12/6 的 98 页全部 ACK=0；12/7 仅 21 条 |
| NBIS | 51 | 43 | 8 | 12/6 的 80 页全部 ACK=0；12/7 仅 29 条 |
| COHR | 50 | 41 | 9 | 12/6 的 47 页全部 ACK=0；12/7 仅 10 条 |

E2 保留 729 个正常 Maintain 摘要，661 成功、68 失败。其余大量历史维护任务属于旧补充机制，不能把任务总数 9,341 个成功直接解释为正常每日维护次数，也不能把 983 个 FAILED 全称为尚未恢复的模型失败。

当前 FAILED/HELD 分类：906 个 FAILED 已行政退役；38 个 FAILED 标记 compensated；9 个既退役又 compensated；30 个 FAILED 尚无上述标记。另有 38 个 HELD 带 maintenance_retired，属于旧补充残留标签，不是当前执行中的 38 个维护任务。行政退役不等于候选已结算；compensated 的覆盖证明也应与最终事实状态区分。

### 7.3 尚未收敛的历史故障

30 个未标记退役/补偿的 FAILED 中，详细回执显示：17 个 FileNotFoundError、6 个旧 disk I/O error、3 个输出/身份/过期 base 校验问题、3 个 Worker cleanup/quarantine 问题、1 个模型容量耗尽。

代表任务：

- `daily:INTC:2026-11-27`：O2 Bundle base V155 与已发布 V159 冲突。
- `daily:MU:2026-11-27`：Bundle run/ticker/base/Delta 身份与 Frozen task 不一致。
- `daily:MU:2026-12-03`：最终 repair 没有可发布 Bundle。
- `daily:COHR:2026-11-23` 等：原 runtime_artifacts 下历史 Event Library 路径已缺失，失败点为 runtime-publish。
- `daily:MU:2026-11-17` 至数个相邻旧任务：disk I/O error，未见当前恢复白名单接管。
- `daily:CEG:2026-11-10`：Selected model is at capacity；其他任务出现 owned process cleanup failed、slot quarantined。

当前恢复白名单不会对任意 FileNotFoundError、disk I/O error、STALE_BASE/身份输出错误自动重新派发；隔离/清理不明也明确不能盲目启动新 Job。部分错误虽然保留 retryable=true，旧任务已 FAILED 后仍不满足现有自动恢复选择条件。这是恢复范围有限，不能只看该布尔值推断它一定会继续跑。

此外，当前 active Event Library 中有 **298 条** Runtime Pending 对应的 Delta status=PENDING、resolution=NULL、所属 batch=PENDING。大头为 INTC 与 BE 各一个 128 项旧页，批次创建于 11/29；其余零散旧批次多为 11/23、11/27。它们与已明确 KEEP_PENDING 的集合性质不同：还没有 Native 发布结算。即使新的正常 Maintain 接管候选，同签名过滤仍会跳过它们。不能在没有逐批身份核对前称所有 30 个历史任务都已补偿。

本轮确认这些失败是放大因素及需要单独恢复的义务，**不是六万条积压的统一根因**；已有 KEEP_PENDING 的 64,858 条才是更大的状态分类/重审问题。

## 8. Reference View 是否更新、当前影响有多大

### 8.1 Reference 链路仍在工作

本轮逐个核对活动 revision 与 Event Library head，未发现活动头不一致。重点 ticker：INTC V209、MU V159、NBIS V102、COHR V71。当前 Canonical Fact / Reference Event 数分别为：

| ticker | 活动 Canonical Facts | Reference Events |
|---|---:|---:|
| INTC | 4,270 | 440 |
| MU | 3,904 | 547 |
| NBIS | 2,022 | 285 |
| COHR | 1,264 | 210 |

Reference Review 账本包含本次 cutoff `2026-12-07T07:00:00Z` 的决策；实际 Worker 回执也能看到仅 Reference 的执行。`reviewed_at` 是冻结的业务 as_of，不是声称模型在 cutoff 当秒完成。现有事实、Reference 审查和版本发布都在前进，不能定性为整个 O2/Reference 系统失效。

### 8.2 影响分层

| 层面 | 严重度 | 已证实的影响与限制 |
|---|---|---|
| 长期事实状态与恢复正确性 | 高，建议优先修复 | 未解决集合缺少可执行承接/退出，绝大多数已知 Pending 在新窗口被旁路；298 条未结算输入有明确恢复义务。 |
| 知识连续性 | 高，但需语义分层评估 | 旧 Provisional 退出 W1 窗口后，若尚未固化则不会自然进入 Canonical/Reference。池中有大量背景，也有直接相关示例；无法把全部行数等同于遗漏重要事实。 |
| Runtime 上下文/费用 | 历史事故严重，当前止血有效 | 当前有效窗口 276 条，未恢复全历史注入；修正窗口不等于固化历史。既往事故已有精确 token/费用回执，本轮不把它再算成新的费用。 |
| O2 本地开销与资源 | 中至高 | 正常维护仍会冻结、解码、持久化并遍历大量历史候选，数十至上百空结算页。存在可避免的历史遍历；本轮没有做负载隔离实验，不把所有 Runtime 延时归因于它。 |
| 模型付费 | 存在持续无效维护风险，未量化总额 | 空页不等于模型调用；新 Delta 与到期 Reference 确实会调模型。不能据总页数乘单次费用估算账单。 |
| 交易结果 | 本轮未建立直接因果 | 没有为了取证发订单；没有逐笔重放历史决策，不能声称已证明漏交易或损失金额。 |

## 9. 新机制能否继续积压、能否处理历史

**仍会积压；能正常处理一部分首次 Delta，但目前不具备自动消化既有未解决集合的闭环。**

- 新机制解决了调度边界、全历史有限冻结、分页 checkpoint、准确身份结算和 W1 可见性；这些应保留。
- 新事实的 KEEP_PENDING 仍沿用原语义与同签名过滤，因此同样可能从“本次保留”变成“以后不再审”。今天的生产 Bundle 已证明这条路径仍存在，不只是对旧版本的猜测。
- 128 项页是单页输入上限，不是每次维护最多只处理 128 条的总额度。当前不是简单的“处理容量太小”，因为多数旧页没有进入模型；扩大页大小或并发无法修复选择逻辑。
- 仅 Reference Review 成功可以更新当前 Reference，但不能复审那些没有 Canonical Event 的 Pending。正常任务成功也不会触发 FAILED 恢复器。
- 暂停 ticker、准入排除、同签名别名、未到 cutoff 的事实必须分别解释，不能混入异常告警。

## 10. 建议修复方向与审查顺序

本节为下一阶段建议，**尚未实施**。范围限于现有 Runtime / Event Library / Maintain，不建议另建维护平台或做无关重构。

### 10.1 先确定 Pending 的业务合同

建议把当前混合含义分开：

| 事实性质 | 建议方向 |
|---|---|
| 已有可验证终态映射 | 本地幂等补 ACK；本轮当前全量未发现此类，但保留恢复能力 |
| Delta 已冻结但没有可用结算 | 保留原身份/冻结输入/付费回执，优先完成原批次或通过明确 successor 接管 |
| 相关但证据/边界未解 | 有条件重审，保存明确原因和触发条件；不要每次日常维护全量付费重判 |
| 有效但明显不属本 ticker、纯背景/市场快照 | 退出活动待维护集合、保留审计；终态名字及合同由用户审定，不冒充 PUBLISHED 或 DROP_INVALID |
| 准入排除/暂停/未到截止 | 维持各自现有业务约束，在指标单列 |

业务先分流，才能判断“六万条中多少应固化、多少应归档、多少应重审”。当前 residual 缺少原因，必要时对历史分层抽样补判，不能按年龄/关键词批量推断全部结果。

### 10.2 最小机制修复

1. 将“同签名已处理”和“同签名尚未解决”分开。终态继续幂等跳过；未解决输入必须有明确接管关系，覆盖已有 Delta 及 mapping-only 两种保留形态。
2. 设计时同步考虑现有 unique index、冻结 batch 身份、页 checkpoint、base/CAS 和 Native 发布。不伪造版本、不删除旧 Delta；恢复不得重复提交已完成页或重付已经可用的结果。
3. 明确后续窗口如何接管旧 Pending，而不是指望原成功页自动重跑；同签名代表项与其别名应一起收敛。
4. 在现有 health/回执上补最小指标：原始/排除/未到期/已延期/实际活动 Pending、最老年龄、本轮新 Delta/终态数、剩余未解决数及原因。保留合法 PARTIAL，同时让“本轮成功但未推进积压”可见。

### 10.3 历史恢复分阶段

- 先核对 298 条无 resolution 的旧 Delta、30 个未收敛失败任务与原 Worker 回执，区分可本地完成和确需新模型。对清理隔离未确认、路径已退出、base 已变的任务，先准备可审查接管清单。
- 对 64,858 条已有 KEEP_PENDING 的集合，按 ticker、时间、来源节点及背景/相关示例分层抽样，确定有效义务占比和业务处理合同，再估算历史恢复成本。
- 选单 ticker 的小型固定集合验证端到端：原 Pending 身份 → 合法结算 → Native 发布/保留原因 → Control 激活 → Runtime ACK/退出活动义务 → 下一轮不重复付费。通过后再有预算地扩大。
- 暂不把所有历史行重新放回 W1；历史修复与 W1 当前有限可见窗口保持同一语义，已冻结 Case 不改输入。

### 10.4 下一阶段验收应看到的证据

- 终态记录保持幂等，旧 Pending 能按约定承接，mapping-only 与未发布旧 batch 都有覆盖；不触发唯一键冲突。
- 新 KEEP_PENDING 有可解释分流或后续重审条件；相同集合不会无限自动重审。
- 原失败任务、原 paid Job 和恢复动作逐项可对应；任务成功率与事实义务收敛分开统计。
- 当前有限模型窗口、Reference Review、激活后 ACK、中断恢复及同签名别名结算均保持正确。
- 报告展示固定起点的期初、新增、各终态/延期/排除、期末及费用；不得用清状态、缩小统计范围或只挑成功页宣称积压清零。

## 11. 证据限制与本轮交付边界

1. 当前库全量身份/签名核对能证明机制与当前状态；minimal branch 已退出部分旧 payload，不能由当前 mapping 的 updated_at 还原所有事实最初送入模型的日期。历史已退役 frame/工作文件也不保证仍完整存在。
2. 文字/完整业务字段精确比对不替代语义重复检测；历史已退休/被改写的 Canonical 内容也不在“当前活动库精确匹配”结论内。
3. residual 未记录足够的原因，KEEP_PENDING 可能来自明确模型决定，也可能来自映射完整性兜底。本轮已验证部分实际 Bundle 的显式 KEEP_PENDING，但没有给六万条逐条做新的付费语义裁决。
4. 本轮无全日吞吐/CPU 因果实验，没有新的交易回测和费用账单审计。不会用 SQL 数量或单轮完成时长推断交易损失、全天 Runtime p95 或恢复成本。
5. 仅新增本报告与只读取证材料，并追加 changelog 留痕；修复、重新派发和历史状态变更均等待审查后的明确方案。
