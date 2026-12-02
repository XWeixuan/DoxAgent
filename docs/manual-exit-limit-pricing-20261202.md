# 人工提前退出的组级限价参数

人工平仓继续使用 `trade_execution.management.submit()` / `group-exit`，由现有 Writer、Executor 完成主仓后对冲、撤单确认、剩余数量重试、成交与费用收益入账。不直接提交独立 IBKR 订单、不修改策略 lot。

`EARLY_EXIT` 可选增加 `exit_pricing`：

- `{"mode":"MIDPOINT"}`：使用最新有效双边报价的中间价；SELL 向上、BUY 向下按最小价位取整。
- `{"mode":"OFFSET","offset":"0.001"}`：SELL 使用最新 Bid × (1−offset)，BUY 使用最新 Ask × (1+offset)。offset 为小数比例，0.001 表示 0.1%，接受 0 至 0.005。自定义模式同样向保守方向取整，不因 tick 向更激进方向突破指定偏移。
- 不传参数：原有 ±0.5% 默认价格和取整方式不变。只支持限价；不是市价接口，也不会扩大到全局默认定价。

CLI 示例（必须先确认真实账户、组 ID、剩余 lot、未结委托及 FAILED EXIT 锁）：

```powershell
python -m doxagent.trade_execution.cli --db <runtime-db> group-exit --execution <group-id> --account <account> --request-id <unique-id> --actor <operator> --reason <reason> --price-mode MIDPOINT
python -m doxagent.trade_execution.cli --db <runtime-db> group-exit --execution <group-id> --account <account> --request-id <unique-id> --actor <operator> --reason <reason> --price-mode OFFSET --price-offset 0.001
```

同一 request_id 与同一请求内容幂等。参数在组第一次退出前保存到现有 execution JSON；两腿及其后续重试使用相同模式，每张新单按最新报价计算，重启后保留。其他组、ENTRY、资金模型和 FAILED EXIT 受控恢复机制保持不变。已开始退出后拒绝通过另一申请变更价格策略，避免未明订单与新定价交错。已清零组不会因新参数重新开仓。

缺失/过期/交叉双边报价时中间价模式进入现有非终态 WAIT_QUOTE，不降级到 ±0.5%，不消耗执行失败次数；OFFSET 仅要求交易方向的有效报价。无新增常规行情请求、服务、表或订单状态。沿用现有等待、撤单与不限次数 EXIT 重试，因此中间价不能保证立刻成交，买卖价可能随市场变化。

发布仅覆盖当前已验收执行器镜像中的 management.py、strategy.py、executor.py、cli.py。必须在未结策略委托为零时受控切换，核对文件哈希和执行器心跳，不包含另一个主仓/对冲预算 v3 开发分支。已有中间价退出义务存续时不能退回不识别该参数的旧执行器。

验收：默认价格回归、双向中间价及偏移取整、无效参数拒绝、报价暂缺恢复、请求幂等、FAILED 锁、已开始退出拒绝改价、MAIN→HEDGE 顺序、其他组隔离、真实成交/费用账本沿用原链路。
