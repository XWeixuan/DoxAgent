# W3 输入上下文与首次缓存优化：生产发布验收

日期：2026-12-05。以下时间均为北京时间（UTC+8）。

**生产发布与 20 分钟运行验收通过。** 共捕获 5 个自然 Case：COIN×3、INTC、SNOW。5 次首次 Trade 均有缓存，公共业务消息均为 **4,371 / 4,558 Cached（95.90%）**；10 个业务阶段最终全部 COMMITTED、attempt=0，无新增失败、重试、OOM 或异常重启。样本全为 Standard / NO_TRADE，因此不把本窗口解释为研究工具、后续请求或实际交易能力的全面验收。

## 发布范围与切换

- 应用实现：`50679bfe8`；正式发布依据：`b3aa26c5c`。SDK/Native 均保持 0.172.0，配对 Native SHA 为 `5987f661c6806334b46e828670ad25c8a58665b6918f8ad2e1062a64806524b4`，Code Mode host SHA 为 `219eb1265524ec8161c6ee4880f8fb718c84d3234097dfa7b659ddd6f08d141e`。
- Worker：`5c191f4e9dae` → **`5987089b6be1`**；Scheduler：`699e18669461` → **`81a37fe14f50`**。基于各自已接受镜像，仅对所属模块应用本轮增量补丁；没有用整份旧工作树替换角色源码。构建与上线均核验精确源码、SDK、Native 能力及配对 SHA。
- 正式 Owner 保留原镜像/配置回退点，使用现有空闲门闩与协作排空；04:14:55 完成发布。没有取消在途模型调用、强杀进程、重放 Case 或注入测试交易。
- 新执行包冻结 `w3-lean-v1`，Root/Trade 使用同一原 Trade Schema；Operations 保留独立 Schema、Luna Max 和同 Case 历史。旧已绑定 Case/历史不迁移，旧未领取库存通过已有机制退役。

## Root、READY 与实际输入

新公共 Root：`01a242b1-fc75-7771-ab70-768f5bce53ba`。实际 Sol High / Standard，初始化只发生一次模型响应：Input **6,973**、Cached **0**、Output **36**、Reasoning **0**。没有时钟或其他工具调用；READY 补充没有模型请求、没有额外预热。

六个 READY 与五个业务子 Thread 的 canonical 元数据已核对：独立 id/session_id，`forked_from_id` 和 `cache_affinity_session_id` 均指向该 Root，历史模式 Paginated。不是只看 SDK 返回的 Fork 关系。消费时一条快照 READY=5，随后补回 6；Dispatcher 始终 ready，settlements_pending=0。

生产 Root 的真实布局为：Developer additional_tools → 固定 base Developer → 权限/安全 Developer → User 冻结 trade.md 与初始化 JSON → High reasoning 配置 → 固定 ACK。业务消息角色没有提升，未加入公开 API 的顶层 instructions。宿主目录、多 Agent 和环境文本未重新出现，world_state 的 agents_md 为空。

实际工具 hash `c486eb7e3e891bb1f16b0a7c19e8b99017bd750b18ee6a562fa95a4ab7532629`，与隔离验收一致；可见 namespace 仅 functions，exec 描述 7,046 字符、wait 769 字符，Web/Research 通过 Code Mode 保留。业务子 Thread 的 Trade 前没有再次追加完整工具定义；Luna Operations 的后续工具配置变化属于原模型切换，不进入其他 Case 首次请求。

Root 与五个 Trade 的 output_schema 规范化 hash 完全相同：`e17a99f1c7d6ae44ccce916d7bee0b7e6a8b1c8f80c4b1d61046fdbbe924efc2`。Operations 为独立 hash。逐项后端 attribution 确认：每个首次 Trade 的工具项 2,089、base 77、权限项 90、业务消息中的 4,371、格式 157 均获得缓存；合计 Cached=6,784。业务消息总计 4,558，剩余 187 未缓存。本轮没有把这 187 的具体边界归属当成已证实结论。

## 20 分钟观察与自然流量

正式采样窗口：**04:15:46–04:35:48，1,202 秒，11 次快照**，两分钟一次，期间休眠。发布到最终复核覆盖 04:14:55–04:37:51。首个 COIN 在就绪阶段 04:15:04 开始；其余四个在正式窗口内开始。窗口末最后一个 Operations 尚在运行，随后自然完成，最终 10 个阶段全部提交；未因窗口结束中断它。

|Trade 开始|ticker|Input|Cached|Uncached|Output|其中 Reasoning|
|---|---|---:|---:|---:|---:|---:|
|04:15:04|COIN|10,381|6,784|3,597|281|0|
|04:23:25|INTC|9,874|6,784|3,090|364|51|
|04:24:27|COIN|11,463|6,784|4,679|314|0|
|04:27:46|SNOW|15,611|6,784|8,827|414|69|
|04:35:09|COIN|11,373|6,784|4,589|327|0|

各 Case 的 Trade/Operations 沿用同一子 Thread，均无重试、失败或技术降级。Trade SDK 时长 7.055–9.985 秒；样本很小、内容不同，不推导严格延迟改善。

首两个 Case 间隔 **8 分 21 秒**，最后两个间隔 **7 分 23 秒**，均复用同一 Root 和公共业务缓存；Root 存续超过 20 分钟，没有主动模型预热、Root 重建或每 READY 模型调用。这个窗口验证了自然请求能够维持当前公共缓存，但没有验证长时间无流量后的过期重建。

|分组|Case / 响应|Input|Cached|Uncached|Output|其中 Reasoning|加权缓存率|
|---|---:|---:|---:|---:|---:|---:|---:|
|Trade 首次 / Sol High / Standard|5 / 5|58,702|33,920|24,782|1,700|120|**57.78%**|
|Trade 同 Turn 后续|0 / 0|—|—|—|—|—|无样本|
|Operations / Luna Max / Standard|5 / 5|92,296|6,912|85,384|10,006|8,729|7.49%|
|Root 初始化|1 / 1|6,973|0|6,973|36|0|0%|

五个 Trade 的逐响应 canonical 与 attribution 计数全部一致；Input 已含 Cached，Output 已含 Reasoning，均没有重复相加。总量不含继承 Root 的 SDK 累计值，Root 成本独立列示，不推算实际 Credits。

此前 182 Case 的首次加权缓存率为 31.87%，每 Case 平均首次 Uncached 为 15,679.85；本窗口为 57.78% 和 **4,956.40**。这只是生产观察对照，样本长度、ticker 与业务内容不匹配，**不能把差额全部归因于此次改动或作为稳定节约比例**。更直接的机制证据是旧平台业务项 4,505/0，现五例均为 4,558/4,371；工具精简后总 Cached 数值较旧 7,808 小，公共业务覆盖反而扩大。

## 健康、诊断关闭与覆盖缺口

11 次快照均无新失败、OOM、异常重启或 settlement 积压。Worker 内存约 1.099–1.248 GiB、CPU 1.25%–59.98%；Scheduler 249.3–609.9 MiB、CPU 110.78%–178.56%，在原限额内。采样包含其他运行任务，不能当作严格资源 A/B。

诊断只在本次窗口暂时开启。收尾通过同一正式 Owner，等待 Worker 空闲后以**相同镜像**移除诊断变量，计划内重建 Worker、协作停止/恢复 Scheduler。04:37:51 复核：诊断变量已不存在，Worker healthy，Dispatcher ready、pending=0，六个 READY 恢复，Root 未变化、没有新增 Root 模型请求。该计划内收尾与“观察期无异常重启”分开记录。

本窗口全是 NO_TRADE、Standard，每个 Trade 仅一个响应，没有真实 Research/Web、Turn 内后续、Fast、LONG/SHORT 或 Broker 提交样本；这些能力的本轮证据仍来自开发期隔离验收，不能宣称已被本窗口再次覆盖。没有发现需要回退的问题，生产保留本次版本；没有合入 origin/main。

## 证据与回退

正式发布目录：`/var/lib/doxagent/releases/w3-lean-b3aa26c5c/`，保留原镜像、私有配置和 build/deploy/finish 收据。回退须走同一 Owner，保留绑定 Case 及 Native 历史兼容能力，不批量改写 Thread。

本地脱敏证据：`artifacts/audits/w3_lean_release_20261205/`，包含 11 次快照、收尾复核、逐响应汇总、canonical 布局/身份、源码与 Native 核验、发布回执。认证值和正式私有 Compose/manifest 没有导出。只查询已定位的 SQLite Job/Thread 及小型审计文件，没有扫描全部 rollout、执行大规模回测或新增常驻服务。
