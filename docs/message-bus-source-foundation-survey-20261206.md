# 消息总线与消息源：生产基础勘察及初步问题发现

日期：2026-12-06（北京时间）。初次生产采样为 **03:04—03:18**，初次文章窗口为 **12月5日03:14:44—12月6日03:14:44**；本次补充在 **05:11—05:48** 完成受控运行观察及恢复核对，其中全量临时轮询约 **05:13—05:43**。数据库和日志原始时间统一保留UTC。两次采样之间生产有其他发布，分别保留实际容器版本。

本轮仍是前置基础勘察，未修改或部署应用代码，未调整订阅、采集周期及业务规则，未开展回放、压测、全库备份或清理。初次阶段只读取证；本次补充按用户授权临时阻断Runtime消费、开启既有休市采集入口，消息采集与处理正常执行并自然写入业务账本，随后关闭入口、恢复原Scheduler。消息保留于Bus，恢复后按原闭市流程处理。交付物是更新后的本报告与可复核证据，不是具体优化方案。

## 1. 本轮结论与判断边界

**最新补充结论（05时段，完整依据见第12节）：** 23个ticker、117个普通轮询源的实际计划已展开，约30分钟留下67,038项TRANSPORT_SEND账本证明。消息角色CPU从同版本隔离基线约2.23核，增加到前5区间约5.07核、后续约3.94核；增量主要来自Collector、Site与Chrome。Collector后续块写约7.01MiB/s，采集主文件全量阶段净增约165.86MiB；采集小时退役仍有中断。Bus约1核的常驻成本继续存在，其全部CPU尚未归因。恢复流转占本控制窗outbox事件的51.1%，修正了初次尾窗100%的构成印象；该比例不是资源成本比例。

新增Stream仅10条，因此本次充分补齐的是全量轮询及低新稿负载的真实成本，尚未覆盖工作日大量正文、逐ticker判定与Runtime并行的峰值。IR及新展开源的实际列表失败另列，不以低输出换取低成本。37个隔离样本的Runtime消费位点、Case/任务头均不变；临时开关已关闭并应用，采集单元回到原53个休市单元，原Scheduler容器/镜像/重启策略及成功tick均已核对，四组业务配置摘要前后一致。

以下初次发现保留其原始口径；涉及当时版本、比例和资源数值时，以第12节的同版本受控对照补充，不将两次窗口直接拼成扩容前后或工作日压力测试。

当前系统已经具备实质性的分层减负：物理列表采集与正文/分发解耦，共享文章与逐 ticker 决策分开，跨库使用持久交接和幂等接纳，正文有受权限与语言约束的复用，重处理保留原始业务时钟，正式投递与展示投影分离。因此不能从“层数多、表多、后台任务多”直接推出这些机制可以删除。

在初次采样时的 **23个running ticker、680个启用且未墓碑化的绑定、121个启用源定义** 上，已观察到以下成本与正确性问题；本次补充修正见第12.5节：

1. **部分 IR 列表持续失败而高频执行。** 当前 29 个 IR 单元中 12 个头状态失败；其中 11 个入口在约5分钟日志尾窗内产生2,000条403/404失败记录，另一个是 HTTP/RSS 双路径失败。它首先是覆盖与稳定性问题，同时带来请求、日志及持久化成本。
2. **采集历史退役未形成有效小时汇总。** 三次元数据样本均为 `hours/interrupted`、`hours=[]`，`unit_hours` 当前为空；采集库约15.4 GiB，并在两个文件观察点之间净增长约22.1 MiB。尚未完成全部根因和容量趋势验证。
3. **能力恢复反复流转会传播到 CDC 与 Read。** 最新200条 Bus outbox 全是 `site_recovery_pending` 的 `READY ↔ FETCH_DUE` 转换，主要属于 Bloomberg；恢复机制有必要性，但无新增能力时的重复工作及其放大值得调查。
4. **低新增业务窗口中仍存在显著常驻成本。** Bus 短窗平均约107.7% CPU；连续约14分钟，投递处理计数不变，StorageLane 仍增加9,082次读取和208.3秒读线程 CPU。已证实成本存在，尚未将全部 CPU 归因到具体调用点。
5. **扩容的本地扇出成本已经很明显。** 24小时新增961个生产文章对象对应11,180个投递目标；Massive 的456个文章对象对应10,356个目标。负相关判定是维持覆盖的必要业务工作，不能把它们整体当作浪费。

当前生产能力的实际达成并非全部健康。“保持业务能力、覆盖和时效”需要同时保留既有业务合同，并识别现有失败；不能把故障下的低输出量当作优化后的低成本，也不能通过关闭源、减少订阅或放宽全文质量使指标变好。

本轮不提出具体改造、合并服务或删表方案，不估算尚无依据的节省百分比。调查价值和必要性见第10节，由用户审阅决定后续投入。

## 2. 初次基线：以实际生产安装版本为准（补充版本见12.2）

### 2.1 为什么不能使用本地主分支作为审查版本

初次勘察时，本地位于 `main`，HEAD为 `00ca24cf4`，落后本地已知 `origin/main` 50个提交，且存在大量既有修改、删除和未跟踪文件。生产宿主仓库 HEAD为 `0a858b7efc03b57baee2beee4ce50318c2782904`，但实际运行又采用角色镜像增量发布，**这个宿主提交同样不能替代容器安装文件**。本轮没有 fetch、pull、切分支、恢复删除文件或整理工作区。

已从运行容器的 `/app/src/doxagent` 读取 Collector、Bus、BODY、Site Access、API、Scheduler、Chrome Supervisor 七个角色的相关安装源码，保存473个文件及逐文件SHA256。第2—11节源码描述均指初次快照；本地源文件仅帮助定位入口。第12节另外使用05时段生产安装快照。取证前后相关容器镜像短摘要一致。

还发现两个有业务意义的角色差异，已比较实际文件：

- BODY 的 `live_repository.py` 在正文候选排序中额外优先 IR；Bus/Collector同名文件无此优先项。正文认领应以 **BODY安装版** 解释。
- Bus 的 `repository.py` 包含 `read_stream(headers_only=...)` 读取能力，Collector/BODY同名文件不完全相同。消费端读取行为不能套用其他角色代码。

这些差异证明需要按实际 Owner 认领行为；**本轮没有把差异本身判为错误部署**。

### 2.2 初次03时段运行镜像

| 角色 | 镜像摘要前12位 | 主要职责 |
|---|---|---|
| Collector | `456cf53721aa` | 独立物理采集与采集证据持久化 |
| Message Bus | `cbd7dac103e0` | Capture接纳、逐ticker判定、去重、正式Stream、闭市补扫兼容编排 |
| Content Enrichment | `9e163b9c699e` | 共享正文任务、抓取与结果提交、能力恢复后续工作 |
| Site Access | `fbe925b5df5a` | 网站策略、身份/出口路由、访问配额、挑战及恢复 |
| Chrome Supervisor | `d55858c58d0d` | 外部Chrome/Profile与原生进程、页面所有权生命周期 |
| API | `bf5af4fed19a` | ReadStore及实时采集事实组合查询、延后查询与目录 |
| Projector | `06aeb26ad7df` | 消费SourceOutbox并维护ReadStore |
| Read maintenance | `11d3b28c496b` | Read历史、内容和相关资源退役 |
| Runtime Scheduler | `0bbcf207a180` | 下游Runtime编排；仅作为边界与共享资源背景观察 |

完整镜像、启动时间、重启计数、挂载和白名单配置见 [production-inventory.json](../artifacts/audits/message_bus_lean_survey_20261206/production-inventory.json)。源码依据见 [source-manifest.json](../artifacts/audits/message_bus_lean_survey_20261206/source-manifest.json) 和 [production-src](../artifacts/audits/message_bus_lean_survey_20261206/production-src/)。

### 2.3 取数范围和干扰控制

- 优先读取安装源码、SQLite schema、当前配置/状态头和既有日志；没有对业务历史表做全量计数或内容导出。
- SQLite使用 `mode=ro`、`query_only=on`、短连接和进度中断。状态探针单条SQL预算1.5秒，后续大多收紧为0.5秒；元数据读取另设有限预算。中断即停止该读法，没有提高预算重扫。
- 配置读取121个源、697条绑定、24条监测状态；采集头1,567条。尾部物理轮次1,200条、逻辑轮次1,500条、初始outbox 800条，后续仅200条做回执归因。
- 24小时文章通过时间索引限取1,501行，实际961行，**未触及上限**；关联投递按每100个article key做主键前缀查询，取标量聚合，不导出正文。累计SQL执行时间约1.16秒。
- Site的3次不合适查询达到约0.5秒后中断；随后改用已存在的 `julianday(occurred_at)` 时间索引和活动target部分索引，分别在约0.013秒和0.077秒完成。前者失败不能当成正常业务接口必然超时的证据。
- 资源观察为3个cgroup快照、约50.48秒。CPU和I/O使用差值，不用容器启动以来累计值冒充短窗速率。
- DoxAgent概览接口仅作入口核对，返回 `freshness=STALE`，不用于本报告实时CPU、队列、覆盖率结论。没有为本轮触发昂贵的全目录24h重新聚合。
- Supabase仅查系统目录统计，未查业务明细。本链路的生产Owner存储实际为本地SQLite；不能因为有Supabase连接器就按Postgres设计解释事务和锁。

## 3. 业务职责、架构和依赖

```mermaid
flowchart TD
    C[版本化源定义 / 绑定 / 监测词 / 监测与日历状态] --> P[Collector物理计划与源适配器]
    P --> A[acquisition.sqlite3<br/>units / cycles / physical proof / captures]
    X[官方X长连接] --> A
    A --> B[CaptureBridge<br/>至少一次交接 + Bus幂等接纳]
    B --> L[共享文章与来源别名<br/>live_articles / live_origins]
    B --> D[逐ticker投递<br/>live_deliveries]
    L --> H[BODY Hub与最终发布者正文策略]
    H --> S[必要时Site Access<br/>身份 / 出口 / 配额 / 挑战恢复]
    S --> G[Managed浏览器或External Chrome Supervisor]
    H --> R[持久结果文件 + claim/version围栏提交]
    R --> L
    L --> D
    D --> F[准入 / 全文质量 / 正则 / 必要时JEV / 去重]
    F --> M[Raw / Standard / Stream及成员]
    M --> RT[Runtime消费与Case / W1 / W2 / W3]
    L --> O[同事务Source receipts + Outbox]
    D --> O
    M --> O
    O --> V[Projector / ReadStore / API / 前端与MCP]
```

图中箭头表达业务依赖；不是所有消息都经过浏览器或模型。Read投影不处于实时物理采集的同步等待链上。Runtime属于本轮的下游边界，交易执行内部不在勘察范围。

### 3.1 配置与四类入口

源定义描述入口与解析器、内容/访问策略、调度组、启用状态等；ticker绑定表达谁订阅、源参数及轮询合同；词表版本表达搜索概念、语言和分发相关性。三者不能合并成“一个网站一个定时任务”。

| 当前源定义分类 | 数量 | 业务职责及扩容关系 |
|---|---:|---|
| `by_ticker` | 37 | 公司专属或ticker入口。增加ticker通常增加物理入口；IR内部还按endpoint展开 |
| `by_search` | 5 | 按ticker监测概念构造QUERY/必要TAIL。搜索计划、语言和源例外决定物理工作量，不能只按ticker数估算 |
| `by_distribution` | 71 | 行业/主题入口共享发现，再对订阅该入口的ticker判断相关性。新增订阅不必新增一次同列表访问，但会增加本地目标 |
| `massive_distribution` | 8 | 更大范围的发布流，共享文章与正文，按各ticker专用Massive规则判定；当前路径是正则规则边界 |

上述121个定义都为enabled，不代表121个源此刻都在实际采集，也不代表全部健康。697条历史/当前绑定中680条启用且未墓碑化；监测状态23 running、1 paused（SMMT）。当前闭市快照1,567个持久单元中只有53个 `required=1`，其余1,514个为停用历史单元，不能当成1,567个并发任务。

### 3.2 采集适配与外部依赖

AdapterRegistry将HTTP/RSS、站内搜索、供应商接口、IR/SEC专项适配器、动态Crawler包等统一成列表结果，但保留各源合同。IR按公司多个endpoint独立推进；SEC有自己的披露入口与正文；官方X使用共享长连接，明确不生成普通轮询单元。IBKR新闻和Yahoo也有专门的流/循环与身份、时间解析路径。

最终发布者决定正文获取方式：Google/Yahoo/HuggingNews等发现入口不能替代发布者的订阅权限、语言和全文质量证明。RSS摘要、HTML预览、付费墙、PDF/官方文档和无需补正文的短消息，具有不同合同。外部依赖包括原站/CDN、供应商API、DNS/固定出口、Clash、Site Access RPC、Chrome/Profile认证、JEV服务；不能把其失败一概归于Parser。

主要依据：[Collector适配器](../artifacts/audits/message_bus_lean_survey_20261206/production-src/collector/message_bus_v2/adapters.py)、[采集Owner](../artifacts/audits/message_bus_lean_survey_20261206/production-src/collector/message_bus_v2/collection_plane/worker.py)、[正文服务](../artifacts/audits/message_bus_lean_survey_20261206/production-src/body/content_enrichment/service.py)。

## 4. 编排、调度、并发及必要性

### 4.1 Collector与日历合同

Collector主循环约100ms检查到期单元，每个物理key保留一个inflight；配置刷新与停止/撤权控制各有约1秒独立循环，历史退役每30秒在单独线程池推进。配置revision、语义日、首次开盘边界及Runtime pause/calendar override决定是否重编译，失败时保留最后已验证配置。

`Configuration.allowed()`同时校验源/绑定版本与enabled、ticker运行/暂停、源窗口、绑定窗口及日历/临时授权。IR、SEC和官方X有既有例外；带activation window的源也需单独解释。当前周末窗口53个有效轮询单元是29 IR、23 SEC、1 ASH，官方X另有连接。

不能把“周末仍运行”直接当成空转：IR/SEC披露和官方账号事实可以在常规交易时段之外发生。也不能从本次大部分源睡眠推导全源无条件7×24。本轮不改任何时间合同。

物理计划按可共享入口归并目标；Benzinga等还存在有界ticker批次。相位分散防止同秒集中，TAIL与HEAD分开，动态容量与每个真实请求的节奏/并发约束保留。共享列表成功不等于每个ticker各成功发起一次HTTP。

当前配置元数据的**理论需求**约18.25 request/s（IR15.9、SEC2.3、ASH0.05，含配置中的请求倍率），不是实测成功吞吐，也不包含官方X推送。此量在少量周末保留源上已不低，说明扩容成本应按真实endpoint/query/channel计算。

### 4.2 采集与业务处理的隔离

Collector先把物理轮次、检查点和新输入Capture持久化；不等待正文、相关性、下游Case或Read。未变化的列表仍留下采集证明，但通过input key及持久inputs抑制相同业务输入反复送入Bus。

CaptureBridge一次读最多8个待交接Capture，并行准备、经Bus StorageLane短事务接纳，再回写acquisition ACK。Bus使用 `collection_acceptances.capture_id` 与接纳结果同事务提交。因此Bus已提交、采集库ACK前崩溃时允许重送，业务上仍幂等。两个库的这些状态并非无理由的双写。

跨库保持至少一次而非宣称分布式原子事务。文章/输入版本、binding/terms版本、claim token、lease expiry与generation围栏负责拒绝过期执行者；旧观测重放也不能刷新准入时钟。

### 4.3 BODY与Site Access并发

- BODY Hub保持空闲槽持续领取，最多8个任务；等待慢任务不会卡住整个批次。claim候选按publisher公平推进，每publisher活动任务上限逻辑为2，前台与恢复/复查后台分开。BODY安装版额外优先IR。租约约每20秒续期，丢失后按既有租约恢复。
- 普通 `recheck` 生产配置为false，但首次正文、内容更新、`capability_resume` 仍有业务用途。不能因为复查关闭就取消恢复后补全。
- HTTP有分角色/循环的预算。Collector主要池24，Yahoo两个专用通道分别1，sweep1，BODY和Site各有更小池；之后还受源/发布者节奏限制。它们不是一个可直接相加为“全局并发”的数字。
- Site Access叠加站点、身份和真实导航配额，按SourceAccessScope选择身份及出口。BODY优先及Crawler有界推进、保留等待年龄、延期释放执行槽，解决的是时效与公平，不能用删掉准入层换取表面低延迟。
- Site设置读得browser max processes=8、pages=10、BODY pages=2、borrow=false。这些Owner/池限制不等于整个Supervisor中Chrome子进程数。Profile级生命周期还以各身份配置为准，不能统一套用一个idle值。
- Managed浏览器与External Chrome并存；Supervisor负责外部Chrome进程与持久Profile，访问Worker负责控制与业务页。维护/挑战页、普通业务页、身份与账号权限是不同生命周期，不能统一强杀或共享不兼容认证。

### 4.4 判定、模型、去重与投递

LiveDeliveryWorker按文章块准备和使用全部已准备目标，每轮有界32个目标、约0.25秒预算，并保留老工作推进机会。负向决策批量CAS，正向判定与正式发布关联提交。日志累计 `prepared_targets=used_targets=52,797`，本窗口没有重现“准备了却丢弃不用”的历史问题。

处理顺序保留来源停用/绑定、特殊日历记录、必要全文质量、监测词与语言、相关性、去重及正式发布边界。普通分发/特定Google路径可使用正则 OR JEV；模型不能否定已命中正则。Massive使用其专用规则，不进入该模型兜底。行业分发模型有首次发现后10分钟窗口；客户端每请求最多16个ticker问题，大于16分片且至多2个并行请求。Live模型文章并发也有独立限制。

同一文章可以服务多个ticker，但各ticker的相关性、词表版本、审计和正式Stream不能合并成一次全局判断。去重还区分文章身份、内容版本、同ticker已消费事实及高级文本相似性；正文复用与不重复产生下游交易事件是两个不同目标。

实时EXACT发布时间准入为30分钟，未来容忍与时区检查独立；DATE/UNKNOWN使用美东今天及昨天的日期合同；CLOSED_SWEEP使用冻结窗口，RELATIVE另有约束。重放时以原始observed_at为准，不能用“现在重新看见”延长时效。

依据：[准入合同](../artifacts/audits/message_bus_lean_survey_20261206/production-src/bus/message_bus_v2/admission.py)、[逐ticker处理](../artifacts/audits/message_bus_lean_survey_20261206/production-src/bus/message_bus_v2/live.py)、[JEV客户端](../artifacts/audits/message_bus_lean_survey_20261206/production-src/bus/message_bus_v2/jev.py)、[HTTP预算](../artifacts/audits/message_bus_lean_survey_20261206/production-src/collector/message_bus_v2/publisher_http.py)。

## 5. 数据结构、读写、事务与锁

本轮读取了实际SQLite schema，而非用本地migration推断已部署表。完整DDL见 [database-schema.json](../artifacts/audits/message_bus_lean_survey_20261206/database-schema.json)、[site-schema-settings.json](../artifacts/audits/message_bus_lean_survey_20261206/site-schema-settings.json)。

| 存储/核心表 | 主键/关键关系 | 写入者、读取者与业务用途 |
|---|---|---|
| acquisition `units` | `(binding_id,unit)`；state、generation、required、head_json | Collector更新；热状态头用于当前采集状态，完整checkpoint用于恢复。历史停用单元保留不等于仍执行 |
| `physical_cycles` | `run_id`；真实requests证明 | 每物理执行记录；区分真实发送、返回和列表验证。共享目标不能重复计为物理请求 |
| `cycles` | `run_id`，含binding/unit、due/dispatch/finish、status、证明JSON | 物理执行按目标留下逻辑覆盖证明，含SCHEDULE变更；覆盖、健康与退役读取 |
| `physical_checkpoints` | `identity`；units通过checkpoint_ref引用 | 共享checkpoint单独保存，避免每个目标持有完整副本；不能把head_json当完整恢复状态 |
| `captures` / `inputs` / `first_seen` | capture_id / input_key / identity | 新输入的持久交接、重复输入抑制和原始首次看见时钟；CaptureBridge读pending/ACK |
| `unit_hours` / `meta` | `(binding_id,unit,hour)` / key | 有限保留的统计封存、维护游标与当前配置/连接元数据 |
| Bus配置表及revision表 | source_id、binding_id、ticker、terms revision | 控制面写入；Collector和判定端读。bus_configuration触发器只为相关配置变化递增revision |
| `collection_acceptances` | capture_id | 与Bus接纳同事务提交；Capture重送去重，后续有48h候选退役 |
| `live_articles` | article_key；input_revision、result_ref、claim/lease、首次时钟等 | 共享正文工作与结果Owner；BODY认领/提交，Bus读结果。不是逐ticker独立抓正文 |
| `live_origins` | origin_key → article_key | 入口、canonical、provider alias与合并关系，保留同文章不同发现证据 |
| `live_deliveries` | `(article_key,ticker)`，含binding/terms、decision、standard_id、consumable_at | 逐ticker判定、幂等发布和审计；词表/正文版本变化时有限恢复 |
| `article_body_results` | fetch_key | 兼容正文结果/状态与跨入口受围栏复用；不能与live任务表简单当作完全相同实体 |
| raw/standard/observations/content revisions | 各业务ID；standard的raw_id唯一 | 事实版本、标准化及多级去重依据；保留审计和内容演化 |
| `stream_items` / `stream_members` / `consumer_offsets` | `(ticker,stream_offset)`唯一；成员关联standard | 正式可消费事件、顺序/成员完整性与消费进度。发布复用可能不新增Stream |
| `v2_source_receipts` / `v2_source_outbox` | receipt id / seq | 业务事务内触发器记录变化，Projector按水位消费；ack/pin/归档保证可重放 |
| `artifact` / `artifact_ref` / hold/exit相关表 | 内容摘要及Owner引用 | 内容寻址文件、引用与安全退役。正文外置减少JSON反复复制，但必须保留可达性和崩溃一致性 |
| Site策略/身份/认证/运行/恢复表 | 版本化heads、identity/scope、generation | Site Owner维护网站策略、权限、身份路由和恢复状态；不与消息事实Owner混合 |
| Site `access_events` / targets / solver jobs / summaries | event_id、allocation_id、job_id等 | 物理访问/复用/恢复探测、原生页所有权、供应商尝试账本和有限保留 |
| ReadStore当前/历史对象、commits、changes、metrics、checkpoints等 | 多源版本与快照关系 | Projector写、API读；24h视图/游标一致性与前端查询隔离。不是消息采集事实源 |

### 5.1 锁与事务边界

采集库使用WAL，进程内RLock串行短写，写事务 `BEGIN IMMEDIATE`、`synchronous=FULL`，有有限busy重试；collector执行文件锁防止两个Owner并行采集。keep-WAL anchor只保连接、不保持长读事务，避免每次短写都变成last-close checkpoint。

Bus同样WAL，Repository使用 `BEGIN IMMEDIATE`、`synchronous=NORMAL`、外键约束。StorageLane在**单进程事件循环内**排队写Owner，并分别限制读与内容准备并发各2；写优先级保前台，并有普通工作防饥饿。它不是全宿主的分布式写锁，不消除BODY/Bus/其他进程共享SQLite的物理单写者约束。

Lane写准入阶段busy timeout约100ms，未发生任何提交时可释放Lane并退避；若复合操作已经提交事实，则不能整体重放。线程取消后等待提交收拢，避免“协程取消但后台半写”。connection_scope复用只跨同一同步工作块，不跨await或外部网站等待。

BODY先把已获取结果写入持久spool，flush/fsync并原子替换，再用claim/input_revision围栏提交，成功后删除spool。它解决“下载成功但数据库竞争/崩溃后重新下载”，不是没有价值的额外文件层。

Site另有Profile单写、身份generation、页面allocation及原生进程PID/start-time围栏，防止认证损坏与误关不属于自己的页面。网络许可、浏览器占用和SQLite写锁应区分；本次未发现源码中把一次完整网站访问放进上述Bus写事务的证据，也未对所有异常分支作穷尽证明。

### 5.2 CDC及Read放大

部分业务行变化会在原事务内追加receipt与outbox，并更新head，之后再映射成Read对象/历史/指标。触发器已有字段变化条件，采集技术旧表也有retired跳过逻辑；不能认为所有heartbeat都无条件投影。

但字段条件仍可能让恢复状态转换持续传播。Projector尾部记录多次出现48个 `bus:live_articles` event → 96个record；这与最新outbox中的恢复往返一起，形成可观察的下游工作量。没有据此推断每个record都是不必要的。

ReadStore实际指向 `/data/read/serving-v4-20261018/v2.sqlite3`，API配置使用active.json，其他路径有兼容链接；不能读旧库后宣称生产数据缺失。本次某一时点Bus head/checkpoint均为15,243,135，说明该时点已追平，不能证明历史无缺口或所有查询fresh。

## 6. 缓存、连接和资源生命周期

| 机制 | 已看到的边界/用途 | 本轮评价 |
|---|---|---|
| 编译配置缓存 | 配置revision、日历/pause等变化才重编译；独立撤权读取 | 保留停止能力与避免重复编译，不能把两类检查一概合并删除 |
| HTTP连接/客户端 | 分role、loop和publisher管理，带限流、响应体上限与关闭流程 | 需要区分连接复用、上游CDN缓存和列表不变，不把缓存命中当新到站成功 |
| 采集input/checkpoint复用 | 同列表可留下物理证明但不重复向Bus发送完整输入 | 已有减负，不应重复提出“所有列表不变也要重走全文”式审查假设 |
| 共享正文与canonical复用 | locator + access scope + language、内容hint及兼容性 | 不能跨权限/语言错误复用，也不能以缓存为由漏掉内容更新 |
| Live内容内存缓存 | 最多16项、约2MiB，支持共享只读/必要copy | 有界；没有证据证明其是内存主要来源 |
| 高级去重缓存 | TTL12h、每ticker cap1024、总cap10000、正文池32MiB、有比较预算 | 复杂性有去重与下游正确性价值，不能按代码行数裁剪 |
| Site相同访问共享/短缓存 | 同key in-flight共享，默认短缓存与32MiB容量围栏；失败/延期有分支 | 窗口、权限和访问证明要保留，缓存TTL不能无条件换成更大值 |
| BODY租约与spool | 崩溃恢复、已下载结果优先复用；延期释放执行槽 | 必要；普通recheck关闭不代表恢复任务应关闭 |
| Chrome/Profile/page池 | Managed/External分开；idle、purpose、身份/出口、挑战/维护围栏 | 要核实真正活页和Owner，不能用历史target记录数当浏览器数量 |
| 采集历史退役 | 成功原始轮次约2h候选、失败约72h、小时汇总约7天；分阶段有界提交 | 合同存在，但本次小时封存中断，实际执行效果未达成，需要继续调查 |
| Read与transport/native退役 | 游标、快照、消费者水位、pins、artifact引用约束 | 保护可重放与查询一致性；不能直接删除“旧JSON/重复表” |
| API目录/延后查询 | 单个查询进程、成功结果复用；大目录轮次读取最多4线程、独立连接、25s协作中断，目录预算35s | 已有隔离与修复；本轮未触发全量重算，也未重新宣称冷读性能已稳定 |

API目录过去的42秒构造及2026-12-04修复见 [历史报告](source-catalog-query-timeout-repair-20261204.md)。它说明该路径值得保留关注，但不是12月6日再次实测超时。当前安装版确有上述4分片实现。不能把已修复的失败缓存问题重复写为当前已证实故障。

## 7. 实际工作量与性能

### 7.1 扩容后的文章与投递工作量

窗口：UTC `2026-12-04 19:14:44` 至 `2026-12-05 19:14:44`，即北京时间12月5日03:14至12月6日03:14。它覆盖部分正常交易日及闭市时段，**不是一个完整交易日，也不是高峰性能承诺**。

这是按 `live_articles.first_seen_at` 选取的新文章对象队列，包含不同结果和后续当前状态；不是全市场已发布文章总数，也不包含所有更早文章在本窗发生的恢复工作。关联950个文章有delivery组，11个没有匹配delivery组；本轮没有将后者武断认定为丢消息，可能涉及合并/拒绝等路径，需沿具体对象再确认。

| 模式 | 新文章对象 | 逐ticker目标 | 当前PUBLISHED目标 | 当前IRRELEVANT目标 | 当前NO_PUBLIC_BODY目标 |
|---|---:|---:|---:|---:|---:|
| by_ticker | 122 | 124 | 118 | 0 | 0 |
| by_search | 249 | 240 | 75 | 23 | 0 |
| by_distribution | 134 | 460 | 129 | 311 | 20 |
| massive_distribution | 456 | 10,356 | 30 | 8,156 | 2,168 |
| 合计 | **961** | **11,180** | **352** | **8,490** | **2,188** |

还有150个目标处于上述三类以外的状态，表中不是完整状态枚举。352个PUBLISHED目标对应301个有consumable_at的文章组；PUBLISHED可能复用已存在Standard/Stream，**不能据此说新增352条Stream或Runtime Case**。

Massive贡献约92.6%的目标，平均每文章约22.7个目标。这是扩容后清楚可见的本地工作尺度。共享BODY避免了把10,356个目标全部变成10,356次正文下载；相反，逐ticker负判断与留痕也不因没有发布就失去业务价值。

### 7.2 当前正文结果与长尾

961个对象当前为FULL614、SHORT_FULL13、PARTIAL26、UNAVAILABLE269、NOT_APPLICABLE39。去除NOT_APPLICABLE后的当前完整结果为627/922，约68.0%；这是本次**文章首见队列的结果构成**，不冒充前端正式24h FULL率，也不等于消息覆盖率。首次结果与当前结果已分开保存。

| 代表源 | 文章对象 | 当前FULL/SHORT_FULL | 有发布的文章组 | `fetch_total`累计 |
|---|---:|---:|---:|---:|
| Google News Search | 248 | 89 | 74 | 390 |
| BusinessWire Massive | 107 | 107 | 14 | 107 |
| GlobeNewswire Massive | 106 | 103 | 9 | 110 |
| PRNewswire Massive | 85 | 85 | 1 | 85 |
| Financial Times Massive | 57 | 2 | 0 | 63 |
| Bloomberg Massive | 33 | 0 | 0 | **2,552** |
| 官方X | 28 | 0（均不适用） | 26 | 0 |
| IBKR News | 20 | 20 | 20 | 0 |

`fetch_total`总计3,627，Bloomberg占约70.4%。但源码中它按 `max(fetch_round, network_flag)` 等执行语义累加，**不是物理HTTP/导航、供应商调用或计费次数**；各文章计数也可能包含其首次发现后的多次恢复。IBKR已有正文而fetch_total为0同样不代表没有业务工作。

当前cache_total为0，不能据此认定系统完全没有正文共享、canonical合并、HTTP缓存或输入复用。这个字段只覆盖特定结果复用记账。

### 7.3 时延拆分

| 口径 | 有效样本 | 均值 | P50 | P95（nearest rank） | 最大 |
|---|---:|---:|---:|---:|---:|
| 首次discovered → 首个consumable，仅realtime非负差 | 298 | 7.27s | 3.47s | 17.86s | 511.35s |
| article首见 → initial_result，含失败/已有正文等首次处理结果 | 922 | 8.87s | 3.63s | 35.68s | 93.06s |
| initial_request → initial_result，仅两端时钟齐备 | 658 | 3.42s | 1.03s | 10.31s | 20.79s |

三个分母和业务含义不同，不能相减得到严格串行阶段耗时。前者只代表成功可消费文章的内部链路，未覆盖从原站首次公开到发现的漏报、失败和全部长尾。缺失时钟不补0。

301个发布文章组中3个consumable早于当前discovered，涉及Yahoo、Google和Barron's，已单独保留并从上表排除，未截断成0。跨入口已消费复用是可能解释，但本轮没有逐个闭合，不能据此计算“负延迟”。511.35秒长尾来自一个Decrypt文章对象，不能用总体P50掩盖。

本轮不公布“源发布时间→Bus”的统一SLA：EXACT/DATE/RELATIVE/UNKNOWN、入口自身时间与真实Web首次可见性不同；抽取到EXACT字段也不等于已经复核原站首发。源覆盖率还需要正确的轮次机会、替代路径OR、必要组AND及真实列表证明，不能用本次成功样本百分比代替。

### 7.4 当前采集成功与失败

UTC约19:08的53个有效单元头中41 succeeded、12 failed。对应最新1,200个物理轮次约覆盖72秒，内有1,261个请求证明：403共505、404共36、200共431、304共284、302共4、未带状态1。304是否证明fresh listing由原适配器与checkpoint合同决定，本轮不将全部200/304直接称作业务成功。

同窗1,500条逻辑轮次尾部中，IR CAPTURED685、FAILED635、DISPATCHED5；SEC CAPTURED161、DISPATCHED9；ASH CAPTURED5。它是按尾部行数取样，不是完整时段调度达标率；未结束的DISPATCHED不是既定失败。

当前无pending Capture、无PENDING/L2_DUE delivery；后续带production且排除普通recheck的FETCH_DUE/FETCHING查询也为空。早先通用活动BODY查询命中的101条主要是旧测试recheck，不能算生产实时积压。这个时点没有积压不证明业务高峰不存在积压。

## 8. 资源、存储与稳定性

### 8.1 约50.48秒cgroup窗口

CPU 100%约等于占满一个核，宿主有8核。memory.current包含该cgroup计入的缓存，不能等同进程堆或Docker展示的减cache内存。I/O为cgroup块设备写入差值，不能直接等于SQLite文件增长或物理盘磨损。

| 角色 | 平均CPU | 窗末memory.current | 窗末swap | 块写MiB/s |
|---|---:|---:|---:|---:|
| Collector | 25.1% | 2,686.5MiB | 37.4MiB | **2.551** |
| Bus | **107.7%** | 194.4MiB | 16.2MiB | 0.068 |
| BODY | 14.6% | 764.2MiB | 2.8MiB | 0.075 |
| Site Access | 52.1% | 1,463.9MiB | 71.2MiB | 0.004 |
| Chrome Supervisor | 12.3% | 3,985.4MiB | 828.9MiB | 0.057 |
| Projector | 5.1% | 170.3MiB | 2.3MiB | 0.294 |
| Read maintenance | 8.8% | 83.6MiB | 3.3MiB | 0.117 |
| API | 1.2% | 1,135.5MiB | 1.4MiB | 接近0 |
| Runtime Scheduler（边界背景） | 158.3% | 3,384.4MiB | 0.2MiB | 0.030 |

这只是一个闭市短窗，不能外推全天费用、工作日高峰或可节省CPU总量。Scheduler与Worker还承担其他业务，不能把它们整个成本归入消息源。

宿主约31GiB内存，初始MemAvailable约17.8GiB，swap2GiB已用满；本窗仅增加52页swap-in、无swap-out，内存PSI的avg10/60为0，**没有证据证明正在严重换页抖动**。Chrome cgroup累计oom_kill=1，窗口内未增加；其发生时间和触发工作未确认，不称作本轮新OOM。

Supervisor进程快照有121个Chrome进程、11个Xvfb、22个crashpad；它们包含浏览器子进程，不能当作121个独立浏览器。另一次cgroup pids约千级，包含线程，亦不能这样解释。

### 8.2 数据文件与退役

| 文件 | 初次主文件大小 | 说明 |
|---|---:|---|
| acquisition.sqlite3 | 15.406GiB | freelist=0页；WAL当时约数百MiB，随活动变化 |
| bus.sqlite3 | 13.315GiB | freelist=265,904页，约1.01GiB可复用页；不是直接可释放磁盘空间 |
| 活跃ReadStore | 27.534GiB | 当前/历史、快照与派生事实共存，非全部归本链路所有 |
| Site registry | 约2.1GiB | 策略、身份、访问事件与治理生命周期数据；未全量归因 |

采集主文件从约03:06 schema取证到03:18后续取证增长23,203,840字节，约22.1MiB；Bus和Read主文件大小未变，不代表它们没写入，可能复用页或写WAL。Collector短窗块写约2.55MiB/s也不能当作数据库每天净增长速度。

根文件系统约373.4GiB总量，最终可用约24.8GiB，使用率94%。这是当前容量余量事实；本轮没有盘全量扫描，不能将所有已用空间归因到消息源，更不能计算准确耗尽日期。

### 8.3 维护与查询稳定性

采集retention三次观测（UTC约19:08、19:11、19:18）均hours中断、未封存小时；physical每轮扫描512条但本次deleted=0，游标仍推进；small阶段也有独立inputs退出。说明是**局部退役失效，不是整个维护完全不运行**。

小时候选选择的EXPLAIN显示 `cycles_schedule(status=?)` 后使用临时B-tree排序。本轮没有执行该大历史候选语句；计划与Owner的自然中断相互支持“选择路径成本值得调查”，尚不足以宣称这是唯一根因。最老physical证明仍到11月30日；最老SCHEDULE在10月，后者可能是必要历史配置锚，不能按年龄直接删除。

Read GC日志在有界预算下有成功删除，也多次出现interrupted，另有database is locked。这证明维护成本和竞争存在，不证明业务发布被锁住；采样Bus写计数没有增长，无法用此窗验证高峰写锁影响。

Site活动target索引返回854条尚非CLOSED/LOST的记录：LIVE212、ALLOCATING311、CLOSE_PENDING331。它们是持久所有权记录，**没有逐条核实原生target是否仍存在**，因此只能列为生命周期一致性待查，不能报854个活页或确定泄漏。Profile/identity各取600条即触及上限、scope取200条触顶，均为样本下界，未获取总数。

21条恢复记录中13 RESOLVED、8 BACKOFF；近300条按时间索引读取的Site事件主要是恢复PROBE（124开始、124结束）和DUPLICATE_EXIT52，跨度约6小时27分钟，并不是300次新业务访问。恢复探测对重新获得源能力有必要性，但需与业务请求、复用和付费求解成本分别归因。

## 9. 初次问题发现与待验证解释（补充修正见12.5）

### F1. IR持续失败与高频失败成本——已证实，根因未闭合

当前失败入口：COHR corporate/financial、RKLB IR、SNOW、XENE、PRAX、RGNX、CGEM、USAR、GPCR、KOD、ABSI。RKLB头为HTTP/RSS双失败，SNOW日志为404，其余所列单路日志多为403。

2,000条自然日志位于UTC19:05:05—19:10:13，其中COHR两个1秒入口各308条，其余约2秒入口各153/154条。多个入口最后成功集中在UTC09:57—09:58，SNOW为01:51。**这发生在本轮采样前，不能用12月4日短窗成功否认现在失败。** 时间聚集可以指导排查共享依赖，但不能证明一定是出口、WAF或统一代码原因。

现行Collector对普通ValueError会推进到下一目标周期，额外退避依赖显式retry_not_before等来源。本窗口客观存在快失败、请求、记录与重复日志的成本。调查应同时看恢复及时性与覆盖，不能直接将高频轮询降低当作修复。

### F2. 采集小时退役中断与库增长——局部失效已证实

证据为三次retention头、空unit_hours、15.4GiB文件及短窗净增长。候选查询计划提供了调查入口，但尚未测出历史量、索引/JSON/排序分别耗时、每类表占用、生产高峰下退出吞吐及与输入速率的差额。

存在降低历史选择/封存/退出成本的价值，但必须保留覆盖证明、原始失败诊断窗口、配置锚、未结束轮次、Capture未确认引用和精确统计。不能因为汇总坏了就删掉原始证据。

### F3. 能力恢复往返与写入/投影放大——反复工作已证实，必要频度待查

最新200条outbox中，Bloomberg95条FETCH_DUE、95条READY，Google各5条；均为capability_resume且last_error=site_recovery_pending。没有把普通recheck重新打开。

“等待恢复后补全文”有业务必要性；但此处反复发生的状态、checked_at及pending边界变化，会追加receipt/outbox并让Read重复映射。在新文章已少、正式投递无增量时仍持续发生，值得核对每轮是否获得新的能力事实、下一次资格如何决定、恢复尝试与下载次数如何区分。33个Bloomberg对象的高fetch_total是额外线索，不能直接当到站成本或收费。

### F4. Bus低业务增量时的读取与CPU成本——已证实，调用归因未完成

UTC18:56:09—19:10:11日志的prepared/used targets、article_blocks、decision commits等均完全不变；StorageLane读取+9,082、读CPU+208.34s，writer_attempts/backoff没有增加。恢复兼容泵、Live投递查询、Capture ready、配置revision等都存在周期读取；它们确保崩溃恢复、外部写入和控制可见性，不宜直接全部停掉。

代表性 `intake_ready` 和Live PENDING查询在独立只读探针各约7ms/10ms，并未复现单条极慢查询。**不能把Bus约107.7% CPU全部归于这两条SQL或全部归于SQLite锁。** 下一轮需要低开销调用级归因及正常负载对照，再判断哪些读取可以做得更少。

### F5. 扇出及正文结果分布使“按消息条数看成本”失真——成本结构已证实

Massive目标数占92.6%，但发布目标仅30。这里同时有必要的负相关判断和全文失败前置阻断，不能用“几乎不发布”证明该源无价值。应保留其潜在召回与正确性，分解每文章共享成本、每ticker增量成本、每次规则/模型/事务成本。

Financial Times/Bloomberg低FULL与Google多UNAVAILABLE提示：任何吞吐改进都需要同时看未拿到正文的工作，不能只看成功文章P50。FT无发布也不能单独归因于低FULL——仍可能存在不相关等原因。

### F6. Site生命周期与常驻资源——潜在空间，未证实泄漏

累计OOM、Chrome内存/swap、活动target记录及较多恢复探测支持进一步关注。缺少当前页面实际存在性、身份必要性、最近业务使用、挑战/维护持有者、闲置释放与原生进程核对，不能据此合并身份、缩小池或清Profile。

### F7. 指标和费用归因仍不足——边界已证实，不能宣称节省金额

已有数据能描述资源、状态流转和部分执行轮次；本轮没有供应商账单、JEV逐文章费用、代理/带宽计费和云盘归属。抽取的部分solver job cost为空，不能按0。DoxAgent概览中的全应用API token费用也不能当消息源板块费用。

文章时钟的3个负差、11个无delivery匹配、fetch_total语义、缓存记账范围和STALE元数据都要求明确口径。当前没有“监测扩容前/后相同市场流量、相同版本”的对照，不能给扩容线性系数或收益承诺。

## 10. 进一步调查价值与必要性（供审阅，不是实施排序）

本表保留第一轮调查方向，结合05时段补充更新成本依据；没有为用户预先确定投入优先级。第12.4—12.5节还记录新展开源的列表失败及其覆盖约束。

| 方向 | 价值初判 | 已有依据 | 需要回答的下一层问题 | 业务约束与调查必要性 |
|---|---|---|---|---|
| IR失败与失败执行成本 | 高 | 12个失败头、高频403/404、最后成功时钟 | 各入口失败层、共享依赖、实际恢复资格与重复工作的构成 | 覆盖已受影响，调查必要性高；不得以降频/停源换绿灯 |
| 采集历史选择、汇总与退役 | 高 | 三次hours中断、汇总空、库增长与写速率 | 输入/退出速率、冷/热数据、候选计划及每阶段预算消耗 | 容量余量有限，调查必要性高；需保留证据、恢复与统计合同 |
| capability_resume及CDC/Read传播 | 高 | 初次200条往返；全量窗口恢复事件1,408/2,756（51.1%），涉及376个文章key；占比非成本比 | 每轮新获得的能力信息、任务/网络/收费定义、重试资格来源 | 可能跨进程放大；恢复时效与全文质量必须保留 |
| Bus空闲及兼容恢复读取 | 中高 | 无处理增长仍9千读取/208s读CPU；Bus短窗>1核 | 哪些调用消耗CPU、固定开销与随历史/订阅增长开销各多少 | 低开销归因有必要；不能假设兼容泵无业务价值 |
| 扇出准备/规则/批量留痕 | 中高，取决于高峰 | Massive每文章约22.7目标，负判定占多数 | 每目标增量CPU/读写、业务高峰量、规则编译及版本失效频度 | 当前已有文章块及批量优化，应先证实新瓶颈，不重复修旧问题 |
| Site/Chrome执行及生命周期 | 执行成本价值已获实测支持；泄漏仍待证 | 全量后续Site/Chrome约112.9%/79.6% CPU；初次854条未关闭记录、历史OOM及恢复探测 | 原生target与持久状态是否一致、真正闲置/必要保留占比 | 需只读小范围核实；不清身份和认证现场 |
| 目录24h聚合与Read维护 | 中，当前性能待验证 | 当前源码预算/分片、历史慢读、GC局部中断/锁 | 冷读/并发读的实际开销、维护吞吐和业务影响 | 后续选一两个代表请求即可；本轮不为凑指标触发全量扫描 |
| 金额与端到端口径 | 横向基础能力 | 缺少账单、计数非物理、负时钟差 | 单位请求/恢复/文章/目标的可归属成本与真实时效分母 | 先利用既有账本和时钟；本轮不设计新观测平台 |

本轮有依据地识别了这些方向，没有穷尽所有源、异常分支或全部根因。尤其没有证明可以删除任一调度、队列、租约、缓存、CDC或历史机制；下一轮应围绕用户选定方向做针对性勘察，再讨论方案。

## 11. 证据入口与可复核性

证据总目录：[artifacts/audits/message_bus_lean_survey_20261206](../artifacts/audits/message_bus_lean_survey_20261206/)。未保存认证值、Cookie、生产环境完整变量、账户私密配置或付费全文。

| 证据 | 用途 |
|---|---|
| [production-inventory.json](../artifacts/audits/message_bus_lean_survey_20261206/production-inventory.json)、[final-container-baseline.txt](../artifacts/audits/message_bus_lean_survey_20261206/final-container-baseline.txt) | 实际镜像、进程入口、挂载、白名单配置及结束时版本核对 |
| [source-manifest.json](../artifacts/audits/message_bus_lean_survey_20261206/source-manifest.json)、production-src各角色 | 实际安装源码、SHA及角色差异 |
| [database-schema.json](../artifacts/audits/message_bus_lean_survey_20261206/database-schema.json)、[site-schema-settings.json](../artifacts/audits/message_bus_lean_survey_20261206/site-schema-settings.json) | 实际表、索引、触发器、文件大小与设置 |
| [state-sample.json](../artifacts/audits/message_bus_lean_survey_20261206/state-sample.json)、[followup-sample.json](../artifacts/audits/message_bus_lean_survey_20261206/followup-sample.json) | 配置、单元头、尾部轮次、当前队列、SQL/计划/耗时和中断 |
| [timestamped-logs.json](../artifacts/audits/message_bus_lean_survey_20261206/timestamped-logs.json)、[bounded-logs.json](../artifacts/audits/message_bus_lean_survey_20261206/bounded-logs.json) | IR失败计数、Bus累计计数差、Projector与GC自然日志 |
| [resource-window.json](../artifacts/audits/message_bus_lean_survey_20261206/resource-window.json)、[chrome-process-counts.json](../artifacts/audits/message_bus_lean_survey_20261206/chrome-process-counts.json) | cgroup差值、PSI、换页及进程类型 |
| [article-window.json](../artifacts/audits/message_bus_lean_survey_20261206/article-window.json) | 有限24h首见文章及按key关联的投递标量 |
| [site-sample.json](../artifacts/audits/message_bus_lean_survey_20261206/site-sample.json)、[site-indexed-sample.json](../artifacts/audits/message_bus_lean_survey_20261206/site-indexed-sample.json) | 被中断的读法、索引窄读、恢复/target状态；样本上限如实保留 |
| [final-metadata-sample.json](../artifacts/audits/message_bus_lean_survey_20261206/final-metadata-sample.json) | 最新200条outbox归因、第三次retention和文件大小 |
| [analysis.json](../artifacts/audits/message_bus_lean_survey_20261206/analysis.json)、[analyze.py](../artifacts/audits/message_bus_lean_survey_20261206/analyze.py) | 本地可复算统计、分母、nearest-rank分位、资源差值和源码manifest |

初次报告数字已按原始证据复算。初次脚本用于有限只读取证和本地分析；第12节的补充观察器另有受控开关及恢复留痕。未运行应用开发测试或注入测试数据；没有安装新的生产后台服务，也未改动其他会话文件或changelog。

## 12. 补充：全量临时轮询、Runtime隔离下的真实负载观察

### 12.1 执行边界、隔离与恢复

本节是同一轮基础勘察的补充，不是专项排查或优化实施。经用户明确选择，**观察期间阻断Runtime消费，消息保留在Bus，恢复后按原闭市流程处理**；没有删除或跳过消息，也未改消费位点。

历史入口确认见[临时采集说明](message-bus-temporary-collection-20261026.md)及[发布回执](message-bus-temporary-collection-production-release-20261026.md)。本次又读取实际安装的 `collection_override.py`、Collector配置及Scheduler接入代码：采集开关仍保留，但它本身不禁止Runtime inbox接纳，不能仅开启此开关就宣布隔离完成。

复用生产发布工具的 `stop_idle_scheduler`，以SIGUSR1请求Scheduler在Owner锁保护、无在途future/effect时协作退出；不强杀，不暂停交易执行器。随后使用原 `CollectionControl.update`，不重建Repository schema，不改共享交易日历、订阅、周期、监测词或身份/出口。观察器为一次前台进程，`finally`撤销自己的临时授权并调用原 `resume_scheduler`；没有新增常驻服务。

| 操作/阶段 | 北京时间 | 事实 |
|---|---|---|
| Scheduler协作停止 | 05:11:15 | 原容器正常退出，原重启策略unless-stopped被记账 |
| 隔离基线 | 05:11:15—05:13:15 | Runtime同样停止，53个原休市单元继续运行 |
| 临时采集开启 | 05:13:16 | revision 8；35分钟自动到期保护；无ticker/source额外缩窄 |
| 全量观察 | 05:13:17—05:43:17 | 约30.00分钟；前5个分钟区间与后续区间分列 |
| 临时采集关闭 | 05:43:18 | 既有Owner追加关闭回执；允许在途和持久处理收尾 |
| 隔离收尾 | 05:43:17—05:46:18 | 约3分钟，观察到单元退出及工作收拢 |
| Scheduler恢复 | 05:46:19 | 同一容器、同一镜像，恢复原unless-stopped策略 |

原临时采集记录为早已EXPIRED的revision 7，effective=false；结束后为明确关闭的新revision，effective=false。恢复的是原来的运行资格，不伪造旧revision或覆盖审计历史。source_definitions、ticker_source_bindings、ticker_monitoring_states及ticker_monitoring_terms四组全行有序摘要在前后**完全一致**。

隔离期所有37个样本中Scheduler均停止，消费offset、Case头和任务头均保持不变；没有观察到queued/running Worker Job或待执行Runtime effect。新消息在Bus产生，不能将这些消息误写为当场完成Runtime研判。恢复后的正常接纳是用户允许的后续行为。

恢复后另行读取的健康快照最后成功tick为北京时间05:47:47，`admission_degraded_reason=null`；本次跟踪的13个角色均为原容器和原镜像并处于运行状态。健康文件同时列出30个未补偿maintenance failure，本次未追查其历史来源，因此只确认Scheduler已恢复成功tick，不将整个Runtime宣告为零故障。

### 12.2 新生产版本及负载代表性

两次勘察之间生产发生了其他发布，因此没有沿用03时段镜像，也不把其变化归于本次开关。新基线Collector `c85bc91c55b3`、Bus `80aff4589f57`、BODY `197955c54eeb`、Site `ff1ce950a82e`、Scheduler `d8847b0b47aa`。本节的开关前后对照使用同一新版本、同样隔离Runtime的条件；完整镜像与源码摘要另存。

本次保存355个相关安装文件；与初次快照的共同路径中有13个文件发生变化，清单见changed-from-first-survey.json。已核对的差异包括：Collector/Bus部分仓储文件补齐IR优先排序，Collector流读取补齐headers_only，source_rounds增加整倍数子轮次SQL归约，Bus内IR路由/双路节奏/预算分类和Read outbox治理也有变化。后几项不能自动当作独立Collector正在执行的路径；角色仍有安装差异，应以实际Owner文件解释。因此第2节的“仅BODY含IR优先排序”等描述限于03时段；本次数据不用于衡量这些外部发布的收益。

实际展开覆盖**23个ticker、117个普通轮询源**，物理计划单元444—445、必需逻辑单元843—844；变化对应一个ONDS/Calcalist TAIL的运行资格变动，未手工缩减配置，不将这个变化算作优化收益。官方X长连接另计；HKEX/Akeso/AES等无此刻有效普通轮询资格的入口没有被绕过原合同强行启动。SMMT继续暂停，窗口内没有SMMT采集单元。配置理论请求需求约38.22—38.23/s，原休市基线约18.25/s；这是计划需求，不是成功覆盖率。

按逐分钟有界记录，完整运行区间包含92,070条逻辑执行记录（排除SCHEDULE）和67,011个物理账本请求项；未触及6,001行的单次上限，诊断查询错误数为0。另按实际控制窗口复核得到67,038项，全部标记为TRANSPORT_SEND，其中list_validated=53,226；与分钟统计的边界略有不同。它们是Owner记录的传输发送证明，并非独立抓包；不能直接当成功覆盖率、去重后的文章数或收费次数。HTTP状态构成为{'200': 39296, 'None': 2089, '304': 12005, '403': 12639, '404': 888, '302': 90, '301': 15, '429': 15, '401': 1}，None还包括SDK等非HTTP传输，不能全部视作HTTP故障。

逻辑记录按派发时间、物理记录按完成时间划窗，两者分母不同。分钟内尚未完成的DISPATCHED不会直接算失败；收尾后另外对实际控制窗口作有限时间索引对账，终态/在途构成为{'CAPTURED': 76620, 'FAILED': 15545}，与分钟快照分开保留。

**全量轮询已经被观测，工作日新闻高峰仍未被复现。** 这一窗口有10条新增Stream item，按首见时间范围得到27个文章对象、362个ticker目标、10个当前PUBLISHED目标及8个有consumable时钟的文章组。PUBLISHED可复用既有Stream，目标数不等于新增事件数。文章当前结果构成为{'FULL': 20, 'UNAVAILABLE': 7}。此对象队列还不包含更早文章在本窗发生的全部恢复工作。

该小队列首见到初次正文结果27/27有时钟、无负差，P50 4.052秒、nearest-rank P95 93.020秒、最大119.084秒，FULL及UNAVAILABLE均保留。按文章聚合的最早discovered到最早consumable仅8组有完整时钟，另19组无consumable；这8组P50 2.791秒、P95/最大77.059秒。后者只描述已可消费子集，不是全部文章成功时效，更不是原站发布到Runtime/交易的延迟。362个目标中当前jev_result非空为11个，不能换算为11次新增模型调用或费用。

因此本次主要补齐全量列表取网、解析、采集证据写入、浏览器与控制/恢复底座成本，并得到真实但较低的新文章处理量。不能用它宣称行情活跃时的大量BODY/JEV/相关性扇出、Runtime并行下事务竞争或正常交易日端到端P95已经验证。

### 12.3 CPU、内存与块I/O

CPU 100%为一个核；“前5区间”约5.06分钟，后续约24.94分钟。“稳态”仅表示本窗口启动阶段之后，非长期稳定性结论。cgroup内存含缓存，不等同Python堆。

| 角色 | 隔离基线CPU% | 前5区间CPU% | 后续CPU% | 全量峰值cgroup内存GiB | 后续块读MiB/s | 后续块写MiB/s |
|---|---|---|---|---|---|---|
| Collector | 21.8 | 76.3 | 74.0 | 1.19 | 0.291 | 7.013 |
| Bus | 110.6 | 100.5 | 96.6 | 0.17 | 0.002 | 0.076 |
| BODY | 16.7 | 21.2 | 15.8 | 0.27 | 0.013 | 0.090 |
| Site Access | 47.7 | 138.2 | 112.9 | 4.19 | 0.084 | 0.229 |
| Chrome Supervisor | 11.2 | 156.7 | 79.6 | 8.22 | 0.160 | 0.544 |
| Projector | 4.4 | 6.3 | 5.1 | 0.12 | 0.024 | 0.386 |
| Read GC | 9.8 | 6.2 | 9.1 | 0.12 | 0.002 | 0.119 |
| API | 1.1 | 1.3 | 1.2 | 0.57 | 0.000 | 0.000 |

上述消息链路角色合计由基线约2.23核，变为前5区间平均约5.07核、后续平均约3.94核。新增CPU主要落在Site/Chrome与Collector，Bus没有随本窗轮询量同比上升。不能据此认定其中任一工作多余；真实列表获取与身份隔离有业务必要性。

![全量采集运行曲线](../artifacts/audits/message_bus_load_supplement_20261206/load-resource-profile.png)

宿主全量期间最低MemAvailable约15.06GiB，上表全部角色新增oom_kill均为0；Supervisor初始已有累计oom_kill=1，本窗未增加。全量阶段pswpin/pswpout增加1052/46066页，主要换出发生在前5区间；后续阶段分别仅增加117/0页。swap占用接近上限不等于持续严重抖动，应结合实际PSI。此次没有获得长时间内存平台或峰值新闻到来后的内存保证。

Collector持续块写明显高于休市基线，是扩容后的真实持久化负载。主文件净增长另列：

| 主文件 | 2分钟基线增长MiB | 全量阶段增长MiB | 收尾阶段增长MiB |
|---|---|---|---|
| bus/acquisition.sqlite3 | 3.70 | 165.86 | 6.22 |
| bus/bus.sqlite3 | 0.00 | 0.00 | 0.00 |
| read/v2.sqlite3 | 0.00 | 0.00 | 0.00 |

块写包括WAL/检查点及已有页重写，不能换算为每日净增量；主文件不增长也不代表没有读写。根盘可用空间及WAL同时保留在每个原始样本中。本轮没有做表尺寸全扫描、checkpoint、VACUUM或清理。

### 12.4 成本来源：比初次观察更明确的部分

**浏览器列表访问是本次新增成本的重要来源。** 正式Site Access账本中ACCESS_RESULT共3314条，purpose分布为{'BODY': 76, 'CRAWLER': 3238}。这与“只要消息没发布就几乎没工作”的认识不同；大量成本发生在发现有无新稿之前。预算延期、恢复等待与真正取网分开，不能将BUDGET_DEFERRED的network=0当作一次0毫秒成功抓取。

| purpose | disposition | 访问结果数 | 平均network秒 | 平均queue秒 | 最大network秒 | 最大queue秒 |
|---|---|---|---|---|---|---|
| BODY | ACCESS_EXHAUSTED | 3 | 4.358 | 0.001 | 6.245 | 0.001 |
| BODY | AUTH_REQUIRED | 1 | 10.024 | 0.021 | 10.024 | 0.021 |
| BODY | BUDGET_DEFERRED | 55 | 0.000 | 0.007 | 0.000 | 0.055 |
| BODY | SUCCESS | 17 | 2.782 | 0.004 | 9.026 | 0.058 |
| CRAWLER | BUDGET_DEFERRED | 46 | 0.000 | 5.580 | 0.000 | 9.999 |
| CRAWLER | RECOVERY_PENDING | 1 | 37.848 | 0.707 | 37.848 | 0.707 |
| CRAWLER | SUCCESS | 3191 | 1.524 | 0.155 | 28.921 | 10.827 |

这张表来自Site自身事件，不覆盖所有Collector直连HTTP，也不能与physical request数相加。network/queue为事件原有时钟；正文预算延期55次并不等于55次付费正文下载。

一次95.03秒的稳态OS样本中，Supervisor cgroup约74.9% CPU，稳定Chrome进程约70.6%，其Python管理进程约0.1%；Site cgroup约107.3%，稳定Python进程约93.2%、Node约11.3%。稳定PID方法遗漏窗口内新生/退出进程，不是完整调用栈剖析，但足以区分原生浏览器工作与管理器本体。

**Bus的常驻CPU仍存在，但不能全部归给StorageLane读。** 轻量线程样本曾测得其主线程约0.5%、其他Python线程约89.9% CPU；另一个95秒窗口整个Python进程约101.6%。既有StorageLane计数只覆盖自身包装的操作，不能拿它的读CPU解释整个进程全部CPU。保留调用级归因缺口，而不在本轮引入重型Profiler。

使用原有累计日志做差，Bus StorageLane的基线marker区间为北京时间05:12:14—05:13:14（60.09秒），全量附近marker区间为05:13:14—05:42:19（1,745.18秒，起点比开关早约2秒，终点比关闭早约59秒）。它们不是完整30分钟计数，也不是全数据库所有进程的事务总数。

| Bus累计指标差值 | 基线marker区间 | 全量marker区间 |
|---|---|---|
| 读调用数 | 662.000 | 18,587.000 |
| 读CPU秒 | 14.514 | 387.755 |
| prepare CPU秒 | 0.028 | 54.704 |
| writer CPU秒 | 0.000 | 5.492 |
| writer attempts | 0.000 | 247.000 |
| writer backoff次数 | 0.000 | 2.000 |
| BEGIN等候累计毫秒 | 0.000 | 360.448 |
| 事务累计毫秒 | 0.000 | 2,609.311 |
| COMMIT累计毫秒 | 0.000 | 337.748 |
| prepare排队累计秒 | 0.000 | 94.576 |

全量marker区间prepared/used targets各397，decision commits 25、applied 377；这些包括更早文章的本窗工作，不能套用首见27篇文章的分母。prepare排队累计94.58秒主要发生在启动阶段，和BEGIN/COMMIT耗时不是一个指标。仅2次writer backoff、约360毫秒累计BEGIN等候，支持“该Bus Lane中未见持续严重写锁拥塞”，不支持“整个链路没有事务竞争”。另有BODY慢日志显示claim/begin_fetch/commit_result等等待，且慢日志仅覆盖越阈值操作，应作为下界线索，不能拿其条数算全体事务P95。

**每次轮询的采集证明/状态写入是与新闻量分离的成本。** Collector在几乎无新增Stream时仍持续写入；物理账本、逐目标逻辑证明、checkpoint、状态头和调度起止各有覆盖、恢复及审计用途。观察证明这类基础成本随范围上升，尚未证明其中哪些写可以在相同业务合同下消除。

**正文、模型和正向发布尚未承受工作日高峰。** 本窗新的Stream/文章量有限，不能用BODY的较低平均CPU推断其在高峰无瓶颈。保留全文权限、质量门槛、ticker规则和模型失败处理合同，不能以去掉失败对象或负判定降低分母。

代表源工作量见下表。请求项归属来自同一分段中的逻辑physical-run引用；跨段结束而未匹配的请求保留UNMAPPED_BOUNDARY，不强行摊到源。network为请求时钟耗时，可重叠，不是CPU时间。

| 源 | 请求项 | 逻辑轮次 | 请求平均network秒 | 403+404项 |
|---|---|---|---|---|
| corporate_ir_press_releases | 26,891 | 25,645 | 0.215 | 13198 |
| barrons_ticker_news | 4,449 | 1,517 | 0.410 | 0 |
| sec_edgar | 3,143 | 3,539 | 0.035 | 0 |
| yahoo_finance_news | 2,624 | 2,683 | 0.520 | 0 |
| ibkr_news | 2,045 | 2,054 | 0.251 | 0 |
| google_news_search_rss | 1,849 | 1,857 | 0.131 | 0 |
| power_magazine_energy | 1,578 | 809 | 0.713 | 0 |
| finnhub_company_news | 1,366 | 1,378 | 0.390 | 0 |
| thefly_ticker_news | 1,307 | 1,318 | 0.470 | 0 |
| UNMAPPED_BOUNDARY | 1,180 | 0 | 0.596 | 34 |
| benzinga_news | 1,176 | 2,755 | 0.782 | 0 |
| investing_ticker_news | 865 | 897 | 0.416 | 0 |

IR在分钟口径占40.1%请求项，其中403/404共13198项；这些失败原休市就持续发生，不能都归为恢复其他源后的新增负载。

全量展开还暴露了其他列表异常：Bloomberg逻辑分段轮次存在大量FAILED，分钟头样本反复出现 `BLOOMBERG_LATEST_FAILED`，消息为http_403或JSONDecodeError；最终单元样本还有IONQ Nautilus RSS及3个S&P metals/mining目标403。这些是应保留的覆盖/稳定性发现，不将“开启了全量轮询”写成“全源成功”。Bloomberg的逻辑分段失败不等同整源完全断供，其文章正文恢复又是另一层工作；本轮没有进一步追根或修复。

按实际控制窗口派发、收尾后读取的逻辑终态时钟如下。dispatch lag为实际派发减due，completion为派发到finished；可包含取网、排队和持久化，不是纯CPU。均值按条数加权，不合并分钟P95；失败也保留在分母中。

| 源 | 逻辑轮次 | FAILED | 平均dispatch lag秒 | 最大dispatch lag秒 | 平均completion秒 | 最大completion秒 |
|---|---|---|---|---|---|---|
| corporate_ir_press_releases | 25677 | 12367 | 0.088 | 3.905 | 0.317 | 12.549 |
| barrons_ticker_news | 1521 | 0 | 0.090 | 2.517 | 1.891 | 27.960 |
| sec_edgar | 3544 | 0 | 0.080 | 2.195 | 6.768 | 30.057 |
| google_news_search_rss | 1860 | 15 | 0.095 | 2.690 | 0.378 | 14.198 |
| investing_ticker_news | 899 | 9 | 0.091 | 3.651 | 1.822 | 45.673 |
| investorshub_ticker_news | 900 | 16 | 0.082 | 2.097 | 3.981 | 28.166 |
| bloomberg_massive | 4541 | 2717 | 0.099 | 0.964 | 0.805 | 10.228 |
| benzinga_news | 2760 | 0 | 0.089 | 3.000 | 1.288 | 11.381 |

**恢复流转仍形成明显CDC工作量，但占比需修正。** 本控制窗口共有2756条outbox receipt：{'live_articles': 1481, 'live_origins': 70, 'live_deliveries': 1167, 'standard_messages': 18, 'stream_items': 10, 'stream_members': 10}。其中capability_resume为1408条，占51.1%，涉及376个文章key，全部last_error=site_recovery_pending；各704条FETCH_DUE/READY。恢复流转不是全部写入，首次“最新200条全是恢复”只是休市尾窗构成。该比例是事件条数占比，不能等同CPU/磁盘成本占比，也不能按1408条推算独立取网。收尾Read健康记录显示checkpoint=head=15251898、error=null，表明该时刻派生投影已追平，不是全窗延迟SLA。

### 12.5 对初次问题发现的补充与修正

| 初次发现 | 本次补充后的判断 |
|---|---|
| IR高频失败 | 同版本隔离基线和全量窗口都仍有失败；不能把增加其他源后的总体成功量上升说成IR已恢复。列表覆盖问题与失败记账成本同时存在，根因未闭合 |
| 新展开源的列表稳定性 | Bloomberg分段列表失败与Nautilus/S&P的403得到实际头状态和轮次支持；值得进一步核对覆盖缺口及失败成本，但不由失败计数推出整源无价值 |
| 采集小时退役中断 | 本次持续采样仍见hours/interrupted、hours为空。全量写入增加后更值得关注输入/退出平衡；没有执行历史候选大扫描来闭合全部根因 |
| capability_resume往返及CDC放大 | 仍需保留恢复价值；全量期间新增来源/投递事件改变了outbox构成，初次“最新200全为恢复”的比例不能当成全量运行比例。以本次按seq和时间的回执对账为准 |
| Bus空闲读取CPU | 同版本2分钟基线仍在，增加轮询后并未同比增大。已定位到主要消耗在Python其他线程，具体控制/读取/解码调用的分量仍有未覆盖部分 |
| 事务竞争 | 已有短事务/批量/CAS仍在工作；本窗既有日志中启动阶段出现有限busy/backoff及慢提交，但不能把所有耗时归因于写锁，也不能由低新稿窗口判交易日竞争已解决 |
| Chrome资源 | 执行成本的调查价值由本次实际CPU/内存/访问时钟进一步支持，泄漏仍未证实。启动前5区间与后续运行明显不同，未清缓存重置身份，不能严格称为干净冷启动。未发现本窗新增OOM，仍不等于长期稳定 |
| 扇出与模型成本 | 本次验证全量轮询的基础成本；新稿/正向发布有限，仍用初次真实24h队列作补充，不能拼接成同版本工作日压力测试 |

本轮的成本画像因此更完整：应同时看“无新稿也必须发生的轮询与留痕”“新文章共享获取”“每ticker增量判定”“恢复与治理”“Read派生工作”，并识别其分母。以上是成本归因与进一步调查依据，不是预定优化方向、优先级或详细改造设计。

### 12.6 证据、轻量性与限制

证据目录：[message_bus_load_supplement_20261206](../artifacts/audits/message_bus_load_supplement_20261206/)。核心文件为observation.jsonl、load-analysis.json、configuration-before/after.json、inventory-before.json、source-manifest.json、changed-from-first-survey.json、post-window.json、site-cost-final.json、logs-complete-window.json、transaction-log-analysis.json、process-analysis-steady.json、restoration-health.json、restoration-validation.json及图表。

观测每分钟读取cgroup与少量当前状态/时间索引范围；单SQL预算约0.65秒，补充聚合约0.75秒，超时即记错而不扩大扫描。30分钟阶段的分钟观测自身累计wall约19.57秒、Python CPU约11.87秒（约0.66%单核）；自身CPU不包含全部Docker CLI/SSH及额外有限探针成本，不能宣称总开销为零。后续控制窗对账各SQL均小于0.24秒，Site聚合约0.07秒。没有调用模型制造消息、主动回放旧闻、扩并发、改频率或放宽FULL；原链路自然触发的正文/判定则正常执行。

观测查询错误/截断为0/0，后续核对查询错误为[]。前后配置摘要、原Scheduler恢复回执与读取健康共同作为收尾依据。没有部署业务代码，辅助脚本和证据不构成新的生产后台功能。
