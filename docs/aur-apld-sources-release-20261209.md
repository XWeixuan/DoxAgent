# AUR / APLD 消息源开发与发布验收（2026-12-09）

## 实现范围

新增13个外部行业源、20个内部HTTP/API入口；现有企业IR集合新增 `aur.press`、`aur.newsroom`、`apld.press` 三个20秒子入口。没有新增常驻Chrome、独立调度服务或消息处理链路。继续使用现有FEED/BODY隔离、统一去重、正文质量门禁、相关性判断及Message Bus。

|外部源|实际发现入口与范围|订阅|
|---|---|---|
|Federal Register / Transportation Public Inspection|官方Public Inspection API，精确agency ID 181/345/492，排除DOT其他子机构；官方raw_text完整正文|AUR|
|FreightWaves / News|WordPress posts，category 11320；正文HTTP文章页，原生单篇API实测超时后未作为主方案|AUR|
|TechCrunch / Transportation|WordPress posts，category 2401；按需单篇原生公开正文|AUR|
|Trucking Dive / News|官方首页HTTP，stdlib transport；合并hero/feed重复卡片|AUR|
|Transport Topics / Autonomous|HTTP，现有固定US出口；只取带Autonomous标签的卡片，排除Podcast等其他推荐|AUR|
|Land Line Media / News|指定News页面HTTP，未使用被拒绝的WP API|AUR|
|Teamsters / Driverless Cars & Trucks|ab-316活动页HTTP，必须具备该campaign标签|AUR|
|AUR Partner News|Volvo前端AEM model API、AUMOVIO全量卡片、PACCAR官方Q4 API，三个独立FEED|仅AUR|
|State DMV / Texas & California|TX News and Information固定US HTTP；CA指定News Releases HTTP|仅AUR|
|FERC / News Releases & Headlines|固定US HTTP，By Ticker逻辑订阅，公共FEED仅物理采集一次；文档型Headline补读官方PDF|APLD、NBIS、BE、CEG|
|Bisnow / Data Center|指定栏目HTTP；订阅文章保留subscription_required|APLD、NBIS、BE、CEG|
|APLD Customer News|CoreWeave/MDU/Oracle官方Q4 API、Babcock指定IR列表、Macquarie Asset Management实际前端search API，5个独立FEED|仅APLD|
|APLD Local Project News|WBRC栏目原生Arc API；North Dakota Monitor按用户指示放弃，未发布该入口|仅APLD|

AUMOVIO不按页面顺序截止：扫描全部卡片，剔除显式Romanian重复译文，再按真实`data-posted`排序。Aurora Corporate Newsroom使用正常页面公开Algolia search配置与其实际newsPage索引，不采用只含4条旧Featured消息的SSR壳页；公司IR链接使用原始IR URL统一去重，排除外部媒体转载与活动时间冒充发布时间。未使用CMS preview凭据。

## 时间与缓存

- 初始统一20秒轮询；复用现有源级调度及独立FEED。内部慢入口不会同步等待其余入口。
- Federal Register以`filed_at`作为Public Inspection首次公开时间；次日`publication_date`单独保留，PDF更新日不冒充首次发布。
- 仅有日期的页面保留DATE；无日期保留UNKNOWN_FIRST_SEEN；WBRC列表用URL中实际文章日，正文再补确切时间，列表display_date不冒充首发。
- Q4 API本地时钟没有时区，且部分站的JSON-LD与列表存在时钟冲突，保留DATE，不据此计算精确发现延时。
- 没有新增列表本地内容缓存，没有随机参数刷新，没有新增Age失败门槛。Macquarie使用页面相同collection/currentUrl/country/language范围，WBRC使用页面相同section/query。标准ETag/Last-Modified条件请求沿用既有框架。
- HTTP200、耗时短、Age低均不作为消息时效验收。

## 抓取及正文实测

生产网络下隔离canary初测24个内部入口（不写Bus、不调研判模型）；按用户指示移除ND Monitor后最终发布23个入口，23个入口均成功解析；22个入口的代表文章取得FULL/SHORT_FULL，包括Federal Register完整约4.1万字节文本、FERC两页官方PDF及三个公司IR入口。该数据是入口抽样结果，不能推断长期正文成功率。

已修复实测问题：FreightWaves单篇WP API反复超时，正文改用真实HTTP文章页，获得4267字符完整正文；FERC第一条不是短新闻而是PDF落地页，按页面主内容明确的Download Document链接读取；Aurora公司正文精确限定文章主栏，移除其他推荐文章日期。

仍存在的明确限制：

1. North Dakota Monitor：栏目、官方RSS、原生WP API均被Cloudflare阻塞；正常HTTP路线对照未发现可用入口。用户明确不允许Chrome并要求不行即放弃：已从实现、卡片和调度中移除该入口，WBRC保留。本轮未新建Chrome身份。
2. Bisnow：列表可公开读取；测试文章在真实BODY链路被判subscription_required，不能作为FULL，也没有自动绕过付费限制。

原始结构化抽样：[canary evidence](evidence/aur-apld-source-canary-20261209.json)。没有将媒体全文或浏览器凭据保存到仓库。

## 实际新鲜度证据及边界

对FreightWaves、TechCrunch的正常栏目HTML和原生API进行了两段约6分钟、20秒间隔的同组对照；只纳入每段前18轮，共144次入口观测，其中4次HTTP/网络失败。HTML/API正常返回时，API保留30条，FW HTML保留20条、TC HTML30条。未发现基线之后的新文章，因此没有可计算的“各入口首次可见”竞速样本，不能宣称已证明端到端低延时。

详细时段及失败计数：[freshness evidence](evidence/aur-apld-freshness-20261209.json)。初次抓到的旧文章年龄不计作发现延时。其他低频发布站点也未取得足够新稿竞速样本；长期真实发布→发现→Bus延时仍待自然新文章验收。

## 配置与生命周期

`scripts/ops/configure_mobility_datacenter_sources.py`：注册缺失源、只追加三个新IR endpoint；AUR绑定全部正式全局源但排除Reuters，加本轮全部AUR源和White House；APLD绑定全部正式全局源、本轮APLD源及用户指定的九个既有行业源；NBIS/BE/CEG只新增FERC和Bisnow。专用源在全部卡片简介中标明对应ticker。

`scripts/ops/apply_aur_apld_terms.py`：校验用户原文件SHA256，保留L1/L2、Massive与X账户，应用当前revision并打开全部已绑定正式源及其监测开关。AUR Massive13组、X aurora_inno；APLD Massive11组、X空。重复执行不增加词表修订或重写现有绑定。测试源及退役源不被开启。

生产发布前AUR/APLD正式ticker状态和绑定均为空。脚本不会创建running状态或绕过初始化；同时更新进行中的CandidateConfiguration，正常初始化激活后接管这些正式配置。已启用的source/binding开关与ticker真正可采集状态分别核对。

## 测试与发布记录

已通过25项初版定向测试与91项相关回归（公司IR、旧医药/航天入口及Collection Plane）；后续新增FERC四ticker物理共享、用户放弃入口及初始化Reuters排除回归，完整定向27项通过。真实生产网络canary与订阅配置幂等/监测词语义一致性均已验证。

发布使用现有安装的Release Owner和各角色当前已接纳镜像作窄覆盖，不替换Owner、不覆盖整个软件包、不发布Site Access/Chrome/交易/初始化服务。各角色部署前核验运行镜像与台账一致、没有未归属源码热修改。生产发布与配置回执完成后追加本节。

全局参数化入口已对照官方发布者页面核对：[AUR Investing](https://www.investing.com/equities/reinvent-technology-partners-y-news)、[AUR InvestorsHub](https://investorshub.advfn.com/stock-market/NASDAQ/aurora-innovations-AUR/news)、[APLD Investing](https://www.investing.com/equities/applied-blockchain-news)。Federal Register使用[官方API说明](https://www.federalregister.gov/developers/documentation/api/v1)。


## 生产最终结果（北京时间2026-12-09 01:02）

- 运行镜像源码版本 `de13940cecbf9f3a10352d92bf17d633a7c96b20`；配置工具追加修订 `5015d73b6c1613cc58e49ed769d34172733be9ec`。两者源代码模块一致，后者只修正初始化候选订阅配置。
- API、Collector、Message Bus、Content Enrichment全部发布，逐角色校验19/20/19/21个文件，哈希全部一致，运行镜像与Owner台账一致，restart_count全部0；API/Collector healthy。Owner SHA仍为 `8f1d608eb9e95b5e08af3e816161cde2bdc4f6fd1422043c34a0a02073366889`。
- AUR：30个正式绑定，APLD：35个正式绑定，全部已启用，无遗漏的请求行业源或正式全局源；AUR明确排除Reuters。两份用户词表当前revision均1，语义完全一致；再次执行修订仍为1、switch_changes为空。
- 初始化候选同样为AUR 30/APLD 35个绑定。验收发现AUR候选曾遗留默认Reuters，已通过现有审计化delete_binding机制tombstone；复查extra为空、Reuters不可见，防止激活后带回。
- NBIS、BE、CEG各新增FERC、Bisnow两项绑定，其原词表、IR渠道及running状态未变。已有两轮正常生产观察：17:00:40Z和17:02:17Z的六个逻辑绑定最新状态均succeeded，无错误码。三个ticker的同源采集时间完全相同，与物理共享设计一致。这里只是短时当前状态证据，不等同于长期零失败。
- AUR/APLD正式监测状态仍未建立（NOT_STARTED），因此它们的源与绑定开关已启用、词表及初始化候选已就绪，但不会绕过初始化提前产生正式消息。其初始化完成后的完整发布→首次发现→Message Bus业务延时仍待自然新稿验收。
- North Dakota Monitor没有发布到轮询计划；Bisnow订阅正文限制未被隐藏或错误标FULL。没有引入新的Chrome身份或常驻进程。

生产回执：[production evidence](evidence/aur-apld-production-20261209.json)。完整私有配置备份与回执保存在远端 `/data/runtime/aur-apld-expansion-20261209/`，发布清单位于 `/var/lib/doxagent/releases/dynamic-ownership-de13940cecbf/`。本地主工作树原有未提交改动未动，开发在隔离worktree完成。
