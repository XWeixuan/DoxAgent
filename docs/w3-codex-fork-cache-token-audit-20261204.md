# W3 Codex SDK Fork 缓存与 Token 专项排查

日期：2026-12-04，北京时间。只读生产核查；未修复生产代码、升级 SDK、重启服务或调整业务规则。未估算真实 Credits。

**结论：值得优化，但不能把“Root + Fork”理解为已共享缓存。当前持久 Fork 没有继承 Root 的缓存路由；Sol 首次请求命中偏低。主要增长也不只在 Trade：Sol Trade 后的 Luna Operations 未缓存输入明显增加。顶层 `instructions` 永久不缓存不是当前 0.172 实现的主要问题。**

## 1. 生产版本、Fork 与实际请求机制

### 版本和调用链

- 实际 Worker 镜像：`sha256:b9cc2a7fc20786e583808f97d3fadbe9f3716c7042369153a72c28a9f16207b0`，2026-12-04 01:57:04 启动。
- Python `openai-codex`、`openai-codex-cli-bin`、定制 `codex-cli` 均为 **0.172.0**。Native 固定上游 `3d86e43b075adeba2193ec5c22ac92f55afd82e6`；两个运行二进制的实际 SHA256 均与构建 manifest 一致。`codex` 摘要为 `75a118a3…ffac`，host 为 `989024d7…94bc`。
- 认证为 **ChatGPT OAuth**，非 API Key；模型目录中 Luna 和 Sol 均为 `use_responses_lite=true`。W1/W4 API Credits 不在本轮统计范围。
- 路径：Scheduler 冻结 Case profile → W3 公共模板 → Worker READY → Capsule 子进程 → `AsyncCodex` → SDK 启动独立 `codex app-server` → `thread/start|fork|resume` → `turn/start` → Responses Lite 的 HTTP/WS 请求。
- 每个 Capsule 拥有自己的 SDK/App Server。`initialize()` 只启动、握手，不执行模型 Turn；READY 补池只 Fork 并准备 MCP，不等同于执行模型预热。
- **当前不是所有 W3 都同一配置**：SEC/IR 快来源为 Sol/high/Fast；LIGHTWEIGHT Sol 路由为 Sol/high/Standard；冻结的旧 Case 仍可为 Luna/max/Fast 双任务。Operations 统一 Luna/max/Standard。模板和 READY 准备 profile 仍为 Luna/max。

依据：实际部署源码快照 [`sdk_runtime.py`](../artifacts/audits/w3_cache_20261204/production/src/doxagent/codex_worker/sdk_runtime.py)、[`w3_models.py`](../artifacts/audits/w3_cache_20261204/production/src/doxagent/persistent_runtime_v2/w3_models.py)、[`w3_ready.py`](../artifacts/audits/w3_cache_20261204/production/src/doxagent/codex_worker/w3_ready.py)；版本、摘要和认证类型见 `aux_run.jsonl`、`details_run.jsonl`。

### Fork 类型与缓存身份

当前调用 `thread_fork(..., include_turns=False)`，**未传 `ephemeral`，未开启 prediction**。保留状态的 3,328 个相关 Thread 全部为 Paginated；Case rollout 的 `history_base` 指向模板，继承历史通过引用恢复，而非把整个父 JSONL 复制到每个子文件。`include_turns=False` 只排除 RPC 返回历史，不删除模型上下文，也不减少继承上下文的输入 Tokens。

|路径|请求体 `prompt_cache_key`|HTTP `session-id` / WS 握手 session|业务 Thread / metadata session|
|---|---|---|---|
|Root / 独立 Thread|自己的 Session|自己的 Session|自己|
|当前持久 Fork|子 Session|子 Session|子 Thread / 子 Session|
|ephemeral root Fork|父 Session|父 Session|仍是独立子 Thread / 子 Session|
|同 Thread 连续调用|原 Session|原 Session|原 Thread|
|持久 Thread 冷 Resume|保存的 Session|保存的 Session|原 Thread；连接重新建立|

该表由固定版本源码和同一实际 Native 的离线请求捕获交叉确认；**没有截获或修改生产 OAuth 请求**。离线捕获使用合成 provider；OAuth 后端效果另以真实 usage 验证。源码明确 ChatGPT Responses 亲和性由 session header 派生，不能只看 SDK 返回的 Thread ID、Fork 关系或相同正文。[固定版 client](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/core/src/client.rs#L789)

PR #44862 的机制已包含：ephemeral + root-agent + Forked history 才自动从历史 SessionMeta 取父缓存路由，真实身份另存 metadata。**当前持久 Fork 不触发它，加载父 Thread 也不会让普通 Fork 自动共享路由。** Capsule 的普通准备路径直接按父 ID Fork，通常没有先在自己的 App Server 中加载父 Thread。[PR](https://github.com/openai/codex/pull/44862)、[固定版继承条件](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/core/src/session/session.rs#L979)

Paginated 的 `load_for_fork` 会补入 canonical SessionMeta；本次离线验证中，父未加载的 ephemeral Fork 仍继承路由，不能将 Paginated 一概判为修复失效。进程更换会丢失连接和增量传输状态，但持久 Resume 从保存历史恢复 Session；这与“缓存必然命中”是两回事。[固定版 model_context](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/thread-store/src/local/model_context.rs#L98)

### Root 是否真正预热 Sol

否。公共 Root 的模型 Turn 使用 Luna；READY 的 Fork 本身没有执行 Sol 请求。Luna 的模型计算缓存不能当作 Sol 的模型缓存。即使给 Sol 新建 Root，若仍采用当前普通 Fork 的独立路由，也不能单靠这一步保证跨 Case 命中。

同 Root 的不同 ticker 可以共享继承的固定业务材料；ticker、cutoff、Case 输入、MCP 返回正文出现在后缀。实际复用还取决于模型、effort、工具定义/顺序、schema、服务档位、环境上下文和可匹配断点。不同 SDK 实例既不天然共享缓存，也不天然失去所有缓存。新公开 API 对 key 的说明已发生变化，不能代替此版本 OAuth 的路由和 usage 证据。[缓存指南](https://developers.openai.com/api/docs/guides/prompt-caching)

## 2. GPT-6.2 指令、公共前缀和 Turn 内缓存

### 顶层 instructions：已排除当前主路径

官方公开 Responses 文档确实规定 GPT-6.2 顶层 `instructions` 按未缓存输入计量，稳定前置 developer message 可缓存。但生产 0.172 的 `ResponsesApiRequest` **没有顶层 `instructions` 字段**：base instructions 变为前置 developer message；Responses Lite 工具以 developer `additional_tools` 形式进入 input。当前业务 base 文本约 400 字符，o200k_base 估算仅 73 Tokens。[官方规则](https://developers.openai.com/api/docs/guides/prompt-caching#how-prefix-matching-works)、[固定版请求构造](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/core/src/client.rs#L1292)

历史 0.159.3 的固定提交 `01fc69f…` 已区分 Responses Lite 和普通 Responses：前者把 base 放入 developer，后者仍可使用顶层 instructions。因此不能把当前路径推广到所有旧调用；保留数据没有旧请求逐字段 attribution。不过这个应用的自定义 base 很短，不能据此解释数万 Tokens 的缺口。

### 实际内容顺序和可避免的重复

- Root 加载固定业务 Skill/公共输入；AGENTS 为 user-role 上下文，宿主/权限/工具说明等为 developer。Skill 业务正文在模板 user 输入及工具读取历史中继承，**不是本轮建议降级或改写的 developer 指令**。
- Case 再追加环境 cwd、当前模型/模式说明、增量工具目录及动态 JSON。Case 中 `project_doc_max_bytes=0` 已避免常规重新自动注入完整 AGENTS；少数旧模板子线程仍出现短 AGENTS 更新。抽查未发现同一个完整 response item 被无故重复写入。
- 旧 Root 在 Sol Trade 时追加约 27,905 字符模型切换说明，Operations 切回 Luna 再追加约 17,948 字符；两者合计 o200k_base 估算约 **8,916 Tokens/Case**。这是模型/harness 说明，不是业务 Prompt 重复；不能直接删除而声称行为不变。12 月 4 日新 Root 的抽查已转为短 `model.instructions`，不能把旧 Root 的量套到全部当前流量。
- Operations 保留 Trade 历史，并追加阶段专用固定说明和本阶段输入。v6 投影已避免常规重发完整原新闻/D1/D2；但大篇 Trade 输入/工具历史仍会进入下一模型的上下文。**同 Thread 换模型并不复用上一模型的 KV 计算**，且模型/工具变化会追加说明。
- Elapsed 提醒在当前 Turn 内追加；跨 Turn 的过滤会使后续请求的投影不同。提醒本身约十几 Tokens，保留其既定时序职责；本轮不建议删除。
- 实际目录 MCP 业务工具为 catalog/search/read，market_view 关闭；另有 Codex/harness 和可延迟工具。不同模型的内置工具能力及更新并非完全相同，因此“业务 MCP 相同”不代表整个工具前缀相同。

固定内容原则上有缓存资格；**有资格不等于每次被计为 Cached**。未发现当前主路径存在因顶层 instructions 位置而必然始终未缓存的固定业务块。Case 新闻、时间戳、cwd、工具结果/顺序、输出 schema 和模型切换属于匹配约束；新的动态后缀没有可用匹配时仍需未缓存输入。prompt-only 工具/指令的 item ID 也由 Thread 范围的 UUIDv5 生成，但不能仅因 ID 不同断言渲染 Tokens 不同。本次生产没有逐字段 backend attribution，不能准确分摊每块内容的 Cached/Uncached。

### 断点与同 Turn 的实际表现

固定版本只表达 `prompt_cache_options.ttl`，未暴露新版 mode、显式 breakpoint、comparison diagnostics 或 prewarm 控制。因此不能把公开 API 的这些能力直接塞进 SDK config 并称为已支持。[请求类型](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/codex-api/src/common.rs#L402)

Sol Standard 的 344 对相邻 Turn 内请求中，`上一请求 Input - 本请求 Cached` 中位数 **102**；`上一请求 Input+Output - 本请求 Cached` 中位数 **224**。没有观察到每个后续请求固定损失数千业务指令 Tokens；存在少量硬 miss。Luna 2,404 对也表现为前一个 Input 基本复用、Output 未必全复用。因此 #62246 的现象不能直接当成本项目特有的 Sol 回归，更不能把该 Issue 的 6.1 对比替换为 Luna。[相关 Issue](https://github.com/openai/codex/issues/62246)

## 3. 历史 Token 消耗

### 数据范围和计量口径

- Job 水位：sequence `700951..876412`；创建时间 2026-11-24 08:00 至 2026-12-04 03:31 左右。采集是短连接分批读取，不是长事务的一致性快照。
- 共 19,327 个 W3 相关 Job；19,322 个可归属生产 Job、6,643 个生产 Case。**19,273/19,322（99.75%）有完整 native usage**；另 49 个失败/启动超时 Job 的消耗缺失，未填零。完整 usage 不代表所有重试失败响应都被后端报告。
- 从 state 按 ID 查找 12,660 个 Thread/Root，剩余 3,328 个可读 rollout 全部解析；其余已清理。分两批低优先级读取共约 800 MB，未扫描 5.1 GB history SQLite 正文；取得 8,049 条不同 response ID 的原生 usage 记录。历史首次请求统计受保留窗口影响，不能当成整个 10 天的无偏样本。
- 使用 `token_usage_record.payload.usage` 的每响应增量，按 response ID/Thread/Turn 去重，再与应用保存的 native Turn 累计核对；**零重复、零冲突、零累计不一致、零 Token 子集/总量约束错误**。Fork 继承的 thread totals 不作为新消耗，SDK `last` 也不当作整轮累计。
- Input 含 Cached；Uncached=Input−Cached。Reasoning 是 Output 子集；不额外加进 Total。cache-write 字段在保留回执中可见，但不替代上述口径，更不用于反推额度。[官方 Token Accounting](https://github.com/openai/symphony/blob/main/elixir/docs/token_accounting.md)

### Trade：每 Case 已观测累计均值

|模型 / Trade Tier|Case / Job|Input|Cached|Uncached|Output|Reasoning|
|---|---:|---:|---:|---:|---:|---:|
|Luna Max / Fast，原双任务|6,034 / 12,057|105,755|62,963|42,792|3,540|3,018|
|Sol High / Standard，单任务|587 / 587|62,294|27,687|34,607|552|190|
|Sol High / Fast，单任务|17 / 17|80,925|43,460|37,465|530|90|

表为实际观测总量，少量失败调用缺失使部分 Case 可能仅有下界。**不能据此说 Sol Trade 的每 Case 总 Tokens 必然增加**：Luna 原双任务与 Sol 单任务不等价。

按一个 Trade Job/Thread 计，Luna Uncached 均值为 21,426，Sol Standard 为 34,607，约 **+61.5%**。再按相同 ticker×source 单元、使用 Sol 频次重加权，559/587 个 Sol Case 有 Luna 参照：Uncached 为 **34,915 vs 23,954（+45.8%）**；Input 为 63,548 vs 66,981，Output 为 556 vs 2,003。此控制仍未消除运行模式、日期、Prompt/Root 和上下文复杂度差异，不是因果 A/B。

### 首次和后续请求分开

以下均为 Tokens 加权 `ΣCached/ΣInput`，不是每请求比率的简单平均。

|阶段 / 模型|保留首次回执 Job / 总 Job|首次命中率|首次 Cached=0|后续请求数 / 命中率|整个历史总体命中率|
|---|---:|---:|---:|---:|---:|
|Trade Luna Fast|2,728 / 12,057|24.69%|548（20.1%）|2,404 / 85.07%|59.54%|
|Trade Sol Standard|587 / 587|10.27%|333（56.7%）|344 / 87.96%|44.45%|
|Trade Sol Fast|8 / 17|0%|8（100%）|5 / 86.83%|53.70%|
|Operations Luna Standard|1,964 / 6,621|10.52%|868（44.2%）|2 / 92.85%|14.20%|

完整逐请求 Case 的请求次数，均值/中位数/P90/P95：Luna 双任务 **3.76/2/8/10**（1,355 Case）；Sol Standard **1.59/1/3/4**（587）；Sol Fast **1.63/1/3/3**（8）；Operations **1.00/1/1/1**（1,964）。这里只计有后端 usage 的已完成模型响应，未报告 usage 的失败网络尝试不可数。

同旧 Root 下，Luna 首次 24.69%，Sol Standard 10.49%；新 Root 的 Sol Standard 8.07%（67 个），并未因重建自动改善。Sol Standard 在相邻 Case 启动间隔 <10 秒时仍仅 11.84%，5–30 分钟为 8.72%；READY 年龄 <1 分钟也仅 10.98%。不是单纯长时间闲置才能出现 miss。ticker 从 SNOW 5.69% 到 MU 14.88% 等存在差异，但输入规模/并发/日期相互混杂，不能据此归因于 ticker 本身。完整 Root、ticker、generation 和间隔分层见附表。

### Operations 与完整 Case

Operations 均为 Luna Standard；按前序 Trade 模型分层：

|前序 Trade|有 usage Operations Job|Operations Input 均值|Operations Uncached 均值|Operations Output 均值|
|---|---:|---:|---:|---:|
|Luna|6,015|35,578|30,087|2,720|
|Sol|603|53,624|50,386|1,466|

Sol 后的 Operations Uncached 约 **+67.5%**，且 Output 下降。完整两阶段配对 Case 中，原 Luna 双 Trade+Operations（5,997 Case）Uncached 均值 **72,958**；Sol Standard Trade+Operations（587 Case）为 **85,027，+16.5%**，而总 Input 从 141,669 降至 116,011，Output 从 6,265 降至 2,024。说明“输入总量下降，但未缓存比例/重复处理增加”可以同时成立；仍不是实际 Credits 增幅。

全部五项 Token 的总量、均值、中位数、P90/P95，以及逐 Case 数据见 [统计附表](../artifacts/audits/w3_cache_20261204/statistics.md) 和 [CSV](../artifacts/audits/w3_cache_20261204/case_token_observations.csv)。

### Root、READY、重试与失败开销

窗口内两次真实公共模板初始化均为 Luna，共 Input **54,890**、Cached **24,960**、Uncached **29,930**、Output **707**、Reasoning **589**。其中新 Root 3 次请求，旧 Root 1 次。该成本独立于 Case，没有重复计入 Trade 表。

READY 库存准备未执行额外模型 Turn，不能把每次 Fork 都计成一次预热调用。另有 2 个 Trade canary Job（1 个失败 usage 缺失）和 1 个 Operations canary；已知成功调用 Input 合计 52,418、Cached 0、Output 41，独立于生产 Case。生产 49 个失败 Job 缺 usage；1 个发生基础设施恢复后成功的 Job 已含在总体，不能另凭恢复次数虚构消耗。无法恢复所有未返回 usage 的失败请求和已删除 rollout 的逐请求分布。

## 4. 隔离验证与仍未确认的问题

一次性容器使用实际 Worker 镜像、同版 SDK/Native、单独 CODEX_HOME、固定公共文本、相同 cwd、对应模型 effort、Standard 档位；没有业务 MCP、实盘数据或生产可写挂载。认证文件仅只读挂入并复制到临时 home，不导出内容，不改认证、请求身份或 OAuth 路由。离线结构验证无外网；真实实验共 **16 个短回复 Turn**。

|模式|Luna Cached / Input|Sol Cached / Input|
|---|---:|---:|
|Root 首轮|0 / 9,841|4,736 / 11,367|
|普通持久 Fork|0 / 9,906|4,736 / 11,391|
|父已加载 ephemeral Fork|0 / 9,907|11,264 / 11,392|
|prediction Fork|9,728 / 9,907|11,264 / 11,392|
|同 Thread 第二轮|9,728 / 9,906|11,264 / 11,391|
|独立 Thread|5,632 / 11,285|4,736 / 11,367|
|另一个 SDK 实例、父未加载的 ephemeral Fork|9,728 / 9,951|11,264 / 11,902|
|关闭原 SDK 后冷 Resume|0 / 9,948|0 / 11,414|

真实实验总计 Input **172,267**、Cached **94,080**、Output **250**、Reasoning **154**；与历史统计分开。每轮 SDK last 都与已知继承基线扣除后的累计差分一致，16/16 核对通过。工具基础上下文导致实际输入大于自定义公共文本；Luna 独立 Thread 的输入量也不同，说明相同公共文本/config 不保证不同生命周期下完整渲染前缀完全一致。

**证实**：普通 Fork 和优化模式有不同路由；Sol 的优化 Fork 在本次样本多命中约 6,528 Tokens，接近同 Thread 连续调用。**未证实**：每次 ephemeral 都命中（Luna 第一份即 miss）、生产长期节约比例、冷 Resume miss 的确切原因、物理重算量或订阅计量。两模型按固定顺序执行，各模式仅一个样本，不能把顺序效应排除。独立 Thread 部分命中也说明不同身份不意味着完全零复用。

冷 Resume 的保存身份按源码不变，离线也验证 header 不变；真实两次均零命中只证明存在首轮缺口，不能认定亲和身份丢失。公开 API diagnostics/显式断点是否被当前 OAuth/RLite 支持未作真实探测，因为该版本 SDK 请求类型未提供入口；本轮没有绕过 SDK 改写生产路由或鉴权。

用户给出的 #44716、#21796、#62312、#62109、#62246、#61757 均已读取。它们有不同版本、provider 和部分相互限制的实验描述；本报告只用它们定位检查点，没有把其测量值充当本项目证据。[Fork Issue](https://github.com/openai/codex/issues/44716)、[稳定 key Issue](https://github.com/openai/codex/issues/21796)、[instructions Issue](https://github.com/openai/codex/issues/62312)、[OAuth 限制说明](https://github.com/openai/codex/issues/62109)、[冷首轮 Issue](https://github.com/openai/codex/issues/61757)

## 5. 优化方案、优先级与最小范围

下表“节约”均指可能减少的 **Uncached Tokens / 增加 Cached Tokens**，不是 Input 总量或真实 Credits；生产没有实施 A/B，不能作节约承诺。

|优先级 / 方案|预期量级与证据|实现成本|业务风险 / 判断|
|---|---|---|---|
|P0：保留轻量逐响应 usage、首轮标记、Root/model/tier/generation|直接节约 0；解决 Luna 仅 22.6% 的逐请求留存覆盖|低|低；记录计数/哈希/身份，避免保存重复大正文|
|P1：研究**持久生命周期下**可支持的缓存亲和性继承|Sol 小实验 +6,528 Cached/首轮；生产预算可先按约 5–8k/Case 做假设，约当前 Trade Uncached 的 14–23%，待 A/B|中到高；当前 SDK 无普通持久 Fork 一键开关，需要受支持的上游能力或窄定制|中；必须保留独立 Thread、原幂等/租约/ACK/恢复，禁止只伪装 `session-id`|
|P1：约束 Root/Case 的模型和工具前缀差异，按目标模型验证暖公共前缀|旧 Root 切换说明约 8.9k/Case 是内容级上限，并非可全部删除或必为未缓存；新 Root 已变化|中|需连同 Operations 复核；只建 Sol 池但保留独立 Fork 路由可能收益很小，且增加初始化开销|
|P2：Operations 历史传递/阶段固定说明做精确去重评估|其均值 50.4k Uncached，是明显研究目标；缺逐字段归因，**暂不能给可靠节约量**|中到高|历史是 Operations 研判依据，删除/摘要/换独立线程均可能改变业务；先证明重复与等价性|
|P2：显式缓存断点、comparison diagnostics、prewarm|Turn 内常见缺口仅约百 Tokens；跨 Case 收益待验证|高；当前类型不支持，涉及上游适配及 OAuth 能力验证|不能照搬公开 API 字段；不建议本轮升级试错|
|不推荐直接替换：ephemeral Fork|本次 Sol 命中提升明显，但持久数据缺失|接入低，生命周期改造高|丢失进程后无法原样 Resume；现有审计、Operations 与故障恢复依赖持久 Thread。并发可分支，但结果归属/恢复需重做|
|不推荐直接替换：experimentalPredictionMode|本次命中接近 ephemeral，没有证明额外收益|高；SDK 高层不暴露，需低层协议|要求 ephemeral 和已加载父 Thread；禁止 cwd/model/config 等常规覆盖，继承状态并禁自动压缩，不适合当前跨 Capsule 准备路径|
|无需调整：把顶层 instructions 移到 developer|当前 0.172 已如此；预期额外节约 0|无|不要重复实施，也不要改变 AGENTS/Skill 的角色优先级|
|不推荐：把所有 Case 顺序塞入一个 Thread|短实验命中较好，但不能给可比生产收益|中|污染 Case 隔离、扩大上下文、阻塞并发与改变 Operations 历史，超出最小范围|

**建议的最小下一轮范围**：先补 W3 逐响应轻量计量；再仅围绕 `sdk_runtime` 的 Thread 准备/恢复及缓存亲和性做隔离实现与小样本验收，保留持久 Case Thread、现有 Trade/Operations 模型与职责、原 Prompt/Skill/权限、交易规则和并发语义。若受支持的持久亲和性方案尚不可用，维持当前生命周期，不以 ephemeral 快速替换。是否调整模型、Fast 档位或业务指令，本报告不提出生产变更。

本轮落地内容仅为报告、统计 CSV/JSON、只读采集与隔离实验脚本，并按仓库要求追加 changelog。原工作区已有大量改动，未拉取/切换/提交或覆盖它们。实验容器均已退出，生产容器镜像清单复核未变。
