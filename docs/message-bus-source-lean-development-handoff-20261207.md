# 消息总线与消息源精益优化：开发交接与验收

依据：[批准执行方案](message-bus-source-global-lean-execution-plan-20261207.md)。本记录交付开发代码、迁移入口和开发验证，不表示已迁移生产、发布镜像或通过真实负载验收。

## 1. 基线与范围

工作分支 `codex/message-bus-lean`；本地起点 `4307ec3a167b9f6edabcdbf64628a6e5eea82fea`。生产按组件使用不同镜像，未用本地 HEAD 冒充生产版本。生产快照语义差异及本次只读复核见 `artifacts/development/message_bus_lean_20261207/production-baseline.json`、`production-verification.json`；必要的现有生产来源代码已保留。原工作区 W3 修改、历史文件删除和其他未跟踪材料未清理、未回滚。

本轮没有修改订阅范围、轮询频率、浏览器身份/配比、Corporate IR 故障规则、源级 FULL 门禁、相关性政策、Runtime 材料协议或交易权限。授权变化仍仅为批准方案所列规则：退役历史正文补全、统一首任务预算、词表变化不重开历史负例，以及临时浏览器现场硬生命周期。

## 2. 代码落点

| 批次 | 主要实现 | 关键保障 |
|---|---|---|
| R1 | `collection_plane/config.py`、`ticker_initialization/bus_admission.py`、`consumers.py`、`storage_lane.py`、`repository.py` | 变化读取与低频核验；最后有效配置；已知撤权/本地到期；批量 Bus ACK 续租；控制安装与消息处理独立；Runtime 原 heartbeat 不变 |
| R2 | `site_strategy/maintenance.py`、`api.py`、`failover.py`、`service.py` | 无管理请求不重建库存；并发管理请求共享单次快照；移除结果分类中无消费者的通用正文提取 |
| R3 | `content_enrichment/budget.py`、`service.py`、`pipeline.py`、`transport.py`、Site Client/Worker/Runtime、`live.py` | 首任务累计执行 90 秒、原 t0 起墙钟 180 秒；permit 等待与执行分开；合法备用路线不因独立恢复等待而提前中断；成功结果提交不被下载预算丢弃 |
| R4 | `collection_plane/lean_store.py`、`worker.py`、`bridge.py`、`lean_migration.py`、统计/health/API 读者 | 物理 Work/逻辑成员；输入与页安全 checkpoint 同事务；无变化不生成轮次证明；统计周期刷写；原输入 ID/目标/时钟保留 |
| R5 | `dispatch_store.py`、`live_repository.py`、`live.py`、`extra_relevance.py`、`relevance.py`、`lean_migration.py` | `(article_key,ticker)` 身份不变；待分发批/活动薄行/冷负事实；原 Source takeover、Canonical 与正式发布事务；共享文本/配置准备；无逐负 CDC |
| R6 | `target_expiry.py`、`targets.py`、`worker_runtime.py`、`worker_manager.py`、`chrome_supervisor.py`、`supervisor_state.py` | 固定现场期限；失效及时关闭；原生 absence 确认；准确实例强退及子进程收尾；保留 Profile/身份/登录；按原正常策略立即恢复 |
| R7 | `lean_maintenance.py`、`sqlite_handoff.py`、`v2_read/shadow_compact.py`、Outbox/Projector、直接统计维护 | 先停止生成，后有界退出；默认停写 `VACUUM INTO`；同代完整复制 View/Cursor/Pin；中断 receipt 恢复；不默认建设在线影子库 |

完整事务在原 SQLite Owner 内提交，不新增 Redis、中央 Writer、事件总线、共享恢复队列或 Runtime 材料协议。热目标更新不重编码冷负字典；冷批次和薄行混合提交不会覆盖同批更新。存储位置不构成新业务目标。

## 3. 分批交接入口

以下均为后续发布 Owner 使用的命令示例，本轮没有执行生产 apply。路径应由当次容器挂载核验。`--writers-stopped` 是实际 Owner 已退出/封口的声明，不能代替确认同步线程、网络请求、SDK 回调及事务已经结束。使用现有发布工具按组件/文件 overlay；不要为方便而整组重启无关 Runtime 或交易执行器。

### 3.1 读兼容与 R1/R2

```sh
python -m doxagent.message_bus_v2.lean_migration install-compat /data/bus/bus.sqlite3
python -m doxagent.message_bus_v2.lean_migration check /data/bus/bus.sqlite3
```

先补可选预算字段及逻辑目标 adapter 的读兼容，再切相关 Writer；旧严格模型的读取者必须先能接受可选 `first_task_at`。R2 可单独发布。Bus 控制代码可按现有 overlay 工具独立发布；若使用完整新构建，按实际模块依赖先完成 R3 读者准备。

既有库安装兼容结构**不会自动启用紧凑分发**。新 Bridge/API 可短期读取 schema 2 的当前状态和原未 ACK 输入，仍由唯一旧 Collector 生产；不启第二条采集链。R4 激活后使用 schema 3，该过渡 adapter 在旧实例及旧格式退出后删除。新建空库直接使用新后端。

### 3.2 R3：活动 BODY 与成功 Spool

先停止 cap/recheck 生产/领取，停止新的正常首领取；让正常执行完成，或确认实际 HTTP/Resolver/Worker 已取消退出。成功 Spool 优先重放原内容和 token，不再取网，提交重试不受已经耗尽的下载预算支配。

```sh
python -m doxagent.message_bus_v2.lean_migration check /data/bus/bus.sqlite3
python -m doxagent.message_bus_v2.lean_migration body /data/bus/bus.sqlite3 --writers-stopped
```

缺少可信任务建立锚时，先核验当前记录；工具支持 `--t0-overrides verified-task-clocks.json`，键为实际任务/文章 ID，不能批量填部署时间或最早文章发现时间。正常任务的 input revision、累计执行、fetch round、原 not-before 及有效候选保持。失败/无正文按原各来源门禁和摘要 fallback 处理；不引入 UNKNOWN 相关性或新的 FULL 发布限制。

固定 t0 不因排队、重新领取、换路线或重启刷新。执行累计随已有结果、正常重排及原 20 秒续租保存；已证明取得本地 permit 的执行阶段随同续租采样，丢回执恢复按其阶段 cap 保守结算。没有取得执行证据的排队不冒充已耗 90 秒。硬退出无法重建精确毫秒，特别是跨进程回执丢失的未确认部分，仍需在故障验收中单列；180 秒总期限始终保留。没有新增 phase 账本或更高频事务。

旧冻结正常 BODY 复用同一个 Hub 执行器，保留原冻结提交合同；不能将旧 Distribution 的冻结 Source/Binding/词表翻译成当前配置。新的普通/手动 Binding 输入直接进入统一 Live core。

### 3.3 R4：Collector

```sh
python -m doxagent.message_bus_v2.collection_plane.lean_migration /data/bus/acquisition.sqlite3 --bus /data/bus/bus.sqlite3
python -m doxagent.message_bus_v2.collection_plane.lean_migration /data/bus/acquisition.sqlite3 --bus /data/bus/bus.sqlite3 --apply --writers-stopped
```

check 只读当前 units、实际 checkpoint 引用和待交接集合。不同代或不相容 opaque cursor 不取“最新/最大”猜进度：先依 Adapter 合同核验安全恢复点，再做该 Work 的明确恢复。必要 HEAD/TAIL/done、IR 恢复和流式 Offset 不能按统计历史删除。

Owner 在安全页边界封口，等待 Bridge prepare/commit/ACK 的真实线程结束，再交接句柄；长期流式入口保留当前事件和回调边界，不能在 apply 时继续向旧 Store/旧 inode 提交。生产只读确认 X 为 CONNECTED；现有代码没有热换库和断线回补入口。本轮用户已补充允许 R4 必要的短暂阻断、随后按原配置恢复。因此首次切换可对 Collector 做受控封口/停止与恢复，不新增流式接力系统；该窗口不宣称零漏稿，也不擅自改变 X 规则、订阅或长期停源。旧二进制不认识新 flag，发布清单必须防止旧镜像/CLI复活。尚未完成此项现场交接时不得把 `--writers-stopped` 当成替代实现或启动新 Collector。

迁移包含全部 PENDING（含未来 retry），原 capture ID、冻结目标、payload、观察/准入时钟、poll due 都保留；最终集合核对 ID/材料/目标/时钟，源中已经 ACK 的行不残留为新待交接。Bus 已 accept 但 ACK 丢失仍按原 ID 重交，依原 acceptance 幂等。

迁移进度与激活分开，未激活 staging 不被新 Collector 消费；中断后原表仍权威，可重跑。激活后的重复 apply 只返回原激活回执，不覆盖新消息。首次新写前如需退出 staging：

```sh
python -m doxagent.message_bus_v2.collection_plane.lean_migration /data/bus/acquisition.sqlite3 --bus /data/bus/bus.sqlite3 --abort-handoff --writers-stopped
```

此命令只撤销未激活的交接标记，旧库继续权威；不从旧备份覆盖新格式。schema 3 激活后的回退只能使用兼容构建。

### 3.4 R5：紧凑目标与有限 Legacy 排空

```sh
python -m doxagent.message_bus_v2.lean_migration targets /data/bus/bus.sqlite3 --limit 32 --writers-stopped
```

首次启用前确认所有直接 SQL Writer 已退出/替换、全部实际读者使用逻辑 adapter。后续可恢复新 Writer，再重复有界转换；每篇文章在同一短事务读最新行、保留正式 refs 和活动 claim，迁移游标不覆盖并发正向提交。只存在一个权威后端位置；不做永久双写。

有 Canonical/MERGED 的行先按原目标优先规则合并。已发布/缓冲/可靠交付保持原正式路径；JEV、配置修复和合法重试留薄行；仅真正终结的负事实进入冷表示。词表变化不会重开已终结历史。

普通任务走统一 core；旧 CaptureIntake/Distribution pump 只在真实旧义务或明确冻结入口被唤醒，无工作即退出。旧 JEV continuation 先按原 payload 运行；确证 Owner 已退出且没有活动 continuation 后，可以有界恢复孤立的 L2_WAIT，保持原 run/source/binding/terms：

```sh
python -m doxagent.message_bus_v2.lean_migration resume-legacy-decisions /data/bus/bus.sqlite3 --limit 32 --writers-stopped
python -m doxagent.message_bus_v2.lean_migration finish-legacy /data/bus/bus.sqlite3 --runtime /data/runtime/runtime.sqlite3
```

`finish-legacy` 会拒绝仍有真实冻结、未来 due、JEV 或未 ACK 义务的状态。此次只读生产探针仍发现一条旧 CLOSED_SWEEP 的 L2_WAIT，未按历史年龄擅自终结；发布前需沿原合同处理。旧 `lean_startup --apply` 批量清理已退役，不能再用它终结历史 Runtime 扫描任务。

### 3.5 R6：浏览器

Site/Identity Worker/Supervisor 的兼容字段和 stop RPC 先到齐，再启用清退。只对临时 Challenge/Login/Recovery 和失效遗留现场应用硬期限；正常列表页、有效 Anchor 和冷备策略保持原规则。

期限来自原现场/资源形成时间，重复探测和重启不刷新。精确页面关闭必须确认 native absence；CDP 不可用可结束准确实例，即使同实例含正常列表页。PID/start/Profile/instance 必须匹配，退出确认前不能释放 Profile 给第二个 writer。External 与 Managed 的已知子进程收尾可跨中断恢复；不删除 Profile、Cookies 或登录数据。按同 identity/egress 和原正常 recipe 立即重建，不能激活冷备或更改浏览器配比。

开发验证包含精确关闭 ACK 幸存、固定 deadline、混合页面强退/恢复、Controller/Node 生命周期夹具。Linux 实际 Chrome、真实 Profile 登录保持和混合页恢复仍是发布前实例灰度验收，不能用 Windows 平台跳过用例冒充完成。

### 3.6 R7：逻辑退出与物理空间

```sh
python -m doxagent.message_bus_v2.lean_maintenance /data/bus/acquisition.sqlite3 --retire-acquisition --rows 128
python -m doxagent.message_bus_v2.lean_maintenance /data/read/actual-generation.sqlite3 --retire-read-negatives --writers-stopped --rows 128
python -m doxagent.message_bus_v2.lean_maintenance /data/bus/acquisition.sqlite3 --check
```

Acquisition 原始证明仅在已核验 schema 3 交接后有界删除，不再先生成海量明细再归约。Read 旧负头通过原 MVCC 关闭，已有 View 保有 preimage；物理历史仍走原 pin-aware GC。正式 SourceOutbox/ACK、Raw/Stream、ARTICLE_ONCE、业务 Native refs 与交易/Case 数据不按技术历史处理。已有源传输生命周期继续依据真实 ACK/pin 退出，不新增平行 GC。

各库根据 `--check` 的 live/freelist、可用空间和实测复制速度选择维护窗口及保留空间，不使用固定 128 MiB/10 秒门槛。Acquisition 满足自身条件即可单独压缩。

```sh
# SECONDS 和 RESERVE_BYTES 必须来自当次测量，不照抄示例数值。
python -m doxagent.message_bus_v2.lean_maintenance /data/bus/acquisition.sqlite3 --writers-stopped --seconds SECONDS --reserve-bytes RESERVE_BYTES
python -m doxagent.message_bus_v2.lean_maintenance /data/bus/acquisition.sqlite3 --recover --writers-stopped
```

停相应库的实际 Writer/Reader 句柄；Read 无法完整枚举 View/Cursor/Pin 写者时全程冻结，不承诺只同步 Projector 的在线尾差。默认 `VACUUM INTO` 复制完整同代保留集合，先 quick_check/Schema/版本/rowid 引擎自检，再 fsync 和同卷文件交接。维护 receipt 阻止未完成切换时误建空库。失败保源，已进入交接则按 receipt 前向完成；不能用陈旧旧库覆盖已经恢复的业务新写。完成前后分别报告主文件/WAL/旧文件、卷 free 的实际变化。

未建立在线影子库/脏键框架；没有证据需要时不启用替代基础设施。`v2_read.shadow_compact` 也是完整冻结复制，不额外删 retention、不改 Native 材料、不更换 generation。

## 4. 验证与剩余发布验收

开发回归、Junit、生产源码只读核验、故障用例及隔离成本输出保存在 `artifacts/development/message_bus_lean_20261207/`。最终汇总见同目录 `acceptance-summary.json`。

按测试身份取最新结果共 423 项：422 通过、1 项 Windows 平台跳过；这是跨批去重结果，不是一次全仓测试。最终 BODY/迁移/相关性/StorageLane 组合 116 项全通过，Site/Read 组合 158 通过、1 跳过。89 个相关源码、新测试及脚本的 Ruff F/编译检查、定向 diff 检查和 5 个 CLI 入口检查通过。早期两项负历史断言已改为检查紧凑终结事实、JEV 与发布结果并复测通过，没有恢复方案明确取消的技术历史。

共享 Resolver 的 IO 不继承第一个等待者的预算。每个等待者分别执行 B/T；排队及提交缓存等待只计 Tmax，实际解析阶段计 B。一个等待者到期不会取消仍被其他等待者使用的请求，最后一个离开则取消真实 IO。取消、排队与独立预算的隔离用例已通过。Collector 迁移激活后的复查和重复执行只读激活回执，旧证明退役不会导致误重迁。

隔离测量脚本：

```sh
python scripts/ops/verify_bus_lean_cost.py --rounds 20
python scripts/ops/message_bus_lean_acceptance.py --bus-path /data/bus/bus.sqlite3 --minutes 30
```

前者只操作临时库，比较真实旧/新持久化函数。23/46/92 目标各 20 次无变化轮询：40 次提交降为 1 次统计提交；92 目标下旧库约 1.7 MiB、新库约 88 KiB（以 JSON 回执实际值为准）。紧凑负批在 23/46/92 目标下均无逐目标热工作行。writer connection statement 数不是全链路 SQL 总数；Windows 短样本 CPU 低于计时粒度时不解释为零成本。

后者是有界只读生产采样入口，最多 128 篇近期 first-seen 文章、32 个期限诊断、512 条直接小时摘要；只读小元数据，不展开整篇正文或扫 Native 历史。窗口不足/超限和 B/T 诊断不完整均显式标记。该脚本不覆盖全部旧稿冻结任务，不凭程序 FULL 标签证明正文质量。

发布后按原方案分 idle、正常新稿、空轮询、失败、HTTP/浏览器/正文/分发窗口，复用同范围/频率/身份的 cgroup 约 15 秒 CPU/RSS/I/O 采样。分来源比较首任务成功率、预算终结、合法 fallback、首次时延与可靠交付；正文成功率显著下降的来源停止放量查明，不能通过改来源预算、关闭完整正文要求或回滚成历史补全掩盖。

本轮没有启动临时全量采集、没有阻断 Runtime 消费、没有触发真实模型研判/交易，也没有执行生产迁移、清理或压缩。生产质量与资源收益须在授权发布后的真实负载及实例灰度中验收。


## 生产状态补记（2026-12-07）

以上为开发交接时点记录。用户后续授权的生产发布、存量迁移、历史清理、Acquisition/Bus 物理回收及恢复验收现已完成，已验收源码与 main/origin 同步；真实证据、性能边界和来源限制见[生产验收报告](message-bus-source-lean-production-acceptance-20261207.md)。保留并行项目已验收代码以及本地独立 W3/历史评估资料变动。
