# 23h / Sweep 开发与独立发布记录

2026-12-07（Asia/Shanghai）。工作区 `C:/Users/WEIXUANXIE/.codex/worktrees/sweep-235`，分支 `codex/sweep-235`，基线 `f3ab31f1f`。并行 Message Bus 工作区未修改。本文区分本地开发、镜像与实际生产接管，不以本地测试冒充券商验收。

## 已实现的业务与模块

| 领域 | 实现与保留的边界 |
|---|---|
| 时间 | `market_clock.py`：美东实际长休市 C→R，UTC 六小时间隔、R−2h 持续接收、R−5min Selection、freeze+600s；假日、DST、正式提前收市晚盘17:00与显式 overrides。RTH13:00不是长休市开始。周间20–21实时，不生成 Sweep/Selection。ET02统计、策略 cycle、RTH close−30min 退出保留。 |
| 采集与接收 | Collector/Bus 删除市场休眠及无用日历查询，仍遵守源窗口/PAUSE/版本；原 Stream/consumer cursor 是唯一积压与 ACK。`release235` 原子冻结每轮 head/cutoff，分批建 CASE 再 ACK；16:00后持续接收，晚 BODY 不阻塞已有消息。 |
| Runtime | CASE 新增 W4/W1 标量 phase；W4有界并行，DROP不调用W1，豁免及技术失败放行；同 ticker W1 租约互斥，完成即持久化并派发 W3。实时 W1/W4 并行保留，不新增 Worker、队列或Wave。 |
| 迁移 | 原 CASE 身份/paid receipt保留；已开始W1不重冻输入；到期旧租约按同任务恢复。旧轻量 Sweep 仅完成来源覆盖，不等待入站或Case，不触发O2；旧 FULL 独立解码/Wave恢复保留。原有效未选候选按实际周期接管，旧周期候选明确过期；HELD维护记录不批量复活/删除。 |
| 覆盖 | 原合法 CLOSED_SWEEP 历史准入和 source owner检查保留；历史输入位于恢复后的实时市场时不得因新 Stream 时间获得新交易资格。空/UNKNOWN/PARTIAL不算COMPLETE，只有COMPLETE前移旧覆盖游标。正常采集的 checkpoint/retry承担补缺，不再每六小时全源重抓。 |
| O2 | Fact写入时确定独立维护周期；准备阶段在writer外解析日历，跨边界提交重算；02:00、C、R独立生产任务。按计划cutoff严格冻结，晚启动不夹带边界后事实；不等Case/Sweep/Selection。复用 activation CAS 后 consume，跨日期PENDING和版本内容去重形成连续视图；W1/Selection遇到activation交接重取小型组合。 |
| Selection | 一ticker/一cycle；短事务冻结本周期、有效、严格截止前候选及活动Reference/Provisional/实时输出/执行提示词版本。空集不调用模型；非选中终结；提前结果持久化等待开市；迟到结果只允许freeze+600s前，交易提交再查绝对截止。截止后CLOSED决定明确废弃，不补选。 |
| 模型与提示词 | 复用共享轻量profile：Sol 6.2 / High / default tier，live Web Search，独立 selection phase。`weekend_sweep.md`、当前生产`trade.md`同一冻结execution bundle，各注入一次；未修改业务提示词正文和 SelectionResult 输出。 |
| 交易 | EARLY / SMART，DAY+LMT；EARLY不带outsideRth；WhatIf和实单共用参数。主/对冲共同可执行会话与conId检查，不支持EARLY整组等SMART，EARLY缺当前对冲报价不先裸开主仓。禁交易日期贯穿输出、delivery、admit、submit使用新market date，旧intent保持旧合同。 |
| 排队冲突修复 | 原300秒开仓排队预算与等待SMART冲突。仅新时间语义的已确认EARLY不可用，记录共享组的固定等待区间，最多扣到21:00；两腿共用，重启不重置，连接故障超过该边界继续计时。保留12分钟Runtime时钟、Selection600秒、原失败预算/仓位/次数/退出口径。 |
| 读端/前端 | EARLY、休市积压/持续研判、下次接收时点；休市图边 W4→W1→W3，实时图不变；候选未选/过期/截止废弃可见。取消按维护任务猜测市场时段和源休眠状态。 |

## IBKR 实际产物

- 官方 API Linux installer SHA256：`900d44ca088b4d80deb9003bd5cc481e54d543d819201095563e741065aeb3bb`。API发行1053.01的官方Python包版本字符串实际为 **1053.1**，要求 **protobuf==7.36.2**；不是10.53.1，不采用非官方PyPI同名包。
- 已经实际构建官方依赖输入和隔离验证镜像，并通过100个现有安装包依赖检查。脚本 `prepare_ibapi_1053.py` 沿现有release锁/build helper登记approved hold；完整Dockerfile与复用依赖的source-release均显式安装新SDK，避免下次复用旧依赖而降级。
- Gateway官方latest standalone SHA256：`757b2b802961e9b77a7a227db7cdcb951dfcd225a18e03e66cf9dda42619ebec`；实际安装 **10.53 (.1b), 2026-12-02** 到 `/opt/ibgateway-10.53`。实际进程切换与登录验证另记发布回执。
- `verify_ibapi_1053.py` 已在真实官方SDK镜像、`--network none`下通过：EARLY、SMART+includeEarly、WhatIf的protobuf序列化、撤单、open/completed回调、Decimal部分成交、历史bars、历史新闻、news providers；没有创建socket或真实委托。
- `probe_ibkr_235.py` 是独立9000以上metadata client的只读合同核查入口，写权限直接拒绝。连接不可用时32个证券记UNKNOWN，不伪报不支持，不以全量EARLY支持作为发布门。

## 验证证据

- 最新目标 Bus 合并候选：351 passed / 3 skipped，425秒；`release-candidate.xml`。发布 Owner 回归38 passed；schema2/3 Collector发布前置SQL隔离验证均通过。前端最新生产构建/typecheck、78项单测及8项浏览器回归均通过。
- 前一完整独立组合：205 passed（Runtime执行/恢复、O2、轻量、交易及组恢复、采集、后端视图），JUnit：`artifacts/audits/sweep235_development_20261207/independent-regression.xml`。
- 后续交易/恢复/视图组合105 passed；生命周期、冻结高水位、历史准入及正式提前收市最新定向36 passed。不把各轮累计数量当独立用例数相加。
- 前端生产构建、typecheck、17文件78项单测通过；1262/1559浏览器8项通过，实际检查了截图。新增状态和休市顺序边可用，实时并行图与W4详情回归通过。
- 扩大后端扫描发现的9个失败，已用未修改基线源码f3ab31f1f复现；涉及旧TransactionRepository、简化触发器测试桩、旧account_mode和projector假数据库路径等。证据：`baseline-existing-failures.xml/.txt`；不把这些基线债务伪报本轮通过，也不混入无关重构。
- 早期生产受影响文件逐角色基线核对：Scheduler、Worker、Collector、Bus、API、Projector均与f3ab31f1f相符；发布采用各角色当前镜像增量覆盖已核对文件，保留其他实际生产改动。
- 发布前只读状态曾确认：活动交易job=0，未结本地attempt=0（NOT_SENT29、SETTLED138），Runtime RUNNING=0，待投递READY=0。发布时重新核对；这不替代重新登录后的真实账户恢复核对。

## 外部依赖与不回退范围

1. 并行目标Bus的BODY首任务预算、全局逻辑行/CDC和L2吞吐改造归该项目；本轮接收门只依赖既有稳定Stream/offset/admission接口，不另造正文重试或全源编排。其新版本集成与真实峰值性能观察待对应Owner完成，不阻塞独立Runtime/IBKR改造发布。
2. IBKR账号登录过期：真实serverVersion、32证券合同能力、实时双边报价、实际WhatIf及新闻/历史回执仍需恢复登录；UNKNOWN不代表不支持。绝不以离线编码通过冒充实盘成交验收；不发真实测试订单。
3. 自然长休市和17:55/18:00窗口结果以生产回执补充，不要求理想吞吐或所有证券支持EARLY后才发布。

## 发布状态与边界

按用户最新指示，本轮推进至可发布候选，等待用户通知后才执行实际组件发布及 Gateway 进程切换。此前只准备了隔离 SDK 镜像和独立 Gateway 安装，当前应用仍未接管新周期。Bus 自身正在发布，其自然负载回执属于对应项目，不冒充本轮已验收。

## Message Bus 适配与冲突检查

目标是已完成 Bus 的实际源码，不继续按旧物理采集器实现开发。共享工作区及其 index 不修改；通过私有依赖快照和组合分支验证，源码规范化 SHA256 见 `artifacts/audits/sweep235_development_20261207/bus-integration-manifest.json`。

三处重叠均已处理：

- `collection_plane/config.py` 采用新 Bus 的60秒核对、持有只读连接、撤销事实及 schema 3 `collector_work/collector_plan` 成员 seed 检查；只移除市场休眠与无用日历读取。保留 `source.active_at`、源轮询窗口、PAUSE、源/绑定版本及 running 状态校验。
- `bus_orchestration.py` 保留新 Live Owner 下不常驻启动旧分发泵、真实冻结任务才唤醒旧泵，以及原 `legacy_run_id` 恢复；合并本轮连续采集和轻量覆盖收尾。
- `v2_read/projectors.py` 保留无原始/标准消息的已退役负工作不投影、正常前移 ACK；同时更新本轮候选终态投影。

`read_stream(headers_only)`、批量 `stream_positions`、`latest_stream_offset`、原消费 ACK 和 AdmissionContext 接口一致，不新增二次积压/ACK层。原始 observed_at 和历史 owner/window 仍用于准入；SOURCE_SWEEP、BODY/JEV和已冻结分发任务由原Owner完成，不批量终结。新 Bus 发布补充的旧 success spool 不得重开已 READY/MERGED 工作的修复已纳入组合快照。

为保证候选分支可直接测试，私有合并提交包含已完成 Bus 的必要源码/测试快照；它不是 Bus 生产部署或独立重新开发，不包含无关 W3 回测改动。后续实际发布只覆盖本轮差异文件，按角色当前镜像及源指纹核对，保留 Bus 发布后的全部其他文件。


## 实际新 Bus 发布交接核验

2026-12-06 21:56 UTC只读核验：Collector `981a1c53881e`、Bus `2985cfa6a995`、Projector `1e447714ec28` 中的三处重叠文件均与私有目标快照指纹一致，见 `production-bus-compatibility.json`。当时各现役后端的 Python ibapi 实际为10.49.2、protobuf5.29.5；运行 Gateway 为旧10.50，独立新安装为10.53。三者分别核验，不把Gateway版本当Python包版本。

服务器正式 Owner 整体比候选分支旧，并非已完成所有新发布合同升级。不会从服务器旧文件整份覆盖候选；也未把本地 Owner 安装到服务器。候选保留已存在的协作排空/Worker写者保护、新 Codex 依赖恢复和本轮1053.1/7.36.2检查；Collector前置SQL识别schema3后不触及退休cycles索引。实际执行发布前须按当前Owner锁登记这些候选，并核对镜像基底仍相同。

## 候选镜像与启用顺序

`prepare_sweep235_candidate.py` 仅构建并登记候选，没有部署入口：保留各角色实际基底，只覆盖本轮相对Bus快照的38个源码文件；所有旧文件先核验属于已审查基线，额外生产漂移必须先合并。相同实际镜像和文件集合复用构建。官方SDK注入后执行依赖一致性、编译、入口导入和文件指纹检查；web使用本轮已验收dist。镜像回执随后追加，不以代码提交冒充完成构建。

收到用户发布通知后：复核当前角色基底/支付任务与交易attempt；协作排空Scheduler及Worker，Bus持续采集并保留原offset；先到齐Worker、读端、delivery和执行器兼容能力，再在同一短切换内启用Collector/Bus新边界和Scheduler新生产者；Gateway实际进程单独切换10.53，恢复登录后执行只读证券能力、报价、WhatIf与新闻/历史验证。只动本轮角色，不停无关采集、初始化或策略服务；不发真实测试订单。

新字段/周期已经写入后，使用兼容版本恢复原身份，不能退回旧producer重放。现有原始成功回执、租约、消费游标和Fact activation/consume仍为恢复依据，不新造第二层交付账本。


## 最终候选回执：READY_AWAITING_USER_RELEASE

应用源码镜像标识 `cb314232fbc7462e64be649b01ce27e9e71e01f9`；后续仅补充准备脚本的manifest版本字段和本记录，38个应用源码文件保持相同指纹。

- 9个角色、6个实际镜像已构建并登记，服务器目录 `/var/lib/doxagent/releases/sweep235-candidate-cb314232fbc7`。Worker/Scheduler/Executor/Delivery共享原相同基底的新镜像；Collector/Bus/API/Projector分别保留各自已发布Bus基底，web保留原nginx基底。
- 所有后端候选执行100包依赖一致性、38文件指纹、编译和Selection/Executor入口导入检查；官方ibapi1053.1/protobuf7.36.2安装完成。
- 最终执行器候选镜像在 `--network none` 下再次通过8条真实官方wire编码及订单/成交/error回调，包含EARLY、SMART+includeEarly、WhatIf、cancel、open/completed、Decimal部分成交、历史行情/新闻/provider列表；没有连接Gateway或发送订单。
- 2026-12-06 22:07 UTC逐角色复核：9个当前组件镜像仍等于构建前基底，全部未接管。正式Owner、Compose当前配置、Runtime业务库及Gateway进程未由本轮候选准备切换。
- 镜像与基底完整SHA、SDK回执见 `artifacts/audits/sweep235_development_20261207/candidate-images.json`。服务器private manifest保留实际Compose参数；不将其中环境配置拷入仓库。
- 后续若Bus继续发布导致角色基底前进，先把新差异合入并重新生成对应薄镜像；不能直接覆盖较新的Bus镜像。当前候选已完成开发与可开展验证；真实券商在线验证及自然周期生产验收在获准发布后补充。

本轮没有需要追加的重要业务决策。按最新指示等待用户通知，尚未发布或启用新周期。


## 后续正式发布已完成

用户后续已授权发布，本文件前述候选等待状态为历史记录。2026-12-07已完成9角色正式发布、Gateway10.53启动修复/登录与在线验收，详见 [生产发布与验收](23h-sweep-production-release-20261207.md)。最终基于实际Bus a1分支，另合入651/05e运维修正；Worker/Scheduler恢复既有已验收W3 Native配对。
