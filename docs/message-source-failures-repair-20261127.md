# 当前失败消息源修复与验收（2026-11-27）

时间均为北京时间。生产核查开始约22:50，最后完整采集快照23:15:27。本报告区分采集恢复、受控正文验证、自然业务与仍未解除的外部阻断。

## 当前结果

23:12:58及23:15:27两次权威采集快照中，102个源的582个required逻辑单元均为succeeded，无当前错误。这里的逻辑单元包括共享采集的ticker副本，不能作为582次独立网站请求或全部正文成功的证明。

**Bloomberg正文仍未恢复FULL。** 已恢复其既有周期性恢复探测；第36、37次真实探测仍遇到Challenge，进入600秒退避。不能将列表恢复或探测正常执行写成订阅正文已经恢复，也不能保证网站定时解除风控。

## 逐源发现与处理

| 来源 | 当前证据与处理 | 验收边界 |
| --- | --- | --- |
| Benzinga | 旧凭据401，新凭据200；替换生产规范环境及本次四角色发布清单，保留权限0600的私有回退文件 | 16个ticker均恢复正式成功回执；没有输出新凭据，没有强制投递召回的历史文章 |
| SBC Americas | 指定Prediction Markets RSS返回200、10篇，精确发布时间及content:encoded可用；移除HTTP待审查失败状态，直接走既有RSS解析和检查点 | 受控正文FULL、8549字符，方法fintech_native_rss；正式采集恢复；未将历史文章重标为新稿 |
| Tom’s Hardware | 有效完整RSS增长到约2,090,455字节，超过内部2MB限制；仅该源提高到4MB，其他源仍2MB，不截断XML | 五个ticker单元恢复；本轮自然新文章3篇FULL；6个PUBLISHED delivery是ticker交付记录，不等同6次新Stream插入 |
| Ledger Insights | 原us-standard-5及直连返回403错误页；固定既有jp-standard-6的原栏目POST返回200、8篇，文章200/FULL | 不新增栏目，不伪造缺失发布时间，保留UNKNOWN_FIRST_SEEN。受控正文FULL、1516字符；切换期间4篇403任务经一次有界capability_resume全部FULL，原始首次结果和时间保留 |
| Quantum Zeitgeist | 原直连间歇WordPress.com 429-lb；固定既有jp-standard-6对照五栏目全部200，解析200/200/200/200/60篇 | 列表与正文使用同一固定HTTP路由；保留五栏目、只读POST、60秒目标、2秒最小间隔，无即时重试或全站回退；不承诺永久零429 |
| SpaceNews | 正式stdlib直连返回相同WordPress.com 429-lb；固定既有jp-standard-6返回有效RSS | 保留stdlib与既有退避，不增频、不按拒绝动态轮换出口；正式自然轮次恢复 |
| The Fly | 初始RGNX有一次TimeoutError，复查已自然恢复 | 未为瞬时故障修改解析或身份 |
| Google News | 排查开始正常；发布期间自然窗口出现少量ticker 429，随后均恢复 | 最近5分钟仍有7条真实失败逻辑周期，保留统计；没有降低目标频率、删除失败或将短窗绿色宣称长期稳定 |

## Bloomberg列表与正文分别处理

运行中的列表实际为Latest JSON HTTP及Artemis HTTP两条入口，并非RSS。Latest原直连返回403，内容明确为“异常网络活动/Are you a robot”；Artemis原日本出口可用，但by-id metadata仍直连，造成metadata_http_403。将Latest与metadata固定到已验证的jp-standard-6，保留各自独立匿名HTTP客户端及discard_cookies，不借用订阅Chrome的Cookie，不改变列表周期、分页、去重或缓存新鲜度合同。正式两条单元均取得成功回执。

正文原本已经走与Reuters共用的恢复调度，不需要再复制一个后台循环。真正阻断恢复的是11月25日创建后一直OPEN的人工Challenge会话；恢复反复停在user_maintenance，最后真实探测仍停留于11月25日。

用户明确授权后，通过正式Maintenance RELEASE_VIEWER操作释放该会话，操作回执DONE，page_preserved=true。未关闭原Challenge页、重建Supervisor、换Profile、移植Cookie或购买验证码。原target `AFD2579899B4180F156A9D61032B1D31`、Chrome instance `fceb195d04684c23b7e3f7993bfe060b`保持不变。

- 第36次：23:03:23启动，23:03:45得到真实访问结果，仍Challenge，安排600秒退避。
- 第37次：23:14:12启动，23:14:34得到真实访问结果，仍Challenge；下一次计划23:24:34。计划时间与实际启动可能有正常调度等待。
- 当前无人工OPEN会话阻止自动探测。原页仍PRESENT，恢复BACKOFF；没有强写READY、VALID或FULL。
- 本轮Bloomberg新进入的两篇正文仍site_recovery_pending，33个ticker delivery为NO_PUBLIC_BODY；没有将缺少全文的文章发布为完整消息。

## 发布与回退

代码提交：`456b7194a`（SBC/Tom’s），`ed5821afb`（固定站点HTTP路由）。通过现有带锁dynamic_ownership_release，基于各角色当时实际镜像覆盖明确文件，保留其他会话修复与共享黑名单。

本轮仅滚动更新Collector、Bus、Content Enrichment、API。四角色实际镜像、凭据及源文件哈希均通过发布清单检查；最终Collector/API healthy，Bus/BODY running，四者RestartCount均0。没有重启Worker、Scheduler、Initialization、Site Access或Chrome Supervisor，没有更改Clash全局节点。

最终私有发布/回退owner目录：`/var/lib/doxagent/releases/dynamic-ownership-ed5821afb046/`；凭据变更前私有回退位于首批`dynamic-ownership-456b7194a10e/`。私有文件不纳入Git或报告正文。

普通BODY recheck保持false。Ledger一次恢复只选择本轮窗口、READY且technology_http_403的4条记录，经原Repository短事务和input_revision/state/error条件恢复为capability_resume；未扫描重启全历史任务，未改变原发布时间、时效准入或相关性。

## 测试与自然窗口

- 最终相关回归246项全部通过，覆盖RSS正文与时间、源专用体积上限、Bloomberg列表/metadata/分页/更新、正文质量、五栏目独立检查点/去重、国防及科技源。
- 早期Windows沙箱使asyncio内部socketpair初始化阻塞；授权环境运行后通过。首次大批测试执行过程中更新了Quantum固定路由断言，完整重跑后246项通过，不将那次混合进程结果算作最终验收。
- SBC验收脚本原先直接调用fintech HTML parser，不适用新RSS主入口；已按真实parser分流修正，随后取得列表及FULL证明，生产通用RSS入口本身正常。
- 最后5分钟窗口约23:10:27—23:15:27，七个本轮修复源均无新增FAILED逻辑周期。CAPTURED分别为Benzinga197、Bloomberg330、Ledger14、Quantum24、SBC14、SpaceNews5、Tom’s70；共享源数字包含ticker副本，不是物理网站请求量。窗口末尾仍有正常DISPATCHED在途任务，不补写为成功。
- 全部源同一窗口仍保留Google的7条429失败；最终快照均已恢复。发布附近旧CANCELLED和此前真实错误未清除。
- 不足以证明日级稳定性。部分源没有自然新稿或新正式发布样本，受控既有文章FULL不能替代自然新稿E2E。Bloomberg正文外部Challenge明确未解决。

采集证据：`artifacts/failed-sources-20261127-current.json`、`artifacts/failed-sources-20261127-1515.json`。只读审计脚本`audit_failed_sources_20261127.py`不请求网站或读取完整正文；维护释放及能力恢复均已在各自Owner留下回执。
