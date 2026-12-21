# Desktop 12月开发与运维报告归档

日期：2026-12-22。只收录经本轮审阅的重要报告；报告中的历史时间、版本和待验证边界保留。Surface已经归档的资料不重复提交。未纳入W3回测、W4候选、原始评测输出或一次性生产写入脚本。

部分报告引用的 `eval/`、`artifacts/`、`.tmp/`、盘符及远端路径是历史本机证据位置，未随文档上传，不表示仓库中存在这些原始数据。提交了原文SHA-256索引和少量受控摘要，见[清单](evidence/desktop-convergence-20261222/archive-manifest.json)。

以下报告是对应日期的结论；旧方案和旧故障描述不能作为当前启用或再次发布的依据。后续状态优先参考较新验收及[本次收敛交付](desktop-development-convergence-20261222.md)。

- [23h / Sweep 发布后性能排查](23h-sweep-performance-regression-review-20261207.md)
- [Business Wire：HARMONi-3原稿约21分钟发现延迟补查](businesswire-harmoni3-discovery-delay-audit-20261201.md)
- [开发成果与发布一致性审计](development-release-consistency-audit-20261221.md)
- [下游 Case 失败排查报告（2026-12-11）](downstream-case-failure-investigation-20261211.md)
- [下游 Case 失败修复方案（2026-12-11）](downstream-case-failure-repair-plan-20261211.md)
- [ENTRY 首次盘口准入门槛 5%：生产发布验收](entry-spread-five-production-release-20261209.md)
- [Fast Lane 升级：前置代码勘察与可行性研究](fast-lane-upgrade-code-survey-and-feasibility-20261210.md)
- [HeliusOne 与 Synoptic PR Newswire 时效性实测](heliusone-synoptic-press-release-latency-test-20261210.md)
- [IBKR Dow Jones Institutional News: Global 新订阅专项实测报告](ibkr-dow-jones-institutional-news-test-20261210.md)
- [IBKR News API 三通道时效性专项实测报告](ibkr-news-api-three-channel-latency-test-20261209.md)
- [IVA 两条 Case 未成交：IBKR 历史盘口核验](iva-entry-book-historical-bidask-diagnosis-20261209.md)
- [IVA 两个 fast lane Case：全链路非模型延时详细排查](iva-fast-lane-latency-mechanism-audit-20261209.md)
- [IVA 两条消息的 IBKR 订阅入口与当前 API 新闻能力](iva-ibkr-news-subscription-entry-audit-20261209.md)
- [IVA 公告：其他消息源首三分钟时效与延时机制审查](iva-other-sources-first-three-minutes-latency-audit-20261209.md)
- [LAES case 延时拆解](laes-case-latency-audit-20261211.md)
- [LAES 人工平仓对账与结算](laes-manual-close-reconciliation-settlement-20261210.md)
- [LIVE 三个 Ticker 名额及 $4,600 主仓资金池：生产配置发布验收](live-three-ticker-main-pool-4600-production-acceptance-20261221.md)
- [main-hedge-v3 生产发布与验收](main-hedge-v3-production-release-acceptance-20261206.md)
- [消息源时效与执行性能专项——深入排查报告](message-source-latency-execution-deep-investigation-20261208.md)
- [O2 / Provisional Fact 历史积压现状与根因排查](o2-provisional-fact-backlog-investigation-20261207.md)
- [PR／SEC时效问题：当前生产状态逐项核对](pr-sec-latency-current-production-status-20261221.md)
- [优化后 Press Release／SEC 交易意图全量时效复盘](pr-sec-trade-intent-latency-review-20261221.md)
- [DoxAgent 代理流量优化第二阶段：实测、开发背景复核与实施方案](proxy-traffic-optimization-phase2-plan-20261221.md)
- [新加坡远程桌面延迟修复（2026-12-21）](rdp-latency-repair-20261221.md)
- [2026-12-03 根盘再增长排查与 50 GiB 清理回执](root-disk-cleanup-and-regrowth-20261203.md)
- [根盘额外 40 GiB 清理执行记录（2026-12-11）](root-disk-extra-40gib-cleanup-execution-20261211.md)
- [SEC Latest Filings 开发、时效实测及 LAES 延时追溯](sec-latest-filings-latency-audit-and-optimization-20261211.md)
- [消息源目录 QUERY_TIMEOUT 排查与修复](source-catalog-query-timeout-repair-20261204.md)
- [实盘交易意图复盘：起点选择与开发阶段](trade-intent-review-startpoints-20261221.md)
- [W3 Codex SDK Fork 缓存与 Token 专项排查](w3-codex-fork-cache-token-audit-20261204.md)
- [W3 持久 Fork 缓存优化：生产运行验收](w3-persistent-cache-production-acceptance-20261204.md)
- [消息总线与消息源：生产基础勘察及初步问题发现](message-bus-source-foundation-survey-20261206.md)
- [消息总线与消息源：专项深入排查报告](message-bus-source-deep-investigation-20261206.md)
