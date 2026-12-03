# W4 DROP 筛选与轻量 Runtime KPI

本轮仅调整读取投影与前端。Case 列表增加独立 **W4 DROP** 标签和同名结果筛选，原归档结果、业务状态、研判明细均保留。筛选使用现有 Case 摘要字段和分页，不查询消息正文或 Native 历史。

仅当前冻结激活模式为 LIGHTWEIGHT 时，将 Policy 命中/相关卡片替换为 W4 PASS/DROP 和 PASS 比例。按当前 Ticker、交易日窗口和 view.seq 读取既有 metric buckets：成功模型 status=OK、decision=PASS/DROP 才纳入；按 Ticker-Case 去重，重试/重投影不累加。PASS / W1 OLD 仍计入 PASS，豁免、技术失败、未完成/无有效结果排除。比例为 PASS/(PASS+DROP)，没有有效判定时显示“—”；单边为零时正常显示 0 或 100%。FULL 模式保留原 Policy 卡片。

每个轻量 Case 沿原投影追加两个贡献项 w4_pass_cases / w4_drop_cases；比例在同一次已批量预取的读取内计算，不额外保存分母、比例或采样副本。沿用既有 Case 摘要、聚合桶、分页、水位、刷新与恢复路径。无新增表、索引、定时任务、模型调用或业务写入；页面刷新不扫描源历史。Overview 的“实际进入 W3”口径和实现不变。

历史补齐仅执行一次：按 Runtime 既有 ticker/trading_date 索引读取 W4 2026-12-03 06:15:23 上线后的少量状态/判定字段，不读取正文/冻结研究输入；每 128 个 Case 一批，用正常 ReadStore.ingest 更新两个贡献项、Case 与已有 graph_member 摘要。不会重算无关图指标或重放 Runtime；执行前保存 0600 私有旧记录，短暂停 Projector，业务调度器和 Worker 保持运行。

验证：59 项相关后端检查、78 项前端单测、15 项浏览器检查通过；TypeScript、目标 ESLint、schema 生成及生产构建通过。覆盖两档桌面宽度、DROP+归档共存及请求筛选、模式切换、空判定、冻结视图、Ticker/交易日范围、游标分页和重投影替换。构建仅保留既有大 chunk 提示。

发布与实测回执见同目录 production-proof.json。


## 生产验收

应用提交 **dfb4ac8926191339b2f7e7265f6a7d8d85c3a06c** 已推送 main 并发布，2026-12-03 **19:43（北京时间）** 完成检查。API/Web healthy，四个展示角色 running/restart0，候选镜像与所有目标文件哈希一致；Scheduler、Worker、Control、Executor、Initialization 的容器 ID、镜像、启动时间均未变化。

一次性补齐 **512 Case**（460 模型成功、52 来源豁免），无缺失，4 批，流程约 12 秒。未重放任何业务消息，Projector 已恢复，四源 head/checkpoint 一致且 error 均为空。API 的真实 W4 DROP 筛选及下一页返回 200，列表约 0.036–0.072s；代表 Case 研判明细 200，约 0.168–0.220s。允许的 Operations HTTP 聚合也返回 200，并通过同一 RuntimeMetrics 生产器和线协议检查。

按各自冻结的“7天”视图独立读取 Native W4 状态/判定，核对聚合结果：

|Ticker|PASS|DROP|PASS 比例|其中 PASS / W1 OLD|排除的豁免|排除的未完成|
|---|---:|---:|---:|---:|---:|---:|
|COIN|12|31|27.9%|3|13|0|
|MU|27|26|50.9%|4|6|2|

同一视图重复读取比例不变，两页筛选无重复，所有筛选行均有 W4 DROP，原归档结果和 W4 明细保留。本轮无真实技术失败样本；其排除逻辑由专项测试覆盖。FULL 卡片、无有效判定“—”、单边零值由浏览器及后端测试覆盖。以上为检查时快照，非长期消息分布估计。

正式 release owner 保留四个前一镜像与 0600 私有配置快照；读取层旧记录保存在 `/data/ops/w4-filter-kpi-20261203/before.private.json`。如回退旧展示版本，需同步处理新增 Case/graph_member 的 w4_decision 字段（旧版本严格 schema 不接受该字段），不能只回退旧 API 镜像；两项新聚合桶可留存，旧代码不会读取。不要恢复整份全局配置覆盖其他生产发布。
