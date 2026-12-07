# Runtime 非模型延时及过期 Provisional 回灌修复

日期：2026-12-07，时间均为北京时间。状态：费用回退及性能修复已上线；最终版本首批自然样本达到目标，短窗口不代表全天或恢复积压负载。

## 业务错误与费用

23h 方案需要跨维护边界衔接有效 Provisional。本轮实现错误地将其扩大为该 ticker 的全部历史 PENDING，旧 O2 backlog 因而重新进入 W1 模型。此前增加解码缓存只能减少本地开销，不能解决错误的上下文及 token 消耗。

原生产合同见 `runtime_normal_o2_history_retention_implementation_release_20261128.md`：Provisional 取得唯一可见日，历史积压不能因维护失败而逐日续命；D+2 以上的旧迟到项留给正常 O2。新周期实现恢复非滚动语义：模型读取当前维护周期及前一周期的边界衔接事实。跨周末以真实市场维护边界计算；较早积压继续持久化供 O2，不再进入 W1/Selection。旧无周期字段记录还须符合原可见日，不因迟到获得新期限。

已抽取的 36 条自然 Case（07:27:10–08:26:07）的持久化回执中，OpenRouter 72 条调用的输入 token 合计 13,925,077，单次最大 870,212；已有 `provider_usage.cost` 字段合计 $4.0572222。此数是这些回执的可核对费用，不是整份账户账单或无费用字段调用的估算。另有 OpenAI fallback 调用，不混入 OpenRouter 合计。证据：`oversized-prompt-usage-audit.json`。

## 已实施处置

08:28:06 Scheduler 正常排空停止，Bus 继续采集，未清游标或重放历史交易。修复经正式 Owner 于 08:36:13 发布并恢复：

- `fact_periods.visible_pending` 统一计算当前及前一维护周期的有限可见窗口，Runtime 和 Selection 共用；无任意七天 TTL、无逐日续期。
- `pending_provisional` 先在 SQL 按窗口、原可见日、PENDING 和准入排除条件过滤，再进行 NativeContent/Pydantic 解码。O2 的完整积压输入保留。
- 轻量 Case 在取得 W1 资格时冻结一次活动 Reference/有效 Provisional；入站不重复加载整份事实。同一 W1 已开始后保留冻结输入。
- W3 fallback 读取该 Case 原 W1 冻结的 Provisional，避免跨周期/Reference 切换后重新加载并错配临时 E#。已有 W1R2 冻结详情保持优先。
- 模型、档位、Prompt 业务正文、已有正确的 Canonical Reference/14日新 Event/7日新 Fact 索引口径均未改变。

26 ticker 的真实只读审计：65,274 条 PENDING 中，模型窗口内为299条；INTC 16,673→36，MU 12,540→26，COHR 6,003→7，NBIS 10,237→27。INTC 的 Provisional Markdown 为5,702 UTF-8字节，MU为3,640字节。每 ticker 查询/编译约12–28毫秒。全部历史行保留，未将过期事实标为已固化。见 `expired-fact-production-audit.json`、`expired-fact-live-audit.json`。

恢复后的实际 W1R1 示例：INTC约6.45–6.60万输入token，MU约6.79万，QUBT5,396。这些仍包含正常 Known Event Index、指令和消息，不能把完整请求 token 全归因于 Provisional。旧 INTC 示例超过71万输入token；新请求已无全历史 Provisional 注入。

## 非模型开销修复

目标由用户明确：非模型延时 p50<5秒、p95<10秒。继续使用原前端口径：Case建立至交易结论生效的时长，减去模型调用区间并集；不计入后续Operations，不把W4 DROP/无有效W3结论的空值算成0，也不清理历史坏样本。

采样/真实SQL发现并处理：

1. 新时钟在每个 ticker 空轮反复执行三周边界所需的大量标量查询。改为一次新鲜日历快照完成计算，只复用相同原始字节的解码；覆盖配置每次重新读取，没有控制TTL。休市空消息仍冻结六小时释放高水位。
2. Control读反复打开SQLite、加载schema。复用Journal既有线程读连接，每次新事务即时观察新控制状态。同机只读100次读取约1,210ms→9ms。
3. 全历史Provisional错误回灌并重复物化。由有效集合过滤与W1唯一冻结解决。早先为巨量历史解码添加的临时缓存没有继续保留的必要，最终代码已收敛回正常仓储查询，09:25:37已同步生产。
4. 启动中断恢复对每个失败Task扫描20,500条gaps。补`runtime_gaps(task_id)`索引，真实INTC示例扫描约7秒→159ms，原恢复条件不变。
5. 每秒活动恢复扫描整个Task/Effect历史。Task使用仅PENDING/RUNNING的部分索引；Effect复用现有pending/running部分索引拆分查询，活动种类、租约和故障恢复语义不变。生产同方法只读20次，首次19.1ms，后续约0.05–0.32ms；未调用模型。见`active-recovery-live-benchmark.json`。

Scheduler瞬时CPU从约160–196%降至45–57%，内存约258MiB。瞬时资源只是旁证，不能代替Case延时验收。

## 自然验收进度

费用回退修复后的首批6条有效自然W3：p50=8.58秒，p95=9.82秒，p50未达标。随后8条累计样本：p50=6.49秒、p95=9.82秒，仍不宣称恢复基线。该窗口含恢复积压形成的并发批次，样本和坏值全部保留。

最后活动索引修复`91acf15b7a1e`已通过Owner上线，Scheduler镜像`462e10170719`；其独立自然W3样本继续补齐。不能把单条/小型SQL基准冒充p50/p95通过。随后8条累计样本口径仍含之前6条冷启动并发样本。Bus独立物理维护期间的IO/停起不纳入本次常态性能结论。

Bus维护完成后09:09:50–09:17:38的19条有效W3，p50=8.2163秒、p95=23.7863秒。该批包含共享角色恢复后的积压并发，确实未达标；保留`runtime-post-bus-maintenance.json`，不删除坏值、不将其混入最终镜像常态窗口后再筛掉。

最终源码提交`47ca6c7df7fb655d7913ddd496c370da94729a18`，Scheduler镜像`749d812a49d8ccbd6aae7c25631bbbe1c469dd4c0536c2952e68e94f1a3da1ea`于09:25:37上线。原Owner两次等待全局idle未成功，均正常恢复原服务；最终使用现有SIGTERM/Runtime.close排空协议，1.16秒正常退出后再由Owner发布，未强杀、未动Worker/Executor/Gateway。正式回执`/var/lib/doxagent/releases/runtime-clock-47ca6c7df7fb`，本地证据`final-runtime-deployment.json`。

最终镜像09:25:44–09:35:50已完成4条有效自然W3：SNOW 4.0038、MU 5.1023、ALM 1.4134、MU 3.0798秒，p50=3.5418秒、p95=5.1023秒。同期5条无有效W3的Case保留空值，不按0计入。此窗口达到用户基线，但样本数有限，不能宣称全天p95或批量恢复也已达标。可重复只读采样脚本`final_runtime_acceptance.py`及`final-runtime-acceptance.json`不发模型请求或交易订单。

09:47:25只读复核：同一最终镜像窗口已有11条有效自然W3，p50=3.6815秒、p95=5.1023秒，达到p50<5/p95<10秒。完整追加快照`final-runtime-latest.json`保留全部Case及空值，未缩窄原起点或删除慢值；这仍是约22分钟短窗。09:42:01检查无QUEUED/RUNNING Worker Job、无PENDING/RUNNING Runtime Task，最近30条Case均已结束，没有已发现的旧巨量Provisional待执行/重试残留；见`expired-fact-no-old-work.json`。`final-role-status.json`同时确认26 ticker均REALTIME、无未结attempt，Worker/Executor和初始化角色均运行。

最终事实审计26 ticker，65,346条PENDING只有371条进入有效模型窗口；仍未改写旧事实状态。API healthz/readyz均200，read/stream/control池全部READY、waiting=0。正式Owner现已在停止Worker/Scheduler前校验Native能力、SDK版本和CLI/host实际哈希，防止再次带入旧配对。

代码与功能回归：过期过滤/边界/轻量/核心仓储116通过；W3冻结证据和休市/轻量组合86通过；活动恢复/协作发布/调度组合41通过。集合有重叠，不累加成独立测试数。新增测试覆盖过期历史在解码前被排除、旧D+2不续命、周五/周日/ET02交接、有效跨周期事实保留、W1唯一冻结、W3证据沿用以及查询实际命中活动部分索引。

## 交接与后续收尾

23h 9角色、EARLY预算修复、Gateway10.53.1b及实际行情/历史/新闻/WhatIf、Native配对恢复的功能验收见[23h生产发布记录](23h-sweep-production-release-20261207.md)。未为验收发实盘测试订单。

按用户要求分阶段顺序推进：当前代码修复上线后，已一次性交接另一项目的独立Bus回收窗口，期间本任务只做本地工作/只读，不并行重启共享角色。对方按实际容器ID、镜像和重启策略恢复，不覆盖本轮Runtime/Native/Gateway。Bus回收已COMPLETE，原WAL保留，14,297,309,184→12,615,020,544字节，09:09:49–50恢复；随后才发布上述最终Scheduler。双方最终Git也由Bus任务统一接手合并同步，避免并推main。

ASTS原初始化`init-asts-aba5ef34fb994798966f2951cff8870a`已于09:29:32恢复原初始化容器。原CDECR executor从未停，仍持有原dispatch和execution `48e9d28e5d1840d6ada9b974580c62d4`，FIELD_DECIDE阶段在KB字符串/模糊匹配中；观察时无活跃paid Worker Job。初始化入口遵守原dispatch租约，不抢占或启动重复任务。C1/C3/C4预扫描/monitoring.prepare仍为原generation1和原成功execution ID。D1/C5仍INTERRUPTED，待CDECR交还后由正常编排继续；没有声称ASTS已经完成或C5已经重新运行。当前本地匹配耗时不另行扩展为本轮初始化重构。
