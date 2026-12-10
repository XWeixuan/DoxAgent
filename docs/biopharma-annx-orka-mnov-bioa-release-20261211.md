# ANNX / ORKA / MNOV / BIOA 消息源开发与发布（2026-12-11）

## 范围与实现

- `tdnet_medicinova`：MNOV专用、By Ticker、日语，固定证券代码4875（官方列表的48750）；HTTP直接读取官方iframe当日/前一日日本日期分页，严格按代码列过滤，不以正文或标题提及匹配。每周期重读暴露的分页，不保存列表HTML；真实空日与异常页区分。PDF沿用既有完整文档抽取，分钟时间明确为Asia/Tokyo；不引入Chrome/RSS。
- `ema_chmp_highlights`：ANNX专用、By Ticker、英文；保持用户给定Meeting Highlights+CHMP responsible_body=100002筛选，POST读取正常页面原有卡片，仅接纳CHMP Meeting Highlights。取卡片发布日期，不取会议日期。
- 既有`corporate_ir_press_releases`内新增`annx.press`、`orka.press`、`mnov.press`、`bioa.press`，归属隔离。四家NIR经既有固定`us-standard-5`出口POST列表，现有HTTP正文链路；Annexon使用announce卡片形态，其他三家复用NIR卡片。
- 两个专用源和四个IR任务均使用当前20秒周期，独立现有工作单元、HTTP容量与BODY队列；不新增浏览器、服务、队列或调度层。
- 订阅范围：四家全部已启用正式全局源（排除Reuters、Investing、InvestorsHub、Barron's）、四个指定医药源及IR；TDnet仅MNOV、EMA仅ANNX。测试隔离、退役和空入口源不复活。缺词的Search/Distribution/Massive绑定预配置并待词，不生成规则或提前激活ticker；同步进行中的初始化候选配置。

## 原站实测

生产网络直连四家NIR均403，固定既有美国出口GET/POST均200、每家10条，条目一致；POST为private/no-cache/must-revalidate。EMA指定筛选GET/POST均200、同为10条，POST返回不缓存的页面；HTML已完整包含卡片，无需额外JS API。TDnet入口是iframe，实际公开分页为`I_list_NNN_YYYYMMDD.html`，当前列表与日期校验正常，观察时没有4875公告，绝不以其他公司行冒充成功样本。

六个真实正文只读样本全部FULL：ANNX 2,032字符、ORKA 12,832字符、MNOV 5,003字符、BIOA 2,293字符、EMA 9,982字符；TDnet使用官方4875历史14页财报，17,959字符、包含4875，所有页均提取。未将历史样本注入Bus。

原始入口：[TDnet](https://www.release.tdnet.info/inbs/I_main_00.html)、[EMA指定筛选](https://www.ema.europa.eu/en/news?f%5B0%5D=keyword%3AMeeting%20Highlights&f%5B1%5D=responsible_body%3A100002)、[TDnet官方历史PDF](https://www.release.tdnet.info/inbs/140120261112575868.pdf)。IR以用户给定官网为准，未用第三方聚合替代。

## 时效与覆盖边界

不新增应用HTML缓存、不以Age作为失败门槛、不盲加随机参数。POST与GET当前同一批条目及前端内嵌列表一致，是功能/覆盖核验，不能证明未来永无上游延迟。四家IR与EMA公开列表仅提供日期，保留DATE；TDnet公开时间只精确到分钟，不用合成秒值报告精确延迟。没有足够自然新稿及监测词证明published→Bus分布，本轮不宣称该指标通过。

TDnet滚动读取两天，长于两天的停服不保证全历史补齐；季度高峰的全部分页受既有请求截止时间约束，若未读完会明确失败，不静默认定覆盖完整。免费网页监测不是付费TDnet历史API。

## 回归与发布保护

新增与前次扩展定向15项通过；较广回归43项通过，新增两源使一项旧硬编码数量断言从9更新为11后通过。另两个旧失败（全局订阅硬编码数量、目录退役条目断言）已在git archive导出的未改动HEAD干净基线精确复现，不修改旧业务规则迎合测试。静态检查通过。

发布前发现生产SEC Latest/Priority镜像已运行，而Owner.current仍为旧基底；核对Compose解析镜像==运行镜像、旧镜像层是新镜像前缀、四角色无/app/src热改后，在原Owner锁内备份并登记实际运行基底。仅覆盖本轮提交相对1e6203c89的增量，保留各角色既有路由差异及SEC新增目录项；未替换Owner、容量、环境或其他子系统。

生产回执与订阅结果在发布后追加。
