# IVA 两条消息的 IBKR 订阅入口与当前 API 新闻能力

审查日期：2026-12-09。实时探测于北京时间22:03左右完成。只查询 provider 清单和IVA合约，没有修改订阅、创建新闻消费流、调用模型或提交订单。

## 1. 两条消息的实际来源

| Case | providerCode | API提供方名称 | articleId |
|---|---|---|---|
| case_645190d8e6a44e78bb10070352f9771f | DJ-N | Dow Jones Global Equity Trader | DJ-N$1ffbaa3c |
| case_811f754e11cd4f389909a7bb4307180c | DJ-N | Dow Jones Global Equity Trader | DJ-N$1ffbaa40 |

两条 Raw 的 transport 均为 `tick_292`，articleType均为0；标题经 `tickNews` 推送，正文通过 `reqNewsArticle(providerCode,articleId,[])` 获取。分别显示inventivapharma.com和GlobeNewswire，是稿件正文/URL来源；实际交付provider均是DJ-N。

DoxAgent订阅实现位于 `src/doxagent/message_bus_v2/ibkr_news.py`：

1. 建立IBKR会话后 `reqNewsProviders()` 获取已订阅的API provider代码。
2. 为IVA获取 `STK / SMART / USD` 合约。
3. 按个股订阅 `reqMktData(reqId,contract,"mdoff,292:<provider代码以+连接>",False,False,[])`。
4. `tickNews` 回调中保存实际 `providerCode` 和 `articleId`；再按这两个字段获取正文。

这是**个股新闻订阅入口**，不是 NEWS 合约的BroadTape全市场入口，也不是历史新闻补扫。现有代码订阅所有发现的provider，不仅限于DJ-N。

本次实时合约查询返回：IVA conId=433163489，STK，SMART，primaryExchange=NASDAQ，USD。此为当前合约核验；历史消息所属provider和实时传输类型则直接由当时Raw证据证明。

## 2. 当前连接实际返回的8个API新闻源

通过独立临时clientId查询生产数据端，LIVE 7497连接成功，`reqNewsProviders → newsProviders` 返回：

| 代码 | API返回名称 |
|---|---|
| BRFG | Briefing.com General Market Columns |
| BRFUPDN | Briefing.com Analyst Actions |
| DJ-N | Dow Jones Global Equity Trader |
| DJ-RT | Dow Jones Trader News |
| DJ-RTA | Dow Jones Top Stories Asia Pacific |
| DJ-RTE | Dow Jones Top Stories Europe |
| DJ-RTG | Dow Jones Top Stories Global |
| DJNL | Dow Jones Newsletters |

PAPER 7496在本次10秒连接等待内未完成连接，不能把它记为新闻源为空或没有订阅。当前8个provider的结论来自LIVE登录会话，不代表所有IBKR用户名或账户统一拥有这些权限。历史两条消息没有保存物理端点名称，因此不以本次LIVE可用倒推事发时必然走了哪一个socket。

`BZ`、`FLY`、`BRF` 未出现在本次返回列表，不能算当前已开通能力。IBKR文档有这些API新闻订阅的说明，但TWS界面可见的新闻与API授权并不等价。

本次确认的是当前会话返回的可用/已订阅API provider目录；没有逐一替每个provider验证个股实时流、BroadTape和历史查询的所有组合，也不承诺8个provider对任意个股都有稿件。

## 3. API提供的新闻调用入口

| 入口 | 调用与回调 | 用途 | 当前DoxAgent |
|---|---|---|---|
| provider发现 | reqNewsProviders → newsProviders | 查询当前用户的API新闻权限目录 | 使用 |
| 个股实时新闻 | reqMktData，generic tick 292 → tickNews | 按合约接收标题和文章ID | 使用；本次两条走此路 |
| 全市场BroadTape | provider专属NEWS合约 + reqMktData → tickNews | 接收某provider的全市场新闻 | 此ibkr_news适配器未实现；具体provider支持须分别核验 |
| 历史新闻标题 | reqHistoricalNews → historicalNews / historicalNewsEnd | 按conId和provider列表获取缓存新闻标题 | 使用，作为补漏/恢复路径 |
| 正文 | reqNewsArticle → newsArticle | 按providerCode和articleId取正文 | 使用 |
| IB系统公告 | reqNewsBulletins → updateNewsBulletin | IB/交易所状态等公告 | 不属于本案公司新闻路径 |

BroadTape和个股流是不同订阅方式；正文接口不是另一个新闻provider。系统公告也不是公司新闻的替代源。不能把provider数量、API方法数量和原始发布网站数量混算。

## 4. 证据与官方说明

- 历史Raw：`eval/iva_latency_audit_20261209/bus.json`。
- 本轮探测脚本：`eval/iva_ibkr_news_entry_audit_20261209/probe_providers.py`。
- 实时回执：`eval/iva_ibkr_news_entry_audit_20261209/providers.json`，ibapi=1053.1，临时clientId与生产新闻clientId73分离，查询后主动断开。
- [IBKR：News Providers](https://www.interactivebrokers.com/docs/tws-api/doc/news/providers)
- [IBKR：Contract Specific / BroadTape News](https://www.interactivebrokers.com/docs/tws-api/doc/news/live-headlines)
- [IBKR：Historical News](https://www.interactivebrokers.com/docs/tws-api/doc/news/historical-headlines)
- [IBKR：News Articles](https://www.interactivebrokers.com/docs/tws-api/doc/news/articles)
- [IBKR：IB Bulletins](https://www.interactivebrokers.com/docs/tws-api/doc/bulletins)

官方文档用于解释调用合同和授权边界，当前已开通provider清单以本次真实回调为准。


## 5. 专项复核：Dow Jones US Press Release / Global Press Releases

2026-12-09北京时间22:07左右，再次以独立clientId向LIVE 7497调用reqNewsProviders。回调仍为上述8个provider，没有独立名为Dow Jones US Press Release或Dow Jones Global Press Releases的条目，也没有可由此次目录确认对应这两个产品的独立providerCode。原始回执：`eval/iva_ibkr_news_entry_audit_20261209/press-catalog.json`。

IBKR官方[Research and News Offerings](https://www.interactivebrokers.com/en/pricing/research-news-services.php?menu=A)确实将这两个完整名称列在Dow Jones免费服务目录中。因此它们作为IBKR新闻服务产品确实存在，不能说IBKR没有这两项服务。但该产品目录不是API权限目录，不能把免费产品名称直接拼成tick292的providerCode。

当前能严格确认：这两个产品没有作为独立条目向本次LIVE API会话暴露；尚未取得其独立API代码或确认API可用的官方映射。因此不将其列为当前可直接新增接入的独立入口。不能从这个结果进一步推断所有IBKR账户都不能通过API获得它们，或断言两项产品的全部内容已包含在DJ-N里。

已知DJ-N确实送达本案两篇公司press release；这证明DJ-N包含这两篇新闻稿，不证明等价于完整US/Global Press Releases产品。未变更账户新闻订阅、API配置或生产采集逻辑。

### 5.1 后续真实 NEWS 合约枚举补充（23:13 实测结束）

后续三通道实测已取得更强证据：LIVE `NEWS / DJ` 合约链实际暴露 `DJ:LEN`（87703554，All News）、`DJ:N_GPRW`（86709571，Global Press Release News）、`DJ:N_PRL`（86710292，Press Releases on Newswires），三者均收到真实 tickNews。因此，上文“尚未确认入口”仅代表22:07时的provider目录核查状态，不能作为最终API不可用结论。

30分钟窗口中，LEN取得251篇有效自然新稿，PRL取得37篇；GPRW只返回5篇去重旧稿快照，没有可用于新稿时效评估的自然样本。全球新闻稿分类入口已经确认可订阅；GPRW的自然新稿时效、PRL与商业产品Dow Jones US Press Release的精确一对一映射仍未证明。完整结果见 [三通道实测报告](ibkr-news-api-three-channel-latency-test-20261209.md)。
