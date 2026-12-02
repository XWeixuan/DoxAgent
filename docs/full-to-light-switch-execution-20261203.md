# 普通运行转轻量运行：生产执行结果

## 结果

2026-12-03（北京时间），原 11 个 FULL ticker 已逐个切换为 LIGHTWEIGHT；最终全局活动版本中 FULL 数量为 **0**。11 个控制操作均 SUCCEEDED，Control 均 RUNNING、analysis_allowed=true，Bus/Runtime 均已对对应激活版本写入真实 ACK。

各 ticker 均保留原 LIVE_TRADING、mode_effective_at、D1/Event Library/监测配置引用；逐次切换前后消息绑定哈希一致。没有重新研究初始化，没有重放旧决策，没有取消订单或重置持仓；Executor 与 Codex Worker 未因本次发布重启。

| Ticker | 最终激活版本 | 模式、运行状态、双 ACK、资产与交易配置 |
| --- | --- | --- |
| BE | `init-be-db81d5229f21461bb36f1bf610d28252-activation` | 通过 |
| CEG | `init-ceg-a4eb8e4ea4e94dada14ec6ca0469f388-activation` | 通过 |
| COHR | `init-cohr-4bdf7d6d1a4140598a6be0665bfd796d-activation` | 通过 |
| COIN | `init-coin-8b8afe81b34646919691aace811d21e7-activation` | 通过 |
| INTC | `init-intc-8801061cc099493b9313bc4466485702-activation` | 通过 |
| IONQ | `init-ionq-34b3198752804a6eb722b4d67e6f7d5a-activation` | 通过 |
| MU | `init-mu-771f3fc2faaa4ab48ae8e8dfb1a267a6-activation` | 通过 |
| NBIS | `init-nbis-3eb997065d144f2a9e01193c9da5c3bf-activation` | 通过 |
| ONDS | `init-onds-cac75cdc1a984202b633699da1e38c8e-activation` | 通过 |
| RKLB | `init-rklb-303e17dddac44457968a275dd62ae628-activation` | 通过 |
| SNOW | `init-snow-ca07e231aeb64f89ae7ac5906c080452-activation` | 通过 |

## 代码与部署

源代码提交 `3afa97b931f56065a708d0df128a9bfdc59a23e2` 已发布 origin/main。生产 Control、Initialization、Scheduler 三角色均已部署：

| 角色 | 镜像 |
| --- | --- |
| Control | `sha256:ffc6469b7efb8eca987e2249ced97a3a7faca27c29952c8c950fc7e6f272c295` |
| Initialization | `sha256:eabaef8aee220097252027b7cbe871302ff5a130295322a169d609cfb202b7d6` |
| Scheduler | `sha256:adcdf28e2104f295c50ea5815d839dc1a88e5d98359a144c34f20045badae5bf` |

Scheduler 最初协作式 idle 发布等待失败，保留原进程。随后通过其既有 SIGTERM 优雅关闭流程正常退出（exit 0），释放 WriterLock 后由原发布器部署；没有使用 SIGKILL。

最小必要改动保持原架构：

- 移除周末/CLOSED 日历硬限制，保留暂停、静止检查、CAS、幂等及真实 ACK。
- Runtime 短写事务覆盖切换操作/epoch 有效性、暂停状态、静止复查和激活提交，阻止静止检查与提交间的 Runtime 写入竞态。
- 自动维护恢复在写事务中检查 active_switch；普通模式原恢复行为不变。
- 显式退役的 HELD 维护不再误挡切换；未退役 HELD 仍然阻塞。
- 不改 W3 提示词，不新增模型可见能力字段，不新建 Runtime、Worker、资源池或迁移框架。

34 项切换、恢复及退役相关测试通过。完整轻量测试文件中原有 supplemental O2 NoneType 失败已用原 HEAD 测试复现，不能把该文件整套描述为全通过。本次实际完成的是模式切换和相应激活验证，不声称后续每个研究任务或交易结果必然成功。

## 用户批准的历史收尾

用户明确批准：停止旧 Policy 反馈义务并留审计；积压消息沿用既有准入/交易规则；终止失败 Case 对账为失败终态且不重放旧决策。

### Case 终态

- **216 FAILED**：最初发现的 200 个 PENDING_W3 + 后续发现的 15 个已失败原任务对应 Case + 1 个 ADJUDICATED 且 effect 已失败的 Case。均具有原始终止失败证据，并在确认不存在活动 effect 后对账；不制造 NO_TRADE 或成功结果。
- **7 COMPLETED**：3 个已真实归档，4 个已有真实 trade_decision、两阶段 COMMITTED 和全部 COMPLETED effect；只同步原真实结果。
- 原 payload/冻结 pin、决策、错误、历史执行记录均保留；原始快照另存生产审计目录。共 223 条 `mode_switch_case_reconciliation` 审计。
- BE/COHR/MU 的 27/7/43 个旧 CLOSED 子任务，父 Sweep 先前已有明确行政退役记录，子任务未拥有执行、未创建真实 Case；仅继承原退役并记 FAILED，原输入和父退役证据留存。没有将此规则套用到真实活动 Case。

### Worker 进程记录

对阻塞静止检查的历史进程记录，只根据认证 Worker 的实际 job/thread 状态处理：真实终态回执按原 job 身份与原请求核验后补回；原始旧字段默认值漂移时按真实持久请求校验原 SHA；无法校验原请求完整性时只做行政进程退役，绝不制造 SETTLED 或成功回执。

最终审计：55 条终态 Case 且线程已不活跃的所有权释放，135 条认证 Worker 查无 job 的历史请求退役，6 条真实终态且线程不活跃的旧进程退役。原请求、原 job 与处理依据保留；真实活动 job 继续等待正常收尾。该次终态线程所有权对账也涵盖其他 ticker 的已结束历史 Case，未终止任何活动线程。

### Policy 反馈

每 ticker 一条不可变退役审计水位，共 11 条；记录原 revision、control operation、时间、原因和原表 rowid 高水位。**原业务记录不删除、不写 PROCESSED、不伪造 O3 消费**。高水位以后的新 FULL 记录仍会阻止切换。

| Ticker | Trade 待反馈退役 | Coverage gap 待反馈退役 |
| --- | ---: | ---: |
| BE | 3 | 915 |
| CEG | 0 | 515 |
| COHR | 1 | 520 |
| COIN | 1 | 702 |
| INTC | 3 | 1766 |
| IONQ | 2 | 376 |
| MU | 6 | 1752 |
| NBIS | 1 | 1270 |
| ONDS | 0 | 216 |
| RKLB | 0 | 276 |
| SNOW | 0 | 472 |

合计 Trade 17、Coverage gap 8780、Badcase 0；Coverage 较最初勘察快照增加 54，来自切换前正常 FULL 在途收尾，以实际静止边界的审计水位为准。

## 执行边界和证据

每 ticker 顺序执行：FULL 在途业务完成 → 原 Control PAUSE → 静止复查 → 原 RESTART（REUSE_ACTIVE/LIGHTWEIGHT）→ 原激活 DAG/CAS → 双消费者 ACK → Control 恢复 RUNNING → 前后资产与配置校验。积压消息没有清空，mode_effective_at 未重置，继续沿原规则处理。订单/持仓管理不依赖这些分析暂停步骤，未对其做行政收尾。

生产原始审计目录：`/data/initialization/operator-recovery/full-to-light-20261203/`。包含每 ticker before/after、原控制操作、继承退役原始记录、Case 原快照及 `final-verification.json`。Runtime 的 `mode_switch_*` 审计 namespace 保留操作依据。

本地证据：

- `artifacts/mode-switch-execution-20261203.log`：11 次 VERIFIED 和 ALL_COMPLETED。
- `artifacts/mode-switch-final-verification-20261203.json`：最终全局 FULL=0、逐 ticker ACK/运行状态/引用校验及 Policy 水位。
- `artifacts/mode-switch-release-final-20261203.log`、`artifacts/mode-switch-scheduler-graceful-20261203.log`：实际部署和正常退出证据。
- `artifacts/mode-switch-publish-tests-20261203.log` 及 `mode-switch-guard-final-20261203.log`：针对性测试证据。
- `artifacts/mode-switch-operator-20261203.py`、`mode-switch-reconcile-20261203.py`、`mode-switch-reconcile-extra-20261203.py`、`mode-switch-worker-reconcile-20261203.py`：本轮操作实现。它们不是常驻任务、没有注册自动轮询。

本报告替代先前“200 个历史 Case 待决策/Scheduler 尚未部署”的执行进展；前置勘察保留为时间点记录。
