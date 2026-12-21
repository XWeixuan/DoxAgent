# 2026-12-03 根盘再增长排查与 50 GiB 清理回执

本轮范围：盘点增量、退出低价值存量、恢复至少 50 GiB 根盘可用空间；不发布产品代码，不把一次清理当作长期治理完成。

## 起始状态与增量判断

北京时间 20:35:07，根盘 `/dev/vda3` 总容量 400,937,631,744 B（373.40 GiB），可用 7,788,662,784 B（7.25 GiB），使用率 99%。相比 11 月 24 日 06:53 的 54.35 GiB，可用减少约 **47.10 GiB**，约 9.57 个自然日净消耗 4.92 GiB/日。该速率含持续业务写入与后台退出的净效果，不是各模块毛写入率。

**最大已核实新增是 Acquisition，不是 Docker。** 以下主库文件均取两个日期的真实快照；库内可复用页、目录扫描和整盘实际释放另列。

| 项目 | 11 月 24 日 | 本轮清理前 | 判断 |
| --- | ---: | ---: | --- |
| Acquisition 主文件 | 3.12 GiB | 30.89 GiB | 增约 27.76 GiB，约占整盘净消耗 59%；高频周期/请求明细退出失败是首要方向 |
| Read 主文件 | 22.52 GiB | 26.62 GiB | 增约 4.10 GiB；几乎无空闲页，本轮不把整库当缓存删除 |
| Worker Jobs 主文件 | 2.03 GiB | 2.66 GiB | 增约 0.64 GiB；不是本轮主要收益来源 |
| Runtime 主文件 | 37.37 GiB | 37.37 GiB | 主文件未长大，旧空页得到复用；外部 Native/分支仍有增长 |
| Research 主文件 | 30.29 GiB | 30.29 GiB | 主文件未长大，空闲页从约 3.70 增至 12.85 GiB；已有逻辑退出确实生效 |
| SDK Sessions 目录 | 12.94 GiB | 15.53 GiB | 增约 2.59 GiB；但 SDK 日志库已缩小，不能把 Sessions 增量当整个 SDK 的净增长 |
| Bus Native 文件池 | 3.38 GiB | 6.32 GiB | 增约 2.94 GiB，需要后续结合实际引用及源数据量判断价值 |
| Runtime Native / Event 分支 | 31.72 / 21.25 GiB | 32.88 / 22.92 GiB | 分别增加约 1.15 / 1.68 GiB；本轮不破坏其精确版本引用 |
| Worker boundary-timing | 0.84 GiB | 1.91 GiB | 增约 1.07 GiB，纯诊断文件应有退出边界 |

这些增量存在其他目录缩小的抵消，不可机械相加代替根盘净变化。Workspace 旧扫描发生在上次清理过程中，本次扫描亦与分批清退重叠；不声称两份 Workspace 总数直接相减就是准确新增。

## 空间分布

本轮低优先级单次主卷扫描：Runtime 94.62 GiB、Workspaces 60.25 GiB、Bus 51.69 GiB、Research 42.51 GiB、Read 31.27 GiB、SDK Home 21.14 GiB，主卷合计约 309.78 GiB。它们是同一主卷的互斥一级项；Native、Event、Sessions 是其子项，不能重复加总。

主卷之外：Site Strategy 约 24.31 GiB（profiles 19.18、snapshots 2.74、registry 1.91），containerd 约 15.09 GiB，`/home/ubuntu` 约 1.30 GiB，宿主 DoxAgent 管理目录约 2.33 GiB。目录样本有时点差，仅用于定位；根盘验收以独立 `df -B1 /` 为准。Read alias 指向正在服务的同一个数据库，未当作重复库删除。

## 已执行清理及取舍

### 1. 退出旧 O3 模型输入

复用上轮 owner/family 校验方式：仅在正式已发布且终态超过 24 小时，或无成果、非当前 D3、终态超过 72 小时的家族中处理 `context`、`attempts/*/input`。Worker 短事务内重验无 queued/running Jobs 并写 retirement fence，文件操作在事务外进行。

保留正式业务数据库、最终产物及 audit。上次达到目标后仍有未处理历史存量，本轮继续清退；代表对象仍是 11 月的旧维护运行，不能把这部分存量回收误写为 O3 又开始持续生产。O3 保持 OFF。

### 2. D3 发布副本共享

对 24 小时以上终态家族，依照 manifest SHA-256 同时校验 artifact 原件与 published 对应文件；仅在大小、哈希和文件状态一致时，以硬链接替换副本。**2,102 个目录、10,510 个文件，分配块约 5.82 GiB**。所有原路径、内容及 manifest 保留，不新增全量备份。

### 3. Acquisition 退出与物理重建

仅重建 Acquisition，保留原 schema、全部索引及 rowid。按生产现行成功明细 2h、其他终态 72h 窗口退出积压；保留全部 Schedule、未完成/在途周期、无有效时间的未知对象、未 ACCEPTED capture 及其引用。物理请求只退出超时且不再被保留周期或待消费 capture 引用的对象。

`meta`、`units`、`captures`、`inputs`、`first_seen`、`unit_hours`、`physical_checkpoints` 七张状态/检查点表逐行保留，切换前后按包含 rowid 的 SHA-256 校验。保留既有小时摘要表（本次实际为 0 行）；不为已失去价值的老逐请求明细另行制造完整归档。历史未生成的小时 cadence 统计不再承诺能用退出明细重算，这项诊断恢复能力主动放弃。

在没有两个真实写入 owner 后构建新库，原库保留至完整性校验、切换和生产验收。只暂停 Collector、Message Bus；Runtime、Worker、Executor、Delivery 和浏览器服务保持运行。原始明细不是唯一新闻正文、交易事实或采集检查点，不为其额外复制 31 GiB 备份。

### 4. O2 终态过程输入与 Frozen View

仅针对 Runtime Task 已 SUCCEEDED 超过 24h、同族全部 Worker Jobs 终态超过 24h的 O2/page 工作区。重验无活动 Job 后写 fence，退出旧 `attempts/*/input`，随后只退出 `context/event_library` 导出的 Frozen View；保留其他 Context、全部 canonical Event SQLite、发布结果、业务证据与审计。

两批各涉及 498 个工作区；模型请求副本约 0.14 GiB，Frozen View 文件约 1.26 GiB。它们服务于旧模型执行，退出意味着旧 run 不能原地重放；后续维护使用新 run，不影响 O2 正常生成新任务。

### 5. 浏览器及旧性能追踪

浏览器仅退出 Cache、Code Cache 等现有 whitelist 的可再生目录，且必须取得 profile owner 锁、确认无浏览器进程；12 个闲置 profile 完成，13 个锁仍被占用的 profile 跳过。未删除 Cookie、Local Storage、Service Worker、登录身份或恢复快照。

boundary-timing 是 `w3_timing.save_trace/file_trace` 输出的诊断记录，不是 W3 恢复状态或交易证据。仅清超过 72h、名称符合既有 UUID 模式且没有打开 FD 的 JSON/progress 文件；保留最近诊断和业务库中的事实。

发布资源使用现有 release owner 回收，保留 current/previous、模板及稳定依赖，仅释放约 0.27 GiB，未把镜像逻辑大小当收益。未删除 Docker volumes、在用 WAL/SHM，未修改分区或保留块。

## 留存机制发现（只记录，不在本轮修复）

1. **Acquisition 先处理。** 自动维护回执仍出现 `hours: interrupted`，success/failure 两路候选定位、小时聚合都在严格读预算中；其中一次查询中断会使已找到的另一类候选也无法提交。旧 cycles 留存又阻止其 physical 请求退出。实测 capture 仅五百余条且 accepted payload 已清成 `{}`，first_seen 仅约五百条；不是新闻正文或去重身份导致 31 GiB。物理请求最早仍到 11 月 21 日；rowid 高水位只代表累计插入，不能当当前行数。后续应定位中断的精确查询与吞吐瓶颈，而不是继续调保留天数。本轮不改产品调度、索引或清理代码。
2. **逻辑删除与物理归还分离。** Research 和 Runtime 已分别累积约 12.85 / 8.73 GiB 可复用页，说明部分历史退出有效；但这些页没有变为根盘余量。空页复用有价值，不能反复把它算成已释放，也不能因有空页就每轮对实时库 VACUUM。
3. **O2 分页仍反复导出完整 Frozen View。** `event_library/compiler.py` 在每个 run_root 下创建 `context/event_library/fv-*`，写出所有 selected Event、delta、upstream、schemas、examples。代表 page 的该目录约 5.55 MiB，同一次维护有上百 page，终态后继续占盘。业务需要冻结本次输入，但不等于旧执行的完整展示树需要长期在线。
4. **输入退出并非持续自动覆盖。** 最新 `codex_worker/resource_maintenance.py` 为避免 W3 延时已将跨 run 的 collect_inputs 留作显式安静维护入口；常驻循环只运行精确 local_sessions。这个性能保护有依据，但旧 O2/O3 输入和派生展示树的退出责任没有因此自动补齐。本轮用局部 owner 清退，不重新引入全库扫描。
5. **Sessions 与 timing 的增长另列。** 旧 SDK 对话树和每次 attempt 的诊断 JSON 仍会增长；本轮保留 SDK session 树和 W3 冻结证据，不为几 GiB 额外接管复杂线程恢复逻辑。优先级低于 Acquisition 约 28 GiB 新增，不能将所有发现同等列为核心根因。

## 最终验收

北京时间 **21:23:19** 独立复测，根盘可用 **55,194,189,824 B（51.40 GiB）**，高于 50 GiB 门槛 **1.40 GiB**。相对起始净增加 **47,405,527,040 B（44.15 GiB）**，使用率 99% → 87%。21:22、21:23 两次独立验收均达标。**21:26:16 收尾复测可用 55,058,313,216 B（51.28 GiB），相对起始净增加 44.02 GiB，仍超过目标 1.28 GiB**；生产持续写入，未改变容量或保留块。

| 清退项 | 已执行结果（分项估算，不能与整盘净增相加） |
| --- | --- |
| Acquisition | 主文件 33,259,794,432 → 1,236,447,232 B，净减约 **29.82 GiB**；切换保留 832,021 cycles、392,147 physical cycles；七张状态/检查点表哈希一致，`quick_check=ok` |
| 旧 O3 输入 | 9 批核验 4,157 个目录，其中 810 个有实际文件；删除 146,048 文件，分配块约 **4.00 GiB** |
| D3 发布文件共享 | 2,102 个目录、10,510 个副本约 **5.82 GiB**，保留全部文件路径与内容 |
| O2 输入 / Frozen View | 两批各 498 个目录，分别约 **0.14 / 1.26 GiB**，不重复计算目录个数 |
| 闲置浏览器缓存 | 12 个 profile，约 **1.28 GiB**；13 个被 owner 锁保护的 profile 跳过 |
| 旧 boundary-timing | 286,565 个超过 72h 的诊断文件，约 **1.55 GiB**；近期诊断保留 |
| 发布资源 | 现有 owner 净回收约 **0.27 GiB**，没有删除有效回滚资源 |

**服务验收：** 本轮开始时的 21 个生产/基础设施角色均运行，有健康检查的角色无 unhealthy；API `/readyz`、Worker `/healthz` 均为 200。20 个 ticker 的当前 activation 原始 payload 哈希与清理前一致，O3 仍是 OFF（revision=1）。未停止 Runtime、Worker、Executor、Delivery，也未改写交易记录。

Collector / Message Bus 恢复后，出现 21:22、21:23 的新周期和真实 ACCEPTED capture；21:22:30 的 PENDING 样本在下一次读取已变为 ACCEPTED。最新仍有一条刚创建的 PENDING，属于自然在途数据，未强制 ACK。Read 四路 checked_at 均推进且 error 为空：Research/Initialization 已追平；21:23 样本中 Bus/Runtime 尚有 156/210 条水位差，持续新增下不宣称所有瞬时 head 永远相等。

**维护窗口与操作修正：** 首轮约 20:55–21:15 暂停两项采集写入 owner；一次性脚本的未限定 schema 的 `PRAGMA quick_check` 连带扫描了已 attach 的旧大库，造成不必要的维护耗时。先恢复原服务，终止未切换的操作进程，确认原库未替换后只删除临时 staging。第二轮 21:18–21:21 重新构建，将校验限定 `main`，物理请求按正向引用精确读取，约三分钟完成并恢复两服务。没有把该操作脚本问题归因于业务数据；暂停期间存在实时采集延时，不能宣称外部源逐条无遗漏，恢复后沿原检查点续采。原 31 GiB 库直到新库校验、恢复和自然业务回执通过，且确认无人打开后才退出。

所有本轮临时清理/扫描进程均已结束，不再扩大清退。Acquisition 小时退出在恢复后仍报告 `interrupted`，因此本次是存量清理达标，**没有宣称长期增长已根治**。Research/Runtime 空页、历史 Event、SDK Sessions 等也并非永远不可清理；本轮已经达到目标，没有继续引入缩库或历史恢复改造。

[清理汇总](../artifacts/audits/root_disk_cleanup_20261203/summary.json) · [根盘独立验收](../artifacts/audits/root_disk_cleanup_20261203/space-proof.json)。完整分批材料留在本机 D 盘。

完整私有操作材料保存在 `D:\DoxAgent-Cleanup-20261203\`，远端为 `/tmp/storage50-*-20261203*`。本轮没有注册常驻脚本或定时任务，没有实施产品代码修复。
