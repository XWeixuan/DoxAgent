# 列表早停排查与 Barron’s PRESS RELEASES 修复

日期：2026-12-01，北京时间。本文承接 [修复前分析](newswire-pagination-early-stop-note.md)，以当前生产代码、110个正式消息源定义及网站原生响应为依据。

## 列表早停：实际改动

|路径|原问题|修复|
|---|---|---|
|BusinessWire、PR Newswire、GlobeNewswire、ACCESS 的共享 HTTP 列表|当前页只要出现一个历史URL就结束翻页|本页全部URL都已知时才因重合结束；新旧混合页继续下一页|
|Bloomberg Latest HTTP JSON|当前页任意一个ID见过就结束翻页|本页全部ID都已知时才因重合结束|
|CTEE 半导体|页内一条过旧稿即可使整页标为到达时间下界|整页可解析稿件均早于原下界才结束；原有DATE一天宽限保留|

保留已有的最大页数、网络时限、30分钟采集窗口、整页时间边界、短页结束、304基线、去重与RSS失败兜底。未新增重叠扫描、RSS缺项核对、防漏校验、全量回溯或覆盖率阻塞。整页已知仍是低成本停止启发式，不能推导为任意重排/迟补情况下100%召回。

文档中的Summit约21分钟延迟仍缺历史逐页响应，不能据此次代码修复反推其单一根因。

## 全部消息源的排查范围

生产ReadStore有110个正式启用的SourceDefinition，使用22种adapter_ref，没有额外file:动态适配器。排查了对应采集模块中的分页循环、break/return条件、seen/known/old/anchor逻辑，以及浏览器中的原生抓取逻辑。

|适配器范围|源数量|结论|
|---|---:|---|
|Newswire Massive|6|其中上述4家共用的HTTP分页及Bloomberg Latest已修；Newsfile为既有RSS路径|
|CTEE|1|已修单条旧稿触发结束|
|Technology Public|41|既有原生列表/API、逐endpoint及限页获取，未发现任意历史URL命中即停止分页|
|Defense Public|18|含Calcalist搜索游标；seen用于delta，游标决定tail_pending|
|Energy Public|16|既有feed/API/endpoint路径，未发现该类跨页早停|
|site:auto|6|含Barron’s、InvestorsHub、Investing、DIGITIMES及TrendForce；Barron’s补第三频道，其他未发现该类跨页早停|
|Corporate IR|1|普通HEAD先读取整个列表再比较条目；专用断档恢复的锚点是既有恢复区间边界，本轮保留，不改成强求所有旧锚点都出现|
|通用RSS及专属RSS|12|7个通用RSS定义及DIGITIMES Taiwan、ETNews、HuggingNews、TheElec、Tom’s；读取返回列表后逐条去重|
|Benzinga、Finnhub、Google News、IBKR、Reuters、SEC EDGAR、TheFly、X、Yahoo|9|原有API批次、供应商游标、固定列表或流；未发现用任意已知URL终止后续分页|

这是对当前全部注册源代码路径的定向排查，不是对各网站所有潜在召回问题的扩展开发。IR最初考虑的“集齐全部旧锚点”方案已撤回；旧稿删除时可能放大历史扫描，不符合本轮轻量边界。

## Barron’s PRESS RELEASES

修复前只存在HEAD/Barrons和OTHER_HEAD/BarronsDowJonesNetwork。已增加同一消息源内的PRESS_HEAD/BarronsPressReleases，复用原来的轮询周期、HTTP优先和Chrome fallback、身份及BODY流水线。

原站实际验证：

- [ALM原生BarronsPressReleases响应](https://www.barrons.com/market-data/api/news?channel=BarronsPressReleases&chartingSymbol=stock%2F%2F%2Falm&pageNumber=0&count=40)返回23条，包含截图中的2026年第三季度财报及相关公告，链接为`https://www.barrons.com/press-release/...`，每条保留原始`timestampUtc`。
- `PressReleases`是另一个频道，只返回一条Dow Jones Newswires稿件，不等于截图标签。本次使用已验证的`BarronsPressReleases`。
- 列表解析新增`press_releases`分区和`/press-release/`路径；仍限定原有道琼斯发布者范围，其他频道的IBD排除保留。
- 已同步目录说明、入口及来源名称。现有绑定选择保留，UAMY已禁用的Barron’s绑定保持禁用。

### 正文等待问题

实际canary第一次约8秒返回subscription_required。现场HTML只有metadata，没有h1和article；加入现有wait_selector=h1后，同一URL返回SUCCESS，页面有35个原生段落。证据支持“过早读取尚未渲染的页面”，不能将这次失败视为订阅不足。

修复将`/press-release/`纳入已有Barron’s可见段落等待和解析：保留完整性、标题一致性、隐藏/裁切内容与订阅门槛，不读取隐藏正文。普通articles与press-release的实际Chromium测试均覆盖可见、hidden、clipped情况。

### HTTP冷却范围

初次上线的后续轮次暴露原有共享冷却：任意一个ticker/频道的HTTP失败会让整个Barron’s适配器60秒内跳过HTTP，导致其他频道进入浏览器队列。已将既有冷却限定为(ticker, acquisition_unit)，保持60秒时长及单次浏览器回退，无新增重试、出口或并发；一处失败不再改变其他ticker/频道的健康HTTP路径。

## 验证与部署

- 相关回归：107 passed、2 deselected；当次排除原有跨ticker浏览器锚点测试；随后单独运行Barron’s实际Chromium锚点用例，1 passed。Yahoo分支未作为本轮通过项。
- 定向用例10 passed，与上述集合部分重叠：四家Newswire混合页/同秒下一页、整页已知低成本结束、Bloomberg混合ID、CTEE旧稿混排、原生PRESS JSON、调度单元、HTTP频道和合法空页。
- 冷却范围及正文相关24 passed，覆盖一个ticker/频道失败不影响其他ticker/频道的HTTP路径；与上述测试有重叠。
- 原有Barron’s超时测试的旧15秒期望已同步为当前代码既有20秒默认；生产超时策略未因本轮测试而更改。
- 实现提交：`db63a726b3a62630afb4472b387765858a891181`；冷却范围补充：`5a614faaf6b6d7cf835e3a60269f1e7f6bd2072c`。发布分支：`codex/newswire-pagination-barrons-press-20261201`。
- 部署采用当时实际运行镜像的按角色overlay；Collector、Site Access、BODY、API各自仅替换必要文件。生产额外的SECZ源初始化分支已保留，Supervisor及原Chrome/Profile不重启。

## 线上验收回执

最后变更后自然观察：北京时间 **2026-12-01 05:25:06—05:28:25（198.8秒）**。

- Barron’s 现有14个启用ticker共42个必需单元，结束时全部成功，且各单元的成功时间均位于本次观察内。
- HEAD有效回执101次，OTHER_HEAD 102次，新增PRESS_HEAD 102次；本窗口Barron’s FAILED周期为0。这些是逻辑采集周期数，不等于全站新闻数量或去重后的物理请求数。
- 绑定选择、enabled与polling配置按ticker核对前后完全一致；UAMY保持禁用，已有ALM绑定自动获得PRESS_HEAD。
- 只读正文canary：同一ALM公告从subscription_required变为**FULL 16094字符，6.74秒**，方法`browser_barrons_article_paragraphs`。这是历史文章的正文能力验证，不冒充实时首发或新增业务投递。
- 初次部署后的短窗有36个Barron’s FAILED周期，随后确认并修复共享冷却。补充部署后的窗口未复发；这不构成长周期稳定性承诺。
- 四家Newswire当前列表成功；CTEE当前获得有效回执。Bloomberg仍有BLOOMBERG_LATEST_FAILED访问错误，本轮已修它的混合页早停代码，未扩展为Bloomberg访问治理。

源定义数保持110；代码已发布到上述分支，重要修改已追加根目录changelog。原人工页面与Supervisor保持，Supervisor仍连续运行13天。

证据：[冻结JSON](audits/pagination-barrons-20261201/)，含原始110源/22适配器清单、前后绑定、初次观察与冷却修复后观察、正文canary及实际镜像回执。原生PRESS列表fixture为[ALM原生响应](../tests/fixtures/barrons-press-releases.json)。未提交带登录现场的完整HTML或private配置备份。
