# 消息源时效与执行性能专项——深入排查报告

日期：2026-12-08（北京时间）。阶段：深入诊断与优化空间评估。

本轮未修改业务代码、运行配置、轮询频率、浏览器配比或身份策略；未发布、重启、强制补采、调用付费模型或触发交易。没有产出正式实施方案。生产新增操作仅为有界只读查询、现有内部诊断GET和低优先级独立进程的少量规则隔离计算，不在服务进程安装探针、注入代码或改变其状态。

## 1. 核心结论及对前置勘察的修正

### 1.1 已闭合的关键机制

1. **Site Access同身份Soft Claim可形成空闲活锁。** 同批文章的ready_since相同；3秒脱离执行的Claim先于5秒或更长回队时间过期，重建后sequence变新。错峰重试群体中，总有更旧的脱离执行Claim挡住当前附着任务；无人持有物理许可也可以一直延期。生产匹配代码的受控测试：释放占用后20次重试、0次执行；保持原有稳定先后关系的对照能执行。这不是简单的“Newsfile并发1造成正常排队”。
2. **正式发布的主要放大机制是单Pump内规则CPU工作串行化，且正则编译缓存发生容量抖动。** 原PR的13秒、BW的16秒期间，分别有17篇/458个、23篇/615个其他负向目标推进；两者进入发布准备后段到Stream仅64/101ms。真实文章、28套现役词表在生产同环境隔离计算中，原匹配耗时417/371ms，同语义编译复用对照24/21ms。753次search涉及超过默认500容量的编译工作集，准备了550个不同模式；反复编译没有因“词表配置模型已缓存”而消失。
3. **Collector共享24个HTTP许可在新的真实窗口已饱和，并造成跨源截止失败。** 163个有界失败快照均可检查共享容量及持有者，出现collector剩余0、数百请求排队。Barron’s与Google样本完成P50都约45秒，主要时间在准入；与旧短窗18秒等待相比，这一问题会随负载明显放大。物理轮询从20秒周期滑向约60秒，是45秒在途任务加原相位调度的结果，不是源站传播延时。
4. **BODY领取上限约束了整段任务，不仅是网络。** 每publisher最多2个FETCHING；PR/BW历史领取等待窗口中，可证实两份资格占满的采样点分别约58%/66%。其已领取任务平均在首次wire前又持有0.83/1.38秒，而实际wire平均0.55/0.82秒。领取资格和执行机会不等价，不能以网络响应快推算现有吞吐。
5. **首次能力恢复等待在已识别队列中的成功转化为0，并被重试提示丢失放大。** Bloomberg前窗147个、补充窗14个，Google前窗7个已证实等待的未变材料样本，没有一个转为FULL。站点通常给出至少60秒的恢复提示，浏览器路径丢失后却可每5秒重新领取/查询。它是首次流程内的等待，没有复活历史capability_resume。

### 1.2 必须修正或收窄的旧判断

- **不能把Newsfile长尾主要归于物理资源不足。** 三小时365次准入延期中，只有29次落在可重建的本身份物理执行窗口内；336次不能由已观测物理执行解释。13个同批失败文章共享完全相同的ready_since，均反复延期26–27次，符合已复现的Claim活锁触发条件。时间反推并不完美，336不是“逐次证明全部许可空闲”的精确计数，但已足以否定单纯繁忙的解释。
- **不能把PR/BW旧长尾全部归给Site HTTP全局2。** 对已有实际wire时间进行200点重建，只有22%/39.5%的点能观察到两个HTTP请求同时执行；这些是覆盖不完整的下界，不能证明始终空闲，也不能证明2一直饱和。publisher整段资格上限与领取后非网络占用的证据更直接。
- **BODY运行主循环已经滚动补位，旧的整批执行gather不是现役主循环瓶颈。** 但LiveQueue.claim的串行任务物化仍有一个更早的批次返回屏障；Bridge与IBKR也有独立屏障，见第8节。
- **TAIL调用的background_allowed在现役实现中恒为True。** 前报告“TAIL受后台压力约束”的表述需修正为“保留调用点，但该函数当前不构成实际压力准入”。不能靠函数名推断历史任务已经被限流。
- **“Publisher”领取键实际是最初输入URL的hostname。** Google的213条文章仍归news.google.com，并不等于同一个最终发布者；解析后的正文和Canonical关联不自动改写该键。因此硬编码2还会人为串行化不同最终网站。

## 2. 生产基底、证据窗口与调查成本

### 2.1 实际版本

本地主工作区有其他任务的未提交文件，未将其作为生产事实，也未覆盖或清理。新增冻结勘察树 `C:/DoxSourcePerfDeep20261208`，基底 `ae93db0a0f8d2839fb589770328f973130d91e5e`。跨实际角色核验42个关键文件，与对应Git原始blob全部匹配；Windows检出换行不作为源码差异。当前生产角色分属不同发布镜像，不能仅用一个全局commit标签替代核验。

| 角色 | 镜像前缀/标签 | 启动UTC |
|---|---|---|
| v2-message-collector-1 | 74bf46c17656 / ae93db0a0 | 2026-12-07T20:17:20.795528778Z |
| v2-message-bus-1 | 9398a1c70702 / ae93db0a0 | 2026-12-07T20:17:57.395335593Z |
| v2-content-enrichment-1 | e5439dc693f3 / ae93db0a0 | 2026-12-07T20:18:25.296661056Z |
| v2-site-access-1 | 9f0029b08e0e / 7031adc06 | 2026-12-06T22:08:00.918923672Z |
| v2-chrome-supervisor-1 | cd702848e268 / c6d8e3a5a | 2026-12-06T21:41:17.204959008Z |
| v2-projector-1 | dad0fda18a5c / d3800056d | 2026-12-07T01:09:49.529895404Z |
| v2-api-1 | a53ca8f81734 / ae93db0a0 | 2026-12-07T20:16:34.598696706Z |

相较前报告35f版本，新增来源/企业IR等代码和配置已有变化，被审查的Bus、BODY、联合准入与通用HTTP核心未改变。历史14点峰值用于重建原有机制，新窗口用于核实其仍存在；不是版本A/B，也没有把不同来源组合做直接成功率比较。

### 2.2 有界证据

| 证据 | 范围与用途 |
|---|---|
| 复用前次原始队列 | 12/07 02:00–18:10Z成熟文章事实；本轮只在本地重建既有首次判定时间、wire与就绪时间，不重复生产大范围逐源统计 |
| 聚焦补充BODY队列 | 从18:10Z至实际读取约20:35Z，限定8个相关通用源；247行，242个非MERGED当前文章。查询过滤上界20:40Z不代表已经观察未来；已落定事实用于恢复转化、等价路径对照 |
| 发布微窗口 | 20:18–20:22Z，允许纳入同Pump的行业任务作为竞争背景；只取时间索引内微窗口，不做行业源性能排名 |
| Site现有访问事件 | 新取20:15Z后的2,646个事件（读取时约20:35Z）；并复用前次15:15–18:15Z完整窗口定位Newsfile，无需新增逐轮留痕 |
| Site诊断被动采样 | 20:32:44–20:36:44Z，121次、2秒间隔；GET只读内存许可、等待者与现役Worker信息 |
| BODY/分发活动队列 | 20:35:10–20:39:10Z，121次、2秒间隔，只走活动状态/ready索引；这是低负载窗口，不作为高峰上限 |
| Collector完成head | 20:42:03–20:45:03Z，19次、10秒间隔；只读3个源、最多300个当前work。用于验证准入饱和与周期偏离，不是全天逐次轮询样本 |
| 生产同环境规则隔离 | 现役Bus容器内另起低优先级Python进程，只运行已读取的真实文章/词表，无网站请求、模型、业务Owner或业务库写入 |

所有时刻为UTC；北京时间加8小时，例如20:42Z为12/08 04:42。资源补充点为20:54:46Z（北京时间04:54:46），不是20:42当秒的资源快照。

SQLite使用mode=ro/query_only、有界等待与进度中断。聚焦Bus的11次查询合计约0.31秒；新Site事件查询约0.056秒，当前身份/策略关联读取约16ms量级。只读取对应少量内容，4篇材料展开约43KB；3条历史发布追踪按raw主键读取约22ms。采样结果仅存本地artifacts，未部署永久探针或新增生产账本。

原容器14点详细日志已随版本退出，不能补造。此次用持久业务事实中的initial_decision_at、decision_ready_at和Stream时间继续收窄；仍不宣称能对每个历史CPU片段作逐毫秒分摊。

## 3. 全局资源许可与持有关系

### 3.1 真实路径与限额矩阵

```mermaid
flowchart TD
  C[Collector每物理work一个在途] --> H[HTTP联合准入: Source / Client / Role]
  C --> G[Site浏览器联合准入]
  H --> A[Acquisition消息与游标耐久交接]
  G --> A
  A --> B[Bridge每批8项 / prepare2 / 短writer]
  B --> Q[正文claim: 最初hostname最多2]
  Q --> J[串行构造同批jobs后返回]
  J --> U[BODY Hub最多8 / 滚动补位]
  U --> P[公开HTTP: Site角色2 / Client2]
  U --> V[浏览器: 全局10 / BODY2 / Site / Identity]
  V -->|准入延期: 未占物理 / 释放任务资格| R[持久回队 + 脱离执行Soft Claim]
  R --> Q
  P --> D[首次结果与必要Spool提交]
  V --> D
  D --> F[PENDING目标: 单Pump / 文章Block]
  F --> CPU[同步规则匹配与重复编译]
  CPU --> W[正向prepare2 / 短writer / 可靠Stream]
```

| 层级/现役值 | 作用范围与持有周期 | 目的、饱和证据及判断 |
|---|---|---|
| Collector每work一个inflight，约100ms扫描 | 物理采集单元，从派发直至适配器/持久交接/finish结束 | 防止同一游标并发推进有正确性价值；慢任务会跳过后续相位，不能把它当免费调度 |
| Source Limiter | 按source；Yahoo另按lane。固定或需求×服务时间估算并受配置ceiling限制 | Barron’s固定4；PR/BW/Newsfile列表固定1、间隔1s；Bloomberg2。**这些是采集路径，不是BODY上限**。正常浏览器执行由Site接管，避免再持有Source许可等待Chrome |
| Collector HTTP角色24 | 同进程同事件循环内普通HTTP真实传输；Yahoo独立loop有RSS/GraphQL各1，Sweep另1 | 内部工程资源上限，无站点级合同要求所有来源合计必须24。当前真实饱和，见第7节 |
| PublisherClients客户端2 | 每个clients实例、每个key（域名/出口，或origin scope+域名）；与角色、Source一次联合授予 | 不在准入队列预占部分许可，是有效机制；但2是通用默认，并非每个发布者实测风控上限 |
| 实际HTTP连接池 | Curl max_clients=2；HTTPX max_connections/keepalive=2 | 与上面的客户端2配套。只放大上层计数而不具备真实连接容量，会把等待移到池内并继续占用角色资格 |
| BODY Hub默认/硬上限8，约250ms补位 | 整个处理协程：材料物化、Resolver、RPC、解析、耐久结果、清理均可能占槽 | 内部任务上限。主循环滚动补位；不是每8个一起等完。不能把8当成同时8个网站请求 |
| BODY publisher领取2 | 数据库FETCHING且lease有效的文章；从claim事务开始，到defer/结果落定释放 | 无按正文路线/会话分类的参数；包含未发送阶段。最初hostname分组对Google尤其过宽，见第5节 |
| Site HTTP_PUBLIC site_body角色2 | Site进程所有公开HTTP正文共同使用；客户端通常仍2 | **不经过Site/Identity/Chrome联合准入和Profile控制**。BODY进程的body角色2适用于直接公共/特定正文路径，并非每个managed HTTP请求都再串联一次body2 |
| Google独立资源 | Resolver共享singleflight/cache，Resolver4槽；GooglePublicAccess的HTTP池4及独立browser锁 | 与普通Site HTTP/Chrome许可不是一套资源。不能将全部Google耗时归给浏览器BODY2 |
| 兼容PublicTransport域控制 | 默认并发4、间隔50ms+0–50ms jitter；部分域1或2及更长间隔 | 仅实际走该controller的路径。managed浏览器明确跳过旧本地browser semaphore2，不能重复计数成四层浏览器限制 |
| Site浏览器联合许可10，BODY2，不借用 | 同时约束全局、Site、Identity、节奏；从真正授予到执行/收拢返回 | 全局/BODY池属于工程配额；Site/Identity间隔包含会话/风控目的，但具体数字仍需依据。当前Site采样最多7/10、BODY始终0/2，不支持全局常态耗尽的判断 |
| Site范围 | resolved.runtime_key，通常scope键，不必等于互联网域名；默认并发2、间隔500ms | 同站不同scope仍可共享Identity节奏；不能把Site字面名当唯一物理资源键 |
| Identity范围 | 真实身份ID跨用途共享。Newsfile1/500ms；Reuters活动成员2/1500ms；DowJones主4/500ms；Investing冷身份2/500ms | 新请求开始时设置节奏钟，至操作结束持有并发；并非统一1。减小请求间隔不等于减少整段并发占用 |
| Profile业务/人工控制 | 正常business只计数，不固定只允许1；维护为排他，须等待已有业务安全退出 | 排他控制有真实登录/会话安全价值；但全局Condition中的异步读取会产生跨身份阻塞风险，见第8节 |
| Identity Worker | 总24，managed最多8、external最多16；读操作门禁沿用Identity并发，控制操作有写优先 | 121个快照均10个Worker，不存在24满的证据；正常已获联合许可的请求绕过重复business_slots计数。只有维护/特殊入口才使用其兜底槽 |
| Chrome/Page | Worker每身份独立运行；内部page semaphore、CDP/Page创建短锁、原有Anchor/页面复用 | Page槽与Chrome实例数不同。max_context_pages是累计使用后轮换阈值，不是同时Page并发。当前策略多为None，本轮不改变实例/身份布局 |
| 访问恢复1槽 | WorkerRuntime保留独立恢复容量，维护排空/恢复导航 | 用于未来消息的站点能力恢复；不能与历史文章BODY补全混为一谈，也不是普通BODY队列的同一槽 |
| Bus执行器 | read槽2+专属2线程，prepare槽2，短writer单lane；JEV最多2篇独立continuation | 准备与事务分离有效，但串行Pump和事件循环内CPU仍会形成瓶颈；不能只看writer等待判断整体成本 |

兼容poll_trace.install还保留旧HTTPX client的loop16/host4限额。默认AdapterRegistry使用PublisherHttpx，没有被安装器要求的event_hooks接口，故该兼容包装不是默认Collector路径上的额外16上限；不能把它机械地叠加在24上。此处核查了真实调用方，没有据“看到了Semaphore”认定正在生效。

### 3.2 Identity并发1的普遍程度与依据

当前头版本关联读取1,487个启用身份：1,467个并发1、19个并发2、1个并发4。大量是自动生成的publisher身份，**不等于1,487个活跃浏览器**。实际4分钟中仅8个身份出现正的活动计数，Worker为10个；其中Reuters、Investing、Yahoo、InvestorsHub已有2并发正常路径。

`BrowserIdentityAccess`的模型默认就是1、3000ms；新身份未显式设置会继承它。这证明大量1来自通用默认，不证明每站都经过“只能一个页面”的安全论证。Newsfile为managed_playwright/public_identity、on_demand、600秒idle；它不是必须持续保护的人工登录独占现场。Profile正常业务计数和Worker读门禁本身均支持多个并发请求，1并非底层不可突破的技术限制。

风险仍需按资源实际共享区分：正常Anchor或页面是否被同一recipe复用、Cookie/认证写入、CDP目标所有权、维护写优先及真实页面内存/JS成本。现有2/4并发身份说明架构具备能力，不证明所有站点都可无条件扩到同一值。该结论支持重新评估配置依据，不构成本轮逐源调整。

### 3.3 合理扩容空间与成本边界

- **普通HTTP的内部并发空间最明确。** 不增加Chrome实例，增加的主要是连接、在途响应和必要解析成本；原角色24与BODY角色2都是工程值。现有业务数据应优先用于确定真实需求，而不是把旧参数自动当风控合同。
- **只提高Hub或单一许可通常无效。** 在真实PublisherClients联合准入方法上做52个假HTTP响应的隔离对照，每个响应只等待20ms，不访问网站。保持2中的任意下游限制仍在时，完成时间基本不变；三项均具备8容量后约快3.7倍，见下表。它说明瓶颈迁移，不是生产参数推荐，也不包括真实网站或内存压力。
- **浏览器额外Page具有更高资源成本。** Newsfile已观察单次许可内执行P50/P95约9.22/14.89秒；并发1的物理上限确实低。但存在确定性空闲活锁时，单靠增加并发无法证明解决根因。当前8核/约32GiB主机在20:54补充点空闲约50.95%、可用内存11.05GiB，说明有资源余量，不能据此精确承诺每加一个页面的安全增量。

| Publisher领取 | HTTP角色 | 同客户端 | Hub | 52任务完成秒 |
|---|---|---|---|---|
| 2 | 2 | 2 | 8 | 0.813 |
| 8 | 2 | 8 | 8 | 0.828 |
| 8 | 8 | 2 | 8 | 0.812 |
| 8 | 8 | 8 | 8 | 0.219 |

上述52任务为本地无网络对照，已排除首次懒加载，Windows计时粒度会使20ms睡眠约为31ms；CPU读数0是计时精度所致，不代表零CPU。

## 4. Site准入延期：从普通拥塞到同身份空闲活锁

### 4.1 完整实际流程

BODY claim先消耗Hub/数据库publisher资格。Site进行策略、候选、身份和权限读取，再进入JointBudget；许可用一次判断同时约束Site/Identity/全局与节奏，不预占一半资源。BODY带task_key时，拿不到许可立即返回AdmissionDeferred及0.1–2秒建议，保存脱离执行的Soft Claim约3秒；不在Site里长等。Hub落defer事务，清除claim和lease，任务回到FETCH_DUE，释放数据库publisher资格并退出协程；默认约5秒后再领取。

因此回队期间通常**不持有浏览器许可，也不持有FETCHING资格**；它保留的是排序义务和持久到期时间。重复RPC/策略读取、claim/defer事务仍要付费。RPC正在运行、材料物化、结果收尾期间则仍占上游容量。

原有防止detached Claim赢得全局许可的修复仍有效，已排除其阻塞其他空闲身份；本次发现是**同一Identity内部**保序与过期重建的交互。

### 4.2 活锁的触发链

1. 一次Bus接纳中多篇文章使用同一个now写ready_since/first_task_at，故同批相同就绪时间是正常生产数据。
2. BODY排序使用`(priority, ready_since, sequence)`；ready_since相同时，sequence是唯一先后依据。
3. 脱离执行Claim过3秒被清掉；默认5秒回队再创建时，原sequence不保留。ready_since仍保留，**不是整个任务年龄被刷新**。
4. 当前附着BODY必须排在本Identity所有可执行detached Claim之前才可执行。多个相同年龄任务错峰回队，较旧detached Claim尚未回来，当前任务又新建了更晚sequence，于是再次延期。
5. 足够多同批任务错峰时，Claim群不断补充，旧Claim过期后又有另一个更旧者挡在前面；物理active=0也可持续这一循环，直到任务墙钟期限到达。

隔离测试直接调用当前JointBudget：5个同ready_since任务、错峰5秒重试，先占用的物理操作4.5秒后退出；此后20次重试全部延期，物理全局与BODY计数均0。将年龄区分开的对照5/5执行；以短重试维持原Claim顺序的对照也5/5执行。这里只改变隔离输入验证条件，没有改变生产规则或建议正式采用某个排序方案。

### 4.3 生产证据与影响范围

复用完整3小时Site事件：Newsfile BODY共385次，20次ok、365次body_admission_pending，33个不同operation。对相同operation相邻延期的实测间隔P50/P95为6.317/8.720秒，包含默认5秒外的领取、RPC及恢复等待。

13个文章的`ready_since=first_task_at=2026-12-07T17:00:56.947791+00:00`完全相同；首次领取在17:00:57–17:01:04，最终17:03:52–17:03:57均UNAVAILABLE，每篇26–27次延期。代表 `82b0f4432ac8…`、`bc5bb2c19915…`，完整列表见newsfile-competition.json。

由成功访问的occurred_at减network_ms重建物理占用窗后，365次中只有29次可落入本身份执行窗，其余336次连同其他已记录浏览器BODY/全局执行也未呈现足够占用解释。事件构造与物理收拢时间存在偏差，未记录的恢复操作亦可能占许可；故该分类是佐证而非逐次全量许可证明。**相同年龄生产事实、连续延期表现、当前代码的无物理占用复现共同闭合了可导致本类长尾的责任机制**，不把全部365次都认定为同一根因。

影响面不限Newsfile：任何同Identity、同ready_since批次、短Soft Claim与较长重试组合都可能触发；并发为1更易暴露，其他任务先被全局BODY上限挡住后也可进入这一排序路径。通用浏览器重试提示丢失既增加等待，又扩大过期重建的条件；它还影响RECOVERY_PENDING的60秒提示，见第6节。本轮未重复证明此前已确认的字段丢失。

## 5. BODY领取、执行吞吐与排队长尾

### 5.1 整段领取资格造成的实际成本

PR样本 `8aec…` 从任务建立到首次FETCHING等41.811秒；BW `5b0…`等26.422秒。用未变材料、无准入延期且首次fetch_round=1的同publisher任务重建200个等距点，PR有58%、BW有66%的点能确认两个FETCHING均占用。其余点不能凭有限队列证明Hub全部空闲，也不能将这两上限称为全部等待的唯一原因。

窗口内相交的42个PR、18个BW任务还显示：

| 历史同发布者样本 | N | claim→首次wire均值/P95秒 | wire跨度均值/P95秒 | 末次wire→首次结果均值/P95秒 | 完整材料已取得→首次结果P95秒 |
|---|---|---|---|---|---|
| www.prnewswire.com | 42 | 0.829/1.443 | 0.552/1.064 | 0.222/0.412 | 0.106 |
| www.businesswire.com | 18 | 1.379/2.936 | 0.822/3.709 | 0.208/0.448 | 0.098 |

领取后首次wire之前的时间，占用的是同样的两个publisher资格；领取过程还有串行_job/Spool检查、Hub约250ms补位、策略与RPC准备、Site HTTP准入。完整材料取得到结果落定P95仅106/98ms，不支持把这一批长尾主要归于成功Spool的末端耐久提交。

将原始首个wire与capture时间按200点重建，观察到共享HTTP实际并发2的比例仅22%/39.5%；这只是已有通用源trace的下界，行业流量/缺失trace未覆盖。**本批数据证实整段publisher资格和领取前后准备放大吞吐成本，尚不支持“HTTP全局2始终满，所以提高2即可解决全部42秒”的单因结论。**

### 5.2 Publisher键的真实含义

`LiveRepository.accept`只在初建时用输入URL.hostname写publisher，claim候选及事务复核都硬编码最多2个有效FETCHING。Google解析/Canonical reservation建立的是文章关联，没有把publisher改为最终域名。前队列214个非MERGED Google归属文章中，213个键为news.google.com、1个为www.barrons.com；包括队尾，和前报告成熟213篇的分母不同。

这意味着Google不同最终网站会争同一个2上限，Resolver4槽、其他网站空余许可也可能用不满；该键同时可能把同一真实网站经不同入口的工作拆开。现行2是工程上限，**不是准确的最终站点风控边界**。读取/分类主体与HTTP连接键/Identity是不同概念，后续设计必须先保持文章身份和可靠交付，再评估资源口径。

### 5.3 未执行先占资格与传播

- LiveQueue先在事务中把一批文章写FETCHING，再逐个检查Spool、prepare(_job)，全部jobs构造后才返回给Hub启动。后面一个慢物化会阻止已准备好的首个任务执行，同时保留已领publisher/lease，已隔离复现。
- HTTP准入等待发生在Hub任务内，物理许可未拿到时可以消耗Hub槽和publisher资格；浏览器AdmissionDeferred则会回队释放它们。两种等待合同不同，不能按统一的“等待不占资源”解释。
- B90计费与T180墙钟没有消除这些排队。重新领取不延长Tmax是正确边界，但让有用任务反复等到Tmax不具备时效价值。

现有事实足以确认扩大全局Hub而不解除下游工程上限/准备屏障，收益有限；放宽publisher也不应连带改变核心去重、匹配、FULL特殊门禁或首次预算合同。对领取后、wire前0.83/1.38秒的策略RPC、准备槽和任务物化，各自完整占比仍未重建，不冒称已全部精确归因。

## 6. 首次能力恢复等待：实际推进价值与重复工作

### 6.1 与备用路线、历史补全的边界

BODY Pipeline保留当前策略允许的有限路线，去掉不可执行适配器后最多两条；认证必需会限制为合法身份浏览器。RECOVERY_PENDING本身不会在通用for-stage循环直接取消所有合法备用路线；终止还受原认证/身份/媒体类型等规则影响。没有证据支持把Google/Bloomberg长尾统一说成“程序错误跳过Reader”。

Site在无可用候选但存在有效恢复时，返回retry=max(next_due,now+60s)及恢复ID。该恢复服务未来消息，具有独立业务价值。Hub针对site_recovery_pending、site_budget_deferred等，把本次任务重新入队，不增加正常fetch_round；持续到能继续、取得结果、B/T耗尽或无法再合法安排下一次。它不创建首次结果落定后的历史文章恢复义务。

### 6.2 可证实等待队列的转化

用保留attempts中明确site_recovery_pending识别；材料已更新的计时/初次原因排除，不以当前正文覆盖初次结果。

| 窗口/来源 | 未变材料落定N | 可证实经历恢复等待N | 等待后FULL | 等待墙钟P50/P95秒 | 预算计费P50/P95秒 |
|---|---|---|---|---|---|
| previous:bloomberg_massive | 147 | 147 | 0 | 177.276/179.971（n=147） | 5.692/10.058（n=147） |
| previous:google_news_search_rss | 212 | 7 | 0 | 177.951/179.546（n=7） | 14.758/17.161（n=7） |
| focused:bloomberg_massive | 14 | 14 | 0 | 177.133/180.224（n=14） | 5.104/8.518（n=14） |
| focused:google_news_search_rss | 29 | 0 | 0 | 不适用 | 不适用 |

前窗口Google这7个中有6篇最终使用原有有效材料正常实时发布；这些等待直接推迟了可消费时间。补充窗口Google没有识别到这种等待样本，不能拿0作恢复率分母。Bloomberg前窗147篇全部初次未取全文，补充14篇也如此；这两段不重叠。

保留attempts只涵盖有限尾部，早期等待后多次正常尝试成功可能已不在字段内。因此表中是**已识别等待的观测转化**，不是所有站点历史恢复概率，更不是证明恢复永远无效。现有0转化与约177–180秒的成本，已足以要求后续审视首次任务等待的实际业务价值，不能以B/T尚未耗尽自动判定值得继续。

### 6.3 相同能力下的重复处理

浏览器链路丢失retry_not_before，至少60秒的恢复时间也会退回Hub默认5秒。每次重新领取至少包含候选读、claim写事务、材料/策略准备、Site RPC、恢复候选检查、defer写事务；没有新有效信息的检查同样付出成本。

Site的请求幂等cache不是共享能力缓存：`_cache_key`包含完整AccessRequest和request_id，每次新建AccessRequest都有新ID，只有同一RPC丢响应重试复用ID。`_shared_key`只适用于特定CRAWLER捕获，不适用于BODY；因此不同文章、甚至同文章下次Hub重试不会因同一恢复状态自动合并。现有架构确实可能逐文章反复查同一恢复义务。

当前没有为“同一恢复ID/能力世代实际改变了几次”保留完整轻量历史，本轮不新建账本来追求精确比率。业务上应分别评估正常可推进尝试、合法备用路线和已知暂不可推进等待；不恢复capability_resume，也不把未来站点恢复一并取消。

## 7. Collector调度、HTTP准入与真实跨源竞争

### 7.1 新窗口已确认的饱和

| 源/物理单元 | 有效完成head样本 | 完成耗时P50/P95秒 | HTTP准入P50/P95秒 | 状态/错误 |
|---|---|---|---|---|
| barrons_ticker_news | 39 | 45.003/45.064（n=39） | 36.990/44.338（n=39） | {'partial': 34, 'failed': 5} / {'TimeoutError': 39} |
| ibkr_news | 135 | 0.241/0.399（n=135） | 0.000/0.000（n=135） | {'succeeded': 135} / 无错误标志 |
| google_news_search_rss | 48 | 45.003/45.259（n=48） | 43.358/44.134（n=48） | {'failed': 48} / {'TimeoutError': 40, 'publisher_pre_send_timeout': 8} |

这是19次被动读取的完成head变化样本，健康内存约30秒批量落盘，快速轮询会被漏采。特别是IBKR观测start间隔约40秒不能据此说真实周期从20秒改为40秒。Barron’s/Google的45秒耗时本身则足以证明单work不能在20秒周期内完成；正常相位推进公式在完成后取下一未来20秒槽，45秒在途通常使相邻派发约60秒，观测间隔也约60秒。

失败快照从现有health.http_timing.capacity_snapshot取得，不增加探针。去重后共有163份既有失败上下文，对应轮次开始20:40:18–20:43:46，部分早于采样起点；162份collector剩余0，pending范围145–362。仅限定轮次也在本次采样窗口内的79份，全部剩余0，pending181–361。它们是被读到的完成head，不冒称全部生产失败次数。例20:43:20开始的Barron’s轮次，失败上下文collector剩余0、waiting359；持有者含FCC约17.8秒、Google约14秒、其他IR、Finnhub、Barron’s及行业来源。列表截断为16，不能把持有者出现次数算请求占比或精确资源份额。

这闭合了本窗口Barron’s/Google的主要等待资源为**共享Collector HTTP角色**，同时有各自客户端/Source限制参与；不是Chrome不足，因为这些列表走直接HTTP。实际持有者栈停在HTTP传输/响应阶段，也不能仅凭栈将慢连接归因于源站、代理或DNS中的某一个。

### 7.2 为什么会跨源放大

`joint_permits`按可执行票据联合授予，不在Source或节奏未就绪时先扣角色许可；这一部分已避免常见的部分资源死占。角色值24却固定于过去“约23 req/s、平均0.58秒”的注释依据，没有按当前物理端点数、请求倍率和真实服务时间变化自动扩充。监测范围和行业工作共用同一普通HTTP池，服务时间增长后，低CPU也可能没有真实发送机会。

本次Barron’s实际20个work、20秒周期、每次3个频道，即约3 req/s的名义需求。现配置三个出口、每出口至少1秒节奏，正好约3 req/s，已有接近满利用的节奏边界；源并发4和每出口客户端2又分别约束在途请求。即使全局24放宽，出口节奏与真实连接仍可能成为下一个瓶颈。这里解释通用多层容量，不提出改频道、出口或抓取策略。

全局HTTP扩容的业务价值已明确：当前不是单源人为多抓历史导致的局部等待，而是多个正常前台源在同池长排队并触发整个轮次截止。新增内存/连接负担通常低于新增Chrome；不过当前数据不足以选一个正式新上限，也不足以证明高并发下代理/网站服务时间保持不变。本轮保留这一实测约束，不以“24已保护系统”否定扩容空间。

### 7.3 两个额外阻塞点

- SEC的合法2 rps共享节奏需要保留，但`SecHttp.get`先取得局部2与角色许可，再执行跨进程速率文件预留/fsync/睡眠。隔离测试中SEC尚无任何网络请求，普通源已被角色槽挡住。正常单次预留约0.5秒量级，冷却时_reserve直接抛出并释放，**不能误说成始终持槽睡60秒**。问题是资格持有范围，非SEC法定/站点限速本身。
- Source adaptive容量受硬ceiling限制；固定客户端2不会随监测词/端点数自动变化。加全局容量不能解除同源同域2的限制，反过来只加客户端又不能解除全局排队。容量评估需以真实物理请求和整段占用为依据，不能以Ticker数量或当前CPU使用率直接替代。

## 8. 批次屏障、串行执行与跨模块阻塞

| 机制 | 直接复现/真实证据 | 必要性与范围 |
|---|---|---|
| CaptureBridge每批8个gather | 一个旧项阻塞时，另7项已ACK，第9项仍未开始；旧项释放后才领取下一批 | 每项接纳和ACK本来是独立可靠合同；没有一批必须同事务提交的要求。不能删除ACK/幂等事实，但整批执行屏障有独立精简价值 |
| LiveQueue.claim串行物化后返回 | 首个fast job已准备，第二个_job阻塞时claim不返回，Hub不能启动fast | 与正文执行滚动补位不同；队列已写FETCHING但未真正执行。成功Spool优先恢复有业务价值，不意味着所有同批新任务必须等最慢物化 |
| IBKR _deliver_ticks | 前报告真实方法隔离复现仍适用：旧fast可立即交接，旧slow不完成时新到达row不能进入_complete_rows | SDK正文前置与4槽/24线程是独立约束。历史callback→发送P95约13.7s、SDK实际响应P95约0.55s；不能把所有发送前等待全归批次，但旧批结束才检查新队列不具备跨文章事务必然性 |
| 发布article block | 真实run_available、27个目标各假等待20ms的对照：0.25秒预算实际约0.844秒才返回，独立文章留下一轮 | 文章共享准备、批量负向提交有收益；不等于一篇全部目标串行跑完才可看其他文章。规则编译CPU进一步放大，并在事件循环内执行 |
| 逐正向目标await prepare+publish | 当前LiveDeliveryWorker.publish每个目标独立准备及writer提交；massive正负处理在同一Pump | 单篇多Ticker的合法发布不能合并成一个业务目标；执行架构的串行并非核心业务合同 |
| ProfileUseCoordinator全局Condition | business持Condition期间await registry_io(get_profile)。慢profile读未返回时，另一健康身份连profile读都进不去；已无网络隔离复现 | 排他维护/计数正确性必要；在全局Condition中等待异步数据库并非证明这些安全语义所必需。已确认结构风险，尚未证明它占本轮生产长尾主份额 |

已有正确处理保留为事实：Hub主循环滚动补位；Site JointBudget先在Condition外读identity间隔；HTTP联合许可不持有部分资源等另一部分；Site outcome上传独立任务；Bus读lane有独立线程；Native准备在writer外。没有把这些已经奏效的机制列成重复开发对象。

## 9. 正文完成至正式Stream：主要责任链已闭合

### 9.1 利用现有字段追到发布准备后段

`prepare_publication`在硬身份查找、prepare_raw_message等工作之后写pipeline_trace.decision_ready_at，随后才进行高级去重warm/check、序列化和writer提交。**这个字段不是Pump领取时间，也不是所有准备的起点**，但能排除它之后的工作占据整段13秒。

| 样本 | 首次正文结果UTC | 发布准备后段UTC | 首次可消费UTC | 前段/后段秒 |
|---|---|---|---|---|
| PR/COHR 8aec… | 14:01:42.845659 | 14:01:55.824419 | 14:01:55.887969 | 12.979 / 0.064 |
| 同篇PR/NBIS | 同上 | 14:01:56.251238 | 14:01:56.362689 | 13.406 / 0.111 |
| BW/ONDS 5b0… | 14:01:47.896010 | 14:02:03.647231 | 14:02:03.748015 | 15.751 / 0.101 |

因此，这两篇的主要成本不是其高级去重warm之后到Stream事务的十几秒等待，也不是Runtime/Read投影。不能把decision_ready_at之前的所有时间全部叫纯排队，因为它还包含自身准备前半段。

### 9.2 同时推进的旧文章负向目标

紧凑负向事实保留initial_decision_at。限定材料未变化的既有事实，PR结果落定到其后段准备时间之间，其他17篇文章的458个负向目标产生首次判定；最后一篇较早正文ready的文章在14:01:55.566587写判定，距离PR自身准备时间仅258ms。

BW对应23篇、615个负向目标；最后一个较早正文ready的文章在14:02:03.189504写判定，距离BW自身准备时间458ms。它们主要来自PR/BW/Globe，正文ready依次早于目标样本；与现役按due_at、article_key、ticker排序的单Pump推进一致。判定时间在事务内取值，不当成精确COMMIT回执。

这把“13–16秒发生在哪”推进为：**大量较早文章的逐Ticker规则与发布工作在单Pump内消化，后面的正文READY文章没有及时取得执行机会。** Massive路径不调用JEV，不能用模型慢解释这两篇。JEV continuation仍可能竞争共享prepare/writer，但不是这组负判定推进的必要步骤。

### 9.3 正则工作集跨过默认缓存容量

`MonitoringTermsService`缓存配置对象、`PreparedText`缓存文章字段，均未保存已经编译的完整规则工作集；`relevance._match`每个Term调用regex.search。现役regex版本2026.5.9，库内`_MAXCACHE=500`，默认内部缓存会在超量后收缩。实际一篇PR对28套词表触发753次search；当前四篇对照所需不同(pattern, flags)为550个，约2.47MB编译对象。文章接连经过全部Ticker后，缓存不能稳定保住这个工作集，于是每篇继续解析/编译大量同一规则。

生产同环境低优先级独立进程，只使用已读取材料和配置；非profile计时如下：

| 真实材料/目标数 | 原路径毫秒 | 同语义编译复用对照毫秒 | 命中Ticker |
|---|---|---|---|
| 3998字 / 28 | 416.94 | 24.02 | NBIS, COHR |
| 2989字 / 28 | 371.15 | 20.94 | ONDS |

带cProfile的PR轮次总1.349秒，_compile累计1.306秒；profile会显著改变绝对耗时，因此只用它定位CPU组成，不拿1.349秒作正常耗时。非profile对照保持字段、flags、timeout、完整规则组合和命中结果一致；编译复用仅是隔离归因方法，没有形成生产缓存设计。

按历史相同27个目标、当前相应词表在本机复核，PR约168–187ms、BW约169–185ms；它不是14点每一个历史词表版本的逐项重放。**历史业务事实证明串行积压，当前生产代码和同环境实测证明持续编译CPU是可重复的放大器；不声称历史每毫秒都已被唯一分摊给编译。**

更重要的是匹配在`LiveDeliveryWorker.process`里同步执行于Bus事件循环，而不是prepare线程；负向_decision在传入批次列表时只追加内存，无实际让出。单篇全Ticker的数百毫秒CPU会同时推迟Pump补位、Bridge恢复及其他Bus协程。全机空闲约一半不能消除单事件循环瓶颈。

### 9.4 其他阶段与剩余边界

结果提交把目标置PENDING；deliveries按READY索引/当前due选最多32，文章分组共享准备；规则命中后正向目标各自prepare_publication，writer校验文章/Binding/词表世代/控制epoch及竞品发布，再一致落raw/standard/Stream/member。准备失败或竞态重做仍沿原幂等合同，不进行新BODY或二次Runtime发布。

旧13秒样本自身高级去重后段与正式提交仅64/101ms，不构成该样本主因。新容器20:19–20:20又出现prepare_queue累计约6.35秒新增、prepare CPU约23秒新增，说明启动冷准备也能短时竞争2个prepare槽；但该微窗口实际新首发正文后最大约1.25秒，没有等价复现13秒，故不把冷准备强行指定为旧根因。

现有证据不支持持续SQLite锁竞争为主：20:35累计writer_queue约0.115秒，BEGIN约35.8ms；这也不能反推14点锁等待精确为0。后续剩余量化主要是历史词表当时CPU份额、领取/预备阶段细分与更大文章/目标组合下的公平性，而非再从头查“是否投影慢”。

额外核查publication_match的旧URL兼容查找，生产EXPLAIN使用raw_article_url与标准消息/成员索引，没有证据把这一条指认为全历史扫描。20:18–20:22微窗口纳入行业文章只为检查同Pump背景，不构成扩大到具体行业源治理。

## 10. 事务、冗余与轻量计量审查

| 阶段 | 现行事务/交接及本轮结论 |
|---|---|
| Collector start/page/finish | start只记内存，不再三段各建证明事务。页回调按必要消息分片、输入去重和游标进度耐久交接；正常finish没有变化时不写逐轮明细。generation/未ACK/分页正确性仍有真实用途 |
| 无变化finish读侧 | 在_writer RLock内重读work/plan、开空capture准备连接；前轮100次实测300只读连接、200 SELECT、0写入，经当前代码复核仍成立。第三个可无SQL，前两个还有重复当前状态读取。锁范围包含连接建立/编码，使小成本可被高频放大；没有证据把当前Collector CPU全部归给它 |
| Bridge接纳/ACK | Acquisition pending读→事务外材料准备→Bus capture_id幂等接纳事务→Acquisition ACK。独立可靠合同必要；整批gather并非事务原子性要求 |
| BODY claim/defer | 候选只读与短claim写分离，事务内复核publisher上限和世代；defer释放claim但每次仍写状态/截止/有限attempts。活锁和无变化恢复会放大这些必要写路径的执行次数 |
| BODY成功结果 | 抓取/解析、不可变内容和Spool准备在writer外，后以claim/材料世代提交并激活分发，再退役Spool；保持可恢复与幂等。PR/BW材料已取得到提交的实际短尾不支持删除可靠交接换几十秒时效 |
| Site策略/身份 | 常用只读走4线程读池；真正Owner写安全排空。正常请求仍有resolve、候选、runtime/profile/auth和cache key读取，有部分跨步骤语义重叠，但本轮没有把所有认证/身份检查当可删除噪声。全局Profile Condition等待一个异步读属于已复现的阻塞边界 |
| 分发准备/判定 | 文章与配置模型已有共享；缺的是完整编译工作集复用。负向结果按文章批量事务提交，不能因CPU长尾又退回逐目标历史行；当前冷事实保留initial_decision_at已足够本轮追踪，无需新逐次账本 |
| 正向事务/CDC | Native准备、去重查找在事务外；事务里只做业务一致性与短提交，必要发布事实CDC供Read/Runtime。无需为本专项新建Writer/队列/影子历史，不把技术等待状态传播成新业务发布 |

### 10.1 已确认的计量问题

1. HTTP_PUBLIC返回结果已有http_admission_ms/queue_wait_ms，但ACCESS_RESULT事件把queue_wait_ms写成0；这是事件口径错误，不能用该列证明HTTP没有等待。
2. live_article.admission_wait_ms累计的是本次延期RPC延时，未包含defer到下一次领取的几秒；Newsfile原123.89秒任务字段只约4.1秒的原因已明确。
3. browser network_ms包含许可内Worker/Page等工作，不是纯网站网络；就绪到claim、claim到wire和wire到落定必须分开。
4. 小时refresh与failure可能重叠，精简小时桶没有分位数；当前head每约30秒flush使快轮询采样丢点。不能把IBKR观测40秒start间距当实际20秒周期失效。
5. EXACT仍可能为分钟精度，文章更新、Canonical复用、原生不需BODY、来源归属和目标首发分母须分离。本轮不复算此前全部逐源统计，也不把未发布文章数直接叫漏稿。

这些问题的修正价值是使现有少量字段/日志可解释，不是恢复逐轮事务证明或增建高频生产留存。进一步归因应优先用本轮已证明有效的业务时间戳、现有失败快照、短窗内存采样及隔离测试。

## 11. 优先级、时效收益与剩余调查

| 优先级 | 方向/闭合程度 | 实际业务影响与优化空间 | 尚未确定的部分 |
|---|---|---|---|
| P0 | 同身份Soft Claim活锁＋重试提示丢失：机制复现、同批生产特征匹配 | 可在物理空闲时让整批首次正文耗尽Tmax并失败；跨所有满足条件的浏览器BODY路径。解除无效等待的价值高于只堆浏览器资源 | 不能将所有365次延期一概归此；其他并发/节奏仍可能正常繁忙 |
| P0 | 同步规则重复编译＋单Pump：主要责任链闭合 | PR/BW等共享分发受批量负判定拖延，Bus协程也被CPU阻塞。当前规则编译复用对照约15–18倍匹配加速，只增加约2.47MB编译对象，业务语义不必改变 | 不承诺全链路同倍率；历史每个版本的CPU比例、所有Ticker规模下工作集边界仍需设计时核对 |
| P0 | Collector共享HTTP饱和：本窗口直接证实 | 正常轮询大量耗在准入直至45秒截止，20秒周期实际滑向60秒。合理增加低成本HTTP执行机会具备明确业务价值 | 不能直接选正式新上限；当前站点/出口传输变慢的组成、客户端2下一瓶颈及饱和时资源增量未全部实测 |
| P1 | BODY publisher2及早期资格持有：部分分量定量闭合 | PR/BW58%/66%时点上限满，且大段非wire也占资格；Google按最初聚合域串行化不同最终网站。低成本增加有效执行机会有空间 | PR/BW剩余等待中物化、RPC/策略、Hub/prepare各自占比尚不完整；不能把HTTP2说成唯一主因 |
| P1 | 首次恢复等待：成本和已识别0转化闭合 | 168个跨两窗已知等待样本均未转FULL，Google有效材料首发可被拖至180秒；逐文章重复查共享能力无新信息 | 不是证明所有未来恢复无价值；有限attempts尾部可能漏记早期等待后的成功，需区分具体恢复阶段 |
| P1 | 批次及Profile条件锁：结构和隔离复现闭合 | Bridge第9项、BODY先完成物化项、IBKR新callback、独立profile会被无关慢项挡住；既有逐项可靠事务不要求这些屏障 | 各项在正常生产峰值的贡献并未逐一量化，不以结构测试冒充当前主要瓶颈 |
| P2 | 高频短连/重复读/计量语义 | 降低固定架构开销，保证时效统计不会误导扩容；已有字段足够轻量修正，无需新长期留存 | Collector CPU未完成函数级分摊，且本轮目标首先是业务时效，不据低资源本身决定优先级 |

本轮没有把“当前配额存在”当成“必须保留”，也没有把增加并发当万能答案：确定性空闲活锁、串行CPU、真实共享池饱和与站点节奏是不同问题。扩容的价值应以新增真实执行机会衡量；认证、消息身份、相关性、特殊FULL门禁和可靠交付不因技术重构静默改变。

## 12. 证据索引与复核方法

证据目录：`artifacts/production/source-performance-deep-20261208/`；前轮大队列保留于 `artifacts/production/source-performance-survey-20261208/`。所有调查脚本都在证据目录，无产品代码补丁。

| 证据 | 用途 |
|---|---|
| [版本与42文件对照](../artifacts/production/source-performance-deep-20261208/hash-comparison.json) | 对实际容器与ae93原始Git blob；inventory.jsonl保留角色标签/启动时间 |
| [资源/Worker摘要](../artifacts/production/source-performance-deep-20261208/resource-summary.json) | Site121快照的真实活动身份、Worker10个及补充主机/cgroup读数 |
| [Newsfile生产对应](../artifacts/production/source-performance-deep-20261208/newsfile-competition.json)、[时序](../artifacts/production/source-performance-deep-20261208/newsfile-timeline.json) | 同批13个失败、物理窗口与反复延期；有界事件反推的局限已注明 |
| [空闲活锁隔离](../artifacts/production/source-performance-deep-20261208/isolated-claim-livelock.json) | 同年龄/错峰重试与两个控制输入；脚本isolated_claim_livelock.py |
| [主要编排隔离](../artifacts/production/source-performance-deep-20261208/isolated-mechanisms.json) | 联合HTTP容量、单Pump、Bridge、同身份Soft Claim有限空闲保留 |
| [其他阻塞隔离](../artifacts/production/source-performance-deep-20261208/isolated-more-barriers.json) | claim物化屏障、SEC持槽节奏等待、Profile全局Condition读阻塞 |
| [生产同环境规则分析](../artifacts/production/source-performance-deep-20261208/rule_profile_linux.jsonl) | 非profile匹配对照与profile定位；原始词表/材料在context.jsonl，未形成生产缓存 |
| [历史发布追踪](../artifacts/production/source-performance-deep-20261208/publication_trace.jsonl)、[积压重建](../artifacts/production/source-performance-deep-20261208/publication-backlog.json) | BODY结果、准备后段、Stream及此前旧文章负向判定时间，17/458与23/615 |
| [BODY资格占用归因](../artifacts/production/source-performance-deep-20261208/body-queue-attribution.json) | 200点重建、42/18个相交任务的wire前后阶段与Google原始hostname键 |
| [聚焦汇总](../artifacts/production/source-performance-deep-20261208/deep-summary.json)、[失败容量快照](../artifacts/production/source-performance-deep-20261208/capacity-failures.json) | 恢复转化、当前完成head及共享Collector实际持有者 |

代码坐标均以冻结ae93树为准：`site_strategy/budget.py:239–425`；`site_strategy/service.py:341、1467、1802、2090、2270、4166`；`site_strategy/worker_manager.py:175、426`；`message_bus_v2/publisher_http.py:81、131、212、441`；`message_bus_v2/collection_plane/worker.py:412、464、755`；`collection_plane/lean_store.py:371、490`；`collection_plane/bridge.py:60`；`message_bus_v2/live.py:86、433、593`；`live_repository.py:448、577、606、970、1025、1216、1424`；`relevance.py:39`；`content_enrichment/service.py:239、699`；`content_enrichment/managed.py:116`；`message_bus_v2/ibkr_news.py:767`；`sec_edgar/http.py:136`。

本报告已经达到下一轮架构方案所需的主要机制与业务边界认知；尚未确认的成本分摊保留为明确的不确定项，没有用精确数字或新增永久诊断体系掩盖证据缺口。

收尾只读核验为12/07 21:18:36Z（北京时间12/08 05:18:36）：上述七个相关角色的镜像和启动时间相对调查起点均未改变，未在本轮进行角色切换。文档表格、证据链接、42文件匹配与隔离控制结果已校验；verification.json记录回执，后续仍须按实际生产版本复核，不把本报告当永久状态证明。
