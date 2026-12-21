# ANNX人工平仓对账与自动退出保护

2026-12-17北京时间执行。交易组：`trade:case_1b353afcd5e842d584407faacbee3d93`，原ANNX SHORT980及TQQQ LONG6。

## 最终状态：整组已结清

用户随后确认TQQQ已平仓，独立只读IBKR快照核实ANNX与TQQQ均0股、相关未完成委托0。

TQQQ人工SELL6，实际均价**$44.433**，北京时间2026-12-17 **01:57:14**，execId `0000e95f.6b22d220.01.01`，实际USD佣金**$1.00551**，clientId=0。与本组唯一LONG6归属逐项匹配后，通过`adjust_lot`、`manual_finance.attach`完成数量与财务对账。

| 腿 | 扣除两端实际佣金后净收益USD |
| --- | ---: |
| ANNX MAIN | -0.037575 |
| TQQQ HEDGE | +5.332472 |
| 整组 | **+5.294897** |

管理验证使用`RESUME_FAILED_EXIT`及`disposition=MANUALLY_CLOSED`完成永久退役，未恢复下单。验收：组CLOSED，两腿数量0，四个jobs均DONE，两个EXIT闩锁仍保留且resolution=MANUALLY_CLOSED，未结attempt及可运行EXIT为0。该组已从CapitalLedger活动占用中释放。Executor恢复running，自动attempt/fill及capital_events不变，其他交易组不变。

Serving Read已核实execution_group=CLOSED、MAIN/HEDGE数量0；realized_pnl两腿均为非暂估，分别与上表相符；revenue_record.completed=true。

新增证据：`broker-after-tqqq-close.json`、`final-dry-run.json`、`final-before.json`、`final-inputs.json`、`final-settlement-verification.json`、`final-read-revenue-verification.json`，均在下述生产私有目录。整个操作没有broker订单/撤单/WhatIf调用。

## 第一阶段已完成

- 独立只读IBKR连接核实ANNX持仓0、TQQQ持仓6，无相关未完成券商委托；策略账本只有本组拥有这6股TQQQ，无归属混用。
- 两条EXIT任务在单一Executor停止期间、WriterLock内写入FAILED，并保留两个`execution_exit_locks`永久闩锁。恢复Executor后再次验证两条EXIT均FAILED，可运行退出任务0、未结attempt 0。
- 原定退出为2026-12-16 15:30美东，即2026-12-17 04:30北京时间。锁止针对该组MAIN/HEDGE任务，不禁用未来独立ANNX交易意图。
- 从生产券商回报缓存`te_events:90670`核实人工买回ANNX：980股×$1.56，UTC2026-12-16 14:30:21，即北京时间12-16 22:30:21。execId为`0002e927.6b222756.01.01`，clientId=0。账户、conId436368245、方向和数量均与本组SHORT980匹配。
- 实际平仓USD佣金$4.90294已存在`execution_fees`。通过`adjust_lot`和`manual_finance.attach`记录真实人工成交；MAIN归属数量980→0，没有伪造自动成交。
- MAIN开仓/平仓价差毛收益$9.80，计入本账本两端实际佣金后净收益**-$0.037575**。券商fee消息内自带的realized_pnl不是本报告策略净收益的计算依据。
- 修改前后比对：其他交易组不变，自动attempt/fill及capital_events不变。Executor恢复为running。

## 第一阶段待办记录（现已完成）

第一阶段结束时TQQQ仍LONG6，未代用户发送卖单。随后用户自行平仓，本报告顶部记录最终核验结果。本次所有broker submit/cancel/what_if及底层placeOrder/cancelOrder均被禁止，没有发出交易订单或预检订单。

最后读取的实时盘口为北京时间2026-12-17 **01:54:31**，Bid $44.51 / Ask $44.52，market_data_type=1。可供用户参考的限价单参数为SELL6 TQQQ、LMT、DAY、$44.51；价格仅对应上述快照，提交时需核对最新盘口。没有将此报价或拟定参数记为成交。

第一阶段组为OPEN：ANNX归属0、TQQQ归属6。两条EXIT当时持续锁止，未提前声明财务结清。本次已在核实TQQQ实际成交和佣金后完成HEDGE结清及整组永久收尾。

## 证据与限制

生产私有目录：`/data/runtime/acceptance/manual-close-annx-20261217/`，数据文件权限600，包括broker-before.json、broker-specific-dates.json、main-cached-proof.json、hold-before/result.json、broker-main-verified.json、main-dry-run.json、main-before.json、main-settlement-result.json、broker-after-main.json。

本次独立reqExecutions即使使用lastNDays或specificDates仍只返回部分较早成交，不能将history_complete理解为所需历史一定齐全。ANNX人工平仓证据来自既有生产券商缓存及实际佣金，并以独立最新零持仓交叉核实；未依靠“持仓零”推测价格、佣金或成交时间。

操作脚本位于`.tmp/annx_manual_close_20261217/`，含严格前置条件与专用证据；不是可直接重跑的通用工具。
