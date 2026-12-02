# W4 编排修订与生产发布记录

已正式发布并启用轻量 W4。应用提交 **d3036512b5af1d910b5dac852e66817c6e38c419**，基于当时生产 Git **4da18fd20972bc11e00fa034d6ab9e069c64521a** 集成并推送 main。Scheduler 于 **北京时间 2026-12-03 06:15:23** 切换。未改变 Ticker 模式或消息源订阅、启停、分发规则，未优化 Prompt。

## 最终配置

- W4 独立冻结 `models.rounds.W4:R1`：GPT-6 Luna、OpenAI Responses、Fast。新增独立 `DOXAGENT_PERSISTENT_RUNTIME_V2_W4_REASONING_EFFORT=xhigh`，不读取或修改 W1 R2 强度。
- Scheduler 启用 `DOXAGENT_PERSISTENT_RUNTIME_V2_W4_ENABLED=true`、`DOXAGENT_PERSISTENT_RUNTIME_V2_LIGHTWEIGHT_W3_SOL=true`。只影响轻量模式新 Case；旧 Case 按冻结配置恢复。
- 原 v4 Prompt 正式加载文本 SHA256：`1fc24b7448d89f061fb9cbf3f21eea3753fe477235676f15a5572b96669d0ddf`，与已评估文本相同，不拼接 W1 core。
- 豁免源保存 `SKIPPED_SOURCE`、source_id、policy、basis，result=None；不提交 W4 模型请求、Turn 或费用。W1 正常执行，NEW/OLD 继续决定 W3/归档。非豁免仍 W1/W4 并行汇合，保留 DROP 和技术失败放行规则。
- 名单与独立模型画像一同冻结，兼容实时、CLOSED/Sweep、租约恢复与重放，不按之后的新名单重判或补收费。

## W3 逐路径速率

|路径|模型/强度|Trade 速率|
|---|---|---|
|普通轻量|单 Sol/high|default，标准速率|
|IR / SEC Fast Lane|原有单 Sol/high|fast|
|普通 FULL|原有模型、强度、单/双分支规则|原速率|
|Operations|原有 Luna/max、同线程|default|

Fast Lane 优先于普通轻量画像，豁免不会自动授予 Fast。速率通过 Case 的 `w3_execution_profile.service_tier` 冻结，再经 WorkerRunRequest 的 `w3_service_tier` 传给 Native Turn。生产没有设置全局 `DOXAGENT_CODEX_WORKER_W3_SERVICE_TIER`，既有 Fast Lane 名单仍为 `sec_edgar,corporate_ir_press_releases`。

Native 常驻进程保留 `features.fast_mode=true` 的切速**能力**，避免 READY/Trade/Operations 的 resident 配置和上下文变化；实际速率由每次 `turn_service_tier=default/fast` 决定。普通轻量 Trade 明确 default，Operations 不继承上轮 Fast。没有把能力开关为 true 当作所有 Turn 都走 Fast。

## 来源名单

使用用户实际提供的 `eval/message_source_volume_20261127/source_volume_by_ticker.csv`；正文中的“(1)”不在实际路径中。文件有 80 个排名行及合计行，按排名字段选取 31–80，共 50 个 source_id。

指定九个 key 为 `corporate_ir_press_releases`、`barrons_ticker_news`、`benzinga_news`、`ibkr_news`、`reuters_site_search`、`sec_edgar`、`thefly_ticker_news`、`financial_times_massive`、`the_information_massive`。两部分重叠四个（Benzinga、Reuters、IR、SEC），最终 **55 个**。逐项清单、排名和 CSV 哈希见 `source-exemptions.json`。1–30 名中未被指定的来源及表外其他来源不自动豁免，不按 publisher、域名或展示别名猜测匹配。

生产 source_definitions 确认 FT、The Information、企业 IR 均以这些实际 key 启用，各有 20 条启用绑定。Scheduler 的旧 catalog 尚无新 FT/Information 条目，因此核验采用实际生产来源表。55 个 key 中只有 `stocktwits_messages` 不在现行定义表：它是 CSV 第 51 名，仍有 legacy manifest/adapter，按要求保留豁免 key，但没有新增或启用来源。见 `source-production-check.json`。

## 验证证据

- 针对性回归 **141 passed**：独立 xhigh/W1 不变、精确豁免、NEW/OLD、零回执费用、并行汇合、实时/CLOSED/Sweep、冻结恢复、异常放行、租约失效、Sol/Operations 同线程及逐 Turn 速率。
- 扩展检查 95 passed / 1 个既有失败；合入同期 main 后集成检查为 100 passed / 同一既有失败。失败为 `test_light_completion_uses_o2_only_supplement_even_when_full_o3_enabled` 的旧 dirty_case 夹具依赖，W4 初次开发时已在未修改基线复现。本轮没有修改无关业务消除该用例，未将其记为通过。XML 回执随目录保留。
- 六个候选镜像逐个完成无网络导入、名单/schema/独立 xhigh 及 v4 Prompt 哈希检查。
- 实际 Scheduler 镜像内执行一次非业务 Native W4 调用：Luna/xhigh，供应商回执 tier=fast，结构化返回正常。未创建生产 Case、执行 W1/W3 或交易，见 `native-w4-smoke.json`。该烟测不用于重新评估分类质量。
- 实际 Worker 镜像内隔离会话以 Sol/high/default 开始，再以同线程 Luna/max/default 继续，准确取回上一轮 memo。无生产 Task、工具或交易动作，见 `native-context-smoke.json`。业务提交路径由功能回归覆盖。

## 发布及线上状态

复用既有 `dynamic_ownership_release` / `storage_release`，在当时有效角色镜像上构建窄覆盖层，保留原依赖和 Native SDK。更新 API、Projector、Control、Maintenance、Worker、Scheduler 六个组件，没有重建无关采集或交易执行组件。

最初两次切换因 Scheduler 未空闲被安全检查拒绝，原服务继续运行。之后以 180 秒窗口等待协作空闲，约 41 秒后正常退出，再切换 Worker/Scheduler；没有强杀任务。

六个组件均运行、restart_count=0；API/Worker health=healthy，其余未配置 Docker healthcheck。所有 W4 发布文件逐项哈希匹配。Scheduler 启用参数正确，W1 API profile 仍为 `openai_luna_all_high`。见 `production-proof.json`、`source-baseline.json`。

Control 随后被同期 **3afa97b93** 修复发布覆盖。已确认新 Control 镜像以本轮镜像为基础，保留全部 W4 文件，哈希无差异，没有回滚覆盖它。见 `compatible-control-overlay.json`。本地合入该 main 修订复验；其业务变更不计为本轮工作。

截至有界检查，新消息均为 FULL，W1/W2 和原 Luna/max W3 继续路由。尚未观察到新轻量自然消息的豁免/PASS/DROP 回执。当前激活分布为 11 FULL、9 LIGHTWEIGHT，本轮没有改变。因此已验证上线配置及 Native 功能烟测，但不声称自然轻量流量、真实新增等待 P95 或生产过滤率已经验收；没有为制造回执向生产投递历史或虚构消息。

## 回退与运维

发布工具保留组件 previous 镜像及 Git 父版本；远端 `/var/lib/doxagent/releases/dynamic-ownership-d3036512b5af/` 保存 manifest、状态与 Compose 回退资料，目录 0700，含环境信息的 private 文件已限制为 0600，未复制或提交其内容。

功能回退优先保留当前兼容代码，在 Scheduler 组件级配置关闭 W4 与普通轻量 Sol 两个开关；旧 Case 保留冻结决策。已有 W4 字段/Turn 不适合直接交给旧 schema 镜像读取。不要整份恢复旧 state/Compose 覆盖同期 Control 等发布，也不删除 Case、回执或撤销业务提交。

普通用户远端 fetch 遇到既有 Git 对象目录权限问题，使用现有 sudo 权限完成快进同步，未清理或覆盖工作区已有数据删除。

一次早期状态查询范围过宽，将含凭据环境字段输出到本次工具日志；后续已改为白名单查询。敏感值未写入本轮交付文件或 Git，建议另行轮换涉及凭据；本轮未擅自改动凭据而中断生产服务。
