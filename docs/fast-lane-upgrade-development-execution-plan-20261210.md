# Fast Lane 升级开发执行方案

日期：2026-12-10（北京时间）。状态：正式开发设计，待实施。本轮只编写本方案，未修改代码、配置或交易行为，未执行真实模型调用。

## 1. 方案结论与冻结范围

在现有 LIGHTWEIGHT Runtime 中增加一条明确的 Fast Lane 分支：**Ticker 白名单与来源名单命中 → 构造合成 W1 NEW → 跳过 W4/W1 → 复用 W3 输入准备 → Sol、DeepSeek 独立热线程并行 Trade → 首个有效 LONG/SHORT 原子输出 → 两支均完成后由 Sol Thread 执行一次 Operations**。

不新建 Runtime、Worker 服务、仲裁服务或事件级去重。沿用现有 Case、Effect、W3 主阶段与 A/B 分支阶段、Worker Job/receipt、一次性交易输出和 READY 补货。普通路径的来源豁免、模型路由和工作流保持现状。新版功能默认关闭，只在隔离测试实例开启。

三个需要在开发前明确的技术事实：

1. **READY target=6 是 Worker 全局共享库存，不是每 Ticker 6 个。** 当前公共准备 profile 统一为 Sol；`W3ReadySlots._fill()` 还按 active target 的最大值限制公共库存总数。目标改为普通库存6、Fast Sol1、Fast DeepSeek1，两个专属位不参与普通认领。不是把普通6拆成4+2，也不是每个白名单 Ticker 各建2个。
2. **禁用 DeepSeek Research MCP 会移除其读取内部 D1/D2 的能力。** 本方案按最新业务决策执行：DeepSeek 使用既有消息、W1合成结果、现有内联 PIN/recent_trade 等及 Web Search；不把 D1/D2 改为全文注入，不做预就绪上下文。Sol 仍保留完整现有研究入口。两支共享业务判断标准，但工具和可取背景不同，质量对照必须据此解释。
3. **最多15次真实模型请求不能证明长期稳定性或可靠的真实模型 P95/P99。** 用确定性测试充分验证赛马/恢复/隔离，用不超过15次实际请求完成模型兼容性、真实 Web 和少量业务样本验收；输出所有实测值及缺口，不以这15次承诺长期稳定或20秒实际下单达标。

这些事实不改变用户冻结方向，但禁止将“相同完整研究能力”“零并行开销”或“统计上已稳定”写成未经证明的结果。

### 1.1 本轮开发包含和排除

| 包含 | 排除 |
|---|---|
| LIGHTWEIGHT 的资格、可选秒级截止线、直接W3 | FULL适配、W2新路径、新消息源开发 |
| DeepSeek独立Root、显式能力profile、Web Search | Research MCP、D1全文预装、新Harness框架 |
| 异构竞速、两支完整运行、Sol负责Operations | 取消败支、节省额度的动态策略、模型回退链 |
| 普通6+专属1+1，复用现有Capsule/补货 | 新Worker服务、每Ticker池、额外通用warm库存 |
| 有依据的原生正文短路径与W3交接精简 | 整体改写Bus、取消耐久性、以抢占普通资源换速度 |
| 真实消息、真实模型、隔离意图输出测试 | 生产上线、生产开关变更、Delivery/Executor接入及真实/纸面下单 |

新版Fast Lane仅REALTIME、LIGHTWEIGHT启用；CLOSED无条件沿用原工作流。本轮实时性能验收以 REALTIME 隔离意图为终点，不改 CLOSED Selection。

## 2. 当前代码基线与实施入口

本次复核桌面工作区 HEAD 为 `934a378ac31d6758ab4ef95ffd881f02c56b56dc`，分支main。追踪引用显示落后origin/main 5个提交，未fetch或同步。工作区已有大量资料删除/新增，且回测目录有5个源码文件的既有修改；实施前需基于实际合并后的代码重核接口，不能覆盖这些变化。本方案不把本地默认值当作已读取的生产配置。

引用依据：

- [前置代码勘察](C:/Users/WEIXUANXIE/Desktop/DoxAgent/docs/fast-lane-upgrade-code-survey-and-feasibility-20261210.md)。最新业务决策优先于其中的备选建议，特别是合成NEW、独立DeepSeek Root、禁用Research、保留败支和专属READY。
- [DeepSeek Harness兼容性排查](C:/Users/WEIXUANXIE/Desktop/DoxAgent/docs/w3-deepseek-harness-compatibility-investigation-20261209.md)。身份不一致及工具提示冲突仍须解决；文中旧“最终12条无效”已被后续[补测验收](C:/Users/WEIXUANXIE/Desktop/DoxAgent/eval/w3_backtest/reports/deepseek_ambient_high_main62_20261209/retry12_acceptance.json)替代，不能继续引用为最终有效数。
- [IVA全链路延时审计](C:/Users/WEIXUANXIE/Desktop/DoxAgent/docs/iva-fast-lane-latency-mechanism-audit-20261209.md)、[时间账本](C:/Users/WEIXUANXIE/Desktop/DoxAgent/eval/iva_latency_audit_20261209/ledger.json)。A/B提供方时间标记→回调约12.76/13.05秒；W1两轮约8.24/8.32秒；A回调后Bus约0.76秒。不是全部由Runtime事务造成。
- [历史双任务发布](w3_v6_dual_main_release_20261116.md)、[预热历史勘察](../dev_plan/workflow_v2/runtime_latency_warm_fork_and_fact_business_audit_20261117.md)。使用当前源码判断哪些机制仍在，不沿用旧库存数字。

核心现状与需要修改的位置：

| 代码 | 当前行为 | 本次变更 |
|---|---|---|
| `settings.py`、`persistent_runtime_v2/factory.py` | 现有W3来源快单名单 | 新资格配置独立接入，不复用/改写旧名单 |
| `service.execute_message/_resume_hot/_resume_lightweight` | LIGHTWEIGHT仍跑W1；部分任务先执行W4阶段 | 首次冻结专线资格，直达W3并兼容W4阶段入口/重入 |
| `w3_models.py`、`w3_consensus.freeze_mode` | 单case profile；来源快单强制single；准备固定Sol | Fast显式A/B profile、fast_race；保留旧冻结模式 |
| `w3_execution.py`、`w3.py` | gather等两支；主阶段提交默认排Operations | 逐支完成续接、赢家立即提交、尾支收尾后排Operations |
| `w3_threads.register_trade_bundle/commit_stage` | A/B共用Template；主提交可能释放非代表Job | 异构Template登记；race不按赢家提前释放Sol/败支 |
| `sdk_runtime.py`、`w3_harness.py`、Native补丁 | W3 Research配置及Lean工具说明，OpenAI能力路径 | DeepSeek明确profile、无Research/无无用Code Mode、可用Web |
| `w3_ready.py`、`thread_lifecycle.py`、`capsules.py` | 全局scope，配置互相退休；Research在部分准备路径硬编码true | 三组库存、权限贯穿Root/Fork/Resume、沿原生命周期补货 |
| `message_bus_v2/live_repository.py`、`live.py`、`content_enrichment/native.py` | 原生正文仍进通用BODY流水线 | 复用原生校验的已完成正文短路径，不绕开发布去重 |
| `trade_output.py` | Case一次性输出及原有过期规则 | 专线提交时截止线，不接执行器 |

下文代码路径均以`src/doxagent/`为共同前缀，`tests/`、`deploy/`、`scripts/`除外。拟新增名称是开发约定，不代表当前已有API。

## 3. 配置、准入与直接W3

### 3.1 最小配置面

新增一个小模块`persistent_runtime_v2/fast_lane.py`，承载配置归一化、资格判断、合成NEW及截止线判断；不建设规则引擎。由factory在启动时注入，不逐Case重新读env/DB。

| 配置 | 默认值 | 语义 |
|---|---|---|
| `DOXAGENT_FAST_LANE_ENABLED` | false | 新专线总开关；普通旧source_fast不受它控制 |
| `DOXAGENT_FAST_LANE_TICKERS` | 空 | 逗号分隔，trim/大写，精确命中 |
| `DOXAGENT_FAST_LANE_SOURCE_IDS` | 空 | 精确source_id集合；隔离测试按实际来源填入 |
| `DOXAGENT_FAST_LANE_MAX_AGE_SECONDS` | None | 正数启用，从消息的既有published_at计算；不填即关闭 |

隔离配置可列入`corporate_ir_press_releases`、`sec_edgar`及现有`businesswire_massive/prnewswire_massive/globenewswire_massive/access_newswire_massive/tmx_newsfile_massive`。这些源是否启用、生产/测试模式及ticker绑定继续由原Bus配置管理；本轮不安装、不启用、不改造来源，也不改变行业相关性/主体匹配。后续PR专用源注册后直接填source_id即可，无需在代码加硬名单。不要把通用`ibkr_news`默认当企业PR。

资格函数只计算：`enabled && REALTIME && LIGHTWEIGHT && ticker in tickers && source_id in source_ids`。来源已通过的正文、相关性、去重和准入结果直接复用，不再加一个模型/事件门禁。普通W4来源豁免表`EXEMPT_SOURCES`及`DOXAGENT_W3_FAST_SOURCE_IDS`保持原值和原解释。

### 3.2 冻结与重入

在`execute_message()`取得现有轻量activation/D1身份之后、任何W1上下文刷新之前确定资格。在Case首次准入保存中复用`frozen_inputs`保存一个`fast_lane`小对象，含启用标记、绝对截止时间（可空）、A/B执行profile；`w3_trade_mode='fast_race'`。无需保存整张名单、副本配置版本、额外审计表或第二份Case状态。

旧Case没有该字段时继续原路径，即使当前配置已开启；已冻结Fast Case在恢复中仍使用原profile/deadline。不要通过Sol模型名推断资格，也不要修改历史single/dual_consensus。profile冻结入口的Fast判定优先于旧`source_fast→single`规则，避免`freeze_mode()`把新赛马覆盖成single。

### 3.3 合成W1并直接路由

采用用户批准的低改动方式，复用`W1NoveltyResult`：

```json
{
  "result": "NEW",
  "confidence": "normal",
  "reference_ids": [],
  "fact_attributions": null,
  "reason": "FAST_LANE_TRUSTED_SOURCE_DEFAULT_NEW：实时可信消息源准入，宿主默认视为新消息；未调用W1。是否形成Surprise及当前交易时效由W3独立判断。"
}
```

实际字段名为`reason`。不生成伪造的W1模型turn/usage/response_id；`w1_round1`可保持空。W4使用现有SKIPPED_SOURCE表示法，reason/已有exemption字段说明是Fast准入所致，不往普通豁免表添加来源。模型收到的NEW只代表宿主默认，不保证市场首次披露或必然可交易。

设置现有`RuntimeRouteDecision`为W3，副作用仅`ROUTE_TO_W3`，沿`save_case_with_effects`保存并调用现有`_wake_effects()`。不生成W1 R3/EMIT_DELTA任务；后续事实/PIN更新由原W3 Operations承担。跳过`_refresh_closed_w1_context`、daily index/Provisional正文解码等只为W1准备的工作；保留W3需要的activation、D1版本身份、既有PIN/recent_trade及控制状态。

必须覆盖两个入口而不是只在`_resume_lightweight()`前加return：

- 新Case的正常ALL入口，以及恢复已存在RUNNING Fast Case的`_resume_hot`入口，都转同一个小函数。
- coordinator的LIGHTWEIGHT CASE任务可能从`phase='W4'`进入。命中Fast后一次完成路由和CASE任务，禁止再`advance_case(...,'W1')`；沿原任务结束逻辑处理，不新加Fast任务类型。

不得为了直达绕过原Inbox/Case幂等、暂停/移除控制、发布版本pin和Task/Effect租约。它们复用即可，不增加额外检查轮次。

### 3.4 截止线的确切合同

计算一次`deadline_at = source.published_at + max_age`，默认None。沿用现有`publication_time_basis`解释这个时间；UNKNOWN_FIRST_SEEN只能视为首见年龄，报告中不能写成独立首次公开年龄。不额外访问网站确定首发，不新增时间校验服务，不因未知basis默认拦截。

在首次LONG/SHORT的**意图提交事务内**比较journal当前UTC与冻结deadline，`now >= deadline`即以专属disposition如`FAST_LANE_EXPIRED`保存分析结果，不产生READY影子意图。两支继续完整完成，赢家方向不改成NO_TRADE。已到期才收到两支结果时，同样保留第一份有效交易分析，不能让第二份重新延长窗口。

不要把交易截止线传成Worker任务deadline或Research manifest生命周期：前者会取消模型/败支，后者会让Sol资料过期，均不符合两模型完整运行的决策。Worker超时沿用现有有界任务超时。已有12分钟、语义日和CLOSED候选规则继续应用；本轮不添加最终发单检查，留待执行接入阶段。

## 4. 模型与Harness：独立DeepSeek Root、共享现有宿主实现

### 4.1 执行profile

固定A=Sol，B=DeepSeek，避免赢家/Operations映射分散到多个函数：

| 项目 | A：Sol | B：DeepSeek |
|---|---|---|
| 模型 | `gpt-6.2-sol` | `deepseek/deepseek-v4.1-flash-1017` |
| provider | 现有OpenAI路径 | 新注册的OpenRouter provider，固定`baseten/fast` |
| effort | high | high，沿IVA成功样本，不引入max对照 |
| Trade服务档位 | fast | 不传OpenAI fast/service_tier参数；快路由由BaseTen选择 |
| Root | 可复用现有Sol公共Root及相同业务资产 | 独立DeepSeek Root；真实模型/provider与Fork/Trade一致 |
| Research MCP | 保持现有 | Root/Fork/Resume/Trade全部禁用 |
| Web Search | 保持live | 必须有真实可执行搜索能力 |
| Operations | Luna/max/default，继续自己的Thread | 永不执行 |

Operations由Sol分支Thread承接，沿用现有GPT 6 Luna/max/default模型与编排；DeepSeek不执行Operations。DeepSeek使用四字段W3交易契约和相同业务判断标准。

### 4.2 SDK宿主与Provider接入

首选方案：沿现有`OpenAICodexRuntime`、`AsyncCodex`、Native app-server和Capsule子进程启动路径，注册一个命名OpenRouter provider；Thread开始/Fork时显式传`model_provider`。**禁止像旧实验那样把Root声明成Sol、再全局重写HTTP模型。** 也不在运行中修改共享`_client/_config`切换provider。

现有Capsule本来就是“一物理Capsule、一SDK Client、一resident Thread”。新增两份专属READY会自然拥有各自Client，这是复用现有宿主实现，不是新建DeepSeek Worker服务。优先不增加另一层Client工厂或额外常驻转发器。只有确认provider认证/能力配置无法按Thread隔离时，才在**同一现有DeepSeek Capsule内**使用独立启动配置；不多起服务，不把普通Capsule改成全局OpenRouter。

实施顺序：

1. 以SDK 0.172.0和`deploy/codex-patches/Dockerfile`固定的Native upstream `3d86e43b075adeba2193ec5c22ac92f55afd82e6`为基线。先用本地假endpoint检查Root/Fork/Turn的出站请求，不调用真实模型。
2. 通过`CodexConfig.config_overrides`/现有Native配置注册provider，使用OpenRouter Responses endpoint及env key认证，配置里不写密钥。验证当前Native provider配置能否附加provider路由体；不能时只在该provider的Responses请求组装处补一个小范围适配，不建HTTP转发服务。
3. 请求固定`provider.only=['baseten/fast']`、`allow_fallbacks=false`，去除该provider不支持的OpenAI专属参数。`service_tier='fast'`不得流入DeepSeek；provider.only与真实模型名进入正常现有请求记录即可，不另建路由日志。
4. 使用BaseTen实际支持的输出能力：旧实验不支持强制structured-output时，将相同四字段schema放在指令，宿主仍用原解析器校验。不要无条件宣称BaseTen不支持，也不要仅因模型目录写支持就强行发送；用假endpoint合同和首轮真实请求确认，一次确定后固定，不做每Case探测/降级链。
5. SSE结束、tool调用及最后结构化文本沿Native/SDK原有处理，不伪造completed或把reasoning当最终结果。保留已有paid receipt和错误处理即可，不长期复制全部原始SSE。

### 4.3 明确的Native能力profile

拟新增一个仅DeepSeek Fast Lane使用的能力标识，如`w3-deepseek-web-v1`，沿现有`w3_harness_profile`传递。它是现有Harness的模型兼容profile，不是新框架。

该profile必须在模型能力元数据选择、工具规划和指令构造处保持一致：真实DeepSeek模型ID、文本输入、明确reasoning/输出能力、直接Web工具模式；不回退到通用编码助手指令，不继承Sol模型身份，不暴露Research、Shell、文件读取、agent、工具发现或不可调用的exec/wait说明。若Code Mode只是包装Web且没有实际作用，直接关闭；若固定版本的Web确需现有Code Mode调度才能运行，则仅保留真实可调用的Web和最小说明，不能留虚假的ALL_TOOLS/Research示例。

Native只在此profile下改变能力选择和model-switch指令，普通Lean v1/v2与GPT工具规划逐字保持。扩展`schema.py`允许profile、`w3_harness.require_native()`的manifest能力检查，并在`deploy/codex-patches/`新增小补丁，复用现有构建/配对companion流程；不升级SDK大版本，不把未知config静默忽略当成功。

Root、READY Fork、恢复Resume、Trade都显式传相同profile。当前`w3_ready.build()`和准备后的`prepare_resume()`硬编码`research_assets_mcp_enabled=True`，`thread_lifecycle`又从profile恢复此值：这三处必须统一读取分支能力，不能只改正式Trade请求。

### 4.4 Web Search的实现优先级与验收

第一选择是继续用现有Native/SDK Web能力，按DeepSeek profile显式暴露为可调用工具，复用已有搜索/网页阅读执行边界。工具可见、存在真实结果且模型能继续完成W3，才算保留Web；`web_search='live'`配置本身不是证明。

如果当前Native Web扩展在外部provider上不可用，限定替代为**同一Native OpenRouter请求适配中的OpenRouter托管Web Search**，不新增MCP/抓取服务。官方当前提供`openrouter:web_search` server tool，可在Responses请求中按需调用；它与现有`web__run`不是同一协议，必须适配对应能力说明和返回事件，不能直接转发旧namespace。见[OpenRouter Web Search](https://openrouter.ai/docs/guides/features/server-tools/web-search)与[Responses说明](https://openrouter.ai/docs/api/reference/responses/web-search)。这条替代需通过相同真实搜索验收后才可采用；不两条同时暴露，不用已弃用的固定预搜索插件，不无条件每Case搜索。

只要求保留可用Web Search，不把完整`web__run`全部功能冒充已等价支持。若替代只能搜索及返回片段，就只公布该合同；如果业务样本需要阅读全文而该能力不支持，应记录兼容验收失败，不能通过“直接无搜索研判”掩盖。两条路径均不可用时停止DeepSeek适配验收，保留诊断，不自行改变冻结需求。

### 4.5 业务提示词与上下文的最小差异

`prompts/persistent_runtime_v2/w3/trade.md`主体保持单一来源。为DeepSeek生成一个确定性的能力投影：保留判断标准、时效、四字段输出和证据规则；移除末尾Research定位/分页操作段及其他明确依赖Research/Code Mode的指令，将输入说明改为“内部研究入口本分支未开放，可使用实际Web工具及已内联材料”。不要维护另一套人工拷贝的交易策略提示词。

`w3.py`中new_entry的task instruction目前无条件写“Research uses w3_research tools with context_ref”，并创建/绑定manifest。对B：不生成Research manifest/bind RPC，不传context_ref和不可读取路径，不启动Research会话；仍使用共同的已冻结Case payload。对A：原有材料组织、context_ref、manifest和版本pin完全沿用。B无需等待A的Research绑定才发请求。

公共消息和内联背景准备一次，A/B只做工具说明和profile差异；不得为追求输入字节相同重新给B绑定Research，也不得用B少了一次RPC证明模型推理本身更快。Root初始化仍只回ACK，不研判业务；Trade校验复用四字段Schema，额外拦截已知精确占位值（ACK、明确placeholder），不做语义打分器、reason长度门禁或重复模型修复。

## 5. 异构赛马与一次性输出

### 5.1 记录结构：复用主阶段与A/B

保持现有表，不新增winner表、队列、状态机或Case模型字段：

- `trade_decision:A`记录Sol；`trade_decision:B`记录DeepSeek，分支结果及Job仍各自不可变。
- `trade_decision`记录已生效赢家；两支均NO_TRADE才记录最终NO_TRADE。`input_refs`仅补必要的选中分支身份，复用原代表结果结构；不是执行旧`aggregate()`。
- `post_decision_operations`使用Sol的原record/Thread，输入为主阶段已提交的真实赢家决策和disposition。

扩展`register_trade_bundle()`允许每个分支提供各自Template/compatibility；默认参数仍走原同Template实现。两支record与公共快照在一次原登记事务创建，不做两轮完整Case登记。Sol可用现有公共Root，DeepSeek用独立Root，工具能力与资产兼容键进入既有签名。

### 5.2 并行启动与逐支完成续接

普通`run_trade_pair()`/`dual_consensus`保持原语义；新增窄的`run_trade_race()/next_result()`路径，复用`_run_phase`、Worker.run、`_wait_v4`和Effect continuation。

1. 一次准备公共业务payload/schema及现有内联快照；A/B的工具能力投影和workspace相互独立。
2. A/B按独立Root并行认领专属READY并materialize各自小文件批次；任一支claim/bind RPC慢不能挡住另一支。移除新竞速路径中B等待A全部materialized的屏障，保留共同不可变输入一次准备即可。
3. 在同一个现有事件循环启动两个Trade任务。每支到达可调用状态即发送，不为“同时”设置等慢支屏障。记录SDK实际send偏差，不能以task创建时间代替。
4. 使用`asyncio.wait(..., FIRST_COMPLETED)`返回完成分支；若一批两支都已完成，按宿主校验完成先后处理，采用现有monotonic完成时间，不能按A/B固定顺序偏袒Sol或按provider时钟事后换赢家。
5. Future完成后由当前Effect owner沿现有`effect_continuation`消费。不得在旧Future复制的write_scope中提交，不让模型/SSE reader同步写业务DB。
6. 消费后如还有分支在运行，登记下一次完成Future，复用同一个ROUTE_TO_W3 Effect继续续接；不用新tail Effect/新后台服务/持久仲裁队列。等待时不占用OS线程。

当前`_wait_v4`单Future的consume只在整段协程完成才返回，新路径应把“下一批分支完成”作为返回单位，而不是外层仍包一个`gather`。完成信号保存在本次调用的两任务上下文；重启恢复依赖原stage/Worker receipt，不持久化另一套事件队列。

### 5.3 赢家提交与后到结果

第一支经过宿主校验的LONG/SHORT出现时，**立即执行短提交**，只包含当前已完成分支、主阶段/赢家、TradeOutputService一次输出与Case结果；不要求另一分支RESULT_SAVED，不调用旧`CONSENSUS_INCOMPLETE`检查，不因NO_TRADE先到而提交主阶段。

```text
收到一支终态 → 当前owner保存该支原结果/错误
  若主阶段尚未COMMITTED，且该支为有效LONG/SHORT：
      在同一现有业务事务提交赢家 + 一次输出（或过期disposition）
  若主阶段已COMMITTED：
      只保留后到分支；不再调用_trade_record/record_in_transaction改写业务
  若仍有分支运行：继续等下一次分支完成
  若两支均终态：必要时提交最终NO_TRADE/失败，排Sol Operations，结束route Effect
```

`trade:<case_id>`原有幂等键不变。主阶段提交事务内复查COMMITTED并原子选定，防重复回调/恢复；不增加另一个全局锁。第一个有效交易方向提交后即生效，包括因截止线或现有控制规则没有READY意图的情况；不使用第二支“再试一次”绕过门禁。

主阶段COMMITTED后，ROUTE_TO_W3 Effect仍可处于等待败支状态；Fast恢复入口必须先处理未终态A/B再走普通`trade()`的COMMITTED早退，否则会丢败支。Case业务决策已有效与route任务等待收尾是现有不同维度，不新增第三份状态。

| 完成顺序 | 业务结果 |
|---|---|
| A或B先LONG/SHORT | 当即提交该支；另一支完整运行 |
| A先NO_TRADE，B后交易（或反之） | 不早停，后来的有效交易获胜 |
| 先LONG后SHORT（或反之） | 保持先提交方向，后到仅分支记录 |
| 两支NO_TRADE | 最后完成时提交NO_TRADE，不释放意图 |
| 一支无效/失败，一支交易 | 有效交易照常提交，失败不作为前置门禁 |
| 一支NO_TRADE、一支失败 | 无交易；保留失败状态，不伪称双支一致 |
| 两支失败/均无有效输出 | 沿原技术失败处理，无意图 |
| 已过截止线后才交易 | 保留方向及过期disposition，无READY影子意图 |

用“宿主已完成校验并接受”的时点判首个，不使用首token、半截JSON或模型内部reasoning。不新增质量模型门禁；质量通过独立样本评审，不阻挡有效交易结果。

### 5.4 必须解除的旧共识/清理耦合

以下修改是防止首意图错误受阻或Sol资源被提前释放的必要工作，不是新增防御体系：

- `w3_threads.commit_stage()`目前提交主Trade时会给所有非代表分支Job写resident release。Fast race必须关闭该代表式释放；即使DeepSeek赢、Sol已返回NO_TRADE，也要保留Sol Thread给Operations。
- `_commit_trade()`当前无条件enqueue Operations，且旧dual会清非代表owner。增加Fast参数/分支：赢家提交先不排Operations、不清A/B owner；普通调用默认行为不变。
- 赛马尾阶段只保存晚结果，不再次调用`_commit_trade()`；A/B均完成后按原幂等effect key排一次Operations。DeepSeek ACK并释放沿现有Job生命周期执行；Sol ACK不释放resident，留给后置操作。
- ACK、HTTP回执补充、JSON较大telemetry编码、状态投影、资源释放不放在赢家的业务提交前。现有短写writer/fencing继续使用，不让等待补货或清理锁进入首结果路径。

不取消败支，不增加供应商fallback，也不另建自动重复研判。已有基础设施失败/恢复机制可复用，但赛马已提交赢家时，败支错误不得把主决策置FAILED或清掉意图；错误只属于分支/收尾。恢复时先读原Job/receipt，已成功付费的分支不重跑。

### 5.5 Operations的Sol归属

为保持简单，Operations统一在**两支均终态后**启动；它完全不影响赢家释放时间。`operations()`按Fast标记读取`bound(case_id,'trade_decision:A')`，用Sol原Thread创建Operations stage，不能再要求它等于主Trade赢家Thread。

传入的`submitted_decision`和disposition始终来自主阶段，即使Sol自己的Trade为NO_TRADE、赢家为DeepSeek SHORT。用当前Operations prompt的阶段输入说明覆盖“自己刚才的方向”假设，禁止Sol后置改判赢家。Operations profile保持现有Luna/max/default，Research按现有机制开放；DeepSeek永不切Luna/Sol做Operations。

若Sol Trade技术失败但原Thread仍可恢复，Operations按现有恢复机制在该Sol Thread运行；若没有可用Thread，Operations记录现有FAILED/PENDING_RETRY语义，不能阻断已经释放的意图，也不借DeepSeek Thread替代。正常收尾后沿原ACK/release完成，不做新的跨模型交接。

## 6. 专属READY：普通6 + Fast Sol1 + Fast DeepSeek1

### 6.1 库存分组而非新资源池

在现有READY配置增加最小`inventory_group`：缺省`ordinary`，新值`fast_sol`、`fast_deepseek`。复用同一W3ReadySlots、Capsule pool、build/claim/retire/reconcile流程。它只是scope隔离字段，不是三套调度器。

| 组 | Root/能力 | 空闲目标 | 认领者 |
|---|---|---:|---|
| ordinary | 当前普通Sol准备profile | 保留现有6 | 普通工作流 |
| fast_sol | Sol Root/原研究能力 | 1 | Fast A |
| fast_deepseek | 独立DeepSeek Root/Web能力 | 1 | Fast B |

认领key对非ordinary增加group，普通旧key格式不变，避免破坏已有冻结Thread/READY身份。普通请求永远计算ordinary key，不能降级借Fast位；Fast缺货按自己组的原build路径创建，不能拿普通位。没有普通与Fast之间的抢占、借用、动态扩容规则。

### 6.2 逐项改动

1. `_ready_configuration/_claim_ready`透传group与分支preparation_profile；A用Sol，B用DeepSeek。READY签名包括真正model/provider、能力profile、资产兼容性及group，模型身份不能在claim后再切换。
2. `configure()`只退役**同group、同entry**被替代的配置。不得因注册DeepSeek Root就退役ordinary或fast_sol；更新普通公共Root时不把Fast组作为同一旧配置处理。
3. `target()`对ordinary沿原设置，Fast两组固定1，不再把DeepSeek套进luna target=6。不新增两个可随意调大的env target。
4. `_fill()`把当前“全局public_count < max(target)”改为组内计数及组内上限；ordinary上限仍6，Fast各1。retiring但仍活着的resident计入所属组，保留原模型迁移安全性，不阻断别组补货。
5. `w3_ready_targets`按scope写入6/1/1，`capsules.reap_idle()`沿原baseline/内存规则保护。专属代表不能被普通认领，不代表物理内存不足时可以跳过既有资源保护。
6. Root和两组配置在现有Worker资产准备/维护入口完成；认领后调用现有`_schedule_fill()`。不为Fast新建timer、常驻watcher或补货进程；disabled时不创建Fast READY，清理未占用位沿现有retire入口。

“8个”是目标空闲READY，不包括Root及正在处理Case的resident。Fast触发时2个BOUND实例加补货可有短时额外资源；这不是极端并发设计，而是现有补货自然行为，必须在隔离测试记录实际PSS/RSS。功能关闭时普通库存仍6，不能自动回收普通READY为DeepSeek腾位置。

## 7. 消息到意图的非模型精简

### 7.1 保留唯一主干，避免复制通路

```mermaid
flowchart LR
    C[现有来源捕获与正文] --> B[Capture / Live / 去重发布]
    B --> R[原Inbox / LIGHTWEIGHT Case]
    R --> F[资格命中：合成NEW直达W3]
    F --> P[一次共同输入准备]
    P --> A[专属Sol READY → Trade]
    P --> D[专属DeepSeek READY → Trade]
    A --> W[首个有效交易：原子影子意图]
    D --> W
    A --> T[两支完整收尾]
    D --> T
    T --> O[Sol Thread Operations]
```

没有Collector直接调用模型的旁路，没有绕过Bus正文/文章去重，也没有把输出写到第二套生产Runtime。

### 7.2 可落地的精简任务

| 编号 | 改动与落点 | 验证方法 |
|---|---|---|
| L1 | `service.py/coordinator.py`直达W3，删除专线W1/W4/R3和专用上下文刷新 | spy确认零W1/W4调用、无相关effect；普通完全相同 |
| L2 | `w3_execution.py`一次登记A/B+快照；`w3.py`共同业务payload只编译一次 | 测登记/编译次数，比较公共输入语义；不重复编码大Case |
| L3 | B跳过Research manifest/bind；A独立进行既有bind | 人为延迟A的bind，B仍发出；反向READY MISS亦然 |
| L4 | 两支READY claim/materialize并行，各自就绪即send；预热在关键路径外 | 双HIT发送偏差及claim→send，不设置发送屏障 |
| L5 | next-completion续接替代Fast外层gather，赢家一次短提交 | 败支永不完成的测试替身下，已有效赢家仍立即有意图 |
| L6 | 原生完整正文在Live接纳处复用验证结果，省去无网络BODY调度 | 与原链路正文/身份/去重结果逐项一致，发布只一次 |

L6具体实现：`LiveRepository.prepare_input()`在事务外调用从`content_enrichment/native.py`及当前原生分支提取的**同一个纯校验函数**，仅对已经具有原生正文且按原规则可认定FULL的输入返回已验证结果。复用目前`native_post`的“输入已完成→READY/target PENDING”结构，让`accept()`在原事务写入相同body evidence/result引用；以小的共享helper复用`commit_result()`的必要结果写入，不把整个异步ContentEnrichmentHub塞进Bus事务。

只改变专线候选ticker/source目标的已验证原生FULL交接；共享文章可复用同一已验证正文，普通目标原相关性和发布逻辑不变。Bus侧最多知道配置的ticker/source候选集合，不查询Runtime激活状态，不持久化Fast资格；真正LIGHTWEIGHT准入仍只在Runtime判定。若文章已有BODY owner则沿原owner完成，禁止另起竞争处理者。缺正文、SHORT_FULL/flash、需要网络补正文、SEC附件等保持原路径，不新设Fast完整正文门禁。

如果复用native结果必须复制大段`commit_result`或改变普通结果合同，则缩减L6为原Hub完成BODY后直接唤醒现有Live delivery pump（进程内Event，复用原run循环），不为不足一秒的收益重构Bus状态模型。L6验收要求是“消除有证据的交接/重复处理且合同一致”，不是强制合并所有写入。

### 7.3 明确保留的工作与等待

- `IbkrNewsGateway`已有正文下载合并和专用executor；本轮不改100ms发送节奏/IBKR pacing、不扩大线程数和正文并发槽，不重做行情/新闻连接。没有新BroadTape开发。
- CaptureBridge当前空闲扫描`.25s`、Live delivery空闲`.05s`。本轮不为这两段新建跨进程通知服务；可以复用已有进程内唤醒，不能降低所有普通轮询周期、忙轮询数据库或再造一套队列。
- Stream→Case已有即时dispatch，effect完成已有直续接。只检查Fast是否确实走这些入口，禁止叠加新scanner/priority executor。
- 原W3的D1版本、PIN和近期成交快照仍按现有方式在消息到达后准备；不预冻结业务上下文，不改普通缓存和全文读取机制。
- 保留Capture耐久交接、文章去重/ARTICLE_ONCE、发布原子性、Case幂等和一次TradeOutput事务；不新增事件级去重、同事件模型审查或全链路重复验签。
- 本轮到隔离意图结束。Delivery的1秒扫描及Executor的0.2秒循环不改；未来接执行时再研究即时通知和发单路径。

IVA上游回调前约13秒在本轮来源不变的范围内不能承诺改善。预计最大确定性收益来自跳过W1两轮，其他收益必须实测，不把所有非模型组合窗称作SQL锁时间。

## 8. 实施拆分、顺序和完成定义

| 步骤 | 主要文件 | 具体交付/完成条件 |
|---|---|---|
| S0 基线 | 现有工作区/测试、隔离开发checkout | 保留既有修改，核对合并后接口；准备原测试与IVA冻结输入，不动生产 |
| S1 资格直达 | `settings.py/factory.py/fast_lane.py/service.py/coordinator.py` | 配置默认关闭；合成NEW；W4阶段入口也直达；旧Case和普通流程不变 |
| S2 模型兼容 | `w3_models.py/w3.py`、`sdk_runtime.py/w3_harness.py/schema.py/thread_lifecycle.py`、Native补丁 | 两Root身份正确，B禁Research、真Web、四字段宿主校验；先零模型假endpoint验证 |
| S3 READY | `w3_ready.py/capsules.py/w3_execution.py` | ordinary6+1+1、group隔离、配置不互退、原补货、无额外通用warm |
| S4 赛马输出 | `w3.py/w3_execution.py/w3_threads.py/w3_consensus.py/trade_output.py` | 逐支续接；首交易不等败支；一次赢家；截止线；不提前release Sol |
| S5 Operations | `w3_execution.operations/_resume_result`、`w3_models.execution_profile` | 两支终态后用A Thread、Sol/default，输入赢家而非A原意见；只运行一次 |
| S6 非模型精简 | S1–S4已有路径，`live_repository.py/live.py/content_enrichment/native.py` | L1–L5确定实现；L6以复用为限，实测分段，无新Bus状态机 |
| S7 隔离验收 | 扩展现有测试与一个薄实验入口 | 零网络机制测试完成，≤15真实请求预算内小样本验收，报告资源/质量/时效与限制 |

每个重要代码修改完成后按仓库要求追加`changelog`简记；不覆盖当前已有尾部。文档记录机制和验收结果，不复制所有运行日志。正式交付应附代码差异、离线检查结果、真实请求计数和一份验收报告；本轮设计文档不代替这些实施交付。

## 9. 测试设计：复用现有能力，最多15次真实模型请求

### 9.1 全程隔离

复用现有W3 aligned/DecisionReplayRunner、Worker/本地实验容器、IVA原始消息与版本pin；补一个薄Fast Lane入口，让测试从实际`execute_message→route effect→race→TradeOutputService`进入。**不能只跑W3回放就称测了Bus全链路。** Bus段另用现有Live/Collector录制输入，经独立Bus DB实际发布到隔离Runtime。

所有可写DB、workspace和Worker目录位于同一隔离测试根，不使用生产数据库/队列/checkpoint。隔离journal可沿现有测试fixture的无执行控制配置记录`trade_intents`，用已有`LocalTradeSink`消费或仅检查持久化；不启动Delivery/ExecutionIntake/Executor，不注入Broker凭据或账户绑定。避免新生产shadow模式/新输出状态机，也不写生产意图再靠暂停Delivery防下单。

真实新闻优先使用已有捕获的原始消息/正文和事件时点；实时新闻只读复制后进入隔离库。保持时效基准：旧消息回放不能以今天时间直接判断过期，也不能用原冻结历史时钟测“实时发单”。分别报告固定输入回放与按真实墙钟的隔离研判，使用真实Web时明确排除历史回放未来信息。

### 9.2 零模型确定性测试

基于现有`test_lightweight_runtime.py`、`test_w4_runtime.py`、`test_w3_consensus.py`、`test_w3_fast_single.py`、`test_w3_ready_v5.py`、`test_w3_writer_handoff.py`、`test_w3_lean_harness.py`、`test_w3_ibkr_permissions.py`、`test_w3_trade_only.py`等，新增少量专线测试文件或参数矩阵，不建设负载平台。

必须验证：

- 配置/来源/模式矩阵、W4阶段任务入口、普通豁免不变、旧Case冻结不变、Fast不会被强制single；合成W1无模型receipt、无Reference IDs。
- 普通6个READY与两个专属位互不认领；注册/更换B Root不退休A/ordinary；补货和压力回收按组；Root/Fork/Resume均无Research；普通SDK请求快照不变。
- 假endpoint捕获真实SDK/Native组装：真实model/provider、BaseTen路由、无OpenAI fast泄漏、无Research/不可用工具说明；Web合同及SSE最终输出可被SDK接受。
- 完整返回矩阵、近同时相反方向、NO_TRADE先到、单支无效/失败、截止线、同Case重入。用可控Future阻塞败支时，赢家仍已持久化，route Effect还在收尾。
- 赢家提交不等另一支stage存在完整result；后到不覆盖；ACK/普通清理不会杀未结束支或释放Sol；Operations来自A、使用主阶段赢家并只运行一次。
- 一个必要恢复检查：在赢家提交后重启恢复原effect，取回原Job/paid receipt、保留已生效结果、完成另一支，不重复模型任务/意图。复用原租约机制，不新增恢复协议。
- 原生FULL短路径与原BODY结果/发布去重一致，正文未完成走旧路径；模拟A绑定慢不挡B、B准备慢不挡A。

质量与时间控制用确定性替身测试，不付费穷举边缘组合。普通回归仅运行影响到的Runtime/Worker/Live/SDK组，不跑会消费真实API的标记测试。

### 9.3 真实调用预算：按上游请求计数，而非Case数

**总上限15次**，包括Root初始化、Trade、工具后的模型续轮、Operations、自动重试和429/网络失败尝试。Fork、SDK initialize、纯工具执行本身不是模型请求，但其后的推理请求要计数。若某Native传输在SDK内部重试，也必须被计入；“一次thread.turn”不能当作“仅一次模型调用”。

计划配额如下，允许同一总预算内按实际工具续轮调整，不承诺每组都能在失败后补齐：

| 用途 | 请求上限 | 验证点 |
|---|---:|---|
| Sol、DeepSeek Root初始化 | 2 | 独立身份/ACK，专属空Fork准备不发额外模型turn |
| DeepSeek真实Web探针 | 2 | 第一次模型调用实际搜索，必要续轮完成；无Research/exec幻觉 |
| 3个真实消息异构race | 6 | 每个A/B各1次基础请求，含IVA与另两条当前可用高价值原始消息 |
| Sol Operations样本 | 1 | 同A Thread接收主赢家；若需多轮使用保留配额 |
| 真实普通路径对照 | 2 | 隔离普通LW Sol样本，不含新Root，判断配置/耗时是否明显异常 |
| 续轮/基础设施失败保留配额 | 2 | 用于上述任务必要续轮或一次诊断补测 |
| **合计** | **15** | 预算不足时停止新样本，不能继续补测超限 |

这张表是配额，不是强制每条Trade只能单轮：若模型需要工具续轮，优先完成已启动的两支，消耗保留/后续样本配额，相应减少后面的Case数量。每组开始前预留合理续轮余量；剩余额度不足不再发起下一组。取消SDK/HTTP自动无限重试，沿已有实验转发/假endpoint计数能力提供**测试专用**的出站attempt计数和15次硬限，亦覆盖OpenAI连接传输。只在测试根保存一份计数，不能为生产加预算门禁。

达到硬限仍需续轮的样本记为“预算不足未完成”，不得当完整运行成功；停止测试套件，不用静默NO_TRADE或换供应商补齐。开发目标“两支完整运行”不因预算而改变，未能完成的实验不算赛马验收通过。所有真实测试均在实施阶段执行，本方案设计轮当前计数为0。

前三个race优先覆盖自然有交易价值、可能NO_TRADE、需要补充背景的消息；返回顺序不强迫模型制造。时序边界由确定性测试覆盖，不为凑真实NO_TRADE先到或DeepSeek先赢反复付费。若真实样本没有DeepSeek先赢，Operations的跨分支输入正确性用固定真实结果+测试替身验证并明确实测缺口。

### 9.4 时效、质量、资源验收口径

复用`w3_timing`、现有pipeline_trace、Worker/SDK receipt和`/v1/resources`；仅补三类缺失小指标：分支claim→send、两支send偏差、首个有效结果→影子意图提交。默认不开全量SSE/SQL明细，不新增监控服务。正文已有callback/body/stream时间直接使用，避免再维护一套时间表。

| 项目 | 实施验收要求 |
|---|---|
| 正确性 | 所有确定性矩阵通过；同Case至多一次输出；NO_TRADE不早停；两支完整收尾；后到不改赢家；Operations仅Sol |
| DeepSeek兼容 | 所有计入成功的样本有实质四字段结果；真实Web至少一次实际执行并用于后续研判；Root/Fork/Trade身份一致，无Research调用/指令残留 |
| READY | 单Fast Case双HIT，ordinary仍保留6目标；新位仅1+1；认领后原机制补货；无每Ticker复制 |
| 并行开销 | 热命中零模型链路重复测试的send偏差P95暂定≤100ms；超出必须定位本地交接，不能称趋近零。真实模型send偏差逐条报告，不以3例计算可靠分位数 |
| 输出交接 | 零模型反复测试的“首有效完成→本地意图事务提交”P95暂定≤100ms；共享writer正常串行开销允许存在，不跳过耐久提交。失败按实测修正，不增加首结果等待门禁 |
| 非模型总耗时 | 对比同来源原链路，按callback/body/stream/Case/send/commit互斥区间列出改进；并行区间取并集，不能减两支重叠推理耗时总和 |
| 业务质量 | 逐条审阅赢家方向、Prior/Delta/时效依据，另列两支分歧；合成NEW不当Gold，IVA原生产方向不当Gold；小样本不声称准确率稳定提升 |
| 普通影响 | 独立测试实例用同一普通负载对照“普通6”与“普通6+1+1/一次race”：非模型P95相对增幅≤5%或绝对≤50ms（取较宽容者），吞吐下降≤5%；不满足则查Fast路径多余占用，不削减普通资源 |
| 服务器资源 | 原有轻量资源接口/宿主采样比较空闲新增2 READY及一次race的PSS/RSS、CPU、IO、swap；不得触发原baseline准入/内存压力保护，普通READY目标与普通任务进度保持；不先拍固定GiB限额 |

表中100ms与普通5%是**开发验收目标**，不是当前已达成绩效；零模型可重复测试覆盖本地链路，不代表提供方尾延时。模型样本只报各次值、最大值、工具次数和失败，不能用3个Case的插值P99宣称长尾充分验证。普通模型调用对照最多2次也不能证明长期等价，普通性能主要用可重复本地机制负载评价。

第一阶段结束条件：代码/机制检查通过；真实预算内Web和至少一组完整异构race成功；已测范围的资源/普通路径无退化；提供一份包含失败及未覆盖项的验收报告。未完成真实Web、身份一致或赢家即时输出任一项，结论只能是“开发未验收”，不扩大上线范围。Publish→20秒为观察项；本轮没有订单send，不能写成下单验收通过。

## 10. 实施安全边界与后续衔接

开发在独立checkout进行；若基于当前main创建分支，使用`codex/`前缀并保留用户所有已有工作。先完成S1–S6的零模型验证和Native配对构建，再进行预算内隔离真实测试。不得在生产宿主编译Rust、抢占生产资源，或为了验证空闲位重启生产Worker。

本轮不修改生产env、来源定义/绑定、W4豁免表、全局dual_consensus开关、执行配置或账户预算；不启动生产影子流，不将候选代码部署为生产。生产保持默认关闭时不创建两个Fast READY，也不自动迁移普通Root/库存。

后续若另行推进执行接入，才处理真实Delivery唤醒、Executor门禁/发单、截止线最终检查及Broker回执；需要单独记录`intent_commit→execution_admit→order_send→broker_ack`。这不属于本方案第一阶段实施，也不借本次方案自动获得发布/交易权限。

最终应交付：实现代码与必要Native补丁、针对性回归结果、≤15次真实请求的计数及原有回执索引、隔离验收报告、changelog简记。无需新的运营控制台、长期原始SSE档案、独立调度器或额外恢复服务。

## 附录：设计复核清单

- 新名单命中才走专线，普通来源豁免和旧source_fast完整保留。
- W1为透明说明的合成NEW，不产生伪模型回执；W3交易标准/四字段契约不变。
- DeepSeek Root/Fork/Turn同身份；Research在所有准备/恢复路径禁用，Web真实可用。
- 普通6与Fast1+1库存分组，不互认领、不互退休；不扩成每Ticker池。
- `gather`不再阻挡Fast首意图；旧共识代表释放不会提前释放Sol；主COMMITTED后仍完成败支。
- DeepSeek赢时Operations仍使用Sol原Thread和真实赢家；败支失败不影响已生效意图。
- 业务截止线不充当Worker取消deadline；两支完整运行，后到不改判。
- 非模型提速来自少步骤、少重复和少交接；普通路径未通过降优先级付费。
- 真实请求含Root/续轮/重试总计≤15；没有把小样本变成长尾或下单SLA证明。
- 全部输出限隔离库；本轮设计不实施、不上线、不接执行。

## 2026-12-10 开发前修订（优先于上文旧建议）

- Operations仍由Sol分支原Thread承接，模型及编排沿用现有GPT 6 Luna/max/default。
- 仅REALTIME、LIGHTWEIGHT准入；不开发来源、主体识别。
- 不实施L6原生全文共享基础设施改造；本轮优化限Fast专线。
- 两分支从Root/Template/Provider/READY初始化起独立；一支失败不得阻塞另一支；异步尾等待复用现有Future，不占普通工作线程。
- 优先SDK配置/能力Profile，只有实证需要才加局部Native补丁。
- 普通6+专属1+1，检查物理Capsule、补货及现有资源上限，不放宽全局限制。
- 非模型callback→影子意图目标P50≤1s、P95≤2s；原生正文就绪→实际请求亚秒；额外并行启动趋近零。保留原100ms与普通性能目标，均不是业务门禁。
- 本轮允许开发、回归、发布和≤15次真实上游请求测试；Fast结果只能写独立影子namespace，严禁进入trade_intents/Delivery/Executor；普通执行不变。
