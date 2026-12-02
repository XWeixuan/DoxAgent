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

## 发布及30分钟真实观察

待正式发布后记录：独立分支提交、各角色镜像与文件哈希、CDC 迁移与 epoch、原 Job 恢复、30分钟观察起止、各业务错误/积压/延时。观察不足完整业务日及300闭合 Case 时，不宣称 P50/P95 SLO 已稳定验收。
