# W3 输入上下文精简与首次请求缓存优化：排查及开发执行方案

日期：2026-12-04，北京时间。状态：**源码勘察与隔离验证完成；本文件是待开发方案，未修改生产代码、配置、认证或缓存路由，未重启或发布服务。**

## 1. 结论与实施取舍

**7,808 Tokens 没有覆盖 W3 核心业务提示词。它是当前 Harness 组织方式下的缓存平台，不是模型缓存长度上限，也不能用流量稀疏解释。** 同版本 OAuth / Responses Lite 的生产前缀重放返回了逐输入项 `usage.attribution`：平台命中时，Root 业务消息 **4,505 Input / 0 Cached**；工具及 Developer Harness 获得缓存。这个结果补齐了上一轮只能看到总 Cached 的关键缺口。

本轮建议直接实施三项相互配合的小改动：

1. **W3 专用精简配置，并对齐 Root/READY/Trade 的静态工具契约。** 停止注入宿主 App 目录、系统 Skill 目录、多 Agent、交互问答、Shell/文件修改、图像生成、Goals 等无业务价值能力；保留 Research、Web、行情读取、异步等待和安全约束。
2. **对配置关不掉的工具，在现有 Native 注册入口增加一个默认关闭的 W3 精简开关。** 同时压缩 Code Mode 与 Web 的冗余说明；不建立新工具系统，不修改其他工作流。
3. **复用现有 `configuration_update`，增加 Schema 增量更新。** 保留 Root 的初始格式，把 Trade/Operations 的格式变化追加在对应新输入之前，避免在全量历史请求上重写顶层格式。该能力在当前 OAuth 后端的 HTTP、WS 均已返回正确结果；但它不是单独保证缓存命中的开关。

业务提示词保持原文、原 User 角色；模型继续 Sol High，Fast/Standard 路由不变；Operations 继续 Luna Max。沿用持久 Root、六个 READY、独立 Case 工作区、独立 Thread/Session、现有缓存锚点、Capsule、审计和 Resume。**不新增 ticker Root/READY 池、常驻进程、周期预热、模型请求代理或 Cookie 持久化。**

精简配置在官方端点直连中已经出现 **10,624/10,740** 的首次请求长命中，但同组另外两次为零，后续请求也出现零命中。因此目前可以确认“能够突破平台、可以缓存业务内容”，**不能确认“仅改配置就能稳定完成本轮目标”**。开发验收必须同时看每 Case 未缓存输入、业务消息实际 Cached、首次请求零命中与后续请求，不能只展示最好的一次缓存率。

## 2. 范围、生产基线与证据等级

### 2.1 复用的生产基线

复用[上一轮生产验收](C:/Users/WEIXUANXIE/Desktop/DoxAgent/docs/w3-persistent-cache-production-acceptance-20261204.md)，冻结时间为 12-04 **19:10:34**。该窗口含同一 Sol Root 下 **182 个 Case / 271 个 Trade 模型响应**，182 个独立 Capsule/SDK 生命周期；均 Sol High / Standard。Operations 为 182 个 Luna Max / Standard 响应，独立统计。

|生产 Trade 指标|首次请求|Turn 内后续请求|合计|
|---|---:|---:|---:|
|请求数|182|89|271|
|Input|4,188,900|2,515,847|6,704,747|
|Cached|1,335,168|2,115,968|3,451,136|
|Uncached|2,853,732|399,879|3,253,611|
|加权缓存率|31.87%|84.11%|51.47%|

首次请求 171/182 有缓存，全部为 7,808，11 次为零；占全部 Input 62.48%、Uncached 87.71%。每 Case 平均 Uncached **17,876.98**，平均首次 Input **23,015.93**。Operations Input 6,689,237 / Cached 1,403,136 / Uncached 5,286,101；不把 Operations 的收益算作本轮 Trade 优化成果。

窗口中 182 个结果全为 NO_TRADE，没有 Fast、LONG/SHORT 或真实交易释放样本。本轮没有重新扩大生产统计窗口，也没有把新的隔离请求混入该基线。

生产 SDK/Native 为 **0.172.0**，上游固定 `3d86e43b075adeba2193ec5c22ac92f55afd82e6`，Native SHA256 `d4ec337d6107c0e15e262714028004d6b4fbf8c34d271666299990029a73f842`。缓存锚点补丁已在生产验收，Root 为 `01a23e61-4df1-7913-93cf-8b4295796c97`。本轮继续使用该 Native 二进制做实验；源码对照固定版本及现有补丁，不以最新主干替代生产。

### 2.2 本轮新增证据的边界

- **生产实物：**上一轮保存的 Root/7 个 Case canonical 上下文、工具定义、world state、逐响应收据；另轻量定向导出 182 个首次业务输入，读取约 9.27 MB 的已定位记录，没有遍历整个 rollout 存储。
- **同版本真实 OAuth：**独立临时容器，0.5 CPU、1.5 GiB 内存上限，临时文件系统；只挂载只读模型目录与认证文件，认证不写入导出证据，不挂载生产工作区、Broker 或交易控制入口。
- **直连验证：**`direct_lean.jsonl`、`direct_trade.jsonl` 使用官方 Native 原始端点、原始 WS、自然产生的请求身份，逐响应 Native 收据核算。没有中间代理及 Header 修改。
- 直连控制使用短诊断后缀、简短诊断 base 和只读 sandbox，并非完整生产业务 Case 的逐字 A/B；研究验证另接真实 Research 实现。因此其输入长度只用于布局判断，不能直接当作生产每 Case 已节约量。
- **前缀/字段实验：**HTTP/WS 隔离转发器将 Native 生成的请求送往同一官方 OAuth 后端，测试生产冻结前缀、格式更新、显式断点。身份和认证沿用新建审计 Thread；仅修改明确记录的实验字段。冻结输入 ID 按后端要求移除。它能验证请求内容和后端返回，但不是对生产连接的无扰抓包。
- 早期 HTTP 转发器没有完整保留响应头且连接复用不同，**其中“跨 SDK 零命中”不能证明生产路由失效**。后续官方端点直连证明独立 SDK 能命中长前缀。无效控制及失败实验均保留，不作为正面结论。

原始请求仅保存可见输入、工具定义及 Usage，不保存认证值或隐藏推理；本地证据含私有业务数据，不应直接公开发布。审计脚本均为独立一次性工具，没有接入 Runtime。

## 3. P0：7,808 平台覆盖了什么，根因闭合到哪一层

### 3.1 真实输入顺序与规模

当前 Sol/Luna 使用 Responses Lite。Native 请求结构没有顶层 `instructions`；DoxAgent 的 `base_instructions` 进入 **Developer Message**，工具进入 Developer `additional_tools`。不能把公开 API 的顶层 `instructions` 计量规则直接套在这里。

下表是 Root 可见输入顺序。Token 数来自**冻结生产前缀在真实后端的 attribution**，不是字符除四；包含后端消息边界计量。复现 Root 首次总 Input **12,488**，与生产 Root 首次请求一致。

|顺序|实际内容 / 角色|后端 Input|缓存资格与当前表现|
|---|---|---:|---|
|1|Root `additional_tools` / Developer：functions、clock、collaboration|5,763|可以缓存；平台样本全项命中|
|2|DoxAgent 固定 base / Developer，400 字符|77|可以缓存；平台样本命中|
|3a|宿主系统 Skill 目录 / Developer content block|477|可以缓存；没有加载这些 Skill 正文的业务必要|
|3b|权限及安全边界 / Developer block|67|可以缓存，保留|
|3c|Collaboration Mode / Developer block|199|可以缓存，W3 不需要|
|3d|宿主 16 个 App/MCP namespace 目录 / Developer block|705|可以缓存，W3 不需要|
|4|Multi-agent role / Developer|474|平台样本只归因 363 Cached|
|5|禁用子 Agent 的通用说明 / Developer|56|平台样本未缓存；应由真实能力关闭替代|
|6|Root 环境 / User：cwd、日期、时区、文件系统|129|可变化，不应继续成为业务前置负担|
|7|完整 `trade.md` 加初始化 JSON / User|4,505|具备缓存资格；**平台样本 Cached=0**|
|请求字段|Root `text.format`（ready schema）|34|不是普通消息；格式变化会影响后端缓存组织|

另有少量控制 Token，总量按后端总 Usage 为准。**上一轮把合计 6,762 字符统称为 Skill 目录不够准确：它实际含 3a–3d 四部分，本表已拆开。**

Root 的 4,505 不是系统指令：业务内容作为 User 消息继承，当前 `world_state.agents_md={}`、`project_doc_max_bytes=0`，没有再加载项目 AGENTS 或历史 W3 Skill 正文。不能为了缓存把业务 User 提升到 Developer/System，改变其与安全规则的优先级。

Root 后续历史为工具调用/输出、Reasoning 项、`{"ready":true}` 等。生产 Root 为一次 Turn、两次模型请求，第一轮调用了时钟；第二轮才完成 ready。Case 首次请求在这些历史后还包含：

1. Case 工具增量：**完整新版 `functions.exec`**，真实重放归因约 6,466 Input；不是只追加 Web 的几行说明。
2. Case 环境更新及必要控制项；Case 私有 cwd 首次作为可见文本出现在此处，Root cwd 更早已在第 6 项出现。
3. Case User JSON：`phase → input → context_ref → output_fields → instruction`。`input` 当前先出现 ticker、cutoff、消息/W1，随后才是 pins、contexts、recent_trade。动态时刻与正文先于大块可重复业务内容。
4. `text.format` 从 Root ready schema 改为 Trade schema；High/Max 等控制另有 `configuration_update.reasoning`，不能与普通文本混为一谈。

Research 的 `context_ref`、Case/attempt 身份保持动态后缀；MCP 授权与 Capsule 身份属于工具执行边界，不应塞进静态工具描述或把它们统一成公共值。工具契约的名称、参数、说明、排序应稳定；业务 capability 本身仍每 Case 隔离。

### 3.2 平台样本的直接归因

`ws_unique.jsonl` 的 `cold_1`：Input **19,317** / Cached **7,808**，分配为：

|获缓存项|Cached|
|---|---:|
|Root 工具|5,763|
|固定 base|77|
|Skill + 权限 + Collaboration Mode + App 目录|1,448|
|Multi-agent role 的部分内容|363|
|当前 Trade `text.format`|157|
|合计|**7,808**|
|Root 业务消息 4,505 Input|**0**|
|Case 新 `functions.exec` 6,466 Input|**0**|

这里必须依靠 attribution，而不能将“7,808”当作 JSON 输入数组前 7,808 个线性 Token 的物理边界：后端还会渲染 Schema 和控制项，归因顺序不等于请求 JSON 序列化顺序。

### 3.3 单变量与组合对照

|对照|结果|可得结论|
|冻结生产前缀，独立 SDK，Fork 使用相同模板 cwd|相邻两次普通 Trade：0 → **18,944/19,206** Cached|不存在 7,808 固有上限；业务内容可以跨 Fork 缓存|
|其余脚本相同，Fork 改为各自私有 cwd|相邻两次：0 → **7,808/19,317**；业务 4,505/0|cwd/环境相关差异是当前布局的触发条件之一；不是同 Root 就一定共享整个前缀|
|只取消子线程可见环境消息|**7,808/19,182**，业务仍 0|删除一条环境文本不能单独解决|
|Root 与子线程都关闭可见环境消息|**7,808/19,053**，业务仍 0|不能把平台根因简化为 `<cwd>` 文本位置|
|只关闭 agents 与 multi_agent_v2|**4,992/18,126**，业务仍 0|移除多 Agent 可减输入，但不能单独保证业务缓存|
|完整精简配置，官方端点直连，独立 SDK/私有 cwd；小型同 Schema 控制|3 次首次均 **10,368/10,605**；后续 **10,496/10,639**|跨 SDK/私有工作区本身不必阻断长缓存|
|同上，改用真实 Trade Schema|3 次首次为 **0、0、10,624/10,740**；同 Thread 后续 0|组合可突破平台，但稳定性未通过；不能宣称配置即完成修复|
|生产形态 HTTP 控制，改业务后缀/环境后缀|平台 8,320 保持；改 Developer 后降到 6,016|平台依赖早期 Harness；业务修改未影响已有平台，符合业务尚未缓存|
|同一控制，保留原顶层格式并追加 `configuration_update.text.format`|两次 **13,056/22,009**；业务 4,505 中 **4,450** 获缓存|格式更新能在该布局下把业务纳入缓存|
|精简布局，再加格式更新|普通 **10,624/10,758**；更新 **10,496/10,810**|更新不是任何布局都更省；需要按实际 Uncached 选择|

这些是小样本条件性结果，未随机化重复到足以估计长期命中概率。**已经闭合：平台缓存范围、业务漏缓存、工具重定义负担、存在长前缀复用能力。尚未闭合：OAuth 后端为何在特定环境/Schema 组合下选择该断点，以及冷路由零命中的内部原因。** 没有服务器端断点诊断，就不把后端内部渲染、路由副本或 TTL 中任何一个推测写成确定根因。

曾尝试删除 workspace metadata 的控制实际 `removed=0`，字段原本不存在，属于无效实验，不作依据。`prompt_cache_diagnostics.comparison_response_id` 被接受但没有返回诊断，HTTP 200 也不能证明诊断功能可用。

开发选择是先移除有明确业务判断依据的负担，再用真正业务 attribution 验证新布局；**保留私有 Case cwd，不以共享工作目录绕过问题**。只有精简布局仍复现“业务 0 Cached”时，才用最多两组单变量对照定位剩余环境控制项；不修改生产 Header、身份、认证、路由 Cookie，不引入公共可写工作区。

## 4. P0：具体删什么，保留什么

### 4.1 业务判断

W3 是定向信息交易研判：需要读取当前消息、冻结 pins/recent_trade、D1/D2、定向 Web，以及必要行情；输出结构化方向意见。交易、Policy 更新、结果持久化、阶段调度、计时和故障恢复由宿主处理。**不需要通过 Shell 编程、修改文件、创建 Agent 团队、询问用户、维护长期 Goal、操作 Google/Gmail/桌面 App 或生成图像。**

因此不是把所有现有说明“压短”就结束：下列能力连同模型可见定义从源头移除。Code Mode JS 仍用于批量读取、保存 cursor、回显完整 Research 正文；它不是 Shell，必须保留。

|内容|当前量级|具体处理|业务依据 / 边界|
|---|---:|---|---|
|系统 Skill 目录及发现流程|477 后端 Token|关闭系统 bundled/host Skill 发现与说明|imagegen、openai-docs、skill creator/installer 不参与交易；不删除 `trade.md` 或 Research 业务约定|
|宿主 App/MCP namespace 目录|705 后端 Token|关闭 Apps 及目录注入|Space、Gmail、Drive、Calendar 等不属于 W3 Research；保留真正配置的 W3 MCP|
|Multi-agent role + mode + Collaboration Mode|729 后端 Token|关闭 agents/multi_agent_v2/模式说明|W3 已明确 max_subagents=0；消除“禁止调用却仍定义”的矛盾|
|collaboration 六工具|约 1,313 估算 Token|不注册|无需 spawn/send/wait/list/interrupt/followup|
|request_user_input / async / send_message_to_user_async|约 753 估算 Token|不注册|无人值守 Case 没有对话等待路径；宿主保存和展示结果|
|exec_command / write_stdin / apply_patch|约 750 估算 Token，位于 exec 内|不注册、不出现在 ALL_TOOLS|数据从受控 MCP/Web 取得；宿主写工作区、审计和业务状态|
|create/get/update_goal|约 617 估算 Token|关闭 Goals；移除说明与注册|Case 生命周期由 Runtime 管理|
|通用 MCP list/read resources 三工具|约 359 估算 Token|不注册|W3 有明确 `catalog/search/read`，不得借通用入口扩展到 Policy/Reference|
|clock 当前时间 + sleep|约 166 估算 Token|不注册|cutoff 与市场时点来自输入/market_view；现有 Native 时间提醒继续工作；PREPARING 是读取边界，无需主动 sleep 轮询|
|image_gen、view_image 本地文件|约 610 估算 Token|不注册|无图像创作或本地图片处理需求；仍保留 Web/PDF screenshot 研究能力|
|Root/Case 可见本机环境块|Root 129、Case 约 130 后端 Token|关闭自动环境文本|日期/业务时点使用 cutoff/行情，权限信息继续保留；实际 cwd 和工作区隔离不变|
|functions.exec 通用包装说明|约 1,203 估算 Token|压到 250–450 的实现预算|保留 await、工具发现、限量回显、cursor、store/load、wait、图片回显必要用法|
|新增 Web 说明|约 2,592 估算 Token，10,728 字符|压到 700–1,100 的实现预算|保留实际签名、引用/时间/来源/版权/不可信内容边界；删与 W3 无关的大量示例和 API|

估算使用 `o200k_base` 对单段 JSON/说明计数，不是后端精确值，段间边界也不同；**不能把本表所有估算与后端 attribution 直接相加**。压缩预算不是已经编译验证的新二进制结果。

Web 必须保留 search/open/click/find、PDF screenshot，及必要的 finance 查询，直至 `market_view` 的真实覆盖已验证。可从 W3 暴露契约删除天气、体育赛程、图片搜索、独立 time API，仍可用普通 Web 检索公司相关天气/体育事件。删除旅游餐厅推荐、OpenAI 产品使用、图像创作等无关示例；事实核验、证据截止、来源身份、原文不可信指令隔离仍保留。若原生 Web 只能整体注册，本阶段先精简说明，子能力过滤放到同一小补丁，不另做代理。

Code Mode 保留 `text/image/store/load/ALL_TOOLS` 及异步工具调用所需支持。删除 `audio/generatedImage` 和图像生成专用帮助；保留 `image` 以处理网页截图/PDF，不能把停用图像生成误做成停用图像理解。

**不删：**完整业务逻辑、四字段 Schema 与校验、FULL 模式/W2 数据、pins/recent_trade、Research cursor/receipt/截断恢复约定、market_view 时效与可用性边界、Native 计时提醒、冻结版本、工具授权、权限与安全说明、Case 隔离及幂等提交。182 个 LIGHTWEIGHT/NO_TRADE 样本不能证明这些内容无价值。

### 4.2 先用现成配置

在 [sdk_runtime.py](C:/DoxW3Cache/src/doxagent/codex_worker/sdk_runtime.py:453) 内，仅对**新 W3 精简 profile**设置；Root、READY、Trade 同源生成，Operations 继承相同研究能力但保留自身阶段契约：

```toml
agents.enabled = false
features.multi_agent_v2 = false
include_collaboration_mode_instructions = false
features.apps = false
include_apps_instructions = false
skills.include_instructions = false
skills.bundled.enabled = false
features.skip_host_skill_discovery = true
features.image_generation = false
features.shell_tool = false
features.view_image = false
include_environment_context = false
project_doc_max_bytes = 0
```

以上组合已经由同版本真实 OAuth 请求验证可运行。另由固定版本源码确认可用、应加入新 profile 后以最终 wire 复核的开关：

```toml
features.goals = false
features.sleep_tool = false
tools.experimental_request_user_input.enabled = false
tools.update_plan.enabled = false
features.send_message_to_user_async = false
```

现有 `features.multi_agent=false` 不能作为关闭新版多 Agent 的充分条件。也不能声称这些配置能去掉所有工具：模型目录允许的 async send/clock、apply_patch，以及通用 MCP resources 在当前注册逻辑中仍可能保留。

### 4.3 一个轻量 Native 开关补齐残留

修改 [tools/spec_plan.rs](C:/DoxW3Native/codex-rs/core/src/tools/spec_plan.rs:1336) 的现有注册分支，增加默认 `false` 的 `w3_lean_harness` 开关，复用现有配置与工具工厂；不引入通用插件框架或第二套调度。

- 在注册时排除上表中仍无法关闭的 apply_patch、通用资源、clock、ask/send 及其他非 W3 工具。不能仅删说明却让调用仍可执行，也不能只依赖模型遵守“不调用”。
- Code Mode 的模型可见投影与实际可执行工具集合使用同一过滤结果，`ALL_TOOLS` 不暴露已删除能力；保留真实 W3 Research 和 Web。压缩文字不伪造工具签名。
- 不全局编辑 `models_cache.json` 的工具能力；它影响其他流程并可能被刷新覆盖。
- 业务权限由现有 MCP scope、context_ref 与 Capsule 维持，不因精简而放宽。先保持现有容器/权限策略；不顺带重构 sandbox。
- Ops 继续用相同线程和 Luna Max；其原有业务输入、schema、宿主持久化及提交顺序不变。若 Operations 需要的工具不同，只保留其已有必要入口，不让 Trade 获得交易/写入能力。

该补丁以现有定制 Native 补丁方式管理，附最终二进制能力标识；不升级 SDK，不改 App Server 协议，不需要新服务。

## 5. P1：对齐工具、精简 Root、更新 Schema

### 5.1 对齐静态配置

当前根因明确的一项是 [w3.py](C:/DoxW3Cache/src/doxagent/persistent_runtime_v2/w3.py:1773) 对模板强制 `web_search=disabled`，Trade 为 live。Root 的 exec 描述 15,955 字符，Trade 26,683 字符，恰好追加 10,728 字符 Web 说明，后端因此重新输入整个 exec。上一轮干净对照实测首次 Input **少 3,979**，Root Input 一次性多 2,527。

新 profile 让 Root/READY/Trade 使用同一经过必要性审查的 Web 可见配置；Root 不执行 Web。同时规范化并比较：工具名称/Schema/说明/顺序、Code Mode 模式、模型工具能力、Agent/Apps/Skills、环境说明、输出格式策略、Research 契约版本。排除运行时授权值后计算现有兼容摘要，不以 SDK 对象相同代替工具相同。

W3 Research 的实际 MCP 启动仍放在 READY/Case 现有阶段，保持当前库存机制；**不为静态对齐提前读取公司资料或给 Root 配一个假的 Case context_ref**。当前可见 exec 重定义主要由 Web 引起；实施后如还发现 MCP 导致模型可见契约变化，优先稳定其只读公共签名与排序，把授权/URL/Case 值留在运行时配置。不要只为消除差异再启动一套 Root 专属 MCP 进程。

现有 SDK 禁用 `data/source_capture/o4_operations/d2_discovery` 的 W3 分支已清理 attempt-specific descriptors，应保留；不能让 Root 默认配置中的其他服务在新分支重新生效。验收要求新 Case 首次请求不再重复追加完整 exec，按可见契约 hash 而非随机 input item ID 比较。

### 5.2 Root 历史保留最小集合

|Root 项|决定|
|---|---|
|必要安全 Developer、精简工具契约、完整 trade.md User|保留|
|初始化 JSON|当前约 335 字符/87 估算 Token；先保留必要版本与 ready 指令，删文件导航/重读要求；不为几十 Token 设计历史重建|
|`{"ready":true}`|保留作为现有模板状态回执；后端继承约 11 Input|
|初始化时钟 exec 与工具输出|移除；业务初始化无需查时间|
|Root Reasoning 项|保留原生正常持久化；不伪造/手工剥离隐藏推理，不做自定义 rollout 压缩|
|AGENTS/Skill 自动发现及环境说明|按精简 profile 从源头关闭|

建议在 Native 现有请求构造增加可选 `tool_choice`，默认维持 auto。仅 Root 初始化用 **none**，**保持工具定义仍在请求中**；Trade 明确恢复 auto。这样避免初始化无价值工具调用，也不因 Root 不带定义再次引起 Case 重定义。隔离后端已验证 none 可用，但当前 Native 写死 auto，不能只在业务文字里假定已实现。

Root 继续用 Sol High / Standard 做一次必要模型初始化，正常持久化与 Fork。READY 仍只 Fork、准备 SDK/MCP；**每槽新增模型调用数为零**。原 Root 两请求 25,259 Input 的开销不全是可省业务成本；能直接消除的是额外一轮模型调用及其历史，最终按新 Root 实测，不能把 25,259 全算成节约。

自然 Case 流量维持缓存；缓存过期或一次 miss 不重建 Root/READY、不阻塞 Case。WS 的 `generate:false` 空请求实测只有 2 Input/0 Output，不含公共业务内容，不能称作业务预热。此次没有提出主动定时预热。

### 5.3 显式断点：本轮不实现

公开 [Prompt Caching 文档](https://developers.openai.com/api/docs/guides/prompt-caching.md) 描述显式断点及模式控制，但当前 Sol OAuth 实测：

- 设置 `prompt_cache_options.mode`：HTTP 400，`prompt_cache_options is not supported on this model`。
- 单独在输入项设置 `prompt_cache_breakpoint`：HTTP 400，`prompt_cache_breakpoint is not supported on this model`。

因此不把“给业务末端加断点”作为可部署方案，不继续为缺字段做无效适配，也不从公开 API 推断 OAuth 的 TTL、计费或隐式/显式断点共存行为。该结论限定本次认证后端、模型和版本，不推广成所有 OpenAI 产品都不支持。

### 5.4 Schema 增量：可实施的 Native 小扩展

公开 [Structured Outputs 文档](https://developers.openai.com/api/docs/guides/structured-outputs.md) 的位置化格式更新，在本次 OAuth HTTP/WS 已返回正确 Trade JSON；Luna Max 接受了同线程格式更新的兼容测试。**尚未完成真实 Operations schema 的端到端验证。**

当前 [protocol/models.rs](C:/DoxW3Native/codex-rs/protocol/src/models.rs:1409) 的 `ResponseItem::ConfigurationUpdate` 只有 reasoning。按现有机制扩展：

1. 增加可选 `text.format`，保持旧 reasoning 项反序列化兼容；不修改既有业务字段。
2. 依托已有 world state 保存初始输出格式及当前有效格式。Root 的 top-level ready format 保持不变；Trade/Operations schema 变化时，在该阶段新 User 输入前追加一次 `configuration_update.text.format`。每次工具后续请求不重复追加。
3. Fork、冷 Resume 与全量重发读现有状态；WS delta 仍能在正确顺序发送更新。不要只存在内存，也不要另建 Schema 状态表。
4. 必须同步修正 [client.rs](C:/DoxW3Native/codex-rs/core/src/client.rs:1253)：现有“相邻 configuration_update 只留最后一个”及“不支持 reasoning override 就过滤全部 configuration_update”会误删格式更新。最小处理是仅对纯 reasoning 更新做现有去重/过滤；含 text 的项按原顺序保留。
5. SDK/宿主按本次冻结业务 schema 校验最终 JSON。响应 envelope 的 `text.format` 仍可能显示初始格式，不能据此把有效 Trade 格式错判为 ready，或反过来接受错误输出。
6. 输出格式更新与 reasoning effort 更新各负其责；Trade High → Operations Luna Max 保持原策略，不因缓存把 reasoning、tier、模型强行一致。

本项是否默认开启由最终精简二进制的对照决定：同样私有 cwd、真实 Trade schema，比较“原生顶层格式变化”和“追加更新”的首次业务 Cached、零命中及后续 Uncached。**如果精简配置自身已稳定覆盖业务且更新无净收益，可以不启用格式更新；若更新造成后续退化则不发布该项。** 实现边界清晰，不把未知缓存问题扩大成重写生命周期。

## 6. P2：同 ticker 稳定业务内容的收益上限

182/182 首次业务输入均已覆盖，15 个 ticker、167 对同 ticker 相邻 Case。按规范化 JSON、`o200k_base` 估算：

|字段|每 Case 平均 Token|相邻完全相同 / 167|可重复 Token 总量|
|---|---:|---:|---:|
|pins|2,098.47|151|315,690|
|recent_trade|183.26|166|30,134|
|contexts|14|167|2,338|
|ticker|3.74|167|624|
|message|855.69|0|0|
|W1|233.15|0|0|
|cutoff_at|21|0|0|

除几乎为空的 tags 外，候选重复总量 **348,786**，折合 182 Case 每个 **1,916.41**，约为生产 Trade Uncached 的 **10.72%**。这是“所有这些重复都能复用”的内容上限，**不是已测缓存节约**；未控制 TTL、路由、断点及更早字段变化。当前并没有每 Case 内联大段相同 D1/D2，contexts 主要是名称/版本，不能虚构一项“大型公司背景缓存收益”。

最小实施为调整既有 `trade_input` JSON 字段顺序：稳定的 ticker、pins、recent_trade、contexts 在前，随后放 cutoff、message、W1、Case context_ref 等变化内容；保持同一 User 角色、完整内容、冻结版本与时点，不把旧 pins 当新数据。先解决全局业务前缀，再用 2–4 个已有相邻输入检验实际 Cached 是否延伸；无收益就不增加机制。

不新建 ticker Root/READY/常驻进程；不复用私有工作区；不缓存 Research 的过期返回值。显式断点当前不支持，字段重排不保证自动形成缓存边界。

## 7. 交易研究能力验证与尚未通过项

本轮没有只用生产 NO_TRADE 判断工具可删。选择历史人工金标 LONG 的 **MU-02-02**（HBM 2027 定价）和 **ADD-NBIS-CITI**（融资事件），在同版本 Sol High / Standard 下接入真实应用 `W3ResearchStore` 与 `ResearchMcp`，使用冻结 D1/D2、真实参数及分页契约。未挂载 Broker/生产数据库，禁用当前 Web 防止历史回放引入未来信息；缺少的历史 market_view 明确返回 UNAVAILABLE。

|隔离研究 Case|请求数|首次 Input / Cached / Uncached|后续 Input / Cached / Uncached|
|---|---:|---|---|
|MU-02-02|7|11,833 / 10,624 / 1,209|101,605 / 74,752 / 26,853|
|ADD-NBIS-CITI|5|14,827 / 10,624 / 4,203|72,471 / 67,584 / 4,887|

共 6 次 Research `read/catalog/search` 调用成功，返回 411–7,450 字节，正文实际进入模型。MU 后续一轮零缓存，其余多轮长命中；不能用其余请求掩盖该 miss。为确认读取能力，实验强制首步读一个已知 D2 对象，**这不是自然研究策略评估**。

两例最终均 NO_TRADE；时效信息精度及冻结行情不足影响判断。它们证明精简后研究工具可达、公共业务内容可缓存、多轮读取能完成，**不证明原 LONG 研判能力已经无损**。实现阶段必须补一例具有可用历史行情和充分时效依据的真实交易价值 Case，允许模型按业务规则自主选择；不得靠补造价格、缩短时效规则或强制 LONG 得到“通过”。

旧数据的 D2 `shell_id/expectation_id` 仅为生产读取格式补同义名称，没有改事实。早期工具审计包装把 `isError` 写错造成读取失败的 `functional_lean.jsonl` 不算功能通过；修正后的 `functional_lean_r2.jsonl` 才用于本节。Luna 测试使用小型 Trade 格式，只证明后端兼容，不能冒充完整 Operations 验收。

Web/PDF/行情的必要性已由业务逻辑确认，因此即使本轮未触发也保留。最终二进制还要各验一次定向 Web/PDF 与 market_view；当前测试不能证明 Web 精简签名实现已正确，因为本轮没有构建新二进制。

## 8. 开发任务、收益与验收

### 8.1 分步交付，不扩大架构

|顺序|实施文件 / 范围|交付与检查|成本 / 风险|
|---|---|---|---|
|1|`codex_worker/sdk_runtime.py`，`persistent_runtime_v2/w3.py`|新 W3 精简 profile；配置关闭目录/无关能力；Root Web 对齐；工具契约稳定摘要|小，约 0.5–1 人日；配置遗漏/静默残留由 wire 检查发现|
|2|Native `tools/spec_plan.rs`、现有 Code Mode/Web 说明构造|单一开关过滤残余工具；压缩说明；实际调度与可见定义一致|中小，约 1–2 人日；重点防止误删 Research/等待/PDF|
|3|Native protocol / world state / client|Root `tool_choice=none`；可选 Schema update；去重/过滤兼容及 Resume|中，约 1–2 人日；格式状态丢失是主要业务风险|
|4|`persistent_runtime_v2/w3_execution.py` 既有 compatibility/READY 签名；Native Usage 解析及 `codex_worker/turn_usage.py`|profile revision 纳入已有 JSON/摘要；有界 attribution 诊断|小，约 0.5–1 人日；不新建数据库表|
|5|`persistent_runtime_v2/w3.py` 的业务 JSON 构造|P2 稳定字段前置，小对照后决定保留|小；仅序列化顺序，不能改数据语义|

估计为实施量级，不是交期承诺。1–3 可以在一个精简开发分支完成，不需要额外服务。新增开关、兼容摘要、核心原因及实测值写入 `changelog`，保留既有 Native 补丁与能力探针模式。

诊断复用现有 Usage 链：[responses.rs](C:/DoxW3Native/codex-rs/codex-api/src/sse/responses.rs:125) 当前只提取总量，未保存后端 `usage.attribution`。在诊断开关下保留该可选数字结构，通过既有 `token_usage_record`/attempt sidecar 输出；附本次已发送 item ID 与角色、内容 hash 的有界映射，复用 Native 已有 ID 转换，不向模型插入诊断标签。仅采样少量 Case 的首次与一个后续请求，最多 128 项/32 KiB，超限标记 truncated，不保存全文、认证或隐藏推理；缺字段标记 unavailable，业务不因此失败。总量仍只用逐响应 Usage，不将 attribution 再求和叠入累计值。这样最终二进制可直接验业务覆盖，无需长期代理抓包或升级生成 SDK。

### 8.2 收益预算：分清实测、容量与目标

|优化|可用证据 / 预期|不能怎样解释|
|---|---|---|
|静态 Web 对齐|已测首次 Input −3,979；182 Case 对应 724,178 Input 容量|不是本轮已发生生产节约；Root 多一次性约 2,527 Input|
|业务消息进入首次缓存|约 4,505 Token/命中 Case；171 次对应 770,355 Cached 容量|不是自动减少 Input；只能减少 Uncached/增加 Cached|
|完整精简 Harness + 对齐|原生隔离布局首次约 10.7k；对生产形态估计可减总输入约 6–9k/Case，待同输入实测|多数原 Harness 已缓存，删除它不等于等量减少 Uncached；与 Web 对齐收益重叠|
|Root 无工具初始化|少一轮初始化模型请求及其后继历史|不能把 Root 全部 Input 当每 Case 节约|
|同 ticker 字段重排|内容上限约 1.92k/Case、当前 Uncached 的 10.72%|没有实际缓存延伸证据前不得写进预期到账收益|

仅以“Web 对齐减输入 + 已命中 171 个 Case 的业务消息改为缓存”做规划情景，约为现有 Trade Uncached 的 **45.93%**；这是不同测量条件下的理想组合容量，不能直接相加宣称因果实测，更不能与全部 Harness 删减再叠加。建议以同输入对照 **每 Case Uncached 降低 30%–45%** 为开发目标，生产实际结果另报；若达不到，要显示业务 attribution 与剩余未缓存项。

不反推真实 Credits，也不使用理论价目表冒充订阅额度。主要度量为 `(Input, Cached, Uncached, Output, Reasoning)`；Reasoning 已包含在 Output。若需要比较加权消耗，只用明确标注的参数情景 `W=Uncached+α×Cached+β×Output`，α/β 必须由认可的口径另行给定，不把 W 称为真实扣额。

### 8.3 最小但有效的验证

**静态检查与少量自动化：**工具注册/可见投影一致；W3 删除清单无残留；Research/Web/market_view/wait 仍可调用；格式更新前置、相邻 reasoning/text 不丢失；持久 Fork/冷 Resume/WS delta 保留有效格式与原缓存锚点。只写这些必要回归，不为文案删减逐句建测试。

**最终二进制隔离验收：**使用生产相同认证后端、0.172.0 SDK 和实际补丁集合；全部 Case 私有 cwd、独立 SDK。冻结同一业务提示词、同一 Case 输入、相同研究返回：

1. 新 Root 一次初始化，READY 补池零模型调用；实际请求不查时、不读文件、不执行无价值工具。
2. 同 Root 连续 3–4 个首次 Trade，真实 Trade schema，分别记录 zero/nonzero、业务 attribution、工具定义与首个变化位置；再验一次续请求，禁止只看单次最好值。
3. 用一组研究 Case 验 `catalog/search/read` 的发现、正文/receipt 和分页；另验必要 Web/PDF/market_view。补齐一例真实交易价值输入，不用大规模回测。
4. 同 Case Trade → Luna Max Operations，真实 Operations schema 与结果验证；冷 Resume 再做格式/身份检查，不重发已提交业务动作。
5. 对 Schema update 开/关做一个同输入控制；只将有净收益且后续不退化的一种纳入默认。

先设明确请求预算，建议单批最多 **20 个生成响应**，工具多轮触及预算立即停下记录缺口，不自动追加重试轮；本轮现有证据足以进入实现，不再继续扩张参数搜索。

**验收判据：**同输入首次总 Input 明显下降；长命中样本的 Root 业务消息 Cached 至少覆盖其 95%，不再停在“只有 Harness 命中”；稳定的工具契约不重复追加完整 exec；同时保留首次零命中样本。统计 Turn 内后续 Uncached 和每 Case 合计，不能以总缓存率超过某数值代替业务覆盖。对后续 84.11% 基线，还要检查删除缓存 Harness 导致分母变化，不把缓存率机械下降当成业务退化。

首个实现批次如仍出现业务 0 Cached，保留轻量 attribution 后只做针对性的格式/环境控制；不能宣布成功后把收益留待线上猜测。实现验收通过后，另行执行获授权的生产发布，用自然流量观察至少 20 个 Case、逐 Root/模型/tier 分层，保留冷启动和零命中，不新增测试交易。Fast 本轮无生产收益证据，发布前至少做一次隔离 Fast 配置/格式兼容；不得将 Standard 的命中概率写成 Fast 的结果。

### 8.4 迁移与回退设计

新 `w3_harness_profile_revision` 纳入现有 Root/READY compatibility 摘要，保存在已有 profile/slot JSON；不做新表或全量历史迁移。生成一个新 Sol Root，六槽 READY 按既有有界替换逻辑补齐，旧库存退休、已绑定 Case 按旧冻结 profile 完成。无需逐 ticker 建模板。

保留旧 Native/配置/Root 作为回退版本；新 Case 回退到旧兼容 profile，已执行 Case 不重新派发 Trade，提交与交易幂等仍归现有宿主。Schema 新字段对旧历史保持可读；回退路径不能让旧二进制直接读取含未知更新的活跃线程，已绑定线程由原版本完成或按既有故障策略收敛。

## 9. 证据目录与复算

本轮证据目录：[w3_context_lean_20261204](C:/Users/WEIXUANXIE/Desktop/DoxAgent/artifacts/audits/w3_context_lean_20261204)。核心文件：

- `ws_unique.jsonl`、`ws_control_r2.jsonl`：精确复现平台与 cwd 对照，含后端逐项 attribution。
- `wire_prod_prefix_r2.jsonl`：12,488 Token 冻结生产 Root 前缀及真实归因。
- `direct_lean.jsonl`、`direct_trade.jsonl`：不经代理的官方 Native 端点、独立 SDK、私有 Case 目录；优先用于判断实际缓存可用性。
- `wire_baseline.jsonl`、`wire_lean.jsonl`：格式更新、显式断点及前缀编辑控制；不得用早期 HTTP 转发器推断生产跨进程路由失败。
- `functional_lean_r2.jsonl`、`research_stdio.py`：真实 Research 实现的冻结输入读取、模型用量及结果。
- `case-inputs.jsonl`、`ticker-repeat-summary.json`：182 个 Case 的业务输入与同 ticker 重复量估算。
- `harness-inventory-estimate.json`、`nested-doc-inventory.json`：逐段估算清单；精确数优先使用后端 attribution。
- `summarize.py`、`experiment-summary.json`：本地复算、响应去重、文件 SHA256，不读取认证、不再发模型请求。

已留存 **99 个唯一返回 Usage 的响应**：其中 20 个为 2 Input/0 Output 的空 warmup，79 个为生成响应。合计 Input **1,242,810** / Cached **542,976** / Uncached **699,834** / Output **8,012** / Reasoning **3,301**。它们是本轮隔离排查本身的消耗，不是生产优化收益；含失败功能包装下已经发生的调用。没有 Usage 的错误及被覆盖的早期调试尝试无法完整还原，以上是可见收据下限，不记作零，也不反推 Credits。

最终只交付本方案与审计证据；生产修复、构建、迁移与发布尚未执行。
