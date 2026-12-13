# KOD 长延时与 CLOSED 归档失败排查及修复方案

2026-12-13 时间统一为 UTC，北京时间加 8 小时。前半部分记录修前状态，末节记录已发布的修复和验收结果。

## 结论

**当前状态**　已恢复 Codex SDK + OpenRouter。官方 Responses 端点的托管 Web Search 未通过兼容性验证，放弃直连。25 秒决策预算、分支故障隔离和 CLOSED 修复保留。

附件 Case 从接收到决策用时 **332.375 秒**。Sol 在第 5.831 秒已返回 NO_TRADE。DeepSeek 经 OpenRouter 的前五次 Job 均收到 HTTP 429，每次由宿主安排 60 秒冷却，第六次返回 NO_TRADE 才满足收尾条件。两支都没有交易方向，最终选 A 的理由归档。**五个冷却窗口合计 300 秒**，占总墙钟的 90.3%。首次冷却与 Sol 末段重叠，不能将全部 300 秒再与各模型耗时相加。

竞速选取、单次提交和无意图归档符合现行规则。限流后允许反复开新一代 Job，且没有独立的竞速时限，与低延时目标冲突。若后到分支给出交易方向，仍可能在数分钟后成为主决策。本案未发生该情况。

最新三条 KOD 失败另有共因。CLOSED 允许 W4 先行 DROP，此时没有 W1，归档 Effect 却要求 W1 存在。相同问题在同批次涉及 **13 个 ticker 的 60 条 Case**，包含 KOD 三条。全量核查及修复范围见文末。

## 样本和证据

附件为 `doxagent-KOD-runtime-cases-20261213T033623Z.json`。通过 DoxAgent 最近列表、生产 Scheduler 容器内只读 SQLite 的 runtime_v2_cases、runtime_v2_turns、runtime_v2_effects、runtime_v2_w3_stages 和 runtime_values 交叉核实。以 12 月 10 日 00:00 起至调查时为近期窗口，KOD 共 12 条，仅附件一条的 route.reason 为 FAST_LANE_DEFAULT_NEW。下表列出附件及之后全部六条，覆盖“另外三条”的两种可能范围。标题均涉及同一份 8-K 或董事离任，文章身份不同，不能据此判定 Bus 违反去重规则。

|Case ID|接收时间|接收至完成/秒|路径与结果|
|---|---|---:|---|
|case_9a91aa6e10a144aa933fc0dbf446574e|12-11 21:16:25.495|332.375|sec_edgar，Fast，双 NO_TRADE，Operations 成功|
|case_de51a41fe39f475882f63570de135653|12-11 21:17:41.535|13.318|ibkr_news，普通实时，W1 两轮、W4 豁免、W3 single NO_TRADE|
|case_1ef40d457d9b4e01bd979e5066f1fe77|12-11 21:27:07.975|8.051|Google News India，普通实时，W1 两轮、W4 DROP，归档成功|
|case_cdbc9212a0f24151953f5fe101410ebe|12-11 21:29:08.885|9.711|Google News UK，同上|
|case_e9932ab828f4437c8ea37b083cddaa8b|12-12 07:00:46.469|176.852|Google News Canada，CLOSED，W4 DROP，归档失败|
|case_c0ceb508259341ef9fc9abd41c2c1b70|12-12 07:00:46.698|176.103|Google News 主站，CLOSED，同上|
|case_47e16953ea3f454b834c47a8f4bb5deb|12-12 07:00:46.900|176.175|Google News Nigeria，CLOSED，同上|

七条按 trade:{case_id} 核查均无直接 trade_intents。当前 Scheduler 开启 Fast，名单含 KOD，来源为 corporate_ir_press_releases、sec_edgar、synoptic_prnewswire、ibkr_broadtape_press。普通 ibkr_news 与 google_news_search_rss 均不在名单内。主案冻结值 fast_race、shadow_only=false、deadline_at=null。跨 ticker 在上述窗口按同一路由标记查询仅另见 ABSI 一条失败，不能由此估计长期 429 发生率。

本地 main 1e6203c8 与调查时 Scheduler 五个模块按 LF 归一化后的 SHA-256 前 12 位相同，fast_execution 71120e896947、fast_lane 0941f3c9aef4、worker_receipts 75c8406746a0、service ca1a2601420b、w3_execution fb60a59cf4aa。历史行为以实际回执为准。

## 主案时间账本

来源发布时间标记 21:16:00，Case 接收 21:16:25.495298，路由 Effect 创建 21:16:25.686889，主阶段与 A/B 登记 21:16:26.135657。前 25.495 秒在 Case 接收之前，缺少首次公开和采集各环节证据，另计。下表为 Worker Job 起止，非纯推理时长。Job ID 只列前 10 位。

|分支与代次|Job|开始|结束|结果|宿主允许重试时间|
|---|---|---|---|---|---|
|B1|26a2db8e81|21:16:26.498|21:16:29.239|429|21:17:29.239|
|A1|9e2be13e18|21:16:26.601|21:16:31.326|NO_TRADE|—|
|B2|88f0d4f995|21:17:29.650|21:17:34.403|429|21:18:34.403|
|B3|f68f7b49ff|21:18:35.745|21:18:40.720|429|21:19:40.720|
|B4|22db14e8c7|21:19:41.702|21:19:45.955|429|21:20:45.955|
|B5|e94e6be8ba|21:20:46.777|21:20:51.570|429|21:21:51.570|
|B6|d7caa700cc|21:21:52.914|21:21:57.768|NO_TRADE|—|
|Luna Operations|73db401180|21:21:58.656|21:22:17.496|成功|—|

主阶段 21:21:57.870689 提交，引用 A1 的 Job，距 B6 结束约 103 ms。主阶段与 A1 不重复计数。Case 完成时间为 21:21:57.870725，Effect 记录 decision_effective_at 为 21:21:57.878122。Operations 于 21:22:17.732984 提交，产生 E14、E15，无 PIN/WATCH 动作。其 18.840 秒 Job 墙钟不在决策等待内。

**共 7 次决策 Job，另有 1 次后置 Job**。W1/W2/W4 实际 turn 为零，NEW 是宿主默认值。B 的最终 ordinal=6，以 receipt_key 和 run_id 按 [请求代次](../src/doxagent/persistent_runtime_v2/worker_receipts.py#L134) 与 [Job ID 算法](../src/doxagent/codex_worker/jobs.py#L181) 回查六份独立 worker_invocations，前五份均为 CODEX_TURN_FAILED、http_status_code=429。不能用 Job 数推断供应商内部请求数或计费次数。供应商链路返回限流已证实，具体是网关、账户额度、并发还是 BaseTen 上游容量，现有回执无法区分。

### 导出数字为何看起来矛盾

|指标|复算与口径|
|---|---|
|331.270176 秒|最早决策 Job 开始至最后完成，跨越五次冷却|
|331 秒“二轮模型耗时”|[读侧指标](../src/doxagent/v2_read/decision_metrics.py#L61) 用最晚成功 model_completed_at 减最早 SDK 开始的整数秒，包含重试间隔|
|18.008724 秒|[SDK 时间戳](../src/doxagent/v2_read/runtime.py#L204) 区间并集，含失败调用。B1 完全落在 A1 内。其余依次为 4.440698、2.612988、2.738598、2.385529、2.663969、3.166942 秒，首项为 A1|
|314.3741 秒|接收到 Effect 生效 332.382824 秒减 SDK 并集 18.008724 秒。包含冷却、准备、调度和提交，不能全部归因于数据库或宿主计算|

331 与 314.3741 覆盖了相同的等待时间。历史标签“长研判耗时”只能说明经过时间长。不能从该标签推断模型持续推理了五分钟。

## 修前根因与设计判断

1. [Worker 回执](../src/doxagent/persistent_runtime_v2/worker_receipts.py#L249) 为限流写入 finished_at + 60s。isolated_provider 隔离全局暂停，仍执行 _rate_wait，抛出 w3_provider_paused。60 秒由本地规则生成，未证明来自上游 Retry-After。错误文案写 Codex，实际失败的是 B。
2. [竞速消费](../src/doxagent/persistent_runtime_v2/fast_execution.py#L171) 保存 A 的 NO_TRADE，遇到可恢复错误先让另一支有机会提交方向，随后在无交易收尾前抛出 retry_error。[Effect 调度](../src/doxagent/persistent_runtime_v2/service.py#L2466) 依 retry_at 重新认领，不消耗常规失败预算。确认失败的 Job 可换 generation，A 已存结果复用。故主 Effect lease_token=6、最终 attempt_count=1、状态 COMPLETED 且 last_error 仍为 rate_limit，三个字段含义不同。没有证据表明 Sol 重跑或写锁卡住五分钟。
3. 首个有效 LONG/SHORT 可在另一支之前原子提交。NO_TRADE 无否决权，两支都没有方向时优先使用 A 的有效结果。两支结束后再交接 Operations。直接改为“谁先返回就采纳谁”会丢掉另一支稍后出现的有效方向。
4. [专用截止线](../src/doxagent/persistent_runtime_v2/trade_output.py#L160) 约束输出，不能终止竞速或禁止下一代调用。通用实时 12 分钟延时检查也不能保证秒级响应。当前没有证据支持承诺发布到发单 20 秒。

### 普通 CLOSED 故障

三案只有 W4 R1 一次且成功，均在 07:00:49.172–49.426 创建 archive_message，07:03:42.696–43.207 终止。每条 attempt_count=3，错误均为 RuntimeInputUnavailable: Routed Runtime Case is unavailable。[CLOSED W4](../src/doxagent/persistent_runtime_v2/service.py#L1037) 在 DROP 时直接路由归档，[Effect 入口](../src/doxagent/persistent_runtime_v2/service.py#L2574) 在分派前统一拒绝 w1_final 为空，导致合法路径无法到达归档处理器。实时对照已有 W1，因此能通过。

12 月 12 日 [07:00, 07:10) 按 Case 创建时间筛选 FAILED、route.reason=w4=DROP、无 W1、archive_message 同错误且失败三次，得 60 条、13 个 ticker。该统计是同症状范围。约 173 秒在归档 Effect 生命周期内，默认两次退避仅 5+10 秒，现存末态不能拆出首次认领、队列排队和各次调度等待，不能把整段归为退避。

## 修复与验收结果

2026-12-13 当前生产批次为 `69a5c629d75c`，已撤销 `62af17f5284c` 中的 HTTP 旁路。上文账本和失败状态保留事故发生时的原值。历史 Case 未重放，不能从本次发布推算 KOD 新延时。

### Fast Lane 的决策边界

|环节|已发布行为|
|---|---|
|接收|沿用 REALTIME、LIGHTWEIGHT、ticker、来源和时效准入。[FastLaneConfig](../src/doxagent/persistent_runtime_v2/fast_lane.py) 从 Case.created_at 起算，默认 25 秒，由 DOXAGENT_FAST_LANE_DECISION_SECONDS 配置。若已配消息发布时效，取两个截止时间的较早者。绝对时间冻结在 fast_lane.deadline_at，换 owner 不重置。|
|并行与失败|Sol 和 DeepSeek 独立执行。[回执](../src/doxagent/persistent_runtime_v2/worker_receipts.py) 按分支复用已有 generation，首发加至多一次额外模型派发。Fast 决策跳过宿主 60 秒冷却、全局暂停及 Worker 的 30/120 秒恢复。传输不明时按原身份查证，允许一次立即恢复，禁止凭断连换付费身份。|
|B 分支|Codex SDK 经 OpenRouter 固定路由至 Baseten Fast。失败重试复用同一 Provider、模型、线程和绝对截止时间。|
|竞速|首个有效 LONG/SHORT 当即提交，NO_TRADE 等另一支至终态或截止。已有方向时禁止新增重试。无方向时选已有 NO_TRADE，双有效时优先 Sol。双支均无有效结果以 fast_no_valid_result 终止，不构造交易或虚假 NO_TRADE。|
|截止与提交|[TradeRace](../src/doxagent/persistent_runtime_v2/fast_race.py) 取消未结束任务，收尾不等待取消完成。派发准入、Worker 和 SDK 发起前均检查预算。[意图写入](../src/doxagent/persistent_runtime_v2/trade_output.py) 与 [W3 输出事务](../src/doxagent/persistent_runtime_v2/w3_execution.py) 在写入及事务末端复核，跨线回滚。迟到方向不可赢得竞速。|
|后续|维持 Sol Thread 交接 Operations 的规则，B 的已知终态复用 ACK 释放。普通 Runtime、Operations 的模型策略、已有合法意图的交付及订单管理不受 25 秒预算约束。|

**25 秒约束新决策和交易意图**。它不保证 25 秒内完成数据库收尾、Operations、订单成交或远端取消。以主案为例，新规则下接收时间对应的预算终点为 12-11 21:16:50.495298 UTC。若只有 A 的 NO_TRADE 有效，B 最多再派发一代，失败时即可收尾，最迟到截止时停止等 B。若没有方向，不产生交易意图。

### Baseten Provider 兼容性与取舍

**决定保留 Codex SDK + OpenRouter，放弃 Baseten 官方直连。** 上一版在 Worker 内直接发起 Chat Completions，跳过 SDK turn，使 DeepSeek 无法使用原有 Web Search。一次简单对话成功只能说明模型可用，不能证明工具和线程契约兼容。已撤掉该实现。

#### 原有调用路径

1. [Fast 分支配置](../src/doxagent/persistent_runtime_v2/fast_lane.py) 为 B 固定 DeepSeek V4.1 Flash 1017、high、dox_openrouter_fast 和 fast_deepseek 库存组。保留独立模板、READY 认领及 Case Thread。B 的工具权限沿用原设计，开放 Web Search，不打开内部 Research MCP。
2. [W3](../src/doxagent/persistent_runtime_v2/w3.py) 物化输入，交由 [ReceiptWorker](../src/doxagent/persistent_runtime_v2/worker_receipts.py) 冻结身份和预算。[Worker](../src/doxagent/codex_worker/jobs.py) 统一进入 runtime.start 和 handle.run。模型响应仍走原校验、阶段入库、意图事务与 ACK。
3. [SDK 配置](../src/doxagent/codex_worker/sdk_runtime.py) 使用 Responses、live 搜索，OpenRouter 请求及流重试均为 0。[原生传输补丁](../deploy/codex-patches/fast-lane-openrouter-0.172.0.patch) 按 Provider 名称匹配，限定 baseten/fast、关闭上游自动 fallback，并把搜索工具映射为 openrouter:web_search。单改 URL 会携带 OpenRouter 专属字段，换 Provider 名称则必须由官方端点原生承担 SDK 工具语义。
4. 现有 B 分支在 429 等可恢复终态下，按原模型、Provider 和线程立即重试一次，仅更新派发身份。OpenRouter 的零内部重试配置允许宿主处理带 exceeded retry limit 的 429。Sol 已报告耗尽内部重试时不再追加。两次上限统计每分支决策 Job，不代表所有供应商内部网络请求次数。

#### 官方接口核查

[Baseten 发布说明](https://www.baseten.co/resources/changelog/responses-api-format-generally-available/) 确认有 Responses 支持。[官方接口文档](https://docs.baseten.co/reference/inference-api/responses) 说明了流式输出、函数工具及调用方执行函数的过程。仅凭这些能力无法确认托管搜索。

使用同一官方模型 `deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast`、high，通过官方 /v1/responses 发起 3 次合成协议探测。未发送生产 Case、提示词资产或交易数据，未调用真实 Codex SDK。

|只提供 web_search 工具，启用外部访问|实测|
|---|---|
|默认工具选择，要求搜索 Baseten 首页标题|HTTP 200 SSE，仅观察到 message 完成，无 web_search_call|
|明确指定 tool_choice 对象为 web_search|HTTP 400，ToolChoiceParam 反序列化失败|
|tool_choice 为 required，要求搜索且无工具时回答 NO_TOOL|HTTP 200 SSE，响应回显工具声明，但只有 message，输出 NO_TOOL，无搜索调用或引用|

当前端点在指定模型和请求组合下未满足托管搜索要求。该结论限于本次契约，不推断其他模型或服务永远不支持搜索。若以后官方原生支持，最小方案是给 SDK 增加独立 Provider 配置，官方请求不套用 OpenRouter 专用补丁，并验证原 Thread、READY 与工具可跨 Provider 延续，再考虑把唯一一次额外派发用于 OpenRouter。目前没有新增 Provider、搜索代理、协议转换或跨供应商重试。

### CLOSED 与历史修复

[Effect 入口](../src/doxagent/persistent_runtime_v2/service.py) 仅在 CLOSED、LIGHTWEIGHT、closed235、W4 成功且 DROP、ARCHIVE 路由、原因 w4=DROP 且唯一副作用为 archive_message 时允许缺 W1。保留 invalid_admissions 和其他路径既有校验。

全量保留记录命中 **23 个 ticker、292 条**，12 月 12 日 175 条、13 日 117 条。前述 60 条为 10 分钟子集。逐条检查错误原文、失败三次、唯一 Effect、未归档、无交易记录和意图、无无效准入标记。生产容器备份为 `/data/runtime/acceptance/kod-20261213/20261213T143345.json`，含修前 Case 和 Effect 原始记录，限制访问。

每条单独短事务，按原 payload 和 FAILED 状态比对后用 ArchiveRecord 与仓库 save_archive_in_transaction 插入唯一归档。Effect 改为 COMPLETED，清除错误及租期，保留尝试次数。Case 改为 COMPLETED / OK，保留原完成时间、W4 结果及冻结输入。未补 W1、重放消息、重新研判或派发交易。写后业务库核对 292/292，原筛选剩余 0。读库 object_current 的 case 投影 292/292 为 COMPLETED / OK，含 KOD 三条。原 Fast 主案保持不变。

### 纠偏发布与验收

- **批次 69a5c629d75c**。在上轮发布前的清洁镜像上重建，保留线上 settings.py 差异。Worker 为 `e892428f7a54`，Scheduler 为 `3eb420ee464b`。走 storage_release 空闲切换，两个镜像校验均通过。当前实现位于本地工作区，未提交 Git。
- 删除独立 HTTP 模块、请求标记、Worker 特殊分支、供应商切换逻辑和专用测试。恢复请求 schema 与子进程环境逻辑。确认无旧字段的在途请求，运行镜像不含旁路模块。移除生产直连密钥、两批相关私有发布材料中的密钥值和旧构建暂存代码。错误版本不再是回退目标。历史镜像由现有资源回收机制管理，未清空 Docker 缓存。未操作供应商账户内的密钥。
- **分组离线回归去重后 221 项通过**。包括 SDK 替身下 Provider、工具及零重试配置，Worker 开始与超时拒绝、同线程快速重试、已提交后拒绝重试、迟到结果、跨线事务回滚、双支竞速、ACK、Operations、CLOSED 和普通模式。见 [SDK 测试](../tests/test_fast_lane.py)、[截止及重试测试](../tests/test_fast_lane_deadline.py)、[交易测试](../tests/test_fast_lane_live.py)、[CLOSED 测试](../tests/test_closed_runtime_235.py)。
- 另排除上轮在修改前 1e6203c8 已复现的 test_light_o2_maintenance_reuses_receipt_and_never_dispatches_o3。空候选且无到期审核时返回 noop，旧断言要求 revision_id。本轮未更改维护业务和该断言。
- **生产检查**。Worker 健康，Scheduler 心跳更新，无准入降级，两者重启计数均为 0。READY 普通 6、fast_sol 1、fast_deepseek 1。实际 B 槽位的 Provider 为 dox_openrouter_fast，模型为 deepseek/deepseek-v4.1-flash-1017。原生 OpenRouter 能力和凭据存在，直连凭据不存在。KOD 原配置启用且 shadow_only=false，冻结预算 25 秒，未改变执行权限。检查时无排队或运行中的 Job，待 ACK 为 0。
- 重新只读核查历史记录，业务库 292/292、读库 292/292 均完成，原错误筛选为 0。未再次修数、重放消息或提交交易。发布后验收窗口未见新 Fast Case，不能据此推断自然流量延时、长期资源占用或实际搜索成功率。后续核对首批自然样本的调用代次、搜索事件、意图唯一性、截止及 READY 恢复。
- **回退**。现有回退指针指向上轮改动前的匹配镜像 67bb518e7e05 和 ead9f756328f。该基线缺少新的时间保护及 CLOSED 例外，若必须回退，应先停止 Fast 新准入、核对在途意图，保持正常订单管理，通过原空闲切换机制成对回退，恢复准入前重新确认。勿回切已撤销批次 62af17f5284c。历史归档独立保留。
