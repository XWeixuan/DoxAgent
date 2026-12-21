# 开发成果与发布一致性审计

> 归档说明（2026-12-22）：下文为当时快照。Surface `50ddc43d9` 已收齐S3/SEC及API日历；本轮后续收敛见 [交付记录](desktop-development-convergence-20261222.md)。旧遗漏清单不代表当前主线状态。

审计时间：2026-12-21 23:26—23:36 北京时间。范围以12月以来的开发为主；11月及更早独有成果仅登记排除，不建议恢复。只新增本报告及本地审计证据；未修改产品代码、合并、推送、构建、发布或调整运行配置。`fetch origin main` 仅刷新远端跟踪引用。

## 结论与遗漏清单

**存在有效遗漏，主要是生产补丁未归主线、本地主线落后和开发工具未提交；没有证据支持整批合并旧分支或重建全部生产角色。**

|优先级|事项|核实结果|最小处理方案|
|---|---|---|---|
|P1|SEC Latest、共享限速及优先通道未归主线|`origin/main` 没有 `sec_edgar/latest.py`，Collector、BODY、Bus、API、Control 镜像却有该文件；多份集成代码仍只在桌面未提交改动中。Collector/BODY 的 HTTP 实现与本地草稿一致，包含9/s共享预算及目标请求优先。生产 Latest 比本地另多4行严格识别“无匹配申报”终页的逻辑。|从最新 origin/main 单独整理一个 SEC 提交，合并当前线上实际版本、桌面测试/fixtures及必要文档；先收回已上线功能，不增加OCR、表单范围或新准入政策。|
|P1|本地 main 未追上已发布修复|本地 `a8894f712`，origin/main `2efa7789f`，落后13提交、没有本地独有主线提交；涉及EMA共享采集、CMS/DTCC出口、Google查询分摊、IBKR断连保护、冷备用维护及发布工具。生产相应职责角色已含修复。|保护未提交文件后同步本地 main。无需为这13提交重复发布；SEC草稿的 `collection_plane/worker.py` 须保留上游EMA共享采集增量，不能整文件替换。|
|P1核对项|另有API线上日历补丁未反映在主线，发布登记存在漂移|API 的 `v2_read/calendar.py` 比 origin/main 多5行：夜盘至ET02前避免选择次日空统计桶。Control实际镜像 `89f6b325…` 与Owner登记 `f679bd5c…` 不同；实际镜像多一层。二者不能仅凭提交标签解释。|保留日历线上版本，单独审查与现有Sunday/ALL语义的兼容及对应回归，再决定归主线。追溯Control额外镜像层和正式受理凭据后修正登记；不为统一登记直接替换健康容器。|
|P2|W3回测及运维工具尚未收齐|桌面5个回测模块有修改；新增 `aligned.py`、两种输出schema、相关测试、模型评测脚本和replay patch未提交。RDP两启动器及新增WebSocket桥也未提交，已有用户验收记录。Gateway单实例脚本未跟踪。备份提交 `777f78d86` 中的 `scripts/prepare_w3_replay_native.py` 当前工作目录和origin/main均无该路径。|分“回测工具”“桌面运维”两个小提交收齐必要依赖及说明。旧Native准备脚本只作为恢复候选，先核对当前构建入口；不要恢复旧生产prompt或直接发布replay二进制。Gateway脚本核实部署引用后归档。|
|P2|验证成果及验收材料遗漏|COIN分支只剩21行报价竞态测试、18行验收补充未被主线收齐；桌面另有 `test_live_three_slot_pool_20261221.py` 及三名额/4600资金池验收报告未跟踪。大量12月排查、发布回执只在本地。|只取COIN剩余测试/说明；归档三名额专项及小型必要回执。资金调整已有发布记录，不能因测试未提交而再次申请资金或重新发单。|
|P2候选|主线与部分生产职责代码仍有旧差异|Bus的Bridge/Live Repository保留SEC增量但缺主线部分只读连接复用、批量读取及观测字段；BODY的 `collection_plane/lean_store.py` 仍为旧版；Control的 `repository.read()` 仍每次新建连接。这些差异在12月11日快照中已存在。|与SEC归主线一起明确实际调用模块，仅对确定执行的旧模块做小范围兼容整合、定向回归和角色发布计划。不要以目录差异数决定发布范围，也不能把现存采集长尾全部归因于这些差异。|

前三项中，SEC和API日历都是**实际运行代码比Git主线多内容**。这也是下一次从干净主线全量构建的主要回退风险。当前没有执行这种构建。

## 已吸收、暂缓及排除项

|来源|分类及依据|处置|
|---|---|---|
|`codex/coin-midpoint-exit` 的 `87fed91af`|其4个交易源码文件、发布脚本及初版测试与主线重做提交 `d6c2a6b75` 无差异；`152d991c4` 仅changelog行尾。|不整支合并，只取上表剩余补充。|
|`codex/proxy-traffic-optimization-20261221` 未提交草稿|Barron’s、technology及两份新测试与origin/main相同；rss_http_race主线已有更完整的单通道策略及IR错误合同保护。|视为已吸收的开发中间态，不再提交旧草稿覆盖主线。|
|`codex/w4-lightweight-20261203` 的3个独有提交|初版编排后来经 `d3036512b` 等正式发布实现重做；后两提交主要是评测。旧报告的“过滤关闭”不能代表当前生产设置。|保存有复现价值的评测，不重复合并旧Runtime。|
|`D:/DoxW4Haiku20261204`|3个源码修改、既有测试修改及新增fallback测试未提交；Haiku MUST仅70/80，Ambient high/xhigh均72/80，报告明确未发布。|质量未通过，属于主动暂缓；保存在候选分支即可，不计作应立即发布的遗漏。若以后收进main，应先具备默认关闭的启用边界。|
|`D:/DoxW4Sector20261204`|产品源码无修改，只有changelog和离线候选/评测。|归档研究结论，不发布。|
|代理优化第二阶段、下游Case失败方案、采集长尾调查|相关会话明确只做调查/方案。尚无对应已完成开发；减频还涉及新的时效取舍。|不扩成此次补发布任务。|
|`codex/local-work-before-sync-20261206` 两个保护提交与stash|旧快照中的API/恢复代码已有主线版本；回测继续演进，旧prompt布局已被替代。近期两份stash的19个正式文件中，除catalog外18个与当前工作文件一致；另外多份stash只保留changelog。|保留保护引用；只补查上述Native脚本等孤立工具，不整批恢复快照、旧prompt或eval删除。|
|reflog中的旧身份提交|已用排除changelog/文档的产品补丁ID确认：`70b3bd64d→0b863fc72`、`10cca00a6→5c3866250`、`77dd299f1→211e847d0`、`6165927a6→5ea8c7478`、`b95bf0e92→624b833d2`、`d0082b59d→881d16881`、`e291519cc→4ce1f1b54`。fork-cache的早期稿已被后续正式实现演进。|提交身份变化不是新遗漏；不从reflog重复捞取。|
|11月及更早独有分支|8个分支/别名仍有主线不可达历史，包括W3 reminder、旧MCP、存储、Yahoo、Luna救援及server-wip。|按本轮时间边界忽略；不承接12月11日报告中旧W3提醒迁移建议。|

## 生产一致性与回退判断

- 服务器checkout仍为 `4e10f3071`。生产使用按角色叠加的镜像，checkout落后不等于功能未发布，也不应从该目录全量重建。
- 实测17个Python角色的 `/app/src`、`/app/prompts` 文件SHA256，并统一CRLF/LF后与origin/main比较；同时读取19个运行Compose角色的入口、镜像及Owner记录。所有这些运行角色采样时均running、RestartCount=0；这不是完整业务验收。
- Scheduler的 `persistent_runtime_v2` / `runtime_scheduler`、Worker的 `codex_worker`、Executor的 `trade_execution`、Delivery两个职责文件均与origin/main一致。两端Native manifest均为0.172.0，保留fork cache、lean harness、business guidance v2和Fast Lane能力；未重验二进制构建全过程。
- Site Access的 `site_access` / `site_strategy` 与origin/main一致。Collector三份代理流量优化文件，以及Google/IBKR等本轮修复所在文件均符合当前主线；SEC叠加导致的差异单列。BODY的CMS/DTCC职责修复保留。
- **未确认后续发布覆盖掉已验收修复。** 12月11日已存在的旧Bridge/Live Repository/Control差异仍在，属于未补齐或有意角色叠加的欠账，不能改称今天新回退。线上与主线的SEC/API额外内容则是下一次全量发布的明确保护项。
- 不是所有打包目录都在该角色执行：Transport Maintenance实际入口是 `v2_read.transport_archive`，不是Site Strategy worker；其旧site_strategy副本不列为待发布功能。Initialization里的 `runtime_inputs.py` 差异主要由Scheduler消费，Scheduler现役副本已包含相应更新。Worker的旧O2 prompt副本亦不能直接证明冻结提示词回退。API中旧projector副本同理。
- Web Owner为已发布默认筛选改动 `c6b498f29`，该提交到origin/main的frontend源码diff为空；本轮未重新下载静态包逐文件验签。

## 建议处理顺序

1. **先收回已上线成果并同步开发基线**：另开干净整合工作树，以origin/main为底；保留桌面全部未提交内容。将SEC生产实际实现与本地测试合并，保留EMA共享采集；审查API日历5行线上增量，追溯Control登记。
2. **再收齐纯开发资产**：回测工具、RDP、必要测试/说明分别提交。只保留可复现的小型证据，不批量加入原始评测输出；不顺手处理2233项历史eval删除。
3. **最后决定少量组件是否补发布**：根据上述实际调用模块形成小范围候选和验证清单；已部署且职责代码一致的组件继续复用。W4、代理第二阶段和新政策保持各自暂缓状态。

这三步是后续处理建议，本轮均未执行。无需新架构、常驻审计任务、统一镜像标签或全量重启。

## 范围、证据与限制

- 检查115个本地分支；Git登记72个工作树，35个目录存在、37个缺失。现存工作树均做完整porcelain文件清单检查，含未跟踪文件；缺失目录只能审查保留HEAD，无法恢复未保存文件。桌面初次快照有24项跟踪修改、2233项eval删除、20464条未跟踪记录，后者大量为产物而非独立功能。
- 检查9个stash条目，细查12月保护快照、reflog中不在当前refs的12月提交；11月以前的内容未展开。主工作树、代理草稿、W4 Haiku是现存未提交正式源码的主要位置。
- 读取16份当前会话记录（含本轮）及11份12月归档会话。它们提供“已发布/仅方案/质量未通过”的开发背景；不能替代当前代码证据。未遍历11月旧会话，也不声称所有历史会话都还在本机。
- 审计末次 `ls-remote` 确认origin/main仍为 `2efa7789f`。源码比较固定到本次快照；没有运行付费模型、订单测试、全套回归或生产写操作。没有业务代码变更，因此未追加产品changelog。

证据目录：[development-release-audit-20261221](../artifacts/audits/development-release-audit-20261221/)。主要文件：`local-inventory.json`、`production.json`、`production-source-hashes.json`、`source-comparison.json`、`history-attribution.json`、`runtime-metadata.json`、两份sessions索引、`reflog-equivalence.json`，以及选定生产源码与差异。证据含本地路径及开发会话摘要，供本机审阅，不建议不筛选地提交全部证据。
