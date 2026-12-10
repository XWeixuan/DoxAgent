# Fast Lane 交易执行接入审查与上线记录

日期：2026-12-10，北京时间。范围：最终衔接、重复交易和异常审查；8 个 Ticker 的 Massive Distribution 主体词收窄；验收后解除新 Case 的影子限制。

## 1. 结论与变更范围

Fast 首个有效 LONG/SHORT 可以复用现有 Trade Intent → Delivery → Intake → Executor → Broker 路径，无需第二套交易通道。Operations 仍由 Sol Thread 按现有 GPT 6 Luna/max 异步执行，不是意图释放前置条件。

本轮仅修复三处明确问题，并增加一次上线配置：

1. 赛马内存完成队列原先在取出结果时清空；提交事务失败可能丢失本轮待提交结果。现在每支结果在原有持久化成功后才从最多两个元素的队列移除；失败重试复用原结果。
2. DeepSeek 无 Operations，其已完成 resident 原先可能等到 Sol 尾支完成才释放。将已有 resident-release/ACK 标志合入原结果事务，立即通过已有 ACK 执行器收尾。
3. Sol Root 失败、DeepSeek 独立完成时，没有可交接 Operations 的 Sol Thread。沿用已有 FAILED 状态，同时显式释放原逻辑 Thread owner；不虚构 Operations 成功。
4. 增加 `DOXAGENT_FAST_LANE_SHADOW_ONLY`（代码默认 true）；正式上线设为 false。权限在创建 Case 时冻结，不按提交时的全局开关追溯改变历史 Case。

未改变普通工作流业务编排、Delivery 调度周期、Executor 风控、仓位组、资金控制或 Broker 连接；未增加进程、资源池、定时器、审计表、事件级去重或额外状态读取循环。

并行维护于 18:52–18:53 已发布 O2 资源释放修复，也初步提前了 DeepSeek 分支 ACK。本轮首次构建因该生产基线差异而被 `git apply --check` 拦截，未发布旧候选。随后合入已发布的 `018086f80` 全部维护成果，保留其 Worker/maintenance/资源修复；Fast 分支采用本轮同目的的原事务内释放，消除额外两次 set。合并后相关 Fast/live/O2 回归 **77 项全部通过**。未把其他维护改动覆盖回旧版。

## 2. 交易衔接与正确性边界

代码入口：`persistent_runtime_v2/fast_execution.py::_consume`、`w3_execution.py::_commit_trade`、`trade_output.py::record`，以及既有 Delivery/ExecutionIntake/ExecutionRepository/Executor。

- 第一份有效交易结果、分支结果、主阶段 COMMITTED、普通交易记录及 trade_intents 在现有事务中提交，成功后唤醒既有 effects 并排队 ACK。不等另一支或 Operations。
- 使用既有 output permission、execution pin、active configuration、风险参数和 audit context；不旁路价格、账户、仓位或资金规则。
- Delivery 仍使用既有约 1 秒调度。无需等待 Case 全流程结束；该既有周期仍可能贡献端到端延迟，本轮没有修改全局轮询或重复开展性能基准。
- Intake 按 intent_id 幂等，Executor 复用既有 broker order identity、未知提交恢复、fill/lot/position 及收益审计机制。
- Fast 可配置截止线仍默认关闭。启用时，过期的新实时意图使用现有非 READY disposition，不能被 Delivery 当作 READY 投递；这不是新增准入门禁。
- NO TRADE 不生成交易意图。一支 NO TRADE 不关闭另一支；后到 LONG/SHORT 仅保存其分支结果，不改变已提交主决策。

### 历史影子切换

旧 Case 的 `frozen_inputs.fast_lane.shadow_only=true` 始终进入原影子 namespace；字段缺失也按 true 处理。新设置 false 只用于随后创建 Case 的 frozen inputs。没有扫描、迁移或投递影子意图的代码。

发布前生产只读快照：影子意图数量 0；最近有一个 ABSI Fast Case，其冻结权限为 true。另用有实际影子记录的本地测试证明：改变全局配置并重复 record 仍不产生 trade_intents，验证不依赖生产影子表恰为空。

## 3. 重复交易场景审查

| 场景 | 已有约束与结论 |
| --- | --- |
| 同 Case 双模型相反 LONG/SHORT，或两支同时结束 | 主阶段 COMMITTED 保持首个提交结果；分支逐一持久化，不生成第二个意图 |
| 一支 NO TRADE/失败，另一支交易 | 各自 Root/Profile/READY 独立；前者不否决后者，测试覆盖两种完成顺序及异步 continuation |
| 同源重复、跨源相同 URL/正文、重启重放 | Bus 现有身份/URL/正文去重及原子 publication 机制；相关跨源回归通过 |
| Fast 与普通工作流产生不同 Case 的同时意图 | 沿用现有同账户/Ticker 活动执行组约束；模拟 Broker 联调中第二 Case 被 `TICKER_ACTIVE_GROUP` 拦截，只有一次 entry |
| Broker 已接收但回执丢失、进程中断 | 既有 intent_id/order identity 与 durable intake、broker reconcile；回归包含未知提交不盲目重发及 fill 前后进程死亡 |
| 正文补全、文章更新 | 沿用原有内容版本和 publication；保留新增信息，不新增事件级去重 |
| 已完成交易后语义改写的独立文章 | W3 保留原有最近实际成交上下文。现有硬去重并不等同于“所有语义同事件永不再交易”；无可靠文章身份的改写依赖 W3 和现有交易组政策，不声称绝对语义去重 |

不新增 event claim。现代 W3 决策没有可安全通用化的硬事件键；为覆盖语义改写而新增粗粒度锁会错误拦截有独立价值的新事件。本轮没有发现必须改变上述业务边界的证据。

## 4. 异常、恢复与资源

| 场景 | 处置与验证 |
| --- | --- |
| 一支 Root/Provider 初始化失败或长期未就绪 | 分支独立启动，另一支继续；真实 Runtime 代码的替身模型测试验证首意图先于尾支完成 |
| 模型 429、超时、结构化结果无效 | 复用 Worker 原失败/receipt 机制；失败分支不投票否决。双支失败记录 FAILED、结束内存赛马、不产意图；重新附着失败阶段不再请求模型 |
| 两支 NO TRADE | 保存结果并按原机制闭合；无交易意图，Operations 仍走 Sol |
| READY 耗尽、Slot 恢复 | 沿用原私有冷认领和绑定身份恢复；普通 6 与 Fast 1+1 不混用；READY 恢复回归通过 |
| 提交时 SQLite 短暂失败 | 原事务回滚，未确认的完成结果仍在有界队列；重试只提交一次，不重复模型请求 |
| 服务重启/owner 交接 | 原阶段与 worker receipt 作为恢复依据；保存的 A/B 结果直接重附着，不重新研判；主决策不可覆盖 |
| ACK/释放失败 | 使用已有 pending ACK 与维护重试；不重做交易、不等待清理成功才交付意图 |
| 无 Sol 可恢复 Thread | Operations 标记 FAILED 并释放原逻辑 owner；DeepSeek 有效交易不受影响 |
| 工作流切换或 CLOSED/FULL | 原 Control fence 与 Case 冻结路径继续生效；Fast 准入仅 REALTIME + LIGHTWEIGHT，不改全局来源豁免 |

尾支外部等待使用既有 async continuation；未增加长期占用普通工作线程的同步等待。DeepSeek 完成后提前释放复用已有 marker/ACK，不新增持久化类型、事务或后台循环。

## 5. Massive Distribution 词配置

使用既有 MonitoringTermsService 的版本更新，仅修改 8 个 Ticker 的 `massive_l2`，全部从 revision 1 更新到 2。保留原 l1/l2、定义、X 账户等字段；逐个比较所有 Ticker 的 revision/内容摘要，实际变化集合恰为指定 8 个。无待激活候选覆盖风险。Collector 通过原配置 revision 触发器刷新，不另设刷新任务。

每个语种仅两组：公司主体名称、明确股票符号。应用脚本：`scripts/ops/configure_fast_lane_subject_terms.py`，默认预览，显式 `--apply` 更新；重复执行无变化时不增加 revision。

| Ticker | 公司名称/保留表达 | 代码歧义处理 |
| --- | --- | --- |
| CGEM | Cullinan Therapeutics / Cullinan Oncology | 可保留大写独立代码；不保留 Cullinan 单词 |
| GPCR | Structure Therapeutics | GPCR 是受体类别，要求 `$GPCR`、`NASDAQ:GPCR` 等股票标记；不保留 Structure |
| PRAX | Praxis Precision / Praxis Precision Medicine(s) | 大写独立 PRAX，排除 PRAX-562 等药物编号；不保留 Praxis |
| RGNX | REGENXBIO / REGENX BIO / REGENX-BIO / RegenX Biosciences | 大写独立代码 |
| XENE | Xenon Pharma / Xenon Pharmaceuticals | 大写独立代码；不保留气体 Xenon 单词 |
| ABSI | Absci / Absci Corporation / Absci Corp | ABSI 亦为体形指数，要求股票标记 |
| IVA | Inventiva / INVENTIVA / Inventiva Pharma / Inventiva S.A. | IVA 常为税缩写，要求股票标记；独立 inventiva 小写亦为普通外语词，不单独匹配 |
| KOD | Kodiak Sciences | KOD 有其他技术含义，要求股票标记；不保留 Kodiak |

名称来源：[Cullinan 官方 FAQ](https://investors.cullinantherapeutics.com/faqs)、[Structure IR](https://ir.structuretx.com/)、[Praxis 官方 FAQ](https://investors.praxismedicines.com/shareholder-services/investor-faqs)、[REGENXBIO SEC](https://www.sec.gov/edgar/browse/?CIK=0001590877)、[Xenon SEC 年报](https://www.sec.gov/Archives/edgar/data/1582313/000119312526076650/xene-20251231.htm)、[Absci FAQ](https://investors.absci.com/resources/investor-faqs/)、[Inventiva IR](https://inventivapharma.com/investors/)、现有 KOD 官方公司名称配置。

正则按词边界/股票标记处理，覆盖中文标点和常见名称形式；删除药物、疾病、技术路线、竞争者和行业间接词。这里仍是正文主体相关性匹配，并未新增发行主体识别器。

## 6. 验收记录

- 扩展相关回归首次 224 项：223 通过，1 个旧测试失败。git blame 确认输入准备自 2026-10-28 已在 claim 之后、写锁外执行；旧测试仍要求失败撤销 claim。仅更新测试以覆盖协调器现有 fail/retry，未修改共享 journal/coordinator。
- 相关复跑 111 项全部通过（Fast、实时输出、词配置、Message Bus 去重）。之后增加双 NO TRADE/失败组合：最终 Fast 60 项通过。
- 最终 live 接入与恢复 6 项通过：历史影子隔离、截止线、A/B 提交失败重试和重启重附着、双失败闭合、完整真实业务代码到模拟 Broker。
- 主体词 34 项通过，包含歧义负例、边界表达、8 个目标以外配置不变及重复应用幂等。
- 其余初次回归已通过：READY、W3 执行、Worker receipts、交易资金、交易恢复、Delivery 失败、跨源去重、Press Streams。本轮未改变这些模块的生产代码。
- `git diff --check` 通过。新增文件 F/I 检查通过；完整旧 W3Execution 文件 F 检查仍存在两项历史未使用变量/导入，均位于未修改行，不借机扩大改动。
- 本轮没有新增真实模型付费调用，没有压力测试或人工生产测试单；沿用此前已完成的模型/性能验收。交易联调使用既有 PortfolioBroker 测试替身，执行真实 Delivery/Intake/Executor 代码并验证 fill、幂等和同 Ticker 第二 Case 拦截。

原始证据：`D:/DoxAgentBacktest/fast-lane-live-launch-20261210/`；生产含私有配置的 Owner 文件保留在服务器，报告不复制凭证。

## 7. 发布与上线验收

发布前：8 个 Ticker 均为 LIVE_TRADING、new_intent_allowed=true、执行环境 LIVE，共用既有 CONNECTED profile，Delivery/Executor heartbeat 正常；Worker 无运行 Job，READY 普通 6 + Fast 1+1、健康 NORMAL。

按现有 Release Owner 构建 Scheduler 单角色补丁镜像；基于当前生产镜像应用必要文件差异，保留生产已有设置和其他维护改动。继续使用现有配对 Native 0.172.0，不重建 Rust、不重启 Worker/Executor/Broker。Scheduler 仅通过已有 stop-if-idle 安全切换，忙时保留原服务后重试。

### 实际上线

- 发布提交：`ba577db25b12781f7f8de8cbe8fefbeb784706e8`；基线为已发布 O2 维护 `018086f80`。
- 19:04:14 Scheduler 启动，19:04:45 Release Owner 完成检查；镜像 `sha256:703768b737081454a17b6caf17938901696a5533a24cb625d0899bd20afc66fa`。
- Owner 仅切换 `v2-scheduler`。上线前后容器 ID 比较仅该角色变化；Worker、Executor、Broker 及其他容器原 ID 保持。Scheduler 仍为原 8GiB/原 swap 配置，其他资源额度不变。
- 新版加载配置：enabled=true、指定 8 个 Ticker/4 个来源、shadow_only=false、deadline=null；用实际生产 Settings 构造的新冻结权限为 false，REALTIME/LIGHTWEIGHT 可准入，CLOSED 不准入。该验证没有创建人工生产 Case。
- 旧 ABSI Case 仍为 shadow_only=true，影子意图仍为 0，没有迁移或补发。Delivery/Executor heartbeat 与既有 LIVE profile CONNECTED 状态正常。
- Worker 没有在途 Job，READY=ordinary 6、fast_sol 1、fast_deepseek 1；资源 NORMAL、settlements_pending=0、cleanup quarantine=0，O2 原驻留额度 12 保持。
- 镜像内必要六个文件与构建回执一致，配对 Native/SDK 检查通过；生产既有四项 settings 上限差异随补丁保留，没有整体覆盖该文件。

最终跨线程检查将完成队列确认改为只删除对应元素，避免整列表替换覆盖异步循环刚追加的另一结果；无新增锁或状态。Fast/live **66 项复验通过**。随后仅更新 `fast_race.py`：提交 `875a383714ade91f4d76198ffc998215a17611c0`，Scheduler 于 **19:09:08** 启动、19:09:45 Owner 完成收尾，最终镜像 `sha256:9b3d168c14afd07697a61bc61728afe35b18a9f1e9c2c2f167980479f116c17e`。19:09–19:10 核对六个实际文件哈希、原历史 Case 无实时意图、34 个正常准入 Ticker 的首轮 poll、全部 8 个 LIVE 配置与 CONNECTED profile 均正常；新 Scheduler 的有界启动日志无 ERROR/Traceback。原清单另外 **22 个容器 ID/镜像不变**（包含原已退出的一次性 guardian），全部资源限制保持。

代码及报告已同步 origin/main，并在保护原本地主工作树改动后合入 main。保护留存 Git 恢复 ref 和原文件 ZIP，原有 9 个修改文件、2233 项删除、19945 个未跟踪文件未被清理；changelog 按三方合并保留原内容。

上线后的自然 Fast 交易稀少，配置/链路验收不等同于已经观察到首笔自然成交，更不构成 Publish→下单 20 秒保证。截至 19:10 验收窗口未出现新 Fast Case，未投放人工生产订单。
