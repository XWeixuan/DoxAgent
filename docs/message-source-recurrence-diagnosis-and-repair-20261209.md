# 消息源复发失败：根因、修复与生产验收

2026-12-09，北京时间。针对 FT、SEC EDGAR 及持续失败行业入口；间歇性故障不扩大处理。沿用 12 月 8—9 日最新执行效率架构，而非早期实现。

## 1. 结论与历时性对照

|来源/故障域|当前证据、为何以前没解决|本轮修改|
|---|---|---|
|SEC EDGAR：34 个 ticker 持续失败|原运行进程普遍 45 秒超时；同容器独立进程取 mapping/submissions 仅 88/379ms，共享限速记录没有未来预约积压。12-08 的 `9ea801e5f` 只在 HTTPX `PoolTimeout` 时换代；实际外层取消可先发生，故恢复分支未必运行。进一步实载证明，仅扩展换代并重启仍不足以恢复。|补齐自有客户端超时/取消退休、同代请求退出后关闭；更关键的是修复下述采集库排队与刷盘问题。BODY 仍缺上轮退休实现的跨角色差异也已补齐。保留 4/2 槽、2.5/2 rps、真实冷却及下一轮恢复，不同轮重试。|
|共享执行/健康持久化|运行采样发现 `finish/capture_page/configure_work` 的锁等待占用共享 I/O 线程；这些线程也承担 DNS、SEC 预约等工作。独立进程访问快不等于业务进程内没有排队。健康 flush 又在两次非阻塞拿锁失败后直接返回，持久头会长期留在旧失败/切换取消状态。|采集库操作先用一个协程侧 semaphore 排队，再进入原线程执行和原单写锁；复用 `StorageLane._execute` 的提交取消保护。独立维护线程的批量 flush 允许最多 100ms 等锁，仍为合并批写。没有加线程、服务、全局网络限流或逐轮同步遥测。|
|FT 列表：34 个绑定 partial|真实 Feed HTTP200，24 篇正常文章仍可解析；新增 `/video/<UUID>` 被已有文章 URL 合同拒绝。12-03 的 `706475cfe` 及后续处理识别了专题/募捐落地页，但未识别视频，单个异质条目再次污染整个 Feed 健康状态。|明确识别这种视频身份为非文本条目，保留 `non_article_entries.kind=video` 诊断；继续交付正常文章。未知文章身份仍报错，不把一切陌生 URL 静默跳过。未新增视频转录支持。|
|FT 正文|近四小时 18 篇文章均 UNAVAILABLE，原因包括 `access_combinations_unavailable` / `risk_combinations_exhausted`。实际正常浏览器导航确认 403 Challenge；订阅认证仍 VALID，不能归为登录过期。组合冷却可进一步让后续请求在本地被拒绝。|用户已通过 Challenge，既有 `ft-1` 随后验证两篇正文均 HTTP200/FULL，3,416 / 5,913 字符。保留 Profile、订阅和既有访问合同；历史失败未强写成功。工单缺失按用户要求仅诊断，见第3节。|
|9 个行业源共同 NameError|Utility Dive、BankingDive、CFTC Press/Trading Rules、Quantum Zeitgeist、CMS Coverage/Newsroom、MedTech Dive、Trucking Dive，共29个逻辑头。上轮 `e9d060bec` 新增 urllib 执行耗时闭包引用 `time.monotonic`，该模块却没有导入 time。旧测试多用上层 mock，未实际走该闭包。|补齐导入；新增测试执行真实 urllib 分支，只替换最底层网络读。未换入口、出口或降低频率来掩盖程序错误。|
|Fierce Biotech & Healthcare：44 个逻辑头|两个域名 bootstrap 的直连返回403，却被包装为“公共请求头缺失”；不是正则一定失效。旧方案直连与正文/分栏目强制直连覆盖，使单独调整某个步骤无法覆盖完整链。|四入口统一使用既有 SG 固定出口，保留原 Front/Node API、解析和付费门禁；去掉正文、Healthcare/Medtech 的旧直连覆盖。发布前4入口×2轮列表及8次正文全部有效；新 BODY worker 再验4入口均 FULL。没有运行时轮换或追加重试。|
|Federal Register / Transport|API 每日公开检查清单开放前，合法响应为 `count=0`、含 `meta.pil_unavailability_message`，不带 results。初开发只测试了开放时的结果数组，把每日正常空窗误判成接口变更。|仅接纳这个明确空窗形状；非零计数缺 results、任意错误 JSON 仍失败，原机构范围与正文身份检查保持。|
|Business Wire / Newswire 共享翻页|最终观察新出现 `no_overlap_within_page_budget`：八页合法响应没有与旧基线重叠，就抛异常。旧路径虽保留已解析消息，却丢弃新 checkpoint 并额外调用 RSS，使高产出波峰可能持续失败。之前“混合页不早停”的修复解决了另一方向的问题，未覆盖预算耗尽后的基线推进。|保留八页/12秒原预算及 PARTIAL 覆盖；预算耗尽只记 `page_budget_reached`，正常接纳消息并推进基线。下一轮可与已有数据重叠停止；不扩大翻页、不追历史全召回、真实请求/解析失败仍报错。四个 HTTP Newswire 源共用路径已做对应回归。|
|FERC / News Releases & Headlines：4绑定，未恢复|13:39 UTC 后连续403，首个12分35秒窗口37/37失败；现有 US、SG、TR、服务器直连均403，带/不带www及urllib/curl对照也失败。新源开发报告证明发布时抽样和PDF正文成功，但没有证明后续长时可达；不是本轮解析器或缺time导入导致。|本轮不以无证据的重试/轮换/关闭报错修饰。保留真实失败及订阅；尚无可验证稳定入口，精确封禁维度及是否频率触发未证实，需要站方可达的官方入口/授权或后续网络恢复。官方栏目仍公开存在：[FERC官方栏目](https://www.ferc.gov/news-events/news/news-releases-headlines)，搜索索引可见不等于生产可采。|
|Hunterbrook / HIMS|长期客户端持续无响应头；新客户端直连、SG、US 均能解析同一份171条列表。原 curl 退休保护只覆盖未发送情形，未覆盖发送后始终没有完整响应。|沿用原直连和请求预算；连续两次耗尽执行预算且未得到响应时退休该 publisher 代，下一轮重建。短取消和解析失败不算该证据；不在同轮多发请求。|

**没有把所有超时统一归为坏连接池。** 第一批换代补丁在正式负载下未过，保留了失败证据，继续定位并补齐共享排队/刷盘路径。短时线程快照未见耗尽，并不能排除波峰时锁等待挤占执行器；小线程池拥塞测试已证明改造后 DNS 类工作仍可执行。最初 HTTPX 内部故障的每一步不能唯一复原，不能把“新客户端快”冒充完整内部因果证明。

## 2. 实施与验收

- 保留 Collector/Client/BODY 容量、滚动物化、独立文章、正则/JEV竞速、已捕获输入/CAS/租约与成功 Spool 合同。没有变更订阅、监测词、正文 FULL 门禁；没有重放旧失败 FT 稿件来制造新首发信号。
- 使用现有正式发布 Owner，SHA256 `dad70241…8ac70fb`。逐角色从实际当前镜像薄覆盖，先 BODY 验全文，再 Collector。API、Bus、Site Access、Chrome Supervisor 未发布；FT 验证使用已有身份的正常按需生命周期。
- 基底逐文件核查：所选 Collector 文件均与本轮基线一致；BODY 的 SEC 模块缺旧退休逻辑，已单独读取 diff 后补齐，没有整目录覆盖角色差异。
- 第一批代码 `5e07a6a9a`；临时一次性代际探针 `64cfc06ac` 证明代际匹配，后续已移除；最终采集排队/刷盘修复 `83572da82`。重要变更均写入 changelog。
- 回归集合：213项源相关测试、46项客户端/性能测试通过；采集路径/效率集合34项、采集平面/新增集合30项以及最后Newswire/新增集合52项通过，集合有交集，不相加冒充唯一总数。原主干已有一项订阅数量断言失配，在未修改生产基线上复现后按现有数量更新；Windows文本读取用 UTF-8 模式运行，没有改产品去迁就测试。

### 生产自然窗口一：北京时间21:57:14—22:09:50，12分35秒

这是 `83572da82` 后不再重启/发版的正式全量生产负载。计数取两次小时聚合差值，不是独立请求数；共享物理采集与逻辑ticker头分开统计。既有累计失败没有清零。

|源|采集轮次增量|失败增量|窗口末状态|
|---|---:|---:|---|
|sec_edgar|1889|0|34 succeeded|
|financial_times_massive|40|0|34 succeeded|
|fiercebiotech_biotech|153|0|44 succeeded|
|utility_dive|40|0|3 succeeded|
|bankingdive_fintech|38|0|1 succeeded|
|cftc_press_releases|39|0|1 succeeded|
|cftc_trading_rules|77|1|2 succeeded|
|quantum_zeitgeist|64|1|15 succeeded|
|cms_medicare_coverage|38|0|2 succeeded|
|cms_newsroom|39|0|2 succeeded|
|medtech_dive_diagnostics|40|1|2 succeeded|
|trucking_dive|40|0|1 succeeded|
|federal_register_transport|40|0|1 succeeded|
|hunterbrook_hims|38|6|1 succeeded|
|corporate_ir_press_releases|10281|2|45 succeeded|
|ferc_news|37|37|4 failed|

FT 正文：人工通过后两次既有正常导航均FULL（3,416 / 5,913字符）；另在13:57后实际生产新发现文章中，14:14左右只读核实FT两篇、Fierce三篇均为READY/FULL。这与受控正文测试分开记录。SEC/IR这个区间没有新增文章样本，不能据空样本宣称新首发端到端性能通过。

IR 10,281轮中有2次间歇失败，最终45个逻辑头正常，未回退秒级轮询。CFTC Rules、Medtech Dive及Quantum各1次，已正常恢复；不能把修复导入错误等同于消灭所有网络偶发失败。Hunterbrook 6/38失败，已从连续卡死恢复为可采，但不能声称长期零失败。

同时记录未扩展处理的间歇失败：Calcalist 29/38失败、9次成功、末态3头正常，近期失败比例仍高；NIST、Google RSS、部分其他源也存在间歇失败，按本轮边界不追加重构。Business Wire于窗口后段新出现预算错误（10/25失败），已单独补丁，验收见下。

### Business Wire 补发后的独立验证

最终Collector于22:15左右上线。首快照仍含22:14旧版本失败头，过渡计数不用于唯一归因。另取已出现新版成功头后的 **22:16:54—22:20:08（3分13秒）**：Business Wire 7轮、1次失败，末态34头均正常；其后只读样本显示checkpoint版本推进至821，正常单轮1—2页、约1.1—1.3秒，成功重叠10/17条，未再观察到旧预算溢出错误。受控四源测试明确验证预算耗尽能推进checkpoint且下一轮正常去重。该窗口仍有一次聚合失败，具体响应未保留，不能唯一解释为网络抖动，也不能宣称已长期零失败；功能恢复与长期稳定性边界分开记录。

同一最终版本窗口：SEC 455轮、FT10轮、Fierce36轮、IR2,784轮，均无新增失败，分别34/34/44/45头正常；FERC9轮全部403，4头仍失败。Newswire补发观察长度短于前述主修复窗口，未冒充十分钟最终版验收。

### 发布凭据

- BODY镜像：`sha256:f2834f11442fe63ab02c4229e5ecce12caf7c26f617b40225bc1ddb892b7d6e6`。
- 主修复Collector镜像：`sha256:fbf31fb08d4bf9dfce40f58dee62d979130d853a5a844d326a1e998a1ff2c97f`。
- 最终Newswire补丁 `23d187096`，Collector薄覆盖仅 `newswire_listing.py`：`sha256:cecf3ffbff49ba7a7c6a260c05b392712e054314e6783000d1acac3968827127`。最终窗口另记录，不能把发布前观察冒充最后一版观察。
- 原正式Owner保持原SHA，沿用原角色当前镜像与环境，CAS检查及实际文件哈希检查通过。私有凭据：`/var/lib/doxagent/releases/dynamic-ownership-83572da8259b/`、`dynamic-ownership-23d187096bc0/`；BODY凭据在`dynamic-ownership-5e07a6a9ac37/body.deployed.json`。

## 3. FT 没有生成 Challenge 工单——仅诊断，未修复

生产 `ft-1.execution_mode=public_identity`。`recovery_policy.public_identity()` 为真后，`worker_runtime.py` 给请求加 `_public_ephemeral=True`；`runtime.py` 的 Challenge 分支明确要求该标志为假，才保留原页并进入 `_retain_challenge`。因此本次真实403只进入组合风险/最长15分钟退避，返回结果没有 recovery/challenge task ID。只读 Registry 查询也没有 ft-1 的 Challenge 工单；**这是后端未创建，不是前端漏显示。** 站点的 `unknown_handling=human` 并不能覆盖这个更早的身份模式分支。

用户通过验证后，认证记录于 UTC13:40:41更新为 VALID、session revision=4；此后两篇正常正文实测 FULL。按本轮追加要求，**没有改身份 execution_mode、公共临时策略、工单创建或展示逻辑**。未来应单独评估：对持有订阅会话的按需身份，如何接回既有人工交接合同，同时保留真正公共临时身份的轻量行为；不是给所有公共源增加永久恢复体系。本轮不承诺 FT 今后再遇真实 Challenge 可以全自动无人干预。

## 4. 验收边界与证据

Bloomberg 仍有既有403/Challenge；本轮没有靠删除它的入口、关错误或重建 Profile 制造全局绿灯。其他间歇性故障按用户要求不扩入修复。旧累计失败不会被清零，当前健康、自然新增正文、受控全文验证和历史失败分开记录。

可审查的脱敏聚合证据：[生产计数、镜像与路径对照](evidence/message-source-recurrence-20261209.json)。本地原始诊断位于 `artifacts/audits/recurrence-20261209/`：初始及各阶段快照、独立 SEC 对照、Fierce 两轮与实际 BODY worker 样本、FT 人工前后正常访问、线程/拥塞诊断和最终窗口。私有发布 manifest 与原始页面不提交 Git。开发在隔离工作树，原主目录其他未提交工作未被覆盖；最终报告同步原 docs。
