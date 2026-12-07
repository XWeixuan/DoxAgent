# 消息源精益修复执行记录

日期：2026-12-07；时间使用北京时间。代码、生产发布与验收均已留痕；访问未通过的部分明确列为未恢复。

## 已执行与当前边界

- S&P Global Energy / Metals & Mining 保持禁用，ALM/UAMY/USAR 绑定已解除；未重新启用或删除历史。
- 第一批 Barron’s 已发布并通过超过 30 分钟生产观察。三个新闻频道及 20 秒目标周期均保留；ASTS 后续完成初始化，最终按 20 个运行 ticker 复核。
- MarketWatch 正文存在订阅访问阻塞；用户已回复暂时无法完成登录，保留既有 Profile/页面，不计为恢复。
- 第二批 TechNews/Nautilus 已通过超过 30 分钟观察；Via Satellite 的 SG 调整验证不通过，已撤回。第三批代码已发布并完成最后 32 分钟观察。
- **尚未全部恢复：** Via、NIST CSRC、Telecoms、EU 原 HTTP/BODY 仍有访问限制；FCC 仍有上游长尾及偶发失败。未删除这些入口、缩减绑定或关闭错误提示来制造成功。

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

截至约 21:07，20:05:32 后自然进入生产的 Barron’s 7 篇新记录全部为 READY/FULL，包含新闻稿和原站新闻；发现到首次 BODY 结果均值 6.66 秒、P95（nearest rank）8.55 秒。样本直接来自 live_articles 的 first_seen_at / initial_result_at，未人工注入消息；该统计不包含站点首发到发现的时间，不能写成首发端到端延迟。

截至 23:09 的追加复核已有 **19 篇新记录**：Barron’s 原站 17 篇的首个结果均为 FULL；另外两篇最终域是 MarketWatch，均为 UNAVAILABLE，属于尚未登录的独立阻塞。17 篇首个 FULL 结果耗时均值 **7.34 秒、P95 9.19 秒**；发现到首次真实 HTTP 发送（initial_request_at）均值 3.53 秒、P95 6.14 秒，包含准备和准入，不能简单命名为纯队列时间。first_fetch_at 可随后续重验轮次变化，本轮没有把重验时钟误算成首轮长时间排队。

## 第二批：行业路由与运行纠偏

TechNews 仅调整两个列表入口为既有 SG，保留分类补充页面、两个分类和原周期。生产 Collector 中完整适配器对照取得 44/40 条，supplement.pending=false；正式正文读取器对真实台积电稿取得 FULL、918 字符。BODY 路径原本直连可用，因此没有同步改动正文路由。

Nautilus 的实际适配器为 NewswireRSSAdapter，使用 binding.source_parameters.http_routes，并非 feed_http_routes。沿已有路由能力扩展该源参数声明，源及绑定一次原子更新，版本 2→3，固定既有 SG；不修改通用 RSS 架构。正式 body_v2.2 经既有 Site Access 返回 FULL、11,983 字符；不因旧兼容 body_v2.1 超时改写生产正常路径。保留 IONQ 绑定；实际 Feed 是 Nautilus Biotechnology，主体关联仍应由业务决定，未擅自删除或改成另一家公司。

**Via Satellite 的原路由方案未通过验证。** SG 初始三个分类均 200/30 条，但正常负载几分钟后再次收到 Varnish/Obolus 的 Checking connection 403；原 US 也出现先成功后复发。两出口同原接口、现有客户端的有限对照证实拒绝并非单纯 JSON 解析错误。分别带/不带 Cache-Control:no-cache 仍为 403，未认定该请求头是根因。403 的具体频率阈值或信誉触发条件尚未证实。

因此已撤回 Via 的 SG 列表/BODY 变更，保留原 US、三个分类、30 条预算及真实失败提示。没有继续增加出口重试、临时新建 Chrome 或用不等价 RSS 缩小覆盖来制造成功。此项必须保留未解决，不计第二批恢复成果；后续若要采用浏览器验证，需要先证明正常身份的持续接口可用性及资源成本，不能沿用单次 200 的推断。

第二批首次发布 c706b4bb7，随后以 de54312ce 撤回 Via 调整；两次均按发布 Owner 对当前角色镜像局部覆盖。最终 Collector 为 sha256:d3854b7846f0967037576c87f76fc9f78e2740ee855425cce7c702a806002c4b；BODY 为 sha256:011b65c30d94f740eec8f1bef33f6f71165b9ca084eda4399a3dffd7415c0e04。TechNews/Nautilus 修复仍保留。测试相关列表、Space 与绑定回归共 133 项通过；旧周期表断言改为 schema 3 当前 HEAD、小时统计及待交付消息断言，未恢复旧表或增加逐轮数据库写入。

最终观察窗口 **20:54:34–21:28:52，共 34 分 18 秒**：TechNews 203 轮/406 个物理请求、Nautilus 102 轮/102 个请求，新增失败与延后均为 0，聚合实际周期约 20.3/20.2 秒；TechNews 十个逻辑入口（五 ticker × 两分类）均正常，两个分类补充 pending=false。同期 Barron’s 1,931 轮/5,793 个频道请求，零新增失败或延后；S&P 零轮询。Via 305 轮中 289 轮失败，未验收。CTEE 34 轮、WISeKey 102 轮无失败，属于自然恢复，未计为代码修复效果。

## 第三批：FCC、NIST 与新增 ASTS 入口

FCC 执行核验纠正了原排查报告的一个假设：`keys` 是全站搜索框字段，EDOCS 快速搜索表单实际使用 `search`，提交后 303 到规范 GET 结果页。轮询直接请求该 GET，不每轮取表单或提交 POST。旧 `title` 被忽略会返回无关全站公告，故校验结果页 Full Text Search 条件与配置主体一致；仅有 `No results` 文本不能算有效空结果。

解析器适配 `article.edoc--search-result`、`div.edoc-title`、Released 日期和附件。官网日期展示仅到日，即使 datetime 带 12:00，也按 DATE 保留精度；同一文档的 PDF/Word/Text 是副本，优先 PDF，不重复下载三个格式。Rocket Lab/Iridium 的真实结果页各解析 10 条。保留原单页预算，不扩展为全库历史补抓；官网原生结果并非严格时间排序，本轮不宣称已验证全部最新公告召回。每个 ticker 两个 EDOCS HTML 请求局部使用已验证 SG；其余 ECFS/ICFS 查询与原 BODY 路由不变。正常 BODY 读取真实公告与 DA-26-985A1.pdf 返回 FULL、15,244 字符，附件 15,125 字符。

首次第三批发布 180f82494 后，正确 EDOCS 查询仍在旧 8 秒传输/12 秒两次请求总预算中发生无首包超时。ASTS 此时完成初始化，实际 FCC 已为两 ticker/12 查询、Barron’s 为 20 ticker。没有修改绑定来回避这部分负载。最终局部修正为 EDOCS **一次、最多 20 秒**原生搜索；其他 Publisher 默认预算、Collector 总截止、共享 24 HTTP 槽及源并发均不变。正常负载随后记录到 9.48 秒首包的合法响应，支持延长该单次请求，而不是继续重复启动同一搜索。12 个查询均已取得有效基线，正式观察从 21:51:39 开始。

第三批第二版提交 963f427bb20eb33d9fecaea222f27552d8486fab，仅覆盖 Collector 六个相关文件；这一版 BODY 未重启。追加路径回归分别为 119 项与 58 项通过，含默认超时不改变、EDOCS 只发一次和既有容量行为；Barron’s 专项 25 项通过。测试集合有交叉，不相加当作独立用例数。

继续观察暴露了本轮实现的遗漏：内层 20 秒仍被列表适配器外层 12 秒截止截断。因此 21:51:39 的窗口不能算最终超时修复验收。同步修正外层 EDOCS 截止为 20 秒，其他 parser 仍用原预算；新增完整 `_one → _primary → space_http → HTTP` 路径回归，模拟搜索超过通用外层截止仍成功，避免只测试底层参数。完整列表/Space/新增回归 **122 项通过**。提交 43332c5585cbb5d29a0ad7c8fc70c85645abdca3，只覆盖 Collector 的 public_listing.py，未再次重启 BODY。随后已记录 Rocket Lab 搜索 **17.35 秒 HTTP 传输仍成功**，证实未再被外层 12 秒截断；该次总耗时 25.41 秒，包含 8.03 秒准入等待。

另一个实际负载问题来自 ASTS 启用后 12 个查询共用原源内 2 槽。八个短 API 网络仅 0.2–1.7 秒，准入却等待 7–23 秒，被两条长搜索挤占。这里对原方案“不扩槽”作了有证据的局部调整：**只将 FCC 源内并发 2→3**，使短 API 可与原有两条搜索连接并行；全局普通 HTTP 24 槽、单发布域 2 连接、查询集合和既定轮询目标均不变，不新增 Chrome/服务。通过既有控制面按版本 CAS 更新源 1→2，两个绑定仍为 20 秒；私有备份为服务器 `source-reliability-20261207/fcc-before-capacity.private.json`。

配置生效后，同一批短 API 的准入降至约 0.52–2.40 秒。EDOCS 自身仍有约 9–17 秒网络阶段及发布域内等待，个别完整查询超过 20 秒，不能把“配置 20 秒”写成“全部查询实际都在 20 秒内刷新”。本轮保留发布域并发边界，不继续增加站点连接制造更高瞬时负载；实际周期与剩余超时按最终窗口报告。

NIST 在第二批稳定窗口持续复发：1,214 个逻辑物理工作周期、1,348 次请求引用中有 238 次失败。新证据包含 CSRC 公共入口真实 503、响应正文 `No server is available`，同出口新客户端同样复现；SG 对照亦有超时，不能将问题归为连接池失活或认定换出口即可恢复。

另已证实四 ticker 的相同三个公开 URL 被独立相位调度，既有 2 秒复用不能覆盖一个 20 秒周期。因此复用现有 Collector 多目标交付，将相同 FEED 合并为三个物理工作；保留四 ticker、20 秒周期、BY_TICKER 业务模式和各自下游判断。迁移仅退休旧物理成员，保留原检查点和历史；不新增缓存服务、调度器、槽位或重试。正常请求预算从最多 12/20 秒降为 3/20 秒，是去除已证实的重复请求，不能据此声称站点 503 一定消失。

NIST 的 CSRC 入口来自前一日扩展提交 123c39984，当时记录过 GET 列表 18 条、正文 FULL 1,078 字符。因此不是前次发布未落地；既定 US 路径在后续运行中不能持续访问。同时 LAES/QUBT 的新增订阅使相同公共入口的独立轮询增多，原 2 秒请求合并没有覆盖错开的调度相位。

为区分出口与站点问题，有限对照发现直连最初连续四次取得 200/18 条，其中三次按 20 秒节奏运行，于是试行仅 CSRC 固定直连，News/CHIPS 原 SG 只读 POST 不变。该路径共用于 BODY，候选期间真实正文返回 FULL、1,078 字符；这只证明该次正文有效。正式负载随后复发，实际 EnergyAdapter 的三组长驻/新客户端对照共六次为 **五次 503、一次超时**；不是换新客户端就能恢复，也没有 ETag/Last-Modified 条件头差异可解释。

因此按原方案撤回 CSRC 列表/BODY 的直连尝试，恢复原 US GET，不把短暂 200 或单次 FULL 写成恢复。最后只保留有独立价值的公共入口去重；CSRC 访问问题仍未解决，两个其他 NIST 入口正常时继续交付，不屏蔽失败入口。其唯一根因尚不能进一步归结为 IP 频率、上游后端或具体风控规则，不盲目清池、换 Profile、重试或删订阅。对应撤回提交 bce47d9f19e115258445473c0b3e7088267b73f4；BODY 的 energy_sources.py 已恢复原字节哈希 0939e9920deb3728585cd5a498b5b6ba78f8d68b3093ace6a428e87dad41d02b。

定向测试覆盖真实 FCC 卡片、查询未应用/挑战页不能空成功、合法空结果、日期精度、四个原查询路由保留，以及 NIST 四订阅交付、旧成员退休/历史保留、重启和解绑。相关 Space、Collector、Benzinga、多目标存储回归共 68 项通过。

Energy/Quantum/定向回归最终 **79 项通过**。过程中发现两个既有测试债务：NIST 新增 CSRC 后总入口应为 33 而非 32；Windows 读取 UTF-8 页面需显式编码。只修正测试契约，未删去入口或修改业务输出以迎合旧断言。

### 全局复核补出的 ASTS 两个入口

复核当时 142 个有运行工作单元的消息源，发现 ASTS 刚完成初始化后的 EU Council、Telecoms 问题。原 ASTS 开发报告已明确这些访问限制；初始化阶段未实采，不能把此前不报失败当作已验证正常。

- EU Council：真正的程序错误是 By Ticker 的 PollContext 没有 SharedPollContext.force_refresh 字段，导致 RSS 回退在请求前异常。改为缺省 False，完整适配器回归取得三个 category=Space 项目；生产已确认 rss_fallback_available=true，原错误中不再有 AttributeError。89 项相关回归通过。HTTP 仍 403，原报告亦记录正文 403；保留 HTTP_LISTING_FAILED_RSS_FALLBACK / PARTIAL，不把可用 RSS 回退当作原专题及正文全部恢复。官方 RSS 为 20 条全站窗口，未改用无标签全站新闻或虚构历史覆盖。
- Telecoms：当前原页有 TLS 失败，正常原生 Satellite `.data` 返回 Cloudflare 403。原开发报告已记录 HTTP/.data/临时正常 Chrome 均未通过，未证明存在可用的 Satellite 列表。解析器拒绝 HTML 壳是正确行为，不能改成抓取全站 RSS或凭标题猜类别来消红。本轮不新增 Profile/Chrome 或绕验证代码，保留访问阻塞。

EU 程序修复提交 fc41a75cc52b65b5182dee592fd5769526c720a6，仅发布 Collector 的 technology_sources.py；FCC 源内 3 槽配置在重启后保留。最后一轮统一正常负载观察从 **22:47:46** 开始；切换时已有成功不能替代该窗口结果。

## 发布与统计边界

代码已在隔离工作树 DoxAgent-source-audit-20261207 开发并推送 main，生产使用既有发布 Owner 的当前角色镜像作为底层，只覆盖本批相关文件，核验 checked-hash 字节码及源文件哈希。原工作区的其他未提交改动保留，未在远端工作检出上 pull/reset，也未发布无关角色。

最终 Collector 镜像为 sha256:19f4e6b8d10fff880baec78072575df6ceef5e23e4867596406097356036f61a；BODY 为 sha256:bae9a81284a8ac20dcabfdf0de6ba3afea8ff0a997acacf0b40cbe4e85065abd。最终源配置改动为 Barron’s 既有出口集合、Nautilus RSS 路由及 FCC 局部 3 槽；S&P 禁用/解绑保留。未改 Clash 订阅/规则，未新增服务、常驻 Chrome、共享 HTTP 槽或全局重试。

发布会有 Collector 轮询切换空窗，不能算作正常时效样本。现有非 IR 源在切换时会把 CANCELLED 计为失败/partial；20:54:34 快照的八个 Barron’s 非成功入口均明确为 CANCELLED，之后正常轮询恢复，不是八个新的站点 403。历史计数保留，本轮将切换与正式观察窗口分开，不用全天累计失败数宣称源仍持续拒绝，也不将历史数清零制造恢复。

最终核验了 Collector 九个相关模块、BODY 两个相关模块的文件哈希，均符合预期；实际镜像与发布 Owner 受理镜像一致。S&P 仍为版本 2 / disabled / 0 绑定；Barron’s 版本 11 / 20 绑定，Nautilus 版本 3 / SG 路由，FCC 版本 2 / 源内 3 槽，普通 HTTP 配置容量仍为 24。证据见 final-config-and-code.json。

## 最后一轮生产观察：22:47:46–23:20:04

共 **32 分 18 秒**，无再次发布或改配置；覆盖 ASTS 启用后的真实生产负载。

| 消息源 | 周期数 | 请求数 | 有效 HEAD 刷新 | 新增失败 / 延后 | 聚合尝试间隔估算 |
|---|---:|---:|---:|---:|---:|
| Barron’s（20 ticker、三频道） | 1,834 | 5,502 | 1,834 | 0 / 0 | 21.1 秒 |
| TechNews（两共享分类） | 195 | 390 | 195 | 0 / 0 | 19.9 秒 |
| Nautilus RSS | 98 | 98 | 98 | 0 / 0 | 19.8 秒 |
| FCC（两 ticker、12 查询） | 1,106 | 1,307 | 1,074 | 32 / 0 | 21.0 秒 |
| NIST（三公共物理工作） | 293 | 326 | 214 | 79 / 0 | 19.8 秒 |
| CTEE（两 ticker 共用） | 33 | 61 | 30 | 2 / 1 | 58.7 秒 |
| WISeKey | 98 | 99 | 97 | 1 / 0 | 19.8 秒 |
| Via Satellite（三分类） | 293 | 293 | 19 | 274 / 0 | 19.8 秒 |
| EU Council（主 HTTP + RSS 回退） | 97 | 194 | 0（主 HTTP） | 97 / 0 | 20.0 秒 |
| Telecoms Satellite | 97 | 97 | 0 | 97 / 0 | 20.0 秒 |
| S&P（冻结） | 0 | 0 | 0 | 0 / 0 | 不轮询 |

间隔按窗口时长 × 物理工作数 / cycles 估算，受周期计数缓冲边界影响，包含失败/退避；**不是每个入口成功刷新间隔的 P95，也不是文章首发延迟**。NIST/EU/Via 的约 20 秒不能理解成正常成功刷新。Google RSS 同期 2,318 周期、59 次失败，维持既有单查询 429 冷却，不增 Chrome、代理轮换或全局重试。

Barron’s 最后 20/20 ticker 三频道均成功，三个出口各承担 20 个频道；实际聚合约 21.1 秒，相比第一批 19 ticker 时约 19.9 秒略慢。保留 20 秒配置与既有站点节奏，未通过增加请求压力换短期速度。FCC 有效 HEAD 约 97.1%，32 次失败仍保留；它已摆脱搜索/解析契约的持续失败和短 API 被挤占问题，**尚不满足所有查询长期无失败、严格 20 秒成功刷新的承诺**。

NIST 最终仍只有三个物理工作，分别向四 ticker 交付，BY_TICKER 模式及四个绑定保留。79 次失败集中于反复失效的 CSRC 分支及其退避，去重未被当成该分支恢复。CTEE、WISeKey 窗口内有少量真实失败后恢复，未为消除这些记录改写架构；原身份、挑战页和既有恢复机制保留。

23:19:41 的全局复核有 142 个运行消息源、1,072 个必需逻辑单元：1,060 succeeded、12 failed，无 unknown。该瞬时失败为 Via、EU、Telecoms 和 NIST CSRC；稍后的 NIST/FCC 状态会随下一次请求变化，因此以窗口统计和访问边界判断，不能用单次绿灯替代持续验收。正文权限失败另见 MarketWatch，不混入列表成功率。

## 执行后状态与后续条件

| 项目 | 执行前核验 | 状态 |
|---|---|---|
| TechNews | SG 下两个 API 列表及原分类补充页面均有效，结果分别为 44/40 条，补充完成；保留原覆盖 | 已发布，第二批观察通过 |
| Via Satellite | SG 短暂有效后再次 Obolus 403；US 同样复发。Age 仅诊断，未据此判失败 | 变更已撤回，尚未解决 |
| Nautilus RSS | 沿真实 NewswireRSSAdapter、现有 `http_routes` 能力，经 SG 得到 10 条；正式 body_v2.2 正文 FULL、11,983 字符 | 配置已发布，第二批观察通过 |
| FCC EDOCS | 搜索/解析、完整超时路径、源内容量均修复；原四个其他查询与 BODY 保留 | 可采集，仍有少量上游超时；严格 20 秒全查询覆盖未达成 |
| FCC BODY | 现有 US 路由能取得真实公告页面及 DA-26-985A1.pdf；不预设正文也必须切出口 | 真实正文/PDF 已返回 FULL，原路径保留 |
| CTEE | 主、备触发 URL 包括 API 第 1、2 页；恢复代码已使用实际触发 URL。SG/TR HTTP 对照仍 403；最后窗口有两次失败、一次延后后恢复 | 保留原身份、挑战页及恢复，不为偶发记录改写采集方式 |
| NIST | 已合并公共物理工作；CSRC 在长驻、新客户端、代理/直连中均复发 | CSRC 未恢复稳定；保留另外两个正常入口及错误提示，等待可持续的原站/等价官方访问能力，不再反复清池换出口 |
| EU Council | 已修复 By Ticker RSS 回退异常，可取得 Space 项目；主 HTTP/BODY 仍 403 | 不计整源恢复；原站访问恢复后再验正文及专题覆盖 |
| Telecoms | Satellite 原生 .data 当前仍 Challenge 403 | 已有访问阻塞；需正常访问能力持续验证，不能无标签全站 RSS 替代 |
| MarketWatch | 正常 BODY subscription_required，用户暂时无法登录 | 等现有 Profile 完成订阅登录后，用普通业务 BODY 验 FULL；不反复问询或重建 Profile |

证据及后续观察数据存于 `artifacts/audits/source-reliability-execution-20261207/` 和服务器 `/var/lib/doxagent/releases/source-reliability-20261207/`。当前 schema 3 小时计数中，refreshes 可包含部分成功，不能与 failures 简单相加当作周期总数；验收使用独立 cycles 计数，并同时检查三个频道状态。
