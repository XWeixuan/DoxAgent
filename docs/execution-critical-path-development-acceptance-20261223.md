# 交易执行关键路径二轮开发与验收

2026-12-23。**开发及生产发布完成，正确性回归通过；性能验收部分通过。** 生产版本与健康验收见[发布回执](execution-critical-path-production-release-20261223.md)。 本轮没有发出真实订单或 LIVE WhatIf。生产自然单的整体毫秒级目标尚不能宣布达成。

已按照[修订方案](executor-critical-path-round2-repair-plan-20261223.md)实现，并以用户最后指令替代原五秒规则：

- **行情统一判定。** 健康连续实时流中的有效未变盘口不再仅因价龄超过五秒失效或主动重订阅；准入、Condition 等待、最终取价、预算检查、WhatIf 后检查及共享行情退出监测统一遵循。原接收时间保持不变。发单前核对实际订阅代次、请求身份和当前盘口有效性，不能凭持久化标记放行；断线、1101/1102、错误、缺侧、pending、非实时和停牌仍受保护，价差及资金策略保留。必要刷新在原锁内重检，避免 Q2 竞态。重试保留同一流 owner、重新读取当前盘口，不沿用旧订单价格。
- **交付一次提交。** 同库标准 ExecutionIntake 将租约领取、接收、回执与完成合为一个短事务；配置解析及纯计算在锁外。删除同一原子事务内多余的 UNKNOWN 中间写入，保留 submitted 语义、旧回执对账、身份/租约栅栏与提交后通知。外部、自定义及跨库 adapter 继续原协议；意图释放事务保持独立。
- **准备按依赖汇合。** 主仓观察不等待整个对冲准备屏障；复用本次 writer/reader 合约结果，规则查询与盘口等待重叠。对冲可交易性、conId、参考价、规则仍在预留前齐备；临时任务和 owner 在 finally 收束。
- **WhatIf 事务收敛。** 正常批准、SHORT 降额、拒绝及状态竞争的既有决策与后续状态同事务落定；发单在 SUBMITTING 提交成功后发生，PREPARED 安全屏障保留。WhatIf 次数、价格/数量参数、保证金阈值和降额计算保持；不在预检后重定价。沿用原线程池与原始回报同步耐久路径，补齐现有显式 trace 的派工、请求、回调、提交边界。
- **账本与维护。** 账本投影所需关联字段，不增加资金缓存。非关键连接/健康元数据使用 50ms 写等待，busy 时保留旧回执并继续维护，其他错误上抛；原十秒心跳节奏、API 三十秒健康阈值及 AccountRecovery 驱动方式保留。

源码主要落在 [executor](../src/doxagent/trade_execution/executor.py)、[repository](../src/doxagent/trade_execution/repository.py)、[intake](../src/doxagent/trade_execution/intake.py)、[market_data](../src/doxagent/trade_execution/market_data.py)、data_session、strategy、capital、worker、ibkr_session、journal、trade_output、exit_strategy/market 和 w3_timing。本轮代码差异与源码/测试文件哈希见[范围差异](evidence/execution-critical-path-development-20261223/implementation-scoped.diff)、[清单](evidence/execution-critical-path-development-20261223/source-manifest.json)；已将生产所需依赖及本轮变更提交并同步 origin/main；保留工作树其余未提交变更。

Linux 断网整套回归 **372 项通过**；随后旧回执兼容相关 **39 项通过**，最终连续流重试相关 **70 项通过**；正式订单参数及 writer fuse 另 **1 项通过**，均无网络发单。最终新增文件含 32 个用例，覆盖原子回滚、租约/UNKNOWN、旧回执、旧报价复用、Q2、WhatIf 后断线/异常、SHORT 状态竞争、健康 busy/恢复及回调跨线程 trace。Windows 首次全套受 C 盘满影响，迁移 D 盘后通过，Unix 用例由 Linux 补齐；Linux 仅有既有 pytest-asyncio 配置提醒。见[整套结果](evidence/execution-critical-path-development-20261223/linux-regression.txt)、[最终专项](evidence/execution-critical-path-development-20261223/linux-stream-final.txt)。

性能 A/B 使用同一 Linux 镜像依赖、单 CPU 亲和、SQLite FULL、相同输入，每类各 **100 笔**；基线为开发前工作树快照。每次计时前回收上一份完整 Runtime 测试夹具的垃圾，计时期间 GC 仍启用。A/B 夹具无历史仓位，历史账本另做生产只读验证；竞争负载为持久化写入的 SQL 包络。终点为**模拟正式 submit 入口**，不是 sent_at、WhatIf 或真实网络发单；未改变业务时间字段。真实 released_at 在 record 入口与返回之间，因此 P1 报上下界。数值为 **P50 / P95，ms**。

| 指标 | 开发前 | 开发后 |
|---|---:|---:|
| 热路径 P1 下界：record 返回→模拟 submit | 66.9 / 80.4 | 53.9 / 64.9 |
| 热路径 P1 上界：record 入口→模拟 submit | 74.8 / 88.8 | 62.1 / 74.5 |
| P0：最终报价读取→模拟 submit | 22.0 / 26.9 | 19.4 / 25.7 |
| WhatIf 返回→模拟 submit | 10.0 / 14.2 | 7.6 / 10.9 |
| 本地交付 | 20.1 / 26.4 | 8.0 / 12.1 |
| 单次交付连续持锁（提交次数 4→1） | 3.0 / 5.9 | 4.8 / 8.6 |
| 32KiB 包络＋竞争写：意图就绪→模拟 submit | 78.5 / 109.8 | 61.9 / 77.6 |
| 同负载竞争写自身耗时 | 5.9 / 58.5 | 5.8 / 47.1 |

[基线样本](evidence/execution-critical-path-development-20261223/baseline-affinity.json)与[候选样本](evidence/execution-critical-path-development-20261223/candidate-affinity.json)保留最大值和全部失败边界。大包络下交付持锁 P95 6.7→8.7ms，竞争写最大 140.7→108.8ms；候选就绪→发单最大仍为 161.3ms，不能只报分位数。

最初只限 CPU 配额、反复创建/销毁完整服务夹具的[原始复跑](evidence/execution-critical-path-development-20261223/candidate-final.json)中，候选热路径 P1 上界 P95 达 **145.7ms**，交付持锁最大 **119.8ms**，比同轮基线更差；该结果没有删除。[GC 定向短窗](evidence/execution-critical-path-development-20261223/gc-diagnostic.json)捕获到关键路径内 generation-1 回收约 12.6–34.8ms，且会移动到不同阶段；上述规范热态对照用于分离夹具遗留回收，并绑定物理单核。没有修改生产 GC/CPU 配置，也没有证明所有原长尾均由 GC 或调度造成，不能据此宣布生产无回退。

另外两项整单对照各十笔：独立对冲资格/规则较慢、主行情 50ms 时，admit→模拟 submit 中位 **404→255ms**；行情 500ms、WhatIf 300ms 时，总耗时中位 **1030→908ms**，最大 **1062→941ms**，没有扣掉外部等待后冒充整体毫秒级。前一组候选首笔仍有 **1066ms** 冷启动样本，并伴随约 **809ms** 日历调用区间；完整保留，不将其认定为历史 ONDS 根因。见 [依赖对照](evidence/execution-critical-path-development-20261223/dependencies-candidate.json)。

生产只读账本快照含 **244 jobs / 144 attempts / 137 fills**，交替 A/B 十次，返回所有字段一致；中位 **15.3→8.1ms**，没有新增缓存或生产写入。见[账本结果](evidence/execution-critical-path-development-20261223/ledger-readonly-balanced.json)。

真实行情在 **15:47–15:49 UTC** 临时验证 ALM、BIOA、TQQQ，24 次/标的、共 72 次观察均有效。ALM/BIOA 分别有 4/18 次单侧超过五秒未更新，最大约 **20.0/50.7秒**，健康流仍可复用；全程仅最初 **3 个订阅、0 次重订阅**，结束即断开。此次是常规交易时段的候选机制验证，不能替代所有盘前盘后准确性证明；此前真实双路对照见[原测试](ibkr-resident-quote-validation-20261223.md)。见[本次结果](evidence/execution-critical-path-development-20261223/live-readonly.json)。

**验收边界：** 规范热态的 P95≤100ms、交付 P95≤20ms、预检尾段 P95≤20ms、交付连续持锁 P95≤10ms 已满足；P1 中位下界 **53.9ms** 仍高于方案 **50ms** 预算。配额压力原始尾部、完整 W3/EXIT/回报混合业务吞吐，以及生产自然单 P1/P0 尚未闭合。WhatIf 的真实外部耗时继续计入 P1/P0；ALM/ONDS 历史混合段仍不能唯一归因于线程池、回调或 IBKR。不能把本地优化数值相加，推算生产的 1.5 秒已经消失。本轮已发布 scheduler/delivery/executor；上线观察窗口尚无新自然交易样本，P1/P0 仍需在实际发布版本上用现有短窗 trace 验收。
