# 消息源真实验收遗留问题——开发、生产发布及真实验收报告

日期：2026-12-09。依据：`message-source-acceptance-followup-investigation-and-optimization-plan-20261209.md`，以及本轮增加的 BY_DISTRIBUTION 并行 OR 要求。

## 1. 交付范围与结论边界

已完成方案涉及的接纳、分发、Collector、BODY及Site执行路径开发、回归和生产薄覆盖发布；修正验收中发现的Collector延期状态与旧规划模型的兼容缺陷，以及origin-fetch异常绕过原正常导航的重试放大。保留前几轮容量与编排成果，没有重建消息总线、任务平台、数据库协调层或持久诊断账本。自然业务验收按最终稳定配置持续20分钟，统计下面给出实际样本量。

本轮结果是接纳和发布后链路明显减负，整体首发P95下降，但P50未改善、首次BODY P95略升。后续仍需治理真实访问、站点节奏和部分冷实例开销；不能据此宣布所有延时已消除。

本轮没有改动订阅范围、轮询周期、身份/浏览器数量、FULL特殊门禁、正则含义、JEV阈值、Canonical、ARTICLE_ONCE、准入时钟、可靠Spool或Runtime材料合同。正常独立消息的完成次序可变化。公共HTTP出口只在既有批准出口内选择更早合法机会，每出口原有访问节奏及冷却继续生效。

并行OR保留原业务标准：任一路径满足通过及现有附加过滤即可发布；负向结果需要两条适用路径均不通过。正则异常仍按原异常处理，不能当作负判定。模型结果通过后同样不等待未完成的正则工作。仅取消未再需要的推理任务，不取消已进入必要提交的发布义务。已经送到供应商的推理请求，客户端取消不保证供应商停止计算或退款。

## 2. 实际开发内容与事务变化

| 项目 | 实现与边界 | 验证 |
|---|---|---|
| Bridge完整Capture准备 | `collection_plane/bridge.py`一个Capture复用一个只读autocommit connection_scope；Source单次读取，Binding批内复用；材料仍正常耐久写入 | 真实SQLite/材料隔离测试；自然Capture→BODY任务统计 |
| 接纳原子性 | 原Capture至多32条的原子accept、capture_id幂等与ACK保持；没有逐子项确认或新增小事务 | Collection Plane、跨源幂等回归 |
| Prepare与CPU竞争 | `live.py`配置缓存锁仅保护快照/合并；SQL、文件读取和编译在锁外；`storage_lane.py`新增CPU4执行器复用原ContextVars及真实取消排空 | CPU占用时Capture准备仍能推进；自然Prepare queue时钟 |
| 发布准备重复工作 | `live_repository.py`复用只读connection_scope；纯准备不写拒绝事实，由原Writer事务记录拒绝 | 原拒绝合同及事务回归 |
| 正常CAS/版本竞争 | 最多4次及时重取状态并让行；继续竞争则原PENDING短延期50ms；保留已判定的正则/模型结果及全部去重版本保护 | 竞争后不重复BODY、不落普通5秒异常退避 |
| BY_DISTRIBUTION并行OR | 正则与现有模型容量内并行；按Ticker先满足先发布；活动集合避免重复；模型子批答案及时回调，不等另一个16题子批 | regex先胜、model先胜、真实SQLite只发布一次及慢子批测试 |
| 模型容量已满 | 正则立即推进；未匹配目标沿原L2后续处理，不能因启动不了模型阻塞正则 | 现有模型限额8及活动文章排除保持 |
| Crawler准入 | 删除expected_rate×EWMA缩小并发上限；实际Site、Identity、全局、节奏及冷却仍约束 | 配置8不会因低expected_rate收缩为1 |
| 网络刷新与业务重放分离 | `technology_sources.py`原定期网络刷新继续；同内容不重新生成业务输入；真正force_refresh、新合法目标、闭市规则仍走原枚举 | Massive304、force_refresh及配置恢复回归 |
| Collector非关键flush | 每30秒至多4×128条，自然形成的短批，JSON锁外；非阻塞尝试Writer锁，批间释放；变化项轮换避免饿死 | 关键Capture/游标立即耐久不变；维护回归 |
| Chrome观察读取 | 首次完整DOM；其后250ms轻量文档探针，有变化立即完整读取/校验，无变化最长1秒仍完整复核 | 文章身份、导航上下文变化、FULL与Challenge合同不变 |
| BODY共享复用与容量 | 沿用前轮主键点查、稳定连接、物化16/Read8/Prepare16/Hub64；本轮不再盲目翻倍 | 无历史扫描或新恢复队列；自然领取/执行统计 |
| HTTP耗时与未知 | 记录实际IO线程里的访问耗时；有curl elapsed才采用，没有可信值留未知 | 不把执行器排队伪装为网络发送 |
| 有界验收统计 | Collector内存聚合覆盖无新增/成功/失败/延期轮询，绝对截止、最多10万条、每源结束时一条日志；Bus慢准备至多100条且自动截止 | 无额外逐轮SQL/证明/永久采样 |
| Owner与Chrome余量 | Owner保留明确mem_limit/memswap_limit；Chrome Supervisor热调10→12GiB，原1GiB Swap额度保留 | 同容器/PID/Profile；没有新增浏览器或重启Supervisor |
| 可选origin-fetch补修 | 同源快速fetch异常返回None，走既有正常导航，保留同次期限/文档身份/取消；不再直接丢弃页面并整次重试 | 异常及取消回归；自然origin_fetch_failed结果 |
| 验收补修 | Collector的`deferred`仅为Work健康，不注入旧PollState枚举；保留真实健康、游标、next_dispatch_at | 专项回归及发布后配置刷新日志 |

缓存仅保存当前实际配置和在途工作；没有无限词表/历史版本缓存。CPU执行器取消仍等待已开始的线程实际结束，不虚报许可释放。拒绝准备、正式发布及Writer单写合同没有拆成跨库半提交。

## 3. 测试与发布

开发主体生产提交为`8e6cbec543c9f271c074d48acc75463b4011fe60`；Collector补修提交`116e4364807d538d5932f83eb30168b8c89224e9`，Site补修提交`bb47910dbc1f688cce775f0da84295b32c5632f3`；最终镜像见下方部署证据。已合入并保留独立交易项目提交`4e10f307141bf7ef1bde673e5d2f1c01d44bf4c8`，不将其重新发布或归作本轮消息源改动。

主体Linux隔离回归：**190 passed，1 skipped，234.79秒**，测试容器无网络、CPU2、内存1.5GiB、不挂业务库。覆盖Collection Plane、跨来源去重、分发、Site双运行时、HTTP出口、Massive及旧分页边界。最初3项旧断言在原基线同样失败：304夹具缺少已验证digest，两项负判定还读已退役热行；修正夹具及断言后通过，没有修改产品304验证或负判定标准。另有本地针对性测试；Collector补修32项通过（130.64秒），Site最终补修40项通过、1项跳过（19.47秒）。测试集合重叠，不将这些数字相加冒称独立用例总数。

正式发布遵循现有Owner，按Site→BODY→Collector→Bus切换。四个镜像均从发布时该角色的准确实际镜像薄覆盖，只替换本轮相应模块，保留现有Native、SDK、依赖及其他项目代码。新旧交接格式兼容，无表结构迁移、历史重置、队列清空、强制回放或人工制造业务消息。随后先单独补发Collector边界修复，再单独补发Site正常导航兜底；没有重复发布其他角色。

发布前后逐角色文件SHA256核验；其他角色容器ID、镜像及StartedAt精确比较，包含Worker、Scheduler、Executor、API、Projector、Web及Chrome Supervisor。Executor在本轮开始前已由另一项目独立更新，本轮保持原样。没有LIVE测试订单、付费合成消息或针对正常源的强制补采。Collector切换会中断X/IBKR等长连接，沿此前授权恢复；已耐久Capture与Spool继续交接，但不凭当前数据承诺断线窗口外部推送零遗漏。停止/恢复沿原Owner执行，不把发布健康检查耗时等同于SIGKILL。

Chrome内存没有机械升至14GiB：热调时主机可用约5.14GiB，为其他角色留余量，采用12GiB、MemorySwap总额13GiB。第一次设置误使Swap额度为0，已在最终稳定验收前纠正为原有1GiB，无重启。OOM/内存证据采用Docker统计口径，不将DockerMemUsage称为精确RSS。


### 3.1 最终实际镜像

| 角色 | 镜像SHA256 |
|---|---|
| v2-message-bus | `sha256:464d563d874f3858c9b472af531378fe5b49bdf55639ac573c4a4bd8958e718b` |
| v2-content-enrichment | `sha256:e7840e0329f51ad418dca417ef426817c588d63cfd04794071d73bb4407defd4` |
| v2-message-collector | `sha256:193c99e0d8fbca35500dec7fda6988223dacac3f494958a78489848c03c26a2e` |
| v2-site-access | `sha256:ea6586da27ee9201b249f56b46a7dc0870d83fb010c5dcbdbd4848889496e2a1` |

运行散列均通过；生产代码提交以各角色薄覆盖为准，不能用单个仓库SHA代表整台主机中所有角色的完整文件集。


### 3.2 完整接纳隔离验证

生产同机独立临时数据库、无业务卷/网络，CPU2、内存1GiB；保留实际DDL（326个表/索引等对象）、25,000条无关origin及真实输入形状，运行材料耐久写入和完整accept。

| 输入 | 旧实现连接 / 准备墙钟 | 连接作用域复用后 |
|---|---:|---:|
| 单Capture 30篇 | 91 / 1.355秒 | 2 / 0.211秒 |
| 30篇加7个双篇Capture并行，共44篇 | 133 / 2.050秒 | 9 / 0.268秒 |

该次隔离采用兼容双文件材料布局（30篇60个文件、44篇88个文件）；生产实际启用single-file=1。前后使用同一布局，能证明连接/准备减量的价值，不能冒称精确复制生产文件布局或复原全部20秒排队。测试发生在正式自然验收前，未向业务库注入数据。自然窗口未再遇到同规模启动批次，不把“未复现”称为极端波峰证明。

## 4. 自然窗口与统计方法

最终20分钟：UTC `2026-12-08T22:53:57.508706+00:00` 至 `2026-12-08T23:13:57.508706+00:00`；北京时间2026-12-09 06:53:57–07:13:57。发布前比较窗为05:26:01–05:46:01。早先预验收窗口因内存设置修正、Collector及Site补修而单独留存，不混称最终20分钟。

数据来自生产RO有界查询、已有任务时钟、结果诊断及Stream按Ticker offset索引回读；单次限制200文章、每Ticker至多4×128 Stream项、查询软截止。没有按正文文件树或全部历史做扫描。正式消息以实际Stream发布时间入窗，不能仅取本窗首次发现文章来代表全部发布。

以下两组分别回答不同问题：①本窗首次发现文章用于接纳/领取/首次BODY周转；②本窗正式Stream成员用于用户实际看到的发布时效。目标统计与共享文章统计不能混用。P50/P95为nearest-rank，未知、负跨代时钟单列，不填零。BODY当前结果到发布使用Standard冻结材料中当前结果completed_at；历史initial_result_at不能拿来解释内容更新。模型阶段时钟包括请求准备、RPC与供应商响应，不是供应商纯推理时长；HTTP/browser attempt同样不是都能细分为纯网络线耗。

前端滚动24小时的主值是均值，P95单列；本报告20分钟P50不可直接等同于该卡片。自然样本来源构成不同，不能把总分位差异全部宣称为代码因果收益。

### 4.1 首次发现文章的阶段分布

单位秒，P50 / P95，附合法样本量。

| 阶段 | 发布前 | 最终稳定20分钟 |
|---|---:|---:|
| 列表返回→Capture | 0.124 / 2.372（n=91） | 0.070 / 0.276（n=66） |
| Capture→BODY任务 | 0.288 / 10.109（n=87） | 0.192 / 0.270（n=65） |
| BODY建立→首次领取 | 0.173 / 0.651（n=87） | 0.151 / 0.253（n=65） |
| 领取→Hub开始 | 0.034 / 0.199（n=87） | 0.022 / 0.149（n=65） |
| 首次BODY完整墙钟 | 1.541 / 9.616（n=87） | 1.359 / 10.053（n=65） |
| 记录请求→结果 | 0.686 / 6.494（n=69） | 0.701 / 6.429（n=61） |
| 到期→列表返回（仅新输入文章，不代表所有轮询） | 0.955 / 3.853（n=90） | 0.748 / 1.797（n=65） |

发现文章：前窗91篇，后窗66篇。后窗首次结果：`{"FULL": 56, "UNAVAILABLE": 6, "SHORT_FULL": 1, "UNOBSERVED": 1, "PARTIAL": 2}`。缺首次BODY时钟的独立路径不计作0秒或获取失败。

### 4.2 按正式发布成员统计

| 指标 | 发布前全部发布 | 后窗全部发布 |
|---|---:|---:|
| 最早发现年龄→Stream | 3.236 / 28866.697（n=35） | 4.308 / 7.992（n=25） |
| 本次列表输入→Stream | 3.173 / 14.378（n=35） | 4.308 / 7.992（n=25） |
| 本次处理开始→Stream | 2.273 / 12.031（n=32） | 3.628 / 7.810（n=24） |
| 当前BODY结果→Stream | 0.156 / 1.162（n=32） | 0.142 / 0.897（n=24） |
| Bridge准备执行器排队 | 未知/无样本 | 未知/无样本 |
| 相关性准备开始→正则就绪 | 未知/无样本 | 0.018 / 0.093（n=20） |
| 模型请求阶段墙钟 | 未知/无样本 | 0.372 / 1.683（n=4） |

正式发布成员：前窗36条，后窗25条；本次输入时钟或材料不可对应的留未知。前窗SDxCentral两目标是content_update：最早发现约8小时前，本次有效输入→发布约6.7秒、本次处理→发布约1.75秒、当前BODY完成→发布约0.12秒，不能归为8小时持续执行。原始年龄仍完整保留。

| 后窗消息源 | 发布成员数 | 本次输入→Stream | 当前BODY→Stream |
|---|---:|---:|---:|
| breakingdefense_space | 2 | 1.595 / 1.608（n=2） | 0.169 / 0.183（n=2） |
| businesswire_massive | 3 | 1.048 / 1.115（n=3） | 0.127 / 0.143（n=3） |
| etnews_rss | 4 | 7.640 / 7.992（n=4） | 0.545 / 0.897（n=4） |
| globenewswire_massive | 1 | 1.198 / 1.198（n=1） | 0.093 / 0.093（n=1） |
| google_news_search_rss | 9 | 5.657 / 8.531（n=9） | 0.103 / 0.172（n=9） |
| huggingnews_rss | 1 | 4.308 / 4.308（n=1） | 1.832 / 1.832（n=1） |
| investing_ticker_news | 3 | 4.788 / 6.223（n=3） | 0.163 / 0.217（n=3） |
| x_official_posts | 1 | 0.199 / 0.199（n=1） | 未知/无样本 |
| yahoo_finance_news | 1 | 3.893 / 3.893（n=1） | 0.078 / 0.078（n=1） |

### 4.3 所有实际轮询

临时Collector采样以一次实际完成轮询为单位，包含无新增、成功、失败、超时和延期，不按列表文章数重复加权。采样绝对截止在部署时设置，若最终补发重新设置则以最终日志until为准。它和正式Stream20分钟窗口可能不同，必须以证据JSON中实际窗口说明；不以文章阶段统计冒充所有轮询P95。



采样进程始于UTC `2026-12-08T22:42:16.013294513Z`，截至 `2026-12-08T23:03:03.553941+00:00`，共166个来源ID、52783轮，含企业IR；Site在 `2026-12-08T22:51:52.123674437Z` 切换，因此这是混合过渡窗，不能冒充最终稳定20分钟Site对照。dispatch_to_finish实际在Collector调用finish前记录，包含本次准备/访问/页面Capture交接，不含末尾finish自身持久化。

| 来源 | 总轮次 / 状态计数 | 到期→派发P50/P95 | 派发→finish前P50/P95 |
|---|---|---:|---:|
| yahoo_finance_news | `{"rounds": 3139, "succeeded": 3064, "failed": 72, "partial": 3}` | 0.093 / 1.424（n=3139） | 0.752 / 3.817（n=3139） |
| corporate_ir_press_releases | `{"rounds": 17998, "succeeded": 17947, "failed": 51}` | 0.083 / 0.632（n=17998） | 0.476 / 1.778（n=17998） |
| trucking_dive | `{"rounds": 63, "failed": 63}` | 0.145 / 1.239（n=63） | 0.152 / 2.842（n=63） |
| google_news_search_rss | `{"rounds": 1849, "succeeded": 1813, "failed": 36}` | 0.092 / 1.227（n=1849） | 0.221 / 11.711（n=1849） |
| investorshub_ticker_news | `{"rounds": 901, "failed": 42, "succeeded": 826, "deferred": 29, "partial": 4}` | 0.098 / 1.576（n=901） | 3.383 / 24.111（n=901） |
| investing_ticker_news | `{"rounds": 922, "failed": 23, "succeeded": 899}` | 0.087 / 1.049（n=922） | 1.327 / 26.211（n=922） |
| barrons_ticker_news | `{"rounds": 1539, "succeeded": 1530, "failed": 9}` | 0.094 / 1.195（n=1539） | 16.774 / 19.640（n=1539） |

新输入文章的列表统计、所有轮询终结统计、Site访问成功统计有不同分母和校验合同；不能相互替代。Bus额外逐Capture准备时钟已在原绝对截止到期，最终窗口没有此时钟就记未知；既有分钟执行器累计量继续记录，但累计差分不能充当逐任务P95。

### 4.4 相同来源的发布成员对照

仍为不同自然文章，不能当作固定输入A/B。单位秒。

| 来源 | 前窗n / 后窗n | 前窗有效输入→Stream | 后窗有效输入→Stream |
|---|---:|---:|---:|
| globenewswire_massive | 7 / 1 | 2.605 / 3.964（n=7） | 1.198 / 1.198（n=1） |
| google_news_search_rss | 9 / 9 | 3.236 / 18.398（n=8） | 5.657 / 8.531（n=9） |
| huggingnews_rss | 2 / 1 | 1.253 / 6.490（n=2） | 4.308 / 4.308（n=1） |
| yahoo_finance_news | 1 / 1 | 1.187 / 1.187（n=1） | 3.893 / 3.893（n=1） |

复用旧共享材料的新增目标，以本目标first_discovered_at作为有效输入起点，标明input_clock_basis；原材料观察时钟及BODY年龄另存，不能伪称该目标进行了新的BODY访问。正文结果早于本次处理起点时，current_body_to_stream留未知。全体消息仍保留，未按耗时阈值筛除。

## 5. 已发布慢样本、访问与模型责任

原始代表性明细在随附JSON的publication.cases。正式材料优先读取Stream成员对应Standard的冻结metadata，不能用后来改写的Raw反推当时结果。相同文章多Ticker保留逐目标结果；没有通过删除合法慢样本提升指标。以下事实来自预验收阶段，最终窗口再次列实际分位，不以预窗替代最终样本。

- ANS Nuclear自然BY_DISTRIBUTION：正则就绪22:29:37.771Z，模型已于37.733Z启动，Stream约38.0Z可消费而没有模型完成时钟，证明无需等待另一条路径。规则准备约69ms，正则至发布约247ms。真实SQLite及model-first隔离回归补足自然model-first样本不足。
- GlobeNewswire自然稿：HTTP约471ms，首次BODY墙钟781ms，BODY后143ms发布；正则准备约45ms、正则后49ms发布。没有秒级Prepare等待。
- Barron's自然INTC：BODY墙钟3.420秒，浏览器实际调用约3.286秒，结果至Stream0.488秒。其列表到期→返回18.794秒属于另外一段；最新Work中来源HTTP等许可约10.043秒、transport约1.058秒，不能归因为BODY或Bus。
- Investing自然RKLB：BODY墙钟3.233秒，browser调用3.037秒，结果至发布62ms；Capture→任务897ms，其中Prepare实际开始→任务891ms，执行器排队仅0.1ms。此差值包含准备/耐久写入/Writer周转，现有时钟不足以精确拆分，未虚构为SQL锁。
- IBKR自然MU：最早发现年龄显示13.748秒，但当前Raw tick回调48.740Z、SDK请求48.874Z、结果49.117Z、Capture49.227Z、正式发布49.762Z。当前SDK仅约243ms，整个当前tick约1.022秒；旧listing/发现时钟36.014Z与当前tick不一致。该年龄不能直接判成13秒线程等待，保留原始年龄并标注观测代次边界。

### 5.1 最终回退项与新长尾复核

- 全部正式发布的有效输入→Stream：P50 **3.173→4.307秒**，P95 **14.378→7.992秒**。不能称整体每个分位都改善。后窗Google占9/25、ETNews占4/25；同源Google P50也由3.236→5.657秒，除来源构成外，还存在实际访问路线/结果差异：前窗Reader含374/463ms的快速403失败，后窗5个Reader均HTTP200、耗时3.805–4.424秒。正确保留这些耗时，不能以快速失败窗口作为成功时效基线。
- Yahoo单样本1.187→3.893秒，直接访问阶段533→3235ms；n=1不支持系统性退化结论，但实际访问成本增加不能忽略。记录请求→结果P50约686→701ms的微小差异不做过度归因。
- 首次BODY全体墙钟P95 **9.616→10.054秒**、最长18.158秒，主要长尾来自Newsfile四次最终成功访问。其首次导航HTTP202，后续验证后HTTP200；navigation约1.99–2.13秒，FULL捕获本身5–26ms，没有再机械等15秒选择器。保留自动验证的有效推进机会，没有用失败/截断替代成功。
- claim→记录请求P95 **2.846→3.389秒**不能当作Hub排队：最终claim→Hub P95仅149ms。Google慢样本已有curl_tls_ms=1571/2617/2825ms且http_admission_ms=0；请求发送时钟位于连接建立之后，该指标包含TLS建立（含代理路径），不能称为“发送前无网络等待”。Newsfile还有约1.25–1.61秒页面获取及Worker调用开销。
- ETNews同一共享文章中，NBIS在23:05:56.168Z已凭正则正式发布，其他目标模型答案23:05:56.478–56.481Z才就绪。NBIS没有等待模型；INTC/BE/COHR按原模型标准0.51/0.74/0.73分别合法发布，没有把正则通过传播为其他Ticker通过。ETNews一次Chrome返回incomplete_extract，保留实际材料与原相关性规则继续后续处理，没有伪报FULL。
- 最终InvestorsHub：851次Site调用中809 SUCCESS、36准入延期、6 http_504；24次origin-fetch失败均经正常导航成功。前段失败放大已修，但仍有真实访问超时和局部竞争，不能宣称该源全成功。Yahoo/Investing的Site CRAWLER分别971/898次SUCCESS；这不等于它们所有解析/覆盖轮询都无异常。


### 5.2 最终20分钟的实际责任样本

- `google_news_search_rss` / NTRA / `5a557fbd4bb5e044fe2c78e2a035ff0eb0dc103ebdfcb6aec0a61cb0a19a3ea9`：有效输入→发布8.531s，首次BODY墙钟8.196s，当前结果→发布0.145s，模型阶段未知/不适用，模型就绪→发布未知/不适用。direct HTTP=403 阶段=2997ms；reader HTTP=200 阶段=4246ms。
- `etnews_rss` / COHR / `dc82f57c8e5835beeec5cb389fc5c29f8d4140f709827e352b24ddfba91c83c7`：有效输入→发布7.992s，首次BODY墙钟6.933s，当前结果→发布0.897s，模型阶段0.372s，模型就绪→发布0.441s。direct HTTP=200 阶段=412ms；browser HTTP=200 阶段=6001ms。
- `etnews_rss` / BE / `dc82f57c8e5835beeec5cb389fc5c29f8d4140f709827e352b24ddfba91c83c7`：有效输入→发布7.874s，首次BODY墙钟6.933s，当前结果→发布0.780s，模型阶段0.370s，模型就绪→发布0.325s。direct HTTP=200 阶段=412ms；browser HTTP=200 阶段=6001ms。
- `etnews_rss` / INTC / `dc82f57c8e5835beeec5cb389fc5c29f8d4140f709827e352b24ddfba91c83c7`：有效输入→发布7.640s，首次BODY墙钟6.933s，当前结果→发布0.545s，模型阶段0.373s，模型就绪→发布0.088s。direct HTTP=200 阶段=412ms；browser HTTP=200 阶段=6001ms。
- `google_news_search_rss` / NBIS / `930fdefeb45ac89e006417c2657814418ff04c5229930435ba7c3db43b38d318`：有效输入→发布7.484s，首次BODY墙钟7.245s，当前结果→发布0.088s，模型阶段未知/不适用，模型就绪→发布未知/不适用。direct HTTP=403 阶段=2447ms；reader HTTP=200 阶段=3932ms。
- `etnews_rss` / NBIS / `dc82f57c8e5835beeec5cb389fc5c29f8d4140f709827e352b24ddfba91c83c7`：有效输入→发布7.238s，首次BODY墙钟6.933s，当前结果→发布0.144s，模型阶段未知/不适用，模型就绪→发布未知/不适用。direct HTTP=200 阶段=412ms；browser HTTP=200 阶段=6001ms。
- `google_news_search_rss` / COIN / `800d57c107e49556eedb46e66e4a1e43bab88d2f67036265738bdd85527c3842`：有效输入→发布6.656s，首次BODY墙钟6.318s，当前结果→发布0.094s，模型阶段未知/不适用，模型就绪→发布未知/不适用。direct HTTP=403 阶段=1453ms；reader HTTP=200 阶段=4087ms。
- `google_news_search_rss` / NBIS / `baad2e95676488d06f146befed59a07fcca5ddc9dff433f114b9c92942f81c03`：有效输入→发布6.638s，首次BODY墙钟6.422s，当前结果→发布0.116s，模型阶段未知/不适用，模型就绪→发布未知/不适用。direct HTTP=403 阶段=1168ms；reader HTTP=200 阶段=4424ms。

Hugging News自然NBIS样本的JEV=0.70、regex=0，模型阶段约1.683秒、答案后约71ms发布；它是必要模型执行，不是分发空等。Google两条6.6–7.5秒样本包含403直接路线后约3.9–4.4秒Reader备用访问，结果后约0.09–0.12秒发布。访问阶段墙钟含其内部准备/RPC/解析，不能按request_started_at加latency_ms推定纯线耗，也不能把全部剩余差值都称为无价值等待。

## 6. 剩余问题与根因置信度

| 优先级 | 机制/现状 | 证据与处理 |
|---|---|---|
| P1 | Barron's公共HTTP节奏仍可能秒级排队 | 四个批准出口各1req/s、每Ticker每20秒三个channel，理论40Ticker需6req/s而现容量4req/s；25Ticker平均已接近94%。本轮消除错误固定亲和选择，不能承诺不改原访问合同就覆盖40Ticker；需下一轮单独决定合法出口/节奏或真实请求共享方式 |
| P1 | InvestorsHub origin-page fetch失败及冷页面放大 | 已确认旧可选快速路径抛异常就退出整次访问、关闭复用页，随后外层重试/冷启动；已补齐既有正常导航兜底。源站/代理504及导航真实成本仍需分别评价，不把捕获到旧HTML当成成功 |
| P1 | 旧发现年龄/材料时钟关联有限 | IBKR及内容更新样本显示原始年龄与当前输入不同，统计分别列示；无完整同代时钟时留未知，不建立新追踪账本 |
| P1 | Chrome冷启动与驻留边界 | 最终8个可识别BODY浏览器访问全部cold，4个Newsfile页面虽保留，但23:01形成的10分钟Anchor在23:11下一批到来前已到期；这是本窗未复用的具体原因，不是缓存命中证明。cold page_acquire约1.25–1.61秒，Worker roundtrip相对内部runtime还有额外成本，后续可定向评价驻留与收拢取舍 |
| P2 | 偶发不足1秒的耐久接纳/发布周转 | 仍可能受实际写入、短事务和主机竞争影响。自然Prepare排队与慢日志用于区分，不以低负载承诺零等待；未出现证据足够的新普遍瓶颈则不再重构 |
| 保留不确定性 | Chrome首次成功率/页面复用及模型先胜自然样本量 | 20分钟不能代表所有网站/负载；报告列实际n，隔离通过不能冒充自然概率显著提升 |

另确认`worker_runtime._browser`冷实例变化分支在异步读取后仍有同步Governance/identity-runtime写入；它具有阻塞父事件循环的路径风险，但现有时钟不足以把秒级Worker差值唯一归因于它。该分支属于剩余定向审查点，未以新增协调层或未经验证的原子性改动处理。

Collector延期模型兼容问题已补修；其故障传播方式是配置刷新失败后继续沿用最后有效配置，不是全部采集停止。没有通过清空状态或把延期伪造为成功解决，而只在规划适配边界去除旧模型不识别的技术status，保留实际Work健康、游标、到期时间与恢复义务。

## 7. 资源、恢复与运行证据

最终所有变更文件运行散列相符；四角色没有OOM和非预期重启。Docker RestartCount=0仅说明无容器自动重启，不等于未发生内部Identity Worker换代。最终BODY待执行状态及其他角色保护结果见证据。正常业务HTTP/浏览器/模型仍有真实执行成本；本报告不以资源使用低或队列短证明时效已经没有优化空间。

Capture重复接纳/ACK、Spool成功恢复、CAS竞争、撤销/取消与资源排空主要由定向回归验证。本轮没有人为杀生产进程或故意破坏网络来制造异常；自然20分钟未遇到的灾难恢复场景不宣称已在生产发生并通过。


### 7.1 最终Site访问与页面复用

| Site/用途 | 结果计数 | 成功访问阶段ms P50/P95 | 已知成功样本中的复用 |
|---|---|---:|---:|
| businesswire:BODY | `{"SUCCESS": 13}` | 526.000 / 1929.000（n=13） | 0 / 0 |
| etnews:BODY | `{"CONTENT_ERROR": 1, "SUCCESS": 1}` | 408.000 / 408.000（n=1） | 0 / 0 |
| ft:BODY | `{"ACCESS_EXHAUSTED": 1}` | 未知/无样本 | 0 / 0 |
| generic:BODY | `{"SUCCESS": 7, "ACCESS_EXHAUSTED": 3}` | 1469.000 / 3331.000（n=7） | 0 / 0 |
| huggingnews:BODY | `{"SUCCESS": 2}` | 1282.000 / 1556.000（n=2） | 0 / 0 |
| investing:BODY | `{"SUCCESS": 3}` | 3205.000 / 3971.000（n=3） | 0 / 3 |
| investing:CRAWLER | `{"SUCCESS": 898}` | 850.000 / 1251.000（n=898） | 898 / 898 |
| investorshub:CRAWLER | `{"BUDGET_DEFERRED": 36, "SUCCESS": 809, "SERVICE_UNAVAILABLE": 6}` | 2516.000 / 8361.000（n=809） | 761 / 809 |
| newsfile:BODY | `{"SUCCESS": 4}` | 11352.000 / 17010.000（n=4） | 0 / 4 |
| prnewswire:BODY | `{"SUCCESS": 4}` | 204.000 / 1116.000（n=4） | 0 / 0 |
| yahoo_finance:BODY | `{"SUCCESS": 1}` | 3218.000 / 3218.000（n=1） | 0 / 0 |
| yahoo_finance:CRAWLER | `{"SUCCESS": 971}` | 736.000 / 1191.000（n=971） | 969 / 971 |

最终窗口见24次origin_fetch_failed，24次最终取得SUCCESS。它们不是跳过校验的假成功，而是经过原正常导航和解析的返回；详见JSON原阶段时钟。复用统计是页面借用标志，不等于HTTP缓存命中。`network_ms`是既有Site操作阶段墙钟，不能一概解释成纯网络耗时。

Collector/Bus/BODY日志中配置刷新错误、退休任务异常和database-is-locked分别列于证据；源端HTTP失败仍会如实报告。其他站点若返回403/504或解析失败，不用“快速失败”抬高本轮获取成功率。

可识别浏览器执行时钟的BODY：前窗n=3、结果`{"SUCCESS": 2, "CONTENT_ERROR": 1}`；最终窗n=8、结果`{"SUCCESS": 7, "CONTENT_ERROR": 1}`，其中明确prior_retry_ms=0且成功7，已标记页面复用0，保留页面4。另有4个BODY非成功结果缺少浏览器执行时钟，可能是访问前即拒绝/无可用组合，也可能是未记录浏览器阶段的失败，不据此推算Chrome总体首次成功率。小样本不能证明长期成功率提升。


### 7.2 结束时资源快照

仅为23:14:30Z附近Docker瞬时统计，不是20分钟平均值；CPU100%约一个核，内存为Docker MemUsage。无同口径发布前快照，因此不声称资源百分比下降。

| 角色 | CPU | 内存 / 上限 |
|---|---:|---:|
| doxagent-v2-v2-site-access-1 | 108.90% | 4.939GiB / 10GiB |
| doxagent-v2-v2-message-collector-1 | 99.48% | 863.2MiB / 4GiB |
| doxagent-v2-v2-message-bus-1 | 3.52% | 195.1MiB / 4GiB |
| doxagent-v2-v2-content-enrichment-1 | 0.48% | 234.8MiB / 4GiB |
| doxagent-v2-v2-chrome-supervisor-1 | 228.23% | 7.695GiB / 12GiB |

## 8. 版本同步、证据及回退

版本同步在真实验收完成后进行，先合入并行项目origin/main，保留root既有W3/eval修改、2233项跟踪删除及未跟踪文件。changelog以当前主干为基底合并原有用户前后缀，其他8个修改文件逐字节散列复核。不得用干净工作树覆盖用户root。实际同步结果见8.1；报告记录业务提交，最终文档HEAD由交付回复给出。

Owner校核：本轮实际仅补mem_limit/memswap_limit保留项，未整体替换生产Owner。Git既有Owner还包含event-library schema6及transport-maintenance的额外发布保护，而现场Owner缺这段既有增量；两者其余差异已核对。保留主干较新的保护，不为追求文件相同反向删除，也不夹带Runtime维护角色发布。后续涉及这些角色时需先收口该既有运维差异。

无不可逆数据迁移。若出现业务回归，沿现有Owner以各角色发布前准确镜像回退；不回退并行Executor/Native/Gateway，不清空已接纳Capture、BODY成功Spool或Stream。Chrome热调上限可独立恢复原10GiB和11GiB总Swap值，无需删除Profile。由于业务已产生新消息，不用旧数据库文件覆盖运行库。

有界临时诊断到期自动停止；代码默认关闭，不新增永久定时任务。详细本地原证据位于`D:/DoxAgentInvestigations/source-followup-release-20261209`，生产回执位于`/var/lib/doxagent/releases/source-followup-*`。仓库随附JSON仅保留统计、必要时钟、镜像及散列核验，不包含完整环境变量、认证token或消息全文。

### 8.1 实际同步与保护回执

首轮已同步到`dc16d46448cddff4e5a6ba031fa7a8cf05df6cb8`，包含最终业务提交`bb47910dbc1f688cce775f0da84295b32c5632f3`及并行交易项目`4e10f307141bf7ef1bde673e5d2f1c01d44bf4c8`。本报告随后仅追加同步回执，不变更已验收产品或重启生产角色；最终文档提交随本地主干及origin/main再次共同快进，最终HEAD在交付回复列出。

主工作树8个其他修改文件逐字节相符、2233项原有跟踪删除保留、19718个其余未跟踪文件保留；2个内容完全相同的本轮方案/证据文件由未跟踪转为跟踪，其原字节副本已保存。changelog保留用户原3910行前缀、12行后缀并加入本轮已提交记录。未暂存用户W3/eval修改，索引保持干净。备份及完整回执位于`D:/DoxAgentInvestigations/source-followup-release-20261209/root-final-sync-backup`和`root-sync-receipt.json`。
