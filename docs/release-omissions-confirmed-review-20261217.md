# 未发布开发项逐项复核

后续业务复评已查到历史上线哈希，M1 和部分 M2 属于曾发布而当前未保留，不能再概括为“当时忘记发布”。另发现 BODY 续租接口的实际兼容错误；Control 暂缓单独发布。最新发布必要性结论见 [业务影响与发布必要性复评](release-omissions-business-review-20261217.md)。

本轮为只读排查，没有合入、发布或修改生产。核对时间为北京时间 2026-12-17 01:46–01:55，Git 基线为 origin/main 与本地 main 的 981fd2dd。生产快照覆盖 13 个角色，831 个源码及元数据条目。实际运行镜像、入口模块、启用开关、调用代码、Git 提交与上一代镜像交叉对照。

## 最终结论

上一轮的 29 组记录是“差异行来自哪些提交”，不能当作 29 个漏发布项目。复核后确认 **3 组开发内容在当前实际执行路径中缺失**。多数其他差异是镜像携带旧副本、功能已在实际角色上线，或生产有更新的实现。

这里的“确认漏发布”表示已提交的有效增量没有保留在当前执行源码。Bus/BODY 两组也可能在更早发布后被旧底座覆盖。现存前后两代镜像都缺失，能够证明当前缺口，不能仅凭版本标签断言历史上从未部署过。

## 确认需要归入漏发布清单的三组

M1 涉及发布一致性，优先级最高；M2 是已开发但未落地的延时和冗余事务优化；M3 是性能优化尾项，现有功能正常，不需要仅为它紧急替换 Control。未发布的事实与是否值得立即发布分开判断。

| 编号 | 开发内容与原项目 | 产生时间，北京时间 | 对应提交 | 当前缺失角色 |
|---|---|---|---|---|
| M1 | 消息并发发布时保留 Runtime 证据，并对最终规范化匹配使用同一 raw 快照 | 2026-12-08 10:04:18；10:36:50 | 245c009b；98b9287a | Message Bus、BODY 的 LiveRepository |
| M2 | 消息执行与辅助事务精简、减少 admission/publication 阻塞。未落地的子项包括批量认领、只读连接范围、binding 复用、轮次合并和阶段时间记录 | 2026-12-09 01:59:04；05:56:53 | 40ac447a；e9d060be | Message Bus、BODY 的 LiveRepository，以及 Bus CaptureBridge |
| M3 | Runtime 时钟/读路径优化项目中的 Control 线程本地只读连接复用 | 2026-12-07 08:11:27 | 29bfac5d | v2-control 的 ControlRepository.read |

### M1 的证据与影响

实际生产 Bus 与 BODY 的 live_repository.py 都有旧版 known_head 保护，但存在两处明确缺口。

1. 准备时读取 data_json，提交时仅比对 raw_message_id、content_hash、raw_hash、revision 四列。Runtime 若只更新证据/status 的 JSON、未改变这些列，旧 prepared 数据仍可能覆盖其更新。主线补丁把 data_json 加入同一提交比对。
2. known_head 读取仍在最终 normalized publication_match 之前，未包含主线将其后移的补丁。后续规范化匹配得到的已知 raw 可能没有同一版本保护。

这是正常发布事务的保护缺口，不能用“Worker 代码已经更新”解释掉。没有证据证明本次已经发生数据覆盖，本报告确认的是代码路径缺失和竞态风险。

两个当前角色的 Owner 都标记 3cdbf7d4，接受时间分别为 12 月 11 日 04:03:07、04:03:48。Git 中 3cdbf7d4 的 live_repository.py 与当前 main 相同，包含这些补丁，实际镜像文件却缺失。因此角色的 commit 标签不能代表全量源码版本。前一代 63865091 对应保留镜像同样没有 JSON 比对补丁，排除了“仅本轮新镜像漏了一次”的解释。

### M2 的证据与影响

按实际调用拆分，不能把整个 40ac447a 或 e9d060be 都算未发布。

| 子项 | 实际生产情况 |
|---|---|
| Collector 的 lean_store、持锁与 flush 优化 | 已上线，Collector 全文件与 main 相同，排除 |
| Projector 的 outbox/projectors 字段处理 | 已上线，两个文件在 Projector 与 main 相同，排除 |
| LiveRepository.prepare_input 的每批 binding 缓存 | Bus/BODY 没有 binding_for，仍逐条读取，确认缺失 |
| LiveRepository.claim 批量获取当前记录、避免无 test 工作时查询 test_active | Bus/BODY 没有 current_rows，仍逐项查询，确认缺失 |
| prepare_publication 的只读 connection_scope | Bus/BODY 没有 _prepare_publication 包装，确认缺失 |
| CaptureBridge.prepare 的只读 connection_scope | Bus 启用了 collection plane，运行实际 CaptureBridge；该包装缺失，确认缺失 |
| fetch_round 与 renew 合并、initial_task_at/initial_fetch_at、processing_started_at/processing_input_revision 写入 | Bus/BODY 仍有单独 begin_fetch 写事务，缺少主线对应写入，确认部分未落地 |
| provider retry_at 的交付延期及拒绝记录移到原发布事务 | LiveRepository 仍固定 retry 延期、未含 record_rejection=False 和原事务 record_admission 增量，确认缺失 |
| bridge 的验收排队时间字段 | 仅 acceptance_active 时使用，附随诊断，不单独列为在线业务漏发布 |

LiveQueue 使用 LiveRepository 认领、续租、准备并提交发布；BODY 通过 ContentEnrichmentHub 使用同一套 live repository 处理取文和回报。Bus 的 collection-plane factory 实际创建 CaptureBridge，开关已确认 true。因此这些不是无调用的副本。

生产 bus.sqlite3 的 live_articles 和 live_deliveries 已有上述阶段字段。问题是当前写路径没有保留对应主线实现，不能因为数据库有列就认定发布完成，也无需仅为本问题重建数据库。

现存 3cdbf7d4 组件覆盖发布 Dockerfile 只 COPY 该轮选定的生物医药/IR 文件，没有带入 live_repository.py 和 bridge.py。其旧底座中的实现被延续。前一代镜像也没有 binding cache 和 batch claim。这是已完成开发未被当前组件覆盖发布带上的证据，不能根据 12 月 11 日的较新版本标签判定已经全量更新。

### M3 的证据与影响

Control 服务实际入口为 doxagent.v2_control.worker，构建 ControlRepository，并调用其读取方法。当前生产 read() 每次 sqlite3.connect(... mode=ro) 并关闭连接；主线已改用 Journal 的线程本地读连接，每次仍独立开始和结束快照。

Scheduler 的同名副本与 main 一致，不能代替独立 Control 进程。Control 当前镜像仍对应 c6d8e3a5，接受时间 12 月 7 日 05:43:46，早于这项开发的 08:11:27。此后该角色没有更新到该读路径，确认未发布。

这是减少连接开销的性能项，现有读取仍能正常工作。本轮没有重新量化其收益或把它称作业务故障。

## 需要撤回的上一轮候选结论

| 原候选 | 最终结论与实证 |
|---|---|
| Ro、Nvidia 无结果合同、FT video 过滤、Newswire 有界扫描、FCC EDOCS、Synoptic language=en、RSS provider backoff、源配置 | 已发布。Collector 对应实际采集文件全部与 main 一致，Bus 镜像中的旧副本不负责 collection-plane 拉取 |
| AUR 正文范围、TDnet PDF、生物医药正文、HTTP 无响应连接恢复 | 已发布。BODY 实际解析文件和 Collector/BODY 的 publisher_http 与 main 一致 |
| Collector 的 lean_store 与持锁优化 | 已发布。不能从 Bus 所携带的旧副本推断 Collector 漏发布 |
| API outbox/projectors 三个文件差异 | 不构成对应投影功能漏发布。实际 Projector 的 outbox、projectors、serving_fields 均与 main 一致；API 使用的 state_wire AST 与 main 相同。serving_fields.select 在写入投影记录时调用，不是每次 API GET 再次裁剪 |
| Projector 的日历旧副本 | 无需为它发布 Projector。PageCalendar 实际在 API app 创建，API 的 calendar.py 与 main 一致，周日/周一及 ALL 历史窗口修复已经生效 |
| Initialization 的 public_pin/identity_pin | 无需为该副本发布 Initialization。ActivatedRuntimeInputs 实际由 Scheduler 的 runtime factory/service 消费，Scheduler 文件与 main 一致；Initialization 本模块未被其 worker 引用 |
| Scheduler 的 Worker 副本 | O2/Worker 功能已在实际 codex-worker 服务上线。Scheduler 使用的 result_receipt.commit 与主线相同，差异是 Worker 调用的新增 helper；resource_gc 使用的 JobStore.retire_consumed_process AST 也一致，不能把全部 11 个文件差异算漏发 |
| Transport maintenance 的 Worker/Site 副本 | 实际入口是 v2_read.transport_archive，不执行 Worker RPC 或网页抓取。Site Access 实际服务对应文件与 main 一致，无需为这些携带副本单独发布 |
| 未包含的 acceptance.py/maintenance_upgrade.py、lean_maintenance/lean_migration 工具增量 | Collector 已含前两项。后两项为显式迁移/物理 compact 工具，不是当前采集 daemon 的常驻执行路径；下次使用工具应携带匹配版本，本轮不列为在线业务漏发 |
| 新的 SHORT 缩量、O2 并发 8 | 它们在上次报告后产生，当前分别已到 Executor/Delivery 和实际 Worker。当前 Worker capsules 与 main 一致，不列入本轮遗漏 |

上一轮直接把 API 阶段字段、Projector 日历、Initialization pin 和多项 Bus 旧副本列成待同步候选，归属判断不充分。本次已经按真实执行角色纠正。

## 生产已有更新实现，不能回灌主线旧代码

SEC 差异是最明确的一组。生产已增加 sec_latest_filings 共享 HTML/Atom 发现、issuer roster 分发、prepare_ingress、latest index 正文缓存、跨路径去重和请求阶段证据。HTTP 侧还有共享 global pacing、latest lane 上限及去除每请求 fsync。主线缺少这些后续增量，重新覆盖会移除它们。

因此 2b0819bc、dcd7333b、f749165b、9de5375b 对应的旧 SEC 代码行不属于新漏发布功能；9ea801e5 的连接池恢复主体已保留，当前差异来自后续 SEC 演进。Bus 的 manifsets/scheduler/schema/worker 纯生产增加也不是主线待发布项。

Fierce DIRECT 差异出现在 Bus 旧配置/正文副本。实际 Collector 源文件、BODY 正文文件已与 main 对齐，不能继续把这几行当成实际抓取路由的证据。数据库中的活动路由属于配置另一个层面，本轮没有修改或据此重新发布文件。

“生产有更新实现”依据具体新增逻辑和调用链判断，不只比较镜像创建日期或标签大小。

## 原 29 组提交的逐项终审

下表时间是原 Git 作者时间，北京时间，仅表示该增量何时开发完成提交。M1/M2/M3 的范围已在上面拆清，同一提交的其他子项可能已上线。


| 时间 | 提交 | 结论 | 核对依据 |
|---|---|---|---|
| 2026-10-24 19:09:37 | 2b0819bc | 生产有更新实现 | SEC latest index 复用、双路发现已上线，主线旧直取路径不能覆盖。 |
| 2026-10-29 00:47:49 | dcd7333b | 生产有更新实现 | SEC 共享限速和连接容量方案已替代旧拆分配额。 |
| 2026-11-16 21:49:40 | f749165b | 生产有更新实现 | 线上共享 pacing 原子替换去除逐请求 fsync，主线旧 fsync 不应回灌。 |
| 2026-12-07 05:32:14 | 12e0d167 | 已在实际角色发布 | Collector 的 lean_store 与主线完全相同。 |
| 2026-12-07 06:10:17 | 0e01c213 | 运维工具差异 | 手动 compact 的 live acquisition 复制，当前 daemon 不调用，暂无需替换运行容器。 |
| 2026-12-07 06:36:19 | a1f310bc | 运维工具差异 | migration status 对 compact-targets-active 的报告修正，非当前采集执行缺口。 |
| 2026-12-07 07:21:24 | 651df98a | 运维工具差异 | 手动物理 compact 的 schema-3 acquisition 保留路径，下一次 compact 应携带匹配脚本。 |
| 2026-12-07 08:11:27 | 29bfac5d | 确认未发布 M3 | Control worker 实际 read 仍每次 sqlite3.connect；Scheduler 内已更新副本不能代替 Control 服务。 |
| 2026-12-07 17:47:58 | 13f9a881 | 已在实际角色发布 | PageCalendar 实际由 API 创建，API 文件完全一致，Projector 的旧副本无需为此发布。 |
| 2026-12-07 17:54:52 | 0d7bdb22 | 已在实际角色发布 | 同上，ALL 历史窗口修复已经由 API 生效。 |
| 2026-12-07 21:41:15 | 180f8249 | 已在实际角色发布 | Collector 的 space_fcc、space_http 与主线一致。 |
| 2026-12-07 21:49:24 | 963f427b | 已在实际角色发布 | Collector 已有 FCC EDOCS 单请求预算。 |
| 2026-12-08 01:58:30 | a8081ac3 | 已在实际角色发布 | ActivatedRuntimeInputs 的实际消费者为 Scheduler，其文件与主线一致。 |
| 2026-12-08 09:23:27 | 9de5375b | 生产有更新实现 | SEC http 在生产已有共享全局预算与 latest lane，不是主线旧容量漏发。 |
| 2026-12-08 10:04:18 | 245c009b | 确认漏发布 M1 | Bus 和 BODY 发布事务均缺 data_json 比对，保护并发 Runtime 证据的补丁没有落到执行源码。 |
| 2026-12-08 10:36:50 | 98b9287a | 确认漏发布 M1 | Bus 和 BODY 的 known_head 仍在最终 normalized publication_match 前读取。 |
| 2026-12-08 18:13:22 | 9ea801e5 | 已保留且生产有更新实现 | SEC 连接池恢复主体在生产保留，差异来自后续 latest/global limiter，不应回退。 |
| 2026-12-08 18:37:14 | 7e1aa63c | 已在实际角色发布 | Collector 的 rss_http_race 完全一致，Bus 旧副本不执行 collection-plane 抓取。 |
| 2026-12-08 19:55:57 | 5b9badee | 已在实际角色发布 | Ro company-scoped wire parser 已在 Collector。 |
| 2026-12-09 00:46:43 | 53b6cb86 | 已在实际角色发布 | AUR 正文范围限定已在 BODY。 |
| 2026-12-09 01:59:04 | 40ac447a | 部分漏发布 M2 | Collector lean_store、Projector 的 outbox/projectors 均已发布；Bus/BODY 的 claim batching、fetch_round 合并与阶段字段未发布。 |
| 2026-12-09 03:24:54 | 6abae7bb | 已在实际角色发布 | Projector serving_fields 与主线一致；API 引入的 state_wire AST 相同，select 是写投影入口，不在只读 GET 路径重裁字段。 |
| 2026-12-09 05:56:53 | e9d060be | 部分漏发布 M2 | Collector 持锁优化已发；Bus bridge.prepare/prepare_publication 只读连接范围、binding 复用、retry_at 和拒绝记录事务调整仍缺。 |
| 2026-12-09 06:07:41 | 8e6cbec5 | 附随诊断未发 | bridge 中 acceptance_active 下的排队/开始时间，仅隔离验收启用；不单独视作待部署业务功能，可随 M2 保留。 |
| 2026-12-09 21:17:38 | 5e07a6a9 | 已在实际角色发布 | Collector 源配置/Nvidia/FT 与 BODY 医疗正文，以及两端 publisher_http 均与主线一致。 |
| 2026-12-09 21:54:06 | 83572da8 | 已在实际角色发布 | Collector lean_store 全文件与主线一致，Bus 所携旧副本不承担采集持久化。 |
| 2026-12-09 22:13:27 | 23d18709 | 已在实际角色发布 | Newswire 有界扫描与 baseline 修复已在 Collector。 |
| 2026-12-10 05:43:37 | bddb0ed5 | 已在实际角色发布 | Synoptic language=en 与共享缓存标识已经在 Collector。 |
| 2026-12-11 03:57:29 | 4ec88dac | 已在实际角色发布 | TDnet PDF 处理在 BODY 完全一致。 |

## 本地开发与证据范围

三个注册工作树已核对。main 的 W3 回测 5 个未提交源码文件和 aligned/output_schema 配套文件仍属于本地回放、schema 与评测开发，未并入 origin/main，不能视作已承诺生产上线却漏部署。历史报告、测试语料、一次性恢复脚本和保留分支也不自动构成待发布业务。

历史 quote-recovery、W1 Luna、账户额度、margin warning、手工定价分支的行为已经被当前主线或生产后继版本覆盖，不能重新部署旧分支。BE 清理竞态报告和前端 Failed to fetch 调查是调查/遗留事项，不是已有成品代码漏发。

证据均为当前镜像源码与只读元数据。没有执行真实交易或主动调用模型，没有业务数据写入。旧镜像只在 network=none、无数据卷的短时容器内读取源码。

- [角色矩阵](evidence/release-omissions-audit-20261217/role-matrix.json) 对比同一候选文件在 13 个实际角色中的版本。
- [关键路径核对](evidence/release-omissions-audit-20261217/verification-facts.json) 记录 API state_wire 一致，以及 Bus/BODY 缺失的保护与缓存条件。
- [29 组终审 JSON](evidence/release-omissions-audit-20261217/candidate-verdicts.json) 保留原项目标题、作者/提交时间、角色和文件。
- [当前源码差异](evidence/release-omissions-audit-20261217/current-differences.json) 保留具体增删行。
- [生产角色快照元数据](evidence/release-omissions-audit-20261217/production-current/metadata.json) 保留实际镜像、启动时间和缺失文件。
- production-current 下保存了对应原文件，production-source.zip 为本次交叉核对快照。

本次结论替代上轮报告中“未发布候选”的初步归类。三组确认缺口只形成清单，均暂未合入或发布。Bus/BODY 的现有 SEC 增量必须保留，后续如处理 M1/M2 应按增量合并，不能用整份 main 文件覆盖线上。
