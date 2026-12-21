# DoxAgent 代理流量优化：生产发布与验收结果

日期：2026-12-21，北京时间。**已完成开发、生产发布、配置启用和短窗口运行验收。** 本文取代上一版中“Power/Wccftech/Quantum Insider 保留赛马、Register 等待严格自然新稿门槛”的实施决定；原始证据继续保留。

## 1. 最终生效措施

|来源|生产行为|时效、覆盖与成本取舍|
|---|---|---|
|Quantum Zeitgeist|五分类原 POST/RSS、60 秒周期保持；请求 gzip，标准库有界解压|内容与原解析输入一致。实测编码正文减少 **84.75%**，不增加请求或等待|
|Barron’s|保留三个原生频道、原接口、nonce、出口策略及周期；有已消费基线才发送 ETag 条件请求|200 正常解析，304 不传正文；配置/作用域变化重新完整获取。保留原故障回退|
|Power Magazine|**取消 HTML，仅 RSS**；8 分类、20 秒周期保持|接受 RSS10 相对原 HTML 更浅的列表覆盖及原 HTML 偶尔领先的损失；保留 RSS 精确发布时间。HTML 失败时也不会重新启用被删除分支|
|Wccftech|**取消 RSS，仅现有 HTTP**；3 分类、20 秒周期保持|接受 RSS 可能偶尔抢先及其修订提示的损失；保留 HTTP 较深列表和既有条件请求。HTTP 失败不回落 RSS|
|Quantum Insider|**取消 RSS，仅现有 HTTP JSON**；4 分类、20 秒周期保持|保留 JSON30；接受 RSS 偶尔领先及部分元数据差异，不保留高成本冗余分支|
|The Register|**已启用 HTTP 优先**，原 JSON 接口取 50 条并保留摘要、modified；HTTP 失败立即启动 RSS，超过 1 秒未有效完成则启动 RSS|保留三个查询及全部订阅。接受少量表示更新时间差导致跨轮抓取的风险；不再等待“10 条自然新稿+正文修订”的严格门槛|
|InvestorsHub|主采集入口完成实测排查，**本轮保持现状**|当前主身份完整列表已 br，未给出可用 ETag/Last-Modified；未证实可直接替换的小响应入口。没有为减少字节延后轮询、裁掉新闻或迁移未验证接口，节省计 0|
|企业 IR|**保持不变**|不改来源、绑定、轮询、赛马、正文策略或出口。共享执行器单分支失败协议也保留原状，有专门回归|

后三个单通道来源继续复用已有采集单元和 `race_lanes` 检查点，以明确禁用的分支状态表示实际行为。没有更换物理单元 ID、初始化新游标或增加历史回填。源级参数是运行机制的开关，不是新增调度/协调层。

Register 的业务复核结论：原七日 cohort 50 篇仅 2 篇关联发布，优先节约其广泛行业查询的重复下载有依据，但不足以删除来源或绑定。本轮保留其信息覆盖和故障保底，只改变常态双份下载。三查询 RSS50/JSON50 共 **150 对 URL、发布时间、规范化摘要一致**；API modified 作为修订提示保留。它与 RSS 全文 hash 并非逐字节等价，相关轻微覆盖风险按本次审查意见接受。

## 2. 发布与配置

- 代码提交：`f60716088`；保护 IR 单分支错误协议的补充提交，最终生产代码为 **`5c3866250fd423e937008b2cf6e7dab33c21480d`**。
- 通过既有 `dynamic_ownership_release.py` / Release Owner 发布，仅本次选择 **`v2-message-collector`**。新 Collector 启动于 **18:51:20**，镜像 `sha256:5a3df59da6c204a919157b801ebf7914d6cebe3f8908edb6f85f9eab6d7bdab3`，运行中，restart count=0。
- 仅覆盖 `technology_sources.py`、`rss_http_race.py`、`barrons_listing.py`，构建和部署均检查实际源码哈希。以生产当前镜像为基底；源文件漂移则阻止覆盖。
- 经现有 `MessageBusV2Service.update_source` 启用四项策略，保留其他默认参数、绑定、轮询和游标；没有直接 SQL 更新配置。

|来源|版本变化|`rss_http_policy`|
|---|---|---|
|Power|4 → 5|`rss_only`|
|Wccftech|4 → 5|`http_only`|
|Quantum Insider|4 → 5|`http_only`|
|Register|3 → 4|`http_primary`|

IR 来源及 **44 个绑定**的规范化摘要在配置更新前后及最终复核一致：`b15e90e84c806fefad592f1f6b1b414b7aac5fc6d64f213d0dbf6b6ee5984377`。本轮未发布 Bus、BODY、Scheduler、Executor 或浏览器组件。

同期还有独立的 Site Access 修复发布，18:54:23 重建该服务；这是本次观察的外部干扰项，不能写成“所有组件都未变”。本次 Release Owner 目标始终只有 Collector，其他组件沿用各自发布所有权。

## 3. 回归与实际运行验收

**最终定向回归 102 项全部通过。** 包括 QZ 压缩等价/坏流/上限、Barron’s 200/304/作用域变更、Register 摘要/修订与快慢/失败保底、三个来源只发所选分支、所选分支失败也不恢复被移除分支，以及原 IR 行为回归。不扩展修理此前已独立复现的无关全库 fixture 失败。

自然运行检查窗口：**18:53:40—18:58:02，约 4 分 22 秒**。从当前生产 `collector_work.health_json`、检查点及真实请求凭据核对，最终状态如下：

|来源|窗口内活跃单元|最终成功单元|网络行为核对|
|---|---:|---:|---|
|QZ|5|5|五分类正常采集，gzip 解码路径有效|
|Power|8|8|8 个单元均标记 HTTP 禁用，只有 RSS 请求凭据|
|Wccftech|3|3|3 个单元均标记 RSS 禁用，只有 HTTP 请求凭据|
|Quantum Insider|4|4|4 个单元均标记 RSS 禁用，只有 HTTP 请求凭据|
|Register|3|3|三个查询有效；最终三份回执均由 HTTP 完成并省略 RSS|
|Barron’s|28|28|三个频道保持；最新成功回执合计 **17 个 304、67 个 200**，所有 304 有消费基线|
|InvestorsHub|26|26|原业务路径恢复采集；另完成主身份实测|
|IR，观察不修改|47|47|沿用原策略正常运行|

17/84 是每个单元**最新成功轮次**的频道状态快照，不是完整观察窗口或长期 304 命中率。该检查也不是重要新稿 publish→capture 的长期 A/B；本次依据用户已接受的取舍做功能与运行验收，没有另设自然新稿放量门槛。

观察中确实出现过 `site_access_unavailable`、连接失败、队列超时；时间与同期 Site Access 重建重叠，不能删除这些失败后声称全窗口 100% 成功。最终上述单元均恢复成功。Register 的一次窗口失败也保留在原记录中，不把保底解释成永不失败。

既有累计统计在后台清理/计划变化时出现负差，因此**不使用跨快照累计计数差宣称精确请求节省、失败率或 SLA**。采用明确的分支禁用状态、物理请求凭据、实际响应体对照及最终运行状态验收，没有为补齐计量另建系统。

证据：[最终运行快照](../artifacts/audits/proxy-traffic-release-20261221/natural-settled-final.json)、[验收汇总](../artifacts/audits/proxy-traffic-release-20261221/settled-acceptance-summary.json)、[最终回归](../artifacts/audits/proxy-traffic-release-20261221/final-regression.xml)、[生产组件](../artifacts/audits/proxy-traffic-release-20261221/production-final.json)、[配置启用](../artifacts/audits/proxy-traffic-release-20261221/policies-applied.json)、[IR 最终复核](../artifacts/audits/proxy-traffic-release-20261221/policy-final-read.json)。

## 4. InvestorsHub 主入口排查结果

最初定向主身份请求得到 `access_combinations_unavailable`，当时业务由备用身份承接。保留原 Profile、身份和页面；没有通过强制恢复、换出口或清登录状态做优化。

同期独立 Site Access 修复完成后，**18:57:54** 定向 `source:investorshub_ticker_news` 的主身份实测成功：`investorshub-main`、HTTP200、MU 列表 **6 条**，解码后 **419,293 B**，原服务器响应已使用 **br**，未提供可用 ETag/Last-Modified。419 KB 是解码内容，不能直接当代理账单字节。此前备用身份的 MU/BE 列表也已压缩。

检查了当前 HTML 的新闻容器、内联脚本和原生组件引用，没有获得已验证可替代现有新闻列表的小响应入口；另一次直连原生 JS 的辅助探测遇到 TLS 失败，不能据此断言站点不存在其他 API。原主路径本身已经复用浏览器 origin fetch/anchor，单纯在 Python 端删 DOM、再加 Accept-Encoding，均不能证明额外网络节省。

结论是本轮保留当前主入口、周期、身份和必要回退，**不虚报 InvestorsHub 优化收益，也不留下未发布的候选代码**。这里交付的是已完成的排查及维持决定，其他六源优化已经落地。

证据：[主身份最终实测](../artifacts/audits/proxy-traffic-release-20261221/ih-main-after-peer-recovery.json)、[业务入口结构](../artifacts/audits/proxy-traffic-release-20261221/ih-production-entry-detail.json)。

## 5. 流量节省估算

下列为十进制 GB，依据已测**编码响应体**及原周期外推；不是套餐账单保证。用于复算的[响应体样本与测算参数](../artifacts/audits/proxy-traffic-release-20261221/savings-samples.json)已随本报告保存。

|措施|预计节省 GB/日|估算依据|
|---|---:|---|
|Power 取消 HTML|约 **5.10**|8 分类编码正文合计 1,179,798 B/轮，20 秒周期；对应请求实际取消|
|QZ gzip|约 **1.75**|五 feed 每轮减少 1,211,863 B，60 秒周期，正文缩小 84.75%|
|Register HTTP 优先|约 **0.61–1.04**|RSS 省略比例 60%–100% 情景，已扣除 JSON30→50 及 modified 的增量；不把最新三轮全部省略外推为长期 100%|
|Quantum Insider 取消 RSS|约 **0.3–0.4**|成功测得三个 RSS 合计 72,939 B/轮；第四个曾超时，按成功样本量级估算，不将超时当零体积|
|Wccftech 取消 RSS|约 **0–0.18**|三个 RSS 的 200 正文合计 41,392 B/轮；有既有 304 时边际收益更低，仍实际减少请求|
|Barron’s 条件请求|暂按 **0.3–1.0** 估算|自然轮次已出现 304；各 ticker 内容体积、频道变化和出口作用域影响命中率，尚无长期全量命中率，降低之前 50%–90% 假设对应的过高预测|
|InvestorsHub|**0**|保持现状|

**合计规划量级约 8–10 GB/日，即 240–300 GB/30日。** 其中最有直接依据的 Power 与 QZ 两项合计约 6.84 GB/日；其余随实际响应、304 和 Register 保底比例变化。请求头、TLS/SS 封装、节点倍率、其他客户端及业务活跃度未计入，不能承诺 800 GB 现在一定能用满一个月。

一次性 Clash 总计数样本：发布前约 **54.49 GB/日**，发布后约 **40.78 GB/日**等速情景。后样本与 Site Access 重建重叠，且业务时段不同，**不把 13.71 GB/日差额全部归功于本次优化**。只将它作为方向性观测，主预测使用上表可解释的请求/正文变化。

没有新增常驻计量、高频写库、队列、协调事务、正文缓存或服务器常驻进程。QZ 复用原线程及 4 MiB 上限；Barron’s 每频道仅在原 checkpoint 增加签名/ETag；三个单通道源减少实际请求；Register 只有当轮内一次 1 秒保底启动判断。

## 6. 主线同步、原工作保存与回退

代码已推送 `origin/main`，本地 main 同步对应提交；后续文档提交仅追加本报告和小型发布摘要。没有将主工作树的其他代码或评测数据删除混入提交。

合并前保存了主工作树 **2,257 项**既有跟踪改动及未暂存补丁。合并后核对：2,255 条非重叠文件内容/删除状态保持；`source_catalog.json` 原本的本地 JSON 修改保留并合入上游新增源；changelog 同时保留原有记录与新主线记录，暂存状态恢复为空。保存的 stash 未删除：`4a7ac4cea95a5bb5dd63d9545965ced0deb5cb6b`，另有 changelog 同步备份。

回退优先使用已有轻量开关：通过 `scripts/ops/proxy_traffic_policy_20261221.py --apply --rollback`，将四来源恢复 `parallel`，不重置检查点或改 IR。该脚本可经现有 API 容器执行，与本轮启用方式一致。若还要回退 gzip/ETag，则由 Release Owner 依据 `/var/lib/doxagent/releases/dynamic-ownership-5c3866250fd4/` 中的发布前状态复原 Collector；发布前镜像为 `sha256:8d7286df575ad0420ce0cdeb6965e514c674f64005931ed04ce8a9ec4f6c019c`。没有新增自动回滚或持续观测任务。

本轮已落地的优化不再处于待确认状态。验收范围是上述来源和短窗口实际运行；未将它扩大描述成长期无故障、绝对无损或完整月度账单验证。
