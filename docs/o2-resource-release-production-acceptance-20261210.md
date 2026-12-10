# O2 资源释放修复：发布与验收

2026-12-10，北京时间。代码基底 `4eb8ed11e`；发布代码 `00ed139fda06dbbcfaba2e37017901f72322b51f`（包含 `aae3e55ae`）。

## 结果

已按批准方案开发并发布。Worker 于 18:52:50、Scheduler 于 18:53:28 启动新版，正式发布回执于 18:54:01 完成。只替换这两个角色，另外 **21 个容器的 ID 与镜像不变**。现役 Fast、priority tier、消息源及此前 O2 有限生命周期增量均保留。

**O2 固定 12 个驻留额度；没有增加 3GiB 或其他 available-memory 门禁。** Worker 20GiB、Scheduler 8GiB，aggregate high/max/swap 28/30/1GiB 保持不变；没有修改全局 controller、全局资源阈值、模型或提示词正文。

| 角色 | 原镜像 | 新镜像 |
|---|---|---|
| Worker | `03045e0417b3` | `67bb518e7e05` |
| Scheduler | `6b95ba12a829` | `3ae7c2008ff9` |

## 实现范围

| 方案 | 实际改动 |
|---|---|
| R1 | `_settle_execution` 先调用原 `runtime.release`，再读取 Job、结算和写终态。释放前取消 CLEANING SQL/镜像；接口通过现有内存 settlement 表达 CLEANING。取消与关闭复用原执行所有者。 |
| R2 | Capsule/helper 的关闭记录进入已有有界 diagnostic drain；初始可恢复身份在分配 Native 前建立。进程所有权检查/信号使用一个工作线程的 cleanup executor，最多 3 个 Capsule 同时清理。实际未退出者保留 quarantine，不虚报释放。 |
| R3 | 现有 `_reaper` 成为约 1 秒周期协程，不依赖派发 SQL 返回；原 30 秒 O2 idle 交接、压力下回收、W3 READY/Operations 用途保持。 |
| R4 | Job 与对应 event 在原 FULL/WAL 单事务内提交，之后通知；相同身份回报无变化时不重复提交。退役 `runtime-maintain-*` 自动 Job/telemetry 审计镜像，正式 Job、首份付费回执和 Native 历史仍保留。 |
| R5 | 删除无业务消费者的每轮 safety SQLite metadata 写入。资源 API 仍读现有 controller 信号。 |
| R6 | 保留首次成功 completion receipt 的 fsync/原子替换；仅 O2 的最终业务结果未变、只丰富 telemetry 时跳过第二次完整回执写。按原身份和截止时刻恢复成功结果，CRITICAL 取消不能覆盖已确认的付费成功。W3 receipt 合同保持。 |
| R7 | 已存在且相同的维护 prompt 资产不重复写；内容冲突仍报错。冻结输入、分页、发布、Reference 激活及有限生命周期规则保持。 |
| R8 | 额度包括已获准启动、运行、idle 和尚未确认退出的 O2；同 Thread 健康复用不重复占额。容量不足留在原 queued，启动超时尚未计时，不消耗 infra recovery 次数。无新的额度表或周期任务。 |
| R9 | stale/解析失败不再抹掉最后已知压力；暂停投机补货。必需 O2 沿用原压力与 PSI 能力及 12 驻留额度，没有增加全局内存门禁。 |
| R10 | Fast B 的原分支结果持久提交后立即进入原 resident-release/ACK，不等待 A 收尾；A 的 Operations 仍保留原 resident。 |

终态原 `resource_receipt` 记录少量 release 时间/耗时和类型。`IDLE_HANDOFF` 与 `EXIT_CONFIRMED` 分开，不能把 idle 交接或 CLOSED 文件时间当作物理退出时间。没有新增观测数据库、恢复状态机、常驻服务或全历史清理。

## 必要验证

- 最终定向回归 **160 passed**：Worker 预算、收据、线程生命周期与 startup admission、Fast、O2 fresh/retry/过期边界、增量发布及休市 Runtime。见 `artifacts/o2-resource-release-tests.xml`。
- 13 个 O2 经真实 Manager 编排、假模型受控运行：第 13 个保持 `O2_RESIDENT_CAPACITY`，`started_at=null`、infra retry 为 0；前批释放后全部成功，峰值不超过 12。
- SQL 终态阻塞时，release 已发生；Job/event 任一失败整笔回滚；重复身份不落盘/不通知；自主 reaper 不等待派发 SQL；默认 I/O executor 被占满时进程检查仍能推进。
- 成功付费回执遇 CRITICAL 取消恢复原成功，未重新启动模型；O2 仅省略第二次丰富化回执写；Fast B 在 A 尾部等待期间已 ACK/release。
- **最终生产候选 Linux 隔离验证**：挂入原 aggregate、512MiB/1CPU、无生产数据卷、无网络、无 SDK/模型启动。阻塞 diagnostic drain，真实受控 Python 子进程在 **2.009 秒**确认退出，无关进程保持运行；12 次驻留预留后拒绝第 13 次。它证明信号/所有权退出不被诊断写入阻塞，不代表真实 Native 全生命周期的耗时上限。
- 首轮完整回归中旧 burst 测试因并发入队尚未结束便启动第一波而出现过一次 `peak=1`，不是执行容量回退；相关 23 项单独复验通过。测试现先冻结首波、完成入队再放行，最终全组 160 项通过，生产 ramp 未为测试改动。
- 探索性运行 `test_runtime_oom_repair` 曾发现 6 项旧断言/替身失配；在未修改的 `4eb8ed11e` 同样复现，保留 `artifacts/o2-resource-baseline.xml`。未借本轮修复 FIFO/priority 等无关合同；不宣称全仓测试全部通过。

发布沿用正式 `storage_release.py` Owner、release.lock、空闲检查和原 Compose；未取消在途付费模型、补跑历史 O2 或重放交易。旧 Worker 在 writer fence 中按原 idle-stop 流程停止，不能仅凭其退出码判断是否 OOM；本次没有新增 OOM 事件证据。

## 生产观察与验收边界

发布后 Worker 健康、两角色 restart=0；dispatcher ready/running、settlement 无滞留、cleanup quarantine=0。当前代 READY 三组恢复为 **6+1+1**；O2 API 显示 limit=12、resident=0、starting=0。自然 W3 决策与后续阶段已完成，并记录新 release 字段；观察中的 `IDLE_HANDOFF` 为正常保留 W3 resident 的交接，不误报物理销毁。

短窗主机 memory PSI 已回到 avg10=0，aggregate high 累计仍为 1197、max/oom/oom_kill 均为 0。I/O 在镜像切换及自然负载中有短峰，未见事故时那样持续失速；不承诺共享服务器 I/O 永远为零。主机 available 只是记录项，不参与任何门禁。

发布后正式 Read 端已有 **3 个有效 W3 样本，非模型耗时 1.977 / 2.354 / 2.620 秒**，均为 MU；首个为 `case_5791e2bbd483470492fe1282abd9b19c`。其他未完成/无有效 W3 的 Case 保留 null。短窗数据只用于确认正常链路，不据此宣称长期 p50/p95 或完整 O2 峰值通过。

**尚未完成的自然验收：**下一次日常多 ticker O2 首峰、map→edit→review 接续及整个 Maintain 的资源/效率。今天正常维护已结束，本轮没有付费历史回放来模拟下一峰值。初始事故峰值的全部进程构成仍不能追溯完整；恢复后的 O2 约 0.95–1.18GiB/树仅是既有现场采样，不冒充事故当时分摊。上述边界不影响已证实释放缺陷的修复发布。

## 证据与本地保护

- 已提交的 `artifacts/audits/o2-resource-release-20261210/`：最小 overlay 构建/发布工具、Linux 故障探针、只读观察脚本、`build.json`、`deploy.json` 和摘要；不包含生产凭证或私有 Compose。
- 完整有界原始快照：`D:/DoxAgentBacktest/o2-resource-release-20261210/`。切换中的首个快照 Scheduler 尚未启动，单独保留，不当作服务失败或最终验收结果。
- 本地主工作树合并前记录 3725 个 status 条目、9 个已修改现存文件哈希，另备份 changelog 与原方案草稿；保护材料在该目录的 `root-protection/`。不清理用户 W3 修改、2233 项 eval 删除或未跟踪文件。
