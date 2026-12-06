# ACHR 航空国防消息源开发与生产交付

日期：2026-12-06（北京时间）。业务代码提交：`f3d7d0ffc0c01ef321a55bc4f5c4841f4c326d5e`。

## 交付结果

已推送 origin/main 并发布生产 API、Message Collector、Message Bus、Content Enrichment 四个相关服务。四个运行镜像与正式发布台账一致，18 个部署文件逐个哈希核对无差异，API、Collector 健康检查正常，四个容器均运行且重启计数为 0。没有新增 Chrome、Site Access 服务或额外调度系统。

新增五个外部消息源，升级两个原有源，在原公司 IR 聚合内追加一个 ACHR 渠道。ACHR 已保存 **34 个订阅绑定：20 个现有正式全局源 + 14 个指定行业/公司源**；同步了正在初始化的候选配置。没有新增其他 ticker 的绑定，也没有恢复已退役或测试隔离的全局源。

ACHR 尚无统一监测词，消息监测生命周期仍为 `NOT_STARTED`。13 个无需相关性词表的绑定已配置启用开关，21 个分发/搜索/Massive 绑定等待词表。**这不是 34 个源已开始对 ACHR 正式采集发布的声明**；本次不自行生成词表、不越过正常初始化启用流程。X 已绑定，账号名单同样由后续监测词配置提供。

## 实现与原站范围

新行业 HTTP 源目标周期为 **20 秒**；Archer IR 子渠道为 **5 秒**，沿用既有 IR 聚合的端点周期机制。既有全局源维持各自现行周期。多入口在原有 FEED 单元上独立调度、独立检查点和失败记录，不把五家企业或两个栏目拆成多个外部源，不让一个入口等待另一个入口的正文。

| 外部源 / 内部入口 | 采用的发现方式 | 范围与注意事项 |
|---|---|---|
| FAA / Press Releases | 官方列表 HTML GET | 只解析新闻室发布卡片和发布日期，不采集导航、建议链接 |
| Aviation International News / FutureFlight | 官网前端 `/api/futureflight` POST | 使用前端相同 subject area `84`、offset 0、limit 20，只接收新闻文章，不混入视频 |
| Aviation Week / Ticker-specific | 两个专题的只读 HTTP POST | 保留 `aviationweek_rocketlab` ID 和历史；RKLB 只能访问 Rocket Lab，ACHR 只能访问 Advanced Air Mobility，实时与历史扫描都做入口隔离 |
| Breaking Defense / Space & Air Warfare | Space、Air 两个 HTML GET | 保留 `breakingdefense_space` ID；按卡片栏目标签过滤，排除页面其他推荐内容 |
| ACHR Subsidiaries & Partners / Newsrooms | 五个独立 HTTP 单元 | 以下五行归属同一个 By Ticker 源，只给 ACHR 绑定 |
| └ Insitu | WP REST `wp/v2/news` | 原站自定义 `news` 类型，不能用默认 posts 代替 |
| └ Wisk | 官方 Framer 新闻卡片 | 兼容普通卡片与顶部推荐稿，URL 去重，保留日精度 |
| └ SkyGrid | WP REST posts、category `8` | 只取 Press Releases，不混入全站文章 |
| └ Anduril | 官网公开前端 Algolia 查询 | 使用原站 NewsListSlice 的文章/非 Voyager 筛选；按需加载公开搜索配置，每小时复用，不硬编码密钥 |
| └ Stellantis | 官方 AEM 列表 HTML | 页面包含完整档案，本次解析 444 条；沿用条件请求和已见文章去重，不为旧稿反复补正文 |
| eVTOL Insights / News (ACHR) | WP REST posts、category `2` | 对齐 News 栏目 |
| The War Zone / Air (ACHR) | WP REST posts、category `236307` | 对齐 Air 栏目 |
| 公司 IR / 新闻稿聚合 → `achr.press` | Archer 官方 Q4 JSON | 只归属 ACHR；保留 PressReleaseId 和 RevisionNumber，原站日期时钟不一致时保留日精度 |

AIN、Aviation Week、eVTOL、Archer 使用已验证的固定 HTTP 代理出口，Breaking Defense 使用固定德国 HTTP 出口，其余直接 HTTP。没有随机参数、IP 轮换、浏览器挑战绕过或 RSS 降级路径。

指定额外行业绑定为：DoD / Contracts、DoD / News Releases、DefenseScoop / Drones & Counter-drone、Shephard / Uncrewed Vehicles、U.S. Army / Press Releases、DARPA News。Breaking Defense 已计入上表。公司 IR 使用已有聚合源。

同时补齐两项现有全局 By Ticker 源的 ACHR 页面定位，避免只创建绑定却在首次运行时报 locator missing：[Investing ACHR](https://www.investing.com/equities/archer-aviation-news)、[InvestorsHub ACHR / NYSE](https://investorshub.advfn.com/stock-market/NYSE/archer-aviation-ACHR/news)。本轮未改动这些全局源的浏览器访问实现，也未声称它们已完成 ACHR 运行验收。

## 正文与质量

复用现有 Technology/Defense/IR 正文链路和 Message Bus 接纳、去重、清洗、标准化流程。Anduril 的公开搜索内容仅用于列表版本指纹；正文来自对应文章 `ssgContent`，必须匹配文章类型、canonical 与 publisher ID，提取完整正文分块。不会把搜索摘要直接当全文。

Stellantis 按官方 AEM 正文 editor 合并，排除单独的 About Stellantis 模板。抽样媒体通知完整正文仅 407 字符，末尾为直播 URL；经 canonical、标题和正文区域验证后使用现有 `complete` 标记接受为 SHORT_FULL。没有补写标点、拼接公司介绍凑长度；省略号预览、展开未完成及未验证短稿仍不能通过。

| 入口首篇样本 | 正文结果 | 字符数 |
|---|---|---:|
| FAA | FULL | 1,644 |
| AIN FutureFlight | UNAVAILABLE / subscription_required | 0 |
| Insitu | FULL | 6,351 |
| Wisk | FULL | 5,410 |
| SkyGrid | FULL | 5,389 |
| Anduril | FULL | 3,421 |
| Stellantis | SHORT_FULL | 407 |
| eVTOL Insights | FULL | 2,163 |
| The War Zone Air | FULL | 6,053 |
| Aviation Week RKLB / ACHR | PARTIAL / subscription_required | 0 / 0 |
| Breaking Defense Space / Air | FULL / FULL | 4,301 / 3,452 |
| Archer IR | FULL | 5,517 |

共 **14 个入口样本，11 个 FULL/SHORT_FULL，3 个订阅受限样本**。其中 RKLB 为原源兼容性对照，ACHR 自身涉及 13 个入口。这只是针对样本的读取与质量结果，不是真实新文章总体正文成功率。AIN、Aviation Week 仍需要合法订阅全文能力，目录卡片已说明限制，不能将预览冒充全文；本次没有为它们新增 Chrome 身份。

## 覆盖与真实时效边界

AIN 原生 API 的 20 篇与同期官网页面 `newsData` 的 20 篇完全一致。Insitu、SkyGrid、eVTOL、TWZ 原生接口最新文章均能在对应 HTML 栏目找到。Anduril 静态 HTML 只含旧推荐稿，实际最新列表由前端公开 Algolia 查询加载，已改采这一真实入口。上述对照不是浏览器渲染全站覆盖率证明，也不能单独证明发布延迟。

Aviation Week 的 GET 可命中长缓存，实测只读 POST 能返回同一完整 25 篇列表并获得动态响应，因此采用 POST。AIN 改用实际前端 POST，但仍保留站方缓存策略诊断；Stellantis 响应也带 `max-age=600`，TWZ 带 `max-age=60`，Archer 带官方 10 秒及 stale 指令。**不能承诺上游缓存已被彻底消除**。本轮没有靠 Age 超限判断失败，也没有以 MISS/200/请求执行耗时替代发现时效验收。

Archer Q4 不带时区的时间与文章 JSON-LD 存在冲突，Wisk 的 JSON-LD 把民用日期序列化为零点；均不升级为精确发布时间。Breaking Defense 列表缺少可信时刻，先保存 UNKNOWN_FIRST_SEEN，取得正文后再用正文元数据补齐。

截至本轮发布后实测，**没有足够自然新稿建立“官方精确发布时间 → 首次发现 → Bus 接纳”的真实延迟样本，端到端时效尚未通过业务验收**。ACHR 词表和监测尚未启用，也未向 Bus 注入历史样本制造低延迟结果。后续应用用户词表、正常激活后，使用原有台账分别统计发现、正文排队/执行、Bus 发布延迟；日精度与未知时间不得混进精确延迟均值。

## 验证与生产留痕

- 相关组合回归：188 项通过；随后增加 Wisk 时间精度专项，最终航空专项 23 项通过；Ruff 和 diff 检查通过。
- 隔离暂存代码、正式生产代码各完整抓取 14 个列表并抽取首篇正文；发布后再次复查 14 个列表全部有效，无空列表或失败记录。
- RKLB 与 ACHR 的 Aviation Week 实际调度单元分别仅有自己的入口，历史扫描也有回归覆盖。
- 生产配置脚本重复执行前后 sources、ACHR bindings、词表、生命周期完全一致；其他 ticker 的 IR 端点逐字段保持一致。
- 生产私有备份和配置回执：`/data/runtime/achr-source-expansion-20261206/`；发布所有者回执：`/var/lib/doxagent/releases/dynamic-ownership-f3d7d0ffc0c0/deployed.json`。不将私有配置备份或环境凭据提交仓库。
- 脱敏记录位于 [research/achr-source-expansion-20261206](research/achr-source-expansion-20261206/)：生产 canary、重复列表检查、入口对照、订阅配置、幂等验证及服务健康/代码哈希结果。

后续只需用户提供监测词后按正常流程启用 ACHR，并继续验证自然新稿时效；AIN/Aviation Week 的订阅墙作为明确的全文能力缺口保留。
