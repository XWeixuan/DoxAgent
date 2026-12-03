# 全量轻量模式：30 分钟观察与 W4 页面适配

观察窗口为 **2026-12-03 07:14:47–07:44:47（北京时间）**，完整持续 30 分钟；最终取证 07:44:50。观察结束后才开始产品代码修改。每 5 分钟读取一次最近 2,000 行范围内的窗口 Case 与调度健康，不扫全历史，不生成测试业务消息。逐次快照与逐 Case 路由审计保留在本目录。

## 观察结果

18 个新 Ticker-Case，覆盖 9 个 Ticker；17 次 W4 模型调用、1 条来源豁免。W4 原始判定 PASS 9、DROP 8，豁免单列；最终归档 13、实际进入 W3 5，五条交易决策及五条 Operations 均 COMMITTED、每个 Case 的两阶段保持同线程。普通轻量画像为单 Sol/high/default。无新增技术失败、调度无 degraded admission；既有 maintenance 错误计数 29 在窗口前后未增长。

|Ticker|Case|模型 PASS|模型 DROP|来源豁免|实际 W3|Operations COMMITTED|
|---|---:|---:|---:|---:|---:|---:|
|COIN|4|0|3|1|1|1|
|SNOW|7|7|0|0|3|3|
|CEG|1|0|1|0|0|0|
|ONDS|1|0|1|0|0|0|
|INTC|1|0|1|0|0|0|
|NBIS|1|1|0|0|1|1|
|MU|1|1|0|0|0|0|
|BE|1|0|1|0|0|0|
|SECZ|1|0|1|0|0|0|
|合计|18|9|8|1|5|5|

8 条 DROP 全为 W1 NEW，均仅执行 archive_message，无 W3、Operations、W1 R3 或新事实副作用。1 条 COIN rg_prediction_markets 以 csv_rank_43 豁免，未产生 W4 Turn。5 条模型 PASS 因 W1 OLD 归档；说明 W4 PASS 9 并不等于实际 W3 5（另有豁免 NEW 进入 W3）。

W4 模型过滤率 8/17=47.1%；占全部新 Case 8/18=44.4%。若只按原 W1 NEW 路由，本窗口应进入 W3 的 13 条减少到 5 条，减少 8 次、61.5%。该比例仅描述本窗口，并非长期过滤率或准确率结论。

17 次记录的 W4 新增等待均为 0ms，样本 P95=0ms；W4 Native 用量的现有账务估算合计 **$0.0102688**，不是供应商最终账单。窗口没有 IR/SEC Fast Lane 自然样本，不据此声称其实际生产覆盖验收；既有功能测试继续提供该路径保障。该小样本不能证明长期 P95 或重大消息零误杀。

## 页面及读取层变更

- 轻量运行链路图增加与 W1 并行的 W4，可点击查看原有节点列表；W4 DROP 连到归档。完整模式布局保持原有业务节点。
- 研判明细增加 W4 PASS/DROP、理由、R1 调用尝试/耗时；来源豁免展示 SKIPPED_SOURCE 和依据、不伪造 PASS/耗时；技术失败明确按 W1 放行。W4 DROP 时 W1 R3 显示“W4 已过滤”。历史未记录有明确空态。
- Overview 消息卡增加 **W3 PASS**：复用 graph_cases/W3 的 Ticker-Case 去重计数，按现有交易日、Ticker 范围和冻结 watermark 读取。只统计有执行证据的 W3 Case，包含豁免及技术失败放行；不计 W1 OLD 的 PASS、纯排队路由或双分支重复调用。
- 现有 serving 小字段白名单增加四个 W4 字段及 w4_enabled 布尔值；Case 明细仍是按 Case 选择字段、节点分页读取。没有新增数据表、定时器、轮询频率、LLM 调用或业务写入；Overview 每次原有刷新多读一个现成聚合桶。W4 图记录沿用原有按 Case 更新投影。
- 一次性补投影仅检查最近 2,000 个源 Case 头，最多 500 个 W4 Case；只合并 W4 小字段并重算读取层图，保留原业务数据，不重放 Runtime。补写前保存私有旧记录。

## 验证与发布

相关后端 50 项通过，补充排队 W3 不计数检查后 W4 专项 12 项通过；前端 78 项单测通过，14 项浏览器检查通过（1262/1559px，包含旧轻量模式及失败 KPI 回归）。TypeScript、目标 ESLint、schema 生成和生产构建通过。构建仍有原有 >500k chunk 提示，本轮未为此重构。

发布角色限定 API、Projector、Maintenance、Web；基于各角色当时不可变镜像叠加所需文件，保留前一镜像。Scheduler、Worker、Control 和交易执行器保持原进程及配置。正式发布回执另附 production-ui-proof.json。


正式发布完成：应用提交 **ccb218c1f37ce742b67a865338f3c7843059e3ae** 已推送 main，API/Projector/Maintenance/Web 于北京时间 **08:03** 前完成切换。四角色镜像与候选一致，目标文件哈希零差异；API/Web healthy，全部 running/restart0。五个业务角色容器 ID、镜像和 StartedAt 均未变化。前一版本镜像及 0600 私有回退快照保留在正式 release owner 目录。补投影短暂停 Projector，合并 48 条（OK43/豁免5），无缺失记录，随后已恢复并追平四个源，error 均为空。

生产 API 实测 Overview 200/0.062s，三条代表 Case 200/0.148–0.258s；DROP 的 W1 R3 正确标记 W4_DROP，豁免 attempts=0/decision=null，MU PASS+OLD 继续归档。链路读取通过 W4 NodeId 验证，COIN W4=4、进入 W3 边=1、DROP 归档边=3。测试时整个交易日 Overview messages=1234、w3_entered=941；该累计值包含观察前历史，不可当作本次 W4 的过滤率。

本轮发布未做全站资源重构。磁盘发布前剩余 9.7GB，发布后 9.6GB，未进行额外清理或删除回退镜像。
