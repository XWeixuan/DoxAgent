# 消息源专项轻量修复、移除与生产验收

日期：2026-12-08，北京时间。仅处理本轮指定入口，沿用前两轮证据及 12 月 8 日消息总线性能基线。

## 处理结果与依据

|入口|本轮新增探索及确认的限制|最终处理|
|---|---|---|
|HIMS / Lilly|旧 IR 列表遭拒；找到官方 IR RSS，TR 固定出口可连续取得 10 条列表及完整正文。|切换[官方 RSS](https://investor.lilly.com/rss/news-releases.xml)，列表、正文均走既有 TR 出口；保留 Novo。|
|HIMS / Ro|官网 Press、sitemap 仍是 Challenge；公司专属 PR Newswire 页面及正文在 DE 出口连续有效。|改为 [Ro 公司新闻稿页面](https://www.prnewswire.com/news/ro/)，复用现有 Wire 解析器；校验公司范围，列表、正文固定 DE。|
|FLY / Synspective|原归档/Feed 被拒；新验证官网首页可取 3 条明确标记的 Press Release，但正文重复实测复发 403；TR、英国、法国未形成稳定正文路径。PR Newswire 的 Synspective 页面仅有旧稿，不能替代当前监测。|移除这个入口；保留 Northrop、Lockheed 及原绑定、请求方法、出口。|
|EU Council / Space|官方 RSS 可按 Space 分类筛选，当前有 2 条；正文 HTML/PDF 仍被拒。新增英、法、德国第二出口，HTML/PDF 均为 403；未将不应用 Space 过滤的页面当成合格列表。|停用来源，解除 ASTS 绑定。|
|Telecoms.com / Satellite|新发现 RSS 有 50 条，可按 `/satellite/` URL 分类精确筛出当前 1 条，无须标题猜测；但同稿正文在 TR、SG、DE、英、法出口仍不稳定。POST 为 405、尾斜线仅重定向，普通 HTTP 客户端也未解决。|停用来源，解除 ASTS 绑定。|
|Via Satellite / 三分类|新验证全站 RSS 有完整 `content:encoded`，10 条中 5 条属于原三个分类；但 TR、JP、英、法均出现首轮有效、后续 403。另试标准 WordPress Feed 入口、新闻 Feed、普通 HTTP 客户端，未取得持续通过的路径。|停用整个来源，解除 ASTS、RKLB 两项绑定。|

这些失败的直接机制是站点访问拒绝或正文受限；本轮没有证据把它们统一归因于共享执行槽不足或 20 秒轮询过快，也未确定站点全部风控维度。新增出口只用于有限对照，没有配置运行时轮换、额外重试或恢复服务。Via 的 `Age` 只作诊断，未用其数值判定失败。

## 重要业务取舍

- **Ro 是有意采用较窄的分发渠道。** 公司页面当前 25 条稿件中，2026 年 9 条，包含 Lilly/诺和诺德合作、GLP-1 上市与定价等核心主题；官网部分研究动态未在其中出现，例如 11 月 14 日研究汇总。因此这是具有核心监测价值的替代，**不是官网 Press 全覆盖**，也没有扩成全站 PR Newswire。
- **拒绝“短绿即恢复”。** Via RSS、Telecoms 正文和 Synspective 正文都曾成功，连续验证后仍失败，故未把实验代码留在产品中，也未靠提高重试次数维持状态。
- **只移除明确授权的范围。** FLY 的两个健康入口、HIMS 的 Novo、其他行业入口及 ticker 监测词均保留。三个停用源保留历史定义、消息和版本，删除四项绑定并留 tombstone；默认订阅排除它们，API 目录同步新入口及停用说明。
- **正文口径不变。** 仍要求完整正文；没有将 RSS 摘要标成 FULL，也没有关闭失败提示来制造恢复。试验中的 RSS 分类过滤、首页解析等未通过持续访问验收的分支没有发布。

## 开发、发布与真实负载验收

相关回归 **69 项通过**：覆盖 Ro 公司范围/时间精度、Lilly RSS、LISTING/BODY 同出口、真实 403 不追加请求、正常绑定/历史保留、默认订阅防回流，以及 Northrop 的冷启动/温轮询凭证。

窄发布已完成：

|组件|基底 → 当前镜像|发布内容|
|---|---|---|
|BODY|`bddcd8acf5f9` → `e691318e8a05`|仅 HIMS 源配置；切换前活动 claim 为 0。|
|Collector|`cf27c24cf079` → `13c49a9925ed`|6 个源定义、解析、目录文件；应用版本守卫和私有前像后，五个源均为版本 2。|
|API|`77aef37caa97` → `779bd6008685`|5 个目录/默认配置文件，生产读回入口与停用状态通过。|

代码提交：`5b9badee6`、`07ca3964d`，已推送 origin/main。使用安装中的正式发布 Owner（SHA256 `8f1d608e…66889`），未替换 Owner。Bus、Site Access、Chrome Supervisor 未重启；没有使用 Chrome、增加实例/常驻服务、重试、站点请求预算或全局槽位，Barron's 四出口/1 秒规则保留。

生产窗口：**北京时间 20:01:48—20:12:28，639.5 秒（10 分 39 秒）**。采集 worker 在窗口内未再次发布或重启；API 的目录补齐不打断该窗口。

|实际生产观察|新增轮询|新增物理请求|失败计数|
|---|---:|---:|---:|
|HIMS：Novo、Lilly、Ro|97|97|0|
|FLY：Northrop、Lockheed|65|65|0|
|EU Council、Telecoms、Via Satellite（停用后）|0|0|0|

期末五个保留入口全部为 `succeeded`，最后成功距快照约 13—27 秒。新 Lilly / Ro 单元自本轮发布以来分别累计 **37 / 38 次有效请求，零失败**；这组累计值与上表窗口差值采用不同起点，不相加。原 Synspective 单元在移除后也未再发送请求。

旁路核对：同窗口 IR 8,006 轮、Barron's 657 轮、Finnhub 633 轮，失败计数均为零；SEC 1,298 轮有 4 次失败计数，期末 31 个逻辑头全部为 `succeeded`。未修改 SEC 代码，不把该源统计冒充零失败。小时桶存在既有缓冲刷新，轮询/请求/刷新/失败分别计数，不能相加生成成功率分母。


新生产 BODY worker 对 Lilly、Ro 各两篇文章均取得 **HTTP 200 / FULL**，正文分别为 22,910、30,275、4,140、3,334 字符；发布前也已进行多轮列表及正文对照。这些是有限真实访问验证，未写入生产消息或触发业务研判。

验收边界：正常生产轮询与正文验证分别记录；窗口内未观察到这两个集合自然新增的文章记录，不能据此宣称已测得首发端到端延迟或完成新稿全链路验收。被移除的入口按“移除”报告，不计作采集恢复。

证据：本地 `artifacts/audits/source-pragmatic-20261208/` 的前像、生产窗口、BODY 与 API 读回；远端私有探测材料在 `/var/lib/doxagent/receipts/source-pragmatic-20261208/`。源/绑定私有前像为 `/data/bus/private-source-pragmatic-before-20261208.json`，发布回执位于对应 `dynamic-ownership-5b9badee65fe`、`dynamic-ownership-07ca3964dda3` 目录。原始网页、代理配置及私有 manifest 未提交 Git。

开发使用隔离工作树，未覆盖原主目录的其他未提交工作；最终报告同步至原 `DoxAgent/docs`。重要变更已追加 `changelog`。
