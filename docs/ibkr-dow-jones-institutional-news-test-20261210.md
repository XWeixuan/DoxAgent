# IBKR Dow Jones Institutional News: Global 新订阅专项实测报告

报告日期：2026-12-10（北京时间）。数据来自当前LIVE账户独立API客户端；月费78美元为用户提供的订阅价格，与IBKR公开产品目录相符。本轮未核验账单、未调整订阅或实施生产改造。

## 1. 结论

- **真正新增的API Provider是 `DJ-GM — Dow Jones Institutional News`，不是 `DJ-RTPRO`。** 目录从订阅前8个增至9个；原8个仍存在。
- DJ与DJTOP的NEWS合约完整枚举与上轮一致，分别7194条和7条，按 `(symbol,conId,longName)` 集合没有新增或删除。**未发现因本次付费而新增的独立Press Release合约**；新闻合约目录与数据授权是两层，目录不变不代表内容权限不变。
- 自然新稿配对：PR共 **41篇文章组件、32个标题主题**，普通新闻162篇。PR中付费先到（超过1毫秒）26/41（63.4%），领先超过1秒0/41（0.0%），超过5秒0/41（0.0%）。付费减原有流的差值P50=-0.009412秒、P90=-0.000191秒、P95=-0.000189秒。负数表示付费更早。
- 付费自然新稿229篇，当前窗口与所监测原有流未配对26篇，其中PR 1篇。这是**窗口内覆盖差异**，不自动等于终身独家、原创独家或高价值交易机会。
- 原有流也可能在订阅升级后改变授权/分发行为。本次没有同时保留一个未升级用户作对照，**同账户DJ-GM与原有provider的比较，不等价于不同账户“付费vs未付费”的随机对照**；不将前后窗口的变化直接归因于78美元订阅。

后文分别给出同稿差值、绝对发布时间延时、正文获取、覆盖差异与原始通讯社核验。商业价值建议以这些证据为边界，不把“多了Provider”当成“快了”。

**针对本轮目标的判断：这笔订阅提供了真实的新权限、部分覆盖和可利用的亚秒级领先，但没有验收到能解决十余秒延时的独立PR Fast Lane。**

PR同稿提前量中位数9.4毫秒、P95约302毫秒、最大441毫秒；41篇中16篇领先超过100毫秒，没有一篇超过0.5秒。普通新闻中位提前约221毫秒，参数对等、订阅顺序反转后仍可复现约221毫秒差。这些小幅领先应如实承认，不能概括成“完全没有提速”；同时，它们不是原始Newswire到IBKR上游路径数秒/数十秒的改善证据。

**如果78美元的购买目的只是获得显著更早的公司PR、避免本案那种十秒级错失，本轮证据不足以支持为此长期续费，也不支持另建复杂付费PR快通道。** 如果策略本身对100–300毫秒敏感，或确实需要商品/加密资产/WSJ Pro等补充内容，则存在保留价值的可能；本轮没有验证这部分能带来多少交易收益。该判断不触发任何续订或退订。

42篇付费PR中41篇（97.6%）在原有流有同稿，唯一窗口内新增PR为Red Sea Global酒店项目新闻，早于DoxAgent直接GN源发现约133秒；这属于覆盖补漏/其他源发现时效的增量，不能与41篇同稿的亚秒差混算，亦未证明它对监测股票有交易价值。付费窗口独有普通内容以商品行情表为主，也有加密资产动态。WSJ Pro PE简报虽可获取实质正文，但核查为旧稿重推，已从新增自然覆盖剔除。另有15篇仅在原有流出现，因此不能用DJ-GM替代原有流。

相对官网标注时刻，确有约0.6–3.4秒到达的个例，原有DJ-N也同样能做到；另有多稿约38–76秒，且存在网页时间晚于IBKR的负差值异常。因此**本轮未验收到可稳定实现“原发后数秒”的入口**。没有未升级用户的同步对照，不能据此判断原有流是否也被付费升级间接加速，更不能将两个不同时窗的分布变化作费用的因果收益。


## 2. 时间、采样充分性与隔离

- 采样开始：**2026-12-10T01:31:13.096+08:00**；标题观察结束：**2026-12-10T02:59:19.360+08:00**；观察时长88.104分钟；最终排空回执：**2026-12-10T02:59:20.618+08:00**；完整结束标记：True。正文可在结束后排空，结束之后才回调的标题不混入自然首发统计。
- 初始一小时，目标至少40篇配对PR文章组件、至少30个PR标题主题，并检查至少20个非显式评级主题；若不足则延长，初始计划上限两小时。目标达成：**True**。multipart标题的 `-2-/-3-` 后缀合并为同主题，主题仍不是严格的发行人独立样本。
- 冷启动旧稿快照保留但排除时效统计；Publish Time早于全局采样开始或该流订阅激活的记录不算该流自然新稿。保守排除启动同一分钟的消息，避免分钟时间戳把旧稿回放混入新稿。
- LIVE连接经过恢复后重新核验。恢复前Provider为空的失败目录单独保留，**不作为订阅后权限结果**。
- 主采样clientId20613；目录20610；短时ticker能力复核20615。没有复用生产新闻clientId73。
- 8只股票：IVA、NVDA、TSLA、AAPL、AMD、MSFT、AMZN、META；各订阅DJ-N和DJ-GM，共16条个股流。另有6条NEWS分类BroadTape与3条DJ-GM过滤流，共25条主实验订阅。个股重复订阅可能存在共享合约上下文影响，另以独立clientId复核，不把单连接零回调直接当作产品不支持。
- 复用前轮只读ibapi记录器和现有容器/网络，独立进程；回调入内存队列，后台写JSONL。正文并发最多2个，发送间隔至少0.25秒；各provider最多250个PR和30个普通新稿正文，加每provider一个旧稿能力样本。
- **历史仅2次能力查询，各provider一次、NVDA最近5条**；没有周期历史轮询。正文最多4次有界重试，不是无限重试。
- 没有下单、撤单、生产消息注入、采集器部署或架构修改。共享Gateway及上游news farm，不能将进程隔离夸大为物理资源零影响。

### 2.1 额外发现：同一articleId在重推时改变时间戳

最终核对发现5个provider/article键发生时间字段变化，实际对应2个故事。其中WSJ Pro PE简报 `DJ-GM$1ffa8315` 原始Publish为 **2026-12-08 12:37:00 UTC**，第一次于12月9日18:35:43.861473回调时仍携带原日期；18:37:40.411314再次回调时，同ID、同标题、同extraData的Publish改为 **2026-12-09 18:37:40 UTC**。正文亦标December 08, 2026。这个重推发生在连续采样中途，不能只用启动快照解释。

因此不能仅因最后一次时间落入窗口就将其算作新稿，更不能把第一次旧时间与后次回调相减，宣称存在108040秒的上游延时。该旧稿已从自然新稿、覆盖增量和绝对时延统计剔除，仅保留补充正文权限证据。另一个故事是Anthropic相关更正稿，4个provider副本从17:36:00变为17:42:12；仍按首次故事去重，保留全部时间与标题变体。

安装的SDK 1053.1 Decoder将收到的timestamp字段直接传给tickNews，未在此路径合成当前时刻；探针也原样记录该字段。故变化已存在于IBKR交付字段中，无法进一步区分供应商或IBKR的重推/更新处理。证据：`publish-time-mutations.json`、`sdk-ticknews-decoder.txt`、`analysis-final.json → excluded_retimed_old_articles`。API的Publish Time不是可无条件信任的不可变首发时钟。

本报告“自然新稿”仍是按首次所见API时间及窗口定义的观测集合，不保证所有内容第一次向公众发表；更正/更新/简报需结合正文日期和原始来源另判。

## 3. 权限与入口核查

### 3.1 API Provider前后对比


| Provider | API返回名称 | 相对订阅前 |
|---|---|---|
| BRFG | Briefing.com General Market Columns | 原有 |
| BRFUPDN | Briefing.com Analyst Actions | 原有 |
| DJ-GM | Dow Jones Institutional News | 新增 |
| DJ-N | Dow Jones Global Equity Trader | 原有 |
| DJ-RT | Dow Jones Trader News | 原有 |
| DJ-RTA | Dow Jones Top Stories Asia Pacific | 原有 |
| DJ-RTE | Dow Jones Top Stories Europe | 原有 |
| DJ-RTG | Dow Jones Top Stories Global | 原有 |
| DJNL | Dow Jones Newsletters | 原有 |


`reqNewsProviders`证明当前登录用户可见的API权限，无法独立证明账单已收取、所有产品内容均覆盖，或该权限一定只由这一项付费订阅提供。用户刚完成订阅、恢复登录后出现DJ-GM，是本次增量核查的直接事实。

### 3.2 全部NEWS合约枚举

空exchange查询返回321，并列出当前Gateway可识别的NEWS源；随后逐一枚举其BRFG、BRFUPDN、DJ、DJNL、DJTOP、BZ、FLY链。返回总数包含别名/重复symbol，不直接当作新闻源数量或已授权订阅数量。


| exchange | 返回合约记录数 | 查询已返回/错误回执 |
|---|---|---|
| 空（用于发现合法exchange） | 0 | True |
| DJ | 7194 | True |
| DJTOP | 7 | True |
| DJNL | 1 | True |
| BRFG | 15 | True |
| BRFUPDN | 1 | True |
| BZ | 111 | True |
| FLY | 21 | True |


BZ/FLY合约可以被证券定义服务枚举，并未出现在本次newsProviders权限清单，**不能因此声称新增了Benzinga或Fly授权**。上轮只枚举DJ/DJTOP，其他exchange本轮首次完整保存，不能把本轮多查出的目录条目误报为付费新增。

### 3.3 本次接收入口


| 合约 | conId | 分类 | 参数 |
|---|---|---|---|
| DJ:LEN | 87703554 | All News | mdoff,292；另测292:DJ-GM |
| DJ:N_PRL | 86710292 | Press Releases on Newswires | mdoff,292；另测292:DJ-GM |
| DJ:N_GPRW | 86709571 | Global Press Release News | mdoff,292；另测292:DJ-GM |
| DJ:N_PREL | 86710289 | Press Release Wires | mdoff,292 |
| DJ:npress | 494877737 | Press Releases | mdoff,292 |
| DJ:P_TAP | 86716312 | Press Releases Auto-Published on Ticker | mdoff,292 |


使用真实返回的symbol/conId，`secType=NEWS,exchange=DJ`。前三条是前轮基准；后三条本轮扩大分类核查，**它们在订阅前目录中已存在**。是否真正收到自然新稿逐条列于后表，不能把订阅无错误当成已验证新稿时效。

付费Provider是内容授权，BroadTape NEWS合约是筛选主题；同一合约内可以返回DJ-GM及原有provider。付费过滤参数 `mdoff,292:DJ-GM` 的真实回调情况也单独保留。

## 4. 能力与覆盖：真实回调矩阵


| 订阅标签 | 实际provider | 原始回调数（含快照） | 自然去重文章数 | 自然PR文章数 |
|---|---|---|---|---|
| AAPL:DJ-GM | DJ-GM | 0 | 0 | 0 |
| AAPL:DJ-N | DJ-N | 5 | 0 | 0 |
| AMD:DJ-GM | DJ-GM | 0 | 0 | 0 |
| AMD:DJ-N | DJ-N | 4 | 0 | 0 |
| AMZN:DJ-GM | DJ-GM | 0 | 0 | 0 |
| AMZN:DJ-N | DJ-N | 8 | 2 | 0 |
| DJ:LEN | DJ-GM | 268 | 229 | 42 |
| DJ:LEN | DJ-N | 239 | 209 | 41 |
| DJ:LEN | DJ-RT | 96 | 82 | 1 |
| DJ:LEN | DJ-RTA | 36 | 32 | 1 |
| DJ:LEN | DJ-RTE | 25 | 18 | 0 |
| DJ:LEN | DJ-RTG | 131 | 110 | 2 |
| DJ:LEN:DJ-GM | DJ-GM | 253 | 229 | 42 |
| DJ:N_GPRW | DJ-GM | 0 | 0 | 0 |
| DJ:N_GPRW | DJ-N | 0 | 0 | 0 |
| DJ:N_GPRW | DJ-RTA | 2 | 0 | 0 |
| DJ:N_GPRW | DJ-RTG | 3 | 0 | 0 |
| DJ:N_GPRW:DJ-GM | DJ-GM | 0 | 0 | 0 |
| DJ:N_PREL | DJ-GM | 0 | 0 | 0 |
| DJ:N_PREL | DJ-N | 0 | 0 | 0 |
| DJ:N_PREL | DJ-RTA | 5 | 3 | 0 |
| DJ:N_PREL | DJ-RTG | 6 | 3 | 0 |
| DJ:N_PRL | DJ-GM | 64 | 55 | 42 |
| DJ:N_PRL | DJ-N | 64 | 54 | 41 |
| DJ:N_PRL | DJ-RT | 1 | 1 | 1 |
| DJ:N_PRL | DJ-RTA | 2 | 2 | 1 |
| DJ:N_PRL | DJ-RTE | 1 | 1 | 0 |
| DJ:N_PRL | DJ-RTG | 4 | 4 | 2 |
| DJ:N_PRL:DJ-GM | DJ-GM | 60 | 55 | 42 |
| DJ:P_TAP | DJ-GM | 61 | 52 | 39 |
| DJ:P_TAP | DJ-N | 62 | 52 | 39 |
| DJ:P_TAP | DJ-RT | 1 | 1 | 1 |
| DJ:P_TAP | DJ-RTA | 2 | 2 | 1 |
| DJ:P_TAP | DJ-RTE | 1 | 1 | 0 |
| DJ:P_TAP | DJ-RTG | 4 | 4 | 2 |
| DJ:npress | DJ-GM | 0 | 0 | 0 |
| DJ:npress | DJ-N | 0 | 0 | 0 |
| IVA:DJ-GM | DJ-GM | 1 | 1 | 0 |
| IVA:DJ-N | DJ-N | 1 | 1 | 0 |
| META:DJ-GM | DJ-GM | 0 | 0 | 0 |
| META:DJ-N | DJ-N | 5 | 0 | 0 |
| MSFT:DJ-GM | DJ-GM | 0 | 0 | 0 |
| MSFT:DJ-N | DJ-N | 6 | 1 | 0 |
| NVDA:DJ-GM | DJ-GM | 0 | 0 | 0 |
| NVDA:DJ-N | DJ-N | 14 | 7 | 0 |
| TSLA:DJ-GM | DJ-GM | 0 | 0 | 0 |
| TSLA:DJ-N | DJ-N | 7 | 2 | 0 |


若某个DJ-GM个股流原始回调为0，只能确认请求已发出且本窗没有回调，不能列为“已验证可用”。独立NVDA短时复核又比较了 `292:DJ-GM`、`292:DJ-N`、`292:DJ-GM+DJ-N`、无provider过滤四种形式；详情保留于ticker-capability/events.jsonl，避免把单次初始化遗漏误判为产品权限。

进一步用三个独立clientId复核MU/NVDA，分别只订阅GM、N、全部9个provider，消除同连接重复个股订阅的歧义：单独GM仍无回调；ALL组合在MU收到了GM/N/RTE/RTG/RTA的同稿快照。更强的自然证据来自现有生产个股流：MU在17:59:27.632313 UTC收到GM、27.903298收到N，transport均为tick_292，GM早0.270985秒。因此 **DJ-GM个股推送通过组合provider订阅已验证，单独GM筛选形式的有效派送仍未验证**。不能把两种请求形式混为一谈，也不能将零快照直接解释为没有权限。根因可能涉及筛选/初始回放/个股关联实现，本轮没有服务端证据做进一步定责。

历史能力返回：


| 请求provider | ticker | 返回数 | hasMore | 实际返回provider |
|---|---|---|---|---|
| DJ-N | NVDA | 5 | True | DJ-N |
| DJ-GM | NVDA | 5 | True | DJ-GM |


本次两个历史查询中，同一NVDA故事的文章ID前缀分别为DJ-N和DJ-GM，`$`后的内部ID及原始时间一致。这有助于同稿匹配，不证明存在两条独立原始通讯社链路，也不以历史成功倒推实时个股流已经验证。

## 5. 同稿配对方法与首发比较

同provider跨流按完整 `providerCode + articleId` 去重。跨provider不能直接用此键匹配，使用 **`$`后的相同内部ID + 相同实质标题**：仅去花括号元数据、`Press Release:`包装前缀、行首星号与多余空白；Correction/Update等实质内容和分稿编号保留。不同实质标题不配对。若同ID/实质标题的一份带PR前缀，其他provider的无前缀版本也归入该PR事件，避免把Nexon等RTG/RTA副本误算为普通新闻或遗漏其更早回调。正文两侧均获取成功时，再核验原始正文SHA256；该跨provider ID关系为实测规则，不是官方保证。付费/原有流首回调差不受Publish Time分钟精度影响。

比较一：每篇在所测路由中最早的DJ-GM，与最早的原有provider回调。这是各自“最早可得”的工程比较；额外分类/过滤订阅次数不同可能改变毫秒级接收顺序，因此下节另给同一NEWS合约的配对。


| 类别 | 配对文章 | PR主题数/标题族数 | 付费先到>1ms | 原有先到>1ms | ±1ms | 付费领先>1s | 付费领先>5s | 差值P50秒 | P90 | P95 | 最早差 | 最晚差 | 正文相同SHA配对数 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| PR | 41 | 32 | 26/41（63.4%） | 0/41（0.0%） | 15 | 0 | 0 | -0.009412 | -0.000191 | -0.000189 | -0.441 | -0.000132 | 41 |
| 普通新闻 | 162 | 152 | 101/162（62.3%） | 7/162（4.3%） | 54 | 0 | 0 | -0.221 | -0.000071 | -0.000042 | -0.469 | 0.176 | 28 |
| 全部 | 203 | 177 | 127/203（62.6%） | 7/203（3.4%） | 69 | 0 | 0 | -0.217 | -0.000074 | -0.000055 | -0.469 | 0.176 | 69 |


首发胜率对1毫秒阈值很敏感，不能仅凭“多数先到”声称形成交易优势；需要同时看提前1秒/5秒的比例与原始发布时间延时。P50采用通常的中位数（偶数样本取中间两值均值），P90/P95采用最近秩统计；未将multipart同一稿件当成独立发行人进行显著性推断。中途监控曾使用较低中位秩，仅作过程观察，最终一律以本报告统一口径为准。

亚秒级提升也可能对短机会窗口有价值，不能任意把1秒设为“价值为零”的界限。以下另列细粒度门槛；是否能变成交易收益不在本轮验证范围。


| 类别 | 领先>1ms | >50ms | >100ms | >250ms | >500ms | >1秒 | >5秒 | 提前量P50秒 | P90 | P95 |
|---|---|---|---|---|---|---|---|---|---|---|
| PR | 26 | 19 | 16 | 13 | 0 | 0 | 0 | 0.009412 | 0.299 | 0.302 |
| 普通 | 101 | 94 | 91 | 50 | 0 | 0 | 0 | 0.221 | 0.262 | 0.265 |


每个标题主题仅取最早匹配组件，减少长稿拆分权重：


| 类别 | 主题N | 提前量P50秒 | P90 | P95 | 领先>100ms主题 | 领先>1秒主题 |
|---|---|---|---|---|---|---|
| PR | 32 | 0.030 | 0.302 | 0.307 | 13 | 0 |
| 普通 | 152 | 0.221 | 0.262 | 0.266 | 85 | 0 |


另作“排除显式评级机构标题”的PR子集，避免Fitch等长稿组件主导中位数。按标题前缀排除Fitch/Moody/S&P Global Ratings/KBRA/Morningstar DBRS，为可复现启发式，并非严格行业分类：


| 子集 | 文章N | 主题N | 付费先到>1ms | 提前量P50秒 | P90 | P95 | 领先>100ms | 领先>1秒 |
|---|---|---|---|---|---|---|---|---|
| 排除显式评级标题 | 27 | 25 | 17 | 0.008984 | 0.302 | 0.302 | 10 | 0 |


### 5.1 同一NEWS分类内：DJ-GM减原有provider


| 合约 | 类别 | N | 付费先到数 | 差值P50秒 | P90 | P95 | 付费领先>1秒 |
|---|---|---|---|---|---|---|---|
| DJ:LEN | pr | 41 | 13 | -0.000235 | -0.000041 | -0.000023 | 0 |
| DJ:LEN | ordinary | 162 | 99 | -0.221 | -0.000036 | -0.000032 | 0 |
| DJ:N_PRL | pr | 41 | 15 | -0.000210 | -0.000092 | -0.000084 | 0 |
| DJ:N_PRL | ordinary | 13 | 6 | -0.000608 | -0.000083 | -0.000062 | 0 |
| DJ:N_GPRW | pr | 0 | 0 | — | — | — | 0 |
| DJ:N_GPRW | ordinary | 0 | 0 | — | — | — | 0 |
| DJ:N_PREL | pr | 0 | 0 | — | — | — | 0 |
| DJ:N_PREL | ordinary | 0 | 0 | — | — | — | 0 |
| DJ:npress | pr | 0 | 0 | — | — | — | 0 |
| DJ:npress | ordinary | 0 | 0 | — | — | — | 0 |
| DJ:P_TAP | pr | 39 | 18 | -0.000588 | -0.000086 | -0.000034 | 0 |
| DJ:P_TAP | ordinary | 13 | 7 | -0.001670 | -0.000098 | -0.000027 | 0 |


### 5.2 同一个paid故事：显式过滤DJ-GM减无过滤


| 合约 | N | 过滤先到数 | 无过滤先到数 | ±1ms | P50秒 | P90 | P95 |
|---|---|---|---|---|---|---|---|
| DJ:LEN | 229 | 15 | 0 | 214 | -0.000079 | -0.000034 | -0.000030 |
| DJ:N_PRL | 55 | 4 | 0 | 51 | -0.000081 | -0.000033 | -0.000028 |


### 5.3 个股两provider同稿比较


| Ticker | N | 付费先到数 | P50秒 | P95 |
|---|---|---|---|---|
| IVA | 1 | 1 | -0.270 | -0.270 |
| NVDA | 0 | 0 | — | — |
| TSLA | 0 | 0 | — | — |
| AAPL | 0 | 0 | — | — |
| AMD | 0 | 0 | — | — |
| MSFT | 0 | 0 | — | — |
| AMZN | 0 | 0 | — | — |
| META | 0 | 0 | — | — |


N=0表示该能力/样本未得到同稿验证，不将其转换成0延时或0%胜率。

### 5.4 被动读取现有生产回调

不新增生产订阅，只读Bus中raw_payload.callback_at与transport；生产原有多provider个股请求和独立BroadTape探针分开比较。


| 生产article key | ticker | transport | 付费探针减生产秒 | 原有provider探针减生产秒 |
|---|---|---|---|---|
| DJ-GM\|DJ-GM$1ffdeebe | IVA | tick_292 | -0.103 | -0.103 |
| DJ-RT\|DJ-RT$1ffdeebe | IVA | tick_292 | -0.406 | -0.184 |
| DJ-N\|DJ-N$1ffdefaf | MU | tick_292 | -0.081 | 0.000079 |
| DJ-GM\|DJ-GM$1ffdefaf | MU | tick_292 | 0.190 | 0.190 |
| DJ-GM\|DJ-GM$1ffdf28d | SNOW | tick_292 | 0.096 | 0.096 |
| DJ-N\|DJ-N$1ffdf28d | SNOW | tick_292 | -0.173 | 0.053 |
| DJ-GM\|DJ-GM$1ffdf2ad | COIN | tick_292 | -0.096 | -0.096 |
| DJ-N\|DJ-N$1ffdf2ad | COIN | tick_292 | -0.326 | -0.077 |


### 5.5 显式Provider过滤对等、反转订阅顺序的控制实验

从主窗口中途开始，另建20621/20622两个只接收标题的客户端；A按N→GM、B按GM→N顺序，分别订阅相同LEN/PRL合约的 `mdoff,292:DJ-N` 与 `mdoff,292:DJ-GM`。A再加一条无过滤LEN，总计9条标题流，不取正文、不查询历史。目的为控制参数形式、请求顺序和正文流量的混杂；没有创建一个未升级账户。


| 角色 | 开始北京时间 | 结束北京时间 | 结束回执 | 过滤不符回调数 | 非信息类错误数 |
|---|---|---|---|---|---|
| GM-first | 2026-12-10T02:25:18.772+08:00 | 2026-12-10T02:59:21.171+08:00 | True | 0 | 0 |
| N-first | 2026-12-10T02:25:17.919+08:00 | 2026-12-10T02:59:21.171+08:00 | True | 0 | 0 |



| 角色 | 路由/类别 | N | 付费先到 | 原有先到 | ±1ms | 差值P50秒 | P90 | P95 | 付费领先>100ms | 同稿主实验N | 同稿主实验差值P50 | 同稿控制差值P50 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| GM-first | DJ:LEN:pr | 20 | 8 | 0 | 12 | -0.000836 | -0.000059 | -0.000056 | 2 | 20 | -0.000244 | -0.000836 |
| GM-first | DJ:LEN:ordinary | 66 | 43 | 0 | 23 | -0.221 | -0.000034 | -0.000025 | 40 | 66 | -0.221 | -0.221 |
| GM-first | DJ:N_PRL:pr | 20 | 8 | 0 | 12 | -0.000851 | -0.000041 | -0.000024 | 5 | 20 | -0.000203 | -0.000851 |
| GM-first | DJ:N_PRL:ordinary | 4 | 2 | 0 | 2 | -0.000564 | -0.000014 | -0.000014 | 1 | 4 | -0.000459 | -0.000564 |
| N-first | DJ:LEN:pr | 20 | 6 | 0 | 14 | -0.000471 | -0.000043 | -0.000040 | 2 | 20 | -0.000244 | -0.000471 |
| N-first | DJ:LEN:ordinary | 66 | 43 | 0 | 23 | -0.221 | -0.000040 | -0.000035 | 40 | 66 | -0.221 | -0.221 |
| N-first | DJ:N_PRL:pr | 20 | 11 | 0 | 9 | -0.001255 | -0.000089 | -0.000051 | 5 | 20 | -0.000203 | -0.001255 |
| N-first | DJ:N_PRL:ordinary | 4 | 2 | 0 | 2 | -0.002041 | -0.000346 | -0.000346 | 1 | 4 | -0.000459 | -0.002041 |


“同稿主实验”列仅取两套实验均捕获、同一分类下的GM与N，避免用两个不同时段的总体分布解释参数效果；各篇实际时间保留于parity-analysis-final.json。原有N显式过滤减N无过滤的对照如下，负值表示过滤更早：


| 角色 | 同稿N | P50秒 | P90 | P95 |
|---|---|---|---|---|
| N-first | 91 | 0.000040 | 0.000160 | 0.000451 |


### 5.6 同一provider的不同PR分类路由：相对LEN

下表固定provider和同一篇PR，比较分类流减LEN，排除“分类内容不同”造成的假提速。负数表示分类流更早；±1ms并列。N=0仅表示该分类没有有效配对。


| provider | 分类 | N | 分类先到 | LEN先到 | ±1ms | 差值P50秒 | P90 | P95 | 最大提前秒 |
|---|---|---|---|---|---|---|---|---|---|
| DJ-GM | DJ:N_PRL | 42 | 9 | 6 | 27 | -0.000074 | 0.055 | 0.263 | 0.302 |
| DJ-GM | DJ:N_GPRW | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-GM | DJ:N_PREL | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-GM | DJ:npress | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-GM | DJ:P_TAP | 39 | 9 | 4 | 26 | -0.000072 | 0.009254 | 0.123 | 0.266 |
| DJ-N | DJ:N_PRL | 41 | 3 | 2 | 36 | -0.000035 | 0.000104 | 0.000329 | 0.201 |
| DJ-N | DJ:N_GPRW | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-N | DJ:N_PREL | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-N | DJ:npress | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-N | DJ:P_TAP | 39 | 2 | 1 | 36 | 0.000022 | 0.000209 | 0.000461 | 0.180 |
| DJ-RTG | DJ:N_PRL | 2 | 0 | 0 | 2 | -0.000004 | 0.000044 | 0.000044 | 0.000053 |
| DJ-RTG | DJ:N_GPRW | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-RTG | DJ:N_PREL | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-RTG | DJ:npress | 0 | 0 | 0 | 0 | — | — | — | — |
| DJ-RTG | DJ:P_TAP | 2 | 1 | 0 | 1 | -0.017 | -0.000057 | -0.000057 | 0.035 |


## 6. 绝对延时分布：IBKR原始Publish Time

下表为首次回调减原始Publish Time，单位秒。部分时间截到分钟，**不能直接解释为准确的上游传输耗时，也不能据此判定“原发后数秒”**。


| 类别 | provider | N | P50秒 | P90 | P95 | 最大 |
|---|---|---|---|---|---|---|
| pr | DJ-GM | 42 | 19.820 | 43.600 | 51.861 | 60.503 |
| pr | DJ-N | 41 | 18.757 | 43.851 | 52.302 | 60.503 |
| pr | DJ-RT | 1 | 31.615 | 31.615 | 31.615 | 31.615 |
| pr | DJ-RTA | 1 | 14.714 | 14.714 | 14.714 | 14.714 |
| pr | DJ-RTG | 2 | 23.296 | 31.836 | 31.836 | 31.836 |
| ordinary | DJ-GM | 187 | 32.993 | 60.503 | 64.937 | 100.206 |
| ordinary | DJ-N | 168 | 38.194 | 60.503 | 64.131 | 83.851 |
| ordinary | DJ-RT | 81 | 33.198 | 58.566 | 62.814 | 71.771 |
| ordinary | DJ-RTA | 31 | 39.709 | 83.851 | 123.613 | 123.614 |
| ordinary | DJ-RTE | 18 | 35.576 | 62.312 | 64.132 | 64.132 |
| ordinary | DJ-RTG | 108 | 35.403 | 62.313 | 71.771 | 123.614 |


不同provider的全部稿件集合并不相同，该表不能替代同稿配对。普通新闻包括指数行情表、评论、拆稿和更新，计数不自动等于新的可交易事件。

## 7. 正文获取时间、授权与完整性

“标题后正文时间”是本探针实际收到正文的时间差；另列排队与请求往返，避免将探针限流排队误认为IBKR准备正文慢。由于先到的provider往往先入队，直接比较标题到正文分布也不能独立识别付费服务端优势。


| provider | 尝试文章含旧稿 | 请求含重试 | 成功文章含旧稿 | 自然成功N | 标题后P50秒 | P90 | P95 | 本地排队P95 | 发送至正文P95 |
|---|---|---|---|---|---|---|---|---|---|
| DJ-GM | 72 | 72 | 72 | 71 | 0.485 | 3.279 | 3.712 | 3.279 | 0.660 |
| DJ-N | 71 | 71 | 71 | 70 | 0.697 | 3.194 | 3.939 | 3.536 | 0.669 |
| DJ-RT | 31 | 31 | 31 | 30 | 0.678 | 3.034 | 3.948 | 3.305 | 0.659 |
| DJ-RTA | 32 | 35 | 31 | 31 | 0.511 | 1.222 | 3.079 | 1.055 | 0.667 |
| DJ-RTE | 19 | 19 | 19 | 18 | 0.691 | 1.383 | 1.763 | 1.306 | 0.618 |
| DJ-RTG | 32 | 32 | 32 | 31 | 1.164 | 3.802 | 3.948 | 3.556 | 0.675 |


配对成功且正文SHA完全一致的全部故事为69篇，PR为41篇。相同正文证明这些已验证样本没有由DJ-GM额外解锁不同版本全文；不能外推所有新闻或所有账户。

请求顺序与服务端缓存状态没有随机化对照，先请求的版本可能影响后一次的缓存命中；正文接收先后不作为服务等级的因果判定。所有成功/失败均保留，未以成功结果掩盖重试。

正文成功条件采用解析后文本超过200字符，只是非空工程筛查，**不等于原始新闻稿百分之百完整**。API可能把长稿拆为-2-/-3-多个组件；每篇正文完整回执不等于所有组件已齐。完整性另检查正文首尾、END标记、联系方式/附表及同稿原文，不用字符数替代结论；本轮的原稿核对与人工抽查如下。

已进一步把保存的原稿正文与同主题API组件合并文本作5词片段覆盖检查（格式与网站附加文本会降低分数），结果如下。它用于发现明显截断，不能代替逐字认证，也不把不同语言原文与英文译文误配。


| 原稿标题 | provider | 原稿字符 | API组件数 | 原稿5词片段覆盖 | API含END标记 |
|---|---|---|---|---|---|
| DAZED INC. ANNOUNCES APPROVED DEBT CANCELLATIONS, PREFERRED EQUITY CONVERSIONS, AND 2027 EXECUTIVE ALIGNMENT TO STRENGTHEN BALANCE SHEET | DJ-GM | 3754 | 1 | 0.990 | True |
| DAZED INC. ANNOUNCES APPROVED DEBT CANCELLATIONS, PREFERRED EQUITY CONVERSIONS, AND 2027 EXECUTIVE ALIGNMENT TO STRENGTHEN BALANCE SHEET | DJ-N | 3754 | 1 | 0.990 | True |
| Red Sea Global opens FAENA The Red Sea on Shura’s only private island | DJ-GM | 5922 | 1 | 0.959 | True |
| Heritage to Present at Sidoti Virtual Year End Conference | DJ-GM | 1222 | 1 | 0.910 | True |
| Heritage to Present at Sidoti Virtual Year End Conference | DJ-N | 1222 | 1 | 0.910 | True |
| Jack Henry Investigation Notice: SueWallSt Notifies Investors of Pending Investigation Into Jack Henry (JKHY) | DJ-GM | 4671 | 1 | 0.962 | True |
| Jack Henry Investigation Notice: SueWallSt Notifies Investors of Pending Investigation Into Jack Henry (JKHY) | DJ-N | 4671 | 1 | 0.962 | True |
| Christian Dior : Information on the candidates for appointment to the Supervisory Board and availability of preparatory documents | DJ-GM | 2161 | 1 | 1.000 | True |
| Christian Dior : Information on the candidates for appointment to the Supervisory Board and availability of preparatory documents | DJ-N | 2161 | 1 | 1.000 | True |
| Jones Soda Co. Voluntarily Delists from the Canadian Securities Exchange | DJ-GM | 1677 | 2 | 0.984 | True |
| Jones Soda Co. Voluntarily Delists from the Canadian Securities Exchange | DJ-N | 1677 | 2 | 0.984 | True |
| Weekly share repurchase program transaction details | DJ-GM | 7071 | 1 | 0.862 | True |
| Weekly share repurchase program transaction details | DJ-N | 7071 | 1 | 0.862 | True |
| Nexon Nominates Daehyun Kang as President and CEO | DJ-GM | 4029 | 1 | 0.987 | True |
| Nexon Nominates Daehyun Kang as President and CEO | DJ-N | 4029 | 1 | 0.987 | True |
| Nexon Nominates Daehyun Kang as President and CEO | DJ-RTA | 4029 | 2 | 0.987 | True |
| Nexon Nominates Daehyun Kang as President and CEO | DJ-RTG | 4029 | 2 | 0.987 | True |
| Canada Nickel Welcomes Federal Recognition of Proposed Swiss Steel Group Partnership | DJ-GM | 7440 | 2 | 0.979 | True |
| Canada Nickel Welcomes Federal Recognition of Proposed Swiss Steel Group Partnership | DJ-N | 7440 | 2 | 0.979 | True |
| SEABOURN'S "LUXURY MEETS EXPLORATION EVENT" OFFERS EXCLUSIVE SAVINGS UP TO 25% | DJ-GM | 5812 | 1 | 0.799 | True |
| SEABOURN'S "LUXURY MEETS EXPLORATION EVENT" OFFERS EXCLUSIVE SAVINGS UP TO 25% | DJ-N | 5812 | 1 | 0.799 | True |
| Albemarle Investigation Notice: SueWallSt Notifies Investors of Pending Investigation Into Albemarle (ALB) | DJ-GM | 4640 | 1 | 0.962 | True |
| Albemarle Investigation Notice: SueWallSt Notifies Investors of Pending Investigation Into Albemarle (ALB) | DJ-N | 4640 | 1 | 0.962 | True |
| Century Communities Announces Model Grand Opening at Gierson Ranch, Offering New Homes Near Historic Downtown Murrieta, California | DJ-GM | 6839 | 1 | 0.972 | True |
| Century Communities Announces Model Grand Opening at Gierson Ranch, Offering New Homes Near Historic Downtown Murrieta, California | DJ-N | 6839 | 1 | 0.972 | True |
| Unity Bank Promotes Minsu Kim to Chief Lending Officer | DJ-GM | 2336 | 1 | 0.971 | True |
| Unity Bank Promotes Minsu Kim to Chief Lending Officer | DJ-N | 2336 | 1 | 0.971 | True |
| Unity Bank Promotes Minsu Kim to Chief Lending Officer | DJ-RT | 2336 | 1 | 0.971 | True |
| Unity Bank Promotes Minsu Kim to Chief Lending Officer | DJ-RTG | 2336 | 1 | 0.971 | True |
| Silver Revival Co. Launches At-Home Silver Plating Powder for Restoring Worn Silverplate | DJ-GM | 2753 | 1 | 0.983 | True |
| Silver Revival Co. Launches At-Home Silver Plating Powder for Restoring Worn Silverplate | DJ-N | 2753 | 1 | 0.983 | True |
| HP Introduces New AI-Powered Innovations to Help Organizations Manage Intelligent Workplaces | DJ-GM | 10497 | 1 | 0.894 | False |
| HP Introduces New AI-Powered Innovations to Help Organizations Manage Intelligent Workplaces | DJ-N | 10497 | 1 | 0.894 | False |
| HP Brings Trusted AI to Work with Connected Intelligence Across Devices, Security, and Management | DJ-GM | 16817 | 1 | 0.558 | False |
| HP Brings Trusted AI to Work with Connected Intelligence Across Devices, Security, and Management | DJ-N | 16817 | 1 | 0.558 | False |
| HP Launches HP Wolf for AI to Contain Rogue Agents and Shine a Light on Shadow AI | DJ-GM | 13621 | 1 | 0.710 | False |
| HP Launches HP Wolf for AI to Contain Rogue Agents and Shine a Light on Shadow AI | DJ-N | 13621 | 1 | 0.710 | False |
| HP Advances Connected Work Experiences with HP IQ and HP Project Clarity | DJ-GM | 9216 | 1 | 0.986 | True |
| HP Advances Connected Work Experiences with HP IQ and HP Project Clarity | DJ-N | 9216 | 1 | 0.986 | True |
| HP Brings AI to Document Work and Simplifies Enterprise Printer Management | DJ-GM | 12541 | 1 | 0.743 | False |
| HP Brings AI to Document Work and Simplifies Enterprise Printer Management | DJ-N | 12541 | 1 | 0.743 | False |


人工抽查DAZED/Heritage/Christian Dior英文原稿，原稿词数分别539/176/339，未对齐词数1/5/0；差异为网站解析合并词或脱敏邮箱标记，未见这些样本的核心段落缺失。对应GM与N正文SHA完全相同，未见付费额外解锁内容。证据`body-text-audit.jsonl`；这三例不代表全体原稿均完整。

失败、超时、迟到及重试完整保留。启动时DJ-RTA一篇旧稿反复返回10172 No data available，属于快照正文能力样本，未混入自然新稿延时或付费优劣。成功回调只说明正文最迟在本次响应时可获取，无法精确知道服务端首次准备好时刻。

### 7.1 候选增量与历史内容的补充正文权限核验

对正文采样限额外的代表性窗口新增内容另作一次延后请求。以下不计入“标题后正文时效”，仅验证当前API是否提供实质内容，而非标题/跳转链接：


| 标题 | articleId | articleType | 解析后字符 | DJ END标记 | 正文回执 |
|---|---|---|---|---|---|
| Ethereum Rises 5.1% -- Crypto Mover Update | DJ-GM$1ffdf06b | 0 | 901 | True | 成功 |
| Bitcoin Rises 7.2% -- Crypto Mover Update | DJ-GM$1ffdf074 | 0 | 907 | True | 成功 |
| WSJ Pro \| Private Equity: PE Daily: Venture Firms Hit the Gas on AI Deals -- WSJ Newsletter | DJ-GM$1ffa8315 | 0 | 10204 | False | 成功 |


两条Crypto Mover含实质行情描述；WSJ Pro PE简报返回约一万字符正文，并非仅标题，但经第2.1节复核属于12月8日旧稿，不能计入新增自然新闻覆盖。简报没有统一DJ END标记，不以此认定截断；未重新取得其官网全文做逐字完整性核验。

旧免费权限包含DJNL，故另以DJNL:DJNL_ALL作25秒只读核查，仅返回North American Morning Briefing，未见同篇PE简报。短时快照不证明其全部档案都没有该内容；本轮也未全量并行订阅Briefing等第三方免费服务。因此“窗口新增”始终限定本轮观测入口，不断言所有免费来源无法取得。

## 8. 原始Newswire与其他消息源交叉验证

通过规范化完整标题与生产已保存的原始GN/Business Wire/PR Newswire文章匹配，且源listing/发布时间与IBKR原始时间相差不超过10分钟，排除每周回购等重复标题的旧稿误配；原始正文5词片段在同主题API正文中的覆盖至少75%，才进入下表时间统计。此为保守身份核验，不保证召回IBKR重打时间戳的严重迟到稿。取官网解析 metadata.publisher_published_at，保留HTTP状态及解析方式。下表“减直接源发现”负数表示IBKR比当前DoxAgent直接源更早发现；正数表示直接源更早。直接源首次发现包含自己的轮询等待，不能当成原发时刻。


| article key | 原始源 | 网页标注发布时间UTC | 对网页时间延时秒 | 减直接源发现秒 | 原文URL |
|---|---|---|---|---|---|
| DJ-GM\|DJ-GM$1ffdeb83 | globenewswire_massive | 2026-12-09T17:32:19+00:00 | 1.944 | -76.238 | https://www.globenewswire.com/news-release/2026/12/09/3418608/0/en/dazed-inc-announces-approved-debt-cancellations-preferred-equity-conversions-and-2027-executive-alignment-to-strengthen-balance-sheet.html |
| DJ-N\|DJ-N$1ffdeb83 | globenewswire_massive | 2026-12-09T17:32:19+00:00 | 1.949 | -76.233 | https://www.globenewswire.com/news-release/2026/12/09/3418608/0/en/dazed-inc-announces-approved-debt-cancellations-preferred-equity-conversions-and-2027-executive-alignment-to-strengthen-balance-sheet.html |
| DJ-GM\|DJ-GM$1ffdec1e | globenewswire_massive | 2026-12-09T17:38:35+00:00 | -11.025 | -133.072 | https://www.globenewswire.com/news-release/2026/12/09/3418611/0/en/red-sea-global-opens-faena-the-red-sea-on-shura-s-only-private-island.html |
| DJ-GM\|DJ-GM$1ffded38 | prnewswire_massive | 2026-12-09T17:43:00+00:00 | 69.291 | -91.271 | https://www.prnewswire.com/news-releases/heritage-to-present-at-sidoti-virtual-year-end-conference-302962295.html |
| DJ-N\|DJ-N$1ffded38 | prnewswire_massive | 2026-12-09T17:43:00+00:00 | 69.590 | -90.972 | https://www.prnewswire.com/news-releases/heritage-to-present-at-sidoti-virtual-year-end-conference-302962295.html |
| DJ-GM\|DJ-GM$1ffdee07 | prnewswire_massive | 2026-12-09T17:47:00+00:00 | 2.219 | -67.525 | https://www.prnewswire.com/news-releases/jack-henry-investigation-notice-suewallst-notifies-investors-of-pending-investigation-into-jack-henry-jkhy-302962218.html |
| DJ-N\|DJ-N$1ffdee07 | prnewswire_massive | 2026-12-09T17:47:00+00:00 | 2.485 | -67.259 | https://www.prnewswire.com/news-releases/jack-henry-investigation-notice-suewallst-notifies-investors-of-pending-investigation-into-jack-henry-jkhy-302962218.html |
| DJ-GM\|DJ-GM$1ffdee4d | globenewswire_massive | 2026-12-09T17:48:45+00:00 | -14.387 | -66.725 | https://www.globenewswire.com/news-release/2026/12/09/3418613/0/en/christian-dior-information-on-the-candidates-for-appointment-to-the-supervisory-board-and-availability-of-preparatory-documents.html |
| DJ-N\|DJ-N$1ffdee4d | globenewswire_massive | 2026-12-09T17:48:45+00:00 | -14.085 | -66.422 | https://www.globenewswire.com/news-release/2026/12/09/3418613/0/en/christian-dior-information-on-the-candidates-for-appointment-to-the-supervisory-board-and-availability-of-preparatory-documents.html |
| DJ-GM\|DJ-GM$1ffdee5c | prnewswire_massive | 2026-12-09T17:48:00+00:00 | 76.078 | -54.292 | https://www.prnewswire.com/news-releases/jones-soda-co-voluntarily-delists-from-the-canadian-securities-exchange-302962299.html |
| DJ-N\|DJ-N$1ffdee5c | prnewswire_massive | 2026-12-09T17:48:00+00:00 | 76.339 | -54.031 | https://www.prnewswire.com/news-releases/jones-soda-co-voluntarily-delists-from-the-canadian-securities-exchange-302962299.html |
| DJ-GM\|DJ-GM$1ffdeea6 | globenewswire_massive | 2026-12-09T17:50:09+00:00 | -13.833 | -41.990 | https://www.globenewswire.com/news-release/2026/12/09/3418614/0/en/weekly-share-repurchase-program-transaction-details.html |
| DJ-N\|DJ-N$1ffdeea6 | globenewswire_massive | 2026-12-09T17:50:09+00:00 | -13.526 | -41.683 | https://www.globenewswire.com/news-release/2026/12/09/3418614/0/en/weekly-share-repurchase-program-transaction-details.html |
| DJ-GM\|DJ-GM$1ffdeedd | businesswire_massive | 2026-12-09T17:51:00+00:00 | 74.474 | -35.138 | https://www.businesswire.com/news/home/20261209856172/en/Nexon-Nominates-Daehyun-Kang-as-President-and-CEO |
| DJ-N\|DJ-N$1ffdeedd | businesswire_massive | 2026-12-09T17:51:00+00:00 | 74.477 | -35.134 | https://www.businesswire.com/news/home/20261209856172/en/Nexon-Nominates-Daehyun-Kang-as-President-and-CEO |
| DJ-RTA\|DJ-RTA$1ffdeedd | businesswire_massive | 2026-12-09T17:51:00+00:00 | 74.714 | -34.898 | https://www.businesswire.com/news/home/20261209856172/en/Nexon-Nominates-Daehyun-Kang-as-President-and-CEO |
| DJ-RTG\|DJ-RTG$1ffdeedd | businesswire_massive | 2026-12-09T17:51:00+00:00 | 74.755 | -34.856 | https://www.businesswire.com/news/home/20261209856172/en/Nexon-Nominates-Daehyun-Kang-as-President-and-CEO |
| DJ-GM\|DJ-GM$1ffdefe7 | prnewswire_massive | 2026-12-09T18:00:00+00:00 | 37.968 | 27.252 | https://www.prnewswire.com/news-releases/canada-nickel-welcomes-federal-recognition-of-proposed-swiss-steel-group-partnership-302961878.html |
| DJ-N\|DJ-N$1ffdefe7 | prnewswire_massive | 2026-12-09T18:00:00+00:00 | 37.977 | 27.261 | https://www.prnewswire.com/news-releases/canada-nickel-welcomes-federal-recognition-of-proposed-swiss-steel-group-partnership-302961878.html |
| DJ-GM\|DJ-GM$1ffdf302 | prnewswire_massive | 2026-12-09T18:18:00+00:00 | 70.691 | -89.631 | https://www.prnewswire.com/news-releases/seabourns-luxury-meets-exploration-event-offers-exclusive-savings-up-to-25-302962327.html |
| DJ-N\|DJ-N$1ffdf302 | prnewswire_massive | 2026-12-09T18:18:00+00:00 | 70.993 | -89.330 | https://www.prnewswire.com/news-releases/seabourns-luxury-meets-exploration-event-offers-exclusive-savings-up-to-25-302962327.html |
| DJ-GM\|DJ-GM$1ffdf466 | prnewswire_massive | 2026-12-09T18:26:00+00:00 | 3.355 | -66.404 | https://www.prnewswire.com/news-releases/albemarle-investigation-notice-suewallst-notifies-investors-of-pending-investigation-into-albemarle-alb-302962239.html |
| DJ-N\|DJ-N$1ffdf466 | prnewswire_massive | 2026-12-09T18:26:00+00:00 | 3.355 | -66.404 | https://www.prnewswire.com/news-releases/albemarle-investigation-notice-suewallst-notifies-investors-of-pending-investigation-into-albemarle-alb-302962239.html |
| DJ-GM\|DJ-GM$1ffdf5fb | prnewswire_massive | 2026-12-09T18:35:00+00:00 | 43.600 | -116.843 | https://www.prnewswire.com/news-releases/century-communities-announces-model-grand-opening-at-gierson-ranch-offering-new-homes-near-historic-downtown-murrieta-california-302962351.html |
| DJ-N\|DJ-N$1ffdf5fb | prnewswire_massive | 2026-12-09T18:35:00+00:00 | 43.851 | -116.592 | https://www.prnewswire.com/news-releases/century-communities-announces-model-grand-opening-at-gierson-ranch-offering-new-homes-near-historic-downtown-murrieta-california-302962351.html |
| DJ-GM\|DJ-GM$1ffdf673 | globenewswire_massive | 2026-12-09T18:38:31+00:00 | 0.614 | -95.702 | https://www.globenewswire.com/news-release/2026/12/09/3418642/34252/en/unity-bank-promotes-minsu-kim-to-chief-lending-officer.html |
| DJ-N\|DJ-N$1ffdf673 | globenewswire_massive | 2026-12-09T18:38:31+00:00 | 0.615 | -95.701 | https://www.globenewswire.com/news-release/2026/12/09/3418642/34252/en/unity-bank-promotes-minsu-kim-to-chief-lending-officer.html |
| DJ-RT\|DJ-RT$1ffdf673 | globenewswire_massive | 2026-12-09T18:38:31+00:00 | 0.615 | -95.701 | https://www.globenewswire.com/news-release/2026/12/09/3418642/34252/en/unity-bank-promotes-minsu-kim-to-chief-lending-officer.html |
| DJ-RTG\|DJ-RTG$1ffdf673 | globenewswire_massive | 2026-12-09T18:38:31+00:00 | 0.836 | -95.479 | https://www.globenewswire.com/news-release/2026/12/09/3418642/34252/en/unity-bank-promotes-minsu-kim-to-chief-lending-officer.html |
| DJ-GM\|DJ-GM$1ffdf77d | globenewswire_massive | 2026-12-09T18:44:08+00:00 | 1.043 | -88.140 | https://www.globenewswire.com/news-release/2026/12/09/3418649/0/en/silver-revival-co-launches-at-home-silver-plating-powder-for-restoring-worn-silverplate.html |
| DJ-N\|DJ-N$1ffdf77d | globenewswire_massive | 2026-12-09T18:44:08+00:00 | 1.306 | -87.877 | https://www.globenewswire.com/news-release/2026/12/09/3418649/0/en/silver-revival-co-launches-at-home-silver-plating-powder-for-restoring-worn-silverplate.html |



| provider | 去重原稿N | 负差值N | 有符号差P50秒 | 有符号差P95 | 非负差N | 非负差P50秒 | 非负差P90 | 非负差P95 | 0–5秒数量 |
|---|---|---|---|---|---|---|---|---|---|
| DJ-GM | 14 | 3 | 2.787 | 76.078 | 11 | 37.968 | 74.474 | 76.078 | 5 |
| DJ-N | 13 | 2 | 3.355 | 76.339 | 11 | 37.977 | 74.477 | 76.339 | 5 |
| DJ-RT | 1 | 0 | 0.615 | 0.615 | 1 | 0.615 | 0.615 | 0.615 | 1 |
| DJ-RTA | 1 | 0 | 74.714 | 74.714 | 1 | 74.714 | 74.714 | 74.714 | 0 |
| DJ-RTG | 2 | 0 | 37.796 | 74.755 | 2 | 37.796 | 74.755 | 74.755 | 1 |


这个子集受原始源是否抓取、标题是否一致、页面能否解析影响，有选择偏差。上面时间统计已按原稿URL×provider去重，取该原稿首次回调，避免Jones Soda/Canada Nickel等同名多版本重复计权；没有把不同provider行当作独立事件。非负子集单独统计仅用于展示，排除负值后的分布也有选择偏差，不视为全体真实时延。官网标注时间仍非外部探测到的实际首次可访问时间；日期字符串包含秒不保证发布方没有取整。服务器时间与发布方时钟的细小偏差也未独立校准。

**时间基准异常必须保留**：Red Sea Global、Christian Dior等稿件的IBKR回调早于GN网页datePublished约11–14秒，产生负差值。可能涉及稿件先向数据分销通道投递、网站稍后公开、页面元数据语义或时钟差；本轮不能区分具体原因。负值不裁成0，也不当作“负传输耗时”或“5秒内成功”；因此表中分布严格是“相对网页标注时间的有符号差”，不是已校准的因果传输时延。直接重新GET三个GN页面均403，官网时间复核依赖生产已保存的200/DOM解析回执（`wire-page-verification.jsonl`），未宣称本次直接HTTP成功。

典型DAZED：官网标注17:32:19 UTC；DJ-GM17:32:20.943708、DJ-N17:32:20.949380到达，分别1.943708/1.949380秒。IBKR原始Publish17:32:00会给出约20.94秒表观延时。该例展示“相对官网标注时刻数秒到达”的个例，且并非付费独享；不能将其扩展为严格首次公开时间或稳定P95承诺。

## 9. 覆盖增量与独家性审查

窗口内仅见DJ-GM的代表样本（先按内部ID和完整标题排除已配对项）：


| 类别 | 付费去重文章键 | 原有流去重文章键 | 交集 | 付费窗口独有 | 原有窗口独有 | Jaccard |
|---|---|---|---|---|---|---|
| all | 229 | 218 | 203 | 26 | 15 | 0.832 |
| pr | 42 | 41 | 41 | 1 | 0 | 0.976 |
| ordinary | 187 | 177 | 162 | 25 | 15 | 0.802 |



| article key | PR | 至结束未见原有同稿秒数 | 标题 |
|---|---|---|---|
| DJ-GM\|DJ-GM$1ffdebfc | False | 4927.378 | ICE Futures U.S. Cocoa Settlements - Dec 9 |
| DJ-GM\|DJ-GM$1ffdec1e | True | 4855.386 | Press Release: Red Sea Global opens FAENA The Red Sea on Shura's only private island |
| DJ-GM\|DJ-GM$1ffded9d | False | 4438.028 | ICE Gas Oil/Brent Crude Oil/WTI Open Interest - Dec 9 |
| DJ-GM\|DJ-GM$1ffdeda0 | False | 4436.058 | ICE Gas Oil/Brent Crude Oil/WTI Open Interest -2- |
| DJ-GM\|DJ-GM$1ffdf06b | False | 3497.082 | Ethereum Rises 5.1% -- Crypto Mover Update |
| DJ-GM\|DJ-GM$1ffdf074 | False | 3493.577 | Bitcoin Rises 7.2% -- Crypto Mover Update |
| DJ-GM\|DJ-GM$1ffdf13d | False | 3235.641 | ICE Europe Robusta Coffee Close - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf1ff | False | 2859.155 | ICE Futures U.S. Coffee Settlements - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf277 | False | 2628.369 | Euronext Closing Rapeseed Futures - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf292 | False | 2568.841 | Euronext Closing Corn Futures - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf440 | False | 2045.345 | Euronext Closing Wheat Futures - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf455 | False | 2039.782 | ICE Europe Closing Wheat Futures - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf4c3 | False | 1738.544 | CME 2-Day Average Lean Hog Index Values - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf4ca | False | 1733.048 | Nymex/Comex Globex Metals Futures Hourly Price Update |
| DJ-GM\|DJ-GM$1ffdf4d7 | False | 1727.202 | Nymex Globex Energy Futures Hourly Price Update |
| DJ-GM\|DJ-GM$1ffdf508 | False | 1654.526 | CattleFax 6-State, Kansas/Panhandle Fed Steer Price - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf653 | False | 1318.052 | International Coffee Organization Prices |
| DJ-GM\|DJ-GM$1ffdf6ca | False | 1155.710 | U.S. Grain: Corn Midday Gulf Barge Basis - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf6dc | False | 1117.489 | USDA: OKC West Livestock Auction - El Reno, OK - 12/09/2026 |
| DJ-GM\|DJ-GM$1ffdf6dd | False | 1117.228 | USDA: OKC West Livestock Auction - El Reno, OK - 12/09/2026 -2- |
| DJ-GM\|DJ-GM$1ffdf71a | False | 1037.313 | U.S. Grain: Soybean Midday Gulf Barge Basis - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf78a | False | 875.475 | U.S. Grain: Wheat Midday Gulf Barge Basis - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf7da | False | 840.382 | Daily Grain Receipts and Shipments - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf818 | False | 754.990 | ICE Europe Cocoa Close - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf828 | False | 746.798 | ICE Europe Coffee,Cocoa,Sugar Volume and Open Interest - Dec 9 |
| DJ-GM\|DJ-GM$1ffdf9ff | False | 290.962 | Wheat Under Pressure by Global Fundamentals -- Market Talk |


这里的“未配对”严格限定本轮所测provider、合约、时窗和匹配规则。相同内容可能稍晚到达、改标题、换ID、存在于未订阅分类，或在启动前已有原有稿。已额外审查同实质标题、不同ID且时间邻近的原有副本，候选保留于unmatched_paid_same_title_review，不能将未配对自动等同独家。旧PE简报已剔除；公开PR本身也不能仅凭API少一份副本称为独家。

对DoxAgent的价值还取决于与监测公司的相关性、是否首发可交易事实、原始源能否更早获取。市场结算表/海外酒店新闻等覆盖增加不能直接换算成收益，不能据文章数为78美元付费作收益承诺。

## 10. 原有入口升级后是否改善

订阅前报告中DJ-N PR N=28，基于IBKR时间的P50约55.400秒、P95约195.239秒；本轮同名provider分布见第6节。前轮与本轮处于不同时段，文章、发布方时间精度、稿件批次和上游负载均不同；前轮没有PR三通道自然配对。

本轮若出现更低的绝对延时，只能称为这次窗口的观测变化。无法从两个不同时窗推出“旧入口因为付费被加速”，也无法证明旧入口完全没受订阅影响。严格识别需要同刻、同稿、不同用户权限的对照；本轮没有创建第二用户、重复购买数据或更改账户权限。

## 11. 延时机制与Fast Lane可行性

1. **原始发布时间与分钟时间戳误差**：DAZED展示约19秒差异；优先采用同稿回调差与原稿秒级时间，而非未校正PublishTime。
2. **共同上游故事及多provider分发**：相同内部ID、标题和正文SHA，配合近同时回调，支持共同故事进入不同授权/分类路径的解释；客户端不能证明IBKR内部队列、优先级或物理链路完全相同。
3. **分类/过滤扇出与SDK接收顺序**：多个NEWS订阅可对同稿重复回调，几十微秒/毫秒顺序可能受服务端扇出、网络包顺序和客户端串行回调影响。高“首发胜率”本身不是高价值时效优势。
4. **个股关联分发与BroadTape是不同能力**：若GM个股流无回调而BroadTape正常，就不能直接把GM代码塞进当前个股适配器并宣称已取得新数据；须先验证自然按ticker回调，或设计BroadTape到实体映射。该设计未在本轮实施。
5. **正文抓取有独立排队与往返**：标题先到不能保证整篇稿件在相同时间已可供模型使用；本地队列、重试、multipart齐备都要单独测量。本轮给出拆分数据，不将它们混成单一供应商延时。
6. **当前测试没有DoxAgent入队/编排/事务改造**：新增provider即使有少量领先，也不会自动消除原case的Runtime非模型延时。是否值得建立独立Fast Lane，必须先有稳定的独立增量证据，再评估去重、公司匹配、正文策略及入口到策略执行路径。

## 12. 78美元价值判定的证据标准

- **为了PR同稿提速付费**：看第5节领先1秒/5秒比例与第8节校正后的绝对分布。只有覆盖更多而没有同稿显著提前，不能称为PR极速服务。
- **为了普通财经独有内容付费**：看第9节未配对内容是否与监测公司/宏观风险相关；可有独立研究价值，但不能用此替代PR加速目标。
- **为了全文权限付费**：本窗相同正文SHA的配对数和正文成功率是证据；没有观察到的付费解锁价值不能凭产品名推断。
- **是否长期续费**：本轮给出技术与样本证据，不实施续订/退订。单窗口不足以保证未来交易收益；结论应明确区分已证明的新增权限、已观察的覆盖差异和未证明的稳定加速。

## 13. 交付与复现

- `eval/ibkr_institutional_20261210/capabilities.py`、`sample.py`、`ticker_capability.py`：隔离只读探针。
- `analyze.py`：按完整provider键去重、内部ID+实质标题配对、冷启动/截止后回调/旧稿重打时间剔除、正文SHA校验与分类统计；`verify_analysis.py`包含相应合成反例检查。
- `directory-recovered.json`、`directory-events.jsonl`、`contract-diff.json`：新增provider与目录比较。
- `analysis-final.json`、`wire-final.json`、正式原始`receipts`：全部时效、正文与错误回执；中途`interim`不是最终验收。
- `cleanup-final.json`、`evidence-sha256.json`：探针退出、生产容器状态及证据完整性。采集器StartedAt/健康与最终残留进程以该回执为准，不以主观观察代替。
- 语法检查、跨provider ID匹配、同ID不同实质标题拒配、包装前缀对齐、multipart主题合并、冷启动/时间重打剔除和无下单API静态检查已完成。最终endpoint回执再次确认LIVE U前缀、serverVersion228、ibapi1053.1与9个provider；探针请求后主动断开。变更已追加changelog。

## 14. 官方依据

- [News Providers](https://www.interactivebrokers.com/docs/tws-api/doc/news/providers)：当前用户权限发现与API News Configuration。
- [Contract Specific / BroadTape News](https://www.interactivebrokers.com/docs/tws-api/doc/news/live-headlines)：个股tick292与NEWS合约。
- [Historical News](https://www.interactivebrokers.com/docs/tws-api/doc/news/historical-headlines)：历史标题请求合同；本轮仅能力验证。
- [News Articles](https://www.interactivebrokers.com/docs/tws-api/doc/news/articles)：正文请求与文本/PDF类型。
- [IBKR Research and News Offerings](https://portal.interactivebrokers.com/en/pricing/research-news-services.php)：Institutional Global产品和78美元公开标价；不作为API性能承诺。

当前真实授权以LIVE API回执为准，官网产品说明不代替本次实测。
