# IBKR BroadTape 与 Synoptic PR Newswire 接入

## 实现

两个独立外部源，均Massive Distribution、GLOBAL。复用Collector长连接、既有capture_stream和CaptureBridge，不创建独立处理服务/队列/数据库；所有消息进入现有Massive专用正则、正文与去重链路；不走decision model/Jev。保留并兼容IBKR by-ticker。

- `ibkr_broadtape_press`：复用AdapterRegistry的IbkrNewsAdapter和同一gateway/socket，NEWS合约DJ:N_PRL，conId86710292，exchange DJ，generic ticks `mdoff,292`。BroadTape是独立订阅键，不影响股票合约；用原reqNewsArticle、共享下载缓存和DJ provider article identity。BroadTape正文并发限制2，原共享正文槽维持原值。未获得正文的回调保留并重试；其余消息独立推进。
- `synoptic_prnewswire`：免费WebSocket入口，固定stream ID。每870秒正常重连；连接建立后立即REST Preview，12秒后再作一次重叠补漏，覆盖免费10秒延迟带来的可见性窗口。最多只缓存4096个已提交指纹，持久化去重仍由现有captured inputs和Bus承担。REST失败不终止正常WebSocket。
- Synoptic提取vendorMetadata的headline/companyName/body/url。companyName进入summary参与现有相关性判断。只有未触及字段长度上限且有完整尾部证据的正文才允许native复用；其余保留正文线索，沿用PR Newswire既有受治理的正文补全策略，不新建Chrome身份。两源复用公共文章URL或已验证DJ story alias及现有正文缓存。
- 推送源无轮询work unit。Source状态使用已有Collector meta保存连接/恢复/正文重试、真实capture时间等，binding_states按PUSH_CONNECTION投影；无新闻时不会伪造轮询或新闻发现记录。
- 配置CLI给所有已有monitoring state或binding的ticker绑定两源，并同步初始化候选；默认配置和materialize入口适配后续新ticker。保留统一词表及ticker生命周期，不绕过初始化或暂停状态。

## 已确认限制

免费Synoptic有约10秒平台延迟，REST仅最近30条，不能翻页恢复完整历史；长时间断线或突发量超过30条时不能保证补齐，状态显式LATEST_30_ONLY/UNPROVEN。BroadTape连接恢复后恢复NEWS订阅，但没有把NEWS历史补漏认定为可用；其恢复范围为LIVE_ONLY_NO_HISTORICAL_PROOF。既有重叠Press Release来源保持不变。

Synoptic createdAt是平台入库时间，不能当作PR Newswire官方发布时间。sourceTimestamp缺失时保留UNKNOWN_FIRST_SEEN及synoptic_created_at，不据此报告真实发布→发现延迟。免费字段body可能截断，因此不能仅以长度充足或HTTP200标记FULL。

## 实测与测试

生产网络只读BroadTape测试使用独立临时API client ID，结束即取消订阅并断开；连接到live-data，原按ticker连接未改变。收到DJ-N的Press Release，reqNewsArticle返回type0、3473字符正文。SDK错误仅为市场数据farm连接通知，没有该NEWS订阅的拒绝错误。

免费Synoptic REST返回items及delaySeconds10；WebSocket返回ack/sub_ack/keep-alive及真实stream.post.created。新样本createdAt→收到约9–10秒，这是平台投递延迟，不是官方发布延迟。一次长连接实测持续809秒后以1006关闭（不能认定为正常15分钟到期），期间收到真实推送；关闭后REST Preview可读，最新30条中与现场推送重叠18条。实现对异常断线与870秒主动重连使用相同恢复逻辑。最终生产回执后续追加。

需求变更前75项相关回归通过；Massive变更后定向测试覆盖字段、正文截断、跨源缓存、REST/WS重放、持久提交失败、NEWS和STK合约并存、DJ共享身份、默认绑定幂等及870秒重连。

官方依据：[Synoptic REST Preview](https://docs.synoptic.com/s/rest/api-reference.md)、[Synoptic WebSocket](https://docs.synoptic.com/s/websocket/subscribe-to-posts)。不将HTTP执行耗时或连接成功等同于消息完整度/实际发现时效。
