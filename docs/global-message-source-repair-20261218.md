# 全局消息源生产排查与最小修复（2026-12-18）

公司 IR 与 SEC 已恢复，其他已确认的代码、入口与路由问题已修复并部署。**尚未达到全部消息源正常**：Investing 仍反复触发站点 429，Reuters 停在人工挑战/真实业务恢复门禁，FERC 的现有 HTTP 出口仍被 Cloudflare 拒绝。Bloomberg 按要求不处理。

最终整体快照时间为 **2026-12-18 07:55:39 UTC（北京时间 15:55:39）**。172 个活动源中，166 个源的全部活动绑定成功；该瞬时计数包括按要求忽略的 Bloomberg，以及随后定向读取已恢复的 Barron's、Quantum Zeitgeist。应结合逐项状态判断，不能把单个快照当作持续成功率。

## 判断依据与事发机制

这次并非一个代理节点失效可以解释。生产 7 个既有 HTTP 出口均通过基础 HTTPS 204 对照；同一发布商在不同出口可能分别返回 200 与 403/429。基础连通、站点对出口的接受程度、浏览器身份恢复状态是不同层次。本地 Flower_SS 可用，也不能证明生产的入口连通、站点 IP 信誉和会话状态相同。

另有多个独立的引入机制：站点从 NIR 迁至 Q4、官方 API 下线、HTTP 方法失效、前端构建块编号变化、恢复分支要求“曾成功”导致冷上下文永远不能自愈，以及合法分页终点被解析器误报成故障。公司 IR 的一个必需子入口失败会使对应绑定失败；SEC Latest 的恢复尾页失败也会使整个必需通道失败，尽管最新 HTML/Atom 入口实际上可读。

验收使用正在运行的 `collection_plane.observability.binding_states()` 归约器及当前活动绑定。已退役的物理 work 行仍可能保留历史成员和失败状态，不能直接计入当前故障数。未写业务 Case、触发交易或新增订阅。

## 已部署修复

| 消息源 | 失败原因与机制 | 最终保留的最小修复 | 自然采集复核 |
| --- | --- | --- | --- |
| 公司 IR | Coherent 等端点在 SG 返回 CDN 403；同一正式端点在 DE 可用。Centrus 原 NIR 地址跳到新的 Q4 壳页，旧解析器取不到列表 | 11 个端点固定到已验证的 DE；LEU 改用该公司官方 Q4 PressRelease API。共 12 端点、11 家公司 | **37/37 活动绑定成功**；LEU/XENE 正文补验均为 200、FULL |
| SEC Latest Filings | 恢复游标到 HTML `start=4200` 时，SEC 返回合法的“Latest EDGAR Filings / No matching filings.”无表格终页；旧解析器必需一张表而抛错 | 仅接受严格标题和可见叶节点文字组成的显式空页；拒绝访问拦截页、错误标题、脚本假文字及普通缺表响应 | **33/33 成功**；原 4 个不启用该通道的配置保留 |
| SEC 公司通道 | 现场独立验证正常，不能把 Latest 尾页故障归因于整个 SEC 网络 | 保留原实现和访问节奏 | **37/37 成功** |
| OCC | 原 FusionServices NewsItems/Search API 返回 404 | 同一官方 Newsroom 的 HTML 表格；保留 News Release、Bulletin、Speech、Congressional Testimony、Advisory Letter 类型过滤及日期校验 | **1/1 成功**；预验收解析 132 条 |
| The Block | 原 POST 返回 405，同一官方页面 GET 可用 | 仅将该发布商列表方法改回支持的 GET，保留日期与身份解析 | **2/2 成功** |
| Ledger Insights | 原 JP/DE 出口被站点拒绝，TR 的原页面/POST 合约可用 | Collector 与 BODY 的发布商路由一并改为既有 TR | **2/2 成功** |
| AT&T | 原出口被拒绝，同一官方 API 经 TR 可用 | Collector 与 BODY 使用既有 TR，保留 API、方法与解析器 | **1/1 成功** |
| Verizon（ASTS 商业新闻集合） | 固定 Next.js `30217-*` 块已被新部署替换，公开 API 配置发现失败 | 从页面自身最近 8 个数字构建块有界查找配置，找到即停，沿用 1 小时缓存及相同官方 API；现场首个候选即命中 | **1/1 集合成功**；真实 Verizon API 解析 30 条 |
| Nautilus | 原 SG RSS 被拒；只改源默认值还会被绑定上显式 SG 参数覆盖 | 源默认路由和 IONQ 绑定覆盖同时改为 DE；仍是原官方 RSS 地址 | **1/1 成功** |
| Calcalist | 长驻 Google CSE 上下文返回 403；新建同路线、同查询上下文成功。旧修复要求 `known_good`，冷启动第一次就被拒的上下文永远进不了修复分支 | 允许现有 token owner 的首次拒绝进入既有上下文重建；仍最多 3 次尝试、每 300 秒最多一次重建，健康路径不增加请求 | **1/1 绑定、3/3 正式查询单元均成功**；现场仅一次上下文重建 |
| SDxCentral | 保留的挑战页失去可用控制，自动恢复停在人工复核；并非采集解析器失效 | 沿正式维护 Owner 重接保留页并验证挑战；未清 Profile/Cookie，未切 IP，未重启 Site Access | **5/5 成功**；实际 BODY 通道抽样为 FULL |
| Investing 的 ORKA/BIOA | 两个绑定缺少正式乐器新闻页 locator，尚未发请求就失败 | 补齐并验证 ORKA 旧公司 slug `arca-biopharma-news` 与 BIOA `bioage-labs-inc-news`，保留精确 ticker/日期解析 | 配置问题已消除；整个发布商访问仍受下述 429 限制 |

IR 所有 12 个候选均先取得真实非空列表再通过现有服务 CAS 更新。Coherent Corporate/Financial、RKLB IR、XENE、RGNX、PRAX、CGEM、USAR、GPCR、ABSI、KOD 保留原入口及方法，只改验证过的路由；LEU 单独改用 Q4 原生 JSON。Q4 的午夜日期仍按 DATE 精度处理，不伪造精确发布时间。IR 原 HTTP/RSS 竞争、1 秒/2 秒等绑定级节奏及去重合约保留。

## 尚未解除的持续阻塞

| 消息源 | 现场证据 | 已做处理与边界 |
| --- | --- | --- |
| Investing | 4 个现有身份的实际失败均出现 `http_429 / ACCESS_RATE_LIMIT`，进入原有 15 分钟冷却；窗口内能短暂恢复部分 ticker，随后再次限流。最终快照 **9/26 成功、17/26 失败**，因此不是稳定恢复 | 修正两个 locator；对无活动挑战但 CDP 不可用的 cold-1 沿既有 drain 操作回收失效运行时，之后确认真实 429。没有清空冷却、扩大身份池或增加并发 |
| Reuters | 当前 backup 的 DataDome INTERACTIVE SLIDER 保留页存在，`WAITING_HUMAN`，5 次尝试后 `challenge_retry_limit_manual_review`；active-3/backup2 也处于 HUMAN，真实查询/正文恢复合约未满足。最终 **0/24 成功** | 已请求用户在生产“消息源维护”页处理滑块，尚未收到完成回执。没有把“看不到 CAPTCHA”当业务恢复，也没有强写 READY、丢弃原页或增加付费求解任务 |
| FERC | 同一正式 News Releases & Headlines 页经现有 direct、DE、DE2、TR、SG 等对照仍是 Cloudflare 403；部分其他节点也只得到挑战页，未建立可持续快速路线。最终 **0/4 成功** | 保留原官方 HTTP 入口及故障证据；未切换成更慢浏览器、搜索转发或未经时效验证的 RSS。当前没有经过验证且满足延时约束的可用替代路线 |

Investing 曾做过有界 HTTP 试验：26 个正式 ticker 的同一官方页面预检全部可解析，单次 0.75–2.09 秒；自然连续运行后仍触发 WAF 403/429。为此增加的专用 pacing/HTTP 分支已**全部撤回**，最终市场适配器与调度器恢复原逻辑，仅保留两个正确 locator。原 30 秒目标、并发约束 4、配置 gap=0 保留。没有把一次预检通过当作持续验收。

以上阻塞意味着本次还不能交付“所有全局源均已恢复”的结论。Reuters 需要先完成保留页的人工动作；Investing/FERC 需要站点接受当前访问或获得可持续且等时效的访问路径。继续盲目重试、增加并发、绕过恢复门禁或换成高缓存入口，均不能兑现本次约束。

## 瞬时故障与未修改项

- Business Wire 现场短时 502 后自然恢复；同一正式 RSC POST 连续 3 次取回合法列表，最终 **37/37 成功**。没有改回 GET/RSS。
- Google RSS 出现上游 429，沿用既有 Retry-After 等待；最终 **31/31 成功**。没有提高频率或给它增加额外重试。
- Decrypt 一轮列表空/Business 404；有界对照发现其它 3 栏目正常，随后同一 Business URL 的 GET 与 POST 均为 200，官方导航仍指向原 URL，最终 **1/1 成功**。没有证据支持入口迁移，未改解析器或栏目范围。
- Barron's 最终快照有 **2/29** 绑定短时通道异常；Quantum Zeitgeist 有 **3/3** 绑定短时 HTTP_RATE_LIMIT，均已有当日更早成功。随后仅读取这两源当前必需单元，错误列表为空。保留原访问预算和恢复策略，未依据瞬时快照更换入口。
- Hunterbrook 有过一次短时 HTTP 故障，后续恢复。Bloomberg 按用户要求未处理。

## 轻量与延时约束

没有新增常驻服务、线程池、队列、订阅、后台轮询或持久状态层；没有改变健康源的轮询频率和全局并发预算。保留 SEC 实时 HTML/Atom 与原请求预算，未增加 Chrome；SDxCentral 未切换到有明显共享缓存延时的 RSS。Verizon 仅在原每小时 bootstrap 时发现当前构建块，健康缓存命中仍直接请求原 API。Calcalist 仅在拒绝分支重建既有上下文，正常查询仍一次请求。

最新源级采集耗时中位值：IR 490ms、SEC 公司 80ms、SEC Latest 106ms、Calcalist 544ms。这些是当前绑定最后一轮采集指标，**不是发布商首发到业务端的端到端延时分布**。本次没有新稿样本足以证明完整端到端 P95/P99，不能据此声称全面时效验收。

现场资源单次快照：Collector 71.31% CPU / 1006MiB，BODY 0.55% / 240.4MiB，Site Access 130.26% / 3.772GiB。CPU 随业务波动，该快照不构成资源下降的因果证明；保留项没有新增常驻资源。三角色均 RestartCount=0、无 OOM；Site Access 自 12 月 15 日运行至今，未因本次修复重启。

## 发布、代码与验证

使用实际在跑镜像为基底的哈希校验窄覆盖包，经已安装的 `storage_release.py` Owner 发布 Collector/BODY，保留原角色 ENV/command。未从较旧 Git checkout 全量覆盖生产，也未更新交易等无关角色。

| 角色 | 最终镜像 SHA-256 |
| --- | --- |
| Collector | `63b9ef794b775d64327b70da9dcfdc07cc07979073a756a8c0069019ce530599` |
| BODY | `f9e93be17fa5c707756d9d21c3f709496d10b71f05691281da9458b64d0bcdf5` |
| Site Access（未变更） | `ea6586da27ee9201b249f56b46a7dc0870d83fb010c5dcbdbd4848889496e2a1` |

部署内容逐项核验：6 个修复模块与前向补丁计算结果一致；最终 `market_sources.py`、`publisher_http.py` 与采集前镜像一致，`scheduler.py` 仅 CRLF→LF，解码后的源代码完全相同。BODY 仅镜像原有目录中的 Ledger/AT&T 路由修正。

定向回归在最终生产镜像内通过：SEC 严格空页/错误页边界，OCC 类型过滤，Verizon 构建块编号轮换与缓存复用；Calcalist 初始拒绝→有界重建→正常查询复用，以及旧/新 client 各关闭一次。真实读取另外验证 SEC HTML 首部、4200 终页、Atom 首部；上述发布商列表合约与 IR 候选全部通过。最新自然状态独立于这些预检记录。

源/绑定配置：IR source version 36；Nautilus source version 4、IONQ 绑定 version 5；Investing source version 11 已撤回试验参数，保留原访问模式。IR 更新前备份留在生产数据卷私有文件，未提交凭据或配置秘密。维护操作保留正式 Owner 回执。

本地使用独立分支 `codex/global-source-repair-20261218`，以远端已观察到的 `4e10f307` 为基底；主体修复提交 `1a3e8f7e`。原主工作区的未提交 W3 修改、既有删除和省空间标志未动。本次没有用户要求的 main 合并/推送步骤，未同步 origin/main。

可复核材料：

- [全部 172 源最终快照摘要](evidence/global-source-repair-20261218/acceptance-summary.json)
- [部署文件哈希](evidence/global-source-repair-20261218/deployed-hashes.json)
- [角色状态与资源](evidence/global-source-repair-20261218/roles-and-resources.json)
- [IR 正文抽样](evidence/global-source-repair-20261218/ir-body-canary.jsonl)
- [Decrypt 有界对照](evidence/global-source-repair-20261218/decrypt-url-control.jsonl)
- [Investing/Reuters 恢复与冷却状态](evidence/global-source-repair-20261218/remaining-runtime.json)
- [最终前向补丁](../deploy/global-source-repair-20261218/patches.json)、[回归入口](../deploy/global-source-repair-20261218/verify.py)、[CSE 回归](../deploy/global-source-repair-20261218/verify_cse.py)
- [只读当前状态验收脚本](../scripts/ops/audit_global_source_repair_20261218.py)

原始生产源码包、大型逐绑定快照和预检全文仅保留本地证据目录并被忽略，不纳入提交；当前摘要与公开读取回执不含令牌、代理密码或 Cookie。
