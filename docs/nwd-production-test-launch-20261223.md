# NWD 生产测试启用与发布验收

日期：2026-12-23（北京时间）。本报告补充 [开发与隔离验收报告](nwd-development-and-acceptance-20261222.md)，记录用户授权后的生产发布和测试启用。

## 配置与时效行为

新增独立 `test_mode`，默认 `false`。本次启用 `enabled=true, test_mode=true, service_tier=default`，W3 为 **Sol High 普通模式**，只记录实验交易意图。切回正式模式后门槛恢复 60 秒；Sol High Fast 仍可独立切换。服务档位与测试模式互不推断。

| 校验位置 | 测试模式 | 正式模式 |
|---|---:|---:|
| Bus 已知过期目标前置剔除 | 90 秒 | 60 秒 |
| 正文后筛选及 W4N 实际发送前 | 90 秒 | 60 秒 |
| W3 派发前、Prepare/Fork 后 | 90 秒 | 60 秒 |
| Worker 实际发送前绝对截止时间 | 发布时间 +90 秒 | 发布时间 +60 秒 |

每个 Case 冻结测试模式与时效门槛；切换模式递增 epoch，使旧在途 Case 停止派发，旧订阅版本不继续发布。模型已经被服务端接纳的任务按现有恢复机制收取结果。分钟级时间仍按区间处理，未把 `:00` 当成已知秒；BroadTape provider clock 和 Synoptic ingestion clock 仍不能冒充原始公开发布时间。

## 发布方式与隔离

首轮运行代码提交：`4d3100d2a961c363b6bbe42172eb7c8909c853d5`；API/Scheduler 后续修复提交：`594f892834b985e518c955370f2064c3e18b8266`。合入此前 `origin/main` 的八项更新后发布，保留同期来源及 Site Access 修复。

使用安装中的 Release Owner、锁、逐角色基底、哈希检查及 Worker/Scheduler 空闲切换。只覆盖 Collector、Bus、Delivery、API、Web、Worker、Scheduler 七个角色。未发布 Executor、Broker、Content Enrichment、Site Access 或 Chrome Supervisor。

生产 Bus 的 `live_repository.py` 与主干存在历史差异，按实际生产文件生成 NWD 局部覆盖；`storage_lane.py` 与 `collection_plane/bridge.py` 不覆盖。Collector 只修复共享 Press Streams 对无监测词 NWD 订阅的兼容。Worker 保留现有 Native/SDK 0.172.0 及补丁，不重新编译或重装模型运行环境。

只有 API、Scheduler 增加 `DOXAGENT_NWD_INSTALLED=true`，其余环境与资源限额保留。订阅七个既有源，不调用普通 ticker 初始化；真实证券不创建研究、Policy、Event Library、Operations 或常规 Case。交易意图写入 `nwd_intents`，Scheduler/Delivery 的正式输出与执行接纳入口保留 NWD 拒绝保护，不接 PAPER/LIVE。

候选构建时发现发布工具把目录 COPY 应用于不包含该目录的角色，构建在任何角色切换前失败；已修复为按实际角色文件选择目录。Release Owner 未替换。这是构建工具修复，没有改变生产业务流程。

## 验证

- NWD/API/共享采集定向测试：35 passed；合并主干后的 NWD/API：32 passed；两组重叠，不累加。
- 移除启动 DDL 后再次运行定向测试：35 passed；另加启动不写共享 Schema 的回归：1 passed。
- Fast Lane 预算、恢复、正常输出及 SDK 路由回归：93 passed。
- 前端构建、类型及 Schema 生成通过；1262/1559 两种桌面宽度和只读身份共 3 项浏览器检查通过，包含测试模式切换，无横向溢出。构建仍有既有大 chunk 提示。
- 真实候选生产 Bus 镜像、禁外网、0.75 CPU/768 MiB、8 条 75 秒前消息：正式模式 NWD 发布为 0；测试模式允许发布。两组普通 ticker 均发布 8 条，正文获取均为 8 次。验证没有使用生产数据库、真实订单或注入生产消息。
- 既有真实 Sol High 普通档 Web Search、Root/Prepare/Fork/Trade 验收继续适用；90 秒差异另用边界、模式冻结、实际 W3 Worker 截止参数测试覆盖，没有为时效常量重复付费调用。

## 生产观察

**首次发布确实造成过短暂的共享 Runtime 性能影响，不能将本次发布描述为全程无回退。** `NwdRepository` 原先在 Scheduler 初始化创建三个局部索引。生产 Runtime 主文件约 40.1 GB，首次建索引事务从约 01:53:25 到 01:56:07 持写锁 **162.016 秒**，导致启用写入超时，Delivery 心跳和 Executor 的 exit tick/维护出现 `database is locked` 延后。采集和 Bus 保持运行；没有强制杀掉持锁事务或在途模型任务。

定位后移除了 NWD 启动 DDL，复用已有 `(namespace,key)` 主键限定 NWD 查询范围；不为实验策略扫描整个历史 Runtime。已建成的三个索引保留，避免在线 DROP/重建。修复仅补发 API/Scheduler：第一次空闲检查拒绝切换，保留服务后重试成功。之后的启用、待处理 Case 和 Root 身份沿用原记录，不重放旧新闻。该问题及修复已追加 changelog，并单独记录发布后写锁验收。

发布前基线为 17:22:10–17:42:10 UTC。普通分发记录 84 条，27 条有完整发现到可消费时钟，p50=2.518 秒、p95=9.189 秒；创建到首次决策 p95=8.857 秒。普通 W3 有 12 个 Case，Trade 阶段全部完成，p50=9.241 秒、p95=15.584 秒；Operations 完成 p95=74.047 秒。该窗口没有 Fast Lane Case。

基线采集 inbox=0，MemAvailable=9.90 GiB；Bus 245.6 MiB、Collector 945.7 MiB、Scheduler 1.542 GiB、Worker 1.709 GiB。Site Access 5.025 GiB、Chrome Supervisor 8.683 GiB，属于既有共享浏览器负载，必须与 NWD 新增负载区分。

NWD 首次启用时间为北京时间 **01:56:47**，revision=1、epoch=1。七个既有来源订阅全部启用、测试门槛 90 秒、Sol High 普通档；未接 PAPER/LIVE。最终修复版 Scheduler 于 **02:03:56** 启动，后续无启动建索引事务。

### 修复后的约 10 分钟观察

观察窗口为 **02:04:00–02:14:15**；普通 W3 按 02:04–02:14 的 Case 创建时间取样，使用带时区的时刻比较。分发指标是仍可查询的分发记录，负向冷存储事实不混入可消费延时分母。

| 指标 | 发布前 20 分钟 | 修复后约 10 分钟 |
|---|---:|---:|
| 普通分发记录／完整可消费时钟 | 84／27 | 27／21 |
| 普通消息发现→可消费 p50／p95 | 2.518／9.189 秒 | 3.140／8.286 秒 |
| 普通消息创建→首次决策 p95 | 8.857 秒 | 8.067 秒 |
| 普通 W3 Case／Trade 完成 | 12／12 | 9／9 |
| 普通 W3 Trade p50／p95 | 9.241／15.584 秒 | 8.398／11.692 秒 |
| 普通 Operations 已完成／p95 | 12／74.047 秒 | 7／85.623 秒，另 2 项 PENDING |
| 自然 Fast Lane Case | 0 | 0 |
| 采集 inbox | 0 | 0 |

截至 02:14:15，启用以来 **18 个 NWD Case 全部 W4N DROP**，重试 0、异常 0；其中 10 个在修复后观察窗口进入。实验意图 0，NWD 对应执行记录 0，普通 ticker 控制及普通 Case 中的 NWD 记录均为 0。没有用人为注入新闻凑自然 W3 样本。七源保持时效竞争，无跨源等待。

七角色 **91 项覆盖文件哈希匹配，重启计数 0**，Owner 原文件哈希不变，其他角色 Compose 未变。API 健康检查 200，NWD API 无鉴权访问为 401，前端策略路由返回页面；生产已登录界面未另做人为操作。观察期间 Scheduler、Delivery、Executor 均无 `database is locked`、Traceback 或 NWD 异常；Scheduler 有两条既有读取事务约 1.4–1.5 秒的告警，不能描述为所有 Runtime 事务都达到毫秒级。

五个轮询源物理 work 数前后分别为 BW 22、PRN 32、GNW 34、ACCESS 22、TMX 22，没有新增物理计划。两个流式源不记入该表；分别核查其状态为 CONNECTED，均含 NWD 订阅，且仍有新 capture。Synoptic 留有旧 `ConnectionClosedOK` 字段，但 subscription ack、keepalive 及 capture 已更新，不将旧错误字段误判为仍断连。Collector 重启和订阅切换有连接重连窗口，不能保证上游零漏稿。

### 资源与结论边界

Bus 内存 **245.6→245.1 MiB**；Collector **945.7 MiB→1.062 GiB**，Scheduler **1.542 GiB→772.1 MiB**，Worker **1.709→1.417 GiB**。这是重启前后快照，包含缓存与业务负载变化，不能把下降归因于 NWD。自然窗口全来源正文 fetch 为 **71 次／20 分钟→39 次／约 10 分钟**，七源为 29→22 次；BroadTape 新文章 13 条、正文 fetch 0，未表现出新增正文请求放大。

全机资源不能写成“完全无压力”：MemAvailable **9.90→8.77 GiB**，Swap 已用约 **1.39→1.68 GiB**。02:14 的一秒 vmstat 样点 CPU 忙约 **98%**，Chrome Supervisor 单独约 **460% CPU、10.16 GiB**；02:16 复查忙约 **77%**。相同快照 Site Access 约 5.69 GiB，而 Bus CPU 约 3.7%、Collector 85%、Scheduler 48%，当前 NWD 没有自然 W3 负载。采样瞬时 swap in/out 均为 0，未见 OOM；共享浏览器负载是主要资源占用，现有证据不足以把全机峰值归因于 NWD，也不足以承诺高峰容量无风险。

**结论：修复后有限自然样本未见普通 Bus、W3 Trade 延时明显回退，保持授权的 NWD 测试启用。**首次建索引的实际回退已记录并修复；自然 Fast Lane 样本为零、W4N PASS 为零，因此不能据此完成 Fast Lane 自然性能、NWD W3 并发、研判质量或高峰资源容量验收。Fast Lane 的当前证据为配置保持、93 项回归及既有隔离对照。后续继续按现有运行记录评估，不新增采样常驻进程、定时任务或统计库。

## Git 与本地主工作树

本地原有 2,233 项 eval 删除及 11 项修改未提交到本轮主干。修改文件、原始补丁、重叠未跟踪文件与文件清单已保存在 `C:\Users\WEIXUANXIE\Desktop\DoxAgent-local-backups\nwd-launch-20261223`，其余未跟踪文件留在原位。主干同步已完成，按哈希、存在状态及 changelog 原始字节前缀核对通过，index 无暂存项。同步前校验还识别到其他工作追加的 725 字节 changelog，补充备份后完整保留。

本地主工作树、开发分支和 `origin/main` 已同步；首次整合回执见 [main-sync.json](evidence/nwd-production-test-launch-20261223/main-sync.json)。最终文档提交以本文件 Git 历史为准，补回执不再触发服务重启。隔离探针容器和正文夹具已清理，无新增采样常驻进程或定时检查，NWD 保持启用，见 [清理记录](evidence/nwd-production-test-launch-20261223/cleanup.json)。

公开证据见 [发布与哈希](evidence/nwd-production-test-launch-20261223/deployment.json)、[首次启动问题](evidence/nwd-production-test-launch-20261223/startup-incident.json)、[发布前 Bus](evidence/nwd-production-test-launch-20261223/bus-before.json)、[发布后观察](evidence/nwd-production-test-launch-20261223/after.json)、[普通 W3](evidence/nwd-production-test-launch-20261223/runtime-after.json)、[锁与健康检查](evidence/nwd-production-test-launch-20261223/health-after.json)、[流式来源](evidence/nwd-production-test-launch-20261223/streams-after.json)。私有 Compose/环境清单仍只保存在生产 Release Owner 目录，不进入 Git。
