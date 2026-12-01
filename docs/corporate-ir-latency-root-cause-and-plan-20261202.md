# 企业 IR Press Release：近两周全量延时排查与秒级优化方案

日期：2026-12-02。**本轮为排查和方案，不实施生产代码、配置、轮询或模型策略变更。** 全部结论区分已证实事实、机制风险和仍缺证据的细分归因。

## 1. 范围、版本与主要结论

样本按北京时间11月18日00:00起（UTC 2026-11-17 16:00），截至本轮初始全量快照，覆盖近两周所有企业IR文章，而非抽选几个ticker：26条文章工作记录，其中23条PUBLISHED、1条DEDUPLICATED、1条ADMISSION_REJECTED、1条SUPPRESSED。23条已发布消息全部关联Runtime Case；其W1/W2轮次、W3 stage及49个关联Worker Job均已核对。另检查24个应调度入口近两小时自然周期，以及最近30分钟物理请求/容量。SMMT暂停保留，不纳入应调度入口。

本轮发现生产已由其他发布更新：Collector、Bus、BODY统一镜像`sha256:7406b01f065a3749cd1028f8f800b4d014b979aa03c2f0754ea6b8c637a6cfd6`，约UTC21:21–21:22启动；Scheduler镜像`sha256:26191e309aa087986f475e577f81e9268af31560994b82901a60ca30fc75824e`。已取实际运行文件对照，没有沿用上轮镜像作为当前代码。

**主要判断：**

- 没有发现企业IR统一设置“抓到后固定等待120秒”的机制。23条已发布文章中22条发现→Bus发布为1–7秒，均值2.02秒、P95 2.93秒；另1条RKLB是严重历史异常，不能排除出总体：全23条均值281.92秒、P95 7.15秒、最大6439.77秒。
- “约两分钟后才继续”确实存在相近的不同慢段，不能混成一个抓取问题。COIN有约115秒SDK执行；NBIS有W1两轮间204.28秒非模型空档，以及W3 accepted→Worker Job创建82.61秒空档。缩短轮询均不能修复这些已抓到后的延迟。
- “约90秒真实延时”有一部分来自整点估算。PRAX、XENE正文已给出精确到秒的时间，分别在21:01:23、21:01:34；其Bus发布时间分别21:01:28.086、21:01:39.091，真实标注时间差约5秒，而非按21:00估算的88/99秒。按用户要求仍保留整点估算列，不能把估算直接叫作源站真实发布时间。
- NBIS日期精度消息仍有整点估算86.29秒，且有共享缓存30秒、实际轮询相位和局部调度/传输长尾。MU Newsroom公开列表带6小时缓存声明。**缩短轮询之前必须处理入口新鲜度；只改20→5无法消除缓存/源站生成延迟。**
- 当前不是全部20秒：BE绑定30秒，BE/MU IR入口代码又各有30秒硬下限。IR固定6个并发任务，无比其他所有源更高的端到端优先级规则；BODY候选按publisher和ready时间排队。
- 根据用户最新优先级确认，**IR允许扩执行槽，不以现有6槽为优化上限**。建议IR任务槽6→16支撑2秒主目标；快入口进一步到1秒时准备32槽。原6槽下的过载推算仅说明必须配套扩容，不构成拒绝1–2秒的理由。扩的是异步I/O任务预算，不是新增16/32个浏览器或CPU进程。单入口慢响应、限速和缓存仍须单独处理。

## 2. 问题一：抓到之后为何出现分钟级停顿

### 2.1 采集与Bus主链并无统一两分钟缓冲

实际路径是`独立IR端点轮询 → capture持久化 → CaptureBridge → live_articles → BODY → live_deliveries发布 → Runtime Case → W1/W2 → W3`。IR消息使用`publication_mode=immediate`，没有启用300秒buffer；该buffer参数虽然存在于对象里，不代表生效。

CaptureBridge有数据时按现有短循环交接，失败走既有持久重试；BODY已有前台/后台区分，但前台没有IR最高优先级。CPU/SQL/IO争用和旧工作会让队列产生长尾。这是可发生机制，不能仅凭代码把每个历史异常都归因到某个队列。

### 2.2 已证实的不同慢段

下列时间均为UTC，完整文章和Case清单在后文。

|案例|实际时间线|能够确认的原因边界|
|---|---|---|
|COIN 11月25日19:53，Operating Inside the Guardrails|发现19:53:09.232；Bus19:53:10.898；Case19:53:11.087；W1已于19:53:11.660开始；W3 SDK19:53:20.184发出→19:55:15.472完成|SDK执行115.29秒；Worker排队161ms、冷启动115ms，遥测无命令/MCP调用。不是抓取后空等，也不是固定120秒本地准入。不能把SDK整段进一步声称全是模型推理，内部服务端排队/推理未细分|
|COIN 11月25日18:31，Security Proof of Work|发现18:31:49.629；Bus18:31:50.958；W1 18:31:51.932开始；W3 stage18:32:00.666→18:33:41.846提交|约101秒处在W3阶段，不在发现→处理启动阶段|
|NBIS 12月1日10:01，全球伙伴生态|发现10:01:19.142；Bus10:01:26.288；Case10:01:59.878；W1 R1 10:02:06.611→10:02:13.534；W1 R2直到10:05:37.815才开始|发布→Case33.59秒；W1 R1结果后→R2请求前204.28秒，是明确非模型空档。W2 R2结束→R3开始另有189.40秒，不能用R1/R2模型耗时解释|
|同一NBIS的W3|stage accepted10:05:53.121；实际Job created10:07:15.728；SDK10:07:16.135→10:07:31.558；stage committed10:07:34.888|accepted→Job创建82.61秒发生在Worker实际入队前；SDK约15.42秒。不能把stage accepted当作模型实际启动，也不能把82秒叫Worker排队|
|RKLB 11月18日，Inside Electron’s First 100 Launches|发现09:52:15.811；首次BODY claim11:38:52.142；首次结果11:38:55.051；发布11:39:35.579；Case11:44:09.559|发现→首次claim6396.33秒；发布→Case273.98秒。属于历史严重积压/恢复异常，绝非秒级达标；旧capture交接明细已不在当前保留表，不能精确锁定当时哪次lease/进程故障|
|RKLB 11月27日，同一Electron新闻的updates入口|发现07:04:59.659；BODY claim07:11:38.005；最终DEDUPLICATED|这是重复入口的398秒旧工作，不能当成第一条新闻7分钟后才发布；同文IR入口在01:39:40已发布|

NBIS慢段前后执行的代码包括版本固定Event详情读取、R2输入冻结/持久化及模型调用前准备；W3 accepted后也包含上下文/准备/提交等步骤。当前历史记录没有为这些子步骤提供该Case的一一对应耗时，因此**204秒和82秒的具体阻塞函数尚未被实证锁定**。同一时段现存effect-pump计时有单次claim 38.54秒，但缺Case关联，不能据此直接判定NBIS空档全部是SQLite锁。只读查询也未取得可用的该Case细分日志。下一阶段优先补齐原有span边界并用冻结输入复现，不能直接上“加线程/减超时”修复。

11月27日RKLB和11月28日COIN的Case早于现存最早turn数小时。Case重跑会覆盖/更新现存轮次，当前最早存活turn不能证明那之前从未请求模型。本报告保留这些时间，不将其编造为确定的首次启动等待。

### 2.3 计时盲点本身需要先修

IR专用`IrBodyReader/PublicHttp.Capture`没有完整传递物理发送见证和FetchAttempt。近两周25条有首次BODY结果的记录都缺initial_request_at；部分结果`network_attempted=false`，尽管实际通过IR HTTP获取正文。first_fetch_at只是工作claim，不能当作真实wire-send。上一轮通用BODY时间戳补丁没有覆盖这一专用路径。

因此本源的首次BODY网络耗时目前不能可靠评估；方案应在现有Capture/FetchAttempt上补字段，不新增遥测服务、不回填虚假时间、不重跑全部历史消息。

## 3. 问题二：约90秒源站发表到发布的长尾

### 3.1 时间证据必须分两列

正文/接口有可信时间时使用其明确值；只有日期时，按用户要求以发现所在小时整点作估算基线，并标为`HOUR_ESTIMATE`。这只是经营目标的保守告警参考，不能证明源站在该整点已经公开可见。源站datePublished本身也不等于网络实际可见时刻，两者都应与内部耗时分开。

- PRAX：11月30日正文16:01:23 EST，即21:01:23Z；21:01:26.202发现、21:01:28.086发布。真实标注差5.09秒；若无精确值按21:00算是88.09秒。
- XENE：12月1日正文16:01:34 EST，即21:01:34Z；21:01:36.878发现、21:01:39.091发布。真实标注差5.09秒；整点估算99.09秒。
- NBIS：12月1日只有日期，按10:00估算到10:01:26.288为86.29秒；内部发现→发布7.15秒，主要差额在发现之前，不能归为采集后两分钟等待。
- SECZ：明确时间21:30:00，21:30:48.017发现、21:30:50.047发布，为50.05秒；前一轮请求21:29:59.710发起，21:30:20.549才返回，后续相位跳到21:30:39.683。慢传输和“完成后选下一个整周期”已经足以放大一次轮询间隔；未保留旧响应体，不能证明21:30:20那页是否已含该文章。

### 3.2 各入口的新鲜度风险与有界对照

沿生产相同方法/路径，仅对三个相关入口做配置路径与nonce/no-cache对照，没有改变生产采集。对照覆盖同样条目，并非减条目换速度。

|入口|实际响应证据|判断|
|---|---|---|
|MU Newsroom|配置GET：200，`Cache-Control: public, max-age=21600`、TCP_HIT、Age=0；nonce对照200/TCP_MISS，12条列表一致|存在最长6小时的边缘缓存声明；Age=0不证明发布时从未被缓存延迟。nonce可得到MISS，但旧文章一致不能验证下次新文章会更快；需定向改新鲜请求并观察自然新发布|
|NBIS newsroom|200，`max-age=0, s-maxage=30, stale-if-error=86400`；nonce/no-cache对照仍TCP_HIT、同etag、同10条|没有证实随机查询参数能绕过该共享缓存。额外只读POST候选未通过列表契约，不采用。不能在此直接宣称加随机数即修复|
|PRAX|生产已用POST；200，`private, no-cache, must-revalidate`，有/无nonce均10条一致|当前无证据支持再迁移列表；原样本正文精确时间已解释约90秒估算差异|

HTTP请求`no-cache`要求验证缓存，不是保证每次源站生成全新页面；缓存新鲜度与本文记录的新消息可见性仍需分开验证。[RFC 9111 HTTP Caching](https://www.rfc-editor.org/rfc/rfc9111.html#section-5.2.1.4)。

NBIS相关周期持续成功：10:00:35.469、10:00:50.386、10:00:59.041收到有效列表，随后10:01:19.142发现文章；其中10:00:18.962应调度的一轮实际10:00:31.927才发起，另有约11秒传输。**存在上游可见性/缓存、20秒相位和局部调度长尾三项叠加机制；现有记录不足以把86秒精确分摊到缓存与源站实际晚发。**

## 4. 当前执行机制与容量约束

- 24个应调度入口：BE/MU IR实际30秒，其余22个约20秒。`polling_cadence.unit_interval`对BE/MU有max(30,base)；仅改source默认或binding不能让它们到5秒。
- `corporate_ir.schema.endpoints()`又以binding周期覆盖端点周期，直接填端点5秒也可能不生效，必须统一实际周期入口和控制面展示。
- source执行并发固定6；普通HTTP仍24。RSS/HTTP竞速会先on_page提交胜出结果，再等另一分支结束，最慢分支可占住整轮/source槽；下一轮按完成时刻选未来相位。**竞速未把首条新闻等到慢分支才交接，但会影响后续刷新。** 不能盲目取消另一有效分支或删掉其独有覆盖。
- 当前BODY前台按publisher、ready时间及每publisher2个claim限制，没有IR最高优先级；CaptureBridge轮询公平也未给IR显式优先。W1/W2和W3还有各自准备、入队和执行阶段；源级优先不等于全链路已优先。

最近30分钟：2096次IR周期、2410个物理请求，约1.339请求/秒；平均同时占用任务槽1.02，平均网络在途0.62。按同一逐入口样本推算，2秒时平均物理网络在途约6.38，1秒时约12.76；IR任务槽与HTTP物理在途是两个预算，不能互相替代。24入口平均单轮耗时之和约21.02秒，耗时最高UAMY均值3.53秒/P95 4.59秒。模拟只改变间隔、保持耗时不变：

|全入口间隔|估算平均任务槽需求|占现有6槽|评估|
|---|---:|---:|---|
|20秒|1.05|17.5%|与当前负载数量级一致，BE/MU例外30秒|
|10秒|2.10|35.0%|推荐第一阶段|
|5秒|4.20|70.1%|短灰度/慢入口过渡档，最终主目标为扩槽后的2秒|
|3秒|7.01|116.8%|扩到12槽后约58.4%，可作为过渡|
|2秒|10.51|175.2%|扩到16槽后约65.7%，推荐主目标|
|1秒|21.02|350.4%|扩到32槽后约65.7%，快入口进阶目标；另验HTTP预算|

这是平均容量模型，不是压测或新消息SLA证明；P95突发、共同代理、CPU/IO争用与新鲜请求的服务耗时均会增加实际需要。当前主机load约19，不能以普通HTTP还有空槽就盲目扩容。

## 5. 建议执行方案：先移除慢段，再逐入口加速

### 阶段A：先修复可验证的机制和计时，不动模型判断

1. IR专用HTTP Capture→FetchAttempt补上真实request-start/result、同次操作ID；在已有pipeline_trace明确发现、capture提交、Bus接收、BODY claim/首发、Case接收、W1请求、W3 Job创建/SDK发出。共享缓存/原生正文单列，缺起点仍NA。
2. 对NBIS已确定的204秒W1跨轮空档、82秒W3提交前空档，在**既有**BoundaryTrace内补Event详情读取、冻结输入保存、W3上下文准备/实际提交四处边界。使用该Case已冻结输入做只读准备重放，模型接口用stub，不新发付费模型请求、不重跑历史业务、不覆盖原Case。
3. 以复现结果修最慢同步读取/重复解码/写锁等待：优先复用本Case冻结版本和已准备内容，清理重复读写；历史加载失败走现有恢复，不能拿新版本替换冻结输入。若证明是容量队列，再让IR实时任务优先，**不先改模型、轮次或语义阈值**。
4. 采集/BODY沿现有执行器增加IR优先规则，原队列内IR先于普通源和recheck，考虑在24普通HTTP预算内为IR预留2个可借用名额，仍限制总在途24；IR BODY首阶段保留现有4槽配置和publisher限制，核实实际全局BODY HTTP准入上限，不能把4个reader槽等同于4个同时网络请求，不新建服务/独立持久队列。活跃研究/交易不取消、不抢停。
5. 新数据准确标记日期精度，修复`precision=day`却标EXACT的同类新输入路径；历史评估并列精确/估算值，不批量改写旧模型样本和历史结果。

A阶段验收：IR从有效列表收到→Bus发布P95≤3秒、最大常态≤10秒；发布→Case≤1秒P95、Case→首次W1请求≤2秒P95。历史恢复、重复入口和已知外部失败单列，完整总表仍保留，不能靠剔除异常宣布达标。若NBIS204秒子步骤仍未复现，状态保持待定位，不能假称修复。

### 阶段B：定向处理入口新鲜度和请求尾部

- MU Newsroom采用已验证列表契约的定向新鲜请求；nonce按轮询桶生成，不做额外补漏扫描，保留原12条范围及MU IR另一入口。必须以自然新文章证明效果；缓存MISS的代价进入容量评估。
- NBIS保留现有有效GET，先验证同站官方数据入口/源站认可的重新验证方式；当前nonce和POST都没有证明解决缓存，不先投入生产。若官方只每30秒生成共享列表，应明确该上游下界，不能以5秒请求间隔假装5秒可见。不得切到转载源替代企业首发。
- Q4类（BE、MU IR）不把已有限速的RSS从30秒一起拉到5秒。复用现有race_lanes检查点，让较新且验证有效的API分支先10秒、后5秒，RSS保留30秒覆盖；仍一个端点owner、独立分支checkpoint，不启动新队列。API也必须独立验证限速与条目覆盖，未经验证不解除30秒保护。
- SECZ等慢请求入口优先复用连接/验证较快固定出口和小型列表响应；当前20秒上仍出现单轮20.8秒，改5秒前必须先缩短该尾部。只做同一业务接口的优化，不缩小栏目/条数，不把失败改绿。
- 竞速胜出仍立即持久化；解决慢分支长期占source槽时沿已有lane checkpoint安排其自己的下一次due，不任意取消健康覆盖分支、不加额外防漏巡检。

### 阶段C：IR优先扩容，2秒主目标、1秒快入口

本节按用户最新指示修订：**执行槽可扩，IR是最高优先级**。原6槽用于基线评估，不是业务上限。

1. 在入口新鲜度和链路慢段得到验证后，将IR source任务槽由6扩至16。稳定HTTP/JSON入口先以5秒做短灰度，立即以自然错误率/传输尾部和队列证据决定进入2秒；不把10秒设为必须长期停留阶段。原24个入口范围、条数和独立owner不变，SMMT继续暂停。
2. 2秒目标的估算平均任务需求10.51槽，16槽约65.7%利用率，留约34%余量。只增加现有async执行上限，不新增Chrome/服务/持久队列。共享HTTP内先给IR约8个保障名额并优先借用空闲额度；总普通HTTP24先保持，不能让IR任务停在普通源后面。若实际新鲜路径RTT更高，按新测量扩预算，不拿旧缓存HIT均值承诺。
3. 经验证单轮稳定亚秒的入口进一步1秒，并准备IR任务上限32：同一估算21.02槽、32槽约65.7%利用率。若实测共享HTTP24出现等待，再把普通HTTP执行总预算按24→32→40分档扩容；40档中可给IR16个保障名额、普通源仍保留24个能力，允许空闲借用但总在途严格≤40。**这些是拟评估档位，不预先全量打开40槽。** 主机CPU/IO受压时首先降低非实时后台优先级，不停止活跃研究或交易。
4. 单入口仍禁止无界重叠。同一endpoint一次请求平均3.5秒（当前UAMY），即使source扩32，也不能靠更多source槽做到该入口每秒一份新回执。先缩短/替换为同站有效轻量列表；未解决时该入口实际3–5秒单列，不把配置1秒冒充实际1秒。必要的有界重叠需单独证明检查点顺序/去重安全，本轮不默认引入。
5. BE/MU慢RSS继续30秒保护，较新API分支按10→5→2/1秒逐档验证限速和新鲜度，不能靠扩槽解除供应方限制。其他入口按实际RTT独立推进，不因一个慢入口拖住全源；配置页面同步显示目标/实际/受限原因。
6. IR BODY也要优先。先核实原IrBodyReader4槽受共享BODY HTTP上限约束的实际并发并给予准入优先；如自然同分钟多ticker发布暴露瓶颈，reader和HTTP保障名额配套调整，本源正文目标4→8，与普通BODY工作共享现有进程，保留publisher边界。不能只扩列表而让正文仍排队，也不绕过FULL标准来提速。
7. IR在原CaptureBridge、BODY候选、Runtime实时Case及W3提交前准备中均显式高优，已有任务不抢停。优先级改善不等于模型执行时长必然缩短；没有证据把115秒SDK执行归为抓取故障，不能顺便削上下文、改轮次/判断或换模型。

技术验收按**每个入口**的有效刷新P95、实际wire-send间隔、调度迟到、HTTP等待和错误率，不只看source配置值。2秒入口先要求刷新P95≤3秒，1秒入口≤1.5–2秒；发生Retry-After/源站拒绝时尊重原退避，仅相应入口退回上一档。实际新消息主目标：精确源站标注→Bus发布P95≤5秒（首阶段≤10秒），内部发现→首次W1请求P95≤3秒。**这些是待实施验收目标，尚未达成。** 源站缓存/实际晚发、日期估算列继续保留，不以轮询200代替自然首发样本。

### 需要同步的业务取舍

- 优先消除抓到后的等待，并确保IR在现有资源内优先；不优先牺牲其他活跃任务。
- 2秒是配套扩16槽后的主目标，快入口争取1秒并准备32槽；全入口真实1秒仍受响应耗时、缓存/限速约束。
- 企业页面给出精确到秒的时间时优先用它；日期缺失的整点估算继续展示，但不得伪装“真实源站可见时间”。
- 保留全部入口和已订阅范围；Q4 API/RSS不同节奏只减少重复请求频次，不删除覆盖。未验证新路径不迁移生产。
- 本轮不实施；本方案仍将历史证据缺口和未定位到单函数的空档列为未完成，不声称所有根因都已确定。

## 6. 近两周全部26条文章：未过滤异常或未发布项

时间均为UTC；缺值为NA。序号在后续表保持一致。

|序号|Ticker / 入口|完整标题|首次发现|最终状态 / BODY|
|---|---|---|---|---|
|1|XENE / xene.press|[Xenon Announces FDA Acceptance of New Drug Application for Azetukalner as a Treatment for Focal Seizures](https://investor.xenon-pharma.com/news-releases/news-release-details/xenon-announces-fda-acceptance-new-drug-application-azetukalner)|12-01 21:01:36.878|PUBLISHED / FULL|
|2|COIN / coin.blog|[Consumer Protection Tuesday: How to Detect and Avoid Romance Scams](https://www.coinbase.com/blog/consumer-protection-tuesday-how-to-detect-and-avoid-romance-scams)|12-01 19:07:50.471|PUBLISHED / UNAVAILABLE|
|3|COIN / coin.blog|[Consumer Protection Tuesday: How to Detect and Reject Bitcoin ATM Scams](https://www.coinbase.com/blog/consumer-proteciton-tuesday-how-to-detect-and-reject-bitcoin-atm-scams)|12-01 19:06:30.408|PUBLISHED / UNAVAILABLE|
|4|COIN / coin.blog|[What Anthropic’s quantum research means for crypto](https://www.coinbase.com/blog/what-antropics-quantum-research-means-for-crypto)|12-01 15:04:30.373|PUBLISHED / UNAVAILABLE|
|5|MU / mu.newsroom|[Micron Expands AI PC Memory Portfolio With Industry’s First 1-Gamma 64GB DDR5 CSODIMM and CUDIMM Modules](https://www.micron.com/about/press/news/micron-expands-ai-pc-memory-portfolio)|12-01 14:08:42.725|PUBLISHED / FULL|
|6|NBIS / nbis.press|[Nebius expands enterprise access to its AI Cloud through global partner ecosystem](https://nebius.com/newsroom/nebius-expands-enterprise-access-to-its-ai-cloud-through-global-partner-ecosystem)|12-01 10:01:19.141|PUBLISHED / FULL|
|7|COIN / coin.ir|[Coinbase to Participate in the Goldman Sachs Financial Services Conference](https://investor.coinbase.com/news/news-details/2026/Coinbase-to-Participate-in-the-Goldman-Sachs-Financial-Services-Conference/default.aspx)|11-30 23:11:25.374|PUBLISHED / FULL|
|8|SECZ / secz.press|[Securitize Joins MSCI USA Small Cap Index](https://investors.securitize.io/news/news-details/2026/Securitize-Joins-MSCI-USA-Small-Cap-Index/default.aspx)|11-30 21:30:48.017|PUBLISHED / FULL|
|9|PRAX / prax.press|[Praxis Precision Medicines to Present Clinical and Preclinical Data from Epilepsy Portfolio at 2026 American Epilepsy Society (AES) Annual Meeting](https://investor.praxismedicines.com/news-releases/news-release-details/praxis-precision-medicines-present-clinical-and-preclinical-data)|11-30 21:01:26.202|PUBLISHED / FULL|
|10|NBIS / nbis.press|[Nebius to participate in upcoming investor conferences](https://nebius.com/newsroom/nebius-to-participate-in-upcoming-investor-conferences-2026)|11-30 16:00:29.154|PUBLISHED / FULL|
|11|COIN / coin.blog|[AI and cryptography: What we know and how we protect client assets](https://www.coinbase.com/blog/ai-and-cryptography-what-we-know-and-how-we-protect-client-assets)|11-28 17:20:20.839|PUBLISHED / UNAVAILABLE|
|12|RKLB / rklb.updates|[MISSION SUCCESS: Rocket Lab Launches 101st Electron Mission](https://rocketlabcorp.com/updates/mission-success-rocket-lab-launches-101st-electron-mission/)|11-27 07:04:59.659|DEDUPLICATED / FULL|
|13|RKLB / rklb.ir|[MISSION SUCCESS: Rocket Lab Launches 101st Electron Mission](https://investors.rocketlabcorp.com/news-releases/news-release-details/mission-success-rocket-lab-launches-101st-electron-mission)|11-27 01:39:38.692|PUBLISHED / FULL|
|14|CEG / ceg.press|[Constellation Completes Divestiture of Legacy Calpine PJM Generation Assets to LS Power](https://www.constellationenergy.com/news/2026/11/constellation-completes-divestiture-of-legacy-calpine-pjm-generation-assets-to-ls-power.html)|11-25 21:30:36.964|ADMISSION_REJECTED / FULL|
|15|COIN / coin.blog|[Operating Inside the Guardrails: Scaling Governance with AI and Deterministic Policy](https://www.coinbase.com/blog/operating-inside-the-guardrails-scaling-governance-with-ai-and-deterministic-policy)|11-25 19:53:09.231|PUBLISHED / UNAVAILABLE|
|16|COIN / coin.blog|[Coinbase Security Proof of Work: Using AI to find and fix security bugs](https://www.coinbase.com/blog/coinbase-security-proof-of-work-using-ai-to-find-and-fix-security-bugs)|11-25 18:31:49.628|PUBLISHED / UNAVAILABLE|
|17|BE / be.press|[Bloom Energy Joins Nashville Firefighters to Support Local Students and Families Ahead of Tennessee-Vanderbilt Matchup](https://investor.bloomenergy.com/press-releases/press-release-details/2026/Bloom-Energy-Joins-Nashville-Firefighters-to-Support-Local-Students-and-Families-Ahead-of-Tennessee-Vanderbilt-Matchup/default.aspx)|11-25 15:12:23.279|PUBLISHED / FULL|
|18|COIN / coin.blog|[Consumer Protection Tuesday: Working together to counter North Korean criminals](https://www.coinbase.com/blog/consumer-protection-tuesday-working-together-to-counter-north-korean-criminals)|11-25 08:30:08.768|SUPPRESSED / None|
|19|INTC / intc.press|[Intel Corporation to Participate in Upcoming Investor Conferences](https://www.intc.com/news-events/press-releases/detail/1788/intel-corporation-to-participate-in-upcoming-investor)|11-23 21:30:44.409|PUBLISHED / FULL|
|20|BE / be.press|[Bloom Energy Supports Lincoln Fire & Rescue Ahead of Ohio State-Nebraska Matchup](https://investor.bloomenergy.com/press-releases/press-release-details/2026/Bloom-Energy-Supports-Lincoln-Fire--Rescue-Ahead-of-Ohio-State-Nebraska-Matchup/default.aspx)|11-20 21:37:10.652|PUBLISHED / FULL|
|21|ONDS / onds.press|[Ondas, Palantir and Regna AI Host Key Defense Technology Leaders to Accelerate the Path from AI Innovation to Fielded Capability](https://ir.ondas.com/press-releases/detail/343/ondas-palantir-and-regna-ai-host-key-defense-technology)|11-20 13:30:31.830|PUBLISHED / FULL|
|22|MU / mu.ir|[Micron Technology to Report Fiscal First Quarter Results on December 17, 2026](https://investors.micron.com/news/press-release/2026/Micron-Technology-to-Report-Fiscal-First-Quarter-Results-on-December-17-2026/default.aspx)|11-19 21:01:25.856|PUBLISHED / FULL|
|23|BE / be.press|[TIME Names Bloom Energy Among America’s Top Manufacturers of 2027](https://investor.bloomenergy.com/press-releases/press-release-details/2026/TIME-Names-Bloom-Energy-Among-Americas-Top-Manufacturers-of-2027/default.aspx)|11-18 23:13:41.107|PUBLISHED / FULL|
|24|COHR / cohr.corporate|[Coherent Ranks #33 on TIME's America's Top Manufacturers 2027 List](https://ir.coherent.com/news-releases/news-release-details/coherent-ranks-33-times-americas-top-manufacturers-2027-list)|11-18 19:15:59.494|PUBLISHED / FULL|
|25|ONDS / onds.press|[Ondas and Aston Martin Aramco Formula One Team Launch Multi-Year Partnership Built for "Speed to Decision"](https://ir.ondas.com/press-releases/detail/342/ondas-and-aston-martin-aramco-formula-one-team-launch)|11-18 16:30:11.846|PUBLISHED / FULL|
|26|RKLB / rklb.updates|[‘Trust Me, It’s Gonna Take Off’: Inside Electron’s First 100 Launches](https://rocketlabcorp.com/updates/trust-me-its-gonna-take-off-inside-electrons-first-100-launches/)|11-18 09:52:15.811|PUBLISHED / FULL|

### 6.1 逐条处理分段

单位秒。BODY首次claim是工作开始，尚不能替代物理HTTP发送。W1时间为现存最早轮次；RKLB 11/27、COIN 11/28可能含恢复/重跑，不能认定是从未执行过的初次等待。

|序号|发现→claim|发现→首次BODY结果|发现→Bus发布|Bus发布→Case|现存最早W1/W2请求|
|---|---|---|---|---|---|
|1|0.563|1.798|2.213|0.160|12-01 21:01:40.643|
|2|0.683|1.272|1.730|0.431|12-01 19:07:54.033|
|3|0.610|1.620|1.832|0.342|12-01 19:06:33.747|
|4|0.431|1.803|2.061|0.121|12-01 15:04:33.672|
|5|0.321|1.038|1.235|0.354|12-01 14:08:45.728|
|6|2.717|6.259|7.146|33.590|12-01 10:02:06.610|
|7|0.428|2.789|2.934|0.413|11-30 23:11:29.843|
|8|0.472|1.844|2.030|0.223|11-30 21:30:51.279|
|9|0.518|1.776|1.883|0.211|11-30 21:01:29.487|
|10|0.299|0.731|1.105|0.360|11-30 16:00:31.484|
|11|0.584|1.648|1.921|0.257|11-29 07:14:27.633|
|12|398.346|399.344|NA|NA|NA|
|13|0.274|1.687|1.779|0.100|11-27 07:37:53.672|
|14|0.677|1.365|NA|NA|NA|
|15|0.634|1.591|1.666|0.189|11-25 19:53:11.659|
|16|0.205|1.252|1.329|0.118|11-25 18:31:51.932|
|17|0.168|1.287|1.729|0.227|11-25 15:12:26.585|
|18|NA|NA|NA|NA|NA|
|19|0.491|1.177|1.255|0.232|11-23 21:30:47.302|
|20|0.391|1.937|2.205|0.285|11-20 21:37:13.730|
|21|0.413|0.825|1.229|1.765|11-20 13:30:35.608|
|22|0.526|1.887|2.304|0.134|11-19 21:01:29.466|
|23|0.356|1.507|1.683|1.886|11-18 23:13:46.199|
|24|0.494|1.344|1.765|0.398|11-18 19:16:02.822|
|25|0.581|1.044|1.461|1.930|11-18 16:30:16.046|
|26|6396.330|6399.240|6439.768|273.980|11-18 11:44:13.809|

### 6.2 源站标注与整点估算并列

仅23条实际发布消息有此差值；另外3条不伪造发布时间。按日期精度判断DATE，避免旧EXACT误标。整点估算按发现所在小时，不是把当天午夜当发表时间。原文真实发布可能晚于或早于该小时，估算不进入精确时效分布。

|序号|源站当前标注 / 精度|Bus发布|标注→发布（秒）|日期缺失按整点→发布估算（秒）|
|---|---|---|---|---|
|1|12-01 21:01:34.000 / second|12-01 21:01:39.091|5.091|NA|
|2|12-01 05:00:00.000 / day|12-01 19:07:52.201|NA|472.201|
|3|12-01 05:00:00.000 / day|12-01 19:06:32.239|NA|392.240|
|4|12-01 05:00:00.000 / day|12-01 15:04:32.433|NA|272.434|
|5|12-01 05:00:00.000 / day|12-01 14:08:43.961|NA|523.961|
|6|12-01 05:00:00.000 / day|12-01 10:01:26.287|NA|86.288|
|7|11-30 23:11:00.000 / exact|11-30 23:11:28.309|28.309|NA|
|8|11-30 21:30:00.000 / exact|11-30 21:30:50.047|50.047|NA|
|9|11-30 21:01:23.000 / second|11-30 21:01:28.085|5.086|NA|
|10|11-30 05:00:00.000 / day|11-30 16:00:30.259|NA|30.259|
|11|11-28 05:00:00.000 / day|11-28 17:20:22.760|NA|1222.761|
|13|11-27 01:39:27.000 / second|11-27 01:39:40.471|13.471|NA|
|15|11-25 05:00:00.000 / day|11-25 19:53:10.898|NA|3190.898|
|16|11-25 05:00:00.000 / day|11-25 18:31:50.957|NA|1910.958|
|17|11-25 15:12:00.000 / exact|11-25 15:12:25.009|25.009|NA|
|19|11-23 21:30:00.000 / exact|11-23 21:30:45.664|45.665|NA|
|20|11-20 21:37:00.000 / exact|11-20 21:37:12.857|12.858|NA|
|21|11-20 13:30:00.000 / exact|11-20 13:30:33.060|33.060|NA|
|22|11-19 21:01:00.000 / exact|11-19 21:01:28.160|28.160|NA|
|23|11-18 23:13:00.000 / exact|11-18 23:13:42.790|42.790|NA|
|24|11-18 19:15:19.000 / second|11-18 19:16:01.260|42.260|NA|
|25|11-18 16:30:00.000 / exact|11-18 16:30:13.307|13.308|NA|
|26|11-18 05:00:00.000 / day|11-18 11:39:35.579|NA|9575.579|

### 6.3 全部23条Case的下游阶段

accepted_at不是SDK实际发起；双路执行的最早SDK发出与最晚完成分别列出，包含post-decision operations会混淆判断，本表只取trade_decision及A/B。最后一列仅计每个lane同Case现存相邻轮次间正空档，不等于已归因的排队。

|Ticker / Case|Case创建|W3主stage接受|Worker Job创建（最早）|SDK发出（最早）|SDK完成（最晚）|最大跨轮空档秒|
|---|---|---|---|---|---|---|
|XENE / case_f7a04f7917bd4936bf5f4be04ad11a80|12-01 21:01:39.250|12-01 21:01:44.822|12-01 21:01:45.639|12-01 21:01:45.693|12-01 21:01:58.060|0.269|
|COIN / case_214be7b648b44831994470d87d636768|12-01 19:07:52.632|12-01 19:07:58.739|12-01 19:07:59.379|12-01 19:07:59.422|12-01 19:08:17.596|0.421|
|COIN / case_0ab18618f60b4f8aaeecc3ea67aa02a9|12-01 19:06:32.581|12-01 19:06:39.256|12-01 19:06:39.936|12-01 19:06:39.980|12-01 19:06:52.124|0.326|
|COIN / case_67c961a6394741a2a372c32941d8032c|12-01 15:04:32.555|12-01 15:04:57.542|12-01 15:04:58.214|12-01 15:04:58.302|12-01 15:05:54.936|0.499|
|MU / case_cbc5006710614026aa2469b738438064|12-01 14:08:44.315|12-01 14:09:11.205|12-01 14:09:12.855|12-01 14:09:12.914|12-01 14:15:05.188|1.411|
|NBIS / case_62b7171417af42f793dd4cf464ee0f5a|12-01 10:01:59.877|12-01 10:05:53.121|12-01 10:07:15.727|12-01 10:07:16.135|12-01 10:07:31.557|204.282|
|COIN / case_e0ac8c8906cd4dbbada7f51268ec38bc|11-30 23:11:28.721|11-30 23:11:33.583|11-30 23:11:34.178|11-30 23:11:34.241|11-30 23:11:40.856|0.279|
|SECZ / case_1cbfd76de0764fc79487ec902fcd6585|11-30 21:30:50.269|11-30 21:30:55.318|11-30 21:30:55.965|11-30 21:30:56.022|11-30 21:31:27.193|0.214|
|PRAX / case_f4bb03a36d1647b294b21a565e4af024|11-30 21:01:28.296|11-30 21:01:39.087|11-30 21:01:40.201|11-30 21:01:40.237|11-30 21:01:57.899|0.382|
|NBIS / case_857d0049b3a2408e99ae1e5c6575ccb3|11-30 16:00:30.618|11-30 16:00:36.793|11-30 16:00:37.205|11-30 16:00:37.242|11-30 16:00:45.544|0.179|
|COIN / case_ea3563fd135b43f189773913f612d738|11-28 17:20:23.017|NA|NA|NA|NA|0.575|
|RKLB / case_85a52c0284ff414993c56ec7dd43f749|11-27 01:39:40.571|11-27 08:03:15.494|11-27 08:03:16.716|11-27 08:03:16.830|11-27 08:04:29.530|1.264|
|COIN / case_99ab49a325a5405893c340dd7076a48c|11-25 19:53:11.086|11-25 19:53:19.654|11-25 19:53:20.134|11-25 19:53:20.184|11-25 19:55:15.472|0.222|
|COIN / case_fd6e2e16af6744459c10c8358a864c03|11-25 18:31:51.075|11-25 18:32:00.665|11-25 18:32:01.102|11-25 18:32:01.157|11-25 18:33:40.978|0.057|
|BE / case_da1635a37d7141aab0c5d548085a3ede|11-25 15:12:25.236|11-25 15:12:35.504|11-25 15:12:36.525|11-25 15:12:36.572|11-25 15:12:49.667|0.127|
|INTC / case_05da24cbd1dc4c979a82366645c33f7c|11-23 21:30:45.896|11-23 21:30:51.997|11-23 21:30:53.005|11-23 21:30:53.052|11-23 21:31:03.942|0.068|
|BE / case_5becf64092ba4f1288a985b9313ad1aa|11-20 21:37:13.142|11-20 21:37:22.302|11-20 21:37:23.266|11-20 21:37:23.301|11-20 21:37:32.876|0.230|
|ONDS / case_c5c989c84389408090923655d8493524|11-20 13:30:34.825|11-20 13:30:52.113|11-20 13:30:53.110|11-20 13:30:53.199|11-20 13:31:24.911|0.922|
|MU / case_869ddf9f0e4844b19df2bd2dff7c4c92|11-19 21:01:28.294|11-19 21:01:34.429|11-19 21:01:35.037|11-19 21:01:35.081|11-19 21:02:12.643|0.171|
|BE / case_bf11124905d14d38b55ce77577af9ab5|11-18 23:13:44.676|11-18 23:13:50.980|11-18 23:13:52.676|11-18 23:13:52.804|11-18 23:15:06.639|0.710|
|COHR / case_db5ff22f13a4481b94d6237ec28efcf0|11-18 19:16:01.658|NA|NA|NA|NA|0.334|
|ONDS / case_611e29bc2da7465b91bc64f6411f534a|11-18 16:30:15.237|11-18 16:30:34.037|11-18 16:30:35.285|11-18 16:30:35.332|11-18 16:32:16.438|14.019|
|RKLB / case_1bdf5e634b26467fb8895d76ef3a7ec6|11-18 11:44:09.559|NA|NA|NA|NA|4.941|

## 7. 全部24个应调度入口的自然性能

窗口起点为各入口查询时刻前两小时，快照UTC 2026-12-01T21:34:16.505401+00:00。有效刷新基于同一入口相邻CAPTURED列表回执，不是配置值或文章时效。三元/四元组为N/均值/P95/最大，单位秒。尾部DISPATCHED表示快照中仍在途，不按失败算。

|入口|有效刷新 N/均值/P95/最大|调度迟到 N/均值/P95/最大|周期状态数|近30分单轮均值/P95|
|---|---|---|---|---|
|ALM:corporate_ir_press_releases:IR:alm.press|359/20.000/20.820/29.287|360/0.094/0.241/4.149|{'CAPTURED': 360}|0.817/1.635|
|BE:corporate_ir_press_releases:IR:be.press|239/29.999/30.457/49.158|240/0.172/0.382/15.654|{'CAPTURED': 240}|0.879/2.148|
|CEG:corporate_ir_press_releases:IR:ceg.press|359/20.001/20.312/30.057|360/0.085/0.234/2.320|{'CAPTURED': 360}|0.692/2.483|
|CGEM:corporate_ir_press_releases:IR:cgem.press|359/20.000/20.263/30.614|360/0.104/0.230/10.011|{'CAPTURED': 360}|1.030/1.619|
|COHR:corporate_ir_press_releases:IR:cohr.corporate|359/20.000/20.430/28.357|360/0.093/0.200/5.469|{'CAPTURED': 360}|0.476/2.132|
|COHR:corporate_ir_press_releases:IR:cohr.financial|358/20.056/20.468/40.300|360/0.119/0.227/17.317|{'CAPTURED': 359, 'FAILED:ReadTimeout': 1}|0.588/2.229|
|COIN:corporate_ir_press_releases:IR:coin.blog|358/20.056/20.393/39.951|360/0.099/0.235/8.260|{'CAPTURED': 359, 'FAILED:TimeoutError': 1}|0.747/1.317|
|COIN:corporate_ir_press_releases:IR:coin.deribit|359/20.000/20.411/29.642|360/0.085/0.258/1.898|{'CAPTURED': 360}|0.428/2.466|
|COIN:corporate_ir_press_releases:IR:coin.ir|359/20.000/20.357/31.419|360/0.141/0.388/6.443|{'CAPTURED': 360}|0.701/1.880|
|INTC:corporate_ir_press_releases:IR:intc.press|359/20.000/20.322/37.395|360/0.091/0.294/1.437|{'CAPTURED': 360}|0.789/4.257|
|IONQ:corporate_ir_press_releases:IR:ionq.press|358/20.056/20.249/40.045|360/0.111/0.288/9.237|{'CAPTURED': 359, 'FAILED:ReadError': 1}|0.351/1.292|
|MU:corporate_ir_press_releases:IR:mu.ir|239/30.000/30.392/49.759|240/0.089/0.194/2.294|{'CAPTURED': 240}|0.870/1.779|
|MU:corporate_ir_press_releases:IR:mu.newsroom|358/20.056/20.303/39.759|359/0.128/0.250/15.757|{'CAPTURED': 359}|0.335/1.554|
|NBIS:corporate_ir_press_releases:IR:nbis.press|359/19.995/21.459/36.988|360/0.074/0.226/0.637|{'CAPTURED': 360}|0.677/2.526|
|ONDS:corporate_ir_press_releases:IR:onds.press|358/20.055/20.475/44.336|359/0.120/0.250/14.859|{'CAPTURED': 359}|0.707/2.114|
|PRAX:corporate_ir_press_releases:IR:prax.press|359/20.000/20.290/37.403|360/0.118/0.211/16.681|{'CAPTURED': 360}|1.245/2.352|
|RGNX:corporate_ir_press_releases:IR:rgnx.press|359/20.001/20.286/33.575|360/0.119/0.285/13.046|{'CAPTURED': 360}|1.096/1.691|
|RKLB:corporate_ir_press_releases:IR:rklb.ir|358/20.056/20.547/45.594|359/0.118/0.267/12.139|{'CAPTURED': 359}|0.663/1.206|
|RKLB:corporate_ir_press_releases:IR:rklb.updates|359/19.999/20.260/32.908|360/0.104/0.202/11.230|{'CAPTURED': 360}|0.566/1.845|
|SECZ:corporate_ir_press_releases:IR:secz.press|359/20.000/20.550/29.893|360/0.097/0.226/7.599|{'CAPTURED': 360}|0.726/1.630|
|SNOW:corporate_ir_press_releases:IR:snow.press|359/20.000/20.502/29.054|360/0.142/0.409/3.965|{'CAPTURED': 360}|0.744/2.610|
|UAMY:corporate_ir_press_releases:IR:uamy.press|359/19.997/21.267/34.846|360/0.121/0.261/14.032|{'CAPTURED': 360}|3.529/4.594|
|USAR:corporate_ir_press_releases:IR:usar.press|355/20.225/20.325/74.581|359/0.125/0.197/18.581|{'CAPTURED': 356, 'FAILED:TimeoutError': 3}|1.112/2.411|
|XENE:corporate_ir_press_releases:IR:xene.press|359/20.001/20.396/30.053|360/0.122/0.411/3.130|{'CAPTURED': 360}|1.256/3.484|

## 8. 交付、证据边界和下一步

本轮生产只读排查及少量只读入口请求，没有调参、发布、重跑Case、触发交易或新模型请求。诊断脚本/输出保存在`artifacts/audits/ir-latency-20261202/`。

- `snapshot-14d.json`、`article-timelines.json`：全部26条工作事实。
- `raw-all-and-case-schema.json`、`cases.json`：源消息与Case/W1/W2，完整原始内容仅留本地审计，不写入本文。
- `w3.json`、`worker-timings.json`：全部关联W3阶段及49个Job。
- `cycles.json`、`capacity.json`：入口实效与容量估算。
- `cache-probes.json`：三入口有界对照；NBIS POST候选未通过契约，不进入方案生产路径。
- 实际运行代码快照及原有boundary-timing证据：用于对照机制，不能凭同一时段的别的trace强行给Case定因。

下一阶段先落实已证实问题（IR专用计时缺口、实际周期配置覆盖/硬下限、入口新鲜度、IR显式优先级和配套扩槽），并优先复现NBIS204秒/82秒空档。该历史样本的细分阻塞函数尚待定位，RKLB早期长等待也缺当时队列完整证据；两者不能写成“根因已全锁定”。秒级目标按原完整范围验收，不把扩槽本身或配置数字作为达标。
