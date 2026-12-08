# 消息源失败修复、生产发布与剩余阻塞（2026-12-08）

本轮以[12月8日最终性能方案](message-source-latency-execution-optimization-plan-20261208.md)及[实际发布验收](message-source-latency-development-release-acceptance-20261208.md)为基线。先恢复企业 IR，再处理全局源及行业源。**IR 已恢复；已完成确定缺陷和共享故障的修复、发布。尚不能宣称所有来源已经稳定恢复，真实站点拒绝及剩余入口限制见下表。** 时间表保留 UTC，北京时间加8小时。

## 1. P0：企业 IR

### 根因与历史复发机制

12个失败逻辑入口最后成功集中在12月7日20:38 UTC附近：COHR两页、RKLB两页、XENE、PRAX、RGNX、CGEM、USAR、GPCR、KOD、ABSI。它们随后均为 TLS 错误，准入等待接近零。代理日志进一步定位到同一个上游：`doxagent-http-ssrdog-sg1`连接固定的`164.37.210.136:641`超时。

这不是十二个公司同时改变网页，也不是把20秒压成1/2秒后共同403。11月30日为处理入口解析/网络问题创建的SG业务节点保留了当时的IP pin；供应商入口改变后，该克隆没有随域名解析更新。**12月6日固定SG修复访问确实有效，但它依赖的临时入口前提后来失效。** 12月8日性能发布报告已记录这条SG网络故障，本轮没有倒推成新并发架构导致它。

当前订阅的同一SG节点和业务克隆只有`name/server`不同，协议、端口、凭据等相同。服务器上订阅域名TCP可达，旧pin超时；本地订阅也使用相同域名和端口。有限独立Mihomo进程以原身份、订阅域名连续三次取得HTTPS204，出口仍为`188.253.121.25`。

### 实施与验收

只把该业务克隆的`server`改回现有订阅域名，保留原TLS身份和18086监听，校验配置并热加载。配置前像私有留存，支持失败回退；没有重启Clash、Chrome或应用来制造恢复，没有改变Source/Binding版本、Profile、1/2/5秒轮询及抓取范围。SG的Site Access注册状态也通过既有`:probe`重新验证为READY，未伪造能力证明。

截至10:07:16 UTC，**41个required IR逻辑入口全部成功**；12个受影响入口又在实际BODY容器中按原列表方法/解析器/正文读取器逐项验证，均FULL，包含合法RSS原生正文路径。10:07:41—10:13:53计数差：4,875轮、4,874有效刷新、1次失败，末端41/41成功；短暂失败已恢复，不能称整窗零失败。

修复后至10:43的有界Bus查询没有发现新的IR文章，因此本轮证明的是持续轮询和真实历史稿正文读取，**没有自然新稿首发端到端/秒级SLA样本，不编造均值或P95**。最终生产窗口另见第5节。

## 2. 全局源 P1

|来源|本轮确认的机制与历史解释|执行及验收边界|
|---|---|---|
|Finnhub Company News|最初随SG旧pin全局失败；网络恢复后暴露真实429。实际响应头`X-Ratelimit-Limit=60`、remaining/reset明确存在。31 ticker每20秒需约93次/分钟；原Source已有1秒间隔，性能profile把它和普通工程间隔一起置零，外部账号配额没有随并发扩容。|保留自适应floor4/ceiling64、Client16、Role512，仅保留该API至少1秒发送节奏。真实429分类并在同适配器各ticker间共享Retry-After/reset；未发送的等待不新增站点失败。20秒仍是配置目标，当前配额下无法让31个ticker全部达到20秒；需要更高账号容量才能同时满足，未购买或静默删订阅。|
|SEC EDGAR|长期客户端31个ticker卡在45秒截止，夹有真实PoolTimeout；相同容器新客户端取得mapping和submissions只需76/365ms。共享rate.json未处在未来冷却/预约积压；线程快照未显示默认IO池耗尽。证据定位到长期客户端/池这一故障域，**尚未唯一证明HTTPX内部最初如何损坏**。|只在自有客户端真实PoolTimeout时退休该代，等同代其他请求退出后关闭，下一轮新建；不在同轮额外重试、不改2.5/2 rps或4/2槽、不清共享预约与冷却。注入客户端不擅自替换。发布后31/31恢复；长时间池故障不再只能等整服务重启，长期复发率仍需后续自然运行证明。|
|Barron's|12月7日SG/DE/TR、1秒节奏曾持续正常；12月8日因SG不可达临时用DE/TR/JP并提高至400ms。SG修复后JP/TR仍拒绝。两健康出口短时全绿后在正式负载下也复发，证明“入口HTTP200/独立IP/总预算足够”均不能代替可持续验证。|保留失败试验，撤销两出口方案；有限静默10:26:59—10:32:01，按版本保护正常恢复enabled（v11→12→13）。使用四个现有独立出口、每出口1秒，Source16/联合准入/三个频道/原请求总量不变，无额外Chrome或同轮拒绝换出口。24 ticker的全部72频道随后正常；实际刷新节奏受网站节奏和路由负载影响，不能将配置20秒写成已达到的全部实际间隔，更不宣称40 ticker/20秒已验收。|
|Investing.com|SG出口UNAVAILABLE先阻止活动成员；重验后自然恢复并触发既有冷备接替。后续NL/DE/TR/SG四个独立身份均有真实429，15分钟冷却后曾恢复数十条列表又复发。多个ticker/URL参与，不是一个新ticker缺定位。|保留已实现的两活动槽/两冷备、原Profile、30秒配置及站点总预算。实际审计有`retired_stopped=true`的冷切换、恢复与再次429；**本轮未恢复可持续可用性**。不把短时17/21成功包装成完成，不重建身份或追加出口追短绿。后续需要供应商确认授权采集额度/限流维度或提供稳定接口；单靠15分钟冷却和四身份不是长期解法。|
|Google News RSS|SG旧pin先导致全局传输失败，恢复后部分query仍是真实429；和12月3日个别query限流同类，不能再全部解释成网络故障。|恢复SG网络，保留已有429分类、Retry-After和局部冷却；未扩大请求预算或自动轮换出口。按最终窗口保留偶发失败，不能宣称全天零错误。|
|InvestorsHub / Reuters / Yahoo|有少量ConnectTimeout/请求超时，且IHub末端6个HEAD的`identity_control_busy`实际是既有Profile控制操作占用；主备Profile AVAILABLE、无人工OPEN会话。Collector却把这一无网络延期标failed，小时计数也不识别此reason，放大了失败数。|IHub纯本地控制占用改为deferred、计延期而非站点失败，不推进成功时钟；真实429/403仍失败。另两个来源保留当前槽位和正常恢复，未重建Profile。该计数补丁在第5节主窗口之后单独发布验证，不回写旧统计。|
|FT及其余全局源|本轮有效HEAD未见全局失败；此前特殊URL/订阅全文等问题不能用旧报告当当前故障。|不重复修改。MarketWatch此前用户尚不能登录的限制也未被当成已解决；未借用其他订阅Cookie。|

Finnhub配额解释与[官方API文档](https://finnhub.io/docs/api)的429/账号限额口径一致；本轮60/min这个具体值来自当前实际响应头，不是假定所有套餐均为60。

## 3. 行业源 P2：逐源结论

|来源|失败机制、历史对照|本轮处理/剩余条件|
|---|---|---|
|TechNews Hardware|列表API及补页同走SG，旧pin使两者TLS失败；12月7日修路由/保留补页的代码本身未失效。|共享SG修复即恢复，未丢补页、未切成RSS-only。|
|Canary Media|SG传输失败，与已知源站长尾区分。|恢复基础路由，保留原读取方法及范围。|
|ANS Nuclear Newswire|同上，未发现本轮解析结构变化证据。|同上，按实际轮次观察而非一次200验收。|
|Shephard Uncrewed|SG旧pin传输失败。|恢复原路径，未减少两个入口。|
|Iridium Press Releases|SG旧pin传输失败。|恢复原路径。|
|Enterprise Apps / Workday|该域名的专用SG路径失败，其他公司入口独立正常。|共享SG恢复；不扩大为全源全公司失败。|
|IONQ Nautilus RSS|12月7日选定的SG路径坏在上游旧pin，不是`http_routes`字段修复失效。|不改回无效参数；恢复原SG列表和已有BODY路径。保留原订阅，不擅改Nautilus业务归属。|
|Cointelegraph Crypto|SG出口TLS失败，三个栏目共同受影响。|恢复SG，不丢栏目、不增加重试。|
|NIST News|SG pin影响News/CHIPS入口；12月7日已合并的共享物理work仍保留。CSRC此前曾真实503，不能宣称永久解决。|恢复网络，本轮未退回多ticker重复抓取或扩共享HTTP槽。最终状态/窗口反映CSRC是否自然可用。|
|FCC Space Filings|EDOCS的SG路径失效；旧`search`契约、20秒外层deadline和源局部容量修复并未被覆盖。|恢复SG，保留三类查询及正文/附件范围；不改回旧无效`title`查询或12秒截止。|
|The Elec Semiconductor|直连栏目POST、RSS和正式BODY均403。相同POST/栏目表单/解析器经SG取得20条；同稿BODY直连403、SG200。|固定SG列表；BODY复用原公开HTTP及质量流水线的既有proxy context，限定The Elec来源和域名，不加Chrome。实际BODY `body_v2.2` 返回200/FULL/819字符；全文门禁未放宽。|
|FLY Commercial / Northrop|搜索POST是真实200、50条。冷启动额外GET页面/JS碰巧能通过回执验证，热轮询只剩POST却以recipe GET匹配，因此`UNPROVEN_LISTING`。连续两轮原适配器实测：第一轮50条/2份证明，第二轮0条/0证明。此前短冷启动验收遗漏了这个路径。|TechnologyHttp记录真实method，热POST也可对齐真实回执；回归覆盖冷/热两轮。Northrop及Lockheed正常，Synspective仍单独失败；不把一个子入口成功算整个集合全部成功。|
|Unmanned Airspace Counter-UAS|HTTP/RSS有真实429及发送后超时。竞速对IR保存重试时刻，对行业源却丢失，冷却保护覆盖不完整。原始普通URL可一次200/2.467秒，带轮询query一次8秒超时；正式相同headers且去掉query的两栏目对照又是一超时一成功，**不足以唯一归因于query或死连接池**。|竞速统一保留/遵守各lane已给出的retry时刻，健康分支继续、双失败保持报错。没有盲目删除全部缓存策略、换IP规避429或扩大超时。站点传输长尾仍有复发，未完整恢复。|
|SpaceNews|末端三个ticker同受一个共享RSS工作失败影响，错误为上游TLS握手超时；10:48:47仍有正常回执。|按一次物理请求故障记录，不误报成三个独立爬虫坏掉；保留同出口原入口，当前是短时传输失败，未证明需要改解析或新增浏览器。|
|Quantum Zeitgeist|窗口中个别feed有真实429/超时，随后自然恢复。已核对实际上是5个物理work各扇出3ticker，不存在“15份重复网络轮询”的新证据。|保留已有分类和冷却；未据逻辑失败数误加一次共享重构，也未为了历史偶发故障回退整个新容量profile。|
|CTEE Semiconductor|主备现有身份间歇真实`explicit_access_denial`；10:37:49尚有成功，之后两身份进入BACKOFF，均无人工维护占用。与12月7日短恢复后复发相同。|保留原身份、页面和真实触发URL恢复逻辑；不把重启/一条canary成功算稳定恢复。本轮未消除站点拒绝；需要原正常访问持续通过后验收。|
|Calcalist Search|既有CSE请求当前403，此前有多次自然成功；实际代码已有同路由token/上下文有限刷新。|没有证据支持再清空所有缓存或重复新建会话；保留报错。需要新鲜正常CSE请求持续通过，当前未恢复稳定性。|
|Via Satellite|原US路径仍403，沿用12月7日“SG短绿后真实负载再拒绝、回退”的边界；本轮有限对照仍403。|保留三个原类别及原错误，未再次把同类短绿当修复；需要正常可用的官方发现/正文路径。|
|EU Council Space|当前GET/POST有限对照均为403 Browser check；运行历史也出现过通过filter检查但空/变更列表。RSS可用性不能证明Space完整列表和BODY已恢复。|保留上轮PollContext兼容修复与严格Space范围，不用全站RSS/无筛选页面冒充恢复。当前访问限制未解决。|
|Telecoms Satellite|US、恢复后的SG均403；原`.data`/主题数据合同未满足，HTML壳不能当空列表成功。|保留真实失败，不用全站RSS或标题猜测替代Satellite栏目。|
|HIMS Related / Lilly|原IR URL在直连拒绝；SG得到真实404页面，官网给出的`www.lilly.com/news`又403。这个入口在12月8日开发报告中已未通过，并非新性能发布把原可用源损坏。|不把404模板当解析成功；未静默删除Lilly，需可持续官方入口/正常访问能力。Novo独立正常。|
|HIMS Related / Ro|原Press页及本轮SG均为403/Captcha；此前开发已记录。|保留Press releases范围和失败，未拿“In the news”第三方报道补绿。|
|FLY Commercial / Synspective|原路径与本轮SG同为403，开发阶段已记录这个未通过入口。|只修Northrop真实缺陷，Synspective保留报错及覆盖义务，未静默解除绑定。|

S&P Metals & Mining继续冻结，未恢复订阅；SMMT暂停未解除。新ticker的原有绑定/监测词/初始化状态未重写。入口失败不扩散至无关ticker；集合仍有失败入口时不能算完整覆盖。

## 4. 架构、发布及业务取舍

1. **保持新架构。** Collector512/Client16、BODY64/HTTP32、滚动物化8、Bus独立文章/CPU/单Writer、Site活等待者准入和有限首次恢复等待均保留。未新增服务、队列、常驻Chrome或跨进程调度器，未恢复Soft Claim/capability_resume/旧cycles账本。
2. **外部约束单列。** Finnhub1秒和Barron's1秒是由当前账号/真实负载失败约束的局部发送规则，未把全局容量改回24、BODY改回8或把全部HTTP重新串行化。20秒配置、实际结算周期和未来40ticker承载能力分别报告。
3. **以持续运行纠正短绿。** Barron's两出口实验未通过，已经撤销；Investing冷切换执行成功与长期可用性未通过同时保留。没有靠改指标分母消除真实失败。
4. **按真实Owner窄发布。** 使用安装中的正式`storage_release.py`（SHA256 `8f1d608e…66889`），未用仓库旧副本替换Owner。先发布BODY单文件、核实实际正文，再发布Collector局部模块；API/Bus/Site/Chrome Supervisor及交易/模型服务未重新发布。BODY切换前实际活动lease为0。
5. **不以测试退回旧架构。** 本轮暴露的7条旧测试失败在未修改生产基线上可复现。修正测试对缓冲health的读取：先flush既有缓冲、使用head_rows，未向产品加回`units/cycles`表。修正后竞速/IR65项通过。本地控制状态/共享扇出/性能25项通过；另有SEC/性能60项、正文/列表/FLY/性能156项、Barron's/性能36项、Finnhub/性能14项通过；这些集合有交集，不相加冒充唯一用例数。
6. **已知限制如实保留。** 对无稳定合法访问路径的站点不重建Profile、不添无效实例、不削减覆盖或强写READY。付费登录和供应商额度不足均不是靠更多内部槽位解决的问题。

|批次|提交|生产结果|
|---|---|---|
|SG基础设施|`24162458d`|原监听器单字段热更新；IR先恢复|
|SEC/首次Barron's校正|`9ea801e5f`|Collector `b790b52b12e2`；SEC恢复|
|两出口实验|`aa95c73c7`|Collector `7f1452464a59`；正式负载复发，后续撤销|
|The Elec/Northrop/Barron's收敛|`26749b25c`|BODY `bddcd8acf5f9`；Collector `3c119b757d41`|
|账号配额/竞速冷却|`7e1aa63c6`|Collector `1b85e29eae2e`|
|本地控制延期计数|`3e725bed6`|Collector `cf27c24cf079`；主业务窗口之后单独发布|

核对18个关键性能文件：Collector4、BODY6、Bus5、Site3。最终仅Collector的worker/lean_store追加上述本地控制延期状态及计数两处局部调整，其余新性能实现保留。本轮没有回退；BODY的`live_repository.py`与主干Bus专属98提交不同，但与其原638提交/200a9db镜像基底一致，未把既有跨角色版本差异伪报成本轮回退。证据为`artifacts/audits/source-recovery-20261208/architecture-preservation.json`。

开发位于隔离工作树`C:/Users/WEIXUANXIE/Desktop/DoxAgent-source-recovery-20261208`，逐批提交origin/main；原主目录的W3等未提交改动未被覆盖，最终报告同步到原目录。重要变更均追加changelog。私有代理前像与发布manifest不进入报告或Git。

## 5. 最终窗口与剩余验收

最终业务窗口：**UTC 2026-12-08T10:39:55.878719+00:00—2026-12-08T10:50:20.981354+00:00，625.103秒（北京时间18:39:55—18:50:20）**。窗口位于配额/竞速补丁发布之后，Collector与BODY无重启。小时桶按30秒等既有节奏flush，端点非逐轮原子账本，差值用于实际量级和故障观察，不能生成不存在的精确间隔P95。

末端155个活动来源、1,360个required非TAIL逻辑单元，1,316 succeeded、44 failed；其中IHub6个为随后已单独修正的本地控制延期误计。其余真实失败仍保留，不能用这个总数当物理HTTP失败率。

|来源|结算轮次|实际发送见证|有效刷新|失败计数|延期计数|末端成功/逻辑入口|
|---|---:|---:|---:|---:|---:|---|
|corporate_ir_press_releases|8317|8729|8315|2|0|41/41|
|sec_edgar|1370|1370|1370|0|0|31/31|
|barrons_ticker_news|669|2007|669|0|0|24/24|
|finnhub_company_news|614|618|614|0|0|31/31|
|thelec_semiconductors_rss|31|31|31|0|0|5/5|
|technews_hardware|63|127|63|0|0|10/10|
|canary_media|31|31|31|0|0|2/2|
|ans_nuclear_newswire|32|64|32|0|0|1/1|
|shephard_uncrewed|31|62|31|0|0|2/2|
|iridium_press_releases|32|32|32|0|0|1/1|
|enterprise_apps_official_rss|147|147|147|0|0|5/5|
|ionq_nautilus_rss|32|32|32|0|0|1/1|
|cointelegraph_crypto|95|95|95|0|0|3/3|
|nist_news|94|94|94|0|0|12/12|
|fcc_space_filings|376|439|376|0|0|12/12|
|investorshub_ticker_news|438|438|431|7|0|15/21|
|reuters_site_search|210|209|209|1|0|20/20|
|yahoo_finance_news|1449|1451|1449|0|0|69/69|
|google_news_search_rss|884|895|870|14|0|29/29|
|quantum_zeitgeist|53|56|51|2|0|15/15|
|investing_ticker_news|439|43|38|401|0|0/21|
|ctee_semiconductor|11|14|6|4|1|2/2|
|calcalist_search|32|50|0|32|0|0/3|
|unmannedairspace_counteruas|64|154|46|18|0|2/2|
|via_satellite|94|94|5|89|0|0/6|
|eu_council_space|31|62|0|31|0|0/1|
|telecoms_satellite|31|31|0|31|0|0/1|
|hims_related_press_releases|95|95|32|63|0|1/3|
|fly_commercial_newsrooms|94|94|63|31|0|2/3|
|spacenews_rss|10|10|8|2|0|0/3|

IR两次失败对应GPCR/KOD的TimeoutError，均恢复，未见该窗新增IR403日志。IR41/41、SEC31/31、Barron's24/24、Finnhub31/31、The Elec5/5在末端正常；CTEE末端已恢复但窗口仍有4失败/1延期，不能宣称问题根除。Northrop正式热轮询正常，Synspective仍独立失败。额外原适配器冷/热复验：冷轮50条/3份真实回执，热轮0条新变化/1份真实POST回执；不再依靠启动GET续健康。

以窗口秒数×逻辑工作数/结算轮次作**粗略平均结算周期**：Barron's约22.4秒、Finnhub约31.6秒、SEC约14.1秒。它包含失败/等待及flush边界，既不是成功回执精确间隔，也不是P95。Barron's配置目标仍20秒；Finnhub31×3=93/min超过实际60/min；SEC31×6=186/min超过既定2.5 rps=150/min。**不声称这些来源所有名义周期已达标。** 保留站点/账号保护而不伪造准时，是本轮明确取舍；内部容量/排队架构未退回旧值。

四个Barron's出口末次实测均200，实际IP分别为SG188.253.121.25、DE205.198.126.113、TR185.40.106.84、JP205.198.126.114，不以节点别名数量代替出口独立性。此窗口证明当前24ticker短期持续可用，尚非未来40ticker或完整交易日验收。

证据：`artifacts/audits/source-recovery-20261208/`中的`final-window-metrics.json`、`architecture-preservation.json`、`production-code-and-config.json`、`northrop-cold-warm.jsonl`、`four-exit-ips.json`。完整HEAD快照仅保留在工作区审计目录；报告/Git不含API token、代理凭据和私有发布manifest。


### 窗口后本地控制分类补丁

最终Collector于UTC10:56:27启动，镜像`cf27c24cf079`，Docker healthy。9个累计修复模块实际文件hash与提交一致；BODY仍为`bddcd8acf5f9`，Bus/Site/Chrome Supervisor保持原镜像。本地控制分类补丁只改worker一行状态选择、lean_store一行延期计数，25项相关回归通过；**没有把上述625秒的窗口包装成这个最终镜像的观察窗**。

UTC10:57:55复核：IR41/41、SEC31/31、Finnhub31/31、Barron's24/24、IHub21/21、The Elec5/5。启动过渡中另见6个IBKR Timeout和2个Reuters ConnectTimeout，前者此前最后成功约10:56、后者约10:56；UTC10:58:42已分别31/31、20/20恢复。未改Gateway、交易连接或站点Profile来消除短时记录。最终分类补丁只有约两分钟自然观察，纯本地延期与真实429的区别另外以明确回归验证；完整工作日的罕见故障概率仍未验收。

### 尚未完成的业务条件

- Investing的可持续采集仍未通过；需要能覆盖当前列表/BODY负载的实际站点配额或稳定授权接口，不能把冷备功能本身当作容量。
- Via、EU Council、Telecoms、Lilly、Ro、Synspective仍没有在本轮有限测试中取得持续有效的完整路径，订阅和失败表达均保留。
- CTEE、Calcalist、Unmanned、Google/Quantum仍有间歇拒绝或长尾。已修已证实的局部缺陷，未把原因未唯一闭合的发送后超时统一归因于连接池，也不对自然恢复的低频错误无意义地重构。
- Finnhub现有60/min账号和SEC既定2.5 rps预算不支持当前全部名义周期；Barron's网站保护下实际周期也略高于配置目标。本轮优先恢复可用，明确保留这些时效未达项，没有通过改目标数、丢入口或重置统计掩盖。
