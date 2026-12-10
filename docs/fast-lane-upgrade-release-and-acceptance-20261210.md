# Fast Lane 升级开发、发布与隔离验收

日期：2026-12-10（北京时间）。工作分支：`codex/fast-lane-upgrade-20261210`。本报告区分实现、生产发布、受控性能测量和真实模型证据；不将影子意图当作订单。

## 1. 实现与发布范围

最终生产功能代码版本：`12f59313cff3c4bdb2c93da7f2e8dfdf059b3702`。首轮 `2df52501d107b2ff37416b94c7e11831c475190d` 通过现有发布 Owner 的空闲 Job/Scheduler 切换发布 `codex-worker` 和 `v2-scheduler`，再单独启用 Fast 配置；第二轮仅覆盖 Worker 的 `w3_ready.py` 补货修正，Scheduler 镜像保持首轮版本。构建以各角色当时实际运行镜像为底，仅对实际变更文件应用 `git apply --check` 后的增量；保留已发布的其他来源修复。线上 Git checkout 未切换，用户原始工作区未改动。

- 只在 **REALTIME / LIGHTWEIGHT**、Ticker 与来源均命中配置时准入；普通路径、FULL、CLOSED 及原来源豁免规则沿用现有逻辑。
- 白名单：**CGEM、GPCR、PRAX、RGNX、XENE、ABSI、IVA、KOD**。
- 来源：`corporate_ir_press_releases`、`sec_edgar`、`synoptic_prnewswire`、`ibkr_broadtape_press`。后两者的来源开发与发布由独立任务完成，本任务只接准入；不增加发行主体识别。
- 专属截止线配置默认 `None`，此次线上亦未启用；工程性能目标没有变成业务门禁。
- 跳过 W4/W1，生成明确标注未调用 W1 的 Schema 合规 NEW；保留既有去重。
- A：Sol 6.2/high/fast；B：DeepSeek V4.1 Flash 1017/high/OpenRouter/`baseten/fast`，禁止 Provider fallback。首个有效 LONG/SHORT 原子提交，首个 NO_TRADE 不结束另一支。两支完整结束，后到结果保留，主决策不改写。
- Operations 只使用 A 的原 Thread、现有 GPT 6 Luna/max/default 编排；不进入首意图等待条件。DeepSeek 不执行 Operations。
- 沿用既有 Root/Fork、Capsule、READY、Effect、Worker receipt 和提交边界。普通全局 READY 6，Fast 独占 A1/B1；不增 Worker 服务、Runtime、资源管理器、背景循环或全局资源上限。
- Fast 输出在 TradeOutput 入口即固定写入 **`fast_lane_shadow_intents`**，不会写普通 `trade_intents`、执行 claims、账户 pin 或 CLOSED 候选输出；未接 Delivery/Executor/Broker。

命中 Fast 的 Case 在此阶段只产生影子输出，不另外经普通通道释放同一 Case；不命中的普通 Case 照旧运行。

未实施共享 Message Bus/原生全文短路径改造。实际完整正文沿既有 Capture、Hub、Bus、Coordinator 进入 Runtime，Fast 的缩短发生在准入后流程、分支准备及交易提交。普通工作流没有降优先级或缩减 READY。

## 2. 模型兼容性与必要修复

DeepSeek 复用现有 SDK/Native/Capsule，通过每 Thread 的模型能力目录和命名 Provider 配置建立真实 DeepSeek Root、Fork、Trade 身份。Research MCP、Shell、Code Mode 及不可用工具指令不再暴露；保留实际 Web Search。A 的原 Research 材料组织不变。B 按已冻结方案只用共同消息/内联背景和 Web，不获得内部 D1/D2 读取入口，不能把两支视为工具能力完全相同的模型对照。

实证需要的 Native 补丁仅针对命名 OpenRouter Provider：固定 BaseTen fast；去除不兼容 OpenAI 参数；将同一四字段 Schema 转为指令并仍由宿主校验；转换为 OpenRouter hosted Web Search。没有新增独立 HTTP 转发生产服务。生产模型身份不被代理重写。

Native 固定 upstream `3d86e43b075adeba2193ec5c22ac92f55afd82e6`，版本 0.172.0，保留既有时间、缓存亲和性、Lean/business-guidance 补丁及配对 companion。

| 产物 | SHA-256 |
|---|---|
| codex | `db8a35df1a0fa2fb98d11bda401c77753edefde2fe7d8fa759bfc62839c00154` |
| codex-code-mode-host | `219eb1265524ec8161c6ee4880f8fb718c84d3234097dfa7b659ddd6f08d141e` |
| Fast Native patch | `44a84e3212b77ba0c85d26a9721138af35ca00ab3336d4bc3b69a562705aaa6d` |

实测还修复了一个实际 Fast Mode 问题：Native 0.172 模型目录接受标准 tier ID **`priority`**，原字符串 `fast` 会被过滤。现在只在 SDK 每回合传参处规范化该配置；业务 Profile 仍叫 fast，普通 default 与 Luna Operations default 不变。实际 Native wire 已验证 priority，而非仅检查配置字符串。

其他开发修复：独立 Root 初始化与失败传播、Root 等待只读化、一次阶段登记共享公共快照、移除热路径 READY 重配 RPC、DeepSeek READY 不等待已禁用的 MCP、Fast Provider 不读写普通 Codex 配额暂停状态、首结果不经过旧双模型共识门禁。

## 3. 回归与零付费契约

- 早期相关回归：151 项通过，排除 1 项已在原始基线复现的 `test_light_o2_maintenance_reuses_receipt_and_never_dispatches_o3` / `KeyError: revision_id`；没有借本任务修改该问题。
- 最新相关组合：**87 项通过**，涵盖 Fast、READY、原单模型 W3、IBKR 工具权限和 Worker receipt；其中 Fast 专属 **33 项**。有 1 条既有第三方 DeprecationWarning。
- 补货二次修正后：Fast **38 项**与原 READY **14 项**，合计 **52 项通过**，包括只延后投机库存、空闲补齐及实时活跃时私有冷认领不受阻。与上述组合重叠，不相加充当独立样本数。
- Fast 检查覆盖：NO_TRADE 先到、先有效结果即时提交、后到结果不改判、Root 失败或长期未就绪、原 Effect 两种异步续接、A Thread/Luna Max Operations、输出隔离、截止线、FULL 排除、6+1+1 分组及禁用 Research 的物理 READY。
- 服务器候选镜像实际运行配对 Native 与 0.172 SDK 的零付费探针通过：DeepSeek Root/Fork/Trade 配置、真实 hosted Web 请求结构、DeepSeek 后 Sol 正常结构化输出、Sol priority、后续 Luna default。禁用外网，未调用模型。
- 修改脚本的 Ruff F/I、编译与 `git diff --check` 通过。

## 4. 真实模型：总计 15 次，已停止付费测试

隔离测试代理只记录实际上游推理 HTTP 请求及简要回执，不改变模型/Provider/工具；遥测和 Native `generate=false` WebSocket 预热不是推理。隔离账本记录 14 次推理尝试，另有启用生产能力时的 DeepSeek Root 1 次。一次 BaseTen 429 也计入预算。Hosted Web 的内部实现及费用由 Provider 管理，不据此推算其内部推理轮数。

| 次序 | 调用 | 实测结果 |
|---|---|---|
| 1 | DeepSeek Root | 200，1.931s |
| 2 | DeepSeek 实时 Web probe | 200，5.697s；实际搜索输出 3 项及引用，非仅口头声称使用 Web |
| 3 | DeepSeek Trade | BaseTen 上游 429，2.156s；未改用其他 Provider |
| 4–7 | Sol Root、DeepSeek Trade、Sol Trade、Luna Operations | 2.384 / 9.608 / 11.309 / 36.035s；功能跑通，但 Sol fast 当时被过滤，且历史样本实时 Web 有截点后污染，不作为质量或正确 Fast 时效成绩 |
| 8–12 | 冻结回放：Sol Root、DeepSeek Root、两支 Trade、Luna Operations | 2.156 / 1.515 / 6.189 / 6.537 / 30.718s；实际物理 READY 6+1+1，两支 SHORT，DeepSeek 先提交，Sol 后到保留；Operations 成功 |
| 13 | 生产 DeepSeek Root | 成功，真实身份/Provider、Research=false、Web=live，返回 W3_TEMPLATE_READY；Job `25798aae00f01571c2c8ae1f03aa5169135688acbca168f3558a4ca05c0fb84f` |
| 14–15 | 同一冻结条件下补充两支 Trade | DeepSeek 5.456s、Sol priority 6.816s；两支 SHORT，实际发送差 246.922ms；不再调用 Operations，前一组已验证真实 Operations |

这些请求耗时含隔离代理/上游传输，不等于纯模型计算。第 8–12 次 Case 首影子意图从 W3 dispatch 观察约 8.389s，Operations 在约 47.555s 后完成。第 14–15 次 Case 原阶段登记 `23:48:42.090145Z`，新影子提交 `23:48:49.799817Z`，相隔 **7.709672s**，主阶段随即 COMMITTED。两个时间均来自本 Case 持久化事实，不使用提供方时钟决定赢家。

第 14–15 次补充 Case：`case_2a62c655b75e41719758421704ed28d3`。DeepSeek 赢，A/B 均 RESULT_SAVED，主阶段保持 B。该补充运行限定 Trade-only，Operations PENDING 是有意不再付费的测试范围，不是生产取消败支。

测试代理与统计的测量修正全部限定在隔离脚本：

1. 原代理对 Native WebSocket 返回 426，导致约 7.5s 回退等待。修正代理协议后重新检查实际发送；没有把测试回退误当生产竞速屏障。
2. 区分 `generate=false` 原生预热和实际推理，不把预热转发为付费生成。
3. 补充脚本曾看见旧 Case 的影子而打印 25ms；该值无效。已按当前 Case 过滤并用上述原阶段/输出时间核算，未追加付费重跑。
4. 原本地 replay ACK 适配器缺少 HTTP 生产路由已有的 `release_resident` 参数，造成测试容器的虚假 resident 累积；仅在测试适配中对齐原 ACK/release 能力。

冻结质量样本关闭实时 Web，并沿原回放规则限制截点；实时 Web 能力由独立真实 probe 验证。有效样本给出合理的 NATiV3 读片不可解释、读出延期、监管和融资风险负向修正，但样本数不足以宣称稳定准确率、质量等价或模型长尾已充分验证。

## 5. 完整非模型路径与普通工作流影响

### 5.1 实际 Native、Capsule、READY 的 100 次完整本地路径

下表为首轮版本的 100 次测量，后文另列最终版本复测。

服务器候选镜像、独立数据库/工作区、已有原生完整正文、Capture/PollJournal、Hub、Bus、Coordinator、Runtime、W3、实际 SDK/Native/物理 READY、原四字段解析校验、影子提交及原 Operations 全部实际执行。仅 Provider 由同进程确定性端点替代，付费请求为 0。Worker 使用既有 embedded replay 适配，未测跨容器 HTTP 传输开销及生产所有后台负载的精确叠加；生产 Root/READY 则另有真实取证。

| 指标（毫秒） | P50 | P95 | 最大 |
|---|---:|---:|---:|
| callback→影子意图非模型 | **911.562** | **1088.059** | 2314.428 |
| 正文就绪→实际请求端点 | **676.616** | **857.615** | 2060.334 |
| Capture→完整正文 Stream | 171.244 | 213.365 | 283.163 |
| 两支实际发送偏差 | 99.599 | **172.236** | 337.860 |
| 首校验有效结果→影子意图 | 57.948 | **76.053** | 111.019 |

整体非模型 P50≤1s/P95≤2s 与正文到首次请求 P95 亚秒目标在此批次达到。最大 2.314s 来自第一条、尚未经过实际 Case 的隔离 Runtime；即使 READY 已就绪，也不能据本批结果承诺所有首条/冷路径小于 2s。

100 主交易阶段及 100 Operations 均 COMMITTED，A/B 各 100 RESULT_SAVED，影子意图恰好 100，普通意图 0。**200 次分支认领全部 POOL_HIT**；原补货后仍是普通 6、A1、B1。测试进程实际 Capsule 数从含初始化残留的 11 收敛至 9，PSS 从 1,216,115 KiB 收敛至 1,133,005 KiB；没有按 Case 线性驻留增长。

利用原 Job/SDK 回执追加分段定位：两支 Job 启动差 P95 99.636ms，SDK dispatch 差 P95 79.800ms、最大 98.036ms，而 wire 差 P95 172.236ms。A 的 Job 通常晚约 47ms 登记、SDK 晚约 34ms，实际 wire 却有 99/100 次早于 B；不能把全部 wire 差异归因于控制器等待另一支。

该批 Python 测量及各阶段全部完成；临时 shell 包装文件在运行中更新，使包装层在 Docker 返回后多读尾部并退出 1。原 100 个样本、结果文件和阶段状态完整，后续包装固定不再原地覆盖；该问题只发生在临时测试入口，未涉及生产脚本。

### 5.2 普通路径对照

普通指标的结束点为 W3 主交易阶段提交，保留普通去重/输出规则；不会把每个普通 Case 都当作已释放新交易意图。每组均 40 次；+Fast 组在第 21 条穿插一个真正经过两支 Native 的确定性赛马。所有实验均隔离、无真实推理请求，使用相同 CPU/内存边界及低 CPU shares，不放宽生产限制。

| 对照条件 | 普通6 P50/P95（ms） | 普通6+Fast1+1/一次race P50/P95（ms） |
|---|---:|---:|
| 首轮顺序运行、瞬时替身模型 | 834.866 / 994.073 | 899.984 / 1116.468 |
| 反向顺序、瞬时替身模型 | 794.893 / 935.073 | 992.825 / 1317.195 |
| 同墙钟配对、瞬时替身模型 | 1133.793 / 1515.344 | 1135.823 / 1824.332 |
| **最终代码、同墙钟配对、相同5s模拟模型等待** | **1304.754 / 1940.246** | **1250.327 / 1624.332** |

早期差异未被当作通过：同墙钟配对显示中位数几乎相同，但 race 与即时投机补货附近出现额外尾延时。二次修正仅针对 Fast：认领/构建后不即时启动额外库存 Capsule；由原 `prepare_assets` 30 秒循环补货，现有 realtime Job 活跃时不做 Fast 库存 fill。当前 Case 的私有冷认领/构建、普通6及其补货保持原样。无需新增任务、查询、持久标记或协调状态。

最后一行使用同样的 5 秒模型等待，记录实际等待区间并从非模型时间扣除，覆盖真实模型执行时后台补货的资源关系；原 30 秒维护节奏也在 embedded fixture 中按原方法运行。两组测量用时 258.955s / 259.202s，完成吞吐差约 **0.095%**；普通 P95 没有增加，达到本轮“增幅≤5%或≤50ms、吞吐下降≤5%”目标。40/40 普通认领及额外2次 Fast认领均 POOL_HIT，最终恢复6+1+1。

最后两组使用不同于早期瞬时模型的等待条件，不能把跨行数值差全算为代码收益。结论限定为最终代码在该受控负载下未观察到普通性能退化，不能证明全天所有负载无影响。

### 5.3 最终版本 Fast 复测（50 次）

使用实际 `12f59313cff3` Worker候选镜像、相同配对Native和SDK、完整本地消息路径。依据一天可能不到一个Case的业务前提，每次回调前通过原补货入口等待专属库存就绪；补货等待不冒充消息处理时间，也不代表短间隔连续新闻的HIT保证。

| 指标（ms） | P50 | P95 | 最大 |
|---|---:|---:|---:|
| callback→影子意图非模型 | **848.070** | **965.898** | 2216.143 |
| 正文就绪→实际请求 | **665.852** | **771.784** | 2022.861 |
| 两支实际发送偏差 | **44.994** | **136.950** | 204.388 |
| 首校验有效结果→影子意图 | **49.713** | **83.413** | 117.967 |

100次分支认领全为HIT，最终6+1+1，付费请求0。Capsule数11→9，PSS 1,275,928→1,122,239 KiB。整体非模型及首次请求目标达到，首有效结果到提交P95<100ms。**实际wire发送偏差P95仍比100ms目标多约37ms**，本轮不据此增加Native改造、预热请求或常驻资源；该工程小项未完全达标。第一条最大2.216s也保留，不宣称冷路径严格小于2s。

### 5.4 纯编排边界对照

先完成的 100 次本机纯编排边界结果（毫秒）：

| 指标 | P50 | P95 | 最大 |
|---|---:|---:|---:|
| callback→影子意图非模型 | 318.331 | 395.633 | 1428.599 |
| 正文就绪→模型调用边界 | 286.515 | 362.414 | 1408.012 |
| 两支模型边界偏差 | 2.980 | 7.098 | 10.089 |
| 首校验有效结果→影子意图 | 30.543 | 42.468 | 47.054 |

此表只覆盖 Capture/PollJournal、完整正文 Hub、Bus、Coordinator、Runtime、赢家提交，不含实际 SDK/Native，不能替代 5.1。源正文以实际 IVA 消息为底并添加明确的独特合成填充，防止既有近重复去重合法折叠重复样本；用于性能，不用于质量或来源覆盖证明。

外部发布→本地回调、标题→正文下载、网络 Provider 尾延时和真实下单不在这些非模型测量内。原 IVA 报告约 12.76s 的外部捕获阶段不能被本地亚秒结果抵消。

## 6. 线上事实与资源边界

发布后及隔离批次期间多次读取 Worker DB 与原资源接口：**ordinary READY 6、fast_sol READY 1、fast_deepseek READY 1**，安全等级 NORMAL；最终快照无运行/排队 Job，事件循环当前0ms、该新代际最大44ms，无250ms以上样本；上一代际隔离测试期间最大188ms。没有冷启动准入等待、隔离清理故障或调度器错误。也观察到普通Sol Trade与Luna Operations正常运行，发布后普通MU Case的W4/W1有正常完成日志；不将自然生产任务计入手工模型测试。二次发布后从原Root的Job序号向后核查，DeepSeek仍只有原成功Root一项，没有额外Root付费重建。

启用后一次 Worker 相关 PSS 采样 **1,262,264 KiB（约 1233 MiB）**；早期原版本采样 **1,169,396 KiB（约 1142 MiB）**。两次非严格对照，不能将差值当固定每槽成本。原冷启动并发/启动保护仍为 3，普通 READY 目标仍为 6，容器/全局资源限制未放宽。专属两槽按原补货机制恢复。

配置及首轮回执位于服务器 `/var/lib/doxagent/releases/fast-lane-2df52501d107/`：`build.json`、`deploy.json`、`enable.json`；二次修正回执在 `fast-lane-12f59313cff3/`，只有Worker一项源文件增量，Scheduler配置/镜像保持原样。私有Compose/回滚快照仍由原Owner管理。Native在本机编译后上传，未在生产编译Rust。

未向生产注入测试 Case、普通交易意图或测试订单。自然 Fast Case 极少，当前 READY/Root 就绪不等于已观察到自然 Fast 全链路交易样本。

## 7. 证据位置及结论边界

本机验收产物根：`D:/DoxAgentBacktest/fast-lane-20261210/`。

- `real-models/requests.json`：14 次隔离实际推理与非推理预热/遥测简要账本；须按 `counted_model_request` 排除非推理。
- `physical-models/`：两轮物理 READY 赛马、原回执及隔离 Runtime；最新 `result.json` 为补充 Trade-only，第一组详情仍在同一 Runtime 原阶段记录和 `run.log`。
- `production-deepseek-root.json`、`prod-runtime-check.json`、`prod-enabled-pss.json`：生产 Root、配置与资源只读取证。
- `sg-native-contract.log`：服务器候选镜像实际 Native/SDK 零付费契约通过。
- `local-workflow-5/result.json`：100 次纯编排边界数据。
- `sg-fast100-result.json`、`sg-fast50-fixed-result.json`：首轮100次及最终50次实际Native完整路径数据。
- `fix-base40.json`、`fix-fast40.json`：最终普通配对对照。早期串行/反向/瞬时配对失败目标的完整结果亦保留，未只挑选成功批次。

合计完成150次Fast完整本地路径、320次普通路径对照及4次穿插Fast赛马；重叠的回归项不与工作流次数相加。测试容器采用`--rm`。完整摘要、原阶段数据库及简要请求回执已复制到本机`acceptance-evidence.tar.gz`（SHA-256 `4accdb96dd6296e127d61cb2ac70eac2d996a0c0822000484927b5c802056d0e`）；验证副本后清理服务器临时测试树和上传压缩包，保留原Owner发布/回滚回执，不留下测试服务或新后台循环。

当前未接真实执行，因此不能报告 Publish→实际下单 20 秒达成。Engineering P50/P95 和两模型发送偏差按受控批次如实报告；不增加业务门禁、取消机制、事件级去重或另一套恢复系统来修饰指标。
