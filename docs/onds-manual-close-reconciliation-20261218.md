# ONDS / TNA人工平仓对账与永久退出

2026-12-18北京时间完成。交易组`trade:case_b269da56f99a46c0878c4c15da5e36cd`，语义日2026-12-17。原仓位ONDS LONG356、TNA SHORT18。

## 核实的成交与归属

精确匹配LIVE账户、conId、方向、数量、时间、execId、clientId=0及真实USD佣金。独立只读IBKR快照确认两合约持仓均0，无相关未完成委托。

| 腿 | 用户平仓成交 | 北京时间12月18日 | 实际佣金USD |
| --- | --- | --- | ---: |
| ONDS | SELL353@$4.19，exec00010358.6b24b5f7.01.01 | 20:04:26 | 1.796528 |
| ONDS | SELL3@$4.18，exec0000e95f.6b25130e.01.01 | 20:06:39 | 0.125667 |
| TNA | BUY18@$47.82，exec0001035c.6b24cdc6.01.01 | 20:05:37 | 1.000054 |

ONDS开仓356股均价$4.18，TNA开仓SELL18@$47.62；开仓实际佣金分别$1.781068、$1.017711。扣两端实际佣金后：

| 腿 | 毛收益USD | 两端佣金USD | 净收益USD |
| --- | ---: | ---: | ---: |
| ONDS | +3.530000 | 3.703263 | -0.173263 |
| TNA | -3.600000 | 2.017765 | -5.617765 |
| 本组总计 | -0.070000 | 5.721028 | **-5.791028** |

另外观察到20:06:39 SELL97 ONDS@$4.18（exec0000e95f.6b25130f.01.01，佣金$0.883243），20:07:04 BUY97@$4.19（exec0000e95f.6b251328.01.01，佣金$1.000291）的额外手动往返，净-$2.853534。该97股不属于原策略356股退出；没有混入本组数量、财务注记或净收益。对原356股仅关联353+3两个独立execId，各自采用券商实际佣金，没有把100股订单手续费虚拟均摊。

## 操作和最终验收

1. 仅停止单一Executor，取得WriterLock，备份记录，将本组两条EXIT持久锁止，恢复Executor。
2. 干跑核对三笔真实平仓成交、费用、唯一归属及独立最新券商零持仓。
3. 再次在单一WriterLock下通过`adjust_lot`、`manual_finance.attach`记录三笔人工成交，未插入自动策略成交。
4. 通过`RESUME_FAILED_EXIT`管理验证并设置`disposition=MANUALLY_CLOSED`，永久退役本组两条退出任务；没有恢复发单。
5. Executor恢复后复核：group=CLOSED，两腿数量0，四个jobs均DONE，两个EXIT闩锁保留且resolution=MANUALLY_CLOSED，可运行EXIT=0，未结attempt=0，CapitalLedger活动组中已移除本组。
6. Serving执行摘要CLOSED，收益页`revenue_record.completed=true`。其他交易组以及自动attempt/fill/capital_events均未改变；Executor为running。

原定退出时间为**2026-12-18 15:30美东 / 2026-12-19 04:30北京时间**。该组任务已永久结束，不会因原计划时间到达或lot重建而再次退出。保护只针对该组，不是禁止未来独立ONDS意图。

全程无broker下单、撤单或WhatIf调用。原始券商证据、干跑、备份、管理回执、最终快照和读模型验收位于生产私有目录`/data/runtime/acceptance/manual-close-onds-20261218/`，数据文件权限600；脚本位于`.tmp/onds_manual_close_20261218/`，具有严格前置条件，不应直接重跑。
