# W3 首次请求剩余缓存空间与零命中专项排查

日期：2026-12-05，时间均为北京时间。状态：**排查、有限隔离验证与方案设计完成；未修改生产代码、配置、认证或路由，未部署或重启服务。** 分支 `codex/w3-remaining-cache-audit`，基于生产验收提交 `86f35b450`。

## 1. 结论与当前建议

1. **4,956.4 平均 Uncached 已能逐项闭合。** 除 187 公共消息尾部外，余下 4,769.4 = **4,713.4 Case JSON + 22 时间提醒 + 32 Root 回执 + 2 当前生成边界**。没有发现另一大段遗漏的 Harness、顶层 instructions 或重复工具定义。
2. 三个 COIN 的 ticker/Pins/Recent Trade/Contexts **逐值、逐序列化字节相同**，首个文本差异在**零基字符偏移9,925 / UTF-8字节偏移10,128**的 cutoff 分钟。约 2,312 个本地分词 Token 的共同开头位于同一 User 消息内部，**文本相同确实没有转化成可读取的 ticker 缓存**。
3. **当前不能建议直接拆消息上线。** 官方 Native/相同 OAuth 后端的单变量对照中，原样、双内容块、双 User 消息均只有 6,784 Cached，稳定字段均为 0。独立消息多提供一个边界，不保证此前在该边界写过缓存。稳定内容单独成为一次请求的末端后，同 Thread 续调用能缓存其中 2,015 Tokens，但跨 Fork 对照遇到全零，不能据此承诺跨 Case 收益。生产不采用额外模型调用来制造这个写入点。
4. 新生产样本 **58 Case / 75 Trade 响应**：首次 canonical 零值 **5/58（8.62%）**，另有 4 次降到 2,176；后续 **0/17** 零值。MU 的既有同 Turn 全零与新增隔离跨 Fork 全零，都连固定工具/公共业务项一起变零，不能用稳定字段分段问题解释。
5. **更支持疑似上游缓存可用性/路由或 Usage 计量异常，尚无已验证的客户端修复。** 五个指定 Issue 仍 open，已查讨论与相关最新源码/PR 未提供适用于本生产路径的可信修复。物理 KV 是否命中、计量是否正确仍需后端追踪，不能从客户端反推真实 Credits。

当前保持生产编排。可保留约 0.8k–1.0k/Case 的有条件 ticker 容量作为后续机会，但**本轮实验证实的跨 Case 新增 Cached 为 0**。不为此引入 ticker Root/READY 池、驻留进程、自动重试、预热或 Root 重建。

## 2. 证据范围、版本与计量

- 复用上轮五例生产验收的完整 attribution、canonical、Schema/工具指纹及三个 COIN 原始输入；新增只读快照在本轮隔离实验之前冻结于 **06:34:24**，Case 创建覆盖 **04:15:04–06:29:08**，58 例、16 ticker，57 Standard + 1 请求 Fast，均 Sol High、NO_TRADE。Operations 独立列示。
- 生产镜像仍为 Worker `5987089b6be1` / Scheduler `81a37fe14f50`，SDK/Native 0.172.0；Native 固定上游 `3d86e43b075adeba2193ec5c22ac92f55afd82e6` 加既有补丁。Root 仍为 `01a242b1-fc75-7771-ab70-768f5bce53ba`。全部 58 子 Thread 的独立 Session、Paginated 历史、父 Thread 与持久缓存锚点一致；全部 Trade Schema hash 相同，阶段 attempt 均为 0。
- 58/58 Case 有完整逐响应收据，75/75 Trade 响应覆盖；attribution 仅原窗口 **5/58 Case** 留存，**五个生产零值均没有 raw attribution**，后续请求也无 raw 归因。没有重新打开生产诊断。不能把这些缺口写成已排除的网络/后端原因。
- 新增定向读取 58 个已定位 canonical，合计 **8,189,238 字节**，全部成功取得首次 Case JSON；SQLite 只读、短 timeout、小缓存，没有遍历全部 rollout。没有读取或导出认证值、隐藏推理或私有路由 Token。
- 总量取逐响应收据并按 response_id 去重；不累计 Fork 继承历史。Cached 是 Input 子集，Reasoning 是 Output 子集。缺失/失败调用不记作零缓存。
- 一个计量限制必须保留：固定版 `codex-api/src/sse/responses.rs` 中，整个 `input_tokens_details` 若缺失，会默认产生 Cached=0；对象存在时 cached_tokens 本身是必需整数。因此生产表统计的是 **canonical 零值率**，没有 raw 的五例不能完全区分明确后端零值与整个详情对象缺失。MU 的 raw 总量及逐项归因均明确为零，排除了这一客户端缺字段解释。

## 3. 剩余未缓存输入完整拆解

### 3.1 上轮五例：后端计数精确对齐

|Case|首次 Input|Cached|Case 消息 Input / Cached|Uncached|
|---|---:|---:|---:|---:|
|COIN 04:15|10,381|6,784|3,354 / 0|3,597|
|INTC 04:23|9,874|6,784|2,847 / 0|3,090|
|COIN 04:24|11,463|6,784|4,436 / 0|4,679|
|SNOW 04:27|15,611|6,784|8,584 / 0|8,827|
|COIN 04:35|11,373|6,784|4,346 / 0|4,589|
|平均|11,740.4|6,784|**4,713.4 / 0**|**4,956.4**|

|未缓存组成|平均后端 Tokens|变化频率与处理判断|
|---|---:|---|
|整条 Case User JSON|4,713.4|内部既有稳定 Pins，也有每 Case 改变的消息/W1/时间/绑定；下表拆开|
|Root 公共业务消息未命中的部分|187|固定。实际边界归属不能仅凭总量断言；不是另一段业务数据|
|Root assistant 初始化回执|32|固定，但位于首次请求的既有可复用边界之后；不为 32 Token 改写原生历史|
|Developer 时间提醒|22|动态，承担实时交易时间约束，保留|
|当前生成项计入 Input 的边界|2|有的归于 assistant，有的归于 reasoning；不是再往 Output 加 2|
|合计|**4,956.4**|逐例求和也完全相等|

三个公共 Developer/工具部分与 text.format 在五例 attribution 中均获缓存；真实 Responses Lite 请求没有顶层 instructions。AGENTS/业务 Skill 没有重新重复加载，亦没有 Case 完整 exec 增量注入。

### 3.2 Case 消息内部：稳定容量主要是 Pins

后端只归因到消息/内容块，未返回 JSON 字段级分词。以下字段数使用 o200k_base 对实际序列化值分摊，**不是伪称后端字段归因**。校验结果：五例的正文分词 +4 恰好等于各自后端消息 Input；扩展 58 例也全部满足 `首次 Input = Case 正文分词 + 7,031`，与固定前缀和封装对齐。

|字段/值|五例平均分词 Tokens|58例平均|变化与缓存潜力|
|---|---:|---:|---|
|ticker|4|3.81|同 ticker 固定，量很小|
|pins|2,330|2,160.74|主要容量；同 ticker 42 个相邻对中 33 对完全相同|
|recent_trade|1|1|本样本全部为空列表，高重复率不代表有大块节省空间|
|contexts|15|15|均为 D1 名称/cutoff 元数据，不含 D1 正文|
|cutoff_at|21|21|每 Case 变，不能冻结或移入旧时刻|
|message|1,088.2|1,213.22|每 Case 变，完整新闻与时间信息必须保留|
|w1|1,112|333.69|每 Case 变；五例中的 SNOW 较大，不能套作总体均值|
|additional_tags|1|1|本样本为空，收益可忽略|
|外层 phase|5|—|固定阶段标记，保留|
|context_ref|43.2|—|Case 授权/研究绑定，动态且必要，不缩改身份或权限|
|output_fields|16|—|和 Structured Output Schema 重复；含键/分隔后整字段为 20，见 P2|
|instruction|26|—|研究相关性与分页约束，保留，不把工具约束当冗余删除|
|其余键名、分隔、分词衔接及消息封装余额|51|—|与后端消息总量对齐的余额|
|五例 Case 消息合计|**4,713.4**|—|包括约 2.35k 稳定字段值，也包括真正动态内容|

Pins 结构是 items/limit/used；每项包含 expires_at、message、pin_id、reason。它们是业务 Pin 的事实、有效期与关注理由，不是宿主工具目录，不能为节省 Tokens 删掉、陈旧复用或省略过期状态。扩展样本中 9/42 个同 ticker 相邻对的 Pins 有变化，必须用各 Case 的冻结快照重新判断。

## 4. 三个 COIN 为什么没有 ticker 缓存

实际顺序：`phase → input(ticker → pins → recent_trade → contexts → cutoff_at → message → w1 → additional_tags) → context_ref → output_fields → instruction`。没有顺序回退；同 ticker 的四个稳定字段字节完全相同。两对首次差异都是 cutoff 的分钟，零基字符偏移9,925，约 2,312 分词 Tokens 的共同开头。

但这整条内容只有 **一个 User 消息、一个 input_text 内容块**，三个 Case 的消息归因都为 Cached=0。没有证据表明 OAuth 在 JSON 字段或这个内部位置写过一个可复用前缀。

公开 Responses 文档区分缓存写入与查找：隐式写入在最新 eligible 消息末端，查找可考虑较早 eligible 消息。任意 JSON 内部/内容块结束并不自动得到写入；新增可查找终点也不等于已有缓存。它提供解释方向，**不等同于当前 Codex OAuth 后端的能力承诺**。[官方缓存指南](https://developers.openai.com/api/docs/guides/prompt-caching)

### 4.1 本轮实际 OAuth 单变量验证

使用相同生产 Native/SDK、官方原端点和认证后端，新审计 Root/子 Thread、独立 SDK/私有目录、相同 Sol High、Schema、工具、冻结 COIN 数据；没有代理、Header 改写或生产身份复用。临时容器 0.5 CPU / 1.5 GiB，结束后退出。只检查布局与缓存，不用诊断输出证明研判质量。

|布局，同两份 COIN 输入|两个首次 Input|两个 Cached|稳定内容归因|结论|
|---|---|---|---|---|
|原单消息 JSON|10,366 / 11,448|6,784 / 6,784|0 / 0|控制组|
|同一 User 消息两个 text 块|10,378 / 11,460|6,784 / 6,784|0 / 0|确认后端收到两个块，仍未新增缓存|
|两个独立 User 消息|10,382 / 11,464|6,784 / 6,784|2,302 / 0 Cached，两例相同|确认真实请求有两条 User 消息，仍无 ticker 收益|

原样/双块/双消息两例加权率为 **62.20% / 62.13% / 62.11%**；额外输入分别为每 Case +12 / +16。拆分保留全部字段，没有减少业务信息。

补充“写入点”对照：把稳定快照单独作为一次请求，再比较同 Thread 追加与另一独立 Fork 注入相同快照。

|请求|Input|Cached|关键归因|
|---|---:|---:|---|
|稳定快照单独请求|9,271|6,784|稳定项 2,302 / 0|
|另一 Fork，稳定 + 动态|11,430|**0**|连固定工具和公共业务都为 0，污染了跨 Fork 对照|
|原 Thread 追加动态|11,591|**8,960**|稳定项 2,302 中 **2,015** Cached；另复用 129 公共尾部和 32 ACK|

该结果证明稳定业务内容本身有缓存资格，且建立过合适末端后同 Thread 可以复用。它**没有证明跨 Case/Fork 可稳定复用**：跨 Fork 控制遇到全零，无法把其原因归为稳定消息 ID、缺写入点或后端可用性中的某一个。也不能把原 Thread 的 +2,176 当作生产跨 Case 收益。

本轮共 **12 个唯一生成响应**（含三个 Root、稳定末端控制），Input 118,535 / Cached 63,232 / Output 2,955，其中 Reasoning 113。一次本地 RPC 结果解析误用 BaseModel 导致前组在五个完成响应之后退出，未产生额外模型失败；这五条 raw Usage 仍齐全，但未导出 canonical/trace。后续用正确响应类型补齐对照，所有已消费响应均纳入，未把异常/缺数据记为零缓存。没有继续为复现概率扩大调用。

### 4.2 显式断点：尚无可用性证据，不能只补 Native 字段

复用本轮之前、同一 GPT-6.2 Sol / OAuth 后端的实测：显式 mode 请求 HTTP 400，`prompt_cache_options is not supported on this model`；单独标记内容块同样 400，`prompt_cache_breakpoint is not supported on this model`。证据为已有 `wire_baseline.jsonl` 与 `wire_lean.jsonl`，不是只查 SDK 类型。当前与最新读取的 Native common.rs 中 PromptCacheOptions 仍仅 ttl，没有这些字段。

公开 API 支持的“implicit + explicit 内容块断点”方向有价值，但**不能据此承诺 OAuth 支持**。本轮未重复这组同日已明确拒绝的调用，也未为尚无后端支持证据的字段定制 Native；不排除后端未来开通，立项前须重新确认。两个独立消息的实验通过现有 `thread/inject_items` 验证；不建议将这个额外历史写入 RPC直接接入生产，既未获缓存收益，又增加失败/恢复时的历史一致性处理。

## 5. 容量、实际收益与生产预期分开计算

|方案或条件|新增平均 Cached|首请求 Uncached 净减少|五例首次加权率|证据等级|
|---|---:|---:|---:|---|
|当前原样|0|0|57.78%|生产基线|
|仅双内容块|**0**|**-12**|折算约57.72%|隔离实测；输入变多|
|仅双 User 消息|**0**|**-16**|折算约57.70%|隔离实测；输入变多|
|若未来可靠支持稳定断点：五例按冷起步，仅两个重复 COIN 复用正文|约919.2|约903.2|约**65.52%**|容量模拟，不是当前能力|
|若五例所有 ticker 都已拥有可读取稳定前缀|约2,374|约2,358|约**77.90%**|全暖上限，不符合五例实际冷起步|
|删除重复 output_fields 字段|0|约20|约**57.88%**|离线分词差值，非扩大缓存|

容量模拟只计算稳定 JSON 正文，不再把原 187、ACK、同 Thread +2,176 叠加；消息封装开销按实际 +16 扣除。显式完整前缀将来若还能覆盖公共尾部，须重新实测，不能重复计入当前容量。

58 例扩展集有 42 个同 ticker 相邻对，33 对全稳定快照相同；若再排除本次零/部分命中的 Case，29 例有条件复用。按稳定正文分词模拟，新增 Cached **1,011.74/Case**、净减 Uncached **995.74/Case**，首次率由实际 **53.87%** 到约 **63.05%**。若额外要求相同快照相隔不超过 30 分钟，剩 24 例，分别约 **795.91 / 779.91 / 61.07%**。30 分钟只是容量分层假设，不是 OAuth 保证。

这些是“后端支持稳定断点且缓存可读”的容量，**当前生产预期新增 Cached 仍为未验证，已确认值是 0**。不能将潜在 ticker 容量、零值损失恢复与全暖上限机械相加。Pins 变化、首次出现、间隔、后端可用性都会降低实际收益。

## 6. 零值率、部分回落与潜在损失

### 6.1 新生产数据

|分组|响应|canonical零值|Input|Cached|Uncached|加权缓存率|
|---|---:|---:|---:|---:|---:|---:|
|首次 Trade / Standard|57|5（8.77%）|621,766|334,336|287,430|53.77%|
|首次 Trade / 请求 Fast|1|0|11,423|6,784|4,639|59.39%|
|首次合计|58|**5（8.62%）**|633,189|341,120|292,069|**53.87%**|
|同 Turn 后续 Trade / Standard|17|**0**|291,979|225,024|66,955|**77.07%**|
|Operations / Luna Max / Standard|58|4|1,072,708|124,416|948,292|11.60%|

Operations 的 Luna/Schema 切换是预期行为，其零值不直接归为 Sol Trade 的故障，也不计作本轮优化收益。Operations Output 95,060，其中 Reasoning 80,327；Trade 首次 Output 15,200 / Reasoning 1,388，后续 4,179 / 147。Root 一次冷初始化单列，不混入首次零值概率。后续 17 次来自 10 个 Case，最大 Input 27,377，没有超长 100k+ 上下文，0/17 不证明风险不存在。Fast 是请求档位，实际 served tier 未返回，不能给出服务分配结论。

首次 Cached 分布：**49×6,784、4×2,176、5×0**。因此“有缓存”比例 91.38% 仍会掩盖四次公共前缀部分回落；正常 6,784 仅49/58。

|零值时间|ticker|Input|距离前一 Trade 开始|当时已有其他 Trade Job 在运行|
|---|---|---:|---:|---:|
|05:15:47|CEG|10,975|507.30s|0|
|05:15:47|INTC|11,625|0.32s|1|
|05:33:23|INTC|9,755|210.80s|0|
|05:33:35|INTC|9,727|4.47s|1|
|06:21:22|IONQ|11,431|141.21s|0|

05:15:49 COHR、05:15:51 NBIS、05:37:31 SNOW、06:23:05 COIN 为2,176；其中既有突发并发，也有无并发样本。并发/后端热点可能相关，**不是已经证明的原因**；并发为0的零值也存在，不建议牺牲业务延迟强制串行。

以正常公共 Cached=6,784 为参照，五个零值潜在少复用 **33,920**；四个部分回落再少 **18,432**，合计 **52,352**。假设全部恢复正常公共前缀，首次 Cached 可到393,472、率62.14%，但这只是对照容量，不是已确认物理损失或可通过客户端追回的额度。五个生产零值缺少 raw 详情，也保留了计量歧义。

### 6.2 MU：已知的同 Turn 真零归因

|同一MU Turn内序号|Input|Cached|变化|
|---|---:|---:|---|
|1|8,036|6,784|首次正常公共命中|
|2|8,293|7,936|追加工具返回和时间提醒|
|3|12,141|**0**|同样追加工具返回和时间提醒|
|4|13,186|8,192|再次恢复部分长缓存|

四次相同模型、Schema hash、Root cache key；第2–4次真实 wire 都有 previous_response_id，只发新工具输出与后缀时间提醒，没有重发或修改旧 Developer/业务内容。固定版 ModelClient 只有非输入属性一致且旧输入+输出是新输入前缀时才走该增量路径。它支持可见历史未被改写的判断，不代表已经掌握后端物理缓存。

第三次 raw总 Cached=0，与逐项归因全零一致，包括不受工具结果/时间后缀影响的2,089工具项和4,500公共业务项；不是 SDK累计值、取错模型或只丢前一个assistant输出。用前次已命中的7,936或恢复值8,192作参照，潜在重复未缓存约 **7.9k–8.2k**，不把新增工具结果也算作此前可复用。该Case后续零值是1/3，只是选择性复现，不能当生产概率。

新隔离跨 Fork对照也有11,430/0，前后公共前缀可正常命中；保留了响应ID与归因，未在零值后自动重试。

### 6.3 排除矩阵与未确认事项

|因素|已有证据|判断边界|
|---|---|---|
|重复计量/继承累计|逐响应去重；MU raw总量与项和一致|已排除MU是UI或累计值计算错误；生产详情缺失歧义仍在|
|静态指令/工具/Schema变化|58例同Root/Schema；全部Input=Case正文分词+7031，canonical新增完整工具定义在后续Luna阶段；MU属性和旧前缀稳定|未发现自身组装变化造成全局零值；不声称已观察全部服务端隐藏配置|
|Case/ticker/time动态后缀|只改变后缀；正常样本仍有6784；MU全零连早期工具项也丢|能解释新增动态Input，不能单独解释全局归零|
|模型/推理/请求档位|五个生产零值均Sol High/Standard；MU同配置|已排除这些可见切换；实际served tier未知|
|Root重建、持久化锚点丢失|58个父Root及cache_affinity_session_id相同，Root只一次初始化|自身锚点未丢；不能由此保证后端实例/路由不变|
|进程切换|关闭诊断的计划内切换在04:37；首次零值在05:15以后，切换前后都有正常命中|不是简单“每次切进程必冷”；缺逐连接归因|
|WS重连/HTTP fallback/Turn State|MU零值走previous_response_id增量；源码已有turn-state捕获/回传；没有完整握手/连接代次导出|MU该模型请求不是HTTP全量路径；不能绝对排除重连、Token刷新或后端路由改变|
|并发/缓存存续|有突发簇，也有无并发、间隔仅数秒的退化；7–8分钟正常复用也存在|并发和副本缓存是候选；TTL/稀疏不能作为统一根因|
|上游缓存/Usage异常|同稳定前缀归零后恢复，与社区多客户端/双协议复现一致|更支持疑似上游问题，物理KV与计量异常仍不能区分|

## 7. 最新上游资料核对

读取的上游main为 `938b777722a8c3d2cd3c1f408015328d46e73122`，并与生产固定树核对相关 client/common 路径；没有把最新代码当作生产已经存在。

|资料|核实结果与适用范围|
|---|---|
|[Issue60379](https://github.com/openai/codex/issues/60379)|仍open。报告者给出同WS逐字相同完整请求的hit/0/hit，并有6.2 Sol、HTTP/SSE及带turn-state的续请求补充；讨论未给出已验证修复。是社区复现，非OpenAI已确认内部根因。|
|[Issue63302](https://github.com/openai/codex/issues/63302)|仍open；6.2 Sol HTTP /v1/responses相同前缀跟随工具输出后归零再恢复。端点/客户端不是W3 Codex OAuth，作独立旁证，不套用其概率。|
|[Issue47885](https://github.com/openai/codex/issues/47885)|仍open；旧版10万级续请求中报告少量冷回落/跨线程时间聚簇，重连相关但并非必要。阈值是低缓存而非纯0，与本轮统计定义不同。|
|[Issue61757](https://github.com/openai/codex/issues/61757)|仍open；较长上一Turn后首次冷回落及少量Turn内回落。本轮没有15–30分钟/100k+链路，不能以该报告解释所有W3零值。|
|[Issue62246](https://github.com/openai/codex/issues/62246)|仍open；指出6.2隐式边界可能落后assistant输出。可解释局部缺口，不能解释MU固定工具/公共业务全为0。|
|[PR64923](https://github.com/openai/codex/pull/64923)|增加HTTP fallback原因与状态码观测，不是缓存修复。|
|[PR63219](https://github.com/openai/codex/pull/63219)|默认省略逐项attribution，raw订阅保留；这是观测策略，不是零命中修复。不能为查缓存盲目升级。|

对比诊断在此前OAuth实验未提供可用解释。公开文档的 unavailable 既不表示hit也不表示miss，不能当作后端“确认无问题”。[官方诊断说明](https://developers.openai.com/api/docs/guides/prompt-caching/diagnostics)

本次限定在指定Issue讨论及相关源码/修复路径，没有发现可验证的客户端解法；不声称已经穷尽所有上游问题，也不为此继续大规模付费探测。

## 8. 执行粒度方案与优先级

### P0：当前不改生产；保留疑似上游事件证据

- 保持现有Root/READY/Fork、自然流量、模型和身份机制。零值不触发重试、预热或Root重建。
- 证据按response_id保存现有canonical、逐项归因、Schema/工具/前缀指纹；后续如再次做短期诊断，复用已有开关即可，不新建监控服务、全量wire抓取或状态表。
- 当前没有证据支持修改session-id、turn-state、Cookie或并发度。没有可靠修复前不定制这些机制，也不升级SDK赌命中改善。

### P1条件方案：后端确认显式断点可用后再开发

**前置门槛：相同生产认证后端接受字段，并在不同Case/Fork上实测新增稳定字段Cached；仅HTTP200或同Thread命中不够。当前门槛未满足，不启动此实现。**

最小落点：

1. `persistent_runtime_v2/w3.py::run_phase`：从现有完整冻结Task派生稳定快照（ticker/pins/recent_trade/contexts）和动态剩余字段。保留全部值；context_ref、cutoff、当前消息/W1只在动态块。宿主验证分区互斥且重组后与原input完全相等，禁止复用旧Case快照。
2. `codex_worker/schema.py` / `sdk_runtime.py`：沿既有请求增加可选稳定文本，使用SDK已经支持的两个TextInput，维持**同一User消息、同一Turn**，避免生产使用inject_items额外历史RPC。动态说明明确两个块合成同一个当前Case；工具/业务约束不删除，不升角色优先级。
3. Native `protocol/src/models.rs::ContentItem`、UserInput转内容的路径与 `codex-api/src/common.rs::PromptCacheOptions`：仅添加可选断点/mode透传或默认关闭的首块标记开关，保留原ttl和无配置行为；在稳定块末端标记，**保留implicit**以继续覆盖工具循环。使用既有manifest能力校验，不建立缓存管理系统。
4. 沿既有冻结版本发布；Root/Trade Schema、静态工具配置保持一致；Operations不改。审计仍保存完整原Task和实际两块结构，Resume/Fork序列化不得丢字段。不得用删除reasoning或改工具历史来换缓存。
5. 验收：至少两个ticker、稳定/变更Pins、冷首例/相同快照后例、独立SDK/私有目录、真实研究多轮与Fast/Standard；输出必须通过原业务Schema。分别核对稳定项Cached、每Case Uncached和后续命中；注入/恢复异常不重复交易。先隔离证明净收益，再提出生产迁移，拒绝无效字段时直接终止预检，不自动补发模型请求。

预计实现为现有组装/序列化路径的小扩展，无新池、进程或额外模型调用。收益只按第5节容量作为上限；业务风险主要是分块语义与恢复兼容，必须通过字段等价和多轮研究验证，而不是只验证NO_TRADE。若后端仍不支持，**停止该路线，不做兼容性大工程**。

### P2：可顺带删除20Token技术冗余，不单独迁移

`w3.py` 序列化Trade Task前移除 `output_fields`，只对下一已冻结输入版本生效。Structured Output Schema、required及宿主校验完全保留；Root和Operations不改，也不删除26Token的研究/分页约束。58例离线重分词均精确减少20。

新增Cached=0，首请求Input/Uncached约各减20；五例率约57.88%，58例率约53.97%。成本是一处组装与既有合同/Schema回归，业务风险低但仍要确认没有提示词引用该字段。收益仅约当前Uncached的0.4%，**不值得独立重建Root或另加配置抽象**；随下一次本来就要发布的冻结版本顺带处理。

不建议删Pins事实、时间提醒、context_ref，或为187/32Token改写Root原生历史。也不建议直接发布已实测无收益的消息拆分。

## 9. 证据索引与交付边界

证据目录：`artifacts/audits/w3_remaining_cache_20261205/`。重点为 recent-production.json、production-inputs.jsonl、analysis-summary.json、capacity-check.json，三组隔离响应 boundary/messages/write-boundary.jsonl、对应独立脚本，以及五个Issue/两个PR的读取快照。MU证据继续引用既有 `w3_lean_development_20261204/candidate.jsonl`；显式字段拒绝继续引用既有 `w3_context_lean_20261204/wire_*.jsonl`。

原始业务输入仅保存在本地审计目录；版本化证据用 input-fingerprints、probe-records 的哈希/计数/必要请求结构，未将完整业务输入加入提交。

原生产服务、配置、认证和路由保持不变。所有收益区分实际计数、分词容量、条件模拟和未验证生产预期，不计算Credits；本报告没有授权或实施任何生产修复。
