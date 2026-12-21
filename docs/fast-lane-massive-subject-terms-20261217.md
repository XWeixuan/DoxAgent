# Fast Lane ticker Massive 直接公司召回整改

2026-12-17，生产十二个 Fast Lane ticker 全量核对及配置已完成。本次更新监测词版本，Bus 按现有版本机制读取，无需重建镜像或重启容器。未重放历史消息，未进行模型调用。

## 当前生效口径，按用户反馈修订

本轮将原有八个 ticker 的 Massive 规则恢复为第一次调整前 before.private.json 中的原值。生产逐项比较全部一致，发布新版本至 revision 4，未回拨历史版本。原有八项的股票代码上下文要求亦按原规则保留，没有另行重设计。

ANNX、ORKA、MNOV、BIOA 更新至 revision 2，名称和代码规则 field=all，标题、摘要或正文任一字段命中即可召回。ANNX、ORKA、MNOV、BIOA 的独立大写代码不要求 $、交易所或 ticker 前缀；带 $ 的代码支持大小写。保留完整词边界，避免单词子串误匹配。公司全称和简称不区分大小写。允许摘要中单独出现公司身份或代码。

四源 48 条绑定、普通监测词和运行状态均保留。本次配置脚本的持续更新范围缩小为四个新增 ticker，原八项定义供历史测试和核对使用，不再由 configure 重写。58 项专项测试通过，Ruff 检查通过。生产验证十二项摘要股票代码均可召回，新增四项裸代码均可召回。

回退前备份为 before-restore.private.json，最新验收为 revised-accepted.json，均位于此前的私有生产验收目录。下文为前一版本的调查和实现记录，其中“仅标题或正文”和新增的歧义限制已被本节取代。

## 前一版本记录

## 排查结果

旧脚本仅覆盖 CGEM、GPCR、PRAX、RGNX、XENE、ABSI、IVA、KOD 八个 ticker。生产八个均为 revision 2，Massive 规则已经是直接公司名称或股票代码，并未使用宽泛行业词。但 field=all 同时匹配 title、summary、body，与本次要求仅标题或正文不一致。

ANNX、ORKA、MNOV、BIOA 没有生产监测词，四个 newswire 绑定均关闭。Fast Lane 来源白名单准入和 Massive 分发召回是两层独立配置，上一轮仅添加来源不会自动补齐 ticker 的监测词。

## 当前规则

|ticker|名称及可靠变体|裸代码策略|
|---|---|---|
|CGEM|Cullinan Therapeutics、Cullinan Oncology|大写完整代码可匹配|
|GPCR|Structure Therapeutics、Structure Therapeutic、Structure Tx|仅带股票上下文|
|PRAX|Praxis Precision Medicines、Praxis Precision|大写完整代码可匹配，PRAX-944 不匹配|
|RGNX|REGENXBIO、RegenX Bio、RegenX Biosciences|大写完整代码可匹配|
|XENE|Xenon Pharmaceuticals、Xenon Pharma|大写完整代码可匹配|
|ABSI|Absci、AbSci、Absci Corporation、Absci Corp|仅带股票上下文，排除 ABSI 指数|
|IVA|Inventiva、INVENTIVA、Inventiva Pharma、Inventiva S.A.|仅带股票上下文，排除 IVA 税及普通小写词|
|KOD|Kodiak Sciences|仅带股票上下文，排除 KOD 酶和 Kodiak Robotics|
|ANNX|Annexon、Annexon Biosciences|大写完整代码可匹配|
|ORKA|Oruka、Oruka Therapeutics|仅带股票上下文，排除 ORKA-001 产品编号|
|MNOV|MediciNova、Medici Nova、Medici-Nova|大写完整代码可匹配|
|BIOA|BioAge、BIOAGE、BioAge Labs|大写完整代码可匹配，普通小写 bioage 不匹配|

股票上下文支持 $、NASDAQ/NYSE:、ticker、trading symbol、stock symbol。代码带完整边界，避免子串和带连字符的产品编号。易歧义的代码没有直接大小写放宽。Oruka、BioAge 的单词简称采用指定大小写，其他大多数完整多词名称不区分大小写。Inc、Corp 等法律后缀可跟随匹配到的公司身份。

仅在 title 或 body 独立匹配，不匹配摘要，不拼接标题和正文凑成公司身份。未使用 Intel、SNOW、疾病、行业、竞品或单独产品名作为这些 ticker 的召回词。Intel/SNOW 本身不属于生产 Fast Lane 十二项名单，本次没有更改 INTC/SNOW 的规则。

公司名称依据与旧规则交叉核对，并核对新增四家公司官方身份：
- [Annexon 官方 IR](https://ir.annexonbio.com/) 与 [公司官网](https://annexonbio.com/)
- [Oruka 官方 IR](https://ir.orukatx.com/) 与 [公司官网](https://orukatx.com/)
- [MediciNova 官方 IR](https://investors.medicinova.com/)
- [BioAge 官方 IR](https://ir.bioagelabs.com/) 与 [公司官网](https://bioagelabs.com/)

词法直接提及并不保证每篇都是以该公司为主体。例如正文中的合作伙伴名单或引用仍可能命中。短代码和普通词冲突不可完全消除，因此有歧义时优先使用公司全称和带股票语境的代码，存在刻意的召回率取舍。

## 生产变更

原八个 ticker 更新至 revision 3，只修改 massive_l2，普通 l1_concepts、l2、definition、x_accounts 均保留。新增四个 ticker 建立 revision 1，以公司身份补建必要的英文 L1、L2 和 Massive 规则，未添加行业主题。开启它们已有的 16 条四源绑定，现在共 48 条全部 enabled 且 polling.enabled。新增 ticker 的其他 Massive 来源绑定仍关闭。

massive_l2 是 ticker 级共用规则，因此原八个 ticker 在其他已经启用的 Massive 来源上也会应用相同的直接身份筛选。未改变普通 BY_SEARCH / BY_DISTRIBUTION 的既有规则。

使用 repository.atomic_intake 和 MonitoringTermsService.apply，在同一 Bus 事务中提交十二项监测词及绑定更改，版本 CAS 防止覆盖并发词表。私有备份和验收回执位于生产 /data/runtime/acceptance/fast-lane-subject-20261217/，before.private.json 保留修前词表、绑定及运行状态。配置差异校验确认其他 ticker 词表、来源全局配置、全部 ticker 运行状态、原八项普通监测词均不变。

生产逐项使用实际 MonitoringTermsService 及 massive_relevant 验证所有 ticker 的正文股票代码可召回，摘要单独命中和无关 Intel/SNOW 消息被拒绝，48 条绑定全部启用。幂等预检无变更。心跳正常、无准入降级。历史消息与订单未重放。

## 验证与限制

新增回归覆盖名称、代码边界、歧义反例、标题/正文范围、摘要排除、四项缺词补建、仅开启指定绑定、幂等性，以及最后一项失败时整个事务回滚。脚本和测试通过 Ruff 检查。

扩展检查中 test_message_bus_monitoring_terms.py::test_terms_revision_language_and_search_plans 因旧 fixture 缺 massive_l2/en 报 MASSIVE_TERMS_MISSING。该测试调用的运行库和测试文件本次均未修改，未据此放宽现有生产准入校验。本次相关专项测试 64 项通过。可选扩展分发套件未完成全绿，按首个失败单独复测，test_binding_extra_relevance.py::test_real_live_publication_and_first_layer_model_is_unchanged[regex-False] 同样因 fixture 缺 massive_l2/en 在调用未修改的 MonitoringTermsService.apply 时失败。该普通分发测试没有调用本次配置脚本。保留这些失败，未修改无关测试或放宽生产校验。

回退可读取 before.private.json，经原词表版本接口对有旧词表的 ticker 发布新修订，并按备份恢复四源绑定。新增四项如需停用，应先恢复其原关闭绑定，保留审计版本。不要直接覆盖数据库文件或回拨 current_revision。此次没有等待自然新稿，真实新闻召回率及误报率仍需样本观察。
