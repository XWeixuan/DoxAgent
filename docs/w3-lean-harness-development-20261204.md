# W3 上下文精简与首次缓存优化：开发验收

开始日期：2026-12-04；完成日期：2026-12-05，均为北京时间。工作树 `C:\DoxW3Cache`，分支 `codex/w3-lean-harness`。

**开发与小规模真实 OAuth 隔离验收完成。** 开发验收时未发布生产；2026-12-05 已完成后续发布，详见 [生产发布验收](w3-lean-harness-production-release-20261205.md)。 组合优化已使首次子请求中的公共业务消息从此前平台样本的 **4,505 Input / 0 Cached**，变为 **4,500 Input / 4,371 Cached（97.13%）**。结果来自后端逐项 attribution，不是总量反推。短诊断与两类冻结研究 Case 均获得这段公共缓存；不能把隔离整体缓存率直接作为生产收益。

## 实际实现与必要性取舍

|内容|具体处理与保留边界|
|---|---|
|宿主 Apps、Skill、AGENTS 目录|关闭宿主 Apps/Skill 发现及说明，保持 `project_doc_max_bytes=0`。W3 业务仅加载冻结的 trade.md，原文和 User 角色不变；不删除权限/安全说明。|
|多 Agent、交互与规划工具|关闭 Agent/Collaboration、问答、异步用户消息、计划、Goals/sleep。W3 单主体流程无需这些能力；时间提醒由既有 Native 钩子继续提供。|
|Shell、本地文件及图像能力|关闭 Shell、view_image、图像生成；W3 通过受限 Research、Web 获取研究资料，无需本机执行或修改文件。Web 的图片/PDF 研究入口保留。|
|配置不能完全关闭的核心工具|增加默认关闭的 `experimental_w3_lean_harness`，在原生核心工具注册入口停止注册相关工具；模型可见集合与实际调用路由一同移除。其他工作流不启用此开关。|
|functions.exec / Web|压缩包装和重复说明，保留 ALL_TOOLS、发现、await、store/load、text/image、wait、分页/cursor、Research 正文与回执、防注入、来源/版权和历史截止约束。Web 完整参数 Schema 保留，不另建调度实现。|
|Root/Trade 静态配置|对齐 Web 和 Research 契约。Root 只通过已有共享 HTTP MCP 发现契约，不绑定 Case context_ref、不读取业务数据、不执行无价值工具调用。READY 仍只 Fork/准备，不逐槽调用模型。|
|Root 历史|初始化明确禁止工具调用，只返回严格固定回执；隔离 Root 均为一次模型响应，无工具/工具输出历史。保留必要业务指令和原生持久化，不新增历史重写或摘要服务。|
|Schema|采用用户提出的轻量方向：**Root/Trade 直接使用现有同一份冻结 Trade Schema**，不是新增全阶段 nullable 联合结构。Root 返回四字段 `W3_TEMPLATE_READY` 回执，宿主严格匹配后归一为原 `ready=true`，Trade 拒绝把该标记作为业务意见。Trade Schema 与校验不放宽。|
|Operations|保留 Luna Max、原 Schema、同 Case 上下文。后续 Operations 不进入其他 Case 的首次输入，因此没有合并全部阶段 Schema，也没有实现原方案的 Native 格式增量状态机。|
|Case JSON|只调整既有字段序，ticker/pins/recent_trade/contexts 在其他动态内容之前。信息、时效、私有工作区不变；收益尚未单独量化，不新增 ticker 池。|

新冻结执行包标记 `w3_harness_profile=w3-lean-v1`，Root/READY 兼容键区分新旧版本；旧包的兼容签名和空字段序列化保持原状，已有 Case 可沿冻结版本完成。新 profile 启动前检查配对 Native manifest，避免旧 Native 静默忽略配置。SDK 仍为 0.172.0；Sol High、既有 Fast/Standard 路由、缓存锚点、业务 Thread/Session 身份及认证方式不变。缓存 miss 不触发 Root/READY 重建或额外预热。

## Usage 观测的最小改动

源码确认：API parser 已把原始 Usage 放在 `usageMetadata.metadata`，App Server 也有 `rawResponse/completed`，并非需要重做 Usage 协议。缺口是冷 Fork 默认不放行 raw 通知，既有 canonical 收据又未保存逐项 attribution。

新增 `DOXAGENT_W3_CACHE_DIAGNOSTICS=1`，仅放行 Usage 完成通知，原始消息、隐藏推理与私有会话事件仍受原过滤控制。应用沿 SDK 事件流，最多保存每 Trade Turn 前两个唯一响应、128 项/32 KiB 每响应，只保留计数与身份，不保存正文、认证或 amount。默认关闭；失败不影响业务、不重试模型。总量以逐响应 Native 收据为准，不叠加 Fork 继承累计量，不把 Cached 或 Reasoning 再加到 Input/Output。

## 应用与 Native 构建验收

相关应用回归 **208 passed / 6 skipped**，覆盖新旧合同、Root/READY/生命周期、SDK、Fast 路由、receipts、Research/行情、时间提醒与可选诊断。六个跳过项依赖 Linux Native；下述 Linux 真请求补充验证了新二进制关键路径。仅有三个第三方弃用警告。记录：`artifacts/audits/w3_lean_development_20261204/final-application-tests.txt`。

Native 固定上游 `3d86e43b075adeba2193ec5c22ac92f55afd82e6`，在既有时间/存储/持久 Fork 补丁后叠加 97 行精简补丁。配对 CLI / Code Mode host 同次构建，manifest 中 lean 与缓存锚点能力均为 true。

- codex SHA256：`5987f661c6806334b46e828670ad25c8a58665b6918f8ad2e1062a64806524b4`
- codex-code-mode-host SHA256：`219eb1265524ec8161c6ee4880f8fb718c84d3234097dfa7b659ddd6f08d141e`
- 精简补丁 SHA256：`305d987e773eabee4fef72e9483d289247ddb267bebc4c34e3356ba21caf2521`

独立 BuildKit 保持 1 CPU、降低 CPU 调度权重。5 GiB 上限曾导致 Core 编译 cgroup OOM；按主机实际余量先提至 7 GiB，再按用户授权提至 9 GiB，最终构建成功（194 分 28 秒）。没有修改主机 Swap。构建时间及编译内存不是运行时常驻成本；生产 Runtime 未替换。长构建采用低频检查，检查间休眠。

## 真实 OAuth 隔离结果

使用生产同版本 SDK、官方 Native 原端点/WS 与相同 OAuth 后端，无请求代理、Header 改写或身份伪造。独立 SDK、私有 Case 目录、只读认证挂载；临时容器 0.5 CPU / 1.5 GiB。Research 使用冻结数据与既有实现，不接 Broker、生产数据库或真实交易提交。

两批共 **19 个唯一模型响应、12 个完成 Turn**，其中 Root 2、Trade/诊断 16、Luna Operations 1。逐响应 canonical 与 attribution **19/19 对齐**，无继承历史重复计数。首次/后续均保留，零缓存样本未剔除。

|隔离分组|响应数|Input|Cached|Uncached|Output|其中 Reasoning|
|---|---:|---:|---:|---:|---:|---:|
|Root，两次独立初始化|2|13,830|0|13,830|72|0|
|Standard 冷 Fork 两例|2|14,062|13,568|494|66|0|
|同 Thread 续 Turn 短诊断|1|7,084|6,784|300|33|0|
|Fast 请求短诊断|1|7,031|6,784|247|33|0|
|独立 Web 能力指令，未实际调用|1|7,112|6,784|328|160|99|
|MU-02-02 冻结研究 Case|4|41,656|22,912|18,744|791|169|
|ADD-NBIS-CITI 冻结研究 Case|3|37,729|29,056|8,673|592|80|
|market_view 诊断|2|31,528|26,112|5,416|143|0|
|NBIS 定向 Web Case|2|26,189|17,536|8,653|384|17|
|Luna Max Operations 格式/上下文兼容|1|20,952|0|20,952|52|27|

关键请求：

|首次请求|Input|Cached|公共业务消息 Cached / Input|
|---|---:|---:|---:|
|Standard 冷 Fork 0 / 1，各自独立 SDK 与目录|各 7,031|各 6,784|各 4,371 / 4,500|
|Fast 请求|7,031|6,784|4,371 / 4,500|
|MU-02-02|8,036|6,784|4,371 / 4,500|
|ADD-NBIS-CITI|11,031|6,784|4,371 / 4,500|
|另一个 Root 下 NBIS Web Case|11,014|6,784|4,371 / 4,500|

两例研究 Case 首次合计 **19,067 Input / 13,568 Cached（71.16%）**；不能与短后缀诊断混算成生产预期。MU 后续请求依次 Cached 7,936、**0**、8,192；NBIS 后续 10,752、11,520。后续请求仍可获得长命中，但单次零缓存说明此改动不保证所有响应命中，也不能由本小样本证明原生产 84.11% 后续命中率完全不变。

Research 共四次成功调用：三次 read（含分页）、一次 market_view，未调用被移除能力。两个冻结历史 LONG 标注 Case 最终均返回 NO_TRADE，涉及发布时间精度/历史时间窗及冻结行情缺口；这是研究和契约能力验收，**没有证明方向质量等价**。独立 Web 指令因不属于业务 Case 被模型拒绝调用，已原样保留；随后 NBIS 的定向来源核查完成 Web 工具往返，返回有效 Trade JSON，未扩展检索范围。Operations 在继承的 NBIS 上下文上通过原 Schema，未写入业务状态。

Fast 参数确实按 SDK fast 传入，但 trace 顶层 `service_tier` 缺失，不能证明服务端实际分配的 tier。Root/Trade 的 High 则已在真实 `configuration_update.reasoning.effort=high` 核实；顶层 low 是该版本的稳定基线，不能误判为降档。

## 请求组装与根因闭合程度

新 Root 顺序为：Developer additional_tools → 固定 base → 权限/安全 Developer → User 冻结 trade.md 与初始化任务 → reasoning 配置 → 固定 ACK。Case 后缀追加业务 JSON 与既有时间提醒；私有路径/日期环境文本不再位于公共业务之前。业务 User 角色没有提升，顶层仍没有公开 API 的 `instructions` 字段。

Sol Root、不同 Case、续请求均保持同一完整 Schema hash `0dbd0923ccd97ae7b66ecf6b2519add3b69421b1b9c8b32a7e6418a8350184ff`；首请求工具 hash 均为 `c486eb7e3e89` 开头。每个首次请求仅有一份 additional_tools，无 Case 的完整 exec 增量重注入。模型可见 namespace 只剩 functions，内部 exec 仍可调用 Web / Research；exec 描述 7,046 字符，wait 769 字符，序列化工具 9,101 字节。工具项后端 Input 2,089，固定 base 77，权限项 90，业务项 4,500，格式 157；数字为后端归因，不能用字符数相加估算。

相较既有平台证据，工具项从 Root 5,763 缩为 2,089，宿主目录/多 Agent/环境说明消失，Case 不再追加约 6,466 Input 的整份 exec，业务消息大部分获得缓存。**6,784 的新总 Cached 比旧 7,808 更小，是输入已大量缩减，不是公共业务缓存变差。** 初次业务消息仍有 129 Token 未缓存，可能涉及块边界与当次后缀差异，具体归属未单独证实；后续实际可达到 4,500 全项缓存。本轮不为追求绝对 100% 再引入显式断点。

该结果验证了“精简 + 静态工具对齐 + Root/Trade 同 Schema”的组合有效，未做本轮额外全因子实验，不能声称某一项单独解释全部收益。显式缓存断点沿用上一轮后端拒绝的结论，本轮不增加字段。缓存存续/自然流量覆盖与长期并发效果仍须正式发布后观察。

## 交付与后续验收

生产基线仍是此前 182 Case / 271 Trade 响应：首次加权缓存率 31.87%，后续 84.11%，每 Case 平均 Uncached 17,876.98；本轮没有将隔离数据混入生产统计，也不计算或反推 Credits。预计收益主要来自删除无用输入、消除 exec 重复注入、让约 4.4k 公共业务 Token 获得缓存，三者存在重叠，不能机械相加。

发布时先验证配对 Native 的能力与 hash，再激活新冻结包，沿用六槽有界替换、旧 Case 收尾，不迁移历史、不重放交易。新旧 profile 的 Root 不混用。自然流量按 Root、首次/后续、Sol/Luna、请求与实际 tier 分层；重点比较每 Case Uncached、首请求业务项 Cached、零缓存比例和研究工具成功率。诊断开关仅短期开启，默认关闭即可保持原运行开销。

源码保存在独立分支；原项目目录既有改动未覆盖。证据目录 `artifacts/audits/w3_lean_development_20261204/` 包括逐项归因、canonical 收据、脱敏请求结构、汇总、测试记录及配对 manifest。完整二进制在本地忽略目录与远端独立构建目录保存；本轮未升级 SDK、发布生产、重启 Worker 或合入 main。
