# HIMS 消息源开发与生产验收（2026-12-08）

## 当前状态

已提交origin/main并发布生产，运行代码提交`35f105971ca15db8c7895147d3a4a265561a657e`（功能提交`ee3b9615c`）。隔离目录`D:/DoxHims20261208`，开发基线`0544ed369`；不修改原工作树其他会话的变更。初版不创建监测词、不启动HIMS初始化或强行激活Ticker。

新增三个外部源：FTC / Press Releases、HIMS Related Companies / Novo, Lilly & Ro、Hunterbrook / News；扩展原FDA、STAT、Fierce以及企业IR聚合四个源。源ID和历史保留，多入口在同一源内按独立FEED工作统一调度。非IR源20秒目标周期；HIMS IR两个端点均20秒。复用现有Collector、HTTP限流、去重、正规正文补全和消息总线；没有新增服务、常驻Chrome或Profile。

## 逐入口结论

|入口|当前实现|实测与质量|
|---|---|---|
|FDA Compounding Risk Alerts|官网HTML DataTables全表7行，按真实日期；没有另一个前端新闻API|7条；抽样正文FULL 3,733字符|
|FDA Press Announcements|官网HTML当期文章链接，保留列表显示日期|10条；抽样正文FULL 4,229字符|
|FDA Compounding Policies and Rules|官网表格每行正式指引/规则及配套新闻链接，不混入侧边栏；允许官方Federal Register文档链接|86条。FDA guidance简介约1,117字符不能当全文；新能力下载正式PDF，曾取得FULL 43,961字符；另一轮下载超时为PARTIAL，不能概括为稳定100%成功|
|STAT Telehealth|保留原STAT源，新增独立Telehealth栏目，现有只读HTTP路径|29条；抽样订阅稿UNAVAILABLE/subscription_required，不接受预览全文|
|Fierce Healthcare Telehealth|保留原Fierce源和Biotech入口；官网Quartz fronts/3986及其明确UUID节点JSON，正文取该节点公开body|10条；生产抽样FULL 6,704字符；按publisher gate字段拒绝受限文章。公开配置缓存按host隔离，不复用Biotech站的key；记录front及节点完整物理证据|
|FTC Press Releases|只读列表POST，实际新闻卡片和日历日期，提取原摘要辅助匹配，不读取megamenus|20条；抽样FULL 4,262字符。POST实测private/no-cache，仍不等于已证实新稿0延迟|
|Novo U.S.|AEM实际HTML内v-html标题与年度分组；解码Vue字符串和Unicode，不拿空标签当空列表|48条；抽样FULL 7,128字符；缺年度不猜当前年份|
|Lilly|原指定新闻室HTTP，独立失败单元|HTTP/RSS403；固定SG取得官方404页，不能把404模板当列表；新news入口亦拒绝。尚未验证可用低成本发现路径，未通过覆盖验收|
|Ro|严格限定Press releases区，排除In the news第三方媒体报道|原页/数据候选/RSS均返回Captcha页面403。普通前端可见Press releases不证明服务器采集可行；未通过覆盖验收，不配置常驻Chrome或伪造绕验证|
|Hunterbrook|首页仅featured/category文章卡片的标题、链接、公开日期时间，不抓取团队/推广链接，不以时间排序截断；重复URL保留较早的公开时间|170条，含新闻与调查。正文限定调查内容、脚注和该篇具体持仓披露；去除作者履历、订阅推广与通用页脚。抽样FULL约58,983字符，相比原通用提取约67,901字符去除无关内容，未摘要经济事实|
|HIMS IR|官网实际Q4 GetPressReleaseList，使用现有固定US HTTP出口|30条；抽样FULL 9,689字符；原直接入口曾429，经过选定路径已连续可读|
|Hims Newsroom|Webflow实际data-home-thumb卡片，按公开日历日期；与Q4在现有IR集合内独立端点|101条；抽样FULL约1,301字符。Share this article模态框是第一个h1，必须选标题匹配的文章h1与post-rich-text；不把该模态框当文章标题。保留DATE，不从模板制造午夜精确时间|

所有失败/付费/附件失败均保留状态和原因，不以空列表、摘要或其他公司稿补成成功。关联公司仍只有一个外部源，Lilly/Ro失败不阻塞Novo正常工作。

## 实际时效与缓存边界

- 先核查实际前端：FDA表格/Press公告均内嵌在HTML；Novo标题在v-html属性；Hims Newsroom与Hunterbrook是Webflow CMS渲染卡片；Fierce使用实际原生API；Q4使用实际JSON。没有因GET200就猜测覆盖。
- FDA新入口POST可偶尔取得private/no-cache，但多次真实适配器测试超时；page=0对照也并非可靠无缓存入口。未为追求缓存MISS保留慢POST为主路径；新增FDA GET不引入随机参数或未经确认的Age失败规则。FTC只读POST表现可用，采用该路径。
- FDA/Novo/Webflow/Fierce仍存在CDN或上游缓存。Age仅作为诊断；较高Age不证明内容旧，较低Age或POST200也不证明新稿及时。当前未得到同一批自然新稿在前端、入口和DoxAgent的首次可见对照，**真实发布→首次发现→Bus时效尚未验收**。
- 监测词尚未提供，依赖其分发的HIMS绑定保持等待。不能拿历史稿被读到的时间差，或当前请求执行秒数，冒充发布到Bus的业务时延。后续应用词表、正常初始化/激活后，应分别记录前端/接口首次出现、discovered_at、队列、BODY完成和Bus发布时间。

## 测试与发布边界

本轮14项专项：实际站点fixture、日期精度、Vue标题/年度、源集合/周期、HIMS正式组合、配置幂等与其他ticker保护、FDA无附件不标FULL、Hunterbrook完整段落/脚注/披露保留及噪声排除、Hims模态框h1排除、Fierce公开配置host隔离。

相关组合166项通过，1个旧医药组合固定绑定数量测试排除：该测试期望原18/18/17/19/20绑定，但主干已经退役部分全局源，实际15/15/14/16/17；已在未修改的0544ed369主干独立复现，未更改历史ticker组合。既有FDA/STAT单位数量断言按本轮新增入口更新，Fierce测试按新host隔离缓存更新。

部署复用canonical release owner，以四个目标角色当前受理镜像为底层，只覆盖本轮文件。保留之前的消息总线、FCC、出口、正文预算和HTTP资源修复；不发布Site Access、Chrome、初始化、CDECR或交易服务。配置仅作用于HIMS及三个共享医疗源的名称/简介更新，IR聚合追加两个端点，不覆盖其他ticker端点、间隔、正文出口或登录态。

## 生产发布及配置验收

北京时间2026-12-08 01:38完成四角色发布；01:40复核：API、Collector、Message Bus、Content Enrichment均运行，重启计数均0；API/Collector健康检查通过，另两个角色未配置Docker healthcheck，不冒充其存在。四角色实际镜像与release owner一致，全部覆盖文件的SHA-256吻合。服务器仅获取Git对象，保留其他维护的工作树与服务。

01:38应用生产配置：HIMS共28个正式源绑定，覆盖当前全部启用的正式全局通用源与指定行业源；不含已退役、测试隔离或已禁用源。读取复核missing/unexpected均为空。17个依赖统一监测词的绑定暂不启用；HIMS状态仍NOT_STARTED、监测词仍为空，未抢占初始化生命周期。正在进行的1个HIMS初始化候选配置同步完成，防止后续候选应用覆盖这些绑定。

企业IR绑定仅选择`hims.press`和`hims.newsroom`，两者20秒；其余ticker的原端点定义与端点间隔逐项比较保持一致。FDA/STAT/Fierce分别为7/3/2个内部入口；新增三个源均已注册，目标周期20秒。

01:39在生产Collector正式安装包执行只读列表和正文验收，未注入临时代码、未向Bus伪造投递：12个入口中10个返回非空列表；抽样9篇FULL，STAT付费稿UNAVAILABLE/subscription_required；Lilly/Ro两个入口明确403失败。FDA正式附件本轮取得FULL 43,961字符，但此前实测有超时，因此尚不能称长期稳定。抽样成功数不能当作长期正文成功率；没有可比较的自然新稿和已启用HIMS分发，**真实首次发现及端到端时效仍待监测词应用后的运行验收**。

脱敏生产证据：[hims-source-production-acceptance-20261208.json](research/hims-source-production-acceptance-20261208.json)。私有配置备份与回执保留于生产`/data/runtime/hims-source-expansion-20261208/`，不纳入Git。

后续需要提供HIMS词表，按正常初始化/激活流程启用等待绑定，再收集自然新稿的首次可见和Bus时间。Lilly/Ro尚未找到已验证的HTTP/RSS方案，需要另行评估正常浏览器访问能力；本轮未创建常驻Chrome或新身份。STAT订阅正文能力也不在本轮新建身份范围内。
