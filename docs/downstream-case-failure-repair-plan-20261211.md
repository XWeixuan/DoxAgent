# 下游 Case 失败修复方案（2026-12-11）

本方案基于[排查报告](downstream-case-failure-investigation-20261211.md)。状态：待实施；本轮未修改运行代码、生产配置或资金账户。

## P0：恢复备用账户可用性

对应生产 Scheduler OPENAI_API_KEY 的账户需要恢复 API credits。由账户所有者核对对应组织/项目的账单及余额，避免把看板 OpenRouter 余额当作 OpenAI 余额。代码不能替账户充值。

完成后优先使用自然 W4/OpenAI 回执验收：不再出现 credit_balance_exhausted，并实际得到 OK 结构化输出。自然发生 W1 回退时，再确认主路由错误→Luna 成功→Case 正常完成；若观察窗没有回退样本，必须标记“W1 回退生产验收待观察”，不能以 W4 成功代替全部验证。

保留既有非重试余额分类；不要为了降低失败计数把 UNAVAILABLE 改成 OLD/成功，或自动重放九条旧交易消息。旧案保留原始状态，恢复通过新 Case 验收。

## P1：修复 OpenRouter 错误正文丢失

修改 `src/doxagent/persistent_runtime_v2/openrouter.py` 的非 200 分支。复用已经读取的 response body，安全提取 error.code、error.message 以及响应头 request ID；写入现有 RuntimeResponsesError/turn 收据字段，不增加表、探针或定时任务。

仅保留允许字段，message 限长（与 OpenAI 现有 500 字符边界一致）；不得将整个请求、Authorization、任意 metadata/raw body 写入日志。空正文、非 JSON、嵌套错误格式都不能使错误解析本身崩溃。先保持现有 HTTP 错误分类、Retry-After 与回退行为，取得自然 429 详情后再决定是否需要更改分类或配额，不能根据 HTTP 429 猜测供应商内部原因。

有意义的离线回归：429 带 code/message/request ID；无效 JSON/HTML/空正文；超长 message；402/401/5xx 原分类不变；Retry-After 边界；错误详情不包含请求凭据。验证主备切换次数和成功轮次不变。发布只涉及拥有该适配器的 Scheduler，按既有增量发布流程核对运行文件哈希，使用自然错误回执验收；无自然 429 时保留此项待验收。

## P1：加固 W1 R2 引用合同表达

在 `prompts/persistent_runtime_v2/w1_r2.md` 的 reference_ids 段与 `case_output_contract.py` 对应已有校验提示补充明确的“最多三个、只保留直接支撑核心事实判断的 Event；fact_attributions 只能引用最终 reference_ids”。维持 NEW/OLD 语义与本地 max_length=3，不裁剪模型返回结果，不将失败输出标为有效。

必须覆盖三个有效引用、四个无效引用、NEW 带合法历史归因、OLD 空引用拒绝、fact_attributions 的 event_id 不在最终引用集合时拒绝。复用本次 BE/RKLB 输出作为回归素材时仅保留必要字段。请求构建测试同时断言 wire Schema maxItems=3 和提示词包含上限；该测试只能证明合同正确传递，不能保证真实模型永不违约。

如模型频繁出现无法用三个 Event 覆盖的真实事实结构，应另做业务合同评估，而不是直接扩大上限。本次两个失败样本不足以证明需要放宽上限。

## P2：按证据处理 429

取得供应商明确错误后，再区分请求/token 配额、上游容量、账户限制等。配额问题调整对应供应商配额；容量问题评估现有端点策略。若考虑在 429 后保留一次主供应商重试，应遵循 Retry-After、轮次总预算与时延限制，并证明不会额外重跑成功轮次或覆盖已生效结果。不要在没有证据时扩大并发、更换模型或增加无限重试。

## 发布与验收边界

实现代码后按用户要求追加 changelog，先跑适配器、W1 合同、主备回退和 OpenAI 错误分类相关回归；不以付费模型重复探针代替确定性验证。发布前保存当前版本、镜像和哈希，只发布实际修改的角色；异常时回滚该增量。回滚客户端或提示词不能恢复供应商余额。

验收分别记录：账户自然调用恢复、错误详情保留、合同回归通过、自然 W1 回退成功。统计使用同一交易日与 FAILED+UNAVAILABLE 去重 Case 口径；W4 attempt 错误单独展示，不与 Case 数相加。旧失败数不会因资金恢复而自动下降，这不构成修复失败。

本轮已完成的基线验证：相关既有回归 15 passed；两条原始引用超限输出离线复现。以上 P0–P2 尚未实施，不能作为修复完成或生产验收通过的证明。
