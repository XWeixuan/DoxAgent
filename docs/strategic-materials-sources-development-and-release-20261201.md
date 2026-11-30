# 原材料、矿业与战略资源消息源开发与发布验收（2026-12-01）

## 范围与实现

本轮新增9个外部源，复用现有 Technology/Public Listing、共享 publisher HTTP、独立内部采集单元、去重、BODY、标准化与 Bus 流程，不新增服务。目标周期20秒，列表失败沿用原有逐单元退避，不阻塞同站其他单元。缓存头仅用于诊断，不按 Age 判失败，不把旧稿年龄当作首次发现延迟。

|外部源|实际入口与范围|抓取与正文|验收边界|
|---|---|---|---|
|中国商务部|2026年公告目录，只取该目录实际文章|固定代理 jp-standard-6，禁止直连回退；HTTP|本地可读真实目录；生产代理 TLS 失败，尚未打通|
|Department of War|Releases、Contracts两个内部单元|官方HTML，现有ArticleCS解析及HTTP全文|两个入口和FULL正文通过；既有RKLB/ONDS两旧源保持原订阅|
|DOE关键矿产|paragraph=838379指定collection，不抓推荐卡片|只读POST列表、HTTP全文|修复GET仅见11月10日、POST已见11月30日的真实内容差异|
|White House|Presidential Actions|官方HTML、HTTP全文|列表与FULL通过；保留原站精确时间；自然更新时效尚待样本|
|EXIM|News原站新闻行|只读POST列表、HTTP全文|列表及FULL通过；不因GET一小时缓存策略直接推断旧内容|
|SMM|Rare Earth=30、Antimony=323、Tungsten=324|前端实际使用的platform.metal.com新闻API，三个内部单元；公开全文API，受保护内容交给可登录Site Access|公开长文与两篇NewsFlash通过；付费正文尚未获登录验收|
|S&P Global Energy|前端搜索API，限定Energy、News/Infographic、英语、Metals & Mining|公开搜索token仅内存缓存，新闻列表不缓存；403明确失败|本机正常Chrome筛选可见20条；生产HTTP及真实持久Chrome均403，尚未打通，不循环启动Chrome刷失败|
|MINING.COM|正式站Critical Minerals taxonomy 193542|REST元数据与官方栏目RSS两个并行单元，统一去重；HTTP全文|redesign子域为旧快照；正式站REST较新但漏/web/转载，RSS补覆盖；不采用旧站平替|
|DLA|Strategic Materials表格公告，仅UAMY|固定US代理HTTP、完整PDF解析|37条列表和PDF正文通过|

NIST沿用原 `nist_news` 身份，升级News+CHIPS两个HTTP列表，改为By Ticker，仅IONQ/USAR。模板里的12:00Z属于日历占位，保存为DATE。CHIPS短网页关联官方PDF时读取完整PDF，不将介绍摘要冒充全文；Diraq样本PDF确为一页、551字元，整合后694字元FULL。

USAR、UAMY、ALM加入既有公司IR聚合，20秒、独立owner endpoint。USAR迁移初始化旧RSS为NIR HTML只读POST；UAMY仅取press-release卡片和正式PDF，排除演示材料；ALM取原生WP元数据并保留请求页面All筛选包含的Newsletter/Insights等类别。保留现网usantimony旧解析，兼容冻结的历史BODY任务。

源卡片录入范围、实际方法与入口；DLA注明UAMY专用，NIST注明IONQ/USAR专用。通用行业源绑定三Ticker，DLA仅UAMY，NIST仅IONQ/USAR。全局源按现有GLOBAL分类绑定，排除测试隔离源；UAMY排除Reuters。没有额外绑定旧行业源。

## 监测词

用户提供四份文件，均通过模型和正则校验。按生产当前revision应用，不直接使用文件的0覆盖并发更新；保留原始输入SHA256、应用版本、应用前私有备份。

- USAR：英文/简中、X账号，最终revision 4；按用户后续明确选择，将文件英文L2同时用于Massive。
- UAMY：英文/简中、X账号，最终revision 3；文件英文L2同时用于Massive。
- ALM：英文/简中、X账号，最终revision 2；文件英文L2同时用于Massive，六个Massive正式绑定已启用。
- SECZ：英文、X账号与文件中的英文Massive规则，revision 2→3；其既有28个订阅保留。

用户输入文件不修改、不提交代码库；应用时调整expected_revision，并按用户授权复制英文L2到三份空缺的Massive字段。无新建ticker、无重启初始化研究、无更改其他ticker词表。

## 测试证据

18个内部入口的只读真实采集/BODY canary：16个入口成功，16个抽样正文FULL/SHORT_FULL；商务部和S&P失败。SMM NewsFlash的profile是原站完整短讯，仅在官方type=94且公开可见时使用；普通文章摘要与登录隐藏内容绝不据此标为FULL。

自动回归共201个不同测试通过（原151项及新增词表/正文精度测试2项、IR相关48项），Ruff E9/F通过。两个已退役newswire_rss迁移旧测试在未改动的主干即不再适用，本轮IR回归明确排除这两项，未宣称全库测试通过。测试覆盖栏目过滤、DATE/EXACT、原生矿种ID、REST/RSS转载覆盖、IR owner隔离、附件失败不标FULL、监测词版本与订阅幂等。

原站列表存量稿件的发布时间不等于本系统首次发现时刻：初次建基线不倒灌旧稿，不用17:00旧稿21:00首测的差值声称实时延迟。白宫、ALM等网站缓存是否在新稿发布时及时失效，以及各源publish→first discovery→Bus的自然样本分布，仍需运行积累。仅DATE的来源不能计算精确秒级发布时间延迟。本轮未将HTTP执行速度替代业务验收。

## 发布与运行记录

代码commit `1acaa0f88a3a16409b0e315dc46b5330d5a02dd1` 已推送origin/main，并发布六个角色。六个候选镜像均通过禁网导入（112源、25 IR渠道），逐角色25个文件SHA256已由发布owner核验。22:01:57 UTC完成订阅：USAR 28、UAMY 27、ALM 27，全部启用；SECZ既有28项保持启用。IONQ/NIST与UAMY/DLA归属断言检查通过。生产持续轮询记录见下文。发布使用既有locked release owner，在各角色当前镜像上叠加明确文件；不整体覆盖工作区或镜像。保留已发布的Fierce容量/超时修复、Workday固定出口和usantimony PDF能力。需同步API、Collector、Bus、BODY、Initialization、O4，因为这些角色均读取新增IR schema/源注册；Chrome/Site Access服务不重建。

## 未通过项目

1. 商务部：生产必须经代理，已测现有固定代理与单独临时香港路径仍TLS失败。临时监听已撤回，其他节点与出口不变；没有偷偷直连。
2. S&P：生产浏览器attempt记录status403，不能将外层EGRESS_UNAVAILABLE误当作纯连接故障；正常本机浏览器成功不能证明生产已可用。需后续可正常授权访问的生产网络/会话；本轮不引入反检测框架。
3. SMM付费全文：公共API路径通过；已注册持久身份smm-1且浏览器BODY要求认证，需用户通过现有Site登录维护完成登录后再验收受保护内容。
4. 自然新消息真实时延尚未有充分样本；以上三项与时效边界均不计为成功。

NIST正文写回精度补正：通用BODY会将publisher_published_at升级为EXACT，因此对NIST的DATE消息抑制模板12:00Z时间，保留FULL正文与day精度；新增回归通过。仅向执行正文的BODY、Initialization、O4推广该单模块，不重复切换Collector/API/Bus。

## 最终生产观察（北京时间12月1日06:01:57–06:13:40）

观察11分43秒，核验含三新Ticker及IONQ的既有NIST/IR对照。992次面向Ticker的成功采集回执，对应530个不同的成功物理列表请求；这些是轮询次数，不是新闻条数。四个Ticker无禁用或缺失绑定，词表版本为USAR4/UAMY3/ALM2/SECZ3。另逐一读回确认三份英文L2与massive_l2.en完全相等。NIST/DLA的订阅归属断言通过。

生产实际代码再次canary：18入口中16个非空成功；14个FULL、2个SHORT_FULL正文结果（按入口抽样，MINING两个入口首稿相同，不冒充16篇独立文章）。两项失败仍为商务部TLS、S&P403。正常入口连续恢复并推进；EXIM有一次物理轮询网络超时（两次有界请求尝试均未收到响应），随后自动恢复，最终23次成功/1次失败，没有另加重试层。升级初期NIST/IR的CONFIGURATION_CHANGED延期随后恢复。未把这些失败算作成功。

|来源|相邻列表实际接收间隔中位数（秒）|P95（秒）|
|---|---:|---:|
|DoD组合|26.567|33.566|
|DOE关键矿产|26.66|34.31|
|White House|25.597|39.326|
|EXIM|27.116|33.457|
|SMM三矿种|25.993|34.34|
|MINING HTTP/RSS|26.662|33.932|
|DLA|26.081|34.209|
|NIST News/CHIPS|26.658|34.4|
|IR（三新Ticker及IONQ）|26.469|34.49|

20秒是配置目标，当前正常源实际间隔约26秒，严格20秒节拍尚未完全达标。EXIM单次超时产生最大75.474秒间隔。实际传输抽样：SMM请求0.136秒，但派发到发送前15.322秒；DoD请求0.032秒、发送前13.739秒；IR请求0.675秒、发送前16.777秒。证据定位到请求发送前的等待，不是网页下载或正文串行阻塞；共享HTTP/源级准入的具体各桶占比本轮未在线插桩，未据此贸然扩大公共资源预算。没有把该间隔或HTTP耗时当作文章发布到发现的延迟。

本观察窗中相关来源新稿入Bus为0，不能计算publish→first discovery→Bus的真实新稿分布，真实时效SLO明确尚未通过验收。历史/首次基线没有作为新稿样本倒灌。

NIST正文精度补正代码 `5394af17f3873872cc7b16cf20d4dea1e343d96f` 已发布BODY/Initialization/O4单模块；Collector/API/Bus继续运行基础源发布。最终六角色逐角色25文件SHA256全部相符，restart_count均0；API和Collector健康检查通过，其余四角色未定义Docker Health，不将null写成healthy。全程没有重建Site Access/Chrome服务。

最终结论：7个新增源、NIST升级和三IR通道已具备实际采集与正文能力，全部批准订阅和词表已落库。商务部、S&P为持续访问阻塞，SMM受保护全文待真实登录，严格20秒节拍与真实新稿时延仍保留上述验收边界。

证据：[生产轮询与订阅](validation/strategic-materials-20261201/materials-verification-final.json)、[部署文件核验](validation/strategic-materials-20261201/materials-final-release-check.json)、[生产真实BODY抽样](validation/strategic-materials-20261201/materials-production-canary.jsonl)、[词表输入与版本](validation/strategic-materials-20261201/materials-terms-final.json)。
