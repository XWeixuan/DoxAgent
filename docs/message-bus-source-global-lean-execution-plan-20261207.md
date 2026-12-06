# 消息总线与消息源全局精益架构优化执行方案（修订版）

修订日期：2026-12-07，北京时间；含开发前七项定向复核。状态：**完整设计，供审阅与下一轮开发；尚未实施业务代码、配置、迁移或生产发布。** 本文替代2026-12-06执行方案；保留此前勘察中已经闭合的事实，不延续被本轮审阅取消的设计。

## 1. 修订摘要与业务边界

### 1.1 主要修订

| 删除 | 调整 | 保留 |
|---|---|---|
| 3秒控制过期停采、2秒探针新鲜度续约门槛，以及由辅助核验故障推导出的停采资格 | 最后有效配置继续运行；已知变更及时执行，明确时间窗口本地到期；读失败独立恢复 | 启动必须有合法配置、实际暂停/撤权/停用、正式发布和交易原控制合同 |
| 三值相关性、正则安全分类/白名单、新的材料/规则未确认终态 | 仅共享文本准备、配置、执行与持久化；原字段匹配和异常处理不变 | 各来源相关性适用范围、any/all/none、JEV、特殊准入及现有FULL门禁 |
| available-v2、Runtime材料字段改造、摘要与body重新解释 | 原摘要fallback、BODY_MISSING、PIN、Buffer/Stream/冻结Case行为保持 | 正常正文质量、身份、全文指纹及既有Runtime输入 |
| Q/W限制、按来源设置首任务总预算、重新入队滑动deadline | 统一实际执行B=90秒、建立任务起全程Tmax=180秒；备用路线仍按合法顺序尝试 | 每站现有路线、认证/付费边界、各阶段Timeout和有限正常重试，受统一剩余预算约束 |
| Viewer心跳/续期体系、因缺活跃证据而无限保护临时页 | Challenge/登录/Recovery临时现场按原始形成时间24小时到期关闭 | 正常列表页、有效Anchor、浏览器数量/身份/正常使用策略 |
| Binding成为独立分发目标、Scope/Slot/target_id、统一材料代次及新终结枚举 | 沿现有文章×Ticker身份；待分派批、活动薄行与冷负事实分开，避免单目标更新重写整篇JSON | 原source/binding选择、Canonical合并、Hash、更新、首次发现及ARTICLE_ONCE |
| 128MiB活数据/10秒压缩限制、强制大规模P3联切 | 按库、容量和真实事务依赖分别实施；有界清理、可续建影子与最终短交接 | 输入/成功结果耐久交接、正式CDC/ACK/修复pin、旧冻结任务可靠恢复 |

本轮额外修正：Bus ACK的15秒并非所有消费者的统一权限TTL；Live主键实际是`(article_key,ticker)`；内容更新`update_hint`已经包含摘要且不含发布时间；文章初次获取未结束时更新列表不会重置首预算；`health()`依赖当前有效刷新而非历史明细；extra_relevance还有source专有文本视图及strict异常合同；Read存在两个解析入口且换代工具有停投影/长快照约束。上述差异已进入后续设计、迁移和验收。

### 1.2 唯一允许改变的业务合同

1. 取消首结果结束后的`capability_resume`及历史正文自动补全/recheck义务；不取消Site面向未来访问的恢复、合法新内容更新、首次正常尝试或已接纳消息交付。
2. 首BODY任务统一B=90秒、Tmax=180秒，固定起点，等待与备用路线按第6节执行。
3. 词表变化不唤醒**已终结**历史判定；尚未完成的正常任务仍按原配置修复、模型重试、控制和提交一致性规则处理。
4. 指定临时浏览器现场24小时硬生命周期，明确失效者及时退出；精确关闭失败时允许强制退出准确实例并立即按原策略恢复正常页；非关键明细/统计/历史展示可以退出或改变表示。

其他业务行为等价。**缺全文本身不新增全局门槛，但某源原有FULL要求仍有效**；Fly等规则即使可疑也不在本轮另改。不得把“保留相关性”扩大为所有by_ticker/by_search都匹配一遍。不得把新的存储格式、Hash或任务状态当成业务版本变化。

Corporate IR具体故障、源订阅范围、频率、路由、浏览器配比和身份调整均不在本轮。不得用关闭来源、跳旧消息、删未ACK输入或重复触发Runtime换性能。

### 1.3 开发前七项定向复核结论

| 项目 | 本轮实际调整 | 经复核保持 |
|---|---|---|
| Chrome清退/恢复（P0） | 精确关闭失败允许强制准确实例退出，保Profile并立即重建正常页；明确失效立即清退 | 正常身份/数量/站点策略、持久登录数据不变 |
| 存量迁移（P0） | 补齐旧checkpoint/逻辑成员、全部未ACK、活动BODY/Spool、分发分类转换、旧Writer退出与失败恢复细节 | 原ID、业务版本、准入/游标、状态及正式输出不重定义 |
| 紧凑表示效率 | 隔离试算后改为待分派批、热薄行、冷负事实分离；热单目标不重写整篇负JSON | 负明细/CDC减量、原文章×Ticker逻辑对象 |
| 新增订阅去重 | 写明force_refresh、已确认association及原目标范围入key的保留与测试 | 原Adapter/共享入口和新增合法目标语义，不新增历史重判 |
| BODY预算执行 | 禁止计时独立账本/频繁提交；补实际取消、共享Resolver无等待者回收及执行槽确认 | B=90秒、Tmax=180秒、合法路线/重试和原发布规则 |
| Bus空间回收 | 将SQLite工具+实测低负载窗口确立为默认；在线脏键只在必要性被证实时后备 | 不以大小/固定10秒限制回收；Acquisition可独立安排 |
| 在线复制一致性 | 追加白名单用受约束rowid，非随机PK；最终替换可变集合。Read完整保留范围并刷新所有token/pin变动 | 同代次/原路径、序号、内容引用和原TTL；不新造永久同步设施 |

## 2. 当前生产基线与证据

本轮于2026-12-07约01:12起重新读取各实际容器安装代码。工作区HEAD已为`4307ec3a1`且有其他修改；没有pull/reset或覆盖它们。**生产按角色镜像和安装文件确定，不能直接以本地HEAD或上轮镜像作为发布基线。**

| Owner | 本轮镜像前缀 | 本轮核对 |
|---|---|---|
| Collector | `3489c954c0ff` | 128个message_bus_v2文件，包括采集面、现有Adapter和新来源 |
| Bus | `01ef1ba37439` | message_bus_v2、初始化接纳、Control与闭市编排；补取ACK消费者 |
| BODY | `32138b899cb8` | content_enrichment、Live领取/结果及设置 |
| Site / Supervisor | `c90a077eb0d8` / `d55858c58d0d` | Site 66文件、Supervisor及Target准确关闭入口 |
| API / Scheduler | `2250ffdd84e6` / `ad598d0ac9bb` | 统计/Read消费者、压缩工具、Runtime输入及调度 |

[本轮安装文件SHA](../artifacts/designs/message_bus_lean_plan_revision_20261207/source-manifest.json)、[ACK消费者补核](../artifacts/designs/message_bus_lean_plan_revision_20261207/control-consumer-manifest.json)、[空间工具核验](../artifacts/designs/message_bus_lean_plan_revision_20261207/space-tools-manifest.json)、[Collector文本差异](../artifacts/designs/message_bus_lean_plan_revision_20261207/collector-semantic-diff.json)。Collector旧证据存在换行/BOM差异，按规范化文本比较有114个可比文件未变、10个改变，不能把全部字节差异误报成业务修改。最新来源/订阅/频率变化全部保持，不回退上轮快照。

此前[基础勘察](message-bus-source-foundation-survey-20261206.md)、[深入排查及定向补查](message-bus-source-deep-investigation-20261206.md)中的真实负载证据继续使用：Collector约0.74核/持续块写、Bus约95次控制短建连、Site库存重算、cap空转和逐目标负CDC等不再重新扫描生产根因。旧性能样本不冒充本轮新测量。

本轮仅做轻量文件/Schema元数据读取，没有打开全量采集或运行迁移。01:13的[存储元数据](../artifacts/designs/message_bus_lean_plan_revision_20261207/storage-metadata.json)：

| 库 | 主文件约GiB | freelist约GiB | WAL约MiB | 说明 |
|---|---:|---:|---:|---|
| Acquisition | 18.00 | 接近0 | 275 | raw仍占空间；不能假定已是小库 |
| Bus | 13.32 | 1.18 | 0 | 逻辑删后空间可复用，不等于已归还文件系统 |
| Read | 27.71 | 0.07 | 0 | 需要结合已退休对象/历史/pin退出 |
| Runtime（仅容量背景） | 37.37 | 8.56 | 216 | 本轮不清理/压缩它来挪空间 |

同盘剩余约18.48GiB，Acquisition/Bus/Read均`auto_vacuum=NONE`。这些是时点值，实施时重取；切勿直接开启incremental_vacuum并假设能够回收现文件。

另核验[Read入口与配置](../artifacts/designs/message_bus_lean_plan_revision_20261207/read-active.json)、[所有配置消费者](../artifacts/designs/message_bus_lean_plan_revision_20261207/read-storage-verified.json)、[真实inode](../artifacts/designs/message_bus_lean_plan_revision_20261207/read-inodes.json)：API用`active.json`，其他多个角色用`read/v2.sqlite3`符号链接，两者均指`serving-v4-20261018/v2.sqlite3`同一个inode。不是两份27.7GiB库，不能删除所谓“旧v2文件”凑空间，也不能只切API alias而遗留其他Writer。

开发前最后复核于约01:45再次检查角色镜像，并重读21个相关安装文件；20个与上一轮字节一致，补取的Read repository此前没有本地快照，不算代码变化。[本轮定向源码核验](../artifacts/designs/message_bus_lean_plan_final_review_20261207/source-verification.json)。本轮不重复全链勘察或生产数据扫描，JSON表示成本仅在本地临时SQLite做隔离试算。

## 3. 目标架构与事务合同

```mermaid
flowchart LR
    CFG[既有配置/控制] -->|变化读取；失败保留最后有效值| COL[Collector物理Work]
    CFG --> BUS[Bus变化接纳与独立心跳]
    COL -->|必要输入与安全进度| ACQ[(Acquisition当前状态/未ACK输入)]
    COL --> MET[直接累计轻量统计]
    ACQ -->|原capture_id可靠交接| IN[统一Live接纳核心]
    IN -->|Bus提交后ACK| ACQ
    IN --> BODY[首次BODY B90/T180]
    BODY <--> SITE[既有Site/身份/浏览器]
    BODY --> DIST[原相关性与来源规则；准备共享]
    DIST --> NEG[文章×Ticker紧凑事实]
    DIST --> PUB[原正式发布/Buffer事务]
    PUB --> STREAM[原Stream/Runtime输入]
    PUB --> READ[必要CDC/Read]
    MET --> API[有界统计API]
```

不新增事件总线、Redis、中央Writer、浏览器层级或Runtime协议。正常/闭市/手动/冻结入口共用处理实现，仍各自保留admission、时间范围、bootstrap/test、覆盖与收尾规则。

### 3.1 不变量

- 输入未耐久，不前移覆盖它的游标；Bus未原子接纳，不ACK Acquisition。Capture acceptance、正式消息唯一键和原offset语义保留。
- 真实网络、模型、HTML处理、文件fsync在写事务外；事务只做最新必要条件复核、CAS、写入和提交。跨库仍可重试交接，不伪造跨库原子事务。
- 最后有效采集配置不是凭证租约。辅助读失败不制造撤权；真实已知撤权不能被旧缓存抹掉。正式发布/交易仍用原权威合同。
- 新codec/hash仅是存储表示。保留`article_key/update_hint/stable_fields`、`input_revision/revision/body_digest`及原first_seen，不引入另一套业务材料代次。
- 分发目标仍按原逻辑对象处理。现代Live为文章×Ticker，不按Binding或发现来源多建独立目标；legacy在接管前保留其真实冻结对象及义务。
- 已结束首尝试不再后台补正文；基础设施写恢复、既有成功spool和合法首次/实质更新不因此丢失。相同工作重领不刷新B/T。

### 3.2 改动与共享模块边界

| 共享模块 | 改动位置 | 边界 |
|---|---|---|
| Repository / StorageLane | Bus Owner显式接线、短事务helper与特定读连接 | 通用`_connect`、外层TransactionRepository、Runtime调用方默认行为不改 |
| SharedContentExtractor / pipeline | BODY Hub显式传入本次预算，路线继续逻辑做针对性调整 | 初始化研究/CDECR独立任务预算、质量/权限及返回合同不随Hub改变 |
| relevance / extra_relevance / JEV | PreparedText和当前规则批量准备 | 两值语义、执行顺序、异常、适用范围和阈值不改 |
| NativeContent / spool / refs | 采用判定前置、共享准备、现有耐久交接 | 不改正式材料含义，不新增永久token平台或第二文件GC |
| SourceOutbox / Read | 不产生无消费者负过程CDC；退休显示字段 | 正式输出、source序号、ACK、修复gap、Case和交易事实不改 |
| schema / Runtime / PIN | 本轮不加新材料协议 | fallback、正文质量和BODY_MISSING、输入组织及冻结Case不改 |

## 4. A1—A7：Collector轻量重构

### 4.1 一份物理状态，一份目标关联

保留原物理分组：共享来源按source+unit，非共享按binding+unit；Benzinga原五Ticker批、不同query/endpoint/HEAD/TAIL/lane不能随意合并。限速、分相、请求并发、窗口、fallback与补漏逻辑不变。

Acquisition同库新结构使用schema=3（当前已是schema=2）。取消逐Binding State/Head/Checkpoint副本、DISPATCHED/完整cycle/physical proof持久历史；不取消真正执行状态与输入可靠性。

| 结构 | 最小内容 | 写入原则 |
|---|---|---|
| `collector_work` | work_id/source/unit、当前plan、唯一adapter_state、安全进度版本、必要retry/bootstrap；少量最近有效刷新/错误/健康标量 | 页安全进度、真实执行条件变化才关键提交；公共标量不再同时复制进JSON |
| `collector_plan` | 不可变物理工作参数/版本/有效期、周期/分相、原逻辑unit/group和Binding关联 | 真变更时写；原配置对象内存复用，不逐轮复制source定义 |
| `capture_inbox` | 原capture_id、work/plan、source、消息payload、admission/observed/poll_due、retry_at | 仅必要新输入；roster一份关联；ACK后退出，无ACCEPTED空payload历史 |
| `input_seen` | 精确input_key、首次提交时钟、既有可证重放边界 | 命中不更新时间/不写；不把词改/探测时间加进业务input identity |
| `first_seen` | 现有精确identity→原observed时钟 | 独立于短缓存；不按任意TTL把无日期旧消息当新稿 |
| `collector_hour` | work/plan/hour、少量请求/有效刷新/失败/时延累计、flush序号 | 内存直接累计、30秒dirty批；无raw→scan rollup→retire |

inbox需要全局ready与逐source公平选择两个小索引；work/seen用PK，桶用时间键。API从当前work+plan构造Binding视图，不要求写N份同义状态。进度先比较是否改变，变后只编码一次；不为比较digest又按Binding反复编码整份checkpoint。

### 4.2 页提交替代Start/Capture/Finish证明链

1. 请求前资格检查及inflight在内存，不写逐Binding Start。真实transport/parser验证仍执行，缓存观察/未取网不能算有效刷新。
2. `on_page`在事务外完成原过滤、身份、first_seen、input key和一次编码。默认按现有32消息块提交，大单条单独处理，不截断。
3. 多块页先持久前面消息块；最后一块与明确安全的page checkpoint同事务提交。中途硬退出保留旧安全游标，重取由精确输入/Bus acceptance抑重。
4. 无checkpoint回调只提交消息；adapter返回后才提交覆盖全部已耐久输入的最终进度。失败只合并adapter明确允许的恢复标量，不能把未确认页位置带入finally。
5. 有效空页/全已见页且执行状态未变：不产生关键业务写，只累计观测。分页、Retry-After、bootstrap结束、恢复游标确实改变时仍提交一份work状态。
6. 后续页失败不撤销先前安全页；旧plan结果不能覆盖新plan进度。已收到输入仍按原admission与控制合同交接，不因辅助配置读取失败丢弃。

保留FULL耐久等级及短`BEGIN IMMEDIATE`。Store使用受现有RLock保护的进程内写连接；读连接独立、操作后释放snapshot。不要改全局Repository连接；不建跨进程Writer。解析、内容文件操作、限速/网络等待不能持锁。

### 4.3 重启恢复按Adapter合同，不能用全局“只补一次”

取消的是纯统计的历史due槽追赶。调度一次恢复调用可能必须连续分页、补完整窗口或安排多轮TAIL，不能把调用次数当消息恢复上限。

| 原执行家族 | 必须恢复 | 禁止简化 |
|---|---|---|
| 普通API/RSS/列表 | 原provider游标、ETag/Last-Modified/seen、未完成窗口、bootstrap | 把重启时间直接当新游标或清空原seen |
| Yahoo/Google query与分页、IBKR SDK | 各query分支、pending timestamp、last_sdk_until仅窗口完整后推进 | HEAD一次后取消剩余页/时间片，或把无cp回调当完成 |
| HTTP/RSS race、Benzinga批、Bloomberg pending | 独立lane/分支、待补ID/token和原批范围 | winner成功即推进未交接loser；重启丢pending；扩大原批 |
| Defense/Technology/Corporate IR | endpoint HEAD/TAIL、recovery_url、oldest/page、retry和provider恢复状态 | 误把采集补漏当cap恢复删除；因技术version变化重置安全进度 |
| X/其他流式入口 | 原stream offset/消息幂等、重连/退避与缺口语义 | 伪造可回放offset或声称TCP断开必无损；迁移主动断流 |

`worker.refresh/acquire/recovery_checkpoint`及所有adapter返回值建立进度合同表：page可原子推进、仅result可推进、可保守重放validator、流式输入。计划/成员版本和游标兼容性分开。若provider根本不支持断线回放，重构不能创造保证；保留原连接/重连行为并明确其既有边界。

### 4.4 统计、健康与错误

统计改为work/plan小时直接累计，保留72小时，24个完整自然小时与当前临时桶分开；不冒充旧严格source逻辑轮次/30分钟精确cadence。成功空页仍是有效刷新；deferred、failed、late、未取网分开，不删除失败分母制造高覆盖。共享物理事实只写一次，显示展开按需做。

当前`AcquisitionStore.health()`读取required units、last_capture/target_due与interval，超过`max(90,3*interval)`判断stalled；`install health`在required全部stalled时非零退出。**它不是调度授权。** 新实现从work+原Binding/unit关联重建同等健康输入，保留近期有效刷新、周期、应执行资格及最后错误；不读取已删历史桶，也不以小时统计缺失停采。unknown/停止/失败仍区分，监控告警字段一起改。

30秒dirty flush使用绝对计数/seq防重复；健康与统计批合写，但必要消息/游标不等待。崩溃未flush的观测区间明确不完整，不假记0或成功；不为精确运营百分比恢复逐轮审计。当前错误只保留有用错误类/必要退避及一份有界诊断样本，相同长文不复制多处。

调用方一起更新：`observability.binding_states/window`、`source_rounds`、API `source_catalog/catalog_rounds/bus_dashboard/bus/news_timeliness`、`install.health`、`collection_override.status`、startup/migration、Read retired-poll检测。退休目录raw扫描及其四线程池；不以“新桶缺失”回退全历史查询。告警/健康消费者保留必要合同，非关键诊断API明确指标版本/不可用，不伪造旧精度。

### 4.5 交接与历史退出

CaptureBridge仍准备在事务外、Bus原子accept(capture_id)、再ACK。Bus保有执行所需冻结输入/上下文，不引用ACK后已删除的Acquisition行；不新建Bus Scope表。公平取source保留，空闲探测用ready索引，不扫描旧ACCEPTED历史。Bus acceptance退出必须晚于原队列已无重放可能，不能先删去重事实。

新Store启用后旧raw停止生成；不先修旧小时归约再重构。旧cycles/physical/unit_hours不回填成新指标，旧窗口明确legacy不完整。按PK/cutover高水位有界删除，行数/耗时/IO双预算、关键写优先，进度可续；不制造删除CDC。逻辑退役与物理归还分开报告，第10节负责真正回收。

### 4.6 新增订阅、force_refresh与输入去重

保留当前`worker.refresh`的两种不同标识：`roster=hash(sorted(binding_id))`决定共享work是否需要force_refresh；`add_payload`的消息input key则为`hash([source_id及test隔离, article_key, update_hint, sorted(实际目标Ticker)])`。不要把二者合并成“文章已经见过”标志，也不擅自把Binding版本或词revision加入业务input key。

- 关联集合改变时传递原`SharedPollContext.force_refresh`，使支持它的Adapter按原合同重新暴露必要的当前列表/已见项；不得因缓存正文、ETag、旧seen或相同文章Hash在Collector层吞掉新增合法目标。
- 只有原有效刷新/关联完成条件成立，才提交`association_roster`；开始请求不能先标完成。迁移时沿旧的已确认关联值，不直接填当前配置roster。新roster未完成或中途崩溃仍允许保守重刷，不产生新的历史重判义务。
- 相同文章与hint、目标从{A,B}变{A,B,C}时，原input key不同，完整冻结目标关联可交Bus；Bus继续原文章×Ticker选择/准入/去重，仅C是否形成合法新目标由原规则决定。不能在Collector按article_key做全局skip，也不能刷新无日期文章first_seen来“帮助”新订阅。
- Benzinga按每条原生Ticker匹配后的实际子集计算目标范围，不把整批目标广播给每篇；BY_SEARCH/非共享work保持各自query/Binding语义。共享物理入口不等于忽略逻辑目标关联。
- X的stream input key使用其原稳定post/edit-chain与实际Binding列表，账号规则变化只影响原有未来事件；不为了统一force_refresh伪造历史回放。其他无该能力的入口也只保留其原合同。
- 稳定roster的重复页仍按原input key抑制；仅词改不会制造新input identity或重开历史负判定。同Ticker仅换Binding上下文也不自动新增一个分发目标。

验收比较旧/新Adapter实际给出的消息集与Bridge目标集，至少覆盖新增Ticker、同Ticker配置变化、订阅移除再加入、相同文章跨多个共享入口、分页中断及旧缓存命中，不能只验证最终正例总数。

## 5. B1—B3：非阻塞控制、Heartbeat及Legacy统一

### 5.1 稳定态只做小探针，失败不撤权

Collector的`ConfigurationLoader.control/__call__`合为一份Owner加载结果；Bus接纳不每tick遍历全部revision/config/mirror/ACK。保留现有`bus_configuration`、Init active head及控制镜像语义，进程内当前配置/已安装指针只保存一份。

默认每秒轻探针保持原变更发现节奏；无变化只读连接内`data_version`和必要版本标量，有变化才读小投影/对应Ticker配置。每60秒分批对账，不整轮解码/安装稳定Ticker；对账与心跳不等待慢Candidate安装。只复用线程所属RO连接、每批短snapshot，不把data_version当跨连接全局版本。时间窗口、override.expires_at、semantic_day边界本地判断。

| 情况 | Collector/普通采集 | 接纳/发布/ACK |
|---|---|---|
| 启动无合法配置 | 先取得有效配置，不能凭空开放 | 未安装revision不得ACK ready |
| 已有合法配置、辅助读失败/超时/DB被锁 | 保留最后有效快照继续；独立退避恢复读，不删除desired/游标 | 旧已安装事实不因读失败变失效；新未知revision不伪装已安装 |
| 明确暂停/停用/撤权 | 及时应用已知事实；不能用旧快照覆盖它 | 原Control saga/事务permit生效 |
| 本地明确到期 | 本地按原窗口结束，不依赖读成功 | 不延长授权/override有效期 |
| 已知某配置变更但安装失败 | 原有效、未被撤销部分继续；变更影响部分按原版本/资格合同处理 | 只重试该变更；不ACK未完成安装、不影响无关Ticker |
| Owner停机/退出/被替换 | 原Owner停止，新Owner按原恢复 | 停止旧心跳；原进程/容器管理恢复，不靠辅助读失败推断进程已死 |

不加3秒、2秒或其他“最后读成功年龄”门槛。读异常只改变观测状态和重试，不改变业务授权。允许的最后有效快照沿用不绕过正式发布与交易的原权威事务，也不把实际数据库写失败伪装为已提交。

### 5.2 ACK消费者与传播范围

本轮实际`consumers.py/repository.py/activation_adapter.py/v2_control/*`反向审查如下：

| 事实 | 实际消费者/语义 | 修订设计 |
|---|---|---|
| `activation_worker_ack`的Bus revision | `current_revision_admitted`是与当前active指针匹配的已安装事实，不检查年龄；Runtime批量快照读取Bus revision | 不新增Bus探针2秒有效期，不以一次失败撤销这个事实 |
| Bus heartbeat年龄 | 初始化`bus.ready/runtime.ready`及切模式完成核验使用既有默认60秒等参数；原Bus `_admit_bus(max_age=15)`主要控制其续写频率 | 不把15秒包装为所有采集的权限TTL；保持各消费者原合同，不反向接到Collector gate |
| Runtime自己的ACK | `admit_runtime_revisions`批量路径检查Runtime自己的15秒freshness和原策略证明 | 本轮不改，不套用新的Bus缓存/心跳语义 |
| `v2_control_ack` | 控制操作实际完成回执 | 不用heartbeat代发，不因观测变新就宣告暂停/模式切换已完成 |
| health/config observed_at | 运维观察 | 不授予/收回采集或交易权限，不把observed_revision当applied_revision |

Bus专用heartbeat约5秒一次短Init批次，按已确认安装的revision条件更新；不先逐Ticker读ACK，不要求“刚成功探针”。批次按active指针CAS，已知撤权/头变化不续旧ready。Owner生命周期活性来自本进程实际运行/退出及现有循环，不以辅助DB读成功作为生存证据；本地loop可合并报告进展，不新增2秒硬门槛。心跳执行本身失败则回执自然变旧，初始化或切模式可以继续等待/按原超时处理，**不能因此停正在正常运行的Collector**。

辅助任务一次只保留一个在途实例；busy采用短timeout后让出，重试不排积压tick、不持Writer/permit等读成功。新建变更接纳与已知正常Ticker续约互不阻塞；停止/取消等待真实同步操作结束再关连接。不改通用consumer_heartbeat的Runtime分支。

### 5.3 剩余读成本与各Pump

Bus白名单纯读可由至多2个固定线程持RO连接，替代原Semaphore+`to_thread`提交；不是再包一层线程池。仍用原2 reader、2 prepare、1 admitted writer并发。限定Live deliveries/config读与Bus仓库纯读；Acquisition、RuntimeJournal、Site、Control外层事务不借这条连接。不改全局`_connect`，无游标/连接跨线程逃逸，取消时等实际线程完成。先减无变化核验，再评估这两线程实际CPU/RSS收益，不把为即将退休的旧pump建池当必要工作。

Bridge/Live保持实时发现上限；空队列做索引探测，不能通过加长消息发现周期冒充优化。Heartbeat、统计、maintenance错误不得await在采集主循环前置；单源/单Ticker失败不全局阻塞。对账、GC、管理显示与真实消息任务使用各自短预算，不占业务锁等待。

### 5.4 Legacy工作流统一，保留业务入口差异

目标：现代采集、闭市SOURCE_SWEEP、手动执行和恢复都使用统一prepare_input/accept、BODY结果、判定、正式发布核心；删除旧CaptureIntake/DistributionWorker/PollJournal常驻重复链。

- `BusOrchestration._source/_distribution_source/_live_distribution_source`保留各自冻结source/binding、CLOSED_SWEEP admission、时间窗口、分页cursor、部分覆盖/失败及暂停规则；共用的是处理实现，不能把补扫改成实时新消息。
- 先接纳页输入，再在原任务receipt推进cursor；中间崩溃重交由稳定task/page/input键抑重，不用重试时钟生成新identity。
- 旧`distribution_run_id`、PollJournal capture、future due/未过期lease、L2_WAIT/JEV continuation先完成或幂等接管到等价对象。冻结词配置/定义仍按原合同，不能一律换当前词。
- 合法JEV/extra relevance、分块正结果回调和成功下载不丢。旧handler在义务未接管前可按需运行；不是把所有旧任务标EXPIRED/FAILED来清零。
- 新入口不再生成旧工作，跨正常停启确认无遗漏后立即删除旧pump和临时guard；仅有真实冻结引用时留最小解码适配，不长期双pipeline/30秒兼容守护。

## 6. D1—D6：退役cap，统一首BODY预算，保留发布与Runtime合同

### 6.1 明确删除和保留

删除Hub历史recheck pump、`LiveQueue.checks/check_candidates/enqueue_checks`、cap work_kind领取、`_capability_waits`、next_check/check_pending/check_seq驱动的历史补正文、相关计数/无变化CDC。旧接口不能转为另一个后台恢复队列。

Site自身为未来请求修复身份/挑战/会话的Recovery保留。新文章、原有真实内容更新、原生正文升级、合法独立新发现及Canonical处理是否形成正常首任务，继续由**现有业务代码**决定；不新建全局“文章永远FINAL”规则阻断这些入口。

已有首结果后不自动补全。存量cap/recheck终结其技术义务，不批量重判/补发旧NO_PUBLIC_BODY；正式消息/缓冲/Runtime已接纳工作继续。真正未结束的首次和内容更新按原身份迁移，成功spool仍可提交。

### 6.2 统一B=90、Tmax=180的定义

| 字段 | 定义 |
|---|---|
| `first_task_at` | 现有业务首次建立该下载义务时持久记录；不是第一次抢到slot、每次重领或部署时间 |
| `wall_deadline_at` | 固定`first_task_at+180s`，包含首次排队、Resolver、执行、延后/退避、Site/Hub等待及重启停机 |
| `execution_spent_ms` | 本义务累计实际执行时间，上限90000；Resolver、HTTP、浏览器/Reader及实际提取阶段均计入；明确排队/permit/重试等待不计 |
| 活动token/已有lease | 沿原claim/CAS，防旧结果覆盖；不是新增统一业务状态机 |

**不是90+180，也没有Q/W额外限制。** 每次重新入队先看剩余wall和execution；预算一旦用尽，不新取网，用当时结果走原finalize/发布规则。成功、明确无合法后路时立即结束，不主动等满期限。纯数据库/文件提交失败不伪造成BODY失败：已得结果按原耐久交接重试，不再取网，也不因交付重试刷新预算。

执行计时用同进程monotonic分段，持久累计值；跨重启用持久UTC绝对wall deadline。嵌套Resolver/pipeline/Site span不重复收费；并行内层等待以本次执行段计时，不把同一段多层累加。不能仅因最后reason是budget_deferred就把此前真实HTTP/浏览器时间全部扣掉。发生取消/异常也计已执行部分，不以换route/fetch_round/input_revision清零。

进程硬退出的未落账执行不能免费重来：利用现有claim/阶段结果记录本阶段**实际取得permit后的执行开始、阶段cap及已知累计**。恢复时有完成证据按实耗结算；确实进入执行但丢失回执的阶段只按该阶段未确认执行上界保守结算，诊断单列，不把一次领取直接当已耗90秒，不把排队当执行。硬崩溃无法还原精确毫秒，这一小范围不确定性必须在故障验收中报告；不能借此新增正常任务终结政策。只合并必要领取/结果写，不逐毫秒写journal，wall期限始终从原t0算。

计时实现限于任务内monotonic累计和一个绝对deadline timer；上述持久字段合入**原任务创建、claim、已有续租、结果/正常重排事务**。不为每个phase开始/结束新增独立提交，不提高续租频率，不建执行账本表。已有续租可以顺带采样正在执行的阶段；崩溃不确定段只作有证据边界的保守结算，不能为了追溯精确耗时把常态写量放大。B/T真实上限与取消能力由调用timeout/Owner共同落实，不靠持续数据库轮询来计时。

### 6.3 Timeout、Resolver、备用路线及重试

当前pipeline最多3跳、每跳最多2条可执行路线，`Site.resolve`及身份/付费限制决定允许的access_order。当前stage timeout如HTTP5秒、browser/reader8秒、单browser可20秒及站点覆盖值仍作**单阶段上限**；统一预算不扩大路线、并发或站点timeout。之前按来源20/35/180的**任务执行总预算**统一替换为90，不再Google额外加一份Resolver预算。

执行阶段可用时间为`min(原阶段cap,剩余B,剩余Tmax)`。排队/permit等待只受剩余Tmax约束，不能把整个带排队RPC一律用剩余B包住，错误吃掉实际执行预算。Hub和Site预算入口传递剩余wall/执行上界，在获得permit后才执行并返回小量已有阶段timing；若需要补充内部`queue_wait_ms/execution_ms`，只增加调用诊断标量，不改Runtime材料协议。传输丢回执时不能把未知执行记0，wall照常生效。

Google wrapper解析仍走既有缓存、域名限制和解析路由；实际Resolver执行计B，slot等待计Tmax。其原20秒Resolver stage上限也被剩余B/T约束，不是统一90之外再加20。跳转不能刷新t0；已解析缓存不支付虚构执行时间。

`pipeline`当前在`site_budget_deferred/site_recovery_pending/storage_unavailable`后会提前break，Hub又可能重排历史等待。修订为：

1. 明确当前路线失败或暂不可用后，检查**原策略中尚未尝试且仍合法**的后续路线，预算有余立即尝试；RECOVERY_PENDING不自动结束整个首尝试。
2. 所有候选都需同一受限身份/同一不可用Site能力时，不绕过认证/付费/身份约束去Public/Reader。不能为了跑fallback擅自增加候选或绕过Recovery隔离。
3. 后续路线合法且独立时继续；当前暂态全局资源不足则按原合理退避释放slot，仍属同一次首任务。没有合法后路、确定非文章/身份错配等按原终结规则立即结束。
4. 正常有限瞬时重试保留；Retry-After不得提前绕过。若下一次允许时刻已越固定期限，不睡到以后建新任务，而按原最终结果结束本次。
5. Site未来恢复可以帮助预算内尚未结束的本次尝试；不唤醒已有首结果的历史文章。

旧任务迁移保留其可信建立时间、已耗执行量、lease和成功准备结果；不能以release时刻统一重置。t0优先来自该义务的ready_since/任务created_at/当前内容更新的建立记录；**不能把文章最初first_seen直接当后来content_update任务的建立时刻**。少量遗留活动对象若缺可信t0，需核对其现存输入/领取记录后迁移，不批量用上线now续命，也不以旧文章年龄批量判过期。当前`accept`的pending_first分支保持原首预算这一行为继续保留。Canonical合并沿原赢家/已有结果规则接管，活动任务不能借换article key重领整份预算；不同原本合法的新业务也不能被新增的“全Canonical永久预算”合并掉。

#### 6.3.1 到期必须停止真实执行，不能仅修改状态

当前`_process_guarded`在finally会cancel后gather，Google共享Resolver用shield，Site `_roundtrip`已有“按command_id取消→等1秒回执→必要时retire Worker”的路径；这些都要纳入同一到期收尾，不能假设取消Python await就已停网/停浏览器。

| 执行对象 | 到期收尾与完成证据 |
|---|---|
| HTTP/Reader/curl及其子进程 | 取消该请求、关闭响应流/传输，回收准确子进程并wait；不能只取消外层Future留下SDK阻塞 |
| 共享Google Resolver | 每个调用者退出自己的等待；现有flight记录增加小量waiter计数，最后一个等待者离开时取消无消费者的排队/解析。还有合法等待者则保留共享任务，不误伤其他文章；真实执行仍有原stage cap。清理只删除同一flight对象，迟到cancel/callback不能删掉同key新建的flight |
| Site/Playwright命令 | 传递原command_id取消并等原回执；复用worker_manager现有取消/retire/准确Node终止，释放Page/permit/operation gate。卡死原生Chrome按§9.3准确实例强制恢复，不永久占槽 |
| 纯同步第三方调用 | 有正常可中断timeout的沿用；确证会卡死、线程无法取消的调用用已有可终止执行边界，确无现成边界时仅对该调用按需子进程隔离。不普遍新增常驻池，也不把to_thread外套timeout当成硬终止 |
| 成功结果已准备、仅提交受阻 | 走已有Spool/COMMIT_DUE，不再取网；确认取网Owner结束后释放正文执行槽，必要存储重放留现提交路径，不新建结果队列 |

超时先停止新取网并发出取消；使用有界`asyncio.wait`观察收尾，而不是无界gather/会等待取消完成的wait_for。正常取消未完成就升级关闭**本次准确Owner**，随后确认native任务/子进程退出、slot/semaphore/lease及pending future释放，再宣告收尾完成。先取消准确请求/页面/Worker；只有原生实例确实不可操作才走§9.3，不能把普通请求deadline变成常态重启所有浏览器的策略。旧token迟到结果不能覆盖新claim，已有成功spool不能随取消删除。不得在旧执行仍跑时重开同一任务并占第二个槽。

不要求内核不可中断I/O或不可杀进程也在180秒精确消失；确有此类故障应隔离准确Owner并告警，不能伪造已释放或不断派生新进程。正常超时应在原有取消/终止宽限内实际回收，验收同时检查Hub活动数、Resolver waiter、Worker命令、native PID/Page和执行槽，不能只看业务行过期。

### 6.4 发布、相关性入口及下游完全沿原行为

保留`_complete_body_required/_complete_body_verified`、源manifest和`_finalize`中的原特殊规则。没有某源FULL门禁时，首次失败使用原可得材料和fallback继续；有门禁时仍按原规则形成NO_PUBLIC_BODY等结果，不强行放行、不新增历史恢复。Fly等单源治理另议。

保持`prepare_raw_message`、`RawMessageInput.fallback_body`、`_standardize`当前摘要→body路径；不修改`content_hash_for`来另加一套摘要/材料版本。Runtime `SourceMessageSnapshot/from_stream_item`、headers/buffer编译、`message_pin` title/body复制、FULL/LIGHTWEIGHT两分支BODY_MISSING、W1/W2/W3输入renderer和冻结Case照旧。现有内容证据仍区分真实正文/摘要用于高级去重；不能把保留fallback误写成摘要可作FULL指纹。

本轮不发布available-v2，不给Runtime增summary/coverage协议，不重算旧Case/PIN，不增加模型前置取网或等待。共享extractor本身的质量/身份合同不变，初始化研究/CDECR仍用自己的独立任务合同。

### 6.5 文件与结果耐久

先判断结果是否会被采用，再物化。失败且最终只沿用原input/result时，不重复put/压缩/fsync、写一份随后丢弃的Spool或失败正文版本。必要首结果/计时/终结仍短写一次。

保留有效下载结果的现有durable spool、NativeContent、artifact/ref与幂等提交；复用现有owner token/claim及准备目录，不建新永久token表。新文件先私有准备→原spool耐久→必要refs/结果CAS→正式引用；阶段失败可重放同一准备结果，不重抓网站。引用/文件正常确认后退出，GC只删无正式/在途/spool引用的对象，不以年龄直接unlink共享hash。

旧cap专属未提交Spool不再发布；正常首次/真实更新的成功Spool保留；已提交重复项只删重复准备。历史未登记孤儿用有界清单另收，不在切换时扫整个native-files。

## 7. E1—E4：业务等价的分发精简

### 7.1 相关性只优化实现

保留当前`LiveDeliveryWorker.process/publish/classify`路由：by_distribution、massive_distribution及Google等原特殊联合判定按原条件进入；一般by_ticker/by_search不会因本轮新增相关性门槛。保留extra_relevance、非Massive JEV及模型分块/阈值/重试；Massive仍regex-only。

`relevance._match/match_rules`现为两值。缺字段仍`_normalize(None) -> ''`；NFC/空白、大小写、literal/whole_word、任意regex、原title/summary/body及`all`按原顺序以换行连接、language→en fallback、group any/all/none及短路顺序均保持。原regex错误/20ms timeout返回False（strict则raise）的行为保持，不改成新业务终态。

一个文章处理批构造`PreparedText`：按实际引用field惰性规范化各一次，仅需要all时组合一次；以后每term直接取同一文本。PreparedText必须来自**该既有入口原本使用的message**，不能把发布fallback文本反灌成另一种匹配字段。完整/缺BODY、任意复杂regex都用同一引擎，不分类、不白名单、不引入UNKNOWN。

`extra_allows`另有HuggingNews、TechNews、Tom's、Quantum等source专有尾文裁剪，而且用`strict=True`让错误/timeout进入原交付重试，不能像基础L2返回False。其缓存key必须包含实际文本视图/裁剪参数；只在等价视图内共享准备，不能把二层裁剪污染一层regex/JEV或正式消息。所谓“每field一次”指同一文章批同一匹配视图，不强行合并语义不同的视图。

配置一次批量读当前revision/source/binding，当前对象按版本复用；旧对象仅被正常在途局部引用，不永久存负判定词快照。保留共享词表及真实旧revision消费者；不因负过程瘦身直接替换`ticker_monitoring_term_revisions`。当前编辑CAS、冻结定义、旧SWEEP按版读取在接管前保持。

### 7.2 独立目标及更新身份以当前实现为准

| 场景 | 当前实际规则 | 新表示要求 |
|---|---|---|
| 同Ticker多个Binding/来源发现同一文章 | Live PK为article_key+ticker，selected source/binding按`accept ON CONFLICT`条件移交，并非N个Binding各判一次 | 字典key用Ticker；Binding是当前执行上下文，不是target_id |
| source移交 | raw_id为空、来源不同，且direct或旧binding停用等条件才按原CASE处理；部分终态不因移交重开 | 原条件/优先序完整抽成共享reducer，不笼统“新binding=新义务” |
| Binding/词版本变化 | 活动提交有CAS；历史IRRELEVANT本来不普遍重开 | binding.version/source.version/词revision不变成文章或目标新身份 |
| 新订阅/暂停恢复 | 当前accept和控制恢复处理原合法新目标/在途；已有目标按原state | 只加入原本会加入的Ticker，保留first_seen/admission；不向历史全量扫描，不全局终结pause |
| 多来源Canonical合并 | `reserve_resolved`按ticker INSERT OR IGNORE到目标、原目标优先；`_merge_initial`补最早锚、source标MERGED并转alias | 不“合并所有Binding结果”；保持目标优先、alias、先后顺序与控制检查 |
| 内容更新 | `update_hint`用原stable_fields，包含有效summary/body/title/provider version，排除发布时间/locator；IBKR flash/native有专门分支 | 不重定义“只有title/body更新”、不另造material_generation，不因codec变化重开 |
| 首次时间/ARTICLE_ONCE | 原first_seen/initial锚及logical版本、Stream唯一键 | 重见/新词/重启不刷新准入，正文或版本变化不重复触发已消费文章 |

这里不直接重写业务reducer。开发先将原SQL/分支转换为纯输入→逻辑行变化函数，并用原Repository在临时库作逐场景对照；确认等价后换存储。不能从新Schema反推应有语义。

### 7.3 目标存储：待分派批、活动薄行与冷负事实分离

不再强制所有目标终态/活动状态挤在一篇JSON中。采用同库小幅分工，业务key仍是原article_key×Ticker，不增加Scope/Slot：

| 表/表示 | 保存内容 | 主要写模式与索引 |
|---|---|---|
| `live_dispatch_batches`（可复用等价批次容器） | article_key PK、尚未分派的最小目标关联、共享contexts、row_version、可空ready_at | BODY待完成时一份roster，不铺N条WAIT_BODY；可执行批次按非空ready_at索引取，处理完退出 |
| `live_deliveries` | 已发布/缓冲目标，以及确实需要逐目标正常重试、配置修复、JEV/lease的薄工作行 | 保留原PK(article_key,ticker)、state/due索引；单目标更新不改整篇负JSON。仅真实查询需要时增加Ticker/活动state的局部索引 |
| `live_negative_facts` | article_key PK、row_version、settled targets字典及共享contexts | 仅原有已结束的未发布负事实；同文章一次批量写，无claim/heartbeat/逐轮历史/CDC，无热due扫描 |

字典每目标保留原state、selected source/binding、必要bootstrap/admission_ref及原created_at/first_discovered_at/first_poll_due_at中仍有实际消费者的锚；不复制完整工作行、旧词定义和逐次错误。相同admission保留一份上下文，引用只作codec键。BY_DISTRIBUTION模型窗口仍是`min(article.first_seen_at, delivery.first_discovered_at)+10min`，不能重置；其他模式不新增窗口。

IRRELEVANT/NO_PUBLIC_BODY/DEDUPLICATED等只有按原规则确已结束才进入冷事实。CONFIG_INCOMPLETE/CANCELLED/FAILED如仍有恢复意义则保留必要活动薄行，不统一终结。正向正式行不压成丢引用的bit。每个(article,ticker)只在一个位置承担当前处理状态，位置变更同事务完成；它不创造新的赢家优先序。

[表示成本隔离试算](../artifacts/designs/message_bus_lean_plan_final_review_20261207/representation-cost-isolation.json)使用消费者字段形状、临时SQLite FULL/WAL而非生产数据：23/92目标JSON约6.6/26.5KiB；100次单目标状态更新，整篇JSON路径WAL约1.65/3.71MB，薄行约0.41MB。序列化中位耗时约21/77µs；这是表示试算，不是生产节省比例。依据是避免热单目标回写冷大对象，不能把N倍负行换成N倍整篇重写。

### 7.4 读写、查询与事务调用

1. 接纳按原reducer还原逻辑行，新增待BODY/确定性处理目标进入一个pending批；不先写N个完整WAIT_BODY再删。原已在薄行或冷事实的目标保持其身份，只有原状态转换确需新工作时才原子移入合适位置。
2. BODY结果、配置恢复、L2续作、Canonical移交及`pending_ids/failures_for_work`统一通过逻辑行adapter；不能遗留直查旧表的恢复SQL。真实内容更新仅对该article取冷字典并按原条件移回活动/批次，不扫全历史。
3. 规则准备在事务外，确定负结果按文章/批一次CAS合并到冷事实并从pending移除；只改仍属本次版本的目标。JEV/暂态修复目标进入薄行，沿原模型/重试机制执行；正回调更新自己的薄行，不反复编码整篇负字典。负模型结果仅在原可提交边界/现有决策批内合并，不跨其他任务或continuation等待来攒大批；保留原判断时钟与逐目标CAS，不能因一个目标冲突使所有其他目标重判或改变已结束结论的生效边界。
4. 正向仍`prepare_publication -> _publish_tx`。同一个Bus事务建立/更新原delivery、raw/standard/logical版本、原Buffer或Stream并去掉其pending/冷旧表示；existing active/published目标复用同一行。不新增publication_outbox或第二Publisher。
5. pending与冷字典用各自row_version短CAS，读取/编码在锁外；版本变动只重载/合并受影响文章，不重跑BODY或全体规则。活动薄行沿原目标CAS，避免无关Ticker心跳/模型回调竞争整个article JSON。
6. 热due/state/正常修复查询只查pending索引和活动薄行；按Ticker的正式消息仍走现Read/正式索引。不为已退休的“某Ticker全部历史负过程”保全量JSON扫描或再建N条负反向索引。已知article查一个Ticker在该字典中定位；Canonical合并仅PK取两边，并按原目标侧优先/最早锚还原和重存，不使用正负位置决定赢家。

批次和冷字典只有少量真实业务事件更新，不承担高频租约。若实际单篇目标范围/冷更新已大到整块成本显著，开发阶段据真实尺寸再决定分块；本轮不预设分桶算法或新增全局索引体系。验收同时看编码字节、WAL/提交、CAS重试、热查询扫描量，不能只比表行数。

### 7.5 JEV与配置修复

保留`process -> L2_DUE -> classify -> _jev -> positive callback -> publish`；旧`distribution_jev_continuations`中有效message/source/definitions/rows、lease/claim需完成或等价接管。仍复用已有Worker/continuation，不为统一架构新建模型队列。

真实DB/模型暂态、预算内retry、CONFIG_INCOMPLETE修复和控制恢复沿原规则。修改`refresh_decisions(restarted=...)`时区分**尚无判定的未结束任务**和**已终结历史结果**：前者保留合理修复，后者不因词改或重启重新排PENDING。不能为去历史重判取消暂时缺配置任务的修复，也不能把历史NO_PUBLIC_BODY、IRRELEVANT一律当缺配置重放。

## 8. F1—F4：CDC、Read、治理与业务等价性

### 8.1 从源头不产生无消费者传播

文章级facts及BODY claim/计时等技术更新不注册全行CDC；同Bus库内部完成→处理用当前必要事实与原Owner唤醒，崩溃由索引恢复，不新发所有负文章材料事件。正式消息/版本/Stream仍走现SourceOutbox；真实Site访问结果通知保留并幂等。

SourceOutbox安装/重建清单同步修改，防止重启重装退休触发器。旧技术事件排空/退休时仍正确推进source位点，不跳未ACK正式事件/修复gap，不用大批DELETE制造新的负CDC洪流。

### 8.2 Read/API保持必要业务，退役非关键历史

现有六字段live_deliveries投影及no-op过滤继续复用，不重复开发。只对正向正式行保留必要消息锚，旧逐负ALL历史/能力pending展示退役；实用当前计数从轻量统计取得，不把缺失负样本当更高相关率。

Read里退休对象按kind/现索引退出，保留正式消息/Case/交易/有效pin；不能全清object_current或全局改watermark。现有view/cursor对退休部分明确失效/不可用，或等其原有限TTL结束，不伪空响应。A健康/告警字段需要新当前状态替代后才能删除旧输入；目录小时指标可以改变精度，控制健康不能悄悄依赖新近似值。

### 8.3 数据寿命

| 信息 | 保留依据 | 退出 |
|---|---|---|
| 未ACK输入、成功Spool、正式待交付 | 实际可靠交接 | commit/ACK及引用安全后退出，不受cap关闭误删 |
| 当前work、恢复游标/时间窗、provider退避 | 实际执行/补漏 | 义务消失后退役，不保存所有轮次 |
| compact目标状态/原准入/必要首发现 | 原防重、真实更新/恢复与模型时钟 | 无任何合法重见/冻结引用风险后退出；不以删时间锚换空间 |
| 共享词版本 | 当前、候选或冻结任务确实按版读取 | 无引用纯历史有界清理，不为终态负结果额外pin |
| first_seen/身份alias | 原旧稿准入与跨来源去重 | 按可证provider重放边界，未知时保紧凑事实；不使用有假阳性的Bloom替代 |
| 统计/诊断 | 72小时桶、当前最后有用错误 | 直接累计/有界清理，不生成明细再归约 |
| 临时浏览器记录 | 实际资源退出及最小失败定位 | 关闭/丢失确认后有界退役，不因非终态永留 |

治理只用必要PK cursor、行/耗时/IO预算和少量进度。读失败不表示无引用；这只是防止错误删除，不能阻塞正常采集/发布。空间不足是实际写入故障需可观测处理，不新增“辅助预检失败即停所有业务”总闸。

### 8.4 全部相关调用家族

| 家族 | 必须同步的实现 | 不变合同 |
|---|---|---|
| Collector/Bridge/config/stream/install/startup/override | schema3、页提交、health与新统计 | 源策略/新来源、游标、X、原授权窗口与输入幂等 |
| Bus/Initializer/Control/Scheduler | B变化接纳与ACK、E虚拟行、旧入口统一 | 外层事务、初始化ready/模式切换真实完成、Runtime准入/交易合同 |
| BODY Hub/Live/body_results/rechecks | 去cap、B90/T180、fallback路线、无用物化 | 原normal retry、原材料及所有源特殊门禁 |
| `live_repository`全部SQL消费者 | accept、claim/deliveries、decision、commit_result、refresh_decisions、reserve_resolved、merge、publication、pending/failures | 原文章×Ticker行变换，不用新表创造业务身份 |
| DistributionWorker/PollJournal/BusOrchestration/CLI/test | 新业务统一核心；冻结receipt和JEV接管 | CLOSED_SWEEP、分页、bootstrap/test隔离、部分失败不伪成功 |
| Site/Worker/Target/Recovery/Session/Supervisor | 按需显示、分类减量、准确关闭和24小时 | 正常页面/Anchor、身份/认证配置/数量、SharedExtractor质量 |
| Runtime/PIN/W1/W2/W3/Buffer/Stream | 不改协议；只做回归验证 | fallback、BODY_MISSING、原字段组织和冻结解释 |
| API/Projector/Read/GC/export/frontend | 新统计/目标读adapter，退休技术对象 | 正式消息/Case、源ACK/修复pin/有效view |

## 9. C1—C6：Site按需工作与24小时硬生命周期

### 9.1 管理显示与正常访问

删除`MaintenanceController`无人查看时每2秒库存重建；实际管理请求/显式刷新才构建一次，健康/采集/Recovery不得调用它。并发同请求single-flight，请求取消后不留下无人预计算。不新建持续刷新缓存层。

一次库存同一短只读snapshot批量读session、scope、identity runtime、auth、当前recovery/challenge；一次解码，按key复用status/候选解释，退出snapshot后做显示组装。旧历史不参加活动库存；真实准入仍读权威依赖，显示不成为资格缓存。

分类`classify_response`中无消费者的generic extraction关闭；保留访问门、站点特有判断、Site认证/能力、BODY实际expected_title与全文质量。不同合同的HTML判断不强并。普通HTTP、Browser列表、正文路由/Worker/Driver/数量不调整。

### 9.2 临时现场的简单到期合同

| 对象 | 起点 | 到期 |
|---|---|---|
| Challenge | 原ChallengeTask.opened_at/该allocation首次进入场景时间 | +24小时，无论是否仍WAITING_HUMAN/有人看 |
| 人工登录 | 原MaintenanceSession.created_at/实际登录现场形成时间 | +24小时；不做Viewer心跳/续期 |
| Recovery原页 | 原BrowserRecovery.opened_at/同一现场首次形成时间 | +24小时；重复generation/probe不能续 |
| 已结束但原生幸存、异常遗留临时页 | 原场景/资源生命周期最早可信时间 | 已过24小时立即成为清退候选，不从“发现今天”再给一天 |
| 正常列表页、有效Anchor、正常常驻实例 | 原正常业务生命周期 | 不套统一24小时淘汰；实例故障清退时允许一同短暂退出并立即按原策略重建 |

为准确target保存一个不可滑动`temporary_deadline_at`，复用allocation/instance/owner_ref与现state；必要一个partial index。不是新任务平台。重复状态写、进程重启、claim、Recovery替换都不能刷新；同一原生现场从Challenge转Recovery沿首次现场时间。真正旧现场关闭后创建新target才有新生命周期。

迁移从原始持久JSON和准确关联读取时间，不能让模型默认`created_at=now`伪造年龄。优先原场景时间，缺失取同allocation原created_at；仍无可信形成时间的**已确认属于临时页的legacy资源**按到期遗留处理，不无限UNKNOWN。正常/外部人工未登记页面不按URL或空白特征猜测归属。

24小时是临时现场的最长兜底，不是失效资源的宽限期。已经明确结束/失效、资源不再有正常用途时立即进入收尾，精确关闭失败也及时升级恢复，不再等满24小时。24小时内可以人工处理，超过24小时允许结束该现场，不保留“当前有人使用所以无限保护”。Cookie/Profile/身份配置不删除；仅清现场/页及其持有关系，不因页到期反向撤销已经有效提交的认证/能力证明，证明仍按原有效性合同管理。未来真实请求仍按原Site恢复入口建新现场，不重新补旧文章正文。

### 9.3 精确关闭失败时强制退出准确实例，并立即恢复正常页

先用现`TargetOwner/close_native_target`按准确allocation+identity+instance+target/owner做CLOSE_PENDING、事务外关闭和absence确认。handoff拒绝已进入收尾的allocation，重复close幂等；CLOSED但原生幸存的各owner_kind均参与对账。到期按形成时间，明确失效者立即清退；无Viewer证明不再成为延后理由。

**CDP不可用、准确target关闭在现有短重试后仍失败时，允许终止整个准确浏览器实例，即使里面仍有正常列表页/Anchor。** 不能因为正常页存在就把到期清退无限挂起。按原instance分组只执行一次恢复，步骤如下：

1. Site与Supervisor/managed Owner对该identity协调一次短恢复；fence为expected_instance_id、准确PID/start_time、Profile绝对路径与现launch归属。`WorkerRuntimeFacade.stop_identity`当前会先按identity retire controller；强退路径必须在这一步前就校验expected instance/旧worker epoch，并将期望实例传到SupervisorClient/stop，不先误退新controller再发现native已换代。旧实例收尾请求不能停止已换代的新实例。阻止旧实例继续接纳新command，正常新请求由原机制等恢复或走原合法备用路线。
2. 优先原正常关闭/软退出。External Chrome复用Supervisor；其当前`stop`只SIGTERM等待20秒、超时抛chrome_unclean_shutdown，**需要补准确实例SIGKILL升级及退出确认**。Managed路径复用已登记native PID/Profile的drain，超时同样可升级；只retire Python/Node并不等于原生Chrome已停。
3. 仅结束准确根进程及可证明属于它的后代/辅助进程，不用不明进程组或整个容器替代。确认旧native writer真正退出后才释放Profile锁、清stale Singleton等运行链接；不允许旧/新Chrome同时写同Profile。
4. 将旧instance的targets/anchors/controller handles标为已丢失并清旧epoch绑定；已完成的消息/采集结果不重放。失效临时scene完成收尾，正常工作保留原安全游标/未ACK输入、原job身份和已有预算，不因恢复建立新发布义务。
5. **不等待下一次目录/配置刷新或普通idle轮询。** 对原来承担正常列表/有效Anchor/always_on义务的实例，立即调用原ensure/prewarm及页面建立流程，以相同Profile、identity、egress、版本和原配比创建新instance，重建必要正常页并恢复采集。单实例single-flight合并恢复，避免每个旧target反复重启。原本只有失效临时页、没有正常持有需求的身份退出即可，不借清理激活冷备用身份。
6. 核验新实例可连接、正常采集页可用、现登录/认证仍可使用；失败按原Site恢复/重试处理并报告准确原因，不假ready。不是以“已启动一个PID”代替正常业务恢复。

Profile目录、Cookies、Local/Session Storage、IndexedDB、Preferences及身份/认证配置不删除、不恢复旧备份、不换空Profile。现有再生cache清理不放在强制恢复的关键路径。已持久登录状态保留；损坏进程尚未落盘的刚发生会话无法在SIGKILL下绝对保证，软退出优先且重启后做真实认证核验，不能为避免此小范围不确定性放弃清退，也不能伪称登录必定成功。

只有PID所有权无法核准、进程不可杀、Profile锁仍被真实writer持有、启动/磁盘故障等实际操作失败才记录未完成并告警。它们不能被包装成正常保护，更不能伪CLOSED或启动第二writer。不要新增UNKNOWN/DEADLINE_BLOCKED业务状态机或Viewer协调。

### 9.4 完整生命周期覆盖与Schema兼容

开发必须覆盖：allocate未bind/create ACK丢失，PageLease正常/异常/cancel/双finally，Anchor失效/到期与借用竞态，Worker IPC EOF/旧epoch/Node退出，public context/burst关闭，登录/维护释放，Recovery最后purpose完成/被替代/关闭重试，Supervisor半启动/PID复用/实例丢失，进程重启对账和retention。

slot/listener/lock释放恰好一次；handoff明确转移，不在旧finally关新Owner页；关闭失败不重放已经成功的网站请求。正常always_on/4小时rotation/身份和Profile策略不改；仅故障清退按§9.3允许强制实例恢复，不能将其变成定期重启正常浏览器的策略。

当前SiteModel `extra=forbid`且`_write_target`存在无列名INSERT：先发能读保新可选字段、所有INSERT显式列名的兼容版本，再加deadline列/索引、迁移旧时间并启清退。兼容版是最低回退点，不能直接回原版。清理误判时停止新增close，已发操作继续准确确认；已物理关闭不能用旧DB假恢复LIVE。

## 10. 历史退出与实际磁盘回收

### 10.1 顺序与容量计算

按**先减少生成→逻辑退出→构建紧凑文件→验证/交接→释放旧文件**执行。优先处理Acquisition回收主空间，避免三库同时占scratch；各库只等待自己的格式/Writer/引用依赖。Acquisition在R4稳定后即可单独安排回收，无需等BODY、分发、Legacy或其他专项全部完成。Runtime/交易数据不动。

每次重取文件/allocated/WAL、page_count/freelist_count、设备剩余容量及自然增长；估计目标活页、索引构建临时空间、复制期源增长/WAL与系统保留量。预留值由实测增长和维护时长推导，不固定为128MiB/1GiB/10秒。持续观察剩余空间，触及安全余量即让出/暂停复制，源继续权威运行。

同盘不够时使用经核定的临时容量或维护暂存卷；这是一次存储维护，不是业务拆库。跨文件系统不能直接atomic rename：最终文件先落权威卷并fsync，满足空间后再交接。不能为了挪空间清Runtime、删未ACK数据或把scratch放到也快满的同盘目录。

现工具对同目录/内容根有明确要求；需要时优先扩容权威卷或先完成Acquisition释放空间。外部暂存只能承担中间复制，**不能代替最终权威卷所需空间**，更不能把文件搬到新卷后让相对NativeContent引用失效。没有足够活数据空间且不允许任何维护停顿时，不存在仅靠压缩参数就能无损完成的办法；应明确所需容量/窗口并落实，不能把它伪装成某个理想大小阈值。

### 10.2 Acquisition：先证明追加性，再使用高水位

新Store停raw生成后只搬schema3必要活表，不复制cycles/physical/旧明细。**随机identity/input_key的字典序高水位不具备追加性**，后来插入可能落在已扫区间，不能用`key>cursor`宣称追平。

当前first_seen写路径是INSERT OR IGNORE且现维护不删它，适合白名单追加复制；inputs虽只插入不更新，但旧维护会按48小时删除，不能直接当追加表。可用rowid高水位的前提同时成立：普通rowid表、行内容插入后不变、复制期间无DELETE/REPLACE/显式rowid插入、无VACUUM/重建/改变identity的维护。输入缓存/身份治理中涉及这些操作的部分单独暂停，核心采集插入继续；不满足的表不纳入追加白名单。

在上述合同下取H，按`last_rowid < rowid <= H`短批复制，目标与cursor同事务提交；尾部再读H2追平。显式保留源rowid与身份键，禁止目标自行重排后把其rowid当源cursor。标记固定源文件身份/Schema，重启或源变代必须重验。正常业务若确有更新/删除该集合，改用最终一致重取或实际低负载冻结复制，不为这几张表默认再造通用增量日志。

暂停删除/重建的约束必须跨重启成立：一次性复制receipt记录表白名单，现有低频GC/维护入口在恢复job或明确放弃前保持该限制，不在热采集路径新增检查。若重启期间约束曾失效，则该表旧高水位失去证明，重建该表副本，不继续盲追尾。不得以TTL自动解除限制却继续复用旧cursor。

work/plan（含effective_until）、当前桶、meta、PENDING inbox及其他可变表，在最后写围栏内取**同一源快照**刷新目标完整当前集合：先去除目标中的旧集合再装当前数据，不能只UPSERT而复活已经ACK/退出的行。append尾部先在线追到小范围，可变集合太大先排空正常交接/选窗口再做，不在最终暂停中临时搬大历史。

临界段复用发布Owner，封住所有实际Acquisition写者/维护及旧页回调，等待现短事务完成；网络/流连接保持。完成尾差、可变集合、原capture_id/目标关联/安全进度及必要引用校验，退出旧连接后切文件。重开当前Store再放行被短暂背压的事件，不能把事件交给已unlink旧inode。具体状态转换按§11.2，不把高水位假设扩展到所有表，也不以队列ready为空代替全部未ACK已搬完。

### 10.3 Bus：先用SQLite紧凑复制，在线脏键仅作实证必要的后备

默认不开发在线追踪框架。逻辑瘦身后重测live/freelist/可用空间，在离线代表副本测复制与校验速度，核定低负载写暂停窗口。休市仍有IR/X等真实流量，不能当作无业务；Collector/Acquisition可继续接收，Bus短维护造成的处理延迟需计入维护影响，不能隐去。

首选现SQLite `VACUUM INTO`向同卷新文件紧凑复制，暂停全部实际Bus写者直到副本验证/交接或本次操作中止。配置SQL progress取消与空间监测，超出该窗口即放弃未验证目标、源恢复正常，不强行延长。正常活动BODY先安全收尾/留下成功spool，不能让维护把新任务墙钟预算悄悄延长。沿原发布Owner确认Writer/句柄和WAL，再按同代数据/原路径换文件。

`Connection.backup()`适合一致备份、可分步复制页，但会保留freelist，不能直接等同于紧凑回收；若再离线VACUUM要另算空间/IO。原库直接VACUUM会长时间占写/需额外空间，不作默认在线动作。单纯允许源继续写后运行VACUUM INTO，也不能把其旧快照直接替换在线Bus而丢增量。

只有实测标准复制无法在可接受窗口完成、数据又确有必要及时回收，且换窗口/容量办法不足时，才进入下面的在线后备评估；**不是因为文件较大就预先实现，也不是R1—R6的必交付依赖**。先沿现Schema构建同目录离线影子，原content refs/文件路径/Hash/序号不变；不重执行消息/模型或重放业务。

**触发后备条件后**才使用仅本次维护存在的脏键集合，不建设永久增量总线：

1. 固定源Schema签名与维护Owner；为实际需要搬运的普通表安装一次临时PK变更标记（INSERT/UPDATE/DELETE、主键改变标旧/新两键）。标记只含table/key/counter，无payload/逐事件历史，不发CDC；复制器自己的维护表不参与。
2. 短snapshot按PK复制基础行到离线文件，保留rowid/主键和sqlite_sequence高水位；目标不运行生产触发器，不生成假CDC/offset。虚表/FTS内部表必须走其原维护方式，不盲目复制内部shadow表；Schema变化立即停止本次构建重做规划。
3. 基础复制完成后追平脏键：同源短snapshot读取key/counter/当前行，写目标并提交耐久，再条件删除源同counter标记；期间又变化则counter不符保留，下轮再追。删除行在目标同样删除。禁止先清脏键再写目标，避免丢增量。
4. 脏集合仅实际变动key，在线批量追到小尾差。行数/IO/持锁预算动态节流，读取/标记维护不抢核心写；若持续追不上，暂停任务并选更低负载窗口/增加临时资源，不让副本阻塞源。临时标记的额外成本必须实测，不能用它抵消业务优化收益。
5. 最终经Owner暂停**所有实际Bus写调用方**的一小段数据库入口，尾差追平；正式Stream消费offset、BODY结果、Control/配置、API/旧恢复writer都要计入，不能只停Bus容器后漏其他写者。Collector网络/Acquisition继续；Runtime既有Case在自身库继续，Bus侧新消费短交接后恢复，不杀任务。
6. 校验目标Schema、分批复制摘要/已修正键、必要refs与关键唯一约束、正式Stream/offset/CDC高水位；完成quick_check和必要FK/业务检查。大校验在离线目标提前做，临界段只核对尾差和已验证边界，不在停写段重新扫描全库算Hash。
7. 全部句柄退出、旧WAL完成checkpoint并确认后，用持久receipt记录准备/旧文件退出/新文件安装，fsync后在权威路径原子替换。遇中断，启动先按receipt恢复唯一权威文件，不能两个文件都写，也不能只移main而遗留仍活跃WAL。
8. 新文件打开/恢复必要Writer、核对高水位和实际交付后，退出旧文件和临时触发器/脏键表。源失败前一直可用；最终切换后回退不能拿过期旧副本覆盖新业务，需新路径前向修复或重新追平。

这是解决大库在线变动下文件回收的**有限维护工具**，只有实际需要长复制时启用，完毕即删除；不进入正常轮询/判定架构。不是为每个业务操作新建永久日志。已有可接受的低负载维护窗口且实测复制很短时，直接冻结相关写者后用SQLite紧凑复制即可，无需安装临时标记；选择依据是实际暂停影响，不是理想化文件阈值。

校验对照源的既有gap/已知历史缺口，不以“本轮必须顺带修完所有旧孤儿”作为切换条件；新增丢行/丢引用不能放行。每库至多一份有Owner的未激活影子，挂起有继续时点或明确放弃；放弃只删本工具创建且从未激活的目标，不持续堆积多个半成品。

最后写围栏只发生在显式维护中，复用发布Owner的协作停止/连接退出回执；正常每笔业务不新增查维护表/辅助租约的前置。涉及Scheduler时按原安全停/空闲释放入口等待，不强杀活跃Case；得不到安全交接窗口就继续在线源与追平，不切文件。此处是同一物理库换文件所需的短协作，不是再次把A/D/E业务开发绑成大规模联合发布。

### 10.4 Read：完整同代快照加末尾元数据刷新，不能只补新token

当前`shadow_compact`有一个长读快照，并会按复制开始时的View/Cursor floor裁掉部分旧poll历史。若复制期间允许新View/Pin指向更旧但仍合法的数据，仅在末尾搬令牌**不能追回已裁掉的历史**；若源Projector同时前进，新token也可能指向目标没有的seq。因此默认路径收敛如下：

1. 先完成既有逻辑GC/退休，再停源Read的Projector、GC、留存推进及Read-owned内容退出；本次物理复制**不再额外按开始时floor裁剪/改写payload**。保留完整源留存范围、generation、公用seq/checkpoints、gap/tombstone与内容引用，优先SQLite原样紧凑复制，或关闭现shadow工具的额外裁剪/转换。不是同时重建显示协议。
2. 复制期间源highwater/retained_floor固定；只允许已核对的View/Cursor及引用既有保留数据的pin元数据写。实际`ReadStore`拒绝seq低于retained_floor的新token，因此新token仍在此次完整复制范围内。不得同时允许新contents/object、原生引用物化或投影写而假设末尾只搬token即可。
3. 在开始时清点本版实际表/写路径；View、Cursor、显式pin/ref若更新或删除也属于可变数据。源库外的`v2_source_pins/exception pins`保留原SourceOutbox合同：旧Projector暂停后不推进它们的ACK/GC水位，不把源pin表误当Read表另迁一份。
4. 最终短暂暂停上述API/其他元数据Writer及仍在途事务；从同一当前快照**替换目标完整View/Cursor/Read-local pin集合**，含新增、续期、撤销和删除，保留原id/owner/seq/generation/原expires_at，不只按rowid追加。复核其依赖数据/内容、seq不越目标留存范围、有效view/cursor父关系。若超出范围说明围栏/写者清单不成立，不能靠重置token/忽略pin强切。
5. 新文件验证和原路径切换后仅目标Projector从原checkpoint追赶CDC，确认后才推进原SourceOutbox ACK；旧源不能先追赶并ACK再拿旧副本替换。切换保持两入口共同解析的文件/内容根，关闭重开所有句柄并核对inode。原TTL自然过期，不能因维护延长或换代解释旧token。

如果无法证明期间仅上述元数据可写，选择更简单的安全模式：从复制开始冻结全部新增/续期/撤销token/pin写，旧有效视图仍只读、到期明确维护中，Copy后恢复；不为保持非关键界面永远可写引入另一套脏键同步。源业务/原生库与冻结材料继续；显示明确stale/as_of，不假装实时。

当前active.json和兼容symlink解析同一文件，默认保持同代次/原解析路径，不RESET所有视图。只有另行评审需要重建显示协议时才用serving_generation并协调两个入口。现工具`journal_mode=OFF`的中断输出不能当耐久可续副本；失败重做，或真正增加离线耐久分段/cursor后才承诺续建。监测长读快照WAL，不能恢复任意源写再无限钉住它。

### 10.5 中断、失败与完成定义

| 情况 | 行为 |
|---|---|
| 空间不足/磁盘变慢/高业务负载 | 让出复制，保源；按实测重算预算/容量，清理本工具已证明可丢的未激活staging，不能删业务引用 |
| 进程退出/主机重启 | 维护receipt和耐久批次恢复；离线非耐久文件丢弃；原库/新库权威位置明确 |
| WAL/锁竞争上升 | 缩批/限速，释放长snapshot；不要把治理排到业务事务前 |
| 最终尾差大于窗口 | 不切换，恢复所有Writer继续在线追平；有完成路线，不长期占双份空间无期限挂着 |
| 物理替换失败 | 根据同卷receipt恢复唯一文件及完整WAL关系，不手工删除未确认WAL |

完成必须分别报告：停止无用生成、逻辑退出量、live/freelist、主文件allocated/WAL、旧文件是否仍被句柄持有、实际free增量。不是DELETE成功就完成磁盘回收。每个库单独完成/回退，不把全部清理绑同一窗口；无法在当前容量实施时明确容量或窗口需求及下次续点，不伪称已完成。

## 11. 分批开发、迁移与回退

没有available-v2、全局FULL变更和新业务身份后，原大规模P3联合切换取消。按真实格式依赖分开，避免为分批制造长期双写。

| 批次 | 开发/发布范围 | 必须到齐的依赖/退出条件 |
|---|---|---|
| R0 基线/等价夹具 | 当前镜像/SHA、原逻辑目标reducer、真实规则/材料、预算与关闭故障fixture | 不动业务；明确本轮仅4类授权政策变化 |
| R1 控制减负 | B变更读取、非阻塞失败恢复、批量Bus heartbeat、局部读连接 | API/Init ready和Control回归；不改Runtime heartbeat/交易权限；可单独回退接线 |
| R2 显示/分类 | C按需库存、批内复用、无用提取 | 冻结分类语料等价，无请求零库存计算；不依赖A/D/E |
| R3 BODY | B90/T180、备用路线、cap退役、结果物化减量 | Hub/Live预算读写者到齐；共享Site内部预算接口兼容；不改源FULL、Runtime或相关性。Spool/真实在途先分流 |
| R4 Collector | schema3/work/页提交/新统计/Bridge | Collector、Bridge、API/health/CLI必要读者兼容；一次该库Owner交接；Runtime/E不需新材料协议 |
| R5 目标存储与Legacy | 文章×Ticker compact逻辑行adapter、原发布事务；新Legacy生产者进统一core，分批接管冻结/JEV | 所有直查旧delivery/PollJournal消费者先到齐；可先E后Legacy接管，也可先统一核心再换后端，两个里程碑分别验收。不让新旧同时处理同一义务 |
| R6 生命周期 | Site兼容字段/显式INSERT、准确关闭、deadline迁移/24h启用 | Site/Worker/Supervisor相关调用兼容；按instance灰度，已到期旧临时现场不重新给24h |
| R7 数据退出/空间 | A旧raw、cap refs、负CDC/Read退出，逐库压缩 | 相关新Writer稳定、ACK/pin安全；容量/工具回执独立，不阻塞其他功能批发布 |

R3、R4、R5只在实际共享文件改变时协调最低兼容版本，不要求重启无关交易执行器。B/C纯性能改动可先完成。每批开发后按AGENTS追加代码changelog；本轮只修订文档，不提前写实现。

迁移脚本有check/apply、Owner、进度及精确对象范围，worker不顺手DDL。严格`extra=forbid`模型先兼容后加字段；已知source.require_complete_body等业务选项**不清理**。cap字段/旧任务解释只在过渡读取，执行入口已退役；完成当前对象迁移和冻结引用接管后删除兼容写分支，不保永久dual pipeline。

### 11.1 回退边界

- R1/R2可独立回退局部实现，不回滚消息/offset。若之后已换数据格式，只能回最低兼容构建，不能拿原镜像强读新表。
- R3保留用户已授权的B/T及无cap新政策；故障可暂停相应新领取、继续成功结果提交，不恢复历史cap或重放旧消息。所有worker先支持预算字段，再启新预算；旧worker不能混跑导致计时漏账。
- R4/E新格式开始写后只回兼容该格式的已验证构建；不从旧备份覆盖新输入/发布。回退读adapter不等于恢复N条历史写链。
- C新字段启用后只能回兼容显式列名/新字段版本；已关闭页不能伪复活。因真实清理误判暂停新增close，保留准确未完成收尾。
- 旧raw/历史/已取消义务删除后不保证恢复审计。重要的是当前恢复事实/未ACK/正式交付不丢；文件替换源副本仅在短验证期间保留，完成后释放，不永久双占空间。

### 11.2 必须交付的存量迁移执行逻辑

#### 11.2.1 共同前提、旧Writer退出与回执

每个库/后端独立交接，不将R3/R4/R5绑成一次大切换。先发相应读兼容/逻辑行adapter，旧writer仍权威；目标结构可预建但不消费、不双写业务。check清单记录实际镜像/PID、Schema、当前配置版本、受影响入口、必要活对象数量/摘要、进度和回退版本。

apply使用既有发布Owner，关闭**该专项**新领取/新写入口，等待实际同步线程/事务及已发请求的交接回执，而非只cancel外层Future。Collector与Bridge、BODY/Bus、SOURCE_SWEEP/手动CLI/冻结恢复、会自动重装Schema/CDC的入口都按实际调用方核查；不影响Schema的纯配置/Runtime业务无需一律重启。旧二进制不认识版本flag，必须实际退出/替换并由发布清单禁止旧镜像、旧CLI重新写入；不能以“meta改了”宣布旧Writer已停。

切换前原存储唯一权威，失败撤围栏恢复原Owner；首次新写后仅回兼容新结构的版本，不能旧快照覆盖新消息。进度推进与真实接管提交绑定，脚本重跑同一ID幂等；读兼容仅服务必要过渡，验证后删除旧写路径。

#### 11.2.2 Collector状态、游标与逻辑关联

1. 在旧Writer停止后的**同一短读快照**读取必要units、其实际physical_checkpoints、当前配置及未ACK输入。旧`checkpoint_ref`实际含`source_id:unit:generation`；先解引用，再按真实物理work和Adapter/query/endpoint兼容性归组，不能直接按source_id合并。
2. 同代共享引用相同则采用该唯一持久checkpoint；非共享按binding/unit保留。不同代旧行先区分当前有效work与仍有补漏/冻结引用的旧义务，不以updated_at最新、游标数字最大或第一个Binding直接覆盖其他进度。
3. 相容但不同进度，依Adapter合同选择已证明安全的恢复点/保留各分支；opaque token无可比较顺序就不能猜“最大/最小”。允许保守重取，不能越过未持久输入。缺引用或不可合并项必须先给出该work的明确恢复办法并核验，再切换；无关已退役历史不阻塞当前工作，也不把缺值默默当空checkpoint继续跑。
4. 保留未完成HEAD/TAIL、SDK时间窗、pending IDs/timestamp、provider Retry-After及必要IR恢复。旧page capture没有原子持久页checkpoint，不能从“消息已捕获”反推游标已推进；以旧库实际安全状态为准并保全部未ACK输入。
5. 不能只迁required=1：辅助TAIL及部分已标退役但仍被`binding_state`读取的完成标记也有规划价值，例如Reuters/Calcalist的done/tail_pending证明。只迁必要小进度/完成标记，避免重启重新生成已结束TAIL，不迁所有raw证明。
6. 公共物理进度只存一次；bootstrap/required/首次关联等若按原业务具有Binding差异，保留在plan成员的小字段，不能一概OR/AND成一个物理布尔。当前roster不等于已完成association_roster；新成员未关联时不能继承旧成员健康成功证明。
7. 原units.input_key仅是旧块快捷值，不任取一条作为新work全局去重。迁移旧inputs的精确key/时钟及first_seen；必要快捷值无法证明相容就弃快捷缓存，允许Bus幂等抑重，不丢原始身份/目标范围。

Collector切换先停新dispatch，对普通在途轮询在原安全页边界协作封口并完成旧finish；持续分页的未完义务仍保留。不是强杀所有Adapter或取消必要TAIL。X等长连接原则上保持，保留当前事件和提交边界后重开Store句柄；不能让旧回调在新Writer启用后继续写旧连接/旧inode。**2026-12-07开发补充确认：现有生产X流在线，但旧版本没有热换库或断线回补入口；用户允许首次R4切换做必要的短暂阻断，完成后按原配置恢复。该窗口不宣称零漏稿，不为此新增流式接力架构，也不改变后续正常订阅与获取规则；实际发布仍须另行授权。**源/目标核验完才发布schema3 backend并恢复请求。

#### 11.2.3 未ACK输入

按旧captures **全部PENDING**迁移，包括retry未到期的行，不只搬ready队列；保留capture_id、原observed/admission、source/unit、冻结targets、完整payload、必要retry_at与poll_due。旧poll_due若只存在cycles关联，在raw退役前按确切run/binding键读取一次，不扫描全部历史。目标payload可重组关联表示但不改其目标集合/原时钟，逐ID核对消息数/摘要及外部引用可读。

同一cutover快照重取最终PENDING集合，目标中预复制但已ACK的行必须退出，不做只增不删UPSERT。Bus已accept而Acquisition未ACK的输入仍保留原ID，重交由collection_acceptances拒重复；不能删acceptance或换capture_id。目标写入/验证前不清源payload，不先ACK后复制。新inbox只由新Bridge读取；确认旧Bridge已结束其prepare/commit/ACK线程后切换，不能让两个Bridge各消费一份。

#### 11.2.4 活动BODY与Spool

R3先停止cap/recheck生产/领取，再暂停新的正常首领取；优先让现有限执行安全完成，必要取消按§6.3.1实际回收。迁移Owner只在旧Owner已确认退出后CAS接管原claim；不能批量清lease而旧取网仍跑。

| 旧对象 | 处理 |
|---|---|
| 正常首次/真实content_update仍排队或重试 | 保留原article/input_revision/ref、任务建立锚、已耗执行、fetch_round、原not_before及合法候选；填统一B/T的剩余值，不刷新t0 |
| 正常首任务正在取网 | 等原阶段结果或真实取消/退出，核对已执行与成功准备结果后接管；同一义务不得两个Owner并跑 |
| 成功Spool/COMMIT_DUE | 按原attempt/token/内容ref重放提交；不再下载，即使交付重试时B/T已结束也不丢已得成功材料 |
| 已有首结果的cap/recheck | 退出future due/缓存/技术claim；不转new_article，不重抓/补发。已提交有效材料和正式交付保留 |
| 旧lease无Owner | 先确认原执行不存在，再按原token条件接管；迟到旧结果无权覆盖新结果 |

Budget字段读取者先到齐再启统一写；旧job缺t0按§6.3现存记录核验，不批量用部署时间或最早文章时间替代。收尾后确认Hub/Resolver/Worker/pending slot无残留，不能只看到数据库任务已结束。

#### 11.2.5 分发存量转换及读写后端切换

先上线统一逻辑行adapter及全部实际消费者，再开始有界转换。旧live_deliveries的(article_key,ticker)仍是迁移唯一键；从同一文章/版本读取source、binding、admission、时间锚、状态和正式refs。

- 已发布/缓冲、有raw_id/standard_id或仍担可靠交付的行保留原正式路径；活动JEV/配置修复/正常重试/lease留薄行，不能按“看起来负”压成终态。
- 未分派WAIT_BODY/PENDING可转批次，但输入/文章当前版本与等待关系要一致；真实已结束负行才压入冷事实。保留实际未来恢复/模型窗口需要的字段和共享上下文，不能另造目标或刷新首次发现。
- 每批在同一短Bus事务校验旧行state/revision/refs/claim仍为预期，写目标表示并删除对应旧表示；变成正向或已被新Writer修改的行不按陈旧快照转换。阶段cursor仅在提交后推进；需重试项有界重看，不用全库大事务。
- Canonical/MERGED先按原alias与目标优先规则统一逻辑对象，保留正式消息/ARTICLE_ONCE事实；不把已合并源行重新当独立目标导入。pending_ids/failures、JEV回调、旧SWEEP receipt在切换前后返回同样的未完/失败含义。
- 迁移期每个逻辑目标只有一个权威后端位置；读取不会同时返回旧行和新批/冷事实。所有新写只经过adapter，旧直接SQL writer先退出。已转换对象不双写旧完整行，兼容reader从adapter获得旧形状。
- 正式消息/Stream事务、buffer与SourceOutbox的原序号/refs不重建。先停逐负CDC生成、改好Read消费者，再搬负行，避免转换DELETE制造N条无用事件；正向正式CDC不一刀切关闭。旧Read对象按原pin边界独立退出。

每批留必要ID/计数/摘要与冲突项，不保存整份迁移审计史。对账核对逻辑对象与正式输出，不仅比总行数；已转换数量、正/负/活动分类及唯一键不得凭编码节省而改变。

## 12. 正确性、鲁棒性及真实性能验收

### 12.1 业务行为等价矩阵

| 组 | 必测场景 | 通过条件 |
|---|---|---|
| 控制 | 正常配置下连续读失败/锁阻塞/ACK失败；真实暂停/撤权；override到期；新revision安装失败；Owner退出 | 原正常采集不被辅助失败停止；明确变更/到期按原合同执行；新未装版本不假ACK；原发布/交易fence有效 |
| Collector | 多页多块、无cp/有效空页、page后失败、restart HEAD/TAIL/SDK窗口/stream；源/成员变更 | 输入不丢、游标不越未耐久数据、必要补漏完整，不追纯统计槽，不存在“一次补完”全局限制 |
| BODY | 普通/Google Resolver/认证浏览器/备用Reader；Recovery pending；wait/timeout/重领/重启/Canonical合并 | 每义务B90/T180不刷新；合法fallback未被首路失败截断；成功/确定终结及时；不越权限；无历史cap |
| 相关性 | 完整/缺BODY、任意复杂regex/锚/lookaround、空字段、any/all/none、错误/20ms超时、各语言 | 与当前引擎逐例一致；无三值/白名单/新增门禁；by_ticker/search原不需判定者不新增判定 |
| 特殊来源/Runtime | 各FULL门禁、Fly/SEC等特殊路径、摘要fallback、BODY_MISSING、PIN、Buffer/Stream、冻结Case | 原业务输出/输入逐字段等价（B/T与cap授权变化除外），不增Runtime协议/网络/模型等待 |
| 目标身份 | 同Ticker多Binding、多来源先后/反序、direct移交、binding停用/版本、订阅增减/暂停恢复、Canonical冲突 | 原PK/目标选择/合并优先与初始锚一致，不多判、不额外发布、不漏原合法目标；词改不重开已终结历史 |
| 内容/去重 | 原update_hint/stable_fields、摘要/时钟/版本变化、IBKR flash/native、旧稿重见、advanced dedup、ARTICLE_ONCE | 不另造代次/Hash，原内容更新触发条件一致，身份/first_seen不刷新、无重复offset/Case |
| 恢复/状态 | CONFIG_INCOMPLETE/模型暂态/DB错误、JEV分块正回调、未来due/旧lease、旧SWEEP冻结分页 | 正常活动修复保留，不新增统一终结政策，旧义务实际接管后才删handler |
| 浏览器 | 24h前后/重启/重复探测/旧无时间数据，CLOSED幸存、多purpose/handoff、CDP故障/混合正常页 | 失效及时/到期真实关闭；故障时允许准确实例强退，Profile保留且正常页立即重建，不误杀其他实例；只有物理故障上报未完成 |
| 数据/迁移 | 每个commit/ACK/spool/复制进度/脏键修复/文件rename处硬退出 | 已提交输入和正式交付可恢复且幂等；无staging被误消费、无两份权威、无丢增量/假回收 |

使用原安装核心在临时库/临时目录对照，不复制全生产历史。原SQL逻辑行与compact adapter的最终行、source/binding选择、message/Stream快照、JEV调用集合同时对比；不能仅比较“最终正例数量差不多”。模型不做新增付费业务调用，先用冻结结果测路由/恢复；后续真实验证沿正常授权入口。

### 12.2 B/T专项上线质量闸门

按来源及路线分别报告：首尝试数/成功数、B耗尽、Tmax耗尽、Resolver/队列/Site等待、fallback尝试及成功、明确不可继续、提交恢复。B/T超限只是技术诊断原因，不替代现有业务结果状态。

比较发布前真实首任务样本与新路径分布；不能只看总体成功率，也不能把未运行来源记成功。特别覆盖旧预算180秒的来源、Resolver+publisher、Recovery pending后合法备用路线和排队较长来源。任一来源原来稳定成功却新期限下持续明显下降/接近归零，停止该批放量，核对错算执行、队列计入B、fallback提前break、budget重置/取消泄漏；修正实现后重验，不能静默按源改回不统一预算或以省CPU宣布通过。

### 12.3 性能与成本

| 专项 | 结构性硬验收 | 实测报告 |
|---|---|---|
| A | 成功空轮询无逐轮证明/Binding倍增；仅必要进度与周期统计写；无raw归约 | 提交数、编码次数、WAL/块写/净增长、restart重取与真实补漏；不盲拆每索引写比例 |
| B | stable无整轮_admit；小探针/批心跳；辅助异常不阻塞 | 各线程CPU/连接/schema初始化、变更可见延时、ready等待影响；低工作Bus目标约≤0.25核，未达需归因 |
| C | 无管理请求库存SQL=0；分类generic extractor=0 | 单次库存SQL/JSON/时延、Site/Worker/Node/Chrome RSS，过期native完成/失败，不以DB CLOSED数代替 |
| D | cap新生产/领取/无变化CDC=0；失败弃用结果无重复文件 | 首次成功率分源、B/T分布、网络/执行/排队、fsync/refs/spool；质量先于资源数字 |
| E | 文本各field最多一次/文章批；同版配置共享；不先铺N负工作再退役；负CDC=0 | 代表文章23/46/92目标隔离伸缩，固定与边际CPU、SQL/编码/写字节，含JEV原调用不增量 |
| F/空间 | 正式ACK/refs/pin无破坏，无成本转移到Projector/GC | Read事件/lag、锁等待/最长事务、实际allocated/free回收、staging峰值和业务停顿 |

真实性能使用同源范围/频率/身份和可比负载窗口，分开idle、有效空轮询、正常新稿、失败、HTTP/浏览器/正文/分发。cgroup CPU/RSS/IO约15秒采样，内存聚合每60秒摘要；不加逐SQL生产审计。镜像/配置中途变化则废止配对。

周末确需恢复全量采集时只复用已有override及已授权的Runtime消费隔离：观察不触发新研判/交易，既有任务不强杀，消息留Bus，结束原Owner恢复原状态/闭市流程；不删Stream/跳offset。单纯方案修订不需要现在打开采集。不能用周末空载结果代替正常业务验收。

### 12.4 最后七项复核的开发放行用例

| 场景 | 必须验证 |
|---|---|
| 过期/已失效临时页与正常列表混在同一实例，CDP不可用 | 精确实例SIGTERM→必要SIGKILL及确认，原Profile锁无双writer；同identity/登录持久数据/出口重建正常页，不等下一配置tick；迟到旧stop不能杀新实例 |
| 旧Collector同共享引用、多代不同游标、缺引用、已结束TAIL | 只合并合同相容进度；消息保住、旧安全游标不越界；必要done标记不丢；不把当前roster/健康成功伪写为已关联 |
| 未ACK未到retry时刻、Bus已accept但ACK丢失、复制期间ACK | 全PENDING原ID交接；最终目标不残留已ACK行；重放无重复正式发布；原payload/targets/时钟一致 |
| 活动BODY取消不响应、shield Resolver最后waiter退出、成功Spool待提交 | 预算事务数不因phase数增加；真实执行退出且槽释放，其他合法共享等待者不受误杀；已得成功结果可靠提交而不重抓 |
| 活动目标/JEV热更新与负批提交、按Ticker/state取任务 | 热薄行不编码/写冷大JSON；冷负批不生成N行/CDC；CAS只重读受影响对象；查询走活动索引、不扫全部冷历史 |
| 新增目标+相同文章/缓存/分页、同Ticker上下文变动、X规则变化 | 旧/新输入key及目标集合等价；新增合法Ticker不被旧文章去重吞掉，不泛化成历史重判或stream回放 |
| append复制中插入字典序更小key、恢复GC后rowid复用/旧行更新 | 追加白名单条件成立才按rowid追尾；条件破坏后重建相应副本，不盲续旧高水位；最终可变集合替换而非只增不删 |
| Read复制后创建旧但合法seq的view/cursor/pin，并发生撤销/过期 | 完整留存范围含依赖数据；末尾刷新全部可变元数据与原TTL，无漏新增/删除、无缺父view；只有目标追赶/ACK，无法限定写者时用全程冻结模式 |
| Bus标准工具复制超维护预算 | 原库恢复服务、未验证目标不激活；先实测/择窗，不自动安装脏键；Acquisition已满足自身条件就能先回收 |

这些是下一轮实现必须提供的故障/等价回执。本轮实际执行仅源码核对与临时库表示成本试算，不声称已完成真实迁移、超时回收或生产性能验收。

## 13. 开发清单与交付标准

| 范围 | 删除/替换的主要入口 | 必须留下的保障 |
|---|---|---|
| A1—A7 | Store start/page/finish证明、重复state/head/checkpoint、raw rollup、目录raw扫描 | Adapter进度合同、原first_seen、未ACK输入、当前health与告警 |
| B1—B3 | 无变更全核验/短建连、辅助新鲜度停采、长期Legacy双pump | 最后有效配置、明确撤权/到期、新配置真实安装/ACK、冻结入口/JEV接管 |
| C1—C6 | 无请求库存、无用分类提取、缺证据保护临时页/反复重新计时 | 正常策略、准确关闭、固定24h、真实物理失败可恢复 |
| D1—D6 | cap/recheck、滑动首预算、失败无用物化、新材料协议 | B90/T180、合法fallback、原来源门禁/fallback/Runtime、成功耐久交接 |
| E1—E4 | 重复文本/配置、逐目标完整负过程、Scope/Slot、新终结政策、历史词重判 | 文章×Ticker、原reducer/Hash/合并/状态、必要活动JEV、正式发布事务 |
| F1—F4 | 无消费者CDC、非关键负历史、理想化压缩/大联切 | 正式CDC/ACK/pin、业务等价、逐库可续回收、各批兼容回退 |

下一轮按批交付代码/changelog、当前安装基线/调用方清单、迁移与空间工具check/apply/恢复脚本、等价与故障切点回执、真实负载质量/性能对照。删除入口需要同时核对所有生产者/消费者、Schema重装与CLI恢复路径；临时兼容/脏键/灰度工具有明确删除条件，不进入长期架构。

本轮所有新增字段/索引只服务当前执行、必要恢复或减少热扫描；不把诊断/展示当成永久业务合同。所有未授权业务变更已从架构、状态、材料、迁移与验收中一并撤除，而非仅在摘要声明“不改变业务”。

### 审阅反馈覆盖索引

| 反馈编号 | 完整设计落点 |
|---|---|
| 1、2 控制与辅助阻塞 | §5.1—5.3，§3事务边界、§12异常验收 |
| 4 Legacy统一 | §5.4，§7.4—7.5及R5 |
| 5 重启补漏 | §4.2—4.3，Adapter故障矩阵 |
| 6 24小时兜底 | §9.2—9.4，固定形成时间与真实物理失败 |
| 7 统一BODY预算 | §6.2—6.3，§12.2分源成功率闸门 |
| 8、9 相关性与特殊来源/Runtime | §6.4、§7.1，原规则逐字段回归 |
| 11 紧凑记录身份 | §7.2—7.4，文章×Ticker与原reducer |
| 12 任务状态 | §7.3—7.5，§6.1/6.5，不新增终结政策 |
| 13 全链路等价 | §3、§7.2、§8.4、§12.1 |
| 14 治理与物理回收 | §4.4健康消费者、§8与§10 |
| 15 实施解耦 | §11各批依赖/回退，空间维护独立 |
