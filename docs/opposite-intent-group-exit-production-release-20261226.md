# 反向意图整组退出：生产发布与同步验收

发布日期：2026-12-26 UTC。生产切换 **18:27:22—18:31:02 UTC**，最终复核 **18:33:04 UTC**。结论：**已完成生产发布、main 同步及只读验收，未发送真实测试订单。**

运行代码提交：`d04382cdef2a1e63c1059b99122b1fe6f4324c47`。发布以各角色已接受的实际镜像为基底，经过现有 Release Owner、发布锁、空闲交接和逐角色健康检查；没有全量覆盖生产应用目录。

## 发布前整合

- 在原本地验收分支上合入最新 `origin/main 042a5eb1a`，保留已经上线的连续盘口、同库原子交付、SHORT 保证金缩仓、动态退出策略、NWD/来源及 FAILED EXIT 保护修复。
- 针对新合入的 `prepare_admission → deliver_local` 路径完成必要衔接：交易周期提前冻结，反向分流及周期锁随原接收事务提交，开仓资产映射在分流后执行。补充原子回滚、重复投递和错误新对冲配置不阻断退出信号的测试。
- 重新生成前后端契约，保留最新动态退出策略类型和新 `EXIT_SIGNAL` 类型。
- 生产 API 的日历实现较旧，补齐 Sessions 所需的既有日历接口。收益实时行情也显式使用冻结日历，避免新版 Sessions 将只读日历当作 RuntimeJournal；已增加替身行情测试。这些改动没有增加正常交易的券商请求。
- 没有调整账户额度、N、U、对冲配比、报价门槛、订单定价、正常退出重试或终态 FAILED 的恢复边界。

## 回归与候选镜像验收

各批次有重叠，不将数量相加视为互不重复的用例总数。

| 验证范围 | 结果 |
| --- | --- |
| 本地执行、资金、v3、动态归属、人工退出、动态退出、收益及契约 | 287 passed；新增收益行情适配专项另 1 passed |
| 本地普通/Fast/NWD、意图释放和交易结果 | 60 passed |
| 前端 | 85 passed；TypeScript、Vite 构建通过 |
| Linux 实际 Executor 候选：执行、资金、恢复、盘口、IBKR 回调及 Unix 唤醒 | 283 passed，0 skipped |
| Linux 实际 Scheduler 候选：生产者、意图冻结、Fast/NWD 调度 | 40 passed，0 skipped |
| Linux 实际 API 候选：收益、交易结果、契约 | 32 passed，0 skipped |
| 候选写端与候选读端源文件组合：反向信号、投影、收益和契约 | 60 passed，0 skipped |
| 静态检查 | 本次关键 Python F 检查、变更代码 whitespace 检查通过 |

Linux 验证容器使用 `--network none`，只挂载测试材料与隔离结果目录，没有生产数据、Gateway 网络或凭据挂载；测试依赖仅放在发布验证目录，没有安装到运行镜像。验证用组合镜像已删除。

首次直接将跨角色测试放入单角色镜像时，发现旧镜像保留了不由该角色执行的历史模块：例如 Executor 的旧 Runtime 缺 Fast Lane，API 中用于生成测试账本的旧 Journal 不接受新交易模块的 `hot` 参数，Scheduler 的旧 Bus 不具备新源目录。另补齐了测试材料所需的 prompts、契约和异步插件。这些不是通过改写业务断言绕过：生产者用 Scheduler 候选验证，写端/读端组合测试覆盖跨角色投影与账本生成，正常 Bus/NWD 全链已在最新主线的本地批次通过。保留各次原始结果于服务器发布目录，不宣称单角色镜像的全应用源码均与 main 相同。

## 生产切换与版本

顺序为 **API → Projector → Web → Executor → Delivery → Scheduler**。新意图生产者最后启用，读端、原子接收及最终发单保护先就绪；没有因切换重放历史交易意图。

| 角色 | 实际镜像摘要 | 验证文件数 |
| --- | --- | ---: |
| API | `e4ab0e94ed44` | 8 |
| Projector | `d3241507debb` | 4 |
| Web | `ff636646f7ce` | 43 |
| Executor | `3f96a5b1c854` | 11 |
| Delivery | `7e5ad27235b8` | 11 |
| Scheduler | `031002644cbe` | 11 |

六个运行镜像的 revision 均为 `d04382cde`，与 Owner 已接受的镜像相符。**45 项 Python/契约文件及 43 项 Web 文件**逐项哈希通过。目标容器均运行、重启计数 0，API/Web 为 healthy；其余角色结合心跳、连接、日志及投影进度验收。其余 **15 个**既有服务镜像没有变化，未发布 Worker、Bus、Collector 或其他服务。

发布前本地 main 和 origin/main 同步到代码提交；服务器 `/home/ubuntu/doxagent` 的 main 也已快进至该提交。后续仅追加本报告、证据及 changelog 的提交，不要求为文档重新构建应用镜像。

本地主工作区的未提交研究代码和 changelog 已保留。同步时发现两个前端文件已经等同目标提交，先备份再由 Git 接管；12 个同名未跟踪交付文件也保留原始副本。本地备份：`D:/DoxAgent-release-backups/opposite-exit-20261226/`。服务器旧 checkout 的目录权限与同名未跟踪文件阻碍快进，限定在 Git 目标路径修正必要权限，51 个原文件保留于发布目录的 `checkout-untracked/`；未触碰应用数据目录。

## 只读生产验收

- 发布前后策略未平 lot 为 **0**，未结策略订单为 **0**。生产验证没有发出 BUY/SELL、WhatIf 测试单或人工退出请求。
- `te_attempts` **258**、`te_executions` **223**、`te_jobs` **416**、`te_lots` **99**、`te_fills` **229**、资金事件 **7**：行数与内容哈希在发布前后完全一致。没有恢复失败交易或改写历史成交、费用、盈亏和归属。
- **11 条 FAILED EXIT 持久保护锁**内容完全一致，未自动恢复；原账户 profile 指针和账户限额内容哈希也完全一致。LIVE 仍为现有配置，N=3、U=$1,500、C=$2,250；累计资金记录保留。
- 首轮快照中 `trade_execution` 命名空间哈希发生变化，经核实其唯一记录是 **`event_cursor`**，不是账户激活配置。它由原 `Executor.drain_events()` 在启动同步后正常推进；没有对应的新订单、成交或资金变更。
- LIVE 执行连接为 **CONNECTED**。最终 Executor/Delivery 心跳分别约 **7.8 / 1.7 秒**，退出监控心跳约 **13.7 秒**；没有超期 ENTRY、逾期 EXIT，Executor/Delivery Unix socket 存在。
- Research、Initialization、Bus、Runtime 四条投影均无 source error，最终快照 checkpoint=head；最近启动日志没有观察到 Traceback 或 ERROR。
- Release Owner 文件哈希保持 `dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb`，没有改写公共 Owner/helper 的生产安装版本。

## 业务生效范围与保留边界

新生产者释放的有效统一 W3 v5/v6 REALTIME 反向意图，可请求同账户、同原始 Ticker 的既有受支持交易组退出，并建立持久交易周期锁。后续同周期独立 LONG/SHORT 信号不能新开仓；正常 MAIN→HEDGE 退出、撤单、部分成交、重试、对账和受保护人工恢复继续走原链路。

旧的失败、过期或缺少新用途元数据的意图没有被追溯升级。CLOSED/NWD 仍遵循原范围，FAILED EXIT 不获得自动发单资格。

当前为周末且无策略仓位，**实盘自然反向信号的成交结果尚无新样本**；本次完成代码、候选镜像及生产只读验收，不将模拟回归表述为真实成交验收。停牌、缺行情、券商拒单和不明订单仍遵循原退出与对账边界。

发布备份和原始日志：`/var/lib/doxagent/releases/opposite-exit-20261226/`；受 Owner 管理的角色旧镜像与切换前 manifest 继续保留，回滚沿现有 Owner 进行。

证据：[最终生产验收](evidence/opposite-exit-production-20261226/acceptance-final.json)、[源文件与镜像清单](evidence/opposite-exit-production-20261226/source-manifest.json)、同目录 Linux 测试 XML。本地原始验收见[本地实施与验收](opposite-intent-group-exit-implementation-acceptance-20261223.md)。
