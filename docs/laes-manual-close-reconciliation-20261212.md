# LAES 人工平仓对账与退出保护

**最新状态（2026-12-13）：TQQQ 人工买回成交及真实费用已补齐，整组 CLOSED、两腿归属数量为 0、四项任务 DONE。两条永久人工关闭锁保留，自动退出责任已结束。最终结算见文末。**

北京时间 2026-12-12。用户要求核对当前 LAES 人工平仓、记录账务并避免原定美东 15:30 自动退出误下单。

目标组：`trade:case_0bfba3a8b9024932bab510fc20a6f342`。这是新交易组，不是 12 月 10 日已结清的历史组。

原计划退出为美东 **2026-12-11 15:30**，即北京时间 **2026-12-12 04:30**。

## 已完成

- 对账前 MAIN 为 LAES LONG 426 股，HEDGE 为 TQQQ SHORT 19 股；三张 ENTRY attempts 均已 SETTLED，无未结策略委托。
- 短暂停止唯一 Executor，在原 WriterLock 下保存账户交易账本定向备份，通过既有 FAILED EXIT 持久锁保护本组两条 EXIT。随后恢复原 Executor，未部署代码或变更账户配置。
- LAES 人工成交已由生产券商事件核实：`00010358.6b1b7402.01.01`，SELL 426 @ $3.35，UTC 2026-12-11 09:14:15（北京时间 17:14:15），clientId=0。真实 USD 退出费用 $2.160676。
- 经原 `adjust_lot` 清零 LAES 策略归属数量，再以 `manual_finance.attach` 归属上述真实人工成交及费用。未向自动成交表伪造外部订单。
- 主仓入场为 BUY 26 @ $3.50、BUY 400 @ $3.49，总成本 $1,487.00，入场费用 $2.131278；退出收入 $1,427.10，按策略账本精确计算主仓净额 **-$64.191954**。这是主仓金额，不是整组最终收益。

## 12 月 12 日待核对记录：TQQQ 人工买回证据（12 月 13 日已补齐）

独立只读 API 多次返回 LAES/TQQQ 当前均为 0，账户 AccountReady=true、同步及窗口内历史查询完成；但生产最近缓存只包含 TQQQ 原入场 SELL 1+18 @ $43.90，未找到本笔 BUY 19 的人工退出成交和费用。扩大历史及指定日期查询返回旧交易，也未补齐本笔证据。**零净仓位不能代替本组人工成交归属及经济账务证明。**

因此没有清零 TQQQ 的 19 股虚拟归属，没有虚构买回价格/费用，没有将整组标记为 CLOSED，也没有提交任何新买卖来代替用户人工操作。已询问用户是否同时手动平掉 TQQQ，以及大致成交时间或价格。

后续取得真实成交与 USD 费用后，继续核对是否有其他组共用该合约，再调整本组 TQQQ lot 并附加经济账务；两腿均核实清零后，使用既有 management `RESUME_FAILED_EXIT` / `MANUALLY_CLOSED` 验证流程结束任务，并永久保留人工关闭标记。不得复活旧 ENTRY、盲目重发 EXIT 或重复应用 LAES 调整。

## 最终保护验收（北京时间 00:17 左右）

- 两条 EXIT 持久锁均存在，任务状态 FAILED，原因 `USER_REPORTED_MANUAL_CLOSE_REVIEW`。
- 本组可被调度的 EXIT 数 **0**，未结 attempts **0**。锁同时被调度、任务推进及最终发单守卫检查，旧 15:30 任务不能据此再次下单。
- 读取投影 MAIN quantity=0；HEDGE quantity=-19、组 OPEN，准确保留待核对责任。未将未完成的整组结算显示为完成。
- 其他组的 execution/job/lot/adjustment 与定向备份逐记录比较一致；自动 fills、attempts、capital events 未改。
- Executor 恢复 running，RestartCount=0；专项维护及探测代码禁止 placeOrder/cancelOrder/WhatIf，没有发送交易或撤单。

## 留痕

生产私有目录：`/data/runtime/acceptance/manual-close-laes-20261212/`。包含 `hold-before.json`、`hold-result.json`、独立券商探测、`cached-fills.json`、`main-settlement-before.json`、`main-settlement-result.json`、`read-projection.json` 和 `verification.json`。

本地专项脚本：`.tmp/laes_manual_close_20261212/`。脚本是本次操作留痕，不可直接重复执行结算阶段。

操作中的备份初次查询触及过多历史数据，已在写入前中止并收窄为指定交易账本；一次 SSH 传输超时后已核实容器状态并重新传输。两次均未产生重复账务写入；实际应用的数量调整仅一条。

## 2026-12-13 补齐 TQQQ 并完成整组结算

用户补充 TQQQ 成交为北京时间 **12 月 11 日 23:57:50**、显示价格 $45.85。独立只读 LIVE API 已取得精确匹配的原始成交：

- execId：`0000d5d6.6b1c3f34.01.01`，clientId=0，BUY **19** 股 TQQQ，conId=72539702。
- 时间：UTC `2026-12-11T15:57:50+00:00`，与用户给出的北京时间相符。
- 原始成交价 **$45.848**，即界面四舍五入的 $45.85；结算采用原始精度，不按显示值改写。
- 券商真实 USD 退出费用 **$1.000057**；原入场 SELL 1+18 股均为 $43.90，入场费用合计 $1.456239。

| 腿 | 毛收益 | 进出场费用 | 净收益 |
| --- | ---: | ---: | ---: |
| LAES | -$59.900000 | $4.291954 | -$64.191954 |
| TQQQ | -$37.012000 | $2.456296 | -$39.468296 |
| 整组 | -$96.912000 | $6.748250 | **-$103.660250** |

先完成只读 dry-run，确认账户同步、窗口历史完整、两合约零持仓且无未结策略委托。随后短暂停止唯一 Executor，在原 WriterLock 下保存定向备份，通过原 `adjust_lot` 对 TQQQ 归属减 19，原 `manual_finance.attach` 归属真实买回成交与费用，再由组级 management 的 `RESUME_FAILED_EXIT` / `MANUALLY_CLOSED` 核验流程结束退出任务。没有重复应用已完成的 LAES 调整，没有向自动成交表插入外部成交。

恢复 Executor 后独立复核通过：

- 交易组 CLOSED，MAIN/HEDGE 两 lot 均为 0，两个 ENTRY 与两个 EXIT 均 DONE。
- 两条退出锁均保留 `resolution=MANUALLY_CLOSED`；可执行 EXIT 数 0、未结 attempts 数 0，组已退出活动资金占用。
- LIVE API 再查 LAES/TQQQ 均为 0；未发现相关活动订单。
- 读取执行投影 state=CLOSED，两腿 quantity=0；收益投影 completed=true，两腿真实成交、费用及净收益与上表一致。`exit_at` 保留原计划时间，实际成交时间在各腿 EXIT timeline。
- 其他组 execution/job/lot/adjustment、全部自动 attempts/fills/capital events 与结算前逐记录一致；原 LAES 结算未重复记账。
- Executor 恢复 running，RestartCount=0；本轮未发送买卖、撤单或 WhatIf，没有生产代码或配置发布。

生产补齐证据：`/data/runtime/acceptance/manual-close-laes-20261212/broker-followup-20261213.json`，SHA-256 `f369e1151b8d5c4806f06774606b900ee8b1e96b133cb7f74059eb4f45bd0f57`。

本轮私有备份与回执：`/data/runtime/acceptance/manual-close-laes-20261213/`，包括 `dry-run.json`、`before.json`、`verified-inputs.json`、`settlement-verification.json`、`post-restart-verification.json`、`read-projection.json`、`revenue-projection.json`。本地专项操作留痕：`.tmp/laes_manual_close_20261213/`，不可重复执行写入阶段。
