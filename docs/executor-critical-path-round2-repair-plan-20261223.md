# 交易执行关键路径二轮排查与修复方案

2026-12-23；**已按最新指令完成开发与生产发布；开发与性能验收见 [本轮报告](execution-critical-path-development-acceptance-20261223.md)，版本及健康见[发布回执](execution-critical-path-production-release-20261223.md)**。时间统一 UTC，耗时为 ms。执行对象为普通/Fast Lane 的既有交易执行链路，不扩展 NWD 交易能力。

本文件已补入同日定向排查：常驻行情复用、WhatIf 证据复核、合并交付的占锁成本及心跳消费者依赖。补充不改变其余合理修复项；新增 Q2，收紧 D1/S1 的实施与验收条件。

> **开发约束更新（用户最终指令，优先于下文保留的排查原文）：** 健康、连续的实时订阅不再仅因超过5秒未更新而刷新或失效；此规则统一用于盘口准入、刷新复核、最终取价、WhatIf后的发单检查及共享行情的退出监测。下文涉及“不得放宽5秒”“确实过期才刷新”的旧限制已被替代。断线、异常、缺失、无效盘口仍恢复，价差及其余风险阈值不变。Q2继续用于确有必要的刷新，不增加订阅覆盖或频率。非连续快照仍保留原价龄约束，持久化的连续标记不能代替当前真实订阅绑定。

## 1. 执行结论与目标

本轮在[自然交易复盘](execution-latency-natural-trade-review-20261223.md)基础上补查源码、尚存生产日志、其他发布的原始事故回执，并做断网隔离和生产 SELECT-only 验证。

**最高目标是意图释放→实际发单整体提速；其次是最终有效报价→实际发单，二者同时报告。** 沿用上轮指标名 P1=整体、P0=报价关键段，但不再把指标名中的数字当本轮工作优先级。

明确可执行的修复集：

1. 将同一 SQLite 内的本地交付从四次独立提交收敛为一次原子接收，保留通用外部 adapter 的 UNKNOWN 协议。
2. 消除准备流程的全体汇合屏障，复用已取得的主仓/对冲合约结果；让主仓检查和独立对冲准备重叠。热盘口使用既有内存结果合并开始/通过写入。
3. 资金账本只读取实际需要的关联字段；保证金决策与最终提交屏障共用一次事务。保留逐单、原参数 WhatIf、资金复核及 SHORT 降额规则。
4. 保留已上线的 NWD 启动 DDL 修复，只缩短非关键维护写等待；不把“超时改小”当持锁根因修复，不改原始券商事件可靠性。

**不可承诺的部分必须说清楚：** 历史 ALM/ONDS 的每项 IBKR/线程/COMMIT 数值没有被完整记录；本轮不能补造它们。真实新鲜行情等待和原参数 WhatIf 在业务上有先后依赖。如果二者外部实耗之和已超过某个预算，内部代码再快也无法保证每笔总时长低于该预算。不能通过删除 WhatIf、预检后换价、后移 released_at/captured_at 或放宽盘口/5 秒阈值达标。

## 2. 证据、版本与结论强度

### 2.1 本轮发现了生产版本漂移

上一轮自然交易对应 executor `20cdee5625c3`、最终发布 `2d8ab02d`。本轮开始前另一项发布已重建 executor/delivery/scheduler，目前镜像分别为 `b5d19b73e50f` / `ded5d65ce5ec` / `d9cf19894675`，见[角色快照](evidence/execution-latency-round2-20261223/current-role-images.txt)。因此当前 `docker logs` 不含被替换容器的所有历史日志；“窗口为空”不能当“当时没有告警”。

本轮隔离验证采用历史 executor 镜像的完整 trade_execution 包，搭配同轮 scheduler 基础镜像和原始测试夹具；没有用当前 scheduler 携带的旧 TE 副本替代真正 executor。当前 scheduler 的 TE 副本甚至不能完整导入最终 executor，属于角色副本差异，不能据此诊断实际 writer 出错。

开发前 Sol 必须再次核对三角色实际源码与本地差异，保护同期退出策略选择/共享发布等已存在变更。以函数名为定位锚点，下面行号仅对应本轮检索时工作树。现有 NWD 修复[构造器与源码哈希](evidence/execution-latency-round2-20261223/current-source.json)已独立核实。

### 2.2 已证实、可复现和未闭合项

| 项目 | 已取得证据 | 结论及边界 |
|---|---|---|
| 主仓 P1/P0 | 8 笔真实主仓、首条匹配订单回报和事务内 sent_at | P1 下/上界中位数 1475/1513；P0 595/651；仍明显偏慢，实际 placeOrder 时点缺失 |
| ALM 3025ms | PREPARED 11:30:23.079260→margin_decision 26.104226 | 定位到包含 WhatIf 的组合区间；无法从历史进一步唯一分摊 |
| ONDS 1296ms | execution 22:13:01.209122→book_started 02.504783；保存报价的订阅/回调双时钟 | 主行情已提前订阅，末次双边回调到 gate 仍约 514ms；不能再把这 514ms 算成等待这份报价 |
| 约 500ms 盘口段 | 五笔保存报价的 subscribed_mono、received_mono、received_at、gate_passed | 回调到通过仅 0.225–1.119ms；没有固定 500ms 本地观察睡眠的证据 |
| WhatIf 回调处理 | IbkrSession.openOrder 的 WhatIf 分支 | 仅追加一条结果、set Event、return，不调用 repo.event 或资金计算 |
| 回调队首阻塞 | 真实 App 回调方法断网注入前一条 order sink 150ms | 后面的 WhatIf 完成同样延后约 150ms；证明机制，不证明 ALM 当时发生 |
| 默认池排队 | 单 worker 默认池被隔离任务占用 150ms | 后续 to_thread 起跑延后约 150ms；不据此判定生产线程池已饱和 |
| 资金数学 | 真实 account_funds/validated_margin_change/funds_after，1000 次 | 中位 0.0069ms，最大约 0.036ms；小规模数学计算本身不能解释秒级，不包含历史账本、锁或 SHORT 整数配对 |
| 账本读取放大 | 生产只读，142 attempts/240 jobs/134 fills | book 五次 28–53ms；投影实验中位 25.85→19.23ms，所有结果字段相等；不是整单 A/B |
| 30 秒写等待 | NWD 发布事故回执、修复提交、幸存 control 日志和当前构造器 | 根因为约 162 秒启动建索引持写锁；已在另一轮发布移除启动 DDL |

## 3. WhatIf、相关事务与 ALM/ONDS

### 3.1 真实调用链

源码落点：`trade_execution/executor.py:_step` 约 1157–1295；`ibkr_session.py:what_if` 646、`_wait` 162、App.openOrder 869；`repository.py:reserve_attempt` 562、`event` 1040、`mark_submitting` 889。

```text
reserve_attempt: BEGIN → 预算/ID/PREPARED → COMMIT
    → asyncio.to_thread 排队 → what_if 构单/正式参数 placeOrder(whatIf=True)
    → threading.Event.wait
       同一个 IB 解码线程按顺序运行回调
       普通 order/fill/fees → _emit → repo.event → SQLite 持久化
       WhatIf openOrder → 追加结果 → event.set（自身不写库）
    → to_thread 返回 → asyncio 恢复 → 保证金计算/可选 SHORT 降额
    → margin_decision 独立写事务
    → 最终风控 → mark_submitting 独立写事务 COMMIT
    → asyncio.to_thread 排队 → submit 构单 → placeOrder(whatIf=False)
```

account_locks 在这一段保护账户，不是 SQLite 写锁；WhatIf 网络等待期间原程序没有持续持有 PREPARED 的 SQLite 事务。把账户锁与 SQLite 锁混为一谈，会产生错误并行方案。

### 3.2 ALM 的已知数值

| 边界 | 时点/耗时 | 不能混入的解释 |
|---|---|---|
| PREPARED 字段 | 12/21 11:30:23.079260 | 仍早于预留 COMMIT 完成 |
| margin_decision.created_at | 11:30:26.104226；相差 3024.966ms | 字段在 INSERT 时生成，前面的 BEGIN 等待已包含，但本条 COMMIT 尚未包含 |
| sent_at | 11:30:26.112759；再过 8.533ms | 仍不是实际发单 |
| 首条对应 order 回报 | 11:30:26.522478；再过 409.719ms | 同时含发送前工作及发送后的往返/回调，不能整体记为网络 |

ALM 在上述 PREPARED 前没有大量历史 order/fill/fees 回放；该窗口保存的 executor 日志只有后续 account_snapshot_ready，不能从它计算 WhatIf API RTT。ONDS 的 PREPARED→margin 为 1197.422ms，同样没有真实请求/响应全分段。旧 Gateway 明文导出仅覆盖更早窗口；本轮未取得这两笔的匹配 Gateway 请求/响应导出。**这两段暂列“请求及本地混合等待”，不列“已证实不可优化的 IBKR 成本”。**

补充逐条检查了 **PREPARED 至 margin_decision** 内全部持久 te_events：[两笔窗口](evidence/execution-latency-round2-20261223/supplement/whatif-window.json)均只有最后的 margin_decision，没有中间成功 INSERT 的 order/fill/fees。这进一步削弱了“这一段主要在处理大量历史回报”的解释；不能据此确认线程池排队或将余量全部归给 IBKR。事件 created_at 不是回调入口，未完成/失败写入、非持久账户回调、主循环恢复、PREPARED COMMIT 和 margin BEGIN 等待仍无独立时点。

目前证据允许的分摊如下，开发和复盘必须沿用此分类：

| 成本 | ALM/ONDS 的生产结论 | 后续动作 |
|---|---|---|
| 默认池派工 | 历史没有入队/起跑时间，未证明饱和；默认池也不是隔离实验的单 worker 配置 | W2 短窗测量，保留不新增池的决定 |
| WhatIf 请求到回调 | 无匹配 Gateway 发/收时点，不能计算纯外部 RTT | 报未归因混合段，不能预先扣除 |
| WhatIf 回调本体 | 源码只存结果/set Event；不做历史账本或 SQLite 写入 | 不重构该回调 |
| 前置原始回报持久化 | 两个组合窗口没有中间成功 INSERT 的原始回报；注入实验仅证明可能性 | 无新实盘证据前不改事件可靠性和串行顺序 |
| 预留 COMMIT / margin BEGIN / 调度恢复 | 历史边界缺失；当前容器日志不能代表旧容器无告警 | W1 消除已知独立事务，W2 分解剩余等待 |
| 简单风控数学 | 隔离小于 0.04ms，不是历史生产测量 | 不将其当秒级优化对象；SHORT 配对和财务账本另计 |

不扩大日志：现有快照已不能唯一补回的时点不反复扫描历史，也不通过增加常驻记录来“解释”旧样本。

### 3.3 修复 W1：合并预检结果落库与最终提交屏障

直接开发；不等新常驻诊断系统。

1. `ExecutionRepository` 抽取 `_mark_submitting_in(db, ...)`，保留原方法作为 wrapper。新增供 `_step` 使用的 `finish_preview_and_mark_submitting(...)`，在**同一短写事务**内写既有 margin_decision 并执行最终状态转移。复用 `_event_in`，不经另一次 `repo.event`。不改 te_events schema 或新增审计事件种类。
2. 正常 LONG/无需降额的 SHORT：一次结果事务替代原 margin event + SUBMITTING 两次提交。必须仍在 COMMIT 成功返回之后才调用 broker.submit；PREPARED 与 SUBMITTING 的两个不同持久安全屏障不合并。
3. 有 SHORT 降额：把 `apply_short_margin` 的 CAS、执行组/attempt 更新及 margin_decision 写入抽为事务内 helper，再调用同一最终检查；最终以**降额后的**数量做原有核验。原预检次数、阈值、按比例 margin_used 估算完全保持。因策略否决结束时，决策、NOT_SENT/组状态与任务结束同事务落定。
4. 预检后报价过期、账户风险/代次变化、退出请求或并发单出现时，决策仍需留痕；使用结构化结果区分 `SUBMIT`、`REQUOTE`、`RECONCILE`、`FINISH`。应提交的拒绝结果不能通过抛异常被整个事务回滚。真实存储异常则全事务回滚，不发单。
5. `submit_allowed` 的 profile 由当前事务已读取的 profile 传入，消除锁内另开 `repo.profile()` 读连接。当前有效成交/实际已花额度仍在最终事务重新读取，不能跨 WhatIf 沿用预留前的结果。
6. 原始券商回报继续走同步耐久 `repo.event`，不改成 fire-and-forget、不跳过原始事件、不另建事件队列。新的结果 helper 使用 `repo.transaction(timeout=原短等待)`，避免把原来主循环上 default=30s 的 `repo.event(margin_decision)` 延续下去。

预期：减少一次确定串行提交和一次争锁机会，消除主循环 margin 事件潜在 30 秒等待。当前 8 笔 margin→sent_at 只有 6–14ms，**不能据此承诺追回 ALM 三秒**。

### 3.4 W2：用现有 trace 收束尚未分解的等待，按证据决定池/回调改动

本项是开发/验收手段，不以建设监控系统替代业务修复。

- 隔离验证优先用现有 `w3_timing.BoundaryTrace.activate`、`span` 和临时 wrapper；真实自然单验证只在明确截止时间和样本数的短窗口开启。复用现有 `diagnostic_call/publish_trace` 输出，失败不能改变订单结果。正常运行不开 trace，不查询诊断开关数据库、不逐 tick 写事件。
- 每条 trace 沿已有 intent/job/attempt/order_ref 关联，区分 WhatIf ID 与真单 ID。只加实际缺失边界：预留 COMMIT 返回、to_thread 入队/worker 起跑、WhatIf placeOrder 入口/返回、WhatIf openOrder 回调入口/event.set、协程恢复、资金计算结束、最终结果 COMMIT 返回、submit worker 起跑、真单 placeOrder 入口/返回。
- to_thread 传递 ContextVar；券商回调线程不自动继承。窗口内将 trace 引用挂在**已有** requests[what_if_id] 临时对象，finally 随 request 清理。复用 preview_ids 关联窗口内 `_emit` 的同步持久化区间，不新增持久映射或常驻采样线程。
- `placeOrder→openOrder 入口` 只能叫“请求到本地回调”，仍含 Gateway/上游/客户端解码排队。若能通过官方日志导出匹配 Gateway request/response，则再拆；否则同时报告与前置 `_emit` 持久化区间的重叠及未归因余量，不能把余量自动标为不可避免外部成本。
- **不要现在新增线程池。** 现有隔离注入证明了排队机制，没有证明生产饱和。先实施本方案减少 SQL/资格/等待占用；仅当新相同场景的 worker 起跑等待 P95 仍 >10ms，才评审发送线程的定向隔离。不能用单 worker 池包住 connect/contract/WhatIf/sync 全部操作，否则会串行化原本独立资格请求，反而拉长首单。
- 回调持久化若证实占主要成本，先定位具体 BEGIN/hold/COMMIT，复用热连接和去除真实阻塞者。单纯缩短原始回报超时可能丢失券商事件；不得吞异常或让 WhatIf 越过未持久化订单事件。

## 4. 交付与执行准备：从业务编排去除冗余

### 4.1 现有机制与 ONDS 现场

源码：`w3_execution.py:_commit_trade` 766 在外层 `_write_result` 成功后 notify delivery；`execution_wake.py:Wake/notify` 已有 Unix DGRAM；`trade_output.py:deliver` 442；`journal.py:claim_delivery/prepare_delivery/complete_delivery` 561/580/591；`intake.py:submit` 在 admit 提交后 notify executor；`worker.py:run_worker` 先派工再做维护。

不存在“仍固定 sleep(1) 后才交付”的源码缺口。历史 95–260ms 是 release 字段到 admit 内 created_at 的组合区间，不能因部分数值接近 200 就断言旧轮询生效。现有 Wake 只作提示，SQLite 任务与定时补扫仍负责恢复，不需要新消息总线。

ONDS 的 1295.661ms 进一步可约束为：

| 时点 | 证据含义 |
|---|---|
| 12/17 22:13:01.209122 | execution.created_at，在 admit 内 |
| 22:13:01.375731（推导值） | 最终保存那条行情订阅的建立时点；由同订阅 received_at − (received_mono − subscribed_mono) 换算 |
| 约 22:13:01.996 | 最终保存双边报价已回调；不是一次重新“取价” |
| 22:13:02.503540 | position_baseline_adjusted 事件时间点 |
| 22:13:02.504783 | 盘口开始 |
| 22:13:02.509932 | 盘口通过 |

因此主行情订阅已经与准备重叠，不能把 1296ms 全部当行情冷请求；报价就绪后到 gate 仍约 509ms。缺少 writer contract、account snapshot、cycle、step 的当时 span，无法唯一判断这 509ms 是资格网络等待、事件循环排队还是账本计算。没有首单历史回放支持“三轮全同步”解释。源码中全体 gather 汇合和其后的串行检查是明确落点，但不是对历史每毫秒的证明。

### 4.2 修复 D1：同库本地交付一次原子接收

目前稳定本地路径有四个提交：claim、UNKNOWN prepare、admit、receipt/intent/task complete。隔离夹具已排除进程启动初始化，复现四次；冷构造 ExecutionIntake 产生的 schema 写入不算每笔交付成本。

实现范围限制为 **ExecutionIntake + 相同 Runtime 数据库 + 仅 SQL 接收**。外部 adapter 和 LocalTradeSink 保持原接口与 UNKNOWN 协议。

1. 抽取 `ExecutionRepository._admit_in(db, intent, prepared)`，将现有准入 SQL 原样纳入调用者事务；`admit` 继续作为独立 wrapper。profile 校验、不可变对象构造/编码等可准备在锁外，最终禁日、active switch、同 ticker、资金限额/策略 pin 与身份冲突仍在同一写事务裁决。
2. 将 claim/fence/complete 的现有 SQL 抽成事务内 helper，在 `TradeOutputService.deliver` 对支持本地接收的 intake 使用一个**明确的内部能力入口**。核实双方 journal.path 解析后相同；不要给所有 adapter 猜测这一能力。
3. 单笔事务内重新读取当前 intent/task，核验 READY/UNKNOWN、到期、due、有效租约和 active switch，按原 token/owner 规则领取；对已有 execution 做完整身份核对后恢复 receipt，对新 execution 用 `_admit_in` 接收；同事务写 receipt、intent 最终态和 task 终态、关闭原 gap。
4. 这个分支没有外部副作用，故不需要在接收前另提交 UNKNOWN：崩溃只会得到“整笔回滚仍可恢复”或“execution+receipt+任务终态全有”。**这不推广到真正外部 adapter**；对旧 UNKNOWN、RUNNING 及失联 owner 仍使用原租约/fence，不能越权抢占未过期任务。
5. COMMIT 完成后立即 notify executor。现有 worker 批量上限、重试、补扫、ACTIVE/EXIT 排序保留。事务禁止 await、网络、SDK、全历史账本计算。先保持原扫描与逐笔处理，不新增队列、索引或表。
6. 将这一个 SQL 单元用现有 `settled(asyncio.to_thread(...))` 交给默认池，单元内沿用 `short_write()` 的短等待；不为低频 delivery 再建专用线程池、writer 或内存队列。这样不在 delivery 事件循环中同步等默认 30 秒锁，取消时也要等物理 SQL 工作收束后才释放所有权。不要包住整个 deliver 或任何外部 adapter 调用。通知只发生在成功 COMMIT 后；busy 后由现有外层恢复，重试 SQL 单元不能发通知/订单等外部副作用。

#### D1 补充：合并后占锁成本与全局约束

本轮未开发 `_admit_in` 等新入口，故不能声称已经测到未来实现的生产占锁成本。已用**当前已部署源码的原有四个方法**，在断网临时库中共享一个外层事务，测量等价 SQL 包络：单 CPU、SQLite FULL、另一个独立连接每约 2ms 做一条短写，普通载荷/增加32KiB字符串各12组。没有调用真实 intake 发通知或券商，没有修改业务源码。[脚本](evidence/execution-latency-round2-20261223/supplement/probe.py)、[原始结果](evidence/execution-latency-round2-20261223/supplement/probe-results.json)、[汇总](evidence/execution-latency-round2-20261223/supplement/probe-summary.json)。

| 载荷/路径 | 交付总耗时中位/最大 | 单事务 BEGIN 成功→退出中位/最大 | 竞争写者总耗时中位/最大 |
|---|---:|---:|---:|
| 普通，原4提交 | 27.29 / 34.97 | 3.00 / 12.73 | 2.62 / 35.17 |
| 普通，1事务包络 | 6.01 / 9.84 | 4.71 / 8.37 | 4.59 / 13.43 |
| +32KiB，原4提交 | 27.61 / 113.68 | 3.37 / 96.37 | 2.62 / 131.05 |
| +32KiB，1事务包络 | 9.56 / 45.77 | 7.30 / 9.19 | 3.72 / 20.69 |

BEGIN成功→退出含 COMMIT 与少量收尾，是连续占锁的上界近似，不是只测 SQL 体；四提交行统计每一个短事务，而非四段相加。样本小且每组竞争写者次数不同，保留最大值，不用其 P95 作上线承诺。原路径的96ms事务体异常也未剔除；可能含调度等因素，未唯一归因。

**实际取舍：** 提交总耗时和竞争写尾部在此实验下降，但竞争写者中位数上升，单次连续占锁也变长。不能宣布“全局无回退”。最终 D1 必须：

- **一条意图一个事务**，绝不把原 limit=20 批次包进一个大事务；每次 COMMIT 后让出执行机会，保留 worker 的批量/补扫上限。
- 锁外准备不可变 profile/plan、必要内容解引用和编码；锁内只按当前行做身份/状态/租约/策略裁决及写入。若 NativeContent 或策略 pin 准备需要文件/外部 I/O，先完成它，不能在合并事务里等待。不可变 pin 的准备结果不代替最终状态核验。
- 不在锁内运行 readiness 外调、全账户账本、SDK、通知或临时统计。不要为了合并另增加每笔生产测量写入。
- 最终实现以相同库副本和混合负载复测：普通规模连续占锁 P95 预算≤10ms，并同时核对 ENTRY、EXIT、原始券商事件、W3 release 及 control 写的排队/P95/最大值。若总交付变快但关键竞争写明显变慢，先缩短锁内准备或局部事务范围，不能只凭“4→1”接受，也不加交易写优先队列掩盖影响。
- 当前32KiB包络总耗时最大45.77ms，**本轮没有完成原 release COMMIT→admit COMMIT P95≤20ms 的验收**；该预算保留给最终实现，不能将本次包络当验收通过。

预算：热态本地 release COMMIT→admit COMMIT P95 ≤20ms；目标由四次提交变一次，不能以删除 receipt/fence 换速度。真实 release 字段→发单仍计入释放事务剩余部分，不重命名起点。

### 4.3 修复 D2：按真正依赖汇合，复用现有资格结果

源码：`Executor._step` 684 起，`account_snapshot / qualify_writer / _prepare_streams` 的 gather 约 800；`cycle_for_entry`、两次 position_check、主/对冲 venue 检查、`market_rules` 与 `hedge_plan`。

1. 当前三个分支的全体 gather 返回后才继续，`qualify_writer` 结果被丢弃，随后再次通过 to_thread 读取同一主/对冲 contract；后续规则、对冲参考也串行准备。改为**返回并传递本次准备结果**，复用已取得的 contract；不要为复用再加持久缓存或第二份资格证明。
2. 主仓 reader 订阅、writer 主仓资格、account snapshot 与独立 hedge reader/writer 准备尽早同时开始；主仓必要资格和账户准备满足后即可继续现有的 cycle/ownership/盘口处理，不强等尚未被当前步骤使用的 hedge reader 结果。主仓真正预留以前仍须确认全部对冲可交易性、conId 一致、参考价格与规则；任何必需项失败按原错误语义结束/重试，不发裸仓。
3. 将已确定合约的主/对冲 marketRule 准备与已有报价等待重叠；按原 ruleId 在途查询合流，不制造重复网络请求。主/对冲资格可并行，**完整账户同步不能并发两轮**。
4. 准备结果只用于同一 job、venue、UTC 合约日期和连接代次；沿用现有场所/时段/代次终检，跨时段或断线时废弃本次结果，回到既有路径。所有临时任务和 quote owner 在成功/超时/取消/异常上均须收束，复用 `preparing` 的 finally 清理，不遗留后台任务。
5. 不提前预留、不提前分配正式订单身份、不把首单核仓移到预留后。cycle 的权威资金计算不为了并行而跨 await 缓存；最后账户锁与 `_position_check` 保留。D3 的投影优化先减轻它的成本。
6. gate_started 仍在实际进入既有准入观察时确定，首次落定后不重置。仅因去除不必要前置屏障而自然提前进入不等于人为移动时钟；不得单改 gate 标记时间来声称 P1 变快。

验收用相同冷主仓/冷对冲/热报价输入注入独立延时，比较原串行依赖图与新汇合点。只认可 **真实发单提前**；仅 captured_at 后移收益记零。不要把应在预留前完成的合约准备挪到预检以后。

### 4.4 修复 D3：账本字段投影，不新增财务缓存

`CapitalLedger.book` 194 起每次将本账户所有 attempts/jobs 的完整 payload 解码，其中大量报价、合约字段完全不参与账本计算。本轮当前账户 142 attempts 对应 payload 420,323 字节，240 jobs 167,057 字节；这是重复 CPU/读取成本，不是数秒锁等待的证据。

直接修改：

- attempts 用现有结构列 `id, job_id` 建映射，不解码完整 attempt payload。
- jobs 只读 `id, leg, execution_id` 与 payload 中可选 `leg_id`；复用原“键不存在才 fallback execution_id”的语义，显式 null 不能被 coalesce 静默改写。
- 其余 FIFO 成交排序、更正 family、实际费用/模型费用、manual_finance.closes、allocation inception、before 截止、CASH/MARGIN 与返回字段保持。
- 同一数据库事务中可传已有 fills/profile/局部关联集合，不能跨 WhatIf 或跨独立事务保存一个长期 book 缓存，也不增加财务水位表。

本轮生产只读 A/B 五组结果全部相等，baseline 中位 25.85ms、投影 19.23ms。两次实验负载不同，不能与之前 10–22ms 的旧实验作回退比较，也不能把该差值从每笔生产单机械扣除。开发后在相同数据副本与高历史量 fixture 上验证净收益。

## 5. 行情：半秒主要在哪，如何避免新增等待

### 5.1 已能区分的历史边界

[逐订阅计算](evidence/execution-latency-round2-20261223/historical-quote-path.json)使用同一订阅的单调时钟差，换算墙钟时保留“推导”标记；最终保存的 sides 不一定是第一条有效回调。

| 标的 | 流建立/恢复标记→实际采用侧回调 | 保存的双边回调→gate 通过 |
|---|---:|---:|
| ALM | 756.496 | 0.743 |
| NTRA | 824.934 | 1.119 |
| INTC | 663.221 | 0.640 |
| TEM | 580.698 | 0.225 |
| BE | 730.442 | 0.369 |

这五笔 gate 内 460–645ms 等待，主要在 DoxAgent 收到这份有效盘口以前。现有 `ReadOnlyQuotes.watch_quote` 只在缺侧/过期且达到原 request_timeout 后主动 refresh；不是固定睡 500ms。`_entry_book_gate` 单次最多 wait_quote 200ms，回调条件变量可立即唤醒；若仍缺价，任务延后重新检查。隔离有效盘口 50ms 后注入，wait_quote 共 50.40ms、回调后返回约 0.23ms，验证没有强制等满 200/500ms。

当前证据不能再把 subscribed→callback 统称为纯网络：它含 reqMktData、Gateway 初始快照、上游节奏、socket 解码与调度。但已经可以排除“每笔固定本地 500ms 定时器”作为这五笔的主要解释。

ASTS/CGEM 使用较早常驻订阅的近时 tick；其 gate 本身只约 3/2ms。ONDS 报价先于 gate 约 514ms 到达，正是 D2 应重点覆盖的准备汇合样本。

### 5.2 修复 Q1：热盘口一次短写；冷盘口沿用事件等待

1. 已由 prepare/resident owner 持有同合约订阅、内存双边新鲜且通过 `entry_book_ready` 时，直接复用这份内存结果，在一次原子 job 更新里写开始/通过。临时 owner 由现有 preparing 保留到最终采样，不为通过 gate 再建/拆一次相同订阅，也不在热路径再派一个只读快照的线程池任务。
2. 缺侧/过期/宽价差/异常/无 owner 时继续现有流程：先持久开始时间，随后真实观察，保留 30 秒绝对起点和风险诊断。冷价不可因“尝试优化”取消健康 resident 订阅；refresh 继续按既有限流和同合约所有者共享，不增后台刷新频率或批量 snapshot。
3. 通过门槛保持双边正价格、正深度、非交叉、Type 1、报价新鲜度和原价差条件。RTH 不新增双边门槛；retry/EXIT/manual midpoint 保持各自既有规则。最终锁内仍重新采样并在 mark_submitting 内终检。
4. `data_session.wait_quote` 的条件在 quote_lock 下检查和注册，保留避免丢唤醒的顺序；tickSize 才把 pending 侧标为完整，不能简单改为任意 tickPrice 就通过。无需另设高频扫描或每个 tick 唤醒全局 job 队列。

实际收益限于一次热路径提交/派工及 D2 的等待重叠。不能承诺仅改 gate 即消除必要新请求/刷新所需的 0.6–0.8 秒回调窗口，更不能把订阅建立时间改成最新时间“刷新”价格。

### 5.3 补充：常驻订阅为什么仍出现冷行情窗口

不能将“意图附近出现新请求”直接解释成“未部署常驻”。需要区分 **名单资格→resident owner→实际 reqId→双边有效快照** 四层。

**覆盖与路由已核对：** 当前 executor 未显式设置 `DOXAGENT_RESIDENT_QUOTES`，源码默认 all；12/16 的独立39合约验收已包含这五只。交易前最后一条[控制事件](evidence/execution-latency-round2-20261223/supplement/historical-coverage.json)显示 ALM/NTRA/INTC/TEM/BE 均为 RUNNING、LIVE_TRADING、new_intent_allowed=true，生效时间均明显早于交易。没有白名单漏配或临近刚启用的证据，但这些记录不能证明事发内存中每个 resident owner 都存在。历史配置/内存缺失，不拿当前 all 外推所有过去时刻。

| 标的 | 最终主仓数据代次/reqId | 最终源/执行 venue | 同代后续证据 |
|---|---|---|---|
| ALM | 221 / 10352 | SMART / SMART | 同代 NTRA/ASTS 对冲持续使用10319，时间标记早于 ALM 数小时 |
| NTRA | 221 / 10353 | SMART / SMART | 自身对冲10319，标记05:14，而主仓12:31 |
| INTC | 225 / 10550 | SMART / SMART | 自身对冲10511，标记05:15，而主仓06:39 |
| TEM | 225 / 10551 | SMART / SMART | 自身对冲10512，标记07:57，而主仓11:45 |
| BE | 228 / 10607 | SMART / SMART | 自身对冲10594，标记15:45，而主仓21:39 |

[主/对冲交叉证据](evidence/execution-latency-round2-20261223/supplement/subscription-cross-leg.json)说明同一个 reader 代次中，其他流可以复用数小时前的请求，而股票在意图附近产生冷窗口。不能解释为每笔刚重建整个行情连接，或全局未启用复用。五笔最终均为 SMART，也不在 EARLY→SMART 边界附近，未发现以场所切换解释这五笔的证据。跨 venue 的流本来就不能直接互换。

**必须修正“订阅时刻”的精度表述：** `subscribed_mono` 也会在1102恢复时重置，单独由它换算出的墙钟不总是真正 reqMktData 时间。上表采用同代其他流的较早标记作交叉约束，降低“仅1102重置标记”的解释；仍不是 Gateway 请求日志。原5.1表的580–825ms更准确地称为**最后保存流的建立/刷新标记→有效侧回调窗口**，不能仅凭它证明之前不存在订阅。

源码与断网实验得到以下分类：

| 原因 | 排查结果 | 本轮措施 |
|---|---|---|
| 名单覆盖不足 | 五笔控制资格具备；没有逐只owner历史，不能绝对排除 | 不扩大名单或订阅数量；保留缺口说明 |
| 常驻流过期/缺侧 | warm只保持订阅，不周期刷新旧tick；watch_quote在缺侧/过期且已等原request_timeout时按需cancel/re-subscribe | **符合现行五秒风控的正常刷新路径**，最符合现有源码/样本组合，但缺刷新前快照，不能判定五笔逐一原因 |
| 常驻复用整体失效 | 同代ETF、ASTS、CGEM旧流仍复用；隔离有效resident添加交易owner新增请求为0 | 不建第二行情缓存或连接 |
| 刷新丢失owner | 隔离陈旧resident刷新1次后 resident+prepare owner均保留 | 未复现该缺陷，不重写所有权模型 |
| 旧刷新决定取消新有效tick | 隔离已复现：判断过期后注入有效双边，仍cancel1次、新请求1次、结果QUOTE_MISSING | 增加下面Q2，属于可避免冷路径；**不认定五笔都由此造成** |
| 断线后覆盖暂缺 | 1101后resident-only在既有轮转中逐只恢复；隔离2只流恢复后0只快照，一个tick后1只 | 是有界覆盖窗口，未证明与五笔重合；不全量突发重订阅或提频 |
| venue切换 | 五笔最终源与执行均SMART；没有匹配切换证据 | 保留按venue隔离和原按需备用场所 |

39订阅的既有独立验收中也出现名单覆盖完整、有效快照命中不足并存；稀疏股票长时间无更新时，常驻无法制造符合五秒标准的双边报价。**不能为消除冷窗口而跳过必要刷新、延长价龄或批量频繁重订阅。**

### 5.4 修复 Q2：只在刷新执行点消除过时决定

直接开发，落点 `market_data.ReadOnlyQuotes.watch_quote` 与 `data_session.ReadOnlyDataSession.subscribe_quote` 的 refresh 分支，保持普通 subscribe 接口行为。

1. 当前 watch_quote先读快照/判断缺侧或过期，随后另一次调用 `subscribe_quote(refresh=True)`；两者之间允许新tick或另一个owner的刷新完成。现代码只检查refresh_after，不重新判断快照是否已恢复，因此可能取消新鲜resident流。
2. 为这一条刷新入口复用/抽取现有受锁订阅小段：**connect_lock→callback_lock→quote_lock** 顺序不变，在真正cancel以前重读当前同合约报价，使用本次原有 side/both/max_age 条件与原刷新等待/冷却条件。若已有效，直接保留reqId/owners并返回；若 generation/request_id已变化，沿用当前流，不用旧诊断再取消它。
3. 仅确认仍为同一份缺侧/过期流，且原request_timeout与refresh_after均允许时，才执行原一次刷新。新tick尚pending、仅单边、非Type1或仍超龄时不冒充有效；错误拒绝的原有重试/持久错误冷却路径不放宽。
4. 原子复核与cancel处于同一callback/quote保护范围，避免“复核之后又被tick插入”使检查失效；复用现有RLock，禁止持quote_lock后反向获取connect_lock。不把reader.contract网络调用放进quote_lock。
5. 只在已有刷新分支做这一次必要复核，不增加每笔SQL、全局检查、后台刷新、连接/订阅额度或tick日志。准备owner在finally释放时继续保留resident，最后定价/提交的原有终检不变。

验收：新鲜resident复用 **0新增reqMktData/0cancel**；复现的刷新竞态修复后也必须0/0，并直接消费已到达的有效快照；真实陈旧流仍允许1次刷新且owners保留；两owner竞争只刷新一次；断线换代、1101/1102、场所切换和pending侧不误通过。端到端改善只计真实减少的等待，不能声称Q2普遍追回580–825ms。

覆盖轮转保持原每次一只、原名单/频率。若后续证据显示健康reader因 `connections` 的其他分支报错而反复退避，再限定修正该分支的退避传播；本轮不凭可能性拆出新维护lane。S1中的元数据busy处理应避免中断其后的实际连接/账户维护，减少这类耦合。

## 6. SQLite 30 秒阻塞：根因已找到且已修复

### 6.1 持锁者和上下游闭合

原始[事故回执](evidence/nwd-production-test-launch-20261223/startup-incident.json)保存：`repository.__init__:21 write=True elapsed_ms=162036 wait_ms=8 hold_ms=162016 commit_ms=11`，结束 UTC 12/22 17:56:07.400。反推事务开始约 17:53:25.364。

`git show 594f8928 -- src/doxagent/nwd/repository.py` 证实旧 `NwdRepository.__init__` 在 Runtime 写事务内执行三条 `CREATE INDEX IF NOT EXISTS ... ON runtime_values ... WHERE namespace='nwd_cases'`。即使是 partial index，首次建索引也要遍历共享表；当时主文件约 40.1GB。不是因为三张 NWD 表数据多，也不是 executor.health 持锁 30 秒。

同一覆盖区间，幸存 control 日志连续 `wait≈2s, hold=0`；transport 的 process compact/owner retry 也拿不到写锁；上一轮 executor.health `wait=30078, hold=0`。时间、调用栈、持锁回执和修复源码相互吻合。后续其他维护在 18 点后的短锁冲突不自动归给已于 17:56 结束的这个事务。

另一轮发布已以 `594f892834b985e518c955370f2064c3e18b8266` 去掉启动 DDL，改用 `(namespace,key)` 既有主键限定查询；当前实际 scheduler 的 NwdRepository 构造器已核实只有赋值/注释。已建三个索引保留，不在线 DROP，不重复建。本轮不再实施这项修复。

### 6.2 修复 S1：只补暴露出来的等待语义

- `worker.scheduler_health` 写健康/心跳使用短可放弃事务（50ms等待预算，不是任意磁盘停顿下的硬上界），busy 时保留旧值，由既有下一轮重试；不要另加循环或伪造新 heartbeat。`maintain_connections` 的checked_at/status持久展示与真实broker/recovery裁决分开，见下表。
- W1 将移除主循环 margin_decision 的 default 30s 独立写，D1 将本地 delivery SQL 作为短等待单元执行；不全局改 RuntimeJournal.busy_timeout_seconds。
- raw order/fill/fees 的可靠性与先持久后消费保留。对它们只缩 timeout 而继续读下一回调，会丢失事件，本轮不做。
- `NwdRepository` 启动零写、零 CREATE/DROP 的回归保留；发布准备阶段要检查任何新增共享库 CREATE INDEX 是否会触及大历史表。复用现有发布/测试步骤，不新增常驻 schema 审计或统一存储调度器。

S1 不能消除真实长事务；真正根因由既有 NWD 修复解除。短等待只是防止维护线程长时间占槽，验收必须同时检查持锁者，不以告警变少冒充问题消失。

#### S1 补充：心跳不是可随意丢弃的无消费者数据

已检索源码消费者并核对[实际角色哈希](evidence/execution-latency-round2-20261223/supplement/owning-source-hashes.json)，依赖如下：

| 写入/状态 | 消费者与影响 | 调整边界 |
|---|---|---|
| `v2_workers.executor/delivery/control.heartbeat_at` | `api_v2.overview` 的 Capabilities：三者均须小于30秒，才声明execution_ready；过期会将PAPER/LIVE能力标为MODE_UNAVAILABLE | **保留30秒标准**；不得把跳过写入当“仍健康”，不得延长TTL或用进程存活补新时间 |
| `execution_scheduler.health` | 记录超期EXIT/旧ENTRY；scheduler_health先生成并输出stalled告警，再与executor心跳同事务保存 | 保留同事务、同次checked_at；存储失败也不能撤回已发现的业务告警 |
| `execution_connections.*` | 当前代码由maintain_connections读取旧status/checked_at，决定状态变化或30秒更新；未发现被交易许可/恢复逻辑读取 | 可短等；busy时保留旧展示值，不更新内存“已写时间”，下一既有tick重算；**不能中止后续实际账户/规则维护** |
| `execution_recovery`、broker健康/代次、resident账户完整性 | Executor/AccountRecovery驱动冷却、核仓、允许提交及恢复 | 不属于可丢心跳；原状态变更、风控、持久恢复语义保留 |
| 容器健康/重启 | 当前executor无Docker Healthcheck，restart=unless-stopped，见[实际配置](evidence/execution-latency-round2-20261223/supplement/executor-config.json) | 未见心跳过期直接自动重启executor的配置；不得将API能力不可用等同于容器退出 |

实现应在**具体非关键写入处**捕获SQLite BUSY/LOCKED并返回，保留旧持久时刻；不要把该busy抛给 `_periodic`，否则原2/5/10/30/60秒退避会将一次短写失败放大成多轮心跳缺失或行情warm变慢。其他错误、连接失败和恢复失败仍沿原路径传播。executor心跳保持原10秒间隔，connection元数据保持原触发条件；不另开补写任务。

具体落点：`scheduler_health` 仅为原 `journal.transaction(operation='executor.health')` 增加50ms等待预算，原两行executemany保持同事务；`maintain_connections` 将那一处 `journal.set('execution_connections',...)` 改为相同字段的单次短事务 upsert，不能在外层 catch 以后继续沿用内部30秒重试的 `journal.set`。仅捕获 `storage_busy/is_sqlite_contention` 认可的BUSY/LOCKED；其余异常照旧传播。broker.connect / recovery.fail / refresh_account不包进这个try/except，元数据写失败后继续原函数后续必要维护。复用原日志，不另加“每次心跳跳过”的持久记录。

连续争锁使心跳超过30秒时，API能力暂不可用是诚实的降级，应保留；执行器仍按原任务/风控处理已有订单和EXIT，不因为展示心跳过期强制中止或重发订单。短写机制不能在真实数据库故障时同时保证券据新鲜与健康常绿。

新增验收不新增生产状态：一次/两次busy后恢复、持续超过30秒busy、非busy异常，分别验证持久heartbeat未伪造推进、API能力按原阈值变为不可用/恢复、原告警保留、AccountRecovery与已有EXIT不被心跳skip驱动，且 `_periodic` 不因已处理的元数据busy进入指数退避。delivery心跳本轮不顺手改；D1的SQL取消收束必须保证delivery事件循环仍能按原周期运行。

## 7. 开发顺序、依赖和提交边界（给 Sol）

只按下列范围开发，不顺手迁移所有 journal 调用、不统一所有角色镜像、不调整模型、退出策略、资金限额或交易时段。

| 提交 | 修改落点 | 前置依赖 | 交付内容 |
|---|---|---|---|
| A | `capital.py:book` + 定向测试 | 先记录工作树/实际 executor 差异 | D3 投影；确定低风险读放大收益，无 schema 变更 |
| B | `repository.py:admit/_admit_in`、`intake.py`、`trade_output.py:deliver`、`journal.py` 的 DELIVERY helpers | A 可独立；明确同库 adapter 能力 | D1 单事务本地交付；通用外部协议原样保留 |
| C | `executor.py:_prepare_streams/_step/_entry_book_gate`、`market_data.py:watch_quote`、`data_session.py`受锁refresh小段 | B 的持久接收边界稳定；Q2可独立验证 | D2/Q1/Q2 依赖重排、结果复用、刷新竞态修复，保留所有错误收束 |
| D | `repository.py:mark_submitting/apply_short_margin`、`executor.py` 预检尾段、`independent_budget.py:submit_allowed` | C 最终采样边界固定 | W1 单结果事务，覆盖拒绝/降额/过期分支 |
| E | `worker.py` 非关键维护写、短时 trace 的少量边界 | D 运行语义固定 | S1、W2；不加新池/新服务；用实际分段决定后续条件项 |

每步追加 changelog。保留原有动态退出选择等本地和生产差异，不用本轮历史镜像覆盖最新业务代码。A–E 是后续开发步骤，本轮仅生成方案和验证脚本。

## 8. 验收：端到端作为主判据

### 8.1 固定口径

- 同时记录决定形成字段、released_at、释放 COMMIT 返回、admit COMMIT 返回、step 起跑、最终采用双边回调、最后采样、WhatIf 请求/回调、真实正式 placeOrder、可用时的 Gateway 收到/发送。每笔原始全程不扣外部时间；另报可归因内部段与外部/未分解段。
- 真实发单必须由 whatIf=False、attempt 正式 order_id/order_ref 确认；sent_at、PREPARED、首条 WhatIf placeOrder 均不能替代。若 Gateway/正式调用仍无时点，继续报界限，不宣布完整自然验收。
- 并行工作画同一订单时序，重叠区间取并集。将最后采样挪后只能改善价龄，不自动改善 P1；必须比较释放→真单。

### 8.2 性能矩阵与预算

使用同一 Linux 隔离环境、单 CPU、SQLite FULL、相同输入和历史量、真实 Unix DGRAM 跨进程；网络/order 禁用。每类热态至少 100 笔，冷路径和各故障另列，保留失败和最大值。模拟只用于本地性能和正确性，真实外部成本留待自然单，不触发 LIVE WhatIf/测试交易。

| 场景 | 验收标准 |
|---|---|
| 热账户、热合约/规则、有效报价、模拟外部零延时 | P1 released_at→正式 submit P50≤50ms、P95≤100ms；同环境原基线对照，不能只报局部分段 |
| 真实跨进程本地交付 | 正常同库路径 1 个业务 COMMIT；release COMMIT→admit COMMIT P95≤20ms；通知丢失补扫正确，无新增空闲扫描 |
| 预检尾段 | 正常单 margin_decision+SUBMITTING 1 个提交；WhatIf 回调→正式 placeOrder 内部 P95≤20ms；风险/权限失败不下单 |
| 可控慢行情 500ms、WhatIf 300ms | 同一依赖图的整单 P95≤外部强制串行关键路径+100ms；不以“扣掉 800ms”代替同时报告约 800ms 以上真实全程 |
| ONDS 等价：main 报价先到，独立 hedge qualification 慢 | 新旧同输入比较，主仓观察不被无关全体汇合挡住；真正发单提前，预留前 hedge 条件完整，不承诺追回历史全部1296ms |
| 热盘口 | 无固定 200/500ms 观察等待；回调→可执行检查无 SQL/默认池附加周期；开始/通过可合并时仅一次写 |
| resident复用/刷新 | 有效resident与已恢复新tick均0额外订阅/取消；确实过期才原限流刷新一次；不扩大名单/频率；丢流后保持原逐只恢复 |
| 合并事务与竞争写 | 一意图一提交，连续占锁P95预算≤10ms；与同库副本、相同混合负载的旧版比较关键写排队/P95/最大值，不能以交付更快覆盖EXIT/回报/W3回退 |
| 心跳/健康 | 保留30秒API阈值和10秒executor节奏；busy跳过不伪造新心跳、不触发元数据指数退避、不改变AccountRecovery或已有订单处理 |
| 账本投影 | 返回所有字段精确相等；相同数据与并发负载下中位/P95不回退；不只验证 equity 一个字段 |
| 长写锁注入 | 非关键 health 写≤50ms预算附近返回；结果/订单状态不假完成；移除锁后原恢复路径追平；NWD 构造器0写/0DDL |
| 混合负载 | 同时跑普通 W3/Fast Lane 交付、实时事件、EXIT、配置维护；比同负载旧版吞吐、P95、最大延时、错误/重试，不能以执行器提速换 EXIT/模型派发回退 |

自然交易验收覆盖热首单、按需刷新、连续双 ticker、主/对冲与退出。小样本逐笔列明；只有真实 E2E 降低才接受“生产提速”。若新自然样本外部等待本身超过预算，保留失败结论和分段证据，不能放宽标准或把该样本移出总体分布。

### 8.3 必测正确性与现有测试落点

- `test_trade_delivery_failure`、`test_w3_atomic_admission`、`test_fast_lane_live`、`test_trade_latency`：local 原子事务每个 SQL 边界失败/重启；旧 READY、UNKNOWN、有效/失效租约；旧 owner 迟到；已存在 execution 的身份冲突；COMMIT 后通知失败；通用 adapter 丢回执仍 reconcile，不重复 admit。
- `test_execution_critical_path`、`test_trade_sync_protocol`、`test_trade_account_recovery`：空闲首单 stream 复用、真实变动失效、风险/代次改变、两 ticker 账户锁顺序；不能把强制提交后对账误合并到首单快路。
- `test_trade_groups_capital`、`test_independent_budget`、`test_short_margin`、`test_trade_execution_shared_equity`：财务字段投影在历史旧 job/缺 leg_id/显式 null、费用迟到/更正、manual financial、before、CASH、SHORT 降额和部分成交下精确等价。
- `test_trade_quote_recovery`、`test_order_retry_policy`：冷缺侧、仅 price/pending、size 到达、宽价差、过期、断线旧代 tick、refresh 合流、多 owner 释放、30 秒起点不重置、跨时段、取消；热门槛快路不跳过 reader/writer conId 一致性。
- `test_trade_execution_recovery`、`test_trade_entry_abandonment`、`test_trade_worker_robustness`：PREPARED 崩溃可重算、SUBMITTING 后失联不得重发、退出/撤单未确认、未知订单、CLI 原调用签名、单 writer、真实 Unix socket 三进程。
- 对 W1 合并事务逐项覆盖：预检批准但报价失效、预算竞争、退出请求、降额 CAS失败、SQLite rollback、COMMIT 返回前失败、COMMIT 成功但submit未知；断言持久决策/attempt/job与真实发单次数一致。

通过定向与混合负载检查后停止扩大测试；已有模型断言失败/平台跳过单列，不通过改模型或删断言制造绿色结果。

## 9. 本轮已完成的验证与附件

- [断网隔离脚本](evidence/execution-latency-round2-20261223/isolate.py)及[最终结果](evidence/execution-latency-round2-20261223/isolation.json)：网络禁用、单 CPU、768MiB、临时容器，历史角色源码组合；8 个零网络样本 release 函数返回→模拟submit 49.0–79.3ms，中位61.8ms。它不是跨进程/生产自然单基线，不能反推线上内部净耗时。1000次风控数学、队首阻塞、默认池排队与报价条件变量实验同时留档。
- [生产只读 book 成本](evidence/execution-latency-round2-20261223/read-only-ledger-cost.json)、[SELECT-only投影脚本](evidence/execution-latency-round2-20261223/readonly_projection_probe.py)、[等价 A/B](evidence/execution-latency-round2-20261223/projection-readonly-ab.json)：mode=ro/query_only，没有执行生产 DDL/DML。
- [尚存角色写锁日志](evidence/execution-latency-round2-20261223/lock-window.json)、[此前 executor 原始超时](evidence/execution-latency-review-20261223/lock-observation.log)、[持锁事故回执](evidence/nwd-production-test-launch-20261223/startup-incident.json)及提交 `594f8928`，共同闭合此次启动索引事故。
- 历史 WhatIf/正式发单的缺失时间点仍标为未知；没有运行真实 WhatIf、发单/撤单、生产故障注入或在线修复。临时源码副本与隔离容器清理见附件 cleanup.json。本轮无新后台任务或定时采样。
- 本轮补充证据位于 [supplement](evidence/execution-latency-round2-20261223/supplement/probe-summary.json)：真实控制事件与主/对冲代次交叉核查、有效/陈旧resident与刷新竞态、断线逐只恢复、4→1事务包络与竞争写、健康消费者和当前角色配置。旧历史镜像已被其他清理移除，补充隔离采用当前已部署executor完整TE包与scheduler基础镜像；网络禁用，不修改包内源码，仅用临时wrapper组成实验事务，不能当D1已开发。最终清理见 supplement/cleanup.json。
