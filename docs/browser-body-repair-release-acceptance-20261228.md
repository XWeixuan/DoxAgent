# 浏览器正文抓取修复、发布与验收

2026-12-28，北京时间。最终代码发布提交 068adc36dd2f8f0bb688f35fdd7c9d7b9cad7c95，包含首轮 f67b592b3 的修复。

本轮根据[专项调查](chrome-body-latency-investigation-20261227.md)处理续租、Investing、Newsfile、PR Newswire 和 Barron’s。采取生产现有镜像上的窄覆盖，复用当前租约、页面池、调度器、认证证明和 Release Owner。验收结论与限制见下文的实际记录。

## 实现

|问题|修改及实际边界|
|---|---|
|正文 Worker 续租|生产仍缺 renew 的 fetch_round 形参，而同镜像的心跳调用已传入。主线已有正确实现，本次仅把 renew 方法覆盖进正文 Worker，保留生产该文件其余发现、去重和内容处理代码。续租继续按当前 claim_token、FETCHING 状态更新，并以 max 保留执行预算与轮次。Site、Collector、Bus、初始化等镜像没有整体回退到本地旧版本。|
|Investing 模板污染|候选限定为 article、article-content、articleBody 容器，另支持标题一致且含正文段落的语义 article。取消全页通用提取兜底，JSON-LD 正文必须匹配页面主标题，明确存在 article-paywall 且无正文容器时按权限受限结束。完整的短稿、常规稿、同标题 JSON-LD 和已授权正文仍走原质量门禁。|
|Investing 等待|原生 DOM 观察和下游现在共享候选边界与明确权限判定。已识别付费页可以直接结束，不再把页脚模板当全文。保留真正未就绪页面、挑战、跨域和完整性等待。没有统一缩短 12 秒预算。|
|Newsfile|BODY 在 200/202 后由现有就绪循环读取文档，处理导航替换。202 检查页即使看起来是普通短页面，也必须等到观察到新 200 才可就绪。复用已通过质量校验的 HTML，避免最终再次 page.content 撞上后续导航。PR Newswire 和 Newsfile 均要求实际发布正文容器，拒绝导航空壳的通用全文误判。保留挑战处理，未绕过 AWS 验证或阻断资源。|
|页面生命周期|淘汰失效或无法解冻的最新空闲页后，继续尝试同池其他匹配页，避免有可用页仍冷建。保持身份版本、出口、站点、策略版本匹配、互斥借用、冻结和有界回收。|
|PR Newswire|同文绝对地址的 Continue Reading 只有在锚点真实位于当前发布正文中才视为滚动入口，外部链接与缺失目标仍需后续处理。把已验证的 BODY 页纳入现有有界池，与 Newsfile/Barron’s 同样冻结复用。没有增加浏览器数量或并发。修复 AdmissionDeferred 是 TimeoutError 子类而被外层重新包装为固定 1 秒的问题，保留真正的 retry_after，按已知节奏最多返回 5 秒。未按估计页面时长额外延后任务。|
|Barron’s|专用可见段落模板直接使用原有可见性和连续稳定快照判定，省去前置通用正文就绪扫描。仍先检查原文档的访问拒绝，避免快照掩盖挑战。挑战恢复在同会话已有 VALID 订阅证据时，单篇 ENTITLEMENT_MISSING 不再摧毁全站认证，登录失效与会话更换仍须重新验证。认证探测补充实际订阅正文证明。|

续租发布还检查了同一正文 Worker 承载的技术源、IR 等路径，它们共享 ContentEnrichmentHub 心跳，因此受同一接口修复保护。普通非 live_article 仍调用 renew_enrichment_claim，未改其接口。Bus 自身保留的 renew 不参与这次正文 Worker 的跨进程调用，本轮没有为此重启 Bus。

## 回归与产物检查

- 首轮 179 项针对性回归通过。涵盖新反例、Investing 原生观察、准入公平性、页面释放与冻结、Barron’s 可见付费 DOM、挑战恢复、正文质量、网络策略和真实 Chromium 多导航。见[58 项站点回归](evidence/browser-body-repair-20261228/site-final.xml)、[121 项正文与恢复回归](evidence/browser-body-repair-20261228/regression-clean.xml)。
- 第一轮真实 canary 进一步发现 PR Newswire 导航空壳误报 FULL、绝对同文锚点误报 expand_required。保留当轮失败和输出，修正后另做 99 项补充回归，均通过，见[补充回归](evidence/browser-body-repair-20261228/followup.xml)。新增 Investing 原生读取次数、耗时和正文首次通过时刻，字段写入既有计时字典，未新增日志表或逐轮正文存储。
- 新增真实 Chromium 回归分别取两篇不同文章，确认只创建一个页租约、第二次确实复用、内容未串稿。Newsfile 模拟 202 检查页由自身脚本导航到 200，再进入正文质量判定。PR Newswire 保持完整发布正文。测试覆盖失效页淘汰、同会话与跨会话认证、错误标题 JSON-LD、空付费占位、短完整稿和旧 claim 拒绝。
- 扩大检查中的两项 pipeline_freshness_delivery 监控词测试报 MASSIVE_TERMS_MISSING。在未修改的 c3ec7c45b 独立工作树，两项均复现同一失败。它们未记入 179 项通过，也未改监控词规则处理这个既有问题。
- 两个实际候选镜像均通过编译与逐文件哈希检查。隔离容器禁用网络、未挂生产数据，以真实抓取的文档检查候选质量。Newsfile 仍为 FULL、5,046 字符，PR Newswire 为 FULL、6,188 字符，Investing 模板页返回 subscription_required，无正文。
- 正文候选镜像实计时运行 21 秒，触发原有 20 秒心跳，实际调用该镜像的 LiveRepository.renew。数据库保存 spent_ms=6543、fetch_round=3，旧 claim_token 被拒绝。并未通过修改心跳周期掩盖问题。见[候选检查](evidence/browser-body-repair-20261228/candidate-check.json)与[复用的验收脚本](../scripts/ops/browser_body_candidate_check_20261228.py)。

## 认证恢复与发布

发布前对 dowjones-main 做原有 Profile 探测，真实订阅文章取得 FULL。以探测到的准确标题复验后，既有 Owner 将 Barron’s 站点认证恢复为 VALID、会话版本 14，原因 full_article_probe。未凭账号标志、公共文章或手工写状态授予订阅能力。见[脱敏认证回执](evidence/browser-body-repair-20261228/barrons-auth.json)。新代码进一步要求付费访问证据，阻止日后用公共全文错误认证订阅。

|角色|原镜像前缀|新镜像前缀|启动时间|
|---|---|---|---|
|Site Access|d17358289cf8 → 1b373416a464|453bf9ef27f1|17:11:18.498|
|Content Enrichment|bea95dade08c → 43b616155025|1d887bf3c130|17:11:54.940|

[发布入口](../scripts/ops/browser_body_release_20261228.py)固定核对原文件哈希，把本轮代码差异应用到实际运行字节。正文 Worker 仅移植 renew 方法。最终构建产物记录 8 个 Site 文件、3 个正文 Worker 文件，保留各角色其他生产差异。通过 canonical Release Owner 锁和组件状态切换，原 Owner 文件哈希保持不变。只重建和切换两角色，Bus、Collector、Executor 等的镜像及启动时间另行核验。

## 真实抓取与发布后观察

最终版本顺序执行 9 次已有文章 BODY 请求，全部经过正常 Site Access 身份和准入。8 篇可访问稿件取得 FULL，1 篇 Investing 付费占位返回 subscription_required。见[全部 canary 计时](evidence/browser-body-repair-20261228/canary.json)。

|站点/请求|总耗时秒|正文结果|字符数|响应完成后毫秒|取页毫秒|复用|原生观察|
|---|---|---|---|---|---|---|---|
|investing-pro|5.003|subscription_required|0|1313|307|0|2 次 / 1189ms|
|investing|11.325|FULL|1494|5578|616|0|3 次 / 5319ms|
|investing|6.489|FULL|3879|2580|650|0|2 次 / 2626ms|
|newsfile|9.633|FULL|5046|1181|3244|0|—|
|newsfile|3.799|FULL|5505|699|52|1|—|
|prnewswire|10.432|FULL|6188|1732|2735|0|—|
|prnewswire|3.855|FULL|15519|1245|170|1|—|
|barrons|11.212|FULL|6096|1014|3535|0|—|
|barrons|3.736|FULL|3397|1812|56|1|—|

两篇 Investing 合法正文首次通过原生判定的时刻分别为 5.319 和 2.626 秒，未耗到 12 秒上限。前一篇与首轮保留文本相比仅少了 597 字符的 ProPicks 推广区，新闻正文保留；后一篇 3,879 字符完全一致。当前时钟仍不能把 CDP 取文、解析、调度和源站内容出现逐项拆开，因此未把全部剩余时间归因于源站或固定轮询。

同一 Investing 付费页发布前总耗时 13.972 秒，响应结束至 Capture 为 11.962 秒；最终一次为 5.003 秒、1.313 秒，正确返回权限限制。Newsfile 同稿 11.042→9.633 秒，5,046 字符正文一致。PR Newswire 同稿冷态 7.619→10.432 秒，6,188 字符正文一致，**这次冷态没有提速**。两个阶段环境和负载不同，不能把单次差额当作严格因果收益。见[同稿比较](evidence/browser-body-repair-20261228/comparison.json)。

在连续不同文章的请求中，Newsfile 第二篇 3.799 秒、PR Newswire 第二篇 3.855 秒、Barron’s 第二篇 3.736 秒，均实际复用；取页分别 52、170、56 毫秒。对应冷态取页分别 3,244、2,735、3,535 毫秒。这证明真实路径复用生效，不是多次请求同一缓存正文。前后文章内容、状态链不同，尚不能据此宣布站点整体 P95 改善。

第一轮真实验收发现的两个 PR Newswire 问题均保留在[首轮结果](evidence/browser-body-repair-20261228/canary-initial.json)，最终规则对同一文档[离线重判](evidence/browser-body-repair-20261228/canary-initial-rejudged.json)后，空壳为不合格、已有完整锚点正文为 FULL；最终运行两篇均取得真实发布正文并复用页面。没有删除失败样本或仅挑绿色结果。

受控并发再取 3 篇不同 PR Newswire 发布稿，总耗时分别 2.934、5.220、6.175 秒，均 FULL。第一篇无延期，另两篇各经历一次约 2 秒的软准入延期后成功，三个请求实际复用，取页 8、17、11 毫秒。见[并发验收](evidence/browser-body-repair-20261228/burst.json)。这次经过真实仲裁器和重试时间；未向 Bus 注入任务，不能用这个 3 篇实验代替同强度历史突发的统计对照。

最终 Worker 启动至 17:18:56 观察 7.0 分钟，Site 健康、两角色 restart=0，源文件哈希和 Release Owner 的镜像账均匹配。续租参数异常、基础设施任务异常、孤立任务失败和续租存储告警计数均为 0。Bus、Collector、Executor 保持原镜像和启动时间。自然新增正文结果 5 条，均未带 browser trace，不能用它们声称新稿浏览器首抓 P95 已改善。自然高峰与多次心跳的持续生产任务尚未取得足量样本。见[运行记录](evidence/browser-body-repair-20261228/observation.json)和[产物封账](evidence/browser-body-repair-20261228/seal.json)。

切换和主动验收阶段观察到列表排队超时，必须纳入验收范围。按最终 Site 启动至 17:15 分层，Investing / InvestorsHub / Reuters 分别 24 / 21 / 5 次失败，均为 site_queue_timeout。17:15 后的同三站点全部成功、排队回落。未把每个超时认定为某一个锁，也未以恢复段替代过渡失败。没有在仍持续超时的状态下结束验收。原始逐条记录及窗口见[列表时钟](evidence/browser-body-repair-20261228/crawler-observations.csv)。

|阶段 / 站点|请求数|成功数|排队 P95 毫秒|执行 P95 毫秒|
|---|---:|---:|---:|---:|
|发布前 5 分钟 / investing|240|240|81.4|1880.65|
|发布前 5 分钟 / investorshub|234|234|22.35|3279.85|
|发布前 5 分钟 / reuters|113|113|12.0|1836.2|
|17:15 后稳定段 / investing|191|191|4.5|1360.0|
|17:15 后稳定段 / investorshub|188|188|6.0|3022.5|
|17:15 后稳定段 / reuters|91|91|4.0|1596.5|
|启动及主动验收过渡 / investing|147|123|8044.7|10792.4|
|启动及主动验收过渡 / investorshub|147|126|8005.8|9747.2|
|启动及主动验收过渡 / reuters|77|72|19999.2|14943.0|

前后窗口时长、冷暖状态与负载不同。稳定段未见持续列表退化，短窗结果仍不足以证明所有站点在高峰都没有回退。本次可以确认续租兼容、正文拒绝与完整稿保留、原生就绪提前通过、真实页面复用和有限并发准入生效。总体交易时效与站点 P95 的统计收益留待同负载自然数据复核，不把 canary 数值外推。



## 范围与限制

验收关注发现后的采集路径、正文有效性、页面复用和续租。没有额外生成 Case、意图或交易，也未更改交易配置、来源订阅、节奏上限、代理区域、正文预算、文章保留与失败口径。主动抓取通过既有 Site Access 身份、准入和来源规则顺序执行，使用已有文章；自然观察从正常运行记录读取。

单篇耗时会受稿件、站点状态、身份、启动预热和服务器负载影响。真实 canary 验证功能和具体时间，不代表总体 P95 已按相同幅度下降。正文质量修复会使原先模板误报 FULL 的稿件正确变成权限受限，不能把保住这类虚假成功率作为验收标准。完整性和站点长期稳定性仍需持续监控，未用短窗声称高峰、所有模板或全部来源永久通过。

本地证据不包含正文、完整 URL、认证令牌或代理地址。既有主工作区改动未纳入本次代码提交。
