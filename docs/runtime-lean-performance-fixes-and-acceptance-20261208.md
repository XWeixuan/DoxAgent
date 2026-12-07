# Runtime 轻量性能修复与生产验收

2026-12-08。产品提交 `85ab9f146`，分支 `codex/runtime-lightweight-perf`；基底 `624b833d2`。本轮仅处理上轮性能报告中的六项重复工作，不改 O2 / Provisional Fact 生命周期、模型及提示词业务正文。

## 实现结果

| 项目 | 最终实现 |
|---|---|
| 市场时钟 | 入站、恢复各自一轮共用一次新鲜日历快照及纯边界结果；ContextVar 隔离调度线程，轮次结束清空并释放，下一轮重新读覆盖配置。没有跨轮 TTL。快照失败沿用原逐 ticker 错误处理，不阻止已拥有任务推进。 |
| uses_235 | 复用 `ActivatedRuntimeInputs.public_pin`，仅为判断模式不加载研究上下文；原模式检查间隔保持。新增薄包装 `identity_pin` 复用同一读取并携带 activation ID，W3 public-template 的原身份口径保持。 |
| W1 上下文 | 轻量入站仅固定版本身份。取得 W1 执行资格后，直接按 pin 复用/构建所需过滤 Index，不先编译随后丢弃的完整 Index；只冻结一次。前后以轻量身份复核真实激活变化，变化时重建，已开始的 W1 使用原冻结输入。兼容旧 Provider 的完整读取回退。 |
| 休市 W4 | W4 前不准备 W1 Index、Library Fact 集合、Provisional 或W1 Event ID水位；PASS、豁免、fail-open 后才进入 W1 准备。W4 DROP 无此开销。实时 W1/W4 仍由原执行器并行启动，资源和持久化恢复入口不变。 |
| Selection | 先用短事务冻结本 cycle/时点内的候选身份。空集只写最小快照（测试小于256字节），直接结束；非空再在事务外准备上下文并轻量复核版本。中断恢复保留最初成员，迟到、回填时间的候选都不能补入；判断阶段复用已冻结上下文，不再先做一次无用完整加载。 |
| 健康查询 | `min(due_at)` 保持仅 PENDING 的业务结果，显式使用现有 `runtime_tasks_recovery_active` 部分索引。未新增索引或改健康字段口径。 |

涉及7个产品文件：`persistent_runtime_v2/{coordinator,daily_index,schedule235,selection,service}.py`、`runtime_scheduler/v2.py`、`ticker_initialization/runtime_inputs.py`。与已交付 O2 专项分支的产品文件交集为 **0**；未合入或发布其 Native/schema/清理改动。

## 验证与量化

- 扩展回归 **158通过 / 4个既有fixture失败**，4项在当前改造前源码上逐项复现；失败涉及旧测试替身缺少 running_mode 或 last_success_at，不隐藏为通过，也未扩大修改范围。
- 专项覆盖：跨 ticker 共用计算、下一轮覆盖生效、空闲与失败路径、轻量身份读取、激活竞态重建、W4 DROP / PASS / fail-open、实时并行、冻结恢复、空Selection及等价健康查询。
- 生产只读对照 INTC V209、MU V159、COHR V71：旧链路与直接pin构建的 W1 过滤 Index **完全一致**，分别约137/146/62KB。没有模型调用或业务库写入。
- 无过滤能力的旧Provider保留完整加载兼容；生产Provider路径的 **完整 RuntimeInputSnapshot/完整 Known Event Index 加载为0次**，过滤Index只准备一次；旧链路为3次完整加载和2次freeze。

生产Scheduler同容器、隔离临时SQLite的5轮中位数（26 ticker）：

| 范围 | 原逐ticker路径 | 同轮复用/活动索引 |
|---|---:|---:|
| 恢复轮纯时钟 | 56.686ms / 26快照 | 2.401ms / 1快照 |
| 入站轮纯时钟 | 32.951ms / 26快照 | 1.235ms / 1快照 |
| 健康min查询，5万历史任务 | 3.5821ms | 0.0055ms |

以上是限定调用的对照，不能外推成总体CPU下降比例，也不代表端到端p95。临时库已清理，生产业务库未用于写入实验；无额外付费模型调用或人工订单。

## 生产切换

北京时间 **2026-12-08 02:11:01** 启动新版Scheduler，正式Owner约02:11:24完成切换与文件校验。

- 实际镜像基底 `749d812a49d8`，仅覆盖上述7个经过哈希核对的文件；新镜像 **`c0f7948456f9`**。
- 仅Scheduler替换，其他 **22个容器ID和镜像全部不变**。Worker、Bus、Collector、BODY、API、Gateway及交易执行器未切换。
- 先前两次30秒空闲申请遇到真实W3后处理，原角色均恢复继续服务；随后沿原Owner扩大协作等待到120秒，等任务自然结束后接受切换，没有强杀运行任务。
- 校验7个文件hash、Python编译及新pin入口通过；`unless-stopped`恢复，容器restart_count为0。发布代码已推送远端功能分支，未夹带本地W3/eval改动。
- 初始上线观察：入站和恢复心跳更新，admission_degraded_reason为空，runtime_tasks 活动查询为空。健康中的旧Maintain失败计数属于独立O2专项，本轮未改动。

## 自然运行观察与边界

截至北京时间2026-12-08 02:19:41，上线后自然Case 5条，有效W3非模型指标3条；p50为1.337秒、p95为1.456秒（小样本），最大1.456秒。无W3指标的Case保留null，没有折算为0。这个窗口只证明自然链路已运行，不据此宣布长周期p95达标。休市W4及17:55 Selection本轮由定向回归验收，未人为制造休市或付费Selection场景。正常Maintain竞争及长期全样本非模型p50/p95仍需独立O2专项和后续自然窗口验证，不能用上述微基准替代。

证据目录：`artifacts/audits/runtime_lean_performance_20261208/`。主要文件：`acceptance-summary.json`、`regression.xml`、`baseline-failures.xml`、`linux-benchmark.json`、`index-equivalence.json`、`deployment.json`、上线观察回执；`release.py`沿用正式Owner和release.lock，仅做窄覆盖。
