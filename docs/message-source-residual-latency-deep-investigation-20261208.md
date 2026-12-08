# 消息源时效性能专项——剩余延时深入排查报告

日期：2026-12-08。范围：当前自然消息的系统内部执行延时；只读调查、根因诊断与优化价值评估。**本轮未修改产品代码、生产配置，未发布或重启服务。**

## 1. 结论与调查优先级

剩余延时确实存在，不能全部解释为前端旧样本、源站慢或服务器容量不足。本轮最重要的新发现是：**Collector 的历史 Plan 退役查询并未真正限定扫描工作量，在持有正常采集使用的 Writer 锁时运行，继而堵满共享 I/O 线程。网络已经返回、BODY 本身也很快的消息，仍可能在生成 Capture 之前等待数秒。** 这条机制有当前生产线程采样、实际查询计划和本地隔离复现三类证据。

上轮主要扩容和并行改造已生效。近期自然样本中，BODY 领取通常只有百毫秒，正文落定至 Stream 的 P95 已低于 1 秒；不能将当前大多数长尾继续归因于旧 Publisher=2、旧单 Pump 或旧 Soft Claim 活锁。

| 优先级 | 发现 | 证据强度、实际影响与可消除空间 |
|---|---|---|
| P0 | Collector 退役关联扫描 → Writer 锁 → 32 个 I/O 线程被占满 | **机制已证实**。30 秒自然采样中，查询在栈约 6.0 秒，其中约 5.4 秒出现 32/32 个共享 I/O 线程等待同一锁。最新采集版本窗口 44 个可拆解新文章中，8 个发现至 Capture 超过 5 秒。优先调查价值最高；历史每条 14–59 秒不能全部精确归给这一次查询。 |
| P1 | 首次 BODY 失败后，通用回退等待与整条路线重跑叠加 | **路线链和等待已证实**。Newsfile 约 30–33 秒包含首次失败约 16–17 秒、约 5 秒默认定时等待、第二次成功约 6–8 秒；Reuters 41 秒包含两轮 browser/reader。首轮内部失败的最细责任尚未全部闭合。 |
| P1 | 指标混合“最早发现年龄”和“连续处理时长”，首次 BODY 指标遗漏领取前及部分失败尝试 | **代码与实例闭合**。TheBlock 1094.969 秒是两次独立发现之间的空档加后一次处理；Newsfile 页面所示请求至结果只有约 4.6 秒，首次任务实际约 31 秒。不能据此误判任务持续挂起或 BODY 很快。 |
| P2 | Google 专用 Reader 路径没有应用 Pipeline 的阶段上限 | **实际调用和无网络隔离验证闭合**。阶段值 10 秒，传给 HTTP Client 的仍是 20 秒；自然 Reader 有 18.065 秒并最终 FULL 的样本。属于实际远端执行/客户端等待，不等于可无损删除 18 秒。 |
| P2 | 个别 Bridge/准备阶段、辅助控制读写仍有瞬时等待 | 存在 Capture→任务最大 10.742 秒、BODY→Stream 单例约 5.84 秒。后者已缩小至 decision-ready 之前约 5.44 秒，但不能仅凭累积指标认定是某个准备槽或高级去重预热。整体当前 P95 不支持重新推翻分发架构。 |

本报告只列优化空间及继续调查的价值，不指定修复实现、容量新参数或发布方案。正常网络访问、全文提取、必要认证及模型判断不能仅因超过 5 秒就认定为冗余。

## 2. 版本、样本与调查边界

### 2.1 以角色实际运行文件为依据

本地 main 为 `af8d9617cb03`，落后生产；没有用本地分支号替代实际容器版本。调查导出了选定调用链文件及 SHA-256。11:31:48 UTC 的生产角色如下，均无 OOM，容器 RestartCount=0（Bus/BODY 等未配置 Docker healthcheck 的角色不将空值解释为健康检查通过）。

| 角色 | 实际镜像前缀 | 镜像标签 commit | 启动 UTC |
|---|---|---|---|
| Collector | cf27c24cf079 | 3e725bed6100 | 12-08 10:56:27 |
| Bus | 3dded4d36b4a | 98b9287aa518 | 12-08 02:42:19 |
| BODY | bddcd8acf5f9 | 26749b25c677 | 12-08 10:28:27 |
| Site Access | 82a561ff0464 | 6388219a05c1 | 12-08 01:48:05 |
| API | 77aef37caa97 | cc5d3ecdd0ea | 12-07 22:26:56 |
| Projector | dad0fda18a5c | d3800056da18 | 12-07 01:09:49 |
| Web | 6b938661b0f1 | 13f9a881bca8 | 12-07 09:49:48 |

收尾复核发现其他任务于 11:57:38 / 11:59:38 UTC 分别切换了 BODY / Collector 至 `5b9badee65fe`，镜像为 `e691318e8a05` / `13c49a9925ed`。本轮没有执行该发布。再次从新容器导出文件比较：本报告选取的 Collector 8 个、BODY 9 个共享执行模块 SHA **全部不变**；此次变更集中于个别行业来源及目录，不改变本报告的锁、调度、重试及预算机制。**本文性能样本截至 11:33:24 UTC，不冒充 5b9 版本的新一轮性能验收。** 其他角色及 Owner 文件散列在收尾检查中保持不变。

### 2.2 统计窗口

快照时刻：**2026-12-08 11:33:24.763 UTC / 北京时间 19:33:24.763**。

1. 页面等价窗口：过去 24 小时，启用且有合法启用 Binding 的 162 个来源。分批读取实际 API 使用的 Read 事实，1377 条包含历史标记的事实中，**988 个同源去重的实时首发文章、72 个有实时首发样本的来源**。其余来源不能记作“0 秒”。
2. 上轮最终 Bus 发布后窗口：**12-08 02:45–11:33 UTC / 北京时间 10:45–19:33**，170 个实时首发来源文章。期间 Collector/BODY 有后续来源修复，不能称为所有角色完全同版本的 A/B。
3. 本轮初始最新 Collector 短窗：**10:56:28–11:33:24 UTC / 北京时间 18:56–19:33**，46 个实时首发来源文章，重点确认长尾仍存在于新采集版本。

后两窗按首次发现时刻限定；本次数据中与按首发时刻限定所得数量相同。P95 采用页面的 nearest-rank（`ceil(0.95*n)`）；报告补算的 P50 为通常的中位数。小样本 P95 常等于最大值，不能据此断言来源长期表现。

**这些是已正式发布文章队列，不是所有采集/BODY 任务的成功率样本。** 未匹配、受原有 FULL 门禁限制、未发布及窗口末未完成任务不进入 Stream 延时分母。也没有将每篇多 Ticker 的多次投递重复计算为独立文章。

### 2.3 轻量调查与证据位置

- 使用已有字段、时间戳、媒体尝试和 Site ACCESS_RESULT；按文章主键、来源/时间索引反查。24h API 等价查询分 11 批，单批约 0.015–1.098 秒，查询时间合计约 2.79 秒；无查询失败。单次读设置 query_only、短 busy timeout 和 progress-handler 截止。没有全库历史扫描。
- Bus 约 12.70 GB、Read 约 29.75 GB；未复制、压缩或扫描两库全量。Acquisition 约 40.33 MB；只做索引/查询计划检查及有界表计数，未执行生产 DELETE。
- Collector 自然现场仅采样 **30 秒、5 Hz、nonblocking**；无注入应用代码、无停止进程。采样约 11:46:22–11:46:52 UTC，有 138 个有效时点；短时采样存在开销和丢样，不拿它估计全天 CPU 比例。
- 两个隔离验证只使用本地临时数据库或假的 HTTP Client；无源站、模型及交易请求。没有临时后台诊断服务、持久统计表或自动任务。
- 临时上传的采样二进制和采样输出已从生产 `/tmp` 按准确路径删除。生产代码、配置和应用文件未写入。

可复核摘要：[结构化证据](diagnostics/message-source-residual-latency-20261208.json)。完整只读原始导出留在调查机 `D:/DoxAgentInvestigations/source-residual-latency-20261208/`；正文、完整 URL、网络身份配置不随报告重复发布。摘要保留版本、模块散列、统计、选中文章 ID、查询计划及隔离结果。

## 3. 页面指标是否代表真实内部延时

### 3.1 实时首发端到端

实际 API 调用链是 `api_v2/article_samples.py:select_article_facts_many` → `api_v2/source_catalog.py:aggregate_metrics` → Web `source-catalog.tsx:catalogMetrics`。

核心值为：

`同源文章最早目标 consumable_at − 最早目标 first_discovered_at`

窗口按可消费时间取滚动 24h；只把 `first_publish_kind=realtime` 纳入实时均值/P95。content_update、能力恢复和旧恢复分类另列；没有本窗数据时页面会另标历史值。它不是新闻发布时间到发现的外部传播延时，也不是“从轮询计划时刻”起算。解析发生在列表收到之后的部分通常计入；轮询调度及列表返回之前的等待通常不计入。**不能用该值证明轮询周期没有迟到。** 同样，最早目标可消费不代表所有 Ticker 均已完成，本文不据此宣称末目标无长尾。

Read 使用的是业务产生的可消费时间，不是 Projector 写 Read 的到达时间。因此投影慢会导致展示新样本较晚，不会把一个本来 2 秒的历史样本自动算成 20 秒。所选样本 Read 的 E2E 与 Bus 投递时间相符；本轮没有证据支持“当前数十秒主要是前端或投影虚增”。没有把未测量的 UI 传输/投影 lag 报成 0。

24h 确实混有旧版本，例如 Newsfile 约 101 秒、Business Wire 约 44 秒的 P95 受 12-07 样本影响。这些不能当作当前容量优化失效；但 12-08 最新短窗仍有 Newsfile 30–33 秒、Reuters 41 秒及多源发现后 5–14 秒的真实内部延时。

### 3.2 “首次 BODY 耗时”不等于首次任务完整墙钟

API 的首次 BODY 秒数为 `initial_result_at − initial_request_at`；不是 `initial_result_at − first_task_at`，也不覆盖首次建立到领取、物化、全部备用路线与定时重试的等待。首次请求开始时间缺失时不进入该耗时分母，缓存复用另列。

988 个首发文章中，699 个有 request_result、288 个缺请求开始时间、1 个 cache_reuse；新 Collector 短窗也有 5/46 缺失。故不能将页面 BODY 均值直接和 E2E 相减，得出剩余时间都在分发。失败浏览器尝试缺物理请求开始时间、后续成功尝试才有时间戳时，页面 BODY 值可能主要表现最后一次成功请求。Newsfile 样本 370146… 页面式请求→初次结果约 4.567 秒，而任务→初次结果约 31 秒，是具体反例。

正文或材料更新还会使当前 `first_task_at` / fetch 元数据与冻结的 `initial_result_at` 不属于同一处理代次。阶段分布排除了当前 `work_kind=content_update` 的 7 条，并将无时间或负时间保持为未知；没有将其钳制为 0。

### 3.3 Canonical 合并带来的 18 分钟离群点

TheBlock `99f6cde4fdff…`：

| UTC 时间 | 事实 |
|---|---|
| 09:49:08.771 | 最初 TheBlock 发现 |
| 09:49:18.680 / 18.789 | 首次任务建立 / 领取 |
| 09:49:21.185 / 21.295 | 初次结果 UNAVAILABLE / NO_PUBLIC_BODY |
| 10:07:08.779 | Google 独立发现另一个合法输入，后续 Canonical 合并到原文章 |
| 10:07:23.640 / 23.740 | 新一轮 FULL 完成 / 首次正式发布 |

页面 1094.969 秒确实等于首次发现到首次可消费的年龄；但中间不是某个 BODY 任务挂了 18 分钟，也不是已退役 capability_resume 又在工作。后一次独立发现至发布约 14.961 秒，最后结果落定至发布约 0.100 秒。

机制：原目标因独立新 FULL 材料重新具备处理条件，owner 仍是 `new_article`；发布时 SQL 按 owner `work_kind` 填首发类别，所以仍是 realtime。**当前类别没有区分“立即首发”与“已有终结后又被独立新输入接纳而首发”**。这是指标解释缺口，不足以认定重复发布、身份错误或该独立输入不合法；本轮不修改消息业务合同。

## 4. 真实分布与延时落点

### 4.1 近期首发分桶

| 窗口 | n | ≤5s | 5–10s | 10–30s | >30s |
|---|---:|---:|---:|---:|---:|
| 02:45 后 | 170 | 110 | 30 | 23 | 7 |
| 10:56:28 后 | 46 | 30 | 8 | 5 | 3 |

短窗仍有 16/46（34.8%）超过 5 秒，8/46（17.4%）超过 10 秒。并非“新版已经全都小于 5 秒”；同时两窗来源构成不同，不把比例变化作为优化效果对照。02:45 后七个 >30 秒为 TheBlock 1094.969、Trendforce 61.052、GlobeNewswire 44.058、Reuters 41.389，以及 Newsfile 32.603/31.826/30.367 秒。

| 最新 Collector 窗口来源 | n | P50 | P95 |
|---|---:|---:|---:|
| reuters_site_search | 1 | 41.389 | 41.389 |
| tmx_newsfile_massive | 2 | 31.485 | 32.603 |
| google_news_search_rss | 12 | 3.963 | 19.730 |
| tomshardware_rss | 2 | 8.661 | 15.267 |
| ibkr_news | 1 | 14.543 | 14.543 |
| globenewswire_massive | 6 | 3.275 | 14.228 |
| investing_ticker_news | 1 | 8.698 | 8.698 |
| yahoo_finance_news | 6 | 3.804 | 7.936 |
| barrons_ticker_news | 1 | 7.410 | 7.410 |
| prnewswire_massive | 3 | 5.766 | 6.133 |
| businesswire_massive | 4 | 3.985 | 4.908 |
| ledgerinsights_news | 1 | 4.183 | 4.183 |
| access_newswire_massive | 2 | 3.485 | 3.647 |
| enterprise_apps_official_rss | 1 | 3.510 | 3.510 |
| unmannedairspace_counteruas | 1 | 3.453 | 3.453 |
| wccftech_hardware | 2 | 2.637 | 3.281 |

### 4.2 可对齐代次的阶段分布

首发队列 170 个中，163 个当前 work_kind 为 new_article；其中个别字段缺失/不同代次不可比。短窗相应是 44/46。下表每行使用独立有效分母；P95 不能相加，分段中位数也不要求相加等于总延时。

| 阶段 | 02:45后 n / P50 / P95 / 最大 | 最新短窗 n / P50 / P95 / 最大 |
|---|---|---|
| 列表收到/发现→Capture | 163 / 0.089 / 6.299 / 59.022 | 44 / 0.072 / 6.299 / 14.018 |
| Capture→BODY任务建立 | 162 / 0.227 / 0.992 / 10.742 | 44 / 0.285 / 0.530 / 0.992 |
| 任务建立→首次领取 | 162 / 0.156 / 0.349 / 3.739 | 44 / 0.116 / 1.625 / 3.739 |
| 任务建立→初次结果 | 162 / 2.742 / 14.254 / 39.874 | 44 / 2.996 / 29.563 / 39.874 |
| 初次结果→首次Stream | 162 / 0.148 / 0.674 / 1082.555 | 44 / 0.140 / 0.754 / 1.000 |
| 当前采用结果→首次Stream | 162 / 0.170 / 0.719 / 5.872 | 44 / 0.166 / 0.897 / 1.051 |

“当前结果→发布”取最终采用结果的 `v2_body_completion.completed_at`，避免把前述独立新输入之前的空档全部算给分发。它不一定等于“初次结果→发布”，特别是 Canonical/后续材料场景。初次结果→发布长窗最大 1082.555 秒主要就是 3.3 节语义混合，不能归为 Pump 排队。

### 4.3 代表性样本链路

单位秒。`发现→任务` 包括发现→Capture、Bridge 接纳等；`任务→结果` 包含领取、物化、访问、路线失败/重试及结果提交。两列互不重叠；结果→发布取初次结果，同代次例外另述。ID 前缀可在结构化证据中定位完整主键。

| 文章ID前缀 / 来源 | 发现 UTC | E2E | 发现→任务 | 其中发现→Capture | 任务→结果 | 初次结果→发布 |
|---|---|---:|---:|---:|---:|---:|
| `8632d9f1cb7d` / yahoo_finance_news | 11:04:40.693 | 7.936 | 6.429 | 6.135 | 1.418 | 0.089 |
| `633010e520a2` / investing_ticker_news | 11:07:53.394 | 8.698 | 5.320 | 5.085 | 3.215 | 0.163 |
| `81aa55de73f8` / barrons_ticker_news | 11:07:32.921 | 7.410 | 0.171 | 0.007 | 7.132 | 0.107 |
| `2fee94f79411` / tomshardware_rss | 10:57:04.860 | 15.267 | 12.974 | 12.690 | 2.133 | 0.160 |
| `03d95230b3a8` / tomshardware_rss | 11:17:02.076 | 2.056 | 0.418 | 0.022 | 1.512 | 0.127 |
| `2f7cadf70073` / ibkr_news | 11:21:56.489 | 14.543 | 14.163 | 14.018 | 0.284 | 0.096 |
| `22ca9f196e6f` / globenewswire_massive | 11:01:32.343 | 14.228 | 7.291 | 6.299 | 6.696 | 0.242 |
| `982cb34c1c78` / trendforce_news | 07:28:00.320 | 61.052 | 59.202 | 59.022 | 1.635 | 0.216 |
| `f224f6974f6e` / globenewswire_massive | 07:01:32.241 | 44.058 | 38.276 | 37.341 | 4.679 | 1.103 |
| `370146e401d5` / tmx_newsfile_massive | 11:00:43.108 | 32.603 | 0.526 | 0.060 | 31.077 | 1.000 |
| `03518a6511df` / tmx_newsfile_massive | 11:00:43.108 | 30.367 | 0.526 | 0.060 | 29.563 | 0.278 |
| `de2ae19c5c0d` / tmx_newsfile_massive | 08:56:05.795 | 31.826 | 0.208 | 0.005 | 31.454 | 0.164 |
| `b0463b4d4e9b` / reuters_site_search | 11:02:40.057 | 41.389 | 1.370 | 1.039 | 39.874 | 0.146 |
| `bfb648ccbe08` / google_news_search_rss | 11:21:16.364 | 19.730 | 0.193 | 0.037 | 19.438 | 0.098 |
| `3b7563734441` / google_news_search_rss | 10:40:28.692 | 23.604 | 6.415 | 6.279 | 17.069 | 0.120 |
| `188494875fe9` / google_news_search_rss | 10:07:02.767 | 15.403 | 3.331 | 0.317 | 6.232 | 5.840 |
| `99f6cde4fdff` / theblock_crypto | 09:49:08.771 | 1094.969 | 9.909 | 9.834 | 2.506 | 1082.555 |

## 5. 根因一：Collector 历史清理的锁与线程池放大

### 5.1 真实调用和事务

当前生产 `collection_plane/worker.py:_maintenance_loop` 每次等待 30 秒后，在独立 `acquisition-retirement` 单线程执行 `store.maintain()`。这避免清理线程本身直接占解析池，但没有隔离共享的采集 Writer 锁。

`collection_plane/lean_store.py:maintain` 先 flush，随后 `connect(write=True)` 获取进程内 `_writer RLock`，执行 `BEGIN IMMEDIATE`。其中清理失效 Plan 的查询为三个按 `plan_id` 的相关 NOT EXISTS，检查 Work、Inbox、Hour 的引用，再 `LIMIT 128` 删除候选。

生产几何：3543 个 Plan、1304 个 Work、24349 个小时行、当时 Inbox=0。Work/Inbox/Hour 均无 `plan_id` 为首列的查找索引；Hour 主键为 `(work_id, plan_id, hour)`，不能当成 plan_id 查找已优化。实际 EXPLAIN 显示：外层 SCAN Plan，三个相关子查询分别 SCAN Work、Inbox、Hour。**LIMIT 只限制符合条件并删除的行，不限制为证明“不存在引用”而扫描的工作量。没有可退役项时也可能检查整个集合。**

正常 `finish`、`capture_page`、`read_current` 和 Plan 准备也使用 `_writer`。网络任务完成后会通过默认 `source-io` 32 线程池运行这些操作。Writer 被清理占住时，这些线程在 RLock 等待，继而占满默认池。`on_page` 中连 `normalize_unknown` 这种 EXACT 输入时可不执行 SQL 的操作也通过 `asyncio.to_thread`，只能在池外排队；部分解析、SDK 后处理及 Capture 准备同样受影响。

传播链为：

`低价值历史退役扫描持锁 → 正常 finish/capture/read 占住 I/O 线程等待 → 新列表已返回但解析/标准化不能及时执行 → Capture 晚产生 → BODY 和发布整体后移`

网络许可已经归还、HTTP512 也可能很空闲，事件循环还可能在 epoll 等待。这完全可以与“无持续积压、主机还有资源”同时成立。这里不是证明 SQLite 全局锁一直是主瓶颈；首先闭合的是**本进程锁与线程占位传播**，同时持有写事务会影响另进程的 Acquisition ACK。

### 5.2 当前自然现场证据

30 秒低频 nonblocking Python 栈采样中，维护线程在上述退役 SQL 的采样时点合计约 6.0 秒；其中 27 个有效时点、约 5.4 秒出现 **32/32 个 source-io 线程等待同一 Writer 锁**。其他大部分时段线程空闲，说明不是默认池始终处理不过来。主线程大量时点停在 select/epoll；没有证据把这一段归给总 CPU 不足。

采样包含空闲线程，所有线程权重相加不是 CPU 秒数；138 个有效时点也不足以推导全天阻塞占比或严格周期。这里只证明当前版本存在真实的数秒停顿及传播。

### 5.3 无生产副作用的隔离复现

在本地临时 SQLite 中使用导出的生产 `AcquisitionStore`，构造相同量级 3543/1304/24349 的 Plan/Work/Hour。所有 Plan 仍有引用，本次删除数量为 0。真实 maintain 运行约 **0.922 秒**；同时将 32 个 `read_current` 放进共享执行池，再提交无需 SQL 的 EXACT 标准化，后者等待约 **0.937 秒**，无竞争对照低于计时分辨率。无需网络或真正大量待删除数据即可复现。

隔离库硬件、缓存和引用分布不同，0.922 不是生产查询耗时预测；它验证“无删除也扫描”“维护锁占满线程后阻塞无 SQL 工作”的因果机制。上轮 96/225 req/s 容量试验覆盖正常 finish/小时 flush，但没有持续维护及历史 Plan 几何，故不能反证此问题。

### 5.4 长尾与对照

- 最新版本 Tom’s `2fee94f79411…`：发现 10:57:04.860，Capture 10:57:17.551，**12.690 秒在 Capture 前**；BODY 请求至结果约 1.338 秒，初次结果→发布 0.160 秒。同版本同源 `03d95230b3a8…` 总计 2.056 秒、Capture 前 0.022 秒。
- 最新 IBKR `2f7cadf70073…`：发现→Capture **14.018 秒**；BODY 已有原生材料，后续执行很快。14.543 秒总延时不能再归给 SDK 正文请求 12 槽不足。
- 最新 Yahoo `8632d9f1cb7d…`：总计 7.936 秒，Capture 前 **6.135 秒**，任务→结果只有 1.418 秒。
- 最新 Investing `633010e520a2…`：总计 8.698 秒，Capture 前 **5.085 秒**，任务→结果 3.215 秒。
- 较早同一机制窗口 Trendforce `982cb34c1c78…` 的 61.052 秒中，发现→Capture 59.022 秒；Globe `f224f6974f6e…` 的 44.058 秒中该段 37.341 秒。它们的时间落点已确认，但缺当时线程栈，不能声称一条退役 SQL 单独持续了 59 秒。

当前短窗 44 个新文章中 8 个这一段超过 5 秒，说明有跨来源业务影响，不是单源解析策略问题。下一轮优先价值是让历史工作不再支配正常采集执行机会；不是再增加 HTTP 容量或删除可靠 Capture。

## 6. 根因二：首次失败路线、默认等待与重复路线的叠加

### 6.1 Newsfile：不是持续准入活锁

当前三个 >30 秒正式发布均取得 FULL。11:00:43.108 同批两篇 `370146e401d5…` / `03518a6511df…` 分别 32.603 / 30.367 秒。

`370146…` 的同一 operation `body:browser:dc6f76c9554b3efa6581` 可连到：

1. 11:01:01.478 首次 Site 失败，TRANSIENT_TRANSPORT / SERVICE_UNAVAILABLE，记录约 16.233 秒；BODY 侧 browser 尝试约 16.659 秒。准入 queue_wait 仅 28ms。
2. BODY 的普通首次失败重试，没有有效 Retry-After 提示时 `_retry_after()` 使用默认 **5 秒**。下一次 Site 执行约 11:01:06.9 开始，与约 5.4 秒空档相符。
3. 11:01:14.481 成功，Site 总执行约 7.739 秒；browser_runtime 4.974 秒、Worker roundtrip 6.982 秒、页面取得 1.011 秒、导航 2.921 秒。global/worker/command wait 均为 0；这些字段有包含关系，不能相加。
4. BODY 落定后约 1 秒正式发布。

另一篇首轮 browser 16.519 秒，第二轮约 5.766 秒；08:56 的 31.826 秒样本也是首轮约 16.962 秒、再走正常重试。**约 5 秒是明确的技术定时等待，首次失败及再次执行则是真实耗时；不能把 30 秒全称为排队。**

同一自然波峰中另一个 Newsfile operation `body:browser:f5dd543add5d7a026d5e` 在资源竞争下收到带 2 秒提示的延期，随后使用已有 Anchor 成功；成功执行 1.249 秒、页面取得 8ms、导航 944ms。这说明共享容量与滚动推进确实在工作，也说明偶发真实页面准备/失败和单纯资源延期是不同路径。早前约 20 次空闲 Soft Claim 活锁并未在这些样本中重现。

尚未闭合：首轮约 16 秒错误内部究竟多少来自浏览器原生操作、Worker/RPC、异常重试及控制逻辑，失败事件没有成功路径同等细度的 stage_timings，现有日志不足。不能直接把 16 秒解释成固定两次 8 秒，也不能认定都由站点 JS 引起。继续调查价值中高：失败初次访问成本和无提示默认空档会跨多源复用，单纯增加页面不会自动去掉它们。

### 6.2 Reuters：执行预算耗尽被当作普通可延期路径再跑

`b0463b4d4e9b…`：11:02:40.057 发现，41.389 秒正式发布原有可用材料；任务→初次结果 **39.874 秒**，结果→发布只有 0.146 秒。

媒体尝试清楚保留两轮：browser 8.239 + reader 8.041 秒失败，随后 browser 8.260 + reader 8.028 秒失败；加通用重试定时空档及准备，构成约 40 秒。没有取得新 FULL，不是 Stream 串行消费 40 秒。

同一 browser operation `body:browser:5eec36a2d97d6b3e7f17` 在 11:02:51.584 / 11:03:13.246 两次返回 **BUDGET_DEFERRED / access_budget_exhausted**，Site 约 8.135 / 8.200 秒，显式 queue_wait 只有 6 / 1ms，均无有效重试提示。当前 `SiteAccessService._execute_deadlined` 把执行超时归为 access_budget_exhausted，Managed `_reason` 将其映射为 site_budget_deferred；后续 Reader 也超时后，Hub 仍可按整轮可重试结果再次跑路线。

这条分支混合了“真实准入资源不足”和“已经花掉一个执行阶段预算”；它们的重试价值不同。两次失败之间没有已知新有效材料的证据。Site 中 `network_ms≈8s` 不是物理网络发送的充分证明：外层超时也可能将未细分的剩余时间归入该字段，本例无物理 request_started，不作 wire RTT 解释。

当前 Reuters 列表轮询成功且通常几百毫秒，不能证明 BODY 路线能力同样健康。24h 无同源 <5 秒已发布对照，故不虚构 Reuters 低延时对照。这里调查的是共用预算/回队分类对端到端的影响，不开展 Reuters 抓取修复或改其 FULL/认证合同。

### 6.3 业务边界

上述普通瞬态失败重试不是已退役的 capability_resume，也不是首次能力恢复 15 秒有限等待。B90/T180 上限没有强迫所有任务等到 180 秒；本批长尾主要在远早于上限时已经支付了路线失败和重复执行成本。真实 Retry-After、正常资源竞争、独立备用路线，以及仍能获得 FULL 的正常重试均有业务价值，不能直接一并取消。

## 7. Google 专用访问路径与阶段预算的实际边界

`bfb648ccbe08…`：19.730 秒首发，任务→结果约 19.438 秒，Reader 调用 **18.065 秒**后取得 FULL，结果→发布约 0.098 秒。另一例 `3b756…` 总计约 23.604 秒，包含发现至任务约 6.415 秒（Capture 前 6.279 秒）、直接 HTTP 403 约 2.581 秒和 Reader 约 12.691 秒。

此路径不是普通 Site HTTP。`pipeline.py` 设置 Google Reader 阶段 cap=10（部分原业务路线不同），但 managed 模式外层 `_stage_budget` 的 asyncio deadline 取总墙钟；其 `STAGE_CAP` 仅由 Managed Site client 放进 execution_budget。`GooglePublicAccess.read` 直接调用自己的 httpx Client，使用 `remaining(20)`，后者只读总体预算而不读 STAGE_CAP。结果阶段 10 秒没有约束这一路专用 HTTP。

本地用实际相同模块、假 Client 验证：上下文 STAGE_CAP=10，传给 Client 的 timeout=20，无网络请求。实际专用连接池最大 16、空闲保留 4，不是历史 Google=4 的全生命周期限制；不能因为看到旧默认值就认定线上扩容未开启。

18 秒包含远程 Reader 服务/浏览器模式响应、可能的客户端等待；现存数据没有物理发送时间去拆这两者。样本成功取得 FULL，因此**不能断言 10 秒中断一定更好**，也不能把直接缩短 timeout 当作已证明的无损优化。此项价值在于明确实际执行政策和配置不一致，后续评价必须同时看发布时效与 FULL 成功率。

## 8. 上轮优化效果与剩余限制的实核

所有相关角色 `DOXAGENT_SOURCE_EXECUTION_CAPACITY=1`，必须结合 enabled 分支看有效值；源码中 `sized(旧值,新值)` 的第一个参数不是线上仍生效的配置。

| 环节 | 当前实现/有效容量 | 本轮结果与边界 |
|---|---|---|
| Collector 普通 HTTP | 共享角色 512；Client 实际执行池 16；闲置连接保留与最大执行数分开；Source/Client/Role 联合授予 | 未发现本批长尾由旧 24 池反复饱和解释。Capture 前阻塞发生在独立的锁/线程路径；没有证据支持继续单独扩大网络池。 |
| 采集执行 | 默认 I/O 32；配置读取独立 1；维护独立 1；每物理 Work 一个在途 | 独立维护线程不能隔离共享 Writer 锁；这是当前隐藏的有效容量归零点。 |
| CaptureBridge | 16 个独立在途，完成即补位，capture_id 幂等及 ACK 保留 | 当前短窗 Capture→任务 P95 0.530 秒；长窗仍有 10.742 秒孤立例，不能宣称永不阻塞。 |
| BODY Hub | 环境实际 64；先按 `min(空闲执行, 8−正在物化)` 滚动领取 | 没有一次先领满 64 再串行物化；物化完成即释放物化资格、唤醒补位。短窗任务→首次领取 P95 1.625 秒、最大 3.739 秒，通常约 0.1 秒。 |
| Publisher | 原按输入 hostname 的 FETCHING=2 硬限制已取消 | Google 不再仅因统一 news.google.com 输入被限制为两个完整生命周期。 |
| BODY 普通 HTTP / Site HTTP | 各 32；Site crawler HTTP 64 | 普通 HTTP 不强制转成浏览器式 2 秒延期；本次主要 30 秒样本是 browser 路径，不能拿 HTTP 扩容解释其首轮失败。 |
| Chrome | 全局 Page 16，BODY 专用 8，可借用；Site/Identity 的实际会话限制继续存在 | 上轮 Newsfile Site/Identity 已为 4；现场同波峰存在快速成功、带提示延期和独立失败，不是所有身份仍并发 1。页面取得本例约 1 秒、成功浏览器约 5 秒属于实际工作。 |
| IBKR | Collector 实际正文 SDK 12、独立线程 24；逐项耐久交接 | 其他容器残留 env=4 不是 SDK 调用角色的有效值。当前 IBKR 慢例在 Capture 前，不再重复归因旧批次 SDK 屏障。 |
| Bus 分发 | 独立文章最多 8；CPU 槽 4；正向准备 16；read 4 / prepare 8；JEV continuation 8 | 查询在 LIMIT 前排除活动文章；常驻 pump 不 await 整批；CPU 规则计算在线程执行资源，编译规则复用。短窗最终结果→Stream P95 0.897 秒。 |

这里确认的是实际代码、环境及自然样本效果，不是声称当前 40 个真实 Ticker 已全部通过峰值验收。没有人为制造新闻波峰，也没有按目标容量把网站请求加压。上轮已通过的隔离 40 目标规则/并发试验不重复执行。

## 9. 剩余 Bridge、准备与发布长尾

### 9.1 BODY→Stream 单例约 5.84 秒，不能再次笼统怪正则

Google/COHR `188494875fe9…`，发现 10:07:02.767，初次结果 10:07:12.330，首发 10:07:18.170。原始 Raw 中 `pipeline_trace.decision_ready_at=10:07:17.771`。

这把尾段再分为 **结果→decision-ready 5.440 秒**、**decision-ready→发布 0.399 秒**。regex_result=1，jev_result=null，不能解释成 JEV 模型等待。`prepare_publication` 在设置 decision_ready 之后才执行部分标准化和高级去重预热，因此不能再将整段 5.84 秒都归给该预热。

同窗 Bus 日志有大量 CaptureBridge 调用、部分写入/排队约 0.1–0.4 秒，以及累积 prepare_queue 上升；这些只证明波峰存在，不是该文章独立排队账本。decision-ready 之前还包含材料/配置读取、prepare 槽、判定推进及可能的辅助阻塞，已有字段无法唯一分摊。**目前定位到前置准备/推进阶段，具体责任保持未闭合。**

当前短窗初次结果→发布最大约 1 秒、P95 0.754 秒。故没有证据支持重新引入全局顺序屏障、多个 Writer，或推翻现有文章级并行。此项应保留少量真实异常样本继续观察，价值低于 Collector 锁和重复失败路线。

### 9.2 辅助 Heartbeat 仍可能同步阻塞

07:28 左右已有生产日志显示 `activation heartbeat deferred worker=bus`，实际栈为消费者 pulse → `bus_admission.pulse` → `heartbeat_bus_revisions` 的 `BEGIN IMMEDIATE`，报 database is locked。这不是正常采集必需的网络工作，也说明“无写入等待”并不准确。

该调用仍在调度路径同步发生，SQLite busy 等待存在阻塞事件循环的可能；但当前有界日志没有每次开始/结束、没有逐样本线程栈，**不能把具体 59 秒 Capture 前长尾或 5.84 秒发布长尾全部归给它**。后续若有等价慢例，优先利用现有日志与短时栈确认持续时间和影响范围，不需要建立新的高频控制审计账本。

## 10. 必要成本、可变等待与剩余未知

| 类型 | 已有证据 | 判断 |
|---|---|---|
| 不应支配业务的历史维护 | Plan 关联扫描持锁，32/32 I/O 等锁，隔离复现 | 明确非必要等待，跨源、随历史增长的风险高。 |
| 无有效重试提示时固定等待 | 普通失败 Hub 默认 5 秒，Newsfile 时间线吻合 | 技术性时间成本已闭合；应评价其是否带来额外成功价值，不能和源站明确冷却混为一谈。 |
| 相同失败路线反复执行 | Reuters 两轮 browser/reader 无 FULL；Newsfile 第二轮成功 | 两者不能一刀切。前者重复价值低的证据较强，后者重试确有业务成功收益。 |
| 页面准备、导航、Reader 响应、正文提取 | Newsfile 成功约 6–8 秒；Google Reader 18 秒后 FULL；Barron’s 7.410 秒中任务→结果 7.132 秒 | 不能仅按“超过 5 秒”删除；本轮未证明这些时间可全部优化，也未研究站点抓取策略。 |
| 突发领取/准备等待 | 个别 BODY 领取 3.739 秒、Bus 尾段 5.84 秒 | 短时拥塞确实存在，但没有证明 Hub64/prepare8 是长期主瓶颈，不盲目再扩容。 |
| 最早发现年龄、旧窗口和后续材料 | Canonical 18 分钟、24h 旧版本样本、firstBODY 请求时间缺失 | 统计解释须分开；不从图表离群值直接推导持续阻塞。 |

剩余不确定性包括：历史 37/59 秒 Capture 前延时的全部组成；Newsfile 第一轮失败的 Worker 内细分；Reuters 8 秒阶段的精确执行责任；Google Reader 远端时间与本地 Client 等待比例；少数 Bridge/准备尾延时的唯一责任；新版本全天及自然高峰频率。本轮已经闭合跨源最有价值的共同机制，不为追求这些未知的精确百分比扩大扫描或制造线上压力。

## 11. 后续决策所需的最小证据

1. 优先围绕已证实的 Collector 维护阻塞评价消除等待的价值；验证应覆盖实际历史 Plan/Hour 几何与维护同时发生的正常采集，而不是只跑空库 finish 吞吐。业务边界仍是游标、分页、Capture 耐久交接及 ACK 正确性。
2. 普通首次 BODY 的失败后重试，应把首轮失败、真实准入延期、默认回退空档、独立备用路线和第二轮成功分开评价。不能拿最终成功请求的短耗时代表整个首次任务，也不能因无效失败样本而牺牲已验证成功的正常重试。
3. 对少数 Bridge/prepare 长尾继续使用相同 ID/trace 的短时观察即可；在没有机制证据前，不增加复杂调度层、状态机或永久诊断持久化。
4. 页面 SLO 对照必须固定版本窗口、代次和业务类别，保留未完成/未发布样本的分母说明。Literal 首次发现年龄与连续处理墙钟各有用途，不通过偷偷删除 18 分钟样本“改善”数字。

这些是调查价值排序与验证边界，**不是下一轮正式优化实施方案**。本轮没有修复、发布或业务规则变更，也不宣称自然长尾已消除。

## 附录 A：有实时首发样本的来源分布

来源集合为 11:33 UTC 有效配置快照。单位秒；`—` 表示窗口无首发样本，不表示零延时。全体 24h 值保留旧版本影响，02:45 后值用于缩小当前机制观察。部分来源随后由其他任务停用/调整，不能将本表解读为 12:03 后的订阅清单或故障修复结论。

| source_id | 24h n | P50 | P95 | 02:45后 n | P50 | P95 |
|---|---:|---:|---:|---:|---:|---:|
| theblock_crypto | 9 | 2.358 | 1094.969 | 4 | 4.418 | 1094.969 |
| decrypt_crypto | 6 | 1.808 | 313.416 | 0 | — | — |
| tmx_newsfile_massive | 21 | 15.341 | 101.629 | 3 | 31.826 | 32.603 |
| trendforce_news | 6 | 3.616 | 61.052 | 2 | 31.008 | 61.052 |
| businesswire_massive | 27 | 3.928 | 44.093 | 5 | 3.928 | 4.908 |
| reuters_site_search | 3 | 39.236 | 41.389 | 1 | 41.389 | 41.389 |
| rg_prediction_markets | 4 | 3.450 | 30.020 | 0 | — | — |
| digitimes_semiconductors | 13 | 12.195 | 25.490 | 7 | 12.195 | 15.069 |
| prnewswire_massive | 54 | 3.235 | 25.145 | 13 | 2.277 | 6.514 |
| nasa_2026_releases | 10 | 12.640 | 25.035 | 0 | — | — |
| google_news_search_rss | 144 | 4.664 | 22.557 | 24 | 6.654 | 22.557 |
| globenewswire_massive | 100 | 3.372 | 22.151 | 21 | 3.720 | 14.228 |
| lakehouse_platform_official_rss | 3 | 3.578 | 20.983 | 0 | — | — |
| siliconangle_ai | 6 | 2.599 | 20.824 | 0 | — | — |
| ibkr_news | 45 | 8.374 | 20.262 | 1 | 14.543 | 14.543 |
| thefly_ticker_news | 18 | 0.901 | 19.722 | 1 | 1.005 | 1.005 |
| investorshub_ticker_news | 8 | 4.772 | 19.693 | 0 | — | — |
| fda_release | 1 | 18.444 | 18.444 | 0 | — | — |
| investing_ticker_news | 45 | 5.866 | 17.825 | 4 | 10.236 | 14.789 |
| finnhub_company_news | 3 | 6.485 | 17.081 | 0 | — | — |
| barrons_ticker_news | 29 | 8.187 | 16.095 | 1 | 7.410 | 7.410 |
| tomshardware_rss | 12 | 2.516 | 15.267 | 3 | 2.281 | 15.267 |
| unmannedairspace_counteruas | 7 | 3.453 | 14.611 | 4 | 3.582 | 14.611 |
| sdxcentral_news | 2 | 10.732 | 13.871 | 1 | 7.593 | 7.593 |
| benzinga_news | 3 | 0.975 | 12.907 | 0 | — | — |
| access_newswire_massive | 14 | 4.295 | 11.951 | 3 | 3.322 | 3.647 |
| yahoo_finance_news | 138 | 2.825 | 11.805 | 24 | 3.486 | 9.473 |
| ctee_semiconductor | 2 | 10.203 | 11.715 | 0 | — | — |
| huggingnews_rss | 27 | 3.831 | 9.977 | 3 | 9.493 | 9.977 |
| sifma_advocacy_press | 1 | 9.289 | 9.289 | 0 | — | — |
| ssc_newsroom | 1 | 7.722 | 7.722 | 0 | — | — |
| army_news_rss | 1 | 7.402 | 7.402 | 0 | — | — |
| quantum_computing_report | 17 | 2.199 | 7.349 | 13 | 2.085 | 7.349 |
| nbis_official_actor_rss | 3 | 2.059 | 6.764 | 1 | 2.059 | 2.059 |
| ars_space | 1 | 6.762 | 6.762 | 0 | — | — |
| register_software_cloud_security | 4 | 3.882 | 6.546 | 0 | — | — |
| aviationweek_rocketlab | 4 | 4.345 | 5.733 | 0 | — | — |
| wccftech_hardware | 15 | 2.736 | 4.933 | 5 | 3.137 | 4.566 |
| quantum_zeitgeist | 16 | 3.083 | 4.916 | 2 | 4.583 | 4.916 |
| evtol_insights_news | 1 | 4.784 | 4.784 | 0 | — | — |
| corporate_ir_press_releases | 7 | 1.931 | 4.687 | 0 | — | — |
| power_magazine_energy | 2 | 4.237 | 4.682 | 0 | — | — |
| war_zone_air | 3 | 3.334 | 4.511 | 0 | — | — |
| exchange_infrastructure_press | 1 | 4.209 | 4.209 | 0 | — | — |
| ledgerinsights_news | 5 | 3.780 | 4.183 | 1 | 4.183 | 4.183 |
| dcd_infrastructure_rss | 20 | 2.485 | 4.163 | 2 | 2.371 | 2.553 |
| enterprise_apps_official_rss | 4 | 3.436 | 4.157 | 2 | 3.436 | 3.510 |
| smm_critical_materials | 3 | 2.752 | 4.151 | 2 | 1.834 | 2.752 |
| quantum_insider | 18 | 2.574 | 4.030 | 9 | 2.405 | 4.006 |
| coindesk_crypto | 11 | 2.892 | 3.946 | 1 | 2.455 | 2.455 |
| siliconangle_software | 2 | 2.477 | 3.750 | 0 | — | — |
| technews_hardware | 1 | 3.366 | 3.366 | 1 | 3.366 | 3.366 |
| data_center_frontier | 3 | 2.128 | 3.258 | 0 | — | — |
| marketsmedia_exchanges | 3 | 2.292 | 3.132 | 3 | 2.292 | 3.132 |
| utility_dive | 3 | 2.122 | 2.901 | 0 | — | — |
| breakingdefense_space | 1 | 2.284 | 2.284 | 0 | — | — |
| world_nuclear_news | 4 | 1.875 | 2.220 | 0 | — | — |
| unchained_crypto | 1 | 2.212 | 2.212 | 0 | — | — |
| fiercebiotech_biotech | 3 | 1.501 | 2.182 | 0 | — | — |
| ans_nuclear_newswire | 4 | 1.885 | 2.123 | 0 | — | — |
| nsf_news | 1 | 1.945 | 1.945 | 0 | — | — |
| x_official_posts | 51 | 0.402 | 1.903 | 1 | 0.263 | 0.263 |
| spacecom_launches | 1 | 1.895 | 1.895 | 0 | — | — |
| ionq_quantum_actors_rss | 1 | 1.576 | 1.576 | 0 | — | — |
| sec_edgar | 1 | 1.532 | 1.532 | 0 | — | — |
| trendforce_press_releases | 1 | 1.444 | 1.444 | 1 | 1.444 | 1.444 |
| defensescoop_drones | 1 | 1.339 | 1.339 | 0 | — | — |
| etnews_rss | 1 | 1.277 | 1.277 | 1 | 1.277 | 1.277 |
| dod_contracts | 1 | 1.187 | 1.187 | 0 | — | — |
| airspaceforces_space | 1 | 1.120 | 1.120 | 0 | — | — |
| sbcamericas_prediction_markets | 3 | 0.877 | 1.107 | 0 | — | — |
| cointelegraph_crypto | 2 | 1.041 | 1.063 | 0 | — | — |

## 附录 B：主要生产代码定位

下列行号以本轮导出的实际生产文件为准。Bus/API 与本地选中模块相同；Collector/BODY 的实际文件散列和收尾比对见结构化证据，不能从本地整体落后推断某个修复线上缺失。

| 模块 | 关键位置 | 用途 |
|---|---|---|
| `api_v2/article_samples.py` | 57–80、98–139 | 同源全局最早发现/可消费、滚动窗口、首次 BODY 与历史字段 |
| `api_v2/source_catalog.py` | 90–129 | realtime 过滤、均值、nearest-rank P95 |
| `frontend/v2/src/pages/source-catalog.tsx` | 96、273–330 | 页面标签、样本窗和分离分类显示；后端事实是数值依据 |
| `message_bus_v2/collection_plane/lean_store.py` | 115–151、458–519、639–658、701 | 写锁/当前读取、capture/finish、相关退役扫描与标准化 |
| `message_bus_v2/collection_plane/worker.py` | 398–408、约525 | 独立维护线程与共享 I/O 的 on_page 准备 |
| `message_bus_v2/execution_capacity.py` | 14–17 | 默认 source-io 32 线程 |
| `message_bus_v2/publisher_http.py` | 89–132、约240–249 | 联合授予及 HTTP 角色容量 |
| `content_enrichment/service.py` | 245–258、294–322、约755–797、1023–1025 | 物化滚动补位、Hub 领取、失败回队及默认 5 秒 |
| `content_enrichment/pipeline.py` | 53–65、208–230 | 总墙钟/阶段 cap 与 Google 专用路线分流 |
| `content_enrichment/google_access.py` | 90–107、127 | 专用 Client 16/idle4、`remaining(20)` |
| `content_enrichment/transport.py` | 62–78 | remaining 读取总体预算而非 STAGE_CAP |
| `content_enrichment/managed.py` | 72、141、169–182 | Site 阶段预算传递与 budget-deferred 原因映射 |
| `site_strategy/service.py` | 1851 起 `_execute_deadlined` | 共享 Site 操作执行预算和超时结果分类 |
| `message_bus_v2/live.py` | 329–332、508、556–581、663–690、716–731 | CPU/正向容量、活动候选排除、独立文章与 continuation |
| `message_bus_v2/storage_lane.py` | 26–27、120–148 | read4 / prepare8 及累积排队计时 |
| `message_bus_v2/live_repository.py` | 1338、约1558/1686 | decision-ready 与首发类别落库 |

前序材料：[前置勘察](message-source-latency-execution-prestudy-20261208.md)、[上一轮深入排查](message-source-latency-execution-deep-investigation-20261208.md)、[开发发布验收](message-source-latency-development-release-acceptance-20261208.md)。本文用最新自然样本修正归因，不将前序受限来源故障和旧容量结论直接沿用为当前结论。
