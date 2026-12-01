# 消息源全局根因修复与业务决策报告

日期：2026-12-01（北京时间）。状态：代码与配置修复已发布；十分钟观察结果及未解决项见下文。

## 修复范围与结果口径

本轮处理全局采集链路、Barron’s、新纳入监测的 ticker、商务部公告，以及代理连通性。UAMY 按本轮用户确认保留现有绑定；SECZ、USAR 的既有自定义定位继续优先。暂停监测的 ticker 不重新启用。

“恢复”以真实列表响应、解析和持久采集记录为准。测试通过、容器存活、HTTP 200、代理测速成功均不能单独代表业务恢复。单个共享源向多个 ticker 扇出造成的失败数量，不等于同样数量的网络故障。

## 根因与最终修复

| 问题 | 线上证据 | 最终处理 |
|---|---|---|
| 共享 HTTP 容量与新增监测规模不匹配 | 当前配置约 22.7 次物理请求/秒；实测请求平均网络服务时间约 0.58 秒。7 个槽位前等待队列达 211–299 个；部分 Benzinga 请求准入约 44 秒，网络仅约 0.3–0.7 秒 | 有界 collector HTTP 槽位调整为 24；保留各源/站点并发限制、BODY 与 Chrome 的独立预算、原轮询周期及45秒操作期限 |
| Benzinga 查询语义与容量同时不合理 | 使用 topics 搜索 ticker 文本，空结果再查 primaryTickers；19 个 ticker /15 秒的需求已超过旧1秒发送间隔，二次查询进一步加重排队 | 使用官方 tickers 参数，一次覆盖主/次 ticker 关联；空列表正常结束。当前凭据返回250次/秒、4000次/分钟限额，据此将本源最小间隔改为0.25秒，仍串行发送 |
| 新 ticker 定位缺失、局部旧映射遮蔽默认映射 | ALM/UAMY Investing 缺定位；UAMY InvestorsHub 错用 NASDAQ 默认路径。旧 binding 自带十个 ticker 的局部映射，使新全局映射无法生效 | 补充核实后的 ALM/UAMY 定位，合并全局与 binding 映射；显式 listing_url 和运营覆盖保持最高优先级。UAMY InvestorsHub 使用 NYSE |
| Tom’s Hardware 有效 RSS 被错误拒绝 | 真实 RSS：200、约4,141,716解压后字节、50条；传输4MiB与解析后4,000,000字节限制不一致 | 统一该源传输、解压后正文和 XML 检查预算为8MiB；其他 RSS 预算保持原值，ContextVar 用后复位 |
| Barron’s 公开 HTTP 路径不稳定，三频道重复占用浏览器预算 | 德国出口返回约465KB的403 HTML；固定直连短时成功后也复发403，随后转入浏览器排队。单频道浏览器捕获约1.8–2.2秒；旧45个单元/20秒与站点预算不匹配 | 撤下不稳定的公开 HTTP 路径。复用原持久 Chrome/原身份，一次并行抓 Barron’s、Other Dow Jones、Press Releases；每ticker一个HEAD，45→15个浏览器单元。每频道40条、20秒周期不变，仍排除 IBD。仅报价页本身200且无Challenge/登录提示时，API单次403保留原锚点；本次请求仍失败，真实Challenge、登录、401/429继续原恢复路径 |
| IBKR 单请求故障扩大成全端点故障 | LIVE 真实握手、provider发现及 MU/SECZ 新闻回调正常；某 ticker 超时仍可能保持连接，但旧路由会将端点冷却并切换到不可用 PAPER | 路由仅承担端点选择与握手，连接恢复由单一锁串行执行；正常 ticker 请求在恢复连接后并发，不再将单请求失败当连接故障。保留1秒发送间隔，复用已有需求自适应并发，上限4 |
| IBKR 请求协议与列表/BODY职责混杂 | 紧凑日期请求存在超时；官方横杠日期、单结束时间查询实际返回新闻。列表还等待共享 SDK 正文下载池，可能耗尽45秒列表预算 | 使用官方日期格式及单 endDateTime，继续原本地时间范围过滤。真实 historicalNewsEnd 确认列表；正文走既有异步下载/持久捕获回调，捕获成功才ACK，待捕获前保留原增量检查点 |
| 多请求采集凭据被误判 | IBKR 混合回调、SEC 初始化映射或辅助8-K正文会与真正列表响应混在一起，形成 UNPROVEN_LISTING | IBKR 显式关联本轮已完成 SDK 回调的真实传输ID；SEC 映射标 metadata、辅助正文标 article，仅 submissions 响应更新列表凭据 |
| 商务部公告代理 TLS 失败 | 多个 Flower/SSRDOG 出口 TLS 阶段失败，同机直连返回有效公告列表 | 用户本轮明确批准后，列表和 BODY 固定改为 server-direct；三个绑定已取得自然采集成功。真实 BODY canary：200、FULL、1487字符 |

Benzinga 参数依据：[官方 News API 文档](https://docs.benzinga.com/api-reference/news-api/get-news-items)。IBKR 日期参数与结束回调依据：[官方 Historical News 文档](https://www.interactivebrokers.com/docs/tws-api/doc/news/historical-headlines)。协议调整同时做了真实 SDK 对照，并非仅按文档推断。

## 重要业务决策与取舍

1. **按当前实际负载修复容量，不通过降低轮询频率消除红灯。** 24是当前观测负载下的有界网络容量，不是未来无限扩展的承诺。站点和源的限流、正文完整性及新鲜度门槛继续生效。
2. **Barron’s 选择已有持久浏览器合批。** 公开 HTTP 在不同固定出口均出现复发，继续更换出口或增加重试不能解决根本问题；原浏览器已有同源三频道并行采集能力，合并调度单元即可降低租用/排队开销。未增加 Chrome 实例，也未迁移用户 Profile、Cookie 或人工 Challenge 页面。
3. **Benzinga 以 ticker 关联查询为准。** 用文本搜索再回退到仅主 ticker 查询，既增加请求，也不等同于全部 ticker 关联。新方案包含次 ticker 关联，空结果不会被当成故障或追加请求。
4. **列表健康与正文完成分开确认。** IBKR 必须收到真实结束回调才能确认列表，正文仍需完成原下载和持久捕获。未把正文等待、未完成正文或无回调伪装为 FULL；后台捕获前不推进丢失待补正文的增量检查点。
5. **保留用户选择和已核实运营覆盖。** UAMY 保留本轮确认的现有绑定；未覆盖 SECZ/USAR 自定义URL，未恢复暂停 ticker，未改变行业源的 ticker/分发语义。
6. **商务部直连是经用户确认的策略变更。** 原开发记录要求必须代理，故先验证并说明冲突，再按本轮批准同步修复列表与正文，而不是只改列表使界面变绿。
7. **不以更窄的 RSS 静默替换 S&P 的原业务范围。** 官方 Metals RSS 可用但只有最新5条新闻，原搜索范围还包括 Infographic；公开文章实测也403。仅切换列表既无法证明原覆盖，也不能恢复正文，因此保留真实失败并单列待解决项。
8. **保持轻量。** 不增加额外防漏扫描、重复全量核验、反检测框架、出口轮换或新的调度系统；复用已有预算、锚点、SDK回调和控制面更新能力。重要代码修改已追加根目录 changelog。

## 代理与主机检查

远端最初逐一从实际容器网络验证18080–18086路径，HTTPS控制请求均成功；因此本轮大量 Timeout 不能统称为“Flower额度未恢复”。特定站点403、商务部 TLS 拒绝和共享排队均有独立证据。

本地运维随后出现目标路径差异：Flower 线路能读取 SSH 控制站点的 banner，却无法取得腾讯云目标的 SSH banner；独立 SSRDOG 新加坡路径成功登录并继续发布。采用隔离监听完成本轮运维，全局代理选择未变，临时测试的专用 RDP selector 已恢复原选择。**Flower 到该腾讯云目标的22端口路径仍存在不可达现象，不能宣称所有路径均恢复。**

主机同期曾出现1分钟负载约222、5分钟负载约345，8个vCPU利用率接近100%，运行队列约47–56；约10GB内存仍可用，不能据此直接诊断OOM或内存泄漏。此类争用会增加浏览器和业务处理延迟，本轮未停止其他活跃研究/交易任务，未通过重启整机或清除Profile处理该风险。另按合批任务量，将原 dowjones-main 身份并发由2调整为4，最小间隔500ms不变；全局浏览器8、BODY2不变，未新增实例。该调整经控制面CAS并保留回滚前配置。

## 发布与测试

采用当前运行镜像为基底的不可变小范围覆盖。生产已有战略材料源及其他会话的功能保留；未用本地旧整包覆盖生产。

- 主体 collector 修复及商务部路由已发布；BODY只同步商务部目录路由。
- 最终 Barron’s 合批与 IBKR 列表/BODY解耦版本：`6b0ec541f1298b02569a1c3fea17db4358e44624`。
- 最终 collector 镜像：`sha256:1dfe06e796d371b3d8d7ca15579f2d9875533524af213461a0c74ba023a59304`。
- Site Access 锚点修复：`4d95731d5db811b96c2e2ad0469e8f86ff7ec8ef`；镜像 `sha256:43adac465760b1e31c8e67681ec5d8ab2f1a1e9972c0f0e80b4194d4e70b7d13`。
- 商务部 BODY 镜像：`sha256:85dc66572c62038491f1fa8cb146870896efff452f26b6e6c87a899ba91f7f99`。
- 代码发布分支：`codex/message-source-root-repair-20261201`。与本轮无关的工作区修改未纳入提交。
- 前一批相关回归70项通过；最终路径相关17项通过，含慢BODY不阻塞列表、捕获后ACK、连接恢复竞态、ticker故障隔离、三频道一次捕获和真实多响应凭据关联。

## 观察与性能统计

最终自然观察窗口为北京时间19:06–19:16（UTC11:06–11:16）。只读取持久化记录，不在窗口额外触发采集；此前18:34–18:44的中间观察发现Barron’s复发，已用于追加修复，不冒充最终验收。空样本标NA，不视作0秒或100%成功。

补充回归：Barron’s/分页边界18项通过；原生捕获测试25项通过。完整原生测试另有1项Yahoo锚点导航计数断言失败（期望1次、实际2次），属于本轮未修改的Yahoo路径，未隐去或宣称全量测试通过。


最终窗口 2026-12-01T11:06:00+00:00 至 2026-12-01T11:16:00+00:00；快照 2026-12-01T11:16:34.896655+00:00。114个实际轮询源，结束快照 638/697 个必需单元成功，108 个源全部必需单元成功。仍有 6 个源存在当前失败，**尚未达到全部消息源稳定恢复的目标**。

当前仍失败：`barrons_ticker_news` 15/15, `ibkr_news` 4/19, `investing_ticker_news` 5/15, `google_news_search_rss` 17/17, `bloomberg_massive` 15/30, `spglobal_metals_mining` 3/3。

|源|结束成功单元/必需|窗口成功/失败逻辑周期|失败原因|物理采集操作|有效刷新均值/P95|修复前刷新均值|
|---|---:|---:|---|---:|---:|---:|
|`access_newswire_massive`|19/19|380/0|—|20|30.00/30.51|30.11|
|`airspaceforces_space`|1/1|30/0|—|30|19.99/20.38|30.56|
|`ans_nuclear_newswire`|1/1|30/0|—|30|20.00/20.34|30.63|
|`army_news_releases`|1/1|30/0|—|30|20.00/20.66|30.57|
|`army_news_rss`|1/1|30/0|—|30|20.00/20.46|30.56|
|`aviationweek_rocketlab`|1/1|30/0|—|30|19.99/20.33|30.51|
|`aviationweek_rss`|5/5|50/0|—|50|60.01/60.43|59.76|
|`aws_platform_marketplace_rss`|3/3|90/0|—|90|20.00/20.46|30.67|
|`bankingdive_fintech`|1/1|30/0|—|30|20.00/20.38|30.59|
|`barrons_ticker_news`|0/15|64/386|SiteAccessError:366, site_queue_timeout:20|450|20.29/24.43|35.28|
|`benzinga_news`|19/19|760/0|—|760|15.00/15.52|36.81|
|`bleepingcomputer_crypto`|1/1|30/0|—|30|20.01/20.67|30.56|
|`bloomberg_massive`|15/30|735/465|BLOOMBERG_LATEST_FAILED:465|80|22.78/89.65|NA|
|`breakingdefense_space`|1/1|30/0|—|30|20.00/20.57|30.82|
|`businesswire_massive`|19/19|361/19|HTTP_LISTING_FAILED_RSS_FALLBACK:19|20|31.69/60.38|31.63|
|`calcalist_search`|3/3|30/0|—|30|60.00/60.60|NA|
|`canary_media`|2/2|60/0|—|30|19.99/20.21|30.56|
|`cftc_press_releases`|1/1|30/0|—|30|19.88/20.61|30.53|
|`cftc_trading_rules`|2/2|60/0|—|60|19.99/22.30|30.69|
|`coindesk_crypto`|6/6|180/0|—|90|20.00/20.70|30.66|
|`cointelegraph_crypto`|3/3|90/0|—|90|20.00/20.30|30.67|
|`corporate_ir_press_releases`|24/24|700/0|—|700|20.56/29.77|30.77|
|`crn_cloud_security_datacenter`|3/3|90/0|—|90|20.00/20.43|30.65|
|`ctee_semiconductor`|2/2|20/0|—|10|59.99/63.42|60.01|
|`darpa_news`|5/5|150/0|—|30|20.02/20.42|30.82|
|`data_center_frontier`|6/6|180/0|—|30|19.96/20.33|30.54|
|`dcd_energy_ticker`|1/1|30/0|—|30|20.00/20.58|30.62|
|`dcd_infrastructure_rss`|2/2|60/0|—|30|20.00/20.42|30.62|
|`decrypt_crypto`|4/4|83/37|HTTP_LISTING_FAILED:37|120|27.94/57.54|43.13|
|`defensescoop_drones`|2/2|60/0|—|60|20.00/20.43|30.69|
|`defensescoop_space`|1/1|30/0|—|30|20.01/20.24|30.53|
|`digitimes_semiconductors`|5/5|50/0|—|10|60.00/60.35|60.03|
|`digitimes_tw_rss`|5/5|150/0|—|30|20.00/20.33|30.60|
|`dla_strategic_materials`|1/1|30/0|—|30|20.01/20.26|30.58|
|`dod_contracts`|2/2|60/0|—|30|20.01/20.29|30.55|
|`dod_materials_releases_contracts`|6/6|180/0|—|60|20.00/20.21|29.78|
|`dod_releases`|2/2|60/0|—|30|20.00/20.23|30.62|
|`doe_critical_minerals`|3/3|90/0|—|90|19.99/20.61|42.60|
|`doe_energy_news`|7/7|210/0|—|120|20.00/20.31|35.98|
|`endpoints_biopharma`|4/4|120/0|—|30|20.01/20.37|30.87|
|`enterprise_apps_official_rss`|5/5|140/0|—|140|21.48/30.14|30.59|
|`etnews_rss`|5/5|150/0|—|30|19.99/20.46|30.62|
|`exchange_infrastructure_press`|2/2|60/0|—|60|20.00/20.34|30.69|
|`exim_news`|3/3|90/0|—|30|19.99/20.25|30.57|
|`fda_release`|12/12|360/0|—|90|20.00/20.27|30.67|
|`fiercebiotech_biotech`|4/4|120/0|—|30|20.00/20.20|30.56|
|`finnhub_company_news`|19/19|380/0|—|380|30.00/30.26|30.84|
|`globenewswire_massive`|38/38|760/0|—|40|30.03/30.96|35.63|
|`google_news_search_rss`|0/17|0/176|TimeoutError:142, publisher_pre_send_timeout:34|176|NA/NA|31.69|
|`huggingnews_rss`|5/5|150/0|—|30|20.01/20.37|30.87|
|`ibkr_news`|15/19|333/46|TimeoutError:46|379|33.21/82.76|58.85|
|`investing_ticker_news`|10/15|262/37|TimeoutError:1, site_queue_timeout:36|299|33.87/62.29|30.27|
|`investorshub_ticker_news`|15/15|299/1|site_queue_timeout:1|300|30.10/34.83|30.30|
|`ionq_nautilus_rss`|1/1|30/0|—|30|20.00/20.31|30.85|
|`ionq_quantum_actors_rss`|3/3|90/0|—|90|20.00/20.31|30.65|
|`iridium_press_releases`|1/1|30/0|—|30|20.00/20.31|30.83|
|`lakehouse_platform_official_rss`|2/2|60/0|—|60|20.00/20.24|30.57|
|`ledgerinsights_news`|2/2|60/0|—|30|19.92/22.47|30.63|
|`marketsmedia_exchanges`|4/4|120/0|—|60|20.00/20.32|30.71|
|`mining_critical_minerals`|6/6|180/0|—|60|20.00/20.77|30.59|
|`mofcom_announcements`|3/3|90/0|—|90|20.00/20.23|NA|
|`nasa_2026_releases`|1/1|30/0|—|30|19.99/20.19|30.55|
|`national_quantum_initiative`|1/1|30/0|—|30|20.00/20.27|30.53|
|`nbis_official_actor_rss`|2/2|60/0|—|60|20.00/20.33|30.63|
|`nist_news`|4/4|120/0|—|120|20.00/20.45|30.65|
|`nrc_event_notifications`|1/1|30/0|—|30|20.00/20.21|30.86|
|`nrc_news_releases`|1/1|30/0|—|30|20.00/20.11|30.85|
|`nro_press_releases`|1/1|30/0|—|30|20.01/20.55|30.61|
|`nsf_news`|1/1|30/0|—|30|20.02/20.49|30.54|
|`occ_newsroom`|1/1|30/0|—|30|20.01/20.53|30.62|
|`optical_systems_official_rss`|1/1|30/0|—|30|19.99/20.22|30.86|
|`power_engineering_energy`|7/7|210/0|—|180|20.00/20.38|30.64|
|`power_magazine_energy`|9/9|270/0|—|270|20.00/20.53|30.66|
|`prnewswire_massive`|19/19|380/0|—|20|30.00/31.44|31.58|
|`quantum_computing_report`|1/1|30/0|—|30|19.98/20.45|30.59|
|`quantum_insider`|3/3|90/0|—|90|19.99/20.50|30.67|
|`quantum_zeitgeist`|5/5|50/0|—|50|59.99/61.33|59.98|
|`register_software_cloud_security`|3/3|90/0|—|90|19.99/20.47|30.65|
|`reuters_site_search`|14/14|140/0|—|140|59.97/62.48|59.97|
|`rg_prediction_markets`|1/1|30/0|—|30|20.01/20.49|30.62|
|`sbcamericas_prediction_markets`|1/1|30/0|—|30|19.97/20.37|30.54|
|`sdxcentral_news`|5/5|100/0|—|20|29.99/32.33|29.99|
|`sec_crypto_newsroom`|4/4|120/0|—|120|20.00/20.35|30.64|
|`sec_edgar`|19/19|1140/0|—|1140|10.00/10.46|10.00|
|`shephard_uncrewed`|1/1|30/0|—|30|20.00/20.39|42.33|
|`sifma_advocacy_press`|4/4|120/0|—|120|20.00/20.41|30.71|
|`siliconangle_ai`|5/5|150/0|—|30|19.99/20.21|30.84|
|`siliconangle_software`|3/3|90/0|—|90|20.00/20.25|30.65|
|`smm_critical_materials`|9/9|264/6|HTTP_LISTING_FAILED:6|90|20.47/20.27|30.68|
|`spacecom_launches`|1/1|30/0|—|30|20.00/20.19|30.57|
|`spacenews_rss`|1/1|10/0|—|10|59.98/61.84|61.10|
|`spglobal_metals_mining`|0/3|0/90|HTTP_LISTING_FAILED:90|30|NA/NA|NA|
|`ssc_newsroom`|1/1|30/0|—|30|19.99/20.99|30.62|
|`stat_biotech_trials`|8/8|240/0|—|60|20.00/20.57|30.67|
|`taiho_press_releases`|1/1|30/0|—|30|20.00/20.20|30.54|
|`technews_hardware`|10/10|300/0|—|60|20.00/20.52|41.38|
|`theblock_crypto`|2/2|60/0|—|30|19.99/21.14|30.62|
|`thedefiant_fintech_regulation`|2/2|60/0|—|60|20.01/20.57|30.55|
|`thefly_ticker_news`|18/18|360/0|—|360|30.00/30.51|31.05|
|`thelec_semiconductors_rss`|5/5|150/0|—|30|20.00/20.34|30.61|
|`tmx_newsfile_massive`|19/19|380/0|—|20|30.01/30.19|33.48|
|`tomshardware_rss`|5/5|150/0|—|30|20.00/20.34|NA|
|`trendforce_news`|5/5|150/0|—|30|20.01/20.33|30.56|
|`trendforce_press_releases`|5/5|150/0|—|30|19.99/20.71|30.54|
|`tzero_press_releases`|1/1|30/0|—|30|20.00/20.31|30.59|
|`unchained_crypto`|6/6|180/0|—|90|20.00/20.39|30.65|
|`unmannedairspace_counteruas`|2/2|60/0|—|60|20.01/23.89|30.71|
|`utility_dive`|2/2|60/0|—|30|20.00/20.47|30.61|
|`venturebeat_ai`|5/5|150/0|—|30|20.01/20.35|30.51|
|`venturebeat_software`|3/3|90/0|—|90|20.00/20.28|30.13|
|`wccftech_hardware`|15/15|450/0|—|90|20.01/20.56|30.66|
|`whitehouse_presidential_actions`|3/3|90/0|—|30|19.99/20.08|30.63|
|`world_nuclear_news`|1/1|30/0|—|30|20.00/20.28|30.54|
|`yahoo_finance_news`|45/45|898/2|UNPROVEN_LISTING:2|900|30.07/30.98|30.00|

前表按逻辑binding/unit计数；共享请求向多个ticker扇出会放大逻辑失败数。物理操作为去重后的physical_run_id，不等于HTTP次数。修复前窗口UTC09:14–09:24，仅比较有效回执间隔；各源样本、热身和负载不同，不能据此宣称实时端到端P95已改善。当天时效表也不能替代匹配队列的发布前后对照。

### 未解决项与验收边界

- Barron’s：三频道采集、重复调度及锚点清理已修复，真实API 403仍会复发；自然轮询有过15/15成功，随后再次失败。主备身份均有真实拒绝证据，未强制激活未通过验证的身份、清除人工维护状态或变更登录Profile。此次不能验收为持续稳定。
- S&P：3个新材料ticker绑定持续public_listing_http_403；官方RSS只能证明5条News可读，不能证明原News+Infographic覆盖，文章也403。未以缩小业务范围或伪造正文消除错误。
- Bloomberg：列表间歇403未根治，未更改原人工Challenge页/自动恢复配置；继续单列外部拒绝。
- Google News：实际429与连接前超时并存，两传输槽被占后后续请求等待。独立同机同路RSS探测200、约1.67秒，其他出口也成功；这说明路径不是完全断网，但不能证明持续频率下无服务端限流。本轮未通过出口轮换绕开429。
- IBKR、Decrypt：仍有单次超时并可自然恢复。IBKR已隔离连接与ticker请求、解耦列表与正文；未将未结束回调当成功。主机高CPU争用与外部响应耗时仍需核对，不能将其仅凭相关性断言为全部剩余超时的根因。
- Flower：额度重置后远端控制HTTPS可用，但本地到腾讯云SSH22路径仍无法取得banner；隔离SSRDOG新加坡路径可用。RDP卡顿尚未完成交互式验收，主机高负载与线路延迟均有证据，不能声称已经根治。

当天长尾：InvestorsHub P95约254.37秒(n=8)、PR Newswire约200.13秒(n=31)、TMX约126.45秒(n=9)、DIGITIMES约85.62秒(n=15)。DIGITIMES BODY 0/16、The Defiant 0/6、Endpoints 0/6为明确未FULL样本，不能因列表正常忽略。没有同口径发布前对照，因此这些是需要关注的现状，不能定性为本轮造成的回退。

### 已明确恢复的重点路径

最终十分钟：Benzinga 760个逻辑周期全部成功，刷新均值15.00秒；商务部90个全部成功，20.00秒；Tom’s150个全部成功，20.00秒。InvestorsHub结束15/15成功，299次成功、1次排队超时，刷新30.10秒。新ticker定位修复已经生效，但Investing共享排队仍导致5个单元结束时失败，不能把定位正确等同于全源持续正常。

## 今日各源实际时效性能

统计北京时间12月1日00:00至2026-12-01T11:10:19.601445+00:00（UTC），涵盖本轮修复前和中间故障；不是最终十分钟内的新稿专项结果。119个启用生产定义，实际轮询源114个。

核心实时端到端 = 全局首次发现→全局首次可消费发布，仅realtime首发。另列原站发布时间→首发，含上游发现等待，样本数可能不同。刷新为同一binding/unit相邻有效列表回执的平均间隔；BODY成功率为今日发现且eligible文章当前FULL数/总数。首次BODY保留现行原始口径，含最终非FULL结果；无新稿的源不能由NA判断失败。秒为单位。

IBKR首次BODY均值存在历史缓存时间污染：文章 `f9087d907c925163df651b7a8f115f35ede96f88e2f053d04e0573ad8b587c0f` 的 first_observed_at 为10月27日、acquired_at为10月28日、initial_result_at被记录为11月30日；该条约2,961,184秒。不能将此值解释为真实下载耗时；报告保留原值，未修改历史数据或静默剔除。

|消息源|实时n|端到端均值/P95|原站→首发n；均值/P95|实际刷新均值|首次BODY n；均值/P95|BODY FULL/总数（成功率）|
|---|---:|---:|---:|---:|---:|---:|
|ACCESS Newswire (`access_newswire_massive`)|7|2.57/3.52|7; 72.26/126.61|30.90|85; 2.97/4.62|77/85 (90.6%)|
|AES / Scientific Abstract Search (XENE) (`aes_abstract_search`)|0|NA/NA|0; NA/NA|NA|0; NA/NA|0/0 (NA)|
|Air & Space Forces / Space (`airspaceforces_space`)|1|1.68/1.68|1; 19.03/19.03|26.19|1; 1.41/1.41|1/1 (100.0%)|
|Akeso / Press Releases (SMMT) (`akeso_press_releases`)|0|NA/NA|0; NA/NA|NA|0; NA/NA|0/0 (NA)|
|ANS / Nuclear Newswire (`ans_nuclear_newswire`)|2|3.36/3.69|2; 9.64/11.40|25.98|3; 2.42/3.21|3/3 (100.0%)|
|U.S. Army / Press Releases (`army_news_releases`)|0|NA/NA|0; NA/NA|25.90|0; NA/NA|0/0 (NA)|
|U.S. Army / News (`army_news_rss`)|0|NA/NA|0; NA/NA|25.88|2; 7.41/7.90|2/2 (100.0%)|
|ASH / Cullinan Abstracts (CGEM) (`ash_cullinan`)|0|NA/NA|0; NA/NA|NA|0; NA/NA|0/0 (NA)|
|Aviation Week / Rocket Lab (`aviationweek_rocketlab`)|0|NA/NA|0; NA/NA|25.98|0; NA/NA|0/0 (NA)|
|Aviation Week (`aviationweek_rss`)|0|NA/NA|0; NA/NA|60.64|3; 2.74/3.80|0/3 (0.0%)|
|aws platform marketplace rss (`aws_platform_marketplace_rss`)|1|5.87/5.87|1; 28.65/28.65|25.44|1; 5.43/5.43|1/1 (100.0%)|
|Banking Dive / Fintech (`bankingdive_fintech`)|0|NA/NA|0; NA/NA|25.83|0; NA/NA|0/0 (NA)|
|Barron's ticker news, Other Dow Jones and Press Releases (excluding IBD) (`barrons_ticker_news`)|15|11.43/30.77|15; 216.35/1106.56|32.47|17; 11.03/30.46|14/17 (82.4%)|
|Benzinga News API (`benzinga_news`)|2|1.94/2.59|2; 9.46/10.54|30.40|2; 1.64/2.23|2/2 (100.0%)|
|BleepingComputer / Cryptocurrency (`bleepingcomputer_crypto`)|0|NA/NA|0; NA/NA|28.66|0; NA/NA|0/0 (NA)|
|Bloomberg (`bloomberg_massive`)|1|5.99/5.99|1; 341.56/341.56|84.77|48; 8.12/20.56|31/48 (64.6%)|
|Breaking Defense / Space (`breakingdefense_space`)|0|NA/NA|0; NA/NA|25.57|0; NA/NA|0/0 (NA)|
|Business Wire (`businesswire_massive`)|11|7.66/12.91|11; 69.51/88.45|31.68|282; 4.18/12.01|266/282 (94.3%)|
|Calcalist / Search (`calcalist_search`)|0|NA/NA|0; NA/NA|164.69|0; NA/NA|0/0 (NA)|
|Canary Media (`canary_media`)|2|3.07/3.12|2; 8.07/8.12|26.32|2; 2.85/2.87|2/2 (100.0%)|
|CFTC / Press Releases (`cftc_press_releases`)|0|NA/NA|0; NA/NA|29.79|0; NA/NA|0/0 (NA)|
|CFTC / Coinbase & Kalshi Trading Organization Rules (`cftc_trading_rules`)|0|NA/NA|0; NA/NA|29.56|0; NA/NA|0/0 (NA)|
|CoinDesk / Policy, Finance & Tech (`coindesk_crypto`)|3|2.94/3.18|3; 233.70/282.86|27.72|8; 3.25/6.93|7/8 (87.5%)|
|Cointelegraph / Regulation, Coinbase & Prediction Markets (`cointelegraph_crypto`)|0|NA/NA|0; NA/NA|25.18|0; NA/NA|0/0 (NA)|
|企业 IR / Press Releases (`corporate_ir_press_releases`)|5|3.02/7.15|3; 27.81/50.05|25.85|5; 2.68/6.26|5/5 (100.0%)|
|CRN / Cloud, Security & Data Center (`crn_cloud_security_datacenter`)|0|NA/NA|0; NA/NA|25.54|0; NA/NA|0/0 (NA)|
|工商时报半导体栏目 (`ctee_semiconductor`)|2|4.99/6.40|0; NA/NA|72.34|4; 4.96/6.12|4/4 (100.0%)|
|DARPA News (`darpa_news`)|0|NA/NA|0; NA/NA|25.42|0; NA/NA|0/0 (NA)|
|Data Center Frontier (`data_center_frontier`)|1|3.45/3.45|1; 32.95/32.95|25.96|2; 6.17/9.19|1/2 (50.0%)|
|Data Center Dynamics / Energy Companies (`dcd_energy_ticker`)|0|NA/NA|0; NA/NA|24.96|0; NA/NA|0/0 (NA)|
|Data Center Dynamics / Infrastructure (`dcd_infrastructure_rss`)|13|3.27/4.62|13; 153.76/278.00|25.16|14; 2.82/4.40|14/14 (100.0%)|
|Decrypt / News, Business, Technology & DeFi (`decrypt_crypto`)|1|1.45/1.45|1; 23.68/23.68|29.82|12; 1.14/1.87|7/12 (58.3%)|
|DefenseScoop / Drones & Counter-drone (`defensescoop_drones`)|0|NA/NA|0; NA/NA|25.63|0; NA/NA|0/0 (NA)|
|DefenseScoop / Space (`defensescoop_space`)|0|NA/NA|0; NA/NA|25.10|0; NA/NA|0/0 (NA)|
|DIGITIMES Semiconductors More News (`digitimes_semiconductors`)|15|34.64/85.62|15; 863.07/1527.69|67.78|16; 35.42/85.32|0/16 (0.0%)|
|DIGITIMES Taiwan RSS (`digitimes_tw_rss`)|0|NA/NA|0; NA/NA|25.76|0; NA/NA|0/0 (NA)|
|DLA / Strategic Materials (UAMY) (`dla_strategic_materials`)|0|NA/NA|0; NA/NA|27.17|0; NA/NA|0/0 (NA)|
|DoD / Contracts (`dod_contracts`)|0|NA/NA|0; NA/NA|25.22|1; 1.09/1.09|1/1 (100.0%)|
|Department of War / Releases & Contracts (`dod_materials_releases_contracts`)|0|NA/NA|0; NA/NA|26.86|0; NA/NA|2/2 (100.0%)|
|DoD / News Releases (`dod_releases`)|0|NA/NA|0; NA/NA|25.09|1; 1.92/1.92|1/1 (100.0%)|
|DOE / Critical Minerals & Energy Innovation (`doe_critical_minerals`)|0|NA/NA|0; NA/NA|30.91|0; NA/NA|0/0 (NA)|
|DOE / Nuclear Energy, EDF & Electricity (`doe_energy_news`)|0|NA/NA|0; NA/NA|25.28|0; NA/NA|0/0 (NA)|
|Endpoints / News (`endpoints_biopharma`)|0|NA/NA|0; NA/NA|25.38|6; 1.31/2.27|0/6 (0.0%)|
|enterprise apps official rss (`enterprise_apps_official_rss`)|0|NA/NA|0; NA/NA|26.62|0; NA/NA|0/0 (NA)|
|ETNews RSS (`etnews_rss`)|3|2.63/2.96|3; 617.97/1111.49|25.70|11; 3.49/20.60|10/11 (90.9%)|
|NYSE / ICE & DTCC Press Releases (SECZ) (`exchange_infrastructure_press`)|0|NA/NA|0; NA/NA|26.85|0; NA/NA|0/0 (NA)|
|EXIM / News (`exim_news`)|0|NA/NA|0; NA/NA|27.92|0; NA/NA|0/0 (NA)|
|FDA / Approvals, Biologics & Advisory Calendar (`fda_release`)|0|NA/NA|0; NA/NA|25.18|0; NA/NA|0/0 (NA)|
|Fierce Biotech / Biotech (`fiercebiotech_biotech`)|0|NA/NA|0; NA/NA|25.93|1; 2.41/2.41|1/1 (100.0%)|
|Finnhub Company News API (`finnhub_company_news`)|0|NA/NA|0; NA/NA|30.52|4; 7.29/18.76|4/4 (100.0%)|
|GlobeNewswire (`globenewswire_massive`)|33|8.27/22.14|33; 105.12/175.33|31.34|579; 9.99/44.51|497/579 (85.8%)|
|Google News Search RSS (`google_news_search_rss`)|154|5.21/12.52|158; 451.24/1529.23|25.88|197; 5.13/12.14|139/199 (69.8%)|
|HKEXnews / AKESO 09926 (SMMT) (`hkex_akeso`)|0|NA/NA|0; NA/NA|NA|0; NA/NA|0/0 (NA)|
|HuggingNews Atom (`huggingnews_rss`)|33|6.49/18.70|33; 31.35/52.37|25.24|87; 6.20/18.62|57/87 (65.5%)|
|IBKR News API (`ibkr_news`)|31|7.95/17.62|32; 169.96/802.72|22.63|32; 92544.71/17.55|32/32 (100.0%)|
|Investing.com ticker news (`investing_ticker_news`)|27|12.24/24.54|27; 194.73/878.90|34.17|30; 12.81/29.87|28/30 (93.3%)|
|InvestorsHub ticker news (`investorshub_ticker_news`)|8|59.50/254.37|6; 852.98/1774.78|34.18|8; 59.10/253.49|7/8 (87.5%)|
|Nautilus official releases (`ionq_nautilus_rss`)|0|NA/NA|0; NA/NA|25.11|0; NA/NA|0/0 (NA)|
|Quantum platform actor disclosures (`ionq_quantum_actors_rss`)|0|NA/NA|0; NA/NA|25.50|0; NA/NA|0/0 (NA)|
|Iridium / Press Releases (`iridium_press_releases`)|0|NA/NA|0; NA/NA|26.31|0; NA/NA|0/0 (NA)|
|lakehouse platform official rss (`lakehouse_platform_official_rss`)|3|8.03/16.77|3; 267.66/742.51|25.68|3; 7.67/16.45|1/3 (33.3%)|
|Ledger Insights / News (`ledgerinsights_news`)|1|5.32/5.32|1; 17.39/17.39|28.08|1; 4.37/4.37|1/1 (100.0%)|
|Markets Media / Exchanges & From The Markets (`marketsmedia_exchanges`)|0|NA/NA|0; NA/NA|25.97|5; 2.76/3.11|5/5 (100.0%)|
|MINING.COM / Critical Minerals (`mining_critical_minerals`)|0|NA/NA|0; NA/NA|27.43|1; 1.64/1.64|1/1 (100.0%)|
|中国商务部 / 年度公告 (`mofcom_announcements`)|0|NA/NA|0; NA/NA|22.90|0; NA/NA|0/0 (NA)|
|NASA / 2026 news releases (`nasa_2026_releases`)|0|NA/NA|0; NA/NA|25.86|0; NA/NA|0/0 (NA)|
|National Quantum Initiative / News (`national_quantum_initiative`)|0|NA/NA|0; NA/NA|25.36|0; NA/NA|0/0 (NA)|
|NBIS official minority-investment and buyer RSS (`nbis_official_actor_rss`)|2|2.19/2.22|0; NA/NA|26.09|2; 1.97/2.02|2/2 (100.0%)|
|NIST / News & CHIPS (IONQ, USAR) (`nist_news`)|0|NA/NA|0; NA/NA|26.66|0; NA/NA|0/0 (NA)|
|NRC / Event Notifications by Licensee (`nrc_event_notifications`)|0|NA/NA|0; NA/NA|24.89|0; NA/NA|0/0 (NA)|
|NRC / News Releases (`nrc_news_releases`)|0|NA/NA|0; NA/NA|24.91|1; 1.35/1.35|0/1 (0.0%)|
|NRO / Press Releases (`nro_press_releases`)|0|NA/NA|0; NA/NA|25.05|0; NA/NA|0/0 (NA)|
|NSF / News (`nsf_news`)|0|NA/NA|0; NA/NA|26.68|0; NA/NA|0/0 (NA)|
|OCC / Newsroom (`occ_newsroom`)|0|NA/NA|0; NA/NA|25.82|0; NA/NA|0/0 (NA)|
|Optical systems OEM official RSS (`optical_systems_official_rss`)|0|NA/NA|0; NA/NA|24.51|0; NA/NA|0/0 (NA)|
|Power Engineering / Energy (`power_engineering_energy`)|0|NA/NA|0; NA/NA|25.39|0; NA/NA|0/0 (NA)|
|POWER Magazine / Energy (`power_magazine_energy`)|2|3.59/4.17|2; 10.24/10.93|26.25|2; 3.19/3.85|2/2 (100.0%)|
|PR Newswire (`prnewswire_massive`)|31|47.42/200.13|33; 173.05/328.46|32.14|427; 13.38/177.54|428/428 (100.0%)|
|Quantum Computing Report (`quantum_computing_report`)|6|2.27/3.00|6; 20.49/33.95|25.57|6; 1.87/2.52|6/6 (100.0%)|
|The Quantum Insider / Business, National & Capital Markets (`quantum_insider`)|8|6.93/24.67|8; 47.09/158.70|28.55|9; 6.10/23.88|9/9 (100.0%)|
|Quantum Zeitgeist (`quantum_zeitgeist`)|7|4.03/6.20|7; 46.79/85.13|67.77|7; 3.67/5.89|7/7 (100.0%)|
|The Register / Software, Cloud & Security (`register_software_cloud_security`)|0|NA/NA|0; NA/NA|26.06|5; 3.50/8.29|3/5 (60.0%)|
|Reuters Site Search (`reuters_site_search`)|3|27.14/27.44|3; 112.06/135.09|66.87|3; 26.83/27.23|0/3 (0.0%)|
|RG / Prediction Markets (`rg_prediction_markets`)|5|4.06/4.97|3; 334.93/337.39|26.10|5; 3.75/4.73|5/5 (100.0%)|
|SBC Americas / Prediction Markets (`sbcamericas_prediction_markets`)|1|1.15/1.15|1; 19.86/19.86|25.61|1; 0.69/0.69|1/1 (100.0%)|
|SDxCentral / News (`sdxcentral_news`)|1|7.13/7.13|0; NA/NA|33.64|2; 5.56/6.97|1/2 (50.0%)|
|SEC / Crypto & Newsroom (`sec_crypto_newsroom`)|0|NA/NA|0; NA/NA|25.32|0; NA/NA|0/0 (NA)|
|SEC EDGAR / Material Filings (`sec_edgar`)|1|2.54/2.54|1; 79.31/79.31|10.17|1; 2.27/2.27|1/1 (100.0%)|
|Shephard / Uncrewed Vehicles (`shephard_uncrewed`)|0|NA/NA|0; NA/NA|26.67|0; NA/NA|0/0 (NA)|
|SIFMA / Letters & Press Releases (`sifma_advocacy_press`)|2|9.07/11.34|2; 22.60/26.53|26.32|2; 8.74/11.02|2/2 (100.0%)|
|SiliconANGLE / AI (`siliconangle_ai`)|8|3.06/3.86|8; 39.86/180.10|25.90|9; 2.39/2.89|9/9 (100.0%)|
|SiliconANGLE / Big Data, Cloud & Security (`siliconangle_software`)|2|4.95/6.69|2; 51.56/80.96|26.07|4; 3.32/6.12|4/4 (100.0%)|
|SMM / Rare Earth, Antimony & Tungsten (`smm_critical_materials`)|7|3.10/13.01|7; 143.93/450.69|27.10|10; 2.02/10.98|8/10 (80.0%)|
|Space.com / Launches & Spacecraft (`spacecom_launches`)|1|2.65/2.65|1; 243.72/243.72|25.94|1; 2.26/2.26|1/1 (100.0%)|
|SpaceNews (`spacenews_rss`)|1|5.64/5.64|1; 100.99/100.99|68.18|1; 5.08/5.08|1/1 (100.0%)|
|S&P Global Energy / Metals & Mining (`spglobal_metals_mining`)|0|NA/NA|0; NA/NA|NA|0; NA/NA|0/0 (NA)|
|Space Systems Command (`ssc_newsroom`)|0|NA/NA|0; NA/NA|25.58|0; NA/NA|0/0 (NA)|
|STAT / Biotech & Clinical Trials (`stat_biotech_trials`)|0|NA/NA|0; NA/NA|26.33|0; NA/NA|0/0 (NA)|
|Taiho Oncology / Press Releases (CGEM) (`taiho_press_releases`)|0|NA/NA|0; NA/NA|27.26|0; NA/NA|0/0 (NA)|
|TechNews / 半導體、AI (`technews_hardware`)|25|1.63/2.93|26; 75.91/572.50|37.32|70; 1.14/1.57|62/70 (88.6%)|
|The Block / News (`theblock_crypto`)|3|3.67/6.02|3; 30.65/37.03|27.69|8; 3.21/6.54|4/8 (50.0%)|
|The Defiant / TradFi & Fintech, Regulation & Politics (`thedefiant_fintech_regulation`)|0|NA/NA|0; NA/NA|25.85|6; 3.17/4.35|0/6 (0.0%)|
|The Fly / Ticker News (`thefly_ticker_news`)|8|1.45/3.14|8; 96.39/134.79|30.76|8; 1.11/2.43|3/8 (37.5%)|
|The Elec Semiconductor RSS (`thelec_semiconductors_rss`)|6|1.55/2.28|6; 52.37/60.77|25.46|6; 1.27/1.89|6/6 (100.0%)|
|TMX Newsfile (`tmx_newsfile_massive`)|9|24.31/126.45|9; 61.05/173.84|30.67|143; 31.73/233.64|118/153 (77.1%)|
|Tom's Hardware RSS (`tomshardware_rss`)|12|3.31/5.63|12; 181.81/337.23|46.88|14; 2.89/4.30|14/14 (100.0%)|
|TrendForce News (`trendforce_news`)|5|1.67/1.92|0; NA/NA|25.78|6; 1.32/1.57|6/6 (100.0%)|
|TrendForce Press Releases (`trendforce_press_releases`)|1|1.61/1.61|0; NA/NA|26.12|1; 1.18/1.18|1/1 (100.0%)|
|tZERO / News (SECZ) (`tzero_press_releases`)|0|NA/NA|0; NA/NA|25.89|0; NA/NA|0/0 (NA)|
|Unchained / Regulation, Business & DeFi (`unchained_crypto`)|2|6.15/10.08|2; 206.60/299.72|25.30|3; 4.12/9.00|3/3 (100.0%)|
|Unmanned Airspace / Counter-UAS (`unmannedairspace_counteruas`)|2|13.25/24.07|2; 22.67/36.75|26.36|4; 9.33/23.00|2/4 (50.0%)|
|Utility Dive (`utility_dive`)|2|3.17/3.40|0; NA/NA|25.99|2; 2.63/2.79|2/2 (100.0%)|
|VentureBeat / AI (`venturebeat_ai`)|0|NA/NA|0; NA/NA|25.73|0; NA/NA|0/0 (NA)|
|VentureBeat / Orchestration, Data & Security (`venturebeat_software`)|0|NA/NA|0; NA/NA|25.11|1; 1.21/1.21|1/1 (100.0%)|
|Wccftech / AI, Industry & Hardware (`wccftech_hardware`)|6|2.68/4.23|6; 33.77/72.52|26.01|8; 2.84/7.64|7/8 (87.5%)|
|White House / Presidential Actions (`whitehouse_presidential_actions`)|0|NA/NA|0; NA/NA|26.84|1; 0.90/0.90|1/1 (100.0%)|
|World Nuclear News (`world_nuclear_news`)|2|2.54/2.59|0; NA/NA|25.54|2; 2.12/2.21|2/2 (100.0%)|
|X Official Account Posts (`x_official_posts`)|26|0.70/1.18|26; 5.74/6.59|NA|0; NA/NA|0/0 (NA)|
|Yahoo Finance News (`yahoo_finance_news`)|64|6.07/16.48|63; 641.57/1307.12|32.77|68; 5.52/24.60|62/69 (89.9%)|

## 留存证据与操作记录

本地证据目录：`artifacts/audits/source-repair-current-20261201/`，重点为before.json、proxy-probes.json、window-before.json、window-final.json、day-metrics-acceptance.json；生产收据保存在`/data/bus/maintenance-20261201-current/`及各不可变发布receipt。已核验并停止隔离SSH代理进程14568，全局代理及原RDP选择保持原状。自动审批两次拒绝临时文件删除（仅返回blocked by policy），故私有临时目录仍保留；其位置记录于local-ssh-probe.json，配置凭据未进入Git。

所有重要业务决策与取舍已在前文列明；生产发布及配置更改均有收据。最终判定：共享容量、查询语义、新ticker定位、RSS大小、IBKR请求生命周期、商务部路由已有实质修复；外部403/429和部分超时仍未解决，不能将本轮称为全量恢复完成。
