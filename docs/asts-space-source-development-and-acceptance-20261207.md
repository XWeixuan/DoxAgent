# ASTS 太空行业消息源：开发候选、真实抓取验收与发布待办

日期：2026-12-07（北京时间）。工作目录：`D:/DoxAsts20261207`，分支：`codex/asts-sources-20261207`。开发基线：`origin/main f3ab31f1f`。

## 2026-12-07 定时发布与启用结果（最新）

本次定时任务于北京时间09:47触发，生产应用提交 **41a36d7fa11ef4d5626c5c94a45c38e072eec0b2** 已合入并推送origin main，远端Git同步。保留维护后最新Bus逻辑，基于各自当前受理镜像，仅更新API、Collector、Message Bus、Content Enrichment四角色。四角色全部运行、受理镜像一致、变更文件hash全部一致、restart=0；API/Collector健康检查通过。没有发布或重启初始化、CDECR执行器、Site Access、Chrome或交易服务。

用户两份原始词表已按SHA256验证并通过正式版本owner应用：ASTS、ACHR均为 **revision 1**，与上传内容语义完全一致；专用Massive分别12组、16组，X账号按文件保留，未复制普通L2替代Massive。

- **ASTS：42/42个有效正式绑定已启用，初始化candidate同步42个绑定、同版词表，无禁用项。** 但Ticker仍在初始化，尚未进入实时采集；没有绕过初始化伪造RUNNING。
- **ACHR：34/34个有效正式绑定已启用，Ticker RUNNING。** 正常Collector已有33个轮询源、44个单元（X为独立长连接），快照42个succeeded、1个partial、1个failed。FT因原始feed混入一个非文章URL保留PARTIAL并继续24条正常文章；Barron's旧403保留FAILED。没有为掩盖错误关闭绑定。
- RKLB仅新增FCC/SDA/Via。原有订阅参数、开关及轮询行为未改；IR因全局源版本递增更新了source_version、binding.version和审计时间/原因，属于正常版本跟随，不是增加ASTS IR或改RKLB端点。

实际正式包重新探测32项入口，23项返回消息、1项官方有效空结果、8项没有可用列表；18个抽样正文FULL，ICFS FULL仅指公开许可状态记录。在独立Content Enrichment进程以全新HTTP客户端再测ICFS，HTTP200、FULL，无需共享Collector会话或Chrome。

**新变化：Via Satellite 三个原生API端点在发布后均返回403 Checking connection；随后复测专题HTML、简化原生API、专题RSS也均403。** 不再引用开发时的成功宣称其当前可用，不新增绕验证或Chrome机制。其他原有EDOCS/Telecoms、EU主HTTP及正文、Aviation Week付费全文、SCE/custom转发正文限制仍存在。真实自然新稿publish→发现→Bus延迟仍未通过验收，不以探测速度替代。

### 最后进行的 ASTS 初始化检查

原run：`init-asts-aba5ef34fb994798966f2951cff8870a`，LIGHTWEIGHT，**RUNNING / CDECR_RUNNING / FIELD_DECIDE**。CDECR dispatch为RUNNING，generation=1，无dispatch错误，owner持续续租；专用计算子进程仍在工作（观测CPU约77.6%）。注册的2386个FIELD任务是批处理台账，不能据此声称2386个模型同时并发。期间已有76次成功field_coreference_recall记录，阶段较慢，尚未产生最终快照。

D1/d1.c5留有此前维护取消的INTERRUPTED状态；其原Worker Job确认为cancelled（2026-12-07北京时间07:59），并非本次发布新取消。原receipt、冻结request、execution identity和全部CDECR checkpoint均保留。现有编排在CDECR dispatch完成并释放租约后，才会重新取得run并按原子步骤恢复D1。

**本轮没有调用手动resume或强制重启：官方resume仅接受FAILED run，当前run仍为RUNNING且CDECR持有有效租约，强行重置会抢占正在计算的工作。** 因此没有新建run、重新跑100条历史输入或重复提交在途付费任务。初始化尚未完成；ASTS的42个源已配置就绪，但尚不能报告其正式实时采集已经开始，也不能承诺后续初始化必然成功。本次检查后按用户要求结束，不等待整个初始化结束。

合并后本轮源、词表、Aviation及维护后的handoff/预算链路组合85项通过；另6个旧IR状态形状测试在未含本轮代码的最新main同样失败，已单独复现，未改动其生产行为。此前开发阶段相关组合152项通过。

证据：[生产发布、词表启用、实际轮询与初始化检查收据](research/asts-achr-production-activation-20261207.json)。原始输入、before快照和操作收据保留于生产私有`/data/runtime/asts-source-expansion-20261207/`，没有将用户词表入Git。

## 首轮开发候选记录（历史状态）

已实现12个新外部消息源，改造现有 Aviation Week / Ticker-specific，向现有企业 IR 聚合增加 ASTS 两个内部端点。复用已有 HTTP FEED 调度、统一去重、正文补全、质量判定、标准化与发布流程；没有新增服务、常驻 Chrome、身份或独立调度层。

**首轮开发结束时尚未发布生产、尚未向生产写入本轮订阅配置（历史记录；最新结果见上节）。** 发布前发现其他会话正修改生产 Message Bus；用户明确确认“有其他维护，完成后通知你”，因此暂停生产发布与配置写入。开发与只读探测在隔离工作树及生产 Collector 内的临时包路径执行，不替换实际运行包、不提交消息、不调用相关性模型。

**未通过新消息真实时效验收。** 已证明指定入口内容解析及抽样全文获取能力，但没有同一批自然新稿的 Web/API 首次可见时间对照，ASTS 监测词亦未提供。不能把请求执行快、HTTP 200、低 Age 或历史文章被读取，解释为 publish→发现→Bus 延迟已达标。

详细、脱敏逐项探测记录见 [32项入口探测数据](research/asts-space-source-http-probes-20261207.json)。

## 实现与入口结论

新增目标周期均为20秒，沿用现有约束：同站共享 HTTP 调度组，最多2个并发、0.5秒请求间隔；每栏目/每FCC查询为独立 FEED 单元。一个栏目或查询失败不阻断同集合其他单元；By Distribution 多 ticker 复用全局发现。正文由现有独立补全链路执行。

|外部消息源|实际采集方式和范围|实测发现与正文|限制|
|---|---|---|---|
|FCC / EDOCS, ECFS & ICFS|By Ticker；每 ticker 三套各最多2查询；官网 ECFS API、ICFS 官网访客高级检索、EDOCS检索页|ECFS：ASTS案号100条、主体2条；RKLB案号12条、主体3条。ASTS申报附件FULL约95,480字符；RKLB附件FULL 6,176/3,825字符。ICFS：ASTS呼号34条、FRN137条、RKLB申请号1条，公开状态正文FULL约1,100字符|EDOCS正常HTTP和临时普通Chrome仍被拒绝，保留失败。ECFS部分express comment接口无附件/文本，标PARTIAL。ICFS FULL仅指完整公开状态记录，不表示技术申请全部附件|
|SDA / News Releases|By Ticker；WP REST分类114，而非过期的News分类7|30条，FULL 2,388字符|新发布延迟待自然样本|
|Light Reading / Satellite|React Router原生 `.data`，只读Satellite TopicSecondary.contents内Article|35条；FULL 3,562字符|页面/article只是摘要，已修正文范围；原生入口有较长缓存声明，不能仅凭响应头判断更新延迟|
|Via Satellite|一个外部源，Connectivity/Launch/Government-Military三单元；官网 `?rest_route=/wp/v2/posts`，分类4150/3392/1367|各30条，FULL 16,169/2,480/1,119字符|普通/wp-json路径403；原生替代路由可用，但长缓存声明是否发布时清除仍待自然验证|
|AT&T / News (ASTS)|实际新闻HTML卡片，固定现有美国出口|20条，FULL 4,868字符，正文可补精确时间|旧搜索API与当前前端条目不同，未采用；列表无精确时间保留UNKNOWN_FIRST_SEEN|
|Blue Origin / News (ASTS)|实际新闻HTML卡片|12条，FULL 2,238字符|RSC对照无已证实新鲜度收益，未额外引入；列表不猜精确发布时间|
|ASTS Commercial Partners / Newsrooms|五家一个外部源、五个独立单元：SCE HTML；Vodafone原生async JSON；Rakuten日文出口读取英文官方年度新闻页；Firefly WP；Verizon官网公开前端API|SCE8、Vodafone16、Rakuten157、Firefly30、Verizon30条。后四家FULL 2,591/7,161/6,825/1,411字符|SCE部分文章仅转发简介，必须沿官网明确“Read partner release”链接读取；当前Business Wire目标未取到全文，UNAVAILABLE，绝不把短简介当SHORT_FULL|
|EU Council / Space (ASTS)|By Ticker；HTTP专题失败时，官方RSS严格按实际category=Space筛选|RSS当前3条Space项目；更新字段不当发布时间|HTTP GET403；POST返回200但忽略Space筛选，已排除。HTTP失败状态保留；正文403。RSS仅20条全站窗口，不能证明历史Space完整性|
|Fierce Network / Direct-to-Device (ASTS)|官网JSONAPI，D2D taxonomy UUID明确筛选；读取官网前端公开Quartz请求配置|30条，FULL 7,410字符|公开配置仅缓存1小时，实际列表每周期请求；无需Chrome/用户账号|
|Advanced Television / AST SpaceMobile (ASTS)|官方WP REST、明确ASTS tag 5899|30条，FULL 1,106字符|不用长期缓存的专题HTML作为主路径；自然发现延迟待验证|
|Telecoms.com / Satellite (ASTS)|指定Satellite栏目HTTP；遇阻塞明确失败|HTTP/.data/正常临时Chrome均未通过访问验收|全站RSS无可靠栏目标签，不能以全站新闻或标题猜测替代Satellite。未保留浏览器/未引入绕验证能力|
|Spaceflight Now / AST SpaceMobile (ASTS)|指定tag实际archive-item卡片，保留页面精确time|9条，FULL 4,098字符|WP API被拒绝，选可用HTML；自然时效待验证|
|Aviation Week / Ticker-specific（原ID）|原有已验证只读HTTP POST新增ASTS专题；RKLB/ACHR/ASTS入口隔离|ASTS25条|抽样正文付费墙，PARTIAL/subscription_required；不凭预览标FULL|
|企业IR聚合：asts.press|ASTS官网嵌入的Issuer Direct/QuoteMedia getHeadlines + getStory；请求使用真实公开widget Origin/Referer；20秒|50条标题；公司Q3公告FULL 39,518字符，包含财务表格|ticker话题仍含部分第三方推广，正文额外校验官网公司稿标记；不能仅凭ASTS标签通过FULL|
|企业IR聚合：asts.custom|官网custom_pr_feed，精确topic=ASTS；20秒|1条2024历史自定义公告|Business Wire全文目前UNAVAILABLE；不虚构第二条数据或伪造当前发布时间|

EU 是本轮唯一 RSS 兜底。没有使用RSS/sitemap替代其他已验证原生HTTP路径，没有用全站RSS充当指定栏目。

### FCC 查询、许可变更与附件细节

|Ticker|EDOCS（2）|ECFS（2）|ICFS（2）|
|---|---|---|---|
|ASTS|AST SpaceMobile；AST & Science|docket:25-201；filer:AST & Science|callsign:S3065；frn:0027863257|
|RKLB|Rocket Lab；Iridium|docket:26-257；filer:Rocket Lab|company:Rocket Lab；file:SAT-T/C-20260720-00302|

这些是首次配置的明确主体/案件，不代表穷尽所有后续申请。参数schema和运行时同时限制各入口最多2个查询，后续可直接修改绑定参数，不增加扫描框架。`company:Rocket Lab`当前为空属于成功的官方空结果；已知交易申请号可返回许可记录。

ICFS 使用官网访客会话及其公开CSRF令牌，遵循官网高级搜索的完整默认表单、flat只读请求和结果表分页。仅缓存会话/查询模板，实际状态表每次请求；已实测每页100条和分页。首次扫描只建立状态基线，之后按公开状态字段内容hash捕获实质变化；技术性sys_updated_on变化不会重复补全，重复申请号保留原生新状态。保留原ARTICLE_ONCE语义，原消息/修订更新不另造发布语义。正文进一步读取官方申请/呼号公开摘要，并标记`ICFS_PUBLIC_STATUS_RECORD`。

ECFS 先取申报详情校验申报ID，再使用详情中当前files.fcc.gov下载地址，旧列表viewer链接不作为PDF；提取所有实际附件，附件失败则PARTIAL。去除同名A1与其_Rcd排版副本的明确重复，不按相似标题粗暴删除文件。公开正文中不输出会话数据、IP/地址等无关提交者信息。

### 已排除的错误路线

- AT&T 旧搜索API漏掉当前前端新闻，未采用。曾对AEM资源发出不含写入内容的POST，响应提示Content modified但ChangeLog为空；没有提交属性/文件内容。该路线已删除，不再调用。
- EU POST 200却忽略专题；拒绝把返回的全站新闻作为Space。
- 普通Chrome触发验证不等于确定“自动化特征是唯一根因”；此次未新增真实身份，不尝试伪造指纹或轮换出口/账号。
- 浏览器缓存、CDN Age和请求执行时间只作诊断；当前不能宣称所有入口绕过缓存或达到低延迟。

## 配置范围与生命周期

`configure_asts_sources.py`已有事务、私有备份、幂等核对与收据能力。

- ASTS：预配置全部当前启用、正式生产GLOBAL源（不复活退役/测试源），本轮12源，以及用户指定现有航天行业源；IR绑定仅`asts.press/asts.custom`；Aviation Week仅ASTS专题。
- RKLB：只新增FCC、SDA、Via Satellite；原有其他绑定、IR、监测词、Ticker状态不改。
- 缺监测词的By Search/Distribution/Massive源保持等待，不调用模型、不替用户生成词表；By Ticker配置保留，但不改变Ticker初始化/激活状态。
- 同时更新正在初始化的候选命名空间，避免后续初始化应用旧快照覆盖订阅。
- 源卡片简介/分类目录已录入，ASTS专用集合均标注专用范围；Aviation Week沿用历史ID。

**以上为首轮开发阶段设计说明；定时任务已在生产应用，见最新交付结果。**

## 测试与发布恢复步骤

本轮专项覆盖：真实站点响应精简fixture、FCC查询上限与单元隔离、许可基线/状态变化/技术时间变化、ECFS详情附件地址、完整许可状态正文、拒绝摘要/推广稿FULL、Light Reading真实正文区域、EU分类严格筛选、ASTS/RKLB订阅幂等和生命周期保护。共享IR全入口fixture新增ASTS实际响应，其中custom确实只有1条。

组合回归152项通过（包括28项本轮专项），新模块Ruff与diff检查通过。最终32个入口探测中26个有消息、1个为官方有效空结果、5个发现失败；21个抽样正文FULL，ICFS FULL仅限公开状态记录。扩大检查中，四个旧调度测试失败已在未改动的`f3ab31f1f`独立工作树复现：一个旧IR floor测试缺default_parameters；一个Yahoo间隔仍期望20但现配置10；两个旧recheck队列断言不匹配基线当前规则。本轮不修改这些独立行为。

生产恢复必须依次执行：

1. 收到用户“其他维护完成”通知；重新fetch origin/main，合并维护后的代码，尤其保留service.py及正文队列的新逻辑；检查四角色实际运行文件与最新受理镜像，不能用本候选旧service.py覆盖维护改动。
2. 合并后重跑本轮源/配置和受影响共享链路回归；推送集成后的main。
3. 在远端同步Git，用`asts_sources_release.py build/deploy --commit <集成SHA>`；复用canonical dynamic ownership发布锁和每角色当前受理镜像，仅更新API、Collector、Message Bus、Content Enrichment四角色，不发布Site Access/Chrome/初始化/交易服务。
4. 运行`configure_asts_sources.py --apply --receipt /data/runtime/asts-source-expansion-20261207/configuration.json`，核对ASTS全部预配置、RKLB仅3项新增、旧绑定及terms/state不变，并核对候选初始化配置。
5. 运行正式包的只读`accept_asts_sources.py`、检查四角色健康与变更文件hash；按单元确认成功/失败透传和未消失的阻塞，不把RSS兜底覆盖成HTTP成功。
6. 用户提供ASTS监测词及正常激活后，按正式流程应用并启用；连续采集自然新文章，记录Web/API首次可见、discovered_at、collected_at、正文完成和Bus发布时间。区分列表上游延迟、轮询、队列和正文；未有足量同批样本前真实延迟验收保持待定。

已知阻塞不掩盖：FCC EDOCS、Telecoms发现；EU HTTP与正文；Aviation Week付费全文；SCE和ASTS历史custom的Business Wire转发全文。其余已成功的历史样本也仅证明当前发现/正文能力，未证明长期稳定或自然新稿延迟。
