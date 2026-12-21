# Business Wire：HARMONi-3原稿约21分钟发现延迟补查

审计日期：2026-12-01。下文事件时间统一UTC；美东时间减5小时，北京时间加8小时。本轮仅只读查询、公开HTTP读取及本地证据分析，未修改生产采集行为。

## 结论与证据强度

进一步证据指向 **Business Wire HTTP newsroom发现路径的覆盖/可见性问题**，不能归并为代理异常，也不能据当前材料宣布“Business Wire晚了20分钟才正式发稿”。

已确认：DoxAgent并非整站统一延迟，正常稿件约一分钟内发现；同一整点批次出现部分正常、部分迟到、部分在现存发现库缺失的分化。HTTP抓取实现中“遇到任一已知URL就停止翻页”的覆盖假设不成立于所有同时间戳/补入旧时间稿件的列表；HTTP成功时不再对照RSS，进一步缺乏发现兜底。这是具体的程序覆盖风险，不是泛泛怀疑网络。

尚未唯一证明：本条在12:00—12:19是否已存在于当时HTTP第2页以后，或者其卡片确实到12:20才进入HTTP newsroom索引。两种情况均与现存回执兼容。历史逐页原始响应、RSS当时接收快照没有保留，不能用事后标注的pubDate替代当时可见性证据。

## 1. 169篇同源稿件的对照

查询生产`live_articles`中Business Wire在11月30日11:00—15:00首次发现的所有稿件，读取冻结内容的发布时间，共169篇。

| 指标 | 结果 |
|---|---|
| 发布时间→首次发现中位数 | 54.345秒 |
| P95 | 115.005秒 |
| 不超过120秒 | 162/169，95.9% |
| 超过180秒 | 7篇 |
| 最大值 | 1,255.258秒，Summit与Core Scientific同批 |

这里是已发现稿件的延时分布，有幸存者偏差；不能把没有发现记录的稿件排除后宣称召回率95.9%。

| 代表稿件 | 发布时间 | 首次发现 | 延时 |
|---|---|---|---|
| Harrison.ai Receives FDA Breakthrough Device Designation… | 12:00:00 | 12:00:53.347 | 53.35秒 |
| Redwire’s Ontario Facility Qualifies… | 12:00:00 | 12:00:53.347 | 53.35秒 |
| Palladyne AI's SwarmOS Sets Record… | 12:00:00 | 12:00:53.347 | 53.35秒 |
| Brenus Pharma Receives FDA Fast Track Designation… | 12:00:00 | 12:01:54.896 | 114.90秒 |
| Summit / Ivonescimab Plus Chemo… | 12:00:00 | 12:20:55.258 | 1,255.26秒 |
| Core Scientific Secures $1.125 Billion… | 12:00:00 | 12:20:55.258 | 1,255.26秒 |
| APi Group Announces Closing… | 12:30:00 | 12:40:55.291 | 655.29秒 |
| Ferring / Franklin Templeton / Powerlaw，3篇 | 13:00:00 | 13:15:51.832 | 各951.83秒 |

迟到稿件成批在同一轮被发现，且均记录`listing_page=1`。这既可能反映上游索引批次更新，也可能反映列表重新排列后的补捞；本身不能区分两者。

## 2. RSS与HTTP交叉核查

从生产机直连读取既有Business Wire RSS URL，HTTP 200，保留了2,028个item。Summit及Core Scientific均在RSS中，pubDate均为`Mon, 30 Nov 2026 12:00:00 UT`，对应ID分别为`20261130430288`和`20261130428492`。

RSS中12:00:00同一时刻共18篇：9篇在约53—115秒被发现，2篇在约21分钟被发现，7篇按Business Wire文章ID查询全部现存`live_articles`仍没有记录：

- Natera to Present 17 Abstracts… — `20261130441762`
- Middleby Appoints Amit Kakkar… — `20261130520935`
- Savolitinib plus TAGRISSO… — `20261130564005`
- Bidgely UtilityAI Now Connects to AWS Quick — `20261130645067`
- Veradermics to Present at Citi’s… — `20261130919642`
- CORSAIR and NVIDIA Announce Collaboration… — `20261130972177`
- CMI Financial Group Secures $100 Million… — `20261130959142`

“现存发现库未找到”是可核查的覆盖异常，不能单凭这一项声称历史上从未见过或断定由某一行程序造成。

更大窗口内，RSS的11:00—15:00发布稿共236篇，其中67篇未匹配上该窗口发现记录，集中在12:00、13:00、14:00整点批次。另查15:00以后首次发现的Business Wire稿件，没有发现发布时间仍属于该早期窗口的补捞记录。对其中12:00批次的7篇又不限制首次发现时间复查，仍无记录。

当前HTTP历史页也能返回这18篇：采集时第33—35页跨越12:00这一时间点。实际重复请求第33/34页三轮，并加入随机查询参数和`Cache-Control: no-cache`，该批次顺序保持一致，**没有复现当前分页随机乱序**。这排除了“当前接口必然每次乱序”的说法，但不能外推为原发时从未重新排序或补入卡片。

当前RSS与HTTP第一页的最新item可对应。RSS channel级pubDate/lastBuildDate与item级pubDate已区分，没有把channel构建时间误当成多出一条新稿。当前证据不支持“HTTP始终固定慢20分钟”。

## 3. 程序中可明确指出的问题

生产实际`poll_listing()`的核心停止条件是：

```python
if set(old).intersection(r.url for r in parsed) \
        or max(r.published_at for r in parsed) <= cutoff \
        or len(parsed) < recipe['size']:
    break
```

Business Wire每页10条，最多8页。只要当前页含任意一个旧URL，即使同页还有新URL，也不会再看下一页。这不是“已经覆盖了某个完整时间边界”的证明。

该规则依赖两个额外假设：旧卡片之后不会再出现新卡片；同时间戳卡片不会跨页补入或改变相对位置。公开RSS与实际历史HTTP页显示整点同秒稿件确实跨多个页面。若一组同秒稿分批进入列表，或旧卡片保留在较前位置，程序可在一个正常HTTP 200页上提前停止，漏掉后面的新URL。20分钟后卡片重新进入第一页，则又可能被补捞。

这解释了一个确实存在的失败机制；但由于缺少当时第一页/第二页的内容，**尚不能把上述条件与Summit的这一条延迟建立逐页的唯一因果链**。

另一个确定的架构缺口：RSS仅在HTTP请求或解析抛错时fallback。原发窗口的HTTP每轮均被判定为列表有效，所以RSS没有作为并行覆盖来源参与。即便RSS当时已经含有目标条目，这套实现也不会因为HTTP“成功但缺项”自动发现差异。不能把这个条件句写成“已证明RSS当时先到”。

## 4. 排除网络传输与下游处理的主要责任

11:55—12:25的SMMT Business Wire对应30轮均为CAPTURED。25轮完整物理记录显示每轮只有一次listing请求，状态200；例如12:10:47.856实际发送，12:10:48.285已收到响应，约429毫秒。

任务在12:10:11已dispatch，至实际发送前等待约36秒。其他轮次也有数十秒的发送前等待；目标轮12:20:11 dispatch至12:20:55列表接收约43秒。这会把30秒配置轮询拖成观察到的约60秒一轮，但无法单独解释目标稿20多分钟才首次发现。

目标稿发现后，约12秒即完成全文获取、投递并创建Case：

- 原发标注：12:00:00。
- HTTP列表发现：12:20:55.258。
- BODY完成：12:21:07.143。
- Case创建：12:21:07.443，`case_b577fb21f2f540308c76c86a4053adc4`。

因此没有证据把主要延迟归因于BODY、相关性过滤、Case排队或W3。未修改采集程序或重放生产业务。

## 5. 外部时间证据的边界

[Nasdaq的Business Wire原文转载](https://www.nasdaq.com/press-release/ivonescimab-plus-chemo-demonstrates-statistically-significant-clinically-meaningful)、[GuruFocus](https://www.gurufocus.com/news/9229827/ivonescimab-plus-chemo-demonstrates-statistically-significant-clinically-meaningful-pfs-improvement-compared-to-pembrolizumab-plus-chemo-in-1l-squamous-nsclc-reducing-risk-of-disease-progression-or)、[FinancialContent](https://markets.financialcontent.com/stocks/article/bizwire-2026-11-30-ivonescimab-plus-chemo-demonstrates-statistically-significant-and-clinically-meaningful-pfs-improvement-compared-to-pembrolizumab-plus-chemo-in-1l-squamous-nsclc-reducing-risk-of-disease-progression-or-death-by-30-and-improving-median-p)均标注07:00 ET；RSS也一致。它们支持官方发布时刻一致，却可能沿用上游pubDate，不能证明这些页面在07:00当秒已可访问。

DoxAgent保留的The Fly标题12:03:46和StreetInsider标题12:05:07证明事件至少很早已向外传播，但它们的正文当时分别受订阅/Google解链失败限制，没有保留“07:20前成功读取Business Wire全文”的独立抓取证据。不能将新闻内容早已传播等同于Business Wire HTTP newsroom当时已展示该稿。

## 6. 定位结果与后续验收

当前最窄的定位是：**主要延迟在HTTP发现/卡片可见性这一段；有具体的提前停止分页风险及“成功HTTP没有RSS覆盖兜底”的缺口。同整点多稿的覆盖异常具有系统性。** 网络请求本身和下游处理已不能解释21分钟主体。

目前更支持“HTTP发现路径不可靠”，不支持直接把责任全部归给Business Wire正式发稿晚。但本条究竟是上游newsroom索引晚入、还是已有卡片被扫描规则漏掉，历史证据尚不足以唯一选择。

后续若实施，应以同一秒钟并发采集HTTP逐页和RSS、按文章ID保存首次可见时间、页边界/已知重叠/缓存证据进行验收；覆盖到完整时间边界，而非遇任一已知URL即停；正常HTTP也应能够发现与RSS的缺项差异。这是待实施方向，不是已完成修复或已证明RSS零延迟。

原始证据目录：`artifacts/audits/smmt_harmoni3_20261201/`。本轮关键文件：`bw_cohort.json`、`bw_live_compare.json`、`rss.txt`、`bw_historical_pages.json`、`bw_tie_repeat.json`、`bw_missing_full_lookup.json`、`bw_late_recovered.json`；前轮物理请求与业务时间证据为`physical.json`、`details.json`、`cases.json`。
