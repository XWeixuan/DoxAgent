# 根盘额外 40 GiB 清理执行记录（2026-12-11）

本次依据 `root-disk-extra-40gb-cleanup-plan-20261211.md` 执行。没有修改产品代码、部署镜像、业务并发或保留策略；O3 持续关闭。以下是本轮实际执行收据，不能与原方案中的预算相加。

## 最终结果

**全部计划清理已完成，最终可用 61.85 GiB，相对本轮起点净新增 40.63 GiB，超过净新增 40 GiB 的验收线。** 根盘使用率降至 84%。Research 缩库于北京时间 08:09:01 开始交接，08:12:44 恢复，实际约 3 分 43 秒；未在 05:00 盘后密集时段执行。Executor、订单交付与采集/Bus 持续运行。

## 验收线

北京时间 2026-12-11 01:31:47，根盘 `/dev/vda3` Available 为 **22,788,329,472 B（21.22 GiB）**。本轮要求净新增至少 **42,949,672,960 B（40 GiB）**，因此最终 Available 至少 **65,738,002,432 B（61.22 GiB）**。所有结论以最终两次独立 `df -B1 /` 为准，不以 freelist 或 Docker 的理论 reclaimable 值代替释放结果。

## 已完成：Workspace 重复导出与旧发布内容

| 项目 | owner 数 | 删除文件路径数 | 按最后一个硬链接核算的释放分配块 |
| --- | ---: | ---: | ---: |
| 已明确退役的 D3 工作区导出 | 2,349 | 23,537 | 6,418,853,888 B，约 5.98 GiB |
| 有正式独立 gzip 正文的工作区导出 | 4,626 | 48,866 | 16,056,655,872 B，约 14.95 GiB |
| 合计 | 6,975 | 72,403 | 22,475,509,760 B，约 20.93 GiB |

每批 20 个 owner，重验当前 activation、Runtime owner、同族 Worker queued/running 状态与终态时间。Worker 人工 hold 当前为空。每个实际删除的导出先核对 published metadata 的 SHA 与大小；独立正文类别逐文件流式解压核对 canonical gzip，然后核对工作区各 alias。只有最后一个硬链接被删除时计入分配块；比原方案多出的部分来自方案允许清退、但预算未计入的 `output/final` 独立副本。

短 Worker 事务只登记/重验既有 `workspace_retirement:` 栅栏，文件读取、解压、哈希和删除均在事务外。每个 owner 保留 `audit/d3-export-exit-20261211.json`，保留 manifest、版本身份和 SHA。5 个缺少充分 metadata 的小文件保留，未为它们扩展清理。没有正文校验错误和活动引用跳过。

A3 已清退方案指定的旧 release 验证/构建子目录；执行前确认无任何容器挂载、环境模板、进程 cwd/FD/maps/命令行引用。**原预算 2.45 GiB 高估了这一步：四个 Native 目录中的大文件仍有其他硬链接，删除这些路径主要释放目录项。** 主要物理收益来自 `validation`、`baseline-source`、`isolated-test`，约 0.87 GiB。保留各 release 父目录、源码身份、private state/manifest/compose、current/previous 镜像。

01:50 文件阶段收据 Available 为 **46,207,430,656 B，约 43.03 GiB**，比执行起点净增约 **21.81 GiB**。生产自然写入和并行批次会影响相邻 `df`，不能把 A3 每个目录的相邻 `df` 差额全部当作该目录的独立收益。

API ready 与 Worker health 都返回 200。通过生产部署的正式 `SQLiteCodexRuntimeRepository.get_published_document` 读取 3 份正文，内容 SHA 保持一致。独立 gzip、Native、staged PolicySet、Case 证据和浏览器身份不删。

## Research 独立维护窗口（08:12:44 已完成）

Research 主库原文件约 30.29 GiB，已有约 19.1 GiB 空闲页。文件阶段已提供 shadow 所需空间与 5 GiB 运行保留额。核实 W3 的 lightweight D1 路径在缓存未命中时会读 Research；因此没有在交易盘中运行持有源库排他锁的长缩库。

受控窗口不早于北京时间 **08:05**。复用正式发布脚本的 Worker/Scheduler 空闲交接与部署中的 `lean_maintenance.compact`，不取消正在执行的模型任务，不为本次清理发布代码。相关 Research/API/投影/初始化等 owner 受控退出后，使用当前 API 镜像的一次性无网络工具容器执行 `VACUUM INTO`，CPU 1.5、内存 3 GiB，实际拷贝进程使用 `ionice -c 3` / `nice -n 15`。

复制超时预算 900 秒。使用既有持久交接收据和恢复入口；原库在新库校验和合法安装前保留，正常恢复写入后不回滚旧库。复制前后核对 schema/user_version、rowid 边界样本、SourceOutbox/Receipt/consumer/sequence、当前 PolicySet 和 staged 版本坐标。索引化的 staged 身份查询只读取坐标，避免把所有历史正文展开用于检查；不用附加旧库的未限定 quick_check。恢复前确认新库 WAL 模式。

04:00 刷新现场时，有两项在途 D1 Formal Scan（MNOV 03:36 开始、ANNX 03:46 开始），无法保证它们自然结束加缩库能在 05:00 前完成。按用户补充要求，已取消原 05:05 窗口，改为 08:05，避开 05:00 密集盘后消息时段。Executor 与 Delivery 直接使用 Runtime 数据库；本次不停止两者、不缩 Runtime、不操作仓位。服务器一次性 transient unit `doxagent-research-cleanup-20261211.service` 已确认 active，状态收据
ot_before=2026-12-11T08:05:00+08:00`。等待期间所有业务角色继续运行，不提前冻结 owner。`/tmp/cleanup-research-window-20261211.json` 记录实际阶段，日志在该 unit 的 journal。另已在本聊天创建 08:10 单次接续验收（automation `de654d7d-c6b4-444b-a82c-07b637ba9d73`），负责观察既有任务、必要时处理退出交接、补足差额和汇报；不会重复启动正在运行的缩库或建立周期监控。

04:03:06 再测 Available=45,915,189,248 B（42.76 GiB），较 F0 净增 23,126,859,776 B（21.54 GiB）；文件阶段后正常业务新增会消耗部分余量。延期和当前空间收据见 [deferred-window.json](../artifacts/audits/disk_cleanup_execution_20261211/deferred-window.json)。上述为维护前的阶段记录。后续实际结果如下，最终达标以两次独立 df 为准。

## 证据

- 本轮起点：[baseline.json](../artifacts/audits/disk_cleanup_execution_20261211/baseline.json)
- 文件阶段：[file-stage-summary.json](../artifacts/audits/disk_cleanup_execution_20261211/file-stage-summary.json)
- 正式正文/健康验收：[files-health-proof.json](../artifacts/audits/disk_cleanup_execution_20261211/files-health-proof.json)
- 逐 owner 和批次详细退出收据、操作脚本及原始验证：`D:/DoxAgent-Cleanup-20261211/`；其中 `file-receipts.tar.gz` 收录 355 份文件阶段收据。

## 使用期边界

这是存量清理，不代表新增写入根因再次消失。最终余量对 10 天使用期的支持取决于之后的真实净增长；大规模连续构建/发布仍可能改变消耗速度。本轮不另外增加常驻 Agent 轮询，不扩大到 Runtime/Event/SDK 历史的复杂清退。




## Research 实际回收与业务验收

- 文件大小从 **32,528,183,296 B（30.29 GiB）** 缩至 **11,826,896,896 B（11.01 GiB）**，主库物理回收 **20,701,286,400 B（19.28 GiB）**。这是回收已经空闲的物理页，没有再删除业务行或重写 gzip/Native 正文。
- 08:05 后先等待已受理任务自然结束，08:09:01 才冻结实际 owner。实际复制与目标校验 **201.42 秒**，维护交接全程 **222.69 秒**。生产 helper 收据为 COMPLETE，无错误；未走恢复分支。
- SQLite 3.40.1 的 VACUUM INTO 隐式 rowid 自测通过，目标独立 quick_check、schema 和 user_version=4 校验通过。前后 20 项身份/坐标快照完全相同：包括 schema、sequence、SourceState/Outbox/Receipt、consumer、record-type 数量、当前 PolicySet、staged 版本坐标及五类表的首尾 rowid/内容 SHA 样本。最终模式恢复为 WAL；不存在 lean-staging 或 lean-previous 残留。
- 当前 **20 个生产角色全部运行**，配置了 Docker health 的角色均 healthy；维护基线中的 10 个相关容器身份均已恢复，Scheduler restart policy 为原来的 unless-stopped。等待期间其他聊天曾正常发布容器，因此使用 08:05 当场容器身份作为本次恢复基线，没有回退到凌晨的旧版本。
- Executor 与 Delivery 的 StartedAt 仍是 12 月 10 日的原值，**没有停机、重启或改动订单/仓位**；本次未缩 Runtime 库，也没有让 Research writer 锁进入执行库。API/Research 相关服务和 Scheduler 存在上述约 3 分 43 秒的维护中断，不能称为全系统零影响。
- API ready 与 Worker health 均两轮返回 200；正式 PublishedDocument 的 3 个独立 gzip 正文样本仍可读且 SHA 一致。当前 PolicySet、CDC 和恢复身份由上述复制前后匹配证明保留，未以模型调用或交易操作充当清理验收。
- Read 的 research / initialization / bus / runtime 四个 source 均无 error，消费 watermark 与 head 一致。两次验收之间 Bus 从 15,470,323 自然推进到 15,470,340，Runtime 从 6,093,121 到 6,093,147。另选取维护恢复后的 8 条真实 Bus collection_acceptances，其 capture_id 均已不在 Acquisition capture_inbox 中，与正式 ACK 删除链路一致；没有人为制造 ACK。
- O3 enabled=0、revision=1，保持关闭。一次性工具容器 exited=0 后已删除；宿主 transient unit 已正常退出，不留下周期清理/轮询任务。单次聊天验收任务在交付后删除。

## 最终空间核验（不重复计算收益）

| 测量 | 北京时间 | Available B | 相对起点净增 GiB |
| --- | --- | ---: | ---: |
| 独立 df 1 | 08:17:58 | 66,418,528,256 | 40.6338 |
| 独立 df 2 | 08:18:47 | 66,412,244,992 | 40.6279 |

取两次中较低值 **66,412,244,992 B（61.85 GiB）**，净新增 **43,623,915,520 B（40.63 GiB）**。不再清理镜像、缓存或 Runtime/Event/SDK 历史来凑更多零头。文件阶段约 21.8 GiB 与 Research 19.28 GiB 是分层释放量；运行期间正常新增和 A3 的硬链接统计边界使最终净增有所不同，最终收益只认根盘 df，不能重复累加。

最终证据：[final-summary.json](../artifacts/audits/disk_cleanup_execution_20261211/final-summary.json)、[物理与身份收据](../artifacts/audits/disk_cleanup_execution_20261211/research-physical-proof.json)、[角色、真实 ACK 与两次 df](../artifacts/audits/disk_cleanup_execution_20261211/final-host-proof.json)、[第二轮健康与消费推进](../artifacts/audits/disk_cleanup_execution_20261211/final-health-second.json)。完整私有操作收据仍在 `D:/DoxAgent-Cleanup-20261211/`。

当前约 61.85 GiB 的余量，在净增长 5.3 GiB/日时可支撑约 10 天并留下约 8.8 GiB；这不是对未来写入/连续发布的增长上限承诺。本轮没有新增产品治理机制或继续实施架构重构。
