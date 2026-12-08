# LEU / TEM / NTRA 消息源开发与验收（2026-12-08）

## 交付范围与架构

新增11个外部消息源，扩展DOE、POWER、FDA、Fierce、STAT五个现有集合的7个内部入口，并给企业IR聚合增加 `leu.press / tem.press / ntra.press` 三个专属渠道。既有EXIM复用。LEU订阅文字中的“FLY专用”按本轮LEU专用处理；TEM/NTRA客户集合只绑定各自ticker；CEG增加NucNet。

复用现有20秒共享FEED、站点并发/请求预算、独立BODY、去重、相关性与Bus链路。不增加浏览器、身份、常驻采集服务或第二套测试系统。POWER按本轮要求升级为By Distribution，保留原CEG/BE内部栏目定义并增加LEU的核能+Fuel，HTTP/RSS继续并行；没有将RSS单独宣称为实时发现方案。

## 实际入口勘察与实现

| 集合 | 实现与实际覆盖 |
|---|---|
| DOE / Nuclear Energy, EDF & Electricity | 增加NNSA News；原HTML `listing-item` 卡片，独立FEED任务 |
| POWER Magazine / Energy | Fuel HTTP分类页与原RSS并行；核能/储能栏目不拆外部源 |
| NucNet | All News HTML当前5条，约跨2个工作日；文章存在明确 `paywall-box`，无订阅时不接受预览为FULL |
| Yonhap / Energy & Resources | 指定韩文能源资源列表25条，韩国时区；正文HTTP可读 |
| LEU Advanced Nuclear Customers & Peers | Oklo SSR；X-energy NIR；Radiant Next SSR；Antares Framer SSR；KHNP English bbs84/key565。各入口独立，某个失败不阻塞其余；KHNP保留nttNo身份，标题排除摘要 |
| Interfax / Rosatom | 指定俄语topic40条；莫斯科时区。增加俄文字词标题匹配，解决同一标题被英文分词器拒绝的问题 |
| FDA | 增加Oncology批准表与CDRH日期分组更新；日期精度为DATE，培训目录链接不冒充独立完整新闻 |
| Fierce | 实测前端Fronts `51701`（Medtech）、`3991`（Healthcare AI），复用公开客户端请求头及JSONAPI节点/全文；仍检查发布状态、赞助和meter gate |
| STAT | 在原集合增加Health Tech；HTTP列表，抽测付费文章如实返回subscription_required |
| CMS Newsroom | 指定Articles页面HTML列表，urllib普通HTTP传输可用；页面模板12:00不能被BODY提升为精确发布时间 |
| CMS Medicare Coverage | 官网JS实际调用 `national-coverage-whats-new-report.ashx?timeframe=30`；区分五组nodata与坏响应，保留NCD版本及其他文件query身份、更新日期。样本报告合法空，另用真实历史NCD372v2验证完整正文面板 |
| GenomeWeb | 官网页面Fusion原生 `story-feed-sections` API `/news` 30条；列表不采用API里带出的付费长正文；digital/registration-required/premium保留访问限制 |
| MedTech Dive | 指定Diagnostics HTTP列表25条，普通urllib传输可用；不需要Chrome |
| ACLA | All News原生WordPress posts元数据；BODY只在需要时取单篇全文 |
| TEM Customer Press Releases | Merck实际WordPress post type为news_item（普通posts为空）；Moderna官网使用IssuerDirect/QuoteMedia，按官方widget的MRNA、来源、排除项抓取，正文getStory校验标题与MRNA身份 |
| NTRA Customer Press Releases | Genentech官方完整年份表；Roche Gatsby页面只有组件配置，实际调用 `api-prod.roche.com/externaldatasources/news?category=media&year=YYYY&page=1`（每页10条），年参数必需；官方HTTP正文可读 |
| 企业IR | Centrus为NIR表格而非article卡片，补齐同一NIR解析器支持；Tempus/Natera Q4 API保留RevisionNumber，真实非零时钟为EXACT，午夜日期占位保持DATE；三个渠道均20秒，仅绑定对应ticker |

CMS与MedTech的curl请求403而普通urllib成功，选定已实测传输，不引入验证绕过或轮换身份/IP。X-energy、Merck、POWER及三个IR采用既有固定美国HTTP路由。Fierce Medtech BODY使用与已验证列表相同的direct路由，避免旧SG路由TLS错误。

## 资源与质量修正

- Merck长稿含完整临床/安全/财务细节，单篇约115k字符；FEED只取标题、摘要、日期、ID和modified_gmt，不每20秒下载30篇全文。BODY按单篇原生API获取，不摘要关键事实。
- Fierce每轮仍重新取Front，新UUID当轮立即读元数据。仅旧UUID的瘦元数据在同一HTTP客户端内复用60秒、最多256条；不缓存列表或BODY，改标题/状态最长约60秒后复核。物理请求证据不引用缓存的旧网络请求。
- Radiant无日期的置顶卡片不借用旁边文章日期；日期未知保留UNKNOWN_FIRST_SEEN，带日期列表的同URL可补齐。
- CMS文件不同query/version与KHNP不同nttNo不被通用去query逻辑合并；CDRH同URL更新沿用现有修订/ARTICLE_ONCE语义。
- NucNet明确付费墙、GenomeWeb付费字段和STAT订阅预览都不能记作FULL。无账号不宣称这些站点正文完成。

## 抓取与正文验收

以下是生产网络、隔离导入候选代码的只读测试，不写Bus、不调用研判模型；完整脱敏结果见 `diagnostics/nuclear-health-source-preproduction-20261208.json`。

| 源/入口 | 列表数 | 抽样正文 | 备注 |
|---|---:|---|---|
| yonhap_energy_resources / 0 | 25 | FULL (1591字符) |  |
| nucnet_news / 0 | 5 | UNAVAILABLE (0字符) | subscription_required |
| leu_nuclear_partners / 0 | 12 | FULL (5431字符) |  |
| leu_nuclear_partners / 1 | 10 | FULL (9152字符) |  |
| leu_nuclear_partners / 3 | 46 | FULL (3926字符) |  |
| leu_nuclear_partners / 4 | 10 | FULL (1946字符) |  |
| leu_nuclear_partners / 2 | 9 | FULL (3700字符) |  |
| cms_newsroom / 0 | 10 | FULL (4083字符) |  |
| cms_medicare_coverage / 0 | 0 | — (0字符) |  |
| interfax_rosatom / 0 | 40 | FULL (1115字符) |  |
| medtech_dive_diagnostics / 0 | 25 | FULL (2075字符) |  |
| genomeweb_news / 0 | 30 | UNAVAILABLE (0字符) | subscription_required |
| acla_news / 0 | 30 | FULL (1888字符) |  |
| tem_customer_news / 0 | 30 | FULL (115689字符) |  |
| ntra_customer_news / 0 | 535 | FULL (15668字符) |  |
| tem_customer_news / 1 | 49 | FULL (14286字符) |  |
| fda_release / 0 | 212 | FULL (2267字符) |  |
| fda_release / 1 | 125 | FULL (3189字符) |  |
| ntra_customer_news / 1 | 10 | FULL (12606字符) |  |
| fiercebiotech_biotech / 0 | 10 | FULL (2077字符) |  |
| fiercebiotech_biotech / 1 | 8 | FULL (2506字符) |  |
| doe_energy_news | 10 | FULL (2793字符) |  |
| stat_biotech_trials / 0 | 29 | UNAVAILABLE (0字符) | subscription_required |
| cms_medicare_coverage | — | FULL (17859字符) | 历史真实NCD，不是新稿时效样本 |
| power_magazine_energy | 30 | FULL (31889字符) |  |
| leu.press | 4 | FULL (12102字符) |  |
| tem.press | 30 | FULL (7437字符) |  |
| ntra.press | 30 | FULL (8870字符) |  |

## 真实时效验收边界

轮询20秒是调度目标，不等于publish→Bus保证。Age/Cache-Control只保留诊断；没有因Age>30秒判失败，也没有靠随机参数宣称消除缓存。已核对原页面结构及其真实数据接口，并在多个时点实测列表变化，但启动时已存在文章的年龄不作为抓取延迟。仅日期、更新日期、未知时间与精确发布时间分别保留。

尚无足量“观察开始后新发布”的自然新稿队列证明publish→首次可见→首次采集→Bus的分布，因此**真实低延迟及长期完整正文成功率尚未通过业务验收**。CMS当前30天报告全nodata，历史文件FULL也不能证明新文件发现时效。生产正式包、订阅与五ticker词表开关的实际回执见本文后续追加。

## 订阅及词表

新源默认组合与初始化默认物化均支持LEU/TEM/NTRA；IR只绑定own endpoint，客户集合不交叉。LEU NRC Event licensees配置 American Centrifuge Operating、United States Enrichment Corporation、Centrus Energy，不复用CEG的Exelon别名。

后续补充授权：应用用户提供的FLY、HIMS、LEU、TEM、NTRA五份词表，精确保留各自L1/L2/Massive/相关性定义/X账号，替换expected_revision为实时版本，启用全部已绑定正式源（不复活退役源、不扩张未绑定集合）。LEU包含en/ru/ko；TEM和NTRA文件X账号为空，不能杜撰官方账号。输入仅存私有配置路径，不提交Git。

HIMS已激活；发布前FLY/TEM/NTRA初始化未完成、LEU没有初始化记录。配置开关与候选命名空间可以先就绪，正式轮询遵循原初始化激活流程，不强改初始化状态或执行修复模型。

## 测试与发布

定向组合回归309项通过；8项既有失败均在未修改的0900e5452基底复现：旧医药组合固定绑定数量1项、RSS race异步持久状态断言1项、IR reliability异步状态持久化断言6项（该文件基底也是6通过/6失败）。新增23项来源/正文/配置测试及IR/传输合约通过。五份真实词表在隔离数据库应用、全绑定启用后再次执行零变更，未更改ticker生命周期。新文件Ruff全量与既有修改文件fatal检查通过。生产发布、正式包复测与短窗观察回执后续追加。


## 追加：FDA CDRH真实列表差异修复

连续观察并非时效通过：20个逻辑入口、12轮共240次列表请求均通过解析，但未见基线之后新URL。另在较早的正式适配器抽测中CDRH得到125条并包含12月7日“Celebrating 50 Years of Protecting Patients, Advancing Medical Device Innovation”，后续同URL GET只给124条，缺少该真实通知；这是实际内容差异，而非仅Age推断。

现场同URL GET/空POST对照：GET连续4次均缺通知（Last-Modified17:19:35Z）；POST前3次均有通知，第4次在诊断15秒截止失败。节点shortlink403、_format=json超时，未采用。随后通过正式ListingAdapter和正常12秒网络预算进行3次独立POST测试，均得到125条并包含通知，无失败，请求/解析耗时7.54、4.85、3.55秒。仅将新增CDRH入口切换为已验证的只读POST；其他FDA入口不改，不加随机参数，不把旧GET伪装成健康兜底。POST长期稳定性仍需生产观察，不能将3次成功外推为100%稳定。

这证明该通知在POST比当前GET副本更早可见，无法据此量化从官方原始发布时刻起的秒级延迟（通知仅日期）。后续只补发Collector这一文件的窄覆盖，其余三消息角色与Site Access/Chrome不再重启。


## 追加：正式源整体状态中的Fierce旧入口恢复

词表应用后的真实Collector头显示，旧Biotech入口通过SG路由出现TLS失败，原Healthcare Telehealth入口出现45秒多阶段排队超时，新Medtech/Healthcare AI两入口已成功。对同一Biotech Fronts51691实测：direct 200/10条（0.06秒），公开正文JSONAPI200/5630字符；SG相同官方公开请求头复现SSL失败。将Fierce公共源默认路由改为已验证direct；原hims_fierce也与bio/nh一样使用既有publisher operation capacity，避免同一串行节点序列逐个重新排队。没有扩张物理并发或改其他publisher。只更新Collector与BODY实际用到的两个文件，API/Bus保持原验收版本。其他旧HIMS客户Lilly/Ro的403另行如实报告，没有默认为HTTP正常。


## 最终生产回执与词表启用

- 已同步origin/main。功能首版 `cc5d3ecdd` 窄发布API/Collector/Bus/BODY；CDRH POST修复 `5f422ce0d` 仅Collector；Fierce直连/容量补修 `459ed4b96` 仅Collector/BODY；续轮询304修复 `002d34e39` 仅Collector。
- 最终API/Bus运行cc5d3ecdd，BODY运行459ed4b96，Collector运行002d34e39。四角色running，API/Collector健康，全部restart_count=0；根据分角色发布清单合并校验，源文件哈希零差异、实际镜像与正式owner台账一致。不部署Site Access、Chrome、Runtime、O2或交易服务。
- 正式安装包27个列表入口复测均通过合约：26非空、CMS覆盖报告合法空。26篇对应抽样正文23 FULL、NucNet/GenomeWeb/STAT三篇订阅限制；另一个历史CMS NCD样本FULL。Centrus/Tempus/Natera三IR均FULL。既有EXIM另外实测20条/正文FULL（3855字符）；Fierce原Biotech与Healthcare两个入口分别8/10条、FULL4798/2329字符。
- 启用后Fierce第二轮304暴露旧Capture可选字段错误，已修复并加304/403两项回归；三个Quartz协议的Fronts不发条件请求，确保节点metadata到期可以复核。最终新增测试25项通过；同集合定向回归60项通过（旧组合固定数量失败另行基底复现），其他广泛回归结论如前。
- 既有IR端点定义和间隔逐项保持；CEG原31个绑定不变，仅追加NucNet成为32个。新源默认目标20秒，内部入口分开调度，未把HTTP请求速度当publish→Bus验收。

| Ticker | 已绑定正式源开关全部开启 | 词表版本 | 当前实际监测状态 |
|---|---:|---:|---|
| FLY | 39 | 1 | 初始化O2运行中，Bus尚未激活 |
| HIMS | 28 | 1 | running，实际采集已运行 |
| LEU | 34 | 1（en/ko/ru） | 尚无初始化记录，Bus未激活 |
| TEM | 31 | 1 | 当前新初始化UPSTREAM运行中；旧失败run未重启，Bus尚未激活 |
| NTRA | 31 | 1 | 初始化UPSTREAM运行中，Bus尚未激活 |

用户五份词表的L1/L2/Massive、相关性定义和X账号均精确保留；expected_revision按生产实时版本提交。再次dry-run五个ticker均semantic_equal=true、零开关变更。FLY/TEM/NTRA当前初始化候选命名空间同样应用词表并启用绑定，避免后续激活覆盖。**开关已开启与ticker已完成初始化不是同一件事**；未强改初始化状态或调用修复模型。TEM/NTRA输入的X账号为空，保持为空。

最终短窗为UTC22:50:04–22:51:26（北京时间12月8日06:50:04–06:51:26）：FDA9、Fierce4、STAT4、CEG NucNet1共18个逻辑入口，5个快照均为succeeded，每个入口看到3个不同采集时刻，304异常消失；这是重复轮询恢复证据，**不是90次独立请求、长期成功率或新稿时效统计**。整个开发还完成了前述240次列表观察。HIMS原Lilly/Ro两个客户入口仍HTTP403（此前已记录的限制），未引入Chrome或隐藏为成功。通用源既有认证/挑战限制不在本轮扩张修复范围。

真实新稿publish→官方入口首次可见→DoxAgent发现→Bus延迟及长期全文成功率仍未通过业务验收：观察中没有足够的自然新稿，部分ticker未激活，三类订阅稿缺少授权全文。CMS非空新覆盖文件样本同样仍待自然发生。所有限制均保留，不用健康灯、Age或空列表FULL历史样本替代。

最终脱敏回执：`diagnostics/nuclear-health-production-acceptance-20261208.json`。配置与词表原文/备份仅位于生产私有`/data/runtime/nuclear-health-expansion-20261208/`，不提交Git。
