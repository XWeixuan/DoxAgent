# NWD 开发与验收报告

日期：2026-12-22。代码工作树：`C:\DoxNWD`，分支：`codex/nwd-20261222`，基础提交：`c60b2bed13596b64bc30f2c7b164ec311d89b6fc`。原工作树已有改动保留，本次未合并到主工作树，未生产发布或启用。

后续用户已授权正式发布并启用测试运行；90 秒测试门槛、实际发布、启动问题修复及自然运行观察见 [2026-12-23 生产测试启用报告](nwd-production-test-launch-20261223.md)。以下保留开发阶段的验收范围。

## 1. 结论与边界

NWD 的独立策略入口、七源订阅、筛选、W4N、W3 Trade、实验意图、启停及 Case 页面已实现。已完成定向回归、完整窗口前链路评估、212 次真实 W4N 评估、真实 Sol High 普通档 Root/Fork/Trade 验证、真实 Web Search 验证和生产镜像上的隔离 Bus 性能对照。

**隔离样本中，启用 NWD 后普通消息发布 P95 为 71.5 ms，基线为 71.9 ms；未观察到明显回退。**模拟正文获取调用次数、普通发布数量均一致；Bus 测试进程峰值内存增加约 12.8 MiB。NWD 自身增加处理和写入工作，完整批次 P95 从 72.4 ms 增至 90.4 ms。

该结果支持进入默认关闭的部署准备与受控生产观察。**尚不能据此宣称真实生产正常模式、Fast Lane 和完整模型并发负载已验收。**生产 NWD 绑定与运行配置均为零，保持未启用。自然运行时的 W3 研究时长、共享 Worker 峰值和交易质量仍需观察；本次没有回测收益或真实交易。

证据总览：[summary.json](evidence/nwd-development-20261222/summary.json)。

## 2. 已实现的工作流

```mermaid
flowchart LR
  A[既有七源共享采集] --> B[已知过期的 NWD 目标提前剔除]
  B --> C[既有正文 Owner 和缓存]
  C --> D[实体库与正负向规则]
  D --> E[NWD 作用域跨源去重与发布]
  E --> F[独立 NWD Case]
  F --> G[60 秒校验与 W4N]
  G --> H[唯一真实 ticker]
  H --> I[现有 Prepare/Fork]
  I --> J[60 秒校验与 W3 Trade]
  J --> K[NWD 实验意图或 NO_TRADE]
```

- 七个 source ID 显式限定为 Business Wire、PR Newswire、GlobeNewswire、ACCESS Newswire、TMX Newsfile、Synoptic PR Newswire、IBKR BroadTape 对应的现有 ID，不按 Massive 模式泛化来源范围。
- 共享长连接打包签名与 targets 时，对缺失监测词的修订号取 0。生产源码原先对存在但为 None 的值取 `[0]`，NWD 会使两条共享流报错，已补通用空值兼容；普通标的原有修订号保留。验证覆盖采集入口，不仅是 Bus 注入。
- NWD 仅有一个 Bus 传输作用域和七条绑定。证券库不创建普通 ticker 的控制、初始化、研究或调度资源。
- NWD 使用独立 `nwd_control / nwd_cases / nwd_intents / nwd_roots` 命名空间。真实目标保存在 `target_ticker`，传入 W3 的 `ticker` 是该目标。
- 复用共享正文、基础去重和 Advanced Dedup 算法。NWD 的近似去重缓存与锁独立，正文缓存上限 4 MiB；不挤占普通 ticker 的近似去重容量，不等待其他来源。来源去重开关变化也作用于 NWD 缓存。
- NWD 不调用 W1/W2、D1/D2、Policy、Event Library、Operations 或休市 Sweep/Selection。无日历门槛另行排除新消息；交易周期通过独立输入给 W3。
- 仅写 `nwd_intents`。正常交付只消费 `trade_intents`；普通 Trade 输出和执行 Intake 另有 NWD 拒绝保护。未连接 PAPER、LIVE 或对冲。

## 3. 六项反馈的落地

### 3.1 发布时间

`freshness.py` 保留原始时间下界、上界、精度和证据。业务门槛均为公开发布时间后 60 秒：W4N 实际发送前、W3 实际派发前。异步排队、Root/Fork 准备后沿用同一门槛复验；Worker 在真正开始 SDK turn 前再次检查同一绝对截止时间，避免宿主检查后继续排队导致过期发送。

分钟时间仍按区间理解，不把格式中的 `:00` 当作秒级事实，也不放宽成 120 秒。若原发布者页面时间带有可利用的非零秒，且是同一分钟内对分钟 feed 的细化，则可用其恢复秒级时间。页面时间晚于 feed 且不能构成该细化时，保留较早证据，避免将更新或转载时钟当作年龄重置。其余分钟不确定区间继续严格拒绝。

Synoptic 的 `createdAt` 是平台时间，只有原发布者正文元数据或相应原始字段才能支持新鲜度。BroadTape 的 `row.time` 是供应商新闻时钟，不能仅凭名称或毫秒格式确认它是原稿首次公开时间；无可靠原发布者时间则拒绝。四小时样本中 BroadTape 746 条因此为 `TIME_UNKNOWN`，另有 1 条正文不完整；它当前没有给 NWD 贡献候选。这是严格规则的实际召回限制，不是证明该来源采集故障。

没有追加逐稿网络查时请求。页面原始时间复用现有正文获取结果。该门槛证明的是所掌握的原发布者时间，不能证明事件在全球绝无更早披露；W3 的新增信息判断仍有必要。

### 3.2 模型与 W1 解耦

- W4N 以现有 `w4_r1.md` 原文为前缀，仅追加从候选证券中选择唯一目标的要求。Schema 是原有 `decision/reason` 加 `target_ticker`；PASS 必须是有效候选，DROP 必须是 null。沿用现有 W4 的 Luna High Fast Responses 技术路线。
- W3 复用 Trade 提示词、四字段方向契约、Worker、SDK、模型路由和线程能力，当前实验配置为 `gpt-6.2-sol / high / default`。页面/API 可切换到 `fast`，新 Case 冻结档位，已有 Case 不漂移；不启动分支 B 或赛马。
- W1/W2、研究版本、Policy 等上下文为空。独立 Root 只装载 Trade 指令，并在启用或档位切换时预热；不调用普通 Case 准备器恢复这些依赖。

真实验证发现旧 `/threads/fork` 入口留下的活动 writer 无法直接交给 Trade capsule，出现 `already has an active writer`。最终改用成熟的 `prepare_thread / Prepare-Fork`，由同一 capsule 持有并继续使用子线程；研究包标识置空，不物化内部研究。该路径已真实跑通，而非仅依据接口形状推断可用。

### 3.3 Research MCP 与 Web Search

Research MCP 和 Data MCP 均关闭，Web Search 保持 `live`。在现役 Worker 镜像和真实 ChatGPT 授权下，隔离请求产生了 **2 个完成的原生 Web Search 工具事件**，取得 Nasdaq 官方目录定义页面信息，MCP 调用数为 0：[Web 证据](evidence/nwd-development-20261222/live-web-result.json)。

最终 Root → Prepare/Fork → Trade PoC 的实际模型选择记录为 `requested_model=execution_model=gpt-6.2-sol, effort=high`，使用普通档；重复请求返回同一 Job 和相同结果。另以过期输入强制越过测试端检查，确认 Worker 的实际发送门槛在模型 turn 前拒绝它。该隔离容器总峰值内存约 **481.6 MiB**：[真实链路证据](evidence/nwd-development-20261222/live-chain-result.txt)。

这一 PoC 的业务内容为明确标注的合成普通通知，输出 NO_TRADE。它验证契约、工具边界、线程和幂等，不验证复杂事件的经济研判质量。

### 3.4 并发与资源

取消全策略一个活动 Case 的限制。Case 独立并发推进，W3 使用现有 Worker 的后台执行与启动调度，普通及 Fast Lane 的优先级不变。没有新增模型次数、额度、预算或机会数量围栏。

W4N 的同步 HTTP 等待放入独立、按需启动的 8 线程池，避免耗尽普通 W3 事件循环的默认 IO 线程池。它是 W4N 阻塞 IO 的资源隔离，不限制整个 NWD 的活动 Case 数；等待发送的消息仍必须新鲜。8 线程的选择依据下节实测到达量和模型耗时；不是长期容量保证。

复用 Scheduler 和现有 W3 事件循环，无新常驻服务。安装开关默认 false；默认未安装时无 NWD pump 或绑定。安装但暂停时不创建首次传输绑定，只低频检查控制与遗留资源释放；切换模型档位只更新运行配置，不重建七源订阅。

## 4. 真实到达量与 W4N 评估

按 `live_articles.first_seen_at` 有界只读取得完整窗口，读取其既有正文结果；不是抽取每源最新若干条。没有修改生产订阅、消息或游标。

| 窗口（UTC） | 七源消息 | 筛选后、跨源去重前的 W4N 候选 | 真实 W4N PASS | 错误 |
|---|---:|---:|---:|---:|
| 12-22 10:00–11:00 | 76 | 17 | 0 / 17 | 0 |
| 12-21 12:00–16:00 | 1,757 | 195 | 33 / 195（16.9%） | 0 |

四小时内逐小时候选数为 **24 / 76 / 64 / 31**，W4N PASS 为 **6 / 15 / 10 / 2**。候选峰值为滚动 10 秒 27 条、60 秒 34 条；PASS 消息的到达峰值为滚动 10 秒 9 条、60 秒 9 条。这支持并发处理，不能据此承诺所有未来新闻峰值均有余量。

W4N 盘前组真实模型耗时中位数 **1.423 s**、P95 **2.620 s**、最大 **4.188 s**。本地前置解析/规则/实体识别 P95 **1.267 ms**，最大约 **6.2 ms**；这是已载入实体库后的纯程序成本，不含排队、SQLite 或正文获取。原生产窗口正文阶段 P95 约 **27.1 s**，表明机会损失也受既有发现与正文链路影响，不能只归因于 NWD 调度。

盘前窗口早于本轮最新 Collector 优化，调用量评估不是新版本的容量上限。更快的发现或正文链路可能使更多稿件通过 60 秒门槛，增加 W4N 到达量；常开前必须补看新版本的盘前自然窗口。当前版本的完整低峰小时已单独列出，不与旧窗口混作同版本延时对照。

这些数量是进入模型的上界，不是已经通过 NWD 跨源去重、第二次时效校验或 W3 后的交易数。W4N PASS 也不等于交易信号。没有给正负规则计算 Gold precision/recall，没有把这批数据包装成策略收益回测。

初版证券快照为 **5,159** 个候选（Nasdaq 3,373 / NYSE 1,786），版本 `2a94884d6afcf2be`。CDECR 提供 issuer 和必要别名，Nasdaq 官方目录提供交易所和名称分类依据；不导入所有自动生成的首词别名。ETF、测试证券、优先股、权证、单位、债券等按现有证据排除，另隔离 **164** 个类型不明确条目，未做行业或市值筛选。

这不是经过逐证券独立核验的完整资质主数据；其中也有 TSM、V 等名称缺少类型信息的缺口。官方目录把 TVC 显示成 Common Stock，但[发行人明确 TVC/TVE 为债券](https://tva.q4ir.com/investment-opportunities/default.aspx)，已做明确排除；不确定 Trust 没有勉强纳入。后续需定向补充类型依据与必要别名，不能声称已覆盖所有合格证券。

Ticker 优先识别交易所标注和 cashtag，不把所有裸缩写作为命中；短品牌别名仍有保守缺口。扩展应依据真实漏召回样本，避免恢复 Business、Information 等会污染整批消息的自动首词别名。

W4N 付费评估运行于前一别名快照；最终证券清理后已重放前链路，195 条仍保留，33 个选中目标均在最终名单内，未重复付费运行同一批消息。[前链路及模型明细](evidence/nwd-development-20261222/summary.json)、[195 条评估](evidence/nwd-development-20261222/w4n-peak.json)。

## 5. 普通链路隔离与性能验收

使用**实际生产 Bus 镜像 `e0842db0abcd`**，在新建的 tmpfs 数据库中对照：原镜像、增加 NWD 代码但不订阅、启用 NWD。容器网络关闭、CPU 限额 0.75 核、内存限额 768 MiB；按相同顺序重放 76 篇真实正文，为稳定命中普通路径加入相同的合成 Micron 标识。保留既有去重，13 条被正常去重。不是向生产注入消息，也不是实际互联网正文延迟测试。

| 指标 | 原生产基线 | 已安装、未启用 | 启用 NWD（最终） |
|---|---:|---:|---:|
| 普通发布数 | 63 | 63 | 63 |
| NWD 发布数 | 0 | 0 | 59 |
| 模拟 Extractor 调用 | 76 | 76 | 76 |
| 普通发布 P50 | 56.803 ms | 57.908 ms | 56.570 ms |
| 普通发布 P95 | 71.876 ms | 73.049 ms | 71.493 ms |
| 完整批次 P95 | 72.438 ms | 73.932 ms | 90.430 ms |
| 整组进程 CPU | 3.325 s | 3.517 s | 4.483 s |
| 进程峰值 RSS | 86.5 MiB | 86.9 MiB | 99.2 MiB |

普通发布计时为该稿入 Bus 到普通 stream 发布时间，冷启动第一条单列；NWD 增加的完整首批耗时约 126 ms，含实体库冷加载。数据量只有一组 76 篇，不作统计显著性或全天容量外推。

初版同批并行写入曾使普通 P95 达到 92.928 ms。最终实现让同稿普通确定性分发先完成，随后处理 NWD，并将 NWD 发布写入置于后台优先级。普通 L2 模型仍按原异步方式运行，NWD 不等待其研究结果；无 NWD 目标的普通业务流程保持原并行处理。另有回归显式阻塞 NWD，验证普通发布先完成且共享正文只获取一次。

Bus 的主要版本差异已按角色处理：现役 `live_repository.py / storage_lane.py / collection_plane/bridge.py` 与本地基础分支不同。隔离测试只把 NWD 必需接点附加到现役文件，不用 MAIN 的整份文件替换；`prepare_bus_overlay.py` 对旧锚点唯一性进行检查，并产出差异。另发现现役旧 Bus 镜像单独创建新库时缺少当前 DispatchStore 所需的两个 processing 列；隔离库补齐生产共享数据库已有的列后才计时，未把缺表失败当作零延时或零发布。该发现不构成对生产库的额外迁移操作。

最终生产只读核对：Collector `db5bebe18d41`、Scheduler `8b9ad24f5ca6`、Worker `c716e003fd04`、Enrichment `7a91e2417754`，NWD 绑定与控制记录均为零。[版本与资源快照](evidence/nwd-development-20261222/production-final.json)。期间其他工作更新过 Collector/Site Access，不能把主机自然资源变化算作 NWD 启用效果。

七源当前均启用且为 production/Massive；生产共享库确有上述两个 processing 列：[来源与字段核对](evidence/nwd-development-20261222/source-state.json)。

七源现有活跃绑定为 35–37 个，五个轮询源的聚合最小周期均为 30 秒。NWD 绑定继承来源默认轮询配置，与现状一致；两条长连接不会新增轮询任务。混合订阅回归确认新增 NWD 只扩展既有物理计划的 roster，计划集合不增加。首次成员变化可能触发既有机制的一次 roster refresh，不宣称启用瞬间绝无额外请求：[周期核对](evidence/nwd-development-20261222/source-cadence.json)。

## 6. 事务、重复和恢复

- Bus 发布完成后才接纳独立 Case；Case 标识来自已去重的 stream/member 身份。同条重投使用 `INSERT OR IGNORE`，不同业务发布保留不同身份。
- 先持久化该 stream 的全部 Case，再推进 Runtime 游标，再提交独立 Bus ACK。任一 ACK 间隙崩溃可以重放，不跳过未保存的成员。
- W4N 结果、目标及 W3 阶段冻结。W3 Root、Prepare/Fork 和 Trade 均有稳定幂等身份，重启复用已存在 Job；模型失败有限重试，下一次新发送仍受新鲜度约束。
- W3 结果与 `nwd_intents` 在同一短事务提交，终态不可覆盖。内容编码/Native 文件工作在写事务外，事务保留引用，不在 writer 内展开正文。
- Worker ACK 使用 Case 内的小型 pending 状态；丢失 ACK、暂停或重启后可继续释放该 NWD Job。运行中的 Job 不被误认为已完成；清理重试有等待，不反复重跑研判或生成意图。
- 根线程或底层持久状态损坏由既有 Worker 恢复与人工诊断处理；NWD 不增加一套自动重建/历史重放系统，也不将过期旧稿重新送模型。
- 启停改变 epoch；旧 epoch 的迟到结果不能生成意图。暂停停止新接纳，已有模型可完成并释放，恢复不消费停用期间积压。档位切换不改变 epoch 或正在运行 Case。
- 跨策略重叠允许：普通模式/Fast Lane 可以处理同一消息或同一真实 ticker，NWD 不抑制它们，也不增加普通执行锁。NWD 结果始终标为实验策略，独立保存，不能当作额外成交。

## 7. 验收覆盖与复现

已通过：七源无普通监测词/W1 的 Bus 发布、两次时效门槛、并发 Case、默认 IO 不被 W4N 阻塞、有效目标约束、Native 正文引用、epoch 取消、意图幂等、Worker ACK 恢复、执行拒绝、鉴权/CAS、普通消息优先、跨源去重及 Fast Lane/启动资源相关回归。定向组合 88 项通过，收尾 NWD/API 与 Fast Lane 用例另有测试记录。

收尾验证为 [NWD/API 24 项通过](evidence/nwd-development-20261222/nwd-final-tests.xml)，以及 [API/Fast Lane 22 项通过](evidence/nwd-development-20261222/targeted-last.xml)；两组有重叠，不相加宣称独立用例总数。

另有 [共享采集/长连接 20 项通过](evidence/nwd-development-20261222/collector-tests.xml)，包含普通标的与 NWD 空监测词的混合打包、重复输入幂等和物理采集计划复用。

较宽回归首次为 100 通过、2 失败；同两项在未修改的原工作树复现 `MASSIVE_TERMS_MISSING`，是原测试 fixture 不满足当前 Massive 监测词契约。本轮未修改无关 fixture，未将其记作通过：[原基线失败证据](evidence/nwd-development-20261222/baseline-existing-failures.xml)。

前端新增 `/strategies/nwd`，独立启停/档位、状态与 Case 列表，按需读取详情，手动刷新。构建和类型检查通过；1262 / 1559 px 浏览器实际验证了操作、只读禁用、详情和无页面横向溢出，共 3 项通过。界面数据为明确的合成 fixture，不是生产自然 Case：[截图 1262](evidence/nwd-development-20261222/ui-1262.png)、[1559](evidence/nwd-development-20261222/ui-1559.png)。已有 Vite 主包体积提示仍存在，未为此开展无关重构。

```powershell
# 在 C:\DoxNWD；依赖复用原工作树的虚拟环境
$env:PYTHONPATH='C:/DoxNWD/src'
& C:/Users/WEIXUANXIE/Desktop/DoxAgent/.venv/Scripts/python.exe -m pytest tests/test_nwd.py tests/test_nwd_api.py -q
pnpm --dir frontend/v2 build
pnpm --dir frontend/v2 exec playwright test tests/browser/nwd.spec.ts
```

原始两个窗口正文约 42 MB，作为本地有界验收输入保留，SHA 在 summary 中；不纳入 Git，也没有新建生产数据留存/统计服务。代码、筛选结果、模型回执、测试结果、截图及版本证据单独保留。付费评估脚本应显式选择冻结 cohort，复现不需要再次调用模型。

## 8. 生产启用建议及回退

1. 先处理主工作树既有改动的归属，再集成此独立分支。依据实际角色镜像分别构建 Worker、Bus、Scheduler、API/Web；Collector 同步发布上述两处空监测词兼容，必须先于订阅启用。该文件基础哈希与现役 Collector 一致；保留 Collector 最新其他优化，不新增采集通道。Enrichment 无业务改动。保留现役 Native SDK、补丁和 manifest，不把 Bus 角色差异顺带升级。
2. 初次部署保持 `DOXAGENT_NWD_INSTALLED=false` 以及策略 disabled。验证正常消息、Fast Lane、Worker API 后，再安装 Scheduler/API 的 NWD 能力，配置仍 disabled。两端安装状态须一致；Worker 的截止字段与 Bus 接点先于启用到位。
3. 先做短观察，再覆盖真实盘前窗口。使用既有时间记录、队列、服务日志和有界只读导出，对照同来源/相近到达量下的发现→正文、正文→Bus、Bus→Runtime、Fast Lane 排队及模型开始时间；同时看 Docker CPU/内存、主机可用内存、swap 活动和 Worker backlog。不开新采样常驻进程，不造测试订单。
4. 受控观察重点是：普通/Fast Lane 时延无持续回退，NWD 非模型排队能消化峰值，正文请求未重复，同期 Worker 负载与主机资源有余量。若出现持续退化，先暂停 NWD，检查 applied 状态及 ACK 清理，再按角色恢复旧镜像。停用软件开关前先完成订阅暂停，避免残留 enabled 绑定。
5. 达到上述自然运行验收后，再决定常开。164 个证券类型缺口、分钟精度漏召回、BroadTape 原始时间证明和未标注的正负规则召回，应按实际错漏样本继续修订。当前无需增加成本围栏、单 Case 串行限制或历史回测工作流。

本轮建议：**接受本次开发与隔离验收结果，生产继续关闭；下一步安排默认关闭的部署与独立的受控启用验收，不直接常开。**
