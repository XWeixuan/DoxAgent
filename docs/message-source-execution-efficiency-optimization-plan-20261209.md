# 消息源实际执行效率与剩余阻塞——优化修复执行方案

日期：2026-12-09。状态：**方案设计完成，尚未开发、修改生产配置或发布。**

本方案承接最近三轮调查，目标是降低真实内部首发延时、提高首次正文成功率和波峰吞吐。保留已上线的容量扩张、滚动补位、独立文章推进、正则编译复用和可靠交付架构。本轮直接减少实际执行工作量及失败，不重做全局调度平台。

## 1. 依据、当前版本与明确边界

依据：

- [剩余延时深入排查报告](message-source-residual-latency-deep-investigation-20261208.md)。
- [实际执行效率与剩余阻塞深入排查报告（含最后补查）](message-source-execution-efficiency-blocking-investigation-20261208.md)，特别是第12节。
- [补查证据摘要](diagnostics/message-source-turnover-supplement-20261208.json)。
- [本轮生产文件复核](diagnostics/message-source-execution-efficiency-plan-baseline-20261209.json)。

2026-12-09北京时间00:15:26（12-08 16:15:26 UTC）只读复核了5个角色、28份实际文件。此次没有重新扫描生产业务数据，没有发起源站、Reader、Chrome或模型请求。

00:28:08补充复核Site诊断/能力/验证及Projector映射后，共覆盖6个角色、34份文件；原5个角色的容器、镜像和启动信息未变。新增复核文件与本地对应实现一致，前述三处生产/本地差异单独保留在证据中。

| 角色 | 实际镜像标签提交 | 核查要点 |
|---|---|---|
| Collector | `5b9badee65fe` | 生产保留 `identity_control_busy` 的正常延期识别，本地对应两处缺少该增量。 |
| BODY | `5b9badee65fe` | 共享执行路径仍存在本方案针对的问题；`live_repository.py` 的发布准备分支落后当前Bus。 |
| Bus | `98b9287aa518` | 已有更完整的 `known_head` 快照/CAS保护，不得被BODY旧文件覆盖。 |
| Site Access | `6388219a05c1` | 所选运行时、Worker、Registry及清理文件与调查时一致。 |
| API | `07ca3964dda3` | 首次BODY仍按 request→result 计算，需要区分完整任务墙钟。 |
| Projector | `d3800056da18` | live_articles列白名单及文章BODY事实显式映射需要随新时钟更新，不能只加数据库列就认为前端可见。 |

本地HEAD `af8d9617cb03` 不是整体生产基底。开发从各角色当前文件及已发布增量整合，发布前再次获取实际镜像/Owner清单。不得把某个角色的整个旧源码目录覆盖到其他角色，也不得夹带并行Runtime、交易、Sweep、来源目录或用户W3/eval修改。

### 1.1 保持与调整的业务合同

| 保持不变 | 本轮明确调整 |
|---|---|
| 来源订阅、轮询周期、监测词、相关性适用范围及正则/JEV政策 | BODY准备、读/prepare容量；移除纯技术的独立计数提交 |
| 来源既有FULL门禁、摘要fallback、Runtime材料输入 | 普通无冷却瞬态失败默认等待5→1秒；正确区分执行失败和准入延期 |
| Canonical、跨来源/跨Ticker身份、内容更新、ARTICLE_ONCE、高级去重及发布原子性 | 通用BODY浏览器阶段默认及Newsfile显式阶段预算，见第7节 |
| 配置版本、租约/token/revision的结果栅栏；已捕获输入允许按原合同完成 | 高频成功BODY页按需驻留至10分钟，数量按身份并发上限取最多4 |
| 成功Spool耐久交接、异常接管、Site必要所有权/认证/冷却与未来能力恢复 | 非关键历史/诊断频率、无消费者的成功小时归约及可重复技术状态写入 |
| B=90秒累计实际执行、Tmax=180秒任务总墙钟；有限首次恢复等待 | 去掉访问前独立持久 `fetch_round`：崩溃极端情况下计数允许有限低估，见4.2 |

不恢复 `capability_resume`，不取消真实独立备用路线，不以提前截断访问或隐藏合法慢样本换取性能指标。

## 2. 改造后的执行链与容量

```text
Collector：正常进度/Capture耐久事务 → Bridge可靠接纳
          统计flush独立短批；历史GC低频、索引候选、短写、忙则让行

BODY：候选读 → 原子claim → 滚动物化（单作业内复用连接、点查）
      → 本地开始实际轮次 → HTTP/Chrome/Reader及合法fallback
      → 成功材料/结果准备与Spool → 原子commit_result → unlink
      延期/续约沿用已有事务携带计数、预算和时钟
      异常Spool恢复跳过本地活动任务，不与正常提交争同一结果

Site：Registry短读 → 准入/身份/所有权 → Worker实际访问
      → 本次文档就绪/访问证明 → 必要健康/能力状态转移 → 返回
      HTML计算离开父事件循环；纯诊断走既有有界队列

Bus：沿用独立文章推进、共享规则准备、批量负判定和正式发布事务
```

### 2.1 本轮采用的容量与周期

以下为开发默认及首发值，不要求各层数字相等。来源容量开关仍仅作用于消息采集角色，不修改Runtime资源配置。

| 项目 | 当前 | 本轮值 / 处理 |
|---|---:|---|
| BODY Hub | 64 | 保留64 |
| BODY滚动物化 | 8 | **16**；按空闲物化位及Hub空位领取，完成即补位 |
| BODY/Bus `StorageLane.prepare` | 8 | **16**，线程数与Semaphore一致 |
| BODY/Bus `StorageLane.read` | 4 | **8**，线程数与Semaphore一致 |
| StorageLane逻辑Writer | 1 | 保留1；固定1个执行线程与稳定连接，取消每次默认线程往返建连 |
| 普通HTTP、Collector HTTP及连接池 | 上轮已扩容 | 保留已验收值，包括Collector512、BODY普通HTTP32；不重新增加Publisher生命周期硬限制 |
| Source默认I/O执行器 | 32 | 保留32，不靠继续加线程解决维护锁 |
| Site Registry只读执行器 | 4 | 保留4；补齐旁路读取、移出HTML后再看真实排队，不机械扩大 |
| Site父进程HTML计算 | 事件循环同步 | 默认执行器 `to_thread`，最多**8**个同时计算；不借用site-read |
| BODY Anchor | 1 / 60秒 | 高频既有可复用身份 `min(4, identity.access.max_concurrency)` / **600秒空闲** |
| Collector统计flush | 与30秒维护耦合 | **30秒**，有变更才短批写 |
| Collector历史GC | 约30秒 | 基础**300秒**；满批且有积压时最多每**30秒**补一轮有界工作 |
| BODY Spool恢复 | 每秒，32项 | 启动立即一次；常态**5秒**，最多32项，跳过活动项 |
| BODY测试/接纳历史退出 | 60秒 | **300秒**；满批时30秒继续一小批，保留原14天/48小时界限 |
| Site历史Retention | 600秒、2000行、名义2秒 | 保留600秒基础周期；每短事务最多**128行/50ms SQL预算**，整轮最多2秒；满批未清完30秒后继续 |
| Site诊断事件 | 来一个就可能立即提交，最多64个 | 有首事件后合并最多**100ms或128个**，沿用2048有界队列，不延迟业务返回 |
| 普通瞬态失败默认回队 | 5秒 | **1秒**；有效Retry-After、域冷却、恢复等待保持原合同 |

prepare16与物化16提升低成本作业周转，Hub64仍约束总在途；任何准备任务均计入Hub，不允许领取64个后在16个槽前堆积。先消除历史扫描和独立技术提交，再按此容量验收。CPU或I/O竞争若上升，依据各槽实际工作/排队及端到端收益调整，不以占用越低越好为目标。

## 3. BODY点查、连接和材料准备（项目1、2、5）

### 3.1 共享正文：保留低成本复用，删除历史扫描

修改 `message_bus_v2/live.py::resolved_reuse/_job`，文章侧按主键查找：

```sql
SELECT a.result_ref,a.outcome,a.acquired_at,a.last_result_id
FROM live_articles a
WHERE a.article_key=coalesce(
  (SELECT o.article_key FROM live_origins o WHERE o.origin_key=?), ?)
  AND a.result_ref IS NOT NULL AND a.outcome IN ('FULL','SHORT_FULL');
```

唯一origin与文章主键在同一个语句快照中解析。不是先查alias后无条件使用可能过时的结果。保留原 `ArticleBodyResults.compatible`、语言、访问scope、受订阅证明约束的Bloomberg等检查；找到材料才加载相应文件，不为未命中读正文。

调查中现行查询中位95.6ms，点查对照约0.05–0.22ms，足以支持保留这一可选复用，无需新建缓存。开发检查 `EXPLAIN QUERY PLAN` 必须是文章PK及origin唯一索引SEARCH；不能因增加LIMIT就接受SCAN。

同步核对 `body_results.py::get/resolved_reuse`：已有 `idx_body_results_verified_url` 支持READY的最终URL、scope、language查找，继续利用该索引，不新增重复索引。`known_published_article` 的有限强身份/URL回退沿用已有索引和兼容校验，放在同一物化连接内，不能扩大成相似文章历史搜索或逐Ticker重复复用。其完整发布去重仍留在Bus发布路径。

`first_seen`及 `UNKNOWN_FIRST_SEEN` 的继承具有实际业务含义，保留 `adopt_first_seen` 条件语义；可把极少数继承更新并入后续已必需的defer/结果事务，Job立即使用继承后的内存值。重启时仍能由同一强身份材料重建；不得因取消可选下载复用而重置准入或模型窗口。

### 3.2 一个同步作业使用一个连接

`LiveQueue._job` 使用现有 `connection_scope`，将文章行、source版本、首目标Binding及正文索引等必要元数据读取放入该作业作用域，禁止各helper各自建立6–7个连接。

在Repository中扩展现有线程本地句柄复用能力：

- read执行器继续使用现有 `bus_read_only`，每个调用BEGIN/ROLLBACK，调用间不保留WAL快照。
- prepare线程中的同步物化使用线程本地只读句柄及借用scope；一般读保持autocommit，文件解码/HTML准备不跨数据库事务。确有多SQL同快照要求的短读单元显式用现有只读包装。
- 读出的行离开连接后才转交其他线程；不得把Connection、Cursor或延迟迭代器传给异步调用方。
- source继续利用现有 `_sources` 的版本缓存；一次必要版本读取后复用同版本模型，不新建TTL配置缓存。Binding仍按当前有效目标和冻结合同解析。
- 文件读取/解码、schema无关配置构造及结果编码放prepare；网络、fsync、Path遍历不放Writer。

`_connect` 的原有接口仍可供同步CLI和迁移使用；不要求整个Repository所有调用方迁到新模式。仅StorageLane线程在明确scope内借用稳定句柄，不允许连接通过ContextVar跨线程继承。

### 3.3 Writer稳定线程和连接

`storage_lane.py` 为现有逻辑Writer配置一个 `ThreadPoolExecutor(max_workers=1)`，通过现有 `_execute` 保留ContextVar、取消后排空及指标逻辑。在该线程中对相应Repository复用一个稳定读写连接；NORMAL、foreign_keys和busy_timeout在创建/模式切换时设置，不在每个回调重复初始化。

这是现有Writer的执行位置收敛，不增加第二个Writer、跨进程中央Writer或连接池。连接借用必须在每次回调finally确认rollback/清空scope，保留 `WriteAdmissionBusy` 在**没有提交事实前**释放逻辑槽、25ms退避的原行为。已经部分提交的复合函数不得整体重放。

关闭顺序：停止领取→排空活动作业/提交→在各实际执行器退出前关闭或退役其句柄→关闭执行器。已有SQLite换库/Owner交接的inode重开及存储维护保护保持，稳定连接不能继续指向旧库。仅在准确换库或句柄失效时重开，不增加高频inode探针。

共享调用方核查：`MessageBusV2Service` 创建StorageLane；BODY及Bus复用它；行业来源通过该服务访问。`control_io`、Runtime journal对 `WriteAdmissionBusy` 的使用继续有效，不改变其异常及事务合同。未经StorageLane的迁移、同步CLI保持原连接行为。

## 4. BODY最小事务链及计数取舍（项目3）

### 4.1 必须保留与直接删除

| 路径 | 本轮具体处理 |
|---|---|
| 候选查询 | 读执行器、当前索引；取key/revision及领取真正需要的少量字段，不反复hydration。 |
| claim | 保留一批条件更新事务；滚动最多领取16个实际物化空位。合并同一对象的mode/publisher/state/预算checkpoint读取；生产批次无test候选时跳过test_active/测试冷却查询。测试模式原有保护不取消。 |
| 物化 | 不新增事务；直接使用claim返回的必要标量及一次短读取，token/revision不匹配则不再执行。 |
| begin_fetch | **删除live_article热路径的独立UPDATE事务及StorageLane往返**，见4.2。 |
| prepare_result | 清理/编码/文件耐久放prepare；只读取确需对比的现有结果字段，不将正文解码移进写事务。 |
| commit_result | 保留一次原子提交：token/revision→Canonical/材料优先级→引用→READY/目标就绪→必要outbox。减少重复查询及no-op传播。 |
| defer | 仍为一次必要事务：释放claim、not_before、尝试信息、预算、计数同时落地；将initial_request等同对象更新合并到一个条件UPDATE。 |
| renew | 保持约20秒一次，仅活动长任务执行；同一UPDATE携带预算checkpoint及当前轮数，快速任务不增加心跳。 |
| outbox | 使用既有批量发送/确认接口；批次自然形成即发，不等待凑批。不要求正文提交等待Site确认。 |

正常新文章首次成功的DB热链为“claim→commit_result”，而不是“claim→begin_fetch→commit_result”。个别真实续约、Canonical预约或材料继承仍可产生有业务理由的事务，不以强行两笔为指标。

### 4.2 `fetch_round`改为执行时内存递增、已有事务顺带持久化

`content_enrichment/service.py` 在缓存/native/skip分支判断之后，真正将进入合法获取流程时对Job本地 `fetch_round += 1`，不额外访问数据库。保持当前“普通额外获取机会最多一轮”等正常重试政策；资源准入/有限能力等待不计实际获取轮次，按当前有效返回信息回退本轮计数。

轮数随defer、renew和commit_result持久化。它是技术尝试计数，不作为发布身份。最终提交仍校验有效token、input_revision和状态，不允许陈旧任务发布或覆盖更新材料。materialize携带实际lease_until；若开始执行时租约已过期或剩余不足以等到下一次既有续约，则先走一次已有renew CAS，失败即取消该任务。正常快速路径不做额外“再次证明仍有租约”查询。

**明确工程取舍：** 若进程在首次续约/延期/结果前崩溃，最后一轮计数可能未落地，接管时可能重复一次网络获取；不为精确计数新增耐久账本或预执行事务。已有Tmax不刷新；已有执行checkpoint/B恢复规则保持；发生多次崩溃也不得刷新总期限。这个取舍只允许重复获取，不允许重复正式发布或延长历史补全义务。

`begin_fetch`方法及仅为它服务的测试/分支删除；原字段仍供在途任务、统计及旧记录读取使用，不做全库重写。旧/冻结任务仍走原有有限入口，其 `start_enrichment_fetch` 若承载首次deadline等其他业务事实，不随live纯计数提交一起删除；仅在逐调用方证明语义等价后合并。

### 4.3 缩短关键区，保留真正原子性

结果准备在Writer外先构造编码值、artifact refs及必要字段。Writer内只做必要当前状态校验、关系变更和条件更新；失败不替换已有FULL、旧acquired不覆盖新材料、Canonical owner正在获取新版本时不被旧输入降级等现有规则原样保留。

已应用 `last_result_id` 的重入在短点查阶段即可识别，不再重复材料准备、Spool和CDC；最终Writer仍作必要幂等校验。不得用缓存命中替代发布事务内的版本/CAS。若合并自然同批outbox确认，只确认实际成功ID，不合并不同文章的结果成必须整批成功的事务。

Bus当前 `known_head` 保护比BODY镜像完整：包括匹配完成后的当前raw快照及 `data_json` CAS。共享文件整合时以该已发布保护为准，同时保留BODY其他增量。否则准备后Runtime更新raw证据可能被旧快照覆盖，这是本轮文件复核发现的发布整合风险，不是允许放宽去重/版本保护的理由。

## 5. Spool可靠恢复去重（项目4）

在既有Hub活动集合基础上，让LiveQueue可查询本地活动的 `(article_key, input_revision, token)`；从claim成功开始登记，覆盖物化、执行、Spool生成、Writer提交及unlink，直到其实际收尾才注销。集合为进程内信息，不持久化、不续期、不用于业务身份。

恢复规则：

1. 启动时、开始新领取之前，立即处理一批耐久Spool；之后每5秒至多检查32项，使用既有迭代器，空目录不持续重建账本。
2. 扫描遇到本地活动token直接跳过，保留文件，继续看其他条目；不能让前32个活动项永久遮住后面的孤儿项。
3. DB已应用同result_id：清理文件；input_revision已被合法替代：按现有失效结果规则退出；正常有活跃其他Owner租约时不抢提交。
4. 失去原Owner或租约过期的孤儿结果，用既有claim/租约接管取得当前token后应用；不因token变化丢弃同输入代次已成功的材料。启动接管及 `materialize(key)` 定点恢复仍优先于新下载。
5. 同进程恢复重放使用一个短暂的在途key集合去重，结束即移除；不建立新的恢复队列或协调服务。

正常提交失败/取消而未完成unlink的结果仍在磁盘；移除活动标记后由下一次恢复接管。取消不等于允许另一个恢复调用立即与仍在执行的不可取消提交并发：必须等实际Writer线程收尾后再注销。检验“提交前、提交后unlink前、换token、Canonical合并”四类崩溃点。

## 6. Collector历史治理服从正常采集（项目6）

修改 `collection_plane/lean_store.py::maintain/flush/connect` 及 `worker.py::_maintenance_loop`，不改变schema3的游标、分页、共享物理Work、force_refresh、新目标、Capture/ACK语义。

### 6.1 flush与GC拆开

保留已有单线程维护入口，30秒执行一次“有变化才flush”；历史GC单独检查300秒截止。无需新增第二套调度器。正常capture/finish中的关键状态和Inbox仍立即耐久，不改为等待flush。

flush把待写观察/小时值按seq快照，编码在Writer锁外；每次最多128个小时/观察更新，事务完成后仅清除同seq的缓存项，更新过的项留到下一批。空批不开写事务。未写完的统计继续后续短批；关闭时正常排空。状态快照、清除与并发更新受现有短锁保护，不能因为移出编码而丢统计或覆盖新进度。

### 6.2 候选选择与删除分离

补充三个有实际用途的引用索引：`collector_work(plan_id)`、`capture_inbox(plan_id)`、`collector_hour(plan_id)`；复用已有hour和input_seen时间索引。索引只一次安装，不每轮初始化。

GC先用只读连接选候选，在Writer锁外完成主要查找，设置约100ms SQL进度截止。Plan按现有rowid轻量keyset每轮最多检查256项，轮尾回绕；rowid仅作进程内扫描游标，不当成迁移/追加性水位。不需要为每个Plan持久化退休状态。

最终删除时重新确认Work、未ACK Inbox、保留Hour引用，且跳过内存待flush小时所引用Plan及在途旧计划引用；不要先删Plan再发现其仍被未落地统计或捕获使用。配置切换/disable与最终删除使用同一短Writer锁，防止“候选已无引用→新引用出现→误删”。

在途保护复用Worker现有活动Work集合及配置快照；不能从当前只存due/dispatched的 `_runs` 二元组凭空取得plan_id。无法确认某Work旧计划是否仍被使用时本轮暂不退该Work的候选，下一次自然空闲再检查，不为此新增逐轮耐久证明。

每次维护写锁使用非阻塞尝试，繁忙即保留候选下轮处理；事务内最多64行、SQL进度预算约20ms、SQLite busy等待不超过20ms。进度中断整笔rollback并归还锁，不能带着锁重复重试。进度handler设置/清理都在拥有该连接的锁内，不能误取消下一笔正常业务SQL。

72小时Hour、48小时input_seen的业务有效期保持；先处理过期Hour，再退无引用Plan。GC不调用重型health/states重建，不再把正常解析/无SQL工作送入等待维护RLock的32个共享I/O线程。

当前 `_prepare_capture` 的input_seen命中只看主键、没有48小时条件，实际失效依赖物理DELETE。因此降频时必须同时将逻辑有效性与物理清理解耦：主键集合查询增加 `observed_at>=本次48小时cutoff`，过期key重新合法接纳后在同一Capture事务UPSERT为新的observed_at，不能继续INSERT OR IGNORE留下旧时间后被GC立刻删掉。key构造、force_refresh和新增合法目标语义不变。这个调整落实原48小时口径，避免物理清理降频悄悄延长去重或产生重复输入。

### 6.3 清理能力与增长匹配

基础每300秒运行；每轮最多约1秒墙钟，由多个短事务构成，批间归还锁。若最后一批满额且仍有候选，30秒后再做一轮，空批回到300秒。只保存“本轮已删/是否满批”内存计数，不COUNT全历史。

验收观察至少跨一个正常生成周期：被保留引用的增长与可删积压分开。若积压上升，先增加每轮短批数量/缩短满批续跑间隔，不扩大单笔持锁时间，也不缩短48/72小时业务界限。物理压缩不属于本轮热路径优化，不在运行时自动VACUUM。

## 7. Chrome按业务文档就绪推进（项目7、8、9）

### 7.1 使用commit而非通用DOMContentLoaded屏障

对通用BODY导航使用 `goto(wait_until='commit')`，CRAWLER已有来源recipe保持原合同，不全局替换其就绪政策。保留现有重定向、跨站、状态码、认证及网络安全门禁。

commit后只采用**本次主框架导航提交的文档**：复用现有request/response观察，记录目标主框架文档的URL/导航代次；重用Anchor前的旧DOM、子框架、旧响应、状态仍未切换时不可作为本次正文。重定向使用真实同框架最终response，不能仅凭DOM正常伪造200或把bootstrap202直接改成成功。

对本次文档先做已有轻量识别及业务质量检查：已证明文章材料足够即返回，不再等待广告/无关脚本完成；不足则继续正常等待渲染、自动验证或原必要selector。最终仍由Site访问/订阅证明及BODY预期title/URL/语言/来源质量合同判定，不因早返回跳过文章身份检查。

采用一个局部等待循环，优先响应主文档变化，检查间隔250ms；重型质量检查只对变化后的候选DOM执行，长时间不变时最多每1秒一次。使用本次操作局部hash/引用去重，不持久化页面版本或建立缓存证明协议。到达FULL、明确拒绝、人工Challenge或预算结束即退出。

### 7.2 引导壳、selector与自动观察共用时间线

复用 `inspect_html` 的 `app_shell/render_required` 与现有验证识别器，区分：

- 当前为可继续自动推进的引导文档：直接进入既有自动观察，不先付一轮普通正文selector超时。
- 真实人工Challenge/认证/明确拒绝：沿原Owner现场交接，不能把它当成可重试网络错误。
- 已切换为目标文章但内容仍在渲染：原selector作为就绪提示，与业务材料检查共同推进；FULL已足够时不继续等“可见”事件。

上述是既有文档识别的执行分支，不新增持久站点状态机。AWS供应商仍未知时可以依据明确bootstrap文档形态进入自动观察，但不能将所有PARTIAL/空页都认定为Challenge，也不以初见202就终结任务。

`expand`及来源自定义正文处理仍按原语义执行，必要expand不能被通用FULL判定跳过。文档真正变化后旧Inspection作废；同一DOM可共享基础解析，但标题预期不同的BODY检查不能直接复用Site无标题质量结论。

### 7.3 阶段及观察预算

| 场景 | 本轮预算 |
|---|---|
| 总首次任务 | 保持B90 / Tmax180；入队、换路线、重启不刷新 |
| 通用唯一browser路线、未显式配置 | 默认30秒实际阶段预算 |
| 通用带独立fallback的browser路线、未显式配置 | 默认20秒，失败后仍按剩余总预算尝试独立路线 |
| Newsfile当前显式15秒browser阶段 | 明确调整为30秒，仅BODY访问阶段；等待对象/成功识别修复与该值一起上线 |
| 其他明确来源阶段配置 | 保留显式值，包括认证/特殊recipe；不把新默认当成强制最小值 |
| 自动观察 | 上限为该阶段实际剩余与既有automatic_wait_seconds之小者，取消固定15秒预扣 |

不得只改seeds使生产现有策略不生效。Newsfile只对当前预期revision中相同的 `browser_timeout_seconds=15` 作条件更新，保留其余参数、URL、身份及selector；发布前若已被其他任务改过，读取当前差异整合，不能用全量策略种子覆盖。

较长阶段用于保留真实自动转化机会，正常FULL仍立即返回。取消固定15秒预留后，RPC收尾和页面收拢单独处理；不要求每次任务先等够30秒，不把清理时间藏进“网络很快”。

### 7.4 区分本阶段到期与真实外部取消

将阶段 `asyncio.timeout_at` 放到拥有Page的内部执行区，**在Page的finally关闭之前**捕获自己创建的阶段超时。超时对象 `.expired()` 用于区分自己到期，不按异常名称猜测。

本阶段到期且B/Tmax尚有余量时，可用最多1秒做一次本次文档快照/已有快照的FULL抢救；不得重新导航、重新等待selector或再跑完整路线。只有本次主文档、合法状态/访问证明、身份及FULL检查均通过才返回。抢救耗时仍记入实际执行预算；没有总预算余量则不启动额外访问。

外部停止、撤权、Owner排空、父任务Tmax/B耗尽的取消不转成成功、不吞掉CancelledError，直接进入准确资源收拢并传播取消。不能在最外层 `except BaseException` 中把所有取消都当成Timeout抢救。

页面收拢沿用已有有界关闭、准确Target/Instance回收及pending_cleanup规则。只有物理执行结束或完成真实资源接管后才能释放对应许可；关闭卡死时使用已有准确实例收拢/重启路径并保留Profile，不假释放槽。清理不能被本阶段的同一超时立即再次打断，也不能无期限shield：沿现有Worker/RPC硬收尾期限升级，不新增永久悬挂任务。

## 8. Anchor、Worker与原生实例协同驻留（项目10）

本轮积极提高现有可复用的Barron’s、InvestorsHub、Newsfile高频BODY身份。仍是成功使用后保留、按需创建；不预建空Page，不扩散到所有Identity。

统一一个小的BODY驻留策略函数供 `runtime.py`、`fetch_anchors.py` 和 `worker_runtime.py` 使用：最多 `min(4, identity.access.max_concurrency)` 个闲置成功BODY页，最后成功归还后600秒到期。身份并发1就保留1页；忙页不计闲置池，也不因TTL在使用中关闭。

修改两个实际抵消路径：

- BODY `put(...limit=1)` 与 `_expire` 固定60秒改为上述值；冻结成功页维持现有机制，借用时解冻并正常访问本次URL。
- `_warm_public_body` 的60秒、publisher的180秒上限、`close_idle`及另一路managed清退中的相同上限，对**仍有有效BODY Anchor的这些身份**使用600秒；public_identity每次请求结束时的 `stop_identity` 也须识别真实保留页，不仅特判Newsfile。Worker、Driver及原生实例空闲退出不得早于最后有效Anchor的期限。

600秒后没有活动命令、有效其他Anchor或人工/Recovery现场时，按原策略退出。配置revision、出口、策略revision变化或Page损坏仍立即失效，保留Profile和登录态；4小时轮换、真实高内存异常退出及24小时临时现场硬期限继续有效。普通BODY驻留不能阻止这些必要收拢。

沿用现有Page/Instance实际容量；要创建新页但容量被无任务的闲置Anchor占用时，可先收拢最旧闲置BODY Anchor再分配，不能关闭正常列表页或使用中页面，也不能为保热页制造新准入活锁。这只是现有静态保留集合的退出顺序，不增加动态池或预测预热。

现场快照显示Site约5.25/10GiB、主机约9.25GiB可用，两个Managed Chrome子树PSS约240/314MiB；不是每个Anchor的边际内存。开发验收以实际新增驻留PSS、冷启动减少和首次成功率为准。若Site容器OOM而主机有余量且排除泄漏，可把容器上限从实际10GiB调整到12GiB；先记录OOM原因及驻留规模，不凭RSS相加推算，也不自动扩浏览器数。

## 9. Site HTML、Registry及结果返回（项目11、12、13）

### 9.1 HTML离开父事件循环并复用同一文档分析

`service.py::_attempt/verify_identity` 中的 `classify_response`、`validate_capture`、`validate_crawler_capture` 及其他重型HTML分析改为通过本地异步包装提交默认执行器，最多8个同时运行。使用已有 `asyncio.to_thread`，不新建解析平台或CPU进程服务，也不放入site-read4。排队计入实际墙钟，不能吞成零。

Site启动显式调用现有来源 `configure_loop()`，在容量开关开启时确保默认I/O执行器为32；不能让8个HTML作业占满一个隐式更小的默认池。HTML只占其中最多8个实际工作位，其余仍可完成Registry写入、文件及IPC外围工作；不把阻塞从主循环转移成所有默认线程等待解析。

先抽出同步纯分析函数：同一response、相同分析参数的一次处理内复用基础DOM/Inspection；`classify_response` 需要访问/Challenge结论，`validate_capture` 需要正文与订阅证明，BODY还需要预期文章标题/URL。允许共享基础解析结果，不共享参数不等价的最终判定。不要把lxml对象通过IPC或永久缓存传递。

`RuntimeResponse` 可增加仅进程内、非序列化的分析结果，或由 `_attempt` 局部变量传递；HTML/最终URL/状态/策略变更即失效。Worker内的轻量就绪判定与父Site访问证明不机械合并；删掉已无消费者的通用提取不能再次变成父进程重复全文提取。

超大文档仍遵守现有响应大小限制；临时分析任务受8个资格约束，不能一口气把数十份大HTML堆入线程池。取消后线程实际结束前保留分析资格，不把它们错误记成已释放的Chrome物理槽。

### 9.2 补齐Registry旁路读取

逐个修改异步路径中未通过 `registry_io` 的访问，重点是：

- `IdentityWorkerManager.ensure` 的scope/runtime/identity及现存Worker种类读取。
- `_read` 中ownership/recovery/Target核对及状态ACK。
- WorkerRuntimeFacade、runtime的Identity/Profile/Target读取；Profile人工会话核对。
- `service._event` 等直接同步事件写入；启动与退出中的必要Registry操作也须避免事件循环直接拿共享RLock。

不依赖函数名字自动猜出所有纯读：为 `current_challenge`、ownership只读组合等以现有 `read_scope` 明确包装，不能把 `get_or_create`、lazy provision或真正修改状态的函数塞进只读连接。一个同步只读组合内部复用同一scope，减少逐对象往返。

真实ownership校验+持久更新仍由现有Owner事务执行，ACK仅在事实已落地后发送；不能把它作为“非关键诊断”推迟。异步读取返回后写入使用现有generation/CAS重新确认，不能用旧快照覆盖新状态。等待的是单Identity任务，不在全局Condition/跨身份锁中await Registry。

### 9.3 取消无消费者的成功历史归约

当前源码中 `access_hourly_summaries` 只有Retention写入和测试断言，没有运行时查询、告警或调度消费者。**删除该逐事件JSON解码→逐小时UPSERT→删除原事件的归约链**，不为维持测试保留无用业务工作。

SUCCESS `ACCESS_RESULT` 仍按现有7天窗口保留，支持实际页面/性能诊断；到期按已有部分时间索引直接分批删除。失败诊断、body_outcomes及Target/Recovery等沿原有效期与所有权条件清理。停止写旧汇总表即可，后续低负载维护时退出存量，不在正常访问事务中DROP大表或全量重算。

每600秒基础Retention，满批则30秒后继续；每笔最多128行，所有阶段均用SQL进度预算50ms，整轮最多2秒，在事务前非阻塞尝试共享RLock，忙则让行。候选读取/JSON条件准备尽量在只读scope完成，最终短写重新核对真实引用及状态；成功事件直接delete不再有Python归约长锁。实际checkpoint、COMMIT I/O不声称能被progress-handler严格限制为50ms，验收单独看其耗时。

为Retention及诊断批次提供现有transaction的可选辅助模式：RLock非阻塞取得后，临时busy_timeout不超过20ms，finally恢复原值及progress handler；不能保留默认5000ms SQLite等待并一直占着共享Python锁。诊断写入繁忙时计数后退出，Retention保留候选下轮处理。核心所有权/认证写仍使用原可靠事务合同，不受这一best-effort行为影响。

不为了本次看到0.6/1.3秒锁而宣称其全是Retention；删除无用归约及隔离旁路读不依赖精确归属。若修复后仍捕获秒级核心写事务，再用有界原生慢操作日志定位，不预建持久事务追踪。

### 9.4 诊断与不变状态不阻塞结果

已有 `DiagnosticEvents` 的0.5秒是空队列等待，并非每0.5秒固定flush。改成有首项后最多100ms合并或满128即提交，空队列可长等唤醒。保持2048有界队列；溢出有计数并标明统计不完整，不阻塞采集，不伪造“没有事件等于成功”。停止时有界排空。

`_event`、failure_shape、solver diagnostic等纯技术证据统一经既有有界诊断通道处理，不在成功/失败返回前逐项await写库；事件结构复用现有AccessEvent，辅助形状归约放后台消费同一已捕获事件，不能另建第二本账。新增/恢复/人工Challenge、目标所有权、认证撤销、429冷却等不是诊断，仍同步必要事实后返回。

健康/能力按真实语义合并写，不能仅比较READY/FULL字符串就跳过：`last_browser_at`是晚到失败的并发栅栏，`checked_at`参与Failover的24小时证明有效性，这两类信息有实际业务消费者。

成功路径将 `mark_success`、必要的purpose拒绝解除及scope `record_capability` 对同一Runtime的修改合并到一次现有锁/CAS下的短事务；保留 `assigned_generation` 与 `assigned_browser_at` 的晚到结果防护。必须更新的并发栅栏仍立即耐久，删除的是重复读写完整Runtime的往返，不是栅栏本身。

同一fingerprint/实例/认证/合同下，BODY已经取得两个不同合格文章或订阅样本后不再每篇轮换样本hash；只供展示的last_url和重复检查时间至多30秒合并更新。新结果、冷启动证明、fingerprint/实例/认证变化、尚缺第二个样本、证明已过期或距24小时到期不足30秒时，立即在必要事务内写入。真实失败、冷却、HALF_OPEN、拒绝解除及人工状态保持原控制语义。重复“READY/FULL”不据此触发历史正文恢复任务。

Site结果关键路径变为：Worker完成→一次必要分析→必要访问状态转移/资源交接→返回。结果不等待failure_shape、历史统计、管理快照或诊断归档。不要只把它们异步化后仍让一个后台长事务卡住相同RLock。

## 10. 普通重试、错误分类及Reader预算（项目14、15）

### 10.1 普通重试1秒，真实延期与冷却保持

`service._retry_after` 无合法提示时默认1秒；有有效Retry-After时按其值及总期限处理，不先把提示强行夹到5秒。保留来源既有禁止额外重试分支、普通一次额外获取机会和独立fallback。

`site_budget_deferred` 只用于实际访问尚未开始的资源延期；`RECOVERY_PENDING`继续现有最多一次等待重试、15秒等待窗口。429/站点冷却、认证及访问限制不降为1秒，也不绕过访问保护。storage_unavailable继续存储故障恢复语义，不自动按普通网络瞬态1秒刷库。

已进入实际执行的 `browser_attempt_timeout` 在Site返回SERVICE_UNAVAILABLE/现有TRANSIENT_TRANSPORT及准确原因，Pipeline/Hub计入真实尝试与执行预算；不得继续发BUDGET_DEFERRED、减掉真实fetch_round或当作免费等待。准入未开始才保留retry提示并回队。

Site内部只重试真正瞬态传输/控制失败；已确认的文档仍在渲染由同一现场局部等待推进，不立即关闭重开导航。拒绝、认证、稳定非文章或不再有时间的阶段不重复两次；独立路线仍按原政策尝试，不引入跨任务历史失败预测缓存。

### 10.2 Google Reader真实消费阶段预算

将Google专用Reader与普通Reader的未显式阶段默认统一到**20秒**。这保留已观察到约18秒后FULL的正常机会；不采用旧10秒硬杀。现有明显有来源理由的更短设置（如4秒专用路径）在开发时单独列明并保留，不因通用修复覆盖；B90/Tmax180仍包住整个流程。

`GooglePublicAccess.read` 使用当前 `STAGE_CAP` 及总剩余期限计算**整次响应读取**的截止，不只设HTTPX每个read chunk的inactivity timeout。阶段计时在真实许可取得后启动，复用已有network_timeout/执行预算上下文；排队仍消耗Tmax。不得新建第二套“Reader总预算”时钟。

统一Pipeline传入的cap与Client实际timeout，去掉Google分支无条件把cap写回10秒的覆盖；响应完整接收与现有质量/标题判断保留。Reader返回后不能只凭HTTP200记FULL。20秒并不承诺远端18秒必成功，来源冷却和合法独立路线继续有效。

## 11. 时效统计：信息够用，不重建诊断账本（项目16）

### 11.1 指标定义及展示

| 指标 | 起止及分母 |
|---|---|
| 首次BODY完整墙钟（主显示） | 初始BODY任务建立→初次最终结果，包含领取、物化、所有正常尝试及定时回队；适用任务含成功/失败，NOT_APPLICABLE单列。 |
| 请求至初次结果（保留明细） | 现有initial_request_at→initial_result_at；不是首次BODY完整耗时，也不是纯网络，label明确。 |
| 首次领取等待 | 初始BODY任务建立→首次领取，缺任一时间则未知。 |
| 最早发现年龄至首发 | 现有最早合法发现→最早目标可消费，保留该事实，不因Canonical早发现很久就删除样本。 |
| 本次有效输入连续处理时长 | 实际促成本次首次发布材料/判定的输入处理起点→最早目标可消费；输入/材料来源可追溯且同代次才计算。 |
| BODY完成→Stream | 与发布采用材料同代次的结果落定→最早正式Stream；JEV和不适用任务分组。 |
| 首次获取成功率 | FULL/SHORT_FULL除以适用已落定任务；延期不当访问失败，未落定单列，NOT_APPLICABLE不伪装成功。 |

统计沿用滚动24小时及当前版本/切换后短窗并列；P50中位数、P95 nearest-rank，标样本n、失败/未知/未完成数。事件、文章和逐Ticker投递不混合计数。

### 11.2 最少字段及代次保护

优先使用现有first_task、first_fetch、initial_request/result、input_revision、input_ref、结果材料ref和交接时间。增加少量已有文章事实中的可空字段，而非新表：

- `initial_task_at`：初次BODY任务建立时冻结；后续输入、重试、content_update不覆盖。解决当前first_task_at可重置、与initial_result错代的问题。
- `initial_fetch_at`：同一初始任务首次claim时冻结；不能拿后续content_update重置后的first_fetch_at计算历史首次领取等待。
- `processing_started_at`、`processing_input_revision`：当前真正处理输入的起点及既有input_revision。当独立新输入确实替换当前处理材料时更新；重复发现、准入回队、词表变化、BODY重试不刷新。
- 首次发布准备把**实际采用**的processing二元组冻结进已有target/published事实payload；Canonical合并从被选材料携带，不取所有时间的min后冒充连续处理。

这些字段在已有accept/claim/commit/publication事务中顺带写入，沿既有CDC快照投影，不为计时单独UPDATE或发事件。不改变消息身份、hash或去重依据。发布时间仍是业务实际consumable_at，Projector时间不替代它。

具体映射同步修改 `v2_read/outbox.py` 对live_articles的列白名单/触发器字段及 `v2_read/projectors.py` 的 `native:article_body_results` 映射；正向target发布事实携带冻结的处理时钟。API修改 `article_samples.py`、`source_catalog.py`，Web修改 `frontend/v2/src/pages/source-catalog.tsx` 及对应测试。新字段触发器通过既有安装入口更新，不重置全库backfill位置，不重播历史CDC；旧对象缺字段保持unknown。

`_merge_initial` 的统计时钟以所选初始结果为一个相关联的task/claim/request/result元组继承，不能对各字段分别取min造成不存在的执行链。无法证明旧元组对应关系时将新增指标置unknown，保留原始时间事实；本次字段不参与租约、Tmax、准入或发布状态计算。

若首次发布由一个后来合法独立输入促成，保留原realtime等业务发布分类，同时在统计basis中标明 `new_input`；不得把两次输入间18分钟空档算成本次连续执行，也不得把原始发现年龄改成0。无法证明输入与采用材料的因果对应时连续处理指标为unknown，原始年龄仍显示。

历史只在现有行能证明同代次时计算：当前content_update、已合并且无法恢复材料归属、缺初始任务时钟的旧记录不推断补齐，不进行全历史文件扫描/CDC重播。旧行字段为空不影响采集、BODY或Runtime。

## 12. 数据结构、迁移与在途接管

本轮不替换Bus/Acquisition/Registry文件，不重建紧凑分发表，不做全库导出回灌。所有改动在现有schema及事务核心上进行。

| 对象 | 具体迁移/兼容方式 |
|---|---|
| Collector三个引用索引 | 在Owner授权的Collector短切换窗口创建；数据库规模以发布现场为准。先退出旧Collector Writer，避免CREATE INDEX与正常capture争锁；保留DB、Inbox、游标及正常流入口。失败保留旧库并恢复原角色。 |
| Bus初始/处理时钟可空字段 | 由现有schema安装入口一次加列；读端接受空值，不扫描历史回填。部署前用当前快照副本测试安装时间及旧版读取。 |
| BODY计数 | 继续读取原fetch_round、attempt及执行checkpoint，无批量重置；原due/lease/Tmax均保留。新进程接管沿原租约与Spool，不重新建任务。 |
| 活动Spool | 不清目录、不改原文件格式要求；新增可选计时键缺失时按旧逻辑恢复。先恢复已成功结果，再新下载。 |
| Site旧小时汇总 | 停止生成；旧表暂留但不再进入维护归约，低负载窗口有界退出或单独DROP。无需为发布先扫描旧行。 |
| Site诊断/健康 | 诊断允许少量丢失并显式计数；所有权、认证、冷却等核心状态不迁入best-effort队列。 |
| Anchor/Worker | 重启后按需重建内存集合，Profile/身份/原生实例策略保留；不要求迁移冻结Page对象。 |
| 新统计Read/API/Web | 新字段可空、旧客户端继续读已有字段；先生产者、后投影/读取、最后页面标签。无需available-v2或Runtime适配。 |

在途模型、交易、初始化和人工Challenge不为本轮清空。Site升级沿现有Owner精确排空与恢复流程，不批量杀所有Chrome；不能因复用政策变化改变正常列表页或重建登录态。

## 13. 开发单元、发布依赖和回退

| 批次 | 开发/验证范围 | 生产角色及依赖 |
|---|---|---|
| R1：BODY周转 | 点查、scope/稳定连接、移除begin_fetch、Spool活动排除、滚动物化16、read8/prepare16 | BODY及Bus共享Repository/StorageLane按当前基底分别构建。可先BODY后Bus，无新状态/消息协议；短停重启沿原租约。 |
| R2：Collector维护 | flush/GC解耦、索引、短批/忙则让行、容量不回退 | Collector独立发布；R1非硬前提，可独立验证，但不并行重启同角色。 |
| R3：Site有效执行 | 文档就绪/取消、HTML离开主循环、Registry旁路、无用归约退出、诊断合并、页驻留 | Site与BODY的阶段预算/错误分类配套。先支持新执行语义的Site，再BODY调用参数及Newsfile条件配置；中间兼容旧cap。 |
| R4：统计与Reader | Reader统一20及真实cap、时钟字段/投影/API/Web标签 | Reader可随R1或R3部署；统计生产者先于读端。Projector只更新实际需要的字段映射，Runtime不发布。 |

R3建议作为一个开发验收单元，避免只扩大阶段时间却未修文档失败和锁传播；可在该单元内部按真实代码依赖先后发布，不要求一次重启Collector/Bus/API/Runtime全栈。R1/2无需等R3、4完成才交付收益。

发布流程：核对实际Owner/镜像与并行任务→基于各角色已运行镜像构建窄覆盖→容器内导入、schema兼容、既有lean/native保护检查→Owner正常排空和替换→检查采集、未ACK、租约、Spool及Stream→真实短窗验收。仍在运行的X/SDK长连接按原授权维护方式处理，不宣称短切换天然零漏稿。

回退以**角色镜像与精确配置差异**为单位：

- 加列/索引保留，旧代码能读取；不回滚整库、不重放历史发布。
- 仅回退BODY/Bus代码时不批量清claim，不重建首次时钟；沿现有租约及Spool接管。
- 回退Site执行或驻留策略时，准确退出新建闲置BODY页，保留Profile及人工现场；Newsfile阶段参数仅撤销本次条件写入值，不能覆盖后续配置变更。
- 已取消的无消费者归约不要求为回退重新累计历史。若旧版自动恢复归约，回退窗口中禁用该旧维护入口或使用保留修复的回退镜像，不再让已知长扫描回归。
- 成功率下降、重复发布、材料串稿、核心进度不可恢复属于立即停相关批次/修复的条件；CPU/内存升高但吞吐、成功率和延时改善不单独判失败。

每个重要产品代码批次依AGENTS要求简要追加 `changelog`；本轮仅写方案，不记录成已实现或已上线。

## 14. 正确性测试与真实性能验收

### 14.1 必须通过的针对性测试

优先扩展已有测试：`test_source_latency_execution.py`、`test_bus_lean_handoffs.py`、`test_article_body_results.py`、`test_body_completion_receipts.py`、`test_body_child_cancellation.py`、`test_site_idle_registry_io.py`、`test_source_maintenance_refactor.py`、`test_site_strategy_lifecycle.py`，不为每个helper机械镜像实现。

| 场景 | 必须验证的结果 |
|---|---|
| 复用点查 | Canonical指向其他Owner、无alias、有/无FULL、scope/语言不同及受订阅证明约束均保持语义；文章侧EXPLAIN无SCAN；随历史扩大不线性退化。 |
| 连接/执行器 | 同一同步物化连接复用；不同线程/事件循环不共享活动Connection；取消后提交真实完成；BUSY退让、rollback及句柄重开均正确；无持事务等网络。 |
| 去掉begin_fetch | 普通成功无该事务；真实延期不多计轮数；正常额外尝试上限不变；崩溃边界可重复获取但不能重复发布、刷新Tmax或覆盖新代次。 |
| Spool | 正常活动提交与恢复不重入；前32项均活动时后面孤儿仍能推进；提交前/后崩溃、过期lease、换token、输入替代和Canonical合并可接管或合法退出。 |
| Collector GC | 构造报告相当及放大历史规模，正常capture不被扫描锁住；新Plan引用竞争、未ACK、待flush旧小时、force_refresh及新目标不漏；input_seen过期后重新接纳及UPSERT不被立即清掉；中断rollback后继续；无候选不开写事务。 |
| Chrome旧DOM | Anchor旧页已FULL、新URL尚未commit不得返回旧正文；重定向同框架证明、202→200真实响应、跨站/登录墙/错误文章仍受原门禁。 |
| Chrome有效就绪 | 延迟无关脚本阻止DOMContentLoaded但正文已FULL，应提前成功；app_shell正常转化保留机会；无变化文档不反复重解析；必要expand/自定义recipe不被绕过。 |
| 取消 | 自己阶段到期可一次合法抢救；真实外部取消不转成功；页面/线程卡死不假释放执行槽；准确收拢后可恢复，Profile不丢。 |
| Anchor驻留 | 4个成功并发页可复用；600秒三层生命周期一致；配置/出口变化立即失效；无预热、忙页不被TTL关闭、冷页分配不被闲置页占死。 |
| Site非阻塞 | Retention事务/慢同步分析运行时，其他Identity读、IPC与定时器继续；读scope不误承载写；所有权ACK在耐久更新之后。 |
| Site状态/诊断 | 无消费者归约删除后无运行查询失败；相同健康状态不写，真实冷却/认证/恢复转移仍立即生效；诊断溢出显式计数，不阻止合法结果。 |
| Reader/重试 | 完整响应18秒后正常FULL可完成；stage cap真实限制整次流读取；执行超时不被当准入；429提示、特殊冷却及独立fallback保留。 |
| 统计 | 首次成功、跨重试、先失败后新输入首发、content_update、Canonical合并、缓存复用及缺时间的样本分别正确，未知不记0、合法长尾不隐藏。 |

### 14.2 波峰与资源隔离测试

复用已有160/320文章×40目标基准，用同一真实材料/规则，增加普通HTTP快速成功波峰；网络用可控本地fixture，不向真实新闻站打压测。同时放入少量慢Chrome、真实形态失败、结果提交和辅助清理，测请求发出、领取、物化、结果提交与Stream。

比较当前生产文件版本与候选的同环境结果，必须开启既有CDC/Read交接，不通过关闭可靠性工作得到虚假吞吐。冷热文件缓存条件标明，至少重复3次报告分布；不把一个点查快数百倍写成整体吞吐快数百倍。

建议硬性工程验收线：

- 新文章常规成功路径删除每篇begin_fetch事务；物化正常不再6–7次建连；新稳定线程预热后每任务不再重复初始化PRAGMA。
- 复用查找采用索引，局部点查P95应在数ms级；不允许随历史行数增加明显线性增长。
- 同环境普通HTTP波峰领取P95较原版至少降低50%，Writer排队/总槽占用显著下降，不能只把延时转到物化/Spool提交。若未达标必须拆剩余责任，不以扩大Hub掩盖。
- Collector后台清理不得再导致32个I/O线程集体等待维护锁或正常轮询数秒停顿；短维护SQL能中断/继续且积压不过度增长。
- 业务覆盖/目标集合、身份、相关性和发布内容与对照一致；独立文章完成顺序允许不同，但没有新重复发布或旧材料覆盖。

这些是候选验收目标，不是假装已经测得的结果。真实站点耗时不同，不能把所有来源首发<5秒设成统一通过门槛。

### 14.3 生产自然验收

每批先15–30分钟短窗确认功能，再跨至少两个普通新闻自然波峰；最终建议约2小时观察，并覆盖一次Site基础Retention周期。若没有代表性波峰、Chrome或新稿，报告“功能通过、该业务收益待自然样本”，不能用隔离成功补造自然验收。

重点报告：

1. PR/BW/Globe等普通HTTP的任务→领取、首次BODY完整墙钟、实际访问、结果→Stream及有效输入→首发P50/P95/max、n与成功率。
2. BODY Writer操作次数、BEGIN busy/回退、槽排队及prepare/read排队；Hub/物化占用与实际HTTP同时执行数。使用既有聚合/慢日志和短时采样，不记录全量逐任务新账本。
3. Chrome首次Site尝试/文章初始结果两个成功率，冷/热页分组；FULL已可用到返回、导航/自动转化/收拢耗时；外层超时及重试转成功率。页面更快但FULL比例持续下降不能通过。
4. Site父循环延迟、Registry长事务、Worker失败→结果延时；诊断drop和队列深度。没有历史锁调用方也能通过前后自然分布检验整体收益。
5. Collector实际轮询间隔、Capture→接纳、未ACK积压、统计flush及GC实际删除量；Core游标、共享新目标、闭市及失败恢复行为。
6. 主机CPU、MemAvailable、容器内存/峰值/OOM、PSS和Chrome/Target数；10分钟驻留后应稳定，空闲超期应退出，不能出现逐小时单调增长且不释放。
7. Site停止、BODY取消或一次隔离故障恢复后无永久占槽；成功Spool最终退出、有效任务接管、Runtime输入与发布去重正确。不要通过制造生产交易/模型请求来测试该链。

对首发未匹配、特殊FULL门禁、历史值、未完成和未知分别说明；不追求重新恢复全天每次阶段明细。必要临时探针有明确时长/数量上限，验收后删除。

## 15. 本轮决策摘要

- **直接删除**：高频历史文章扫描、live访问前独立begin_fetch提交、活动成功Spool的重复恢复提交、无消费者的成功小时归约、正文已就绪后的无关生命周期等待及固定15秒观察预扣。
- **显著精简**：物化连接/执行器往返、Writer初始化、重复状态写、诊断与历史维护关键路径、失败后重复准备及错误延期分类。
- **合理增加投入**：物化16、prepare16、read8；有效BODY页最多4个/10分钟；通用唯一浏览器阶段30秒及Google Reader默认20秒，真实FULL仍立即返回。
- **继续保留**：上轮扩容和独立文章编排、原子claim/结果提交、成功Spool、必要续约与预算恢复、来源特殊业务合同、Canonical/版本/CAS、访问保护和Runtime输入。
- **新增复核纠正**：BODY与Bus共享文件存在已发布保护差异；诊断0.5秒不是批量flush周期；Site小时汇总没有实际消费者；公开身份请求结束的原生实例退出也会抵消Anchor驻留。均已纳入实施位置及回退约束。
- **补齐业务保护**：Collector input_seen的48小时逻辑有效性与物理清理解耦；保留Site晚到失败时间栅栏和24小时能力证明合同，通过合并事务减少成本，不能把这些时间字段当成纯展示跳过。

最终开发交付应附每批实际提交/镜像、数据与配置变化、测试和自然验收结果、未知样本边界及临时工具清理记录。当前文档是执行方案，不代表上述修复已实现或生产已通过验收。
