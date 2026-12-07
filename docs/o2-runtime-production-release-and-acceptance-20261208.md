# O2 与 Runtime 轻量修复生产发布验收

日期：2026-12-08，北京时间。联合发布代码 `5851c2124e8d880d308037b618953475ce258dc6`；包含 O2 `ba1f18f59`、Runtime 性能 `85ab9f146`，保留当时 `origin/main` 的消息源改动 `4a4551625`。本记录区分生产切换、清理验收与下一自然周期验收。

## 发布结果

| 角色 | 实际镜像 | 结果 |
|---|---|---|
| Scheduler | `71c1d34dc040` | 六项性能修复 + O2 有限生命周期 |
| Initialization | `f0fff8cdede9` | 共享 O2 合同兼容；初始化研究预算保持原义 |
| Transport Maintenance | `fafa17154862` | Native v6 资源退出兼容，保留精益 Bus 能力 |

复用正式 release.lock、Owner、Compose 配置与 SIGUSR1 空闲切换，未强杀 Runtime 任务。其余 **20 个容器 ID 与镜像未变**，Worker、Executor、Gateway、Bus、Collector、BODY 和 API 均未因本次 O2 发布重启。Runtime 六项修复已于此前独立发布，本次 Scheduler 基于该现役镜像叠加 O2，未撤回性能修复。

首次切换时，正式兼容检查拒绝了 Transport 的旧 Bus 基底，未替换该角色或 Scheduler。核对后改用已上线 Initialization 的共同后端基底 `c5c8bffcc00f`；与原 Transport 的 70 个源码差异均为已有 Bus/BODY/Site 等修正，入口、用户、环境和工作目录完全一致。重新构建和验证后通过原检查，无绕过保护。具体差异保留在回执中。

## 一次性清理

Scheduler 于 **02:49:12** 自然停止，**02:50:34** 恢复启动，02:50:39 完成首轮入站。固定 T0 `2026-12-07T18:49:25.709744+00:00`、HWM `102412`，按每批 100 条处理，无网络临时进程使用新 Scheduler 原镜像及数据卷。

| 项目 | 实际结果 |
|---|---:|
| 历史 DROP_INVALID | 64,991（含 64,858 KEEP） |
| 保留本周期新鲜 Fact | 741 |
| 旧 Delta 最终机会 | 298，进入 8 个下一正常 Maintain receipt |
| 旧维护任务行政退出 | 68 |
| 重复 apply 新增 DROP / 任务退出 | 0 / 0 |
| 28 个标的正式事实、Library Head、活动 Reference | 清理前后哈希 / 版本相同 |
| Native runtime-scope KEEP 残留 | 0 |

清理后 PENDING 为 1,039 = 741 新鲜 + 298 最终机会；历史 64,991 条已 PROCESSED / DROP_INVALID。原有 36,382 条已处理记录保持原状态，不重放历史交易。298 条身份未命中入站排除，未发现当前 Library base 下可复用但未结算的已登记 Bundle。清理没有模型调用、历史付费重审或 Supplemental 补跑。

## 验证与限度

- 联合定向回归 **118 通过**；三个实际 Linux 镜像均通过全部变更模块导入、KEEP→DROP 和隔离临时 Runtime / Native v6 迁移检查。
- 正式 API 原镜像能继续读取 INTC v209、MU v159、COHR v71 的活动 Known Event Index；未因 Native v6 破坏读端。恢复后健康回执无 admission degradation、未补偿维护失败为 0，下一维护到期为 **2026-12-08 15:00 北京时间**。
- 切换初期 activation 出现 `database is locked`，恢复后最近一分钟无新增准入错误，所有 27 个 Runtime ticker 完成首轮准入。此短暂锁冲突未触发付费补跑或改变正式事实。
- Runtime 先前生产短窗 3 个有效 W3 样本非模型延时 p50/p95 **1.337 / 1.456 秒**；同容器轻量对照及六项改动说明见 [性能验收](runtime-lean-performance-fixes-and-acceptance-20261208.md)。O2 恢复后至 **03:09:59 北京时间**共完成 26 个自然 Case，9 个有效 W3 样本在正式读端的非模型延时 p50/p95 **2.414 / 3.262 秒**，最大 3.262 秒。较早从源记录按现有 reducer 计算的 4 个样本逐项与读端完全一致。没有结论者保留 null，不计为零；该短窗符合基线，不能代表长期分位。
- 一次性清理产生约 6.5 万条 Runtime candidate 投影事件，现有 Projector FIFO 因此出现约 20 分钟界面滞后；期间自然 Case 在源端正常完成。约 3,000 条/分钟持续排空，**03:10:01 北京时间 checkpoint=head=5962716，积压 0**，已恢复实时展示。没有跳过事件、重建读库、扩并发或增加缓存。该一次性迁移成本与日常热路径分开计量，进度和最终源端/读端对照回执均保留。
- 下一真实 Maintain 的模型请求、发布、Reference 切换和 ACK 尚未发生；不提前触发或付费模拟该周期。最终机会只在该正常周期消费，不滚动续期。生产提示词仍有 KEEP 文本，工程边界兼容为 DROP；业务正文未修改。
- Native 已为 v6，后续切换必须保留三类写角色的有限生命周期兼容能力；原 Owner 的能力检查已随源码合入，不直接回退旧 v5 Writer。

证据：`artifacts/audits/o2_runtime_release_20261208/` 的 `combined-tests.xml`、`build.json`、`deploy.json`、`cleanup-{before,preview,applied,repeated,after}.json`、`api-native-read-smoke.json`、`source-read-equivalence.json`、`projection-progress.jsonl` 及只读观察。主机私有发布目录 `/var/lib/doxagent/releases/o2-finite-5851c2124e8d`，包含正式 Owner 与回执；配置环境和私有 manifest 不进入 Git。源码已合入 `origin/main`，本地 main 同步时保留 5 个 W3 源文件修改、2,233 个 eval 删除、文档草稿、原 changelog 追加及全部原未跟踪路径。
