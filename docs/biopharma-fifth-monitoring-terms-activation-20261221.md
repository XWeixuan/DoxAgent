# 医药第五轮监测词与Fast Lane启用

使用用户提供的BHVN、TARA、TGTX、IGC、OCS五份JSON，输入原件和SHA256保存在`scripts/ops/biopharma_fifth_monitoring_terms/`及应用脚本。仅更新这五家的统一监测词并开启原有正式订阅中By Search、By Distribution、Massive Distribution的绑定，不新增绑定、不修改其他ticker或初始化状态。

普通L1/L2、相关性定义与X账号按原件保留。五份Massive原件已逐项审核，除TGTX的`TG Cell Therapy`外均为自身公司身份；移除该项，按既有Fast Lane召回约定分别匹配title或body，summary单独命中不召回。保留公司全称、常用简称和股票符号匹配；TARA/IGC/OCS保留原件的股票语境限定，避免同名普通词和缩写。药物、试验、合作方、疾病和行业词不进入Massive。普通行业规则中的这些内容保留。

生产预检确认五家均为running、当前词表为空，等待词表的已绑定源为BHVN17个、其余各16个。应用脚本使用现有MonitoringTermsService和MessageBusV2Service，同一事务更新五份词表及81个绑定开关；保留私有备份、修订审计和幂等核验，并同步现有初始化候选配置。

Fast Lane通过现有Release Owner仅调整Scheduler的`DOXAGENT_FAST_LANE_TICKERS`，保留原12家后追加五家。镜像、八项来源白名单、enabled/shadow、25秒预算和REALTIME/LIGHTWEIGHT准入限制均保留。不重放历史Case、不注入消息或交易。部署示例同步17家白名单。

验证：7项定向测试通过，覆盖真实五份输入、公司身份与资产名称区分、title/body范围、五ticker末项失败时整批回滚、仅启用现有词表消费绑定、保留生命周期/其他绑定、重复执行无修订或开关变化。

生产回执完成后追加。
