> 执行状态：原方案已获用户批准。D1采用实际长休市边界；D2采用冻结时点起600秒绝对截止的有限迟到。后续用户明确取消EARLY等待预算豁免、采用不补历史/不补跑的简单切换，并要求排除过期Provisional。发布结果见23h-sweep-production-release-20261207.md；费用与Runtime修复见runtime-nonmodel-latency-and-provisional-incident-20261207.md。以下保留批准时的方案原文。

# 23 小时交易适配与 Sweep 精益重构执行方案

日期：2026-12-07，北京时间。状态：**现状勘察和待实施方案；未修改业务代码、提示词正文、生产配置、Gateway 或交易状态，未提交订单。**

本文以用户本轮需求为业务依据，以 [Message Bus 精益开发方案](message-bus-source-global-lean-execution-plan-20261207.md) **开发完成后的架构**为集成目标。生产现状用于确定迁移起点，不把当前旧 Bus/BODY 实现重新设计一遍。文档中的新增状态和接口是实现建议，尚不存在于生产。

## 1. 结论与项目边界

将 Sweep 收敛为三件事：**推进 Runtime 可接收消息的水位、补齐确有缺口的历史输入、报告覆盖与处理进度**。Case 仍只有一条 Runtime 生命周期；休市只是接收时机、热路径顺序及交易结论去向不同。

不新增独立 Sweep Worker、事实库、消息队列、模型执行平台或全局协调服务。复用 RuntimeJournal 的任务/租约、Bus Stream 游标、正常 Case/effect、ReceiptWorker、现有模型限流和交易执行器。退役 Wave、全源/全入站/整批 W3 屏障，以及 Sweep 自动触发 O2 的关系。

### 1.1 已明确、直接执行的业务决定

- 正常周末为 ET 周五 20:00 至周日 18:00；采集和 Bus 处理持续运行。
- 休市开始后每六小时释放一次已就绪积压；周日 16:00 释放余量并恢复连续接收，18:00 前仍是休市研判。
- 休市轻量热路径 W4 → W1 → W3；跨消息 W4 有界并行、同 ticker W1 串行、单 Case 路由后立即进入 W3；正常实时 W1/W4 并行保持。
- 周日 17:55 按 ticker 冻结候选并开始 Selection，不等 Sweep、W3、O2。截止后新产生的休市候选废弃；不补选、不跨周期遗留。
- O2 独立调度：工作日 02:00、周五 20:00、周日 18:00；周末中间不做随 Sweep 的 O2。
- Selection 使用 Sol High、Web Search；保留原选择输出结构和两份提示词业务正文。
- EARLY + SMART 路由；保留现有交易数量约束、配仓、资金、对冲和尾盘退出策略。
- 不围绕 FULL 设计新流程；仍有独立用途或绑定在途任务的 FULL 能力不主动删除。

### 1.2 与并行 Message Bus 项目的分工

| 领域 | Message Bus 项目完成的目标 | 本轮增量 |
|---|---|---|
| Collector | 物理 work/页提交、schema3、配置与统计减负 | 去除市场休市门禁；保留真实暂停、停用、来源配置窗口和原频率 |
| BODY | 首次任务 B=90 秒/Tmax=180 秒、合法备用路线、cap/recheck 退役 | 全天持续消费首次 BODY；不另建 Sweep BODY 队列，不恢复已退役的历史自动补正文 |
| 分发 | pending 批/活动薄行/冷事实、共享准备、原相关性与 JEV | 使用逻辑行/统一接纳接口，不直接依赖即将退役的 live_deliveries/PollJournal 布局 |
| Legacy | 冻结输入、SOURCE_SWEEP 等入口共用正常处理核心，旧义务逐项接管 | 历史补扫成为独立覆盖任务；解除其与 Runtime/W3/Selection 的父子屏障 |
| 控制与存储 | 变更接纳、批量 Bus heartbeat、必要 CDC/保留/空间回收 | 仅改 Runtime 接收调度及事实周期；不重做数据库换代、Site 生命周期或压缩 |

“持续正文补全”在此解释为目标 Bus 的**正常首次获取和真实内容更新**。已终结 NO_PUBLIC_BODY/IRRELEVANT 等不因每六小时 Sweep、重启或词表变化重新取正文/重判。必要补偿保留未结束的工作、未 ACK 输入、成功 spool 和真实覆盖缺口，不借 Sweep 复活另一套 cap。

## 2. 本轮勘察证据与实际生产状态

### 2.1 版本与状态

生产样本约为 **2026-12-07 02:40–02:49 北京时间**，即 12 月 6 日 18:40–18:49 UTC、纽约周日午后；并非新夜盘实际成交窗口。

- 本地 HEAD `4307ec3a1`，勘察时分支为 `codex/message-bus-lean`，有并行项目未提交修改；服务器 Git HEAD `f3ab31f1f0276a20fe4da856447664b1c5952637`。未 pull/reset/stash 或覆盖这些修改。
- Scheduler/Executor 镜像 `ad598d0ac9bb`；Bus `01ef1ba37439`、Collector `3489c954c0ff`、BODY `32138b899cb8`。不能将服务器 Git HEAD 或本地工作区直接视作容器版本。
- 保存了 Scheduler 103、Bus 130、BODY 22、Worker 35 个源码/提示词文件，并生成规范化换行后的 SHA 清单。Runtime/交易关键代码与本地对应内容一致；若干 Bus/BODY 文件有未发布改动。
- 26 个已激活 ticker 均为 LIGHTWEIGHT；其中 SMMT 的 Control 为 PAUSED，25 个为 RUNNING。ACHR 正在初始化、尚不具备分析资格；本轮不恢复暂停或初始化中的 ticker。
- Runtime 有 3 个 PENDING CLOSED Case，分别等待 NBIS/XENE/RKLB 的次日旧 Sweep；另有 38 个 HELD Maintain，抽样是历史 SUPPLEMENTAL。它们是迁移需要分类的存量，不是可直接删除的垃圾。
- 待选交易候选为 0；执行器非终态 job 为 0。后者是本地执行账本观察，**不是券商实时持仓/未结订单为空的证明**。

证据：[安装源码清单](../artifacts/audits/sweep235_design_20261207/source-manifest.json)、[生产状态](../artifacts/audits/sweep235_design_20261207/production-state.json)、[镜像与 Gateway](../artifacts/audits/sweep235_design_20261207/infrastructure.json)、[旧任务及连接状态](../artifacts/audits/sweep235_design_20261207/legacy-and-connections.json)。

### 2.2 已确认的架构问题

| 问题 | 当前 owning source | 调整方向 |
|---|---|---|
| 市场开关绑定 ET02/XNYS 日标签 | `semantic_clock.py`、`coordinator.mode/reconcile`、Collector config、BusOrchestration | 市场时段/接收/维护分别解析 |
| 全源终态、highwater、冻结成员、20 条 Wave、整批 W3 gate | `coordinator._sweep/_run_sweep_wave_phase`、`service._run_effect` | 以正常 Case 分阶段推进替代 |
| 休市 W1/W4 同时调用，DROP 也已支付 W1 成本 | `service._resume_lightweight/_submit_hot_lanes` | CLOSED 单独采用 W4 前置，复用相同节点实现 |
| Selection 先冻结后等待、无周期过滤、随即输出 intent | `coordinator._freeze_selection/_waiting_final_maintenance`、`selection.py` | 固定候选集合、独立运行、开市才放行 |
| W1 索引与 Provisional 读取按日 | `daily_index.freeze_index`、`repository.visible_provisional` | 活动 Reference 版本与跨维护周期可见事实视图 |
| O2 按实际任务启动时钟冻结，截止后输入可能滑入 | `normal_o2.freeze_candidates/provisional_day` | Fact 入库时确定维护周期，按计划边界封口 |
| 意图/禁交易日仍依赖 ET02 | `trade_output.py`、`configuration.py`、`groups.py` | 市场所属交易日与明确有效区间；保留独立策略 cycle |
| 夜间优先 OVERNIGHT，订单统一 outsideRth | `trade_execution/sessions.py`、`ibkr_session.py` | EARLY/SMART 会话和订单参数一起适配 |
| 看板把周日夜盘判为休市 | `v2_read/calendar.py` 及 Bus 状态投影 | 区分持续采集、接收等待、休市研判和执行时段 |

### 2.3 性能证据及其限度

前次真实轻量 cohort 的 [明细记录](sweep-selection-23h-audit-conversation-20261207.md) 显示：MU 31 条从 cutoff 到父 Sweep 完成约 29 分钟，COIN 79 条约 48 分钟；最后源终态后仍分别约 11、29 分钟。Google 新文章首次发现到 BODY 首请求中位数约 226 秒，而请求到正文结果约 1 秒；部分技术源 BODY 后到首次分发决定约 837–840 秒。不能将这些混合等待全部归因于网络、L2 或 SQLite 锁。

当前生产实现仍有：BODY 全局最多 8 个执行槽；LiveDelivery 按 article block 顺序准备/处理/提交、每轮最多 32 行、0.25 秒软片；L2 同时最多两个 article group；旧 Sweep 单 ticker 逐消息执行。**32/0.25 不是可宣称的每秒吞吐，BODY 的 8 个槽也不是所有下游瓶颈的根因。**

本轮时点：Live PENDING/WAIT_BODY/L2_DUE/L2_WAIT/DECIDING 均为 0；FETCH_DUE 3,880、FETCHING 1，最老抽样均为 11 月历史 recheck。短时 docker stats 中 Bus 约 120%、Scheduler 约 155% CPU；Bus 三个相邻累计日志中 read_calls 从 187,502 增至 188,820，read_cpu 从约 3,848 增至 3,875 秒，业务 prepared_targets 保持 1，说明空转读成本仍值得治理，但不是高峰吞吐试验。

因此：先承接 Bus 项目的去 recheck、紧凑目标、共享准备和控制减负；本轮消除 Runtime 屏障。新基线下再用同 cohort 分段测量，**不先把 BODY/L2 并发整体调大**。

### 2.4 覆盖状态不是父任务成功

MU 当日旧 Sweep 的 35 个 source task：15 COMPLETE、7 PARTIAL、2 UNKNOWN、11 FAILED，而父任务 SUCCEEDED。目标状态至少分开显示：输入接纳/Runtime 释放、Case 研判进度、来源覆盖。源覆盖有缺口不阻塞已就绪消息，但不能被父成功掩盖。

## 3. 时间语义：一份解析器、多个明确用途

在现有 calendar 层增补一个小型纯时间解析入口，返回当前有效时段与下一边界；所有调用方共用，时间库使用 `America/New_York`，持久化 UTC。沿用离线交易日历及已有 overrides，不在每条消息/每 ticker 热路径向券商请求日历。

| 概念 | 用途 | 不再承担 |
|---|---|---|
| `market_trade_date` | 新交易所属日期、禁交易日期、会话和意图有效期关联 | O2/W1 索引切换、策略资金周期 |
| `closed_cycle_id/start/reopen_at` | 本次长休市身份，候选归属、补扫范围 | 按日或每 Sweep 重建 |
| `release_until_offset` / 连续接收标志 | 控制 Runtime 读到哪里 | 源采集资格、Case 成功证明 |
| `maintenance_period_id/start/end` | Fact 固化归属和维护调度 | 是否能交易、是否能运行 W3 |
| 原 `semantic_day` | 兼容历史与原统计口径，仍明确标注 ET02 | 当前市场开关和新意图过期判定 |
| 原 `Sessions.cycle_id/exit_at` | 策略资金/入场周期、RTH 收盘前 offset 平仓 | 市场 trade date 切换 |

`market_trade_date` 在 EARLY 开始即归属下一有效 RTH 日；跨 00:00/02:00/21:00 不把同一交易日的 intent 机械作废。正常周一至周四 20:00–21:00 是 EARLY 实时监测与执行时段，**不产生 closed cycle、Sweep 或 Selection**。

日历要区分 RTH 提前收盘与全部可执行时段结束：不能把 13:00 RTH 收盘直接当周末开始。全市场节假日依据日历、官方 extended-hours 规则及维护 overrides；单证券停牌/不支持 EARLY 由执行器处理，不将整个 Runtime 切成休市。

### 3.1 正常周末的确定时间表

| ET 时间 | Runtime 接收/研判 | Sweep / Selection | O2 |
|---|---|---|---|
| 周五 02:00 | 正常实时 | 无 | 前一日常周期结束 |
| 周五 20:00 | 关闭新消息即时入站；已接纳 Case 继续按原身份收尾 | 建立本次休市标量状态，不集中重抓所有源 | 固化上次维护边界至周五 20:00 的事实 |
| 周六 02/08/14/20，周日 02/08/14 | 每六小时释放已就绪增量，CLOSED 研判 | 记录释放水位及覆盖缺口；独立补缺 | 无 |
| 周日 16:00 | 释放余量，之后持续接收；仍 CLOSED | 不再等下一六小时边界 | 无 |
| 周日 17:55 | 继续接收/研判 | 冻结本周期候选并按 ticker 启动 Selection | 无 |
| 周日 18:00 | 新接收业务进入正常实时；旧 CLOSED Case 身份不变 | 合格选中结果可释放 intent | 封闭周末事实周期并启动 O2 |
| 周一 02:00 起 | 正常实时 | 无 | 恢复日常边界 |

维护区间按相邻实际边界连续连接。周五 20:00 的“周五维护”并不重新覆盖已经在周五 02:00 固化的事实；新市场交易日与 Maintain 不强求一一对应。节假日推广规则见第 11 节 D1。

六小时间隔按 `closed_start + n × 6h` 的实际经过时间算，避免 DST 切换造成五/七小时。16:00/17:55/18:00 是 ET 墙钟；夏令时正常周日分别是北京时间周一 04:00/05:55/06:00，冬令时为 05:00/06:55/07:00。

## 4. 消息接收与 Sweep：释放水位，不再组织模型批次

### 4.1 正常输入只采集一次

1. Collector 保持目标 Bus 的正常频率，持续列表、首次 BODY、相关性、去重、Buffer/Stream。删除 Collector 与 BusOrchestration 中基于 `is_session(semantic_day)` 的市场休眠条件；显式 PAUSE/停用/绑定版本等权威条件不变。
2. Runtime 在 `runtime_scheduler/service.py:tick_ticker` 的 Stream 读取/接纳处实施接收门，不挪到源侧。休市等待时不推进 Runtime 消费游标，Bus 的其他消费者不受影响。
3. 每六小时在小事务中确定该 ticker 当前 Stream head，推进可接收上界；正常循环仍每次限量读取、耐久创建 CASE 后才提交游标。已有水位恢复和 stream_admission_plan 幂等复用。
4. 16:00 设置连续接收，读取无需等待源覆盖或先前 Case 终态。晚完成的 BODY/分发结果进入新 Stream 后自然继续接纳。
5. Sweep 任务仅记录计划 cutoff、释放水位/游标进度和覆盖摘要；不复制一份全量正文/Case 清单。释放完成与研判完成分别计数，不复用同一个 SUCCEEDED 表示所有阶段成功。

不增加第二个持久化 backlog 队列；未消费 Stream 与现有消费者保留合同承担耐久 backlog。释放 head 及 consumer cursor 由原 Owner 短 CAS 提交；不能先 ACK 后建 CASE。并行 Bus 的生命周期/压缩必须继续尊重该未消费 cursor/原 pin。

### 4.2 准入与休市身份

- 正常采集已有 `AdmissionContext.observed_at`，精确时间消息仍按原捕获时刻的 30 分钟准入，不在六小时释放时重新按当前时间拒绝已合法接纳的消息。保留 DATE/UNKNOWN_FIRST_SEEN 的原日期规则和原始时钟。
- Runtime 建 CASE 时持久化本次 release/cycle 上下文；原捕获时间、归属的休市输入窗口和接收方式决定 CLOSED 身份，**不因迟到到 18:00 后处理就改成 REALTIME**。已有 REALTIME Case 也不因周五收市而转成新候选。
- 特别处理“休市前捕获、休市后发布”和“休市捕获、开市后发布”，固定原身份和原期限，不使用重试时间给消息续命。
- 历史补扫仍用 Bus Owner 创建的合法 CLOSED_SWEEP 窗口/来源任务身份；普通源 payload 不能自行申请过期豁免。取消旧 Runtime 对 `parent SWEEP 必须存在/完成` 的依赖时，保留可验证的窗口 owner 和原幂等键。
- Buffer 合并须保留成员的准入上下文；CLOSED/REALTIME 或不同周期不能被合成一个含糊的交易身份。已有 accept_stream 按 context 分组能力可复用，必要时补充 cycle/release 分组键。

### 4.3 历史覆盖与失败补偿

每六小时先根据 Collector 目标 work 的已提交安全进度/覆盖事实检查**缺口**，只为缺口生成源级范围补偿，不给所有来源重复发完整历史查询。分页成功输入先耐久接纳再推进 cursor；部分失败只补未覆盖部分，复用原 stable input/article×ticker/正式消息唯一键。

补偿可晚于 Runtime 释放完成，不阻塞其他源/消息；其迟到消息仍归属原 cycle，截止后的交易候选按第 7 节废弃，但事实处理继续。BODY/JEV 已终结历史结果不因“覆盖补齐”重开。来源不能证明完整覆盖时报告 PARTIAL/UNKNOWN 和明确缺口，不伪造 COMPLETE，也不据此永久停正常采集。

Owner 是两项目交界：Bus 项目提供统一接纳和 source-work 真实进度；本轮提供 release/cycle、补偿窗口和汇总，不依赖旧 poll-run/旧 delivery 实体表。接口先以现有任务 receipt 加少量标量扩展实现，不新建泛化 coverage 平台。

## 5. 单一 Runtime Case 生命周期

```mermaid
flowchart LR
  Stream[既有 Bus Stream] --> Gate[Runtime 接收水位]
  Gate --> Case[既有 CASE 与消息 pin]
  Case --> W4[休市 W4 有界并行]
  W4 -->|DROP| Archive[正常归档]
  W4 -->|PASS / 豁免 / fail-open| Serial[同 ticker W1 串行]
  Serial -->|满足原路由条件| W3[正常 W3 effect / Worker]
  W3 --> Facts[Operations / Provisional Fact]
  W3 --> Candidate[本周期休市候选]
  Candidate --> Select[17:55 独立 Selection]
  Select --> Release[开市时资格复核与 intent]
```

### 5.1 节点复用和最小状态

- 给新 CLOSED/LIGHTWEIGHT CASE 一个明确的编排版本；在现有 CASE receipt/状态中持久化 W4 完成、W1 就绪/完成、route 提交等必要阶段。复用已有 W4/W1 round receipts，不新建模型结果格式或第二套任务树。
- W4 只依赖消息材料，先完成它；DROP 直接按原语义归档，避免 W1 调用。固定 source 豁免、W4 技术 fail-open、原 FULL/BODY_MISSING 等门禁不变；Control 撤权、丢 lease 等不是“技术失败放行”。
- 跨消息 W4 使用现有 Case/模型执行槽的有界资源上限；未取得执行资格的等待不另建线程，实际同步 provider 调用沿已有有界池执行。不再创建 `_sweeps` 模型池或为每个 ticker 新增独立池。生产原 CASE 上限为每 ticker 6，不可把它误认为 W1 已串行。
- 同 ticker 的 CLOSED W1 使用数据库中的既有任务 claim/fence 扩展为**阶段级唯一执行**。不能只靠内存 Lock，也不能在 W1 前持一个覆盖全部 Case/W3 的大锁。
- W1 选择已完成 W4 的 ready Case，按已有 Stream offset/稳定 ID 排序；未完成 W4 不形成整批等待。只要求 W1 不重叠，不引入“所有前序 W4/W3 必须完成”的新屏障。
- 每个 W1 完成并提交原 route 后立即放出其 W3 effect；W3 不再检查 `w3_batch`。W1 完成就释放 ticker 阶段资格，W3 使用原独立 lease、线程/异步调度、Worker receipt 和资源控制。
- 阶段间保存结果后让出 claim/执行槽，不让一批 WAIT_W1 Case 占满所有 W4 槽。恢复只重试未完成阶段；成功 W4/W1 不重新计费，未知 Worker dispatch 先 reconciliation。

### 5.2 冻结输入与事实可见性

消息/PIN、编排版本、W4 模型/提示词在接纳时冻结；**W1 的 Reference/Provisional 快照在取得 W1 阶段资格时才冻结**。不能先批量建 Case 并冻结同一份 Provisional，再宣称串行 W1 已能看到前一个 Case 的提交。

W1 一旦开始，其输入/成功 round 不因恢复或 O2 切换改写；其 W3 沿用该 Case 的有效上下文。W4 不需要为读取 W1 背景提前锁定一整批研究 bundle。已经冻结的历史 Case 保留旧 pin/解释方式。

W1 串行保证上一 W1 已提交状态可见，**不保证上一异步 W3/Operations 尚未生成的 Fact 已存在**。这与“不等 W3、立即推进”的要求一致；使用原去重和后续可见事实能力处理，不为消灭所有并发重复等待前序 W3。

正常 REALTIME 保持 `_submit_hot_lanes` 的 W1/W4 并行和原并发合同。本轮不顺带把日常 W1 改串行，也不改变正常节点模型。

18:00 后尚未完成的 CLOSED W1 仍受该阶段串行规则约束，但不持有阻止新 REALTIME Case 的 ticker 大锁；正常实时不等待历史队列排空。跨两类 Case 的 Fact identity 分配沿原事务保证唯一，已冻结输入不相互覆写。

### 5.3 应退役与保留

| 退役新工作中的机制 | 继续复用/保留 |
|---|---|
| SWEEP_WAVE_SIZE、wave/member checkpoint、两段逐波遍历 | 正常 CASE/round/effect receipt 和成功结果恢复 |
| `sweep_members/effective_members`、整批 `sweep_bundle/w3_batch` 作为执行屏障 | 消息 pin、Case 输入版本、Control epoch、短事务 fencing |
| `_sweeps` 专用模型池、全源终态/highwater 先决条件 | 正常调度池与独立 W3 Worker |
| Sweep 自动 `maintain:sweep`、Selection 等 final Maintain | 独立 Maintain 任务、activation CAS、已成功 O2 receipt |
| 新增 supplemental/drain Sweep 父任务来执行单条迟到 Case | 原 CASE 去重键、同一 ID 恢复、独立来源补偿任务 |

旧字段不是上线即从所有历史 payload 删除。新编排不再生产它们；待真实在途义务映射完成后移除旧执行器，仅保留仍被冻结任务引用的读取兼容。FULL 的独立 W2/Policy 与历史恢复不在删除范围。

## 6. O2：周期归属、可见性与发布分开

### 6.1 周期安排及输入确定

在相同日历解析器中计算相邻 Maintain 边界；正常星期内 02:00，周五额外 20:00，周末中间不调度，周日 18:00，再周一 02:00。每 ticker 一个可恢复 Maintain 任务，复用 `maintenance.py` 的 O2 分页、Worker receipt、输出校验与 activation，不等待 Runtime/Selection。

Fact 在**实际耐久插入事务**中获得 `maintenance_period_id`，由该时刻的边界计算；不按消息发布时间、Case 业务日、模型返回的旧 created_at 或 O2 实际启动时间分配。边界采用半开区间，边界及其后提交的 Fact 进入下一周期。

采用候选表少量可空标量字段/必要索引即可：保留原 candidate_identity、source_message_id、trading_date 和 payload；新增维护周期身份。历史只为未固化、在途和确有可见依赖的记录补标，不全表重写 37 GiB Runtime 库，不另造 Fact 账本。

O2 冻结目标 `period_id` 的已提交集合及小型 highwater/ID receipt；任务晚启动也不能将边界后新 Fact 夹带进去。去除 `_waiting_cases` 的 Case 完成等待和 `bounded_inputs` 的日/Sweep 绑定：本轮轻量 O2 输入就是已属于该周期的 Fact，不要求某一天/某 Sweep 的 W3 全结束。

### 6.2 不等待 O2 的事实连续可见性

当前 `visible_provisional(ticker, trading_date)` 和日索引不足以直接支持本需求，必须一起调整，不能只改 cron：

1. W1/Selection 读取“所 pin 活动 Reference + 尚未被该 Reference 纳入的可见 Provisional”。可见事实跨前一未完成 Maintain、当前周末及新周期，不在 02:00 或周日 18:00 突然消失。
2. `daily_known_index` 的新读入口使用维护上下文/Reference 版本作为缓存身份；O2 发布后，新 W1 读取新的活动索引，已经开始的 W1 使用原冻结索引。旧日索引保留用于历史恢复，不覆写历史输入。
3. 保留 `daily_index` 的 library bridge、事实内容去重、`reference_capture` 和已有版本 pin 思路；同一 Fact 的稳定 identity 为主、已有内容指纹辅助，防止旧 Provisional 与新 Library 双重展示。
4. O2 产生新版本后，仍通过已有 activation CAS 一次切换该 ticker 的有效 bundle；不等待所有 ticker 一起成功。禁止在切换前先把输入事实从可见集合移除。
5. activation 成功后再按原幂等 `_consume` 标记已处理；若此时崩溃，新 Reference 已是权威，恢复补 ACK/consume 即可，不重新跑成功 O2，也不再次导入同一 Fact。
6. 跨库读取遇到 activation 切换，只重取不一致的小型头/集合，或使用已 pin 的旧组合；不拿全局锁阻塞 Runtime。新旧组合都须有“Library + 未被此版本吸收的事实”的完整视图。
7. 迟到 Fact 进入下一周期后立即可见；不为它重开旧维护周期、派生 supplemental O2，或滚回更旧 Reference。

这部分是必要的一致性修改，但不重写 Event Library，不新建全局事实同步服务。验收重点是跨 02:00、周五 20:00、周日 18:00 的具体交错，而不是笼统测试最终行数。

## 7. Selection：固定集合、一次判断、延迟释放

### 7.1 候选截止与周期隔离

- 任务唯一键为 `selection:{ticker}:{closed_cycle_id}`，持久化 `freeze_at=17:55 ET`、`release_at=18:00 ET`；身份不再依赖 Sweep 任务或维护“day”。
- 候选有效时间由**原交易判断耐久提交事务**确定，不用恢复/投递重试时钟冒充新决定。只接受本 cycle、原交易资格有效、在截止前已提交的候选；任务延后调度也不扩大集合。
- 截止后 CLOSED 的 LONG/SHORT 直接记明确的截止废弃处置，保留 Case/分析审计，不留下 PENDING 候选。截止前判断已提交、但候选投递因故延迟的情形，复用原原子提交/intent receipt：不能靠迟到补写制造一份新的截止前候选。
- 把原候选写入与选择快照分开事务中的竞争封住：冻结记录和候选可选资格检查使用同一 Runtime 库的短事务顺序，cutoff 是固定墙钟。与 cutoff 相等的提交归截止后。
- 非选中候选全部终结；选中但释放失败有明确终态/原事务重试，不补选第二个。跨周期旧 PENDING 明确退出，不进入本期。

### 7.2 17:55 的输入与执行

冻结每 ticker 的候选 ID/方向/证据、D1、当前有效 Reference 和可见 Provisional，以及必要原 realtime 输出。**不等 Sweep、W3 或 O2，不因为 18:00 O2 发布而重跑模型。**空候选直接 EMPTY，不创建 Worker。

仍使用原 `SelectionResult(selection_id,candidate_id,reason)`：最多一个现有 candidate 或 null，不创建新方向，不将 Web Search 得到的新想法变成另一条交易。Web Search 可在本次正常执行期间获取资料，候选集合始终不变，不允许后来消息补入竞争。

复用 ReceiptWorker/原 Worker：显式选择与轻量 W3 一致的 `gpt-6.2-sol/high`、provider 和常规 service tier；不能沿用全局默认 Luna/max。正常 W3 的 Sol 路由来自 `w3_models.freeze_case_profile`，Selection 当前绕过它，需要抽取小型共享 profile helper，而非改所有 W3 模型。

本轮[实际设置核验](../artifacts/audits/sweep235_design_20261207/runtime-settings.json)：W4 和轻量 Sol 路由均已开启；全局 W3 默认仍为 Luna/max、timeout=600 秒。这也解释了为什么不能只修改 Selection 的模型名称或假设其必然五分钟内完成。

### 7.3 提示词/工具装配

当前 Selection 将 weekend_sweep.md 写为 AGENTS.md，又拼入 user prompt；同时 `read_only=True,data_mcp_enabled=False` 会默认禁用 Web Search。它也没有使用正常轻量 W3 的 lean harness。

调整 `selection.py`、`codex_worker/schema.py/sdk_runtime.py/w3_harness.py` 的任务装配：

1. 新增窄范围 `selection` phase/任务类型，复用现有 lean-v2 Native 能力；不假装它是普通 W3 trade_decision，也不依赖不存在的母线程模板。
2. 取同一冻结 execution bundle 中的生产 trade.md、weekend_sweep.md，各注入一次，记录各自哈希；不从后来变动的磁盘文件替换本次冻结文本。
3. 清除自动 AGENTS/Skills 发现、与此任务无关的基本指令、Operations/Policy 维护流程。保留正确的只读边界、必要文件读取、Web Search 和原输出 schema。显式 `web_search_mode='live'`，不被默认只读分支覆盖。
4. 两份正文逐字保持。宿主的 Selection phase wrapper 只说明本次评估对象、字段映射和原 SelectionResult 优先输出合同，避免 trade.md 的普通 LONG/SHORT schema 或旧 Policy 文本误导轻量选择；这是编排适配，不改业务正文。
5. 不加载 W3 Case 的 Operations/写库技能，不为 Selection 开启无关 MCP、shell、子代理或另一套调度。必要 D1/Reference/候选材料沿原工作区只读提供，Web Search 使用正常 W3 的现成工具能力。

用实际 Worker 请求/消息快照验证两份正文各出现一次、模型 High、搜索工具可用和输出 schema 正确；只检查文件存在不能证明消除了重复注入。

### 7.4 开市放行

模型结果先写为已选择结果；**17:55 不调用会生成可执行 READY intent 的 record/deliver**。复用现有 `TradeOutputService` 和 delivery worker，于 `release_at` 到达后以 `trade:{selection_id}` 唯一身份写入/交付。

开市前准备的结果与开市放行分离；18:00 时重新检查 Control、ticker 激活模式、执行配置、账户、禁交易日和原重复交易/事件检查。过期、暂停、已移除或配置不可用均明确拒绝；不绕过资金/仓位/成交约束，不额外调用模型复核。原历史候选的业务理由不因开市自动重新变新。

原正常实时 12 分钟延迟限制继续执行，时钟使用原消息时刻，不因迁移重置；有效 Selection 的休市来源按专有释放合同放行，不错误套用实时 12 分钟把所有周末候选拒绝。新 intent 使用明确的所属交易日/有效截止，跨 02:00 不误过期；不在迁移时给已经过期的旧 intent 续期。

17:55 启动而 18:00 尚未返回的处理是唯一尚需确认的正常周末时序政策，见第 11 节 D2。

## 8. IBKR 10.53 与 EARLY/SMART

### 8.1 实际版本与本次核查限度

本轮安装证据：Gateway 桌面/运行 jar 为 **10.50**；应用 Python **3.11.13**、官方 **ibapi 10.49.2**、protobuf **5.29.5**。Order 有 includeOvernight、没有 includeEarly/conditionsIncludeEarly。Dockerfile.v2 从固定 approved 镜像复制 10.49.2，并硬编码 protobuf 5.29.5；只改 build arg 不会升级实际安装包。

逐项名单已由激活配置/执行配置生成：26 个已激活 ticker + 6 个 ETF，共 32 个。现役 RUNNING 为其中 25 个 ticker；SMMT 暂停，但保留在兼容清单。ETF 为 **SOXL、SOXS、SQQQ、TNA、TQQQ、TZA**。初始化 ACHR 不当作已激活现役，正式激活时走相同检查。

对 7497 的独立只读 client 9107 首次握手超时；用新 client 9108 分别复核 7497/7496，均未形成有效连接，未取得 serverVersion 或合同回执。生产 LIVE 连接同一时段为 RECOVERING。**本轮没有取得任何证券 EARLY 支持的肯定或否定证据；不能把 32 个全部标支持，也不能因旧 Gateway/握手失败标“不支持”。**

清单：ABSI、ALM、BE、CEG、CGEM、COHR、COIN、GPCR、INTC、IONQ、IVA、KOD、LAES、MU、NBIS、ONDS、PRAX、QUBT、RGNX、RKLB、SECZ、SMMT、SNOW、UAMY、USAR、XENE，以及上述 ETF。

证据：[合约核查及未完成状态](../artifacts/audits/sweep235_design_20261207/ibkr-contracts.json)、[两端口复核](../artifacts/audits/sweep235_design_20261207/ibkr-handshake-recheck.json)。没有为了检查而连接现有订单 writer client ID、重置 Gateway、请求交易或修改账户。

### 8.2 官方合同及路由矩阵

官方 10.53 发行说明新增 includeEarly/conditionsIncludeEarly，废弃 includeOvernight；下单文档要求直接 EARLY 不带 outsideRth。旧版重定向说明与通用“退役 OVERNIGHT”说明存在版本适用差别，**本方案不依赖旧名称自动兼容**。

| ET 会话 | 优先交易/报价路由 | 订单装配 |
|---|---|---|
| 正常周日 18:00–21:00 | EARLY | LMT、DAY；不设置 outsideRth；普通 EARLY-only 不主动打开跨会话留单 |
| 周一至周四 20:00–21:00 | EARLY | 同上；属于正常实时，非休市候选 |
| 周日至周四 21:00 至次日 20:00 | SMART | 原 LMT、DAY；按 RTH/EXTENDED 设置 outsideRth，夜间不再首选 OVERNIGHT |
| RTH 及提前收盘 | SMART | 沿 RTH 实际边界和原策略，不把 RTH 延长到夜盘 |
| 周末/假日无有效会话 | 不下新单 | WAIT_SESSION/原 intent 有效期；不重解释为可交易 |

SMART + includeEarly=True 是官方允许的 EARLY+DAY 挂单组合，但不默认给所有订单打开。默认按所处会话明确路由，沿原撤单/核对/重挂机制处理边界；需要贯穿会话的订单才显式保存 includeEarly 资格。WhatIf 和真实下单必须共用同一订单构造器，避免预检 EARLY、实单却带 outsideRth。

### 8.3 具体修改模块

- `sessions.py`：EARLY/SMART 会话、周日 18:00、周间 20:00–21:00、节假日；仍保留 parse_hours 作为券商合同验证；`exit_at/cycle_id` 继续按 RTH close-offset，不改成 20:00/21:00。
- `ibkr_session.py`：contract、WhatIf、submit/修改、open/completed order callbacks 和异常代码；统一构造并冻结 exchange/tif/outsideRth/includeEarly。不能只向旧 Python Order 动态添属性而没有正确序列化。
- `executor.py`/`market_data.py`：21:00/20:00/18:00 边界重取/校验合同和报价，重新确认 session；报价订阅按账户/连接代次/证券/venue 复用，退出后准确释放；禁止 EARLY 报价替 SMART 实单定价。
- `repository.py`/恢复：原 orderRef、client/order/permId、attempt、成交归属和部分成交剩余量保持；restored working order 保存并核对真实会话字段。撤单后确认终态/残余成交再重挂，不跨路由同时留两张单。
- 原备用路由仅在实际合同和时段允许时使用；21:00 前不支持 EARLY 的证券等待 SMART 开放，不假设换路由可突破休市或权限。
- 主仓/对冲先检查本组所需全部资产的可执行会话、合同、原报价与保证金条件。若 ETF 不支持 EARLY，默认整组等待共同支持时段，不能先裸开主仓再等 21:00；部分成交/迟到成交继续使用原组恢复和退出机制，不承诺跨资产原子成交。

### 8.4 升级与镜像重建顺序

1. 取得官方 10.53 系列 Linux API 源包与 Gateway 发行包，记录具体 patch 版本、SHA 和包内 requirements；固定 approved 来源，不从非官方 PyPI 同名包替代。
2. 建独立依赖镜像，真实安装官方 pythonclient；移除旧 10.49.2 固定 COPY，按新包要求调整 protobuf 并执行依赖检查。不能直接照抄 C++ protobuf 版本当作 Python 要求。SDK/Native 0.172 及其他无关依赖不顺带升级。
3. 先在隔离应用镜像核验 includeEarly 的序列化、server capability、callback/Decimal/OrderState、error、completed/open orders、历史与新闻请求；确认旧冻结订单/记录仍可解码。
4. 沿既有发布 Owner，在无待恢复委托或完成核对后暂停唯一订单 writer；备份 Gateway 配置/安装和镜像回执。升级实际 Gateway，保留账号登录/权限/端口/relay/防火墙；若需要重新登录/2FA，在实施时由用户完成，不能仅换桌面快捷方式名。
5. 先只读验证 Gateway 版本和连接，再接入新依赖镜像的执行器与数据消费者。更新实际使用 ibapi 的角色：Executor、Collector/Bus 的 IBKR news、研究历史/行情、Worker 等按实际安装依赖清单重建；不留下另一角色继续加载旧 decoder。
6. 原 writer 恢复前，核对真实未结委托、成交、持仓和本地账本；保留原单 writer 锁。现有 RECOVERING 握手问题先查清，不能把升级成功与连接恢复混为一谈。
7. 32 证券输出 SMART/EARLY 合同能力矩阵：conId 一致、validExchanges、实际时段、marketRule、LMT、实时双边报价/订阅、做空及账户权限；缺证据按未验证，不按“不支持”降级全 ticker。

必要验收顺序为离线构造/恢复 → Paper/WhatIf（能力限制单列）→ 生产只读合同/行情/新闻 → 有效自然会话观察。任何新增真实测试订单另行明确授权，不能以合约发现/WhatIf 成功声称实盘成交验收完成。

## 9. 性能与控制面：改剩余瓶颈，不重复造设施

| 项目 | 本轮做法 | 验收指标 |
|---|---|---|
| BODY 排队 | 接目标 Bus 的首任务预算与公平调度；Sweep 不再集中触发第二轮 BODY；不复活 recheck | 首次发现→领取、permit 等待、真实执行、结果提交分别计时 |
| 分发/LiveDelivery | 使用目标逻辑行 adapter；先共享准备/短提交，不绕过原相关性/JEV | BODY 结果→分发就绪→首次决定→Stream，逐段 P50/P95/最大与最老年龄 |
| L2 两组上限 | 先测目标 Bus 版本是否持续饱和；若确为瓶颈，仅将现有 continuation 并发改为小型可配置上限，按 2→4 验证 | 活跃/排队、provider 限流、每组耗时；不影响确定性发布、不无界创建任务 |
| Runtime 入站 | 保留已有批量 `_ingress_round/stream_positions`、header-only 和按 ID dispatch，新增 release 标量同批读取 | 消息接纳到 CASE 创建/调度；每消息读写/内容解引用次数 |
| Runtime 后台扫描 | 用原 pending-task/effect 索引和下一 due 边界唤醒，忙时有界轮询兜底；空轮不反复 hydrate receipts/研究材料 | 无消息 CPU、调用/事务数、WAL、控制变更生效时间 |
| W4/W1/W3 | W4 先筛、W1 只串行其自身、W3 单 Case 即时派发；去逐 member checkpoint | 各阶段排队与 provider 分开，首条 W3 时间、吞吐、重试计费 |

不增加凭证 TTL、辅助探针停采、全局大缓存或跨系统交易权限缓存。真实 Control/epoch/撤权检查仍在原提交/下单权威位置；复用一轮小型只读事实与配置变更通知，不能为了性能丢失暂停/切模式效果。

Trade intent delivery worker 的 limit=20/s 与 **LiveDeliveryWorker** 是不同路径，不把两者混为一个吞吐限制；前者本轮只补开市释放条件，除非实测显示积压，不顺便扩容。

## 10. 实施顺序、存量迁移与验收

### 10.1 按实际依赖拆分

| 批次 | 可执行修改 | 依赖/完成条件 |
|---|---|---|
| P0 合同与基线 | 通过 D1/D2；固定实际镜像/提示词/目标 Bus 接口；建立边界与恢复 fixture | 用户已定业务不再重议；不发布半套时间逻辑 |
| P1 IBKR 兼容 | 统一订单构造、EARLY/SMART、官方 API/依赖镜像和 Gateway 升级 | 实际连接恢复；32 证券能力矩阵和新闻/行情回归；独立于 Sweep 发布 |
| P2 时间与事实读写 | 小型时段解析器、维护周期字段、W1/Selection 连续事实视图、新意图字段 | 先有读兼容，再启用新维护生产者；旧 Case/intent 不重写 |
| P3 Case 阶段化 | CLOSED W4 前置、W1 阶段串行、逐 Case W3；新编排版本 | 新消息与迁移旧 CASE 同一 Owner；普通实时链路结果不回退 |
| P4 接收/覆盖/维护 | 去市场休眠、六小时 release、16:00 连续接收、独立补缺与 O2 | 以 Bus R3/R4/R5 对应统一接口稳定为前提；P2/P3 必须先到齐 |
| P5 Selection/放行 | 固定周期/截止快照、Sol High/Web、两提示词各一次、开市释放 | Worker selection phase、输出服务和 delivery 同批兼容；不提前交易 |
| P6 显示/退役/自然验收 | 新时间/节点/覆盖展示、退旧 producer/pump、业务自然窗口验收 | 不以旧父任务成功冒充完整；保留原冻结记录可读 |

P2–P5 可分提交与隔离验证，但**业务启用是一次协调切换**：先落兼容读端/Worker/迁移器，确认后再切新 release 与 Maintain/Selection 生产者。不允许 Collector 已连续采集、Runtime 却仍按旧每日 Sweep 自建父任务的半成品长期运行。

### 10.2 存量迁移只处理真实义务

1. 切换前短暂停止 Runtime 新接纳/旧 Sweep 生产者，等待正在写入的阶段落稳；Bus 持续采集，未消费 Stream 仍保留。唯一订单 writer 的升级窗口单独协调，Collector 不需为了模型流程长期停机。
2. 逐 ticker 记录原消费 offset、已创建 CASE/source ID、固定输入和 round/effect receipts。新水位从同一 cursor 起，不从 0 回放，不把创建 CASE 当作尚未创建再生成一次。
3. 旧未开始 CLOSED CASE（包括本次抽样三条）按原 ID 转阶段化调度；保留 source、cycle 和准入时间。已成功的 W1/W4/Worker 结果复用；已 RUNNING 或 UNKNOWN dispatch 先按原 lease/Worker receipt reconciliation，不能一边旧波次处理、一边新路径处理。
4. 旧 source/page/JEV/BODY 义务按 Bus 目标项目的接管规则继续；覆盖补偿 receipt 映射后旧父 task 可明确标“已交接”，不把 FAILED 全改 SUCCEEDED。未来 due、未过期 lease 和已成功 spool 保留。
5. 旧 Maintain 成功 receipt/activation 不重跑；在途正常 O2 完成或按相同 task 恢复。38 个 HELD supplemental 按已有行政退休原因分类，未固化事实进入下一正常周期，不把 HELD 全部恢复成新的模型任务。
6. 历史 PENDING 候选按原周期过期/关闭，已选结果和已交付 intent 保持原唯一键，绝不借迁移重放历史交易。旧 intent 不追改期限；新时间合同带版本，仅作用于新意图。
7. 验证所有旧 producer 停止生成 Wave/supplemental parents 后退旧执行入口。FULL 仍有真实独立用途的 handler/decoder 保留，不为本轮做全仓删旧代码。

回退新生产者只能发生在唯一 Owner 停稳后；若新版本已经生成新字段/新周期任务，使用兼容读取版本继续处理，不能直接降到不会解释新状态的旧镜像、重启旧 Sweep 重放。保留原库与回执，避免为回退建设永久双 pipeline。

### 10.3 必要验收清单

| 范围 | 关键用例/证据 |
|---|---|
| 时间 | 周五 19:59:59/20:00、每六小时、周日 15:59/16:00/17:55/18:00/21:00、工作日 20/21、00/02、DST、周一假日、周五假日/提前收盘 |
| 接收 | 休市仍按原 cadence 列表/BODY/分发；水位前后捕获/发布交错，合法旧消息不被二次年龄检查丢弃；重复页/重启唯一 CASE |
| 阶段 | 休市 W4 DROP 无 W1 调用；PASS/豁免/fail-open 可达 W1；同 ticker CLOSED W1 无重叠；首条 W3 不等其他源/Case；正常实时 W1/W4 仍重叠 |
| 恢复 | W4 成功后崩溃、W1 成功后路由前崩溃、route commit 后 dispatch 崩溃；旧 lease 迟到不可覆盖；成功节点不重收费 |
| 事实 | 三类维护边界前/后插入、模型早返回但晚提交、O2 延迟启动/失败/长运行、activation 后 consume 前崩溃；W1/Selection 持旧 pin 与新 Case 读新版本并发 |
| Selection | 空集、0/1 winner、跨周期污染、截止竞争、17:55 后 CLOSED 决定（含 18:00 后完成）、Control 暂停/配置变更、结果重放/投递重试、D2 选定政策 |
| 模型装配 | Sol High 实际请求；Web Search 真可用；trade/weekend 正文各一次且 SHA 不变；原 SelectionResult 无新字段/新交易方向 |
| 交易 | 01:59→02:01 不误过期；原实时 12 分钟仍有效；资金/次数/单 ticker 活动组/配仓边界；主仓与 ETF 会话不同、部分成交、撤单迟到成交、重挂、恢复与退出 |
| IBKR | 32 合同矩阵、EARLY outsideRth 互斥、SMART extended、20/21/周日18边界、WhatIf/实单构造一致、行情代次/历史 bars 与新闻回调；Paper 无法覆盖项单列 |
| 覆盖 | FAILED/PARTIAL/UNKNOWN 不伪报 COMPLETE，失败源不阻塞已就绪消息，补偿后同消息不生成重复 Case，已终结历史 BODY/JEV 不被复活 |
| 前端 | 用已有状态/节点展示 W4→W1→W3、等待下次释放、处理中/覆盖缺口/候选废弃；无采集休眠假象；1262/1559 桌面检查，不另做新管理平台 |
| 性能 | 旧 MU/COIN cohort 确定性重放比较模型调用数/排队/首次 W3；目标 Bus 上同强度 cohort、连续采集峰值与运行 26 ticker 六小时释放峰值；标出各阶段最老年龄、CPU/WAL/重试，不能只测排空 |

本轮只勘察，不执行新架构回归；此前 81 passed/4 failed 仅作已有测试债务参考。修复过时测试桩/任务命名及已退役 supplemental 预期，再补上述交错测试；不要修改断言来掩盖真实缺口。重要业务代码修改完成后按仓库要求追加 changelog，发布回执另记实际验收。

## 11. 统一列出的待决策项与处理建议

只有以下两项需要业务决定；其余为已明确要求或常规工程实现。

### D1. 节假日及异常长休市如何推广 16:00/17:55/18:00

**缺口：**正常周末规则不能直接覆盖周一休市、周五假日、提前结束延长时段或假日傍晚恢复。固定星期日 Selection 可能在没有可执行会话时生成选中结果，也可能提前关闭候选后又等一天。

**建议：**以实际市场长休市 `C→R` 为锚：从 C 起每六小时释放；`R−2h` 连续接收；`R−5min` 冻结/Selection；R 启动休市周期 O2 和放行；C 执行前段 O2。正常周末严格得到用户指定时间。R 用全市场可用的 EARLY/SMART 日历，单 ticker/ETF 不支持 EARLY 不改变全局 R，只由执行器等共同可执行时段。

提前 RTH 收盘不自动改变 C；若延长会话也提前结束，则采用实际全市场结束时刻。这个推广不引入临时人工排程平台，复用 calendar overrides。

**备选：**特殊假日仍固定周日 17:55 选择，延后执行至下一有效会话。会产生更长的候选时效间隔，不建议作为默认。

### D2. 17:55 启动的 Selection 晚于 18:00 才返回

**冲突：**“17:55 开始模型”不能保证“18:00 已有有效选择”。当前 Worker 超时配置以数百秒计，Web Search 也可能跨过五分钟；不等其他任务解决不了模型自身耗时。

**建议：**候选集合和上下文在 17:55 固定，一次正常判断沿现有 W3 timeout/恢复合同运行；返回早则等 18:00，返回晚则结果耐久提交后立即执行原资格检查并释放，记录真实迟到。不补候选、不重选、不模型复核；超过原有效交易窗口明确关闭。

**备选：**18:00 是本次选择硬截止，届时未成功提交结果就全部放弃，并拒绝迟到模型输出。这样保证严格开市前完成，但会主动丢弃慢请求，实施时需准确取消/处理未知 Worker 状态。

“17:55 后新产生的休市候选废弃”已明确，无需再次决定：即使它们来自 17:55 前已开始的 Case，或直到 18:00 后才完成 W3，也不能转成实时交易。丢弃的是交易资格，Case 的事实/审计继续保存。

## 12. 官方资料与证据使用边界

- [IBKR TWS API 下单：EARLY/SMART、outsideRth 与旧 OVERNIGHT 的版本说明](https://www.interactivebrokers.com/docs/tws-api/doc/orders/place-order)
- [IBKR 2026 API 发行说明：10.53、includeEarly、会话与 trade date](https://www.ibkrguides.com/releasenotes/prod-2026.htm)
- [官方 API 下载入口：Latest 1053.01、Stable 1050.02](https://download2.interactivebrokers.com/installers/tws-api/index.html)
- [API 官方来源和安装版本要求](https://www.interactivebrokers.com/docs/tws-api/doc/download-the-tws-api)
- [IBKR Early 时段与节假日说明](https://www.interactivebrokers.com/support/faq/content/will-us-early-trading-available-377201257)
- [NYSE Extended-hours FAQ](https://www.nyse.com/publicdocs/nyse/NYSE_Extended_Hours_Trading_FAQ.pdf)

官网下载页的 10.53.01 是可用目标版本，不代表本轮已安装或完成兼容验收；Python protobuf 依赖须以取得的官方包要求与实际构建为准。合约查询受握手不可用阻塞，新闻/行情/WhatIf/实盘会话验收仍待实施阶段完成。本轮没有以生产交易补测，也没有把设计中的时间表写入生产。
