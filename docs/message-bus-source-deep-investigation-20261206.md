# 消息总线与消息源：专项深入排查报告

日期：2026-12-06，北京时间。原始日志/证据保留UTC。本报告承接[基础勘察及全量观察](message-bus-source-foundation-survey-20261206.md)，本轮不实施优化、不制定最终开发方案。Corporate IR当前失败原因采用用户已明确的信息：此前轮询间隔缩减过于激进；不再做具体入口故障修复，只纳入其通用失败执行成本。

本报告已于同日完成四项定向补查，见第12节。此前资源/根因证据保留原阶段口径；页游标持久边界、Read映射与实际写入、恢复义务必要性的表述已据新证据直接修正。下午补查不再复测已经闭合的Bus/维护显示CPU或文本规范化问题。

## 1. 已闭合的主要问题

判断以实际业务消费者为依据：需要真实召回、时效、正确性与恢复，不等于必须保留当前全部技术状态、逐次审计、字段重复或留存期限。

| 专项 | 已证实的根因/重复工作 | 证据强度与实际价值 | 不能由此推出 |
|---|---|---|---|
| Collector持续写入 | 即使空列表/失败，仍start、finish两次持久事务并逐目标写轮次和运行头；非空但输入已见还会先写page证明再去重；索引与中间态反复修改 | 实际源码、SQL trace、WAL页级隔离验证；解释无新稿仍高写的结构性来源，粒度/频度和证明表示值得全局重审 | 全部证明无价值；已精确分出生产每表/索引块写百分比 |
| 采集小时退役 | 最早CAPTURED候选误走status索引并临时排序，在进入可恢复分页前就耗尽期限；cycles不退出又阻止physical证明退出 | 当前生产计划、有界VM步数、现有时间索引的同谓词只读对照，根因闭合 | 只改这一条查询便完成治理；后续大真实小时归约吞吐已验证 |
| 治理/统计合同缺口 | 2小时后raw可退役，但24h目录轮次只读cycles，不合并unit_hours | 未修改原维护/API函数的临时库复现：归档22小时后24/24变2/24 | 生产此刻已经因成功退役错报；应取消统计或永远保留raw |
| Bus约一核常驻 | 稳定revision仍每秒整轮接纳检查，至少95个短连接反复初始化较大SQLite schema；路径在StorageLane之外 | 稳定版本OS/栈、相同95个只读查询、零业务行schema复刻；一轮约0.76—0.78 CPU秒 | PRAGMA synchronous是刷盘根因；删PRAGMA就能省掉；所有兼容恢复均可删除 |
| Site自身高CPU | 无论有无维护页读者，结束后每2秒重建全量显示快照；同次快照重复解释候选、全量sessions及模型 | 一次1398行显示：28,105 SELECT、116,878模型校验；GIL样本与只读方法复现吻合 | 网站取网不需要身份检查；该循环解释整个容器所有CPU |
| 能力恢复 | 共享站点能力等待被调度成逐文章任务，未比较有效能力变化或剩余义务；无新正文仍领取、计数、spool和状态往返 | 05窗口704对真实receipt：digest/ref/revision/outcome等全不变；恢复调度和原函数隔离链闭合 | 704次均无网络；每次都重复发布或扇出全部ticker |
| 失败恢复物化 | 已UNAVAILABLE对象的新失败先创建immutable文件，提交阶段才判不采用新ref | 原函数两轮合成复现：保留旧ref，2个新内容目录无artifact_ref绑定 | 已数出生产孤儿总量或其长期占盘；所有spool都不必要 |
| Massive边际成本 | 同篇文章按每个term反复规范化title/summary/body，title-only规则也处理全文 | 原匹配函数计数：23 ticker×12 title term重复规范化正文276次 | Massive应缩召回；所有负判定可删；工作日每ticker节省量已测出 |

这些结论足以作为下一轮全局精益方案的输入。写锁并非本轮主要CPU根因；跨库交接、所有权、覆盖证明和恢复协议有业务价值，但其当前表示和执行粒度都允许重新设计。下文给出必要能力、具体工作和约束，完整函数证据见各专项附录。

## 2. 生产版本、真实样本与操作收尾

### 2.1 不把不同生产版本或阶段拼成对照

本地仍是落后的main且有大量其他会话改动。本轮没有pull、切分支、整理工作区或修改changelog；应用代码/服务发布没有由本轮执行。生产在调查中有其他发布，必须逐Owner解释：

| Owner | 本轮证据对应版本 | 边界 |
|---|---|---|
| Collector | 起始c85bc91c55b3，短窗85137bd8df0a，23:00:05 UTC后c96b9f28e72a | store/maintenance/cadence/schema在开始及最终再次SHA核对，核心四文件均与05快照相同；不把新旧全进程数值直接对比 |
| Bus | 起始80aff4589f57；22:51:31后77bb162c4453 | 最初中断profile只留线索；正式常驻基线使用稳定新容器 |
| BODY/API | 6ea428e7d609 / 29b74bd472e3 | 恢复、分发核心安装文件与05快照逐字节核对；API统计消费者另取当前源码 |
| Site / Supervisor | ff1ce950a82e / d55858c58d0d | 专项有效采样期间未变 |
| Projector | a402a331bb5f | 05完整窗日志及当前代码解释；不能把全部常驻CPU归给恢复CDC |

新短窗配置有129个source definition、772个binding行；与05时段121/697也不同。因此保留05完整30分钟成本画像，新增采样主要验证调用根因，不宣称扩容前后或外部发布收益。完整起点见[inventory](../artifacts/audits/message_bus_deep_investigation_20261206/inventory.json)，各专项保存自己的安装文件SHA及取证时钟。

### 2.2 本次短时全量观察实际发生了什么

继续按用户已选择的隔离方式：原Scheduler协作退出，既有交易保护执行器保持运行；临时全量采集产生的消息保留Bus，恢复后允许按原闭市流程处理。没有改offset、丢弃消息、重放旧闻或放宽全文质量。

| 北京时间 | 操作及结果 |
|---|---|
| 06:55:07 | 原Scheduler协作停止；休市基线53单元 |
| 06:56:08.561 | revision10开启临时采集，15分钟到期保护；原计划观察10分钟 |
| 06:57—06:59 | 已展开857逻辑单元、454物理计划单元；有效同版本分钟区间约182.37秒，未超查询上限 |
| 07:00:05 / 07:00:12 | 另一发布替换Collector；观察器检测到角色变化而中止，不再拼接版本 |
| 07:00:15.789 | finally撤销本轮临时授权，revision11关闭；当时恢复Scheduler撞到发布Owner非阻塞锁，未绕过锁 |
| 07:04:55 | 重新取得原Owner锁后恢复同一Scheduler容器及原unless-stopped策略 |
| 07:05:51—07:05:56 | Scheduler成功tick；Collector已应用revision11、回原53单元；源/绑定/监测状态/监测词四组摘要前后一致 |

**本次不是完成了10分钟全量稳态。** 开关实际生效约4分7秒，版本变化前有约3分钟的连续同版分钟样本。Site OS样本06:59:10—07:00:01在有效全量期；07:00:20起的Bus/Collector双profile发生于关闭后的收尾/发布转换期，已更正标签，不能拿Collector27.55%与05时段74%计算改进。Bus主要根因另有稳定版本基线和独立只读/隔离验证，不依赖该阶段对照。

所有6个成功保存的隔离样本中，Runtime消费位点、Case头及任务头不变，待执行Runtime effect为空。另有一项global_research/c4e_formal_scan Worker任务在开启前已存在（created_at为06:43:04，最终已成功），因此不声称整个Worker从未运行任务；它不由本次Bus消费触发。Scheduler停机至恢复的时间明确留痕，没有用全局Worker CPU证明本次产生了研判或交易。

原观察器记录了中止和首次恢复锁错误，其exit code为0不能作为恢复证明；最终以[Scheduler恢复回执](../artifacts/audits/message_bus_deep_investigation_20261206/scheduler-restoration.json)、[健康/采集应用状态](../artifacts/audits/message_bus_deep_investigation_20261206/restoration-health.json)及前后配置摘要核对。没有回滚其他发布的新版本。健康文件仍有此前已见的30个未补偿maintenance failure，本轮不将成功tick等同Runtime整体零故障。

### 2.3 轻量性

生产查询只取PK、窄时间窗、小头状态及sqlite_master；Collector原慢语句80ms即中止，对照不改变索引或数据；没有全库复制、dbstat全库扫描、ANALYZE、VACUUM、checkpoint或历史清理。py-spy为/tmp独立外部工具、17Hz nonblocking、无局部变量、不注入应用；仍有采样错误和偏差，不能当精确CPU分摊。cProfile/SQL trace只用于独立只读进程或合成/tmp数据库，未挂到服务对象。

少量隔离fixture/只读探针在应用容器解释器内执行，其CPU会计入相应cgroup。例如Bus应用解释器探针约1.6CPU秒发生于06:58:37附近；不将其视作自然业务工作。以代码、真实标量回执及隔离因果对照共同验证，不为细分每个百分点干扰生产。

## 3. Collector：证明、事务及历史治理（P0）

详证见[Collector专项附录](../artifacts/audits/message_bus_deep_investigation_20261206/findings-collector.md)，包含每阶段SQL/WAL、字段消费者及查询计划。

### 3.1 正常、无变化、失败的共同底座

一个物理run向冻结的N个binding展开逻辑证明：请求前`start`写N个DISPATCHED；有页时`capture_page`写成功但未终结的证明与physical请求，再做输入去重/持久capture；最终`finish`重写physical，逐目标读取旧proof和状态，以INSERT OR REPLACE写终态，再编码state/head。每个同步durable操作使用短写事务、FULL同步、进程内writer锁；网络不在事务中。

空列表/304没有新稿也至少start+finish两次事务；同样非空列表但输入已见，capture_page在发现不需业务capture之前已经更新证明，常至少三次。失败也写请求错误、逻辑终态和运行头。多页成功后整次失败时，应保留已提交页的输入与真实刷新事实。定向补查确认：on_page先提交输入，再在内存前移checkpoint，持久游标实际要等finish；finish前硬崩溃会保留输入但从旧游标重取。中间状态有恢复/统计用途，但当前三阶段写法并不等于页游标原子持久，详见12.1。

在纯临时库运行原AcquisitionStore，1目标空列表20个WAL frame、重复非空27、新稿37、失败19；23目标分别34/45/58/32。单frame为4096字节页加24字节header，临时库关闭autocheckpoint只为观察页。空列表start的7帧即cycles表/PK及时间、ticker、schedule、unfinished、unit_time索引；finish还修改成功退出、physical及units等页。这说明持续写入不是同量原文增加。**这些是机制和页来源验证，不是生产字节占比或可节省量。**

23目标finish还有69次SELECT、23次cycles REPLACE、23次units UPSERT、23次共享checkpoint UPSERT尝试。checkpoint已共享且相同值已有WHERE抑制，不能将尝试数当实际落盘数；反复读取/解码/执行SQL仍有边际成本。state和head保存重复时钟/错误/IR规格，前者主要服务执行，后者主要服务展示。

### 3.2 消费者决定必须保留什么，而非表名决定

| 信息 | 真正需要的能力 | 可重审的现行做法 |
|---|---|---|
| 游标、generation、资格、冻结roster、未ACK输入 | 崩溃后继续、不漏页、旧任务不覆盖新配置、跨库幂等 | 共同状态每目标重复读码、每轮技术头更新、ACK后元数据寿命 |
| due/dispatch/真实listing接收及验证事实 | 有资格分母、空列表也计真实刷新，备选OR/互补AND，不能用成功量代替覆盖 | 每目标逐轮展开、完整请求细节保存期限、先明细再精细归约再退役的总工作量 |
| 首次发现身份时钟 | UNKNOWN_FIRST_SEEN文章不反复变新闻 | first_seen未见维护退出，不可当纯诊断随意删；应随业务身份治理 |
| 当前执行状态与健康展示 | 调度恢复、失败可见、控制可见 | state/head重复规格、显示粒度与每次持久频度，不应自动继承交易级留痕要求 |
| 失败详细文案、历史轮次、retention过程数据 | 有限诊断与排障，少量推进游标 | 72h失败/7天汇总等期限、全字段历史不是核心业务不可变合同 |

跨库CaptureBridge使用Bus原子accept/acceptance key，再独立ACK采集库；ACK前输入必须耐久。ACK后payload已清为{}，证明不能被误读为永久保存所有采集正文。inputs是48h重复输入抑制缓存，不是永久审计；最终业务幂等还有Bus层，调整时仍需避免旧输入制造无意义修订。

### 3.3 退役中断及其级联

当前成功证明2小时后可归档，失败72小时后退出，汇总保留7天。维护约30秒一轮，小时阶段总预算2秒；单次候选/后续读共享0.5秒期限。

实际CAPTURED候选走`cycles_schedule(status,binding,unit,dispatch)`的status前缀，并`USE TEMP B-TREE FOR ORDER BY`。原同谓词SELECT在80ms内执行超过504,000 VM步即interrupted；仅在诊断SELECT指定已有`cycles_success_exit(dispatch_at,run_id)`，1.317ms返回最早候选。生产无sqlite_stat1；另一失败候选本来就走cycles_time并约6.7ms返回。没有运行无限慢读，也没有改维护查询。

自然retention多次`hours=[]/interrupted`且未生成分页scan头，结合代码顺序确认**当前主要堵在成功候选选择，尚未进入128行可恢复分页**。不是SQLite写锁把归档事务卡住。cycles无法退出，使physical扫描每轮512条仍因有逻辑引用不能删除；小表维护仍独立运行。此刻page_count约417万、freelist=0，未发现大量库内已释放待复用页；未扫描各表总量或外推耗尽日期。

**不能直接修快查询后放行退出。** 当前目录/看板source_rounds的滚动24h统计只读cycles；unit_hours虽被另一cadence接口合并，未被这一读者消费。原函数合成复现：24小时全部成功→maintain成功归档并删22小时→unit_hours=22，但目录从24/24降2/24。这是已验证的治理/消费者合同缺口，生产中断目前可能掩盖它；本轮未声称生产已因这条退出路径错报。

后续全局设计需同时约束采集证明表示、必要诊断、在线统计和退出吞吐，而非只加快清理或默认永久保留raw。真实巨大小时的归约成本及生产各表/索引写占比仍未精确量化，不妨碍上述根因闭合。

## 4. Message Bus：StorageLane之外的常驻CPU（P0）

详证见[Bus专项附录](../artifacts/audits/message_bus_deep_investigation_20261206/findings-bus.md)。稳定新容器06:52:58—06:54:01的OS区间62.993秒，CPU63.291秒，约100.47%单核；主线程仅0.30秒，主要在线程池及初始化心跳。既有日志180.422秒内work始终为空、无新增writer尝试/backoff，而StorageLane读CPU42.61秒，约0.236核。这与初次约四分之一核被Lane解释、其余未归因的缺口吻合。

### 4.1 真实根因是稳定配置核验的schema生命周期放大

主调度每轮默认sleep1秒，完成上轮control task后下个tick再次启动初始化接纳：`scheduler→factory lambda→io_budget.blocking/asyncio.to_thread→admit_bus_revisions→_admit_bus`。这是普通线程池，**不经过StorageLane计数**。

24个active revision即使installed head完全不变，每ticker仍做：新Bus连接读配置head；另开连接get_ticker_state；第三连接读control mirror；23个running ticker还分别新开Initialization连接检查ACK。至少72个Bus+23个Init短连接，另有批次active_revisions连接。15秒一次的consumer heartbeat又有相似可用性核验，作用是主worker耗时期间维持真实owner活性。

应用自身Python3.11/SQLite3.40.1只读序列验证：相同95个数据查询，每次fresh连接耗0.762—0.781 CPU秒，真正SQL合计仅约0.0045秒，其余主要在首次schema依赖访问和关闭。敏感性实验把这95次读取放在本次同步批次的两个只读连接，约0.0142—0.0151 CPU秒；没有执行正式接纳或写ACK。这是成本归因和可变实现的证据，不是生产可直接兑现的节省率或最终连接池方案。

进一步只复制DDL、零业务行的临时库有86表、54索引、171触发器、约173KB DDL；fresh连接查空业务表仍需6.38—8.79ms CPU，仅有同一张表的空库为0.061—0.088ms。排除了历史行扫描作为这些毫秒成本的必要条件。

**不要误修PRAGMA。** 栈顶常停在`PRAGMA synchronous=NORMAL`，但去掉它后，成本转移到首次业务表访问：SELECT1只需约0.048ms，直接PK查业务表仍9.1—10.4ms；先PRAGMA时它先付6.7—9.2ms，之后相同PK SELECT才只需几十微秒。因此主因是**较大schema×高频新连接的生命周期**，不是同步刷盘、长锁等待或单条业务PK查询本身慢。

### 4.2 循环各有职责，重复的实现不是不可变合同

| 后台工作 | 实际节奏 | 必要职责/发现 |
|---|---|---|
| 配置接纳control | 主tick约1秒、同一task不重入 | 新revision、回滚、pause/resume、mirror与ACK；稳定态仍整轮打开约百连接是本次主因 |
| consumer heartbeat | 15秒 | owner活性/配置可用；不能直接删心跳，但可重审与control重复检查的粒度 |
| CaptureBridge | 无输入0.25秒，有输入0.01秒 | 跨库至少一次交接和幂等；空轮询有固定读成本 |
| 兼容CaptureIntake | collection plane下仅1 ticket、空闲30秒 | 旧持久输入恢复；不是旧5ticket/0.25秒在当前占满CPU |
| LiveDeliveryWorker | 无工作0.25秒、有工作续做，单轮0.25秒预算；配置每秒、维护60秒 | 文章/逐目标判定、L2、发布；固定检查和新稿成本应分开 |
| DistributionWorker | ready轮询0.25秒、expire约60秒 | 旧分发/闭市义务；尚无证据其是大CPU主因，不能只凭两种worker并存认定业务重复 |
| 闭市Orchestration collect=False | 主tick | 有active SWEEP才推进，非再跑一份全部实时采集 |

read_only回调期间已有一致快照及连接复用；若干普通repository读取仍分别新建连接。应保留新配置及时可见、代际/epoch/CAS、ACK存活及崩溃恢复，重新审视稳定版本检查、同步读批次和连接生命周期。不能机械套用Runtime事务方案，也不能持有长读事务跨外部I/O来换取表面CPU下降。

## 5. Site Access与Chrome执行架构（P0）

详证见[Site专项附录](../artifacts/audits/message_bus_deep_investigation_20261206/findings-site.md)，包括68个实际安装文件、HTTP/list/BODY路径和原生Target核对。

### 5.1 Site管理显示循环是已证实的架构额外成本

API lifespan无条件启动MaintenanceController。`_refresh_loop`每次完成`_inventory`后sleep2秒，不检查有无维护页读者；消费者是管理接口maintenance.snapshot，实际抓取准入不消费这个显示快照。

一次构建先读profiles/egresses/identities/strategies/scopes/recoveries，又对每成员的CRAWLER/BODY重复candidate_status：重新读identity/profile/egress/runtime/strategy/recovery，每次全量list_sessions并逐个模型解码35个session，且从已读scopes中线性查找scope。active identities实际指active_revision，未过滤head.enabled，历史动态publisher配置也会进入展示工作；它的分母与正在执行的10个身份worker完全不同。

原方法在独立read_only进程的一次1398行快照，记录28,105条SELECT、2,796次candidate_status、2,797次list_sessions、116,878次Pydantic JSON校验，整体约2.696 CPU秒/2.726 wall秒（含cProfile与trace开销）。函数级累计时间有嵌套，不能相加；也不能拿插桩单次时长当无插桩精确生产耗时。空闲与采集开启后的GIL栈反复命中相同候选解释/session解码，与OS线程差值互相支持。它是显示管理CPU，不是网站网络必要成本，也不是写锁主导。

维护UI需要及时呈现真实认证、挑战与人工操作，但不要求无人查看仍反复全量重解释，也不要求同一显示构建逐候选解码全部sessions。显示触发/范围/频度、同次读取复用及历史展示治理有充分重审依据；业务准入仍应读取自己的权威认证/资格/lease/generation，不能用展示缓存直接替代。

### 5.2 必要网站工作与额外管理工作已经分出分量

有效全量OS样本06:59:10.99—07:00:01.05，50.06秒：

| 层级 | 单核CPU% | 解释 |
|---|---:|---|
| Site cgroup | 106.91 | 总量，含Owner、身份worker、驱动及managed原生进程 |
| Owner主Python | 67.54 | 管理展示热点显著；仍有真实响应分类/HTML检查等 |
| 10个身份worker | 25.15 | 浏览器控制/配方执行等；未闭合每个worker内部占比 |
| 10个驱动进程 | 11.25 | Playwright驱动层；具体进程身份依据及推断边界见附录 |
| managed Chrome | 0.30 | 该窗口较低，不代表全部原生Chrome低 |
| 外部Supervisor cgroup | 74.13 | 与Site分开的原生浏览器Owner |
| 其稳定Chrome进程 | 69.88 | Reuters三个身份合37.32%，Investing两个合14.82% |
| Supervisor Python | 0.06 | 管理器本体不是这部分CPU的主体 |

稳定PID方法遗漏新生/退出进程，分项不强行补齐。GIL采样只说明方法热点，不能把58.9%含_inventory的样本直接当整个Site可节省58.9%。Site内存约3.51GiB、Supervisor约6.96GiB；Owner RSS约456MiB、各worker约100—151MiB、驱动各约130—200MiB。RSS有共享页、cgroup含缓存，不求和作独占内存或承诺收益；长期泄漏未证实。

### 5.3 请求链及已存在的优化

HTTP_PUBLIC：client附scope/demand/授权→HTTP RPC→已有generation目录缓存/域名解析→路由及授权→直接HTTP→分类→返回→异步批量事件。它已绕过Chrome/Profile会话准入及完整正文二次抽取，不能把“全部HTTP都走浏览器”当根因。

浏览器列表：RPC→inflight/shared capture→请求幂等→策略/候选/预算/身份/Profile准入→WorkerRuntimeFacade→每身份worker的长度前缀JSON IPC→Playwright驱动/CDP→原生页→recipe/listing合同→能力/健康更新→Collector自己的采集证明。已有版本化worker snapshot缓存、页面anchor复用及部分站点freeze/thaw；IPC是一整个browser operation，并非每个Page动作都远程RPC。不能重复设计这些已有机制。

BODY沿用该框架，另有purpose认证、订阅、全文质量、跨站重新解析；HTML/recipe_result可能经历worker JSON、parent decode、AccessResult、HTTP JSON及BODY Pydantic多层物化。Owner仍有inspect_html/classify_response，BODY又有自己的质量判断。**多层编码/检查是进一步统一契约的空间，但尚未证明各检查语义等价，不能直接删除授权或质量门槛。**

真实新页的allocate/bind/close_claim/原生关闭确认分别是权威Owner短事务；保留anchor的轮询不重复开新页，也不应将每次轮询乘上全套页面事务。ProfileUseCoordinator.business本身主要为内存condition/计数，不是每访问必写数据库。网站取网不持有全程SQLite写事务。

### 5.4 生命周期：有历史状态问题，尚无855活页结论

registry未终态所有权855条，其中ALLOCATING311/CLOSE_PENDING331/LIVE213。另一次原生核对13个外部Chrome manifest/PID启动时钟全部匹配，CDP共76个targets，只有26个page，另含browser_ui/iframe/worker/service_worker。样本时间、managed范围及instance不同，不能相减算泄漏；20条旧外部instance记录并不证明对应原生页仍存在。

身份隔离、登录现场、挑战/人工持有、generation fence和精确target关闭确认都有真实职责；但旧instance的技术记录与当前执行义务可以有不同粒度/寿命。每身份解释器/驱动固定内存、热身份保留条件及原站JS成本有进一步空间，尚不能直接合并身份、清Profile或删active记录。本轮未扫历史profile目录，也未强行关闭页。

## 6. 能力恢复与跨模块工作放大（P0）

详证见[恢复与分发专项附录](../artifacts/audits/message_bus_deep_investigation_20261206/findings-recovery-distribution.md)。

### 6.1 根因：共享能力等待被展开为逐文章任务外壳

BODY Hub每0.25秒检查工作，后台允许时每10秒取默认4个到期READY对象。site_recovery_pending/domain_cooldown可绕过普通recheck的24小时限制；enqueue_checks不比较有效能力generation，也不核对文章当前仍有何有效消费义务，而写READY→FETCH_DUE。

之后仍需publisher公平候选、CAS领取/lease、读输入/来源/绑定、begin_fetch单独事务。**到此之后**才检查(source_id,host)内存能力等待缓存；命中可以不发网络而产生UNAVAILABLE。未命中才尝试抽取/Site。Site返回RECOVERY_PENDING和retry_at，BODY缓存等待；prepare_result/spool/commit_result仍执行，更新checked_at/fetch_total/last_result_id/next_check_at并回READY。下一次到期重复。

真正义务是：站点恢复后及时为仍有价值且尚欠有效消费的文章兑现正文获取，保持FULL权限/质量、原始时钟和提交幂等。不是全部历史文章都应永久恢复。定向补查12.3已区分首次缺FULL、已有FULL、已被消费的摘要补全及不完整材料负判定；capability_resume工作类型本身不构成必须继续执行的业务依据。普通recheck关闭不能阻止当前这种类别。

### 6.2 真实回执与恢复时效

05完整窗按已知seq主键补取1,481条article标量receipt，仅约0.063秒。capability_resume有1,408事件、376文章key、704个完整FETCH_DUE→READY对。704对的body_digest/result_ref/revision/outcome/full_total/cache_total全部不变，fetch_total全部+1；696对旧结果UNAVAILABLE，8对甚至已有FULL。

这证实反复执行没有增加正文信息，不证明704次全部无网络：Google级联可先走前置HTTP再遇pending。真实完全无网络次数未计数，不能把fetch_total当到站请求或付费下载数。

同key READY→下一FETCH_DUE另有328次可配对：next_check_at到实际入队receipt延后P50约917.92秒、P95约948.42秒，READY到再入队P50约957.31秒。说明旧义务规模已经拖长逐文章复查队列；不等同“Site已恢复后还延迟16分钟”，因为能力可能仍未恢复。下一轮不能仅延长恢复间隔来节省，而应围绕有效义务与能力变化保持恢复时效。

### 6.3 新失败结果预物化后被弃用

prepare_result只有旧ref和body_digest同时存在才直接复用。旧UNAVAILABLE有ref却无digest，再次失败仍先put新immutable内容，并写spool/flush/fsync/rename；commit_result稍后才判“新失败且已有ref”不采用新ref，也不绑定artifact_ref，保留旧结果。spool随后删除。

当前BODY原函数、合成SQLite/NativeContent在/tmp两轮复现：旧UNAVAILABLE每轮新建1个内容目录，提交后旧ref不变，删spool后留下2个未绑定新目录；旧FULL复用ref不新建内容，但仍有spool及状态往返。**结果生成发生在最终是否有消费者的判断之前，是已证实的可避免物化。** 696对具备这一代码条件，未据此报696个实际生产孤儿；重放、内容去重和GC影响总量，生产目录数量/字节/回收寿命未扫描。

### 6.4 放大边界不能夸大

典型恢复有claim、begin_fetch、commit_result三个独立方法级写事务入口，另有每批最多4个enqueue事务、只读准备、内容文件与spool交接；并非一次长写事务包住网络。

article的两个状态事件进入Bus receipt/outbox，Projector每事件会生成article及content-enrichment两条mapper记录，即一对往返映射4条记录。**补查修正：mapper计数不等于实际对象写入数。** 当前同一a402版本Serving过滤native:live_articles，仅保留native:article_body_results；后者的checked/fetch/状态改变仍会形成版本。05日志1,545事件→3,090 records、ingest约8.01秒是映射/处理口径，不能再称两倍物理Read写。负目标投影又有六字段过滤和no-op吸收，见12.4。另18个纯article窗口Projector CPU约52.70秒、ingest仅3.83秒，也不支持将其全部CPU归给恢复事件。

失败且digest/revision不变时，commit_result只会重开WAIT_BODY或确实changed的目标，**已终态负判定不会每轮再扇出23 ticker**，也不等于重复正式发布/Runtime交易。保留下来的Read更新主要服务质量/进度、article_sample_keys及API统计；不能将被过滤的mapper记录算成历史版本。技术过程、当前事实和展示留存的粒度/寿命可变，正式Runtime消费正式Stream。

Site本来已抑制“无attempts的RECOVERY_PENDING”的ACCESS_RESULT，cache命中也不一定留事件。因此76条Site BODY结果不能代表全部能力检查/RPC次数；已有抑制不能再列为尚待实施的优化。

## 7. Massive Distribution及逐Ticker边际成本（P1）

### 7.1 现有共享与批量边界已有效，不重新发明

Capture先汇入共享article/origin，一篇正文不因23个ticker而取23次。LiveDeliveryWorker按article_key分组，当前batch共享result JSON解码、source和terms缓存；负判定已可批量decisions提交，每个目标仍有CAS。05窗口prepared/used targets各397，25个decision commits、377 applied也支持已有批量机制。

Massive使用massive_l2确定性regex规则，不走该路径的JEV；正文不足会在前置产生NO_PUBLIC_BODY，已知publication历史也有前置过滤。不能把所有目标都算一次模型调用或把全部负判定算无用工作。

| 单文章固定/共享成本 | 每增加一个ticker仍发生的工作 |
|---|---|
| 规范化身份、origin、共享正文任务、同batch结果解码/source | binding读取/解码、当前terms revision及配置读取、逐规则判断 |
| 当前批次的共用准备、批量decision事务 | 目标状态/CAS、必要发布去重、ticker各自的控制epoch与原始时钟 |

### 7.2 剩余明确重复不是正文下载，而是文本准备

`relevance._match`每个term先对title、summary、body做NFC及空白规范化，再按term.field选文本。title-only规则也重新处理整篇body。共享RawMessageInput不等于共享规范化后的字段；这项文章固定准备被按term/ticker再次执行。

未修改原函数的合成计数：23个ticker×每个12个不匹配title term，正文规范化276次；16KiB正文累计约454万字符，64KiB约1,811万字符。总normalize调用1,104次还包含三字段和literal。它验证可共享工作被重复，未用本机耗时推算生产节省率。regex库有自身缓存，未将每次search说成重新编译。

terms缓存目前只在当前文章组有效；不同文章、相同词版本仍反复读取revision/配置并解码，binding也逐目标准备。版本一致性和完整匹配语义必要，重复解码的具体频度不是业务合同。工作日高新稿下各项边际CPU尚未实测，不将Bus全部prepare CPU归给规范化。

### 7.3 负判定事实与逐次历史应分开

需要记住“某文章/某ticker/某正文与词版本已经完成什么判定”，才能避免重复判断、保持召回分母、区分IRRELEVANT/NO_PUBLIC_BODY/CONFIG_INCOMPLETE/CANCELLED，以及正文材料改变后的恢复重判。词版本变化当前只自动恢复配置不完整/取消的限定集合，不回放全部负态，见12.4。article revision/result_ref、terms revision、binding和控制epoch等CAS防止旧结果覆盖新配置，不能删除这些语义。

但每个中间态、全字段逐事件receipt、Read完整历史是否保留现有粒度和期限，是另一问题。定向补查确认，负目标的Read投影并非完整current state镜像：Serving只保留standard_id、首次发现/轮询/消费时钟、initial_decision及first_publish_kind六字段，article_sample_keys维护文章样本索引。权威当前状态/词版本等仍在Bus；首次cohort统计需要与当前判定分开。正式Runtime不消费这些负对象作为消息。可重新评估当前幂等事实、恢复凭据、统计聚合和诊断历史的表示，不能因减少留痕就缩小应处理分母；也不能把未落盘的重判mapper记录当成完整历史放大。详见12.4。

## 8. 全链路事务及模块交接

```mermaid
flowchart LR
    S[源站 HTTP / 浏览器] --> C[Collector 物理run]
    C --> A[(Acquisition<br/>证明 / 游标 / 待接纳Capture)]
    A --> B[CaptureBridge]
    B --> L[(Bus<br/>共享文章 / Origin / 目标 / 接纳key)]
    B --> ACK[独立Acquisition ACK]
    L --> H[BODY claim与lease]
    H --> SA[Site权威准入 / 身份worker / Chrome]
    SA --> F[结果内容文件与spool]
    F --> R[Bus结果CAS提交]
    R --> D[逐ticker判断 / 必要发布]
    D --> ST[(正式Stream)]
    ST --> RT[Runtime消费者]
    L --> CDC[Receipt / Outbox]
    R --> CDC
    D --> CDC
    CDC --> P[Projector]
    P --> RD[(Read 当前状态 / 历史 / API统计)]
    R --> Q[到期capability_resume]
    Q --> H
    UI[维护页显示循环] --> REG[(Site Registry读取)]
    SA --> REG
```

图中显示循环与业务准入分别读取Registry，不表示准入依赖显示快照；BODY恢复也不必每次真正进入Site/原站。Runtime隔离仅用于受控取证，不属于未来业务架构建议。

| 代表路径 | 实际事务/交接及锁 | 必须保障的合同 | 已找到的精简空间/防误判 |
|---|---|---|---|
| 一次空列表/失败 | Acquisition start、finish短写事务，逐目标证明/头；RLock+BEGIN IMMEDIATE | 真正刷新与失败分开、due分母、代际/未完成恢复 | 无capture仍反复技术写；不是正文增长，也未证实锁是主要成本 |
| 新稿capture→Bus | 页事务提交payload/证明、finish才持久游标→Bridge准备→Bus原子accept+接纳key→独立Acquisition ACK | 两库无分布式事务，以耐久输入/幂等避免ACK前后崩溃丢消息 | 已ACK输入留存和中间证明粒度可变；未ACK不能丢。读源码显示交接，不应擅自改成非耐久通知 |
| 正文成功/失败 | claim/lease、begin_fetch；网络在事务外；文件/spool耐久；commit_result做token/revision/CAS | 不重复获取、不丢成功结果、不降级已有FULL、重启可补交 | 纯等待仍走完整任务外壳；无消费者失败结果被提前物化；spool协议本身不能整体删除 |
| 浏览器访问 | Site权威准入；worker IPC；target allocate/bind/close确认各短事务；事件已有异步批量 | 登录/授权、预算、身份隔离、原生所有权与人工恢复 | UI大量重复读不属执行必要；anchor复用不应重复算新页事务；多层HTML解析语义等价尚待证 |
| 一文多目标 | 文章组共享准备、负判定批量提交；每目标控制/正文/词版本CAS；正式发布幂等 | 所有ticker完整匹配和原始业务时钟，配置变更不被旧结果覆盖 | 文本规范化与配置解码有重复；不能把23目标说成23次正文/模型 |
| 过程状态→Read | Bus本地事务触发receipt/outbox，Projector持久checkpoint+幂等派生版本 | 当前产品状态及统计真实、掉线可追平、正式发布独立 | mapper可能生成两条记录，但Serving先过滤/选择再比较，负→负可no-op；仍有水位/checkpoint交接。实际版本增长与映射数分开 |
| 归档退出 | 候选只读→分页暂存→汇总seal→短删除事务；physical需无逻辑/未ACK引用 | 统计不丢、未完成不退、迟到结果及配置锚处理 | 第一候选选择已慢，跨消费者窗口不闭合；不能只清历史求低盘占 |

核心判断：本轮热点主要来自**重复支付固定准备/建连/解码成本、过细的技术状态流转和消费者不匹配**。必要短事务在大多数路径已经存在；将它们统一扩大为长事务未必精益，也不能机械照搬Runtime之前的优化。有限busy/backoff只说明竞争存在，本轮证据不支持把它作为整体首要瓶颈。

## 9. 下一轮全局设计应以哪些事实为输入

本节只界定空间与验收约束，不给最终技术模型、开发拆分或预估节省百分比。

| 方向 | 已有足够证据支撑的空间 | 必须同时守住的约束 | 仍需在选定方案后验证 |
|---|---|---|---|
| Collector证明/治理整体 | 运行状态、覆盖统计、诊断留存分层；共享信息避免逐目标重复；减少中间态与索引重写；避免过重的明细→汇总→退出总工作 | 空/失败/部分成功的真实覆盖、资格分母、游标、未ACK恢复、UNKNOWN_FIRST_SEEN、24h/诊断消费者 | 实际退出吞吐、每类写字节、统计等价；不能先清库再补合同 |
| Bus稳定态控制 | schema/连接生命周期及重复revision检查；固定核验从新稿处理成本中剥离 | pause/resume/新revision及时可见、ACK真实存活、epoch/CAS、崩溃恢复 | 控制改变并发时的读一致性/时效，不能以长快照遮住新配置 |
| Site显示与执行分离 | 无需求全量显示刷新、单显示内重复sessions/候选解释、历史配置展示范围 | 业务权威准入的认证/策略/generation、维护UI及时性、挑战现场 | 独立无插桩对照、目标规模变化、显示失效合同；不是用显示缓存驱动抓取 |
| 共享能力恢复义务 | 有效能力/剩余文章义务与任务执行粒度；无新结果不先物化；技术性CDC范围 | 恢复真正可用后及时续作、FULL保留、成功结果耐久/幂等、原始时钟 | 能力变化定义、有效义务分布、失败等待与部分前置网络、真实恢复事件时效 |
| Massive共享准备与负结果表示 | 每文章规范化、相同词/绑定版本准备、负事实与统计历史粒度 | 全规则/边界匹配语义、完整召回、当前配置恢复边界、材料变更重判、准确统计分母 | 高新稿负载下真实边际CPU/编码/写入，与普通JEV路径分开 |
| 跨模块派生状态 | 无实质变化的执行信息是否需触发相同级别Read历史、原始/派生的生命周期 | API当前质量/进度、首次时钟、产品统计与正式发布正确性 | 消费者逐字段等价、恢复重放/水位；不能仅靠屏蔽CDC让看板“变快” |

应避免几种已被证据否定的捷径：将Bus一核全归SQLite锁；删PRAGMA以为解决schema成本；清855个状态当关闭855个页面；将704对恢复当704次重复下载或704×23次分发；重复设计已有共享正文、批量判定、worker版本缓存、anchor/freeze及无attempts事件抑制；缩订阅/降召回/放宽FULL来改善指标。

## 10. 未闭合部分及其对决策的影响

- **生产各表/索引写占比、长期净增长和GC吞吐**未精确拆出。已闭合“为什么无新稿仍写”“为什么当前小时阶段进不去”“清理后哪个消费者会出错”，足以支撑信息表示与治理一体设计；不支持直接承诺盘写或存储下降比例。
- **Site各身份worker的内部CPU、GIL外工作、原站JS/广告分量及全部managed Target**仍有缺口。管理显示重复已被独立方法级证据证实，不必先注入重型Profiler才讨论；真实浏览器成本仍需保留，不能宣称全可消除。
- **能力恢复完全无网络次数、无引用内容总量/清除寿命、有效义务全量分布**未扫描。无新正文回执、逐对象队列等待和结果预物化已闭合，未测总量不等于没有重复，也不等于可报精确费用。
- **工作日新稿高峰下Massive边际成本、BODY/JEV与Runtime同时运行的竞争**未复现。此次短窗被其他发布截断，不将其补写为正常高峰测试。设计后的验证应以真实业务分母区分轮询底座、新稿共享、逐ticker增量、能力恢复、Read派生和治理成本。

## 11. 证据入口与可复核性

总目录：[message_bus_deep_investigation_20261206](../artifacts/audits/message_bus_deep_investigation_20261206/)。不保存Cookie、认证值或付费正文；外部栈未采局部变量。临时合成库自动清除；无新增生产常驻服务或遗留采集授权。

| 专项证据 | 内容 |
|---|---|
| [Collector附录](../artifacts/audits/message_bus_deep_investigation_20261206/findings-collector.md) | store/maintenance源码SHA、SQL/WAL frame归属、字段消费者、80ms查询计划对照、原维护/API统计缺口复现 |
| [Bus附录](../artifacts/audits/message_bus_deep_investigation_20261206/findings-bus.md) | 稳定OS/栈、95次只读序列、schema-only隔离、循环频率、StorageLane日志差值、收尾期profile标签更正 |
| [Site附录](../artifacts/audits/message_bus_deep_investigation_20261206/findings-site.md) | 安装源码、只读_inventory cProfile/SELECT计数、有效全量进程差值、原生target/manifest、HTTP/list/BODY合同 |
| [恢复/分发附录](../artifacts/audits/message_bus_deep_investigation_20261206/findings-recovery-distribution.md) | 704对receipt、328次复查等待、原函数immutable/spool复现、CDC/Read消费者、规则规范化计数 |
| [观察器事件](../artifacts/audits/message_bus_deep_investigation_20261206/observation.jsonl) | 原始版本变化中止、关闭与首次恢复锁错误；不能只看进程exit0 |
| [恢复回执](../artifacts/audits/message_bus_deep_investigation_20261206/scheduler-restoration.json)、[健康状态](../artifacts/audits/message_bus_deep_investigation_20261206/restoration-health.json)、[最终开关](../artifacts/audits/message_bus_deep_investigation_20261206/final-control-worker-check.json) | Owner恢复成功、原Scheduler策略、53单元、revision11已关闭且APPLIED、预存global research任务 |
| [前配置](../artifacts/audits/message_bus_deep_investigation_20261206/configuration-before.json)、[后配置](../artifacts/audits/message_bus_deep_investigation_20261206/configuration-after.json) | 四组全行有序摘要一致；没有回滚其他发布 |

报告将根因实证、业务必要性、可变技术实现与未知量分开。未运行应用开发测试、未修改业务代码；隔离验证针对真实原函数的关键因果问题，而非只写镜像实现的单元测试。下一轮可以据此设计全局精益架构，再对选定方案做一致性和真实负载验收。

## 12. 四项关键认知缺口的定向补查

2026-12-06下午新增证据。当前八个相关Owner的容器/镜像仍与上一轮最终版本一致，逐专项重新核对安装源码；不以本地主分支代替生产。此次**没有重开临时轮询、隔离Runtime、调整配置或写生产业务库**，没有复测已闭合的Bus/显示快照CPU、小时候选慢查询、重复文本规范化。只利用已有真实访问时钟、已知文章/目标PK、当前有界恢复集合、原生资源元数据，以及原函数临时库/生成文档隔离验证。

完整定向证据目录：[message_bus_targeted_followup_20261206](../artifacts/audits/message_bus_targeted_followup_20261206/)。以下结论对本报告前文相应判断作补充或修正。

### 12.1 Collector记录必要性与持久化粒度

详证：[记录/消费者/故障切点补查](../artifacts/audits/message_bus_targeted_followup_20261206/findings-collector-necessity.md)。11个切点使用真实worker/store原方法，合成adapter及/tmp数据库，以子进程硬退出绕过finally；不是抛一个随后仍会finish的异常来冒充进程崩溃。

#### 三阶段实际保证了什么

| 阶段 | 已持久的信息 | 缺失时实际影响 | 必要信息与当前表示的区别 |
|---|---|---|---|
| start | 按binding展开的DISPATCHED、due/dispatch、版本和资格 | 无页退出时可区分“已派发未完成”；当前page的UPDATE依赖它存在 | 不存文章、游标或下一次调度状态，也不是Bus幂等键；逐绑定提前铺完整行不是不丢消息的唯一载体 |
| capture_page | 每个最多32条输入块的有效proof/physical、PENDING capture、inputs、input_key | 已提交块可独立交Bus；事务中硬退出全部回滚 | **不写checkpoint。** 先落块后仅在内存前移页进度；“输入与页游标原子持久”并非现状 |
| finish | 终态proof、state/head、checkpoint与下一次资格 | page后finish前硬崩溃，输入和成功proof仍在，但持久游标还是旧值 | 恢复函数只封口cycles，不重建游标；重取靠输入抑制与Bus幂等，不代表三笔重复写都必须维持原粒度 |

正常移除测试中的start而保留finish，finish仍可完整建立三个binding的proof和新游标。但去掉start、page后硬退出，业务capture仍完整，三个fresh proof却因UPDATE无前行而缺失，pending.poll_due_at也为空。因此**当前不能孤立删start**；这证明的是前置实现依赖及刷新关联缺口，不是“文章必须靠N份DISPATCHED才能恢复”的业务定理。

空on_page没有消息块时根本不调用capture_page；有效空列表刷新也要等finish才持久。正常page后adapter异常会进finally并持久新游标；硬退出不进finally则从旧游标保守重取。现有协议保住的是已提交输入和成功页事实，未实现页游标的精确原子续跑。不同adapter是否能无损重取全部页仍有差异，不能把可重放静态列表当成所有源合同。

#### 哪些消费者需要逐次/逐绑定信息

| 消费者 | 实际需要 | 不由它推出的保留要求 |
|---|---|---|
| Collector重启执行 | units/共享checkpoint、代际、资格、退避状态；未ACK输入 | 不读取全部历史成功cycles/physical来恢复游标；完整成功raw不是执行恢复依据 |
| Bridge/Bus接纳 | capture_id、payload.targets、原admission/observed_at及消息输入 | 现代路径读payload.targets，未读captures.roster列来冻结配置；统计cycles逐binding行与真实分发roster不能混为一谈 |
| 24h目录source_rounds | 计划/版本、成功due槽、unit/group及接收时钟，备选OR/互补AND | 不读physical_cycles，不需要其成功HTTP状态、transport、长错误文案 |
| cadence窗口 | 资格/计划、due/dispatch、真实请求开始、winner接收时钟及逻辑关联 | 统计所需是充分事实，不是每个原事件字段都必须原样存到事后归约 |
| 当前小时维护 | 未完成边界、归档seal及当前算法需要的证明页 | 先raw→分页暂存→小时归约→退出是当前GC实现，不是独立业务消费者要求的流程 |

原API消费者隔离验证中：成功physical只保留request identity/role/request_started_at，两类统计结果与完整proof相同；整个physical删除，24h目录不变而cadence改变。删一个binding的逻辑关联，只使该binding覆盖由1降0，其他目标不变。这明确了**真实刷新、目标/版本/槽位关联和必要时钟必须保留，共同winner/时钟不因此必须重复编码N份**。多unit、互补组、重试及计划切换仍需准确集合关系，不能仅拿每小时一个成功计数替代全部合同。

成功无变化必须证明真实刷新，区分304/空列表、旧缓存、预算未取网和未经验证的响应；验证通过后，没有证据要求以现有详细JSON、逐次中间状态及长留存方式保存。失败路径的Retry-After、资格和恢复进度是执行信息；重复错误长文、过程时间副本、诊断保留期限则是另一层需求。**详细成功raw和先明细后汇总，没有被找到不可替代的核心业务价值；准确统计与恢复信息本身有。** 本轮不选定新数据模型、汇总频率或TTL。

### 12.2 Site正常访问成本与资源生命周期

详证：[正常访问/资源定向补查](../artifacts/audits/message_bus_targeted_followup_20261206/findings-site-normal-access.md)。未重跑维护显示基准，也未打开原站网页、attach/导航、关闭页面或资源。

#### 正常交接成本与复用率

同版本05完整控制窗的实际成功事件，逐条计算边界残差后再取分位；R-B为worker_roundtrip减browser_runtime，A-R为Site attempt减roundtrip，包含配置/调度/编解码和检查，不是纯IPC或CPU。

| 列表源 | 成功N/anchor复用N | browser runtime P50(ms) | R-B P50/P95(ms) | A-R P50(ms) |
|---|---:|---:|---:|---:|
| Investing | 889 / 884 | 595 | 28 / 126 | 63 |
| InvestorsHub | 882 / 880 | 2469 | 20 / 223 | 134 |
| Yahoo | 859 / 857 | 716 | 6 / 85 | 3 |
| Reuters | 419 / 412 | 402 | 4 / 72 | 2 |
| CTEE | 58 / 0 | 234.5 | 5.5 / 13 | 15 |
| SDX | 54 / 0 | 1559.5 | 8 / 29 | 127 |

前四类复用约98—99.8%，不是每轮新建page/进程并做全套Owner事务。CTEE/SDX每次开关页的acquire P50约40/55.5ms、release约20.5/40ms，是真实额外工作但合同不同。HTTP_PUBLIC不经worker/driver：Digitimes30次成功resolve P50=0ms、总耗时P50约950.5ms。BODY Newsfile仅3次、启动/页面准备残差可到秒，不能用它当稳定全站比例。

生成HTML的原模型/codec fixture：32KiB和256KiB HTML经过IPC及HTTP两层，CPU中位合计约0.80/3.25ms，传输合计约65.4/513.6KiB。重复编码是可变架构成本，但该量级不能解释整个真实边界残差。Yahoo/Reuters还常直接返回空body+recipe结构化rows，并不都双搬广告DOM。

#### 检查之间哪些相同、哪些不同

- 父进程负责当前权威scope、身份、认证、预算与恢复资格；worker用不可变snapshot/generation约束操作的Profile/出口/instance和并发。这些是不同时间/所有者的安全边界，已有版本缓存，不应都称重复查全量策略。
- `classify_response`只消费访问原因，但默认inspect_html还执行通用正文提取，生成候选未被该消费者使用。五类生成文档fixture切换generic_extraction后分类字段一致；warm文章CPU约31.06→21.68ms、登录/付费门约8.94/8.31→0.71/0.60ms。说明存在具体额外提取，不是全发布者等价证明，也不是取消DOM/认证检查。
- Site validate_capture通常无feed expected_title，证明站点/身份能力；BODY pipeline带真实record.title选文章并决定全文质量。隔离反例中Site接受SHORT_FULL，BODY却因标题不符拒绝publisher_identity_mismatch。**不能直接拿站点能力或一次Site候选替代特定文章终判。** 可重审重复DOM/候选准备的表示，但必须携带内容hash、URL、策略/解析版本及各自验证输入，不能先合并语义再宣称无损。

#### worker/driver是否必须独立、常驻

当前实现为每身份独立Python worker及Playwright Node，隔离driver故障、配置、认证写入所有者和资源归属；不是每个HTTP请求都需要它们。已有idle/轮换、公共匿名burst退出和版本快照缓存。**业务要求隔离与正确所有权，不等于要求一身份永久一Python+Node。** 外部Chrome认证现场与控制进程寿命也不是同一对象；managed原恢复页当前则由该运行链持有，不能直接结束worker而假定页仍安全保留。

下午休市时只剩一个CTEE活worker，IDLE且无active command；50秒中worker和已readlink确认为Node的驱动均无可分辨CPU增量，RSS分别约151/86MiB。它已约13小时，原因是恢复页仍PRESENT、HUMAN/BACKOFF且automation_active，原页保护在4小时轮换判断之前。**保留原页义务解释了驻留，但不证明当前控制进程驻留形式不可改变。** 当前大部分普通worker已退出，不能按早晨10个乘成全天固定配置；RSS也不能直接相加作独占内存。

#### 历史Target：从未确认泄漏推进到一个确切再收拢缺口

855条未终态记录中851为BUSINESS；其中19条属于旧外部instance且无当前恢复/challenge/非CLOSED session引用。它们不证明原生页仍活，也不能仅凭无当前引用直接删除全部旧记录。

更强的原生样本是Reuters backup：同instance下仍有Reuters page及广告iframe，唯一键查询却指向旧恢复的RECOVERY/CLOSED记录（12月5日已更新为CLOSED）；当前另一恢复已RESOLVED，当前challenge/35个非CLOSED session均不引用此旧allocation。现行list_for_instance只补查尚存的CLOSED BUSINESS，排除CLOSED RECOVERY；恢复close入口见CLOSED也直接返回。**已证实持久终态与原生存活不一致，以及再次收拢路径遗漏这一类。** 最初为何写CLOSED仍未知，不将其泛化为全部Target泄漏。

该身份在无普通访问的50秒中Chrome子树约12.32%单核CPU、Supervisor总约16.59%；不能把整个身份CPU全归给这一个页。未实施任何关闭。本轮已足以区分正常热池/原页恢复义务、旧instance技术记录和实际失配资源，不需要扫描全部历史目录或精确拆原站JS。

### 12.3 capability_resume的业务合理性与当前有效义务

详证：[业务机制/期限/消费者/379对象分析](../artifacts/audits/message_bus_targeted_followup_20261206/findings-recovery-business.md)。本节重新审视机制本身，不预设全部历史恢复都必须保留。

#### 机制定义及关系

capability_resume是首次BODY遇site_recovery_pending/domain_cooldown后，**先落定真实失败/允许的部分结果、释放槽，再到期补正文**的内部工作类别。它于2026-11-01为替代每5秒无限WAIT_BODY而引入，不是Site修复器，也不是任意正文失败都自动无限重试。

| 机制 | 目的/触发 | 不能混同 |
|---|---|---|
| 首次BODY同轮重试 | 短暂网络/预算失败，有单轮执行预算和重试约束 | 不等于已落定首结果后的无限后台责任 |
| capability_resume | 明确能力/域名等待后重入同一文章 | 不表示Site已经改善，也不是“所有文章必须历史补齐” |
| 普通recheck | 可选定时再验证/发现静默修订，默认关闭 | 已FULL无新材料的继续重验证不能仅因cap标签变成必要工作 |
| content_update | 提供方/列表有实质材料变化 | 有独立新材料依据，应与单纯等待分开 |
| Site recovery | identity/purpose/站点访问能力的认证、挑战和验证 | 恢复generation是租约/probe CAS，不是文章价值或单调能力版本 |

当前后台按文章next_check到期每10秒取4个，仅要求source定义存在；不检查enabled、目标状态、FULL、已消费或有效义务。enqueue会重置同轮尝试/执行预算，没有独立恢复总年龄/次数上限。恢复成功/另一非能力结果、next_check为空、对象不再READY、source删除等才可能停止；**变老、已有FULL、当前全不相关、目标停用，不是现有停止条件。** 原函数临时库验证35天、零目标、FULL、disabled source仍可入队。

#### 实时准入的关键澄清

30分钟实时准入按**原捕获observed_at冻结**，Bus发布和Runtime接纳继续使用原context，服务于合法捕获后掉线重交。临时库验证35天前捕获时仅5分钟的EXACT新闻今天仍可eligible；去掉context才按墙钟过期。BY_DISTRIBUTION的10分钟期限只限制模型，过期正则仍可分发，不能套用到Massive或Google。

所以不能以文章当前超过30分钟/24小时直接删除所有待恢复。反过来，冻结准入也不证明数日后首次进Runtime必有交易价值：现状缺少独立的**仍值得持续履行的正文义务及其寿命**。若下一轮为已接纳但未首发对象增加墙钟期限，需要明确业务取舍，不能冒充现成过期规则或在精简时暗改召回。

#### 当前379对象的价值分类

北京时间17:50的有界集合：partial index取READY恢复项，cap2001实际379；同类FETCH_DUE/FETCHING cap1001实际0。按这些已知PK关联5122个目标，每SQL约6—19ms，不扫描文章历史或正文目录。375个首见已超过24小时、最老约20天；以下按真实消费者而非年龄分类。

| 对象类别 | N / 379 | 业务必要性 |
|---|---:|---|
| Bloomberg UNAVAILABLE且仍有启用目标NO_PUBLIC_BODY | 300 / 79.2% | 仍缺强制FULL，有首次召回可能；表上终态不等于已经充分判过相关性 |
| Google在不完整材料上IRRELEVANT | 3 / 0.8% | 新FULL可能改变判断，不可与FULL负判定混同 |
| 已PUBLISHED摘要 | 62 / 16.4% | 对应63个消息，当前无首次交付缺口；后续主要是内容/展示补全 |
| 已DEDUPLICATED | 8 / 2.1% | 无新首次目标缺口；与既有消息维护区分 |
| 已FULL、目标存储为IRRELEVANT | 6 / 1.6% | 90个目标词标签当前一致，不单凭标签证明已按最新词重算；即便欠本地重判，也不欠再次获取全文 |

7个无当前enabled/running目标的对象包含在已发/去重组，不另加总。63条已发raw均SUMMARY/UNAVAILABLE，Stream已全部被Runtime消费，相关任务60 SUCCEEDED、3 FAILED。ARTICLE_ONCE在已发布standard上不新增offset，不因内容补全自动重开这些任务。它们可能有未来人工阅读、手动重试或尚未消费消息时的补全价值，但不能将这些等同持续自动取网的核心首次消息义务。

对306个Bloomberg/5048目标，用实际标题摘要及当前规则做三值审查，body/all为UNKNOWN：**0篇可被安全证明全部不相关**，不能把空正文跑出的False作排除依据。10篇/13目标已有无需body的正规则证据，实际原准入13/13通过；但仍欠FULL质量、最终去重与发布检查，不承诺产生10条消息或交易。

因此当前能给出的设计边界是：**10/379（2.6%）已明确词相关且准入通过；303/379（79.9%）仍有首次分发/材料重判可能、不能安全整体排除；76/379（20.1%）没有当前缺正文造成的首次补全义务。** 这不是经济价值精确比例或删除清单。缺失正文所含信息无法通过扩大数据库扫描补出来；这一不确定性应保留，而不是保护所有历史补全或假定全部无用。

#### 能力状态与文章义务不能相互代替

BODY内存提示键为source+解析后host→retry_at，不含Site完整身份/目的/策略指纹，重启即失效；它只减少RPC，不定义对象价值。Site实际可用性受identity/profile、egress/IP、scope/strategy/session版本、purpose、认证、当前browser instance、24小时验证年龄及正文订阅证明约束。recovery.generation也因claim增加，不能当能力改善事件；当前没有Site恢复提交主动唤醒BODY文章的跨模块交接，仍靠逐文章到期探询。

**必要的是有效未交付消息的正文续作和真正恢复后的及时兑现，不是capability_resume这个标签、现行逐文章循环或无限期例外。** 已FULL且无新材料、已消费摘要的展示补全、无人消费的历史完整性不能自动与首次召回享有同等持续义务。应把“能力等待/改善”“文章仍有用”“正文材料改变”分开作为设计输入，本轮不选定新事件协议、队列或期限。

### 12.4 Massive负判定留存与真实边际成本

详证：[真实文章/负事实消费者/投影补查](../artifacts/audits/message_bus_targeted_followup_20261206/findings-massive-retention.md)。未再次验证文本规范化问题。选取已知PK的两篇GlobeNewswire、一篇PRNewswire FULL正文及实际当前监测词，各23个running目标，均为真实负样本；只在短命只读进程中计算，输出哈希、字节和计数，不导出全文，不调用发布或模型。

#### 配置、准备与匹配的实际分量

下表为三篇小正文的温热process_time，单位ms。首次完整规则集约260.6ms的冷准备另列，不混作常态。

| 来源/正文大小 | 1目标准备/匹配 | 5目标准备/匹配 | 23目标准备/匹配 | 23目标terms包装CPU |
|---|---:|---:|---:|---:|
| Globe 2925B | 0.64 / 3.40 | 4.16 / 12.20 | 20.64 / 45.85 | 15.13 |
| Globe 4477B | 0.99 / 6.68 | 2.82 / 15.75 | 12.79 / 60.52 | 9.61 |
| PR 5397B | 0.61 / 6.02 | 2.79 / 15.58 | 15.76 / 83.28 | 11.75 |

组内result只load/decode一次，温热source读取一次；每新增ticker仍有1 binding、1 terms revision、1 terms配置读取/解码及独立规则。23目标共70次配置类SQL；terms包装约占准备70—75%，包含SQL与模型解码，不能全称JSON成本。1→23目标的平均边际为准备约0.54—0.91ms、匹配约1.93—3.51ms/目标；它依赖文章、规则短路和缓存，不是无限线性扩容承诺。

当前词定义、绑定身份与版本的一致性有作用；相同版本反复读取/解码的具体方式可改变。不能再次建议已有的按文章共享、connection_scope或批量decision；三篇负样本也不代表正向去重/发布、长正文及真实并发锁竞争。

#### 从负判定到实际Read变更，而非只数mapper

在/tmp复制真实标量和相关DDL/CDC触发器，调用原decisions、Projector、ReadStore：23目标负判定共享一次Bus事务，CPU约2.97—3.73ms，每目标仍产生一个receipt/outbox，JSON合计约22.7—22.9KB；23条mapper记录的Read ingest约15.96—20.00ms。小隔离库不能估生产块写/锁等待，JSON字节也不是净增盘占。

**当前Read已经较瘦。** native:live_deliveries仅保留：standard_id、first_discovered_at、first_poll_due_at、consumable_at、initial_decision、first_publish_kind六字段，负对象约211B；state/terms/digest/lease/admission不在当前Read payload。完整行先进入上游receipt/JSON加载/映射，再被过滤，所以仍有交接成本，但不是全行逐事件永久投影。

| 原函数fixture阶段 | 源事件 | 实际Read current/history变化 | 仍支付的成本 |
|---|---:|---|---|
| 首次发现，initial_decision为空 | 23 | 23 current对象，无历史前像 | entity水位/checkpoint |
| 首次负判定，initial_decision变IRRELEVANT | 23 | 23次对象更新、23历史前像 | Read commit分配及水位 |
| 已负→PENDING→再次负，六字段不变 | 46 | 0新对象版本/历史，highwater不变 | 46次writer checkout、水位与checkpoint upsert |

同样，article mapper虽输出live_articles和article_body_results两条记录，Serving会过滤前者；恢复pending/READY两事件在fixture各形成一个body结果版本，不是四个物理对象写。前文6.4已直接改正；这不是新发布变好，而是本次追到真实消费者/过滤后的口径纠正。不能再把已有六字段选择、payload no-op当作尚未做的优化。

#### 必须保留的逐目标信息及寿命

| 需求 | 实际需要的信息 | 不需要自动继承的实现 |
|---|---|---|
| 防重复处理 | article/ticker/binding关联、当前终态及适用材料/版本边界；worker只取活动态 | 每次排程/旧租约完整历史、与正向同样的所有空模型字段 |
| 安全提交和再次激活 | 目标terms版本/CAS、原admission/首次时钟；正文物质变化重开负态 | 同一词配置逐目标复制/反复解码；不能假定所有词版本修改都会自动回放历史负判定 |
| 观测分母与时效 | 首次发现/轮询/结果/发布锚、initial_decision、质量及文章/ticker/source去重关系 | 上游整个工作状态包和所有诊断文案 |
| 历史阅读/协议 | 当前产品有rolling24h、ALL/历史日期和last代表；Read MVCC还受有效view/cursor pin约束 | 不能把30分钟协议历史GC当业务current退出，也不因此必须永久保存完整负行 |

补查明确：`refresh_decisions`当前仅自动重开CONFIG_INCOMPLETE/CANCELLED的限定集合，并不因词revision改变就重开所有IRRELEVANT/NO_PUBLIC_BODY；正文changed则可重开这些负态。来源接管的目标UPSERT还可能更新terms_revision标签而保留IRRELEVANT/NO_PUBLIC_BODY，因此标签等于当前版本不充分证明历史负态已重算。正向digest/词版本缓存及CAS也不等于负态全面自动失效。**不能以想象中的“所有配置变更都要回放全部负态”证明完整负历史永久必要。** 若以后要求扩大重判范围，应作为业务设计明示，不在本轮偷偷补上。

Bus当前没有独立按年龄退出全部live_deliveries的规则，canonical合并会搬迁目标；产品统计又有24h及ALL等消费者。因此没有“24小时后全部负记录可删”的依据。可以改变的是当前终态/必要原始时钟、统计/历史代表、交接/MVCC、可重建技术状态各自的表示与生命周期；不能删负分母改善成功率，也不能把协议修复需要当成永久保存整套工作行的理由。

### 12.5 本轮修正、剩余不确定性与证据

| 前轮容易被扩大解释的判断 | 本次定向结论 |
|---|---|
| page已持久便等于页游标已持久 | page先保输入与proof，游标只有finish才持久；硬崩溃可重取。原文事务表已修正 |
| 共享物理刷新必须逐binding复制完整事实 | 逻辑资格/版本/槽位映射必要，共同物理信息不必因此N份；成功详细raw及先raw后rollup不是消费者指定流程 |
| Site多层检查都相同或全都不可删 | 有具体不消费的通用提取；也有标题/权限输入不同导致结果不同的真实反例，须按语义界定 |
| 尚未找到真实生命周期失配 | 已有CLOSED RECOVERY仍原生存活的具体样本及再收拢缺口；不泛化总数，不推断全部CPU |
| 恢复义务必须全部永久保留 | 当前池存在核心首次缺FULL、部分材料重判、已消费摘要补全及FULL重验证等不同用途，76/379无当前首次正文缺口，不等同永久无新判断价值 |
| 每个article映射两条就是两倍Read实体写 | Serving过滤一条；负→负可no-op，首次业务事实变更与技术水位成本分别计量。原文6.4/7.3已修正 |
| 配置版本变化自动恢复所有负态 | 现行只自动恢复限定的配置不完整/取消集合；正文改变重判与词版本CAS是不同合同 |

四项设计输入已补至可决策程度：可以据消费者重新定义充分信息和义务边界，不必保护现行所有过程状态与历史留痕。剩余未知主要是：缺失正文最终是否相关/可取得FULL及金融价值；发布者检查共享在全站的等价范围；原生CLOSED页最初形成经过；不同文章/规则及长期热池的成本分布；未来义务/统计退出合同的明确选择。它们不适合用更大生产扫描追求假精确，也不妨碍已有证据进入全局架构设计。

新增四份专项说明及其脚本/JSON均链接在12.1—12.4；[本轮起点](../artifacts/audits/message_bus_targeted_followup_20261206/inventory.json)、[恢复池可复算分析](../artifacts/audits/message_bus_targeted_followup_20261206/recovery/population-analysis.json)保留时间与分母。未变更采集频率、消息范围、准入/质量、Runtime/交易行为，也未产出新schema、任务协议、最终TTL或具体修复方案。
