# 量子第二轮消息源开发与发布验收

日期：2026-12-06，北京时间。目标 ticker：LAES、QUBT；另补齐 IONQ 指定订阅。

## 交付范围

新增八个外部消息源；NIST、Quantum Insider、白宫和企业 IR 均在现有源中扩展。复用现有 Publisher HTTP、采集 owner、共享分发、去重、BODY 质量检查和 Message Bus；不新增常驻服务、浏览器进程或身份。

新行业源目标周期 **20 秒**。LAES、QUBT 的企业 IR 子任务目标周期 **5 秒**，保留其他 ticker 的既有间隔。多入口按独立 FEED 单元调度，保留原站分组的并发约束，单入口失败不会串行阻塞其他入口。

| 外部消息源 | 实际发现方式与范围 | 抽样验收 |
| --- | --- | --- |
| NSA / Press Releases & Statements | 官方栏目 HTTP GET，By Ticker | 列表 10；正文 FULL |
| DOE Office of Science / Genesis Mission | 指定栏目只读 HTTP POST，By Distribution | 列表 10；正文 FULL |
| 前沿 AI 实验室 | Anthropic All News、OpenAI News、Google 原生新闻流 API；一个源、三个独立单元 | 分别 36 / 9 / 30；三个正文 FULL |
| CyberScoop / News | WordPress 原生 posts API，覆盖全站文章 | 列表 30；正文 FULL |
| SETT / Actualidad（LAES 专用） | WordPress 原生 posts API；原文西班牙语 es | 列表 30；正文 FULL |
| WISeKey / WISeQey Press Releases（LAES 专用） | 官方 Press 页只读 HTTP POST，By Ticker | 列表 10；正文 FULL |
| Photonics Spectra / Industry News（QUBT 专用） | HTTP 新闻页被 Challenge 拦截，改用已验证官方 RSS.aspx | RSS 20；**原文 HTTP 403，正文未通过** |
| POET / Ciena Press Releases（QUBT 专用） | 两个独立 HTTP 单元；只收 POET 自有新闻稿，Ciena 保留官网列出的 Blue Planet 新闻稿 | 分别 8 / 59；两个正文 FULL |
| NIST / News, CHIPS & Post-Quantum Cryptography | 原 News、CHIPS 不变，增加 CSRC PQC；新入口使用已验证固定出口 HTTP GET | 新入口 18；正文 FULL，1,078 字符 |
| The Quantum Insider | 保留原 Business、National、Capital Markets 的 HTTP/RSS 并行，新增 Quantum Security 同样独立调度 | 四个 HTTP 单元各 30；四个正文 FULL |
| 企业 IR：SEALSQ | 原 IR 聚合源新增 laes.press，官方 HTTP 页面 | 列表 12；正文 FULL，8,597 字符 |
| 企业 IR：QCI | 原 IR 聚合源新增 qubt.press，读取当年完整页面，按年自动切换 | 列表 28；正文 FULL，2,318 字符 |
| White House / Presidential Actions | 不改采集方式；增加软件、云、网络安全与前沿计算行业分类 | 只改目录和指定订阅 |

每入口正文结果为一篇实际文章的抽样，不代表长期补全率。发布前、发布后各进行一次列表与 BODY 实测；17 个入口的列表均成功，16/17 篇正文 FULL。另单独实测 NIST 新 PQC 入口，列表与正文均成功。Photonics 的 RSS 摘要含省略号，未拿摘要充当完整正文。

## 入口、覆盖与时效判断

- Google `/feed/` 实际返回 HTML，前端通过 `/api/v2/latest/` 读取 `category=short-post,article&site_id=2`。直接调用相同原生接口，一次取得 30 条、精确发布时间及正文数据；正文仍经过原质量检查，合格时复用原生内容以减少下载。官方 `/rss/` 可读，但本次不用它替代原生接口。
- Anthropic 同时解析页面卡片和原生 React 数据，不仅限制 `/news/` 路径，也保留站内 Research 和产品文章；不按页面顺序遇旧即停。OpenAI 使用已实测的固定出口、只读 POST，正文沿同一固定出口 HTTP 获取。
- SETT API 前九条文章的链接均出现在正常 Actualidad 页面，API 返回文章均含分类 7，未抓取其他内容类型。CyberScoop、Quantum Insider 使用官方 WordPress 原生接口及已核实栏目 ID。
- QCI 根页面每年仅显示三篇，不能据此宣称完整覆盖；当年页实际解析出 28 篇。POET 不收邮件联系卡、外部视频或媒体转载卡；Ciena 从页面选定年份与日/月字段构成日精度日期，不凭当前年份猜测历史日期。
- DOE 的只读 POST 已验证正常列表；GET 与 POST 的当前头部文章一致。OpenAI、POET、Ciena 等响应存在较高缓存 Age，但这不能证明内容滞后。本次没有设置 Age 超阈值即生产失败，也未新增未经验证的随机参数绕缓存。
- Photonics 已对官方新闻页、正常文章页、固定出口及普通 HTTP 传输进行实测。列表和文章均有 Challenge；官方 RSS 可正常读取，最新文章标题与公开新闻页一致。**低成本列表有交付，稳定全文能力仍未交付；需要后续正常浏览器访问验证，未擅自新增浏览器身份或反检测框架。**

时间精度：NSA、DOE、OpenAI、Ciena 等只有日历日期时保留 DATE；SEALSQ 列表时区不充分，同样先用 DATE，正文再核实精确时间。QCI 的 `publishedAt` 缺失，保留 UNKNOWN_FIRST_SEEN；`updatedAt` 仅是修改线索，不能伪装成精确发布时间。

IR 指纹对已知日期保持旧算法，仅在 UNKNOWN_FIRST_SEEN 时排除临时发现时钟，避免动态 HTML 变化使旧文章重复进入处理。QCI `updatedAt` 独立进入更新线索，沿用现有正文复用、更新检查和 ARTICLE_ONCE 语义。三轮回归验证：首次 28 条、页面壳变化 0 条、单篇更新 1 条。

## 订阅与激活边界

生产配置回执见 [subscriptions.json](research/quantum-expansion-20261206/subscriptions.json)。

| ticker | 已配置绑定 | 缺词暂缓分发 | 当前生产监测状态 |
| --- | ---: | ---: | --- |
| LAES | 34 | 22 | NOT_STARTED；未改变初始化或监测生命周期 |
| QUBT | 35 | 23 | NOT_STARTED；未改变初始化或监测生命周期 |
| IONQ | 共 36；本次确认指定六类订阅 | 本次六类均无缺词阻塞 | running |

LAES 排除 Reuters、Investing、InvestorsHub、Barron's；QUBT 排除前三者，保留 Barron's。两者均配置用户指定行业源；SETT/WISeKey 只绑定 LAES，Photonics/POET-Ciena 只绑定 QUBT；IR 分别只绑定自身端点。

IONQ 补齐 NSA、DOE Genesis、前沿 AI 实验室、CyberScoop、The Register、White House 六类订阅，保留原有其他订阅及词表。

两只新 ticker 的初始化候选配置也已同步。没有生成监测词、没有替用户启动或重启初始化；Search / Distribution / Massive 缺词绑定留作预配置。SETT 需要西班牙语 es 监测词，后续提供词表时一并应用。现有测试性质源不被转成真实订阅，退役或未配置入口的空通用 RSS 不被复活。

## 发布与测试

- 开发：隔离分支 `codex/quantum-expansion-20261206`；已有脏工作区、生产历史文件及浏览器身份保持。
- 初次代码发布：`9003648edff234c79edf570825c7bf4f4a5c09af`。四个角色 API、Collector、Bus、Content Enrichment 基于各自当时 accepted 镜像做定向覆盖，经既有 release owner 发布。
- QCI 去重补充：`7331b59249c81415d86a8eb441734e08ce0b1f5c`；仅更新实际负责物理采集的 Collector，发布完成。07:02 北京时间在部署容器内复测 QCI 指纹得到 28 / 0 / 1，未写入 Bus。
- 配置：2026-12-06 06:52 北京时间应用；通过配置 owner 写入，保存私有备份与回执于生产 runtime 的 `quantum-expansion-20261206/`。二次配置与单元测试验证幂等性。
- 本轮新增、HTTP/RSS、技术源回归：117 项通过；目录/医药扩展/IR 回归：65 项通过；QCI 去重补充与 IR 回归：71 项通过。组间存在重叠，不累计成独立测试总数。新增文件 Ruff 通过。
- 额外较大回归暴露两项原有失败：医药组合绑定数的旧硬编码预期、Yahoo 的 SUPPLEMENT_HEAD 重排间隔旧预期。两项均在未修改的 `32270c25d` 本地主干单独复现，本轮未改动其业务实现或掩盖测试。

## 尚未通过的业务验收

当前北京时间周日、美东周六，正式采集日历关闭。采集 owner 中历史 `COLLECTION_CALENDAR_OR_SCHEDULE_CLOSED` 及停用记录不是本次新源抓取失败；也不能拿旧的 `poll_states` 投影当当前采集成功证据。本轮保留交易日历，使用生产实际 adapter 进行只读列表/BODY 验证，不向 Bus 注入测试新闻。

**尚无同一观察窗口内自然新发文章，无法给出发布→首次发现→Bus 的可靠延时样本，也未完成正式生产自然新稿入库验收。** HTTP 请求秒数、Age、旧文章发布时间到本次手工测试时间均不能替代该验收。LAES/QUBT 还需用户监测词和正常激活流程；Photonics 正文仍需解决真实访问限制。

实际网络抽样数据见 [acceptance.json](research/quantum-expansion-20261206/acceptance.json)。私有登录态、凭据和配置备份不入库。

最终角色检查见 [runtime-health.json](research/quantum-expansion-20261206/runtime-health.json)：四个角色运行、重启数 0，镜像与 accepted owner 一致；API、Collector 的健康检查通过。生产重复执行配置回执内容一致。运行发布回执分别位于 `/var/lib/doxagent/releases/dynamic-ownership-9003648edff2/deployed.json` 与 `dynamic-ownership-7331b59249c8/deployed.json`。
