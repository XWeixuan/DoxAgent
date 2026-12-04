# W3 持久 Fork 缓存共享生产发布回执

日期：2026-12-04。本文时间使用北京时间（UTC+8）。

## 发布与迁移

- 仅发布 Worker、Scheduler，基于各自已接受镜像叠加 W3 六个模块的窄补丁；没有覆盖其他角色发布、W1/W4 配置或业务提示词。Native/SDK 保持 0.172.0，使用已验证的新 Native 配对产物。
- 正式 Owner 进行了候选构建、源码 SHA 与 Native 能力/SHA 校验、私有回退配置备份及推广。最初两次空闲门闩因在途 Job 拒绝切换，生产继续服务；随后沿用现有 SIGTERM/close 优雅排空，约 1.2 秒正常退出，没有 SIGKILL 或取消模型 Job。
- 08:08 完成主发布。新公共 Root `01a23e61-4df1-7913-93cf-8b4295796c97`，实际模型 Sol High；08:17 完成仅 Worker 库存空身份修正。08:20 核实 Sol READY 达到 6，随后开始完整观察窗口。
- 迁移由现有启动与补池流程完成：旧未领取槽退役，旧 Root、已绑定 Case 及原生历史保留；新槽指向 Sol Root。没有批量改写旧 Session、补造历史或增加每槽模型预热。
- 生产预检修正了退役库存计量：12 条历史未领取退役记录不能永久占配额；迁移中还排除了 4 条无 Thread ID 失败记录与未绑定 SDK 空值的误匹配。仍存活进程或未结束准备任务继续占配额，未放宽真实资源上限。

|角色|发布前镜像|当前镜像|应用代码依据|
|---|---|---|---|
|Worker|`b9cc2a7fc207`|`5c191f4e9dae`|主发布 `41cc6d0d4` + 库存修正 `333a52404`|
|Scheduler|`6bc462ae5a8a`|`699e18669461`|`41cc6d0d4`；角色原有独立变更保留|

两角色 `DOXAGENT_W3_READY_SOL=6` 已写入正式 Compose/发布台账。Trade 冻结配置、Fast/Standard 路由、Luna Max Operations 以及交易提交与 ACK 路径保持原行为。

## 已验证证据

- 最终应用回归 181 passed，另有针对空身份退役场景的 16 项库存/生命周期检查通过。Native 本身沿用先前 9 项最终二进制检查与 11 个 OAuth 隔离 Turn 的验收，没有重新编译或升级 SDK。
- 线上 6 个 READY 原生 canonical 头已逐个核验：业务 Session 各自独立，`cache_affinity_session_id` 均为同一个 Sol Root，历史模式均为 Paginated。不是仅以 SDK 返回 ID 或 Fork 关系推断。
- 新 Root 初始化仅 1 个 Turn、2 次模型请求；Input 25,259，Cached 12,416，Uncached 12,843，Output 71，Reasoning 31。第二次请求 Cached 为 12,416。库存补充没有新建额外模型 Turn，Worker 窄修正后也没有再次初始化 Root。
- 逐响应 Usage 已进入现有 attempt audit；沿用原有精确累加，Cached/Reasoning 为子集，不反推 Credits。

## 15 分钟观察

窗口：**08:21:23–08:36:26，903 秒，29 次快照**。用户明确允许在自然样本稀疏时，按 15 分钟线上健康、原生锚点及既有 OAuth 隔离验收标准合入，同时保留生产缓存收益未验证的结论。

连续轻量快照读取 Worker 已索引 Job、指定 Thread canonical 头、指定 Case 阶段与紧凑 audit 文件，并采集两个角色资源状态；没有扫描全部 rollout、注入 Case 或新增模型调用。

29 次快照全部 Dispatcher 健康、Sol READY 为 6，无新失败、取消、积压 settlement、OOM 或进程重启。窗口出现 **1 个 RKLB Case**：Sol High Trade 与 Luna Max Operations 均成功、阶段均 COMMITTED、attempt=0，沿用同一子 Thread，业务结果为 NO_TRADE。没有实际下单样本，不能据此宣称覆盖了 broker 交易幂等性。

|阶段|请求档位|模型请求数|Input|Cached|Uncached|Output|Reasoning|
|---|---|---:|---:|---:|---:|---:|---:|
|Trade / Sol High|Standard|1|21,803|0|21,803|295|26|
|Operations / Luna Max|Standard|1|32,203|0|32,203|1,046|924|

两阶段逐响应计数完整，均与原生汇总一致；SDK 可见摘要文件已保留。Trade 启动 30.422ms、模型 SDK 时长 8.214s；Operations 启动 27.3ms、模型 SDK 时长 19.778s。样本仅 1 个，不能给出可靠 P90/P95。

真实 Case 的业务 Session 为 `01a23e6a-6d27-7401-9c5d-9804746faaf8`，两个阶段的持久缓存锚点均为 Sol Root `01a23e61-4df1-7913-93cf-8b4295796c97`。库存消费后补回 6，Root 没有重建或新增初始化 Turn。

**本窗口没有确认生产 Token 节约。** 首次 Trade Cached=0，没有后续模型请求或第二个 Case 可验证跨 Case 自然复用；不把 Root 的 Turn 内命中混入首次命中率。0 命中的具体原因尚未单变量归因，不能直接归为 TTL 过期或缓存路由失效。Fast 自然样本为 0；最终 served tier 仍无可用返回字段。隔离实验的 +4,096 Cached Tokens 不能当作本窗口的生产节约量。

资源采样：Worker 内存约 1,326–1,588MiB、CPU 1.23%–77.75%；Scheduler 约 237–717MiB、CPU 105.16%–187.46%。均在既有角色限额内，无新增常驻服务。发布前单点 Worker 约 1.82GiB、Scheduler 约 1.77GiB，但工作负载与缓存冷热不同，不能由此推导严格 RSS 增量或稳态 CPU 改善；本窗口不作为完整资源性能基准。

结论：迁移与线上健康验收通过，真实双阶段路径及审计留存通过；生产跨 Case 缓存收益仍待更多自然样本，按用户确认的验收标准推进 main 合入。

## 回退与证据路径

正式发布目录 `/var/lib/doxagent/releases/w3-cache-41cc6d0d4598/` 及库存修正目录 `dynamic-ownership-333a52404cd4/` 留存原镜像与私有配置。回退须走同一 Owner，保留已绑定业务身份；不批量修改 rollout。

脱敏发布收据、库存与原生锚点证明、观察快照和最终回归日志位于 `artifacts/audits/w3_cache_release_20261204/`；含认证环境的 manifest/private 配置只保存在生产正式目录，不入 Git。
