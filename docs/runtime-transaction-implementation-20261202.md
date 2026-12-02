# Runtime 事务减负实施与发布验收

实施方案：`runtime_transaction_architecture_lean_optimization_plan_20261202.md`。独立工作树 `D:/DoxRuntimeTxn20261202`，分支 `codex/runtime-transactions-20261202`，基线 `00ca24cf4`。2026-12-02 开始，跨日至 12-03；时间以北京时间为准。

## 实施内容

| 方案批次 | 已落地的业务执行变化 | 保留的正确性边界 |
|---|---|---|
| A：减少锁与无效工作 | SQLite Repository 删除私有 RLock；Case 身份查询只读标量、冲突解码在 gate 外；Policy 激活编码锁外；日结算仅 patch daily_status。空 PIN/WATCH 不查状态，有动作只读一次；WATCH 输入共享 | InMemory 锁、唯一键、CAS、资源引用和整次结算原子性保留 |
| A：减写入与 owner 工作 | 技术 namespace 不生成新的 CDC；Journal 内容先准备再写；terminal 不展开 Native 大请求；paid Job 编码一次并共享 Native 引用 | owner 原始记录及 Native 引用触发器不删除；旧 receipt 完整兼容，不清历史、不重置 epoch |
| A：Worker ACK | SQL compact 与文件分离，先完成 resident release；cleanup 元数据支持 request 清除后重试；仅新 W3 Trade/Ops 停写重复 audit 镜像 | paid receipt、Worker JobStore、Native 历史保留；非 W3 audit 不变；旧 compact ACK 不删除新 release 义务 |
| B：原子登记 | Task claim＋Control dispatch、同库 Case＋admission、READY 绑定＋冻结 request＋准入合并 | 原 idempotency key、控制 epoch、lease/fencing；明确 404 才允许新派发；未知受理不改作未受理 |
| B：结果提交 | 正常 v6 Stage 与业务提交合并；双分支齐全后同事务提交；当前 Effect 同步 Future 直连既有 SQL owner | 独立 paid completion 屏障保留；一成功一失败先保存成功分支；不合并外部调用；恢复不重跑成功模型 |
| B：写协调 | SQL owner、gate 各自同级 FIFO；执行重试预算扣 callback（含 gate/BEGIN）和退避，不扣尚未执行的队列等待 | 队列容量、30 秒执行预算、阶段 deadline、Job 执行优先级、Native RPC gate 均不变；不是跨进程全局 FIFO |
| C：输入与后台 | REALTIME header-only 延迟正文至原 inputs_ready 冻结；可靠 Task 派发在 Bus cursor ACK 前；按轮次读取、复用回执时钟；A/B 公共准备共享 | CLOSED、缓冲消息、旧整体 Native 格式保留完整读取；消息身份不变；每分支仍独立物理线程、配置与请求 |
| C：后台让出 | 在线 Runtime 业务事实回存单 kind 16 条/64KiB、每次一页；Native GC 按单资产，短状态事务分离、SQLite 忙时本轮让出；DDL 移启动迁移 | 离线 Read 重建保留原吞吐契约；其他 Source 的限额不变；引用/hold/rename、隔离期和恢复保护保留 |

Operations 增加现有 BoundaryTrace 子 span，区分 fence、幂等、provisional、WATCH、PIN、业务提交；无新诊断表或正文日志。

## 有意保留与实现选择

- Effect.finish 继续独立提交，保留真实 owner 完成时间；方案明确允许这一边界，不用提前打终态换取少一次写入。
- paid invocation 与 receipt 保留原逻辑结构，复用一次编码的 Native 引用，避免再造一种大对象薄引用协议，兼容旧 generation 晚到结果。
- 共享准备只存于当次双分支的已有 shared_trade 生命周期，不新增全局缓存或协调层。
- 不扩 READY、线程池或重试预算，不降低实时并发，不更改 Prompt/Skill、模型路由/参数、Schema、交易规则、O2 义务。
- 发布以每个组件实际当前镜像为底，仅覆盖其使用的变更文件；先核对这些文件与审查基线一致，避免覆盖其他会话的已发布业务功能。

## 本地验证

覆盖 v6/双任务/快速单任务、付费回执、恢复、Worker 生命周期、初始化、Control/Executor、Read 生命周期及入站原子性。新增回归验证 FIFO 前置不饥饿、35秒虚拟排队仍可局部重试、同步 Future context/禁止 loop 或 owner 自等、技术 CDC 不丢 owner 引用、空动作零查询、延迟正文冻结、READY/request/Control 原子回滚和 terminal 写 owner 零 Native 读取。

已完成的代表性测试组：109 项 Worker/初始化/资源生命周期；84 项 Control/Executor/W3/正式发布；63 项 Runtime/热路径/新增回归；51 项最终 v6/双任务/快速单任务。测试组有重叠，不把它们相加为唯一覆盖数。

已用原始源码复现的历史 fixture 失败单列，不按本次回归处理：旧消息源目录的固定列表断言未覆盖新增来源；一个入站 activation mock 缺 running_mode；旧 CLOSED recovery mock 缺 prepare_case_inputs；一个 OOM 并发计数原本 7/8；存储退休 fixture 原本 unit_hours 为0。完整旧 Message Bus 测试组遇历史断言后中止，未宣称全仓全绿。入站旧“ACK先于派发”测试已按方案改为“可靠 Task 先派发后 ACK”，正文完整性由单独回归验证。

隔离成本探测保存在 `artifacts/audits/runtime_transaction_implementation_20261202/`。它使用假 SDK，不等同生产延时；仅用于验证减少提交和 Native 读取，而非承诺某个压缩比例。

同一 fixture、同一双分支批回调、分别载入冻结生产源码与本分支的对照结果如下。范围仅为表内宿主片段，不能相加为整个生产 Case 事务总数。

| 片段 | 原 write commits | 当前 write commits |
|---|---:|---:|
| W1/W2 至路由 | 20 | 19 |
| 单 Trade 宿主 | 13 | 12 |
| 双 Trade 宿主 | 20 | 17 |
| Operations 宿主 | 7 | 6 |
| 独立 request/receipt 包装 | 3 | 2 |

terminal SQL 写事务的 Native 文件调用为0。回执重放无需新写入或新 owner 提交。实际 Worker/READY/Native/Bus 不在此 fixture 中，不能用这张表推算端到端延时收益。

对于方案所述窄 patch，已处理状态结算、阶段结果、业务提交及 Task 收尾；未增加通用 Case 字段变更跟踪器。仍会扩展冻结输入的 W1/W2 保存和需要完整恢复的 Case 保存，继续在锁外准备 Native 引用后原子更新，并保留并发 W1R3 合并。没有把这些更新强行改成“只写 status”；不可变内容按既有 hash 复用，不重复写正文快照。剩余编码成本需据实观测，不能把它描述为所有 Case 保存均已变成窄 SQL patch。

## 发布及30分钟真实观察

运行代码提交 `f87bd3a02cd16679e586dc02340e1c929ed9c31c`；后续发布脚本修正提交至 `5162fb689`，均推送独立分支。未合并或强推 main。

正式发布13个角色：Scheduler、Worker、Bus、Projector、Transport Maintenance、Maintenance、Control、Executor、API、Delivery、O4、Initialization、CDECR Executor。以各自当前镜像窄覆盖，保留近期消息源和退出定价等其他功能；各角色镜像/文件 hash 均由正式入口核验。原始镜像、候选和实际发布记录保存在正式 release state。

Worker有在途W3、Scheduler始终有owner时，瞬时idle检查数次拒绝替换；随后使用现有SIGTERM正常排空入口，Worker保持服务至在途结束。正式owner再次确认没有queued/running Job后替换Worker及Scheduler，没有SIGKILL或取消W3。切换完成于北京时间2026-12-03 **00:17:24**。

发布后发现并修正了**迁移脚本的元数据清单问题**：最初仅传 `tables=('runtime_values',)`，该 API 同时改写 capture_meta，导致元数据清单缩窄。其他24张业务表的实时capture触发器一直保留，没有停止采集；但元数据会影响后续治理/快照，不能留置。脚本改为按实际已安装的完整25表清单迁移，并验证25表清单、三类技术predicate和epoch均正确。未回填历史、重置epoch或重跑模型。

修正后重新计满30分钟，正式观察窗口为北京时间 **00:28:56—00:58:56**。同时保留00:17发布起的全部样本（包含启动MISS），不通过重新起算删掉冷启动长尾。窗口不足完整业务日及300闭合Case，不宣称长期SLO稳定达标。

观测仅取最后500条Case的标量头、选定Case/Stage/Job的索引查询、现有完成时钟和有界日志。Native Source较大时，从唯一Standard Message ID点查不可变Stream发布时间，不展开正文。SDK/API区间取并集，W1R3后台区间不抵扣；缺失区间列unknown，不按0。该算法是历史可比SDK外口径，SDK内部工具/控制耗时不能完全分离，不能替代严格“只扣模型推理”的验收。

## 30分钟结果与结论

正式窗口按**新建 Case cohort**统计：2026-12-03 00:28:55.605—00:58:55.605。收尾读取于01:00:25完成，48个Case均已闭合，无右侧未完成样本；其中37个普通双任务W3均完成Trade和Operations，其余11个不需要W3。无Case失败、W3阶段失败或Effect重试，W1/W2已记录轮次均为OK。窗口外新增的在途任务仍正常运行，没有为验收停止准入。

对照窗口为首次组件切换之前的23:35:48—00:05:48：61个Case、52个完整双任务W3。均以相同API/SDK区间并集计算，单位秒：

| 历史可比SDK外口径 | 对照 P50/P95 | 本窗口 P50/P95 | 本窗口样本 |
|---|---:|---:|---:|
| Bus发布时间→Case准入 | 0.380 / 1.236 | 0.294 / **1.517** | 48 |
| Case→Trade提交 | 5.912 / 10.993 | 3.805 / 5.817 | 37 |
| Case→Operations业务提交 | 9.364 / 14.923 | 5.370 / 7.887 | 37 |
| Case→Operations owner返回 | 9.440 / 14.983 | **5.405 / 7.943** | 37 |
| Bus→Trade提交 | 6.573 / 12.004 | 4.086 / 6.650 | 37 |
| Bus→Operations owner返回 | 9.787 / 15.870 | **5.829 / 8.553** | 37 |

重要结论：W3关键链在本窗口没有回退，长尾明显下降；**完整链路P50<5秒仍未达成**。Bus入站P95上升0.281秒，最大2.029秒；不能将它藏在W3收益中。该变化样本较小、无固定长等待或积压证据，尚不能认定结构性回退，但须在后续同等到达密度下复验。

两窗口处理量61→48，W2召回/后续轮次、ticker构成也不同。因此不能把全部改善严格归因于本次代码；隔离fixture证明的是工作量减少，生产数据提供的是当前可达表现。没有达到完整业务日及300闭合Case要求，且SDK内部工具时间不可分离，**本次不宣布严格非模型SLO或全业务稳定验收通过**。

### 冷启动与资源生命周期

- 正式窗口74次分支领取：72 HIT、2 MISS；末次READY为6。没有降低实时并发或改变库存配置。
- 保留00:17发布起至00:58:55的全部样本：53个Case、42个完整W3，含80 HIT、4 MISS；完整Case P50/P95为5.524/7.859秒，最大8.872秒；Bus起点为5.877/8.358秒，最大9.650秒。启动MISS没有被重新计时排除。
- `w3_ack_pending`收尾为0；两个历史`w3_resident_release`标记与发布前相同，没有新增积累。它们未在本轮被无依据清除。
- 13个发布角色均正常运行、restart为0；过往已停用的Guardian和一次性migrate容器不当作新故障。源epoch保留，捕获表清单为25；收尾Runtime/Bus投影游标各仅落后head 1条，持续推进。
- 中段→结束的Worker内存1.843→1.647GiB、PIDs328→290；Scheduler约936MiB→1.193GiB、PIDs55→62。未观察到Worker resident累积；Scheduler有增长，仅凭两个快照不能判泄漏或宣称长期资源稳定。没有新增常驻池或服务。

### 其他业务板块，及不能掩盖的异常

| 业务 | 实际证据 | 验收边界 |
|---|---|---|
| W1/W2 | 本窗口W1R1/W1R2各48个OK、W2R1 47个OK、W2R2 18个OK、W2R3 13个OK；后台W1R3 5个OK | 未发现输出或恢复失败，不把模型耗时变化归因于SQL优化 |
| 入站/消息Bus | 20个ticker消费游标追平；无实时delivery积压；入站P50降低但P95升至1.517秒 | 小幅长尾上升待复验，不能写“所有板块无回退” |
| Projector/Read | Runtime/Bus ACK持续推进，末次均距head 1条；API健康 | 没有新增持久投影积压；未做重建或全库扫描 |
| Read Maintenance/Transport | 有66条Read维护锁让出记录、1条Transport日志带锁争用；同时存在删除产出、retention floor与expiry推进 | 维护未停摆；旧容器日志已随替换消失，发布前错误率不可比，不能当作0 |
| Executor | 一次`configurations`维护在`BEGIN IMMEDIATE`等待259ms后回滚，hold=0；无订单状态写入或派单失败 | 原有独立维护lane按既定2秒起退避恢复；复核20份desired/active配置版本全部一致，无配置错误、无未结attempt。不能据一个短事务失败认定新回退；无真实新订单样本，尚不能验收下单时效 |
| 采集/BODY | 两条Collector HTTPStatusError；实时delivery无积压；3879条历史recheck最早来自11月9日，观察中数量不变 | Collector/BODY自身HTTP实现未改；这些现象不混入W3内部耗时，也不凭它们反推Runtime根因。缺同口径HTTP延时对照，不能宣称采集时效全面改善 |
| 初始化、D1/D2/D3、O2/O3、Delivery/O4 | 服务健康，共享调用方隔离/恢复回归通过；窗口未出现这些流程的代表性真实模型任务 | 自然样本不足；未人为发起付费初始化、维护或订单来制造验收样本 |

Executor异常的完整位置为`trade_execution/worker.py:_periodic → configurations → ExecutionConfiguration.apply:124 → repo.transaction → Journal BEGIN IMMEDIATE`，属于配置维护准入失败，不是订单提交失败。保留为后续精简“无变化仍入writer”的候选；本轮没有借异常日志修改交易配置、资金或定价规则。

### 剩余目标与下一步最小范围

1. 将剩余P50差额拆为实际W1/W2本地准备、暖Trade派发和合法Operations Resume/结果收尾，复用现有span，优先取消重复准备；不能把必要SDK控制RPC归为模型时间扣除。
2. 定向复验入站P95上升的少量消息及突发批次，不重新全库审计，不凭一次统计调大并发或timeout。
3. 当前仍有Case完整编码和Executor配置无变化写事务；只在确认其关键链贡献后做最小缩窄，保留冻结扩展、并发事实合并、资金/配置原子性，不新增通用变更跟踪层。
4. 在自然业务日补足300闭合Case及未覆盖工作流，再判断高争用条件下SLO。当前证据足以说明本窗口W3改善，不能替代长期验收。

本分支尚未合并main；后续主线全量构建需纳入这些提交，避免再次发布回旧实现。生产运行代码仍以正式release state记录的`f87bd3a02`为准，后续提交是发布脚本和本报告。

证据位置：独立工作树的`artifacts/audits/runtime_transaction_implementation_20261202/`，包括`deployed.json`、三次迁移核验日志、`baseline-final.json`、`observe-final.json`、`observe-since-release.json`、`executor-error.json`、`executor-config-check.json`、资源快照及隔离成本探测。证据文件未把正文或生产配置打包提交Git。
