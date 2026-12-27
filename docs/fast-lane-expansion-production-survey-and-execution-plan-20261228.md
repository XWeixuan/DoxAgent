# DoxAgent Fast Lane 扩围开发方案与生产勘察

**2026-12-28 · 评审稿 · 仅勘察与设计**
依据为用户附件 `DoxAgent-Fast-Lane-Expansion-Requirements-20261228.md`、[第一轮成本评估](fast-lane-expansion-cost-and-scope-assessment-20261228.md)、[第二轮身份词回放](fast-lane-massive-issuer-identity-replay-20261228.md)及新取的运行镜像、Bus、Runtime、Worker 记录。未改产品代码、订阅、监测词、生产配置或部署，未发起模型、下单或压力测试。以下阈值、字段和发布步骤均为建议。

## 1. 决策摘要

**建议按 44 个 ticker 准备规则，目标覆盖 10 源，首发维持 Fast 2+2、普通 6。先验证同稿去重和共享预热开销，再逐批放开新增 27 个。** 不统一剔除个股 IBKR、原增量前五或 GlobeNewswire。以原名单 17 个为对照，暂停和关闭的绑定继续生效。

| 决策依据 | 结果与取舍 |
|---|---|
| 修复后真实到达，12/23、12/24 两个交易日 | 374 个合格 Case 固定不变。Fast 13 → 80，普通 361 → 294。日均 **净增 Fast 33.5**，其中 19.5 个原已进 W3，14 个原本归档。个股 IBKR 贡献 20 个/日。 |
| 业务较密集的历史压力参考 | 用现行 IBKR 组装逻辑重算旧样本、套用当前启停后，10 日净增 Fast **78.8/日**，净增 W3 约 **38.0–38.5/日**。这是容量情景，两日样本含提前收市，两个数不能平均或视作预测区间。 |
| OpenAI 订阅与其他开销 | 两日折日，Sol 新增 14 个 Trade，另有 18 个原普通 Sol 提到 fast 档，预计再增 14 个 Luna Operations。B 分支另增 33.5 个 DeepSeek Trade。W1/W4 原 API 请求减少 79 次/日，不能用于抵扣订阅。详见第 5 节。 |
| 首稿问题 | 29 条明确去重记录中有 2 条后稿满足候选 Fast，重构的先稿均满足，未发现普通先稿挡住后稿的实例。DJ 输入中仅 1 组个股与 BroadTape 同 ticker 同材料，不能证明长期风险为零。不加计时等待、重开 Case 或运行中升级。 |
| 反方向的风险 | 发现 3 组 IR 与通讯社疑似同稿已各建两案。两组 ONDS 后稿过去由 W1 判 OLD，分流后会绕过 W1。放量前须用第 4 节的三组原样本验证，避免把已有重复变成额外双分支研判。 |
| 预热与时效 | 自然 13 案 26 次领取中 24 次 READY。首个有效分支结果 13/13 在 25 秒内，主决策提交 10/13 在时限内，3 次超时均为 NO_TRADE 收口，其中 2 次双方命中库存。3+3 可以减少冷缺失，无法解决全部尾延时。 |

**先明确两处配置语义。** 一是已有完整召回时不能直接把 Fast 词并进去。98,151 条 IRRELEVANT 目标记录中有 16 条能命中 Fast 候选词。二是 SMMT 当前有 14 组 Massive 规则，含竞品与治疗领域词。按附件显式复制，保留暂停，恢复前单独审阅。建议沿用下面的完整召回约束和恢复检查，避免静默扩权。

## 2. 生产基线与实际代码路径

### 2.1 核验范围

北京时间 12/28 02:03–02:18 完成主要取证，02:29 复核关键镜像、名单、词表版本及暂停状态未变。通过只读 Docker inspect、运行容器内文件、SQLite `mode=ro` 和 `query_only` 取证。运行概览显示投影存在历史缺口，统计回到原生表和 Native 引用。按角色抽取 307 个 Python 文件实例，另核对设置、API 合约等关键文件。镜像与工作树按换行归一后比较。完整清单、附件和输入摘要见 [scope.json](evidence/fast-lane-expansion-plan-20261228/scope.json)。

| 角色 | 运行镜像前缀 | 结论 |
|---|---|---|
| Bus | `a2a40a897cc5` | 166 个文件中 38 个与本地不同，含 `live_repository.py`、`ibkr_news.py`、`press_streams.py`。匹配、发布、去重均以 Bus 镜像为准。 |
| Collector / Enrichment | `6bb9582c8b51` / `f7594db51876` | Collector 运行的两个 IBKR 入口另核，与本地相符。角色之间的 Bridge 和正文模块存在差异，不用一份检出覆盖所有服务。 |
| Scheduler / Worker | `ff0ab11883e1` / `648abaf533f9` | 准入、冻结、Fast 执行及库存关键文件已核对。Scheduler 整份 settings 与本地不同，已单独核对 Fast 字段。Worker 35 个文件与本地相符。 |
| API / Control / Initialization | `398c5cc46f47` / `6f3af3abc50a` / `f35debf60df6` | 核对监测词模型、写入与读取依赖。API 镜像内也有 Control 代码，按实际调用角色发版。 |
| Web | `6750369a0a14` | 运行包中存在 massive_l2。界面改动定位依据本地 TS 和已核对 API 合约，未证明线上压缩包与本地源码逐字一致。 |

- Scheduler 为 `ENABLED=true`、`SHADOW_ONLY=false`。已含 `tmx_newsfile_massive`，无需重复加源。无年龄或决策时限覆盖，默认 `max_age=None`、25 秒。普通 `W3_FAST_SOURCE_IDS` 仍为 IR、SEC，与跳过 W1/W4 的 Fast Lane 分开。
- 初始化活动版本 44 个均 LIGHTWEIGHT。Runtime 37 个 RUNNING 且允许接纳，7 个 PAUSED 为 ABSI、ANNX、IVA、KOD、ORKA、SMMT、XENE。当前实际运行的原名单 11 个，新增可运行 26 个。
- 十源均为 production。44 × 10 中 **428 组**启用且轮询开启，全部是 immediate 模式。ANNX、BIOA、MNOV、ORKA 的 BroadTape、Synoptic、TMX 共 12 组关闭。去掉暂停后 **364 组**启用，名单变更不改这些绑定。NWD 的独立绑定不计入。详见[逐标的版本与大小](evidence/fast-lane-expansion-plan-20261228/terms-inventory.csv)。
- 生产还有 Bloomberg、The Information、Financial Times 等其他 Massive 来源，共享完整词表。本轮不扩它们的 Fast 资格，不让它们额外扫描 Fast 词。

### 2.2 从监测词到交易的调用链

下列文件均在 `src/doxagent/`，行号为核验版本附近位置，开发时按函数名重新定位。

| 环节 | 现场机制与本次接点 |
|---|---|
| 监测词与绑定 | `message_bus_v2/monitoring_terms.py:95–244` 的 TickerMonitoringTerms、validate_terms、MonitoringTermsService.apply/get/history 管理版本。BusModel 禁止未知字段。语言取决于启用绑定，规则组必须有正向条件，校验 regex、组 ID，整份规范 JSON 上限 65,536 字节。新版本插入 revisions 并切换 current_revision，使用 expected_revision。没有独立 Fast 词。 |
| 写入口 | `api_v2/monitoring_terms.py` 提供 GET、POST validate、PUT。`v2_control/monitoring_terms.py:150–220` 处理 If-Match 和幂等回执，当前仅为 massive_l2 做省略继承。CLI validate/apply 读取 YAML/JSON，show 输出外层 revision 和 terms，test 仅测普通 l2。旧脚本全量重写可能丢新字段。 |
| 配置与获取 | `collection_plane/config.py` 的版本触发器监听当前 revision，配置加载按运行状态和启用绑定筛选，并用 WAL 快照读词。L1 搜索、普通分发 l2、Google 的 require_relevance、绑定 extra_relevance 各有独立语义。可复用 Google 的二次判断位置，不能将其拒绝投递的逻辑套给个股。 |
| 正文、匹配 | `live.py:_prepare/_prepare_batch_scoped/_match_article/process/publish` 先复用 result_ref、清理正文、按配置版本缓存 terms 和绑定，同稿共享 PreparedText。`relevance.py` 按字段 NFC 与空白归一，语言再 en，组间 OR、组内 any/all/none，编译结果可复用，单项超时 20ms。Massive 按 massive_l2，不用 JEV 补收。缓存阳性和 raw_id 的分支可提前 publish。NWD 有独立 process。 |
| 业务身份与发布 | `live_repository.py:1292–1751` 在写事务外解析 known、别名、指纹、完整正文保护及特征。原身份字段可沿用 known。未改变正文/标题可直接返回。已发布同一 standard_id 时可更新内容版本，但不再建第二个 Stream。提交要验证 epoch、binding、正文 revision、result_ref、词表及原有控制权。 |
| 消息物化 | `message_bus_v2/service.py:_standardize` 传递 raw.metadata。Standard 与 MaterializedStreamMember 都有 metadata，普通 SourceMessageEnvelope.from_stream_item 仅拣出部分版本字段。首次 REALTIME claim 在 `persistent_runtime_v2/message_content.py:prepare_message_inputs` 已重读最新 Standard 并核对成员，当前只替换 snapshot，非任意 metadata。这里要同步取出同版匹配证据。 |
| 冻结 | `coordinator.py:_case_task_inputs/_case_guarded` 处理交易周期和接纳时间。`journal.prepare_claimed` 在原 inputs_ready 事务内固定输入。`service.py:532,825` 先查已有 Case，有则返回或恢复，只有新 Case 才评估 FastLaneConfig.admits 并在 save_admitted_case 前 freeze。created_at 来自 admitted_at，领取和准备时间占用时限。 |
| 路由和输出 | Fast 由宿主构造 NEW，跳过 W1/W4。普通 LIGHTWEIGHT 并行跑 W1 和适用 W4，只有 NEW 且未被有效 DROP 才进 W3。W4 失败沿用放行，个股 IBKR、IR、SEC 豁免 W4。`fast_execution.py` 的 A 为 Sol high fast，B 走 OpenRouter DeepSeek，未过期的首个有效 LONG/SHORT 才能抢占主提交，NO_TRADE 在竞赛收口处理，A 线程可交接 Operations。保留现有 Effect、ACK、租约、意图释放和过期约束。 |

## 3. 统一分流规则

| 范围 | 完整投递条件 | 满足原有 Fast 开关、名单、模式和权限后的去向 |
|---|---|---|
| `globenewswire_massive`、`businesswire_massive`、`prnewswire_massive`、`access_newswire_massive`、`tmx_newsfile_massive`、`synoptic_prnewswire`、`ibkr_broadtape_press` | 保留完整 Massive 召回与原正文要求 | 完整召回阳性且 Fast 词命中才加速。仅完整阳性走普通。原有 17 家及 SMMT 初始显式等价。 |
| `ibkr_news` | 保留 BY_TICKER 合法投递，**不要求 massive_l2** | 独立匹配同一 ticker 的 Fast 词。未命中、缺词、超时或证据不可信均普通。医疗名单也适用。 |
| `corporate_ir_press_releases`、`sec_edgar` | 原 BY_TICKER | 不依赖 Fast 词。仍受总开关、排除和原有准入限制。 |
| 其他源、CLOSED、非 LIGHTWEIGHT、名单外 | 原有机制 | 不获得本次加速。暂停、停订、无权限依旧禁止，不用普通路径绕过原门槛。 |

只有一个合法投递、一个 ticker 判定、一次 Case 接纳。关闭 Fast 或排除来源只取消加速。Fast 不命中不改变普通 W4 豁免、普通 W3 档位及其他业务。不新增原发年龄阈值、正文等待、模型前筛、自动解除暂停或把无证据的老消息默认为命中。

## 4. IBKR、跨源去重与先到代表

### 4.1 先分清四种身份

1. **订阅和物理输入。** `ibkr_news.py:_subscribe` 个股使用 STK/SMART、各自 conId 与供应商代码，BroadTape 使用 `__broadtape__`、NEWS、DJ:N_PRL、conId 86710292，两者均走 tick 292。`press_streams.py:BroadTapeStream` 复用 gateway、正文完成和 SDK 缓存，BroadTape 的 deliver 信号量为 2。不要把频道 ID 当作独立新闻，也不要改 SDK 并发。
2. **材料和组装。** `ibkr_identity.py`、`wire_stories.py:prepare/materials` 只处理有相应证据的 DJ 频道。频道前缀不同可共享原稿尾号、日期与作用域。相同时间且内容摘要一致也可归并。用真实 SDK 结果时间防旧缓存覆盖新版本。120 秒是分篇候选检索范围，非等待时长。需唯一根、连续篇号、MORE/END、同语种且无冲突，最多 32 篇。缺篇仅按现有可信原稿补全路径处理，完整单篇和有效 Flash 不等后稿。
3. **Article 与目标。** 材料可共享，来源自己的目标、绑定和 admission 保留。`live_repository.py:accept` 交给 `dispatch_store.py:accept_target` 处理 (article_key,ticker)。未有 raw_id 时，direct 或旧绑定失效可换来源。只有指定状态会重置，已经 IRRELEVANT、NO_PUBLIC_BODY、DEDUPLICATED 的冷记录不能假定被新 direct 唤醒。已有 raw_id 时不会按 Fast 命中改写所有者。Target 既可能在 live_deliveries 里，也可能在批次或冷记录内。
4. **发布和 Case。** 硬身份先经 publication_match、别名和正文指纹。生产 `ibkr_news.advanced_dedup_enabled=false`，其余九源为 true。个股仍有前两层和硬身份去重，不能据此断言它一定能或一定不能挡掉 BroadTape。共享 PublisherDeduplication 复用发布商声明、URL、标题、完整正文相似度，普通索引按 ticker、delivery_mode、语言、访问域隔离，TTL 12 小时、正文池 32 MiB。版本变化、不同稿号事实变更保护及 NWD 独立缓存不变。发布成功后才 remember，epoch 变化重备。Fast 不参与去重 key 或抢占顺序。

### 4.2 实际顺序复核

按 ET 12/23 02:00 至 12/27 02:00 提取，含停市期间对照。按 first_seen 取 2,915 个十源 Article，目标共 105,157 条，包含 98,151 IRRELEVANT、6,549 NO_PUBLIC_BODY、428 PUBLISHED、29 DEDUPLICATED。428 次发布对应 427 个唯一 standard_id，其中 374 REALTIME、53 CLOSED。AUR 的两个 Synoptic Article 共用一个 standard_id。此处 428 次发布与上文 428 组配置数量恰好相同，分母不同。

| 检查 | 结果与边界 |
|---|---|
| 留存的 DJ 输入 | 504 条，按 observed_at 和 acquisition_committed_at 各重放一次运行版 WireStories，分别得到 189 个已完成材料身份、4,794 个材料 × 目标组合，含 27 个多篇材料。29 个带 MORE 的非 Flash 根中 2 个未形成完整输出。首个可用材料未命中而后续同身份命中的组合为 **0**。不把尚未齐篇的原始分片算作普通首稿。 |
| 已进入 Case 的分篇 | 冻结记录里找到 CEG 三篇 BroadTape、INTC 两篇个股，两者首篇和组装后都未命中 Fast。缺片、异常版及没有保留的替代正文无法据此证明无损。 |
| 同 ticker 双路 | 仅 **AUR 一组**。12/23 ET 10:48:59.924 个股 listing 先见，10:49:08.724 两路进入采集，首份正文结果 10:49:09.074，个股 Capture 10:49:09.209、BroadTape 10:49:09.216。最终 BroadTape 的 Stream 在 10:49:10.248，Case 在 10:49:10.684，Synoptic 在 10:49:11.189 被压掉。四条 DJ 输入、两个频道，双方候选均命中。采集先见与最终代表是两个时间点。 |
| 高级去重 | 用 11 个 ticker 同作用域的前 12 小时 307 条 Stream 成员及 22 个待判材料，按发布时间与去重决策时间重跑生产特征。29/29 找到匹配代表，10 次发布商、14 次正文、5 次标题。27 个后稿未命中 Fast，2 个命中，AUR 对应 BroadTape、INTC 的 TMX 对应 GlobeNewswire，先稿也都命中。**观测损失 0/2**。冷记录没有永久保留完整 gate 和代表，属于重建，非原始审计回执。 |
| 其他共享来源 | 444 个 Article 有多个真实 origin，主要为 PRN 与 Synoptic。7 个兼有 Google，Google 都在白名单来源之后。反向再查同期归到其他主来源、同时有白名单 origin 的 Article 为 0。保留期边界外更早的 Article 及没有形成记录的输入未覆盖。 |

[去重逐条重建](evidence/fast-lane-expansion-plan-20261228/dedup-reconstruction.csv) · [修复验收](ibkr-story-integrity-development-release-acceptance-20261223.md) · [跨语言发布商去重](shared-newswire-dedup-development-release-acceptance-20261223.md)

### 4.3 已发现的重复和最小补救

**已有三组需要处理的重复风险。** 12/23 MNOV 的 IR 与 GlobeNewswire 相隔约 11 秒，原来两案都进 Fast。12/23、12/24 ONDS 的 IR 与 ACCESS 相隔约 94、96 秒，IR 先送，后稿 W4 PASS 但 W1 OLD。按新词后两稿会直接进 Fast。首版 IR 缺语言、后稿为 en，首次标题一致，正文高度近似。按现存正文归一相似度约 98.68%、99.74%、99.63%。两篇 ONDS 的 IR 都在 ACCESS 到达之后才更新为 en。只看最新 Standard 会掩盖这个问题。是否同一业务版本须用首版正文及数字、否定、新增事实最终核定。

- **分流主改动不改去重顺序。** 先首稿提交，已经完整且命中的个股无需 BroadTape。后续同一 Standard 在首次 claim 前有合法正文更新时，利用已有最新版本刷新一并更新证据。claim 冻结后不得升级、复制、撤销或重放已接受 Case。独立稿、有效修订、不同披露事项仍按既有语义处理。例如 IGC 同一 8-K 的三个不同事项不能仅因相邻就合并。
- **单独提交一个有样本的窄修复。** 先复现上述三组。若能以首版 IR 的可信原文语言或现有明确映射证明同为英文，在现有发布特征层补齐该 IR 的缺失语言，热索引和冷预载一致。无可信语言时只对 IR 与通讯社同 ticker、同模式、同访问域、规范标题一致、已证实全文同稿的候选执行严格核验。只查现有内存桶，不去库扫历史。仅相似度高、出现数字/否定/主文变化或信息不足一律保留。避免简单把未知语言改成 en 或跨权限合并。若需要新的全局索引，停止该扩展，先用来源排除隔离已证实的后稿风险。
- **避免把历史漏洞扩大。** 针对 BroadTape 已为 IRRELEVANT 后个股 direct 才到的情况，先用现状测试确认。若确实吞掉合法直发，仅在原未发布、无 raw、无代表、资格仍有效的跨来源 direct 接管时，复用现有正文与状态转移重新判断一次。不得复活 DEDUPLICATED 或绕过正文要求。当前未发现可量化的该类业务损失，不预建晋级系统。
- 数值表保留原代表。若上述三对都被证实且合并，现网基线少 1 个 Fast、候选少 3 个，净增由 67 变为 65，新增 W3 由 28 变为 26。该敏感性未计入主估算。重复释放意图须查 Intent/Effect 证据，不能由两案直接推定已重复交易。

## 5. 额度和净工作量

### 5.1 分母与两个情景

以 Runtime 的 LIGHTWEIGHT × REALTIME、适用 ticker 与来源、唯一 Case 为分母。按交易语义日 ET 02:00 切日，以 created_at 测突发。历史生产 Fast 标记只在修复后样本用作实测核对。前两轮的 431.9/日基于九源，117.4/日仍全保留个股 IBKR，43.9/日又把个股全部拿掉，都不代表本方案。

| 口径 | 日数 | 合格数 | Fast 前 → 后 | 普通前 → 后 | 日均净增 Fast | 日均净增 W3 |
|---|---:|---:|---:|---:|---:|---:|
| 12/23–24，实际记录套新规则 | 2 | 374 | 13 → 80 | 361 → 294 | **33.5** | **14.0** |
| 12/08–21，历史当时启停，未校正旧拆篇 | 10 | 4,881 | 266 → 1,322 | 4,615 → 3,559 | 105.6 | 43.7–45.4 |
| 同旧窗，套当前暂停和绑定 | 10 | 4,683 | 68 → 1,126 | 4,615 → 3,557 | 105.8 | 43.9–45.4 |
| 同旧窗，再用当前 IBKR 组装逻辑校正 | 10 | 4,153 | 44 → 832 | 4,109 → 3,321 | **78.8** | **38.0–38.5** |

- 修复后区间为 UTC 12/23 07:00 至 12/27 07:00，后两天没有合格 REALTIME。12/23 为 277 案，Fast 11 → 52，W3 增 21。12/24 提前收市为 97 案，Fast 2 → 28，W3 增 7。IBKR 组装与 2+2 已运行。共享发布商去重在 12/23 06:47 ET 切换，剔除切换至 06:49:30 前记录后仍有 361 案，Fast 11 → 77，增 66。早先 9 源快照未包含 TMX，按最新 17 × 10 回算与冻结 Fast 一致。12/26–27 的其余镜像变化无法通过这两天样本完成新版本自然验收。
- 旧窗有 4,908 案，剔除 27 个非交易日记录。原新增 27 家个股 735 条中 633 条匹配，医疗原名单个股 179 条有 16 条回普通。由此 **439 + 633 − 16 = 1,056**。该桥接保留历史已投递结果。
- 对 1,478 条旧个股及 BroadTape 原始输入按实际保留的 collected_at，在本地内存 SQLite 逐条调用现行 WireStories.prepare、commit 与材料组装，按身份 × ticker 取首个可用版本。保留 821 个单篇、50 个多篇及 14 个非适用直通目标，再套当前控制状态和交易日。模拟用原始 Case 创建时间近似可用时点，多篇不早于完成输入对应的时点。未恢复历史全市场未投递分片、跨源全部代表竞争或重新调用 W1/W4，其他来源仍用旧代表，路线沿用匹配到的历史 Case。**只作压力参考**。此情景升 Fast 792，降普通 4，407 原 W3、384 归档、1 条路由未知。降级的 4 条 PRAX 不假定都能或都不能重进 W3。
- 最新样本 315 个 Massive Case 用既有 result_ref 可复核完整召回。只拿 Case 标题/正文重做完整词匹配会误漏 5 个，保留 summary 很重要。候选分流结果在可比的 374 个 Case 上一致。主要表不外推暂停恢复后的量。

### 5.2 按来源、时段与标的

下表除末列外均为修复后两日合计。普通数按总数减 Fast。旧窗末列为校正后日净增。

| 来源 | 总数 | Fast 前 → 后 | 普通前 → 后 | 普通 W3 转 Fast | 新增 W3 | 旧窗日增 Fast |
|---|---:|---:|---:|---:|---:|---:|
| IBKR 个股 | 54 | 6 → 46 | 48 → 8 | 36 | 4 | 36.0 |
| GlobeNewswire | 169 | 2 → 15 | 167 → 154 | 0 | 13 | 17.9 |
| Synoptic | 44 | 1 → 5 | 43 → 39 | 0 | 4 | 4.5 |
| TMX | 43 | 0 → 4 | 43 → 39 | 0 | 4 | 2.0 |
| Corporate IR | 4 | 1 → 4 | 3 → 0 | 3 | 0 | 6.7 |
| ACCESS | 18 | 0 → 2 | 18 → 16 | 0 | 2 | 0.7 |
| BroadTape | 4 | 0 → 1 | 4 → 3 | 0 | 1 | 1.5 |
| Business Wire | 35 | 2 → 2 | 33 → 33 | 0 | 0 | 5.3 |
| PR Newswire | 2 | 0 → 0 | 2 → 2 | 0 | 0 | 2.4 |
| SEC | 1 | 1 → 1 | 0 → 0 | 0 | 0 | 1.8 |

| ET 时段 | Fast 前 → 后 | 普通前 → 后 | 原 W3 转入 | 新增 W3 | 新增 Sol fast 档切换 |
|---|---:|---:|---:|---:|---:|
| 盘前 04:00–09:30 | 2 → 12 | 157 → 147 | 2 | 8 | 0 |
| 常规 09:30–收盘 | 6 → 34 | 139 → 111 | 13 | 15 | 13 |
| 盘后 收盘–20:00 | 4 → 33 | 54 → 25 | 24 | 5 | 23 |
| 其余时段 | 1 → 1 | 11 → 11 | 0 | 0 | 0 |

12/24 用 13:00 ET 收盘，其余用 16:00。分析分组不改变系统交易时钟。修复后新增 Fast 排名前五为 INTC 15、SNOW 10、COIN 9、USAR 8、MU 6。旧窗校正后前五为 MU 138、INTC 137、SNOW 52、COIN 51、LAES 40。完整 44 家均含零记录，见[按标的、交易日、来源、时段汇总](evidence/fast-lane-expansion-plan-20261228/scenario-breakdown.csv)与[逐 ticker × 来源](evidence/fast-lane-expansion-plan-20261228/ticker-source.csv)。

**控费优先级取决于目标。** 修复后二日新增的 24 个 Massive Case 中 22 个历史 W4 DROP，2 个为 ONDS 的 PASS + W1 OLD。另有 4 个个股 W1 OLD。身份命中依然会召回诉讼征集、市场报告公司列表和多股综述。若试运行净额超预算，可优先演算只排除 INTC、AUR 的七线加速，保留个股、IR、SEC。两日可少 14 次 Fast、14 次新增 W3，旧压力窗会少 120 次 Fast，其中 8 次原本进 W3、1 次未知。上述只是备选，默认排除为空。若瓶颈是单一公司财报突发，旧窗仅排除 MU 个股加速可把 25 秒峰从 18 降到 5，也会失去该公司的个股首稿加速，不建议常态采用。

### 5.3 把额度拆成可以核算的工作

**订阅无法换算成真实剩余额度百分比。** [项目计量代码](../src/doxagent/v2_read/usage.py) 对 CODEX 返回 `CODEX_SUBSCRIPTION_NOT_PRICED`。下表为两日，基于 39 个既有普通 W3、28 个新增、0 个回流。每案按一个成功 Trade、一个 Operations 估算 OpenAI 侧工作。B 单列。重试、工具、取消前已消费额度和供应商权重另计。

| 项目 | 当前 → 拟议 | 两日净差 | 交易日均差 |
|---|---:|---:|---:|
| 十源 W3 研判 Case | 99 → 127 | +28 | +14 |
| 普通 W3 Case | 86 → 47 | −39 | −19.5 |
| Fast A / Fast B 两类 Trade，各自 | 13 → 80 | 各 +67 | 各 +33.5 |
| Trade Job 总量，含 B | 112 → 207 | +95 | +47.5 |
| 订阅侧 Sol Trade，含普通 | 99 → 127 | +28 | +14 |
| Luna Operations，按均完成 | 99 → 127 | +28 | +14 |
| 订阅侧两阶段合计 | 198 → 254 | +56 | +28 |
| W1/W4 API 已记录轮次按原历史扣除 | 1,032 → 874 | −158 | −79 |

- **档位影响。** 39 个转入的普通 W3 中，3 个 IR 原本就用 Sol fast，36 个个股从 default 转 fast。若 Sol fast 相对 default 每次实际耗额系数为 `k`，两日净增 Sol 默认档等价量为 `28k + 36(k−1)`，另加 28 个 Luna Operations。假设 k 为 1、2、3，折日分别为 **14、46、78** 个 Sol 默认档等价量，另加 14 个 Operations。k 仅为敏感性参数。普通 W3 切 Fast 的 36 次很可能比 Case 净增更影响额度。
- **Token 代理。** 现有成功 A 10 份均值 23,296、中位 11,573，Operations 13 份均值 22,952、中位 19,521。假设迁移的 39 个保留原 token 量，只对新增 28 个乘上述均值或中位数，约 **64.7 万或 43.5 万 token/日**。两日全来源 REALTIME W3 的普通与 Fast 订阅侧可见量约 2,364 万，新增代理相对该分母约 5.5% 或 3.7%。此分母仅指 W3，未覆盖同账号其他工作。未加档位、缓存折扣。3 个超时 A 回执为零值，不能视为免费。仅一个长 SEC 样本就有 105,950 个 A token，均值易波动。
- **API 与 B。** 67 个转入案原有 W1 两轮共 134 次、W4 共 24 次，合计 1,966,234 个 API 输入输出 token，含 1,634,516 个缓存输入。其余 294 个普通案保留开销。B 的 13 个成功样本平均 25,136 token，日增 33.5 个按同均值约 84.2 万 token，单独计 OpenRouter。供应商请求数与 Job 数不等价。
- **压力预算。** 旧窗校正情景为每天约 +78.8 个 B、+38.0–38.5 个 Sol Trade、约 +38.0–38.5 个 Operations，另有 34.7 个普通 Sol 转 fast。上线前用实际账户同一重置窗口的消耗前后读数、同账号其他任务、已知重试和分档 token 对账。建议按该压力情景预留，无法区分账户混合消耗时只报任务和 token，禁止报确定的额度百分比。
- [逐 Case 核对](evidence/fast-lane-expansion-plan-20261228/post-audit.csv)保留历史 W1、W4、档位和路由。[用量与补货摘要](evidence/fast-lane-expansion-plan-20261228/workload.json)列出原始分母。CSV 的 `sol_gross_increment_*_before_down` 是升档与新增的毛估计，未扣回普通及未知项，`net_w3_min/max` 体现该不确定性。

## 6. 2+2 是否要扩

### 6.1 库存、实际时延与瓶颈

**本次保留 2+2，不增 Worker 常驻进程或时段调度器。** 现场两次查询 `workspaces/worker-jobs.sqlite3.w3_ready_slots`，未绑定 READY 均为 fast_sol 2、fast_deepseek 2、ordinary 6。Fast 在 `codex_worker/w3_ready.py:target` 固定为每组 2，`W3_READY_SOL/LUNA=6` 调的是普通库存。

- scope 由 parent_thread_id、profile、entry version 得出，按组共享，非每 ticker 两套。claim 先找原绑定，再在短事务中优先拿健康 READY，缺时可绑定 BUILDING 或创建私有构建。POOL_MISS 包括接手在建实例。已绑定实例不占公共库存，真实请求无需等待全池补齐。
- 领取和构建结束会调补货，同 scope 已有公共 BUILDING 时不再并建公共库存。低优先级启动受 `StartupAdmission.allow_baseline`、内存压力、健康状态和退休占用限制，等待远端模型时仍能补。库存是启动缓冲，不能用库存个数推断可同时运行的研判数。
- 自然 13 案对应 39 个实际 Job，36 成功、3 个 A 为 CODEX_TURN_TIMEOUT。以 run_id 补查失败 Job，主阶段与分支重复引用同一 Job 时只计一次。普通 W3 同期十源 86 份 Trade 队列中位 97ms、P95 231ms。下表使用 nearest-rank，13 个样本的 P95 就是最大值。

| 指标 | A / Sol | B / DeepSeek |
|---|---:|---:|
| READY | 12/13 | 12/13 |
| Case 创建 → 绑定 P50 / P95 | 1.186 / 2.671s | 1.023 / 2.079s |
| 成功分支 Worker 队列 P50 / P95 | 104 / 330ms，n=10 | 197 / 368ms，n=13 |
| 领取后首个新建同组槽就绪 P50 / P95 | 4.437 / 9.586s | 2.518 / 7.007s |
| 唯一缺货案绑定后继续等 READY | 4.326s | 1.554s |
| 成功分支创建至完成 P50 / P95 | 9.455 / 19.495s | 8.850 / 16.012s |

按同组、首次在该次领取后创建且有 ready_at 的槽估算补充时间。多次领取可指向同一补货，不能据此承诺全池恢复。含冷启、替换和退休在内的全部可见构建 A 89 个、B 84 个，创建到 READY 的 P95 达 99.85、135.74 秒，需把重启窗口与日常消费补货分别验收。

**有效结果要分三层。** 以最终 RESULT_SAVED 的分支 Job finished_at 近似结果可用时点，首个有效结果 P50 8.85 秒、P95 16.01 秒，13/13 在 25 秒内。主 Trade COMMITTED 从 Case 创建起 P50 10.99 秒、P95 25.10 秒，**10/13 在 25 秒内**。其中 2 个主记录 disposition READY，约 10.01、8.06 秒，另 11 个 NO_TRADE。READY 不证明下单或成交。超时三案均为无交易收口，不能报告为错失三笔交易，也不能把首个 NO_TRADE 当作可释放方向。逐案见[实际时延](evidence/fast-lane-expansion-plan-20261228/observed-latency.csv)。

12/23 ET 16:01:55–16:02:01，IGC 的 SEC 和三个个股披露连续到来。前三案均命中，第四案接手在建库存。四个主提交约 21.03、15.76、25.08、25.07 秒。最后一次领取后，两组恢复两份公共库存约需 14.4、11.2 秒，期间再发稿仍可能冷启。另一个 MNOV 超时在双命中下发生。首先要分开看创建到领取、冷准备、Worker 队列、模型尾部、竞赛收口和持久提交。

### 6.2 峰值和连续发稿

窗口为按创建时刻滑动的左闭右开区间，跨分钟连续计算。盘前、盘后另取每个整点和半点开始后 5 分钟，能覆盖实际发稿传输延迟。25 秒内到达数反映决策窗口压力，与真实在飞任务数分开。

| 样本 | 1s | 5s | 10s | 25s | 60s | 300s |
|---|---:|---:|---:|---:|---:|---:|
| 修复后现网 | 2 | 3 | 4 | 4 | 4 | 4 |
| 修复后候选 | 3 | 4 | 4 | 4 | 4 | 5 |
| 修复后候选盘前 | 1 | 1 | 1 | 2 | 2 | 2 |
| 修复后候选盘后 | 3 | 4 | 4 | 4 | 4 | 4 |
| 旧窗当前启停、尚未校正 | 4 | 13 | 16 | 30 | 37 | 37 |
| 旧窗校正后候选 | 4 | 5 | 8 | 18 | 22 | 22 |
| 旧窗校正后盘前 | 4 | 4 | 4 | 4 | 6 | 10 |
| 旧窗校正后盘后 | 2 | 5 | 8 | 18 | 22 | 22 |

- 修复后盘前 12 次有 8 次落在整半点后五分钟，盘后 33 次有 17 次。校正旧窗分别 97/233、78/221，25 秒峰分别为 3、18。固定在整半点瞬间备货会漏掉 08:44 等时段。
- 12/24 ET 11:37 和 13:32 各有同一内容触发四个 ticker。13:32 例为 ALM、COIN、MU、USAR，另一个 INTC 未命中。相同材料需要独立四次判定和八个分支，不能跨 ticker 去重。用标题与正文摘要归组只作并发分析。
- 旧窗最大峰为 12/17 ET 16:03:07 开始的 MU。按当前材料归并后 25 秒仍有 18 案、36 个分支，包含多条不同 Flash，60 秒 22 案。增加两三对常驻实例覆盖不了整波。细节见[滑窗分解](evidence/fast-lane-expansion-plan-20261228/peaks.csv)。
- **叠加普通业务。** 两日全来源 1,578 个 REALTIME Case，585 个进入 W3。按普通 572 案各两阶段，加 13 个 Fast 的 39 个实际 Job，共 1,183 个 Job。在 created_at 到 finished_at 区间的最大重叠为 8。扣掉 39 个转入案原有 78 个 Job，按 13 份真实 Fast 三阶段相对时间整组有放回抽样，给新增的 67 案放入 201 个 Job。固定种子 28、500 轮，1,306 个 Job，峰值 8 有 457 轮，9 有 43 轮。仅为 W3 提交到结束的占用近似，未模拟额外资源争抢、O2、其他 Worker 工作或交易写锁，不可用来证明无时效回退。

### 6.3 同一序列比较备选库存

满库存起步，按创建时刻每案各取一份。每组一个公共构建，缺货则当前在建转私有，并启动下一次补充。按常态 A/B 4.5/2.5 秒及慢档 9/7 秒跑到达序列。忽略领取错位、启动争抢与失败，**只比较缺货次数**。实测 IGC 的领取偏移能让部分请求赶上新库存，因此模型不能替代实测。另有 16/16 秒敏感性见[结果明细](evidence/fast-lane-expansion-plan-20261228/stock-sensitivity.csv)。

| 每组库存 | 修复后 80 案常态缺货 A/B | 慢档 | 旧压力 832 案常态缺货 A/B | 慢档 | 相对 2+2 常驻预算 |
|---|---:|---:|---:|---:|---:|
| 1+1 | 12/11 | 13/12 | 133/120 | 158/148 | 省一对，回退风险高 |
| **2+2** | **7/6** | **7/7** | **35/30** | **50/41** | 基线 |
| 3+3 | 2/2 | 3/3 | 21/17 | 23/22 | 约 +220–260 MiB，预留 300 MiB |
| 4+4 | 0/0 | 0/0 | 17/12 | 18/18 | 线性外推约 +440–520 MiB，预留 600 MiB |

依据[上次真实 SDK 对照](ibkr-story-integrity-development-release-acceptance-20261223.md)，1+1 到 2+2 隔离常态增加约 150–166 MiB PSS，生产预算按每对 220–260 MiB。没有本轮 3+3/4+4 实测。单次只读快照为 8 CPU、约 31 GiB RAM，可用约 7.7 GiB，swap 已用约 1.8 GiB，load 约 10.8。Worker 1.35/20 GiB，Scheduler 瞬时约 123% CPU。不能直接用容器限额减当前值当作可用内存。每多一对增加两个常驻槽、对应进程和重建的 CPU、握手及线程登记，单纯备槽不新增业务 turn，也不减少模型额度。真实交易高峰的 CPU 和内存代价需隔离同载测量。

**调整触发条件（建议）。** 维持 2+2，先复验 4 案同发、连续 2+2+2 波、MU 18 案压力。若两次独立高峰均出现因缺货导致的明显时效损失，且同载 3+3 能将首个有效结果 P95 降低至少 1 秒或时限内主提交率提升至少 2 个百分点，同时通过第 9 节资源与回归门槛，再单独提 3+3。若热命中也超时，先定位模型或提交。没有证据支持定时扩池、4+4 常驻或主动限流。

## 7. 开发任务，按依赖顺序执行

### T1　把词表语义定在现有配置层

**文件**　`message_bus_v2/monitoring_terms.py`、`massive_relevance.py`、`relevance.py`、`cli.py`、`v2_control/monitoring_terms.py`，核对 `v2_control/bindings.py`、`message_bus_v2/service.py` 的启用检查。

1. TickerMonitoringTerms 增加 `massive_fastlane: dict[str,L2Language]`，默认空字典。共用 validate_rule_map、字段、语言和组语法，Fast 不额外要求每个语言都有配置。禁止 null、损坏的规则、重复 ID 和无正条件组。空字典或无有效组表示无加速。旧配置读出为空，绝不从宽规则自动继承。
2. **裁定“仅有 Fast 词”与“不得扩大投递”的冲突。** 已有完整组时，七线以 `full_hit AND fast_hit` 为准。单独修改 Fast 不得扩完整词。如确需纳入新的召回，显式同时编辑完整词，并检查其他 Massive 来源。首建某语言只有 Fast、没有完整组且没有旧完整组时，校验预览和保存均把 Fast **一次性显式复制**成该语言完整组，回显两者。此后清空 Fast 不清空完整词。已有完整组时显式删空仍受原必需语言约束，不能通过复制掩盖错误。禁止运行时 `full OR fast`。若本意是允许新增 Fast 词扩大召回，须另行批准召回范围变化。
3. API validate、PUT、CLI validate、apply、导入共用同一个“读取基线 → 按 presence 合并 → 首建规范化 → 校验 → 大小检查”函数。旧版请求省略 Fast 时保留现值，显式 `{}` 才清空。Pydantic 使用原始键或 model_fields_set，不能在判定缺省前 dump 默认值。兼容现有 massive_l2 省略保留规则。保留 x_accounts、l1_concepts、l2、definition 及配置之外的绑定。已构造完整默认值的脚本要用 get 当前值再窄合并，旧脚本没有同步过渡前不得重放。
4. 写入仍走现有 expected_revision、If-Match 和幂等键。并发冲突 412 或 revision conflict 重新读取合并，幂等键相同而内容不同返回 409。落库前再次确认 revision，版本化 JSON 与 head 同事务。既有 Control PUT 在写事务内调用 apply，迁移不得在事务里跑样本、网络、语言推断或批量正则回放。若为消除双重校验做预检，提交时仍核基线与绑定要求。禁止为 Fast 单独建表、跨库写双版本或每条写匹配日志。
5. CLI show/history 按原外壳导出，新旧版本往返测试。test 加入来源感知的完整命中、Fast 命中、词表版本和预计路径，保留旧 regex_relevant 字段。只做离线诊断，CLI 不放行真实交易。同步[编写规范](message-bus-monitoring-terms-authoring.md)与[初始编写指南](message-bus-monitoring-terms-authoring-guide.md)。新 ticker 明确加入全局名单之前不加速。

### T2　补齐合约和管理界面

- 修改 `dev_plan/workflow_v2/api_contract/doxagent-v2-api.types.ts:MonitoringTermsValue`，增加可选字段，复用 MonitoringL2Language。`frontend/v2` 执行 `pnpm schema`，检查前端 wire-schema.json 与 `src/doxagent/api_v2/wire_schema.json` 一致。核对 `api_v2/monitoring_terms.py` 请求验证与响应类型，保持原 URL、ETag、权限和 Idempotency-Key。
- `frontend/v2/src/core/monitoring-terms.ts`、`pages/monitoring-terms-settings.tsx` 在 Massive 下复用 RuleEditor 与 JSON 校验，增加 Fast 区、清空说明和远端变更字段。草稿恢复、保存、冲突重载、空配置首建、导入导出均区分省略和清空。旧草稿不能在 edit 时补一个空字典覆盖远端 Fast。validate 回显首建补齐的完整词或在编辑器同步展示，避免保存前后不一致。
- 初始化侧复用原激活、绑定、发布版本检查。Collector 的 ConfigurationLoader、所有读取词表的 API/Control/初始化进程先能读新旧 JSON，再写首个新版。未确认读取新字段的旧角色不能直接回滚启动。

### T3　Bus 只在合法投递后产生轻量证据

**文件**　`message_bus_v2/live.py`、`live_repository.py`、`massive_relevance.py`。优先改公共发布准备路径，避免两个分类循环。

1. `_prepare` 已带同一 revision 的 found，`_prepare_batch_scoped` 已按 result_ref 共享 PreparedText。将当前词对象与“Fast 和完整词是否等价”的预计算结果放在该批临时上下文。按 ticker/revision 失效，不把编译对象塞入 JSON，不另建无界缓存。七线复用 `_regex_match`、`_positive_regex` 或经过正文摘要和 terms_revision 验证的阳性。不得把历史 regex_result 直接当 Fast 命中。
2. 推荐把分类接点放在 **prepare_publication 的事务外准备阶段**，已知拒收、unchanged 或高级重复的直接跳过。在最终 raw 选定来源、标题及完整正文之后，在传入 _standardize 之前产生证据。若要避免高级重复的计算，可把现有特征 check 前移至 raw 就绪后，特征及 epoch 语义必须相同。若移动风险高，允许对极少量重复候选多做一次匹配。不得把正则放入 commit_lock 或 SQLite writer。
3. 仅对生产七线和个股、合法、需要发布的目标评估。等价词且同一视图的完整阳性直接复用。其余在同一 PreparedText 上再跑 Fast 小词表，个股只跑 Fast。保留 title、summary、body 及预处理语言。若 known 的旧完整正文替换了新短正文或标题，必须使用与最终版本一致的输入，不能沿用短片命中。无法证明来源、版本或最终视图一致时取消该次加速，普通合法投递不变。非独立证据的 summary 不得拼接两个版本。
4. 复用 `match_rules` 的语言及 any/all/none 语义。当前单项超时返回 false，若发生在 none 可能误放行。Fast 独立匹配调用现有 `_match(strict=True)` 能力并在整次 Fast 评估边界捕获超时或正则异常，降为普通。等价词复用时遇到原匹配异常须能区分异常和真阳性。不要改其他业务的失败策略，也不要对同稿 44 个目标无条件二次扫描。
5. 在可信宿主构造的 metadata 中写一份小型 `fast_match_v1`，建议只含 `hit`、`terms_revision`、`content_revision` 和判定的 `source_id`。ticker 沿用 Standard/ticker 及绑定，必要时核对。先剔除上游自带或 known 合并遗留的同名键。不能改正文、content_hash、身份、去重特征或 message_version。无变化的重投不得为刷新标志写库。正常负例只在本来要发布的 Standard 上带最小缺省或 false，不为 IRRELEVANT 等写额外记录。
6. `_publish` 已读当前 terms head。现有 `not known or massive_regex` 条件会放过 known 个股，须对确实携带新评估的个股也校验，包括有旧 raw_id 的更新。沿用 `live_publication_terms_changed` 的重备路径，切词后丢弃旧计算结果。版本号从缺失到出现也应视作变化。交易时使用发布时一组自洽证据，不在 Scheduler 再查新词。热键缓存按 bus_configuration.revision 失效。
7. 核对 live 正常、提前 publish、缓存阳性、正文更新、测试交付、缓冲与旧路径。十源当前 immediate。多成员缓冲不得把任一成员命中扩散到整包，首版无单一可信证据时按普通走。若将白名单改为 buffered，先补明确的成员规则。NWD 不进入该逻辑。

### T4　用原有一次性输入冻结，Scheduler 只做常量判断

**文件**　`persistent_runtime_v2/message_content.py`、`coordinator.py`、`service.py`、`fast_lane.py`、`settings.py`、环境模板及部署配置透传。

- 在 `prepare_message_inputs` 已有的同一个只读快照里，校验 Stream 身份、成员序列、ticker、源和 content_revision 后，将单成员的可信证据随 snapshot 一起存入 task inputs 的可选字段。使用现有 message_content_frozen 和 journal.prepare_claimed 的 CAS。**推荐不改 SourceMessageSnapshot 或扩大模型输入**，也无需新增 SourceMessageEnvelope 必填字段。仅在 from_stream_item 初次取值会与首次领取刷新错版。无刷新入口的合法单成员入口必须用同一提取函数，缺证据走普通。
- `_case_guarded` 把该字段作为可选关键字传给 execute_message。先走原 get_case_by_source 和恢复路径。只在新案将其传给 admits，保留 enabled、LIGHTWEIGHT、REALTIME、ticker、source、权限及 control 原判定。IR/SEC 不读命中，八个分流源仅接受严格布尔 true 且版本、来源有效。未知源不因缺策略获得新加速资格。
- 新增 Scheduler 启动配置 `DOXAGENT_FAST_LANE_SOURCE_EXCLUSIONS`，默认 `{}`，例如 `{"MU":["ibkr_news"]}`。启动时一次校验大写 ticker、白名单内 source，去重为不可变集合。拼写错误在部署预检失败，不静默忽略。排除只在全局允许范围内做减法，不改变 Bus。新 ticker 没有例外时自然继承。当前 `deploy/fast-lane-shadow.env` 的名称不代表线上是影子，须看运行值。
- 允许时只在现有 `frozen_inputs["fast_lane"]` 增补必要的证据版本和判定类型，保留 shadow_only、deadline_at。普通案不写该键，避免 is_fast 按非空字典误判。别改 W3 合约、模型、默认 NEW、Operations、交易权限、重试和释放幂等。已接纳案件即使改名单、关开关或恢复也不重新判。接纳前已冻结任务内容而尚无 Case 的消息，按原 task 证据和首次接纳时开关判断。
- 配置关闭时按普通运行。旧消息或过渡期缺证据也普通，IR/SEC 例外。不要保留“缺 Fast 自动等于全部”的兼容分支。老 Scheduler 仍有原笛卡尔积行为，所以必须在 17 家阶段完成换版，严禁先上 44 家名单。

### T5　预热去重与锁预算

`coordinator.py:521–555` 每 ticker 约 30 秒安排普通 public prepare，并给在名单的 ticker 各交 A、B。若运行中的 11 → 37 个 ticker 都满足周期条件，Fast 后台候选提交由 22 → 74 次/30 秒，最多多 104 次/分钟。**这不是多 104 个模型请求。** `w3_execution.py:prepare_public` 仍需读执行包、pin、模板和研究资产。新 entry 的 template key 不含 ticker。`w3_threads.py:template` READY 走只读，`w3.py:configure_ready` 到 Worker.configure 后仍会尝试 fill，可能引起额外 IPC 和写队列唤醒。

- 复用普通分支已经执行的每 ticker 资产与 pin 检查。对确认为共享模板的新 entry，在真正配置 Worker 前按完整 ready 配置身份合并同周期并发请求。优先复用已有 future/时间表。不同 parent、profile、能力、研究工具、entry 或模板绝不能合并。旧按 ticker 模板保持原逻辑。只有配置成功才标记本周期完成，失败可重试，重启、换包和健康恢复必须能及时重建。保留正常补货与普通路径，真实 Case 不等这个后台 future。
- 优先在原 17 与扩至 44 的隔离负载下量出 configure 次数、prepare CPU、写队列和重建次数。若已有下层合并且无可测增量，省去新缓存。若存在重复，先做同 key 在途合并，仍有顺序重复才加不跨原周期的成功复用。不开新线程池、守护进程、持久表或轮询。

| 位置 | 直接新增读写预算 | 避免争抢的方法 |
|---|---|---|
| 配置迁移 | 每个有差异 ticker 一次原有 revision 插入和 head 切换，HTTP 另有既有幂等回执 | 离线预校验，串行短事务，跳过未改变 ticker。配置触发器会刷新采集缓存，不能把 44 条并发写入。 |
| Bus 分类和发布 | 每消息新增 SQL SELECT/写事务 **0**。新增少量 metadata 字节 | 复用原版本 SELECT、raw/standard 编码与队列。小对象可能影响 Native 外置边界，实测 WAL、Native 引用数。无写锁内编译、正文读、网络和深比较。 |
| Runtime | 沿用现有 Standard 读取、task CAS 与首次 Case 保存，新增查询和事务 **0** | 不新增轮询或跨库查询。只有原有用户可见审计需要时读既有回执。 |
| Worker、Runtime、交易 | 分流直接写入可为零，**业务写入会增长**。两日多 95 个 Trade Job、约 28 个 Operations，少 158 个 API 轮次 | A/B、阶段、ACK、线程和意图仍由各自原 owner 提交。Runtime 与执行、退出、后置共享写资源，必须量化实际持锁和排队，不能用轮次差代替写次数。 |

本地用当前规则对 452 个非 IR/SEC 的发布或去重候选逐个测候选词，P50 约 0.05ms、P95 0.20ms、最大 0.65ms，含离线文本准备。不同主机、无并发，不作线上保证。若先对 98,151 个阴性目标跑一遍 Fast，计算会大幅浪费，应通过调用次数测试直接阻止。

## 8. 迁移清单与执行顺序

### 8.1 词表准备

- **18 家显式复制**。原 17 家 CGEM、GPCR、PRAX、RGNX、XENE、ABSI、IVA、KOD、ANNX、ORKA、MNOV、BIOA、BHVN、TARA、TGTX、IGC、OCS，加 SMMT。逐语言深复制原 massive_l2，保存前比规范化摘要。医疗并非永久自动继承，之后更新完整词需在预览中显示差异。SMMT 的 ivonescimab、HARMONi、PD-1/VEGF 竞品和对照组均会加速。恢复需另行决定是否按公司身份收紧，本次继续暂停。
- **26 家候选身份词**。已把第二轮实际使用的公司名、股票代码、字段和大小写策略展开为[逐 ticker 规则审阅稿](evidence/fast-lane-expansion-plan-20261228/identity-review.json)，仅供复验，不是可直接导入的生产配置。不得把上轮 SMMT 的候选覆盖本轮的显式等价迁移。每个 ticker 检查可验证旧称、习惯别名、错误语境和被召回的样本。不得因公司相关就自动加 CEO、子公司、药物、产品或客户。
- 现有规模可容纳。44 份按当前规范 JSON 试算都小于 64 KiB，最大 LEU 55,172 → 57,728 字节，余 7,808 字节。最终用真实保存代码重算，不放宽上限。完整词未匹配却命中候选的[16 条记录](evidence/fast-lane-expansion-plan-20261228/negative-hits.csv)作反例，含 Coherent Market Insights、ETF 列表和涉及 SK hynix 的消息，不能据此扩大召回。

| 分组 | 逐个核对的主体及限制 |
|---|---|
| 航空、航天和自动驾驶 | ACHR Archer Aviation、ASTS AST SpaceMobile / AST & Science、AUR Aurora Innovation、FLY Firefly Aerospace、RKLB Rocket Lab。Archer、Aurora、Firefly 的单词用法须有限定。 |
| 能源、矿物、原材料 | ALM Almonty、BE Bloom Energy、CEG Constellation Energy、LEU Centrus Energy / USEC、UAMY United States Antimony、USAR USA Rare Earth。BE、LEU 等不得靠普通词、材料名称直接加速。 |
| 算力、芯片、数据 | APLD Applied Digital、COHR Coherent Corp、INTC Intel、MU Micron、NBIS Nebius、SNOW Snowflake。Intel 排除 market/threat/competitive intel 等，保留公司合作语境。SNOW 排除天气、普通雪花，保留公司名、交易所和股票语境。COHR 排除同名研究机构，Micron 排除计量单位。 |
| 量子、安全、通信 | IONQ IonQ、LAES SEALSQ、ONDS Ondas、QUBT Quantum Computing Inc / QCi。通用领域名称、缩写误碰单测，保留明确公司主体。 |
| 其他 | COIN Coinbase、SECZ Securitize、HIMS Hims & Hers、NTRA Natera、TEM Tempus AI / Labs。coin、hers、Tempus 等需语境，避免一般货币、代词及同名机构。 |

代码 ALM、AUR、BE、CEG、COIN、FLY、HIMS、LEU、MU、SNOW、TEM 采用带美元符号、交易所、ticker 前缀或证券语境的限定形式。其余候选支持有边界的大写代码。对[此前 22 条合成检查](evidence/fast-lane-massive-identity-20261228/ambiguity-validation.json)补充真实正反例，重点检查 INTC 未命中的真实个股、MU 多公司综述和法律通知。上述是回放使用的规则基线，修改后必须重跑全量，不能沿用旧数字。

### 8.2 可重复的迁移流程

1. 从生产角色实际镜像生成基线清单和最小允许变更集。冻结 44 份 config_json、current_revision、config_hash、绑定、暂停、activation_revision 和 Scheduler 环境的可回退摘要。按运行镜像逐角色比对，若与本文不同，先复核差异。
2. 先在离线副本生成迁移预览：列出 ticker、策略、旧版本、变更字段、前后字节和组数。每个 ticker 都使用当前完整对象，只增加 Fast 字段，重新计算 expected_revision。验证原其他字段规范化后逐项相等。拒绝无基线、重复 ticker、未知来源和超限配置。
3. 完成 T1–T4 兼容测试、T5 同载评估和第 4 节去重样本验证。先发布能读取旧版与新版的角色，保持旧 17 家设置。确认所有活跃读者和定时任务兼容。此阶段不提前写 44 名单。
4. 通过已有监测词 API 或同一 MonitoringTermsService 串行提交。GET 取 ETag → validate → PUT 带 If-Match 和每次变更独立的幂等键 → GET 复核版本、内容和其他字段。先一份暂停样本及一份运行样本验证缓存刷新，随后分批。重复执行先比较规范化内容，完全相同的跳过。遇冲突停止该 ticker，保留别人新增的字段，重新生成差异，不全量覆盖。
5. 验证 Bus 缓存刷新、source/binding 和 ticker 状态不变。确认无历史重抓、无新建订阅或自动恢复。`refresh_decisions` 可能恢复原有 CONFIG_INCOMPLETE/CANCELLED，事先列出受影响积压，禁止把历史 IRRELEVANT 或已发布消息批量重跑。保持 17 家期间验证 Bus 的证据分布，再切严格准入版本。
6. 新加入 ticker 必须由正常初始化生成和校验词，订阅和激活沿用原流程，明确加入 Fast 名单后才生效。未来仅有 Fast 词时遵守首建显式复制，之后删 Fast 不降低普通召回。与本次无关的源更新脚本要验证旧配置往返不会抹掉 Fast。

## 9. 测试和验收

### 9.1 开发验收矩阵

| 测试组 | 必测输入与通过条件 | 建议复用入口 |
|---|---|---|
| 合约和版本 | 旧 JSON、未传、空、首建、只改普通、仅 Fast、错误 regex、none 超时、重复组、跨语言、65,536/65,537 字节、版本冲突、丢回应重试、旧草稿、导入导出。validate 与实际 apply 结果一致。 | `tests/test_message_bus_monitoring_terms.py`、`tests/v2_backend/test_monitoring_terms.py`、前端 monitoring-terms 单测及浏览器集成 |
| 三类来源 | 七线分别覆盖 full/fast 四种组合、正负缓存、已知 raw、同稿多 ticker、只在 summary 命中。个股无完整词也可投递，未命中仍普通，IR/SEC 无词仍 Fast。全局关、未入名单、单源排除、停订、暂停、FULL、CLOSED、test/NWD、额外三家 Massive 均不越权。 | `test_massive_distribution.py`、`test_binding_extra_relevance.py`、`test_fast_lane.py`、`test_w4_runtime.py` |
| 去重与更新 | 个股先、BroadTape 先、同刻乱序、跨渠道 ID、分篇缺尾/重叠/冲突、明确 Flash、同稿跨语言、重复 Capture、同标题数字改变、A→B→A、冷启动。覆盖 AUR、INTC、CEG、ONDS、MNOV、IGC 原稿、同日同 ticker 独立稿。 | `test_ibkr_channel_dedup.py`、`test_wire_stories.py`、`test_cross_source_live_dedup.py`、`test_publisher_deduplication.py`、`test_nwd_dedup.py` |
| 冻结与重启 | 准备中切词、known 正文更新、首次 claim 前后更新、lease 丢失、控制变更、未创建 Case 的旧任务、已创建两种 Case、临界 25 秒、双分支同时方向、NO_TRADE 先返回、失败后恢复、Operations/ACK 和意图幂等。不得混用内容与规则，不重算旧 Case。 | `test_fast_lane_live.py`、`test_fast_lane_recovery.py`、`test_fast_lane_deadline.py`、`test_runtime_global_latency.py` |
| 库存与资源 | 不同 profile、首个 Worker 重启、模板切换、同 scope 合并、私有 BUILDING、连续突发、冷缺失、研究工具可用性、内存保护、其他工作并行。 | `test_w3_ready_v5.py`、`test_w3_resources_v5.py`、`test_runtime_p0_repair.py`、`test_runtime_oom_repair.py` |

在隔离环境运行上述 pytest 文件、变更路径 Ruff、前端 `pnpm schema`、`pnpm typecheck`、监测词单测及 `pnpm test:browser` 对应两个监测词 spec。核对 schema 再生成无漂移。如需复用此前 SDK 探针，只取隔离测量逻辑，禁止调用带生产发布动作的入口。

**功能硬门槛**

- 同一输入下主分流改动前后的合法投递集合、原始版本、逐 ticker 代表与 Stream 数完全一致。去重窄修复另做独立差异清单，只有人工确认的同稿可减少，禁止损失一条独立更新。原有医疗七线全部保留，医疗个股未命中的变化逐案列明。
- 以[374 案基线](evidence/fast-lane-expansion-plan-20261228/post-audit.csv)核对候选 80 Fast、294 普通、39 转入、28 新增。对 16 条负例保持不投递。复验 29 条去重与 504 条 DJ 输入，真实输入须保留原时序与版本。只有修改规则或独立去重修复才允许有明确解释的差异。
- 同 ticker 同业务版本最多一条有效接纳、一次 Fast 竞赛、一次主提交、一次合法意图释放。不得用丢合法 Case 的方式达标。旧 Case 不因重启获得新权限，shadow_only、关闭、排除和回退逐一验证。

### 9.2 时效和资源验收

**分两组对照。** A 为当前角色镜像及原 17 名单，B 为新代码与等效旧路由，隔离代码开销。C 为新规则 44 家与原 2+2，D 仅改 3+3，隔离新增负载与库存差别。必要时再测 4+4。固定相同素材、到达顺序、工作日时钟、数据库副本、CPU/内存限额、预热状态和其他业务负载。先做 A/A 测量抖动，至少 3 轮交错执行。只在隔离环境使用回执回放、无模型 turn 的真实 SDK 领取和模拟交易接口，禁止压生产、发送订单或为凑样本调用付费模型。

- 保留 1× 自然队列，另跑盘前 08:00/08:30、盘后收盘即刻及 +30 分钟、四 ticker 同稿、IGC 四案、2+2+2 每波间隔 2/5/10 秒、MU 25 秒 18 案。覆盖发稿中途切配置、Writer 忙、普通 W3 和 Operations、O2 启动、交易执行和退出管理同时运行。不可将计时起点移动到模型请求。
- 同时测 Capture → 正文 → Stream → Case、首次领取 → READY/构建 → Job → 首个有效结果 → 主提交 → 意图释放。分原 Fast、原普通不变、普通转入、新增、其他来源报告 P50/P95/P99、最慢样本与超过 25 秒分母。特别区分可释放方向、NO_TRADE 和没有有效结果。交易另测行情到正式报单、退出触发到提交、回调落库和 Operations 完成。
- 记录每个数据库的 SELECT/写事务数、写队列等待、持锁 P95/P99、busy/重试、WAL 字节与 checkpoint、Native 外置、CPU、PSS、内存压力、启动许可等待、队列积压与恢复时间。严格区分代码开销与新增业务量。复用现有 timing、Runtime、Worker 和系统读数做短窗取证，不加生产逐条埋点表或高频探针。
- **建议判定线。** B 相对 A 不增每消息 SQL 往返和写事务，快速分流额外 CPU P95 ≤1ms/已投递候选。A/A 噪声之外若连续两轮原 Fast、普通或交易关键段 P95 增幅超过 5%，或交易关键段绝对增加超过 10ms，暂停放量并追因。对 P99、超时、方向漏发和尾部异常逐个核查，样本不足不以 P99 放行。出现可归因的交易延误、时限内提交率下降、重复释放、SQLite 超时、积压不收敛、OOM 或其他业务饥饿一律失败。门槛用来定位回退，不能豁免低于阈值但已经证实的回退。
- 自然验证至少补两个非假期完整交易日的盘前盘后以及一个财报密集窗口。若没有相应事件，单列未验收场景和原始样本数，保留当前批次，不把隔离重放当作实盘证明。

## 10. 发布、停线和回退

| 步骤 | 放行条件与操作 |
|---|---|
| 0　发布准备 | 经另行授权后走现有 Canonical Release Owner，按角色实际镜像建立允许文件清单与摘要。先做只读 dry-run，核对执行包、依赖、环境、配置版本、挂载和其他服务状态。错开集中发稿及交易收尾，遵守 Scheduler 协作交接及 Worker 在途任务保护。 |
| 1　兼容层与证据 | 先让读者支持新字段，再上写端、Bus 和管理页面。旧 Scheduler 固定原 17，按第 8 节迁移。普通分发不变，离线比对新证据，不启用额外模型。全局 shadow 会影响原常规 Fast 输出，不用它只灰度新增 ticker。 |
| 2　严格准入与首批 | 先切新 Scheduler 仍为 17，验证个股改分流、IR/SEC 与旧七线。再加 LAES、SECZ、USAR、LEU、ALM，合计 22。两日该批新增 11 Fast、4 新增 W3。旧校正窗 99 Fast、54 新增 W3。检查至少一个盘前与盘后，实际 token、权限与原业务时效通过才前进。 |
| 3　完成扩围 | 验收后扩至除 MU、INTC 外 42 家，包括仍暂停的 SMMT。高峰回归与额度对账后加 MU、INTC 至 44。没有默认来源排除，保持 2+2。无需为每个 ticker 重启或重建独立池。每批记录版本、实际运行数、自然样本和未覆盖风险。 |
| 4　稳定验收 | 对照相同时段、同源和相近量级，复核普通路径未收窄、Fast 决策、其他工作与交易的尾时延。以本次每批预估和账号实际可用余量定预算，额度不足或有回退时只撤相应批次。 |

**回退顺序**

1. 单 ticker/源成本或误加速先加精确排除，跨批问题先把名单恢复上一批。若有权限或重复意图风险，先使用现有业务安全控制，必要时关闭全局 Fast，明确原医疗也将回普通。总开关经 Scheduler 生效后只能影响新接纳，不能撤销已冻结权限、已提交决策或已发订单。不得手改任务表、强杀在途工作或重发历史消息。
2. 代码回退前**先确认名单已经回到原 17 家或 Fast 已关闭**。旧 Scheduler 不认识 Fast 证据和排除，带 44 家直接回退会让宽召回全量加速。要恢复原医疗个股的无条件 Fast，需回原准入版本，不能通过清空词表模拟。
3. 单词表错误按最新 revision 生成补偿版本，只还原本次变更字段，保留其他并发编辑。若要完全退到不识别新字段的旧 Bus/Collector，先保留兼容读者和历史版本支持，停新版写端。用受控兼容工具将当前配置写成**不含该键**的旧格式新 revision，验证旧解析器能读活动版本、历史读取和幂等回执。写 `{}` 仍含未知键。保留旧版无法读取的历史时继续运行兼容读者，不删修订、不回拨 head、不整库还原。
4. 每次回退复查镜像摘要、17/10 或上一批名单、暂停/绑定、缓存版本、READY 2+2+6、在途任务、重复投递和交易/退出链路。新增代码实施时追加 changelog。本轮只更新方案与评估证据。

## 附录 A　逐标的对照

修复后取两日总数，压力窗取十日均值。按压力窗 Fast 净增降序排列，停表示当前暂停。转入列仅计算已经进普通 W3 的案件。订阅附加工作以新 W3、升档及第 5.3 节公式核算。

| ticker | 两日 Fast 前 → 后 | 普通前 → 后 | 转入 | 新 W3 | 升档 | 压力窗日增 Fast | 压力窗日增 W3 |
|---|---:|---:|---:|---:|---:|---:|---:|
| MU | 0 → 6 | 33 → 27 | 5 | 1 | 5 | 13.8 | 3.1 |
| INTC | 0 → 15 | 51 → 36 | 5 | 10 | 5 | 13.7 | 10.1 至 10.2 |
| SNOW | 0 → 10 | 13 → 3 | 8 | 2 | 8 | 5.2 | 1.8 |
| COIN | 0 → 9 | 19 → 10 | 6 | 3 | 5 | 5.1 | 1.9 |
| LAES | 0 → 1 | 5 → 4 | 0 | 1 | 0 | 4.0 | 1.9 |
| RKLB | 0 → 1 | 7 → 6 | 0 | 1 | 0 | 3.8 | 2.1 |
| TEM | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 3.7 | 2.2 |
| IONQ | 0 → 1 | 22 → 21 | 0 | 1 | 0 | 3.3 | 1.9 |
| SECZ | 0 → 0 | 2 → 2 | 0 | 0 | 0 | 2.8 | 1.8 |
| BE | 0 → 3 | 45 → 42 | 3 | 0 | 3 | 2.4 | 0.7 |
| AUR | 0 → 4 | 6 → 2 | 0 | 4 | 0 | 2.1 | 1.8 |
| ASTS | 0 → 1 | 1 → 0 | 1 | 0 | 1 | 2.0 | 0.8 |
| NTRA | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 2.0 | 0.6 |
| COHR | 0 → 0 | 21 → 21 | 0 | 0 | 0 | 1.8 | 0.8 |
| HIMS | 0 → 0 | 6 → 6 | 0 | 0 | 0 | 1.8 | 0.5 |
| NBIS | 0 → 1 | 40 → 39 | 1 | 0 | 1 | 1.7 | 1.1 |
| USAR | 0 → 8 | 12 → 4 | 5 | 3 | 5 | 1.4 | 0.8 |
| ACHR | 0 → 0 | 1 → 1 | 0 | 0 | 0 | 1.3 | 0.7 |
| QUBT | 0 → 0 | 1 → 1 | 0 | 0 | 0 | 1.2 | 1.0 |
| CEG | 0 → 0 | 25 → 25 | 0 | 0 | 0 | 1.1 | 0.2 |
| APLD | 0 → 1 | 27 → 26 | 1 | 0 | 1 | 1.0 | 0.4 |
| ALM | 0 → 2 | 2 → 0 | 2 | 0 | 2 | 0.9 | 0.5 |
| FLY | 0 → 0 | 1 → 1 | 0 | 0 | 0 | 0.9 | 0.5 |
| LEU | 0 → 0 | 6 → 6 | 0 | 0 | 0 | 0.8 | 0.4 |
| ONDS | 0 → 4 | 12 → 8 | 2 | 2 | 0 | 0.7 | 0.4 |
| UAMY | 0 → 0 | 3 → 3 | 0 | 0 | 0 | 0.7 | 0.4 |
| ABSI（停） | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| ANNX（停） | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| BHVN | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| BIOA | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| CGEM | 1 → 1 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| GPCR | 1 → 1 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| IGC | 4 → 4 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| IVA（停） | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| KOD（停） | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| MNOV | 4 → 4 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| OCS | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| ORKA（停） | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| RGNX | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| SMMT（停） | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| TARA | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| TGTX | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| XENE（停） | 0 → 0 | 0 → 0 | 0 | 0 | 0 | 0.0 | 0.0 |
| PRAX | 3 → 3 | 0 → 0 | 0 | 0 | 0 | -0.4 | -0.4 至 0.0 |

## 附录 B　复核索引

- [生产角色和输入摘要](evidence/fast-lane-expansion-plan-20261228/scope.json) · [词表和启停](evidence/fast-lane-expansion-plan-20261228/terms-inventory.csv) · [26 家候选规则](evidence/fast-lane-expansion-plan-20261228/identity-review.json) · [完整召回负例](evidence/fast-lane-expansion-plan-20261228/negative-hits.csv)
- [四种口径分解](evidence/fast-lane-expansion-plan-20261228/scenario-breakdown.csv) · [1,760 行 ticker × 来源](evidence/fast-lane-expansion-plan-20261228/ticker-source.csv) · [修复后逐案](evidence/fast-lane-expansion-plan-20261228/post-audit.csv) · [29 组去重](evidence/fast-lane-expansion-plan-20261228/dedup-reconstruction.csv)
- [滑动峰值](evidence/fast-lane-expansion-plan-20261228/peaks.csv) · [库存敏感性](evidence/fast-lane-expansion-plan-20261228/stock-sensitivity.csv) · [实际分支与提交](evidence/fast-lane-expansion-plan-20261228/observed-latency.csv) · [工作量](evidence/fast-lane-expansion-plan-20261228/workload.json)

CSV 中 `post` 为修复后，`historical_actual` 为旧窗按当时启停重算资格，`historical_active` 为旧窗套当前启停，`wire_proxy_active` 再校正 IBKR。除显式标日均外均为区间总数，按 days 折日，汇总文件一次只选一个 dimension。净新增 W3 下限按回普通全部不进 W3、未知原路由已进入处理，上限按回普通全部进 W3、未知原路由未进入处理。持有的原文和原始任务回执留在本地分析区，未附新闻正文、密钥或生产写入脚本。
