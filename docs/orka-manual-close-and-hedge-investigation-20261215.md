# ORKA 人工平仓结算与未创建对冲腿排查

北京时间 2026-12-15。用户要求为人工平仓 ORKA 对账、记录并排查没有对冲成交的原因。本次没有修改交易配置或发布生产代码。

目标组：`trade:case_63e7d350780d4040b5f39bf7936d4249`。

## 对账与退出

| 项目 | 已核实券商事实 |
| --- | --- |
| 开仓 | BUY 14 ORKA @ $101.30；北京时间 12-14 20:01:32 |
| 人工平仓 | SELL 14 @ $103.795；北京时间 12-14 22:30:00 |
| 开仓 execId | `0001506d.6b1fad60.01.01` |
| 人工退出 execId | `0001f951.6b1fd71b.01.01`，clientId=0 |
| 开仓费用 | $1.000042，真实 USD 费用 |
| 退出费用 | $1.029976，真实 USD 费用 |
| 毛收益 | $34.930000 |
| 总费用 | $2.030018 |
| 净收益 | **+$32.899982** |

人工成交与费用由生产保留的券商事件核实；独立只读 LIVE API 确认 ORKA 当前零持仓、账户及窗口内历史同步完成、无该合约活动订单。先通过 dry-run，再短暂停止唯一 Executor，在原 WriterLock 下保存定向备份、通过持久 FAILED EXIT 锁保护旧退出任务。使用原 `adjust_lot` 清零归属数量，`manual_finance.attach` 归属真实成交/费用，最后用组级 management `RESUME_FAILED_EXIT` / `MANUALLY_CLOSED` 完成核验。

恢复后的验收：

- 组 CLOSED，ORKA lot=0；ENTRY、EXIT 均 DONE。
- 退出锁永久保留 `resolution=MANUALLY_CLOSED`；本组 EXIT attempts=0，无未结委托，不再占用活动资金组。
- 原计划美东 12-14 15:30（北京时间 **12-15 04:30**）的旧退出义务已结束。
- 执行读取投影 CLOSED，收益投影 completed=true、qty=0、realized=32.899982，实际退出时间在 EXIT timeline。
- 其他组 execution/job/lot/adjustment，以及全部自动 attempts/fills/capital events 与本次结算前一致。没有将外部成交伪装成自动成交。
- Executor 恢复 running，RestartCount=0；专项连接禁止交易、撤单及 WhatIf，本次未发送上述命令。

## 对冲原因与发生机制

**确定原因：交易释放时，ORKA 生效且冻结的交易配置关闭了对冲，系统没有创建对冲腿。** 未发现对冲委托成交失败、对冲整数股无解或对冲保证金拒绝；本组没有进入这些对冲执行分支。

关键配置：`hedge_enabled=false`、`margin_index_etf=null`、`hedge_ratio=1`。倍率 1 是保留配置值，开关关闭时不会自动产生 1:1 对冲。

配置证据时间线（北京时间）：

1. **12-11 06:00:18.898099**：desired revision=1 保存，actor=`operator`，对冲为 false、ETF 未设置。
2. **12-11 06:00:19.212336**：执行器将该 revision 应用为 active。
3. **12-14 20:01:24.903127**：正式释放本笔意图，冻结配置 revision `4acfc0f53a14a22e8164be352971cb73c099ea354e1b2a94fc49c5e663cbfc4e`，仍为上述关闭配置。
4. **12-14 20:01:25.227286**：执行组入账，资产映射只生成 ORKA BUY MAIN；仅生成 MAIN ENTRY。实际 HEDGE jobs=0、HEDGE attempts=0。
5. **12-14 20:01:32**：MAIN 成交；因不存在 HEDGE ENTRY，不会触发 `WAIT_MAIN → READY` 的对冲后续链路。

当前生产安装版纯函数 `assets()` 使用冻结配置复算，也只返回 MAIN，与实际账本一致。

相关机制：

- `trade_output.py` 正式释放时冻结生效 `trading_config` 及配置 revision；`groups.initialize_execution()` 读取意图中的冻结配置。
- `planning.assets()` 先创建 MAIN，仅在 `hedge_enabled` 为 true 时添加 HEDGE。MARGIN 对冲开启后才要求 `margin_index_etf`；关闭时 ETF 为 null 是合法配置。
- `repository.admit()` 仅遍历已生成 legs 创建 ENTRY jobs。因此本次没有 HEDGE 任务、报价、WhatIf 或订单。
- `TradingConfig` 的默认对冲开关也是 false。前端“开启对冲”开关与 ETF 是 ticker 独立配置，LIVE_TRADING 模式不自动开启它；其他 ticker 的 ETF 设置不会自动继承。
- 组中虽然存在 `hedge_hard_cap_usd=2250`，它只是统一 MARGIN 预算字段，不表示对冲已开启。本组实际 `hedge_grant_usd=0`，legs 仅 MAIN。

现有记录能证明 revision=1 由 `operator` 保存并生效；不能仅凭此字段断定当时具体由哪位人员、哪个会话操作，或是有意关闭还是保留默认值。当前 desired/active 仍关闭对冲、无配置应用错误。本次按用户要求只排查，未代选 ETF、倍率或开启对冲，也未为已平仓旧组补建对冲单。后续如调整，应使用 ticker 交易配置，对新的有效交易意图生效。

## 留痕

生产私有目录 `/data/runtime/acceptance/manual-close-orka-20261215/`：`inputs-dry.json`、`broker-dry.json`、`inputs-apply.json`、`before.json`、`broker-apply.json`、`settlement-verification.json`、`post-restart-verification.json`、`hedge-root-cause.json`。

本地操作脚本 `.tmp/orka_manual_close_20261215/` 仅为专项操作留痕，不重复执行结算阶段。根目录 changelog 已追加本次操作记录。
