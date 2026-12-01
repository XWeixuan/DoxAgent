# 消息源精益修复执行报告

本轮承接[执行方案](message-source-lean-repair-plan-20261201.md)及[排查摘要](message-source-investigation-findings-20261201.md)。执行始于北京时间12月1日22:41，跨至次日；以下数据库窗口统一给出UTC，避免把跨日样本混在一起。结果按真实自然回执判断，不能由HTTP 200、测试通过或短时绿灯替代。

## 根因与实施结果

|工作包|已证实根因|本轮实施与业务取舍|实际验证与边界|
|---|---|---|---|
|Google|失活HTTP池在“成功前只允许重建一次”后不能再次恢复；另有独立的真实429|连续两次确认发送前超时，60秒冷却后可再次退役；等旧代在途归还才创建新代，不因403/429重建、不扩容量|恢复后取得17/17自然回执；后续仍有真实429，不能宣称永久稳定。共享普通HTTP维持24，BODY维持2|
|Benzinga|逐ticker重复查询；tickers查询不能完整替代topics；实际分页25条|现有Collector内稳定分组≤5 ticker；topics/tickers并行，各自游标与冻结截止；按文章股票关联分发，成功分支落检查点、失败分支不推进|19/19自然回执；MU单ticker与五ticker批次topics对照均保留6个MU ID；批次两页，保留旧15秒周期、源2并发/250ms间隔|
|Barron’s|原HTTP撤除后浏览器路径成为瓶颈；单出口正式频率下403；频道失败互相拖累|恢复HTTP主路径，固定分配出口；各频道独立验证捕获，只有失败频道一次原浏览器回退；源4槽、每出口HTTP2槽、20秒周期、各频道40条|先两出口十分钟，其中一路持续403，低频对照仍有效；按方案加第三个独立IP。三出口15:33–15:43共450轮、1350频道HTTP全部200且业务校验成功，无浏览器回退；含Press Releases|
|Investing|单身份及429后等待占用业务槽，正常任务受阻|复用public-markets-nl/investing-backup两个独立Profile和不同德国IP，各2槽，合计4；真实429及时归还槽交给既有冷却；仅显式Investing scope启用池路由|两成员均有自然SUCCESS，15/15恢复；抽样排队1–5ms。保留全源500ms最小发送间隔，不除以成员数；公共Chrome预算8→10，BODY2不变，未加实例|
|IBKR|默认线程池与共享状态锁引起本地等待；推送/轮询重叠导致同版本重复正文工作|新闻专用有界24线程池并传播请求上下文；新闻连接真实发送最小100ms，等待不持SDK连接锁；按provider/article/时间戳+标题版本合并，正文单飞；仅持久捕获后ACK|发布后19/19自然回执；后续仍偶发真实20秒NewsRequestTimeout，不能将其全部归因本地准入。正文并发4、原连接和交易路径保持；同ID新时间/标题可重新处理|
|S&P|原HTTP403；既有Chrome列表和两篇实际正文也403|保留栏目范围和现有身份，不把只有News的官方RSS当作包含Infographics的替代，不新建浏览器池|列表及两正文Chrome实际403，尚未恢复。修正通用403错误分类，避免将站点拒绝误称代理整体不可达|
|正文计时|可信网络发起时间在适配器→FetchAttempt传递时丢失；旧统计混用缓存/缺失起点|API只用首次请求与首次结果可信起止；Site Access HTTP/浏览器及Technology curl补传wire-send见证；共享缓存与无起点维持NA|历史不回填、不造0；原生API/SDK已经随列表带来的正文不伪造后续BODY网络耗时。生产版本核对后保留材料/证券源已有辅助分支|
|Tom’s RSS|近4MB XML重复全文造成不必要Unicode/DOM分配|仅本源增量解析解压字节，跳过重复全文对象，只保留列表字段；维持50条/8MiB解压上限|同一3,996,099字节RSS的50条ID/URL/时间一致；峰值35,936,969→992,810字节；119.74→124.48ms，内存明显下降，未声称变快或减少网络字节|

Benzinga未来历史窗口已沿原Historical loader及Bus闭区间适配器保持双查询、25条分页、独立原始页结束判定和跨页新版本合并。部署前确认无活跃initialization attempt，未重跑既有冻结任务、未花费整套历史重扫来制造验收。

## 重要业务决策与取舍

1. **修复机制，不消除错误表象。** 没有降低刷新频率、缩小频道、降低FULL标准、把失败改成功或加入额外防漏扫描。共享请求与ticker扇出分开计数。
2. **撤回此前两项证据不足的判断。** tickers不能替代topics；Barron’s应保留HTTP主路径。本轮以侧对话对照和正式频率回执修正，不沿用旧推断。
3. **Barron’s第三出口有条件启用。** 两出口正式窗口出现持续拒绝，同时低频请求仍有效，才加第三个独立IP；三出口有效后不新增Chrome、不把公共预算升到12。固定任务分配，不在每个出口重复抓全量。
4. **Investing复用已验证身份。** 两个现有Profile分别使用205.198.126.114/.113，各自证明列表及正文可用；名称含nl不代表真实出口在荷兰。复用既有Reuters并行调度能力，但保留Investing全源500ms节奏。
5. **不绕过权限/站点拒绝。** S&P、The Defiant及合法预览分别记录。没有给所有源追加Chrome、伪造正文、把RSS缩小覆盖当恢复。
6. **IBKR按真实版本去重。** 时间戳或标题改变可触发更新；extraData缺失不制造新版本。10次/秒是本轮新闻连接的发送约束，不是声称取得账号专属限额证明。官方通用上限随market-data lines而定，不能套用历史行情60次/600秒作为新闻配额。[IBKR通用发送限制](https://www.interactivebrokers.com/docs/tws-api/doc/pacing-limitations)、[实时新闻订阅](https://www.interactivebrokers.com/docs/tws-api/doc/news/live-headlines)。
7. **保留现场和活跃业务。** 原人工Challenge页面、Chrome Profile、Supervisor和研究/交易任务保留；只按受影响角色用实际生产镜像做窄覆盖。未切全局代理、未复制登录Profile、未新增服务/队列/定时巡检。

Benzinga接口参数参考[官方News API](https://docs.benzinga.com/api-reference/news-api/get-news-items)，实际25条上限及topics差异以本轮账号对照为准。

## 正文及低优项：已查明但不冒充全部修复

|对象|实际证据|结论/处置|
|---|---|---|
|Endpoints|实际200约71KB；epn_article_preview约1171字符；schema isAccessibleForFree=false|合法订阅预览，PARTIAL/subscription_required准确，未冒充FULL|
|The Fly|公开JSON accessType=anonymous，但description仅32字符，尾部省略号|不能把anonymous当全文授权；既有正文读取正确保留PARTIAL，不删样本|
|The Defiant|有效官方文章；服务器直连/SG/德国三路GET均403Challenge，既有POST回退404且标题不符|公共访问被挑战，不能据旧错误一律称付费；未增加新浏览器框架。参考[官方原文](https://thedefiant.io/news/tradfi-and-fintech/rain-acquires-dipocket-euro-pound-cards-europe)|
|Bloomberg|既有自动恢复记录RESOLVED，automation_active=true，原页面PRESENT；15:51、15:52、15:56有真实BODY SUCCESS；列表Latest仍间歇403|自动恢复已有实际效果，未重复开发/释放不存在的人工占用；列表仍未稳定，未称全部恢复|
|Decrypt|原POST三栏目实际200，约4.78/1.05/0.78秒，Age=0|保留POST新鲜度；样本未证实应提高所有超时或改缓存GET，未做无依据迁移|
|InvestorsHub|慢样本发现10:01:09.833→首次结果10:05:23.326→发布10:05:24.206；有准入退让、传输超时及403|254秒主要在正文完成前，结果到发布约0.88秒；不是发布总线本身延迟|
|PR Newswire|慢样本发现10:02:08.323→首次结果10:05:42.882→发布10:05:43.298|约215秒主要在结果前，结果到发布0.42秒；该样本不足以支持重写采集方式|
|TMX/Newsfile|慢样本发现11:00:44.415→首次结果11:27:48.095→发布11:27:49.469；失败记录反复site_budget_deferred；原Chrome正文canary仍202/render_required，排队8ms、网络5.07秒|存在长尾与站点渲染/WAF双重问题；补齐计时后继续保留失败，没有借扩大浏览器预算掩盖|
|DIGITIMES|慢样本85.62秒后发布，未取得正文，subscription_required|允许预览发布与正文FULL分开，日内FULL 0/17仍明确暴露；未降低标准|
|Yahoo回归|timestamp_only模式分别导航MU和INTC，复用同一lease/anchor|两次不同ticker导航是预期，修正旧“仅一次导航”测试；真实Chromium回归通过，未改生产功能|

长尾样本来自同日混合版本，不能据此宣称本轮发布导致或已解决所有延迟。排队、网络、正文权限及最终发布分开列示。

## 原配置、代理和桌面

- SMMT保持ticker级paused；绑定保留不等于继续轮询：26个旧unit均required=-1，UTC15:00后无新周期。旧状态残留不纳入应调度失败数。
- SECZ现有28个绑定未修改；USAR现有28个；UAMY保留28个中的27个启用绑定，含现有Chrome源，不恢复早期排除所有Chrome的旧口径。
- 商务部沿用户授权的固定直连、SBC沿RSS、InvestorsHub定位、SEC凭据和已修混合页早停均只复核自然回执，不重复迁移、不新增防漏层。
- 本地与远端代理配置按节点连接字段指纹对照，129/130匹配；一条远端自定义anytls别名doxagent-http-ssrdog-sg1不能与本地订阅精确匹配。未输出/提交密码或把近似匹配写成完全一致。当前主SSH代理路径可用，不能再把Flower额度耗尽作为当前全部故障根因。
- 专用RDP的17897路径仍在SSH banner阶段失败；主7897路径SSH正常。桌面脚本改为主路径优先、原专用路径回退。临时14390隧道收到19字节RDP协商，约360ms，验证后停止自身进程。**没有完成交互登录和体感验收**，不能声称桌面卡顿彻底解决。
- 主机基线load约19.7、可用约7GB；后续00:27样本load 7.63/7.01/8.73，可用11.7GB，CPU空闲39–47%，连续样本swap in/out为0。仍有历史swap占用约1.9GB；未杀其他任务清交换。该早期样本不能代表最终窗口：00:38负载升至53.01/36.62/20.98，可用3.5GB、swap满，CPU空闲降至0–1%。Docker同时观察Codex worker约8.26GB、Scheduler4.44GB、Chrome Supervisor6.84GB/约273% CPU，Site Access3.89GB/约121% CPU。存在多类活跃业务竞争，不归因成单一代理故障，也未停止研究/交易或继续加Chrome。最终时效应在这一实际争用背景下解释；资源和桌面体感不能标记完全解决。
- 临时代理helper已停止；其私有目录文件清理再次被自动审批策略阻止，返回blocked by policy。未绕过策略删除，残留尚在，仅保留任务相关说明。

## 发布遗漏与纠正

收尾发现Bus持续重启：91e061f97历史适配器包含固定SG路由，但Bus基底路由表尚无sg-standard-1，导致AdapterRegistry启动KeyError。Collector独立采集仍正常，不能据此声称消费链完整。这是本轮窄覆盖遗漏的角色依赖，已补齐Bus路由文件（仅一个新增映射），并把它加入后续history包的角色文件清单；未改全局选择器。重启故障阶段不算最终验收，恢复后重新累计至少十分钟。期间已捕获数据沿既有持久队列恢复消费，不能将恢复积压计入新鲜实时性能改善。

## 发布与回归

|提交|内容|发布角色|
|---|---|---|
|729b6e59b|Google可重复冷却恢复|Collector|
|aa27bf6d2|Benzinga批量双查询|Collector|
|ea77a8d03|Barron’s固定分流/频道回退|Collector|
|7cc55b671|Investing池及429及时释放|Site Access，公共槽10|
|7aba3b83e|IBKR有界执行/版本去重|Collector|
|83f7eb291|RSS选择性解析、可信计时、403归因|Collector/API/Site Access|
|91e061f97|未来历史双查询和共享BODY传输恢复|Initialization/CDECR Executor/Bus/BODY|
|81fd76cc6|SDK正文见证、桌面路径、Yahoo测试|Collector；本地桌面脚本|
|57260f863|正文物理时间戳贯通，保留生产材料/证券分支|BODY|
|ea70f7f3a|补齐Bus角色路由依赖及history发布清单|Bus|

Bus修正后镜像`sha256:5e6ec3fcab811b4e4a7ec43370b93f8b67aba6d16ba59429431ef9f525f17442`；启动后restart_count=0，实际CaptureBridge持续接收且待交接PENDING=0。正文补丁发布后，UTC16:27后的首次结果抽样16条中12条已有真实起点；截至16:35的跨日新cohort已产生58条可信首次BODY样本，证明不是只修查询表达式。

最终Collector镜像`sha256:1a009d721ea709cfd41eb5c4c060076fe3e8c7affceb83541aa128669e4b9fe9`；BODY`sha256:ccc255482d0754187d475771d8ce864f3b0857ae96420444b528bcd7841e9f1e`；API`sha256:238a648e80950ad798c470ae3a3afd769b6161b7d33e023a9eb554c01563cdb3`；Site Access`sha256:d314b55bc7dc0521ebe5579787a11396471f16f71b08aa0400fdd4cfe73e12e0`。

相关测试按工作包执行：Google恢复3；Benzinga批量/历史5及Collector回归；Barron’s/分页19；Reuters池回归34及Investing专项；IBKR有界执行/合并/回调及协议回归；RSS上限/取消/指标/定位/403分类15；正文pipeline/technology共92项最终通过（修正旧generic路由测试预期后48项重跑，新增时间戳4项通过）；Yahoo真实Chromium1项通过。测试组有重叠，不将数字相加冒充独立覆盖。首次BODY测试明确验证缺物理起点/共享缓存返回NA。

重要代码变更已逐项追加根目录changelog。配置用原控制面revision保存前值；发布通过canonical owner，以实际运行镜像为基底、明确commit，不使用远端旧HEAD，不覆盖其他会话整包变更。

## 最终窗口的性能回退和错误细分

UTC16:35–16:45快照恢复不等于窗口零错误：Barron’s有5次、Investing有11次site_access_unavailable，实际异常为连接内部Site Access RPC的ConnectTimeout，不能叫Barron’s站点拒绝。Barron’s失败周期中的旧barrons_observation会残留上轮数据，本报告不把该旧200元数据计入本轮成功；物理频道汇总仅采用当前CAPTURED且验证有效的周期。没有为消除这些错误加入新的缓存策略、绕过访问控制或无界重试。

在高负载背景下，Barron’s实际刷新均值/P95为31.45/65.25秒，相比早期三出口正常窗口约20秒有回退；目标仍20秒，没有人为减频。Investing33.21/57.15秒，IBKR21.13/32.63秒，Google22.18/39.92秒，Tom’s28.77/43.16秒，也不能宣称普遍达到目标。IBKR14次NewsRequestTimeout；其SDK准入均值3.78ms/P95 0、最大313ms，物理发送等待均值1.73ms，回调均值4.31秒/P95 12.36秒，说明主要剩余不是默认线程池长等待。Google8次真实429，最终快照恢复。没有观察到IBKR窗口错误元数据中的限速码，但不能据此保证账号全部配额。

最终十分钟Google有6条实时首发，均值963.35秒/P95 2196.37秒：包含恢复后才发布的早先发现文章，这是真实长尾，未删样本。Barron’s/Benzinga/Investing/IBKR窗口无新的实时首发样本，均值/P95标NA，不能拿列表健康反推首发时效已改善。其自然列表周期仍独立有证据。

## 统计口径

下表按source/article_key去重。实时首发端到端为**实际全局发现→第一次实时发布**，剔除content_update、capability_resume等；不是源站发表→发布。源站精确发表时间有另列原始JSON指标。刷新为同一应调度unit相邻有效列表回执间隔，统计后按源合并，含失败造成的实际间隔；不是配置周期，也不是HTTP请求延迟。批量逻辑回执与physical_operations分别保存。

首次BODY为有可信网络起点的首次请求→首次结果；历史缺失起点、共享缓存/原生正文不伪造秒数。FULL以eligible发现cohort为分母，计FULL/SHORT_FULL，待处理继续留在分母；正文状态为查询快照时当前值，不能伪称日末冻结状态。N=0为NA。日历日与最终短窗分开，短窗无新文章不能说明低延迟或100%成功。

UTC16:00–16:35跨日样本尤其包含本轮Bus启动遗漏造成的实际中断和恢复：Barron’s有1条首发2115.13秒、Investing有2条均值1242.69秒/P95 1300.56秒。它们是实际回退，不能从统计中删除，也不能说成纯站点正文变慢。修复后仍可能有已发现文章等待BODY，后续窗口如出现旧发现记录的首次发布，需要按发现时间逐条解释。

日内混合了多版及不同新闻量，旧报告首次BODY口径不可信，本轮不做虚假前后百分比。可比较相同有效回执的刷新，并列旧窗口与最终窗口；该比较不是严格同负载因果实验。

## 12月1日完整日历cohort：逐源指标

UTC 2026-11-30T16:00:00+00:00 → 2026-12-01T16:00:00+00:00；状态查询时点 2026-12-01T16:15:54.982916+00:00。119个启用production定义中有的无应调度绑定，因此与114个应调度源分母不同。时间单位秒；三元组为N/均值/P95。首次BODY此日全部缺可信起点，保留NA，此后新请求已由补丁修复。

|源|实时首发N/均值/P95|首次BODY N/均值/P95|FULL/eligible（%）|待处理|
|---|---|---|---|---|
|access_newswire_massive|13 / 5.23 / 16.09|0 / NA / NA|176/184 (95.7%)|0|
|aes_abstract_search|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|airspaceforces_space|1 / 1.68 / 1.68|0 / NA / NA|1/1 (100.0%)|0|
|akeso_press_releases|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|ans_nuclear_newswire|4 / 4.18 / 7.53|0 / NA / NA|5/5 (100.0%)|0|
|army_news_releases|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|army_news_rss|0 / NA / NA|0 / NA / NA|3/3 (100.0%)|0|
|ash_cullinan|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|aviationweek_rocketlab|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|aviationweek_rss|0 / NA / NA|0 / NA / NA|0/4 (0.0%)|0|
|aws_platform_marketplace_rss|1 / 5.87 / 5.87|0 / NA / NA|1/1 (100.0%)|0|
|bankingdive_fintech|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|barrons_ticker_news|29 / 26.53 / 148.65|0 / NA / NA|26/31 (83.9%)|0|
|benzinga_news|4 / 1.58 / 2.59|0 / NA / NA|4/4 (100.0%)|0|
|bleepingcomputer_crypto|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|bloomberg_massive|2 / 9.06 / 12.13|0 / NA / NA|98/111 (88.3%)|0|
|breakingdefense_space|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|businesswire_massive|37 / 23.35 / 95.19|0 / NA / NA|675/754 (89.5%)|0|
|calcalist_search|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|canary_media|2 / 3.07 / 3.12|0 / NA / NA|2/2 (100.0%)|0|
|cftc_press_releases|1 / 2.83 / 2.83|0 / NA / NA|1/1 (100.0%)|0|
|cftc_trading_rules|1 / 5.75 / 5.75|0 / NA / NA|1/1 (100.0%)|0|
|coindesk_crypto|5 / 4.54 / 9.93|0 / NA / NA|13/14 (92.9%)|0|
|cointelegraph_crypto|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|corporate_ir_press_releases|7 / 2.63 / 7.15|0 / NA / NA|6/7 (85.7%)|0|
|crn_cloud_security_datacenter|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|ctee_semiconductor|2 / 4.99 / 6.40|0 / NA / NA|4/4 (100.0%)|0|
|darpa_news|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|data_center_frontier|1 / 3.45 / 3.45|0 / NA / NA|1/2 (50.0%)|0|
|dcd_energy_ticker|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|dcd_infrastructure_rss|18 / 3.25 / 5.37|0 / NA / NA|22/23 (95.7%)|0|
|decrypt_crypto|4 / 3.45 / 6.53|0 / NA / NA|11/16 (68.8%)|0|
|defensescoop_drones|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|defensescoop_space|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|digitimes_semiconductors|16 / 33.07 / 85.62|0 / NA / NA|0/17 (0.0%)|0|
|digitimes_tw_rss|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|dla_strategic_materials|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|dod_contracts|0 / NA / NA|0 / NA / NA|1/1 (100.0%)|0|
|dod_materials_releases_contracts|0 / NA / NA|0 / NA / NA|2/2 (100.0%)|0|
|dod_releases|0 / NA / NA|0 / NA / NA|1/1 (100.0%)|0|
|doe_critical_minerals|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|doe_energy_news|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|endpoints_biopharma|0 / NA / NA|0 / NA / NA|0/14 (0.0%)|0|
|enterprise_apps_official_rss|5 / 4.19 / 8.49|0 / NA / NA|5/5 (100.0%)|0|
|etnews_rss|3 / 2.63 / 2.96|0 / NA / NA|10/11 (90.9%)|0|
|exchange_infrastructure_press|1 / 5.06 / 5.06|0 / NA / NA|1/1 (100.0%)|0|
|exim_news|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|fda_release|0 / NA / NA|0 / NA / NA|1/1 (100.0%)|0|
|fiercebiotech_biotech|0 / NA / NA|0 / NA / NA|2/2 (100.0%)|0|
|finnhub_company_news|1 / 3.27 / 3.27|0 / NA / NA|6/6 (100.0%)|0|
|globenewswire_massive|83 / 12.22 / 60.88|0 / NA / NA|1046/1139 (91.8%)|0|
|google_news_search_rss|177 / 5.48 / 13.20|0 / NA / NA|161/229 (70.3%)|0|
|hkex_akeso|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|huggingnews_rss|47 / 6.52 / 19.44|0 / NA / NA|72/109 (66.1%)|0|
|ibkr_news|31 / 7.95 / 17.62|0 / NA / NA|32/32 (100.0%)|0|
|investing_ticker_news|46 / 20.39 / 96.21|0 / NA / NA|51/53 (96.2%)|0|
|investorshub_ticker_news|8 / 59.50 / 254.37|0 / NA / NA|7/8 (87.5%)|0|
|ionq_nautilus_rss|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|ionq_quantum_actors_rss|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|iridium_press_releases|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|lakehouse_platform_official_rss|4 / 6.80 / 16.77|0 / NA / NA|2/4 (50.0%)|0|
|ledgerinsights_news|3 / 5.03 / 6.15|0 / NA / NA|3/3 (100.0%)|0|
|marketsmedia_exchanges|0 / NA / NA|0 / NA / NA|5/5 (100.0%)|0|
|mining_critical_minerals|0 / NA / NA|0 / NA / NA|1/1 (100.0%)|0|
|mofcom_announcements|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|nasa_2026_releases|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|national_quantum_initiative|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|nbis_official_actor_rss|4 / 5.08 / 11.76|0 / NA / NA|4/4 (100.0%)|0|
|nist_news|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|nrc_event_notifications|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|nrc_news_releases|0 / NA / NA|0 / NA / NA|0/1 (0.0%)|0|
|nro_press_releases|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|nsf_news|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|occ_newsroom|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|optical_systems_official_rss|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|power_engineering_energy|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|power_magazine_energy|3 / 3.66 / 4.17|0 / NA / NA|3/3 (100.0%)|0|
|prnewswire_massive|71 / 31.29 / 189.37|0 / NA / NA|1092/1093 (99.9%)|0|
|quantum_computing_report|6 / 2.27 / 3.00|0 / NA / NA|6/6 (100.0%)|0|
|quantum_insider|14 / 5.49 / 24.67|0 / NA / NA|15/15 (100.0%)|0|
|quantum_zeitgeist|7 / 4.03 / 6.20|0 / NA / NA|7/7 (100.0%)|0|
|register_software_cloud_security|0 / NA / NA|0 / NA / NA|5/7 (71.4%)|0|
|reuters_site_search|4 / 27.22 / 27.47|0 / NA / NA|0/4 (0.0%)|0|
|rg_prediction_markets|6 / 4.01 / 4.97|0 / NA / NA|7/7 (100.0%)|0|
|sbcamericas_prediction_markets|1 / 1.15 / 1.15|0 / NA / NA|1/1 (100.0%)|0|
|sdxcentral_news|2 / 10.14 / 13.16|0 / NA / NA|2/3 (66.7%)|0|
|sec_crypto_newsroom|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|sec_edgar|1 / 2.54 / 2.54|0 / NA / NA|1/1 (100.0%)|0|
|shephard_uncrewed|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|sifma_advocacy_press|2 / 9.07 / 11.34|0 / NA / NA|2/2 (100.0%)|0|
|siliconangle_ai|11 / 3.16 / 4.21|0 / NA / NA|12/12 (100.0%)|0|
|siliconangle_software|2 / 4.95 / 6.69|0 / NA / NA|5/5 (100.0%)|0|
|smm_critical_materials|7 / 3.10 / 13.01|0 / NA / NA|8/10 (80.0%)|0|
|spacecom_launches|2 / 7.21 / 11.77|0 / NA / NA|2/2 (100.0%)|0|
|spacenews_rss|2 / 7.80 / 9.96|0 / NA / NA|2/2 (100.0%)|0|
|spglobal_metals_mining|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|ssc_newsroom|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|stat_biotech_trials|0 / NA / NA|0 / NA / NA|0/1 (0.0%)|0|
|taiho_press_releases|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|technews_hardware|25 / 1.63 / 2.93|0 / NA / NA|62/70 (88.6%)|0|
|theblock_crypto|9 / 10.06 / 61.48|0 / NA / NA|12/16 (75.0%)|0|
|thedefiant_fintech_regulation|0 / NA / NA|0 / NA / NA|0/9 (0.0%)|0|
|thefly_ticker_news|19 / 2.05 / 11.55|0 / NA / NA|4/19 (21.1%)|0|
|thelec_semiconductors_rss|6 / 1.55 / 2.28|0 / NA / NA|6/6 (100.0%)|0|
|tmx_newsfile_massive|21 / 279.70 / 1404.99|0 / NA / NA|177/219 (80.8%)|0|
|tomshardware_rss|16 / 3.56 / 6.94|0 / NA / NA|20/20 (100.0%)|0|
|trendforce_news|5 / 1.67 / 1.92|0 / NA / NA|6/6 (100.0%)|0|
|trendforce_press_releases|1 / 1.61 / 1.61|0 / NA / NA|1/1 (100.0%)|0|
|tzero_press_releases|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|unchained_crypto|2 / 6.15 / 10.08|0 / NA / NA|3/3 (100.0%)|0|
|unmannedairspace_counteruas|4 / 7.91 / 24.07|0 / NA / NA|4/6 (66.7%)|0|
|utility_dive|2 / 3.17 / 3.40|0 / NA / NA|2/2 (100.0%)|0|
|venturebeat_ai|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|venturebeat_software|0 / NA / NA|0 / NA / NA|1/1 (100.0%)|0|
|wccftech_hardware|11 / 3.05 / 7.82|0 / NA / NA|13/14 (92.9%)|0|
|whitehouse_presidential_actions|0 / NA / NA|0 / NA / NA|1/1 (100.0%)|0|
|world_nuclear_news|4 / 5.04 / 10.67|0 / NA / NA|4/4 (100.0%)|0|
|x_official_posts|43 / 0.67 / 1.00|0 / NA / NA|0/0 (NA)|0|
|yahoo_finance_news|106 / 5.92 / 16.48|0 / NA / NA|105/118 (89.0%)|0|

## 最终自然观察与验收结论

UTC 2026-12-01T16:35:00+00:00 → 2026-12-01T16:45:00+00:00（完整十分钟，Bus修正恢复后）；健康状态快照 2026-12-01T16:45:48.692215+00:00。114个有应调度单元的源中，112个在快照中全部健康；共697个应调度单元，679个健康。窗口内失败与快照状态分别列出，不用最终一次成功抹去中间失败。没有新增定时观察任务。

|剩余失败源|快照错误单元数|归因|
|---|---|---|
|bloomberg_massive|15|BLOOMBERG_LATEST_FAILED: ValueError:bloomberg_latest_http_403|
|spglobal_metals_mining|3|HTTP_LISTING_FAILED: ValueError:public_listing_http_403|

### 正式频率与旧窗口对照

旧窗口UTC 2026-12-01T11:06:00+00:00 → 2026-12-01T11:16:00+00:00；仅比较同口径有效列表回执间隔，不比较旧错误首次BODY口径。旧窗口失败多时，少量成功间隔可能偏乐观。单位秒。

|源|旧刷新N/均值/P95|最终刷新N/均值/P95|最终健康/应调度|
|---|---|---|---|
|barrons_ticker_news|49 / 20.29 / 24.43|261 / 31.45 / 65.25|15/15|
|benzinga_news|741 / 15.00 / 15.52|593 / 18.64 / 30.08|19/19|
|investing_ticker_news|247 / 33.87 / 62.29|252 / 33.21 / 57.15|15/15|
|ibkr_news|314 / 33.21 / 82.76|515 / 21.13 / 32.63|19/19|
|google_news_search_rss|0 / NA / NA|444 / 22.18 / 39.92|17/17|
|investorshub_ticker_news|284 / 30.10 / 34.83|200 / 37.48 / 78.42|15/15|
|prnewswire_massive|361 / 30.00 / 31.44|285 / 33.79 / 94.06|19/19|
|tmx_newsfile_massive|361 / 30.01 / 30.19|361 / 30.00 / 47.08|19/19|
|digitimes_semiconductors|45 / 60.00 / 60.35|45 / 59.83 / 62.68|5/5|
|tomshardware_rss|145 / 20.00 / 20.34|100 / 28.77 / 43.16|5/5|

### 本日截至观察结束的逐源时效

UTC 2026-12-01T16:00:00+00:00 → 2026-12-01T16:45:00+00:00，当前正文状态快照 2026-12-01T16:46:08.906036+00:00。此跨日cohort包括Bus中断及恢复积压影响，不能当作稳态发布后基准；刷新列专用最终十分钟有效回执。时间单位秒，三元组N/均值/P95。

|源|实时首发N/均值/P95|最终窗口刷新N/均值/P95|首次BODY N/均值/P95|FULL/eligible|待处理|
|---|---|---|---|---|---|
|access_newswire_massive|2 / 1118.70 / 2117.18|304 / 31.58 / 64.73|0 / NA / NA|17/17 (100.0%)|0|
|aes_abstract_search|0 / NA / NA|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|airspaceforces_space|0 / NA / NA|28 / 20.68 / 25.73|0 / NA / NA|0/0 (NA)|0|
|akeso_press_releases|0 / NA / NA|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|ans_nuclear_newswire|0 / NA / NA|21 / 27.39 / 42.01|0 / NA / NA|0/0 (NA)|0|
|army_news_releases|0 / NA / NA|28 / 20.72 / 24.39|0 / NA / NA|0/0 (NA)|0|
|army_news_rss|0 / NA / NA|28 / 20.71 / 22.20|0 / NA / NA|0/0 (NA)|0|
|ash_cullinan|0 / NA / NA|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|aviationweek_rocketlab|0 / NA / NA|28 / 20.71 / 28.07|0 / NA / NA|0/0 (NA)|0|
|aviationweek_rss|0 / NA / NA|45 / 60.00 / 60.54|0 / NA / NA|0/0 (NA)|0|
|aws_platform_marketplace_rss|1 / 112.70 / 112.70|83 / 20.95 / 24.33|1 / 1.15 / 1.15|1/1 (100.0%)|0|
|bankingdive_fintech|0 / NA / NA|27 / 21.31 / 32.99|0 / NA / NA|0/0 (NA)|0|
|barrons_ticker_news|1 / 2115.13 / 2115.13|261 / 31.45 / 65.25|0 / NA / NA|0/0 (NA)|0|
|benzinga_news|0 / NA / NA|593 / 18.64 / 30.08|0 / NA / NA|0/0 (NA)|0|
|bleepingcomputer_crypto|0 / NA / NA|28 / 20.72 / 21.52|0 / NA / NA|0/0 (NA)|0|
|bloomberg_massive|2 / 202.18 / 241.20|615 / 21.58 / 60.02|11 / 13.66 / 22.62|11/11 (100.0%)|0|
|breakingdefense_space|0 / NA / NA|29 / 20.00 / 20.71|0 / NA / NA|0/0 (NA)|0|
|businesswire_massive|0 / NA / NA|342 / 31.66 / 77.20|43 / 2.01 / 5.47|35/43 (81.4%)|0|
|calcalist_search|0 / NA / NA|27 / 59.99 / 60.87|0 / NA / NA|0/0 (NA)|0|
|canary_media|0 / NA / NA|56 / 20.70 / 21.03|0 / NA / NA|0/0 (NA)|0|
|cftc_press_releases|0 / NA / NA|27 / 21.19 / 27.06|0 / NA / NA|0/0 (NA)|0|
|cftc_trading_rules|0 / NA / NA|54 / 21.23 / 39.43|0 / NA / NA|0/0 (NA)|0|
|coindesk_crypto|0 / NA / NA|168 / 20.69 / 21.30|1 / 1.46 / 1.46|1/1 (100.0%)|0|
|cointelegraph_crypto|0 / NA / NA|84 / 20.70 / 21.21|0 / NA / NA|0/0 (NA)|0|
|corporate_ir_press_releases|0 / NA / NA|569 / 23.34 / 30.23|0 / NA / NA|0/0 (NA)|0|
|crn_cloud_security_datacenter|0 / NA / NA|86 / 20.23 / 21.58|1 / 0.52 / 0.52|1/1 (100.0%)|0|
|ctee_semiconductor|0 / NA / NA|16 / 67.27 / 116.31|0 / NA / NA|0/0 (NA)|0|
|darpa_news|0 / NA / NA|140 / 20.72 / 21.22|0 / NA / NA|0/0 (NA)|0|
|data_center_frontier|0 / NA / NA|168 / 20.69 / 21.15|0 / NA / NA|0/0 (NA)|0|
|dcd_energy_ticker|0 / NA / NA|28 / 20.73 / 25.92|0 / NA / NA|0/0 (NA)|0|
|dcd_infrastructure_rss|2 / 967.42 / 1906.16|56 / 20.72 / 21.33|3 / 0.94 / 0.96|3/3 (100.0%)|0|
|decrypt_crypto|0 / NA / NA|112 / 20.72 / 23.56|0 / NA / NA|0/0 (NA)|0|
|defensescoop_drones|1 / 594.41 / 594.41|56 / 20.70 / 21.49|0 / NA / NA|1/1 (100.0%)|0|
|defensescoop_space|0 / NA / NA|28 / 20.71 / 20.32|0 / NA / NA|0/0 (NA)|0|
|digitimes_semiconductors|0 / NA / NA|45 / 59.83 / 62.68|0 / NA / NA|0/0 (NA)|0|
|digitimes_tw_rss|0 / NA / NA|100 / 28.83 / 42.86|0 / NA / NA|0/0 (NA)|0|
|dla_strategic_materials|0 / NA / NA|28 / 20.71 / 25.94|0 / NA / NA|0/0 (NA)|0|
|dod_contracts|0 / NA / NA|56 / 20.71 / 20.37|0 / NA / NA|0/0 (NA)|0|
|dod_materials_releases_contracts|0 / NA / NA|168 / 20.70 / 24.77|0 / NA / NA|0/0 (NA)|0|
|dod_releases|0 / NA / NA|56 / 20.71 / 20.42|0 / NA / NA|0/0 (NA)|0|
|doe_critical_minerals|0 / NA / NA|84 / 20.69 / 20.96|0 / NA / NA|0/0 (NA)|0|
|doe_energy_news|0 / NA / NA|200 / 20.29 / 21.38|0 / NA / NA|0/0 (NA)|0|
|endpoints_biopharma|0 / NA / NA|112 / 20.71 / 20.66|1 / 0.83 / 0.83|0/1 (0.0%)|0|
|enterprise_apps_official_rss|0 / NA / NA|131 / 22.07 / 30.16|0 / NA / NA|0/0 (NA)|0|
|etnews_rss|0 / NA / NA|140 / 20.71 / 20.44|0 / NA / NA|0/0 (NA)|0|
|exchange_infrastructure_press|0 / NA / NA|56 / 20.71 / 20.91|0 / NA / NA|0/0 (NA)|0|
|exim_news|0 / NA / NA|84 / 20.69 / 25.08|0 / NA / NA|0/0 (NA)|0|
|fda_release|0 / NA / NA|340 / 20.47 / 20.69|0 / NA / NA|0/0 (NA)|0|
|fiercebiotech_biotech|0 / NA / NA|116 / 19.99 / 20.36|0 / NA / NA|0/0 (NA)|0|
|finnhub_company_news|1 / 1104.12 / 1104.12|344 / 31.47 / 44.59|1 / 42.43 / 42.43|0/1 (0.0%)|0|
|globenewswire_massive|3 / 1519.66 / 2044.83|703 / 30.84 / 33.66|0 / NA / NA|46/49 (93.9%)|0|
|google_news_search_rss|8 / 737.39 / 2196.37|444 / 22.18 / 39.92|10 / 4.43 / 12.27|8/12 (66.7%)|0|
|hkex_akeso|0 / NA / NA|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|huggingnews_rss|1 / 387.24 / 387.24|125 / 23.05 / 36.45|3 / 28.14 / 45.76|1/3 (33.3%)|0|
|ibkr_news|0 / NA / NA|515 / 21.13 / 32.63|0 / NA / NA|0/0 (NA)|0|
|investing_ticker_news|2 / 1242.69 / 1300.56|252 / 33.21 / 57.15|2 / 7.11 / 7.28|2/2 (100.0%)|0|
|investorshub_ticker_news|0 / NA / NA|200 / 37.48 / 78.42|0 / NA / NA|0/0 (NA)|0|
|ionq_nautilus_rss|0 / NA / NA|28 / 20.71 / 23.50|0 / NA / NA|0/0 (NA)|0|
|ionq_quantum_actors_rss|0 / NA / NA|71 / 24.10 / 47.81|0 / NA / NA|0/0 (NA)|0|
|iridium_press_releases|0 / NA / NA|29 / 20.00 / 20.76|0 / NA / NA|0/0 (NA)|0|
|lakehouse_platform_official_rss|1 / 1134.89 / 1134.89|54 / 21.47 / 41.75|1 / 1.02 / 1.02|1/1 (100.0%)|0|
|ledgerinsights_news|0 / NA / NA|56 / 20.66 / 22.19|0 / NA / NA|0/0 (NA)|0|
|marketsmedia_exchanges|0 / NA / NA|112 / 20.70 / 21.08|0 / NA / NA|0/0 (NA)|0|
|mining_critical_minerals|0 / NA / NA|168 / 20.61 / 22.42|0 / NA / NA|0/0 (NA)|0|
|mofcom_announcements|0 / NA / NA|86 / 20.22 / 20.38|0 / NA / NA|0/0 (NA)|0|
|nasa_2026_releases|0 / NA / NA|25 / 23.18 / 40.17|0 / NA / NA|0/0 (NA)|0|
|national_quantum_initiative|0 / NA / NA|28 / 20.71 / 21.49|0 / NA / NA|0/0 (NA)|0|
|nbis_official_actor_rss|0 / NA / NA|55 / 21.11 / 28.41|0 / NA / NA|0/0 (NA)|0|
|nist_news|0 / NA / NA|111 / 20.93 / 23.79|0 / NA / NA|0/0 (NA)|0|
|nrc_event_notifications|0 / NA / NA|28 / 20.71 / 20.52|0 / NA / NA|0/0 (NA)|0|
|nrc_news_releases|0 / NA / NA|24 / 24.17 / 50.11|0 / NA / NA|0/0 (NA)|0|
|nro_press_releases|0 / NA / NA|28 / 20.71 / 22.48|0 / NA / NA|0/0 (NA)|0|
|nsf_news|0 / NA / NA|28 / 20.71 / 21.68|0 / NA / NA|0/0 (NA)|0|
|occ_newsroom|0 / NA / NA|28 / 20.70 / 24.48|0 / NA / NA|0/0 (NA)|0|
|optical_systems_official_rss|0 / NA / NA|27 / 21.48 / 28.53|0 / NA / NA|0/0 (NA)|0|
|power_engineering_energy|0 / NA / NA|195 / 20.82 / 28.86|0 / NA / NA|0/0 (NA)|0|
|power_magazine_energy|1 / 55.65 / 55.65|205 / 25.43 / 40.63|1 / 1.31 / 1.31|1/1 (100.0%)|0|
|prnewswire_massive|3 / 1268.68 / 2139.41|285 / 33.79 / 94.06|56 / 0.69 / 1.63|56/58 (96.6%)|0|
|quantum_computing_report|2 / 1599.38 / 1716.03|28 / 20.74 / 28.52|2 / 0.45 / 0.47|2/2 (100.0%)|0|
|quantum_insider|0 / NA / NA|69 / 25.11 / 40.45|0 / NA / NA|0/0 (NA)|0|
|quantum_zeitgeist|0 / NA / NA|40 / 64.53 / 117.75|0 / NA / NA|0/0 (NA)|0|
|register_software_cloud_security|0 / NA / NA|68 / 25.45 / 41.00|1 / 0.42 / 0.42|1/1 (100.0%)|0|
|reuters_site_search|0 / NA / NA|105 / 65.59 / 120.49|0 / NA / NA|0/0 (NA)|0|
|rg_prediction_markets|0 / NA / NA|28 / 20.70 / 20.64|0 / NA / NA|0/0 (NA)|0|
|sbcamericas_prediction_markets|0 / NA / NA|28 / 20.72 / 20.75|0 / NA / NA|0/0 (NA)|0|
|sdxcentral_news|0 / NA / NA|50 / 50.38 / 150.39|0 / NA / NA|0/0 (NA)|0|
|sec_crypto_newsroom|0 / NA / NA|114 / 20.34 / 21.02|0 / NA / NA|0/0 (NA)|0|
|sec_edgar|0 / NA / NA|445 / 16.52 / 93.39|0 / NA / NA|0/0 (NA)|0|
|shephard_uncrewed|0 / NA / NA|28 / 20.70 / 22.32|0 / NA / NA|0/0 (NA)|0|
|sifma_advocacy_press|0 / NA / NA|112 / 20.71 / 21.60|0 / NA / NA|0/0 (NA)|0|
|siliconangle_ai|1 / 376.34 / 376.34|135 / 21.41 / 39.39|1 / 1.02 / 1.02|1/1 (100.0%)|0|
|siliconangle_software|1 / 105.45 / 105.45|81 / 21.49 / 31.78|3 / 1.09 / 1.38|3/3 (100.0%)|0|
|smm_critical_materials|0 / NA / NA|252 / 20.71 / 20.77|0 / NA / NA|0/0 (NA)|0|
|spacecom_launches|0 / NA / NA|26 / 21.52 / 40.37|0 / NA / NA|0/0 (NA)|0|
|spacenews_rss|0 / NA / NA|9 / 59.02 / 62.86|0 / NA / NA|0/0 (NA)|0|
|spglobal_metals_mining|0 / NA / NA|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|ssc_newsroom|0 / NA / NA|27 / 21.44 / 39.67|0 / NA / NA|0/0 (NA)|0|
|stat_biotech_trials|0 / NA / NA|224 / 20.71 / 20.81|0 / NA / NA|0/0 (NA)|0|
|taiho_press_releases|0 / NA / NA|28 / 20.70 / 21.07|0 / NA / NA|0/0 (NA)|0|
|technews_hardware|0 / NA / NA|230 / 24.55 / 41.21|0 / NA / NA|0/0 (NA)|0|
|theblock_crypto|2 / 709.54 / 1193.69|56 / 20.69 / 21.10|2 / 1.59 / 2.44|2/2 (100.0%)|0|
|thedefiant_fintech_regulation|0 / NA / NA|56 / 20.71 / 22.43|0 / NA / NA|0/0 (NA)|0|
|thefly_ticker_news|0 / NA / NA|335 / 30.61 / 33.22|0 / NA / NA|0/0 (NA)|0|
|thelec_semiconductors_rss|0 / NA / NA|140 / 20.71 / 20.54|0 / NA / NA|0/0 (NA)|0|
|tmx_newsfile_massive|0 / NA / NA|361 / 30.00 / 47.08|0 / NA / NA|0/2 (0.0%)|0|
|tomshardware_rss|0 / NA / NA|100 / 28.77 / 43.16|1 / 1.56 / 1.56|1/1 (100.0%)|0|
|trendforce_news|0 / NA / NA|130 / 22.18 / 34.78|0 / NA / NA|0/0 (NA)|0|
|trendforce_press_releases|0 / NA / NA|130 / 22.16 / 35.66|0 / NA / NA|0/0 (NA)|0|
|tzero_press_releases|0 / NA / NA|28 / 20.68 / 21.05|0 / NA / NA|0/0 (NA)|0|
|unchained_crypto|1 / 664.87 / 664.87|170 / 20.45 / 21.09|1 / 0.76 / 0.76|1/1 (100.0%)|0|
|unmannedairspace_counteruas|0 / NA / NA|54 / 21.47 / 35.92|0 / NA / NA|0/0 (NA)|0|
|utility_dive|0 / NA / NA|54 / 21.32 / 35.67|0 / NA / NA|0/0 (NA)|0|
|venturebeat_ai|0 / NA / NA|140 / 20.71 / 21.63|0 / NA / NA|0/0 (NA)|0|
|venturebeat_software|0 / NA / NA|84 / 20.71 / 20.56|0 / NA / NA|0/0 (NA)|0|
|wccftech_hardware|1 / 767.08 / 767.08|410 / 21.21 / 24.18|2 / 0.50 / 0.56|2/2 (100.0%)|0|
|whitehouse_presidential_actions|0 / NA / NA|84 / 20.70 / 20.34|0 / NA / NA|0/0 (NA)|0|
|world_nuclear_news|2 / 1419.40 / 1678.65|28 / 20.71 / 22.13|2 / 0.53 / 0.67|2/2 (100.0%)|0|
|x_official_posts|4 / 545.66 / 1314.44|0 / NA / NA|0 / NA / NA|0/0 (NA)|0|
|yahoo_finance_news|12 / 1204.15 / 2073.23|805 / 31.45 / 48.54|12 / 4.79 / 38.84|11/12 (91.7%)|0|

### 最终十分钟的新发布与发现cohort

窗口内首发与发现cohort分开筛选，正文状态快照 2026-12-01T16:46:12.664919+00:00；无新样本仍在前表保留NA，下表只列有实际首发或发现/BODY样本的源。旧发现文章在窗口内首次发布仍计入实时首发，解释长尾时查看原始slow_cases，不人为剔除。

|源|实时首发N/均值/P95|首次BODY N/均值/P95|FULL/eligible|待处理|
|---|---|---|---|---|
|access_newswire_massive|2 / 1118.70 / 2117.18|0 / NA / NA|2/2 (100.0%)|0|
|aws_platform_marketplace_rss|1 / 112.70 / 112.70|0 / NA / NA|0/0 (NA)|0|
|bloomberg_massive|2 / 202.18 / 241.20|2 / 16.26 / 19.10|2/2 (100.0%)|0|
|businesswire_massive|0 / NA / NA|9 / 2.04 / 5.47|5/9 (55.6%)|0|
|crn_cloud_security_datacenter|0 / NA / NA|1 / 0.52 / 0.52|1/1 (100.0%)|0|
|globenewswire_massive|2 / 2026.79 / 2044.83|0 / NA / NA|14/16 (87.5%)|0|
|google_news_search_rss|6 / 963.35 / 2196.37|1 / 12.27 / 12.27|1/2 (50.0%)|0|
|prnewswire_massive|2 / 1641.92 / 2139.41|7 / 0.50 / 1.19|7/7 (100.0%)|0|
|tmx_newsfile_massive|0 / NA / NA|0 / NA / NA|0/1 (0.0%)|0|
|wccftech_hardware|0 / NA / NA|1 / 0.56 / 0.56|1/1 (100.0%)|0|
|yahoo_finance_news|8 / 1435.37 / 2073.23|0 / NA / NA|0/0 (NA)|0|

### 自然周期明细

|源|健康/应调度|CAPTURED/FAILED/DEFERRED|物理轮次|有效刷新N/均值/P95|
|---|---|---|---|---|
|access_newswire_massive|19/19|323/57/0|20|304 / 31.58 / 64.73|
|airspaceforces_space|1/1|29/0/0|29|28 / 20.68 / 25.73|
|ans_nuclear_newswire|1/1|22/1/0|23|21 / 27.39 / 42.01|
|army_news_releases|1/1|29/0/0|29|28 / 20.72 / 24.39|
|army_news_rss|1/1|29/0/0|29|28 / 20.71 / 22.20|
|aviationweek_rocketlab|1/1|29/0/0|29|28 / 20.71 / 28.07|
|aviationweek_rss|5/5|50/0/0|50|45 / 60.00 / 60.54|
|aws_platform_marketplace_rss|3/3|86/0/0|86|83 / 20.95 / 24.33|
|bankingdive_fintech|1/1|28/0/0|28|27 / 21.31 / 32.99|
|barrons_ticker_news|15/15|276/5/0|281|261 / 31.45 / 65.25|
|benzinga_news|19/19|612/0/0|129|593 / 18.64 / 30.08|
|bleepingcomputer_crypto|1/1|29/0/0|29|28 / 20.72 / 21.52|
|bloomberg_massive|15/30|645/345/0|66|615 / 21.58 / 60.02|
|breakingdefense_space|1/1|30/0/0|30|29 / 20.00 / 20.71|
|businesswire_massive|19/19|361/19/0|20|342 / 31.66 / 77.20|
|calcalist_search|3/3|30/0/0|30|27 / 59.99 / 60.87|
|canary_media|2/2|58/0/0|29|56 / 20.70 / 21.03|
|cftc_press_releases|1/1|28/1/0|29|27 / 21.19 / 27.06|
|cftc_trading_rules|2/2|56/2/0|58|54 / 21.23 / 39.43|
|coindesk_crypto|6/6|174/0/0|87|168 / 20.69 / 21.30|
|cointelegraph_crypto|3/3|87/0/0|87|84 / 20.70 / 21.21|
|corporate_ir_press_releases|24/24|593/87/0|680|569 / 23.34 / 30.23|
|crn_cloud_security_datacenter|3/3|89/0/0|89|86 / 20.23 / 21.58|
|ctee_semiconductor|2/2|18/2/0|10|16 / 67.27 / 116.31|
|darpa_news|5/5|145/0/0|29|140 / 20.72 / 21.22|
|data_center_frontier|6/6|174/0/0|29|168 / 20.69 / 21.15|
|dcd_energy_ticker|1/1|29/0/0|29|28 / 20.73 / 25.92|
|dcd_infrastructure_rss|2/2|58/0/0|29|56 / 20.72 / 21.33|
|decrypt_crypto|4/4|116/0/0|116|112 / 20.72 / 23.56|
|defensescoop_drones|2/2|58/0/0|58|56 / 20.70 / 21.49|
|defensescoop_space|1/1|29/0/0|29|28 / 20.71 / 20.32|
|digitimes_semiconductors|5/5|50/0/0|10|45 / 59.83 / 62.68|
|digitimes_tw_rss|5/5|105/0/0|21|100 / 28.83 / 42.86|
|dla_strategic_materials|1/1|29/0/0|29|28 / 20.71 / 25.94|
|dod_contracts|2/2|58/0/0|29|56 / 20.71 / 20.37|
|dod_materials_releases_contracts|6/6|174/0/0|58|168 / 20.70 / 24.77|
|dod_releases|2/2|58/0/0|29|56 / 20.71 / 20.42|
|doe_critical_minerals|3/3|87/0/0|87|84 / 20.69 / 20.96|
|doe_energy_news|7/7|207/0/0|118|200 / 20.29 / 21.38|
|endpoints_biopharma|4/4|116/0/0|29|112 / 20.71 / 20.66|
|enterprise_apps_official_rss|5/5|136/0/0|136|131 / 22.07 / 30.16|
|etnews_rss|5/5|145/0/0|29|140 / 20.71 / 20.44|
|exchange_infrastructure_press|2/2|58/0/0|58|56 / 20.71 / 20.91|
|exim_news|3/3|87/0/0|29|84 / 20.69 / 25.08|
|fda_release|12/12|352/0/0|88|340 / 20.47 / 20.69|
|fiercebiotech_biotech|4/4|120/0/0|30|116 / 19.99 / 20.36|
|finnhub_company_news|19/19|363/0/0|363|344 / 31.47 / 44.59|
|globenewswire_massive|38/38|741/19/0|40|703 / 30.84 / 33.66|
|google_news_search_rss|17/17|461/8/0|469|444 / 22.18 / 39.92|
|huggingnews_rss|5/5|130/0/0|26|125 / 23.05 / 36.45|
|ibkr_news|19/19|534/14/0|548|515 / 21.13 / 32.63|
|investing_ticker_news|15/15|267/11/0|278|252 / 33.21 / 57.15|
|investorshub_ticker_news|15/15|215/54/0|269|200 / 37.48 / 78.42|
|ionq_nautilus_rss|1/1|29/0/0|29|28 / 20.71 / 23.50|
|ionq_quantum_actors_rss|3/3|74/0/0|74|71 / 24.10 / 47.81|
|iridium_press_releases|1/1|30/0/0|30|29 / 20.00 / 20.76|
|lakehouse_platform_official_rss|2/2|56/0/0|56|54 / 21.47 / 41.75|
|ledgerinsights_news|2/2|58/0/0|29|56 / 20.66 / 22.19|
|marketsmedia_exchanges|4/4|116/0/0|58|112 / 20.70 / 21.08|
|mining_critical_minerals|6/6|174/0/0|58|168 / 20.61 / 22.42|
|mofcom_announcements|3/3|89/0/0|89|86 / 20.22 / 20.38|
|nasa_2026_releases|1/1|26/0/0|26|25 / 23.18 / 40.17|
|national_quantum_initiative|1/1|29/0/0|29|28 / 20.71 / 21.49|
|nbis_official_actor_rss|2/2|57/0/0|57|55 / 21.11 / 28.41|
|nist_news|4/4|115/0/0|115|111 / 20.93 / 23.79|
|nrc_event_notifications|1/1|29/0/0|29|28 / 20.71 / 20.52|
|nrc_news_releases|1/1|25/0/0|25|24 / 24.17 / 50.11|
|nro_press_releases|1/1|29/0/0|29|28 / 20.71 / 22.48|
|nsf_news|1/1|29/0/0|29|28 / 20.71 / 21.68|
|occ_newsroom|1/1|29/0/0|29|28 / 20.70 / 24.48|
|optical_systems_official_rss|1/1|28/0/0|28|27 / 21.48 / 28.53|
|power_engineering_energy|7/7|202/0/0|173|195 / 20.82 / 28.86|
|power_magazine_energy|9/9|214/5/0|219|205 / 25.43 / 40.63|
|prnewswire_massive|19/19|304/38/0|18|285 / 33.79 / 94.06|
|quantum_computing_report|1/1|29/0/0|29|28 / 20.74 / 28.52|
|quantum_insider|3/3|72/2/0|74|69 / 25.11 / 40.45|
|quantum_zeitgeist|5/5|45/5/0|50|40 / 64.53 / 117.75|
|register_software_cloud_security|3/3|71/2/0|73|68 / 25.45 / 41.00|
|reuters_site_search|14/14|119/21/0|140|105 / 65.59 / 120.49|
|rg_prediction_markets|1/1|29/0/0|29|28 / 20.70 / 20.64|
|sbcamericas_prediction_markets|1/1|29/0/0|29|28 / 20.72 / 20.75|
|sdxcentral_news|5/5|55/45/0|20|50 / 50.38 / 150.39|
|sec_crypto_newsroom|4/4|118/0/0|118|114 / 20.34 / 21.02|
|sec_edgar|19/19|464/87/0|551|445 / 16.52 / 93.39|
|shephard_uncrewed|1/1|29/0/0|29|28 / 20.70 / 22.32|
|sifma_advocacy_press|4/4|116/0/0|116|112 / 20.71 / 21.60|
|siliconangle_ai|5/5|140/0/0|28|135 / 21.41 / 39.39|
|siliconangle_software|3/3|84/1/0|85|81 / 21.49 / 31.78|
|smm_critical_materials|9/9|261/0/0|87|252 / 20.71 / 20.77|
|spacecom_launches|1/1|27/0/0|27|26 / 21.52 / 40.37|
|spacenews_rss|1/1|10/0/0|10|9 / 59.02 / 62.86|
|spglobal_metals_mining|0/3|0/90/0|30|0 / NA / NA|
|ssc_newsroom|1/1|28/0/0|28|27 / 21.44 / 39.67|
|stat_biotech_trials|8/8|232/0/0|58|224 / 20.71 / 20.81|
|taiho_press_releases|1/1|29/0/0|29|28 / 20.70 / 21.07|
|technews_hardware|10/10|240/0/0|48|230 / 24.55 / 41.21|
|theblock_crypto|2/2|58/0/0|29|56 / 20.69 / 21.10|
|thedefiant_fintech_regulation|2/2|58/0/0|58|56 / 20.71 / 22.43|
|thefly_ticker_news|18/18|353/0/0|353|335 / 30.61 / 33.22|
|thelec_semiconductors_rss|5/5|145/0/0|29|140 / 20.71 / 20.54|
|tmx_newsfile_massive|19/19|380/0/0|20|361 / 30.00 / 47.08|
|tomshardware_rss|5/5|105/0/0|21|100 / 28.77 / 43.16|
|trendforce_news|5/5|135/0/0|27|130 / 22.18 / 34.78|
|trendforce_press_releases|5/5|135/0/0|27|130 / 22.16 / 35.66|
|tzero_press_releases|1/1|29/0/0|29|28 / 20.68 / 21.05|
|unchained_crypto|6/6|176/0/0|88|170 / 20.45 / 21.09|
|unmannedairspace_counteruas|2/2|56/1/0|57|54 / 21.47 / 35.92|
|utility_dive|2/2|56/0/0|28|54 / 21.32 / 35.67|
|venturebeat_ai|5/5|145/0/0|29|140 / 20.71 / 21.63|
|venturebeat_software|3/3|87/0/0|87|84 / 20.71 / 20.56|
|wccftech_hardware|15/15|425/0/0|85|410 / 21.21 / 24.18|
|whitehouse_presidential_actions|3/3|87/0/0|29|84 / 20.70 / 20.34|
|world_nuclear_news|1/1|29/0/0|29|28 / 20.71 / 22.13|
|yahoo_finance_news|45/45|850/23/0|873|805 / 31.45 / 48.54|

### Barron’s和IBKR的物理证据

```json
{
  "since": "2026-12-01T16:35:00+00:00",
  "until": "2026-12-01T16:45:00+00:00",
  "barrons": {
    "jp-standard-6": {
      "cycles": 94,
      "http_completed": 282,
      "browser_attempted": 0,
      "browser_completed": 0,
      "fallback_budget_exhausted": 0,
      "http_200": 282
    },
    "de-standard-1": {
      "cycles": 89,
      "http_completed": 267,
      "browser_attempted": 0,
      "browser_completed": 0,
      "fallback_budget_exhausted": 0,
      "http_200": 267
    },
    "sg-standard-1": {
      "cycles": 93,
      "http_completed": 279,
      "browser_attempted": 0,
      "browser_completed": 0,
      "fallback_budget_exhausted": 0,
      "http_200": 279
    }
  },
  "ibkr": {
    "admission_ms": {
      "n": 548,
      "mean": 3.7846715328467155,
      "p95": 0,
      "max": 313
    },
    "send_wait_ms": {
      "n": 548,
      "mean": 1.72992700729927,
      "p95": 0,
      "max": 100
    },
    "callback_ms": {
      "n": 534,
      "mean": 4306.322097378277,
      "p95": 12356,
      "max": 19010
    },
    "errors": {},
    "transports": {
      "historical_fallback": 548
    }
  },
  "capture_pending": 0
}
```

IBKR admission/send_wait/callback为毫秒；transports为现有周期元数据，不代表每轮都有新推送。errors未出现的账号错误只能说明本窗口未记录，不能证明账号全部额度。Benzinga逻辑CAPTURED大于物理轮次来自批量扇出，不把它算成同量HTTP请求。

## 交付与未完成边界

已实施并有自然业务验证：Google可再次恢复、Benzinga批量双路、Barron’s三出口及Press Releases、Investing双身份、IBKR本地执行/重复工作、Tom’s解析、可信BODY计时、Bus角色依赖修正。仍未稳定：Google/Quantum的真实429、IBKR偶发真实回调超时、Bloomberg列表403（具体最终快照以表为准）。外部或权限阻塞：S&P列表及正文403、The Defiant挑战、部分订阅预览。低优未完成：主机并行业务争用与RDP交互体感、TMX/DIGITIMES等正文长尾，未以缩范围或停止其他任务换绿灯。

代码已推送分支codex/message-source-root-repair-20261201；重要变更写入changelog。正式修复已部署，不将Git推送代替生产验收。

原始证据：`artifacts/audits/source-lean-repair-20261201/`中的lean-final-window、lean-final-business-metrics、lean-dec1-business-metrics、lean-dec2-business-metrics、lean-final-observations、barrons-three-exit-summary、timing-check、guardrails、paused-check与final-host-resources。私有配置前值留在远端受限收据，未提交凭据。
