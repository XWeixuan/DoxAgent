# The Information / Financial Times 全局 Massive：开发与匿名验证

后续订阅验证及当前验收状态见：[2026-12-03 全文、质量与真实发现时效验收](the-information-ft-subscription-body-and-discovery-validation-20261203.md)。初版中的账号待验证状态及早期生产提交以该报告的最新回执为准。

日期：2026-12-02。本文区分代码接入、匿名实测、订阅验收和正式启用，不能将它们混为已经完成的生产验收。

## 结论及交付边界

已实现两个单一外部消息源：`the_information_massive`、`financial_times_massive`。复用现有 Newswire Adapter、全局 Collector、共享文章台账、BODY Hub 和 Massive 正则分发；不按 Ticker 抓取，不新增服务、调度器或测试消息处理系统。沿用当前同类 HTTP 源的 **20 秒**周期。

匿名阶段可用的发现入口是 The Information 公开 Atom Feed 和 FT 全站 News Feed RSS。两者持续观察可读，均捕获了自然新增文章；FT 栏目对照未发现同一保留时间窗内的遗漏，因此不增加五栏目常驻抓取。

**这仍是待订阅验证的初版，而非已经验证的最终最优方案。** The Information subscriber_feed 的真实认证、全文、覆盖及与 Web 同步程度尚未通过；FT 的登录全文及 RSS/Web 相对首次发现延迟也尚未通过。源码中两个源默认关闭，没有创建正式 Ticker 绑定或向生产 Bus 投入这些探测消息。匿名阶段交付时尚未发布；随后按用户要求完成生产发布，详见文末“生产发布与登录准备”。源仍未启用、无 Ticker 绑定，订阅验收仍未通过。

## 实际入口及观察方法

- The Information：`/feed`、`/subscriber_feed`、`/?view=recent`、`/briefings`。`/?view=recent` 是正常 Chrome 首页实际提供的 Latest 链接。第一阶段曾试探 `/latest`，其失败不计作实际 Latest 的证据；第二阶段已更正。
- FT：`/news-feed` HTML、`/news-feed?page=1` HTML、`/news-feed?format=rss`，以及 `/technology`、`/companies`、`/markets`、`/world`、`/commodities` 的 `?format=rss`。
- 使用生产 Collector 内现有 HTTP transport 和固定 direct 出口，独立进程最多两个并发；成功入口约 20 秒采样，拒绝入口约 120 秒采样。没有随机参数、缓存 Age 拒绝阈值、代理轮换、验证码绕过或订阅绕过。
- 两段有重叠的观察，合并时窗为 **北京时间 21:46:13—22:14:31**（UTC 13:46:13—14:14:31），不是两个独立的完整半小时样本。
- 首次快照只作 baseline。自然新增文章记录前一成功响应中的缺席时间 `last_absent_at` 和首次包含文章的响应时间 `first_present_at`。发布时间、更新时间分别保留。响应头只用于诊断。
- Web 候选被 Challenge 阻塞时，不将缺数据视作零延迟、无新稿或覆盖完整。

## 匿名列表结果

| 入口 | 观察结果 | 可以确认的事实 |
|---|---|---|
| The Information `/feed` | 88/88 次 200 且可解析，每次 20 条 | 初始快照含 10 Article、10 Briefing；捕获 1 篇新 Article 和随后一次元数据修订 |
| The Information `/subscriber_feed` | 16/16 次 403 Challenge，未提供认证 | 不能据此判断有效订阅凭据可否通过，也不能证明其覆盖/全文 |
| The Information 实际 Latest | 第二阶段 8/8 次 403 | 不能完成 Web 与 RSS 的同步比较 |
| The Information `/briefings` | 16 次 403，1 次 200 但未形成有效列表样本 | 第一阶段诊断脚本将 HTML 按 XML 解析失败，属于工具解析问题；已修正脚本，后续仍遭 Challenge |
| FT News Feed HTML | 16/16 次 403；page=1 同样 16/16 次 403 | 当前生产匿名出口无法作为持续 HTTP 列表来源 |
| FT News Feed RSS | 86/86 次 200 且可解析，每次 25 条 | 捕获 1 篇新文章 |
| FT 五栏目 RSS | 各 86/86 次 200 且可解析 | 可用于本轮覆盖对照，不因此引入生产并行栏目 |

### 真正新增文章的首次可见记录

以下时间均为北京时间 2026-12-02。发布时间只作为附带事实；验收仍要求同一篇文章在不同入口的实际首次可见对照。

| 文章 | Feed 报告的发布时间 | 上一快照仍缺席 | 首次出现 | Web 同文章对照 |
|---|---|---|---|---|
| TI：Elon Musk’s Terafab Blurs the Line Between SpaceX and Tesla as Merger Looms | 22:00:47 | 22:00:58.177 | 22:01:19.011 | Latest 被拦，未知 |
| FT：Tusk accuses former Polish government of tapping his phone | 22:12:08 | 22:12:30.195 | 22:12:50.967 | News Feed HTML 被拦，未知 |

这两条的发布时间→本次 Feed 首次观测分别约 32.0 秒、43.0 秒，说明本轮自然新增样本没有表现出分钟级积压，**不能据此证明 RSS 与 Web 同步、长期 p95 达标或没有漏稿**。每条实际 Feed 可见时刻只能定位在上表约 20.8 秒的采样区间内。没有账号和成对 Web 样本，尚不具备比较两个入口谁更快的证据。

完整 URL、时间及修订记录见 `research/premium-publishers-20261202/first-visible-events.json` 和压缩原始观察。匿名观察没有执行正式 Bus 发布，因此生产 publish→Bus 端到端指标尚未验收。

### FT 覆盖率的正确比较窗口

末次全站 RSS 的 25 条保留窗口为 UTC 09:55:52—14:12:08。只能将栏目文章中处于这个时间范围的记录与全站比较，栏目保存了更久的旧文章不构成全站遗漏。

| 栏目 | 位于全站保留窗内 | 已被全站覆盖 | 更早的窗外记录 |
|---|---:|---:|---:|
| Technology | 5 | 5 | 20 |
| Companies | 13 | 13 | 12 |
| Markets | 5 | 5 | 20 |
| World | 19 | 19 | 6 |
| Commodities | 0 | 0 | 25 |

合计 42 条是**允许跨栏目重复的栏目记录**，不是 42 篇独立文章。Commodities 在公共窗口内没有样本，不能宣称其新稿覆盖已通过。其余共同窗口没有检出遗漏，但有限样本不能证明绝对全覆盖。

## 正文方案与访问证据

The Information [官方 RSS 说明](https://theinformation.zendesk.com/hc/en-us/articles/218351328-RSS-feeds-Instapaper-and-Pocket) 提供订阅者全文 Feed，并说明阅读器需要支持认证。它支持“优先验证官方全文 Feed”的方向，**不等于本轮已验证具体认证协议或拿到了真实全文**。

匿名 `/feed` 的部分长篇摘要即使达到几百或上千字符、以完整标点结尾，仍可能只是预览；Briefing 还存在省略号截断。因此公开 Feed 只提供发现/摘要证据，绝不直接标为 FULL。订阅 Feed 模式通过私有文件提供 HTTP Basic 候选配置；真实账号尚未验证该协议。如果官方实际要求其他正常认证方式，应据账号实测调整这一处配置，不扩展多级认证回退。

正文处理保持一个短链路：

1. 若来自经过认证的官方 subscriber_feed，保留全文内容及来源摘要哈希，经现有正文质量检查后直接写入共享 BODY，不重复下载网页。支持 Article、Briefing 和 Atom XHTML 内容。
2. 其他文章只执行一次公共 HTTP 正文尝试。明确声明为付费文章的匿名预览不标完整；完整免费文章可沿用 FULL/SHORT_FULL。
3. HTTP 无法取得完整正文时，进入现有 Site Access 的本站持久 Chrome 身份；本站 BODY access_order 仅为 browser，不重复走 HTTP、Reader 或外部付费墙替代路径。
4. Challenge、登录失效或正文截断按现有失败/人工维护逻辑处理，不把它们降格成完整正文。

匿名 BODY 抽样：两家各 3 篇、额外对 FT 第一篇使用另一轻量 HTTP transport，共 7 次请求全部 403。FT 原 RSS 的 `syn-...` 公开追踪参数也已实际测试，未获得完整正文；没有为此增加 URL 特例。

持久 Chrome、固定 direct 出口实测：The Information 首页成功一次（200），实际 Latest 随后 403 Challenge；subscriber_feed 的 Chrome 后续请求因身份组合状态不可用没有发出，不能计作认证失败。FT News Feed 返回验证页。证据只支持“匿名访问受限制”，不能进一步断言是自动化指纹、出口信誉、频率或订阅权限单独造成。

已通过现有 Site Access 管理接口准备：

| Site / 身份 | 用途 | 资源约束 |
|---|---|---|
| `the_information` / `the_information-1` | 正常订阅登录及按需 BODY | 复用现有 External Chrome，本站所有 Ticker 共用身份，最大并发 2，空闲 300 秒回收 |
| `ft` / `ft-1` | 正常订阅登录及按需 BODY | 同上；不常驻新闻列表页 |

BODY auth.required，Crawler auth.none，未知 Challenge 转人工。账户、Cookie、密码不写入 SourceDefinition、URL、Checkpoint、报告或日志。本轮没有测出两家登录 BODY 的内存成本和长期成功率，不能凭资源上限配置宣称已经低内存验收。

## 代码与运行接入

- `src/doxagent/message_bus_v2/premium_publishers.py`：两个源定义、RSS/Atom 解析、稳定身份、完整快照增量、条件请求、传输证明、订阅全文复用和公共 BODY。
- `newswire_sources.py`：两个 ID 复用现有全局 `WIRE:all` 单元，Collector 与 BODY 相互独立；不修改其他 Newswire 的行为。
- `content_enrichment/native.py`、`extractor.py`：接入共享 BODY，并阻止泛用 Massive 分支把匿名预览误标全文。
- `manifests.py`、`polling_cadence.py`、`source_catalog.json`、`source_identity.py`：注册定义、20 秒周期、全局卡片及站点归一。
- `scripts/ops/configure_premium_publishers.py`：幂等注册未启用源，不创建 Ticker 绑定，不覆盖已有启用状态。
- `scripts/ops/configure_premium_publisher_sites.py`：准备/更新两个正常浏览器身份及登录验证地址，不处理密码。
- `scripts/ops/observe_premium_publisher_feeds.py`：最多 30 分钟的诊断命令，记录实际首次可见及缺席时间；`--sections` 才加入五栏目对照。只记元数据，不向 Bus 写入，也不是常驻服务。

保留全部 Feed 条目，不沿用旧 Newswire 的“超过 30 分钟不输出”限制；不以条目时间排序来提前终止。TI 同时保留 published 和 updated，未知发布时间标记 `UNKNOWN_FIRST_SEEN`。FT 删除追踪 query，以文章 UUID 归一。变化进入已有文章修订机制，继续遵循 ARTICLE_ONCE，不把正文更新重新广播成新文章。

当前 Feed 为 20/25 条有界快照，不是全站历史归档。轮询正常时逐次比较全部条目；长时间停机导致窗口完全滚动时记录窗口溢出风险，本轮不新增历史回补调度体系。未来账号验证若证实 Feed 经常遗漏 Web 新稿或无法满足时效，再用实测支持的单一页面路径替换，不能因 HTTP 请求成功就启用。

## 测试与真实 Adapter 验证

专项及 Native 回归：**27 passed**。包含 Article/Briefing、published/updated、XHTML、短全文、公开长预览、截断/篡改拒绝、私有凭据、304 基线、真实 Adapter 返回契约，以及共享 BODY 后按全文正则分发的集成测试。

集成测试使用合成正文验证：同一文章只执行一次 BODY，再向匹配 Ticker 发布，未匹配 Ticker 不发布；重复输入不重抓、不重发；没有调用 Decision Model。这是链路实现验证，不能代替真实订阅全文的质量验收。Fixture 的标题/身份取自公开 Feed，正文是合成测试内容。

远端新 Adapter 独立进程实测（未写入 Bus）：北京时间 22:27:31—22:27:33，TI 首轮 200 解析 20 条，FT 首轮 200 解析 25 条；两者后续均为 304、零增量。四次均有实际 `publisher_curl` TRANSPORT_SEND 记录且列表验证绑定成功，不用“取得许可”冒充已发送请求。

扩大回归过程中，发现已有 Newswire 与调度测试的失败；均应与本轮新功能区分。未修改相关旧业务实现来迁就测试。详见下列已在不含本轮改动的基线源码复现的失败：

- `test_managed_http_uses_original_public_post_not_reader_or_browser`：已有请求增加 `_body_demand`，旧断言要求参数为空。
- `test_oldest_delivery_executes_before_short_round_budget[False/True]`：旧测试伪造行缺少 `due_at`。
- `test_interval_change_rephases_units_without_erasing_checkpoint`：Yahoo SUPPLEMENT_HEAD 当前 10 秒，而旧断言要求 20 秒。
- `test_cpu_pressure_does_not_permanently_starve_rechecks[cpu/intake]`：旧测试预期同轮取出全部两个任务，基线实际只取一个。

扩大回归并非全绿；专项与 Native 回归共 27 项通过（26 项整组及新增的幂等注册测试单项），新文件代码检查通过。

## 账号提供后的直接执行步骤

1. 将本分支的限定改动按现有发布流程发布，运行源注册命令（只注册，仍关闭）。不要把匿名探测临时目录打进镜像。通过现有“Site 登录与验证”选择上述两个身份，正常完成订阅登录及网页要求的人工验证，不轮换出口或身份。
2. 先分别验证免费/付费长篇、TI Briefing、FT 常规新闻及可能存在不同权限的栏目文章。确认提取正文为页面已解锁的实际文章，末段完整、无付费墙/导航串入、SHORT_FULL 合理，普通订阅不覆盖的栏目不假装成功。
3. 验证 The Information 官方 subscriber_feed 的实际认证及全文。若正常 Basic 可用，在 Collector 可读的私有文件放置 username/password，环境变量 `DOXAGENT_THE_INFORMATION_RSS_AUTH_FILE` 指向该文件；使用已有 `.env.v2` 与私有挂载流程，不将凭据放进仓库或源参数。再通过现有源配置接口将 discovery_mode 改为 subscriber_feed。实际协议不同则调整此处，不自动降为公共 Feed 后仍声称订阅成功。
4. 用诊断命令在同一时间窗比较 subscriber/public/Web、FT RSS/Web；网页侧通过已验证的持久 Chrome 正常读取。对每篇新增记录实际缺席和出现区间。首屏 baseline 不作为新增；初期对照期间不把五个栏目 Feed 设为常驻源。
5. 有成对自然新增样本后汇总入口间首次发现差、遗漏、请求成功率、真实 FULL/SHORT_FULL 比例、BODY 排队和执行时间、发现→接纳、发布→Bus 端到端时间。样本不足或 Web 持续被拦则继续标记未通过，不用请求速度替代。
6. 只有订阅全文与时效验收通过后选择主入口并启用正式分发。当前未获用户指定 Ticker 绑定范围，不能擅自给全部 Ticker 建立订阅；GLOBAL 表示适用范围，不代表已经订阅。

可复用的只读观察命令（在已发布代码且具备现有依赖的 Collector 环境）：

```sh
python scripts/ops/observe_premium_publisher_feeds.py \
  --seconds 900 --sections --output /tmp/premium-first-visible.jsonl
```

## 证据目录

`docs/research/premium-publishers-20261202/`：

- `observations-phase1.jsonl.gz`、`observations-phase2.jsonl.gz`：每轮元数据及快照标题/URL，无正文/凭据。
- `first-visible-events.json`：自然新增的上次缺席与首次出现。
- `comparison-summary.json`：请求状态、共同时间窗覆盖和修订记录。
- `browser-phase1.jsonl`、`browser-phase2.jsonl`：正常持久 Chrome 的访问结果和阶段耗时。
- `body-http.jsonl`：匿名正文请求结果。
- `adapter-canary.jsonl`：新 Adapter 的真实传输、列表验证和去重证明。

最终验收状态：匿名发现/共享处理接入已完成；订阅认证、真实全文质量、RSS 相对 Web 的首次可见差、长期覆盖和正式生产端到端均待账号阶段验收。


## 生产发布与登录准备（2026-12-02 追加）

按用户后续授权，功能代码已提交 origin/main 并同步服务器，生产运行的代码提交为 `6c3d42bd9351057c51a4004adb6698ca1aa19032`。追加的文档/回执提交无需重建镜像。

通过现有 `dynamic_ownership_release` 和带锁 `storage_release` owner，以四个角色当前已接受的镜像为基底，仅发布版本化清单中的文件。API、Collector、Bus、BODY 均完成切换；API/Collector 健康检查通过，Bus/BODY 正常运行。Site Access、Chrome Supervisor、Scheduler、交易和初始化服务未重启。

发布前核对实际源码，发现 Collector 当前已有 `endpoint_intervals` 的 IR 单元调度覆盖，而 origin/main 的对应源码缺少这四行。已在本次 cadence 文件中保留该现有逻辑并增加回归，避免用新源注册文件覆盖 INTC 等现行频率。发布后对比四个角色共 904 个非目录库源文件：除本轮八个新增/变更源文件外无其他差异；当前角色原有的 store、worker、IR HTTP/BODY 等修复保持。详细镜像与哈希核验结果见 `deployment-receipt.json`。

发布准备阶段专项及 Native 回归 **28 passed**。生产实际已安装的 Adapter 再次验证：北京时间 23:26:28—23:26:29，TI 200/20 条、FT 200/25 条，随后两者 304/零增量；每次均绑定真实物理请求与列表验证，未使用临时 PYTHONPATH 替换，也没有向 Bus 注入探测消息。见 `installed-adapter-canary.jsonl`。

两个源已注册：enabled=false、bindings=0、delivery_mode=production。没有提前启用正式分发。

已从生产登录工具所使用的 `/v1/maintenance/inventory` 确认以下两行实际可选，认证状态尚为 UNKNOWN：

| 工具中名称 | 身份 | 维护 scope |
|---|---|---|
| The Information / Subscription | `the_information-1` | `publisher:the_information` |
| Financial Times / Subscription | `ft-1` | `publisher:ft` |

用户通过远端“Site 登录与验证”依次选择上述身份，正常完成订阅登录及网页要求的人工验证。若切换网站需要腾出查看器，释放查看器即可，不要退出网站账号。完成后由本聊天继续检查真实订阅全文、质量标记、Feed 认证及成对新稿的发现时效；本轮没有将身份强写为 VALID，也没有提前宣称业务验收通过。
