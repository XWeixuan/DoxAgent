# 交易执行模块行情恢复：开发、发布与验收报告

开发与发布：2026-12-12；补充自然故障复核：2026-12-13。正文时间均为北京时间，原始证据中的 `Z` 时间为 UTC。

## 1. 结果

修复已部署到生产 executor，最终运行提交为 `f62fc3255ecf2a08961f6d568df23ffc4bd602a4`。行情使用 LIVE 单路由，订单 writer 仍使用 clientId **82**。生产镜像为：

```text
sha256:66ede48208c4cd332b4904e97ecb6715c9c7091589754783bb055ddc9c92781c
```

已完成隔离交易执行回归、真实 LIVE 只读连接验收及发布后复核。最终选定回归 **197 项通过、1 项排除**；排除项已在修改前代码上复现，详见第 6 节，不能视为全量测试全部通过。

发布后还观察到两次自然恢复：真实 `1100 → 1102` 保持原 socket 身份恢复；23:45 的真实 socket 中断后自动换代恢复。至 12 月 13 日 11:07 复核时，容器仍为上述镜像，RestartCount=0，订单 writer 状态为 CONNECTED。

## 2. 修复针对的原始故障

HIMS 原 case `case_1f5cb1a40d5a4189ad0aebbe739ccc8e` 的失败链条是：只读行情会话在后端异常后一直失效，直到交易意图到达才重连；本地关闭后立即复用旧 clientId，Gateway 尚未释放旧身份，新连接收到 326；握手仍消耗等待时间；随后尝试已不可用的 PAPER，再由行情源级 60 秒冷却阻断整个 30 秒盘口观察窗口。最终只剩 `ENTRY_BOOK_TIMEOUT`，未提交主仓或对冲订单。

本次沿用此前已确认的根因结论，修复连接生命周期、恢复触发和故障传播机制。不是通过放宽盘口风控、延长窗口或重放原 case 处理问题。

## 3. 七项调整的实现

| 要求 | 已实现机制 |
| --- | --- |
| 主动恢复行情连接 | 复用 worker 现有 connections 维护 lane；没有新意图、没有活跃 job 时，也从已注册 LIVE profile 建立并维护行情连接。订单与行情维护在同一个单飞 lane 内并发等待完成，慢订单握手不会串行阻塞行情恢复。正常状态仅检查本地连接状态，不发送周期性健康探测请求。 |
| 只读 clientId 生命周期 | 新增只读 `ReadOnlyDataSession`。每次新建 socket 分配新的 clientId；进程内不复用，随机起点降低跨进程冲突概率。连接锁保证并发单飞；明确握手错误唤醒等待，避免 326 后继续等待完整超时。订单 writer 身份管理不使用此分配器。 |
| 移除 PAPER 备用路径 | 执行器不再使用通用多源回退路由器；按注册的 LIVE profile 匹配唯一执行行情端点。生产 executor 的 `IBKR_DATA_SOURCES_JSON` 只保留 `live-data`。LIVE 未注册或连接失败会保留具体故障，不转向 PAPER。 |
| 恢复与冷却范围 | 本地连接失败间隔为 1/2/5/10 秒，上限 10 秒；每次维护只做一次连接尝试。移除整个行情源的 60 秒冷却。缺失、过期或临时请求异常只刷新对应合约；明确合约/权限拒绝按合约暂存 10 秒，最多 128 项，不影响其他 ticker。 |
| 对齐调用需求 | 单边定价只检查实际买卖方向。首次非 RTH ENTRY/HEDGE 盘口准入和手动 MIDPOINT EXIT 按双边要求判断；盘口风险仍由原策略处理。缺少另一边报价不会阻断仅需单边的定价。 |
| 审查其他执行路径 | 修复行情异常进入订单账户级恢复，以及 EXIT 因三次行情异常被永久终止的问题。行情故障延后本 job，不改变 writer 账户恢复；已有未决订单保持 RECONCILE_REQUIRED，不新建替代订单。回归覆盖主仓成交后的 HEDGE 恢复、EXIT、部分成交及未知提交结果的重启对账。 |
| 最小诊断 | 保留行情源、连接代次、IB 错误码及具体失败类别；连接状态变化写现有 stderr 日志，最终盘口失败写 job 的 `entry_book_diagnostic` 和一次 `quote_failure` 事件。没有新增逐 tick 持久化或高频健康记录。 |

### 3.1 后端断线与本地 socket 的区别

| 状态 | 处理 |
| --- | --- |
| 1100：IB 后端失联 | 保留本地 socket，停用并清空缓存报价内容，唤醒正在等待的只读请求；等待 Gateway 后端恢复通知，不反复重建连接。 |
| 1101：恢复但数据丢失 | 沿用原 socket，废弃旧请求 ID，在维护循环中恢复仍有 owner 的订阅。 |
| 1102：恢复且数据保留 | 沿用原 socket 和订阅，不立即全面重订阅；恢复前缓存不重新视为新报价，等待新的报价回调。若个别安静合约仍缺失或过期，按合约等待上限后刷新初始快照。 |
| 本地 socket 断开、504/1300 等 | 隔离旧 app 的全部适配器回调，断开并等待旧线程退出；新 socket 使用新代次 ID，然后恢复仍有 owner 的订阅。 |

旧 socket 回调不能写入新报价、合约请求结果或账户握手缓存。订阅按 owner 共享，最后一个 owner 释放时取消；最终 close 清理订阅与线程，维护循环不能重新打开已关闭会话。

官方状态语义参考：[IBKR Error Codes](https://www.interactivebrokers.com/docs/tws-api/doc/error/codes)。

### 3.2 时效与订单安全边界

保留首次非 RTH 盘口观察 30 秒、双边价差严格小于 5%、报价新鲜度默认 5 秒、订单等待默认 5 秒、ENTRY 最多三次订单机会、300 秒排队上限及原始意图到期约束。恢复连接不会重新开始盘口窗口，也不会延长意图有效期。

行情异常不消耗订单 writer 的账户连接失败预算；ENTRY 仍由原始时效约束终止。行情恢复不能绕过提交屏障、订单未知状态对账、部分成交后续义务或退出锁。没有更改 WriterLock、订单 clientId、订单归属和成交对账机制。

保留业务终态码 `ENTRY_BOOK_TIMEOUT`，同时区分 `LIVE_DATA_SOURCE_UNREGISTERED`、`MARKET_DATA_BACKEND_DOWN`、`MARKET_DATA_SOCKET_LOST`、握手失败/超时、`QUOTE_REQUEST_REJECTED`、`QUOTE_MISSING`、`QUOTE_STALE`、`QUOTE_NOT_REALTIME` 及 `ENTRY_BOOK_RISK_REJECTED`。

## 4. 代码与发布范围

主要提交：

- `21ae648ca7bc8861fa5bfb6e63566fbb7a7f8fba`：连接代次、主动恢复、LIVE 单路由、故障隔离及执行回归。
- `f62fc3255ecf2a08961f6d568df23ffc4bd602a4`：发布后二次调试，修复默认 WARNING 等级屏蔽连接状态 INFO 日志的问题；只提高低频行情会话日志等级，没有开启 ibapi 逐请求或逐 tick 日志。

生产覆盖五个文件：`data_session.py`、`market_data.py`、`executor.py`、`worker.py`、`ibkr_session.py`。其中通用 `IbkrSession` 仅抽取已连接时的订阅辅助方法，使只读连接在持有回调隔离锁时不递归重连；writer 的连接和订单方法保持原行为。

新增 `scripts/ops/quote_recovery_release.py`，通过既有 canonical component release owner 构建、核对基线、等待未决订单清空并切换 executor。最终容器启动于 **12 月 12 日 00:49:08**。已核对五个运行文件与发布 manifest 的 SHA-256 全部一致，发布前后只有 executor 的组件镜像发生变化。

发布前后及后续复核的聚合账本计数均为：订单尝试 189、成交记录 159、未决尝试 0；job 状态为 DONE 263、FAILED 4。没有因本次验收增加真实订单尝试或成交。这些是聚合计数核对，不替代逐订单账务审计。本轮没有处理 LAES 手动平仓、账务归属或 TQQQ 残仓。

源码保存在隔离工作树 `C:/Users/谢炜玄/.codex/worktrees/quote-recovery/DoxAgent`，分支 `codex/quote-recovery-20261212`。主工作区的既有 W3 修改、删除、skip-worktree 和其他会话的 changelog 修改未被覆盖。代码变更已在该分支的 changelog 留痕。

发布时本机和服务器的 GitHub HTTPS 凭据均不可用，GitHub 推送未完成，分支未合并 main。精确 Git 提交已通过 bundle 导入现有服务器仓库，并已用于上述生产发布；没有以此为由重建仓库或修改主工作区。

## 5. 真实只读验收

使用已发布镜像、独立 LIVE 数据 client，对 HIMS、TQQQ、AAPL 进行验证。测试屏蔽下单、撤单及订单账户请求方法；只断开测试自身 socket，不停止共享 Gateway，不断开生产 writer，不提交订单或 WhatIf。

| 项目 | 结果 |
| --- | --- |
| 三合约初始双边报价 | 通过，订阅后约 1.004 秒就绪。 |
| 1000 次缓存观察 | 平均 0.0206 毫秒，P95 0.0279 毫秒；额外订阅数 0。该数字为本次样本，不作为行情服务延迟承诺。 |
| 注入 1100 → 1102，恢复真实报价 | 保持 socket 和代次；约 5.626 秒报价就绪。包含安静合约等待 5 秒后的一次局部刷新，不是连接恢复耗时。 |
| 注入 1101，真实重订阅 | 同 socket 恢复三合约订阅，约 1.157 秒报价就绪。注入前只取消测试自己的请求，模拟数据丢失。 |
| 三次真实 socket 断开及并发恢复 | clientId 连续换代且不重复；从断开至连接和三合约报价恢复，总耗时分别为 0.670、0.707、1.303 秒。 |
| 旧回调、多个 owner、只读写入屏障 | 全部通过；旧 app 不能污染新缓存，释放一个 owner 不取消其他 owner 的订阅。 |
| 真实订单请求与资源释放 | 订单请求 0；测试结束无线程或订阅资源遗留。临时私有 profile 文件已删除。 |

以上通知注入不是人为切断 IB 后端的实测。发布后另外取得了真实自然故障证据，见下一节。

### 5.1 发布后的自然故障恢复

**真实 IB 后端断线：**

- 12 月 12 日 **13:48:26.839** 收到 1100，clientId=`1057005420`，generation=1。
- **13:49:36.005** 收到 1102，恢复 CONNECTED，clientId 与 generation 均未改变。
- 因而可确认后端失联期间没有进行不必要的 socket 重建。约 69.17 秒是这次实际后端不可用区间，不能解释为允许 ENTRY 延长窗口等待。

**真实 API socket 中断：**

- 同日 **23:45:01.116** 记录 SOCKET_LOST。
- **23:45:06.396**：新 clientId=`1057005421` 握手超时。
- **23:45:12.550**：下一 clientId=`1057005422` 握手超时。
- **23:45:20.174**：clientId=`1057005423`、generation=4 恢复 CONNECTED，距中断约 **19.06 秒**。

这证明在服务暂时未准备好时，维护循环会有界重试并最终自主恢复；该段日志未出现 326，也没有 PAPER 回退。中断时间与用户设置的 23:45 自动 restart 时段吻合；本轮没有另外导出 Gateway 重启日志，因此只确认实际 socket 中断及自动恢复，不进一步断言其触发源。

12 月 13 日 11:07 的复核仍为同一发布镜像，容器没有重启，writer 最新状态 CONNECTED。没有要求用户重新登录。

## 6. 回归结果与独立遗留项

最终固定版本回归：**197 passed, 1 deselected**，耗时 59.71 秒。覆盖 ENTRY 准入/超时/过期、HEDGE 主仓成交后行情失败再恢复、EXIT 连续行情故障、部分成交、未决订单身份、崩溃重启、未知提交结果、账户恢复、worker lane 隔离、资金与组合执行。新增文件及重写行情模块的 Ruff 检查、Git diff 检查通过。

完整运行曾得到 197 通过、1 失败。失败项为：

```text
test_trade_worker_robustness.py::test_real_sqlite_write_lock_defers_without_consuming_broker_failures
```

它要求真实 SQLite 写锁下小于 2 秒返回，实际出现约 32 秒等待。随后在相同生产基础镜像上替换为修改前的执行代码复测，该项同样失败（测试总耗时 33.44 秒），故最终选定回归单独排除此项，并保留基线失败证据。不能将它列为本轮修复成功或宣称所有测试通过。

12 月 13 日追加复核还观察到配置维护 lane 的间歇性 `sqlite3.OperationalError: database is locked`，栈位于 `configuration.apply → BEGIN IMMEDIATE`；提取的观察区间中有 49 条 configuration deferred 记录。连接 lane 独立运行，期间已有上述自然连接恢复成功记录。此次没有修改 configuration 或 journal，也没有证据把生产配置锁竞争与该测试失败断言为同一个根因。这是需要单独排查的存储/配置维护遗留项，不能被“行情已修复”掩盖。

## 7. 证据索引

证据均位于 [evidence/quote-recovery-20261212](evidence/quote-recovery-20261212/)，未包含账户 profile、密码、令牌或私有发布环境：

| 文件 | 用途 |
| --- | --- |
| [final-tests.txt](evidence/quote-recovery-20261212/final-tests.txt) | 最终 197 项回归结果及排除项数量。 |
| [baseline-test.txt](evidence/quote-recovery-20261212/baseline-test.txt) | 修改前执行代码的锁等待测试失败复现。 |
| [final-real-smoke.txt](evidence/quote-recovery-20261212/final-real-smoke.txt) | 已发布镜像真实只读验收的全部结果、连接 ID、延迟和零订单请求。 |
| [natural-recovery.log](evidence/quote-recovery-20261212/natural-recovery.log) | 带 UTC 时间戳的生产自然 1100/1102 和 socket 换代恢复日志。 |
| [release-receipt.json](evidence/quote-recovery-20261212/release-receipt.json) | 精确发布提交与镜像。 |
| [release-verification.json](evidence/quote-recovery-20261212/release-verification.json) | 五个文件 SHA 核对、组件变化范围、LIVE 单路由与 writer 状态。 |
| [before-state.json](evidence/quote-recovery-20261212/before-state.json)、[after-state.json](evidence/quote-recovery-20261212/after-state.json) | 发布当时聚合账本与组件快照。 |
| [latest-state.json](evidence/quote-recovery-20261212/latest-state.json)、[current-writer-status.json](evidence/quote-recovery-20261212/current-writer-status.json) | 12 月 13 日追加生产复核。 |
| [configuration-lock-summary.json](evidence/quote-recovery-20261212/configuration-lock-summary.json) | 独立配置锁竞争的计数与样本时间。 |

调整方案见 [quote-recovery-plan-20261212.md](quote-recovery-plan-20261212.md)。
