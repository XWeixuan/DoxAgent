# 执行延时第二版发布验收与未发布改动盘点

2026-12-17 更新：下文“未发布候选”已经逐项终审，最终以 [未发布开发项逐项复核](release-omissions-confirmed-review-20261217.md) 为准。已按实际执行角色排除多项旧副本误报，确认三组当前生产缺口。

2026-12-16。正文时间为北京时间。代码提交 5fa70259da80865c38f45ee454efbda24721676d。

## 发布和主线

- origin/main、本地 main、开发分支均指向 5fa70259。三个实际改动角色为 v2-executor、v2-delivery、v2-scheduler。Release Owner 在锁内部署，Scheduler 协作停止后替换。发布完成时间为 13:15:04。
- 每个角色在自己的原生产镜像上覆盖主线的 execution_wake、整个 trade_execution 目录和四个 persistent_runtime_v2 模块，保留各自的依赖、其他源码、模型与环境配置。以源码比较确认 scheduler 的 Journal 新版仅加入本次连接复用，Executor 旧 Journal 升级同时补齐主线已有 O2 恢复和索引改动。
- Executor 镜像 82b6b48a3b55，Delivery 7d5f041f8db7，Scheduler 8b258ea331de。生产执行器相关 35 个源码、Delivery 相关 31 个源码与主线逐字节规范化比对一致。Scheduler 的 persistent_runtime_v2 和 runtime_scheduler 也一致。
- 本地 main 原工作区保留，6208 个 skip-worktree 标记完全一致，2233 项既有删除全部保留。5 个 W3 回测源码修改未被纳入本轮提交。changelog 两侧追加内容已合并，17 个重名验收文件先备份后随主线接收。
- 本地恢复备份位于用户 Temp 下 dox-main-sync-5m_i_obg。远端部署及回退资料在 /var/lib/doxagent/releases/execution-latency-5fa70259，私有配置不进入本报告。

生产只对本次角色和必需模块做发布。其他模块不是统一使用同一个 Git 快照，下面单列其历史差异。

## 15 分钟观察

最终观察统计见同目录 evidence/execution-latency-release-20261216/observation.json。周期采样从 13:14:41 至 13:29:41 共 31 次，13:30:24 再完成全容器检查，覆盖发布完成后 15 分 20 秒。三个本次发布角色没有新增 ERROR、CRITICAL、Traceback 或 deferred，20 个运行容器均未重启，也没有 unhealthy。订单尝试 214、成交 174 全程不变，未终结尝试、待交付意图与配置错误始终为 0，两个既有 EXIT 到期时间保持 12 月 17 日 04:30。心跳持续推进。

此前 350 项断网 Linux 回归全部通过。没有发起新的真实订单、撤单、WhatIf、交易意图或生产重放。跨进程两个 Unix socket 已建立，并通过无业务内容的通知确认可达。

## 常驻行情真实只读验收

使用新生产镜像和现有 LIVE 来源，独立只读进程、独立连接代次，按生产 warm 逻辑对同一组标的订阅。测试数据库 mode=ro，订单接口被禁止。生产进程本身没有增加诊断接口或高频落库。

- 37 个运行标的加 TQQQ、SOXL，共 39 个合约，14.845 秒完成逐只资格查询和订阅，含每只 120 ms 的人工间隔。
- 稳态 60.219 秒，测试进程 CPU 0.264 秒，约单核 0.44%，含每 250 ms 一次的临时内存采样。RSS 64064 → 64112 KiB，增加 48 KiB。
- 39 个合约各采样 240 次。TQQQ、SOXL 均 240/240 双边有效且通过盘口标准。读内存快照的中位数 6.332 µs，P95 14.949 µs，包含命中和未命中检查。
- 两个 ETF 的完整 quote 调用分别 0.0845、0.0368 ms，无新增请求。ANNX、KOD 当时缓存过期，分别按需刷新一次，71.6、84.2 ms 返回，原常驻 owner 保留。
- 合计 reqMktData 41、cancelMktData 41，退出后 owner 数为 0，禁止接口调用为 0。信息状态为 2104/2106/2158，另有短暂行情 farm 2103 后恢复通知。未出现额度、重复 clientId 或权限拒绝。
- 夜间稀疏股票仍经常无新 tick，常驻不保证符合 5 秒要求。测试完整使用原新鲜度与盘口标准。
- 生产实际日志出现 1100 后通过 1102 恢复，同一 clientId 和 generation=1，未重建健康 socket。未主动断开生产连接。

[真实行情数据](evidence/execution-latency-release-20261216/readonly-quotes.json)。本轮独立进程直接验证常驻实现、缓存与资源成本，生产进程内存缓存未通过新增接口导出。因此不把测试连接的 39 个 owner 计作生产进程的逐项内存证明。高峰 RTH 负载和真实自然发单延时仍需后续被动观察。

## 账户快照验收

独立只读券商连接，使用实际新版 Executor._sync 和本地临时账本接收回报，生产账本不写入。真实读取 openOrders、executions、positions、account、completedOrders，所有订单接口禁用。

| 调用场景 | 累计 broker.sync 次数 | 验收结果 |
|---|---:|---|
| 首次读取 | 1 | 648.4 ms，complete/history_complete 均 true |
| 有效窗口内两个并发请求 | 1 | 两次都返回第一次同一对象 |
| 等待 1.05 秒后 | 2 | 刷新 |
| force=True | 3 | 即使窗口内也刷新 |
| 缓存标记为上一代 | 4 | 代次不匹配刷新 |

四次真实快照的 positions、account_values、portfolio 规范化内容哈希一致，2 个持仓键、4 个 portfolio 行。不是修改连接代次，只对隔离执行器的缓存代次做失配注入。113 个回报在临时账本完成处理，禁用接口调用 0 次。

[账户测试数据](evidence/execution-latency-release-20261216/readonly-account.json)。重复回报不失效快照、新状态失效、成交更正、部分成交对冲、强制同步和断线恢复由已通过的回归覆盖。生产观察若没有自然交易，无法测出新版自然首单实际同步次数或端到端提速。只读测试证明复用条件和真实请求次数符合设计。

## 本地工作树、会话和主线未发布盘点

范围为当前 Git 仓库全部三个注册工作树、所有本地及远端 refs、stash 和当前本机 13 个 DoxAgent 相关会话索引。结合会话最后反馈、源码及生产镜像比对，不能仅凭分支未合并判定“未发布”。未批量扫描迁移原始档案，也没有改写运行中的 Codex 数据库。未发现 stash。

### 确认仍在本地的开发

| 内容 | 状态与用途 |
|---|---|
| W3 回测对齐 | main 工作区 5 个跟踪源码修改，50 行增加、16 行删除，以及 aligned.py、output_schema_extra.py、output_schema_v2.py 和 3 个测试。涉及冻结上下文、模型路径、回放时钟、输出 schema 和 replay CLI。未提交到 main，未本轮发布 |
| W3 replay clock 原生补丁 | deploy/codex-patches/w3-replay-clock-0.172.0.patch。配合离线回放时钟，属于本地开发资料，未作为生产 runtime 补丁发布 |
| Gateway 单实例辅助脚本 | deploy/ibgateway-single-instance.py 未跟踪，未见其对应生产部署回执，本轮未发布 |
| 调研和评测脚本 | DeepSeek ambient、IVA stability、W3 press-release latency 等 scripts 下未跟踪脚本，属于实验工具，不当作在线模块待部署 |
| 报告与证据 | 未跟踪 docs、eval、dev_plan 大量文件，以及已有删除和省空间状态。不等同于待发布业务代码，本轮保留 |

W1 工作树干净，其模型切换脚本与 main 一致，生产验收已记录。执行工作树的本轮代码已发布。两个临时上传脚本只用于本轮发布，不作为开发产品。

### origin/main 与实际生产代码确有差异的模块

以换行规范化后的源码比对为起点，再检查实际 diff。完整文件清单见 [源码比对](evidence/execution-latency-release-20261216/source-audit.json)。以下均未随本轮部署，不能一键覆盖。

| 模块 | 查到的主线待同步内容或生产独有内容 |
|---|---|
| 消息源与 HTTP | 主线新增 Ro 公司级 wire 解析、AUR 正文区域提取、TDnet PDF 处理、FCC 查询条件/解析及单请求预算、HTTP 响应收到后的重试处理。另有共享 PR/Synoptic 缓存、provider 配额和请求执行优化差异 |
| Collector / Bus 存储和桥接 | 主线包含工作索引、过期扫描与 flush 优化、bridge connection_scope 与处理时间字段。生产另有 SEC latest ingress、SEC 请求时间证据和部分重试逻辑，直接用主线覆盖会删除这些有效线上行为 |
| Fierce 路由 | 生产为部分入口显式 DIRECT，主线仍使用 sg-standard-1 或原 route。属于未回流的生产路由修复，不能当作待发布新版覆盖 |
| API 投影 | outbox/projectors/serving_fields 缺少主线的 initial_task_at、initial_fetch_at、processing_started_at、processing_input_revision 等字段透传 |
| Projector 日历 | 缺少主线周日夜间并入周一显示窗口、previous_semantic 和 ALL 历史窗口相关逻辑。只涉及显示/读取，未随本次执行发布 |
| Control | repository.read 仍每次新建只读连接，主线已复用 Journal 线程本地读连接 |
| Initialization | public_pin(include_activation)、identity_pin 轻量 pin 接口与主线不一致 |
| Scheduler 的 codex_worker 副本 | 11 个文件与 main 不同，但实际 codex-worker 服务对应 35 个源码全部与 main 一致。不能据此声称 Worker 修复未上线，需要按调用归属评估副本是否会被本地导入 |
| Transport maintenance 的 Worker / Site 副本 | 30 个文件差异，但实际 Site Access 服务 68 个源码与主线一致。属于角色镜像携带副本偏差，需评估本角色实际调用范围 |
| BODY | content_enrichment 对应 23 个源码与主线一致 |

消息 Bus 的 29 个文件差异中两项是验收/迁移脚本缺省，不应与运行代码修复混算。Collector 的两个核心文件差异已单列。生产独有修复应先回流并验收，再考虑独立发布。当前执行相关源码已对齐，系统其他角色尚未全面对齐。

### 历史会话和分支的判定

- 当前会话索引确认 W1 Luna 切换与 O2 进程复用、OOM 相关改动已发布并主线同步；历史行情只读讨论已被本轮恢复和常驻实现替代。
- BE 线程交接与后台回收竞态会话仅产出调查报告，明确未开发。前端 Failed to fetch 会话只见开始调查反馈，没有发现对应源码修改或发布凭证，应视为未完成调查。
- quote-recovery、executor-release 分支虽非 main 祖先，已由 595de68c 汇入并被本轮覆盖发布。W1 两个分支的有效脚本已经在 main，不重复列为待开发。
- agent-readonly-mcp 中账户额度和 margin warning 行为已在现行执行模块，生产源码与 main 一致。coin-midpoint-exit 的手工定价及竞态保护也已存在，不能仅凭 git cherry 的加号重复发布。
- w3-reminder-config、w4-lightweight、Yahoo/Barrons 分支为较旧实现或后续被替代的系列。当前 Worker 与 Site Access 的主线源码已在实际服务，本轮未发现应直接合并这些旧分支的证据。其提交历史仍保留。
- luna-maintenance-recovery 是单次 Luna 并行恢复脚本。storage-lifecycle 为历史清理记录。local-work-before-sync 保存 W3 与相关未完成输入。rescue/luna 与 20260708 server-wip 为历史恢复快照，不应直接部署为新版。
- 其他会话未提交文件继续保留，没有擅自把它们纳入本次生产发布。

本清单给出本机可检索的开发和生产证据。源文件缺失或版本不同只证明差异，不自动证明整项业务未上线。完全位于未接入本机的其他设备或尚未保存的编辑缓冲区不在可验证范围。


## 未同步项目的具体开发时间

以下时间来自 Git 作者时间，均为北京时间。另在原始 JSON 保留实际提交时间。已对生产与主线差异的具体新增行执行 git blame，不把一个文件最后一次提交时间当成所有差异的开发时间。表中项目名保留提交原名，以便精确追溯。每组受影响角色和文件在 JSON 中完整列出。

**这些是差异对应的开发记录，不是认定整个项目从未发布。** 有些功能已部分上线，有些是生产增加了保护逻辑后造成主线旧行重新出现。尤其 10 月、11 月的 SEC 与资源隔离行属于旧代码分歧，不能称为新待发布开发。12 月 7–11 日的来源、存储、投影优化应以对应增量逐项复核。暂不合入或发布这些额外项目。

| 开发时间 | 提交 | 具体项目 | 涉及角色/文件组数 |
|---|---|---|---:|
| 2026-10-24 19:09:37 | 2b0819bc | feat(news): integrate universal SEC EDGAR filings and economic exhibits | 3 |
| 2026-10-29 00:47:49 | dcd7333b | refactor(message-bus): shrink realtime work and isolate acquisition resources | 1 |
| 2026-11-16 21:49:40 | f749165b | Recover SEC shared rate state with atomic writes and bounded cooldown | 1 |
| 2026-12-07 05:32:14 | 12e0d167 | feat(bus): implement approved lean acquisition and dispatch architecture | 1 |
| 2026-12-07 06:10:17 | 0e01c213 | fix(storage): compact only retained acquisition facts at the frozen handoff | 1 |
| 2026-12-07 06:36:19 | a1f310bc | fix(release): prevent incompatible binary rollback after lean data handoff | 1 |
| 2026-12-07 07:21:24 | 651df98a | fix(storage): retain SQLite journal mode across compact handoff | 1 |
| 2026-12-07 08:11:27 | 29bfac5d | perf(runtime): batch clock facts and reuse fresh control readers | 1 |
| 2026-12-07 17:47:58 | 13f9a881 | fix(dashboard): include Sunday in Monday reads and refresh visible overview | 1 |
| 2026-12-07 17:54:52 | 0d7bdb22 | fix(read): preserve ungrouped ALL history window semantics | 1 |
| 2026-12-07 21:41:15 | 180f8249 | fix(sources): restore FCC EDOCS contract and share NIST public work | 2 |
| 2026-12-07 21:49:24 | 963f427b | fix(fcc): bound native search with one request instead of duplicate retries | 1 |
| 2026-12-08 01:58:30 | a8081ac3 | perf(runtime): reuse round clocks and defer W1-only preparation | 1 |
| 2026-12-08 09:23:27 | 9de5375b | perf: remove source admission stalls and expand live execution capacity | 1 |
| 2026-12-08 10:04:18 | 245c009b | fix: preserve concurrent runtime evidence during parallel article publication | 1 |
| 2026-12-08 10:36:50 | 98b9287a | fix: guard normalized native publication matches with the same current raw snapshot | 1 |
| 2026-12-08 18:13:22 | 9ea801e5 | fix: retire exhausted SEC client pools and restore healthy Barrons exit | 1 |
| 2026-12-08 18:37:14 | 7e1aa63c | fix: honor provider quotas across ticker polls and discovery race lanes | 1 |
| 2026-12-08 19:55:57 | 5b9badee | fix: use verified HIMS publisher paths and retire unstable industry entries | 1 |
| 2026-12-09 00:46:43 | 53b6cb86 | feat(message-sources): add AUR and APLD HTTP collections and term activation | 1 |
| 2026-12-09 01:59:04 | 40ac447a | perf: streamline source execution and auxiliary transactions | 4 |
| 2026-12-09 03:24:54 | 6abae7bb | fix: retain frozen input clocks in lean read projections | 1 |
| 2026-12-09 05:56:53 | e9d060be | perf: remove source admission and publication stalls; race relevance paths | 4 |
| 2026-12-09 06:07:41 | 8e6cbec5 | test: bound acceptance diagnostics and align legacy regression fixtures | 2 |
| 2026-12-09 21:17:38 | 5e07a6a9 | fix: repair recurring feed contracts and bounded HTTP client recovery | 6 |
| 2026-12-09 21:54:06 | 83572da8 | fix: admit acquisition persistence before shared executor and bound health flush waits | 1 |
| 2026-12-09 22:13:27 | 23d18709 | fix: retain bounded valid Newswire scans and advance discovery baseline | 1 |
| 2026-12-10 05:43:37 | bddb0ed5 | fix(news): align Synoptic language with shared PR Newswire cache identity | 1 |
| 2026-12-11 03:57:29 | 4ec88dac | feat(news): add ANNX ORKA MNOV BIOA IR and scoped TDnet CHMP sources | 1 |

[逐行开发溯源明细](evidence/execution-latency-release-20261216/pending-line-history.json) 和 [文件最后修改时间索引](evidence/execution-latency-release-20261216/pending-projects.json) 可交叉查阅。

生产独有的 Collector SEC timing/ingress、manifests、Scheduler 处理和 schema/SEC adapter 保护行，不能从 origin/main 的 blame 得到它们的真实开发时间。现有发布 Owner 记录也只标记角色镜像版本，无法证明每个叠加补丁的最初开发时刻。本轮将其列为“开发时间未核实”，保留生产行为，不猜测日期。Fierce DIRECT 与 IR retry 的差异也需要按原生产补丁回流，而不能照主线覆盖。

本地未提交的 W3 回测修改没有 Git 提交时间，文件 mtime 只能证明保存时间。本轮未将保存时间冒充开发完成时间。会话与工作区证据显示其仍为本地回测项目，尚未生产发布。


## 观察结束时发现的其他异常及结论边界

全容器日志检索发现 Codex Worker 在 13:20:31–13:27:16 有 **174 次历史线程状态/删除请求返回 500**，对应 348 条 ERROR/Traceback 起始记录。172 次为 thread not loaded，2 次为 cannot delete thread / forked history still references it。发布前相同长度对照窗口没有这些错误，不能把本轮描述为“全系统无新增错误”。

调用方 IP 对应本次重启的 Scheduler，代码路径为现有 W3 housekeeping，对过期/遗留线程逐批读取状态和删除。Worker 源码未变，Scheduler 的清理逻辑也未被本次修改。异常在 housekeeping 每条记录边界被捕获并记入线程 error，批次继续；失败后按既有规则延后。没有证据表明它们来自交易执行、行情或账户同步。13:30:24 以后的复查未再出现同类 500。

这项问题应作为历史 W3 线程清理待修复项。not loaded 不足以证明历史不存在，fork 引用未解除也不能强删，所以本轮没有通过把线程误判为不存在、删历史或吞掉错误来制造验收通过，也没有合入其他 Worker 开发。它限制了“全模块无错误”的验收结论，不能列为完全通过。新的交易执行功能验收通过，系统全模块日志验收带此遗留项。

资源方面，Collector 持续接近一个核心使用率，镜像和容器均未被本轮替换，collector_hour 的序号和成功请求数从 25 推进到 29，失败数 0。Scheduler 在重启后 RSS 仍随缓存预热增长，短窗口不能证明长期内存稳定。Executor、Delivery 和其他主要业务进程内存无持续异常增长、无 OOM。详见 [资源汇总](evidence/execution-latency-release-20261216/resource-summary.json) 与 [全容器末次检查](evidence/execution-latency-release-20261216/final-check.json)。没有为观察新增长期监测任务。

本轮没有自然订单，生产观察期新增完整账户同步回报为 0，不能据此得出自然交易提速数值。独立真实只读测试验证缓存复用及强制刷新条件和实际请求计数，350 项隔离回归覆盖相应交易安全。后续自然交易仍需核对释放至真实发单、实际采用报价年龄以及首单完整同步轮数。
