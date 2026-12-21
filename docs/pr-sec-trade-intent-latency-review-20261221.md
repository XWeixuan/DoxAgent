# 优化后 Press Release／SEC 交易意图全量时效复盘

> 当前状态补充：本文为冻结历史样本复盘，不能将所有历史异常视为当前未修。已逐项核对实际生产版本及新增自然交易，见[当前生产状态核对](pr-sec-latency-current-production-status-20261221.md)。

审计日期：北京时间2026-12-21。时间线默认UTC；北京时间=UTC+8。**全程只读生产业务数据**，仅运行有界历史行情/公开网页取证；未更改配置、部署、重启、补发消息、调用模型或下单。

## 1. 结论

本轮**不能判为全部符合预期**。5份SEC自然样本的命中轮未重现十秒级本地source等待，Latest也贡献了实际首捕；但“首发后数秒可靠捕获并迅速执行”的整体目标尚未实现。主要问题有：

- **披露源与采集源不同步**：11篇可核对的IR原生秒级字段显示，发行人官网发布标记比Newswire晚16～86秒。采集器抓官网只用数秒，不等于首发到发现只用数秒。LAES两篇官网字段甚至晚约10小时。
- **配置覆盖缺口**：ANNX和ORKA的GNW绑定在事件时明确禁用，不能把这3篇没有GNW记录归咎于上游漏发。KOD两篇PR Newswire稿件中，原PRN通道均未见匹配记录；Synoptic只见增发稿，未见PEAK稿，不能当作稳定备份。
- **明确的本地延时仍在**：PRAX有6.745秒“列表返回→Capture提交”，ANNX有3.367秒，主要不在正文网络下载。四条Fast相关路径实际提交的意图，Executor接纳→SUBMITTING为6.615～8.420秒；抓取→提交中的非SDK墙钟合计12.781～15.809秒，占37.9%～57.7%。
- **执行连接失败实证**：KOD PEAK、ABSI首笔意图记录IBKR_HANDSHAKE_TIMEOUT，分别在意图后138.779、211.399秒放弃，未生成主腿订单尝试。不能将它们计作成功下单或零执行延时。
- **IBKR时间戳失真是实证问题**：102条仅有一个input revision的相关IBKR记录中，18条保存的first_seen比原始callback早超过1秒，最大19.085秒。ANNX与ORKA增发所谓提前10秒的优势不成立；真实回调分别为发布标记后0.469／0.609秒。正文已收到后仍有数秒才Capture的本地窗口。
- **SEC正文完整性与观测边界**：ABSI材料图片需OCR，结果PARTIAL、Case正文为空但仍有Fast意图；需审查其准入。没有证据证明Index重复下载：生产代码兼容.htm/.html，缓存命中也写direct attempt，不能把该记录当额外HTTP。
- **真正的首发源可能更早**：FCC批准在发行人16:10 ET通稿前近2小时已传播；独立收录秒字段19:17:44Z到Dox最早发现仍差227.067秒。官网metadata不能统一当全球首次公众可读时刻。

## 2. 范围、分母与方法

以优先级版本上线 **2026-12-10T18:52:53+00:00** 为起点，冻结截点 **2026-12-21T11:15:34.999106+00:00**。扫描`trade_intents`命名空间全部 **245** 条，取得窗口内 **49条意图**，不是挑选典型案例。与`runtime_v2_trade_records`交叉核对的38个Case全部已包含；其余11条为当日禁交易意图。

公司PR／SEC主样本为 **46条相关意图、16个独立披露事件**：15个公司PR事件＋1个独立S-3MEF事件。另复盘1条ONDS政府合同公告，独立列对照，不混入公司PR源统计；其余2条为HIMS评级与PRAX复牌通知，不属于原始PR／SEC披露。49条均已检查。

取得49/49 Case及其来源、阶段/Job、执行账本；按每Case的观察时点前15分钟至后20分钟取得关联Ticker候选article，再取窗口并集，共 **267个候选article**。逐条标题/主体/正文及accession关联，保存`matched_articles.csv`；相邻但无关的律师公告、Microchip稿、其他发行人PR等不计覆盖。多个Case使某些事件的并集窗口超过20分钟；“未见”只针对这些已核对窗口，不能冒充全市场/全历史零覆盖。

跨源复盘包含未建Case、被合并/去重、未交易及当日禁交易的相关记录。IBKR采用逐消息原始`acquisition_received_at=callback_at`；其他源采用保存的`listing_received_at`/观察边界。另保留数据库first_seen，明确其与实际回调的差异。正文完成、Stream可消费、Case、意图、Executor接纳、提交分别计算；不以Case建立替代抓取，也不以EXECUTION_ACCEPTED替代下单。多revision的article最新输入不自动等于最初版本，本报告将其单列限制。

公开网页取证保存29份首轮响应、6份补充响应、3份政府公告对照响应及1份额外尝试（共39次请求，36个200、1个410、2个403），保留HTML压缩原件、哈希、JSON-LD；拒绝/无正文响应不算成功取证，另以web search/open交叉核对。另保存SEC Submissions及核对文件。对6个时点不清/冲突事件取历史成交tick，对其中5个取BID_ASK，并按纠正后的LAES/FCC秒时点补2个盘口窗口：实际10份成交分页＋7份盘口分页回包，共17份，不新增生产订阅；历史窗口内无有效成交保留为空。

P50/P90/P95采用有序样本的线性插值分位数；分位数只针对已捕获且可比样本，未覆盖不填0，小样本不推断全市场稳定性。

### 时间证据等级

1. 发行人／原始Newswire的秒级原生字段：是**发布标记**的强证据，仍不是当时公众HTTP首次成功快照。`:00`也可能是分钟精度补零。
2. SEC acceptance/index：受理秒级时间可靠，**受理不等于对外已可见**；无该稿首次公开成功响应时不能全归SEC。
3. 独立转载/收录时间：支持至少在某时已传播，不能将转载时间倒写成发行人首次发布时间。
4. tick：定位可观测盘口/成交变化，**不等于公告发布时间，也不能证明变化由该公告唯一导致**。盘后无tick不代表未披露；历史tick为秒级且同秒排序/跨市场条件有限。

供应商网页发布时钟与本地回调时钟没有独立校准；“0.469秒”是两个保存字段的差，不能扩张为经授时校准的全球首次公开SLA。原始分钟展示／`:00`字段的精度在结论中保留。

## 3. 逐事件首发证据与跨源发现

下表为**原始Newswire发布标记**到各通道首个相关记录的秒差，不是所有事件已确认的“全球首次可读延时”。包含部分事实快讯、分段稿和相关转载；不将快讯视为已经具备完整公告。IBKR列均已按原始callback纠偏；负数原样保留并解释。`—`为窗口内未见匹配，不自动等于采集失败；SEC后续披露另列。

| 事件／意图数 | Newswire参考UTC | IBKR个股 | BroadTape | 官方IR | GNW | Synoptic |
|---|---|---:|---:|---:|---:|---:|
| ABSI HEADLINE读数 / 2 | 12-15T12:00:00 | 1046.663 | — | 20.425 | 67.872 | — |
| ANNX ARCHER II / 4 | 12-15T21:01:00 | 0.469 | — | 67.011 | — | — |
| KOD PEAK读数 / 1 | 12-15T11:42:00 | — | — | 57.996 | — | — |
| KOD增发 / 4 | 12-15T22:50:00 | 59.450 | 59.327 | 90.330 | — | 68.854 |
| LAES营收指引 / 1 | 12-10T22:45:00 | -656.956 | 0.919 | — | 82.722 | — |
| LAES增发 / 1 | 12-16T02:10:20 | 0.953 | 1.001 | — | 93.905 | — |
| MU季度业绩 / 11 | 12-17T21:01:00 | 125.139 | 126.184 | 516.832 | 135.308 | — |
| ORKA Week52读数 / 1 | 12-14T12:00:00 | — | — | 55.559 | — | — |
| ORKA拟增发 / 2 | 12-14T21:50:57 | 0.609 | — | 58.274 | — | — |
| PRAX监管更新 / 6 | 12-15T23:00:00 | 0.842 | 0.817 | 25.465 | 97.723 | — |
| RKLB／Viasat合同 / 2 | 12-14T13:30:00 | — | — | 54.060 | 67.836 | — |
| RKLB／Iridium FCC批准 / 4 | 12-15T21:10:00 | 18.534 | 18.793 | 38.766 | 67.338 | — |
| USAR增发及后续8-K / 4 | 12-14T14:00:00 | — | — | 48.507 | 174.076 | — |
| USAR资本计划 / 1 | 12-14T14:10:00 | — | — | 54.419 | 112.756 | — |
| XENE X-NOVA2读数 / 1 | 12-16T12:00:00 | — | — | — | 142.970 | — |

**重要**：LAES指引的−656.956秒来自22:34:03.044205收到的营收快讯；存档完整PR个股回调为22:45:01.302503，BroadTape为22:45:00.918607，不能说完整PR提前11分钟。该个股article为revision 2，不能用其latest输入单独证明初始回调；已确认的早期信号仅为营收快讯。RKLB FCC表内IR等相对21:10发行人通稿；该审批在19:17:44Z已出现独立收录，必须另外按更早披露评估。

### 原生IR发布字段：本地抓取快，官网本身可能晚

| 事件 | 原生datePublished（UTC） | IR发现 | 发布字段→发现(s) | 相对Newswire字段的官网晚发(s) |
|---|---|---|---:|---:|
| ABSI HEADLINE读数 | 2026-12-15T12:00:16+00:00 | 12:00:20.425359 | 4.425 | 16.000 |
| ANNX ARCHER II | 2026-12-15T21:01:49+00:00 | 21:02:07.011440 | 18.011 | 49.000 |
| KOD PEAK读数 | 2026-12-15T11:42:56+00:00 | 11:42:57.995504 | 1.996 | 56.000 |
| KOD增发 | 2026-12-15T22:51:26+00:00 | 22:51:30.329896 | 4.330 | 86.000 |
| ORKA Week52读数 | 2026-12-14T12:00:44+00:00 | 12:00:55.559467 | 11.559 | 44.000 |
| ORKA拟增发 | 2026-12-14T21:51:39+00:00 | 21:51:55.273625 | 16.274 | 42.000 |
| PRAX监管更新 | 2026-12-15T23:00:22+00:00 | 23:00:25.464639 | 3.465 | 22.000 |
| RKLB／Viasat合同 | 2026-12-14T13:30:39+00:00 | 13:30:54.060056 | 15.060 | 39.000 |
| RKLB／Iridium FCC批准 | 2026-12-15T21:10:30+00:00 | 21:10:38.765563 | 8.766 | 30.000 |
| USAR增发及后续8-K | 2026-12-14T14:00:46+00:00 | 14:00:48.506651 | 2.507 | 46.000 |
| USAR资本计划 | 2026-12-14T14:10:52+00:00 | 14:10:54.419283 | 2.419 | 52.000 |

以上11篇原生IR字段可比样本，本地字段→发现P50/P90/P95为 **4.425 / 16.274 / 17.143秒**。这是官网自身时点口径，不是首发到发现。KOD端点历史目标2秒、ANNX/ORKA等20秒，不能拿统一绑定概览20秒覆盖所有端点，也不能据单次字段差证明每轮页面新鲜。

Micron官网新Q4页JSON-LD为`2026-12-17T15:01:00Z`，备用官网NIR为`16:01:39-0500`（21:01:39Z），GNW为21:01:00Z。新页字面值相差6小时；不能硬算官网采集迟到6小时。以GNW参考，IR首捕21:09:36.831833，差516.832秒，且明显晚于其他通道，属于需要专项核查的覆盖/刷新问题；现有记录不能精确证明何时新Q4页面首次可读。

## 4. 每个独立事件的披露证据结论

### ABSI HEADLINE读数（2条意图）

GNW标记12:00:00；官网12:00:16；IR首捕20.425，官网发布字段后4.425秒。GNW首捕67.872秒。IBKR相关稿到12:17:26才集中出现，超过17分钟，形态类似晚到/回放，但无当时连接日志不能断言重连为唯一原因。后续SEC12:03:08受理，不应把其与12:00PR的219.969秒差全部算成SEC采集迟到。

证据：[页面证据1](https://investors.absci.com/news-releases/news-release-details/absci-announces-positive-interim-proof-concept-phase-12a-data)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/15/3421412/0/en/absci-announces-positive-interim-proof-of-concept-phase-1-2a-data-from-the-headline-trial-of-abs-201-in-pattern-hair-loss.html)。

### ANNX ARCHER II（4条意图）

GNW标记21:01:00，官网21:01:49。IBKR真实原始回调21:01:00.468793，仅晚0.469秒；数据库first_seen21:00:49.182713早于回调11.286秒，是观测字段问题，不能宣称供应商提前十秒。盘口与成交在21:01:00这一秒明显下移，与真实回调相符。SDK正文21:01:01.125743已经就绪，但Capture21:01:08.175340才提交，正文后还有7.049597秒本地窗口。IR21:02:07.011才发现，GNW历史Binding禁用。

证据：[页面证据1](https://ir.annexonbio.com/news-releases/news-release-details/annexon-announces-vonaprument-phase-3-archer-ii-trial-geographic)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/15/3422135/0/en/annexon-announces-vonaprument-phase-3-archer-ii-trial-in-geographic-atrophy-continues-to-month-24-primary-endpoint.html)。

### KOD PEAK读数（1条意图）

原始PRN标记11:42:00，dateModified为11:42:52；发行人官网11:42:56。IR11:42:57.995504发现，贴近官网但比Newswire标记晚57.996秒。盘口11:43:03从123/123.66快速变成123/129.11，成交11:43:07出现明显上移；这是重定价证据，不是证明PR恰在43:03披露。意图11:43:08.964后因握手失败未下单。PRN/Synoptic在该次已启用，却未见匹配稿。

证据：[页面证据1](https://ir.kodiak.com/news-releases/news-release-details/keyzelodytm-ksi-101-meets-primary-and-key-secondary-endpoints)；[页面证据2](https://www.prnewswire.com/news-releases/keyzelody-ksi-101-meets-primary-and-key-secondary-endpoints-in-phase-3-peak-study-in-patients-with-macular-edema-secondary-to-inflammation-mesi-demonstrating-a-potential-new-intravitreal-biologic-therapy-with-a-fast-and-powe-302967743.html)。

### KOD增发（4条意图）

PRN标记22:50:00，dateModified22:51:17，官网22:51:26。IBKR真实回调22:50:59.450487（59.450秒），BroadTape59.327秒，Synoptic68.854秒、IR90.330秒。数据库个股first_seen42.793500不能用作真实发现。Synoptic Preview实测未领先IBKR；扣除声明10秒后58.854秒的估算比BroadTape早约0.473秒，但不是付费版实测。其内部createdAt=22:50:58.721，至本地收到为10.133秒：多数发布标记差已经发生在Synoptic createdAt之前，不能期待只去掉Preview十秒就变成原发数秒送达。Preview正文仅4000字符、synoptic_complete=false；随后BODY真实HTTP235ms、整个BODY阶段0.324秒，FULL在22:51:09.427468就绪，不能说标题一到完整正文就已齐备。

证据：[页面证据1](https://ir.kodiak.com/news-releases/news-release-details/kodiak-sciences-announces-proposed-public-offering-common-0)；[页面证据2](https://www.prnewswire.com/news-releases/kodiak-sciences-announces-proposed-public-offering-of-common-stock-302968468.html)。

### LAES营收指引（1条意图）

GNW完整稿标记22:45:00，但营收最低28.5M的Dow Jones快讯真实回调22:34:03.044205，比完整稿标记早10分56.956秒。独立网站/搜索未找到提前信号的原始公众秒级快照；SEC对应6-K次日15:33:13才受理。官网JSON-LD标记次日08:29:32Z，比GNW晚9小时44分32秒，因此早期窗口内无IR不能直接判采集器漏稿。22:30—22:36有303笔有效成交，22:33这一分钟有9条盘口；另补22:33:50—22:34:20，4条有效盘口在快讯前后均为3.44/3.46，仅数量变动。未能定位唯一持续重定价，全球首次披露秒仍未定准。

证据：[页面证据1](https://www.globenewswire.com/news-release/2026/12/10/3419693/0/en/sealsq-expects-fy2026-revenue-of-at-least-28-5-million-increasing-by-56-as-compared-to-fy2025-announced-initial-fy2027-guidance-with-revenue-expected-to-be-between-45-million-and-5.html)；[页面证据2](https://www.sealsq.com/investors/news-releases/sealsq-expects-fy2026-revenue-of-at-least-28.5-million-increasing-by-56-as-compared-to-fy2025)；[页面证据3](https://www.sec.gov/Archives/edgar/data/1951222/000121390026128714/ea031520701ex99-1.htm)。

### LAES增发（1条意图）

GNW原生字段为12月16日02:10:20Z（美国12月15日21:10:20），IBKR真实回调02:10:20.952889，差0.953秒；BroadTape差1.001秒，GNW采集差93.905秒。官网JSON-LD为12:49:04Z，比GNW晚10小时38分44秒，本窗口无官网稿不足以证明漏采。其SEC6-K在12月17日14:43:09受理，是后续法律披露。

证据：[页面证据1](https://www.globenewswire.com/news-release/2026/12/16/3422310/0/en/sealsq-announces-150-0-million-registered-direct-offering.html)；[页面证据2](https://www.sealsq.com/investors/news-releases/sealsq-announces-150.0-million-registered-direct-offering)。

### MU季度业绩（11条意图）

GNW21:01:00，备用官网21:01:39，官网PDF同为16:01 ET。IBKR首个业绩快讯真实回调21:03:05.139392，即125.139秒后；完整Press Release标题回调21:03:06.128557，GNW采集21:03:15.307586，IR21:09:36.831833。整个链路并非秒级首发。11条意图均BANNED_TRADE_DAY，无Executor/下单延时可以计算。该8-K仅Items2.02、9.01，现有SEC关注Items范围不含2.02，属于现行范围排除。

证据：[页面证据1](https://investors.micron.com/news/press-release/2026/Micron-Technology-Inc--Reports-Record-Results-for-the-First-Quarter-of-Fiscal-2027/default.aspx)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/17/3424043/14450/en/micron-technology-inc-reports-record-results-for-the-first-quarter-of-fiscal-2027.html)。

### ORKA Week52读数（1条意图）

GNW页面展示07:00 ET，本报告用12:00:00Z作分钟参考；直接HTTP存档403，web open可读，不能将该:00当已确认的原生秒。官网12:00:44、IR12:00:55.559467，即官网字段后11.559秒，离Newswire分钟参考55.559秒。GNW绑定已禁用，IBKR也未见本窗口相关稿。保留source_fast单路含W1与W3，总SDK23秒，与fast_race分开评价。

证据：[页面证据1](https://ir.orukatx.com/news-releases/news-release-details/oruka-therapeutics-announces-positive-week-52-results-everlast)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/14/3420570/0/en/oruka-therapeutics-announces-positive-week-52-results-from-everlast-a-supporting-yearly-dosing-of-orka-001-in-psoriasis-and-phase-3-acceleration.html)。

### ORKA拟增发（2条意图）

GNW原生秒字段21:50:57，IBKR真实回调21:50:57.609494，即晚0.609秒。first_seen21:50:47.680074比该回调早9.929秒，不能据此报告供应商提前9秒。SDK正文21:50:57.989952就绪、Capture58.536605提交。成交与盘口返回样本第一批集中于21:50:57并从109附近降至106附近；缺事件前有效基线，只能确认该秒附近已重定价。21:34:27的424B5已查原文：是原ATM计划补充/减少额度，不是本次承销增发，不能混作同一首发。

证据：[页面证据1](https://ir.orukatx.com/news-releases/news-release-details/oruka-therapeutics-announces-proposed-500-million-public)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/14/3421210/0/en/oruka-therapeutics-announces-proposed-500-million-public-offering-of-its-common-stock.html)。

### ORKA S-3MEF（1条意图）

SEC index和Submissions均确认12月16日02:37:18Z受理，InvestorsHub02:40:06.354发现，受理差168.354秒，意图02:41:04.512827。S-3MEF不在本轮SEC既有FORMS白名单，所以不是Latest承诺覆盖后随机丢稿，而是政策范围缺口。请求02:35—02:41历史成交实际返回下一交易时段数据，窗口内有效成交为0，不能反推重定价或公告首发。

证据：[页面证据1](https://www.sec.gov/Archives/edgar/data/907654/000121390026129874/0001213900-26-129874-index.html)。

### PRAX监管更新（6条意图）

GNW23:00:00，IBKR真实回调23:00:00.842458、BroadTape00.816967，确有亚秒级首捕。官网字段23:00:22，IR23:00:25.464639，GNW采集23:01:37.722845。22:55停牌、23:30复牌不能替代公告时点。IR收到后还有6.745秒Capture提交前组合窗口；IBKR虽最早到达，其对应普通路径也不能等同IR的fast_race编排。

证据：[页面证据1](https://investor.praxismedicines.com/news-releases/news-release-details/praxis-precision-medicines-provides-regulatory-and-clinical)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/15/3422233/0/en/praxis-precision-medicines-provides-regulatory-and-clinical-update.html)。

### RKLB／Viasat合同（2条意图）

Rocket Lab与合同对手Viasat的原始GNW稿均标记13:30:00；两篇内容相关但不应假装完全同稿。Rocket Lab官网13:30:39，IR13:30:54.060056；GNW对手稿13:31:07.835542先于发行人GNW稿13:31:23.441745。整体首捕仍晚于首发54.060秒。

证据：[页面证据1](https://investors.rocketlabcorp.com/news-releases/news-release-details/rocket-lab-selected-viasat-build-160-satellite-buses-equatys)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/14/3420699/0/en/viasat-selects-rocket-lab-to-provide-satellite-buses-for-equatys-constellation.html)；[页面证据3](https://www.globenewswire.com/news-release/2026/12/14/3420701/0/en/rocket-lab-selected-by-viasat-to-build-160-satellite-buses-for-equatys-global-direct-to-device-and-advanced-mss-connectivity-constellation.html)。

### RKLB／Iridium FCC批准（4条意图）

FCC原始公告/Order属于更早披露源，发行人21:10通稿为后续披露。独立Newsfilter原始HTML的time datetime为2026-12-15T14:17:44.000-05:00，即19:17:44Z；Light Reading标记14:17 ET交叉支持。它是独立收录标记，不能冒充FCC原生发布秒；FCC页取证受限，未确定其原生发布秒。Dox最早相关Investing19:21:31.067，比独立收录晚227.067秒；发行人IR到21:10:38.765才发现，从该收录标记算已晚1小时52分54.766秒。19:16—19:22有4,906笔成交、早期窗口639条盘口；补取19:17:30—19:18:00的928条有效盘口，19:17:44约57.87/57.90，19:18:00约57.94/57.98。存在连续小幅上移，不能从中唯一确定FCC首发触发的离散重定价秒。

证据：[页面证据1](https://investors.rocketlabcorp.com/news-releases/news-release-details/fcc-approves-rocket-labs-acquisition-iridium-communications)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/15/3422149/0/en/fcc-approves-rocket-lab-s-acquisition-of-iridium-communications.html)；[页面证据3](https://www.fcc.gov/document/fcc-approves-rl-spaces-8-billion-acquisition-iridium-0)；[页面证据4](https://newsfilter.io/articles/fcc-approves-rl-spaces-8-billion-acquisition-of-iridium-4aca8d4a621d5bc1aa7ab2bb0b29dc46)；[页面证据5](https://www.lightreading.com/regulatory-politics/fcc-approves-rocket-lab-iridium-deal)。

### USAR增发及后续8-K（4条意图）

GNW14:00:00，官网14:00:46，IR14:00:48.506651；GNW到14:02:54.075660，比IR晚125.569秒。后续424B5受理14:07:38、8-K受理14:29:36，均是之后法律文件；不能把整个半小时称为SEC上游延时。

证据：[页面证据1](https://investors.usare.com/news-releases/news-release-details/usa-rare-earth-announces-equity-offering-3000-million)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/14/3420750/0/en/usa-rare-earth-announces-equity-offering-of-300-0-million.html)。

### USAR资本计划（1条意图）

独立资本计划稿GNW14:10:00，官网14:10:52，IR14:10:54.419283。虽与十分钟前增发稿相互关联，仍保留为不同披露，避免把后稿较快采集误认为已覆盖所有前稿信息。该意图由Barrons晚到副本触发，不代表Barrons是首发。

证据：[页面证据1](https://investors.usare.com/news-releases/news-release-details/usa-rare-earth-announces-fully-funded-2027-capital-plan-leverage)；[页面证据2](https://www.globenewswire.com/news-release/2026/12/14/3420777/0/en/usa-rare-earth-announces-fully-funded-2027-capital-plan-to-leverage-its-unique-position-as-a-heavy-rare-earth-producer-address-acute-heavy-rare-earth-shortages-and-reduce-capital-r.html)。

### XENE X-NOVA2读数（1条意图）

GNW12:00:00，Dox GNW12:02:22.970114首捕，差142.970秒。补查原生官网找到同稿，datePublished=12:00:52Z；IR当时绑定/端点启用但已查窗口无对应article，IBKR也无匹配。与官网十小时后发布的LAES不同，这是需要定位的真实覆盖缺口。没有当时逐轮负响应，尚不能细分为官网列表晚更新、缓存、过滤或采集故障。

证据：[页面证据1](https://www.globenewswire.com/news-release/2026/12/16/3422469/33485/en/xenon-announces-positive-topline-data-from-phase-3-x-nova2-trial-of-azetukalner-in-major-depressive-disorder.html)；[页面证据2](https://investor.xenon-pharma.com/news-releases/news-release-details/xenon-announces-positive-topline-data-phase-3-x-nova2-trial)。

### ONDS政府合同公告对照（1条意图）

来源为政府每日合同汇总，不属于公司PR发行流，但已完整检查，没有从审计中丢弃。生产保存published_at=2026-12-17T22:06:11Z；独立Newsfilter原始HTML time字段为17:06:11−05:00，秒级相符。Dox于22:12:17.405427发现，差**366.405秒**；Case22:12:18.587381、意图22:13:00.949155。原始政府页本次HTTP403，不能证明它在22:06:11第一次公众可读；独立收录已足以证明传播到Dox约慢6分钟。已查候选窗口无其他生产源同事件匹配。该意图是普通路径，不计Fast13条。
同一合同还找到DVIDS官方稿，但其Date Taken为12/14、Date Posted为12/17 19:05（页面未给明确时区）；不可把素材日期当提前三天披露，也不据模糊时区倒推出更早首发。政府稿的366秒差未细分为列表刷新、缓存或采集故障，缺当时逐轮负响应。
证据：[政府合同原页](https://www.war.gov/News/Contracts/Contract/Article/4680880/contracts-for-dec-17-2026/)；[独立秒级收录](https://newsfilter.io/articles/contracts-for-dec-17-2026-17a4110389bf5bbba487631182a57579)；[DVIDS官方稿](https://www.dvidshub.net/news/581419/jiatf-401-sustains-c-uas-marketplace-momentum-awards-500m-idiq-contract-dzyne-technologies)。

## 5. 覆盖与时效是否达到预期

这里的分母是**本次15个PR事件**，不是全市场新闻；样本本来就由交易意图筛出，不能以Dox总覆盖15/15宣称全市场召回100%。不同Newswire并不承诺转载另一家Newswire的稿件，先按分发范围、历史Binding和实际记录分层。

| 通道 | 本样本观察覆盖 | 约束与结论 |
|---|---:|---|
| 官方IR | 12/15 | LAES两稿官网字段晚约10小时，早期无稿不直接判漏；XENE官网52秒有标记却未见；MU明显晚 |
| GNW | 10/13个GNW事件 | 另外ANNX、ORKA两稿共3事件历史绑定禁用；已启用的10/10有记录，但大量一分钟以上，不是秒级Fast源 |
| IBKR个股 | 9/15相关事件 | 有PRAX、LAES增发的亚秒首捕，也有ABSI17分钟、MU约2分钟晚到；不能以单次优势推定稳定领先 |
| IBKR BroadTape Press | 6/15 | 纠正个股时间戳后，部分完整PR可领先个股数十至数百毫秒；没有数秒级稳定优势证据 |
| Synoptic PRN Preview | 1/2个PRN事件 | KOD增发有稿，PEAK未见；增发实测68.854秒，扣10秒仍约58.854秒，不能当正式接口实测 |
| 原prnewswire_massive | 0/2个PRN事件 | 两篇KOD当时启用但无匹配article；没有负响应/过滤回执，无法细分站点上游、采集和关联层原因 |
| HeliusOne | 不给生产覆盖率 | 本次源目录/绑定历史导出未定位已投产的该通道；此前试用测试不是持续生产接入承诺 |

GNW按独立事件首捕（同事件多个发行主体稿取最早相关稿）相对其发布标记P50/P90/P95：**95.814 / 146.081 / 160.078秒**，n=10。这是条件于已观察到稿件的时效，未见/禁用不能作为0秒加入分位数。实际metadata存在`rss_parallel`与`http_listing`两种路径；不能从现有默认配置倒推某条历史消息一定走哪条路径。

所有采集源的完整匹配URL、内容类型、发现时刻、正文结果和delivery状态见`matched_articles.csv/json`；历史enable、版本和endpoint参数见`history.json`、`event_metrics.json`。当前健康和小时累计请求不能补出当时逐轮列表是否含稿；对未见稿只能明确证据缺口，不能编造固定CDN TTL或任意把延时都算上游。

### 5.1 条件时效分位数与首捕贡献

| 通道／计时内容 | 已观察事件n | P50 / P90 / P95(s) | 最大值(s) |
|---|---:|---:|---:|
| 官方IR，相关PR | 12 | 54.989 / 87.998 / 282.256 | 516.832 |
| GNW，相关PR | 10 | 95.814 / 146.081 / 160.078 | 174.076 |
| IBKR个股，Press Release标题 | 9 | 1.303 / 310.235 / 678.449 | 1046.663 |
| BroadTape，Press Release标题 | 6 | 9.897 / 92.755 / 109.469 | 126.184 |
| Synoptic Preview，相关PR | 1 | 68.854 / 68.854 / 68.854 | 68.854 |

这些是Newswire发布标记口径。IBKR用Press Release前缀，排除财务数字快讯；LAES指引完整稿采用所留revision 2，不虚构其首版精确时间。RKLB FCC仍是后发企业通稿口径，不能代表真正审批首发延时。
本样本15个PR事件，最早相关生产捕获：IR **6/15**、IBKR个股 **5/15**、BroadTape **2/15**、Investing **1/15**、GNW **1/15**。这是事件相关内容的首捕贡献，部分为短快讯／不同主体稿／监管转载，不能冒充逐字同稿胜率。
六个同时有个股与BroadTape完整PR的事件中，严格可比且均只保留一个input revision的4个：BroadTape在KOD增发早0.124秒、PRAX早0.025秒，在LAES增发晚0.048秒、MU晚0.055秒（2胜2负）。另两例个股已有revision更新，现存版本分别晚BroadTape约0.384／0.201秒，不能当精确首版输赢。**目前证据支持轻量冗余/覆盖价值，不支持BroadTape能够稳定解决数十秒上游延时。**
未取得付费订阅前后同步对照；不能将这批0.5秒正样本或ABSI17分钟迟到，直接归因于$78订阅升级/无价值。
### 5.2 IBKR真实回调与失真的first_seen

在236条已语义关联article中有109条IBKR记录，全部保留原始callback；102条只有一个input revision，其中18条first_seen比callback早超过1秒（最大19.085秒）。其余多revision记录还有“初版first_seen对比更新版callback”的语义差异，不能把最大30分钟差也算同一bug。以下三个单revision样本可以排除这种更新混淆：

| 事件 | 存储first_seen | 逐稿callback | SDK正文就绪 | Capture提交 | callback→Capture(s) | 正文就绪后→Capture(s) |
|---|---|---|---|---|---:|---:|
| ANNX ARCHER II | 21:00:49.182713 | 21:01:00.468793 | 21:01:01.125743 | 21:01:08.175340 | 7.707 | 7.050 |
| KOD增发 | 22:50:42.793500 | 22:50:59.450487 | 22:50:59.851440 | 22:51:00.187389 | 0.737 | 0.336 |
| ORKA拟增发 | 21:50:47.680074 | 21:50:57.609494 | 21:50:57.989952 | 21:50:58.536605 | 0.927 | 0.547 |

机制区分：tickNews回调线程生成callback_at；适配器随后请求新闻正文（reqNewsArticle），受文章槽位、SDK线程与请求发送节流影响，再进入规范化/持久化。`_complete_rows`等正文完成后才交付Capture，所以“新闻头已到”与“Dox有正文可消费”必然不是同一边界。SDK回执已经可以细分部分等待，不能把全部callback→Capture算网络。
ANNX：callback→正文0.657秒；正文完成→Capture **7.050秒**。第二Provider正文21:01:01.360251已到，Capture09.512639才提交，差**8.152秒**。RKLB FCC个股正文19.710933就绪，Capture27.142434，差**7.432秒**；同一份SDK正文被BroadTape复用，后者Capture19.726014，说明个股晚7秒不能全部归IBKR上游或正文下载。
现行`collection_plane/worker.py:on_page`在存在validated listing时优先使用listing.response_received_at，否则用observed_at；IBKR适配器也存在无收据时退回context.requested_at的路径。两者把列表轮次时间带入异步消息观察时间的机制，与存档“first_seen早于实际tick回调”相容。**字段不一致已经证实；历史具体走哪一回退分支、哪段持久化排队占7秒没有完整span，暂不强断唯一代码根因。**
纠偏不会把IBKR亚秒级好样本抹掉，但会撤销ANNX/ORKA所谓负延时；也把原来可能误计为BODY等待的部分，正确分成SDK正文与本地提交窗口。完整逐稿字段见`ibkr_timestamp_audit.json`。

## 6. SEC优化的自然样本验收

本次相关窗口找到5份canonical SEC申报。以下受理时点经公开Submissions/SEC index核对；本表是“受理→发现”，不是已证明的“首次公开→发现”。

| 申报 | 受理UTC | 首次发现UTC | 秒差 | 首捕入口证据 | 单BODY任务/结果 |
|---|---|---|---:|---|---|
| Absci Corp 8-K | 12:03:08 | 12:03:39.969137 | 31.969 | atom | 1 / PARTIAL |
| Annexon, Inc. 8-K | 21:06:02 | 21:06:56.130139 | 54.130 | Submissions | 1 / FULL |
| Rocket Lab Corp 8-K | 21:28:13 | 21:28:35.535248 | 22.535 | html | 1 / FULL |
| USA Rare Earth, Inc. 424B5 | 14:07:38 | 14:08:05.024228 | 27.024 | atom | 1 / FULL |
| USA Rare Earth, Inc. 8-K | 14:29:36 | 14:30:14.025220 | 38.025 | atom | 1 / FULL |

- 4/5自然申报的首份保存输入来自Latest（Atom3、HTML1），ANNX为Submissions。说明新入口已经有自然业务作用；**不是4/5受控对照胜率**。三路同稿按canonical身份合并，后到入口的独立时刻未保留，不能计算它们各自的P50或准确领先秒数。
- 5稿受理→发现22.535～54.130秒，P50为31.969秒。命中轮实际发送→响应分别约2.540秒、0.016秒、0.392秒、0.390秒、2.342秒；source wait均0，全局rate wait仅5.363～248.397ms。**未重现旧LAES那种十秒级本地source排队**。其余受理后的窗口混合公开分发/入口更新/前轮采样，缺历史逐轮负响应，不能全归SEC。
- 4个Latest先捕输入均保存有效Index HTML（约8～20KB）。实际生产`SecBodyReader.extract`已接受同accession的.htm/.html两种后缀，四份都满足缓存复用条件；`attempts`里的direct Index记录在命中缓存时也会生成，不能据此证明又发了HTTP。没有发现该处复用逻辑回归，也不虚构节约秒数；历史逐稿真实出网次数没有独立传输回执，留作观测限制。
- ABSI为PARTIAL：`sec_material_images_require_ocr`，正文完成记录`succeeded=false`，Case正文长度0，但仍释放Fast交易意图。不能把该例正文1.140秒当FULL成功时效。OCR/部分正文的业务准入需另行审查，不能因追求低延时忽略材料完整性。
- ORKA S-3MEF不在现有FORMS；MU 8-K仅2.02/9.01，不在Items范围。应分别列成政策缺口/有意范围排除，而不是所有缺失都算采集回归。

## 7. 全部Fast相关意图：采集到执行

严格区分 **8条fast_lane/fast_race** 与 **5条保留的source_fast/single配置**。两类冻结配置均为Sol/high/Fast，source_fast仍有W1等步骤，不能当相同竞速编排；本报告不由此推断部署版本落后。其余36条为普通lightweight_sol。SDK时间包含网络/服务侧等待；并行调用取墙钟并集、裁剪到意图释放，不直接相加，也不称为纯GPU推理。若SDK任务尾部与意图释放重叠，残差是已覆盖SDK区间之外的墙钟，不是完整CPU分类。

| 事件／来源 | 模式 | 发现→Case | SDK并集 | Case内非SDK残差 | 意图→Executor | Executor→首次提交 | 结果 |
|---|---|---:|---:|---:|---:|---:|---|
| ABSI HEADLINE读数 / IR | fast_race | 1.763 | 8.656 | 0.711 | 0.775 | — | ENTRY_FAILURE_BUDGET_EXHAUSTED |
| ABSI HEADLINE读数 / SEC | fast_race | 2.065 | 19.097 | 0.707 | 1.086 | — | TICKER_ACTIVE_GROUP |
| ANNX ARCHER II / IR | fast_race | 5.837 | 11.584 | 1.004 | 0.804 | 8.164 | RETRY_BUDGET_EXHAUSTED |
| ANNX ARCHER II / SEC | fast_race | 5.034 | 11.624 | 1.475 | 0.324 | 8.420 | ORDER_FILLED |
| KOD PEAK读数 / IR | fast_race | 1.721 | 8.300 | 0.947 | 0.892 | — | ENTRY_FAILURE_BUDGET_EXHAUSTED |
| KOD增发 / Synoptic | fast_race | 0.993 | 11.393 | 0.885 | 0.804 | — | INSUFFICIENT_MARGIN |
| KOD增发 / IR | fast_race | 2.811 | 8.620 | 3.173 | 1.042 | — | TICKER_ACTIVE_GROUP |
| ORKA Week52读数 / IR | single | 3.539 | 23.000 | 2.804 | 0.324 | 7.346 | ORDER_FILLED |
| PRAX监管更新 / IR | fast_race | 8.846 | 7.457 | 0.787 | 0.845 | — | TICKER_ACTIVE_GROUP |
| RKLB／Viasat合同 / IR | single | 2.756 | 17.183 | 2.800 | 0.610 | 6.615 | ORDER_FILLED |
| RKLB／Iridium FCC批准 / IR | single | 0.805 | 37.822 | 1.443 | 0.997 | — | INSUFFICIENT_MARGIN |
| USAR增发及后续8-K / IR | single | 2.259 | 34.868 | 2.586 | 0.812 | — | PORTFOLIO_CAPACITY_EXHAUSTED |
| USAR增发及后续8-K / SEC | single | 2.882 | 42.153 | 1.608 | 0.338 | — | PORTFOLIO_CAPACITY_EXHAUSTED |

所有秒差均有相应起止边界；“—”是未进入该阶段，不是0。只有4条Fast相关意图有主腿提交记录，另外9条无主腿提交，不能被排除后宣称全部执行很快。`sent_at`是本地持久化SUBMITTING、即将调用broker.submit的边界，不是已测socket首字节或IBKR确认；成交tick秒精度也不能和该微秒字段直接相减。

### 7.1 采集收到后到BODY开始的长窗口

| 例子 | 列表返回 | Capture提交 | BODY开始 | BODY完成 | 已定位窗口 |
|---|---|---|---|---|
| ANNX ARCHER II / IR | 21:02:07.011440 | 21:02:10.378927 | 21:02:10.782814 | 21:02:12.501705 | 开始前3.771s；下载/处理1.719s |
| ANNX ARCHER II / SEC | 21:06:56.130139 | 21:06:59.098476 | 21:06:59.626382 | 21:07:00.654295 | 开始前3.496s；下载/处理1.028s |
| PRAX监管更新 / IR | 23:00:25.464639 | 23:00:32.210033 | 23:00:32.457338 | 23:00:33.947838 | 开始前6.993s；下载/处理1.490s |

PRAX：列表23:00:25.464639返回，Capture23:00:32.210033才提交，**6.745394秒已发生在持久化采集输入之前**；Capture→任务约0.105秒，任务→BODY开始约0.143秒。`admission_wait_ms=0`、deferrals=0，不能把这7秒叫正文准入队列。ANNX IR同段为3.367487秒，随后BODY本身1.718891秒。
源码路径允许适配器返回前处理/补充、normalize_unknown、采集持久化线程/写者等待等发生在该窗口，但本稿未留每个子步骤span。**可以确认是列表返回后、BODY网络前的本地/采集收尾组合窗口；不能仅凭当前代码把全部秒数扣给SQLite锁或HTTP**。这比继续提高SEC 9/s预算更值得专项定位。

其余Fast相关路径也逐项拆开如下；“收到→BODY开始”是组合窗口，不一概命名为队列。下表四列相加应等于上一表的发现→Case，不再与其重复累加。

| 事件／来源 | 收到→BODY开始 | BODY执行 | BODY完成→Bus | Bus→Case |
|---|---:|---:|---:|---:|
| ABSI HEADLINE读数 / IR | 0.308 | 1.088 | 0.141 | 0.226 |
| ABSI HEADLINE读数 / SEC | 0.676 | 1.140 | 0.079 | 0.171 |
| ANNX ARCHER II / IR | 3.771 | 1.719 | 0.132 | 0.214 |
| ANNX ARCHER II / SEC | 3.496 | 1.028 | 0.296 | 0.214 |
| KOD PEAK读数 / IR | 0.258 | 1.197 | 0.128 | 0.139 |
| KOD增发 / Synoptic | 0.250 | 0.324 | 0.227 | 0.193 |
| KOD增发 / IR | 1.122 | 1.374 | 0.086 | 0.229 |
| ORKA Week52读数 / IR | 1.222 | 2.068 | 0.140 | 0.108 |
| PRAX监管更新 / IR | 6.993 | 1.490 | 0.117 | 0.246 |
| RKLB／Viasat合同 / IR | 0.977 | 1.236 | 0.155 | 0.388 |
| RKLB／Iridium FCC批准 / IR | 0.424 | 0.021 | 0.114 | 0.246 |
| USAR增发及后续8-K / IR | 0.361 | 1.306 | 0.132 | 0.459 |
| USAR增发及后续8-K / SEC | 2.018 | 0.536 | 0.285 | 0.043 |

### 7.2 四笔实际提交的执行前阶段

| 事件／来源 | 接纳→盘口门控 | 门控 | 门控后→定价报价 | 报价→对冲规划 | 规划→prepare | prepare→margin | margin→提交 |
|---|---:|---:|---:|---:|---:|---:|---:|
| ANNX ARCHER II / IR | 2.981 | 0.705 | 2.467 | 0.606 | 1.021 | 0.300 | 0.085 |
| ANNX ARCHER II / SEC | 2.062 | 0.760 | 2.562 | 0.784 | 1.740 | 0.349 | 0.162 |
| ORKA Week52读数 / IR | 1.609 | 1.727 | 1.223 | — | — | 2.319 | 0.107 |
| RKLB／Viasat合同 / IR | 1.694 | 0.931 | 1.619 | 0.779 | 0.888 | 0.582 | 0.123 |

ORKA记录缺少独立hedge时间，不能把缺失两列视为0；报价后至prepare的组合间隔可由`fast_deep.json`原时点计算，四例均保留完整闭合大边界。对其余三例可见：接纳后准备约1.69～2.98秒、盘后门控0.70～0.93秒、门控后再次定价报价1.62～2.56秒，再依赖对冲规划、额度/订单准备与margin。它们是现实串行关键路径；不能无证据细分每次连接、合约解析、账户锁各几毫秒，也不能删除交易安全校验来制造低延时。

### 7.3 提交后的经纪商成交／终态边界

仅补齐执行时点，不排查没有成交的原因。下表针对各Case第一份主腿尝试；首个成交来自同一attempt，排除对冲和隔日退出。

| 事件／来源 | 本地SUBMITTING | 首尝试broker状态 | 经纪商首次成交所属秒 | 本地看到终态 | 提交→本地终态(s) |
|---|---|---|---|---|---:|
| ANNX ARCHER II / IR | 21:02:34.404971 | Cancelled | 无 | 21:02:37.367756 | 2.963 |
| ANNX ARCHER II / SEC | 21:07:23.006925 | Filled | 21:07:23 | 21:07:28.223411 | 5.216 |
| ORKA Week52读数 / IR | 12:01:32.573568 | Filled | 12:01:32 | 12:01:34.787038 | 2.213 |
| RKLB／Viasat合同 / IR | 13:31:24.024018 | Filled | 13:31:24 | 13:31:27.659366 | 3.635 |

三个已成交首尝试的broker成交时间与本地提交字段落在同一秒；这是秒精度事实，不能计算成负延时，也不能未经跨时钟校准声称精确零毫秒。随后本地看到终态的2.213～5.216秒包含状态回传/执行器收敛，**不应全部追加为市场上真正等待成交的时间**。没有独立first-ACK字段，无法还原首个IBKR确认的亚秒边界。
### 7.4 已提交路径中，非SDK耗时占多少

这四条有闭合提交边界，按“发现→Case＋Case非SDK残差＋意图→Executor＋Executor→提交”计算非SDK墙钟。它包括正文HTTP、排队与执行准备，不能全叫模型推理延时；SDK区间本身也包括模型服务网络等待。

| 事件／触发源 | 抓取到提交总计(s) | SDK墙钟并集(s) | 非SDK(s) | 非SDK占比 | Newswire参考到提交(s) |
|---|---:|---:|---:|---:|---:|
| ANNX ARCHER II / IR | 27.394 | 11.584 | 15.809 | 57.7% | 94.405 |
| ANNX ARCHER II / SEC | 26.877 | 11.624 | 15.253 | 56.8% | 383.007 |
| ORKA Week52读数 / IR | 37.014 | 23.000 | 14.014 | 37.9% | 92.574 |
| RKLB／Viasat合同 / IR | 29.964 | 17.183 | 12.781 | 42.7% | 84.024 |

ANNX SEC列从8-K自身发现起算，而最右列仍从原PR的21:01算起；二者不矛盾。首发领先与下游加速是两个独立问题：ANNX已经有亚秒级IBKR到达，但触发fast_race的官网晚67秒；RKLB／Viasat、ORKA数据的IR首次发现也已晚54～56秒，之后再耗约30～37秒才达到本地提交边界。
### 7.5 Case内非SDK残差在哪里

| 事件／来源 | Case→首个SDK | SDK区间之间 | 最后覆盖的SDK→意图 |
|---|---:|---:|---:|
| ABSI HEADLINE读数 / IR | 0.615 | 0.000 | 0.096 |
| ABSI HEADLINE读数 / SEC | 0.575 | 0.000 | 0.132 |
| ANNX ARCHER II / IR | 0.891 | 0.000 | 0.114 |
| ANNX ARCHER II / SEC | 1.475 | 0.000 | 0.000 |
| KOD PEAK读数 / IR | 0.801 | 0.000 | 0.147 |
| KOD增发 / Synoptic | 0.719 | 0.000 | 0.166 |
| KOD增发 / IR | 3.173 | 0.000 | 0.000 |
| ORKA Week52读数 / IR | 0.907 | 1.211 | 0.686 |
| PRAX监管更新 / IR | 0.787 | 0.000 | 0.000 |
| RKLB／Viasat合同 / IR | 0.483 | 0.726 | 1.591 |
| RKLB／Iridium FCC批准 / IR | 0.563 | 0.749 | 0.131 |
| USAR增发及后续8-K / IR | 0.553 | 1.853 | 0.180 |
| USAR增发及后续8-K / SEC | 0.690 | 0.754 | 0.164 |

fast_race的8例中7例残差0.707～1.475秒，KOD增发IR为3.173秒，全部发生在第一个SDK派发前。该例Case22:51:33.140818、决策阶段accepted33.484144、第一份Worker Job创建36.261766、SDK派发36.314104：对应0.343＋2.778＋0.052秒，闭合3.173秒。**主要发生在Worker Job创建之前，不能归因成Worker冷启动或模型推理。**尚未有覆盖中间2.778秒的完整历史span，保留为编排/资源准备窗口，而不是凭当前源码认定某个锁。
保留source_fast的5例还存在W1→W3等模型间间隙0.726～1.853秒，以及各自输出提交残差；不能通过改名fast就当它们具有fast_race同样的关键路径。区间有其他SDK仍在运行时，尾部0只表示该墙钟被SDK并集覆盖，并不表示持久化/解析没有CPU成本。
### 7.6 未提交、分支退化及完整性问题

KOD PEAK意图11:43:08.964155释放，主任务在11:45:27.742732放弃，`entry_last_error=IBKR_HANDSHAKE_TIMEOUT`、3次failure；ABSI意图12:00:31.554492，12:04:02.953225放弃，同样3次握手失败。没有主腿attempt，不能分析“首次placeOrder只慢几秒”。这说明快源/快模型之后仍可能被执行连接准备完全吞掉。
三个竞速Case（ABSI IR、ABSI SEC、KOD PEAK）的B分支记录OpenRouter HTTP402/credits不足；健康A仍提交决策，因此不能把失败分支耗时与A相加，但“两个健康模型抢首个有效结果”的可用性已经退化。KOD增发Synoptic的A分支deadline失败、另一分支成功，是不同机制，不应一并归因为402。
KOD增发IR另有一份Worker Job因HTTP429/retry limit失败，随后重试成功，最终决策阶段有提交；这是模型服务请求/重试问题，也不应误归到正文抓取或当成所有分支都成功一次完成。原Job记录已保留，不拿最后成功状态覆盖失败历史。
还有TICKER_ACTIVE_GROUP、资金/组合容量约束，不是发现延时。这些同事件多路意图也不是天然等于重复订单；账本确有阻止再次入场的门控。但同一公告在IBKR双Provider、IR、后续SEC间反复释放意图，仍需检查同稿/同事实的跨源去重及freshness语义。46条意图来自16个披露，绝不能把46个判断都当46次新的交易机会。

## 8. 修复优先级与预期收益边界

与原预期逐项对照：SEC命中轮的本地source等待及单稿BODY任务数符合本次样本预期；没有证据验收三路完整召回、每个入口每秒完整轮询或全球首发数秒到达。官网相对自身发布字段通常较快，但Newswire→Dox目标未达；Fast决策编排多数只留约1秒非SDK残差，采集提交与执行准备却仍消耗数秒至十多秒，不能判整体Fast达标。绑定启用不等于历史每刻都在运行；缺稿项还需结合当时Ticker运行/端点状态验证，现有绑定历史只证明配置准入，不能补成完整运行证据。

| 优先级 | 建议 | 证据/可回收窗口 |
|---|---|---|
| P0 | 先定位并修复Executor握手超时，复用健康连接与合约准备、确认恢复完成 | 两例无订单、放弃138.8/211.4秒；不能许诺修复后一定成交 |
| P0 | 对PRAX/ANNX列表返回→Capture提交做一次有界span复现，优先让命中稿尽早持久化 | 已证6.745/3.367秒组合窗口；不新建高频审计表 |
| P0 | 核对PR源启用策略和真实覆盖：ANNX/ORKA禁用是配置，KOD PRN/Synoptic缺稿是另一类缺口 | 启用覆盖与上游速度要分开验收；不能仅提高轮询 |
| P0 | 修正IBKR逐稿发现边界，调查正文已就绪后到Capture的等待 | 单revision记录可证first_seen提前1～19秒；ANNX正文后仍7.05／8.15秒，不能再以错误时钟验收 |
| P1 | 对SEC PARTIAL/材料OCR失败的Fast准入和事实完整性做窄审查 | ABSI正文为空仍有意图；不能将失败正文当FULL |
| P1 | 缩短Executor重复报价/合约与对冲准备，保留保证金和报价新鲜度校验 | 四例6.615～8.420秒；每步收益需实测，不承诺一键压至1秒 |
| P1 | 明确S-3MEF、财报Item2.02是否纳入关注范围 | ORKA168.354秒只靠InvestorsHub；当前属筛选规则，不是随机漏采 |
| P1 | 核查MU IR刷新与时区、XENE缺稿、ABSI IBKR集中晚到；对LAES采用及时的分发源 | LAES官网字段晚约10小时，不能靠加频解决；其他事件不能无证据归为相同根因 |
| P2 | 不以晚发官网metadata重置首次披露新鲜度；给重复事实关联首发事件时钟 | FCC近2小时、IR比Newswire晚几十秒；避免把转载误看成新机会 |

本轮不直接实施上述变更。没有证据支持继续放宽SEC总预算、无界重叠请求、开额外浏览器或增加长期审计库。

## 9. 全部49条意图清单（无抽样）

同事件按Case分行，完整URL、模型区间、执行尝试和阶段时点另见CSV/JSON。禁交易与未提交保留，不纳入“已下单延时=0”。

| Case ID | 事件 | 来源 | 释放UTC | 意图状态 | 首次提交边界UTC |
|---|---|---|---|---|---|
| case_0bfba3a8b9024932bab510fc20a6f342 | LAES营收指引 | ibkr_news | 12-10T22:45:41.213744 | EXECUTION_ACCEPTED | 12-10T22:45:48.741008 |
| case_1f5cb1a40d5a4189ad0aebbe739ccc8e | HIMS分析师评级（排除） | investing_ticker_news | 12-11T14:23:04.617885 | EXECUTION_ACCEPTED | — |
| case_63e7d350780d4040b5f39bf7936d4249 | ORKA Week52读数 | corporate_ir_press_releases | 12-14T12:01:24.903127 | EXECUTION_ACCEPTED | 12-14T12:01:32.573568 |
| case_381a3ad1c12b4dcc8a47a8cfb1612fe1 | RKLB／Viasat合同 | corporate_ir_press_releases | 12-14T13:31:16.798951 | EXECUTION_ACCEPTED | 12-14T13:31:24.024018 |
| case_e7ad33b4972a4b1ea465edf7c4d00525 | RKLB／Viasat合同 | globenewswire_massive | 12-14T13:31:34.250661 | EXECUTION_ACCEPTED | — |
| case_6b0062879bf04a7aabc1c1c5faa843f7 | USAR增发及后续8-K | corporate_ir_press_releases | 12-14T14:01:28.219248 | EXECUTION_ACCEPTED | — |
| case_a81b23e785f64021bd5ffb11283a8278 | USAR增发及后续8-K | investorshub_ticker_news | 12-14T14:02:17.292807 | EXECUTION_ACCEPTED | — |
| case_e81d0c21e10c4d399749f0c074e4f971 | USAR资本计划 | barrons_ticker_news | 12-14T14:12:46.312571 | EXECUTION_ACCEPTED | — |
| case_072f75021482422d9397ea28d92f596f | USAR增发及后续8-K | sec_edgar | 12-14T14:31:00.667437 | EXECUTION_ACCEPTED | — |
| case_1f75e0bf46a547518a02450c1a35d370 | USAR增发及后续8-K | investorshub_ticker_news | 12-14T14:32:04.438251 | EXECUTION_ACCEPTED | — |
| case_e1011149b86d4801b9d3160509507857 | ORKA拟增发 | ibkr_news | 12-14T21:51:29.080019 | EXECUTION_ACCEPTED | 12-14T21:51:35.566789 |
| case_8984a11d36f949e299fa150f0668a80a | ORKA拟增发 | ibkr_news | 12-14T21:51:31.118469 | EXECUTION_ACCEPTED | — |
| case_5578d0532fa946bd9f8b8571bdd9d6aa | KOD PEAK读数 | corporate_ir_press_releases | 12-15T11:43:08.964155 | EXECUTION_ACCEPTED | — |
| case_2b39dd2342cd40179352fbd0ddd33248 | ABSI HEADLINE读数 | corporate_ir_press_releases | 12-15T12:00:31.554492 | EXECUTION_ACCEPTED | — |
| case_0438860341564489b71949eb7b0c9237 | ABSI HEADLINE读数 | sec_edgar | 12-15T12:04:01.839001 | EXECUTION_ACCEPTED | — |
| case_84e72c67df4243dbbc91309fcce57804 | RKLB／Iridium FCC批准 | investing_ticker_news | 12-15T19:22:20.602829 | EXECUTION_ACCEPTED | 12-15T19:22:28.142884 |
| case_4616a8e0225e4b31b0ad051d2e7f79ab | ANNX ARCHER II | ibkr_news | 12-15T21:01:30.403708 | EXECUTION_ACCEPTED | 12-15T21:01:38.835053 |
| case_b85757ed95594f0496b11db57ee6b3b0 | ANNX ARCHER II | ibkr_news | 12-15T21:01:32.244134 | EXECUTION_ACCEPTED | — |
| case_3fc92181473a4d5d95849b3fefb0edab | ANNX ARCHER II | corporate_ir_press_releases | 12-15T21:02:25.436853 | EXECUTION_ACCEPTED | 12-15T21:02:34.404971 |
| case_1b353afcd5e842d584407faacbee3d93 | ANNX ARCHER II | sec_edgar | 12-15T21:07:14.263020 | EXECUTION_ACCEPTED | 12-15T21:07:23.006925 |
| case_d82af5f6f04043ffae50a2779307d1de | RKLB／Iridium FCC批准 | corporate_ir_press_releases | 12-15T21:11:18.835780 | EXECUTION_ACCEPTED | — |
| case_c2c16b94c1f44ccca296a8c0797bcc56 | RKLB／Iridium FCC批准 | ibkr_broadtape_press | 12-15T21:11:20.610208 | EXECUTION_ACCEPTED | — |
| case_9328837e8b7b45f4b7da763b384673be | RKLB／Iridium FCC批准 | x_official_posts | 12-15T21:12:23.006894 | EXECUTION_ACCEPTED | — |
| case_fedad878f3294a08ad0551a10d4900c9 | KOD增发 | synoptic_prnewswire | 12-15T22:51:22.125164 | EXECUTION_ACCEPTED | — |
| case_88d1398382804a44b7ac4919c1004129 | KOD增发 | ibkr_news | 12-15T22:51:24.930196 | EXECUTION_ACCEPTED | — |
| case_59014fb465f3487d82a4c8ff6b283ccf | KOD增发 | ibkr_news | 12-15T22:51:43.945077 | EXECUTION_ACCEPTED | — |
| case_ac2c39997d844b69b1e5ae34fe4abcb2 | KOD增发 | corporate_ir_press_releases | 12-15T22:51:44.934571 | EXECUTION_ACCEPTED | — |
| case_df8b16a50a75403fb6f0121b77f3dbc7 | PRAX监管更新 | ibkr_news | 12-15T23:00:23.637388 | EXECUTION_ACCEPTED | — |
| case_bde3aa98ddb44ec9963e452876427f26 | PRAX监管更新 | ibkr_news | 12-15T23:00:27.136315 | EXECUTION_ACCEPTED | — |
| case_86e4627013064ecbb3238899bb73a4c8 | PRAX监管更新 | corporate_ir_press_releases | 12-15T23:00:42.554912 | EXECUTION_ACCEPTED | — |
| case_a7325cfe10c94418badcaa976f5ce9b1 | PRAX监管更新 | globenewswire_massive | 12-15T23:02:11.026387 | EXECUTION_ACCEPTED | — |
| case_f1a759541e314da9a72e5a2d992204d5 | PRAX监管更新 | google_news_search_rss | 12-15T23:03:23.354918 | EXECUTION_ACCEPTED | — |
| case_e611f9d240ee4734b5452765d21e280b | PRAX监管更新 | google_news_search_rss | 12-15T23:16:06.728729 | EXECUTION_ACCEPTED | — |
| case_d0e0d2ad934f41df94ab51fd277b5d23 | PRAX复牌通知（排除） | ibkr_news | 12-15T23:30:19.788383 | EXECUTION_ACCEPTED | — |
| case_eb3f926d69674c6fb0a16f6fa53b72c9 | LAES增发 | ibkr_broadtape_press | 12-16T02:10:47.372554 | EXECUTION_ACCEPTED | — |
| case_ddb9ccbc82e34a60ad5eb82758a742b6 | ORKA S-3MEF | investorshub_ticker_news | 12-16T02:41:04.512827 | EXECUTION_ACCEPTED | — |
| case_ca4e979ac38749329df7e28791fb04c3 | XENE X-NOVA2读数 | globenewswire_massive | 12-16T12:02:56.856223 | EXECUTION_ACCEPTED | — |
| case_d7e7a4d1c1274393aa4b0fb321b82bfb | MU季度业绩 | ibkr_news | 12-17T21:03:42.190980 | BANNED_TRADE_DAY | — |
| case_3f9cf72c52664e1db824a12b5e940921 | MU季度业绩 | ibkr_news | 12-17T21:04:23.926174 | BANNED_TRADE_DAY | — |
| case_f58d3f73fcc6457cb35a5cc247dd751f | MU季度业绩 | ibkr_news | 12-17T21:04:29.094858 | BANNED_TRADE_DAY | — |
| case_e07ea29408db4c3cafe20896ab07c81c | MU季度业绩 | ibkr_news | 12-17T21:04:36.604385 | BANNED_TRADE_DAY | — |
| case_fcfa3fbbd4cd4ee8927e1def2f4589fb | MU季度业绩 | ibkr_news | 12-17T21:04:41.341047 | BANNED_TRADE_DAY | — |
| case_a46ed97ec0514fbb82463dc05759ddf6 | MU季度业绩 | globenewswire_massive | 12-17T21:04:46.941104 | BANNED_TRADE_DAY | — |
| case_d6322d5339d6433791721eb0aafa6b65 | MU季度业绩 | ibkr_news | 12-17T21:04:54.125338 | BANNED_TRADE_DAY | — |
| case_5d99b18a7ca44f7c9684cf5b25ab76e3 | MU季度业绩 | ibkr_news | 12-17T21:05:21.638095 | BANNED_TRADE_DAY | — |
| case_579394617d784e41b83417418325f946 | MU季度业绩 | ibkr_news | 12-17T21:05:41.734689 | BANNED_TRADE_DAY | — |
| case_b96b9cc3df7345ce8f6b1b1e02f04902 | MU季度业绩 | investorshub_ticker_news | 12-17T21:06:23.726663 | BANNED_TRADE_DAY | — |
| case_0f9260f9938d495d96d275e6d35611d7 | MU季度业绩 | barrons_ticker_news | 12-17T21:06:46.521460 | BANNED_TRADE_DAY | — |
| case_b269da56f99a46c0878c4c15da5e36cd | ONDS国防合同对照 | dod_contracts | 12-17T22:13:00.949155 | EXECUTION_ACCEPTED | 12-17T22:13:04.148647 |

## 10. 证据、复算与不可观测项

[原始证据和复算说明](../eval/pr_sec_review_20261221/README.md)：`cohort.json`、`cohort_classified.json`、`details.json`、`history.json`、`public_metadata.json`、`public_supplement.json`、`public_control.json`、`public_additional.json`、`public/*.html.gz`、`pr-sec-ticks/evidence.json`、`extra.json`、`quote_alignment.json`；复算输出`intent_metrics.csv/json`、`event_metrics.json`、`matched_articles.csv/json`、`ibkr_timestamp_audit.json`、`fast_deep.json`、`sec_metrics.json`及tick/quote分析。运行数据跨库逐项只读取得，不伪称跨库原子快照；意图群的时间截点已冻结。

额外按5个已知capture_id点查`capture_inbox`，均已不在当前inbox；这是历史收件箱留存不可用，不是证明当时未Capture。结果存`capture_point_results.json`。没有为找历史证据进行全库内容扫描。生产Index复用代码只读摘录存`production_sec_body_excerpt.txt`，实际Collector的IBKR/采集交付代码摘录存`production_acquisition_code.json`；当前源码用于验证机制，不冒充已还原每条历史分支。

历史页当前metadata可能修订；秒格式不等于秒级首次可读实测。SEC仅能确认受理与本地命中轮的HTTP边界；三入口合并后没有保留每一后到回调，无法还原三路逐稿完整输赢。历史小时/健康不能代替逐请求负响应。盘口辅助是有限样本、含盘后特殊成交条件，不能单靠首次出现的tick确定信息披露。

离线一致性核验见`validation.json`：237/237项通过，覆盖分母、逐Case时段闭合、SDK并集、原始网页哈希及行情窗口。它验证这份报告可复算，不代表生产已修复或全链路性能达标。

主结论：5份自然SEC命中轮没有重现旧LAES那种十秒级本地source等待，Latest确实贡献了4份首捕；这不等于所有SEC延时已解决。当前主要未达预期之处是首发源覆盖和刷新、IBKR发现时间戳准确性、采集输入及时提交及执行准备。下一轮应针对这些已定位窗口做窄修复和自然验收，不能用单元测试通过或无目标稿的短窗口替代业务证据。
