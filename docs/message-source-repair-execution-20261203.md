# 消息源分批修复执行记录

2026-12-03，北京时间。进行中，尚未全部完成。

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
- 已为用户准备现有ft-1的正常LOGIN维护窗口，session maintenance_7f4fb3a52cea454ab041df634054c42e，并请求用户在该Profile登录、确认该付费稿全文可读；等待回复期间保留该人工页。后续以这篇真实失败稿及另外几篇的正式BODY成功作为验收，不以Q&A的FULL替代。此处是当前必要的人工权限步骤，不是再次询问自动采集许可。

### S&P Metals & Mining

生产公开搜索token：直连403、既有SG出口403；真实生产spglobal_energy-1 Profile访问筛选列表与token也均403/Access Denied。不是代理连接不可达或有效200解析误报。该身份没有现成crawler recipe，HTTP搜索仍未打通；没有用一个正常网页框架/200当成完整News+Infographic覆盖。

本轮不将其改成仅5条News的RSS，也不新增Profile/常驻Chrome。仍需能正常访问的生产会话/网络或官方授权接口，并分别验证完整覆盖与正文；现状态保留失败。证据：sp-public-token-control.json、sp-existing-profile-probe.json。

### Bloomberg及Newswire遗漏交叉检查

- 列表当前间歇有效、间歇真实bloomberg_latest_http_403，不是全部停摆，也不是Age能证明首发迟到。真实原Profile有一次200，但正文仅render_required、0有效字符；正常页面200不等于订阅FULL。
- 原恢复任务仍automation_active=true，BACKOFF，attempt_count92、automatic_verification_stalled；一次既有PRIMARY BODY激活被recovery_pending正确拒绝，未强行READY或绕开恢复锁。保留原Chrome/Profile/Challenge页，现场核实原target 9D3AD…仍在同一Native实例、没有OPEN人工会话；不以释放/重建原页制造恢复。
- 最终源码交叉检查发现Latest/Realtime各自仍有Age>60/45秒及cache.error硬门槛，前面的P0共享函数修改遗漏了独立调用方。新版共享诊断已不再产出旧validation/error字段，故这些门槛目前基本不可达；仍完整移除，防止旧结构/其他调用路径恢复后再次成为硬失败。
- 针对两条路径补Age90/86400秒，以及旧validation+cache.error诊断形状的有效200回归；真实403/429、Challenge、非法身份、分页/空头异常继续失败。109项相关检查通过；不设计新缓存、重试或防漏扫描。

FT、S&P、Bloomberg尚不能宣称长期稳定全文可采。Bloomberg Age补齐的发布/自然验证收据在最终状态中单列。
