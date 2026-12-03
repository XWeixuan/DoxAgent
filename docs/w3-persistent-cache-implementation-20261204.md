# W3 持久 Fork 缓存共享开发回执

日期：2026-12-04。隔离工作树 `C:/DoxW3Cache`，分支 `codex/w3-persistent-cache`。未发布生产。

## 实现

- Native 仍固定 Codex 0.172.0 / `3d86e43b075adeba2193ec5c22ac92f55afd82e6`，叠加既有时间提醒、存储清理补丁和独立的 `persistent-fork-cache-0.172.0.patch`。
- 新开关默认关闭；W3 v6 通过已有 SDK config 开启。缓存锚点写入子 canonical SessionMeta，创建、冷 Resume、Fork 链和 revert 继续使用它。Thread、业务 Session、metadata 和 usage 身份保留子自身。HTTP/WS 继续走上游已有 override，不共享连接或 previous_response_id。
- 公共 Root/READY 准备为 Sol/high/default；不改变冻结 Trade 模型及其速度路由，Operations 保持 Luna/max/default。READY 补池仍只有 Fork/SDK/MCP 准备。
- Sol READY 默认目标为 6，并识别 gpt-6.2-sol。旧未认领库存随公共配置更换退役；退役中的槽仍占库存配额，避免切换期间翻倍；已绑定 Case 继续用原绑定。
- 没有新增服务、数据库 schema、缓存管理器、定时预热或业务依赖。Usage 仍由原生逐响应 receipt 去重汇总，Cached/Reasoning 保持子集语义。
- W3 v6 的现有 attempt/audit 增加 `response_usage.json`（去重后的逐响应计数、完整性及首次标记）和 `reasoning_summary.jsonl`（仅 SDK 可见摘要，最多 128 item/64K 字符）。不保存 reasoning content、加密数据、prompt 或工具正文；未返回摘要时不生成文本。不完整 Usage 的首次标记为 null。两个小文件随现有 READY Case workspace 归档，不增加第二套历史或模型调用；I/O 失败不改变业务成功与计量结果。
- 构建使用 release 优化，debug=0，不重复导出大型调试符号。manifest 新增缓存能力标记和 patch SHA；正式 SDK 升级镜像和携带 Native 的完整后端镜像核验版本、能力和 codex/host SHA 配对。

## 验证

- 最终合并定向组：180 passed，覆盖路由/准备模型、READY、生命周期、恢复、精确 Token usage、可见摘要、时间提醒、v6 上下文与既有 SDK Runtime；1 条既有依赖弃用警告。
- Usage 审计验证多响应、重复事件、继承历史/子线程隔离和不完整证据；摘要验证重复 completion 去重，且 reasoning content 不进入归档。
- 新增隔离 Native 请求验证脚本：`scripts/verify_w3_persistent_cache.py`；合成后端，不接实盘。
- Native release 编译、strip 和导出成功，codex/host 版本、能力、SHA 配对通过。首次打包的临时文件名不一致已修正；使用同补丁 SHA、同源码缓存重新导出，未重复完整 LTO。`Dockerfile.cached-export` 仅记录这次缓存导出的临时路径兼容，正式 Dockerfile 使用修正后的统一版本化路径。
- 候选 Native + 生产同版 SDK，在临时容器完成 **9 项检查**：独立 SDK 并发无串 Case、Trade→Operations、其他 SDK 读取、关闭创建进程后的 Resume、revert 重写 canonical 头、Fork 链、默认关闭对照、WS→HTTP fallback、WS 请求及重连。最后一轮 14 个合成请求包含一次 WS startup prewarm，真实模型调用为 0。canonical 记录确认 Paginated 历史、独立子 Session，以及保存的 Root 缓存锚点。
- 本轮没有编译整个 Rust test suite；上述检查直接运行最终候选二进制。旧无缓存字段 Root 的读取已覆盖；独立 legacy 导入和冷文件压缩仅作源码检查。

## OAuth 小样本结果

使用同一候选 Native、SDK 0.172.0、生产 OAuth 后端和隔离 CODEX_HOME；不挂载可写业务目录，不调用业务 MCP，不接实盘。共 11 个短回复 Turn，全部成功，没有额外预热服务或 Case 回测。下表均使用各 Turn 的 `usage.last`；9 个持久 Turn 逐一与唯一 native response receipt 核对一致。2 个 Ephemeral Turn 无持久 receipt，仅有 SDK 计数，不能使用继承的 `usage.total` 重新累计。

|请求|Input|Cached|Uncached|Output|Reasoning|
|---|---:|---:|---:|---:|---:|
|Sol Root seed|9,926|0|9,926|5|0|
|Standard 普通持久 Fork|9,950|5,760|4,190|5|0|
|Standard 增强 1|9,953|9,856|97|5|0|
|Standard Ephemeral|11,885|9,856|2,029|5|0|
|Standard 增强 2|11,888|9,856|2,032|5|0|
|Fast 普通持久 Fork|11,885|5,760|6,125|5|0|
|Fast 增强 1|11,888|9,856|2,032|5|0|
|Fast Ephemeral|11,885|9,856|2,029|5|0|
|Fast 增强 2|11,888|9,856|2,032|5|0|
|同子 Thread Luna Operations|12,755|0|12,755|58|51|
|Operations 后冷 Resume 为 Sol|14,301|4,736|9,565|5|0|

增强与 Ephemeral 的公共缓存复用量均为 **9,856 Tokens，达到对照的 100%**；普通分支也有 5,760 Tokens 命中，增强增加 4,096。Input 接近的 Standard 首对及 Fast 对照中，增强分支未缓存输入均减少约 4,093 Tokens。增强首次请求耗时 2.64–2.96s，普通对照 3.06/4.17s；样本不足以给出延迟 P95 或生产节约率。

实验期间 Standard Input 出现约 1,935 Tokens 的变化，本轮未采集真实请求正文归因，因此不把跨不同 Input 的 Uncached 差额直接认作净节约。Cold Resume 在 Sol→Luna→Sol 后携带不同上下文，缓存为 4,736，单列且不混入跨 Case 首次命中；离线路由检查已证明 Resume 锚点仍为 Root。

11 Turn 合计 Input 128,204、Cached 75,392、Uncached 52,812、Output 108、Reasoning 51；Cached/Reasoning 分别是 Input/Output 子集。没有反推 Credits。Fast/Standard 是实际提交的请求档位，当前 SDK/receipt 不暴露后端最终返回 tier，**本轮未确认实际 served tier**。不把这组结果外推到生产 Case，也未等待服务端 TTL 过期或验证自然流量的长期缓存维持。

## 产物与证据

- [Native manifest](../artifacts/audits/w3_persistent_cache_20261204/native-manifest.json)：补丁 SHA `a5b9a5564a8ef58472a3e196294c355df3a920bd5ba74ddaa243fd3393520b8a`。
- codex SHA `d4ec337d6107c0e15e262714028004d6b4fbf8c34d271666299990029a73f842`；host SHA `219eb1265524ec8161c6ee4880f8fb718c84d3234097dfa7b659ddd6f08d141e`。
- 本地配对产物在 `deploy/codex-runtime/`（二进制按原规则不入 Git）；另在远端隔离目录 `/home/ubuntu/w3-cache-candidate-20261204/runtime/` 留存同 SHA 产物，未安装到生产。
- [离线逐请求证据](../artifacts/audits/w3_persistent_cache_20261204/candidate_offline.jsonl)、[OAuth 原始计数](../artifacts/audits/w3_persistent_cache_20261204/candidate_live.jsonl)、[核对后的 CSV](../artifacts/audits/w3_persistent_cache_20261204/candidate_live_summary.csv)、[180 项回归日志](../artifacts/audits/w3_persistent_cache_20261204/python-regression.log)。Usage 去重顺序最后调整后，另重跑 10 项 Usage 回归全部通过，不与 180 累加。

## 发布边界

后续须带新配对 Native/host/manifest 发布；显式配置若已有 DOXAGENT_W3_READY_SOL 覆盖值，应设为既定目标 6。先退役旧闲置槽，再补新库存；不改写旧 Root、不切换在途 Case。实际资源 P95、峰值 RSS、真实 Case 固定前缀及自然冷后恢复留给方案阶段 C；本轮不发布、不改生产业务规则、不重启生产服务。

回退使用旧应用/Native 配对镜像，停止为新 Case 创建增强 Fork；已有业务身份不变，旧 Native 可忽略新增可选元数据。已经丢失的缓存亲和性不影响业务恢复。缓存 miss 不触发 Root 重建、READY 失效或额外预热。

本地构建期间 C 盘空间一度不足，Docker API 曾返回 500；候选包已完成验收，Docker Desktop 已停止，恢复任务前停止状态。临时源码/生成产物删除被自动安全策略拒绝（工具仅返回 `blocked by policy`），文件与构建缓存保留，C 盘剩余约 1.5GB。继续本地构建前应先清理本轮暂存或改用有充足空间的构建盘；本轮没有扩大清理到其他工程、镜像或生产数据。

## 发布前生产预检补正

用户随后授权迁移、生产发布、15 分钟真实流量验收及通过后合入 main。预检发现生产有 12 条未认领的历史 RETIRING 记录，已无驻留进程；原配额逻辑会把它们永久当作占用。修正为 READY/BUILDING 照常计数，RETIRING 仅在仍有存活 Capsule 或未结束准备任务时占配额。旧历史不删除、不改身份，也不放宽实际存活库存上限。新增覆盖“存活进程→进程退出但任务未结束→任务结束后补池”，发布前合并回归 181 passed。Native 补丁及二进制 SHA 未变。
