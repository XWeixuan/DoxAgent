# PR／SEC时效问题：当前生产状态逐项核对

核对时间：2026-12-21 12:31～12:38 UTC（北京时间20:31～20:38）。原报告：[历史复盘](pr-sec-trade-intent-latency-review-20261221.md)。本轮只读，未修改产品、配置、启停状态或发送订单／模型请求；成交证据来自原有生产自然交易。

**需要修正原报告的解读：历史异常不等于当前仍未修。Executor、交易意图交付和Fast来源配置确实已优化；但采集返回后的长等待与IBKR时间戳问题，今天仍有明确实例。** 原报告的历史分母与数字保留，不将后来的修复倒写成历史表现。

## 1. 依据的是实际容器，不是仓库HEAD

| 组件 | 当前image SHA前12位 | 容器启动UTC | 本轮验证 |
|---|---|---|---|
| Executor | 20cdee5625c3 | 12-18 12:17:30 | 核对账户流复用、并行准备及当前LIVE自然成交 |
| Collector | b14a1cf1386f | 12-21 11:38:43 | 实际代码、绑定／运行状态及启动后新Capture |
| Content Enrichment | 7a91e2417754 | 12-21 11:29:00 | SEC正文／Index复用代码 |
| Scheduler | 8b9ad24f5ca6 | 12-21 10:20:48 | Fast白名单、预算、模型分支及交易释放代码 |

远端工作树HEAD为4e10f307141b，但组件独立发布，不能用该HEAD概括全部生产版本。源码摘录及逐文件哈希保存在[证据目录](../eval/pr_sec_current_state_20261221/)。部分本地／容器差异仅为空行，已按语法结构及实质差异检查，未把空行误认为行为变化。

## 2. 逐个问题的当前结论

“已优化”指实际运行代码或配置已改变；“自然样本改善”另有真实交易／消息记录支持。未再次观察到某历史异常，并不自动判为修复。

| # | 原报告问题 | 当前判定 | 本轮证据及准确解释 |
|---|---|---|---|
| 1 | Executor接纳→提交6.615～8.420秒 | **已优化，已有自然成交支持** | 当前版本有常驻账户／仓位流、按连接代次复核、健康首单避免全量重复同步、独立合约与账户准备并行。今天ALM为4.065秒，NTRA为1.472秒，主腿均Filled。不能继续把历史6～8秒当当前固定耗时；两例不同工作负载也不足以宣称全场景P95已达标。 |
| 2 | 意图→Executor约0.3～1.1秒及重复事务 | **已优化，已有自然接收支持** | 当前代码有交付领取／完成及准入事务精简、事务内日历复用。今天ALM首条0.233秒、NTRA0.118秒。没有绕过UNKNOWN／SUBMITTING持久化或资金检查。 |
| 3 | KOD／ABSI因IBKR握手失败，138／211秒后放弃 | **当前LIVE连接已恢复；不代表重连永不超时** | LIVE所用profile当前CONNECTED，Executor日志有resident=True、generation=15账户就绪及持续更新；今天两笔真实主腿均成交。超时保护仍存在，不能把历史两次失败说成当前LIVE仍断连。PAPER映射的另一个profile为RECOVERING，不混作LIVE故障，也不能笼统称所有连接健康。 |
| 4 | IR列表返回→Capture提交3.367／6.745秒 | **仍存在，今天出现更长实例** | NTRA原始观察12:30:24.812126，Capture12:30:49.943044，**25.130918秒**；单input revision，发生在当前Collector启动之后。另一ALM官网记录同段0.884秒，说明不是每条固定25秒，但长尾没有消失。 |
| 5 | IBKR first_seen早于真实callback | **仍存在，今日复现** | 当日已查个股29条，其中21条单revision，3条first_seen比callback早超过1秒。NTRA快讯callback12:30:28.093097，晚于所存first_seen 9.254秒（first_seen偏早）。当前on_page仍可能优先采用validated listing时间；IBKR仍有requested_at回退。不能用失真字段验收供应商“提前到稿”。 |
| 6 | IBKR正文已经收到，仍数秒才Capture | **仍存在，今日复现** | NTRA单revision标题记录正文就绪后到Capture仍**27.713秒**，callback→Capture28.279秒。另一完整PR的现存revision记录正文后44.074秒才Capture，但它为多revision，仅作补充，核心结论不依赖它。BroadTape样本也有正文后7.137秒的长尾。 |
| 7 | KOD Fast首次SDK前3.173秒，其中Job创建前2.778秒 | **尚不能确认已修复** | W3释放及日历等确有后续优化，但不是这个“首次Job创建前”窗口的同一段。未获得该ticker／fast_race同条件新样本，不能用Executor加速或普通Case成功替代验收。 |
| 8 | 五条source_fast/single含W1等额外步骤 | **路径仍保留，属于当前范围策略** | 当前17个ticker、8个source才进入fast_lane/fast_race。RKLB、USAR、LAES、MU等未在该ticker名单；ibkr_news也不在source名单。今天NTRA官网Case仍是source_fast/single。不能把它们称为“新竞速部署失败”，也不能当它们已经具有相同延时。 |
| 9 | ANNX／ORKA的GNW绑定禁用，导致三稿无覆盖 | **绑定缺口已补；当前ticker又已暂停** | 两者GNW于12-16 18:30 UTC启用，当前仍enabled。ANNX、ORKA分别于12-20 16:52 UTC进入paused；所以配置已修正，但当前不能用它们缺少新稿认定服务漏采，恢复监控也不在本轮授权动作内。 |
| 10 | GNW／PRN等未进Fast来源白名单 | **已配置优化并在当前Scheduler生效** | 12-17追加四个Newswire，当前八项含GNW／PRN／BW／ACCESS；12-21 ticker扩为17，enabled=true、shadow_only=false。实际名单见第5节。仅对符合scope的新Case生效，不回改历史Case。 |
| 11 | KOD两稿PRN为0/2，Synoptic为1/2 | **覆盖规则有后续优化；同类召回尚未验收** | 12-16～17有直接公司主体词／ticker匹配和相关绑定启用。当前KOD的PRN／Synoptic绑定均启用，但KOD于12-20已paused。今天PRN有50条、Synoptic有80条已查记录，证明通道有数据，不证明KOD漏稿根因已修或以后100%覆盖。 |
| 12 | XENE官网有稿却窗口内未捕获 | **入口出口已调整，效果待验收** | 历史xene.press revision2使用sg-standard-1；当前revision3使用de-standard-1，仍为POST/NIR、20秒。XENE当前paused（12-20 16:48 UTC），没有恢复运行后的同稿样本，不能宣称漏稿问题已解决，也不能将暂停后的无稿当再次故障。 |
| 13 | MU官网迟到516秒及JSON-LD时区冲突 | **未找到该问题已修的证据** | 当前mu.ir RSS＋HTTP race／30秒、mu.newsroom 20秒及fresh_poll_seconds=2，与该事件时source revision35配置相同；不能把早已存在的双入口当事后修复。发布站点字段冲突、列表可见性和采集具体责任仍待区分。 |
| 14 | LAES官网发布标记比Newswire晚约10小时 | **外部披露时点差，不是已证本地轮询bug** | 当前仍有5秒官网入口及IBKR／GNW冗余。加频无法让尚未发布的网页提前出现；没有证据说发行人以后每稿必晚10小时，也没有一项本地修复能消除已发生的历史晚发。 |
| 15 | ABSI的IBKR相关稿17分钟后集中到达 | **历史原因未定，不能确认已根治** | 当前Collector加入socket未连接时立即断开并抛错的保护，避免继续在死socket上走正常启动；它不等于已证明解决该历史晚到。今天其他PR有及时回调，亦不能替ABSI证明未来上游派发稳定。 |
| 16 | SEC旧限速／排队造成十秒级source等待 | **原优化仍在，今日自然样本支持未回归** | 当前9/s共享预算、普通列表不预占未来槽位、目标Index／BODY优先仍在。今天ALM 6-K由Latest HTML首捕，命中轮source_wait=0、rate_wait=220.077ms、slot_wait=0.003ms；HTTP发送→响应约3.973秒。不能把这4秒HTTP称作本地十秒排队，也不据单稿验收所有轮询周期。 |
| 17 | SEC Index的.htm/.html可能重复下载 | **不应作为待修故障** | 原报告已撤回该误判。当前Reader仍兼容两种后缀并复用缓存；direct attempt在缓存命中时也会记录。没有证据证明多发HTTP，更不能计入可回收秒数。 |
| 18 | SEC图片需要OCR、PARTIAL后Case正文为空仍出Fast意图 | **机制未消除；没有新的同类事故验收** | 当前documents仍以sec_material_images_require_ocr拒绝相关材料，未看到补充OCR实现；sec_edgar当前distribution_policy=None，没有新增统一FULL正文强制门。不能由此断言所有PARTIAL都会交易，但不能宣称该准入风险已修。今日ALM SEC为FULL，不覆盖这个失败路径。 |
| 19 | S-3MEF、8-K Item2.02未覆盖 | **规则仍未纳入** | 当前生产FORMS没有S-3MEF，ITEMS没有2.02。它是现有关注范围，不是入口偶发丢包；如需扩大必须单独决定政策，本轮未改。 |
| 20 | HTML／Atom／Submissions合并后缺少后到入口独立时间 | **证据缺口仍存在** | 当前仍以canonical accession复用下游；今天可知道ALM的首捕入口，但现有业务记录不足以复算三路严格同稿胜率及各自延时分位数。没有新增持续全量审计来填补它。 |
| 21 | Fast B分支OpenRouter402／余额不足 | **本轮未见再现，但不能认定额度已恢复** | 当前B仍使用dox_openrouter_fast。检查最近1500条Worker Job并筛选12-18后错误，见5条失败，无402／429；它不是完整Fast B调用分母。未调用付费模型、未取独立额度回执，不能把“近期未见402”写成已修。 |
| 22 | 429重试、分支deadline失败导致竞速退化 | **已有25秒预算保护；具体可用性未获新验收** | 当前fast_lane默认decision_seconds=25，fast_execution读取冻结截止线；这不是能解决供应商限流／欠费的措施。当前数据未提供足够同条件fast_race双分支自然调用，不能认定所有分支已健康，也不把正常deadline边界一律当bug。 |
| 23 | 跨源同事实反复产生交易意图／新鲜度被晚发稿重置 | **仍需处理，重复意图今日仍有实例** | 今天ALM两个IBKR Case间隔约3.35秒释放两条意图，首条成交、第二条被TICKER_ACTIVE_GROUP阻止。说明订单防重在生效，但不是经济事件级意图去重已经完成。Fast宿主仍default_new跳过W1；来源层URL／accession去重不等于跨源事实首发时钟。 |
| 24 | FCC等更早首发没有成为判断新鲜度的基准 | **未证实已补齐** | 当前Fast截止线仍基于Case收到时间并可叠加发布年龄，原有实时输出也有Bus年龄校验；没有找到将该历史FCC审批的更早披露自动贯穿各后发副本的证据。不能因为企业PR到得快就宣称全球首发优势改善。 |

## 3. 已经改善的执行路径：今天的两笔自然单

截至12:37快照，全命名空间为248条意图，比原报告冻结截点新增3条：ALM两条、NTRA一条。新增Case和执行账本均逐项核对，非注入订单。

| 来源／路径 | 意图释放UTC | Executor接纳 | 首次主腿SUBMITTING | 意图→接纳 | 接纳→提交 | 结果 |
|---|---|---|---|---:|---:|---|
| ALM IBKR／lightweight_sol | 11:30:21.815322 | 11:30:22.047932 | 11:30:26.112759 | 0.233s | **4.065s** | Filled |
| ALM第二IBKR意图 | 11:30:25.164794 | 11:30:25.327371 | 无 | 0.163s | 不适用 | TICKER_ACTIVE_GROUP |
| NTRA官网／source_fast | 12:31:28.033194 | 12:31:28.151657 | 12:31:29.623220 | 0.118s | **1.472s** | Filled |

两笔均映射当前LIVE账户，allocation_policy_version=3，适用新健康账户流快路。它们证明新实现已进入真实业务，不只是代码存在；仍不构成相同标的、相同时段、相同冷暖状态的受控速度对照。SUBMITTING继续是本地持久化边界，不冒称实际socket发送第一字节。

## 4. 仍存在的采集问题：NTRA当前实例

该事件发生12:30，晚于当前Collector 11:38的启动时点。

| 记录 | 原始收到／列表返回UTC | Capture提交UTC | 可确定的等待 |
|---|---|---|---:|
| NTRA官网，article 138c17cf…，revision1 | 12:30:24.812126 | 12:30:49.943044 | **25.131s** |
| IBKR普通标题，9968bb81…，revision1 | 12:30:28.318585 | 12:30:56.597091 | callback后28.279s，其中SDK正文后**27.713s** |
| IBKR星号快讯，5db9f2ba…，revision1 | 12:30:28.093097 | 12:30:53.647376 | callback后25.554s；first_seen比callback偏早**9.254s** |
| IBKR完整PR，0785c005…，现存多revision | 12:30:01.788312 | 12:30:46.725102 | 当前存档正文后44.074s，仅作补充，不拿更新版本混算初版优势 |

当前Collector仍由一个_store_admission串行提交持久化操作；on_page先normalize_unknown，再组装／capture。IBKR交付还先完成reqNewsArticle。**可以定位长等待落在正文就绪后的本地交付／Capture窗口，但没有覆盖该窗口全部子步骤的span，尚不能把25秒或27秒全部指定为SQLite锁、某一次normalize或线程池。** 没有因为看到串行机制就主张取消所有一致性保护。

对当前322条候选做了有界旁证：官网2条Capture差0.884／25.131秒；IBKR个股29条中位1.883秒、最大44.937秒；BroadTape80条中位1.776秒、最大12.222秒；Synoptic80条中位0.0019秒、最大0.0264秒。它们是收到→Capture，不是publish→发现；窗口跨越部分组件切换，不能用于纯粹版本因果对照。主结论依赖上表当前启动后的具体实例。

## 5. 配置事实与优先顺序

当前Fast ticker为CGEM、GPCR、PRAX、RGNX、XENE、ABSI、IVA、KOD、ANNX、ORKA、MNOV、BIOA、BHVN、TARA、TGTX、IGC、OCS。来源为corporate_ir_press_releases、sec_edgar、synoptic_prnewswire、ibkr_broadtape_press、access_newswire_massive、businesswire_massive、globenewswire_massive、prnewswire_massive。配置名单不代表所有ticker都在运行，暂停仍需尊重。

Synoptic仍是Preview入口，当前代码仍声明10秒额外延时和不完整正文补取；没有升级为正式付费接口的证据。其今天Capture很快，只说明本地接收后交付轻，不说明已解决Newswire到上游收录的延时。

后续优先顺序应调整为：

1. **先定位／修复仍在复现的Capture长等待和IBKR观察时钟**，用单稿窄span闭合，不新建高频审计系统。
2. SEC PARTIAL／图片材料和正文准入规则仍需窄审查；S-3MEF／2.02属于政策选择。
3. 对已改善的Executor继续收集自然样本；不要按历史6～8秒再次重写已上线的优化，也不删除现有风控。
4. 对暂停的ANNX／ORKA／KOD／XENE仅记录配置与待验收边界，不擅自恢复；未来恢复后的同类稿才可验收覆盖。
5. OpenRouter余额、双分支健康、MU官网刷新和KOD首次SDK前窗口保持待验证，不以“无报警／有健康心跳”替代业务证据。

## 6. 证据位置与边界

[本轮证据目录](../eval/pr_sec_current_state_20261221/)包括四角色代码快照及哈希、container-versions.txt、state.json.gz／state.json、latency_current.json、new-intents.json.gz／new-intents.json、executor-recent.log和取证脚本。读取跨库不保证原子快照；上述时间均以各记录自身边界计算。

未重新开展首发网页时点研究、付费模型测试或真实下单测试，因此外部供应商历史分发原因、未来覆盖和跨时钟绝对精度仍沿用原报告的证据限制。新成交来自已有生产系统。本轮只确认当前问题状态，不实施修复。
