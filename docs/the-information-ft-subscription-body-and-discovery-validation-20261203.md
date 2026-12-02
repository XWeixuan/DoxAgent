# The Information / FT：订阅全文、正文质量与真实发现时效验收

**最新配置：2026-12-03 05:48，经用户明确授权，两源已正式启用，各绑定全部20个监测ticker，并加入新ticker默认模板。下文“关闭/零绑定”为此前验收阶段状态，启用回执见文末；FT正文稳定性未因此变为验收通过。**

日期：2026-12-03，北京时间。接续[初版报告](the-information-ft-massive-development-and-validation-20261202.md)。除证据原始 UTC / epoch 时间外，下文时间均为北京时间。

## 结论与当前状态

**正文接入及质量修复已上线，但两源整体业务验收尚未通过。** The Information 已用真实订阅 Chrome 读到长篇和 Briefing 全文；FT 先成功读取多篇订阅全文，后续自然新稿再次出现 Challenge，人工页面可读后独立自动业务探针仍未通过。不能将订阅 VALID、早期成功样本或 HTTP 200 当作持续正文能力。

发现侧暂定轻量主方案：TI 公共 Atom、FT 全站 News Feed RSS，20 秒一次全局轮询，BODY 按需复用现有持久 Chrome。目前没有证据支持将成本更高且不稳定的 Chrome 列表轮询设为主路径，也未发现 FT 需要五栏目常驻并行补漏。TI 官方订阅者全文 RSS 因认证访问未通过，仍不是已验收方案。

本轮自然新增只有三篇，发布→首次观察分别约 **24、35、92 秒**。网页对照有间隙，尚不能证明 RSS 与 Web 首次可见接近，也未完成正式发布→Bus 端到端验收。两个源保留已注册但关闭、零正式绑定状态，未向下游注入诊断新闻。

| 项目 | The Information | Financial Times |
|---|---|---|
| 真实订阅身份 | the_information-1，VALID | ft-1，VALID |
| 已证明的全文能力 | 长篇、Briefing；另含观察期间新稿 | 新闻、评论、Lex 等多个样本 |
| 最终自动 BODY 状态 | FULL | ACCESS_CHALLENGE |
| 持续稳定性 | 短期可用，长期样本不足 | 未通过，后期实际 403 及准入阻塞 |
| 正式启用 | 关闭，零绑定 | 关闭，零绑定 |

## 全文与质量修复

测试通过生产已安装的 SharedContentExtractor → Site Access → 持久 Chrome，使用用户已登录身份及固定既有出口。没有匿名临时 Profile 替代订阅测试、指纹伪造、账户/IP 轮换、Reader 回退或质量阈值放宽。

初始八篇全文成功：TI 两篇长文、两篇 Briefing，FT 四篇新闻/评论。随后六次真实请求也均 FULL，其中三篇为新增 URL。前两阶段共 **14 次成功请求、11 篇不同文章**，不能据此宣称后续稳定成功率为 100%。后续 TI 自然新稿又取得 6,515 字符 FULL；FT 后续新稿失败，见下一节。

初始泛用抽取虽读到文章，但 FT 混入分享、推荐、关注主题，TI 混入音频提示。通过现有站点 BODY 参数限定文章容器，未修改共享质量门槛：

```text
FT: body_xpath = //*[@id="article-body"]
TI: body_xpath = //*[contains(concat(" ",normalize-space(@class)," ")," clipperable-content ")]
```

对八份真实订阅 DOM 用相同质量门槛重提取，同时核对末段和正文段落：

| 样本 | 原字符数 | 修复后字符数 | DOM 中 ≥60 字符段落保留 |
|---|---:|---:|---:|
| TI Anthropic cryptography | 12,845 | 12,826 | 56/57，排除一段站内推广 |
| TI Terafab | 8,756 | 8,649 | 21/21 |
| TI Nvidia CEO Briefing | 2,672 | 2,653 | 8/8 |
| TI Buffett Briefing | 1,576 | 1,557 | 6/6 |
| FT MoD | 5,882 | 5,281 | 26/26 |
| FT Google scientist | 5,317 | 4,765 | 19/19 |
| FT Nobel | 4,126 | 2,860 | 13/13 |
| FT Buffett 评论 | 5,064 | 4,533 | 13/13 |

保留上述 162 段正文，另排除一段推广，所检查的末段保留，未再命中针对性的分享/主题/音频噪声标志。该指标不覆盖全部短段落、表格或未来模板，不能扩展为全站内容保证；TI newsletter 自带作者结语仍可能属于文章容器，不作激进删除。

应用参数后六次线上复测均 FULL，执行耗时 **8.25—13.86 秒**。这是 BODY 请求执行时间，不是发布→发现或生产排队→Bus 耗时。

## FT 人工全文与自动失败

后期 [FT 新稿](https://www.ft.com/content/01981c95-b3fb-4a54-b6c6-766730987c26) 自动访问实际为 301→403 / Challenge，Site Access 报 risk_combinations_exhausted，UNAVAILABLE、零字符，未将挑战页或预览冒充 FULL。该次约 9.78 秒，其中导航约 0.83 秒，不是下载完整正文单纯太慢。

随后另外两篇（含先前成功的 Google 文章）为 access_combinations_unavailable，attempts 为空。**这是本地准入阻塞，不是两次新的 FT HTTP 403。** 增加重试不能替代解决访问能力。

通过现有 Site Login Maintenance 打开失败文章后，用户确认“页面已显示全文”。这证明人工页面可读，不证明独立新目标也可用。正常 VERIFY_LOGIN 读取人工页后还使用独立业务 canary，其结果：Challenge CLEARED、authentication UNKNOWN、BODY/CRAWLER NOT_TESTED、reason challenge_required。没有强写 READY 或清空自动失败。

稍后读原人工目标时，目标已 LOST、相应 Chrome 实例不再运行，所有权检查正常拒绝。不能倒推用户先前没有看见全文。已通过正常 CLOSE_LOGIN 关闭过期维护会话，未登出网站、删除 Profile 或更换出口。最终 ft-1 为 AVAILABLE / VALID，BODY、CRAWLER 仍 ACCESS_CHALLENGE。

另一次正常 BROWSER_FETCH 候选请求被准入提前拒绝，未发站点请求，因此没有完成网站实测，不能判定该路线成功或被网站拒绝。

可以确认：订阅有效，人工原目标与独立自动访问表现不同，实际 403 后准入冷却影响后续 BODY。**尚未确认唯一原因是频率、出口、自动化特征还是会话/请求差异。** 本轮未据此添加固定等待、反检测或绕过准入。继续 FT 专项时应保留一个存活的正常人工目标，与同身份正常业务目标做同期、同文章网络/导航对照，避免比较过期人工页和后来请求；无需新服务，也不能将剩余工作简化为“再登录一次”。

## 真实发现时效

HTTP 对照窗 **00:13:08—00:32:56**，成功入口约 20 秒采样，失败入口约 120 秒。另用已登录 Chrome 读取正常网页，不以匿名 HTTP 403 替代真实浏览器结论。

| 入口 | 请求 / 成功解析 | 结果 |
|---|---:|---|
| TI 公共 Atom | 58 / 58 | 200，约 20 条，包含 Article 和 Briefing |
| FT News Feed RSS | 57 / 57 | 200，约 25 条 |
| FT Technology、Markets、World、Commodities RSS | 各 57 / 57 | 200 |
| FT Companies RSS | 10 / 0（修复前） | 均 200；一个 reports 合集导致解析失败，非请求失败 |
| TI subscriber、Latest、Briefings 匿名 HTTP | 各 10 / 0 | 403 |
| FT News Feed 匿名 HTML | 10 / 0 | 403 |

只有下列从缺席变为出现的三篇是自然新增；首轮 baseline 不算新增。

| 文章 | 发布者时间 | 同入口最后缺席 | 首次采集出现 | 发布→首次采集 |
|---|---|---|---|---:|
| FT Huang urges faster AI development | 00:14:02 | 00:14:16.279 | 00:14:36.990 | 34.99 秒 |
| FT ‘Pervert glasses’ | 00:26:45 | 00:27:55.843 | 00:28:16.815 | 91.81 秒 |
| TI Nvidia’s Desktop Chips | 00:30:47 | 00:30:49.996 | 00:31:10.903 | 23.90 秒 |

**这是发布者时间→RSS 实际观察时间，不是 RSS 比 Web 晚的时间。** 样本仅 TI 一篇、FT 两篇，不报告具有统计意义的 p95 或长期均值。

Chrome 第一阶段：FT 六次成功；TI 五次中四次成功、一次访问失败。FT Huang 在初始正常网页 00:14:11 缺席，00:19:27 后续快照已出现，中间网页观测不足；RSS 的 00:14:36 位于该区间，无法排先后。TI 新稿发布后缺少正常网页对照，无法算相对延迟。

FT 第二阶段为 RSS→Chrome→RSS 成对观察：RSS 31/31 成功；Chrome 16 次调用中五次成功、两次实际 403、九次未发送请求的准入拒绝。五个正常页面均有之前的新稿，但本阶段没有自然新增，不能重新算作浏览器先发现。该结果也不能证明常驻 Chrome 更及时、稳定。

因此不以缓存 Age、响应速度或 RSS published 单独确定最优路线。证据支持保留低成本 RSS 候选，**尚不支持宣布覆盖站内绝大部分新稿、接近 Web 首次可见或达到完整端到端目标**。

## FT 全站与栏目覆盖

Companies 失败原因：25 条中有 https://www.ft.com/reports/wealth（FT Wealth: December）专题目录。现仅将已确认的 /reports/ 合集记入 non_article_entries，继续输出文章；没有泛化吞掉全部非法条目。

上线后 **01:16:36—01:16:41** 再抓全站与五栏目，Companies 正常输出 24 篇、审计一条合集，其余各 25 篇。按全站最早文章发布时间对齐保留窗口：

| 栏目 | 同窗条目 | 全站覆盖 | 窗口以前旧条目 |
|---|---:|---:|---:|
| Technology | 8 | 8 | 17 |
| Companies | 12 | 12 | 12 |
| Markets | 3 | 3 | 22 |
| World | 17 | 17 | 8 |
| Commodities | 0 | 不适用 | 25 |

40 个栏目出现次数去重为 18 篇不同文章，均在全站 Feed；较旧条目不算漏抓，Commodities 的 0 也不是完整覆盖证据。单次快照不等于长期零遗漏，目前无依据增加五栏目常驻采集。

## TI 官方全文 RSS

公共 Atom 含长篇和 Briefing 已确认，但网页连续样本不足以计算全站召回率。匿名 subscriber_feed 403，已登录 Chrome 的正常导航与浏览器内请求也未取得该 Feed，Cookie 登录不能直接等同于 RSS HTTP 认证。

用户暂未提供私有 HTTP RSS 凭据文件，本轮不再索要、不提取浏览器保存密码。配置入口保留，但**官方 subscriber_feed 全文原生复用尚未真实验收**。公共长摘要不冒充 Native FULL，目前已证明的正文能力是订阅 Chrome。

## 去重与 Massive 分发

在一次性 SQLite 目录复用现有 Hub、LiveDelivery、最终测试隔离，不建独立服务。读取既有十 Ticker 的真实 Massive 正则、禁止 Decision Model，不增加生产正式绑定。

修复两个新源测试语义遗漏：现有框架在 test delivery 下需 massive_regex_enabled=True 才使用 Massive 专用规则。已在新源默认值、约束和幂等迁移明确启用。此前普通 L2 产生的阳性不算 Massive 验收。

最终正确回放：TI Nvidia Desktop 为 FULL、一次 BODY，十个真实专用规则均不匹配，十个 IRRELEVANT；FT Huang 为 UNAVAILABLE、一次 BODY，十个 NO_PUBLIC_BODY。重复两篇后 BODY 总调用仍为 2；最终待处理 0、测试发布 0、standard_messages 0、生产 Bus 写入 0，无 Decision Model。

回放使用真实采集时冻结 observed_at，未改 published；不是当前实时端到端测试。未为制造正样本改词或绕过去重。匹配后发布、最终隔离的阳性路径由合成集成测试验证，**自然阳性端到端样本仍不足**。

## 发布与测试

代码已推送 origin/main 并发布生产：**8a77f0ff8a56a14a362ac0234d87678cfff00ed6**。

- 两站正文容器参数已通过现有配置 API 应用，无 Site Access 重启。
- FT reports 合集审计、两源 Massive 专用规则配置已上线。
- 发布中候选镜像曾被既有清理器提前回收；补齐现有 candidates 的 48 小时租期登记后重建、发布，没有新建清理体系。
- 仅发布 API、Collector、Bus、BODY 四角色，基于各自当前已接受镜像保留其他维护；Site Access、Chrome Supervisor、Scheduler、交易及初始化服务未由本轮重启。
- API/Collector healthy，Bus/BODY running；四角色实际镜像标签及 release state 对齐上述提交。
- 两源 version=2、delivery_mode=production、enabled=false、bindings=0；重要代码修改均已追加 changelog。

专项和 Native 回归再次执行 **31 passed**：

```text
python -m pytest -q -p pytest_asyncio.plugin -o pythonpath=src \
  tests/test_premium_publishers.py tests/test_content_enrichment_native.py
```

## 剩余验收

未通过：FT 自动 BODY 持续稳定性；TI 私有全文 Feed；两源连续同批新稿 Web/RSS 首次可见差、长期覆盖、自然正则阳性及正式发布→Bus 延迟。FT 人工可读证据已计入，不能据此宣称自动恢复。

推荐保留单全局 RSS＋按需订阅 Chrome 候选，不添加常驻列表页和多栏目调度。FT 先定位活跃人工页与业务目标差异，再复验；TI 有凭据后再测官方全文 Feed。证据不足时维持未启用，避免将部分成功包装为业务完成。

## 证据目录

[research/premium-publishers-auth-20261203/](research/premium-publishers-auth-20261203/)：

- http-observations.jsonl.gz、first-visible-events.json、observation-summary.json：逐轮快照、缺席/出现与自然新增。
- browser-phase1.jsonl.gz、ft-paired-observations.jsonl.gz：Chrome 真实响应与未发送请求的拒绝。
- initial-body.jsonl.gz、clean-body-followup.jsonl.gz、quality-recheck.jsonl.gz：正文结果、计数与质量边界。
- ft-final-body.jsonl.gz、ft-human-verification.jsonl、site-inventory-final.jsonl：后期失败、人工后 canary 和最终身份状态。
- ft-section-snapshot.json：全站/栏目同窗覆盖及合集审计。
- pipeline-replay-final.json：真实文章在现有隔离链路的终态。
- deployment-inventory.json：实际镜像、提交和发布 owner 对齐。

证据只含标题/URL、时间及质量计数，不含付费正文、完整 DOM、Cookie、密码、出口 IP 或个性化跟踪参数。完整付费捕获留在服务器 root 私有诊断目录，不入 Git。诊断进程已停止，未建定时器或常驻旁路。

## 用户授权正式启用（05:48追加）

使用 `scripts/ops/activate_premium_publishers.py`，通过既有 Source/Binding/DefaultProfile 配置 owner 执行，未修改采集、正文或相关性架构，不需重启服务。

- 两源 enabled=true、version=3、production，20秒全局轮询，原有Massive专用规则、完整正文门槛、共享抓取保持。
- 各20个绑定均 enabled=true、polling.enabled=true：ALM、BE、CEG、CGEM、COHR、COIN、INTC、IONQ、MU、NBIS、ONDS、PRAX、RGNX、RKLB、SECZ、SMMT、SNOW、UAMY、USAR、XENE。
- 默认模板从v10增量更新为v11，仅增加两源条目；新ticker按既有正式初始化/激活流程继承，不新增调度器。使用生产当前模板在一次性数据库调用真实materialize_default_bindings，验证新ticker取得两个启用绑定、周期20秒，没有向生产创建测试ticker。
- SMMT保持paused，其余19个保持running；所有ticker状态、监测词版本均未改变。SMMT订阅预置，恢复监测后才轮询。
- 再次运行配置命令后源版本仍为3、默认模板仍为11，没有重复绑定或版本膨胀。
- Collector自动热加载后，FT首批05:48:43采集、05:48:45接纳；TI首批05:48:47采集、05:48:50接纳。这里只证明采集批次进入既有处理链，不代表最终全文及ticker发布已全部成功。
- 变更前配置保存在现有Bus数据卷 `ops/premium-publishers-activation-20261203/before.private.json`；回执为同目录activation.json。未将私有备份放入仓库。

新增脱敏证据：`research/premium-publishers-auth-20261203/activation.json` 和 `activation-verification.json`。本次启用是用户在知悉剩余问题后明确要求的配置操作，**不撤销上述FT Challenge、TI全文Feed及真实发现时效的未验收结论**。
