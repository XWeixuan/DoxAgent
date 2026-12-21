# Fast Lane 升级：前置代码勘察与可行性研究

日期：2026-12-10（北京时间）。本报告用于业务决策和后续方案设计，**不是开发执行方案，也不构成生产启用或交易授权**。

## 1. 研究结论

将 Fast Lane 从来源加速路由升级为“指定 Ticker × 可信来源 × 直接 W3 × 异构双模型首个有效交易结果”的专线，**工程上可行，适合先做隔离验证；当前代码不能仅靠配置实现，现有证据也不足以承诺 Publish → 实际下单稳定小于 20 秒**。

主要判断如下：

1. 当前有两套独立规则：W4 来源豁免，以及 W3 来源模型/服务档位路由。两者不是同一个 Fast Lane 准入条件。IVA 两案走 `ibkr_news / DJ-N / tick_292`，能豁免 W4，但不因此自动获得 `source_fast` 的 Sol fast 路由。需要明确新版资格，不能把 `ibkr_news` 整体列为高价值 PR。
2. 跳过 W1 是本案最大的确定性模型路径缩减机会，历史两轮调用约 8.24/8.32 秒。但 W3 输入、标签、路由记录仍直接依赖 W1；删除调用后直接传空值会失败，伪造 `NEW/normal` 又会污染事实。必须表达“本专线未执行 W1”，并研究其对历史事件匹配、后置 Operations 和展示的影响。
3. 历史 Luna 双任务基础仍在，包括独立分支 Thread/Job、共同输入、回执、恢复和一次提交。但当前是**两支齐备才共识**；不能切换 `dual_consensus` 就实现竞速。异构 profile、首个有效交易结果原子获胜、败支收尾均需适配。
4. 当前空私有 Fork 库存和晚认领机制可复用，不必新建大型常驻服务。它当前刻意统一使用 Sol 公共准备 profile，且配置迁移会退役同入口的其他 active profile；直接扩成两种 Root/profile 会相互干扰。要先明确 DeepSeek 的 Native 能力身份与工具模式，再判断能否共享空 Fork，还是需要两种兼容的准备配置。
5. DeepSeek 存在真实成功样本：IVA/BaseTen fast/high 的一次 Case 研判 6.44 秒。但该样本用模拟 Web、原 W1 冻结结果，不能代表跳过 W1 后的真实新闻链路。近期 Ambient 主集最新产物已经补齐到 62/62 有效，旧报告的“最终仍有 12 条无效”已过时；此前多轮失败仍说明适配和首次成功率有问题。
6. 本地回调前约 13 秒是 20 秒预算的核心约束。BroadTape 可能绕开逐证券新闻归属环节，但尚无同稿对照证明它更早，更没有证据证明能补回全部 13 秒。
7. 第一阶段可验证“真实消息到隔离意图”的速度、质量、正确性和资源影响；**不能验证实际下单 20 秒达标**。执行接纳、发单和 Broker 确认属于不同终点，留待第二阶段单独验收。

## 2. 基线、方法与证据边界

本轮读取桌面实际工作区。起始 HEAD 为 `934a378ac31d6758ab4ef95ffd881f02c56b56dc`，分支 `main`，本地追踪引用显示落后 `origin/main` 5 个提交；没有 fetch/pull，因此这不是对远端最新状态的证明。

工作区原有大量资料：2,233 项 tracked 删除、9 项 tracked 修改、1,480 项 untracked。原有源码修改集中在 `src/doxagent/w3_backtest/` 的 5 个文件（50 行增加、16 行删除），包含 aligned 回放、模式/profile 和研究服务准备等变动；核心 Runtime/Worker 的下述结论来自当前文件，回测产物不能被假定为仅由 HEAD 生成。原有 `changelog` 也已修改。本轮不整理、不覆盖这些内容。

项目为 Python 3.11–3.13，Hatch 构建，固定 `openai-codex==0.172.0`；测试为 pytest/pytest-asyncio，质量工具有 Ruff/mypy。入口分为 Collector、Bus、Scheduler、Codex Worker、Delivery、Executor。本轮没有源码变更，无需运行全项目回归；没有启动现有实验脚本，因为它们会创建任务并消费模型调用。也没有重新连接生产、订阅新闻、调用模型、重放消息或下单。

证据分级：

| 等级 | 本报告如何使用 | 限制 |
|---|---|---|
| 当前源码 | 直接读取函数、调用顺序和保护条件 | 不自动等于当前生产镜像、配置或进程状态 |
| 本地原始/结构化产物 | IVA `ledger.json`；DeepSeek 补测验收 JSON；现存实验脚本 | 历史事件，不代表今天的稳定性能 |
| 历史勘察/发布报告 | 交叉核对并行语义、旧预热失败和后续修复方向 | 旧数字不当作当前库存/生产状态 |
| 官方外部资料 | 核验 BroadTape API 契约、模型路由存在性 | 不证明账户权限、到稿速度或 Harness 兼容 |
| 工程判断 | 列出可复用边界、候选简化和待验证假设 | 不写成已经实现或测得的收益 |

主要参考：[IVA 审计](iva-fast-lane-latency-mechanism-audit-20261209.md)、[原始时间账本](../eval/iva_latency_audit_20261209/ledger.json)、[DeepSeek Harness 排查](w3-deepseek-harness-compatibility-investigation-20261209.md)、[IVA 模型延时实验](../eval/w3_backtest/reports/press_release_latency_iva_20261209/evaluation.md)、[最新主集补测验收](../eval/w3_backtest/reports/deepseek_ambient_high_main62_20261209/retry12_acceptance.json)。

## 3. 当前关键路径与 20 秒的可行边界

### 3.1 IVA 实际发生的路径

```mermaid
flowchart LR
    P[提供方发布时间标记] --> N[IBKR tickNews 回调]
    N --> B[reqNewsArticle 原生正文]
    B --> C[Capture 耐久交接]
    C --> L[Live BODY 校验与发布准备]
    L --> S[Stream]
    S --> R[Runtime Case / 输入冻结]
    R --> W[W1 R1 → R2；W4 豁免]
    W --> E[W3 Effect / Thread / Worker Job]
    E --> M[W3 SDK 调用]
    M --> I[决策与意图一致提交]
    I --> D[Delivery]
    D --> X[Executor 接纳 → 执行门禁 → 实际发单]
```

主案例 A `case_645190d8e6a44e78bb10070352f9771f`；对照 B `case_811f754e11cd4f389909a7bb4307180c`。数据来自原始账本，单位秒：

| 区间 | A | B | 对本轮的意义 |
|---|---:|---:|---|
| 发布时间标记 → 本地回调 | 12.763375 | 13.047727 | 最大上游约束，不能用内部事务改造全部消除 |
| 回调 → Stream | 0.760091 | 1.547062 | 包含下载、Capture、正文校验、交接 |
| Stream → Case | 0.198615 | 0.254830 | 可以研究唤醒/接纳，不应新增第二条无耐久旁路 |
| W1 R1+R2 调用 | 8.241070 | 8.317805 | 跳过后有明确结构性收益；另有输入语义代价 |
| W3 SDK 调用 | 8.711234 | 8.938702 | 包含服务排队、传输、推理；不是纯 GPU 时间 |
| 发布时间标记 → 意图释放 | 32.863079 | 33.696640 | 当前案例终点，不是首次实际发单 |
| 意图释放 → 执行接纳 | 1.037241 | 0.342720 | 不属于前端 Runtime non-model 指标 |

A 的 Runtime 前端非模型指标为 2.207986 秒；本地回调至意图的非模型为 3.147400 秒，回调至执行接纳为 4.184641 秒。它们起止边界不同。W1 是真实模型调用，不能把它当成非模型等待。

`published_at` 是提供方标记，原审计没有独立核验第一次公开披露时间。`first_seen/listing_received` 又出现早于发布、早于回调的错位；当前 `collection_plane/worker.py:on_page` 仍优先选 `validate_listing` 的时间，才使用传入的 `observed_at`。因此新评估不能沿用单一 first_seen 来定位延时，也不能裁负耗时后宣称修复。

### 3.2 20 秒预算意味着什么

应分别定义 `T_public`、`T_callback`、`T_body`、`T_stream`、两支 SDK 实际发送/完成、`T_valid`、`T_intent_commit`、`T_execution_admit`、`T_order_send` 和 `T_broker_ack`。

目标是 `T_order_send − T_public ≤ 20s`；意图、接纳、成交均不能替代这个终点。若缺少外部首次披露证据，只能报告“提供方发布时间标记 → 发单”，并标明时间基准。

以 A 做**算术敏感性分析，非反事实实测**：保留其余历史区间，仅去掉 W1 两轮和两轮间隔，意图约为 `32.863079 − 8.241070 − 0.083674 = 24.538335s`；执行接纳约 25.575576 秒。即使本地其它非模型区间全部趋近零，原回调延迟加原 W3 调用仍约 21.47 秒。

若采用 IVA 那次 BaseTen high 的 6.44 秒 Case 耗时，12.763 秒的回调延迟之后仅剩约 0.80 秒留给其它工作和发单。这里 6.44 秒已包含该实验的部分 Fork/宿主工作，不能再与生产 W3 全部非模型窗口相加当作准确预测；它只是说明预算非常紧。换成 3.942 秒单次 HTTP 区间又会漏掉 Harness 和本地交接，同样不能用于达标宣传。

可行性取决于**更早的到稿、首次有效完整决策、内部尾延时和执行路径共同改善**。20 秒可以作为业务目标；不宜把它作为第一阶段已经能承诺的 SLA。并行后总耗时取首个有效交易分支的完成时刻，不能把两支重叠的模型区间相加再从总时长扣除。

## 4. 准入、来源与企业主体识别

### 4.1 当前 Fast Lane 的真实边界

`settings.py:32` 的 `DOXAGENT_W3_FAST_SOURCE_IDS` 默认仅 `sec_edgar,corporate_ir_press_releases`。`w3_models.freeze_case_profile()` 只比较 source_id，不比较 ticker；命中后冻结 Sol/high/fast 和 `source_fast` 标记。`freeze_mode()` 对该路由强制 single。LIGHTWEIGHT 另有 Sol/default 选项，不能凭模型名推断是 Fast Lane。

`w4_config.EXEMPT_SOURCES` 是另一张更大的固定表，包含 `ibkr_news`、IR、SEC 等。`service._resume_lightweight()` 对来源豁免仍调用 W1，只在 W1 NEW 且未 DROP 后转 W3。FULL 原本还有 W2 路径。**新版“直接 W3”对 FULL 是否同时绕过 W2、是否仅适用 LIGHTWEIGHT，需要业务明确；不能把当前 W4/W1 要求解释成所有模式已有统一直达线路。**

新版资格应能被审计为 Ticker 白名单与可信来源/消息类别的交集；应在首次准入冻结白名单/规则版本、来源证据、模型/profile、竞速模式及截止线，恢复时不能按最新开关重新归类。未入白名单的消息继续普通路径，不能被丢弃。现有旧 Case 冻结保护应保留。

### 4.2 主要 Newswire 已有多少能力

`newswire_sources.CATALOG` 已有 Business Wire、PR Newswire、GlobeNewswire、ACCESS、TMX Newsfile；Bloomberg 也在同 catalog，但它不应因此自动被当作企业 PR。初始化定义采用 `MASSIVE_DISTRIBUTION`、完整正文要求、默认测试模式，RSS/listing 等入口已经存在。**默认定义不是当前生产实际启用清单**，本轮未核验生产源/绑定状态。

`AcquisitionMode` 已有 `BY_DISTRIBUTION` 和 `MASSIVE_DISTRIBUTION`，共享源采集后面向多个 ticker 分发，可以承载新增独立源，不必每 ticker 建一个 BroadTape 连接。可是普通分发依据 `relevance.py` 的正文/标题/summary 正则规则，Massive 使用 `massive_l2`；普通分发还可能走 JEV 语义分类。这证明“相关性命中”机制存在，**没有证明已有通用企业发行主体解析器**。

把五个 Newswire ID 放进 W3 快速名单只会改变模型路由，既不会自动豁免 W4，也不会替换上游行业规则，更不会保证 PR 由目标公司发布。新增独立 by_distribution 源应与普通新闻覆盖并存。

### 4.3 DJ:N_PRL BroadTape：可接入，但权限和收益未证实

当前 `IbkrNewsGateway._subscribe()` 根据 ticker 查 conId，构造 `STK/SMART/USD`，订阅 `mdoff,292:<providers>`；回调通过请求 ID 映射 ticker。没有 `DJ:N_PRL` 常量或 `NEWS` BroadTape 分支。`_poll()` 的历史补偿也按证券 conId 查询，不能直接挪用为 BroadTape 的完整断线恢复。

IBKR 当前官方文档确认：BroadTape 使用专门 `NEWS` 合约，通过 symbol/exchange 标识，以 `mdoff,292` 请求；应通过 `reqContractDetails` 确认合约。API 新闻权限与 TWS 界面所见内容不一定一致。**本轮公开文档未找到 DJ:N_PRL 的具体合约/权限证明，也没有连接账户验证；它在本报告中是待核验的指定入口，不是已证实可用的订阅。** 见 [IBKR Live News Headlines](https://www.interactivebrokers.com/docs/tws-api/doc/news/live-headlines)。

可复用：长连接、请求 ID 管理、新闻正文请求、并发下载合并、原生全文规范化、Capture 回执。需适配：source 级订阅身份和目标 ticker 集、重连重订阅、断线缺口、原始新闻到企业主体映射、独立 checkpoint。BroadTape 回调的 tickerId 是订阅请求 ID，不能当企业 ticker；`extraData` 也不能未经样本验证就假定有可靠 issuer 字段。

是否会更早到稿，只能通过同稿的 BroadTape / 当前证券 tick_292 / IR / Newswire 到达时间配对验证。两条 IBKR 路径共享新闻商/网关，延迟可能高度相关；保留多个入口不等于独立冗余。

### 4.4 主体识别的最低业务含义

应识别“谁发布公告/公告针对的发行主体”，而不是“正文提到谁”。发行主体、ticker、母子公司/ADR 映射和识别证据应分开记录。可先利用可靠的提供方 issuer 字段、来源专属 company 页面或经过验证的 PR 署名；缺少结构字段时，才用受约束的名称/交易所 ticker/正文发行主体证据组合。

需要覆盖联合发布、私营主体与上市公司子公司、同名短词、竞争对手被提及、投资者诉讼律所公告、转载旧稿和修订稿。完整正文身份不明确时不应进入本专线；可以继续普通路径。不能为了识别率引入第二个付费 LLM 做所有 BroadTape 主体判定，否则重新建立串行模型前置门禁。究竟哪些别名和主体字段可靠，目前缺真实 BroadTape 样本，不能在研究阶段拍板解析规则。

## 5. 去重、W1 豁免与时效截止线

### 5.1 必须分开的四层约束

| 层次 | 已有实现 | 不能替代的能力 |
|---|---|---|
| 采集重复 | provider/article/version、下载合并、回调确认后清理 | 不保证不同渠道具有相同 ID |
| 文章发布去重 | URL/指纹/别名、正文证据、ARTICLE_ONCE、可选近似抑制 | 不保证同一事件的不同文字稿只交易一次 |
| Case 内一次输出 | `trade:<case_id>`；阶段回执与业务提交 | 不保证两个 Case 不交易同一事件 |
| 业务新旧/同事件 | W1 事件/事实对比及 W3 语境 | 不能仅靠文章指纹完整重建 |

一个特别容易误判的现状：`trade_output.event_trade_key()` 对有 `w3_trade_decision` 的统一 W3 契约**直接返回 None**。不能宣称 v6 已普遍提供跨 Case 的事件级硬去重。`ibkr_identity.story_id()` 又限定 `source_id == ibkr_news` 和已知 DJ channel/article 格式；新增独立源若不处理此边界，将丢失原有 DJ 跨频道故事别名。

因此，同一公告由新 BroadTape、现有 ibkr_news、IR 和 Newswire 同时到达时，需要继续使用共享文章身份和发布去重；provider 原 ID 与真实来源链保留，不能伪造原 source_id。只在验证同一文章/故事后建立跨入口别名，不能用宽泛标题相似阻止实质修订。

### 5.2 不执行 W1 不等于“W1 判 NEW”

当前 `w3_context.build_case_payload()`、`case_labels()`、`W3RouteCase` 和 `_trade_record()` 都消费 W1 结果；LIGHTWEIGHT 输入中还会显示 `w1` assessment，事件匹配只对显式 OLD 产生匹配。W1 被绕过后，必须诚实表达其未评估状态，并检查相关 schema、标签、审计、重入和 Operations 的处理。FULL 下 `_v6_records` 也读取 W1/W2，影响更广。

这与“不调整 W3 上下文材料组织”并不矛盾：D1/D2、PIN、近期交易、版本 pin 和现有按需研究机制可以保持；但输入中缺少原 W1 结论是不可消除的业务变化。不能同时要求跳过 W1、又声称所有模型可见输入逐字不变。旧 IVA 回放携带原 W1，必须另作对照，才知道新路径的判断质量和成本。

W1 R3/事实编译、Provisional 和 O2 后续材料消费也应检查：快速意图后是否仍需后台补事实，哪些工作原本因 W3 路由移至 Operations，不能简单全部删掉或同步加回首个意图路径。研究上可保留原有后置能力；尚无证据要求为 Fast Lane 新建另一套事件库。

### 5.3 专属时效截止线

当前 `TradeOutputService` 有语义日过期、REALTIME 超过 Bus event time 12 分钟、交易禁用日期等门禁，没有找到 Fast Lane 专属秒级截止线。12 分钟是 Runtime 延迟门禁，不是公告发布时间年龄，也不是本轮所需规则。

专线截止线可以实现为可选冻结策略，默认关闭（语义上 None/disabled，避免 0 被误解为立即过期）。需要决定起点使用何种 publication basis；UNKNOWN_FIRST_SEEN、时区缺失、未来时间、秒级精度误差、转载标记不能悄悄当作独立首次披露时间。

截止线至少要在首个有效决策提交前重新判定，最终接入执行时还应在允许新入场发单前检查；仅准入时检查挡不住模型超时后的晚交易。过期只影响可交易性，不能改写模型为 NO_TRADE，也不能删除付费回执。恢复沿用原 deadline，不因重启延长；已经发出的订单及 UNKNOWN 状态必须走既有 reconcile，不能因截止线到期忽略已提交事实。第一阶段截止线只记录影子 disposition，不驱动真实执行。

## 6. DeepSeek 与 Codex Harness 适配

### 6.1 当前接入不是业务模型名替换

`sdk_runtime.py` 确实把 model/provider 传给 thread_fork/turn，支持 Web Search 配置；现有自定义 Native、Code Mode、研究 MCP、上下文 pin 和输出校验构成必要链路。W1/W2 的普通 DeepSeek JSON 调用和 CDECR 的 DeepSeek client 不能证明这条 Codex 工具执行链兼容，也不满足本轮“仍通过 Codex SDK”的要求。

`scripts/w3_press_release_latency.py` 使用实验 Responses 转发器，实际出站重写 `data['model']`；BaseTen fast 分支还移除强制 structured-output 的 `text.format`，把相同 schema 附到指令。它是诊断实验，不是可直接上线的 Provider 实现。OpenRouter 当前列出 [DeepSeek V4.1 Flash 1017](https://openrouter.ai/deepseek/deepseek-v4.1-flash-1017) 与 Baseten Fast，但模型目录存在不证明 Native 工具/Schema 全链路可用。

### 6.2 已知异常及最新结果修正

| 已有证据 | 可以得出的判断 | 不可得出的判断 |
|---|---|---|
| Root Native 声明 Sol，转发实际 DeepSeek；Case Native 改声明 DeepSeek | 模型身份/能力选择不一致 | 单凭此即可量化全部失败原因 |
| 62 个首轮 DeepSeek Case 有额外 model_switch/研究 namespace 更新，工具路径混用 | Harness 语义与 GPT 对照不同 | Research 服务整体不可用 |
| 12 条旧最终失败多数为 ACK/placeholder，最后尝试零工具调用 | 不能当作有效 NO_TRADE；不是全部网络失败 | DeepSeek 天生不能做 W3 |
| 最新 retry12 验收为 12 成功、原50保留、累计62有效 | 原“最终12条无效”已被新结果替代 | 首次成功率100%、问题已修复 |
| IVA BaseTen high 6.44s、max 7.81s，各一次；max此前三次429 | 有快速成功样本，也有供应商容量风险 | 大量真实 Web 样本可稳定在此速度 |

最新 Ambient 主集记录准确率 53/62、有效尝试耗时中位 56.76 秒、P95 148.70 秒；SOL 历史基线为 54/62、中位 24.24 秒。它们跨日期、使用模拟 Web、排除 Root 和失败尝试成本，且 Ambient 不是 BaseTen；本报告不将其当作 BaseTen 性能估计或严格同时 A/B。补测成功本身没有形成一份已经修复 Harness 的代码/机制验收。

### 6.3 最小适配问题集

可以继续使用 Codex SDK，不必另写交易 Harness；但至少需用控制实验回答：

- Root/Fork/续轮的 Native 能力 profile 与真实上游模型身份怎样保持一致；是否保留现有 Sol Root、给外部模型显式能力映射，或使用 DeepSeek 专属 Root。不能只在转发器暗中伪装 GPT。
- 工具模式能否从 Root 到 Fork、工具发现及多轮调用始终一致。Research `read/search` 与 Web Search 是不同能力，都要保留并验证；若上游不支持 Native Web 工具，可研究通过既有工具边界提供等价搜索，不能直接禁用研究来换速度。
- Responses/SSE 到上游协议转换是否保留工具名称、参数、call_id、tool_result、结束原因、取消和错误。HTTP200/completed 不等于完成业务研判。
- BaseTen 的非强制 Schema 输出如何通过宿主校验；截断、空文本、ACK、placeholder 和只有“准备读取资料”的占位必须标为协议/业务输出无效，不能算 NO_TRADE。不能仅以 reason 长度判断质量。
- `w3_harness.TEMPLATE_RESULT` 与 Trade 共用四字段 schema；当前 `w3.py` 只精确拒绝 `W3_TEMPLATE_READY`。可以收紧宿主验证并消除初始化/业务阶段歧义，不必先扩充提示词或重组研究材料。

适配验收必须包含真实工具调用与续轮。单次无工具成功样本、token 吞吐、首个 SSE 字节或提供方 TTFT 都不是首个有效交易结论。供应商路由应固定并记录实际 provider；仅优先排序不等于禁用 fallback，见 [OpenRouter 路由说明](https://learn.openrouter.ai/courses/control-routing/provider-selection)。

## 7. 双模型竞速：复用边界与正确性

### 7.1 历史双 Luna 实现回溯

11 月 16 日实现的 dual_consensus 仍可在当前 `w3_execution._trade_pair/_commit_pair`、`w3.run_trade_pair`、`w3_consensus.aggregate` 找到。两支独立 workspace/Thread/Job，共用输入；同方向才保留交易，NO_TRADE 与交易冲突时选 NO_TRADE，LONG/SHORT 冲突时编排形成 NO_TRADE。一致时偏向耗时更长的分支作为代表，Operations 仅一次。

当前并行包装使用 `asyncio.gather(..., return_exceptions=True)`，返回全部结果才 consume/save。B 先等待共享 `ready`；该事件在 A 编译出公共 prompt/schema/material 后置位，**不是等 A 推理完成**。但 `_trade_pair` 仍先按 A/B 循环准备 records，两支 `_run_phase` 都从同一个 case profile 取模型；不能保证准备阶段无串行延迟，也不支持现成的异构分支配置。

现有测试包括 `test_pair_wrapper_starts_b_before_a_finishes`、失败 B 不重跑已保存 A、重入一次提交/Operations 和已保存聚合恢复。这是复用基础，不是新版赛马测试已通过；本轮未运行这些测试。

### 7.2 本轮要求对应的新语义

| 先完成结果 | 另一支状态/结果 | 应有行为 |
|---|---|---|
| 有效 LONG/SHORT | 仍运行 | 原子记录赢家并释放一次隔离意图，不等另一支 |
| 有效 NO_TRADE | 仍运行 | 保存该支，继续等待另一支 |
| ACK/空值/非法 JSON/工具失败/超时 | 仍运行 | 标记该支失败或无效，不伪装 NO_TRADE，不拖住另一支 |
| 两支均有效 NO_TRADE | 均结束 | Case 得出 NO_TRADE |
| NO_TRADE + 一支失败/超时 | 均结束 | 无交易，并保留降级/失败事实，不能声称双模型一致 |
| 一支交易、另一支稍后相反交易 | 已有赢家 | 保留首个有效赢家，后到结果不改判、不再释放 |
| 两支几乎同时交易 | 均进入完成处理 | 由现有受保护事务顺序唯一选定，重复回调/恢复不改变赢家 |
| 截止线先到 | 尚无已提交赢家 | 记录过期，不产生可执行的新意图，保留模型/失败回执 |

“首个”应定义为宿主收到、校验通过并进入获胜提交的先后，不能使用不同供应商时钟或事后 Job finished_at 回溯换赢家。传输开始、首 token、初步 JSON 片段不是完整可交易结论。

复用现有阶段表、Job 幂等请求、paid receipt、写租约 fencing 和一次业务提交即可研究竞速，不需要先建一个中央仲裁服务。赢家、主阶段与意图应保持同一可靠提交边界；单纯内存 `winner=True` 或两支分别写 trade_intents 都不足以覆盖崩溃窗口。保存后的决策若因业务门禁暂不可释放，也应恢复同一结果，不能换另一支重试择优。

### 7.3 败支和 Operations 不能照搬旧共识收尾

旧共识提交时两支已经结束，所以释放非代表 Thread 是安全的。竞速赢家提交时败支可能仍在读 SSE/调用工具；不能直接复用“清 owner/归还 Thread”把运行资源交给别的 Case。异步有界取消、保存实际已完成结果、ACK、物理清理和重启恢复要继续沿 Worker 生命周期处理。

是立即取消败支，还是让其有界完成以获得质量对照，是隔离研究的重要变量。可以先记录两支完整结果帮助评估，测出的业务首意图时间仍取赢家；不能因为等败支采集结束，就把时间记到它完成。若取消，不能声称所有供应商已停止计费。

Operations 仍应只执行一次，以赢家 Thread/结果为依据；但当前 Operations 固定 Luna/default，DeepSeek 获胜后继续该 Thread 会再次发生跨模型切换，必须单独验证。不能让败支结果覆盖赢家的 PIN/WATCH/事实更新，也不能把 Operations 放回首个意图前等待。

### 7.4 竞速的业务代价

“任一模型交易即可输出”将原来的共识收敛变成交易触发并集，提升机会覆盖的同时，也可能增加误交易和方向冲突；GPT 较晚 NO_TRADE 不再否决 DeepSeek 的抢先交易。两模型错误及共享上游故障不独立，不能用错误概率相乘证明安全，也不能只看延时收益。

应单独统计赢家准确性、误交易/漏交易、LONG/SHORT 冲突、赢家模型占比、相比 Sol 单支提前多少、以及为了抢先增加了哪些错误。有效不只是 schema 合法，还要有实质业务结论；代码可验证协议，策略质量仍需真实样本评价。

## 8. Thread 准备、预热与非模型精简

### 8.1 当前预热已有什么，旧问题哪些不能照抄

现有三层需要区别：公共 Template 初始化；完成 Python/SDK 初始化的物理 Capsule；从公共模板派生、尚未归属 Case 的私有 READY Fork。只有最后一层可直接认领。它不含未来 Case 上下文，与用户排除的“预就绪业务上下文”不是同一设计；仍保持消息到达后冻结原有研究材料和版本。

11 月 17 日勘察记录过 126/126 MISS、双分支库存不足、压力下补货受抑等现象；它们是历史窗口，不是当前生产现状。当前源码已有 `allow_baseline()`、认领后 `_schedule_fill()`、resident reconcile、晚认领和将 READY 计入既有 warm 预算，默认 ready target 已为 6；不能按旧报告继续声称默认2或仍完全靠投机补货。

当前异构扩展仍有明确代码约束：

- `preparation_profile()` 固定 Sol/high/default；Template 兼容签名、configure 和 claim 都使用它，而业务 turn 可切换到 Luna/Sol。现有一份公共 Sol 前缀是有意设计，不能把 business turn model 当作 ready scope。
- `W3ReadySlots.configure()` 对相同入口、不同 active scope 会退役旧配置；`target()` 只区分 Sol 家族与其余模型。
- `_fill()` 对公共 resident 总数使用 active target 的最大值限制，而非各 profile 相加；保留相同预算有价值，但不保证每个新 profile 都有最低覆盖。
- 两支都命中空 Fork 才能把准备开销压到小量；“Job boot_already_ready”只证明 Job 启动前已经准备完，不能证明 Case 到达时库存命中。应测两支 bind→ready、claim kind 和 SDK send skew。

因此可以复用机制，但不能承诺零启动开销。优先研究同预算内的库存和兼容身份，避免为每 ticker 建两套常驻池。突发时缺货路径仍应正确、透明计时，不能把等待藏在统计起点之前。

### 8.2 非模型关键路径候选简化

| 位置 | 当前证据 | 可研究的精简方向 | 必须保留 |
|---|---|---|---|
| 新闻回调/正文 | 专用 SDK executor、正文并发槽、100ms socket 发送节奏、正文合并已有 | BroadTape 早期确定目标；共享正文；减少无关补偿请求前置 | IBKR pacing、callback 线程可运行、失败补偿与原始时间 |
| Capture→Live→BODY→Stream | A总760ms，真正原生全文校验5.39ms | 原生 FULL 的等价最短路径、批量物化/少交接、提交后唤醒 | 身份/FULL证据、耐久捕获、原子发布、ARTICLE_ONCE |
| Stream→Case | A约199ms | 复用现有即时 dispatch，减少扫描相位和不必要冻结 | Inbox/Case 幂等、控制状态、版本 pin、模式切换保护 |
| Case→W3 | 当前先 W1，再 route effect/stage/Job | 资格命中后直接进入现有 W3 边界，避免冻结仅W1/W2专用材料 | 不删 W3 所需 D1/D2、PIN/交易历史与输入快照 |
| 两支准备 | 共用 material，A先编译后B启动，record可能串行准备 | 一次准备共同不可变输入，独立异构 Thread 认领/dispatch | 分支 workspace/Thread 隔离、相同截止点/材料身份 |
| W3结果→意图 | A约357ms；原子事务不等后置Operations | 主阶段/赢家/意图短事务，编码在事务外，附属状态后置 | writer fencing、结果不可变、一次提交、恢复付费结果 |
| 意图→执行 | Delivery固定sleep(1)，Executor现有scan sleep(.2) | 第二阶段研究提交后通知+原扫描兜底 | 单owner、UNKNOWN reconcile、执行门禁、订单幂等 |

这张表是研究候选，不是已经测得的改造收益。源码已有大量直派、Future 续接、批量输入和短事务优化，不能把每个调用都当成待删除的冗余。IVA 缺少完整细粒度锁/CPU span，不能把组合窗口全称为 SQLite fsync 或锁竞争。

### 8.3 架构选择与普通工作流影响

候选一是在现有 Collector/Bus/Runtime 内冻结专线资格，以最短分支进入现有 W3 执行边界。候选二是在隔离实验中用薄适配器直接消费同样的已验证消息，复用 W3 Runner 和结果协议，用于测量内部各层成本。后者适合实验，但如果准备生产化仍须解决 Inbox/控制/恢复边界；不能为了少几百毫秒建立双份业务状态机。

现有能力更支持“复用状态与正确性、减少中间交接”的方向。没有证据需要 Redis/Kafka、新中央事务服务、新常驻竞速服务、每 ticker 模型池或跨 Case 复用对话历史。相反，仅提高线程数、减小 sleep、把所有 Fast 任务提到普通任务前，会增加共享 writer/CPU/网络压力，可能只是转嫁延迟。

异构并行会多一份真实模型调用、Thread/Native 资源、工具访问和清理负担，相比当前 source_fast 单支成本必然有增加可能。Ticker 白名单能限制范围，不能证明无影响。需要观察普通任务完成吞吐、排队、尾延时、预热命中、event-loop lag、SQLite busy/write持有、CPU/PSS/RSS、磁盘IO、swap、provider限流以及败支存活时长；不要只看 Fast Lane 自己的 P50。

## 9. 第一阶段隔离研究需要回答什么

本节给出可行性证据要求与实验变量，**不指定实施排期、发布步骤或最终开发结构**。本轮未执行这些实验。

### 9.1 隔离边界

真实消息可来自只读复制或独立采集；真实 Codex SDK 调用写入独立 DB、workspace、Thread/Job 命名空间。最终结果进入隔离意图 sink，不能写到生产 `trade_intents` 再依赖 Delivery “不启动”。测试进程不持有生产执行配置/账户控制权，不运行 Executor，不影响生产 checkpoint/发布去重。真实 Web 使用只读工具，保留现有材料组织。

`LocalTradeSink` 是已有输出边界，但仅选择这个类不足以证明端到端隔离；还需核对实际初始化的 journal、`output_permission`、Delivery 和执行适配器。也不能把 PAPER 下单当成“没有接入真实交易执行模块”。

历史回放用于固定输入质量对照，实时/录制消息用于到稿和工作流延时；模拟 Web 回放与真实 Web 调用应分组，不混算一张时效表。原有成果和付费回执保留，避免无目的重复测全部旧集。

### 9.2 需要覆盖的样本与正确性情形

| 研究面 | 最低应覆盖的变化 | 主要证据 |
|---|---|---|
| 准入/主体 | 白名单内外、IR/SEC/五类Wire、律所稿、竞争对手提及、联合/子公司/ADR | 正负样本及主体证据；误入/漏入率 |
| 同稿与修订 | BroadTape+ibkr_news+IR同稿、跨DJ频道、原稿修订、重连历史补偿 | 新闻/文章/Case/意图各层身份与发布数量 |
| DeepSeek适配 | 无工具、研究read、真实search/Web、多轮、Root/Fork模型切换 | 首次有效率、占位/空返回率、路由和工具轨迹 |
| 双支机制 | 两种返回先后、NO_TRADE先到、两支交易冲突、单支错/超时、同刻完成 | 赢家唯一、无早停NO_TRADE、首意图不等败支 |
| 预热 | 双HIT、单MISS、双MISS、冷启动、模板切换、突发到稿 | 两支真实send skew、bind→ready、热库存和资源 |
| 恢复 | 结果已到未落盘、赢家提交前/后崩溃、重复回调、ACK失败、取消中重启 | 不重复付费重派已保存结果，不重复输出，不误释放运行Thread |
| 截止线 | 默认关闭、精确发布时间、未知/未来时间、截止前后、重启 | 过期不变成NO_TRADE，不延长deadline |
| 普通工作流 | 常态/突发、有无专线成对窗口、相近输入和资源条件 | 普通P95/P99、吞吐、队列、错误、资源分位数 |

大量测试应包含多时段真实新闻和重复配对调用；不能由同一 IVA 复制很多次声称来源覆盖。低频真实新闻可以用录制重放做调度压力实验，但应单独标为工作流负载测试，不冒充自然 Publish 延时或独立市场事件。

### 9.3 指标与判读

- 分开报告 publication→callback、callback→body/stream、stream→W3实际发送、两支发送偏差、首个有效交易、意图提交和败支收尾。单次工具/模型调用及排队也要单列。
- 报 P50/P95/P99/最大值和样本量，按 source、模型、热命中、工具次数及负载分层；超时/429/空返回不从总样本中删除。有效尝试耗时与首次提交到成功/失败的总体耗时分别报告。
- 竞速收益与同样输入下 Sol 单支、DeepSeek 单支、异构双支配对比较；保留发送先后，不能把某模型晚启动后的完成时间误当模型慢。模型错误可能相关，统计不能假定独立。
- 非模型区间用互斥关键路径 span 或重叠区间并集计算；模型在等 Web 工具时还要区分工具耗时。不能从双支墙钟直接减两支总调用时长。
- 零重复意图、无效输出不当NO_TRADE、恢复不改赢家等是硬正确性条件；具体延时分位目标、普通任务可接受变化、误交易上限需要业务决策后才成为正式门槛。本报告不给尚无样本支撑的毫秒SLA。

## 10. 后续决策所需的剩余问题

| 问题 | 目前判断 | 最小补证方向 |
|---|---|---|
| DJ:N_PRL账户可用且早于证券新闻吗 | 未证实 | 只读确认NEWS合约/权限；同稿到稿配对 |
| 新专线是否覆盖FULL并绕过W2 | 需求存在语义待定 | 明确FULL/LIGHTWEIGHT准入和Policy边界 |
| 无W1后判断质量/重复交易如何 | 有输入依赖，风险真实 | 诚实跳过标记的固定输入对照及同事件多稿样本 |
| DeepSeek能稳定使用现有工具吗 | 单次成功，适配风险未关闭 | 身份一致、单一工具模式的真实多轮控制实验 |
| 双profile是否需要独立Root | 当前共享Sol；外部切换未充分适配 | 对比共享Root显式能力与独立兼容Root，不预先扩大池 |
| 竞速能带来多少净收益 | 未测得 | 发送时点对齐、首有效交易与误交易配对统计 |
| 普通工作流是否无退化 | 未测得 | 相近负载窗口、共享资源与尾延时对照 |
| 20秒实际下单是否可达 | 不能由第一阶段证明 | 第二阶段接执行后记录实际send与Broker回执 |

值得继续推进隔离研究的依据是：W1串行成本明确、已有完整双分支和耐久提交基础、原生全文可缩短通用交接、DeepSeek有快速成功样本。现在直接接真实执行的依据不足，原因是来源时效、异构Harness、竞速正确性和普通任务影响都尚未形成充分证据；这不要求引入更重架构，而要求先把现有机制的边界测清。

## 附录 A：源码与历史定位索引

路径均相对仓库根目录，函数名为主要稳定定位；行号仅对应本次工作区。

| 文件/位置 | 核查事项 |
|---|---|
| `src/doxagent/settings.py:32`、`persistent_runtime_v2/w3_models.py` | 来源名单、Sol/fast、公共准备profile |
| `persistent_runtime_v2/service.py:809,1096,2039`、`w4_config.py` | W4豁免、W1→W3路由、首次profile/mode冻结 |
| `persistent_runtime_v2/w3_context.py:27,97,411` | W1事件匹配、标签、输入强依赖 |
| `persistent_runtime_v2/w3_execution.py:369,521,637,750,846` | 阶段登记、双支、共识、提交、后置业务记录 |
| `persistent_runtime_v2/w3.py:692,748,1201,1634,1850` | READY配置/认领、并行包装、共享材料、ACK拦截 |
| `persistent_runtime_v2/w3_consensus.py`、`w3_threads.py` | 旧共识语义、阶段与Thread持久身份 |
| `codex_worker/w3_ready.py:74,137,141` | active scope迁移、target、公用库存上限 |
| `codex_worker/sdk_runtime.py:715,792`、`w3_harness.py` | Web/Search、模型/Fork传递、Lean/模板回执 |
| `message_bus_v2/ibkr_news.py:170,294,310,508` | tickNews、STK订阅、正文、SDK池与回调 |
| `message_bus_v2/ibkr_identity.py:11` | source受限DJ故事别名和正文规范化 |
| `message_bus_v2/newswire_sources.py:23`、`distribution.py`、`massive_relevance.py`、`relevance.py` | Wire已有入口、共享分发、行业相关性、JEV |
| `message_bus_v2/collection_plane/worker.py:515` | listing与回调观测时间优先级 |
| `message_bus_v2/deduplication.py`、`advanced_deduplication.py`、`distribution_repository.py:815` | 硬身份/近似抑制和原子发布 |
| `persistent_runtime_v2/trade_output.py:22,209,261`、`delivery_worker.py:21` | v6事件键缺口、Case幂等、12分钟、1秒轮询 |
| `trade_execution/worker.py:302`、`trade_execution/ibkr_session.py:543` | 执行扫描与实际placeOrder边界 |
| `tests/test_w3_consensus.py`、`tests/test_w3_fast_single.py` | 旧分支/恢复/冻结测试，非新版竞速验收 |
| `scripts/w3_press_release_latency.py:15,59,67` | 指定BaseTen模型、出站重写、Schema降级 |

上表省略共同前缀 `src/doxagent/` 的条目均位于该目录下。

历史对照：

- [v6 双任务发布](w3_v6_dual_main_release_20261116.md)：`c401cdc3b` 与 `27d8c0ab7`，提供独立分支/共识/一次Operations背景。
- [历史预热与Fork勘察](../dev_plan/workflow_v2/runtime_latency_warm_fork_and_fact_business_audit_20261117.md)：仅作为旧故障和演进背景，当前代码已有后续修复。
- [快速单任务实施](w3-fast-single-implementation-20261127.md)、[SDK172生产发布](w3-fast-single-sdk172-production-release-20261128.md)：来源快单与普通路径的演进。
- 当前相关历史还包括 `50679bfe8`（公共前缀/Harness）、`caee03d5c`（UTC/研究引导v2）、`41cc6d0d4`（Fork缓存亲和）；本报告以当前源码为准，不把历史发布记录自动升级为当前生产配置证明。

## 附录 B：本轮交付与未执行事项

本轮只新增本 Markdown 研究文档。未修改生产源码、测试、配置、提示词或交易行为；未发布、未调用模型、未接入执行、未对历史数据做清理。未修改 `changelog`：用户要求的重要代码变更本轮没有发生，且该文件已有他人未提交变更。

交付前核对本文相对链接、核心账本的区间计算与补测验收口径，并检查仓库差异；文档检查不代表上述候选优化已经通过功能/性能测试。
