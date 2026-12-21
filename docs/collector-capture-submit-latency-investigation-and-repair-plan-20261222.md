# Collector → Capture 异常延时：专项调查及修复方案

调查日期：2026-12-22（北京时间；生产取证约为 12-21 16:48～17:19 UTC，历史事件时间下文统一用 UTC）。

范围：已取得列表／SDK 正文以后，到 Acquisition Capture 耐久交接的本地路径。本轮仅调查、隔离验证和方案制定，**未修改产品代码、生产配置、订阅、运行状态或发布任何服务**。

依据：[交易意图时效复盘](pr-sec-trade-intent-latency-review-20261221.md)、[当前生产状态核对](pr-sec-latency-current-production-status-20261221.md)、实际运行容器源码、原有业务记录及本轮[脱敏证据](evidence/collector-capture-latency-20261222/investigation-evidence.json)。

## 1. 结论与证据边界

异常真实存在，最新 NTRA 两例发生在当前 Collector 启动之后。已经确认三项需要共同处理的交付缺陷：

1. **持久化入口只串行排队，没有隔离执行资源，也没有区分消息交付与普通状态工作。** `persist()` 取得唯一 `_store_admission` 后，仍向共享的 32 线程 `source-io` 提交任务。即使数据库完全空闲，线程池中无关任务也能让唯一入口被占而不执行，阻塞后面所有 Capture。隔离测试在数据库无竞争时复现了这一传播链。
2. **本来不需要执行的 `normalize_unknown` 也先排一次同样的队。** 七条异常样本均为 `DATE/EXACT`，该函数实际执行零条 SQL，却没有在排队前退出；之后真正 Capture 还要重新竞争一次入口。
3. **IBKR 并行回调共用一个 `pages` 缓冲区，造成确定性的重复工作。** 当前生产方法在同一回调上下文的 12 条并发消息下执行 144 次 `capture_page`；最终只有 12 条耐久输入，其余主要是去重后的空操作。这是可以定位到引入提交的配套遗漏。调用局部缓冲区的隔离原型将其降为 12 次，保留 12 条完整输入，没有恢复串行交付。

另有两个次要放大因素：BroadTape／Synoptic／X 的直接 `to_thread(store...)` 绕过上述入口，仍共享 Store 的锁；`_progress` 的 generation 校验对子表使用历史扫描，而不是当前 Plan 主键点查。

**不能把 NTRA 的 25.131／27.713 秒全部宣布为 SQLite 提交、某次 normalize、线程池等待或重复 Capture。** 历史记录没有该窗口各子阶段 span；本轮没有在生产复现同一 25 秒现场。已经闭合的是缺陷机制、代码来源、可复现的阻塞传播及工作放大；历史长尾各责任项的精确占比仍未闭合。以下方案修复这些确定性缺陷，并要求后续真实验收逐条解释残留长尾，不能以这份报告代替性能验收。

还需修正一个计时解释：现有 `capture_committed_at` 是 **Capture 行准备时生成的时间，早于该行 INSERT、BEGIN/COMMIT 完成**。因此用户指出的等待是“到 Capture 准备边界的异常本地滞留”，实际耐久交付只会更晚；不能用字段名把整段时间解释为这条记录自己的 fsync。

## 2. 生产基线及调查方式

### 2.1 以实际角色为准

| 项目 | 实际值／核查结果 |
|---|---|
| Collector 镜像 | `sha256:b14a1cf1386fab9c164e351a60d1cba23436806d3a037edd43a0a05a375bca40` |
| Collector 启动 | `2026-12-21T11:38:43.886553912Z`；调查结束仍是同一容器，restart_count=0、OOMKilled=false |
| Bus 镜像 | `sha256:e0842db0abcdb069b2e044da893d49fcb30654b997df6069b351b74ba1d0298b`；本轮未切换 |
| Collector 资源 | 内存限额 4 GiB；未配置 CPU quota。一次快照约 1.08 CPU 核、Docker 内存约 1007 MiB，不能据此反推 12:30 的资源状态 |
| Acquisition | schema 3；主文件 69,169,152 B、WAL 快照 9,879,792 B；`collector_work` 1,570 行，包含留存对象，**不等于 1,570 个当前活动 Work** |
| Plan 高水位 | 最大 rowid 11,011，**不是精确有效 Plan 数量** |
| 代码一致性 | 生产 `worker.py` 与本地 AST 相同；`lean_store/store/ibkr_news/press_streams/storage_lane` 已核对实际文件。IR HTTP／Parser、执行器配置、X、IBKR identity、Newswire 列表辅助模块也核对了实际源码 |
| 需要保留的角色差异 | IR 静态 catalog 与本地 AST 不同；Collector 镜像内非运行职责的 Bridge 副本也与本地不同。不能由仓库 HEAD 推断整套生产版本，更不能整目录覆盖 |

本地主工作树 HEAD 为 `79ee7722d648563ed3803e71d52761ff04a21402`。原有 changelog、W3、文档和大量 eval 删除等未提交工作均未纳入本轮修改。

### 2.2 取证轻量性

- 复用两份参考报告的冻结记录；只按主键补取七条目标文章及一条快样本，不扫描全历史文章。
- 当前补样按 `live_article_observed` 索引限制最近 12 分钟、每源最多 20 条；SQL 只读，设置进度中断及短等待。没有人为开启休市采集、重新启用暂停标的或注入消息。
- Acquisition 只读结构、选定 Work 和 EXPLAIN；查询设 80～150ms 量级保护。没有压缩、索引建设、CHECKPOINT、清理或修改生产库。
- 对真实 Collector Python 进程做一次 **20 秒、20 Hz、非阻塞、包含空闲线程**的 py-spy 采样。18,972 个线程栈样本，27 次无法读取；它们不是事务数，也不是 CPU 百分比。没有进入进程注入诊断代码或读取 locals。
- 隔离验证使用同一生产镜像、新建临时 SQLite、`--network none`、无生产卷、1 CPU／512 MiB、退出自动删除的独立容器。只在隔离进程内计时和替换内存 AST；没有修改镜像内或仓库产品模块。

原始材料与一次性脚本保存在本机 `D:/DoxAgentInvestigations/collector-capture-20261221/`，公开报告证据不包含正文、认证信息或环境密钥。

## 3. 七条异常的真实时间边界

下表 Capture 均指**现有字段的准备边界**。六条目标为 input revision 1；RKLB 为 revision 2，其 SDK／Capture 时钟与前序冻结审计一致，保留为该次输入交付样本，**不把它当成初版首发延时**。IBKR 三条的 `cache_reused=false`，排除了把旧缓存的可用时间误当本次新 SDK 返回的情况。

| 样本／article_key 前缀 | 起点 UTC | Capture 字段 UTC | 差值 | 时间材料类型 |
|---|---|---|---:|---|
| PRAX IR／`81003b7971` | 12-15 23:00:25.464639 | 23:00:32.210033 | 6.745394s | DATE |
| ANNX IR／`7f17ff9091` | 12-15 21:02:07.011440 | 21:02:10.378927 | 3.367487s | DATE |
| ANNX SEC／`f1bdbdec49` | 12-15 21:06:56.130139 | 21:06:59.098476 | 2.968337s | EXACT |
| ANNX IBKR／`4805941b2f` | SDK 12-15 21:01:01.125743 | 21:01:08.175340 | 7.049597s | EXACT |
| RKLB IBKR／`13b27da499`（revision 2） | SDK 12-15 21:10:19.710933 | 21:10:27.142434 | 7.431501s | EXACT |
| NTRA IR／`138c17cfc9` | 12-21 12:30:24.812126 | 12:30:49.943044 | **25.130918s** | EXACT |
| NTRA IBKR／`9968bb81c5` | SDK 12-21 12:30:28.883874 | 12:30:56.597091 | **27.713217s** | EXACT |
| 对照：ALM IR／`dfa0e93d96` | 12-21 11:55:27.276215 | 11:55:28.160323 | 0.884108s | EXACT |

### 3.1 能直接量化和排除的环节

- ANNX、RKLB、NTRA 三条 IBKR 的 `request_started_at→result_at` 分别为 **0.494753／0.506515／0.527062 秒**。这些访问已经结束，后面的 7～28 秒不能再归为这次 SDK 网络耗时。
- ANNX SEC 命中轮已有 `source_wait_ms=0`、rate wait **248.397ms**、slot wait **0.002ms**；实际发送到列表返回 **15.678ms**。这几项均在起点之前，不能解释之后 2.968 秒。当前共享 SEC 节奏／优先级优化仍在，不应再次改限速来处理本问题。
- IR 返回后还有 Parser 线程调度、HTML 解析、列表指纹比较和状态组装；这些属于窗口的一部分，不是纯数据库窗口。
- SEC 还存在“8-K 缺 Items 时读取主文档以确认 Items”的合法分支。ANNX 的最终 filing 中有 Items，不足以证明原 Submissions 行当时就有完整 Items；现存材料不能唯一排除该分支。方案不删除该业务判定，也不把全部 2.968 秒承诺为可回收等待。
- 三条 IBKR 在 SDK 返回后仍需 `_result/normalize_message`、`on_page` 和持久化。没有必要等待另一条 SDK 正文才交付：当前 `_complete_rows` 和 `_deliver_ticks` 已是滚动完成路径；本轮发现的是其回调内部的共享状态遗漏。

### 3.2 同一时段的旁证

原有冻结数据中，12:30:03.385690 完成 SDK 的一条 BroadTape 到 Capture 为 **192.388ms**；12:30:13.091777→13.128960 为 **37.183ms**。Synoptic 12:30:11.105653→11.132056 为 **26.403ms**。这些路径直接调用 `capture_stream`，不经过普通 Collector 的 semaphore。

它们支持“不同入口受到的本地排队约束不同”，不支持“12:30:24～56 全时段数据库一直空闲”。没有拿 BroadTape callback→Capture 中的 SDK 排队当成正文后等待；cache hit 只有 `available_at` 的样本也不混入本次新请求耗时。

本轮 17:00:54 的有界补样覆盖 8 类源，实际取得 IBKR 个股 1、BroadTape 20、Synoptic 8、GNW 6、PRN 1 条，IR／SEC／Latest 为 0。GNW 新样本也有 **5.261648s** 和 **2.161390s** 的列表返回到 Capture 字段差，其中两篇共享同一个 Capture；这说明影响不限于 IR／个股 SDK，但不能据短窗建立各源全天 P95，也不能直接判定其子阶段责任。

## 4. 执行路径、事务及等待的拆解

### 4.1 当前结构

```mermaid
flowchart LR
  A[IR / SEC / 个股IBKR 已取得材料] --> B[Adapter后处理与on_page]
  B --> C[normalize入口排队]
  C --> D[唯一_store_admission]
  D --> E[共享source-io 32线程]
  E --> F[Store RLock及SQLite]
  F --> G[回到事件循环组包]
  G --> H[Capture再次排队]
  H --> D
  S[HTTP阻塞访问 / DNS / Parser等] --> E
  T[BroadTape / Synoptic / X直接to_thread] --> E
  F --> I[Capture耐久后Bridge接纳与ACK]
```

关键调用位置（行号对应本轮本地核对版本；实际生产哈希见证据）：

| 模块 | 位置与职责 |
|---|---|
| `collection_plane/worker.py` | `Collector.persist:128`；`acquire/on_page:528`；`add_payload:870`；`ir:913` |
| `collection_plane/lean_store.py` | `connect/read_current`；`_prepare_capture:390`；`_progress:454`；`capture_page:467`；`capture_stream:505`；`finish:509`；`flush/maintain` |
| `collection_plane/store.py` | `normalize_unknown:582`；lean 实现调用其未装饰核心，保留 UNKNOWN_FIRST_SEEN 的稳定首次发现规则 |
| `storage_lane.py` | `_execute` 的线程取消排空；`_Lane.writer` 现成的短写优先／普通工作公平排队；`call` 的独立单 Writer 执行器 |
| `ibkr_news.py` | `_article`、`_complete_rows:607`、`_result:685`、`_deliver_ticks:782` |
| `press_streams.py`／`x_official.py` | `capture/status` 仍直接向默认执行器提交 Store 操作 |

### 4.2 从列表／正文返回到 Capture 字段的分解式

```text
Adapter 后处理（IR Parser 可能先等同一共享线程池；SEC 可能有必要的补充读取）
+ 事件循环获得执行机会
+ normalize 的 semaphore 等待
+ normalize 已持有 semaphore、等待 source-io 真正执行
+ normalize 自身处理（本次七例为零 SQL）
+ 回到事件循环、消息模型展开／文章键／update_hint／target_scope／组包
+ Capture 的 semaphore 等待
+ Capture 已持有 semaphore、等待 source-io 真正执行
+ Store RLock 等待
+ 只读连接建立、input_seen 点查、当前 Work Plan 点查
= 现有 capture_committed_at 边界
```

之后还有 payload JSON 编码、state 读取／编码、`BEGIN IMMEDIATE`、`input_seen` 写入、`capture_inbox` 插入、必要 checkpoint 更新及 `COMMIT`，返回协程后才完成耐久交接。

因此两种锁必须区分：`_store_admission` 是同进程协程入口；`_writer` 是 Store 的 RLock；SQLite 写锁还会与 Bus 的 ACK／defer 等跨进程短事务竞争。这里存在多层等待，不能笼统写成“数据库锁 25 秒”。

### 4.3 一次真实 Capture 的 SQL／事务

普通 `capture_page` 在 `_writer` 内先打开只读连接：

1. 按 `input_keys` 主键集合查询 `input_seen`，只接受原有 48 小时业务去重窗口内的已知项；全部已知则不创建新 Capture。
2. 根据 `work_id` 主键查当前 `plan_id`，随后生成现有 `committed_at`。
3. 读取当前 `state_json`；只有调用携带 checkpoint 才构造相应进度。
4. 需要实际变化时进入一个写事务：写 `input_seen`、插入 `capture_inbox`，以及必要时按 generation 更新 checkpoint。
5. 成功 COMMIT 后 `on_page` 才更新自己的已交接事实；SDK 行只有在 `on_page` 成功之后才 `_ack_rows`。

这组事务的 **输入防重、耐久 inbox 与游标原子交接**有真实业务价值，不能为了降低事务数拆开、提前 ACK 或改为 fire-and-forget。`finish` 的关键进度及 bootstrap 变化也不能一概当遥测取消；它已经把纯健康／小时统计缓存在内存，稍后批量 flush。

## 5. 已闭合机制与隔离验证

### 5.1 唯一持久化资格被共享线程池拖住：确定性缺陷

当前实现：

```python
async with self._store_admission:
    return await StorageLane._execute(operation, args, kwargs)
# 没有传 executor → asyncio.to_thread → 默认 source-io
```

以前“先等协程入口再占线程”的改造，解决了大量 Store RLock 等待者堵死默认线程池的问题。但入口的当前持有者仍可能排在 DNS、stdlib HTTP、列表解析等工作后面。这个阶段既没有执行 SQL，也没有真正持有 SQLite 写锁，却阻止其他采集消息进入该路径。

本轮控制实验：占住默认 32 线程，1 秒后释放；使用同一 Store、同一现有 semaphore、同一真实材料，数据库没有其他写者。

| 路径 | normalize→耐久 Capture | normalize 已准入后等待线程 | normalize 自身执行 |
|---|---:|---:|---:|
| 当前默认执行器 | **1.007849s** | **1001.377ms** | 0.039ms、零 SQL |
| 仅换独立单线程的隔离比较 | **0.004273s** | 0.324ms | 0.029ms、零 SQL |

这是精确到子阶段的因果复现，但 **1 秒由实验控制，不是测得生产当时饱和了 1 秒，更不是证明 NTRA 恰好等了 27 秒线程池**。

### 5.2 无效 normalize 与重复排队：七例均确认

原核心第一行检查是否存在 `publication_time_basis == 'UNKNOWN_FIRST_SEEN'`，没有就原样返回。七例均不符合，隔离 SQL 计时也确认零 SQL；纯函数部分约 **0.018～0.036ms**。

当前仍需一次 semaphore、执行器提交、事件循环返回，然后再为 Capture 重复一次。延时来自“为了做零工作而等待”，不是 UNKNOWN 时间规则本身很重。真正 UNKNOWN 消息的 `first_seen` 身份点查／首次插入仍要保留，不能连业务语义一起删除。

### 5.3 并行回调共用 pages：确定性工作放大

`pages=[]` 定义在 `Collector.acquire`，其内部 `on_page` 多次调用都使用该列表。`_deliver_ticks` 已允许同 ticker 最多 12 条独立 deliver 并行，且它们取同一个 `current_context.on_page`。

每个回调在 await normalize 后向同一列表追加自己的 payload，又遍历整份列表；等待 Capture 时其他回调继续追加。于是多个回调反复提交自己和别人的 payload。去重保护最终输入，却没有消除多余调用、连接、读取及执行器周转。

直接提取生产 `on_page` AST 运行，构造可区分的独立 provider article／URL，并断言文章键不同；不是调用一个重新编写的等价假函数：

| 同上下文并发消息 | 当前 capture_page 调用 | 调用局部 pages 原型 | 两者最终耐久输入 |
|---:|---:|---:|---:|
| 1 | 1 | 1 | 1 |
| 2 | 4 | 2 | 2 |
| 4 | 16 | 4 | 4 |
| 12 | **144** | **12** | **12** |

最后一次隔离运行的 12 条总墙钟为 179.086ms／53.535ms。这个时间只是低竞争、合成并发的局部对照；最可靠的结论是 **144→12 的操作数量减少**。144 次调用不等于 144 次写事务，其中 132 次为被已有 input_seen 挡住的重复路径。本轮没有证明这 132 次在 NTRA 历史现场各耗时多少，也未发现由该测试造成的重复发布／丢稿。

不应通过给整个 `on_page` 加大锁、取消 IBKR 并行来“修复”；每次调用独立持有 payload 列表即可消除这个放大源。

### 5.4 FIFO 混排、流式绕行与历史依赖

- `finish/configure_work/save_unit/disable_unit/meta` 与 Capture 使用同一无优先级入口。启动、配置变更、正常轮次完成的自然批次都会排在消息交付之前；没有“已经有新闻就优先耐久交接”的机制。
- 在 160 个不同 Work 的真实 finish 调用隔离批次中，后到 Capture 等了 **265.266ms**，所有工作完成 **267.084ms**；没有人为注入每个事务延迟。**它本身没有复现 25 秒，不能声称仅 160 次普通 finish 就足以产生历史长尾。**
- BroadTape／Synoptic／X 的 Store 调用绕过 `_store_admission`，通过 `to_thread` 直接竞争 `_writer`。因此“所有写操作已经在协程侧排队”目前并不成立；这些流既可能更早抢到锁，也可能占住默认线程等待锁。
- `_progress` 使用 `plan_id IN (SELECT plan_id FROM collector_plan WHERE generation=?)`。实际 EXPLAIN 包含 `SCAN collector_plan`；本轮读等价查询 **0.768ms**，不是 25 秒根因证明，但它使每次进度更新随历史量增长，没有业务必要。

### 5.5 原始材料本身并不要求秒级 Capture 执行

同镜像、SQLite WAL＋FULL、11,000 条合成旧 Plan、单 CPU 隔离环境，按七条真实已落档消息逐条走 `normalize_unknown→add_payload→capture_page`：

| 样本 | 总墙钟 | add_payload | capture_page 工作线程内耗时 | COMMIT |
|---|---:|---:|---:|---:|
| PRAX IR | 7.235ms | 3.020ms | 2.771ms | 1.665ms |
| ANNX IR | 5.610ms | 0.313ms | 4.340ms | 3.210ms |
| ANNX SEC | 5.753ms | 0.346ms | 3.141ms | 2.010ms |
| ANNX IBKR | 9.653ms | 1.606ms | 5.519ms | 3.117ms |
| RKLB IBKR | 5.186ms | 1.081ms | 3.169ms | 1.932ms |
| NTRA IR | 5.184ms | 0.509ms | 3.564ms | 2.427ms |
| NTRA IBKR | 4.268ms | 0.327ms | 3.206ms | 1.880ms |

这是耐久返回计时，不只测“准备 timestamp”。它包含模型展开、key/hint、JSON 与实际新写入；不包含原网页重新解析、历史整批消息、当时的并发写者、磁盘压力及 CPU 竞争。落档消息还带有后续 trace 元数据。因此不能用“历史 25 秒减隔离 5 毫秒”伪造某项生产队列的测量值，也不能用这组结果承诺上线后所有 IR 解析都在 10ms 内。

### 5.6 本轮没有证明为主因的项

- 20 秒当前栈采样没有观察到一次连续 20 秒的 Store SQL／锁停顿；默认线程大部分采样为空闲，另有 stdlib SSL、lxml Parser、SDK 等活动。**这不能排除 12:30 的瞬时拥塞。**
- Collector 没有 CPU 配额节流，当前主库规模也不是早期巨量旧库；没有证据把本次全归为容器 CPU quota、旧 schema Writer 或数据库物理膨胀。
- 当前维护路径已使用独立 `acquisition-retirement` 执行器、分块 flush、GC 索引与 SQL 时间保护，不是最早版本的无界历史扫描。RLock／COMMIT 仍可能有瞬时开销，但本轮未取得它在 NTRA 现场持锁 25 秒的证据。
- 现有 Capture 耐久以后才有的 Bridge 准备、BODY、JEV、Runtime、Executor 不可能直接倒流成为这条记录 **Capture 准备前** 的调用等待；只有共享主机资源或 Acquisition 的跨进程短写竞争可能间接传播。不能把此前 Bridge 20 秒问题当作本次已闭合答案。

## 6. 回归与先前优化为何没有覆盖

| 提交／时间（北京时间） | 经核实的变化 | 与本问题的关系 |
|---|---|---|
| `9de5375b3238`／12-08 09:23 | 容量扩张、滚动交付；IBKR `_deliver_ticks` 改为独立 deliver，最多 12 在途 | **确切的并发配套遗漏**：原有 acquire 级 pages 没有改成调用局部，形成上面的重复提交 |
| `e9d060becad2`／12-09 05:56 | 接纳／发布效率、相关性竞速及后端执行资源等优化 | 主要解决 Capture **之后**的接纳／准备／发布；未为 Collector 的持久化操作配置独立 Writer 执行器，不能自动保护本窗口 |
| `83572da8259b`／12-09 21:54 | 引入 `_store_admission=1`，所有普通 Store 调用先在协程侧等待；flush 允许短暂拿锁 | 正确修复“很多 Store 等锁线程挤满默认池”；同时留下 **一个入口持有者继续等默认池** 和无优先级混排。是瓶颈迁移／闭环不完整，不宜简单撤回 semaphore |
| `45438cbad`／12-10 05:23 | 新增共享 IBKR BroadTape／Synoptic | 新流使用直接 to_thread Store 路径，没有接入此前的协程入口，形成执行治理覆盖缺口 |
| 当前 12-21 Collector | IR／SEC 等后续业务增强、连接失败保护，仍保留上述路径 | 未发现把旧无界 Writer／维护架构整套恢复或把 semaphore 删除的行为；相关实际源码与仓库已逐项比较 |

这意味着需要分别表述：

- **可以定位到提交的回归：** IBKR 并行化后出现重复 Capture 调用；流式新增路径没有继承既有入口治理。
- **仍在的架构缺口：** 单入口与共享执行器耦合，消息与普通状态无差别混排。这不是本轮才新增，也不能仅凭最近事件就判定为 12-21 发版独立引入。
- **尚不能确定的版本因果：** 没有覆盖这些真实事件的旧新同负载对照，不能说 NTRA 从某一版固定 0.1 秒回退到 27 秒。

12-09 的[当时验收报告](message-source-recurrence-diagnosis-and-repair-20261209.md)明确写了 SEC／IR 主观察窗**没有新增文章**。大量正常无变化轮询和 DNS 拥塞测试证明其修复目标生效，却没有验收“多条新稿并行 on_page＋真实 Capture 耐久”的语义。因此正常健康／低失败率与本次交付长尾能够同时成立；不能用旧验收为本窗口背书。

## 7. 影响范围与业务必要性

| 范围 | 影响及需要保持的合同 |
|---|---|
| IR、SEC、个股 IBKR、普通轮询源 | 都经过 `Collector.persist`，会被入口／默认执行器耦合传播；需要及时耐久交接。IR Parser、SEC Items 和异常分页判断不能当成一律可删 |
| 个股 IBKR | 同上下文多行并行时还会发生 pages 重复工作；SDK 下载滚动完成、版本身份、失败保留及 ACK 后置应保留 |
| GNW／PRN／其他共享列表 | 同一持久化路径也受影响；不得为了提速改变绑定关联、force_refresh、新增目标或文章去重 |
| BroadTape／Synoptic／X | 目前绕过普通入口，仍与其共享 `_writer`／SQLite；统一技术入口时必须保留各流签名、版本与已处理标记在耐久之后生效 |
| Bridge／Bus | 接收的是已经耐久的 inbox；capture_id 至少一次交付／Bus 接纳幂等／ACK 不能取消。ACK 短写仍需有机会推进，不能被新增 Collector 优先级长期饿死 |
| 正常交易工作流 | 会经消息晚到、准入时效消耗、正文／判定／意图更晚间接受影响。没有证据表明这段等待改变资金／下单事务；本方案不修改交易控制与 Runtime |

没有业务需要要求“先完成其他来源的无变化 finish，再交付已取得的新稿”，也没有业务要求同一 payload 被其他回调重复读写。相反，游标与输入原子性、UNKNOWN 稳定首次时间、配置代次保护、新目标合法输入及跨库 ACK 都有明确消费者，应继续保留。

## 8. 针对性修复执行方案（尚未实施）

### R1／P0：消除回调共享缓冲区和无效排队

修改 `collection_plane/worker.py` 的 `on_page`：

1. 把 `pages=[]` 移入 **每次 on_page 调用的局部作用域**，该调用只遍历自身 payload。完成后不再清空其他调用共用的列表。
2. `page_committed` 仍作为单调的“至少一页已提交”事实；`seen` 只在自己的耐久交接成功后更新。不要为了隔离 pages 拆散 Work 级 checkpoint 合同。
3. 在提交执行器之前检查是否确有 `UNKNOWN_FIRST_SEEN` 消息；没有则跳过整个 normalize 持久化调用。空消息也不要为 normalize 排队，**但携带有效 checkpoint 的空页仍按原规则耐久推进**。
4. 真正 UNKNOWN 的归一化继续使用当前身份点查／首次事实，按关键交付优先级执行；本轮不重写其时钟规则，也不为了强行合并全部事务而把 first_seen 语义移除。
5. 保持 `add_payload` 现有 article_key、update_hint、target_scope、分组和最多 32 条一页。不要改变原先新增合法目标的输入身份。

该改动不恢复批次屏障，不减少 SDK 并发，不新增回调锁。已经用调用局部 pages 的内存原型验证 12 条各写一次；下一轮开发须补真正的回归测试，而不是把原型当成已实现。

### R2／P0：消息持久化使用既有单 Writer 资源，解除默认线程池依赖

在 Collector 内复用既有 `StorageLane`，不用另建队列平台：

- 一个 Collector 本地 Lane 实例，复用其现有单线程 Writer executor 和 `_Lane.writer` 排队。`persist` 委托这一资源，不能再调用缺省 executor 的 `_execute`。
- Capture、真实 UNKNOWN 归一化及其原子游标交接使用现有 `_lane_priority=0`；普通 finish、配置落地、健康 meta 等使用普通优先级。
- 复用现有“连续 8 个 urgent 后让一个普通工作”的公平机制；不自建持久优先队列、期限状态机或每源 Writer。首次配置未完成前仍不得启动 Work，已知暂停／撤权／本地授权到期仍按原控制规则处理。
- `StorageLane.call` 在 Acq Store 上不会走 Bus `writer_work`：核实此分派并保留 Acq 原有错误恢复语义。**不要借接入 Lane 给 Acquisition 新增 30 秒无条件数据库重试**；`WriteAdmissionBusy` 的既有 Bus 合同也不向 Acq 强行套用。
- 原 `_store_admission` 被这一个现有 Lane 取代，避免 semaphore＋Lane 双重串行。Store 的 RLock 保留用于与当前独立维护线程协调。
- 保留 `_execute` 的取消后排空真实线程保障。取消不能提前释放 Writer 资格或关闭正在 COMMIT 的连接；排队取消则不应启动未执行工作。
- Collector 结束时先排空采集／SDK 回调／流及维护，再关闭 Writer 与 Store。不能把异步关闭变成遗留后台提交。

这样既不让大量 Store 等锁者重新占满默认池，也不让默认池繁忙时占住关键 Writer 的唯一资格。只有一个真正执行 Store 的专用线程；这是必要资源隔离，**不是增加并行 SQLite 写者**。

### R3／P0：补齐全部流式入口，消除旁路抢锁

修改 `press_streams.py`、`x_official.py`：

- `capture_stream` 通过同一 Collector `persist`、关键优先级交接；`status/meta` 通过普通优先级。排查 Collector 对 Store 的其他写调用，确保没有剩余默认执行器直接等 RLock 的旁路。
- 保留真实接收时间、既有签名、Binding／词表版本、输入去重规则及 roster 检查。
- `seen`、received 计数及 SDK／stream ACK 仍在耐久成功之后更新；失败不算已处理。
- 不把 status 心跳升级为 Capture 前置许可，不为统一入口增加每条消息一次新的健康事务。既有低频合并／无变化跳过能力继续使用。
- 保留 BroadTape 的 SDK 资源分配、Synoptic 的当前 Preview 合同及 X 的规则与连接策略，不改变订阅／入口范围。

### R4／P1：用点查和稳定连接缩短关键锁范围

修改 `lean_store.py`，保持 schema 3 和 inbox 格式：

1. `capture_page` 在已有 `_writer` 内复用 `read_current()` 的稳定连接完成准备读取，替换每次新开的 RO 连接。该连接处于 autocommit；不增加跨编码／跨网络的读事务。沿用已有 finish 的同类使用方式，不建设连接池。
2. 避免为没有 checkpoint 的调用读取和解码无用的 `state_json`；只有需要进度比较时读取。全部 input 已知且没有 checkpoint 时及时返回。
3. 将 `_progress` 改为当前行关联的 Plan 主键验证，例如保持语义等价的条件：

   ```sql
   UPDATE collector_work
   SET state_json=?, progress_version=progress_version+1
   WHERE work_id=? AND state_json<>?
     AND EXISTS (
       SELECT 1 FROM collector_plan p
       WHERE p.plan_id=collector_work.plan_id AND p.generation=?
     );
   ```

   以 EXPLAIN 确认 `collector_work` 与 `collector_plan` 主键点查。不把 generation 简化为无保护的内存判断；同 generation 下 bootstrap 成员更新仍合法，旧 generation 不可覆盖新进度。
4. `capture_stream` 可按现有 `capture_page` 方式，把材料准备／编码移到 `BEGIN IMMEDIATE` 之前，在同一个 Store 所有权／RLock 范围内完成；之后只在短事务内写 input_seen 与 inbox。Collector 是 Capture 写入 Owner，Bridge 不写 input_seen；须用跨进程 ACK 并发测试核实此前提。
5. 不引入重复解析／编码，不把大材料准备移到主事件循环。先消除 R1 的重复调用，再评价连接优化实际收益。

这是一组有限的热路径修改，不再重构 Collector 证明、历史治理或 Bus 数据模型。真正 UNKNOWN 的 first_seen 路径没有证据表明是主要成本，本次只保留其必要读取，不另建缓存或账本。

### R5／P1：计时边界与有界验收

不新增表、不追加逐轮执行证明，不为了修正名称对每个 Capture 再 UPDATE 一次时间戳。

- 本次修复保持 `capture_inbox.committed_at` 及已有 Bridge 格式，文档明确它是准备边界。不要在存量报表中把它静默改称真实 COMMIT 完成。
- 在现有 `acceptance_active()` 有期限的窗口内，对少量慢例在内存记时，区分 `on_page` 入口、Lane 等待、线程开始、RLock 等待、准备读取／编码、BEGIN 等待／COMMIT 返回、协程耐久返回。复用 run_id／source／capture_id 或当前调用关联，不保存正文。
- 只输出有界慢样本（如最多 64 条）及窗口末汇总；开关到期自动停止。禁止逐轮持久化、无限慢日志、永久高频线程栈采样。
- IBKR 使用 `sdk_body.result_at`（本次真实请求）或本次 cache 获取完成的清晰边界；不能用旧 `listing_received_at`／提前的 first_seen 替代 SDK 到稿。已知 IBKR 观察时钟问题独立记录，本方案不重新定义准入时钟。

### 不采用的处理

不盲目增加默认线程池、SQLite Writer、HTTP／SDK 并发；不扩大数据库超时、不追加固定重试；不降低轮询频率或监测范围；不把游标提前、inbox 后写；不恢复 IBKR 全局串行；不引入 Redis、中央调度器、新队列／新库或新的审计数据。

## 9. 实施依赖、正确性测试及真实性能验收

### 9.1 后续实施顺序

1. **先完成 R1、R2、R3 的开发和隔离回归**，作为同一个小范围 Collector 交付修复集。R2 单独上线而 R3 仍旁路，会留下抢锁覆盖缺口；不长期维护新旧双入口。
2. 完成 R4 的有限热路径修改，分别测连接数、SQL 数、锁内工作和故障行为；有收益的直接随该修复集发布，无须大规模联动切换。
3. R5 仅为短期验收能力及统计说明；关闭后不留下额外写入。更新 changelog，按实际生产基底构建 Collector 薄覆盖，不整目录覆盖 IR catalog 等角色差异。
4. 审核通过后再使用现有正式 Owner 的排空与发布方式。没有 schema／数据迁移，保留存量 inbox、input_seen、first_seen、Plan、游标、流任务与配置。**本轮不执行这些步骤。**

业务格式兼容，所以回退可恢复原 Collector 镜像而保留原库，不允许恢复旧数据库快照覆盖新 Capture。发布自身对长连接的影响按现有接入合同处理，不虚称 X 等没有回补保证的流在任意重启中零缺口；不为本修复停交易角色或改共享 Gateway。

### 9.2 必须补的正确性与抗回归测试

| 场景 | 通过条件 |
|---|---|
| 1／2／4／12 同上下文并行 on_page | 各独立消息按页只提交一次；输入齐全；无重新串行；幂等重放不新增发布义务 |
| 回调交错、同消息新版本、异常与取消 | 正确版本才 ACK；失败／未耐久的行仍可恢复；其他调用不能清掉当前 payload |
| EXACT／DATE／空消息 | normalize 不进入 Lane／线程；空页合法 checkpoint 仍能推进 |
| UNKNOWN 首次／重复／Capture 前崩溃 | 首次时间稳定；沿用既有 first_seen 合同，不能用重试时间重新变新 |
| 默认池 32 个任务阻塞 1～2 秒 | 空闲 Collector Writer 仍能执行 Capture；不因普通 IO 等待而持有它的唯一执行资格 |
| 普通 finish／配置批次＋新 Capture | 新稿能用现有短写优先级推进；普通进度不被持续饿死；不出现每消息两轮无效排队 |
| BroadTape／Synoptic／X 与普通采集并行 | 所有 Capture 一致使用 Writer；签名／订阅／流 ACK 原子边界及 SDK 配额不变 |
| Writer 开始前取消／实际 COMMIT 中取消 | 未开始不执行；已开始必须排空后释放，不能虚假完成或产生后台遗留提交 |
| 空页、32／33 条分页、HEAD／TAIL、force_refresh、新合法目标 | 原有游标、关联、补漏和新增目标输入语义完全保留；不因历史文章已见而压制新目标 |
| generation 更换／同 generation bootstrap 更新 | 旧进度不可覆盖；同代合法更新不被新 SQL 错误拒绝；EXPLAIN 无历史 Plan 扫描 |
| SQLite 跨进程 ACK／defer、短 busy／故障重启 | Capture＋input_seen＋checkpoint 原子；ACK 幂等；不丢未 ACK 输入，不新增长重试合同 |
| 维护与关闭 | 现有维护有界能力不回退；关闭完成后无正在运行的持久化线程／重复回调 |

### 9.3 性能验收不能再只用健康头或空轮询

后续发布时使用正常自然负载及一次有界隔离竞争测试，两类结果分开记录：

1. 对实际有新消息的 IR、SEC、IBKR、至少一类共享列表／流记录分母。按物理 Capture／消息分别去重，不能一页 32 篇当成 32 次独立事务。标记 revision、cache hit、补充主文档读取／Parser 成本。
2. 同时保留“返回／SDK 结果→现有 Capture 字段”和“on_page→真实耐久返回”两个口径；细分必要 Adapter 工作、等待与事务，不用更短字段替换业务端到端指标。
3. 正常资源和磁盘条件下，把 **on_page→耐久返回 P95≤500ms、P99≤1s** 作为待验证工程目标；不是本轮已达成的承诺。任何 >1s 的新例都需子阶段证据，>5s 不允许仅用“源站慢／没有积压”结案。IR Parser 或必要 SEC 访问在 on_page 前另行量化，不机械要求所有列表后处理都低于该阈值。
4. 在默认 IO 满占、真实当前 Work 规模的普通状态批次及流输入同时存在时，验证 Capture 不再等默认线程；并确保优先级不会使进度／ACK 长期得不到执行。正常高负载不能再出现由本次缺陷造成的多秒／数十秒空等。
5. 比较新稿接纳、BODY 建立、Stream 及自然 Runtime 接收的连续时间，排除把等待推到 Bridge 或后链路。无需重新压测极端模型吞吐，也不发实盘测试订单。
6. 核对失败／取消后恢复、输入数量、重复接纳／发布、来源覆盖，不能用丢输入、提前 ACK、减少有效任务或排除慢样本达标。

任意磁盘停顿、真实长事务或超过物理服务能力的持续无限负载，无法靠轻量调度保证固定毫秒上界。这里要消除并验收的是已经识别的无价值排队与放大；出现新的慢样本必须保留并定位，不能用放宽超时掩盖。

## 10. 优先级与仍需验证的事项

| 优先级 | 项目 | 证据强度／收益 |
|---|---|---|
| P0 | R1：回调局部 pages、跳过无效 normalize | **已复现** 12→144 次放大；七例 normalize 零 SQL。直接减少工作，不增加资源平台 |
| P0 | R2：复用独立单 Writer＋既有短写优先级 | **因果隔离复现** 默认池可拖住唯一入口；去掉与无关 IO 的阻塞耦合，并保留原锁保护修复 |
| P0 | R3：统一流式 Store 入口 | **实际生产源码确认**旁路；避免新流绕过修复，也防止给快流制造新的技术双路径 |
| P1 | R4：稳定连接、按需 state、Plan 主键校验 | **源码＋EXPLAIN 确认**，当前单查询开销较小；防止累积成本，不冒称回收 25 秒 |
| P1 | 有界计时及新增稿真实验收 | 解决现有准备／COMMIT 边界混淆，补上以前只验证健康轮询的缺口 |
| 未闭合 | NTRA 25～28 秒的逐项秒数、12:30 真实入口队列／默认池／RLock 占比 | 历史细分证据缺失；本轮不能唯一回填。应在修复开发的短验收窗闭合新等价长尾，不能伪造历史 span |
| 条件性继续 | IR Parser、SEC 必要补读、主事件循环或维护的剩余单次长工作 | 仅在有新样本明确指向时定向处理，不借本轮重开全面架构优化 |

交付物是这份调查和修复方案及随附一次性证据。本轮没有改产品／配置、重启服务、同步 Git 主干或开展生产发布，也没有将任何隔离原型当成已上线修复。

## 附：证据索引

- [核心证据、角色／源码哈希、七例时钟和实验摘要](evidence/collector-capture-latency-20261222/investigation-evidence.json)
- [逐操作 SQL／入口／执行器计时的原始隔离结果](evidence/collector-capture-latency-20261222/isolation-results.json)
- [生产 on_page AST 的并发重入及局部缓冲原型结果](evidence/collector-capture-latency-20261222/reentrant-results.json)
- [20 秒生产线程栈采样汇总](evidence/collector-capture-latency-20261222/profile-summary.json)

这些是本轮生成的一次性报告材料，不是新建的运行时审计／留存机制。
