# 2026-12-15 晚间三笔交易意图执行失败归因

北京时间 2026-12-15，只读排查。结论：**两笔直接失败是服务器重启后 LIVE IB Gateway API 未恢复；第三笔被前一活动组的防重准入挡下。证据不支持将这三笔失败时段归为服务器整体假死。** 本轮未修改配置/账本、重启服务或重放历史意图。

## 三笔逐项结果（北京时间）

| ticker / Case | 意图释放 | 执行结果 | 直接机制 |
| --- | --- | --- | --- |
| KOD / `5578d0532fa946bd9f8b8571bdd9d6aa` | 19:43:08.964155 | 19:45:27.742732 放弃 ENTRY | job 自身连接失败3次，最后错误 IBKR_HANDSHAKE_TIMEOUT，ENTRY_FAILURE_BUDGET_EXHAUSTED |
| ABSI / `2b39dd2342cd40179352fbd0ddd33248` | 20:00:31.554492 | 20:04:02.953225 放弃 ENTRY | 同样自身失败3次，最后错误 IBKR_HANDSHAKE_TIMEOUT，ENTRY_FAILURE_BUDGET_EXHAUSTED |
| ABSI / `0438860341564489b71949eb7b0c9237` | 20:04:01.839001 | 20:04:02.925025 入账即拒绝 | TICKER_ACTIVE_GROUP；前一 ABSI 组当时尚未完成终结 |

三笔均有 EXECUTION_ACCEPTED 的持久接收记录，但实际 `te_attempts` 数均为 **0**，没有券商真实下单。本组的对冲任务也没有开仓：前两组 MAIN_NOT_FILLED；第三组同样 TICKER_ACTIVE_GROUP。

第三笔 ABSI 的准入时间比前一笔 ENTRY 放弃时间早约28毫秒，因此确实命中了仍活动的旧组。不是前一笔已经完全关闭以后，系统依然无故把股票永久锁住；也不是第三笔自己发生了三次网关握手失败。保护性拒绝是其直接结果，网关不可用是造成前一组持续占用的上游背景。

## 服务器与 Gateway 的证据时间线

- 上一 boot 的 logind 于 **19:21:53** 记录 `Power key pressed short` / `Powering off...`，19:22:20 记录关机过程。当前 boot 于 **19:23:06–19:23:08** 开始。这里只能确认发生了关机/重新启动；不能单凭这些记录断言按键事件的操作者或重启前是否有假死。
- Message Bus、Delivery 容器在 UTC11:23:18（北京时间19:23:18）启动。失败窗口内仍有大量 Case 正常完成：KOD Case19:42:59建立、19:43:50完成；ABSI第一笔20:00:22建立、20:01:02完成；第二笔20:03:42建立、20:04:31完成，technical_status均OK。其他 MU/INTC/BE 等 Case 也持续产生并完成。
- LIVE socat relay 自 **19:24:17** 运行。它在 KOD 失败窗口记录 **19:43:12–19:45:49** 对 `127.0.0.1:4001` 的 `Connection refused`，在 ABSI 窗口记录 **20:00:29–20:03:57** 的同类拒绝。
- Gateway 当前 Java 进程启动时间为 **20:13:27**；relay 到 **20:16:06** 仍记录4001连接被拒绝。
- `te_events` 记录执行账户 client82 于 **20:17:06.202295** 恢复 CONNECTED，晚于上述三个意图的失败/拒绝时间。
- 19:35–20:10 的内核日志未见 OOM-kill、kernel panic、soft/hard lockup 或 hung task 标记。这是辅助负证据；主要依据是同一失败窗口内的实际 Case/执行器推进和 relay 明确错误。

## 故障层级与发生机制

实际连接链路为：`Executor → 172.17.0.1:7497 relay → 127.0.0.1:4001 Gateway API`。relay 在线、7497可接受连接，不代表 Gateway 的 API 已监听并可完成握手。

当4001无监听时，socat接受外侧连接后向后端连接被拒绝；执行器收不到 IB API 的 nextValidId / managedAccounts 握手完成信号，于是记录 `IBKR_HANDSHAKE_TIMEOUT`。这不是行情价差、整数股计划、账户资金或券商拒单：三组均未形成任何实际下单 attempt。

执行器通过账户共享退避继续工作，但每个 MAIN ENTRY 仍有自身3次故障的寿命预算。KOD与ABSI各自耗尽后永久放弃，避免在新闻失效后因网关突然恢复而追补历史开仓。ABSI第二个意图在前一个尚未终结时到达，被同ticker活动组保护直接拒绝，不排队等恢复后重放。

因此本次准确分类为：**主机重启后业务处理已恢复，但券商桌面/Gateway API 尚未恢复的交易依赖故障；外加一笔同ticker防重拒绝。** 不能说当时整个服务器仍假死，也不能把“服务器已恢复”当作交易执行依赖已就绪。

Gateway在20:13才启动，以及启动后到20:17之间为何尚不可用，仅凭当前取证不能细分为登录、认证、初始化或其他客户端内部步骤；能确定的是4001被拒绝及20:17握手恢复。不擅自将这些内部步骤写成已证实根因。

## 证据与边界

私有执行账本取证：`/data/runtime/acceptance/execution-failures-20261215/jobs.json`。

主机日志留痕：`/var/lib/doxagent/operator-audits/execution-failures-20261215/relay-window.log`、`executor-window.log`。当前容器的该历史窗口 executor 日志为空，可能已因后续容器更换而不在当前容器日志中；没有把日志缺失当作执行器当时未运行。job持久错误和系统relay日志提供了直接证据。

建议后续把主机存活、DoxAgent存活、Gateway API ready分别展示/告警，并检查重启后的Gateway启动与认证恢复流程。本轮没有变更失败预算、启动/登录方式，也没有清零失败任务或重新发送三笔历史交易。
