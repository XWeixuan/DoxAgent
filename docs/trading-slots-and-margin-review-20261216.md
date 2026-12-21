# 两个交易槽位与保证金判定复盘

2026-12-16，只读生产审计。延续ANNX调查，语义交易日为2026-12-15。北京时间发生区间跨12月15日和16日。未改动策略、配置、应用代码、持仓或订单；没有发出真实或WhatIf测试订单。

## 结论

两个槽位是最大同时活动ticker约束，不是保证金承诺。生产冻结配置为MARGIN、allocation_policy_version=3、budget_ticker_limit=2、单组MAIN上限$1,500。新组仍须通过独立策略预算、券商WhatIf，以及DoxAgent硬编码的20%策略额度安全垫。

账本全范围不是10个意图/仅ANNX成交，而是22个意图、2个成交组：RKLB和ANNX。Serving Read中的TRADE_INTENT、TRADE_EXECUTION计数与执行账本一致。“10”的具体页面、筛选或观察时间未提供，本次未复现该口径，不据此判断前端故障。

后续第二槽位未成交的主要原因是保证金预检，不是名额满。ANNX名义主仓约$1,500，其最后一次WhatIf新增初始保证金为$4,288.28。后续RKLB、KOD、PRAX均取得过策略预算并生成NOT_SENT attempt，之后被保证金检查结束。

## 当前生产保证金逻辑

核对已安装的`portfolio.margin_after`、`IbkrSession.what_if`、独立预算capacity，留存源码及hash。

1. 读取完整账户同步结果。AccountReady必须为true；NetLiquidation、AvailableFunds、LookAheadAvailableFunds必须存在且为USD，NetLiquidation必须大于0。账户不仅包含策略持仓，也包含个人持仓。
2. 独立预算事务检查同ticker活动组、最大同时ticker数、策略账本额度及MAIN $1,500上限。不会把BuyingPower当作策略本金。
3. 以真实拟发订单的conId、方向、数量、限价、时段参数调用IBKR WhatIf。设置`whatIf=True`，不是真实交易订单。
4. WhatIf明确拒绝或返回相关不足警告，则归因为INSUFFICIENT_MARGIN。201等券商错误可在返回有效预检结果前直接触发此分支。
5. 对有效WhatIf结果计算：

```text
ΔI = WhatIf.initial_margin_change
A  = AvailableFunds - ΔI
L  = LookAheadAvailableFunds - ΔI
B  = 0.20 × cycle.equity
通过条件：min(A, L) >= B
```

`cycle.equity`是真实策略额度，不是券商总净值、BuyingPower或每槽位额度。本次LIVE周期值$4,065.118280，B=$813.023656。

**20%是DoxAgent额外的硬编码门槛**，不是IBKR规定。常数位于`src/doxagent/trade_execution/portfolio.py`。当前Strategy配置没有对应可调参数。

此处扣的是WhatIf新增初始保证金，而非初始保证金总额；未发现这里把已有仓位的保证金再扣一遍。也没有将新增名义市值直接当作新增保证金。

`maintenance_margin_change`虽被读取，但不参与此门槛；BuyingPower、ExcessLiquidity、SMA同样不参与。检查也不重新估算WhatIf带来的EquityWithLoanValue变化，且对当前和前瞻可用资金都减同一个ΔI。是否在特定产品/时段造成额外误差，现有已保存预检字段不足以逐单重算。

安全垫检查不通过和券商真实不足都被归为INSUFFICIENT_MARGIN，原因展示没有区分。非瞬时资金不足会直接结束该ENTRY，不等稍后资金改善，也不自动缩小到可通过保证金检查的数量。

## 独立只读API当前资金快照

2026-12-16 **09:27:51北京时间**，用不同clientId连接执行组实际端点和预期LIVE账户，调用`reqAccountSummary`；筛选精确账户。显式禁止placeOrder/cancelOrder。以下是同次API快照，不能替代昨天时点的历史值：

| 字段 | USD |
| --- | ---: |
| NetLiquidation | 5,806.26 |
| EquityWithLoanValue | 5,794.22 |
| InitMarginReq / FullInitMarginReq | 5,045.04 |
| MaintMarginReq | 3,528.00 |
| AvailableFunds / LookAheadAvailableFunds | 749.18 |
| ExcessLiquidity | 2,278.26 |
| BuyingPower | 2,996.72 |
| SMA | 5,268.09 |
| TotalCashValue | 7,314.12 |

当前AvailableFunds准确满足$5,794.22−$5,045.04=$749.18；BuyingPower=$749.18×4=$2,996.72。这两个值不是额外两份独立资金。

将当前数据送入已安装的纯计算函数、假定ΔI=0，实际返回INSUFFICIENT_MARGIN，因为$749.18低于$813.02。这只验证计算逻辑，没有发出任何订单或WhatIf请求。该结果说明额外安全垫确实可能拦下券商仍能接受的部分订单，不能表述为“账户完全没有购买力”。

IBKR说明：AvailableFunds用于新开仓资金检查；BuyingPower显示的倍数基于特定保证金假设，不能普遍用于任何股票和卖空；ExcessLiquidity偏向维持现有持仓。参见[官方字段区别](https://www.interactivebrokers.com/support/faq/content/difference-between-available-funds-buying-49267121)和[Available Funds定义](https://www.interactivebrokers.com/support/faq/content/available-funds-273033990)。低价空仓不能套用普通股票25%保证金假设；本报告未反推出ANNX账户专属house margin公式。

## 历史关键证据

ANNX最后一次MAIN预检：UTC21:07:22.844993，新增初始保证金$4,288.28，预计AvailableFunds=$1,752.43；随后TQQQ HEDGE预检ΔI=0，预计剩余$1,748.86。账户此后保证金需求仍会随价格和券商规则变化。

下表为北京时间12月16日；初始保证金是券商警告中**新订单加入后的全账户要求**，不是新增量：

| 意图 | 时间 | 券商EquityWithLoanValue | 新订单后InitMargin | 结果 |
| --- | --- | ---: | ---: | --- |
| RKLB LONG / d82af5f6 | 05:11 | $5,601.20 | $6,122.34 | IBKR_201预检拒绝，真实单201未发送 |
| RKLB LONG / 9328837e | 05:12 | $5,718.36 | $5,783.43 | 预检202的201错误；真实单203未发送 |
| KOD SHORT / fedad878 | 06:51 | $5,597.71 | $9,754.57 | IBKR_201预检拒绝，真实单205未发送 |
| KOD SHORT / 59014fb4 | 06:51 | $5,597.70 | $9,838.66 | IBKR_201预检拒绝，真实单207未发送 |
| PRAX SHORT / d0e0d2ad | 07:30 | $5,779.81 | $8,765.33 | IBKR_201预检拒绝，真实单209未发送 |

RKLB第二笔顶层margin_decision最初只记了INSUFFICIENT_MARGIN，但随后te_events记录了其WhatIf请求202的券商201原文，因此不能只凭顶层字符串将此笔认定为纯安全垫误拦。

PRAX最后一次正式发单前的保存同步快照UTC23:30:47.528663显示AvailableFunds=$867.24，扣安全垫只剩$54.216344；持仓为ANNX -980、TQQQ +6，ORKA与RKLB均0。随后WhatIf明确拒绝，不能通过移除20%门槛就认定原4股订单会成交。

## 全日22个意图对账

| ticker | 意图数 | 结果拆分 |
| --- | ---: | --- |
| KOD | 5 | 盘前LONG握手失败1；盘后SHORT保证金不足2、同ticker防重2 |
| ABSI | 2 | 握手失败1、同ticker防重1 |
| RKLB | 4 | LONG成交1、保证金不足2、同ticker防重1 |
| ANNX | 4 | SHORT成交1、限价重试耗尽2、同ticker防重1 |
| PRAX | 7 | 双边盘口超时4、保证金不足1、同ticker防重2 |
| 合计 | 22 | 成交2、防重7、保证金不足5、盘口超时4、握手失败2、限价耗尽2 |

RKLB于北京时间12月16日03:22买入25股；其TQQQ对冲卖出19股。两腿分别在04:30退出成交，组已CLOSED。ANNX于05:07卖出980股及买入6股TQQQ，仍OPEN。不能将当前只有ANNX持仓理解为全日只有ANNX成交，也不能将MAIN和HEDGE当作两个ticker槽位。

KOD/ABSI盘前主腿均entry_failures=3、entry_last_error=IBKR_HANDSHAKE_TIMEOUT，均无实际attempt。PRAX四笔超时均有ENTRY_BOOK_TIMEOUT/QUOTE_MISSING回执；同期系统接入过复牌消息，但本报告不把行情缺失仅凭时间关系绝对归因为停牌。

## 处理建议

1. 将BROKER_MARGIN_REJECTED与STRATEGY_MARGIN_BUFFER_REJECTED分开留痕，保留资金原值、ΔI、E和B，避免全部显示“保证金不足”。
2. 若业务目标是不额外限制券商允许的开仓能力，应明确调整/配置化20%安全垫；这会改变风险策略，本次排查未修改。
3. 保存WhatIf的初始/维持保证金、EquityWithLoanValue的before/change/after，支持验证字段口径及动态变化。当前只保存change，失败路径的信息更少。
4. 若需要保证金约束下的缩量，应单独设计有界预检和最小有效仓位，不将“删除安全垫”当作能解决全部历史失败。

生产私有证据：`/data/runtime/acceptance/day-margin-review-20261216/`，包含day-ledger.json、executor-last-sync.json、serving-metrics.json、installed-logic.json、live-account-summary.json、arithmetic-and-session-proof.json。文件权限600。采集脚本：`.tmp/annx_execution_review_20261216/day_margin_review.py`。
