> 历史审计快照（2026-12-21 19:39），以下“未合入”等状态是收尾前结论。本次收尾和纳入范围见[最终收尾记录](surface-temporary-maintenance-closeout-20261221.md)。原始对话、完整源码快照及私有运维材料未入库。

# Surface 临时维护环境结束使用审计

日期：2026-12-21，北京时间。主要检查窗口约为 19:16–19:39；本报告随后整理。

**结论：不能认定本机开发成果已全部进入 origin/main，也不能仅重新 clone origin/main 就清理本机。** 已确认至少三组本次临时使用期间的有效成果仍未进入主线，另有迁入前已有的 W3 回测开发、W3 提醒配置化实现，以及本地报告、生产源码快照与验收资料需要保留。运行层面也有明确未修缺陷和未完成验收。

本轮完成的是检查、交接清单和证据整理。没有合并/推送任何开发分支，没有修改业务代码、生产配置或业务数据库，没有重启服务、重放消息、调用模型、提交交易或调用 WhatIf。Git fetch 更新了远端跟踪引用；审计文件全部写在本报告所在的 Documents 目录，没有加入项目工作树。

## 1. 范围与判断方法

### 仓库范围

- 主仓库：`C:/Users/谢炜玄/Desktop/DoxAgent`。
- 全部 6 个注册工作树、120 个本地分支、全部 origin 远端跟踪引用、1 个 stash。
- 比较提交祖先关系、git cherry、文件树、源码内容和换行；核对 42 个不在主线祖先集合中的本地分支提交，并另查 9 个仅由本次使用期间 reflog 保留的提交。
- 不依赖 git status 单一结果：对各工作树实际存在的全部跟踪文件计算 Git 内容指纹，对指纹差异再与原 blob 比较，排除仓库既有 CRLF/clean filter 差异。
- 列出全部 1,683 个主目录未跟踪文件，并核对各工作树被忽略的业务证据、脚本和生产源码快照。未将 node_modules、虚拟环境和编译缓存纳入有价值开发成果。
- 与 12 月 11 日迁移验收的 `state.json` 逐路径比较既有删除、skip-worktree、未提交修改和文件哈希。

### 对话与任务范围

- 覆盖本机任务数据库中的 20 个既有任务线程；另外检查长执行模块会话的 2 个续接记录。
- 读取当前会话之外的 19 个现存 JSONL 片段，以及结构化历史消息和回合状态。12 月 10 日磁盘扫描、12 月 11 日恢复迁移和记忆测试的旧 JSONL 已不在 sessions 目录，但它们的结构化历史仍在，已补读。
- 同时检查已归档会话，避免漏掉中断后归档的请求。
- 回合状态共 83 条：72 completed、10 interrupted、1 inProgress。它们是应用元数据，**不是事项完成证明**。例如消息源会话在更新中断后已有最终报告，但旧回合仍显示 inProgress；不能据此断言它还在执行。
- 本机 Codex automations、automation_runs、local_heartbeat_runs 表均为空；本机 automations 目录无定义，Windows 计划任务中也未查到名称含 Dox/Codex/Surface 的任务。O2 定时验收在历史会话中已明确完成并删除。

### 生产补验范围

通过现有连接器读取 KPI 和全部来源目录；通过 SSH 只读检查实际运行容器的选定源码、有限日志，以及 5 个历史人工结算组。没有扩大为全生产性能压测或全部 Case 重审。

生产目录完整翻页 10 页，返回 183 个来源条目。运行状态是动态快照，不代表长期成功率。KPI 自带 STALE/PARTIAL/HEALTH_UNKNOWN 等覆盖标记，保留这些限制；投影水位追平也不等于所有历史记录完整。

## 2. 本地与 origin/main 的实际关系

最终拉取与核对时间：**19:39:17**。

| 项目 | 结果 |
|---|---|
| 本机 main / HEAD | `2d8ab02da8b58830973c69bef67da3a21fa1e59c` |
| 已拉取的 origin/main | `54b87a0e5bf6a22da7fde6321dad6e44a64f5f14` |
| 本机 main 相对远端 | ahead 0，behind 21 |
| 本地分支 | 120 个；100 个分支 tip 已是主线祖先，20 个 tip 不是 |
| 不在主线祖先集合中的分支提交 | 去重后 42 个；含重写前提交、历史备份和真实独有内容，不能全算遗漏 |
| 仅 reflog 保留的本期提交 | 9 个；均能对应到后续版本，见下文 |
| 主工作树 git status | 13 项 M、2,233 项 D、1,683 项未跟踪 |
| 实际有内容差异的已跟踪文件 | 12 个；另 1 个 M 与提交原文完全相同 |
| skip-worktree | 6,208 个，具体路径与迁移基线完全相同，全部没有本地实体文件 |
| 2,233 项删除 | 具体路径与迁移基线完全相同，没有本次新增删除 |
| stash | 1 个，仅保存 changelog 差异，无另一套隐藏业务源码 |

检查期间远端从 `a8355239` 继续推进到 `54b87a0e`，新增的 3 个提交涉及 Collector 镜像整理、DTCC 路由和 IBKR 新闻 socket 等待。已核对它们的文件范围，不包含本报告确认的三个本期主线缺口。之后远端仍可能继续推进，本报告以以上固定版本为准。

### 六个工作树

| 工作树 | 分支 / tip | 未提交实质改动 | 结论 |
|---|---|---:|---|
| Desktop/DoxAgent | main / `2d8ab02d` | 12 个跟踪文件及 1,683 个未跟踪文件 | 需要保留和分组处理 |
| execution-critical/DoxAgent | codex/execution-critical-20261217 / `2d8ab02d` | 0 | 执行代码已主线化 |
| global-source-repair/DoxAgent | codex/global-source-repair-20261218 / `56f513e7` | 0 | 已提交成果仍未主线化；另有 243 个被忽略证据文件 |
| overview-et02/DoxAgent | codex/overview-et02-20261217 / `0ed4c433` | 0 | 夜盘修复仍未主线化 |
| quote-recovery/DoxAgent | codex/short-margin-20261216 / `fef4397b` | 0 | 行情恢复、早期延时和降额代码已主线化 |
| w1-luna-primary/DoxAgent | codex/w1-luna-primary-20261215 / `ced636b2` | 0 | 与主线 `4b9d7a79` 整棵树完全一致 |

各附属工作树中个别 Git 指纹差异实际是原始 blob 与文件完全相同的 CRLF/filter 情况，未计为开发改动。global-source-repair 中另有一个超长的旧 dev_plan 路径未落地，工作树仍为干净；它不是一份只存在本机的新源码。

## 3. 确认尚未进入主线的有效成果

### S1. Overview 夜盘统计窗口修复：应优先补齐主线

- 分支：`codex/overview-et02-20261217`。
- 提交：`e7438ddf`（修复）、`0ed4c433`（生产验收记录）。
- 开发时间：12 月 17 日 10:47–10:51。
- 内容：市场交易日期在夜盘提前切换，而统计仍按美东 02:00 分桶；修复工作日夜盘读取未来空桶的问题，保留周末与夏令时口径。
- 文件：`src/doxagent/v2_read/calendar.py`、`scripts/ops/dashboard_read_release.py`、两个日历测试、报告与 changelog。
- **主线现状**：`origin/main` 的 calendar.py 仍缺少 `now < boundary(day)` 对应的夜盘选桶分支；12 月 21 日前端默认筛选修改没有代替这个 API 修复。
- **生产现状**：本轮读取实际 API calendar.py，确认仍包含该修复。历史验收为 39 项定向回归通过，真实接口恢复 1,494 条消息、1 次交易触发和约 $3.50 费用。
- **保存现状**：主目录还有同内容的未提交副本与未跟踪测试/报告；该分支 tip 不可由任何已获取的 origin 引用到达。
- 风险：仅 clone 主线会丢失该修复的本地分支和交付上下文；按主线重建 API 也有回退风险。

证据：[工作树核对](evidence/surface-temporary-maintenance-audit-20261221/worktree-verified-summary.json)、生产源码快照（完整私有审计资料，未入库）、[原调查报告](overview-overnight-empty-investigation-20261217.md)。

### S2. 四个新 ticker 的 Massive 召回口径纠正：应保留用户最终决定

- 提交：`87f04928`；分支 `codex/preserved-main-87f04928` 与 `codex/unpublished-main-87f04928` 都指向它。
- 开发时间：12 月 17 日 02:43。
- 用户最终要求：摘要单独命中也召回；恢复原 8 个 ticker 的既有规则；ANNX、ORKA、MNOV、BIOA 接受公司名称、简称及独立大写代码，不强制 `$`/交易所前缀。
- **主线现状**：仍是之前被用户纠正的严格脚本——重写全部 12 个 ticker，并显式只匹配 title/body。补丁、对应测试与更新后的说明均未进入 main。
- **历史生产结果**：最终会话确认原 8 个规则恢复，新 4 个调整完成，48 条 newswire 绑定开启，58 项专项测试通过。
- **保存现状**：此提交已能从 `origin/codex/execution-critical-20261217` 到达，因而不是只剩本机一份；但这不等于已进入 origin/main。
- **未入主线的背景**：最初 GitHub 连接故障阻断同步；随后执行关键路径发布为遵守当时“其他改动暂不合入”的范围限制，明确将它独立保留。这是有记录的隔离决定，不应描述成无原因遗忘。
- 风险：未来重跑主线旧配置脚本会再次收窄召回并重写原 8 个 ticker。应整合最终口径和测试，再核对当前生产 revision；不应直接再次执行旧脚本。

本轮没有重新写生产监测词，也没有以来源成功数代替规则逐项验证。当前配置是否后来被其他设备改动，应在实际整合时再读 owning source。

证据：分支比较（完整私有审计资料，未入库）、原会话摘录（完整私有审计资料，未入库）。

### S3. 12 月 18 日全局消息源修复：生产已部署，开发材料未主线化

- 分支：`codex/global-source-repair-20261218`，tip `56f513e7`，5 个独有提交。
- 内容：公司 IR 路由与 LEU Q4 入口、SEC Latest 严格空尾页识别、OCC 新 Newsroom、The Block GET、Ledger/AT&T 路由、Verizon 动态构建块发现、Calcalist 冷上下文恢复，以及配置、回归与验收。
- 重要结构：这一轮采用**生产当前底座的窄覆盖补丁**，修复源码主要存在 `deploy/global-source-repair-20261218/*patches.json`，而非直接覆盖旧 checkout 的 src。只看 src 的 git diff 会漏掉它。
- **主线现状**：该部署目录、脚本、报告和证据均未进入 main；逐替换核对显示，fintech_sources、fintech_parsers、space_sources、space_verizon、defense_sources 的对应旧片段仍在主线，修复后的主要片段不在。生产 SEC Latest 模块 `sec_edgar/latest.py` 在主线中甚至没有对应文件，表明还有生产底座演进需要保留。
- **当前运行佐证**：公司 IR 37/37、SEC 公司 37/37、SEC Latest 35/35、SDxCentral 5/5、Calcalist 1/1 成功；只能证明此次目录快照成功，不能代替长周期验收。
- **保存现状**：tip 不可由已获取的 origin 引用到达；工作树之外还有 243 个忽略文件，包括当时生产 baseline 源码和详细验收。
- **历史范围**：该会话没有收到额外的 main 合并/推送要求，报告明确写了“未同步 origin/main”；不是已承诺同步却无故中止。
- 风险：直接合入旧源码整文件会覆盖生产独有 SEC 等演进；只合入补丁目录又不能使主线 src 自动具备这些能力。应先把生产底座与主线逐模块收敛，再移植有效修复及测试。

Investing HTTP 试验、专用 pacing 等最后已经撤回，不能把中间试验提交当最终应该补发的功能。必须以 tip 的最终补丁与报告为准。

证据：[替换片段与主线对照](evidence/surface-temporary-maintenance-audit-20261221/source-repair-vs-main.json)、[完整原报告](global-message-source-repair-20261218.md)。

### S4. 迁入前已有的 W3 回测开发：确有代码价值，仍未完成主线交付

5 个跟踪文件的修改与 12 月 11 日迁移快照逐字节相同，不是这次临时维护新改出来的，但它们仍然没有进入当前 main：

`src/doxagent/w3_backtest/{__main__,cli,context,decision_runner,runner}.py`。

相关未跟踪新增包括：

- `aligned.py`、`output_schema_v2.py`、`output_schema_extra.py`。
- 对应 3 个回测测试。
- 8 个 DeepSeek/IVA/press-release 分析或运行脚本。
- `deploy/codex-patches/w3-replay-clock-0.172.0.patch`。
- 相应数据集、prompt_search、回测结果、准备脚本和研究说明。

这些包含对齐生产冻结画像、LIGHTWEIGHT 输入、replay clock、schema 试验和环境约束的实质开发。`codex/local-work-before-sync-20261206` 保存了更早的一部分，但**不能据此认定所有当前文件都有相同备份**。例如后来新增的 schema 试验也要单独保存。

这套实现依赖 Native/SDK 0.172.0 配对及二进制 manifest；部分代码通过进程内替换接口进行离线试验。它应作为独立回测成果审查和提交，不应混入生产执行修复，也不应在迁出时丢弃。此次没有启动模型回测或认定它已经适配当前生产所有变化。

另有未跟踪 `deploy/ibgateway-single-instance.py`，是 Linux Gateway 单实例启动保护工具，当前 main 没有，应作为运维资料保留；它不是 Windows 常驻任务，也没有证据显示需要在本机执行。

### S5. 更早的 W3 提醒配置化：主线确实缺少这项能力

- 分支 `codex/w3-reminder-config`，提交 `7a89e24a`，11 月 25 日。
- 开发内容：提醒阈值/文案可配置、参数容错、Turn 不可变快照和配套 Native patch/测试。
- 当前主线没有 `DOXAGENT_W3_REMINDER_THRESHOLDS_SECONDS`、`DOXAGENT_W3_REMINDER_MESSAGES` 及对应 Settings 字段；现有固定时间提醒不能被视为该配置能力已完成主线化。
- 分支不在 origin/main 中，也没有已获取的 origin 引用包含该 tip。
- 这早于本次临时使用，应列为历史独有开发成果，而非本期新漏提交。其 Native patch 面向 0.159.3；和当前 Native/SDK 的兼容性未重新验证，不宜直接 cherry-pick 后发布。

## 4. 没有遗漏的主要开发，与容易误报的分支

| 项目 | 可复核的主线结论 |
|---|---|
| LIVE 行情恢复 + 12 月 13 日 SQLite/订阅精简 | `bc1be57e` 与主线 `595de68c` 整棵文件树相同；原分支提交号不同不能当遗漏 |
| W1 Luna 首选、Haiku 备用 | `ced636b2` 与主线 `4b9d7a79` 整棵树相同 |
| 执行关键路径最终优化 | 原 `dc019d2b` 与主线 `2d8ab02d` 只差 changelog 和上述 S2 的三个文件；执行模块内容一致 |
| 第二轮执行延时优化 | `5fa70259` 已在主线历史中 |
| SHORT 高保证金降额 | `fef4397b` 已在主线历史中，原 WhatIf 复用/冻结预算实现已提交 |
| O2 阶段复用及减少 I/O | 主线 `5d361825`；后续并发 8 为 `981fd2dd` |
| Fast Lane 25 秒截止、异常隔离、CLOSED 归档修复 | `592798c6` 已在主线；原始 reflog 提交 `dd2dc746` 与它整棵树一致 |
| 四个 Massive newswire 来源白名单 | 主线 `ce368fd0`；修订前 reflog `74896d78` 与它整棵树一致 |
| 人工退出定价、账户 ticker quota | main 有后续正式提交 `d6c2a6b7`、`f21f2435` 与实际功能入口；不应回放旧分支整包 |
| 历史 Runtime visibility 单调性 | 当前 maintenance.py 仍有 max(当前日、已有 visibility、base metadata) 的处理；旧 rescue 提交不是新缺口 |

9 个仅 reflog 保留的本期提交分别属于 Fast Lane、Luna、行情恢复文档、关键路径 rebase。已逐一比较对应后续版本，差异为空、changelog/证据修订，或已发布的 O2 基线变化；未发现另一组独立丢失的本期业务修复。详见 reflog 对应关系（完整私有审计资料，未入库）。

其余较老分支中仍有研究/操作材料未进主线，例如 W4 三轮 xhigh 离线评估、Luna 并行恢复工具、磁盘清理证据和 7 月服务器快照。它们应随 Git 历史归档；不能把旧评估分支说明里的“未上线”直接套到已迭代多次的当前生产，也不能把这些旧快照全部合回 main。对每个非主线分支的路径清单已保存于 历史分支文件清单（完整私有审计资料，未入库）。

## 5. 主目录的未提交文件和资料

### 12 个真实修改

| 类别 | 文件 / 数量 | 处理判断 |
|---|---|---|
| W3 回测 | 上述 5 个 Python 文件 | 独立开发成果，迁入前已有，需保留 |
| Overview | calendar.py、dashboard_read_release.py、test_sunday_read_windows.py，共 3 个 | 与 S1 同组，主目录副本未提交 |
| 计划文档 | 23h sweep、Fast Lane 执行计划、消息源失败计划，共 3 个 | 部分是旧状态文字或移除已发布说明；需要与最终报告校对，不宜无选择提交 |
| changelog | 1 个 | 含本期留痕，也夹有历史重复内容，需整理 |

`docs/message-source-execution-efficiency-optimization-plan-20261209.md` 虽在 status 中显示 M，本轮与 HEAD 及 origin/main 均逐字节相同，无待保留内容差异。

changelog 当前约 2.38 MB，主线约 1.20 MB；按行多重集比较有 3,983 个额外行副本，但其中相对远端仅 66 个不同的新行。**不能把近 4,000 行全部当新开发记录直接提交。** stash 也只保存同类 changelog 差异，没有另一套遗漏源码。

### 1,683 个未跟踪文件

- 合计约 50.29 MB；635 个路径在迁移基线就已是未跟踪文件，1,048 个是之后出现的路径。
- 本期新增主要是 29 份顶层 Markdown 报告、1 个 Overview 新测试，以及 1,018 个证据文件。
- 所有 1,683 个路径都不在 origin/main 的对应路径中；162 个文件的内容 blob 在主线其他位置出现过，不能把它们全算独有源码。
- 分类：docs 1,258、eval 402、scripts 8、dev_plan 6、tests 4、src 3、deploy 2。
- 大项为 `docs/evidence/release-omissions-audit-20261217`，919 个文件、约 33.92 MB，包含实际生产源码对照，不能只保留报告而丢掉其依据。

### 被忽略、Git 不会带走的材料

本轮限定业务目录排除缓存后的候选共 318 个：主目录 63、global-source-repair 243、quote-recovery 6、w1-luna-primary 6。约 22.90 MB。

主目录 `.tmp` 中有 26 个脚本和人工结算/行情证据；全局消息源工作树有生产 baseline 源码。**“git status 干净”不代表这些材料已同步。** 原始证据可能含账户、环境或会话信息，应私有迁移，不能为了“同步完整”批量推入 GitHub。人工结算的一次性写入脚本不得重新执行。

所有候选路径均在 本地文件逐项清单 CSV（完整私有审计资料，未入库）；它是审查/迁出清单，不是批量提交清单。

## 6. 确认仍未处理完的运行问题

以下优先级表示后续处理顺序，不表示本轮已获授权直接修复和发布。很多原会话只要求调查/评估，当时停止在报告阶段符合原授权；但这些技术问题仍需进入交接清单。

### R1. BODY 续租接口不兼容：优先修复，当前仍可复现

- 原发现：12 月 17 日发布遗漏业务复评。BODY 调用 `renew(..., fetch_round=...)`，生产实际方法不接受该参数。历史 24 小时日志有 78 条匹配错误行；不是 78 个独立任务。
- 本轮重新读取实际 Bus/BODY 源码，两者的签名仍为 `renew(self, key, token, *, execution_spent_ms=None, budget_checkpoint=None)`。
- 实际调用方 `content_enrichment/service.py:225` 的 `_renew()` 仍传入 fetch_round。
- 本轮只在本地对读取到的签名做参数绑定，无数据库/生产方法执行，稳定得到 `got an unexpected keyword argument 'fetch_round'`。
- 影响：超过首次 20 秒续租点的 live_article 长任务可能因基础设施异常中断，租约、预算和轮次无法按合同持续记账。
- 必要修复范围：恢复接口与 SQL 记账合同，核对 token、预算单调性、抓取轮次、延期及崩溃接管；不能只加一个不使用的参数。
- 当前 BODY 容器在本轮检查前不久刚启动，其可见日志没有这条错误，**不构成缺陷已修复的证据**。

证据：[纯签名复现](evidence/surface-temporary-maintenance-audit-20261221/renew-contract-proof.json)、当前调用方和方法（完整私有审计资料，未入库）、[原业务复评](release-omissions-business-review-20261217.md)。

### R2. Bus/BODY 并发发布保护缺失：优先恢复，不能整文件覆盖

- 旧报告 M1：准备时读取 raw JSON，提交时只比较四个标识/版本列，Runtime 单独更新 JSON 时可能被旧 prepared 结果覆盖；最终规范化匹配后的快照保护也缺少。
- 本轮实际运行源码仍有 `known_head = tuple(head[:4])`，没有把 data_json 纳入该保护；两个角色相同。
- 旧业务复评已用生产快照和隔离业务夹具复现过期准备结果被接受；最小保护补丁通过 24 项回归。那是历史隔离证明，不是本轮重做，也不证明线上已实际丢失证据。
- 该项曾有明确历史上线哈希，后来当前执行源码未保留；不能再概括为“从未发布”。
- 同时缺失的 M2 子项还包括 batch claim、批次 binding 复用、prepare 的只读 scope、拒绝审计入原事务和部分阶段记账。性能优化应按依赖拆分，优先接口与一致性，再评估收益。
- 当前生产有主线没有的 SEC latest、缓存、pacing 和分发逻辑。直接用 main 的整个 live_repository.py 覆盖生产会回退它们。
- 与 CAS 退避要配套核对：历史生产旧实现可能将 50ms 正常竞争延期放大到 5 秒；不能为了保护一致性而忽视时效，也不能去掉保护来规避竞争。

证据：当前实际源码（完整私有审计资料，未入库）、[历史上线与负向影响评估](release-omissions-business-review-20261217.md)。

### R3. BE Case 的 prepared capsule 交接/回收竞态：只调查，未修复

- 原 Case：`case_ab6f6af0c686415398739840ef7ce36e`，12 月 14 日，W3 发模型命令前失败，无交易决定。
- 直接异常为 `CAPSULE_CLEANUP_QUARANTINED`，被改写为“清理失败/恢复耗尽”，实际恢复次数为 0。
- 原调查最支持准备交接与压力回收的竞态，隔离实验已证明可达；具体事故协程交错和内存阈值仍未完全证明。
- 本轮读取当前生产 `_prepare()`，仍在异步发布/交接前将 capsule 标为 idle；`_handoff_private()` 仍仅修改 ready_slot/handoff_until，没有恢复已被回收选中的 owner。`_reserve()` 仍会拒绝 busy/cleanup owner。
- 12 月 15 日 O2 修复保护了 O2 阶段复用，不能据此认定同一份 Worker 中所有 W3 交接竞态都已解决。当前 main 的 w3_ready.py 最后相关提交仍早于此次事故。
- 后续应收敛交接与回收的原子边界，区分“正在关闭”与“清理失败”，并以未发送模型命令、旧 owner 已退出为恢复边界。不能盲重跑历史 Case。

证据：当前函数摘录（完整私有审计资料，未入库）、[原调查](runtime-be-case-failure-investigation-20261214.md)。

### R4. W3 housekeeping / 历史线程清理：后续仍有问题线索

- 12 月 16 日执行发布验收曾出现 174 次历史线程状态/删除请求失败，随后短窗口未再出现；12 月 17 日 20 分钟观察又记录 236 条 housekeeping `failed=True`。当时已明确作为既有异常保留，未修改。
- 本轮实际 Scheduler 日志样本仍有 252 条 `w3_housekeeping ... more=True failed=True`；Worker 有重复 ASGI 异常，终端异常为 `InvalidRequestError: thread not loaded`。
- 不能把每条 failed=True 都算一次新的业务失败：cycle_failed 可跨批次继承，旧报告也发现游标仍前进、ACK/release 无积压。
- 也不能把进程 healthy 视为该项已解决。应核对 legacy scan、已不存在线程的幂等删除/查询、游标推进与新错误归因，减少无效清理请求和日志噪声。
- 本轮日志为限定 24 小时并截尾的样本；未建立所有异常的完整关联链，不宣称它就是用户前端 Failed to fetch 的根因。

### R5. “前端频繁 Failed to fetch”请求：确认存在未交付会话

- 线程 `01a279ed-a881-7360-98b0-eb3d54d28653`，12 月 15 日 21:39，已归档。
- 用户要求排查并做轻量优化；仅有“先检查请求链路”的 commentary，无最终调查、补丁、测试或交付报告；对应回合 interrupted。
- 后续 API 日历修复解决的是空统计桶，O2 优化解决的是资源压力；没有证据能把它们等同于该前端请求已完成。
- 本轮前端/API 容器在线只能证明进程现状。一次 BE 七交易日 FAILURE 列表连接器查询也出现 QUERY_TIMEOUT，但连接器超时与浏览器 Failed to fetch 不能直接认定同因。
- 应将该请求作为真正未交付事项移交，从具体失败请求、浏览器网络错误、API/代理耗时与资源压力恢复路径重新定位，继续保持小范围修改。

### R6. 人工关闭后原始 EXIT 状态与汇总不一致：当前仍存在

- 原因：lot 重建等路径对已有退出锁写回 FAILED；exit_guard.summary 在人工关闭、零份额且无未决订单时显示 DONE。
- 本轮对 5 个历史组重新读生产数据，全部 group_state=CLOSED，全部退出份额为 0，全部人工关闭锁保留，未决订单数为 0。
- 其中 LAES 对冲 EXIT、ORKA 原 LONG EXIT、ORKA 后续 SHORT 的对冲 EXIT 原始状态仍为 FAILED。ANNX、ONDS 两组的退出任务原始状态均为 DONE。
- 这是实际仍存在的状态一致性问题，**不是旧退出任务又下单的证据**。不应再次结算或删除永久锁，应做兼容现有退出保护的最小展示/状态修复。

证据：[5 组当前数据](evidence/surface-temporary-maintenance-audit-20261221/manual-close-current-check.json)。

### R7. DeepSeek 第二分支与 Baseten fallback：仍需单独闭环

- 12 月 15 日 KOD/ABSI 自然样本：Sol 分支约 9.3 秒完成决策，两案 DeepSeek 均被 OpenRouter 402 拒绝，错误涉及 131,072 token 请求上限和可负担额度。失败隔离有效，但不能把它称为双分支自然验收通过。
- 后续没有找到明确的输出上限修复及 DeepSeek 自然成功的交付记录。当前余额读数为正也不能单独证明请求额度合同正确；本轮限定日志中未匹配新的信用额度错误，也不能据此宣布根治。
- 用户曾要求 OpenRouter 第一顺位、Baseten 第二顺位。最终只交付了 OpenRouter 原架构；Baseten 官方接口在当时合成测试中不满足 Web Search 要求，第二顺位未启用。
- 当时助手提出“第二顺位禁用 Web Search”的降级方案，之后没有用户批准该降级的记录。应保留为尚未完成的目标/兼容性决定，不应擅自补一个无搜索 fallback。
- 本轮没有重新测试供应商当前接口能力或调用真实 SDK。Baseten 能力是否已有变化，需要实际接手时重新验证，不能将旧测试永久当作供应商现状。

## 7. 已开发发布、但真实验收仍有缺口的项目

### A1. 执行关键路径的自然端到端效果

`2d8ab02d` 的代码和发布完成，历史 Linux 回归 217 通过，候选镜像 66 通过；100 个隔离模拟样本 P50 50.6ms、P95 82.2ms。**这些不能证明真实意图至 Gateway 发单已达目标。**

12 月 17 日追加验收明确保留了三项未直接验证：运行中 resident account snapshot 的直接复用、推送资金/持仓与 IBKR 当时逐项一致、行情与合约缓存实际命中。无现成安全入口，用户也明确不要求专门新增。这里是验收证据缺口，不是已证实的交易错误。

仍应利用自然订单既有事件核对空闲首单、短间隔连续意图、最终报价至发单、WhatIf 返回至发单和断线恢复，不发测试订单。本轮现有 KPI 显示 LIVE Gateway CONNECTED；日志同时有 `BROKER_ACCOUNT_SYNC_INCOMPLETE` 和维护 deferred 记录，不宜将“连接正常”写成全天完全无异常。

### A2. SHORT 高保证金降额的实盘效果

主线和生产已发布 `fef4397b`；历史 422 项测试通过。超过 $2,000 后降到 $700、比例估算保证金、无额外 WhatIf 等已经开发，不应重新列为待开发。

但历史最终回复明确实盘降额效果待自然样本。本次未找到独立的自然触发验收报告，仍需用既有 margin_decision、数量、预算、真实主仓/对冲成交闭环确认。不能把模拟降额成功等同券商最终保证金必然按比例变化。

### A3. O2 改为并发 8 后的完整周期与峰值容量

- 原事故：15:00 O2 集中启动后发生内存回收和 I/O 拥塞；未证明 kernel OOM kill。
- 进程复用/I/O 修复后的**10 并发周期**已完成 37 任务、118 阶段，无启动/执行超时、待重试为 0，定时验收已删除。
- 随后按用户新决定改为 8，并完成定向测试和生产配置验收；最终回复仍写“8 路整轮耗时待下一次自然维护验证”。未找到之后同等级的独立验收回执。
- 10 并发验收早段可用内存最低约 2.4 GiB、swap 接近满、I/O wait 约 12.9%；这段压力不能由“最终周期成功”抹去。
- 剩余 28 次进程更换和浏览器无效驻留有优化价值，但用户最后明确“其他不用动”，因此属于主动缩小范围后的待选优化，不是遗漏执行。

### A4. 开市高峰的常驻行情资源开销

39 合约常驻、缓存读取微秒级已有真实只读测试。开盘高峰、集中断线恢复、不同活跃行情量的长周期资源与端到端效果仍缺单独闭环。没有证据支持为了补验收新增常驻监测体系或放宽报价新鲜度。

## 8. 消息源残留：按本次快照更新历史清单

12 月 18 日报告中的三大阻塞不能原封不动搬来作为今天的故障结论。

| 来源 | 12 月 18 日最后结论 | 本次完整目录快照 |
|---|---|---|
| Investing | 9/26 成功，身份 429，HTTP 试验已撤回 | **26/26 成功**；当前快照恢复，长期稳定性另论 |
| Reuters | 0/24，人工滑块与恢复门禁 | **24/24 成功**；不再列为仍需人工完成的旧待办 |
| FERC | 0/4，Cloudflare 拒绝 | **0/4 失败**；旧持续阻塞仍存在 |
| 公司 IR | 37/37 | **37/37 成功** |
| SEC 公司 / Latest | 37/37、33/33 | **37/37、35/35 成功** |
| SDxCentral / Calcalist | 已恢复 | **5/5、1/1 成功** |

本次还看到以下异常状态：FCC Space 2 个失败绑定、CMS Medicare Coverage 2 个失败、CMS Newsroom 2 个失败、EMA CHMP 5 个部分失败/限流、exchange infrastructure 1 个失败、Google RSS 1 个部分失败/限流。Bloomberg 有 32 个部分失败绑定，按用户既有决定不处理。

这些是约 19:29–19:31 获取的**一个分页快照**。12 月 21 日其他开发仍在持续发布，甚至本轮拉取期间新增了 DTCC 修复；因此新增异常应在该批发布稳定后复核，不应归责为本机旧会话漏修，也不能把局部限流自动升级为全源永久故障。

完整来源、错误码、绑定和快照标记见 运行快照（完整私有审计资料，未入库）。本轮没有切换出口、处理人工挑战、修改并发或主动向发布商造流量。

## 9. 不应再当作未完成事项的任务

| 任务 | 本轮判断 |
|---|---|
| LAES + TQQQ 人工结算 | 已完成；当前 CLOSED、零份额、永久锁、无未决订单 |
| ORKA 原 LONG 组 | 已完成；无对冲源于当时冻结 hedge_enabled=false，后来配置已变化，不能把旧配置结论当当前配置 |
| ORKA 后续新 SHORT 组 | 已单独完成结算；当前 CLOSED。原“15:30 旧退出导致反向开仓”的推断已被券商证据否定，实际是新消息形成新 Case |
| ANNX + TQQQ | 已完成，不能继续把历史中间阶段的“尚有 TQQQ 6 股”列为当前残仓 |
| ONDS + TNA | 已完成，额外 97 股人工往返已另记，没有混入原组结算 |
| 12 月 15 日止血停掉的两个浏览器容器 | 后续已按授权恢复；本轮均运行，不能继续列为待恢复容器 |
| KOD/ABSI 当时 IB Gateway 未就绪 | 原失败原因已查清；后来连接恢复，当前 LIVE KPI 为 CONNECTED。历史失败意图不会自动重放 |
| ANNX 多个意图未成交原因 | 已完成 tick/券商保护复盘。仍可改进 mktCapPrice 留痕，不能把全部未成交归为服务器故障 |
| XENE 07:00–07:30 无成交/盘口 | 已确认停牌；旧意图已终止，复牌不会自动恢复。排查任务完成，不等于已开发停牌等待策略 |
| 同 ticker SHORT 后出现 LONG 是否抵消 | 已完成调查：活动组互斥，不自动反手；不同主 ticker 的共享 ETF 可净额抵消但保留分组归属 |
| 292 条历史 CLOSED/W4 DROP 归档修复 | 历史已完成并验收；不得再执行一次性修数或重放这些消息 |
| Surface 恢复迁移与记忆验证 | 已完成验收，旧 JSONL 缺失部分由结构化历史补足，不等于迁移失败 |
| 磁盘和 Surface 卡顿排查 | 诊断交付已完成；用户没有要求执行清理/硬件优化，未做这些操作不是漏执行 |
| 两个离线 GLM 发布日期问题 | 已按“不联网”约束回答无法确认；没有挂起的代码或联网任务 |
| 重复的 OOM 归档空会话 | 无独立开发/操作，主 OOM 会话有后续处置，不重复列故障 |

原会话内提出的投资/风控参数不在本轮改变范围内。尤其人工平仓不自动等于 ticker 当天禁入，停牌等待/复牌重估、20% 保证金安全垫、同 ticker 方向反转均涉及业务决定，不能以“补遗漏”为理由擅自改变。

## 10. 主动暂缓项与低优先级改进

- **Control 连接复用 M3**：本轮生产 read() 仍每次 `mode=ro, timeout=2` 建连。原评估建议暂缓是有理由的：直接用 Journal 连接会改变只读属性及等待上限，且无当前瓶颈证据。不要与 R1/R2 一起整包补发。
- **mktCapPrice 诊断**：当前 orderStatus 接收了该参数，却没有放进 order 事件。ANNX 复盘建议仍有价值，但它是诊断改进，不能单凭历史价格保护就调整交易价格/券商保护。
- **保证金错误分类**：策略安全垫与券商拒绝目前仍可能汇总成 INSUFFICIENT_MARGIN；可改进留痕，不等于已获授权移除安全垫。
- **报价 5 秒终检独立专项**：用户早期明确暂缓，后续执行链路又发生变化；若重启该项，须审查当前实现，不直接将旧风险描述当今天仍未修的事实。
- **更广的 SQLite 改造、磁盘 I/O 专项、长期资源观测**：用户多次收窄范围，不能从计划中的备选项推定必须执行。
- **Surface 供电/固件限制原因**：原诊断未能完全确定；没有优化和重启授权。属于设备问题交接，不是 DoxAgent 待合代码。
- **Supabase 初期连通性**：迁移时用户明确暂不处理，未完成那项验收不是已发现数据库故障。

## 11. 建议的迁出和后续处理顺序

1. **先保留成果，再清理设备。** 保存主仓库完整 Git 引用、stash、未提交文件，以及各工作树忽略资料；保存本次报告和原迁移只读证据。单独 clone origin/main 无法完成这些保存。当前审计目录仅有清单/摘录，**不是完整源码备份或已经完成的迁出包**。
2. **主线收敛分组做。** 优先 S1 Overview、S2 最终召回口径；S3 先对齐生产底座，保留最新 SEC 等演进后再移植修复。不要全量 merge 旧生产快照，也不要同时提交历史删除、重复 changelog 和全部证据。
3. **独立保存研究开发。** W3 回测和提醒配置化使用独立分支/归档，注明依赖版本与未验证边界；保留更早 W4 研究与操作工具，不自动部署。
4. **运行修复优先 R1、R2。** 先恢复 BODY 续租合同与发布一致性，再处理 W3 交接/回收及历史线程清理。每项用当前生产底座、针对性回归和原发布 Owner 收口。
5. **补完未交付调查与自然验收。** 前端 Failed to fetch、DeepSeek 双分支/输出额度、实际执行关键路径、SHORT 降额及 O2 并发 8 完整周期要有明确闭环。
6. **生产来源只处理仍然存在的问题。** FERC 仍在；Investing/Reuters 不再重复做旧人工恢复。12 月 21 日这批新异常待其当前发布稳定后复核。
7. **临时设备访问材料私有移交。** 既有 SSH、远程桌面 WSS 路线、私有证据和会话记录不应推入公开仓库；本轮未撤销凭据或卸载环境。是否结束该设备访问，应在确认迁出副本可用后单独执行。

当前没有需要搬到新设备继续运行的本地 Codex 定时任务。正式环境的服务器容器和定时维护不依赖本机 Codex 常驻；本轮并未逐项审计全部服务器调度配置，也不据此承诺所有远程运维入口都已在新设备验收。

## 12. 证据文件和审计限制

| 文件 | 用途 |
|---|---|
| `final-integrity-check.json` | 最终 HEAD/远端基准、工作树未变化、删除/skip 路径一致性 |
| `worktree-verified-summary.json` | 六个工作树实际内容结果，排除换行误报 |
| `branches-equivalence.json` / `non-main-branches.csv` | 20 个非主线 tip、cherry 与远端可达情况 |
| `local-commit-details.json` | 42 个分支独有提交的时间、说明及文件列表 |
| `reflog-equivalence.json` | 9 个仅 reflog 保留提交与后续正式版本关系 |
| `tracked-change-details.json` | 13 项 status M 的实际 diff/相等性与 changelog 重复统计 |
| `untracked-migration-comparison.json` | 1,683 个未跟踪文件与迁移基线关系 |
| `local-files-to-review.csv` | 2,014 行文件候选，含 13 个 status M、1,683 个未跟踪及 318 个忽略资料 |
| `ignored-worktree-artifacts.json` | 各工作树中 Git 不会带走的选定业务材料 |
| `conversation-ledger.md` | 20 线程及续接记录的用户请求/最终回复私有摘录 |
| `threads-metadata.json` / `turn-statuses.json` | 任务覆盖和中断状态；不单凭它判完成 |
| `scheduled-task-audit.json` | 本机 Codex 自动任务查询结果 |
| `source-repair-vs-main.json` | 12 月 18 日实际补丁与主线的逐替换对照 |
| `production-source-snapshot.json` / `production-followup.json` | 本轮选定真实容器源码和函数、有限日志 |
| `renew-contract-proof.json` | 不运行生产方法的接口不兼容复现 |
| `production-log-exceptions.json` | 有界日志末端异常摘录，不能当完整全天错误账本 |
| `operational-snapshot.json` | KPI 和完整分页来源目录，保留数据覆盖标记 |
| `manual-close-current-check.json` | 5 个历史交易组、退出份额、锁及未决订单核验 |

最终复核确认：主工作树 status 路径与检查开始时完全相同，6,208 个 skip-worktree 路径和 2,233 个删除路径与迁移基线完全相同。没有顺手修正文档、恢复删除或提交审计文件到项目。

限制：本轮没有重跑全部产品测试、真实 SDK、券商行情/下单、完整 O2 周期或全部历史研究实验；历史“测试通过”均注明为历史证据。本轮为 BODY 做的是纯参数绑定验证。生产变化快速、日志有截尾、部分 KPI 覆盖不完整，一次 Case 列表查询超时。没有因数据未记录就补成 0，也没有把历史调查的推断升级为完全确定的事故回放。



## 13. 全部既有任务逐线程核对表

| 任务线程 | 主题 | 最终核对结论 |
|---|---|---|
| `01a25f87-7b4f-78b1-8802-95d43f510484` | C 盘只读扫描 | 诊断交付完成；未授权清理，不是代码遗漏 |
| `01a260d7-96e1-78c3-b914-7609a3aedae6` | Surface 恢复、桌面与仓库迁移 | 完成；已有本地例外状态保留；迁出须保留私有配置与证据 |
| `01a2614d-75d7-7843-b5ed-2393af525030` | 迁移记忆可用性测试 | 完成；读取历史记忆与当前生产事实有明确区分 |
| `01a265c3-bebc-7d33-b497-745b7cc55c69` | 6.85 秒行情冷启动口径澄清 | 完成；后续主会话定位并修复，不把冷启动当普遍延时 |
| `01a265d7-46ff-7740-b224-3c723204e5eb` | 人工结算、交易失败、ANNX、XENE、ONDS | 5 个人工结算组当前均关闭；状态一致性 R6 和策略边界待选 |
| `01a26d5e-9ea3-7d00-a053-2b4f266e8fdb` | Fast Lane 修复、供应商、newswire 与召回词 | 主体修复已 main；S2 未 main；DeepSeek/Baseten 目标 R7 待闭环 |
| `01a26fc5-462b-7431-8288-f1eff1451780` | Surface 卡顿诊断 | 诊断完成；供电/固件原因未完全确定，未执行优化 |
| `01a26fe3-26fb-72a0-ad9a-00c641064e2c` | GLM 离线发布日期问题一 | 已按禁联网约束作答，无开发事项 |
| `01a26fe4-a102-7d92-8d50-7e9223bc8dca` | GLM 离线发布日期问题二 | 同上，已归档 |
| `01a2741e-fc0d-7681-8969-d176fd889492` | BE Runtime 失败根因 | 只调查未修复，R3；误导报错和交接竞态需接手 |
| `01a2796c-cb21-79b3-b6e8-de2db70e7222` | 假死、O2 业务优化与定时验收 | 主体完成并 main；10 并发周期验收完成，8 并发后验收 A3 |
| `01a27970-259f-7f70-b9a9-7506407cb300` | 重复 OOM 空任务 | 中断/归档，无独立执行，不重复计算待办 |
| `01a27997-9d5c-7de1-98b0-6ab49f6882a1` | 优先恢复两个容器的侧会话 | 两个浏览器角色已恢复，当前也在运行 |
| `01a279c5-b439-7301-b2bf-eaedc9e09d5d` | Platform 模型优先级与 W1 路由 | 完成发布/同步；Luna 首选主线树等价 |
| `01a279ed-a881-7360-98b0-eb3d54d28653` | 前端 Failed to fetch | 确认中断后归档、没有最终交付，R5 |
| `01a27d57-fbb1-7193-b3c1-bc256c58db62` | 未发布开发逐项复核与业务复评 | 评估交付完成；R1/R2 尚未修复，Control M3 主动暂缓 |
| `01a2800f-8d5a-72e3-bff7-9e2e658d4ee1` | XENE 为何未进入 Fast Lane | 调查完成；当时源不在名单，随后四源添加已 main；不改变停牌策略 |
| `01a26593-1465-7a60-93a1-da1243eca396` | 执行模块、HIMS、行情恢复、延时、SHORT 降额、关键路径 | 代码已主线化；含 2 个续接记录；自然效果/缓存直接验收仍有边界 |
| `01a281de-5af4-79d1-9407-4051a51a33b1` | Overview 夜盘空数据 | 已生产修复，S1 仍未 main |
| `01a2824a-866d-7b63-b0b7-cb8e2f456e9d` | 代理故障及全局消息源修复 | S3 已部署但未 main；FERC 仍失败；Reuters/Investing 当前成功 |

长执行模块线程另外读取 `01a26fdb-0590-7dc2-927f-c20e176249d2`、`01a2804f-89c4-70d1-9e16-b36b877e53be` 两个续接来源，避免将中断前的“待发布”与续接后的“已发布”重复或矛盾统计。

## 14. 全部 20 个非主线分支 tip

相同提交的别名分支保留独立行；ahead 不代表独立缺失功能。

| 分支 | tip | ahead / behind | 归类 |
|---|---|---:|---|
| `codex/agent-readonly-mcp` | `26253609` | 5 / 783 | 旧 quota/保证金功能已有正式主线；私有验收资料仍需保留 |
| `codex/archive-agent-readonly-mcp-20261111` | `26253609` | 5 / 783 | 上一分支的归档别名 |
| `codex/coin-midpoint-exit` | `60c04f17` | 3 / 289 | 人工退出定价有后续主线实现，不能整包回放 |
| `codex/execution-critical-original` | `dc019d2b` | 6 / 26 | 执行源码等价；额外差异为 S2 与 changelog |
| `codex/executor-release-20261216` | `bc1be57e` | 5 / 32 | 与主线 595de68c 整棵树相同 |
| `codex/global-source-repair-20261218` | `56f513e7` | 5 / 79 | S3：有效修复、补丁和证据未 main |
| `codex/local-work-before-sync-20261206` | `777f78d8` | 2 / 281 | 更早 W3 回测与其他本地备份；S4 须单独保存当前增量 |
| `codex/luna-maintenance-recovery` | `e780f3e8` | 1 / 1350 | 9 月一次性恢复工具和测试，历史运维价值 |
| `codex/overview-et02-20261217` | `0ed4c433` | 2 / 21 | S1：生产有、main 缺失 |
| `codex/preserved-main-87f04928` | `87f04928` | 1 / 26 | S2：用户最终召回决定未 main |
| `codex/quote-recovery-20261212` | `aa73d9f7` | 4 / 40 | 后续主线树已吸收行情恢复与精简 |
| `codex/storage-lifecycle-20261123` | `52aaf70f` | 1 / 410 | 历史磁盘清理报告和证据，不是在线功能补丁 |
| `codex/unpublished-main-87f04928` | `87f04928` | 1 / 26 | S2 的另一个本地别名 |
| `codex/w1-luna-primary-20261215` | `ced636b2` | 2 / 33 | 与主线 4b9d7a79 整棵树相同 |
| `codex/w1-luna-primary-deployed-20261215` | `6054ae85` | 2 / 34 | 部署时较早底座；W1 相同，后续 O2 已在主线 |
| `codex/w3-reminder-config` | `7a89e24a` | 1 / 404 | S5：主线缺少配置能力；Native 兼容性待评估 |
| `codex/w4-lightweight-20261203` | `bfcd0582` | 3 / 269 | 历史 W4 离线研究、冻结样本和验收资料，需归档 |
| `codex/yahoo-driver-prod` | `fea138e8` | 2 / 1379 | 9 月旧浏览器/配方修复，不能覆盖现有已演进链路 |
| `rescue/luna-88291b93` | `88291b93` | 1 / 1354 | visibility 单调性已在当前源码保留 |
| `server-wip/20260708-010740` | `61666aac` | 1 / 1591 | 7 月服务器旧快照，保留历史，不自动合入当前架构 |

## 15. 本期新增但尚未提交的顶层报告

以下 29 份 Markdown 都在迁移基线之后出现，目前对应路径不在 main。部分业务代码已经 main，报告未提交；两者不要混淆。

- [docs/annx-intent-order-latency-20261216.md](annx-intent-order-latency-20261216.md)
- [docs/annx-manual-close-reconciliation-20261217.md](annx-manual-close-reconciliation-20261217.md)
- [docs/annx-multiple-intents-tick-review-20261216.md](annx-multiple-intents-tick-review-20261216.md)
- [docs/execution-critical-production-observation-20261217.md](execution-critical-production-observation-20261217.md)
- [docs/execution-latency-release-acceptance-20261216.md](execution-latency-release-acceptance-20261216.md)
- [docs/execution-latency-sqlite-audit-20261213.md](execution-latency-sqlite-audit-20261213.md)
- [docs/executor-critical-path-release-20261217.md](executor-critical-path-release-20261217.md)
- [docs/executor-latency-plan-20261216.md](executor-latency-plan-20261216.md)
- [docs/executor-latency-plan-v2-20261216.md](executor-latency-plan-v2-20261216.md)
- [docs/fast-lane-allowlist-biopharma-20261215.md](fast-lane-allowlist-biopharma-20261215.md)
- [docs/fast-lane-kod-absi-timing-review-20261215.md](fast-lane-kod-absi-timing-review-20261215.md)
- [docs/hims-entry-book-timeout-root-cause-20261211.md](hims-entry-book-timeout-root-cause-20261211.md)
- [docs/host-freeze-incident-diagnosis-20261215.md](host-freeze-incident-diagnosis-20261215.md)
- [docs/laes-manual-close-reconciliation-20261212.md](laes-manual-close-reconciliation-20261212.md)
- [docs/o2-maintain-business-investigation-20261215.md](o2-maintain-business-investigation-20261215.md)
- [docs/o2-production-acceptance-20261216.md](o2-production-acceptance-20261216.md)
- [docs/onds-manual-close-reconciliation-20261218.md](onds-manual-close-reconciliation-20261218.md)
- [docs/orka-manual-close-and-hedge-investigation-20261215.md](orka-manual-close-and-hedge-investigation-20261215.md)
- [docs/orka-reverse-position-investigation-20261215.md](orka-reverse-position-investigation-20261215.md)
- [docs/overview-overnight-empty-investigation-20261217.md](overview-overnight-empty-investigation-20261217.md)
- [docs/platform-model-routing-audit-20261215.md](platform-model-routing-audit-20261215.md)
- [docs/release-omissions-business-review-20261217.md](release-omissions-business-review-20261217.md)
- [docs/release-omissions-confirmed-review-20261217.md](release-omissions-confirmed-review-20261217.md)
- [docs/runtime-be-case-failure-investigation-20261214.md](runtime-be-case-failure-investigation-20261214.md)
- [docs/short-margin-downsize-plan-20261216.md](short-margin-downsize-plan-20261216.md)
- [docs/three-entry-failures-gateway-unavailable-20261215.md](three-entry-failures-gateway-unavailable-20261215.md)
- [docs/trading-slots-and-margin-review-20261216.md](trading-slots-and-margin-review-20261216.md)
- [docs/xene-halt-and-entry-book-review-20261217.md](xene-halt-and-entry-book-review-20261217.md)
- [docs/xene-intent-to-book-latency-review-20261217.md](xene-intent-to-book-latency-review-20261217.md)
