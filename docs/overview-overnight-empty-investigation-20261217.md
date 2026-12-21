> 本文保留当时的生产验收记录；后续主线整合见[最终收尾记录](surface-temporary-maintenance-closeout-20261221.md)。

# Overview 夜盘本交易日为空：根因与轻量修复

2026-12-17，北京时间。问题真实存在，不是本交易日没有活动。

## 生产证据

02:41 UTC 通过现有只读 MCP 复现：Overview 九项指标全部 NOT_RECORDED，窗口为 12 月 17 日 07:00 UTC 至 18 日 07:00 UTC，但请求时刻尚早于窗口起点。Bus、Runtime 均已追平其 source head，Runtime 子卡有真实处理数据；不能把这一现象归因为投影积压。

02:43:56 UTC 在实际 API 镜像中，以同一冻结水位 17557485 读取现有投影：

| 口径 | 统计桶 | 消息数 | 交易触发 | API 费用 USD | LIVE 已实现净收益 USD |
|---|---|---:|---:|---:|---:|
| 错误 Overview | 2026-12-17 | 缺失 | 缺失 | 缺失 | 缺失 |
| 现有 ET02 事实 | 2026-12-16 | 1493 | 1 | 3.49261899 | 5.294897 |

实际 API calendar.py 的 SHA256 为 `8af422df57087f53ebbba020fc1abf5ecac228eabc4f40a3fb3cfa972bc21549`，与本地主线 Git 文件完全一致。不是部署遗漏或前端自行隐藏数据。部分指标（如实际执行次数、失败 Case）在正确桶里也没有可证明的记录，继续返回缺失，未强填 0。

## 引入机制

提交 `88d6ca0aedc799f54dc2cf793adc715a44627206`（2026-12-07 05:52 北京时间）接入 23 小时市场时钟，在 `PageCalendar.period()` 对非 semantic 页面增加 `day = market.trading_date(now)`。Overview、Cost 使用这一分支；但投影及贡献事实仍按 `semantic_day()` 的美东 02:00 边界存储。

工作日美东 20:00 后，市场已归到下一交易日，事实仍归当前 ET02 桶，直到次日 02:00。错误实现以新市场日期选择尚未开始的事实桶，消息、交易、费用等一起消失；同一水位派生的 Runtime/Bus 使用 semantic 窗口，因而仍有值。北京时间冬季 09:00–15:00（夏季 08:00–14:00）会出现该读窗口偏差。

`13f9a881` 为周日桶归入周一添加别名，修复了周日夜盘特例，没有覆盖普通工作日夜盘。既有周日测试不能发现这个回归，窗口边界与夜盘开场的组合缺少测试。没有证据显示底层事实丢失。

## 修复范围

只在市场已开、市场日期的 ET02 边界尚未到达时，使用当前事实语义日及已有周日别名选择桶。代码五行含注释。CURRENT、PREVIOUS、7/30 日窗口共同按同一锚点计算，避免只修单卡或丢掉当天数据。ALL 逻辑不变；休市时仍以未来市场日寻找上个真实交易日；市场日期、OVERNIGHT 会话、交易准入、周日归并及 02:00 切日保持原规则。

生产仅需通过现有 `dashboard_read_release.py --component v2-api` 和已安装 Release Owner 覆盖 API 的 calendar.py，保留 API 当前底座其余全部文件。扩充该发布器的检查，加入本次事故时间点。无需重建投影、补写事实、重跑 Case、启动新进程或添加常驻任务。

## 验证

新增回归在原始主线下于冬季 ET20:00 首个边界失败，错误选择 12 月 17 日，预期 16 日。修复后夜盘与周日回归共 39 项通过，覆盖冬夏令时、ET20:00/02:00 两侧、周末/节假日、CURRENT/PREVIOUS/7/30、Overview/Cost 真实持久视图和 Runtime 派生、原事实水位不变。修正原周日集成测试的历史 token 读取时间：显式使用 fixture 时钟，原基线同样因 VIEW_EXPIRED 失败；没有放宽产品过期规则。

Windows 扩展 API/收益/MCP 合集在已有历史 token 测试失败后出现长时间无进展，已终止；不将该集合计为通过。定向 39 项修正 fixture 时钟后全通过。实际 Linux 候选镜像没有 pytest，未向生产环境安装测试依赖；以断网、0.5CPU、512MiB 的临时容器执行冬夏令时 CURRENT/PREVIOUS/7/30、周日归并和休市前一交易日的直接断言，全部通过，临时容器自动删除。

## 生产发布与复核

修复提交 `e7438ddf5aa420242d8f5a5d661cba4146d5c285`。2026-12-17 02:49:45 UTC（北京时间10:49:45）通过现有 Dashboard 发布器和已安装 Release Owner 完成 API 单角色切换。底座为实际在服 `sha256:43dcf580fa865a7a8c6e99004fff8d58ef14678587ede19d0c03f1892351cdbd`；候选及实际镜像为 `sha256:27ae07de09b47ef37584d7a760f6b2777b595f91a970fb20f1d02d743b856677`。生产 calendar.py SHA256 为 `b2ef58534804dda3142fd29eb7b2602ac69dbb268a810f0b8681842b845f18ba`。私有发布回执位于服务器 `/var/lib/doxagent/releases/dashboard-read-e7438ddf5aa4/deployed.json`。

发布器前后容器清单只变化 `/doxagent-v2-v2-api-1`。Projector、Bus、Scheduler、Worker、Executor、Web 均未重启。已安装 Owner 的 SHA256 前后同为 `dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb`。API 状态 running，RestartCount=0，启动检查通过。瞬时资源约661MiB/0.28%CPU，发布前约788MiB/0.50%CPU；负载和进程年龄不同，不据此声称资源收益。没有新增常驻开销。

02:50:37 UTC，通过实际 MCP→API→冻结视图读链路重新取得 CURRENT_TRADING_DAY：窗口恢复为12月16日07:00至17日07:00 UTC，消息1494、交易触发1、API费用3.49553549 USD、W3进入609、LIVE已实现净收益5.294897 USD。ABSI子卡消息7、费用0.00776652 USD。Bus/Runtime source head与checkpoint均相等。另一独立只读投影复核在同一水位下确认 Overview 与 semantic 窗口的这些指标相同。自然新增消息及费用解释了发布前后的1493→1494变化。

部分指标继续 NOT_RECORDED，这是原有完整性/零值契约，与本次读错日桶不同；未扩大本次修复范围。刷新 Overview 获取新视图即可，旧冻结视图不会被原地改写。
