# W4 DROP 筛选与轻量 Runtime KPI

本轮仅调整读取投影与前端。Case 列表增加独立 **W4 DROP** 标签和同名结果筛选，原归档结果、业务状态、研判明细均保留。筛选使用现有 Case 摘要字段和分页，不查询消息正文或 Native 历史。

仅当前冻结激活模式为 LIGHTWEIGHT 时，将 Policy 命中/相关卡片替换为 W4 PASS/DROP 和 PASS 比例。按当前 Ticker、交易日窗口和 view.seq 读取既有 metric buckets：成功模型 status=OK、decision=PASS/DROP 才纳入；按 Ticker-Case 去重，重试/重投影不累加。PASS / W1 OLD 仍计入 PASS，豁免、技术失败、未完成/无有效结果排除。比例为 PASS/(PASS+DROP)，没有有效判定时显示“—”；单边为零时正常显示 0 或 100%。FULL 模式保留原 Policy 卡片。

每个轻量 Case 沿原投影追加两个贡献项 w4_pass_cases / w4_drop_cases；比例在同一次已批量预取的读取内计算，不额外保存分母、比例或采样副本。沿用既有 Case 摘要、聚合桶、分页、水位、刷新与恢复路径。无新增表、索引、定时任务、模型调用或业务写入；页面刷新不扫描源历史。Overview 的“实际进入 W3”口径和实现不变。

历史补齐仅执行一次：按 Runtime 既有 ticker/trading_date 索引读取 W4 2026-12-03 06:15:23 上线后的少量状态/判定字段，不读取正文/冻结研究输入；每 128 个 Case 一批，用正常 ReadStore.ingest 更新两个贡献项、Case 与已有 graph_member 摘要。不会重算无关图指标或重放 Runtime；执行前保存 0600 私有旧记录，短暂停 Projector，业务调度器和 Worker 保持运行。

验证：59 项相关后端检查、78 项前端单测、15 项浏览器检查通过；TypeScript、目标 ESLint、schema 生成及生产构建通过。覆盖两档桌面宽度、DROP+归档共存及请求筛选、模式切换、空判定、冻结视图、Ticker/交易日范围、游标分页和重投影替换。构建仅保留既有大 chunk 提示。

发布与实测回执见同目录 production-proof.json。
