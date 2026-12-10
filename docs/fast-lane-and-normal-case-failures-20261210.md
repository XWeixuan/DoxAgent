# Fast Lane 与普通 Case 失败排查、修复

2026-12-10，北京时间。证据及测试输出：`D:/DoxAgentBacktest/fast-lane-failure-20261210/`。

## 1. Fast Lane：旧 ABSI Case 的基础设施异常被错误固化

Case：`case_5a523dd0c6414995b07abe4894843d98`。

- 标题：Converge Bio and Lundbeck Partner to Accelerate Antibody Discovery with AI。
- 来源：Synoptic / PR Newswire。16:37:44 创建、16:39:00 失败，发生在 19:04 真实交易启用之前。
- 冻结配置 `fast_lane.shadow_only=true`；本次未修改、重放或提升该 Case 的权限。
- A/B 两支均在 Thread/材料准备 RPC 阶段报 `All connection attempts failed`。分支 thread_id、worker_job_id、模型 attempt 都为空/0，没有有效交易决策；主阶段错误为 `fast_no_valid_result`。
- 原 Fast 编排将所有非租约异常写成分支 FAILED。随后原 Effect 虽重试 3 次，却因分支已 FAILED 而直接结束，无法在服务恢复后重新连接原身份。

触发因素是当时准备 RPC 无法连接；具体历史网络底层原因没有更完整的请求错误记录，不能据此指认为 DeepSeek 模型错误或余额错误。代码根因则明确：赛马边界吞掉了现有基础设施可重试语义。此前模型失败测试没有覆盖真实临时断连后的恢复，这是前轮验收遗漏。

### 修复

`persistent_runtime_v2/fast_execution.py` 对与原 Effect 相同的临时 HTTP/未知提交、控制及 SQLite 争用异常保留可重试性质，不写成不可恢复的分支 FAILED。

本轮仍先消费另一支的有效结果，首个 LONG/SHORT 正常立即提交；两支当前回合结束后，将原异常交回既有 Effect 重试。已保存的 NO TRADE/交易结果直接重附着，原 Fork/Job 身份继续复用，不重复调用成功模型或改变已生效决策。真正模型失败/无效结果仍沿用原分支失败规则。

仅在现有有界赛马内存对象暂存本轮异常；没有新增持久化状态、恢复表、轮询、重试循环或后台资源。Operations 与交易执行路径不变。

### 验证与发布

- 新增 12 项真实 Runtime 编排测试：影子/实时 × 双断连/另一支 NO TRADE/另一支 LONG × ConnectError/dispatch_unknown。验证 Effect attempt budget 不因基础设施异常被消耗、Fork 幂等键不变、成功模型只调用一次、首意图不被尾支或恢复覆盖、Sol Operations 仅执行一次。
- Fast、live、上述恢复、Worker receipts、W3 与 READY 相关回归 **110 passed**。全部使用替身模型，无新增付费模型测试。
- 提交 `58bf534b82a16b10591d3a57b249cce44c09068e`；21:44:12 Scheduler 启动，21:44:43 Owner 完成校验。镜像 `0772b6df3ef3…`，实际文件 SHA256 `71120e89694777fa40858741c620dfffbfe7c3c188bfd5c06ef9e8e46a453828`。
- 仅更换 Scheduler，原清单另外 22 个容器 ID/镜像及全部资源限制不变；Worker READY 6+1+1、NORMAL、cleanup quarantine=0。真实 Fast 输出开关仍开启；旧失败记录保留，不人为改写历史成功。

## 2. 普通 Case：主供应商触发回退，OpenAI API 余额耗尽阻断回退/W4

21:45 查询实际找到 3 个普通失败，均无 `frozen_inputs.fast_lane`，不是新版 Fast Case，也没有进入 W3。

| Ticker / Case | 时间 | 主路径实际失败 | 共同终止点 |
| --- | --- | --- | --- |
| NBIS / `case_6ad05f2a0c4f467f8dd4fb911d464934` | 20:27:15–20:27:28 | W1 R1 Haiku/OpenRouter HTTP 429 | W1 回退 Luna/OpenAI 连续流错误；W4 Luna 也失败 |
| IONQ / `case_42210ef354564dd2839e7b5728bca35d` | 20:27:21–20:27:34 | W1 R1 Haiku/OpenRouter HTTP 429 | 同上 |
| RKLB / `case_5c9a13b83d914eabae15bac5e83c7567` | 20:33:12–20:33:44 | W1 R1 成功；Haiku R2 输出 4 个 reference_ids，Schema 最多 3 个 | R2 回退 Luna/OpenAI 连续流错误；W4 Luna 也失败 |

NBIS 标题为 TSX futures drop as gold slips after Fed decision；IONQ 为 Tennessee Awards $43M to Strengthen Quantum Hub；RKLB 为 One Iridium Twist Could Turn Rocket Lab Into a $100 Stock in 2027。没有降低 Schema 约束或静默裁剪引用来消除失败，也没有改变普通工作流模型选择。

### 为什么早先只显示笼统流错误

原 `openai_platform.py` 遇到 HTTP 200 内的 SSE `type=error` 时丢弃供应商 code/message，一律报 `provider_stream_failed: OpenAI stream returned an error`。

这并非仅有三条偶发：21:46 对最近 1600 个 turn 的有界查询，覆盖 19:00 后 1109 个 turn，其中 W4 OpenAI 有 346 条 stream_failed attempt（167 FAILED、179 PENDING_RETRY），另有 111 条成功；这是 attempt 数，不是失败 Case 数。许多 W1 判 OLD 的 Case 按原逻辑无需 W4，因此不会全部显示 Case FAILED。最新样本仍在持续失败，不能宣称普通 API 已恢复。

### 已从自然流量确认的根因

先做局部修复：把供应商 code 和最多 500 字符 message 写回原已有错误字段，保留原 request_id/response_id，不新增调用、审计表或写入流程。相关回归 94 passed、2 skipped（原测试按环境跳过）。诊断增量提交 `a2a526421`，21:50:39 Owner 完成发布。

随后自然 W1/W4 请求明确返回：

> code=credit_balance_exhausted; You have no credits remaining.

例如 W4 `case_5786bacd5523434fba2dbcaeada7ab76`，request_id `req_aa1b505fd8f34664844dbec278001b07`；W1 R2 `case_af526eec73a8431889473b7b0359f972`，request_id `req_13650aebe7224f808337730b54561b30`。均为原自然业务请求，没有新增付费探针。

**当前持续阻断原因是生产 Scheduler 的 `OPENAI_API_KEY` 对应 API 账户无余额。** 这与界面显示的 OpenRouter 余额不同。旧三条调用的 SSE code 已被当时客户端丢弃，不能逐条追溯证明其原始码；它们明确经历了同一 OpenAI 流错误，且随后的连续自然请求现已证实 credit_balance_exhausted。

### 最小修复与恢复边界

- `credit_balance_exhausted` 与 `insufficient_quota` 在 SSE/HTTP 中统一按已有 `provider_balance_unavailable` 处理，余额耗尽不做无效的临时错误重试；现有主/备供应商政策继续生效。
- 保留短错误详情，继续使用原错误字段和收据；不增加供应商暂停门禁、额外账户读取、模型切换或周期探针。
- 增加 SSE 平铺/嵌套错误及 HTTP 402/429 信用耗尽回归。最终 OpenAI 相关完整回归 **100 passed、2 skipped**；原环境 skip 保留，未新增真实模型调用。
- 代码无法补充账户余额。需账户所有者在 [OpenAI API 账单](https://platform.openai.com/settings/organization/billing/) 给对应账户充值。没有代为充值或擅自更改模型，也不自动重放过时交易消息。

### 与 Fast Lane、服务器资源的关系

这三条普通 Case 在 W1/W4 的直接 API 路径失败；失败前尚未进入 Fast W3 或 Codex Worker。供应商显式 429、SSE credit_balance_exhausted 和 RKLB 的结构化约束错误，均有独立证据，不能简单归因于 Fast READY 增量或本机 OOM。

Fast 修复只改 Fast 编排，普通诊断修复只改变错误详情/既有余额错误分类；未改账户、交易权限、仓位、资金规则、全局调度或资源上限。最终发布与收尾验证另行追加于下。

## 3. 最终发布与验收

- 余额分类提交 `a13a85c8a3559e945c1e8658b45a3ea5802c8da1`；Scheduler 于 **21:56:13** 启动，21:56:46 Owner 完成检查。最终镜像 `sha256:ead9f756328fa35ff87144479cf8cbd3754fe717c6bacdd8928b2b355a3f0d1b`。
- 最终只涉及 Fast 编排和 OpenAI 错误处理两个业务模块；通过既有 Release Owner 单角色增量发布。21:57 七个相关实际文件哈希均与连续构建回执一致，配对 Native/SDK 检查通过。
- 从本轮开始的容器清单对照，除了 Scheduler，另外 **22 个容器 ID/镜像不变**；全部 memory/swap/CPU 限制保持。Worker 有 2 个自然运行 Job，READY=6+1+1，NORMAL，cleanup quarantine=0；Delivery/Executor heartbeat 和既有交易连接正常。
- 原 ABSI 仍是 FAILED、shadow_only=true，实时 `trade_intents` 中无该 Case，未重放历史消息或补发交易。Fast 实时准入/输出配置继续保持开启。
- **自然请求验收了新分类：**21:56:25、21:56:37、21:56:38、21:56:46 的 W4 均以 attempt=1、`UNAVAILABLE / provider_balance_unavailable` 结束，明确保留 `credit_balance_exhausted`；没有再把余额不足当作临时流错误做第二次相同请求。
- 因账户未充值，普通 OpenAI 路径截至 21:57 **尚未恢复可用**。服务健康、代码正确部署、错误分类正确，与供应商账户已恢复是不同验收结论。没有声称资金问题通过软件修复消失，也没有擅自切换生产模型。
- 全过程没有新增真实模型测试、压力测试、生产测试单、永久探针或新的审计/数据机制。测试与一次性取证均复用现有能力。

本地执行时发现 C 盘空间耗尽；已恢复写入失败的本轮文件，迁移本轮此前的三个已结束 pytest 临时目录至 D 盘保留，后续测试临时目录也改到 D 盘。未删除用户文件，未涉及生产磁盘/内存配置。
