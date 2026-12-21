# ORKA 反向建仓事件根因排查

**后续处置：用户另行授权后，新 SHORT 组已于 2026-12-15 完成两腿人工平仓对账，CLOSED、归属均为0，两条退出锁永久标记 MANUALLY_CLOSED；可执行退出任务及未结委托均为0。下文“当前待处置风险”保留为排查时记录，已由文末结算消除。**

北京时间 2026-12-15。范围：只读核对券商、运行账本、Case、原结算证据及生产代码；未修改交易配置、账本、任务或持仓，未发送交易/撤单/WhatIf。生产私有取证目录：`/data/runtime/acceptance/orka-reverse-investigation-20261215/`。

## 结论

**证据不支持“原交易组的 15:30 EXIT 在人工平仓对账后卖空”。已确认的卖空来自后续独立消息生成的新 SHORT Case，实际成交为美东 12-14 16:51:35。** 原组 EXIT attempts=0，永久人工关闭锁仍在；新组委托属于 ENTRY，而不是原组 EXIT。

旧组 `trade:case_63e7d350780d4040b5f39bf7936d4249`；新组 `trade:case_e1011149b86d4801b9d3160509507857`。

## 券商和账本时间线

| 事件 | 美东 12-14 | 北京时间 | 证据 |
| --- | --- | --- | --- |
| 原 LONG 开仓 | 07:01:32 | 12-14 20:01:32 | BUY 14 @101.30，order162 |
| 用户人工平 LONG | 09:30:00 | 12-14 22:30:00 | SELL 14 @103.795，clientId0 |
| 原组人工对账完成 | 11:54:43 | 12-15 00:54:43 | management APPLIED，CLOSED，lot0，永久 MANUALLY_CLOSED 锁 |
| 对冲配置 revision2 生效 | 12:00:25 | 12-15 01:00:25 | hedge_enabled=true，TQQQ，倍率0.09；发生在原对账之后 |
| 原定自动退出 | 15:30:00 | 12-15 04:30:00 | 原组没有 EXIT attempt；独立券商返回的 ORKA 成交中无此时间的自动卖单 |
| 新增发消息发布时间 | 16:50:00 | 12-15 05:50:00 | ibkr_news：拟公开发行5亿美元普通股/预融资权证 |
| 新 SHORT 意图释放 | 16:51:29.080 | 12-15 05:51:29.080 | 新 Case，W3 SHORT，selection_id=null |
| 新 SHORT 主仓成交 | **16:51:35** | **12-15 05:51:35** | SELL14 @107.00，order175，permId1468002555 |
| 新对冲成交 | 16:51:43 | 12-15 05:51:43 | BUY3 TQQQ @44.68，order177 |

卖空 execId `0000e95f.6b2057b1.01.01`，orderRef `DA-3823ab4d3a9c27a54e812f81e106`，精确匹配新组 `:entry:00000000`。原组唯一 attempt 仍为早晨 BUY14 的 ENTRY，数量及委托身份没有被复用。

## 发生机制

1. 原 `MANUALLY_CLOSED` 锁按 **job_id/交易组** 生效。原组零归属份额、无未结委托后，不再占用“同账户同 ticker 活动组”名额。它不是 ticker 全局停交易标记。
2. ORKA 控制状态仍 RUNNING / LIVE_TRADING / new_intent_allowed=true，禁交易日期为空。原人工结算不改变这些字段；因此后续新消息仍能形成新意图。
3. 新消息是拟公开增发5亿美元，而原 LONG 消息是 ORKA-001 的52周临床数据。W1 判断新事实，W3 判断增发带来集中供给/稀释压力，输出 SHORT；其理由明确区分“新增融资事件”与“推翻早晨临床利好”。这不等于证明模型投资判断正确，只能证明实际交易决策来源。
4. 新 Case 的 `frozen_inputs.fast_lane` 不存在，来源为 **ibkr_news**，不属于 Fast Lane 四来源名单。本次卖空走普通 LIGHTWEIGHT/REALTIME 路径，不能归因为刚扩展的 Fast Lane 白名单绕过旧退出锁。
5. W3 的近48小时实际成交上下文确实包含原 LONG 的消息和判断，不是完全遗忘早晨交易。但这份上下文是研判信息，没有把人工平仓解释成“禁止后续反向交易”；其 items 只包含历史消息与 W3 判断，不包含 ticker 级人工停交易命令。
6. 新意图入账时旧组已关闭，`groups.active_executions / ticker_blocker` 不把完整关闭组当成活动占用，因此新组通过。新组随后通过现有报价、预算、WhatIf 和最终 ENTRY 守卫，实际卖空14股。
7. 相同增发新闻还生成另一 SHORT Case `case_8984a11d36f949e299fa150f0668a80a`，但它被 `TICKER_ACTIVE_GROUP` 拒绝，attempts=0；实际只有一个新卖空组。这是重复 Case 的治理线索，不是本次重复发出两张主仓单的证据。

“人工结束旧交易组”与“停止该 ticker 后续新开仓”是两个不同控制动作。若用户期望人工平仓后当天不再自动开仓，当前流程缺少将这一意图转换成 ticker 级禁入/暂停的约定和显式操作。上次回复只说明旧退出任务结束，没有充分说明后续新 Case 仍可交易，这一沟通边界需要纠正。不能据此反推旧 EXIT 锁失效。

## 旧任务显示为 FAILED 的次要问题

排查时原组 CLOSED、lot0、锁 resolution=MANUALLY_CLOSED、exit_summary DONE，但 te_jobs 原 EXIT 的原始 state 又显示 FAILED，reason 仍是 MANUALLY_CLOSED_BROKER_VERIFIED。

生产 `repository._rebuild_lots()` 对任何已有退出锁都先将 job.state 写回 FAILED，没有区分锁是否已经人工结清；`exit_guard.summary()` 则在人工关闭、lot0、无未结委托时展示 DONE。因此出现原始任务状态和汇总状态不一致。这可解释“状态又失败”的疑惑，但 **不会创建委托**：调度、Executor.step 与最终 mark_submitting 的锁检查仍有效，旧组实际 EXIT attempts=0。

相关代码：`trade_execution/management.py:241`、`groups.py:15`、`repository.py:840`、`repository.py:1344`、`exit_guard.py:65`、`v2_control/repository.py:60`、`persistent_runtime_v2/w3_v6.py:231`。生产 repository/groups/management/exit_guard 与本地审查版本的归一化 SHA 一致；生产 Executor 的锁入口也已独立检视并保存源码证据。

## 当前另一个待处置风险

只读券商核对发现用户已在北京时间 **12-15 20:23:22** BUY14 ORKA @109.50，随后 **20:23:59** SELL3 TQQQ @45.12（均 clientId0），两合约当前实际持仓均为0。这属于上述**新卖空组**的人工退出，不是先前已结清旧组的成交。

按原始成交与实际 USD 费用复算，新组两腿毛收益合计 -$33.68，四笔费用 $4.033749，净额 **-$37.713749**。本轮仅取证复算，未向策略账本入账。

但策略账本仍保留新组 ORKA SHORT14 / TQQQ LONG3，MAIN EXIT READY、HEDGE EXIT WAIT_MAIN，无人工关闭锁。新组计划退出为 **美东12-15 15:30 / 北京时间12-16 04:30**。如果不结清这次新的人工退出，未来自动 BUY ORKA / SELL TQQQ 可能在实际零仓位上重新建立反向仓位。这是当前具体、尚未处理的自动退出风险，应优先对新组另做持久保护、数量与费用对账、组级人工关闭核验。

建议分开处理：先结清这笔已人工平掉的新组；若业务要求人工平仓后禁止同 ticker 当日新开仓，再明确按现有暂停/禁交易日期做 ticker 级控制。不要以删除历史成交、将新空头归到旧 EXIT、仅加券商净仓为零判断等方式掩盖真实交易链路；独立组/个人持仓可能在同合约上净额抵消。

## 证据

`broker-readonly.json`：独立 LIVE 同步、真实成交/费用及订单；`ledger-cases.json`：两组账本、人工调整、控制状态与相关 Case；`mechanism-proof.json`：生产锁守卫源码、旧组可调度任务0、近48小时成交上下文。

原人工结算回执 SHA-256：`9c62e0d0c3749162cb4000beaf22e533e4382d1b8f196a0826a21251aaf235e2`，APPLIED 时间 UTC `2026-12-14T16:54:43.574137+00:00`。原结算证据未覆盖改写。原有资金账本/源码/配置均未因本轮调查修改。

## 用户授权后的新 SHORT 组结算

用户明确要求“继续对这笔新组完成对账，并永久结束其退出任务”。目标仅为 `trade:case_e1011149b86d4801b9d3160509507857`，没有重复操作此前已关闭的 LONG 组。

| 腿 | 入场 | 人工退出（北京时间12-15） | 进出场费用 | 净收益 |
| --- | --- | --- | ---: | ---: |
| ORKA SHORT | SELL14 @107.00 | 20:23:22 BUY14 @109.50 | $2.030943 | -$37.030943 |
| TQQQ LONG | BUY3 @44.68 | 20:23:59 SELL3 @45.12 | $2.002806 | -$0.682806 |
| 合计 | | | **$4.033749** | **-$37.713749** |

人工退出 execId 分别为 `0000e95f.6b211b60.01.01`、`0000e95f.6b211b88.01.01`。采用券商原始成交及真实 USD 费用，未估算佣金。

先以只读连接确认两合约零持仓、无相关活动订单并通过 dry-run；随后短暂停止唯一 Executor，在原 WriterLock 下保存定向备份并先保护两条 EXIT。使用原 `adjust_lot` 对两腿分别减14、减3，`manual_finance.attach` 归属人工成交经济账，再经 management `RESUME_FAILED_EXIT` / `MANUALLY_CLOSED` 核验永久结束退出任务。没有将人工成交插入自动成交表。

Executor 恢复后的独立验收：组 CLOSED、两 lot=0、两条锁均保留人工关闭标记；可执行 EXIT 数0、未结 attempts 数0，组已退出活动资金占用。原定美东12-15 15:30 / 北京时间12-16 04:30 的本组自动退出责任已结束。券商再查两合约为0且无相关活动订单，执行读取投影 CLOSED，收益读取投影 completed=true，净收益与表内一致。

其他组 execution/job/lot/adjustment 与本次结算前一致；全部自动 attempts/fills/capital events 未改；Executor running、RestartCount=0。没有发送交易、撤单或 WhatIf，没有代码/账户配置发布。本次只终结该组，不修改 ORKA 后续新意图准入权限。

生产结算私有目录：`/data/runtime/acceptance/manual-close-orka-short-20261215/`，含两阶段输入、券商只读核对、`before.json`、`settlement-verification.json`、`post-restart-verification.json`。本地操作留痕 `.tmp/orka_short_close_20261215/`，不可重复执行写入阶段。根目录 changelog 已追加。
