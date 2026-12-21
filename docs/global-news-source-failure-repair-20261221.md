# 全局消息源失败专项：根因、轻量修复与生产验收

日期：2026-12-21，北京时间。重点为 IBKR API、Google News Search、Investing；Bloomberg 未处理。保留 12 月 8 日之后的 Collector/单 Writer/紧凑分发/滚动 BODY 架构。本轮未调整轮询目标、共享执行容量、交易服务或代理订阅。

## 根因与历时性判断

|消息源|本次证据及与旧故障的区别|修复与边界|
|---|---|---|
|Investing|最初26个 ticker 中17个 `site_queue_timeout`，大多数请求还未发送。cold-2 原生 Chrome/CDP 服务正常，但已有新闻页与空白页的只读 `Runtime.evaluate` 均超时；不断重建 Python 控制器仍复用同一冻结实例。另一身份同时经历真实429，进一步缩小可用余量。旧修复处理429和控制器重连，没有处理“浏览器服务活着、渲染页冻结”。进一步实载发现，原生释放任务仍等待旧全局 Condition，而业务释放只通知新版的每 Profile Condition，导致等待者得不到通知。|仅对 Investing 已经发生的控制器重建失败，在现有后台恢复任务中以最多3秒的只读 CDP 表达式核实渲染器；确认冻结才按原实例ID优雅释放，保留 Profile。复用已有每 Profile Condition，不新增锁/状态表/恢复服务；人工维护、Challenge及未完成恢复场景不参与这种释放。正常每次轮询不增加探测或请求。10:47:02 UTC 已实际停止冻结实例，同一 Profile 随后恢复有效列表。|
|IBKR API|排查开始时37个 ticker 均正常；历史05时段捕获1,278条 SDK historicalNewsEnd 等待超时日志，主要集中05:14–05:58 UTC，另含05:04孤立事件，之后自行恢复。现有 SDK 准入/执行等待接近零，不能套用早期35–39秒本地排队结论。历史记录不足以唯一确定该段上游回调中断的触发原因。另外发现 paper-data 4002 无监听，但实际 live-data 4001 可用：已断开的 SDK socket 仍会启动 reader 并空等20秒，才进入原有备用路由。|socket 已断开时立即失败，直接交回既有路由选择；真实已连接会话仍保留原SDK等待与冷却。独立只读新闻客户端9921实测646ms转到live-data并取得9个provider；没有重启Gateway或触及交易连接。该修改消除重连放大，不能冒充历史上游中断已完全查明。BroadTape推送另行核验，不能用心跳证明有新稿。|
|Google News Search|33个查询集中于单个SG出口，当前为已收到响应的真实429；最差复核时仅16/33头正常。旧方案解决发送前连接池失活，本次不是同一故障。原有Retry-After已生效，未发现被调度器绕过。有限同查询对照中，直连与SG均返回有效RSS，直连244/252ms、SG944/531ms；两条查询不能证明长期容量或限流维度。|最终查询固定散列到已存在的SG/直连客户端（18/15），每次仍只请求一次，不在429后切出口。保留查询、语言、域名条件、20秒目标、原冷却与BODY流程；没有新增客户端owner/请求预算。仍可能真实429，不能承诺消除所有站方限制。|
|CMS Newsroom / Medicare Coverage|TEM、NTRA 两源自12月19日约20:56 UTC起直连403；原12月9日补time导入的修复与本次外部拒绝无关。同期US/SG有效，US三轮列表与代表正文均可用；Coverage API返回合法空集。|列表及BODY均固定使用现有US出口。原官方入口、解析、覆盖及轮询目标保留。Newsroom每轮10项，代表正文FULL、16,017字符；同一文章复测不是三篇独立成功样本，空Coverage不虚构正文成绩。|
|DTCC / Exchange Infrastructure|SECZ集合内ICE正常，DTCC直连自12月19日13:44 UTC持续429；US/SG取得有效Next页面。US两轮通过真实frontend→manifest→组件→Coveo链路取得40条，代表BODY FULL、4,448字符。|固定现有US出口，列表和BODY同步发布；ICE原路线保留。诊断脚本首次错误复用文章SourceSpec，已按真实发现依赖修正后重测，没有放宽产品域名白名单。|
|EMA CHMP|新启用五ticker对同一个无ticker参数的公开页面重复抓取，放大负载和429。|复用NIST/FERC现有物理FEED共享与旧成员退休逻辑：一份物理采集、五份逻辑订阅，保留checkpoint、历史及相关性。没有新事务机制、schema或消息过滤。发布后仍有真实429，因此只验收重复请求已消除，不宣称站点可持续20秒成功刷新已实现。|

## 未扩大修改的故障

- **FERC**：4绑定持续403，最后成功仍为12月9日13:39 UTC。对照[12月9日报告](message-source-recurrence-diagnosis-and-repair-20261209.md)，此前多出口、直连、HTTP实现对照均失败，且从未完成稳定恢复；不是本轮新复发。没有证据支持再堆重试、Chrome或轮换。本轮保留真实失败及绑定，尚无已验证的低成本修复路径。
- **FCC**：最初12个查询中8失败，503与旧搜索字段/解析契约错误不同。当前随后自然恢复，未实施猜测性修改；没有重复旧表单尝试、增加20秒请求预算或扩槽。只在当前失败时做有限对照的脚本未捕获可重现失败，不能据此断言站方故障根因已完全确定。
- ATT、NASASpaceFlight 已自然恢复；Decrypt等最近成功后的偶发超时保留现有处理。HIMS Benzinga的 `COLLECTION_BINDING_DISABLED` 属于控制面停用，逻辑状态应按disabled解释，不计采集失败。

## 开发、发布与资源取舍

- 针对性回归：Site恢复集合60项通过；Google/源修复/CMS相关集合91项通过（另8项不适用排除）；Securities13项通过；最终IBKR/路由/容量集合24项通过。集合重叠，不相加。若干旧Reuters/测试存储及旧采集表fixture在未修改基线上同样失败，没有回退现行架构来迁就它们。
- 初版Investing修复在真实负载中未完成释放，发现Condition通知不匹配后继续修正并重新发布；没有以服务健康或单次200接受初版。
- Site Access、BODY、Collector经既有Release Owner分别发布；保留各角色当前代码，仅应用已审阅的局部差异。现有共享并发、Chrome上限、Profile、环境和资源配置未改变；未发布Bus、API、Supervisor或交易角色。代码已进入origin/main，重要变更追加changelog。
- Collector旧基镜像已434层：普通构建挂载失败，COPY --link候选虽构建成功但运行烟测失败，均未受理为生产。最终仅扁平化当前已受理镜像，逐项核对完整image Config及所有非pyc源码，再加本轮局部修改。正式Owner保持原镜像CAS校验，Owner文件SHA不变。没有Docker重启、共享prune、数据卷修改；临时tar及自建临时容器已删除。**发布额外保留约1.2GiB扁平镜像层磁盘；没有新增常驻CPU/RAM服务或Chrome。**这是解除旧镜像层数发布阻塞的一次性成本，不能表述为零磁盘成本。未做匹配同负载的前后CPU/RAM基准，不将资源配置未变等同于瞬时用量完全相同。
- 其他对话本时段发布过代理流量优化并重启Collector，本轮保留其成果。最终验收从本轮最后Collector发布后重新取基线；不把前段跨版本窗口或总体CPU变化归因于本轮修复。

## 最终自然负载验收

正式窗口：**北京时间19:41:09—19:51:28，10分19秒**。计数取既有小时聚合差值，包含该源正常工作；物理轮次、实际请求和逻辑ticker头不是同一口径。未清空历史失败，没有回放或手工写成功状态。均值为采集轮次墙钟（含失败），不是文章首发端到端耗时或P95。

|消息源|物理轮次|失败|有效刷新|轮次均值|末态逻辑单元|
|---|---:|---:|---:|---:|---|
|ibkr_news|1178|0|1178|319ms|成功37/37|
|investing_ticker_news|560|0|560|1730ms|成功26/26|
|google_news_search_rss|988|34|954|439ms|成功29/33，失败4|
|cms_newsroom|30|0|30|1948ms|成功2/2|
|cms_medicare_coverage|32|0|32|2124ms|成功2/2|
|exchange_infrastructure_press|64|0|64|627ms|成功2/2|
|ema_chmp_highlights|29|1|28|967ms|成功5/5|

- Investing：窗口内Site Access记录520条ACCESS_RESULT，全部ok；准入等待均值11.04ms、P95 15ms、最大555ms，没有该窗口的site_queue_timeout/附着失败。末次Supervisor核验仍仅public-markets-nl与cold-2运行，另两身份关闭。两次角色读数之间的小时聚合与Site事件采用不同计数边界，不强行对应成一一请求。
- Google：988轮中34次失败，观测到的故障头为真实429，954次有效刷新（96.56%）；曾33/33成功，末态为29/33，四条冷却为COIN、USAR、ASTS、FLY。两个出口均有429，**不能证明仅由一个出口IP限流，也不能将固定分摊标为彻底修复或长期收益已验收**。目前保留原Retry-After；没有新增正常处理步骤。要进一步压低429，仍需确认站方可持续请求预算/额度，本轮没有满足“零429”的证据。
- EMA：当前plan引用证明只有1个必需物理work、5个逻辑成员；旧work保留但其成员已退休。本窗口仍1次429，之后恢复。
- IBKR BroadTape：窗口末CONNECTED且心跳新鲜；没有用它证明新的自然稿件首发性能。窗口未新增Investing BODY记录；上列自然FULL与login_required证据属于更早的本轮运行段，严格分开。
- 末次其他源核验：FERC4绑定仍403；HIMS Benzinga仍为控制面停用。FCC、ATT、NASASpaceFlight及本轮CMS、DTCC在末态均恢复。

三个角色均running、RestartCount=0；受审阅的10个角色文件哈希全部符合正式manifest，Release Owner SHA保持不变。实际镜像：

|角色|生产镜像|对应代码提交|
|---|---|---|
|Site Access|`49ec4e2aea3f9932045a0c6c635bb12935404b4973d43b43aa99753c139cf3b7`|`0b863fc726b1`|
|Content Enrichment|`7a91e24177548d7e11a95ca058f485fb715c17a6f4a1f9e08855eb5cebb968ae`|`ed4b120b78ab`|
|Collector|`b14a1cf1386fab9c164e351a60d1cba23436806d3a037edd43a0a05a375bca40`|`54b87a0e5bf6`|

精简原始读数、两次聚合差值、Site结果分布及逐文件校验见[验收证据](research/global-news-source-repair-20261221-acceptance.json)。扁平基镜像逐项验证了984个非pyc源码文件及完整image Config。缺少自然新稿或订阅权限证明的部分，不声称已验证首发端到端延时、正文覆盖率或长期稳定性。

## 用户需处理

Investing冷备用 **investing-cold-1** 的Natera入口仍有 `TARGET_LOST` Challenge记录，原页面已不存在。请在站点访问维护中使用这个**现有Profile**正常打开 [Natera新闻页](https://www.investing.com/equities/natera-inc-news)，完成Challenge并确认列表可读。不要重建Profile。当前活动身份可正常采集，这影响备用余量，并非本轮大面积排队的唯一原因。另，cold-2最近一次正文结果（10:48 UTC）为 `login_required`，之后尚无该身份的新BODY证明，需在现有Profile正常完成订阅登录并复验。public-markets-nl于11:02、11:10、11:20、11:33 UTC有四条自然FULL正文记录；不能将其外推为cold-2已获付费权限。
