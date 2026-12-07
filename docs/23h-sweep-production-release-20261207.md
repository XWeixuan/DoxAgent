# 23h / Sweep 生产发布与验收

日期：2026-12-07（Asia/Shanghai）。状态：正式发布及本轮可开展的在线验收完成。用户已授权直接发布；此前仅候选的暂停发布要求已被本次指示替代。后续新增 Runtime 非模型延时排查单独记录，不把本记录当作全面性能验收。

后续现场发现本轮实现错误回灌过期Provisional，已紧急修复并上线；当前Scheduler及性能验收进度以[Runtime事故与修复记录](runtime-nonmodel-latency-and-provisional-incident-20261207.md)为准。下文镜像/Fact数保留各次回执时点，不冒充后续最终状态。

最终增量：源码`47ca6c7df7fb`、Scheduler镜像`749d812a49d8`已于09:25:37（北京时间）发布；过期Provisional过滤、有限周期交接、W1唯一冻结及活动恢复索引均在线。首批4条自然有效W3的非模型p50=3.54秒、p95=5.10秒，样本有限；维护恢复积压批次的未达标数据另行完整保留。正式Owner增加现役Native配对校验。ASTS原初始化入口09:29:32恢复，原CDECR继续本地处理，成功节点和执行身份未重置。

## 发布前修复

取消 EARLY venue_wait 的预算扣除和记录；执行器300秒始终按原released_at/created_at连续计时，原 Runtime12分钟和三次失败规则保留。当前EARLY不可交易的MAIN立即终结；其余MAIN在首次检查时按原意图释放时点固定21:00截止，跨重启不重置，最终持久化提交再核对。HEDGE和EXIT不套用新增MAIN21:00门；已发订单保留撤单、部分/迟到成交对账和既有仓位退出，不重开主仓。

修复+恢复+新Bus交接+Owner定向组合：120 passed，见 early-release-fix.xml。新增4项覆盖原300秒、21:00/重启、必要HEDGE的独立预算及未成交/部分成交撤单后不补开。

## 简单实时切换

不补采旧周末历史、不补跑错过的Sweep/Selection。使用现有Bus消费游标从切换当时Stream高水位接收新消息；已有有效Fact/未固化Fact、审计和必要恢复回执保留。旧Sweep/Selection残留只在排空后明确终结，不额外设计临时历史迁移系统。新事实视图和跨日期PENDING保证后续正常Maintain可消费。

已与消息总线真实验收任务协调：其持标准release.lock完成Bus库紧凑复制，临界段结束通知后本轮接手角色切换；无需等待整体性能/质量验收完结。新候选基于实际各角色镜像，保留已经发布的schema3、compact targets、历史任务真实终结、最后有效配置和不可逆数据交接的旧镜像防护。

## Selection 600秒低优先级核查

Selection600秒只约束判断结果提交和交易意图释放；执行器按原300秒及本次EARLY主仓截止处理，没有把600秒传播到ExecutionIntake或订单提交。意图expires_at仍为所属市场交易日结束，不把Selection截止直接当订单有效期。

## EARLY/SMART主仓与对冲低优先级核查

EARLY/SMART使用主仓与ETF共同的实际可执行会话预检；MAIN放弃后仅按实际成交量驱动必要HEDGE。真实账号验证仅执行只读证券/行情/新闻及WhatIf，不创建实盘测试委托。真实订单交接、撤改及部分成交尚无本轮自然成交样本，不能以WhatIf或离线wire回归代替真实成交验收。

## Gateway

旧桌面版本10.50.1e与新安装10.53.1b不同。最初仅凭Java进程判断启动成功不充分；用户截图确认新版本启动失败，根因是缺少`-DjtsConfigDir`而尝试写`/root/Jts`。已将10.53 vmoptions显式指向`/home/doxagent-desktop/Jts`，以桌面用户在原DISPLAY :10.0启动；桌面与autostart入口均改为10.53，旧安装和原配置备份保留。用户随后确认10.53登录成功，4001监听、原7497 relay保持，API实际serverVersion228。

实际Executor内官方ibapi1053.1/protobuf7.36.2连接在线验证：MU/SQQQ实时行情、历史3条、8家新闻provider、历史新闻5条、EARLY WhatIf VALIDATED均通过；WhatIf无警告/拒绝。探针禁止非WhatIf下单，实盘测试订单0。33只证券（27个运行/暂停标的及6个ETF）均查得SMART/EARLY支持，个别未来不支持仍按实际能力处理，不成为整体发布条件。证据见`ibkr-online-acceptance.json`、`ibkr-live-venue-matrix.json`。

## 实际切换与事实保留

应用提交`d3800056da180ef1652357fbb41156d20202ca69`已通过标准Owner切换9角色，保留实际各角色Bus镜像基底及生产目录。正式回执位于`/var/lib/doxagent/releases/sweep235-candidate-d3800056da18`。正式Owner同步新SDK检查、schema3/compact-targets不可逆交接防护；后续合入Bus运维651df98ac/05e2f5ada，没有重新覆盖业务镜像。

22条未建立Case的旧休市PENDING入站任务明确终结，已建立Case不清除；旧候选为0。26 ticker游标对齐实际Stream高水位，跳过offset总计0。切换前后65,284条PENDING Fact完全保留，不重放历史交易。全部26 ticker已进入新REALTIME调度，当前所属交易日2026-12-07、实际EARLY；没有补跑旧Sweep/Selection，下一正常Maintain在ET02:00。新自然Fact已有`maintenance_period_id=2026-12-06T23:00:00+00:00`、`maintenance_end=2026-12-07T07:00:00+00:00`，PENDING增至65,286。

API健康及read/stream/control查询池READY、等待0；无未结订单attempt。可复核`live-acceptance.json`与`live-final-acceptance.json`，前者为刚切换中间快照，不把当时19条schedule当最终覆盖数。

## W3配套镜像漂移修复

自然验收发现既有Worker基底的Native同为0.172却缺少lean_v1/business_v2能力，导致W3准备失败；检查发布前旧镜像同样存在该漂移。已从此前真实验收镜像`83d66c716e4c`恢复准确Native、code-mode-host与manifest配对，Worker和Scheduler同时通过Owner发布，应用/模型/提示词不变。CLI SHA256 `c4cb4712f6ea62a100be244148f2ed92add7306d649a236dcccbb3593d39ffbf`，Host `219eb1265524ec8161c6ee4880f8fb718c84d3234097dfa7b659ddd6f08d141e`。后续构建新增能力校验，避免再次悄然继承不匹配基底。

最终Worker `e838e0df5fc1`，Scheduler `d48cfbd1924d`；回执`/var/lib/doxagent/releases/sweep235-w3-native-20261207`。修复后自然MU `case_749b55f17a714b8db5c59b0dfc47be51`、INTC `case_7e4fdd65ba144333b07eb7e81c1bd5a4`均COMPLETED、W3 NO_TRADE、Operations COMMITTED且无错误，ready槽恢复；没有回放已失败的历史交易。另两条自然Case按W4 DROP终结。证据`natural-cases-after-native.json`。

按用户后续授权暂停ASTS初始化并取消当时ASTS Job，保留成功节点，待Runtime排查全部完成后续跑。发布工具同时修复inspect到SIGUSR1间原容器已正常退出的时序竞争；信号的其他失败仍保持原角色恢复。新增定向Owner/Bus组合59通过，见`final-owner-bus.xml`。

## 验收范围

既有组合351通过/3跳过，EARLY修复及交易恢复/Bus/Owner组合120通过，前端78单测和8浏览器回归通过；正式1053 wire断网8消息检查、当前在线行情/新闻/WhatIf和自然W3已完成。节假日/提前收市/DST、周末Sweep/Selection/O2生命周期由定向测试覆盖，真实下一长休市与Maintain自然窗口尚未发生，不宣称已现场验收。没有发送实盘测试订单。
