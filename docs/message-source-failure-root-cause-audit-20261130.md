# 消息源大面积失败：根因核查与修复方案

核查日期：2026-11-30，北京时间约18:58—19:08。范围：只读生产采集事实、出口配置/健康、容器事件/日志、实际运行源码、IBKR转发与API状态；少量有界网络探测。本轮没有修改生产配置、重启服务、操作Chrome、部署或交易。

## 结论与影响面

19:05:04权威采集快照：107个源、652个required逻辑单元中，31个源至少一个单元失败，合计235个失败单元。共享采集会生成ticker副本，这不是235次独立网站失败。瞬时数量会随自然轮次变化。

存在多个并发问题：**主要共因是生产机到当前代理供应商接入端不可达；同时有BODY任务取消异常导致进程崩溃、Benzinga准入容量不足、IBKR实际API端口不可用及SECZ配置缺失。** Reuters、CTEE和Bloomberg还保留恢复/Challenge状态，必须在网络恢复后分别重新验证，不能一概视为已解除。

Bus投影检查点追平，无当前投影错误；Collector、API、Site Access、Chrome Supervisor均运行。此次证据不支持把大面积失败解释为前端旧状态、共享容器停服或Benzinga密钥再次过期。

## 1. 主要共因：代理上游从生产机不可达

已确认：

- Clash日志中，Bloomberg、Reuters、Barron's、Yahoo、Ledger、Quantum、CFTC、AviationWeek等不同站点均在连接同一上游接入主机时超时；失败发生在到代理服务器的TCP阶段，不能按包装的TLS/网站错误判成各站风控。
- 当前德国1、德国2、土耳其1节点共用接入主机，使用11056/11057/11055端口。其DNS返回4个IPv4地址，生产机到4地址×3端口的12个TCP对照全部超时。相同两个IP的11056端口从本机可连接，故只能确认生产机侧到供应商接入路径故障，不能断言供应商全球宕机。
- Site Access中五个代理出口均UNAVAILABLE、连续探测失败14—15次，server-direct为READY。
- 配置中的地区别名不等于真实出口：18080（jp-standard-6）和18082（nl-standard-2）实际MATCH德国2；18081（us-standard-5）和18083（de-standard-1）实际MATCH德国1；18085为土耳其1。多别名没有提供供应商接入级隔离。
- 监听口直接指向固定MATCH节点，不能因为存在另一个Fallback组就假设这些监听口会自动切换。

未确认：供应商侧具体原因、生产公网IP是否被限制、跨境路由/接入策略是否改变、当前套餐额度。配置里的Traffic/Expire文字为静态标签，运行时没有可用的subscriptionInfo，不能拿它们判断额度和到期状态，也未重新请求私有订阅链接。

候选对照：同一供应商原日本/新加坡接入的有界TCP测试也超时；另一供应商SSRDOG的德国761及新加坡641端口TCP可连接。**这只证明端口可达，不证明账号有效、TLS出口可用或新闻业务成功。** 本轮没有切换任何节点或Clash全局区域。

修复方案：

1. 优先修复当前供应商接入路径，或验证同地区备用供应商的凭据、TLS和少量真实站点访问后，按既有出口Owner流程切换。保存前后映射及回退；不得因别名仍叫日本就隐瞒实际出口变化，不把所有Chrome盲目迁至新IP。
2. 保留Profile、Cookie、原Challenge页与维护所有权。网络恢复后让既有健康探测更新READY，逐成员复验CRAWLER/BODY；不强写READY或清Profile。
3. 改进故障隔离：故障出口的HTTP任务应在取得全局许可之前，利用已有健康/退避状态有界延期，释放共享执行资源。保留健康时目标周期、请求证据及失败记录；不通过全局加并发或放大超时掩盖不可达。具体全局与源内等待占比本轮未量化。

## 2. BODY服务：流清理取消异常击穿任务隔离

Docker累计RestartCount=7。最近两次可见事件为19:03:02、19:04:49退出码1后自动启动；对应事件没有OOM。当前State.OOMKilled=false，不能把历史所有重启都推定为同一原因，但最近两次有完整异常栈。

真实异常链：curl_cffi流读取/`Response.aclose()`等待`astream_task`抛出`asyncio.CancelledError` → `transport._get` → `extract_version` → `_process_guarded` → `service.run`的`task.result()` → CLI退出。

已读生产实际源码：`content_enrichment/service.py`第237—239行仅`except Exception`；`CancelledError`不被此分支捕获，因此一个文章子任务取消能终止整个正文服务。上游网络故障与该缺陷同时存在，可能增加触发机会，但尚未证明每次取消都由代理故障引起。Google解链失败日志是另一个文章级异常，不能仅因相邻就指认为进程退出的唯一根因。

修复方案：区分文章内部流任务取消与父任务/服务真正关闭。内部取消应产生可审计的单文章失败/有限重试并按lease/CAS收尾，不能退出总循环；SIGTERM、服务stop和真正父任务取消必须继续传播。不采用吞掉所有BaseException的补丁。回归需模拟curl流子任务取消、超时清理、真实服务关闭和lease丢失，再验证自然窗口无新增进程退出。

## 3. Benzinga：不是401，而是准入拥塞及容量合同冲突

生产失败回执举例：

- PRAX：45秒总任务中，HTTP准入44.230秒，源等待40.829秒，实际网络0.770秒，真实响应200；未形成完整列表证明。
- CGEM：准入44.685秒，源等待40.658秒，实际网络0.314秒，真实响应200。
- 同容器独立进程对BE执行生产相同参数的有界只读请求：200、25行、约3.158秒。未输出token。

当前19个启用绑定共用源内最大并发1、最小请求间隔1秒，目标各15秒。**即使每个ticker只请求一次，19÷15≈1.27次/秒也超过当前最多1次/秒的配置能力；空结果fallback、分页会增加需求。** 源内容量冲突是确定事实；坏出口占用共享HTTP预算是额外放大机制，不能将40秒等待全部定量归给某一个原因。

修复方案：优先复用既有物理采集共享与每ticker交付机制，核验并使用Benzinga支持的多ticker批量查询、增量检查点及有界分页，保持逐ticker过滤、覆盖和审计，消除重复请求。官方News API说明支持逗号分隔tickers，但本系统目前topics/primaryTickers语义、批量覆盖和套餐限额仍须实测，不能直接替换参数后声称等价。若不能可靠批量，必须在供应商许可速率和15秒目标间明确解决容量冲突；不擅自降频或超额提速。

官方依据：[Benzinga Newsfeed API](https://www.benzinga.com/apis/blog/mastering-the-benzinga-newsfeed-api)。

## 4. IBKR：转发器端口活着，实际API后端没有监听

19个ticker均IBKR_DATA_SOURCE_UNAVAILABLE。7496/7497 TCP可连接，但它们是socat前端：

| Collector端点 | 实际转发目标 | 实测 |
| --- | --- | --- |
| host.docker.internal:7496 | 127.0.0.1:4002 | ConnectionRefusedError，无监听 |
| host.docker.internal:7497 | 127.0.0.1:4001 | ConnectionRefusedError，无监听 |

只读API连接对照两端均未收到nextValidId。/opt/ibgateway下仍有Java进程，不等于Gateway已登录、API已启动。未操作其桌面或输入凭据，具体为何未开放API还需检查登录/维护现场。

修复方案：先恢复Gateway的真实登录/API服务，使4001/4002监听且nextValidId、newsProviders回调正常，再恢复Collector既有新闻连接并验收实际headline/body。不能仅重启socat、增加新闻重试或操作交易订单来“修新闻”。Gateway若涉及账户人工认证，应按现有登录流程处理，不清账号状态。

## 5. SECZ Google：绑定启用但监测词配置缺失

`SECZ:google_news_search_rss`已启用，参数只有require_relevance=true；`MonitoringTermsService.get('SECZ')`返回None。正式报错为`CONFIG_INCOMPLETE: Google News requires the first search term`。这一分支在网站请求之前失败，代理恢复不会修复它。

修复方案：从该ticker已批准的初始化/监测配置恢复正确首个L1和语言，核对初始化到绑定安装的完整性；开启订阅前检查必要查询配置。不能临时用股票代码/猜测公司名替代已批准搜索词，也不取消相关性规则。

## 6. 恢复后仍需单独验收的状态

Reuters三个身份及Bloomberg、CTEE保留恢复记录，但当前最新错误为net::ERR_CONNECTION_CLOSED，最近真实probe停在约15:20—15:29。当前human_challenge_pending/explicit_access_denial不能单独证明网站此刻又发了新Challenge。网络恢复后需要同instance/target的真实业务验证，区分旧治理状态、控制失败和新站点拒绝；不批量删除人工Task。

主机根盘约22GiB可用（95%使用），可用内存约14.8GiB；vmstat样本无持续换页、I/O wait约1%。磁盘有后续容量风险，但本轮没有ENOSPC证据；swap曾满不能单独当成当前全源失败根因。

## 建议实施顺序与验收

1. P0：恢复/验证共享代理接入，同时修BODY子任务取消隔离；两者分别验收，不能因重启后短暂正常结束。
2. P1：恢复IBKR真实API后端；修Benzinga物理请求放大与源内容量合同。
3. 修SECZ配置安装缺口，随后按源逐项验证Reuters/Bloomberg/CTEE恢复。
4. 在稳定自然窗口统计全部required逻辑单元、真实物理请求、正文FULL、正式delivery、延期及服务退出；保留部署前失败。无新稿样本的源单列未覆盖，不补发测试新闻。

实现应基于当时生产镜像和源码。当前Collector/BODY镜像revision为`e3ef88c8060c83861950806464faa3a709a26a29`，与本地HEAD不同；Site Access仍为`200dffc2d`，Supervisor为`05d606222`。只发必要角色，保护其他会话修改，不做本地旧main全栈重建。

当前失败清单证据：[acquisition-snapshot.json](../artifacts/audits/message-source-failures-20261130/acquisition-snapshot.json)。本轮仅报告诊断和方案，以上修复均尚未实施。

## 20:31补充：代理原因进一步定位

后续本地/远端订阅与隔离HTTPS对照已确认节点参数、凭据一致，两家代理都能在远端实际工作。SSRDOG的直接原因是代理DNS自指fake-IP服务，连接198.18.0.4而非公网接入；改用独立代理DNS后原节点/域名HTTPS 204。Flower当前解析的82.110.128.*不可达，但同一原节点固定到已验证的116.242.224.5后HTTPS 204，长期稳定解析路径仍需治理。此前本地TCP对照受本地TUN影响，不能作为本地直连对照。本轮没有更改正式配置，详情见[订阅与DNS专项报告](proxy-subscription-dns-root-cause-audit-20261130.md)。
