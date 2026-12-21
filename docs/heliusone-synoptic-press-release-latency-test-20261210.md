# HeliusOne 与 Synoptic PR Newswire 时效性实测

测试窗口：**北京时间 2026-12-10 03:56:39.100 至 2026-12-10 04:16:39.106，1200.007秒，约20分钟**。只做独立采样与只读对照，未修改生产架构。

## 1. 结论

**HeliusOne 本轮没有体现出独立低延时 PR Fast Lane 的价值；Synoptic Preview 已显示同稿先发优势，值得作为候选，但尚未证明正式付费流能稳定在原发后数秒内到达。**

- HeliusOne 收到 100 条不同ID新闻，其中 5 条 PR；Synoptic 收到 6 条 PR。实测 PR 来源见下表，覆盖结论仅限这个窗口。
- HeliusOne 的 WebSocket 和文章详情均以摘要为主；本轮详情请求没有取得完整正文字段。原站正文另行 HTTP 获取成功不等于 HeliusOne API 提供全文。
- Synoptic 的 `vendorMetadata.body` 可随标题一起到达；较长样本截断在4000字符。短文可以接近完整，长文仍需要抓取原站。
- 原站 `datePublished` 为分钟粒度。下文“发布时间→收到”是相对标称时间的差值，不能视为精确到秒的首发真值；同稿跨通道先后顺序使用同一台服务器的实际接收时间，证据更直接。

## 2. 接入、字段与实际覆盖

| 项目 | HeliusOne Pro | Synoptic PR Newswire Pro Preview |
|---|---|---|
| 实际入口 | `wss://api.heliusone.com/v1/stream`，使用试用凭证 | `wss://ws-preview.api.synoptic.com/v1/on-stream-post?streamIds=01M59VCCSSSPX869ABKCDDNW1Z` |
| 本轮 PR Newswire 样本 | 5 | 6 |
| 其他 PR 来源 | {} | 本入口只针对 PR Newswire |
| PR 中非空结构化 Ticker | 2/5，标签 ADGM, STEP | 0/6 |
| 发布时间字段 | `published_at`；WS中的 `ingested_at` 本轮为空，详情可取得入库时间 | `createdAt` 是 Synoptic 帖子创建时间；本轮未提供可直接使用的原始发布时刻 |
| 主要文本字段 | `title`、`summary`、`url`；详情仍为同类字段 | `text`、`vendorMetadata.headline/body/companyName/dateline/url` |
| 标题帧内近完整正文 | 0/5 | 2/6（原站5词片段覆盖≥95%） |
| 通过帧内正文或补取原站取得正文 | 5/5，全部依赖原站 | 6/6 |

HeliusOne `/v1/sources` 返回的目录不是实测覆盖保证：PR Newswire 标记 active；GlobeNewswire、GlobeNewswire Earnings 标记 inactive；Business Wire 以 `Google News: Business Wire` 出现。这不能等同于三个 Newswire 的直接低延时授权分发。其他普通财经、SEC、全球新闻虽有推送，本报告不把它们混入 PR 延时统计。Ticker 标签也需要经过交易标的映射校验。

主表只统计商业Newswire新闻稿。另收到1条FTC监管公报，虽然供应商标记 `type=press_release`，但不属于商业Newswire分发，单独保留在CSV和JSON；其返回发布时间为12:00 UTC、首次推送为20:10:56 UTC，不能仅据该字段认定真实首发已过去8小时。本轮没有核实该公报原始精确首发时间。

官方说明：[HeliusOne News API](https://heliusone.com/newsapi)、[HeliusOne API定义](https://api.heliusone.com/openapi.json)、[Synoptic Pro产品页](https://synoptic.com/p/streams/pr-newswire-1st-tier)。Synoptic 产品页只承诺标题、正文开头和原文链接；公共订阅回执也明确返回 `delaySeconds=10`。

## 3. 延时分布

单位：秒。P50为中位数，P90/P95为最近秩；小样本的P90/P95可能同为最大值，不能据此推断长期尾延时。

若原始时间只是向下截断到分钟，按该标称时刻计算的单条延时最多可多计近60秒。`createdAt` 也不能用来替代原发T0；它只适合计算平台创建至Preview回调的这一段。

| 指标 | n | P50 | P90 | P95 |
|---|---:|---:|---:|---:|
| HeliusOne：原站标称发布时间→首次收到 | 5 | 70.644 | 191.673 | 191.673 |
| Synoptic Preview：原站标称发布时间→首次收到，实测 | 6 | 23.095 | 52.695 | 52.695 |
| Synoptic：上述实测逐条减10秒，仅估算 | 6 | 13.095 | 42.695 | 42.695 |
| Synoptic：平台 createdAt→Preview收到 | 6 | 10.201 | 10.470 | 10.470 |
| HeliusOne：原站标称发布时间→供应商入库 | 5 | 70.499 | 191.536 | 191.536 |
| HeliusOne：供应商入库→本机收到 | 5 | 0.145 | 0.156 | 0.156 |
| HeliusOne：标题→正文取得（补抓原站） | 5 | 0.525 | 4.514 | 4.514 |
| Synoptic：标题→正文取得（帧内或补抓原站） | 6 | 0.989 | 1.259 | 1.259 |

**Synoptic减10秒不是正式付费流实测。** 该运算仅去掉官方声明的 Preview 人为延迟，不会消除生产者获取原稿的耗时、原站时钟/分钟粒度误差、网络时间，也不证明正式版与 Preview 完全同路由。没有把负值截为0。

正文就绪时间是本轮实际取得正文的时刻，属于可用性的观测上界，不能据此认定原网页此前不可用。HeliusOne 的补抓路径先请求详情、再取原站，因此包含这一步请求开销。

## 4. 同稿比较与覆盖差异

同稿优先使用去追踪参数后的规范化 URL；标题匹配要求规范化标题完全相同，且可用发布时间相距不超过600秒。不同Provider重复、BroadTape重复不增加新闻样本分母。

| 被测源 | 对照 | 同稿n | 被测源先到 | 对照先到 | 被测源−对照 P50/P90/P95（秒） |
|---|---|---:|---:|---:|---|
| HeliusOne | DoxAgent prnewswire_massive | 4 | 0 | 4 | 1.159 / 1.809 / 1.809 |
| Synoptic Preview | DoxAgent IBKR by ticker | 1 | 0 | 1 | 9.920 / 9.920 / 9.920 |
| Synoptic Preview | DoxAgent prnewswire_massive | 4 | 4 | 0 | -46.945 / -32.186 / -32.186 |
| Synoptic Preview | IBKR BroadTape | 1 | 0 | 1 | 9.933 / 9.933 / 9.933 |
| Synoptic Preview | helius | 5 | 5 | 0 | -40.245 / -33.725 / -33.725 |

负值表示被测源更早。现有 `prnewswire_massive` 是 **DoxAgent 自有的全量采集源**，本轮保留的 `discovery_method=http_listing` 与 `pipeline_trace.listing_received_at` 证明实际走 PR Newswire 列表页，不能误称为 Massive.com 商业新闻API。比较采用该真实发现时间，而不是数据库最终落地、正文完成或分发到某只股票的时间。

在有效同稿样本内，Synoptic Preview对HeliusOne为5/5先到（100%），对现有PRN列表采集为4/4先到（100%），对IBKR为0/1先到（0%）。两源绝对延时表使用的分母分别为5和6，应以同稿配对比较判断先发优势，不能直接拿不等样本的P50证明通道快慢。

IBKR 对照独立使用LIVE连接、clientId=20710，订阅 `DJ:LEN` 和 `DJ:N_PRL`，沿用既有只读回调工具。共观察 269 个Provider+ArticleId，剔除/标记冷启动旧消息后，有 8 个窗口内PR标题主题；与两个被测源的有效同稿匹配数为 **1**。IBKR同稿结果见上表。 生产个股IBKR原始回调另作被动核对，本窗口保留 3 条；监测标的范围不同，因此不把未命中视为供应商漏报。

逐稿记录（北京时间，完整ID、原始字符串和分源正文就绪时间见CSV）：

| 新闻稿 | 原站标称发布 | Synoptic Preview首次收到 | HeliusOne首次收到 | DoxAgent PRN列表首次发现 |
|---|---|---|---|---|
| [ADGT Advances UAE-Owned Payments Technology with Abu Dhabi Expansion and Manufacturing Plans](https://www.prnewswire.com/news-releases/adgt-advances-uae-owned-payments-technology-with-abu-dhabi-expansion-and-manufacturing-plans-302962417.html) | 03:58:00.000 | 03:58:52.695 | 04:01:11.672 | 04:01:09.863 |
| [Erebor Bank Partners With Cincinnati's Warsaw Federal to Bring Capital to Underserved Communities](https://www.prnewswire.com/news-releases/erebor-bank-partners-with-cincinnatis-warsaw-federal-to-bring-capital-to-underserved-communities-302962415.html) | 04:00:00.000 | 04:00:10.446 | 04:01:09.952 | 04:01:09.863 |
| [Hogan Lovells Cadwalader secures ADGM license](https://www.prnewswire.com/news-releases/hogan-lovells-cadwalader-secures-adgm-license-302962418.html) | 04:00:00.000 | 04:00:35.392 | 04:01:10.643 | 04:01:09.863 |
| [Small Business Roundtable, in Partnership with Public Private Strategies and Novel Strategies, Puts Entrepreneurs at the Center of North America's Economic Future With EX26](https://www.prnewswire.com/news-releases/small-business-roundtable-in-partnership-with-public-private-strategies-and-novel-strategies-puts-entrepreneurs-at-the-center-of-north-americas-economic-future-with-ex26-302962419.html) | 04:00:00.000 | 04:00:37.677 | 04:01:11.402 | 04:01:09.863 |
| [Did Hims & Hers Health, Inc. Insiders Breach their Fiduciary Duties to Shareholders?](https://www.prnewswire.com/news-releases/did-hims--hers-health-inc-insiders-breach-their-fiduciary-duties-to-shareholders-302962284.html) | 04:15:00.000 | 04:15:10.497 | — | — |
| [Ageing Populations and the Future of Private Wealth in Focus at STEP Global Congress in Bermuda](https://www.prnewswire.com/news-releases/ageing-populations-and-the-future-of-private-wealth-in-focus-at-step-global-congress-in-bermuda-302962369.html) | 04:15:00.000 | 04:15:10.797 | 04:15:51.042 | — |

本窗口未出现的新闻不能当作永久不覆盖；特别是窗口尾部未追上的稿件可能在结束后到达。本轮不延长采样，也不以历史补拉冒充自然实时样本。

覆盖关系：Synoptic的6条商业PR中，HeliusOne在窗口内收到其中5条，现有PR Newswire列表采集收到其中4条；IBKR对照及生产个股订阅均命中其中HIMS律师调查稿1条。对这些有限样本可谈窗口内增量，不能外推成全市场覆盖率。HIMS稿的IBKR BroadTape于04:15:00.563934到达，生产HIMS个股DJ-GM回调于04:15:00.577017到达，Synoptic Preview为04:15:10.497321；Preview分别晚9.933秒、9.920秒。Preview逐条减10秒后只会得到相对这两路IBKR约67/80毫秒的估算领先，不能据此宣布正式付费接口具有优势。生产个股对比使用 `raw_payload.callback_at`，未使用可能属于既有记录的 `collected_at`。

## 5. 延时机制与增量价值

**HeliusOne：主要等待发生在供应商入库之前。** 详情返回的 `ingested_at` 与同机首次WS接收时间相差约亚秒，而原站标称发布时间至入库明显更长。WebSocket解决的是入库后的推送，无法消除源头抓取、来源列表/RSS更新、缓存、采集调度及入库前处理。多稿在数秒内成批到达、且与现有列表采集处于相近时段，符合上游批量发现/处理的表现；本轮没有供应商内部日志，无法断言确切轮询周期，也不能认定双方共享同一个上游。

**Synoptic：可以直接辨认约10秒的 Preview 人为等待。** `createdAt→接收`分布与官方声明一致；扣除后仍包含生产者把原稿送入Synoptic的时间和网络。部分帖子创建时间接近原站标称分钟的起点，部分落在该分钟后几十秒，且日期元数据粒度不足，因此只能说明具备更早获取的迹象，不能声称“正式版稳定亚秒/数秒”。

**对现有 DoxAgent 的价值：** Synoptic Preview 的同稿领先是实际接收时间差，不依赖原站时间精度；这使它成为 PR Newswire Fast Lane 的可行候选。完整长文需要补抓原站，结构化Ticker本轮也不足，接入价值应按更早发现来衡量。HeliusOne 本轮未带来更早的PR发现或可验证的新Newswire增量，且仍需原站正文，暂不建议为低延时PR目标增加它的生产接入。

对于现有列表采集的落后，本次比较包含公开列表页的刷新/缓存、轮询相位和请求耗时，不能全部归因于Newswire的统一上游分发；同样不能据此许诺只缩短本地轮询就能追平Synoptic。本轮不实施生产改造。

## 6. 验证、限制与留痕

- 两条WS建立/异常事件数：3/0。结束标记、正文任务收尾和IBKR取消订阅均已记录。远端NTP已同步，生产采集容器保持原启动时间与健康状态；凭证临时文件在采样开始时删除。
- Synoptic在约第15分钟自动重新建立连接（北京时间04:11:40.819）；采样器没有记录该次关闭的close code，也没有异常帧，不能确认服务端关闭原因或宣称完全无缝无遗漏。未使用历史回补填充实时胜率；这也限制了覆盖结论。HeliusOne只建立了一次连接。
- 未进行历史高频轮询、交易调用、Gateway重启、生产部署或供应商正式付费接口测试。不同来源首次捕获用同机时钟，绝对发布时间仍受原站/供应商时钟与粒度限制。
- 这是20分钟、自然新闻的小样本。目录覆盖不等于实时覆盖，短文近完整不等于所有长文全文，单个快样本不等于稳定低延时服务。

可复核文件：

- [逐条PR时间与正文就绪CSV](../eval/helius_synoptic_latency_20261210/press-releases.csv)
- [完整分析JSON](../eval/helius_synoptic_latency_20261210/analysis.json)
- [原始接收、详情、正文HTTP及生产对照证据](../eval/helius_synoptic_latency_20261210/receipts.tgz)
- [独立脚本与口径](../eval/helius_synoptic_latency_20261210/README.md)
