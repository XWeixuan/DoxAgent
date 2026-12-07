# 消息源精益修复执行记录

日期：2026-12-07；时间使用北京时间。本文为执行中记录，未完成项目不计为验收通过。

## 已执行与当前边界

- S&P Global Energy / Metals & Mining 保持禁用，ALM/UAMY/USAR 绑定已解除；未重新启用或删除历史。
- 第一批 Barron’s 已发布并通过超过 30 分钟生产观察。三个新闻频道及 20 秒周期均保留。
- MarketWatch 正文存在订阅访问阻塞；用户已回复暂时无法完成登录，保留既有 Profile/页面，不计为恢复。
- 第二批行业源已发布，正在持续观察；Via Satellite 的 SG 调整验证不通过，已撤回。第三批尚未发布。

## 第一批：Barron’s

### 正式修改

1. ticker 路由顺序采用确定性散列，新增/暂停其他 ticker 不再改变既有 ticker 的候选顺序。
2. 三个独立频道在现有三个出口上分摊，三个出口均可用时，每个出口承担约 `19/20=0.95` 次请求/秒。总请求预算仍为 `19×3/20=2.85` 次/秒，不增加同轮跨出口重试。
3. 403 按 ticker 记录 60 秒短期退避；429 至少 300 秒，遵守更长 Retry-After。健康频道正常交付，失败频道准确标记，后续计划轮询再使用可用出口，不把局部拒绝扩大成全部 ticker 冷却。
4. 将反复拒绝的 JP 替换为既有 TR 出口。源版本由 8 升至 9，当前为 SG/DE/TR 三出口；TR 实测 IP 为 185.40.106.84，独立于另两个出口。NL 实测与 JP 同 IP，未当作独立容量重复使用。
5. 复用现有 `SchedulerGroupLimiter / joint admission`，对每个出口设置至少 1 秒的请求间隔，同时保留原源 4 槽、普通 HTTP 24 槽约束。等待出口时不占用共享 HTTP 槽，不新增常驻服务或探测请求。

### 生产观察中的纠偏与业务取舍

首版按 ticker 散列的分配偏斜，且共享出口冷却扩大了局部失败影响；观察发现后，在同一批内改为 ticker 独立冷却。随后，整组 ticker 追随备用出口的方式仍会形成集中负载并伴随 403 复发。因此最终利用原来就独立请求的三个频道进行分摊，再约束单出口请求节奏。新建客户端在同出口也返回 CloudFront 403，未把问题误归于旧 Cookie 或长驻连接池。站点具体拒绝阈值仍未获证实，不能把所有 403 直接等同于 429。

19:58:25–20:03:27 进行了唯一一次约 5 分钟的列表静默窗口，用既有控制面暂停并在一次性脚本的 finally 中按版本检查恢复。源版本 9→10→11，原绑定和长期 20 秒配置保留；其他源继续运行。该窗口单独记录，不计入正常负载验收。

此前出现过 19/19 短时成功，但后续又复发，均未算作最终稳定性验收。需按最终发布后的正常负载窗口判断。

最终验收窗口 **20:05:32–20:36:06，共 30 分 34 秒**：1,754 个完整轮询、5,262 次频道请求，新增失败/延后均为 0；19 个 ticker 三频道全部成功，三个出口各承担一个频道。按小时计数差额计算，聚合实际轮询间隔约 **19.9 秒**。单轮平均总耗时约 10.0 秒，包含出口节奏与等待；各频道仍通过原 on_page 立即交付，不等待全轮结束。该指标不是单篇首发端到端延迟；无自然新稿样本时不宣称新稿时效验收。

### 验证与发布记录

- 加入出口节奏约束后，相关 Collector、频道、分页及新增恢复回归：62 项通过。
- 小样本对照保留全部三个频道：CEG 37/11/9 条，GPCR 14/13/4 条。
- 通过既有组件发布 Owner 覆盖 Collector 的 `barrons_listing.py`、`collection_plane/worker.py`，保留当前生产镜像其他内容；其他服务未随批次重启。
- 第一批最终代码发布提交：`a6f878717cf887202632a2db6956b40162661bb5`。
- 第一批验收时 Collector 镜像：`sha256:462e2700ff8c29df078234367d40c2c2ff107c6b3f2859d7bebdf534f79accd9`，后续批次基于它局部叠加。
- 路由配置私有备份：服务器 `/var/lib/doxagent/releases/source-reliability-20261207/barrons-source-before-tr.private.json`。

### MarketWatch 正文

原错误 `no_authenticated_profile_available` 对应最终发布域 MarketWatch，不是 Barron’s Press Release 全部正文失败。现有专属 `marketwatch-main` 在维护探测中曾取得 3,468 字符 FULL，并经既有接口认证；但是随后使用正常 BODY 请求、保留原始 Barron’s 来源路由时仍明确返回 `subscription_required`。备用身份探测也为 PARTIAL/subscription_required。

因此没有把维护探测的短暂 FULL 当成业务恢复，没有复制 Barron’s Cookie、降低正文认证要求或新增 Profile。已请用户在既有 MarketWatch Profile 完成订阅登录；用户暂时无法处理，此项保留阻塞，不影响其他源继续修复。

另以正常 BODY 请求验证了既有 `dowjones-main`：Barron’s 原站付费稿返回 200 / FULL、6,096 字符，保持 `source:barrons_ticker_news` 范围。未把 MarketWatch 的独立订阅问题扩大为 Barron’s 全站正文失效。

截至约 21:07，20:05:32 后自然进入生产的 Barron’s 7 篇新记录全部为 READY/FULL，包含新闻稿和原站新闻。发现到首次抓取启动为 0.243–0.559 秒；发现到首次 BODY 结果均值 6.66 秒、P95（nearest rank）8.55 秒。样本直接来自 live_articles 的 first_seen_at / first_fetch_at / initial_result_at，未人工注入消息；该统计不包含站点首发到发现的时间，不能写成首发端到端延迟。

## 第二批：行业路由与运行纠偏

TechNews 仅调整两个列表入口为既有 SG，保留分类补充页面、两个分类和原周期。生产 Collector 中完整适配器对照取得 44/40 条，supplement.pending=false；正式正文读取器对真实台积电稿取得 FULL、918 字符。BODY 路径原本直连可用，因此没有同步改动正文路由。

Nautilus 的实际适配器为 NewswireRSSAdapter，使用 binding.source_parameters.http_routes，并非 feed_http_routes。沿已有路由能力扩展该源参数声明，源及绑定一次原子更新，版本 2→3，固定既有 SG；不修改通用 RSS 架构。正式 body_v2.2 经既有 Site Access 返回 FULL、11,983 字符；不因旧兼容 body_v2.1 超时改写生产正常路径。保留 IONQ 绑定；实际 Feed 是 Nautilus Biotechnology，主体关联仍应由业务决定，未擅自删除或改成另一家公司。

**Via Satellite 的原路由方案未通过验证。** SG 初始三个分类均 200/30 条，但正常负载几分钟后再次收到 Varnish/Obolus 的 Checking connection 403；原 US 也出现先成功后复发。两出口同原接口、现有客户端的有限对照证实拒绝并非单纯 JSON 解析错误。分别带/不带 Cache-Control:no-cache 仍为 403，未认定该请求头是根因。403 的具体频率阈值或信誉触发条件尚未证实。

因此已撤回 Via 的 SG 列表/BODY 变更，保留原 US、三个分类、30 条预算及真实失败提示。没有继续增加出口重试、临时新建 Chrome 或用不等价 RSS 缩小覆盖来制造成功。此项必须保留未解决，不计第二批恢复成果；后续若要采用浏览器验证，需要先证明正常身份的持续接口可用性及资源成本，不能沿用单次 200 的推断。

第二批首次发布 c706b4bb7，随后以 de54312ce 撤回 Via 调整；两次均按发布 Owner 对当前角色镜像局部覆盖。最终 Collector 为 sha256:d3854b7846f0967037576c87f76fc9f78e2740ee855425cce7c702a806002c4b；BODY 为 sha256:011b65c30d94f740eec8f1bef33f6f71165b9ca084eda4399a3dffd7415c0e04。TechNews/Nautilus 修复仍保留。测试相关列表、Space 与绑定回归共 133 项通过；旧周期表断言改为 schema 3 当前 HEAD、小时统计及待交付消息断言，未恢复旧表或增加逐轮数据库写入。

最终观察窗口 **20:54:34–21:28:52，共 34 分 18 秒**：TechNews 203 轮/406 个物理请求、Nautilus 102 轮/102 个请求，新增失败与延后均为 0，聚合实际周期约 20.3/20.2 秒；TechNews 十个逻辑入口（五 ticker × 两分类）均正常，两个分类补充 pending=false。同期 Barron’s 1,931 轮/5,793 个频道请求，零新增失败或延后；S&P 零轮询。Via 305 轮中 289 轮失败，未验收。CTEE 34 轮、WISeKey 102 轮无失败，属于自然恢复，未计为代码修复效果。

## 第三批：FCC 与 NIST（开发完成，待发布验收）

FCC 执行核验纠正了原排查报告的一个假设：`keys` 是全站搜索框字段，EDOCS 快速搜索表单实际使用 `search`，提交后 303 到规范 GET 结果页。轮询直接请求该 GET，不每轮取表单或提交 POST。旧 `title` 被忽略会返回无关全站公告，故校验结果页 Full Text Search 条件与配置主体一致；仅有 `No results` 文本不能算有效空结果。

解析器适配 `article.edoc--search-result`、`div.edoc-title`、Released 日期和附件。官网日期展示仅到日，即使 datetime 带 12:00，也按 DATE 保留精度；同一文档的 PDF/Word/Text 是副本，优先 PDF，不重复下载三个格式。Rocket Lab/Iridium 的真实结果页各解析 10 条。保留原单页预算，不扩展为全库历史补抓；官网原生结果并非严格时间排序，本轮不宣称已验证全部最新公告召回。两个 EDOCS HTML 请求局部使用已验证 SG；另外四个 ECFS/ICFS 查询与原 BODY 路由不变。正常 BODY 读取真实公告与 DA-26-985A1.pdf 返回 FULL、15,244 字符，附件 15,125 字符。

NIST 在第二批稳定窗口持续复发：1,214 个逻辑物理工作周期、1,348 次请求引用中有 238 次失败。新证据包含 CSRC 公共入口真实 503、响应正文 `No server is available`，同出口新客户端同样复现；SG 对照亦有超时，不能将问题归为连接池失活或认定换出口即可恢复。

另已证实四 ticker 的相同三个公开 URL 被独立相位调度，既有 2 秒复用不能覆盖一个 20 秒周期。因此复用现有 Collector 多目标交付，将相同 FEED 合并为三个物理工作；保留四 ticker、20 秒周期、BY_TICKER 业务模式和各自下游判断。迁移仅退休旧物理成员，保留原检查点和历史；不新增缓存服务、调度器、槽位或重试。正常请求预算从最多 12/20 秒降为 3/20 秒，是去除已证实的重复请求，不能据此声称站点 503 一定消失。

定向测试覆盖真实 FCC 卡片、查询未应用/挑战页不能空成功、合法空结果、日期精度、四个原查询路由保留，以及 NIST 四订阅交付、旧成员退休/历史保留、重启和解绑。相关 Space、Collector、Benzinga、多目标存储回归共 68 项通过。

## 后续批次的已核实执行条件

| 项目 | 执行前核验 | 状态 |
|---|---|---|
| TechNews | SG 下两个 API 列表及原分类补充页面均有效，结果分别为 44/40 条，补充完成；保留原覆盖 | 已发布，观察中 |
| Via Satellite | SG 短暂有效后再次 Obolus 403；US 同样复发。Age 仅诊断，未据此判失败 | 变更已撤回，尚未解决 |
| Nautilus RSS | 沿真实 NewswireRSSAdapter、现有 `http_routes` 能力，经 SG 得到 10 条；正式 body_v2.2 正文 FULL、11,983 字符 | 配置已发布，观察中 |
| FCC EDOCS | 真正快速搜索是 `/edocs` 的 `search` 字段，表单 303 生成 GET 结果地址。Rocket Lab/Iridium 分别命中 26/919 条；`keys` 是全站搜索字段，已排除 | 待修复查询和解析器 |
| FCC BODY | 现有 US 路由能取得真实公告页面及 DA-26-985A1.pdf；不预设正文也必须切出口 | 保留原正文路径，后续验收 |
| CTEE | 主、备触发 URL 包括 API 第 1、2 页；恢复代码已使用实际触发 URL。SG/TR HTTP 对照仍 403。后续稳定窗口内自然恢复，未新增失败 | 保留原身份与挑战页，不为历史失败改写采集方式 |
| NIST | 同一公共入口存在多个 ticker 工作单元与不同实际响应时间；2 秒复用不能保证整轮只请求一次。Barron’s 稳定观察同期仍持续产生新失败 | 局部合并相同公共入口的物理工作，保留各 ticker 订阅与独立下游判断；不臆断连接池失活 |

证据及后续观察数据存于 `artifacts/audits/source-reliability-execution-20261207/` 和服务器 `/var/lib/doxagent/releases/source-reliability-20261207/`。当前 schema 3 小时计数中，refreshes 可包含部分成功，不能与 failures 简单相加当作周期总数；验收使用独立 cycles 计数，并同时检查三个频道状态。
