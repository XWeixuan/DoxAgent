# IVA / GPCR / ABSI / KOD 医药消息源扩展与发布

**最新状态（06:44追加）：用户四份监测词已应用为v1，Massive改用与L2完全相同的词组；82个既有绑定现已全部启用。下文“每家13个待词”是此前配置阶段的历史状态，详见文末本轮回执。**

2026-12-04，北京时间。**代码、生产发布和订阅预配置已完成；真实新稿端到端延迟尚无验收样本。** 用户前文的 PGCR 按后文及 [Structure Therapeutics 官方 IR](https://ir.structuretx.com/press-releases) 对应的 GPCR 实施，没有创建 PGCR。

## 交付范围

不新增外部消息源或常驻服务。FDA 仍是一个 by distribution 源，增加第四个独立调度入口；四家公司的五个渠道加入现有 `corporate_ir_press_releases`。列表、去重、正文和标准入库继续使用现有 Collector、CaptureBridge、BODY 与 Message Bus。

| 入口 | 实际方案 | 目标周期 | 生产安装版本抽样 |
|---|---|---:|---|
| FDA Drug Safety Communications | HTTP 表格，读取全部日期行，不按排序提前停止；保留日精度 | 20秒 | 43条；抽样正文9,561字符 FULL |
| GPCR / Structure Therapeutics | Nasdaq IR HTTP POST；既有 NIR 解析和 HTTP 正文 | 2秒 | 10条；15,625字符 FULL |
| KOD / Kodiak Sciences | 同上 | 2秒 | 10条；25,595字符 FULL |
| ABSI / Absci | 同上；补齐拆分的日、月份/两位年份模板 | 2秒 | 10条；13,473字符 FULL |
| IVA / Inventiva 官网 | WordPress `inv_press_release` 原生 JSON；仅补正文时匹配官网 PDF 并全文读取 | 5秒 | 30条；12,466字符 FULL |
| IVA / Euronext 公司公告 | 固定既有德国出口 HTTP POST 公司列表，正文调用页面实际使用的节点全文接口 | 5秒 | 50条，英法公告均保留；12,176字符 FULL |

以上均为真实公开文章抽样，不是合成正文；FULL 不代表已经获得全站长期成功率。未引入 RSS fallback、Chrome 身份、新浏览器或额外队列，也未扩大共享 HTTP 并发。API/列表实际抓取与 BODY 独立，慢正文不加入列表轮询等待。

## 原站勘察与关键处理

**Inventiva：** [用户指定页面](https://inventivapharma.com/investors/news-events/)的 Press Releases 区域链接完整 PDF，但页面日期有 `1970` 等异常，不能用于发布时间；原生 WordPress 接口有 `date_gmt`、真实文章 ID 和英文语言字段。仅轮询30条轻量元数据，保留原生时间；该接口的正文和对应 permalink 实测为空，不能把空页面当全文。新文章补 BODY 时再读取指定页面，在 Press Releases 区域按同一标题定位唯一 PDF，验证域名、文件格式、标题并解析全部页，保留完整表格/财务及披露文本。请求证据显示一次补全文两次实际 HTTP 发送。不能 OCR 的文档标 PARTIAL，不伪造 FULL。

接口为 `https://inventivapharma.com/wp-json/wp/v2/inv_press_release?lang=en&per_page=30&orderby=date&order=desc&_fields=id,date_gmt,modified_gmt,link,title,lang`。这不是全站所有 post，也不监测 Events 或招聘内容。

**Euronext：** [222127 公司入口](https://live.euronext.com/en/listview/company-press-release/222127)在生产直连 GET/POST 均403，经现有固定德国出口正常，不做出口轮换。列表逐行确认公司为 INVENTIVA，以实际 node ID 区分英文和法文稿；CET/CEST 按 Europe/Paris 处理，保留分钟精度。网页 JS 证明正文来自 `/ajax/node/company-press-release/{node_id}`，实际返回完整稿件，复用原 HTTP BODY 检查。独立 `/en/views/ajax` 候选实测403，不上线、不引入盲目重试。

**Nasdaq IR：** 三站 GET 与 POST 的首屏新闻一致；POST 返回 `private, no-cache, must-revalidate`，与现有医药 NIR 路线一致。Absci 将日期拆成 `12`、`Nov / 26`，原通用选择器会漏行，已适配，未将首次发现时刻伪装为精确发布时间。

**FDA：** [Drug Safety Communications](https://www.fda.gov/drugs/drug-safety-and-availability/drug-safety-communications)包含完整服务器表格；前端 DataTables 是对现有表格排序/分页，没有另一个已确认更鲜的列表。日期使用 `11-9-2026` 等形式，已支持，不误删较旧路径下的有效历史安全通告。该入口独立作为第四个 FEED 单元，原有批准、CBER、日历保留。

## 缓存与真实时效边界

- 新列表不使用应用内 HTML 快照缓存。NIR 用已实测的 POST，Inventiva 用原生小型 JSON，Euronext 用固定出口 POST；FDA沿用该源现有按周期请求机制，不新增缓存 Age 失败门槛。
- FDA GET 明示较长 `max-age`；Euronext GET 有 ETag/Last-Modified、`s-maxage=300`，POST虽不再返回同样的验证器，仍有 `s-maxage=300`。这些是风险线索，**不能证明源已过时，也不能证明 POST 或请求参数已消除全部上游列表缓存**。没有将响应200、Age较小或执行快当成低延迟验收。
- 新旧 HTTP 内容及官网公开可见列表已对照，当前条目一致；观察期间缺少自然新发表文章，尚不能得到 Web 首次可见→采集或 published→Bus 的真实分布。
- 同一份旧 Inventiva 财报，WP `date_gmt` 为21:07 UTC，Euronext为21:05 UTC。两分钟差是两个发布入口自己的时间记录，不能当作本轮爬虫晚两分钟。两个内部渠道并行监测，原始时间来源均保留，不擅自统一成一个精确发布时间。
- GPCR/KOD/ABSI 和 FDA 列表只有日期，继续 DATE；不将合成午夜时间用于精确延迟统计。后续正文若提供可信精确时间，由现有链路补充。

因此本轮通过的是功能、正文抽样和短期轮询，**没有宣称发布→Bus SLA 已通过**。后续有新稿和监测词后，可直接用现有物理请求、首次采集、正文、接纳和发布记录分别计算，无需新建观测服务。

## 订阅配置

生产共配置82个绑定，并同步更新 KOD、ABSI 正在进行的初始化候选配置，防止正式激活时被旧快照覆盖。没有替用户启动或重启初始化。

| Ticker | 总绑定 | 当前启用绑定 | Barron's | IR 内部渠道 | 当前监测状态 |
|---|---:|---:|---|---|---|
| IVA | 20 | 7 | 不绑定 | iva.press、iva.euronext | running |
| GPCR | 21 | 8 | 绑定 | gpcr.press | running |
| KOD | 21 | 8 | 绑定 | kod.press | 尚未正式启动 |
| ABSI | 20 | 7 | 不绑定 | absi.press | 尚未正式启动 |

所有四家均无 Investing.com、InvestorsHub、Reuters、Yahoo Finance News 有效绑定；没有给新ticker绑定其他公司的专用渠道。其余当前已启用的正式全局源已配置；不复活退役、空入口或测试隔离源。四家均配置 Endpoints、FDA、Fierce Biotech、STAT。

用户将后续提供监测词，目前每家13个需要规则的 Search/Distribution/Massive 绑定保留为**待词、禁用轮询/分发**：八个 Massive、Google News Search、四个行业源。没有填造规则、走 Decision Model 替代缺词或强行绕过 Massive 校验。IR和可按ticker直接工作的源不因缺词取消预配置；X 官方账号还需要后续账号监测配置才能实际产生相应账号流。

重复运行配置后 IR 仍v23、FDA仍v2，没有重复端点或版本膨胀。既有其他ticker的端点周期、监测词、暂停状态及正式启用流程未改。

## 测试与生产运行证据

相关回归76项通过；追加目录检查15项通过；最后一次五项新增专项全部通过（有重叠，不相加成总数）。覆盖真实列表契约、日期/时区、公司归属、缺词预配置、排除订阅、幂等和不可变结果的请求见证。较广运行另有旧 `test_portfolio_survives_initialization_defaults_without_starting_tickers` 断言失败，已用未改动的 biopharma_sources 和 source_catalog 在同一基线复现：旧五ticker数量各比预期少3；本轮未改旧五ticker规则来迁就该断言。故不称整个测试套件全绿。

联调确认并修复既有 IR wrapper 向 frozen `MediaExtractionResult.attempts` 直接赋值的异常，改为 dataclass replace，保留传输见证。生产已安装版本再跑五个IR渠道＋FDA，六个样本均200/FULL；没有向生产 Bus 注入这些旧文章。

生产06:26:39—06:30:20短期自然窗口：

| 单元 | 成功回执 | 平均成功回执间隔 | 最大间隔 | 本窗口错误 |
|---|---:|---:|---:|---:|
| iva.press | 44 | 4.926秒 | 5.447秒 | 0 |
| iva.euronext | 43 | 4.977秒 | 5.755秒 | 0 |
| gpcr.press | 107 | 2.007秒 | 3.250秒 | 0 |

FDA四个单元都有本窗口成功回执；切换时的 DEFERRED 单列，不当请求失败。证据中的旧暂停ticker历史状态头不当作本窗口失败。KOD/ABSI尚未正式激活，未伪装为已有自然轮询；其实际生产 BODY canary 成功。

## 发布回执

业务代码提交 **ed4e9277e62005e7ae7e5869db40ee331cca15df** 已推送 origin/main，通过现有带锁 release owner，以四角色当时已接受镜像为基底窄覆盖，仅替换本轮文件，保留同期其他维护。

API/Collector healthy、Bus/BODY running，实际镜像及 release state 一致。Site Access、Chrome Supervisor、Scheduler、Worker、交易、初始化服务未因本轮发布重启。新增内部parser仅在本轮相关运行角色安装；初始化候选配置通过现有owner准备，不替换进行中的研究进程。

变更前配置留在Bus私有数据卷 `ops/biopharma-expansion-20261204/before.private.json`，不入仓库；幂等复核为同目录 idempotent.json。重要代码变更追加根目录 changelog。后续fixture空白规范化和文档提交不需重建业务镜像。

本机C盘满导致的一次追加测试/Git暂存失败已单列，不算代码通过或生产失败。先前76项已完成，工作区移到D盘后追加5项、目录15项通过；未清理其他任务的数据。不会将磁盘失败的那次运行当作通过。

证据目录：[research/biopharma-expansion-20261204/](research/biopharma-expansion-20261204/)。`installed-canary.jsonl`为实际安装版正文结果，`activation.json`为订阅和候选配置回执，`production-observation.json`为短期真实轮询，`deployment-inventory.json`为四角色镜像/owner对齐。证据仅元数据，不包含账号、Cookie或完整付费正文。

## 监测词应用及绑定启用（06:44追加）

用户提供四份 `*_monitoring_terms_en.json` 后，通过既有 MonitoringTermsService / MessageBusV2Service 应用，没有修改原始下载文件。输入文件原有独立Massive分组按用户本轮明确要求覆盖为同一ticker的完整L2规则，保留字段范围、大小写、whole_word和any/all/none语义；未自行增删普通L1/L2或相关性定义。

| Ticker | 词表版本 | 英文L2 / Massive组数 | 已绑定 / 已启用 | 官方X账号 | 监测生命周期 |
|---|---:|---:|---:|---|---|
| IVA | 1 | 13 / 13 | 20 / 20 | inventivapharma | running |
| GPCR | 1 | 18 / 18 | 21 / 21 | structuretx | running |
| ABSI | 1 | 16 / 16 | 20 / 20 | abscibio | 初始化中，尚未正式启动 |
| KOD | 1 | 24 / 24 | 21 / 21 | 文件为空，保留为空 | 初始化中，尚未正式启动 |

所有规则通过结构、语言、正则编译及64KiB限制检查，重新读取确认 `massive_l2 == l2` 且其余内容与输入一致。这个检查不等同于已评估真实相关性精确率/召回率。

原先每家13个待词绑定现在 enabled / polling.enabled 均为true，其他已有启用绑定保持。没有增加或删除任何绑定，四个排除源及Barron's范围不变；源级周期、身份和ticker状态没有更改，不需重启服务。KOD/ABSI的进行中初始化候选配置同步词表v1及全部绑定开关，正式激活不会被旧无词快照覆盖；没有替用户重启初始化或提前启动监测。KOD没有配置账号，因此源绑定启用不代表存在KOD的X账号监控规则。

重复执行后四份词表和两个候选仍v1，switch_changes为空。私有输入与变更前备份保存在服务器受限目录，原始词表未放入Git；仓库仅记录输入SHA256、组数、版本和开关回执。

可重复操作脚本：`scripts/ops/apply_biopharma_expansion_terms.py`。本次只执行既有配置owner，没有发布新业务镜像。证据：[research/biopharma-terms-20261204/](research/biopharma-terms-20261204/)，包括activation、idempotent及Collector实际执行版本核验。
