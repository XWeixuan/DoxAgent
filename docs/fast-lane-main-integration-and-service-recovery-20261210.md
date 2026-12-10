# Fast Lane 合入 main 与生产服务恢复

日期：2026-12-10，北京时间。按用户授权，在事故后余量允许时恢复相关服务，合入已开发 Fast Lane；无需等待进一步确认。本轮没有实施 O2 修复或调整资源/并发限制。

## 服务恢复

- 17:41 预检：主机 available 14,489MiB、swap=0、memory PSI=0，安全等级 NORMAL。遗留 7 个 O2 Job 全为 CLEANING，没有 queued Job。
- 17:42:51 启动原 Worker，17:43:52 启动原 Scheduler。保留原镜像与 Owner 配置，没有重新构建/发布其他服务。
- 恢复后原有故障恢复机制处理遗留执行，普通 Case 出现 COMPLETED/technical_status=OK；对应 W3 Trade/Operations 阶段有 COMMITTED，O2 阶段也有 succeeded 并继续下一阶段。
- 17:47 后 READY 为普通 6、fast_sol 1、fast_deepseek 1，dispatcher 正常、无清理 quarantine，安全读数 NORMAL。
- O2 仍在继续：17:51:39 为 NBIS、MU、COIN、INTC 四个活动维护 Job，并非认定整批 O2 已结束。17:54:41 available 8,539MiB、swap used 1,070MiB、memory PSI avg10=0、I/O PSI full avg10=0.27；Worker working-set 6.264GiB、Scheduler 943MiB。短窗可以支持服务运行，**不等于翌日日维护峰值资源验收通过**。
- Worker/Scheduler 均为 running，Worker healthy，restart_count=0、OOMKilled=false；未通过真实测试订单验收 Broker，不改变现有普通交易能力或 Fast 的影子隔离。

恢复期间的自然 O2 进程样本已补入[事故报告](server-memory-incident-fast-lane-resource-audit-20261210.md)：单组约 974–1,208MiB PSS，Native 及两个 MCP 为大头；八个 READY 对应的小进程组约 104–114MiB/组。它有助于区分 O2 活跃工作集与两个 Fast READY，仍不是重启前完整归因。

## Git 合入与本地保存

功能与事故文档在工作树 `codex/fast-lane-upgrade-20261210`。先纳入最新来源分支 `7c3727c4a`，仅 changelog 冲突，保留双方记录后形成合并提交 **86e225ef4125b964e9c76ac764400ce8709e4ca4**，已推送 origin/main，并快进本地主 main。此回执的后续文档提交不改变生产功能。

主工作树原 HEAD `934a378ac`，未提交内容与处理方式：

- 2,233 项历史评估文件删除，全部保留在原处。
- 8 项非 changelog 的文档/W3 backtest 修改，逐文件 SHA-256 验证原字节保持。
- changelog 原本含一段前插历史及末尾新增，采用三方 union 合并，保留所有原始记录及新上游条目，没有将这些本地修改提交到 origin/main。
- 三个与新上游路径重叠的原 untracked 文档，先校验 ZIP 原字节，再移至备份的 `displaced-untracked/`；工作树使用本轮已修订的跟踪版本。其中旧 Fast 方案为发布前草稿，修订后的方案符合本轮生产影子授权。
- 其余约 19,945 个普通 untracked 路径不移动、不清理；未将其他工作树/本地回测材料混入本次提交。索引保持无暂存修改。

恢复引用：`refs/backup/main-local-before-fast-lane-20261210` → `6b9503483fb2561a9c0788ac7faa005f682659ec`。备份位置 `D:/DoxAgentBacktest/fast-lane-main-integration-20261210/`，包含 `main-preservation.json`、`original-local-bytes.zip`、原 index、三份 changelog 原文与 `main-integration.json`。

## 回归与生产发布核对

合并后执行 Fast Lane、READY、现有 W3、Worker receipts 与 Press streams 五组回归：**87 passed，1 项既有第三方 DeprecationWarning**。未新增隔离真实模型调用，未重跑服务器压力测试。功能代码自原发布后未再修改。

实际 Worker 仍为 `12f59313cff3` 功能镜像 `sha256:03045e0417b3abdd9eacb1f51701f85895b4cad1175b3d62daaa04002f6a6e4f`；Scheduler 仍为首轮 `2df52501d107` 镜像 `sha256:6b95ba12a82976442f607f713ec0eaddbe33dc745af1d9bf4f4d51447ee47113`。两者与当前 Owner image 一致，配对 Native manifest 为 0.172.0 / fast_lane_openrouter_v1。

逐文件核对：Worker 3 个 Fast 功能文件、Scheduler 13 个 Runtime 文件均与合并代码一致。共享 settings.py 的差异仅为 IBKR article、Site browser process/page、BODY concurrency 四个原角色基线校验上限；Fast 新字段完整，该线上文件哈希与原 `fast-lane-2df52501d107/build.json` 完全匹配。没有为了消除无关的共享上限差异重新发布。

Fast 已在此前发布并启用：白名单 CGEM、GPCR、PRAX、RGNX、XENE、ABSI、IVA、KOD，来源 IR、SEC、Synoptic PR Newswire、IBKR BroadTape Press，deadline 未启用。输出仍固定 `fast_lane_shadow_intents`，未接真实执行。**本轮没有未发布的 Fast 功能增量，因此仅恢复既有部署，无额外发布。**

本轮原件位于上述备份目录的 `integration-tests.log`、`production-file-verification.json`、`release-runtime-receipt.json`、`worker-1747.json`、`runtime-progress-bounded.txt` 及资源快照。初次文件比对保留了 settings.py mismatch，后续用原发布回执确认其归属，没有把初次检查包装成全文件相同。
