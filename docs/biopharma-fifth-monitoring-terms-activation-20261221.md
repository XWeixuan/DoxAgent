# 医药第五轮监测词与Fast Lane启用

使用用户提供的BHVN、TARA、TGTX、IGC、OCS五份JSON，输入原件和SHA256保存在`scripts/ops/biopharma_fifth_monitoring_terms/`及应用脚本。仅更新这五家的统一监测词并开启原有正式订阅中By Search、By Distribution、Massive Distribution的绑定，不新增绑定、不修改其他ticker或初始化状态。

普通L1/L2、相关性定义与X账号按原件保留。五份Massive原件已逐项审核，除TGTX的`TG Cell Therapy`外均为自身公司身份；移除该项，按既有Fast Lane召回约定分别匹配title或body，summary单独命中不召回。保留公司全称、常用简称和股票符号匹配；TARA/IGC/OCS保留原件的股票语境限定，避免同名普通词和缩写。药物、试验、合作方、疾病和行业词不进入Massive。普通行业规则中的这些内容保留。

生产预检确认五家均为running、当前词表为空，等待词表的已绑定源为BHVN17个、其余各16个。应用脚本使用现有MonitoringTermsService和MessageBusV2Service，同一事务更新五份词表及81个绑定开关；保留私有备份、修订审计和幂等核验，并同步现有初始化候选配置。

Fast Lane通过现有Release Owner仅调整Scheduler的`DOXAGENT_FAST_LANE_TICKERS`，保留原12家后追加五家。镜像、八项来源白名单、enabled/shadow、25秒预算和REALTIME/LIGHTWEIGHT准入限制均保留。不重放历史Case、不注入消息或交易。部署示例同步17家白名单。

验证：7项定向测试通过，覆盖真实五份输入、公司身份与资产名称区分、title/body范围、五ticker末项失败时整批回滚、仅启用现有词表消费绑定、保留生命周期/其他绑定、重复执行无修订或开关变化。

## 生产验收

北京时间2026-12-21 18:20应用成功。五份词表均为revision 1、与审核后的输入语义完全一致，普通L1/L2、定义和X账号不变。此前等待词表的81个绑定已全部启用：BHVN17个、其余各16个。最终BHVN31个、TARA/TGTX/IGC/OCS各25个既有绑定全部enabled，组合和By Ticker绑定未改动。五家保持原running状态；初始化候选查询返回空，没有待同步的当前初始化操作。随后再次应用，五家修订仍为1、terms_changed全部false、switch_changes全部为空。

Massive实际复读如下，均只在标题或正文匹配：

| Ticker | 公司身份范围 |
|---|---|
| BHVN | Biohaven、BHVN |
| TARA | Protara及其全称、带股票语境的TARA |
| TGTX | TG Therapeutics、TGTX；不再包含TG Cell Therapy |
| IGC | IGC Pharma、历史公司名India Globalization Capital、带股票语境的IGC |
| OCS | Oculis及其全称（排除Oculis Labs）、OCS.IC、带股票语境的OCS |

Scheduler通过Release Owner完成配置切换，运行镜像仍为`sha256:8b9ad24f5ca6b15454f5ed64d9b325659eab0d4d6c840205077f572875f745b6`，与Owner一致，运行中、restart_count=0。最终Compose与发布前逐项比较，仅Scheduler的ticker环境变量变化；来源名单仍8项，enabled=true、shadow_only=false、decision_seconds=25。17×8=136个REALTIME/LIGHTWEIGHT组合准入，FULL/CLOSED以及名单外ticker不准入。

本轮只验收词表、开关和Fast Lane准入生效，不将enabled等同于所有远端网站均正常，也不声称完成自然新稿时效或实盘交易验收。未修改来源访问机制，不重启其他服务、不补发历史消息。

配置及Fast Lane部署脚本已提交origin/main，业务配置批次`18acb12b7`。安全回执在`research/biopharma-fifth-terms-20261221/`：`applied.json`、`idempotent.json`、`audit.json`、`fast-lane-accepted.json`和`fast-lane-audit.json`；生产私有变更前快照保留在原数据卷和Release Owner目录中。
