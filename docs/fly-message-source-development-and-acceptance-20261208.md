# FLY 太空消息源开发与验收（2026-12-08）

## 范围及架构

新增三个外部源：NASASpaceflight / News、Ars Technica / Space、FLY Commercial Customers / Synspective, Northrop & Lockheed。NASA、SSC、FAA、Aviation Week、Spaceflight Now保留源ID并扩展入口；Firefly Investor News接入原企业IR聚合。重复列出的Breaking Defense与Air & Space Forces合并为各一个绑定，没有复制来源。

沿用当前20秒共享HTTP FEED调度、请求预算、发布域限流、统一去重、独立BODY队列和Message Bus。每个内部入口独立记录状态，不因Synspective失败阻塞Northrop或Lockheed。没有新建Chrome、身份、服务或调度层；新入口缓存头仅作诊断，没有增加Age失败阈值、随机参数或多层回退。

## 实测入口与正文

|源/入口|实际路径与内容范围|预发布生产网络实测|
|---|---|---|
|NASA News Releases|官网WordPress press-release API，按日期倒序，50条含正式content；替代原仅限2026的列表请求，保留ID与2026覆盖|50条；抽样FULL 2,021字符。HTML首条在API中，前端16个文章链接中11个与30条API对照样本相交，窗口与页面链接口径不同，未据此宣布覆盖率或实时性通过|
|NASA CLPS|网页实际content-lists前端GET接口，按页面postType/category 10574等字段请求30条，而非只读页面前6张卡片|30条；抽样FULL 6,917字符；列表没有发布时间时保留UNKNOWN_FIRST_SEEN，BODY再补真实日期|
|NASA Moon Base Media Resources|只采日期表格中的官方文章，排除视频、图片库、联系邮箱和其他素材|9条；抽样FULL 13,163字符，列表日期为DATE|
|SSC Newsroom|保留原Newsroom HTTP文章列表|10条；抽样FULL 932字符；ArticleCS显示日期按DATE，不当作精确时分秒|
|SSC Media Room|新增官方多年份页内公告表，提取文章、正式PDF及LinkClick文件|272条；抽样FULL 4,589字符；所有列表日期为DATE。保留fileticket查询参数以区分文档，正文复用现有PDF能力|
|FAA General Statements|同页129条声明按日期、标题拆分；独立external_id、版本指纹、正文下载身份|129条；抽样FULL 1,320字符。URL片段明确是内部定位标记，URL身份设generic，不将同页声明误合并；内容实质更新改变版本，身份保持|
|Aviation Week Firefly|增加FLY专属专题，仅FLY选择该入口；复用已有固定US HTTP出口与已验证列表POST|25条；抽样是订阅稿，正确UNAVAILABLE/subscription_required。修复原公用BODY因预览超过800字符而误标FULL的问题，不绕过付费墙|
|NASASpaceflight|原站全站新闻article卡片，固定US HTTP；WordPress API明确rest_disabled，未当可用接口。只读POST与GET文章集合对照一致|10条；正文限定完整entry-content，去除外部Cookie Read more误判后FULL 5,423字符|
|Ars Technica Space|指定Space栏目真实article/time卡片，固定US HTTP；无浏览器|36条；抽样FULL 2,284字符，列表有精确时间|
|Synspective|指定英文Press Release分类c=1-1-，保持在FLY客户集合内|普通HTTP、规范空参数URL、既有固定出口及官方feed均403 Challenge；本机普通HTTP也403。列表与正文尚未验收，不能视作覆盖成功；未引入常驻Chrome或绕验证|
|Northrop Grumman|首页新闻由公开Sitecore搜索客户端加载，不抓SSG hero当完整列表。读取官网JS中的公开search-only配置，复用实际英文news过滤、modified排序与HTTP POST，一小时缓存仅限客户端配置|50条。正文取同一文章__NEXT_DATA__中真实Headline、Body Content/Bottom与Published Date；短稿SHORT_FULL 681字符。移除不可见编辑器paste buffer的重复文字，不将last_modified_date当首次发布时刻|
|Lockheed Martin|官网新闻稿列表只读POST，固定US HTTP；保持一个客户集合|5条；抽样FULL 2,837字符；HTML与RSS候选可读，但没有额外并行RSS层|
|Spaceflight Now|在现有ASTS标签集合内补入Firefly Aerospace标签，正常相关性分发|Firefly入口10条；抽样FULL 8,114字符|
|Firefly Investor News|原IR聚合新增fly.press，现有NIR解析，固定US HTTP|25条；抽样FULL 7,300字符；20秒，不新建IR外部源|
|FLY接收ASTS IR|显式授权原asts.press/asts.custom，由原IR绑定选择；其他ticker仍受原所有权限制|主通道50条，抽样FULL 39,518字符；custom仅1条2024年旧稿，正文publisher_identity_mismatch未通过，保留失败，不拿主通道成功掩盖|

预发布合计16个内部验收项（含3个IR通道），15个取得列表，12篇FULL、1篇SHORT_FULL；Synspective列表失败、Aviation Week付费样本和ASTS custom旧样本不可用。单篇样本不代表长期全文成功率。

## 真实时效与缓存证据

对NASA官方API、CLPS原生接口、Northrop前端实际接口、NASASpaceflight GET/POST及Ars做7轮、20秒间隔对照。北京时间2026-12-08 04:05:20至04:07:22，共42次成功、0请求失败；NASASpaceflight GET与POST每轮文章集合一致，没有观察到任何基线之后出现的自然新稿。因此不能由无缓存响应、HTTP200、轮询目标或几秒请求耗时推断真实发布到发现延迟已达标。

NASA原页面max-age约300秒、原生API约60秒；NASASpaceflight GET和Lockheed GET出现较高Age，但与相应POST内容一致。选择实际前端接口/经验证的只读POST以减少不必要的页面缓存依赖；没有把Age高单独判成失败。NASA REST POST实测401 rest_cannot_create，明确不采用；CLPS使用其真实前端GET，不尝试写入CMS。

**自然新稿首次可见、publish→discovered→BODY→Bus的真实端到端时效仍未验收**。FLY词表尚未提供，也未强行启动FLY分发；日期精度为DATE的列表不能用于计算秒级真实延迟。

## 配置、测试与发布

FLY绑定全部当前启用的正式全局源、全部本轮行业源及指定既有行业源；已退役/测试隔离/已禁用源不复活。RKLB、ASTS仅新增NASASpaceflight、Ars两个绑定，不覆盖原组合、统一监测词或Ticker状态。FLY IR绑定为fly.press、asts.press、asts.custom；共享ASTS能力只对这两个端点显式授权，保留其他端点指纹和授权范围。

相关264项回归通过：实际列表fixture、范围/日期、FAA同页独立去重/下载复用及修订、短正文完整性、Cookie展开误判、付费预览拒绝、Northrop动态公开配置/过滤、跨ticker IR授权及配置幂等/生命周期保护。旧防务种子周期断言仅对本轮迁移的NASA/SSC调整为20秒，其他旧种子不变。

## 生产发布和订阅验收

已提交origin/main并发布运行代码`ae93db0a0f8d2839fb589770328f973130d91e5e`。北京时间2026-12-08 04:19四角色发布完成；04:21:35复核API/Collector/Message Bus/Content Enrichment全部运行、重启计数0、镜像与release owner吻合、覆盖文件哈希差异0。API和Collector healthcheck healthy；另两角色没有配置Docker healthcheck，不宣称已执行该检查。

04:19:21应用订阅配置：FLY共39个正式源绑定，无遗漏；26个依赖统一监测词的绑定等待，Ticker仍NOT_STARTED、词表为空，没有强行激活。FLY当前无进行中的初始化候选需要同步。IR绑定为fly.press、asts.press、asts.custom，原ASTS通道定义仅增加明确订阅授权，其他IR定义与全部原间隔逐项保持。

RKLB、ASTS分别为38、44个源绑定，两者新增加的NASASpaceflight/Ars两个绑定已启用；二者原状态均running，统一监测词保留，其他原绑定行为参数逐项一致。共享入口实际数量：NASA 3、SSC 2、FAA 2、Aviation Week ticker专题4（各ticker仅选择一个）、Spaceflight Now 2。

生产正式包只读复测16个项目：15个有列表、12 FULL/1 SHORT_FULL；余下三个限制与预发布一致。04:19:56初次普通调度观察包括新计划尚无记录及一个SOURCE_CONFIGURATION_CHANGED；04:21:32复核全部15个相关逻辑入口均succeeded、无当前错误。该约2分钟样本说明新计划已进入实际正常调度，不代表长期稳定或自然新稿时效已验收。FLY客户集合未因缺词而启动真实分发，Synspective限制由只读真实网络复测确认，不能称其生产监测成功。

发布采用四个目标角色当前受理镜像的窄覆盖；原Site Access、Chrome、初始化、O2/Runtime、交易服务不重建。发布前四角色没有未入镜像的代码热改。API/Bus/BODY的space_sources缺少此前仅发布到Collector的EDOCS search参数与固定SG出口修复，已确认是角色版本差而非未知热改；本轮同文件采用当前主干版本，保留现有Collector修复。服务器只获取Git对象，保留其他维护的工作树。

私有配置备份与回执保留于生产`/data/runtime/fly-source-expansion-20261208/`；脱敏证据见[生产验收回执](research/fly-source-production-acceptance-20261208.json)。后续提供FLY词表并按正常流程激活后，再跟踪自然新稿的首次可见、发现、正文与Bus时间；Synspective需要另行评估正常浏览器访问能力，Aviation Week订阅全文仍需要授权身份，均未在本轮创建Chrome或绕过限制。

证据：[预发布探测](research/fly-source-predeployment-probes-20261208.json)、[首次可见对照](research/fly-source-freshness-20261208.json)。
