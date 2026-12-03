# 消息源分批修复执行记录

执行时间跨北京时间2026-12-03—12-04。除特别注明外，下文时间为UTC。完整状态与尚未通过项在最终结论单列。

## 第一批 P0：SNOW、FT列表与Newswire全族

- 代码706475cfe已推送codex/source-recurrence-repair-20261203；68项定向回归通过。
- 生产UTC13:27:51–13:28:25依次窄发布Collector、Bus、BODY，使用各自原镜像叠加七个以内模块，不更换Site Access、Supervisor或Worker。三个容器均running、restart0。
- SNOW source version20→21，只增加既有body_http_route=us-standard-5；原2秒周期、32槽、其他端点和绑定保留。真实新财报使用官方IR HTML，生产IrBodyReader canary为200/FULL/51926字符，末段含现金流脚注及IR联系人；未强制发布旧文章。
- UTC13:29:18当前状态：IR24入口、FT19绑定、PRN19、BW19、Globe38、ACCESS19、Newsfile19全部正常。仍需累计正式窗口，不将首个绿色截面当长期验收。
- 投入本批前Collector因另一项存储重建持有排他锁而重启；没有删除锁或终止该任务。重建完成后原Collector先恢复健康，本批才发布。该中断与本批补丁区分记录。

## 待完成

行业HTTP长尾；其余P3；Investing未通过条件及最终未完成边界随实际证据补充。

## P0十分钟验收与P2决策

UTC13:29–13:39：FT570次ticker成功/0失败，PRN380/0，Globe760/0，ACCESS380/0；BW361/19、Newsfile361/19，后两者各一次共享网络超时；IR6209/51，失败为既有RKLB Updates超时/握手问题，SNOW契约错误为0。当前各Wire与FT均健康，IR23/24，未将传输长尾归为本批已修复。初始化/O4在无在途任务时同步P0，二者restart0。

FT BODY通过正式SharedContentExtractor确认公共HTTP403、自动身份准入不可用；再用现有ft-1正常登录验证流程得到challenge_required、auth UNKNOWN，并已正常关闭本次诊断LOGIN以释放维护锁。没有输入凭据、强写READY或动原Profile；自动全文仍未恢复，留第四阶段。

P2发现：Google429没有传回Retry-After；Quantum无头429会仅按5秒网络错误再试；PublicListing聚合会丢掉retry时间。仅修这三处与分类，139相关测试通过。IBKR实际无historicalNewsEnd时保留失败和已收到文章，不能伪造SDK完成；DOE两次异常后自然恢复，未证明模板变化；IHub未再缺定位，8秒队列偶发失败没有证明应增加实例或全局等候。后三项本批不做无证据改造。

P2已通过现有组件发布Owner窄发布Collector/Bus/Initialization/O4，UTC13:46:59–13:47:51完成，均restart0。Google NBIS实际13:50:11.356收到429，持久retry时间13:51:11.967，下一轮13:51:12.334成功；期间无重试，之后恢复20秒周期。并非把冷却标成成功。

## 第二阶段：Investing有限冷备实验与条件决策

用户已明确确认拥有单独自动采集授权，本轮继续按该授权实测。没有以公开条款重复阻塞。

1. 实测出口IP而非相信名称：两个原身份出口为205.198.126.113、205.198.126.114，均德国；原名us-standard-5也实际德国，因此SNOW修复只证明该固定出口有效，不能称美国地理位置使其恢复。新独立Profile investing-cold-1使用土耳其185.40.106.84；另一个既有新加坡HTTP路由188.253.121.25也可达，但未为追求备用数量继续创建第二个实验Profile。
2. 先停止并释放原investing-backup，再让cold-1接替，与public-markets-nl一起承接正常15ticker、30秒生产负载；任何时刻最多两个Investing Chrome，未增加站点总预算、槽位或积压突发。对Supervisor已证实不存在的旧实例，通过既有TargetOwner将其残留target记为LOST后才CAS换成员，没有删Profile或动原public身份的人工作业页面。scope既有enabled准入开关用于短暂排空，首次启用原生canary时造成6个约11秒内的scope_activation_in_progress回执，如实计为切换失败。
3. UTC14:05–14:26约21分钟自然运行：cold-1有效列表325次，原public身份322次；全15ticker早期窗口实际刷新均值30.000秒、P95 30.193秒。新身份免费正文实取FULL/6941字符；同一篇Pro文章新身份AUTH_REQUIRED/login_required，原身份实取FULL/3905字符（均非共享capture）。独立Profile没有原账户登录态，不能以免费正文成功冒充全部BODY覆盖。
4. 观察窗口没有新的真实429，因此没有完成“原身份正受限时冷备接替并持续可用”的因果验证。历史真实429后，原两个Chrome实例不变即在13:22/13:23自然恢复，证明重启不是恢复的必要条件；本次停机前原backup已经健康，不能声称本次重启使429恢复，也不能确定站点唯一限流维度。
5. 资源：UTC14:16正确转换Supervisor容器PID到宿主PID后，两个Chrome进程树PSS分别约916.6MiB、638.1MiB；RSS汇总会重复共享页，未拿RSS差值冒充净增内存。已关闭的原backup没有Chrome进程。该PSS只包含Chrome进程树，不包含Supervisor/Xvfb。

**业务取舍：当前不开发自动冷备轮换。** 独立出口与免费列表可用已证明，但真实受限时的持续价值及Pro完整覆盖未通过；按用户的条件分支，不强行构造一次429、不加两个备用数量、不以单次绿灯验收。UTC14:26:49恢复原两身份与原verification_plan（scope revision7），cold-1 disabled并停止Chrome，独立Profile保留磁盘、零常驻Chrome。没有重置原限流/冷却台账。后续若继续此路线，应先正常独立登录授权账户，再在自然429窗口重复有界实验；本轮没有复制Cookie、Profile或索要密码。

实验脚本为一次性运维操作，不是新常驻服务。关键证据位于artifacts/audits/source-repair-execution-20261203/cold-final-site.json、cold-body-explicit.json、original-pro-control.json、investing-natural-recovery.json、cold-memory-translated.json。

补充对照：恢复原配置后，同一Pro文章强制原backup身份时，结果是未发网的access_combinations_unavailable，并未证明原backup本就具备该付费正文能力。因此“新Profile缺Pro”不能被夸大为已经证实比原backup退化；能够确定的是原primary能读全文、备用成员的完整付费覆盖尚未独立验收。未实施自动轮换的主要依据仍是没有跨越真实受限接替周期，不能宣称冷备已经解决429。

## 第三阶段：行业HTTP分段与已证实的重复工作

`industry-phases.json`以同方法、同出口分别测首次连接、20秒后复用、新连接；每入口三次，共30次，无生产capture或配置写入。Canary三次200耗时5.225/2.782/5.336秒；ANS三次200为1.553/3.562/5.233秒；CT regulation、prediction-markets均200，coinbase三次均8秒超时，前两次已经收到头和部分BODY；NIST News复用1.763秒而新连接一次在建连阶段超时，CHIPS三次200但TLS一次5.832秒；Taiho三次200为1.660/1.316/1.688秒；Shephard RSS三次200，HTML复用一次在首包1.189秒后读体到8秒超时。**这些结果不支持将发送后超时统一归为连接池失活。** 有限HTTP/1.1与HTTP/2对照均能成功，也未证明统一改HTTP版本的价值。Finnhub同日SNOW原API方法三次均200/63条，首次6.918秒、复用1.712秒、新连接6.167秒，未出现支持批量退池的证据。

生产NIST记录则确认IONQ/USAR同入口每隔约5秒各发POST，慢响应与重试在两个publisher槽中重叠，放大排队。将其接入原本只覆盖POWER的两秒重叠请求合并，不改变URL、方法、内容覆盖、ticker绑定或原网络期限；取消一个消费者不会取消另一个，两个消费者引用同一实际physical_request_id。新增既有周期的六个curl分段数值，失败/取消时在reset前取值，之后可用自然长时间运行证据区分建连和读体；诊断故障不影响curl释放，不新增服务/日志表/全局重试。

测试：Energy 47项单独通过；扩展相关检查102通过、2失败。两项失败均为既有LiveQueue/DeliveryWorker用例（旧正文优先次序断言、fixture缺binding_id），在内存加载HEAD未修改的publisher_http/energy_sources后仍原样复现；本批不修改live.py或借机重构它们。新增curl分段、NIST合并/取消/真实请求引用用例通过，定向Ruff通过。生产发布与验证待下文补充；其余源的唯一底层网络原因尚未证实，不因希望消除红灯而批量改出口、HTTP版本、POST方法或HTTP24槽数。

### 自然运行暴露的问题与进一步路径对照

诊断/合并初版6410d6348于UTC14:42:45–14:43:35发布四角色，均running/restart0；没有重启Site Access/Supervisor/Worker。生产证明合并确实让IONQ/USAR引用同一个实际请求ID，但原共享机制在任务抛错时没有把发网证据传给消费者。初版扩展到NIST后暴露这一遗漏，已将证据传递移至finally，并补失败双消费者回归；不把空requests错误解释为未发网。此修正与网络恢复验收分开记录。

更重要的是，初版重启后CT仍连续失败，说明重启并未根治。一次有限本地取消对照中，新连接也超时、取消后的另一个请求又能成功，没有证明取消必然卡死连接，因此没有据此新增响应超时退池机制。

随后对实际原方法/URL、相同解析器进行直连与**既有固定sg-standard-1**成对对照（`industry-route-control.json`）：

|入口|直连两次|固定SG两次|合法列表条数|
|---|---|---|---|
|Canary POST|4.815/6.097秒，均200|2.064/1.091秒，均200|10|
|ANS带原fresh query的GET|两次8秒超时|0.828/1.004秒，均200|20|
|CT regulation POST|两次8秒超时|0.318/0.198秒，均200|15|
|CT coinbase POST|8秒超时/4.475秒200|0.356/0.364秒，均200|14|
|CT prediction-markets POST|8秒超时/3.284秒200|0.415/0.172秒，均200|15|
|NIST News POST|3.751/3.137秒，均200|1.893/1.145秒，均200|17|
|NIST CHIPS POST|8秒超时/3.019秒200|1.420/0.855秒，均200|10|

SG14/14有效，直连7/14有效；能成功的直连列表条数、首批URL与SG一致。证实的是当前直连访问路径（含出口/所选CDN边缘）长尾及拒绝完成，**没有分辨出具体运营商、CDN边缘或对IP的延迟处置哪个是唯一底层原因**。这足以采用可回滚、固定、按源路由，不需要先假设池失活、扩大期限或增加重试。不是遇到403/429后轮换IP，路由固定不变。

额外同路径验证：Shephard RSS/HTML的SG四次均200，0.363–1.192秒，原直连2.469–4.233秒，字节数一致；Finnhub SG两次200/63条，0.711/0.413秒，直连一次17.458秒超时、一次1.071秒200，ID序列SHA256一致。Finnhub复用已经存在的SG客户端，其publisher池仍与Google分离，没有新增客户端/常驻进程。Canary RSS 200/100条/2.263秒，ANS RSS 200/50条/0.903秒，也覆盖后备/并行调用路径。

**实施取舍：**仅将Canary、ANS、CT三tag、NIST两入口、Shephard两入口、Finnhub固定至该SG出口；保留原覆盖、POST/GET语义、HTTP/RSS并行/后备和所有周期/槽位/重试上限。Taiho生产已持续正常、有限直连三次均200，不做无证据修改。没有改Clash全局选择、SSH/RDP或其他源出口。

同类路径还验证了报告已点名的RKLB Updates：原stdlib同URL13条耗时4.280秒，SG既有curl路由同13条为0.324/0.123秒，首条URL一致；原生IrBodyReader完成FULL/5654字符/1.300秒。该端点通过既有http_route参数固定至SG，属于**原stdlib切入既有curl路由**，并非声称只改变网络、不改变传输。入口/解析器/内容范围和IR两秒周期不变；旧冻结任务继续遵守原配方，不全量重放历史新闻。首版探针误将parse_listing返回的(rows,next_url)当成rows，六条AttributeError不作业务验收，以上修正探针的真实结果单独保存。

路由与失败证据修正：241项行业回归通过；IR检查45通过/3项旧fixture失败，修正已退役RSS的历史fixture显式准备及SNOW既有新配方预期后，三项定向复验通过。没有让生产重新启用退役RSS。发布前Collector八个相关模块的上个提交基线与实际镜像源码一致；只叠加本批明确差异。

逐角色基线核对还发现：Bus/Initialization/O4的rss_http_race与Collector存在既有IR高频轮询节奏差异，不能借ANS一行路由变更把Collector的30秒RSS抑制策略带入历史角色。因此该文件只发布Collector；其他三角色通过EnergyCatalog使用新SG RSS路由，保留其原race模块。其他七模块四角色基线相同。该取舍保护已有历史采集语义，不以整文件覆盖掩盖差异。

### 固定路径发布与正式窗口

be64cd198经现有组件Owner于UTC15:06:34–15:07:26发布Collector/Bus/Initialization/O4，均restart0、OOM=false；初始化与O4发布前均无在途任务。RKLB通过现有配置Owner只改自身路由/端点revision，IR source version21→22。SNOW既有路由、所有轮询间隔、槽位和其他绑定保留。正式窗口为UTC15:09–15:19（北京时间23:09–23:19），按完成时间严格截止，边界未完成单列，详见下文生成表。

## 第四阶段：正常访问与业务采集分别验收

### FT BODY

- 本轮兼容login:close虽返回closed=true并关闭诊断页/释放Profile锁，治理维护台账仍遗留本轮OPEN LOGIN。核对控制token与创建时间确认是本轮会话，再通过现有Maintenance CLOSE_LOGIN Owner正确收尾；没有动用户原来的页面。后续操作使用Owner，不以接口closed布尔值代替完整维护状态。
- Owner正常验证Q&A文章2108c8f9…取得FULL并标记auth VALID、route_ready。随后正式SharedContentExtractor body_v2.2读取其他三篇真实文章，第一篇收到真实403/challenge，后两篇因风险准入未再发网。因此单篇正常页FULL没有达到自动BODY验收。
- 对第一篇失败的Bitcoin付费文章做同URL正常验证，得到ENTITLEMENT_MISSING/subscription_required。该结果只证明当前ft-1 Profile对该稿没有通过授权，**不能推出用户的FT订阅本身失效**，也不能把公开/不同文章可读泛化为付费覆盖已恢复。
- FT使用public_identity按需释放；目前证据不足以将同URL付费权限失败唯一归因于浏览器释放策略，没有为猜测而常驻新Chrome、重建Profile或复制Cookie。
- 随后为用户准备现有ft-1的正常LOGIN维护窗口，session maintenance_7f4fb3a52cea454ab041df634054c42e；用户确认已登录且该付费稿全文可读。维护Owner于UTC16:03:27记录complete_article/VALID并正常关闭该本轮会话，早于控制服务切换，不能把之后无OPEN页误判为切换丢失原页。
- 新控制服务发布后正式body_v2.2对同一Bitcoin稿、Leeds稿、Johannesburg稿全部200/FULL，分别5161/3621/3968字符，实际耗时13.805/13.497/16.932秒，三次不同Chrome实例、均shared=false。**FT当前业务BODY已恢复，且真实冷启动后登录态仍可用**；不需要因猜测延长成always_on，也不以Q&A的FULL替代付费验收。之后再次Challenge的长期无人值守恢复尚未跨周期验收。

### S&P Metals & Mining

生产公开搜索token：直连403、既有SG出口403；真实生产spglobal_energy-1 Profile访问筛选列表与token也均403/Access Denied。不是代理连接不可达或有效200解析误报。该身份没有现成crawler recipe，HTTP搜索仍未打通；没有用一个正常网页框架/200当成完整News+Infographic覆盖。

本轮不将其改成仅5条News的RSS，也不新增Profile/常驻Chrome。仍需能正常访问的生产会话/网络或官方授权接口，并分别验证完整覆盖与正文；现状态保留失败。证据：sp-public-token-control.json、sp-existing-profile-probe.json。

### Bloomberg及Newswire遗漏交叉检查

- 列表当前间歇有效、间歇真实bloomberg_latest_http_403，不是全部停摆，也不是Age能证明首发迟到。真实原Profile有一次200，但正文仅render_required、0有效字符；正常页面200不等于订阅FULL。
- 原恢复任务仍automation_active=true，BACKOFF，attempt_count92、automatic_verification_stalled；一次既有PRIMARY BODY激活被recovery_pending正确拒绝，未强行READY或绕开恢复锁。保留原Chrome/Profile/Challenge页，现场核实原target 9D3AD…仍在同一Native实例、没有OPEN人工会话；不以释放/重建原页制造恢复。
- 最终源码交叉检查发现Latest/Realtime各自仍有Age>60/45秒及cache.error硬门槛，前面的P0共享函数修改遗漏了独立调用方。新版共享诊断已不再产出旧validation/error字段，故这些门槛目前基本不可达；仍完整移除，防止旧结构/其他调用路径恢复后再次成为硬失败。
- 针对两条路径补Age90/86400秒，以及旧validation+cache.error诊断形状的有效200回归；真实403/429、Challenge、非法身份、分页/空头异常继续失败。109项相关检查通过；不设计新缓存、重试或防漏扫描。

FT当前正文已恢复；S&P、Bloomberg的完整业务覆盖/全文仍未通过。三者都不能仅以单页绿灯宣称长期稳定。Bloomberg Age补齐的发布/自然验证收据在最终状态中单列。

### FT维护页丢失的独立本地根因

同URL维护验证未通过时，Owner报告session_closed=false，但紧接着Supervisor显示原浏览器已经不存在，之后CLOSE_LOGIN只能按original_page_lost收尾。代码确认：verify_scope_session走既有probe_recovery，已携带_maintenance_canary；WorkerRuntime却将public_identity普通业务的publisher_work_complete立即停机也作用于该验证，连同人工原页一起停止。**这是本地生命周期错误，与付费稿是否有权限是两件事。**

局部修复仅让维护canary免于普通请求的立即停机，由既有维护Owner和生命周期收尾；普通采集仍立即释放，不改FT为always_on、不加新Profile/服务/查询。成功、403、执行超时均覆盖；容量正常归还、Newsfile原暖正文例外保留。46项相关检查通过，发布前worker_runtime与生产基线字节一致。已记录FT待人工登录页、Bloomberg原Challenge页的Native实例/target均在现场，为窄发布前后保留证明；不会用该修复宣称付费正文已恢复。

该单文件Site Access补丁52299efdf已窄发布；Bloomberg原Chrome实例与target切换后仍完全相同、PRESENT；FT用户本轮会话在发布前已正常完成关闭。Controller停机只detach，不持有原生Chrome退出权，Supervisor未重启。FT付费恢复结论依据的是随后三次真实业务FULL，不是该生命周期补丁或页面存在本身。

### 限流时钟最后校正

最终检查确认Technology/Quantum的Retry-After仍使用调度时间，排队和传输会吃掉等待期；改成收到响应时的UTC时间，保持既有60秒缺省及显式更长Retry-After。慢12秒收到429、要求120秒时，调度后125秒仍不得再请求。47项相关检查通过，正常周期和资源预算不变，单模块发布。

## 正式十分钟逐源指标（UTC15:09–15:19）

计数为ticker/unit回执，共享分发的19条不是19次独立网络请求；截止后完成者单列为边界在途，不计失败。实际刷新按每ticker/unit有效列表的实际接收时间相邻间隔计算；不是只读配置周期。

|源|有效回执|失败回执|边界在途|实际刷新均值/P95（秒）|
|---|---:|---:|---:|---|
|canary_media|60|0|0|20.002/20.410|
|ans_nuclear_newswire|30|0|0|19.992/20.651|
|cointelegraph_crypto|90|0|0|20.003/20.261|
|nist_news|120|0|0|20.003/20.317|
|finnhub_company_news|379|0|1|30.002/30.318|
|shephard_uncrewed|30|0|0|20.008/20.406|
|taiho_press_releases|30|0|0|20.004/20.256|
|corporate_ir_press_releases|7454|0|9|1.927/4.992|
|investing_ticker_news|298|0|2|29.994/30.747|
|financial_times_massive|570|0|0|20.006/20.410|
|prnewswire_massive|380|0|0|30.004/33.311|
|businesswire_massive|361|19|0|31.589/60.871|
|globenewswire_massive|760|0|0|30.059/37.361|
|access_newswire_massive|380|0|0|30.031/30.862|
|tmx_newsfile_massive|380|0|0|30.010/30.331|
|google_news_search_rss|465|14|1|21.866/20.492|
|quantum_zeitgeist|50|0|0|60.038/61.996|
|ibkr_news|564|3|0|19.916/22.056|
|investorshub_ticker_news|296|1|3|30.122/34.207|
|doe_critical_minerals|90|0|0|20.012/20.809|
|barrons_ticker_news|447|0|3|20.001/20.804|

重点行业入口全部无失败；IR24入口无失败，SNOW刷新均值1.999659秒/P95 2.271616秒，RKLB Updates 2.000050秒/P95 2.274996秒。IR跨不同入口合并的P95约4.992秒受原有不同周期影响，不等同于SNOW/RKLB回退。BW19条失败实际是一轮共享网络超时，随后恢复；Google14个真实429按既有冷却恢复，IBKR3次SDK请求超时、IHub1次准入排队仍如实计入。Quantum窗口内无失败，但统计之后又有一次限流状态，不能以窗口无失败宣称永不429。

### 自然新文章的BODY与实时首发

以下按首次建文章台账的owner源分组；跨源同URL合并后不重复算BODY。初次BODY只计实际有请求/结果时间的样本；Feed自带全文没有虚构0秒请求。首发端到端仅计已PUBLISHED、realtime、非bootstrap、时间EXACT且发现距标注发布不超过30分钟的稿；未发布、日期级、权限阻塞或无新稿都不是0秒。样本稀少，不用小样本P95承诺长期SLO。

|源|新文章/当前结果|首次BODY均值/P95秒（n）|BODY启动前均值/P95秒|实时首发端到端均值/P95秒（n）|发现→Bus均值/P95秒|
|---|---|---|---|---|---|
|prnewswire_massive|8; FULL:8|0.392/0.706 (8)|2.299/4.276|NA/NA (0)|NA/NA|
|globenewswire_massive|16; FULL:16|NA/NA (0)|NA/NA|NA/NA (0)|NA/NA|
|x_official_posts|1; NOT_APPLICABLE:1|NA/NA (0)|NA/NA|6.238/6.238 (1)|1.028/1.028|
|tomshardware_rss|1; FULL:1|1.189/1.189 (1)|1.182/1.182|NA/NA (0)|NA/NA|
|businesswire_massive|14; FULL:11, PARTIAL:3|1.326/2.628 (14)|1.608/4.160|NA/NA (0)|NA/NA|
|dcd_infrastructure_rss|2; FULL:2|0.719/0.898 (2)|2.371/2.818|108.023/164.828 (2)|3.431/4.110|
|google_news_search_rss|8; SHORT_FULL:1, NOT_APPLICABLE:2, FULL:3, UNAVAILABLE:2|3.293/10.272 (4)|2.356/3.446|341.369/635.318 (4)|6.969/13.979|
|investing_ticker_news|3; FULL:3|4.089/4.548 (3)|4.020/7.463|103.301/218.586 (3)|8.429/12.310|
|yahoo_finance_news|6; FULL:5, UNAVAILABLE:1|2.592/11.930 (6)|1.179/1.857|539.363/539.363 (1)|4.200/13.258|
|bloomberg_massive|2; UNAVAILABLE:2|NA/NA (0)|NA/NA|NA/NA (0)|NA/NA|
|thedefiant_fintech_regulation|1; UNAVAILABLE:1|0.890/0.890 (1)|1.948/1.948|NA/NA (0)|NA/NA|
|tmx_newsfile_massive|1; FULL:1|9.243/9.243 (1)|4.920/4.920|44.305/44.305 (1)|14.661/14.661|
|theblock_crypto|1; FULL:1|0.469/0.469 (1)|1.468/1.468|18.094/18.094 (1)|2.289/2.289|
|crn_cloud_security_datacenter|1; FULL:1|0.465/0.465 (1)|1.532/1.532|NA/NA (0)|NA/NA|

该窗口Investing自然3篇均FULL，首次BODY均值4.089秒/P95 4.548秒，发现→Bus均值8.429秒/P95 12.310秒；发布者标注→Bus均值103.301秒/P95 218.586秒，不能拿30秒列表覆盖替代首发端到端已达标。此处未建立网页首次可见时间对照，不能把差值全部归给本站轮询或全部归给上游。IR、FT及多数修复行业源没有满足条件的自然新稿，实时端到端NA；SNOW/RKLB的FULL是真实canary，未重放旧稿来制造自然样本。

以上读取有first_seen_at索引和1000文章上限，本次未截断、没有触发重采集/Case发布或模型调用。完整时间戳与样本计数见同目录两个ten-minute JSON。
