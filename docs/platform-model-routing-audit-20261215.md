# OpenAI Platform 节点模型与优先级核查

核查时间：2026-12-15 21:01–21:02（北京时间）。仅只读检查，没有修改生产配置或发起模型测试请求。

依据生产 API/Scheduler 容器白名单环境变量、活动执行 bundle、Scheduler 已部署代码及现有调用回执。活动 bundle 为 `b065602063a6b5ef2315e3714087a52d358742350945c90b8270f83716018bd7`。五个模型路由/传输/编排源文件在统一换行后与本地 SHA-256 一致。证据：[production-audit.json](evidence/platform-model-routing-20261215/production-audit.json)。

## 当前生效配置

API 与 Scheduler 均设 `DOXAGENT_PERSISTENT_RUNTIME_V2_API_PROFILE=openai_luna_all_high`、`DOXAGENT_PERSISTENT_RUNTIME_V2_W1_HAIKU_PRIMARY=true`。不能仅凭 profile 名称判断首选模型或每轮推理强度；W1 主备完整交换，且 W1R3 OpenAI 参数仍为 medium/default。Scheduler 开启 W4，推理强度 xhigh。

下表按首选 → 备用排列。Haiku 的精确模型名是 `anthropic/claude-haiku-5.5`，通过 OpenRouter 固定 `google-vertex/global`，推理 high。Luna 的精确请求模型名是 `gpt-6-luna`，通过 OpenAI Platform `https://api.openai.com/v1/responses`。

| 节点 | 模型调用优先顺序 | OpenAI 推理强度 | OpenAI service_tier | OpenAI 缓存 TTL |
| --- | --- | --- | --- | --- |
| W1R1 | Haiku → Luna | high | default | 12h |
| W1R2 | Haiku → Luna | high | fast | 30m |
| W1R3 | Haiku → Luna | medium | default | 30m |
| W2R1 | Luna → Haiku | high | fast | 12h |
| W2R2 | Luna → Haiku | high | fast | 30m |
| W2R3 | Luna → Haiku | high | fast | 30m |
| W4R1 | Luna；未配置跨模型备用 | xhigh | fast | 30m |

这些 Platform 路由均未显式设置 `service_tier=priority`。模型回退顺序、推理强度和请求服务档位是三个不同维度。W4 不在 W1/W2 的模型回退分支中；同模型重试仍受现有编排策略控制。W1/W2 的鉴权、余额、限流、超时和传输等错误可激活备用；R2/R3 还涵盖结构/语义输出校验失败。冻结后的既有 Case 使用自己的配置，不能假定都随当前环境变量变化。

## 实际回执

最终抽样读取最近入库的 1,000 条 turn，创建时间约为北京时间 2026-12-15 14:38:20–21:01:43。该窗口不是全天统计，也不是 1,000 个 Case。

- W1R1：Haiku 成功 251 条；Haiku HTTP 402 / `provider_balance_unavailable` 27 条；Luna 成功 26 条。抽取的 Luna 成功回执确认 `response_model=gpt-6-luna`、`service_tier=default`。
- W1R2：Haiku 成功 81 条；Haiku HTTP 402 / `provider_balance_unavailable` 196 条；Luna 成功 195 条。抽取的 Luna 成功回执确认 `response_model=gpt-6-luna`、`service_tier=fast`。窗口边界和进行中的调用会使失败与后续成功数量不完全配对。
- W4R1：Luna 成功 224 条；抽取的回执确认 `response_model=gpt-6-luna`、`service_tier=fast`，记录的推理强度为 xhigh。
- 此窗口没有 W1R3 或 W2 回执，因此上述轮次的当前参数由活动配置确认，不能据此声称当天实际执行过。另一次按入库顺序取样得到 12 月 2 日的 W1R3、W2 成功回执，与表内 OpenAI 参数一致；这只是历史样本。进一步按创建时间查询全表最新值触及 20 秒只读查询截止并中断，未据其推断最新业务执行时间。

目前 W1 的配置首选仍是 Haiku，但余额不可用使近期许多实际成功请求落在 OpenAI。错误回执可证明 OpenRouter 返回 HTTP 402；没有读取其账户账单，不能进一步断定具体账户余额或计费限制。

本次清单针对业务编排中直接调用 OpenAI Platform 的 W1/W2/W4。W3、研究及维护等 Codex SDK 调用属于另一调用路径，未将 SDK 的 provider=openai 或 bundle 中 w3_model 字段当作 Platform 直连证明。没有修改业务代码，无需追加代码变更 changelog。
