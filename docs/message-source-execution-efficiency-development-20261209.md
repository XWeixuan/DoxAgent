# 消息源实际执行效率与剩余阻塞——开发与验证报告

日期：2026-12-09。对应[批准执行方案](message-source-execution-efficiency-optimization-plan-20261209.md)。

**本轮完成开发与本地隔离验证，没有生产发布、生产配置修改、生产数据清理或生产真实负载验收。** 代码位于独立分支 `codex/execution-efficiency-20261209`、工作树 `C:/DoxExecutionEfficiency20261209`。原main中的W3/eval、历史删除、并行来源及其他未提交修改未被覆盖；没有合并或推送main。

## 1. 开发基底与范围

使用方案形成时保存的6个角色、34份实际生产文件导出建立基底；开发时没有重新扫描生产数据库。保留Collector的 `identity_control_busy` 延期增量，使用较新Bus版本的发布快照与data_json CAS，未把BODY镜像中的旧保护覆盖回去。未改来源目录、订阅、轮询周期、监测词、相关性或Runtime输入规则。

发布仍须按当时实际镜像/Owner重新构建窄覆盖，不能把本工作树全部源码当成完整最新生产镜像。版本与模块散列依据见[方案生产复核](diagnostics/message-source-execution-efficiency-plan-baseline-20261209.json)。

## 2. 逐项完成情况

| 方案项目 | 实现与主要文件 |
|---|---|
| 1 共享正文扫描 | `live.py` 的Canonical/origin复用改成两个唯一索引点查；保留scope、语言、订阅及发布身份校验。 |
| 2 连接与准备 | `_job` 使用一个只读autocommit scope，避免6–7次建连及PRAGMA；StorageLane逻辑Writer使用一个固定线程、稳定连接，取消/异常先真实收尾，随后rollback/归还。 |
| 3 小事务 | 删除live `begin_fetch`方法和独立访问前提交；轮数内存递增，随defer/renew/结果顺带保存。claim批量读取候选当前状态，生产批不查测试领取限额，减少逐对象重复查询；结果原子性不变。 |
| 4 Spool恢复 | 5秒恢复、启动立即检查；排除本地活动key/revision/token，涵盖滚动Hub和直接finish路径，保留孤儿接管及成功耐久Spool。 |
| 5 容量 | 滚动物化16、prepare16、read8；Hub64及已扩容HTTP保持。没有重新引入Publisher生命周期硬限制。 |
| 6 Collector | 30秒统计flush短批、编码移出写锁；GC基础300秒、积压30秒补跑、非阻塞取锁及短SQL预算；引用索引、活动Work/未flush小时保护；48小时input_seen逻辑有效性独立于物理删除。 |
| 7 BODY导航 | 通用BODY采用commit，目标文档达到FULL即可继续；清掉Anchor旧response，避免新导航失败时抢救旧文章；保持重定向、跨站、大小及下游文章身份门禁。 |
| 8 文档识别 | AWS bootstrap判定在quality与Challenge识别间共享；render_required进入实际文档观察，FULL不再等待无关selector，保留expand及特殊recipe。 |
| 9 预算/取消 | 阶段timeout移入Page资源范围、在关闭前转成自身Timeout供一次抢救；外部CancelledError继续传播；取消固定15秒预扣，保留准确资源收拢及B90/Tmax180。 |
| 10 页面复用 | 现有合格BODY页最多min(4,身份并发)、600秒；实际保留回执驱动Worker/原生实例保活，避免public请求结束立即停止实例。按需创建，Profile不重建，不预热全身份。 |
| 11 HTML | Site父进程分类及验证放到有界8个默认I/O线程作业，site-read不承担HTML；计算实际完成后才归还资格。删除每失败尝试额外解析全文、写结构历史的路径。 |
| 12 Registry/维护 | Worker/Identity/Target/人工引用的异步旁路读取补齐；Retention直接删除过期成功事件，不再生成无消费者小时汇总；辅助写锁非阻塞、20ms busy、SQL进度保护、繁忙正常延期。测试数据候选读取移出Writer，删除前复核活动状态。 |
| 13 Site返回 | 技术事件用既有有界队列，100ms/128项合并；小型solver诊断后台执行；无拒绝状态不提交空的clear操作；相同能力证明短期复用，保留真实并发时间栅栏与认证/实例变化。 |
| 14 重试 | 普通无提示瞬态失败默认1秒；真实冷却/资源延期/有限能力等待保持；实际执行超时不再返回资源延期或免费回退实际轮数。 |
| 15 Reader | Google Reader实际遵守整个响应读取的阶段截止，默认20秒，保留明确4/14秒特例；没有用旧10秒截断已知18秒成功机会。 |
| 16 统计 | 可空初始task/claim及当前处理输入时钟，首次发布冻结处理时钟；Canonical合并相关联初始元组，旧历史未知不填0；CDC、Projector、API、前端类型/schema及标签同步。 |

B90/Tmax180不因重入、换路线、接管刷新。允许崩溃于首次计数落地前时重复一次获取，不增加精确轮次账本；token/revision与正式发布去重不放宽。已终结历史消息不因词表变更重判，不恢复capability_resume。

## 3. 实施时采用的轻量调整

- 不把所有成功辅助方法改造成新的统一状态协调器：保留有实际并发意义的健康时间戳事务，删除无意义的拒绝清除，能力证明同指纹/实例/认证下30秒内少写。两个合格证明样本达到要求后不每文章轮换历史hash。
- 不再在自然失败路径维护HTML结构形状表。已有ACCESS_RESULT、原因和受控日志保留诊断价值，省掉重复DOM及逐次历史写入；原形状诊断函数仍可供明确维护调查使用。
- schema升级用显式幂等命令，不依赖服务启动偷偷初始化。缺维护索引不暂停采集，暂不退Plan，按发布步骤补齐后重启生效。
- 空闲BODY Anchor保留600秒不代表独占物理页面额度：Manager页面槽已满或Managed进程槽无可退休实例时，实际收拢最老的空闲BODY Anchor后重新申请。只从闲置集合取出，借出的页面、列表Anchor及人工现场不进入候选；物理关闭成功才归还额度，不增加页面池或后台扫描。
- 旧测试存在基线漂移：一个旧 `_barrons_http` 私有入口已被当前 `barrons_listing.poll` 取代，删除该旧入口测试，现行多channel规则由native news capture测试覆盖；预算夹具补齐managed参数，并核验默认30秒/显式6秒。相邻拒绝隔离测试关闭夹具高级去重以只测试拒绝隔离，生产去重政策未改。上述失败均先在原基线复现。

## 4. 正确性与本地浏览器验证

完整定向组合：**170 passed、1 skipped**。跳过项是当前Windows账户不能创建符号链接的Supervisor测试，不是将业务失败记作通过。随后针对新增迁移/维护继续复验，结果及XML汇总见[开发验证证据](diagnostics/message-source-execution-efficiency-development-20261209.json)。

新增回归覆盖稳定Writer连接/rollback、活动Spool排除、索引查询计划、Reader完整响应截止、辅助锁让行、input_seen过期重接纳、首次/发布时钟及旧content_update不污染初始时钟、两个显式迁移的幂等性与不重置backfill、Newsfile参数条件更新。

收尾另测空闲BODY Anchor额度回收、借出页面/列表保护，以及Worker对已验证保留页的10分钟驻留。原只允许Newsfile保留的测试预期按本次批准的复用范围更新；没有保留页的公开身份仍正常退出。最后Site/资源组合 **58 passed、1 skipped**（同一符号链接权限），额外Managed进程压力用例 **1 passed**；与前面的重叠用例不累加。

真实本地Chromium fixture确认：正文已FULL时返回，document.readyState仍是loading，无关脚本尚未完成。全部请求由本地route应答，未访问源站，未使用生产Profile，浏览器已关闭。另验证AWS引导壳两个识别器一致，正常文章携带供应商脚本不被误判。

前端schema生成、TypeScript检查通过，17个测试文件共**83项通过**。Python编译和git diff空白检查通过。真实Linux/SG、线上Chrome成功率和10分钟驻留稳定性仍属于后续发布验收，不能用Windows夹具替代。

## 5. 隔离波峰性能

使用既有 `benchmark_source_latency.py`：40目标、600个合成规则、150ms假HTTP、2.5万条终结历史；真实SQLite、claim、Spool、分发与Stream，未访问网站、模型、Runtime或交易。以统一ready时刻释放波峰，排除创建40目标夹具的成本；25k历史也不计入FULL/发布分母。

生产基底160篇重复三组；最终候选160篇重复三组，并保存关键源码散列。320篇另有开发阶段扩大对照。测试在同一Windows主机顺序执行，不能外推为40个真实Ticker的站点容量或生产SLA。Read投影功能单独验证，不将本基准冒充真实UI投影负载。

| 160篇×40目标，三次中位数 | 生产基底 | 最终候选 |
|---|---:|---:|
| 领取P95 | 10.085s | 3.387s |
| 首次BODY完整墙钟P95 | 10.465s | 3.627s |
| 发现至Stream P95 | 10.624s | 6.693s |
| 波峰排空墙钟 | 11.188s | 6.891s |
| 进程CPU秒 | 25.062s | 11.156s |
| BODY→Stream P95 | 0.877s | 3.178s |

每组均160 FULL、160发布；实际假HTTP峰值从8–9提高到32。候选三次总排空为6.891s, 6.562s, 7.110s，关键BODY源码在三次之间及运行结束时保持同一散列。

320篇开发阶段对照：排空20.375→12.531秒，领取P95 18.889→5.824秒，总首发P95 19.737→12.203秒，FULL/发布均320；BODY→Stream P95 0.861→6.096秒。它用于扩大负载检查，不冒充最终提交的三次重复。

**需要正视的阶段取舍：** 更快的BODY向分发集中供给，BODY完成→Stream的波峰尾段反而增长；整个首发和波峰排空仍更快，CPU消耗也下降。没有以增加固定等待或降低BODY吞吐压好这个局部指标，也没有据此重做已验收的分发架构。发布后的自然波峰必须同时验收BODY→Stream、总首发及成功率，不能只引用领取下降。此处不宣称所有阶段都更快。

## 6. 生产切换入口与依赖（本轮未执行）

先在当前生产基底构建窄覆盖、核对并行变更与Owner，再使用批准的排空/恢复流程。不能直接拷贝完整工作树到生产。

1. **R1/时钟DDL**：Bus与BODY对应Writer排空，在候选环境执行 `python -m doxagent.message_bus_v2.execution_upgrade <bus-db>` 只读检查；确认窗口后带 `--apply` 添加6个可空列并刷新完整现有CDC集合。不清任务、不扫描历史回填、不重置checkpoint。部分完成失败可重复执行，旧版可忽略新增可空列。
2. **R2索引**：Collector Writer排空，执行 `python -m doxagent.message_bus_v2.collection_plane.maintenance_upgrade <acq-db>`；带 `--apply` 一次安装3个引用索引。保留Work/Inbox/游标/原统计窗口；命令前后不改变源码版本或扩大订阅。
3. **R3 Site/BODY**：先Site执行修复，再BODY阶段参数。Newsfile命令 `python -m doxagent.site_strategy.execution_upgrade <registry>` 默认只读；`--apply --expected-revision <实际版本>` 仅将预期15秒改为30秒，保留其他配置及enabled状态。30秒已应用则幂等返回，其他值拒绝覆盖。保留Profile及真实人工/Recovery现场。
4. **R4读取/前端**：生产者时钟与Projector映射先准备。新Web的可选字段schema必须先于API新增字段生效，避免旧Web的additionalProperties=false拒绝新字段；新Web可兼容旧API。随后API启用完整墙钟与处理时钟指标。无需Runtime材料协议切换。

回退按角色镜像与本次精确配置差异进行；不回滚业务数据库、不重放历史Stream、不丢Spool、不清在途claim。保留不再执行长扫描/归约的回退镜像，不把已知阻塞重新带回去。

Site候选必须一并包含本次 `content_enrichment/quality.py`，它与共享bootstrap识别器相互依赖，不能只覆盖site_strategy目录。文件清单及最终散列在验证证据中；报告和方案是执行依据，不代替各角色当时实际代码差异核对。

## 7. 发布后验收边界

本轮没有执行生产发布，因此以下项目尚不能宣称完成：真实跨源轮询时效、首次Chrome成功率、10分钟驻留后的PSS/Target稳定性、跨Site/Chrome异常恢复、自然普通HTTP波峰与真实BODY→Stream尾段、跨维护周期GC增长平衡。

后续按方案先短窗、再约2小时及至少两个自然波峰验收；B90/Tmax180、覆盖、特殊FULL/认证、去重、Canonical、摘要fallback及Runtime材料语义必须保持。不要将隔离160/320结果写成线上已改善，不以减少成功率或隐藏合法慢样本通过验收。

`changelog` 已追加代码变更及当前未发布状态。原始测试/基准留在 `D:/DoxAgentInvestigations/execution-efficiency-development-20261209/`，提交内仅收录无凭据摘要。

最终核对原工作树2241条tracked未提交状态与开发前逐项相同。完整改动在隔离工作树交付，未stash、清理、覆盖或合并用户root改动。

自建假数据基准目录及重复基底源码原拟验收后清理，自动审批拒绝了删除命令，故仍保留在上述隔离目录；没有改用其他工具绕过，也没有清理生产文件。
