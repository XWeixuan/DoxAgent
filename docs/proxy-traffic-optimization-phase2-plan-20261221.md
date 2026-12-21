# DoxAgent 代理流量优化第二阶段：实测、开发背景复核与实施方案

日期：2026-12-21。预算口径：**Flower 主套餐每月 800 GB，SSRDOG 等其他出口另列**。本轮为只读排查、有限网络测试及方案交付，未发布生产、未修改业务代码或生产配置。

## 结论与建议

1. **服务器直连有可落地的空间，但不能独自解决 800 GB 目标。** Yahoo RSS、The Fly 原生列表、Space.com RSS、DoD Releases 列表共约 **2.78 GB/日，83–86 GB/月**的 Flower 流量具备试切依据。它们尚未完成生产负载下的长期验收，收益是全量试切成功后的估算。
2. **应保留 Yahoo GraphQL、Investing、InvestorsHub 及若干行业源的代理。** 历史开发验收存在真实拒绝、持续请求限流或浏览器身份依赖，本轮也重现了部分问题。The Defiant 虽然直连内容有效，但出现 8 秒超时及持续明显变慢，撤出低风险直连名单；Barron’s 暂不按整源直连计算收益。
3. **最大的成本仍是 Yahoo 和 Investing 的重复完整页面采集。** 最后一组同步采样中，二者的 Flower 流量约 14.05、11.92 GB/日。Yahoo 的 RSS/GraphQL 已持续工作，不能把“优先轻接口”重复包装为新优化；进一步节省需要精简接口证明，或明确降低 HTML 补充轮询频率。
4. **SiliconANGLE 应取消 RSS，保留现有 HTTP，但它目前已直连。** 取消的是实际 RSS 网络请求，不能计入 Flower 节省。跨 ticker 的行业共享采集已生效，没有发现可以直接通过“再共享一次”消除的大规模付费重复请求。
5. **800 GB 尚未得到实际账单或完整周期运行证明。** 最新 Flower 瞬时速率约 **55.42 GB/日**，按恒定负载外推为 **1,663 GB/30 天、1,718 GB/31 天**。较温和的分钟级调整仍约 **830 GB/31 天**；更强的成本方案约 **783 GB/31 天**，只有约 17 GB 余量，仍不能称为稳定达标。

建议下一步先实施直连小范围试切与 SiliconANGLE 去 RSS；同时把下文 B/C 两组的分钟级真实采集延时作为明确的业务选择。**先前接受的 1–2 秒损耗，不能被默认为已经批准 5–10 分钟轮询。** 本轮不实施这些取舍。

## 1. 本轮证据与预算基线

### 1.1 采样方法及限制

- 对生产 Clash 做三组有限连接快照，对代理节点远端 TCP 做三组各 60 秒的包头采样；最后一组两种方法同步运行。只汇总长度和连接归属，不采集正文包，不安装常驻服务，不新增数据库计量。
- 列表测试共 **104 次有限请求**，已记录的编码响应约 **4.36 MB**；单响应限制 4 MiB 解压后数据，单请求 8 秒，最多三个测试线程。超时请求可能存在未完整计入的部分传输。测试期间不拿测试下载作为正常生产基线；最后同步窗口在列表探测结束后、DoD 补测之前。
- 七日队列只读查询：Yahoo SQL 约 5.08 秒、Investing 约 0.39 秒、五个行业源约 0.64 秒；三组原生输入读取合计约 4.24 MB，有查询时限和内容上限。没有新增高频 IO。
- 以下 GB 均为十进制。节点远端 TCP payload 包含代理协议开销及可能的重传，不等于运营商最终计费；连接快照可能漏掉极短连接。源级数据用于成本归属，不能当成完整账单。

|北京时间 / 60 秒窗口|Flower GB/日外推|SSRDOG GB/日外推|说明|
|---|---:|---:|---|
|19:36:53|48.34|9.27|前段代理节点远端流量|
|20:07:28|55.02|3.37|后段复核|
|20:09:11|55.42|3.59|与连接归属同步采样；Clash 全部流量约 59.23 GB/日|

这不是生产总流量在短时间内增加一倍。连接归属显示，Investing 的 Flower 份额从首窗 **6.03 GB/日**增至末窗 **11.92 GB/日**，首窗另有约 **5.30 GB/日** Investing 走 SSRDOG。付费出口合计接近，套餐间份额发生明显变化。**尚未证明具体是哪次活动身份/路由切换所致**，本轮未更换出口。不能一直沿用首窗较低的 Flower 比例估算套餐预算，也不能把流量挪给 SSRDOG 冒充节省。

最后同步窗口是后文成本模型的共同基准，不能用后窗总量配前窗单源节省量。当前差额为 **863 GB/30 天或 918 GB/31 天**。每天允许的平均额度分别是 26.67、25.81 GB。

桌面 Flower 用量缓存更新于 12 月 19 日，合计约 865.92 GB，已经过时；本轮订阅用量接口未取得成功响应。不能用这份缓存证明当前账期已用量、重置时间或本月剩余额度。方案以现时网络采样作外推，最终月度结论仍需运营商有效账期读数。

### 1.2 高成本来源及处理口径

|来源/主机|末窗 Flower GB/日|当前业务结构|本轮建议|
|---|---:|---|---|
|Yahoo 页面 finance.yahoo.com|14.05|33 个活跃 ticker，各自 HTML 补充头；另有 RSS/GraphQL|保留补充价值，分档调整频率或继续验证原生精简接口|
|Investing 页面|11.92|26 个活跃 ticker，原生浏览器；成本份额会随出口变化|保留身份与代理；减频只能作为显式业务取舍|
|InvestorsHub|5.91|26 个活跃采集单元，原生浏览器入口|保护时效，暂不降频或直连|
|Yahoo GraphQL|1.60|33 个独立轻列表头|保留；服务器直连 429|
|The Fly|1.50|36 个活跃 ticker 列表单元|原生 latest 列表直连试切|
|CoinDesk|1.36|3 个栏目，COIN/SECZ，共享采集|保留代理，成本方案降低栏目轮询频率|
|Barron’s|1.22|28 ticker × 3 个频道；另有约 0.37 GB/日 SSRDOG|已有条件请求保留；直连只作小范围容量试验|
|Power Magazine|1.09|8 个 RSS 单元，4 ticker 共享|保留第一阶段 RSS-only；强成本方案降频|
|The Defiant|0.90|2 个栏目，仅 COIN 绑定|保留代理；先确认实际业务产出，成本方案降频|
|Aviation Week 主行业源|0.74|5 个栏目，RKLB/ASTS 共享|保留代理与防旧缓存参数；成本方案降频|
|Space.com|0.55|1 个 RSS，RKLB/ASTS/FLY 共享|仅 RSS 列表直连试切|
|Yahoo RSS|0.54|33 个 RSS 头|与 GraphQL 分开配置，仅 RSS 直连试切|
|DoD Releases|0.18|共享公开列表，当前 German HTTP 路线|仅列表改为直连候选|

这些列表主机的可归属流量主要来自 Collector；Yahoo/Investing/IHub 完整页面来自浏览器容器。企业 IR 保持原样：首窗被动匹配到的 IR 相关 Flower 主机约 5.37 GB/日，只是归属估计，既不完整也不是不能下降的数学下界。**本轮没有主动探测 IR，也不将其列为削减项。**

第一阶段的 QZ gzip、Barron’s 条件请求、Power/Wccftech/Quantum Insider 单通道、Register HTTP-primary 均已经进入当前基线，不能再重复计为第二阶段收益。此前受 Site Access 故障影响的低流量窗口也不作为健康运行基线。

## 2. 为什么原来用代理：历史与当前测试合并判断

历史文件记录的是当时的观测，有些证明“直连失败”，有些仅证明“该代理成功”。两者必须区分；当前几次成功也不能推翻持续负载下的失败历史。

|来源|开发/验收背景|本轮实测|最终处理|
|---|---|---|---|
|Yahoo HTML / GraphQL|[10 月修复](site-login-maintenance-and-yahoo-repair-20261019.md)明确服务器直连 429、代理页面有效；[11 月时效排查](yahoo-finance-latency-diagnosis-20261103.md)证实轻接口与浏览器存在不同上游可见时间及独立故障价值|MU/INTC 的 HTML、GraphQL 直连均 429；代理分别获得约 12 张卡、50 条列表|保留代理；不能把 Yahoo 全局 HTTP 路线一起改为 direct|
|Yahoo RSS|上述历史不能自动推广到不同主机的 RSS|两轮、两 ticker 直连均有效；18/20 条，与同次代理列表一致；约 0.21–0.23 秒|按 rss rate_scope 单独试切，GraphQL/浏览器不动|
|Investing|[市场源开发](market-news-sources-20261002.md)记录同路线先 200 后 403/超时；生产源 v11 的 12 月 18 日变更理由明确撤回 HTTP 试验。最新[故障修复验收](global-news-source-failure-repair-20261221.md)再次证实真实 429、冻结浏览器及独立冷备/付费身份需求|独立 curl 直连及代理均 403，而生产原生浏览器有效|不得据 curl 测试替换原生浏览器，也不随意改其出口 IP；只讨论频率取舍|
|InvestorsHub|[市场源开发](market-news-sources-20261002.md)曾验证 HTTP 200 后再遇拒绝，最终采用现有 External Chrome 身份。第一阶段真实主入口成功但无可用 ETag/Last-Modified|本轮不额外增加探测；观察到实际主浏览器流量仍约 5.9 GB/日|保持身份、代理与周期；不把 Yahoo/其他站的直连成功推广到它|
|Barron’s 公共列表|[三频道修复](newswire-pagination-and-barrons-press-repair-20261201.md)说明 PressReleases 与其他频道不可混同；[12 月验收](message-source-latency-development-release-acceptance-20261208.md)存在短批全 200 后持续 403 的情况；既有路线分摊和退避有容量理由|MU 三频道直连均可解析，36/18/28 条与代理一致，约 0.29–0.80 秒|不是整源直连验收。28×3/20≈4.2 请求/秒若聚集一个 SG IP，风险与单 ticker 不同；只试一个 ticker，暂记整源节省为 0|
|The Fly|[原始开发](software-quantum-hardware-sources-20261026.md)采用已验证 US 原生 JSON；未找到“直连必然失败”的专门证据。历史明确匿名 API 有全文/预览区别，详情重抓不能凭空获得权益|MU、BE 两轮及连接复用补测均 50 条；原生记录、发布时间、description hash、access_type 完全一致。直连冷连接约 1.4–2.7 秒，复用约 0.36–0.55 秒，代理复用约 0.41–0.55 秒|latest 路径适合小范围试切；保留 more 分页原路线和所有预览/全文门禁，不新增详情重试|
|Space.com|[航天源实施](defense-space-message-sources-20261024.md)选了验证可用的 US RSS；未找到该 RSS 直连失败的明确验收结论，不能把 SSC/Army 当时 DNS 失败泛化到它|两次直连/代理 RSS 均 50 条，文章与发布时间一致，直连约 1.17 秒|仅 feed 试切，正文路线不随站点整体改动|
|DoD Releases|[最初航天开发](defense-space-message-sources-20261024.md)使用 German ArticleCS；[11 月迁移](rss-to-http-listing-migration-20261104.md)后来已改为栏目 HTML。材料行业源当前已经直连同一 Releases 页面|同一原生产解析器解析两路各 10 条，标题/URL/时间一致；直连约 0.08 秒，原代理约 1.80 秒|原来的 XML 出口经验不足以要求今天的 HTML 一直走代理；列表直连候选，不顺带改正文|
|The Defiant|[原始验收](coin-fintech-source-development-and-release-20261125.md)及[鲜度纠正](fintech-source-freshness-correction-20261126.md)要求保留真正 Recent Articles、正确 POST；已经撤回仅凭 Age 拒绝缓存的错误做法|两栏目有效语义内容相同；但直连出现 6–7 秒响应、一次 8 秒超时，复用仍约 3.6–5.1 秒，代理复用约 0.67–0.99 秒|**不采用直连**；仅改变轮询频率作为成本选项，不重加 Age 门槛|
|Power / Register / QI / Wccftech|原有固定出口及第一阶段单通道/轻响应均经过对应合同验收|Power 直连 200 却不是有效 RSS；Register 直连 200 却不是有效 JSON；QI/Wccftech 直连 403。代理合同有效|保留现路线；HTTP 200 不能当业务成功|
|CoinDesk / Aviation Week|[加密行业开发](coin-fintech-source-development-and-release-20261125.md)、[故障复核](message-sources-proxy-recovery-20261110.md)保留有效栏目和 Aviation 分钟 fresh bucket|CoinDesk 直连 429；其 native RSS 两路均 429。Aviation 直连 403、代理有效 25 条|保留代理。无有效证据支持用更轻但失效的 RSS 替换，Aviation 不删除防旧缓存参数|
|SiliconANGLE|[原始技术源开发](software-quantum-hardware-sources-20261026.md)说明 RSS 可能沿用旧标题，修改时间及正文版本仍有用；这不是付费出口依赖|AI/软件代表 HTTP 与 RSS 两路均能直连解析 30 条；现有生产四单元已走 direct|取消 RSS，保留现有 WordPress HTTP、date_gmt/modified_gmt/excerpt 与版本语义|

另参考[代理恢复记录](message-sources-proxy-recovery-20261110.md)及[订阅/DNS 根因报告](proxy-subscription-dns-root-cause-audit-20261130.md)：共享额度耗尽、代理端点 DNS 变化与站方拒绝是不同问题；节点名称、静态地区别名不代表当前套餐归属。以上直连均从生产服务器发出并关闭环境代理继承，避免本地 TUN 把“直连”实际送入代理。

**测试口径纠正：** The Defiant 首次两路比较的时间字段不同，是解析器在缺原生发布时间时使用了各自的 UNKNOWN_FIRST_SEEN，并非内容不同。随后使用同一冻结解析时间，成功响应的 URL/标题/摘要一致；但超时和慢响应仍存在，因此仍不采用直连。不能用 UNKNOWN_FIRST_SEEN 计算真实 publish→capture。

## 3. Yahoo Finance 专项：轻接口已在用，HTML 也有实际贡献

### 3.1 七日历史，不把首见当独有覆盖

窗口：北京时间 12 月 14 日 19:40 至 12 月 21 日 19:40。检查全部 **1,485 条 Yahoo origin、1,044 个 article_key**，不是抽样；剔除两篇窗口前已出现的文章，首见队列为 1,042 篇。

|首见单元|文章数|其中已有 PUBLISHED 的不同文章数|
|---|---:|---:|
|RSS HEAD|471|429|
|GRAPHQL_HEAD|244|213|
|HTML SUPPLEMENT_HEAD|327|310|

HTML 首见约占 31.4%，对应已成功发布队列约占 32.6%。其中既有评论，也有五角大楼 5 亿美元稀土回收投资、Cantor 听证相关披露等，不能全部称为低价值内容。

记录限制：Yahoo 同源 URL 的 origin key 不含单元，某 URL 被其中一路先发现后，另一路以后见到同 URL 未必留下第二条记录。因此 **327 不代表 327 篇永久独有稿，也不能证明这些稿以后一定会被轻接口补齐**；无法从现有 origin 精确重建“仅保留 RSS/GraphQL”的召回率和反事实延时。仅四篇 HTML 首见有更早同 canonical article 的其他 Source 记录，也不能据此宣称其余都是全局独家事实。

### 3.2 真实时效与接口可行性

- 对 input_revision=1、EXACT 时间、且 publish→capture 在 0–30 分钟内的限定样本，RSS 354 篇的中位约 792 秒，GraphQL 177 篇约 659 秒；HTML 只有两篇满足同一条件，不能公平比较三路总体时效。这些是**筛选队列**，不是全量延时 SLA；修订时间、RELATIVE 和 UNKNOWN 不混入精确延时。
- [11 月原始排查](yahoo-finance-latency-diagnosis-20261103.md)已发现实际稿件在 Yahoo 索引中延后约 10–20 分钟，以及轻接口异常时浏览器仍工作的窗口。换接口或减少几百毫秒 HTTP 耗时，不等于缩短这段上游真实延时。
- 当前 MU/INTC：RSS 18/20 条、GraphQL 50 条、HTML 约 12 张卡；GraphQL 编码体约 15 KB、完整 HTML 约 141–142 KB。它们的条数、排序、别名与可见时间不同，不能只按体积宣布等价。
- 现有 GraphQL 查询是 GetQSPLeafNewsStream/lightyearList；代码能识别 FinancePolarisTickerListNews/financeTickerList 的原生响应，不代表当前已主动使用该新查询。历史对照没有证明新查询更早完整覆盖。部分旧探针文件现已不在工作树，不能把 mock fixture 当新的线上验收。
- query1 finance/search 轻列表本轮通过代理有效 20 条、约 5.2 KB，直连仍 429；尚无历史证据证明它能取代 ticker 原生流，**暂不迁移，不计节省**。

### 3.3 具体方案

1. **确定候选：仅 RSS 直连。** 使用现有 YahooTransport 的 rate_scope、客户端复用、退避与总超时；给 rss 单独选 direct。GraphQL 和浏览器路线保持独立。不能修改一个全局 Yahoo 代理选项使 GraphQL 跟着直连。
2. **保留 GraphQL 30 秒头和 RSS 30 秒头。** HTML 不以“两个轻接口成功”作为永久不再访问的条件，否则轻接口不可见的新稿可能一直不被发现。
3. **HTML 补充频率提供 120/300 秒两档。** 分别减少计划完整页面请求约 75%/90%，末窗估算节省 10.53/12.64 GB/日。对依赖 HTML 首见的稿件，若到达相位均匀，平均额外等待约 45/135 秒；重设调度相位时单篇差额可能接近新周期 120/300 秒。它们是调度模型，不是假装已测得的 publish→capture 改善。
4. **只调 SUPPLEMENT_HEAD。** 不放慢 TAIL:YAHOO_TIME 的缺时间补全、已有退避后的恢复、bootstrap/gap recovery。独立 HEAD 当前不会因为 RSS 成功就执行一次浏览器兜底；不能声称已有即时浏览器兜底足以抵消补充减频。若需要失败加速，必须明确复用现有调度状态做窄范围调整、另验其真实额外请求，不把它作为本轮已存在能力。
5. **精简原生接口继续作为后续轻量试验，不给空白收益。** 用现有 parser/transport 验证 query 与覆盖后，才考虑代替部分 HTML。GraphQL count=50 缩小也暂不计收益：当前 GRAPHQL_HEAD 没有自动分页补偿，减少数量可能漏掉上游集中释放的批次，不能当无损优化直接配置。

HTML 减频还可能使快速滚动的 12 张卡在两轮之间消失，故除延时外也有覆盖风险；七日首见记录不足以量化这个损失。TAIL 时间补全产生的页面请求也不会随 SUPPLEMENT 等比例消失，**页面流量按周期线性下降是上限式模型，不是保证**。

## 4. 重复物理请求与共享采集

生产快照中有 171 个活跃非 IR Source，最近十分钟有 757 个工作单元。检查解析出的 120 组 endpoint plan，另检查带 URL 的 257 个运行单元、263 个不同端点 URL。动态浏览器内部请求和所有 POST body 不全在快照内，因此不是对全部互联网请求的形式化去重证明。

|发现|是否是可删的等价请求|实施判断与节省口径|
|---|---|---|
|同一行业 Source 被多个 ticker 订阅|通常已合并。生产共享键为 `(source_id, unit)`；Power 实际是 8 单元，SiliconANGLE 实际是 4 单元，不再乘绑定数|复用现状，不开发第二套共享层；不虚构数倍收益|
|DoD Contracts 在两个 Source 使用同一 GET/direct URL|同一响应可供不同 parser 使用，但源语义、绑定及分发不同|确认存在跨 Source 重复下载；目前直连，Flower 节省为 0。为它引入跨源缓存/事务不划算|
|DoD Releases 两个 Source 使用同一 GET URL|公开页面相同，路线分别 direct 与 German；补测同解析器两路一致|先仅把 legacy Releases 列表直连，可省约 0.18 GB/日；不依赖跨源合并即可实现。进一步统一物理 owner 要保持两个逻辑 origin/准入，暂缓|
|SIFMA 两单元 URL 都是 GraphQL endpoint|请求 body 不同：letters/advocacies 与 press-releases/news|不是等价请求，不按 URL 合并|
|FCC 多 ICFS 单元使用同一 widget URL|不同查询/过滤输入；仅 URL 相同不能证明 body 相同|暂不合并，不给付费节省估算|
|Yahoo 多 ticker GraphQL 同 endpoint|variables 中 tickerSymbol 不同|不能按主机/URL 合并；多 ticker 合集的前 50 条不等于每 ticker 50 条|
|The Fly 多 ticker JSON|可能包含相同新闻，但 symbols 和分页窗口不同|直连先解决付费成本；不做可能截断低活跃 ticker 的粗糙合批|
|正文跨 ticker 重复|已有 article 级正文复用；fetch_total 还包括重试/修订|不能把 fetch_total 或多个投递当作多次等价下载，也没有证据支持另建正文缓存|

结论：**本轮没有找到可通过小幅共享改造立即削掉数百 GB/月的付费重复请求。** 真正的大头是不同 ticker/入口各自完整页面的高频重取，不能用丢掉 ticker 过滤或分页语义的方法把它们变成“相同请求”。

## 5. 行业源：更积极，但按实际业务产出区分

下表为新的完整七日队列。PUBLISHED 按不同 article_key 计数，代表投递成功，不代表交易收益或独有重要事实；未形成投递也不自动证明源没有价值。

|来源|捕获文章数|由该 Source 成功发布的文章数|解释及措施|
|---|---:|---:|---|
|CoinDesk|28|14|COIN/SECZ 两绑定；另有 CONFIG_INCOMPLETE，不能把配置问题算成无用内容。保留三栏目覆盖，成本方案 20→120 秒，比直接删栏目更明确|
|The Defiant|44|0|44 篇均 UNKNOWN_FIRST_SEEN；该源未形成自身 delivery，唯一可见关联失败投递属于 Google/SECZ 的 JEV_HTTP_404，不能错归为 Defiant 的配置失败。需单独检查时间准入/实际业务链路，不能由 0 推断 0 价值。保留代理，成本方案 20→120 秒|
|Aviation Week 行业源|30|1|同文章跨源总计有 3 篇已发布；只有 2 ticker 订阅。允许积极降低行业源轮询，而不是为少量已知稿永久保留 20 秒全栏目请求。成本方案 20→120 秒，保留 5 栏目及 fresh bucket；Rocket Lab 专题不跟随改动|
|SiliconANGLE AI|34|13|HTTP/RSS 双通道不是按 ticker 各抓一份。建议 HTTP-only，20 秒不变|
|SiliconANGLE 软件|18|6|建议三个类别均 HTTP-only，20 秒不变；保留 modified 字段与正文版本语义|

SiliconANGLE 两个代表 RSS 编码响应为 81.5/86.3 KB，HTTP 为 22.3/22.7 KB。四类别取消 RSS，在持续 20 秒调度下，理论每天少 **17,280 次 RSS 请求**，按代表体积外推少约 **1.4–1.5 GB/日**响应；实际随退避、返回内容和调度而变。**付费代理节省为 0**。保留 HTTP 原有每类 30 条和四类别覆盖，不另外补一个低频 RSS 常驻分支。

Power 在第一阶段已选 RSS-only；当前 CEG/BE/LEU/APLD 四绑定，共享八类别。本轮不再恢复 HTML，也不默认删类别。若执行成本优先 C 组，可把 RSS 从 20 秒降到 120 秒，约省 0.91 GB/日，接受约 50 秒平均额外调度等待及快速滚动窗口风险；这属于新的分钟级取舍，不是第一阶段已经确认的成果。

其余尚有双通道的 Air & Space Forces、ANS、NBIS 官方 actor、Unmanned Airspace 等，本轮没有足以量化分支贡献及付费节省的新证据，不为了凑 800 GB 随意删。它们不是本轮已确认的大头，也不计入节省总额。

## 6. 距离 800 GB 的缺口与可选择的组合

以下统一使用末窗 **55.421 GB/日 Flower** 和同窗各源成本，保持其他工作负载、出口份额及响应体积不变。直连项均按候选全量成功计算；减频按计划请求数比例外推，**不是实测发布后收益或置信区间**。基线已包括第一阶段优化，下面各项不重复相加。

|组合|具体措施|省 GB/日|预计 Flower /30天|预计 Flower /31天|对 800 的差额|
|---|---|---:|---:|---:|---|
|L：低时效损耗|RSS/Fly latest/Space RSS/DoD Releases 列表直连；SiliconANGLE 去 RSS（付费收益 0）|2.78|1,579|1,632|仍超 779 / 832 GB|
|M：较温和减频|L + Yahoo HTML 120 秒 + Investing 原生头 90 秒|21.26|1,025|1,059|仍超 225 / 259 GB|
|B：较强减频|L + Yahoo HTML 300 秒 + Investing 原生头 300 秒 + CoinDesk/Defiant/Aviation 行业源 120 秒|28.64|803|830|仍超 3 / 30 GB|
|C：成本优先候选|B 的 Investing 改为 600 秒，并把 Power RSS 改为 120 秒|30.15|758|783|模型余量约 42 / 17 GB；尚未验收实际达标|

各主要动作的末窗估算，月节省以下以 31 天计：

|动作|节省 GB/日|节省 GB/31天|真实业务代价/边界|
|---|---:|---:|---|
|四项列表直连|2.78|86.2|不改计划周期；需生产小范围稳定性与真实首见验收，冷连接和失败可能消耗收益|
|Yahoo HTML 30→120 / 300 秒|10.53 / 12.64|326.6 / 391.9|HTML 首见稿平均额外等待模型约 45 / 135 秒；可能发生列表滚出，不保证召回不变|
|Investing 30→90 / 300 / 600 秒|7.95 / 10.73 / 11.32|246.3 / 332.6 / 351.0|原生首见稿平均额外等待模型约 30 / 135 / 285 秒；Google handoff 不改；页面/身份固定成本使线性节省可能偏高|
|CoinDesk 20→120 秒|1.13|35.1|约 50 秒平均额外调度等待；不删除三栏目，仍有快速批次覆盖风险|
|The Defiant 20→120 秒|0.75|23.1|约 50 秒调度等待；UNKNOWN 时间使真实 publish→capture 无法现成量化|
|Aviation 行业源 20→120 秒|0.61|19.0|约 50 秒等待；保留所有栏目，不改变付费墙/正文质量门禁|
|Power 20→120 秒|0.91|28.2|约 50 秒等待；不恢复 HTML、不删类别|

Investing 七日原生队列为 515 个 article_key，窗口前已存在一篇；514 篇首见中原生 HEAD 289、Google handoff 225，对应已有发布的不同文章分别 269、221。**原生浏览器不是无用冗余。** 降频不会自动让所有 269 篇改由 Google 无损接管，600 秒档必须明确接受这部分真实采集时效及覆盖风险。

成本方案的几个必要边界：

- C 组只有约 **2.1% 的 31 天余量**，一次响应膨胀、正文突发、重试或新增 ticker 就可能越过 800。当前 Yahoo 启用绑定 35、活跃头 33，Fly 启用绑定/实际活跃单元也不同；潜在绑定激活不能当作免费负载。
- 若以 **720 GB/31 天作为内部工作预算，预留 80 GB 应对波动**，C 仍缺 **约 63.5 GB/月，约 2.05 GB/日**的可确认节省。这个 720 是方案建议，不是用户已要求的新硬阈值。
- 暂不计收益的方向：Barron’s 整源直连容量验证通过后的约 1.22 GB/日（约 37.8 GB/月）；Yahoo 原生精简查询、GraphQL 更浅 head；少量跨源共享。它们尚不足以当现成结果填平安全余量。
- SSRDOG 当前远端约 3.59 GB/日，之前窗口约 9.27 GB/日，约 108–278 GB/30 天的**瞬时外推范围**。单独报告，不加到 Flower 的 800 中，也不从其他套餐转嫁成本来达标。
- **若业务只接受 1–2 秒级额外延时，本轮有依据的低风险项无法实现 800。** 如果可接受分钟级，上述 C 是可实施的成本候选，但仍需缩小估算误差并取得实际运行/账期证据，不能现在宣布目标完成。

## 7. 后续实施口径：窄改动、可回退、不加计量平台

本节是待执行清单；本轮没有应用这些变更。

1. **先做 L 组和 SiliconANGLE HTTP-only。**
   - `yahoo_transport.py` / `news_adapters.py`：仅 rss scope 选择已有 direct 路线，复用已有 route session、节流和熔断。保留 GraphQL 原路线与浏览器身份。状态码 403/429 不自动轮换出口；网络错误至多复用原有一次传输回退与统一 deadline，避免叠加探测。
   - `thefly_source.py`：只对 `/news/latest` 选择 direct，复用连接；`/news/more` 与所有匿名预览/全文判定保持原样，不顺带开放详情重抓。
   - Space.com：只对原 RSS URL 选择 direct。DoD：只改 Releases `Listing.route`。不按整个 hostname 全局覆写正文、登录或其他业务路线。
   - `rss_http_race.py` 的现有 source discovery mode：SiliconANGLE AI/软件均 HTTP-only，保留原 URL/每类条数/20 秒目标；用已经在 QI/Wccftech 使用的机制，不写第二套分支协调。
2. **Barron’s 先验证容量，整源收益暂为零。** 只用一个 ticker、保留三频道及有效 ETag 基线，约 0.15 请求/秒，在原生轮询中观察，不额外复制整源赛马。直连若需扩充列表专用路线枚举/回执合同，应显式实现，不能绕过既有授权正文身份或把浏览器 profile 改 IP。遇到拒绝按既有退避/回退口径处理，不做 403 后出口轮换。
3. **如选择 M/B/C，再单独实施对应周期。**
   - Yahoo 在 `polling_cadence.unit_interval()` 按 source_id + **SUPPLEMENT_HEAD** 精确覆盖，保留 HEAD、GRAPHQL_HEAD、TAIL 及 IR 分支。
   - Investing/行业源通过现有 Owner 更新相应 Source/绑定实际周期，同时维护默认值。不能只改 `SOURCE_INTERVALS` seed 后就声称生产现有绑定生效。
   - 在 Collector 的实际调度周期和物理工作单元上核验，不能只看 UI 配置。C 组保留原有浏览器访问方式、冷备身份、Google handoff、BODY 与覆盖类别，不另建 RSS 替代服务。
4. **不做跨 Source 通用缓存、常驻计量、数据库字节流水或新协调事务。** 现成共享机制已经解决的大部分问题不再重做；DoD Contracts 这种已直连的微小重复留待同源维护时处理。

### 轻量验收与回退

- 每个直连源先少量单元，观察正常轮询约 15–30 分钟，再扩大；不以这段短窗声称长期可靠。The Fly 保留现有并发和最小间隔，核对源定义两槽与运行时实际有效容量，重点检查冷连接是否造成排队；36/30≈1.2 请求/秒，不能只看一条 warm 请求就扩并发。
- 回归只覆盖受影响 transport scope、实际周期、有效基线 304、原生内容/发布时间/质量门禁、HTML timestamp tail、分支请求数、源绑定保持。企业 IR 源和 44 个绑定保持不变，以现有快照摘要核对；不主动重抓 IR 做验收。
- 验证实际网络请求减少/出口改变：借用现有日志、一次有限 Clash/节点前后快照及已有 Owner 状态，不落地新的持续流量记录。第一阶段有效基线条件请求和 gzip 保留。
- 业务时效记录 `published_at → first capture`，再区分 capture 后准入/BODY/投递；EXACT、RELATIVE、UNKNOWN 分开。已知稿的相同 URL/时间/正文 hash 可验证合同；HTTP 耗时、200、请求变少都不能替代真实首见验收。
- 自然新稿窗口有样本就比较，没有就报告样本不足，不无限等待行业自然新稿而长期搁置。分钟级方案的额外延时模型也不能冒充生产实测。
- 回退使用保存的路线/Source/绑定配置和原 discovery mode，无新状态迁移。直接恢复原周期，不顺带重置 Cookie/Profile、整库 checkpoint 或重复启动正文抓取。
- 发布后有必要再用代表性健康窗口核对模型，最终以运营商**有效账期**累计消耗判断 800；定点有限核验足够，不建立常驻计量系统。

## 8. 本轮交付及证据索引

本轮只增加本地审计材料、可复算摘要及此方案；无生产发布、无源开关/周期/出口/身份修改、无企业 IR 改动、无提交或推送。未运行无关的全库回归，因为业务代码未改。

- [可复算汇总与组合预算](../artifacts/audits/proxy-traffic-stage2-20261221/analysis-summary.json)：三组 Flower/SSRDOG 远端速率、三组源归属、组合公式、队列分母和探测总数。
- [最终同步源流量](../artifacts/audits/proxy-traffic-stage2-20261221/aligned-sample-60s.json)、[最终同步代理远端长度](../artifacts/audits/proxy-traffic-stage2-20261221/aligned-packets-60s.json)：预算模型共同基准。
- [活动源/绑定/单元与解析端点清单](../artifacts/audits/proxy-traffic-stage2-20261221/inventory.json)、[生产共享逻辑读取](../artifacts/audits/proxy-traffic-stage2-20261221/live-collector-sharing-code.json)。
- [两路对照第一轮](../artifacts/audits/proxy-traffic-stage2-20261221/direct-comparison-round1.json)、[第二轮](../artifacts/audits/proxy-traffic-stage2-20261221/direct-comparison-round2.json)、[Fly/Space/Defiant 补验](../artifacts/audits/proxy-traffic-stage2-20261221/direct-warm-contracts.json)、[Defiant 复用与超时反证](../artifacts/audits/proxy-traffic-stage2-20261221/defiant-warm-contracts.json)、[DoD 原解析器对照](../artifacts/audits/proxy-traffic-stage2-20261221/dod-direct-contracts.json)。
- [Yahoo 全七日历史](../artifacts/audits/proxy-traffic-stage2-20261221/yahoo-history-seven-days.json)、[限定时效摘要](../artifacts/audits/proxy-traffic-stage2-20261221/yahoo-history-summary.json)、[已发布首见队列](../artifacts/audits/proxy-traffic-stage2-20261221/yahoo-published-cohort-summary.json)。
- [Investing 全七日历史](../artifacts/audits/proxy-traffic-stage2-20261221/investing-history-seven-days.json)、[对应投递](../artifacts/audits/proxy-traffic-stage2-20261221/investing-delivery-records.json)、[五个行业源全七日队列](../artifacts/audits/proxy-traffic-stage2-20261221/industry-history-seven-days.json)。
- [上一阶段已发布成果](proxy-traffic-optimization-release-and-acceptance-20261221.md)：用于确认哪些收益已经包含在基线，不能重复记账。

后续实施优先级：**先 L + SiliconANGLE 去 RSS；不全站改直连；B/C 的频率与业务损耗单独选择；对 800 保留明确的缺口和验收边界。**
