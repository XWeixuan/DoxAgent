# P0 HTTP 证据索引

- `production-summary.json`：两段窗口与每个 unit 的台账提交差分；`phase1/phase2-observations.jsonl` 为原始只读采样。
- `collector_hour` 主键包含 work_id、plan_id、hour。同 unit/hour 可以有多条存量 plan 行，汇总必须全部相加后做起止差分，不能只拿第一行；计数刷新存在边界延迟。
- `production-verify.json`：Owner/镜像一致性、目标文件哈希、未改模块对照及其他服务镜像未变。
- `installed-index-canary.jsonl`：发布后真实 IR/GNW 列表、完整正文判定与相同事件键；没有向 Message Bus 注入历史样本。
- `fcc-native-query-proof.jsonl`：现有四个查询返回内容、日期及主体案号核对。
- `probe-summary.json`、`route-probes.jsonl`、`nasdaq-post-paired.jsonl`、`sequential-20s.jsonl`、`ecfs-client-12min.jsonl`：有界请求测试。urllib 是35次403和1次传输错误，不能写成36次403。
- `ecfs-real-validators.jsonl`：生产保存的原始 ETag 与无条件请求对照，不能将条件头误判为已确认根因。
- `sp-*`：官方原生接口、正常 HTTP 会话预热、请求方法/语言的失败证据。HEAD 200、GET 403，HEAD不算有效采集。
- `fcc-hour-pattern.json`：UTC 小时聚合，最后一小时为不完整窗口。
- `bindings.json`：既有绑定和名义配置核验；实际动态容量机制另见报告。

未保存代理凭据、浏览器 Cookie 值或订阅认证信息。入口首次见到自然新文章的时效性样本不足，不以请求速度、缓存头或旧文章测试代替。
