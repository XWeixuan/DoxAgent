# O2 / Provisional Fact 有限生命周期：开发与验收记录

日期：2026-12-07。产品代码提交：`ba1f18f59`（包含基础提交 `5fe54049b`），分支 `codex/o2-finite-lifecycle`，独立工作树 `C:/DoxO2Finite20261207`。基底 `624b833d2`。

**2026-12-08 更新：已完成生产发布与一次性清理。** 联合发布代码 `5851c2124`，正式回执见 [生产发布记录](o2-runtime-production-release-and-acceptance-20261208.md)。历史清理未调用模型；下一次自然 Maintain 的模型、激活与 ACK 仍待实际周期验收。以下开发和发布前预检数据保留原时点含义。

## 1. 最终实现

| 范围 | 实现与复用 |
|---|---|
| 处置合同 | 正式 residual schema 仅允许 DUPLICATE_FACT / DROP_INVALID；Fact 消费 D# 隐式形成 PUBLISHED_FACT。RETRY_PENDING 由工程层记录，fresh 使用空处置。旧 KEEP 在共享导入边界转换 DROP，初始化研究编排和提示词正文未改。 |
| 尝试身份 | Native Delta 增加 attempt_no=1/2，唯一键包含尝试号；原 atomic version、业务签名保持原义。已终结跳过、同次未完成恢复原批次、显式第二次才建新 Delta，终态拒绝迟到产物重新发布。默认 attempt_no=1 不写入旧序列化输入，旧 KEEP 产物保留原回执哈希验证能力。 |
| 正常输入 | Runtime 增加 o2_disposition / o2_retry_period_id。fresh 和 retry 分别走部分索引；仅解码本周期 fresh 与本周期可执行的一次 retry。旧无周期成员的过期处理也走索引身份查询。 |
| 失败预算 | 确定的模型执行失败：第一次 RETRY_PENDING，下一正常周期再失败 DROP。关闭正常增量的失败换代、额外 paid repair、超时加倍；Runner 显式读取底层策略，避免 DurableWorker 包装层吞掉限制。初始化独立研究流程保持原有尝试机制。 |
| 工程恢复 | 复用原任务 receipt/checkpoint、冻结输入、原 Worker 身份和已完成阶段；本地工程异常用绝对 300 秒恢复边界，不按重试续期。不可恢复且未发布则 DROP；已发布结果始终保留，继续激活/ACK。任务的通用失败恢复不能无限复活该义务。 |
| 过期周期 | 未开始的过期 Maintain 在冻结上下文前，直接按索引返回的身份终结，不加载旧正文。已开始者允许恢复原产物，但禁止派发新阶段；过期后不产生新的下一周期 retry。旧任务不会补跑历史模型研判。 |
| 可见性与 ACK | Native 原事务提交后，Runtime 的 PUBLISHED/DUPLICATE 可暂留 PENDING，直到活动 Reference 覆盖发布版本再 ACK。恢复不因 ACK 失败重付模型；已有活动版本被后续人工版本取代时不回滚视图。保留既有 Control CAS 和幂等 ACK。 |
| 页与空输入 | 单页终结后继续其他页。无 Fact 且无到期 Review，直接 NOOP，不加载 D1、不启动模型；无新版本时不制造空激活。必要的 Reference Review 合同保留。 |
| 历史清理 | 默认只读；固定 T0/HWM，每批 100 条。KEEP 与过期无 Delta 直接终结；未完成旧 Delta 的小名单仅进入下一正常 Maintain 的 receipt，不新增 Supplemental、任务类型或数据库账本。旧 FAILED/HELD/Supplemental 原义务行政退出，Canonical/Case/Trade 保留。 |
| 资源退出 | 已终结的失败/旧批次也进入现有 Native 资源 Owner，沿用原延迟及活动保护，释放重复过程正文、保留身份/mapping。无新回收服务或全库压缩。 |

主要模块：`event_library/{contracts,delta_compiler,repository,validator,lifecycle}.py`；`persistent_runtime_v2/{normal_o2,o2_lifecycle,o2_cleanup,maintenance,worker_receipts,journal,repository,event_branch}.py`；共享 O2 `remote_runner.py`；原发布 Owner `storage_release.py`。

## 2. 本轮确认并处理的工程问题

- **付费限制未透传：** Runner 的 DurableWorker 包装层没有代理 retry_failed；改为构造时读取传入 Worker 的策略。真实 Runner 测试验证失败身份不换代、坏产物不触发额外 paid repair。
- **分支迁移 I/O：** v5 只读源附加到新分支后，未限定数据库的 WAL checkpoint 可触及只读 origin，并已在定向测试复现 disk I/O error。改为先 DETACH origin，仅 checkpoint main；v5 源不迁移、不写入。此修复不代表所有历史 disk I/O error 已查明。
- **旧尝试被当作“已看过”：** 编译器现在明确区分终态、原尝试恢复和合法第二次执行；避免空 NOOP 隐藏未完成义务。
- **DROP 仍发布无归属新增 Fact：** 局部坏 D# 被终结时，移除仅由这些 D# 支撑的新 TF 内容；已有 Canonical Fact、无 Delta 的独立退休及 Reference 调整保留。

未对无法解释根因的历史 I/O、模型容量和其他偶发异常做推测性重构，也未扩大 Worker 并发或更换模型。

## 3. 验收与实际开销

- 最终定向回归 **71 项通过**，覆盖周期输入、两次预算、工程绝对截止、付费身份、原产物复用、Native 发布后 ACK 中断、幂等清理、初始化 KEEP 兼容、v5 分支、资源退出及发布版本保护。扩展套件同时覆盖阶段/自动恢复；不同套件有重叠，不相加。
- 扩展回归 **197 项通过、11 项既有失败**，详见机器回执；这 11 项既有失败已用改造前源码复现。它们涉及旧 CDECR fixture、日期/Reference 旧断言、D2 注入、旧 Provisional 日边界及 Sweep 串行屏障预期，未掩盖为本轮通过或顺带重构。
- 本地对照加入 **65,424 条不可解码的过期 payload**，正常 freeze 只返回 1 条合法新输入，耗时 **22.274 ms**。SQL 计划为 `SEARCH ... USING INDEX runtime_o2_fresh (ticker=? AND maintenance_period_id=?)`，没有历史正文解码或排序临时树。
- 新查询在 Maintain/恢复入口执行，不加入 Runtime 消息或空闲轮询热路径。新增元数据按页读取、按批提交，不逐 Fact 新建连接。索引与尝试键迁移只在初始化阶段发生一次。
- 这些结果证明输入规模已受控；**不代替发布后真实 Maintain 并发下的非模型 p50<5s / p95<10s 验收**。本轮没有用线上付费调用制造样本。

## 4. 生产只读 dry-run

最新采样：**2026-12-07 23:26:38 北京时间**，HWM **102208**，28 个 ticker，全量分类 **10.08 秒**。这是一次性只读分类耗时，不是新日常 Maintain 的冻结耗时。

| 分类 | 条数 | 后续动作 |
|---|---:|---|
| Native KEEP | 64,858 | 直接 DROP，无模型复核 |
| 过期无 Delta 等 | 133 | 直接 DROP，不伪造 Native 义务 |
| 当前新鲜 | 537 | 保留并补齐缺失周期列 |
| 旧未结算 Delta | 298 | 下一正常 Maintain 一次最终机会 |
| 已终态待桥接 | 0 | 通用恢复分支保留 |

298 条分布：BE 129、INTC 132、COIN 14、COHR 9、IONQ 5、RKLB 4、ONDS 3、MU 2。当前未发现与活动 base 相容、已登记且待恢复的 Bundle；不会重新打开 18 个旧 run。每 ticker 128 项分页，总计最多约 10 页，正常三阶段最多约 30 个执行单元，排除、结果复用与失败早停后更少。

清理脚本另覆盖 Native 中已被旧 Runtime ACK、但仍残留 KEEP 的义务；不改变 Canonical 内容。重复 apply 使用同一 T0/HWM，已完成部分不重新付费、不扩大下一任务名单。

## 5. 发布及清理顺序

1. 核对用户提供的新版日常 O2 提示词与下节合同。正文由用户负责，本次未代改。按已确认执行方案，与匹配提示词联合切换。
2. 用现有正式发布 Owner 构建与切换，保留各角色实际生产镜像基底及并行 Bus/W3 修改。需要更新 Native 写者：Scheduler、Initialization、Transport Maintenance；本轮无需更换 Worker、交易执行器或停起 Bus。
3. Native 升级为 schema 6；Runtime 安装两列与部分索引。身份索引迁移不解码 Fact payload；实际生产索引迁移耗时在发布时记录。原 Owner 已增加最低能力检查，防止相关旧写者镜像回退后重新建立 KEEP 路由或旧唯一键。活动 schema 6 数据不能直接用 v5 写者回滚。
4. 选择无活动 Maintain 的短窗口，由现有 Owner 排空/停止 Scheduler。运行最新只读预览，固定 `at` 与 `highwater`，随后用同一参数显式 apply；不中断正在工作的 Worker，不恢复旧初始化任务。采集端保持运行。
5. 恢复 Scheduler，检查 DROP/KEEP、桥接、下一正常任务的最终名单及旧任务退休。后续只按新版正常周期运行，不生成补充维护。
6. 下一真实 Maintain 完成后记录实际输入、页、模型调用及费用；观察同期自然 Case 的非模型延时，保留所有慢值。最终机会消费后，删除一次性清理及 handoff 分支；保留通用有限周期、幂等和恢复能力。

现有工具：`scripts/ops/o2_finite_cleanup.py`，必须在部署新代码后使用。默认只读。`--apply` 要求固定 HWM、正式 release.lock、Scheduler 已停止，且库内没有 RUNNING Maintain/Sweep；使用停止容器的原镜像/卷、无网络临时进程，不改变 Compose 基底。回执写入显式指定路径。

```text
python scripts/ops/o2_finite_cleanup.py --at <含时区的T0> --receipt <原发布目录下dry-run.json>
python scripts/ops/o2_finite_cleanup.py --at <同一T0> --highwater <预览HWM> --apply --receipt <原发布目录下apply.json>
```

若发现当前 base 下已登记的待恢复 Bundle，apply 会要求先沿原发布恢复路径核验该少量产物，避免历史最终机会重复付费。本次实际预览该集合为零。

## 6. 提示词交接合同与剩余验收

- 每个 D# 只有一个归属：Fact.consumes_delta_ids，或 DUPLICATE_FACT（合法 Event/Fact 目标），或 DROP_INVALID（无目标）。不得输出 RETRY_PENDING；它由工程层处理。
- 新 schema 不列 KEEP；旧初始化/旧冻结产物的 KEEP 仍能读取并归为 DROP，不因此修改初始化 Survey/Wave 的业务正文或预算。
- 保持原 run/ticker/base/Delta 身份、Reference 决策/ledger、文件路径及返回口径；不得靠改 base、伪造 Reference 决策发布过期结果。
- 用户于 2026-12-08 明确要求发布并合入 main，现已执行生产发布与清理。生产资产仍有 KEEP 文本，由已验收的兼容导入统一转换 DROP；本轮未修改提示词业务正文。自然 Maintain 完整周期仍待实际运行，没有新增业务待决策项。

## 7. 回执入口

- `artifacts/audits/o2_finite_lifecycle_20261207/production-cleanup-dry-run.json`
- `artifacts/audits/o2_finite_lifecycle_20261207/query-benchmark.json`
- `artifacts/audits/o2_finite_lifecycle_20261207/acceptance-summary.json`
- `artifacts/o2-finite-acceptance.xml`、`artifacts/o2-finite-final-acceptance.xml`
