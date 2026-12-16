# Fast Lane Massive newswire 白名单变更

2026-12-17，本次仅追加来源白名单，通过现有 Release Owner 对 Scheduler 做空闲切换。

|来源|source_id|
|---|---|
|ACCESS Newswire|access_newswire_massive|
|Business Wire|businesswire_massive|
|GlobeNewswire|globenewswire_massive|
|PR Newswire|prnewswire_massive|

生产原值为 corporate_ir_press_releases,sec_edgar,synoptic_prnewswire,ibkr_broadtape_press。本次按表格顺序追加四项，总计八项。来源身份以 newswire_sources.py 和 source_catalog.json 交叉确认。所有原有十二个 ticker 保留，仅符合既有 REALTIME 和 LIGHTWEIGHT 门槛的新 Case 可进入 Fast Lane。来源加入白名单不绕过 ticker 订阅、正文准入或其他消息时效校验。

现有生产 DOXAGENT_FAST_LANE_ENABLED=true，SHADOW_ONLY=false。Scheduler 镜像为 sha256:8b258ea331de359e95b06869932f8690e4fa8bf38ddebb3a3c3551cb5809bead。本次复用该镜像，唯一配置差异为 DOXAGENT_FAST_LANE_SOURCE_IDS。模型路由、工具、双分支竞速、25 秒截止、执行权限及订单管理保留。

deploy/fast-lane-shadow.env 同步四个来源，用于后续部署示例。scripts/ops/fast_lane_newswire_release_20261217.py 先比较 live、Compose、Owner 镜像及来源值，持有 Owner 锁，备份私有状态，追加来源并调用 owner.deploy，检查最终 Compose 仅有指定环境变量变化。重复执行已生效的配置不会再次重启。遇到非空闲 Scheduler，按现有机制恢复旧实例并失败退出。

本地验证包含四来源经真实 Settings 解析进入 FastLaneConfig、对 FULL/CLOSED 及白名单外 ticker 拒绝、既有 scope 测试和发布脚本静态检查。生产验收已通过。历史 Case 不重放。

生产发布批次为 2ceb6dc14240。Release Owner 的 accepted.json 已落地，最终 Compose 与发布前比较，仅来源变量变化，Owner 配置一致。Scheduler 读取到八项来源、原十二项 ticker、enabled=true、shadow_only=false、decision_seconds=25。对十二个 ticker 与四个新增来源的 48 种 REALTIME/LIGHTWEIGHT 组合均准入，FULL/CLOSED 均拒绝。心跳年龄约 0.3 秒、无准入降级、重启计数为 0。本地 scope 测试 4 passed，发布脚本 Ruff 检查通过。未注入真实消息验证新 Case。
