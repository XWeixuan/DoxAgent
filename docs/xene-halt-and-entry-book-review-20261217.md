# XENE停牌与ENTRY盘口超时复盘

调查于2026-12-17北京时间进行，对应语义/市场交易日2026-12-16。用户所述07:00–07:30与本案对应的是**美东12月16日07:00–07:30**，即北京时间12月16日20:00–20:30、UTC12:00–12:30。

## 结论

XENE当时处于消息停牌。IBKR历史TRADES及BID_ASK在07:00≤t<07:30均没有数据更新，07:30才恢复。Nasdaq官方RSS确认06:55停牌、07:25复牌报价阶段、07:30恢复成交，当前状态代码T3。TradingView没有这半小时成交记录，与两项独立证据一致。

执行器在07:02:58开始等待可用双边盘口，30秒后结束该意图；它没有持有任务等待到07:30复牌。实际attempt=0，没有真实委托，也未进入保证金预检。因此不能将本案归为限价挂单未成交、价格保护、保证金不足或“直到07:30服务器才恢复”。

## 执行时间线

Case：`case_ca4e979ac38749329df7e28791fb04c3`，来源globenewswire_massive，方向LONG，标题为“Xenon Announces Positive Topline Data from Phase 3 X-NOVA2 Trial of Azetukalner in Major Depressive Disorder”。

| 美东12月16日 | 事件 |
| --- | --- |
| 06:55:00 | Nasdaq记录停牌开始 |
| 07:00:00 | 源消息发布时间标记 |
| 07:02:27.235312 | 消息collected_at |
| 07:02:56.856223 | 意图释放/执行接收 |
| 07:02:57.120062 | 执行组入账 |
| 07:02:58.535500 | MAIN entry_book_started_at |
| 07:03:28.537665 | quote_failure：ENTRY_BOOK_TIMEOUT，diagnostic=QUOTE_MISSING/BUY |
| 07:03:28.540098 | HEDGE以MAIN_NOT_FILLED结束 |
| 07:25:00 | Nasdaq给出的ResumptionQuoteTime |
| 07:30:00 | Nasdaq给出的ResumptionTradeTime；IBKR首批历史成交和BID_ASK更新 |

MAIN entry_book_passed_at为空，MAIN/HEDGE均DONE/FAILED，组CLOSED，实际attempt 0。复牌不会自动复活这个已结束的意图。消息采集和决策有各自延迟，但即使更早完成，这一时段仍处于停牌；本案成交前的直接阻断是无可用盘口。

## IBKR历史tick原始核验

使用已有只读`IbkrTwsSession.historical_ticks`，独立clientId，执行配置实际端点。XENE SMART/USD、NASDAQ主交易所，conId **170553308**。`useRth=False`包含盘前，`ignoreSize=False`不忽略仅数量变化；时间使用明确UTC格式。底层placeOrder/cancelOrder被禁止，没有交易或WhatIf调用。

请求从UTC11:59:50开始向前取1000条，每次请求返回完整秒，允许超过1000条。两个响应都越过查询窗口终点，未因分页上限截断：

| 数据 | 返回条数 | 实际覆盖 | 美东07:00≤t<07:30条数 |
| --- | ---: | --- | ---: |
| TRADES | 1018 | 美东07:30:00–07:32:18 | **0** |
| BID_ASK | 1081 | 美东06:55:00–07:33:42 | **0** |

TRADES首条：07:30:00、NASDAQ、1453股@$46.10，special_conditions=` 5TX`，past_limit=true。此处past_limit本身不构成停牌标记，因为价格/数量均非零。

BID_ASK在06:55:00有Bid=0、Ask=0、两边size=0的记录，此后下一批更新在07:30:00，最初为Bid46.00/Ask52.00，随后Ask快速变化。零报价不能用作可交易定价；不能将这个零报价记录单独等同于具有明确halt flag的交易tick。

Nasdaq的07:25复牌报价阶段与连续成交恢复是不同时间；本次IBKR历史L1流未返回07:25–07:30报价更新，并不证明所有竞价渠道均无订单。07:30的首批报价也不保证当时即满足价差门槛或任何反事实订单必然成交。

## 当前机制为何错过复牌

已保存生产安装源码与SHA256。`Executor._entry_book_gate`从首次检查计时，最多30秒；要求双边报价有效、及时、非倒挂，且`(Ask−Bid)/中间价 <5%`。缺价/陈旧会继续观察，但到30秒调用`_book_timeout`并最终结束MAIN。

本案记录的是QUOTE_MISSING，未通过盘口检查。超时后HEDGE因主腿未成交而结束，组关闭。当前这条路径没有把“交易所停牌”区分为可等待复牌的业务状态。

如果业务上要参与消息停牌后的复牌，应单独明确停牌等待、复牌后重新判断交易时效、盘口和资金的规则；不能仅把30秒统一延长，或将旧意图在27分钟后无条件重放。本次没有修改规则或恢复旧意图。

## 外部交叉证据

- [Nasdaq官方停牌RSS](https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts)：原始XML已私有保存，XENE记录为HaltDate12/16/2026、HaltTime06:55、ReasonCodeT3、ResumptionQuoteTime07:25、ResumptionTradeTime07:30。
- [Nasdaq停牌页面](https://www.nasdaqtrader.com/trader.aspx?id=TradeHalts)说明时间为ET；[代码定义](https://www.nasdaqtrader.com/Trader.aspx?id=TradeHaltCodes)解释T3为消息及复牌时间已公布。
- [MarketBeat停牌列表](https://www.marketbeat.com/market-data/trading-halts/)也记录XENE于06:55因News Pending停牌、07:30恢复。
- [IBKR历史tick文档](https://www.interactivebrokers.com/docs/tws-api/doc/md/historical-ticks)说明完整秒可能超过1000条、useRth=0包含所有可用时段，以及专用停/复牌tick标记条件。

## 证据留存

本地可复查行情数据：`docs/evidence/xene-tick-review-20261217/trades.csv`、`bid-ask.csv`、`verified-summary.json`，不含账户凭据。CSV时间为UTC；复牌时刻为12:30:00UTC。

生产私有目录：`/data/runtime/acceptance/xene-tick-review-20261217/`，原始ledger、两页tick、contract、coverage、summary、Nasdaq RSS、源码证明及SHA256均权限600。DoxAgent插件本次连接失败，采用生产SQLite只读连接与现有IBKR只读行情接口核验。没有改动生产数据、配置、订单或持仓。
