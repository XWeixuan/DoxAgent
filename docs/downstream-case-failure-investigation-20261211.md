# 下游 Case 失败排查报告（2026-12-11）

## 结论与统计口径

北京时间 2026-12-11 01:37–01:40 只读核查生产 Runtime，并核对看板投影代码：13 个失败结果 = 1 个已知 ABSI Fast Case + 12 个普通 Case。普通 Case 中 3 个已在昨日报告排查，本轮新增排查 9 个。新增 9 个全部在 W1 终止，没有进入 W3；8 个因 Haiku/OpenRouter HTTP 429 转入 Luna/OpenAI，1 个因 Haiku R2 输出四个 reference_ids（最多允许三个）转入 Luna/OpenAI，随后全部明确返回 `credit_balance_exhausted`。

直接阻断是备用 OpenAI API 账户余额耗尽，不能通过代码修复补足余额。429 的上游具体原因无法追溯，因为当前 OpenRouter 适配器主动丢弃错误正文。引用超限是模型违反已有输出合同；本地校验正确拒绝，没有发现 Schema 在传输时漏掉 maxItems 的问题。

看板 CURRENT_TRADING_DAY 窗口为 UTC 12-10 07:00 至 12-11 07:00，即北京时间 12-10 15:00 至 12-11 15:00，交易日标签 12-10。不是北京时间 12-11 零点开始的自然日。`v2_read/projectors.py:812` 将 FAILED 和 UNAVAILABLE 都映射为 FAILURE，因此仅查询 status=FAILED 会漏掉 8 条，误认为只有 5 条。

## 逐案核对

以下时间均为北京时间 12 月 10 日，表示 Case 创建时间。完整标题、来源、原始错误和 turn 收据保存在本地证据目录。

| 分组 | Ticker / Case ID | 时间 | W1 首次失败 → 最终失败 |
|---|---|---|---|
| 排除的已知 Fast | ABSI / case_5a523dd0c6414995b07abe4894843d98 | 16:37:44 | fast_no_valid_result；shadow_only=true，沿用昨日报告 |
| 已排查普通 | NBIS / case_6ad05f2a0c4f467f8dd4fb911d464934 | 20:27:15 | R1 429 → 旧版 OpenAI provider_stream_failed |
| 已排查普通 | IONQ / case_42210ef354564dd2839e7b5728bca35d | 20:27:21 | R1 429 → 同上 |
| 已排查普通 | RKLB / case_5c9a13b83d914eabae15bac5e83c7567 | 20:33:12 | R2 四个引用 → 同上 |
| 新增 | MU / case_af526eec73a8431889473b7b0359f972 | 21:50:13 | R1 成功；R2 429 → 明确余额耗尽，修复分类前记为 FAILED |
| 新增 | BE / case_af958309bd574a6f999ab31598a61088 | 22:05:13 | R1 成功；R2 四个引用 → 明确余额耗尽，UNAVAILABLE |
| 新增 | BE / case_070cb831aac744f8bdc2df8f16a20fba | 23:01:28 | R1 429 → 明确余额耗尽，UNAVAILABLE |
| 新增 | SNOW / case_47c9e12b52a44669a19deed521b85fe9 | 23:01:31 | R1 429 → 明确余额耗尽，UNAVAILABLE |
| 新增 | COIN / case_b3ffe855169b452893b4a347dc9809f0 | 23:01:34 | R1 成功；R2 429 → 明确余额耗尽，UNAVAILABLE |
| 新增 | INTC / case_c74d9c4c535b4e288d79f48a241e885c | 23:01:35 | R1 429 → 明确余额耗尽，UNAVAILABLE |
| 新增 | BE / case_2dc90abbed394d52b28cfd8fbf96d157 | 23:01:54 | R1 429 → 明确余额耗尽，UNAVAILABLE |
| 新增 | HIMS / case_ccf032288b59440bb52730df0b7d6c8b | 23:12:26 | R1 成功；R2 429 → 明确余额耗尽，UNAVAILABLE |
| 新增 | MU / case_79c9510a42f649f3b3f25cba2a20e206 | 23:12:27 | R1 429 → 明确余额耗尽，UNAVAILABLE |

除 ABSI 外，12 条均无 frozen_inputs.fast_lane。新增 BE 引用超限标题为 “More Than Half of U.S. Commercial and Industrial Businesses Are Pursuing Onsite Power as Grid Constraints Intensify, Bloom Energy Survey Finds”，模型输出 OLD，引用 `[E775,E776,E777,E780]`。这不是确认的最终 OLD 结果，因为该输出未通过校验。

旧 NBIS/IONQ/RKLB 当时客户端已丢弃 SSE 原始 code，不能逐条声称原始错误码已被追溯证实。新增九条均有明确余额错误收据，无需类推。

## 机制、缺陷与因果边界

### W1 主备与错误传播

生产冻结配置使用 Haiku 5.5 high / OpenRouter / google-vertex/global 为 W1 主路由，Luna/OpenAI 为备用。`service.py:1732–1762` 将 429、供应商错误等纳入回退触发集合；R2/R3 还将结构化和语义校验失败纳入集合。触发后持久化本轮 fallback 状态，后续 attempt 使用备用配置，不自动在两个供应商间来回切换。当前固定上游端点且 `allow_fallbacks=false`，由应用控制回退。

因此，主供应商短暂异常本可被备用吸收；备用余额耗尽使每次被触发的回退必然终止。单次 429 后立即转入备用是现有策略，不能仅因备用账户无钱就判定该策略为新增代码 bug。增加主供应商重试会改变时延与费用，需独立验证，不能保证消除问题。

### 引用超限

`schema.py:303` 将 W1NoveltyResult.reference_ids 限为三个。`openrouter.py` 同时将此 Schema 放入模型可见合同和 response_format；`bailian_strict_wire_schema` 保留 maxItems。离线重放 RKLB 与 BE 原始输出均得到唯一的 reference_ids/too_long 错误。说明没有被本地代码误判，也没有找到传输遗漏上限的证据。

业务提示词 reference_ids 段、最终 consistency_checks 未用自然语言再次强调“三个”上限，可作为可靠性加固点；但模型已经看到 Schema，不能将提示词描述成与 Schema 相矛盾。不要截断已返回引用来强行接受：可能破坏事实覆盖证明及 fact_attributions 一致性。

### 当前仍存在的诊断缺陷

`openrouter.py:459–480` 非 200 时调用 response.read()，却只返回 `OpenRouter returned HTTP 429`，不保存供应商 code/message/request ID。它不制造上游 429，但妨碍区分上游限流、容量、账户约束，也妨碍判断应重试还是调整配额。现有 Case 收据不足以补回丢失正文，本轮不能进一步锁定 429 的供应商内部根因。

OpenAI SSE 错误被错误归为可重试 stream_failed、并丢弃真实余额错误，是此前已经修复的客户端缺陷。新增 MU 21:50 案发生在错误详情修复后、余额分类修复前，仍重复调用备用两次；22:05 后余额错误均按 UNAVAILABLE 单次结束，证明修复生效。分类修复改善重试和诊断，不会使余额耗尽的请求成功。

### W4 及 Fast 的关系

普通流程并行运行 W1/W4。W4 的 OpenAI 调用也受到余额耗尽影响；但 `service.py:1133–1164` 将 W4 异常记录为 FAILED 并按 FAILED_PASS_THROUGH 放行。W1 异常则直接传入 _fail_case。因此不能将这些 Case 的终止归因于 W4，也不能仅以没有新增失败数认定 W4 已恢复。

01:39 有界抽取最新 100 条 turn：70 条 OpenRouter OK、30 条 OpenAI UNAVAILABLE。最新明确余额耗尽为 UTC 17:38:41（北京时间 01:38:41）。Haiku 并非持续全面不可用；OpenAI 仍未恢复。该样本是 attempt 数，不是 Case 数，也不是整日成功率。

没有证据将上述供应商响应归因于 Fast 赛马、Worker READY 或 OOM；本轮未做系统资源事故的独立全面审计。

## 机制引入时间

以下为 Git 可证实的代码引入时间（北京时间），不等同于每次生产部署时间。

| 机制 | 提交及时间 | 说明 |
|---|---|---|
| reference_ids 最多三个 | 22f51e762，2026-08-31 20:08 | 已有业务合同，不是 Fast 引入 |
| FAILED/UNAVAILABLE 都计 FAILURE | 8f10db01e，2026-09-09 02:14 | 解释看板 13 与仅 FAILED 五条的差异 |
| OpenRouter HTTP 状态映射并丢弃正文 | 0ac584949，2026-10-19 05:19 | 当前诊断缺陷来源 |
| R1 显式供应商回退 | a1d9dcff4，2026-10-22 06:39 | 429 等触发回退 |
| R2/R3 校验失败转备用 | ea069dffd，2026-11-04 19:35 | 引用超限触发此规则 |
| 原生 OpenAI SSE 错误笼统分类 | f3f5a7bec，2026-11-07 00:02 | 初始适配器已存在；12-10 修复 |
| 独立 W4 与异常放行接线 | d3036512b，2026-12-03 06:07 | W4 失败并不直接终止本组 Case |
| W1 主备对调为 Haiku→Luna | 30e4d732b，2026-12-04 04:00 | 同日生产发布见 w1_haiku_primary_release_20261204.md |
| 保留 OpenAI SSE code/message | a2a526421，2026-12-10 21:48 | 昨日发布回执 21:50:39 |
| 耗尽余额改为不可重试 UNAVAILABLE | a13a85c8a，2026-12-10 21:53 | 昨日发布回执 21:56:46；新增 Case 验证生效 |

## 证据与验证

证据目录：`D:/DoxAgentBacktest/case-failure-20261211/`。cases.json 为 13 条 Case 有界列表；turns.jsonl 为这 13 条的选定 Case 元数据及 turn；recent.json 为最新 100 条 turn 的摘要；list.py/turns.py/recent.py 为只读查询；reproduce.py 为原始无效输出重放。

生产 SQLite 使用 mode=ro。实际 Scheduler 的 openrouter/openai_platform/service 文件 SHA256 与本地按 LF 归一化后相同，schema 文件与本地原始字节哈希相同；因此上述关键代码机制已与运行容器核对，而非只凭本地 main 推测。

离线验证：`pytest tests/test_w1_haiku_primary.py tests/test_openai_stream_error.py -q`：15 passed。两条原始超限输出均复现 too_long，模型 wire Schema 保留 maxItems=3。未发起真实模型探针、重放生产 Case、修改账户/生产配置或发布代码。本轮交付为报告与待实施方案。

关联：[昨日排查与已发布修复](fast-lane-and-normal-case-failures-20261210.md)；[本次修复方案](downstream-case-failure-repair-plan-20261211.md)。
