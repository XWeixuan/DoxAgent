# ALM 初始化修复与定时观测完成

北京时间 2026-12-01 03:06 复核：ALM 原 run `init-alm-8e0e8ddfac534368af7bdbb8a4510f26` 为 SUCCEEDED / VERIFY_READY，全部顶层节点成功，激活 revision 为原 run + `-activation`，Bus / Runtime ACK 有效。Control RUNNING，initialization_failed=false、initialization_incomplete=false。实际于 02:28 完成。

事件库已激活 v1，当前 ACTIVE 事件 21 个；全局 RUNNING / QUEUED 初始化为 0，当前 Control 亦无指向未完成初始化的 ticker。

## 原因及修复

O2 Survey 第 002 分段将 D59 的 `semantic_role=FACT_OCCURRENCE` 与 `status=GENUINELY_PERIOD_WIDE` 组合使用。该状态只允许 EVENT_OCCURRENCE，原校验拒收正确。原恢复路径会再次验证同一 Worker 成功但业务产物无效的回执，并在分配新尝试前再次抛出异常，原地重复失败。

修复仅使上述回执在业务校验失败时返回不可恢复，由原 durable 流程在既有预算内分配新执行身份；有效回执仍准确复用，冻结 projection 和派发身份一致性保护保持原样。未放宽日期语义或正式发布校验，未改写 D59 为伪造成功，也没有修改提示词或交易执行。

14 项 Survey 回归通过，覆盖无效分段重新派发、有效分段不重跑、有效成功派发复用、原 cutoff 与上游保留。代码 3d4bcf0bc889a4587afb5e2bff71624f5d332709 已发布 origin/main，仅替换 Initialization 的 remote_runner.py；部署前核实本地 HEAD、origin/main 和生产文件 SHA-256 一致。

## 原断点恢复与验收

通过 Control revision CAS / 幂等 key 提交 RESUME_INITIALIZATION，operation `7e11452c74714831b65b7446c34da3d0`，恢复同一 run。原 cutoff `2026-11-30T15:22:20.454649Z` 不变，D1、CDECR、Survey 001 未重跑。恢复前 405 个成功节点的完整序列化哈希，在恢复后及最终完成时均全部一致。

被拒绝的原日期 ledger 和成功基线保留于远端 `/data/initialization/operator-recovery/alm-20261201/`；没有改写或删除原失败证据。

恢复后完整休眠 45 分钟再检查：02:21 已推进 O2 全局协调；再次完整休眠 45 分钟，03:06 确认全部成功。休眠期间不轮询，每次唤醒动态扫描全部初始化及 Control 当前失败/未完成指针，未发现新增 ticker。没有创建后台自动化、cron 或常驻监控器。至全部初始化成功，本轮观测结束。

证据：`artifacts/alm-survey-tests-20261201.log`、`artifacts/alm-survey-release-20261201.log`、`artifacts/initialization-watch-20261201-*.json`、`artifacts/alm-final-20261201.json`。执行成功及 ACTIVE 数量不代表所有外部研究来源都无质量限制。
