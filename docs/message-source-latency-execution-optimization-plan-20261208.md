# 消息源时效与执行性能专项——优化修复执行方案

日期：2026-12-08（北京时间）。方案最终修订后已按授权开发、生产发布并完成最终镜像2小时自然观察；实际实现、版本、性能成绩及未通过的站点/网络边界见[开发发布验收报告](message-source-latency-development-release-acceptance-20261208.md)。下文保留设计阶段口径，验收门槛不自动代表已全部通过。

本方案承接[前置勘察](message-source-latency-execution-prestudy-20261208.md)和[深入排查](message-source-latency-execution-deep-investigation-20261208.md)。目标是减少真实消息在内部排队、首次 BODY 和正式发布中的延时，支持从现有规模扩展至 40 个 Ticker。合理增加业务 CPU、连接和页面投入，不以维持低资源占用为目标。不重建已经完成的 Collector、紧凑分发、Spool、单 Writer 和可靠交付架构。

**执行授权交接：** 用户已授权本聊天一次性任务于北京时间2026-12-08 08:18计划时刻自动进入开发、必要测试、生产发布与真实验收阶段；应用任务已启用并保存，执行时读取本文件最终内容。用户随后明确无需再询问，发现实际问题可合理修正并复验。下文“本轮未开发/未发布”描述本次修订交付的事实，不构成定时任务开始后继续停留方案阶段的限制。届时任务按实际依赖完整执行并交付开发/生产/真实验收报告；如存在确实无法继续的外部故障，如实记录并推进其他可完成工作，不伪造通过。任务与文档核对回执见文末。

## 1. 决策摘要与业务边界

本轮采用以下整体设计，而不是分别调整几个历史参数。最终定向复核已直接同步到下文全部执行设计：

### 最终修订摘要（本轮九项）

| 复核项 | 最终决定 |
|---|---|
| BODY预领取 | 改为按物化真实空位滚动claim，每次最多8；仍可迅速填满64个已准备执行任务，不预领64等物化 |
| HTTP延期 | 删除新增2秒强制回队；普通HTTP沿既有联合准入等待，浏览器保留短附着延期 |
| 候选LIMIT | 在SQL LIMIT和紧凑batch展开前，按阶段排除已在途文章/目标；旧路径、L2、old_only均覆盖 |
| CPU切片 | 默认一篇一个CPU工作项，删除固定每8目标切片；独立文章8、CPU4保持 |
| 并发去重 | 保留单Writer/commit_lock、epoch、revision、竞争发布者复核；补齐同逻辑消息Head变动复核，允许独立消息乱序 |
| 容量对齐 | 512/64/32及read4/prepare8等保持；区分HTTPX最大连接16与空闲保留4，按实际饱和可继续扩低成本容量 |
| 后台/浏览器 | 后台HTTP32/2放宽为128/8；Newsfile Identity/Site提高到4，页面按需使用，不为数字复制实例 |
| SEC | discovery2→2.5 req/s、并发/池4；body保留2 req/s/2槽；仍移出普通共享池，保持冷却保护 |
| 验收 | 补BODY建立→首次claim、首次BODY总墙钟、发现→Stream及每目标/每文章分布，复用原时间戳 |

主体可靠交接、相关性、正文预算、有限能力等待、源级规则及Runtime合同不变。上述是工程设计修订，尚未产品开发或生产验收。

1. 删除脱离执行的 BODY Soft Claim。只有当前附着于准入协程、能够实际取得资源的等待者参与排序；资源可用就执行，不为离线 Claim 保留位置。
2. 普通 Collector HTTP 容量由 24 提升至 **512**，每 Client 与物理连接池同步至 **16**；Source 使用实际传输路径、需求与服务时间计算容量，普通 HTTP ceiling **64**。Yahoo 专用通道、后台子限额、SEC 独立许可同时调整，避免队列转移。
3. BODY 总容量由 8 提升至 **64**，删除每原始 hostname 两个 FETCHING 的生命周期硬限制；直接 HTTP、Site HTTP 各 **32**，Job 物化 **8** 路滚动完成。浏览器全局 **16**、BODY 基础 **8** 并允许在无其他可执行等待者时借用。
4. 首次能力恢复采用两个通用参数：**初次 RECOVERY_PENDING 后最多再检查一次，恢复等待最多 15 秒**。提示的下一次检查已超过边界就立即结束该等待分支；先正常尝试独立备用路线。B90/T180 保持不变。
5. 规则编译绑定已有词表快照生命周期；文章共享文本准备；CPU 匹配离开 Bus 事件循环。以 **8 篇独立文章推进、4 个 CPU 匹配任务、8 个正向 prepare、单 Writer** 形成有界流水线，取消等待整篇完成再处理下一篇的要求。
6. Bridge、BODY 物化及 IBKR 回调采用完成即补位；Profile 元数据读取离开全局 Condition；Collector finish 消除三次短连接及不必要的锁内准备。

### 1.1 明确调整的行为

| 调整 | 范围与含义 |
|---|---|
| 首次能力等待提前结束 | 原来可能等待近 180 秒的未恢复文章，按本方案有限等待后使用现有材料走原业务流程；不保证必须等到能力恢复 |
| 工程并发、节奏与出口 | 调整本文容量表和访问清单列出的限制；少量现有备用身份转为并行使用；普通工程间隔、Yahoo 公共通道和 Barron's 出口节奏明确改变 |
| 独立工作完成顺序 | 不再用整批、整篇屏障强制阻塞后续独立工作；Stream 顺序为原子提交顺序，可能与旧串行执行的完成顺序不同 |

### 1.2 保持的业务合同

- 各来源范围、轮询周期、抓取字段、HEAD/TAIL/分页/Offset/持久游标、每物理 Work 一个在途、异常补漏、force_refresh、新增合法目标和共享入口语义不变。
- 全部相关性适用范围、正则/flags/timeout/strict 异常、语言和字段、any/all/none、排除、JEV、高级去重、ARTICLE_ONCE、Canonical、首次发现及内容更新定义不变。不引入 UNKNOWN 或新的全文门槛。
- 保留各源已有 FULL 门禁、正文质量判断、摘要 body fallback、PIN title/body 和 Runtime W1/W2/W3、Buffer/Stream/冻结 Case 材料合同。减少等待不等于绕过源级门禁。
- 不恢复 capability_resume；不妨碍 Site 面向未来消息的登录、Challenge、访问能力恢复。不修改原站点恢复槽及 24 小时资源治理口径。
- 保留冻结词表、冻结输入及已经合法接纳消息的可靠交付；词表变更不重判已终结历史消息。配置暂停、撤权、Owner、租约和正式发布控制合同不变，不新增控制探针过期停采规则。
- 人工维护、登录写操作与同一 Profile 的排他仍有效。正常页面、Profile、登录状态及身份所有权保持；本方案不复制 Cookie、不自动购买解锁、不更换交易/Gateway/Native 协议。

**SEC容量口径修正：** 现有2 req/s是内部工程节奏，不是已证实的外部硬限制。本轮 discovery 改为 **2.5 req/s（400ms）**，body lane仍2 req/s（500ms），不把两个lane均升3而叠成6 req/s；保留两lane共用冷却。40个Ticker每10秒各请求一次仍需要4 req/s，2.5无法满足全部名义相位，差额等待单列，不靠延长周期、丢任务或大幅升速掩盖。此次明确授权调整工程速率，原身份、User-Agent、共享节奏与403/429保护继续有效。

## 2. 设计依据、生产基底与容量测算

### 2.1 当前实际代码基底

深入排查以 `ae93db0a0f8d2839fb589770328f973130d91e5e` 冻结树核验 42 个跨角色关键文件。2026-12-07 22:11:28Z（北京时间 12/08 06:11）再次只读核对容器清单，相关镜像、启动时间及重启次数与排查末次清单一致：

| 角色 | 镜像前缀 | 主要代码基底 |
|---|---|---|
| Collector / Bus / BODY | 74bf46c17656 / 9398a1c70702 / e5439dc693f3 | ae93db0a0 |
| API | a53ca8f81734 | ae93db0a0 |
| Site Access | 9f0029b08e0e | 7031adc06 |
| Chrome Supervisor | cd702848e268 | c6d8e3a5a |
| Projector | dad0fda18a5c | d3800056d |

这是“先前文件级核验 + 本轮镜像未变”，不声称本轮又重新做了 42 文件生产哈希。编写期间本地主 main 已前进至 `0900e5452`，相关业务路径无本地未提交差异；本地其他 W3、评测和文档改动不作为生产基底。开发、发布必须重新基于届时实际最新代码整合，不能用上述冻结树覆盖后续 O2、Runtime、Sweep、消息源目录或 Owner 修改。

### 2.2 已闭合缺陷直接进入修复

| 证据 | 对设计的约束 |
|---|---|
| 同 ready_since、错峰重领的真实准入方法测试：物理释放后 20 次延期、0 执行 | 删除离线 Claim 的阻塞资格；不再延长 TTL 掩盖问题 |
| Newsfile 13 篇同批文章各延期 26–27 次；365 次延期中 336 次不能由已观测本身份执行解释 | 不能仅以增加浏览器解释或修复全部长尾 |
| 163 个 Collector 失败上下文共享 24 槽耗尽、数百等待；45 秒截止、20 秒轮询实际约 60 秒 | 同时扩角色、Source、Client/池，并减少发送前持有 |
| PR/BW Publisher 两份资格占用可观察约 58%/66%；领取后 wire 前均值 0.83/1.38 秒 | 取消整段生命周期的 hostname 硬上限 |
| 168 个已识别恢复等待样本未观察到等待后 FULL | 不把 T180 当作应当耗尽的能力等待时长；有限次数和有限时间 |
| 28 份现役词表、真实文章：原 417/371ms，编译复用 24/21ms；550 个不同编译模式超默认 500 缓存 | 编译对象随现有词表快照复用，不依赖 regex 的全局缓存 |
| PR/BW BODY 落定后 13/16 秒；同期前序负向目标 458/615 个；进入发布准备后仅 64/101ms | 修复 CPU、文章串行推进，而非盲增 Writer 或拆库 |

### 2.3 面向 40 Ticker 的负载模型

复用已读取的 Acquisition 当前计划与最近实际 Work，不新增生产扫描。18:12–18:18Z 有尝试、目录仍启用且非 TAIL 的样本涉及 **27 个 Ticker、142 个 Source、554 个物理 Work**，按当前计划需求合计约 **41.58 请求/秒**。这个合计含浏览器、共享及受单独节奏约束的请求，不能直接等同普通 HTTP wire。

需求是计划估算而非实发计数：Barron's按每轮3通道、Benzinga按2请求，其余按每Work基本请求估算；额外分页/重试由后续包络覆盖。27个Ticker是出现于这些Work成员的集合，不代表27个完整同质订阅或全部已完成初始化。未来40个具体行业组合未给出，因此同时使用常规与高包络，而不把该估算伪装成精确容量上界。

采用两个容量包络，不把所有行业源无差别订阅给 40 个标的：

- **常规包络 96 req/s**：现有组合按 40/27 近似放大约 61.6 req/s，再为辅助、重试、TAIL 和突发留余量。
- **高负载包络 225 req/s**：将现有按 Ticker 行业入口外推至 40，而共享物理入口只计一次，约 168.52 req/s，再加约三分之一余量。它有意高于预计常规组合，不代表已经确定的未来订阅清单。
- BODY 波峰测试采用 **160/320 篇独立文章**，均包含单原始 hostname（Google）与多个实际发布者，并覆盖每篇 40 个合法目标，即 6,400/12,800 个分发目标。

本轮离散事件隔离模型：30 秒持续流量叠加 160 请求脉冲、80 个主机/40 个 Source；服务时间按 60%×0.4s、25%×1.4s、10%×4s、5%×8s，均值约 1.39s。结果：

| 流量 | Role / Client / Source ceiling | 模型准入 P95 | 峰值在途 | 模型等待≥45s数量 |
|---|---|---:|---:|---:|
| 96 req/s | 24 / 2 / 4 | 133.41s | 24 | 2086/3040 |
| 96 req/s | 256 / 16 / 64 | 0s | 256 | 0 |
| 96 req/s | **512 / 16 / 64** | **0s** | 301 | 0 |
| 225 req/s | 24 / 2 / 4 | 353.82s | 24 | 6062/6910 |
| 225 req/s | 256 / 16 / 64 | 6.56s | 256 | 0 |
| 225 req/s | **512 / 16 / 64** | **0s** | 481 | 0 |

这只用于选择有余量的工程上限：未模拟 CPU、真实网络/风控、每 Work 一个在途、请求取消及全部速率合同；≥45s 是排队模型计数，不是新的生产失败统计。512 是并发上限，不预建 512 条连接或承诺永远零等待。部署前必须以真实实现和 40 目标回放验收。

BODY 纯网络 1.5s/篇时，160/320 篇在有效 HTTP 2 槽下理想排空 120/240s，在 16 槽下 15/30s，在 32 槽下 7.5/15s。由此采用 Hub64、HTTP32、Client16；同主机仍受 Client16 保护，不声称单站可获得 32 个物理连接。Newsfile 20 篇按 9.22s 服务时间，身份1理想串行约184s，身份2约92s、最终采用身份4理想约46s；这不包含其他资源等待，不能当生产SLA，说明修复活锁后适量页面并发仍有价值。

补充使用**本地实际PublisherClients/joint_permits/Source Limiter**的有界隔离测试，只把Session换成20ms异步假响应、把候选容量装入内存；不改变业务源码或访问网络。结果：

| 场景 | 任务 / 主机 | 实际同时进入假网络 | P95完成 |
|---|---:|---:|---:|
| BODY旧组合Hub8/Publisher2/Role2/Client2 | 160 / 1 | 2 | 2.391s |
| 只放Hub64，其余保持 | 160 / 1 | 2 | 2.375s |
| Hub64/无Publisher硬限制/Role32/Client16 | 160 / 1 | 16 | 0.312s |
| 同上，多主机 | 160 / 20 | 32 | 0.156s |
| Collector旧24/2/Source4 | 640 / 80 | 24 | 0.985s |
| Collector新512/16/Source64 | 640 / 80 | 512 | 0.078s |

六组完成后角色、Client和Source计数均归还。这个测试证明已有联合准入能够使用协调后的容量、只放大Hub无效；它未执行真实HTTP池、DNS/TLS、HTML、Hub claim或Site页面，Windows定时精度也影响绝对耗时，不能据此宣称生产提速倍数或40目标业务验收通过。

## 3. 目标执行架构与统一容量表

```mermaid
flowchart TD
  C[Collector 每物理Work一个在途] --> H[Source/Client/Role/后台子限额 一次联合授予]
  C --> S[Site 仅活等待者联合准入]
  H --> A[原Acquisition 捕获与游标短事务]
  S --> A
  A --> B[Bridge 滚动16 / prepare8 / 单Writer接纳后ACK]
  B --> Q[BODY轻量领取 / 独立物化8 / Hub64滚动执行]
  Q --> P[直接HTTP32 或 Site HTTP32]
  Q --> V[浏览器全局16 / BODY基础8可借用 / 真实Site与Identity]
  Q --> R[有限首次能力等待 / 原独立备用路线 / B90 T180]
  P --> O[原成功Spool与首次结果原子提交]
  V --> O
  R --> O
  O --> D[8篇独立推进 / 文章共享准备 / 编译规则复用]
  D --> CPU[最多4个CPU匹配任务 / 每篇一个CPU工作项]
  CPU --> N[同篇负判定批量提交]
  CPU --> F[正向prepare8 / 在途16 / 单Writer原子发布]
  CPU --> J[原JEV continuation 最多8 / 保留提供方约束]
  J --> F
```

### 3.1 最终容量配置

| 层级 | 原值 | 本轮目标 | 授予与释放范围 |
|---|---:|---:|---|
| 普通 Collector HTTP Role | 24 | **512** | 普通网络请求开始至响应/取消清理；联合授予，不预占 |
| Source 普通 HTTP 自适应 | 多数 ceiling1–4 | **floor4、ceiling64、目标利用率0.70** | 按实际 Source/lane 的需求×真实服务时间；不再继承通用保守固定1 |
| Barron's 工程 Source / 每出口 | 4 / ≥1s | **16 / 0.4s**；正式先使用3个独立健康出口 | 保留源级总计数，各出口节奏在联合授予时更新 |
| 普通 Publisher Client / Curl / HTTPX 池 | 2 / 2 / 2 | **16 / 16 / 16** | 每真实 Client key（含出口/scope）；最大执行连接16，HTTPX空闲保留4 |
| HTTP TAIL/后台子限额 | 实际无总限额 | **总128、每Client8** | 同时取得普通 Role512/Client16 和后台子限额；不是独占分池 |
| Yahoo Collector RSS / GraphQL role | 1 / 1 | **16 / 16** | Yahoo 独立 loop 的明确子预算，不误当普通512跨loop共享 |
| Yahoo RSS / GraphQL scope、物理池 | 4 / 1 | **各16** | 默认与每出口 route session 同步；仅 Collector公共采集 |
| BODY Hub | 8且代码钳制≤8 | **64** | 包括最多8个正在物化的引用、执行、未完成清理；不把未退出任务计为空槽 |
| Publisher FETCHING 生命周期上限 | 每原始hostname2 | **删除** | 只保留领取轮次的简单轮转，不做最终Publisher精确映射 |
| Site Access公开HTTP列表Role | 2 | **64** | 不经过Chrome/Identity资格；Client物理并发16、原合法访问与拒绝处理保留 |
| BODY 直接HTTP / Site HTTP正文Role | 2 / 2 | **32 / 32** | 两条实际路线各自进程预算，不重复叠加成同一请求两份 |
| BODY HTTP Client与实际池 | 2 | **16** | 同主机/出口限制，和role32协同 |
| BODY物化 | 串行整批返回 | **8** | claim后独立物化，完成即执行；从claim开始续租 |
| Google Resolver / 公共HTTP池 | 4 / 4 | **16 / 16** | 保留singleflight/cache，API/认证状态变更锁不放开 |
| 兼容 PublicTransport 普通域并发 | 4，部分1/2 | **普通HTTP16** | 保留已知外部限速、Retry-After、cookie/认证写锁；不重复限制managed浏览器 |
| Site浏览器全局 / BODY基础 | 10 / 2，不借用 | **16 / 8，可借用** | 借用不抢占；有具备执行条件的前台/LOGIN等候者时优先让位 |
| Site后台浏览器 | 原有低后台配额 | **2** | 与全局16、Site、Identity原子授予 |
| 身份Worker总 / managed / external | 24 / 8 / 16 | **32 / 12 / 20** | 惰性启动；不是启动32个Chrome |
| Worker内managed browser进程 | 1 | **保持1** | 同身份由已有Page机制并发，避免复制Profile/实例 |
| Site恢复保留槽 | 1 | **保持1** | 未来访问能力恢复，不与文章等待混用 |
| Bus read槽/专用线程 | 2/2 | **4/4** | 不占Writer；操作级只读连接 |
| Bus prepare槽/线程 | 2/默认共享池 | **8/专用8** | 其中最多4个CPU匹配作业，给材料/Bridge/正向准备留余量 |
| 独立文章 / CPU工作项 | 单Pump串行 / 同步 | **8篇 / 整篇CPU并发4** | 文章之间独立推进，不持DB事务/Writer |
| 正向准备 / 结果在途 | 逐个await | **prepare8 / 最多16** | 准备可并发，单Writer提交；不等待同篇全部目标 |
| JEV文章continuation | 2 | **8** | 保留提供方配额、60秒总预算/原重试；不是8倍单篇模型调用 |
| Bridge在途 | 每批8整批等待 | **16滚动** | accept后ACK；下一项不等上一批全部完成 |
| Collector SDK正文槽 / SDK线程 | 4 / 24 | **12 / 保持24** | 不改变broker发送lane、client ID及SDK访问合同 |
| 测试 / Sweep HTTP预算 | 1 / 1 | **保持原值** | 不因共享模块默认值修改而隐式扩容其他业务 |

`512 + Yahoo16 + Yahoo16 + SEC独立lane` 并非全机一个512总桶。普通 Collector 一条 loop、Yahoo专用loop、Site与BODY各自进程必须按真实作用范围计算，避免把表中数字误作单一全局上限。保持现有架构，不为跨进程统一计数建设协调服务。

**执行前容量闭环核对：** 将上述每项effective值、实际Semaphore、Client/session池、代码钳制和设置验证在临时环境输出一张对应表。特别包括GooglePublicAccess自己的HTTP池/Resolver槽16、Publisher显式Client、WorkerManager按kind上限、runtime Page许可、RPC在途/消息帧、StorageLane专用线程与物化入口；不能仅改settings而保留构造器常量。Google等路线若一把锁保护同一个真实可变Page/crumb写操作则保留该局部锁，不能当普通HTTP锁删除；是否需增加独立Page据实际等待和原recipe评估，优先现有身份内页面，禁止通过共享一个Page假并发。Curl max_clients是执行句柄上限，空闲Session沿原有idle退出；HTTPX空闲保留4，不为每个历史域名预建16连接。

物化8、read4、prepare8、CPU4和正向在途16是初始执行配置，不是业务硬合同。开发压测若物化槽持续饱和且纯文件/只读等待造成Hub填充不足，可直接扩物化至16并继续按真实空位claim；read/prepare分别可升8/16（专用线程同步），同时保持CPU最多4和单Writer，不因增加IO容量让正则抢满线程。只有看到实际饱和与端到端收益才调这一层，不增加自适应管理器。主机文件描述符及现有容器限制按实值核对，实际不足时局部提高；解析/HTML若成为事件循环长阻塞，复用已有线程隔离确定的重片段，不把每次轻量解析都拆RPC或新服务。若容器OOM但主机仍有合理余量，先核对活动数/退出后回落以区分泄漏与容量不足，合理提高该容器限额再复验，不为此建设动态内存控制。

### 3.2 配置落点与共享模块隔离

在 `message_bus_v2/publisher_http.py`/已有服务 bootstrap 引入一个小型不可变执行容量配置，进程启动时装配一次；角色到预算的现有字典继续使用。新增设置只集中在这个配置及 `settings.py`，不在每次请求重新读取 Settings。Collector、BODY、Bus、Site 分别在正式 Compose 对应服务设置数值；共享 env 块不统一改大。

普通 Client 构造器接收并发/池容量，默认保留其他调用方旧行为；新容量由上述服务显式注入。ContextVar/专用loop传递按现有方式处理，跨线程建loop时显式携带容量配置。`PROCESS_ROLE`、`HTTP_CONTEXT` 及 `collector_test/sweep/yahoo_sweep` 映射保留。Runtime、API、Sweep 共用 Publisher/Yahoo/SEC 模块，但没有授权继承本轮 Collector/BODY 容量。

`settings.py` 的 Hub `le=8`、Hub构造器 `min(8,...)`、managed进程设置上限8、浏览器BODY验证上限8、Site active_pool `max_parallel_concurrency<=4`、`worker_manager.py`各类上限，必须与目标值一并核对并调整验证范围（Hub允许至128、managed至16、Site并行至16）；不留下“配置写64，执行仍8”的静默钳制。保留其他角色默认值，正式服务显式配置。

Source工程容量覆盖放在运行容量配置与小型例外清单，不修改 SourceDefinition/Binding 业务版本，不因此重算generation、重新bootstrap、force_refresh或历史重判。容量健康告警、按需诊断读取同一个 effective 值，不能继续拿旧catalog ceiling算告警。

## 4. Site准入、重试提示与Profile隔离（需求1、2、14）

### 4.1 删除脱离执行Claim，保留工作守恒的联合准入

修改 `site_strategy/budget.py::JointBudget.permit`：

1. 删除 `_body_claims` 等脱离协程的保序记录、TTL清理、重建sequence、相关family/forget/诊断分支；调用方不再续期或维护它。`task_key/ready_since`仍可作为当前活等待者的稳定排序及诊断信息。
2. waiter仅存在于本次 `permit` 等待期间。一次临界区扫描只考虑所有资源与真实节奏均满足的活waiter；对无执行条件的前项不做全局队头阻塞。
3. Site/Identity/global/BODY/background计数一起授予；等待期间不占这些计数。真正执行至正常/取消清理完成后在finally释放，并notify。现有`pending_physical`在超时清理期间的占用仍计入，不能提前虚报空闲。
4. BODY采用最多 **2秒附着等待**，真实释放立即唤醒；超时从队列彻底移除，以现有 `BUDGET_DEFERRED` 返回。重试提示取已知节奏边界；仅并发繁忙且无明确结束时使用约1秒提示，不构造离线预约。Hub空闲时按返回时间再执行，不新增轮询线程。
5. 排序沿用现有用途优先级与等待年龄；同ready可用稳定task_key打破平局，不以重建顺序认定必须让离线任务先执行。LOGIN、前台CRAWLER、后台老化仍按原规则具有执行机会，不承诺严格跨RPC FIFO。
6. BODY超过基础8借用全局余量时，仅在当前没有其他已满足Site/Identity/节奏条件的更优先或已老化非BODY等待者时授予；不因为一个自身仍不可执行的等待者而让全局空闲。已有借用操作不强行中断，下一次释放优先满足该非BODY工作。使用同一个活waiter列表，不增加队列/持久状态。

2秒只是释放本次RPC/上游执行资格的界限，不是正文失败、恢复失败或新的总预算。已有真实网络timeout仍从授予后计算，业务T180一直继续。

### 4.2 HTTP准入与统一延期信息

`content_enrichment/managed.py` HTTP路径已有 AccessResult→FetchAttempt 的提示转换，浏览器Observation缺失。为 `Observation` 在末尾增加可选 `retry_after_seconds=None`，统一从现有 `AccessResult.retry_not_before` 计算非负时差，`pipeline.py`构造FetchAttempt时原样携带；已存在的绝对时间字段不新增一份持久协议。HTTP、browser、browser_fetch和Resolver/兼容路径的所有Observation/FetchAttempt构造、复制和序列化都纳入测试。

Hub以收到的有效提示生成原 `not_before`；不重置first_task/deadline，不取无条件5秒盖掉真实提示。建议时间超过T180时沿现有预算收口。能力等待还需受第7节15秒限制；资源延期不得套用能力等待次数。

**取消新增的普通HTTP两秒准入延期。** HTTP使用现有联合准入一次附着等待，释放时直接唤醒至实际授予，受原T180/轮询总期限与取消约束；不因等满2秒就claim/defer回队。不持有部分Source/Client/Role，等待不消耗B90，不误报网络/能力失败。真实429/冷却、已有外部延期结果仍沿原合同，提示照常传递。浏览器昂贵资源沿4.1的2秒附着等待独立设计，HTTP无需强行同构；已发送请求不能伪装成未执行延期。

不要在重试提示修复后机械加快全部重试。验收记录“每成功正文所需准入RPC/延期次数”，必须与空闲活锁消失及有效吞吐一起改善。

### 4.3 Profile全局Condition的临界区

`site_strategy/service.py::ProfileUseCoordinator`不只是business一个方法。对business、maintenance、challenge、release、启动reconcile、drain等全部持Condition路径清除锁内`await registry_io(...)`：

- business先在Condition内检查_accepting和本Profile现有排他标记，复用现有_active/_browser_active计数登记本Profile使用意向；退出Condition读取Profile。重新进Condition检查停止/排他/维护标记及读取到的Profile状态，失败即在finally归还意向，成功才yield。
- maintenance/challenge先在Condition登记本Profile排他意向，阻止本Profile新业务；退出锁读写Registry。等待已有_active只释放Condition等待，不能持锁做DB工作；结束时发布状态并notify。所有失败、取消分支恢复原标记。
- 启动reconcile的列表与数据库更新在接收业务前或锁外完成，仅在短临界区应用内存结果。drain先关_accepting，再锁外读取/处理，各Profile状态不用一个锁内循环等待数据库。
- 通过现有计数/排他标记处理检查与维护的竞态，不新增Profile租约、epoch、持久状态或跨身份协调器。

慢Profile A不应阻止健康B开始；同Profile维护仍必须等正在执行的业务安全退出。不能仅把await移走却留出维护与新业务同时进入的竞态。

## 5. Collector、HTTP、节奏与后台工作（需求3、4、6、7）

### 5.1 Source与实际传输能力匹配

修改 `message_bus_v2/scheduler.py::_limiter`、`capacity.py` 和真实 Adapter→`source_http_scope` 调用：

- 普通公开HTTP以 `ceil(请求需求×实际服务时间/0.70)` 计算容量，floor4、ceiling64；已有RequestCost继续采样，调整仍复用 `_shrink_debt`，不强制取消在途任务。固定1/2/4且无真实访问约束的普通源统一转为此工程容量策略，不逐个小幅试探。
- 默认工程1秒间隔不再作为所有普通HTTP的共同上限。明确的外部/认证/监管访问规则、站点返回429/Retry-After、熔断与已验证的特殊节奏进入小型显式例外清单；不要以“所有旧间隔都有必要”为由完整搬回历史参数。Barron's、Yahoo、SEC使用本节明确规则。
- 当前 `browser_owned` 对 `source.kind=='crawler'` 的推断过宽：FCC、部分行业入口kind为crawler但实际HTTP。应根据Adapter执行入口/单元的实际传输合同判断“Site已接管资源”，而不是仅看kind。真正Site浏览器操作只由Site授予；真正HTTP操作必须进入Source/Client/Role联合准入。混合来源按实际调用分支进入对应范围，不在整轮轮询外先持一份Source许可等Chrome。
- 需求必须按物理Work、每轮请求数量、实际lane计算；共享列表不可按Binding/Ticker重复乘算。TAIL、HEAD、HTTP race分支数量计入需求。每Work仍只有一个在途，不用同游标并行推进制造吞吐。
- 继续按原相位安排下一轮，不补追纯统计槽、不延长45秒轮询总期限、不降低原20/30/60秒周期。足够容量使任务有机会在原期限内发送。

### 5.2 Client、真实池与后台隔离

`publisher_http.py::PublisherClients` 的每key Semaphore、Curl `max_clients`、HTTPX `Limits`执行上限三者同步为16，但HTTPX max_keepalive_connections只保留4；Session仍复用，按原生命周期关闭，保持响应大小上限。任何调用方额外创建的显式client池也需按注入的容量设置，不能旁路或保留隐藏2槽。

复用 `joint_permits` 的一次授予：Source并发/节奏、Client16、Role512、可选后台总128/每Client8一起满足才授予。后台使用额外两个Semaphore即可，不加后台调度器。沿现有 `HTTP_LOCAL_SLOTS`/work_class把TAIL、recheck/backfill传入；前台不取得后台子限额。后台不独占保留128，空闲时全部普通容量可给前台。联合准入扫描对已满足自身条件的前台先授予，再服务后台；不可执行的前台不阻止后台使用空闲资源。不抢占已发送请求、不新增前台专属保留池。128/8用于防止慢TAIL独占全局/单Client，若真实回放证明仍阻塞有用后台且前台无回退，可直接放宽或删除该子限额，不增加新调度层。

429/冷却等待、Source下一次发送时刻、连接取得前的可预判节奏均发生在未持有物理执行许可时；授予时更新节奏钟。响应读取、取消及Curl句柄归还属于真正持有周期。HTTP race保留已有分支、优先结果及取消清理，只确保失败/取消不会留下许可或复用坏句柄，不另加多出口复制请求。

`poll_trace.install`兼容HTTPX包装并非默认PublisherHttpx的真实路径，不把它当默认隐藏16槽重做。若显式旧调用方确实进入该包装，继续使用其所属角色配置；不全局放大Runtime/Sweep旧包装。

### 5.3 Yahoo专用loop的补齐

`yahoo_transport.py::_request_impl` 当前scope为RSS4/GraphQL1，GraphQL/route池1，且在持有scope+role期间等 `_spacing_lock` 和下一次发送。这会让扩大外层容量失效。

1. 仅Collector的RSS/GraphQL各使用16 scope、16 role、16 max_clients（包括每出口session）；GraphQL现有1.5s+0–0.5s通用工程间隔调整为0.25s+0–0.05s，与RSS公共通道一致。API cookie/crumb/认证路线继续原串行、节奏和专用loop。
2. 把scope节奏条件并入现有 `_JointAdmission`，不另造队列：为其已有Source节奏接口增加可选轻量pacing对象（next_at/clock/on_grant），在同次授予时推进下一时刻并取jitter。它没有独立许可/持久化；同时有Source节奏时同时检查，不能覆盖掉原条件。
3. 熔断/端点不可用在排队前检查，在真正授予后再校验；已冷却任务不先占role再sleep。保留半开单探针、429退避、版本检查，失败不连环换IP规避拒绝。
4. 现有单请求网络timeout、路由故障切换和响应解析合同不变；只有容量/节奏等待暂停network计时，总轮询期限一直运行。

公共通道2×约3.6–4次开始/秒足以覆盖模型中Yahoo40约4 req/s的混合需求并留有并发服务空间；这不是把API访问同样放开到16。验收若某scope实际需求超出其明确节奏，需在结果中单列，不得用“全局空闲”忽略该瓶颈。

### 5.4 Barron's工程出口容量

当前40×3通道/20秒=6 req/s，3出口各≥1秒仅约3 req/s，即使Role512也不能满足。修改 `barrons_listing.py::ordered_routes/exit_permit`：允许2–4个不同已批准出口；正式采用**DE/TR/JP三个已验证健康独立出口、每出口400ms最小开始间隔、Source16、Client16**。保持原3个通道、每Ticker工作身份、稳定路由选择及已有失败冷却；不增加每轮重复抓取。

出口清单支持现有已批准SG/DE/TR及JP，但2026-12-08发布前实测SG存在TLS连接失败，正式profile先启用DE/TR/JP三个不同IP；合计7.5 req/s高于40×3/20=6 req/s需求，不把失效出口计入容量。SG修复属于独立网络治理，不在本轮绕过拒绝或更换节点。开发验收必须核实实际proxy/出口，避免别名实际同一IP。采用acquire时运行容量/路由覆盖，不通过修改Source query_plan_override制造Work generation变化。按需诊断同时显示effective路由。此处明确降低的是旧工程节奏，不宣称网站授权了10 req/s；必须保留站点真实限制，不能因429自动继续轮换更多出口。

上线前按实际健康出口核算容量，不能把失效出口计入。发布前实测仅DE/TR/JP三个独立出口健康时，按400ms节奏合计7.5 req/s，仍覆盖40×3/20=6 req/s的规划请求量；只有两个时则不满足该包络，必须明确报告，不能静默改轮询频率。网站拒绝/冷却及真实成功率仍须单独验收；工程容量足够不等于网站允许相同流量。方案阶段没有主动网站压测。

### 5.5 SEC许可范围：直接移出通用池

`sec_edgar/http.py::get`删除与本地`self.slots`同时取得的 `http_budget('collector'/'body')`。SEC私有discovery并发扩至4、body保持2（物理discovery HTTPX池同步4、空闲2）；保留 `rate.lock/rate.json`、discovery lane每0.4秒、body lane每0.5秒预约、跨进程锁、fsync/replace、403/429共享cooldown与损坏状态60秒保护。SEC不再消耗其他来源的共享Role；这是明确4/2槽的有界独立通路，不是无限绕过资源上限。

原流程“私有槽→跨进程节奏预约→等待预约时刻→请求”保留，速率文件格式仍不变；预约步长按lane配置400/500ms，不重置原已预约时刻或cooldown。SEC Adapter外层Source不得再用旧2并发/更慢通用间隔压住discovery4，容量覆盖设4且取消重复工程间隔，由原rate.lock统一负责真实开始节奏。**不要改成先预约、再无界等待共享池**：后者可能让不同预约在共享池释放时集中发送。这里移除共享依赖即可解决已证实的跨源占位，避免再建设跨进程联合速率仲裁。SEC Adapter外层原Source/CIK锁及已存在的同CIK短缓存不擅自删除；它们不会再占普通Role。HTTPX池不再统一沿用3：discovery最大4/空闲2，body最大2/空闲2。受控验证2.5 req/s不增加403后保持；若出现同口径明显403回退，可单独回退discovery至2，保留移出通用池的修复，不能自动换出口或提高到更高速率。

此变更涉及CDECR/历史/正文等SEC调用方，共同保留共享节奏状态目录及lane，不改rate文件格式、锁文件或User-Agent。新旧进程切换时先排空同lane旧请求，统一采用该lane新步长，避免2/2.5并存误算；其他lane仍沿原配置。测试跨进程共同目录、cooldown和取消后的后续请求，不能只测单协程平均RPS。

## 6. Site、Identity、Worker与页面的实际扩容（需求3、4）

**HTTP_PUBLIC不经过Identity/Profile浏览器准入。** 因而不批量把1,487个身份改成高并发来假装扩容HTTP；其效果来自Role/Client/池。对于真正走身份的非Chrome只读路径，移除无会话依据的通用1槽，使用实际HTTP Client16；保留会改cookie/认证的写锁和实际站点限制。

通过版本化的小型访问配置清单调整实际活跃浏览器资源，保留原identity_id/profile_id/凭据/出口和正常采集策略。清单需要记录旧值、目标值、路径、有效scope与实际Profile，不建立运行时自动扩容器。

| 实际对象 | 目标 | 依据与限制 |
|---|---|---|
| Newsfile现有managed public identity | Identity1→**4**，Site→**4**、500ms保持 | 复用原public执行环境、至多四个独立操作页；无需仅为4页复制Profile或新增实例；先修活锁 |
| InvestorsHub现有main/backup | 每身份**4**、scope并行**8**；两个已配置Profile都参与active_pool | 30秒×40工作约1.33次/s，已有长服务时间；多一个现有备用实例温启有业务价值 |
| Investing现有活动pair | 每身份2→**3**、scope4→**6** | 40/30≈1.33次/s；保留cold standby选pair、认证、既有出口，不把全部冷备同时拉起 |
| Yahoo现有有效浏览器成员 | 每活动身份**4**、scope并行**6** | 只扩原有补充/浏览器实际用途，不把HTTP公共请求转Chrome |
| Reuters现有三个活动成员 | **保持2/身份、1500ms、scope4** | 真实周期60s，40工作仅约0.667次/s；不因误按20s而额外增加第四浏览器 |
| DowJones认证身份 | **保持现有4/500ms** | 不无差别合并身份或改认证现场 |
| 其他实际订阅的public可独立操作身份（含行业源） | 通用默认1且无专用页排他要求的提升为**2**，Site至少2、间隔500ms | 同recipe若必须复用同一可变Page，则保留该Page锁；不能仅放identity而让同一页被两任务导航 |
| 认证/人工/会话写身份、已知特殊节奏 | **保留明确约束** | 不批量更新未使用历史身份，不改变登录/Challenge排他 |

`governance_models.py::parallel_source_runtime`当前只认识特定来源。将InvestorsHub加入已有active_pool能力的明确允许范围，复用现有健康过滤、affinity/负载选择及scope_active_identity_ids；相应validator与治理查询一致更新。不新增通用路由平台，也不能只改verification_plan就假定旧代码真的并行。Reuters/Investing原有活动池与冷备语义分别保留。

Worker总上限32、managed12/external20只是容许按需持有，不预启满池。`factory.py/runtime.py/worker_manager.py`和settings验证需协调；Worker内browser_max_processes仍1，真正Page并发由全局16及真实身份决定。保留idle退出、Page/Target关闭、24小时兜底及异常清理；额外并发不得复活泄漏资源。现有恢复1槽与维护写优先保留。

访问参数变更会影响Worker snapshot fingerprint；采用一次正常Site Owner排空窗口应用清单后启动新Owner，保留原Profile和原生Chrome，不开发额外热fingerprint兼容层。Supervisor无业务代码变化时不重建，只核实新增并发下原所有权/关闭正确。

8核/约32GiB主机已有低负载可用约11GiB，足以支持有界试验但不是高峰保证。连接512×4MiB仅响应上限的粗量级约2GiB，不是实际RSS或严格内存界限；解析、Spool和页面仍需实测。Site与Supervisor现有内存硬限额若限制实际16页，可各放宽至12GiB，**不是预留合计24GiB**；以主机可用≥3GiB、无OOM/持续swap和真实业务时效验收，不为了保持50%CPU空闲把并发退回旧值。

## 7. BODY领取、物化与首次恢复（需求5、8、12）

### 7.1 删除粗粒度Publisher硬限制

在 `live_repository.py::claim_candidates/claim` 及仍服务冻结任务的等价领取入口，删除“有效FETCHING同publisher>=2就排除/拒绝”两处逻辑；保留 test publisher cooldown、测试单槽、租约CAS和任务本身资格。不能只去掉SELECT限制却在写事务中继续拒绝。

继续用原publisher列做简单候选轮转和诊断，不解析最终Publisher建新资源映射。每轮按物化空位数与可领取publisher数分配简单份额，单publisher可直接填满当轮8个空位；候选按现有due/年龄排序，复用进程内 `_claim_round` 轮转起点；有剩余容量再从全部合格候选填满，单publisher也可占用可用Hub64。这是领取公平性，不是生命周期上限；不为公平保留空槽，不产生数据库游标或等待状态。

Google同原始hostname的独立发布者必须能一起推进。真实访问保护由Resolver、HTTP Client和Site/Identity负责。公平性也覆盖持续到来的高频源与老任务，避免原候选LIMIT总被一个publisher填满导致其他组永远不可见；使用有界多组候选读取或已有可索引字段轮转，EXPLAIN确认活动索引，不扫描历史完成行。

### 7.2 claim与物化滚动交接

Hub现役 `run()`已滚动补位，保留其活动集合、取消和_stranded管理。将 `_claim_jobs/LiveQueue.claim` 的职责拆成同模块内两个小步骤，不建立新队列服务：

1. 物化入口从已有active集合计算真实物化空位，再在Writer短事务领取轻量 `(article_key,input_revision,claim_token,first_task_at)`。单次claim数量=min(Hub64剩余、物化8剩余)，不先领64再等8个物化槽。先取得本地物化资格再claim，领取不足/失败立即归还，等待物化期间不得占用Writer。
2. Hub把这些引用立即放入现有活动集合，从**claim时**开始原租约续期与绝对Tmax保护；最多8个独立物化。物化一个完成立即释放物化资格并启动执行；新的引用可补其物化位置，无需等本批或执行完成；本地没有另一个等待物化的已领取队列。`live.py`逐job的pending_spool/get/job构造改为独立协程，先完成者立即执行，不等其他job准备完成。
3. 每job优先重放原成功Spool；若已commit或revision不符，按原规则清理/退出，不重复网络。全局Spool维护仍低频有界，不在每64份任务前做无界历史遍历。
4. 物化前/后确认claim_token/revision；准备时不持Writer事务，认领后材料读失败沿原暂态恢复，不创造新状态。Job物化期间计入Hub64，不计作物理HTTP/Page。
5. T180覆盖物化、排队、Resolver、延期和正常等待，从原first_task_at算；接管/重启不刷新。B90依旧累计实际执行，不把资源准入等待算网络执行。

只有一个Hub续租Owner负责每个轻量引用，转成完整Job后继续沿用，不启动第二个heartbeat。冻结任务走原冻结材料/commit合同，兼容地返回轻量引用或独立decode结果，不能翻译成当前Binding配置。`run_once`测试/一次性入口也应消费同一滚动物化接口，不能生产run优化而手动执行继续批量屏障。

当前Hub每轮末尾固定等待stop/250ms，物化8路若每轮只补8份会额外形成约32份/秒的派发上限。保留原主循环结构，仅把完成/物化转执行纳入既有active任务的FIRST_COMPLETED唤醒：有空位和已知可领取工作时立即补位，只有无完成、无新可执行项时才等至多250ms；没有空位时等待实际完成，不空查数据库。物化任务完成后返回/交接可执行Job并唤醒同一循环，不新增持久队列、后台调度线程或复杂信号层。

### 7.3 有限首次能力等待：一个重试、15秒

新增少量通用配置：`first_body_recovery_max_retries=1`、`first_body_recovery_wait_seconds=15`。适用 `site_recovery_pending/RECOVERY_PENDING`；不泛化所有失败，不评价站点恢复概率。

处理顺序：

1. 当前Pipeline正常尝试原有合法独立路线。某一路线恢复中，仅记录该分支不可执行及提示；继续尝试可用的HTTP、reader、browser或其他已存在备用路线。不得把RECOVERY_PENDING当整篇立即失败、跳过尚能成功的备用路线。
2. 首次观察恢复中设置原任务 `recovery_wait_started_at`。恢复窗口为该时刻+15秒与原Tmax中较早者；最多额外一次实际恢复重查。初次观察不算“重试一次”，资源准入也不算恢复重查。
3. 若有效建议时间已经到/超过窗口末端，不安排等待、不反复检查。常见60秒建议会直接结束该恢复分支；当前合法备用路线仍完成，随后立即按原规则提交现有材料/失败结果。
4. 若建议时间在窗口内且仍有一次重试资格，使用原not_before延期一次。下次真正开始恢复重查前扣减资格；同一调用中同scope/identity的相同恢复义务不经browser/browser_fetch包装后重复查。不同身份或不同合法路线不因粗糙去重被跳过。
5. 达到任一界限即禁止本首次任务继续发起恢复检查；即使本轮其他路线失败而普通重试重新进Pipeline，也要携带这一事实。允许仍合法的网络路线按原正常重试合同继续，不把整任务转成永久能力状态。
6. 只有恢复等待自身已结束时，按现有summary/FULL/source gate/relevance流程落定。Google可用原有材料正常发布；需要FULL的源仍按原NO_PUBLIC_BODY等规则处理。不新增分发状态、UNKNOWN或新的发布资格。

时间与次数在重启后仍有效：`live_articles`增加两个可空/默认标量 `recovery_wait_started_at TEXT NULL`、`recovery_retry_count INTEGER NOT NULL DEFAULT 0`；EnrichmentJob追加同名默认字段，冻结任务原JSON兼容保存。沿**既有defer/renew/result事务**更新，不新增恢复账本、逐次事件、独立表、能力generation缓存或事件唤醒系统。

起点在首次决定回队的defer中落盘；重试次数在本次执行内立即递增并随下一次既有提交保存。进程恰在无副作用查询完成、结果落盘前崩溃时，可能重做这一次未确认检查，仍受原15秒绝对边界限制；不为这个小窗口新增一次查询前事务或精确执行账本。正常运行最多一次重查，重启不得重新获得一整段等待期限。

同任务requeue、资源延期、新Binding、force_refresh或Canonical别名不能清零预算。真实新内容按原业务规则形成新首次BODY义务时才建立新预算。合并两个未完义务取较早恢复起点和较大已用次数；已落定成功/失败的旧义务不因合并重新开启。

**BUDGET_DEFERRED与能力等待完全分开：** 无可用HTTP/Page但网站能力正常的任务仍可按提示正常回队至B/T边界；不消耗上述一次恢复机会或15秒能力窗口。storage_unavailable、模型暂态、domain_cooldown依旧原业务合同，不以“15秒终结一切等待”实现。正在消耗能力窗口的文章遇到资源延期，不能借此刷新能力窗口。

### 7.4 超时必须释放实际执行资源

沿用 `ExecutionBudget`、现有guard/stranded、RPC cancel及Target所有权机制，不增加高频计时事务。扩大到64后复查：T180到达→取消对应协程/网络→发已有按request_id的远端取消→原生Page或句柄清理→确认退出后才归还执行计数。结果可按原耐久合同落定，物理清理未完的任务仍占相应在途/stranded资源，不能只改DB状态假装释放。

本方案不要求提高计时精度；预算心跳沿原频率，两个恢复标量搭便车。优先取消本请求并关闭精确Target，不扩大为终止无关身份/实例。若CDP失效、确实无法精确关闭，则复用已经批准的准确实例收拢与立即恢复路径，保留Profile/登录/身份，正常采集页按原策略恢复；不新增“实例有正常页面就永不退出”的限制。也不得以timeout包装不可取消SDK线程后立即释放真实槽。SDK若仍运行，保持现有有界线程/资格，等其结束再回收；新的独立任务可使用其他真实空槽。

## 8. 相关性编译复用与发布流水线（需求9、10）

### 8.1 编译对象属于既有配置快照

修改 `message_bus_v2/relevance.py`、`massive_relevance.py`、`extra_relevance.py`及 `monitoring_terms.py`/`live.py::_prepare_batch_scoped` 已有配置准备层：

- 将literal/regex、whole_word、case_sensitive等原转换编成不可变规则图。模式键包含实际pattern和flags；保留原literal NFC/escape、边界表达式、IGNORECASE与每次search原20ms timeout。不改成Python re、不改匹配范围、不缩短超时、不分类“安全正则”。
- 将编译结果附在进程内PreparedTerms/PreparedExtraRules，按原ticker/revision或冻结配置内容身份复用；不进入Pydantic对外schema、JSON、数据库、CDC或Runtime材料。已有按bus_configuration.revision失效的 `_batch_terms/_batch_extra_rules` 是落点，不另建独立规则服务。
- 保留当前配置及实际在途对象强引用。换版后当前指针更新，旧版本仅随在途/冻结任务存活；用完即可GC，不按历史revision无限累积。准备/编译在prepare executor完成，同一键首次构造用一个内存singleflight或短锁，不能让8个线程同时编550次。
- 原校验入口apply/validate仍按原规则拒绝非法新配置。对历史/冻结配置，编译错误包装为惰性错误节点：只有执行确实访问该分支时，才按原strict/non-strict行为抛出或日志返回false，避免预编译让原本短路不会触发的错误导致整份配置失败。search timeout同样保持原异常与日志行为。
- article PreparedText按实际匹配字段惰性准备、同篇共享；字段选择、语言fallback、any/all/none和短路顺序不变。同篇只有一个CPU工作项，PreparedText不在多个线程同时首次修改；跨文章不共享可变文本视图。

调用方必须覆盖massive L2、普通distribution L1/L2、Binding extra strict、仍存在的冻结/手动DistributionWorker、debug/离线匹配入口；旧函数API可保留薄适配到Prepared对象，不能保留第二套匹配政策。新配置不触发已终结负判定重放，冻结任务不能偷用当前词表。

### 8.2 文章准备与CPU从事件循环分离

`live.py`现有成员 `_batch_sources/_batch_terms/_batch_bindings/_batch_extra_rules`在串行Pump下是可变缓存。不能直接开8个协程让它们并发清空/修改：

1. 配置读取构造不可变PreparedConfigSnapshot，含configuration_revision、已准备Source/Binding/Terms引用；在一个prepare任务完成后一次替换当前指针。在途文章持自身快照引用，不跨线程共享正在构造的字典。
2. 同文章加载/clean_message/PreparedText/额外规则视图准备一次；把row的临时 `_publication_lookup`、材料引用等放在各自作业对象，不跨文章复用可写row。共享内容和原material revision不改。
3. 把整篇文章的纯规则匹配作为一个无数据库副作用工作项放入已有StorageLane的prepare executor，最多4个并发；复用同篇材料与编译词表，不默认再按每8目标切片。现有28目标编译复用21–24ms、40目标估算30–35ms，分五片会增加交接/负判定提交，当前无充分收益依据。每次正则原20ms timeout保留。开发若实测病理40目标单项持续长时间占用CPU槽，再在同一函数内做简单分片，按测量理由记录，不先建设分片状态。匹配线程不得调用Writer、嵌套await同executor任务或触发模型。
4. prepare总8线程，CPU只占4份入口，其余供Bridge/正向/物化准备；read独立4线程。Writer沿原单lane，不与正则CPU共用受限prepare资格。StorageLane负责copy_context、取消等待实际线程结束及executor.close/shutdown，避免新线程遗留。

线程隔离的确定收益是事件循环不再承担大段同步计算；四路真实吞吐收益仍需在生产同环境测量，不能把线程数当四倍CPU保证。编译复用后40目标的耗时从28目标21–24ms线性外推约30–35ms仅是估算，验收用真实40份词表及病理规则，不据估算宣布P95通过。

### 8.3 单Pump改为轻量协调，文章独立推进

保留一个选择入口，不开多个Writer/Pump竞争同目标。将 `LiveDelivery.run_available` 从“选32行→整批prepare→按文章全部处理→返回”改为：

1. 从已有活动索引有界读取最多256个候选、最多32个文章key；已有活协程自行续接，不再次候选领取或重复创建。维持最多8个快路径文章协程，原配置/恢复维护仍低频有界执行。

   **排除必须在LIMIT之前。** 现有 `LiveRepository.deliveries` 分别对live_deliveries和live_dispatch_batches取LIMIT，随后才展开紧凑目标并在调用方检查active_articles，确实可能被已在途工作占满。为该读取增加可选exclude_articles/exclude_targets参数，传入当前阶段已有活动集合的有界副本（快路径≤8、L2≤8、正向≤16），在两条SQL的WHERE、old_only与L2查询中一并过滤，再LIMIT；紧凑记录在展开时也过滤同一目标集合。按article_key/revision及原目标身份匹配，不用Binding另造目标；旧revision在途不排除新revision的合法工作。整篇已由同阶段协程持有则排除该篇；仅个别正向目标在途不得排掉该篇其余未持有目标。SQL查询参数化，空集合不生成非法NOT IN；不先取32再Python过滤、不通过无界加大LIMIT掩盖。文章候选先取distinct key再有界展开合法目标，不能因一个40目标文章填满256行而让32篇上限失效。EXPLAIN保持现有活动索引；内存集合仅防本进程重复推进，正确性仍由原事务负责。
2. 每个文章协程做共享prepare→整篇CPU匹配→负向批次/正向准备。事件循环只await执行器结果，不执行同步规则；协调器在任何文章完成或有空位时补位。不用0.25秒作为整篇必须结束的门槛，也不让一个旧慢文章占住整个Pump。原保底推进老任务的意义保留为候选轮转，不阻止其他槽服务新任务。
3. 正向目标进入最多16个在途准备/提交作业，最多8份prepare。**原子发布仍由单Writer完成**；目标ready即可提交，不等同篇其他负向或JEV。负判定仍按同篇一次访问周期收集并批量短事务提交，不退回每负目标单事务。
4. 正向结果经原prepare→校验epoch/revision→Writer提交。现有过期准备重做、发布控制、canonical/hard/advanced dedup、ARTICLE_ONCE与Stream/CDC原子性保留。CAS失败不在持锁循环里反复重算，沿原有界重新prepare机制。
5. 活跃键按原实际业务身份 `(article_key,ticker,目标判定身份/输入revision)` 防重，而不是Binding数或新Slot。与L2的 `active_articles`/在途目标集合协调，确保JEV回调与regex正向不会同时发布同目标。仅进程内集合，不新增持久领取协议。
6. 原有高级去重“读/准备→Writer内最终校验/更新”的锁范围保留，不能把最终去重判定移出事务而出现并发重复。多个来源同Canonical、不同材料、同Ticker并发必须走原合并优先级；首次发现时间取原规则，不取哪个新协程先完成。

**执行顺序与身份分开验收。** 新架构允许独立文章先准备好先提交；但同一文章revision、同一Ticker可靠交付、Canonical物质内容合并、优先材料及旧消息更新规则不能因此改变。对于原合同确实要求有序的同一个流/任务，保留其局部顺序；不能以新并发为由统一按完成时间重新定义消息。也不新增全局按source published_at排序的屏障。

当前 `LiveRepository.publish` 已用 `advanced_dedup.commit_lock` 将epoch检查、`_publish`和remember包在一起；`_publish`在单事务检查文章revision/result_ref、配置/词表/控制epoch及published_candidates。并行准备后必须保留这些检查，旧epoch/新增竞争者返回原“锁外重新prepare”，不能将False误当已完成或永久丢弃任务。

另一个需要明确的局部防护：竞争发布者集合相同，不代表逻辑消息当前版本/材料未变。prepare复用已有publication_lookup时携带该逻辑Head的既有raw_id/revision/content_hash/优先材料标识；Writer提交前比较这些原值，变化则锁外重新prepare，沿原内容更新及材料优先规则决定，不允许旧准备直接ON CONFLICT覆盖新材料。只扩prepared内存包和必要主键读取，不加新代次列/全局水位。Canonical合并后重新解析原别名和逻辑Head，不能拿合并前准备结果强写。跨独立文章谁先成为高级去重代表允许变化，但不得多发同一业务身份、丢独立实质更新或让摘要覆盖已确认全文；测试枚举双向完成顺序与提交中断，不要求固定复现旧串行“哪篇胜出”。仅共享同逻辑Head的冲突局部重做，绝不恢复全局排序屏障。

### 8.4 JEV continuation容量与回调

现役最多2篇L2 continuation改为8篇，继续使用原 `distribution.py::_jev/_jev_attempts`：原内容切片、60秒预算、每次最多15秒、两轮、provider错误/Retry-After/半开熔断与JEV_INPUT_LIMIT保持。**增加并行文章，不增加一篇的判定次数或重试政策。**

某文章进入L2时从原目标对象读取该文章当前合法待判定集合（40目标不因Pump32行而被任意拆成两轮重复模型）。如原提供方/输入确有实际上限，按原分组合同处理，不取消输入限制或静默截掉Ticker。快路径协程在原L2状态已耐久后释放其文章容量，模型等待不占4个CPU槽或8个快路径位置；L2仍受8篇有界集合控制。

`on_positive`不再在模型结果遍历中逐目标await完整材料准备/发布：进入上述有界正向作业集合，在回调交接已可靠持有、对应L2状态可恢复后继续。continuation完成/排空时等待其交付结果收口；异常不得丢失已经返回的合法正向义务。复用已有L2耐久状态，不能只fire-and-forget内存Task然后提前标全部结束。

## 9. 消除独立工作的批次屏障（需求11、13、15）

### 9.1 CaptureBridge

修改 `collection_plane/bridge.py::once/run/close`与consumer store `pending`：

- 维护最多16个capture_id→Task的在途集合；一次读取填空位，单项prepare→短Writer accept→ACK不变。任一完成即补位；没有空位时await FIRST_COMPLETED，空队列用现有250ms睡眠，不以10ms不断扫描。
- 下次pending查询在LIMIT前排除本进程当前在途capture_id，否则最早16条均未ACK会反复挡住第17条。用最多16个参数的NOT IN或原有分页实现，有界且无新表/状态。
- accept后ACK前崩溃由原capture_id事务去重恢复；ACK失败只重试ACK/可靠accept，不重算新capture_id。单项失败按原retry时间继续，不能取消其他已成功项目。
- close先停止补位，按Owner排空合同完成/取消各项；已commit未ACK依赖原耐久事实恢复，不依赖内存成功标记。冻结/手动/共享输入仍用原AdmissionContext和targets。

### 9.2 IBKR回调与SDK正文

修改 `message_bus_v2/ibkr_news.py::_deliver_ticks`及其通知/下载管理：

- 新回调即使发现worker已存在，也必须唤醒该Ticker的现有worker；worker维护有界正在下载集合，等待“新输入或任一完成”而不是整批gather结束后才查看新输入。
- 复用已有文章下载singleflight（含同一provider/article身份）、SDK线程与发送lane；每个下载完成就走原on_page耐久交接与对应版本ACK。不得先ACK整个批次，不得因后到任务刷新前项进度/身份。
- Collector SDK正文在途槽4→12，原SDK执行资源24与broker发送约束保持。SDK请求许可在真的发出请求前获取，线程中结束后才释放；下载前的材料准备/队列等待不占真实SDK发送资格。
- 同一共享下载被多个Ticker等待时，一个消费者取消不得取消其他消费者的singleflight。保留原引用计数/所有权；新回调不创建第二份同文章SDK任务。
- 如果某SDK回调不能取消，保留其真实占用直至结束，其他独立槽继续推进；不通过标expired假装回收线程。

需要保留的顺序是同订阅/Offset/回调版本的可靠交接顺序，而非“慢文章完成前不允许独立新文章下载”。未连续完成项可按原逐项版本ACK推进，不允许跨未耐久缺口跳过Offset。

### 9.3 同类机制复查的明确界限

开发时对Hub `run_once`、legacy frozen decode、Site多候选准备、Publisher race、Resolver singleflight、正向JEV回调与Owner drain的gather/串行await做调用方检查。满足以下条件才去掉屏障：任务独立、单项有可靠提交身份、完成项可安全交接、执行仍有界。

保留原真正有收益的事务批处理：Collector同页捕获与游标推进、同篇负判定批量、Stream与发布事实/CDC同事务、数据库维护的短批次；保留共享singleflight等待同一实际结果、同Profile认证写排他、同物理Work游标顺序。不能见到gather就改，也不另立第二轮全面勘察。

## 10. 局部事务、重复读取与轻量计量（需求16、17）

### 10.1 Collector无变化finish

`collection_plane/lean_store.py::finish`当前Writer RLock内三次只读连接：工作/plan读取、members读取、即使capture_payloads为空仍建prepare连接。改为：

1. 锁外构造本次只依赖输入的health、listing有效性、critical canonical_json和非空捕获准备材料；空capture_payloads直接空列表，不建连接。
2. 在原 `_writer` RLock内复用本Owner既有Writer连接做一次work JOIN plan读取，同时取members_json。稳定无变化路径不BEGIN，不新建连接；只更新原内存健康/hour聚合，无业务写入。
3. 有状态/消息/成员变化时按原短事务复核generation、写捕获、推进关键状态/plan。依赖数据库现状的去重/prepare_capture仅保留必要部分在同连接；大材料编码不放在持锁事务内。
4. 若准备期间generation变化，旧进度不能覆盖新plan，已合法捕获的消息仍按原规则耐久交接。bootstrap_complete仍是逻辑成员事实；共享输入/新目标去重不修改。
5. Writer连接跨调用复用必须遵守原RLock/SQLite线程设置；consumer ACK/只读端继续各自所有权，不让后台flush/close绕过同一锁。禁止将原读操作升级成持久BEGIN IMMEDIATE来“减少连接”。

验收100次成功无变化finish：目标**0次新建只读连接、每次至多1次必要SELECT、0业务写事务**；变化、失败、分页中断、stale generation和新增订阅正确性同时通过。不要为省一条SELECT新建复杂状态镜像。

### 10.2 Site访问准备的等价读取

以单次 `AccessRequest` 已解析的scope/identity/strategy/profile/egress快照向下传递，合并 `service.py`、治理resolve和Worker snapshot构造中同一请求内相同版本的重复读取/解码。已有catalog revision可继续标识配置；认证/撤权/维护发生变化时的必要最终检查保留。

不跨请求缓存“仍有权限/仍可用”来省校验，不新增管理快照后台刷新。Worker快照缓存和按需管理计算继续已有机制；外部模块共享的Registry读取接口保留兼容。由实际重复调用证据决定删哪一读，不追求全部查询压成一次大事务。

### 10.3 计时口径修正

| 现有问题 | 修改方式 | 不新增的内容 |
|---|---|---|
| HTTP_PUBLIC queue_wait_ms固定0 | 在真实联合准入进入/授予或延期时计时，带回AccessResult；没有执行不写network耗时 | 不写每次等待事件，不保存URL/HTML |
| BODY准入等待遗漏not_before定时回队 | 复用已有live_articles.admission_wait_ms；当前任务用内存时间差累计实际回队等待，在既有defer/结果提交时增加；EnrichmentJob兼容携带已有累计值 | 不新增定时唤醒账本；不要求精确重建崩溃前每毫秒 |
| execution_ms混入等待/解析 | B90继续实际执行口径；现有trace区分claim→wire、wire、defer等待、首结果→Stream。旧字段保持兼容并在报告注明旧语义 | 不重算历史P95，不双写原始轮次 |
| valid refresh与error同时出现 | 保留“某通道有效刷新”和“本轮另一路径失败”两个真实维度，前端/聚合不把有告警等同全失败 | 不用一个新总状态掩盖部分成功，也不改覆盖分母 |
| 发布延时归因 | 复用decision_ready_at、initial_decision_at、Stream时间和现有storage totals，JEV时间单列 | 不新增永久逐目标时间流水 |

不增加新的等待统计列；已有 `admission_deferrals/admission_wait_ms` 与结果metadata足够。累计时按上次defer提交至本次重新开始的实际间隔扣除已计入的RPC准入等待，禁止把计划not_before时间和实际等待重复相加。临时验收诊断设总时长、条数及退出条件；验收完成删除采样脚本运行入口/停止采样，不留下常驻探针。

## 11. 代码落点、数据变化与共享调用方检查清单

路径以下均相对 `src/doxagent/`，属于开发范围清单，不表示本轮已修改。

| 工作包 | 主要代码与调用关系 | 数据/事务影响 |
|---|---|---|
| S：准入/提示/Profile | `site_strategy/budget.py`→`service.py`→`client.py`→`content_enrichment/managed.py`→`browser.py/pipeline.py`→`service.py`Hub | 删除离线Claim内存状态；Observation兼容可选字段；无新准入表 |
| H：HTTP与Source | `message_bus_v2/publisher_http.py`、`scheduler.py/capacity.py`、`yahoo_transport.py`、`barrons_listing.py/http_routes.py`、`sec_edgar/http.py` | 无新业务表；参数不改变Source/Binding generation；SEC文件格式不变 |
| V：访问容量 | `site_strategy/governance_models.py/governance_repository.py/failover.py/service.py`、`worker_manager.py/runtime.py/factory.py`、`settings.py` | 仅目标身份/活动池配置修订；保留Profile与登录，Owner正常排空应用 |
| B：BODY | `content_enrichment/service.py/schema.py/budget.py/google_access.py/pipeline.py`、`message_bus_v2/live.py/live_repository.py/body_results.py`、原schema/migration入口 | 两个恢复标量；现有claim/defer/renew/result事务内更新；无新任务状态 |
| P：分发发布 | `message_bus_v2/live.py/relevance.py/massive_relevance.py/extra_relevance.py/monitoring_terms.py/distribution.py/distribution_repository.py/storage_lane.py` | 编译仅内存；原判定/Stream/CDC事务保留，负向继续批量 |
| X：滚动交接 | `collection_plane/bridge.py/lean_store.py/store.py`、`ibkr_news.py`、BODY物化 | 原capture/ACK、article/SDK身份保留；不新增消息队列或Writer |
| M：局部冗余/计量 | `collection_plane/lean_store.py`、`site_strategy/service.py/public_runtime.py`、`message_bus_v2/poll_trace.py`及已有聚合消费者 | 主要删连接/锁内准备；最多一累计等待标量，无历史重建 |
| 部署 | `settings.py`、`docker-compose.v2-production.yml`及届时正式Owner的角色配置 | 覆盖限定目标角色；不从旧分支替换正式Owner/Compose整体 |

开发必须用 `rg`搜索构造器/结果复制/异常捕获的全部调用方，逐项记录回归结论：

1. PublisherClients/PublisherSession/PublisherHttpx、http_budget、source_http_scope、joint_permits：Collector、BODY、Site、Runtime、API、Sweep/Selection、IR/行业/SEC共享路径。默认/注入隔离及连接清理都测；不只改当前通用源样本。
2. YahooTransport：采集RSS/GraphQL与Runtime/API cookie/crumb分开；原循环/Session所有权不变。
3. Observation/FetchAttempt/AccessResult：native/managed/HTTP/browser/Google/测试替身等全部构造与序列化，追加可选字段防破旧调用。
4. EnrichmentJob、LiveQueue claim、冻结decode、续租/接管/merge：两个新标量的默认、传递、CAS、Canonical合并与重启同一预算。
5. relevance/extra/massive及旧冻结DistributionWorker：当前词表、旧词表、非strict和strict完整等价，按原适用范围调用。
6. StorageLane：其他模块继续默认read2/prepare2；仅Bus实例装配4/8和专用executor。close/cancel/writer不可被prepare饱和卡住。
7. ProfileUseCoordinator及Worker snapshot：所有维护/恢复/登录/停止入口；慢DB不持全局Condition，同Profile仍排他。

不扩大到Runtime业务协议、O2事实生命周期、模型/SDK pins、交易权限、来源词表和具体抓取解析优化。若实施发现必须改变这里保留的业务合同，需先在开发记录中明确触发条件与旧新行为，不能夹带。

## 12. 存量任务、配置迁移与回退

本专项不再迁移上一轮已收敛的Collector证明/紧凑分发格式，不重做历史清理、换库或Writer架构切换。现有Work、游标、未ACK输入、文章身份、负判定事实、Spool、Read投影继续原存储；只有两个BODY恢复标量为加法schema变化。

### 12.1 开发迁移入口

复用Bus现有schema/migration入口，按一次性标记幂等执行：检查列→缺列ALTER TABLE增加 `recovery_wait_started_at TEXT`、`recovery_retry_count INTEGER NOT NULL DEFAULT 0`→记录完成。默认值允许旧Reader忽略新列。不得每poll PRAGMA/ensure schema，不重写大表、不回填已终结历史、不增加这两个字段的索引。

迁移脚本先dry-run输出：当前活动状态计数、需初始化标量的数量、未提交成功Spool数量、有效租约Owner及已过T180数量。只沿活动索引取在途/到期任务，分批最多200；禁止scan全部attempts历史来推算每篇精确等待次数。

### 12.2 BODY接管顺序

1. 使用正式Owner停止旧BODY补位，正常排空；仍在T180内任务尽量按原取消/Spool/guard合同交接。旧Owner真实执行或远端资源未结束时，不启动会重复领取的新Owner。记录容器ID、镜像、restart策略及原租约状态。
2. **先处理已有成功Spool/COMMIT_DUE**：沿原token/input_revision/last_result_id检验，已落定结果不重发；有效未提交成功结果优先commit，不因为等待策略变更改成UNAVAILABLE。损坏/不匹配Spool按原规则处理。
3. 应用加法schema。对旧活动任务的两个标量按下表初始化，原first_task_at/first_fetch_at、B已用值、lease、attempts、input_revision不重置。
4. 启动新Owner，沿原claim_token/lease接管；若旧租约已释放则正常领取，未到期的合法Owner不被无条件抢占。新Owner为物化中引用从claim开始续租。
5. 第一轮核对活动集合、pending Spool、未ACK输入继续前进；不要为“清零积压”批量终结正常FETCH_DUE或尚有合法备用路线的任务。

| 存量情况 | 处理 |
|---|---|
| 有既有材料/attempts明确处于RECOVERY_PENDING且任务未落定 | 恢复起点保守继承原first_task_at（不能切换时重新给15秒），已用重试设1；停止继续等待该恢复分支，但B/T内尚未尝试的独立合法路线仍执行 |
| 无已有证据表明处于恢复等待 | 默认NULL/0；下次真实观察时才开始15秒窗口，不为精确恢复次数扫描历史 |
| 尚在正常资源竞争/网络/物化 | 正常继续，不因高年龄或缺FULL而统一终结；仍受原B90/T180 |
| 已超原Tmax、无有效成功Spool | 原预算落定流程处理当前材料，不刷新期限、不复活历史补全 |
| 已READY/正式发布/已终结负判定 | 不迁移重试义务、不重判、不补发、不刷新材料代次 |
| Canonical合并/输入修订中 | 在原合并事务保留owner/token约束，两个恢复标量取第7节规则；input_revision变化不绕过既有真实内容更新判断 |
| 冻结旧Job | JSON缺字段兼容默认；沿原first_task与冻结路由恢复，已有恢复证据同样不延长；不重绑定当前监测词 |

迁移中断可重复运行：只补缺省标量，不把已记录起点改晚或次数改小；已commit的结果按原幂等键跳过。迁移不生成Collector输入或Runtime任务。

### 12.3 Site与容量配置应用

- dry-run列出实际触及的scope/identity/Profile、原revision、原值和目标值；仅访问清单对象，未使用历史身份不批量更新。核对人工维护/Challenge现场与正常页所有权，保留原Profile挂载。
- 新Site代码包含准入/提示/Profile/validator后，以一次正常Owner排空应用配置清单，再启动新Owner；原页面按原策略复用/恢复。Owner仍使用最新Compose基底，不替换为勘察树文件。
- Source容量/路由覆盖是工程配置，Collector重启后加载，不更新Binding版本、bootstrap和Collector generation。重启沿原游标/HEAD/TAIL恢复；对不支持断线回补的长连接源，如必须重启须明确记录维护缺口，不能伪称零漏稿或擅自扩大历史回补。
- Bus只改变内存PreparedConfig/executor/推进结构，不转换compact dispatch身份。正常排空旧Pump/continuation后，新进程从原状态恢复；旧在途已返回的模型结果先按原可靠合同收口，不能人为重打模型。

### 12.4 回退

以批次最后已验收镜像、角色级env及访问清单旧值为回退单元。优先回退具体容量配置或本批实现，不撤销已独立验证的Soft Claim/提示/编译确定性修复。保留新增两列，旧版本读取兼容；不要用旧整库覆盖新结果，不reset游标、清capture ACK或重放Stream。

若必须完整镜像回退，旧版本会恢复旧Claim/长等待等已知风险，需在回执明确，不把临时应急当作最终修复。Site参数回退同样正常排空，不能把旧配置覆盖用户已完成的后续登录/身份修订；以清单revision比对避免覆盖并行变更。预算/成功Spool/已发布结果始终保留。

## 13. 开发与发布依赖顺序

以下是未来实施顺序，本轮只交付设计。每包追加changelog与测试回执；无需强制把全部角色绑在一次大切换，也不长期维护新旧双执行路径。

| 批次 | 开发内容 | 前置依赖 | 可独立验证/发布边界 |
|---|---|---|---|
| D1 确定性缺陷 | 删除离线Claim、提示传递、Profile锁；规则编译等价复用 | 当前代码基底核对 | Site/BODY协议向后兼容；编译可先独立上Bus，不等待扩容 |
| D2 Collector | 容量profile、Source实际路径、HTTP/池/Yahoo/SEC/后台子限额、finish与IBKR滚动 | 共用HTTP接口稳定 | Collector独立包；SEC公共模块有其他调用方须全回归，但不必发布Runtime |
| D3 Bus流水线 | read/prepare executor、文章/目标并发、Bridge滚动、JEV回调可靠交接 | 编译复用及原Writer事务测试通过 | Bus独立发布；先能消化正文波峰，再放大BODY |
| D4 BODY | 删除Publisher硬限制、轻量claim/物化、有限恢复标量、B/T与取消 | typed延期贯通；D3吞吐能力 | 加法迁移与BODY接管在一个有界窗口完成；冻结Job保持合同 |
| D5 容量清单整合 | Site16/BODY8借用、身份清单/少量活动实例、Resolver16、BODY64/HTTP32、40规模联合验收 | 上述正确性和调用方回归完成 | 容量值作为完整profile发布，避免只放上游。Site新版本/配置先于BODY64 |

D1–D5是开发依赖，不要求每包都重启一次Site/BODY：可将同一角色已验证修改合为最终候选，减少切换。建议生产顺序为：

1. 锁定当时最新正式Owner和实际镜像，保存目标/非目标角色清单与代码差异；保留并行23h/Sweep/O2/Runtime及消息源目录成果。
2. Site最终候选先就绪（准入、提示、Profile、访问容量/清单）；旧BODY8仍能使用新Site。若协议需先升级客户端，可先上兼容可选字段，不建立长期双协议。
3. Bus最终候选上线编译/独立文章/Bridge；Collector最终候选上线HTTP/SDK/finish。两者可按实际活动任务独立择窗，Acquisition可靠输入继续缓冲。
4. 正常排空旧BODY，按第12节迁移活动任务和成功Spool；启动最终BODY64、HTTP32/Resolver16。此时Site和Bus已具备相应执行能力。
5. 验收当前自然负载与异常恢复；40目标/波峰在隔离环境先通过，实际启用40个订阅按真实业务配置另行执行，不为验收凭空新增生产Ticker或触发交易。

不重启无代码/配置变更的Projector、Web、Runtime Worker/Executor/Gateway；只有真实依赖要求时才纳入。正式Owner排空时如有真实付费模型任务应先自然结束或按已批准交接，不为缩短维护强杀后补打一轮。每个窗口记录停起、未完成义务、恢复及输入缺口；容量与性能结论不采数据库维护/换库的IO窗口。

## 14. 开发正确性测试与容量验收

### 14.1 必须自动化的确定性正确性测试

| 测试组 | 输入/故障 | 通过条件 |
|---|---|---|
| 活锁 | 同ready、错峰重试、原Claim TTL3s/回队5s模式；释放物理占用 | 空闲后存在活且合格waiter即能授予；全部有限工作推进，0离线Claim阻塞 |
| 联合许可 | Site/Identity/Role/Client/后台任一不足，授予瞬间取消、清理慢 | 不预占部分许可；取消后计数归还；真实未清理仍计占用；无负计数 |
| 公平/借用 | BODY突发、持续crawler/LOGIN、后台老化、某站本身不可执行 | 有资源不空闲；可执行前台获下一合法机会；不可执行前项不阻塞其他身份 |
| 提示/延期 | HTTP、browser、browser_fetch、PublicTransport、60秒能力提示、未来资源节奏 | 提示贯通到Hub not_before；无默认5秒覆盖；类型与B/T计时正确 |
| Profile | A Registry阻塞2s同时B申请；A维护与A业务竞态/取消 | B及时进入；A保持排他；全局Condition内无DB await，计数/排他不泄漏 |
| 共享HTTP调用方 | Collector/BODY/Site新profile与Runtime/API/Sweep旧profile，同进程测试与跨loop | 不串用预算，不跨loop复用Semaphore/Session；旧角色能力/延时不变 |
| Source/TAIL | HTTP kind=crawler、真实浏览器、混合Yahoo、同Work重复派发、TAIL占用 | 真实HTTP受正确许可；无双重Browser限制；后台最多128/Client8且不挡前台 |
| SEC | 两进程两lane共同rate目录、长等待、取消/429/损坏文件 | 普通Role不被占；原真实速率与cooldown、文件恢复、合法User-Agent不变 |
| Publisher/物化 | 320 Google hostname、不同最终站；一个物化慢5s，其他已好 | 无生命周期2上限；最多8份正在物化的已领引用，无预领64队列；已好Job立即执行并补位；claim起续租，不重复领取 |
| 有限恢复 | hint2/10/60s、重启、Canonical合并、普通重试、多身份备用路线 | 最多1次恢复重查/15s；hint超边界不等；备用成功保留；预算不刷新 |
| 正常资源延期 | 连续BUDGET_DEFERRED后资源释放、storage暂态、domain冷却 | 不误耗能力重试/15s；按原合同恢复；B90/T180、原错误处理保持 |
| 超时清理 | HTTP卡住、RPC返回超时但远端仍执行、Page cleanup慢、SDK不可取消 | 真实执行可终止/收拢；未退出不假释放；无无限新任务挤入或线程泄漏 |
| 正则等价 | 所有现役词表+冻结版本、Unicode、大小写、wholeword、多语言、any/all/none、恶意耗时模式、非法历史pattern | 命中/异常/strict/短路/timeout逐项等价；旧版仅随在途存活，无跨文章重复编译 |
| 分发与身份 | 40目标、多Binding同Ticker、多源同Canonical、真实更新/旧稿/暂停/新增订阅/force_refresh，双向并发完成顺序 | 允许代表与独立消息顺序变化；业务身份/材料优先/首次发现/不重判不变，无旧准备覆盖新Head、漏发或重复发布 |
| 分发候选 | 头部全部是活跃文章/正向目标，但还有空槽和后续独立文章；紧凑/旧格式/PENDING/L2/old_only | 在LIMIT前排除已持有工作，空槽立即补位；只在途个别目标不屏蔽同篇其他目标，新revision不被旧活动键长期挡住 |
| 原子发布 | prepare后配置变更、并发相同高级去重候选、提交中断、JEV回调后退出 | 原CAS/Writer最终判定生效；Stream和事实同事务；回调结果有耐久恢复，不重打已成功模型 |
| Bridge | 16条中1慢、其余已ACK；commit后ACK前退出/ACK失败 | 第17条可及时补位；capture_id幂等；无整批重做/漏ACK |
| IBKR | 旧慢SDK任务运行时新tick；共享下载一个消费者取消；交接前崩溃 | 新独立文章获得槽；同文章singleflight与版本ACK正确，不跨未交接缺口 |
| Collector finish | 100无变化、失败、分页已交接、generation中途变更、空payload | 无空短连/多余事务；不持锁编码大材料；游标/捕获/新增目标合同不变 |
| 迁移/回退 | 活动Spool、旧lease/旧字段、每批中断重跑、回退旧reader | 成功结果优先；不刷新预算、不复活历史、不换库覆盖新消息 |

优先扩展已有 `test_body_admission_fairness.py`、`test_content_enrichment_hub.py`、Collector/lean_store、LiveDelivery、Publisher/Yahoo/SEC、Site Profile、IBKR测试，不用测试替身复制实现来证明自己。正则/发布必须在Linux生产同版本regex/Curl/Python环境运行；Windows通过不能替代Linux验收。

### 14.2 真实实现的40规模隔离压测

本轮只做了第2节的离线容量模型与实际准入方法/假IO隔离测试，**尚未运行下面开发验收，也不把计划阈值写成已实现成绩**。开发后用实际服务代码、临时SQLite/Spool、现役脱敏文章和词表、可控HTTP/SDK/模型替身执行：

1. 40 Ticker合法配置，现有行业组合按比例常规包络96 req/s及高包络225 req/s；每个场景至少10分钟，叠加160请求脉冲。保留一Work一个在途、真实Source/Client/Role/池和解析，不能只测独立Semaphore。
2. 160与320篇文章，混合Google原始hostname、直接HTTP、慢浏览器及40目标；分别模拟1.5s网络与真实慢尾、2%暂态失败/429、短暂DB延迟。真实网络限速用替身按原合同模拟，不打生产网站。
3. 规则同一文章与多文章对照：原实现、只编译复用、最终流水线；收集BODY结果落定→Stream可消费，包含前序负目标积压。单独展示无JEV与有JEV、首次和冻结版本；不能只交付纯search时间。
4. 活锁/后台/慢Profile/物化/SDK卡住组合故障，证明其他独立工作仍前进。模拟Owner SIGTERM/重启/claim后物化前退出，验证同一任务预算及Spool恢复。
5. 观察CPU、RSS、可用内存、磁盘写、SQLite writer时间、HTTP池实际在途、页面/Worker峰值及清理回落。若解析CPU成为新瓶颈，先定位确定的阻塞片段再局部移出事件循环，不把全部解析另造平台，也不能将更大HTTP排队藏到pool/prepare。

### 14.3 量化验收目标

新增以下核心口径，全部使用现有first_task_at/first_fetch_at、first_seen_at/first_discovered_at、checked_at/首次结果时间、consumable_at/Stream submitted_at和已有trace。先核对每字段实际写入点，历史字段不能直接凭名字推断；first_fetch_at现役在claim事务coalesce写入，可作为首次claim证据。完成后的重新claim不能覆盖首次值，缺少可信时间戳的旧样本单列未知，不填0：

- **任务建立→首次领取**：原first_task_at到第一次claim（现有first_fetch_at）；不以物化完成/首次wire代替claim。常规可执行HTTP P95≤1秒；160/320篇波峰单列整个分布和最后首次领取时间，不用已领部分掩盖未领积压。
- **首次BODY完整墙钟**：任务建立到首次结果耐久落定，包含未领取、物化、资源等待、Resolver、有限恢复、网络与提交；按源列FULL/SHORT_FULL/可用材料/不可用及预算终结。B90与T180不是成功耗时目标，原成功队列P50/P95须改善，不因缩短等待而牺牲原可成功路线。
- **发现→正式Stream内部端到端**：原首次发现到目标正式Stream可消费，列每目标P50/P95/P99；同篇多目标再列首个及最后目标，避免只取最快目标。暂存/冻结/原门禁拒绝和从未发布的样本分别计数，不删除分母。常规可执行HTTP且不需JEV路径P95目标≤10秒，波峰160/320篇分别≤25/45秒；来源的真实浏览器服务/外部节奏及JEV另列完整总wall和可归因内部阶段，不能机械套用HTTP阈值或藏去长尾。

字段读取和现有defer/结果事务携带即可，不新增逐次claim、逐目标计时或诊断账本。总体端到端与首次FULL改善若和局部纯匹配结论冲突，以业务指标判失败并继续定位。

以下是业务验收门槛；站点真实节奏、鉴权拒绝、原发传播与模型自身耗时需分列，不能从总样本中静默删除。

| 指标 | 常规40规模 / 自然可比窗口 | 波峰/异常要求 |
|---|---|---|
| 普通HTTP内部工程准入 | P95≤**1s**；不因内部共享容量产生45s轮询截止 | 225 req/s回放P95≤**2s**；实池无隐藏排队，所有work保持有界 |
| 实际轮询间隔 | 相对原配置，普通HTTP稳定P95偏离≤**2s**；不再普遍20→60s | 恢复后按原相位和游标前进；SEC等合法节奏单列，不伪报通过 |
| BODY claim→首次wire | 多站可执行正常HTTP P95≤**2s** | 同publisher不再硬卡2；源级真实许可等待独立报告 |
| 160/320篇HTTP波峰 | 多host、1.5s网络模型：包含物化的排空≤**15/30s** | 单host受Client16：≤**25/45s**；说明7.5/15s仅网络理想下界 |
| BODY结果→Stream（无需JEV） | P95≤**1s**，P99≤**2s** | 160篇×40目标P95≤**5s**、P99≤**8s**；320篇P95≤**10s** |
| 需要JEV | 完整wall统计；模型调用/提供方等待独立展示 | 扣除实际JEV阶段后的内部P95≤**1.5s**；不得漏算JEV或偷偷不调用 |
| 首次恢复等待 | 超15s窗口后0新增恢复检查；60s hint不进入无效等待 | 不跳过合法备用路线，不误终结正常资源等待，B90/T180保持 |
| 轮询成功/首次FULL | 对可比源、可比材料队列不下降；每源≥50样本时较基线下降>**5个百分点**必须解释并修复 | 预算终结比例按源列出，禁止某源成功率趋零却用总均值掩盖；不可用源也保留在报告 |
| 端到端首发 | 原发→发现、发现→接纳、BODY、BODY→Stream分别P50/P95，内部阶段显著改善 | 不用源站发布时间变化证明内部优化；非可比源单列 |
| 资源 | 无OOM/持续swap，主机可用内存≥**3GiB**，队列不持续正增长 | CPU可合理升高；高峰后Page/Worker/线程/连接回落，不靠丢任务维持资源 |
| 非目标业务 | Runtime/API/Sweep可比非模型P95无>**10%**系统性回退 | 无Owner/交易权限/Native/SDK pins变化，无新增重复付费模型或实盘测试订单 |

上述目标只评估具有真实执行条件的队列；报告同时列出全部总量、被真实外部限制的数量/时长和无法比较的原因，避免筛选样本制造改善。若10分钟压测尚不足覆盖真实页面内存尾部，延长已有场景而非重新发明更多诊断数据。

正文质量按原FULL/SHORT_FULL/摘要/不可用等实际枚举分别列数，并沿原源级合同判断成功；不能为了展示FULL成功率而把原本有效的短全文改标失败或放松质量判断。

### 14.4 自然负载验收与低成本观测

生产发布后先观察30分钟确认无积压/许可泄漏、成功Spool与ACK正常，再覆盖至少2小时自然运行及一次真实新闻波峰。没有自然波峰就明确标“隔离波峰通过、自然波峰待补”，不能专门新增订阅/降低周期造生产压力。当前生产规模通过不等于40个真实Ticker已通过；正式扩到40后按同口径复验。

优先使用现有hour聚合、有限当前队列、访问事件、pipeline_trace和Stream索引。临时被动采样最多10分钟、每2秒一次、最多300点；文章追踪最多200篇，按已知key/时间索引读取。规则CPU测量在独立低优先级进程/临时库，网站与模型不承受额外诊断流量。停止/删除临时运行入口，不留后台监控任务。

每批验收交付：实际镜像与代码diff、配置旧新值、活动任务/Spool迁移回执、正确性结果、隔离压测输入/输出与资源、自然窗口样本数/P50/P95/失败原因、剩余未验收项。耗时口径和维护窗口明确，不能把模型/源站延时混为内部优化收益。

## 15. 需求覆盖、实施出口与证据索引

| 需求号 | 方案落点 | 主要验收出口 |
|---|---|---|
| 1 Soft Claim | 4.1 删除离线保序 | 空闲活锁回放全推进 |
| 2 重试提示 | 4.2、7.3 | browser到Hub完整提示/类型 |
| 3 全链路容量 | 2、3、5–8 | 96/225 req/s及160/320篇联合回放 |
| 4 Site/Identity | 6 | 清单真实生效、会话/页面正确 |
| 5 Publisher | 7.1 | Google独立Publisher不共卡2 |
| 6 Collector饱和 | 5.1–5.4 | 45秒内部截止归零、周期恢复 |
| 7 SEC占位 | 5.5 | 通用池不被占、合法节奏保持 |
| 8 首次恢复 | 7.3、12 | 一次/15秒、备用与正常延期正确 |
| 9 编译复用 | 8.1 | 完整语义等价、无工作集缓存抖动 |
| 10 正式发布 | 8.2–8.4 | BODY→Stream真实wall达标 |
| 11 Bridge | 9.1 | 完成即补位、ACK幂等 |
| 12 Job物化 | 7.2 | 已完成物化Job不等慢同批 |
| 13 IBKR | 9.2 | 新回调独立推进、SDK/Offset可靠 |
| 14 Profile | 4.3 | 跨Profile无全局DB等待 |
| 15 同类屏障 | 9.3、11 | 必要批事务保留、独立工作不连坐 |
| 16 局部冗余 | 10.1–10.2 | 无变化finish零新短连/业务写 |
| 17 统计 | 10.3、14.4 | 等待口径真实，无新高频账本 |

开发完成的出口不是“所有数字都写进配置”，而是同一可靠交接链在保持业务合同下能使用实际空闲资源、无价值等待明显减少，并通过上述端到端时效/成功率验收。若某个扩容量已满足包络则无需为了架构整齐继续增加；若仍不满足，先依据真实持有者查明下一瓶颈，不回到逐级小幅盲调或添加通用协调平台。

本轮证据与复现入口：

- [深入排查及原证据索引](message-source-latency-execution-deep-investigation-20261208.md)：真实调用链、事务、长尾、规则与准入隔离测试。
- [本轮生产清单](../artifacts/production/source-performance-plan-20261208/inventory.json)：只读核对；不是发布回执。
- [实际Work需求计算](../artifacts/production/source-performance-plan-20261208/demand_model.py) / [结果](../artifacts/production/source-performance-plan-20261208/demand-model.json)：仅复用本地已取样事实，不访问生产。
- [离线容量模型](../artifacts/production/source-performance-plan-20261208/capacity_calibration.py) / [结果](../artifacts/production/source-performance-plan-20261208/capacity-calibration.json)：确定性模型、非生产压测。
- [实际准入方法隔离测试](../artifacts/production/source-performance-plan-20261208/capacity_integration.py) / [结果](../artifacts/production/source-performance-plan-20261208/capacity-integration.json)：仅本地假IO，不修改产品代码或访问网站。
- [方案核对回执](../artifacts/production/source-performance-plan-20261208/plan-validation.json)：链接、需求覆盖、数值与文档检查；不代表产品开发或性能验收。
- [最终定向修订核对与一次性任务回执](../artifacts/production/source-performance-plan-20261208/final-review.json)：九项决定、任务保存/启用/下次时刻及定向代码读取依据；不代表定时任务已经执行或生产验收通过。

复现命令（在仓库根目录，用现有Python环境）：

```powershell
.venv/Scripts/python.exe artifacts/production/source-performance-plan-20261208/demand_model.py
.venv/Scripts/python.exe artifacts/production/source-performance-plan-20261208/capacity_calibration.py
.venv/Scripts/python.exe artifacts/production/source-performance-plan-20261208/capacity_integration.py
```

本轮新增工作仅为本方案、相应离线测算与文档检查。未修改产品代码、生产配置、订阅、词表或运行状态，未调用模型、抓取压测或实施发布。
