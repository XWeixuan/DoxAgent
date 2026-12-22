# 消息源复发修复与生产验收（2026-12-22）

范围：公司IR/新闻稿、Yahoo Finance、Investing、Google News，兼查共享浏览器故障中的InvestorsHub。Bloomberg未调查或调整。使用当前main和生产角色代码；保留12月8日及12月22日Capture交接优化，没有回退Collector、单Writer、紧凑分发或BODY执行架构。

生产末态：IR **47/47必需逻辑入口**、Yahoo **99/99频道**、InvestorsHub **26/26**成功；Investing仍受429与新的cold-1人工Challenge阻塞，Google仍间歇性429。Yahoo已经恢复持续采集，但观察期曾再发生一次短时故障并自愈，不能宣称底层Chrome异常已彻底消除。

## 根因与修复

|消息源|实际故障及历史对照|最终修改|
|---|---|---|
|IR：ASTS、FLY的`asts.custom`|12月21日13:58 UTC后，该官方feed出现指向`investors.ast-science.com`的新闻，但自定义入口只允许IssuerDirect和Business Wire。新域名本来就在同公司的主IR入口使用；这是单入口白名单遗漏，不是403或轮询过快。|在原有控制面只给`asts.custom`添加这个精确官方域名，source v37→38；其他入口、绑定、路由及间隔不变。未来新装catalog同步修正；严格拒绝相似外域。ASTS/FLY均已多轮成功，代表正文FULL、9,100字符。|
|IR：AUR Newsroom|公开搜索索引混入3条XSS测试标记记录，缺少原CMS revision，目标文章404。其余25条真实记录保留revision及发布元数据。原解析器因其中一条KeyError导致整页失败；这不是接口整体删除revision。|保留原有有效CMS记录要求，对缺revision的异常行逐条剔除，继续解析真实新闻；全页均无有效新闻仍报错。没有逐稿增加HTTP校验，没有虚构版本或用当前时间代替发布时间。最终25条有效新闻，代表正文FULL、5,320字符。中间错误及影响见下节。|
|Investing：大面积准入失败|最初26个ticker中25个`site_queue_timeout`，另1个Timeout。NL、cold-2原生浏览器/CDP仍活着，但唯一`about:blank`页连常量表达式都超时。昨天恢复只找HTTP页，空白页被直接当作“尚未证明故障”；且仅等待空闲不阻止新请求，持续负载会饿死释放任务。|失败后在已有后台恢复中检查初始空白页，保留Chrome内部UI不参与探测；以既有Profile独占control先挡住新浏览器使用者，再排空旧请求。仅经独立不响应证据才按原实例ID优雅释放；保留Profile、人工Challenge和真实恢复原页。正常轮询没有新增探测。|
|Yahoo：33个浏览器补充频道|RSS/GraphQL主列表大多仍正常；失效的是33个`SUPPLEMENT_HEAD`，不能用其他两条健康频道掩盖覆盖缺口。Yahoo原生实例也只剩不响应的空白页。实际模式是`BROWSER_FETCH`；20秒访问预算又可早于20秒CDP附着错误结束，导致内层只收到取消，原恢复分支走不到。|两种Chrome模式`BROWSER`/`BROWSER_FETCH`均覆盖内层执行超时，并在真正拥有最外层预算的公共`execute()`处处理取消。回归覆盖真实Yahoo scope与完整嵌套调用，避免内部方法直调通过而公共入口仍漏。预算耗尽仍按预算延期返回，不伪装网站失败；只在后台以独立原生证据判断是否释放。HTTP_PUBLIC、Reuters及Bloomberg没有加入这条恢复入口。未改Yahoo查询、RSS、浏览器覆盖范围或轮询周期。|
|cold-1维护页再次丢失|今天05:34:49 UTC已保留Challenge，05:34:56一个更早选定的429轮换仍关闭它，05:34:56.862出现TARGET_LOST。旧代码只在选候选时检查，关闭前未复查；人工交接5秒又小于已有20秒附着等待。|自动与人工轮换均复用既有Profile control，关闭前复查Challenge及真实恢复原页，防止过期选择销毁新场景；人工排空采用control已有20秒界限。没有新锁/状态机。正式重开维护页5.7秒返回VIEWER_READY，精确目标存在、RFB握手和Viewer路由均通过；随后正式VERIFY返回CLEARED/CRAWLER READY，无需用户实际解Challenge。|
|InvestorsHub|两实例出现相同的不响应原生页面及20秒CDP附着失败，占用原有共享浏览器槽；同类技术故障不是增加槽位可以根治。|仅将已证实的typed attach失败接入同一恢复路径，没有增加Chrome、重试或Source容量。|
|Google News|昨天并未完全恢复；固定SG/直连分摊后仍有真实429。近一天每小时仍有失败，排查瞬间33/33正常不代表窗口无故障。没有本轮新增的持续连接失活证据。|保留昨天的固定分摊及原Retry-After；本轮没有为短暂绿灯追加出口、重建客户端或改慢正常20秒轮询。仍需区分真实限流与已修复的发送前连接池故障。|

原生Chrome为什么进入不响应状态的底层触发尚未唯一确定；本轮证明并修复的是使故障无法恢复的遗漏与饥饿机制，不能将其表述为已消除Chrome自身所有异常。

## Aurora中间错误、影响和更正

我最初把缺revision误判为可选字段变化，发布的短暂容错版本在10:26:43 UTC放行了3条无效候选。这是本轮执行错误，最终验收不采用该版本。正文实测404后重新检查原始元数据，确定是混入的测试记录，并发布逐行拒绝的最终修复。

3条记录确实进入正式Stream，并形成3个COMPLETED Case；查不到关联的交易执行记录。没有删除或改写消息/Case历史，也没有发送交易命令。已通过现有`RuntimeJournal.invalid_admissions`标记这三个精确标准消息ID，阻止后续维护或重放采用它们；没有新增表或产品状态机制。

|标准消息ID|已完成Case|
|---|---|
|`std_live_245a53fd8ed543f3386d1e5a7d29e493`|`case_8c94cc51bf7f434996ee0b14830f2663`|
|`std_live_d2ca8707c27835575f2a1a5638b445d3`|`case_601de6bbf0c740e2b9fa532ef2660c00`|
|`std_live_83d8d6a1780d91e7c79d0788233a003c`|`case_aeb98ee01a1c4da0860d869cdc768de7`|

上游索引仍包含这些异常记录，不能据此断言是谁写入或公司网站已被攻破。修复维持原有发布元数据契约，并避免一条坏记录拖垮全页；没有把缺失元数据一概填默认值，也没有新增逐篇网络验证。

## 投入与业务取舍

- 不新增常驻服务、Chrome实例上限、执行槽、HTTP客户端Owner、重试或轮询步骤；不降低正常周期。后台故障核实和人工操作不进入健康消息热路径。
- 原生释放必须有独立失败证据，并按确切实例隔离；实际人工/恢复原页保留。只有BACKOFF记录、没有原页，不继续钉住损坏实例。
- 维护页“能打开”、Challenge“已清除”、列表“READY”和付费正文“可读”分开验收。cold-1本轮验证不等于其付费BODY全部通过。
- 保留真实429冷却。四个Investing出口有限实测均可达且IP独立；DE一次ipify连接失败，随后同出口Cloudflare探测200，不能据此报节点整体不可用。相邻IP/账户/请求节奏的实际限流维度仍未证明。
- Investing恢复后确有真实200和自然成功记录，也发生了再次429及全池冷却。本轮没有足够证据宣称冷备用已满足持续30秒覆盖；不清除限制、不瞬间压入全部积压请求、不靠更多身份或服务掩盖容量边界。
- 前几次Site试发未恢复Yahoo；最终验收只采用公共入口修复后的版本，不把这些中间版本计为恢复。逐角色用正式Release Owner应用局部差异，保留当前生产catalog和其他对话的Capture/代理优化。未改Owner、容器资源限额、交易角色或数据库schema；重要变更均记changelog。

## 最终生产验证

观测段为 **北京时间19:29:01—19:43:10，共14分9秒**。不重置历史健康、不强制轮询或回放。物理聚合按当前小时计数差值；包含该源正常的列表/尾页工作，不等同于ticker数量或实际HTTP请求数。

|消息源|物理轮次|有效刷新|失败／延期|末态必需逻辑入口|
|---|---:|---:|---:|---|
|公司IR/新闻稿|11,132|11,128|4／0|47/47成功，覆盖37个活动ticker绑定|
|Yahoo Finance|2,797|2,741|51／5|99/99成功，33个ticker各3频道|
|InvestorsHub|731|730|1／0|26/26成功|
|Google News|1,329|1,296|33／0|32/33成功，1个真实429|
|Investing|405|80|325／0|0/26；26个均停在automatic_verification_stalled|

IR期间偶发SSL/503等4次失败，随后恢复；本轮修复的ASTS/FLY/AUR没有持续合同错误。它们不构成把所有IR入口改慢或再次改代理的证据。物理轮次均值IR658ms、Yahoo961ms、Google316ms；这不是首发端到端耗时，不能用于宣称秒级首发已通过。

Yahoo在19:29恢复后曾短时再次失败，不能隐藏：完整Site事件观测段19:29:01—19:43:08中889条结果，848条ok、33条site_queue_timeout、5条identity_control_busy、3条access_combinations_unavailable。其后 **19:33:00—19:43:10的10分10秒，646/646条ok**，准入均值15.4ms、P95 30ms、执行均值849ms；末态原损坏实例已释放，backup持续采集，main自然退出。证明恢复路径现可实际完成并恢复全部覆盖；尚未证明Chrome底层失活不再复发。未修改页面冻结/复用策略。

InvestorsHub完整Site窗口704/704条ok，准入均值4.66ms、P95 6ms。其物理轮次1次失败与Site的成功事件不是同一计数边界，不强行对齐。

Investing同一Site窗口75条ok不代表列表恢复：包含BODY流量，而列表末态仍全部失败。原UAMY任务10:52 UTC已正式CLEARED；新的IONQ请求11:24 UTC实际403，随后自动验证停滞并形成新的人工工单。读取现有文档确认标题“Just a moment...”及Cloudflare安全验证，而非依赖HTTP状态猜测Challenge。

### 当前需要人工处理

请在DoxAgent站点访问维护中打开 **investing-cold-1** 的现有工单，完成[IONQ新闻页验证](https://www.investing.com/equities/dmy-technology-group-iii-news)，再执行产品内验证。工单`challenge_3c91a193c5804c5899c0f45e9e3e9b38`；维护操作`maintenance_op_de1902519d0348d29f48fb562ce5c7d8`已在19:35:44返回VIEWER_READY，原页保留，目标存在，RFB握手及Viewer转发均通过，维护会话保持OPEN，供用户接手。**无需重建Profile，也无需重复处理已清除的旧UAMY/Natera任务。**

此次人工页可以处理当前Challenge；它不能保证消除其他身份的429。最终Investing仅cold-1（该人工页）与backup运行，另两身份关闭，仍遵守同时最多2实例。

### 发布与核验

- 相关回归最终 **84项通过，92.04秒**，包含真实Yahoo scope、公共入口完整嵌套取消、两种Chrome模式、人工页保留、晚到Challenge竞态、真实5.1秒排空及IR元数据边界。重叠的中间测试集合不相加。
- 最终Collector代码提交`040dcce503ad`，镜像`db5bebe18d4194950283a72823ca2b37bcdbe7b6cab5165c6719e38b01dbd415`；Site代码提交`b8c6d4fa26a9`，镜像`d7b44df48fbc53d46d312d27eeffc8a540f2bff5a8e7b81b4bdbb6c12e4ef773`。两角色running、RestartCount=0；选定文件哈希与正式manifest一致。
- BODY仍是既有`7a91e2417754…`镜像，未发布。Capture相关5个生产文件与原正式manifest逐项相同；Release Owner哈希未变。未发布Bus/API/Supervisor、交易或调度角色；Scheduler仅用于三个无效消息的精确既有journal排除，未改部署。
- 容器资源配置保持原Collector4GiB、Site10GiB及原CPU权重。单次运行读数为Collector约914MiB/81%CPU、Site约4.49GiB/105%CPU；没有匹配负载的前后基准，不能据此宣称实际用量降低或完全相同。本轮没有新增常驻服务、Chrome上限、共享槽或镜像扁平化成本。
- 另核实过“主动冻结业务页是否使常量表达式探测误报”的假设：本地无外网受控Chrome实验中，冻结后常量表达式与FrameTree均能响应，未复现该机制。因此撤回未发布的候选变更，不以假设为依据改动现有冻结优化；没有把该本地实验外推为生产所有Chrome状态的证明。
- 未取得足够自然新IR稿件，因而没有宣称首发→发现→Bus→正文的端到端P95、全部付费BODY或长期稳定性已通过。

精简证据：[生产验收、完整逻辑头及逐文件发布校验](research/message-source-repair-20261222-acceptance.json)。生产私有回执保留于`/var/lib/doxagent/releases/dynamic-ownership-040dcce503ad/`（Collector专用manifest别名）与`dynamic-ownership-b8c6d4fa26a9/`；IR控制面修改前配置另留于`dynamic-ownership-880a2ddfabd3/`。不提交原始恶意HTML、凭据或完整IP。

## 当前仍需处理的边界

Google及Investing的真实站方429不能靠本轮浏览器恢复来消除。正常轮询目标与网站可持续容量能否同时满足，尚缺足够实测/站方额度口径；本轮不把短暂成功等同于稳定恢复，也不擅自降低正常频率或增加资源。

cold-1旧丢页问题已修复；新的IONQ Challenge现已准备好供人工操作。Yahoo恢复闭环已通过短窗口，底层Chrome失活触发仍未唯一确定；若复发应保留故障当刻原生与worker证据定位触发，不继续堆叠重建或把本轮短窗口外推为长期保证。

历史对照：[昨日修复与未完成边界](global-news-source-failure-repair-20261221.md)、[12月18日全局排查](global-message-source-repair-20261218.md)、[Yahoo历史时效口径](yahoo-finance-latency-diagnosis-20261103.md)。昨日Google已有34/988轮失败；本轮不是把它曾完全恢复当成事实再解释复发。Investing昨日10分钟干净窗口已成立，但未覆盖今天的空白页盲区、持续准入饥饿与晚到Challenge退休竞态，短窗口通过不足以覆盖这些机制。
