# Surface 临时维护最终收尾

本次仅将已经正常运行的 S1、S2、S3 及本期新增重要资料整合到最新主线，不发布生产，不执行配置脚本或一次性结算，不处理其他遗留问题。整合基线为 `2efa7789`。

## 纳入主线

- **S1 Overview 夜盘**：恢复 ET02 统计桶选择、发布校验及夜盘/周日回归，保留后续前端默认筛选。
- **S2 Massive 召回**：仅更新 ANNX、ORKA、MNOV、BIOA 的专用规则，允许摘要和独立大写代码命中，保留原 8 个以及后续新 ticker 的既有配置。保存最终修正的测试与历史生产回执；未再次写生产配置。
- **S3 全局消息源**：纳入 OCC/The Block、Ledger/AT&T 路由、Verizon 构建块发现、Calcalist 冷上下文恢复。保存 12 月 18 日历史覆盖包及验收，但不重复运行。
- **S3 生产底座依赖**：主线原来缺少 SEC Latest 模块，现将生产已有的 HTML/Atom、CIK roster、规范 SEC 入口、同 accession 去重、索引缓存、共享请求预算和采集时钟补齐到主线；不只归档一个无法在主线运行的空页补丁。
- **配置可重建性**：保存已验收的 12 个 IR 端点路线/LEU Q4 合同、ORKA/BIOA locator。Nautilus 的源/绑定配置修正保存在历史幂等脚本与本次合同摘要中，没有创造新 runtime source 或清除显式配置。

生产源码通过只读获取后逐差异审查。`live_repository.py` 只增加 SEC 同 accession 处理，主线的 JSON CAS、续租 fetch_round、binding 缓存及其他事务实现全部保留。`repository.py`、`live.py`、distribution、JEV、迁移/清理及正文模块等 11 个主线文件逐字节保留（忽略 CRLF）。最新 Site Access、代理流量、Google/CMS/DTCC、IBKR 新闻与第五批生物医药开发没有被旧生产副本覆盖。

## 新增资料归档

整理了迁移基线之后新增的 **29 份顶层开发/验收/调查报告、68 份必要配套文件**，并保留 **66 条本地 changelog 去重记录**。另外保存了本次收尾记录、历史设备审计的可移植版本与精简审计摘要，以及 S3 自带的报告和受控证据。

[逐项归档清单](evidence/surface-finalize-20261221/archive-manifest.json)记录源文件原始 SHA-256。归档时只规范了少量本机绝对链接和历史状态说明，没有将旧日期的证据改写成今天的新验收。

原始对话、配置/凭据、大量重复生产源码、原始 journal/job 转储、二进制 sysstat 及一次性写入脚本仍为私有材料，不推入仓库；必要结论、原哈希索引和相关摘要已纳入。历史设备审计中的“未合入”是收尾前快照，不能视为本次收尾后的状态。

## 定向回归

**324 项离线定向回归通过，3 项旧 fixture 在干净主线独立复现后排除。** 完整回执见 [回归 XML](evidence/surface-finalize-20261221/targeted-regression.xml) 和 [基线复现 XML](evidence/surface-finalize-20261221/baseline-known-fixtures.xml)。仅保留一条原有 Yahoo 转义字符串弃用警告。

三个旧 fixture 在干净 `origin/main` 源码上独立复现失败，按本轮范围排除，未修改对应业务：

1. `test_configuration_preserves_body_binding_semantics_and_is_idempotent`：仍注册已退役 `via_satellite`。
2. `test_subscription_migration_is_atomic_idempotent_and_hebrew_is_scoped`：缺少现行 Massive terms。
3. `test_initial_company_terms_are_created_only_when_absent`：旧配置工具样本缺少 Massive terms。

回归覆盖夜盘/周日、四 ticker 摘要召回与原规则保留、SEC 空尾页/CIK/恢复游标/同 accession 去重、共享预算、OCC 类型过滤、Verizon 轮换缓存和 CSE 有界恢复。所有测试均使用 `--offline`，未调用模型、发布商或 IBKR。

## 范围与同步验收

S4 W3 回测、S5 提醒配置化及其他迁入前成果均未纳入本次提交。主工作树既有删除、skip-worktree 和未提交历史开发受到保护；主线更新前保存原文和引用，已纳入的本期文件使用主线整理版，迁入前未提交文件继续保留。

代码与资料已通过两笔提交 `3e0f8ca3`、`29de2090` 普通 fast-forward 推入 main。本机 main 同步至 `29de2090` 后，165 个纳入路径与远端 main 的 Git blob 全部一致，本期文件没有未提交差异；S4/S5 代码不在提交范围。原有 2,233 项删除、6,208 个 skip-worktree、1,585 个未跟踪文件及 8 份历史修改均已核验保留。原始完整 changelog 另外保存在本机专用备份和保留 stash 中。此次没有生产发布。见[主线同步回执](evidence/surface-finalize-20261221/main-sync-receipt.json)。后续仅以文档提交记录本回执，不改变已验收代码。

[源差异审查](evidence/surface-finalize-20261221/source-integration.json) · [公开配置合同](evidence/surface-finalize-20261221/approved-config-contracts.json) · [验收摘要](evidence/surface-finalize-20261221/acceptance.json)
