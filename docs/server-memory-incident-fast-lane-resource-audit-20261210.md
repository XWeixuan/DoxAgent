# 服务器内存压力事故：O2 Maintenance 与 Fast Lane 资源复核

日期：2026-12-10。时间均为北京时间（UTC+8），原始数据库另保留 UTC。生产主机：`doxagent-sg`。本轮为只读取证；没有修复、发布、重启、修改配置、调整并发/内存限制或调用真实模型。

**结论状态：已确定瞬时增长与长期失速的区别，定位到有实际记录支持的 Worker 资源释放阻塞；尚不能按进程/模块完整分摊重启前的内存峰值，也不能确认“Fast Lane 新增 7GB”。本报告不是资源验收通过单。**

## 1. 直接结论与证据边界

1. **15:00 的突增随后演变成持续压力，期间有短暂回落。** 今天 15:00:01 的可用内存约 7.81GiB，15:11:19 降至约 1.77GiB。15:40:01 短暂恢复至约 4.79GiB，15:51–16:31 又长期在约 1.7–1.9GiB。CPU 后期主要消耗表现为 I/O wait，而非持续计算饱和。
2. **O2 Maintenance 与两天峰值高度对齐，且确有异常的完成后滞留。** 昨天和今天均在 15:00 左右启动。今天 IVA 的 O2 已于 15:09:46 完成 SDK 执行，但 15:24:15 才完成 Worker 结算，Capsule 的物理 CLOSED 记录在 15:24:25；并不是这段时间一直在模型推理。
3. **已定位一条会将短峰值放大为长期资源滞留的共享路径：资源释放排在状态落盘、文件镜像和事件写入之后；原有空闲回收循环也排在元数据写入之后。** 事故期间这类 I/O 出现分钟级阻塞，导致业务已经结束的执行仍不能及时进入释放/回收。这是具体的代码与实测异常，不是“15 个任务天然太多”的推断。
4. **当前证据不支持列出本次被 OOM-kill 的 PID。** 腾讯云监控代理保存的内核 `oom_kill` 累计值在 12 月 9 日全天及 12 月 10 日重启前均保持 2，没有事故窗口新增；重启后归零。内核/系统日志也未找到对应 kill 记录。本次更符合严重内存回收、文件页反复缺页和磁盘拥塞造成的整机失速。应继续使用“内存压力事故”描述，不能把重启后的 Exit 137 自动算成 OOM。
5. **Fast Lane 增加的常驻库存会占用余量，但尚未证明它是跨越失速临界点的必要诱因。** 已确认新增量为全局两个专属 READY；没有生产 DeepSeek Trade 或影子意图的记录。不能用重启后 Worker 的 7.884GiB 总占用减去早先空闲 PSS，推导 Fast Lane 固定新增 7GB。
6. **隔离测试与 15:00 事故没有直接时间重叠。** 最后一轮服务器隔离工作流测试在 08:39 结束，08:49 完成清理。测试阶段存在生产外额外容器的资源叠加风险，但不是 15:00 时仍运行的额外测试负载。

最初突增的 O2 进程、Native/工具子进程、浏览器及其他服务分别占多少 GiB，缺少重启前同一时点的进程 PSS/USS 和分容器历史曲线，**仍未闭环**。不能以代码可发生的机制代替这一缺失的实际归因。

## 2. 证据保全与来源

证据在本机 `D:/DoxAgentBacktest/oom-incident-20261210/`，文件大小与 SHA-256 在 `evidence-index.json`。原有发布验收证据仍在 `D:/DoxAgentBacktest/fast-lane-20261210/`。

| 证据 | 内容与限制 |
|---|---|
| `kern.log`、`syslog` | 已复制持久日志；含事故压力及关机/启动记录。不是仅查询当前 boot 的 journal |
| `sa09`、`sa10`；`sar09-window.txt`、`sar10-window.txt` | 两天主机内存、CPU、分页、swap、磁盘及队列的历史采样；不是分容器内存 |
| `cloud-agent-09.db`、`cloud-agent-10.db` | 对腾讯云 barad 代理 SQLite 进行只读连接、一致性备份至内存后下载；保留约 10 秒级 VMSTAT。**这是主机内云监控代理的原始记录，不是已调用腾讯云控制台/API导出的独立云端曲线** |
| `cloud-window-09.csv`、`cloud-window-10.csv` | 事故时段匿名页、空闲页、OOM 计数及缺页/文件页 refault 数据 |
| `o2-jobs.json`、`o2-events.txt` | 最近 18,000 个 Job 范围内筛选 O2；按 Job 主键读取事件。包含派发、重试、SDK 时间和清理时间 |
| `o2-concurrency-09.csv`、`o2-concurrency-10.csv` | 从执行阶段事件重建的逻辑状态数；**不是实际进程 census，也不是内存曲线**。事件本身在事故中也可能延迟写入 |
| `o2-jobs-logs.txt` | 有保留期限的 Docker 日志窗口与 Job 记录。Worker 当前容器是今天创建，不能假称拥有昨天该角色已轮换容器的全部日志 |
| `extra-read.txt` | Capsule owner/closed 文件、生命周期记录等。采集器输出阻塞后被终止，是部分输出；仅使用其中已完整解析的记录，不当作完整容器盘点 |
| `native-detail.txt`、`minimal-read.txt` | Native SQLite 错误、O2 文件/历史项尺寸、当前部署身份等 |
| `collector-source.txt`、`collector-ibkr_news.py` | 从实际 Collector 容器读取来源实现；IBKR 文件与工作树规范化换行后相同 |
| `deployed-resource-safety-controller.py` | 从服务器实际路径读取；与工作树规范化换行后相同 |
| `recovery-final.txt` | 17:20:45 的服务/主机快照；存在其他维护活动，不能当作静态恢复验收环境 |

`collector-source.raw` 是早期混合诊断与 tar 输出，不用于源码或内存结论。未清理任何事故原始证据。早期仅检查 journal 后认为“重启前日志未保留”的说法应予纠正：**持久 kern.log、syslog、sysstat 和云代理记录实际可用，现已取回。**

本轮未发现可用的云 API 凭证/实例角色授权路径，未取得云端分容器历史指标；也未找到可补回事故前进程 RSS/PSS 的历史进程采样。缺失值没有当作零。

## 3. 瞬时与持续：两天主机对照

### 3.1 内存与 I/O

| 时点 | 12 月 9 日可用内存 | 12 月 10 日可用内存 | 12 月 10 日匿名内存 | 12 月 10 日 CPU I/O wait |
|---|---:|---:|---:|---:|
| 15:00 | 8.44GiB | 7.81GiB | 19.84GiB | 0.54% |
| 约 15:10/11 | 3.81GiB | 1.77GiB | 26.25GiB | 55.95% |
| 约 15:20/21 | 2.20GiB | 1.79GiB | 26.26GiB | 91.48% |
| 约 15:30/31 | 4.16GiB | 1.81GiB | 26.13GiB | 45.01% |
| 约 15:40 | 1.93GiB | 4.79GiB | 22.96GiB | 31.13% |
| 约 15:50/51 | 4.56GiB | 1.80GiB | 26.28GiB | 69.94% |
| 约 16:00/01 | 6.04GiB | 1.77GiB | 26.28GiB | 92.62% |
| 约 16:30/31 | 7.36GiB | 1.85GiB | 26.27GiB | 89.69% |

表中使用每一天各自的实际采样时刻，并非精确同秒配对；CPU 为 sar 相邻采样区间平均。15:00:01 的值仍接近维护启动前，不能用它否定随后数十秒发生突增。

云代理的更细数据确认：今天 14:59:18 的匿名页约 19.81GiB，15:00:58 已约 24.69GiB，15:02:39 约 26.08GiB；15:04 附近有回落，随后再次升高。**形态是突发增长、局部释放、反复回到高压力平台，而非单调线性泄漏。**

昨天也有高匿名内存峰值：该窗口约 26.21GiB；今天约 26.31GiB。相近的主机匿名页峰值既不能证明两天每个模块占用相同，也不能证明没有新增常驻成本；主机/aggregate 回收边界本身会限制可观察的峰值。它更不能支持“今天额外多了 7GB”的直接推断。

今天后期磁盘 `vda` 读取约 196MiB/s、利用率约 96–97%，队列约 253，await 可超过 100ms；负载最高约 190，阻塞任务可达百余个。swap 约 2GiB 在 15:00 前已接近用满，但事故后期 swap 读写并不大。结合大量文件页 refault、分页扫描和缓存下降，**主要表现为文件工作集回收/重读及 I/O 拥塞，不能只称为 swap 风暴**。

昨天 16:00 后压力显著回落，今天没有同样恢复。15 个逻辑任务的数量并不足以解释这个差异，必须结合它们是否结束、是否释放以及整机其他工作集。

### 3.2 OOM 类型与时间

- 昨天 `oom_kill=2` 从 00:00:08 保持到 23:59:58；今天从 00:00:08 保持到 16:35:11。今天 16:38:41 起为重启后的 0。累计 2 对应的是更早事件，不是本次新增 2 个受害者。
- 持久内核/系统日志未找到事故窗口的 `Out of memory`、`oom-kill`、`Killed process`。`systemd-oomd` 服务未安装。没有可用 vmcore/pstore 事故转储。
- 当前 boot 的 Docker OOM events 未见对应事件。Docker events、当前 OOMKilled 标志以及重建后的 cgroup counters 不足以独立还原前一 boot；这里以持久 VMSTAT 与日志交叉判断。
- 15:03:32 已有 journald memory-pressure 消息，后续持续出现。16:34 附近进入服务停止过程，16:36:58 新 boot，sysstat 记录 16:37:03 restart。

因此，**可以确定严重持续内存压力与失速，不能确定本次发生了实际内核 OOM kill，更不能编造受害 PID/容器。**

## 4. O2 的真实节点与生命周期

### 4.1 为什么两天都从 15:00 开始

[`market_clock.py`](../src/doxagent/market_clock.py:104) 的维护周期使用 [`semantic_clock.py`](../src/doxagent/semantic_clock.py:17) 的美东 02:00 边界；12 月对应北京时间 15:00。[`schedule235.py`](../src/doxagent/persistent_runtime_v2/schedule235.py:59) 按 Ticker 生成已到期的 MAINTENANCE，Coordinator 使用原有维护线程池，维护流程经 `RuntimeMaintenance`、`RemoteEventLibraryInitializer` 提交 Worker。

这不是 Fast Lane 新增的每日任务。Fast 开发前后对 `maintenance.py`、O2 runner、`capsules.py`、`jobs.py` 的比较未见本轮修改这些 O2 调度/执行主体文件。

| 项目 | 12 月 9 日 | 12 月 10 日（至紧急停止后的已保存记录） |
|---|---:|---:|
| O2 Job / Ticker | 94 / 34 | 61 / 33 |
| known-index-map | 34 | 32 |
| incremental-edit | 31 | 24 |
| reference-review | 29 | 5 |
| succeeded / failed / 标为 running | 79 / 15 / 0 | 30 / 24 / 7 |
| 事件重建最大 STARTING+RUNNING+CLEANING | 14 | 15 |
| 其中最大 RUNNING 状态数 | 11 | 12 |

这些是阶段 Job 数，不是维护 Case 数；重试可覆盖一个 Job 的 started_at，因此同时保留事件重建。今天 7 个 running 含重启后重新启动的记录，不能算作仍活着的重启前进程。

请求均为 `gpt-6-luna`，`max_subagents=0`。普通维护并未启动 W3 的 DeepSeek/Sol 赛马。Worker 的启动并发 3 只限 STARTING；一个执行进入 RUNNING 后会让出启动位置。**启动并发 3 不代表最多三个 Native，也不代表总内存仅为三份。** 同时，这一事实本身不是将并发直接砍低的理由。

### 4.2 模型已完成，Capsule 仍滞留：可复核个案

IVA `o2-known-index-map`，Job `57d5dc3a030fb10d64185802a107ceaf5c2a86c2196016b5eac241a382fbd2ee`：

| 事实 | 北京时间 |
|---|---|
| SDK 请求派发 | 15:05:48.132 |
| SDK 完成 | 15:09:46.746 |
| result_ready_monotonic 相对 SDK 完成 | 约 0.94 秒后 |
| CLEANING 更新内容的 updated_at | 15:24:06.443 |
| CLEANING 事件实际写入 | 15:24:15.948 |
| Job finished_at | 15:24:15.959 |
| Capsule `b0b27a7349d644989219a01853f6a933` CLOSED 文件时间 | 15:24:25.552 |

SDK 完成至 Job finished_at 为 **869.213 秒**；`cleanup_ms=868249`。这个字段含状态写入、排队、镜像、事件以及释放，**不是证明 SIGKILL 用了 868 秒**。CLOSED 文件记录支持物理资源并未在 SDK 完成时就退出。

同期 ONDS `bb29dd...` 的 CLEANING 内容 updated_at 是 **15:09:37.891**，事件直到 **15:24:01.570** 才写入。它的 `cleanup_ms=885666`。IVA 与 ONDS 的时间差可定位到本地落盘/排队链路，不能归咎于模型推理时长。

昨天已完成 Job 的 SDK 完成至 finished_at 最大约 14.9 秒；今天 IVA 达 869 秒。今天另有启动超时 Job 的结算清理字段约 **2,928,858ms（48.8 分钟）**，直至重启停止窗口才写出结果。该值同样不能全部归为物理杀进程耗时。

### 4.3 具体代码机制

[`jobs.py::_settle_execution`](../src/doxagent/codex_worker/jobs.py:607) 先 `await _update(execution_phase="CLEANING")`，之后才调用 `runtime.release(request)`。

[`jobs.py::_update`](../src/doxagent/codex_worker/jobs.py:1098) 包含：

1. Worker JobStore 写入；
2. 对非 W3 阶段执行 `audit/jobs/<job>.json` 镜像；
3. 再写 Job 事件。

即使只为表明“正在清理”，也要等这些步骤完成才能释放。JobStore 使用 `synchronous=FULL`；串行写 owner 与 [`control_io.py`](../src/doxagent/control_io.py:177) 的 cancellation-safe settled I/O 会等待实际操作结束，超时不能直接中断磁盘上的操作。它们保障了写入所有权，但在本次磁盘失速下也延长了资源生命周期。

[`jobs.py::_dispatch_attempt`](../src/doxagent/codex_worker/jobs.py:327) 在启动现有 idle reaper 前还要等待安全状态元数据写入；[`capsules.py::release/reap_idle`](../src/doxagent/codex_worker/capsules.py:599) 对健康的普通 Capsule 先标记为空闲，随后依靠原有循环回收。因此，一个阻塞的本地写入既能延迟执行释放，也能延迟空闲回收。

由此形成有证据支持的放大链：

`O2 边界启动产生短期工作集增长 → 内存回收/缺页与 I/O 拥塞 → 本地状态/镜像/事件写入延迟 → 已完成或超时的执行继续持有进程 → 可释放工作集不能及时退出 → 压力持续`

**这是长期滞留的已定位缺陷路径；首次匿名页增长中每个进程的贡献仍缺直接内存样本。** 不应将整个链条压缩为“并发 15 导致 OOM”。

### 4.4 排除一些不成立的解释

- 今天抽取的首批 O2 工作目录中，AUR 的 context+attempts 约 250KB，CGEM 约 213KB，ACHR 约 313KB，ASTS 约 415KB；Native 选定 Thread 的已保存历史项也在数十至数百 KB 量级。它们**不支持单个 O2 输入文件直接有数 GB** 的解释。这些尺寸采自取证时的现存文件，不能视为全程 heap profile。
- 相同 Ticker 的 map→edit 会沿用逻辑 Thread，但实际 Capsule 可不同。排队超过原 30 秒 idle 期后会冷 Resume，存在重复启动成本；这不是已证实的无限泄漏。
- 取回的两天 owner 样本中 887 条为 CLOSED，15 条未 closed；后者恰在本轮紧急停止窗口/重启后，含 7 条 CLOSING 与 8 条初始记录。**历史 owner/RETIRING 行数不等于当前存活进程数**，停止后留下标记也不是尚有驻留进程的证明。

## 5. Worker 约 7.9GiB 与 Fast Lane 新增成本

### 5.1 能确认的数字

16:43:43 的重启后紧急快照：

| 项目 | 数值 |
|---|---:|
| Worker Docker working-set 口径 | 7.884GiB / 20GiB |
| Worker cgroup anon | 7,956,406,272B，约 7.410GiB |
| Worker cgroup file | 2,576,310,272B，约 2.399GiB |
| Worker cgroup kernel | 276,127,744B，约 0.257GiB |
| Scheduler | 约 863MiB |
| Site Access / Chrome Supervisor | 约 4.651GiB / 7.227GiB |

Docker working-set 扣除了部分 inactive file，不能与 anon+file+kernel 简单逐项相等。该快照中的大量占用确属匿名内存，不能全部用“只是文件缓存”解释。

进程列表的已保留部分有 Worker Python 约 259MiB、一个 Native 约 870MiB，以及多组 Python/Native。**当时未取得完整按 Capsule 归属的 PSS/USS，不能把其中的大 Native 擅自指认为 DeepSeek Root、生命周期助手或某个 O2。** 重启后数据库明确有 7 个 O2 Job 启动，READY 为普通 6+Fast 1+1。

### 5.2 不能成立的减法

此前发布材料中的空闲 PSS 为原版本一次 1,169,396KiB、启用后一次 1,262,264KiB，后者约 1.204GiB。这两次本就不是严格对照，更不是维护峰值数据。拿它们与 16:43 的 Docker working-set 相减，同时混入了**采样时间、负载与内存口径**三种变化。

因此目前既不能认定 Fast Lane 常驻成本合理且已验收，也不能认定 Fast Lane 固定增加 7GB。需要分开保留：

- **已知配置增量：两个全局专属 READY，非每 Ticker 两个。**
- **已知观测：重启后 Worker 在 O2 执行期间约 7.9GiB，其中约 7.4GiB anon。**
- **未知分摊：普通 READY、Fast 两槽、O2 Native/Python/工具子进程、共享 helper 分别多少。**

### 5.3 Fast 资源与正常/异常回收审查

[`w3_ready.py`](../src/doxagent/codex_worker/w3_ready.py:99) 复用原有库存并把通用 warm target 置零；不存在普通 6+Fast 2 之外另自动加通用 3 个 warm 的设计。Root/Template 是持久逻辑身份，并非每个身份必有永久 Native。每个活 Capsule 才各自拥有 SDK/Native；目标 8 是空闲 READY 目标，**不是总活进程上限**。

12f59313c 的 Fast 补货在已有 realtime 执行时延后，复用原 30 秒准备循环；实际缺槽 Case 仍可冷认领。普通补货未修改，容器 20GiB、aggregate 30GiB 上限未因 Fast 放宽。没有新增独立 Worker、Provider 常驻服务或 Capsule 池。

生产查询只见一个 DeepSeek `w3_template` Job，未见 DeepSeek Trade；两日 Case 的 Fast 标记及 `fast_lane_shadow_intents` 均未见命中/产出。**本次没有生产赛马同时执行两支、再叠加 Operations 的实证。** 现有 Fast 的两支完成后才统一做 ACK/B release；若 B 先完成而 A 卡住，B 可被无必要地延长 resident 生命周期。这是可改进的真实代码路径，但没有实际 Fast Case 证据将它归因到本次事故。

DeepSeek Native 补丁只对命名 OpenRouter Provider 做请求转换，其他 Provider 仍沿原编码分支。O2/Python Capsule 核心代码未在本轮变更。这些静态事实不能替代对新 Native 二进制的同负载内存测量，**共享二进制带来的隐性回归仍不能仅靠代码范围完全排除**。

## 6. 保护机制为何没能快速消除压力

所有生产角色挂在 `doxagent-app.slice`，实际 aggregate `memory.high=28GiB`、`memory.max=30GiB`、`swap.max=1GiB`。当前 boot 已有 1,197 次 high 事件，max/oom/oom_kill 均为 0；这些是**当前 boot**计数，不用于替代事故前计数。

已取回的 O2 派发事件均标记 `dispatch_safety_level=NORMAL`。但派发事件本身不能保存每秒保护状态，也没有记录当时 reader 是否 stale；没有 SAFETY_PRESSURE 事件不代表从未等待，因为该 wait_reason 可只更新 JobStore。

实际部署的保护代码有两个需要核实/修正的弱点：

- [`SafetyStateReader`](../src/doxagent/resource_safety.py:33) 在文件缺失、读取异常或超过 15 秒未更新时返回 `NORMAL(stale=True)`。在系统 I/O 失速时这可能放行原本应延后的投机启动/补货；历史 `/run` 文件已被重启覆盖，**尚未证明本次确切由 stale 放行**。目录 bind mount 正确，未发现“原子替换文件后容器永远读取旧 inode”的文件挂载问题。
- Controller 在 memory.high 附近先进入 PRESSURE，Worker 主要延后新 background 和回收 idle；已运行的 O2 仍占内存。CRITICAL 才可能取消一项 background，且每个连续 CRITICAL episode 仅一次。回收还依赖上述可被 I/O 阻塞的执行循环。持续 high reclaim 可以发生于没有 max/OOM kill 的情况下。

这里应修正保护信号/释放路径的具体失效方式，不应简单调大上限或给普通任务统一降速。保护代码并非 Fast 本轮新增。

## 7. 开发、发布、测试的时间关系

| 时间 | 本轮 Fast 操作 |
|---|---|
| 07:33–07:37 | 服务器 overlay 镜像构建；第一次因 CRLF 失败，第二次成功 |
| 07:44–07:47 | 首次发布 Worker/Scheduler 并启用影子配置 |
| 07:58–08:26 | 分组隔离流程/普通对照测试结束 |
| 08:27–08:35 | 补货修正镜像构建及仅 Worker 发布 |
| 08:39 | 最后 50 Case 隔离工作流完成 |
| 08:49:13 | 测试资源清理完成，本地证据归档校验完成 |
| 15:00 | O2 日维护开始，主机匿名内存随后突增 |

Native Rust 编译在本地完成，不是在 15:00 于生产服务器编译。测试容器各有 3GiB、无 swap、2 CPU 的边界，最多两组并行；**测试包装未挂入生产 aggregate cgroup**，理论额外上限共 6GiB。此风险不能因与本次不重叠而忽略，未来资源对照仍须明确整机叠加，但现有证据不支持“测试容器一直留到下午”作为本次直接原因。

最终 Worker image 为 `sha256:03045e0417b3abdd9eacb1f51701f85895b4cad1175b3d62daaa04002f6a6e4f`，功能 revision `12f59313cff3c4bdb2c93da7f2e8dfdf059b3702`；Scheduler 保持首轮 `2df52501d107` 镜像。实际 Collector 是独立来源发布版本，不将其发布归为 Fast Worker 操作。

## 8. BroadTape 与 Synoptic 的内存风险

已读取实际部署的 `press_streams.py` 和 `ibkr_news.py`。

- **Synoptic：**单共享 WebSocket，不是每 Ticker 一条；`max_queue=32`、`max_size=256KiB`；一个 REST 恢复任务只读最新 30 条；断连 finally 会取消并等待该任务。seen 为最多 4,096 项。未找到按收到消息无限创建常驻连接/任务的实现。
- **BroadTape：**复用 IBKR 连接与一个 `__broadtape__` 订阅；正文并发为 2，active task 上限 12，退出时取消并 gather。成功条目从流缓存及 retry 字典移除。
- **实际无上限的积压风险：**取全文一直失败的 BroadTape 条目留在 `_stream['__broadtape__']`，`_retry_at` 没有统一 TTL/容量边界。active≤12 并不等于待处理列表≤12。共享 IBKR `app.errors` 也会持续 append，重连订阅循环会扫描它。
- IBKR article 缓存最多 512 项，但没有总字节上限，且并非所有已过期条目会主动清除。晚到的 `newsArticle` callback 会先检查对应 event 是否仍在，**没有找到“超时后仍无条件留下完整正文”的那种泄漏**。

17:01 左右的取证快照 BroadTape pending=0，received=56；Synoptic received=51。Collector 重启后约 1.1GiB。**这些只能说明重启后的样本，没有证明事故前缓存为零；目前也没有证据说明这两个新增来源贡献了数 GB 瞬时增长。** 两天 15:00 重复峰值与 O2 启动更吻合，但不能借此排除共享浏览器或其他业务负载的贡献。

## 9. 当前恢复与本轮操作归属

用户授权“重启后在再次 OOM 前先停内存异常容器”后，16:43 取快照，随后对 **Worker 与 Scheduler 执行 `docker stop -t 5`**。两者于 **16:44:55** 停止，Exit 137、OOMKilled=false。Exit 137 是这次停止超时的结果，不能用于证明原事故 OOM。主机 available 随后由 **8,908MiB 回升至 17,696MiB**；这是停止两个角色后的联合变化，不是 Fast 独立成本。

本轮后续未启动它们，未改执行链路、并发、限制或交易配置。取证期间终止了一个本轮启动且输出阻塞的只读 Python 采集器；没有终止其他维护者的生产进程。用户已确认另有维护进行，16:50 左右 Executor 暂停/临时容器活动不能归为本轮操作。

17:20:45 快照：

- 主机 available 约 **14,339MiB**，swap used=0，load1 约 3.75，未处于此前高 I/O wait 失速状态。
- **Worker、Scheduler 仍停止，研判/调度未完整恢复。**
- Executor 已由其他维护恢复为 running，Delivery、Collector、Bus、API、Site Access、Chrome Supervisor 等运行；有 healthcheck 的主要角色显示 healthy。这个状态不等同于已验证 Broker 下单/持仓业务完整恢复。
- Captcha proxy 为 exited(0)，其是否应启用需按当时维护目标确认；旧 guardian/migrate 的历史退出也不能自动算本次故障。
- Site Access 约 5.125GiB、Chrome Supervisor 约 7.956GiB，二者仍是显著的常驻工作集。与 16:43 的快照不同，其他维护及浏览器自然负载构成当前对照的干扰因素。

**结论：主机已脱离事故压力，但生产工作流尚未完整恢复；本轮没有自行恢复 Worker/Scheduler，也没有用大规模复跑替代定位。**

## 10. 针对性修复建议与尚缺的一块证据

### 优先修复已实证的资源滞留

1. **将物理执行释放与非必要的 CLEANING 镜像/事件写入解耦。** 复用既有 Job、结果凭证和 cleanup owner；让已经完成或超时的执行能先进入原有释放流程，再做可延后的状态镜像。不新增第二套状态机，不牺牲终态结果持久化、重复执行防护或进程所有权检查。
2. **避免现有 idle reaper 被每轮 safety 元数据写入排在后面。** 在既有循环内调整顺序/消除无变化的重复写入即可研究解决，不为它新增常驻进程或另一套回收定时器。先验证它在受阻写入时仍能推进已有的回收职责。
3. Fast 后到支的结果按原路径保留，但 B 已结束时应按其自身生命周期释放，避免仅为等待 A 而驻留。此项是 Fast 路径的针对性修整，**不是本次事故已证实触发点**。

### 核实保护信号和首次内存增长

4. 修正 stale 压力读数把投机工作误判为正常的局部行为；不要把缺失指标升级为所有业务硬门禁。先用现有测试模拟 controller 暂停/落盘受阻，验证普通任务与恢复语义。
5. 以已有轻量资源采样能力，在**下一次获准观察的自然 O2**或本地受控回放中，短窗口同时采集 Worker cgroup anon/file、Capsule owner→PID 的 PSS/USS、Native/工具子进程与 O2 事件；比较同一负载下旧/新 Native 与两个 READY 的成本。**本轮没有在生产重新启动 O2 复现。** 无须新增永久监控框架、定期重启或大规模压测。
6. BroadTape 仅对失败积压/错误历史补上合理生命周期边界；不要将“12 个 active task”误当作完整缓存边界。先保留未交付条目的现有正确性语义，避免靠静默丢消息掩盖内存。

不建议用固定砍低全局并发、调大容器上限、扩容或定期重启作为本轮根因修复。这些操作既没有解释 IVA 已完成后继续持有资源 14 分钟，也没有解释两个 READY 是否有异常成本。

**仍缺的关键证据只有明确的一类：事故前、同一时点、带 Capsule/模块归属的物理内存样本。** 当前可以确认 O2 边界突增、持续回收/I/O、结算与回收阻塞的时间与机制关系，且有可精简的代码阻塞点；不能据此给出最初增长每一 GiB 的分摊。此前仅覆盖空闲与隔离赛马的验收未覆盖日维护高峰，本轮应将 **Fast Lane 峰值资源验收保留为尚未完成、待验证**，而不是补写“资源充足”结论。

## 11. 恢复服务后的自然 O2 补证（17:49–17:55）

用户随后授权在余量允许时恢复服务。17:42:51 启动原 Worker，17:43:52 启动原 Scheduler，未改镜像、配置、并发或资源限制。恢复后旧 O2 按原机制继续推进，普通 Case 的 Trade/Operations 也出现 COMMITTED。**第 9 节是 17:20 的历史快照，不再表示当前仍暂停。**

17:49:12 对自然负载做一次有界的 `/proc/<pid>/smaps_rollup` 采样，按 `DOXAGENT_CAPSULE_ID` 关联到 Job，而非进行压力测试：

| 归属 | PSS |
|---|---:|
| 4 组 O2 相关进程 | 每组约 974–1,208MiB，即约 0.95–1.18GiB；合计约 4,260MiB |
| 与 8 个 READY 对应的 8 组小进程 | 每组约 104–114MiB；合计约 883MiB |
| Worker 主进程 | 约 226MiB |
| 共享 lifecycle Native | 约 72MiB |
| Worker 全部进程 | 约 5,440MiB |

O2 单组具体包含 Python Capsule 约 110MiB、Native 约 654–896MiB、`doxagent.mcp.data_server` 约 107MiB、`doxagent.mcp.source_capture_server` 约 80MiB，以及约 14–15MiB Code Mode host，个别还存在短期 Shell/find 工具进程。17:51:39 的 4 个活动 O2 为 NBIS、MU、COIN、INTC；样本中的阶段切换会使某组在前一次 active 查询瞬间未出现，后续已与 Job 对应。

这给出此前缺失的**实际进程量级**：O2 活跃执行并不是一个百 MB 的 READY；每组接近 1GiB，若有多组同时持有足以显著挤压整机余量。也说明当时 Worker 的主要进程内存位于 O2/Native/工具链，**不是把八个 READY 全部算成大执行进程，更不是两个 Fast READY 就占 7GB**。

但这仍是恢复后的自然样本，不是 15:00 的逐 PID 历史。它支持对重启后 7 组 O2 与约 7.9GiB 总占用作数量级解释，不能将当时每一 GiB 直接反向分摊。Native 大头内部究竟是必要工作集还是可精简的初始化/缓存，仍需后续专项定位；两个 MCP 的必要性也应按 O2 实际工具合同核对，不在恢复任务中直接关闭。

17:51 的 Worker PSS 约 5,573MiB；17:54 的 Docker working-set 约 6.264GiB。主机可用内存约 8,539MiB，内存 PSI avg10=0，安全等级先前采样为 NORMAL；恢复后 swap 已上升约 1GiB，**不能继续声称恢复后一直 swap=0**。短窗内没有新增 Worker cgroup high/max/OOM kill，旧的 7 个 CLEANING 已不再作为失联执行滞留，但维护工作尚未全部结束。

补证原件：`D:/DoxAgentBacktest/fast-lane-main-integration-20261210/worker-process-snapshot-1751.json`、`worker-process-snapshot-1752.json`、`runtime-progress-bounded.txt` 及资源快照。未新增常驻采样任务。正式恢复与代码同步回执见 [服务恢复及 main 合入记录](fast-lane-main-integration-and-service-recovery-20261210.md)。
