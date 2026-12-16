# DoxAgent 交易执行关键路径优化实施方案

2026-12-17 · 供 Sol 实施 · 仅设计与基线验证，未开发或发布

## 1. 结论与边界

优先让健康、空闲后的 LIVE MARGIN 首笔 MAIN 在 WhatIf 前做到 **零次完整同步、零次历史回放**。用现有订单 writer 的原生推送维护账户，仍由 SQLite 裁定资金分配、持仓归属和订单身份。把连续交易的刷新决策放在最终账户锁内，复用前一笔提交后已经完成的同步。W3 和执行器同时消除日历读放大，交付压缩提交次数，预算预留消除随历史增长的重复查询。

不能靠修改时间戳、提前开始 30 秒观察或拉长旧快照 TTL 达标。实际发单仍包含必需的一次 WhatIf、真实盘口等待、冷合约请求和必要的异常对账。目标是健康热路径内部开销达到几十毫秒量级，单独报告全程实耗。所有数字目标均为后续验收预算。

**基线**　勘察本地 HEAD `87f04928`。与 XENE executor/delivery 的 `fef4397b` 相比，交易执行、Runtime W3、日历和交付目标源码无差异。现场 scheduler 为 `5fa70259`。开工前核对实际分支增量，保留并行会话修改。依据见 [XENE 调查](xene-intent-to-book-latency-review-20261217.md)、[脱敏时间线](evidence/xene-execution-latency-20261217/evidence.json) 和 [上一版方案](executor-latency-plan-v2-20261216.md)。

### 1.1 生产证据和新增判断

| 边界 | 实测 ms | 处理 |
|---|---:|---|
| W3 写回调 | 294.964 | 与下面第一段重叠。锁等待约 13，持锁约 276，commit 约 7。重点优化事务内业务 |
| released_at → decision_effective_at | 57.022 | 前者在 intent 编码与 INSERT 之前，后者在提交、恢复和通知之后 |
| effective → 建任务 → claim 基点 → execution 对象 | 79.612 + 33.014 + 94.191 | 合并首次建领和收尾，保留 UNKNOWN 提交屏障 |
| execution 对象 → Gateway reqOpenOrders | 227.938 | 含 admit 余段、唤醒、扫描、派工、首轮检查和传输。无逐项时间证据 |
| Gateway reqOpenOrders → 应用快照 at | 1,039.780 | 约 62%。含 API、回调持久化及调度，最后一批 Gateway 结果到应用仍约 201ms |
| 应用快照 at → entry_book_started_at | 147.720 | 水位、落库、周期、合约、时段、归属等。快照 at 早于 drain 完成 |

从 released_at 合计 **1,679.277ms**，单纯扣除整段同步仍约 639.5ms，不能把它视作优化后预测。XENE 停牌，最终没有有效报价、WhatIf 或订单，无法由此推算成交或下单耗时。上一轮独立只读完整同步 156–185ms，历史条数、客户端与事件落地方式均不同，不用两者之差计算收益。

### 1.2 本轮隔离验证，可按下列口径复现

- 使用临时 SQLite、`tests/test_fast_lane_live.py` 的 live_case、真实 TradeOutputService / ExecutionIntake 和 `tests/test_trade_execution_shared_equity.py` 的 PortfolioBroker。把交易日改为 2026-12-16，UTC 12:00，保留 market_trade_date、REALTIME、有效执行 pin。原串联用例第 173 行把该日期置空，会跳过这条日历路径。统计 journal.transaction 入口，区分读写。没有连接真实交易客户端。
- 在外层写事务计时 record_in_transaction，返回 READY 后回滚以复用输入。热日历每次 **45 个额外读事务，只有 5 个键**，分别是当日 override 20、session 10、bounds 5，前日 override 和 session 各 5。20 次共 900 读。仅在隔离进程将 get 绑定同一 db、按键记忆本次结果，额外读事务归零。A/B/A 各 20 次中位数 8.788 / 3.500 / 4.564ms，排除外层提交。Windows 冷启动首次约 2.27s，包含包加载和冷事实计算，不代表生产。
- XENE 回执有 48 次 journal.connect，其中两个读发生在外层写之前，加外层写及 45 个读，数量吻合。prepared_at 到 released_at 为 237.680ms，覆盖权限、日历、认领、记录和过期时间计算。trace 截断，**不能将 237.680ms 或 295ms 全归给日历**。本轮只读确认生产当日和前日已有 XNYS:4.13.2 session/bounds，无 override，不据此反推事发缓存。
- 另用 setup_shared 和 repo.admit 直接创建 v3，跳过测试辅助函数 pin_legacy。单 MAIN、无对冲、UTC 12:02:56、非 RTH、预热日历，统计首次 step 到模拟 submit 入口。同步前 34 读/1 写，其中 18 个日历读。同步入口到盘口函数入口 52 读/3 写，其中 44 个日历读。盘口至 WhatIf 再有 22 个日历读，WhatIf 至 submit 再有 44 个。**合计 128 个日历读**，未接生产 shared reader，不能平移到 XENE。正常预检前同步 1 次，令模拟 quote 推进业务钟 1.1s 后变成 2 次，另各有提交后同步。两 ticker 并发快照测试出现 1 次共用前置、2 次提交后同步，两笔各 1 次预检和提交。
- 同次单主仓样本中，盘口后至 WhatIf 共 4 次账户级有效成交读取。生产只读确认当时抽查库有 233 条 intent，XENE 为 v3，该账户 99 个有效成交 family。按现有 reserve_attempt 推导会重复约 99 次相同 job 的 attempt ID 查询，XENE 本身未进入该分支。交付扫描使用 runtime_values_delivery 和任务主键，空结果三次 0.224 / 0.061 / 0.043ms，不支持新建队列或索引。
- 首次交付测得 7 写 / 6 读，不含 heartbeat。重复订单回放 1 写入口，重复成交 1 读，重复费用 2 写入口。XENE 的 28 条事件 + 16 次费用应用 + 12 次订单应用约 56 个写入口，未含游标、快照。入口数不等于实际变更、fsync 或耗时。journal.set 本身已有条件 UPSERT，但仍开写事务，费用还会重算账本。

## 2. P0 账户状态与完整对账分离

代码以下用 TE 指 [trade_execution](../src/doxagent/trade_execution/)，RT 指 [persistent_runtime_v2](../src/doxagent/persistent_runtime_v2/)。

### 2.1 固定 API 和安全边界

[IBKR 账户订阅](https://www.interactivebrokers.com/docs/tws-api/doc/accounts/updates) 初始发送账户和组合，后续主要按变化发送，资金约三分钟一轮。单个字段不变化可能不再推送，AccountReady=false 时数值可能无效。[持仓订阅](https://www.interactivebrokers.com/docs/tws-api/doc/accounts/positions) 初始以 positionEnd 收束，后续推送变化。[连接与账户错误码](https://www.interactivebrokers.com/docs/tws-api/doc/error/codes) 中 2100/2101 涉及订阅被取消或冲突，1101/1102 对行情恢复的说明不能当作账户历史已补齐的证明。

仅给执行器实际持有的 LIVE MARGIN writer 启用。沿用 account、endpoint、clientId、WriterLock、account_fuse、profile pin，不建第二个 API 客户端。行情 reader、CLI 临时诊断、CASH / SettledCash、历史版本和无新能力的测试 broker 保持原契约。只允许首次无有效 attempt 的 v3 MAIN ENTRY 走新路径。HEDGE、EXIT、部分成交、重试、未知订单、手动管理及恢复继续原同步语义，尤其是强制路径不得命中流式视图。禁止用账户净仓替换 DoxAgent 的 lots、费用和资金账本。

### 2.2 生命周期和源码落点

1. **TE/ibkr_session.py** 增加仅 writer 显式开启的驻留模式。复用 positions、portfolio、account_values、position_event、account_event 和 sync_lock。把 _sync_snapshot 中 positions / account 段抽成共用 helper。首次同步按原顺序请求 open → executions → positions → account → completed。驻留模式成功后保留 reqPositions 与 reqAccountUpdates(True, expected_account)，不立即 cancel/False。强制完整同步仍取得新初始镜像，在同一 sync_lock 下结束本会话原订阅、清空对应容器与 End、按原顺序启动并等待新 End，完成后继续驻留。禁止复用上轮已置位的 End。非驻留路径保持即取即退。只取消本方已成功启动的订阅。
2. **TE/worker.py** 在现有 order_connections 协程取得本轮实际连接成功的 writer，按实例去重，已有恢复交 recover_idle_accounts。新代次缺少基线时在事件循环调用 Executor 现有同步入口，阻塞 API 仍 to_thread；不要从维护线程改 cursor，不能把首次预热放到 run_worker 派工之前。连接维护和首单竞争时进入同一 sync_locks，锁内复看代次和已完成基线，赢家做一次，后者复用。capture_ready_cycles 的普通同步同样可建立基线。每代主动预热一次，失败用既有恢复节奏，不在每秒 lane 重拉历史。已建基线但历史暂缺时不得每秒追补。
3. **回调** 复用 app 实例身份和 connection_generation，旧 App 的状态、End、断线回调不能修改新会话。连接成功前握手仍按原逻辑。用一个短互斥保护字典变更、完整标志和复制，在回调更新整行，读取时复制嵌套行，零仓覆盖旧值。锁内无 SQLite、网络、等待、join 或 _emit。两种初始 End 均到达且账号匹配才允许消费。记录本机 monotonic 收到初始完成或有效 updateAccountTime 的时间，仅作流活性证据。不要用 tick、订单回报、读取时间或单个组合价格续期资金。
4. **时效** 使用 180s 作为连续意图窗口。资金接受一个约三分钟的原生更新周期，流活性以初始完成或明确推进的原生更新时间为据，容许 15s 推送抖动，195s 为本方案建议的按需复核界限。单个金额不变不要求重发。时钟文本不能直接转成本机 UTC，重复的旧时间不能无限续期。若实机长期不发 updateAccountTime，静默超界的首次需求只重新取得账户镜像，等待 accountDownloadEnd，保持有效 positions 订阅，不拉三类历史，不每 180s 定时刷新。该路径单列实测，不能标成零等待。账户级重取也必须与 full 共用 sync_lock，超时走原断开恢复。
5. **异常** close、connectionClosed、换端点/账户/代次、1100、1101、1102 后未重建基线、1300、504、326、2100/2101、AccountReady=false、同步异常均撤销快速资格。保留既有 writer 退避，不改行情重连，不与其他账户抢订阅。对无 request id 的初始下载超时仍断开后再试。completed_pending 仍等原 End，history_complete=false 不作空历史。若基线历史不全，普通需求按旧逻辑判断，任何要求完整历史的操作仍须 history_complete=true。禁止因为无法预热而新增全局停交易条件。

### 2.3 两个读取点和一个提交屏障

**不延长 _sync 的 1 秒缓存。** TE/executor.py 增加窄入口 entry_snapshot，供 _step 的 account_snapshot（约 739 行）及账户锁内第二次取数（1049 行）共用。_sync(force=True)、_sync_fresh、management.process 和 _advance_order 等保持强语义。普通入口取不到合格视图时调用原同步，不把流式数据放进 sync_cache 或增加 sync_successes。

- **基线发布**。_sync_fresh 保留同步前 ownership_fill_start / ownership_adjust_start，broker.sync 后取 te_events 水位、drain 到位、成功提交 te_sync_state 后才发布内存基线。保存该完整快照的 at、代次、开始时刻和本轮已覆盖的交易变动序号。不能在 drain 前发布。若同步中出现新的真实成交、数量变化，沿用现有 ownership 检查，不能简单把起始水位向后挪。完整结果可继续按旧路径使用，但未覆盖的变化不能自动变成快速资格。
- **快速读取**。仅同 writer、代次、正常连接、无恢复、无相关未决或 gap、流有效时取副本。复用 portfolio.account_funds 的 AccountReady、USD、净值和可用资金判断，检查已知持仓数量冲突，不额外套用不相关品种的 gross_exposure 限制。数量变化、已知外部成交、无法解释的持仓偏差先完整复核，保留手工仓 residual 处理。仅估值刷新不触发历史同步。违规或失败先回旧路径，不能用空字典放行。
- **数据库身份**。流式副本标明 source=STREAM、base_at、采样时刻和原 ownership 标记，history_complete=false。reserve_attempt 当前要求 te_sync_state.at 等于传入值。v3 快路传 base_at 作原子匹配，资金来自本次内存副本，持仓检查使用本次副本，仍要求同代次基线。完整路径继续传原 at。不得改写旧快照时间、伪造历史完成、取消 stale 判定，或每个 tick 写 te_sync_state。v3 容量使用本地 realized equity，未读取持久化账户资金。capital.unrealized、CASH 和管理操作仍读原有完整结果。若基线在等待期间被换，重取后再走已有准入。
- **变动与游标**。用每账户一个内存递增序号标识会影响额度或归属的真实变化，沿用现有失效点，覆盖正式提交前、取消、有效订单变化、成交/更正及持仓数量差异。新事件入库后先唤醒，锁内最终取数前复用 drain_events 和水位屏障，应用有变化才失效。新回报未处理、回调写入失败或存在缺口时不能用旧视图直接放行。流式数量变化在回调线程即可标脏，初始下载的装载不计作增量。重复历史、WhatIf 回调、重复费用和纯估值不能导致下一笔无条件完整同步。非重复费用仍进入本地资金计算。不要在回调里清空所有账户缓存。
- **最终屏障**。沿用 account_locks[account] → sync_locks[broker] → broker.sync_lock 的顺序，禁止反向获取。最终取数和 _position_check 仍在账户锁下，之后取新鲜报价、预算预留、单次 WhatIf、降额判定、PREPARED → SUBMITTING、正式提交、原有提交后强同步。等待首个报价、合约和规则在锁外。提交前若连接代次、账户有效性或实际风险序号已变，沿用 void_prepared_attempt(if_prepared=True) 与原对账重算路径，不发旧单，不在提交结果未知时撤销 attempt。禁止把普通价格变动当风险序号。保留原到期、报价、循环和订单所有权终检。任何回调与本地检查都不构成与外部账户的原子交易，券商拒绝及未知结果仍按原流程。

### 2.4 连续意图与并发的精确定义

按实际账户跨 ticker、方向及策略 revision 计算。以成功进入 te_executions 的不同 intent_id 为可执行意图，时间优先 intent.released_at，旧记录退回 created_at。未交付的 READY 在进入执行器前不会占用保证金。影子、分析输出、未通过上游权限的决定不算。已接收后未成交的其他意图也纳入；同一 ID 重送、同组 HEDGE、同笔 WAIT_QUOTE 轮转均不重复计数。

实现选用 **同一账户最近两笔不同意图的内存记录**，每笔仅保存 id 与释放时间。由 Executor 首次处理 MAIN 时在无 await 的片段内按时间插入去重，选最近的非自身项。只在首次见到该账户或进程重启时，从 te_executions 按 account 读取最近窗口的 id 与时间投影重建一次，不扫描所有 runtime_values、不开新表。SQL 用已有 account 范围，按解析后的 UTC 时刻排序，避免用字符串混排不同 offset。进程刚启动已强同步覆盖的旧记录不再触发额外同步。迟到交付若释放较早但刚提交，下面的真实变动屏障优先。两个任务同时抵达时以事件循环首次观察顺序及最终账户锁顺序裁定，无需强求按生成时刻排队。

| 情形 | 最终账户锁内处理 |
|---|---|
| 健康、无其他近期意图、无未覆盖变化 | 复读流式副本，零次前置 full |
| 有另一意图，距当前取数时刻小于 180s | 若已有同代完整同步开始于该意图释放后，且覆盖最近一次实际提交/变动，复用；否则强制一次 full。恰满 180s 不再因该项触发 |
| A、B 同时准备，A 先取得锁 | B 不能把锁外读取视为已验资。A 尚未发单时可共用一次同步。A 发单后旧结果失效，B 只能复用 A 提交后的合格 full，或在锁内补一次 |
| A 在等盘口，B 先发；A 随后通过 | A 在最终锁内看到 B 的新状态，按同一规则重判。无论先后不得各用原余额 |
| A 提交未确认、断线、未决归属、异常资金或成交变化 | 回原强制对账与未确认阻断，不依赖 180s。超过 180s 仍不得忽略实际变化 |
| 同一意图跨 1 秒或重复 step | 不因 1s TTL 重拉历史。真正新增状态或当前流失效例外 |

正常锁外只拿可用状态完成准备，连续意图自身不在锁外抢跑强同步。用完整同步**开始**的 UTC 与释放时间比较覆盖范围，用单调钟管理进程内时效。全量操作开始时拍下变动序号，完成后不覆盖期间新增的脏标志。原 1 秒缓存不能满足强制刷新。并发下只在取得 sync_locks 后重判是否仍需补取，不能把两个 force=True 排队执行。这条合并只适用于新入口，不能吞掉管理、恢复和提交后明确要求的新请求。对业务无变化的等待最多一次按需同步，不限制必要的恢复。

**实现顺序示意**　将锁外准备与最终判定分开，避免两次相同慢路径。下面的 full_locked 指复用现有 _sync_fresh 和成功发布逻辑。当前 asyncio.Lock 和 threading.Lock 均不可重入，持有 sync_locks 后不得调用再次获取同一锁的 _sync，持有 broker.sync_lock 后也不再调用 broker.sync。

```text
prepare(job):
    若非快速候选，走原 account_snapshot（保留 attempts 强制标志）
    连接成功后，与行情并行取得 entry_snapshot(final=False)
    完成周期、归属、交易时段、盘口、规则及定价准备

entry_snapshot(final):
    在 sync_locks[broker] 内复核恢复、代次、基线和待处理水位
    若尚无基线或必须重新对账，执行一次 full_locked 并返回真实结果
    若 final 且近期其他意图未经有效同步覆盖，执行一次 full_locked 并返回
    若仅资金更新活性不足，按需刷新账户段，超时按原协议处理
    复制稳定的流式副本，若冲突或资料不完整则 full_locked
    返回副本，不写库

account_locks[account] 内:
    调用 entry_snapshot(final=True)，非候选走原路径
    再核归属、最新报价和未确认提交，按原顺序预留与预检
    保留正式提交和提交后强制对账
```

同一轮的 full_locked 一旦完成，直接返回此次真实结果，不递归调用 entry_snapshot。若等盘口期间只因先前 full_locked 自身回放而发生了真实变化，先按已有水位和归属规则处理；不做无限刷新。为防止 500 条批次之外的未处理事件漏过，复用 _sync_fresh 的按目标水位推进逻辑，空闲快路把 MAX(id) 和当前 cursor 合入现有准备读段，无积压时不写游标。初始基线或失败恢复必须经过同步成功发布，不能从 te_sync_state 单独推断。

**业务权衡**　强制 reqAccountUpdates 重新下载的是 Gateway 所见状态，无法保证券商后台资金刚刚重算。本方案保留现有账户锁、已用额度、未知订单、WhatIf 和券商结果校验，不叠加一份本地预计保证金扣减，以免重复扣款。自然连续成交时需核对资金推送与提交后快照，报告未反映的时间差。

## 3. P0 重复回报与费用

1. **TE/executor.py apply_event / TE/repository.py**。将费用应用改成 apply_fee(account, value)。键仍为 account:exec_id。先用短读查原值，按现有完整业务字段比较，同值直接返回。新值或更正进入一个写事务，使用现有条件 UPSERT，确有变化才在同一 db 内按 account、exec_id 查 con_id 并 refresh_books 一次。不能先 journal.set 后另开账本写事务。费用早于成交时先保留，成交经 _rebuild_lots 现有 refresh_books 补齐。覆盖币种、负费用、realized_pnl、更正、同 exec_id 跨账户。旧版本若有费用已写、账本未刷的中断事件，切换前先让旧游标追平，未追平部分按原逻辑补刷后再启用同值跳过。
2. **apply_order**。抽共享的查找与纯合并函数，原 client/order 或 order_ref 匹配、terminal 不回退、filled、perm_id、broker_seen、error、rejection 规则逐项保留。已知历史终态先短读并计算合并结果，完全不变返回 False，变更在短写内重读再合并。实时活跃回报可直接走原写路径，避免每个新状态都多一次读取。查无归属维持原 None 行为，不能认作已知重复。不要以整个 JSON、order_id=0 或状态字相同判断重复。_apply_fill_event 保留精确内容和归属比较、纠错、未知 DA 订单 gap。
3. **水位**。保留 te_events 原始事件、单事件循环 drain、按 id 顺序、transient 失败不越过游标、原诊断与 gap 和已存在的整批游标提交。应用层先处理上述无效写。XENE 若 12 条订单语义均不变，56 个入口理论下限为 28 个原始回调写，不能保证 12 条都可跳。健康首单不拉历史则这整批不产生。
4. **短批决策**。本轮不在回调线程跨消息缓冲原始记录。completedOrder 复用 openOrder，commissionAndFeesReport 无请求号，实时与历史会交织。攒到 End 或按定时器写会引入掉电丢失窗口、顺序和延迟问题。仅允许在现有 drain 的连续历史候选区间内共用只读连接查询，按原顺序逐条判定，任何需写、未知、错误或 fill 更正先结束读快照并回原应用路径。先实现 1–3，若回放验收已满足无变化零应用写，则不做额外批处理。禁止新增防重表、持久化指纹和跨事务去重缓存。

## 4. P0 W3 交易释放和日历

### 4.1 原子范围

[W3Execution._commit_trade](../src/doxagent/persistent_runtime_v2/w3_execution.py#L766) 在事务外构造 decision、trade、候选效应、Case 增量、v6 记录与路由载荷。事务内依次做 lease fence → 保存 pending 分支与不可变校验 → 共识复核 → [TradeOutputService.record](../src/doxagent/persistent_runtime_v2/trade_output.py#L217) → 归档/差距等记录 → commit_stage 与释放线程 → Case 增量和路由 → 普通路径入队 Operations 或 Fast 截止复核。提交后通知 delivery、唤醒 effects、排 ACK、清理行情。回执还显示后续 Operations 锁竞争，与释放回调不是同一次事务。

**上述原子范围不拆**。交易输出包含既有 intent 幂等、授权与冻结配置、交易日/时效/禁日、selection、策略或事件认领、交易记录与 intent 的一致性。失败必须一同回滚。不可将 READY 单独先提交、提前通知或把 Case / stage / claim 交给异步补写。Operations 模型、实际 ACK 和清理已异步，继续复用。保持 shadow、无交易、双分支、普通和 CLOSED 各自编排。不要重写 RuntimeJournal 全局事务策略。

### 4.2 明确改法

1. 在 RT/calendar.py 给 MarketCalendar 增加窄的 `for_transaction(db)` 或等价工厂。复用已有 _facts / _get / _source 和版本判断。按需取 (namespace,key) 并仅在本次调用缓存，复用 db 已展开行或按原 content.text 解码。用独立 missing 标记存缺行，每次返回调用方 default，同一 override 有的调用需 None，有的需 {}。禁止把首次 default 永久记为值。派生事实的 set 只更新调用内映射，与现有 no-op 写语义一致。不能调用 snapshot() 读入整张日历，也不允许嵌套 journal.get 或独立写。
2. RT/trade_output.py 把市场时钟的绑定放在拿到 db 且 old intent 未命中后。保留 prepared_at 采样位置。保留 closed_cycle、trading_date、expires_at 对同一业务日的判定与短路，重复 expires_at 只计算一次。用同一已授权 execution_pin 构建成功分支的审计环境、账户、退出偏移，禁日取 pin.trading_config。拒绝、无 pin、selection 的原始决策时间和审计 fallback 要保留。不要把 desired 当 active。复用交易配置的读取，避免 audit_context、output_permission、active_in 多次解析同一值。
3. 热事实缺失时复用已有调度器 MarketCalendar 的离线引擎和版本，允许在进入写回调前只准备当日与相邻日的纯派生计算，优先复用已有日历维护，不为每个决定新增预查询。只共享不含授权的离线数据，在 db 内重新读真实 override 和当时日期。若前置需要另扫库则放弃。默认先做 1、2，冷启动独立验收，不在写锁内首次导入大型依赖。禁止跨决定复用裁决。
4. **执行器同源**。TE/sessions.py 为单次 venue / classify / cycle_id 复用同一局部日历视图，使用一次短读按键取事实；复用 _CalendarJournal 的可选派生写语义，不能在读事务内升写。相同 now 的主仓与对冲分类可复用局部视图。abandon_entry 检查 origin、_prepare_streams、主/对冲准入和 _submit_prepared 都会触发。不得跨 await 维持 SQLite 事务或缓存最终判断，提交前用新时刻、新快照重判交易时段、EARLY 截止和周期。不要为普通 SMART 创建持久化标记。
5. 验收用同一 Case 对照旧/新结果，除动态时钟外 intent、pin、交易日、expires_at、认领与路由一致。注入 override 更新、缺键、旧版本、周末、半日、跨 DST、20/21 点与跨日、Fast 超时、权限变更、重复事件、write lease 失效和各阶段异常。验证 rollback 无半份 READY、没有提前 notify、ACK 可恢复。用现有 w3_timing 在隔离进程围住 record、calendar、claim、commit_stage、Case/route、enqueue，报告持锁与总回调，不能只测日历函数。
## 5. P1 交付、派工与执行准备

### 5.1 交付从七次写入口降至四次

修改 RT/trade_output.py 的 deliver、RT/journal.py 的小型事务内 helper、TE/intake.py 和 repository.admit。保留 delivery_worker 单进程锁、现有 Unix DGRAM 提示、无提示时的持久扫描、状态优先级、limit=20、1s/200ms 兜底。无需把意图正文放进 socket。

| 顺序 | 操作 | 硬边界 |
|---|---|---|
| 1 | DELIVERY 首次创建和领取共用一笔短写 | 复用 put_task 与 claim 内部 SQL。原 task_id、inputs、冲突、active_switch、due、owner、token、60s lease、失败上限保留。已有任务按原 claim。只有 DELIVERY 使用新组合，不改 CASE 等其他任务 |
| 2 | 先 reconcile，NOT_FOUND 才检查禁日、过期和 readiness，持久化 submitted=true、UNKNOWN | 保留外调前提交。领取后若 intent 已变，按当前行处理，不能拿先前扫描的数据覆盖终态。复用 fence 校验。无写锁跨 await |
| 3 | ExecutionIntake.submit → repo.admit 单事务，提交后立即 notify executor | 保留 pin 校验、幂等、退出策略、同 ticker 互斥、冻结限额、MAIN/HEDGE 依赖。已有 execution 校验一致即返回，避免重复初始化。新组在内存构造完整 payload 后只 INSERT 一次。ticker_blocker 已排除自身，已核实 ticker_limit 读执行参数或账户限额，policy_pin 读 exit_policy_bindings，均不依赖先插入该组 |
| 4 | receipt + intent 最终状态 + task.finish 同事务 | 新增 DELIVERY 专用完成 helper，复用原 receipt 编码、fence、状态和 runtime_gaps 关闭。成功、恢复获得 receipt 走同一 helper，禁日/过期无 receipt 的分支保持原字段。其余 adapter、失败重试与 UNKNOWN 原语义不变 |

正常首次接收前由 4 写降到 3 写，最后 3 写合 1 主要降低竞争。不要等待第 4 步才唤醒 executor。对 UNKNOWN 丢回执、lease 到期、旧 owner 迟到、admit 已提交但唤醒丢失逐个故障注入。只有 reconcile=NOT_FOUND 才可重新走提交。若改通用 helper 会触及 O2、Native receipt 或任务状态机，限制为 DELIVERY 的短事务入口，不改其它 kind。

### 5.2 准备与资金

1. **TE/executor.py step / _step**。一次同步短读取 job、execution、profile、当前 attempts、entry_blocked 与 active_in，复用现有查询函数的 db 参数。在 abandon_entry、drain、groups.advance 或 await 等可能改状态的边界后重读需要的行。减少无条件 require，不能让入口 job 覆盖新 EXIT。保留 worker.jobs 的 ACTIVE / RECONCILE / EXIT 排序和锁。没有证据证明 227.938ms 全部来自派工，不增加独立高优队列。
2. **TE/groups.py advance** 当前会写 execution、扫描账户 lots 和 release_slots。首次 v3 MARGIN MAIN 无 budget、尚无 attempts/lot、无退出请求、OPENING、MAIN READY 且仅可能存在 WAIT_MAIN 对冲时，初始化阶段可确定 leg_quantities={}、exit_summary=[]。在现有准备读段确认该条件后跳过这次无变化 advance，仍跑所有准入与最终竞争校验。若已存在旧 CASH 槽仍需释放则走原路径。其余情况保留，特别是迟到成交、部分成交、已有预算、旧版本、手工退出和到期。不要让带状态变更的 advance 运行在只读事务。
3. **TE/repository.py cycle_for_entry**。拆出只读计算。按 profile_revision 与已有 ACTIVE cycle，复用原 ledger.book 的 equity 和 principal 规则。相等直接读返回，缺失、换周期或金额变更才进入写事务，重新读取并计算后写，沿用旧组/未决订单屏障。优先让现有 capture_ready_cycles 建周期。保留 CASH 截止口径。没有可靠失效依据时继续算账，不以周期存在就跳过本金、费用、更正、实现盈亏和手工财务调整。只读计算不跨 await；若同规模基线显示该只读段占用事件循环超过 10ms，在原有 to_thread 内一次性完成独立只读计算并关闭连接上下文，写入仍在原所有者复核。
4. **TE/repository.py reserve_attempt 549–599，independent_budget.py 和 capital.py**。将 job 的 attempt ID 集合移出成交推导式，一次取完。v3 在同一写事务仅取一次 account 有效成交，按 family 最高 correction 的原排序。把此列表传给 prepare、capacity、spent、ledger.equity/book 和 MAIN 已成交量计算。book 如需加入 manual_finance.closes，先复制列表，禁止污染下游预算。用同一 db 已解析 profile 和 job fills，消除 prepare 内 repo.profile、repo.fills 的独立读。保留 capacity 的 min(cycle equity, 当前真实账本 equity)、其它组实际占用、费用、整数股、部分成交和 SHORT 缩量上下文。不得跨 WhatIf 复用这批成交，mark_submitting 中 submit_allowed 仍看最新值。
5. **订单号**。把 allocate_order_id 的事务内计算抽出，由 reserve_attempt 同一个事务分配 WhatIf ID 并写 PREPARED，正式 order_id 至少高一位且大于历史最大值。沿用 execution_ids、broker.next_id 和最大 order_id，避免同事务重复 MAX。用专用内部返回值把预检 ID 传回调用者，不写入正式订单数据。不改变旧调用签名时可用新包装函数共用内部实现。事务失败不得把 ID 发送到券商。EXIT、CLI 和其他独立调用保持原接口。若未覆盖分配并发与回滚测试，此项不合入。保持独立 SUBMITTING 持久屏障和 WriterLock。
6. **合约**。TE/worker.py 已有逐只 writer 预热，ibkr_session.contract 按 symbol/exchange/UTC 日复用 Future，market_rules 按 rule ID 合流。保持原机制。新单首次尝试且无恢复时，将同 venue 的 writer 主仓与对冲资格查询在锁外 gather，与 _prepare_streams 和账户准备重叠。结果只在当前 venue、日期与 conId 一致时使用，备用 venue 仅原条件下按需调用。获取两边规则时复用既有缓存和同 ID 在途请求，不能因为预热给每步都新增请求。规则只用于定价，不把等待规则放在盘口计时前。冷路径异常按原阶段处理，全部任务收束，保留 reader/writer 对照、EARLY 限制、准备订阅释放和锁内重新取价。

## 6. 实施顺序与交付门槛

提交顺序按依赖排列。每步只改列明的模块、对应测试与 changelog。无 schema 迁移、无常驻新任务、无额外行情订阅、无删除历史事件。先在隔离环境跑旧版，完成一组后重跑，保存统计到验收附件即可。

| 顺序 | 内容 | 必须通过 |
|---|---|---|
| A | 记录真实日期基线，完成重复费用、订单合并和游标测试 | 同值费用/订单 0 次业务写，费用变更 1 次原子写，纠错/崩溃重放正确 |
| B | writer 常驻、初始基线、快照读取与并发裁决，最高收益项 | 健康空闲首单 0 次预检前 full；连续意图覆盖与强制对账场景全部通过 |
| C | W3 和 Sessions 局部日历、审计复用 | 测试输入下 record 内 0 个嵌套日历事务，最多 5 个不同键读取，W3 原子性与吞吐不退化 |
| D | 交付、执行准备、周期与 v3 资金复用 | 正常交付 4 写、未变周期 0 写、同一预留只读一次有效成交集、稳定运行无重复单 |
| E | 合约重叠与订单号事务合并 | 热路无追加请求，冷路无重复在途，ID 与订单安全回归通过 |

### 6.1 必测矩阵

- **协议**。对 tests/test_trade_sync_protocol.py 的模拟 App 增加驻留模式。验证初始空仓、零仓、账户错配、缺字段、错误币种、AccountReady=false、两种 End 顺序、单字段长期不变、静默超界、重新初始化、旧 App 回调、1100/1101/1102/2100/2101、半程超时、completed_pending 迟到和超时不叠发、重启仅有 SQLite 无内存基线。启动与首单、周期捕获与恢复并发只能建立一个有效基线。
- **并发**。假时钟 0/1.1/179.999/180/195 秒边界。A/B 不同 ticker 屏障交错，A 先锁、B 先锁、A 未成交、部分成交，A 成交后可用资金低于 B 所需，A 提交后强同步与 B 重叠、B 等 30 秒、A 未确认、同账户多 revision、双账户互不失效、重启后第二笔。逐项断言请求次数和顺序，B 不沿用 A 提交前余额。至少覆盖无 hedge、TQQQ、SOXL、主仓已成交后 hedge、同 ticker 反向、CASH、到期退出与手工锁。
- **回报**。模拟 8 fills + 8 fees + 12 completed，混入实时订单、迟到 Submitted、perm_id 更新、已知更正、无归属、费用先到、费用更新、SQLite busy、费用写完刷新失败、cursor 写失败再启动。验证 ledger、费用、lots、exit books、真实成交、gap、游标和原始事件顺序。已知无变化事件不重复刷新，真实变化不丢。
- **交付与订单**。在每一持久边界注入崩溃。READY 未领、UNKNOWN 丢 receipt、接收已提交、PREPARED、SUBMITTING、WORKING、撤单未确认、账户断线、queued wake 丢失。复核同一 intent / order_ref / clientId 不重复下单、同 ticker 阻断、HEDGE 和 EXIT 不被绕过。验证 SHORT 阈值、缩量估算、拒绝、无效 WhatIf 和资金不足，原来一次的预检仍为一次。
- **回归入口**。执行 tests 下 test_trade_latency、test_trade_sync_protocol、test_trade_account_recovery、test_trade_execution*、test_trade_worker_robustness、test_trade_delivery_failure、test_trade_entry_abandonment、test_trade_groups_capital、test_independent_budget、test_short_margin、test_trade_quote_recovery、test_w3_atomic_admission、test_w3_latency_implementation、test_w3_consensus、test_w3_release_window、test_fast_lane* 和相关日历/退出用例。Linux 单独跑真实 Unix DGRAM、共用 SQLite 和三进程抢锁测试。不得把 Windows 跳过项算通过。

### 6.2 可测的延时目标

采用已有 W3 trace、隔离测试 wrapper、Gateway 日志和短时只读验收。进程内用 perf_counter，跨进程用同机统一 UTC，分别记 release 字段、commit 返回、delivery 收到/认领、UNKNOWN 提交、admit 提交、executor step、首个盘口检查、最后有效边时间、定价采样、预留、WhatIf 发出/返回、SUBMITTING 提交、**正式** placeOrder 调用及 Gateway 收到。ibkr_session.what_if 和 submit 都调用 placeOrder，按 order.whatIf、orderRef、正式 attempt.order_id 区分，不能取第一个 placeOrder。把观察等待、冷查询、资金复核、锁等待与 API 耗时按真实区间列出，重叠区间取并集。sent_at 写在提交事务中，不能冒充发单时刻。无合格自然单即标待验收。

建议在隔离 Linux 用接近生产的历史量、真实 SQLite FULL 和原跨进程通知，预热后每类至少 100 个样本，分别报告中位数、P95、最大值、样本量和失败数。不要以单进程 mock 替代真实验收。

| 条件 | 建议工程预算或硬断言 |
|---|---|
| 健康热账户、可用双边、合约已热、无排队、模拟 API 零等待 | released_at → 正式 placeOrder P50 ≤ 50ms，P95 ≤ 100ms；同时报告决定形成 → 提交和决定形成 → 发单 |
| 同一热场景分段 | W3 写回调 P95 ≤ 50ms，commit → step ≤ 20ms，step → WhatIf ≤ 50ms，WhatIf 返回 → 发单 ≤ 20ms。分项独立验收，不把各段分位数直接相加 |
| 真实只读 | 同一已授权 writer 连续观察至少两个资金周期，核对 End、更新频率、静默、账户值、零仓及资源，禁止新建竞争账户订阅、对生产 writer 注入断线或发测试单 |
| 自然交易 | 分列 released_at → 正式发单、定价 → 正式发单、最终报价边更新时间 → 正式发单、Gateway 收到和 WhatIf 往返。报价本身的年龄也单列。真实全程不扣减外部时间；另报告去掉可证实外部阻塞的内部用时 |
| 资源与其它模块 | 空闲无周期性 full、无资金 tick 落库，正常 W3/Operations、行情恢复、EXIT、其他账户和交付积压对照同负载基线。任何订单安全不一致、重复订阅、状态滞留或持续回退必须先修复 |

若内部超预算，按 wrapper 的实际最大分段再定位，不延长 TTL、忙轮询、降低 SQLite 同步级别或改变报价标准。上一轮真实 WhatIf 曾达数百毫秒，不能承诺保留预检时所有自然单全程低于 100ms。

### 6.3 本轮基线及后续回退

本轮按用例去重并补齐环境后，**102 通过、1 个既有断言失败、1 个 Linux 专属跳过**。交易相关 78 通过，W3 / Fast Lane 24 通过。既有失败为 test_w3_latency_implementation.py:63 期望 gpt-6-luna，实际为 gpt-6.2-sol，与当前 w3_models.py 的配置路径有关。本专项不改模型或放宽断言，开工前以相同输入保留对照。Windows venv 缺 ibapi，测试进程使用现有隔离 1053.1 和临时 protobuf 7.36.2；缺失的两项审计夹具测试在临时目录用 HEAD 原文件复跑，Windows asyncio.socketpair 阻塞的 W3 测试仅在测试进程使用本机回环端口适配。未修改虚拟环境或补回工作树删除项。

本轮未在 LIVE 挂第二个账户订阅，未做真实断线、WhatIf、订单或生产变更。订阅实际回调节奏、真实并发刷新收益和上线延时均待实现后验证。后续按 A–E 独立提交，部署前核对 scheduler、delivery、executor 的实际镜像和在途订单。出现异常先退新账户快路到现有 _sync，结束本会话驻留，按现有单 writer 交接和恢复规程重建基线；不清空任务、游标、订单或资金账本，不双开 writer。其他模块按独立提交回退。
