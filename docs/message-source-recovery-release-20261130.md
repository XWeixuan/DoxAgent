# 消息源恢复实施与验收（2026-11-30）

时间为北京时间。本轮获用户授权，落实共享代理修复与BODY取消异常隔离，目标恢复大部分消息源，不放宽采集时效、正文质量、相关性或去重规则。

## 已实施

### 代理DNS及Flower接入

- 将代理专用DNS从自身fake-IP服务改为独立AliDNS/Tencent DoH，解除SSRDOG接入域名被解析成198.18地址的问题。
- 在重新验证实际HTTPS后，仅将当前Flower德国1/德国2/土耳其1共用的接入域名及对应北京别名，临时限定到`116.242.224.5`。没有修改节点凭据、端口、选择、规则或供应商；此IP固定需要后续复核，不作为永久解析方案。
- 原德国1/2、土耳其1及SSRDOG新加坡1分别在独立进程通过HTTPS 204预检。完整候选配置通过现有Mihomo二进制检查后，原位更新绑定文件并通过控制API热加载；原位写入避免Docker单文件bind仍引用旧inode。
- 六个正式监听口18080—18085均取得HTTPS 204；五个代理出口通过Site Access正式probe API恢复READY、连续失败清零，没有直接改数据库强写健康。
- Clash、Site Access、Chrome Supervisor启动时间保持不变。没有清Profile、关闭Challenge原页、切换本地Clash或新增常驻服务。

私有回退与候选配置在生产`/var/lib/doxagent/releases/proxy-dns-repair-20261130/`，目录/文件限制为root私有。公开回执不含原始订阅、密码或Cookie。若热加载或正式监听口验证失败，脚本恢复原文件并重新加载；本次没有触发运行期回退。

运行前两个包装问题已就地修正：首次完整候选验证试图复制到容器不可写路径，未改变生产；改用stdin配置验证后继续。此问题不构成网站故障。

### BODY子任务取消隔离

真实故障为curl流清理的CancelledError经已完成文章task.result()传播出总循环。修复在该边界区分独立文章取消与当前Hub父任务取消：前者保留总循环并由现有持久lease到期路径回收任务，后者继续传播并清理活动任务。未吞掉BaseException，未伪造文章成功，未重置持久等待年龄或启用普通recheck。

- 确定性回归覆盖取消文章后处理下一篇、真正父任务取消时清理子任务。
- 连同既有Hub回归共26项通过。
- 已确认生产修复前service.py与本地HEAD一致；仅将该文件覆盖至BODY当时运行镜像，保留该镜像内其他修复。
- 使用既有带锁发布Owner，仅重建`v2-content-enrichment`。Collector、Bus、API、Worker、Scheduler、Initialization均未因此重建。

代码提交`2d37d85c604ce931fd0f11d24bbc826193d32d7d`，已追加changelog。生产BODY实际镜像为`sha256:92b8dbd301d8f4980b99120aa81f723b6b592a22f5237cca9d0c8ca73c265604`，21:26:32启动。源码哈希由发布清单验证；回退Owner目录`/var/lib/doxagent/releases/dynamic-ownership-2d37d85c604c/`。

## 恢复证据与统计边界

修复前19:05快照：107个源、652个required逻辑单元中，31源有失败，235个单元失败。共享采集含ticker副本，不能作为独立网站请求量。

| 快照 | 全部required单元成功的源 | 成功逻辑单元 | 说明 |
| --- | --- | --- | --- |
| 21:26:07 | 95/107 | 562/653 | 相比基线多一个Calcalist逻辑单元，分母不是完全冻结样本 |
| 21:28:54 | 93/107 | 562/653 | 临时超时使源级数字波动；不选择最好快照冒称持续稳定 |
| 21:31:16 | 95/107 | 574/653 | 最终采集验收；12源仍部分或全部失败，79个单元未成功 |

源级成功定义严格要求该源全部required单元成功，不把部分成功写成完整恢复。21:26快照对应的5分钟周期中，104个源至少有一条CAPTURED，但此宽松指标不能替代完整源覆盖。

应用目录21:28回执确认Yahoo、DIGITIMES、Finnhub、多家Newswire正常；Investing从全失败恢复到11个ticker成功。Reuters三个身份在网络恢复后均经真实业务验证转为RESOLVED；当时仍有少量逻辑单元的UNPROVEN_LISTING，未清除失败。

网络恢复后，已有10个来源出现新发现文章FULL：ACCESS、ANS、Business Wire、GlobeNewswire、Ledger、PR Newswire、Quantum、SDxCentral、Unchained、Yahoo。这里只读自然任务事实，没有发布测试新闻。

BODY发布后至约21:29，新发现文章有Business Wire 1、GlobeNewswire 1、HuggingNews 2、PR Newswire 2篇FULL；相应短窗另见GlobeNewswire 1、Google 1、HuggingNews 6个PUBLISHED delivery。交付数含ticker副本/复用，不能直接当作新增Stream消息数。

同次检查BODY运行、RestartCount=0，没有新的CLI取消异常致命栈；自然窗尚未再次触发被隔离的curl子取消，确定性回归补充覆盖这一分支。短窗稳定不是日级稳定承诺。

## 尚未完全恢复的范围

- **IBKR**：19个ticker仍受后端4001/4002无监听影响。未擅自输入账户凭据、重启交易会话或改变订单；需要恢复Gateway真实登录/API服务。
- **Benzinga**：多数ticker恢复成功，部分仍因源内容量与目标周期冲突超时。本轮没有擅自提高供应商请求速率或改批量查询语义。
- **Bloomberg**：部分列表轮次已取得成功，但仍不稳定，最终快照两条入口仍有失败；正文恢复记录仍Challenge。网络通畅不等于WAF和订阅正文已恢复。
- **SECZ Google**：缺少已批准监测词/首个查询项，未猜测补词或取消相关性。
- Barron's、InvestorsHub、Calcalist、FDA、Fierce、部分Exchange/Utility/Newsfile轮次仍有间歇排队、超时或验证不完整；最新结果以自然快照为准。Investing有部分ticker仍失败。

本轮已恢复大部分采集通路并止住已知BODY崩溃机制，不声称全部源、全部正文或长期SLA已恢复。Flower临时接入IP固定及剩余源需要继续按各自机制治理。

## 证据入口

- `artifacts/audits/message-source-failures-20261130/acquisition-snapshot.json`：修复前基线。
- 同目录`after-proxy-repair.json`、`recovery-midwindow.json`、`recovery-final.json`：自然采集快照，带时间。
- 同目录`recovery-acceptance.json`：21:31:16最终采集快照。生产原Mihomo对SSRDOG新加坡1的定向HTTPS测速也已成功返回49ms，未切换正式业务节点。
- 同目录`proxy-repair-receipt.json`：HTTPS预检、正式监听验证及配置哈希。
- `scripts/ops/repair_proxy_dns_20261130.py`：默认预检，显式--apply才更改正式配置。
- `scripts/ops/body_cancellation_release_20261130.py`及`tests/test_body_child_cancellation.py`：窄发布与取消隔离回归。
