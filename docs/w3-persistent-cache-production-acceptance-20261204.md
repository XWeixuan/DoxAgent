# W3 持久 Fork 缓存优化：生产运行验收

日期：2026-12-04。除原始证据文件外，本文时间均为北京时间（UTC+8）。统计冻结于 **19:10:34**，Worker Job 上界 `sequence=882241`。本轮只读生产；未修改生产代码、认证、路由或配置，未重启服务，也未提交交易或注入业务 Case。

## 1. 验收结论

**持久 Fork 缓存亲和性、独立业务身份、Sol Root、READY 补池及自然复用均已生效，建议保留当前发布。真实缓存改善已获得生产样本支持；“整个公共业务前缀已充分复用”尚不能判定通过。**

- 新 Root 下 182 个 Trade Case，分属 182 个独立 Capsule/SDK 生命周期；首次请求 **171/182（93.96%）** 有缓存，全部为 **7,808 Tokens**；11 个零命中。首次请求加权缓存率 **31.87%**，后续请求 **84.11%**，二者分开核算。
- 与发布前最近、业务合同完全相同的 67 个 Sol High Standard Case 相比，首次请求有缓存比例从 **28.36% → 93.96%**，加权缓存率从 **8.07% → 31.87%**。每 Case 平均未缓存输入 **28,499 → 17,877（-37.27%）**。后者同时受到输入长度、工具使用次数、Harness/Root 模型等变化影响，不能全部归因于缓存优化。输出及Reasoning减少是模型行为/任务组成的变化，缓存不会直接解释这些减少。
- 当前所有新 Case 首次请求命中均停在 7,808。已确认静态业务消息位于公共历史中，但尚无生产完整 wire/后端诊断能将这 7,808 精确映射到各消息，不能宣布业务指令全部缓存，也不能把剩余输入全部当作动态数据。
- **发现明确可减少的重复输入：Root 缺少 Web 定义，Trade 开启 Web 后重新追加整个 `functions.exec` 工具定义。** 同版本 OAuth 隔离对照中，对齐 Root/Trade Web 可见性使首次子请求 Input 少 **3,979 Tokens**，Root 初始化 Input 多 2,527。这是下一项优先的小改动方向，无需继续扩展 Fork Native。

所有 182 个 Case 的 Trade/Operations 均 COMMITTED、attempt=0，结果均 NO_TRADE。没有 LONG/SHORT 或真实下单样本，不能将本次验收扩大为交易质量或 broker 幂等性的全面验收。未估算实际 Credits。

## 2. 当前生产机制

### 版本与代码

|项目|核验结果|
|---|---|
|Python Codex SDK / Native|均为 0.172.0；上游固定 `3d86e43b075adeba2193ec5c22ac92f55afd82e6`|
|Worker|镜像 `5c191f4e9dae`，发布代码 `333a52404`；08:17:38 启动、重启计数 0、healthy|
|Scheduler|镜像 `699e18669461`，发布代码 `41cc6d0d4`；08:17:57 启动、重启计数 0|
|Native SHA256|`d4ec337d6107c0e15e262714028004d6b4fbf8c34d271666299990029a73f842`|
|配对 code-mode-host SHA256|`219eb1265524ec8161c6ee4880f8fb718c84d3234097dfa7b659ddd6f08d141e`|
|定制能力|`w3_persistent_fork_cache_affinity_v1=true`；缓存补丁 SHA `a5b9a5564a8ef58472a3e196294c355df3a920bd5ba74ddaa243fd3393520b8a`|
|认证后端|ChatGPT OAuth，存在 tokens、无 API key；只导出模式及字段存在性，不导出凭据值|
|模型目录|Sol/Luna 均 `use_responses_lite=true`，默认 verbosity=low；按实际 Turn 参数核对 High/Max，不采用目录默认推断|

两角色六个相关生产模块 SHA 已重新采集；与发布收据及 Worker 库存修正相符。源码位于镜像中，挂载没有覆盖应用代码。角色原有不同代码仍保留。没有把工作树最新代码直接当作生产代码。

### Root、READY 与身份

公共 Root 为 `01a23e61-4df1-7913-93cf-8b4295796c97`，08:08 建立，模型 **Sol High / Standard**；窗口内只有这一个新 Root 初始化 Job。READY 目标及实存均 **6 个 Sol**，Dispatcher healthy、settlements_pending=0。ROOT/READY 模型均通过源码、Job 参数、canonical 元数据交叉核对。

182 个业务子 Thread 的 canonical 头全部满足：自己的 `id/session_id` 不同；`forked_from_id` 与 `cache_affinity_session_id` 均指向上述 Root；`history_mode=paginated`，父历史边界一致（Root 26 条记录、103,671 字节）。当前 READY 抽查同样指向它，未出现新旧 Root 混池。子 Thread 没有变成 Ephemeral。

实际实现是复用上游 ModelClient 的 session override：W3 v6 开启 `experimental_inherit_fork_cache_affinity`，普通持久 Fork 保存父有效缓存锚点；冷 Resume 从本线程 canonical 元数据读回；业务 Thread/Session、Usage 和审计身份仍为各自子 Thread。默认 SessionDerived 策略下，请求体 `prompt_cache_key` 与 HTTP/WS 的 `session-id` 使用 Root 锚点，`thread-id`/Turn 元数据保留子身份。不是仅凭 SDK 返回 ID 推断，也没有临时伪造 Header。

**证据边界：**线上锚点与实际二进制/source 已核验；同二进制离线 HTTP 捕获确认上述字段分离，既有发布验收还覆盖 WS。生产没有留存每条完整 HTTP/WS 请求及 transport 类型，本轮不声称逐条抓到了生产 Header。实际跨 Capsule 命中率是机制有效的补充证据。当前观察期间没有 Worker 进程重启；不能据此声称做了新的线上故障冷恢复测试。

READY 准备只 Fork、准备 SDK/MCP，不执行每槽模型预热。08:08 Root 的唯一初始化 Turn 共 **2 次请求**：Input 25,259、Cached 12,416、Uncached 12,843、Output 71、Reasoning 31；第二请求 Cached=12,416。后续补池及 Worker 库存修正没有再次初始化 Root。该开销独立于 Case 表，不混入业务命中率。

### 自然流量是否足够

11 小时内 Root 不重建，最后一次零命中为 12:01:27，其后 **117 个 Case 首次请求连续命中**。按同 Root 上一次 Trade 创建时间计算：

|间隔|Case 数|有缓存|零命中|
|---|---:|---:|---:|
|该 Root 第一个 Case|1|0|1|
|≤1 分钟|92|87|5|
|1–5 分钟|42|41|1|
|5–15 分钟|42|38|4|
|15–30 分钟|3|3|0|
|>30 分钟|2|2|0|

最长间隔约 35 分钟。间隔来自 Job 创建时间，不能当成精确后端 cache write 时间。零命中也发生在相隔 0.12 秒、1.9 秒的请求中，**不能全部归因于 TTL**。这些数据支持自然流量持续复用及自行恢复，无需让缓存过期触发 Root/READY 重建。尚未覆盖数小时无流量或跨日恢复，不从公开 API 的 TTL 规定推断 OAuth 的有效期。

当前 11 个首次零命中即使全部恢复到现有 7,808 的上限，窗口最多再增加 Cached 85,888，约为当前 Trade Uncached 的 2.64%。在未定位短间隔 miss 前增加周期预热，收益依据不足。

## 3. Token 统计与发布前对照

### 样本及计量

|样本|时间范围|Trade Case / 请求|Operations Case / 请求|用途|
|---|---|---:|---:|---|
|发布后新 Root|12-04 08:28:50–19:05:48（两阶段）|182 / 271|182 / 182|主验收；全部 Sol High Trade、Luna Max Operations、Standard|
|发布前最近 Root `01a23d0e…`|12-04 01:58:22–03:30:40（Trade）|67 / 105|67 / 67|主对照；相同 `trade.md` 与初始化业务消息|
|发布前全部 Sol High Standard|12-03 06:35:13–12-04 03:30:40|587 / 931|不与主表合并|两个 Root，旧 Root 上下文不同，作总体敏感性参照|
|发布前相同钟点窗口|12-03 08:28:50–19:06:00|174 / 270|不与主表合并|旧 Root，控制时段但不能控制提示词版本|
|发布前 Sol High Fast|11-30 22:14:34–12-03 22:17:48|17 / 已知 8 Case 共13请求|不混入 Fast Trade|仅完整累计 Usage；逐请求覆盖 8/17|
|发布后 Fast Trade|本次冻结窗口|0 / 0|—|不能验收真实 Fast 收益或与 Standard 合并|

各表覆盖时间按Job.created_at，非请求完成时间。生产范围按已索引 Worker sequence 冻结，再用 attempt 名称独立复核，共370个 W3 Job，均 succeeded；其中新业务364、Root1、切换前旧 Root 的5个 Job。后5个不计入发布后新机制。没有只选有命中的 Case。发布后逐响应及精确 Usage 覆盖 **364/364 业务 Job（100%）**，另含 Root 1/1；共455个唯一响应，逐 Job 求和与 Native 汇总全部相符，无重复或冲突。

计量使用 Native `token_usage_record.usage` 的**逐响应增量**；sidecar 顺序及 `first_request` 均校验。主对照使用上一轮已保存的逐响应收据和精确 Usage，不重新扫描全部历史。按 `(thread_id,turn_id,response_id)` 去重，不加 Fork 继承的 thread totals，不再次叠加累计事件。`Uncached=Input−Cached`；Cached 属于 Input，Reasoning 属于 Output，Total 只为 Input+Output。这里的缓存率均为 `ΣCached/ΣInput`。

每 Case 首次请求单列，Turn 内后续请求单列；这两个主样本都只有一个 Trade Turn/Case，无重试 Turn 混淆。发布后请求数分布为：120个1次、42个2次、14个3次、5个4次、1个5次；均值1.489、中位1、P90/P95均3。

没有返回 Usage 的连接/后端失败无法还原 Token，不能当零；本窗口没有失败 Job 或可见重试阶段。served tier 不在可用收据内，Fast/Standard 指实际 SDK 请求参数。所有业务 Usage sidecar 均保留；Reasoning Summary 文件340/364，缺少的24个为 Trade Reasoning Output=0 的样本，不为补摘要增加模型调用。

### Trade：Sol High / Standard

发布后182个 Case：

|指标|累计|每 Case 均值|中位数|P90|P95|
|---|---:|---:|---:|---:|---:|
|Input|6,704,747|36,839.27|23,574.5|70,746.5|82,664.85|
|Cached Input|3,451,136|18,962.29|7,808|50,240|57,216|
|Uncached Input|3,253,611|17,876.98|16,053.5|23,676.4|26,093.4|
|Output|71,484|392.77|360|550.8|617.55|
|Reasoning Output|8,487|46.63|38.5|90.9|113.95|

发布前最近 Root 67个 Case：

|指标|累计|每 Case 均值|中位数|P90|P95|
|---|---:|---:|---:|---:|---:|
|Input|3,241,804|48,385.13|27,304|99,136.6|144,600.3|
|Cached Input|1,332,352|19,885.85|0|64,230.4|102,707.2|
|Uncached Input|1,909,452|28,499.28|26,750|38,080.8|41,034.5|
|Output|48,799|728.34|670|1,068.6|1,160.1|
|Reasoning Output|25,589|381.93|349|631.6|712.1|

|缓存分层|发布前最近 Root|发布后|
|---|---:|---:|
|首次请求数 / 有缓存数|67 / 19|182 / 171|
|首次 Input / Cached|1,839,221 / 148,352|4,188,900 / 1,335,168|
|首次加权缓存率|8.07%|31.87%|
|首次平均 Cached / Case|2,214|7,336|
|Turn 内后续请求数|38|89|
|后续 Input / Cached|1,402,583 / 1,184,000|2,515,847 / 2,115,968|
|后续加权缓存率|84.42%|84.11%|
|全部请求加权缓存率|41.10%|51.47%|

改善主要出现在跨 Case 的**首次请求命中概率**，而非后续请求命中率。首次平均 Cached 差约5,122 Tokens/Case，是样本差值，不能等同严格因果节约。后续命中率基本持平，也不能用84%掩盖首次仅32%的事实。

主对照与发布后 `trade.md` 文件 SHA 均为 `41d4a2b7d78ca02cf8fce5258f1444d3d6b1742f6fdd7cde36589aef00c5d62b`，Root 初始化完整业务消息 SHA 同为 `be37754682a2…`；比直接用旧 Luna Trade 作对照更可比。但此前 Root 用 Luna、Harness及工具目录有差异，两窗消息来源、ticker 和研究路径也不完全相同，不能把输入/输出/推理减少全部解释为本次改造。

广义587个发布前 Standard Case 首次命中率10.27%、后续87.96%、总体44.45%，平均 Uncached34,607；相同时段174个首次7.28%、后续87.07%、总体39.88%，平均Uncached34,716。方向一致，但上下文版本更不一致。17个历史Fast Case 的累计 Input1,375,724、Cached738,816、Uncached636,908、Output9,008、Reasoning1,529；已知8个 Case 的首次均未命中，不能拿这部分覆盖与发布后Standard推断速度档位优劣。

### Operations：Luna Max / Standard

保持同 Case 同一子 Thread 的 Trade→Operations 传递，182对均一致；模型变更不会共享 Sol 的物理 KV 缓存。同一个 Root 路由锚点可以承载不同模型各自的缓存，不应把它们的命中率混算。

发布后182个 Case（每 Case 1请求）：

|指标|累计|每 Case 均值|中位数|P90|P95|
|---|---:|---:|---:|---:|---:|
|Input|6,689,237|36,754.05|35,565|41,186.8|45,027.6|
|Cached Input|1,403,136|7,709.54|8,064|8,064|8,064|
|Uncached Input|5,286,101|29,044.51|27,580|33,912.4|37,070.75|
|Output|239,906|1,318.16|1,308|1,845.8|2,040.95|
|Reasoning Output|198,334|1,089.75|1,075.5|1,474|1,634.65|

发布前相同67个 Case（每 Case 1请求）：

|指标|累计|每 Case 均值|中位数|P90|P95|
|---|---:|---:|---:|---:|---:|
|Input|2,860,775|42,698.13|39,318|52,724.8|56,469.8|
|Cached Input|230,144|3,434.99|0|7,936|7,936|
|Uncached Input|2,630,631|39,263.15|38,762|49,751|55,212.7|
|Output|91,065|1,359.18|1,339|1,815|1,937.4|
|Reasoning Output|78,705|1,174.7|1,179|1,562.4|1,628.9|

Operations 首次/总体缓存率从8.04%到20.98%；发布后174/182有缓存，正命中均8,064。没有 Turn 内后续请求。这里只报告其连带表现，不调整 Operations 模型、上下文或业务逻辑，也不将它归入 Trade 节约。

### Root、ticker 与进程因素

发布后模型/tier/Root 只有一组：Sol High / Standard / `01a23e61…`，无法从单组估计 Fast、不同 Root 或不同服务进程版本的独立效应。182个 Case 对应182个不同 Capsule，`reused=0`；跨 SDK 生命周期仍能命中，说明收益不局限于同一 SDK 连接。

主要 ticker 的首次缓存率对照（旧/新 Case数；小样本只作描述）：

|ticker|旧/新样本|旧首次缓存率|新首次缓存率|
|---|---:|---:|---:|
|INTC|14 / 42|4.19%|30.86%|
|NBIS|12 / 41|16.97%|33.73%|
|MU|6 / 33|5.05%|34.40%|
|COIN|8 / 16|10.82%|33.15%|
|COHR|5 / 13|5.92%|34.75%|
|IONQ|7 / 6|7.60%|20.99%|

RKLB仅1/3样本，旧29.99%、新23.20%，不能声称每个ticker均提升。新样本的正命中大小完全相同，ticker主要影响输入长度及是否零命中；没有证据显示ticker在公共业务指令前被内联。完整ticker/Root分组与间隔明细见证据JSON。

## 4. 真实上下文顺序与缓存资格

### 当前实际布局

检查了新 Root、7个新 Case 的真实 canonical response items/world_state，以及旧 Root与2个旧 Case；取样包含最初零命中、不同ticker、同ticker及后期有后续工具请求的Case。父历史按Paginated边界一起读取，未把子文件当完整提示词。旧、新 Root 的公共业务消息相同。

|顺序|实际位置与内容|稳定性及缓存判断|
|---|---|---|
|1|`input` 中 role=developer 的 `additional_tools`；Root含functions、clock、collaboration|公共工具声明；Responses Lite下不是普通顶层`tools`列表。工具名字、描述、顺序均会影响渲染前缀|
|2|developer，400字符自定义base指令|工作区/冻结模板/能力边界；位于公共前部，可参与缓存。session_meta中另存同文是存储元数据，不是第二次模型输入|
|3|developer，6,762字符`skills_instructions`|宿主4项内置Skill目录、使用说明及16个App/MCP namespace描述；不是W3业务Skill正文。对同Root固定，无逐Case重复注入该完整目录的证据|
|4|developer，2,160字符multi_agent角色及271字符禁委派提示|Codex Harness层；Root公共固定。Operations切模型时会追加自己的模式/模型说明|
|5|user，427字符Root `environment_context`|Root模板cwd、shell、日期、UTC时区、filesystem根；含变量但在**同一Root**各Case继承内容相同，不应因看见路径就认定跨Case前缀已破坏|
|6|user，7,376字符|冻结`trade.md`业务正文加初始化JSON尾部；按当前实际版本加载一次，随后由Fork继承。可缓存的消息内容，不是顶层instructions|
|7|Root工具调用/输出、推理条目及assistant `{"ready":true}`|同Root历史固定，带有Root初始化路径/时间的工具输出也固定；这些是Root历史，不为各Case重新执行|
|8|developer增量更新提示（211字符）＋`additional_tools`|Trade重新定义functions.exec：Root描述15,955字符，Case为26,683字符，新增部分恰为Web文档；其余schema相同。7个真实Case的这一工具定义body哈希相同|
|9|user，437字符Case `environment_context`|**所比真实Case第一处语义内容差异**：`/data/workspaces/w3-ready-<unique>` cwd及filesystem root；发生在已继承业务正文之后。传输级item/thread IDs更早可能不同，不能与模型文本前缀混为一谈|
|10|developer，67字符namespace增量|新增`mcp__w3_research`；首请求没有把catalog/search/read/market_view全部schema正文再次铺开。它们通过现有deferred/Code Mode目录按需可用|
|11|user，Case JSON|开头即phase、input.ticker、cutoff_at，再到消息、研究/业务上下文、context_ref等；Case/ticker/时点等主要动态量在这里，已位于公共历史之后|
|12|developer，W3 elapsed提醒|当前Turn的时间提醒位于Case输入后；后续工具输出追加在更后。时间补丁排除其他Turn的旧W3 elapsed提醒，不把它提前插进公共业务正文|

**AGENTS/业务Skill没有重复加载问题。** 当前冻结资产采用`trade.md`单文件布局，Root及Fork/Resume设置`project_doc_max_bytes=0`；真实world_state的`agents_md={}`，选取工作区存在trade.md而没有W3 AGENTS/skill.md。源码旧注释提到“继承AGENTS和唯一Skill”是兼容旧布局的描述，不能当作当前请求事实。宿主Skill**目录**仍存在，与W3业务Skill是两回事；没有把目录中的全部SKILL.md正文都加载进来。

MCP授权Header、capsule身份和工具服务控制路径属于执行侧配置，不直接等于模型消息。取样工具定义正文没有嵌入w3-ready路径、Case ID或实际ticker；不会仅因不同Capsule授权值而必然截断这段可见前缀。以后若工具描述或目录含动态资源清单，则需另查。

### 顶层instructions、messages与工具必须分开

生产固定0.172.0的`ResponsesApiRequest`/WS结构**没有顶层instructions字段**；`build_prompt`在incremental-tools模式让base_instructions为空，真实base内容已通过前部developer消息持久化，避免每请求再加一份。SDK的`base_instructions`参数名称不能被误读成API顶层`instructions`。因此，没有证据表明W3正因“重复发送顶层instructions”而每轮固定按该公开规则计未缓存输入。

公开文档对GPT-6.2顶层instructions的未缓存计量、developer/message缓存和显式断点有说明；**这是公开Responses API规则，不是Codex OAuth计费合同**。[官方Prompt Caching文档](https://developers.openai.com/api/docs/guides/prompt-caching)

本轮OAuth实验以实际Cached返回确认：同Root的较长公共user参考消息可以被Fork复用；Schema变化也能导致一次miss，后续自然请求又能恢复。不能据此确定生产7,808恰好覆盖哪些消息，也不能用tokenizer粗算把它硬切到某段正文。取样统计的o200k估计只用于优化量级：业务初始化user消息约4,501 Tokens，宿主目录约1,444，均不是Sol后端精确分段Token证据。

当前Native缓存选项只建模TTL，输入text块也未透传显式断点；没有生产`comparison_response_id`诊断。公开诊断接口的存在不代表此OAuth路径已支持它。[官方Cache Diagnostics文档](https://developers.openai.com/api/docs/guides/prompt-caching/diagnostics)

### 真实记录与wire重放的边界

线上已有记录没有完整outbound wire。为核对组装，额外以当前配对二进制、生产Root历史的隔离副本、两份真实Case输入和真实Schema，在无网络容器向本地mock发出请求：确认公共业务user消息仍在前方、HTTP缓存身份分离、没有顶层instructions、Lite工具位于input。mock provider缺少OAuth的Web/Apps能力，确实产生了额外的宿主目录/MCP撤销提示，因此**不是生产wire逐字复刻**，不能用它证明生产工具集合或后端渲染的精确缓存切点。

由真实记录＋固定源码可确认：**没有发现ticker/Case时点/Case工作目录被放在公共业务正文前而提前破坏其可见文本前缀。** 然而，后端可缓存边界、Schema/metadata渲染、路由分片等仍可能影响命中。7,808的平台尚未单变量归因；“一定是初始developer块”“一定是路径”均暂属假设。

## 5. 本轮隔离验证

使用当前Worker镜像、SDK和Native配对产物，在只读根文件系统、独立临时CODEX_HOME、0.5CPU/1.5GiB限额的短生命周期容器中执行。OAuth凭据只读挂载、私有临时副本使用；无生产Thread写入，无交易MCP。模型保持Sol High / Standard，不降低推理强度。

### Schema边界：4个短Turn/4次响应

|请求|Input|Cached|结果|
|---|---:|---:|---|
|新Root种子|14,173|0|较长固定user参考信息，ready Schema|
|子A，同Schema|14,335|13,952|独立cwd/Case后缀，持久Fork共享|
|子B，改answer Schema|14,336|0|同Root，Schema切换后的首次请求miss|
|子C，沿用answer Schema|14,336|14,080|新Case可自然重新建立复用|

这既排除了“user消息天然不能缓存”的推断，也证明“Root已经Sol预热就保证Trade命中”不成立。生产Root用ready Schema，选取5个Trade Schema相同（文件SHA `f5559c3be442…`），两者不同；可以解释Root预热与首次Trade不完全兼容，但不能单独解释后来所有Case的7,808平台。

### Root/Trade工具可见性：另4个短Turn/4次响应

除Root `web_search`外保持同一隔离配置；两个子请求都开启Web，使用相同短Case文本及answer Schema。

|路径|Root Input|首次子请求 Input|子请求Cached|
|---|---:|---:|---:|
|Root disabled → 子 live|11,646|18,310|0|
|Root live → 子 live|14,173|14,331|0|

对齐工具后，Root多2,527、子请求少3,979（-21.73%）；这轮子请求均冷缓存，因此不能将其当成稳态缓存率A/B，只能确认真实OAuth下的输入重复成本。生产取样的工具定义差异与该变量一致。无需新增每READY模型调用。

本轮OAuth实验合计8次响应，均为15 Output/0 Reasoning；精确累计见`experiments-summary.json`。全部与生产统计分开，未使用模型大规模回测。额外无网络mock调用不代表真实Token消耗。

## 6. 建议、收益与最小变更范围

|优先级/方案|预期Token收益|实现成本|业务风险与建议|
|---|---|---|---|
|P0 保留已发布持久Fork＋Sol Root＋自然流量|生产已见首次有缓存比例28.36%→93.96%；不保证全部因果差值|无新增开发/资源|无需回退或切Ephemeral；保留独立Thread、审计与恢复|
|P1 对齐Root初始化与Trade的静态Web可见性|隔离首次Input实测-3,979；按182个首次请求同量级约0.72M Input潜力，**不是已发生的生产节约**；Cached/Uncached拆分需生产复验，后续请求可能同样减少重复|低；优先现有SDK配置分支/Root兼容标识的小改动，不增Native缓存管理层|保持Trade权限、业务消息角色/内容和Root ready协议；Root可能改变初始化工具行为，先用原输出校验隔离验证；只在正常Root迁移时更新，READY仍无模型调用|
|P1 对下一批2–3个隔离同Root请求保存白名单请求结构/hash，并核对平台边界|诊断本身不节约；闭合7,808是否覆盖业务正文及工具重复的精确位置|低；仅模型、tier、schema/tool/input项hash、role、长度、cache结果；不存认证或隐性推理|当前不能凭API文档认定OAuth切点；先做这一步，避免无效的提示词重排|
|P2 业务静态user内容末端显式断点/保留Schema前缀的追加更新（条件方案）|若确认当前业务段未命中，约4k Tokens/首次Case为候选量级；必须通过相同OAuth路径A/B，不叠加已实现收益|中；0.172.0没有现成透传，需要小范围Native类型/编码支持与能力验证|保持user角色与顺序；不能为缓存直接把trade.md提升成developer，也不能把Root ready输出改成交易输出。OAuth支持性和净收益未验证前不发布|
|P2 缩窄与W3无关的宿主Skill/App目录|目录约1.4k估算Tokens/请求，主要已处于可复用公共前部；减少总输入多于未缓存输入，净收益小于看起来的总字数|低至中；优先已有能力开关/目录过滤，不另建加载系统|包含16个非W3 namespace描述不等于已经访问账号；须保留W3必需工具及审计能力，不删业务Skill或改变规则|
|暂缓 周期预热、12h TTL、逐READY Sol调用|修复现有11个miss的理论上限仅85,888 Cached/窗口；主动调用还会增加输入/输出|额外运行成本、维护与干扰|自然流量已足够；短间隔也miss，无证据支持当前加入|
|不采用 为缓存改Ephemeral/降模型或强度/改Operations|当前持久方案已工作，切换没有明确新增收益|迁移和审计成本更高|没有技术必要；保持Sol High、现有Fast路由与Luna Max Operations|

**建议最小下一步：只做Root静态Web配置对齐及小样本复验。** 先确认首次请求不再追加整份functions.exec定义、总Input下降，再比较首次Cached；若7,808平台仍限制公共业务段，才进入断点/Schema更新的Native验证。本轮不实施上述优化，不新增常驻服务、定时任务或业务依赖。

收尾复核（19:38:26）：同Root、Sol READY=6、Dispatcher正常且无待settlement；冻结后新增14个W3 Job均succeeded。这14个未混入前述冻结统计。现有54条历史退役待处理记录未在本轮清理；未将其误报为本次新增故障。

## 7. 证据与复现

- 生产原始轻量快照、逐响应与Case CSV、全部分组分布、源文件SHA、覆盖交叉核对：`C:/DoxW3Cache/artifacts/audits/w3_cache_acceptance_20261204/`。主要文件为`production-snapshot.json`、`production-source-check.json`、`coverage-crosscheck.json`、`summary.json`、`requests.csv`、`case-tokens.csv`。
- 上下文证据为`context-selected.jsonl`及`context-summary.json`；仅取指定线程/父线程、小文件上限，未扫描全部rollout。包含业务输入的原始证据留在本机，不作为公开日志或自动上传Git。
- `boundary_live.jsonl`、`alignment_live.jsonl`及`experiments-summary.json`保留8个OAuth响应的精确Usage；`history_offline.jsonl`与mock记录用于组装核对，不能混入生产或真实Usage。
- 发布前依据复用已有`C:/Users/WEIXUANXIE/Desktop/DoxAgent/artifacts/audits/w3_cache_20261204/jobs_normalized.json`及其收据/manifest；发布依据为`docs/w3-persistent-cache-production-release-20261204.md`和原发布收据。
- 源码定位：[当前W3配置](C:/DoxW3Cache/src/doxagent/codex_worker/sdk_runtime.py:704)、[当前业务提示装配](C:/DoxW3Cache/src/doxagent/persistent_runtime_v2/w3.py:1613)、[定制缓存补丁](C:/DoxW3Cache/deploy/codex-patches/persistent-fork-cache-0.172.0.patch:164)；上游固定版本的[ModelClient](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/core/src/client.rs#L790)、[请求类型](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/codex-api/src/common.rs#L408)和[增量Prompt构建](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/core/src/session/turn.rs#L1969)。
- 本轮分析脚本`analyze.py`可在本机重新生成统计，断言逐响应增量和Job精确Usage一致；未修改或运行生产业务测试。远端读取使用只读SQLite、限定sequence/Thread、指定audit文件，只有低限额短期实验容器新增资源占用。
