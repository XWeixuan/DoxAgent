# 消息总线与消息源精益优化：生产发布与验收

状态：业务代码已发布，存量逻辑迁移完成；Bus 物理压缩及最终版本同步仍在收尾，本文尚非最终完成回执。

依据：[批准方案](message-bus-source-global-lean-execution-plan-20261207.md)；[开发交接](message-bus-source-lean-development-handoff-20261207.md)。证据目录：`artifacts/production/message_bus_lean_20261207/`。

## 发布范围与并行项目

本次从 `origin/main f3ab31f1f` 建立独立工作树 `C:/DoxAgentLeanRelease20261207`，只纳入开发交付清单及生产验收发现的必要修正。原工作区 W3 修改、历史文件删除及未跟踪材料保留，未把尚未验收的 Sweep 分支作为发布来源。

按实际依赖先装兼容结构，更新 Supervisor、Site、API、Projector、Initialization、Control，再封口旧 Bus/BODY/Collector，完成存量交接，恢复新生产者。Scheduler 在受控全量观察时协作退出，交易保护执行器保留运行，观察消息留在 Bus；观察后以 revision 14 恢复临时开关 DISABLED（Collector 已应用），并恢复 Scheduler 原 `unless-stopped` 策略。后续并行 23h 项目已按其授权解除旧采集日历门禁；DISABLED 仅表示本轮临时控制未残留，不表示全部来源停止。

消息模块业务版本先后为 `c6d8e3a5a954`、`08156d02cddb`、`7031adc06243`；后续经用户另一任务明确授权，与 23 小时项目协调交出窗口。该项目从真实生产镜像薄覆盖，应用版本 `d3800056da180ef1652357fbb41156d20202ca69`，保留本次已发布功能及最新 ACHR 目录。本任务接手后不再覆盖其代码，也不把不同基底的性能窗口混作严格对照。当前 Bus 的 70 个交付源文件与已合并基底核对：68 个一致；2 个差异为显式迁移/物理维护工具，最新修正通过只读挂载在一次性容器执行，不作为常驻消息逻辑运行。另核对 BODY 9 个、Collector 11 个、Site 19 个关键执行文件，均与该合并基底一致。并行版本的 config.py 调整属于该项目授权的采集日历口径，本轮未反向覆盖。

## 存量数据与历史退出

| 项目 | 实际结果 |
|---|---|
| 历史正文补全 | 退役 4,259 项 capability/recheck 义务；未删除正常首任务或实质内容更新义务 |
| 旧失败 Spool | 退出 2 份已被后续结果落定的遗留包，未覆盖当前结果或二次发布 |
| Collector | schema 3 生效；封口最终未 ACK 输入为 0；物理游标、逻辑成员、first_seen、输入去重等按原信息交接 |
| 旧冻结分发 | 原孤立 L2_WAIT 按原 Source/Binding/词表续接，最终 NOT_RELEVANT；实际义务排空后完成 Legacy 退出标志 |
| 紧凑分发 | 74,101 篇文章范围内转换 606,551 个目标，游标到达末尾；正式 refs、活动 claim 与原文章×Ticker 身份保留 |
| Read 负投影 | 599,649 个旧负头全部退出；已有 View/Pin 的 preimage 依原 MVCC/GC 边界保留 |
| Acquisition 物理回收 | 19,956,916,224 → 23,162,880 字节；复制、校验及交接约 1.912 秒，根盘可用空间约 18 → 37 GiB |
| Bus 物理回收 | 首次标准复制在 quick_check 超过 300 秒预算，目标未激活，原库未替换，服务已恢复；待独立窗口复验 |

Acquisition 按方案 §10.2 冻结全部实际句柄后只复制 schema 3 必要活表，分块读取、逐表核对完整行及 rowid 摘要，保留原输入、目标、时钟、缓存、统计和 `user_version`。旧证明不进入新文件，避免数百万次删除放大。文件交接复用原阶段回执及异常恢复，不引入在线影子库、脏键队列或新 Writer。

物理工具已补齐原 journal_mode 保留。SQLite 新文件默认 DELETE 的差异已通过实际引擎探针确认；Acquisition 在冻结窗口恢复 WAL，Bus 原库始终保持 WAL。修正工具在生产相同 SQLite 3.40.1 的临时库完整复制、WAL 保持及行内容核验通过。

## 正确性与真实业务证据

源定义、Binding、Ticker 监测状态、监测词四组全量小配置集合的行数及指纹与发布前完全一致。本轮没有更改订阅范围、轮询间隔、浏览器身份/配比、源级 FULL 门禁、布尔相关性、Runtime 材料协议或交易权限。

首个正常新稿样本含 5 篇真实文章：4 篇 FULL/SHORT_FULL，1 篇 The Information UNAVAILABLE，后者仍遵守原来源 FULL 门禁。实取正文长度为 779、3,217、13,805、10,428 字符，未见明显 Challenge 文案；3 个合法分发已发布，代表路径从首次发现到可消费约 7–8 秒。该首批样本未见 B/T 终结，未确认输入为 0。该小样本不代表全部来源或交易日高峰成功率。

后续两小时有界样本扩展到 14 个来源、50 篇新文章，未发生 128 篇截断：33 篇 FULL/SHORT_FULL、16 篇 UNAVAILABLE，1 篇仍在首次流程。对应目标为 37 PUBLISHED、362 IRRELEVANT、314 NO_PUBLIC_BODY、21 WAIT_BODY，采集未 ACK 仍为 0。最后一篇 Bloomberg 在原 first_task_at 后约 179 秒结束为 UNAVAILABLE/site_recovery_pending，累计实际执行约 6.1 秒；其间等待能力未刷新任务总期限，结束后未追加历史补全。FT/Bloomberg/The Information 的访问或认证失败单列为来源边界，不能从这组样本声称全站正文成功率已通过。

BODY 仍采用 B=90 秒累计执行、Tmax=180 秒原任务墙钟，不因重领/重启续期；预算、备用路线、取消、成功 Spool、冻结恢复、目标身份及复杂正则等开发回归与生产修正回归分别保留 Junit。跨进程硬退出未确认的毫秒级执行量仍按开发交接列明的边界处理，不声称精确执行账本。

配置读故障不撤回最后合法采集配置；明确暂停/撤权、本地到期及正式发布 fence 保留。旧镜像兼容性探针实际拒绝 4 个迁移前 Collector/Bus/Site/Supervisor 镜像，当前对应 4 个镜像通过。发布及自动回退复用既有数据标志核验能力，不在消息热路径追加探针。

隔离回查以原 Runtime rowid 锚点为起点，有界读取后续全部 32 个 Case、51 个任务，均未截断。隔离阶段无新增 Case；恢复后才出现新任务（首批 updated_at 为 22:17:12Z），首个新 Case created_at 为 23:27:10Z。不能仅凭 Read consumer lease 推断 Runtime 隔离。后续 W3 配套恢复及自然 Case 验收由并行任务负责。

X 按已明确授权做过必要的受控断开及原配置恢复，生产状态确认 CONNECTED、HTTP 200、同账号集合。旧版本无断线回补，维护窗口不宣称零漏稿。HTTP/分页类来源保留原 checkpoint 与 Adapter 恢复合同，未采用全局“一次补完”。

## 性能证据及限制

同范围临时全量采集的发布前两个约 15 秒 cgroup 窗口：Bus CPU 95.38%/111.17%，Collector 写入 6.235/7.768 MiB/s。首次新路径窗口：Bus CPU 2.00%，Collector 写入 0.431 MiB/s、CPU 77.43%。这是短窗方向性证据；Collector CPU 尚未表现同量级下降，必要的 HTTP/解析/浏览器成本仍在。

早期 Site 60.20% CPU 窗口发生在维护 SQL 缺陷修正前，不作为最终 Site 性能验收依据。其后运行已修正版本；跨并行 23 小时切换的窗口须标注版本、实际 scope 和工作量，不能把 Source 扩展、冷启动、恢复工作或主动管理请求的成本归给常驻优化。

新基底 d380 的后续 15 秒窗口：Bus 2.28% CPU/174.6 MiB、Collector 85.46%/598.7 MiB/0.415 MiB/s 写入、BODY 6.31%/239.8 MiB；Site 158.92%/4,595.9 MiB，Chrome 157.19%/7,528.3 MiB，Projector 4.80%/101.7 MiB。同镜像的第二个 15 秒窗口为 Bus 6.61%、Collector 87.15%/607.4 MiB/0.982 MiB/s、BODY 0.55%、Site 124.49%/4,989.4 MiB、Chrome 104.37%/7,445.4 MiB、Projector 3.82%。这两个窗口证明 Bus 固定成本及采集写入下降方向持续存在，但未证明 Collector CPU 或 Site/Chrome 内存下降；不以这次专项中明确保留的 Worker/Driver、身份数量和网站策略作额外改造。

## 生产验收发现并修正

- 完全退役的共享成员可能保留不同代次游标：逐成员保留原恢复种子，活动共享冲突仍拒绝猜测合并。
- 原目标转换会通过状态索引全量分组：改为主键有界推进，整批提交后保存单一进度，避免反复扫描。
- 已落定文章的旧失败 Spool 会触发失效 claim：退出已被后续结果覆盖的包，保留仍在途成功包耐久提交。
- 显式兼容安装补齐配置 revision DDL，重复执行回执报告真实后端状态。
- Site Recovery 标识实际在 JSON：改用 identity 主键及 JSON recovery_id 核实，维护循环已恢复；真实 Registry DDL、恢复及生命周期组合 63 项通过。
- 旧 Collector 索引维护只在旧表存在时执行；迁移后不允许不兼容旧二进制前进或自动回退。
- 新文件保留原 journal_mode，并记录复制/中止实际耗时；7 项物理维护回归及生产引擎小库验证通过。
- 发布兼容性核验只选准确的生产容器名，避免其他 Compose 项目同名 service 标签干扰。最新去重开发/生产修正回归为 469 通过、1 项 Windows 平台跳过、0 失败；最后一次迁移与 Owner 组合 114 项通过。

## 当前边界与待收口

最新 Site 有界检查无逾期未退出临时现场，2 个现存 Challenge 均在原 24 小时期限内；旧 CHALLENGE/LOGIN/RECOVERY 已退出活动管理。最近 10 分钟 Bus/Collector/BODY 未见 Traceback、锁错误或缺列错误。Site 的异常尾部为 Barrons feed HTTP 403，部分路由失败、其他路由仍正常取回；不能以服务 healthy 或无维护 SQL 错误冒称全部站点访问正常。原列表请求及来源策略未在本轮更改，此类上游访问失败单列观察，不扩大为订阅/频率治理。

原 IBKR 数据源不可用已在切换前状态证实；Gateway 升级和人工认证由并行项目处理。Corporate IR 等既有来源失败不冒认为优化成功，也不借本轮改变频率或故障策略。Scheduler 原有 30 项未补偿维护失败在基线已存在，不把成功 tick 解释为全系统零故障。

Read 现有较大历史及有效 Pin 不强制删除；是否物理重写依据逻辑 GC 后可返还空间与维护影响，不能为少量空页重写整个约 30 GB 文件。Read 后续普通 GC 已释放约 4.8% 页（约 1.43 GB），空页可复用；在尚有约 37 GiB 可用空间时，不为此追加一次约 30 GB 全文件重写。Bus 剩余物理退出、最终只读稳定样本、并行发布后的版本核对、main/origin 同步及最终回执仍待完成。
